"""Expectativas de retorno que miran hacia adelante, no solo los últimos 2 años.

Problema: el Markowitz clásico usa el promedio de los últimos 2 años como retorno esperado.
Si un activo cayó (por ejemplo IBIT, que replica bitcoin), lo "condena" y te dice que vendas todo,
justo cuando está más barato contra su propia historia.

Solución (Black-Litterman, citado en López de Prado et al. 2025):
1) Punto de partida: los retornos que harían razonable TU cartera actual ("equilibrio inverso").
2) Ajustes ("vistas"), cada uno con su confianza:
   - Valuación contra su historia larga (de lo que replica: bitcoin desde hace 10 años, no el CEDEAR).
   - La recomendación de los agentes de TradingAgents, si analizaste el activo hace poco.
   - Tu propia expectativa, si la cargás.
3) El modelo combina todo y devuelve un retorno esperado por activo, explicado.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .datos import mercado
from .instrumentos import NOMBRES, resolver

ERP = 0.05          # prima de riesgo de acciones (anual, USD) para calibrar el punto de partida
TAU = 0.05
CIERRE_BRECHA = 0.25  # qué parte de la distancia a su tendencia larga se espera que cierre en un año
TOPE_VISTA = 0.25

# Qué replica cada CEDEAR de ETF / cripto, y con qué serie larga medir si está caro o barato
META = {
    "IBIT": ("Bitcoin (ETF spot de BlackRock)", "BTC-USD", "cripto"),
    "FBTC": ("Bitcoin (ETF spot de Fidelity)", "BTC-USD", "cripto"),
    "ARKB": ("Bitcoin (ETF spot de ARK)", "BTC-USD", "cripto"),
    "BITB": ("Bitcoin (ETF spot de Bitwise)", "BTC-USD", "cripto"),
    "GBTC": ("Bitcoin (Grayscale)", "BTC-USD", "cripto"),
    "BITO": ("Futuros de bitcoin", "BTC-USD", "cripto"),
    "ETHA": ("Ether (ETF spot de BlackRock)", "ETH-USD", "cripto"),
    "ETHE": ("Ether (Grayscale)", "ETH-USD", "cripto"),
    "MSTR": ("Strategy (MicroStrategy): empresa que acumula bitcoin", "MSTR", "acción"),
    "COIN": ("Coinbase: exchange de cripto", "COIN", "acción"),
    "SPY": ("S&P 500 (500 empresas más grandes de EE.UU.)", "SPY", "índice"),
    "VOO": ("S&P 500", "VOO", "índice"), "IVV": ("S&P 500", "IVV", "índice"),
    "QQQ": ("Nasdaq 100 (tecnológicas grandes)", "QQQ", "índice"),
    "DIA": ("Dow Jones (30 industriales)", "DIA", "índice"),
    "IWM": ("Russell 2000 (empresas chicas de EE.UU.)", "IWM", "índice"),
    "EEM": ("Mercados emergentes", "EEM", "índice"),
    "EWZ": ("Brasil", "EWZ", "índice"),
    "TQQQ": ("Nasdaq 100 apalancado ×3 (diario)", "TQQQ", "apalancado"),
    "SPXL": ("S&P 500 apalancado ×3 (diario)", "SPXL", "apalancado"),
    "UPRO": ("S&P 500 apalancado ×3 (diario)", "UPRO", "apalancado"),
    "SOXL": ("Semiconductores apalancado ×3 (diario)", "SOXL", "apalancado"),
    "SQQQ": ("Nasdaq 100 inverso ×3 (gana si baja)", "SQQQ", "apalancado"),
    "SMH": ("Semiconductores (NVIDIA, TSMC, Broadcom…)", "SMH", "sector"),
    "SOXX": ("Semiconductores", "SOXX", "sector"),
    "XLE": ("Energía de EE.UU.", "XLE", "sector"), "XLF": ("Financieras de EE.UU.", "XLF", "sector"),
    "XLK": ("Tecnología de EE.UU.", "XLK", "sector"), "XLV": ("Salud de EE.UU.", "XLV", "sector"),
    "ARKK": ("Innovación disruptiva (ARK)", "ARKK", "sector"),
    "URA": ("Uranio y energía nuclear", "URA", "sector"),
    "GLD": ("Oro", "GLD", "materia prima"), "IAU": ("Oro", "IAU", "materia prima"),
    "SLV": ("Plata", "SLV", "materia prima"),
}


def describir(t: str) -> dict:
    if t in META:
        que, hist, clase = META[t]
        return {"que": que, "serie": hist, "clase": clase}
    inst = resolver(t)
    ext = inst.yahoo_externo
    if inst.tipo == "cedear" or t not in NOMBRES:
        ext = ext or t
    nombre = NOMBRES.get(t, t)
    clase = "acción argentina" if inst.tipo == "local" else "acción"
    return {"que": nombre, "serie": ext, "clase": clase, "local": inst.tipo == "local" and not ext}


def _serie_usd(t: str, d: dict, hasta: str) -> pd.Series | None:
    """Precio semanal en USD de lo que replica el activo (hasta 10 años)."""
    if d.get("serie") and not d.get("local"):
        df = mercado.precios(d["serie"], hasta, 3650)
        if not df.empty:
            return df["Close"].resample("W-FRI").last().dropna()
    df = mercado.precios(f"{t}.BA", hasta, 3650)
    ccl = mercado.serie_ccl(hasta, 3660)
    if df.empty or ccl is None or ccl.empty:
        return None
    j = pd.concat([df["Close"], ccl], axis=1, keys=["p", "c"]).ffill().dropna()
    return (j["p"] / j["c"]).resample("W-FRI").last().dropna()


def valuacion(s: pd.Series) -> dict:
    """Qué tan caro o barato está contra SU PROPIA tendencia de largo plazo (hasta 10 años).
    Se ajusta una recta al logaritmo del precio: estar muy por debajo de la recta es "barato"."""
    p = float(s.iloc[-1])
    ult5 = s[s.index >= s.index[-1] - pd.Timedelta(days=5 * 365)]
    percentil = float((ult5 < p).mean() * 100)
    maximo = float(s.max())
    años_x = np.array((s.index - s.index[0]).days / 365.25)
    y = np.log(s.values)
    años = float(años_x[-1])
    if años >= 2:
        pendiente, ordenada = np.polyfit(años_x, y, 1)
        resid = y - (pendiente * años_x + ordenada)
        desvio = float(resid[-1])
        z = desvio / float(resid.std()) if resid.std() > 0 else 0.0
        tendencia = float(np.exp(pendiente) - 1)
    else:  # poca historia: contra la media del período
        desvio = float(np.log(p) - y.mean())
        z = desvio / float(y.std()) if y.std() > 0 else 0.0
        tendencia = None
    r = np.log(s).diff().dropna()
    vol = float(r.std() * np.sqrt(52))
    etiqueta = ("muy barato" if z < -1.0 else "barato" if z < -0.4 else "normal" if z < 0.4
                else "caro" if z < 1.0 else "muy caro")
    return {"precio_usd": round(p, 4), "caida_desde_max": round((p / maximo - 1) * 100, 1),
            "percentil_5a": round(percentil, 0), "vs_tendencia": round((np.exp(desvio) - 1) * 100, 1),
            "z": round(z, 2), "tendencia_anual": round(tendencia * 100, 1) if tendencia is not None else None,
            "años": round(años, 1), "vol": round(vol * 100, 1), "etiqueta": etiqueta,
            "inclinacion": float(np.clip(-CIERRE_BRECHA * desvio, -TOPE_VISTA, TOPE_VISTA))}


CONFIANZA_USUARIO = {"baja": 0.25, "media": 0.5, "alta": 0.8}


def calcular(valuacion_cartera: dict, hasta: str, tasa_libre: float = 0.04, vistas_usuario: dict | None = None,
             analisis_agentes: dict | None = None, usar_valuacion: bool = True) -> dict:
    """Retorno esperado por activo con Black-Litterman y la explicación de cada parte.

    vistas_usuario: {ticker: {"retorno": 30 (en % anual USD), "confianza": "media"}}
    analisis_agentes: {ticker: {"decision": "COMPRAR", "confianza": 0.7, "fecha": "..."}}
    """
    vistas_usuario = vistas_usuario or {}
    analisis_agentes = analisis_agentes or {}
    pos = [p for p in valuacion_cartera["posiciones"] if p["tipo"] != "bono"]
    fichas, series = [], {}
    for p in pos:
        t = p["ticker"]
        d = describir(t)
        s = _serie_usd(t, d, hasta)
        f = {"ticker": t, **{k: d[k] for k in ("que", "serie", "clase")}}
        if s is not None and len(s) >= 26:
            series[t] = s
            f["valuacion"] = valuacion(s)
        fichas.append(f)
    tickers = [t for t in series]
    if len(tickers) < 2:
        return {"error": "Hace falta historia de al menos 2 activos para armar las expectativas.", "fichas": fichas}

    # covarianza con retornos semanales en USD de lo que replica cada activo (últimos 3 años)
    R = pd.DataFrame({t: np.log(series[t]).diff() for t in tickers})
    R = R[R.index >= R.index[-1] - pd.Timedelta(days=3 * 365)].dropna(how="all")
    R = R.fillna(R.mean())
    cov = R.cov().values * 52
    cov = 0.8 * cov + 0.2 * np.diag(np.diag(cov))  # algo de encogimiento para estabilidad
    valores = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in tickers}
    tot = sum(valores.values()) or 1
    w = np.array([valores[t] / tot for t in tickers])
    var_c = float(w @ cov @ w)
    delta = ERP / var_c if var_c > 0 else 2.5
    pi = delta * cov @ w  # exceso de retorno que hace razonable tu cartera actual

    # vistas
    filas_P, Q, omega, fuentes = [], [], [], {t: [] for t in tickers}
    sig2 = np.diag(cov)
    for i, t in enumerate(tickers):
        f = next(x for x in fichas if x["ticker"] == t)
        if usar_valuacion and f.get("valuacion"):
            inc = f["valuacion"]["inclinacion"]
            if f["clase"] == "apalancado":
                inc *= 0.5  # los apalancados no vuelven a la media igual (decaimiento por volatilidad)
            c = 0.4
            filas_P.append(i); Q.append(pi[i] + inc); omega.append((1 - c) / c * TAU * sig2[i])
            fuentes[t].append({"fuente": "valuación", "vista": round((pi[i] + inc + tasa_libre) * 100, 1), "confianza": c})
        a = analisis_agentes.get(t)
        if a and a.get("decision"):
            signo = {"COMPRAR": 1, "LARGO": 1, "VENDER": -1, "CORTO": -1}.get(a["decision"], 0)
            conf = float(a.get("confianza") or 0.5)
            inc = signo * 0.15 * conf
            c = max(0.1, min(0.7, conf * 0.7))
            filas_P.append(i); Q.append(pi[i] + inc); omega.append((1 - c) / c * TAU * sig2[i])
            fuentes[t].append({"fuente": f"agentes ({a['decision']})", "vista": round((pi[i] + inc + tasa_libre) * 100, 1), "confianza": c,
                               "fecha": a.get("fecha")})
        u = vistas_usuario.get(t)
        if u and u.get("retorno") is not None and str(u.get("retorno")).strip() != "":
            c = CONFIANZA_USUARIO.get(u.get("confianza", "media"), 0.5)
            q = float(u["retorno"]) / 100 - tasa_libre
            filas_P.append(i); Q.append(q); omega.append((1 - c) / c * TAU * sig2[i])
            fuentes[t].append({"fuente": "tu expectativa", "vista": round(float(u["retorno"]), 1), "confianza": c})

    n = len(tickers)
    P = np.zeros((0, n))
    if filas_P:
        P = np.zeros((len(filas_P), n))
        P[np.arange(len(filas_P)), filas_P] = 1
        tS = TAU * cov
        A = np.linalg.inv(tS) + P.T @ np.diag(1 / np.array(omega)) @ P
        b = np.linalg.inv(tS) @ pi + P.T @ np.diag(1 / np.array(omega)) @ np.array(Q)
        mu_ex = np.linalg.solve(A, b)
    else:
        mu_ex = pi
    mu = mu_ex + tasa_libre

    for f in fichas:
        if f["ticker"] in tickers:
            i = tickers.index(f["ticker"])
            f["partida"] = round(float(pi[i] + tasa_libre) * 100, 1)
            f["vistas"] = fuentes[f["ticker"]]
            f["esperado"] = round(float(mu[i]) * 100, 1)
            f["riesgo"] = round(float(np.sqrt(cov[i, i])) * 100, 1)
            f["explicacion"] = _explicar(f)
    return {"_series": series, "tickers": tickers, "mu": [float(x) for x in mu], "cov": cov.tolist(), "fichas": fichas,
            "pesos_actuales": {t: round(float(x), 4) for t, x in zip(tickers, w)},
            # todo lo necesario para que una librería externa rehaga el cálculo
            "bl": {"w": [float(x) for x in w], "delta": float(delta), "tau": TAU, "tasa": tasa_libre,
                   "pi": [float(x) for x in pi], "P": P.tolist(), "Q": [float(x) for x in Q], "omega": [float(x) for x in omega]},
            "parametros": {"prima_riesgo": ERP, "tau": TAU, "cierre_brecha_anual": CIERRE_BRECHA}}


def _n(x, d=1):
    return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _explicar(f: dict) -> str:
    v = f.get("valuacion") or {}
    verbo = "es" if f["clase"] in ("acción", "acción argentina") else "replica"
    partes = [f"{f['ticker']} {verbo} {f['que']}."]
    if v:
        partes.append(f"Precio {v['etiqueta']} comparado con su propia historia: {_n(abs(v['caida_desde_max']), 0)} % abajo de su máximo, "
                      f"en el percentil {_n(v['percentil_5a'], 0)} de los últimos 5 años y "
                      f"{_n(abs(v['vs_tendencia']), 0)} % {'abajo' if v['vs_tendencia'] < 0 else 'arriba'} de su tendencia de "
                      f"{_n(v['años'], 0)} años.")
    vistas = ", ".join(f"{x['fuente']} ({'+' if x['vista'] >= 0 else ''}{_n(x['vista'])} %)" for x in f["vistas"])
    partes.append(f"Partiendo de tu cartera, el modelo le asignaba {_n(f['partida'])} % anual; "
                  + (f"con {vistas}" if vistas else "sin otras vistas")
                  + f" queda en {_n(f['esperado'])} % anual en dólares.")
    if f["clase"] == "apalancado":
        partes.append("Ojo: es apalancado diario; con volatilidad alta pierde valor aunque el índice termine igual.")
    return " ".join(partes)


# ------------------------------------------------------------------ carteras con expectativas y mínimos

def carteras(exp: dict, tasa_libre: float, peso_max: float, minimos: dict | None = None,
             conservar: float = 0.0) -> dict:
    """Máximo Sharpe, mismo riesgo/más retorno y mínima varianza usando las expectativas.
    minimos: {ticker: peso mínimo 0-1}. conservar: fracción de cada posición actual que se mantiene sí o sí."""
    from scipy.optimize import minimize

    t = exp["tickers"]
    n = len(t)
    mu, cov = np.array(exp["mu"]), np.array(exp["cov"])
    w0 = np.array([exp["pesos_actuales"][x] for x in t])
    lo = np.array([max((minimos or {}).get(x, 0) or 0, conservar * w0[i]) for i, x in enumerate(t)])
    if lo.sum() > 0.98:
        lo = lo / lo.sum() * 0.98
    hi = np.maximum(np.full(n, max(peso_max, 1 / n + 1e-6)), lo)
    lim = list(zip(lo, hi))
    suma = {"type": "eq", "fun": lambda w: w.sum() - 1}
    inicio = np.clip(w0, lo, hi)
    inicio = inicio / inicio.sum()

    def vol(w):
        return float(np.sqrt(max(w @ cov @ w, 1e-12)))

    def opt(obj, extra=()):
        r = minimize(obj, inicio, method="SLSQP", bounds=lim, constraints=[suma, *extra], options={"maxiter": 500, "ftol": 1e-10})
        x = np.clip(r.x, lo, hi)
        return x / x.sum()

    v0 = vol(w0)
    res = {
        "Máximo Sharpe": opt(lambda w: -(w @ mu - tasa_libre) / vol(w)),
        "Mismo riesgo, más retorno": opt(lambda w: -(w @ mu), [{"type": "ineq", "fun": lambda w: v0 - vol(w)}]),
        "Mínima varianza": opt(lambda w: w @ cov @ w),
    }
    out = {}
    for nombre, w in res.items():
        r, v = float(w @ mu), vol(w)
        out[nombre] = {"nombre": nombre, "pesos": {x: round(float(y), 4) for x, y in zip(t, w)},
                       "ret": round(r * 100, 2), "vol": round(v * 100, 2), "sharpe": round((r - tasa_libre) / v, 2)}
    r0 = float(w0 @ mu)
    out["Actual"] = {"nombre": "Actual", "pesos": exp["pesos_actuales"], "ret": round(r0 * 100, 2), "vol": round(v0 * 100, 2),
                     "sharpe": round((r0 - tasa_libre) / v0, 2)}
    return {"carteras": out, "minimos": {x: round(float(y), 4) for x, y in zip(t, lo)}}
