"""Aciertos: qué cartel salió para los mismos activos de siempre y qué hizo el precio después.

Para que sea justo:
- La lista de activos es fija y se anota TODOS los días de mercado, sin elegir: no se puede mostrar solo lo que salió bien. Lo que no se pudo
  evaluar también queda anotado, con su motivo.
- Solo se anota el cierre del mismo día, con hora y versión; jamás se reconstruyen señales anteriores.
- El precio de referencia (el cierre con el que se calculó) no es un precio al que se pudiera operar: la señal sale después. El resultado se
  mide desde la primera apertura posterior a la señal hasta el cierre de la última rueda del plazo.
- Lo anotado no se toca más: la apertura y el resultado se completan en columnas aparte. Si la fuente cambia un precio viejo, solo se convierte
  de escala con un split que confirme otra fuente (datos/eventos.py). Si no, queda como no evaluable.
- Se mide la dirección del precio en dólares; no es una rentabilidad ejecutable. Lo que habría pasado siguiendo los carteles se simula aparte
  (estadistica.simular), pagando costos.
- Al lado va siempre la vara: comprar siempre los mismos casos, y la bolsa, en las mismas fechas.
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
D = "DOUBLE PRECISION"       # en Postgres REAL guarda 7 cifras: un precio leído de vuelta no era igual al anotado
METODO = "m2"        # cómo se mide el resultado. m1: desde el cierre de referencia. m2: desde la primera apertura posterior a la señal
RESULTADO = {"salida": D, "ref_revisada": D, "aviso": "TEXT", "total_pct": D, "sp_pct": D, "vara": "TEXT", "vara_pct": D,      # se completan al cerrar
             "entrada_fecha": "TEXT", "entrada": D, "entrada_vista": "TEXT", "ref_pct": D, "escala": D, "traba": "TEXT"}
ENTRADA = {"bajo": D, "alto": D, "clase": "TEXT", "datos": "TEXT", "huella": "TEXT", "metodo": "TEXT"}      # se escriben al anotar y no cambian más
_LISTO = False


def iniciar():
    global _LISTO
    if _LISTO:
        return
    db.ejecutar("""CREATE TABLE IF NOT EXISTS aciertos (
        ticker TEXT, fecha TEXT, plazo TEXT, simbolo TEXT, nombre TEXT, decision TEXT, puntaje INTEGER, precio DOUBLE PRECISION,
        cierre TEXT, final_pct DOUBLE PRECISION, anotado TEXT, prospectivo INTEGER DEFAULT 0, version TEXT,
        PRIMARY KEY (ticker, fecha, plazo))""")
    db._agregar_columna("aciertos", "prospectivo", "INTEGER DEFAULT 0")
    db._agregar_columna("aciertos", "version", "TEXT")
    for k, v in (RESULTADO | ENTRADA).items():
        db._agregar_columna("aciertos", k, v)
    if db.ES_PG:                         # tablas creadas antes con REAL
        for k in ("precio", "final_pct", "salida", "ref_revisada", "total_pct", "sp_pct", "vara_pct", "bajo", "alto"):
            db.ejecutar(f"ALTER TABLE aciertos ALTER COLUMN {k} TYPE DOUBLE PRECISION")
    db.ejecutar("CREATE TABLE IF NOT EXISTS aciertos_ausencias (ticker TEXT, fecha TEXT, plazo TEXT, version TEXT, motivo TEXT, visto TEXT, PRIMARY KEY (ticker, fecha, plazo, version))")
    db.ejecutar("CREATE TABLE IF NOT EXISTS aciertos_activa (version TEXT, desde TEXT, hasta TEXT, universo TEXT, PRIMARY KEY (version, desde))")
    db.ejecutar("CREATE TABLE IF NOT EXISTS aciertos_simulacion (version TEXT, plazo TEXT, hecho TEXT, datos TEXT, PRIMARY KEY (version, plazo))")
    _LISTO = True


def _ahora() -> dt.datetime:
    return dt.datetime.now(AR)


def hoy() -> str:
    return _ahora().date().isoformat()


def _version() -> str:
    """La del puntaje y la de la forma de medir: si cambia cualquiera de las dos, el registro empieza de nuevo y no se mezcla."""
    from .agentes.puntaje import VERSION
    return f"{VERSION}.{METODO}"


def activar() -> bool:
    """Deja asentado desde cuándo corre esta versión y con qué lista. Desde ahí, todo lo que no se anote cuenta como falta."""
    iniciar()
    v, ahora = _version(), _ahora().astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    ab = db.ejecutar("SELECT version, universo FROM aciertos_activa WHERE hasta IS NULL", todos=True)
    if len(ab) == 1 and ab[0]["version"] == v and json.loads(ab[0]["universo"]) == LISTA:
        return False
    db.ejecutar("UPDATE aciertos_activa SET hasta=? WHERE hasta IS NULL", (ahora,))
    db.ejecutar("INSERT INTO aciertos_activa (version, desde, hasta, universo) VALUES (?,?,NULL,?) ON CONFLICT (version, desde) DO UPDATE SET hasta=NULL", (v, ahora, json.dumps(LISTA)))
    return True


def _ventana(ahora: dt.datetime, fecha: str) -> bool:
    return (ahora.date().isoformat() == fecha and ahora.weekday() < 5
            and ahora.time() >= dt.time(19, 30))


def resolver_simbolo(ticker: str) -> str:
    from .instrumentos import resolver_analisis
    i = resolver_analisis(ticker)
    return (i.yahoo_externo or i.ticker).upper()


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


def foto(serie, simbolo: str, moneda: str, leido: str | None = None) -> dict:
    """El precio, la fecha y la serie con los que se hizo la cuenta. Lo que se publica sale de acá: nunca se vuelve a bajar el precio."""
    c = serie["Close"].dropna()
    return {"simbolo": simbolo, "precio": float(c.iloc[-1]), "moneda": moneda, "dato_del": c.index[-1].date().isoformat(), "leido": leido or db.ahora(),
            "serie": [[x.date().isoformat(), round(float(v), 6)] for x, v in c.tail(260).items()]}


def evaluar(ticker: str, fecha: str) -> dict | None:
    """El puntaje completo del día, con sus motivos en simple. Sin IA."""
    from .agentes import evaluacion
    from .datos import mercado
    from .instrumentos import resolver_analisis
    inst = resolver_analisis(ticker)
    serie, simbolo, _ = mercado.senales_de(inst, fecha)
    if serie.empty:
        return None
    leido = db.ahora()
    cal = evaluacion.calcular(inst, {"original": {"df": serie, "simbolo": simbolo, "nombre": inst.nombre_busqueda},
                                     "df": mercado.precios(inst.yahoo_local, fecha, 400)}, fecha)
    f = foto(serie, simbolo, cal["moneda"], leido)
    return {"simbolo": simbolo, "nombre": nombre_corto(inst), "fecha": f["dato_del"], "precio": f["precio"], "foto": f,
            "plazos": cal["plazos"], "moneda": cal["moneda"], "clase": cal["clase"], "riesgo": cal.get("riesgo")}


def _mercado_abierto(ahora: dt.datetime) -> bool:
    """De 11 a 18:15 (hora argentina) de un día hábil el último precio todavía no es un cierre."""
    return ahora.weekday() < 5 and dt.time(10, 30) <= ahora.time() < dt.time(18, 15)


FIRMA = ("metodo", "version", "ticker", "simbolo", "nombre", "clase", "fecha", "anotado", "plazo", "decision", "puntaje", "precio", "bajo", "alto", "datos")


def huella(fila: dict) -> str:
    """Resumen de TODO lo que define la señal: qué activo, cuándo, con qué precio, qué rango, qué datos y cuántos puntos dio cada uno. Si alguien
    cambiara algo después, dejaría de coincidir. Se rehace con el CSV: JSON con las claves de FIRMA ordenadas, sin espacios, y SHA-256."""
    x = {k: fila.get(k) for k in FIRMA}
    x.update({k: None if x[k] is None else repr(float(x[k])) for k in ("precio", "bajo", "alto")}, puntaje=int(x["puntaje"]))
    return "h2:" + hashlib.sha256(json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _falta(t: str, fecha: str, motivo: str, plazos=None):
    from .agentes.puntaje import PLAZOS
    for k in plazos or PLAZOS:
        db._upsert("aciertos_ausencias", {"ticker": t, "fecha": fecha, "plazo": k, "version": _version()}, {"motivo": motivo[:200], "visto": db.ahora()})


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
                _falta(t, fecha, "El puntaje de ese plazo no era válido", [k] if k in PLAZOS else [])
                continue
            cuando, r = hora.astimezone(dt.timezone.utc).isoformat(), (c.get("rangos") or {}).get(k) or (None, None)
            fila = {"metodo": METODO, "version": version, "ticker": t, "simbolo": c["simbolo"], "nombre": c["nombre"], "clase": c.get("clase"), "fecha": fecha, "anotado": cuando, "plazo": k, "decision": dec,
                    "puntaje": int(pts), "precio": precio, "bajo": r[0], "alto": r[1], "datos": json.dumps((c.get("datos") or {}).get(k) or {}, ensure_ascii=False, sort_keys=True)}
            campos = {**fila, "huella": huella(fila), "prospectivo": 1}
            n += bool(db.ejecutar(f"INSERT INTO aciertos ({', '.join(campos)}) VALUES ({','.join('?' * len(campos))}) ON CONFLICT (ticker, fecha, plazo) DO NOTHING RETURNING ticker", tuple(campos.values()), uno=True))
            db.ejecutar("DELETE FROM aciertos_ausencias WHERE ticker=? AND fecha=? AND plazo=? AND version=?", (t, fecha, k, version))      # se pudo en un intento posterior del mismo día
        faltan = [k for k in PLAZOS if k not in c["plazos"]]
        if faltan:
            _falta(t, fecha, "Ese plazo no se pudo calcular", faltan)
    return n


def _serie(simbolo: str, desde: str, hasta: str):
    """Aperturas y cierres en dólares."""
    from .datos import mercado
    return mercado.precios_usd(simbolo, hasta, (dt.date.fromisoformat(hasta) - dt.date.fromisoformat(desde)).days + 15)


def _dividendos(simbolo: str) -> dict | None:
    """{pagos, hasta} o None si no se pudieron traer. «No se sabe» no es cero."""
    from .dividendos import _bajar
    return _bajar(simbolo)


def _limpia(df, fecha: str, ahora: dt.datetime | None = None) -> dict:
    """{día: (apertura o None, cierre o None)} hasta esa fecha. En una rueda que todavía no terminó lo último que muestra la fuente no es un cierre:
    queda la apertura y el cierre va vacío."""
    from .datos import ruedas
    if df is None or not len(df):
        return {}
    df = df.sort_index().loc[:fecha]
    df = df[~df.index.duplicated(keep="last")]
    bien = lambda v: float(v) if v == v and math.isfinite(float(v)) and float(v) > 0 else None  # noqa: E731
    ahora = ahora or _ahora()
    viva = ahora.astimezone(dt.timezone.utc).date()
    out = {}
    for x, a, c in zip(df.index, df["Open"], df["Close"]):
        d = x.date()
        c = None if abs((d - viva).days) <= 1 and ruedas.abre(d) and not ruedas.cerrada(d, ahora) and ahora.date() >= d else bien(c)
        if c or bien(a):
            out[d.isoformat()] = (bien(a), c)
    return out


def dividendos_entre(d: dict | None, desde: str, hasta: str) -> float | None:
    """Lo que cobró quien compró en la apertura de `desde` y la tuvo hasta el cierre de `hasta`. None si no se conoce todo el tramo."""
    if not d or (d.get("hasta") or "") < hasta:
        return None
    return sum(v for f, v in d["pagos"] if desde < f <= hasta)      # el día del corte ya cotiza sin el dividendo: comprando ese día no se cobra


def primera_rueda(momento: str) -> str:
    from .datos import ruedas
    return ruedas.proxima_apertura(dt.datetime.fromisoformat(momento)).isoformat()


def vence(entrada: str, ruedas_: int) -> str:
    """El día en que vence un plazo, contado con el calendario oficial de Nueva York. A un día: se compra en la apertura y se mira el cierre de esa rueda.
    No depende de qué días trae la fuente: si falta una cotización, la fecha no se corre."""
    from .datos import ruedas
    d, n = dt.date.fromisoformat(entrada), ruedas_ - 1
    while n > 0:
        d += dt.timedelta(days=1)
        n -= ruedas.abre(d)
    return d.isoformat()


def medir(s: dict, a: dict, ruedas: int, hoy_: str, buscar=None, simbolo: str = "", div=None) -> dict | None:
    """El resultado de una señal, o None si todavía no venció. `a`: fecha y precio de referencia, entrada_fecha y entrada, tal como se anotaron. Si la
    referencia se leyó con la rueda abierta, `control` y `control_fecha` son el último cierre oficial de esa misma lectura: la escala se comprueba
    cierre contra cierre, porque lo que se movió el precio hasta el final del día no es una revisión ni un split. Si algo no se puede comprobar vuelve {"traba": motivo} y no se inventa un número."""
    from .datos import eventos
    fin = vence(a["entrada_fecha"], ruedas)
    if fin > hoy_:
        return None
    if not (s.get(fin) or (None, None))[1]:
        if fin == hoy_ and (s.get(fin) or (None,))[0]:
            return None                                              # la rueda del vencimiento está abierta: todavía no hay cierre
        return {"traba": f"Falta el cierre del {fin[8:10]}/{fin[5:7]}/{fin[:4]} en la fuente."}
    intra = "control" in a
    f_ref, p_ref = (a["control_fecha"], a["control"]) if intra else (a["fecha"], a["precio"])
    if not f_ref or not p_ref:
        return {"traba": "La referencia se leyó con el mercado abierto y no quedó guardado ningún cierre anterior: no se puede comprobar la escala."}
    ap, ref = (s.get(a["entrada_fecha"]) or (None, None))[0], (s.get(f_ref) or (None, None))[1]
    if not ap or not ref:
        return {"traba": "La fuente ya no muestra el precio de referencia o el de la apertura: no se puede comprobar la escala."}
    ke, m1 = eventos.escala(simbolo, a["entrada_fecha"], hoy_, a["entrada"], ap, buscar)
    kr, m2 = eventos.escala(simbolo, f_ref, hoy_, p_ref, ref, buscar)
    if not ke or not kr:
        return {"traba": m1 if not ke else m2, "ref_revisada": ref}
    base, salida = a["entrada"] / ke, s[fin][1]
    dv = dividendos_entre(div, a["entrada_fecha"], fin)
    return {"cierre": fin, "salida": salida, "final_pct": round((salida / base - 1) * 100, 4), "ref_pct": round((salida / (a["precio"] / kr) - 1) * 100, 4), "ref_revisada": None if intra else ref, "escala": kr,
            "aviso": m2 or m1 or None, "total_pct": None if dv is None else round(((salida + dv) / base - 1) * 100, 4), "traba": None}


def vara_entre(s: dict, desde: str, hasta: str) -> float | None:
    """Lo mismo para la referencia: apertura del mismo día, cierre del mismo día."""
    a, b = (s.get(desde) or (None, None))[0], (s.get(hasta) or (None, None))[1]
    return round((b / a - 1) * 100, 4) if a and b else None


class Bajador:
    """Cada serie se baja una vez por pasada. Lo que falla queda vacío y se reintenta en la próxima."""
    def __init__(self, serie, desde: str, hasta: str):
        self.serie, self.desde, self.hasta, self.s = serie, desde, hasta, {}

    def __call__(self, sim: str) -> dict:
        if sim not in self.s:
            try:
                self.s[sim] = _limpia(self.serie(sim, self.desde, self.hasta), self.hasta)
            except Exception as e:  # noqa: BLE001
                LOG.warning("aciertos: %s: %s", sim, e)
                self.s[sim] = {}
        return self.s[sim]


def abrir(fecha: str | None = None, serie=_serie) -> int:
    """Anota la primera apertura posterior a cada señal, el mismo día en que ocurre: el precio al que se pudo operar de verdad."""
    iniciar()
    fecha, n = fecha or hoy(), 0
    filas = [f for f in db.ejecutar("SELECT DISTINCT simbolo, anotado, ticker, fecha FROM aciertos WHERE entrada IS NULL AND final_pct IS NULL AND prospectivo=1 AND metodo=?", (METODO,), todos=True)
             if primera_rueda(f["anotado"]) <= fecha]
    if not filas:
        return 0
    de = Bajador(serie, min(f["fecha"] for f in filas), fecha)
    for f in filas:
        d = primera_rueda(f["anotado"])
        ap = (de(f["simbolo"]).get(d) or (None, None))[0]
        if not ap:
            if d < fecha:
                db.ejecutar("UPDATE aciertos SET traba=? WHERE ticker=? AND fecha=? AND entrada IS NULL AND prospectivo=1", (f"Falta la apertura del {d[8:10]}/{d[5:7]}/{d[:4]} en la fuente.", f["ticker"], f["fecha"]))
            continue
        n += len(db.ejecutar("UPDATE aciertos SET entrada_fecha=?, entrada=?, entrada_vista=?, traba=NULL WHERE ticker=? AND fecha=? AND anotado=? AND entrada IS NULL AND prospectivo=1 RETURNING ticker",
                             (d, ap, db.ahora(), f["ticker"], f["fecha"], f["anotado"]), todos=True))
    return n


def cerrar(fecha: str | None = None, serie=_serie, dividendos=None, splits=None) -> int:
    """Completa el resultado de las señales que ya cumplieron su plazo, de todas las versiones. No toca lo que se anotó."""
    from .agentes.puntaje import PLAZOS
    iniciar()
    fecha, n = fecha or hoy(), 0
    completar_referencias(fecha, serie)
    tope = {k: (dt.date.fromisoformat(fecha) - dt.timedelta(days=v[1] - 1)).isoformat() for k, v in PLAZOS.items()}
    abiertos = [a for a in db.ejecutar("SELECT ticker, simbolo, fecha, plazo, precio, entrada_fecha, entrada, traba FROM aciertos WHERE final_pct IS NULL AND entrada IS NOT NULL AND prospectivo=1", todos=True)
                if a["plazo"] in tope and a["entrada_fecha"] <= tope[a["plazo"]]]
    if not abiertos:
        return 0
    de = Bajador(serie, min(a["fecha"] for a in abiertos), fecha)
    dividendos = dividendos or (_dividendos if serie is _serie else lambda sim: None)
    pagos = {}
    for a in abiertos:
        sim = a["simbolo"]
        if not de(sim):
            continue
        if sim not in pagos:
            try:
                pagos[sim] = dividendos(sim)
            except Exception:  # noqa: BLE001
                pagos[sim] = None
        r = medir(de(sim), a, PLAZOS[a["plazo"]][1], fecha, splits, sim, pagos[sim])
        if not r:
            continue
        if not r["traba"]:
            v = VARA.get(a["ticker"], BOLSA)
            r.update(sp_pct=vara_entre(de(BOLSA[0]), a["entrada_fecha"], r["cierre"]), vara=v[0], vara_pct=vara_entre(de(v[0]), a["entrada_fecha"], r["cierre"]))
        elif r["traba"] == a["traba"]:
            continue
        hecho = db.ejecutar(f"UPDATE aciertos SET {', '.join(k + '=?' for k in r)} WHERE ticker=? AND fecha=? AND plazo=? AND final_pct IS NULL AND prospectivo=1 RETURNING ticker",
                            (*r.values(), a["ticker"], a["fecha"], a["plazo"]), uno=True)
        n += bool(hecho and not r["traba"])
    return n


def completar_referencias(fecha: str, serie=_serie) -> int:
    """El resultado de un activo no espera a su referencia. Si ese día faltó el precio del índice, se completa cuando aparece, con las mismas fechas."""
    filas = db.ejecutar("SELECT ticker, fecha, plazo, entrada_fecha, cierre, sp_pct, vara, vara_pct FROM aciertos WHERE final_pct IS NOT NULL AND entrada_fecha IS NOT NULL AND (sp_pct IS NULL OR vara_pct IS NULL) AND prospectivo=1", todos=True)
    if not filas:
        return 0
    de, n = Bajador(serie, min(f["entrada_fecha"] for f in filas), fecha), 0
    for f in filas:
        v = f["vara"] or VARA.get(f["ticker"], BOLSA)[0]
        sp = vara_entre(de(BOLSA[0]), f["entrada_fecha"], f["cierre"]) if f["sp_pct"] is None else f["sp_pct"]
        va = vara_entre(de(v), f["entrada_fecha"], f["cierre"]) if f["vara_pct"] is None else f["vara_pct"]
        if sp != f["sp_pct"] or va != f["vara_pct"]:
            db.ejecutar("UPDATE aciertos SET sp_pct=?, vara=?, vara_pct=? WHERE ticker=? AND fecha=? AND plazo=?", (sp, v, va, f["ticker"], f["fecha"], f["plazo"]))
            n += 1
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
    P, V = {}, {}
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
            V[t] = dividendos(s)
        except Exception:  # noqa: BLE001
            V[t] = None
    if "_bolsa" not in P or len(P) < 2:
        return 0
    from .datos import ruedas
    dias = pd.DatetimeIndex([d for d in ruedas.entre(dt.date.fromisoformat(desde), dt.date.fromisoformat(fecha)) if d < _ahora().date() or ruedas.cerrada(d, _ahora()) or d > _ahora().date()])      # el calendario oficial, no los días que trae el índice
    hay = [d for d in dias if any(d in x.index for x in P.values())]
    if not hay:
        return 0
    dias = dias[dias <= hay[-1]]
    ult = dias[-1].date().isoformat()
    abre, cierra = (pd.DataFrame({t: x[c].reindex(dias) for t, x in P.items()}) for c in ("Open", "Close"))
    sin_div = [t for t in P if not V.get(t) or (V[t].get("hasta") or "") < ult]          # no se sabe si pagaron: no se suman como si fueran cero
    div = pd.DataFrame({t: pd.Series({pd.Timestamp(f): v for f, v in V[t]["pagos"] if f > desde}, dtype=float).reindex(dias) for t in P if t not in sin_div}, index=dias)
    act = [t for t in LISTA if t in P]
    f = pd.DataFrame(filas)
    for k, g in f.groupby("plazo"):
        sen = g.pivot(index="fecha", columns="ticker", values="decision").reindex(columns=LISTA)
        sen.index = pd.to_datetime(sen.index)
        if not (dias > sen.index[0]).any():
            continue
        # las tres cuentas parten del mismo universo y de las mismas partes: lo que no tiene precio queda en efectivo en todas
        todo = lambda d_: X.comprar_y_mantener(abre[act], cierra[act], sen.index[0], COSTO_LADO, d_, universo=LISTA)  # noqa: E731, B023
        una = lambda d_: X.comprar_y_mantener(abre[["_bolsa"]], cierra[["_bolsa"]], sen.index[0], COSTO_LADO, d_)  # noqa: E731, B023
        solo = X.simular(sen, abre[act], cierra[act], COSTO_LADO)
        faltan = [t for t in act if t in sin_div]
        con = None if faltan else X.simular(sen, abre[act], cierra[act], COSTO_LADO, div)
        igual, bolsa = todo(None), una(None)
        eq = solo["neto"]
        paso = max(1, len(eq) // 250)
        db._upsert("aciertos_simulacion", {"version": version, "plazo": k}, {"hecho": db.ahora(), "datos": json.dumps({
            "desde": sen.index[0].date().isoformat(), "hasta": eq.index[-1].date().isoformat(), "carteles": X.metricas(eq), "bruto": X.metricas(solo["bruto"]),
            "comprar_todo": X.metricas(igual), "bolsa": X.metricas(bolsa),
            "con_dividendos": {"carteles": X.metricas(con["neto"]) if con else None, "comprar_todo": X.metricas(todo(div)) if con else None, "bolsa": X.metricas(una(div)) if "_bolsa" not in sin_div else None},
            "dividendos_desconocidos": faltan + (["S&P 500"] if "_bolsa" in sin_div else []), "exposicion": round(solo["exposicion"] * 100, 1),
            "rotacion_anual": round(solo["rotacion_anual"], 2), "operaciones": solo["operaciones"], "sin_precio": [t for t in LISTA if t not in P],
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
    activar()
    if db.contar_intento(f"splits|{fecha}", 86400) <= 3:
        try:
            from .datos import eventos
            eventos.registrar({resolver_simbolo(t) for t in LISTA} | {BOLSA[0], "ARGT"})
        except Exception as e:  # noqa: BLE001
            LOG.warning("aciertos: calendario de splits: %s", e)
    n = anotar(fecha)
    abrir(fecha)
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


def _periodos(version: str) -> list:
    """[(primer día previsto, último o None, lista de activos)] en que esa versión estuvo activa. Un día cuenta si la versión estaba antes de las 19:30."""
    def dia(t: str) -> dt.date:
        x = dt.datetime.fromisoformat(t).astimezone(AR)
        return x.date() if x.time() < dt.time(19, 30) else x.date() + dt.timedelta(days=1)
    return [(dia(r["desde"]), dia(r["hasta"]) - dt.timedelta(days=1) if r["hasta"] else None, json.loads(r["universo"]))
            for r in db.ejecutar("SELECT desde, hasta, universo FROM aciertos_activa WHERE version=? ORDER BY desde", (version,), todos=True)]


def cobertura(version: str, hasta: dt.date | None = None) -> dict:
    """De todo lo que había que anotar desde que la versión está activa, cuánto se anotó, en total y por plazo. Los días en que no se anotó nada
    cuentan igual, aunque sean los primeros."""
    from .agentes.puntaje import PLAZOS
    from .datos import ruedas
    ayer = (hasta or _ahora().date()) - dt.timedelta(days=1)                  # el día de hoy recién cuenta cuando se cerró la ventana
    previstos = {(d.isoformat(), t) for a, b, lista in _periodos(version) for d in ruedas.entre(a, min(b or ayer, ayer)) for t in lista}
    out = {"desde": min((a.isoformat() for a, *_ in _periodos(version)), default=None), "previstos": 0, "anotados": 0, "ruedas": 0, "por_plazo": [], "faltas": []}
    if not previstos:
        return out
    hay = {(r["fecha"], r["ticker"], r["plazo"]) for r in db.ejecutar("SELECT ticker, fecha, plazo FROM aciertos WHERE prospectivo=1 AND version=?", (version,), todos=True)}
    por = {(r["fecha"], r["ticker"], r["plazo"]): r["motivo"] for r in db.ejecutar("SELECT ticker, fecha, plazo, motivo FROM aciertos_ausencias WHERE version=?", (version,), todos=True)}
    out["por_plazo"] = [{"id": k, "nombre": v[0], "previstos": len(previstos), "anotados": sum((d, t, k) in hay for d, t in previstos)} for k, v in PLAZOS.items()]
    out.update(previstos=len(previstos) * len(PLAZOS), anotados=sum(x["anotados"] for x in out["por_plazo"]), ruedas=len({d for d, _ in previstos}))
    for d in sorted({d for d, _ in previstos}, reverse=True):
        ts = sorted(t for d_, t in previstos if d_ == d)
        if not any((d, t, k) in hay or (d, t, k) in por for t in ts for k in PLAZOS):
            out["faltas"].append({"fecha": d, "ticker": "Todos", "motivo": "Ese día no se anotó nada: el registro no corrió"})
            continue
        for t in ts:
            f = [k for k in PLAZOS if (d, t, k) not in hay]
            if f:
                cuales = "" if len(f) == len(PLAZOS) else " (" + ", ".join(PLAZOS[k][0] for k in f) + ")"
                out["faltas"].append({"fecha": d, "ticker": t, "motivo": por.get((d, t, f[0]), "No quedó anotado el motivo") + cuales})
    out["faltas"] = out["faltas"][:60]
    return out


CAMPOS = "ticker, nombre, simbolo, fecha, plazo, decision, puntaje, precio, anotado, version, bajo, alto, cierre, final_pct, total_pct, salida, ref_revisada, aviso, sp_pct, vara, vara_pct, huella, clase, metodo, datos, entrada_fecha, entrada, entrada_vista, ref_pct, escala, traba"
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
    versiones = [r["version"] for r in db.ejecutar("SELECT version, max(desde) AS u FROM aciertos_activa GROUP BY version ORDER BY u DESC", todos=True)]
    versiones += [r["version"] for r in db.ejecutar("SELECT version, max(fecha) AS u FROM aciertos WHERE prospectivo=1 AND version IS NOT NULL GROUP BY version ORDER BY u DESC", todos=True) if r["version"] not in versiones]
    version = version if version in versiones else actual
    ticker = ticker if ticker in LISTA else None
    todas = db.ejecutar(f"SELECT {CAMPOS} FROM aciertos WHERE plazo=? AND prospectivo=1 AND version=? ORDER BY fecha DESC, ticker", (plazo, version), todos=True)
    for f in todas:
        f["nombre"] = "Pampa Energía" if f["nombre"] == "PAM" else (f["nombre"] or f["ticker"]).split(" (")[0]     # los primeros se anotaron con el nombre viejo
    filas = [f for f in todas if not ticker or f["ticker"] == ticker]
    cerrados = [f for f in filas if f["final_pct"] is not None]
    jugados = [f for f in cerrados if f["decision"] != "MANTENER"]
    ultimo = filas[0]["fecha"] if filas else None
    cob = cobertura(version)
    primero = db.ejecutar("SELECT min(fecha) AS f FROM aciertos WHERE prospectivo=1 AND version=?", (version,), uno=True)["f"]
    excluidos = db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE plazo=? AND (prospectivo IS NULL OR prospectivo<>1 OR version IS NULL OR version<>?)", (plazo, version), uno=True)["n"]
    bien = [bool(_bien(f["decision"], f["final_pct"])) for f in jugados]
    ok, mal = [abs(f["final_pct"]) for f, b in zip(jugados, bien) if b], [abs(f["final_pct"]) for f, b in zip(jugados, bien) if not b]
    ruedas = PLAZOS[plazo][1]
    fechas = {f["fecha"] for f in jugados}
    alcanza = len(jugados) >= MINIMO
    rangos = [f for f in cerrados if f["bajo"] and f["alto"] and f["salida"]]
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
        "cobertura": cob, "metodo": METODO, "trabados": sum(bool(f["traba"]) and f["final_pct"] is None for f in filas),
        "huellas": {"n": sum((f["huella"] or "").startswith("h2:") for f in filas), "mal": sum(f["huella"] != huella(f) for f in filas if (f["huella"] or "").startswith("h2:"))},
        # hace falta una muestra: antes de MINIMO no se publican promedios que parezcan un resultado
        "movimientos": {"media": _r(st.mean(abs(f["final_pct"]) for f in cerrados)), "mediana": _r(st.median(abs(f["final_pct"]) for f in cerrados)),
                        "acertadas": _r(st.mean(ok)) if ok else None, "falladas": _r(st.mean(mal)) if mal else None} if len(cerrados) >= MINIMO else None,
        "histograma": _histograma([f["final_pct"] for f in cerrados]) if len(cerrados) >= MINIMO else None,
        "intervalo": X.intervalo([f["fecha"] for f in jugados], bien, [f["final_pct"] > 0 for f in jugados], ruedas) if alcanza else None,
        "muestra": {"fechas": len(fechas), "independientes": X.bloques(len(fechas), ruedas), "necesarias": X.BLOQUES_MINIMOS, "ruedas_necesarias": X.BLOQUES_MINIMOS * ruedas},
        "evolucion": _evolucion(jugados) if alcanza else None,
        "vara": {"n": len(con_vara), "activo": _r(st.mean(f["final_pct"] for f in con_vara)), "vara": _r(st.mean(f["vara_pct"] for f in con_vara)),
                 "sp": _r(st.mean(f["sp_pct"] for f in con_vara if f["sp_pct"] is not None)) if any(f["sp_pct"] is not None for f in con_vara) else None} if len(con_vara) >= MINIMO else None,
        "rangos": {"n": len(rangos), "adentro": sum(f["bajo"] <= f["salida"] * (f["escala"] or 1) <= f["alto"] for f in rangos), "esperado": 90} if len(rangos) >= MINIMO else None,
        "por_activo": [{"ticker": t, "nombre": g[0]["nombre"], "senales": len(g), "cerradas": len(c), "jugadas": len(j), "aciertos": sum(bool(_bien(f["decision"], f["final_pct"])) for f in j),
                        "subio": sum(f["final_pct"] > 0 for f in j)} for t in LISTA if (g := [f for f in todas if f["ticker"] == t])
                       for c in [[f for f in g if f["final_pct"] is not None]] for j in [[f for f in c if f["decision"] != "MANTENER"]]],
        "simulacion": sim,
        "hoy": {"fecha": ultimo, "filas": [{k: f[k] for k in ("ticker", "nombre", "decision", "puntaje")} for f in filas if f["fecha"] == ultimo]},
        "historial": [{**{k: f[k] for k in ("ticker", "nombre", "fecha", "decision", "puntaje", "precio", "entrada_fecha", "entrada", "cierre", "final_pct", "vara_pct", "aviso", "traba", "version")},
                       "bien": _bien(f["decision"], f["final_pct"]) if f["final_pct"] is not None else None} for f in filas[:300]],
        "ultimos": [{**{k: f[k] for k in ("ticker", "nombre", "fecha", "decision", "cierre", "final_pct")}, "bien": _bien(f["decision"], f["final_pct"])}
                    for f in sorted(cerrados, key=lambda f: (f["cierre"], f["fecha"]), reverse=True)[:60]]}


COLUMNAS = {"ticker": "activo", "simbolo": "simbolo", "nombre": "nombre", "clase": "clase", "fecha": "fecha_senal", "anotado": "anotado_utc", "version": "version", "metodo": "metodo", "plazo": "plazo",
            "decision": "cartel", "puntaje": "puntaje", "precio": "precio_referencia_usd", "bajo": "rango_bajo", "alto": "rango_alto", "datos": "datos_usados", "huella": "huella",
            "entrada_fecha": "fecha_apertura_operable", "entrada": "apertura_operable_usd", "entrada_vista": "apertura_anotada_utc", "cierre": "fecha_resultado", "salida": "precio_resultado_usd",
            "final_pct": "variacion_pct", "total_pct": "variacion_con_dividendos_pct", "ref_pct": "variacion_desde_la_referencia_pct", "vara": "referencia", "vara_pct": "referencia_pct", "sp_pct": "sp500_pct",
            "ref_revisada": "precio_de_referencia_segun_la_fuente_al_cerrar", "escala": "ratio_de_split_aplicado", "aviso": "aviso", "traba": "motivo_no_evaluable"}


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
        w.writerow([f[k] for k in COLUMNAS] + ["evaluado" if r is not None else "no evaluable" if f["traba"] else "pendiente", "" if bien is None else "si" if bien else "no"])
    return b.getvalue()
