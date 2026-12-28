# Hormuud SMS: deployment readiness review (Phase 2b-3c)

Read-only review, 2026-11-04. Nothing was changed in production code, data, migrations, `.env`, cameras or runtime configuration; no credential store was created; no network call was made; no SMS was sent.
Statuses: **VERIFIED** (confirmed from the actual code and a check run in this review), **UNVERIFIED** (an assumption or something only Hormuud/the deployment can confirm), **BLOCKED** (cannot proceed until resolved), **NOT APPLICABLE**.

## 1. Executive verdict

**The software side is complete and fail-closed. The integration is NOT ready for a live test, and must not be activated.**

- Everything that can be built and proven offline is built and proven: fail-closed modes, locked transport, DPAPI credential store, redaction, never-resend rule, recipient restrictions (section 3).
- Live sending is **BLOCKED** by facts only Hormuud can supply (section 5) and by deployment steps that do not exist yet (credential store, service account, antivirus, approved sender ID, approved test number).
- The adapter was built from public documentation only. It has never spoken to Hormuud. Ten behaviours it relies on are flagged `UNVERIFIED` in the code and all ten flags are `False`.

## 2. Components verified as complete

| Component | File | Status | Evidence |
|---|---|---|---|
| Hormuud adapter (Bearer and Basic, send, optional polling, documented codes 200/201/203-207/500) | `backend/app/smshormuud.py` | VERIFIED (against fixtures) | 45 tests; code table matches the contract |
| HTTPS transport (fixed host/port, 4 endpoints, POST only, verifying TLS, no proxy, no redirect, timeouts, capped answer, silent failures) | `backend/app/smstransport.py` | VERIFIED (against an in-test TLS server) | 103 tests pass, 2 skipped (Avast) |
| Delivery states NOT_SENT / POSSIBLY_SENT / PROVIDER_ACCEPTED / PROVIDER_REFUSED / UNKNOWN | `smsprovider.py`, `smstransport.py` | VERIFIED | contract table matches the code |
| Provider framework, config evaluation, redaction | `backend/app/smsprovider.py` | VERIFIED | 43 tests |
| Outbox: planner, sender, polling, watchdog, circuit breaker, paused-by-default switch, consent, test-number guard, audit | `backend/app/outbox.py` | VERIFIED | 37 tests |
| DPAPI credential store | `backend/app/smscredentials.py` | VERIFIED on the development account | 23 tests; PostgreSQL run also green |
| Store initialisation / rotation / removal script | `backend/scripts/store_incident_sms_credentials.py` | VERIFIED | needs real console, `--expect-account`, hidden prompts |
| Offline configuration check | `backend/scripts/check_incident_sms.py` | VERIFIED | run in this review: mode off, provider none, "real sending: NOT possible" |
| Contract and credential documentation | `docs/HORMUUD_SMS_CONTRACT.md`, `docs/HORMUUD_CREDENTIAL_STORE.md` | VERIFIED, with one stale passage (section 4, item D1) | |

## 3. Security and fail-closed verification

