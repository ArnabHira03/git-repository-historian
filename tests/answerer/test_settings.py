from __future__ import annotations

from pathlib import Path

import pytest

from git_repository_historian.answerer.errors import AnswererError, AnswererSettingsError
from git_repository_historian.answerer.models import Shares
from git_repository_historian.answerer.settings import (
    SETTINGS_FILE,
    AnswererSettings,
    load_settings,
    parse_settings,
)
from git_repository_historian.retriever.models import Intent


def test_missing_file_gives_the_planned_defaults(tmp_path: Path) -> None:
    settings = load_settings(tmp_path)
    assert settings == AnswererSettings() == parse_settings("")
    assert (settings.evidence_tokens, settings.reply_tokens) == (2500, 1024)
    assert settings.why_shares == Shares(60, 35, 5)
    assert settings.when_shares == Shares(45, 30, 25)
    assert settings.evolution_shares == Shares(35, 5, 60)


def test_every_key_parsed(tmp_path: Path) -> None:
    path = tmp_path / SETTINGS_FILE
    path.write_text(
        """
[answerer]
evidence_tokens = 6000
reply_tokens = 500
maximum_commits = 20
why_shares = [50, 50, 0]
when_shares = [33.5, 33.5, 33]
evolution_shares = [0, 0, 100]
"""
    )
    path.chmod(0o600)
    assert load_settings(tmp_path) == AnswererSettings(
        6000, 500, 20, Shares(50, 50, 0), Shares(33.5, 33.5, 33), Shares(0, 0, 100)
    )


def test_several_intents_use_the_average_of_their_rows() -> None:
    settings = AnswererSettings()
    assert settings.shares((Intent.WHY_EXISTS,)) == settings.why_shares
    assert settings.shares((Intent.WHY_EXISTS, Intent.WHEN_CHANGED)) == Shares(52.5, 32.5, 15)


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("extra = 1", "answerer.extra"),
        ("evidence_tokens = 199", "answerer.evidence_tokens"),
        ("reply_tokens = true", "answerer.reply_tokens"),
        ("maximum_commits = 0", "answerer.maximum_commits"),
        ("maximum_commits = 100", "answerer.maximum_commits"),
        ("why_shares = 100", "answerer.why_shares"),
        ("why_shares = [50, 50]", "answerer.why_shares"),
        ("when_shares = [60, 50, -10]", "answerer.when_shares"),
        ("when_shares = [60, 30, 5]", "answerer.when_shares"),
        ("evolution_shares = [nan, 50, 50]", "answerer.evolution_shares"),
        ("evolution_shares = [true, 50, 49]", "answerer.evolution_shares"),
    ],
)
def test_bad_settings_refused(line: str, name: str) -> None:
    with pytest.raises(AnswererSettingsError) as caught:
        parse_settings(f"[answerer]\n{line}\n")
    assert name in str(caught.value)
    assert isinstance(caught.value, AnswererError)
