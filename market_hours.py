"""Trading-session awareness — answers "is this market open right now, and is
this quote live or stale?" without pulling in any dependency.

All market times are evaluated in Asia/Shanghai (+08, no DST) because the plugin
targets a Chinese-speaking user; that also happens to make US sessions simple
(21:30–04:00 next day in summer, 22:30–05:00 in winter).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

CN_TZ = timezone(timedelta(hours=8))


@dataclass(frozen=True)
class Session:
    """Open/close windows in local (CN) time; empty windows = always open."""
    market: str
    label: str
    windows: tuple[tuple[time, time], ...]
    weekend_open: bool = False
    calendar: str = "cn"      # which holiday list applies; "none" = 7x24


@dataclass(frozen=True)
class HolidayRule:
    """Recurring CN public holiday, expressed as (month, day range) or fixed month/day.

    Only the recurring *rule* is encoded, not a year table: lunar holidays (春节/中秋)
    move each year, so they are listed explicitly per year in ``CN_LUNAR_HOLIDAYS``.
    """
    month: int
    start: int
    end: int

    def covers(self, day: date) -> bool:
        return day.month == self.month and self.start <= day.day <= self.end


# Fixed-date CN public holidays the exchange always closes for.
CN_FIXED_HOLIDAYS = (
    HolidayRule(1, 1, 1),      # 元旦
    HolidayRule(5, 1, 3),      # 劳动节
    HolidayRule(10, 1, 7),     # 国庆
)

# Lunar-calendar closures, listed per year (dates are the real exchange closures).
CN_LUNAR_HOLIDAYS: dict[int, tuple[str, ...]] = {
    2026: ("2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
           "2026-02-23", "2026-02-24", "2026-04-06", "2026-06-19", "2026-09-25"),
    2027: ("2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11",
           "2027-02-12", "2027-04-05", "2027-06-09", "2027-09-15"),
}

# Market-specific one-offs (HK has its own set; US federal holidays for the NYSE are
# approximated by the same federal list — a US holiday we miss only means we keep
# showing last-close prices, not that we invent data).
HK_EXTRA_CLOSURES: dict[int, tuple[str, ...]] = {
    2026: ("2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03",
           "2026-04-06", "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01",
           "2026-10-01", "2026-10-19", "2026-12-25"),
}


def is_holiday(day: date, calendar: str = "cn") -> bool:
    """True when the exchange is closed for a public holiday."""
    if calendar == "none":
        return False
    key = day.isoformat()
    if calendar == "cn":
        if any(rule.covers(day) for rule in CN_FIXED_HOLIDAYS):
            return True
        return key in CN_LUNAR_HOLIDAYS.get(day.year, ())
    if calendar == "hk":
        return key in HK_EXTRA_CLOSURES.get(day.year, ())
    return False


SESSIONS: dict[str, Session] = {
    # A股沪深: 09:30-11:30 / 13:00-15:00 连续竞价
    "a": Session("a", "A股", ((time(9, 30), time(11, 30)), (time(13, 0), time(15, 0))), calendar="cn"),
    # 港股: 09:30-12:00 / 13:00-16:00
    "hk": Session("hk", "港股", ((time(9, 30), time(12, 0)), (time(13, 0), time(16, 0))), calendar="hk"),
    # 美股 (夏令时): 21:30-04:00 (+08); holidays are not tracked — see note above
    "us": Session("us", "美股", ((time(21, 30), time(23, 59, 59)), (time(0, 0), time(4, 0))), calendar="none"),
    "crypto": Session("crypto", "加密", (), weekend_open=True, calendar="none"),   # 7x24
    "fund": Session("fund", "场外基金", ((time(9, 30), time(15, 0)),), calendar="cn"),  # 净值 15:00 后更新
}


def market_state(market: str, now: datetime | None = None) -> dict[str, str]:
    """{'open': bool, 'label': str, 'note': str} for one market key."""
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    sess = SESSIONS.get(market)
    if sess is None:
        return {"open": True, "label": market, "note": "unknown market — assuming live"}
    if not sess.windows:
        return {"open": True, "label": sess.label, "note": "7x24"}
    if is_holiday(now.date(), sess.calendar):
        return {"open": False, "label": sess.label, "note": f"{sess.label} 节假日休市"}
    if now.weekday() >= 5 and not sess.weekend_open:
        return {"open": False, "label": sess.label, "note": "周末休市"}
    is_open = any(start <= now.time() < end for start, end in sess.windows)
    if is_open:
        return {"open": True, "label": sess.label, "note": "交易中"}
    nxt = _next_open(sess, now)
    return {"open": False, "label": sess.label,
            "note": f"休市中（{sess.label} {'、'.join(f'{a:%H:%M}-{b:%H:%M}' for a, b in sess.windows)}）"
                    + (f"，下次开盘 {nxt:%m-%d %H:%M}" if nxt else "")}


def _next_open(sess: Session, now: datetime) -> datetime | None:
    """Next session start at/after ``now`` (best effort, looks ahead 10 days for holidays)."""
    for day in range(10):
        d = now + timedelta(days=day)
        if d.weekday() >= 5 and not sess.weekend_open:
            continue
        if is_holiday(d.date(), sess.calendar):
            continue
        for start, _end in sess.windows:
            cand = d.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
            if cand > now:
                return cand
    return None


def any_market_open(markets: set[str], now: datetime | None = None) -> bool:
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    return any(market_state(m, now)["open"] for m in markets if m)


def describe_now(now: datetime | None = None) -> str:
    """One line summarising which tracked markets are open — used in digests."""
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    bits = []
    for key in ("a", "hk", "us", "fund", "crypto"):
        st = market_state(key, now)
        bits.append(f"{st['label']}{'🟢' if st['open'] else '⚪'}")
    return f"{now:%m-%d %H:%M} " + " ".join(bits)


def is_stale(as_of: str | None, market: str, now: datetime | None = None) -> bool:
    """True when a quote timestamp shows it is not from the current session."""
    if not as_of:
        return False
    now = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    stamp = _parse_stamp(as_of)
    if stamp is None:
        return False
    age = now - stamp
    # a live feed inside the session updates within minutes; allow generous slack
    limit = timedelta(hours=4) if market in ("a", "hk") else timedelta(hours=30)
    if market == "crypto":
        limit = timedelta(hours=2)
    return age > limit


def _parse_stamp(raw: str) -> datetime | None:
    raw = str(raw).strip()
    for fmt, n in (
        ("%Y%m%d%H%M%S", 14),
        ("%Y/%m/%d %H:%M:%S", 19),
        ("%Y-%m-%d %H:%M:%S", 19),
        ("%Y-%m-%d", 10),
        ("%Y-%m-%d %H:%M", 16),
    ):
        if len(raw) < n:
            continue
        try:
            return datetime.strptime(raw[:n], fmt).replace(tzinfo=CN_TZ)
        except ValueError:
            continue
    return None
