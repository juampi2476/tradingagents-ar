"""Portafolio: carga (archivo del broker, texto, IOL), valuación y optimización de Markowitz.

Todo se mide en DÓLARES CCL (precio en pesos / CCL), que es lo que importa en Argentina:
en pesos casi todo "gana" por inflación.
"""
from __future__ import annotations

import io
import re

import numpy as np
import pandas as pd
import requests

from .datos import mercado
from .instrumentos import CEDEARS, LOCALES_ADR, LOCALES_SIN_ADR, resolver

# ------------------------------------------------------------------ lectura

COL_TICKER = ["ticker", "símbolo", "simbolo", "especie", "instrumento", "activo", "código", "codigo", "symbol", "titulo", "título"]
COL_CANT = ["cantidad", "nominales", "tenencia", "cant", "qty", "cantidad disponible", "valor nominal", "vn", "unidades"]
COL_VALOR = ["valorizado", "valuación", "valuacion", "monto", "total", "valor actual", "importe", "valor"]
COL_COSTO = ["precio promedio", "ppc", "costo promedio", "precio promedio de compra", "precio de compra", "p. promedio",
             "precio compra", "costo unitario", "pcio. promedio", "promedio", "costo"]
COL_PRECIO = ["último precio", "ultimo precio", "precio", "cotización", "cotizacion", "último", "ultimo"]
EFECTIVO = {"$": "ARS", "PESOS": "ARS", "ARS": "ARS", "CAUCION": "ARS", "US$": "USD", "USD": "USD",
            "DOLARES": "USD", "DÓLARES": "USD", "MEP": "USD", "DOLAR MEP": "USD", "USD MEP": "USD"}
RE_TICKER = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s).strip().lower())


def _ticker(valor) -> str | None:
    t = str(valor).strip().upper().replace(".BA", "")
    t = re.split(r"[\s\-–(/|]+", t)[0] if t else ""
    return t if RE_TICKER.match(t) else None


def _numero(v) -> float | None:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    if isinstance(v, (int, float, np.number)):
        return float(v)
    s = str(v).strip().replace("$", "").replace("US", "").replace(" ", "")
    if not s:
        return None
    # formato argentino 1.234,56 -> 1234.56
    if "," in s and s.rfind(",") > s.rfind("."):
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):  # 28.000 o 1.234.567: punto de miles argentino
        s = s.replace(".", "")
    else:
        s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _buscar_col(columnas, opciones):
    nc = [_norm(c) for c in columnas]
    for op in opciones:
        for i, c in enumerate(nc):
            if c == op:
                return columnas[i]
    for op in opciones:
        for i, c in enumerate(nc):
            if op in c:
                return columnas[i]
    return None


def leer_texto(texto: str) -> tuple[list, dict]:
    """'AAPL 10', 'GGAL, 200', '10 MELI', 'pesos 150000' (una por línea)."""
    pos, ef = {}, {}
    for linea in texto.splitlines():
        partes = [p for p in re.split(r"[\s,;:\t=]+", linea.strip()) if p]
        if len(partes) < 2:
            continue
        nums = [p for p in partes if _numero(p) is not None and not RE_TICKER.match(p.upper())]
        txts = [p for p in partes if p not in nums]
        if not nums or not txts:
            continue
        nombre, cant = " ".join(t for t in txts if t != "@").upper(), _numero(nums[0])
        if nombre in EFECTIVO:
            ef[EFECTIVO[nombre]] = ef.get(EFECTIVO[nombre], 0) + cant
            continue
        t = _ticker(txts[0])
        if t and cant:
            p = pos.setdefault(t, {"ticker": t, "cantidad": 0.0})
            costo = _numero(nums[1]) if len(nums) > 1 else None
            if costo:  # precio promedio ponderado si el activo aparece dos veces
                previo = p.get("costo")
                p["costo"] = costo if not previo else (previo * p["cantidad"] + costo * cant) / (p["cantidad"] + cant)
            p["cantidad"] += cant
    return list(pos.values()), ef


