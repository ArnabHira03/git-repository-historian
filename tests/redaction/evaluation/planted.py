from __future__ import annotations

import base64
import random
import string
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum

from tests.redaction.keys import LABELS, body, pem, putty
from tests.redaction.secrets import ALNUM, HEX, Planted, planted_secrets


class Part(StrEnum):
    DEVELOPMENT = "development"
    FINAL = "final"


SEEDS = {Part.DEVELOPMENT: 101, Part.FINAL: 90_001}
FRAGMENT = 6
SYMBOLS = "!#$%&*+-.:;=?@^_~|<>()[]{}/,"
URL_SYMBOLS = "!$*-_.~"
WORDS = (
    "correct",
    "horse",
    "battery",
    "staple",
    "summer",
    "winter",
    "dragon",
    "monkey",
    "orange",
    "purple",
    "silver",
    "falcon",
    "tiger",
    "marble",
    "copper",
    "window",
    "garden",
    "rocket",
    "planet",
    "coffee",
)


@dataclass(frozen=True, slots=True)
class Form:
    group: str
    label: str
    template: str


@dataclass(frozen=True, slots=True)
class Case:
    group: str
    form: str
    value_kind: str
    text: str
    secret: str
    surroundings: str


FORMS = {
    Part.DEVELOPMENT: (
        Form("quoted", "python", '{n} = "{v}"'),
        Form("quoted", "tight single quotes", "{n}='{v}'"),
        Form("quoted", "json", '  "{n}": "{v}",'),
        Form("quoted", "yaml", '  {n}: "{v}"'),
        Form("quoted", "php array", "'{n}' => '{v}',"),
        Form("quoted", "javascript", 'const {n} = "{v}";'),
        Form("quoted", "go", '{n} := "{v}"'),
        Form("quoted", "environment lookup", 'os.environ["{N}"] = "{v}"'),
        Form("quoted", "typed python", '{n}: str = "{v}"'),
        Form("unquoted", "environment", "{N}={v}"),
        Form("unquoted", "export", "export {N}={v}"),
        Form("unquoted", "yaml", "  {n}: {v}"),
        Form("unquoted", "ini", "{n} = {v}"),
        Form("unquoted", "compose list", "      - {N}={v}"),
        Form("unquoted", "option", "tool --{n}={v} --verbose"),
        Form("unquoted", "dockerfile", "ENV {N}={v}"),
        Form("url", "postgres", "postgres://admin:{u}@db.internal:5432/app"),
        Form("url", "without user", "redis://:{u}@cache:6379/0"),
        Form("url", "https", "git clone https://deploy:{u}@git.example.com/app.git"),
        Form("url", "in variable", "DATABASE_URL=mysql://root:{u}@db:3306/app"),
        Form("other", "prose", "The {n} for staging is {v} until Friday"),
        Form("other", "xml", "<{n}>{v}</{n}>"),
        Form("other", "escaped json", '"{\\"{n}\\": \\"{v}\\"}"'),
        Form("other", "option with space", "mysql -u root --{n} {v}"),
        Form("other", "curl user", "curl -u admin:{v} https://example.com/api"),
        Form("other", "bearer header", "Authorization: Bearer {v}"),
        Form("other", "call argument", 'client.login("admin", "{v}")'),
        Form("other", "old dockerfile", "ENV {N} {v}"),
    ),
    Part.FINAL: (
        Form("quoted", "java", 'private static final String {N} = "{v}";'),
        Form("quoted", "ruby hash", '{n}: "{v}", host: "db"'),
        Form("quoted", "toml", "{n} = '{v}'"),
        Form("quoted", "attribute", 'self.{n} = "{v}"'),
        Form("quoted", "keyword argument", 'connect(user="app", {n}="{v}")'),
        Form("quoted", "terraform", '  {n}   = "{v}"'),
        Form("unquoted", "properties", "spring.datasource.{n}={v}"),
        Form("unquoted", "yaml list", "  - {n}: {v}"),
        Form("unquoted", "docker option", "docker run -e {N}={v} app"),
        Form("unquoted", "powershell", "$env:{N}={v}"),
        Form("url", "mongodb", "mongodb+srv://app:{u}@cluster0.example.net/main"),
        Form("url", "amqp", 'broker = "amqp://guest:{u}@queue:5672/"'),
        Form("other", "chat", "use {v} as the {n}"),
        Form("other", "basic option", "wget --user=app --http-{n} {v} https://example.com"),
        Form("other", "sql", "CREATE USER app IDENTIFIED BY '{v}'"),
    ),
}
NAMES = {
    Part.DEVELOPMENT: (
        "password",
        "db_password",
        "passwd",
        "pwd",
        "secret",
        "client_secret",
        "api_key",
        "auth_token",
        "access_token",
        "secret_key",
    ),
    Part.FINAL: (
        "password",
        "admin_password",
        "passphrase",
        "jwt_secret",
        "apikey",
        "token",
        "encryption_key",
        "service_password",
    ),
}


