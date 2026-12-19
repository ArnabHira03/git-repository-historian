from __future__ import annotations

import random
import time

import pytest

from git_repository_historian.redaction.engine import CleanText, Redactor
from git_repository_historian.redaction.models import MARKER
from git_repository_historian.redaction.passwords import UnquotedPasswordRule
from git_repository_historian.redaction.rules import (
    PrivateKeyRule,
    find_key_lines,
    find_unfinished,
    looks_like_key_material,
)
from git_repository_historian.redaction.sensitive_files import (
    FileClass,
    classify_path,
    classify_paths,
    find_environment_values,
)
from tests.redaction.keys import LABELS, body, pem, putty

PIECE = 16 * 1024


def clean(text: str) -> CleanText:
    return Redactor().redact_text(text, "message")


@pytest.mark.parametrize("label", LABELS)
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\\n", "\n    "])
def test_whole_key_is_removed(label: str, newline: str) -> None:
    key = pem(label).replace("\n", newline)
    assert clean(f"before\n{key}\nafter").text == f"before\n{MARKER}\nafter"


def test_putty_key_is_removed() -> None:
    cleaned = clean(f"before\n{putty()}\nafter")
    assert cleaned.text == f"before\n{MARKER}\nafter"


def test_ssh2_key_is_removed() -> None:
    label = "SSH2 ENCRYPTED PRIVATE KEY"
    key = f"---- BEGIN {label} ----\nComment: key\n{body()}\n---- END {label} ----"
    assert clean(f"before\n{key}\nafter").text == f"before\n{MARKER}\nafter"


def test_key_without_end_removes_the_rest() -> None:
    key = pem("RSA PRIVATE KEY").rsplit("\n", 1)[0]
    assert clean(f"before\n{key}\nrest").text == f"before\n{MARKER}"


def test_key_without_begin_is_removed_up_to_the_end_line() -> None:
    key = pem("RSA PRIVATE KEY").split("\n", 1)[1]
    assert clean(f"before\n{key}\nafter").text == f"before\n{MARKER}\nafter"


def test_two_keys_keep_the_text_between_them() -> None:
    text = f"{pem('RSA PRIVATE KEY')}\nbetween\n{pem('EC PRIVATE KEY')}"
    assert clean(text).text == f"{MARKER}\nbetween\n{MARKER}"


@pytest.mark.parametrize(
    "text",
    [
        pem("CERTIFICATE"),
        pem("PUBLIC KEY"),
        'if line.startswith("-----BEGIN PRIVATE KEY-----"):\n    return True\nmore = 1',
        "explain the BEGIN RSA PRIVATE KEY header",
        body(),
    ],
)
def test_public_material_and_mentions_are_kept(text: str) -> None:
    assert list(PrivateKeyRule().find(text)) == []


@pytest.mark.parametrize(
    "line",
    [
        "password = {}",
        "password={}",
        "DB_PASSWORD={}",
        "password: {}",
        "  db_passwd: {}",
        "api_key={}",
        "api-key: {}",
        "client_secret: {}",
        "secret := {}",
        "export AUTH_TOKEN={}",
        "aws_secret_access_key = {}",
        "mysql --password={} -u root",
        "connect(password={})",
        "PASSWORD_PROD={}",
        "password2: {}",
    ],
)
@pytest.mark.parametrize("value", ["hunter22x", "Ab3$dEf6!h", "9f8e7d6c5b4a", "s3cr3t-value.1"])
def test_unquoted_password_is_removed(line: str, value: str) -> None:
    assert clean(line.replace("{}", value)).text == line.replace("{}", MARKER)


def test_word_password_is_removed_only_in_environment_form() -> None:
    assert clean("PASSWORD=correcthorse").text == f"PASSWORD={MARKER}"
    assert clean("password = correcthorse").text == "password = correcthorse"


