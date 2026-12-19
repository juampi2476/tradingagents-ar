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
    d = diario[diario.index.day_of_week < 5]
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
         "rf_anual": rf, "rf_m": (1 + rf) ** (1 / 12) - 1, "_memo": {}, "ultimo_dato": diario.index[-1]}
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

PESO_MINIMO = 0.025  # posición mínima (fracción del PATRIMONIO): más chica no vale la comisión
DESDE_MESES = 61     # 5 años de historia (value) + 1
TOL_PESO = 1e-9
# Reglas numéricas (no parámetros de rentabilidad): empates económicos a 1e-8 y
# comparaciones de umbrales a 1e-10 del patrimonio. La contabilidad y los pesos
# ejecutados conservan su precisión.
TOL_EMPATE_PESO = 1e-8
TOL_DECISION = 1e-10
TOL_POLVO_ASIGNACION = 1e-8


# ------------------------------------------------------------------ motor único de ejecución
# Lo usan, con las mismas reglas, el backtest de cada estrategia, el de la cartera combinada y la cartera
# modelo (seguimiento en papel). Convención: `prev` y el resultado son fracciones del patrimonio ANTES de
# operar; la liquidez es 1 − Σw − costo.

def ejecutar(prev: np.ndarray, objetivo: np.ndarray, banda: float = 0.0, tasa: float = 1.0, costo: float = 0.0,
             maximo: float = 1.0, max_indice: float = 1.0, i_b: int | None = None,
             es_cripto: np.ndarray | None = None, cripto_max: float = 1.0, minimo: float = 0.0,
             vol_fn=None, vol_max: float | None = None):
    """Lleva la cartera `prev` hacia `objetivo` y devuelve (w, rotación, costo_total).

    `prev`, `objetivo` y `w` son fracciones del patrimonio ANTES de operar; el patrimonio después de pagar
    las comisiones es E = 1 − costo_total. TODAS las restricciones se cumplen sobre el patrimonio NETO
    (w / E), que es la cartera que realmente queda:

    1. Operación parcial (Gârleanu y Pedersen 2013): meta = prev + tasa·(objetivo − prev).
    2. Banda de no operar: solo frena ajustes de posiciones abiertas que siguen abiertas. Abrir desde cero
       y cerrar del todo siempre se ejecutan.
    3. Mínimo operativo (política explícita): una posición que quedaría entre 0 y el mínimo se lleva a su
       objetivo si el objetivo es ≥ mínimo, y si no se vende del todo. Incluye las que bajaron del mínimo
       por deriva entre rebalanceos.
    4. Repetir hasta que no cambie nada (cada paso solo BAJA pesos, así que converge):
       a. topes por activo, del índice y de cripto, sobre el patrimonio neto;
       b. posiciones debajo del mínimo neto → se venden;
       c. volatilidad ex ante neta ≤ vol_max (límite duro del perfil, con `vol_fn` = el estimador del
          motor): si se pasa, se achica toda la cartera en la misma proporción (va a liquidez);
       d. presupuesto: sin apalancamiento y con las comisiones pagadas con liquidez; si no alcanza, se
          achican las compras (nunca las ventas).
    `vol_fn(w_neto)` devuelve la volatilidad anual ex ante de una cartera."""
    prev = np.nan_to_num(np.asarray(prev, float), nan=0.0).clip(min=0)
    obj = np.nan_to_num(np.asarray(objetivo, float), nan=0.0).clip(min=0)
    if prev.ndim != 1 or obj.ndim != 1 or prev.shape != obj.shape:
        raise ValueError("prev y objetivo deben ser vectores de igual dimensión")
    n = len(prev)
    if n == 0:  # cartera completamente líquida sin activos objetivo
        return np.zeros(0, dtype=float), 0.0, 0.0
    meta = prev + tasa * (obj - prev) if tasa < 1 else obj.copy()
    salir = (obj <= TOL_PESO) & (prev > TOL_PESO)
    entrar = (prev <= TOL_PESO) & (obj > TOL_PESO)
    ajuste_chico = (~entrar) & (~salir) & (np.abs(meta - prev) < banda - TOL_DECISION)
    w = np.where(ajuste_chico, prev, meta)
    tope = np.full(n, maximo)
    if i_b is not None:
        tope[i_b] = max_indice
    cr = np.zeros(n, bool) if es_cripto is None else np.asarray(es_cripto, bool)
    if minimo > 0:                                   # 3. mínimo operativo (única vez que se puede SUBIR)
        chico = (w > TOL_PESO) & (w < minimo - TOL_DECISION)
        # Un objetivo de 0.024999999999999994 representa 2.5%, no una
        # orden de liquidación. Canonicalizar aquel umbral, sin redondear
        # los pesos internos del resto de los activos.
        alcanza = obj >= minimo - TOL_DECISION
        completar = np.minimum(np.maximum(obj, minimo), tope)
        w = np.where(chico & alcanza, completar, np.where(chico, 0.0, w))
    w = np.where(w < TOL_PESO, 0.0, w)

    def costo_de(x):
        return costo * float(np.abs(x - prev).sum())
    for _ in range(500):
        w0 = w.copy()
        E = 1.0 - costo_de(w)
        w = np.minimum(w, tope * E)                                          # a. topes netos
        sc = float(w[cr].sum())
        if sc > cripto_max * E + 1e-15:
            w[cr] *= cripto_max * E / sc
        if minimo > 0:                                                      # b. mínimo neto
            E = 1.0 - costo_de(w)
            w = np.where((w > 0) & (w < minimo * E - 1e-13), 0.0, w)
        if vol_fn is not None and vol_max is not None and w.sum() > 0:     # c. volatilidad neta
            E = 1.0 - costo_de(w)
            v = float(vol_fn(w / E))
            if v > vol_max:
                w = w * (vol_max / v) * (1 - 1e-9)
        compra = np.clip(w - prev, 0, None)                                 # d. presupuesto
        venta = np.clip(prev - w, 0, None)
        B, V = float(compra.sum()), float(venta.sum())
        queda = 1.0 - float((prev - venta).sum()) - costo * V
        if B * (1 + costo) > queda + 1e-15:
            k = max(0.0, queda / (B * (1 + costo))) if B > 0 else 0.0
            w = prev - venta + k * compra * (1 - 1e-12)
        w = np.where(w < TOL_PESO, 0.0, w)
        if np.max(np.abs(w - w0)) <= 1e-15:
            break
    turn = float(np.abs(w - prev).sum())
    return w, turn, costo * turn


