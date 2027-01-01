"""Refresh the pitch evidence with PRAgent's offline TicketDesk test application."""

from __future__ import annotations

from inspect import unwrap
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

from werkzeug.serving import make_server
from werkzeug.wrappers import Request, Response

from pragent.eval import load_golden
from tests import test_api as api

HERE = Path(__file__).resolve().parent


def capture(client, number: int, temp: Path) -> None:
    # Only serve GETs from the isolated fixture. The browser never receives test credentials.
    @Request.application
    def replay(request: Request) -> Response:
        if request.method != "GET":
            return Response(status=405)
        result = client.get(request.full_path)
        return Response(result.data, status=result.status_code, content_type=result.content_type)

    chrome = Path(os.environ["ProgramFiles"]) / r"Google\Chrome\Application\chrome.exe"
    with make_server("127.0.0.1", 0, replay) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/#/repo/{api.REPO}/pr/{number}"
            subprocess.run([
                str(chrome), "--headless", "--no-first-run", "--disable-background-networking",
                "--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                f"--user-data-dir={temp / 'browser'}", "--hide-scrollbars", "--force-reduced-motion",
                "--window-size=960,3400", "--force-device-scale-factor=2", "--virtual-time-budget=8000",
                f"--screenshot={temp / 'page.png'}", url,
            ], check=True, timeout=60)
        finally:
            server.shutdown()
            worker.join()
    (temp / "page.png").replace(HERE / "_replay.png")


def main() -> None:
    cases = load_golden()
    results = []
    with TemporaryDirectory(dir=HERE) as scratch:
        temp = Path(scratch)
        app = api.make_app(api.lineup_settings(temp), temp, unwrap(api.github_factory)(set()))
        try:
            client = app.test_client()
            if api.sign_in(client, save=False).status_code != 200 or api.add_key(client, save=False).status_code != 200:
                raise RuntimeError("Offline app setup failed")
            for case in cases:
                if case.skip or case.pr is None:
                    continue
                job = api.run_review(app, client, case.pr)
                report = client.get(f"/api/v1/reviews/{job['review_id']}").get_json()
                findings = {f["rule_id"]: f["line"] for f in report["findings"]}
                if sorted(findings) != sorted(case.expected) or report["review_errors"]:
                    raise ValueError(f"Unexpected offline review for {case.name}")
                results.append({
                    "pr": case.pr, "verdict": report["verdict"]["label"],
                    "rule_lines": findings, "dropped": sorted(d["reason"] for d in report["dropped"]),
                    "rule_status": {item["rule_id"]: item["status"] for item in report["checklist"]},
                })
            demo = next(item for item in results if "TEST-001" in item["rule_lines"])
            capture(client, demo["pr"], temp)
        finally:
            app.config["PRAGENT_JOBS"].stop()
    stats = {"source": "TicketDesk: recorded GitHub data, fixture rules and scripted AI",
             "cases": results, "skipped": len(cases) - len(results)}
    (HERE / "stats.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
