"""El análisis abierto del día: uno por día de mercado, sin registrarse y con su propio link.

- Los activos rotan en un orden fijo, decidido antes de empezar: no se eligen por cómo vienen ni por cómo salieron.
- Sigue el calendario de Nueva York. El primero pudo salir un fin de semana y se dice.
- Lo que se publica queda congelado (la ficha): precio, fecha del dato, carteles, puntajes y textos. Después solo se le agrega el resultado, aparte.
- La ficha sale de la foto que dejó el cálculo (aciertos.foto): el precio, la fecha y la serie con los que se hizo la cuenta. No se vuelve a bajar nada.
- Una cosa es el precio de referencia (el último cierre, con el que se calculó) y otra el momento de publicación. El resultado se mide desde la
  primera apertura posterior a la publicación: el primer precio al que alguien que la leyó pudo operar.
- No es la señal de Aciertos: esa se anota después del cierre. Se siguen por separado."""
from __future__ import annotations

import datetime as dt
import hashlib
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
        db.ejecutar("CREATE TABLE IF NOT EXISTS publicos_seguimiento (fecha TEXT, plazo TEXT, entrada_fecha TEXT, entrada DOUBLE PRECISION, entrada_vista TEXT, cierre TEXT, salida DOUBLE PRECISION, final_pct DOUBLE PRECISION, "
                    "ref_pct DOUBLE PRECISION, total_pct DOUBLE PRECISION, vara TEXT, vara_pct DOUBLE PRECISION, aviso TEXT, traba TEXT, anotado TEXT, PRIMARY KEY (fecha, plazo))")
        db._agregar_columna("publicos", "huella", "TEXT")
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
        import pandas as pd
        from .fuentes import del_analisis
        from .instrumentos import resolver_analisis
        fuentes = del_analisis(resolver_analisis(ticker), c["clase"], pd.Timestamp(c["foto"]["dato_del"]), c["simbolo"], fecha)
    except Exception:  # noqa: BLE001
        fuentes = []
    try:
        from .dividendos import importante
        from .instrumentos import resolver_analisis
        div = importante(resolver_analisis(ticker), c["precio"], c["moneda"], c["clase"])
    except Exception:  # noqa: BLE001
        div = None
    r = {"id": uuid.uuid4().hex, "ticker": ticker, "fecha": fecha, "solo_numeros": True, "decision": {
        "decision": p["decision"], "plazo": "1a", "dividendos": div, "resumen": (p.get("simple") or {}).get("texto") or "", "precio": c["precio"], "moneda": c["moneda"], "clase": c["clase"], "riesgo": c.get("riesgo"), "foto": c["foto"], "fuentes": fuentes,
        "plazos": {k: {"nombre": x["nombre"], "decision": x["decision"], "puntaje": x["puntaje"], "simple": x.get("simple"), "rango": x.get("rango"), "partes": x.get("partes"), "evento": x.get("evento")} for k, x in c["plazos"].items()}}}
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


def _numeros_de(inst, clase: str, plazos: dict, hoy: dt.date) -> dict | None:
    """Los datos que entraron en la cuenta de la empresa y su precio, tal como se usaron. En un fondo, su composición: es un dato aparte."""
    if clase in ("empresa", "argentina"):
        partes = {p["id"]: p for p in (plazos.get("1a") or {}).get("partes") or []}
        L = [[y["nombre"], str(y["valor"])] for k in ("empresa", "precio") for y in (partes.get(k) or {}).get("datos") or []]
        return {"titulo": "Los números de la empresa", "filas": L, "fecha": "Son los datos que entraron en el puntaje", "ojo": ["El P/E mira lo que ganó, no lo que va a ganar."]} if L else None
    if clase in ("etf", "oro"):
        from .datos.contexto import ficha_fondo
        L = [x[2:].split(": ", 1) for x in ficha_fondo(inst, hoy.isoformat()).splitlines() if x.startswith("- ") and not re.search("decilo|No calculamos|sin datos suficientes", x)]
        L = [[{"Sectores (nombres de Yahoo)": "Sectores"}.get(k[0]) or ("Contra el índice que copia, en un año" if k[0].startswith("Contra su índice") else k[0]), _en_castellano(k[1])] for k in L if len(k) == 2]
        return {"titulo": "Qué tiene adentro el fondo", "filas": L, "fecha": f"Composición al {hoy:%d/%m/%Y}. No entra en el puntaje", "ojo": []} if L else None
    return None


