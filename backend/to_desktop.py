"""Infliction auf den Desktop bringen.

Nimmt die gebaute portable .exe und legt sie - samt Desktop-Verknuepfung -
dorthin, wo du sie doppelklicken willst.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
RELEASE = FRONTEND / "release"


def desktop_dir() -> Path:
    # Windows: ueber USERPROFILE, robust auch ohne winreg
    for key in ("Desktop", "OneDrive\\Desktop"):
        p = Path.home() / key
        if p.is_dir():
            return p
    return Path.home() / "Desktop"


def find_exe() -> Path | None:
    if not RELEASE.is_dir():
        return None
    cands = sorted(RELEASE.glob("Infliction*.exe"),
                   key=lambda p: p.stat().st_size, reverse=True)
    # portable.exe ist die eigentliche Datei; Setup*.exe waere der Installer
    for c in cands:
        if c.name.lower().startswith("infliction"):
            return c
    return None


def make_shortcut(target: Path, link: Path, workdir: Path) -> bool:
    try:
        import win32com.client  # type: ignore
    except ImportError:
        return False
    try:
        shell = win32com.client.Dispatch("WScript.Shell")
        sc = shell.CreateShortCut(str(link))
        sc.Targetpath = str(target)
        sc.WorkingDirectory = str(workdir)
        sc.Description = "Infliction - Code-Editor mit AI-Agent"
        sc.save()
        return True
    except Exception as e:
        print(f"  Verknuepfung fehlgeschlagen: {e}")
        return False


def main() -> int:
    exe = find_exe()
    if not exe:
        print("FEHLER: keine gebaute .exe gefunden.")
        print(f"  Gesucht in: {RELEASE}")
        print("  Erst bauen:  cd frontend && npm run dist")
        return 1

    desk = desktop_dir()
    print(f"  gebaute EXE : {exe.name} ({exe.stat().st_size/1024/1024:.1f} MB)")
    print(f"  Desktop     : {desk}")

    dest = desk / "Infliction.exe"
    try:
        shutil.copy2(exe, dest)
        print(f"  kopiert     : {dest}")
    except PermissionError:
        print(f"  FEHLER: kein Schreibrecht auf {desk}")
        return 1

    link = desk / "Infliction.lnk"
    # Verknuepfung nur, wenn die Zieldatei nicht schon der Name ist
    if make_shortcut(dest, link, desk):
        print(f"  Verknuepfung : {link}")
    else:
        print("  (kein pywin32 - die .exe selbst liegt auf dem Desktop)")

    print("\nFERTIG: Infliction.exe liegt auf dem Desktop.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
