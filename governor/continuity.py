"""Pure, simulated selected-export continuity ledger.

No provider history discovery, filesystem paths, processes, networking, merges,
or authority. All inputs are typed opaque references chosen by the fixture
operator. An exact local chain detects malformed, reordered, conflicting and
missing receipts; a separately supplied inventory digest is needed to detect
truncation/replacement of the entire export. Hashes are integrity checks, not
provider or identity authentication.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import hmac
import json
import re
from threading import RLock

MAX_SESSIONS = 1024
MAX_RECEIPTS = 16384
MAX_PER_SESSION = 2048
MAX_EXPORT_BYTES = 32 * 1024 * 1024
MAX_RECEIPT_BYTES = 8192
MAX_TIME = 2**52 - 1
PROVIDERS = frozenset(("codex", "claude_code", "opencode", "fixture", "unknown"))
SOURCES = frozenset(("selected_export", "operator_fixture"))
STATES = frozenset(("pending", "reserved", "running", "blocked", "completed", "released", "interrupted"))
TERMINAL = frozenset(("completed", "released", "interrupted"))
KINDS = frozenset(("session_open", "state", "heartbeat", "maintenance", "revision",
                   "path_remap", "source_handoff", "next_run"))
TRANSITIONS = {
    "pending": frozenset(("reserved", "running", "blocked", "released", "interrupted")),
    "reserved": frozenset(("running", "blocked", "released", "interrupted")),
    "running": frozenset(("blocked", "completed", "released", "interrupted")),
    "blocked": frozenset(("pending", "reserved", "running", "released", "interrupted")),
    "completed": frozenset(("released",)),
    "released": frozenset(),
    "interrupted": frozenset(("released",)),
}
KINDFIELDS = {
    "session_open": frozenset(),
    "state": frozenset(),
    "heartbeat": frozenset(),
    "maintenance": frozenset(),
    "revision": frozenset(("prior_revision_id",)),
    "path_remap": frozenset(("prior_location_id",)),
    "source_handoff": frozenset(("prior_source_epoch_id",)),
    "next_run": frozenset(("prior_run_id", "prior_request_id", "prior_revision_id")),
}
TYPES = {
    "host_id": "host", "repo_id": "repo", "workspace_id": "workspace",
    "worktree_id": "worktree", "session_id": "session", "request_id": "request",
    "run_id": "run", "revision_id": "revision", "location_id": "location",
    "source_session_id": "source-session", "source_epoch_id": "source-epoch",
    "export_id": "export",
}
TARGET_FIELDS = frozenset(k for k in TYPES if k not in
                          ("location_id", "source_session_id", "source_epoch_id", "export_id")) | {"provider"}
SOURCE_FIELDS = frozenset(("source_type", "source_session_id", "source_epoch_id", "export_id", "source_seq"))
RECEIPT_FIELDS = frozenset(("schema", "simulated", "seq", "previous_sha256", "receipt_sha256",
                            "target", "source", "observed_at", "kind", "state", "location_id", "change"))
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_OPAQUE = re.compile(r"[0-9a-f]{32}\Z")
_CORE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}\Z", re.ASCII)
_SCOPE = ("host_id", "workspace_id", "session_id")
_BOUND = ("repo_id", "worktree_id", "provider")
_CHANGE_FIELDS = {
    "prior_revision_id": "revision_id", "prior_location_id": "location_id",
    "prior_source_epoch_id": "source_epoch_id", "prior_run_id": "run_id",
    "prior_request_id": "request_id",
}


class ContinuityError(ValueError):
    """Stable non-sensitive error code; never embeds raw user/source values."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _fail(code):
    raise ContinuityError(code) from None


def _integer(value, low=0, high=MAX_TIME):
    return type(value) is int and low <= value <= high


def _member(value, choices):
    return type(value) is str and value in choices


def _json(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"),
                          allow_nan=False).encode("ascii")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        _fail("invalid_json")


def _hash(value):
    return sha256(_json(value)).hexdigest()


def _digest(value):
    return type(value) is str and bool(_SHA.fullmatch(value))


def _field_id(field, value):
    prefix = TYPES[field] + ":"
    return type(value) is str and value.startswith(prefix) and bool(
        _OPAQUE.fullmatch(value[len(prefix):]))


def fixture_id(field, number):
    """Generate deterministic typed references from numeric fixture seeds.

    Intended only for invented unit/demo fixtures, never actual path scraping.
    """
    if not _member(field, TYPES) or not _integer(number):
        _fail("invalid_fixture_seed")
    return TYPES[field] + ":" + _hash(("wg-continuity-fixture-v1", field, number))[:32]


