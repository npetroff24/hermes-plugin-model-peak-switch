"""Tests for the request-rewrite layer (model + reasoning + max_tokens), no network.

Run:  venv/Scripts/python.exe -m pytest tests -q --rootdir=tests
"""

from __future__ import annotations

import importlib.util
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "mps_test_pkg", PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
_pkg = importlib.util.module_from_spec(SPEC)
sys.modules["mps_test_pkg"] = _pkg
SPEC.loader.exec_module(_pkg)

ps = sys.modules["mps_test_pkg.peak_switch"]
pw = sys.modules["mps_test_pkg.peak_windows"]

BASE = "deepseek-v4.1-flash"
PEAK = "hy4-flash"
PROVIDER = "opencode-go"

CATALOG = {
    BASE: {"efforts": ["low", "high", "max"], "output": 384000,
           "multipliers": [{
               "when": {"utc_days": {"in": ["mon", "tue", "wed", "thu", "fri"]},
                        "any": [{"all": [{"utc_hours": {"gte": "01:00"}}, {"utc_hours": {"lt": "04:00"}}]},
                                {"all": [{"utc_hours": {"gte": "06:00"}}, {"utc_hours": {"lt": "10:00"}}]}]},
               "factor": 2}]},
    PEAK: {"efforts": ["none", "high"], "output": 65536, "multipliers": []},
}


class StubState:
    def __init__(self):
        self.data = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class StubCtx:
    def __init__(self, settings=None):
        self.settings = dict(settings or {})
        self.state = StubState()

    def get_config(self, key, default=None):
        return self.settings.get(key, default)

    def set_config(self, key, value):
        self.settings[key] = value


def setup(**overrides):
    settings = {
        "peak_provider": PROVIDER, "peak_model": PEAK, "peak_effort": "high",
        "base_provider": PROVIDER, "base_model": BASE, "base_effort": "",
        "windows_source": "auto", "auto_switch": True,
    }
    settings.update(overrides)
    ctx = StubCtx(settings)
    ps.init(ctx)
    ps._WARNED.clear()
    ps._CATALOG_MEMO = (time.time(), ps._catalog_url(), CATALOG)  # no network
    ctx.state.data.pop(ps._STATE_APPLIED, None)
    return ctx


def tue_peak() -> datetime:
    return datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)  # Tuesday 02:00 UTC = peak


def tue_off_peak() -> datetime:
    return datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def body(model=BASE, effort="medium", max_tokens=90000):
    return {"model": model, "messages": [{"role": "user", "content": "hi"}],
            "extra_body": {"reasoning": {"enabled": True, "effort": effort}},
            "max_tokens": max_tokens}


def test_peak_rewrites_model_effort_and_max_tokens():
    setup()
    out = ps.rewrite_request(body(), tue_peak(), provider=PROVIDER)
    assert out is not None
    new, target = out
    assert new["model"] == PEAK
    assert target["phase"] == "peak"
    assert new["extra_body"]["reasoning"]["effort"] == "high"      # clamped for hy4 (none|high)
    assert new["extra_body"]["reasoning"]["enabled"] is True
    assert new["max_tokens"] == 65536                              # hy4 output limit
    assert new["messages"] == body()["messages"]                    # payload untouched otherwise
    assert body()["model"] == BASE                                  # input dict not mutated


def test_off_peak_rewrites_back_without_touching_effort():
    setup()
    out = ps.rewrite_request(body(model=PEAK), tue_off_peak(), provider=PROVIDER)
    assert out is not None
    new, target = out
    assert new["model"] == BASE
    assert target["phase"] == "base"
    # base_effort is empty -> the effort Hermes built stays as-is
    assert new["extra_body"]["reasoning"]["effort"] == "medium"
    assert new["max_tokens"] == 90000


def test_no_rewrite_when_already_on_target_model():
    setup()
    assert ps.rewrite_request(body(model=BASE), tue_off_peak(), provider=PROVIDER) is None
    assert ps.rewrite_request(body(model=PEAK), tue_peak(), provider=PROVIDER) is None


def test_third_model_is_never_overwritten():
    setup()
    assert ps.rewrite_request(body(model="mimo-v2.6-flash"), tue_peak(), provider=PROVIDER) is None


def test_other_provider_is_not_switched():
    setup()
    assert ps.rewrite_request(body(), tue_peak(), provider="some-other-provider") is None


