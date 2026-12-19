from __future__ import annotations

from datetime import timedelta

import pytest

from git_repository_historian.reader.dates import read_date


@pytest.mark.parametrize(
    ("zone", "offset"),
    [
        (b"+0000", timedelta(0)),
        (b"+0530", timedelta(hours=5, minutes=30)),
        (b"-0800", timedelta(hours=-8)),
        (b"+51800", timedelta(0)),
        (b"+9999", timedelta(0)),
        (b"-" + b"9" * 20, timedelta(0)),
    ],
)
def test_date_keeps_its_moment_and_any_usable_zone(zone: bytes, offset: timedelta) -> None:
    date = read_date(b"1313584730", zone)
    assert date is not None
    assert date.timestamp() == 1313584730
    assert date.utcoffset() == offset


@pytest.mark.parametrize(
    ("seconds", "zone"),
    [(b"", b"+0000"), (b"12x", b"+0000"), (b"12", b"0000"), (b"12", b"+00"), (b"9" * 20, b"+0000")],
)
def test_unreadable_date_is_refused(seconds: bytes, zone: bytes) -> None:
    assert read_date(seconds, zone) is None
