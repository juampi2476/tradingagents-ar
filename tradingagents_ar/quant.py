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

from . import asignacion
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
    "tsmom": {"nombre": "Momentum de serie de tiempo", "paper": "Moskowitz, Ooi y Pedersen (2012), Journal of Financial Economics", "año": 2012,
              "fiel": "Señal (signo de 12 meses) y tamaño por volatilidad ex-ante como en el paper.",
              "adaptacion": "Solo posiciones compradas (el paper también vende en corto) y sobre acciones/ETF en vez de futuros."},
    "xsmom": {"nombre": "Momentum relativo (ganadores)", "paper": "Jegadeesh y Titman (1993), Journal of Finance", "año": 1993,
              "fiel": "Ranking por retorno 12-1 y cartera de ganadores en partes iguales.",
              "adaptacion": "Sin la pata de perdedores vendida; se compra el tercio ganador (no el decil) porque el universo es chico."},
    "trend": {"nombre": "Seguimiento de tendencia (1, 3 y 12 meses)", "paper": "Hurst, Ooi y Pedersen (2017), AQR", "año": 2017,
              "fiel": "Promedio de las señales de 1, 3 y 12 meses y tamaño por volatilidad.",
              "adaptacion": "Solo compras; el paper usa 67 mercados de futuros."},
    "value": {"nombre": "Value (reversión de 5 años)", "paper": "Asness, Moskowitz y Pedersen (2013), Journal of Finance", "año": 2013,
              "fiel": "Indicador de value para activos sin balance: retorno negativo de los meses -60 a -12.",
              "adaptacion": "Se usa ese indicador también para acciones (el paper usa libro/precio, que no hay histórico confiable acá)."},
    "valmom": {"nombre": "Value + momentum (50/50)", "paper": "Asness, Moskowitz y Pedersen (2013), Journal of Finance", "año": 2013,
               "fiel": "Combinación 50/50 de value y momentum, que se compensan.",
               "adaptacion": "Long-only con los dos indicadores de arriba."},
    "resmom": {"nombre": "Momentum residual", "paper": "Blitz, Huij y Martens (2011), Journal of Empirical Finance", "año": 2011,
               "fiel": "Regresión de 36 meses de cada activo contra 3 factores (mercado, tamaño, value); se suman los residuos de los meses -12 a -2 y se dividen por su desvío; se compran los mejores.",
               "adaptacion": "Los factores de Fama-French (base CRSP, paga) se reemplazan por ETFs: mercado = SPY − tasa libre, tamaño = IWM − SPY, value = IWD − IWF. Long-only, tercio superior en vez de decil long-short."},
    "dynmom": {"nombre": "Momentum dinámico (anti-crash)", "paper": "Daniel y Moskowitz (2016), Journal of Financial Economics", "año": 2016,
               "fiel": "Exposición proporcional a μ/σ² del momentum: μ se pronostica con una regresión sobre (mercado bajista de 24 meses) × (varianza del mercado de 126 días), estimada solo con el pasado; σ² es la varianza realizada de 126 días de la cartera ganadores-menos-perdedores.",
               "adaptacion": "Se compra solo la pata ganadora y la exposición va de 0 a 100 % (sin apalancamiento ni venta en corto). Sin GARCH: solo la varianza realizada. La escala se fija con la mediana de μ/σ² pasada."},
    "facmom": {"nombre": "Momentum de factores", "paper": "Ehsani y Linnainmaa (2022), Journal of Finance", "año": 2019,
               "fiel": "Se invierte en los factores cuyo retorno de los últimos 12 meses fue positivo (los factores tienen autocorrelación).",
               "adaptacion": "Factores long-only construidos acá: mercado, momentum, value, beta baja y momentum residual (cada uno medido contra el promedio del universo); se compra la pata comprada de los que vienen ganando, con paridad de riesgo."},
    "bab": {"nombre": "Beta baja (betting against beta)", "paper": "Frazzini y Pedersen (2014), Journal of Financial Economics", "año": 2014,
            "fiel": "Beta = correlación de 5 años (retornos de 3 días superpuestos) × volatilidad de 1 año / volatilidad del mercado, encogida 0,6 β + 0,4. Pesos por rango.",
            "adaptacion": "Solo la pata de beta baja y sin apalancarla a beta 1 (en el paper se apalanca y se vende la de beta alta): acá es una cartera defensiva, que rinde menos que el mercado en alzas."},
    "spy_trend": {"nombre": "S&P 500 con filtro de tendencia", "paper": "Moskowitz, Ooi y Pedersen (2012); Hurst, Ooi y Pedersen (2017)", "año": 2012,
                  "fiel": "Momentum de serie de tiempo aplicado al índice: comprado si su retorno de 12 meses supera la tasa sin riesgo.",
                  "adaptacion": "En vez de vender en corto cuando la señal es negativa, pasa a liquidez (letras del Tesoro de EE.UU.)."},
}
SATELITES = ["tsmom", "xsmom", "trend", "value", "valmom", "resmom", "dynmom", "facmom", "bab"]
NUCLEO = "spy_trend"
FACTORES_ETF = ["SPY", "IWM", "IWD", "IWF"]
PATAS = {"momentum": "xsmom", "value": "value", "beta_baja": "bab", "residual": "resmom"}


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

def _habiles(diario: pd.DataFrame) -> pd.DataFrame:
    """Solo días hábiles (la cripto cotiza el fin de semana: su movimiento se junta en el lunes) y sin
    huecos de feriados distintos entre mercados (se arrastra el último precio hasta 3 días)."""
    d = diario[diario.index.dayofweek < 5]
    return d.ffill(limit=3)


def _vol_ex_ante(diario: pd.DataFrame) -> pd.DataFrame:
    """Volatilidad anualizada EWMA de retornos diarios, centro de masa 60 días (Moskowitz et al. 2012)."""
    r = _habiles(diario).pct_change(fill_method=None)
    return np.sqrt((r ** 2).ewm(com=60, min_periods=60).mean() * 261)


