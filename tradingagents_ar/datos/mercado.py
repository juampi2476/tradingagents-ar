"""Precios de BYMA (vía Yahoo Finance, sufijo .BA), subyacentes en EE.UU.,
dólar CCL y los 'indicadores técnicos' del paper calculados con pandas.

Todas las funciones reciben `hasta` (fecha de decisión) y NUNCA devuelven datos
posteriores: así el backtest no mira el futuro (igual que el paper).
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from .cache import cacheado
from . import macro

# --------------------------------------------------------------------------
# Descarga
# --------------------------------------------------------------------------

def _yahoo(ticker: str, desde: str, hasta: str) -> pd.DataFrame:
    import yfinance as yf

    def bajar():
        # yf.download() guarda los resultados en una variable compartida: con varias descargas a la vez mezcla los
        # activos (a GOOGL le tocó el precio de Apple). Ticker().history() no comparte nada entre hilos.
        try:
            df = yf.Ticker(ticker).history(start=desde, end=hasta, auto_adjust=False, actions=False)
        except Exception as e:  # noqa: BLE001
            print(f"[mercado] sin precios de {ticker}: {type(e).__name__}")
            return pd.DataFrame()
        if df is None or df.empty:
            return pd.DataFrame()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.index = pd.DatetimeIndex(df.index).tz_localize(None).normalize()
        df = df[~df.index.duplicated(keep="last")]
        return df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])

    return cacheado(f"yahoo|{ticker}|{desde}|{hasta}", bajar)


def precios(ticker_yahoo: str, hasta: str, dias: int = 400) -> pd.DataFrame:
    """OHLCV hasta la fecha `hasta` inclusive."""
    fin = pd.Timestamp(hasta)
    ini = fin - pd.Timedelta(days=dias)
    df = _yahoo(ticker_yahoo, ini.strftime("%Y-%m-%d"), (fin + pd.Timedelta(days=1)).strftime("%Y-%m-%d"))
    if df is None or df.empty:
        return pd.DataFrame()
    return df[df.index <= fin]


# --------------------------------------------------------------------------
# Dólar CCL (histórico)
# --------------------------------------------------------------------------

def serie_ccl(hasta: str, dias: int = 400) -> pd.Series:
    """CCL diario. 1) argentinadatos.com; 2) si falla, CCL implícito GGAL y YPF."""
    s = macro.dolar_historico("contadoconliqui")
    if s is not None and not s.empty:
        s = s[s.index <= pd.Timestamp(hasta)]
        s = s[s.index >= pd.Timestamp(hasta) - pd.Timedelta(days=dias)]
        if len(s) > 10:
            return s
    return ccl_implicito(hasta, dias)


def ccl_implicito(hasta: str, dias: int = 400) -> pd.Series:
    """CCL = precio local × acciones por ADR / precio ADR, promedio GGAL e YPF."""
    pares = [("GGAL.BA", "GGAL", 10), ("YPFD.BA", "YPF", 1)]
    series = []
    for loc, adr, r in pares:
        a, b = precios(loc, hasta, dias), precios(adr, hasta, dias)
        if a.empty or b.empty:
            continue
        j = pd.concat([a["Close"], b["Close"]], axis=1, keys=["l", "a"]).dropna()
        series.append(j["l"] * r / j["a"])
    if not series:
        return pd.Series(dtype=float)
    return pd.concat(series, axis=1).median(axis=1).rename("ccl")


# --------------------------------------------------------------------------
# Indicadores (equivalentes a los de stockstats que usa el paper)
# --------------------------------------------------------------------------

def indicadores(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    c, h, l, v = d["Close"], d["High"], d["Low"], d["Volume"]
    d["sma_50"] = c.rolling(50).mean()
    d["sma_200"] = c.rolling(200).mean()
    d["ema_10"] = c.ewm(span=10, adjust=False).mean()
    ema12, ema26 = c.ewm(span=12, adjust=False).mean(), c.ewm(span=26, adjust=False).mean()
    d["macd"] = ema12 - ema26
    d["macd_senal"] = d["macd"].ewm(span=9, adjust=False).mean()
    d["macd_hist"] = d["macd"] - d["macd_senal"]
    delta = c.diff()
    gan = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    per = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    d["rsi_14"] = 100 - 100 / (1 + gan / per.replace(0, np.nan))
    m20, s20 = c.rolling(20).mean(), c.rolling(20).std()
    d["boll_sup"], d["boll_med"], d["boll_inf"] = m20 + 2 * s20, m20, m20 - 2 * s20
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    d["atr_14"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    tp = (h + l + c) / 3
    mf = tp * v
    pos = mf.where(tp > tp.shift(), 0).rolling(14).sum()
    neg = mf.where(tp < tp.shift(), 0).rolling(14).sum()
    d["mfi_14"] = 100 - 100 / (1 + pos / neg.replace(0, np.nan))
    d["vol_rel_20"] = v / v.rolling(20).mean()
    d["ret_20d"] = c.pct_change(20)
    d["volat_20d_anual"] = c.pct_change().rolling(20).std() * np.sqrt(252)
    return d


def _fmt(x, nd=2):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "s/d"
    return f"{x:,.{nd}f}"


def con_volumen_cerrado(d: pd.DataFrame) -> pd.Series:
    """Fila del último día para leer el volumen: si la rueda de hoy está en curso, la anterior (la de hoy está incompleta
    y siempre parecería que "no hay volumen")."""
    return d.iloc[-2] if len(d) > 1 and d.index[-1].date() >= dt.date.today() else d.iloc[-1]


def senales_de(inst, hasta: str) -> tuple[pd.DataFrame, str, str]:
    """El ACTIVO ORIGINAL, que es lo que se analiza siempre: el papel en Nueva York para un CEDEAR, bitcoin para IBIT, el
    ADR para una acción argentina que cotiza afuera. Lo de BYMA es solo el envase en pesos.
    Devuelve (serie en dólares, símbolo, nombre); vacía si el activo no tiene un original afuera (Aluar, por ejemplo)."""
    if inst.tipo not in ("cedear", "local") or not inst.yahoo_externo:
        return pd.DataFrame(), "", ""
    from . import contexto
    fondo, que = contexto.serie_de_fondo(inst)
    for sim, nombre in dict.fromkeys([(fondo, que), (inst.yahoo_externo, inst.nombre_busqueda)]):
        df = precios(sim, hasta, 400) if sim else pd.DataFrame()
        if len(df) >= 30:
            donde = "" if sim.endswith("-USD") else " en Nueva York"
            return df, sim, f"{nombre}{donde}" if donde else nombre.split(" (")[0]       # "Bitcoin", no el nombre del ETF
    return pd.DataFrame(), "", ""


def factor_pesos(df_local: pd.DataFrame, original: pd.DataFrame) -> float | None:
    """Pesos del papel en BYMA por cada dólar del activo original, en el último día en que operaron los dos (bitcoin
    también opera los fines de semana). Sirve para mostrar en pesos un nivel decidido en dólares."""
    if df_local is None or original is None or df_local.empty or original.empty:
        return None
    j = pd.concat([df_local["Close"], original["Close"]], axis=1, keys=["l", "o"]).dropna()
    return float(j["l"].iloc[-1] / j["o"].iloc[-1]) if len(j) else None


def reporte_tecnico(df: pd.DataFrame, titulo: str, n_filas: int = 10) -> str:
    """Texto compacto con el estado técnico (lo que lee el analista técnico)."""
    if df.empty or len(df) < 30:
        return f"{titulo}: sin datos suficientes."
    d = indicadores(df)
    u, v = d.iloc[-1], con_volumen_cerrado(d)
    cols = ["Close", "Volume", "rsi_14", "macd_hist", "sma_50", "sma_200"]
    tabla = d[cols].tail(n_filas).round(2).to_string()
    return (
        f"### {titulo}\n"
        f"Último cierre {_fmt(u.Close)} ({d.index[-1].date()}). "
        f"Retorno 20 ruedas {_fmt(u.ret_20d * 100)}%, 60 ruedas {_fmt(d['Close'].pct_change(60).iloc[-1] * 100)}%. Volatilidad anual 20d {_fmt(u.volat_20d_anual * 100)}%.\n"
        f"SMA50 {_fmt(u.sma_50)} | SMA200 {_fmt(u.sma_200)} | EMA10 {_fmt(u.ema_10)}\n"
        f"MACD {_fmt(u.macd, 3)} / señal {_fmt(u.macd_senal, 3)} / hist {_fmt(u.macd_hist, 3)}\n"
        f"RSI14 {_fmt(u.rsi_14)} | MFI14 {_fmt(v.mfi_14)} | Volumen contra su promedio de 20 ruedas {_fmt(v.vol_rel_20)}x (día {v.name.date()})\n"
        + ("(La rueda de hoy está en curso: el volumen y el MFI son los del último día completo.)\n"
           if d.index[-1].date() >= dt.date.today() else "") +
        f"Bollinger {_fmt(u.boll_inf)} / {_fmt(u.boll_med)} / {_fmt(u.boll_sup)} | ATR14 {_fmt(u.atr_14)} "
        f"({_fmt(u.atr_14 / u.Close * 100)}% del precio: lo que se mueve en un día normal)\n"
        f"Últimas ruedas:\n{tabla}\n"
    )


# --------------------------------------------------------------------------
# Particularidades argentinas: CEDEAR vs subyacente, brecha, precio en USD
# --------------------------------------------------------------------------

def analisis_arbitraje(inst, hasta: str, solo_prima: bool = False) -> str:
    """Para CEDEARs y locales con ADR: CCL implícito, ratio inferido, prima/descuento."""
    if not inst.yahoo_externo:
        return "Sin subyacente en el exterior (acción solo BYMA)."
    loc = precios(inst.yahoo_local, hasta, 120)
    ext = precios(inst.yahoo_externo, hasta, 120)
    ccl = serie_ccl(hasta, 120)
    if loc.empty or ext.empty or ccl.empty:
        return "No se pudo calcular el arbitraje (faltan datos)."
    j = pd.concat([loc["Close"], ext["Close"], ccl], axis=1, keys=["pl", "ext", "ccl"]).ffill().dropna()
    j = j[j.index.isin(loc.index)]           # solo ruedas de BYMA (el CCL trae fines de semana)
    if j.empty:
        return "No se pudo alinear precios local/exterior."
    u = j.iloc[-1]
    # ratio implícito: cuántas unidades locales equivalen a 1 subyacente
    ratio_impl = u.ext * u.ccl / u.pl
    ratio = inst.ratio or round(ratio_impl)
    ccl_impl = j['pl'] * ratio / j["ext"]
    prima = (ccl_impl / j["ccl"] - 1) * 100
    aviso = ""
    if inst.ratio and abs(ratio_impl / inst.ratio - 1) > 0.15:
        aviso = (f"\nATENCIÓN: el ratio cargado ({inst.ratio}) no coincide con el implícito "
                 f"({ratio_impl:.1f}). Puede haber habido un split: verificá en BYMA.")
    tipo = "CEDEAR" if inst.tipo == "cedear" else "acción local vs ADR"
    if solo_prima:
        return (f"### Papel en BYMA ({inst.ticker}): solo si está caro o barato contra el original\n"
                f"Precio {u.pl:,.2f} pesos. CCL de mercado {u.ccl:,.2f}, CCL implícito {ccl_impl.iloc[-1]:,.2f}: "
                f"prima(+)/descuento(-) {prima.iloc[-1]:+.2f}% (promedio 60 ruedas {prima.tail(60).mean():+.2f}%).{aviso}\n"
                "El volumen y los indicadores de BYMA no se informan a propósito: no dicen nada del activo.\n")
    return (
        f"### Arbitraje {tipo} ({inst.ticker} vs {inst.yahoo_externo}, ratio {ratio})\n"
        f"CCL de mercado {u.ccl:,.2f} | CCL implícito en {inst.ticker} {ccl_impl.iloc[-1]:,.2f} | "
        f"prima(+)/descuento(-) {prima.iloc[-1]:+.2f}% (promedio 60 ruedas {prima.tail(60).mean():+.2f}%).\n"
        f"Precio local en USD CCL: {u.pl / u.ccl:,.4f} | Retorno 20 ruedas en USD CCL: "
        f"{((j['pl'] / j['ccl']).pct_change(20).iloc[-1]) * 100:+.2f}% vs subyacente "
        f"{j['ext'].pct_change(20).iloc[-1] * 100:+.2f}%.{aviso}\n"
        "Interpretación: prima alta = el CEDEAR está caro contra el subyacente (riesgo de que "
        "converja bajando); descuento = barato. Un CEDEAR también sube si sube el CCL aunque el "
        "subyacente no se mueva.\n"
    )


def serie_en_usd(df_local: pd.DataFrame, hasta: str) -> pd.Series:
    """Cierre local dividido por CCL (precio en dólares CCL)."""
    ccl = serie_ccl(hasta, 800)
    j = pd.concat([df_local["Close"], ccl], axis=1, keys=["p", "c"]).ffill().dropna()
    j = j[j.index.isin(df_local.index)]      # el CCL trae fines de semana: contar solo ruedas de BYMA
    return j["p"] / j["c"]
