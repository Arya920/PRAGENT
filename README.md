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
exists, the line was added by this PR, the quoted code matches) before it is shown. Models from FreeAI,
NVIDIA, Groq, OpenRouter and SambaNova can be mixed; when one is down, rate-limited or slow, PRAgent
switches to the next.

```
Repositories ──► Repository overview ──────────────────► Pull request page
(pick a repo)    open PRs + verdicts, project brief,      summary, live review progress, verdict,
                 rules table, branches                    problems (dismiss/undo), rule by rule, comment
```

PRAgent is **multi-user**. Everyone signs in with their own GitHub token and adds their own AI provider keys
in the app (AI Models page). For each credential, the user decides whether it is saved, encrypted, or used
for this session only. Nothing personal is read from configuration files.

**Just want to run it?** See **[INSTALL.md](INSTALL.md)**. It covers the portable Windows version (unzip and
double-click, nothing to install) and Docker (`start.bat` / `./start.sh`). Hosting, security model,
configuration and troubleshooting: **[docs/DEVELOPER.md](docs/DEVELOPER.md)**.

---

## 1. Run from source (developers)

Python 3.9 or newer works. 3.12 is recommended. (End users do not need any of this; see [INSTALL.md](INSTALL.md).)

**Option A: conda**

```powershell
conda create -n pragent python=3.12 -y
conda activate pragent
cd C:\path\to\PRAGENT
pip install -r requirements.txt          # requirements-dev.txt adds pytest, pyflakes and pyinstaller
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

## 2. AI provider keys (added in the app, per user)

AI keys are **not** put in a configuration file. After signing in, each user opens **AI Models** and adds a
key for one or more providers. For each key they **authorize** PRAgent to use it and, separately, choose
**save encrypted** or **this session only**. **Validate** tests a key without saving it. A user without a
usable key gets an *AI Features Are Not Configured* pop-up and can still browse repositories and PR facts.

| Provider | Where to get a key |
| --- | --- |
| **FreeAI** (recommended) | https://www.freeai.com: sign in, then **Settings → API** (starts with `fai_`). Free, with no per-minute or daily limit, but at most **2 requests at a time** per account (PRAgent queues the rest or uses another provider). Its `auto/...:free` routes pick an available free model for each request; the review shows which model answered. **Privacy:** prompts (the PR diff and code) are sent to the model providers FreeAI routes to, and some may train on them, so do not use it on confidential code. First in the default lists. |
| Groq | https://console.groq.com/keys (free tier). Fast and reliable. |
| NVIDIA | https://build.nvidia.com: sign in, open any model, then **Get API Key** (starts with `nvapi-`). Free. |
| OpenRouter | https://openrouter.ai/settings/keys (models ending in `:free` cost nothing). **Also open https://openrouter.ai/settings/privacy and allow the free model endpoints**, otherwise every `:free` model answers *404 No endpoints found matching your data policy*. |
| SambaNova | https://cloud.sambanova.ai/apis (free tier: only `gpt-oss-120b` and `gemma-4-31B-it`, 20 requests per minute and **20 requests per day** per model, so it is kept last as a reserve). |

With keys for two or three providers, PRAgent can switch provider when one is rate-limited or down, so
reviews finish more often. Models whose provider has no key from this user are simply skipped.

**Server settings** (for whoever runs PRAgent, the same for every user) go in `config.env`. Copy
[`config.example.env`](config.example.env); it never contains credentials. The main ones:
- `LLM_MASTER` / `LLM_WORKERS`: model line-up;
- `LLM_MAX_PARALLEL`: worker models at the same time, 1 to 8, default 3;
- `PRAGENT_PORT` (default `5000`) and `PRAGENT_HOST` (default `127.0.0.1`);
- the session lengths;
- `USE_SYSTEM_CERTS` (default `true`; see section 9);
- `TRACEAI_ENABLED`: export traces to Future AGI.

The full list is in [docs/DEVELOPER.md](docs/DEVELOPER.md#4-configuration-reference-server-settings-only).
Restart PRAgent after editing it.

## 3. Choosing the AI models: `pragent/llm_provider.py`

PRAgent uses a small team of models. Pick them in [`pragent/llm_provider.py`](pragent/llm_provider.py):

```python
MASTER = ["freeai:auto/coding:free", "freeai:auto/reasoning:free", "groq:openai/gpt-oss-120b", ...]  # lead model, failover order
WORKERS = ["freeai:auto/coding:free", "freeai:auto/reasoning:free", "groq:openai/gpt-oss-20b", ...]  # rule checkers, failover order
MAX_PARALLEL_WORKERS = 3   # worker models checking rules at the same time
```

- Each entry is `provider:model-id`. The providers (`freeai`, `groq`, `nvidia`, `openrouter`, `sambanova`, `ollama`)
  are defined in `PROVIDERS` in the same file: OpenAI-compatible base URL, whether it needs a key, the
  sign-up link shown on the AI Models page, and
  free-tier guard rails (`rpm`, `tpm`, `input_tokens_per_call`, `limit_scope`, which says whether the
  limit is per account or per model, `max_concurrent`, how many requests may run at once,
  `first_token_seconds`, how long to wait for the first word, and `thinking_tokens`, extra output room for
  models that reason before answering). Any other OpenAI-compatible provider can be added there.
- **MASTER** (lead model) plans the review, double-checks the workers' findings and writes the verdict
  summary. Put your strongest model first.
- **WORKERS** check the rules in parallel and write the change summary. Fast models are fine here.
- Each list is a **failover order**. If no master model has a key, a worker model also leads; if no worker
  has a key, the lead model also checks the rules.
- To change the lists without editing code, set `LLM_MASTER` / `LLM_WORKERS` in `config.env` (server
  settings, the same for every user), for example
  `LLM_WORKERS=groq:openai/gpt-oss-20b,openrouter:qwen/qwen3-coder:free`.

**Check which models work.** Open **AI Models** in the sidebar. Each user first adds their own provider
keys at the top of the page (section 2). Below that:

- **Test all models** sends each model the user has a key for one tiny request and shows *Works*, *Slow*
  (it answered, but took a while to start) or the provider's own reason in plain English, for example
  *did not start answering within 40 seconds* (the provider is queuing the model), *blocked by your
  openrouter account settings* (privacy setting, see above), *not available for this account (HTTP 404)*
  or *Could not connect to … within 10 seconds* (a firewall or proxy).
- **Find working models**: for every provider the user has a key for, it downloads the model catalog,
  tries the most promising chat models once, and shows ready-to-paste `LLM_MASTER=` / `LLM_WORKERS=`
  lines built from the models that answered (fastest first, SambaNova last). They contain model names
  only, never keys. Whoever runs the server pastes them into `config.env` and restarts PRAgent.

The sidebar line *AI: N models ready* links to this page and turns amber or red when some or all models
are not usable for the signed-in user.

> The NVIDIA and SambaNova IDs in the default lists were checked against their public catalogs, but a
> listed model is not always enabled for every account, and NVIDIA sometimes queues a model for minutes.
> The Groq and OpenRouter IDs could not be checked on the build network. Run **Find working models** once
> on your machine.

**Default order:** FreeAI comes first: it has no per-minute or daily limit, and its `auto/coding:free` and
`auto/reasoning:free` routes move to another free model by themselves when one is busy (if they all fail,
PRAgent tries `cheaperinference/flint-v1.1`, then the next provider). Because FreeAI runs only 2 requests at
a time per account, the third parallel worker uses the next provider that has a key. Groq starts answering
in about a second; its free tier (about 8K tokens per minute) is tight for big PRs, so prompts sent to it are
smaller. NVIDIA hosts large models for free but can be slow to start; OpenRouter `:free` models are
rate-limited; SambaNova allows only 20 requests a day per model. PRAgent paces each provider with its guard
rails and waits out short rate limits automatically.

> If `config.env` already has `LLM_MASTER=` / `LLM_WORKERS=` lines with models in them (for example pasted
> from *Find working models*), they replace these defaults: add the FreeAI entries to them or clear them.

## 4. Run

```powershell
python -m pragent
```

Open **http://127.0.0.1:5000**. (Stop it with Ctrl+C.)

**Sign in.** Each person signs in with their own **GitHub personal access token** (GitHub → **Settings →
Developer settings → Personal access tokens**: a classic token with the `repo` scope, or a fine-grained
token with read-only *Contents*, *Pull requests* and *Metadata*). The token is checked with GitHub
(`GET /user`) first. PRAgent then **asks** whether to save it (encrypted, so this browser can continue
later) or use it for this session only. Nothing is saved without that choice. Next time, a remembered
browser offers **Continue as Arya**. The account menu in the top-right corner shows who is signed in and
has *My Account* (saved data, privacy, **Delete Account**), *Switch profile / sign out* and *Remove from
this browser*. An account can also be deleted from the sign-in page (**Delete** next to a profile, or
*Delete an account permanently…*), which asks for that account's GitHub token as proof of ownership.

How credentials are stored (SQLite database, default `data\pragent.db`):

- GitHub tokens and AI keys are **encrypted** with Fernet (they must be sent to GitHub and the providers
  as they are, so a hash cannot be used). Each secret is bound to its own account: a value copied to
  another row does not decrypt.
- The encryption key is **not** in the database. It is `pragent.key` in a separate folder
  (`PRAGENT_KEY_DIR`; on Windows `%LOCALAPPDATA%\PRAgent\keys`), or comes from `PRAGENT_MASTER_KEY` /
  `PRAGENT_MASTER_KEY_FILE`. Keep the database and the key apart in backups.
- Secrets are never sent back to the browser (only a masked hint such as `••••k9Qz`) and are masked in
  logs.
- A saved token can only be resumed from the browser that saved it (a remembered-browser cookie). A
  restart of PRAgent ends every session.
- Everything a user creates is **per user**: saved repositories, reviews, decisions, dismissed findings,
  AI keys, cached AI answers (kept at most 30 days) and review activity. Two people reviewing the same
  repository each get their own reviews.
- **Deleting an account** (My Account → *Delete Account*, or the sign-in page with the account's GitHub
  token; you type `DELETE` to confirm) removes all of the above, the saved GitHub token and the browser
  links in one database transaction, stops the account's running reviews and ends all of its sessions. If
  the database cannot be written, nothing is deleted and PRAgent says so. Signing up again with the same
  GitHub account starts a new, empty account. *Remove* on the sign-in page only forgets the profile on that
  browser; it does not delete anything on the server.

Then:

1. **Repositories**: *My GitHub repositories* (the default tab) lists every repository your token can
   see; *Browse a user or organization* takes a name such as `Arya920`; *Enter a repository* takes
   `owner/name`. Click **Add**.
2. **Repository overview**: a short AI summary of the project, open PRs with their latest verdict, the
   rules from `RULES.yaml`, and branches. If the repository has **no `RULES.yaml`** (or an invalid one), a
   pop-up explains that PR summaries still work but rule checks are not possible. It is shown once per
   repository per browser session after you close it; the notice on the page stays.
3. Click a **pull request**. The page has four sections:
   - **01 What this pull request changes**: the plain-English summary and the files changed.
   - **02 Does it follow the repository's rules?** The review starts automatically and shows live
     progress (*Read PR → Plan → Check rules → Double-check → Verdict*); you can **Cancel** it. When it
     finishes: the verdict with a one-line reason, **Problems to fix** (each quotes the added line, says
     what is wrong and how to fix it; **Dismiss…** hides a false alarm in this and future reviews of the
     repository, **Undo** brings it back), **Couldn't check everything** when needed (with **Run
     again**), and **Rule by rule**.
   - **03 How the agent reviewed it**: every step the AI took, in order (plan, tool calls, findings,
     model switches).
   - **04 Your decision**: the Markdown comment to **Copy** and **Save decision** (stored in PRAgent
     only). **Run review again** forces a fresh review; otherwise an unchanged PR is served from its
     saved review.

**Without an AI key** you can still browse repositories, pull requests, their files and the rules. The
AI summary, project summary and rule review need a key: PRAgent shows *AI Features Are Not Configured*
with a **Go to AI Models** button.

## 5. How a review works

A review is a small team of agents working through five steps. Every step is recorded and shown under
**How the agent reviewed it**.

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
- streams every answer: a model that has not sent its first word within 45 seconds is treated as
  queued and skipped at once (instead of waiting the full timeout); once it has started, it gets up to
  120 seconds in total (FreeAI: 90 seconds for the first word and 240 in total, because its free models
  think before answering; see `first_token_seconds` / `request_seconds` in `PROVIDERS`). The whole review
  gets 15 minutes;
- for providers that run only a few requests at a time (FreeAI: 2 per account), queues the extra
  requests and sends parallel workers to another provider with a free slot when there is one;
- reads the error codes that routers such as FreeAI send inside an answer that already started
  (*no_free_candidates*, *upstream_timeout* ...) and retries once before failing over;
- moves on at once when a model is *not available for this account* (HTTP 404) or *blocked by your
  provider settings* (OpenRouter privacy) and skips that model for the next hour; a rejected key or
  exhausted quota skips the whole provider for an hour; two timeouts or bad answers in a row rest a model
  for 90 seconds;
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
- **Model problems**: open **AI Models** → **Test all models**, then **Find working models**. *AI model
  not available* means the model ID is wrong or not enabled for your key. *Blocked by your provider
  settings* means OpenRouter's privacy setting rejects free models. *Your AI Key Needs Attention* /
  *AI key rejected* means the provider rejected your key: replace it on **AI Models**. *Free AI credits
  used up* means use another provider.

The most common causes:

| You see | Meaning | What to do |
| --- | --- | --- |
| AI model not available | The provider does not offer this model ID to your key (HTTP 404). | Find working models; paste the suggested lines. |
| Blocked by your provider settings | OpenRouter: *No endpoints found matching your data policy*. No request reaches a model, so the dashboard shows 0 requests. | Open https://openrouter.ai/settings/privacy, allow the free model endpoints, save, then Test all models. |
| AI models are busy | Every model that could take the request was rate-limited. | Wait a minute and run again, or add another provider's key. |
| The AI model took too long | The model did not start answering within 45 seconds (queued) or did not finish in time; other models were tried. | Run again; if it keeps happening, move that model lower in the list. |
| Can't reach the AI provider | No connection within 10 seconds (firewall, proxy or DNS). | Check the network, or rely on the other providers. |
| No AI model could answer | Every model in the list failed. | Test all models. |
| The review took too long | The 15-minute limit was reached. | Run again; finished AI calls are cached. |
| AI Features Are Not Configured | You have not added a usable AI key. | Open **AI Models**, add and save a key (no restart needed). |

More (sign-in, saved data, Docker, portable version): [INSTALL.md](INSTALL.md#troubleshooting) and
[docs/DEVELOPER.md](docs/DEVELOPER.md#8-troubleshooting).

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
pip install -r requirements-dev.txt
python -m pytest -q                 # offline test suite (no network, no keys)
python -m pragent.eval --offline    # golden-set eval on recorded GitHub data with scripted models
python -m pragent.eval              # live eval: real GitHub + models, keys from your environment (developer tool)
python -m pragent.eval --case "bad delete"   # run one golden case
```

