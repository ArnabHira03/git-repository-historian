from __future__ import annotations

import base64
import json
import random
import string
from dataclasses import dataclass

LOWER = string.ascii_lowercase
DIGITS = string.digits
ALNUM = string.ascii_letters + DIGITS
HEX = "0123456789abcdef"


@dataclass(frozen=True, slots=True)
class Planted:
    detector: str
    label: str
    text: str
    secret: str


def _encoded(value: object) -> str:
    raw = json.dumps(value).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def planted_secrets(seed: int = 7) -> list[Planted]:
    source = random.Random(seed)

    def pick(alphabet: str, length: int) -> str:
        return "".join(source.choice(alphabet) for _ in range(length))

    found: list[Planted] = []

    def add(detector: str, label: str, secret: str, template: str = "{}") -> None:
        found.append(Planted(detector, label, template.replace("{}", secret), secret))

    add("artifactory", "token", "AKC" + pick(ALNUM, 40))
    add("artifactory", "password", "AP5" + pick(ALNUM, 40), '"{}"')
    for prefix in ("AKIA", "ASIA", "ABIA", "ACCA", "A3TX"):
        add("aws", prefix, prefix + pick(string.ascii_uppercase + DIGITS, 16))
    add("aws", "secret", pick(ALNUM + "/+", 40), "aws_secret_access_key = '{}'")
    add("azure_storage_key", "key", pick(ALNUM + "+/", 86) + "==", "AccountKey={};Suffix=x")
    add("basic_auth", "plain", pick(ALNUM, 20), "postgres://admin:{}@db.example.com/app")
    add("basic_auth", "at sign", "aaBB11@" + pick(ALNUM, 12), "amqp://admin:{}@queue/app")
    add("cloudant", "password", pick(HEX, 64), 'cloudant_password = "{}"')
    add("cloudant", "api key", pick(LOWER, 24), "cloudant_apikey: {}")
    add("cloudant", "password url", pick(HEX, 64), "https://acct:{}@acct.cloudant.com")
    add("cloudant", "api key url", pick(LOWER, 24), "https://acct:{}@acct.cloudant.com")
    add("discord", "bot", f"M{pick(ALNUM, 23)}.{pick(ALNUM, 6)}.{pick(ALNUM, 27)}")
    for prefix in ("ghp", "gho", "ghu", "ghs", "ghr"):
        add("github", prefix, f"{prefix}_{pick(ALNUM, 36)}")
    add("github", "longer", f"ghs_{pick(ALNUM, 80)}")
    for prefix in ("glpat", "gldt", "glft", "glsoat", "glrt"):
        add("gitlab", prefix, f"{prefix}-{pick(ALNUM, 20)}")
    add("gitlab", "dotted", f"glpat-{pick(ALNUM, 27)}.{pick(HEX, 2)}.{pick(HEX, 9)}")
    add("gitlab", "registration", "GR1348941" + pick(ALNUM, 20))
    add("gitlab", "job", "glcbt-" + pick(ALNUM, 20))
    add("gitlab", "job partition", f"glcbt-{pick(HEX, 2)}_{pick(ALNUM, 20)}")
    add("gitlab", "mail", "glimt-" + pick(ALNUM, 25))
    add("gitlab", "trigger", "glptt-" + pick(HEX, 40))
    add("gitlab", "agent", "glagent-" + pick(ALNUM, 50))
    add("gitlab", "application", "gloas-" + pick(HEX, 64))
    add("ibm_cloud_iam", "key", pick(ALNUM, 44), 'ibm_cloud_iam_api_key: "{}"')
    add("ibm_cos_hmac", "key", pick(HEX, 48), "cos_hmac_secret_access_key = {}")
    head, body = _encoded({"alg": "HS256"}), _encoded({"sub": pick(ALNUM, 12)})
    add("jwt", "signed", f"{head}.{body}.{pick(ALNUM + '-_', 43)}")
    add("jwt", "unsigned", f"{head}.{body}.")
    add("mailchimp", "key", f"{pick(HEX, 32)}-us12")
    add("npm", "token", "npm_" + pick(ALNUM, 36), "//registry.npmjs.org/:_authToken={}")
    uuid = "-".join(pick(HEX, size) for size in (8, 4, 4, 4, 12))
    add("npm", "uuid", uuid, "//registry.npmjs.org/:_authToken={}")
    add("openai", "legacy", f"sk-{pick(ALNUM, 20)}T3BlbkFJ{pick(ALNUM, 20)}")
    add("openai", "project", f"sk-proj-{pick(ALNUM, 40)}T3BlbkFJ{pick(ALNUM, 40)}")
    add("pypi", "live", "pypi-AgEIcHlwaS5vcmc" + pick(ALNUM, 90))
    add("pypi", "test", "pypi-AgENdGVzdC5weXBpLm9yZw" + pick(ALNUM, 90))
    add("sendgrid", "key", f"SG.{pick(ALNUM, 22)}.{pick(ALNUM, 43)}")
    for kind in "abposr":
        token = f"xox{kind}-{pick(DIGITS, 12)}-{pick(DIGITS, 12)}-{pick(LOWER, 24)}"
        add("slack", f"xox{kind}", token)
    hook = f"https://hooks.slack.com/services/T{pick(ALNUM, 8)}/B{pick(ALNUM, 8)}/{pick(ALNUM, 24)}"
    add("slack", "webhook", hook)
    add("softlayer", "key", pick(HEX, 64), 'softlayer_api_key = "{}"')
    add("softlayer", "url", pick(HEX, 64), "https://api.softlayer.com/soap/v3/{}")
    add("square", "secret", "sq0csp-" + pick(ALNUM, 43))
    add("stripe", "standard", "sk_live_" + pick(ALNUM, 24))
    add("stripe", "restricted", "rk_live_" + pick(ALNUM, 24))
    add("stripe", "longer", "sk_live_" + pick(ALNUM, 99))
    add("telegram", "bot", f"{pick(DIGITS, 10)}:{pick(ALNUM, 35)}")
    add("twilio", "account", "AC" + pick(HEX, 32))
    add("twilio", "auth", "SK" + pick(HEX, 32))
    for label, template in (
        ("double", 'password = "{}"'),
        ("single", "password = '{}'"),
        ("colon", 'api_key: "{}"'),
        ("json", '"client_key": "{}",'),
        ("suffix", 'DB_PASSWORD_PROD="{}"'),
        ("arrow", "'passwd' => '{}'"),
        ("go", 'secret := "{}"'),
        ("semicolon", 'private_key "{}";'),
        ("compared", 'if password == "{}":'),
        ("reversed", 'if "{}" == user_password:'),
        ("brackets", 'char password[25] = "{}";'),
        ("at sign", 'password = @"{}";'),
    ):
        add("keyword", label, pick(ALNUM, 18), template)
    add("keyword", "spaces", f"{pick(ALNUM, 8)} {pick(ALNUM, 8)}", 'password = "{}"')
    add("keyword", "escaped", f'{pick(ALNUM, 8)}\\"{pick(ALNUM, 8)}', 'password = "{}"')
    add("artifactory_in_names", "path", "AKCp8" + pick(ALNUM, 60), "data/{}.txt")
    add("artifactory_in_names", "password", "AP6x7Y" + pick(ALNUM, 30), "fix-{}-done")
    add("fine_grained_token", "token", f"github_pat_{pick(ALNUM, 22)}_{pick(ALNUM, 59)}")
    add("npm_anywhere", "token", "npm_" + pick(ALNUM, 36))
    return found
