"""Pure-stdlib peak-window math for model-peak-switch.

No Hermes imports here on purpose: this module is unit-testable with a bare python3.

A peak window is a `Window`: a UTC time-of-day range, on a set of weekdays (None = every
day), with the provider's multiplier `factor` (> 1 = peak).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_LABELS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
DAY_LABELS_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_EVERY_DAY = {"en": "every day", "ru": "ежедневно"}

_DAY_INDEX = {name: i for i, name in enumerate(DAY_NAMES)}
for _name, _i in tuple(_DAY_INDEX.items()):
    _DAY_INDEX[_name[:2]] = _i

_RANGE_RE = re.compile(r"(\d{1,2}(?::\d{2})?)\s*-\s*(\d{1,2}(?::\d{2})?)")
_DAYS_TOKEN_RE = re.compile(
    r"((?:mon|tue|wed|thu|fri|sat|sun)(?:\s*-\s*(?:mon|tue|wed|thu|fri|sat|sun))?)", re.I)
_FACTOR_RE = re.compile(r"[xх*×]\s*(\d+(?:[.,]\d+)?)", re.I)


@dataclass(frozen=True)
class Window:
    """One UTC time-of-day range with the multiplier that applies inside it."""

    start: int                      # minutes from 00:00 UTC, inclusive
    end: int                        # minutes from 00:00 UTC, exclusive
    factor: float = 2.0
    days: frozenset[int] | None = None  # weekday indices (0=Mon); None = every day

    def covers_day(self, weekday: int) -> bool:
        return self.days is None or weekday in self.days

    def covers_minute(self, minute: int) -> bool:
        if self.start <= self.end:
            return self.start <= minute < self.end
        return minute >= self.start or minute < self.end  # range wraps past midnight


def hhmm_to_minutes(value) -> int | None:
    """``"01:00"`` / ``"1"`` / ``1.5`` -> minutes from midnight; None when unparseable."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        hours = float(value)
        if 0 <= hours <= 24:
            return min(int(round(hours * 60)), 24 * 60)
        return None
    text = str(value).strip()
    if not text:
        return None
    if ":" in text:
        hh, _, mm = text.partition(":")
    else:
        hh, mm = text, "0"
    try:
        hours, minutes = int(hh), int(mm or 0)
    except ValueError:
        return None
    if not (0 <= hours <= 24 and 0 <= minutes < 60):
        return None
    return min(hours * 60 + minutes, 24 * 60)


def parse_days(spec) -> frozenset[int] | None:
    """Weekday set from ``{"in": ["mon", ...]}``, a list, or ``"mon-fri"``. None = every day."""
    if spec is None:
        return None
    if isinstance(spec, dict):
        for key in ("in", "any_of", "list", "value"):
            if key in spec:
                return parse_days(spec[key])
        return None
    if isinstance(spec, str):
        tokens = [tok for tok in re.split(r"[,\s]+", spec.strip().lower()) if tok]
    elif isinstance(spec, (list, tuple, set, frozenset)):
        tokens = [str(tok).strip().lower() for tok in spec]
    else:
        return None
    out: set[int] = set()
    for token in tokens:
        span = re.fullmatch(r"([a-z]{2,3})\s*-\s*([a-z]{2,3})", token)
        if span:
            first = _DAY_INDEX.get(span.group(1)[:3])
            last = _DAY_INDEX.get(span.group(2)[:3])
            if first is None or last is None:
                return None
            if first <= last:
                out.update(range(first, last + 1))
            else:
                out.update(list(range(first, 7)) + list(range(0, last + 1)))
            continue
        idx = _DAY_INDEX.get(token[:3])
        if idx is None:
            return None
        out.add(idx)
    return frozenset(out) if out else None


def _hour_bounds(node) -> tuple[int | None, int | None]:
    hours = node.get("utc_hours") if isinstance(node, dict) else None
    if not isinstance(hours, dict):
        return (None, None)
    return (hhmm_to_minutes(hours.get("gte")), hhmm_to_minutes(hours.get("lt")))


def _hour_ranges(node):
    """Yield ``(start, end)`` minute pairs from a multiplier condition tree."""
    if not isinstance(node, dict):
        return
    if "any" in node:
        for sub in node.get("any") or []:
            yield from _hour_ranges(sub)
        return
    if "all" in node:
        start = end = None
        for sub in node.get("all") or []:
            first, last = _hour_bounds(sub)
            if first is not None and start is None:
                start = first
            if last is not None and end is None:
                end = last
        if start is None:
            start = 0
        if end is None:
            end = 24 * 60
        yield (start, end)
        return
    first, last = _hour_bounds(node)
    if first is not None and last is not None:
        yield (first, last)