def _pick(source: random.Random, alphabet: str, length: int) -> str:
    return "".join(source.choice(alphabet) for _ in range(length))


def _symbols(source: random.Random, symbols: str) -> str:
    inner = _pick(source, ALNUM, 9) + _pick(source, symbols, 4)
    return source.choice(ALNUM) + "".join(source.sample(inner, 13)) + source.choice(ALNUM)


def _human(source: random.Random) -> str:
    word = source.choice(WORDS).capitalize()
    return f"{word}{source.randint(1990, 2026)}{source.choice('!#$?')}"


def _phrase(source: random.Random) -> str:
    return "-".join(source.sample(WORDS, 3)) + f"-{source.randint(1, 99)}"


def _letters(source: random.Random) -> str:
    return "".join(source.sample(WORDS, 2))


VALUES: dict[str, Callable[[random.Random, str], str]] = {
    "letters and digits": lambda source, symbols: "a1" + _pick(source, ALNUM, 14),
    "with symbols": _symbols,
    "symbol first": lambda source, symbols: source.choice(symbols) + _pick(source, ALNUM, 13),
    "word and year": lambda source, symbols: _human(source),
    "words and number": lambda source, symbols: _phrase(source),
    "letters only": lambda source, symbols: _letters(source),
    "hex": lambda source, symbols: _pick(source, HEX, 32),
    "base64": lambda source, symbols: base64.b64encode(source.randbytes(32)).decode(),
    "digits": lambda source, symbols: _pick(source, string.digits, 8),
}


def generic_cases(part: Part, per_form: int = 40) -> Iterator[Case]:
    source = random.Random(SEEDS[part])
    for form in FORMS[part]:
        for kind, make in VALUES.items():
            for _ in range(per_form):
                symbols = URL_SYMBOLS if "{u}" in form.template else SYMBOLS
                value = make(source, symbols)
                if "{u}" in form.template:
                    value = value.replace("/", "%2F").replace("#", "%23").replace("?", "%3F")
                name = source.choice(NAMES[part])
                frame = form.template.replace("{n}", name).replace("{N}", name.upper())
                slot = "{u}" if "{u}" in frame else "{v}"
                yield Case(
                    form.group,
                    form.label,
                    kind,
                    frame.replace(slot, value),
                    value,
                    frame.replace(slot, "\n"),
                )


def supported_tokens(part: Part, rounds: int = 5) -> Iterator[Planted]:
    for offset in range(rounds):
        yield from planted_secrets(SEEDS[part] + offset)


def key_cases(part: Part) -> Iterator[Case]:
    seed = SEEDS[part]
    for number, label in enumerate(LABELS):
        key = pem(label, seed + number)
        lines = key.split("\n")
        secret = body(seed + number)
        for form, text in (
            ("whole", key),
            ("windows lines", key.replace("\n", "\r\n")),
            ("escaped lines", 'key = "' + key.replace("\n", "\\n") + '"'),
            ("indented", key.replace("\n", "\n        ")),
            ("without end", "\n".join(lines[:-1])),
            ("without begin", "\n".join(lines[1:])),
            ("quoted lines", "\n".join(f'    "{line}\\n"' for line in lines)),
        ):
            yield Case("private key", form, label, f"before\n{text}\n", secret, "")
    secret = body(2)
    yield Case("private key", "whole", "PuTTY", f"before\n{putty()}\nafter", secret, "")


def fragments(secret: str) -> set[str]:
    if len(secret) <= FRAGMENT:
        return {secret}
    return {secret[i : i + FRAGMENT] for i in range(len(secret) - FRAGMENT + 1)}


def key_fragments(secret: str) -> set[str]:
    return {line[i : i + 12] for line in secret.split("\n") for i in range(max(1, len(line) - 11))}


def leftovers(secret: str, surroundings: str, cleaned: str) -> set[str]:
    return {part for part in fragments(secret) if part in cleaned and part not in surroundings}
