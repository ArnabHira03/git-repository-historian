from __future__ import annotations

from typing import Final

from tests.answerer.evaluation.question import Fact, Question, StatedReason
from tests.retriever.evaluation.question import Asked, Basis

PIN: Final = "656c391b60c93f2cb052967f7e9c66a8d678900d"

QUESTIONS: Final = (
    Question(
        key="click-01",
        text=(
            "Why does Click chop a trailing `_cmd` or `_group` off the function name when it "
            "works out what a command should be called?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/click/decorators.py",),
        commits=("149683755e07b62de7480b3a60a714f0a8b6618f",),
        note=(
            "The message, docstring, changelog and tests of the commit only restate the behaviour "
            "and cite an issue number. Searched messages for command name, function name, suffix "
            "and the issue number, and all diffs and current docs for the suffixes."
        ),
        facts=(
            Fact(
                "The removal of the suffixes from generated command names was added in "
                "September 2023.",
                ("149683755e07b62de7480b3a60a714f0a8b6618f",),
            ),
            Fact(
                "The suffixes removed are _command, _cmd, _group and _grp.",
                ("149683755e07b62de7480b3a60a714f0a8b6618f",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="click-02",
        text=(
            "Progress bars that finished almost instantly used to stay invisible. Why did we "
            "stop suppressing them?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/click/_termui_impl.py", "click/_termui_impl.py", "src/click/termui.py"),
        commits=(
            "3cc31b10e8187035d81f5c08163ecf15dad0e5ef",
            "61266619cb201accdba6392a4809d3e70cac2b5c",
        ),
        note=(
            "The message, changelog and docstring of the removal only say that output is now shown "
            "for short runs, and its merge message adds nothing. Searched messages for fast, "
            "flicker, 0.5 and the issue number, and diffs for is_fast and short_limit."
        ),
        facts=(
            Fact(
                "The suppression of fast progress bars was removed in March 2021.",
                ("3cc31b10e8187035d81f5c08163ecf15dad0e5ef",),
            ),
            Fact(
                "Bars had been hidden while less than 0.5 seconds had passed since their start.",
                (
                    "61266619cb201accdba6392a4809d3e70cac2b5c",
                    "3cc31b10e8187035d81f5c08163ecf15dad0e5ef",
                ),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="click-03",
        text=(
            "When we look up the user's pager we make the path absolute but deliberately leave "
            "symlinks alone. What's the reason for that?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/click/_termui_impl.py",),
        commits=("34723d12b1e5abe1459813ce0596535da53b55d8",),
        note=(
            "The commit replaces resolve() with absolute() in both pager functions and its body "
            "explains the effect of resolving the link on multi-call binaries."
        ),
        facts=(
            Fact(
                "Multi-call programs such as BusyBox tell which tool they are from the symlink "
                "they are started through.",
                ("34723d12b1e5abe1459813ce0596535da53b55d8",),
            ),
            Fact(
                "Resolving the symlink makes such programs misbehave as a pager.",
                ("34723d12b1e5abe1459813ce0596535da53b55d8",),
            ),
        ),
        reasons=(
            StatedReason(
                "34723d12b1e5abe1459813ce0596535da53b55d8",
                "Fix _pipepager()/_tempfilepage() to work with multi-call binaries",
            ),
            StatedReason(
                "34723d12b1e5abe1459813ce0596535da53b55d8",
                "Programs such as BusyBox, Toybox and Coreutils (also gzib, bzip etc) in "
                "multi-call mode derive their identity from the symlink.",
            ),
            StatedReason(
                "34723d12b1e5abe1459813ce0596535da53b55d8",
                "Resolving the symlink causes them to misbehave.",
            ),
        ),
    ),
    Question(
        key="click-04",
        text=(
            "Why does `Command.help` keep the part of the docstring after a form feed, even "
            "though that part is never shown on the help page?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/click/core.py",),
        commits=("39ee8b0580ee48c43801feaa0c9a5b454a3e0e19",),
        note=(
            "The commit moves the truncation from storing the help to formatting it, and its body "
            "names tools that need the full text."
        ),
        facts=(
            Fact(
                "Outside tools such as sphinx-click may want the full help string, including the "
                "text after the form feed.",
                ("39ee8b0580ee48c43801feaa0c9a5b454a3e0e19",),
            ),
        ),
        reasons=(
            StatedReason(
                "39ee8b0580ee48c43801feaa0c9a5b454a3e0e19",
                "Some tools, such as sphinx-click [1], may wish to access the full help string for "
                "a command including any text after the form feed character (which indicates "
                "truncation [2]).",
            ),
            StatedReason(
                "39ee8b0580ee48c43801feaa0c9a5b454a3e0e19",
                "Make this possible by storing the help string without truncation and instead "
                "truncate when we use this string (i.e. truncate on load, not on store).",
            ),
        ),
    ),
    Question(
        key="click-05",
        text=(
            "While parsing, a parameter notes on the context where its value came from before the "
            "value is even converted, and sometimes puts the earlier note back afterwards. Why "
            "is it done in that order instead of once at the end?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/click/core.py",),
        commits=(
            "7d05a59b9d46a415d85937630d1d812cf477f60a",
            "0f71fe771ceefd5715b3b375c9b2e3a701c0648e",
        ),
        note=(
            "The first commit explains both the early recording and the restore, and names the "
            "second as the change that had moved recording to after conversion and arbitration."
        ),
        facts=(
            Fact(
                "Recording the source late made get_parameter_source() return None inside type "
                "conversion and eager callbacks.",
                ("7d05a59b9d46a415d85937630d1d812cf477f60a",),
            ),
            Fact(
                "The recording had been moved to after conversion by the change to how options "
                "sharing one parameter name are arbitrated.",
                (
                    "7d05a59b9d46a415d85937630d1d812cf477f60a",
                    "0f71fe771ceefd5715b3b375c9b2e3a701c0648e",
                ),
            ),
            Fact(
                "The previous source is restored when an option loses to another with the same "
                "name, so that the winner's source is kept.",
                ("7d05a59b9d46a415d85937630d1d812cf477f60a",),
            ),
        ),
        reasons=(
            StatedReason(
                "7d05a59b9d46a415d85937630d1d812cf477f60a",
                "Fix get_parameter_source() during type conversion and eager callbacks",
            ),
            StatedReason(
                "7d05a59b9d46a415d85937630d1d812cf477f60a",
                "In 8.4.0, set_parameter_source() was deferred until after type conversion and "
                "flag-group arbitration (0f71fe7, #3403), so get_parameter_source() returned None "
                "inside ParamType.convert() and eager callbacks (#3458).",
            ),
            StatedReason(
                "7d05a59b9d46a415d85937630d1d812cf477f60a",
                "When several options share one parameter name, the losing option still sets a "
                "provisional source before process_value(); restore the previous source if "
                "arbitration rejects it so the winner's origin is not replaced unintentionally.",
            ),
        ),
    ),
    Question(
        key="click-06",
        text="When was `CliRunner.isolated_filesystem` deprecated, and when was it removed?",
        asked=(Asked.WHEN_CHANGED,),
        targets=("src/click/testing.py",),
        commits=(
            "b55b5e23b195bd63c63610333f8fe16fa5b71791",
            "c2ed41490baa08002714ab79afa4a41f2d67c02c",
            "fbdd434028fe07ecf35084c945b43b938dfd639f",
        ),
        note=(
            "Dates are author dates. The deprecation was authored on 2026-05-23 and committed on "
            "2026-07-20, and the removal has 2026-12-09 for both. An identical deprecation with "
            "the same author date was committed on 2026-07-17 and reverted the same day."
        ),
        facts=(
            Fact(
                "The method was deprecated by a commit written in May 2026.",
                (
                    "c2ed41490baa08002714ab79afa4a41f2d67c02c",
                    "fbdd434028fe07ecf35084c945b43b938dfd639f",
                ),
            ),
            Fact(
                "The method was removed in December 2026.",
                ("b55b5e23b195bd63c63610333f8fe16fa5b71791",),
            ),
        ),
    ),
    Question(
        key="click-07",
        text=(
            "Click once shipped its own public helper for finding out how wide and tall the "
            "terminal is. When was it deprecated and then dropped, and why?"
        ),
        asked=(Asked.WHY_EXISTS, Asked.WHEN_CHANGED),
        targets=("src/click/termui.py", "click/termui.py"),
        commits=(
            "5ab1ac229558b40ac87a16ac80603d0330c2e6e1",
            "d88e771a004c34e4b863123333a259b28a2bf8f4",
        ),
        note=(
            "The deprecation gives the reason in its body and was authored on 2020-12-22 and "
            "committed on 2021-02-15. The removal is from 2021-11-10."
        ),
        facts=(
            Fact(
                "get_terminal_size was deprecated by a commit written in December 2020.",
                ("5ab1ac229558b40ac87a16ac80603d0330c2e6e1",),
            ),
            Fact(
                "get_terminal_size was removed in November 2021.",
                ("d88e771a004c34e4b863123333a259b28a2bf8f4",),
            ),
            Fact(
                "The standard library offers shutil.get_terminal_size(), so the helper was not "
                "needed once Python 2 support was dropped.",
                ("5ab1ac229558b40ac87a16ac80603d0330c2e6e1",),
            ),
        ),
        reasons=(
            StatedReason(
                "5ab1ac229558b40ac87a16ac80603d0330c2e6e1",
                "Deprecate click.get_terminal_size() in favor of stdlib shutil.",
            ),
            StatedReason(
                "5ab1ac229558b40ac87a16ac80603d0330c2e6e1",
                "Since Python 3.3, the stdlib provides the function shutil.get_terminal_size().",
            ),
            StatedReason(
                "5ab1ac229558b40ac87a16ac80603d0330c2e6e1",
                "Now that the project has dropped Python 2 support, the compatibility shim is no "
                "longer necessary.",
            ),
        ),
    ),
    Question(
        key="click-08",
        text=("How has the way the test runner captures stdout and stderr changed over the years?"),
        asked=(Asked.EVOLUTION,),
        targets=("src/click/testing.py", "click/testing.py"),
        commits=(
            "0e0c00324a5af35f8995c7ff88df67b0f5594a58",
            "fdceb39d344603fc73a4d9761766b5701f69236d",
            "ad39d749be85af02bf191636062eef51323ad5ab",
            "8762c7752cf1632d082c76922b15fef06ac3a2f1",
        ),
        note=(
            "Found by following mix_stderr, StreamMixer and capture through the diffs of the "
            "testing module. Small fixes to empty stderr and stream names are left out."
        ),
        facts=(
            Fact(
                "In May 2018 the runner gained a mix_stderr option to capture stderr separately "
                "from stdout.",
                ("fdceb39d344603fc73a4d9761766b5701f69236d",),
            ),
            Fact(
                "In November 2024 mix_stderr was removed, and the two streams are always captured "
                "separately along with a combined output.",
                ("0e0c00324a5af35f8995c7ff88df67b0f5594a58",),
            ),
            Fact(
                "An earlier 2026 change that made the captured streams expose the original file "
                "descriptor was reverted for the default mode.",
                ("ad39d749be85af02bf191636062eef51323ad5ab",),
            ),
            Fact(
                "In 2026 a capture parameter was added, with an fd mode that also captures output "
                "written directly to the file descriptors.",
                ("ad39d749be85af02bf191636062eef51323ad5ab",),
            ),
        ),
    ),
    Question(
        key="click-09",
        text=(
            "Walk me through how `Choice` evolved in matching what the user types to the allowed "
            "values and in what it hands back."
        ),
        asked=(Asked.EVOLUTION,),
        targets=("src/click/types.py", "click/types.py"),
        commits=(
            "138a6e3ad1dbe657e09717bc05ebfbc535f4770d",
            "c1b34978f12e54c45f63a32e3560a66047b29063",
            "4ece17a107d7b2e8bc3bd14356c2b53038fe41cf",
            "c2e187b7361a8d7bc2ddab27c159132b94722ef9",
        ),
        note=(
            "These are the commits in the line history of the class that change its conversion. "
            "Completion, metavar, message and typing changes are left out."
        ),
        facts=(
            Fact(
                "In June 2014 choices could first be matched through a token normalization "
                "function set on the context, not only exactly.",
                ("c2e187b7361a8d7bc2ddab27c159132b94722ef9",),
            ),
            Fact(
                "A case_sensitive option was added so that choices can be matched without regard "
                "to case.",
                ("138a6e3ad1dbe657e09717bc05ebfbc535f4770d",),
            ),
            Fact(
                "A 2019 change made the result always the originally passed choice instead of the "
                "normalized text.",
                ("c1b34978f12e54c45f63a32e3560a66047b29063",),
            ),
            Fact(
                "In January 2025 choices were opened to enums and other values that are not "
                "strings.",
                ("4ece17a107d7b2e8bc3bd14356c2b53038fe41cf",),
            ),
        ),
    ),
    Question(
        key="click-10",
        text=(
            "Who has made the most commits overall to the module with the parameter types, and "
            "when did it get the type that takes several values of different types at once?"
        ),
        asked=(Asked.OWNERSHIP, Asked.WHEN_CHANGED),
        targets=("src/click/types.py", "click/types.py"),
        commits=("f7c124ed82ee1307bf61be652367d8fc8097e4ed",),
        note=(
            "Non-merge commits on both paths of the module: David Lord 38, Armin Ronacher 26, "
            "Kevin Deldycke 10, then several people with 4. The tuple type is from 2015-03-31."
        ),
        facts=(
            Fact(
                "The tuple type was added in March 2015.",
                ("f7c124ed82ee1307bf61be652367d8fc8097e4ed",),
            ),
        ),
        leaders=(("David Lord",), ("Armin Ronacher",), ("Kevin Deldycke",)),
        basis=Basis.ALL_TIME,
    ),
)