| # | Safeguard | Status | What was checked in the code |
|---|---|---|---|
| 1 | Live SMS disabled and fail-closed by default | VERIFIED | `config.py`: `INCIDENT_SMS_MODE` defaults to `off`; provider defaults to empty. `check_incident_sms.py` run: requested `off`, effective `off`. A requested live/live_test with any unmet condition becomes effective `dry_run`. The incident engine itself is off unless `HEALTH_INCIDENTS_ENABLED=true`. Runtime switch: no row = paused. |
| 2 | Network activation locked | VERIFIED | `smstransport.NETWORK_ACTIVATION_APPROVED = False` (printed in this review). Even with `INCIDENT_SMS_NETWORK=enabled` in the environment, `activation_problems` still returns the program-lock reason. The transport is also refused when the mode is not live/live_test and under the test runner. `smshormuud._factory` goes through `build_transport`; otherwise `NoTransport` (refuses to connect). |
| 3 | No credentials from `.env` or environment fallback | VERIFIED | `smsprovider.provider_env`: a real provider's credentials come only from the store; environment and `.env*` credential names are reported and ignored (`env_problems`, run against the real project root: no hits). The only `os.environ` reads in the SMS modules are the account/path lookups and non-secret switches. `.env` has 0 SMS/Hormuud/Twilio/incident lines and its modification time (2026-11-01) predates this work. |
| 4 | DPAPI protected; restricted to the intended account and SYSTEM | VERIFIED in code and by test on the development account; UNVERIFIED under the final service account | User-scope DPAPI with application entropy (only the same account on the same computer can decrypt). Folder created with inheritance removed and rights for the running account and SYSTEM only; every load rechecks and refuses broad groups or inheritance. Refuses project, Dropbox/OneDrive/etc., network and junction locations. Never run under the final service account yet. |
| 5 | Secrets cannot leak to logs, APIs, audit, database, diagnostics | VERIFIED (by test and by search) | The SMS modules contain no `log.*` or `print` calls; loaded secrets are registered so scrubbing and the log filter cover them; status/config/CLI output shows field names and presence only. Outbox audit lines contain the recipient label, not the number. Canary test scans logs, reports, database, API answers and files. Residual: decrypted values stay in process memory while the server runs (section 8, R6). |
| 6 | Unknown send outcomes never resent | VERIFIED | `outbox.py`: timeout, transport error (`POSSIBLY_SENT`), unclear answer, code 500 and unknown codes all end as `unconfirmed` "not re-sent"; interrupted `sending` rows are marked `unconfirmed` by the watchdog. The only requeue path is status `retry`, which the Hormuud adapter returns only for `NOT_SENT` (token failure or no byte written), when nothing reached the provider. |
| 7 | Unregistered/unauthorised recipients cannot receive incident SMS | VERIFIED | There is no API field that accepts a phone number (`SwitchIn` carries only `paused`, `reason`, `confirm`). Recipients are chosen by the planner from `Officer` rows that are active, of the same organisation, with the fault role/permission in the camera's group; at send time the officer must still be active, same organisation, have recorded SMS consent, and the switch must be resumed. In `live_test` the decrypted number must also equal the single approved test number, with a daily cap and a `[TEST]` prefix. |
| 8 | Twilio identity-alert path unchanged | VERIFIED (by absence of linkage; no version control to diff) | Twilio appears only in `config.py` and `notify.py`. `notify.py` last modified 2026-10-26, before the SMS work. No SMS module imports it and `notify.py` imports none of them. |
| 9 | Face Recognition, cameras, NVR untouched | VERIFIED (by absence of linkage; no version control to diff) | `face.py`, `live.py`, `nvr.py`, `service.py` last modified 2026-10-30 to 11-01 (earlier phases); none imports any SMS module. No migration after 0024. `crypto.py` shows a 2026-11-03 modification from an earlier approved phase; the first-use key race there is still deliberately unfixed. |
| 10 | Real credential store absent | VERIFIED | `%LOCALAPPDATA%\SoydenCCTV` does not exist. |

Focused checks run in this review (no network): `check_incident_sms.py`; a constants/activation probe (`NETWORK_ACTIVATION_APPROVED=False`, 10 `VERIFICATION` flags all `False`, `STATUS_VOCABULARY == {}`); `env_problems()` against the real project root (none); code searches listed above; and a targeted test subset (locks, activation, unconfirmed/possibly-sent, consent, pause, canary, environment rejection): **78 passed, 1 skipped**. Full suites were not rerun (they passed at the end of 2b-3b).

## 4. Remaining technical blockers

