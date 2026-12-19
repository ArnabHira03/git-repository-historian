from __future__ import annotations

from dataclasses import dataclass

KIB = 1024
MIB = 1024 * KIB
GIB = 1024 * MIB


@dataclass(frozen=True, slots=True)
class Limits:
    command_seconds: float = 30.0
    semantic_blame_seconds: float = 30.0
    semantic_blame_fallback_seconds: float = 30.0
    bulk_seconds: float = 600.0
    git_memory_bytes: int = GIB
    diff_file_bytes: int = 32 * MIB
    content_file_bytes: int = 32 * MIB
    patch_file_bytes: int = MIB
    patch_request_bytes: int = 16 * MIB
    patch_request_lines: int = 200_000
    blame_lines: int = 100_000
    message_bytes: int = MIB
    changed_files_per_commit: int = 50_000
    rename_detection_files: int = 1_000
    command_output_bytes: int = 64 * MIB
    small_file_bytes: int = MIB
    candidate_paths_per_step: int = 20
    paths_per_commit: int = 1_000_000
    error_output_bytes: int = 64 * KIB
    git_processes: int = 2
    busy_wait_seconds: float = 30.0
    read_chunk_bytes: int = 64 * KIB
    poll_seconds: float = 0.1
    terminate_grace_seconds: float = 2.0
    snapshot_attempts: int = 5