class FixtureIdCodec:
    """Explicit core-fixture reference adapter; no lookup or source harvesting.

    Key is owner/test-supplied (same key for stable aliases). Domain separation
    retains exact host/repo/workspace/session/request matching without echoing
    canonical input identifiers; never accept raw paths or free-form source.
    """

    def __init__(self, key):
        if type(key) is not bytes or not 32 <= len(key) <= 64:
            _fail("invalid_fixture_codec")
        self._key = key

    def reference(self, field, reference):
        if (not _member(field, TYPES) or type(reference) is not str or
                not _CORE_ID.fullmatch(reference)):
            _fail("invalid_canonical_reference")
        message = _json(("wg-continuity-reference-v1", field, reference))
        return TYPES[field] + ":" + hmac.new(self._key, message, sha256).hexdigest()[:32]

    def core_target(self, selected_fixture, *, worktree_ref, run_ref, revision_ref):
        """Map explicitly selected core identity, not arbitrary database fields.

        Core snapshot may contain extra values; this interface requires the
        caller to select exactly six known fields. Other context is explicit,
        never inferred from a basename, session title or reservation.
        """
        fields = {"host_id", "repo_id", "workspace_id", "session_id", "request_id", "provider"}
        if (not _exact_keys(selected_fixture, fields) or
                not _member(selected_fixture["provider"], PROVIDERS)):
            _fail("unknown_identity")
        target = {field: self.reference(field, selected_fixture[field])
                  for field in fields if field != "provider"}
        target.update(provider=selected_fixture["provider"],
                      worktree_id=self.reference("worktree_id", worktree_ref),
                      run_id=self.reference("run_id", run_ref),
                      revision_id=self.reference("revision_id", revision_ref))
        return _target(target)


def _exact_keys(value, fields):
    return type(value) is dict and value.keys() == fields


def _target(value):
    if not _exact_keys(value, TARGET_FIELDS):
        _fail("unknown_identity")
    value = dict(value)
    if not _exact_keys(value, TARGET_FIELDS) or not _member(value["provider"], PROVIDERS):
        _fail("unknown_identity")
    if any(not _field_id(k, value[k]) for k in TARGET_FIELDS if k != "provider"):
        _fail("unknown_identity")
    return {k: value[k] for k in sorted(TARGET_FIELDS)}


def _scope(target):
    return tuple(target[k] for k in _SCOPE)


def _source(value):
    if not _exact_keys(value, SOURCE_FIELDS):
        _fail("invalid_provenance")
    value = dict(value)
    if (not _exact_keys(value, SOURCE_FIELDS) or
            not _member(value["source_type"], SOURCES) or
            not _integer(value["source_seq"], 1, MAX_PER_SESSION) or
            any(not _field_id(k, value[k]) for k in
                ("source_session_id", "source_epoch_id", "export_id"))):
        _fail("invalid_provenance")
    return {k: value[k] for k in sorted(SOURCE_FIELDS)}


def _change(value, kind):
    if not _exact_keys(value, KINDFIELDS[kind]):
        _fail("invalid_transition")
    value = dict(value)
    if not _exact_keys(value, KINDFIELDS[kind]):
        _fail("invalid_transition")
    if any(not _field_id(_CHANGE_FIELDS[k], v) for k, v in value.items()):
        _fail("invalid_transition")
    return {k: value[k] for k in sorted(value)}


def _payload_hash(receipt):
    return _hash({k: v for k, v in receipt.items() if k != "receipt_sha256"})


def _normal_receipt(value):
    # Validate bounded, exact scalar fields before serialization. No raw error
    # messages or unknown keys are returned to a caller.
    if not _exact_keys(value, RECEIPT_FIELDS):
        _fail("invalid_receipt_shape")
    value = dict(value)
    if not _exact_keys(value, RECEIPT_FIELDS):
        _fail("invalid_receipt_shape")
    if (type(value["schema"]) is not int or value["schema"] != 1 or
            value["simulated"] is not True):
        _fail("fixture_only")
    if not _integer(value["seq"], 1, MAX_PER_SESSION) or not _integer(value["observed_at"]):
        _fail("invalid_sequence_or_time")
    if value["previous_sha256"] is not None and not _digest(value["previous_sha256"]):
        _fail("invalid_chain")
    if not _digest(value["receipt_sha256"]):
        _fail("invalid_chain")
    if not _member(value["kind"], KINDS) or not _member(value["state"], STATES):
        _fail("invalid_state")
    if not _field_id("location_id", value["location_id"]):
        _fail("unknown_location")
    target, source = _target(value["target"]), _source(value["source"])
    change = _change(value["change"], value["kind"])
    out = dict(value)
    out["target"], out["source"], out["change"] = target, source, change
    if len(_json(out)) > MAX_RECEIPT_BYTES or _payload_hash(out) != out["receipt_sha256"]:
        _fail("corrupt_receipt")
    return out


