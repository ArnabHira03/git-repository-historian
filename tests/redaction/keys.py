from __future__ import annotations

import base64
import random

LABELS = (
    "PRIVATE KEY",
    "RSA PRIVATE KEY",
    "EC PRIVATE KEY",
    "DSA PRIVATE KEY",
    "OPENSSH PRIVATE KEY",
    "ENCRYPTED PRIVATE KEY",
    "PGP PRIVATE KEY BLOCK",
)


def body(seed: int = 5, size: int = 600) -> str:
    raw = random.Random(seed).randbytes(size)
    text = base64.b64encode(raw).decode()
    return "\n".join(text[i : i + 64] for i in range(0, len(text), 64))


def pem(label: str, seed: int = 5) -> str:
    return f"-----BEGIN {label}-----\n{body(seed)}\n-----END {label}-----"


def putty() -> str:
    return (
        "PuTTY-User-Key-File-2: ssh-rsa\nEncryption: none\nComment: key\nPublic-Lines: 2\n"
        f"{body(1, 90)}\nPrivate-Lines: 8\n{body(2)}\nPrivate-MAC: {'ab' * 20}"
    )
