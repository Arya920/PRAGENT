# PRAgent: plain-English pull request review

PRAgent is a local web app for a repository admin. You pick a GitHub repository, see its open pull
requests, and click one to get:

1. **What the PR changes**: a plain-English summary with *Adds / Removes / Changes* columns, a files
   table and line counts, so you never have to read the diff.
2. **Does it follow the rules?**: every PR is checked against the repository's own `RULES.yaml`
   (read from the base branch, so a PR cannot weaken its own rules). The result is a verdict
   (*Changes requested*, *No rule violations found*, ...) and a list of verified findings.
3. **A ready-to-paste review comment** in Markdown. PRAgent **never posts to GitHub and never merges**.
   You copy the comment and make the decision yourself.

Each finding is produced either by an owner-written regex check or by the LLM. Before it is shown it must
pass a verification gate: the rule exists, the line was added by this PR, and the quoted code matches.
Findings that fail the gate are dropped, and you can see them under **How this review was made**.

```
Repositories ──► Repository overview ──────────────────► Pull request page
(pick a repo)    open PRs + verdicts, project brief,      summary, verdict, findings
                 rules table, branches                    (dismiss/undo), trace, comment
```

---

## 1. Setup (Windows PowerShell)

Python 3.9 or newer works. 3.12 is recommended.

**Option A: conda**

```powershell
conda create -n pragent python=3.12 -y
conda activate pragent
cd C:\path\to\PRAGENT
pip install -r requirements.txt
```

**Option B: venv**

