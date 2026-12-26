"""Arma un paquete de datos 'listo para graficar' (JSON) para la página web y el mail.

Usa exactamente las mismas fuentes que leen los agentes, así lo que ves en los
gráficos es lo mismo que analizaron.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import fundamentales, macro, mercado, noticias, rofex

N_RUEDAS = 260  # ~1 año de ruedas en los gráficos


def _lim(x):
    """float JSON-seguro (NaN/inf -> None)."""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(f) or math.isinf(f)) else round(f, 6)


def _lista(s: pd.Series) -> list:
    return [_lim(v) for v in s.tolist()]


def _fechas(idx) -> list:
    return [pd.Timestamp(d).strftime("%Y-%m-%d") for d in idx]


def _bloque_precio(df: pd.DataFrame) -> dict | None:
    if df is None or df.empty:
        return None
    d = mercado.indicadores(df).tail(N_RUEDAS)
    return {
        "fechas": _fechas(d.index),
        "close": _lista(d["Close"]), "open": _lista(d["Open"]), "high": _lista(d["High"]),
        "low": _lista(d["Low"]), "volumen": _lista(d["Volume"]),
        "sma50": _lista(d["sma_50"]), "sma200": _lista(d["sma_200"]), "ema10": _lista(d["ema_10"]),
        "boll_sup": _lista(d["boll_sup"]), "boll_inf": _lista(d["boll_inf"]),
        "rsi": _lista(d["rsi_14"]), "mfi": _lista(d["mfi_14"]),
        "macd": _lista(d["macd"]), "macd_senal": _lista(d["macd_senal"]), "macd_hist": _lista(d["macd_hist"]),
    }


def _resumen(df: pd.DataFrame) -> dict:
    if df is None or df.empty:
        return {}
    if len(df) < 30:             # recién listado: solo el precio
        c = df["Close"]
        return {"ultimo": _lim(c.iloc[-1]), "fecha": df.index[-1].strftime("%Y-%m-%d"), "var_1d": _lim(c.pct_change().iloc[-1] * 100),
                "max_52s": _lim(c.max()), "min_52s": _lim(c.min())}
    d = mercado.indicadores(df)
    u, v = d.iloc[-1], mercado.con_volumen_cerrado(d)
    c = d["Close"]
    return {
        "ultimo": _lim(u.Close), "fecha": d.index[-1].strftime("%Y-%m-%d"),
        "var_1d": _lim(c.pct_change().iloc[-1] * 100),
        "ret_20d": _lim(u.ret_20d * 100), "ret_60d": _lim(c.pct_change(60).iloc[-1] * 100),
        "volat": _lim(u.volat_20d_anual * 100), "rsi": _lim(u.rsi_14), "mfi": _lim(v.mfi_14),
        "macd_hist": _lim(u.macd_hist), "sma50": _lim(u.sma_50), "sma200": _lim(u.sma_200),
        "atr": _lim(u.atr_14), "vol_rel": _lim(v.vol_rel_20),
        "max_52s": _lim(c.tail(252).max()), "min_52s": _lim(c.tail(252).min()),
    }


def _arbitraje(inst, hasta: str) -> dict | None:
    if not inst.yahoo_externo:
        return None
    loc = mercado.precios(inst.yahoo_local, hasta, 400)
    ext = mercado.precios_usd(inst.yahoo_externo, hasta, 400)
    ccl = mercado.serie_ccl(hasta, 400)
    if loc.empty or ext.empty or ccl.empty:
        return None
    j = pd.concat([loc["Close"], ext["Close"], ccl], axis=1, keys=["pl", "ext", "ccl"]).ffill().dropna()
    j = j[j.index.isin(loc.index)]
    if j.empty:
        return None
    u = j.iloc[-1]
    ratio_impl = u.ext * u.ccl / u.pl
    ratio = mercado.ratio_real(inst.ratio, ratio_impl)
    ccl_impl = j["pl"] * ratio / j["ext"]
    prima = (ccl_impl / j["ccl"] - 1) * 100
    usd = j["pl"] / j["ccl"]
    t = j.tail(N_RUEDAS)
    return {
        "ratio": ratio, "ratio_implicito": _lim(ratio_impl),
        "ratio_dudoso": False,
        "ccl_mercado": _lim(u.ccl), "ccl_implicito": _lim(ccl_impl.iloc[-1]),
        "prima": _lim(prima.iloc[-1]), "prima_prom_60": _lim(prima.tail(60).median()),
        "precio_usd": _lim(usd.iloc[-1]),
        "ret_usd_20d": _lim(usd.pct_change(20).iloc[-1] * 100),
        "ret_ext_20d": _lim(j["ext"].pct_change(20).iloc[-1] * 100),
        "serie": {"fechas": _fechas(t.index), "prima": _lista(prima.tail(N_RUEDAS)),
                  "usd_ccl": _lista(usd.tail(N_RUEDAS)), "externo": _lista(t["ext"]),
                  "ccl": _lista(t["ccl"])},
    }


def _macro(hasta: str) -> dict:
    t = pd.Timestamp(hasta)
    out = {"dolares": {}, "riesgo_pais": None, "inflacion": [], "series": {}}
    nombres = {"oficial": "Oficial", "mayorista": "Mayorista", "bolsa": "MEP",
               "contadoconliqui": "CCL", "blue": "Blue"}
    for casa, nombre in nombres.items():
        s = macro.dolar_historico(casa)
        hoy, h30 = macro._ultimo(s, t), macro._ultimo(s, t, 30)
        if hoy:
            out["dolares"][casa] = {"nombre": nombre, "valor": _lim(hoy),
                                    "var_30d": _lim((hoy / h30 - 1) * 100) if h30 else None}
            vieja = macro.fecha_vieja(casa, t)
            if vieja:
                out["dolares"][casa]["del"] = vieja
        if casa in ("oficial", "contadoconliqui", "blue") and s is not None and not s.empty:
            ss = s[(s.index <= t) & (s.index >= t - pd.Timedelta(days=365))]
            out["series"][casa] = {"fechas": _fechas(ss.index), "valores": _lista(ss)}
    d = out["dolares"]
    if "contadoconliqui" in d and "oficial" in d:
        out["brecha"] = _lim((d["contadoconliqui"]["valor"] / d["oficial"]["valor"] - 1) * 100)
    rp = macro.riesgo_pais()
    if rp is not None and not rp.empty:
        hoy, h30 = macro._ultimo(rp, t), macro._ultimo(rp, t, 30)
        out["riesgo_pais"] = {"valor": _lim(hoy), "hace_30d": _lim(h30)}
        ss = rp[(rp.index <= t) & (rp.index >= t - pd.Timedelta(days=365))]
        out["series"]["riesgo_pais"] = {"fechas": _fechas(ss.index), "valores": _lista(ss)}
    inf = macro.inflacion_mensual()
    if inf is not None and not inf.empty:
        # el INDEC publica el dato de un mes a mediados del mes siguiente (el índice está al fin de mes)
        vis = inf[inf.index <= t - pd.Timedelta(days=16)].tail(12)
        out["inflacion"] = [{"mes": i.strftime("%m/%Y"), "valor": _lim(v)} for i, v in vis.items()]
    return out


def _mundo(inst, hasta: str) -> list:
    """Lo que se muestra en la pestaña de contexto de un activo de afuera."""
    from . import contexto as X
    sim = (inst.yahoo_externo or inst.ticker or "").upper()
    suf = "." + sim.rsplit(".", 1)[1] if "." in sim else ""
    k = X.MERCADOS_DE.get(sim) or (suf if suf in X.REGION else "EUR" if suf in (".DE", ".PA", ".AS", ".MI", ".MC", ".BR", ".HE", ".IR") else "")
    out = []
    for tk, nombre, modo in X.MUNDO + X.REGION.get(k, []):
        s = X._cierre(tk, hasta)
        if len(s) < 25:
            continue
        t = s.tail(252)
        out.append({"nombre": nombre, "valor": _lim(s.iloc[-1]), "modo": modo, "antes": _lim(s.iloc[-21]),
                    "var_20": _lim((s.iloc[-1] / s.iloc[-21] - 1) * 100), "fechas": _fechas(t.index), "valores": _lista(t)})
    return out


def _fundamentos(inst, hasta: str) -> dict | None:
    tk = inst.yahoo_externo or inst.yahoo_local
    if not tk:
        return None
    t = pd.Timestamp(hasta)
    p = fundamentales.perfil(inst)
    out = {"ticker": tk, "empresa": p["empresa"], "sector": p.get("sector"), "industria": None, "pais": p.get("pais"),
           "web": None, "descripcion": "", "multiplos": []}
    if p.get("etf"):
        return out                       # un ETF o una cripto no tienen balances
    try:
        out["multiplos"] = [{"nombre": n, "valor": _lim(v), "texto": txt}
                            for n, (v, txt) in fundamentales.multiplos(tk, hasta).items() if n != "Aviso"]
        viejo = fundamentales.balance_viejo(tk, hasta)
        if viejo:
            out["descripcion"] = "⚠️ " + viejo[0].upper() + viejo[1:] + "."
    except Exception:  # noqa: BLE001
        pass
    try:
        q = fundamentales._trimestrales(tk)
        if q is not None and not q.empty:
            cols = [c for c in q.columns if pd.Timestamp(c) <= t - pd.Timedelta(days=45)][:6][::-1]
            filas = [f for f in ["Total Revenue" if "Total Revenue" in q.index else "Operating Revenue", "Gross Profit", "Operating Income", "Net Income", "EBITDA"]
                     if f in q.index]
            nombres = {"Total Revenue": "Ingresos", "Operating Revenue": "Ingresos", "Gross Profit": "Ganancia bruta",
                       "Operating Income": "Resultado operativo", "Net Income": "Ganancia neta", "EBITDA": "EBITDA"}
            if cols and filas:
                out["balances"] = {"periodos": [pd.Timestamp(c).strftime("%Y-%m") for c in cols],
                                   "filas": {nombres[f]: [_lim(q.loc[f, c] / 1e6) for c in cols] for f in filas}}
    except Exception:  # noqa: BLE001
        pass
    return out


def _futuro(inst, hasta: str) -> dict | None:
    if not inst.es_futuro:
        return None
    v = rofex.vencimiento(inst.ticker)
    out = {"curva": [], "vence": v.isoformat() if v else None, "dias": (v - pd.Timestamp(hasta).date()).days if v else None}
    if inst.ticker.startswith("DLR/"):
        spot = rofex.spot_mayorista(hasta)
        out["spot"] = _lim(spot)
        out["curva"] = [{**c, **{k: _lim(c[k]) for k in ("precio", "devaluacion", "tna")}} for c in rofex.curva(hasta, spot)]
    return out


def _consulta_noticias(inst, ficha: dict | None) -> str:
    if ficha:
        from ..renta_fija import NOTICIAS
        return NOTICIAS[ficha["tipo"]]
    return None


def armar(inst, hasta: str, df_local: pd.DataFrame | None = None) -> dict:
    """Paquete completo para la página y el mail."""
    from . import ambito
    inter = ambito.internacional(inst)
    if inst.es_futuro:
        df = df_local if df_local is not None else rofex.historico(inst.ticker, hasta, 400)
        ext = pd.DataFrame()
    elif getattr(inst, "es_bono", False):
        from .. import renta_fija
        df = df_local if df_local is not None else renta_fija.historia(inst.ticker)
        ext = pd.DataFrame()
    else:
        df = df_local if df_local is not None else mercado.precios(inst.yahoo_local, hasta, 400)
        ext = mercado.precios_usd(inst.yahoo_externo, hasta, 400) if inst.yahoo_externo else pd.DataFrame()
    ficha = None
    if getattr(inst, "es_bono", False):
        from .. import renta_fija
        ficha = renta_fija.ficha(inst.ticker)
    paq = {
        "instrumento": {"ticker": inst.ticker, "tipo": inst.tipo, "nombre": inst.nombre_busqueda,
                        "externo": inst.yahoo_externo, "ratio": inst.ratio,
                        "moneda": getattr(inst, "moneda", "ARS")},
        "fecha": hasta,
        "precio": _bloque_precio(df),
        "resumen": _resumen(df),
        "externo": _bloque_precio(ext) if not ext.empty else None,
        "resumen_externo": _resumen(ext) if not ext.empty else None,
        "arbitraje": None if inst.es_futuro else _arbitraje(inst, hasta),
        "macro": _macro(hasta),
        "fundamentos": _fundamentos(inst, hasta),
        "futuro": _futuro(inst, hasta),
        "ambito": "internacional" if inter else "argentina",
        "mundo": _mundo(inst, hasta) if inter else None,
        "noticias": {
            "activo": (noticias.lista(_consulta_noticias(inst, ficha), hasta, 14, 12) if ficha else
                       noticias.lista_activo(inst, hasta)),
            "local": [] if inter else noticias.lista(noticias.CONSULTA_LOCAL, hasta, 7, 10),
            "global": ([x for x in noticias.lista(noticias.consulta_global(inst), hasta, 7, 24) if not ambito.noticia_local(x["titulo"])][:8] if inter
                       else noticias.lista(noticias.CONSULTA_GLOBAL, hasta, 7, 8)),
        },
    }
    sen, sim, nombre = mercado.senales_de(inst, hasta)
    if not sen.empty:        # indicadores y volumen de un CEDEAR: los de Nueva York (o bitcoin)
        paq["senales"] = {"simbolo": sim, "nombre": nombre, "precio": _bloque_precio(sen), "resumen": _resumen(sen)}
    if ficha:
        from .. import renta_fija
        paq["fundamentos"] = renta_fija.fundamentos_pagina(ficha)
        paq["renta_fija"] = {k: v for k, v in ficha.items() if k not in ("metricas", "pares")} | {"metricas": {
            k: v for k, v in ficha["metricas"].items() if k != "flujos"}, "flujos": ficha["metricas"].get("flujos")}
        if not paq["resumen"]:
            paq["resumen"] = {"ultimo": ficha.get("precio"), "var_1d": ficha.get("var_dia"), "fecha": hasta}
    return paq