def parse_multipliers(multipliers, default_factor: float = 2.0) -> list[Window]:
    """Peak windows from a model's ``cost.multipliers`` list (opencode ``/models`` shape)."""
    windows: list[Window] = []
    for entry in multipliers or []:
        if not isinstance(entry, dict):
            continue
        try:
            factor = float(entry.get("factor", default_factor) or 0)
        except (TypeError, ValueError):
            continue
        when = entry.get("when")
        if when is None:
            when = {}
        if not isinstance(when, dict):
            continue
        days = parse_days(when["utc_days"]) if when.get("utc_days") is not None else None
        for start, end in _hour_ranges(when):
            windows.append(Window(start=start, end=end, factor=factor, days=days))
    return windows


def parse_manual(text: str) -> list[Window]:
    """Manual windows, e.g. ``"mon-fri 01:00-04:00,06:00-10:00 x2"`` (UTC unless stated)."""
    if not text or not str(text).strip():
        return []
    lowered = str(text).lower()
    days = None
    days_match = _DAYS_TOKEN_RE.search(lowered)
    if days_match:
        days = parse_days(days_match.group(1))
    factor = 2.0
    factor_match = _FACTOR_RE.search(lowered)
    if factor_match:
        try:
            factor = float(factor_match.group(1).replace(",", "."))
        except ValueError:
            factor = 2.0
    windows: list[Window] = []
    for match in _RANGE_RE.finditer(lowered):
        start = hhmm_to_minutes(match.group(1))
        end = hhmm_to_minutes(match.group(2))
        if start is None or end is None or start == end:
            continue
        windows.append(Window(start=start, end=end, factor=factor, days=days))
    return windows


def active_window(now: datetime, windows) -> Window | None:
    """The first window covering *now* (UTC-normalised), else None."""
    moment = now.astimezone(timezone.utc)
    weekday = moment.weekday()
    minute = moment.hour * 60 + moment.minute
    for window in windows or ():
        if window.covers_day(weekday) and window.covers_minute(minute):
            return window
    return None


def is_peak(now: datetime, windows) -> bool:
    window = active_window(now, windows)
    return bool(window and window.factor > 1)


def next_change(now: datetime, windows, horizon_hours: int = 48) -> datetime | None:
    """First whole minute after *now* where peak/off-peak flips (None inside the horizon)."""
    moment = now.astimezone(timezone.utc).replace(second=0, microsecond=0)
    current = is_peak(moment, windows)
    for step in range(1, max(1, horizon_hours) * 60 + 1):
        candidate = moment + timedelta(minutes=step)
        if is_peak(candidate, windows) != current:
            return candidate
    return None


def _fmt_minutes(minutes: int) -> str:
    minutes %= 24 * 60
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _num(value: float) -> str:
    return f"{value:g}"


def days_label(days: frozenset[int] | None, lang: str = "en") -> str:
    labels = DAY_LABELS if lang == "ru" else DAY_LABELS_EN
    if days is None or len(days) == 7:
        return _EVERY_DAY.get(lang, _EVERY_DAY["en"])
    ordered = sorted(days)
    if len(ordered) >= 3 and ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"{labels[ordered[0]]}-{labels[ordered[-1]]}"
    return ",".join(labels[i] for i in ordered)


def describe(windows, lang: str = "en") -> list[str]:
    """Human lines like ``Mon-Fri 01:00–04:00 UTC ×2`` (``Пн-Пт`` for ``lang="ru"``)."""
    lines: list[str] = []
    for window in windows or ():
        lines.append(f"{days_label(window.days, lang)} {_fmt_minutes(window.start)}–"
                     f"{_fmt_minutes(window.end)} UTC ×{_num(window.factor)}")
    return lines


def to_json(windows) -> list[dict]:
    return [{"start": w.start, "end": w.end, "factor": w.factor,
             "days": sorted(w.days) if w.days is not None else None} for w in windows or ()]


def from_json(raw) -> list[Window]:
    out: list[Window] = []
    for item in raw or ():
        if not isinstance(item, dict):
            continue
        try:
            start, end = int(item["start"]), int(item["end"])
            factor = float(item.get("factor", 2.0))
        except (KeyError, TypeError, ValueError):
            continue
        days = item.get("days")
        out.append(Window(start=start, end=end, factor=factor,
                          days=frozenset(int(d) for d in days) if days is not None else None))
    return out