def ficha(ticker: str, d: dict, ia: bool, publicado: dt.datetime) -> dict:
    """La foto de lo que se publica, armada solo con lo que se usó en la cuenta. Sin esa foto no se publica. Lo accesorio que falle queda vacío."""
    import pandas as pd
    from .datos import ruedas
    from .instrumentos import resolver_analisis
    inst, fo = resolver_analisis(ticker), d.get("foto")
    if not fo:
        raise ValueError(f"{ticker}: el análisis no trajo el precio con el que se calculó")
    if d.get("precio") and abs(float(d["precio"]) / fo["precio"] - 1) > 1e-4:
        raise ValueError(f"{ticker}: el precio del análisis y el de la foto no coinciden")
    c = pd.Series([v for _, v in fo["serie"]], index=pd.to_datetime([x for x, _ in fo["serie"]]), dtype=float)
    fin, clase = dt.date.fromisoformat(fo["dato_del"]), d.get("clase") or ""
    leido = dt.datetime.fromisoformat(fo["leido"]).astimezone(AR)
    abierto = fin == leido.date() and not ruedas.cerrada(fin, leido)          # con el calendario y la hora de Nueva York: cambia con el horario de verano y en las ruedas cortas
    ev = []
    b = next((y for y in (d.get("riesgo") or {}).get("datos") or [] if y["nombre"] == "Próximo balance"), None)
    m = b and re.search(r"\d\d/\d\d/\d{4}", b["porque"])
    if m:
        ev.append({"que": f"Balance: alrededor del {m[0]}", "porque": "Es una fecha estimada. Ese día el precio puede saltar para cualquier lado."})
    div = d.get("dividendos")
    m = re.search(r"antes del (\d\d/\d\d/\d{4})", (div or {}).get("texto", ""))
    if m:
        ev.append({"que": f"Dividendo: lo cobra quien la tenga antes del {m[1]}", "porque": "Ese día el precio suele bajar más o menos lo que paga."})
    try:
        numeros = _numeros_de(inst, clase, d["plazos"], publicado.date())
    except Exception as e:  # noqa: BLE001
        print(f"[publico] {ticker}: falta una parte ({type(e).__name__}: {str(e)[:80]})", flush=True)
        numeros = None
    finde = "" if ruedas.abre(publicado.date()) else f"Salió un día sin mercado: usa los datos del {fin:%d/%m/%Y}."
    return {"version": d.get("version_puntaje") or _version(), "ia": ia, "generado": publicado.astimezone(dt.timezone.utc).isoformat(timespec="seconds"), "leido": fo["leido"], "simbolo": fo["simbolo"], "clase": clase,
            "precio": fo["precio"], "moneda": fo["moneda"], "dato_del": fo["dato_del"], "abierto": abierto, "sin_mercado": finde, "operable": ruedas.proxima_apertura(publicado).isoformat(),
            "cambios": {"1d": round((float(c.iloc[-1]) / float(c.iloc[-2]) - 1) * 100, 2) if len(c) > 1 else None, "1m": _cambio(c, 30), "ytd": _cambio(c, None, f"{fin.year - 1}-12-31"), "1a": _cambio(c, 365)},
            "serie": fo["serie"], "plazo": d.get("plazo") or "1a",
            "plazos": {k: {"nombre": x["nombre"], "decision": x["decision"], "puntaje": int(x["puntaje"]), "simple": x.get("simple") or {}, "rango": {z: (x.get("rango") or {}).get(z) for z in ("bajo", "alto")}} for k, x in d["plazos"].items()},
            "resumen": str(d.get("resumen") or ""), "riesgo": d.get("riesgo"), "dividendos": div, "eventos": ev, "numeros": numeros, "fuentes": d.get("fuentes") or []}


def _version() -> str:
    from .agentes.puntaje import VERSION
    return VERSION


def tarea(ahora: dt.datetime | None = None, analizar=_analizar, numeros=_con_numeros, armar=ficha, reloj=None) -> str:
    """Desde las 8 de un día de mercado. Si a la primera la IA no puede, sale con los números. Hasta cinco intentos por día."""
    from .datos import ruedas
    iniciar()
    reloj = reloj or ((lambda: ahora) if ahora else lambda: dt.datetime.now(AR))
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
    publicado = reloj()                    # el análisis tarda minutos: vale la hora en que sale, no la hora en que empezó
    texto = json.dumps(armar(t, d, ia, publicado if publicado.tzinfo else publicado.replace(tzinfo=AR)), ensure_ascii=False)
    db.ejecutar("INSERT INTO publicos (fecha, slug, ticker, nombre, analisis, decision, resumen, creado, ficha, huella) VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT (fecha) DO NOTHING",
                (f, slug(n, t, f), t, n, r["id"], d["decision"], str(d.get("resumen") or "")[:600], db.ahora(), texto, huella(t, f, texto)))
    return f"listo {t}"


def huella(ticker: str, fecha: str, texto: str) -> str:
    """De la ficha entera, tal como se guardó."""
    return "h2:" + hashlib.sha256(f"{ticker}|{fecha}|{texto}".encode()).hexdigest()


