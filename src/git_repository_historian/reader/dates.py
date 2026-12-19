from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone
from typing import Final

_SECONDS: Final = re.compile(rb"-?[0-9]{1,20}")
_ZONE: Final = re.compile(rb"[+-][0-9]{4,20}")


def read_date(seconds: bytes, zone: bytes) -> datetime | None:
    if _SECONDS.fullmatch(seconds) is None or _ZONE.fullmatch(zone) is None:
        return None
    minutes = int(zone[1:-2]) * 60 + int(zone[-2:])
    try:
        offset = timezone(timedelta(minutes=-minutes if zone[:1] == b"-" else minutes))
    except (OverflowError, ValueError):
        offset = UTC
    try:
        return datetime.fromtimestamp(int(seconds), offset)
    except (OverflowError, OSError, ValueError):
        return None
