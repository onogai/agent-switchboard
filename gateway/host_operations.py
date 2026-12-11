"""Trusted MCP Host request journal.

Internal persistence only. Manager must authenticate a current PIN session and
CSRF (or use the trusted local CLI) before invoking decide_request(). Never expose it
as a control MCP tool. Registry's deployment marker, not this journal, decides
whether a cutover committed.
"""
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import uuid


class OperationError(ValueError):
    pass


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9]{0,31}", value):
        raise OperationError("Invalid MCP Host identity")
    return value


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(snapshot):
    return hashlib.sha256(snapshot.encode()).hexdigest()


class OperationStore:
    """One durable queue shared by trusted UI, CLI and agent request producers."""

    def __init__(self, path):
        self.path = Path(path)

    def provision(self):
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(self.connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE runtime (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1))
                );
                INSERT INTO runtime VALUES(1,0);
                CREATE TABLE recipes (
                    id TEXT PRIMARY KEY, recipe TEXT NOT NULL
                );
                CREATE TABLE installations (
                    id TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL DEFAULT 0,
                    installed INTEGER NOT NULL DEFAULT 0 CHECK(installed IN (0,1)),
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1))
                );
                CREATE TABLE operations (
                    id TEXT PRIMARY KEY,
                    target TEXT NOT NULL REFERENCES installations(id),
                    action TEXT NOT NULL CHECK(action IN ('install','update','uninstall')),
                    expected_revision INTEGER NOT NULL,
                    snapshot TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('pending','approved','rejected','running','deferred','succeeded','failed','cancelled')),
                    phase TEXT NOT NULL,
                    decided_by TEXT,
                    outcome TEXT
                );
                CREATE UNIQUE INDEX host_one_running ON operations(status) WHERE status='running';
                CREATE TABLE lifecycle_requests (
                    id TEXT PRIMARY KEY,
                    action TEXT NOT NULL CHECK(action IN ('enable','disable','start','stop','restart')),
                    target TEXT REFERENCES installations(id),
                    status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
                    outcome TEXT,
                    CHECK((target IS NULL) = (action IN ('enable','disable')))
                );
                CREATE UNIQUE INDEX host_one_lifecycle ON lifecycle_requests(status) WHERE status='running';
            """)

    @classmethod
    def for_registry(cls, registry):
        return cls(registry.path.with_name("host-operations.sqlite3"))

    def validate(self):
        with closing(self.connect()) as db:
            if [tuple(row) for row in db.execute("PRAGMA quick_check")] != [("ok",)]:
                raise OperationError("Host operation database integrity check failed")
            row = db.execute("SELECT id,enabled FROM runtime WHERE id=1").fetchone()
            if row is None or row["enabled"] not in (0, 1):
                raise OperationError("Invalid Host runtime intent")
            db.execute("SELECT id,recipe FROM recipes LIMIT 0")
            db.execute("SELECT id,revision,installed,enabled FROM installations LIMIT 0")
            db.execute("SELECT id,target,action,expected_revision,snapshot,digest,status,phase,"
                       "decided_by,outcome FROM operations LIMIT 0")
            db.execute("SELECT id,action,target,status,outcome FROM lifecycle_requests LIMIT 0")

    @contextmanager
    def worker_lock(self):
        # Lifetime lock, not held by request producers. Only a Gateway worker
        # can recover interrupted operations; a second cannot recover live work.
        fd = os.open(self.path.with_name("host-worker.lock"),
                     os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def connect(self):
        info = self.path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise OperationError("Host operation database must be owner-private (0600)")
        db = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @contextmanager
    def write(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def require_removable_source(db, target):
        """Check under the journal writer lock held through Registry removal."""
        installed = db.execute("SELECT installed FROM installations WHERE id=?", (target,)).fetchone()
        if installed is not None and installed["installed"]:
            raise OperationError("Host installation still exists; uninstall the installation")
        for op in db.execute("SELECT * FROM operations WHERE target=? AND status IN "
                             "('pending','approved','running','deferred')", (target,)):
            if op["status"] in ("running", "deferred") or OperationStore._request_is_current(db, op):
                raise OperationError("Host operation is unfinished; finish or reject it before removing")
        if db.execute("SELECT 1 FROM lifecycle_requests WHERE "
                      "(target=? AND status IN ('queued','running')) OR "
                      "(target IS NULL AND status='running')", (target,)).fetchone():
            raise OperationError("Host lifecycle transition is unfinished; retry after it completes")

    def put_recipe(self, recipe_id, recipe, *, create_only=False):
        """Store a recipe; full recipe validation is required by the service."""
        _id(recipe_id)
        if not isinstance(recipe, dict):
            raise OperationError("Recipe must be a JSON object")
        with self.write() as db:
            if create_only:
                inserted = db.execute("INSERT OR IGNORE INTO recipes VALUES(?,?)", (recipe_id, _json(recipe)))
                if not inserted.rowcount:
                    raise OperationError("Recipe already exists; choose Edit to replace it")
            else:
                db.execute("INSERT INTO recipes VALUES(?,?) ON CONFLICT(id) DO UPDATE SET recipe=excluded.recipe",
                           (recipe_id, _json(recipe)))

    def delete_recipe(self, recipe_id):
        with self.write() as db:
            db.execute("DELETE FROM recipes WHERE id=?", (_id(recipe_id),))

    def recipes(self):
        with closing(self.connect()) as db:
            return {r["id"]: json.loads(r["recipe"]) for r in db.execute("SELECT * FROM recipes ORDER BY id")}

    @staticmethod
    def _runtime_activation_requested(db):
        return bool(db.execute("SELECT enabled FROM runtime WHERE id=1").fetchone()[0])

    @staticmethod
    def _runtime_accepting_requests(db):
        return OperationStore._runtime_activation_requested(db) and not db.execute(
            "SELECT 1 FROM lifecycle_requests WHERE target IS NULL AND status IN ('queued','running')"
        ).fetchone()

    _LIFECYCLE_TARGETS = ("SELECT i.*, (SELECT o.id FROM operations o WHERE o.target=i.id "
                          "AND o.status='deferred' AND o.action IN ('install','update')) AS deferred_operation "
                          "FROM installations i")

    @classmethod
    def _lifecycle_target(cls, db, target):
        return db.execute(cls._LIFECYCLE_TARGETS + " WHERE i.id=?", (_id(target),)).fetchone()

    def lifecycle_target(self, target):
        with closing(self.connect()) as db:
            row = self._lifecycle_target(db, target)
            if row is None:
                raise OperationError("Unknown Host installation")
            return dict(row)

    def queue_lifecycle(self, action, target=None):
        """Submit intent to the single Gateway worker; never call the backend here."""
        if action not in ("enable", "disable", "start", "stop", "restart"):
            raise OperationError("Unknown lifecycle action")
        if (target is None) != (action in ("enable", "disable")):
            raise OperationError("Global actions have no installation target")
        with self.write() as db:
            if target is not None:
                row = self._lifecycle_target(db, target)
                if row is None or not (row["installed"] or (action in ("start", "stop") and row["deferred_operation"])):
                    raise OperationError("No committed installation or eligible deferred candidate")
                if action == "restart" and (not row["enabled"] or not self._runtime_accepting_requests(db)):
                    raise OperationError("Restart requires an enabled installation and active runtime intent")
            existing = db.execute(
                "SELECT * FROM lifecycle_requests WHERE target IS ? AND status IN ('queued','running') "
                "ORDER BY rowid DESC", (target,)).fetchall()
            if existing and existing[0]["action"] == action:
                return dict(existing[0])
            if action == "disable":
                # Disable takes priority, including over a queued enable.
                db.execute("UPDATE lifecycle_requests SET status='cancelled',outcome='Superseded by disable' "
                           "WHERE action='enable' AND status='queued'")
            elif existing:
                raise OperationError("A lifecycle transition is already pending for this target")
            request_id = uuid.uuid4().hex
            db.execute("INSERT INTO lifecycle_requests(id,action,target,status) VALUES(?,?,?,'queued')",
                       (request_id, action, target))
            return dict(db.execute("SELECT * FROM lifecycle_requests WHERE id=?", (request_id,)).fetchone())

    def claim_lifecycle(self, actions=None):
        """Only the Gateway worker calls this, including during preparation."""
        with self.write() as db:
            running = db.execute("SELECT 1 FROM lifecycle_requests WHERE status='running'").fetchone()
            if running:
                return None
            query = "SELECT * FROM lifecycle_requests WHERE status='queued'"
            parameters = []
            if actions is not None:
                query += " AND action IN (" + ",".join("?" for _ in actions) + ")"
                parameters.extend(actions)
            row = db.execute(query + " ORDER BY action!='disable',rowid LIMIT 1", parameters).fetchone()
            if row is None:
                return None
            db.execute("UPDATE lifecycle_requests SET status='running' WHERE id=?", (row["id"],))
            return {**dict(row), "status": "running"}

    def disable_pending(self):
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM lifecycle_requests WHERE action='disable' AND status='queued'").fetchone() is not None

    def interrupted_lifecycle(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM lifecycle_requests WHERE status='running'").fetchone()
            return dict(row) if row is not None else None

    def finish_lifecycle(self, request_id, *, succeeded, outcome):
        with self.write() as db:
            changed = db.execute("UPDATE lifecycle_requests SET status=?,outcome=? WHERE id=? AND status='running'",
                                 ("succeeded" if succeeded else "failed", outcome, request_id)).rowcount
            if changed != 1:
                raise OperationError("Lifecycle request is not running")

    def lifecycle_requests(self, limit=30):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM lifecycle_requests ORDER BY rowid DESC LIMIT ?", (limit,))]

    def set_runtime_intent(self, enabled):
        if type(enabled) is not bool:
            raise OperationError("Expected boolean activation intent")
        with self.write() as db:
            if enabled and not self._runtime_activation_requested(db) and db.execute(
                    "SELECT 1 FROM operations WHERE status='running'").fetchone():
                raise OperationError("Wait for interrupted work to finish before enabling")
            db.execute("UPDATE runtime SET enabled=? WHERE id=1", (enabled,))
            if not enabled:
                # A queued approval is not permission to resume after re-enable.
                db.execute("UPDATE operations SET status='cancelled',phase='finished',"
                           "outcome='Runtime disabled before execution' "
                           "WHERE status='approved' AND action IN ('install','update')")

    def runtime_activation_requested(self):
        with closing(self.connect()) as db:
            return self._runtime_activation_requested(db)

    @staticmethod
    def _operation_row(db, operation_id):
        row = db.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone()
        if row is None:
            raise OperationError("Unknown Host operation")
        return row

    @staticmethod
    def _serialize_operation(row):
        return {**dict(row), "snapshot": json.loads(row["snapshot"])}

    def get_operation(self, operation_id, *, decision_state=False):
        with closing(self.connect()) as db:
            row = self._operation_row(db, operation_id)
            return self._operation_with_decision_state(db, row) if decision_state else self._serialize_operation(row)

    def create_request(self, action, target, recipe_id=None, *, plan_builder=None):
        """Reserve a stable logical ID and snapshot the exact requested recipe.

        The trusted management service supplies plan_builder to reserve the exact
        Registry endpoint and bind the rendered plan into the same snapshot.
        """
        _id(target)
        if action not in ("install", "update", "uninstall"):
            raise OperationError("Unsupported Host operation")
        with self.write() as db:
            if action != "uninstall" and not self._runtime_accepting_requests(db):
                raise OperationError("Host runtime is passive or disabling")
            db.execute("INSERT OR IGNORE INTO installations(id) VALUES(?)", (target,))
            installation = db.execute("SELECT * FROM installations WHERE id=?", (target,)).fetchone()
            if db.execute("SELECT 1 FROM operations WHERE target=? AND status='deferred'", (target,)).fetchone():
                raise OperationError("A staged operation is awaiting activation")
            if bool(installation["installed"]) != (action != "install"):
                raise OperationError("Operation does not match installation state")
            if action == "install":
                db.execute("UPDATE installations SET enabled=1 WHERE id=?", (target,))
            recipe = None
            if action != "uninstall":
                row = db.execute("SELECT recipe FROM recipes WHERE id=?", (_id(recipe_id),)).fetchone()
                if row is None:
                    raise OperationError("Unknown recipe")
                recipe = json.loads(row["recipe"])
                recipe["id"] = target
            operation_id = uuid.uuid4().hex
            snapshot = {"action": action, "target": target,
                        "expected_revision": installation["revision"], "recipe": recipe}
            if recipe is not None:
                snapshot["recipe_id"] = recipe_id
            if plan_builder is not None:
                snapshot["plan"] = plan_builder(action, target, operation_id, recipe)
            snapshot = _json(snapshot)
            db.execute("INSERT INTO operations(id,target,action,expected_revision,snapshot,digest,status,phase)"
                       " VALUES(?,?,?,?,?,?,'pending','approval')",
                       (operation_id, target, action, installation["revision"], snapshot, _digest(snapshot)))
            return self._serialize_operation(self._operation_row(db, operation_id))

    @staticmethod
    def _request_is_current(db, row):
        installation = db.execute("SELECT * FROM installations WHERE id=?", (row["target"],)).fetchone()
        return (installation is not None and installation["revision"] == row["expected_revision"]
                and bool(installation["installed"]) == (row["action"] != "install")
                and _digest(row["snapshot"]) == row["digest"])

    def decide_request(self, operation_id, digest, *, approve, actor, require_plan=False):
        """Internal trusted human authorization, never an agent-callable method."""
        if type(approve) is not bool or actor not in ("manager-pin", "local-operator"):
            raise OperationError("Human authorization required")
        with self.write() as db:
            row = self._operation_row(db, operation_id)
            if row["status"] != "pending" or row["digest"] != digest or not self._request_is_current(db, row):
                raise OperationError("Stale or already decided Host operation")
            if require_plan and not isinstance(json.loads(row["snapshot"]).get("plan"), dict):
                raise OperationError("Request has no trusted rendered plan; prepare a new request")
            if approve and row["action"] != "uninstall" and not self._runtime_accepting_requests(db):
                raise OperationError("Host runtime is passive or disabling")
            db.execute("UPDATE operations SET status=?,phase=?,decided_by=? WHERE id=?",
                       ("approved" if approve else "rejected", "queued" if approve else "finished",
                        actor, operation_id))
            return self._serialize_operation(self._operation_row(db, operation_id))

    def _operation_with_decision_state(self, db, row):
        op = self._serialize_operation(row)
        if row["status"] == "pending":
            op["decision_current"] = self._request_is_current(db, row)
        return op

    def list_operations(self, limit=100, *, decision_state=False):
        if type(limit) is not int or not 1 <= limit <= 200:
            raise OperationError("Expected operation limit between 1 and 200")
        with closing(self.connect()) as db:
            return [self._operation_with_decision_state(db, row) if decision_state else self._serialize_operation(row)
                    for row in db.execute(
                "SELECT * FROM operations ORDER BY rowid DESC LIMIT ?", (limit,))]

    def list_installations(self):
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(self._LIFECYCLE_TARGETS + " ORDER BY i.id")]

    def running_operation(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM operations WHERE status='running'").fetchone()
            return self._serialize_operation(row) if row is not None else None

    def claim_approved_request(self):
        """Atomically reserve one execution. Interrupted work is not replayed."""
        with self.write() as db:
            if db.execute("SELECT 1 FROM operations WHERE status='running'").fetchone() or db.execute(
                    "SELECT 1 FROM lifecycle_requests WHERE status IN ('queued','running')").fetchone():
                return None
            for row in db.execute("SELECT * FROM operations o WHERE status='approved' AND NOT EXISTS "
                                  "(SELECT 1 FROM operations d WHERE d.target=o.target AND d.status='deferred') "
                                  "ORDER BY rowid").fetchall():
                if not self._request_is_current(db, row) or (row["action"] != "uninstall" and not self._runtime_activation_requested(db)):
                    db.execute("UPDATE operations SET status='cancelled',phase='finished',"
                               "outcome='Stale request or runtime disabled' WHERE id=?", (row["id"],))
                    continue
                db.execute("UPDATE operations SET status='running',phase='claimed' WHERE id=?", (row["id"],))
                return self._serialize_operation(self._operation_row(db, row["id"]))
            return None

    def installation_record(self, target):
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM installations WHERE id=?", (_id(target),)).fetchone()
            if row is None:
                raise OperationError("Unknown Host installation")
            return dict(row)

    def set_installation_enabled(self, target, enabled):
        if type(enabled) is not bool:
            raise OperationError("Expected boolean activation intent")
        with self.write() as db:
            if db.execute("UPDATE installations SET enabled=? WHERE id=?", (enabled, _id(target))).rowcount != 1:
                raise OperationError("Unknown Host installation")

    def defer_prepared_request(self, operation_id):
        """A fully prepared candidate awaits explicit individual activation."""
        with self.write() as db:
            row = self._operation_row(db, operation_id)
            if row["status"] != "running" or row["phase"] != "prepared" or row["action"] == "uninstall":
                raise OperationError("Only a prepared deployment can be deferred")
            db.execute("UPDATE operations SET status='deferred',phase='awaiting_activation' WHERE id=?",
                       (operation_id,))

    def claim_deferred_request(self, target):
        """Resume preparation-free cutover on the same serialized worker."""
        with self.write() as db:
            if not self._runtime_activation_requested(db):
                raise OperationError("Host runtime is passive or disabling")
            if db.execute("SELECT 1 FROM operations WHERE status='running'").fetchone():
                raise OperationError("Host operation worker is busy")
            row = db.execute("SELECT * FROM operations WHERE target=? AND status='deferred'",
                             (_id(target),)).fetchone()
            if row is None:
                return None
            if not self._request_is_current(db, row):
                raise OperationError("Deferred Host operation is stale")
            db.execute("UPDATE installations SET enabled=1 WHERE id=?", (target,))
            db.execute("UPDATE operations SET status='running',phase='prepared' WHERE id=?", (row["id"],))
            return self._serialize_operation(self._operation_row(db, row["id"]))

    def set_operation_phase(self, operation_id, phase):
        with self.write() as db:
            row = self._operation_row(db, operation_id)
            if row["status"] != "running":
                raise OperationError("Operation is not running")
            db.execute("UPDATE operations SET phase=? WHERE id=?", (phase, operation_id))

    def record_outcome(self, operation_id, *, committed, outcome):
        """Catch up after authoritative Registry commit or verified rollback.

        The trusted executor must derive committed from Registry's durable
        marker during recovery. Never infer it from the operation phase.
        """
        if type(committed) is not bool:
            raise OperationError("Expected verified deployment outcome")
        status = "succeeded" if committed else "failed"
        with self.write() as db:
            row = self._operation_row(db, operation_id)
            if row["status"] == status:
                return self._serialize_operation(row)
            if row["status"] != "running" or not self._request_is_current(db, row):
                raise OperationError("Operation is stale or not running")
            if committed:
                db.execute("UPDATE installations SET revision=revision+1,installed=?,"
                           "enabled=CASE WHEN ?='uninstall' THEN 1 ELSE enabled END WHERE id=?",
                           (row["action"] != "uninstall", row["action"], row["target"]))
            db.execute("UPDATE operations SET status=?,phase='finished',outcome=? WHERE id=?",
                       (status, outcome, operation_id))
            return self._serialize_operation(self._operation_row(db, operation_id))
