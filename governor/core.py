"""Deterministic resource arbitration for explicitly supplied synthetic sessions.

One SQLite transaction owns all fixture capacity accounting. No subprocess,
network, provider, process discovery, worktree mutation, or runtime authorization
is implemented. A reservation is an accounting record, not permission to launch.
Use Governor.create(path) explicitly, then Governor(path) to reopen. Reopening a
missing/corrupt file fails closed; a database is not independent physical proof.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3


class GovernorError(ValueError):
    """Invalid, inconsistent or conflicting fixture input."""


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}\Z", re.ASCII)
_MAX_HOSTS = 128
_MAX_REQUESTS = 10_000
_MAX_EVENTS = 50_000
_MAX_MIB = 2**31 - 1
_MAX_SEQ = 2**53 - 1
_SCHEMA = "workspace-governor.status.v1"
_APP_ID = 0x47564E52
_ACTIVE = ("pending", "reserved", "running")
_HELD = ("reserved", "running")
_STATES = ("pending", "reserved", "running", "completed", "released", "blocked")
_REASONS = ("queued", "capacity_exceeded", "fixture_reserved", "fixture_running", "fixture_completed",
            "fixture_released", "reconciliation_required")


def _id(v: str) -> str:
    if type(v) is not str or not _ID.fullmatch(v):
        raise GovernorError("invalid canonical identifier")
    return v


def _integer(v: int, low: int, high: int) -> int:
    if type(v) is not int or not low <= v <= high:
        raise GovernorError("invalid bounded integer")
    return v


def _enum(v: str, allowed: tuple[str, ...]) -> str:
    if type(v) is not str or v not in allowed:
        raise GovernorError("invalid enum value")
    return v


def _json(v) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _digest(v) -> str:
    return hashlib.sha256(_json(v).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Host:
    host_id: str
    capacity_mib: int
    slots: int
    startup_slots: int
    max_interactive_streak: int = 3

    def __post_init__(self):
        _id(self.host_id)
        _integer(self.capacity_mib, 1, _MAX_MIB)
        _integer(self.slots, 1, 1024)
        _integer(self.startup_slots, 1, self.slots)
        _integer(self.max_interactive_streak, 1, 32)


@dataclass(frozen=True)
class Session:
    host_id: str
    repo_id: str
    workspace_id: str
    session_id: str
    provider: str
    request_id: str
    memory_mib: int
    priority: str = "background"

    def __post_init__(self):
        for value in (self.host_id, self.repo_id, self.workspace_id, self.session_id, self.provider, self.request_id):
            _id(value)
        _integer(self.memory_mib, 1, _MAX_MIB)
        _enum(self.priority, ("interactive", "background"))


@dataclass(frozen=True)
class Admission:
    host_id: str
    request_id: str | None
    reservation_id: str | None
    decision: str
    reason: str
    sequence: int
    mode: str = "offline_fixture"
    live_ready: bool = False
    authorized: bool = False

    def __post_init__(self):
        _id(self.host_id)
        _integer(self.sequence, 1, _MAX_SEQ)
        if self.mode != "offline_fixture" or self.live_ready is not False or self.authorized is not False:
            raise GovernorError("admission result is not an offline fixture")
        _enum(self.decision, ("reserved", "wait", "empty"))
        if self.decision == "reserved":
            _id(self.request_id); _id(self.reservation_id)
            if self.reason != "fixture_reserved":
                raise GovernorError("invalid reservation reason")
        elif self.decision == "wait":
            _id(self.request_id)
            if self.reservation_id is not None or self.reason not in ("fairness_wait", "capacity_wait", "slot_wait", "startup_wait"):
                raise GovernorError("invalid wait result")
        elif self.request_id is not None or self.reservation_id is not None or self.reason != "no_pending":
            raise GovernorError("invalid empty result")


_DDL = """
CREATE TABLE meta(id INTEGER PRIMARY KEY CHECK(id=1), sequence INTEGER NOT NULL CHECK(sequence >= 0),
                  mode TEXT NOT NULL CHECK(mode='offline_fixture'));