@pytest.mark.parametrize(
    "text",
    [
        "password = get_password()",
        "password = os.environ['DB_PASSWORD']",
        "password = settings.password",
        "password = self.config.token2",
        "password: str",
        "password: str | None = None",
        "password: Optional[str] = None",
        "token: int32",
        "password =",
        "password:",
        "PASSWORD=",
        "PASSWORD=changeme",
        "PASSWORD=your_password_here",
        "PASSWORD=$DB_PASSWORD",
        "PASSWORD=${DB_PASSWORD}",
        "password: <your-password>",
        "password: {{ vault_password }}",
        "password = %s",
        "password = ********",
        "password = xxxxxxxx",
        "token: https://example.com/token1",
        "secret: /run/secrets/db_password1",
        "token: v1.22.333",
        "password == other1value",
        "token::Type1Name",
        "connect(password=password)",
        "def read(self, name, pwd=None):",
        "token_count = 500000",
        "tokenizer = model9000x",
        "Fix token: handle empty values",
        f"password={MARKER}",
        f"password = {MARKER}",
    ],
)
def test_harmless_assignment_is_kept(text: str) -> None:
    assert list(UnquotedPasswordRule().find(text)) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("fix ghp_abc", f"fix {MARKER}"),
        ("ends with a space ", "ends with a space "),
        ("first\nsecond", "first\nsecond"),
        ("first\nsecond2", f"first\n{MARKER}"),
        ("password: secon", f"password: {MARKER}"),
        ("see Abcd.", "see Abcd."),
        ("see ABCDEF", f"see {MARKER}"),
        ('password = "two words', f'password = "{MARKER}'),
        ('password = "done" ', 'password = "done" '),
        ("", ""),
    ],
)
def test_unfinished_text_is_removed(text: str, expected: str) -> None:
    spans = list(find_unfinished(text))
    start = min((span.start for span in spans), default=len(text))
    assert (text[:start] + MARKER if spans else text) == expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("home/.ssh/id_rsa", FileClass.KEY),
        ("id_rsa.pub", FileClass.ORDINARY),
        ("keys/Server.PPK", FileClass.KEY),
        ("config/master.key", FileClass.KEY),
        ("store.p12", FileClass.CREDENTIAL_CONTAINER),
        ("home/.aws/credentials", FileClass.CREDENTIAL_CONTAINER),
        ("docs/credentials", FileClass.ORDINARY),
        (".netrc", FileClass.CREDENTIAL_CONTAINER),
        (".env", FileClass.ENVIRONMENT),
        ("app/.env.example", FileClass.ENVIRONMENT),
        ("deploy/prod.env", FileClass.ENVIRONMENT),
        ("environment.py", FileClass.ORDINARY),
        ("slides.key", FileClass.POSSIBLE_KEY),
        ("cert.pem", FileClass.POSSIBLE_KEY),
        ("src/monkey.py", FileClass.ORDINARY),
    ],
)
def test_classify_path(path: str, expected: FileClass) -> None:
    assert classify_path(path) is expected


def test_either_path_makes_a_file_sensitive() -> None:
    assert classify_paths([".env", "settings.txt"]) is FileClass.ENVIRONMENT
    assert classify_paths(["settings.txt", "id_rsa"]) is FileClass.KEY
    assert classify_paths([]) is FileClass.ORDINARY


