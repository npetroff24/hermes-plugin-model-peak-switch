"""model-peak-switch — keeps the main model on a cheaper slot during a provider's peak windows.

Mechanics: the ``llm_request`` middleware. The plugin never writes ``config.yaml`` and never
touches the agent — it rewrites ``model`` (plus the reasoning level and ``max_tokens``) in the
already-built request when the base model's catalog entry carries a ``cost.multipliers`` factor
above 1. Windows come from ``<catalog_url>/models`` (public, no credentials), with a manual
override.

Switching works only inside one provider/endpoint: the client, key and route belong to the
configured model, and a plugin cannot open a second provider route.

UI language follows Hermes (``display.language``) unless the ``language`` setting forces one.
"""

from __future__ import annotations

import logging
import time as _time
from datetime import datetime, timezone
from typing import Any, Optional

from . import peak_windows as pw

logger = logging.getLogger(__name__)

PLUGIN_NAME = "model-peak-switch"
EFFORT_LADDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")

DEFAULTS: dict[str, Any] = {
    "peak_provider": "opencode-go",
    "peak_model": "hy4-flash",
    "peak_effort": "high",
    "base_provider": "opencode-go",
    "base_model": "deepseek-v4.1-flash",
    "base_effort": "",
    "auto_switch": True,
    "windows_source": "auto",
    "manual_windows": "",
    "catalog_url": "",
    "language": "auto",
}

DEFAULT_BASE_URLS = {
    "opencode-go": "https://opencode.ai/zen/go/v1",
    "opencode-zen": "https://opencode.ai/zen/v1",
}

_STATE_APPLIED = "applied"
_STATE_CATALOG = "catalog"
_STATE_AUTO = "auto"
_CATALOG_TTL_SECONDS = 6 * 3600

_CTX: Any = None
_CATALOG_MEMO: tuple[float, str, dict] = (0.0, "", {})
_WARNED: set[str] = set()
_LOGGED_FIRST = False
_REWRITE_LOG_AT = 0.0
_REWRITE_LOG_EVERY = 600.0

