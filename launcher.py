"""
launcher.py — Startet Stocks OS als natives Desktop-Fenster mit Tray Icon.

Nutzt Microsoft Edge (oder Chrome) im App-Modus, sodass das Dashboard
wie eine native Desktop-Anwendung aussieht (ohne Adressleiste, Tabs etc.).
Das Programm nistet sich im Windows System Tray ein und lässt sich von dort öffnen/beenden.

Verwendung:  py launcher.py
"""

import subprocess
import sys
import time
import os
import shutil
import tempfile
import urllib.request
import urllib.error
import threading

import pystray
from pystray import MenuItem as item
from PIL import Image, ImageDraw

import config  # lädt .env

# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------
HOST = config.APP_HOST
PORT = config.APP_PORT
# Bind-Adressen wie 0.0.0.0 sind nicht aufrufbar — für die Browser-URL auf localhost drehen.
_URL_HOST = "127.0.0.1" if HOST in ("0.0.0.0", "::") else HOST
URL = f"http://{_URL_HOST}:{PORT}"
# Bereitschaft an einer statischen Datei prüfen, nicht an "/": die Startseite
# rechnet beim ersten Aufruf die Trefferquote über die ganze DB (kalt nach dem
# Booten ~35 s) und blockiert dabei die Event-Loop — jede 1-s-Probe lief ins
# Leere, der Autostart brach mit Exit 1 ab.
READY_URL = f"{URL}/static/css/tokens.css"
STARTUP_TIMEOUT_S = 180
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "launcher.log")
WINDOW_SIZE = "1400,900"


def _server_ready(url: str, timeout: float = 1.0) -> bool:
    """Prüft ob der HTTP-Server eine 200-Antwort liefert."""
    try:
        r = urllib.request.urlopen(url, timeout=timeout)
        return r.status == 200
    except (urllib.error.URLError, OSError, Exception):
        return False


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

def create_icon_image():
    """Tray-Icon: dasselbe Symbol wie Favicon/Fenster (static/img/icon-64.png).
    Fehlt die Datei, ein schlichtes Ersatzsymbol in denselben Farben."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img", "icon-64.png")
    try:
        return Image.open(path)
    except OSError:
        image = Image.new('RGB', (64, 64), color=(11, 20, 36))
        ImageDraw.Draw(image).line([(14, 44), (26, 31), (36, 38), (50, 20)],
                                   fill=(0, 212, 170), width=6)
        return image


browser_procs: list[subprocess.Popen] = []

def open_browser():
    """Öffnet das native Browser-Fenster und speichert den Prozess für späteres Aufräumen."""
    browser = _find_browser()
    if not browser:
        print(f" Kein Edge/Chrome gefunden. Öffne manuell: {URL}")
        return

    user_data_dir = os.path.join(tempfile.gettempdir(), "macro_dashboard_browser")
    os.makedirs(user_data_dir, exist_ok=True)

    print(f"  Öffne natives Fenster mit: {os.path.basename(browser)}")
    proc = subprocess.Popen([
        browser,
        f"--app={URL}",
        f"--window-size={WINDOW_SIZE}",
        f"--user-data-dir={user_data_dir}",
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
    browser_procs.append(proc)


def main():
    # 1. FastAPI/Uvicorn-Server im Hintergrund starten. Ausgabe ins Log statt
    #    DEVNULL — unter pyw (Autostart) gibt es keine Konsole, ein Absturz
    #    wäre sonst spurlos.
    log = open(LOG_PATH, "w", encoding="utf-8")
    server_proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "main:app",
            "--host", HOST,
            "--port", str(PORT),
            "--timeout-keep-alive", "120",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=os.path.dirname(os.path.abspath(__file__)),
    )

    # 2. Warten bis der HTTP-Server wirklich antwortet
    print("Starte FastAPI-Server …")
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while not _server_ready(READY_URL):
        # Prüfen ob der Prozess abgestürzt ist
        if server_proc.poll() is not None:
            print("Server-Prozess unerwartet beendet.", file=log, flush=True)
            sys.exit(1)
        if time.monotonic() > deadline:
            print(f"Server antwortet nicht. Timeout nach {STARTUP_TIMEOUT_S} s.",
                  file=log, flush=True)
            server_proc.terminate()
            sys.exit(1)
        time.sleep(0.5)

    time.sleep(1.0)
    print(f"Server bereit auf {URL}")

    # 3. Direkt das Browserfenster öffen
    open_browser()

    # 4. System Tray Icon Setup
    def on_open_clicked(icon, item):
        open_browser()

    def on_quit_clicked(icon, item):
        icon.stop()

    menu = pystray.Menu(
        item('Stocks OS öffnen', on_open_clicked, default=True),
        item('Beenden', on_quit_clicked)
    )

    icon = pystray.Icon("StocksOS", create_icon_image(), "Stocks OS", menu)

    # 5. Monitor Thread: Überwacht ob der Server stirbt
    def monitor_process():
        while True:
            if server_proc.poll() is not None:
                icon.stop()
                break
            time.sleep(1)

    threading.Thread(target=monitor_process, daemon=True).start()

    # 6. Starte Icon (Blockiert den Main-Thread bis icon.stop() gerufen wird)
    print(" System Tray Icon aktiv.")
    try:
        icon.run()
    except Exception as e:
        print(f"Error in icon.run(): {e}")

    # 7. Aufräumen nachdem icon.stop() gerufen wurde
    print(" Beende Server …")
    if server_proc.poll() is None:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server_proc.kill()
            
    # Browser-Fenster schließen
    for bproc in browser_procs:
        try:
            if bproc.poll() is None:
                bproc.kill()
        except:
            pass

    print("Fertig.")


if __name__ == "__main__":
    main()
