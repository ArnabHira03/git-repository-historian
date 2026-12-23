from __future__ import annotations

from pathlib import Path

import pytest

from git_repository_historian.retriever.errors import RetrieverError, RetrieverSettingsError
from git_repository_historian.retriever.settings import (
    SETTINGS_FILE,
    RetrieverSettings,
    load_settings,
    parse_settings,
)


def write(folder: Path, content: str) -> Path:
    path = folder / SETTINGS_FILE
    path.write_text(content)
    path.chmod(0o600)
    return path


def test_missing_file_gives_the_planned_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    settings = load_settings()
    assert settings == load_settings(tmp_path / "none") == RetrieverSettings()
    assert settings.searched_targets == 5
    assert (settings.topic_files, settings.topic_commits) == (3, 2)
    assert settings.topic_commits_with_path == 1
    assert settings.fusion_constant == 20
    assert (settings.batch_commits, settings.maximum_commits) == (20, 100)
    assert settings.minimum_commits == 40
    assert settings.maximum_seconds == 10.0
    assert "because" in settings.reason_words


def test_every_key_parsed(tmp_path: Path) -> None:
    write(
        tmp_path,
        """
[retriever]
searched_targets = 2
topic_files = 4
topic_commits = 5
topic_commits_with_path = 0
fusion_constant = 10
batch_commits = 7
maximum_commits = 30
maximum_seconds = 3
reason_words = ["Due  To", "because", "due to"]
""",
    )
    assert load_settings(tmp_path) == RetrieverSettings(
        searched_targets=2,
        topic_files=4,
        topic_commits=5,
        topic_commits_with_path=0,
        fusion_constant=10,
        batch_commits=7,
        maximum_commits=30,
        maximum_seconds=3.0,
        reason_words=("due to", "because"),
    )


def test_left_out_keys_keep_their_defaults() -> None:
    assert parse_settings("") == RetrieverSettings()
    assert parse_settings("[retriever]\nbatch_commits = 5\n") == RetrieverSettings(batch_commits=5)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("other = 1\n", "unknown key: other"),
        ("retriever = 1\n", "retriever must be a table"),
        ("[retriever]\nextra = 1\n", "unknown key: retriever.extra"),
        ("[retriever]\nsearched_targets = 0\n", "retriever.searched_targets"),
        ("[retriever]\ntopic_files = true\n", "retriever.topic_files"),
        ("[retriever]\ntopic_commits = 0\n", "retriever.topic_commits"),
        ("[retriever]\ntopic_commits_with_path = -1\n", "retriever.topic_commits_with_path"),
        ("[retriever]\nfusion_constant = 0\n", "retriever.fusion_constant"),
        ("[retriever]\nbatch_commits = 2.5\n", "retriever.batch_commits"),
        ("[retriever]\nmaximum_commits = '9'\n", "retriever.maximum_commits"),
        ("[retriever]\nmaximum_seconds = 0\n", "retriever.maximum_seconds"),
        ("[retriever]\nmaximum_seconds = inf\n", "retriever.maximum_seconds"),
        ("[retriever]\nmaximum_seconds = nan\n", "retriever.maximum_seconds"),
        ("[retriever]\nmaximum_seconds = true\n", "retriever.maximum_seconds"),
        ("[retriever]\nreason_words = 'because'\n", "retriever.reason_words"),
        ("[retriever]\nreason_words = []\n", "retriever.reason_words"),
        ("[retriever]\nreason_words = ['--']\n", "retriever.reason_words"),
        ("[retriever]\nreason_words = [1]\n", "retriever.reason_words"),
        ("[retriever]\nbatch_commits = = 2\n", r"not valid TOML (line 2)"),
        ("a = " + "[" * 100_000, "not valid TOML"),
    ],
)
def test_bad_settings_refused(content: str, message: str) -> None:
    with pytest.raises(RetrieverSettingsError) as caught:
        parse_settings(content)
    assert message in str(caught.value)
    assert isinstance(caught.value, RetrieverError)


def test_unsafe_file_refused(tmp_path: Path) -> None:
    write(tmp_path, "[retriever]\n").chmod(0o666)
    with pytest.raises(RetrieverSettingsError, match="changed by other users"):
        load_settings(tmp_path)
