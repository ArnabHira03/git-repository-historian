from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from git_repository_historian.analysers.models import Analyser


class Kind(StrEnum):
    MANIFEST = "manifest"
    VENDORED = "vendored"
    CI = "ci"


@dataclass(frozen=True, slots=True)
class Judged:
    commit: str
    event: bool
    reason: str
    kind: Kind | None = None


@dataclass(frozen=True, slots=True)
class Shift:
    after: tuple[str, ...]
    first_year: int
    last_year: int
    event: bool
    reason: str


@dataclass(frozen=True, slots=True)
class Release:
    name: str
    event: bool
    reason: str


@dataclass(frozen=True, slots=True)
class Labels:
    pin: str
    commits: dict[Analyser, tuple[Judged, ...]]
    dependencies: tuple[Judged, ...]
    shifts: tuple[Shift, ...]
    releases: tuple[Release, ...]


COMMIT_DETECTORS: Final = (
    Analyser.LARGE_CHANGE,
    Analyser.REVERT,
    Analyser.RESTRUCTURE,
    Analyser.MODULE_SPLIT,
)


def yes(commit: str, reason: str, kind: Kind | None = None) -> Judged:
    return Judged(commit, True, reason, kind)


def no(commit: str, reason: str) -> Judged:
    return Judged(commit, False, reason)


def _tags(names: str, reason: str, *, event: bool = True) -> tuple[Release, ...]:
    return tuple(Release(name, event, reason) for name in names.split())


_REQUESTS_TAGS: Final = (
    "2.0 v0.10.0 v0.10.1 v0.10.2 v0.10.3 v0.10.4 v0.10.5 v0.10.6 v0.10.7 v0.10.8 v0.11.1 "
    "v0.12.0 v0.12.1 v0.13.0 v0.13.1 v0.13.2 v0.13.3 v0.13.4 v0.13.5 v0.13.6 v0.13.7 v0.13.9 "
    "v0.14.0 v0.14.1 v0.14.2 v0.2.0 v0.2.1 v0.2.2 v0.2.3 v0.2.4 v0.3.0 v0.3.1 v0.3.2 v0.3.3 "
    "v0.3.4 v0.4.0 v0.4.1 v0.5.0 v0.5.1 v0.6.0 v0.6.1 v0.6.2 v0.6.3 v0.6.4 v0.6.5 v0.6.6 "
    "v0.7.0 v0.7.1 v0.7.2 v0.7.3 v0.7.4 v0.7.5 v0.7.6 v0.8.0 v0.8.1 v0.8.2 v0.8.3 v0.8.4 "
    "v0.8.5 v0.8.6 v0.8.7 v0.8.8 v0.8.9 v0.9.0 v0.9.1 v0.9.3 v1.0.0 v1.0.1 v1.0.2 v1.0.3 "
    "v1.0.4 v1.1.0 v1.2.0 v1.2.1 v1.2.2 v1.2.3 v2.0 v2.0.0 v2.0.1 v2.1.0 v2.10.0 v2.11.0 "
    "v2.11.1 v2.12.0 v2.12.1 v2.12.2 v2.12.3 v2.12.4 v2.12.5 v2.13.0 v2.14.0 v2.14.1 v2.14.2 "
    "v2.15.0 v2.15.1 v2.16.0 v2.16.1 v2.16.2 v2.16.3 v2.16.4 v2.16.5 v2.17.0 v2.17.1 v2.17.3 "
    "v2.18.0 v2.18.1 v2.18.2 v2.18.3 v2.18.4 v2.19.0 v2.19.1 v2.2.0 v2.2.1 v2.20.0 v2.20.1 "
    "v2.21.0 v2.22.0 v2.24.0 v2.25.0 v2.25.1 v2.26.0 v2.27.0 v2.27.1 v2.28.0 v2.28.1 v2.28.2 "
    "v2.29.0 v2.3.0 v2.30.0 v2.31.0 v2.32.0 v2.32.1 v2.32.2 v2.32.3 v2.32.4 v2.32.5 v2.33.0 "
    "v2.33.1 v2.34.0 v2.34.1 v2.34.2 v2.4.0 v2.4.1 v2.4.2 v2.4.3 v2.5.0 v2.5.1 v2.5.2 v2.5.3 "
    "v2.6.0 v2.6.1 v2.6.2 v2.7.0 v2.8.0 v2.8.1 v2.9.0 v2.9.1 v2.9.2"
)

