"""v3 tests: context-driven model, delegates, fail-closed catalog, five statuses, i18n.

Run:  venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider --rootdir=tests
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
HERMES = PLUGIN_DIR.parent.parent / "hermes-agent"
sys.path.insert(0, str(HERMES))
SPEC = importlib.util.spec_from_file_location(
    "mps_test_pkg", PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
_pkg = importlib.util.module_from_spec(SPEC)
sys.modules["mps_test_pkg"] = _pkg
SPEC.loader.exec_module(_pkg)

ps = sys.modules["mps_test_pkg.peak_switch"]
pw = sys.modules["mps_test_pkg.peak_windows"]

BASE = "deepseek-v4.1-flash"
PEAK = "hy4-flash"
OTHER = "muse-spark-1.3-contributor"
PROVIDER = "opencode-go"
BASE_URL = "https://opencode.ai/zen/go/v1"
CATALOG_URL = BASE_URL + "/models"

CATALOG = {
    BASE: {"efforts": ["low", "high", "max"], "output": 384000,
           "multipliers": [{"when": {
               "utc_days": {"in": ["mon", "tue", "wed", "thu", "fri"]},
               "any": [{"all": [{"utc_hours": {"gte": "01:00"}}, {"utc_hours": {"lt": "04:00"}}]},
                       {"all": [{"utc_hours": {"gte": "06:00"}}, {"utc_hours": {"lt": "10:00"}}]}]},
               "factor": 2}]},
    PEAK: {"efforts": ["none", "high"], "output": 65536, "multipliers": []},
    OTHER: {"efforts": ["minimal", "low", "medium", "high", "xhigh"],
            "output": 128000, "multipliers": []},
}


class State:
    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class Ctx:
    def __init__(self, settings):
        self.settings = settings
        self.state = State()

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def set_config(self, key, value):
        self.settings[key] = value


def setup(**overrides):
    settings = {
        "peak_model": PEAK, "peak_effort": "high", "auto_switch": True,
        "windows_source": "auto", "manual_windows": "", "catalog_url": "",
        "language": "en", **overrides,
    }
    ctx = Ctx(settings)
    ps.init(ctx)
    stamp = time.time()
    ctx.state.set(ps._STATE_CATALOG, {"fetched_at": stamp, "url": CATALOG_URL, "models": CATALOG})
    ps._CATALOG_MEMO = (stamp, CATALOG_URL, CATALOG)
    ps._LAST.update({"model": BASE, "provider": PROVIDER, "base_url": BASE_URL})
    ps._WARNED.clear()
    ps._LAST_SNAPSHOT = ""
    return ctx


def tue_peak():
    return datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)


def tue_off_peak():
    return datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc)


def body(model=BASE):
    return {"model": model, "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 90000, "reasoning_effort": "medium"}


def rewrite(request=None, now=None, **kwargs):
    return ps.rewrite_request(request if request is not None else body(), now or tue_peak(),
                              context_model=BASE, provider=PROVIDER, base_url=BASE_URL, **kwargs)


# --------------------------------------------------------------------------- window parsing

def test_windows_from_catalog_and_is_peak():
    setup()
    windows, source = ps.peak_windows(BASE, BASE_URL, PROVIDER)
    assert source == "auto" and len(windows) == 2
    assert pw.is_peak(tue_peak(), windows) is True
    assert pw.is_peak(tue_off_peak(), windows) is False


def test_manual_windows_offline():
    setup(windows_source="manual", manual_windows="mon-fri 01:00-04:00,06:00-10:00 x2")
    ps._CATALOG_MEMO = (0.0, "", {})
    windows, source = ps.peak_windows(BASE, BASE_URL, PROVIDER)
    assert source == "manual" and len(windows) == 2
    assert pw.is_peak(tue_peak(), windows) is True


def test_stale_catalog_is_not_reported_as_no_windows(monkeypatch):
    setup()
    monkeypatch.setattr(ps, "_catalog", lambda **kwargs: {})
    out = ps._eval(tue_peak(), BASE, BASE_URL, PROVIDER)
    assert out["reason"] == "catalog_missing"
    assert out["windows"] == []


def test_describe_is_localized():
    windows = pw.parse_multipliers(CATALOG[BASE]["multipliers"])
    assert pw.describe(windows, "en")[0] == "Mon-Fri 01:00–04:00 UTC ×2"
    assert pw.describe(windows, "ru")[0] == "Пн-Пт 01:00–04:00 UTC ×2"
    assert pw.days_label(None) == "every day"


# --------------------------------------------------------------------------- rewrite rules

def test_peak_rewrites_and_off_peak_does_not():
    setup()
    out = rewrite()
    assert out is not None
    new, target = out
    assert new["model"] == PEAK
    assert new["max_tokens"] == 65536
    assert new["reasoning_effort"] == "high"
    assert target["base"] == BASE
    assert rewrite(now=tue_off_peak()) is None


def test_delegate_platform_is_never_rewritten():
    setup()
    assert rewrite() is not None
    assert rewrite(platform="subagent") is None
    # Even with the very same model id, a subagent is left alone.
    assert ps.on_llm_request(request=body(), model=BASE, provider=PROVIDER,
                             base_url=BASE_URL, platform="subagent", session_id="child") is None


def test_unknown_request_model_is_untouched():
    setup()
    request = body(OTHER)
    assert ps.rewrite_request(request, tue_peak(), context_model=BASE,
                              base_url=BASE_URL, provider=PROVIDER) is None


def test_no_multipliers_means_no_rewrite():
    setup()
    ps._remember("s-other", OTHER, PROVIDER, BASE_URL)
    out = ps.rewrite_request(body(OTHER), tue_peak(), context_model=OTHER,
                             base_url=BASE_URL, provider=PROVIDER)
    assert out is None
    assert "no peak hours" in ps.status_text("s-other")


def test_missing_peak_model_is_fail_closed():
    setup(peak_model="")
    assert rewrite() is None
    assert "set peak_model" in ps.status_text()
    ctx = setup(peak_model=" retired-model ")
    assert rewrite() is None
    assert "not found at provider" in ps.status_text()
    assert ctx.state.data.get(ps._STATE_APPLIED) is None


def test_manual_windows_work_without_multipliers():
    setup(windows_source="manual", manual_windows="00:00-23:59 x2")
    out = ps.rewrite_request(body(OTHER), tue_peak(), context_model=OTHER,
                             base_url=BASE_URL, provider=PROVIDER)
    assert out is not None and out[0]["model"] == PEAK


def test_hot_path_never_calls_network(monkeypatch):
    setup()

    def blow(*args, **kwargs):
        raise AssertionError("network on the request hot path")

    monkeypatch.setattr("httpx.get", blow)
    assert rewrite() is not None
    shutil_catalog = ps._catalog(force=False)
    assert shutil_catalog == CATALOG


def test_catalog_url_chain():
    setup()
    assert ps._catalog_url("https://x/v1", "other") == "https://x/v1/models"
    ps._LAST.update({"base_url": BASE_URL, "provider": PROVIDER})
    assert ps._catalog_url() == CATALOG_URL
    setup(catalog_url="https://custom/models")
    assert ps._catalog_url() == "https://custom/models"


def test_no_reasoning_field_is_invented():
    setup()
    request = {"model": BASE, "messages": []}
    out = ps.rewrite_request(request, tue_peak(), context_model=BASE,
                             base_url=BASE_URL, provider=PROVIDER)
    assert "reasoning_effort" not in out[0] and "extra_body" not in out[0]


def test_reasoning_in_extra_body_is_updated():
    setup()
    request = body()
    request["extra_body"] = {"reasoning": {"effort": "low", "enabled": True}}
    out = rewrite(request)
    assert out[0]["extra_body"]["reasoning"] == {"effort": "high", "enabled": True}


# --------------------------------------------------------------------------- status and commands

def test_status_states_are_honest():
    setup(windows_source="manual", manual_windows="00:00-23:59 x2")
    text = ps.status_text()
    assert text.startswith("Status: peak, Hermes shows deepseek-v4.1-flash")
    assert "requests go to hy4-flash" in text
    assert "Next switch to deepseek-v4.1-flash" in text
    setup()
    ps._remember("s-other", OTHER, PROVIDER, BASE_URL)
    assert "no peak hours" in ps.status_text("s-other")
    setup(peak_model="")
    assert "set peak_model" in ps.status_text()


def test_status_full_and_check():
    setup()
    full = ps.status_full_text()
    assert "deepseek-v4.1-flash" in full and "hy4-flash" in full
    assert "Mon-Fri 01:00–04:00 UTC ×2" in full
    check = ps.check_text()
    assert "result: ready" in check and "hy4-flash" in check


def test_session_model_is_used_for_status():
    setup()
    ps.on_llm_request(request=body(), model=OTHER, provider=PROVIDER,
                      base_url=BASE_URL, platform="main", session_id="s-1")
    assert "muse-spark-1.3-contributor has no peak hours" in ps.status_text("s-1")


def test_language_follows_hermes_and_can_be_forced(monkeypatch):
    setup(language="auto")
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "ru-RU")
    assert ps.status_text().startswith("Статус:")
    setup(language="en")
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "ru")
    assert ps.status_text().startswith("Status:")
    setup(language="ru")
    assert "/peak — короткий статус" in ps.handle_command("help")


def test_on_off():
    ctx = setup()
    assert ps.handle_command("off").startswith("auto switch off")
    assert rewrite() is None
    assert ps.handle_command("on").startswith("auto switch on")
    assert rewrite() is not None
    assert ctx.settings["auto_switch"] is True


def test_middleware_contract_via_registered_handler():
    setup(windows_source="manual", manual_windows="00:00-23:59 x2")
    result = ps.on_llm_request(body(), model=BASE, provider=PROVIDER,
                               base_url=BASE_URL, platform="main", session_id="s-real")
    assert isinstance(result, dict) and isinstance(result.get("request"), dict)
    assert result["request"]["model"] == PEAK
    assert result["reason"].startswith("peak-switch:") and result["name"] == "model-peak-switch"
    child = ps.on_llm_request(body(), model=BASE, provider=PROVIDER,
                              base_url=BASE_URL, platform="subagent", session_id="s-child")
    assert child is None


def test_middleware_never_raises_on_garbage():
    setup()
    assert ps.on_llm_request(request=None) is None
    assert ps.on_llm_request(request="not a dict") is None
    assert ps.on_llm_request(request={}) is None


def test_desktop_backend_serves_snapshot(tmp_path, monkeypatch):
    # The test venv's pydantic_core is broken, so stub the tiny part of FastAPI we use.
    class FakeRouter:
        def __init__(self):
            self.routes = []

        def get(self, path):
            def register(fn):
                self.routes.append((path, fn))
                return fn
            return register

        def post(self, path):
            def register(fn):
                self.routes.append((path, fn))
                return fn
            return register

    fake_fastapi = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("fastapi", loader=None))
    fake_fastapi.APIRouter = FakeRouter
    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)

    spec = importlib.util.spec_from_file_location(
        "mps_backend_api", PLUGIN_DIR / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    snapshot = tmp_path / "status.json"
    snapshot.write_text('{"shown": "deepseek-v4.1-flash", "active": "hy4-flash", '
                        '"phase": "peak", "reason": "ok"}', encoding="utf-8")
    module._snapshot_path = lambda: snapshot
    module._catalog_path = lambda: tmp_path / "catalog.json"
    path, handler = module.router.routes[0]
    import asyncio
    assert path == "/status"
    assert asyncio.run(handler())["active"] == PEAK


def test_desktop_backend_lists_cached_models(tmp_path, monkeypatch):
    class FakeRouter:
        def __init__(self):
            self.routes = []

        def get(self, path):
            def register(fn):
                self.routes.append((path, fn))
                return fn
            return register

        def post(self, path):
            def register(fn):
                self.routes.append((path, fn))
                return fn
            return register

    fake_fastapi = importlib.util.module_from_spec(
        importlib.util.spec_from_loader("fastapi", loader=None))
    fake_fastapi.APIRouter = FakeRouter
    monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)
    spec = importlib.util.spec_from_file_location(
        "mps_backend_api_models", PLUGIN_DIR / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({
        "url": CATALOG_URL,
        "models": {PEAK: {"efforts": ["none", "high"], "output": 65536}},
    }), encoding="utf-8")
    module._catalog_path = lambda: catalog
    import asyncio
    payload = asyncio.run(module.models())
    assert payload["ready"] is True
    assert [row["id"] for row in payload["models"]] == [PEAK]


def test_catalog_fetch_declares_plugin_ua_and_rejects_redirect(monkeypatch):
    import httpx

    calls = {}

    class Redirect:
        status_code = 302

        def raise_for_status(self):
            raise AssertionError("a 3xx must be rejected before raise_for_status")

        def json(self):
            raise AssertionError("a 3xx body must not be parsed")

    def fake_get(url, **kwargs):
        calls["url"] = url
        calls.update(kwargs)
        return Redirect()

    monkeypatch.setattr(httpx, "get", fake_get)
    try:
        ps._fetch_catalog("https://example.test/models")
    except RuntimeError as exc:
        assert "redirect 302" in str(exc)
    else:
        raise AssertionError("expected RuntimeError on a redirect")

    assert calls["follow_redirects"] is False
    assert calls["headers"]["User-Agent"] == f"{ps.PLUGIN_NAME}/{ps.PLUGIN_VERSION} (+hermes-plugin)"


def test_snapshot_uses_the_plugin_data_path(tmp_path, monkeypatch):
    setup()
    ps._LAST_SNAPSHOT = ""
    target = tmp_path / "status.json"
    monkeypatch.setattr(ps, "_snapshot_path", lambda: target)
    ps._write_snapshot({
        "reason": "ok", "model": BASE, "active": PEAK, "phase": "peak",
        "peak": PEAK, "windows": [ps.pw.Window(600, 840, 2.0, frozenset({0, 1, 2, 3, 4}))],
        "source": "auto", "auto": True,
        "catalog_url": CATALOG_URL,
    }, at="2026-12-03T00:00:00+00:00", session_id="s-1")
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["active"] == PEAK
    assert payload["session_id"] == "s-1"
    assert payload["window_ranges"][0]["days"] == [0, 1, 2, 3, 4]


def test_catalog_cache_file_roundtrip(tmp_path, monkeypatch):
    target = tmp_path / "catalog.json"
    monkeypatch.setattr(ps, "_catalog_file_path", lambda: target)
    ps._write_catalog_file(CATALOG_URL, CATALOG)
    loaded = ps._read_catalog_file()
    assert loaded["url"] == CATALOG_URL
    assert loaded["models"][PEAK]["output"] == 65536


def test_version_matches_the_manifest():
    manifest = (PLUGIN_DIR / "plugin.yaml").read_text(encoding="utf-8")
    assert f'version: {ps.PLUGIN_VERSION}' in manifest


# --------------------------------------------------------------------------- stale-tolerant catalog

def test_stale_catalog_still_switches():
    """A day-old catalog is used, not discarded: windows change rarely, silence is worse."""
    ctx = setup()
    old = time.time() - 40 * 3600
    ctx.state.set(ps._STATE_CATALOG, {"fetched_at": old, "url": CATALOG_URL, "models": CATALOG})
    ps._CATALOG_MEMO = (old, CATALOG_URL, CATALOG)
    windows, source = ps.peak_windows(BASE, BASE_URL, PROVIDER)
    assert source == "auto" and len(windows) == 2
    out = ps._eval(tue_peak(), BASE, BASE_URL, PROVIDER)
    assert out["reason"] == "ok" and out["phase"] == "peak"
    assert out["catalog_fetched_at"] == old


def test_failed_refresh_keeps_the_previous_catalog(monkeypatch):
    setup()

    def boom(url):
        raise RuntimeError("provider catalog down")

    monkeypatch.setattr(ps, "_fetch_catalog", boom)
    models = ps._catalog(force=True, base_url=BASE_URL, provider=PROVIDER)
    assert models == CATALOG
    # and the agent still switches on the kept windows
    assert ps._eval(tue_peak(), BASE, BASE_URL, PROVIDER)["phase"] == "peak"


def test_failed_refresh_without_cache_is_empty_not_fatal(monkeypatch):
    ctx = setup()
    ctx.state.set(ps._STATE_CATALOG, None)
    ps._CATALOG_MEMO = (0.0, "", {})
    monkeypatch.setattr(ps, "_read_catalog_file", lambda: {})
    monkeypatch.setattr(ps, "_fetch_catalog", lambda url: (_ for _ in ()).throw(RuntimeError("down")))
    assert ps._catalog(force=True, base_url=BASE_URL, provider=PROVIDER) == {}
    assert ps._eval(tue_peak(), BASE, BASE_URL, PROVIDER)["reason"] == "catalog_missing"


def test_refresh_runs_once_per_day(monkeypatch):
    import contextlib
    ctx = setup(peak_model=OTHER)
    fetched = []
    monkeypatch.setattr(ps, "_catalog", lambda **kwargs: fetched.append(kwargs) or CATALOG)
    monkeypatch.setattr(ps, "_refresh_slot", lambda: contextlib.nullcontext(True))
    assert ps.refresh_catalog_if_due() is False          # fresh: no fetch
    assert fetched == []
    old = time.time() - 25 * 3600
    ctx.state.set(ps._STATE_CATALOG, {"fetched_at": old, "url": CATALOG_URL, "models": CATALOG})
    ps._CATALOG_MEMO = (old, CATALOG_URL, CATALOG)
    assert ps.refresh_catalog_if_due() is True
    assert fetched and fetched[0]["force"] is True


def test_snapshot_carries_effort_and_catalog_age(tmp_path, monkeypatch):
    setup(peak_model=OTHER)
    ps._LAST_SNAPSHOT = ""
    target = tmp_path / "status.json"
    monkeypatch.setattr(ps, "_snapshot_path", lambda: target)
    out = ps._eval(tue_peak(), BASE, BASE_URL, PROVIDER)
    ps._write_snapshot(out, at="2026-12-01T02:00:00+00:00")
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["peak_effort"] == "high"
    assert payload["peak_effort_effective"] == "high"      # muse supports high
    assert payload["catalog_age_hours"] is not None
    assert payload["catalog_fetched_at"] > 0


def test_freshest_catalog_wins_over_older_state(monkeypatch):
    """An explicit /refresh on the settings page reaches the agent on its next request."""
    ctx = setup()
    old = time.time() - 20 * 3600
    ctx.state.set(ps._STATE_CATALOG, {"fetched_at": old, "url": CATALOG_URL, "models": CATALOG})
    ps._CATALOG_MEMO = (old, CATALOG_URL, CATALOG)
    fresh = {
        "fetched_at": time.time(),
        "url": CATALOG_URL,
        "models": {**CATALOG, "new-model": {"efforts": ["low"], "output": 1000,
                                            "multipliers": []}},
    }
    monkeypatch.setattr(ps, "_read_catalog_file", lambda: fresh)
    got = ps._catalog(base_url=BASE_URL, provider=PROVIDER)
    assert "new-model" in got
    assert ps._catalog_fetched_at(CATALOG_URL) == fresh["fetched_at"]