| Id | Item | Status | Detail |
|---|---|---|---|
| B1 | Hormuud answers (section 5) | BLOCKED | Several rules are assumptions and must not reach production unconfirmed. |
| B2 | Credential store not initialised | BLOCKED (expected) | Created only by the deployment team under the final service account. |
| B3 | Final Windows service account | BLOCKED | Does not exist yet; store ACL/DPAPI behaviour untested under it. |
| B4 | Antivirus interception of TLS | BLOCKED | Avast Web/Mail Shield intercepts TLS on this computer and would see the credentials. HTTPS scanning must be handled for the server process (scoped, not global; no weakening of certificate checks) on the production computer. The real production computer has not been examined. |
| B5 | Approved sender ID and a Hormuud test number | BLOCKED | Required before any live test. |
| B6 | Transport activation | BLOCKED (by design) | `NETWORK_ACTIVATION_APPROVED` is changed only in a separately approved step. |
| B7 | Delivery-status mapping | BLOCKED | `STATUS_VOCABULARY` is empty, so no message can ever show "delivered" until real values are observed and approved. |
| B8 | Callback delivery reports | NOT APPLICABLE for now | Needs a public address that the project neither has nor builds; polling is the only path and it is off by default. |
| D1 | Stale text in `HORMUUD_SMS_CONTRACT.md`, section "Configuration" | UNVERIFIED (documentation defect, not a safety defect) | It still says "This version has no network transport... Phase 2b-3". Section "The network transport (2b-3a)" and the code are correct. Likewise the `smstransport.py` header names "2b-3c" as the activation step; the activation step is a later, separately approved stage. Both need correcting in a documentation-only change if approved. |

## 5. Exact questions and information required from Hormuud

Every row is **UNVERIFIED** today. The adapter never treats any of them as fact.

| # | Topic | What to ask | Today (code flag) |
|---|---|---|---|
| 1 | Authentication method | Which does our account use, Bearer (token) or Basic? Are the "API keys" of the customer portal (`mysms.hormuud.com`) the same as the API username/password of the older PDF (`business.hormuud.com`)? Basic header exact form: `username:password` with or without a space? | The method is chosen explicitly by us; the portal question is open |
| 2 | Token | Token lifetime, `expires_in`, `token_type`, whether refresh exists, token error response (status and body) | `token_lifetime_and_response_fields`; no token is cached, one is requested per send |
| 3 | Sender ID | Format rules (length, characters), approval process and time, whether `senderid` is required or optional (help site says required, 2022 PDF says optional), what happens with an unapproved ID | `sender_id_rules`; always sent |
| 4 | Phone numbers | Accepted forms (`61xxxxxxx`, `252...`, `+252...`), which operators and prefixes are supported, international routes, behaviour for numbers on other networks | `number_form_252_to_9_digits`; only `+252` plus nine digits is converted, everything else refused |
| 5 | Delivery status | Complete list of `Status` / `DLRStatus` values and meaning (delivered, failed, pending, expired...), response examples for each | `delivery_status_values`; nothing is mapped |
| 6 | Delivery polling and callback | Authentication of `api/GetDelivery` and the callback URL; whether `MessageId` is required; how long a report remains available; callback method and retry behaviour; whether polling can replace the callback | `delivery_endpoints_authentication`; polling off by default |
| 7 | Limits | Messages per second/minute/day, maximum message length and parts (code 206), concurrency limit, throttling behaviour and its error | `rate_and_length_limits` |
| 8 | Pricing and billing | Price per message and per part, whether failed/refused/expired messages are billed, meaning of `TotalSMS`, prepaid or postpaid, low-balance notifications, balance query endpoint | not recorded as "billed" |
| 9 | `refid` | Is `refid` unique, de-duplicated or only a reference? What happens on a second send with the same `refid` (rejected, ignored, sent twice)? Is a message lookup by `refid` possible after an unclear answer? | `refid_deduplication`; no idempotency claimed, unclear sends are never resent |
| 10 | Errors and body shapes | Where codes appear (body field, HTTP status or both); HTTP statuses used; full code list beyond 200/201/203-207/500; meaning of 500 (accepted or not); code for rate limiting, malformed JSON, expired token, unsupported number; error body examples | `error_response_body_shape`, `code_to_decision_mapping` |
| 11 | Timeouts and availability | Expected response time (one sample shows 18 s), recommended client timeout, sandbox/test environment, maintenance windows, IP allow-listing, SLA | `timeouts` |
| 12 | Account and compliance | Is there a sandbox or free test allowance; message content rules (language, Unicode, URLs); opt-out requirements; data-retention of messages | not addressed |

## 6. Deployment-team checklist

