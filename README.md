# PRAgent: plain-English pull request review

PRAgent is a local web app for a repository admin. You pick a GitHub repository, see its open pull
requests, and click one to get:

1. **What the PR changes**: a plain-English summary with *Adds / Removes / Changes* columns, a files
   table and line counts, so you never have to read the diff.
2. **Does it follow the rules?**: every PR is checked against the repository's own `RULES.yaml`
   (read from the base branch, so a PR cannot weaken its own rules). The result is a verdict
   (*Changes needed*, *Minor issues*, *Follows the rules*, *Partly checked*, ...), the problems found
   (each quoting the exact added line, with how to fix it), and a rule-by-rule table.
3. **A ready-to-paste review comment** in Markdown. PRAgent **never posts to GitHub and never merges**.
   You copy the comment and make the decision yourself.

The rule review is an **agentic flow** (see section 5): a *lead* model plans the review, several *worker*
models check the rules in parallel with read-only tools (read the diff, read files, search the code), and
the lead model double-checks what they found. Every problem must also pass a verification gate (the rule
exists, the line was added by this PR, the quoted code matches) before it is shown. Models from NVIDIA,
Groq and OpenRouter can be mixed; when one is down, rate-limited or slow, PRAgent switches to the next.

```
Repositories ──► Repository overview ──────────────────► Pull request page
(pick a repo)    open PRs + verdicts, project brief,      summary, live review progress, verdict,
                 rules table, branches                    problems (dismiss/undo), rule by rule, comment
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
LLM_MASTER=
LLM_WORKERS=
TRACEAI_ENABLED=false
"@ | Set-Content -Encoding utf8 .env
```

Then replace the placeholders you need. A value that still starts with `your_` counts as *not set*.

| Variable | Needed? | Where to get it |
| --- | --- | --- |
| `NVIDIA_API_KEY` | At least one of the three AI keys | https://build.nvidia.com: sign in, open any model, then **Get API Key** (starts with `nvapi-`). Free. |
| `GROQ_API_KEY` | Recommended | https://console.groq.com (free tier). |
| `OPENROUTER_API_KEY` | Recommended | https://openrouter.ai (models ending in `:free` cost nothing). |
| `GITHUB_TOKEN` | Optional | A shortcut for the sign-in page (tick *Use the GitHub token from the .env file*). Normally you paste your token on the sign-in page instead; see section 4. |
| `LLM_MASTER`, `LLM_WORKERS` | Optional | Replace the model lists in `pragent/llm_provider.py` without editing code: comma-separated `provider:model-id` entries (see section 3). |
| `LLM_MAX_PARALLEL` | Optional | How many worker models check rules at the same time (1 to 8; default 3). |
| `TRACEAI_ENABLED` | Optional | `true` also exports traces to Future AGI (needs `FI_API_KEY`, `FI_SECRET_KEY` and the `fi-instrumentation` package). The local trace is always on. |

With keys for two or three providers, PRAgent can switch provider when one is rate-limited or down, so
reviews finish more often. Models whose key is missing are simply skipped.

Other optional variables: `PRAGENT_PORT` (default `5000`), `PRAGENT_HOST` (default `127.0.0.1`),
`PRAGENT_DB` (default `data\pragent.db`), and `USE_SYSTEM_CERTS` (default `true`; see section 9).

Restart the app after editing `.env`.

## 3. Choosing the AI models: `pragent/llm_provider.py`

PRAgent uses a small team of models. Pick them in [`pragent/llm_provider.py`](pragent/llm_provider.py):

```python
MASTER = ["nvidia:moonshotai/kimi-k3.1-pro", "groq:openai/gpt-oss-120b", ...]   # the lead model, in failover order
WORKERS = ["nvidia:qwen/qwen4-35b-a3b", "nvidia:z-ai/glm-5.3-flash", ...]      # rule checkers, in failover order
MAX_PARALLEL_WORKERS = 3   # worker models checking rules at the same time
```

- Each entry is `provider:model-id`. The providers (`nvidia`, `groq`, `openrouter`, `ollama`) are defined
  in `PROVIDERS` in the same file: OpenAI-compatible base URL, the `.env` variable with the key, and
  free-tier guard rails (`rpm`, `tpm`, `input_tokens_per_call`, and `limit_scope`, which says whether the
  limit is per account or per model). Any other OpenAI-compatible provider can be added there.
