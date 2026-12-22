from __future__ import annotations

from typing import Final

from tests.retriever.evaluation.question import Asked, Question

PIN: Final = "76dfda3dbbe33933fa68700320ad889a3b97aa6a"

QUESTIONS: Final[tuple[Question, ...]] = (
    Question(
        key="requests-01",
        text="Why do we ship a requests.help module? What was it meant to solve?",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "src/requests/help.py",
            "requests/help.py",
            "requests/_bug.py",
        ),
        commits=(
            "567e12bfb8d0f4e2a4f6fddf0fab9ffbcbf6d49f",
            "6d082ea9724a6dc75d14c08ebe3d4f4ac7b6610f",
        ),
        held_out=False,
        reason=(
            "567e12bf adds _bug.py to print the details maintainers keep asking bug reporters "
            "for, and 6d082ea9 renames it to help.py."
        ),
    ),
    Question(
        key="requests-02",
        text="What is packages.py for, given that nothing is bundled with the library any more?",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "src/requests/packages.py",
            "requests/packages.py",
        ),
        commits=(
            "28666e5d3ae04fede9a9078aba937b0ce6380adc",
            "267ec2f9c32d16c17eb979cab1eb9b9feb8b5217",
        ),
        held_out=True,
        reason=(
            "The vendored packages were deleted in 8e17600e, 267ec2f9 restored the namespace as "
            "a module and 28666e5d made it alias the old import paths for backwards "
            "compatibility."
        ),
    ),
    Question(
        key="requests-03",
        text=(
            "Why do my credentials get dropped when a server redirects me somewhere else? Who "
            "decided that and what are the rules?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "src/requests/sessions.py",
            "requests/sessions.py",
        ),
        commits=(
            "7ba5a534ae9fc24e40b3ae6c480c9075d684727e",
            "3331e2aecdbf575dd60abef4df79c52d78610a83",
            "857e9b7ac20c3accf4cc328f594aecb8b6a644a6",
            "ea9436a5d6a5934a906e91202349aabf9af75d15",
        ),
        held_out=False,
        reason=(
            "7ba5a534 first deletes the Authorization header when the host changes, 3331e2ae "
            "strips the header when the root URL changes, and 857e9b7a and ea9436a5 refine the "
            "port and scheme exceptions."
        ),
    ),
    Question(
        key="requests-04",
        text="What are all those keys and certificates under tests/certs doing in the repo?",
        asked=(Asked.WHY_EXISTS,),
        targets=("tests/certs/",),
        commits=("a94e9b5308ffcc3d2913ab873e9810a6601a67da",),
        held_out=False,
        reason=(
            "a94e9b53 adds the folder with a local TLS server so that tests stop using "
            "badssl.com and can cover mTLS."
        ),
    ),
    Question(
        key="requests-05",
        text="why is there an AI policy in this project",
        asked=(Asked.WHY_EXISTS,),
        targets=(".github/AI_POLICY.md",),
        commits=("c4367f231b5dc54f23f2983828562ce3a7555a8a",),
        held_out=False,
        reason=(
            "The message of c4367f23 blames an influx of low-quality, duplicated pull requests "
            "made with LLMs."
        ),
    ),
    Question(
        key="requests-06",
        text=(
            "Why does a prepared request remember where the file pointer was before sending an "
            "upload?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "src/requests/models.py",
            "requests/models.py",
            "src/requests/utils.py",
            "requests/utils.py",
            "src/requests/sessions.py",
        ),
        commits=("40402cd0dd044b640b984d25233e1095fae9ec16",),
        held_out=True,
        reason=(
            "40402cd0 adds _body_position and rewind_body so a file-like body can be sent again "
            "after a redirect."
        ),
    ),
    Question(
        key="requests-07",
        text="When did we stop depending on chardet by default, and what was the reason?",
        asked=(Asked.WHEN_CHANGED, Asked.WHY_EXISTS),
        targets=(
            "setup.py",
            "src/requests/compat.py",
            "requests/compat.py",
            "src/requests/__init__.py",
            "requests/__init__.py",
        ),
        commits=("2ed84f55b22f19a1e1e8eea2e50963dce62052d3",),
        held_out=False,
        reason=(
            "2ed84f55 swaps the LGPL chardet for the MIT charset_normalizer to remove licence "
            "doubt for projects that bundle requests."
        ),
    ),
    Question(
        key="requests-08",
        text=(
            "Didn't we share one preloaded SSL context between connections at some point? What "
            "happened to it?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "src/requests/adapters.py",
            "requests/adapters.py",
        ),
        commits=(
            "9a40d1277807f0a4f26c9a37eea8ec90faa8aadc",
            "e18879932287c2bf4bcee4ddf6ccb8a69b6fc656",
            "90fee0876aea97c639b3bf698d83a12876d2f160",
        ),
        held_out=True,
        reason=(
            "9a40d127 adds the shared default SSLContext, e1887993 guards it when ssl is missing "
            "and 90fee087 reverts the caching."
        ),
    ),
    Question(
        key="requests-09",
        text="When was requests/async.py taken out?",
        asked=(Asked.WHEN_CHANGED,),
        targets=("requests/async.py",),
        commits=(
            "32327f8f7c2f457d38130b5df664ec8f29cf3053",
            "a1b6ef3f8563ee1b535b82eada0bd43fa0e5ae1a",
        ),
        held_out=False,
        reason=(
            "32327f8f deletes the module contents and a1b6ef3f removes the empty file that was "
            "left behind; 15694fa2 drops the matching gevent extra."
        ),
    ),
    Question(
        key="requests-10",
        text=(
            "When did the .netrc lookup change to match on just the host name instead of the "
            "whole network location?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "src/requests/utils.py",
            "requests/utils.py",
        ),
        commits=("96ba401c1296ab1dda74a2365ef36d88f7d144ef",),
        held_out=False,
        reason="96ba401c replaces the netloc splitting in get_netrc_auth with the parsed hostname.",
    ),
    Question(
        key="requests-11",
        text="When did .travis.yml go away for good and what replaced it?",
        asked=(Asked.WHEN_CHANGED,),
        targets=(".travis.yml",),
        commits=("9cd2d33489f95a97fdbb22a977ff4b7f51199702",),
        held_out=True,
        reason=(
            "9cd2d334 deletes the file while adding the GitHub Actions run-tests workflow; the "
            "earlier deletion 3da2f102 was undone by 0dd47525."
        ),
    ),
    Question(
        key="requests-12",
        text="When did this project finally drop Python 2?",
        asked=(Asked.WHEN_CHANGED,),
        targets=(),
        commits=("8bce583b9547c7b82d44c8e97f37cf9a16cbe758",),
        held_out=False,
        reason=(
            "The message of 8bce583b says it formally removes the remaining vestiges of Python "
            "2, across the library, setup.py and tests."
        ),
    ),
    Question(
        key="requests-13",
        text=(
            "How has streaming an upload of unknown length (chunked transfer encoding) been "
            "handled over the years?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            "src/requests/adapters.py",
            "requests/adapters.py",
            "src/requests/models.py",
            "requests/models.py",
        ),
        commits=(
            "ef8563ab36c6b52834ee9c35f6f75a424cd9ceef",
            "2da7fe08586aeaff614c017a9a834a22c937384a",
            "24bcb9eab60d2db5e71979ea391b3e5675daff1f",
            "26bea1e498d6e234fbc9ce8e07c0389bac73810b",
        ),
        held_out=False,
        reason=(
            "ef8563ab adds chunked requests by hand, 2da7fe08 moves them to urllib3, 24bcb9ea "
            "reverts that and 26bea1e4 brings it back for good."
        ),
    ),
    Question(
        key="requests-14",
        text="How did support for skipping the proxy on certain hosts grow into what it is today?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "src/requests/utils.py",
            "requests/utils.py",
            "src/requests/sessions.py",
            "requests/sessions.py",
        ),
        commits=(
            "8da100f652793f95f7dfdad588c925dfac9e71a1",
            "2c914126ba0c4865dc37c0a70f481091112a7dac",
            "6d7e8a97bbefa287366bc5d0b0b8f789532e853a",
            "85400d8d6751071ef78f042d1efa72bdcf76cc0e",
            "1c38e1f5f64c5da8a39a890d9205dd49297a9914",
        ),
        held_out=True,
        reason=(
            "8da100f6 respects no_proxy, 2c914126 adds IP ranges, 6d7e8a97 splits out "
            "should_bypass_proxies, 85400d8d accepts it in the proxies argument and 1c38e1f5 "
            "handles Windows without DNS lookups."
        ),
    ),
    Question(
        key="requests-15",
        text=(
            "Tell me the story of the bundled third-party code in requests/packages/, from the "
            "start until it was removed."
        ),
        asked=(Asked.EVOLUTION, Asked.WHEN_CHANGED),
        targets=("requests/packages/",),
        commits=(
            "7c271a466fe557f7c883f6105728f73f29cdb293",
            "1253c780113a26872d320a76489d252ff281492b",
            "3c680cc1c6ca3005ae1bee929af330d3187f24c1",
            "8e17600ef60de4faf632acb55d15cb3c178de9bb",
            "28666e5d3ae04fede9a9078aba937b0ce6380adc",
        ),
        held_out=False,
        reason=(
            "urllib3 is imported in 7c271a46, chardet in 1253c780 and idna in 3c680cc1, then "
            "8e17600e deletes the bundle and 28666e5d leaves only a compatibility module."
        ),
    ),
    Question(
        key="requests-16",
        text="What have been the big structural changes to this codebase since 2017?",
        asked=(Asked.EVOLUTION,),
        targets=(),
        commits=(
            "8e17600ef60de4faf632acb55d15cb3c178de9bb",
            "8bce583b9547c7b82d44c8e97f37cf9a16cbe758",
            "d63e94f552ebf77ccf45d97e5863ac46500fa2c7",
            "cb2c800518423e0042789ab09f8f6e719428a444",
            "561e4b6889f53584c39a67f8794c53a414f68481",
        ),
        held_out=False,
        reason=(
            "Git shows the vendored packages deleted, Python 2 removed, the move to src/, the "
            "PEP 517 build and inline types, each as one wide commit."
        ),
    ),
    Question(
        key="requests-17",
        text="How did the test suite get from a single file to the current tests folder?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "tests/",
            "test_requests.py",
        ),
        commits=(
            "e4c4c80b82e14cf60e43653d6934a7d862f00fa5",
            "82cce0212064719b80fb26628249d6b1f2ced6b7",
            "18b26d20f7d0623e4b3df9fa6538e86069df3cdb",
            "ca35c847a203b264edb57a2d6d3a2700ac69dcde",
            "a94e9b5308ffcc3d2913ab873e9810a6601a67da",
        ),
        held_out=True,
        reason=(
            "e4c4c80b removes the old tests and 82cce021 starts a single test_requests.py, "
            "18b26d20 moves it into a tests package, ca35c847 adds the test server and a94e9b53 "
            "adds local TLS."
        ),
    ),
    Question(
        key="requests-18",
        text="How has src/requests/hooks.py evolved?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "src/requests/hooks.py",
            "requests/hooks.py",
        ),
        commits=(
            "2dc556e0825bf3a235140c5af6b473945ebf4ab8",
            "07dd324e2f78ee208e35d3faa963ebab237ff95f",
            "7647e52943ad15da6bc7e52df3dfb744aa949bf8",
            "377078b0f5cc5944756635f6e506d208b421b1e1",
            "662c3edacc76d6a0e7b55b569c9fea38f8b0bc78",
        ),
        held_out=False,
        reason=(
            "Following the rename to src/ shows multiple hooks in 2dc556e0 and 7647e529, a "
            "short-lived package undone in 07dd324e, falsy responses allowed in 662c3eda and the "
            "cut-down response-only defaults in 377078b0."
        ),
    ),
    Question(
        key="requests-19",
        text="If I edit cookies.py, what else usually needs to change?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "src/requests/cookies.py",
            "requests/cookies.py",
        ),
        commits=(
            "1adba3c9e94a7408584d0d819da6aa47b34ed0bd",
            "e40c1637c915e112fabaffb39fcd73beed56ff4b",
            "3f86e22a07fb1bd91c70d3c487efbadb55f6b36a",
            "2e3169615636ceffc7aa85469464470c11d3a85e",
        ),
        held_out=False,
        reason=(
            "The top partner is requests/sessions.py, followed by requests/models.py and "
            "requests/utils.py, with tests in test_requests.py."
        ),
        leaders=(
            (
                "src/requests/sessions.py",
                "requests/sessions.py",
                "requests/session.py",
            ),
            (
                "tests/test_requests.py",
                "test_requests.py",
            ),
        ),
    ),
    Question(
        key="requests-20",
        text="Which file always moves in step with src/requests/__version__.py?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "src/requests/__version__.py",
            "requests/__version__.py",
        ),
        commits=(
            "6e83187b8feb273ed4c6cdab5efd8d54901dfab3",
            "0b401c76b6e80a4eecf3c690085b2553f6e261ca",
            "bc04dfd6dad4cb02cd92f5daa81eb562d280a761",
            "b25c87d7cb8d6a18a37fa12442b5f883f9e41741",
            "0e322af87745eff34caffe4df68456ebc20d9068",
        ),
        held_out=True,
        reason=(
            "HISTORY.md, earlier named HISTORY.rst, is changed with the version number in nearly "
            "every release commit."
        ),
        leaders=(
            (
                "HISTORY.md",
                "HISTORY.rst",
            ),
        ),
    ),
    Question(
        key="requests-21",
        text=(
            "I'm adding a new exception class. Which other files tend to be touched along with "
            "the exceptions module?"
        ),
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "src/requests/exceptions.py",
            "requests/exceptions.py",
        ),
        commits=(
            "db575eeedcfdb03bf31285afd3033e301df8b685",
            "40402cd0dd044b640b984d25233e1095fae9ec16",
            "c2aeaa3959b5754f5b39a45bceff91b196b6c986",
            "79f3e69f5eecdcd2dc09b234d72305a180f149d3",
            "2669ab797ce769ecedf5493b04cb976f33e37210",
        ),
        held_out=False,
        reason=(
            "The top partner is requests/models.py, followed by tests/test_requests.py, "
            "requests/utils.py, requests/sessions.py and requests/adapters.py."
        ),
        leaders=(
            (
                "src/requests/models.py",
                "requests/models.py",
            ),
        ),
    ),
    Question(
        key="requests-22",
        text="What normally changes alongside the little socket server in tests/testserver/?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("tests/testserver/",),
        commits=(
            "4bf88661720782670e14a0904a28ee897180b429",
            "b6d6894f539f3568597901be354a54da7606062b",
            "b473440cc1038ae9e745141ea4084291c7f8ea6d",
        ),
        held_out=True,
        reason=(
            "The top partners outside the folder are tests/test_testserver.py, "
            "tests/test_lowlevel.py, tests/test_utils.py and tests/test_requests.py."
        ),
        leaders=(("tests/test_testserver.py",),),
    ),
    Question(
        key="requests-23",
        text="What tends to change together with the basic and digest authentication handlers?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "src/requests/auth.py",
            "requests/auth.py",
        ),
        commits=(
            "814e0520ad61387e89b22806d20544adf6ce8ed5",
            "c3e6c41fc164d4348f8ce197bd0075aff05637af",
            "8bfe0d873f382ec92e4000084bb7e00505bc29b2",
            "e8bdcdb0a754ce3ec46fe167dfbd0e23f22e5ff7",
            "377078b0f5cc5944756635f6e506d208b421b1e1",
        ),
        held_out=False,
        reason=(
            "The top partner is requests/models.py, followed by requests/sessions.py and "
            "requests/utils.py."
        ),
        leaders=(
            (
                "src/requests/models.py",
                "requests/models.py",
            ),
        ),
    ),
    Question(
        key="requests-24",
        text="Back when we had a Pipfile, what was committed with it?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("Pipfile",),
        commits=(
            "6c322457a219f9f18e3aa8ed83ad1326aa565210",
            "a91905d78e1eb33af3614b24b0405ebf1f20e58d",
            "4c320ac3a2f1e6610678e808f4d05f95dd981d2a",
            "320a10d142a7cbe224f0dcb1732484fff08cdd8e",
        ),
        held_out=False,
        reason=(
            "The top partner is Pipfile.lock, which shares 14 of the 20 non-merge commits that "
            "touch Pipfile."
        ),
        leaders=(("Pipfile.lock",),),
    ),
    Question(
        key="requests-25",
        text="Who knows sessions.py best?",
        asked=(Asked.OWNERSHIP,),
        targets=(
            "src/requests/sessions.py",
            "requests/sessions.py",
        ),
        commits=(),
        held_out=False,
        reason=(
            "Following the rename to src/, Kenneth Reitz has the most non-merge commits, with "
            "Ian Cordasco second."
        ),
        leaders=(
            (
                "Kenneth Reitz",
                "☿ Kenneth Reitz",
            ),
            (
                "Ian Cordasco",
                "Ian Stapleton Cordasco",
            ),
        ),
    ),
    Question(
        key="requests-26",
        text="Who should I ask about the digest auth code?",
        asked=(Asked.OWNERSHIP,),
        targets=(
            "src/requests/auth.py",
            "requests/auth.py",
        ),
        commits=(),
        held_out=False,
        reason=(
            "Kenneth Reitz has the most commits both on the HTTPDigestAuth lines and on the "
            "whole file, and Ian Cordasco is next on the digest lines."
        ),
        leaders=(
            (
                "Kenneth Reitz",
                "☿ Kenneth Reitz",
            ),
        ),
    ),
    Question(
        key="requests-27",
        text="Which person, not a bot, looks after the workflows in .github/workflows/?",
        asked=(Asked.OWNERSHIP,),
        targets=(".github/workflows/",),
        commits=(),
        held_out=True,
        reason=(
            "Nate Prewitt has the most human commits with 36, ahead of Ian Stapleton Cordasco "
            "with 10; dependabot[bot] has more but only bumps versions."
        ),
        leaders=(
            ("Nate Prewitt",),
            (
                "Ian Cordasco",
                "Ian Stapleton Cordasco",
            ),
        ),
    ),
    Question(
        key="requests-28",
        text="Who has contributed most to the project overall?",
        asked=(Asked.OWNERSHIP,),
        targets=(),
        commits=(),
        held_out=False,
        reason=(
            "Kenneth Reitz has 2209 of the 4885 non-merge commits, far ahead of Cory Benfield "
            "and Nate Prewitt."
        ),
        leaders=(
            (
                "Kenneth Reitz",
                "☿ Kenneth Reitz",
            ),
            ("Cory Benfield",),
        ),
    ),
    Question(
        key="requests-29",
        text="who wrote most of the user guide",
        asked=(Asked.OWNERSHIP,),
        targets=("docs/user/",),
        commits=(),
        held_out=False,
        reason=(
            "Kenneth Reitz has 93 non-merge commits under docs/user/ and Cory Benfield is second "
            "with 41."
        ),
        leaders=(
            (
                "Kenneth Reitz",
                "☿ Kenneth Reitz",
            ),
            ("Cory Benfield",),
        ),
    ),
    Question(
        key="requests-30",
        text="Who are the main people behind HTTPAdapter?",
        asked=(Asked.OWNERSHIP,),
        targets=(
            "src/requests/adapters.py",
            "requests/adapters.py",
        ),
        commits=(),
        held_out=True,
        reason=(
            "Kenneth Reitz with 28 and Cory Benfield with 27 non-merge commits are almost level "
            "across the rename, followed by Nate Prewitt and Ian Cordasco."
        ),
        leaders=(
            (
                "Kenneth Reitz",
                "☿ Kenneth Reitz",
            ),
            ("Cory Benfield",),
        ),
    ),
)
