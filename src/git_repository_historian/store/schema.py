from __future__ import annotations

from typing import Final

APPLICATION_ID: Final = 0x47524849
TABLE_VERSION: Final = 1

TABLES: Final = (
    "CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    """CREATE TABLE snapshot (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        saved TEXT NOT NULL,
        certainty TEXT NOT NULL,
        warnings TEXT NOT NULL,
        taken INTEGER NOT NULL
    )""",
    """CREATE TABLE people (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        email TEXT NOT NULL,
        details TEXT NOT NULL,
        UNIQUE (name, email, details)
    )""",
    """CREATE TABLE paths (
        id INTEGER PRIMARY KEY,
        text TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        details TEXT NOT NULL,
        UNIQUE (text, fingerprint, details)
    )""",
    "CREATE INDEX path_fingerprints ON paths (fingerprint) WHERE fingerprint <> ''",
    """CREATE TABLE commits (
        id INTEGER PRIMARY KEY,
        sha BLOB NOT NULL UNIQUE,
        tree BLOB,
        author INTEGER NOT NULL,
        author_mapped INTEGER NOT NULL,
        author_seconds INTEGER NOT NULL,
        author_offset INTEGER NOT NULL,
        committer INTEGER NOT NULL,
        committer_mapped INTEGER NOT NULL,
        committer_seconds INTEGER NOT NULL,
        committer_offset INTEGER NOT NULL,
        message TEXT NOT NULL,
        details TEXT NOT NULL,
        known INTEGER NOT NULL,
        visibility TEXT NOT NULL,
        redacted_again INTEGER NOT NULL,
        code_status TEXT NOT NULL,
        code_certainty TEXT
    )""",
    "CREATE INDEX commits_by_date ON commits (committer_seconds, id)",
    "CREATE INDEX commits_by_code ON commits (code_status, visibility, committer_seconds)",
    """CREATE TABLE parents (
        commit_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        parent BLOB NOT NULL,
        PRIMARY KEY (commit_id, position)
    ) WITHOUT ROWID""",
    "CREATE INDEX children ON parents (parent)",
    """CREATE TABLE changes (
        commit_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        kind TEXT NOT NULL,
        old_path INTEGER,
        new_path INTEGER,
        old_mode TEXT,
        new_mode TEXT,
        old_object BLOB,
        new_object BLOB,
        score INTEGER,
        added_lines INTEGER,
        deleted_lines INTEGER,
        line_counts_missing TEXT,
        PRIMARY KEY (commit_id, position)
    ) WITHOUT ROWID""",
    "CREATE INDEX changes_by_old_path ON changes (old_path) WHERE old_path IS NOT NULL",
    "CREATE INDEX changes_by_new_path ON changes (new_path) WHERE new_path IS NOT NULL",
    """CREATE TABLE commit_references (
        commit_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        kind TEXT NOT NULL,
        object_id BLOB NOT NULL,
        available INTEGER,
        PRIMARY KEY (commit_id, position)
    ) WITHOUT ROWID""",
    "CREATE INDEX referenced ON commit_references (object_id)",
    """CREATE TABLE refs (
        position INTEGER PRIMARY KEY,
        saved TEXT NOT NULL
    )""",
    """CREATE TABLE code_files (
        id INTEGER PRIMARY KEY,
        commit_id INTEGER NOT NULL,
        old_path INTEGER,
        new_path INTEGER
    )""",
    "CREATE INDEX code_files_by_commit ON code_files (commit_id)",
    """CREATE VIRTUAL TABLE message_search USING fts5 (
        message, content='commits', content_rowid='id'
    )""",
    "CREATE VIRTUAL TABLE path_search USING fts5 (text, content='paths', content_rowid='id')",
    """CREATE VIRTUAL TABLE code_search USING fts5 (
        added, deleted, content='', contentless_delete=1
    )""",
)