- [ ] Create the final dedicated, least-privilege Windows service account; the server runs as it
- [ ] Confirm the production computer's antivirus: scope the TLS-inspection exception to the server process / the one Hormuud host, never global, no weakening of certificate verification
- [ ] Obtain from Hormuud: credentials, approved sender ID, answers to section 5
- [ ] Initialise the store as the service account (`runas`, then `store_incident_sms_credentials.py init --expect-account ...`), following `docs/HORMUUD_CREDENTIAL_STORE.md`
- [ ] Run `status` and `check_incident_sms.py` as that account: store ready, no environment/`.env` problems
- [ ] Confirm no credential exists in `.env`, services, scheduled tasks, batch files or environment variables
- [ ] Confirm the credential folder is local, outside the project and every synchronised folder, and has only the service account and SYSTEM
- [ ] Confirm outbound HTTPS to `smsapi.hormuud.com:443` is permitted from the server (do not test it with real credentials)
- [ ] Enable consent for the intended officers only; confirm roles and phone numbers
- [ ] Leave mode `off`/`dry_run`, switch paused, `NETWORK_ACTIVATION_APPROVED` `False`

## 7. Approval checklist for a future controlled live SMS test (separate approval)

All must be ticked and approved in writing before anything is activated:

- [ ] Section 5 answered by Hormuud in writing; each affected `VERIFICATION` flag, the contract and the tests will be changed together, deliberately
- [ ] Items 1-4 (authentication, sender ID, number form, error codes) confirmed at minimum
- [ ] Credential store initialised under the final service account and checked
- [ ] Single approved test number named (not stored in `.env`, not in the repository) and its owner's consent recorded
- [ ] Sender ID approved by Hormuud
- [ ] Antivirus handled as in section 6
- [ ] Prepaid balance sufficient and a spending limit agreed
- [ ] Mode `live_test` only (never `live`); daily test cap understood; switch resumed by an administrator for the test only, then paused again
- [ ] Code change: `NETWORK_ACTIVATION_APPROVED = True`, made and reviewed as its own step, with `INCIDENT_SMS_NETWORK=enabled` set for the test only
- [ ] Rollback plan: pause the switch, set mode `off`, set the constant back to `False`, `remove` the store if the credentials may be exposed
- [ ] Observation plan: record the real status values, response bodies and timings (secrets and numbers redacted), then decide the vocabulary mapping in a further approved step
- [ ] Explicit statement that the Twilio path, Face Recognition, cameras and NVR are out of scope and untouched

## 8. Unresolved risks and impact

| Id | Risk | Impact | Mitigation in place |
|---|---|---|---|
| R1 | Number form wrong (`61xxxxxxx` vs `252...`) | Alerts rejected (code 207) or not delivered | Safe failure; learned only in the controlled test |
| R2 | Delivery authentication or status values wrong | No delivery confirmation; messages end "no delivery report" | Polling off; nothing is claimed delivered |
| R3 | `refid` not de-duplicated | Duplicate messages possible only if we resent; we never resend an unclear send | Never-resend rule; a lost alert is preferred to duplicates |
| R4 | Code 500 meaning unknown | A message may or may not have been sent | Recorded as `unconfirmed`, never resent; operators see it |
| R5 | Antivirus interception of TLS | Credentials visible to the antivirus; connection aborts | Verifying TLS kept; failure shown as a configuration problem; deployment-team step |
| R6 | Decrypted credentials live in process memory while the server runs; a local administrator or malware running as the service account can use them | Credential theft on a compromised server | Dedicated least-privilege account, no secrets on disk in clear, redaction; accepted residual risk of DPAPI |
| R7 | Store is tied to one account and computer | Loses access if the account or computer changes | Documented re-initialisation; credentials can be re-issued |
| R8 | Hormuud rate limits and pricing unknown | Throttling or unexpected cost during an incident burst | Internal rate limits, circuit breaker, daily test cap; real limits to be set from section 5 |
| R9 | No version control | The "unchanged" claims for Twilio, Face Recognition, cameras and NVR rest on file times and absence of imports, not a diff | Recommend a baseline checksum or repository before activation |
| R10 | First-use encryption-key race (`crypto.py`) and camera-worker race | Out of scope; unchanged | Not touched; need their own approval |
| R11 | Delivery to a single provider | No failover if Hormuud is down | Alerts remain in the dashboard and audit trail; failover would be a separate design |