- **MASTER** (lead model) plans the review, double-checks the workers' findings and writes the verdict
  summary. Put your strongest model first.
- **WORKERS** check the rules in parallel and write the change summary. Fast models are fine here.
- Each list is a **failover order**. If no master model has a key, a worker model also leads; if no worker
  has a key, the lead model also checks the rules.
- To change the lists without editing code, set `LLM_MASTER` / `LLM_WORKERS` in `.env`, for example
  `LLM_WORKERS=groq:openai/gpt-oss-20b,openrouter:qwen/qwen3-coder:free`.

**Check which models work on your account.** Open **AI models** in the sidebar and press **Test all
models**. Each model gets one tiny request and the table shows *Working* or *Unavailable*, with the reason
in plain English. When a provider says a model does not exist for your key, the page lists the model IDs
that key *can* use (click one to copy it) so you can fix the list. The sidebar line *AI: N models ready*
links to this page and turns amber or red when some or all models are not usable.

> The NVIDIA IDs in the default lists were checked against NVIDIA's public catalog, but a listed model is
> not always enabled for every account. The Groq and OpenRouter IDs were not verified, because those
> providers are blocked on the network where PRAgent was built. Run **Test all models** once on your
> machine and adjust the lists.

**Why NVIDIA is first:** it is free, it hosts large models with a generous rate limit, and `api.groq.com`
is blocked by the Zscaler proxy on the build network. The Groq free tier (about 8K tokens per minute) is
fast but tight for big PRs, and the OpenRouter `:free` models are rate-limited, which is why they come
later in the failover order. PRAgent paces each provider with its guard rails and waits out short rate
limits automatically.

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
3. Click a **pull request**. Section 1 shows what the PR changes. Section 2 starts the rule review
   automatically and shows live progress: five steps (*Read PR → Plan → Check rules → Double-check →
   Verdict*), one pill per rule that turns green or red as workers finish, and a short activity feed. You
   can **Cancel** a running review. When it finishes you see:
   - the **verdict**, with a one-line reason, severity counts and a suggested decision;
   - **Problems found**: each one quotes the added line, says what is wrong and how to fix it, and says
     whether the owner's automatic check, the AI, or both found it. **Dismiss…** hides a false alarm (with
     an optional reason) in this and future reviews of the repository; **Undo** brings it back;
   - **Couldn't check everything** (only when needed): which rules could not be checked, why, and what to
     do, with a **Run again** button;
   - **Rule by rule**: every rule with *Failed / Passed / Not relevant / Not sure / Not checked* and why;
   - **Review details** (collapsed): the plan, which models did what (calls, tokens, time), model
     switches, every step, the full activity log, the code the agents looked up, and what the
     verification gate dropped.

   Section 3 has the Markdown comment to **Copy** and **Save decision** (stored locally only). **Run
   review again** forces a fresh review; otherwise an unchanged PR is served from its saved review.

Without any AI key the app still works: you get the PR facts and the owner's automatic checks, and the
verdict is *Partly checked*.

## 5. How a review works

A review is a small team of agents working through five steps. Every step is recorded and shown under
**Review details**.

1. **Read PR**: the PR's files, diff and commits from GitHub, `RULES.yaml` from the **base** branch, and a
   project brief written from the README and file list. A worker model writes the plain-English change
   summary at the same time.
2. **Plan**: the owner's automatic checks (the `check:` entries in `RULES.yaml`) run first. The lead
   model then reads the diff and decides which rules matter and what to look for. Rules whose `paths`
   match no changed file are *Not relevant*. The rules are split into small tasks (up to 3 rules and 4
   files each).
3. **Check rules**: worker models run the tasks in parallel (`MAX_PARALLEL_WORKERS`). Each worker is a
   ReAct agent with read-only tools: `list_changed_files`, `get_file_diff`, `read_file`, `search_code` and
   `run_rule_check`, with up to 6 tool calls per task. It answers each rule with *passed*, *failed* (quoting
   the exact line), *not applicable* or *unsure*. Unfinished tasks are retried once, on the lead model when
   every worker failed.
