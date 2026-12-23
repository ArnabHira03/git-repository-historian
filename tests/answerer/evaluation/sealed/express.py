from __future__ import annotations

from typing import Final

from tests.answerer.evaluation.question import Fact, Question, StatedReason
from tests.retriever.evaluation.question import Asked, Basis

PIN: Final = "43fca52d28a422c8be48fd489cbd4f2d6152bab6"

QUESTIONS: Final = (
    Question(
        key="express-01",
        text=(
            "Out of the box, a query string like user[name]=tj used to arrive as a nested object, "
            "and now it stays a flat key. Why was that default changed?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("lib/application.js", "test/req.query.js", "History.md"),
        commits=(
            "450c468d0469ea79c878084c623cd18642d7ad7d",
            "e29fa25bb49c8266041f36ceac90751706225338",
        ),
        note=(
            "The change has only a subject and two issue numbers, and its changelog line restates "
            "it. Searched all messages for query parser, querystring and extended, every diff that "
            "touches the setting name, and the current changelog and readme."
        ),
        facts=(
            Fact(
                "The default of the query parser setting was changed to simple in April 2018",
                ("450c468d0469ea79c878084c623cd18642d7ad7d",),
            ),
            Fact(
                "The setting was added in July 2014 with extended as its default",
                ("e29fa25bb49c8266041f36ceac90751706225338",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="express-02",
        text="Why was req.notify() taken out of the request object?",
        asked=(Asked.WHY_EXISTS,),
        targets=("lib/request.js", "lib/utils.js"),
        commits=(
            "28f32b9b8eb62812df669425a5988a12dc7bc4c1",
            "9413d30396278a6be0b1d319ce87c942ae5549dc",
            "3ab37028fc700e25f47d886713ae80758085ebc5",
        ),
        note=(
            "The removal has only a subject, and the changelog only lists it. Searched messages "
            "and diffs for notify, notifications, formatters and the old name flash, including "
            "the examples that were changed afterwards."
        ),
        facts=(
            Fact(
                "req.notify() was removed in November 2011",
                ("28f32b9b8eb62812df669425a5988a12dc7bc4c1",),
            ),
            Fact(
                "It was added in July 2011 as an alias of req.flash()",
                ("9413d30396278a6be0b1d319ce87c942ae5549dc",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="express-03",
        text='What made them flip the "jsonp callback" setting from on to off by default?',
        asked=(Asked.WHY_EXISTS,),
        targets=("lib/application.js", "test/res.json.js"),
        commits=(
            "f2d7bbe0e9b6615894df72abe162aa77ff511bd8",
            "089a83363fac3bb9111892acc613e5bd61256f59",
        ),
        note=(
            "The flip has only a subject with an issue number, and no comment or changelog text. "
            "Searched all messages for jsonp and every diff that touches the setting name. The "
            "separate res.jsonp() method added two days later does not explain the flip either."
        ),
        facts=(
            Fact(
                "The setting was turned off by default in August 2012",
                ("f2d7bbe0e9b6615894df72abe162aa77ff511bd8",),
            ),
            Fact(
                "It had been turned on by default in April 2012",
                ("089a83363fac3bb9111892acc613e5bd61256f59",),
            ),
        ),
        no_reason=True,
    ),
    Question(
        key="express-04",
        text=(
            "The plain text version of a redirect body started percent-encoding the target "
            "address instead of printing it as given. What problem was that meant to solve?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=("lib/response.js", "test/res.redirect.js"),
        commits=("ea5e254c7d620c41e515f30991dedc1d56097dc5",),
        note="The message body gives the reason, and the diff wraps the address in encodeURI.",
        facts=(
            Fact(
                "Some browsers, mainly old versions of IE, could sniff the plain text body "
                "and evaluate it as HTML",
                ("ea5e254c7d620c41e515f30991dedc1d56097dc5",),
            ),
            Fact(
                "That caused a cross-site scripting vulnerability",
                ("ea5e254c7d620c41e515f30991dedc1d56097dc5",),
            ),
        ),
        reasons=(
            StatedReason(
                "ea5e254c7d620c41e515f30991dedc1d56097dc5",
                "This prevents some browsers (primarily old versions of IE) from attempting to "
                "sniff the Content-Type and evaluate it as HTML, which causes a cross-site "
                "scripting vulnerability.",
            ),
        ),
    ),
    Question(
        key="express-05",
        text="Why were app.locals.use and res.locals.use removed?",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "lib/application.js",
            "lib/response.js",
            "lib/utils.js",
            "lib/middleware.js",
            "test/app.locals.js",
            "test/res.locals.js",
            "test/app.locals.use.js",
            "test/res.locals.use.js",
        ),
        commits=("4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",),
        note="The message body of the removal lists three reasons and adds a fourth after them.",
        facts=(
            Fact(
                "Removing them leaves less API and a simpler implementation",
                ("4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",),
            ),
            Fact(
                "They were difficult to inherit cleanly from subapps",
                ("4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",),
            ),
            Fact(
                "They were effectively the same as parallelized middleware",
                ("4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",),
            ),
            Fact(
                "They encouraged obscure uses scattered through the code",
                ("4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",),
            ),
        ),
        reasons=(
            StatedReason(
                "4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",
                "there are a few reasons for this: a) less API, simpler implementation ... "
                "b) difficult to inherit cleanly from subapps c) effectively the same as "
                "parallelized middleware (use connect-parallel for example)",
            ),
            StatedReason(
                "4f7c4d10513bf2b04e7ddf5c1fafacc15fa3ecf2",
                "lastly this api in a sense promotes some obscure uses since they may be "
                "scattered throughout rather than explicitly given to specific routes or used "
                "globally as middleware etc",
            ),
        ),
    ),
    Question(
        key="express-06",
        text=(
            "res.clearCookie() no longer honours a maxAge or expires that I pass in. Why does it "
            "ignore them, and when was passing them first deprecated?"
        ),
        asked=(Asked.WHY_EXISTS, Asked.WHEN_CHANGED),
        targets=("lib/response.js", "test/res.clearCookie.js", "History.md"),
        commits=(
            "82fc12a40b3e6694e9a2c9b1376e7548d95779f6",
            "f42b160bbc0c391c06cad1c6c37eea5305f78cd2",
        ),
        note=(
            "The body of the August 2024 commit states the goal of the change. The June 2024 "
            "commit adds the deprecation warnings."
        ),
        facts=(
            Fact(
                "They are ignored so that users cannot overwrite the clearing values by accident",
                ("82fc12a40b3e6694e9a2c9b1376e7548d95779f6",),
            ),
            Fact(
                "Passing them was deprecated in June 2024",
                ("f42b160bbc0c391c06cad1c6c37eea5305f78cd2",),
            ),
        ),
        reasons=(
            StatedReason(
                "82fc12a40b3e6694e9a2c9b1376e7548d95779f6",
                "this is to take into account the built-in relative expires when passing a "
                "maxAge to res.cookie",
            ),
            StatedReason(
                "82fc12a40b3e6694e9a2c9b1376e7548d95779f6",
                "I realized that using maxAge to invalidate cookies inherrently hit this "
                "relativee expires behavior, and the goal of this PR is not to rework that "
                "relative expires behavior w/ maxAge, but to prevent users from overwriting "
                "these values by accident when clearing cookies",
            ),
        ),
    ),
    Question(
        key="express-07",
        text=(
            "When did req.acceptsCharset, req.acceptsEncoding and req.acceptsLanguage start "
            "giving deprecation warnings, and when were they dropped?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "lib/request.js",
            "test/req.acceptsCharset.js",
            "test/req.acceptsEncoding.js",
            "test/req.acceptsLanguage.js",
            "History.md",
        ),
        commits=(
            "2cccbc186efdcaf089bc501a5148391b6e92f473",
            "7f2532808a876071c09e9c09a91bdf58526a8454",
            "59f2b4048a4d08e076b06ffd36f29825a023b52a",
            "ccdbe4ea375944d31b566b98b03f055b843d7509",
        ),
        note=(
            "One commit of 2014-06-23 wraps all three in deprecation warnings. Three commits of "
            "2014-11-06 remove them one at a time."
        ),
        facts=(
            Fact(
                "All three were given deprecation warnings in June 2014",
                ("2cccbc186efdcaf089bc501a5148391b6e92f473",),
            ),
            Fact(
                "req.acceptsCharset was removed in November 2014",
                ("7f2532808a876071c09e9c09a91bdf58526a8454",),
            ),
            Fact(
                "req.acceptsEncoding was removed in November 2014",
                ("59f2b4048a4d08e076b06ffd36f29825a023b52a",),
            ),
            Fact(
                "req.acceptsLanguage was removed in November 2014",
                ("ccdbe4ea375944d31b566b98b03f055b843d7509",),
            ),
        ),
    ),
    Question(
        key="express-08",
        text='When was the "subdomain offset" setting introduced, and what was it needed for?',
        asked=(Asked.WHEN_CHANGED, Asked.WHY_EXISTS),
        targets=("lib/request.js", "lib/application.js", "test/req.subdomains.js"),
        commits=("ba00e236302e9f74d0d35c1dd8522580076cab9b",),
        note=(
            "The message body of the commit that adds the setting gives both uses. A later commit "
            "only moves its default value into the application settings."
        ),
        facts=(
            Fact(
                "The setting was added in January 2013",
                ("ba00e236302e9f74d0d35c1dd8522580076cab9b",),
            ),
            Fact(
                "It helps when the base domain has more than two parts, such as example.co.uk",
                ("ba00e236302e9f74d0d35c1dd8522580076cab9b",),
            ),
            Fact(
                "It helps when running locally with domains like xxx.local",
                ("ba00e236302e9f74d0d35c1dd8522580076cab9b",),
            ),
        ),
        reasons=(
            StatedReason(
                "ba00e236302e9f74d0d35c1dd8522580076cab9b",
                'This is useful when our "base" domain contains more than two parts, e.g. '
                "example.co.uk, and also when we are running locally with domains like xxx.local.",
            ),
        ),
    ),
    Question(
        key="express-09",
        text=(
            "How has the router's automatic reply to OPTIONS requests changed since the 3.0 "
            "release candidates?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=("lib/router/index.js", "lib/router/route.js", "test/app.options.js"),
        commits=(
            "2bba69f6333eddaa140346ef3ee3226c5efb5195",
            "c3bd65eda2fd6abe9775d32da4944e802111de1a",
            "1d97599f8b2f4ea6be0b7082ac1d9d93c8d00665",
            "a3b5f6d07f880298a92164fe7f0519d736524dcf",
            "935f05bc8431a0700f737c679aa97d270794c7a5",
            "11529a2ea0294e548abae5201eae9ce5bdbb930e",
            "12626aed35a6d1ef4466fa0d67613a53db8b1149",
            "dab9222942cb9f7c3ff17abad4e0f6137c9e2cfc",
        ),
        note=(
            "The reply was removed, restored by a revert, then made to pass on unmatched paths. "
            "The pass-on change and the HEAD fix each exist twice. Smaller fixes "
            "followed in January 2015, before the router moved to its own package in July 2015."
        ),
        facts=(
            Fact(
                "The automatic reply was removed in August 2012",
                ("2bba69f6333eddaa140346ef3ee3226c5efb5195",),
            ),
            Fact(
                "It was brought back in July 2013",
                ("c3bd65eda2fd6abe9775d32da4944e802111de1a",),
            ),
            Fact(
                "Since January 2014 a request that matches no route is passed on instead of "
                "getting an empty 200 reply",
                (
                    "1d97599f8b2f4ea6be0b7082ac1d9d93c8d00665",
                    "a3b5f6d07f880298a92164fe7f0519d736524dcf",
                ),
            ),
            Fact(
                "Since January 2015 the reply also lists HEAD for GET routes",
                (
                    "935f05bc8431a0700f737c679aa97d270794c7a5",
                    "11529a2ea0294e548abae5201eae9ce5bdbb930e",
                ),
            ),
        ),
    ),
    Question(
        key="express-10",
        text=(
            "Who wrote most of the express command line app generator while it lived in this "
            "repository, and when was it moved out?"
        ),
        asked=(Asked.OWNERSHIP, Asked.WHEN_CHANGED),
        targets=("bin/express",),
        commits=("476f8deb07d48aac146a94262ea65b7991d840be",),
        note=(
            "TJ Holowaychuk has 130 of the 157 non-merge commits on bin/express, as 102, 22 and "
            "6 under three spellings. Five people tie for second place with 2 each. The removal "
            "of 2014-01-03 notes the move to express-generator in the changelog."
        ),
        facts=(
            Fact(
                "The generator was removed from the repository in January 2014",
                ("476f8deb07d48aac146a94262ea65b7991d840be",),
            ),
        ),
        leaders=(("Tj Holowaychuk", "TJ Holowaychuk", "visionmedia"),),
        basis=Basis.ALL_TIME,
    ),
)