def environment(text: str) -> str | None:
    spans = find_environment_values(text)
    if spans is None:
        return None
    for span in reversed(spans):
        text = text[: span.start] + MARKER + text[span.end :]
    return text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("A=1\nB=two words\n", f"A={MARKER}\nB={MARKER}\n"),
        ("A=1\r\nB=2\r\n", f"A={MARKER}\r\nB={MARKER}\r\n"),
        ("export A = 'x y' # note", f"export A = '{MARKER}' # note"),
        ('A="one\ntwo\\" three"\nB=2', f'A="{MARKER}"\nB={MARKER}'),
        ("# a comment\n\n# OLD=value\n", f"# a comment\n\n# OLD={MARKER}\n"),
        ("A=\nB=2", f"A=\nB={MARKER}"),
        ('A=""', 'A=""'),
        ("export A\nB: 2", f"export A\nB: {MARKER}"),
        ("", ""),
        ('A="never closed\nB=2', None),
        ('tail of a value"\nB=2', None),
        ('A="x" trailing', None),
        ("just text", None),
        ("if true; then", None),
    ],
)
def test_environment_values(text: str, expected: str | None) -> None:
    assert environment(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (pem("PRIVATE KEY"), True),
        (body(), True),
        ("0123456789abcdef" * 2, True),
        (pem("CERTIFICATE"), False),
        (f"{pem('CERTIFICATE')}\n{pem('PUBLIC KEY')}\n", False),
        (f"{pem('CERTIFICATE')}\n{body()}", True),
        ("title=Welcome\nbutton=Save", False),
        (f"Heading\n{'=' * 60}\n{pem('CERTIFICATE')}", False),
        (pem("CERTIFICATE").split("\n", 1)[1], False),
        (pem("CERTIFICATE").split("\n", 2)[2] + f"\nnext\n{pem('CERTIFICATE')}", False),
        (f"{body()}\nnext\n" + pem("CERTIFICATE").split("\n", 1)[1], True),
        (pem("CERTIFICATE").rsplit("\n", 1)[0], False),
    ],
)
def test_looks_like_key_material(text: str, expected: bool) -> None:
    assert looks_like_key_material(text) is expected


HOSTILE = [
    "-----BEGIN PRIVATE KEY-----",
    "-----BEGIN PRIVATE KEY-----\n",
    "-----END PRIVATE KEY-----",
    "-----END PRIVATE KEY-----\n",
    "-----BEGIN ",
    "-----BEGIN A ",
    "-----BEGIN CERTIFICATE-----",
    "-----BEGIN A",
    "PuTTY-User-Key-File-2:",
    "Private-MAC:",
    "a" * 40 + "\n",
    "a" * 39 + " ",
    "a",
    "A B ",
    "+",
    '"',
    "\\n",
    "password",
    "password=",
    "password=a1b2c3 ",
    'password="',
    "token:",
    "token : ",
    "secret_",
    "a.",
    "a_",
    "/a",
    "x=",
    "X=1\n",
    "#",
    "# A=",
    "'\n",
    'A="\\',
    "export ",
    "\n",
    "\r",
    " ",
]


@pytest.mark.parametrize("seed", HOSTILE)
def test_hostile_text_cannot_hang_a_rule(seed: str) -> None:
    text = (seed * (PIECE // len(seed) + 1))[:PIECE]
    started = time.perf_counter()
    list(PrivateKeyRule().find(text))
    list(UnquotedPasswordRule().find(text))
    list(find_key_lines(text))
    list(find_unfinished(text))
    find_environment_values(text)
    looks_like_key_material(text)
    assert time.perf_counter() - started < 5.0


@pytest.mark.parametrize("seed", HOSTILE)
def test_whole_text_rules_finish_at_the_field_limit(seed: str) -> None:
    size = 1024 * 1024
    text = (seed * (size // len(seed) + 1))[:size]
    started = time.perf_counter()
    list(PrivateKeyRule().find(text))
    list(find_key_lines(text))
    find_environment_values(text)
    looks_like_key_material(text)
    assert time.perf_counter() - started < 5.0


def test_generated_generic_passwords_meet_the_target() -> None:
    source = random.Random(11)
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789!@#%^&*-_+"
    templates = ["password = {}", "DB_PASSWORD={}", "secret: {}", 'password = "{}"', "token={}"]
    missed = []
    for number in range(1000):
        value = "".join(source.choice(alphabet) for _ in range(source.randint(8, 24)))
        text = templates[number % len(templates)].replace("{}", value)
        if value in clean(text).text:
            missed.append(text)
    assert len(missed) <= 100, missed[:10]
