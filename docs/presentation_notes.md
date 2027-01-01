# PRAgent | Presenter guide

[Editable PowerPoint](project_pitch_deck.pptx) · [Slide previews](presentation_assets/previews/) · [Build source](deck/)

**The pitch:** A reviewer should not have to reconstruct the rule behind every line of feedback. PRAgent checks proposed GitHub changes against the repository's written rules and prepares a comment. The reviewer decides whether to send it.

**Before presenting:** Confirm the short biographies and expertise on slide 2. The developers' names, roles and photos were supplied; the introductions are illustrative. Select the text inside each profile group to edit it. Every slide also has native PowerPoint speaker notes.

## Evidence behind the story

| Slides | Presenter context | Project evidence |
| --- | --- | --- |
| 1–2 | Repository administrators and reviewers use a local web app. Each person signs in with GitHub and configures their own authorized AI providers. | [User workflow](../README.md) · [Sign-in and model selection](../pragent/app.py) |
| 3 | In the TicketDesk example, a developer adds a route for deleting tickets, but no test file changes. The sample rule requires a test in the same pull request. The possible effort and rework are not measured customer outcomes. | [TicketDesk scenario and rules](../tests/fixtures/ticketdesk.py) · [Automatic checks](../pragent/checks.py) |
| 4 | The target branch supplies the rules. PRAgent checks evidence against newly added lines, removes duplicates and reports incomplete coverage. Confirmed blocking findings take precedence over a partial verdict. | [Review pipeline](../pragent/pipeline.py) · [Verification](../pragent/verify.py) · [Verdicts](../pragent/verdict.py) |
| 5 | Waitress serves a JavaScript frontend and Flask API in one Python process. The API queues background reviews. GitHub is read-only. A lead model plans, workers check rules, and Python computes the verdict. SQLite stores reviews and decisions per user. | [Architecture and hosting limits](DEVELOPER.md) · [Jobs](../pragent/jobs.py) · [Model coordination](../pragent/agent.py) · [Storage](../pragent/store.py) |
| 6 | The [screenshot](presentation_assets/screenshots/ticketdesk_missing_test.png) is a crop of the actual PRAgent finding card in Chrome. Reviewers can inspect, dismiss or restore findings, edit and copy Markdown, and save decisions in PRAgent. There is no automatic posting or merging. | [Pull request screen](../static/js/pages/pr.js) · [Offline API fixture](../tests/test_api.py) |
| 7–8 | The proposed pilot compares matched changes with and without PRAgent. Track reviewer time, agreement and follow-up questions. Independently check for missed violations. No savings, live accuracy or productivity gains are claimed. | [Offline evaluation scope](../pragent/eval/__main__.py) · [Recorded deck results](deck/stats.json) |

**What the replay shows.** Both runnable [reference cases](../pragent/eval/golden.yaml) matched their expected finding sets; one case had no pull request and was skipped. The model replies were scripted to exercise the checks. The first review retained four findings and removed a duplicate and a claim about an unchanged line. The second removed a mismatched quote, retained no findings and still returned *Needs your check*. This is a workflow test, not a live-model benchmark.

**Pilot boundaries.** Choose an approved repository and provider. A locally hosted app may send code to the configured model provider. Without usable rules, an AI summary can still run, but the rules review cannot. Written rules do not replace tests, continuous integration or human judgment. Sessions and jobs reside in memory, so use one process per database.

## Rebuild

Run from the repository root. Use the presentation Python interpreter, not the application's virtual environment, for the build. This build used Python 3.9, python-pptx 1.0.2, Pillow 11.3.0 and lxml 6.1.3. The optional render step uses desktop PowerPoint, Segoe UI and pywin32. No application dependencies need to change.

```powershell
python -B .\docs\deck\build_deck.py --render
```

This regenerates the PPTX, including the portraits, notes, cover thumbnail and PNG previews. It checks rendered text and picture bounds before writing the deck. Omit `--render` to build just the slides without desktop PowerPoint. Save a copy of any direct PowerPoint edits before rebuilding.

The saved screenshot and results are sufficient for a normal build. To refresh them, use the application's existing test environment and Chrome, then run the build above. The capture uses a temporary local test app, recorded GitHub responses and scripted model replies. It does not require live credentials.

```powershell
.\.venv\Scripts\python.exe -B -m docs.deck.capture_demo
```

After refreshing, inspect the screenshot for the missing-test finding and review all eight previews. If the app layout or test scenario changes, update the crop and narrative before presenting.
