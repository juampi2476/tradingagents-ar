"""Página de aciertos: qué cartel salió para los mismos activos de siempre y qué hizo el precio después.

Para que sea justo:
- La lista de activos es fija y se anota TODOS los días de mercado, sin elegir: no se puede mostrar solo lo que salió bien.
- El cartel se anota antes de saber qué pasa y no se corrige nunca.
- El resultado se mide en dólares con el activo original, desde el cierre del día anotado y a las ruedas exactas de cada plazo.
- Al lado va siempre la vara: cuántas veces subió cualquiera de la lista. Sin eso, un porcentaje de aciertos no dice nada.
El cartel es el mismo puntaje fijo de los análisis (agentes/puntaje.py): acá no interviene la IA ni datos de usuarios.
"""
from __future__ import annotations

import datetime as dt
import logging

from . import db

LOG = logging.getLogger(__name__)
AR = dt.timezone(dt.timedelta(hours=-3))
LISTA = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "MELI", "KO", "JPM", "AMD", "NFLX", "SPY", "QQQ", "GLD",
         "GGAL", "YPFD", "PAMP", "BMA", "VIST"]
MINIMO = 30          # con menos casos cerrados no se muestra un porcentaje
_LISTO = False


def iniciar():
    global _LISTO
    if _LISTO:
        return
    db.ejecutar("""CREATE TABLE IF NOT EXISTS aciertos (
        ticker TEXT, fecha TEXT, plazo TEXT, simbolo TEXT, nombre TEXT, decision TEXT, puntaje INTEGER, precio REAL,
        cierre TEXT, final_pct REAL, anotado TEXT, PRIMARY KEY (ticker, fecha, plazo))""")
    _LISTO = True


def hoy() -> str:
    return dt.datetime.now(AR).date().isoformat()


def nombre_corto(inst) -> str:
    """Primero el nombre del papel local (Pampa Energía, no PAM) y sin la aclaración entre paréntesis."""
    from .instrumentos import nombre_empresa
    n = nombre_empresa(inst.ticker)
    n = n if n != inst.ticker else nombre_empresa(inst.yahoo_externo or inst.ticker)
    return n.split(" (")[0]


def cartel_de(ticker: str, fecha: str) -> dict | None:
    """Los seis carteles del día, sin IA. None si no hay precio del activo original."""
    c = evaluar(ticker, fecha)
    return c and {**{k: c[k] for k in ("simbolo", "nombre", "fecha", "precio")}, "plazos": {k: (p["decision"], p["puntaje"]) for k, p in c["plazos"].items()}}


def evaluar(ticker: str, fecha: str) -> dict | None:
    """El puntaje completo del día, con sus motivos en simple. Sin IA."""
    from .agentes import evaluacion
    from .datos import mercado
    from .instrumentos import resolver_analisis
    inst = resolver_analisis(ticker)
    serie, simbolo, _ = mercado.senales_de(inst, fecha)
    if serie.empty:
        return None
    cal = evaluacion.calcular(inst, {"original": {"df": serie, "simbolo": simbolo, "nombre": inst.nombre_busqueda},
                                     "df": mercado.precios(inst.yahoo_local, fecha, 400)}, fecha)
    c = serie["Close"].dropna()
    return {"simbolo": simbolo, "nombre": nombre_corto(inst), "fecha": c.index[-1].date().isoformat(), "precio": float(c.iloc[-1]),
            "plazos": cal["plazos"], "moneda": cal["moneda"], "clase": cal["clase"]}


def _mercado_abierto(ahora: dt.datetime) -> bool:
    """De 11 a 18:15 (hora argentina) de un día hábil el último precio todavía no es un cierre."""
    return ahora.weekday() < 5 and dt.time(10, 30) <= ahora.time() < dt.time(18, 15)


def anotar(fecha: str | None = None, cartel=cartel_de) -> int:
    """Anota los carteles del último cierre. Si ya estaban, no los toca."""
    iniciar()
    n, fecha = 0, fecha or hoy()
    for t in LISTA:
        try:
            c = cartel(t, fecha)
        except Exception as e:  # noqa: BLE001 — uno que falle no frena al resto
            LOG.warning("aciertos: %s: %s", t, e)
            continue
        if not c or (dt.date.fromisoformat(fecha) - dt.date.fromisoformat(c["fecha"])).days > 5:
            continue
        for k, (dec, pts) in c["plazos"].items():
            n += bool(db.ejecutar(
                "INSERT INTO aciertos (ticker, fecha, plazo, simbolo, nombre, decision, puntaje, precio, anotado) VALUES (?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT (ticker, fecha, plazo) DO NOTHING RETURNING ticker",
                (t, c["fecha"], k, c["simbolo"], c["nombre"], dec, int(pts), c["precio"], db.ahora()), uno=True))
    return n


def _serie(simbolo: str, desde: str, hasta: str):
    from .datos import contexto
    return contexto._cierre(simbolo, hasta, (dt.date.fromisoformat(hasta) - dt.date.fromisoformat(desde)).days + 15)


