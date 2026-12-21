from __future__ import annotations

import pytest

from git_repository_historian.analysers.models import Analyser
from git_repository_historian.analysers.noise import NONE, NoiseRules
from git_repository_historian.analysers.settings import AnalyserSettings
from git_repository_historian.store.models import Identity, PathKey

RULES = AnalyserSettings().noise_for(Analyser.OWNERSHIP)


@pytest.mark.parametrize(
    ("path", "noise"),
    [
        ("uv.lock", True),
        ("deep/down/package-lock.json", True),
        ("uv.lock.txt", False),
        ("UV.LOCK", False),
        ("vendor/lib.c", True),
        ("src/vendor/lib.c", True),
        ("myvendor/lib.c", False),
        ("vendor", False),
        ("a/node_modules/b/c.js", True),
        ("static/app.min.js", True),
        ("static/app.js", False),
        ("src/main.py", False),
    ],
)
def test_default_path_rules(path: str, noise: bool) -> None:
    assert RULES.path_is_noise(PathKey(path)) is noise


def test_hidden_path_never_noise() -> None:
    assert not RULES.path_is_noise(PathKey(None, "f" * 16))
    assert not NONE.path_is_noise(PathKey("uv.lock"))


def test_literal_brackets_and_question_mark() -> None:
    rules = NoiseRules(("[ab].lock",), ("gen?/x/",), ("a?c",), ())
    assert rules.path_is_noise(PathKey("q/[ab].lock"))
    assert not rules.path_is_noise(PathKey("a.lock"))
    assert rules.path_is_noise(PathKey("gen1/x/file"))
    assert rules.path_is_noise(PathKey("top/gen2/x/deep/file"))
    assert not rules.path_is_noise(PathKey("gen/x/file"))
    assert not rules.path_is_noise(PathKey("gen1/y/x/file"))
    assert rules.path_is_noise(PathKey("abc"))
    assert not rules.path_is_noise(PathKey("ac"))


@pytest.mark.parametrize(
    ("name", "email", "noise"),
    [
        ("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com", True),
        ("Ci [BOT]", None, True),
        (None, "renovate@x.com", True),
        ("Renovate", "someone@x.com", True),
        ("x", "DEPENDABOT@example.com", True),
        ("Bob", "bob@example.com", False),
        ("renovate helper", "helper@x.com", False),
        (None, None, False),
    ],
)
def test_author_rules(name: str | None, email: str | None, noise: bool) -> None:
    assert RULES.author_is_noise(Identity(1, name, email)) is noise
    assert not NONE.author_is_noise(Identity(1, name, email))