# (English, Russian) — English is the default; ``language``/``display.language`` picks the pair.
_STRINGS: dict[str, tuple[str, str]] = {
    # /peak status
    "status.head": ("Status: {phase}, {model}", "Статус: {phase}, {model}"),
    "phase.peak": ("peak", "пик"),
    "phase.base": ("off-peak", "вне пика"),
    "auto.off": (" (auto off)", " (авто выкл)"),
    "next.switch": ("Next switch to {model} at {when}",
                    "Следующее переключение на {model} в {when}"),
    "next.unknown": ("Next switch to {model}: time not determined",
                     "Следующее переключение на {model}: время не определено"),
    "status.no_windows": ("Status: no peak windows ({base} ⇄ {peak})",
                          "Статус: окон пиков нет ({base} ⇄ {peak})"),
    # /peak all
    "full.head_peak": ("model-peak-switch · PEAK: requests go to the peak slot",
                       "model-peak-switch · ПИК: запросы идут на пиковый слот"),
    "full.head_base": ("model-peak-switch · off-peak: requests go to the base slot",
                       "model-peak-switch · вне пика: запросы идут на базовый слот"),
    "full.head_none": ("model-peak-switch · no peak windows found — nothing to switch",
                       "model-peak-switch · окон пиков не найдены — переключать нечего"),
    "full.now": ("now: {local} local / {utc} UTC", "сейчас: {local} местное / {utc} UTC"),
    "full.base_slot": ("base slot (off-peak): {provider}/{model} · effort {effort}",
                       "базовый слот (вне пика): {provider}/{model} · effort {effort}"),
    "full.peak_slot": ("peak slot: {provider}/{model} · effort {effort}",
                       "пиковый слот: {provider}/{model} · effort {effort}"),
    "full.auto": ("auto switch: {state} · windows: {source}",
                  "автопереключение: {state} · окна: {source}"),
    "full.catalog": ("catalog: {url} ({count} models)", "каталог: {url} — моделей: {count}"),
    "full.last": ("last switch: {model} · effort {effort} · {at}",
                  "последнее переключение: {model} · effort {effort} · {at}"),
    "full.window": ("window: {window}", "окно: {window}"),
    "full.next": ("next change: {local} local ({utc} UTC) -> {model}",
                  "следующая смена: {local} местное ({utc} UTC) -> {model}"),
    "full.no_config_write": ("config.yaml is not modified: only the model in the outgoing request changes",
                             "config.yaml не меняется: правится только model в исходящем запросе"),
    "state.on": ("on", "включено"),
    "state.off": ("off", "выключено"),
    "effort.untouched": ("as configured (untouched)", "как в конфиге (не трогаем)"),
    # /peak windows
    "windows.none": ("no windows found for {provider}/{model} (source: {source}). "
                     "Check the slots, catalog_url or set manual_windows.",
                     "окна не найдены для {provider}/{model} (источник: {source}). "
                     "Проверь слоты, catalog_url или задай manual_windows."),
    "windows.head": ("peak windows of {provider}/{model} (source: {source}):",
                     "окна пиков {provider}/{model} (источник: {source}):"),
    "windows.now": ("now {phase} ({utc} UTC)", "сейчас {phase} ({utc} UTC)"),
    # /peak check
    "check.no_catalog": ("✗ catalog not fetched ({url}). Check the network, the provider or catalog_url.",
                         "✗ каталог не получен ({url}). Проверь сеть, провайдера или catalog_url."),
    "check.catalog": ("catalog: {url} — {count} models", "каталог: {url} — моделей: {count}"),
    "check.missing": ("✗ {slot}: model {model!r} is missing at {provider}",
                      "✗ {slot}: модели {model!r} нет у {provider}"),
    "check.slot": ("✓ {slot}: {model} · effort {note}", "✓ {slot}: {model} · effort {note}"),
    "check.output": (" · output {limit}", " · output {limit}"),
    "check.level_unsupported": (" ✗ level not supported", " ✗ уровень не поддерживается"),
    "check.effort_unset": ("not set (as in config)", "не задан (как в конфиге)"),
    "check.route_split": ("✗ slots use different providers: switching works only inside one route",
                          "✗ слоты на разных провайдерах: смена возможна только внутри одного маршрута"),
    "check.route_ok": ("✓ single route: {provider}", "✓ маршрут один: {provider}"),
    "check.same_model": ("✗ both slots point at the same model — nothing to switch",
                         "✗ слоты указывают на одну модель — переключать нечего"),
    "check.windows": ("{mark} windows: {count} (source: {source})",
                      "{mark} окон: {count} (источник: {source})"),
    "check.ready": ("result: ready", "итог: готово к бою"),
    "check.issues": ("result: issues above", "итог: есть замечания выше"),
    # command plumbing
    "cmd.auto": ("auto switch {state}", "автопереключение {state}"),
    "cmd.unknown": ("unknown command: {action}", "неизвестная команда: {action}"),
    "cmd.error": ("/peak {action} failed: {error}", "ошибка /peak {action}: {error}"),
}

_HELP = {
    "en": (
        "/peak — short status (phase and the next switch)\n"
        "/peak all — details: slots, windows, catalog, last switch\n"
        "/peak check — validate the slots against the catalog: models, levels, limits\n"
        "/peak windows — refresh windows from /models\n"
        "/peak on | off — toggle automatic switching"
    ),
    "ru": (
        "/peak — короткий статус (фаза и следующее переключение)\n"
        "/peak all — детали: слоты, окна, каталог, последнее переключение\n"
        "/peak check — проверка слотов по каталогу: модели, уровни, лимиты\n"
        "/peak windows — свежие окна из /models\n"
        "/peak on | off — включить/выключить автопереключение"
    ),
}


# --------------------------------------------------------------------------- settings / state

def init(ctx) -> None:
    """Called once from ``register(ctx)``."""
    global _CTX
    _CTX = ctx


def _setting(key: str) -> Any:
    default = DEFAULTS.get(key)
    if _CTX is None:
        return default
    try:
        value = _CTX.get_config(key, None)
    except Exception:
        return default
    if value is None or value == "":
        return default
    return value


def _state_get(key: str, default: Any = None) -> Any:
    if _CTX is None:
        return default
    try:
        return _CTX.state.get(key, default)
    except Exception:
        return default


def _state_set(key: str, value: Any) -> None:
    if _CTX is None:
        return
    try:
        _CTX.state.set(key, value)
    except Exception:
        logger.debug("model-peak-switch: state write failed for %s", key, exc_info=True)


def _hermes_ui_language() -> str:
    """Hermes' own UI language (``display.language``); public module, cached in-process."""
    try:
        from hermes_cli.config import load_config
        value = ((load_config() or {}).get("display") or {}).get("language")
    except Exception:
        return "en"
    return str(value or "").strip().lower()


