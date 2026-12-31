# PRAgent developer, deployment and troubleshooting guide

End users: see [INSTALL.md](../INSTALL.md). This guide is for whoever develops, packages or hosts PRAgent.

## 1. Architecture in one page

PRAgent is **one process**: a Flask app served by **waitress**. It serves the frontend (`static/`, vanilla JS,
no build step) and the JSON API (`/api/v1/...`) on the same port, so no reverse proxy or separate frontend
server is needed.

```
browser ──HTTP──► waitress ─► Flask app (pragent/app.py)
                                ├─ SessionStore (sessions.py)   in memory: session id → GitHub token, session-only AI keys
                                ├─ Store (store.py)             SQLite: profiles, credentials (encrypted), repos, reviews …
                                ├─ Vault (vault.py)             Fernet encryption of saved credentials; key file kept apart
                                ├─ JobManager (jobs.py)         background review jobs (threads), cancel on sign-out
                                └─ per-user model pools (llm.py) built from that user's authorized keys only
```

- **Users.** A profile is created on first sign-in (name + GitHub token, checked with `GET /user`). One profile
  per GitHub account.
- **Credentials.** A user's GitHub token and AI provider keys are used **only** for that user's requests:
  - GitHub calls go through `sess.github`, a client built from the session's token.
  - Review jobs get `ai_for(sess)`: model pools built from the keys this user has **authorized**. No key means no
    pools, and AI endpoints answer `409 ai_not_configured`.
  - The server never reads user credentials from the environment, and never returns a secret to the browser
    (only a masked hint such as `••••k9Qz`).
- **Per-user data.** Everything a user creates carries their `profile_id`: saved repositories (`profile_repos`),
  reviews, decisions, dismissals, cached AI answers (`llm_cache`, key = SHA-256 of owner + request, pruned after
  30 days) and review events. Reads filter by owner (`profile_id IS ?`), so one user never sees another's reviews.
  Inserts of owned rows only happen while the owner exists (`_OWNER_ALIVE` in `store.py`), so a review still
  running when its account is deleted cannot write data back. Only the repository metadata table (`repos`) is
  shared; rows nobody has saved any more are removed. Project briefs are an in-memory cache keyed per user
  (at most 200 entries). Rows with no owner come only from tests and the offline evaluation harness; databases
  from versions that shared reviews are upgraded by deleting those owner-less rows (logged once at start-up).
- **Process model.** Sessions and running jobs live in memory, so run **one** PRAgent process per database. Do not
  scale it out behind a load balancer. Restarting ends every session; saved credentials make that painless.

Review pipeline, models and rules: see the [README](../README.md) sections 3, 5 and 7.

## 2. Security model

