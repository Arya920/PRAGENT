# Installing and running PRAgent

PRAgent runs on your own computer and opens in your web browser. Nobody needs to edit code or set up
Python. Pick **one** of these ways to run it:

| | Portable Windows version | Docker |
| --- | --- | --- |
| Works on | Windows 10 / 11 (64-bit) | Windows, macOS, Linux |
| You install | Nothing. Unzip and double-click. | Docker Desktop (or Docker Engine on Linux) |
| Start / stop | Double-click `PRAgent.exe` / close its window | `start.bat` / `stop.bat`, or `./start.sh` / `./stop.sh` |
| Runs in the background | No: it runs while its window is open | Yes, and starts again with Docker |

Developers who want to run from source: see [docs/DEVELOPER.md](docs/DEVELOPER.md).

---

## Option A: Portable Windows version (no installation)

1. Get `PRAgent-windows.zip` (whoever shares PRAgent builds it with `python scripts/build_portable.py`).
2. Right-click the zip → **Extract All…**, and pick a folder you own, for example `Documents\PRAgent`
   (not inside `Program Files`).
3. Open the folder and double-click **PRAgent.exe**.
   - Windows SmartScreen may say *Windows protected your PC* because the program is not code-signed.
     Choose **More info → Run anyway** only if you got the zip from someone you trust.
4. A small window opens, and PRAgent opens in your browser at `http://localhost:5000`. If port 5000 is
   busy, PRAgent uses the next free one (5001, 5002, …) and the window shows the address.
5. **To stop PRAgent**, close that window (or press `Ctrl+C` in it). Starting `PRAgent.exe` again while it
   is already running just opens the browser again.

## Option B: Docker (Windows, macOS, Linux)

1. Install **Docker Desktop** from https://www.docker.com/products/docker-desktop/ and start it. Wait
   until it says *Engine running*. On Linux, Docker Engine with the Compose plugin also works.
   (Docker Desktop is free for personal use and small companies. Larger companies need a paid Docker
   subscription; check with your IT team.)
2. Get the PRAgent folder (download or `git clone`).
3. Start it:
   - **Windows:** double-click `start.bat`.
   - **macOS / Linux:** open a terminal in the folder and run `./start.sh`.

   The first start builds PRAgent and takes a few minutes. Later starts take seconds. When it is ready,
   your browser opens at `http://localhost:5000`.
4. PRAgent keeps running in the background, and starts again by itself when Docker starts.
   **To stop it**, run `stop.bat` (Windows) or `./stop.sh` (macOS / Linux). Your data is kept.

---

## First use

1. **Sign in.** Enter your name and a **GitHub personal access token**:
   - On GitHub go to **Settings → Developer settings → Personal access tokens**.
   - A *fine-grained* token with read-only **Contents**, **Pull requests** and **Metadata** access to the
     repositories you want to review. Or a *classic* token with the `repo` scope (no scopes at all is
     enough for public repositories).
   - PRAgent checks the token with GitHub before continuing. It only reads; it never posts, approves or
     merges anything.
2. **Choose what happens to your token.** This choice is required:
   - **Save my token, encrypted.** Next time you can click *Continue as \<your name\>* without pasting it.
   - **Use it for this session only.** The token stays in memory. It is forgotten when you sign out, after
     a period of inactivity, or when PRAgent stops.

   You can change your mind later under the account menu (top-right) → **My Account**.
3. **Add an AI key (for the AI features).** Without one you can still sign in, add repositories, and see
   their pull requests, rules, and each PR's facts (files and lines changed, commits). The AI parts need at
   least one AI provider key: the plain-English summaries, the project brief, and the rule review. PRAgent
   tells you when a key is missing. Click **Go to AI Models**, pick a provider, and paste your key:

   | Provider | Get a free key | Notes |
   | --- | --- | --- |
   | **FreeAI** (recommended) | https://www.freeai.com → Settings → API | No daily limit; prompts go to free models that may train on them, so not for confidential code. |
   | Groq | https://console.groq.com/keys | Very fast; small free per-minute limit. |
   | NVIDIA | https://build.nvidia.com → Get API Key | Large models; sometimes slow to start. |
   | OpenRouter | https://openrouter.ai/settings/keys | Also allow free models at https://openrouter.ai/settings/privacy. |
   | SambaNova | https://cloud.sambanova.ai/apis | 20 requests a day per model, used as a reserve. |

   For each key you **authorize** PRAgent to use it, and **separately** choose **save encrypted** or **this
   session only**. Press **Validate** to test a key without saving it. Untick *Allow PRAgent to use this
   key* to pause a key without deleting it, or **Remove** it at any time. Two or three providers make
   reviews more reliable, because PRAgent switches provider when one is busy.

