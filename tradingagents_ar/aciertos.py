"""Aciertos: qué cartel salió para los mismos activos de siempre y qué hizo el precio después.

Para que sea justo:
- La lista de activos es fija y se anota TODOS los días de mercado, sin elegir: no se puede mostrar solo lo que salió bien. Lo que no se pudo
  evaluar también queda anotado, con su motivo.
- Solo se anota el cierre del mismo día, con hora y versión; jamás se reconstruyen señales anteriores.
- Lo anotado no se toca más: al vencer el plazo se completa el resultado en columnas aparte. Si la fuente corrige el precio de aquel día, vale el
  que se anotó y se avisa.
- Se mide la dirección del precio en dólares desde el cierre de referencia; no es una rentabilidad ejecutable. Lo que habría pasado siguiendo
  los carteles se simula aparte (estadistica.simular), comprando recién en la apertura siguiente y pagando costos.
- Al lado va siempre la vara: comprar siempre los mismos casos, y la bolsa.
El cartel es el mismo puntaje fijo de los análisis (agentes/puntaje.py): acá no interviene la IA ni datos de usuarios.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import logging
import math
import statistics as st

from . import db, estadistica as X

LOG = logging.getLogger(__name__)
AR = dt.timezone(dt.timedelta(hours=-3))
LISTA = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "MELI", "KO", "JPM", "AMD", "NFLX", "SPY", "QQQ", "GLD",
         "GGAL", "YPFD", "PAMP", "BMA", "VIST"]
MINIMO = 30          # con menos casos cerrados no se muestra un porcentaje
VARA = {t: ("ARGT", "ETF de acciones argentinas") for t in ("GGAL", "YPFD", "PAMP", "BMA", "VIST")}      # la bolsa del país donde está el negocio
BOLSA = ("SPY", "S&P 500")
COSTO_LADO = 0.0015  # comisión de un broker de afuera (0,10%) más media diferencia entre puntas (0,05%, supuesto)
RESULTADO = {"salida": "REAL", "ref_revisada": "REAL", "aviso": "TEXT", "total_pct": "REAL", "sp_pct": "REAL", "vara": "TEXT", "vara_pct": "REAL"}      # se completan al cerrar
ENTRADA = {"bajo": "REAL", "alto": "REAL", "clase": "TEXT", "datos": "TEXT", "huella": "TEXT"}      # se escriben al anotar y no cambian más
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
    for k, v in (RESULTADO | ENTRADA).items():
        db._agregar_columna("aciertos", k, v)
    db.ejecutar("CREATE TABLE IF NOT EXISTS aciertos_faltas (ticker TEXT, fecha TEXT, motivo TEXT, visto TEXT, version TEXT, PRIMARY KEY (ticker, fecha))")
    db.ejecutar("CREATE TABLE IF NOT EXISTS aciertos_simulacion (version TEXT, plazo TEXT, hecho TEXT, datos TEXT, PRIMARY KEY (version, plazo))")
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
    from .instrumentos import nombre_empresa, nombre_fondo
    if nombre_fondo(inst.yahoo_externo or inst.ticker):
        return nombre_fondo(inst.yahoo_externo or inst.ticker).split(", ", 1)[1]
    n = nombre_empresa(inst.ticker)
    n = n if n != inst.ticker else nombre_empresa(inst.yahoo_externo or inst.ticker)
    return n.split(" (")[0]


def cartel_de(ticker: str, fecha: str) -> dict | None:
    """Los seis carteles del día, sin IA. None si no hay precio del activo original."""
    c = evaluar(ticker, fecha)
    return c and {**{k: c[k] for k in ("simbolo", "nombre", "fecha", "precio", "clase")}, "plazos": {k: (p["decision"], p["puntaje"]) for k, p in c["plazos"].items()},
                  "rangos": {k: (p["rango"]["bajo"], p["rango"]["alto"]) for k, p in c["plazos"].items()},
                  # con qué se decidió: el valor de cada dato que entró en la cuenta
                  "datos": {k: {y["id"]: [y["valor"], y["puntos"]] for x in p["partes"] for y in x["datos"]} for k, p in c["plazos"].items()}}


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
            "plazos": cal["plazos"], "moneda": cal["moneda"], "clase": cal["clase"], "riesgo": cal.get("riesgo")}


def _mercado_abierto(ahora: dt.datetime) -> bool:
    """De 11 a 18:15 (hora argentina) de un día hábil el último precio todavía no es un cierre."""
    return ahora.weekday() < 5 and dt.time(10, 30) <= ahora.time() < dt.time(18, 15)


def huella(ticker, fecha, plazo, decision, puntaje, precio, anotado, version) -> str:
    """Un resumen de la señal tal como se anotó. Si alguien la cambiara después, dejaría de coincidir: se puede controlar con el CSV."""
    return hashlib.sha256("|".join(str(x) for x in (ticker, fecha, plazo, decision, int(puntaje), repr(float(precio)), anotado, version)).encode()).hexdigest()[:16]


def _falta(t: str, fecha: str, motivo: str):
    db._upsert("aciertos_faltas", {"ticker": t, "fecha": fecha}, {"motivo": motivo[:200], "visto": db.ahora(), "version": _version()})


def anotar(fecha: str | None = None, cartel=cartel_de) -> int:
    """Solo el cierre de hoy, efectivamente anotado hoy. Sin backfill. Lo que no se pudo evaluar queda con su motivo."""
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
            _falta(t, fecha, f"No se pudo calcular: {type(e).__name__}")
            continue
        if not c:
            _falta(t, fecha, "La fuente de precios no respondió")
            continue
        if c.get("fecha") != fecha:
            _falta(t, fecha, f"El último cierre disponible era del {c.get('fecha')}")
            continue
        try:
            precio = float(c["precio"])
        except (KeyError, ValueError, TypeError):
            precio = math.nan
        if not math.isfinite(precio) or precio <= 0:
            _falta(t, fecha, "El precio de cierre no era válido")
            continue
        for k, (dec, pts) in c["plazos"].items():
            hora = _ahora()
            if not _ventana(hora, fecha):
                break
            if k not in PLAZOS or dec not in ("COMPRAR", "MANTENER", "VENDER") or not math.isfinite(pts) or not 0 <= pts <= 100:
                continue
            cuando, r = hora.astimezone(dt.timezone.utc).isoformat(), (c.get("rangos") or {}).get(k) or (None, None)
            n += bool(db.ejecutar(
                "INSERT INTO aciertos (ticker, fecha, plazo, simbolo, nombre, decision, puntaje, precio, anotado, prospectivo, version, bajo, alto, clase, datos, huella) "
                "VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?) ON CONFLICT (ticker, fecha, plazo) DO NOTHING RETURNING ticker",
                (t, fecha, k, c["simbolo"], c["nombre"], dec, int(pts), precio, cuando, version, r[0], r[1], c.get("clase"),
                 json.dumps((c.get("datos") or {}).get(k) or {}, ensure_ascii=False), huella(t, fecha, k, dec, pts, precio, cuando, version)), uno=True))
        db.ejecutar("DELETE FROM aciertos_faltas WHERE ticker=? AND fecha=?", (t, fecha))      # se pudo en un intento posterior del mismo día
    return n


def _serie(simbolo: str, desde: str, hasta: str):
    from .datos import contexto
    return contexto._cierre(simbolo, hasta, (dt.date.fromisoformat(hasta) - dt.date.fromisoformat(desde)).days + 15)


def _dividendos(simbolo: str) -> list:
    from .dividendos import _bajar
    return (_bajar(simbolo) or {}).get("pagos") or []


def _limpia(s, fecha: str) -> dict:
    """{día: cierre} hasta esa fecha."""
    s = s.sort_index().loc[:fecha]
    s = s[~s.index.duplicated(keep="last")]
    return {x.date().isoformat(): float(v) for x, v in s.items() if math.isfinite(float(v)) and float(v) > 0}


def medir(s: dict, fecha: str, anotado: float, ruedas: int) -> tuple | None:
    """(día del resultado, precio ese día, precio del día de la señal según la fuente hoy, base de la cuenta, aviso). None si todavía no venció.
    La base es el precio anotado; solo cambia si hubo un split, porque la fuente reescribe toda la serie en otra escala."""
    dias = list(s)
    if fecha not in s:
        return None
    fin = dias.index(fecha) + ruedas
    if fin >= len(dias):
        return None
    ref, base, aviso = s[fecha], anotado, None
    if abs(ref / anotado - 1) > .1:
        base, aviso = ref, f"Hubo un cambio de escala (split): la fuente hoy muestra {ref:.2f} para ese día y habíamos anotado {anotado:.2f}. El resultado se mide en la escala nueva."
    elif abs(ref / anotado - 1) > .001:
        aviso = f"La fuente corrigió el precio de ese día a {ref:.2f}. Vale el que anotamos: {anotado:.2f}."
    return dias[fin], s[dias[fin]], ref, base, aviso


def cerrar(fecha: str | None = None, serie=_serie, dividendos=None) -> int:
    """Completa el resultado de las señales que ya cumplieron su plazo, de todas las versiones. No toca lo que se anotó."""
    from .agentes.puntaje import PLAZOS
    iniciar()
    fecha, n = fecha or hoy(), 0
    tope = {k: (dt.date.fromisoformat(fecha) - dt.timedelta(days=max(1, int(v[1] * 1.38)))).isoformat() for k, v in PLAZOS.items()}
    abiertos = [a for a in db.ejecutar("SELECT ticker, simbolo, fecha, plazo, precio FROM aciertos WHERE final_pct IS NULL AND prospectivo=1", todos=True)
                if a["plazo"] in tope and a["fecha"] <= tope[a["plazo"]]]
    if not abiertos:
        return 0
    desde, series = min(a["fecha"] for a in abiertos), {}

    def de(sim):
        if sim not in series:
            try:
                series[sim] = _limpia(serie(sim, desde, fecha), fecha)
            except Exception as e:  # noqa: BLE001
                LOG.warning("aciertos: %s: %s", sim, e)
                series[sim] = {}
        return series[sim]

    def pct(sim, a, b):
        s = de(sim)
        return round((s[b] / s[a] - 1) * 100, 4) if a in s and b in s else None
    if dividendos is None:
        dividendos = _dividendos if serie is _serie else (lambda sim: [])
    for a in abiertos:
        r = medir(de(a["simbolo"]), a["fecha"], float(a["precio"]), PLAZOS[a["plazo"]][1])
        if not r:
            continue
        dia_fin, salida, ref, base, aviso = r
        try:
            div = sum(v for f, v in dividendos(a["simbolo"]) if a["fecha"] < f <= dia_fin)
        except Exception:  # noqa: BLE001
            div = None
        v = VARA.get(a["ticker"], BOLSA)
        cambio = db.ejecutar(
            "UPDATE aciertos SET cierre=?, final_pct=?, salida=?, ref_revisada=?, aviso=?, total_pct=?, sp_pct=?, vara=?, vara_pct=? "
            "WHERE ticker=? AND fecha=? AND plazo=? AND final_pct IS NULL AND prospectivo=1 RETURNING ticker",
            (dia_fin, round((salida / base - 1) * 100, 4), salida, ref, aviso, None if div is None else round(((salida + div) / base - 1) * 100, 4),
             pct(BOLSA[0], a["fecha"], dia_fin), v[0], pct(v[0], a["fecha"], dia_fin), a["ticker"], a["fecha"], a["plazo"]), uno=True)
        n += bool(cambio)
    return n


def _precios(simbolo: str, desde: str, hasta: str):
    from .datos import mercado
    return mercado.precios_usd(simbolo, hasta, (dt.date.fromisoformat(hasta) - dt.date.fromisoformat(desde)).days + 15)


def simular(fecha: str | None = None, precios=_precios, dividendos=_dividendos) -> int:
    """Qué habría pasado siguiendo los carteles de cada plazo con una regla fija (ver estadistica.simular). Se guarda; la página solo lo lee."""
    import pandas as pd
    iniciar()
    fecha, version, n = fecha or hoy(), _version(), 0
    filas = db.ejecutar("SELECT ticker, simbolo, fecha, plazo, decision FROM aciertos WHERE prospectivo=1 AND version=? AND fecha<?", (version, fecha), todos=True)
    if not filas:
        return 0
    desde, sim = min(f["fecha"] for f in filas), {f["ticker"]: f["simbolo"] for f in filas}
    P, D = {}, {}
    for t, s in {**sim, "_bolsa": BOLSA[0]}.items():
        try:
            df = precios(s, desde, fecha)
        except Exception as e:  # noqa: BLE001
            LOG.warning("aciertos: simulación: %s: %s", s, e)
            continue
        if df is None or df.empty:
            continue
        P[t] = df[df.index >= pd.Timestamp(desde)]
        try:
            D[t] = pd.Series({pd.Timestamp(f): v for f, v in dividendos(s) if f > desde}, dtype=float)
        except Exception:  # noqa: BLE001
            D[t] = pd.Series(dtype=float)
    if "_bolsa" not in P or len(P) < 2:
        return 0
    dias = P["_bolsa"].index
    dias = dias[dias <= pd.Timestamp(fecha)]
    abre, cierra = (pd.DataFrame({t: x[c].reindex(dias) for t, x in P.items()}) for c in ("Open", "Close"))
    div = pd.DataFrame({t: x.reindex(dias) for t, x in D.items()})
    act = [t for t in LISTA if t in P]
    f = pd.DataFrame(filas)
    for k, g in f.groupby("plazo"):
        sen = g.pivot(index="fecha", columns="ticker", values="decision").reindex(columns=LISTA)
        sen.index = pd.to_datetime(sen.index)
        if not (dias > sen.index[0]).any():
            continue
        con, sin = X.simular(sen, abre[act], cierra[act], COSTO_LADO, div.reindex(columns=act)), X.simular(sen, abre[act], cierra[act], COSTO_LADO)
        igual = X.comprar_y_mantener(abre[act], cierra[act], sen.index[0], COSTO_LADO, div.reindex(columns=act))
        bolsa = X.comprar_y_mantener(abre[["_bolsa"]], cierra[["_bolsa"]], sen.index[0], COSTO_LADO, div.reindex(columns=["_bolsa"]))
        eq = con["neto"]
        paso = max(1, len(eq) // 250)
        db._upsert("aciertos_simulacion", {"version": version, "plazo": k}, {"hecho": db.ahora(), "datos": json.dumps({
            "desde": sen.index[0].date().isoformat(), "hasta": eq.index[-1].date().isoformat(), "carteles": X.metricas(eq), "bruto": X.metricas(con["bruto"]),
            "sin_dividendos": X.metricas(sin["neto"]), "comprar_todo": X.metricas(igual), "bolsa": X.metricas(bolsa), "exposicion": round(con["exposicion"] * 100, 1),
            "rotacion_anual": round(con["rotacion_anual"], 2), "operaciones": con["operaciones"], "sin_precio": [t for t in LISTA if t not in P],
            "curva": {"fechas": [d.date().isoformat() for d in eq.index[::paso]], **{n_: [round((float(v) - 1) * 100, 2) for v in s_.iloc[::paso]]
                      for n_, s_ in (("carteles", eq), ("comprar_todo", igual), ("bolsa", bolsa))}}})})
        n += 1
    return n


def tarea() -> str:
    """Solo registra durante la ventana de cierre; reintenta faltantes sin inventarlos."""
    from .datos import ruedas
    iniciar()
    ahora = _ahora()
    fecha = ahora.date().isoformat()
    if not _ventana(ahora, fecha) or not ruedas.abre(ahora.date()):
        return "no toca"
    n = anotar(fecha)
    c = cerrar(fecha)
    if n or c or not db.ejecutar("SELECT 1 AS x FROM aciertos_simulacion WHERE version=? AND hecho>=?", (_version(), ahora.replace(hour=0, minute=0, second=0).astimezone(dt.timezone.utc).isoformat()), uno=True):
        try:
            simular(fecha)
        except Exception:  # noqa: BLE001
            LOG.exception("aciertos: simulación")
    return f"{n} anotados, {c} cerrados" if n or c else "ya estaba"


# ------------------------------------------------------------------ lo que se muestra

def _bien(d: str, r: float) -> bool | None:
    return None if d == "MANTENER" else r > 0 if d == "COMPRAR" else r < 0


def _grupo(filas: list) -> dict:
    n = len(filas)
    return {"n": n, "subieron": sum(f["final_pct"] > 0 for f in filas), "promedio": round(sum(f["final_pct"] for f in filas) / n, 2) if n else None}


def _r(x):
    return round(x, 2) if x is not None else None


def cobertura(version: str, hasta: dt.date | None = None) -> dict:
    """De todo lo que había que anotar, cuánto se anotó. Un día sin ningún registro también cuenta como falta."""
    from .datos import ruedas
    pri = db.ejecutar("SELECT min(fecha) AS f FROM aciertos WHERE prospectivo=1 AND version=?", (version,), uno=True)["f"]
    if not pri:
        return {"previstos": 0, "anotados": 0, "faltas": []}
    ult = db.ejecutar("SELECT max(fecha) AS f FROM aciertos WHERE prospectivo=1 AND version=?", (version,), uno=True)["f"]
    if version == _version():                  # el día de hoy recién cuenta cuando se cerró la ventana
        ult = max(ult, ((hasta or _ahora().date()) - dt.timedelta(days=1)).isoformat())
    dias = [d.isoformat() for d in ruedas.entre(dt.date.fromisoformat(pri), dt.date.fromisoformat(ult))]
    hay = {(r["ticker"], r["fecha"]) for r in db.ejecutar("SELECT DISTINCT ticker, fecha FROM aciertos WHERE prospectivo=1 AND version=?", (version,), todos=True)}
    por = {(r["ticker"], r["fecha"]): r["motivo"] for r in db.ejecutar("SELECT ticker, fecha, motivo FROM aciertos_faltas WHERE fecha>=? AND fecha<=?", (pri, ult), todos=True)}
    con = {f for _, f in hay}
    faltas = []
    for d in dias:
        fs = [t for t in LISTA if (t, d) not in hay]
        if d not in con and not any((t, d) in por for t in fs):
            faltas.append({"fecha": d, "ticker": "Todos", "motivo": "Ese día no se anotó nada: el registro no corrió"})
        else:
            faltas += [{"fecha": d, "ticker": t, "motivo": por.get((t, d), "No quedó anotado el motivo")} for t in fs]
    return {"previstos": len(dias) * len(LISTA), "anotados": sum(d in dias and t in LISTA for t, d in hay), "ruedas": len(dias), "faltas": faltas[::-1][:60]}


CAMPOS = "ticker, nombre, simbolo, fecha, plazo, decision, puntaje, precio, anotado, version, bajo, alto, cierre, final_pct, total_pct, salida, ref_revisada, aviso, sp_pct, vara, vara_pct, huella, clase"
CAJAS = (-20, -10, -5, -2, 0, 2, 5, 10, 20)


def _histograma(xs: list) -> list:
    b = [-math.inf, *CAJAS, math.inf]
    nombre = lambda lo, hi: f"menos de {lo_(hi)}%" if lo == -math.inf else f"más de {lo_(lo)}%" if hi == math.inf else f"{lo_(lo)} a {lo_(hi)}%"  # noqa: E731
    lo_ = lambda v: f"{v:+d}" if v else "0"  # noqa: E731
    return [{"caja": nombre(b[i], b[i + 1]), "n": sum(b[i] < x <= b[i + 1] for x in xs)} for i in range(len(b) - 1)]


def _evolucion(jugados: list) -> list:
    """Aciertos acumulados por día de vencimiento, y los de comprar siempre los mismos casos."""
    out, n, b, s = [], 0, 0, 0
    por: dict = {}
    for f in jugados:
        por.setdefault(f["cierre"], []).append(f)
    for d in sorted(por):
        for f in por[d]:
            n, b, s = n + 1, b + bool(_bien(f["decision"], f["final_pct"])), s + (f["final_pct"] > 0)
        if n >= 10:                       # antes el porcentaje salta tanto que no dice nada
            out.append({"fecha": d, "n": n, "aciertos": round(b / n * 100, 1), "comprar": round(s / n * 100, 1)})
    return out[:: max(1, len(out) // 200)]


def resumen(plazo: str = "1s", ticker: str | None = None, version: str | None = None) -> dict:
    from .agentes.puntaje import PLAZOS
    iniciar()
    if plazo not in PLAZOS:
        plazo = "1s"
    actual = _version()
    versiones = [r["version"] for r in db.ejecutar("SELECT version, max(fecha) AS u FROM aciertos WHERE prospectivo=1 AND version IS NOT NULL GROUP BY version ORDER BY u DESC", todos=True)]
    version = version if version in versiones else actual
    ticker = ticker if ticker in LISTA else None
    todas = db.ejecutar(f"SELECT {CAMPOS} FROM aciertos WHERE plazo=? AND prospectivo=1 AND version=? ORDER BY fecha DESC, ticker", (plazo, version), todos=True)
    for f in todas:
        f["nombre"] = "Pampa Energía" if f["nombre"] == "PAM" else (f["nombre"] or f["ticker"]).split(" (")[0]     # los primeros se anotaron con el nombre viejo
    filas = [f for f in todas if not ticker or f["ticker"] == ticker]
    cerrados = [f for f in filas if f["final_pct"] is not None]
    jugados = [f for f in cerrados if f["decision"] != "MANTENER"]
    ultimo = filas[0]["fecha"] if filas else None
    primero = db.ejecutar("SELECT min(fecha) AS f FROM aciertos WHERE prospectivo=1 AND version=?", (version,), uno=True)["f"]
    excluidos = db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE plazo=? AND (prospectivo IS NULL OR prospectivo<>1 OR version IS NULL OR version<>?)", (plazo, version), uno=True)["n"]
    bien = [bool(_bien(f["decision"], f["final_pct"])) for f in jugados]
    ok, mal = [abs(f["final_pct"]) for f, b in zip(jugados, bien) if b], [abs(f["final_pct"]) for f, b in zip(jugados, bien) if not b]
    ruedas = PLAZOS[plazo][1]
    fechas = {f["fecha"] for f in jugados}
    alcanza = len(jugados) >= MINIMO
    rangos = [f for f in cerrados if f["bajo"] and f["alto"] and f["salida"] and not (f["aviso"] or "").startswith("Hubo un cambio")]
    con_vara = [f for f in cerrados if f["vara_pct"] is not None]
    try:
        sim = db.ejecutar("SELECT hecho, datos FROM aciertos_simulacion WHERE version=? AND plazo=?", (version, plazo), uno=True)
        sim = {**json.loads(sim["datos"]), "hecho": sim["hecho"]} if sim and not ticker else None
    except Exception:  # noqa: BLE001
        sim = None
    return {
        "plazo": plazo, "nombre": PLAZOS[plazo][0], "ruedas": ruedas, "desde": primero, "minimo": MINIMO,
        "plazos": [{"id": k, "nombre": v[0], "cerrados": n} for k, v in PLAZOS.items()
                   for n in [db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE plazo=? AND final_pct IS NOT NULL AND prospectivo=1 AND version=?", (k, version), uno=True)["n"]]],
        "abiertos": len(filas) - len(cerrados), "cerrados": len(cerrados),
        "jugados": len(jugados), "aciertos": sum(bien), "errores": len(jugados) - sum(bien),
        "version": version, "version_actual": actual, "versiones": versiones, "lista": LISTA, "ticker": ticker,
        "registros_previos_excluidos": excluidos, "referencia_comprar": _grupo(jugados),
        "todos": _grupo(cerrados), "por_cartel": {d: _grupo([f for f in cerrados if f["decision"] == d]) for d in ("COMPRAR", "MANTENER", "VENDER")},
        "frecuencia": {d: sum(f["decision"] == d for f in filas) for d in ("COMPRAR", "MANTENER", "VENDER")},
        "cobertura": cobertura(version),
        # hace falta una muestra: antes de MINIMO no se publican promedios que parezcan un resultado
        "movimientos": {"media": _r(st.mean(abs(f["final_pct"]) for f in cerrados)), "mediana": _r(st.median(abs(f["final_pct"]) for f in cerrados)),
                        "acertadas": _r(st.mean(ok)) if ok else None, "falladas": _r(st.mean(mal)) if mal else None} if len(cerrados) >= MINIMO else None,
        "histograma": _histograma([f["final_pct"] for f in cerrados]) if len(cerrados) >= MINIMO else None,
        "intervalo": X.intervalo([f["fecha"] for f in jugados], bien, [f["final_pct"] > 0 for f in jugados], ruedas) if alcanza else None,
        "muestra": {"fechas": len(fechas), "independientes": X.bloques(len(fechas), ruedas), "necesarias": X.BLOQUES_MINIMOS, "ruedas_necesarias": X.BLOQUES_MINIMOS * ruedas},
        "evolucion": _evolucion(jugados) if alcanza else None,
        "vara": {"n": len(con_vara), "activo": _r(st.mean(f["final_pct"] for f in con_vara)), "vara": _r(st.mean(f["vara_pct"] for f in con_vara)),
                 "sp": _r(st.mean(f["sp_pct"] for f in con_vara if f["sp_pct"] is not None)) if any(f["sp_pct"] is not None for f in con_vara) else None} if len(con_vara) >= MINIMO else None,
        "rangos": {"n": len(rangos), "adentro": sum(f["bajo"] <= f["salida"] <= f["alto"] for f in rangos), "esperado": 90} if len(rangos) >= MINIMO else None,
        "por_activo": [{"ticker": t, "nombre": g[0]["nombre"], "senales": len(g), "cerradas": len(c), "jugadas": len(j), "aciertos": sum(bool(_bien(f["decision"], f["final_pct"])) for f in j),
                        "subio": sum(f["final_pct"] > 0 for f in j)} for t in LISTA if (g := [f for f in todas if f["ticker"] == t])
                       for c in [[f for f in g if f["final_pct"] is not None]] for j in [[f for f in c if f["decision"] != "MANTENER"]]],
        "simulacion": sim,
        "hoy": {"fecha": ultimo, "filas": [{k: f[k] for k in ("ticker", "nombre", "decision", "puntaje")} for f in filas if f["fecha"] == ultimo]},
        "historial": [{**{k: f[k] for k in ("ticker", "nombre", "fecha", "decision", "puntaje", "precio", "cierre", "final_pct", "vara_pct", "aviso", "version")},
                       "bien": _bien(f["decision"], f["final_pct"]) if f["final_pct"] is not None else None} for f in filas[:300]],
        "ultimos": [{**{k: f[k] for k in ("ticker", "nombre", "fecha", "decision", "cierre", "final_pct")}, "bien": _bien(f["decision"], f["final_pct"])}
                    for f in sorted(cerrados, key=lambda f: (f["cierre"], f["fecha"]), reverse=True)[:60]]}


COLUMNAS = {"ticker": "activo", "simbolo": "simbolo", "fecha": "fecha_senal", "anotado": "anotado_utc", "version": "version", "plazo": "plazo", "decision": "cartel", "puntaje": "puntaje",
            "precio": "precio_anotado_usd", "bajo": "rango_bajo", "alto": "rango_alto", "cierre": "fecha_resultado", "salida": "precio_resultado_usd", "final_pct": "variacion_pct",
            "total_pct": "variacion_con_dividendos_pct", "vara": "referencia", "vara_pct": "referencia_pct", "sp_pct": "sp500_pct", "ref_revisada": "precio_de_aquel_dia_segun_la_fuente_al_cerrar",
            "aviso": "aviso", "huella": "huella"}


def en_csv(plazo: str | None = None, ticker: str | None = None, version: str | None = None) -> str:
    """El registro completo, para que cualquiera rehaga las cuentas. No tiene datos de usuarios: nunca los tuvo."""
    iniciar()
    donde, par = ["prospectivo=1"], []
    for c, v in (("plazo", plazo), ("ticker", ticker), ("version", version)):
        if v:
            donde.append(f"{c}=?")
            par.append(v)
    filas = db.ejecutar(f"SELECT {CAMPOS} FROM aciertos WHERE {' AND '.join(donde)} ORDER BY fecha, ticker, plazo", tuple(par), todos=True)
    b = io.StringIO()
    w = csv.writer(b)
    w.writerow([*COLUMNAS.values(), "estado", "acerto"])
    for f in filas:
        r = f["final_pct"]
        bien = _bien(f["decision"], r) if r is not None else None
        w.writerow([f[k] for k in COLUMNAS] + ["evaluado" if r is not None else "pendiente", "" if bien is None else "si" if bien else "no"])
    return b.getvalue()
