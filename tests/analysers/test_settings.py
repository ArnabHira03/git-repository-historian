from __future__ import annotations

import os
from pathlib import Path

import pytest

from git_repository_historian.analysers.errors import AnalyserSettingsError
from git_repository_historian.analysers.models import Analyser, NoiseKind
from git_repository_historian.analysers.settings import (
    DEFAULT_LEAVE_OUT,
    DEFAULT_NOISE,
    SETTINGS_FILE,
    AnalyserSettings,
    DependencyChangeRules,
    DetectorRules,
    LargeChangeRules,
    ModuleSplitRules,
    OwnershipShiftRules,
    RestructureRules,
    load_settings,
    parse_ignore_list,
    parse_settings,
)

FIRST = "a" * 40
SECOND = "B" * 64


def write(folder: Path, name: str, content: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(content)
    path.chmod(0o600)
    return path


def test_missing_file_gives_defaults(tmp_path: Path) -> None:
    assert load_settings(tmp_path / "none") == AnalyserSettings()
    settings = AnalyserSettings()
    assert settings.noise is DEFAULT_NOISE
    assert settings.leave_out is DEFAULT_LEAVE_OUT
    assert settings.release_tags.fullmatch("v1.2.3")
    assert not settings.release_tags.fullmatch("notes")
    assert settings.release_tags.fullmatch("gson-parent-2.10.1")
    assert not settings.release_tags.fullmatch("v2.34.0.dev1")
    assert not settings.release_tags.fullmatch("gson-1.0-rc1")


def test_default_folder_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert load_settings() == AnalyserSettings()


def test_every_key_parsed(tmp_path: Path) -> None:
    write(tmp_path, "ignore-revs", f"# list\n\n{FIRST}  # big format\n{SECOND}\n")
    write(
        tmp_path,
        SETTINGS_FILE,
        """
[analysers]
half_life_days = 30
bulk_files = 7
ignore_commits_file = "ignore-revs"
release_tags = 'release-\\d+'
[analysers.noise]
folders = ["third_party/"]
authors = ["robot"]
[analysers.leave_out]
ownership = ["lockfiles"]
revert = ["authors"]
""",
    )
    settings = load_settings(tmp_path)
    assert settings.half_life_days == 30.0
    assert settings.bulk_files == 7
    assert settings.ignored_commits == frozenset({FIRST, SECOND.lower()})
    assert settings.release_tags.fullmatch("release-4")
    assert settings.noise[NoiseKind.FOLDERS] == ("third_party/",)
    assert settings.noise[NoiseKind.AUTHORS] == ("robot",)
    assert settings.noise[NoiseKind.LOCKFILES] == DEFAULT_NOISE[NoiseKind.LOCKFILES]
    assert settings.leave_out[Analyser.OWNERSHIP] == frozenset({NoiseKind.LOCKFILES})
    assert settings.leave_out[Analyser.REVERT] == frozenset({NoiseKind.AUTHORS})
    assert settings.leave_out[Analyser.COCHANGE] == frozenset(NoiseKind)


def test_float_half_life_and_absolute_ignore_path(tmp_path: Path) -> None:
    path = write(tmp_path / "elsewhere", "revs", f"{FIRST}\n")
    settings = parse_settings(
        f'[analysers]\nhalf_life_days = 0.5\nignore_commits_file = "{path}"\n', tmp_path / "s"
    )
    assert settings.half_life_days == 0.5
    assert settings.ignored_commits == frozenset({FIRST})


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("other = 1\n", "unknown key: other"),
        ("[analysers]\nextra = 1\n", "unknown key: analysers.extra"),
        ("analysers = 1\n", "analysers must be a table"),
        ("[analysers]\nhalf_life_days = true\n", "analysers.half_life_days"),
        ("[analysers]\nhalf_life_days = 0\n", "analysers.half_life_days"),
        ("[analysers]\nhalf_life_days = inf\n", "analysers.half_life_days"),
        ("[analysers]\nhalf_life_days = '3'\n", "analysers.half_life_days"),
        ("[analysers]\nbulk_files = true\n", "analysers.bulk_files"),
        ("[analysers]\nbulk_files = 0\n", "analysers.bulk_files"),
        ("[analysers]\nbulk_files = 2.5\n", "analysers.bulk_files"),
        ("[analysers]\nignore_commits_file = 3\n", "analysers.ignore_commits_file"),
        ("[analysers]\nignore_commits_file = 'missing'\n", "missing was not found"),
        ("[analysers]\nrelease_tags = '('\n", "analysers.release_tags"),
        ("[analysers]\nrelease_tags = 'v?'\n", "analysers.release_tags"),
        ("[analysers]\nrelease_tags = 4\n", "analysers.release_tags"),
        ("[analysers]\nnoise = 1\n", "analysers.noise"),
        ("[analysers.noise]\nfolders = ['vendor']\n", "analysers.noise.folders"),
        ("[analysers.noise]\nfolders = ['/']\n", "analysers.noise.folders"),
        ("[analysers.noise]\nfiles = ['']\n", "analysers.noise.files"),
        ("[analysers.noise]\nfiles = 'x'\n", "analysers.noise.files"),
        ("[analysers.noise]\nsecrets = ['x']\n", "analysers.noise.secrets"),
        ("[analysers.leave_out]\nblame = []\n", "analysers.leave_out.blame"),
        ("[analysers.leave_out]\nownership = ['tests']\n", "analysers.leave_out.ownership"),
        ("[analysers.leave_out]\nownership = [1]\n", "analysers.leave_out.ownership"),
        ("[analysers]\ndetectors = 1\n", "analysers.detectors must be a table"),
        ("[analysers.detectors]\nblame = {}\n", "unknown key: analysers.detectors.blame"),
        ("[analysers.detectors]\nrestructure = 1\n", "detectors.restructure must be a table"),
        (
            "[analysers.detectors.large_change]\nwidth = 1\n",
            "unknown key: analysers.detectors.large_change.width",
        ),
        ("[analysers.detectors.large_change]\ncutoff = 0\n", "large_change.cutoff"),
        ("[analysers.detectors.large_change]\ncutoff = nan\n", "large_change.cutoff"),
        ("[analysers.detectors.large_change]\nminimum_lines = -1\n", "minimum_lines"),
        ("[analysers.detectors.large_change]\nminimum_commits = 0\n", "minimum_commits"),
        ("[analysers.detectors.large_change]\nminimum_files = true\n", "minimum_files"),
        ("[analysers.detectors.restructure]\nshare = 1.5\n", "restructure.share"),
        ("[analysers.detectors.restructure]\nrenames = 0\n", "restructure.renames"),
        ("[analysers.detectors.module_split]\nnew_folders = 1\n", "new_folders"),
        ("[analysers.detectors.dependency_change]\nmanifests = ['']\n", "manifests"),
        ("[analysers.detectors.ownership_shift]\nwindow_days = 0\n", "window_days"),
        ("[analysers.detectors.ownership_shift]\nminimum_share = 0\n", "minimum_share"),
    ],
)
def test_bad_settings_refused(tmp_path: Path, content: str, message: str) -> None:
    with pytest.raises(AnalyserSettingsError, match=message.replace(".", r"\.")):
        parse_settings(content, tmp_path)