Each person uses their own token and keys. One user can never see or use another user's credentials.
Saved repositories, reviews, decisions and cached AI answers are per user.

## Your data

| What | Portable version | Docker |
| --- | --- | --- |
| Database (profiles, saved repositories, reviews, encrypted credentials) | `data\pragent.db` next to `PRAgent.exe` | Docker volume `pragent_pragent-data` |
| Encryption key for saved tokens and AI keys | `%LOCALAPPDATA%\PRAgent\keys\pragent.key` | Docker volume `pragent_pragent-keys` |

- Saved tokens and keys are encrypted with that key. The key is stored apart from the database on purpose.
- If the key is lost, saved credentials cannot be read anymore. PRAgent then simply asks each person for
  their token and keys again; nothing else is lost.
- **Delete everything about you:** account menu → **My Account** → **Delete Account**, type `DELETE`, then
  **Permanently Delete Account**. From the sign-in page, use **Delete** next to your profile (or *Delete an
  account permanently…*) and enter your GitHub token. This removes your profile, saved GitHub token, AI
  keys, saved repositories, reviews, decisions, cached AI answers and review activity. Signing up again
  starts with an empty account. (*Remove* only forgets the profile on that browser.)

### Back up

- **Portable:** copy the `data` folder. Copying the key as well means the backup can unlock saved
  credentials; keep such a copy private. Without the key, people sign in again after a restore.
- **Docker:** in the PRAgent folder run
  `docker run --rm -v pragent_pragent-data:/data -v "${PWD}:/backup" alpine tar czf /backup/pragent-data.tgz -C /data .`
  (PowerShell, macOS, Linux; in the Windows Command Prompt use `"%cd%:/backup"` instead).

### Upgrade

- **Portable:** extract the new zip to a new folder, copy the old `data` folder into it, then start the
  new `PRAgent.exe`. The encryption key stays where it is, so saved sign-ins keep working.
- **Docker:** replace the PRAgent files with the new version (or `git pull`) and run `start.bat` /
  `./start.sh` again. The volumes, and so your data, are kept.

### Uninstall

- **Portable:** delete the folder, and `%LOCALAPPDATA%\PRAgent` to remove the key.
- **Docker:** `docker compose down` removes the container and keeps the data. `docker compose down -v`
  also **deletes all data and saved credentials**. Then delete the folder.

## Settings (optional)

Copy `config.example.env` to `config.env` (next to `PRAgent.exe`, or in the PRAgent folder for Docker),
then uncomment and change what you need, for example `PRAGENT_PORT=5050`. Restart PRAgent afterwards.
**Never put GitHub tokens or AI keys in this file.** PRAgent ignores them there; every user adds their own
in the app.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| *Docker is not installed* / *Docker Desktop is installed but not running* | Install or start Docker Desktop, wait for *Engine running*, run `start.bat` again. Or use the portable version. |
| *Port 5000 is already used by another program* | Put `PRAGENT_PORT=5050` (any free port) in `config.env` and start again. |
| The browser shows *This site can't be reached* | PRAgent is not running, or it is still starting. Portable: is its window open? Docker: run `start.bat` again. Check that the address matches the port in the PRAgent window. |
| Windows SmartScreen blocks `PRAgent.exe` | **More info → Run anyway** (only for a zip from a trusted source). Some company PCs block unsigned programs; then use Docker or ask IT. |
| The portable window shows an error and *Press Enter to close* | Read the message above it. Usually the port is blocked (see above) or the folder is read-only (move it to `Documents`). |
| *GitHub rejected this token* | The token was copied incompletely, expired, or was revoked. Create a new one. |
| *Your session ended …* / *Your session has ended …* | You were inactive for a while, or PRAgent restarted. Sign in again (or click *Continue as …* if you saved your token). |
| *The saved GitHub token can no longer be read on this server* | The encryption key changed (for example after a restore without the key). Enter your token again. |
| *AI Features Are Not Configured* | Add a key on **AI Models**. Basic browsing works without one. |
| *Your AI Key Needs Attention* / a key marked invalid on AI Models | The key is wrong, revoked or out of credit. Copy it again from the provider's site and press **Update key**, or remove it. |
| Reviews say *AI models are busy* | Free tiers have rate limits. Wait a minute and press **Run again**, or add a second provider's key. |
| Company network (Zscaler or another proxy) blocks AI providers | PRAgent uses the Windows certificate store, so most proxies work. A provider blocked by policy is skipped; use another provider. |
| Docker: something else | `docker compose logs pragent` shows PRAgent's log (it never contains tokens or keys). |

Still stuck? Share the log (portable: the text in the PRAgent window; Docker: `docker compose logs
pragent`) with whoever gave you PRAgent.