```powershell
cd C:\path\to\PRAGENT
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

> **Corporate PyPI mirror (Artifactory).** If `pip install` cannot reach pypi.org, add your mirror:
> `pip install -r requirements.txt --trusted-host <artifactory-host> --index-url <your-artifactory-pypi-simple-url>`.
> The URL contains your personal credentials, so never commit it or paste it into a file in this project.

## 2. API keys (`.env`)

Create a file named `.env` in the project root (it is git-ignored). This PowerShell command writes one
with placeholders:

```powershell
@"
GITHUB_TOKEN=your_github_token_here
NVIDIA_API_KEY=your_nvidia_api_key_here
GROQ_API_KEY=your_groq_api_key_here
OPENROUTER_API_KEY=your_openrouter_api_key_here
LLM_MODEL=
TRACEAI_ENABLED=false
"@ | Set-Content -Encoding utf8 .env
```

Then replace the placeholders you need. A value that still starts with `your_` counts as *not set*.

| Variable | Needed? | Where to get it |
| --- | --- | --- |
| `NVIDIA_API_KEY` | Yes, with the default provider | https://build.nvidia.com: sign in, open any model, then **Get API Key** (starts with `nvapi-`). Free. |
| `GITHUB_TOKEN` | Optional | A shortcut for the sign-in page (tick *Use the GitHub token from the .env file*). Normally you paste your token on the sign-in page instead; see section 4. |
| `GROQ_API_KEY` / `OPENROUTER_API_KEY` | Only if you switch provider | https://console.groq.com, https://openrouter.ai |
| `LLM_MODEL` | Optional | Overrides `MODEL` in `pragent/llm_provider.py` without editing code. |
| `TRACEAI_ENABLED` | Optional | `true` also exports traces to Future AGI (needs `FI_API_KEY`, `FI_SECRET_KEY` and the `fi-instrumentation` package). The local trace is always on. |

Other optional variables: `PRAGENT_PORT` (default `5000`), `PRAGENT_HOST` (default `127.0.0.1`),
`PRAGENT_DB` (default `data\pragent.db`), and `USE_SYSTEM_CERTS` (default `true`; see section 7).

Restart the app after editing `.env`.

## 3. Choosing the LLM: `pragent/llm_provider.py`

The provider is set by five lines in [`pragent/llm_provider.py`](pragent/llm_provider.py). Any
OpenAI-compatible chat API works:

```python
PROVIDER = "nvidia"                                   # label shown in the UI
BASE_URL = "https://integrate.api.nvidia.com/v1"      # OpenAI-compatible base URL (ends with /v1)
MODEL = "nvidia/nemotron-3-ultra-550b-a55b"           # model id at that provider (env LLM_MODEL overrides)
API_KEY_ENV = "NVIDIA_API_KEY"                        # .env variable holding the key ("" = no key needed)
LIMITS = {"rpm": 35, "tpm": 0, "input_tokens_per_call": 12000}  # free-tier guard rails (0 = unlimited)
```

The file has ready-made presets to paste over these lines: a smaller NVIDIA model, Groq, OpenRouter free
models and local Ollama. The keys stay in `.env`; never put a key in this file.

**Why NVIDIA is the default:** it is free, it hosts large models with a generous rate limit, and
`api.groq.com` is blocked by the Zscaler proxy on this network. The Groq free tier (about 8K tokens per
minute) also works but is tight for multi-file PRs. PRAgent paces itself with `LIMITS` and waits out
rate limits automatically.

## 4. Run

```powershell
python -m pragent.app
```

Open **http://127.0.0.1:5000**.

**Sign in.** The first time, PRAgent asks for your **name** and a **GitHub personal access token**
(GitHub → **Settings → Developer settings → Personal access tokens**: a classic token with the `repo`
scope, or a fine-grained token with read-only *Contents*, *Pull requests* and *Metadata*). The token is
checked with GitHub (`GET /user`) before it is saved. Next time PRAgent offers **Continue as Arya** (or
**Create a new profile**); the account menu in the top-right corner shows who is signed in and has
*Switch profile / sign out* and *Forget this profile*.

How profiles are stored (in the SQLite database, `data\pragent.db`):

- The **token is encrypted**, not hashed, because PRAgent has to send the real token to GitHub and a hash
  cannot be reversed. On Windows it uses **DPAPI** (only your Windows account on this computer can decrypt
  it); elsewhere it uses Fernet with a key file at `data\.pragent_key` (`pip install cryptography`). Only a
  SHA-256 **fingerprint** of the token is hashed. The token is never sent back to the browser.
- The **name** is stored as plain text because it is displayed.
- One profile per GitHub account: signing in again with the same account updates its name and token.
- Saved repositories are **per profile**. Reviews, dismissals and decisions are shared per repository.
- Restarting PRAgent ends every session, so the next visit asks *Continue as …?* again.
- Anyone who can open the page can continue as a saved profile, so keep `PRAGENT_HOST=127.0.0.1` (the
  default) and do not expose PRAgent on a network.

Then:

1. **Repositories**: *My GitHub repositories* (the default tab) lists every repository your token can
   see; *Browse a user or organization* takes a name such as `Arya920`; *Enter a repository* takes
   `owner/name`. Click **Add**.
2. **Repository overview**: shows open PRs with their latest verdict, an AI project brief, the rules from
   `RULES.yaml`, and branches (expand to load). If the repository has **no `RULES.yaml`** (or an invalid
   one), a pop-up explains that PR summaries still work but rule checks are not possible. It is shown once
   per repository per browser session after you close it; the notice on the page stays.
3. Click a **pull request**. The review starts automatically and the page shows live progress. When it
   finishes you see the summary, the verdict and the findings. You can dismiss a finding (with a reason)
   or undo a dismissal, edit and **Copy comment**, and **Save decision**, which is stored locally only.
   **Re-run review** forces a fresh review. Unchanged PRs are otherwise served from the saved review.

Without an LLM key the app still works. You get the deterministic facts and the regex/required-file
checks, and the verdict is marked *Incomplete*.

## 5. Writing `RULES.yaml` (in the repository being reviewed)

Put `RULES.yaml` at the root of the repository's default branch. Only `id` and `rule` are required:

```yaml
version: 1
rules:
  - id: SEC-003
    rule: "Every POST, PUT, PATCH and DELETE route uses @require_api_key."
    severity: high            # critical | high | medium | low (default medium)
    paths: ["backend/**"]     # optional globs (default ["**"])
  - id: OBS-001
    rule: "No print(). Use the ticketdesk logger."
    severity: low
    paths: ["backend/**"]
    check: {type: regex, pattern: "\\bprint\\s*\\("}           # optional deterministic check
  - id: TEST-001
    rule: "A new route ships with a test in the same PR."
    paths: ["backend/**", "tests/**"]
    check: {type: requires_changed_file, trigger_pattern: "@app\\.(get|post|delete)\\(", require_changed: ["tests/**"]}
