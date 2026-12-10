"""Manager-owned PIN verifier and session revocation.

The PIN verifier and sessions belong exclusively to Manager-owned admin.sqlite3.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import re
from contextlib import closing
from datetime import datetime, timedelta, timezone
from getpass import getpass
from hashlib import scrypt
from hmac import compare_digest
from pathlib import Path
from secrets import token_bytes


def admin_db_path() -> Path:
    return Path(os.environ.get("ADMIN_DB_PATH", "/home/ubuntu/admin.sqlite3"))


def _connect(path: Path):
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Admin database must be an owner-private regular file (0600)")
    except OSError:
        raise ValueError("Admin database is missing or inaccessible") from None
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    return db


def initialize(path: Path | None = None) -> Path:
    path = path or admin_db_path()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    except OSError:
        raise ValueError("Cannot create new Admin database; inspect existing state") from None
    with closing(_connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE security (
                id INTEGER PRIMARY KEY CHECK(id=1),
                pin_salt TEXT, pin_verifier TEXT,
                pin_version INTEGER NOT NULL DEFAULT 0,
                login_failures INTEGER NOT NULL DEFAULT 0,
                locked_until TEXT
            );
            CREATE TABLE security_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                occurred_at TEXT NOT NULL, action TEXT NOT NULL
            );
            INSERT INTO security(id) VALUES(1);
        """)
    return path


def _security_row(db):
    row = db.execute("SELECT * FROM security WHERE id=1").fetchone()
    if row is None:
        raise ValueError("Manager security record is missing")
    salt, verifier = row["pin_salt"], row["pin_verifier"]
    if not ((salt is None and verifier is None) or (
            isinstance(salt, str) and re.fullmatch(r"[a-f0-9]{64}", salt)
            and isinstance(verifier, str) and re.fullmatch(r"[a-f0-9]{128}", verifier))):
        raise ValueError("Manager PIN verifier state is invalid")
    if (type(row["pin_version"]) is not int or row["pin_version"] < 0
            or type(row["login_failures"]) is not int or not 0 <= row["login_failures"] < 5
            or (salt is not None and row["pin_version"] < 1)
            or (salt is None and (row["login_failures"] or row["locked_until"] is not None))):
        raise ValueError("Manager security counters are invalid")
    if row["locked_until"] is not None:
        try:
            if datetime.fromisoformat(row["locked_until"]).tzinfo is None:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError("Manager lockout state is invalid") from None
    return row


def validate(path: Path | None = None) -> None:
    try:
        with closing(_connect(path or admin_db_path())) as db:
            if [tuple(row) for row in db.execute("PRAGMA quick_check")] != [("ok",)]:
                raise ValueError("Manager database integrity check failed")
            _security_row(db)
            db.execute("SELECT id,occurred_at,action FROM security_events LIMIT 0")
    except (sqlite3.Error, IndexError):
        raise ValueError("Manager database schema is invalid") from None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _verifier(pin: str, pepper: str, salt: bytes) -> str:
    return scrypt((pin + pepper).encode(), salt=salt, n=2**14, r=8, p=1).hex()


def security_state(path: Path | None = None) -> tuple[bool, int]:
    with closing(_connect(path or admin_db_path())) as db:
        row = _security_row(db)
        return row["pin_verifier"] is not None, row["pin_version"]


def pin_version(path: Path | None = None) -> int:
    return security_state(path)[1]


def verify_pin(pin: str, pepper: str, path: Path | None = None,
               now: datetime | None = None) -> int | None:
    path = path or admin_db_path()
    now = now or datetime.now(timezone.utc)
    with closing(_connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _security_row(db)
        if row["locked_until"] and now < datetime.fromisoformat(row["locked_until"]):
            return None
        if not row["pin_salt"] or not row["pin_verifier"]:
            return None
        valid = bool(isinstance(pin, str) and len(pin) == 6 and pin.isascii() and pin.isdigit()
                     and compare_digest(_verifier(pin, pepper, bytes.fromhex(row["pin_salt"])),
                                        row["pin_verifier"]))
        if valid:
            db.execute("UPDATE security SET login_failures=0,locked_until=NULL WHERE id=1")
            return row["pin_version"]
        failures = row["login_failures"] + 1
        lock = (now + timedelta(minutes=15)).isoformat() if failures >= 5 else None
        db.execute("UPDATE security SET login_failures=?,locked_until=? WHERE id=1",
                   (0 if lock else failures, lock))
        db.execute("INSERT INTO security_events(occurred_at,action) VALUES(?,?)",
                   (_now(), "pin_login_locked" if lock else "pin_login_failed"))
        return None


class SecurityChanged(ValueError):
    pass


def with_current_pin_session(path, version, decision):
    """Serialize a short trusted decision with PIN rotation/removal.

    No network I/O in decision. The caller has verified session and CSRF.
    """
    with closing(_connect(path or admin_db_path())) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _security_row(db)
        if row["pin_verifier"] is None or row["pin_version"] != version:
            raise SecurityChanged("Manager security state changed; sign in or reload")
        return decision()


def set_pin(pin: str | None, pepper: str, path: Path | None = None, *,
            expected: tuple[bool, int] | None = None) -> None:
    """Host recovery may omit expected; HTTP transitions must supply it."""
    if pin is None and (expected is None or not expected[0]):
        raise ValueError("PIN removal requires an existing verified PIN")
    if pin is not None and (not isinstance(pin, str) or len(pin) != 6 or not pin.isascii() or not pin.isdigit()):
        raise ValueError("PIN must be exactly six digits")
    if not isinstance(pepper, str) or len(pepper) < 32 or pepper.startswith("CHANGE_ME"):
        raise ValueError("ADMIN_PIN_PEPPER must have at least 32 characters")
    path = path or admin_db_path()
    salt = token_bytes(32) if pin is not None else None
    verifier = _verifier(pin, pepper, salt) if salt is not None else None
    with closing(_connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _security_row(db)
        current = (row["pin_verifier"] is not None, row["pin_version"])
        if expected is not None and expected != current:
            raise SecurityChanged("Manager security state changed; sign in or reload")
        db.execute("UPDATE security SET pin_salt=?,pin_verifier=?,pin_version=pin_version+1,"
                   "login_failures=0,locked_until=NULL WHERE id=1",
                   (salt.hex() if salt is not None else None, verifier))
        db.execute("INSERT INTO security_events(occurred_at,action) VALUES(?,?)",
                   (_now(), "pin_removed" if pin is None else "pin_changed" if current[0] else "pin_set"))


def main() -> None:
    pepper = os.environ.get("ADMIN_PIN_PEPPER", "")
    first = getpass("New six-digit Admin PIN: ")
    second = getpass("Repeat PIN: ")
    if first != second:
        raise SystemExit("PIN entries differ")
    set_pin(first, pepper)
    print("Manager PIN updated; previous Manager sessions are invalid")


if __name__ == "__main__":
    main()