_GSON_TAGS: Final = (
    "gson-parent-2.10 gson-parent-2.10.1 gson-parent-2.11.0 gson-parent-2.12.0 "
    "gson-parent-2.12.1 gson-parent-2.13.0 gson-parent-2.13.1 gson-parent-2.13.2 "
    "gson-parent-2.14.0 gson-parent-2.15.0 gson-parent-2.4 gson-parent-2.5 gson-parent-2.6 "
    "gson-parent-2.6.1 gson-parent-2.6.2 gson-parent-2.7 gson-parent-2.8.0 gson-parent-2.8.1 "
    "gson-parent-2.8.2 gson-parent-2.8.3 gson-parent-2.8.4 gson-parent-2.8.5 gson-parent-2.8.6 "
    "gson-parent-2.8.7 gson-parent-2.8.8 gson-parent-2.8.9 gson-parent-2.9.0 gson-parent-2.9.1"
)

_NOT_LARGE = "large only in generated, image, certificate or history data"
_SWEEP = "change swept across the code"
_WORDING = "only comments, typos or links"
_MOVED = "files moved, not changed"
_NOT_CODE = "only CI, editor or documentation site files"
_REVERT = "undoes an earlier change"
_SQUASHED = "squashed pull request that contains a revert of its own work"
_MOVE = "moving or renaming files is the purpose"
_BOT = "dependency bump by a bot"
_ACTION = "CI action or hook bump"
_VENDOR = "vendored library updated"
_DECLARED = "declared dependencies or build plugins changed"
_OWN = "own version, packaging or metadata only"

