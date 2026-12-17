"""Temporary and expired job cleanup helpers."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from config import JOBS_DIR, TEMP_DIR, JOB_RETENTION_DAYS, RENAME_RETENTION_HOURS
from services import file_state as state


def cleanup_old_data() -> dict[str, int]:
    candidates = state.cleanup_candidates(JOB_RETENTION_DAYS, RENAME_RETENTION_HOURS)
    removed_jobs = 0
    removed_rename_files = 0
    removed_merges = 0
    known_old_folders: set[Path] = set()
    for job in candidates["jobs"]:
        folder = job.get("folder")
        if folder:
            folder_path = Path(folder)
            known_old_folders.add(folder_path.resolve())
            shutil.rmtree(folder_path, ignore_errors=True)
        state.delete_job(int(job["job_id"]))
        removed_jobs += 1
    for session in candidates["renames"]:
        source_path = session.get("source_path")
        if source_path:
            Path(source_path).unlink(missing_ok=True)
            removed_rename_files += 1
        state.delete_rename_session(int(session["user_id"]))
    for session in candidates.get("merges", []):
        folder = session.get("folder")
        if folder:
            known_old_folders.add(Path(folder).resolve())
            shutil.rmtree(folder, ignore_errors=True)
        output_path = session.get("output_path")
        if output_path:
            Path(output_path).unlink(missing_ok=True)
        state.delete_merge_session(int(session["user_id"]))
        removed_merges += 1

    # Remove only untracked/expired files; never wipe files referenced by active sessions.
    cutoff = time.time() - (RENAME_RETENTION_HOURS * 3600)
    if TEMP_DIR.exists():
        tracked = {
            str(Path(row["source_path"]).resolve())
            for row in _all_rename_sessions()
            if row.get("source_path")
        }
        for path in TEMP_DIR.rglob("*"):
            try:
                if path.is_file() and path.stat().st_mtime < cutoff and str(path.resolve()) not in tracked:
                    path.unlink(missing_ok=True)
            except OSError:
                pass

    # Clean leftover folder contents only for job folders already selected as expired.
    for folder in known_old_folders:
        shutil.rmtree(folder, ignore_errors=True)
    return {
        "jobs_removed": removed_jobs,
        "rename_files_removed": removed_rename_files,
        "merges_removed": removed_merges,
    }


def _all_rename_sessions() -> list[dict]:
    return state.all_rename_sessions()