INSERT INTO meta VALUES(1,0,'offline_fixture');
CREATE TABLE hosts(host_id TEXT PRIMARY KEY NOT NULL, capacity_mib INTEGER NOT NULL CHECK(capacity_mib>0),
 slots INTEGER NOT NULL CHECK(slots>0), startup_slots INTEGER NOT NULL CHECK(startup_slots>0 AND startup_slots<=slots),
 max_interactive_streak INTEGER NOT NULL CHECK(max_interactive_streak>0),
 interactive_streak INTEGER NOT NULL DEFAULT 0 CHECK(interactive_streak>=0 AND interactive_streak<=max_interactive_streak));
CREATE TABLE bindings(host_id TEXT NOT NULL REFERENCES hosts(host_id), workspace_id TEXT NOT NULL,
 session_id TEXT NOT NULL, repo_id TEXT NOT NULL, provider TEXT NOT NULL,
 PRIMARY KEY(host_id, workspace_id, session_id));
CREATE TABLE requests(request_id TEXT PRIMARY KEY NOT NULL, host_id TEXT NOT NULL,
 workspace_id TEXT NOT NULL, session_id TEXT NOT NULL, repo_id TEXT NOT NULL, provider TEXT NOT NULL,
 memory_mib INTEGER NOT NULL CHECK(memory_mib>0), priority TEXT NOT NULL CHECK(priority IN ('interactive','background')),
 state TEXT NOT NULL CHECK(state IN ('pending','reserved','running','completed','released','blocked')),
 enqueue_seq INTEGER NOT NULL UNIQUE CHECK(enqueue_seq>0), reservation_id TEXT UNIQUE, reason TEXT NOT NULL,
 FOREIGN KEY(host_id,workspace_id,session_id) REFERENCES bindings(host_id,workspace_id,session_id));
CREATE UNIQUE INDEX active_scope ON requests(host_id,workspace_id,session_id) WHERE state IN ('pending','reserved','running');
CREATE INDEX queue_order ON requests(host_id,state,priority,enqueue_seq);
CREATE TABLE events(event_id TEXT PRIMARY KEY NOT NULL, request_digest TEXT NOT NULL,
 sequence INTEGER NOT NULL UNIQUE CHECK(sequence>0), result TEXT NOT NULL);
