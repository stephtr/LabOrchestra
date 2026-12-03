"""Laborratte als PythonDevice im Laborserver.

Lädt Laborratte.py, gibt ihm get_device_state des Servers und lässt den Slack-Bot laufen,
bis das Gerät gestoppt wird. Druck, Pumpen und Teilchenname kommen damit direkt aus dem Server.
Wie die anderen Python-Geräte in der C#-App registrieren (DeviceManager.cs), sonst wird es nie gestartet.

Geräteparameter (argv), alle optional:
  pfad       Ordner mit Laborratte.py (Standard: gesucht im Server-Ordner und in Devices/)
  env_file   Konfigurationsdatei für Laborratte (Standard: .env.local im Server-Ordner)
"""
import asyncio
import importlib.util
import os
import sys
import traceback

WRAPPER_VERSION = 3

try:
    argv                                             # setzt C# nur, wenn das Gerät mit Argumenten angelegt wurde
except NameError:
    argv = None
is_running: bool
get_device_state: callable
send_status_update: callable

state = {"status": "initializing"}


def _status(text):
    state["status"] = text
    try:
        send_status_update()
    except Exception:
        pass


def _arg(name):
    """Geräteparameter – argv existiert nur, wenn das Gerät in C# mit Argumenten angelegt wurde."""
    return getattr(globals().get("argv"), name, "") or ""


def _finde_laborratte():
    """Laborratte.py in pfad, im Server-Ordner oder in Devices/ suchen – Schreibweise egal."""
    ordner = [_arg("pfad"), os.getcwd(), os.path.join(os.getcwd(), "Devices")]
    for d in ordner:
        if d and os.path.isdir(d):
            for name in os.listdir(d):
                if name.lower() == "laborratte.py":
                    return os.path.join(d, name)
    raise FileNotFoundError(f"Laborratte.py nicht gefunden (gesucht in: {', '.join(o for o in ordner if o)})")


def _laden():
    datei = _finde_laborratte()
    env_file = _arg("env_file") or ".env.local"
    print(f"Laborratte: lade {datei} (Konfiguration {os.path.abspath(env_file)})")
    if os.path.dirname(datei) not in sys.path:
        sys.path.insert(0, os.path.dirname(datei))
    if not hasattr(sys, "argv"):                     # eingebettetes Python hat evtl. kein sys.argv
        sys.argv = ["laborratte"]
    os.environ["LABORRATTE_ENV"] = env_file
    os.environ["DATENQUELLE"] = "device"             # hat Vorrang vor der .env-Datei
    spec = importlib.util.spec_from_file_location("laborratte", datei)
    L = importlib.util.module_from_spec(spec)
    L.print = print                                  # Ausgaben in die Server-Konsole (C# ersetzt print)
    sys.modules["laborratte"] = L                    # bei jedem Gerätestart frisch geladen
    spec.loader.exec_module(L)
    L.GERAETE_HOST["get_device_state"] = get_device_state
    if globals().get("action"):                      # Turbos schalten (nach „ja“-Bestätigung im Chat)
        L.GERAETE_HOST["action"] = globals()["action"]
    return L


def main():
    print(f"Laborratte: Gerät startet (Wrapper v{WRAPPER_VERSION})")
    loop = asyncio.new_event_loop()                  # eigene Event-Loop in diesem Geräte-Thread
    asyncio.set_event_loop(loop)
    try:
        L = _laden()
    except Exception as e:
        _status(f"error: {e!r}")
        print(f"Laborratte: Start fehlgeschlagen: {e!r}\n{traceback.format_exc()}")
        loop.close()
        return

    haupt = loop.create_task(L.main())

    async def beobachten():
        _status("running")
        while is_running and not haupt.done():
            await asyncio.sleep(1)
        haupt.cancel()                               # Gerät gestoppt → Bot sauber beenden
        await asyncio.gather(haupt, return_exceptions=True)

    try:
        loop.run_until_complete(beobachten())
        fehler = None if haupt.cancelled() else haupt.exception()
        if fehler:
            _status(f"error: {fehler!r}")
            print(f"Laborratte beendet: {fehler!r}\n"
                  + "".join(traceback.format_exception(type(fehler), fehler, fehler.__traceback__)))
        else:
            _status("stopped")
    finally:
        rest = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for t in rest:
            t.cancel()
        if rest:
            loop.run_until_complete(asyncio.gather(*rest, return_exceptions=True))
        L._hw_pool.shutdown(wait=False)
        L._com_pool.shutdown(wait=False)
        loop.close()
