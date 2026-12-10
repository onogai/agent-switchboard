"""Best-effort tool-call telemetry and read-only activity reports."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import datetime, timedelta, timezone

import httpx
import httpx2
from jsonschema.exceptions import ValidationError

from .registry_errors import RegistryAccessDenied, RegistryError

TASK_FIELD = "_task_id"
TASK_ID = re.compile(r"[a-f0-9]{32}")


ACTIVITY_SCHEMA = """
CREATE TABLE tool_calls (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    profile TEXT NOT NULL,
    tool_id TEXT NOT NULL,
    source_id TEXT NOT NULL,
    duration_ms INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_kind TEXT,
    request_bytes INTEGER,
    response_bytes INTEGER, task_id TEXT
);
CREATE INDEX tool_calls_time ON tool_calls(started_at);
CREATE INDEX tool_calls_source_time ON tool_calls(source_id, started_at);
CREATE INDEX tool_calls_task_time ON tool_calls(task_id, started_at) WHERE task_id IS NOT NULL;
"""


class Activity:
    def __init__(self, path):
        self.path = path

    def _require_database(self):
        try:
            info = self.path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise RegistryError("Activity database must be an owner-private regular file (0600)")
        except OSError:
            raise RegistryError("Activity database is missing or inaccessible") from None

    def _connect(self, timeout=10):
        self._require_database()
        db = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=timeout)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def validate_schema(db):
        columns = {row[1] for row in db.execute("PRAGMA table_info(tool_calls)")}
        expected = set("id started_at profile tool_id source_id duration_ms status error_kind request_bytes response_bytes task_id".split())
        indexes = {row[1] for row in db.execute("PRAGMA index_list(tool_calls)")}
        if columns != expected or not {"tool_calls_time", "tool_calls_source_time", "tool_calls_task_time"} <= indexes:
            raise RegistryError("Activity database schema is invalid")

    def validate(self, *, empty=False):
        try:
            with closing(self._connect()) as db, db:
                db.execute("BEGIN")
                if [tuple(row) for row in db.execute("PRAGMA quick_check")] != [("ok",)]:
                    raise RegistryError("Activity database integrity check failed")
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                    raise RegistryError("Activity database must use WAL")
                self.validate_schema(db)
                if empty and db.execute("SELECT 1 FROM tool_calls LIMIT 1").fetchone():
                    raise RegistryError("Unexpected populated Activity database before Registry upgrade")
        except sqlite3.Error:
            raise RegistryError("Activity database validation failed") from None

    def provision(self):
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except OSError:
            raise RegistryError("Cannot create new Activity database; inspect existing state") from None
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(ACTIVITY_SCHEMA)
        self.validate(empty=True)

    @staticmethod
    def _activity_size(value):
        try:
            return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except Exception:
            return None

    def record_tool_call(self, started_at, profile, tool_id, duration_ms,
                          status, request_bytes, response_bytes, error_kind=None, task_id=None):
        # Observability is best effort: never wait on the normal 10s registry
        # busy timeout or change the result of the tool being observed.
        try:
            with closing(self._connect(timeout=0.05)) as db, db:
                db.execute(
                    "INSERT INTO tool_calls(started_at,profile,tool_id,source_id,duration_ms,"
                    "status,request_bytes,response_bytes,error_kind,task_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (started_at, profile, tool_id, tool_id.partition("/")[0],
                     duration_ms, status, request_bytes, response_bytes, error_kind, task_id))
                cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
                db.execute("DELETE FROM tool_calls WHERE started_at < ?", (cutoff,))
        except Exception:
            logging.getLogger(__name__).warning("Activity record could not be saved")

    def activity(self, hours=24, source_id=None, tool_id=None, profile=None, status=None,
                 offset=0, task_id=None, limit=200, cursor=None, include_filters=True):
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ValueError("Invalid activity limit")
        if task_id is not None and (not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id)):
            raise ValueError("Invalid task ID")
        if hours not in (1, 24, 168, 720) or not 0 <= offset <= 100000:
            raise ValueError("Invalid activity range or offset")
        if status not in (None, "success", "error", "cancelled"):
            raise ValueError("Invalid activity status")
        if cursor is not None:
            try:
                if offset or not isinstance(cursor, str) or len(cursor) > 64:
                    raise ValueError
                timestamp, raw_id = cursor.split("|")
                parsed = datetime.fromisoformat(timestamp)
                row_id = int(raw_id)
                if (parsed.tzinfo != timezone.utc or parsed.isoformat() != timestamp
                        or str(row_id) != raw_id or not 1 <= row_id <= 2**63 - 1):
                    raise ValueError
            except (ValueError, OverflowError):
                raise ValueError("Invalid activity cursor") from None
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        where, args = ["started_at >= ?"], [cutoff]
        for key, value in (("source_id", source_id), ("tool_id", tool_id),
                           ("profile", profile), ("status", status), ("task_id", task_id)):
            if value:
                where.append(key + " = ?")
                args.append(value)
        clause = " WHERE " + " AND ".join(where)
        page_clause, page_args = clause, list(args)
        if cursor is not None:
            page_clause += " AND (started_at, id) < (?, ?)"
            page_args.extend((timestamp, row_id))
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")  # One WAL read snapshot for totals and page.
            summary = dict(db.execute(
                "SELECT COUNT(*) AS calls, COALESCE(SUM(status != 'success'),0) AS errors,"
                " AVG(duration_ms) AS avg_duration_ms,"
                " COALESCE(SUM(request_bytes),0) AS request_bytes,"
                " COALESCE(SUM(response_bytes),0) AS response_bytes FROM tool_calls" + clause,
                args).fetchone())
            events = [dict(row) for row in db.execute(
                "SELECT id,started_at,profile,tool_id,source_id,duration_ms,status,"
                "error_kind,request_bytes,response_bytes,task_id FROM tool_calls" + page_clause +
                " ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?", [*page_args, limit + 1, offset])]
            filters = {key: [row[0] for row in db.execute(
                "SELECT DISTINCT " + key + " FROM tool_calls WHERE started_at >= ? ORDER BY " + key,
                (cutoff,))] for key in ("source_id", "tool_id", "profile")} if include_filters else None
        has_more = len(events) > limit
        events = events[:limit]
        next_cursor = None
        if has_more:
            last = events[-1]
            next_cursor = f"{last['started_at']}|{last['id']}"
        next_offset = offset + len(events)
        if cursor is not None or not has_more or next_offset > 100000:
            next_offset = None
        result = {"summary": summary, "events": events, "offset": offset,
                  "limit": limit, "next_offset": next_offset, "next_cursor": next_cursor}
        if include_filters:
            result["filters"] = filters
        return result

    def source_activity(self, day_start, source_ids):
        """Bounded, read-only activity summary for every registered source."""
        try:
            start = datetime.fromisoformat(day_start)
            if start.tzinfo is None:
                raise ValueError("Timezone required")
            start = start.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid day start") from exc
        now = datetime.now(timezone.utc)
        # Browser supplies its local midnight; allow DST and modest clock skew.
        if not now - timedelta(hours=48) <= start <= now + timedelta(minutes=5):
            raise ValueError("Invalid day start")
        cutoff = (now - timedelta(days=30)).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            rows = db.execute(
                """WITH recent AS (
                    SELECT DISTINCT source_id FROM tool_calls WHERE started_at >= ?
                ), today AS (
                    SELECT source_id, COUNT(*) AS calls_today,
                           SUM(status != 'success') AS errors_today,
                           COALESCE(SUM(request_bytes), 0) AS request_bytes_today,
                           COALESCE(SUM(response_bytes), 0) AS response_bytes_today
                    FROM tool_calls WHERE started_at >= ? GROUP BY source_id
                )
                SELECT s.source_id, COALESCE(t.calls_today, 0) AS calls_today,
                       COALESCE(t.errors_today, 0) AS errors_today,
                       COALESCE(t.request_bytes_today, 0) AS request_bytes_today,
                       COALESCE(t.response_bytes_today, 0) AS response_bytes_today,
                       c.started_at AS last_call_at, c.status AS last_status,
                       c.error_kind AS last_error_kind
                FROM recent s
                LEFT JOIN today t ON t.source_id = s.source_id
                LEFT JOIN tool_calls c ON c.id = (
                    SELECT id FROM tool_calls
                    WHERE source_id = s.source_id AND started_at >= ?
                    ORDER BY started_at DESC, id DESC LIMIT 1
                )""", (cutoff, start.isoformat(), cutoff))
            summaries = {row["source_id"]: dict(row) for row in rows}
        return {"sources": [summaries.get(source_id, {
            "source_id": source_id, "calls_today": 0, "errors_today": 0,
            "request_bytes_today": 0, "response_bytes_today": 0,
            "last_call_at": None, "last_status": None, "last_error_kind": None,
        }) for source_id in source_ids]}

    @staticmethod
    def error_kind(exc):
        # Inspect typed exceptions only; never persist exception text. FastMCP
        # may wrap transport failures, including in an ExceptionGroup.
        pending, seen, kinds = [exc], set(), set()
        while pending:
            error = pending.pop()
            if id(error) in seen:
                continue
            seen.add(id(error))
            if isinstance(error, RegistryAccessDenied):
                kinds.add("denied")
            elif isinstance(error, ValidationError):
                kinds.add("validation")
            elif isinstance(error, (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException)):
                kinds.add("timeout")
            elif isinstance(error, (OSError, httpx.RequestError, httpx2.RequestError)):
                kinds.add("transport_error")
            if isinstance(error, BaseExceptionGroup):
                pending.extend(error.exceptions)
            cause = error.__cause__ or error.__context__
            if cause is not None:
                pending.append(cause)
        return next((kind for kind in ("denied", "validation", "timeout", "transport_error")
                     if kind in kinds), "internal_error")

    @staticmethod
    def _activity_response_size(result):
        """Estimate the useful payload, not the MCP result envelope."""
        def canonical(value):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

        structured = result.structured_content
        encoded = canonical(structured) if structured is not None else None
        size = len(encoded.encode("utf-8")) if encoded is not None else 0
        # FastMCP wraps primitive/array returns in a single result property.
        # Their compatibility text can represent the unwrapped value.
        wrapped = isinstance(structured, dict) and set(structured) == {"result"}
        inner = canonical(structured["result"]) if wrapped else None
        for item in result.content or []:
            if item.type == "text":
                text = item.text
                if encoded is not None:
                    if wrapped and isinstance(structured["result"], str) and text == structured["result"]:
                        continue
                    try:
                        decoded = canonical(json.loads(text))
                    except (ValueError, TypeError, RecursionError):
                        pass
                    else:
                        if decoded == encoded or (wrapped and decoded == inner):
                            continue
                size += len(text.encode("utf-8"))
            else:
                # Keep independent image/audio/resource blocks; never discard
                # them just because structured output is also present.
                size += len(canonical(item.model_dump(mode="json", by_alias=True,
                                                      exclude_none=True)).encode("utf-8"))
        return size

    def record_activity(self, started_at, profile, tool_id, duration_ms, status,
                         error_kind, arguments, result, task_id=None):
        # The size calculation and SQLite I/O both run off the event loop.
        request_bytes = self._activity_size({**arguments, TASK_FIELD: task_id} if task_id else arguments)
        response_bytes = None
        if result is not None:
            try:
                response_bytes = self._activity_response_size(result)
            except Exception:
                pass
        self.record_tool_call(started_at, profile, tool_id, duration_ms, status,
                               request_bytes, response_bytes, error_kind, task_id)