| Topic | Implementation |
| --- | --- |
| Consent | Saving is never the default. The sign-in form, AI key form and privacy page require an explicit *save encrypted* or *this session only* choice (`consent_required` otherwise). Permission to **use** an AI key (`authorized`) is a separate flag from permission to **save** it, and can be withdrawn without deleting the key. |
| Encryption at rest | `vault.py`: Fernet (AES-128-CBC + HMAC-SHA256) from `cryptography`. Each secret is sealed with its owner and purpose (`profile:<id>:github`, `profile:<id>:groq` …), so a blob copied into another row does not decrypt. A SHA-256 fingerprint is stored for equality checks. |
| Encryption key | One per installation, never in code or images. Order: `PRAGENT_MASTER_KEY` (env), `PRAGENT_MASTER_KEY_FILE` (e.g. a Docker secret), otherwise `pragent.key` in the key directory, created on first start with owner-only permissions. The key directory is separate from the database (Docker: separate volume; portable: `%LOCALAPPDATA%`, not next to the exe). If the key cannot be loaded, saving is disabled (`503 vault_unavailable`) and session-only use still works. |
| Session-only credentials | Kept in `SessionStore` memory only. Dropped on sign-out, idle timeout (`PRAGENT_SESSION_IDLE_MINUTES`), absolute timeout (`PRAGENT_SESSION_MAX_HOURS`) or restart. Ending a session cancels its jobs. |
| Cookies | `pragent_session`: Flask-signed, httpOnly, SameSite=Strict, holds only a random session id. The signing key is regenerated on every start. `pragent_device`: random id (path `/api/`, httpOnly, Strict) used for the *Continue as …* list; only its SHA-256 is stored, and links expire after `PRAGENT_REMEMBER_DAYS`. Set `PRAGENT_SECURE_COOKIES=true` behind HTTPS. |
| Returning users | *Continue as* works only from a browser linked to that profile, and only if the user saved the token. The saved token is decrypted and re-checked with GitHub (expired, revoked or different-account tokens ask for a new token). |
| Isolation | Credentials are keyed by profile id; sessions hold the profile id; every credential endpoint uses the caller's session. Tests cover cross-user access (`tests/test_api.py`). |
| Logs and errors | `redact.py` is a filter on every log handler. It masks anything shaped like a GitHub token, an AI key (`fai_`, `gsk_`, `nvapi-`, `sk-or-` …) or a `Bearer`/`api_key=` value, including in tracebacks. Error messages are written without credentials. |
| Browser hardening | CSP `default-src 'self'` (no inline script), `X-Frame-Options: DENY`, `nosniff`, `no-referrer`, `Cache-Control: no-store` for the API. |
| Upgrades from older versions | Tokens saved by older versions (DPAPI or a key next to the DB) are wiped at start-up and the old key file is retired; those users sign in once more. |
| Deletion | *My Account*: stop saving the token, remove any AI key, or **Delete Account**. Every entry point (My Account, the sign-in page) calls `DELETE /api/v1/account` → `AccountService.delete` (`accounts.py`): `Store.delete_account` removes all of the account's rows in one `BEGIN IMMEDIATE` transaction with `secure_delete` on (all or nothing; a failure answers `503 deletion_failed` and nothing is deleted), then its jobs are cancelled and forgotten, all its sessions end (dropping in-memory tokens and keys) and its in-memory briefs are cleared. Proof of ownership is the signed-in session or, from the sign-in page, the account's GitHub token checked with GitHub. *Remove* (`DELETE /api/v1/profiles/<id>`) only unlinks this browser. |

Limits: anyone with both the database **and** the key file can decrypt saved credentials, so protect the host
and backups that contain both. PRAgent has no passwords of its own: GitHub token ownership is the identity.
Keep `PRAGENT_HOST=127.0.0.1` unless you put PRAgent behind an HTTPS reverse proxy that you trust.

## 3. Run from source

Python 3.9 or newer (3.12 recommended).

```powershell
cd C:\path\to\PRAGENT
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt       # runtime + pytest, pyflakes, pyinstaller
python -m pragent                         # http://localhost:5000
```

macOS / Linux: `python3 -m venv .venv && . .venv/bin/activate`, then the same.

> Behind a corporate PyPI mirror: `pip install -r requirements-dev.txt --trusted-host <host> --index-url <mirror-url>`.
> The URL usually contains personal credentials. Never commit it or write it into a project file.

Optional server settings: copy `config.example.env` to `config.env`. A `.env` file is still read for backwards
compatibility. Real environment variables win over both.

## 4. Configuration reference (server settings only)