def cerrar(fecha: str | None = None, serie=_serie) -> int:
    """Le pone el resultado a los que ya cumplieron su plazo. Las dos puntas salen de la misma serie, ajustada por dividendos."""
    from .agentes.puntaje import PLAZOS
    iniciar()
    fecha, n = fecha or hoy(), 0
    tope = {k: (dt.date.fromisoformat(fecha) - dt.timedelta(days=max(1, int(v[1] * 1.38)))).isoformat() for k, v in PLAZOS.items()}
    abiertos = [a for a in db.ejecutar("SELECT ticker, simbolo, fecha, plazo FROM aciertos WHERE final_pct IS NULL", todos=True) if a["fecha"] <= tope[a["plazo"]]]
    for sim in {a["simbolo"] for a in abiertos}:
        mios = [a for a in abiertos if a["simbolo"] == sim]
        try:
            s = serie(sim, min(a["fecha"] for a in mios), fecha)
        except Exception as e:  # noqa: BLE001
            LOG.warning("aciertos: %s: %s", sim, e)
            continue
        dias = [x.date().isoformat() for x in s.index]
        for a in mios:
            if a["fecha"] not in dias:
                continue
            i, fin = dias.index(a["fecha"]), dias.index(a["fecha"]) + PLAZOS[a["plazo"]][1]
            if fin < len(dias):
                db.ejecutar("UPDATE aciertos SET cierre=?, final_pct=? WHERE ticker=? AND fecha=? AND plazo=?",
                            (dias[fin], round((float(s.iloc[fin]) / float(s.iloc[i]) - 1) * 100, 2), a["ticker"], a["fecha"], a["plazo"]))
                n += 1
    return n


def tarea() -> str:
    """Una vez por cierre de mercado. Devuelve qué hizo."""
    iniciar()
    ahora = dt.datetime.now(AR)
    if _mercado_abierto(ahora):
        return "mercado abierto"
    # el cierre de hoy cuenta desde las 18:15; antes de las 10:30 es el de ayer
    clave = (ahora if ahora.time() >= dt.time(18, 15) else ahora - dt.timedelta(days=1)).date().isoformat()
    t = db.leer_tarea("aciertos") or {}
    if t.get("estado") == clave:
        return "ya estaba"
    n, c = anotar(ahora.date().isoformat()), cerrar(ahora.date().isoformat())
    # si no salió ninguno (sin datos), se reintenta en la próxima vuelta
    if n or db.ejecutar("SELECT 1 AS x FROM aciertos WHERE anotado>?", ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=4)).isoformat(),), uno=True):
        db.marcar_tarea("aciertos", clave)
    return f"{n} anotados, {c} cerrados"


# ------------------------------------------------------------------ lo que se muestra

def _bien(d: str, r: float) -> bool | None:
    return None if d == "MANTENER" else r > 0 if d == "COMPRAR" else r < 0


def _grupo(filas: list) -> dict:
    n = len(filas)
    return {"n": n, "subieron": sum(f["final_pct"] > 0 for f in filas), "promedio": round(sum(f["final_pct"] for f in filas) / n, 2) if n else None}


def resumen(plazo: str = "1s") -> dict:
    from .agentes.puntaje import PLAZOS
    iniciar()
    if plazo not in PLAZOS:
        plazo = "1s"
    filas = db.ejecutar("SELECT ticker, nombre, fecha, decision, puntaje, precio, cierre, final_pct FROM aciertos WHERE plazo=? ORDER BY fecha DESC, ticker", (plazo,), todos=True)
    for f in filas:
        f["nombre"] = "Pampa Energía" if f["nombre"] == "PAM" else (f["nombre"] or f["ticker"]).split(" (")[0]     # los primeros se anotaron con el nombre viejo
    cerrados = [f for f in filas if f["final_pct"] is not None]
    jugados = [f for f in cerrados if f["decision"] != "MANTENER"]
    ultimo = filas[0]["fecha"] if filas else None
    primero = db.ejecutar("SELECT min(fecha) AS f FROM aciertos", uno=True)["f"]
    return {
        "plazo": plazo, "nombre": PLAZOS[plazo][0], "ruedas": PLAZOS[plazo][1], "desde": primero, "minimo": MINIMO,
        "plazos": [{"id": k, "nombre": v[0], "cerrados": n} for k, v in PLAZOS.items()
                   for n in [db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE plazo=? AND final_pct IS NOT NULL", (k,), uno=True)["n"]]],
        "abiertos": len(filas) - len(cerrados), "cerrados": len(cerrados),
        "jugados": len(jugados), "aciertos": sum(bool(_bien(f["decision"], f["final_pct"])) for f in jugados),
        "todos": _grupo(cerrados), "por_cartel": {d: _grupo([f for f in cerrados if f["decision"] == d]) for d in ("COMPRAR", "MANTENER", "VENDER")},
        "hoy": {"fecha": ultimo, "filas": [{k: f[k] for k in ("ticker", "nombre", "decision", "puntaje")} for f in filas if f["fecha"] == ultimo]},
        "ultimos": [{**{k: f[k] for k in ("ticker", "nombre", "fecha", "decision", "cierre", "final_pct")}, "bien": _bien(f["decision"], f["final_pct"])}
                    for f in sorted(cerrados, key=lambda f: (f["cierre"], f["fecha"]), reverse=True)[:60]]}
