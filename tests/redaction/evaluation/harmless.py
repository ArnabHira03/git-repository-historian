from __future__ import annotations

import base64
import random
import string
import uuid
from collections.abc import Iterator

from tests.redaction.evaluation.planted import SEEDS, Part
from tests.redaction.keys import pem
from tests.redaction.secrets import ALNUM, HEX

CODE = {
    Part.DEVELOPMENT: (
        "password = get_password()",
        'password = os.environ["DB_PASSWORD"]',
        "password = settings.DATABASE_PASSWORD",
        "def login(username: str, password: str) -> Token:",
        "if not password:",
        'password = input("Password: ")',
        "self.assertEqual(token.kind, TokenKind.STRING)",
        "const token = await getToken(user);",
        "let password = form.password.value;",
        "api_key = config.get('api_key')",
        "password: {{ .Values.db.password }}",
        "PASSWORD=${DB_PASSWORD:-}",
        'raise ValueError("password must not be empty")',
        "secret_key = secrets.token_hex(32)",
        'label = "Forgot your password?"',
        "token = tokens[position + 1]",
        "type Password = string;",
        'parser.add_argument("--password", help="the password to use")',
        "password: <your-password>",
        "API_KEY=your_api_key_here",
        "max_tokens = 4096",
        "tokens: 128000",
        "secretName: database-credentials",
        "passwordSecretRef: {name: db, key: password}",
        '<input type="password" name="password" id="password">',
        '"password": {"type": "string", "minLength": 8},',
        "private_key_path = /etc/ssl/private/server.key",
        'password_field = "user[password]"',
        "token: ${{ secrets.GITHUB_TOKEN }}",
        "passwordHash := bcrypt.GenerateFromPassword(raw, cost)",
        "Fix the password reset flow: tokens now expire after one hour",
        "Rotate the API key: see the runbook for details",
        'errors.password = "Password is too short"',
        'const PASSWORD_LABEL = "Enter password";',
        'key: "content-type"',
        'cache_key = "users:list"',
    ),
    Part.FINAL: (
        'password := os.Getenv("DB_PASSWORD")',
        'String password = request.getParameter("password");',
        'let secret = std::env::var("APP_SECRET")?;',
        "user.password = hash_password(form.password.data)",
        "token = next(self.tokens)",
        "password: changeme",
        "secret: $(SECRET_VALUE)",
        'showError("Wrong password, try again");',
        "passwd: files systemd",
        "Improve error when the token is missing: show the header name",
        "access_key = credentials.access_key",
        'PASSWORD_REGEX = r"^[a-z]+$"',
        "passphrase = getpass.getpass()",
        '@RequestParam(name = "password") String password,',
    ),
}


def _hex(source: random.Random, length: int) -> str:
    return "".join(source.choice(HEX) for _ in range(length))


def _letters(source: random.Random, length: int) -> str:
    return "".join(source.choice(ALNUM) for _ in range(length))


def _hash(source: random.Random, size: int) -> str:
    return base64.b64encode(source.randbytes(size)).decode()


def _generated(source: random.Random) -> Iterator[tuple[str, str]]:
    name = "".join(source.choice(string.ascii_lowercase) for _ in range(8))
    version = f"{source.randint(0, 9)}.{source.randint(0, 30)}.{source.randint(0, 9)}"
    yield "commit id", f"Revert {_hex(source, 40)} because it broke the build"
    yield "commit id", f"This reverts commit {_hex(source, 40)}."
    yield "commit id", f"See {_hex(source, 8)} and {_hex(source, 12)}"
    yield "commit id", f'rev = "{_hex(source, 40)}"'
    yield "lock file", f'      "integrity": "sha512-{_hash(source, 64)}",'
    yield "lock file", f'    {{ file = "{name}.whl", hash = "sha256:{_hex(source, 64)}" }},'
    yield "lock file", f'checksum = "{_hex(source, 64)}"'
    yield "lock file", f"github.com/{name}/{name} v{version} h1:{_hash(source, 32)}"
    yield "lock file", f"    --hash=sha256:{_hex(source, 64)} \\"
    yield (
        "lock file",
        f'  resolved "https://registry.npmjs.org/{name}/-/{name}.tgz#{_hex(source, 40)}"',
    )
    identifier = uuid.UUID(int=source.getrandbits(128), version=4)
    yield "uuid", f'id: "{identifier}"'
    yield "uuid", f"request {identifier} finished"
    yield "public key", f"ssh-rsa AAAAB3NzaC1yc2E{_letters(source, 200)} user@host"
    yield "public key", f"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA{_letters(source, 43)} user@host"
    yield "image", f"background: url(data:image/png;base64,{_hash(source, 120)});"
    yield "image", f"FROM python:3.12@sha256:{_hex(source, 64)}"
    yield "other", f'ETag: "{_hex(source, 32)}"'
    yield "other", f"https://example.com/{name}/{_letters(source, 24)}?page={source.randint(1, 99)}"
    yield "other", f"token_type: {name}, expires_in: {source.randint(100, 9999)}"


def harmless_texts(part: Part, rounds: int = 500) -> Iterator[tuple[str, str]]:
    source = random.Random(SEEDS[part] + 1)
    for line in CODE[part]:
        yield "code and prose", line
    for _ in range(rounds):
        yield from _generated(source)
    for number in range(20):
        yield "certificate", pem("CERTIFICATE", SEEDS[part] + number)
        yield "certificate", pem("PUBLIC KEY", SEEDS[part] + number)
