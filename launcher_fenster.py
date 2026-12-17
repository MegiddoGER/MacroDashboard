"""
launcher_fenster.py — Startauswahl des Launchers: Desktop-App oder Browser.

Reine Ansicht. Kennt weder Server noch Prozesse: launcher.py reicht zwei
Rückrufe herein und meldet den Serverzustand über setze_status(). Flächen
werden mit Pillow vierfach überabgetastet gerendert, weil der Tk-Canvas unter
Windows keine Kantenglättung kennt — runde Ecken sähen sonst gezackt aus.
Farben aus static/css/tokens.css, damit das Fenster wie das Dashboard liest.
"""

import ctypes
import os
import tkinter as tk
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter, ImageTk

_IMG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img")

BG_OBEN, BG_UNTEN = (7, 12, 22), (16, 26, 44)
KARTE, KARTE_FOKUS, KARTE_AKTIV = (17, 25, 42), (24, 34, 54), (13, 42, 47)
RAND, RAND_FOKUS = (36, 48, 68), (66, 82, 106)
AKZENT = (0, 212, 170)
TEXT, TEXT_DIM, TEXT_MUTED = "#e8eef7", "#93a3b8", "#74859c"
GRUEN, GELB, ROT = (34, 197, 94), (234, 179, 8), (239, 68, 68)

ICON_FONT = "Segoe Fluent Icons"   # Windows 11; MDL2 ist der Windows-10-Ersatz
GLYPHEN = {"app": "", "browser": ""}   # TVMonitor, Globe
KARTEN = (
    ("app", "Desktop-App", "Eigenes Fenster ohne Adressleiste —\nwie ein installiertes Programm."),
    ("browser", "Im Browser", "Als Tab im Standardbrowser — mit\nLesezeichen, Zoom und Erweiterungen."),
)

B, H = 600, 404                  # logische Fenstergrösse
KARTE_Y, KARTE_B, KARTE_H = 104, 260, 176


def _hex(rgb: tuple) -> str:
    return "#%02x%02x%02x" % rgb


