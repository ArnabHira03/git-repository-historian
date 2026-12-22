from __future__ import annotations

from typing import Final

from tests.retriever.evaluation.question import Asked, Basis, Question

PIN: Final = "76dfda3dbbe33933fa68700320ad889a3b97aa6a"

QUESTIONS: Final = (
    Question(
        key="requests-a01",
        text="what was the reason for splitting _internal_utils.py out of utils.py",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "src/requests/_internal_utils.py",
            "requests/_internal_utils.py",
            "src/requests/utils.py",
            "requests/utils.py",
        ),
        commits=("f002b73026bdc136654ba545296898af9a88007a",),
        held_out=True,
        reason=(
            "The commit creating the file moves to_native_string there and names a circular "
            "dependency as the cause."
        ),
        facts=(("f002b73026bdc136654ba545296898af9a88007a",),),
    ),
    Question(
        key="requests-a02",
        text=(
            "Is there a point to requests having a JSONDecodeError of its own? I'd expect "
            "the one from the json module to just come through."
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "src/requests/exceptions.py",
            "requests/exceptions.py",
            "src/requests/models.py",
            "requests/models.py",
            "src/requests/compat.py",
            "requests/compat.py",
        ),
        commits=(
            "db575eeedcfdb03bf31285afd3033e301df8b685",
            "2d5517682b3b38547634d153cea43d48fbc8cdb5",
        ),
        held_out=True,
        reason=(
            "The class was added so response.json() raises one consistent type whichever "
            "JSON library is in use. The later commit closes a leftover gap and is "
            "background."
        ),
        facts=(("db575eeedcfdb03bf31285afd3033e301df8b685",),),
    ),
    Question(
        key="requests-a03",
        text=(
            "At some point we stopped carrying our own copy of the root certificates and "
            "simply relied on certifi. When was that?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "requests/cacert.pem",
            "src/requests/certs.py",
            "requests/certs.py",
        ),
        commits=(
            "a00b7e4b25e041a62b634adc67cb02d7c3667c3e",
            "0d7de6430eef0cf09f9662746daf0c28d83f144e",
            "7a51337ce0c939a2b9232c86e434c4478dbd1949",
        ),
        held_out=True,
        reason=(
            "The bundled file was deleted on 2017-05-26 and the fallback to it was removed "
            "a minute later. Preferring certifi when installed dates from 2014 and is "
            "background."
        ),
        facts=(
            ("a00b7e4b25e041a62b634adc67cb02d7c3667c3e",),
            ("0d7de6430eef0cf09f9662746daf0c28d83f144e",),
        ),
    ),
    Question(
        key="requests-a04",
        text=(
            "When did status 308 start being called permanent_redirect rather than "
            "resume_incomplete, and what prompted the rename?"
        ),
        asked=(
            Asked.WHEN_CHANGED,
            Asked.WHY_EXISTS,
        ),
        targets=(
            "src/requests/status_codes.py",
            "requests/status_codes.py",
            "src/requests/models.py",
            "requests/models.py",
            "src/requests/sessions.py",
            "requests/sessions.py",
        ),
        commits=(
            "ec3a2e6f04a6e268cbae747e9f1ff6ea4217f8b2",
            "da3178f377b34230792c70a48cc992500578316f",
        ),
        held_out=True,
        reason=(
            "Renamed on 2014-06-11 to follow RFC 7238. The old names came back as aliases "
            "the same day so that existing apps keep working, which is background."
        ),
        facts=(("ec3a2e6f04a6e268cbae747e9f1ff6ea4217f8b2",),),
    ),
    Question(
        key="requests-a05",
        text="give me a rundown of how request timeouts have worked since the early days",
        asked=(Asked.EVOLUTION,),
        targets=(
            "src/requests/adapters.py",
            "requests/adapters.py",
            "src/requests/models.py",
            "requests/models.py",
            "src/requests/exceptions.py",
            "requests/exceptions.py",
            "src/requests/api.py",
            "requests/api.py",
            "src/requests/sessions.py",
            "requests/sessions.py",
            "requests/core.py",
        ),
        commits=(
            "d93731213afad71d8125551ebcbdda0a66691622",
            "a00dc1abf37a0348e963d4e061c3f820bddca09d",
            "7c206c74ba270bdfa2e748c33e4c6c89deea517b",
            "c2aeaa3959b5754f5b39a45bceff91b196b6c986",
            "a180db963f08ab1a3b1fd036b3cd5f6bae791a5a",
        ),
        held_out=True,
        reason=(
            "An optional global socket timeout came first, then a dedicated Timeout "
            "exception, separate connect and read limits as a tuple, and finally urllib3 "
            "Timeout objects. Passing the value to urllib3 is background."
        ),
        facts=(
            ("d93731213afad71d8125551ebcbdda0a66691622",),
            ("a00dc1abf37a0348e963d4e061c3f820bddca09d",),
            ("c2aeaa3959b5754f5b39a45bceff91b196b6c986",),
            ("a180db963f08ab1a3b1fd036b3cd5f6bae791a5a",),
        ),
    ),
    Question(
        key="requests-a06",
        text=(
            "CaseInsensitiveDict seems to have been reworked a few times. What did it go through?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(
            "src/requests/structures.py",
            "requests/structures.py",
        ),
        commits=(
            "5172d24e66d748459963bc6a344a68023e44e183",
            "5962c0ea8609837454e79bad9e0a94ae5099ad23",
            "f7596c75dce4e87ab83bdf74e8f120a4b1a5ff03",
            "4c04469cfb22c31871b33c0344c73f636109fda9",
        ),
        held_out=True,
        reason=(
            "Created in 2011, rewritten in 2013 as a MutableMapping that remembers key "
            "case, and given an ordered store in 2016. The short step of subclassing dict "
            "is background."
        ),
        facts=(
            ("5172d24e66d748459963bc6a344a68023e44e183",),
            ("f7596c75dce4e87ab83bdf74e8f120a4b1a5ff03",),
            ("4c04469cfb22c31871b33c0344c73f636109fda9",),
        ),
    ),
    Question(
        key="requests-a07",
        text=(
            "About to edit src/requests/api.py. Going by past commits, what tends to get "
            "edited in the same go?"
        ),
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "src/requests/api.py",
            "requests/api.py",
        ),
        commits=(
            "c008bf38836a2b5621ba7b352e9fcecacac4ee93",
            "b8a577050dc4345b87afc0cd67193537fac41350",
            "81e88b70bd757f5ca5e9bc418a17369c13c6abf2",
            "d72d1162142d1bf8b1b5711c664fbbd674f349d1",
            "0c4342a3a67834ce99ad73a7f3a6a0fe1780b19b",
        ),
        held_out=True,
        reason=(
            "Of 142 commits on the file touching at most 30 files, models.py is in 50 and "
            "sessions.py in 40. The next files are in 13. Counting all 143 commits keeps "
            "the order."
        ),
        leaders=(
            (
                "src/requests/models.py",
                "requests/models.py",
            ),
            (
                "src/requests/sessions.py",
                "requests/sessions.py",
            ),
        ),
    ),
    Question(
        key="requests-a08",
        text=(
            "Whenever the quickstart page of the docs is updated, is there another page "
            "that usually gets updated too?"
        ),
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("docs/user/quickstart.rst",),
        commits=(
            "35a1874912fff2a1f098d3e5d45984b97968f5fd",
            "7c55446b7ec0978d38fceda5ad4bc45e5b26f1f1",
            "0924069b689c7323f47444b6a19bc037c43b49e2",
            "698b93b86dd88ed68ee6dc02c60f5defcc4b5995",
            "7a9419ce356d0be0383ec83b14e66658ea7f96be",
        ),
        held_out=True,
        reason=(
            "Of 173 commits on the page, 24 also touch docs/user/advanced.rst. The next "
            "files are in 9. No commit on the page touches more than 30 files."
        ),
        leaders=(("docs/user/advanced.rst",),),
    ),
    Question(
        key="requests-a09",
        text="I've got a patch ready for src/requests/_types.py, who should review it?",
        asked=(Asked.OWNERSHIP,),
        targets=("src/requests/_types.py",),
        commits=(),
        held_out=True,
        reason=(
            "Weighted by age, Nate Prewitt has 4.09 from 6 of the 7 commits and Sebastian "
            "Meyer 0.68 from the other one."
        ),
        leaders=(
            ("Nate Prewitt",),
            ("Sebastian Meyer",),
        ),
        basis=Basis.WEIGHTED,
    ),
    Question(
        key="requests-a10",
        text=(
            "Over the whole life of the project, whose commits account for most of the "
            "sidebar templates on the docs site?"
        ),
        asked=(Asked.OWNERSHIP,),
        targets=("docs/_templates/",),
        commits=(),
        held_out=True,
        reason=(
            "Kenneth Reitz has 120 of the 152 commits on the folder under his plain name. "
            "The next author, Jon Dufresne, has 5."
        ),
        leaders=(
            (
                "Kenneth Reitz",
                "☿ Kenneth Reitz",
            ),
        ),
        basis=Basis.ALL_TIME,
    ),
)