def make_receipt(*, target, source, seq, previous_sha256, observed_at, kind,
                 state, location_id, change=None):
    """Construct one synthetic receipt; caller chooses exact typed context."""
    out = {"schema": 1, "simulated": True, "target": _target(target), "source": _source(source),
           "seq": seq, "previous_sha256": previous_sha256, "observed_at": observed_at,
           "kind": kind, "state": state, "location_id": location_id,
           "change": {} if change is None else change}
    # Validate first with a dummy digest so hostile shapes never enter a hash.
    out["receipt_sha256"] = "0" * 64
    if not _member(kind, KINDS):
        _fail("invalid_state")
    out["change"] = _change(out["change"], kind)
    if (not _integer(seq, 1, MAX_PER_SESSION) or not _integer(observed_at) or
            not _member(state, STATES) or not _field_id("location_id", location_id) or
            previous_sha256 is not None and not _digest(previous_sha256)):
        _fail("invalid_receipt_fields")
    out["receipt_sha256"] = _payload_hash(out)
    return _normal_receipt(out)


@dataclass(frozen=True)
class ReceiptResult:
    status: str
    receipt_sha256: str
    seq: int
    simulated: bool = True
    action_authorized: bool = False


class _Stream:
    def __init__(self, first):
        self.events = [first]
        self.run_ids = {first["target"]["run_id"]}
        self.request_ids = {first["target"]["request_id"]}
        self.epochs = {first["source"]["source_epoch_id"]}
        self.maintenance_receipts = 0
        self.user_receipts = 0
        self.completed_runs = set()
        self.last_user_receipt_at = None
        self.last_user_receipt_sha256 = None
        self.last_user_source = None
        self._account(first)

    def _account(self, event):
        kind = event["kind"]
        if kind == "maintenance":
            self.maintenance_receipts += 1
        elif kind in ("state", "heartbeat"):
            self.user_receipts += 1
            self.last_user_receipt_at = event["observed_at"]
            self.last_user_receipt_sha256 = event["receipt_sha256"]
            self.last_user_source = dict(event["source"])
            if kind == "state" and event["state"] == "completed":
                self.completed_runs.add(event["target"]["run_id"])
        elif kind in ("next_run", "revision", "source_handoff", "path_remap"):
            # Old user activity does not prove recency of a changed target,
            # location, or observation epoch. Require a new user receipt.
            self.last_user_receipt_at = None
            self.last_user_receipt_sha256 = None
            self.last_user_source = None

    @property
    def latest(self):
        return self.events[-1]

    def add(self, event):
        self.events.append(event)
        self.run_ids.add(event["target"]["run_id"])
        self.request_ids.add(event["target"]["request_id"])
        self.epochs.add(event["source"]["source_epoch_id"])
        self._account(event)


def _exclude_equal(a, b, except_fields=()):
    return all(a[k] == b[k] for k in a if k not in except_fields)


def _validate_first(event):
    if (event["seq"] != 1 or event["previous_sha256"] is not None or
            event["source"]["source_seq"] != 1):
        _fail("sequence_gap")
    if event["kind"] != "session_open":
        _fail("missing_session_open")
    # A current-state export is a baseline, not proof of earlier completed
    # tasks. Unknown provider remains visibly unverified, never actionable.