def _language() -> str:
    """``en``/``ru``: the setting wins, ``auto`` follows Hermes' UI language."""
    choice = str(_setting("language") or "auto").strip().lower()
    if choice in {"en", "ru"}:
        return choice
    return "ru" if _hermes_ui_language().split("-")[0] == "ru" else "en"


def _t(key: str, **kwargs: Any) -> str:
    en, ru = _STRINGS.get(key, (key, key))
    template = ru if _language() == "ru" else en
    return template.format(**kwargs) if kwargs else template


def _slot(name: str) -> dict[str, str]:
    prefix = "peak" if name == "peak" else "base"
    return {
        "slot": prefix,
        "provider": str(_setting(f"{prefix}_provider") or "").strip(),
        "model": str(_setting(f"{prefix}_model") or "").strip(),
        "effort": str(_setting(f"{prefix}_effort") or "").strip().lower(),
    }


def _auto_enabled() -> bool:
    override = _state_get(_STATE_AUTO)
    if isinstance(override, bool):
        return override
    return bool(_setting("auto_switch"))


def _warn_once(tag: str, message: str, *args: Any) -> None:
    if tag in _WARNED:
        logger.debug(message, *args)
        return
    _WARNED.add(tag)
    logger.warning(message, *args)


# --------------------------------------------------------------------------- provider catalog

def _catalog_url() -> str:
    explicit = str(_setting("catalog_url") or "").strip()
    if explicit:
        return explicit
    base_url = DEFAULT_BASE_URLS.get(_slot("base")["provider"], "")
    return f"{base_url.rstrip('/')}/models" if base_url else ""


def _fetch_catalog(url: str) -> dict[str, dict]:
    """``{model_id: {"efforts": [...], "multipliers": [...], "output": int|None}}``.

    The endpoint is public for the providers this plugin knows; no credential is read or sent.
    """
    import httpx

    response = httpx.get(url, headers={"Accept": "application/json"}, timeout=20.0,
                         follow_redirects=False)
    response.raise_for_status()
    payload = response.json()
    rows = payload.get("data") if isinstance(payload, dict) else None
    catalog: dict[str, dict] = {}
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        capabilities = row.get("capabilities") if isinstance(row.get("capabilities"), dict) else {}
        reasoning = capabilities.get("reasoning") if isinstance(capabilities.get("reasoning"), dict) else {}
        efforts = reasoning.get("effort")
        cost = row.get("cost") if isinstance(row.get("cost"), dict) else {}
        multipliers = cost.get("multipliers")
        limit = row.get("limit") if isinstance(row.get("limit"), dict) else {}
        output = limit.get("output")
        catalog[str(row["id"])] = {
            "efforts": [str(e) for e in efforts] if isinstance(efforts, list) else [],
            "multipliers": multipliers if isinstance(multipliers, list) else [],
            "output": int(output) if isinstance(output, (int, float)) and output > 0 else None,
        }
    return catalog


def _catalog(*, force: bool = False) -> dict[str, dict]:
    """Provider model catalog: memory -> plugin state (6h) -> network. Never raises."""
    global _CATALOG_MEMO
    url = _catalog_url()
    if not url:
        _warn_once("no-catalog-url",
                   "model-peak-switch: no catalog URL for provider %r — set catalog_url",
                   _slot("base")["provider"])
        return {}
    memo_at, memo_url, memo_value = _CATALOG_MEMO
    now = _time.time()
    if not force and memo_value and memo_url == url and now - memo_at < _CATALOG_TTL_SECONDS:
        return memo_value

    stored = _state_get(_STATE_CATALOG) or {}
    if (not force and isinstance(stored, dict) and stored.get("url") == url
            and now - float(stored.get("fetched_at") or 0) < _CATALOG_TTL_SECONDS
            and isinstance(stored.get("models"), dict)):
        _CATALOG_MEMO = (float(stored.get("fetched_at") or now), url, stored["models"])
        return stored["models"]

    try:
        models = _fetch_catalog(url)
    except Exception as exc:
        _warn_once(f"fetch:{url}", "model-peak-switch: /models fetch failed (%s): %s", url, exc)
        return memo_value if memo_url == url else {}
    if not models:
        return memo_value if memo_url == url else {}
    _CATALOG_MEMO = (now, url, models)
    _state_set(_STATE_CATALOG, {"fetched_at": now, "url": url, "models": models})
    return models


