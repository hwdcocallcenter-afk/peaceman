# Multi-organization cloud architecture and migration plan

**Status: DESIGN FOR APPROVAL. Nothing in this document is implemented, deployed or tested in a cloud environment.**
Written against the code as of Phase 3 (97 backend tests passing, single-process, SQLite, one organization).

---

## 0. Decisions I need from you before Stage 1

| # | Decision | My recommendation |
|---|---|---|
| D1 | Cloud provider | **CONFIRMED by owner:** development is local on the laptop for now. AWS is the intended future provider. No AWS credentials, account setup, payment or deployment yet; cloud provisioning is deferred until the owner approves it. Keep the architecture compatible with a future AWS deployment. |
| D2 | Where face recognition runs | **CONFIRMED by owner: at each school, using a local edge gateway, not in the cloud** (section 6). Requirements: (a) camera streams are processed and face recognition runs inside the school network; (b) face images, biometric embeddings and recognition processing stay local by default; (c) cameras and their streams are never exposed directly to the public internet; (d) outbound communication to the future AWS cloud is secured and encrypted; (e) only the minimum permitted metadata may leave the school; the metadata set must be defined and documented; (f) any transfer of biometric data requires explicit owner approval. Existing code, databases, encryption keys and real data are preserved. |
| D3 | Tenancy model | **CONFIRMED by owner: shared PostgreSQL database with strict tenant isolation** (section 3). Requirements: (a) `tenant_id` on every applicable tenant-owned record, with tenant scoping enforced server-side on every query and operation; (b) PostgreSQL Row-Level Security as defense in depth, not as a replacement for application-level authorization; (c) tenant identity is derived from the authenticated session, never from a client-supplied `tenant_id`; (d) cross-tenant access is prevented for records, biometric templates, images, evidence, camera settings, alerts, audit logs, caches and live events; (e) a separate encryption key per organization, with key IDs and a documented rotation strategy; (f) automated tests prove one tenant cannot read, modify or delete another tenant's data. The existing local database, real data, encryption keys and working code are preserved. |
| D4 | Jurisdictions / regulations that apply to the first customers | **CONFIRMED by owner, PENDING LEGAL REVIEW: initial target jurisdiction is Somalia.** Compliance has NOT been established. Before any real biometric data is hosted or processed in the cloud, a qualified legal professional must review the applicable privacy, data protection, biometric data, children's data, consent, retention and cross-border transfer requirements (section 11). Real biometric data stays local during development and until legal review and approvals are complete. No real student or staff biometric data is uploaded to any cloud service. This is not legal advice. |
| D5 | Target scale for the first release (organizations, sites, cameras per site) | **CONFIRMED by owner: planning baseline of 10 organizations, 3 school sites per organization, 8 cameras per site; total planning capacity 30 sites and 240 cameras.** These are capacity-planning estimates, not confirmed customers or mandatory initial deployment counts. Each school's edge gateway must be sized and tested for its actual camera resolution, frame rate and recognition workload (section 10). |
| D6 | Identity provider for staff logins | **CONFIRMED by owner: built-in accounts with MFA first; SSO (OIDC/SAML) as a later stage.** Authentication must be enforced server-side, and the tenant is derived from the authenticated session (D3). |

---

## 1. Where the code is today (what the migration has to change)

Everything below was read from the current code, not assumed.

**Single organization by construction**
- Tables: `branches` (= sites), `students` (= registered persons), `face_templates`, `reference_photos`, `watch_rules`, `cameras`, `events`, `alerts`, `audit_log`, `camera_health`, `camera_health_buckets`. None has an owner column. Every query is global.
- Users are two environment variables (`ADMIN_*`, `REVIEWER_*`), no user table. Sessions are an HMAC-signed cookie (`SESSION_SECRET`) containing username and role.
- Authorization is two role checks (`require_user`, `require_admin`) with no resource scoping: any admin can touch every record.

**Process-local state that breaks with more than one process**
| State | Location | Problem in the cloud |
|---|---|---|
| Live event fan-out (SSE) | `hub.py` in-memory subscribers | A second API instance never sees events produced by the first. |
| Camera workers | `live.py` threads inside the API process | Cannot scale the API horizontally; cannot reach cameras on private school networks. |
| Presence / dedup tracks | `service._tracks` in memory | Per-process; two workers for one camera would double-alert. |
| Camera health trackers | `health._trackers` in memory (flushed to DB) | Same. |
| Login throttle | `_fails` dict | Bypassed by multiple instances. |

