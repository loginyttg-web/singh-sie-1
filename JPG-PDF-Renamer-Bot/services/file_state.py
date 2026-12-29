"""JSON-file state store. No SQL engine or database is used.

State is written atomically to a plain JSON file on the configured Railway
Volume. Media bytes remain in per-job directories; this file only tracks their
paths and workflow metadata.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from config import STATE_PATH

_LOCK = threading.RLock()
_STATE_CACHE: dict[str, Any] | None = None
_STATE_CACHE_PATH: Path | None = None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _empty_state() -> dict[str, Any]:
    return {
        "version": 1,
        "next_job_id": 1,
        "next_photo_id": 1,
        "users": {},
        "jobs": {},
        "job_photos": {},
        "rename_sessions": {},
        "rename_history": [],
        "merge_sessions": {},
    }


def _load() -> dict[str, Any]:
    global _STATE_CACHE, _STATE_CACHE_PATH
    path = Path(STATE_PATH)
    # Cache is safe for the intended single-worker deployment. Every mutation
    # is still atomically persisted before its handler returns.
    if _STATE_CACHE is not None and _STATE_CACHE_PATH == path:
        return _STATE_CACHE
    if not path.exists():
        data = _empty_state()
    else:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"Cannot read state file {path}. Preserve a copy and repair the JSON before restarting."
            ) from exc
        if not isinstance(data, dict) or data.get("version") != 1:
            raise RuntimeError(f"Unsupported or invalid state file: {path}")
        for key, default in _empty_state().items():
            data.setdefault(key, default)
    _STATE_CACHE = data
    _STATE_CACHE_PATH = path
    return data


def _save(data: dict[str, Any]) -> None:
    global _STATE_CACHE, _STATE_CACHE_PATH
    path = Path(STATE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
        temp.replace(path)
    except Exception:
        # The cached object may already have been mutated. Drop it so a future
        # call reloads the last durable on-disk version instead of trusting it.
        _STATE_CACHE = None
        _STATE_CACHE_PATH = None
        raise
    _STATE_CACHE = data
    _STATE_CACHE_PATH = path


def initialize() -> None:
    """Create a valid state JSON on first start; otherwise validate it."""
    with _LOCK:
        data = _load()
        _save(data)


def _touch_user(data: dict[str, Any], user_id: int, username: str | None = None,
                first_name: str | None = None) -> dict[str, Any]:
    key = str(int(user_id))
    now = utc_now()
    user = data["users"].get(key)
    if user is None:
        user = {
            "user_id": int(user_id), "username": username, "first_name": first_name,
            "first_seen": now, "last_seen": now,
            "completed_pdfs": 0, "photos_processed": 0, "files_renamed": 0,
            "merges_completed": 0, "merged_pages": 0,
        }
        data["users"][key] = user
    else:
        user["username"] = username
        user["first_name"] = first_name
        user["last_seen"] = now
    return user


def upsert_user(user_id: int, username: str | None, first_name: str | None) -> None:
    with _LOCK:
        data = _load()
        _touch_user(data, user_id, username, first_name)
        _save(data)


def get_active_job(user_id: int) -> dict[str, Any] | None:
    with _LOCK:
        data = _load()
        jobs = [j for j in data["jobs"].values()
                if int(j["user_id"]) == int(user_id)
                and j["status"] in {"collecting", "processing", "failed", "naming"}]
        return dict(max(jobs, key=lambda j: int(j["job_id"]))) if jobs else None


def get_job(job_id: int, user_id: int | None = None) -> dict[str, Any] | None:
    with _LOCK:
        data = _load()
        row = data["jobs"].get(str(int(job_id)))
        if row is None or (user_id is not None and int(row["user_id"]) != int(user_id)):
            return None
        return dict(row)


def create_job(user_id: int, chat_id: int) -> int:
    with _LOCK:
        data = _load()
        job_id = int(data["next_job_id"])
        data["next_job_id"] = job_id + 1
        now = utc_now()
        data["jobs"][str(job_id)] = {
            "job_id": job_id, "user_id": int(user_id), "chat_id": int(chat_id),
            "status": "collecting", "created_at": now, "updated_at": now,
            "folder": None, "output_path": None, "status_message_id": None,
            "total_images": 0, "total_input_bytes": 0, "error_text": None,
        }
        data["job_photos"].setdefault(str(job_id), [])
        _save(data)
        return job_id


def update_job(job_id: int, **fields: Any) -> None:
    allowed = {
        "status", "folder", "output_path", "status_message_id", "total_images", "pdf_name",
        "total_input_bytes", "error_text", "chat_id",
    }
    values = {k: v for k, v in fields.items() if k in allowed}
    if not values:
        return
    with _LOCK:
        data = _load()
        job = data["jobs"].get(str(int(job_id)))
        if job is None:
            return
        job.update(values)
        job["updated_at"] = utc_now()
        _save(data)


def add_job_photo(job_id: int, message_id: int, path: str,
                  original_name: str, size_bytes: int) -> bool:
    """Persist one photo record; duplicate Telegram message IDs are ignored."""
    with _LOCK:
        data = _load()
        jkey = str(int(job_id))
        job = data["jobs"].get(jkey)
        if job is None:
            return False
        photos = data["job_photos"].setdefault(jkey, [])
        if any(int(p["message_id"]) == int(message_id) for p in photos):
            return False
        photo_id = int(data["next_photo_id"])
        data["next_photo_id"] = photo_id + 1
        photos.append({
            "photo_id": photo_id, "job_id": int(job_id), "message_id": int(message_id),
            "path": str(path), "original_name": str(original_name),
            "size_bytes": max(0, int(size_bytes)), "created_at": utc_now(),
        })
        job["total_images"] = int(job.get("total_images") or 0) + 1
        job["total_input_bytes"] = int(job.get("total_input_bytes") or 0) + max(0, int(size_bytes))
        job["updated_at"] = utc_now()
        _save(data)
        return True


def list_job_photos(job_id: int) -> list[dict[str, Any]]:
    with _LOCK:
        data = _load()
        photos = data["job_photos"].get(str(int(job_id)), [])
        return [dict(p) for p in sorted(photos, key=lambda p: (int(p["message_id"]), int(p["photo_id"]))) ]


def count_job_photos(job_id: int) -> int:
    with _LOCK:
        return len(_load()["job_photos"].get(str(int(job_id)), []))


def remove_last_photo(job_id: int) -> dict[str, Any] | None:
    with _LOCK:
        data = _load()
        jkey = str(int(job_id))
        photos = data["job_photos"].get(jkey, [])
        if not photos:
            return None
        item = max(photos, key=lambda p: (int(p["message_id"]), int(p["photo_id"])))
        photos.remove(item)
        job = data["jobs"].get(jkey)
        if job:
            job["total_images"] = max(0, int(job.get("total_images") or 0) - 1)
            job["total_input_bytes"] = max(0, int(job.get("total_input_bytes") or 0) - int(item.get("size_bytes") or 0))
            job["updated_at"] = utc_now()
        _save(data)
        return dict(item)


def clear_job_photos(job_id: int) -> None:
    with _LOCK:
        data = _load()
        data["job_photos"][str(int(job_id))] = []
        job = data["jobs"].get(str(int(job_id)))
        if job:
            job["total_input_bytes"] = 0
            job["updated_at"] = utc_now()
        _save(data)


def set_rename_session(user_id: int, chat_id: int, state: str,
                       source_path: str | None = None, original_name: str | None = None,
                       size_bytes: int = 0, mime_type: str | None = None,
                       proposed_name: str | None = None) -> None:
    with _LOCK:
        data = _load()
        key = str(int(user_id))
        old = data["rename_sessions"].get(key)
        now = utc_now()
        data["rename_sessions"][key] = {
            "user_id": int(user_id), "chat_id": int(chat_id), "state": str(state),
            "source_path": source_path, "original_name": original_name,
            "proposed_name": proposed_name, "size_bytes": max(0, int(size_bytes)),
            "mime_type": mime_type, "created_at": old.get("created_at", now) if old else now,
            "updated_at": now,
        }
        _save(data)


def get_rename_session(user_id: int) -> dict[str, Any] | None:
    with _LOCK:
        row = _load()["rename_sessions"].get(str(int(user_id)))
        return dict(row) if row else None


def delete_rename_session(user_id: int) -> None:
    with _LOCK:
        data = _load()
        data["rename_sessions"].pop(str(int(user_id)), None)
        _save(data)


# --- Merge PDFs sessions (PDF Tools Suite) ---------------------------------
# One active session per user, mirroring the rename-session pattern. Files are
# stored inside the session record itself because merges are small (<= 100 PDFs).

def set_merge_session(user_id: int, chat_id: int, state: str,
                      folder: str | None = None, output_path: str | None = None,
                      status_message_id: int | None = None,
                      error_text: str | None = None) -> None:
    with _LOCK:
        data = _load()
        key = str(int(user_id))
        old = data["merge_sessions"].get(key)
        now = utc_now()
        data["merge_sessions"][key] = {
            "user_id": int(user_id), "chat_id": int(chat_id), "state": str(state),
            "folder": folder, "output_path": output_path,
            "status_message_id": status_message_id,
            "files": old.get("files", []) if old else [],
            "total_input_bytes": int(old.get("total_input_bytes") or 0) if old else 0,
            "total_pages": int(old.get("total_pages") or 0) if old else 0,
            "error_text": error_text,
            "created_at": old.get("created_at", now) if old else now,
            "updated_at": now,
        }
        _save(data)


def get_merge_session(user_id: int) -> dict[str, Any] | None:
    with _LOCK:
        row = _load()["merge_sessions"].get(str(int(user_id)))
        return dict(row) if row else None


def delete_merge_session(user_id: int) -> None:
    with _LOCK:
        data = _load()
        data["merge_sessions"].pop(str(int(user_id)), None)
        _save(data)


def update_merge_session(user_id: int, **fields: Any) -> None:
    allowed = {"state", "folder", "output_path", "status_message_id", "error_text", "chat_id", "output_name"}
    values = {k: v for k, v in fields.items() if k in allowed}
    if not values:
        return
    with _LOCK:
        data = _load()
        session = data["merge_sessions"].get(str(int(user_id)))
        if session is None:
            return
        session.update(values)
        session["updated_at"] = utc_now()
        _save(data)


def add_merge_file(user_id: int, message_id: int, path: str,
                   original_name: str, size_bytes: int, page_count: int) -> bool:
    """Persist one collected PDF; duplicate Telegram message IDs are ignored."""
    with _LOCK:
        data = _load()
        session = data["merge_sessions"].get(str(int(user_id)))
        if session is None:
            return False
        files = session.setdefault("files", [])
        if any(int(f["message_id"]) == int(message_id) for f in files):
            return False
        files.append({
            "message_id": int(message_id), "path": str(path),
            "original_name": str(original_name),
            "size_bytes": max(0, int(size_bytes)),
            "page_count": max(0, int(page_count)),
            "created_at": utc_now(),
        })
        session["total_input_bytes"] = int(session.get("total_input_bytes") or 0) + max(0, int(size_bytes))
        session["total_pages"] = int(session.get("total_pages") or 0) + max(0, int(page_count))
        session["updated_at"] = utc_now()
        _save(data)
        return True


def list_merge_files(user_id: int) -> list[dict[str, Any]]:
    with _LOCK:
        session = _load()["merge_sessions"].get(str(int(user_id)))
        if not session:
            return []
        files = session.get("files") or []
        return [dict(f) for f in sorted(files, key=lambda f: int(f["message_id"]))]


def count_merge_files(user_id: int) -> int:
    with _LOCK:
        session = _load()["merge_sessions"].get(str(int(user_id)))
        if not session:
            return 0
        return len(session.get("files") or [])


def remove_last_merge_file(user_id: int) -> dict[str, Any] | None:
    with _LOCK:
        data = _load()
        session = data["merge_sessions"].get(str(int(user_id)))
        if not session or not session.get("files"):
            return None
        files = session["files"]
        item = max(files, key=lambda f: int(f["message_id"]))
        files.remove(item)
        session["total_input_bytes"] = max(0, int(session.get("total_input_bytes") or 0) - int(item.get("size_bytes") or 0))
        session["total_pages"] = max(0, int(session.get("total_pages") or 0) - int(item.get("page_count") or 0))
        session["updated_at"] = utc_now()
        _save(data)
        return dict(item)


def clear_merge_files(user_id: int) -> None:
    with _LOCK:
        data = _load()
        session = data["merge_sessions"].get(str(int(user_id)))
        if session is None:
            return
        session["files"] = []
        session["total_input_bytes"] = 0
        session["total_pages"] = 0
        session["updated_at"] = utc_now()
        _save(data)


def all_merge_sessions() -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(item) for item in _load()["merge_sessions"].values()]


def recover_merge_sessions_on_startup() -> int:
    """Sessions left in 'processing' by a restart become retryable 'failed'."""
    with _LOCK:
        data = _load()
        recovered = 0
        for session in data["merge_sessions"].values():
            if session.get("state") == "processing":
                session["state"] = "failed"
                session["error_text"] = "The bot restarted during merging. Your PDFs were kept; press Retry Merge to continue."
                session["updated_at"] = utc_now()
                recovered += 1
        _save(data)
        return recovered


def record_rename(user_id: int, original_name: str, new_name: str, size_bytes: int) -> None:
    with _LOCK:
        data = _load()
        user = _touch_user(data, user_id)
        user["files_renamed"] = int(user.get("files_renamed", 0)) + 1
        data["rename_history"].append({
            "user_id": int(user_id), "original_name": str(original_name),
            "new_name": str(new_name), "size_bytes": max(0, int(size_bytes)),
            "created_at": utc_now(),
        })
        _save(data)


def record_pdf_success(user_id: int, image_count: int) -> None:
    with _LOCK:
        data = _load()
        user = _touch_user(data, user_id)
        user["completed_pdfs"] = int(user.get("completed_pdfs", 0)) + 1
        user["photos_processed"] = int(user.get("photos_processed", 0)) + max(0, int(image_count))
        _save(data)


def record_merge_success(user_id: int, page_count: int) -> None:
    with _LOCK:
        data = _load()
        user = _touch_user(data, user_id)
        user["merges_completed"] = int(user.get("merges_completed", 0)) + 1
        user["merged_pages"] = int(user.get("merged_pages", 0)) + max(0, int(page_count))
        _save(data)


def user_usage(user_id: int) -> dict[str, int]:
    with _LOCK:
        data = _load()
        user = data["users"].get(str(int(user_id)))
        if not user:
            return {"completed_pdfs": 0, "photos_processed": 0, "files_renamed": 0,
                    "merges_completed": 0, "merged_pages": 0}
        return {key: int(user.get(key, 0)) for key in
                ("completed_pdfs", "photos_processed", "files_renamed", "merges_completed", "merged_pages")}


def overall_stats() -> dict[str, int]:
    with _LOCK:
        data = _load()
        users = list(data["users"].values())
        jobs = list(data["jobs"].values())
        return {
            "users": len(users),
            "pdfs": sum(int(u.get("completed_pdfs", 0)) for u in users),
            "photos": sum(int(u.get("photos_processed", 0)) for u in users),
            "renamed": sum(int(u.get("files_renamed", 0)) for u in users),
            "merges": sum(int(u.get("merges_completed", 0)) for u in users),
            "merged_pages": sum(int(u.get("merged_pages", 0)) for u in users),
            "active_jobs": sum(1 for j in jobs if j.get("status") == "collecting"),
        }


def cleanup_candidates(job_days: int, rename_hours: int) -> dict[str, list[dict[str, Any]]]:
    now = datetime.now(timezone.utc)
    job_cutoff = now - timedelta(days=int(job_days))
    rename_cutoff = now - timedelta(hours=int(rename_hours))

    def parse(value: str | None) -> datetime:
        return datetime.fromisoformat(value) if value else datetime.min.replace(tzinfo=timezone.utc)

    with _LOCK:
        data = _load()
        old_jobs = [dict(j) for j in data["jobs"].values()
                    if j.get("status") in {"completed", "cancelled", "interrupted", "failed"}
                    and parse(j.get("updated_at")) < job_cutoff]
        old_renames = [dict(s) for s in data["rename_sessions"].values()
                       if parse(s.get("updated_at")) < rename_cutoff]
        return {"jobs": old_jobs, "renames": old_renames}


def delete_job(job_id: int) -> None:
    with _LOCK:
        data = _load()
        key = str(int(job_id))
        data["jobs"].pop(key, None)
        data["job_photos"].pop(key, None)
        _save(data)


def mark_orphaned_jobs_interrupted() -> list[dict[str, Any]]:
    with _LOCK:
        data = _load()
        affected: list[dict[str, Any]] = []
        for job in data["jobs"].values():
            if job.get("status") not in {"collecting", "processing", "failed", "naming"}:
                continue
            folder = job.get("folder")
            if not folder or not Path(folder).exists():
                affected.append(dict(job))
                job["status"] = "interrupted"
                job["error_text"] = "Working files were not found on startup. Attach a persistent Railway volume to preserve jobs."
                job["updated_at"] = utc_now()
        _save(data)
        return affected


def recover_processing_jobs_on_startup() -> int:
    with _LOCK:
        data = _load()
        recovered = 0
        for job in data["jobs"].values():
            if job.get("status") == "processing":
                job["status"] = "failed"
                job["error_text"] = "The bot restarted during processing. Saved job files were retained; press Retry PDF to continue."
                job["updated_at"] = utc_now()
                recovered += 1
        _save(data)
        return recovered


def all_rename_sessions() -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(item) for item in _load()["rename_sessions"].values()]
