"""Reusable leased idempotency for consequential API writes."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

from fastapi import HTTPException
from fastapi.responses import JSONResponse


class Idempotency:
    def __init__(self, store_getter: Callable, now: Callable, conflict_error: type[Exception],
                 lease_seconds: int = 120, logger: logging.Logger | None = None):
        self._store_getter = store_getter
        self._now = now
        self._conflict_error = conflict_error
        self._lease_seconds = lease_seconds
        self._log = logger or logging.getLogger(__name__)

    @property
    def store(self):
        return self._store_getter()

    @staticmethod
    def _lease_expired(record: dict, lease_seconds: int) -> bool:
        timestamp = record.get("lease_expires_at")
        if timestamp:
            expires_at = datetime.fromisoformat(timestamp)
        elif record.get("at"):
            expires_at = datetime.fromisoformat(record["at"]) + timedelta(seconds=lease_seconds)
        else:
            return True
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= expires_at

    def claim(self, key: str) -> tuple[str, JSONResponse | None]:
        owner = uuid.uuid4().hex

        def pending() -> dict:
            now = datetime.now(timezone.utc)
            return {"state": "pending", "at": now.isoformat(timespec="milliseconds"), "owner": owner,
                    "lease_expires_at": (now + timedelta(seconds=self._lease_seconds)).isoformat(
                        timespec="milliseconds")}

        if self.store.insert("idem", key, pending()):
            return owner, None
        for _ in range(8):
            record = self.store.get("idem", key)
            if record is None:
                if self.store.insert("idem", key, pending()):
                    return owner, None
                continue
            if record.get("state") == "done":
                return owner, JSONResponse(record["body"], status_code=record["status"],
                                           headers={"Idempotent-Replay": "true"})
            if record.get("state") == "pending" and not self._lease_expired(record, self._lease_seconds):
                raise HTTPException(409, "request with this Idempotency-Key is in progress")
            record.update(pending())
            try:
                self.store.replace_if_match("idem", key, record)
                return owner, None
            except self._conflict_error:
                continue
        raise HTTPException(409, "could not claim this Idempotency-Key; retry the request")

    def finish(self, key: str, owner: str, status: int, body: dict) -> None:
        for _ in range(8):
            record = self.store.get("idem", key)
            if not record or record.get("owner") != owner:
                raise HTTPException(409, "Idempotency-Key lease expired; retry the request")
            record.update({"state": "done", "status": status, "body": body, "at": self._now()})
            record.pop("owner", None)
            record.pop("lease_expires_at", None)
            try:
                self.store.replace_if_match("idem", key, record)
                return
            except self._conflict_error:
                continue
        raise HTTPException(409, "could not record the Idempotency-Key result; retry the request")

    def release(self, key: str, owner: str) -> None:
        for _ in range(8):
            record = self.store.get("idem", key)
            if not record or record.get("owner") != owner:
                return
            record.update({"state": "retryable", "at": self._now()})
            record.pop("owner", None)
            record.pop("lease_expires_at", None)
            try:
                self.store.replace_if_match("idem", key, record)
                return
            except self._conflict_error:
                continue
        raise RuntimeError("could not release Idempotency-Key lease")

    def execute(self, record_id: str, key: str | None, fn):
        """Replay completed results and reclaim abandoned pending keys after a bounded lease."""
        if not key:
            raise HTTPException(400, "Idempotency-Key header required")
        storage_key = f"{record_id}|{key}"
        owner, replay = self.claim(storage_key)
        if replay:
            return replay
        try:
            try:
                status, body = fn()
            except HTTPException as exc:
                status, body = exc.status_code, {"detail": exc.detail}
            self.finish(storage_key, owner, status, body)
        except Exception:
            try:
                self.release(storage_key, owner)
            except Exception as exc:
                self._log.error("idempotency_lease_release_failed error_type=%s", type(exc).__name__)
            raise
        return JSONResponse(body, status_code=status)
