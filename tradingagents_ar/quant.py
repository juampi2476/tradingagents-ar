"""MesaQuant (etapa 1): analista cuantitativo basado en papers.

Cada estrategia dice de qué paper sale y qué se adaptó. Todas son LONG-ONLY (un inversor minorista en
BYMA no puede vender en corto CEDEARs de forma práctica): en los papers originales son long-short, así
que acá son ADAPTACIONES, y se dice explícitamente.

Estrategias (señal a fin de mes con datos hasta ese día; se opera el mes siguiente: sin mirar el futuro):
  tsmom   Moskowitz, Ooi y Pedersen (2012), "Time series momentum", JFE 104(2).
          Señal: signo del retorno de los últimos 12 meses. Tamaño: inverso a la volatilidad ex-ante
          (EWMA diaria con centro de masa 60 días). Adaptación: solo se compran las de señal positiva.
  xsmom   Jegadeesh y Titman (1993), "Returns to buying winners and selling losers", JF 48(1).
          Ranking por retorno de 12 meses salteando el último (12-1); se compra el tercio ganador en
          partes iguales; rebalanceo mensual. Adaptación: sin la pata vendida (perdedores).
  trend   Hurst, Ooi y Pedersen (2017), "A century of evidence on trend-following investing" (AQR).
          Promedio de las señales de 1, 3 y 12 meses; tamaño inverso a la volatilidad. Long-only.
  value   Asness, Moskowitz y Pedersen (2013), "Value and momentum everywhere", JF 68(3).
          Para activos sin balance usan el retorno negativo de los últimos 5 años (meses -60 a -12);
          acá se usa ese mismo indicador para todos (adaptación: en acciones el paper usa libro/precio).
  valmom  Mismo paper: 50 % value + 50 % momentum (se compensan entre sí).
  Combinación por riesgo (paridad de riesgo entre estrategias) y control de volatilidad:
          Moreira y Muir (2017), "Volatility-managed portfolios", JF 72(4): la exposición se escala con
          la inversa de la varianza reciente, con tope de 100 % (sin apalancamiento); el resto, liquidez.

Validación: costos BYMA, prueba final reservada (últimos 3 años, no se usa para nada más),
bootstrap por bloques del Sharpe, Probabilistic y Deflated Sharpe Ratio (Bailey y López de Prado 2014),
Probability of Backtest Overfitting por CSCV (Bailey, Borwein, López de Prado y Zhu 2017).

Etapas siguientes (no implementadas todavía): pairs trading (Gatev, Goetzmann y Rouwenhorst 1999/2006),
arbitraje estadístico con PCA (Avellaneda y Lee 2010), 101 Formulaic Alphas (Kakushadze 2016),
carry (Koijen et al. 2018), quality (Asness, Frazzini y Pedersen 2019), machine learning (Gu, Kelly y
Xiu 2020), Deep Momentum Networks (Lim, Zohren y Roberts 2019), deep stat-arb (Guijarro-Ordóñez,
Pelger y Zanotti 2021) y noticias con modelos de lenguaje (Lopez-Lira y Tang 2023).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from scipy import stats

from .datos.cache import cacheado

# ------------------------------------------------------------------ universo
# ticker BYMA -> serie en USD que replica (subyacente en EE.UU., ADR, o la cripto para los ETF spot)
CEDEARS_Q = {
    "AAPL": "AAPL", "MSFT": "MSFT", "GOOGL": "GOOGL", "AMZN": "AMZN", "TSLA": "TSLA", "NVDA": "NVDA",
    "META": "META", "NFLX": "NFLX", "AMD": "AMD", "AVGO": "AVGO", "INTC": "INTC", "QCOM": "QCOM",
    "ORCL": "ORCL", "CRM": "CRM", "ADBE": "ADBE", "CSCO": "CSCO", "IBM": "IBM", "TSM": "TSM",
    "MELI": "MELI", "BABA": "BABA", "SHOP": "SHOP", "UBER": "UBER", "PYPL": "PYPL",
    "V": "V", "MA": "MA", "JPM": "JPM", "BAC": "BAC", "GS": "GS", "C": "C", "WFC": "WFC", "BRKB": "BRK-B",
    "KO": "KO", "PEP": "PEP", "PG": "PG", "WMT": "WMT", "COST": "COST", "MCD": "MCD", "NKE": "NKE",
    "SBUX": "SBUX", "DIS": "DIS", "HD": "HD", "JNJ": "JNJ", "PFE": "PFE", "MRK": "MRK", "ABBV": "ABBV",
    "LLY": "LLY", "UNH": "UNH", "XOM": "XOM", "CVX": "CVX", "PBR": "PBR", "VALE": "VALE", "CAT": "CAT",
    "BA": "BA", "GE": "GE", "T": "T", "VZ": "VZ",
    "SPY": "SPY", "QQQ": "QQQ", "DIA": "DIA", "IWM": "IWM", "EEM": "EEM", "EWZ": "EWZ", "XLE": "XLE",
    "XLF": "XLF", "SMH": "SMH", "GLD": "GLD", "SLV": "SLV",
}
LOCALES_Q = {"GGAL": "GGAL", "YPFD": "YPF", "PAMP": "PAM", "BMA": "BMA", "BBAR": "BBAR", "SUPV": "SUPV",
             "TGSU2": "TGS", "CEPU": "CEPU", "LOMA": "LOMA", "CRES": "CRESY", "EDN": "EDN", "TECO2": "TEO",
             "IRSA": "IRS", "VIST": "VIST"}
CRIPTO_Q = {"IBIT": "BTC-USD", "ETHA": "ETH-USD"}
CRIPTO = set(CRIPTO_Q)
BENCH = "SPY"

COSTO = 0.005 * 1.21 + 0.0008 + 0.0015   # comisión + IVA + derechos BYMA + spread/deslizamiento, por lado
PRUEBA_FINAL_MESES = 36

ESTRATEGIAS = {
    "tsmom": {"nombre": "Momentum de serie de tiempo", "paper": "Moskowitz, Ooi y Pedersen (2012), Journal of Financial Economics",
              "fiel": "Señal (signo de 12 meses) y tamaño por volatilidad ex-ante como en el paper.",
              "adaptacion": "Solo posiciones compradas (el paper también vende en corto) y sobre acciones/ETF en vez de futuros."},
    "xsmom": {"nombre": "Momentum relativo (ganadores)", "paper": "Jegadeesh y Titman (1993), Journal of Finance",
              "fiel": "Ranking por retorno 12-1 y cartera de ganadores en partes iguales.",
              "adaptacion": "Sin la pata de perdedores vendida; se compra el tercio ganador (no el decil) porque el universo es chico."},
    "trend": {"nombre": "Seguimiento de tendencia (1, 3 y 12 meses)", "paper": "Hurst, Ooi y Pedersen (2017), AQR",
              "fiel": "Promedio de las señales de 1, 3 y 12 meses y tamaño por volatilidad.",
              "adaptacion": "Solo compras; el paper usa 67 mercados de futuros."},
    "value": {"nombre": "Value (reversión de 5 años)", "paper": "Asness, Moskowitz y Pedersen (2013), Journal of Finance",
              "fiel": "Indicador de value para activos sin balance: retorno negativo de los meses -60 a -12.",
              "adaptacion": "Se usa ese indicador también para acciones (el paper usa libro/precio, que no hay histórico confiable acá)."},
    "valmom": {"nombre": "Value + momentum (50/50)", "paper": "Asness, Moskowitz y Pedersen (2013), Journal of Finance",
               "fiel": "Combinación 50/50 de value y momentum, que se compensan.",
               "adaptacion": "Long-only con los dos indicadores de arriba."},
}


def universo(opcion: str, propios: list[str] | None = None) -> dict:
    """ticker BYMA -> serie USD."""
    propios = [p.upper() for p in (propios or [])]
    todo = {**CEDEARS_Q, **LOCALES_Q, **CRIPTO_Q}
    if opcion == "propios":
        u = {t: todo[t] for t in propios if t in todo}
    else:
        u = {**CEDEARS_Q, **LOCALES_Q}
        if opcion != "sin_cripto":
            u.update(CRIPTO_Q)
        for t in propios:  # lo que ya tenés siempre entra, si hay serie
            if t in todo:
                u[t] = todo[t]
    u.setdefault(BENCH, CEDEARS_Q[BENCH])
    return u


# ------------------------------------------------------------------ datos

def precios_diarios(series: list[str], hasta: str, años: int = 16) -> pd.DataFrame:
    """Cierres diarios AJUSTADOS por dividendos y splits (retorno total), en USD."""
    import yfinance as yf
    desde = (pd.Timestamp(hasta) - pd.DateOffset(years=años)).strftime("%Y-%m-%d")
    fin = (pd.Timestamp(hasta) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    clave = f"quant|{hasta}|{años}|{','.join(sorted(series))}"

    def bajar():
        df = yf.download(sorted(set(series)), start=desde, end=fin, progress=False, auto_adjust=True,
                         group_by="column", threads=True)
        if df is None or df.empty:
            return pd.DataFrame()
        c = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": series[0]})
        c.index = pd.to_datetime(c.index).tz_localize(None)
        return c.sort_index()
    return cacheado(clave, bajar)


# ------------------------------------------------------------------ señales (todas con datos hasta fin de mes t)

def _vol_ex_ante(diario: pd.DataFrame) -> pd.DataFrame:
    """Volatilidad anualizada EWMA de retornos diarios, centro de masa 60 días (Moskowitz et al. 2012)."""
    r = diario.pct_change(fill_method=None)
    return np.sqrt((r ** 2).ewm(com=60, min_periods=60).mean() * 261)


def señales(diario: pd.DataFrame) -> dict:
    """Matrices mensuales (fin de mes x activo) que usan las estrategias."""
    m = diario.resample("ME").last()
    vol = _vol_ex_ante(diario).resample("ME").last()
    ret_1 = m.pct_change(1, fill_method=None)
    ret_3 = m.pct_change(3, fill_method=None)
    ret_12 = m.pct_change(12, fill_method=None)
    mom_12_1 = m.shift(1).pct_change(11, fill_method=None)        # meses -12 a -1
    value = -(m.shift(12).pct_change(48, fill_method=None))       # menos el retorno de los meses -60 a -12
    return {"precio": m, "vol": vol, "r1": ret_1, "r3": ret_3, "r12": ret_12, "mom": mom_12_1, "value": value}


def _inv_vol(mask: pd.Series, vol: pd.Series) -> pd.Series:
    w = (mask.astype(float) / vol.replace(0, np.nan)).fillna(0)
    return w / w.sum() if w.sum() > 0 else w


def _top(score: pd.Series, frac: float = 1 / 3, minimo: int = 3) -> pd.Series:
    s = score.dropna()
    if len(s) < minimo * 2:
        return pd.Series(0.0, index=score.index)
    n = max(minimo, int(round(len(s) * frac)))
    elegidos = s.sort_values(ascending=False).index[:n]
    w = pd.Series(0.0, index=score.index)
    w[elegidos] = 1 / n
    return w


def pesos_estrategia(nombre: str, S: dict, fecha) -> pd.Series:
    """Pesos objetivo (suman 1 o 0) a fin del mes `fecha`, solo con información disponible ese día."""
    vol = S["vol"].loc[fecha]
    ok = S["precio"].loc[fecha].notna() & vol.notna()
    if nombre == "tsmom":
        sig = S["r12"].loc[fecha]
        return _inv_vol((sig > 0) & ok, vol)
    if nombre == "trend":
        sc = (np.sign(S["r1"].loc[fecha]) + np.sign(S["r3"].loc[fecha]) + np.sign(S["r12"].loc[fecha])) / 3
        w = (sc.clip(lower=0) * ok / vol.replace(0, np.nan)).fillna(0)
        return w / w.sum() if w.sum() > 0 else w
    if nombre == "xsmom":
        return _top(S["mom"].loc[fecha].where(ok))
    if nombre == "value":
        return _top(S["value"].loc[fecha].where(ok))
    if nombre == "valmom":
        z = lambda x: (x - x.mean()) / x.std() if x.std() > 0 else x * 0  # noqa: E731
        v, mo = S["value"].loc[fecha].where(ok), S["mom"].loc[fecha].where(ok)
        both = pd.concat([z(v.dropna()), z(mo.dropna())], axis=1).dropna()
        if len(both) < 6:
            return pd.Series(0.0, index=vol.index)
        return _top((both.iloc[:, 0] + both.iloc[:, 1]) / 2).reindex(vol.index).fillna(0)
    raise ValueError(nombre)


# ------------------------------------------------------------------ backtest

PESO_MINIMO = 0.025  # posiciones más chicas no valen la comisión: se descartan y se reparte entre el resto


def _limitar(w: pd.Series, maximo: float, cripto_max: float) -> pd.Series:
    """Peso mínimo por posición, tope por activo y tope total de cripto; lo que sobra queda en liquidez."""
    tot = float(w.sum())
    if tot > 0:
        w = w.where(w >= PESO_MINIMO * tot, 0.0)
        w = w / w.sum() * tot if w.sum() > 0 else w
    w = w.clip(upper=maximo)
    c = [t for t in w.index if t in CRIPTO]
    if c and w[c].sum() > cripto_max:
        w[c] = w[c] * (cripto_max / w[c].sum()) if w[c].sum() > 0 else 0
    return w


def asignar(hist: pd.DataFrame, nombres: list[str]) -> pd.Series:
    """Cuánto riesgo va a cada estrategia, solo con su historia PASADA:
    paridad de riesgo (inversa a la volatilidad de 36 meses) y, como extensión propia, solo entran las
    estrategias con retorno promedio positivo en esos 36 meses (momentum de estrategias). Si ninguna
    cumple, todo queda en liquidez. Con menos de 24 meses de historia: partes iguales."""
    if len(hist) < 24:
        return pd.Series(1 / len(nombres), index=nombres)
    h = hist.tail(36)
    sd = h.std().replace(0, np.nan)
    a = ((1 / sd) * (h.mean() > 0)).fillna(0)
    return a / a.sum() if a.sum() > 0 else a


def backtest(diario: pd.DataFrame, nombres: list[str] | None = None, perfil: dict | None = None,
             desde_meses: int = 13, banda: float = 0.03) -> dict:
    """Backtest mensual. La señal de fin del mes t se aplica al retorno del mes t+1 (sin mirar el futuro).
    Costos: COSTO por cada peso que se compra o se vende."""
    nombres = nombres or list(ESTRATEGIAS)
    S = señales(diario)
    R = S["precio"].pct_change(fill_method=None)              # retorno del mes
    fechas = S["precio"].index
    perfil = perfil or {}
    maximo, cripto_max, vol_obj = perfil.get("max_activo", 1.0), perfil.get("cripto_max", 1.0), perfil.get("vol_obj")
    out = {n: {"r": [], "turn": [], "w": None} for n in nombres}
    combo = {"r": [], "turn": [], "w": pd.Series(0.0, index=diario.columns), "exp": []}
    rets_hist = {n: [] for n in nombres}
    idx = []
    for i in range(desde_meses + 48, len(fechas) - 1):   # 5 años de historia para value
        f, sig = fechas[i], fechas[i + 1]
        r_sig = R.loc[sig].fillna(0)
        pesos_hoy = {}
        for n in nombres:
            w = pesos_estrategia(n, S, f).reindex(diario.columns).fillna(0)
            pesos_hoy[n] = w
            prev = out[n]["w"] if out[n]["w"] is not None else w * 0
            turn = float((w - prev).abs().sum())
            r = float((w * r_sig).sum()) - turn * COSTO
            out[n]["r"].append(r)
            out[n]["turn"].append(turn)
            # los pesos derivan con los precios hasta el próximo rebalanceo
            drift = w * (1 + r_sig)
            out[n]["w"] = drift / drift.sum() * w.sum() if drift.sum() > 0 else w
        # --- combinación: paridad de riesgo entre estrategias (vol de 36 meses previos) y control de vol
        hist = pd.DataFrame({n: out[n]["r"][:-1] for n in nombres})
        a = asignar(hist, nombres)
        wc = sum(pesos_hoy[n] * a[n] for n in nombres)
        wc = _limitar(wc, maximo, cripto_max)
        exp = 1.0
        if vol_obj:
            # Moreira y Muir: exposición ∝ 1/varianza reciente; acá con la vol de los pesos actuales
            ventana = diario.loc[:f].tail(126).pct_change(fill_method=None)
            cols = wc[wc > 0].index
            if len(cols):
                cov = ventana[cols].cov().fillna(0) * 252
                v = float(np.sqrt(max(wc[cols] @ cov.values @ wc[cols], 1e-12)))
                exp = min(1.0, vol_obj / v) if v > 0 else 1.0
        wc = wc * exp
        # banda de no operar (igual que las órdenes reales): si un activo está cerca de su objetivo, no se toca
        prev = combo["w"].reindex(wc.index).fillna(0)
        wc = wc.where((wc - prev).abs() >= banda, prev)
        if wc.sum() > 1:
            wc = wc / wc.sum()
        turn = float((wc - combo["w"]).abs().sum())
        r = float((wc * r_sig).sum()) - turn * COSTO
        combo["r"].append(r)
        combo["turn"].append(turn)
        combo["exp"].append(float(wc.sum()))
        drift = wc * (1 + r_sig)
        combo["w"] = drift  # la parte en liquidez queda quieta (sin rendimiento: conservador)
        tot = float(drift.sum() + (1 - wc.sum()))
        combo["w"] = drift / tot if tot > 0 else drift
        idx.append(sig)
    idx = pd.DatetimeIndex(idx)
    series = {n: pd.Series(out[n]["r"], idx) for n in nombres}
    series["cartera"] = pd.Series(combo["r"], idx)
    bench = R[BENCH].reindex(idx).fillna(0) if BENCH in R else None
    ew = R.reindex(idx).mean(axis=1).fillna(0)
    turnover = {n: float(np.mean(out[n]["turn"]) * 12) for n in nombres}
    turnover["cartera"] = float(np.mean(combo["turn"]) * 12)
    return {"series": series, "bench": bench, "iguales": ew, "turnover": turnover,
            "exposicion_media": float(np.mean(combo["exp"])) if combo["exp"] else None,
            "ultimos_pesos": {n: pesos_hoy[n] for n in nombres} if len(idx) else {}}


# ------------------------------------------------------------------ métricas

def metricas(r: pd.Series, bench: pd.Series | None = None, turnover: float | None = None) -> dict:
    r = r.dropna()
    if len(r) < 12:
        return {}
    eq = (1 + r).cumprod()
    años = len(r) / 12
    cagr = eq.iloc[-1] ** (1 / años) - 1
    vol = r.std() * math.sqrt(12)
    baja = r[r < 0].std() * math.sqrt(12) if (r < 0).sum() > 1 else np.nan
    dd = 1 - eq / eq.cummax()
    mdd = float(dd.max())
    var95 = -float(np.quantile(r, 0.05))
    cvar95 = -float(r[r <= np.quantile(r, 0.05)].mean())
    ganan, pierden = r[r > 0].sum(), -r[r < 0].sum()
    out = {"total": float(eq.iloc[-1] - 1) * 100, "cagr": cagr * 100, "vol": vol * 100,
           "sharpe": float(r.mean() / r.std() * math.sqrt(12)) if r.std() > 0 else None,
           "sortino": float(r.mean() * 12 / baja) if baja and baja > 0 else None,
           "calmar": float(cagr / mdd) if mdd > 0 else None, "max_dd": mdd * 100,
           "var95_mes": var95 * 100, "cvar95_mes": cvar95 * 100,
           "win_rate": float((r > 0).mean() * 100), "profit_factor": float(ganan / pierden) if pierden > 0 else None,
           "meses": len(r), "turnover_anual": turnover * 100 if turnover is not None else None}
    if bench is not None:
        b = bench.reindex(r.index).fillna(0)
        if b.std() > 0:
            beta = float(np.cov(r, b)[0, 1] / b.var())
            alpha = float((r.mean() - beta * b.mean()) * 12)
            act = r - b
            out.update(beta=beta, alpha=alpha * 100,
                       info_ratio=float(act.mean() / act.std() * math.sqrt(12)) if act.std() > 0 else None)
    return out


def sharpe_bootstrap(r: pd.Series, n: int = 2000, bloque: int = 6, semilla: int = 3) -> tuple[float, float]:
    """Intervalo de confianza 90 % del Sharpe anual por bootstrap estacionario por bloques."""
    from .riesgo import indices_bootstrap
    x = r.dropna().values
    if len(x) < 24:
        return (np.nan, np.nan)
    idx = indices_bootstrap(len(x), len(x), n, bloque, np.random.default_rng(semilla))
    m = x[idx]
    sh = m.mean(1) / m.std(1, ddof=1) * math.sqrt(12)
    return float(np.percentile(sh, 5)), float(np.percentile(sh, 95))


def sharpe_probabilistico(r: pd.Series, sr_ref: float = 0.0) -> float:
    """PSR (Bailey y López de Prado 2012): probabilidad de que el Sharpe verdadero supere sr_ref,
    corrigiendo por asimetría y curtosis. Sharpe en unidades MENSUALES."""
    x = r.dropna().values
    n = len(x)
    if n < 12 or x.std() == 0:
        return np.nan
    sr = x.mean() / x.std(ddof=1)
    g3, g4 = stats.skew(x), stats.kurtosis(x, fisher=False)
    den = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr ** 2))
    return float(stats.norm.cdf((sr - sr_ref) * math.sqrt(n - 1) / den))


def sharpe_deflactado(r: pd.Series, srs_probados: list[float]) -> float:
    """DSR (Bailey y López de Prado 2014): PSR contra el Sharpe máximo esperado por azar después de
    probar N estrategias (varianza de los Sharpe probados). Sharpes en unidades mensuales."""
    N = max(2, len(srs_probados))
    v = float(np.var(srs_probados, ddof=1)) if len(srs_probados) > 1 else 0.0
    e = 0.5772156649
    sr0 = math.sqrt(v) * ((1 - e) * stats.norm.ppf(1 - 1 / N) + e * stats.norm.ppf(1 - 1 / (N * math.e)))
    return sharpe_probabilistico(r, sr0)


def pbo_cscv(M: pd.DataFrame, S: int = 8) -> float | None:
    """Probability of Backtest Overfitting por validación cruzada simétrica combinatoria
    (Bailey, Borwein, López de Prado y Zhu 2017). M: retornos (meses x estrategias)."""
    from itertools import combinations
    M = M.dropna()
    T = len(M) // S * S
    if T < S * 6 or M.shape[1] < 2:
        return None
    bloques = np.array_split(M.tail(T).values, S)
    logits = []
    for tr in combinations(range(S), S // 2):
        te = [i for i in range(S) if i not in tr]
        A = np.vstack([bloques[i] for i in tr])
        B = np.vstack([bloques[i] for i in te])
        sa = A.mean(0) / A.std(0, ddof=1)
        sb = B.mean(0) / B.std(0, ddof=1)
        mejor = int(np.nanargmax(sa))
        rango = stats.rankdata(sb)[mejor] / (len(sb) + 1)
        logits.append(math.log(rango / (1 - rango)))
    return float(np.mean(np.array(logits) <= 0))


# ------------------------------------------------------------------ análisis completo

PERFILES = {
    "conservador": {"nombre": "Conservador", "vol_obj": 0.08, "max_activo": 0.10, "cripto_max": 0.0,
                    "desc": "Prioriza no perder: volatilidad objetivo 8 % anual, máximo 10 % por activo, sin cripto."},
    "moderado": {"nombre": "Moderado", "vol_obj": 0.12, "max_activo": 0.12, "cripto_max": 0.05,
                 "desc": "Equilibrio: volatilidad objetivo 12 % anual, máximo 12 % por activo, hasta 5 % en cripto."},
    "agresivo": {"nombre": "Agresivo", "vol_obj": 0.18, "max_activo": 0.15, "cripto_max": 0.10,
                 "desc": "Busca más retorno: volatilidad objetivo 18 % anual, máximo 15 % por activo, hasta 10 % en cripto."},
    "muy_agresivo": {"nombre": "Muy agresivo", "vol_obj": 0.25, "max_activo": 0.20, "cripto_max": 0.20,
                     "desc": "Acepta caídas grandes: volatilidad objetivo 25 % anual, máximo 20 % por activo, hasta 20 % en cripto."},
}


def perfil_de_respuestas(resp: dict) -> tuple[str, int]:
    """Cuestionario de 5 preguntas, cada una de 1 a 4 puntos."""
    claves = ("horizonte", "caida", "objetivo", "experiencia", "proporcion")
    p = sum(int(resp.get(k, 2)) for k in claves)
    if p <= 8:
        return "conservador", p
    if p <= 12:
        return "moderado", p
    if p <= 16:
        return "agresivo", p
    return "muy_agresivo", p


def diario_universo(hasta: str, opcion_universo: str = "con_cripto", propios: list[str] | None = None) -> pd.DataFrame:
    """Precios diarios en USD con las columnas renombradas al ticker de BYMA."""
    U = universo(opcion_universo, propios)
    diario = precios_diarios(sorted(set(U.values())), hasta)
    if diario is None or diario.empty:
        return pd.DataFrame()
    cols = {}
    for t, s in U.items():
        if s in diario.columns:
            cols[t] = diario[s]
    d = pd.DataFrame(cols)
    return d.loc[:, d.notna().sum() > 260]


def seguimiento_papel(historial: list, diario: pd.DataFrame) -> dict | None:
    """Resultado en papel de seguir las recomendaciones anteriores (en USD, sin costos), contra el S&P 500."""
    h = sorted([x for x in historial if x.get("pesos")], key=lambda x: x["fecha"])
    if len(h) < 1 or diario.empty:
        return None
    valor, bench, tramos = 1.0, 1.0, []
    for i, rec in enumerate(h):
        ini = pd.Timestamp(rec["fecha"])
        fin = pd.Timestamp(h[i + 1]["fecha"]) if i + 1 < len(h) else diario.index[-1]
        p0, p1 = diario.loc[:ini].iloc[-1] if len(diario.loc[:ini]) else None, diario.loc[:fin].iloc[-1]
        if p0 is None or fin <= ini:
            continue
        r = (p1 / p0 - 1).fillna(0)
        w = pd.Series(rec["pesos"])
        rp = float((w * r.reindex(w.index).fillna(0)).sum())
        rb = float(r.get(BENCH, 0))
        valor *= 1 + rp
        bench *= 1 + rb
        tramos.append({"desde": rec["fecha"], "hasta": fin.strftime("%Y-%m-%d"), "cartera": round(rp * 100, 2),
                       "sp500": round(rb * 100, 2)})
    if not tramos:
        return None
    return {"desde": h[0]["fecha"], "cartera": round((valor - 1) * 100, 2), "sp500": round((bench - 1) * 100, 2),
            "tramos": tramos[-12:]}


def analizar(hasta: str, perfil_id: str, opcion_universo: str = "con_cripto", propios: list[str] | None = None,
             banda: float = 0.03) -> dict:
    diario = diario_universo(hasta, opcion_universo, propios)
    if diario.empty:
        return {"error": "No se pudieron bajar los precios."}
    perfil = PERFILES[perfil_id]
    bt = backtest(diario, perfil=perfil, banda=banda)
    sr = bt["series"]
    if len(sr["cartera"]) < 48:
        return {"error": "Hace falta más historia para un backtest confiable."}
    corte = sr["cartera"].index[-PRUEBA_FINAL_MESES]
    nombres = list(ESTRATEGIAS)
    M = pd.DataFrame({n: sr[n] for n in nombres})
    srs_mens = [float(M[n].mean() / M[n].std()) for n in nombres if M[n].std() > 0]
    filas = []
    for n in nombres + ["cartera"]:
        r = sr[n]
        ins, oos = r[r.index < corte], r[r.index >= corte]
        lo, hi = sharpe_bootstrap(r)
        filas.append({
            "id": n, "nombre": ESTRATEGIAS[n]["nombre"] if n in ESTRATEGIAS else f"Tu cartera ({perfil['nombre']})",
            "paper": ESTRATEGIAS.get(n, {}).get("paper", "Combinación por paridad de riesgo + control de volatilidad (Moreira y Muir 2017)"),
            "todo": metricas(r, bt["bench"], bt["turnover"][n]), "dentro": metricas(ins, bt["bench"]),
            "prueba_final": metricas(oos, bt["bench"]),
            "sharpe_ic90": [lo, hi], "psr": sharpe_probabilistico(r), "dsr": sharpe_deflactado(r, srs_mens),
            "curva": [round(float(x), 4) for x in (1 + r).cumprod().values]})
    bench_m = metricas(bt["bench"], None) if bt["bench"] is not None else {}
    bench_oos = metricas(bt["bench"][bt["bench"].index >= corte]) if bt["bench"] is not None else {}
    ew_m, ew_oos = metricas(bt["iguales"]), metricas(bt["iguales"][bt["iguales"].index >= corte])
    pbo = pbo_cscv(M)
    # ---------- cartera de hoy (datos hasta el último fin de mes completo o hasta hoy)
    S = señales(diario)
    f = S["precio"].index[-1]
    a = asignar(M, nombres)
    pes = {n: pesos_estrategia(n, S, f).reindex(diario.columns).fillna(0) for n in nombres}
    w = sum(pes[n] * a[n] for n in nombres)
    w = _limitar(w, perfil["max_activo"], perfil["cripto_max"])
    ventana = diario.tail(126).pct_change(fill_method=None)
    cols = w[w > 0].index
    v = float(np.sqrt(max(w[cols] @ (ventana[cols].cov().fillna(0) * 252).values @ w[cols], 1e-12))) if len(cols) else 0
    exp = min(1.0, perfil["vol_obj"] / v) if v > 0 else 1.0
    w = (w * exp)
    # ---------- reporte por activo
    activos = []
    for t in diario.columns:
        votos = [n for n in nombres if pes[n].get(t, 0) > 0]
        r12, mom, val = S["r12"].loc[f].get(t), S["mom"].loc[f].get(t), S["value"].loc[f].get(t)
        vol_t = S["vol"].loc[f].get(t)
        tr = [np.sign(S[k].loc[f].get(t)) for k in ("r1", "r3", "r12")]
        activos.append({"ticker": t, "peso": round(float(w.get(t, 0)) * 100, 2), "estrategias": votos,
                        "n_estrategias": len(votos), "r12": _pct(r12), "mom_12_1": _pct(mom), "value_5a": _pct(val),
                        "tendencia": float(np.nanmean(tr)) if not all(pd.isna(x) for x in tr) else None,
                        "vol": _pct(vol_t), "cripto": t in CRIPTO})
    activos.sort(key=lambda x: (-x["peso"], -x["n_estrategias"]))
    return {"fecha_señal": diario.index[-1].strftime("%Y-%m-%d"), "perfil": {**perfil, "id": perfil_id},
            "corte_prueba_final": corte.strftime("%Y-%m-%d"), "desde": sr["cartera"].index[0].strftime("%Y-%m-%d"),
            "hasta": sr["cartera"].index[-1].strftime("%Y-%m-%d"),
            "fechas": [d.strftime("%Y-%m") for d in sr["cartera"].index],
            "estrategias": filas, "pbo": pbo,
            "bench": {"nombre": "S&P 500 (SPY)", "todo": bench_m, "prueba_final": bench_oos,
                      "curva": [round(float(x), 4) for x in (1 + bt["bench"]).cumprod().values] if bt["bench"] is not None else []},
            "iguales": {"todo": ew_m, "prueba_final": ew_oos},
            "asignacion_estrategias": {n: round(float(a[n]) * 100, 1) for n in nombres},
            # retornos mensuales netos de costos (para el simulador de la página)
            "retornos": {n: [round(float(x), 5) for x in sr[n].values] for n in nombres + ["cartera"]},
            "retornos_bench": [round(float(x), 5) for x in bt["bench"].values] if bt["bench"] is not None else [],
            "exposicion": round(float(w.sum()) * 100, 1), "liquidez": round((1 - float(w.sum())) * 100, 1),
            "vol_estimada": round(v * exp * 100, 1),
            "pesos": {t: round(float(x), 4) for t, x in w.items() if x > 0.0005},
            "activos": activos, "universo": len(diario.columns),
            "info_estrategias": ESTRATEGIAS, "costo_lado": round(COSTO * 100, 3),
            "sesgos": ["Supervivencia: el universo son los CEDEARs que existen HOY; empresas que quebraron o se dejaron de cotizar no están, y eso infla los resultados del pasado.",
                       "Las señales se calculan con el precio del subyacente en dólares; el CEDEAR puede desviarse por el CCL y por el spread.",
                       "La liquidez se supone sin rendimiento (conservador): en la realidad podría rendir algo en dólares.",
                       "Antes de 2024 los ETF de bitcoin y ether no existían: se usa el precio de la cripto."]}


def _pct(x):
    return None if x is None or pd.isna(x) else round(float(x) * 100, 1)


# ------------------------------------------------------------------ órdenes sobre la cartera real

def ordenes(valuacion: dict, pesos: dict, precios_ars: dict, banda: float = 0.03) -> dict:
    """Compara la cartera real (en pesos) con los pesos objetivo y arma órdenes en unidades."""
    total = float(valuacion["total_ars"])
    actual = {p["ticker"]: float(p["valor_ars"]) for p in valuacion["posiciones"] if p.get("tipo") != "futuro"}
    filas = []
    for t in sorted(set(actual) | set(pesos)):
        va, w_obj = actual.get(t, 0.0), float(pesos.get(t, 0.0))
        w_act = va / total if total else 0
        dif = w_obj - w_act
        precio = precios_ars.get(t)
        if abs(dif) < banda and not (w_obj == 0 and va > 0 and w_act < banda):
            acc = "mantener"
        else:
            acc = "comprar" if dif > 0 else "vender"
        unidades = int(abs(dif) * total / precio) if precio and acc != "mantener" else None
        if acc == "vender" and w_obj == 0 and precio:
            pos = next((p for p in valuacion["posiciones"] if p["ticker"] == t), None)
            unidades = int(pos.get("cantidad") or unidades or 0) if pos else unidades
        if acc != "mantener" and unidades == 0:
            acc = "mantener"
        filas.append({"ticker": t, "accion": acc, "peso_actual": round(w_act * 100, 1), "peso_objetivo": round(w_obj * 100, 1),
                      "unidades": unidades, "monto_ars": round(abs(dif) * total, 0) if acc != "mantener" else 0,
                      "precio_ars": precio})
    orden = {"vender": 0, "comprar": 1, "mantener": 2}
    filas.sort(key=lambda f: (orden[f["accion"]], -f["monto_ars"]))
    return {"filas": filas, "total_ars": total,
            "liquidez_objetivo": round((1 - sum(pesos.values())) * 100, 1)}