```

Rules without `check` are judged by the LLM. If `RULES.yaml` is missing you still get PR summaries.
If it is invalid, the overview lists the exact errors.

## 6. Tests and evaluation

```powershell
python -m pytest -q                 # 98 offline tests (no network, no keys)
python -m pragent.eval --offline    # golden-set eval on recorded GitHub data with a scripted LLM
python -m pragent.eval              # live eval: real GitHub + your configured LLM (needs the key)
python -m pragent.eval --case "bad delete"   # run one golden case
```

The golden set is [`pragent/eval/golden.yaml`](pragent/eval/golden.yaml). It is based on the sample
repository `Arya920/ticketdesk`: PR #1 is a "bad" delete route that should be flagged for SEC-003,
API-002, OBS-001 and TEST-001, and PR #2 is a correct one that should come out clean. The report shows
precision, recall, and the *hallucination rate* (the share of raw findings dropped by the verification
gate). Offline mode tests the pipeline and gate; it does **not** measure a real model. Use live mode for
that.

## 7. Corporate network notes (Zscaler)

- PRAgent uses the Windows certificate store through `truststore` (Python 3.10+), so HTTPS works behind
  a TLS-inspecting proxy. Set `USE_SYSTEM_CERTS=false` to turn this off.
- Zscaler may block downloading `.py` files through the GitHub contents API. When that happens the review
  still runs and verifies findings against the PR diff only, and the trace notes it.
- `api.groq.com` is blocked on this network, which is why NVIDIA is the default.

## 8. API (JSON, used by the frontend)

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health`, `GET /api/v1/config` | Health check; configuration status (never shows key values) |
| `GET/POST/DELETE /api/v1/session` | Who is signed in; sign in with `{"name", "token"}` (or `{"name", "use_env_token": true}`); sign out |
| `POST /api/v1/session/resume` | Continue as a saved profile (`{"profile_id": 1}`) |
| `GET /api/v1/profiles`, `DELETE /api/v1/profiles/<id>` | Saved profiles (no tokens); forget a profile |
| `GET /api/v1/github/repos?owner=` | List GitHub repositories (yours, or a user's/organization's) |
| `GET/POST /api/v1/repos`, `DELETE /api/v1/repos/<owner>/<repo>` | Saved repositories (per profile) |
| `GET /api/v1/repos/<o>/<r>/overview`, `/brief`, `/branches`, `/pulls` | Repository overview data |
| `GET /api/v1/repos/<o>/<r>/pulls/<n>` | PR facts, summary and latest review |
| `POST /api/v1/repos/<o>/<r>/pulls/<n>/review` | Start a review job (`{"force": true}` to re-run) |
| `GET /api/v1/jobs/<id>` | Live job progress |
| `GET /api/v1/reviews/<id>` | A stored review with verdict and comment |
| `POST /api/v1/reviews/<id>/findings/dismiss`, `/undismiss` | Dismiss or restore a finding |
| `POST /api/v1/reviews/<id>/decision` | Save your decision locally |

Every endpoint except health, config, session and profiles needs a signed-in session; otherwise it
returns `401 login_required`.

## 9. Project layout

```
pragent/
  llm_provider.py   the 5-line LLM switch
  config.py         settings from .env (keys never logged)
  github_client.py  read-only GitHub REST client
  diff.py           unified-diff parser (added-line numbers)
  rules.py          RULES.yaml loader and validator
  checks.py         deterministic regex / required-file checks
  brief.py          project brief from the README and file tree (LLM, cached)
  summary.py        PR summary (LLM + deterministic facts)
  agent.py          planner and per-file reviewer (with search_repo / read_file tools)
  verify.py         verification gate
  verdict.py        verdict and Markdown comment (deterministic)
  pipeline.py       review orchestration; jobs.py runs it in the background
  store.py          SQLite storage (profiles, reviews, dismissals, decisions, LLM cache)
  vault.py          token encryption for saved profiles (Windows DPAPI, or Fernet elsewhere)
  trace.py          per-step trace (optional Future AGI export)
  app.py            Flask app and JSON API
  eval/             golden set and evaluation CLI
static/             frontend (HTML, CSS, vanilla JS; no build step)
tests/              pytest suite and recorded GitHub fixtures
```

## Limits

PRAgent checks the repository's **written rules**, not overall correctness. Code that follows every rule
can still be broken, so rely on tests and CI for that. Verdicts are advisory; a human decides.