def test_detector_rules_parsed(tmp_path: Path) -> None:
    assert AnalyserSettings().detectors == DetectorRules()
    settings = parse_settings(
        """
[analysers.detectors.large_change]
cutoff = 3
minimum_lines = 0
minimum_commits = 40
[analysers.detectors.restructure]
some_renames = 3
share = 1
[analysers.detectors.module_split]
new_folders = 3
[analysers.detectors.dependency_change]
manifests = ["deps.txt"]
[analysers.detectors.ownership_shift]
window_days = 90
minimum_share = 0.5
""",
        tmp_path,
    )
    assert settings.detectors == DetectorRules(
        LargeChangeRules(cutoff=3.0, minimum_lines=0, minimum_files=20, minimum_commits=40),
        RestructureRules(renames=10, some_renames=3, share=1.0),
        ModuleSplitRules(new_folders=3),
        DependencyChangeRules(("deps.txt",)),
        OwnershipShiftRules(window_days=90, minimum_share=0.5, minimum_commits=10),
    )


def test_invalid_toml_names_line(tmp_path: Path) -> None:
    with pytest.raises(AnalyserSettingsError, match=r"not valid TOML \(line 3\)"):
        parse_settings("[analysers]\nbulk_files = 3\nhalf_life_days = = 2\n", tmp_path)


def test_ignore_list_parsing() -> None:
    content = f"# heading\n\n  {SECOND}  \n{FIRST} # reformat\n"
    assert parse_ignore_list(content) == frozenset({FIRST, SECOND.lower()})
    with pytest.raises(AnalyserSettingsError, match="line 3"):
        parse_ignore_list(f"{FIRST}\n\nabc123\n")
    with pytest.raises(AnalyserSettingsError, match="line 1"):
        parse_ignore_list("a" * 41)


def test_unsafe_file_refused(tmp_path: Path) -> None:
    path = write(tmp_path, SETTINGS_FILE, "[analysers]\n")
    path.chmod(0o666)
    with pytest.raises(AnalyserSettingsError, match="changed by other users"):
        load_settings(tmp_path)


def test_unsafe_ignore_file_refused(tmp_path: Path) -> None:
    write(tmp_path, "revs", f"{FIRST}\n").chmod(0o622)
    with pytest.raises(AnalyserSettingsError, match="changed by other users"):
        parse_settings("[analysers]\nignore_commits_file = 'revs'\n", tmp_path)


def test_folder_and_large_and_binary_files_refused(tmp_path: Path) -> None:
    (tmp_path / "a" / SETTINGS_FILE).mkdir(parents=True)
    with pytest.raises(AnalyserSettingsError, match="could not be read"):
        load_settings(tmp_path / "a")
    write(tmp_path / "b", SETTINGS_FILE, "#" * (1024 * 1024 + 1))
    with pytest.raises(AnalyserSettingsError, match="too large"):
        load_settings(tmp_path / "b")
    folder = tmp_path / "c"
    folder.mkdir()
    (folder / SETTINGS_FILE).write_bytes(b"\xff\xfe")
    os.chmod(folder / SETTINGS_FILE, 0o600)
    with pytest.raises(AnalyserSettingsError, match="could not be read"):
        load_settings(folder)


def test_noise_for_follows_leave_out() -> None:
    settings = AnalyserSettings()
    ownership = settings.noise_for(Analyser.OWNERSHIP)
    assert ownership.lockfiles == DEFAULT_NOISE[NoiseKind.LOCKFILES]
    assert ownership.folders == DEFAULT_NOISE[NoiseKind.FOLDERS]
    assert ownership.files == DEFAULT_NOISE[NoiseKind.FILES]
    assert ownership.authors == DEFAULT_NOISE[NoiseKind.AUTHORS]
    quiet = settings.noise_for(Analyser.DEPENDENCY_CHANGE)
    assert (quiet.lockfiles, quiet.folders, quiet.files, quiet.authors) == ((), (), (), ())
    custom = parse_settings("[analysers.leave_out]\nownership = ['authors']\n", Path("."))
    rules = custom.noise_for(Analyser.OWNERSHIP)
    assert rules.lockfiles == ()
    assert rules.authors == DEFAULT_NOISE[NoiseKind.AUTHORS]
