from __future__ import annotations

from typing import Final

from tests.answerer.evaluation.question import Fact, Question, StatedReason
from tests.retriever.evaluation.question import Asked, Basis

PIN: Final = "d5e53849ce96ee1dd8a9a8daa50942bc820d7811"

QUESTIONS: Final = (
    Question(
        key="fd-01",
        text="Why did fd move from the `dirs` crate to `dirs-next` to find the config directory?",
        asked=(Asked.WHY_EXISTS,),
        targets=("Cargo.toml", "src/walk.rs"),
        commits=("fd1ddc9d08010dfcba5b979963891a8f5f568fbf",),
        facts=(
            Fact(
                "The dependency on dirs was replaced by dirs-next in October 2020.",
                ("fd1ddc9d08010dfcba5b979963891a8f5f568fbf",),
            ),
        ),
        no_reason=True,
        note=(
            "The message only restates the change. Searched every commit touching dirs, dirs-next "
            "and etcetera in all files, merge messages, the changelog, the documentation and the "
            "comments in src/walk.rs."
        ),
    ),
    Question(
        key="fd-02",
        text=(
            "The option that prints results in an `ls -l` style was originally spelled `--list`. "
            "Why was it renamed to `--list-details`?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/app.rs", "src/main.rs", "doc/fd.1", "CHANGELOG.md"),
        commits=(
            "c9dc61771149704bf8b0f5dbe9245e8b2f7a3390",
            "da5cd12b2470296e2bd9cd6064b4aeeaa97d8a9e",
        ),
        facts=(
            Fact(
                "The option was renamed from --list to --list-details in April 2020.",
                ("c9dc61771149704bf8b0f5dbe9245e8b2f7a3390",),
            ),
        ),
        no_reason=True,
        note=(
            "The rename message only restates the change, one day after the option was added. "
            "Searched all messages naming the option, merges included, every diff with either "
            "spelling, the man page, the help text and the changelog."
        ),
    ),
    Question(
        key="fd-03",
        text=(
            "Why did the search code switch from the standard library's mpsc channels to "
            "crossbeam-channel in the first place, and why was that switch undone soon after?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/walk.rs", "src/exec/job.rs", "Cargo.toml"),
        commits=(
            "e7f192f1c6f16144c921bd5c33544750d2494f15",
            "a4bb734482c7bf3fd4d30081e7d3ce7786a3775e",
        ),
        facts=(
            Fact(
                "crossbeam-channel was adopted to avoid a Rust standard library issue that could "
                "appear with recv_timeout().",
                ("a4bb734482c7bf3fd4d30081e7d3ce7786a3775e",),
            ),
            Fact(
                "The switch was reverted because it caused a severe performance degradation.",
                ("e7f192f1c6f16144c921bd5c33544750d2494f15",),
            ),
        ),
        reasons=(
            StatedReason(
                "a4bb734482c7bf3fd4d30081e7d3ce7786a3775e",
                "This lets us avoid https://github.com/rust-lang/rust/issues/39364, which could "
                "potentially be seen now that we're using recv_timeout().",
            ),
            StatedReason(
                "e7f192f1c6f16144c921bd5c33544750d2494f15",
                "@sharkdp [noticed][1] a quite severe performance degredation due to this change.",
            ),
            StatedReason(
                "e7f192f1c6f16144c921bd5c33544750d2494f15",
                "Switch back to std::sync::mpsc until we can fix the performance regression.",
            ),
        ),
        note=(
            "Each half of the question is answered by the body of one commit. The later return to "
            "crossbeam-channel is not asked about."
        ),
    ),
    Question(
        key="fd-04",
        text=(
            "What was the motivation for changing when fd flushes stdout while it streams results, "
            "both on a terminal and when piped into another program?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/walk.rs",),
        commits=("16c2d1e1d05e815ef5b564cb7710b80853b75066",),
        facts=(
            Fact(
                "On terminals, flushing per batch improves performance by consolidating write "
                "calls without losing interactivity.",
                ("16c2d1e1d05e815ef5b564cb7710b80853b75066",),
            ),
            Fact(
                "When piped, results now appear soon after they are received, where fd could "
                "previously wait for the whole traversal before printing anything.",
                ("16c2d1e1d05e815ef5b564cb7710b80853b75066",),
            ),
        ),
        reasons=(
            StatedReason(
                "16c2d1e1d05e815ef5b564cb7710b80853b75066",
                "This provides a good balance: if the channel is empty, the receiver thread might "
                "as well flush before it goes to sleep waiting for more results.",
            ),
            StatedReason(
                "16c2d1e1d05e815ef5b564cb7710b80853b75066",
                "If the channel is non-empty, we might as well process those results before "
                "deciding to flush.",
            ),
            StatedReason(
                "16c2d1e1d05e815ef5b564cb7710b80853b75066",
                "For TTYs, this should improve performance by consolidating write() calls without "
                "sacrificing interactivity.",
            ),
            StatedReason(
                "16c2d1e1d05e815ef5b564cb7710b80853b75066",
                "For non-TTYs, we'll be flushing more often, but only when the receiver would "
                "otherwise have nothing to do, thus improving interactivity without sacrificing "
                "performance.",
            ),
            StatedReason(
                "16c2d1e1d05e815ef5b564cb7710b80853b75066",
                "This is particularly handy when fd is piped into another command (such as head or "
                "grep): with the old behaviour, fd could wait for the whole traversal to finish "
                "before printing anything.",
            ),
            StatedReason(
                "16c2d1e1d05e815ef5b564cb7710b80853b75066",
                "With the new behaviour, fd will print those results soon after they are received.",
            ),
        ),
        note="The message body describes the old and new flushing and the gain in both cases.",
    ),
    Question(
        key="fd-05",
        text=(
            "In colored output, all the parent folders of a result get one and the same directory "
            "color instead of being styled one by one. Why is it done that way?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("src/output.rs",),
        commits=("66e3ccc5e185f334b51f64b9d7d126645e12bb52",),
        facts=(
            Fact(
                "Coloring each path component separately is expensive because it needs a stat() "
                "call on each component.",
                ("66e3ccc5e185f334b51f64b9d7d126645e12bb52",),
            ),
            Fact(
                "For deep hierarchies the separate coloring can cause quadratic overhead.",
                ("66e3ccc5e185f334b51f64b9d7d126645e12bb52",),
            ),
        ),
        reasons=(
            StatedReason(
                "66e3ccc5e185f334b51f64b9d7d126645e12bb52",
                "It can be expensive to color each path component separately, requiring a stat() "
                "call on each component.",
            ),
            StatedReason(
                "66e3ccc5e185f334b51f64b9d7d126645e12bb52",
                "For deep hierarchies this can result in quadratic overhead.",
            ),
        ),
        note="The reason is in the message body, and the pinned code still works this way.",
    ),
    Question(
        key="fd-06",
        text="When did it become possible to search only for empty files and directories?",
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "src/app.rs",
            "src/walk.rs",
            "src/main.rs",
            "src/internal.rs",
            "src/fshelper/mod.rs",
            "src/filetypes.rs",
            "src/filesystem.rs",
            "src/cli.rs",
            "doc/fd.1",
        ),
        commits=("aa70c5a446ae922de4e4cd3fdbd3c91cd43fa765",),
        facts=(
            Fact(
                "The empty file type filter was added in August 2018.",
                ("aa70c5a446ae922de4e4cd3fdbd3c91cd43fa765",),
            ),
        ),
        note="One commit adds the `empty` value of --type with its help text, code and tests.",
    ),
    Question(
        key="fd-07",
        text=(
            "When was the `users` crate dropped from the --owner filter, and why was it replaced "
            "with what is used there now?"
        ),
        asked=(Asked.WHEN_CHANGED, Asked.WHY_EXISTS),
        targets=("src/filter/owner.rs", "Cargo.toml"),
        commits=("054bae01efbc034abb3e25693086073c5b96d2b9",),
        facts=(
            Fact(
                "The users crate was removed in October 2023.",
                ("054bae01efbc034abb3e25693086073c5b96d2b9",),
            ),
            Fact(
                "The users crate was no longer maintained.",
                ("054bae01efbc034abb3e25693086073c5b96d2b9",),
            ),
            Fact(
                "fd already depended on nix, which has the needed functionality, so the maintained "
                "fork uzers was not needed.",
                ("054bae01efbc034abb3e25693086073c5b96d2b9",),
            ),
        ),
        reasons=(
            StatedReason(
                "054bae01efbc034abb3e25693086073c5b96d2b9",
                "maint: Remove use of unmaintained users crate",
            ),
            StatedReason(
                "054bae01efbc034abb3e25693086073c5b96d2b9",
                "The users crate is no longer maintained.",
            ),
            StatedReason(
                "054bae01efbc034abb3e25693086073c5b96d2b9",
                "There is a maintained fork called uzers, but we already have a dependency on nix, "
                "and that has the functionality we need.",
            ),
        ),
        note="One commit removes the crate, and its body explains the choice of nix over the fork.",
    ),
    Question(
        key="fd-08",
        text=(
            "How has the number of threads fd uses when you don't pass --threads been determined "
            "over the project's history?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=("src/main.rs", "src/cli.rs", "Cargo.toml"),
        commits=(
            "5ee6365510ea2b9638bace56fd8b10c3b0b9fd2c",
            "fea16227248fe806095ab69ede11f1031c2f40e6",
            "325d419e39733a8511471438ef021a8b4116c12f",
            "b4c8a8ba563ac9c1fb79df28919abb7e4159ee16",
            "550e3b35723047065e76b461ceaf8a83619b6a4f",
        ),
        facts=(
            Fact(
                "In September 2017 the default became the number of CPU cores, read with num_cpus.",
                ("b4c8a8ba563ac9c1fb79df28919abb7e4159ee16",),
            ),
            Fact(
                "num_cpus was replaced by std::thread::available_parallelism.",
                ("325d419e39733a8511471438ef021a8b4116c12f",),
            ),
            Fact(
                "A maximum of 20 default threads was then introduced.",
                ("5ee6365510ea2b9638bace56fd8b10c3b0b9fd2c",),
            ),
            Fact(
                "The maximum was later raised to 64 threads.",
                ("fea16227248fe806095ab69ede11f1031c2f40e6",),
            ),
        ),
        note=(
            "550e3b3 added --threads and passed 0 to the walker when it was not given. The subject "
            "of b4c8a8b says N-1 threads, but its diff uses the full count from num_cpus with a "
            "minimum of 1. The limit of 20 is only in the diff, whose changelog line says 16."
        ),
    ),
    Question(
        key="fd-09",
        text=(
            "How has the handling of dangling symlinks evolved when fd is told to follow links, "
            "including how they interact with the depth filters?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=("src/walk.rs", "src/dir_entry.rs"),
        commits=(
            "bbf0f1cc1f2531ea042aeae6806ce38d26125499",
            "350b33acda4cbcdec7245d3c4794bc7ba6ad55db",
            "b3a8ff687b0d0bc4095fb23ec8dc60ff3be1308e",
            "4a89affbb4a0804c141e15abb15f20dd0cfaa13d",
            "9d73402ef2a62f41d94838fc77e8e01a66047f13",
        ),
        facts=(
            Fact(
                "Broken symlinks began to be returned as search results instead of being treated "
                "as walker errors.",
                (
                    "bbf0f1cc1f2531ea042aeae6806ce38d26125499",
                    "9d73402ef2a62f41d94838fc77e8e01a66047f13",
                ),
            ),
            Fact(
                "A depth computed from the path was recorded for broken symlinks, so --min-depth "
                "no longer drops them.",
                ("350b33acda4cbcdec7245d3c4794bc7ba6ad55db",),
            ),
            Fact(
                "The depth is now read from the error reported by the walker instead of being "
                "derived from the path.",
                ("b3a8ff687b0d0bc4095fb23ec8dc60ff3be1308e",),
            ),
        ),
        note=(
            "The first handling was reworked into its own entry type in February 2020. Three "
            "commits of 2026 add, harden and then replace the depth calculation."
        ),
    ),
    Question(
        key="fd-10",
        text=(
            "Who has made the most commits overall to contrib/completion/_fd, and why does fd ship "
            "a hand-written zsh completion instead of a generated one?"
        ),
        asked=(Asked.OWNERSHIP, Asked.WHY_EXISTS),
        targets=("contrib/completion/_fd",),
        commits=("ef1bfc750862b751de1e235a5bf7e112c5378187",),
        facts=(
            Fact(
                "The hand-written script supports options and arguments better than an "
                "auto-generated completion can.",
                ("ef1bfc750862b751de1e235a5bf7e112c5378187",),
            ),
        ),
        reasons=(
            StatedReason(
                "ef1bfc750862b751de1e235a5bf7e112c5378187",
                "This script improves completion support for options and arguments, which is hard "
                "to obtain from an auto-generated completion.",
            ),
        ),
        leaders=(("Thayne McCombs",), ("yuwk",)),
        basis=Basis.ALL_TIME,
        note=(
            "Of 20 non-merge commits on the file, Thayne McCombs has 8 and yuwk 5. Seven others "
            "have 1 each, so no third place is listed. The reason is in the commit that added it."
        ),
    ),
)