def _control(fi: dict) -> dict:
    """Si el precio publicado se leyó con la rueda abierta, no hay cierre de ese día para compararlo: la escala se comprueba con el último cierre que quedó en la misma ficha."""
    if not fi.get("abierto"):
        return {}
    ant = [x for x in fi.get("serie") or [] if x[0] < fi["dato_del"]]
    return {"control_fecha": ant[-1][0], "control": float(ant[-1][1])} if ant else {"control_fecha": None, "control": None}


def _completar(hay: dict, fecha: str, serie) -> int:
    """La referencia que faltó el día del resultado, cuando aparece. Mismas fechas: no se corre ninguna."""
    from . import aciertos as A
    filas = [r for r in hay.values() if r.get("final_pct") is not None and r.get("vara_pct") is None and r.get("vara") and r.get("entrada_fecha")]
    de, n = A.Bajador(serie, min((r["entrada_fecha"] for r in filas), default=fecha), fecha), 0
    for r in filas:
        v = A.vara_entre(de(r["vara"]), r["entrada_fecha"], r["cierre"])
        if v is not None:
            db._upsert("publicos_seguimiento", {"fecha": r["fecha"], "plazo": r["plazo"]}, {"vara_pct": v})
            n += 1
    return n


def seguir(fecha: str | None = None, serie=None, splits=None, dividendos=None) -> int:
    """Anota la primera apertura posterior a cada publicación y, cuando vence cada plazo, el resultado. No toca la publicación."""
    from . import aciertos as A
    from .agentes.puntaje import PLAZOS
    iniciar()
    ahora = dt.datetime.now(AR)
    fecha = fecha or (ahora.date() if ahora.time() >= dt.time(19, 30) else ahora.date() - dt.timedelta(days=1)).isoformat()      # aunque se pida antes, Bajador no toma como cierre un precio de mitad de rueda
    dividendos = dividendos or (A._dividendos if serie is None else lambda sim: None)
    hay = {(r["fecha"], r["plazo"]): r for r in db.ejecutar("SELECT * FROM publicos_seguimiento", todos=True)}
    faltan = []
    for p in db.ejecutar("SELECT fecha, ticker, ficha FROM publicos WHERE ficha IS NOT NULL", todos=True):
        fi = json.loads(p["ficha"])
        dia = A.primera_rueda(fi["generado"])
        for k in fi["plazos"]:
            h = hay.get((p["fecha"], k)) or {}
            if k in PLAZOS and dia <= fecha and h.get("final_pct") is None and (not h.get("entrada") or (dt.date.fromisoformat(fecha) - dt.date.fromisoformat(dia)).days >= PLAZOS[k][1] - 1):
                faltan.append((p, fi, k, dia, h))
    _completar(hay, fecha, serie or A._serie)
    if not faltan:
        return 0
    n, de, pagos = 0, A.Bajador(serie or A._serie, min(_control(fi).get("control_fecha") or fi["dato_del"] for _, fi, *_ in faltan), fecha), {}
    for p, fi, k, dia, h in faltan:
        sim, s = fi["simbolo"], de(fi["simbolo"])
        if not s:
            continue
        if not h.get("entrada"):
            ap = (s.get(dia) or (None, None))[0]
            h = {"entrada_fecha": dia, "entrada": ap, "entrada_vista": db.ahora() if ap else None, "traba": None if ap else f"Falta la apertura del {dia[8:10]}/{dia[5:7]}/{dia[:4]} en la fuente."}
            db._upsert("publicos_seguimiento", {"fecha": p["fecha"], "plazo": k}, h)
            if not ap:
                continue
        if sim not in pagos:
            try:
                pagos[sim] = dividendos(sim)
            except Exception:  # noqa: BLE001
                pagos[sim] = None
        r = A.medir(s, {"fecha": fi["dato_del"], "precio": float(fi["precio"]), "entrada_fecha": h["entrada_fecha"], "entrada": h["entrada"], **_control(fi)}, PLAZOS[k][1], fecha, splits, sim, pagos[sim])
        if not r:
            continue
        if not r["traba"]:
            v = A.VARA.get(p["ticker"], A.BOLSA)
            r = {c: r[c] for c in ("cierre", "salida", "final_pct", "ref_pct", "total_pct", "aviso", "traba")} | {"vara": v[0], "vara_pct": A.vara_entre(de(v[0]), h["entrada_fecha"], r["cierre"]), "anotado": db.ahora()}
            n += 1
        else:
            r = {"traba": r["traba"]}
        db._upsert("publicos_seguimiento", {"fecha": p["fecha"], "plazo": k}, r)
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
            "resultados": {r["plazo"]: r for r in db.ejecutar("SELECT * FROM publicos_seguimiento WHERE fecha=?", (f,), todos=True)}}
