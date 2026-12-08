"""model-peak-switch v3 — follow the model Hermes actually uses.

The single source of truth is the ``llm_request`` context (``model``, ``provider``, ``base_url``,
``platform``, ``session_id``), not a plugin ``base_model`` setting. During that model's peak
windows the outgoing request is sent to the configured ``peak_model``; outside them it stays on
the model Hermes chose. The plugin never writes the model route in ``config.yaml``, never touches
``agent.model`` or ``delegation.*``; it only rewrites ``model`` (plus reasoning level and
``max_tokens``) in the outgoing payload. Its own ``auto_switch`` setting is persisted by
``/peak on|off``. Delegates (``platform == 'subagent'``) are skipped.

Peak windows come from ``<base_url>/models`` (``cost.multipliers``), cached in memory and plugin
state for six hours; the network is never touched on the request hot path.
"""

from __future__ import annotations

import json
import logging
import time as _time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import peak_windows as pw

logger = logging.getLogger(__name__)

PLUGIN_NAME = "model-peak-switch"
PLUGIN_VERSION = "3.1.0"
EFFORT_LADDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
DEFAULT_BASE_URLS = {
    "opencode-go": "https://opencode.ai/zen/go/v1",
    "opencode-zen": "https://opencode.ai/zen/v1",
}

DEFAULTS: dict[str, Any] = {
    "peak_model": "",       # required in plugin.yaml: no safe universal default
    "peak_effort": "high",
    "auto_switch": True,
    "windows_source": "auto",
    "manual_windows": "",
    "catalog_url": "",
    "language": "auto",
}

_STATE_APPLIED = "applied"
_STATE_CATALOG = "catalog"
_STATE_AUTO = "auto"
_STATE_SESSIONS = "session_models"
_CATALOG_TTL_SECONDS = 6 * 3600
_SESSION_LIMIT = 200
_CATALOG_FILE = "catalog.json"

_CTX: Any = None
_CATALOG_MEMO: tuple[float, str, dict] = (0.0, "", {})
_WARNED: set[str] = set()
_LOGGED_FIRST = False
_REWRITE_LOG_AT = 0.0
_REWRITE_LOG_EVERY = 600.0
_LAST: dict[str, str] = {"model": "", "provider": "", "base_url": ""}
_LAST_SNAPSHOT = ""

