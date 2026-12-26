"""Página de aciertos: qué cartel salió para los mismos activos de siempre y qué hizo el precio después.

Para que sea justo:
- La lista de activos es fija y se anota TODOS los días de mercado, sin elegir: no se puede mostrar solo lo que salió bien.
- Solo se anota el cierre del mismo día, con hora y versión; jamás se reconstruyen señales anteriores.
- Se mide la dirección del precio en dólares desde el cierre de referencia; no es una rentabilidad ejecutable ni incluye dividendos.
- Al lado va siempre la vara: cuántas veces subió cualquiera de la lista. Sin eso, un porcentaje de aciertos no dice nada.
El cartel es el mismo puntaje fijo de los análisis (agentes/puntaje.py): acá no interviene la IA ni datos de usuarios.
"""
from __future__ import annotations

import datetime as dt
import logging
import math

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
        cierre TEXT, final_pct REAL, anotado TEXT, prospectivo INTEGER DEFAULT 0, version TEXT,
        PRIMARY KEY (ticker, fecha, plazo))""")
    db._agregar_columna("aciertos", "prospectivo", "INTEGER DEFAULT 0")
    db._agregar_columna("aciertos", "version", "TEXT")
    _LISTO = True


def _ahora() -> dt.datetime:
    return dt.datetime.now(AR)


def hoy() -> str:
    return _ahora().date().isoformat()


def _version() -> str:
    from .agentes.puntaje import VERSION
    return VERSION


def _ventana(ahora: dt.datetime, fecha: str) -> bool:
    return (ahora.date().isoformat() == fecha and ahora.weekday() < 5
            and ahora.time() >= dt.time(19, 30))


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
    """Solo el cierre de hoy, efectivamente anotado hoy. Sin backfill."""
    from .agentes.puntaje import PLAZOS
    iniciar()
    n, fecha = 0, fecha or hoy()
    if not _ventana(_ahora(), fecha):
        return 0
    version = _version()
    for t in LISTA:
        if not _ventana(_ahora(), fecha):
            break
        existentes = db.ejecutar("SELECT plazo FROM aciertos WHERE ticker=? AND fecha=?", (t, fecha), todos=True)
        if {r["plazo"] for r in existentes} >= set(PLAZOS):
            continue
        try:
            c = cartel(t, fecha)
        except Exception as e:  # noqa: BLE001
            LOG.warning("aciertos: %s: %s", t, e)
            continue
        if not c or c.get("fecha") != fecha:
            continue
        try:
            precio = float(c["precio"])
        except (KeyError, ValueError, TypeError):
            continue
        if not math.isfinite(precio) or precio <= 0:
            continue
        for k, (dec, pts) in c["plazos"].items():
            hora = _ahora()
            if not _ventana(hora, fecha):
                break
            if k not in PLAZOS or dec not in ("COMPRAR", "MANTENER", "VENDER") or not math.isfinite(pts) or not 0 <= pts <= 100:
                continue
            n += bool(db.ejecutar(
                "INSERT INTO aciertos (ticker, fecha, plazo, simbolo, nombre, decision, puntaje, precio, anotado, prospectivo, version) "
                "VALUES (?,?,?,?,?,?,?,?,?,1,?) ON CONFLICT (ticker, fecha, plazo) DO NOTHING RETURNING ticker",
                (t, fecha, k, c["simbolo"], c["nombre"], dec, int(pts), precio, hora.astimezone(dt.timezone.utc).isoformat(), version), uno=True))
    return n


def _serie(simbolo: str, desde: str, hasta: str):
    from .datos import contexto
    return contexto._cierre(simbolo, hasta, (dt.date.fromisoformat(hasta) - dt.date.fromisoformat(desde)).days + 15)


def cerrar(fecha: str | None = None, serie=_serie) -> int:
    """Cierra registros prospectivos de la versión actual; variación del precio, no rentabilidad total."""
    from .agentes.puntaje import PLAZOS
    iniciar()
    fecha, n = fecha or hoy(), 0
    tope = {k: (dt.date.fromisoformat(fecha) - dt.timedelta(days=max(1, int(v[1] * 1.38)))).isoformat() for k, v in PLAZOS.items()}
    abiertos = [a for a in db.ejecutar("SELECT ticker, simbolo, fecha, plazo FROM aciertos WHERE final_pct IS NULL AND prospectivo=1 AND version=?",
                                     (_version(),), todos=True) if a["plazo"] in tope and a["fecha"] <= tope[a["plazo"]]]
    for sim in {a["simbolo"] for a in abiertos}:
        mios = [a for a in abiertos if a["simbolo"] == sim]
        try:
            s = serie(sim, min(a["fecha"] for a in mios), fecha)
        except Exception as e:  # noqa: BLE001
            LOG.warning("aciertos: %s: %s", sim, e)
            continue
        s = s.sort_index().loc[:fecha]
        s = s[~s.index.duplicated(keep="last")]
        dias = [x.date().isoformat() for x in s.index]
        for a in mios:
            if a["fecha"] not in dias:
                continue
            i, fin = dias.index(a["fecha"]), dias.index(a["fecha"]) + PLAZOS[a["plazo"]][1]
            if fin < len(dias):
                entrada, salida = float(s.iloc[i]), float(s.iloc[fin])
                if not all(math.isfinite(v) and v > 0 for v in (entrada, salida)):
                    continue
                db.ejecutar("UPDATE aciertos SET cierre=?, final_pct=? WHERE ticker=? AND fecha=? AND plazo=? AND final_pct IS NULL AND prospectivo=1 AND version=?",
                            (dias[fin], round((salida / entrada - 1) * 100, 2), a["ticker"], a["fecha"], a["plazo"], _version()))
                n += 1
    return n


def tarea() -> str:
    """Solo registra durante la ventana de cierre; reintenta faltantes sin inventarlos."""
    iniciar()
    ahora = _ahora()
    fecha = ahora.date().isoformat()
    if not _ventana(ahora, fecha):
        return "no toca"
    n = anotar(fecha)
    c = cerrar(fecha)
    return f"{n} anotados, {c} cerrados" if n or c else "ya estaba"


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
    version = _version()
    filas = db.ejecutar("SELECT ticker, nombre, fecha, decision, puntaje, precio, cierre, final_pct FROM aciertos WHERE plazo=? AND prospectivo=1 AND version=? ORDER BY fecha DESC, ticker",
                       (plazo, version), todos=True)
    for f in filas:
        f["nombre"] = "Pampa Energía" if f["nombre"] == "PAM" else (f["nombre"] or f["ticker"]).split(" (")[0]     # los primeros se anotaron con el nombre viejo
    cerrados = [f for f in filas if f["final_pct"] is not None]
    jugados = [f for f in cerrados if f["decision"] != "MANTENER"]
    ultimo = filas[0]["fecha"] if filas else None
    primero = db.ejecutar("SELECT min(fecha) AS f FROM aciertos WHERE prospectivo=1 AND version=?", (version,), uno=True)["f"]
    excluidos = db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE plazo=? AND (prospectivo IS NULL OR prospectivo<>1 OR version IS NULL OR version<>?)", (plazo, version), uno=True)["n"]
    return {
        "plazo": plazo, "nombre": PLAZOS[plazo][0], "ruedas": PLAZOS[plazo][1], "desde": primero, "minimo": MINIMO,
        "plazos": [{"id": k, "nombre": v[0], "cerrados": n} for k, v in PLAZOS.items()
                   for n in [db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE plazo=? AND final_pct IS NOT NULL AND prospectivo=1 AND version=?", (k, version), uno=True)["n"]]],
        "abiertos": len(filas) - len(cerrados), "cerrados": len(cerrados),
        "jugados": len(jugados), "aciertos": sum(bool(_bien(f["decision"], f["final_pct"])) for f in jugados),
        "version": version, "registros_previos_excluidos": excluidos, "referencia_comprar": _grupo(jugados),
        "todos": _grupo(cerrados), "por_cartel": {d: _grupo([f for f in cerrados if f["decision"] == d]) for d in ("COMPRAR", "MANTENER", "VENDER")},
        "hoy": {"fecha": ultimo, "filas": [{k: f[k] for k in ("ticker", "nombre", "decision", "puntaje")} for f in filas if f["fecha"] == ultimo]},
        "ultimos": [{**{k: f[k] for k in ("ticker", "nombre", "fecha", "decision", "cierre", "final_pct")}, "bien": _bien(f["decision"], f["final_pct"])}
                    for f in sorted(cerrados, key=lambda f: (f["cierre"], f["fecha"]), reverse=True)[:60]]}