def _dpi_bewusst() -> None:
    """Vor tk.Tk() aufrufen: sonst skaliert Windows das Fenster als Bitmap hoch
    und jede Schrift wird unscharf. Dazu eine eigene AppUserModelID, damit die
    Taskleiste das Stocks-OS-Symbol zeigt statt des Python-Symbols."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("StocksOS.Launcher")
    except (AttributeError, OSError):
        pass


def _titelleiste_einfaerben(root: tk.Tk) -> None:
    """Windows-11-Titelleiste dunkel und im Hintergrundton (DWM-Attribute 20
    und 35). Auf älteren Systemen wirkungslos, nie ein Fehler."""
    try:
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dunkel = ctypes.c_int(1)
        dwm(hwnd, 20, ctypes.byref(dunkel), ctypes.sizeof(dunkel))
        r, g, b = BG_OBEN
        farbe = ctypes.c_int(r | g << 8 | b << 16)
        dwm(hwnd, 35, ctypes.byref(farbe), ctypes.sizeof(farbe))
    except (AttributeError, OSError):
        pass


class StartFenster:
    """Das Auswahlfenster. Es ist zugleich das Tk-Wurzelfenster des Launchers
    und lebt so lange wie der Prozess; „schliessen" heisst verbergen."""

    def __init__(self, *, vorwahl: str, adresse: str,
                 on_wahl: Callable[[str, bool], None],
                 on_hintergrund: Callable[[], None]):
        _dpi_bewusst()
        self.root = root = tk.Tk()
        root.withdraw()
        root.title("Stocks OS")
        root.resizable(False, False)
        try:
            root.iconbitmap(os.path.join(_IMG, "favicon.ico"))
        except tk.TclError:
            pass

        self.s = s = root.winfo_fpixels("1i") / 96.0
        self._on_wahl, self._on_hintergrund = on_wahl, on_hintergrund
        self._fokus = vorwahl
        self._aktiv: str | None = None
        self._merken = False
        self._puls_an = False
        self._zustand = "startet"
        self._bilder: dict[str, ImageTk.PhotoImage] = {}

        w, h = self._px(B), self._px(H)
        root.geometry(f"{w}x{h}+{(root.winfo_screenwidth() - w) // 2}"
                      f"+{(root.winfo_screenheight() - h) // 2 - self._px(40)}")
        self.c = c = tk.Canvas(root, width=w, height=h, highlightthickness=0,
                               bg=_hex(BG_OBEN))
        c.pack()
        self._zeichnen(adresse)

        root.protocol("WM_DELETE_WINDOW", on_hintergrund)
        root.bind("<Escape>", lambda e: on_hintergrund())
        root.bind("1", lambda e: self._waehlen("app"))
        root.bind("2", lambda e: self._waehlen("browser"))
        root.bind("<Return>", lambda e: self._waehlen(self._fokus))
        for taste in ("<Left>", "<Right>", "<Tab>"):
            root.bind(taste, self._fokus_wechseln)
        root.bind("<space>", lambda e: self._merken_umschalten())
        root.after(650, self._pulsieren)

    # ------------------------------------------------------------------
    # Öffentliche Schnittstelle (nur aus dem Tk-Thread aufrufen)
    # ------------------------------------------------------------------
    def zeigen(self) -> None:
        self.root.deiconify()
        self.root.update_idletasks()
        _titelleiste_einfaerben(self.root)
        self.root.lift()
        self.root.focus_force()

    def verbergen(self) -> None:
        self.root.withdraw()

    def sichtbar(self) -> bool:
        return self.root.state() == "normal"

    def setze_status(self, zustand: str, text: str) -> None:
        """zustand: "startet" (pulsierender gelber Punkt), "bereit" oder "fehler"."""
        self._zustand = zustand
        self.c.itemconfigure("status", text=text,
                             fill=_hex(ROT) if zustand == "fehler" else TEXT_DIM)
        self._punkt_setzen()

    def markiere(self, modus: str | None) -> None:
        """Hebt die gewählte Karte hervor, solange sie auf den Server wartet."""
        self._aktiv = modus
        self._karten_aktualisieren()

    # ------------------------------------------------------------------
    # Zeichnen
    # ------------------------------------------------------------------
    def _px(self, v: float) -> int:
        return round(v * self.s)

    def _flaeche(self, b: int, h: int, radius: int, fuellung, rand, randbreite=1) -> ImageTk.PhotoImage:
        k, b, h = 4, self._px(b), self._px(h)
        img = Image.new("RGBA", (b * k, h * k), (0, 0, 0, 0))
        ImageDraw.Draw(img).rounded_rectangle(
            [0, 0, b * k - 1, h * k - 1], radius=self._px(radius) * k, fill=fuellung,
            outline=rand, width=max(1, round(randbreite * self.s)) * k)
        return ImageTk.PhotoImage(img.resize((b, h), Image.LANCZOS))

    def _hintergrund(self) -> ImageTk.PhotoImage:
        b, h = self._px(B), self._px(H)
        maske = Image.linear_gradient("L").resize((b, h))
        bild = Image.composite(Image.new("RGB", (b, h), BG_UNTEN),
                               Image.new("RGB", (b, h), BG_OBEN), maske)
        # Weicher Akzentschein oben links, wie der App-Hintergrund
        klein = (b // 4, h // 4)
        schein = Image.new("L", klein, 0)
        ImageDraw.Draw(schein).ellipse([-klein[0] // 4, -klein[1] // 2, klein[0] // 3, klein[1] // 4], fill=30)
        schein = schein.filter(ImageFilter.GaussianBlur(klein[0] / 10)).resize((b, h), Image.BICUBIC)
        return ImageTk.PhotoImage(Image.composite(Image.new("RGB", (b, h), AKZENT), bild, schein))

    def _zeichnen(self, adresse: str) -> None:
        c, p = self.c, self._px
        self._bilder["bg"] = self._hintergrund()
        c.create_image(0, 0, image=self._bilder["bg"], anchor="nw")

        try:
            logo = Image.open(os.path.join(_IMG, "icon-192.png")).convert("RGBA")
            self._bilder["logo"] = ImageTk.PhotoImage(logo.resize((p(40), p(40)), Image.LANCZOS))
            c.create_image(p(32), p(34), image=self._bilder["logo"], anchor="nw")
        except OSError:
            pass
        c.create_text(p(86), p(32), anchor="nw", text="Stocks OS", fill=TEXT,
                      font=("Segoe UI Variable Display", 17, "bold"))
        c.create_text(p(87), p(62), anchor="nw", fill=TEXT_DIM,
                      text="Wie soll das Dashboard geöffnet werden?",
                      font=("Segoe UI Variable Text", 10))

        # Karten: je drei vorgerenderte Zustände
        for zustand, fuellung, rand, breite in (
                ("normal", KARTE, RAND, 1), ("fokus", KARTE_FOKUS, RAND_FOKUS, 1),
                ("aktiv", KARTE_AKTIV, AKZENT, 2)):
            self._bilder[zustand] = self._flaeche(KARTE_B, KARTE_H, 12, fuellung, rand, breite)
            self._bilder["chip_" + zustand] = self._flaeche(22, 22, 6, (0, 0, 0, 0),
                                                            AKZENT if zustand == "aktiv" else RAND_FOKUS)
        for i, (modus, titel, text) in enumerate(KARTEN):
            x, y, tag = 32 + i * (KARTE_B + 16), KARTE_Y, f"karte_{modus}"
            c.create_image(p(x), p(y), anchor="nw", tags=(tag, f"{tag}_flaeche"))
            c.create_image(p(x + KARTE_B - 42), p(y + 20), anchor="nw", tags=(tag, f"{tag}_chip"))
            c.create_text(p(x + KARTE_B - 31), p(y + 31), text=str(i + 1), fill=TEXT_MUTED,
                          font=("Segoe UI Variable Text", 8, "bold"), tags=(tag, f"{tag}_taste"))
            c.create_text(p(x + 22), p(y + 22), anchor="nw", text=GLYPHEN[modus],
                          fill=_hex(AKZENT), font=(ICON_FONT, 22), tags=(tag,))
            c.create_text(p(x + 24), p(y + 82), anchor="nw", text=titel, fill=TEXT,
                          font=("Segoe UI Variable Display", 13, "bold"), tags=(tag,))
            c.create_text(p(x + 24), p(y + 112), anchor="nw", text=text, fill=TEXT_DIM,
                          font=("Segoe UI Variable Text", 9), tags=(tag, f"{tag}_text"))
            c.tag_bind(tag, "<Enter>", lambda e, m=modus: self._fokus_setzen(m))
            c.tag_bind(tag, "<Button-1>", lambda e, m=modus: self._waehlen(m))
            c.tag_bind(tag, "<Enter>", lambda e: c.configure(cursor="hand2"), add="+")
            c.tag_bind(tag, "<Leave>", lambda e: c.configure(cursor=""), add="+")
        self._karten_aktualisieren()

        # Merken-Schalter
        y = KARTE_Y + KARTE_H + 22
        self._bilder["box_aus"] = self._flaeche(16, 16, 4, (0, 0, 0, 0), RAND_FOKUS, 1.5)
        box_an = Image.new("RGBA", (p(16) * 4, p(16) * 4), (0, 0, 0, 0))
        d = ImageDraw.Draw(box_an)
        d.rounded_rectangle([0, 0, p(16) * 4 - 1, p(16) * 4 - 1], radius=p(4) * 4, fill=AKZENT)
        e = p(16) * 4
        d.line([(e * .26, e * .52), (e * .43, e * .68), (e * .75, e * .34)],
               fill=(4, 18, 28), width=round(e * .12), joint="curve")
        self._bilder["box_an"] = ImageTk.PhotoImage(box_an.resize((p(16), p(16)), Image.LANCZOS))
        c.create_image(p(34), p(y), anchor="nw", image=self._bilder["box_aus"], tags=("merken", "box"))
        c.create_text(p(60), p(y + 8), anchor="w", fill=TEXT_DIM, tags=("merken",),
                      text="Auswahl merken und beim nächsten Start direkt öffnen",
                      font=("Segoe UI Variable Text", 9))
        c.tag_bind("merken", "<Button-1>", lambda e: self._merken_umschalten())
        c.tag_bind("merken", "<Enter>", lambda e: c.configure(cursor="hand2"))
        c.tag_bind("merken", "<Leave>", lambda e: c.configure(cursor=""))

        # Fusszeile: Trennlinie, Serverstatus, Hintergrund-Link
        y = H - 52
        c.create_line(p(32), p(y), p(B - 32), p(y), fill=_hex(RAND))
        for name, farbe in (("gruen", GRUEN), ("gelb", GELB), ("gelb_matt", (120, 96, 20)), ("rot", ROT)):
            punkt = Image.new("RGBA", (p(8) * 4, p(8) * 4), (0, 0, 0, 0))
            ImageDraw.Draw(punkt).ellipse([0, 0, p(8) * 4 - 1, p(8) * 4 - 1], fill=farbe)
            self._bilder["punkt_" + name] = ImageTk.PhotoImage(punkt.resize((p(8), p(8)), Image.LANCZOS))
        c.create_image(p(34), p(y + 26), anchor="w", tags=("punkt",))
        c.create_text(p(50), p(y + 26), anchor="w", tags=("status",), fill=TEXT_DIM,
                      text=f"Server startet auf {adresse} …", font=("Segoe UI Variable Text", 9))
        c.create_text(p(B - 32), p(y + 26), anchor="e", tags=("weg",), fill=TEXT_MUTED,
                      text="Im Hintergrund lassen   Esc", font=("Segoe UI Variable Text", 9))
        c.tag_bind("weg", "<Button-1>", lambda e: self._on_hintergrund())
        c.tag_bind("weg", "<Enter>", lambda e: (c.itemconfigure("weg", fill=TEXT), c.configure(cursor="hand2")))
        c.tag_bind("weg", "<Leave>", lambda e: (c.itemconfigure("weg", fill=TEXT_MUTED), c.configure(cursor="")))
        self._punkt_setzen()

    def _karten_aktualisieren(self) -> None:
        for modus, _, _ in KARTEN:
            tag = f"karte_{modus}"
            zustand = ("aktiv" if self._aktiv == modus
                       else "fokus" if self._fokus == modus and self._aktiv is None else "normal")
            self.c.itemconfigure(f"{tag}_flaeche", image=self._bilder[zustand])
            self.c.itemconfigure(f"{tag}_chip", image=self._bilder["chip_" + zustand])
            self.c.itemconfigure(f"{tag}_taste", fill=_hex(AKZENT) if zustand == "aktiv"
                                 else TEXT_DIM if zustand == "fokus" else TEXT_MUTED)

    def _punkt_setzen(self) -> None:
        if self._zustand == "startet":
            self._puls_an = not self._puls_an
            bild = "punkt_gelb" if self._puls_an else "punkt_gelb_matt"
        else:
            bild = "punkt_gruen" if self._zustand == "bereit" else "punkt_rot"
        self.c.itemconfigure("punkt", image=self._bilder[bild])

    def _pulsieren(self) -> None:
        if self._zustand == "startet":
            self._punkt_setzen()
            self.root.after(650, self._pulsieren)

    # ------------------------------------------------------------------
    # Bedienung
    # ------------------------------------------------------------------
    def _fokus_setzen(self, modus: str) -> None:
        self._fokus = modus
        self._karten_aktualisieren()

    def _fokus_wechseln(self, _e=None) -> str:
        self._fokus_setzen("browser" if self._fokus == "app" else "app")
        return "break"   # Tab nicht an Tk weiterreichen

    def _merken_umschalten(self) -> None:
        self._merken = not self._merken
        self.c.itemconfigure("box", image=self._bilder["box_an" if self._merken else "box_aus"])

    def _waehlen(self, modus: str) -> None:
        self._fokus = modus
        self._on_wahl(modus, self._merken)
