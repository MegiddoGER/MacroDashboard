"""
routers/ansicht.py — Wechsel zwischen Desktop-App und Browser.

Der Knopf in der Kopfleiste erkennt selbst, in welcher Ansicht er läuft
(display-mode: standalone = App-Fenster), und schickt das Ziel hierher.
Geöffnet wird auf dem Rechner, auf dem der Server läuft — deshalb nur für
Anfragen von localhost; von einem anderen Gerät aus ergäbe es keinen Sinn.
"""

from fastapi import APIRouter, BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import Response

from services.ansicht import oeffnen, schliesse_app_fenster

router = APIRouter(prefix="/ansicht")

LOKAL = ("127.0.0.1", "::1", "localhost")


def ist_lokal(request: Request) -> bool:
    return request.client is not None and request.client.host in LOKAL


@router.post("/wechseln")
async def wechseln(request: Request, hintergrund: BackgroundTasks,
                   ziel: str = Form(...), pfad: str = Form("/")):
    if not ist_lokal(request):
        raise HTTPException(403, "Ansichtswechsel nur auf dem Rechner des Servers")
    if ziel not in ("app", "browser"):
        raise HTTPException(400, "ziel muss 'app' oder 'browser' sein")
    if not pfad.startswith("/") or pfad.startswith("//"):
        pfad = "/"

    oeffnen(ziel, str(request.base_url).rstrip("/") + pfad)
    if ziel == "browser":
        # Erst nach der Antwort: das Fenster, das gerade fragt, ist das App-Fenster
        hintergrund.add_task(schliesse_app_fenster)
    return Response(status_code=204)