def _entry(model: str) -> dict:
    entry = _catalog().get(model)
    return entry if isinstance(entry, dict) else {}


def effective_effort(slot: dict[str, str]) -> str:
    """Slot effort clamped onto the levels the model actually accepts (Hermes' own clamp)."""
    requested = str(slot.get("effort") or "").strip().lower()
    if not requested:
        return ""
    supported = _entry(slot["model"]).get("efforts") or []
    if not supported:
        return requested
    try:
        from agent.reasoning_effort import clamp_effort
    except Exception:
        return requested
    return str(clamp_effort(requested, list(supported)) or requested)


# --------------------------------------------------------------------------- phase

def peak_windows() -> tuple[list[pw.Window], str]:
    """Windows of the BASE model (the one we avoid in peak) + where they came from."""
    source = str(_setting("windows_source") or "auto").strip().lower()
    if source == "manual":
        return pw.parse_manual(str(_setting("manual_windows") or "")), "manual"
    base = _slot("base")
    if not base["model"]:
        return [], "none"
    multipliers = _entry(base["model"]).get("multipliers")
    return pw.parse_multipliers(multipliers), "auto"


def decide(now: datetime) -> Optional[dict[str, str]]:
    """Which slot should serve *now*: ``{"slot","phase","provider","model","effort"}``."""
    windows, _source = peak_windows()
    if not windows:
        return None
    in_peak = pw.is_peak(now, windows)
    slot = _slot("peak" if in_peak else "base")
    if not slot["model"] or not slot["provider"]:
        return None
    return {"slot": slot["slot"], "phase": "peak" if in_peak else "base",
            "provider": slot["provider"], "model": slot["model"],
            "effort": effective_effort(slot)}


def _next_change(now: datetime, windows) -> Optional[datetime]:
    # 200h: covers a weekend gap (Friday evening -> Monday 01:00 is ~63h out).
    return pw.next_change(now, windows, horizon_hours=200)


# --------------------------------------------------------------------------- request rewrite

def _set_reasoning(request: dict[str, Any], level: str) -> bool:
    """Put *level* into the shape this payload already uses; never invent a field."""
    if not level:
        return False
    extra = request.get("extra_body")
    if isinstance(extra, dict):
        reasoning = extra.get("reasoning")
        if isinstance(reasoning, dict):
            if str(reasoning.get("effort") or "") == level:
                return False
            updated = dict(reasoning)
            updated["effort"] = level
            if "enabled" in updated:
                updated["enabled"] = level != "none"
            request["extra_body"] = {**extra, "reasoning": updated}
            return True
    if isinstance(request.get("reasoning_effort"), str) and request["reasoning_effort"] != level:
        request["reasoning_effort"] = level
        return True
    return False


def _clamp_max_tokens(request: dict[str, Any], model: str) -> bool:
    """Keep ``max_tokens`` inside the target model's output limit (the body was built for another)."""
    limit = _entry(model).get("output")
    current = request.get("max_tokens")
    if not isinstance(current, (int, float)) or not isinstance(limit, int) or limit <= 0:
        return False
    if current <= limit:
        return False
    request["max_tokens"] = limit
    return True


def rewrite_request(request: dict[str, Any], now: datetime, *,
                    provider: str = "", agent_model: str = "") -> Optional[tuple[dict[str, Any], dict[str, str]]]:
    """Return ``(new_request, target)`` when this request must run on the other slot."""
    if not isinstance(request, dict) or not _auto_enabled():
        return None
    base = _slot("base")
    # ``agent_model`` is the *agent* that made the call (llm_request context), not the payload.
    # A delegate has its own agent.model — leave it alone even if it happens to use the same id.
    if agent_model and base["model"] and agent_model.strip().lower() != base["model"].strip().lower():
        return None
    target = decide(now)
    if target is None:
        return None
    current_model = str(request.get("model") or "")
    if not current_model or current_model == target["model"]:
        return None
    # Only the two managed models: a third one is the user's own pick, never overwritten.
    managed = {base["model"], _slot("peak")["model"]}
    managed.discard("")
    if current_model not in managed:
        return None
    # A different provider means a client/key/endpoint this plugin cannot open.
    base_provider = base["provider"]
    if provider and base_provider and provider.strip().lower() != base_provider.strip().lower():
        _warn_once(f"route:{provider}",
                   "model-peak-switch: request goes through %r but the slots target %r — not switching",
                   provider, base_provider)
        return None
    new_request = dict(request)
    new_request["model"] = target["model"]
    _set_reasoning(new_request, target["effort"])
    _clamp_max_tokens(new_request, target["model"])
    return new_request, target


