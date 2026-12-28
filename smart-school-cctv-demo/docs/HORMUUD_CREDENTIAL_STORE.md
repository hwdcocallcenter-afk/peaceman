# Hormuud credential store (Phase 2b-3b)

Where the Hormuud API credentials live, who can read them, and how the **deployment team** initialises, rotates and removes them.
Nothing in this stage contacts Hormuud, sends an SMS, or enables `live_test`/`live`. The store does **not exist yet**: it is created only by the deployment team, after deployment.

## How it works

- Windows **DPAPI, user scope**. The secret is encrypted by Windows with a key derived from the Windows account that runs the initialisation script. Only that same account, on that same computer, can decrypt it. The file is useless if copied elsewhere.
- The storage is **NOT bound to the HP account** or to the development computer. Nothing in the code names a fixed account. The folder is derived at run time from the account that is running:
  `%LOCALAPPDATA%\SoydenCCTV\secrets\incident_sms_hormuud.dpapi`
  (override with the path variable `INCIDENT_SMS_CREDENTIALS_DIR`, which is a folder path, not a secret).
- The account that initialises the store must be the **service account that will run the server** (a dedicated, least-privilege Windows service account). The script enforces this with `--expect-account`.
- The store holds: authentication method, API username, API password, approved sender ID, and optionally the single approved test number. Nothing else.

## What is refused

| Refused | Why |
|---|---|
| Any folder inside the project | the project is backed up and synchronised |
| Any folder inside Dropbox (found from Dropbox's own `info.json`), OneDrive, Google Drive, iCloud, Box, or a folder named like them | synchronised copies of a secret |
| Network paths (`\\server\share`) | not local |
| Junctions / symlinks that lead into any of the above | resolved before the check |
| A folder whose access rights are inherited, or granted to Everyone / Users / Authenticated Users / similar | checked on **every load**, by SID, in any Windows language |
| Credentials in the process environment or in any `.env*` file (except `.env.example`) | **no environment fallback**: they are rejected by name and ignored; the system stays in `dry_run` until they are removed |
| Credentials or the test number given on the command line | shell history and process lists leak them; values are typed at hidden prompts only |
| Running without an interactive console | the script cannot be fed from a pipe or a file |

The folder is created with inheritance removed and rights for **only the running account and SYSTEM**.

## Initialisation by the deployment team (after deployment)

Prerequisites: the final Windows service account exists, the server will run as that account, and the Hormuud credentials and approved sender ID have been issued to the organisation.

1. Open a console **as the service account**, for example:

   ```
   runas /user:DOMAIN\svc-cctv powershell
   ```

2. In that console:

   ```
   cd <project>\backend
   .venv\Scripts\python scripts\store_incident_sms_credentials.py init --expect-account "DOMAIN\svc-cctv"
   ```

   If the script is running as any other account it refuses (`--expect-account` must match the running account exactly).
3. Answer the prompts. The username, password (typed twice) and test number are not echoed. Leave the test number empty unless the controlled live test has been approved; it can be added later by `rotate`.
4. Check, as the same account:

   ```
   .venv\Scripts\python scripts\store_incident_sms_credentials.py status
   .venv\Scripts\python scripts\check_incident_sms.py
   ```

   Both print presence and field **names** only, never a value. `check_incident_sms.py` must show the credentials as present and ready, and no `.env`/environment problems.
5. Do **not** put any of these values in `.env`, a service definition, a scheduled task, a batch file or an environment variable. If one is found there, the system refuses to use the store until it is removed.

The server's mode stays `dry_run` (and the runtime switch stays paused) until the later, separately approved, live-test stage. Initialising the store does not enable anything.

## Rotation

When Hormuud issues a new password, or the test number must change: run the same console as the service account:

```
.venv\Scripts\python scripts\store_incident_sms_credentials.py rotate --expect-account "DOMAIN\svc-cctv"
```

Type `ROTATE` to confirm and enter **all** the values again. The existing store must be readable by this account (that is the proof of authority). The new file is written to a temporary name, flushed, read back and verified, and only then replaces the old one atomically. If anything fails the old store is left exactly as it was. No backup copy of the old secret is kept. Restart the server afterwards so it reloads (the cache is also keyed on the file's timestamp and size).

## Removal

```
.venv\Scripts\python scripts\store_incident_sms_credentials.py remove --expect-account "DOMAIN\svc-cctv"
```

Type `REMOVE` to confirm. The file is overwritten with random bytes and then deleted, and the secrets are forgotten by the running process. Then **rotate the API password in the Hormuud portal** so that whatever was stored no longer works. With no store, sending falls back to `dry_run`.

## If the service account changes (or the computer is replaced)

DPAPI cannot decrypt another account's file, by design. The store must be re-initialised under the new account: run `remove` as the old account if possible (or delete the folder), then `init` as the new account with credentials re-issued by Hormuud. Do not try to copy the file between accounts or computers.

## Backups

The credential folder is outside the project and every synchronised folder, so project backups and Dropbox do not contain it. Do not add it to any backup: it cannot be restored to another account, and the credentials can simply be re-issued. The folder holds an append-only `store.log` with the event (created / rotated / removed), time and account, never a value.

## Logs and reports

Every loaded secret is registered for redaction: log lines, audit records, API answers, `check_incident_sms.py` and the script print presence and field names only. The test number is shown masked. The test-suite checks this with canary values in logs, reports, the database, API responses and files.

## Antivirus (Avast)

Avast Web/Mail Shield intercepts TLS, including loopback. This stage never contacts Hormuud, so nothing changes; the transport stage (2b-3a, still locked) documents the finding. Do not disable Avast globally and do not weaken TLS verification; if the shield must be excepted, scope it to the one Hormuud host on the server only, and only at the approved live stage.

## Troubleshooting

| `status` says | Meaning |
|---|---|
| not present | not initialised yet (expected before deployment) |
| cannot be decrypted | the file belongs to another account or computer, or was damaged: re-initialise |
| access rights inherited / broad group | someone loosened the folder; fix the rights (running account + SYSTEM only), then check again |
| inside the project / synchronised folder | the folder override points somewhere forbidden |
| credentials in environment / `.env` | remove them from there (names are listed, values never) |

## Checklist for the deployment team

- [ ] Final service account exists; the server runs as it
- [ ] `init` run as that account with `--expect-account`
- [ ] `status` and `check_incident_sms.py` show ready, no environment problems
- [ ] No credential in `.env`, services, tasks or batch files
- [ ] Mode still `dry_run`, switch still paused
- [ ] Nothing sent; the script never contacts Hormuud