| Variable | Default | Meaning |
| --- | --- | --- |
| `PRAGENT_HOST` | `127.0.0.1` | Listen address. Docker sets `0.0.0.0` inside the container and publishes on `127.0.0.1` only. |
| `PRAGENT_PORT` | `5000` | Port. The portable build picks the next free port when this is not set. |
| `PRAGENT_THREADS` | `8` | waitress worker threads (2–32). |
| `PRAGENT_DB` | `data/pragent.db` (source) | SQLite file. Docker: `/data/pragent.db`; portable: `data\pragent.db` next to the exe. |
| `PRAGENT_KEY_DIR` | per-user folder | Key directory: `%LOCALAPPDATA%\PRAgent\keys`, `~/Library/Application Support/PRAgent/keys`, or `$XDG_CONFIG_HOME/pragent/keys` (`~/.config/pragent/keys`). Docker: `/keys`. |
| `PRAGENT_MASTER_KEY` / `PRAGENT_MASTER_KEY_FILE` | unset | Supply the Fernet key yourself (env value or file path) instead of the key file. |
| `PRAGENT_SESSION_IDLE_MINUTES` | `240` | Sign out after this much inactivity (minimum 5). |
| `PRAGENT_SESSION_MAX_HOURS` | `24` | Absolute session length. |
| `PRAGENT_REMEMBER_DAYS` | `90` | How long a browser keeps its *Continue as* list. |
| `PRAGENT_SECURE_COOKIES` | `false` | `true` when served over HTTPS. |
| `USE_SYSTEM_CERTS` | `true` | Use the OS certificate store via `truststore` (TLS-inspecting proxies). |
| `LLM_MASTER`, `LLM_WORKERS` | lists in `pragent/llm_provider.py` | Model line-up for everyone (comma-separated `provider:model`). Model names only, never keys. |
| `LLM_MAX_PARALLEL` | `3` | Worker models checking rules at the same time (1–8). |
| `TRACEAI_ENABLED` | `false` | Export traces to Future AGI (needs `FI_API_KEY`, `FI_SECRET_KEY`, `fi-instrumentation`). |

Developer-only, read **only** by `python -m pragent.eval` (live mode): `GITHUB_TOKEN`, `FREEAI_API_KEY`,
`GROQ_API_KEY`, `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`, `SAMBA_NOVA_API_KEY`. The web app ignores them.

## 5. Tests and checks

```powershell
python -m pytest -q                       # offline suite: no network, no keys
python -m pyflakes pragent tests          # lint
py -3.9 -m compileall -q pragent          # the code must stay Python 3.9 compatible
python -m pragent.eval --offline          # golden-set eval on recorded data with scripted models
python -m pragent.eval                    # live eval with your own keys from the environment (developer tool)
```

## 6. Deployment

### Docker (recommended for hosting)

Files: `Dockerfile`, `docker-compose.yml`, `.dockerignore`, launchers `start.bat`/`stop.bat`/`start.sh`/`stop.sh`.

- Image: `python:3.12-slim`, runtime requirements only, runs as uid 10001 (`pragent`), `HEALTHCHECK` on
  `/api/v1/health`, `python -m pragent` handles `SIGTERM` (`docker stop`) like Ctrl+C. The image contains no
  secrets: `.dockerignore` excludes `.env*`, `config.env`, `data/`, `keys/`, tests and docs.
- Compose: publishes `127.0.0.1:${PRAGENT_PORT:-5000}` only; two named volumes (`pragent-data` → `/data`,
  `pragent-keys` → `/keys`); read-only root filesystem with a `/tmp` tmpfs; `cap_drop: ALL`;
  `no-new-privileges`; `restart: unless-stopped`; `init: true`. The optional `config.env` is passed with
  `env_file … required: false`, which needs **Docker Compose 2.24 or newer**. Container paths and port are pinned in
  `environment:`, so `config.env` cannot move them.
- Commands: `docker compose up -d --build` (start or upgrade), `docker compose stop` (stop), `docker compose logs
  -f pragent`, `docker compose down` (remove the container, keep the volumes). `docker compose down -v` deletes
  the volumes, including the database and the encryption key.
- Changing the host port: `PRAGENT_PORT` in `config.env` is read by the launchers. When calling Compose
  directly, set it in the shell (`PRAGENT_PORT=5050 docker compose up -d`).
- Bring-your-own key: mount a Docker secret and set `PRAGENT_MASTER_KEY_FILE=/run/secrets/pragent_key`. Generate
  the key with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.
- Bind mounts instead of volumes: the host folders must be writable by uid 10001.

### HTTPS / reverse proxy (optional)

Not needed for single-computer use. To share one PRAgent with a team, put it behind a TLS reverse proxy and set
`PRAGENT_SECURE_COOKIES=true`. Keep the container published on `127.0.0.1` and let only the proxy reach it.
Example (Caddy):