_STRINGS: dict[str, tuple[str, str]] = {
    # (English, Russian)
    "idle": ("Status: {model} has no peak hours — plugin idle",
             "Статус: у {model} нет пиковых часов — плагин бездействует"),
    "no_peak": ("Status: {model} has peak hours; set peak_model to switch",
                "Статус: у {model} есть пики; задай peak_model для переключения"),
    "missing": ("Status: peak model {peak} not found at provider — no switching",
                "Статус: запасная модель {peak} не найдена у провайдера — переключения нет"),
    "active": ("Status: peak, Hermes shows {shown}, requests go to {active}",
               "Статус: пик, Hermes показывает {shown}, запросы идут на {active}"),
    "base": ("Status: off-peak, Hermes shows {shown}, requests go to {active}",
             "Статус: вне пика, Hermes показывает {shown}, запросы идут на {active}"),
    "auto_off": (" (auto off)", " (авто выкл)"),
    "next": ("Next switch to {model} at {when}",
             "Следующее переключение на {model} в {when}"),
    "next_unknown": ("Next switch to {model}: time not determined",
                     "Следующее переключение на {model}: время не определено"),
    "full_head": ("model-peak-switch · {shown} · phase: {phase}",
                  "model-peak-switch · {shown} · фаза: {phase}"),
    "full_now": ("now: {local} local / {utc} UTC", "сейчас: {local} местное / {utc} UTC"),
    "full_peak": ("peak slot: {model} · effort {effort}",
                  "пиковый слот: {model} · effort {effort}"),
    "full_base": ("base slot: {model} · effort as configured (untouched)",
                  "базовый слот: {model} · effort как в конфиге (не трогаем)"),
    "full_auto": ("auto switch: {state} · windows: {source}",
                  "автопереключение: {state} · окна: {source}"),
    "full_catalog": ("catalog: {url} ({count} models)", "каталог: {url} — моделей: {count}"),
    "full_last": ("last switch: {model} · effort {effort} · {at}",
                  "последнее переключение: {model} · effort {effort} · {at}"),
    "full_window": ("window: {window}", "окно: {window}"),
    "full_next": ("next change: {local} local ({utc} UTC) -> {model}",
                  "следующая смена: {local} местное ({utc} UTC) -> {model}"),
    "full_note": ("config.yaml is not modified: only the model in the outgoing request changes",
                  "config.yaml не меняется: правится только model в исходящем запросе"),
    "phase_peak": ("peak", "пик"),
    "phase_base": ("off-peak", "вне пика"),
    "state_on": ("on", "включено"),
    "state_off": ("off", "выключено"),
    "windows_none": ("no windows found for {model} (source: {source}). "
                     "Check the catalog URL or set manual_windows.",
                     "окна не найдены для {model} (источник: {source}). "
                     "Проверь URL каталога или задай manual_windows."),
    "windows_head": ("peak windows of {model} (source: {source}):",
                     "окна пиков {model} (источник: {source}):"),
    "windows_now": ("now {phase} ({utc} UTC)", "сейчас {phase} ({utc} UTC)"),
    "check_no_catalog": ("✗ catalog not fetched ({url}). Check the network, the provider or catalog_url.",
                         "✗ каталог не получен ({url}). Проверь сеть, провайдера или catalog_url."),
    "check_catalog": ("catalog: {url} — {count} models", "каталог: {url} — моделей: {count}"),
    "check_missing": ("✗ {slot}: model {model!r} is missing at {provider}",
                      "✗ {slot}: модели {model!r} нет у {provider}"),
    "check_slot": ("✓ {slot}: {model} · effort {note}", "✓ {slot}: {model} · effort {note}"),
    "check_output": (" · output {limit}", " · output {limit}"),
    "check_unsupported": (" ✗ level not supported", " ✗ уровень не поддерживается"),
    "check_unset": ("not set (as in config)", "не задан (как в конфиге)"),
    "check_route": ("✓ single route: {provider}", "✓ маршрут один: {provider}"),
    "check_same": ("✗ both slots point at the same model — nothing to switch",
                   "✗ слоты указывают на одну модель — переключать нечего"),
    "check_windows": ("{mark} windows: {count} (source: {source})",
                      "{mark} окон: {count} (источник: {source})"),
    "check_ready": ("result: ready", "итог: готово к бою"),
    "check_issues": ("result: issues above", "итог: есть замечания выше"),
    "cmd_auto": ("auto switch {state}", "автопереключение {state}"),
    "cmd_unknown": ("unknown command: {action}", "неизвестная команда: {action}"),
    "cmd_error": ("/peak {action} failed: {error}", "ошибка /peak {action}: {error}"),
}

_HELP = {
    "en": ("/peak — short status (phase, real model, next switch)\n"
           "/peak all — details: slots, windows, catalog, last switch\n"
           "/peak check — validate both models and windows against the catalog\n"
           "/peak windows — refresh windows from /models\n"
           "/peak on | off — toggle automatic switching"),
    "ru": ("/peak — короткий статус (фаза, реальная модель, следующая смена)\n"
           "/peak all — детали: слоты, окна, каталог, последнее переключение\n"
           "/peak check — проверка обеих моделей и окон по каталогу\n"
           "/peak windows — свежие окна из /models\n"
           "/peak on | off — включить/выключить автопереключение"),
}


# --------------------------------------------------------------------------- settings / state

def init(ctx) -> None:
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
    return default if value is None or value == "" else value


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


def _hermes_config() -> dict:
    try:
        from hermes_cli.config import load_config
        return load_config() or {}
    except Exception:
        return {}


