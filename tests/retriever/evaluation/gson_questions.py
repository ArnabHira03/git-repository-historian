from __future__ import annotations

from typing import Final

from tests.retriever.evaluation.question import Asked, Question

PIN: Final = "e44a74aa314719656369f5f6773fe0d358f8a8cd"

QUESTIONS: Final[tuple[Question, ...]] = (
    Question(
        key="gson-01",
        text="What problem is ReflectionAccessFilter meant to solve, and when did it arrive?",
        asked=(Asked.WHY_EXISTS,),
        targets=("gson/src/main/java/com/google/gson/ReflectionAccessFilter.java",),
        commits=("e82637c4856b026f1ff2575c5e3d60c516391b79",),
        held_out=False,
        reason=(
            "The file is added by the 2022 commit that lets users block or limit reflective "
            "access to classes."
        ),
    ),
    Question(
        key="gson-02",
        text="Why do we have a TroubleshootingGuide class inside the internal package?",
        asked=(Asked.WHY_EXISTS,),
        targets=("gson/src/main/java/com/google/gson/internal/TroubleshootingGuide.java",),
        commits=("cbad1aa79f9a41f0e0887c2c0159fa9aee1cdf3b",),
        held_out=True,
        reason=(
            "The commit that adds the file says exception messages should link to the "
            "troubleshooting guide."
        ),
    ),
    Question(
        key="gson-03",
        text="What's the reason the jar ships its own gson.pro?",
        asked=(Asked.WHY_EXISTS,),
        targets=("gson/src/main/resources/META-INF/proguard/gson.pro",),
        commits=("43396e45fd1f03e408e0e83b168a72a0f3e0b84e",),
        held_out=False,
        reason=(
            "The commit that adds the file says these library rules are applied automatically "
            "for all users of Gson."
        ),
    ),
    Question(
        key="gson-04",
        text=(
            "Why is there an option to stop Gson creating objects without calling a constructor?"
        ),
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "gson/src/main/java/com/google/gson/GsonBuilder.java",
            "gson/src/main/java/com/google/gson/internal/ConstructorConstructor.java",
            "gson/src/main/java/com/google/gson/internal/UnsafeAllocator.java",
        ),
        commits=("615c8835d309e1be512dd98809b48332ce70250d",),
        held_out=True,
        reason=(
            "The wording avoids the name disableJdkUnsafe, which this commit adds to "
            "GsonBuilder and ConstructorConstructor."
        ),
    ),
    Question(
        key="gson-05",
        text="Why does deserializing a number with an enormous exponent get rejected?",
        asked=(Asked.WHY_EXISTS,),
        targets=(
            "gson/src/main/java/com/google/gson/internal/NumberLimits.java",
            "gson/src/main/java/com/google/gson/internal/LazilyParsedNumber.java",
            "gson/src/main/java/com/google/gson/ToNumberPolicy.java",
            "gson/src/main/java/com/google/gson/internal/bind/TypeAdapters.java",
        ),
        commits=("6a9d240f786bfe6602ae5dafd6da23b4fb3043fc",),
        held_out=False,
        reason=(
            "NumberLimits is added by the commit that puts limits on BigDecimal and BigInteger "
            "deserialization."
        ),
    ),
    Question(
        key="gson-06",
        text="Why do the SQL date and time adapters sit in a package of their own?",
        asked=(Asked.WHY_EXISTS,),
        targets=("gson/src/main/java/com/google/gson/internal/sql/",),
        commits=("380c4ec12c7a8b2b85cc3a8ac78b3f123162c70c",),
        held_out=False,
        reason=(
            "This commit moves the adapters out of internal/bind by rename so that the java.sql "
            "dependency is optional."
        ),
    ),
    Question(
        key="gson-07",
        text="There used to be a codegen module. When was it dropped?",
        asked=(Asked.WHEN_CHANGED,),
        targets=("codegen/",),
        commits=("b2b1424582f973457e15f4eeba35cd3c0c0ed2b6",),
        held_out=False,
        reason=(
            "The commit deletes every file under codegen and removes the module from the parent "
            "pom."
        ),
    ),
    Question(
        key="gson-08",
        text="What was GraphAdapterBuilder for, and why is it gone?",
        asked=(Asked.WHEN_CHANGED, Asked.WHY_EXISTS),
        targets=("extras/src/main/java/com/google/gson/graph/GraphAdapterBuilder.java",),
        commits=(
            "6ec6caa49da4fb28dcf51428dcb45838d98b7966",
            "dbf0f0416596add88c9d38b3e80b4e44059863ca",
        ),
        held_out=True,
        reason=(
            "The first commit adds circular reference support as an extension and the second "
            "deletes it because nothing uses it and it blocked a change to reflective "
            "construction."
        ),
    ),
    Question(
        key="gson-09",
        text=(
            "Did Gson ever refuse bare unquoted strings when parsing leniently, and was that "
            "undone?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "gson/src/main/java/com/google/gson/stream/JsonReader.java",
            "gson/src/main/java/com/google/gson/JsonParser.java",
            "gson/src/main/java/com/google/gson/Gson.java",
        ),
        commits=(
            "0a3f5fa801954b07d0041d8a7dc6f87dc210a470",
            "1c5f5132d8cc9b3578070b8c570ccf8d8d2e8f8c",
        ),
        held_out=False,
        reason=(
            "The first commit requires quotes even in lenient mode and the second, eight days "
            "later, reverts most of it."
        ),
    ),
    Question(
        key="gson-10",
        text="When did plain maps stop being deserialized into Gson's own tree map?",
        asked=(Asked.WHEN_CHANGED,),
        targets=(
            "gson/src/main/java/com/google/gson/internal/ConstructorConstructor.java",
            "gson/src/main/java/com/google/gson/internal/bind/ObjectTypeAdapter.java",
            "gson/src/main/java/com/google/gson/internal/LinkedTreeMap.java",
        ),
        commits=("866bc38923123f4ad8025c3c363511deb4380edf",),
        held_out=False,
        reason=(
            "The commit makes LinkedHashMap the default because the JDK and Android already "
            "have equal DoS protection."
        ),
    ),
    Question(
        key="gson-11",
        text=("What happened to the Unsafe hack that silenced illegal access warnings on Java 9?"),
        asked=(Asked.WHEN_CHANGED, Asked.WHY_EXISTS),
        targets=(
            "gson/src/main/java/com/google/gson/internal/reflect/UnsafeReflectionAccessor.java",
            "gson/src/main/java/com/google/gson/internal/reflect/ReflectionAccessor.java",
            "gson/src/main/java/com/google/gson/internal/reflect/ReflectionHelper.java",
        ),
        commits=(
            "8445689e4d1159298179580b4e260ed23bb2b9bc",
            "b0595c595bd2c052cd05e0283bb37b67c02bd06f",
        ),
        held_out=True,
        reason=(
            "The first commit adds UnsafeReflectionAccessor and the second reverts it because "
            "it goes against the module system and fails on newer Java versions."
        ),
    ),
    Question(
        key="gson-12",
        text=(
            "When was the entire source tree reformatted, and what was added to keep it that way?"
        ),
        asked=(Asked.WHEN_CHANGED,),
        targets=(),
        commits=(
            "2c94c757a6a9426cc2fe47bc1c63f69e7c73b7b4",
            "d58e2c93825a3a589d74ead0ce19d976b1065b5e",
        ),
        held_out=False,
        reason=(
            "The first commit reformats 229 files and the second adds the spotless plugin a "
            "week later."
        ),
    ),
    Question(
        key="gson-13",
        text=(
            "How did the core design move from navigating object graphs to type adapters and "
            "factories?"
        ),
        asked=(Asked.EVOLUTION,),
        targets=(),
        commits=(
            "25c6ae177b1ca56db7f3c29eb574bdd032a06165",
            "7e760143fdc8b689daeebdee33ad6ea7d0a62a56",
            "d391584d48ce87a36c88e804711a5f187e0b9086",
            "1794182a560588973c6ec131e9c24bd39508433d",
        ),
        held_out=True,
        reason=(
            "In late 2011 these commits remove the navigator and visitor classes, merge "
            "MiniGson into Gson and settle on factories for adapter lookup."
        ),
    ),
    Question(
        key="gson-14",
        text="How has the way fields and classes get skipped been restructured over the years?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "gson/src/main/java/com/google/gson/internal/Excluder.java",
            "gson/src/main/java/com/google/gson/ExclusionStrategy.java",
            "gson/src/main/java/com/google/gson/GsonBuilder.java",
        ),
        commits=(
            "839b0c2f94746b89c08212b9d199a174ae2c407b",
            "114633fbf933c3085a189d20c62fadae0398fb39",
            "7def596775df746f3440f40ffdb937ad5f535265",
            "fed332906debe74d0879c77a03825b66f7970c41",
            "aa2f61b7d8defddc2a78de43b8042178241daedb",
        ),
        held_out=False,
        reason=(
            "The strategies are first prepared for the public API, then split by direction, and "
            "in 2011 folded into one class that is renamed to Excluder."
        ),
    ),
    Question(
        key="gson-15",
        text="How has date handling changed over time?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "gson/src/main/java/com/google/gson/internal/bind/DefaultDateTypeAdapter.java",
            "gson/src/main/java/com/google/gson/internal/bind/DateTypeAdapter.java",
            "gson/src/main/java/com/google/gson/internal/bind/util/ISO8601Utils.java",
            "gson/src/main/java/com/google/gson/internal/PreJava9DateFormatProvider.java",
        ),
        commits=(
            "bcd52a1fdc4883731ee25b79e2c3f6a7d578bf92",
            "0aaf5ff408a54eb7dc238d3569b5d1cef9273047",
            "541252a9fb9837eb8867c094adcd37af2a655731",
            "ea4ffde76ce780bcfa15f22d9296ee869bdc33bf",
            "13be1d104d5a5d39a93ff8202de4e75adbfc40f6",
        ),
        held_out=False,
        reason=(
            "These commits add ISO 8601 parsing, handle Java 9 formats, make the adapter type "
            "safe, merge the duplicate adapter and fix setDateFormat."
        ),
    ),
    Question(
        key="gson-16",
        text="Walk me through how module-info.java got to where it is today.",
        asked=(Asked.EVOLUTION,),
        targets=("gson/src/main/java/module-info.java",),
        commits=(
            "7ddac52748c59228cb86d08d60b417ce737a0563",
            "5bbc768fa6cd3e8a3a7bebf52b0ac1e4c6e0bd12",
            "380c4ec12c7a8b2b85cc3a8ac78b3f123162c70c",
            "ca1df7f7e09f6b1a763882029dd7057f475b31de",
        ),
        held_out=True,
        reason=(
            "The file starts in a com.google.gson folder, is moved by a rename when the module "
            "setup is fixed, and later has its java.sql and sun.misc requirements relaxed."
        ),
    ),
    Question(
        key="gson-17",
        text="How did the shrinker integration tests develop?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "test-shrinker/",
            "shrinker-test/",
        ),
        commits=(
            "43396e45fd1f03e408e0e83b168a72a0f3e0b84e",
            "ecb9f8c8adab5446225461b7f8aea16c79e2e104",
            "7b5629bcfca156051253db7d6f6510db5862a967",
            "3e599c8fdbbd82472ad6dcedb735ea25237e7f5d",
        ),
        held_out=False,
        reason=(
            "The module starts as shrinker-test, gains cases as the default rules are adjusted "
            "twice, and is then renamed to test-shrinker."
        ),
    ),
    Question(
        key="gson-18",
        text="How has protection against very deeply nested JSON improved?",
        asked=(Asked.EVOLUTION,),
        targets=(
            "gson/src/main/java/com/google/gson/stream/JsonReader.java",
            "gson/src/main/java/com/google/gson/internal/bind/ObjectTypeAdapter.java",
            "gson/src/main/java/com/google/gson/internal/bind/TypeAdapters.java",
            "gson/src/main/java/com/google/gson/internal/bind/JsonElementTypeAdapter.java",
        ),
        commits=(
            "2d01d6a20f39881c692977564c1ea591d9f39027",
            "1039427ff0100293dd3cf967a53a55282c0fef6b",
        ),
        held_out=False,
        reason=(
            "The first commit makes Object and JsonElement deserialization iterative to avoid "
            "stack overflows and the second adds a nesting limit to JsonReader."
        ),
    ),
    Question(
        key="gson-19",
        text="If I touch GsonBuilder.java, what else will I probably need to edit?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("gson/src/main/java/com/google/gson/GsonBuilder.java",),
        commits=(
            "8526dbd2f0a7e61d5fbcc5caa163f2352fb0ddc0",
            "13be1d104d5a5d39a93ff8202de4e75adbfc40f6",
            "481ac9b82cd5713f43018fafc16218d4045dc4c4",
            "e82637c4856b026f1ff2575c5e3d60c516391b79",
            "615c8835d309e1be512dd98809b48332ce70250d",
        ),
        held_out=False,
        reason="Gson.java is by far the top partner, with about 49 shared commits out of 134.",
        leaders=(("gson/src/main/java/com/google/gson/Gson.java",),),
    ),
    Question(
        key="gson-20",
        text="Which files tend to be modified alongside TypeAdapters.java?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("gson/src/main/java/com/google/gson/internal/bind/TypeAdapters.java",),
        commits=(
            "286843d4a90a4690e5e1f438c944569b3fbfb1d2",
            "c47db7bc13875db690bcfb76e02b1e1bbb3a3353",
            "61609323da441e057e711362f93bc748f340f6cc",
            "93596dac5a33d991618aad18ce980788373bfe1d",
            "3e3266cf48f132928225e1561a6ae4cb5503d08f",
        ),
        held_out=True,
        reason=(
            "Gson.java is the top partner with about 41 shared commits, followed far behind by "
            "DefaultTypeAdaptersTest.java and the old DefaultTypeAdapters.java."
        ),
        leaders=(("gson/src/main/java/com/google/gson/Gson.java",),),
    ),
    Question(
        key="gson-21",
        text="What usually goes hand in hand with a change to JsonTreeWriter?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("gson/src/main/java/com/google/gson/internal/bind/JsonTreeWriter.java",),
        commits=(
            "fdb93ae603b2f0fe47a3e510e2e3ede6e159a2ab",
            "70bda4b9c9eb8d0b567f8715a67dbada00b02216",
            "26be9415754dcfe4b37b4a2e9fa74b9e29f562fc",
            "d2aee6502ba1e47faa050397566d6dde3240e194",
        ),
        held_out=False,
        reason=(
            "JsonTreeWriterTest.java is the top partner with 12 of 16 commits, followed by "
            "JsonWriter.java with 6."
        ),
        leaders=(
            (
                "gson/src/test/java/com/google/gson/internal/bind/JsonTreeWriterTest.java",
                "gson/src/test/java/com/google/gson/internal/bind/JsonElementWriterTest.java",
            ),
            ("gson/src/main/java/com/google/gson/stream/JsonWriter.java",),
        ),
    ),
    Question(
        key="gson-22",
        text=(
            "Which parts of the code move together when the @JsonAdapter annotation is worked on?"
        ),
        asked=(Asked.CHANGES_TOGETHER,),
        targets=(
            "gson/src/main/java/com/google/gson/annotations/JsonAdapter.java",
            "gson/src/main/java/com/google/gson/internal/bind/JsonAdapterAnnotationTypeAdapterFactory.java",
        ),
        commits=(
            "67d512ee7db6eca139622591cd7ea5e46fa39c01",
            "bf549f0589105a42f159c78a621fc28087561d16",
            "125e6d9d3d42516de6b6797be8ef0c59e6360512",
            "117d8ea68ff953a271c492736ba3eed3bb209da2",
            "88fd6d13905b520531f79cd3caf9fff30f3617e9",
        ),
        held_out=False,
        reason=(
            "JsonAdapter.java changes most with JsonAdapterAnnotationTypeAdapterFactory.java, "
            "then with JsonAdapterAnnotationOnClassesTest.java, "
            "JsonAdapterAnnotationOnFieldsTest.java and ReflectiveTypeAdapterFactory.java."
        ),
        leaders=(
            ("gson/src/main/java/com/google/gson/internal/bind/ReflectiveTypeAdapterFactory.java",),
        ),
    ),
    Question(
        key="gson-23",
        text="I'm changing TypeToken. Which other files should I check?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("gson/src/main/java/com/google/gson/reflect/TypeToken.java",),
        commits=(
            "6c2e3db7d25ceceabe056aeb8b65477fdd509214",
            "a589ef20087b4b0f1ec3048d3ceaef1eedccd09d",
            "98f2bbf4c12d24421d2b65e4926263afe26f1265",
            "b1c399fd6296f2e61de37109847c957bab42d736",
        ),
        held_out=True,
        reason=(
            "GsonTypes.java, named $Gson$Types.java until 2025, is the top partner with about "
            "12 shared commits, followed by TypeTokenTest.java with 9."
        ),
        leaders=(
            (
                "gson/src/main/java/com/google/gson/internal/GsonTypes.java",
                "gson/src/main/java/com/google/gson/internal/$Gson$Types.java",
                "gson/src/main/java/com/google/gson/internal/$Types.java",
                "gson/src/main/java/com/google/gson/internal/Types.java",
                "gson/src/main/java/com/google/gson/Types.java",
                "gson/src/main/java/com/google/gson/reflect/Types.java",
            ),
        ),
    ),
    Question(
        key="gson-24",
        text="What are the closest companions of JsonArray.java in the history?",
        asked=(Asked.CHANGES_TOGETHER,),
        targets=("gson/src/main/java/com/google/gson/JsonArray.java",),
        commits=(
            "7fc4d18d58f39299bcb52fc98ae51b1b7655b9d4",
            "8bfdbb4e14172b013c3d1f56c3a36812075e2886",
            "954d526af4ad9e58872e7a64f92e749421d1cdf5",
            "0b6a7bf7d9259f62003cbd458931ae0e61e7334c",
            "9c4b23b39ad8bb0e42b0b3324a929bbb8b52158f",
        ),
        held_out=False,
        reason=(
            "JsonObject.java with about 23 and JsonPrimitive.java with about 20 shared commits "
            "lead, followed by JsonElement.java."
        ),
        leaders=(
            ("gson/src/main/java/com/google/gson/JsonObject.java",),
            ("gson/src/main/java/com/google/gson/JsonPrimitive.java",),
            ("gson/src/main/java/com/google/gson/JsonElement.java",),
        ),
    ),
    Question(
        key="gson-25",
        text="Who knows JsonReader.java best, going by past commits?",
        asked=(Asked.OWNERSHIP,),
        targets=("gson/src/main/java/com/google/gson/stream/JsonReader.java",),
        commits=(),
        held_out=False,
        reason=(
            "Jesse Wilson leads the followed log with 41 non-merge commits, ahead of "
            "Marcono1234 with 27."
        ),
        leaders=(
            (
                "Jesse Wilson",
                "jwilson",
            ),
            ("Marcono1234",),
        ),
    ),
    Question(
        key="gson-26",
        text="Who has contributed the most to this project overall?",
        asked=(Asked.OWNERSHIP,),
        targets=(),
        commits=(),
        held_out=True,
        reason=(
            "Inderjeet Singh leads the non-merge shortlog with 609 commits, plus 67 as "
            "inder123, ahead of Jesse Wilson with 278."
        ),
        leaders=(
            (
                "Inderjeet Singh",
                "inder123",
            ),
            (
                "Jesse Wilson",
                "jwilson",
            ),
        ),
    ),
    Question(
        key="gson-27",
        text="Who should I ask about our GitHub Actions workflows?",
        asked=(Asked.OWNERSHIP,),
        targets=(".github/workflows/",),
        commits=(),
        held_out=False,
        reason=(
            "Marcono1234 has 34 non-merge commits here, the most of any person, while "
            "dependabot[bot] has 37 automated ones."
        ),
        leaders=(
            ("Marcono1234",),
            ("Éamonn McManus",),
        ),
    ),
    Question(
        key="gson-28",
        text="Who mostly maintains Troubleshooting.md?",
        asked=(Asked.OWNERSHIP,),
        targets=("Troubleshooting.md",),
        commits=(),
        held_out=False,
        reason=(
            "Marcono1234 has 14 of the non-merge commits to the file and nobody else has more "
            "than 2."
        ),
        leaders=(("Marcono1234",),),
    ),
    Question(
        key="gson-29",
        text="Who has done most of the work on the code that streams JSON out?",
        asked=(Asked.OWNERSHIP,),
        targets=("gson/src/main/java/com/google/gson/stream/JsonWriter.java",),
        commits=(),
        held_out=True,
        reason=(
            "Marcono1234 leads the JsonWriter.java log with 19 non-merge commits, ahead of "
            "Jesse Wilson with 12."
        ),
        leaders=(
            ("Marcono1234",),
            (
                "Jesse Wilson",
                "jwilson",
            ),
        ),
    ),
    Question(
        key="gson-30",
        text="Who was behind the old web service framework that once lived in this repository?",
        asked=(Asked.OWNERSHIP,),
        targets=(
            "wsf/",
            "wsclient/",
            "wsdef/",
        ),
        commits=(),
        held_out=False,
        reason=(
            "Inderjeet Singh wrote all 72 non-merge commits under these folders, which were "
            "deleted in November 2010."
        ),
        leaders=(
            (
                "Inderjeet Singh",
                "inder123",
            ),
        ),
    ),
)
