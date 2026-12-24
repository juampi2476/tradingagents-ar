"""Backtest como el del paper (CR, AR, Sharpe, MDD + baselines), con:
  - costos reales de BYMA (comisión + IVA + derechos), por contrato en futuros, o de un broker/exchange del exterior,
  - ejecución a la APERTURA de la rueda siguiente (el paper ejecuta al cierre),
  - resultados en pesos y en dólares CCL,
  - decisión cada N ruedas (el paper decide todos los días: ~11 llamadas LLM por día).
"""
from __future__ import annotations

import json
import os

import numpy as np
import pandas as pd

from .config import CONFIG
from .datos import mercado, rofex
from .datos.cache import cacheado
from .instrumentos import resolver


def costo_fraccion(inst, precio: float) -> float:
    if inst.es_futuro:
        return CONFIG["costo_por_contrato_futuro"] / (precio * CONFIG["tamano_contrato_dlr"])
    if getattr(inst, "es_exterior", False):
        cripto = inst.ticker.endswith("-USD")
        return CONFIG["costo_exterior_cripto" if cripto else "costo_exterior_acciones"]
    return CONFIG["comision_broker"] * (1 + CONFIG["iva_sobre_comision"]) + CONFIG["derechos_mercado"]


def simular(df: pd.DataFrame, objetivo: pd.Series, inst, stops: dict | None = None) -> pd.DataFrame:
    """objetivo: exposición deseada (-1..1) decidida al cierre de cada fecha (NaN = sin cambio).
    Se ejecuta en la apertura siguiente. stops: {fecha: (stop_pct, tp_pct)}."""
    stops = stops or {}
    cap, pos, entrada, sl, tp = 1.0, 0.0, None, None, None
    pendiente = None
    filas = []
    fechas = df.index
    for i, f in enumerate(fechas):
        o, c = df["Open"].iloc[i], df["Close"].iloc[i]
        if not np.isfinite(o) or o <= 0:
            o = c
        prev_c = df["Close"].iloc[i - 1] if i else o
        # 1) gap de apertura con la posición vieja
        cap *= 1 + pos * (o / prev_c - 1)
        # 2) ejecutar orden pendiente a la apertura
        if pendiente is not None and abs(pendiente - pos) > 1e-9:
            cap *= 1 - abs(pendiente - pos) * costo_fraccion(inst, o)
            if pendiente != 0 and (pos == 0 or np.sign(pendiente) != np.sign(pos)):
                entrada = o
            pos = pendiente
            if pos == 0:
                entrada = None
        pendiente = None
        # 3) intradía apertura -> cierre, y el efectivo libre rinde caución
        cap *= 1 + pos * (c / o - 1)
        libre = 1 - abs(pos) if not inst.es_futuro else 1.0  # en futuros el capital queda como garantía
        cap *= 1 + libre * CONFIG["tasa_caucion_tna"] / 365 * ((f - fechas[i - 1]).days if i else 1)
        # 4) stop / take profit al cierre (se ejecuta mañana)
        if pos != 0 and entrada and sl is not None:
            r = (c / entrada - 1) * np.sign(pos) * 100
            if r <= -sl or r >= tp:
                pendiente = 0.0
        # 5) nueva decisión al cierre
        if f in objetivo.index and pd.notna(objetivo.loc[f]):
            pendiente = float(objetivo.loc[f])
            sl, tp = stops.get(f, (None, None))
        filas.append({"fecha": f, "equity": cap, "posicion": pos, "precio": c})
    return pd.DataFrame(filas).set_index("fecha")


def metricas(equity: pd.Series) -> dict:
    r = equity.pct_change().dropna()
    if r.empty:
        return {"CR %": 0, "AR %": 0, "Sharpe": 0, "MDD %": 0}
    n = len(r)
    cr = equity.iloc[-1] / equity.iloc[0] - 1
    ar = (1 + cr) ** (252 / n) - 1
    sh = r.mean() / r.std() * np.sqrt(252) if r.std() > 0 else 0.0
    mdd = (equity / equity.cummax() - 1).min()
    return {"CR %": round(cr * 100, 2), "AR %": round(ar * 100, 2),
            "Sharpe": round(float(sh), 2), "MDD %": round(abs(mdd) * 100, 2)}


# ----------------------------------------------------------------- baselines

def _baselines(df: pd.DataFrame, permitir_corto: bool) -> dict:
    d = mercado.indicadores(df)
    lo = -1.0 if permitir_corto else 0.0
    return {
        "Buy & Hold": pd.Series(1.0, index=d.index[:1]),
        "MACD": pd.Series(np.where(d["macd_hist"] > 0, 1.0, lo), index=d.index),
        "SMA 50": pd.Series(np.where(d["Close"] > d["sma_50"], 1.0, lo), index=d.index),
        "RSI 30/70": pd.Series(np.where(d["rsi_14"] < 30, 1.0, np.where(d["rsi_14"] > 70, lo, np.nan)),
                               index=d.index),
    }