4. **Double-check**: every finding goes through the verification gate. The rule must exist, the line must
   be added by this PR, and the quote must match the real file; duplicates are merged, and a wrong line
   number is corrected when the quote matches exactly one added line of that file. The lead model then
   double-checks AI-only findings
   and *unsure* rules. It can reject a false alarm, mark a finding as needing your check, or ask for one
   rule to be rechecked.
5. **Verdict**: worked out by code (not by the AI) from the verified findings. Any critical or high
   problem gives *Changes needed*; only medium or low problems give *Minor issues*; findings the AI was not
   sure about give *Needs your check*; no problems give *Follows the rules*. If some rules could not be
   checked (and nothing blocking was found) the verdict is *Partly checked*: it never claims a pass for
   what was not checked.

**Failover, rate limits and timeouts.** All AI calls go through a model pool that:

- paces each provider with its `rpm` / `tpm` guard rails, so free-tier limits are rarely hit;
- on HTTP 429, retries the same model only when the provider asks for a short pause (10 seconds or
  less); otherwise it moves straight to the next model and remembers when the busy one is free again.
  When every model is busy, the pool waits for the first one to free up, up to 90 seconds in total;
- gives each call 120 seconds, and the whole review 10 minutes;
- moves on at once when a model is *not available for this account* (HTTP 404) and skips that model for
  the next hour; a rejected key or exhausted quota skips the whole provider for an hour; two timeouts or
  bad answers in a row rest a model for 90 seconds;
- shares this health record across reviews, so one review's discoveries help the next. **Test all
  models** resets it.

Parallel workers start at different models in the list, so they spread the load instead of all queueing
on the first one. Each switch is shown in the activity feed (*Switched from A to B: reason*).

## 6. When something goes wrong

Errors are shown in plain English with what to do next. The raw provider message is kept under
**Technical details**.

- **A few rules could not be checked**: the review still finishes, the verdict is *Partly checked*, and
  the **Couldn't check everything** card groups the affected rules by cause (for example *AI models are
  busy*, *AI model not available*, *The review took too long*). Press **Run again**.
- **The whole review stopped** (for example, GitHub rejected the token, or you pressed Cancel): a card
  shows what happened, the steps that finished, what you can do, and a button to start again.
- **Model problems**: open **AI models** → **Test all models**. *AI model not available* means the model
  ID is wrong or not enabled for your key: replace it with one of the suggested IDs. *AI key rejected*
  means the key in `.env` is wrong. *Free AI credits used up* means use another provider.

The most common causes:

| You see | Meaning | What to do |
| --- | --- | --- |
| AI model not available | The provider does not offer this model ID to your key (HTTP 404). | Test all models; pick one of the suggested IDs. |
| AI models are busy | Every model that could take the request was rate-limited. | Wait a minute and run again, or add another provider's key. |
| The AI model took too long | No answer within the timeout; other models were tried. | Run again. |
| No AI model could answer | Every model in the list failed. | Test all models. |
| The review took too long | The 10-minute limit was reached. | Run again; finished AI calls are cached. |
| AI is not set up | No model has a key. | Add a key to `.env` and restart. |

## 7. Writing `RULES.yaml` (in the repository being reviewed)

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

Rules without `check` are judged by the AI agents alone. Rules with a `check` are run by that check first
and then also given to the AI, which can confirm a hit or flag it for your check. If `RULES.yaml` is
missing you still get PR summaries. If it is invalid, the overview lists the exact errors.

## 8. Tests and evaluation

```powershell
python -m pytest -q                 # offline test suite (no network, no keys)
python -m pragent.eval --offline    # golden-set eval on recorded GitHub data with scripted models
python -m pragent.eval              # live eval: real GitHub + your configured models (needs the keys)
python -m pragent.eval --case "bad delete"   # run one golden case
```

The golden set is [`pragent/eval/golden.yaml`](pragent/eval/golden.yaml). It is based on the sample
repository `Arya920/ticketdesk`: PR #1 is a "bad" delete route that should be flagged for SEC-003,
API-002, OBS-001 and TEST-001, and PR #2 is a correct one that should come out clean. The report shows
precision, recall, and the *hallucination rate* (the share of raw findings dropped by the verification
gate). Offline mode tests the pipeline and gate; it does **not** measure a real model. Use live mode for
that.

## 9. Corporate network notes (Zscaler)

