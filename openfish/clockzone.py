import datetime as dt
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .store import connect, reject, settings


def zone(name):
    if name == "UTC":
        return dt.timezone.utc
    m = re.fullmatch(r"UTC([+-])(\d\d):(\d\d)", name)
    if m:
        h, minute = map(int, m.groups()[1:])
        if h <= 14 and minute < 60 and (h < 14 or minute == 0):
            return dt.timezone(
                dt.timedelta(minutes=(h * 60 + minute) * (1 if m[1] == "+" else -1))
            )
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        # Windows embeddable Python can ship without the IANA database.
        # Shanghai has observed UTC+08:00 throughout the current service era.
        if name=="Asia/Shanghai":
            return dt.timezone(dt.timedelta(hours=8),name)
        reject(422, "Unknown timezone; use IANA or UTC+08:00")


def configured_zone(root):
    """The owner-configured zone, falling back to UTC when it cannot be parsed."""
    try:
        with connect(root) as db:
            name = str(settings(db).get("timezone") or "UTC").strip()
    except Exception:
        name = "UTC"
    try:
        return name, zone(name)
    except Exception:
        return "UTC", dt.timezone.utc


def clock_now(root):
    """The one authoritative clock: local time, UTC and epoch seconds.

    The QQ/Linux agent channel had no clock at all, so the model guessed the
    time from stale transcript timestamps and told the user the wrong hour.
    Everything that reports "now" must go through here.
    """
    name, tz = configured_zone(root)
    local = dt.datetime.now(tz)
    utc = local.astimezone(dt.timezone.utc)
    return {
        "timezone": name,
        "local_iso": local.isoformat(timespec="seconds"),
        "local_human": local.strftime("%Y年%m月%d日 %H:%M:%S"),
        "weekday": local.strftime("%A"),
        "utc_iso": utc.isoformat(timespec="seconds"),
        "epoch": int(local.timestamp()),
        "offset": local.strftime("%z"),
    }