def _hermes_ui_language() -> str:
    return str(((_hermes_config().get("display") or {}).get("language") or "")).strip().lower()


def _hermes_default_model() -> str:
    return str(((_hermes_config().get("model") or {}).get("default") or "")).strip()


def _language() -> str:
    choice = str(_setting("language") or "auto").strip().lower()
    if choice in {"en", "ru"}:
        return choice
    return "ru" if _hermes_ui_language().split("-")[0] == "ru" else "en"


def _t(key: str, **kwargs: Any) -> str:
    en, ru = _STRINGS.get(key, (key, key))
    template = ru if _language() == "ru" else en
    return template.format(**kwargs) if kwargs else template


def _peak_model() -> str:
    return str(_setting("peak_model") or "").strip()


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


def _normalized(value: str) -> str:
    return str(value or "").strip().casefold()


def _model_for(session_id: str = "") -> str:
    """Model to describe in /peak: recorded session model -> last request -> config default."""
    sessions = _state_get(_STATE_SESSIONS) or {}
    if session_id and isinstance(sessions, dict):
        hit = sessions.get(session_id)
        if isinstance(hit, str) and hit:
            return hit
    if _LAST["model"]:
        return _LAST["model"]
    return _hermes_default_model()


def _remember(session_id: str, model: str, provider: str, base_url: str) -> None:
    global _LAST
    if not model:
        return
    _LAST.update({"model": model, "provider": provider or "", "base_url": base_url or ""})
    if not session_id:
        return
    sessions = _state_get(_STATE_SESSIONS) or {}
    if not isinstance(sessions, dict):
        sessions = {}
    sessions[session_id] = model
    if len(sessions) > _SESSION_LIMIT:
        sessions = dict(list(sessions.items())[-_SESSION_LIMIT:])
    _state_set(_STATE_SESSIONS, sessions)


# --------------------------------------------------------------------------- catalog (cache only on hot path)

def _catalog_url(base_url: str = "", provider: str = "") -> str:
    explicit = str(_setting("catalog_url") or "").strip()
    if explicit:
        return explicit
    base_url = base_url or _LAST["base_url"]
    if base_url:
        return f"{base_url.rstrip('/')}/models"
    provider = provider or _LAST["provider"]
    prefix = DEFAULT_BASE_URLS.get(provider, "")
    return f"{prefix.rstrip('/')}/models" if prefix else ""


def _fetch_catalog(url: str) -> dict[str, dict]:
    """Public endpoint, no credentials. ``{id: {efforts, multipliers, output}}``."""
    import httpx

    response = httpx.get(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"{PLUGIN_NAME}/{PLUGIN_VERSION} (+hermes-plugin)",
        },
        timeout=20.0,
        follow_redirects=False,
    )
    if 300 <= response.status_code < 400:
        raise RuntimeError(f"unexpected redirect {response.status_code} for {url} (redirects not followed)")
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


def _catalog_file_path() -> Path:
    """Shared read cache for the settings page and the dashboard backend."""
    from plugins.plugin_storage import plugin_data_dir
    return plugin_data_dir(PLUGIN_NAME) / _CATALOG_FILE


