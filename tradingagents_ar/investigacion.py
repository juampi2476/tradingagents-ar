"""Laboratorio de investigación cuantitativa (fase 2 del plan MesaQuant).

Todo se calcula sobre los backtests de quant.py, con las mismas reglas: la decisión de cada mes usa
solo datos de ese día; los últimos 36 meses (prueba final) no se usan para elegir nada.

Qué hay acá y de dónde sale:
- Information Coefficient (IC) y Rank IC de cada señal, decaimiento a 1, 3, 6 y 12 meses, estabilidad
  (primera vs segunda mitad), correlación entre señales, regresiones de Fama-MacBeth para ver si una
  señal aporta información propia (Fama y MacBeth 1973) y estadístico t de Newey-West (1987).
- Escenarios de costos bajo / medio / alto y costo de equilibrio (break-even): el costo por operación
  a partir del cual la estrategia deja de ganarle a la liquidez o al S&P 500. Frazzini, Israel y
  Moskowitz (2018) miden costos institucionales de ~12 pb; un minorista en BYMA paga mucho más.
- Corrección por pruebas múltiples: Holm (1979) y Benjamini-Hochberg (1995) sobre todas las variantes
  probadas (Harvey, Liu y Zhu 2016 muestran por qué hace falta).
- Robustez por regímenes (mercado alcista/bajista, volatilidad alta/baja), crisis y cambio estructural.
- Deterioro posterior a la publicación: McLean y Pontiff (2016) miden −26 % fuera de muestra y −58 %
  después de publicado, en 97 anomalías.
- Ranking multidimensional y clasificación prometedora / inconclusa / descartada con criterios fijos.
- Motor de oportunidades con abstención cuando la evidencia no alcanza.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

from . import asignacion

# ------------------------------------------------------------------ costos

def escenarios_costo(costo_medio: float) -> dict:
    return {
        "bajo": {"valor": 0.0010 * 1.21 + 0.0008 + 0.0005,
                 "detalle": "comisión 0,10 % + IVA, derechos y aranceles BYMA 0,08 %, spread y deslizamiento 0,05 % (broker barato y CEDEARs muy líquidos)"},
        "medio": {"valor": costo_medio,
                  "detalle": "comisión 0,50 % + IVA, derechos BYMA 0,08 %, spread y deslizamiento 0,15 % (lo que se usa en todo el resto)"},
        "alto": {"valor": 0.0100 * 1.21 + 0.0008 + 0.0040,
                 "detalle": "comisión 1 % + IVA, derechos BYMA 0,08 %, spread y deslizamiento 0,40 % (broker caro o activos poco líquidos)"},
    }


COSTOS_NO_INCLUIDOS = [
    "Financiación y apalancamiento: no se usan (todas las estrategias son sin apalancamiento).",
    "Venta en corto: no se usa (en BYMA solo se puede apostar a la baja con futuros y opciones).",
    "Conversión de moneda: entrar y salir de dólares MEP cuesta un spread de ~0,3 % a 1 % una sola vez; no depende de la estrategia y no se descuenta.",
    "Impacto de mercado: crece con la raíz de la fracción del volumen diario que se opera (Frazzini, Israel y Moskowitz 2018). Con montos minoristas frente al volumen de los CEDEARs grandes es despreciable; en acciones argentinas chicas puede no serlo.",
]


def _sh(x: pd.Series) -> float | None:
    x = x.dropna()
    return float(x.mean() / x.std() * math.sqrt(12)) if len(x) > 11 and x.std() > 0 else None


def costos(det: pd.DataFrame, bench: pd.Series | None, esc: dict) -> dict:
    """Sharpe (sobre la tasa libre) y retorno anual con cada escenario, y costos de equilibrio."""
    out = {}
    for k, e in esc.items():
        neto = det["bruto"] - det["turn"] * e["valor"]
        ex = neto - det["rf"]
        cagr = float((1 + neto).prod() ** (12 / len(neto)) - 1) if len(neto) else None
        out[k] = {"sharpe": _sh(ex), "cagr": None if cagr is None else cagr * 100}
    t = float(det["turn"].mean())
    out["breakeven_liquidez"] = float((det["bruto"] - det["rf"]).mean() / t * 100) if t > 1e-9 else None
    if bench is not None:
        b = bench.reindex(det.index).fillna(0)
        out["breakeven_sp500"] = float((det["bruto"] - b).mean() / t * 100) if t > 1e-9 else None
    out["bruto_sharpe"] = _sh(det["bruto"] - det["rf"])
    out["bruto_cagr"] = float((1 + det["bruto"]).prod() ** (12 / len(det)) - 1) * 100 if len(det) else None
    out["rotacion_anual"] = t * 12 * 100
    return out


# ------------------------------------------------------------------ estadística

def t_newey_west(x, lags: int = 6) -> float | None:
    """Estadístico t de la media con errores estándar de Newey-West (pesos de Bartlett)."""
    x = np.asarray(pd.Series(x).dropna(), float)
    n = len(x)
    if n < 12:
        return None
    e = x - x.mean()
    v = e @ e / n
    for l in range(1, min(lags, n - 1) + 1):
        v += 2 * (1 - l / (lags + 1)) * (e[l:] @ e[:-l]) / n
    return float(x.mean() / math.sqrt(v / n)) if v > 0 else None


def ajustes_multiples(p: dict) -> dict:
    """p-valores ajustados por Holm (controla que no haya NI UN falso positivo) y Benjamini-Hochberg
    (controla la proporción de falsos descubrimientos)."""
    ks = [k for k in p if p[k] is not None]
    m = len(ks)
    if not m:
        return {}
    orden = sorted(ks, key=lambda k: p[k])
    holm, run = {}, 0.0
    for j, k in enumerate(orden):
        run = max(run, min(1.0, (m - j) * p[k]))
        holm[k] = run
    bh, run = {}, 1.0
    for j in range(m - 1, -1, -1):
        k = orden[j]
        run = min(run, m * p[k] / (j + 1))
        bh[k] = min(1.0, run)
    return {k: {"p": p[k], "holm": holm[k], "bh": bh[k]} for k in ks}


# ------------------------------------------------------------------ señales: IC, decaimiento, Fama-MacBeth

def _rho(x: np.ndarray, y: np.ndarray, rango: bool = True) -> float | None:
    """Correlación de Spearman (rango=True) o de Pearson sobre los pares válidos."""
    m = ~(np.isnan(x) | np.isnan(y))
    if m.sum() < 8:
        return None
    a, b = (stats.rankdata(x[m]), stats.rankdata(y[m])) if rango else (x[m], y[m])
    if a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _z(s: pd.Series) -> pd.Series:
    r = s.rank()
    return (r - r.mean()) / r.std() if r.std() > 0 else r * 0


def matrices_señales(S: dict) -> dict:
    return {"Momentum 12-1": S["mom"], "Momentum residual": S["resmom"], "Value 5 años": S["value"],
            "Beta baja": -S["beta"], "Tendencia 12 meses": S["r12"], "Tendencia 1-3-12": S["trend"]}


def analisis_señales(S: dict, desde_i: int, corte) -> dict:
    """IC y Rank IC mensuales (corte transversal), decaimiento, estabilidad, correlaciones y
    Fama-MacBeth. Solo con el período de entrenamiento (antes de la prueba final)."""
    P = S["precio"]
    fechas = P.index
    sig = matrices_señales(S)
    fwd = {h: P.shift(-h) / P - 1 for h in (1, 3, 6, 12)}
    usar = [f for f in fechas[desde_i - 24 if desde_i > 24 else 0:] if f < corte]
    filas, ics = {}, {}
    for nombre, M in sig.items():
        ic, ric, dec = [], [], {h: [] for h in fwd}
        Mv = M.reindex(columns=P.columns).loc[usar].values.astype(float)
        Fv = {h: F.loc[usar].values.astype(float) for h, F in fwd.items()}
        for j in range(len(usar)):
            for h in fwd:
                rc = _rho(Mv[j], Fv[h][j])
                if rc is None:
                    continue
                dec[h].append(rc)
                if h == 1:
                    ric.append(rc)
                    ic.append(_rho(Mv[j], Fv[h][j], rango=False))
        if len(ric) < 12:
            continue
        ric_s = pd.Series(ric)
        mitad = len(ric_s) // 2
        filas[nombre] = {"ic": float(np.nanmean([x for x in ic if x is not None])), "rank_ic": float(ric_s.mean()), "t": t_newey_west(ric_s, 6),
                         "ir": float(ric_s.mean() / ric_s.std() * math.sqrt(12)) if ric_s.std() > 0 else None,
                         "pct_positivo": float((ric_s > 0).mean() * 100),
                         "primera_mitad": float(ric_s.iloc[:mitad].mean()), "segunda_mitad": float(ric_s.iloc[mitad:].mean()),
                         "decaimiento": {str(h): (float(np.mean(v)) if v else None) for h, v in dec.items()},
                         "meses": len(ric)}
        ics[nombre] = ric_s
    nombres = list(filas)
    # correlación promedio entre señales (corte transversal, de rangos)
    corr = pd.DataFrame(np.nan, index=nombres, columns=nombres)
    V = {n: sig[n].reindex(columns=P.columns).loc[usar[::3]].values.astype(float) for n in nombres}
    for ia, a in enumerate(nombres):
        corr.loc[a, a] = 1.0
        for b in nombres[ia + 1:]:
            vals = [v for v in (_rho(V[a][j], V[b][j]) for j in range(len(V[a]))) if v is not None]
            corr.loc[a, b] = corr.loc[b, a] = float(np.mean(vals)) if vals else np.nan
    # Fama-MacBeth: retorno del mes siguiente contra todas las señales juntas (estandarizadas por rango)
    lam = []
    for f in usar:
        Z = pd.DataFrame({n: _z(sig[n].loc[f]) for n in nombres})
        y = fwd[1].loc[f]
        d = pd.concat([Z, y.rename("_y")], axis=1).dropna()
        if len(d) < len(nombres) + 8:
            continue
        X = np.column_stack([np.ones(len(d)), d[nombres].values])
        lam.append(np.linalg.lstsq(X, d["_y"].values, rcond=None)[0][1:])
    fm = None
    if len(lam) >= 24:
        L = pd.DataFrame(lam, columns=nombres)
        fm = {"lambda": L.mean().to_dict(), "t": {n: t_newey_west(L[n], 6) for n in nombres},
              "cov": (L.cov() / len(L)).values.tolist(), "meses": len(L), "nombres": nombres}
        for n in nombres:
            filas[n]["fm_lambda"] = float(L[n].mean() * 100)
            filas[n]["fm_t"] = fm["t"][n]
    # redundancia: señales muy correlacionadas; se queda la de mayor |t| de Rank IC
    for n in nombres:
        filas[n]["redundante_con"] = None
        for m in nombres:
            if m != n and abs(corr.loc[n, m]) > 0.7 and abs(filas[m]["t"] or 0) > abs(filas[n]["t"] or 0):
                filas[n]["redundante_con"] = m
        t_fm = filas[n].get("fm_t")
        filas[n]["veredicto"] = ("redundante" if filas[n]["redundante_con"] else
                                 "aporta información propia" if t_fm is not None and abs(t_fm) >= 1.65 else
                                 "sin evidencia de poder predictivo propio")
    return {"filas": filas, "corr": {"nombres": nombres, "m": [[None if pd.isna(v) else round(float(v), 2) for v in fila]
                                                                for fila in corr.values]}, "fm": fm}


def oportunidades(S: dict, fm: dict | None, f, costo: float, votos: dict, vol: pd.Series) -> dict:
    """Para cada activo: retorno esperado relativo al promedio del universo para el mes que viene,
    según Fama-MacBeth (Σ λ̄ · z), con su incertidumbre. Se abstiene si |t| < 1,65."""
    if not fm:
        return {"filas": [], "nota": "No hay historia suficiente para estimar el modelo de señales."}
    nombres = fm["nombres"]
    sig = matrices_señales(S)
    Z = pd.DataFrame({n: _z(sig[n].loc[f]) for n in nombres}).dropna()
    lam = np.array([fm["lambda"][n] for n in nombres])
    V = np.array(fm["cov"])
    filas = []
    for t, z in Z.iterrows():
        zv = z.values
        mu = float(zv @ lam)
        se = float(math.sqrt(max(zv @ V @ zv, 1e-16)))
        tt = mu / se
        if abs(tt) < 1.65:
            dec = "abstenerse"
        elif mu > 0:
            dec = "a favor" if mu * 12 > 2 * costo else "a favor, pero no cubre costos"
        else:
            dec = "no comprar"   # long-only: una señal negativa significa no comprar (o vender lo que tengas), nunca vender en corto
        aporte = sorted(((n, float(zv[i] * lam[i])) for i, n in enumerate(nombres)), key=lambda x: -abs(x[1]))
        filas.append({"ticker": t, "esperado_mes": round(mu * 100, 2), "error": round(se * 100, 2), "t": round(tt, 2),
                      "decision": dec, "vol": None if pd.isna(vol.get(t)) else round(float(vol[t]) * 100, 1),
                      "costo_ida_vuelta": round(2 * costo * 100, 2), "estrategias": votos.get(t, []),
                      "principal": aporte[0][0] if aporte else None})
    filas.sort(key=lambda x: -x["t"])
    return {"filas": filas, "horizonte": "1 mes",
            "nota": "Retorno esperado del mes que viene POR ENCIMA del promedio del universo (no incluye lo que haga el mercado). "
                    "Si la estimación no es al menos 1,65 veces su error (≈ 90 % de confianza de una cola), el sistema se abstiene. "
                    "Todo es solo de compra: \"no comprar\" quiere decir no comprarlo (o vender lo que tengas de ese activo), nunca venderlo en corto."}


# ------------------------------------------------------------------ robustez

CRISIS = [("Corrección 2015-16", "2015-08", "2016-02"), ("Caída de fin de 2018", "2018-10", "2018-12"),
          ("COVID", "2020-02", "2020-03"), ("Suba de tasas 2022", "2022-01", "2022-10"),
          ("Aranceles 2025", "2025-02", "2025-04")]


def regimenes(r: pd.Series, S: dict) -> dict:
    """Sharpe sobre la tasa libre según el estado del mercado AL DECIDIR (mes anterior)."""
    from .quant import BENCH
    idx = r.index
    out = {}
    if BENCH in S["r12"]:
        prev = S["r12"][BENCH].shift(1).reindex(idx)
        out["alcista"] = _sh(r[prev >= 0])
        out["bajista"] = _sh(r[prev < 0])
    if "var_m" in S:
        v = S["var_m"].shift(1).reindex(idx)
        med = v.median()
        out["vol_baja"] = _sh(r[v <= med])
        out["vol_alta"] = _sh(r[v > med])
    return out


def crisis(series: dict) -> list:
    filas = []
    for nombre, a, b in CRISIS:
        fila = {"nombre": nombre, "desde": a, "hasta": b}
        ok = False
        for k, r in series.items():
            x = r[(r.index >= pd.Timestamp(a)) & (r.index <= pd.Timestamp(b) + pd.offsets.MonthEnd(0))]
            if len(x):
                fila[k] = round(float((1 + x).prod() - 1) * 100, 1)
                ok = True
        if ok:
            filas.append(fila)
    return filas


def estabilidad(ex: pd.Series) -> dict:
    ex = ex.dropna()
    partes = np.array_split(ex.values, 3)
    sh = [float(p.mean() / p.std(ddof=1) * math.sqrt(12)) if len(p) > 6 and p.std() > 0 else None for p in partes]
    a, b = ex.values[: len(ex) // 2], ex.values[len(ex) // 2:]
    p = float(stats.ttest_ind(a, b, equal_var=False).pvalue) if len(a) > 6 and len(b) > 6 else None
    return {"tercios": sh, "positivos": sum(1 for s in sh if s is not None and s > 0), "p_cambio": p}


# ------------------------------------------------------------------ ranking y clasificación

CRITERIOS = {
    "descartada": "Sharpe de la prueba final ≤ 0, o el costo de equilibrio contra la liquidez es menor que el costo medio, o la probabilidad de que el Sharpe sea positivo (PSR) es menor a 50 %.",
    "prometedora": "Sharpe deflactado ≥ 80 %, Sharpe de la prueba final ≥ 0,3, soporta el costo alto, Sharpe positivo en al menos 2 de los 3 tercios de la historia y p-valor ajustado por Benjamini-Hochberg ≤ 10 %.",
    "inconclusa": "Todo lo que no es ni descartada ni prometedora: no se puede afirmar que funcione ni que no.",
}


def clasificar(x: dict, esc: dict) -> str:
    pf, be, psr = x.get("sharpe_oos"), x.get("breakeven"), x.get("psr")
    if (pf is not None and pf <= 0) or (be is not None and be < esc["medio"]["valor"] * 100) or (psr is not None and psr < 0.5):
        return "descartada"
    if ((x.get("dsr") or 0) >= 0.80 and (pf or 0) >= 0.3 and (be or 0) >= esc["alto"]["valor"] * 100
            and x.get("tercios_positivos", 0) >= 2 and (x.get("p_bh") if x.get("p_bh") is not None else 1) <= 0.10):
        return "prometedora"
    return "inconclusa"


def puntaje(filas: list) -> None:
    """Promedio de percentiles en 8 dimensiones (más alto = mejor). No es 'el que más ganó'."""
    dims = {"sharpe_oos": 1, "sortino": 1, "max_dd": -1, "cvar": -1, "dsr": 1, "min_tercio": 1, "breakeven": 1, "min_regimen": 1}
    df = pd.DataFrame([{k: f.get(k) for k in dims} for f in filas], dtype=float)
    pct = pd.DataFrame({k: (df[k] * s).rank(pct=True) for k, s in dims.items()})
    sc = pct.mean(axis=1, skipna=True)
    for f, s in zip(filas, sc):
        f["puntaje"] = None if pd.isna(s) else round(float(s) * 100, 0)


# ------------------------------------------------------------------ papers: publicado vs. nuestro

PUBLICADOS = {
    "resmom": {"muestra": "Acciones de EE.UU. (CRSP), 1930-2009, deciles long-short, sin costos", "sharpe": 0.90,
               "otro": "momentum común en la misma muestra: Sharpe 0,45"},
    "dynmom": {"muestra": "Acciones de EE.UU., 1972-2013 (tabla 10), long-short", "sharpe": 0.646,
               "otro": "momentum estático 0,283; con volatilidad constante 0,519"},
    "bab": {"muestra": "Acciones de EE.UU., 1926-2012, long-short apalancado a beta 1", "sharpe": 0.78,
            "otro": "0,70 % por mes de exceso de retorno"},
    "trend": {"muestra": "67 mercados de futuros, 1880-2016, neto de costos y de comisión 2/20", "sharpe": 0.76,
              "otro": "volatilidad 9,7 %; positivo en 8 de las 10 peores caídas de una cartera 60/40"},
    "facmom": {"muestra": "Factores de EE.UU. y globales", "sharpe": None,
               "otro": "el factor promedio rinde ~1 pb por mes después de un año malo y ~53 pb después de uno bueno (Sharpe no verificado)"},
    "tsmom": {"muestra": "58 futuros, 1985-2009", "sharpe": None, "otro": "no verificado en esta revisión (no estaba en los PDF enviados)"},
    "xsmom": {"muestra": "Acciones de EE.UU., 1965-1989", "sharpe": None, "otro": "no verificado en esta revisión"},
    "value": {"muestra": "8 mercados y clases de activos", "sharpe": None, "otro": "no verificado en esta revisión"},
    "valmom": {"muestra": "8 mercados y clases de activos", "sharpe": None, "otro": "no verificado en esta revisión"},
    "spy_trend": {"muestra": "Extensión propia", "sharpe": None, "otro": "no hay un paper con este resultado exacto"},
}
DECAIMIENTO_MP = 0.58  # McLean y Pontiff (2016): caída promedio de las anomalías después de publicadas

PAPERS_ESTADO = [
    {"paper": "Residual Momentum (Blitz, Huij y Martens 2011)", "estado": "implementado", "detalle": "Factores con ETFs en vez de Fama-French; long-only."},
    {"paper": "Momentum Crashes (Daniel y Moskowitz 2016)", "estado": "implementado", "detalle": "Sin GARCH; solo pata ganadora, exposición 0-100 %."},
    {"paper": "Factor Momentum and the Momentum Factor (Ehsani y Linnainmaa 2022)", "estado": "implementado", "detalle": "Factores long-only armados con el universo."},
    {"paper": "Betting Against Beta (Frazzini y Pedersen 2014)", "estado": "implementado (parcial)", "detalle": "Solo la pata de beta baja, sin apalancar: es la parte que se puede hacer sin vender en corto ni pedir prestado."},
    {"paper": "A Century of Evidence on Trend-Following (Hurst, Ooi y Pedersen 2017)", "estado": "implementado", "detalle": "Señales 1-3-12 meses, long-only."},
    {"paper": "Dynamic Trading with Predictable Returns and Transaction Costs (Gârleanu y Pedersen 2013)", "estado": "implementado", "detalle": "Operar una fracción hacia el objetivo; la fracción se elige solo con el período de entrenamiento."},
    {"paper": "Trading Costs of Asset Pricing Anomalies (Frazzini, Israel y Moskowitz 2018)", "estado": "usado", "detalle": "Escenarios de costos, costo de equilibrio y forma del impacto de mercado."},
    {"paper": "Does Academic Research Destroy Stock Return Predictability? (McLean y Pontiff 2016)", "estado": "usado", "detalle": "Expectativa realista = Sharpe publicado × (1 − 0,58)."},
    {"paper": "The Probability of Backtest Overfitting (Bailey, Borwein, López de Prado y Zhu 2017)", "estado": "usado", "detalle": "PBO por CSCV sobre todas las variantes probadas."},
    {"paper": "Replicating Anomalies (Hou, Xue y Zhang 2020)", "estado": "usado como criterio", "detalle": "La mayoría de las anomalías publicadas no se replican con criterios estrictos: por eso la corrección por pruebas múltiples."},
    {"paper": "Empirical Asset Pricing via Machine Learning (Gu, Kelly y Xiu 2020)", "estado": "adaptación lineal", "detalle": "Se usa la versión lineal (Fama-MacBeth) con 6 señales; el paper usa 94 características de empresas de CRSP/Compustat (pagas). Redes y árboles: fase 3."},
    {"paper": "Enhancing Time-Series Momentum with Deep Neural Networks (Lim, Zohren y Roberts 2019)", "estado": "pendiente (fase 3)", "detalle": "Necesita PyTorch: no entra en el servidor gratis (512 MB). Se puede correr en tu Mac."},
    {"paper": "Deep Learning Statistical Arbitrage (Guijarro-Ordóñez, Pelger y Zanotti)", "estado": "no aplicable hoy", "detalle": "Es long-short neutral al mercado: necesita vender en corto acciones, que en BYMA no se puede."},
    {"paper": "Attention Factors for Statistical Arbitrage (Epstein, Wang, Choi y Pelger)", "estado": "no aplicable hoy", "detalle": "Long-short neutral y con características fundamentales de cada empresa: mismas trabas que el anterior, más datos pagos."},
    {"paper": "The Expected Returns on Machine-Learning Strategies (SSRN 4702406)", "estado": "no leído", "detalle": "No pude leer el texto completo: no se inventa su metodología."},
    {"paper": "Fundamentally, Momentum is Fundamental Momentum (Novy-Marx 2015)", "estado": "pendiente", "detalle": "Necesita sorpresas de ganancias históricas sin mirar el futuro (Compustat / I/B/E/S). Yahoo da pocos años y no es confiable para backtest."},
    {"paper": "Market Intraday Momentum (Gao, Han, Li y Zhou 2018)", "estado": "no implementado", "detalle": "Necesita datos de cada 30 minutos de muchos años; no hay una fuente gratis confiable para BYMA."},
]


def comparar_publicados(filas: list) -> list:
    out = []
    for f in filas:
        p = PUBLICADOS.get(f["id"])
        if not p:
            continue
        esperable = p["sharpe"] * (1 - DECAIMIENTO_MP) if p["sharpe"] else None
        out.append({"id": f["id"], "nombre": f["nombre"], "muestra_paper": p["muestra"], "sharpe_paper": p["sharpe"],
                    "otro": p["otro"], "esperable_hoy": esperable, "sharpe_nuestro": f.get("sharpe_todo"),
                    "sharpe_nuestro_bruto": f.get("sharpe_bruto"), "sharpe_oos": f.get("sharpe_oos"),
                    "post_publicacion": f.get("post_publicacion"),
                    "diferencias": "Datos: precios de Yahoo de ~80 CEDEARs/acciones (hoy existentes) desde ~2010, no CRSP. Costos: BYMA minorista. Método: long-only, sin apalancamiento."})
    return out


def investigar(S: dict, bt: dict, corte, perfil: dict, costo_medio: float, srs_probados: list, variantes: dict,
               desde_i: int, votos: dict, f_hoy) -> dict:
    """Arma todo el laboratorio a partir de los backtests ya corridos."""
    from .quant import ESTRATEGIAS, metricas, sharpe_deflactado, sharpe_probabilistico
    esc = escenarios_costo(costo_medio)
    det = bt["detalle"]
    nombres = list(ESTRATEGIAS) + ["cartera"]
    p_raw, filas = {}, []
    for n in nombres:
        d = det[n]
        ex = d["r"] - d["rf"]
        tt = t_newey_west(ex, 6)
        p_raw[n] = float(1 - stats.norm.cdf(tt)) if tt is not None else None
        co = costos(d, bt["bench"], esc)
        oos = ex[ex.index >= corte]
        m = metricas(d["r"])
        reg = regimenes(ex, S)
        est = estabilidad(ex)
        info = ESTRATEGIAS.get(n, {})
        año = info.get("año")
        post = float((d.index.year > año).mean() * 100) if año else None
        filas.append({"id": n, "nombre": info.get("nombre", f"Tu cartera ({perfil['nombre']})"),
                      "tipo": "long-only", "sharpe_todo": _sh(ex), "sharpe_bruto": co["bruto_sharpe"], "sharpe_oos": _sh(oos),
                      "sortino": m.get("sortino"), "max_dd": m.get("max_dd"), "cvar": m.get("cvar95_mes"),
                      "cagr": m.get("cagr"), "cagr_bruto": co["bruto_cagr"], "vol": m.get("vol"),
                      "arit": float(d["r"].mean() * 12 * 100), "t_nw": tt, "psr": sharpe_probabilistico(ex),
                      "dsr": sharpe_deflactado(ex, srs_probados), "costos": co, "breakeven": co["breakeven_liquidez"],
                      "regimenes": reg, "min_regimen": min([v for v in reg.values() if v is not None], default=None),
                      "tercios": est["tercios"], "tercios_positivos": est["positivos"],
                      "min_tercio": min([v for v in est["tercios"] if v is not None], default=None),
                      "p_cambio": est["p_cambio"], "post_publicacion": post, "rotacion": co["rotacion_anual"]})
    aj = ajustes_multiples(p_raw)
    for f in filas:
        a = aj.get(f["id"], {})
        f.update(p=a.get("p"), p_holm=a.get("holm"), p_bh=a.get("bh"))
        f["clase"] = clasificar(f, esc)
    puntaje(filas)
    filas.sort(key=lambda f: -(f["puntaje"] or 0))
    clave_señ = ("_lab_señales", corte)      # no depende del perfil: se calcula una vez
    if clave_señ not in S:
        S[clave_señ] = analisis_señales(S, desde_i, corte)
    señ = S[clave_señ]
    ser_crisis = {n: det[n]["r"] for n in nombres}
    if bt["bench"] is not None:
        ser_crisis["sp500"] = bt["bench"]
    panico = bool(S.get("panico", pd.Series(dtype=bool)).get(f_hoy, False))
    bear = S.get("bear", pd.Series(dtype=float)).get(f_hoy)
    return {"ranking": filas, "criterios": CRITERIOS,
            "costos": {k: {"valor": round(v["valor"] * 100, 3), "detalle": v["detalle"]} for k, v in esc.items()},
            "costos_no_incluidos": COSTOS_NO_INCLUIDOS, "señales": señ,
            "oportunidades": oportunidades(S, señ["fm"], f_hoy, costo_medio, votos, S["vol"].loc[f_hoy]),
            "crisis": crisis(ser_crisis), "publicados": comparar_publicados(filas), "papers": PAPERS_ESTADO,
            "variantes": variantes, "n_pruebas": len(srs_probados),
            "mercado_hoy": {"panico": panico, "bajista_24m": None if bear is None or pd.isna(bear) else bool(bear),
                            "exposicion_momentum": round(float(S["dyn_exp"].get(f_hoy, 1.0)) * 100, 0)},
            "metodos_combo": asignacion.METODOS}
