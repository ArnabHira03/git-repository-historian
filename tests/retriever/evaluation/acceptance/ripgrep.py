from __future__ import annotations

from typing import Final

from tests.retriever.evaluation.question import Asked, Basis, Question

PIN: Final = "3e85c6c148fdce38a99ceeb9d2780dc7b03b4a4f"

QUESTIONS: Final = (
    Question(
        key="ripgrep-01",
        text="There was a crates/index for a few months and now it's not there. Why was it pulled?",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "crates/index/",
            "crates/core/index/",
            "crates/core/index.rs",
            "tests/index/",
        ),
        commits=(
            "cff2849fd49557c2184a3b2858469a2bfbe20753",
            "be739c7910288905d966f87607b28435d1576295",
        ),
        held_out=True,
        reason=(
            "cff2849 (2026-10-23) deletes the indexing code as a probably failed experiment: hard "
            "to retrofit, and unclear how to reconcile with ripgrep's filtering. be739c7 "
            "(2026-07-20) added the crate and is background."
        ),
        facts=(("cff2849fd49557c2184a3b2858469a2bfbe20753",),),
    ),
    Question(
        key="ripgrep-02",
        text="why lexopt instead of clap?",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "crates/core/app.rs",
            "crates/core/args.rs",
            "crates/core/flags/",
            "Cargo.toml",
        ),
        commits=("082245dadb3854238e62b91aa95a46018cf16ef1",),
        held_out=True,
        reason=(
            "082245d (2023-10-16) replaces clap and explains it: no migration treadmill, a "
            "smaller dependency tree, simple needs, and more control over how repeated flags "
            "combine in order."
        ),
        facts=(("082245dadb3854238e62b91aa95a46018cf16ef1",),),
    ),
    Question(
        key="ripgrep-03",
        text=(
            "The binaries you download from the release page are built with link time "
            "optimization now, but the author used to say it wasn't worth it. What changed his "
            "mind?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=(
            ".github/workflows/release.yml",
            "Cargo.toml",
        ),
        commits=(
            "4c953731c4ea06ecce1a6f1e0229f1dc18a967ff",
            "b6bac8484e5466d332640c4022951061bb865329",
        ),
        held_out=True,
        reason=(
            "4c95373 (2025-10-15) switches release builds to the release-lto profile for a modest "
            "speedup at a tolerable CI cost. b6bac84 (2023-11-27) added the profile while arguing "
            "against using it, and is background."
        ),
        facts=(("4c953731c4ea06ecce1a6f1e0229f1dc18a967ff",),),
    ),
    Question(
        key="ripgrep-04",
        text="when did snapcraft.yaml get dropped, and was there a reason?",
        asked=(
            Asked.WHEN_CHANGED,
            Asked.WHY_EXISTS,
        ),
        targets=("snapcraft.yaml",),
        commits=("cbfbe9312faa96d67a68fd61ec3b3fa9d3d74ad8",),
        held_out=True,
        reason=(
            "cbfbe93 (2020-05-08) deletes snapcraft.yaml because it had not been updated in ages "
            "and its purpose was unclear."
        ),
        facts=(("cbfbe9312faa96d67a68fd61ec3b3fa9d3d74ad8",),),
    ),
    Question(
        key="ripgrep-05",
        text="--stop-on-nonmatch, when was that added",
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "crates/core/app.rs",
            "crates/core/args.rs",
            "crates/searcher/src/searcher/core.rs",
            "crates/searcher/src/searcher/mod.rs",
        ),
        commits=("6d95c130d5fb56a8641092a4808f33640bfa935c",),
        held_out=True,
        reason="6d95c13 (authored 2021-07-07) adds the flag and the searcher option behind it.",
        facts=(("6d95c130d5fb56a8641092a4808f33640bfa935c",),),
    ),
    Question(
        key="ripgrep-06",
        text="Since when can rg -z look inside brotli and zstd files?",
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "grep-cli/src/decompress.rs",
            "crates/cli/src/decompress.rs",
        ),
        commits=("0b04553affdb4e15ffd4ef2a29840cad3fc4fc7a",),
        held_out=True,
        reason=(
            "0b04553 (2018-11-03) adds the brotli and zstd commands and their globs to "
            "grep-cli/src/decompress.rs, later moved to crates/cli."
        ),
        facts=(("0b04553affdb4e15ffd4ef2a29840cad3fc4fc7a",),),
    ),
    Question(
        key="ripgrep-07",
        text=(
            "how has clickable file paths support in the terminal output changed since it first "
            "landed?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            "crates/printer/src/hyperlink.rs",
            "crates/printer/src/hyperlink/",
            "crates/printer/src/hyperlink_aliases.rs",
            "crates/core/app.rs",
            "crates/core/args.rs",
        ),
        commits=(
            "1a50324013708e3c73bfa986d273af2f8e8e3360",
            "23e21133ba6a8ca2c4d040092ad1bc22f14e8861",
            "f608d4d9b3ab210b7e6964ca7d1d7dc9c077329e",
            "8b766a2522f419ac33552b2f82ec2ad79646c601",
            "66aa4a63bb52468aa789cfa00c0643111ff03239",
        ),
        held_out=True,
        reason=(
            "1a50324 adds hyperlinks, f608d4d reworks the API and the format parser, 8b766a2 "
            "turns them off by default, and 66aa4a6 introduces HyperlinkAlias and moves the code "
            "into a hyperlink folder. 23e2113 moves PathPrinter and is background."
        ),
        facts=(
            ("1a50324013708e3c73bfa986d273af2f8e8e3360",),
            ("f608d4d9b3ab210b7e6964ca7d1d7dc9c077329e",),
            ("8b766a2522f419ac33552b2f82ec2ad79646c601",),
            ("66aa4a63bb52468aa789cfa00c0643111ff03239",),
        ),
    ),
    Question(
        key="ripgrep-08",
        text=(
            "Tell me the story of the inner literal extraction code in the regex crate, and who "
            "has done the most work on it overall"
        ),
        asked=(
            Asked.EVOLUTION,
            Asked.OWNERSHIP,
        ),
        targets=(
            "crates/regex/src/literal.rs",
            "grep-regex/src/literal.rs",
            "crates/regex/src/literalold.rs",
            "grep/src/literals.rs",
            "src/literals.rs",
        ),
        commits=(
            "d9ca5293569efb255608d3c601107bcfe7060f15",
            "ad97e9c93fc0687ba7a96680ddc749c1da664446",
            "1035f6b1ff502eb5b1a5fc49a79f45971c772d47",
            "ca740d9ace9065103036c101ca973b79e59ae85a",
            "3ac4541e9fb83ba4fc67dbbd26082d0523e87743",
            "c21302b4096f9ce1af095fbe8b14828a90ecfecb",
            "9d738ad0c009e6632d75fa3d36051e5ae7f7cce6",
        ),
        held_out=True,
        reason=(
            "d9ca529 brings the extractor into grep-regex, ca740d9 replaces it with a new one, "
            "and c21302b and 9d738ad refine that one. ad97e9c, 1035f6b and 3ac4541 are "
            "background. All-time commits over the listed paths: Andrew Gallant 32 of 36, four "
            "others 1 each."
        ),
        leaders=(("Andrew Gallant",),),
        basis=Basis.ALL_TIME,
        facts=(
            ("d9ca5293569efb255608d3c601107bcfe7060f15",),
            ("ca740d9ace9065103036c101ca973b79e59ae85a",),
            (
                "c21302b4096f9ce1af095fbe8b14828a90ecfecb",
                "9d738ad0c009e6632d75fa3d36051e5ae7f7cce6",
            ),
        ),
    ),
    Question(
        key="ripgrep-09",
        text=(
            "ripgrep used to run its builds on Travis and AppVeyor. How did the move away from "
            "those play out?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            ".travis.yml",
            "appveyor.yml",
            ".github/workflows/",
            "ci/",
        ),
        commits=(
            "4858267f3b97fe2823d2ce104c1f90ec93eee8d7",
            "0fb3f6a15987c4090fbea2b4deeaceaae58e8853",
            "0373f6ddb0ed8a2adba1574e72ff7fc0e24a6da7",
            "da3431b4780a2654cdbb35613ff428cdef3fc8fe",
            "cda9acb876277c3a703ddd99c4d06db2dd2a11e2",
            "c0d78240dfe4e67244767296e1f89284925d6d82",
        ),
        held_out=True,
        reason=(
            "4858267 (2019-08-31) adds a first GitHub Actions config, da3431b (2020-02-18) "
            "switches the build over, cda9acb (2020-03-15) rebuilds releases there, and c0d7824 "
            "the same day deletes the Travis and AppVeyor files. 0fb3f6a pauses the attempt and "
            "0373f6d soft-disables the old services as background."
        ),
        facts=(
            ("4858267f3b97fe2823d2ce104c1f90ec93eee8d7",),
            ("da3431b4780a2654cdbb35613ff428cdef3fc8fe",),
            ("cda9acb876277c3a703ddd99c4d06db2dd2a11e2",),
            ("c0d78240dfe4e67244767296e1f89284925d6d82",),
        ),
    ),
    Question(
        key="ripgrep-10",
        text="back when doc/rg.1.md existed, what did people have to update together with it?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("doc/rg.1.md",),
        commits=(
            "1595f0faf594be5d303b1783857d23a0fda74230",
            "925d0db9f032be79bfcd9cf618063dbe6ffc4f93",
            "b65a8c353b1d214f2b26be61b715059727ce94bb",
            "8eeb0c0b60da59828a48d995e969bdba5816ea31",
        ),
        held_out=True,
        reason=(
            "Of 60 commits on doc/rg.1.md, none over 30 files, doc/rg.1 shares 53, src/args.rs 39 "
            "and src/app.rs 31."
        ),
        leaders=(
            ("doc/rg.1",),
            (
                "src/args.rs",
                "crates/core/args.rs",
            ),
            (
                "src/app.rs",
                "crates/core/app.rs",
            ),
        ),
    ),
    Question(
        key="ripgrep-11",
        text="Which file tends to get edited alongside .github/workflows/ci.yml?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(".github/workflows/ci.yml",),
        commits=(
            "48a6ad93f152dc848f1883ceb3bf2c7baab6738c",
            "7c2161d68755e2c47db26717f6757f5099d500e4",
            "bb0cbae3121f19e5319b28519b4c287dd49cb941",
            "827082a33ae7d86846a103ef14fb9ff297587049",
        ),
        held_out=True,
        reason=(
            "release.yml shares 15 of the 42 commits on ci.yml that touch at most 30 files, ahead "
            "of Cargo.toml with 8. Counting all 43 commits gives 16 and 9."
        ),
        leaders=((".github/workflows/release.yml",),),
    ),
    Question(
        key="ripgrep-12",
        text=(
            "I'm adding a language to the built-in list of file types, is there anything else "
            "that people commonly touch when they do that?"
        ),
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "crates/ignore/src/default_types.rs",
            "ignore/src/default_types.rs",
        ),
        commits=(
            "962d47e6a1208cf2187cd34c2a7f6cf32e2a4903",
            "99bf2b01dc261bccc6912ad733fc5f353ac411d5",
            "96cfc0ed133d4e4614c49463e8cae65afa65c55c",
            "792451e3315e86fc66b1fd4eaeddf8433b6b32ac",
        ),
        held_out=True,
        reason=(
            "CHANGELOG.md shares 16 of the 109 commits on default_types.rs that touch at most 30 "
            "files, and the next file shares 2. Most of these commits touch the list alone. "
            "Counting all 111 commits keeps CHANGELOG.md first with 16."
        ),
        leaders=(("CHANGELOG.md",),),
    ),
    Question(
        key="ripgrep-13",
        text="Before it was deleted, who had contributed the most to crates/core/app.rs in total?",
        asked=(Asked.OWNERSHIP,),
        targets=(
            "crates/core/app.rs",
            "src/app.rs",
        ),
        commits=(),
        held_out=True,
        reason=(
            "All-time commits following the rename from src/app.rs, out of 168: Andrew Gallant "
            "95, dana 12, Balaji Sivaraman 6."
        ),
        leaders=(
            ("Andrew Gallant",),
            ("dana",),
            ("Balaji Sivaraman",),
        ),
        basis=Basis.ALL_TIME,
    ),
    Question(
        key="ripgrep-14",
        text="who has been working on the zsh completions recently",
        asked=(Asked.OWNERSHIP,),
        targets=(
            "crates/core/flags/complete/rg.zsh",
            "complete/_rg",
        ),
        commits=(),
        held_out=True,
        reason=(
            "In the 365 days before 2026-11-24, dana has 9 commits on rg.zsh and ump45nose has 2. "
            "Three others have 1 each."
        ),
        leaders=(
            ("dana",),
            ("ump45nose",),
        ),
        basis=Basis.RECENT,
    ),
    Question(
        key="ripgrep-15",
        text=(
            "I've got a gnarly gitignore matching question. Who knows the crates/ignore code best?"
        ),
        asked=(Asked.OWNERSHIP,),
        targets=(
            "crates/ignore/",
            "ignore/",
        ),
        commits=(),
        held_out=True,
        reason=(
            "Recency-weighted commits on crates/ignore/ and its old folder ignore/, out of 486: "
            "Andrew Gallant 22.03, Charlie Marsh 5.62, next 1.98."
        ),
        leaders=(
            ("Andrew Gallant",),
            ("Charlie Marsh",),
        ),
        basis=Basis.WEIGHTED,
    ),
)