REQUESTS: Final = Labels(
    pin="76dfda3dbbe33933fa68700320ad889a3b97aa6a",
    commits={
        Analyser.LARGE_CHANGE: (
            yes("8e17600e", "vendored packages removed"),
            yes("1960daba", "chardet swapped for charade"),
            yes("71898bb7", "chardet2 vendored"),
            yes("3c680cc1", "idna vendored"),
            yes("ad311497", "charade updated"),
            yes("0bfbacd8", "charade replaced"),
            yes("480a3821", "chardet removed"),
            yes("abf33ba1", "chardet2 vendored"),
            yes("1253c780", "chardet embedded"),
            yes("a00b7e4b", "certificate file dropped for certifi"),
            yes("2a6f290b", "automatic code formatting"),
            yes("4bad52ca", "chardet 3 vendored"),
            yes("c3ad7af0", "certifi vendored"),
            yes("debc5de6", "idna updated"),
            yes("4d06e401", "oauth removed"),
            yes("9576518d", "oauthlib vendored"),
            yes("d49f3e25", "urllib3 updated"),
            yes("e4c4c80b", "old tests removed"),
            yes("561e4b68", "inline types added"),
            yes("36b0481f", "urllib3 updated"),
            yes("811ee4eb", "urllib3 upgraded"),
            yes("7c271a46", "urllib3 imported"),
            yes("14ef4622", "package refactor"),
            yes("3458e6a9", "urllib3 updated"),
            yes("99fa7bec", "urllib3 updated"),
            yes("2f39e0e2", "urllib3 updated"),
            yes("7bf67b41", "urllib3 updated"),
            yes("b5704a63", "urllib3 updated"),
            yes("3ee59414", "oreos removed"),
            yes("43854067", "oreos vendored"),
            yes("0a4b7356", "ordered dict vendored"),
            yes("3c0f0b9a", "urllib3 updated"),
            yes("a94e9b53", "local TLS test server added"),
            yes("e02fb2eb", "urllib3 updated"),
            yes("7aa6c62d", "chardet and urllib3 updated"),
            yes("8d4afcb5", "urllib3 updated"),
            yes("786dfdd7", "six vendored"),
            yes("b0e2e4f2", "code and tests reworked"),
            yes("df272b77", "urllib3 updated"),
            yes("5172d24e", "case-insensitive dict rewritten"),
            yes("c323047d", "multidict removed"),
            yes("d3a46c82", "multidict added"),
            yes("e5fc88ad", "multidict added"),
            yes("ab27027a", "cookie handling reworked"),
            yes("21ccf8f8", "urllib3 updated"),
            yes("aa60b8ea", "tests ported to pytest"),
            yes("f69d8c16", "urllib3 updated"),
            yes("6c2942b1", "tests reworked"),
            yes("8bce583b", "Python 2 support removed"),
            yes("d1c89333", "eventlet code removed"),
            yes("6c839985", "urllib3 updated"),
            no("9ebebdef", _NOT_LARGE),
            no("074c4a32", _NOT_LARGE),
            no("b1d0f974", _NOT_LARGE),
            no("af1b542e", _NOT_LARGE),
            no("e98d71de", _NOT_CODE),
            no("0dd47525", _NOT_CODE),
            no("2dc51c88", _NOT_CODE),
            no("19cfec28", _NOT_CODE),
            no("185f587a", _NOT_CODE),
            no("9cd2d334", _NOT_CODE),
            no("2297d334", _NOT_CODE),
            no("07dd324e", _MOVED),
            no("724ae127", _NOT_LARGE),
            no("784fe8bb", _NOT_LARGE),
            no("af21ec61", _NOT_LARGE),
            no("b4354fc6", _NOT_LARGE),
            no("1a9f0be6", _NOT_LARGE),
            no("23051979", _NOT_LARGE),
            no("b86330d1", _NOT_LARGE),
            no("b5831816", _NOT_LARGE),
            no("72d69d7b", _NOT_LARGE),
            no("5251882a", _NOT_LARGE),
            no("efc4ea6e", _NOT_LARGE),
            no("3aefb8ed", "backup copy of a file"),
            no("b95ad3f6", "backup copy of a file removed"),
            yes("4d5e5344", "vendored documentation theme removed"),
            yes("3e45e4ba", "vendored documentation theme added"),
            yes("4d6871d9", "cookies moved to a cookie jar"),
            yes("4a01272f", "code removed"),
            yes("0b475dd6", "tests removed"),
            yes("e9f94e69", "tests restored"),
            yes("84434fdd", "urllib3 vendored"),
            yes("18b26d20", "tests module added"),
            yes("0db4dab0", "urllib3 updated"),
            yes("7229dbe0", _SWEEP),
            yes("1588ad7c", "poster removed"),
            yes("608c61dc", "poster removed"),
            yes("df419fa6", "poster vendored"),
            yes("e76fa915", "documentation written"),
            yes("d7026bfb", "urllib3 upgraded"),
            yes("92d57036", "models rewritten"),
            no("b0ad2499", _WORDING),
            no("15a38690", _WORDING),
            no("28666e5d", "small import shims"),
            no("c952e9e4", "small import shims"),
            no("d63e94f5", _MOVED),
            no("08300621", "images and page extras removed"),
        ),
        Analyser.REVERT: (
            *(
                yes(commit, _REVERT)
                for commit in [
                    "90fee087",
                    "f23346a9",
                    "d1ca591c",
                    "fd13816d",
                    "24bcb9ea",
                    "b15056d1",
                    "729fd3cf",
                    "09fd857e",
                    "28208392",
                    "abe950cf",
                    "0dd47525",
                    "5fdc25b0",
                    "a559d62f",
                    "724fd44b",
                    "402a55b6",
                    "5f4d0d08",
                    "39e8c0d9",
                    "d7f56ba9",
                    "9aca57d4",
                    "a89d5c00",
                    "395a3e88",
                    "fb6dade6",
                    "b2ce5be9",
                    "b5831816",
                    "8e69c9f0",
                    "77687de5",
                    "1fcda912",
                    "f0b9b60f",
                    "b4354fc6",
                    "780ce390",
                    "61313903",
                    "0228851f",
                    "54ed5ed4",
                    "b14584f3",
                    "23d85222",
                    "be62645d",
                    "c01bc5be",
                    "5ce25688",
                    "a5d462e1",
                    "dda9689c",
                    "488a51d6",
                    "53d60cac",
                    "6271046a",
                    "8a81a437",
                    "be041427",
                    "8e9446d3",
                    "2621fe2b",
                    "3843a40f",
                    "0e65dff0",
                    "b98cc8b4",
                    "2c0ff95d",
                    "91766548",
                    "1031ec49",
                    "f9bcf7c6",
                    "07dd324e",
                ]
            ),
            no("bc8b2909", _SQUASHED),
        ),
        Analyser.RESTRUCTURE: (
            yes("d63e94f5", _MOVE),
            no("0bfbacd8", "one vendored library replaced by another"),
        ),
        Analyser.MODULE_SPLIT: (no("d63e94f5", "one folder moved to one new folder"),),
    },
    dependencies=(
        no("01b22a7e", _OWN),
        yes("173890a4", _ACTION, Kind.CI),
        no("1aa76582", "import style"),
        no("254adf9d", _OWN),
        yes("33d448eb", _DECLARED, Kind.MANIFEST),
        no("3488f3ad", _OWN),
        no("37bbdbe8", _OWN),
        yes("3d339ed7", _VENDOR, Kind.VENDORED),
        yes("4bd06cd3", _ACTION, Kind.CI),
        yes("4bf88661", _DECLARED, Kind.MANIFEST),
        yes("58cea7a7", _DECLARED, Kind.MANIFEST),
        yes("6360477c", _ACTION, Kind.CI),
        no("670c4aec", _OWN),
        yes("6d6252aa", _VENDOR, Kind.VENDORED),
        yes("79f4df84", _ACTION, Kind.CI),
        yes("7b190acf", _DECLARED, Kind.MANIFEST),
        yes("7bf67b41", _VENDOR, Kind.VENDORED),
        yes("80683562", _ACTION, Kind.CI),
        yes("811ee4eb", _VENDOR, Kind.VENDORED),
        no("81f4412e", _OWN),
        yes("834a9601", _VENDOR, Kind.VENDORED),
        yes("8e398336", _ACTION, Kind.CI),
        yes("90688c68", _DECLARED, Kind.MANIFEST),
        yes("958845ae", _DECLARED, Kind.MANIFEST),
        yes("96886367", _ACTION, Kind.CI),
        no("9f4ce17a", _OWN),
        no("a44284c0", _OWN),
        yes("a5548289", _DECLARED, Kind.MANIFEST),
        yes("afaed334", _DECLARED, Kind.MANIFEST),
        no("b12272d7", "package index address"),
        yes("b898415d", _DECLARED, Kind.MANIFEST),
        no("d63e94f5", "tool paths only"),
        yes("d64b9ad4", _ACTION, Kind.CI),
        no("d8d95910", _OWN),
        yes("de64f0f2", _DECLARED, Kind.MANIFEST),
        yes("e50e5945", _DECLARED, Kind.MANIFEST),
        no("e9fa2e2d", _OWN),
        no("ed8ff630", _OWN),
        yes("ed9004f3", _DECLARED, Kind.MANIFEST),
        yes("f278344e", _DECLARED, Kind.MANIFEST),
    ),
    shifts=(
        Shift(("Cory Benfield", "Ian Cordasco"), 2014, 2016, True, "maintenance handed over"),
        Shift(("Kenneth Reitz",), 2016, 2018, True, "original author active again"),
        Shift(("Nate Prewitt",), 2019, 2021, True, "current maintainer takes over"),
    ),
    releases=(
        *_tags(_REQUESTS_TAGS, "released version"),
        *_tags("v2.34.0.dev1", "development build", event=False),
    ),
)

