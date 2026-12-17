"""
services/ansicht.py — Dashboard als Desktop-App oder im Browser öffnen.

Gemeinsam genutzt von launcher.py (Startauswahl, Tray) und routers/ansicht.py
(Wechsel-Knopf in der Kopfleiste). Das App-Fenster ist Edge/Chrome im
App-Modus mit eigenem Profilordner; an diesem Ordner ist es von jedem Prozess
aus wiederzufinden — der Server kann also ein Fenster schliessen, das der
Launcher geöffnet hat.

Selbst schliessen kann sich das App-Fenster nicht: window.close() verweigert
Chromium, sobald im Fenster einmal navigiert wurde (geprüft 2026-12-17).
"""

import os
import shutil
import subprocess
import tempfile
import webbrowser

APP_PROFIL = os.path.join(tempfile.gettempdir(), "macro_dashboard_browser")
WINDOW_SIZE = "1400,900"
_OHNE_KONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)   # unter pythonw kein Aufblitzen


def _find_browser() -> str | None:
    """Sucht nach Edge oder Chrome auf dem System."""
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    for name in ("msedge", "chrome", "google-chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


def oeffne_browser(url: str) -> None:
    webbrowser.open(url)


def oeffne_app(url: str) -> None:
    """Natives App-Fenster; ohne Edge/Chrome bleibt nur der Standardbrowser."""
    browser = _find_browser()
    if not browser:
        oeffne_browser(url)
        return
    os.makedirs(APP_PROFIL, exist_ok=True)
    subprocess.Popen([
        browser,
        f"--app={url}",
        f"--window-size={WINDOW_SIZE}",
        f"--user-data-dir={APP_PROFIL}",
        "--disable-extensions",
        "--disable-infobars",
        "--disable-features=TranslateUI",
        # Windows-„Animationseffekte" aus => Edge meldet prefers-reduced-motion
        # und die App schaltet jede Bewegung auf 1 ms. Für das App-Fenster
        # ausdrücklich gewünscht anders; gilt nur für diesen Browserprozess.
        "--force-prefers-no-reduced-motion",
        "--no-first-run",
        "--no-default-browser-check",
    ])


def oeffnen(modus: str, url: str) -> None:
    """modus: "app" oder "browser"."""
    (oeffne_browser if modus == "browser" else oeffne_app)(url)


def schliesse_app_fenster() -> None:
    """Schliesst alle App-Fenster regulär (WM_CLOSE, wie ein Klick aufs X).
    Gesucht wird der Browser-Hauptprozess mit unserem Profilordner; die
    Kindprozesse (--type=renderer usw.) beendet Edge dann selbst."""
    profil = APP_PROFIL.replace("'", "''")
    suche = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' OR Name='chrome.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*--user-data-dir={profil}*' -and "
        "$_.CommandLine -notlike '*--type=*' } | ForEach-Object { $_.ProcessId }"
    )
    try:
        ausgabe = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", suche],
            capture_output=True, text=True, timeout=15, creationflags=_OHNE_KONSOLE,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return
    pids = {int(z) for z in ausgabe.split() if z.isdigit()}
    if pids:
        _wm_close(pids)


def _wm_close(pids: set[int]) -> None:
    """WM_CLOSE an jedes sichtbare Fenster der Prozesse. Nicht taskkill ohne
    /F: das schliesst je Prozess nur EIN Fenster, ein zweites App-Fenster
    bliebe offen (geprüft 2026-12-17)."""
    import ctypes
    from ctypes import wintypes as W
    user32 = ctypes.windll.user32

    @ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    def je_fenster(hwnd, _):
        pid = W.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            user32.PostMessageW(hwnd, 0x0010, 0, 0)   # WM_CLOSE
        return True

    user32.EnumWindows(je_fenster, 0)
