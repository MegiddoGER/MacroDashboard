"""
launcher.py — Startet Stocks OS mit Startauswahl und Tray Icon.

Ablauf: der Server startet SOFORT, und parallel fragt ein Auswahlfenster
(launcher_fenster.py), wie das Dashboard geöffnet werden soll:
  - Desktop-App: Edge/Chrome im App-Modus, ohne Adressleiste und Tabs;
  - Browser: als Tab im Standardbrowser.
Die Auswahl hält den Server nie auf — die Autostart-Aufgabe ist dafür da,
dass der tägliche LIVE-Snapshot läuft, auch wenn niemand das Fenster
anklickt. Wer „Auswahl merken" setzt, wird nicht mehr gefragt; im Tray lässt
sich das wieder einschalten.

Läuft bereits eine Instanz, startet kein zweiter Server (der Port wäre
belegt): es wird nur gefragt bzw. direkt geöffnet und dann beendet.

Verwendung:  py launcher.py
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pystray
from pystray import MenuItem as item
from PIL import Image, ImageDraw

import config  # lädt .env
from launcher_fenster import StartFenster
from services import ansicht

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
PROJEKT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(PROJEKT, "data", "launcher.log")
PREFS_PATH = os.path.join(PROJEKT, "data", "launcher.json")
MODI = ("app", "browser")


def _server_ready(url: str, timeout: float = 1.0) -> bool:
    """Prüft ob der HTTP-Server eine 200-Antwort liefert."""
    try:
        r = urllib.request.urlopen(url, timeout=timeout)
        return r.status == 200
    except (urllib.error.URLError, OSError, Exception):
        return False


# ---------------------------------------------------------------------------
# Gemerkte Auswahl (data/launcher.json, nicht versioniert)
# ---------------------------------------------------------------------------
def lade_praeferenzen() -> dict:
    """{"modus": zuletzt gewählter Modus, "fragen": Auswahlfenster beim Start}."""
    try:
        with open(PREFS_PATH, encoding="utf-8") as f:
            p = json.load(f)
    except (OSError, ValueError):
        p = {}
    return {"modus": p.get("modus") if p.get("modus") in MODI else "app",
            "fragen": bool(p.get("fragen", True))}


def speichere_praeferenzen(p: dict) -> None:
    try:
        with open(PREFS_PATH, "w", encoding="utf-8") as f:
            json.dump(p, f, indent=2)
    except OSError:
        pass   # nicht merken können ist kein Grund, den Start zu stören


# ---------------------------------------------------------------------------
# Tray-Symbol
# ---------------------------------------------------------------------------
def create_icon_image():
    """Tray-Icon: dasselbe Symbol wie Favicon/Fenster (static/img/icon-64.png).
    Fehlt die Datei, ein schlichtes Ersatzsymbol in denselben Farben."""
    try:
        return Image.open(os.path.join(PROJEKT, "static", "img", "icon-64.png"))
    except OSError:
        image = Image.new('RGB', (64, 64), color=(11, 20, 36))
        ImageDraw.Draw(image).line([(14, 44), (26, 31), (36, 38), (50, 20)],
                                   fill=(0, 212, 170), width=6)
        return image


def oeffnen(modus: str) -> None:
    ansicht.oeffnen(modus, URL)


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------
def starte_server(log) -> subprocess.Popen:
    """Ausgabe ins Log statt DEVNULL — unter pyw (Autostart) gibt es keine
    Konsole, ein Absturz wäre sonst spurlos."""
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app",
         "--host", HOST, "--port", str(PORT), "--timeout-keep-alive", "120"],
        stdout=log, stderr=subprocess.STDOUT, cwd=PROJEKT,
    )


def warte_auf_server(proc: subprocess.Popen, ereignisse: queue.Queue) -> None:
    """Läuft im eigenen Thread; meldet ("bereit",) oder ("fehler", text)."""
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    while not _server_ready(READY_URL):
        if proc.poll() is not None:
            ereignisse.put(("fehler", "Server-Prozess unerwartet beendet."))
            return
        if time.monotonic() > deadline:
            ereignisse.put(("fehler", f"Server antwortet nicht. Timeout nach {STARTUP_TIMEOUT_S} s."))
            return
        time.sleep(0.5)
    ereignisse.put(("bereit",))


# ---------------------------------------------------------------------------
# Steuerung
# ---------------------------------------------------------------------------
class Launcher:
    """Verbindet Server, Startfenster und Tray. Tk und pystray laufen in
    verschiedenen Threads; alles, was den Zustand ändert, geht deshalb als
    Ereignis durch eine Queue, die der Tk-Thread abarbeitet."""

    def __init__(self, fremder_server: bool):
        self.prefs = lade_praeferenzen()
        self.ereignisse: queue.Queue = queue.Queue()
        self.fremd = fremder_server          # eine andere Instanz besitzt den Server
        self.bereit = fremder_server
        self.ausstehend: str | None = None   # gewählt, wartet auf den Server
        self.exitcode = 0
        self.hinweis_gezeigt = False
        self.log = None
        self.server: subprocess.Popen | None = None
        self.tray: pystray.Icon | None = None
        self.fenster = StartFenster(
            vorwahl=self.prefs["modus"], adresse=f"{_URL_HOST}:{PORT}",
            on_wahl=self.wahl, on_hintergrund=self.in_den_hintergrund)

    def run(self) -> int:
        if self.fremd:
            self.fenster.setze_status("bereit", f"Läuft bereits · {_URL_HOST}:{PORT}")
        else:
            self.log = open(LOG_PATH, "w", encoding="utf-8")
            self.server = starte_server(self.log)
            threading.Thread(target=warte_auf_server, args=(self.server, self.ereignisse),
                             daemon=True).start()
            self.tray = self._tray()
            self.tray.run_detached()

        if self.prefs["fragen"]:
            self.fenster.zeigen()
        else:
            self.ausstehend = self.prefs["modus"]

        self.fenster.root.after(100, self._pumpe)
        self.fenster.root.mainloop()
        self._aufraeumen()
        return self.exitcode

    # --- Rückrufe aus dem Fenster (Tk-Thread) ---------------------------
    def wahl(self, modus: str, merken: bool) -> None:
        self.prefs["modus"] = modus
        if merken:
            self.prefs["fragen"] = False
        speichere_praeferenzen(self.prefs)
        self._oeffnen_sobald_bereit(modus)

    def in_den_hintergrund(self) -> None:
        if self.fremd:
            self.fenster.root.quit()
            return
        self.fenster.verbergen()
        if not self.hinweis_gezeigt and self.tray:
            self.hinweis_gezeigt = True
            self.tray.notify("Läuft im Hintergrund weiter — über das Tray-Symbol erreichbar.",
                             "Stocks OS")

    # --- Ablauf -----------------------------------------------------------
    def _oeffnen_sobald_bereit(self, modus: str) -> None:
        if self.bereit:
            oeffnen(modus)
            self.fenster.markiere(None)
            if self.fremd:
                self.fenster.root.quit()
            else:
                self.fenster.verbergen()
        else:
            self.ausstehend = modus
            self.fenster.markiere(modus)
            ziel = "als Desktop-App" if modus == "app" else "im Browser"
            self.fenster.setze_status("startet", f"Öffnet {ziel}, sobald der Server bereit ist …")

    def _pumpe(self) -> None:
        """Arbeitet die Ereignisse ab und wacht über den Serverprozess."""
        try:
            while True:
                art, *daten = self.ereignisse.get_nowait()
                if art == "bereit":
                    self.bereit = True
                    self.fenster.setze_status("bereit", f"Bereit · {_URL_HOST}:{PORT}")
                    if self.ausstehend:
                        modus, self.ausstehend = self.ausstehend, None
                        self._oeffnen_sobald_bereit(modus)
                elif art == "fehler":
                    self._fehler(daten[0])
                    return
                elif art == "oeffnen":
                    self._oeffnen_sobald_bereit(daten[0] or self.prefs["modus"])
                elif art == "auswahl":
                    self.fenster.zeigen()
                elif art == "fragen":
                    self.prefs["fragen"] = not self.prefs["fragen"]
                    speichere_praeferenzen(self.prefs)
                    if self.tray:
                        self.tray.update_menu()
                elif art == "beenden":
                    self.fenster.root.quit()
                    return
        except queue.Empty:
            pass

        if self.bereit and self.server is not None and self.server.poll() is not None:
            if self.server.returncode == 0:
                # „System Beenden" (/api/shutdown, os._exit(0)): gewollt. Exit 0,
                # damit die Autostart-Aufgabe NICHT neu startet.
                if self.log:
                    print("Server regulär beendet.", file=self.log, flush=True)
                self.fenster.root.quit()
            else:
                self._fehler(f"Server-Prozess wurde beendet (Code {self.server.returncode}).")
            return
        self.fenster.root.after(100, self._pumpe)

    def _fehler(self, text: str) -> None:
        """Sichtbar melden, dann mit Exit 1 enden — die Autostart-Aufgabe
        startet bei einem Fehlschlag neu (RestartCount 3)."""
        if self.log:
            print(text, file=self.log, flush=True)
        self.exitcode = 1
        self.fenster.markiere(None)
        self.fenster.setze_status("fehler", f"{text}  Details: data/launcher.log")
        self.fenster.zeigen()
        self.fenster.root.after(8000, self.fenster.root.quit)

    def _tray(self) -> pystray.Icon:
        senden = self.ereignisse.put
        menu = pystray.Menu(
            # Unsichtbarer Standard-Eintrag: Doppelklick öffnet den zuletzt gewählten Modus
            item("Öffnen", lambda: senden(("oeffnen", None)), default=True, visible=False),
            item("Als Desktop-App öffnen", lambda: senden(("oeffnen", "app"))),
            item("Im Browser öffnen", lambda: senden(("oeffnen", "browser"))),
            pystray.Menu.SEPARATOR,
            item("Startauswahl anzeigen …", lambda: senden(("auswahl",))),
            item("Beim Start fragen", lambda: senden(("fragen",)),
                 checked=lambda _: self.prefs["fragen"]),
            pystray.Menu.SEPARATOR,
            item("Beenden", lambda: senden(("beenden",))),
        )
        return pystray.Icon("StocksOS", create_icon_image(), "Stocks OS", menu)

    def _aufraeumen(self) -> None:
        if self.tray:
            self.tray.stop()
        if self.server is not None and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.server.kill()
        if not self.fremd:   # App-Fenster gehören zum eigenen Server
            ansicht.schliesse_app_fenster()
        self.fenster.root.destroy()


def main() -> None:
    fremd = _server_ready(READY_URL)
    prefs = lade_praeferenzen()
    if fremd and not prefs["fragen"]:
        oeffnen(prefs["modus"])   # zweiter Start: nur öffnen
        return
    sys.exit(Launcher(fremd).run())


if __name__ == "__main__":
    main()
