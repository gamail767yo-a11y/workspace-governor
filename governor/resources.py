"""Explicit fixture-only resource collision proposals.

No OS scans, socket binds, lockfile reads, process controls, permissions,
provider operations or Git effects. Trusted callers supply canonical opaque
identities and individual fixture observations. A proposal claims rows only in
this bounded in-memory advisory ledger, not physical resources. Real admission
requires independent identity, durable reservations and execution fencing.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import hmac
import json
import re
import threading

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}\Z")
_ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
_SHA = re.compile(r"[a-f0-9]{64}\Z")
_MAX_TIME = 2**63-1
_MAX_TTL = 86400
_MAX_BATCH = 32


class ResourceError(ValueError):
    pass


def _id(v):
    return type(v) is str and _ID.fullmatch(v) is not None


def _alias(v):
    return type(v) is str and _ALIAS.fullmatch(v) is not None


def _int(v, *, low=1, high=_MAX_TIME):
    return type(v) is int and low<=v<=high


def _hash(v):
    return hashlib.sha256(json.dumps(v,ensure_ascii=True,sort_keys=True,
                separators=(",",":"),allow_nan=False).encode("ascii")).hexdigest()


@dataclass(frozen=True, order=True)
class Owner:
    """Canonical supervisor IDs; scope matches core. No guessed paths."""
    host_id: str
    repo_id: str
    common_dir_id: str
    workspace_id: str
    session_id: str
    provider: str
    generation: int

    def __post_init__(self):
        if not all(_id(x) for x in (self.host_id,self.repo_id,self.common_dir_id,
                                   self.workspace_id,self.session_id,self.provider)):
            raise ResourceError("canonical opaque owner IDs required")
        if not _int(self.generation):
            raise ResourceError("positive owner generation required")

    @property
    def scope(self):
        return self.host_id,self.workspace_id,self.session_id

    @property
    def binding(self):
        return self.repo_id,self.common_dir_id,self.provider

    @property
    def workspace_binding(self):
        return self.host_id,self.workspace_id

    def fields(self):
        return (self.host_id,self.repo_id,self.common_dir_id,self.workspace_id,
                self.session_id,self.provider,self.generation)


@dataclass(frozen=True, order=True)
class ResourceKey:
    kind: str
    namespace: tuple[str,...]


@dataclass(frozen=True)
class Resource:
    """Resource alias only, never a real path, service URL or secret.

    DB target alias is globally canonical; migrations for the same target
    collide even when IDs/hosts differ. Service admits declared shared mode;
    port, migration and fixture lockfiles always exclusive.
    """
    kind: str
    alias: str | None = None
    protocol: str | None = None
    port_number: int | None = None
    migration_id: str | None = None
    lock_scope: str | None = None
    mode: str = "exclusive"

    def __post_init__(self):
        if self.kind=="port":
            good=(self.protocol in ("tcp","udp") and _int(self.port_number,high=65535)
                  and self.alias is None and self.migration_id is None
                  and self.lock_scope is None and self.mode=="exclusive")
        elif self.kind=="service":
            good=(_alias(self.alias) and self.protocol is None and self.port_number is None
                  and self.migration_id is None and self.lock_scope is None
                  and self.mode in ("exclusive","shared"))
        elif self.kind=="migration":
            good=(_alias(self.alias) and _alias(self.migration_id) and self.protocol is None
                  and self.port_number is None and self.lock_scope is None
                  and self.mode=="exclusive")
        elif self.kind=="lockfile":
            good=(_alias(self.alias) and self.protocol is None and self.port_number is None
                  and self.migration_id is None and self.lock_scope in ("workspace","git_common")
                  and self.mode=="exclusive")
        elif self.kind=="workspace":
            good=(all(v is None for v in (self.alias,self.protocol,self.port_number,
                                         self.migration_id,self.lock_scope))
                  and self.mode=="exclusive")
        else:
            good=False
        if not good:
            raise ResourceError("invalid explicit resource specification")

    @classmethod
    def port(cls,protocol,number):
        return cls("port",protocol=protocol,port_number=number)

    @classmethod
    def service(cls,alias,*,mode="exclusive"):
        return cls("service",alias=alias,mode=mode)

    @classmethod
    def migration(cls,target_id,migration_id):
        return cls("migration",alias=target_id,migration_id=migration_id)

    @classmethod
    def lockfile(cls,alias,*,scope):
        return cls("lockfile",alias=alias,lock_scope=scope)

    @classmethod
    def workspace(cls):
        return cls("workspace")

    def key(self,owner):
        if type(owner) is not Owner:
            raise ResourceError("canonical owner context required")
        if self.kind=="port":
            return ResourceKey("port",(owner.host_id,self.protocol,str(self.port_number)))
        if self.kind=="service":
            return ResourceKey("service",(owner.host_id,self.alias))
        if self.kind=="migration":
            return ResourceKey("migration",(self.alias,))
        if self.kind=="lockfile":
            ns=owner.common_dir_id if self.lock_scope=="git_common" else owner.workspace_id
            return ResourceKey("lockfile",(owner.host_id,self.lock_scope,ns,self.alias))
        return ResourceKey("workspace",(owner.host_id,owner.workspace_id))

    def fields(self):
        return (self.kind,self.alias,self.protocol,self.port_number,self.migration_id,
                self.lock_scope,self.mode)


@dataclass(frozen=True)
class OwnerObservation:
    owner: Owner
    sequence: int
    observed_at: int
    valid_until: int
    status: str


@dataclass(frozen=True)
class OccupancyObservation:
    key: ResourceKey
    context: Owner
    sequence: int
    observed_at: int
    valid_until: int
    status: str
    owner: Owner | None


@dataclass(frozen=True)
class LeaseItem:
    key: ResourceKey
    resource: Resource


@dataclass(frozen=True)
class Lease:
    lease_id: str
    owner: Owner
    request_id: str
    items: tuple[LeaseItem,...]
    issued_at: int
    expires_at: int
    fingerprint: str
    released_at: int | None = None
    release_proof_id: str | None = None


@dataclass(frozen=True)
class StopWitness:
    """Exact fixture stop proof; not an authentication or actual kill."""
    lease_id: str
    owner: Owner
    proof_id: str
    observed_at: int
    stopped: bool

    def __post_init__(self):
        if (type(self.lease_id) is not str or not _SHA.fullmatch(self.lease_id) or
                type(self.owner) is not Owner or not _id(self.proof_id) or
                not _int(self.observed_at,low=0) or type(self.stopped) is not bool):
            raise ResourceError("exact fixture stop witness required")


@dataclass(frozen=True)
class Finding:
    key: ResourceKey
    reason: str
    holder_lease_id: str | None = None


@dataclass(frozen=True)
class Decision:
    status: str
    reason: str
    findings: tuple[Finding,...] = ()
    lease: Lease | None = None
    duplicate: bool = False
    advisory: bool = True
    authorized: bool = False
    executed: bool = False


def _findings(items):
    return tuple(sorted(set(items),key=lambda f:(f.key,f.reason,f.holder_lease_id or "")))


class ResourceGovernor:
    """Bounded, thread-safe advisory state; no automatic eviction or release."""
    def __init__(self,*,max_owners=1024,max_observations=4096,max_leases=4096,
                 max_batch=_MAX_BATCH,proof_max_age=300):
        for value,high in ((max_owners,65536),(max_observations,65536),
                           (max_leases,65536),(max_batch,_MAX_BATCH),(proof_max_age,3600)):
            if not _int(value,high=high):
                raise ResourceError("invalid bounded ledger capacity")
        self._max_owners=max_owners
        self._max_observations=max_observations
        self._max_leases=max_leases
        self._max_batch=max_batch
        self._proof_max_age=proof_max_age
        self._owners={}
        self._workspace_bindings={}
        self._occupancy={}
        self._leases={}
        self._request_index={}
        self._lease_owner_watermark={}
        self._proof_index={}
        self._stopped_generations=set()
        self._retired_floor={}
        self._clock_floor=0
        self._lock=threading.RLock()

    def _now(self,now):
        if not _int(now,low=0) or now<self._clock_floor:
            raise ResourceError("observer time rollback")
        self._clock_floor=now

    @staticmethod
    def _interval(observed_at,ttl,now):
        if (not _int(observed_at,low=0) or not _int(ttl,high=_MAX_TTL) or
                observed_at>now or observed_at>_MAX_TIME-ttl):
            raise ResourceError("invalid observation interval")
        return observed_at+ttl

    def observe_owner(self,owner,*,sequence,status,observed_at,ttl,now):
        if (type(owner) is not Owner or not _int(sequence) or
                status not in ("active","unknown","stopped")):
            raise ResourceError("invalid owner observation")
        with self._lock:
            self._now(now)
            until=self._interval(observed_at,ttl,now)
            prior=self._owners.get(owner.scope)
            if owner in self._stopped_generations and status!="stopped":
                raise ResourceError("retired generation cannot become active")
            record=OwnerObservation(owner,sequence,observed_at,until,status)
            wb=self._workspace_bindings.get(owner.workspace_binding)
            if wb is not None and wb!=(owner.repo_id,owner.common_dir_id):
                raise ResourceError("workspace identity changed; new sealed workspace ID required")
            if prior is not None:
                if owner.binding!=prior.owner.binding:
                    raise ResourceError("owner binding changed")
                if sequence==prior.sequence and record==prior:
                    return prior
                if (sequence<=prior.sequence or owner.generation<prior.owner.generation or
                        observed_at<prior.observed_at):
                    raise ResourceError("stale or conflicting owner observation")
                if observed_at==prior.observed_at and (
                        owner.generation!=prior.owner.generation or status!=prior.status
                        or until>prior.valid_until):
                    raise ResourceError("ambiguous same-time owner observation")
                if (owner.generation==prior.owner.generation and
                        prior.status=="stopped" and status!="stopped"):
                    raise ResourceError("stopped generation cannot become active")
            elif len(self._owners)>=self._max_owners:
                raise ResourceError("owner inventory full; no history eviction")
            self._owners[owner.scope]=record
            # Keep the last exact-generation observation for any lease ever
            # issued to that owner, even after a newer generation is observed.
            for lid,lease in self._leases.items():
                if lease.released_at is None and lease.owner==owner:
                    self._lease_owner_watermark[lid]=record
            self._workspace_bindings[owner.workspace_binding]=(owner.repo_id,owner.common_dir_id)
            return record

    def observe_occupancy(self,context,resource,*,sequence,status,observed_owner=None,
                          observed_at,ttl,now):
        """Explicit own/free/unknown fixture observation; never OS scanning."""
        if (type(context) is not Owner or type(resource) is not Resource or
                not _int(sequence) or status not in ("free","occupied","unknown") or
                (observed_owner is not None and type(observed_owner) is not Owner) or
                (status!="occupied" and observed_owner is not None)):
            raise ResourceError("invalid explicit occupancy observation")
        key=resource.key(context)
        if observed_owner is not None and resource.key(observed_owner)!=key:
            raise ResourceError("observed holder does not match resource namespace")
        with self._lock:
            self._now(now)
            until=self._interval(observed_at,ttl,now)
            if self._owner_status(context,now)!="active":
                raise ResourceError("current active observation context required")
            owner_observation=self._owners[context.scope]
            if observed_at<owner_observation.observed_at:
                raise ResourceError("occupancy predates exact current generation observation")
            record=OccupancyObservation(key,context,sequence,observed_at,until,status,observed_owner)
            prior=self._occupancy.get(key)
            if prior is not None:
                if prior==record:
                    return prior
                if sequence<=prior.sequence or observed_at<prior.observed_at:
                    raise ResourceError("stale or conflicting occupancy observation")
                if (observed_at==prior.observed_at and
                        (status!=prior.status or observed_owner!=prior.owner or until>prior.valid_until)):
                    raise ResourceError("ambiguous same-time occupancy observation")
            elif len(self._occupancy)>=self._max_observations:
                raise ResourceError("occupancy inventory full; no history eviction")
            self._occupancy[key]=record
            return record

    def _owner_status(self,owner,now):
        if owner in self._stopped_generations:
            return "stopped_generation"
        row=self._owners.get(owner.scope)
        if row is None or row.owner.binding!=owner.binding:
            return "unknown_owner"
        if row.owner.generation!=owner.generation:
            return "stale_generation"
        if now>=row.valid_until:
            return "stale_owner_observation"
        if row.status!="active":
            return "stopped_owner" if row.status=="stopped" else "unknown_owner"
        return "active"

    def _lease_status(self,lease,now):
        if lease.released_at is not None:
            return "retired"
        if now>=lease.expires_at:
            return "expired_lease"
        owner=self._owner_status(lease.owner,now)
        return "active" if owner=="active" else owner

    def _items(self,owner,resources):
        if type(owner) is not Owner or type(resources) not in (tuple,list):
            raise ResourceError("owner and bounded resource batch required")
        if len(resources)>self._max_batch or any(type(r) is not Resource for r in resources):
            raise ResourceError("invalid resource batch size or type")
        if any(r.kind=="workspace" for r in resources):
            raise ResourceError("workspace exclusivity is automatic")
        items=[LeaseItem(r.key(owner),r) for r in (Resource.workspace(),*resources)]
        if len({i.key for i in items})!=len(items):
            raise ResourceError("duplicate collision namespace in resource batch")
        return tuple(sorted(items,key=lambda i:i.key))

    def _occupancy_finding(self,item,now):
        row=self._occupancy.get(item.key)
        if row is None:
            return Finding(item.key,"unknown_resource_occupancy")
        if now>=row.valid_until:
            return Finding(item.key,"stale_resource_observation")
        if self._owner_status(row.context,now)!="active":
            return Finding(item.key,"stale_resource_context")
        if row.status=="free":
            if row.observed_at<=self._retired_floor.get(item.key,-1):
                return Finding(item.key,"resource_observation_predates_retirement")
            return None
        if row.status=="unknown" or row.owner is None:
            return Finding(item.key,"unknown_resource_owner")
        state=self._owner_status(row.owner,now)
        return Finding(item.key,"resource_occupied" if state=="active" else
                       "occupied_by_"+state)

    def _collisions(self,items,owner,now,*,skip_lease=None):
        for lease in self._leases.values():
            if lease.released_at is not None or lease.lease_id==skip_lease:
                continue
            existing={i.key:i.resource.mode for i in lease.items}
            state=self._lease_status(lease,now)
            for item in items:
                prior_mode=existing.get(item.key)
                if prior_mode is None:
                    continue
                # Expired/stale/unknown leases always hold, even shared.
                if state!="active":
                    yield Finding(item.key,state,lease.lease_id)
                elif item.resource.mode=="exclusive" or prior_mode=="exclusive":
                    reason="same_session_lease" if lease.owner==owner else "exclusive_collision"
                    yield Finding(item.key,reason,lease.lease_id)

    def claim(self,owner,resources,*,request_id,ttl,now):
        """All-or-nothing advisory lease; held results can be re-evaluated."""
        if not _id(request_id) or not _int(ttl,high=_MAX_TTL):
            raise ResourceError("valid request ID and lease TTL required")
        items=self._items(owner,resources)
        fingerprint=_hash((owner.fields(),request_id,ttl,[i.resource.fields() for i in items]))
        request=(owner.scope,request_id)
        workspace=Resource.workspace().key(owner)
        with self._lock:
            self._now(now)
            if now>_MAX_TIME-ttl:
                raise ResourceError("invalid lease deadline")
            owner_state=self._owner_status(owner,now)
            if owner_state!="active":
                return Decision("hold",owner_state,(Finding(workspace,owner_state),))
            previous_id=self._request_index.get(request)
            if previous_id is not None:
                previous=self._leases[previous_id]
                if previous.fingerprint!=fingerprint:
                    return Decision("hold","request_identity_conflict",
                                    (Finding(workspace,"request_identity_conflict",previous_id),))
                state=self._lease_status(previous,now)
                if state!="active":
                    return Decision("hold",state,(Finding(workspace,state,previous_id),),previous,True)
                finds=tuple(x for i in previous.items if (x:=self._occupancy_finding(i,now)))
                collisions=tuple(self._collisions(previous.items,owner,now,skip_lease=previous.lease_id))
                if finds or collisions:
                    reason="occupancy_changed" if finds else "holder_became_unresolved"
                    return Decision("hold",reason,_findings((*finds,*collisions)),previous,True)
                return Decision("proposed","exact_duplicate",lease=previous,duplicate=True)
            findings=[]
            for item in items:
                f=self._occupancy_finding(item,now)
                if f is not None:
                    findings.append(f)
            findings.extend(self._collisions(items,owner,now))
            if findings:
                return Decision("hold","unresolved_resource_collision",_findings(findings))
            if len(self._leases)>=self._max_leases:
                return Decision("hold","lease_inventory_full",(Finding(workspace,"lease_inventory_full"),))
            lid=_hash(("governor-advisory-lease-v1",owner.fields(),request_id,fingerprint))
            if lid in self._leases:
                return Decision("hold","lease_identity_conflict",(Finding(workspace,"lease_identity_conflict"),))
            lease=Lease(lid,owner,request_id,items,now,now+ttl,fingerprint)
            self._leases[lid]=lease
            self._lease_owner_watermark[lid]=self._owners[owner.scope]
            self._request_index[request]=lid
            return Decision("proposed","advisory_only",lease=lease)

    def _retire(self,witness,*,now,reconcile):
        if type(witness) is not StopWitness or type(reconcile) is not bool:
            raise ResourceError("typed fixture stop witness required")
        with self._lock:
            self._now(now)
            row=self._leases.get(witness.lease_id)
            if row is None or row.owner!=witness.owner or not witness.stopped:
                return Decision("hold","unverified_stopped_scope")
            if (not row.issued_at<=witness.observed_at<=now or
                    now-witness.observed_at>self._proof_max_age):
                return Decision("hold","stale_stopped_witness")
            prior=self._proof_index.get(witness.proof_id)
            if prior is not None:
                if prior==witness and row.release_proof_id==witness.proof_id:
                    return Decision("retired","exact_duplicate",lease=row,duplicate=True)
                return Decision("hold","stop_proof_replay")
            if row.released_at is not None:
                return Decision("hold","already_retired",lease=row)
            watermark=self._lease_owner_watermark.get(row.lease_id)
            if (watermark is None or watermark.owner!=row.owner or
                    witness.observed_at<watermark.observed_at or
                    (witness.observed_at==watermark.observed_at and watermark.status!="stopped")):
                return Decision("hold","contradictory_or_stale_stop_witness")
            current=self._owners.get(witness.owner.scope)
            if not reconcile and (current is None or current.owner!=witness.owner or
                                  now>=current.valid_until or current.status!="stopped" or
                                  witness.observed_at<current.observed_at):
                return Decision("hold","stopped_generation_not_current")
            if reconcile and self._lease_status(row,now)=="active":
                return Decision("hold","ordinary_active_lease_requires_current_stopped_observation")
            retired=replace(row,released_at=now,release_proof_id=witness.proof_id)
            self._leases[row.lease_id]=retired
            self._proof_index[witness.proof_id]=witness
            self._stopped_generations.add(witness.owner)
            for item in row.items:
                self._retired_floor[item.key]=max(now,self._retired_floor.get(item.key,0))
            return Decision("retired","fixture_stop_witness_recorded",lease=retired)

    def release(self,witness,*,now):
        """Current exact generation + current stopped observation + witness."""
        return self._retire(witness,now=now,reconcile=False)

    def reconcile_stopped(self,witness,*,now):
        """Trusted fixture reconciliation; never an actual resource release."""
        return self._retire(witness,now=now,reconcile=True)

    def snapshot(self,*,now):
        """Private supervisor view; raw canonical IDs never for UI/export."""
        with self._lock:
            self._now(now)
            return {"advisory":True,"authorized":False,"executed":False,
                    "clock_floor":self._clock_floor,
                    "owners":tuple((scope,row,self._owner_status(row.owner,now))
                        for scope,row in sorted(self._owners.items())),
                    "occupancy":tuple((key,row,"stale" if now>=row.valid_until or self._owner_status(row.context,now)!="active" else row.status)
                        for key,row in sorted(self._occupancy.items())),
                    "leases":tuple((lid,lease,self._lease_status(lease,now))
                        for lid,lease in sorted(self._leases.items()))}


    def public_snapshot(self,*,now,alias_key):
        """UI-safe alias-only fixture summary; validate fields before output."""
        _alias_key(alias_key)
        snap=self.snapshot(now=now)
        if not _int(snap["clock_floor"],low=0):
            raise ResourceError("invalid private projection clock")
        return {"advisory":True,"authorized":False,"executed":False,
                "clock_floor":snap["clock_floor"],
                "owners":tuple(_public_owner_observation(row,state,alias_key)
                               for _,row,state in snap["owners"]),
                "occupancy":tuple(_public_occupancy(row,state,alias_key)
                                  for _,row,state in snap["occupancy"]),
                "leases":tuple({"lease":_public_lease(row,alias_key),
                                "status":_enum(state,_LEASE_STATES)}
                                for _,row,state in snap["leases"])}


def _alias_key(key):
    if type(key) is not bytes or not 32<=len(key)<=64:
        raise ResourceError("trusted 32-64 byte UI alias key required")


def _pseudonym(key,kind,value):
    _alias_key(key)
    raw=json.dumps(("wg-resource-ui-v1",kind,value),sort_keys=True,ensure_ascii=True,
                   separators=(",",":"),allow_nan=False).encode("ascii")
    return kind+":"+hmac.new(key,raw,hashlib.sha256).hexdigest()[:32]


def _enum(value,choices):
    if type(value) is not str or value not in choices:
        raise ResourceError("invalid private projection enum")
    return value


def _sha(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


_OWNER_STATES=frozenset(("active","unknown_owner","stale_generation","stopped_generation",
                        "stale_owner_observation","stopped_owner"))
_LEASE_STATES=_OWNER_STATES|{"retired","expired_lease"}
_RESOURCE_KINDS=frozenset(("port","service","migration","lockfile","workspace"))
_MODES=frozenset(("exclusive","shared"))
_MAX_PUBLIC_FINDINGS=65536


def _validate_owner(owner):
    if type(owner) is not Owner:
        raise ResourceError("invalid private projection owner")
    # Re-check immutable fields: dataclass annotation is not runtime validation.
    Owner.__post_init__(owner)


def _validate_key(resource):
    if type(resource) is not ResourceKey or type(resource.namespace) is not tuple:
        raise ResourceError("invalid private projection resource")
    kind=_enum(resource.kind,_RESOURCE_KINDS)
    ns=resource.namespace
    if kind=="port":
        valid=(len(ns)==3 and _id(ns[0]) and type(ns[1]) is str and ns[1] in ("tcp","udp")
               and type(ns[2]) is str and re.fullmatch(r"[1-9][0-9]{0,4}",ns[2])
               and 1<=int(ns[2])<=65535)
    elif kind=="service":
        valid=(len(ns)==2 and _id(ns[0]) and _alias(ns[1]))
    elif kind=="migration":
        valid=(len(ns)==1 and _alias(ns[0]))
    elif kind=="lockfile":
        valid=(len(ns)==4 and _id(ns[0]) and type(ns[1]) is str and
               ns[1] in ("workspace","git_common") and _id(ns[2]) and _alias(ns[3]))
    else:
        valid=(len(ns)==2 and _id(ns[0]) and _id(ns[1]))
    if not valid:
        raise ResourceError("invalid private projection namespace")


def _public_owner(owner,key):
    _validate_owner(owner)
    workspace=(owner.host_id,owner.repo_id,owner.common_dir_id,owner.workspace_id)
    # Session alias includes generation to identify the exact current holder.
    # A provider alias denotes a category, not a session; it need not differ
    # across hosts. All scheduler identity aliases are host/scope bound.
    return {"owner":_pseudonym(key,"owner",owner.fields()),
            "host":_pseudonym(key,"host",owner.host_id),
            "repo":_pseudonym(key,"repo",(owner.host_id,owner.repo_id)),
            "common_dir":_pseudonym(key,"common",(owner.host_id,owner.common_dir_id)),
            "workspace":_pseudonym(key,"workspace",workspace),
            "session":_pseudonym(key,"session",owner.fields()),
            "provider":_pseudonym(key,"provider",owner.provider),
            "generation":owner.generation}


def _public_key(resource,key):
    _validate_key(resource)
    return {"kind":resource.kind,"alias":_pseudonym(key,"resource",(resource.kind,resource.namespace))}


def _validate_interval(start,end):
    if not (_int(start,low=0) and _int(end,low=0) and 0<end-start<=_MAX_TTL):
        raise ResourceError("invalid private projection interval")


def _public_owner_observation(row,state,key):
    if type(row) is not OwnerObservation or not _int(row.sequence):
        raise ResourceError("invalid private owner observation")
    _enum(row.status,("active","unknown","stopped"))
    _validate_interval(row.observed_at,row.valid_until)
    return {"owner":_public_owner(row.owner,key),"status":_enum(state,_OWNER_STATES),
            "observed_at":row.observed_at,"valid_until":row.valid_until}


def _public_occupancy(row,state,key):
    if type(row) is not OccupancyObservation or not _int(row.sequence):
        raise ResourceError("invalid private occupancy observation")
    _enum(row.status,("free","occupied","unknown"))
    _validate_owner(row.context)
    _validate_interval(row.observed_at,row.valid_until)
    if row.status!="occupied" and row.owner is not None:
        raise ResourceError("invalid private occupancy holder")
    return {"resource":_public_key(row.key,key),
            "status":_enum(state,("free","occupied","unknown","stale")),
            "observed_at":row.observed_at,"valid_until":row.valid_until,
            "owner":None if row.owner is None else _public_owner(row.owner,key)}


def _public_lease(lease,key):
    if (type(lease) is not Lease or not _sha(lease.lease_id) or
            not _sha(lease.fingerprint) or not _id(lease.request_id) or
            type(lease.items) is not tuple or not 1<=len(lease.items)<=_MAX_BATCH+1):
        raise ResourceError("invalid private projection lease")
    _validate_owner(lease.owner)
    _validate_interval(lease.issued_at,lease.expires_at)
    if lease.released_at is None:
        if lease.release_proof_id is not None:
            raise ResourceError("invalid private retirement state")
    elif (not _int(lease.released_at,low=lease.issued_at) or not _id(lease.release_proof_id)):
        raise ResourceError("invalid private retirement state")
    keys=[]
    items=[]
    for item in lease.items:
        if type(item) is not LeaseItem or type(item.resource) is not Resource:
            raise ResourceError("invalid private lease item")
        _validate_key(item.key)
        _enum(item.resource.kind,_RESOURCE_KINDS)
        mode=_enum(item.resource.mode,_MODES)
        Resource.__post_init__(item.resource)
        if item.resource.key(lease.owner)!=item.key:
            raise ResourceError("invalid private lease item binding")
        keys.append(item.key)
        items.append({"resource":_public_key(item.key,key),"mode":mode})
    if (keys!=sorted(set(keys)) or
            sum(item.resource.kind=="workspace" for item in lease.items)!=1):
        raise ResourceError("invalid private lease item inventory")
    return {"alias":_pseudonym(key,"lease",lease.lease_id),
            "owner":_public_owner(lease.owner,key),
            "request":_pseudonym(key,"request",(lease.owner.fields(),lease.request_id)),
            "items":tuple(items),
            "issued_at":lease.issued_at,"expires_at":lease.expires_at,
            "released_at":lease.released_at,
            "proof":None if lease.release_proof_id is None else
                      _pseudonym(key,"proof",(lease.owner.fields(),lease.lease_id,lease.release_proof_id))}


_SAFE_REASONS=frozenset((
    "advisory_only","exact_duplicate","unknown_owner","stale_generation","stopped_generation",
    "stale_owner_observation","stopped_owner","unknown_resource_occupancy","stale_resource_observation",
    "stale_resource_context","resource_observation_predates_retirement","unknown_resource_owner",
    "resource_occupied","occupied_by_unknown_owner","occupied_by_stale_generation",
    "occupied_by_stopped_generation","occupied_by_stale_owner_observation","occupied_by_stopped_owner",
    "expired_lease","retired","same_session_lease","exclusive_collision","request_identity_conflict",
    "occupancy_changed","holder_became_unresolved","unresolved_resource_collision","lease_inventory_full",
    "lease_identity_conflict","unverified_stopped_scope","stale_stopped_witness","stop_proof_replay",
    "already_retired","contradictory_or_stale_stop_witness","stopped_generation_not_current",
    "ordinary_active_lease_requires_current_stopped_observation","fixture_stop_witness_recorded"))


def _public_reason(reason):
    # A malformed private decision must not become a UI assertion. Use a
    # stable generic error with no untrusted detail rather than fake a status.
    return _enum(reason,_SAFE_REASONS)


def _public_finding(f,key):
    if (type(f) is not Finding or
            (f.holder_lease_id is not None and not _sha(f.holder_lease_id))):
        raise ResourceError("invalid private projection finding")
    return {"resource":_public_key(f.key,key),"reason":_public_reason(f.reason),
            "holder":None if f.holder_lease_id is None else _pseudonym(key,"lease",f.holder_lease_id)}


def public_decision(decision,*,alias_key):
    """Validated alias-only UI view. Malformed private input fails closed."""
    _alias_key(alias_key)
    if (type(decision) is not Decision or type(decision.findings) is not tuple or
            len(decision.findings)>_MAX_PUBLIC_FINDINGS or type(decision.duplicate) is not bool or
            decision.advisory is not True or decision.authorized is not False or
            decision.executed is not False):
        raise ResourceError("invalid private decision projection")
    status=_enum(decision.status,("proposed","hold","retired"))
    if status in ("proposed","retired") and decision.lease is None:
        raise ResourceError("private lease required")
    return {"status":status,
            "reason":_public_reason(decision.reason),"duplicate":decision.duplicate,
            "advisory":True,"authorized":False,"executed":False,
            "findings":tuple(_public_finding(f,alias_key) for f in decision.findings),
            "lease":None if decision.lease is None else _public_lease(decision.lease,alias_key)}