"""
def _schema_rows(db):
    return tuple(tuple(r) for r in db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"))


def _expected_schema():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(_DDL)
        return _schema_rows(db)


_EXPECTED_SCHEMA = _expected_schema()
_REQUEST_FIELDS = ("host_id", "repo_id", "workspace_id", "session_id", "provider", "request_id", "memory_mib", "priority")
_HOST_FIELDS = ("host_id", "capacity_mib", "slots", "startup_slots", "max_interactive_streak")


class Governor:
    """Persistent fixture-only queue. Each connection belongs to one thread.

    register_host(Host): immutable capacity configuration, exact replay safe.
    enqueue(Session): exact request ID replay safe; never overlaps active scope.
    admit(host_id,event_id): reserve one selected pending request or record wait.
    start(request_id,reservation_id,event_id): synthetic start acknowledgement.
    hold(request_id,reservation_id,event_id): uncertainty; capacity stays held.
    settle(...,receipt=...): exact fixture cessation evidence, not OS proof.
    snapshot(): consistent read-only status view. No actual worker action.

    Reusing event_id with identical inputs returns the original historical
    result, not a new authorization. Different inputs under the same ID fail.
    """

    @classmethod
    def create(cls, path: str | Path) -> Governor:
        """Create a new private fixture store; never overwrite an existing file."""
        p = Path(path).absolute()
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except OSError as e:
            raise GovernorError("new store creation failed") from e
        os.close(fd)
        # Preserve a partially initialized file on error; never silently reset.
        try:
            with closing(sqlite3.connect(p.as_uri() + "?mode=rw", uri=True, isolation_level=None)) as db:
                db.executescript("BEGIN IMMEDIATE; " + _DDL + f"PRAGMA application_id={_APP_ID}; PRAGMA user_version=1; COMMIT;")
        except sqlite3.Error as e:
            raise GovernorError("store initialization incomplete; inspect before recovery") from e
        return cls(p)

    def __init__(self, path: str | Path, *, read_only: bool = False):
        p = Path(path).absolute()
        if type(read_only) is not bool:
            raise GovernorError("read_only must be boolean")
        self._read_only = read_only
        self._db = None
        try:
            if not p.is_file() or p.is_symlink():
                raise GovernorError("existing fixture store required")
            self._db = sqlite3.connect(p.as_uri() + ("?mode=ro" if read_only else "?mode=rw"), uri=True,
                                       isolation_level=None, timeout=5)
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA foreign_keys=ON")
            self._validate()
        except (sqlite3.Error, OSError, GovernorError) as e:
            if self._db is not None:
                self._db.close()
            if isinstance(e, GovernorError):
                raise
            raise GovernorError("invalid or unavailable existing fixture store") from e

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._db is not None:
            self._db.close()
            self._db = None

    @contextmanager
    def _transaction(self, write: bool = False):
        if self._db is None:
            raise GovernorError("store is closed")
        if write and self._read_only:
            raise GovernorError("read-only fixture store")
        try:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        except sqlite3.Error as e:
            raise GovernorError("fixture transaction failed") from e

    def _validate(self):
        with self._transaction() as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != _APP_ID or db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise GovernorError("unsupported fixture store")
            if _schema_rows(db) != _EXPECTED_SCHEMA or db.execute("PRAGMA quick_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise GovernorError("invalid fixture store structure")
            meta = db.execute("SELECT sequence,mode FROM meta WHERE id=1").fetchone()
            if meta is None or meta["mode"] != "offline_fixture":
                raise GovernorError("invalid fixture metadata")
            _integer(meta["sequence"], 0, _MAX_SEQ)
            for name, cap in (("hosts", _MAX_HOSTS), ("bindings", _MAX_REQUESTS), ("requests", _MAX_REQUESTS), ("events", _MAX_EVENTS)):
                if db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] > cap:
                    raise GovernorError("fixture store exceeds capacity bounds")
            self._validate_rows(db)

    def _validate_rows(self, db):
        # Validate persisted scope, bounds, and reservation totals on reopen.
        rows = db.execute("SELECT * FROM hosts").fetchall()
        for r in rows:
            host = Host(**{k:r[k] for k in _HOST_FIELDS})
            _integer(r["interactive_streak"], 0, host.max_interactive_streak)
            used_mib, used_slots, starting = self._usage(db, host.host_id)
            if used_mib > host.capacity_mib or used_slots > host.slots or starting > host.startup_slots:
                raise GovernorError("persisted reservation exceeds configured host capacity")
        seq = self._sequence(db)
        for b in db.execute("SELECT * FROM bindings"):
            for v in b:
                _id(v)
        for r in db.execute("SELECT * FROM requests"):
            Session(**{k:r[k] for k in _REQUEST_FIELDS})
            _enum(r["state"], _STATES)
            _enum(r["reason"], _REASONS)
            _integer(r["enqueue_seq"], 1, seq)
            reasons = {"pending":("queued",),"blocked":("capacity_exceeded",),
                       "reserved":("fixture_reserved","reconciliation_required"),
                       "running":("fixture_running","reconciliation_required"),
                       "completed":("fixture_completed",),"released":("fixture_released",)}
            if r["reason"] not in reasons[r["state"]]:
                raise GovernorError("persisted request state/reason mismatch")
            capacity = self._host(db,r["host_id"])["capacity_mib"]
            if (r["state"] == "blocked") != (r["memory_mib"] > capacity):
                raise GovernorError("persisted demand/capacity mismatch")
            has_reservation = r["state"] in ("reserved", "running", "completed", "released")
            if has_reservation:
                _id(r["reservation_id"])
            elif r["reservation_id"] is not None:
                raise GovernorError("unexpected reservation")
            b = db.execute("SELECT repo_id,provider FROM bindings WHERE host_id=? AND workspace_id=? AND session_id=?", (r["host_id"],r["workspace_id"],r["session_id"])).fetchone()
            if b is None or (b["repo_id"],b["provider"]) != (r["repo_id"],r["provider"]):
                raise GovernorError("persisted binding mismatch")
        # Reject duplicate active identities even if the index was tampered with.
        if db.execute("SELECT 1 FROM requests WHERE state IN ('pending','reserved','running') GROUP BY host_id,workspace_id,session_id HAVING count(*)>1 LIMIT 1").fetchone():
            raise GovernorError("duplicate active scope")

    @staticmethod
    def _sequence(db):
        return db.execute("SELECT sequence FROM meta WHERE id=1").fetchone()[0]

    def _bump(self, db):
        seq = self._sequence(db)
        _integer(seq, 0, _MAX_SEQ-1)
        db.execute("UPDATE meta SET sequence=? WHERE id=1", (seq+1,))
        return seq+1

    @staticmethod
    def _host(db, host_id):
        row = db.execute("SELECT * FROM hosts WHERE host_id=?", (_id(host_id),)).fetchone()
        if row is None:
            raise GovernorError("unknown explicitly managed host")
        return row

    @staticmethod
    def _request(db, request_id):
        row = db.execute("SELECT * FROM requests WHERE request_id=?", (_id(request_id),)).fetchone()
        if row is None:
            raise GovernorError("unknown explicitly managed request")
        return row

    @staticmethod
    def _usage(db, host_id):
        row = db.execute("SELECT coalesce(sum(memory_mib),0), count(*), coalesce(sum(state='reserved'),0) FROM requests WHERE host_id=? AND state IN ('reserved','running')", (host_id,)).fetchone()
        return tuple(row)

    @staticmethod
    def _public_row(row):
        return {k: row[k] for k in (*_REQUEST_FIELDS, "state", "enqueue_seq", "reservation_id", "reason")}

    def register_host(self, host: Host) -> dict:
        if type(host) is not Host:
            raise GovernorError("explicit Host required")
        with self._transaction(True) as db:
            row = db.execute("SELECT * FROM hosts WHERE host_id=?", (host.host_id,)).fetchone()
            if row:
                if any(row[k] != getattr(host,k) for k in _HOST_FIELDS):
                    raise GovernorError("conflicting existing host capacity")
                return dict(row)
            if db.execute("SELECT count(*) FROM hosts").fetchone()[0] >= _MAX_HOSTS:
                raise GovernorError("host limit reached")
            self._bump(db)
            db.execute("INSERT INTO hosts(host_id,capacity_mib,slots,startup_slots,max_interactive_streak) VALUES(?,?,?,?,?)", tuple(getattr(host,k) for k in _HOST_FIELDS))
            return dict(self._host(db,host.host_id))

    def enqueue(self, session: Session) -> dict:
        if type(session) is not Session:
            raise GovernorError("explicit Session required")
        with self._transaction(True) as db:
            host = self._host(db,session.host_id)
            prior = db.execute("SELECT * FROM requests WHERE request_id=?", (session.request_id,)).fetchone()
            if prior:
                if any(prior[k] != getattr(session,k) for k in _REQUEST_FIELDS):
                    raise GovernorError("request ID already bound to different inputs")
                return self._public_row(prior)
            if db.execute("SELECT count(*) FROM requests").fetchone()[0] >= _MAX_REQUESTS:
                raise GovernorError("request limit reached; no eviction")
            scope = (session.host_id, session.workspace_id, session.session_id)
            binding = db.execute("SELECT repo_id,provider FROM bindings WHERE host_id=? AND workspace_id=? AND session_id=?", scope).fetchone()
            if binding and tuple(binding) != (session.repo_id,session.provider):
                raise GovernorError("existing session scope bound to another repo or provider")
            if db.execute("SELECT 1 FROM requests WHERE host_id=? AND workspace_id=? AND session_id=? AND state IN ('pending','reserved','running')",scope).fetchone():
                raise GovernorError("session already has an active request")
            if binding is None:
                db.execute("INSERT INTO bindings VALUES(?,?,?,?,?)",(*scope,session.repo_id,session.provider))
            seq = self._bump(db)
            state = "blocked" if session.memory_mib > host["capacity_mib"] else "pending"
            reason = "capacity_exceeded" if state == "blocked" else "queued"
            db.execute("INSERT INTO requests(host_id,repo_id,workspace_id,session_id,provider,request_id,memory_mib,priority,state,enqueue_seq,reservation_id,reason) VALUES(?,?,?,?,?,?,?,?,?,?,NULL,?)", (*[getattr(session,k) for k in _REQUEST_FIELDS],state,seq,reason))
            return self._public_row(self._request(db,session.request_id))

    @staticmethod
    def _selection(db, host):
        def first(priority):
            return db.execute("SELECT * FROM requests WHERE host_id=? AND state='pending' AND priority=? ORDER BY enqueue_seq LIMIT 1",(host["host_id"],priority)).fetchone()
        interactive, background = first("interactive"), first("background")
        force_background = background is not None and interactive is not None and host["interactive_streak"] >= host["max_interactive_streak"]
        if force_background:
            return background,True
        if interactive is not None:
            return interactive,False
        return background,False

    def _capacity_reason(self, db, host, request, fairness):
        used_mib, used_slots, starting = self._usage(db, host["host_id"])
        if used_mib + request["memory_mib"] > host["capacity_mib"]:
            return "fairness_wait" if fairness else "capacity_wait"
        if used_slots >= host["slots"]:
            return "fairness_wait" if fairness else "slot_wait"
        if starting >= host["startup_slots"]:
            return "fairness_wait" if fairness else "startup_wait"
        return None

    def _event(self, db, event_id, operation, args):
        _id(event_id)
        digest = _digest([operation,args])
        row = db.execute("SELECT request_digest,result,sequence FROM events WHERE event_id=?",(event_id,)).fetchone()
        if row:
            if row["request_digest"] != digest:
                raise GovernorError("event ID already bound to another operation or inputs")
            try:
                if type(row["result"]) is not str or len(row["result"])>4096:
                    raise GovernorError("invalid event receipt")
                result = json.loads(row["result"])
            except (TypeError,ValueError) as e:
                raise GovernorError("invalid event receipt") from e
            if type(result) is not dict or result.get("sequence") != row["sequence"]:
                raise GovernorError("invalid event receipt sequence")
            _integer(result["sequence"],1,self._sequence(db))
            return digest,result
        if db.execute("SELECT count(*) FROM events").fetchone()[0] >= _MAX_EVENTS:
            raise GovernorError("event history limit reached; no eviction")
        return digest,None

    @staticmethod
    def _record(db,event_id,digest,seq,result):
        db.execute("INSERT INTO events VALUES(?,?,?,?)",(event_id,digest,seq,_json(result)))
        return result

    def admit(self, host_id: str, event_id: str) -> Admission:
        """Atomically choose one host-local head. Wait never dispatches another.

        If an aged background head cannot fit, hold admission on that host until
        capacity becomes available. This prevents small interactive jobs from
        consuming every release. Independent hosts remain runnable.
        """
        _id(host_id)
        with self._transaction(True) as db:
            digest,prior=self._event(db,event_id,"admit",[host_id])
            if prior is not None:
                try:
                    old = Admission(**prior)
                except TypeError as e:
                    raise GovernorError("invalid persisted admission receipt") from e
                if old.host_id != host_id:
                    raise GovernorError("persisted event host mismatch")
                if old.request_id is not None:
                    r = self._request(db,old.request_id)
                    if r["host_id"] != host_id:
                        raise GovernorError("persisted event reservation mismatch")
                    if old.reservation_id is not None:
                        expected = "res-" + _digest([host_id,old.request_id,old.sequence,event_id])[:32]
                        if r["reservation_id"] != old.reservation_id or expected != old.reservation_id:
                            raise GovernorError("persisted admission event binding mismatch")
                return old
            host=self._host(db,host_id)
            seq=self._bump(db)
            target,fairness=self._selection(db,host)
            if target is None:
                out=Admission(host_id,None,None,"empty","no_pending",seq)
            else:
                reason=self._capacity_reason(db,host,target,fairness)
                if reason:
                    out=Admission(host_id,target["request_id"],None,"wait",reason,seq)
                else:
                    reservation="res-" + _digest([host_id,target["request_id"],seq,event_id])[:32]
                    db.execute("UPDATE requests SET state='reserved', reservation_id=?,reason='fixture_reserved' WHERE request_id=?",(reservation,target["request_id"]))
                    streak=0 if target["priority"]=="background" else min(host["max_interactive_streak"],host["interactive_streak"]+1)
                    db.execute("UPDATE hosts SET interactive_streak=? WHERE host_id=?",(streak,host_id))
                    out=Admission(host_id,target["request_id"],reservation,"reserved","fixture_reserved",seq)
            self._record(db,event_id,digest,seq,asdict(out))
            return out

    @staticmethod
    def _receipt(row, seq):
        return {"request_id":row["request_id"],"reservation_id":row["reservation_id"],"state":row["state"], "reason":row["reason"],"sequence":seq,"mode":"offline_fixture","live_ready":False,"authorized":False}

    def _transition(self, operation, request_id, reservation_id, event_id, receipt=None):
        _id(request_id); _id(reservation_id)
        with self._transaction(True) as db:
            digest,prior=self._event(db,event_id,operation,[request_id,reservation_id,receipt])
            if prior is not None:
                expected={"start":("running",),"hold":("reserved","running"),
                          "settle": ("completed",) if receipt=="fixture_completed" else ("released",)}[operation]
                reason={"start":"fixture_running","hold":"reconciliation_required",
                        "settle":"fixture_completed" if receipt=="fixture_completed" else "fixture_released"}[operation]
                if set(prior)!={"request_id","reservation_id","state","reason","sequence","mode","live_ready","authorized"} or prior.get("request_id")!=request_id or prior.get("reservation_id")!=reservation_id or prior.get("state") not in expected or prior.get("reason")!=reason or prior.get("mode")!="offline_fixture" or prior.get("live_ready") is not False or prior.get("authorized") is not False:
                    raise GovernorError("persisted transition receipt mismatch")
                if self._request(db,request_id)["reservation_id"]!=reservation_id:
                    raise GovernorError("persisted transition reservation mismatch")
                return prior
            row=self._request(db,request_id)
            if row["reservation_id"] != reservation_id or row["state"] not in _HELD:
                raise GovernorError("no matching held reservation")
            state=row["state"]
            if operation=="start":
                if state!="reserved" or row["reason"]=="reconciliation_required":
                    raise GovernorError("start acknowledgement not accepted for current state")
                new_state,reason="running","fixture_running"
            elif operation=="hold":
                new_state,reason=state,"reconciliation_required"
            elif operation=="settle":
                # A receipt is fixture input only. No OS termination inference.
                if receipt=="fixture_completed" and state=="running":
                    new_state,reason="completed","fixture_completed"
                elif receipt=="fixture_never_started" and state=="reserved":
                    new_state,reason="released","fixture_released"
                elif receipt=="fixture_stopped":
                    new_state,reason="released","fixture_released"
                else:
                    raise GovernorError("explicit matching fixture settlement receipt required")
            else:
                raise GovernorError("unknown transition")
            seq=self._bump(db)
            db.execute("UPDATE requests SET state=?,reason=? WHERE request_id=?",(new_state,reason,request_id))
            return self._record(db,event_id,digest,seq,self._receipt(self._request(db,request_id),seq))

    def start(self,request_id: str,reservation_id: str,event_id: str) -> dict:
        """Synthetic startup acknowledgment, exactly bound; no live process."""
        return self._transition("start",request_id,reservation_id,event_id)

    def hold(self,request_id: str,reservation_id: str,event_id: str) -> dict:
        """Uncertainty keeps capacity held; later explicit fixture receipt needed."""
        return self._transition("hold",request_id,reservation_id,event_id)

    def settle(self,request_id: str,reservation_id: str,event_id: str,*,receipt: str) -> dict:
        """Release accounting only on matching explicit synthetic receipt."""
        _enum(receipt,("fixture_completed","fixture_stopped","fixture_never_started"))
        return self._transition("settle",request_id,reservation_id,event_id,receipt)

    def snapshot(self) -> dict:
        """Consistent bounded read-only view; pending wait reasons advisory."""
        with self._transaction() as db:
            hosts=[]; waiting={}
            for h in db.execute("SELECT * FROM hosts ORDER BY host_id"):
                used_mib,used_slots,starting=self._usage(db,h["host_id"])
                hosts.append({**dict(h),"reserved_mib":used_mib,"reserved_slots":used_slots,"starting_slots":starting})
                head,fairness=self._selection(db,h)
                if head is not None:
                    waiting[head["request_id"]]=self._capacity_reason(db,h,head,fairness) or "queued"
            sessions=[]
            for r in db.execute("SELECT * FROM requests ORDER BY enqueue_seq"):
                row=self._public_row(r)
                if row["state"]=="pending":
                    row["reason"]=waiting.get(row["request_id"],"queued")
                sessions.append(row)
            return {"schema":_SCHEMA,"mode":"offline_fixture","sequence":self._sequence(db),"hosts":hosts,"sessions":sessions,"live_ready":False,"authorized":False}