def factores(hasta: str) -> pd.DataFrame | None:
    """Factores mensuales con ETFs (en lugar de los de Fama-French, que salen de CRSP):
    mkt = SPY, smb = IWM − SPY (empresas chicas menos grandes), hml = IWD − IWF (value menos growth)."""
    try:
        d = precios_diarios(FACTORES_ETF, hasta)
        if d is None or d.empty or not set(FACTORES_ETF) <= set(d.columns):
            return None
        m = d.resample("ME").last().pct_change(fill_method=None)
        return pd.DataFrame({"mkt": m["SPY"], "smb": m["IWM"] - m["SPY"], "hml": m["IWD"] - m["IWF"]})
    except Exception:  # noqa: BLE001
        return None


def _betas(dh: pd.DataFrame, fechas: pd.DatetimeIndex) -> pd.DataFrame:
    """Beta de Frazzini y Pedersen (2014): ρ (5 años, retornos log de 3 días superpuestos, mínimo 750 días)
    × σ_i / σ_m (1 año de retornos log diarios, mínimo 120), encogida: 0,6 β + 0,4 · 1."""
    if BENCH not in dh:
        return pd.DataFrame(np.nan, index=fechas, columns=dh.columns)
    lr = np.log(dh).diff()
    r3 = lr.rolling(3).sum()
    rho = r3.rolling(1260, min_periods=750).corr(r3[BENCH])
    sd = lr.rolling(252, min_periods=120).std()
    b = rho.mul(sd).div(sd[BENCH], axis=0)
    return (0.6 * b + 0.4).reindex(fechas, method="ffill")


def _momentum_residual(R: pd.DataFrame, rf_m: pd.Series, fac: pd.DataFrame | None) -> pd.DataFrame:
    """Blitz, Huij y Martens (2011): para cada activo, regresión de 36 meses del exceso de retorno contra los
    factores; puntaje = suma de los residuos de los meses -12 a -2 dividida por su desvío estándar."""
    fechas = R.index
    out = pd.DataFrame(np.nan, index=fechas, columns=R.columns)
    Rx = R.sub(rf_m, axis=0)
    if fac is not None and len(fac.dropna()) > 36:
        F = fac.reindex(fechas)
        X = np.column_stack([F["mkt"] - rf_m, F["smb"], F["hml"]])
    elif BENCH in R:
        X = (R[BENCH] - rf_m).values[:, None]
    else:
        return out
    Y = Rx.values
    for i in range(36, len(fechas)):
        x = X[i - 35:i + 1]
        if np.isnan(x).any():
            continue
        y = Y[i - 35:i + 1]
        ok = ~np.isnan(y).any(0)
        if ok.sum() < 3:
            continue
        Xc = np.column_stack([np.ones(36), x])
        b = np.linalg.lstsq(Xc, y[:, ok], rcond=None)[0]
        e = y[:, ok] - Xc @ b               # el alfa (constante) queda fuera del residuo, como en el paper
        form = e[-12:-1]                     # meses t-12 a t-2 respecto del mes en que se invierte
        sd = form.std(0, ddof=1)
        out.iloc[i, np.where(ok)[0]] = np.where(sd > 0, form.sum(0) / np.where(sd > 0, sd, 1), np.nan)
    if BENCH in out:
        out[BENCH] = np.nan                  # el índice no tiene residuo contra sí mismo
    return out


def _momentum_dinamico(dh: pd.DataFrame, S: dict) -> None:
    """Daniel y Moskowitz (2016), adaptado a long-only. Guarda en S: wml (retorno mensual de ganadores menos
    perdedores, solo para estimar), dyn_exp (exposición 0-1 a los ganadores), panico (bajista + volátil)."""
    fechas, R = S["precio"].index, S["R"]
    dret = dh.pct_change(fill_method=None)
    wml = pd.Series(np.nan, index=fechas)
    patas = {}
    for i in range(len(fechas)):
        mo = S["mom"].iloc[i].dropna()
        if len(mo) < 9:
            continue
        n = max(3, int(round(len(mo) / 3)))
        s = mo.sort_values()
        patas[fechas[i]] = (list(s.index[-n:]), list(s.index[:n]))
        if i + 1 < len(fechas):
            wml.iloc[i + 1] = R.iloc[i + 1][s.index[-n:]].mean() - R.iloc[i + 1][s.index[:n]].mean()
    if BENCH not in S["precio"]:
        S.update(wml=wml, dyn_exp=pd.Series(1.0, index=fechas), panico=pd.Series(False, index=fechas))
        return
    spy = S["precio"][BENCH]
    bear = ((spy / spy.shift(24) - 1) < 0).astype(float).where(spy.shift(24).notna())
    var_m = dret[BENCH].rolling(126, min_periods=100).var().reindex(fechas, method="ffill")
    x = bear * var_m
    q = pd.Series(np.nan, index=fechas)
    for i, f in enumerate(fechas):
        if f not in patas or pd.isna(x.iloc[i]):
            continue
        D = pd.DataFrame({"y": wml.iloc[1:i + 1].values, "x": x.iloc[0:i].values}).dropna()
        if len(D) >= 36 and D["x"].std() > 0:
            b, a = np.polyfit(D["x"], D["y"], 1)
            mu = a + b * x.iloc[i]
        elif len(D) >= 12:
            mu = D["y"].mean()
        else:
            continue
        win, los = patas[f]
        pos = dret.index.searchsorted(f, side="right")
        ventana = dret.iloc[max(0, pos - 126):pos]
        sig2 = float((ventana[win].mean(axis=1) - ventana[los].mean(axis=1)).var() * 21)
        if sig2 > 0:
            q.iloc[i] = mu / sig2
    exp = pd.Series(1.0, index=fechas)
    for i in range(len(fechas)):
        qi = q.iloc[i]
        if pd.isna(qi):
            continue
        pasado = q.iloc[:i]
        pasado = pasado[pasado > 0]
        if qi <= 0:
            exp.iloc[i] = 0.0
        elif len(pasado) >= 12:
            exp.iloc[i] = float(min(1.0, qi / pasado.median()))
    panico = (bear == 1) & (var_m > var_m.expanding(36).quantile(0.75))
    S.update(wml=wml, dyn_exp=exp, panico=panico.fillna(False), bear=bear, var_m=var_m)