def test_auto_off_disables_rewrite():
    setup(auto_switch=False)
    assert ps.rewrite_request(body(), tue_peak(), provider=PROVIDER) is None
    # /peak off wins over the setting
    setup(auto_switch=True)
    ps._state_set(ps._STATE_AUTO, False)
    assert ps.rewrite_request(body(), tue_peak(), provider=PROVIDER) is None


def test_top_level_reasoning_effort_shape_is_rewritten():
    setup()
    request = {"model": BASE, "reasoning_effort": "medium", "messages": []}
    out = ps.rewrite_request(request, tue_peak(), provider=PROVIDER)
    assert out is not None and out[0]["reasoning_effort"] == "high"


def test_no_reasoning_field_is_invented():
    setup()
    request = {"model": BASE, "messages": []}
    out = ps.rewrite_request(request, tue_peak(), provider=PROVIDER)
    assert out is not None
    assert "reasoning_effort" not in out[0]
    assert "extra_body" not in out[0]


def test_manual_windows_offline():
    setup(windows_source="manual", manual_windows="mon-fri 01:00-04:00,06:00-10:00 x2")
    ps._CATALOG_MEMO = (0.0, "", {})  # force manual path, no catalog needed
    windows, source = ps.peak_windows()
    assert source == "manual"
    assert len(windows) == 2
    assert ps.pw.is_peak(tue_peak(), windows) is True
    assert ps.pw.is_peak(tue_off_peak(), windows) is False


def test_middleware_returns_contract_payload_and_records_state():
    # Manual windows covering the whole day: the middleware reads the real clock, so pin the phase.
    ctx = setup(windows_source="manual", manual_windows="00:00-23:59 x2")
    result = ps.on_llm_request(request=body(), provider=PROVIDER)
    assert isinstance(result, dict) and "request" in result
    assert result["request"]["model"] == PEAK
    assert result["reason"].startswith("peak-switch:")
    applied = ctx.state.data.get(ps._STATE_APPLIED)
    assert applied and applied["model"] == PEAK


def test_middleware_never_raises_on_garbage():
    setup()
    assert ps.on_llm_request(request=None) is None
    assert ps.on_llm_request(request="not a dict") is None
    assert ps.on_llm_request(request={}) is None


def test_check_text_flags_slots():
    setup(language="en")
    text = ps.check_text()
    assert PEAK in text and BASE in text
    assert "result: ready" in text


def test_delegate_and_unmanaged_models_are_never_rewritten():
    setup()
    request = body()
    # The delegate is a different agent: its requests are left alone even if it uses the same id.
    assert ps.rewrite_request(dict(request), tue_peak()) is not None
    assert ps.rewrite_request(dict(request), tue_peak(),
                              agent_model="muse-spark-1.3-contributor") is None
    assert ps.rewrite_request(dict(request), tue_peak(), agent_model=BASE) is not None
    # A main model outside the two slots is the user's own pick: no silent rewrite.
    assert ps.rewrite_request({"model": "gpt-5.2"}, tue_peak()) is None


def test_middleware_receives_agent_model_from_context():
    ctx = setup(windows_source="manual", manual_windows="00:00-23:59 x2")
    assert ps.on_llm_request(request=body(), provider=PROVIDER,
                             model="muse-spark-1.3-contributor") is None
    assert ctx.state.data.get(ps._STATE_APPLIED) is None
    result = ps.on_llm_request(request=body(), provider=PROVIDER, model=BASE)
    assert result["request"]["model"] == PEAK


def test_language_follows_hermes_ui_language(monkeypatch):
    setup()  # language=auto
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "en")
    assert ps.status_text().startswith("Status:")
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "ru-RU")
    assert ps.status_text().startswith("Статус:")


def test_language_setting_overrides_hermes(monkeypatch):
    setup(language="ru")
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "en")
    assert ps.status_text().startswith("Статус:")
    setup(language="en")
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "ru")
    assert ps.status_text().startswith("Status:")


def test_help_and_commands_are_localized(monkeypatch):
    setup()
    monkeypatch.setattr(ps, "_hermes_ui_language", lambda: "en")
    assert "/peak — short status" in ps.handle_command("help")
    setup(language="ru")
    assert "/peak — короткий статус" in ps.handle_command("help")
    assert ps.handle_command("off").startswith("автопереключение")
    setup(language="en")
    assert ps.handle_command("off").startswith("auto switch")
