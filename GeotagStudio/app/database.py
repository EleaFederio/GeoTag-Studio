"""SQLite-backed batch edit history and interrupted-operation recovery."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence


def default_history_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    return base / "GeoTag Studio" / "processing-history.sqlite3"


class ProcessingHistory:
    """Persist per-file status and before/after values for recovery and audit."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_history_path()
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS processing_runs (
                    run_id TEXT PRIMARY KEY,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS processing_history (
                    entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES processing_runs(run_id),
                    job_index INTEGER NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    source_path TEXT NOT NULL,
                    target_path TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    backup_path TEXT,
                    before_json TEXT,
                    after_json TEXT,
                    UNIQUE(run_id, job_index)
                );
                CREATE INDEX IF NOT EXISTS history_started_idx
                    ON processing_history(started_at DESC);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def _connection(self):
        with closing(self._connect()) as db:
            try:
                yield db
                db.commit()
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def describe_job(job: object) -> str:
        if getattr(job, "remove_gps", False):
            return "Remove GPS"
        changes = getattr(job, "changes", {}) or {}
        correction = getattr(job, "date_time_correction", None)
        if getattr(job, "copy_metadata_from", None):
            return "Copy metadata"
        if correction is not None:
            return "Date/time correction"
        if changes:
            return ", ".join(sorted(str(key) for key in changes))
        return "Copy file"

    def begin_run(self, jobs: Sequence[object], operation: str | None = None) -> str:
        run_id = uuid.uuid4().hex
        now = self._now()
        with self._lock, self._connection() as db:
            db.execute(
                "INSERT INTO processing_runs(run_id,started_at,operation,status) VALUES(?,?,?,?)",
                (run_id, now, operation or "Batch processing", "running"),
            )
            for index, job in enumerate(jobs):
                source = Path(getattr(job, "source_path"))
                target = Path(getattr(job, "target_path", source))
                db.execute(
                    "INSERT INTO processing_history(run_id,job_index,source_path,target_path,operation,status) VALUES(?,?,?,?,?,?)",
                    (run_id, index, str(source), str(target), self.describe_job(job), "pending"),
                )
        return run_id

    def record_completed_edit(
        self, source: Path, operation: str, backup: Path | None,
        before: Mapping[str, str], after: Mapping[str, str],
        target: Path | None = None,
    ) -> None:
        """Add a completed non-batch edit to the same persistent history."""
        run_id = uuid.uuid4().hex
        now = self._now()
        target = target or source
        with self._lock, self._connection() as db:
            db.execute(
                "INSERT INTO processing_runs(run_id,started_at,finished_at,operation,status) VALUES(?,?,?,?,?)",
                (run_id, now, now, operation, "complete"),
            )
            db.execute(
                "INSERT INTO processing_history(run_id,job_index,started_at,finished_at,source_path,target_path,operation,status,message,backup_path,before_json,after_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, 0, now, now, str(source), str(target), operation, "complete",
                 "Saved and verified", str(backup) if backup else None,
                 json.dumps(dict(before), ensure_ascii=False, sort_keys=True),
                 json.dumps(dict(after), ensure_ascii=False, sort_keys=True)),
            )

    def mark_running(self, run_id: str, index: int) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET status='running',started_at=? WHERE run_id=? AND job_index=?",
                (self._now(), run_id, index),
            )

    def save_before(self, run_id: str, index: int, values: Mapping[str, str]) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET before_json=? WHERE run_id=? AND job_index=?",
                (json.dumps(dict(values), ensure_ascii=False, sort_keys=True), run_id, index),
            )

    def save_backup(self, run_id: str, index: int, path: Path) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET backup_path=? WHERE run_id=? AND job_index=?",
                (str(path), run_id, index),
            )

    def record_sidecar(
        self, run_id: str, index: int, sidecar: Path, backup: Path | None
    ) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET target_path=?,backup_path=? WHERE run_id=? AND job_index=?",
                (str(sidecar), str(backup) if backup else None, run_id, index),
            )

    def finish_job(
        self, run_id: str, index: int, status: str, message: str,
        values: Mapping[str, str] | None = None,
    ) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET status=?,message=?,finished_at=?,after_json=? WHERE run_id=? AND job_index=?",
                (status, message, self._now(), json.dumps(dict(values), ensure_ascii=False, sort_keys=True) if values is not None else None, run_id, index),
            )

    def finish_run(self, run_id: str, cancelled: bool = False) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET status='not started',message='Batch cancelled before this file.' WHERE run_id=? AND status='pending'",
                (run_id,),
            )
            db.execute(
                "UPDATE processing_runs SET status=?,finished_at=? WHERE run_id=?",
                ("cancelled" if cancelled else "complete", self._now(), run_id),
            )

    def entries(self, limit: int = 500) -> list[dict[str, object]]:
        with self._lock, self._connection() as db:
            rows = db.execute(
                "SELECT * FROM processing_history ORDER BY entry_id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def interrupted_entries(self) -> list[dict[str, object]]:
        with self._lock, self._connection() as db:
            rows = db.execute(
                "SELECT h.* FROM processing_history h JOIN processing_runs r USING(run_id) "
                "WHERE r.status='running' AND h.status IN ('running','pending') ORDER BY h.entry_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_recovered(self, entry_id: int, status: str, message: str) -> None:
        with self._lock, self._connection() as db:
            db.execute(
                "UPDATE processing_history SET status=?,message=?,finished_at=? WHERE entry_id=?",
                (status, message, self._now(), entry_id),
            )
            db.execute(
                "UPDATE processing_runs SET status='recovered',finished_at=? WHERE run_id=(SELECT run_id FROM processing_history WHERE entry_id=?) AND NOT EXISTS (SELECT 1 FROM processing_history WHERE run_id=(SELECT run_id FROM processing_history WHERE entry_id=?) AND status IN ('running','pending'))",
                (self._now(), entry_id, entry_id),
            )

    def recover_interrupted(self, metadata_service: object) -> list[str]:
        """Restore interrupted writes from recorded backups; never guess when absent."""
        outcomes = []
        for entry in self.interrupted_entries():
            entry_id = int(entry["entry_id"])
            source = Path(str(entry["source_path"]))
            target = Path(str(entry["target_path"]))
            backup_text = entry.get("backup_path")
            if entry["status"] == "pending":
                self.mark_recovered(entry_id, "not started", "No write had started.")
                outcomes.append(f"Not started: {source.name}")
                continue
            backup = Path(str(backup_text)) if backup_text else None
            if target.suffix.casefold() == ".xmp":
                try:
                    if backup and backup.is_file():
                        temporary = target.with_name(f".{target.name}.recover")
                        shutil.copy2(backup, temporary)
                        os.replace(temporary, target)
                        message = "Restored the previous XMP sidecar."
                    elif target.is_file():
                        target.unlink()
                        message = "Removed the interrupted XMP sidecar; the source image was not changed."
                    else:
                        message = "No sidecar remained to recover."
                except OSError as error:
                    self.mark_recovered(entry_id, "recovery failed", str(error))
                    outcomes.append(f"Recovery failed: {target.name}: {error}")
                else:
                    self.mark_recovered(entry_id, "recovered", message)
                    outcomes.append(f"Recovered sidecar: {target.name}")
                continue
            if backup and backup.is_file() and target.is_file():
                try:
                    metadata_service.restore(target, backup)
                except Exception as error:
                    self.mark_recovered(entry_id, "recovery failed", str(error))
                    outcomes.append(f"Recovery failed: {target.name}: {error}")
                else:
                    self.mark_recovered(entry_id, "recovered", "Restored from the pre-write backup.")
                    outcomes.append(f"Restored: {target.name}")
            else:
                self.mark_recovered(entry_id, "needs review", "No recorded recovery backup is available; file was left untouched.")
                outcomes.append(f"Needs review: {target.name}")
        return outcomes