def _read_catalog_file() -> dict:
    try:
        data = json.loads(_catalog_file_path().read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_catalog_file(url: str, models: dict[str, dict]) -> None:
    try:
        _catalog_file_path().write_text(
            json.dumps({"fetched_at": _time.time(), "url": url, "models": models},
                       ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        logger.debug("model-peak-switch: catalog cache write failed", exc_info=True)


def _catalog(*, force: bool = False, base_url: str = "", provider: str = "") -> dict[str, dict]:
    """Memory -> plugin state (6h) -> plugin-data cache (6h) -> network on ``force``."""
    global _CATALOG_MEMO
    url = _catalog_url(base_url, provider)
    if not url:
        _warn_once("no-catalog-url",
                   "model-peak-switch: no catalog URL for %r — set catalog_url", provider)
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
    from_file = _read_catalog_file()
    if (not force and from_file.get("url") == url
            and now - float(from_file.get("fetched_at") or 0) < _CATALOG_TTL_SECONDS
            and isinstance(from_file.get("models"), dict)):
        _CATALOG_MEMO = (float(from_file.get("fetched_at") or now), url, from_file["models"])
        return from_file["models"]
    if force:
        try:
            models = _fetch_catalog(url)
        except Exception as exc:
            _warn_once(f"fetch:{url}", "model-peak-switch: /models fetch failed (%s): %s", url, exc)
            return memo_value if memo_url == url else {}
        if not models:
            return memo_value if memo_url == url else {}
        _CATALOG_MEMO = (now, url, models)
        _state_set(_STATE_CATALOG, {"fetched_at": now, "url": url, "models": models})
        _write_catalog_file(url, models)
        return models
    # Hot path: never fetch. Cold cache = fail closed.
    return memo_value if memo_url == url else {}


def _entry(model: str, base_url: str = "", provider: str = "") -> dict:
    entry = _catalog(base_url=base_url, provider=provider).get(model)
    return entry if isinstance(entry, dict) else {}


def effective_effort(model: str, effort: str, base_url: str = "", provider: str = "") -> str:
    requested = str(effort or "").strip().lower()
    if not requested:
        return ""
    supported = _entry(model, base_url, provider).get("efforts") or []
    if not supported:
        return requested
    try:
        from agent.reasoning_effort import clamp_effort
    except Exception:
        return requested
    return str(clamp_effort(requested, list(supported)) or requested)


# --------------------------------------------------------------------------- phase and evaluation

def peak_windows(model: str = "", base_url: str = "", provider: str = "", *,
                 force: bool = False) -> tuple[list[pw.Window], str]:
    source = str(_setting("windows_source") or "auto").strip().lower()
    if source == "manual":
        return pw.parse_manual(str(_setting("manual_windows") or "")), "manual"
    if not model:
        return [], "none"
    catalog = _catalog(force=force, base_url=base_url, provider=provider)
    entry = catalog.get(model) or {}
    return pw.parse_multipliers(entry.get("multipliers")), "auto"


def _next_change(now: datetime, windows) -> Optional[datetime]:
    return pw.next_change(now, windows, horizon_hours=200)


def _eval(now: datetime, model: str, base_url: str = "", provider: str = "") -> dict:
    """Everything status/UI/reports need about the current model."""
    model = model or _model_for()
    peak = _peak_model()
    windows, source = peak_windows(model, base_url, provider)
    result: dict[str, Any] = {
        "model": model, "peak": peak, "windows": windows, "source": source,
        "phase": "peak" if pw.is_peak(now, windows) else "base",
        "active": model, "reason": "ok", "next": _next_change(now, windows),
        "auto": _auto_enabled(), "catalog_url": _catalog_url(base_url, provider),
    }
    if not windows:
        result["reason"] = ("catalog_missing" if source == "auto"
                            and not _catalog(base_url=base_url, provider=provider)
                            else "no_windows")
        return result
    if not peak or _normalized(peak) == _normalized(model):
        result["reason"] = "no_peak_model"
        return result
    catalog = _catalog(base_url=base_url, provider=provider)
    if catalog and peak not in catalog:
        match = next((key for key in catalog if _normalized(key) == _normalized(peak)), "")
        if match:
            result["peak"] = match
        else:
            result["reason"] = "peak_missing"
            return result
    if result["phase"] == "peak":
        result["active"] = result["peak"]
    return result


def decide(now: datetime, model: str, base_url: str = "", provider: str = "") -> Optional[dict]:
    outcome = _eval(now, model, base_url, provider)
    if outcome["reason"] != "ok":
        return None
    return {
        "slot": "peak" if outcome["phase"] == "peak" else "base",
        "phase": outcome["phase"], "provider": provider or _LAST["provider"],
        "model": outcome["active"], "base": outcome["model"],
        "effort": effective_effort(outcome["peak"], _setting("peak_effort"),
                                   base_url, provider) if outcome["phase"] == "peak" else "",
    }


# --------------------------------------------------------------------------- request rewrite

def _set_reasoning(request: dict[str, Any], level: str) -> bool:
    if not level:
        return False
    extra = request.get("extra_body")
    if isinstance(extra, dict) and isinstance(extra.get("reasoning"), dict):
        reasoning = extra["reasoning"]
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


def _clamp_max_tokens(request: dict[str, Any], model: str, base_url: str, provider: str) -> bool:
    limit = _entry(model, base_url, provider).get("output")
    current = request.get("max_tokens")
    if not isinstance(current, (int, float)) or not isinstance(limit, int) or limit <= 0:
        return False
    if current <= limit:
        return False
    request["max_tokens"] = limit
    return True


def rewrite_request(request: dict[str, Any], now: datetime, *, context_model: str = "",
                    platform: str = "", base_url: str = "", provider: str = ""):
    """Return ``(new_request, target)`` or ``None``. Delegates and unknown models are excluded."""
    if not isinstance(request, dict) or not _auto_enabled():
        return None
    if str(platform or "").strip().casefold() == "subagent":
        return None
    model = context_model or str(request.get("model") or "")
    if not model:
        return None
    target = decide(now, model, base_url, provider)
    if target is None:
        return None
    current = str(request.get("model") or "")
    allowed = {_normalized(model), _normalized(target["model"])}
    if not current or _normalized(current) not in allowed:
        return None
    if current == target["model"]:
        return None
    new_request = dict(request)
    new_request["model"] = target["model"]
    _set_reasoning(new_request, target["effort"])
    _clamp_max_tokens(new_request, target["model"], base_url, provider)
    return new_request, target


# --------------------------------------------------------------------------- snapshot for the Desktop status bar

def _snapshot_path() -> Path:
    """Per-plugin data root (survives update/remove, follows the active profile)."""
    from plugins.plugin_storage import plugin_data_dir
    return plugin_data_dir(PLUGIN_NAME) / "status.json"


def _write_snapshot(outcome: dict, *, at: str, session_id: str = "") -> None:
    """Small JSON in the plugin-data root so the public plugin_api.py backend can serve it."""
    global _LAST_SNAPSHOT
    reason = outcome["reason"]
    shown = outcome["model"]
    active = shown if reason != "ok" else outcome["active"]
    payload = {
        "shown": shown, "active": active, "phase": outcome["phase"] if reason == "ok" else "idle",
        "reason": reason, "peak": outcome["peak"], "windows": len(outcome["windows"]),
        "window_ranges": [
            {"start": w.start, "end": w.end,
             "days": sorted(w.days) if w.days else None}
            for w in outcome["windows"]
        ],
        "source": outcome["source"], "auto": outcome["auto"], "at": at,
        "session_id": session_id, "catalog_url": outcome["catalog_url"],
        "provider": _LAST["provider"], "version": PLUGIN_VERSION,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if encoded == _LAST_SNAPSHOT:
        return
    _LAST_SNAPSHOT = encoded
    try:
        _snapshot_path().write_text(encoded, encoding="utf-8")
    except Exception:
        logger.debug("model-peak-switch: status snapshot write failed", exc_info=True)


def on_llm_request(request=None, **kwargs):
    """Public ``llm_request`` middleware."""
    global _LOGGED_FIRST, _REWRITE_LOG_AT
    try:
        if not _LOGGED_FIRST:
            _LOGGED_FIRST = True
            logger.info("model-peak-switch: llm_request middleware active (context-driven model)")
        if not isinstance(request, dict):
            return None
        model = str(kwargs.get("model") or request.get("model") or "")
        provider = str(kwargs.get("provider") or "")
        base_url = str(kwargs.get("base_url") or "")
        platform = str(kwargs.get("platform") or "")
        session_id = str(kwargs.get("session_id") or "")
        if platform.casefold() == "subagent":
            return None
        _remember(session_id, model, provider, base_url)
        now = datetime.now(timezone.utc)
        outcome = _write_snapshot_safe(now, model, base_url, provider, session_id)
        result = rewrite_request(request, now, context_model=model, platform=platform,
                                 base_url=base_url, provider=provider)
        if result is None:
            return None
        new_request, target = result
        original = str(request.get("model") or "?")
        applied = _state_get(_STATE_APPLIED) or {}
        if applied.get("model") != target["model"]:
            _state_set(_STATE_APPLIED, {
                "slot": target["slot"], "phase": target["phase"],
                "model": target["model"], "base": target["base"],
                "effort": target["effort"],
                "at": now.isoformat(timespec="seconds")})
        stamp = _time.time()
        if stamp - _REWRITE_LOG_AT >= _REWRITE_LOG_EVERY:
            _REWRITE_LOG_AT = stamp
            logger.info("model-peak-switch: outgoing request %s -> %s "
                        "(phase=%s, effort=%s; config/UI model stays %s)",
                        original, target["model"], target["phase"],
                        target["effort"] or "as configured", original)
        return {"request": new_request, "reason": f"peak-switch:{target['phase']}",
                "name": PLUGIN_NAME}
    except Exception:
        logger.debug("model-peak-switch: rewrite failed; sending the request unmodified",
                     exc_info=True)
        return None


def _write_snapshot_safe(now: datetime, model: str, base_url: str, provider: str,
                         session_id: str = "") -> dict:
    try:
        outcome = _eval(now, model, base_url, provider)
        _write_snapshot(outcome, at=now.isoformat(timespec="seconds"), session_id=session_id)
        return outcome
    except Exception:
        logger.debug("model-peak-switch: status evaluation failed", exc_info=True)
        return _eval(now, model, base_url, provider)


# --------------------------------------------------------------------------- /peak command

def _fmt_local(moment: datetime) -> str:
    return moment.astimezone().strftime("%d.%m %H:%M")


def status_text(session_id: str = "") -> str:
    now = datetime.now(timezone.utc)
    model = _model_for(session_id)
    outcome = _eval(now, model)
    reason = outcome["reason"]
    if reason == "no_windows":
        return _t("idle", model=model)
    if reason == "no_peak_model":
        return _t("no_peak", model=model)
    if reason == "peak_missing":
        return _t("missing", peak=outcome["peak"])
    phase_key = "active" if outcome["phase"] == "peak" else "base"
    head = _t(phase_key, shown=model, active=outcome["active"])
    if not outcome["auto"]:
        head += _t("auto_off")
    nxt = outcome["next"]
    if nxt is None:
        return f"{head}\n" + _t("next_unknown", model=model)
    local = nxt.astimezone()
    when = local.strftime("%H:%M")
    if local.date() != now.astimezone().date():
        when += f" ({local.strftime('%d.%m')})"
    return f"{head}\n" + _t("next", model=model, when=when)


def status_full_text(session_id: str = "") -> str:
    now = datetime.now(timezone.utc)
    model = _model_for(session_id)
    outcome = _eval(now, model)
    phase = _t("phase_peak" if outcome["phase"] == "peak" else "phase_base")
    lines = [
        _t("full_head", shown=model, phase=phase),
        _t("full_now", local=now.astimezone().strftime("%d.%m %H:%M"), utc=now.strftime("%H:%M")),
        _t("full_peak", model=outcome["peak"] or "—",
           effort=effective_effort(outcome["peak"], _setting("peak_effort")) or "—"),
        _t("full_base", model=model),
        _t("full_auto", state=_t("state_on" if outcome["auto"] else "state_off"),
           source=outcome["source"]),
        _t("full_catalog", url=outcome["catalog_url"] or "—", count=len(_catalog())),
    ]
    if outcome["reason"] == "no_windows":
        lines.append(_t("idle", model=model))
    elif outcome["reason"] == "no_peak_model":
        lines.append(_t("no_peak", model=model))
    elif outcome["reason"] == "peak_missing":
        lines.append(_t("missing", peak=outcome["peak"]))
    applied = _state_get(_STATE_APPLIED) or {}
    if applied:
        lines.append(_t("full_last", model=applied.get("model", "?"),
                        effort=applied.get("effort") or "—", at=applied.get("at", "?")))
    for line in pw.describe(outcome["windows"], _language()):
        lines.append(_t("full_window", window=line))
    if outcome["next"] is not None:
        lines.append(_t("full_next", local=_fmt_local(outcome["next"]),
                        utc=outcome["next"].strftime("%H:%M"), model=model))
    lines.append(_t("full_note"))
    return "\n".join(lines)


def windows_text(session_id: str = "") -> str:
    model = _model_for(session_id)
    windows, source = peak_windows(model, force=True)
    if not windows:
        return _t("windows_none", model=model, source=source)
    lines = [_t("windows_head", model=model, source=source)]
    lines.extend(f"  {line}" for line in pw.describe(windows, _language()))
    now = datetime.now(timezone.utc)
    lines.append(_t("windows_now",
                    phase=_t("phase_peak" if pw.is_peak(now, windows) else "phase_base"),
                    utc=now.strftime("%H:%M")))
    return "\n".join(lines)


def check_text(session_id: str = "") -> str:
    model = _model_for(session_id)
    peak = _peak_model()
    catalog = _catalog(force=True)
    if not catalog:
        return _t("check_no_catalog", url=_catalog_url() or "—")
    lines = [_t("check_catalog", url=_catalog_url(), count=len(catalog))]
    ok = True
    for slot, mid, effort in (("base", model, ""), ("peak", peak, str(_setting("peak_effort") or ""))):
        entry = catalog.get(mid)
        if not mid or entry is None:
            ok = False
            lines.append(_t("check_missing", slot=slot, model=mid, provider=_LAST["provider"] or "?"))
            continue
        if effort:
            effective = effective_effort(mid, effort)
            note = effective if effective == effort else f"{effort}->{effective}"
            if entry.get("efforts") and effective not in entry["efforts"]:
                ok = False
                note += _t("check_unsupported")
        else:
            note = _t("check_unset")
        output = entry.get("output")
        lines.append(_t("check_slot", slot=slot, model=mid, note=note)
                     + (_t("check_output", limit=output) if output else ""))
    if model == peak:
        ok = False
        lines.append(_t("check_same"))
    windows, source = peak_windows(model, force=True)
    lines.append(_t("check_windows", mark="✓" if windows else "✗",
                    count=len(windows), source=source))
    if not windows:
        ok = False
    lines.append(_t("check_ready" if ok else "check_issues"))
    return "\n".join(lines)


def handle_command(raw_args: str, session_id: str = "", **kwargs) -> str:
    argv = str(raw_args or "").strip().split()
    action = (argv[0].lower() if argv else "status")
    try:
        if action in {"help", "-h", "--help", "?"}:
            return _HELP[_language()]
        if action == "status":
            return status_text(session_id)
        if action in {"all", "full", "-v"}:
            return status_full_text(session_id)
        if action == "windows":
            return windows_text(session_id)
        if action == "check":
            return check_text(session_id)
        if action in {"on", "off"}:
            enabled = action == "on"
            _state_set(_STATE_AUTO, enabled)
            if _CTX is not None:
                try:
                    _CTX.set_config("auto_switch", enabled)
                except Exception:
                    logger.debug("model-peak-switch: settings write failed", exc_info=True)
            return _t("cmd_auto", state=_t("state_on" if enabled else "state_off"))
    except Exception as exc:
        logger.warning("model-peak-switch: /peak %s failed: %s", action, exc, exc_info=True)
        return _t("cmd_error", action=action, error=exc)
    return _t("cmd_unknown", action=action) + "\n\n" + _HELP[_language()]
