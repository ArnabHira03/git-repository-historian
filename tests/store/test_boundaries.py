from __future__ import annotations

from tests.redaction.test_enforcement import users_of


def test_only_sync_reads_the_repository() -> None:
    inside = {
        user
        for name in ("RedactingReader", "OpenedRepository", "LocalGitReader")
        for user in users_of(name)
        if user.startswith("store/")
    }
    assert inside == {"store/sync.py"}


def test_only_the_store_restores_values() -> None:
    users = {user for user in users_of("restore") if not user.startswith("store/")}
    assert users <= {"redaction/restore.py", "redaction/wrapper.py"}
    assert "store/records.py" in users_of("restore")
