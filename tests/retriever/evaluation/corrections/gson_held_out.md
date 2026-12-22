# Gson label corrections, held-out questions

Checked against the pinned commit e44a74aa3 with Git only. Paths in commands are shortened to the file name where that is unambiguous.

`basis` is now set on every ownership question and `facts` on every why, when and evolution question. These new values are not listed one by one.

| Key | Field | Before | After | Git evidence | Kind |
|---|---|---|---|---|---|
| gson-04 | targets | 3 entries | added `gson/src/main/java/com/google/gson/UnsafeAllocator.java`, `gson/src/main/java/com/google/gson/internal/$UnsafeAllocator.java` | `git log --follow --name-status -- internal/UnsafeAllocator.java` shows both former names | rule applied |
| gson-08 | targets | 1 entries | added `extras/src/main/java/com/google/gson/graph/GraphTypeAdapterFactory.java` | `git show --name-status 6ec6caa49` adds GraphTypeAdapterFactory.java, not GraphAdapterBuilder.java; 6cca23c17 deletes it and adds GraphAdapterBuilder.java | factual correction |
| gson-08 | commits | 2 entries | added `6cca23c17` | `git log --diff-filter=A -- GraphAdapterBuilder.java` gives 6cca23c17 | factual correction |
| gson-08 | reason | The first commit adds circular reference support as an extension and the second deletes it because nothing uses it and it blocked a change to reflective construction. | The first commit adds circular reference support as GraphTypeAdapterFactory, the second replaces that file with GraphAdapterBuilder, and the last deletes it because nothing uses it and it blocked a change to reflective construction. | Same commands as the two rows above | factual correction |
| gson-11 | asked | when_changed, why_exists | when_changed | The wording asks what happened to the hack and contains no why; RULES.md allows no other intents. This is a judgement on wording, not on Git | rule applied |
| gson-13 | commits | 4 entries | added `c5f1df101` | `git show --name-status c5f1df101` adds MiniGson.java and TypeAdapter.java with its Factory interface, which 7e760143f later merges into Gson | rule applied |
| gson-13 | reason | In late 2011 these commits remove the navigator and visitor classes, merge MiniGson into Gson and settle on factories for adapter lookup. | The MiniGson prototype of July 2011 introduces type adapters and factories. Later that year the other commits remove the navigator and visitor classes, merge MiniGson into Gson and settle on factories for adapter lookup. | `git log -1 --format=%as c5f1df101` gives 2011-07-11 | rule applied |
| gson-16 | targets | 1 entries | added `gson/src/main/java/com.google.gson/module-info.java` | `git show -M --name-status 5bbc768fa` gives R100 from this path | rule applied |
| gson-16 | commits | 4 entries | added `fc63a6af4`, `dc20b7561` | `git log -p -- module-info.java`: fc63a6af makes java.sql transitive, dc20b756 adds the Error Prone requirement that HEAD still has | rule applied |
| gson-16 | reason | The file starts in a com.google.gson folder, is moved by a rename when the module setup is fixed, and later has its java.sql and sun.misc requirements relaxed. | The file starts in a com.google.gson folder and is moved by a rename when the module setup is fixed. Its java.sql requirement becomes transitive and then optional, and optional requirements on jdk.unsupported and the Error Prone annotations are added. | `git show ca1df7f7e -- module-info.java` adds `requires static jdk.unsupported`; no earlier sun.misc requirement existed to relax | factual correction |
| gson-20 | targets | 1 entries | added `extras/src/main/java/com/google/gson/mini/TypeAdapters.java` | `git log --follow --name-status -- TypeAdapters.java` shows the rename from the mini package in extras | rule applied |
| gson-20 | reason | Gson.java is the top partner with about 41 shared commits, followed far behind by DefaultTypeAdaptersTest.java and the old DefaultTypeAdapters.java. | Gson.java is the top partner with 43 shared commits out of 96, followed far behind by DefaultTypeAdaptersTest.java with 16, then ArrayTypeAdapter.java and DefaultTypeAdapters.java with 14 each. Counting every commit gives 50 of 104 for Gson.java, but puts ReflectiveTypeAdapterFactory.java second with 20. | `git log --no-merges --use-mailmap -M --name-status HEAD`, target followed over renames, commits over 30 files left out: 43 of 96, then 16, 14, 14; all commits: 50 of 104, then 20 | factual correction |
| gson-23 | reason | GsonTypes.java, named $Gson$Types.java until 2025, is the top partner with about 12 shared commits, followed by TypeTokenTest.java with 9. | GsonTypes.java, named $Gson$Types.java until 2025, is the top partner with 13 shared commits out of 24, followed by TypeTokenTest.java with 10. Counting every commit gives 17 of 32 for GsonTypes.java, but puts GsonBuilder.java second with 15, ahead of TypeTokenTest.java with 13. | `git log --no-merges --use-mailmap -M --name-status HEAD`, target followed over renames, commits over 30 files left out: 13 and 10 of 24; all commits: 17, 15, 13 of 32 | factual correction |
| gson-26 | reason | Inderjeet Singh leads the non-merge shortlog with 609 commits, plus 67 as inder123, ahead of Jesse Wilson with 278. | Inderjeet Singh leads with 676 non-merge commits, 67 of them as inder123, ahead of Jesse Wilson with 295, 17 of them as jwilson, and Marcono1234 with 245. | `git log --no-merges --use-mailmap --format=%aN HEAD`: 609 + 67 and 278 + 17; the old text left out the jwilson commits | factual correction |

## Checked and found correct

gson-02, gson-29.

In the questions listed in the table, every field without a row was checked and found correct.

## Counting notes

- jwilson and Jesse Wilson use different email addresses, so email alone does not join them. The jwilson commits come from branches named `jwilson_...` that Jesse Wilson merged himself, for example 2016e955 merged by 09c3a95b. They are treated as one person.