def leer_archivo(contenido: bytes, nombre: str) -> tuple[list, dict]:
    """Excel o CSV exportado por el broker (Cocos, Balanz, IOL, etc.). Detecta las columnas solo."""
    nombre = nombre.lower()
    hojas = []
    if nombre.endswith((".xlsx", ".xls")):
        hojas = list(pd.read_excel(io.BytesIO(contenido), sheet_name=None, header=None).values())
    else:
        txt = contenido.decode("utf-8-sig", errors="ignore")
        if "\n" in txt and not any(s in txt.splitlines()[0] for s in (",", ";", "\t")):
            return leer_texto(txt)
        hojas = [pd.read_csv(io.StringIO(txt), sep=None, engine="python", header=None)]
    pos, ef = {}, {}
    for crudo in hojas:
        crudo = crudo.dropna(how="all")
        # la fila de encabezado es la primera que tiene una columna de ticker y una de cantidad
        enc = None
        for i in range(min(25, len(crudo))):
            fila = [str(x) for x in crudo.iloc[i].tolist()]
            if _buscar_col(fila, COL_TICKER) and (_buscar_col(fila, COL_CANT) or _buscar_col(fila, COL_VALOR)):
                enc = i
                break
        if enc is None:
            continue
        df = crudo.iloc[enc + 1:].copy()
        df.columns = [str(x) for x in crudo.iloc[enc].tolist()]
        ct, cc = _buscar_col(df.columns, COL_TICKER), _buscar_col(df.columns, COL_CANT)
        ck = _buscar_col(df.columns, COL_COSTO)
        cv = _buscar_col(df.columns, COL_VALOR)
        cp = _buscar_col([c for c in df.columns if c != ck], COL_PRECIO)
        if cv == ck:
            cv = _buscar_col([c for c in df.columns if c != ck], COL_VALOR)
        for _, f in df.iterrows():
            crudo_t = str(f.get(ct, "")).strip().upper()
            cant = _numero(f.get(cc)) if cc else None
            valor = _numero(f.get(cv)) if cv else None
            if crudo_t in EFECTIVO or crudo_t.startswith(("PESOS", "DOLAR", "DÓLAR")):
                mon = EFECTIVO.get(crudo_t, "USD" if "DOL" in crudo_t or "DÓL" in crudo_t else "ARS")
                ef[mon] = ef.get(mon, 0) + (valor or cant or 0)
                continue
            t = _ticker(crudo_t)
            if not t or not (cant or valor):
                continue
            p = pos.setdefault(t, {"ticker": t, "cantidad": 0.0})
            p["cantidad"] += cant or 0
            if valor:
                p["valor_informado"] = p.get("valor_informado", 0) + valor
            if cp and _numero(f.get(cp)):
                p["precio_informado"] = _numero(f.get(cp))
            if ck and _numero(f.get(ck)):
                p["costo"] = _numero(f.get(ck))
    return list(pos.values()), ef


def importar_iol(usuario: str, clave: str) -> tuple[list, dict]:
    """Trae la tenencia de InvertirOnline con su API oficial. La clave no se guarda."""
    r = requests.post("https://api.invertironline.com/token", timeout=30,
                      data={"username": usuario, "password": clave, "grant_type": "password"})
    if r.status_code != 200:
        raise ValueError("IOL rechazó el usuario o la clave (¿tenés habilitada la API en tu cuenta de IOL?).")
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    p = requests.get("https://api.invertironline.com/api/v2/portafolio/argentina", headers=h, timeout=30)
    if p.status_code != 200:
        raise ValueError(f"IOL no devolvió el portafolio ({p.status_code}).")
    pos = []
    for a in p.json().get("activos", []):
        t = a.get("titulo", {}) or {}
        tick = _ticker(t.get("simbolo", ""))
        if not tick:
            continue
        pos.append({"ticker": tick, "cantidad": float(a.get("cantidad") or 0),
                    "valor_informado": float(a.get("valorizado") or 0) or None,
                    "precio_informado": float(a.get("ultimoPrecio") or 0) or None,
                    "costo": float(a.get("ppc") or 0) or None,
                    "tipo_iol": t.get("tipo"), "descripcion": t.get("descripcion")})
    ef = {}
    try:
        e = requests.get("https://api.invertironline.com/api/v2/estadocuenta", headers=h, timeout=30).json()
        for c in e.get("cuentas", []):
            mon = "USD" if "dolar" in str(c.get("moneda", "")).lower() else "ARS"
            ef[mon] = ef.get(mon, 0) + float(c.get("disponible") or 0)
    except Exception:  # noqa: BLE001
        pass
    return pos, ef


# ------------------------------------------------------------------ valuación

def _tipo(ticker: str) -> str:
    if ticker in CEDEARS:
        return "cedear"
    if ticker in LOCALES_ADR or ticker in LOCALES_SIN_ADR:
        return "local"
    if re.match(r"^(AL|GD|AE|TX|TZ|TV|BPO|BA|PR|DICP|PARP|CUAP|S\d|X\d|T\d)", ticker):
        return "bono"
    return "otro"


def valuar(posiciones: list, efectivo: dict, hasta: str) -> dict:
    ccl_s = mercado.serie_ccl(hasta, 30)
    ccl = float(ccl_s.iloc[-1]) if ccl_s is not None and len(ccl_s) else None
    filas, sin_precio = [], []
    for p in posiciones:
        t = p["ticker"]
        tipo = _tipo(t)
        df = mercado.precios(f"{t}.BA", hasta, 15)
        precio = float(df["Close"].iloc[-1]) if not df.empty else p.get("precio_informado")
        if p.get("valor_informado"):
            valor = float(p["valor_informado"])
        elif precio:
            valor = p["cantidad"] * precio / (100 if tipo == "bono" and precio > 1000 else 1)
        else:
            sin_precio.append(t)
            continue
        fila = {"ticker": t, "tipo": tipo, "cantidad": p["cantidad"], "precio": precio,
                "valor_ars": round(valor, 2), "valor_usd": round(valor / ccl, 2) if ccl else None}
        if p.get("costo"):
            div = 100 if tipo == "bono" and precio and precio > 1000 else 1
            invertido = p["cantidad"] * p["costo"] / div
            fila.update({"costo": p["costo"], "invertido_ars": round(invertido, 2),
                         "ganancia_ars": round(valor - invertido, 2),
                         "ganancia_pct": round((valor / invertido - 1) * 100, 2) if invertido else None})
        filas.append(fila)
    total_tit = sum(f["valor_ars"] for f in filas)
    ef_ars = float(efectivo.get("ARS", 0) or 0) + float(efectivo.get("USD", 0) or 0) * (ccl or 0)
    total = total_tit + ef_ars
    for f in filas:
        f["peso"] = round(f["valor_ars"] / total, 4) if total else 0
    filas.sort(key=lambda f: -f["valor_ars"])
    return {"fecha": hasta, "ccl": ccl, "posiciones": filas, "efectivo": efectivo,
            "efectivo_ars": round(ef_ars, 2), "total_ars": round(total, 2),
            "total_usd": round(total / ccl, 2) if ccl else None, "sin_precio": sin_precio}