The live eval is the only part of PRAgent that reads keys from the environment (`GITHUB_TOKEN`,
`FREEAI_API_KEY`, ...); the web app never does.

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
- `api.groq.com` and `openrouter.ai` are blocked on the build network. A blocked provider is detected
  (*Could not connect to … within 10 seconds* / *Can't reach the AI provider*) and skipped for a minute
  at a time, so the other providers take over.

## 10. API (JSON, used by the frontend)

The full endpoint table is in [docs/DEVELOPER.md](docs/DEVELOPER.md#9-api-json-used-by-the-frontend).
Every endpoint except health, config, session and profile listing needs a signed-in session; otherwise
it returns `401 login_required`. Starting a review returns `409 ai_not_configured` when the user has no
usable AI key. API errors have the shape `{"error": {"code", "message"}}`; a failed review job carries
`{"code", "title", "message", "hints", "detail"}` in its `error` field.

## 11. Project layout

```
pragent/
  __main__.py       `python -m pragent` (starts the server)
  llm_provider.py   which models to use (lead and worker lists) and provider endpoints
  config.py         server settings from config.env / .env / environment (never credentials)
  llm.py            OpenAI-compatible client, rate gate, model health, failover pool (ModelPool)
  ai_keys.py        per-user AI key checks, masking and status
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
  store.py          SQLite storage (profiles, credentials, reviews, dismissals, decisions, AI answer cache)
  vault.py          Fernet encryption of saved credentials; key kept outside the database
  sessions.py       server-side sessions (session-only secrets live here, in memory)
  redact.py         masks tokens and keys in logs
  trace.py          per-step trace and activity feed (optional Future AGI export)
  app.py            Flask app, JSON API and server start-up (waitress)
  eval/             golden set and evaluation CLI (developer tool)
static/             frontend (HTML, CSS, vanilla JS; no build step)
tests/              pytest suite and recorded GitHub fixtures
Dockerfile, docker-compose.yml, start.* / stop.*   Docker deployment and launchers
packaging/, scripts/build_portable.py              portable Windows build (PyInstaller)
config.example.env                                 server settings template
INSTALL.md, docs/DEVELOPER.md                      user guide; developer and deployment guide
```

## Limits

PRAgent checks the repository's **written rules**, not overall correctness. Code that follows every rule
can still be broken, so rely on tests and CI for that. Verdicts are advisory; a human decides.
