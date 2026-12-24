from __future__ import annotations

import re

import pytest

from tests.answerer.evaluation.check import EACH, NO_REASON, SEALED, form_problems, pin

FULL = re.compile(r"[0-9a-f]{40}")


def test_the_sealed_set_has_the_planned_size() -> None:
    assert (len(SEALED) * EACH, sum(NO_REASON.values())) == (40, 10)


@pytest.mark.parametrize("name", SEALED)
def test_sealed_labels_are_well_formed(name: str) -> None:
    assert FULL.fullmatch(pin(name))
    assert list(form_problems(name)) == []