def paso_mes(w: np.ndarray, costo_total: float, r: np.ndarray, rf: float):
    """Contabilidad de un mes: valor final del patrimonio (que valía 1 antes de operar) y pesos al cierre.
    El costo sale de la liquidez, que rinde rf. Si una posición no tiene precio al cierre del mes (dato
    faltante o activo deslistado) se valúa al último precio (retorno 0): se cuenta aparte en
    `peso_sin_dato` para que quede a la vista, no se esconde."""
    r = np.nan_to_num(r, nan=0.0)
    liq = 1.0 - float(w.sum()) - costo_total
    fin = float(w @ (1 + r)) + liq * (1 + rf)
    bruto = float(w @ r) + (1.0 - float(w.sum())) * rf
    prev = w * (1 + r) / fin if fin > 0 else np.zeros_like(w)
    return fin - 1.0, bruto, prev


def _pascua(y: int) -> pd.Timestamp:
    """Domingo de Pascua (algoritmo anónimo gregoriano, Meeus/Jones/Butcher)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = (h + l - 7 * m + 114) % 31 + 1
    return pd.Timestamp(y, mes, dia)


def feriados_nyse(y: int) -> set:
    """Feriados regulares de la Bolsa de Nueva York (reglas vigentes; los cierres extraordinarios, como
    los duelos nacionales, no están: si un mes termina en uno, se resuelve con el primer dato del mes
    siguiente)."""
    def obs(dia):   # sábado → viernes, domingo → lunes
        return dia - pd.Timedelta(days=1) if dia.weekday() == 5 else dia + pd.Timedelta(days=1) if dia.weekday() == 6 else dia

    def n_lunes(mes, n):
        d0 = pd.Timestamp(y, mes, 1)
        return d0 + pd.Timedelta(days=(0 - d0.weekday()) % 7 + 7 * (n - 1))
    ultimo_lunes_mayo = pd.Timestamp(y, 5, 31) - pd.Timedelta(days=pd.Timestamp(y, 5, 31).weekday())
    nov1 = pd.Timestamp(y, 11, 1)
    f = {pd.Timestamp(y, 1, 1) + pd.Timedelta(days=1) if pd.Timestamp(y, 1, 1).weekday() == 6 else pd.Timestamp(y, 1, 1),
         n_lunes(1, 3), n_lunes(2, 3), _pascua(y) - pd.Timedelta(days=2), ultimo_lunes_mayo,
         obs(pd.Timestamp(y, 7, 4)), n_lunes(9, 1),
         nov1 + pd.Timedelta(days=(3 - nov1.weekday()) % 7 + 21), obs(pd.Timestamp(y, 12, 25))}
    if y >= 2022:
        f.add(obs(pd.Timestamp(y, 6, 19)))
    return {x for x in f if x.weekday() < 5}


def ultima_rueda_nyse(fin_de_mes) -> pd.Timestamp:
    """Última rueda de NYSE del mes de `fin_de_mes` (día hábil que no es feriado)."""
    d = pd.Timestamp(fin_de_mes) + pd.offsets.MonthEnd(0)
    fer = feriados_nyse(d.year)
    while d.weekday() >= 5 or d in fer:
        d -= pd.Timedelta(days=1)
    return d


def ultimo_mes_cerrado_en(fechas_datos, hoy=None) -> pd.Timestamp | None:
    """Fin del último mes CERRADO con los datos disponibles hasta `hoy`: el mes del último dato está
    cerrado si ese dato es de su última rueda de NYSE o posterior; si no, el cerrado es el anterior."""
    idx = pd.DatetimeIndex(fechas_datos)
    if hoy is not None:
        idx = idx[idx <= pd.Timestamp(hoy)]
    if len(idx) == 0:
        return None
    ult = idx[-1]
    fin = ult + pd.offsets.MonthEnd(0)
    return fin if ult >= ultima_rueda_nyse(fin) else (fin - pd.offsets.MonthEnd(1))


def ultimo_mes_cerrado(S: dict) -> int:
    """Índice del último fin de mes COMPLETO (calendario de NYSE). El remuestreo mensual etiqueta el mes en
    curso con su fin de mes aunque los datos terminen antes: ese mes no se usa ni como señal ni como retorno."""
    fechas = S["precio"].index
    cerrado = ultimo_mes_cerrado_en([S.get("ultimo_dato", fechas[-1])])
    i = len(fechas) - 1
    while i > 0 and fechas[i] > cerrado:
        i -= 1
    return i


def objetivos(S: dict, nombres: list[str], columnas, desde_i: int) -> dict:
    """Pesos objetivo de cada estrategia en cada fin de mes (se calculan una sola vez)."""
    fechas = S["precio"].index
    return {n: {fechas[i]: pesos_estrategia(n, S, fechas[i]).reindex(columnas).fillna(0)
                for i in range(desde_i, len(fechas))} for n in nombres}


def estrategias_bt(S: dict, W: dict, columnas, banda: float, desde_i: int, costo: float | None = None) -> dict:
    """Backtest de cada estrategia sola con el motor único (sin topes de perfil). Retornos netos,
    brutos, rotación, costo y tasa libre de cada mes COMPLETO."""
    costo = COSTO if costo is None else costo
    fechas, R, rf_m = S["precio"].index, S["R"], S["rf_m"]
    fin_i = ultimo_mes_cerrado(S)
    Rv = R.reindex(columns=columnas).values
    out = {}
    for n in W:
        prev = np.zeros(len(columnas))
        filas = []
        for i in range(desde_i, fin_i):
            f = fechas[i]
            rfm = float(rf_m.loc[f])
            w, turn, c = ejecutar(prev, W[n][f].values, banda=banda, costo=costo)
            sin = float(w[np.isnan(Rv[i + 1])].sum())
            neto, bruto, prev = paso_mes(w, c, Rv[i + 1], rfm)
            filas.append((fechas[i + 1], neto, bruto, turn, c, rfm, float(w.sum()), sin))
        out[n] = pd.DataFrame(filas, columns=["fecha", "r", "bruto", "turn", "costo", "rf", "exp", "peso_sin_dato"]).set_index("fecha")
    return out


def _cov_ventana(dh_ret: pd.DataFrame, f, cols: list[int], dias: int = 126) -> np.ndarray:
    """Covarianza anualizada de los últimos `dias` hábiles hasta f (inclusive), con datos faltantes tratados
    por pares (no como retorno cero, que subestima la varianza). Si un par no tiene datos suficientes, se
    usa correlación 0 pero se conserva la varianza propia de cada activo."""
    pos = dh_ret.index.searchsorted(f, side="right")
    ven = dh_ret.iloc[max(0, pos - dias):pos, cols]
    C = ven.cov(min_periods=40).values * 252
    var = ven.var().values * 252
    var = np.where(np.isnan(var), np.nanmean(var) if np.isfinite(np.nanmean(var)) else 0.0, var)
    C = np.where(np.isnan(C), 0.0, C)
    C[np.diag_indices_from(C)] = var
    return C


def volatilidad_ex_ante(dh_ret: pd.DataFrame, f, cols) -> callable:
    """Estimador ÚNICO de volatilidad ex ante del motor: covarianza anualizada de los 126 días hábiles hasta
    la fecha de decisión f, sobre las columnas `cols`. Devuelve una función w_full → volatilidad anual."""
    cols = list(int(c) for c in cols)
    if not cols:
        return lambda w: 0.0
    C = _cov_ventana(dh_ret, f, cols)
    idx = np.array(cols)

    def vol(w):
        x = np.asarray(w, float)
        x = x[idx] if len(x) != len(idx) else x
        return math.sqrt(max(0.0, float(x @ C @ x)))
    return vol


def objetivo_cartera(w_raw: np.ndarray, perfil: dict, dh_ret: pd.DataFrame, f, i_b: int | None,
                     es_cripto: np.ndarray, tickers=None) -> tuple[np.ndarray, float, float]:
    """Cartera objetivo del perfil a partir de la combinación núcleo + satélites (misma función para el
    backtest y para la cartera de hoy). Orden: topes → control de volatilidad (Moreira y Muir 2017) →
    mínimo operativo sobre el PATRIMONIO (concentrando satélites) → topes otra vez. Devuelve
    (pesos, exposición elegida, volatilidad ex ante de la cartera final)."""
    maximo, cripto_max = perfil.get("max_activo", 1.0), perfil.get("cripto_max", 1.0)
    max_ind, vol_obj = perfil.get("max_indice", 1.0), perfil.get("vol_obj")
    tope = np.full(len(w_raw), maximo)
    if i_b is not None:
        tope[i_b] = max_ind

    def topes(w):
        w = np.minimum(np.nan_to_num(w, nan=0.0).clip(min=0), tope)
        sc = w[es_cripto].sum()
        if sc > cripto_max + TOL_PESO and sc > 0:
            w[es_cripto] *= cripto_max / sc
        return w
    w = topes(np.asarray(w_raw, float).copy())
    exp, v = 1.0, 0.0
    c = np.where(w > 0)[0]
    if vol_obj and len(c):
        C = _cov_ventana(dh_ret, f, list(c))
        v = float(np.sqrt(max(w[c] @ C @ w[c], 1e-12)))
        exp = min(1.0, vol_obj / v) if v > 0 else 1.0
    w = w * exp
    w = topes(_concentrar(w, i_b, minimo=PESO_MINIMO, base=1.0, tickers=tickers))
    c = np.where(w > 0)[0]
    vf = float(np.sqrt(max(w[c] @ _cov_ventana(dh_ret, f, list(c)) @ w[c], 0.0))) if len(c) else 0.0
    return w, exp, vf


def _orden_pesos(w: np.ndarray, tickers=None) -> list[int]:
    """Ranking por peso; cerca del empate, ticker ascendente (o índice).
    Grupos anclados al mayor peso del grupo: evita cadenas no transitivas."""
    claves = list(tickers) if tickers is not None else list(range(len(w)))
    if len(claves) != len(w) or len(set(claves)) != len(claves):
        raise ValueError("Los identificadores de activos deben ser únicos")
    orden = sorted(range(len(w)), key=lambda i: (-float(w[i]), claves[i]))
    salida, k = [], 0
    while k < len(orden):
        j = k + 1
        while j < len(orden) and w[orden[k]] - w[orden[j]] <= TOL_EMPATE_PESO:
            j += 1
        salida.extend(sorted(orden[k:j], key=lambda i: claves[i]))
        k = j
    return salida


def _concentrar(w: np.ndarray, i_b: int | None, minimo: float = PESO_MINIMO,
                base: float | None = None, tickers=None) -> np.ndarray:
    """Concentra satélites hasta el mínimo. Empates numéricos por ticker,
    no por orden de columnas/implementación de argsort. No redondea los pesos
    resultantes. El índice no se toca; el motor verifica los límites netos."""
    w = np.nan_to_num(np.array(w, dtype=float), nan=0.0, posinf=0.0, neginf=0.0).clip(min=0)
    tot = math.fsum(w)
    if tot <= 0:
        return w
    b = w[i_b] if i_b is not None else 0.0
    if i_b is not None:
        w[i_b] = 0.0
    # El ruido de solver no constituye una idea de inversión. No se elimina
    # del ledger, solo del objetivo de concentración previo a operar.
    w[w <= TOL_POLVO_ASIGNACION] = 0.0
    sat = math.fsum(w)
    if sat > 0:
        lim = minimo * (tot if base is None else base)
        orden = [i for i in _orden_pesos(w, tickers) if w[i] > 0]
        # Un cociente casi entero por error de representación cuenta como entero.
        k = min(len(orden), int(math.floor((sat + TOL_DECISION) / lim)) if lim > 0 else len(orden))
        nw = np.zeros_like(w)
        while k > 0:
            sel = orden[:k]
            candidato = w[sel] * (sat / math.fsum(w[sel]))
            if float(candidato.min()) >= lim - TOL_DECISION:
                nw[sel] = candidato
                break
            k -= 1
        w = nw
    if i_b is not None:
        w[i_b] = b
    return w


METODO_PRINCIPAL = "iguales"   # combinación de satélites fijada de antemano (METODOLOGIA.md); el resto, investigación
METODOS_COMBO = {"momentum": "Momentum de estrategias + paridad de riesgo (extensión propia)", **asignacion.METODOS}


def asignar_np(h: np.ndarray, metodo: str, rf_m: float) -> np.ndarray:
    """Cuánto va a cada estrategia satélite con su historia PASADA de retornos netos (hasta 36 meses).
    'momentum': paridad de riesgo entre las de retorno medio positivo; si ninguna, todo a liquidez.
    Con menos de 24 meses: partes iguales. Estrategias sin historia (NaN) no se cuentan como retorno 0."""
    n = h.shape[1]
    if h.shape[0] < 24:
        return np.full(n, 1 / n)
    h = h[-36:]
    ok = ~np.isnan(h).any(0)
    a = np.zeros(n)
    if ok.sum() == 0:
        return a
    x = h[:, ok]
    if metodo == "momentum":
        sd = x.std(0, ddof=1)
        b = np.where((sd > TOL_VAR) & (x.mean(0) > 0), 1 / np.where(sd > TOL_VAR, sd, 1), 0.0)
        b = b / b.sum() if b.sum() > 0 else b
    else:
        b = asignacion.pesos(metodo, x, rf_m)
    b = np.asarray(b, dtype=float)
    suma = math.fsum(b)
    b = np.where(b > TOL_POLVO_ASIGNACION, b, 0.0)
    restante = math.fsum(b)
    if restante > 0:
        b *= suma / restante
    a[ok] = b
    return a


def asignar(hist: pd.DataFrame, nombres: list[str], metodo: str = "momentum", rf_m: float = 0.0) -> pd.Series:
    return pd.Series(asignar_np(hist[nombres].values, metodo, rf_m), index=nombres)


def combinar_np(Wk: dict, a: np.ndarray, sats: list[str], nucleo: float) -> np.ndarray:
    """Núcleo + satélite: una parte fija en el S&P 500 con filtro de tendencia y el resto repartido entre
    las satélites según `a`. Si ninguna satélite califica, esa parte queda en liquidez."""
    base = Wk[NUCLEO] * nucleo if NUCLEO in Wk else 0
    sat = sum(Wk[n] * a[j] for j, n in enumerate(sats))
    return base + sat * ((1 - nucleo) if NUCLEO in Wk else 1)


def cartera_bt(diario: pd.DataFrame, S: dict, W: dict, est: dict, perfil: dict, banda: float, desde_i: int,
               metodo: str = "momentum", tasa: float = 1.0, costo: float | None = None,
               guardar_pesos: bool = False) -> pd.DataFrame:
    """Backtest de la cartera combinada con el motor único: objetivo_cartera (topes, control de
    volatilidad, mínimo) y ejecutar (operación parcial, banda, topes sobre lo ejecutado, presupuesto)."""
    costo = COSTO if costo is None else costo
    fechas = S["precio"].index
    fin_i = ultimo_mes_cerrado(S)
    cols = list(diario.columns)
    Rv = S["R"].reindex(columns=cols).values
    rf_m = S["rf_m"].values
    sats = [n for n in SATELITES if n in W]
    hist = pd.DataFrame({n: est[n]["r"] for n in sats})
    hv, hidx = hist.values, hist.index
    dh_ret = _habiles(diario).pct_change(fill_method=None)
    es_cripto = np.array([c in CRIPTO for c in cols])
    i_b = cols.index(BENCH) if BENCH in cols else None
    nucleo = perfil.get("nucleo", 0.5)
    prev = np.zeros(len(cols))
    filas, pesos = [], {}
    for i in range(desde_i, fin_i):
        f = fechas[i]
        rfm = float(rf_m[i])
        nh = hidx.searchsorted(f, side="right")           # solo meses ya realizados al decidir
        a = asignar_np(hv[:nh], metodo, rfm)
        Wk = {n: W[n][f].values for n in W}
        obj, exp, _ = objetivo_cartera(combinar_np(Wk, a, sats, nucleo), perfil, dh_ret, f, i_b, es_cripto, tickers=cols)
        vol_fn = volatilidad_ex_ante(dh_ret, f, np.nonzero((obj > 0) | (prev > 0))[0])
        w, turn, c = ejecutar(prev, obj, banda=banda, tasa=tasa, costo=costo,
                              maximo=perfil.get("max_activo", 1.0), max_indice=perfil.get("max_indice", 1.0),
                              i_b=i_b, es_cripto=es_cripto, cripto_max=perfil.get("cripto_max", 1.0),
                              minimo=PESO_MINIMO, vol_fn=vol_fn, vol_max=perfil.get("vol_obj"))
        if guardar_pesos:
            pesos[f] = {"antes": prev.copy(), "objetivo": obj, "ejecutado": w.copy()}
        v_ej = float(vol_fn(w / (1 - c))) if w.sum() > 0 else 0.0
        v_ind = float(volatilidad_ex_ante(dh_ret, f, [i_b])(np.ones(1))) if i_b is not None else np.nan
        sin = float(w[np.isnan(Rv[i + 1])].sum())
        neto, bruto, prev = paso_mes(w, c, Rv[i + 1], rfm)
        filas.append((fechas[i + 1], neto, bruto, turn, c, rfm, float(w.sum()), sin, v_ej, v_ind))
    out = pd.DataFrame(filas, columns=["fecha", "r", "bruto", "turn", "costo", "rf", "exp", "peso_sin_dato",
                                       "vol_ex_ante", "vol_indice"]).set_index("fecha")
    if guardar_pesos:
        out.attrs["pesos"] = pesos
        out.attrs["columnas"] = cols
    return out


def objetivo_en(diario: pd.DataFrame, S: dict, W: dict, est: dict, perfil: dict, f, metodo: str = METODO_PRINCIPAL) -> dict:
    """Pesos objetivo de la cartera para la señal del mes cerrado `f`, con el MISMO cálculo que cartera_bt
    (asignación de satélites con la historia realizada hasta f, combinación con el núcleo y objetivo_cartera).
    Lo usa la validación prospectiva para registrar decisiones antes de conocer el resultado."""
    f = pd.Timestamp(f)
    cols = list(diario.columns)
    sats = [n for n in SATELITES if n in W]
    hist = pd.DataFrame({n: est[n]["r"] for n in sats})
    nh = hist.index.searchsorted(f, side="right")
    i = S["precio"].index.get_loc(f)
    a = asignar_np(hist.values[:nh], metodo, float(S["rf_m"].values[i]))
    Wk = {n: W[n][f].values for n in W}
    dh_ret = _habiles(diario).pct_change(fill_method=None)
    es_cripto = np.array([c in CRIPTO for c in cols])
    i_b = cols.index(BENCH) if BENCH in cols else None
    obj, _, _ = objetivo_cartera(combinar_np(Wk, a, sats, perfil.get("nucleo", 0.5)), perfil, dh_ret, f, i_b,
                                 es_cripto, tickers=cols)
    return {cols[j]: float(x) for j, x in enumerate(obj) if x > 0.0}


def backtest(diario: pd.DataFrame, nombres: list[str] | None = None, perfil: dict | None = None,
             desde_meses: int = 13, banda: float = 0.03, rf_anual: pd.Series | None = None,
             fac: pd.DataFrame | None = None, metodo: str = "momentum", tasa: float = 1.0, S: dict | None = None) -> dict:
    """Backtest mensual. La señal de fin del mes t se aplica al retorno del mes t+1 (sin mirar el futuro)."""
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

TOL_VAR = 1e-12   # por debajo de este desvío mensual la serie se considera constante (ej. liquidez): Sharpe N/A


def exceso(r: pd.Series, rf: pd.Series | float | None) -> pd.Series:
    """Retorno en exceso de la tasa libre del mismo mes (la que se conocía al decidir)."""
    if rf is None:
        return r
    if isinstance(rf, (int, float)):
        return r - rf
    return r - rf.reindex(r.index).fillna(0)


def sharpe_anual(ex: pd.Series) -> float | None:
    """Única definición de Sharpe del sistema: media / desvío (ddof=1) del EXCESO mensual × √12.
    Serie constante o con menos de 12 meses: None (no calculable), nunca un número enorme."""
    ex = pd.Series(ex).dropna()
    if len(ex) < 12:
        return None
    sd = float(ex.std(ddof=1))
    return float(ex.mean() / sd * math.sqrt(12)) if sd > TOL_VAR else None


def metricas(r: pd.Series, bench: pd.Series | None = None, turnover: float | None = None,
             rf: pd.Series | float | None = None) -> dict:
    """Métricas de una serie de retornos mensuales NETOS. Sharpe, Sortino, alfa e information ratio se
    calculan sobre el exceso de la tasa libre `rf` (mensual, del mismo mes). La caída máxima cuenta el
    capital inicial como primer pico."""
    r = r.dropna()
    if len(r) < 12:
        return {}
    ex = exceso(r, rf)
    eq = (1 + r).cumprod()
    años = len(r) / 12
    cagr = eq.iloc[-1] ** (1 / años) - 1
    vol = r.std(ddof=1) * math.sqrt(12)
    eq0 = np.concatenate([[1.0], eq.values])
    dd = 1 - eq0 / np.maximum.accumulate(eq0)
    mdd = float(dd.max())
    # Sortino (Sortino y Price 1994): semidesvío por debajo del objetivo (la tasa libre) sobre TODOS los meses
    abajo = float(np.sqrt(np.mean(np.minimum(ex.values, 0.0) ** 2)))
    var95 = -float(np.quantile(r, 0.05))
    cvar95 = -float(r[r <= np.quantile(r, 0.05)].mean())
    ganan, pierden = r[r > 0].sum(), -r[r < 0].sum()
    out = {"total": float(eq.iloc[-1] - 1) * 100, "cagr": cagr * 100, "vol": vol * 100,
           "sharpe": sharpe_anual(ex),
           "sortino": float(ex.mean() / abajo * math.sqrt(12)) if abajo > TOL_VAR else None,
           "calmar": float(cagr / mdd) if mdd > 0 else None, "max_dd": mdd * 100,
           "var95_mes": var95 * 100, "cvar95_mes": cvar95 * 100,
           "win_rate": float((r > 0).mean() * 100), "profit_factor": float(ganan / pierden) if pierden > 0 else None,
           "meses": len(r), "turnover_anual": turnover * 100 if turnover is not None else None,
           "activa": bool(r.std(ddof=1) > TOL_VAR)}
    if bench is not None:
        b = bench.reindex(r.index).fillna(0)
        bx = exceso(b, rf)
        if bx.std() > TOL_VAR:
            beta = float(np.cov(ex, bx)[0, 1] / bx.var())
            alpha = float((ex.mean() - beta * bx.mean()) * 12)      # alfa de Jensen (CAPM) sobre excesos
            act = r - b
            out.update(beta=beta, alpha=alpha * 100,
                       info_ratio=float(act.mean() / act.std() * math.sqrt(12)) if act.std() > TOL_VAR else None)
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


def sharpe_probabilistico(ex: pd.Series, sr_ref: float = 0.0) -> float:
    """PSR (Bailey y López de Prado 2012): probabilidad de que el Sharpe verdadero del EXCESO supere
    sr_ref, corrigiendo por asimetría y curtosis. Sharpe en unidades MENSUALES. Serie constante: NaN."""
    x = pd.Series(ex).dropna().values
    n = len(x)
    if n < 12 or x.std(ddof=1) <= TOL_VAR:
        return np.nan
    sr = x.mean() / x.std(ddof=1)
    g3, g4 = stats.skew(x), stats.kurtosis(x, fisher=False)
    den = math.sqrt(max(1e-12, 1 - g3 * sr + (g4 - 1) / 4 * sr ** 2))
    return float(stats.norm.cdf((sr - sr_ref) * math.sqrt(n - 1) / den))


def pruebas_efectivas(M: pd.DataFrame) -> tuple[int, float]:
    """Número de pruebas independientes equivalente (López de Prado 2018, cap. 8): con correlación
    media ρ̄ entre las N variantes, N_ef = ρ̄ + (1 − ρ̄)·N. Excluye series constantes y duplicadas."""
    M = depurar_variantes(M)
    N = M.shape[1]
    if N < 2:
        return N, float("nan")
    C = M.corr().values
    rho = float(C[np.triu_indices(N, 1)].mean())
    rho = min(max(rho, 0.0), 1.0)
    return max(1, int(round(rho + (1 - rho) * N))), rho


def depurar_variantes(M: pd.DataFrame) -> pd.DataFrame:
    """Saca las columnas constantes (no operan) y las idénticas a otra (no son pruebas distintas)."""
    M = M.dropna(how="all")
    keep, vistas = [], []
    for c in M.columns:
        x = M[c].fillna(0).values
        if x.std() <= TOL_VAR:
            continue
        if any(np.allclose(x, v, atol=1e-12) for v in vistas):
            continue
        keep.append(c)
        vistas.append(x)
    return M[keep]


def sharpe_deflactado(ex: pd.Series, srs_probados: list[float], n_efectivo: int | None = None) -> float:
    """DSR (Bailey y López de Prado 2014): PSR contra el Sharpe máximo esperado por azar después de
    probar N variantes. srs_probados: Sharpes MENSUALES del EXCESO de cada variante, medidos en el MISMO
    período que `ex` (el de entrenamiento: así la prueba final no contamina la deflación).
    n_efectivo: número de pruebas independientes (pruebas_efectivas); por defecto len(srs_probados)."""
    srs = [x for x in srs_probados if x is not None and np.isfinite(x)]
    if len(srs) < 2:
        return np.nan
    N = max(2, int(n_efectivo or len(srs)))
    v = float(np.var(srs, ddof=1))
    e = 0.5772156649
    sr0 = math.sqrt(v) * ((1 - e) * stats.norm.ppf(1 - 1 / N) + e * stats.norm.ppf(1 - 1 / (N * math.e)))
    return sharpe_probabilistico(ex, sr0)


def pbo_cscv(M: pd.DataFrame, S: int = 8) -> float | None:
    """Probability of Backtest Overfitting por validación cruzada simétrica combinatoria
    (Bailey, Borwein, López de Prado y Zhu 2017). M: EXCESOS mensuales (meses x variantes), solo del
    período usado para elegir. Se excluyen variantes constantes y duplicadas; si quedan menos de 2, o
    ninguna partición es evaluable, devuelve None (no calculable) en lugar de un 0 % engañoso."""
    from itertools import combinations
    M = depurar_variantes(M.dropna())
    T = len(M) // S * S
    if T < S * 6 or M.shape[1] < 2:
        return None
    bloques = np.array_split(M.tail(T).values, S)

    def sharpes(X):
        sd = X.std(0, ddof=1)
        return np.where(sd > TOL_VAR, X.mean(0) / np.where(sd > TOL_VAR, sd, 1), np.nan)
    logits = []
    for tr in combinations(range(S), S // 2):
        te = [i for i in range(S) if i not in tr]
        sa = sharpes(np.vstack([bloques[i] for i in tr]))
        sb = sharpes(np.vstack([bloques[i] for i in te]))
        if np.all(np.isnan(sa)) or np.isnan(sb).sum() > 0:
            continue
        mejor = int(np.nanargmax(sa))
        rango = stats.rankdata(sb)[mejor] / (len(sb) + 1)
        logits.append(math.log(rango / (1 - rango)))
    if not logits:
        return None
    return float(np.mean(np.array(logits) <= 0))


# ------------------------------------------------------------------ análisis completo

PERFILES = {
    "conservador": {"nucleo": 0.6, "nombre": "Conservador", "vol_obj": 0.08, "max_activo": 0.10, "cripto_max": 0.0,
                    "max_indice": 0.8, "desc": "Prioriza no perder: volatilidad objetivo 8 % anual, máximo 10 % por activo (S&P 500 hasta 80 %), sin cripto."},
    "moderado": {"nucleo": 0.5, "nombre": "Moderado", "vol_obj": 0.12, "max_activo": 0.12, "cripto_max": 0.05,
                 "max_indice": 0.7, "desc": "Equilibrio: volatilidad objetivo 12 % anual, máximo 12 % por activo (S&P 500 hasta 70 %), hasta 5 % en cripto."},
    "agresivo": {"nucleo": 0.4, "nombre": "Agresivo", "vol_obj": 0.18, "max_activo": 0.15, "cripto_max": 0.10,
                 "max_indice": 0.6, "desc": "Busca más retorno: volatilidad objetivo 18 % anual, máximo 15 % por activo (S&P 500 hasta 60 %), hasta 10 % en cripto."},
    "muy_agresivo": {"nucleo": 0.3, "nombre": "Muy agresivo", "vol_obj": 0.25, "max_activo": 0.20, "cripto_max": 0.20,
                     "max_indice": 0.5, "desc": "Acepta caídas grandes: volatilidad objetivo 25 % anual, máximo 20 % por activo (S&P 500 hasta 50 %), hasta 20 % en cripto."},
}


ORDEN_PERFILES = ["conservador", "moderado", "agresivo", "muy_agresivo"]


CLAVES_CUESTIONARIO = ("horizonte", "caida", "objetivo", "experiencia", "proporcion")


def respuestas_validas(resp) -> dict:
    """Las 5 respuestas como enteros de 1 a 4 (las que faltan valen 2). Cualquier otro valor da ValueError:
    un valor fuera de escala cambiaría el puntaje y podría saltear el veto de capacidad. Claves extra se ignoran."""
    if not isinstance(resp, dict):
        raise ValueError("El cuestionario debe ser un objeto con las 5 respuestas.")
    vals = {}
    for k in CLAVES_CUESTIONARIO:
        v = resp.get(k, 2)
        if isinstance(v, bool) or not isinstance(v, (int, str)) or not str(v).strip().isdigit() or not 1 <= int(v) <= 4:
            raise ValueError(f"Respuesta inválida en '{k}': debe ser un número del 1 al 4.")
        vals[k] = int(v)
    return vals


def perfil_de_respuestas(resp: dict) -> tuple[str, int]:
    """Cuestionario de 5 preguntas (1 a 4 puntos). El puntaje total da el perfil por TOLERANCIA, pero la
    CAPACIDAD de asumir riesgo tiene veto (no se compensa sumando): horizonte de menos de 1 año → como
    máximo conservador; de 1 a 3 años → como máximo moderado; si la cartera es casi todos los ahorros →
    como máximo moderado. Así un horizonte corto no puede terminar en un perfil agresivo."""
    claves = CLAVES_CUESTIONARIO
    resp = respuestas_validas(resp)
    p = sum(resp[k] for k in claves)
    perfil = "conservador" if p <= 8 else "moderado" if p <= 12 else "agresivo" if p <= 16 else "muy_agresivo"
    tope = "muy_agresivo"
    hz, prop = int(resp.get("horizonte", 2)), int(resp.get("proporcion", 2))
    if hz <= 1:
        tope = "conservador"
    elif hz == 2 or prop <= 1:
        tope = "moderado"
    if ORDEN_PERFILES.index(perfil) > ORDEN_PERFILES.index(tope):
        perfil = tope
    return perfil, p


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


def benchmark_mismo_riesgo(cb, bench: pd.Series, rf: pd.Series | float | None = None, costo: float = COSTO,
                           ventana: int = 36) -> pd.Series:
    """S&P 500 + liquidez con el mismo riesgo que la cartera, invertible y con los mismos meses. Se
    rebalancea desde el peso que dejó la deriva, con el mismo motor (ejecutar + paso_mes) y comisiones.

    - `cb` = tabla del backtest (cartera_bt, con vol_ex_ante y vol_indice): k_t = min(1, σ_cartera / σ_índice)
      con la volatilidad ex ante de la cartera EJECUTADA y la del índice, mismo estimador y misma fecha de
      decisión. Sin ventana inicial: cubre los mismos meses que la cartera. (Es el que usa la página.)
    - `cb` = serie de retornos de la cartera (forma anterior): k_t con los desvíos REALIZADOS de los
      `ventana` meses previos (mínimo 12; antes de eso, liquidez). `rf` es la tasa mensual."""
    if isinstance(cb, pd.DataFrame) and {"vol_ex_ante", "vol_indice"} <= set(cb.columns):
        idx = cb.index
        k = np.minimum(1.0, (cb["vol_ex_ante"] / cb["vol_indice"]).replace([np.inf, -np.inf], np.nan).fillna(0.0))
        rfs = cb["rf"]
    else:
        cartera = pd.Series(cb)
        idx = cartera.index
        b0 = bench.reindex(idx).fillna(0)
        rfs = (rf.reindex(idx).fillna(0) if isinstance(rf, pd.Series) else pd.Series(float(rf or 0.0), index=idx))
        ks = []
        for t in range(len(idx)):
            if t < 12:
                ks.append(0.0)
                continue
            c, m = cartera.iloc[max(0, t - ventana):t], b0.iloc[max(0, t - ventana):t]
            ks.append(float(min(1.0, c.std() / m.std())) if m.std() > TOL_VAR else 0.0)
        k = pd.Series(ks, index=idx)
    b = bench.reindex(idx).fillna(0)
    out, prev = [], 0.0
    for t in range(len(idx)):
        w, _, c = ejecutar(np.array([prev]), np.array([float(k.iloc[t])]), costo=costo)
        neto, _, p = paso_mes(w, c, np.array([b.iloc[t]]), float(rfs.iloc[t]))
        out.append(neto)
        prev = float(p[0])
    s = pd.Series(out, index=idx)
    s.attrs["k"] = k
    return s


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
    fechas = S["precio"].index
    fin_i = ultimo_mes_cerrado(S)
    f = fechas[fin_i]                                     # señal: último mes CERRADO
    corte = est[NUCLEO].index[-PRUEBA_FINAL_MESES]
    ent = lambda x: x[x.index < corte]                    # noqa: E731  período de entrenamiento
    prueba = lambda x: x[x.index >= corte]                # noqa: E731

    def sh_train(c):
        v = sharpe_anual(ent(c["r"] - c["rf"]))
        return -9.0 if v is None else v
    # 1) Método de combinación de los satélites: FIJO de antemano en 1/N (METODOLOGIA.md, versión
    #    2026-12-19-1N-v1). Ya no se elige por desempeño. Los demás métodos se calculan solo como alternativas de
    #    investigación y se comparan contra 1/N en el entrenamiento (asignacion.comparar_contra_1n).
    # 2) Fracción de operación: misma regla de la versión auditada (1 o 0,5, la de mejor Sharpe de entrenamiento).
    combos = {(met, 1.0): cartera_bt(diario, S, W, est, perfil, banda, desde_i, met, 1.0) for met in METODOS_COMBO}
    met_sel = METODO_PRINCIPAL
    comp_1n = asignacion.comparar_contra_1n({m: ent(combos[(m, 1.0)]["r"] - combos[(m, 1.0)]["rf"]).values
                                             for m in METODOS_COMBO}, base=METODO_PRINCIPAL)
    combos[(met_sel, 0.5)] = cartera_bt(diario, S, W, est, perfil, banda, desde_i, met_sel, 0.5)
    tasa_sel = max((1.0, 0.5), key=lambda t: sh_train(combos[(met_sel, t)]))
    combos[(met_sel, tasa_sel)] = cartera_bt(diario, S, W, est, perfil, banda, desde_i, met_sel, tasa_sel,
                                             guardar_pesos=True)
    variantes = {}
    for (met, t), c in combos.items():
        x = c["r"] - c["rf"]
        variantes[f"{met}|{t}"] = {"metodo": met, "nombre": METODOS_COMBO[met], "tasa": t,
                                   "sharpe_entrenamiento": sharpe_anual(ent(x)), "sharpe_prueba_final": sharpe_anual(prueba(x)),
                                   "rotacion": float(c["turn"].mean() * 12 * 100), "elegida": met == met_sel and t == tasa_sel}
    elegida = combos[(met_sel, tasa_sel)]
    pes_hist = elegida.attrs.pop("pesos", {})
    elegida.attrs.clear()                     # que pandas no arrastre (ni compare) el historial en cada operación
    bt = _armar_bt(S, est, elegida)
    sr = bt["series"]
    rf_bt = bt["rf"]
    # Pruebas múltiples: TODO lo probado (estrategias + variantes de cartera), en EXCESO y solo en el
    # ENTRENAMIENTO (lo que se usó para elegir). Sin constantes ni duplicadas.
    Mex = pd.concat([ent(est[n]["r"] - est[n]["rf"]).rename(n) for n in nombres] +
                    [ent(c["r"] - c["rf"]).rename(f"cartera|{k[0]}|{k[1]}") for k, c in combos.items()], axis=1)
    Mdep = depurar_variantes(Mex)
    srs_mens = [float(Mdep[c].mean() / Mdep[c].std(ddof=1)) for c in Mdep]
    n_ef, rho_medio = pruebas_efectivas(Mex)
    pbo = pbo_cscv(Mex)
    filas = []
    for n in nombres + ["cartera"]:
        det = bt["detalle"][n]
        r, ex = det["r"], det["r"] - det["rf"]
        lo, hi = sharpe_bootstrap(ex)
        activa = bool(det["turn"].sum() > 0 and r.std() > TOL_VAR)
        filas.append({
            "id": n, "nombre": ESTRATEGIAS[n]["nombre"] if n in ESTRATEGIAS else f"Cartera del analista ({perfil['nombre']})",
            "paper": ESTRATEGIAS.get(n, {}).get("paper", f"Núcleo {perfil['nucleo'] * 100:.0f} % en S&P 500 con tendencia + satélites ({METODOS_COMBO[met_sel]}) + control de volatilidad (Moreira y Muir 2017)" + (" + operación parcial (Gârleanu y Pedersen 2013)" if tasa_sel < 1 else "")),
            "todo": metricas(r, bt["bench"], bt["turnover"][n], rf=det["rf"]),
            "dentro": metricas(ent(r), bt["bench"], rf=ent(det["rf"])),
            "prueba_final": metricas(prueba(r), bt["bench"], rf=prueba(det["rf"])),
            "sharpe_ic90": [lo, hi], "psr": sharpe_probabilistico(ex),
            "dsr": sharpe_deflactado(ent(ex), srs_mens, n_ef) if activa else np.nan,
            "activa": activa, "curva": [round(float(x), 4) for x in (1 + r).cumprod().values]})
    bench_ex = bench_eq = None
    if bt["bench"] is not None:
        bench_eq = benchmark_mismo_riesgo(elegida, bt["bench"])
        bench_eq.attrs.clear()
    bench_m = metricas(bt["bench"], None, rf=rf_bt) if bt["bench"] is not None else {}
    bench_oos = metricas(prueba(bt["bench"]), rf=prueba(rf_bt)) if bt["bench"] is not None else {}
    ew_m, ew_oos = metricas(bt["iguales"], rf=rf_bt), metricas(prueba(bt["iguales"]), rf=prueba(rf_bt))
    # ---------- cartera de hoy: MISMA función que el backtest, con la señal del último mes cerrado
    sats = [n for n in SATELITES if n in nombres]
    cols = list(diario.columns)
    hist = pd.DataFrame({n: est[n]["r"] for n in sats})
    a_np = asignar_np(hist.values[:hist.index.searchsorted(f, side="right")], met_sel, float(S["rf_m"].loc[f]))
    a = pd.Series(a_np, index=sats)
    Wk = {n: W[n][f].values for n in nombres}
    es_cripto = np.array([c in CRIPTO for c in cols])
    i_b = cols.index(BENCH) if BENCH in cols else None
    dh_ret = _habiles(diario).pct_change(fill_method=None)
    w_np, exp, v_fin = objetivo_cartera(combinar_np(Wk, a_np, sats, perfil["nucleo"]), perfil, dh_ret, f, i_b, es_cripto, tickers=cols)
    w = pd.Series(w_np, index=cols)
    pes = {n: pd.Series(Wk[n], index=cols) for n in nombres}
    activos, votos = [], {}
    for t in cols:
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
    lab = investigacion.investigar(S, bt, corte, perfil, COSTO, srs_mens, variantes, desde_i, votos, f,
                                   n_efectivo=n_ef)
    return {"fecha_señal": f.strftime("%Y-%m-%d"), "ultimo_dato": pd.Timestamp(S["ultimo_dato"]).strftime("%Y-%m-%d"),
            "perfil": {**perfil, "id": perfil_id},
            "corte_prueba_final": corte.strftime("%Y-%m-%d"), "desde": sr["cartera"].index[0].strftime("%Y-%m-%d"),
            "hasta": sr["cartera"].index[-1].strftime("%Y-%m-%d"),
            "fechas": [d.strftime("%Y-%m") for d in sr["cartera"].index],
            "estrategias": filas, "pbo": pbo, "n_variantes": int(Mex.shape[1]), "n_variantes_distintas": int(Mdep.shape[1]),
            "n_pruebas_efectivas": n_ef, "correlacion_media_variantes": None if not np.isfinite(rho_medio) else rho_medio,
            "metodo_combo": {"id": met_sel, "nombre": METODOS_COMBO[met_sel], "tasa": tasa_sel,
                             "seleccion": "fijado de antemano (no por desempeño)", "version_metodologia": VERSION_MODELO},
            "comparacion_1n": comp_1n,
            "bench": {"nombre": "S&P 500 (SPY)", "todo": bench_m, "prueba_final": bench_oos,
                      "curva": [round(float(x), 4) for x in (1 + bt["bench"]).cumprod().values] if bt["bench"] is not None else []},
            "iguales": {"todo": ew_m, "prueba_final": ew_oos},
            "bench_mismo_riesgo": {"nombre": "S&P 500 al mismo riesgo ex ante (índice + letras, mismos meses, con comisiones)",
                                   "todo": metricas(bench_eq, rf=rf_bt) if bench_eq is not None else {},
                                   "prueba_final": metricas(prueba(bench_eq), rf=prueba(rf_bt)) if bench_eq is not None else {},
                                   "curva": [round(float(x), 4) for x in (1 + bench_eq).cumprod().values] if bench_eq is not None else []},
            "tasa_libre_hoy": round(float(S["rf_anual"].loc[f]) * 100, 2),
            "asignacion_estrategias": {**{n: round(float(a.get(n, 0)) * (1 - perfil["nucleo"]) * 100, 1) for n in sats},
                                       NUCLEO: round(perfil["nucleo"] * 100, 1)},
            "retornos": {n: [round(float(x), 5) for x in sr[n].values] for n in nombres + ["cartera"]},
            "retornos_bench": [round(float(x), 5) for x in bt["bench"].values] if bt["bench"] is not None else [],
            "rf_mensual": [round(float(x), 7) for x in rf_bt.values],
            "datos_faltantes": {"meses_con_posicion_sin_dato": int((elegida["peso_sin_dato"] > 0).sum()),
                                "peso_maximo_sin_dato": round(float(elegida["peso_sin_dato"].max()) * 100, 2),
                                "tratamiento": "posición sin precio al cierre: se valúa al último precio (retorno 0) y se informa"},
            "exposicion": round(float(w.sum()) * 100, 1), "liquidez": round((1 - float(w.sum())) * 100, 1),
            "vol_estimada": round(v_fin * 100, 1),
            "pesos": {t: round(float(x), 4) for t, x in w.items() if x > 0.0005},
            "pesos_ejecucion": {t: float(x) for t, x in w.items() if x > 0.0},
            "historial_pesos": {d.strftime("%Y-%m-%d"): {k: {cols[j]: round(float(v[j]), 5) for j in np.nonzero(v > 1e-6)[0]}
                                                         for k, v in x.items()} for d, x in pes_hist.items()},
            "activos": activos, "universo": len(cols),
            "info_estrategias": ESTRATEGIAS, "costo_lado": round(COSTO * 100, 3),
            "factores_fuente": "ETFs (SPY, IWM, IWD, IWF)" if fac is not None else "solo el mercado (SPY): no se pudieron bajar los ETFs de factores",
            "investigacion": lab,
            "parametros": {"hasta": hasta, "perfil": perfil_id, "universo": opcion_universo, "banda": banda,
                           "costo_lado": COSTO, "prueba_final_meses": PRUEBA_FINAL_MESES, "desde_meses": DESDE_MESES,
                           "metodo_combo": met_sel, "tasa_operacion": tasa_sel, "vol_ewma_com": 60,
                           "peso_minimo": PESO_MINIMO, "perfil_detalle": perfil, "activos": cols,
                           "version_modelo": VERSION_MODELO},
            "sesgos": SESGOS}


SESGOS = [
    "Supervivencia: el universo son los CEDEARs que existen HOY; empresas que quebraron o se dejaron de cotizar no están, y eso infla los resultados del pasado.",
    "Las señales y los retornos usan el precio del subyacente en dólares; el CEDEAR puede desviarse por el CCL, el ratio y el spread. El backtest no reemplaza una serie local del CEDEAR.",
    "La liquidez rinde en el backtest la tasa de las letras del Tesoro de EE.UU. a 3 meses; en la práctica, un fondo de liquidez o una caución en dólares rinde algo parecido o menos.",
    "Antes de 2024 los ETF de bitcoin y ether no existían: se usa el precio de la cripto (serie sintética).",
    "La prueba final (últimos 36 meses) ya fue vista al corregir el sistema: no es una muestra intacta. La validación pendiente es el seguimiento en papel hacia adelante.",
    "Casi toda la historia es posterior a la publicación de los papers: McLean y Pontiff (2016) miden caídas promedio de 58 % del retorno después de publicadas (es un escenario, no una corrección del Sharpe).",
    "El mes en curso no se usa: la señal es la del último mes cerrado y las estadísticas son solo de meses completos.",
]
VERSION_MODELO = "2026-12-19-1N-v1"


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
