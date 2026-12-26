"""El puntaje de 0 a 100 que decide el cartel (COMPRAR, MANTENER o VENDER) en cada plazo.

Son cuentas fijas: con los mismos datos da siempre lo mismo y la IA no lo puede cambiar, solo lo explica. El puntaje no es una probabilidad. Es una evaluación
ordenada de los datos, NO una predicción: en las pruebas, reglas de este tipo no mostraron elegir mejor que el azar. Lo que sí se
comprobó es el rango de movimiento (ver CUANTILES)."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

VERSION = "p4"      # p4: un fondo se puntúa con su propio precio y un ADR argentino igual que su acción. p3: costo del mercado original
DEFECTO = "1a"
# clave: (nombre, ruedas de bolsa, días corridos)
PLAZOS = {"1d": ("1 día", 1, 1), "1s": ("1 semana", 5, 7), "1m": ("1 mes", 21, 30), "3m": ("3 meses", 63, 91),
          "6m": ("6 meses", 126, 182), "1a": ("1 año", 252, 365)}
PARTES = {"tendencia": "Tendencia", "empresa": "Empresa", "precio": "Precio", "contexto": "Contexto"}
# cuánto pesa cada parte: de un día a un mes manda el gráfico y el contexto; de tres meses a un año, la empresa y su precio
PESOS = {"1d": (65, 5, 5, 25), "1s": (55, 10, 5, 30), "1m": (45, 15, 15, 25), "3m": (35, 25, 20, 20), "6m": (30, 30, 25, 15),
         "1a": (20, 35, 30, 15)}
TENDENCIA = {"1d": {"d10": 45, "d50": 35, "rsi": 20}, "1s": {"d10": 35, "d50": 45, "rsi": 20},
             "1m": {"d50": 50, "d200": 30, "r63": 20}, "3m": {"d200": 40, "d50": 25, "r63": 35},
             "6m": {"d200": 50, "m12": 50}, "1a": {"d200": 40, "m12": 60}}
COMPRAR, VENDER = 65, 35
MIN_RATIO = 1.0
def costo_ida_vuelta(inst, precio: float) -> float:
    """Mismo supuesto de ejecución que el backtest, expresado en porcentaje ida y vuelta."""
    from ..backtest import costo_fraccion
    return round(200 * costo_fraccion(inst, precio), 8)
# Rango de movimiento. Se mide en desvíos: una mezcla de lo que se movió en las últimas semanas (peso w) y lo que se mueve
# habitualmente (cinco años). Con solo lo reciente, una empresa en una semana loca daba rangos de un año absurdos (+700%).
# Percentiles 5, 16, 50, 84 y 95 sobre 334 empresas de EE.UU. Calibrado con 2010-2018 y controlado con 2019-2026: el precio terminó entre
# el 5 y el 95 del 86% (un año) al 89% (un día) de las veces, parejo en épocas tranquilas y nerviosas.
MEZCLA = {"1d": .9, "1s": .8, "1m": .7, "3m": .6, "6m": .5, "1a": .5}
CUANTILES = {"1d": (-1.599, -.851, 0., .866, 1.568), "1s": (-1.591, -.83, .072, .918, 1.559), "1m": (-1.553, -.811, .118, .977, 1.592),
             "3m": (-1.447, -.732, .194, 1.027, 1.589), "6m": (-1.377, -.643, .26, 1.065, 1.631), "1a": (-1.344, -.592, .363, 1.18, 1.742)}

# Controlado aparte (GGAL, YPF, PAM, BMA, bitcoin, ether, oro y plata, 2015-2026): desde un mes acierta menos. En las argentinas se queda
# corto hacia abajo. {clase: (en cuántas veces acierta, {plazo: cada cuántas veces termina PEOR que el piso del rango})}
ACIERTO = {"argentina": ("Unas 8 de cada 10 veces", {"1m": 14, "3m": 10, "6m": 9, "1a": 7}), "cripto": ("Unas 8 de cada 10 veces", {}), "oro": ("Unas 8 de cada 10 veces", {})}


def acierto(clase: str, plazo: str) -> tuple[str, int]:
    t, colas = ACIERTO.get(clase, ("", {}))
    return ("Casi 9 de cada 10 veces", 20) if not t or plazo in ("1d", "1s") else (t, colas.get(plazo, 20))


def _n(x: float) -> float:
    return 50 * (1 + math.erf(x / math.sqrt(2)))


def _tabla(x: float, xs: tuple, ys: tuple) -> float:
    return float(np.interp(x, xs, ys))


def _p(x, nd=1, signo=True) -> str:
    return (f"{x:+.{nd}f}%" if signo else f"{x:.{nd}f}%").replace(".", ",")


def _d(x, nd=2) -> str:
    return f"{x:,.{nd}f}".replace(",", "·").replace(".", ",").replace("·", ".")


def lectura(puntos: float) -> str:
    return "a favor" if puntos >= 60 else "en contra" if puntos <= 40 else "neutral"


def _dato(id_, nombre, valor, puntos, peso, porque) -> dict:
    return {"id": id_, "nombre": nombre, "valor": valor, "puntos": round(puntos), "peso": peso, "lectura": lectura(puntos), "porque": porque}


# ------------------------------------------------------------------ insumos

def medir(c: pd.Series, siete: bool = False, larga: pd.Series | None = None) -> dict:
    """Todo lo que se saca de la serie de cierres, menos lo que depende del precio de hoy (para poder probar otros precios)."""
    c = pd.to_numeric(c, errors="coerce").dropna().sort_index()
    if len(c) < 60 or not np.isfinite(c).all() or (c <= 0).any():
        raise ValueError("No hay al menos 60 cierres positivos y finitos para calcular una evaluación confiable.")
    r = np.log(c).diff()
    s1 = float(r.ewm(span=30, min_periods=20).std().iloc[-1])
    lento = float(r.ewm(span=60, min_periods=20).std().iloc[-1])
    if not all(math.isfinite(v) and v > 1e-10 for v in (s1, lento)):
        raise ValueError("Los precios recientes no tienen variación suficiente para estimar tendencia y riesgo. No se emitió una señal.")
    lg = pd.to_numeric(larga, errors="coerce").dropna().sort_index() if larga is not None else c
    if not np.isfinite(lg).all() or (lg <= 0).any():
        lg = c
    habitual = float(np.log(lg if len(lg) > len(c) else c).diff().tail(1825 if siete else 1250).std())
    if not math.isfinite(habitual) or habitual <= 1e-10:
        habitual = lento
    ant = c.iloc[:-1]
    def media(n):
        return float(ant.tail(n - 1).sum()) / n if len(c) >= n else None      # + precio/n = media de n ruedas
    ema = float(ant.ewm(span=10, adjust=False).mean().iloc[-1])
    ano, mes, tri = (365, 30, 91) if siete else (252, 21, 63)
    return {"ultimo": float(c.iloc[-1]), "s1": s1, "sl": habitual, "lento": lento, "ema": ema, "m50": media(50), "m200": media(200),
            "p63": float(c.iloc[-1 - tri]) if len(c) > tri else None, "tri": tri,
            "m12": float(c.iloc[-1 - mes] / c.iloc[-1 - ano] - 1) if len(c) > ano else None, "n12": ano - mes,
            "rsi": ant.tail(120).tolist(), "siete": siete}


def desvio(m: dict, plazo: str) -> float:
    """Cuánto se mueve normalmente en ese plazo (en logaritmos)."""
    _, ruedas, dias = PLAZOS[plazo]
    w = MEZCLA[plazo]
    return math.sqrt((w * m["s1"] ** 2 + (1 - w) * m["sl"] ** 2) * (dias if m["siete"] else ruedas))


def _rsi(previos: list, precio: float, n: int = 14) -> float:
    d = pd.Series(previos + [precio]).diff()
    a, b = (x.ewm(alpha=1 / n, adjust=False, min_periods=n).mean().iloc[-1] for x in (d.clip(lower=0), -d.clip(upper=0)))
    return (50.0 if a == 0 else 100.0) if b == 0 else 100 - 100 / (1 + a / b)


def _tendencia(m: dict, plazo: str, precio: float) -> list:
    pesos, s, out = TENDENCIA[plazo], m["lento"], []

    def dist(nombre, media, n, escala, lapso, id_):
        x = precio / media - 1
        pt = _n(x / (s * math.sqrt(n)) / escala)
        lado = "por encima" if x > 0 else "por debajo"
        q = {"a favor": f"La tendencia de {lapso} es de suba", "en contra": f"La tendencia de {lapso} es de baja",
             "neutral": f"Está casi pegado a su promedio: no hay una tendencia clara en {lapso}"}[lectura(pt)]
        out.append(_dato(id_, nombre, _p(x * 100), pt, pesos[id_],
                         f"El precio está {lado} de su promedio de {n} días ({_d(media)}). {q}."))
    if "d10" in pesos:
        dist("Contra su media de 10 días", m["ema"] * 9 / 11 + precio * 2 / 11, 10, .42, "los últimos días", "d10")
    if "d50" in pesos and m["m50"] is not None:
        dist("Contra su media de 50 días", m["m50"] + precio / 50, 50, .55, "las últimas semanas", "d50")
    if "d200" in pesos and m["m200"] is not None:
        dist("Contra su media de 200 días", m["m200"] + precio / 200, 200, .6, "los últimos meses", "d200")
    if "r63" in pesos and m["p63"]:
        x = precio / m["p63"] - 1
        pt = _n(math.log1p(x) / (s * math.sqrt(m["tri"])) / .95)
        out.append(_dato("r63", "Últimos 3 meses", _p(x * 100), pt, pesos["r63"],
                         f"{'Subió' if x > 0 else 'Bajó'} {_p(abs(x) * 100, signo=False)} en tres meses. Se compara con lo que este activo se "
                         f"mueve normalmente: {'es una suba fuerte para él' if pt >= 60 else 'es una baja fuerte para él' if pt <= 40 else 'para él es un movimiento común'}."))
    if "m12" in pesos and m["m12"] is not None:
        x = m["m12"]
        pt = _n(math.log1p(x) / (s * math.sqrt(m["n12"])))
        out.append(_dato("m12", "Último año (sin contar el último mes)", _p(x * 100), pt, pesos["m12"],
                         f"{'Subió' if x > 0 else 'Bajó'} {_p(abs(x) * 100, signo=False)}. El último mes se deja afuera porque suele tener "
                         "rebotes que confunden."))
    if "rsi" in pesos and len(m["rsi"]) > 30:
        x = _rsi(m["rsi"], precio)
        pt = _tabla(x, (20, 30, 45, 55, 65, 72, 80), (45, 42, 48, 58, 62, 45, 25))
        q = ("viene subiendo demasiado rápido y suele tomarse un descanso" if x > 72 else "viene muy golpeado: puede rebotar, pero la fuerza es de baja"
             if x < 30 else "la fuerza es normal")
        out.append(_dato("rsi", "Fuerza del movimiento (RSI)", _d(x, 0), pt, pesos["rsi"], f"De 0 a 100, mide la velocidad de las subas y las bajas. Hoy {q}."))
    return out


def _empresa(f: dict) -> list:
    """f: {nombre del múltiplo: valor}, ver datos.fundamentales.multiplos."""
    out = []
    v = f.get("Ventas vs. un año atrás")
    if v is not None and not f.get("_pesos"):       # en pesos, la inflación infla las ventas: no dice si crece
        pt = _tabla(v * 100, (-20, 0, 5, 10, 20, 40), (5, 35, 50, 62, 82, 95))
        out.append(_dato("ventas", "Ventas contra un año atrás", _p(v * 100), pt, 30,
                         {"a favor": "Vende bastante más que hace un año: el negocio crece.", "en contra": "Vende menos, o casi lo mismo, que hace un año: el negocio no crece.",
                          "neutral": "Crece, pero despacio."}[lectura(pt)]))
    v = f.get("Margen neto")
    if v is not None:
        pt = _tabla(v * 100, (-10, 0, 5, 10, 20, 35), (5, 20, 42, 58, 80, 95))
        out.append(_dato("margen", "Margen neto", _p(v * 100, signo=False), pt, 20,
                         (f"De cada 100 que vende le quedan {_d(v * 100, 1)} de ganancia." if v >= 0 else f"Pierde {_d(-v * 100, 1)} por cada 100 que vende.")
                         + {"a favor": " Es un margen alto.", "en contra": " Es poco: cualquier problema lo borra.", "neutral": " Es un margen normal."}[lectura(pt)]))
    v = f.get("ROE")
    if v is not None:
        pt = _tabla(v * 100, (0, 8, 12, 18, 25, 40), (10, 40, 52, 68, 82, 95))
        out.append(_dato("roe", "Ganancia sobre su capital (ROE)", _p(v * 100, signo=False), pt, 25,
                         f"Por cada 100 que pusieron los dueños gana {_d(v * 100, 1)} al año." +
                         {"a favor": " Usa muy bien la plata.", "en contra": " Rinde poco.", "neutral": " Es un rendimiento normal."}[lectura(pt)]))
    neta, dp = f.get("Deuda neta"), f.get("Deuda / patrimonio")
    if neta is not None and neta <= 0:
        out.append(_dato("deuda", "Deuda", "más caja que deuda", 90, 25, "Podría pagar toda su deuda hoy con la caja que tiene: aguanta mejor un mal momento."))
    elif dp is not None:
        pt = _tabla(dp, (0, .5, 1, 2, 4), (90, 72, 55, 35, 12))
        out.append(_dato("deuda", "Deuda / patrimonio", _d(dp), pt, 25, f"Debe {_d(dp)} por cada 1 que tiene propio." +
                         {"a favor": " Es poca deuda.", "en contra": " Es mucha: si suben las tasas o baja la ganancia, le pega fuerte.", "neutral": " Es una deuda normal."}[lectura(pt)]))
    return out


def _precio(f: dict, k: float) -> list:
    """k: precio que se prueba / precio de hoy."""
    out, pe, tip = [], f.get("P/E (12 meses)"), f.get("P/E típico de sus últimos años (aprox.)")
    if f.get("_pierde"):
        out.append(_dato("pe", "P/E", "pierde plata", 10, 60, "No tiene ganancias en el último año: no hay con qué justificar el precio más que la promesa a futuro."))
    elif pe and pe > 0 and not f.get("_aviso"):
        pe *= k
        pt = _tabla(pe, (8, 15, 20, 28, 40, 70), (88, 68, 55, 38, 20, 6))
        out.append(_dato("pe", "P/E (precio contra ganancia)", _d(pe, 1), pt, 35, f"Al precio de hoy se pagan {_d(pe, 1)} años de su ganancia." +
                         {"a favor": " Es barato.", "en contra": " Es caro: para justificarlo tiene que crecer mucho.", "neutral": " Es un precio normal."}[lectura(pt)]))
        if tip and tip > 0:
            r = pe / tip
            pt = _tabla(r, (.6, .8, 1, 1.2, 1.5), (92, 75, 52, 35, 12))
            out.append(_dato("pe_tipico", "Contra su propio P/E de siempre", f"{_d(pe, 1)} contra {_d(tip, 1)}", pt, 35,
                             {"a favor": "Está más barata de lo que suele estar.", "en contra": "Está más cara de lo que suele estar.",
                              "neutral": "Está casi al mismo precio de siempre."}[lectura(pt)]))
    y = f.get("Caja libre / precio")
    # la caja sola no dice si está cara: una empresa que invierte mucho (Pampa, 2026) la tiene negativa y daba 8 de 100
    if y is not None and out:
        y = y / k * 100
        pt = _tabla(y, (-2, 0, 2, 4, 6, 10), (8, 18, 38, 58, 74, 92))
        out.append(_dato("caja", "Caja libre / precio", _p(y, signo=False), pt, 30,
                         f"Por cada 100 que cuesta la empresa {'genera' if y >= 0 else 'quema'} {_d(abs(y), 1)} de plata libre por año." +
                         {"a favor": " Es mucho.", "en contra": " Es poco.", "neutral": " Es lo normal."}[lectura(pt)]))
    return out


def _contexto(x: dict) -> list:
    """x: números del mundo, del sector y, en las acciones argentinas, del riesgo país."""
    out, clase = [], x.get("clase")
    v = x.get("vix")
    if v is not None and clase != "oro":
        pt = _tabla(v, (12, 17, 20, 28, 40), (80, 62, 50, 25, 8))
        out.append(_dato("vix", "Miedo en Wall Street (VIX)", _d(v, 1), pt, 25, {"a favor": "El mercado está tranquilo, y eso acompaña a las acciones.",
                         "en contra": "Hay miedo: en estos momentos suele caer casi todo junto.", "neutral": "Hay algo de nervios, pero nada raro."}[lectura(pt)]))
    v = x.get("spy")
    if v is not None and clase != "oro":
        pt = _n(v["z"] / .6)
        out.append(_dato("spy", "La bolsa de EE.UU. (S&P 500)", f"{_p(v['dist'])} contra su media de 200", pt, 25,
                         {"a favor": "La bolsa viene en suba, y la mayoría de las acciones se mueve con ella.", "en contra": "La bolsa viene en baja y arrastra a la mayoría.",
                          "neutral": "La bolsa no tiene una dirección clara."}[lectura(pt)]))
    v = x.get("tasa")
    if v is not None:
        pt = _tabla(v["cambio"], (-.6, -.2, 0, .2, .6), (82, 62, 50, 38, 18))
        out.append(_dato("tasa", "Tasa de EE.UU. a 10 años", f"{_d(v['nivel'])}% ({v['cambio']:+.2f} en un mes)".replace(".", ","), pt, 40 if clase == "oro" else 20,
                         {"a favor": "La tasa baja: los bonos pagan menos y eso ayuda a los demás activos.", "en contra": "La tasa sube: los bonos pagan más y le compiten a los demás activos.",
                          "neutral": "La tasa casi no se movió en el último mes."}[lectura(pt)]))
    v = x.get("dxy")
    if v is not None and clase in ("oro", "cripto"):
        pt = _tabla(v, (-5, -1.5, 0, 1.5, 5), (85, 62, 50, 38, 15))
        out.append(_dato("dxy", "Dólar en el mundo", f"{_p(v)} en tres meses", pt, 40, {"a favor": "El dólar se debilita, y eso suele ayudar a este activo.",
                         "en contra": "El dólar se fortalece, y eso suele pesarle a este activo.", "neutral": "El dólar casi no se movió."}[lectura(pt)]))
    v = x.get("sector")
    if v is not None:
        pt = _n(v["dif"] / v["escala"])
        out.append(_dato("sector", f"Contra {v['nombre']}", f"{_p(v['dif'])} en tres meses", pt, 30,
                         {"a favor": "Le gana a las empresas parecidas: el interés es por ella y no solo por el sector.",
                          "en contra": "Rinde menos que las empresas parecidas: el mercado prefiere a otras.", "neutral": "Se mueve igual que las empresas parecidas."}[lectura(pt)]))
    v = x.get("riesgo_pais")
    if v is not None and clase == "argentina":
        pt = (_tabla(v["nivel"], (300, 600, 900, 1500, 2500), (80, 60, 45, 20, 5)) + _tabla(v["cambio"], (-25, -8, 0, 8, 25), (85, 62, 50, 38, 15))) / 2
        out.append(_dato("riesgo_pais", "Riesgo país", f"{_d(v['nivel'], 0)} ({_p(v['cambio'], 0)} en un mes)", pt, 50,
                         {"a favor": "Es bajo o viene bajando: los inversores confían más en la Argentina y eso empuja a estas acciones.",
                          "en contra": "Es alto o viene subiendo: los inversores salen de la Argentina y estas acciones lo sienten primero.",
                          "neutral": "No ayuda ni molesta por ahora."}[lectura(pt)]))
    return out


# ------------------------------------------------------------------ evaluación

def _parte(id_: str, datos: list, peso: float, nombre: str | None = None) -> dict | None:
    w = sum(x["peso"] for x in datos)
    if not datos or not w:
        return None
    pts = sum(x["puntos"] * x["peso"] for x in datos) / w
    buenos = sorted((x for x in datos if x["lectura"] == "a favor"), key=lambda x: -x["puntos"] * x["peso"])
    malos = sorted((x for x in datos if x["lectura"] == "en contra"), key=lambda x: (x["puntos"] - 100) * x["peso"])
    def lista(xs):
        return " y ".join(f"{x['nombre'][0].lower() + x['nombre'][1:] if x['nombre'][1:2].islower() else x['nombre']} ({x['valor']})" for x in xs[:2])
    razon = ". ".join(t for t in (f"A favor: {lista(buenos)}" if buenos else "", f"En contra: {lista(malos)}" if malos else "") if t) or "Nada se destaca: los datos están en valores normales"
    return {"id": id_, "nombre": nombre or PARTES[id_], "puntos": round(pts), "exacto": pts, "peso": peso, "razon": razon + ".",
            "datos": [{**x, "peso": round(x["peso"] / w * 100)} for x in datos]}


def evaluar(ins: dict, plazo: str, precio: float | None = None) -> dict:
    """{puntaje, exacto, partes} al precio dado (por defecto, el de hoy)."""
    precio = precio or ins["serie"]["ultimo"]
    f = ins.get("fundamentos") or {}
    empresa, valor = _empresa(f), _precio(f, precio / ins["serie"]["ultimo"])
    crudas = [("tendencia", _tendencia(ins["serie"], plazo, precio)), ("empresa", empresa if len(empresa) >= 2 else []),
              ("precio", valor), ("contexto", _contexto(ins.get("contexto") or {}))]
    partes = [p for p in (_parte(k, d, w) for (k, d), w in zip(crudas, PESOS[plazo])) if p]
    total = sum(p["peso"] for p in partes)
    exacto = sum(p["exacto"] * p["peso"] for p in partes) / total if total else 50.0
    for p in partes:
        p["peso"] = round(p["peso"] / total * 100, 1)
        p["suma"] = round(p["exacto"] * p["peso"] / 100, 1)
    return {"puntaje": round(exacto), "exacto": exacto, "partes": partes}


def cartel(puntaje: float) -> str:
    return "COMPRAR" if round(puntaje) >= COMPRAR else "VENDER" if round(puntaje) <= VENDER else "MANTENER"


def _precios_de_cambio(ins: dict, plazo: str, sh: float) -> dict:
    """El precio más cercano al que cambiaría cada cartel, si lo único que cambia es el precio."""
    u = ins["serie"]["ultimo"]
    hoy = cartel(evaluar(ins, plazo)["puntaje"])
    out = {}
    tope = min(max(2 * sh, .03), .8)
    for i in range(1, 61):
        for s in (1, -1):
            p = u * math.exp(s * tope * i / 60)
            c = cartel(evaluar(ins, plazo, p)["puntaje"])
            if c != hoy and c not in out:
                out[c] = round(p, 4)
        if len(out) == 2:
            break
    return out


def que_lo_cambiaria(ins: dict, plazo: str) -> list:
    """Cuánto cambiaría el puntaje si pasara cada cosa, rehaciendo la cuenta entera (nunca lo estima la IA)."""
    f, x, u = ins.get("fundamentos") or {}, ins.get("contexto") or {}, ins["serie"]["ultimo"]
    hoy, casos = evaluar(ins, plazo)["puntaje"], []

    def caso(que, fun=None, ctx=None, precio=None):
        n = evaluar({**ins, "fundamentos": {**f, **(fun or {})}, "contexto": {**x, **(ctx or {})}}, plazo, precio)["puntaje"]
        if abs(n - hoy) >= 2:
            casos.append({"que": que, "puntaje": n, "decision": cartel(n)})
    v = f.get("Ventas vs. un año atrás")
    if v is not None and not f.get("_pesos"):
        caso("Que las ventas dejen de crecer", {"Ventas vs. un año atrás": 0.0}) if v > .02 else caso("Que las ventas vuelvan a crecer 10%", {"Ventas vs. un año atrás": .1})
    m = f.get("Margen neto")
    if m is not None and m > 0:
        caso("Que gane la mitad por cada venta (y suba el P/E)", {"Margen neto": m / 2, "ROE": f["ROE"] / 2 if f.get("ROE") else None,
                                                                  "P/E (12 meses)": f["P/E (12 meses)"] * 2 if f.get("P/E (12 meses)") else None})
    if x.get("vix") is not None and x.get("clase") != "oro":
        caso("Que vuelva el miedo a Wall Street (VIX en 30)", ctx={"vix": 30.0}) if x["vix"] < 24 else caso("Que se calme Wall Street (VIX en 16)", ctx={"vix": 16.0})
    if x.get("riesgo_pais") and x.get("clase") == "argentina":
        n = x["riesgo_pais"]["nivel"]
        caso(f"Que el riesgo país suba a {_d(n * 1.4, 0)}", ctx={"riesgo_pais": {"nivel": n * 1.4, "cambio": 40.0}})
        caso(f"Que el riesgo país baje a {_d(n * .7, 0)}", ctx={"riesgo_pais": {"nivel": n * .7, "cambio": -30.0}})
    if x.get("tasa"):
        caso("Que la tasa de EE.UU. suba medio punto en un mes", ctx={"tasa": {"nivel": x["tasa"]["nivel"] + .5, "cambio": .5}})
        caso("Que la tasa de EE.UU. baje medio punto en un mes", ctx={"tasa": {"nivel": x["tasa"]["nivel"] - .5, "cambio": -.5}})
    p = max(.05, round(1.0 * desvio(ins["serie"], plazo) * 20) / 20) if plazo not in ("1d", "1s") else round(desvio(ins["serie"], plazo), 2) or .01
    p = min(p, .4)
    caso(f"Que el precio suba {_p(p * 100, 0, False)}", precio=u * (1 + p))
    caso(f"Que el precio baje {_p(p * 100, 0, False)}", precio=u * (1 - p))
    return sorted(casos, key=lambda c: -abs(c["puntaje"] - hoy))[:6]


def relacion(sh: float, s1: float, costo: float) -> tuple:
    """Hasta dónde poner el freno y el objetivo en ese plazo, y cuánto se gana por cada peso que se arriesga, con comisiones."""
    st, ob = 1 - math.exp(-max(.6 * sh, s1)), math.exp(1.5 * sh) - 1
    # el objetivo no pasa de 2 a 1 (ya con comisiones): en activos muy movidos daba +117% en un año y parecía una promesa
    ob = min(ob, (2 * (st * 100 + costo) + costo) / 100)
    return st, ob, (ob * 100 - costo) / (st * 100 + costo)


def un_plazo(ins: dict, plazo: str, costo: float) -> dict:
    nombre, _, dias = PLAZOS[plazo]
    m, u = ins["serie"], ins["serie"]["ultimo"]
    sh = desvio(m, plazo)
    q = [u * math.exp(x * sh) for x in CUANTILES[plazo]]
    ev = evaluar(ins, plazo)
    d = {"plazo": plazo, "nombre": nombre, "dias": dias, "puntaje": ev["puntaje"], "partes": [{k: v for k, v in p.items() if k != "exacto"} for p in ev["partes"]],
         "rango": {"bajo": round(q[0], 4), "alto": round(q[4], 4), "bajo_pct": round((q[0] / u - 1) * 100, 1), "alto_pct": round((q[4] / u - 1) * 100, 1)},
         "normal_pct": round((math.exp(sh) - 1) * 100, 1), "costo_pct": costo, "aviso": ""}
    d["rango"]["acierto"], d["rango"]["cola"] = acierto(ins.get("clase") or (ins.get("contexto") or {}).get("clase", ""), plazo)
    dec = cartel(ev["puntaje"])
    st, ob, ratio = relacion(sh, m["s1"], costo)
    d["_mov"] = (sh, m["s1"])
    if dec == "COMPRAR" and ratio < MIN_RATIO:
        dec = "MANTENER"
        d["aviso"] = (f"El puntaje alcanza para COMPRAR, pero en {nombre} se mueve normalmente {_p(d['normal_pct'], signo=False)} y la comisión de comprar "
                      f"y vender cuesta {_p(costo, signo=False)}: se come buena parte de lo que se podría ganar.")
    d["decision"] = dec
    if dec == "COMPRAR":
        d.update(entrada=round(u, 4), stop=round(u * (1 - st), 4), objetivo=round(u * (1 + ob), 4), stop_pct=round(st * 100, 1),
                 objetivo_pct=round(ob * 100, 1), ratio=round(ratio, 1))
    d["si_pasa"] = que_lo_cambiaria(ins, plazo)
    d["cambia"] = _precios_de_cambio(ins, plazo, sh)
    if ratio < MIN_RATIO:       # la comisión no deja llegar a COMPRAR en este plazo, con ningún puntaje: Galicia a un día decía "pasaría a MANTENER" y ya lo era
        for c in d["si_pasa"]:
            c["decision"] = "MANTENER" if c["decision"] == "COMPRAR" else c["decision"]
        d["cambia"] = {c: v for c, v in d["cambia"].items() if c not in ("COMPRAR", dec)}
    todos = [(x["puntos"], x["peso"] * p["peso"], x, p["nombre"]) for p in ev["partes"] for x in p["datos"]]
    d["a_favor"] = [{"nombre": x["nombre"], "valor": x["valor"], "porque": x["porque"]} for pt, w, x, _ in sorted(todos, key=lambda t: -(t[0] - 50) * t[1]) if pt >= 60][:3]
    d["en_contra"] = [{"nombre": x["nombre"], "valor": x["valor"], "porque": x["porque"]} for pt, w, x, _ in sorted(todos, key=lambda t: (t[0] - 50) * t[1]) if pt <= 40][:3]
    d["resumen"] = _resumen(d)
    d["simple"] = en_simple(d)
    return d


def _resumen(d: dict) -> str:
    """En una o dos oraciones, por qué salió ese cartel (sin IA): lo que más suma y lo que más frena, según lo que pesa en ese plazo."""
    if not d["partes"]:
        return "Faltan datos para evaluarlo."
    ps = sorted(d["partes"], key=lambda p: (p["puntos"] - 50) * p["peso"])
    suma, frena = [p for p in ps[::-1] if p["puntos"] >= 60][:1], [p for p in ps if p["puntos"] <= 45][:1]
    t = f"A {d['nombre']} suma {d['puntaje']} de 100. "
    cosas = [f"lo que más empuja a favor es {x['nombre'].lower()} ({x['puntos']})" for x in suma] + [f"lo que más frena es {x['nombre'].lower()} ({x['puntos']})" for x in frena]
    q = " y ".join(cosas) or "ninguna parte se destaca, ni a favor ni en contra"
    return t + q[0].upper() + q[1:] + "." + (" " + d["aviso"] if d["aviso"] else "")


# ------------------------------------------------------------------ el resumen para quien no conoce el tema

SIMPLE = {  # dato: (si juega a favor, si juega en contra), sin siglas ni palabras técnicas
    "d10": ("Viene subiendo en los últimos días", "Viene bajando en los últimos días"), "d50": ("El precio sube hace semanas", "El precio baja hace semanas"),
    "d200": ("El precio sube hace meses", "El precio baja hace meses"), "rsi": ("Sube con buena fuerza", "Subió demasiado rápido"),
    "roe": ("Le saca mucho provecho a su plata", "Le saca poco provecho a su plata"), "pe_tipico": ("Está más barata que de costumbre", "Está más cara que de costumbre"),
    "vix": ("El mercado está tranquilo", "Hay miedo en el mercado"), "spy": ("La bolsa de EE.UU. está en suba", "La bolsa de EE.UU. está en baja"),
    "tasa": ("Bajan las tasas en EE.UU.", "Suben las tasas en EE.UU."), "dxy": ("El dólar pierde fuerza en el mundo", "El dólar gana fuerza en el mundo"),
    "sector": ("Le gana a las empresas parecidas", "Rinde menos que las empresas parecidas"), "riesgo_pais": ("El riesgo país ayuda", "El riesgo país preocupa")}


def _simple(x: dict) -> str:
    if x.get("simple"):          # los bonos traen su propia frase
        return x["simple"]
    bien, v = x["lectura"] == "a favor", x["valor"]
    menos = v.startswith("-")
    num = v.lstrip("+-")
    if x["id"] == "r63":
        return f"{'Subió' if bien else 'Bajó'} {num} en tres meses"
    if x["id"] == "m12":
        return f"{'Subió' if bien else 'Bajó'} {num} en un año, sin contar el último mes"
    if x["id"] == "ventas":
        return f"Vende {num} {'menos' if menos else 'más'} que hace un año" if bien or menos else "Vende casi lo mismo que hace un año"
    if x["id"] == "margen":
        return f"De cada $100 que vende, gana ${num.rstrip('%').split(',')[0]}" if bien else "Pierde plata con lo que vende" if menos else "Gana muy poco con lo que vende"
    if x["id"] == "deuda":
        return ("Tiene más plata guardada que deudas" if "caja" in v else "Tiene pocas deudas") if bien else "Tiene muchas deudas"
    if x["id"] == "pe":
        return "Está barata para lo que gana" if bien else "Todavía no gana plata" if "pierde" in v else "Está cara para lo que gana"
    if x["id"] == "caja":
        return "Le sobra mucha plata cada año" if bien else "Gasta más de lo que le entra" if menos else "Le sobra poca plata cada año"
    return SIMPLE[x["id"]][0 if bien else 1]


IMPORTA = {  # dato: (por qué importa si juega a favor, si juega en contra)
    "d10": ("Por ahora hay más ganas de comprar que de vender.", "Por ahora hay más ganas de vender que de comprar."),
    "d50": ("Por ahora hay más ganas de comprar que de vender.", "Por ahora hay más ganas de vender que de comprar."),
    "d200": ("Los que compraron este año, en general, vienen ganando.", "Los que compraron este año, en general, vienen perdiendo."),
    "r63": ("Es una suba fuerte para lo que suele moverse.", "Es una caída fuerte para lo que suele moverse."),
    "m12": ("La suba viene de hace rato, no es de unos días.", "La caída viene de hace rato, no es de unos días."),
    "rsi": ("La suba es pareja, sin exagerar.", "Después de subir tan rápido suele frenar."),
    "ventas": ("Un negocio que crece tiene más con qué ganar mañana.", "Si no crece, le cuesta más ganar mañana."),
    "margen": ("Le queda resto para aguantar un mal año.", "Cualquier problema la deja sin ganancia."),
    "roe": ("Con poca plata de los dueños genera mucha ganancia.", "La plata de los dueños rinde poco ahí adentro."),
    "deuda": ("Aguanta mejor un mal momento.", "Si baja la ganancia, la deuda aprieta."),
    "pe_tipico": ("Se la compara con sus propios últimos años.", "Se la compara con sus propios últimos años."),
    "caja": ("La puede usar para crecer, pagar deudas o repartir.", "Le cuesta más crecer o pagar deudas."),
    "vix": ("Con calma, las acciones suelen sufrir menos sustos.", "Con miedo, suele caer casi todo junto."),
    "spy": ("Cuando la bolsa sube, empuja a la mayoría.", "Cuando la bolsa baja, arrastra a la mayoría."),
    "tasa": ("Los bonos pagan menos y le compiten menos.", "Los bonos pagan más y le compiten más."),
    "dxy": ("Eso suele ayudar a este activo.", "Eso suele pesarle a este activo."),
    "sector": ("El interés es por ella, no solo por su rubro.", "El mercado hoy prefiere a sus competidoras."),
    "riesgo_pais": ("Hay más confianza en la Argentina.", "Hay menos confianza en la Argentina.")}


def _importa(x: dict) -> str:
    if x.get("importa"):
        return x["importa"]
    if x["id"] == "pe":
        if "pierde" in x["valor"]:
            return "Se paga por lo que podría ganar más adelante."
        return f"Tardaría unos {x['valor'].split(',')[0]} años en ganar lo que cuesta hoy."
    return IMPORTA[x["id"]][0 if x["lectura"] == "a favor" else 1]


def _y(xs: list) -> str:
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " y " + xs[-1]


def en_simple(d: dict, frases: dict | None = None, aviso: str = "") -> dict:
    """Lo primero que se ve: por qué salió ese cartel, en criollo, y hasta tres motivos de cada lado."""
    partes = [p for p in d["partes"] if p["peso"] >= 10] or d["partes"]
    frases = frases or {"empresa": ("la empresa anda bien", "la empresa no pasa un buen momento"), "precio": ("la acción está barata", "la acción está cara"),
              "tendencia": ("el precio viene en suba", "el precio viene en baja"), "contexto": ("el mercado acompaña", "el mercado juega en contra")}
    orden = sorted(partes, key=lambda p: -abs(p["puntos"] - 50) * p["peso"])
    bien, mal = [frases[p["id"]][0] for p in orden if p["puntos"] >= 60], [frases[p["id"]][1] for p in orden if p["puntos"] <= 40]
    if bien and mal:
        t = f"{_y(bien)}, pero {_y(mal)}."
    elif bien or mal:
        t = f"{_y(bien or mal)}, y nada juega fuerte {'en contra' if bien else 'a favor'}."
    else:
        t = "no hay nada que se destaque, ni para bien ni para mal."
    c = d["decision"]
    if aviso:
        t += f" {aviso} Por eso el cartel es MANTENER."
    elif d["aviso"]:
        t += f" Los datos alcanzarían para COMPRAR, pero en {d['nombre']} se mueve tan poco que la comisión se llevaría buena parte de la ganancia. Por eso el cartel es MANTENER."
    else:
        t += {"COMPRAR": " Sumando todo, lo bueno pesa más que lo malo: por eso el cartel es COMPRAR.",
              "VENDER": " Sumando todo, lo malo pesa más que lo bueno: por eso el cartel es VENDER.",
              "MANTENER": " Lo bueno no alcanza para comprar y lo malo no alcanza para vender: por eso el cartel es MANTENER."}[c]

    def motivos(signo):
        cual = "a favor" if signo > 0 else "en contra"
        xs = sorted([((x["puntos"] - 50) * signo * x["peso"] * p["peso"], p["id"], x) for p in partes for x in p["datos"] if x["lectura"] == cual],
                    key=lambda t: -t[0])
        elegidos, vistas = [], set()
        for vuelta in (0, 1):          # primero uno de cada parte, para no repetir tres veces lo mismo
            for w, pid, x in xs:
                if len(elegidos) < 3 and x not in elegidos and (vuelta or pid not in vistas):
                    elegidos.append(x)
                    vistas.add(pid)
        return [{"que": _simple(x), "porque": _importa(x)} for x in elegidos]
    return {"texto": t[0].upper() + t[1:], "favor": motivos(1), "contra": motivos(-1)}


def riesgo(larga: pd.Series | None, spy: pd.Series | None, ins: dict, extra: dict | None = None) -> dict:
    """Qué tan riesgoso es el activo. No suma ni resta puntos: dice cuánto se puede perder, no si conviene."""
    m = ins["serie"]
    vol = (math.exp(desvio(m, "1a")) - 1) * 100
    nivel = "BAJO" if vol < 18 else "MEDIO" if vol < 32 else "ALTO" if vol < 55 else "MUY ALTO"
    datos = [{"nombre": "Cuánto se mueve en un año normal", "valor": f"±{_p(vol, 0, False)}",
              "porque": f"Es la medida principal del riesgo. Para comparar: la bolsa de EE.UU. se mueve unos 17% en un año normal. Por eso el riesgo es {nivel}."},
             {"nombre": "Cuánto se mueve en un día normal", "valor": f"±{_p((math.exp(m['s1']) - 1) * 100, 1, False)}",
              "porque": "Si un día cae menos que esto, es ruido y no una señal."}]
    c = larga.dropna() if larga is not None else pd.Series(dtype=float)
    if len(c) > 200:
        cc = c / c.cummax() - 1
        piso = cc.idxmin()
        techo = c[:piso].idxmax()
        anos = max(1, round((c.index[-1] - c.index[0]).days / 365.25))
        vuelta = c[piso:][c[piso:] >= c[techo]]
        q = f"y volvió a ese precio {_lapso((vuelta.index[0] - techo).days)} después del máximo" if len(vuelta) else "y todavía no volvió a ese precio"
        datos.append({"nombre": f"Peor caída en {anos} año{'s' if anos > 1 else ''}", "valor": _p(cc.min() * 100, 0),
                      "porque": f"Quien compró en el peor momento ({techo:%m/%Y}) llegó a perder eso ({piso:%m/%Y}), {q}. Puede volver a pasar."})
        dd = c.pct_change()
        datos.append({"nombre": "Peor día", "valor": _p(dd.min() * 100, 0), "porque": f"Fue el {dd.idxmin():%d/%m/%Y}. En un día así el precio puede pasar de largo el stop."})
        datos.append({"nombre": "Distancia a su máximo", "valor": _p((c.iloc[-1] / c.max() - 1) * 100, 0),
                      "porque": f"Su máximo del período fue {_d(c.max())} ({c.idxmax():%m/%Y})."})
        if spy is not None and len(spy) > 200:
            j = pd.concat([c, spy], axis=1, keys=["a", "b"], sort=True).dropna().pct_change().dropna().tail(504)
            if len(j) > 200 and j["b"].var() > 0:
                b = float(j["a"].cov(j["b"]) / j["b"].var())
                if b > .15:
                    datos.append({"nombre": "Cuando la bolsa de EE.UU. cae 10%", "valor": f"suele caer {_d(b * 10, 0)}%",
                                  "porque": f"Se midió con los últimos dos años (beta {_d(b, 1)}). " + (
                                      "Es solo la parte que viene de afuera: lo propio de la Argentina suele mover más estas acciones." if ins.get("clase") == "argentina" else
                                      "Es solo la parte que comparte con la bolsa: tiene caídas propias mucho más grandes." if ins.get("clase") == "cripto" else
                                      "Amplifica las caídas." if b > 1.2 else "Suele caer menos que la bolsa." if b < .8 else "Se mueve parecido a la bolsa.")})
    for x in (extra or {}).get("datos", []):
        datos.append(x)
    return {"nivel": nivel, "volatilidad": round(vol, 1), "datos": datos}


def historia(c: pd.Series | None, moneda: str, nombre: str = "", anos: int = 5, negocio: bool = True) -> dict | None:
    """El precio de hoy contra el de los últimos años: promedio, máximo y mínimo. Informa, no suma ni resta puntos: hasta 6 meses, haber caído mucho
    casi no cambió lo que pasó después. None con menos de dos años de precios: no hay historia con qué comparar."""
    c = c.dropna() if c is not None else pd.Series(dtype=float)
    if len(c):
        c = c[c.index > c.index[-1] - pd.DateOffset(years=anos)]
    if len(c) < 400 or (c.index[-1] - c.index[0]).days < 700:
        return None
    hoy, prom, alto, bajo = float(c.iloc[-1]), float(c.mean()), float(c.max()), float(c.min())
    n = max(2, round((c.index[-1] - c.index[0]).days / 365.25))
    dif, techo = (hoy / prom - 1) * 100, (hoy / alto - 1) * 100
    donde = "abajo" if dif <= -5 else "arriba" if dif >= 5 else "cerca"
    p = lambda x: f"{moneda} {_d(x, 4 if hoy < 5 else 2 if hoy < 1000 else 0)}"  # noqa: E731
    titulo = {"abajo": f"Está {_d(-dif, 0)}% por debajo de su precio histórico", "arriba": f"Está {_d(dif, 0)}% por encima de su precio histórico",
              "cerca": "Está cerca de su precio histórico"}[donde]
    texto = (f"{nombre + ': h' if nombre else 'H'}oy vale {p(hoy)}. En los últimos {n} años valió {p(prom)} en promedio. "
             + (f"Su máximo fue {p(alto)} ({c.idxmax():%m/%Y}): está {_d(-techo, 0)}% más abajo." if techo <= -1 else "Está en su precio más alto de ese tiempo."))
    ojo = {"abajo": "Que esté por debajo no asegura que suba: puede seguir bajando.", "cerca": "",
           "arriba": "Que esté por encima no quiere decir que esté caro" + (": si el negocio crece, el precio suele subir con los años." if negocio else ", ni que vaya a bajar.")}[donde]
    return {"donde": donde, "titulo": titulo, "texto": texto, "ojo": (ojo + " No cambia el puntaje.").strip(), "anos": n, "hoy": hoy, "promedio": prom,
            "maximo": alto, "minimo": bajo, "vs_promedio": round(dif, 1), "vs_maximo": round(techo, 1)}


def _lapso(dias: int) -> str:
    return f"{dias} días" if dias < 60 else f"{round(dias / 30.4)} meses" if dias < 700 else f"{_d(dias / 365.25, 1)} años"


# con IA real, "Contra su sector (XLK): -22,4%" terminaba contado como "el sector cayó 22,4%"
_ACLARA = {"sector": " (es la DIFERENCIA: cuánto más o menos rindió el activo que su sector; NO es lo que subió o bajó el sector)"}


def texto(p: dict, rg: dict, sim: str = "US$") -> str:
    """El resultado ya calculado, para que la IA lo explique."""
    t = [f"## EVALUACIÓN YA CALCULADA POR LA PÁGINA (a {p['nombre']}): {p['decision']}, {p['puntaje']} de 100",
         "La calculó una regla fija y no se cambia. Tu trabajo es explicar POR QUÉ, con los datos."]
    for x in p["partes"]:
        t.append(f"- {x['nombre']}: {x['puntos']}/100, pesa {x['peso']:.0f}%")
        t += [f"  - {y['nombre']}: {y['valor']}{_ACLARA.get(y['id'], '')} → {y['puntos']}/100 ({y['lectura']})" for y in x["datos"]]
    if p["aviso"]:
        t.append("- " + p["aviso"])
    r = p["rango"]
    t.append(f"- Rango en el que termina {r['acierto'].lower()}: de {sim} {r['bajo']:,.2f} ({r['bajo_pct']:+.1f}%) a {sim} {r['alto']:,.2f} ({r['alto_pct']:+.1f}%).")
    if p.get("stop"):
        t.append(f"- Niveles: entrada {sim} {p['entrada']:,.2f}, stop {sim} {p['stop']:,.2f} (-{p['stop_pct']}%), objetivo {sim} {p['objetivo']:,.2f} (+{p['objetivo_pct']}%).")
    for c, v in p["cambia"].items():
        t.append(f"- Con el resto igual, pasaría a {c} cerca de {sim} {v:,.2f}.")
    t += [f"- Cuenta hecha por la página: {c['que'][0].lower() + c['que'][1:]} → {c['puntaje']} puntos ({c['decision']})." for c in p["si_pasa"]]
    t.append(f"- Riesgo {rg['nivel']}: " + "; ".join(f"{x['nombre'].lower()}: {x['valor']}" for x in rg["datos"]) + ".")
    return "\n".join(t) + "\n"