def _validate_next(stream, event):
    old = stream.latest
    previous, target = old["target"], event["target"]
    oldsrc, src = old["source"], event["source"]
    kind, change = event["kind"], event["change"]
    if event["seq"] != old["seq"] + 1:
        _fail("sequence_gap")
    if event["previous_sha256"] != old["receipt_sha256"]:
        _fail("chain_fork")
    if event["observed_at"] < old["observed_at"]:
        _fail("stale_observation")
    if any(previous[k] != target[k] for k in _BOUND) or oldsrc["source_session_id"] != src["source_session_id"]:
        _fail("identity_mismatch")
    if kind == "session_open":
        _fail("conflicting_session_open")
    if kind == "source_handoff":
        if (src["source_type"] != "operator_fixture" or
                change["prior_source_epoch_id"] != oldsrc["source_epoch_id"] or
                src["source_epoch_id"] in stream.epochs or src["source_seq"] != 1):
            _fail("source_epoch_conflict")
    else:
        if src["source_epoch_id"] != oldsrc["source_epoch_id"]:
            _fail("source_epoch_conflict")
        if src["source_seq"] != oldsrc["source_seq"] + 1:
            _fail("source_sequence_gap")
    if kind == "path_remap":
        if (src["source_type"] != "operator_fixture" or
                change["prior_location_id"] != old["location_id"] or
                event["location_id"] == old["location_id"]):
            _fail("invalid_path_remap")
    elif event["location_id"] != old["location_id"]:
        _fail("unapproved_location_change")
    if kind == "revision":
        if (change["prior_revision_id"] != previous["revision_id"] or
                target["revision_id"] == previous["revision_id"] or
                not _exclude_equal(previous, target, ("revision_id",))):
            _fail("stale_target")
        if old["state"] in TERMINAL:
            _fail("terminal_state")
    elif kind == "next_run":
        if (old["state"] not in TERMINAL or event["state"] != "pending" or
                change != {"prior_run_id": previous["run_id"], "prior_request_id": previous["request_id"],
                           "prior_revision_id": previous["revision_id"]} or
                target["run_id"] in stream.run_ids or target["request_id"] in stream.request_ids or
                not _exclude_equal(previous, target, ("run_id", "request_id", "revision_id"))):
            _fail("invalid_run_transition")
    elif target != previous:
        _fail("stale_target")
    if kind == "state":
        if event["state"] not in TRANSITIONS[old["state"]]:
            _fail("invalid_state_transition")
    elif kind != "next_run" and event["state"] != old["state"]:
        _fail("invalid_state_transition")
    if kind == "heartbeat" and old["state"] in TERMINAL:
        _fail("terminal_state")


def _pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            _fail("duplicate_json_key")
        result[k] = v
    return result


