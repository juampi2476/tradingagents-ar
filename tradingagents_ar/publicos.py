"""El análisis abierto del día: uno por día de mercado, sin registrarse y con su propio link.

- Los activos rotan en un orden fijo, decidido antes de empezar: no se eligen por cómo vienen ni por cómo salieron.
- Sigue el calendario de Nueva York. El primero pudo salir un fin de semana y se dice.
- Lo que se publica queda congelado (la ficha): precio, fecha del dato, carteles, puntajes y textos. Después solo se le agrega el resultado, aparte.
- No es la señal de Aciertos: esa se anota después del cierre. Esta sale a la mañana, con el cierre anterior, y se sigue con su propio precio."""
from __future__ import annotations

import datetime as dt
import json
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
        db._agregar_columna("publicos", "ficha", "TEXT")
        db.ejecutar("CREATE TABLE IF NOT EXISTS publicos_resultados (fecha TEXT, plazo TEXT, cierre TEXT, precio REAL, final_pct REAL, vara TEXT, vara_pct REAL, aviso TEXT, anotado TEXT, PRIMARY KEY (fecha, plazo))")
        _LISTO = True


def de_que_toca(dia: dt.date) -> str:
    from .datos import ruedas
    return ORDEN[len(ruedas.entre(INICIO, dia - dt.timedelta(days=1))) % len(ORDEN)]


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
        "decision": p["decision"], "plazo": "1a", "dividendos": div, "resumen": (p.get("simple") or {}).get("texto") or "", "precio": c["precio"], "moneda": c["moneda"], "clase": c["clase"], "riesgo": c.get("riesgo"),
        "plazos": {k: {"nombre": x["nombre"], "decision": x["decision"], "puntaje": x["puntaje"], "simple": x.get("simple"), "rango": x.get("rango")} for k, x in c["plazos"].items()}}}
    db.guardar_analisis(r["id"], None, r)
    return r


def _cambio(c, dias: int | None, desde=None):
    """Cuánto cambió en %, contra el último cierre anterior a esa fecha."""
    import pandas as pd
    t = pd.Timestamp(desde) if desde else c.index[-1] - pd.Timedelta(days=dias)
    antes = c[c.index <= t]
    return round((float(c.iloc[-1]) / float(antes.iloc[-1]) - 1) * 100, 2) if len(antes) else None


SECTORES = {"technology": "tecnología", "financial_services": "bancos y finanzas", "healthcare": "salud", "consumer_cyclical": "consumo", "communication_services": "comunicaciones", "consumer_defensive": "consumo básico",
            "industrials": "industria", "energy": "energía", "utilities": "servicios públicos", "realestate": "inmuebles", "basic_materials": "materiales"}


def _en_castellano(t: str) -> str:
    for a, b in SECTORES.items():
        t = re.sub(rf"\b{a}\b", b, t)
    return re.sub(r"(\d)\.(\d+%)", r"\1,\2", t).replace(", tracking error", ". Se aparta")


def _numeros_de(ticker: str, inst, clase: str, hoy: dt.date) -> dict | None:
    """Los números de base según qué es: una empresa tiene balances; un fondo, composición y costo; una cripto o el oro, nada de eso."""
    if clase in ("empresa", "argentina"):
        from .comprobar import Activo, panel_valuacion
        p = panel_valuacion(Activo(ticker, hoy))
        return {"titulo": "Los números de la empresa", "filas": p["filas"], "fecha": p["fecha"] and f"Balance cerrado el {p['fecha']}", "ojo": p["ojo"]} if p else None
    if clase in ("etf", "oro"):
        from .datos.contexto import ficha_fondo
        L = [x[2:].split(": ", 1) for x in ficha_fondo(inst, hoy.isoformat()).splitlines() if x.startswith("- ") and not re.search("decilo|No calculamos|sin datos suficientes", x)]
        L = [[{"Sectores (nombres de Yahoo)": "Sectores"}.get(k[0]) or ("Contra el índice que copia, en un año" if k[0].startswith("Contra su índice") else k[0]), _en_castellano(k[1])] for k in L if len(k) == 2]
        return {"titulo": "Qué tiene adentro el fondo", "filas": L, "fecha": f"Datos al {hoy:%d/%m/%Y}", "ojo": []} if L else None
    return None


