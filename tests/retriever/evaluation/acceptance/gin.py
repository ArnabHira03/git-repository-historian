from __future__ import annotations

from typing import Final

from tests.retriever.evaluation.question import Asked, Basis, Question

PIN: Final = "fb80bbdcf8d22f4e2fdc49adaae49ea2b58509f7"

QUESTIONS: Final = (
    Question(
        key="gin-01",
        text="why does gin set a ReadHeaderTimeout for me when I just call Run, and since when?",
        asked=(
            Asked.WHY_EXISTS,
            Asked.WHEN_CHANGED,
        ),
        targets=("gin.go",),
        commits=("d8f2d588d7573b3438cfc95b7a47f9ec8966273c",),
        held_out=True,
        reason=(
            "d8f2d58 (2026-09-19) adds Engine.ReadHeaderTimeout with a 10s default because Run, "
            "RunTLS and RunListener left servers open to slowloris-style exhaustion. It is the "
            "only commit that introduces the name."
        ),
        facts=(("d8f2d588d7573b3438cfc95b7a47f9ec8966273c",),),
    ),
    Question(
        key="gin-02",
        text=(
            "Our security reviewer noticed that checking a basic auth password isn't a plain "
            "string comparison. What was the reason for that?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("auth.go",),
        commits=("b01605bb5b43dbf33781970af5ad6633e5549fd1",),
        held_out=True,
        reason=(
            "b01605b (2021-01-13) replaces == with subtle.ConstantTimeCompare in searchCredential "
            "to fix a timing oracle."
        ),
        facts=(("b01605bb5b43dbf33781970af5ad6633e5549fd1",),),
    ),
    Question(
        key="gin-03",
        text="whats the point of internal/bytesconv, can't we just convert strings the normal way",
        asked=(Asked.WHY_EXISTS,),
        targets=("internal/bytesconv/",),
        commits=("982daeb1ecdced87bbef6c11783a640eb88a193a",),
        held_out=True,
        reason=(
            "982daeb (2020-01-18) creates the folder for zero-copy conversion between string and "
            "byte slice, with benchmarks showing one allocation dropping to none."
        ),
        facts=(("982daeb1ecdced87bbef6c11783a640eb88a193a",),),
    ),
    Question(
        key="gin-04",
        text="AUTHORS.md seems to be gone. When did that happen and what was the thinking?",
        asked=(
            Asked.WHEN_CHANGED,
            Asked.WHY_EXISTS,
        ),
        targets=("AUTHORS.md",),
        commits=("a749e4d33c2db35835581c60604720614e570cd6",),
        held_out=True,
        reason=(
            "a749e4d (2026-03-15) deletes the file because the hand-kept list had no automation, "
            "and links to the GitHub contributors page instead."
        ),
        facts=(("a749e4d33c2db35835581c60604720614e570cd6",),),
    ),
    Question(
        key="gin-05",
        text="In which change did RunQUIC show up?",
        asked=(Asked.WHEN_CHANGED,),
        targets=("gin.go",),
        commits=("3ac729dc4a497d360a23b9d7e766c622b3c99f51",),
        held_out=True,
        reason=(
            "3ac729d (2024-05-09) adds RunQUIC to gin.go on top of quic-go. No earlier commit "
            "mentions http3."
        ),
        facts=(("3ac729dc4a497d360a23b9d7e766c622b3c99f51",),),
    ),
    Question(
        key="gin-06",
        text=(
            "I remember gin parsing YAML with gopkg.in/yaml, when was it swapped for a different "
            "library?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "binding/yaml.go",
            "render/yaml.go",
            "go.mod",
        ),
        commits=("cf4775283ec30cda685355b5016c5abd2a56884e",),
        held_out=True,
        reason=(
            "cf47752 (2025-06-21) replaces gopkg.in/yaml.v3 with github.com/goccy/go-yaml in both "
            "binding/yaml.go and render/yaml.go."
        ),
        facts=(("cf4775283ec30cda685355b5016c5abd2a56884e",),),
    ),
    Question(
        key="gin-07",
        text=(
            "Walk me through how gin's idea of which proxies to believe for the client's real "
            "address has developed"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            "gin.go",
            "context.go",
        ),
        commits=(
            "bfc8ca285eb46dad60e037d57c545cd260636711",
            "dd8a27c0b6fbbfd192c5586ba3165700f535ac7f",
            "39181329dee3a14fa2210c72245811c07d5e72b6",
            "5929d521715610c9dd14898ebbe1d188d5de8937",
            "2d3d6d2f1355f21a77f8ef6cf45a5bc531c8c935",
            "0be805a67503c5ad903c57940b7e9c19d88d522a",
            "87811a97bddbe552ddd7f5ae2fa7bb949e787862",
            "9914178584e42458ff7d23891463a880f58c9d86",
            "b2b489dbf4826c2c630717a77fd5e42774625410",
        ),
        held_out=True,
        reason=(
            "bfc8ca2 introduces TrustedProxies, dd8a27c and 2d3d6d2 add TrustedPlatform, 3918132 "
            "moves the list behind SetTrustedProxies with an unsafe-default warning, 5929d52 "
            "checks every hop in reverse, and b2b489d always trusts unix sockets. The IPv6 "
            "default (0be805a, 87811a9) and repeated headers (9914178) are background."
        ),
        facts=(
            ("bfc8ca285eb46dad60e037d57c545cd260636711",),
            (
                "dd8a27c0b6fbbfd192c5586ba3165700f535ac7f",
                "2d3d6d2f1355f21a77f8ef6cf45a5bc531c8c935",
            ),
            ("39181329dee3a14fa2210c72245811c07d5e72b6",),
            ("5929d521715610c9dd14898ebbe1d188d5de8937",),
            ("b2b489dbf4826c2c630717a77fd5e42774625410",),
        ),
    ),
    Question(
        key="gin-08",
        text=(
            "history of SaveUploadedFile pls, especially what it does with directories and "
            "permissions"
        ),
        asked=(Asked.EVOLUTION,),
        targets=("context.go",),
        commits=(
            "93b3a0d7ec95c33dc327397ab1756c36853328ee",
            "45c758e2f9d36ee6a6e7d8b2131474970e41b12d",
            "e46bd521859fdfc83c508f1d42c92cb7f91e9fcb",
            "a4baac6e5e030ca707e519a3bf209d25699e3902",
            "d9307dbcbbe796a64d9e0ef23452da888dd7f904",
        ),
        held_out=True,
        reason=(
            "93b3a0d adds the method, 45c758e makes it create the parent directory, e46bd52 adds "
            "the optional permission and a chmod, and d9307db skips the chmod for directories "
            "that already exist. a4baac6 only tidies the code."
        ),
        facts=(
            ("93b3a0d7ec95c33dc327397ab1756c36853328ee",),
            ("45c758e2f9d36ee6a6e7d8b2131474970e41b12d",),
            ("e46bd521859fdfc83c508f1d42c92cb7f91e9fcb",),
            ("d9307dbcbbe796a64d9e0ef23452da888dd7f904",),
        ),
    ),
    Question(
        key="gin-09",
        text=(
            "How did the pluggable JSON packages get from the old json folder to codec/json, and "
            "what was added along the way?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            "json/",
            "internal/json/",
            "codec/json/",
        ),
        commits=(
            "ce670a64977a513d8caa58c143471ddbbf641bd4",
            "72db8acd99feab85e81ac6e2ebd16c76e0f986be",
            "c0418c48e45eabbeceabdaef1b70e4221b980cdd",
            "8374ed2268e39c1033f6f3dc5c794b399285f164",
            "688a429d19d8c804447bb889d3635e2c31a5564d",
        ),
        held_out=True,
        reason=(
            "ce670a6 creates json/ with jsoniter behind a build tag, 72db8ac renames it to "
            "internal/json, c0418c4 adds go-json, 8374ed2 adds sonic, and 688a429 deletes "
            "internal/json in favour of codec/json with a codec that can be replaced at runtime."
        ),
        facts=(
            ("ce670a64977a513d8caa58c143471ddbbf641bd4",),
            ("72db8acd99feab85e81ac6e2ebd16c76e0f986be",),
            ("c0418c48e45eabbeceabdaef1b70e4221b980cdd",),
            ("8374ed2268e39c1033f6f3dc5c794b399285f164",),
            ("688a429d19d8c804447bb889d3635e2c31a5564d",),
        ),
    ),
    Question(
        key="gin-10",
        text="when version.go gets bumped, which other file normally goes with it?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("version.go",),
        commits=(
            "6ad6205e9c94a4b8a320219e28c37c29d22a7a2c",
            "6ebb945bd7ac10b0fec87299129b6d9603e1e4ab",
            "e72e584d1abae00fb42ef9aba1ea262c062ba2dc",
            "51c7d001e086ef3eda9cb08d5bbb63c605ec06af",
        ),
        held_out=True,
        reason=(
            "CHANGELOG.md shares 14 of the 22 commits on version.go that touch at most 30 files. "
            "The next files, README.md and go.mod, share 3 each. Counting all 23 commits keeps "
            "CHANGELOG.md first with 14."
        ),
        leaders=(("CHANGELOG.md",),),
    ),
    Question(
        key="gin-11",
        text=(
            "If I change the radix tree that matches routes, what else will I probably have to edit"
        ),
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("tree.go",),
        commits=(
            "4621b7ac982335d9a74432e182dd2bfc6d841431",
            "9f598a31aafb92d675f38f1c8371e4ac76f858bf",
            "386d244068db3693f938db4ead6d1f5f85942e3f",
            "8b9c55e8b059a1ffcc69e3b5dc0b9d583958811f",
        ),
        held_out=True,
        reason=(
            "tree_test.go shares 26 of the 71 commits on tree.go that touch at most 30 files, "
            "ahead of gin.go with 17 and context.go with 13. Counting all 72 commits gives the "
            "same order (27, 18, 14)."
        ),
        leaders=(
            ("tree_test.go",),
            ("gin.go",),
        ),
    ),
    Question(
        key="gin-12",
        text="RouterGroup: what usually moves in the same commit as it?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("routergroup.go",),
        commits=(
            "9e4407975621702acda5bf585dce03f368a88070",
            "4238c5b83dd5dac22737a8be14683e8d4edce70e",
            "fc5e3557242901e24016d4474168515434871dd5",
            "3066c3575440ea1f5d9a9633ce889c15101eb117",
            "022304e7d96bbf5f8b30e6332578a2ff09a4c240",
        ),
        held_out=True,
        reason=(
            "gin.go shares 23 of the 65 commits on routergroup.go that touch at most 30 files. "
            "context.go follows with 16 and routergroup_test.go with 15, too close to rank. "
            "Counting all 67 commits keeps gin.go first with 25."
        ),
        leaders=(("gin.go",),),
    ),
    Question(
        key="gin-13",
        text="Who wrote most of the render folder over the whole life of the project?",
        asked=(Asked.OWNERSHIP,),
        targets=("render/",),
        commits=(),
        held_out=True,
        reason=(
            "All-time commits on render/ out of 136: Manu Mtz-Almeida 37 over all spellings, "
            "thinkerou and 田欧 21 together (one address, 6 and 15), Bo-Yi Wu 6."
        ),
        leaders=(
            (
                "Manu Mtz-Almeida",
                "Manu Mtz.-Almeida",
                "Manu MA",
            ),
            (
                "田欧",
                "thinkerou",
            ),
        ),
        basis=Basis.ALL_TIME,
    ),
    Question(
        key="gin-14",
        text="who's been looking after the GitHub Actions setup lately?",
        asked=(Asked.OWNERSHIP,),
        targets=(".github/workflows/",),
        commits=(),
        held_out=True,
        reason=(
            "In the 365 days before 2026-12-19, Bo-Yi Wu has 5 commits on .github/workflows/ and "
            "Bob Du has 1. Nobody else has any."
        ),
        leaders=(
            (
                "Bo-Yi Wu",
                "appleboy",
            ),
            ("Bob Du",),
        ),
        basis=Basis.RECENT,
    ),
    Question(
        key="gin-15",
        text="I want a review on a tweak to the [GIN-debug] startup messages, who should I ask?",
        asked=(Asked.OWNERSHIP,),
        targets=("debug.go",),
        commits=(),
        held_out=True,
        reason=(
            "Recency-weighted commits on debug.go out of 50: Bo-Yi Wu 2.88, OHZEKI Naoki 0.97, "
            "next 0.37."
        ),
        leaders=(
            (
                "Bo-Yi Wu",
                "appleboy",
            ),
            ("OHZEKI Naoki",),
        ),
        basis=Basis.WEIGHTED,
    ),
)