class ContinuityLedger:
    """Deterministic, append-only in-memory fixture view; no actual authority."""

    def __init__(self):
        self._streams = {}
        self._receipt_count = 0
        self._lock = RLock()

    def append(self, value):
        event = _normal_receipt(value)
        key = _scope(event["target"])
        with self._lock:
            stream = self._streams.get(key)
            if stream is not None and event["seq"] <= len(stream.events):
                existing = stream.events[event["seq"] - 1]
                if existing == event:
                    return ReceiptResult("duplicate", event["receipt_sha256"], event["seq"])
                _fail("conflicting_replay")
            if self._receipt_count >= MAX_RECEIPTS:
                _fail("receipt_capacity")
            if stream is None:
                if len(self._streams) >= MAX_SESSIONS:
                    _fail("session_capacity")
                _validate_first(event)
                stream = _Stream(event)
                self._streams[key] = stream
            else:
                if len(stream.events) >= MAX_PER_SESSION:
                    _fail("receipt_capacity")
                _validate_next(stream, event)
                stream.add(event)
            self._receipt_count += 1
            return ReceiptResult("appended", event["receipt_sha256"], event["seq"])

    def check_target(self, target, *, expected_receipt_sha256=None):
        """No merge/remote actions; exact target and optional exact receipt.

        A current identity alone is not a fresh witness. In particular, a
        revision can legitimately change away and back within a run; a saved
        receipt must still match the latest sequence/hash.
        """
        base = {"simulated": True, "merge_allowed": False, "action_authorized": False}
        if expected_receipt_sha256 is not None and not _digest(expected_receipt_sha256):
            return {**base, "status": "unknown_receipt"}
        try:
            current = _target(target)
        except ContinuityError:
            return {**base, "status": "unknown_identity"}
        with self._lock:
            stream = self._streams.get(_scope(current))
            if stream is None or current["provider"] == "unknown":
                return {**base, "status": "unknown_identity"}
            if stream.latest["target"] != current:
                return {**base, "status": "stale_or_mismatched_target"}
            latest = stream.latest["receipt_sha256"]
            if expected_receipt_sha256 is not None and expected_receipt_sha256 != latest:
                return {**base, "status": "stale_receipt"}
            return {**base, "status": "known_current_fixture", "receipt_sha256": latest,
                    "exact_receipt_matched": expected_receipt_sha256 is not None}

    def _project(self, stream, now, stale_after):
        e = stream.latest
        state = e["state"]
        if e["target"]["provider"] == "unknown":
            liveness = "unknown_identity"
        elif now < e["observed_at"]:
            liveness = "clock_before_receipt"
        elif state == "interrupted":
            liveness = "interrupted_fixture"
        elif state in TERMINAL:
            liveness = "terminal_fixture"
        elif state == "blocked":
            liveness = "blocked_fixture"
        elif state in ("pending", "reserved"):
            liveness = "not_running_fixture"
        elif stream.last_user_receipt_at is None:
            liveness = "unknown_user_receipt"
        elif now - stream.last_user_receipt_at > stale_after:
            liveness = "stale_user_receipt"
        else:
            liveness = "recent_user_receipt"
        return {"target": dict(e["target"]), "location_id": e["location_id"],
                "source": dict(e["source"]), "state": state, "liveness": liveness,
                "latest_receipt_sha256": e["receipt_sha256"], "latest_seq": e["seq"],
                "observed_at": e["observed_at"], "last_user_receipt_at": stream.last_user_receipt_at,
                "last_user_receipt_sha256": stream.last_user_receipt_sha256,
                "last_user_source": None if stream.last_user_source is None else dict(stream.last_user_source),
                "user_receipts": stream.user_receipts, "maintenance_receipts": stream.maintenance_receipts,
                "completed_fixture_runs": len(stream.completed_runs), "simulated": True,
                "identity_verified": False, "merge_allowed": False, "action_authorized": False}

    def snapshot(self, *, now, stale_after=90):
        if not _integer(now) or not _integer(stale_after, 1, 86400):
            _fail("invalid_query_clock")
        with self._lock:
            rows = [self._project(stream, now, stale_after) for _, stream in sorted(self._streams.items())]
            return {"schema": 1, "simulated": True, "sessions": rows, "session_count": len(rows),
                    "receipt_count": self._receipt_count,
                    "user_receipts": sum(row["user_receipts"] for row in rows),
                    "maintenance_receipts": sum(row["maintenance_receipts"] for row in rows),
                    "completed_fixture_runs": sum(row["completed_fixture_runs"] for row in rows),
                    "real_tasks_verified": 0, "action_authorized": False, "merge_allowed": False}

    def export(self):
        """Canonical complete selected-fixture export, bounded and integrity sealed."""
        with self._lock:
            rows = [event for _, stream in sorted(self._streams.items()) for event in stream.events]
            payload = {"schema": 1, "simulated": True, "receipts": rows}
            digest = _hash(payload)
            encoded = _json({**payload, "inventory_sha256": digest})
            if len(encoded) > MAX_EXPORT_BYTES:
                _fail("export_capacity")
            return encoded, digest

    @classmethod
    def from_export(cls, raw, *, expected_inventory_sha256=None):
        """Validate entire synthetic export into a fresh ledger, never partial import.

        Supply a trusted independent expected digest for truncation/whole-file
        replacement detection. An embedded hash alone is not authentication.
        """
        if type(raw) is not bytes or len(raw) > MAX_EXPORT_BYTES:
            _fail("invalid_export")
        if expected_inventory_sha256 is not None and not _digest(expected_inventory_sha256):
            _fail("invalid_expected_inventory")
        try:
            value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                               parse_constant=lambda _: _fail("invalid_json"))
        except ContinuityError:
            raise
        except (ValueError, UnicodeError, RecursionError, OverflowError):
            _fail("invalid_export")
        if (not _exact_keys(value, {"schema", "simulated", "receipts", "inventory_sha256"}) or
                type(value["schema"]) is not int or value["schema"] != 1 or value["simulated"] is not True or
                type(value["receipts"]) is not list or len(value["receipts"]) > MAX_RECEIPTS or
                not _digest(value["inventory_sha256"])):
            _fail("invalid_export")
        result = cls()
        last_key = None
        for event in value["receipts"]:
            valid = _normal_receipt(event)
            key = _scope(valid["target"])
            # Canonical grouping/order, no duplicates hidden by append.
            if last_key is not None and key < last_key:
                _fail("unordered_export")
            last_key = key
            if result.append(valid).status != "appended":
                _fail("duplicate_export_receipt")
        _, digest = result.export()
        if digest != value["inventory_sha256"] or (
                expected_inventory_sha256 is not None and digest != expected_inventory_sha256):
            _fail("inventory_mismatch")
        return result