GSON: Final = Labels(
    pin="e44a74aa314719656369f5f6773fe0d358f8a8cd",
    commits={
        Analyser.LARGE_CHANGE: (
            yes("360cd3e2", "unused files removed"),
            yes("2c94c757", "codebase formatted"),
            yes("49b00d1a", "assertions ported to Truth"),
            yes("25c6ae17", "type adapter rewrite"),
            yes("2c7cc620", "parse tree API added"),
            yes("99cc4cb1", "tests migrated to Truth"),
            yes("362a94ec", "number parsing in the generated parser"),
            yes("43f2a001", "JavaCC parser removed"),
            yes("c2a0e463", "line endings changed everywhere"),
            yes("59be02d4", "unquoted names in the generated parser"),
            yes("765a9f1e", "streaming JSON added"),
            yes("c98d7bc3", "escaped slash in the generated parser"),
            yes("849612c5", "web service project created"),
            yes("1a2170b9", "tests ported to JUnit 4"),
            yes("d1ddab2e", "type resolution replaced"),
            yes("cbcf7def", "grammar rewritten"),
            yes("e241218a", "java.time adapters"),
            yes("48db33cb", "legacy proto adapter added"),
            yes("46b43465", "JsonReader rewrite"),
            yes("c5c65ba6", "JsonReader rewrite"),
            yes("f89e92aa", "naming policies replaced"),
            yes("dc20b756", "Error Prone warnings fixed everywhere"),
            yes("4dda4ec5", "diamond operator everywhere"),
            yes("7e760143", "MiniGson merged into Gson"),
            yes("be87c3fd", "tests ported to Truth"),
            yes("43396e45", "shrinker tests added"),
            yes("b3dce2dc", "strict parsing mode"),
            yes("b883f8f4", "mode carried through Gson"),
            yes("cbad1aa7", "troubleshooting links in errors"),
            yes("114633fb", "exclusion strategies split"),
            yes("45bf2db8", "web service projects created"),
            yes("4efb133b", "internal classes renamed and changed"),
            yes("08174e20", _SWEEP),
            yes("c1da2d70", _SWEEP),
            yes("681281e7", "procedural package created"),
            yes("e3af076f", "naming strategy replaced"),
            yes("0eb681b1", _SWEEP),
            yes("f7a164d9", _SWEEP),
            yes("c7c645db", _SWEEP),
            yes("2b1f3eec", _SWEEP),
            yes("e5b3f636", _SWEEP),
            yes("8c23cd36", _SWEEP),
            yes("c8bd121d", "internal classes renamed"),
            yes("18b301df", "object arrays serialized"),
            yes("49ddab9e", "code scanning added with fixes"),
            yes("f602bce9", _SWEEP),
            yes("ad0e0d6f", "REST web service added"),
            yes("51878082", _SWEEP),
            yes("839b0c2f", "exclusion strategies refactored"),
            yes("5adfa4bc", "REST resources added"),
            yes("0d8150fe", "primitive serialization restructured"),
            yes("9eb61b30", _SWEEP),
            yes("f777a192", "dead code removed"),
            yes("de727d8c", "dead code removed"),
            yes("3b0f8f43", _SWEEP),
            yes("279c0e87", _SWEEP),
            yes("82771f00", _SWEEP),
            no("96a0fec6", _NOT_LARGE),
            no("7e90d3a7", _NOT_LARGE),
            no("0fa31704", _MOVED),
            no("d69290f3", _MOVED),
            no("0d22e5d2", _WORDING),
            no("b222bd63", _WORDING),
            no("9835b6f9", _WORDING),
            no("b50277c9", _MOVED),
            no("861e047a", _MOVED),
            no("3e599c8f", _MOVED),
            no("33e74101", _NOT_LARGE),
            no("c6eced6d", _NOT_LARGE),
            no("93041211", _NOT_LARGE),
            no("d2b66057", _NOT_LARGE),
            no("fca0ff12", _NOT_LARGE),
            no("dbf54866", _NOT_LARGE),
            no("c4ea9a3d", _NOT_LARGE),
            no("2a72d949", _NOT_LARGE),
            no("caf64dbf", _NOT_LARGE),
            no("df31d2db", _NOT_LARGE),
            no("90e7de92", _NOT_LARGE),
            no("1672d2cf", _NOT_LARGE),
            no("f5d6b01c", _NOT_LARGE),
            no("49525c8d", _NOT_LARGE),
            no("9c05adf0", _NOT_LARGE),
            no("aa5ed432", _NOT_LARGE),
            no("81b5ea2d", _NOT_LARGE),
            no("cb6de44b", _NOT_LARGE),
            no("015d2016", _NOT_LARGE),
            no("f9b12255", _NOT_LARGE),
            no("90a8d6cf", _NOT_LARGE),
            no("be2631e8", _NOT_LARGE),
            no("b36bedb4", _NOT_LARGE),
            no("7b329df3", _NOT_LARGE),
            no("e101ed16", _NOT_LARGE),
            no("57d1f32d", _MOVED),
            no("822d1bc7", _MOVED),
        ),
        Analyser.REVERT: (
            *(
                yes(commit, _REVERT)
                for commit in [
                    "db4a58a4",
                    "f885e602",
                    "2ee680a6",
                    "2ccf4522",
                    "1c5f5132",
                    "82974376",
                    "228fbb9b",
                    "40cf34a4",
                    "a209be02",
                ]
            ),
            *(
                no(commit, _SQUASHED)
                for commit in ["0eec6f35", "dc20b756", "2658aca6", "9f26679e", "6c12ded7"]
            ),
        ),
        Analyser.RESTRUCTURE: (
            *(
                yes(commit, _MOVE)
                for commit in [
                    "3e599c8f",
                    "45bf2db8",
                    "b50277c9",
                    "681281e7",
                    "60e6ed91",
                    "861e047a",
                    "4a852043",
                    "5bc80cd6",
                    "57d1f32d",
                    "822d1bc7",
                ]
            ),
            no("4efb133b", "renames are a small part of a wider change"),
            no("25c6ae17", "renames are a small part of a rewrite"),
        ),
        Analyser.MODULE_SPLIT: (
            yes("45bf2db8", "one project split into two"),
            yes("b50277c9", "client package split in two"),
            yes("681281e7", "definition package split in two"),
            no("4a852043", "folders gain a subfolder"),
            no("60e6ed91", "one folder moved to one folder"),
            no("861e047a", "one folder moved to one folder"),
            no("3e599c8f", "each folder renamed to one folder"),
        ),
    },
    dependencies=(
        no("08174e20", _OWN),
        yes("0d4e59da", _BOT, Kind.MANIFEST),
        no("109915d9", _OWN),
        no("1492dd7d", _OWN),
        no("157b2323", "new parent project"),
        yes("15b9fa9c", _BOT, Kind.MANIFEST),
        yes("165ca7d7", _BOT, Kind.MANIFEST),
        yes("228fbb9b", _DECLARED, Kind.MANIFEST),
        no("2b4ac233", _OWN),
        no("3c9b9af0", _OWN),
        yes("3d668474", _ACTION, Kind.CI),
        no("44ccfd03", "test profile"),
        no("45bf2db8", "new projects"),
        yes("48a53449", _BOT, Kind.MANIFEST),
        yes("48db33cb", _DECLARED, Kind.MANIFEST),
        no("528fd319", _OWN),
        no("57d1f32d", "project imported"),
        no("59a8fb5c", _OWN),
        yes("5c9fb1b3", _ACTION, Kind.CI),
        yes("6b39f52f", _DECLARED, Kind.MANIFEST),
        no("6c78bf52", _OWN),
        yes("6d9c3566", _DECLARED, Kind.MANIFEST),
        no("7c9f87d7", _OWN),
        no("7ca36c5e", _OWN),
        no("85e2d190", _OWN),
        yes("9eb61b30", _DECLARED, Kind.MANIFEST),
        no("a209be02", "local path"),
        no("b5bc7b90", "comment only"),
        yes("bc04dd20", _BOT, Kind.MANIFEST),
        yes("cdbbee4e", _DECLARED, Kind.MANIFEST),
        yes("d32aca16", _DECLARED, Kind.MANIFEST),
        no("dbf54866", "generated documentation"),
        yes("e061d0e5", _DECLARED, Kind.MANIFEST),
        yes("e2292f9c", _DECLARED, Kind.MANIFEST),
        yes("e25a39c6", _DECLARED, Kind.MANIFEST),
        yes("e69bb5f2", _BOT, Kind.MANIFEST),
        no("edf9be29", _OWN),
        no("f412d7ed", _OWN),
        yes("f9513020", _DECLARED, Kind.MANIFEST),
        no("fe62b041", _OWN),
    ),
    shifts=(
        Shift(("Jesse Wilson",), 2011, 2013, True, "2.0 rewrite leader"),
        Shift(("Inderjeet Singh",), 2013, 2015, True, "original author active again"),
        Shift(("Marcono1234", "Éamonn McManus"), 2019, 2022, True, "current maintainers"),
        Shift(("inder123",), 2016, 2019, False, "second identity of the original author"),
        Shift(("Joel Leitch",), 2012, 2014, False, "one quiet year"),
        Shift(("Degubi",), 2018, 2020, False, "one quiet year"),
        Shift(("Éamonn McManus",), 2024, 2026, False, "co-maintainers trade the lead for a year"),
    ),
    releases=_tags(_GSON_TAGS, "released version"),
)

REPOSITORIES: Final = {"requests": REQUESTS, "gson": GSON}