- PRAgent uses the Windows certificate store through `truststore` (Python 3.10+), so HTTPS works behind
  a TLS-inspecting proxy. Set `USE_SYSTEM_CERTS=false` to turn this off.
- Zscaler may block downloading `.py` files through the GitHub contents API. When that happens the review
  still runs and verifies findings against the PR diff only, and the review details note it.
- `api.groq.com` is blocked on the build network, which is why NVIDIA comes first in the model lists. A
  blocked provider is detected (*Can't reach the AI provider*) and skipped for a minute at a time.

## 10. API (JSON, used by the frontend)

| Method and path | Purpose |
| --- | --- |
| `GET /api/v1/health`, `GET /api/v1/config` | Health check; configuration status (never shows key values) |
| `GET/POST/DELETE /api/v1/session` | Who is signed in; sign in with `{"name", "token"}` (or `{"name", "use_env_token": true}`); sign out |
| `POST /api/v1/session/resume` | Continue as a saved profile (`{"profile_id": 1}`) |
| `GET /api/v1/profiles`, `DELETE /api/v1/profiles/<id>` | Saved profiles (no tokens); forget a profile |
| `GET /api/v1/models` | Configured AI models: role (lead/worker), key present, current health |
| `POST /api/v1/models/check` | Send every model one tiny request; for unknown model IDs, list the IDs the key can use |
| `GET /api/v1/github/repos?owner=` | List GitHub repositories (yours, or a user's/organization's) |
| `GET/POST /api/v1/repos`, `DELETE /api/v1/repos/<owner>/<repo>` | Saved repositories (per profile) |
| `GET /api/v1/repos/<o>/<r>/overview`, `/brief`, `/branches`, `/pulls` | Repository overview data |
| `GET /api/v1/repos/<o>/<r>/pulls/<n>` | PR facts, summary and latest review |
| `POST /api/v1/repos/<o>/<r>/pulls/<n>/review` | Start a review job (`{"force": true}` to re-run) |
| `GET /api/v1/jobs/<id>`, `POST /api/v1/jobs/<id>/cancel` | Live job progress (steps, rule states, activity); cancel a running review |
| `GET /api/v1/reviews/<id>` | A stored review with verdict and comment |
| `POST /api/v1/reviews/<id>/findings/dismiss`, `/undismiss` | Dismiss or restore a finding |
| `POST /api/v1/reviews/<id>/decision` | Save your decision locally |

Every endpoint except health, config, session and profiles needs a signed-in session; otherwise it
returns `401 login_required`. API errors have the shape `{"error": {"code", "message"}}`; a failed review
job carries `{"code", "title", "message", "hints", "detail"}` in its `error` field.

## 11. Project layout

```
pragent/
  llm_provider.py   which models to use (lead and worker lists) and provider endpoints
  config.py         settings from .env (keys never logged)
  llm.py            OpenAI-compatible client, rate gate, model health, failover pool (ModelPool)
  github_client.py  read-only GitHub REST client
  diff.py           unified-diff parser (added-line numbers)
  rules.py          RULES.yaml loader and validator
  checks.py         the owner's deterministic checks (regex / required file)
  brief.py          project brief from the README and file tree
  summary.py        PR change summary (AI + deterministic facts)
  agent.py          planner, ReAct rule-checking worker, and the lead model's double-check
  tools.py          read-only tools for the agents (diff, read file, search code, run rule check)
  verify.py         verification gate
  verdict.py        verdict and Markdown comment (deterministic)
  pipeline.py       the five review steps; jobs.py runs reviews in the background (cancel, progress)
  errors.py         plain-English title, message and hints for every error code
  store.py          SQLite storage (profiles, reviews, dismissals, decisions, AI answer cache)
  vault.py          token encryption for saved profiles (Windows DPAPI, or Fernet elsewhere)
  trace.py          per-step trace and activity feed (optional Future AGI export)
  app.py            Flask app and JSON API
  eval/             golden set and evaluation CLI
static/             frontend (HTML, CSS, vanilla JS; no build step)
tests/              pytest suite and recorded GitHub fixtures
```

## Limits

PRAgent checks the repository's **written rules**, not overall correctness. Code that follows every rule
can still be broken, so rely on tests and CI for that. Verdicts are advisory; a human decides.
