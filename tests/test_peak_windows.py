"""Unit tests for peak_windows (pure stdlib, no Hermes imports).

Run:  venv/Scripts/python.exe -m pytest ~/AppData/Local/hermes/plugins/model-peak-switch/tests -q
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import peak_windows as pw  # noqa: E402

# Verbatim cost.multipliers of deepseek-v4.1-flash from opencode-go /models.
DEEPSEEK_MULTIPLIERS = [{
    "when": {
        "utc_days": {"in": ["mon", "tue", "wed", "thu", "fri"]},
        "any": [
            {"all": [{"utc_hours": {"gte": "01:00"}}, {"utc_hours": {"lt": "04:00"}}]},
            {"all": [{"utc_hours": {"gte": "06:00"}}, {"utc_hours": {"lt": "10:00"}}]},
        ],
    },
    "factor": 2,
}]


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def windows():
    return pw.parse_multipliers(DEEPSEEK_MULTIPLIERS)


def test_parses_two_windows_weekdays():
    got = windows()
    assert len(got) == 2
    assert [(w.start, w.end, w.factor) for w in got] == [
        (60, 240, 2.0), (360, 600, 2.0)]
    assert all(w.days == frozenset({0, 1, 2, 3, 4}) for w in got)


def test_boundaries_are_half_open():
    win = windows()
    # 2026-12-01 is a Tuesday.
    assert pw.is_peak(utc("2026-12-01T00:59"), win) is False
    assert pw.is_peak(utc("2026-12-01T01:00"), win) is True
    assert pw.is_peak(utc("2026-12-01T03:59"), win) is True
    assert pw.is_peak(utc("2026-12-01T04:00"), win) is False
    assert pw.is_peak(utc("2026-12-01T05:59"), win) is False
    assert pw.is_peak(utc("2026-12-01T06:00"), win) is True
    assert pw.is_peak(utc("2026-12-01T09:59"), win) is True
    assert pw.is_peak(utc("2026-12-01T10:00"), win) is False


def test_weekend_is_never_peak():
    win = windows()
    assert pw.is_peak(utc("2026-12-05T02:00"), win) is False  # Saturday
    assert pw.is_peak(utc("2026-12-06T08:00"), win) is False  # Sunday


def test_next_change_inside_then_across_day():
    win = windows()
    assert pw.next_change(utc("2026-12-01T09:30"), win) == utc("2026-12-01T10:00")
    # After the last window of the day the next flip is tomorrow 01:00 UTC.
    assert pw.next_change(utc("2026-12-01T10:00"), win) == utc("2026-12-02T01:00")
    # Friday night -> Monday 01:00: beyond the default 48h horizon, so ask for more.
    assert pw.next_change(utc("2026-12-04T10:00"), win, horizon_hours=100) == utc("2026-12-07T01:00")


def test_no_multipliers_means_no_peak():
    assert pw.parse_multipliers(None) == []
    assert pw.parse_multipliers([]) == []
    assert pw.is_peak(utc("2026-12-01T02:00"), pw.parse_multipliers([])) is False


def test_fractional_factor_below_two_is_not_peak():
    windows_ = pw.parse_multipliers([{
        "when": {"utc_hours": {"gte": "00:00", "lt": "23:59"}}, "factor": 1}])
    assert pw.is_peak(utc("2026-12-01T02:00"), windows_) is False


def test_days_as_string_and_short_tokens():
    assert pw.parse_days("mon-fri") == frozenset({0, 1, 2, 3, 4})
    assert pw.parse_days(["mo", "we"]) == frozenset({0, 2})
    assert pw.parse_days("sat-sun") == frozenset({5, 6})
    assert pw.parse_days("fri-mon") == frozenset({4, 5, 6, 0})
    assert pw.parse_days(None) is None


def test_manual_windows_roundtrip():
    got = pw.parse_manual("mon-fri 01:00-04:00,06:00-10:00 x2")
    assert [(w.start, w.end, w.factor) for w in got] == [(60, 240, 2.0), (360, 600, 2.0)]
    assert all(w.days == frozenset({0, 1, 2, 3, 4}) for w in got)
    # Hours without minutes, daily, custom factor.
    daily = pw.parse_manual("09:00-18:00 x1.5")
    assert daily[0].days is None
    assert daily[0].factor == 1.5
    # Garbage in, nothing out (never an exception).
    assert pw.parse_manual("") == []
    assert pw.parse_manual("ничего полезного") == []


def test_json_roundtrip_preserves_windows():
    win = windows()
    restored = pw.from_json(pw.to_json(win))
    assert restored == win


def test_wrapping_window_covers_past_midnight():
    win = [pw.Window(start=22 * 60, end=2 * 60, factor=2.0, days=None)]
    assert pw.is_peak(utc("2026-12-01T23:30"), win) is True
    assert pw.is_peak(utc("2026-12-01T01:30"), win) is True
    assert pw.is_peak(utc("2026-12-01T02:00"), win) is False


def test_describe_is_localized():
    lines = pw.describe(windows(), "en")
    assert lines[0] == "Mon-Fri 01:00–04:00 UTC ×2"
    assert lines[1] == "Mon-Fri 06:00–10:00 UTC ×2"
    ru = pw.describe(windows(), "ru")
    assert ru[0] == "Пн-Пт 01:00–04:00 UTC ×2"
    # default stays English (catalog-facing)
    assert pw.describe(windows())[0].startswith("Mon-Fri")
    assert pw.days_label(None) == "every day"
    assert pw.days_label(None, "ru") == "ежедневно"