# ------------------------------------------------------------------ optimización (Markowitz en USD CCL)

def _retornos_usd(tickers: list, hasta: str, dias: int = 730) -> pd.DataFrame:
    ccl = mercado.serie_ccl(hasta, dias + 10)
    series = {}
    for t in tickers:
        df = mercado.precios(f"{t}.BA", hasta, dias)
        if df.empty or ccl is None or ccl.empty:
            continue
        j = pd.concat([df["Close"], ccl], axis=1, keys=["p", "c"]).ffill().dropna()
        j = j[j.index.isin(df.index)]
        if len(j) > 120:
            series[t] = j["p"] / j["c"]
    if not series:
        return pd.DataFrame()
    precios = pd.DataFrame(series).sort_index()
    # un activo poco líquido que no operó un día no debe borrar ese día para toda la cartera:
    # se usa su último precio (hasta 5 ruedas); antes de que empiece a cotizar queda vacío
    precios = precios.ffill(limit=5).dropna()
    r = np.log(precios).diff().dropna()
    # descartar días con saltos absurdos (errores de datos)
    return r[(r.abs() < 0.35).all(axis=1)]


def optimizar(valuacion: dict, hasta: str, tasa_libre: float = 0.04, peso_max: float = 0.40,
              n_frontera: int = 30) -> dict:
    from scipy.optimize import minimize

    pos = [p for p in valuacion["posiciones"] if p["tipo"] in ("cedear", "local", "otro")]
    tickers = [p["ticker"] for p in pos]
    from . import metodos as M
    R_largo = _retornos_usd(tickers, hasta, 1825)
    R = R_largo.tail(504)
    if R.shape[1] < 2:
        return {"error": "Hacen falta al menos 2 acciones o CEDEARs con 6 meses de historia para optimizar."}
    tickers = list(R.columns)
    n = len(tickers)
    mu = R.mean().values * 252
    cov = R.cov().values * 252
    peso_max = max(peso_max, 1.0 / n + 1e-6)
    limites = [(0.0, peso_max)] * n
    suma1 = {"type": "eq", "fun": lambda w: w.sum() - 1}
    w0 = np.ones(n) / n

    def vol(w):
        return float(np.sqrt(w @ cov @ w))

    def ret(w):
        return float(w @ mu)

    def resolver_(obj, extra=()):
        r = minimize(obj, w0, method="SLSQP", bounds=limites, constraints=[suma1, *extra],
                     options={"maxiter": 500, "ftol": 1e-10})
        return np.clip(r.x, 0, 1) / np.clip(r.x, 0, 1).sum()

    w_minvar = resolver_(vol)
    w_sharpe = resolver_(lambda w: -(ret(w) - tasa_libre) / max(vol(w), 1e-9))
    valores = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in tickers}
    tot = sum(valores.values())
    w_actual = np.array([valores[t] / tot for t in tickers]) if tot else w0
    # mismo riesgo que hoy, máximo retorno posible
    v_act = vol(w_actual)
    w_mismo_riesgo = resolver_(lambda w: -ret(w), [{"type": "ineq", "fun": lambda w: v_act - vol(w)}])

    frontera = []
    r_min, r_max = ret(w_minvar), ret(resolver_(lambda w: -ret(w)))
    for objetivo in np.linspace(r_min, r_max, n_frontera):
        w = resolver_(vol, [{"type": "eq", "fun": lambda w, o=objetivo: ret(w) - o}])
        frontera.append({"vol": round(vol(w) * 100, 2), "ret": round(ret(w) * 100, 2)})

    rng = np.random.default_rng(7)
    nube = []
    for _ in range(1200):
        w = rng.dirichlet(np.ones(n) * 0.6)
        if w.max() <= peso_max + 1e-9:
            nube.append({"vol": round(vol(w) * 100, 2), "ret": round(ret(w) * 100, 2),
                         "sharpe": round((ret(w) - tasa_libre) / vol(w), 2)})

    def cartera(nombre, w):
        return {"nombre": nombre, "pesos": {t: round(float(x), 4) for t, x in zip(tickers, w)},
                "ret": round(ret(w) * 100, 2), "vol": round(vol(w) * 100, 2),
                "sharpe": round((ret(w) - tasa_libre) / max(vol(w), 1e-9), 2)}

    carteras = [cartera("Actual", w_actual), cartera("Mínima varianza", w_minvar),
                cartera("Máximo Sharpe", w_sharpe), cartera("Mismo riesgo, más retorno", w_mismo_riesgo)]

    # métodos robustos de los papers (López de Prado et al. 2025; Butler y Kwon 2022)
    X = R_largo.values
    theta = M.ipo_entrenar(X, 0, len(X)) if len(X) >= 504 else None
    robustos = M.pesos_metodos(R, tasa_libre, peso_max, X, theta, incluir_ipo=theta is not None)
    robustos.pop("Markowitz clásico", None)  # es el mismo "Máximo Sharpe" de arriba
    for nombre, w in robustos.items():
        c = cartera(nombre, w)
        c["metodo"] = True
        c["descripcion"] = M.DESCRIPCION[nombre]
        carteras.append(c)
    _, info_ruido = M.covarianza_limpia(R)
    _, grupos = M.nco(mu, M.covarianza_limpia(R)[0], tasa_libre, peso_max)
    ipo_info = None
    if theta is not None:
        mu_ipo = M.ipo_pesos(X, theta, len(X), tasa_libre, peso_max)[1]
        ipo_info = {"theta": {t: round(float(x), 3) for t, x in zip(tickers, theta)},
                    "retorno_previsto": {t: round(float(x) * 100, 2) for t, x in zip(tickers, mu_ipo)}}

    # rebalanceo hacia máximo Sharpe (sobre el valor que hoy está en estos activos)
    precios = {p["ticker"]: p["precio"] for p in pos}
    rebalanceo = []
    for t, w in zip(tickers, w_sharpe):
        objetivo_ars = tot * w
        dif = objetivo_ars - valores[t]
        pr = precios.get(t) or 0
        rebalanceo.append({"ticker": t, "actual_ars": round(float(valores[t]), 2),
                           "objetivo_ars": round(float(objetivo_ars), 2), "diferencia_ars": round(float(dif), 2),
                           "unidades": int(round(dif / pr)) if pr else None})
    rebalanceo.sort(key=lambda x: -abs(x["diferencia_ars"]))

    corr = R.corr().round(2)
    return {"tickers": tickers, "excluidos": [p["ticker"] for p in valuacion["posiciones"] if p["ticker"] not in tickers],
            "desde": R.index[0].strftime("%Y-%m-%d"), "hasta": R.index[-1].strftime("%Y-%m-%d"),
            "tasa_libre": tasa_libre, "peso_max": peso_max,
            "activos": [{"ticker": t, "ret": round(float(m) * 100, 2), "vol": round(float(np.sqrt(cov[i, i])) * 100, 2)}
                        for i, (t, m) in enumerate(zip(tickers, mu))],
            "frontera": frontera, "nube": nube, "carteras": carteras, "rebalanceo": rebalanceo,
            "ruido": info_ruido, "grupos_nco": dict(zip(tickers, grupos)), "ipo": ipo_info,
            "historia_dias": int(len(R_largo)), "mu": [float(x) for x in mu], "cov": cov.tolist(), "precios": {t: precios.get(t) for t in tickers},
            "valores": {t: float(valores[t]) for t in tickers},
            "correlacion": {"tickers": tickers, "matriz": corr.values.tolist()}}


