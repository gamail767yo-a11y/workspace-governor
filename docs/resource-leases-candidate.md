# Workspace Governor resource collision proposal — fixture candidate

Scope: governor/resources.py, tests/test_resources.py, this document only.
Separate from DAWN and the Governor capacity scheduler/watchdog. No underlying
OS resource, process, provider, filesystem lock, Git ref, database, or permission
was accessed, scanned, acquired, changed or released by this module.

## Explicit identity and collision model

Owner identity uses the core canonical ASCII host, repo, workspace, session and
provider IDs, plus a trusted physical Git common-dir ID and positive generation.
Owner scope is (host, workspace, session), with immutable repo/common-dir/
provider binding. A workspace ID cannot be silently rebound to another repo or
common directory. These are opaque assigned IDs, not normalized real paths;
physical identification is an external supervisor prerequisite.

Each claim automatically includes exclusive workspace key. Declared resource
namespaces:

- Port = host ID, tcp/udp, 1..65535. Same host/protocol/port collides
  conservatively across interfaces; same port on different hosts doesn't.
  No actual port scan is performed, and no inference about namespaces or
  address-specific socket reuse.
- Service = host ID + opaque service alias. Explicit shared service claims can
  coexist only with another current shared claim; all other resource kinds
  exclusive. A shared declaration is not permission to access the service.
- DB migration = globally canonical database target alias. Different migration
  IDs for the same target collide across hosts because they may affect the
  same shared DB. Assign distinct target aliases to genuinely distinct
  instances. No DB connection or discovery.
- Fixture lockfile = host ID + scope (workspace or git_common) + exact workspace
  or common-dir ID + alias. Git common-dir scope collides across distinct Git
  worktrees and repo aliases that point to one shared common directory.
  Workspace scope remains local to one workspace. The caller must correctly
  classify canonical shared identity; no path resolution or lockfile probing.

Resource aliases use bounded ASCII alphanumeric/dot/underscore/hyphen only, not
paths, URLs, DSNs or token strings. The supervisor must supply opaque aliases,
not secrets. Owner IDs follow core's bounded canonical grammar and may look
token-like. Raw Owner/ResourceKey/Lease/StopWitness/Decision and snapshot are
private trusted-supervisor data, never UI/exports. For UI use public_snapshot
and public_decision with an injected 32–64-byte alias key: domain-separated
HMAC-SHA256 pseudonyms cover owner/provider/workspace, exact namespace/resource,
lease/request/proof IDs. No plaintext identifiers or unknown reasons are
echoed; stable same-key aliases preserve visible collision matching. Host-scoped
repo/common/workspace aliases and exact host/repo/common/workspace/session/
provider/generation owner/session aliases separate duplicate labels across hosts
and generations; request/proof aliases bind exact owner and lease scope.
Provider category may remain common; resource alias uses its declared conflict
namespace. Public projection validates exact dataclass types, bounded item and
finding inventories, known enums and integer timestamps/generation (not bool);
malformed private values raise generic ResourceError, never serialize them.
No remote
reporting or external requests.

## Protocol

1. Trusted caller supplies explicit, monotone owner observations with sequence,
   observation time, TTL and active/unknown/stopped state. Generation cannot
   roll back or revive after stopped/retired. A resource observation is tied to
   an exact current active context generation and namespace; observations
   cannot predate the exact current generation's known observation. Conflicting
   same-time states/owners or timestamp-neutral validity extension fail closed.
   Occupied/unknown/absent/expired/stale-context observations hold. No inferred
   free resource.
2. A claim request ID and explicit resource list are checked atomically
   (including synthetic workspace exclusivity), with a single lock and
   deterministic collision keys. All resources need fresh explicit free
   observations, including the workspace key. Concurrent conflicting claims
   yield at most one local proposal; a held batch inserts no partial lease.
   Unknown, stale, expired or stopped holders remain unresolved even if another
   free observation arrives or shared mode is declared.
3. Exact duplicate request returns prior lease only if still current and all
   current occupancy/collision checks pass; changed request/payload denied.
   One unresolved lease per workspace/session, including old generations.
   Held decisions are re-evaluable; successful request IDs retained. New
   generation does not clear an old lease or prove cessation.
4. Normal retirement requires exact typed StopWitness, current matching stopped
   observation and fresh evidence (default 300 seconds). A separate trusted
   reconciliation entry accepts an exact fresh stopped witness for stale/expired/
   uncertain old lease. Last exact-generation owner observation high-water
   is retained per lease through generation rollover. Stop proof must be newer
   than contradictory active/unknown evidence; equal-time conflicting stop
   proof and older evidence denied. Never infer cessation from TTL, new owner
   generation, resource free, agent text or request cancellation. Proof IDs one-use across
   leases, matching repeat idempotent. Retired owner generation never revives.
5. Retirement changes only this ledger. Fresh free observation after recorded
   retirement is needed for resource reuse; previous snapshots can't authorize
   even an advisory new proposal. No automatic release, kill, reset, purge,
   merge, socket bind, migration or lockfile mutation.
6. Bounded in-memory inventories; no automatic history eviction. Explicit clock
   high-water rejects rollback. Outputs always advisory=true, authorized=false,
   executed=false; no decision is actual admission or permission.

## Integration limitations

This is an in-process fixture registry, not persistent admission, a distributed
lease system, physical occupancy scanner, runtime fence, or identity authority.
A restart loses state; do not automatically recreate an empty registry for a
real machine or use it as a substitute for independent durable lease inventory.
Only a trusted supervisor can call owner/occupancy/witness entry points. A
caller-created StopWitness is not authentication or independent proof by itself.
Production requires actual host/physical workspace identity and Git common-dir
sealing, definitive owner generation and stop evidence, external resource
inventory, cross-process durable atomic admission and core capacity coordination.
No nested core database transaction or automatic launch integration supplied.

## Verification

PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -p 'test_resources.py' -v

27/27 PASS with synthetic trusted observations only. Includes concurrent
conflicting claims and all-or-nothing batches, same host vs different hosts/
protocols, shared Git common-dir across repo aliases, distinct/common scoped
lock, global DB target vs migration ID, shared service and stale shared holder,
explicit unknown/stale owner/external occupancy/context, exact duplicate update,
workspace collision, stale generation/remap rejection, exact fresh stop proof,
no proof reuse, retired generation cannot resurrect, fresh post-retirement
observation, stale stop proof after newer active observation and generation
rollover, backdated new-generation occupancy and ambiguous equal-time states,
UI alias-only projections including request and proof IDs, malformed nested/numeric
projection rejection, cross-host and generation scope aliases, bounded inventory, deterministic snapshots and clock rewind
rejection. Independent read-only review pending.