def _patas(S: dict) -> None:
    """Retornos de los 'factores' long-only (pata comprada menos el promedio del universo; mercado = SPY
    menos la tasa libre) para el momentum de factores. El retorno del mes t+1 usa los pesos de fin de t."""
    fechas, R = S["precio"].index, S["R"]
    ew = R.mean(axis=1)
    cols = list(PATAS) + (["mercado"] if BENCH in R else [])
    ret = pd.DataFrame(np.nan, index=fechas, columns=cols)
    W = {k: {} for k in PATAS}
    for i, f in enumerate(fechas):
        for k, n in PATAS.items():
            w = pesos_estrategia(n, S, f)
            W[k][f] = w
            if i + 1 < len(fechas) and w.sum() > 0:
                ret.iloc[i + 1, cols.index(k)] = float((w * R.iloc[i + 1].fillna(0)).sum()) - float(ew.iloc[i + 1])
        if "mercado" in cols and i + 1 < len(fechas):
            ret.iloc[i + 1, cols.index("mercado")] = R[BENCH].iloc[i + 1] - S["rf_m"].iloc[i]
    S["patas_w"], S["patas_r"] = W, ret


def señales(diario: pd.DataFrame, rf_anual: pd.Series | None = None, fac: pd.DataFrame | None = None) -> dict:
    """Matrices mensuales (fin de mes x activo) que usan las estrategias. Todo con datos hasta fin de mes."""
    dh = _habiles(diario)
    m = diario.resample("ME").last()
    fechas = m.index
    vol = _vol_ex_ante(diario).resample("ME").last().reindex(fechas)
    rf = (rf_anual.reindex(fechas, method="ffill").fillna(0) if rf_anual is not None else pd.Series(0.0, index=fechas))
    S = {"precio": m, "vol": vol, "R": m.pct_change(fill_method=None),
         "r1": m.pct_change(1, fill_method=None), "r3": m.pct_change(3, fill_method=None),
         "r12": m.pct_change(12, fill_method=None),
         "mom": m.shift(1).pct_change(11, fill_method=None),          # meses -12 a -1
         "value": -(m.shift(12).pct_change(48, fill_method=None)),    # menos el retorno de los meses -60 a -12
         "rf_anual": rf, "rf_m": (1 + rf) ** (1 / 12) - 1, "_memo": {}}
    S["trend"] = (np.sign(S["r1"]) + np.sign(S["r3"]) + np.sign(S["r12"])) / 3
    S["beta"] = _betas(dh, fechas)
    S["resmom"] = _momentum_residual(S["R"], S["rf_m"], fac)
    _momentum_dinamico(dh, S)
    _patas(S)
    return S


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
    """Pesos objetivo (suman 1 o menos; el resto es liquidez) a fin del mes `fecha`, solo con información
    disponible ese día."""
    memo = S.setdefault("_memo", {})
    if (nombre, fecha) in memo:
        return memo[(nombre, fecha)]
    w = _pesos_estrategia(nombre, S, fecha).clip(lower=0)   # solo compras: en BYMA no se vende en corto
    memo[(nombre, fecha)] = w
    return w


def _pesos_estrategia(nombre: str, S: dict, fecha) -> pd.Series:
    vol = S["vol"].loc[fecha]
    ok = S["precio"].loc[fecha].notna() & vol.notna()
    cero = pd.Series(0.0, index=vol.index)
    if nombre == "tsmom":
        sig = S["r12"].loc[fecha]
        return _inv_vol((sig > 0) & ok, vol)
    if nombre == "trend":
        sc = S["trend"].loc[fecha]
        w = (sc.clip(lower=0) * ok / vol.replace(0, np.nan)).fillna(0)
        return w / w.sum() if w.sum() > 0 else w
    if nombre == "xsmom":
        return _top(S["mom"].loc[fecha].where(ok))
    if nombre == "spy_trend":
        r12 = S["r12"].loc[fecha].get(BENCH)
        rf12 = float(S["rf_anual"].get(fecha, 0.0)) if "rf_anual" in S else 0.0
        if BENCH in cero.index and r12 is not None and not pd.isna(r12) and r12 > rf12:
            cero[BENCH] = 1.0
        return cero
    if nombre == "value":
        return _top(S["value"].loc[fecha].where(ok))
    if nombre == "valmom":
        z = lambda x: (x - x.mean()) / x.std() if x.std() > 0 else x * 0  # noqa: E731
        v, mo = S["value"].loc[fecha].where(ok), S["mom"].loc[fecha].where(ok)
        both = pd.concat([z(v.dropna()), z(mo.dropna())], axis=1).dropna()
        if len(both) < 6:
            return cero
        return _top((both.iloc[:, 0] + both.iloc[:, 1]) / 2).reindex(vol.index).fillna(0)
    if nombre == "resmom":
        return _top(S["resmom"].loc[fecha].where(ok))
    if nombre == "dynmom":
        return _top(S["mom"].loc[fecha].where(ok)) * float(S["dyn_exp"].get(fecha, 1.0))
    if nombre == "bab":
        b = S["beta"].loc[fecha].where(ok).dropna()
        if len(b) < 6:
            return cero
        rk = b.rank()
        w = (rk.mean() - rk).clip(lower=0)          # pesos por distancia al rango promedio (pata de beta baja)
        w = w / w.sum() if w.sum() > 0 else w
        return w.reindex(vol.index).fillna(0)
    if nombre == "facmom":
        P = S["patas_r"].loc[:fecha].tail(36)
        if P.dropna(how="all").shape[0] < 12:
            return cero
        r12 = (1 + P.tail(12)).prod(min_count=10) - 1
        activos = [k for k in P.columns if pd.notna(r12.get(k)) and r12[k] > 0 and P[k].notna().sum() >= 12]
        if not activos:
            return cero
        iv = 1 / P[activos].std().replace(0, np.nan)
        iv = (iv / iv.sum()).fillna(0)
        w = cero.copy()
        for k in activos:
            if k == "mercado":
                w[BENCH] += iv[k]
            else:
                w = w.add(S["patas_w"][k][fecha].reindex(w.index).fillna(0) * iv[k], fill_value=0)
        return w
    raise ValueError(nombre)


