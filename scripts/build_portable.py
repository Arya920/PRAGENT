"""Builds the portable version of PRAgent: a folder with PRAgent.exe that runs without installing Python.

    pip install -r requirements-dev.txt
    python scripts/build_portable.py

Output: dist/PRAgent/ (PRAgent.exe + _internal/ + README.txt + config.example.env) and dist/PRAgent-<os>.zip.
Build on the operating system you want to ship to (a Windows build needs a Windows machine).
"""
import os
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUILD = ROOT / "build"
NAME = "PRAgent"
EXCLUDES = ["tests", "pytest", "_pytest", "pyflakes", "fi_instrumentation", "pragent.eval", "tkinter",
            "pydoc_data", "lib2to3", "IPython", "numpy"]

README = """PRAgent - portable version
==========================

Start   Double-click PRAgent.exe. A window opens and PRAgent opens in your browser
        (http://localhost:5000, or the next free port). Keep that window open while you use PRAgent.
Stop    Close the PRAgent window (or press Ctrl+C in it).

First use: sign in with your name and your GitHub token, then add an AI provider key on the AI Models page.
Nothing else needs installing: Python and every library PRAgent needs are inside this folder.

Where your data is
  data\\pragent.db                         profiles, saved repositories and reviews (created on first start)
  %LOCALAPPDATA%\\PRAgent\\keys\\pragent.key  the encryption key for saved tokens and AI keys
The key is kept outside this folder on purpose: copying the folder to another computer or another Windows user
does not copy the key, so nobody there can read the saved credentials (they sign in with their own token).

Settings (optional)
  Copy config.example.env to config.env in this folder and edit it (port, session lengths, model line-up).
  Never put GitHub tokens or AI keys in it: each user adds their own in the app.

Upgrade    Unzip the new version, then copy the old data folder into it.
Uninstall  Delete this folder. To remove the encryption key as well, delete %LOCALAPPDATA%\\PRAgent.

Windows SmartScreen may warn that PRAgent.exe is from an unknown publisher because it is not code-signed.
Choose "More info" > "Run anyway" only if you received this zip from someone you trust.
Problems? See INSTALL.md in the PRAgent source, section "Troubleshooting".
"""


def main() -> int:
    try:
        import PyInstaller.__main__ as pyinstaller
    except ImportError:
        print("PyInstaller is not installed. Run: pip install -r requirements-dev.txt")
        return 1
    sep = ";" if os.name == "nt" else ":"
    args = [
        str(ROOT / "packaging" / "portable_main.py"),
        "--name", NAME, "--onedir", "--console", "--noconfirm", "--clean", "--log-level", "WARN",
        "--distpath", str(DIST), "--workpath", str(BUILD), "--specpath", str(BUILD),
        "--paths", str(ROOT),
        "--add-data", f"{ROOT / 'static'}{sep}static",
    ]
    for module in EXCLUDES:
        args += ["--exclude-module", module]
    pyinstaller.run(args)

    folder = DIST / NAME
    if not (folder / "_internal" / "static" / "index.html").is_file():
        print("Build failed: the frontend files were not bundled.")
        return 1
    shutil.copy2(ROOT / "config.example.env", folder / "config.example.env")
    (folder / "README.txt").write_text(README, encoding="utf-8", newline="\r\n" if os.name == "nt" else "\n")

    label = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
    archive = DIST / f"{NAME}-{label}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(DIST)
            if path.is_file() and rel.parts[1:2] not in (("data",), ("config.env",)):
                zf.write(path, rel.as_posix())
    size = archive.stat().st_size / 1e6
    print(f"\nPortable build ready:\n  folder  {folder}\n  zip     {archive} ({size:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
