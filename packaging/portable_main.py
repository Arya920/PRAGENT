"""Entry point of the portable Windows build (PRAgent.exe, built by scripts/build_portable.py).

Double-click friendly: keeps the database in a `data` folder next to PRAgent.exe, reads an optional `config.env`
from that folder, finds a free port (or reuses a PRAgent that is already running), opens the browser when the
server answers, and keeps the window open with a readable message if something goes wrong.
The encryption key is NOT stored next to the exe: it stays in the user's profile (%LOCALAPPDATA%\\PRAgent\\keys),
so a copied or shared PRAgent folder never carries the key that unlocks its saved credentials.
"""
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_PORT = 5000
PORT_TRIES = 20


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def is_pragent(port: int) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/v1/health" % port, timeout=1.5) as resp:
            body = json.load(resp)
        return isinstance(body, dict) and body.get("status") == "ok" and "version" in body
    except Exception:
        return False


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
            return True
        except OSError:
            return False


def choose_port(host: str):
    """(port, already_running). Honour PRAGENT_PORT exactly; otherwise use the first free port from 5000."""
    fixed = os.environ.get("PRAGENT_PORT", "").strip()
    if fixed.isdigit():
        port = int(fixed)
        return port, is_pragent(port)
    for port in range(DEFAULT_PORT, DEFAULT_PORT + PORT_TRIES):
        if is_pragent(port):
            return port, True
        if port_free(host, port):
            return port, False
    return DEFAULT_PORT, False


def open_when_ready(url: str, port: int) -> None:
    for _ in range(120):
        if is_pragent(port):
            print("\n  PRAgent is running at %s\n  Keep this window open while you use PRAgent. "
                  "Close it (or press Ctrl+C) to stop PRAgent.\n" % url, flush=True)
            webbrowser.open(url)
            return
        time.sleep(0.5)


def pause() -> None:
    try:
        input("\nPress Enter to close this window.")
    except (EOFError, KeyboardInterrupt):
        pass


def run() -> int:
    base = app_dir()
    if not getattr(sys, "frozen", False) and str(base) not in sys.path:
        sys.path.insert(0, str(base))   # running from source: make the pragent package importable
    try:
        from dotenv import load_dotenv
        load_dotenv(base / "config.env", override=False)
    except Exception as exc:   # a broken config.env must not stop the app
        print("Could not read config.env (%s); using the defaults." % exc)
    db = os.environ.get("PRAGENT_DB", "").strip()
    if not db:
        os.environ["PRAGENT_DB"] = str(base / "data" / "pragent.db")
    elif not Path(db).expanduser().is_absolute():
        os.environ["PRAGENT_DB"] = str(base / db)
    host = os.environ.get("PRAGENT_HOST", "").strip() or "127.0.0.1"
    port, running = choose_port(host)
    url = "http://localhost:%d/" % port
    if running:
        print("PRAgent is already running at %s - opening it in your browser." % url)
        webbrowser.open(url)
        time.sleep(2)
        return 0
    os.environ["PRAGENT_PORT"] = str(port)
    print("Starting PRAgent on %s ..." % url, flush=True)
    threading.Thread(target=open_when_ready, args=(url, port), daemon=True).start()
    from pragent.app import main
    try:
        main()
    except SystemExit as exc:
        if exc.code not in (None, 0):
            print("\nPRAgent could not start (see the message above).")
            pause()
            return exc.code if isinstance(exc.code, int) else 1
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print("\nPRAgent stopped because of an unexpected error: %s" % exc)
        pause()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