# ------------------------------------------------------------------ backtest

PESO_MINIMO = 0.025  # posiciones más chicas no valen la comisión: se descartan y se reparte entre el resto
DESDE_MESES = 61     # 5 años de historia (value) + 1


def _concentrar(w: np.ndarray, i_b: int | None, minimo: float = PESO_MINIMO) -> np.ndarray:
    """Las posiciones muy chicas no valen la comisión. El peso de los satélites se concentra en sus mejores
    ideas (las de más peso) hasta que cada una llegue al mínimo. Antes se descartaban y su peso iba a parar
    al S&P 500, que terminaba quedándose con casi toda la cartera."""
    w = np.nan_to_num(np.array(w, dtype=float), nan=0.0, posinf=0.0, neginf=0.0).clip(min=0)
    tot = float(w.sum())
    if tot <= 0:
        return w
    b = w[i_b] if i_b is not None else 0.0
    if i_b is not None:
        w[i_b] = 0.0
    sat = float(w.sum())
    if sat > 0:
        lim = minimo * tot
        orden = np.argsort(-w)
        k = int(max(1, min(int((w > 0).sum()), int(sat // lim) if lim > 0 else len(w))))
        while k > 1:
            sel = orden[:k]
            if (w[sel] * sat / w[sel].sum()).min() >= lim:
                break
            k -= 1
        sel = orden[:k]
        nw = np.zeros_like(w)
        nw[sel] = w[sel] * sat / w[sel].sum()
        w = nw
    if i_b is not None:
        w[i_b] = b
    return w


def _limitar(w: pd.Series, maximo: float, cripto_max: float) -> pd.Series:
    """Peso mínimo por posición (concentrando los satélites), tope por activo y tope total de cripto;
    lo que sobra queda en liquidez."""
    if float(w.sum()) > 0:
        i_b = list(w.index).index(BENCH) if BENCH in w.index else None
        w = pd.Series(_concentrar(w.values, i_b), index=w.index)
    indice = w.get(BENCH) if BENCH in w.index else None
    w = w.clip(upper=maximo)
    if indice is not None:  # el S&P 500 es un índice ya diversificado: no se le aplica el tope por activo
        w[BENCH] = indice
    c = [t for t in w.index if t in CRIPTO]
    if c and w[c].sum() > cripto_max:
        w[c] = w[c] * (cripto_max / w[c].sum()) if w[c].sum() > 0 else 0
    return w


METODOS_COMBO = {"momentum": "Momentum de estrategias + paridad de riesgo (extensión propia)", **asignacion.METODOS}


def asignar(hist: pd.DataFrame, nombres: list[str], metodo: str = "momentum", rf_m: float = 0.0) -> pd.Series:
    """Cuánto va a cada estrategia, solo con su historia PASADA (36 meses).
    'momentum' (por defecto, extensión propia): paridad de riesgo (inversa a la volatilidad) solo entre las
    estrategias con retorno promedio positivo; si ninguna cumple, todo en liquidez.
    Los demás métodos son los de asignacion.py. Con menos de 24 meses de historia: partes iguales."""
    if len(hist) < 24:
        return pd.Series(1 / len(nombres), index=nombres)
    h = hist[nombres].tail(36).fillna(0)
    if metodo == "momentum":
        sd = h.std().replace(0, np.nan)
        a = ((1 / sd) * (h.mean() > 0)).fillna(0)
        return a / a.sum() if a.sum() > 0 else a
    return pd.Series(asignacion.pesos(metodo, h.values, rf_m), index=nombres)


def combinar(pesos_hoy: dict, a: pd.Series, nucleo: float) -> pd.Series:
    """Núcleo + satélite (extensión propia): una parte fija en el S&P 500 con filtro de tendencia y el
    resto repartido entre las demás estrategias según `asignar`. Si ninguna satélite califica, esa parte
    queda en liquidez."""
    base = pesos_hoy[NUCLEO] * nucleo if NUCLEO in pesos_hoy else 0
    sat = sum(pesos_hoy[n] * a.get(n, 0) for n in SATELITES if n in pesos_hoy)
    return base + sat * ((1 - nucleo) if NUCLEO in pesos_hoy else 1)


def _banda(w: pd.Series, prev: pd.Series, banda: float) -> pd.Series:
    """No tocar un activo si está a menos de `banda` de su objetivo (ahorra comisiones)."""
    w = w.where((w - prev).abs() >= banda, prev)
    return w / w.sum() if w.sum() > 1 else w


def objetivos(S: dict, nombres: list[str], columnas, desde_i: int) -> dict:
    """Pesos objetivo de cada estrategia en cada fin de mes (se calculan una sola vez)."""
    fechas = S["precio"].index
    return {n: {fechas[i]: pesos_estrategia(n, S, fechas[i]).reindex(columnas).fillna(0)
                for i in range(desde_i, len(fechas))} for n in nombres}


def estrategias_bt(S: dict, W: dict, columnas, banda: float, desde_i: int) -> dict:
    """Backtest de cada estrategia sola. Devuelve, por estrategia, retornos netos (costo medio), brutos y
    rotación de cada mes. La liquidez rinde la tasa de las letras del Tesoro conocida al decidir."""
    fechas, R, rf_m = S["precio"].index, S["R"], S["rf_m"]
    out = {}
    for n in W:
        prev = pd.Series(0.0, index=columnas)
        filas = []
        for i in range(desde_i, len(fechas) - 1):
            f, sig = fechas[i], fechas[i + 1]
            r_sig = R.loc[sig].reindex(columnas).fillna(0)
            rfm = float(rf_m.loc[f])
            w = _banda(W[n][f], prev, banda)
            turn = float((w - prev).abs().sum())
            bruto = float((w * r_sig).sum()) + (1 - float(w.sum())) * rfm
            filas.append((sig, bruto - turn * COSTO, bruto, turn, rfm))
            drift = w * (1 + r_sig)
            tot = float(drift.sum() + (1 - w.sum()) * (1 + rfm))
            prev = drift / tot if tot > 0 else drift
        out[n] = pd.DataFrame(filas, columns=["fecha", "r", "bruto", "turn", "rf"]).set_index("fecha")
    return out


def cartera_bt(diario: pd.DataFrame, S: dict, W: dict, est: dict, perfil: dict, banda: float, desde_i: int,
               metodo: str = "momentum", tasa: float = 1.0) -> pd.DataFrame:
    """Backtest de la cartera combinada: núcleo + satélites (repartidos con `metodo`), topes, control de
    volatilidad (Moreira y Muir 2017) y, si tasa < 1, operación parcial hacia el objetivo (Gârleanu y
    Pedersen 2013: x_t = x_{t-1} + tasa · (objetivo − x_{t-1})), antes de la banda de no operar.
    Misma lógica que _limitar/combinar/_banda, en NumPy para que sea rápido."""
    fechas = S["precio"].index
    cols = list(diario.columns)
    N = len(cols)
    Rm = S["R"].reindex(columns=cols).values
    rf_m = S["rf_m"].values
    sats = [n for n in SATELITES if n in W]
    maximo, cripto_max, vol_obj = perfil.get("max_activo", 1.0), perfil.get("cripto_max", 1.0), perfil.get("vol_obj")
    nucleo = perfil.get("nucleo", 0.5)
    hist_all = pd.DataFrame({n: est[n]["r"] for n in sats})
    hv, hidx = hist_all.values, hist_all.index
    dhr = _habiles(diario).pct_change(fill_method=None)
    dv, didx = np.nan_to_num(dhr.values), dhr.index
    es_cripto = np.array([c in CRIPTO for c in cols])
    i_b = cols.index(BENCH) if BENCH in cols else None
    Wn = {n: np.vstack([W[n][fechas[i]].values for i in range(desde_i, len(fechas))]) for n in W}
    prev = np.zeros(N)
    filas = []
    for k, i in enumerate(range(desde_i, len(fechas) - 1)):
        f = fechas[i]
        r_sig = np.nan_to_num(Rm[i + 1])
        rfm = float(rf_m[i])
        nh = hidx.searchsorted(f, side="right")
        if nh < 24:
            a = np.full(len(sats), 1 / len(sats))
        else:
            h = np.nan_to_num(hv[max(0, nh - 36):nh])
            if metodo == "momentum":
                sd = h.std(0, ddof=1)
                a = np.where((sd > 0) & (h.mean(0) > 0), 1 / np.where(sd > 0, sd, 1), 0.0)
                a = a / a.sum() if a.sum() > 0 else a
            else:
                a = asignacion.pesos(metodo, h, rfm)
        wc = Wn[NUCLEO][k] * nucleo if NUCLEO in Wn else np.zeros(N)
        sat = sum(Wn[n][k] * a[j] for j, n in enumerate(sats))
        wc = wc + sat * ((1 - nucleo) if NUCLEO in Wn else 1)
        # _limitar
        wc = _concentrar(wc, i_b)
        ind = wc[i_b] if i_b is not None else None
        wc = np.minimum(wc, maximo)
        if i_b is not None:
            wc[i_b] = ind
        sc = wc[es_cripto].sum()
        if sc > cripto_max and sc > 0:
            wc[es_cripto] *= cripto_max / sc
        exp = 1.0
        if vol_obj:
            pos = didx.searchsorted(f, side="right")
            c = np.where(wc > 0)[0]
            if len(c):
                ven = dv[max(0, pos - 126):pos][:, c]
                cov = np.atleast_2d(np.cov(ven, rowvar=False)) * 252
                v = float(np.sqrt(max(wc[c] @ cov @ wc[c], 1e-12)))
                exp = min(1.0, vol_obj / v) if v > 0 else 1.0
        wc = wc * exp
        if tasa < 1:
            wc = prev + tasa * (wc - prev)
        wc = np.where(np.abs(wc - prev) >= banda, wc, prev)
        if wc.sum() > 1:
            wc = wc / wc.sum()
        turn = float(np.abs(wc - prev).sum())
        bruto = float(wc @ r_sig) + (1 - float(wc.sum())) * rfm
        filas.append((fechas[i + 1], bruto - turn * COSTO, bruto, turn, rfm, float(wc.sum())))
        drift = wc * (1 + r_sig)
        tt = float(drift.sum() + (1 - wc.sum()) * (1 + rfm))
        prev = drift / tt if tt > 0 else drift
    return pd.DataFrame(filas, columns=["fecha", "r", "bruto", "turn", "rf", "exp"]).set_index("fecha")


def backtest(diario: pd.DataFrame, nombres: list[str] | None = None, perfil: dict | None = None,
             desde_meses: int = 13, banda: float = 0.03, rf_anual: pd.Series | None = None,
             fac: pd.DataFrame | None = None, metodo: str = "momentum", tasa: float = 1.0, S: dict | None = None) -> dict:
    """Backtest mensual. La señal de fin del mes t se aplica al retorno del mes t+1 (sin mirar el futuro).
    Costos: COSTO por cada peso que se compra o se vende."""
    nombres = nombres or list(ESTRATEGIAS)
    S = S or señales(diario, rf_anual, fac)
    desde_i = desde_meses + 48
    W = objetivos(S, nombres, diario.columns, desde_i)
    est = estrategias_bt(S, W, diario.columns, banda, desde_i)
    cb = cartera_bt(diario, S, W, est, perfil or {}, banda, desde_i, metodo, tasa)
    return _armar_bt(S, est, cb)


def _armar_bt(S: dict, est: dict, cb: pd.DataFrame) -> dict:
    idx = cb.index
    R = S["R"]
    series = {n: est[n]["r"] for n in est}
    series["cartera"] = cb["r"]
    bench = R[BENCH].reindex(idx).fillna(0) if BENCH in R else None
    turnover = {n: float(est[n]["turn"].mean() * 12) for n in est}
    turnover["cartera"] = float(cb["turn"].mean() * 12)
    return {"series": series, "bench": bench, "iguales": R.reindex(idx).mean(axis=1).fillna(0), "turnover": turnover,
            "rf": cb["rf"], "exposicion_media": float(cb["exp"].mean()) if len(cb) else None,
            "detalle": {**est, "cartera": cb}}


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
    "conservador": {"nucleo": 0.6, "nombre": "Conservador", "vol_obj": 0.08, "max_activo": 0.10, "cripto_max": 0.0,
                    "desc": "Prioriza no perder: volatilidad objetivo 8 % anual, máximo 10 % por activo, sin cripto."},
    "moderado": {"nucleo": 0.5, "nombre": "Moderado", "vol_obj": 0.12, "max_activo": 0.12, "cripto_max": 0.05,
                 "desc": "Equilibrio: volatilidad objetivo 12 % anual, máximo 12 % por activo, hasta 5 % en cripto."},
    "agresivo": {"nucleo": 0.4, "nombre": "Agresivo", "vol_obj": 0.18, "max_activo": 0.15, "cripto_max": 0.10,
                 "desc": "Busca más retorno: volatilidad objetivo 18 % anual, máximo 15 % por activo, hasta 10 % en cripto."},
    "muy_agresivo": {"nucleo": 0.3, "nombre": "Muy agresivo", "vol_obj": 0.25, "max_activo": 0.20, "cripto_max": 0.20,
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


def tasa_libre(hasta: str) -> pd.Series | None:
    """Tasa anual (decimal) de las letras del Tesoro de EE.UU. a 3 meses (^IRX), a fin de cada mes."""
    import yfinance as yf

    def bajar():
        d = yf.download("^IRX", start="2005-01-01", end=(pd.Timestamp(hasta) + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
                        progress=False, auto_adjust=False)
        if d is None or d.empty:
            return None
        c = d["Close"]
        c = c.iloc[:, 0] if isinstance(c, pd.DataFrame) else c
        c.index = pd.to_datetime(c.index).tz_localize(None)
        return (c / 100).resample("ME").last().ffill()
    try:
        return cacheado(f"quant|irx|{hasta}", bajar)
    except Exception:  # noqa: BLE001
        return None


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


_NUCLEO: dict = {}
_LOCK_NUCLEO = __import__("threading").Lock()


def nucleo(hasta: str, opcion_universo: str = "con_cripto", propios: list[str] | None = None, banda: float = 0.03):
    """La parte pesada y que NO depende del perfil (precios, señales, pesos y backtest de cada estrategia).
    Se calcula una vez por día, universo y banda, y la comparten todos los perfiles y usuarios."""
    clave = (hasta, opcion_universo, tuple(sorted(propios or [])), round(banda, 4))
    with _LOCK_NUCLEO:
        if clave in _NUCLEO:
            return _NUCLEO[clave]
        diario = diario_universo(hasta, opcion_universo, propios)
        if diario.empty:
            return None
        rf = tasa_libre(hasta)
        fac = factores(hasta)
        S = señales(diario, rf, fac)
        W = objetivos(S, list(ESTRATEGIAS), diario.columns, DESDE_MESES)
        est = estrategias_bt(S, W, diario.columns, banda, DESDE_MESES)
        if len(_NUCLEO) >= 4:          # memoria del servidor gratis: 512 MB
            _NUCLEO.pop(next(iter(_NUCLEO)))
        _NUCLEO[clave] = (diario, rf, fac, S, W, est)
        return _NUCLEO[clave]


def analizar(hasta: str, perfil_id: str, opcion_universo: str = "con_cripto", propios: list[str] | None = None,
             banda: float = 0.03) -> dict:
    from . import investigacion
    perfil = PERFILES[perfil_id]
    nombres = list(ESTRATEGIAS)
    desde_i = DESDE_MESES
    nuc = nucleo(hasta, opcion_universo, propios, banda)
    if nuc is None:
        return {"error": "No se pudieron bajar los precios."}
    diario, rf, fac, S, W, est = nuc
    if len(est[NUCLEO]) < 48:
        return {"error": "Hace falta más historia para un backtest confiable."}
    corte = est[NUCLEO].index[-PRUEBA_FINAL_MESES]

    def sh_train(c):
        x = (c["r"] - c["rf"])[c.index < corte]
        return float(x.mean() / x.std()) if x.std() > 0 else -9.0
    # 1) método de combinación de estrategias: se elige SOLO con el período de entrenamiento
    variantes, combos = {}, {}
    for met in METODOS_COMBO:
        c = cartera_bt(diario, S, W, est, perfil, banda, desde_i, met, 1.0)
        combos[(met, 1.0)] = c
    met_sel = max(METODOS_COMBO, key=lambda m: sh_train(combos[(m, 1.0)]))
    # 2) operar todo o la mitad del camino hacia el objetivo (Gârleanu y Pedersen), también solo con entrenamiento
    combos[(met_sel, 0.5)] = cartera_bt(diario, S, W, est, perfil, banda, desde_i, met_sel, 0.5)
    tasa_sel = max((1.0, 0.5), key=lambda t: sh_train(combos[(met_sel, t)]))
    for (met, t), c in combos.items():
        x = c["r"] - c["rf"]
        variantes[f"{met}|{t}"] = {"metodo": met, "nombre": METODOS_COMBO[met], "tasa": t,
                                   "sharpe_entrenamiento": float(x[x.index < corte].mean() / x[x.index < corte].std() * math.sqrt(12)) if x[x.index < corte].std() > 0 else None,
                                   "sharpe_prueba_final": float(x[x.index >= corte].mean() / x[x.index >= corte].std() * math.sqrt(12)) if x[x.index >= corte].std() > 0 else None,
                                   "rotacion": float(c["turn"].mean() * 12 * 100), "elegida": met == met_sel and t == tasa_sel}
    bt = _armar_bt(S, est, combos[(met_sel, tasa_sel)])
    sr = bt["series"]
    M = pd.DataFrame({n: sr[n] for n in nombres})
    # todo lo que se probó cuenta para el DSR y el PBO (estrategias + todas las variantes de cartera)
    Mtodo = pd.concat([M] + [c["r"].rename(f"cartera|{k[0]}|{k[1]}") for k, c in combos.items()], axis=1)
    srs_mens = [float(Mtodo[c].mean() / Mtodo[c].std()) for c in Mtodo if Mtodo[c].std() > 0]
    filas = []
    for n in nombres + ["cartera"]:
        r = sr[n]
        ins, oos = r[r.index < corte], r[r.index >= corte]
        lo, hi = sharpe_bootstrap(r)
        filas.append({
            "id": n, "nombre": ESTRATEGIAS[n]["nombre"] if n in ESTRATEGIAS else f"Tu cartera ({perfil['nombre']})",
            "paper": ESTRATEGIAS.get(n, {}).get("paper", f"Núcleo {perfil['nucleo'] * 100:.0f} % en S&P 500 con tendencia + satélites ({METODOS_COMBO[met_sel]}) + control de volatilidad (Moreira y Muir 2017)" + (" + operación parcial (Gârleanu y Pedersen 2013)" if tasa_sel < 1 else "")),
            "todo": metricas(r, bt["bench"], bt["turnover"][n]), "dentro": metricas(ins, bt["bench"]),
            "prueba_final": metricas(oos, bt["bench"]),
            "sharpe_ic90": [lo, hi], "psr": sharpe_probabilistico(r), "dsr": sharpe_deflactado(r, srs_mens),
            "curva": [round(float(x), 4) for x in (1 + r).cumprod().values]})
    k_eq = min(1.0, float(sr["cartera"].std() / bt["bench"].std())) if bt["bench"] is not None and bt["bench"].std() > 0 else 1.0
    bench_eq = k_eq * bt["bench"] + (1 - k_eq) * bt["rf"] if bt["bench"] is not None else None
    bench_m = metricas(bt["bench"], None) if bt["bench"] is not None else {}
    bench_oos = metricas(bt["bench"][bt["bench"].index >= corte]) if bt["bench"] is not None else {}
    ew_m, ew_oos = metricas(bt["iguales"]), metricas(bt["iguales"][bt["iguales"].index >= corte])
    pbo = pbo_cscv(Mtodo)
    # ---------- cartera de hoy
    f = S["precio"].index[-1]
    sats = [n for n in SATELITES if n in nombres]
    a = asignar(M[sats], sats, met_sel, float(S["rf_m"].iloc[-1]))
    pes = {n: pesos_estrategia(n, S, f).reindex(diario.columns).fillna(0) for n in nombres}
    w = combinar(pes, a, perfil["nucleo"])
    w = _limitar(w, perfil["max_activo"], perfil["cripto_max"])
    ventana = _habiles(diario).tail(126).pct_change(fill_method=None)
    cols = w[w > 0].index
    v = float(np.sqrt(max(w[cols] @ (ventana[cols].cov().fillna(0) * 252).values @ w[cols], 1e-12))) if len(cols) else 0
    exp = min(1.0, perfil["vol_obj"] / v) if v > 0 else 1.0
    w = (w * exp)
    activos, votos = [], {}
    for t in diario.columns:
        vt = [n for n in nombres if pes[n].get(t, 0) > 0]
        votos[t] = vt
        r12, mom, val = S["r12"].loc[f].get(t), S["mom"].loc[f].get(t), S["value"].loc[f].get(t)
        vol_t = S["vol"].loc[f].get(t)
        tr = S["trend"].loc[f].get(t)
        activos.append({"ticker": t, "peso": round(float(w.get(t, 0)) * 100, 2), "estrategias": vt,
                        "n_estrategias": len(vt), "r12": _pct(r12), "mom_12_1": _pct(mom), "value_5a": _pct(val),
                        "tendencia": None if tr is None or pd.isna(tr) else float(tr),
                        "beta": None if pd.isna(S["beta"].loc[f].get(t, np.nan)) else round(float(S["beta"].loc[f][t]), 2),
                        "vol": _pct(vol_t), "cripto": t in CRIPTO})
    activos.sort(key=lambda x: (-x["peso"], -x["n_estrategias"]))
    lab = investigacion.investigar(S, bt, corte, perfil, COSTO, srs_mens, variantes, desde_i, votos, f)
    return {"fecha_señal": diario.index[-1].strftime("%Y-%m-%d"), "perfil": {**perfil, "id": perfil_id},
            "corte_prueba_final": corte.strftime("%Y-%m-%d"), "desde": sr["cartera"].index[0].strftime("%Y-%m-%d"),
            "hasta": sr["cartera"].index[-1].strftime("%Y-%m-%d"),
            "fechas": [d.strftime("%Y-%m") for d in sr["cartera"].index],
            "estrategias": filas, "pbo": pbo, "n_variantes": Mtodo.shape[1],
            "metodo_combo": {"id": met_sel, "nombre": METODOS_COMBO[met_sel], "tasa": tasa_sel},
            "bench": {"nombre": "S&P 500 (SPY)", "todo": bench_m, "prueba_final": bench_oos,
                      "curva": [round(float(x), 4) for x in (1 + bt["bench"]).cumprod().values] if bt["bench"] is not None else []},
            "iguales": {"todo": ew_m, "prueba_final": ew_oos},
            "bench_mismo_riesgo": {"nombre": f"S&P 500 al mismo riesgo ({k_eq * 100:.0f} % índice + {100 - k_eq * 100:.0f} % letras)",
                                   "todo": metricas(bench_eq) if bench_eq is not None else {},
                                   "prueba_final": metricas(bench_eq[bench_eq.index >= corte]) if bench_eq is not None else {},
                                   "curva": [round(float(x), 4) for x in (1 + bench_eq).cumprod().values] if bench_eq is not None else []},
            "tasa_libre_hoy": round(float(rf.iloc[-1]) * 100, 2) if rf is not None and len(rf) else None,
            "asignacion_estrategias": {**{n: round(float(a.get(n, 0)) * (1 - perfil["nucleo"]) * 100, 1) for n in sats},
                                       NUCLEO: round(perfil["nucleo"] * 100, 1)},
            "retornos": {n: [round(float(x), 5) for x in sr[n].values] for n in nombres + ["cartera"]},
            "retornos_bench": [round(float(x), 5) for x in bt["bench"].values] if bt["bench"] is not None else [],
            "exposicion": round(float(w.sum()) * 100, 1), "liquidez": round((1 - float(w.sum())) * 100, 1),
            "vol_estimada": round(v * exp * 100, 1),
            "pesos": {t: round(float(x), 4) for t, x in w.items() if x > 0.0005},
            "activos": activos, "universo": len(diario.columns),
            "info_estrategias": ESTRATEGIAS, "costo_lado": round(COSTO * 100, 3),
            "factores_fuente": "ETFs (SPY, IWM, IWD, IWF)" if fac is not None else "solo el mercado (SPY): no se pudieron bajar los ETFs de factores",
            "investigacion": lab,
            "parametros": {"hasta": hasta, "perfil": perfil_id, "universo": opcion_universo, "banda": banda,
                           "costo_lado": COSTO, "prueba_final_meses": PRUEBA_FINAL_MESES, "desde_meses": DESDE_MESES,
                           "metodo_combo": met_sel, "tasa_operacion": tasa_sel, "vol_ewma_com": 60,
                           "peso_minimo": PESO_MINIMO, "perfil_detalle": perfil, "activos": list(diario.columns)},
            "sesgos": ["Supervivencia: el universo son los CEDEARs que existen HOY; empresas que quebraron o se dejaron de cotizar no están, y eso infla los resultados del pasado.",
                       "Las señales se calculan con el precio del subyacente en dólares; el CEDEAR puede desviarse por el CCL y por el spread.",
                       "La liquidez rinde en el backtest la tasa de las letras del Tesoro de EE.UU. a 3 meses; en la práctica, un fondo de liquidez en dólares o una caución en dólares rinde algo parecido o menos.",
                       "Antes de 2024 los ETF de bitcoin y ether no existían: se usa el precio de la cripto.",
                       "Casi toda la historia del backtest es posterior a la publicación de los papers: según McLean y Pontiff (2016), las anomalías rinden en promedio 58 % menos después de publicadas."]}


def _pct(x):
    return None if x is None or pd.isna(x) else round(float(x) * 100, 1)


# ------------------------------------------------------------------ órdenes sobre la cartera real

def ordenes(valuacion: dict, pesos: dict, precios_ars: dict, banda: float = 0.03, tasa: float = 1.0) -> dict:
    """Compara la cartera real (en pesos) con los pesos objetivo y arma órdenes en unidades.
    Con tasa < 1 se opera solo esa fracción del camino hacia el objetivo (Gârleanu y Pedersen 2013)."""
    total = float(valuacion["total_ars"])
    actual = {p["ticker"]: float(p["valor_ars"]) for p in valuacion["posiciones"] if p.get("tipo") != "futuro"}
    filas = []
    for t in sorted(set(actual) | set(pesos)):
        va = actual.get(t, 0.0)
        w_act = va / total if total else 0
        w_obj = w_act + tasa * (float(pesos.get(t, 0.0)) - w_act)
        dif = w_obj - w_act
        precio = precios_ars.get(t)
        if abs(dif) < banda and not (w_obj == 0 and va > 0 and w_act < banda):
            acc = "mantener"
        else:
            acc = "comprar" if dif > 0 else "vender"
        unidades = int(abs(dif) * total / precio) if precio and acc != "mantener" else None
        pos = next((p for p in valuacion["posiciones"] if p["ticker"] == t), None)
        tengo = int(float(pos.get("cantidad") or 0)) if pos else 0
        if acc == "vender":
            # Solo se puede vender lo que se tiene: en BYMA no se puede vender en corto.
            if tengo <= 0:
                acc, unidades = "mantener", None
            elif float(pesos.get(t, 0.0)) == 0 and tasa >= 1:
                unidades = tengo                               # salir del todo = vender todo lo que tenés
            else:
                unidades = min(unidades or 0, tengo)           # nunca más de lo que tenés
        if acc != "mantener" and unidades == 0:
            acc = "mantener"
        filas.append({"ticker": t, "accion": acc, "peso_actual": round(w_act * 100, 1), "peso_objetivo": round(w_obj * 100, 1),
                      "unidades": unidades, "monto_ars": round(abs(dif) * total, 0) if acc != "mantener" else 0,
                      "precio_ars": precio})
    orden = {"vender": 0, "comprar": 1, "mantener": 2}
    filas.sort(key=lambda f: (orden[f["accion"]], -f["monto_ars"]))
    return {"filas": filas, "total_ars": total,
            "liquidez_objetivo": round((1 - sum(pesos.values())) * 100, 1)}