# ----------------------------------------------------------------- principal

def correr(ticker: str, desde: str, hasta: str, cada_n_ruedas: int = 5, tipo: str | None = None,
           proveedor: str | None = None, guardar: str | None = "resultados") -> dict:
    from .agentes.grafo import TradingAgentsAR

    inst = resolver(ticker, tipo)
    if inst.es_futuro:
        df_full = rofex.historico(inst.ticker, hasta, (pd.Timestamp(hasta) - pd.Timestamp(desde)).days + 400)
    else:
        df_full = mercado.precios(inst.yahoo_local, hasta,
                                  (pd.Timestamp(hasta) - pd.Timestamp(desde)).days + 400)
    if df_full.empty:
        raise RuntimeError(f"No hay precios para {ticker}")
    df = df_full[df_full.index >= pd.Timestamp(desde)]

    agente = TradingAgentsAR(proveedor=proveedor, verbose=False)
    objetivo, stops, registro = {}, {}, []
    pos, niv = 0.0, (None, None)
    for k, f in enumerate(df.index):
        if k % cada_n_ruedas:
            continue
        fs = f.strftime("%Y-%m-%d")
        clave = f"decision_v2|{inst.ticker}|{fs}|{agente.llm.proveedor}|{CONFIG['calidad']}"
        res = cacheado(clave, lambda: agente.decidir(inst.ticker, fs, inst.tipo, pos), ttl_horas=24 * 365)
        dec = res["decision"]
        if dec["decision"] in ("COMPRAR", "LARGO"):
            pos = dec["exposicion"] or 1.0
        elif dec["decision"] == "CORTO":
            pos = -(dec["exposicion"] or 1.0)
        elif dec["decision"] in ("VENDER", "NEUTRAL"):
            pos = 0.0
        objetivo[f] = pos
        if dec.get("niveles"):
            niv = (dec["stop_loss_pct"], dec["take_profit_pct"])
        elif not pos:                 # en un "mantener" con posición siguen valiendo los niveles de cuando se compró
            niv = (None, None)
        stops[f] = niv
        registro.append({"fecha": fs, **{k2: v for k2, v in dec.items()}})
        print(f"{fs}  {dec['decision']:<8} exp {dec['exposicion']:.0%}  {dec['resumen'][:90]}")

    resultados = {"TradingAgents-AR": simular(df, pd.Series(objetivo), inst, stops)}
    for nombre, obj in _baselines(df_full, inst.es_futuro).items():
        # la posición que la estrategia ya tenía al empezar el período se compra el primer día
        previo = obj[obj.index <= df.index[0]].ffill()
        inicial = previo.iloc[-1] if len(previo) and pd.notna(previo.iloc[-1]) else 0.0
        if nombre == "Buy & Hold":
            inicial = 1.0
        obj = pd.concat([pd.Series([inicial], index=[df.index[0]]), obj[obj.index > df.index[0]]])
        resultados[nombre] = simular(df, obj, inst)

    tabla = {}
    ccl = None
    if CONFIG["medir_en_ccl"] and not inst.es_futuro and not inst.es_exterior:
        ccl = mercado.serie_ccl(hasta, (pd.Timestamp(hasta) - pd.Timestamp(desde)).days + 30)
    for nombre, sim in resultados.items():
        fila = {f"{k} ({inst.moneda})": v for k, v in metricas(sim["equity"]).items()}
        if ccl is not None and not ccl.empty:
            j = pd.concat([sim["equity"], ccl], axis=1, keys=["e", "c"]).ffill().dropna()
            if len(j) > 5:
                fila.update({f"{k} (USD CCL)": v for k, v in metricas(j["e"] / j["c"]).items()})
        tabla[nombre] = fila
    tabla = pd.DataFrame(tabla).T
    print("\n", tabla.to_string())

    if guardar:
        os.makedirs(guardar, exist_ok=True)
        base = os.path.join(guardar, f"{inst.ticker.replace('/', '_')}_{desde}_{hasta}")
        tabla.to_csv(base + "_metricas.csv")
        pd.DataFrame(registro).to_csv(base + "_decisiones.csv", index=False)
        pd.DataFrame({n: s["equity"] for n, s in resultados.items()}).to_csv(base + "_equity.csv")
    return {"metricas": tabla, "simulaciones": resultados, "decisiones": registro}