def on_llm_request(request=None, **kwargs):
    """``llm_request`` middleware: rewrite the outgoing model when the phase demands it."""
    global _LOGGED_FIRST, _REWRITE_LOG_AT
    try:
        if not _LOGGED_FIRST:
            _LOGGED_FIRST = True
            windows, source = peak_windows()
            logger.info("model-peak-switch: llm_request middleware active (%d window(s), source=%s, "
                        "slots %s <-> %s)", len(windows), source,
                        _slot("base")["model"], _slot("peak")["model"])
        if not isinstance(request, dict):
            return None
        outcome = rewrite_request(request, datetime.now(timezone.utc),
                                  provider=str(kwargs.get("provider") or ""),
                                  agent_model=str(kwargs.get("model") or ""))
        if outcome is None:
            return None
        new_request, target = outcome
        original = str(request.get("model") or "?")
        applied = _state_get(_STATE_APPLIED) or {}
        if applied.get("model") != target["model"]:
            _state_set(_STATE_APPLIED, {
                "slot": target["slot"], "phase": target["phase"],
                "provider": target["provider"], "model": target["model"],
                "effort": target["effort"],
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        # Log every rewrite (throttled): the UI always shows the configured model, so this
        # line is the only direct evidence that the wire request actually changed.
        stamp = _time.time()
        if stamp - _REWRITE_LOG_AT >= _REWRITE_LOG_EVERY:
            _REWRITE_LOG_AT = stamp
            logger.info("model-peak-switch: outgoing request %s -> %s/%s "
                        "(phase=%s, effort=%s; config/UI model stays %s)",
                        original, target["provider"], target["model"], target["phase"],
                        target["effort"] or "as configured", original)
        return {"request": new_request, "reason": f"peak-switch:{target['phase']}",
                "name": PLUGIN_NAME}
    except Exception:
        logger.debug("model-peak-switch: rewrite failed; sending the request unmodified",
                     exc_info=True)
        return None


# --------------------------------------------------------------------------- /peak command

def _fmt_local(moment: datetime) -> str:
    return moment.astimezone().strftime("%d.%m %H:%M")


def _effort_label(slot: dict[str, str]) -> str:
    """``high`` as configured, plus ``-> low`` when the model forces a weaker level."""
    requested = str(slot.get("effort") or "").strip().lower()
    if not requested:
        return _t("effort.untouched")
    effective = effective_effort(slot)
    if effective and effective != requested:
        return f"{requested}->{effective}"
    return requested


def status_text() -> str:
    """Two plain lines: current phase + the next switch and its local time."""
    now = datetime.now(timezone.utc)
    windows, _source = peak_windows()
    base, peak = _slot("base"), _slot("peak")
    if not windows:
        return _t("status.no_windows", base=base["model"], peak=peak["model"])
    in_peak = pw.is_peak(now, windows)
    active, other = (peak, base) if in_peak else (base, peak)
    head = _t("status.head", phase=_t("phase.peak" if in_peak else "phase.base"),
              model=active["model"])
    if not _auto_enabled():
        head += _t("auto.off")
    nxt = _next_change(now, windows)
    if nxt is None:
        return f"{head}\n" + _t("next.unknown", model=other["model"])
    local = nxt.astimezone()
    when = local.strftime("%H:%M")
    if local.date() != now.astimezone().date():
        when += f" ({local.strftime('%d.%m')})"
    return f"{head}\n" + _t("next.switch", model=other["model"], when=when)


def status_full_text() -> str:
    now = datetime.now(timezone.utc)
    windows, source = peak_windows()
    base, peak = _slot("base"), _slot("peak")
    applied = _state_get(_STATE_APPLIED) or {}
    if not windows:
        head = _t("full.head_none")
    elif pw.is_peak(now, windows):
        head = _t("full.head_peak")
    else:
        head = _t("full.head_base")
    lines = [
        head,
        _t("full.now", local=now.astimezone().strftime("%d.%m %H:%M"), utc=now.strftime("%H:%M")),
        _t("full.base_slot", provider=base["provider"], model=base["model"],
           effort=_effort_label(base)),
        _t("full.peak_slot", provider=peak["provider"], model=peak["model"],
           effort=_effort_label(peak)),
        _t("full.auto", state=_t("state.on" if _auto_enabled() else "state.off"), source=source),
        _t("full.catalog", url=_catalog_url() or "—", count=len(_catalog())),
    ]
    if applied:
        lines.append(_t("full.last", model=applied.get("model", "?"),
                        effort=applied.get("effort") or "—", at=applied.get("at", "?")))
    for line in pw.describe(windows, _language()):
        lines.append(_t("full.window", window=line))
    nxt = _next_change(now, windows)
    if nxt is not None:
        target = base["model"] if pw.is_peak(now, windows) else peak["model"]
        lines.append(_t("full.next", local=_fmt_local(nxt), utc=nxt.strftime("%H:%M"), model=target))
    lines.append(_t("full.no_config_write"))
    return "\n".join(lines)


def windows_text() -> str:
    base = _slot("base")
    _catalog(force=True)
    windows, source = peak_windows()
    if not windows:
        return _t("windows.none", provider=base["provider"], model=base["model"], source=source)
    lines = [_t("windows.head", provider=base["provider"], model=base["model"], source=source)]
    lines.extend(f"  {line}" for line in pw.describe(windows, _language()))
    now = datetime.now(timezone.utc)
    lines.append(_t("windows.now",
                    phase=_t("phase.peak" if pw.is_peak(now, windows) else "phase.base"),
                    utc=now.strftime("%H:%M")))
    return "\n".join(lines)


def check_text() -> str:
    """Validate both slots against the provider catalog — the pre-flight a reviewer checks."""
    base, peak = _slot("base"), _slot("peak")
    catalog = _catalog(force=True)
    if not catalog:
        return _t("check.no_catalog", url=_catalog_url() or "—")
    lines = [_t("check.catalog", url=_catalog_url(), count=len(catalog))]
    ok = True
    for slot in (base, peak):
        entry = catalog.get(slot["model"])
        if entry is None:
            ok = False
            lines.append(_t("check.missing", slot=slot["slot"], model=slot["model"],
                            provider=slot["provider"]))
            continue
        wanted = slot["effort"]
        if wanted:
            effective = effective_effort(slot)
            note = effective if effective == wanted else f"{wanted}->{effective}"
            if entry.get("efforts") and effective not in entry["efforts"]:
                ok = False
                note += _t("check.level_unsupported")
        else:
            note = _t("check.effort_unset")
        output = entry.get("output")
        lines.append(_t("check.slot", slot=slot["slot"], model=slot["model"], note=note)
                     + (_t("check.output", limit=output) if output else ""))
    if base["provider"].strip().lower() != peak["provider"].strip().lower():
        ok = False
        lines.append(_t("check.route_split"))
    else:
        lines.append(_t("check.route_ok", provider=base["provider"]))
    if base["model"] == peak["model"]:
        ok = False
        lines.append(_t("check.same_model"))
    windows, source = peak_windows()
    lines.append(_t("check.windows", mark="✓" if windows else "✗",
                    count=len(windows), source=source))
    if not windows:
        ok = False
    lines.append(_t("check.ready" if ok else "check.issues"))
    return "\n".join(lines)


def handle_command(raw_args: str) -> str:
    argv = str(raw_args or "").strip().split()
    action = (argv[0].lower() if argv else "status")
    try:
        if action in {"help", "-h", "--help", "?"}:
            return _HELP[_language()]
        if action == "status":
            return status_text()
        if action in {"all", "full", "-v"}:
            return status_full_text()
        if action == "windows":
            return windows_text()
        if action == "check":
            return check_text()
        if action in {"on", "off"}:
            enabled = action == "on"
            _state_set(_STATE_AUTO, enabled)
            if _CTX is not None:
                try:
                    _CTX.set_config("auto_switch", enabled)
                except Exception:
                    logger.debug("model-peak-switch: settings write failed", exc_info=True)
            return _t("cmd.auto", state=_t("state.on" if enabled else "state.off"))
    except Exception as exc:
        logger.warning("model-peak-switch: /peak %s failed: %s", action, exc, exc_info=True)
        return _t("cmd.error", action=action, error=exc)
    return _t("cmd.unknown", action=action) + "\n\n" + _HELP[_language()]