def robustez(valuacion: dict, hasta: str, tasa_libre: float = 0.04, peso_max: float = 0.40) -> dict:
    """Backtest fuera de muestra de todos los métodos + estabilidad de los pesos."""
    from . import metodos as M
    pos = [p for p in valuacion["posiciones"] if p["tipo"] in ("cedear", "local", "otro")]
    R = _retornos_usd([p["ticker"] for p in pos], hasta, 1825)
    if R.shape[1] < 2:
        return {"error": "Hacen falta al menos 2 acciones o CEDEARs con historia para comparar métodos."}
    # si un activo nuevo acorta mucho la historia en común, se deja fuera SOLO del backtest
    excluidos_bt = []
    while len(R) < 567 and R.shape[1] > 2:
        largos = {t: len(_retornos_usd([t], hasta, 1825)) for t in R.columns}
        corto = min(largos, key=largos.get)
        R2 = _retornos_usd([t for t in R.columns if t != corto], hasta, 1825)
        if len(R2) <= len(R) + 21:
            break
        excluidos_bt.append({"ticker": corto, "ruedas": largos[corto]})
        R = R2
    tickers = list(R.columns)
    peso_max = max(peso_max, 1.0 / len(tickers) + 1e-6)
    valores = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in tickers}
    tot = sum(valores.values()) or 1
    w_hoy = np.array([valores[t] / tot for t in tickers])
    bt = M.backtest(R, tasa_libre, peso_max, w_hoy)
    bt["excluidos"] = excluidos_bt
    est = M.estabilidad(R.tail(504), tasa_libre, peso_max)
    est["tickers"] = tickers
    return {"tickers": tickers, "backtest": bt, "estabilidad": est, "descripciones": M.DESCRIPCION}