**Storage and crypto**
- SQLite file with ad-hoc `ALTER TABLE` in `db.py` (`_add_missing_columns`); no migration tool.
- One Fernet key (`backend/secrets/template.key` or env) for everything: templates, photos, evidence, camera URLs.
- `PRAGMA secure_delete` provides overwrite-on-delete; this does not exist in Postgres or in managed-storage backups (section 4.4).

**Already good and reusable:** encryption-at-rest envelope (`crypto.py` is the single choke point), audit middleware, consent state machine, retention jobs, role model, test suite (a strong regression base for the migration).

---

## 2. Target architecture (overview)

```
 School network (per site)                         Cloud (per region)
 ┌──────────────────────────────┐   outbound only   ┌────────────────────────────────────────────┐
 │ Cameras (RTSP/ONVIF)         │   mTLS :443       │ WAF + Load balancer (TLS 1.2+, HSTS)       │
 │   │ LAN only, never exposed  │ ───────────────►  │    │                                       │
 │ Edge gateway (container/VM)  │                   │ API service (stateless, N instances)       │
 │  - reads cameras             │   events, health, │    │          │                              │
 │  - face detect + match       │   evidence*       │ Realtime service (SSE/WebSocket)  ◄─ Redis │
 │  - local template cache      │ ◄───────────────  │    │          │          pub/sub (tenant)   │
 │    (encrypted, from cloud)   │ signed config,    │ Worker service (retention, reports, AI)    │
 └──────────────────────────────┘ template sync     │    │                                       │
                                                    │ PostgreSQL (managed, RLS, PITR)            │
 Browsers (staff) ── HTTPS ───────────────────────► │ Object storage (evidence/photos, SSE-KMS)  │
                                                    │ KMS (per-tenant keys) · Secrets manager    │
                                                    │ Logs/metrics/traces (no biometrics)        │
                                                    └────────────────────────────────────────────┘
 * evidence frames only if the tenant enabled them
```

Three deployable units from the existing codebase:
1. **API** (current FastAPI app minus camera threads): stateless, horizontally scalable.
2. **Edge gateway** (new, extracted from `live.py`, `health.py` tracker, `face.py`, `service._visit_state`): runs where the cameras are.
3. **Workers** (retention purge, expired-registry purge, report generation, AI calls).

---

## 3. Tenant model and isolation

### 3.1 Entities
```
organizations (id, name, status, region, created_at, retention_policy, features)        <- the tenant
users          (id, organization_id, email, password_hash|idp_subject, status, mfa_*)
memberships    (user_id, organization_id, role[org_admin|site_admin|reviewer|viewer], site_scope[])
sites          (= today's branches; organization_id)
persons        (= today's students; organization_id, home_site_id, consent_*, ...)
face_templates, reference_photos, watch_rules, cameras, events, alerts,
camera_health, camera_health_buckets                      <- all gain organization_id NOT NULL
audit_log      (organization_id nullable only for platform-level actions)
gateways       (id, organization_id, site_id, cert_fingerprint, status, last_seen)
platform_admins (separate table and login path; cannot read biometric tables)
```
Roles are per membership, so one person can be reviewer in organization A and nothing in B. A **site scope** lets a role be limited to specific sites (today every user sees all sites).

### 3.2 Isolation enforced server-side (defense in depth, three layers)
1. **Request context.** One FastAPI dependency resolves `(user, organization_id, role, site_scope)` from the session, never from a client-supplied parameter, header or body. Handlers receive only a tenant-bound repository/session object.
2. **Query layer.** Every table carries `organization_id`; a SQLAlchemy session-level filter (or repository base class) adds `WHERE organization_id = :ctx` to every select/update/delete and sets it on every insert. Unscoped session access is not importable from route modules (lint rule + test).
3. **Database layer (Postgres RLS).** `ALTER TABLE ... ENABLE/FORCE ROW LEVEL SECURITY` with a policy `organization_id = current_setting('app.org_id')::uuid`. The API connects as a role that is not the table owner and cannot bypass RLS; each request runs `SET LOCAL app.org_id = ...`. A coding mistake in layer 2 then returns no rows instead of another tenant's rows.