```
pragent.example.internal {
    reverse_proxy 127.0.0.1:5000
}
```

Everything is under one origin (`/` and `/api/v1/…`); no path rewriting or WebSocket setup is needed.
Restrict access at the proxy (VPN, SSO) if the host is reachable by people who should not use it.

### Portable Windows build (no Python or Docker on the target machine)

```powershell
pip install -r requirements-dev.txt
python scripts/build_portable.py
```

- Output: `dist\PRAgent\` (`PRAgent.exe`, `_internal\`, `README.txt`, `config.example.env`) and
  `dist\PRAgent-windows.zip` (about 18 MB).
- Build on the target operating system. Entry point: `packaging/portable_main.py`. It:
  - reads `config.env` next to the exe;
  - stores the database in `data\` next to the exe and leaves the key in `%LOCALAPPDATA%\PRAgent\keys`;
  - picks the first free port from 5000 unless `PRAGENT_PORT` is set;
  - opens the browser when `/api/v1/health` answers;
  - when another PRAgent already runs, just opens it;
  - on a fatal error, keeps the window open with the message.
- The exe is not code-signed, so SmartScreen warns on first run. Sign it with your organization's certificate
  (`signtool`) if you distribute it widely.

## 7. Operations

- **Health:** `GET /api/v1/health` → `{"status": "ok", "version": "1.0.0"}`.
- **Logs:** stdout/stderr (Docker: `docker compose logs`). Tokens and keys are redacted.
- **Exit codes:** `2` means the port cannot be used or the database cannot be opened. The log says which, and
  what to do.
- **Backup:** the database alone is enough for reviews and settings. Saved credentials additionally need the key.
  Back the two up separately, or accept that users re-enter tokens after a restore.
- **Key loss or rotation:** a new key is created automatically when none exists. Credentials saved with the old
  key then fail to decrypt: they are flagged, a warning is logged, and their owners are asked to enter them
  again. There is no in-place re-encryption.
- **Schema upgrades:** `Store._migrate` adds missing columns at start-up. No manual migration step is needed.

## 8. Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `Port 5000 cannot be used …` and exit code 2 | Another program (or another PRAgent) uses the port, or Windows reserved it (WinError 10013). Set `PRAGENT_PORT`. On Windows, `netsh interface ipv4 show excludedportrange protocol=tcp` lists reserved ranges. |
| `Cannot open the database at …` and exit code 2 | The folder is missing or read-only, the disk is full, or the file is locked by another PRAgent. Check `PRAGENT_DB`. |
| Sign-in form says saving is *Not available* / API `503 vault_unavailable` | The key could not be loaded or created: `cryptography` is missing, the key dir is not writable, or `PRAGENT_MASTER_KEY(_FILE)` is invalid. The start-up log has the reason. Session-only use keeps working. |
| `A new encryption key was created, but N credential(s) saved earlier exist` (log) | The key directory changed (different user, `PRAGENT_KEY_DIR`, lost `pragent-keys` volume). Restore the old key, or let users re-enter their credentials. |
| `409 credential_unreadable` / *can no longer be read on this server* | Same as above, for one credential. The user re-enters it. |
| `401 session_expired` | Idle or absolute timeout, or a restart. Expected. |
| `401 github_unauthorized` | The user's token was revoked or expired during a session. The user signs in with a new token. |
| `409 ai_not_configured` | The user has no authorized, usable AI key. They add one on AI Models. |
| AI calls fail with *Can't reach the AI provider* | Firewall or proxy. `USE_SYSTEM_CERTS=true` (default) fixes most TLS-inspection errors. Blocked providers are skipped. |
| `docker compose` rejects `env_file` with `path`/`required` | Compose older than 2.24. Update Docker Desktop, or delete the `env_file` block. |
| Container keeps restarting | `docker compose logs pragent`. Usually volume permissions with bind mounts (uid 10001). |
| Docker build fails on a corporate network | The build downloads Python packages from PyPI. Configure Docker Desktop's proxy settings, build where PyPI is reachable, or use the portable build. Do not pass a credential-bearing mirror URL as a build argument: build arguments stay visible in the image history. |
| Launcher says the port is used but nothing is listening | Another container publishes it: `docker ps`. |

## 9. API (JSON, used by the frontend)

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health` | Health check (public). |
| `GET /api/v1/config` | Public configuration status. Never shows secrets. |
| `GET/POST/DELETE /api/v1/session` | Who is signed in; sign in with `{"name", "token", "save_token": true\|false}`; sign out. |
| `POST /api/v1/session/resume` | *Continue as* `{"profile_id": 1}` (only from a remembered browser, only with a saved token). |
| `GET /api/v1/profiles`, `DELETE /api/v1/profiles/<id>` | This browser's remembered profiles (no secrets); remove one from this browser. |
| `GET /api/v1/account` | The signed-in user's token storage, AI keys (masked), session limits. |
| `PUT /api/v1/account/github-token` | `{"save": true\|false}`: start or stop saving the GitHub token. |
| `DELETE /api/v1/account` | `{"confirm": "DELETE", "profile_id"?: 1, "token"?: "ghp_…"}`: permanently delete the account and all of its data. Proof: the session, or `token` (sign-in page). `200 {"deleted": true, "removed": {table: rows}, "warnings": []}`; errors `400 confirmation_required / invalid_profile / invalid_token`, `401 login_required / session_expired`, `403 forbidden` (profile_id is not the caller's), `404 profile_not_found`, `503 deletion_failed` (nothing deleted). |
| `GET /api/v1/ai/providers` | Providers with the user's key status (masked), sign-up links, AI readiness. |
| `POST /api/v1/ai/keys/<provider>/validate` | Validate `{"key"}` without saving, or re-check the stored key (no body). |
| `PUT /api/v1/ai/keys/<provider>` | Add or replace a key: `{"key", "authorized": true, "save": true\|false}`. |
| `PATCH /api/v1/ai/keys/<provider>` | `{"authorized": true\|false}`: allow or pause use. |
| `DELETE /api/v1/ai/keys/<provider>` | Remove the key (saved and session copies). |
| `GET /api/v1/models` | Model line-up with the user's key status and health. |
| `POST /api/v1/models/check`, `POST /api/v1/models/discover` | Test each model with one tiny request; find working models (uses the user's keys). |
| `GET /api/v1/github/repos?owner=` | Repositories the user's token can see (or a user's / organization's). |
| `GET/POST /api/v1/repos`, `DELETE /api/v1/repos/<owner>/<repo>` | Saved repositories (per profile). |
| `GET /api/v1/repos/<o>/<r>/overview`, `/brief`, `/branches`, `/pulls` | Repository overview data. |
| `GET /api/v1/repos/<o>/<r>/pulls/<n>` | PR facts, latest review, `ai_ready`. |
| `POST /api/v1/repos/<o>/<r>/pulls/<n>/review` | Start a review job (`{"force": true}` to re-run); `409 ai_not_configured` without a usable key. |
| `GET /api/v1/jobs/<id>`, `POST /api/v1/jobs/<id>/cancel` | Live job progress; cancel. |
| `GET /api/v1/reviews/<id>` | A stored review with verdict and comment. |
| `POST /api/v1/reviews/<id>/findings/dismiss`, `/undismiss` | Dismiss or restore a finding. |
| `POST /api/v1/reviews/<id>/decision` | Save a decision (per profile, local only). |

Every endpoint except `health`, `config`, `session` and `profiles` requires a signed-in session (`401
login_required` / `session_expired`). Errors have the shape `{"error": {"code", "message"}}`.

## 10. Repository layout (distribution files)

```
Dockerfile, docker-compose.yml, .dockerignore   container build and run
start.bat, stop.bat, start.sh, stop.sh          launchers (Docker)
config.example.env                              server settings template (no secrets)
requirements.txt / requirements-dev.txt         runtime / development dependencies
packaging/portable_main.py                      entry point of the portable exe
scripts/build_portable.py                       builds dist/PRAgent and the zip
INSTALL.md                                      user guide
docs/DEVELOPER.md                               this guide
```
