from __future__ import annotations

import json
import re
import signal
import sys
import warnings
from collections.abc import Iterator
from typing import Final

_FILLERS: Final = (
    *"aA0 -_./=:@\"'\\\t\n",
    *("aA0", "ab1_", "a ", "a.", "a-", "a_", "a=", "a\n", "0 ", ". "),
)
_ENDINGS: Final = ("!", " \x00")
_WORD: Final = re.compile(r"[A-Za-z0-9_\-]{2,40}")


def samples(pattern: str, size: int) -> Iterator[str]:
    words = list(dict.fromkeys(_WORD.findall(pattern)))[:6]
    own = [character for character in dict.fromkeys(pattern) if character not in _FILLERS][:30]
    for prefix in ("", *words):
        for filler in (*_FILLERS, *own, *words):
            for ending in _ENDINGS:
                room = size - len(prefix) - len(ending)
                yield prefix + (filler * (room // len(filler) + 1))[:room] + ending


def main() -> None:
    request = json.load(sys.stdin)
    warnings.simplefilter("ignore")
    for number, source in enumerate(request["patterns"]):
        print(number, flush=True)
        signal.setitimer(signal.ITIMER_PROF, request["seconds"])
        pattern = re.compile(source)
        for sample in samples(source, request["size"]):
            for _ in pattern.finditer(sample):
                pass
        signal.setitimer(signal.ITIMER_PROF, 0)


if __name__ == "__main__":
    main()