# ------------------------------------------------------------------ plan de acción (los dos papers juntos)

ROBUSTOS = ["Mín. varianza limpia", "HRP", "NCO", "Covarianza limpia", "Partes iguales (1/N)"]


def _n(x, d=2):
    return f"{x:.{d}f}".replace(".", ",")


def plan(valuacion: dict, opt: dict, rob: dict | None, banda: float = 0.05, usar_efectivo: bool = False,
         castigo_inestabilidad: float = 0.03, objetivo: str = "recomendada", con_expectativas: bool = False) -> dict:
    """Arma la cartera objetivo y los pasos concretos para llegar a ella.

    1) Ancla robusta (López de Prado et al.): entre los métodos que no dependen de pronósticos
       frágiles, el de mejor Sharpe fuera de muestra, castigado por cuánto se mueven sus pesos.
    2) Inclinación por predicción (Butler y Kwon): solo si IPO le ganó al ancla fuera de muestra,
       se mezcla 70 % ancla + 30 % IPO. Si no demostró valor, no se usa.
    3) Pasos: banda de no operar (no tocar lo que está cerca), vender primero, comprar con lo que
       entra, en tramos si el cambio es grande; costos BYMA estimados."""
    from . import metodos as M
    tickers, tasa = opt["tickers"], opt["tasa_libre"]
    mu, cov = np.array(opt["mu"]), np.array(opt["cov"])
    car = {c["nombre"]: c for c in opt["carteras"]}
    car["Partes iguales (1/N)"] = {"pesos": {t: 1 / len(tickers) for t in tickers}}
    B = (rob or {}).get("backtest") or {}
    bt = {m["nombre"]: m for m in B.get("metodos", [])} if not B.get("error") else {}
    inest = {m["nombre"]: m["desvio_medio"] for m in ((rob or {}).get("estabilidad") or {}).get("metodos", [])}
    porque = []

    # 1) ancla
    candidatos = []
    for n in ROBUSTOS:
        if n in car and n in bt and bt[n].get("sharpe") is not None:
            puntaje = bt[n]["sharpe"] - castigo_inestabilidad * inest.get(n, 0)  # 1/N no tiene inestabilidad
            candidatos.append((puntaje, n))
    if candidatos:
        candidatos.sort(reverse=True)
        ancla = candidatos[0][1]
        if ancla == "Partes iguales (1/N)":
            porque.append(f"Base: partes iguales. Fuera de muestra ningún método optimizado le ganó a repartir igual "
                          f"entre tus activos (Sharpe {_n(bt[ancla]['sharpe'])}). Pasa seguido en la literatura: con poca "
                          "historia, estimar retornos y covarianzas mete más error del que ahorra.")
        else:
            porque.append(f"Base: {ancla}. Entre los métodos robustos fue el mejor fuera de muestra "
                          f"(Sharpe {_n(bt[ancla]['sharpe'])}, contra {_n(bt['Partes iguales (1/N)']['sharpe'])} de repartir "
                          f"en partes iguales) teniendo en cuenta su estabilidad (sus pesos se mueven "
                          f"±{_n(inest.get(ancla, 0), 1)} puntos si cambian un poco los datos).")
        clasico = bt.get("Markowitz clásico")
        if clasico and inest.get("Markowitz clásico") is not None:
            porque.append(f"No se usa el Markowitz clásico de máximo Sharpe: sus pesos se mueven "
                          f"±{_n(inest['Markowitz clásico'], 1)} puntos, así que te haría rotar la cartera por ruido "
                          "(el problema central del paper de López de Prado).")
    else:
        ancla = "HRP" if "HRP" in car else "Mín. varianza limpia"
        porque.append(f"Base: {ancla}. No hay suficiente historia para el backtest, así que se elige el método "
                      "que en la literatura resulta más estable fuera de muestra.")
    w_ancla = np.array([car[ancla]["pesos"][t] for t in tickers])

    # 2) inclinación IPO
    w_obj, nombre, ipo_usado = w_ancla, ancla, False
    ipo = "IPO (experimental)"
    if ipo in car and ipo in bt and bt[ipo].get("sharpe") is not None and ancla in bt:
        if bt[ipo]["sharpe"] > bt[ancla]["sharpe"]:
            w_ipo = np.array([car[ipo]["pesos"][t] for t in tickers])
            w_obj = M.tope(0.7 * w_ancla + 0.3 * w_ipo, opt["peso_max"])
            nombre, ipo_usado = f"70 % {ancla} + 30 % IPO", True
            porque.append(f"Se suma un 30 % de IPO (Butler y Kwon) porque fuera de muestra le ganó a la base "
                          f"(Sharpe {_n(bt[ipo]['sharpe'])} contra {_n(bt[ancla]['sharpe'])}). Se limita a 30 % "
                          "porque es experimental y depende de pronósticos.")
        else:
            porque.append(f"No se usa IPO (Butler y Kwon): fuera de muestra no le ganó a la base "
                          f"(Sharpe {_n(bt[ipo]['sharpe'])} contra {_n(bt[ancla]['sharpe'])}). Usar pronósticos que no "
                          "demostraron valor solo agrega riesgo.")
    elif ipo not in car:
        porque.append("IPO (Butler y Kwon) no se usa: hacen falta 2 años de historia en común entre tus activos.")

    # el usuario puede pedir otra cartera de destino en vez de la recomendada
    if objetivo != "recomendada" and objetivo in car:
        w_obj, nombre, ipo_usado = np.array([car[objetivo]["pesos"][t] for t in tickers]), objetivo, False
        porque = [{"Mismo riesgo, más retorno": "Destino elegido: la cartera con el MISMO riesgo que la tuya pero el mayor retorno "
                                                 "esperado posible con tus activos (Markowitz clásico).",
                   "Máximo Sharpe": "Destino elegido: la cartera con el mejor retorno por unidad de riesgo (Markowitz clásico).",
                   "Mínima varianza": "Destino elegido: la cartera de menor riesgo posible con tus activos."}.get(
                      objetivo, f"Destino elegido: {objetivo}.")]
        if con_expectativas:
            porque[0] = porque[0].replace(" (Markowitz clásico)", " (con expectativas hacia adelante y tus mínimos)")
            porque.append("El retorno esperado de cada activo NO es el promedio de los últimos 2 años: parte de tu cartera actual "
                          "y lo ajusta según qué tan caro o barato está cada activo contra su tendencia larga, lo que dicen "
                          "los agentes si lo analizaste, y tu propia expectativa (modelo Black-Litterman). Mirá la tabla "
                          "'Qué sabe el programa de cada activo' para ver el detalle.")
        elif objetivo in ("Mismo riesgo, más retorno", "Máximo Sharpe"):
            porque.append("Ojo: el retorno esperado sale del promedio de los últimos 2 años, que es lo más difícil de estimar. "
                          + (f"En el backtest, el Markowitz clásico tuvo Sharpe {_n(bt['Markowitz clásico']['sharpe'])} fuera de muestra"
                             f" y sus pesos se mueven ±{_n(inest.get('Markowitz clásico', 0), 1)} puntos si cambian un poco los datos. "
                             if bt.get("Markowitz clásico") else "")
                          + "Por eso conviene no ir todo de una y revisar cada mes.")

    def met(w):
        r, v = float(w @ mu), float(np.sqrt(w @ cov @ w))
        return {"ret": round(r * 100, 2), "vol": round(v * 100, 2), "sharpe": round((r - tasa) / v, 2) if v else None}

    # 3) pasos
    pos = {p["ticker"]: p for p in valuacion["posiciones"]}
    valores = {t: float(pos[t]["valor_ars"]) for t in tickers}
    invertido = sum(valores.values())
    efectivo = float(valuacion.get("efectivo_ars") or 0) if usar_efectivo else 0.0
    total = invertido + efectivo
    w_act = np.array([valores[t] / invertido for t in tickers]) if invertido else np.zeros(len(tickers))
    filas = []
    for i, t in enumerate(tickers):
        monto_obj = total * w_obj[i]
        dif = monto_obj - valores[t]
        p_act, p_obj = valores[t] / total if total else 0, w_obj[i]
        precio = pos[t].get("precio") or 0
        filas.append({"ticker": t, "peso_actual": round(p_act * 100, 1), "peso_objetivo": round(float(p_obj) * 100, 1),
                      "desvio": round((p_act - p_obj) * 100, 1), "precio": precio, "cantidad": pos[t]["cantidad"],
                      "dif_ars": dif})
    for f in filas:
        f["accion"] = "mantener" if abs(f["desvio"]) < banda * 100 else ("vender" if f["dif_ars"] < 0 else "comprar")
    ventas = [f for f in filas if f["accion"] == "vender"]
    compras = [f for f in filas if f["accion"] == "comprar"]
    for f in ventas:
        u = int(min(f["cantidad"], np.floor(-f["dif_ars"] / f["precio"]))) if f["precio"] else 0
        f["unidades"], f["monto_ars"] = u, round(u * f["precio"], 2)
    disponible = sum(f["monto_ars"] for f in ventas) + efectivo
    pedido = sum(f["dif_ars"] for f in compras)
    escala = min(1.0, disponible / pedido) if pedido > 0 else 1.0
    for f in compras:
        u = int(np.floor(f["dif_ars"] * escala / f["precio"])) if f["precio"] else 0
        f["unidades"], f["monto_ars"] = u, round(u * f["precio"], 2)
    for f in filas:
        if f["accion"] == "mantener":
            f["unidades"], f["monto_ars"] = 0, 0.0
        elif f["unidades"] == 0:
            f["accion"] = "mantener"
        tope = round(opt["peso_max"] * 100, 1)
        f["motivo"] = (f"Pesa {_n(f['peso_actual'], 1)} % y supera el máximo por activo de {_n(tope, 0)} % (lo cambiás en Análisis)"
                       if f["accion"] == "vender" and f["peso_actual"] > tope + 0.5 and f["peso_objetivo"] >= tope - 0.5 else
                       f"Está {_n(abs(f['desvio']), 1)} puntos {'arriba' if f['desvio'] > 0 else 'abajo'} del objetivo"
                       if f["accion"] != "mantener" else
                       f"Desvío de {'+' if f['desvio'] > 0 else ''}{_n(f['desvio'], 1)} puntos: dentro de la banda de ±{banda * 100:.0f}, no conviene pagar comisión")
        f.pop("dif_ars")
    operado = sum(f["monto_ars"] for f in filas)
    rotacion = operado / 2 / total if total else 0
    tramos = 3 if rotacion > 0.25 else 2 if rotacion > 0.10 else 1
    costo = operado * M.costo_ida()
    orden = sorted([f for f in filas if f["accion"] == "vender"], key=lambda f: -f["monto_ars"]) + \
        sorted([f for f in filas if f["accion"] == "comprar"], key=lambda f: -f["monto_ars"]) + \
        [f for f in filas if f["accion"] == "mantener"]

    reglas = [
        f"Revisá la cartera una vez por mes, pero operá solo los activos que se alejen más de {banda * 100:.0f} puntos del objetivo. "
        "Rebalancear de más es pagar comisiones por ruido.",
        "Volvé a correr el backtest cada 3 meses: si otro método pasa a ser mejor y estable, el plan cambia solo.",
        "Antes de cada compra grande, pedile el análisis a los agentes (botón 🔍): si recomiendan VENDER con confianza alta, "
        "esperá o comprá en partes.",
        "Seguí con ⭐ los activos del plan para que te llegue el avance cada semana por mail.",
        "Medí el resultado en dólares CCL, no en pesos.",
    ]
    if tramos > 1:
        reglas.insert(0, f"El cambio es grande (rotás {rotacion * 100:.0f} % de la cartera): hacelo en {tramos} tramos, "
                         f"uno por semana, en vez de todo junto. Así no dependés del precio de un solo día.")
    if escala < 0.98:
        reglas.append(f"Con lo que vendés{' y tu efectivo' if usar_efectivo else ''} no alcanza para todas las compras: "
                      f"se ajustaron al {escala * 100:.0f} %." + ("" if usar_efectivo else " Si querés completar, tildá 'Usar mi efectivo'."))
    excl = [p["ticker"] for p in valuacion["posiciones"] if p["ticker"] not in tickers]
    if excl:
        reglas.append(f"No se tocan {', '.join(excl)} (bonos, futuros o sin historia suficiente): quedan como están.")

    return {"destino": objetivo, "recomendada": {"nombre": f"70 % {ancla} + 30 % IPO" if ipo_usado else ancla} if objetivo == "recomendada" else None,
            "objetivo": {"nombre": nombre, "ancla": ancla, "con_ipo": ipo_usado,
                         "pesos": {t: round(float(x), 4) for t, x in zip(tickers, w_obj)}, **met(w_obj)},
            "backtest_destino": bt.get(ancla) if objetivo == "recomendada" else
            None if con_expectativas else
            bt.get("Markowitz clásico") if objetivo in ("Mismo riesgo, más retorno", "Máximo Sharpe") else None,
            "con_expectativas": con_expectativas,
            "actual": met(w_act), "backtest_ancla": bt.get(ancla), "backtest_ipo": bt.get(ipo) if ipo_usado else None,
            "backtest_1n": bt.get("Partes iguales (1/N)"), "porque": porque, "pasos": orden,
            "resumen": {"total_ars": round(total, 2), "ventas_ars": round(sum(f["monto_ars"] for f in ventas), 2),
                        "compras_ars": round(sum(f["monto_ars"] for f in compras), 2), "efectivo_usado_ars": round(efectivo, 2),
                        "rotacion_pct": round(rotacion * 100, 1), "costo_ars": round(costo, 2), "tramos": tramos,
                        "banda_pp": round(banda * 100, 1), "escala_compras": round(escala, 3)},
            "reglas": reglas}


