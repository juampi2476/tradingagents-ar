"""El análisis abierto del día: uno por día hábil, sin registrarse y con su propio link. Los activos rotan en un orden fijo."""
from __future__ import annotations

import datetime as dt
import logging
import re
import unicodedata

from . import db

LOG = logging.getLogger(__name__)
AR = dt.timezone(dt.timedelta(hours=-3))
ORDEN = ["AAPL", "GGAL", "NVDA", "MELI", "TSLA", "YPFD", "KO", "AMZN", "SPY", "BMA", "MSFT", "VIST", "META", "GLD", "PAMP", "GOOGL", "NFLX", "QQQ", "AMD", "JPM"]
INICIO = dt.date(2026, 12, 28)
_LISTO = False


def iniciar():
    global _LISTO
    if not _LISTO:
        db.ejecutar("CREATE TABLE IF NOT EXISTS publicos (fecha TEXT PRIMARY KEY, slug TEXT, ticker TEXT, nombre TEXT, analisis TEXT, decision TEXT, resumen TEXT, creado TEXT)")
        _LISTO = True


def de_que_toca(dia: dt.date) -> str:
    n = sum((INICIO + dt.timedelta(days=i)).weekday() < 5 for i in range(max(0, (dia - INICIO).days)))
    return ORDEN[n % len(ORDEN)]


def slug(nombre: str, ticker: str, fecha: str) -> str:
    t = "".join(c for c in unicodedata.normalize("NFD", nombre.lower()) if not unicodedata.combining(c))
    return "-".join(x for x in ["-".join(re.findall(r"[a-z0-9]+", t))[:40].strip("-"), ticker.lower() if ticker.lower() != t else "", fecha] if x)


def _analizar(ticker: str, fecha: str) -> dict:
    from . import seguimiento
    return seguimiento.analizar_para(None, ticker, None, fecha, modo="rapido", plazo="1a")


def _con_numeros(ticker: str, fecha: str) -> dict:
    """Sin IA: los mismos carteles y motivos del análisis, que se calculan. Falta solo la charla de los agentes."""
    import uuid
    from .aciertos import evaluar
    c = evaluar(ticker, fecha)
    if not c:
        raise ValueError(f"{ticker}: sin precio para analizarlo")
    p = c["plazos"]["1a"]
    try:
        from .dividendos import importante
        from .instrumentos import resolver_analisis
        div = importante(resolver_analisis(ticker), c["precio"], c["moneda"], c["clase"])
    except Exception:  # noqa: BLE001
        div = None
    r = {"id": uuid.uuid4().hex, "ticker": ticker, "fecha": fecha, "solo_numeros": True, "decision": {
        "decision": p["decision"], "plazo": "1a", "dividendos": div, "resumen": (p.get("simple") or {}).get("texto") or "", "plazos": {
            k: {"nombre": x["nombre"], "decision": x["decision"], "puntaje": x["puntaje"], "simple": x.get("simple")} for k, x in c["plazos"].items()}}}
    db.guardar_analisis(r["id"], None, r)
    return r


def tarea(ahora: dt.datetime | None = None, analizar=_analizar, numeros=_con_numeros) -> str:
    """Desde las 8 de un día hábil. Si a la primera la IA no puede, sale con los números. Hasta cinco intentos por día."""
    iniciar()
    ahora = ahora or dt.datetime.now(AR)
    f = ahora.date().isoformat()
    primero = not lista(1)                # el primero sale cualquier día, para que la página no arranque vacía
    if ahora.hour < 8 or (ahora.weekday() > 4 and not primero):
        return "no toca"
    if db.ejecutar("SELECT 1 AS x FROM publicos WHERE fecha=?", (f,), uno=True):
        return "ya estaba"
    intento = db.contar_intento(f"publico|{f}", 86400)
    if intento > 5:
        return "sin más intentos"
    from .aciertos import nombre_corto
    from .instrumentos import resolver_analisis
    t = "KO" if ahora.weekday() > 4 else de_que_toca(ahora.date())
    try:
        if intento > 1:                    # ya falló una vez hoy: no se insiste con la IA
            raise RuntimeError("segundo intento")
        r = analizar(t, f)
    except RuntimeError as e:
        print(f"[publico] {t}: sale con los números, sin IA ({str(e)[:60]})", flush=True)
        r = numeros(t, f)
    d = r["decision"]
    if not d.get("plazos"):
        raise ValueError(f"{t}: el análisis salió sin plazos")
    n = nombre_corto(resolver_analisis(t))
    db.ejecutar("INSERT INTO publicos (fecha, slug, ticker, nombre, analisis, decision, resumen, creado) VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (fecha) DO NOTHING",
                (f, slug(n, t, f), t, n, r["id"], d["decision"], str(d.get("resumen") or "")[:600], db.ahora()))
    return f"listo {t}"


def lista(limite: int = 60) -> list:
    iniciar()
    return db.ejecutar("SELECT fecha, slug, ticker, nombre, decision, resumen FROM publicos ORDER BY fecha DESC LIMIT ?", (limite,), todos=True)


def uno(s: str) -> dict | None:
    iniciar()
    p = db.ejecutar("SELECT * FROM publicos WHERE slug=?", (s,), uno=True)
    a = db.leer_analisis(p["analisis"]) if p else None
    return {**p, "datos": a} if a else None
