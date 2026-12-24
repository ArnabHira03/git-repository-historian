from __future__ import annotations

from typing import Final

from tests.answerer.evaluation.question import Fact, Question, StatedReason
from tests.retriever.evaluation.question import Asked, Basis

PIN: Final = "4d34fabd0cbaa2c5a8b0d2cb21ad7adc7ffc23f8"

QUESTIONS: Final = (
    Question(
        key="logrus-01",
        text="Why was the scheduled GitHub workflow that closed inactive issues taken out?",
        asked=(Asked.WHY_EXISTS,),
        targets=(".github/workflows/stale.yaml", ".github/stale.yml"),
        commits=(
            "9707f71f0bd056be8d65264ac4c148ac57e43173",
            "526e535580a48ef2076fd386bfe2627c8a35f6c4",
        ),
        note=(
            "9707f71 deletes the workflow and gives the reason in its body. 526e535 "
            "added that workflow. The older bot configuration was removed separately in "
            "e3e79b6 without a reason."
        ),
        facts=(
            Fact(
                statement="Issues went stale because no active maintainer looked at them",
                commits=("9707f71f0bd056be8d65264ac4c148ac57e43173",),
            ),
            Fact(
                statement="A lack of maintainers is no good reason to hide reported problems",
                commits=("9707f71f0bd056be8d65264ac4c148ac57e43173",),
            ),
        ),
        reasons=(
            StatedReason(
                commit="9707f71f0bd056be8d65264ac4c148ac57e43173",
                text=(
                    "The issues are stale because there is no active maintainer who looks at them."
                ),
            ),
            StatedReason(
                commit="9707f71f0bd056be8d65264ac4c148ac57e43173",
                text="That isn't a good reason for hidding the reported problems.",
            ),
        ),
    ),
    Question(
        key="logrus-02",
        text='What made the maintainers stop accepting "dbg" as a level name in ParseLevel?',
        asked=(Asked.WHY_EXISTS,),
        targets=("logrus.go", "level.go"),
        commits=(
            "45d5602d9c6c92c2b224dda757df1d20f83986d8",
            "3737b3267e9df4c78170cf695eb35a984330cd6f",
            "4e6e67128134d975b84c3fec23d1667101c81931",
        ),
        note=(
            "45d5602 and 3737b32 only restate the removal. Searched every message and "
            "diff mentioning dbg, alias or ParseLevel, plus the readme and changelog, "
            "and found no reason."
        ),
        facts=(
            Fact(
                statement=(
                    "ParseLevel accepted dbg as an alias for debug when it was added in "
                    "September 2014"
                ),
                commits=("4e6e67128134d975b84c3fec23d1667101c81931",),
            ),
            Fact(
                statement="The dbg alias was removed in September 2014, leaving only debug",
                commits=("45d5602d9c6c92c2b224dda757df1d20f83986d8",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="logrus-03",
        text=(
            "Calling entry.Log(logrus.PanicLevel, ...) used to panic, but now it only "
            "writes the message. Why was that changed?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("entry.go", "logger.go"),
        commits=(
            "477c0b7b38846d745f57232cb727b98155b3a48c",
            "5f8c666a13e837e7d5ecc20a7ae6cd6d1581ebcb",
            "f96066e3bf3d336a86255321d5436a30265c31f8",
        ),
        note=(
            "477c0b7 explains the change in its body. f96066e moved the panic into "
            "Entry.log, and 5f8c666 documented that Log does not panic."
        ),
        facts=(
            Fact(
                statement=(
                    "Generic Log methods treat the level as severity only, so panicking is left "
                    "to the Panic methods"
                ),
                commits=("477c0b7b38846d745f57232cb727b98155b3a48c",),
            ),
            Fact(
                statement=(
                    "The panic in Log was a side effect of an optimization that moved the panic "
                    "into Entry.log"
                ),
                commits=("477c0b7b38846d745f57232cb727b98155b3a48c",),
            ),
            Fact(
                statement="The documentation already said that Log at Panic level does not panic",
                commits=(
                    "5f8c666a13e837e7d5ecc20a7ae6cd6d1581ebcb",
                    "477c0b7b38846d745f57232cb727b98155b3a48c",
                ),
            ),
        ),
        reasons=(
            StatedReason(
                commit="477c0b7b38846d745f57232cb727b98155b3a48c",
                text=(
                    "Generic Log methods treat their level as logging severity and intentionally "
                    "do not apply the side effects of the corresponding Panic or Fatal methods."
                ),
            ),
            StatedReason(
                commit="477c0b7b38846d745f57232cb727b98155b3a48c",
                text="As a side effect, this caused Entry.Log(PanicLevel, ...) to panic as well.",
            ),
            StatedReason(
                commit="477c0b7b38846d745f57232cb727b98155b3a48c",
                text=(
                    "Commit 5f8c666 later documented the intended distinction between the "
                    "generic Log methods and the dedicated Panic and Fatal methods, but the "
                    "Entry implementation remained inconsistent with that contract."
                ),
            ),
        ),
    ),
    Question(
        key="logrus-04",
        text=(
            "When did the JSON formatter gain the ability to put all user fields inside "
            "a nested object under a key of your choice?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=("json_formatter.go",),
        commits=("2ce6c0cb44b88b3cf9b97e7513269d00c7eee11c",),
        note="2ce6c0c, dated 2018-06-19, adds DataKey to JSONFormatter.",
        facts=(
            Fact(
                statement=(
                    "The DataKey option for nesting the entry fields was added in June 2018"
                ),
                commits=("2ce6c0cb44b88b3cf9b97e7513269d00c7eee11c",),
            ),
        ),
    ),
    Question(
        key="logrus-05",
        text=(
            "Why does PrettyPrint in the JSON formatter indent with two spaces instead "
            "of the tabs it started with?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("json_formatter.go",),
        commits=(
            "723dd3cd1f7a69421a05118059a9ed644bdd3d12",
            "639325f81ab8f8610fc69be7b810769c1d99f500",
        ),
        note=(
            "723dd3c only restates the switch to spaces. Searched every message on "
            "indentation or pretty printing, both diffs, the option comment, the readme "
            "and the changelog, and found no reason."
        ),
        facts=(
            Fact(
                statement="Pretty printing was added in November 2017 with tab indentation",
                commits=("639325f81ab8f8610fc69be7b810769c1d99f500",),
            ),
            Fact(
                statement="The indentation was changed from tabs to two spaces in March 2018",
                commits=("723dd3cd1f7a69421a05118059a9ed644bdd3d12",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="logrus-06",
        text=(
            "How has the text formatter's default treatment of coloured output on Windows evolved?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            "text_formatter.go",
            "terminal_windows.go",
            "text_formatter_windows.go",
            "terminal_check_windows.go",
        ),
        commits=(
            "a7393386f007dd0c5b080fd6b26dfd15bcf05449",
            "e9026580bf4499404ce258b90d8ea3833919b46e",
            "bb487e068c121ad7129d3d4b6628507038d85d7a",
            "3454d74a4c8ac5c744770ebb3d61d8edd0e7b34d",
            "29d30d9f63041b476217e4ff8bfbbe788ee06c9e",
            "1726e1744a80b3d1f736a74b8b617380ade59a4c",
            "d96201375623f7f4dffa8f39457c6f00afaf922e",
        ),
        note=(
            "29d30d9, 3454d74, bb487e0, e902658 and a739338 are the turning points. "
            "1726e17 dropped the 2015 exclusion in February 2017 without saying so. "
            "d962013 let ForceColors and the environment variables override the 2018 "
            "exclusion."
        ),
        facts=(
            Fact(
                statement="In May 2015 Windows terminals were excluded from automatic colours",
                commits=("29d30d9f63041b476217e4ff8bfbbe788ee06c9e",),
            ),
            Fact(
                statement="Support for ANSI colours on Windows 10 was then added",
                commits=(
                    "3454d74a4c8ac5c744770ebb3d61d8edd0e7b34d",
                    "bb487e068c121ad7129d3d4b6628507038d85d7a",
                ),
            ),
            Fact(
                statement="In November 2018 coloured output on Windows was disabled",
                commits=("e9026580bf4499404ce258b90d8ea3833919b46e",),
            ),
            Fact(
                statement=(
                    "The hard-coded Windows exclusion was later removed, so colours follow "
                    "terminal detection as elsewhere"
                ),
                commits=("a7393386f007dd0c5b080fd6b26dfd15bcf05449",),
            ),
        ),
    ),
    Question(
        key="logrus-07",
        text=(
            "Who has made the most commits overall to the slog integration in "
            "hooks/slog, and why was its SlogHook type renamed?"
        ),
        asked=(Asked.OWNERSHIP, Asked.WHY_EXISTS),
        targets=("hooks/slog/",),
        commits=("d37a1efbcece94ad50f908ea8be317b73e58fcff",),
        note=(
            "Non-merge commits on hooks/slog are Sebastiaan van Stijn 12, Jonathan Hall "
            "5 and sonnemusk 1. d37a1ef gives the reason for the rename."
        ),
        facts=(
            Fact(
                statement=(
                    "SlogHook became Hook so that the public API does not repeat the package name"
                ),
                commits=("d37a1efbcece94ad50f908ea8be317b73e58fcff",),
            ),
        ),
        reasons=(
            StatedReason(
                commit="d37a1efbcece94ad50f908ea8be317b73e58fcff",
                text=(
                    "Rename SlogHook to Hook and NewSlogHook to NewHook to avoid repeating the "
                    "package name in the public API."
                ),
            ),
        ),
        leaders=(("Sebastiaan van Stijn",), ("Jonathan Hall",), ("sonnemusk",)),
        basis=Basis.ALL_TIME,
    ),
    Question(
        key="logrus-08",
        text=(
            "When was the text formatter's setting for picking your own quote character "
            "added and then dropped, and why did it go?"
        ),
        asked=(Asked.WHEN_CHANGED, Asked.WHY_EXISTS),
        targets=("text_formatter.go",),
        commits=(
            "2727ac94b0f8407edbcd02c91050921ef6417f42",
            "b545aee819549403a5074d8ce7590c5867253409",
            "e98cd92ccfea08009a411ce5310e1797f84e3b23",
        ),
        note=(
            "b545aee added the setting as QuoteRune, e98cd92 renamed it QuoteCharacter a "
            "day later, and 2727ac9 removed it on 2017-07-13 with the reason in its "
            "body."
        ),
        facts=(
            Fact(
                statement="The setting for a custom quote character was added in February 2017",
                commits=("b545aee819549403a5074d8ce7590c5867253409",),
            ),
            Fact(
                statement="The QuoteCharacter option was removed in July 2017",
                commits=("2727ac94b0f8407edbcd02c91050921ef6417f42",),
            ),
            Fact(
                statement="It was an edge case that made it much harder to escape strings safely",
                commits=("2727ac94b0f8407edbcd02c91050921ef6417f42",),
            ),
        ),
        reasons=(
            StatedReason(
                commit="2727ac94b0f8407edbcd02c91050921ef6417f42",
                text=(
                    "This seems to be one of the most reported issues, as it makes it a lot "
                    "harder to safely escape strings."
                ),
            ),
            StatedReason(
                commit="2727ac94b0f8407edbcd02c91050921ef6417f42",
                text=(
                    "This option is very much an edge case, and it's causing too much issues "
                    "compared to what it provide."
                ),
            ),
        ),
    ),
    Question(
        key="logrus-09",
        text=(
            "Why does a logger made with New() write to stderr by default, when it used to "
            "write to stdout?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("logger.go",),
        commits=("f8f08842cce7ed05c296430852f60f287458c529",),
        note=(
            "f8f0884 changes the default in New() and only restates it, as do its merge and the "
            "changelog. Searched all messages and diffs on stdout, stderr, standard output and "
            "the Out field, plus the readme and doc comments. 05f9567 explains only a later "
            "change to terminal detection."
        ),
        facts=(
            Fact(
                statement="The default output was changed from stdout to stderr in April 2015",
                commits=("f8f08842cce7ed05c296430852f60f287458c529",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="logrus-10",
        text=(
            "Windows tests no longer run on AppVeyor, so why was its config file deleted "
            "and then brought back doing nothing useful?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("appveyor.yml",),
        commits=(
            "e1346795c7161975ed1d7acaeffd883a7ccba879",
            "3cc7e3cd022276a16ea89df8505c96a1a05710ca",
        ),
        note=(
            "3cc7e3c deletes the file and e134679 restores a stub, each with its reason "
            "in the body."
        ),
        facts=(
            Fact(
                statement=(
                    "The AppVeyor configuration was removed because GitHub Actions is enough for "
                    "Windows tests"
                ),
                commits=("3cc7e3cd022276a16ea89df8505c96a1a05710ca",),
            ),
            Fact(
                statement=(
                    "A stub was added back because the repository still expects AppVeyor to be "
                    "present"
                ),
                commits=("e1346795c7161975ed1d7acaeffd883a7ccba879",),
            ),
        ),
        reasons=(
            StatedReason(
                commit="e1346795c7161975ed1d7acaeffd883a7ccba879",
                text=(
                    "We run CI on GitHub actions now, but the repository still expects AppVeyor "
                    "to be present."
                ),
            ),
            StatedReason(
                commit="e1346795c7161975ed1d7acaeffd883a7ccba879",
                text="Add a stub config to satisfy it.",
            ),
            StatedReason(
                commit="3cc7e3cd022276a16ea89df8505c96a1a05710ca",
                text="GHA should suffice for running tests on Windows",
            ),
        ),
    ),
)