def retornos_optimizacion(valuacion: dict, hasta: str) -> pd.DataFrame:
    """Exactamente los mismos retornos que usa optimizar() (últimas 504 ruedas, USD CCL)."""
    pos = [p for p in valuacion["posiciones"] if p["tipo"] in ("cedear", "local", "otro")]
    return _retornos_usd([p["ticker"] for p in pos], hasta, 1825).tail(504)


# ------------------------------------------------------------------ cómo está la cartera hoy

def situacion(valuacion: dict, hasta: str, tasa_libre: float = 0.04) -> dict:
    """Rendimiento de la cartera TAL COMO ESTÁ HOY (mismas cantidades) en distintos plazos,
    en pesos y en dólares CCL, más ganancia contra el precio de compra si se conoce."""
    pos = valuacion["posiciones"]
    ccl = mercado.serie_ccl(hasta, 420)
    precios = {}
    for p in pos:
        df = mercado.precios(f"{p['ticker']}.BA", hasta, 400)
        if not df.empty:
            div = 100 if p["tipo"] == "bono" and p.get("precio") and p["precio"] > 1000 else 1
            precios[p["ticker"]] = df["Close"] * p["cantidad"] / div
    out = {"fecha": hasta}
    # ganancia contra precio de compra
    con_costo = [p for p in pos if p.get("invertido_ars")]
    if con_costo:
        inv = sum(p["invertido_ars"] for p in con_costo)
        val = sum(p["valor_ars"] for p in con_costo)
        out["ganancia"] = {"invertido_ars": round(inv, 2), "valor_ars": round(val, 2),
                           "ganancia_ars": round(val - inv, 2), "ganancia_pct": round((val / inv - 1) * 100, 2) if inv else None,
                           "activos_con_costo": len(con_costo), "activos_total": len(pos)}
    if not precios:
        return out
    V = pd.DataFrame(precios).sort_index().ffill(limit=5)
    V = V[V.index >= V.dropna().index.min()] if not V.dropna().empty else V
    V = V.fillna(0)
    total_ars = V.sum(axis=1) + float(valuacion.get("efectivo_ars") or 0)
    c = ccl.reindex(total_ars.index).ffill().bfill() if ccl is not None and not ccl.empty else None
    total_usd = total_ars / c if c is not None else None
    paso = max(1, len(total_ars) // 260)
    out["serie"] = {"fechas": [d.strftime("%Y-%m-%d") for d in total_ars.index[::paso]],
                    "ars": [round(float(x), 2) for x in total_ars.values[::paso]],
                    "usd": [round(float(x), 2) for x in total_usd.values[::paso]] if total_usd is not None else None}

    def rend(serie, dias):
        if serie is None or len(serie) < 2:
            return None
        ini = serie[serie.index <= serie.index[-1] - pd.Timedelta(days=dias)]
        if ini.empty:
            return None
        return round(float(serie.iloc[-1] / ini.iloc[-1] - 1) * 100, 2)

    plazos = [("1 semana", 7), ("1 mes", 30), ("3 meses", 91), ("6 meses", 182), ("1 año", 365)]
    inicio_anio = pd.Timestamp(year=pd.Timestamp(hasta).year, month=1, day=1)
    filas = [{"plazo": n, "ars": rend(total_ars, d), "usd": rend(total_usd, d)} for n, d in plazos]
    ya = total_ars[total_ars.index < inicio_anio]
    if not ya.empty:
        filas.insert(4, {"plazo": "En el año", "ars": round(float(total_ars.iloc[-1] / ya.iloc[-1] - 1) * 100, 2),
                         "usd": round(float(total_usd.iloc[-1] / total_usd[total_usd.index < inicio_anio].iloc[-1] - 1) * 100, 2)
                         if total_usd is not None else None})
    out["rendimientos"] = filas
    base = total_usd if total_usd is not None else total_ars
    r = np.log(base).diff().dropna()
    r = r[r.abs() < 0.35]
    pico = base.cummax()
    out["riesgo"] = {"vol_anual": round(float(r.std() * np.sqrt(252)) * 100, 2),
                     "max_caida": round(float((base / pico - 1).min()) * 100, 2),
                     "caida_actual": round(float(base.iloc[-1] / pico.iloc[-1] - 1) * 100, 2),
                     "max_valor": round(float(pico.iloc[-1]), 2),
                     "fecha_max": pico.idxmax().strftime("%Y-%m-%d"),
                     "moneda": "USD" if total_usd is not None else "ARS"}
    anual = rend(base, 365)
    if anual is not None and out["riesgo"]["vol_anual"]:
        out["riesgo"]["sharpe_1a"] = round((anual / 100 - tasa_libre) / (out["riesgo"]["vol_anual"] / 100), 2)
    # por activo: rendimiento y aporte al riesgo
    act = []
    Ru = {}
    for t, serie_v in precios.items():
        pr = serie_v.dropna()
        pu = pr / c.reindex(pr.index).ffill().bfill() if c is not None else pr
        Ru[t] = np.log(pu).diff()
        act.append({"ticker": t, "r_1m_usd": rend(pu, 30), "r_1a_usd": rend(pu, 365), "r_1m_ars": rend(pr, 30), "r_1a_ars": rend(pr, 365)})
    R = pd.DataFrame(Ru).dropna()
    R = R[(R.abs() < 0.35).all(axis=1)].tail(252)
    if len(R) > 30 and R.shape[1] >= 1:
        pesos = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in R.columns}
        tot = sum(pesos.values()) or 1
        w = np.array([pesos[t] / tot for t in R.columns])
        S = R.cov().values * 252
        var = float(w @ S @ w)
        aporte = w * (S @ w) / var if var > 0 else w
        for a in act:
            if a["ticker"] in R.columns:
                a["aporte_riesgo"] = round(float(aporte[list(R.columns).index(a["ticker"])]) * 100, 1)
    pesos_v = {p["ticker"]: p.get("peso", 0) for p in pos}
    for a in act:
        a["peso"] = round(pesos_v.get(a["ticker"], 0) * 100, 1)
    act.sort(key=lambda a: -(a["peso"] or 0))
    out["activos"] = act
    validos = [a for a in act if a.get("r_1a_usd") is not None]
    if validos:
        out["mejor"] = max(validos, key=lambda a: a["r_1a_usd"])["ticker"]
        out["peor"] = min(validos, key=lambda a: a["r_1a_usd"])["ticker"]
    return out