Cross-tenant references are prevented by composite foreign keys (`(organization_id, site_id)` -> `sites(organization_id, id)`), so a camera cannot point at another tenant's site.

Other isolation surfaces that must be tenant-scoped, not just tables:
- **SSE/WebSocket channels** named by organization (`events:{org}`), subscription authorized at connect.
- **Object storage keys** prefixed `org/{id}/...` with IAM conditions; signed URLs short-lived and never listed.
- **Caches and Redis keys** prefixed by organization; presence tracks keyed `(org, camera, person)`.
- **Logs and metrics** carry `org_id` as a label but never biometric content.
- **Rate limits and login throttling** per account and IP in Redis.
- **Audit log** readable only within the organization.

### 3.3 Tenant isolation test plan (written now, implemented with Stage 2)
A table-driven test enumerates **every route** from the OpenAPI schema and, with two tenants A and B seeded:
- Authenticate as A; request every B-owned object id on every route (GET/PUT/DELETE) -> must be 404 (not 403, to avoid existence leaks).
- List endpoints return only A rows; counts, search (`q`), history filters and dashboard aggregates contain no B data.
- Direct SQL as the application role with `app.org_id = A` cannot see/modify B rows (RLS test, including `INSERT` with B's id -> rejected).
- SSE: A's stream never receives B's events; revoked/expired sessions are disconnected.
- Gateway credentials of A cannot post events for B's cameras.
- Template/photo/evidence decryption with A's key context fails for B's ciphertext.
- A new route without tenant scoping fails CI (route inventory check).

---

## 4. Authentication, secrets and encryption

### 4.1 Authentication
- User table with **Argon2id** password hashes, unique email per organization, account lockout and rate limiting in Redis, optional **TOTP/WebAuthn MFA** (required for administrators and platform admins), session tokens stored server-side (opaque id in an `HttpOnly; Secure; SameSite=Strict` cookie, revocable, idle + absolute timeout), CSRF protection for state-changing calls.
- SSO (OIDC/SAML) per organization in a later stage.
- Gateways authenticate with **mutual TLS client certificates** issued per gateway and revocable; they never use staff credentials.

### 4.2 HTTPS and cookies
TLS 1.2+ terminated at the load balancer with managed certificates, HSTS, `COOKIE_SECURE=true` (setting already exists), redirect HTTP -> HTTPS, strict CSP and security headers on the frontend, no mixed content. Internal hops use TLS as well.

### 4.3 Secret management
Database credentials, SMTP/AI keys, session signing secrets and the KMS key references live in the provider's secrets manager, injected at runtime, rotated on a schedule; none in images, repos or `.env` files in production. The Anthropic key remains server-side only; the data sent to it stays limited to the existing whitelist (no images, embeddings or names).

### 4.4 Biometric encryption: per-tenant envelope encryption
- Hierarchy: **KMS root key (HSM-backed) -> per-tenant key-encryption key (KEK) -> per-tenant data key (DEK, versioned)**. `crypto.py` already isolates all encrypt/decrypt calls; it becomes `encrypt(org_id, data)` / `decrypt(org_id, token)`, with a `key_id` prefix stored in each ciphertext so keys can rotate without re-encrypting everything at once.
- Applies to templates, reference photos, evidence frames, camera/RTSP URLs and gateway-held template caches.
- **Deletion**: because Postgres/object-storage/backups cannot guarantee overwrite (the `secure_delete` guarantee in SQLite does not carry over), erasure is **crypto-shredding**: deleting a person's biometrics deletes rows *and* tenant-level erasure destroys the tenant KEK, rendering any remaining copy (including backups) unreadable. Per-person erasure in backups relies on retention expiry of backups plus the rows being removed in the live database; this limitation must be stated in the privacy documentation.
- **Key backup separation** (matches the current rule "key separate from the database"): KEKs live only in KMS with their own backup/recovery policy and access logging, never in the database backup set.
- **Existing key**: the current Fernet key is *preserved*. The migration imports it as the key for a single "legacy" organization's DEK version 1 (see 5.2), so existing ciphertext stays readable and no re-encryption is needed until the owner chooses to rotate.

---

## 5. PostgreSQL support and safe migration path

### 5.1 Code changes required (inventory)
| Area | Today | Change |
|---|---|---|
| Schema management | `create_all` + `_add_missing_columns` | **Alembic** migrations; the V1->V3 columns captured as baseline revision. |
| Types | naive UTC `DateTime`, `LargeBinary`, string enums | `timestamptz`, `bytea`, native enums or CHECK constraints, UUID primary keys (so ids are not guessable across tenants). |
| SQLite pragmas | `foreign_keys`, `secure_delete` in `init_engine` | Removed for Postgres; FKs native; erasure via crypto-shredding. |
| Search | `ilike` (works on both) | Add trigram index for history search at scale. |
| Concurrency | single writer | Proper transactions, `SELECT ... FOR UPDATE` where replacement/consent swaps need it. |
| Connection handling | per-request sessions | Pooled (pgbouncer-style); `SET LOCAL app.org_id` per request. |
| Retention jobs | run at startup | Scheduled workers (per tenant policy). |

The repo's 97 tests are parameterised to run against both engines (SQLite as today, Postgres in CI containers). **Parity on the full suite is the first exit criterion.**

### 5.2 Migration of the existing database (non-destructive, rehearsed)
1. **Freeze point**: take an encrypted file copy of `demo.db` and of the key file (kept separately). Nothing is ever modified in place.
2. **Create target** Postgres schema from Alembic baseline + tenant columns, all `organization_id` nullable at first.
3. **Create the legacy organization** ("Existing deployment") and import the current Fernet key as its DEK v1.
4. **Copy, don't move**: a one-off script reads the SQLite file read-only and inserts rows with `organization_id = legacy`, translating ids to UUIDs through a mapping table; ciphertext is copied byte-for-byte.
5. **Verify**: row counts per table, checksum of ciphertext per row, decrypt-and-compare a sample (templates decrypt to 128 floats, photos to JPEG), referential integrity, consent states and `consent_recorded_by/at` identical, audit log row-for-row identical.
6. **Dual-run period**: new system in read-only shadow mode while the old one stays authoritative; compare recognition results for the same test frames.
7. **Cutover** only after explicit approval; old SQLite kept untouched and read-only as the rollback.
8. After cutover: make `organization_id` `NOT NULL`, enable `FORCE ROW LEVEL SECURITY`, run the isolation test suite.

Real-person consent records are copied verbatim; **the migration never changes consent, never deletes rows, never re-keys**.

Risks: ID translation errors (mitigated by mapping table + verification), timezone conversion of naive timestamps (assumed UTC, as written by the app; verify on sample), large BLOB copy time, template compatibility if the face model changes (do not change the model during migration), forgetting a table when adding `organization_id` (route/table inventory test).

---

## 6. Cameras: private connectivity, edge vs cloud recognition

**Rule: camera streams are never exposed to the public internet** and RTSP never leaves the school LAN unprotected.

Options, in order of recommendation:

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. Edge gateway (recommended)** | A small container/appliance at each site reads cameras on the LAN, runs detection + matching locally, and makes only **outbound** mTLS connections to the cloud (events, health, optional evidence, config/template sync). | No inbound firewall holes; least bandwidth; raw video never leaves the school; works through brief outages (buffers events); matches the current `live.py`/`health.py` design closely. | Needs a device or VM per site; software update process; templates are cached at the edge (encrypted, revocable). |
| B. Site-to-site VPN / SD-WAN, cloud workers pull RTSP | Private tunnel from school to cloud network; workers in the cloud decode streams. | Central compute, simple edge. | Continuous video upload (bandwidth and cost), raw video in the cloud (more privacy exposure), VPN operations per site, GPU/CPU cost grows with cameras. |
| C. Vendor VMS cloud connectors | Use camera/VMS vendor's cloud relay. | Least effort. | Third-party exposure of video, vendor lock-in; only if the school already uses it. |

Gateway design notes (Stage 4): outbound-only, per-gateway client certificate, signed configuration, local encrypted template cache refreshed on change and on consent withdrawal (**withdrawal must propagate to every gateway within a bounded time; gateways report their template version**), local presence tracking (no cross-site state needed because the dedup key is per camera), health already computed locally and reported, event buffering with idempotency keys, remote disable/kill switch.

What the browser webcam path becomes: unchanged for demos; in production it is a developer/test source only.

Recommendation on liveness: still absent. Before real deployment, add and independently evaluate a presentation-attack-detection approach, or document the residual risk to each customer. This is a prerequisite, not a cloud feature.

---

## 7. Real-time delivery at scale
- Replace `hub.py` with **Redis pub/sub** (or Postgres LISTEN/NOTIFY for the first stage) using tenant-scoped channels; each API instance subscribes and forwards to its connected SSE clients after re-checking tenant and site scope.
- Events are the source of truth in Postgres; the stream is a hint. Clients re-sync via REST after reconnect (already how the UI behaves).
- Sticky sessions are not required.

## 8. Deployment, scaling and operations
- **Containers** on a managed orchestrator (e.g. managed Kubernetes or a serverless container service). Separate scaling for API (CPU, request rate), realtime (connection count), workers (job queue).
- **Managed PostgreSQL** with Multi-AZ, automatic failover, point-in-time recovery, encryption at rest; start with one region, read replicas only if reporting needs them.
- **Object storage** for reference photos and evidence frames (SSE with per-tenant KMS key) instead of database blobs once volumes grow.
- **Networking**: private subnets for data stores and workers, WAF and DDoS protection at the edge, egress allow-list, no public IPs on data stores or cameras.
- **Environments**: dev -> staging (production-like, synthetic data only) -> production; infrastructure as code; deployments via CI with the full test suite, dependency and image scanning, and SBOM.
- **Scaling strategy**: the API is stateless; recognition scales with the number of sites because it runs on gateways; Postgres is sized by event rate (events are deduplicated per visit, which keeps the rate low); partition `events`/`audit_log` by time when needed.
- **Monitoring**: service metrics (latency, errors, queue depth), per-gateway heartbeat and version, camera-health aggregates (already produced), alerting to on-call, structured logs scrubbed of biometric and note content, dashboards per tenant for support. A gateway silent for N minutes raises a platform alert and a tenant-visible "site offline" alert.
- **Backups and restoration**: automated encrypted backups with PITR, cross-region copy, **KMS keys backed up under a separate policy**, quarterly restore drills into an isolated environment with recorded RPO/RTO results; restoring a deleted tenant is prevented by crypto-shredding semantics (documented).
- **Retention**: per-tenant policy for events, evidence, audit logs (audit retention is currently "never purge"; make it a policy), expired-registry purge, backup retention aligned to the shortest legal retention, tenant offboarding export + erasure workflow.

## 9. Compliance posture (needs your input, D4)
Facial recognition of children and staff is regulated in many jurisdictions (e.g. data-protection laws, biometric-specific statutes, school/child-privacy rules). Required product features beyond engineering: lawful basis and consent records per person (already modelled), parental/guardian consent workflow for minors, data protection impact assessment, data processing agreements with each organization, data-residency choice per tenant (hence `region`), subject access/erasure workflows, incident response and breach notification process. I recommend legal review **before** hosting any real biometric data.

## 10. Prerequisites and cost drivers (no figures invented)
**Prerequisites**: cloud account with organization-level guardrails; domain and DNS; certificate management; KMS and secrets manager; container registry and CI/CD; observability stack; on-call process; per-site hardware or VM for gateways and network cooperation from each school; legal review (section 9); an agreed support model.

**Cost drivers**: (1) number of sites x gateways (hardware, remote management); (2) number of cameras and frame-processing rate (CPU/GPU at the edge, or in the cloud if option B is chosen); (3) cloud egress/ingress if video is uploaded (option B only); (4) managed Postgres size and storage growth (events, evidence frames, audit logs); (5) object storage for photos/evidence and backup retention; (6) high-availability multiplicity (Multi-AZ, multiple regions per data-residency); (7) observability data volume; (8) KMS key count (one KEK per tenant) and request volume; (9) security tooling (WAF, scanning, penetration testing); (10) engineering and support time, which usually dominates. A costed estimate requires D5.

---

## 11. Staged implementation plan (each stage needs your explicit approval)

| Stage | Scope | Exit criteria (all must pass) | Not allowed in this stage |
|---|---|---|---|
| **0. Decisions** | Answer D1-D6. | Written decisions. | - |
| **1. Foundations** | Alembic baseline; engine abstraction; run all 97 tests on Postgres in CI; users/memberships tables (unused yet); stateless sessions in DB/Redis; login throttle in Redis. | Test parity SQLite = Postgres; migration up/down tested on a copy. | Touching real data; changing keys. |
| | **Stage 1 status: COMPLETE (local only), as accepted by the owner.** DONE - Alembic baseline `0001` + `0002` (organizations/users/memberships, unused), `DATABASE_URL` engine switch (SQLite stays the default), Postgres test mode (`TEST_DATABASE_URL`, refuses any database not named `*test*`). Verified locally: 97 passed on SQLite; 96 passed + 1 skipped (SQLite-only `secure_delete` test) on Postgres; migrations up/down/up tested on throwaway databases only. DEFERRED by owner decision - Redis-backed sessions and login throttle (moving sessions would change the working login; to be revisited with Stage 2 planning), and a CI workflow (no git repository yet). Stage 2 has not been started and needs separate approval. | | |
| **2. Tenancy** | `organization_id` everywhere; request-context dependency; repository layer; RLS policies; legacy-org backfill on a **copy**; tenant isolation test suite (section 3.3). | Isolation suite green; route-inventory check; two-tenant UI smoke test. | Cutover. |
| | **Stage 2 step 1 status (local only, awaiting owner review):** DONE - `organization_id` on 11 tables (audit_log nullable for platform entries), per-organization uniqueness; org taken only from the signed session; automatic query scoping + write guard + default-deny in `app/tenancy.py` (a session-level filter instead of a repository class); org-scoped live-event hub; Postgres RLS (migration 0004, verified with a non-superuser role); migration 0003 with backfill; `scripts/upgrade_legacy_db.py` (copy-only). NOT DONE - real users/Argon2/MFA/server-side sessions/lockout (step 2), RBAC with site scope, per-tenant keys (Stage 3), SSE re-authorization on revoked sessions, UI two-tenant smoke test. Known limit: the camera workers use an unscoped "system" session until the edge-gateway stage. | | |
| **3. Keys** | Envelope encryption with KMS (or local KMS emulator first); `key_id` on ciphertext; crypto-shredding path; import of existing Fernet key as legacy DEK v1. | Existing ciphertext decrypts unchanged; rotation and shred tests; backup/restore of keys rehearsed. | Re-encrypting production data without a verified backup. |
| **4. Gateway** | Extract worker + tracker + matcher into the edge service; mTLS enrollment; outbound event/health API; template sync incl. withdrawal propagation; offline buffering. | Soak test with synthetic streams (loss/reconnect, 24 h); withdrawal propagation SLA measured; **physical camera pilot at one site** (only then may "real camera verified" be claimed). | Exposing any camera port to the internet. |
| **5. Realtime + ops** | Redis pub/sub; multi-instance API; metrics, logging, alerts; backups and a restore drill. | Two API instances deliver each event once to the right tenant; restore drill documented with RPO/RTO. | - |
| **6. Staging cloud deployment** | IaC, WAF, TLS, secrets manager; synthetic data only; penetration test and isolation review. | Pen-test findings resolved; DPIA drafted. | Real biometric data. |
| **7. Pilot cutover** | Migrate the real database from the frozen copy (section 5.2) with dual-run; one organization. | Verification report matches; rollback tested; owner sign-off. | Deleting the old database. |

## 12. What this design deliberately leaves unchanged
The UI design, consent model and enforcement, the recognition pipeline and thresholds, the audit semantics, presence-gap logic, alert workflow, photo validation and replacement rules, and the existing encryption format (until the owner chooses to rotate). All existing tests remain the regression base.

## 13. Not verified
Nothing here has been built or run in any cloud. Specific unknowns that only prototyping can answer: gateway hardware sizing per camera count, RLS performance impact on the busiest queries, KMS request costs at scale, behavior of OpenCV/FFmpeg on the chosen gateway OS, and the actual latency of withdrawal propagation to gateways.