def ficha(ticker: str, d: dict, ia: bool, ahora: dt.datetime) -> dict:
    """La foto de lo que se publica. Cada parte que falle queda vacía: la página lo dice, no lo inventa."""
    from .datos import contexto, mercado, ruedas
    from .fuentes import del_analisis
    from .instrumentos import resolver_analisis
    inst, f = resolver_analisis(ticker), ahora.date().isoformat()

    def prueba(g):
        try:
            return g()
        except Exception as e:  # noqa: BLE001
            print(f"[publico] {ticker}: falta una parte ({type(e).__name__}: {str(e)[:80]})", flush=True)
            return None
    serie, simbolo, _ = mercado.senales_de(inst, f)
    c = serie["Close"].dropna()
    fin = c.index[-1].date()
    clase = d.get("clase") or contexto.clase_de(inst)
    abierto = fin == ahora.date() and ahora.time() < dt.time(18, 15)
    ev = []
    b = prueba(lambda: contexto.balance_en_dias(inst.yahoo_externo or inst.ticker, f)) if clase in ("empresa", "argentina") else None
    if b:
        ev.append({"que": f"Balance: alrededor del {b[1]}", "porque": "Es una fecha estimada. Ese día el precio puede saltar para cualquier lado."})
    div = d.get("dividendos")
    m = re.search(r"antes del (\d\d/\d\d/\d{4})", (div or {}).get("texto", ""))
    if m:
        ev.append({"que": f"Dividendo: lo cobra quien la tenga antes del {m[1]}", "porque": "Ese día el precio suele bajar más o menos lo que paga."})
    finde = "" if ruedas.abre(ahora.date()) else f"Salió un día sin mercado: usa los datos del {fin:%d/%m/%Y}."
    return {"version": d.get("version_puntaje") or _version(), "ia": ia, "generado": ahora.astimezone(dt.timezone.utc).isoformat(timespec="seconds"), "simbolo": simbolo, "clase": clase,
            "precio": float(c.iloc[-1]), "moneda": d.get("moneda") or "US$", "dato_del": fin.isoformat(), "abierto": abierto, "sin_mercado": finde,
            "cambios": {"1d": round((float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100, 2) if len(c) > 1 else None, "1m": _cambio(c, 30), "ytd": _cambio(c, None, f"{fin.year - 1}-12-31"), "1a": _cambio(c, 365)},
            "serie": [[x.date().isoformat(), round(float(v), 4)] for x, v in c.tail(260).items()], "plazo": d.get("plazo") or "1a",
            "plazos": {k: {"nombre": x["nombre"], "decision": x["decision"], "puntaje": int(x["puntaje"]), "simple": x.get("simple") or {}, "rango": {z: (x.get("rango") or {}).get(z) for z in ("bajo", "alto")}} for k, x in d["plazos"].items()},
            "resumen": str(d.get("resumen") or ""), "riesgo": d.get("riesgo"), "dividendos": div, "eventos": ev, "numeros": prueba(lambda: _numeros_de(ticker, inst, clase, ahora.date())),
            "fuentes": d.get("fuentes") or prueba(lambda: del_analisis(inst, clase, c.index[-1], simbolo, f)) or []}


def _version() -> str:
    from .agentes.puntaje import VERSION
    return VERSION


def tarea(ahora: dt.datetime | None = None, analizar=_analizar, numeros=_con_numeros, armar=ficha) -> str:
    """Desde las 8 de un día de mercado. Si a la primera la IA no puede, sale con los números. Hasta cinco intentos por día."""
    from .datos import ruedas
    iniciar()
    ahora = ahora or dt.datetime.now(AR)
    ahora = ahora if ahora.tzinfo else ahora.replace(tzinfo=AR)
    f = ahora.date().isoformat()
    primero = not lista(1)                # el primero sale cualquier día, para que la página no arranque vacía
    if ahora.hour < 8 or (not ruedas.abre(ahora.date()) and not primero):
        return "no toca"
    if db.ejecutar("SELECT 1 AS x FROM publicos WHERE fecha=?", (f,), uno=True):
        return "ya estaba"
    intento = db.contar_intento(f"publico|{f}", 86400)
    if intento > 5:
        return "sin más intentos"
    from .aciertos import nombre_corto
    from .instrumentos import resolver_analisis
    t = de_que_toca(ahora.date()) if ruedas.abre(ahora.date()) else "KO"
    try:
        if intento > 1:                    # ya falló una vez hoy: no se insiste con la IA
            raise RuntimeError("segundo intento")
        r, ia = analizar(t, f), True
    except RuntimeError as e:
        print(f"[publico] {t}: sale con los números, sin IA ({str(e)[:60]})", flush=True)
        r, ia = numeros(t, f), False
    d = r["decision"]
    if not d.get("plazos"):
        raise ValueError(f"{t}: el análisis salió sin plazos")
    n = nombre_corto(resolver_analisis(t))
    fi = armar(t, d, ia, ahora)
    db.ejecutar("INSERT INTO publicos (fecha, slug, ticker, nombre, analisis, decision, resumen, creado, ficha) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (fecha) DO NOTHING",
                (f, slug(n, t, f), t, n, r["id"], d["decision"], str(d.get("resumen") or "")[:600], db.ahora(), json.dumps(fi, ensure_ascii=False)))
    return f"listo {t}"


def seguir(fecha: str | None = None, serie=None) -> int:
    """Completa el resultado de cada publicación que ya cumplió un plazo, contra el precio que se publicó. No toca la publicación."""
    from . import aciertos
    from .agentes.puntaje import PLAZOS
    iniciar()
    ahora = dt.datetime.now(AR)
    fecha = fecha or (ahora.date() if ahora.time() >= dt.time(19, 30) else ahora.date() - dt.timedelta(days=1)).isoformat()      # nunca con un precio de mitad de rueda
    serie = serie or aciertos._serie
    ya = {(r["fecha"], r["plazo"]) for r in db.ejecutar("SELECT fecha, plazo FROM publicos_resultados", todos=True)}
    n, cache = 0, {}

    def de(sim, desde):
        if (sim, desde) not in cache:
            try:
                cache[sim, desde] = aciertos._limpia(serie(sim, desde, fecha), fecha)
            except Exception as e:  # noqa: BLE001
                LOG.warning("publicos: %s: %s", sim, e)
                cache[sim, desde] = {}
        return cache[sim, desde]
    for p in db.ejecutar("SELECT fecha, ticker, ficha FROM publicos WHERE ficha IS NOT NULL", todos=True):
        fi = json.loads(p["ficha"])
        base = fi["dato_del"]
        if fi.get("abierto"):              # salió con el mercado abierto: ese precio no es comparable con cierres
            continue
        pasaron = (dt.date.fromisoformat(fecha) - dt.date.fromisoformat(base)).days
        faltan = [k for k in fi["plazos"] if k in PLAZOS and (p["fecha"], k) not in ya and pasaron >= max(1, int(PLAZOS[k][1] * 1.38))]
        if not faltan:
            continue
        s, v = de(fi["simbolo"], base), aciertos.VARA.get(p["ticker"], aciertos.BOLSA)
        for k in faltan:
            r = aciertos.medir(s, base, float(fi["precio"]), PLAZOS[k][1])
            if not r:
                continue
            fin, salida, _, de_base, aviso = r
            w = de(v[0], base)
            n += bool(db.ejecutar("INSERT INTO publicos_resultados (fecha, plazo, cierre, precio, final_pct, vara, vara_pct, aviso, anotado) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT (fecha, plazo) DO NOTHING RETURNING fecha",
                                  (p["fecha"], k, fin, salida, round((salida / de_base - 1) * 100, 4), v[0], round((w[fin] / w[base] - 1) * 100, 4) if base in w and fin in w else None, aviso, db.ahora()), uno=True))
    return n


def lista(limite: int = 60, buscar: str = "") -> list:
    iniciar()
    if buscar:
        t = "".join(c for c in unicodedata.normalize("NFD", buscar.lower()) if not unicodedata.combining(c))
        t = "%" + "-".join(re.findall(r"[a-z0-9]+", t))[:40] + "%"          # el link ya tiene el nombre sin acentos y el ticker
        return db.ejecutar("SELECT fecha, slug, ticker, nombre, decision, resumen, ficha FROM publicos WHERE slug LIKE ? OR lower(ticker) LIKE ? ORDER BY fecha DESC LIMIT ?", (t, t, limite), todos=True)
    return db.ejecutar("SELECT fecha, slug, ticker, nombre, decision, resumen, ficha FROM publicos ORDER BY fecha DESC LIMIT ?", (limite,), todos=True)


def uno(s: str) -> dict | None:
    iniciar()
    p = db.ejecutar("SELECT * FROM publicos WHERE slug=?", (s,), uno=True)
    if not p:
        return None
    f = p["fecha"]
    a = db.leer_analisis(p["analisis"])
    if not p.get("ficha") and not a:
        return None
    vecino = lambda op, orden: db.ejecutar(f"SELECT slug, nombre, fecha FROM publicos WHERE fecha{op}? ORDER BY fecha {orden} LIMIT 1", (f,), uno=True)  # noqa: E731
    return {**p, "datos": a or {}, "ficha": json.loads(p["ficha"]) if p.get("ficha") else None, "antes": vecino("<", "DESC"), "despues": vecino(">", "ASC"),
            "resultados": {r["plazo"]: r for r in db.ejecutar("SELECT * FROM publicos_resultados WHERE fecha=?", (f,), todos=True)}}
