"""Herramientas de mercado: screener, comparador, ranking de la semana y mapa de calor de la cartera.

Todo sale de los mismos datos que el mapa de calor (paneles de BYMA en data912 y cierres diarios de Yahoo
Finance), con caché. Son datos e indicadores, no recomendaciones.
"""
from __future__ import annotations

import datetime as dt
import math
import re
import unicodedata
from urllib.parse import urlsplit

import numpy as np
import pandas as pd

from . import mapa_calor as mc
from . import mercado_ar
from .instrumentos import NOMBRES, resolver

AR = dt.timezone(dt.timedelta(hours=-3))


def _rsi(c: pd.Series, n: int = 14) -> float | None:
    d = c.diff().dropna()
    if len(d) < n + 1:
        return None
    sube = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    baja = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    if baja.iloc[-1] == 0:
        return 100.0
    return round(float(100 - 100 / (1 + sube.iloc[-1] / baja.iloc[-1])), 1)


def _r(x, n=2):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), n)


def metricas(c: pd.Series, v: pd.Series | None, hoy: dt.date, monto_es_volumen: bool = False) -> dict | None:
    c = c.dropna()
    c = c[c > 0]
    if len(c) < 30:
        return None
    ult = float(c.iloc[-1])
    ret = c.pct_change().dropna()
    maximo = float(c.tail(252).max())
    sma50 = float(c.tail(50).mean())
    sma200 = float(c.tail(200).mean()) if len(c) >= 200 else None
    monto = None
    if v is not None:
        diario = v if monto_es_volumen else c * v
        monto = float(diario.dropna().tail(20).mean() or 0)
    return {
        "precio": _r(ult, 4), "d1": mc._variacion(c, "1D", hoy), "s1": mc._variacion(c, "1S", hoy),
        "m1": mc._variacion(c, "1M", hoy), "m3": mc._variacion(c, "3M", hoy), "ytd": mc._variacion(c, "YTD", hoy),
        "a1": mc._variacion(c, "1A", hoy), "rsi": _rsi(c), "vol": _r(float(ret.tail(63).std() * np.sqrt(252) * 100), 1),
        "dist_max": _r((ult / maximo - 1) * 100, 1), "sobre_sma50": ult > sma50,
        "sobre_sma200": None if sma200 is None else ult > sma200, "monto": _r(monto, 0),
    }


# ------------------------------------------------------------------ screener

def screener(universo: str) -> dict:
    hoy = dt.date.today()
    if universo in ("acciones", "cedears"):
        panel = mercado_ar._live("arg_stocks" if universo == "acciones" else "arg_cedears")
        base = mc._filas(panel, mc.MAX_ACCIONES if universo == "acciones" else mc.MAX_CEDEARS,
                         mc.SECTOR_AR if universo == "acciones" else mc.SECTOR_EEUU)
        lista = [(f["ticker"], f["ticker"] + ".BA", f["nombre"], f["sector"]) for f in base]
        moneda = "ARS"
    else:
        lista = mc._lista(universo)
        moneda = mc.MONEDAS[universo]
    cierre, volumen = mc._cierres_cache([y for _, y, _, _ in lista])
    filas = []
    for t, y, nombre, sector in lista:
        if y not in cierre:
            continue
        m = metricas(cierre[y], volumen.get(y), hoy, universo == "cripto")
        if m:
            filas.append({"ticker": t, "yahoo": y, "nombre": nombre, "sector": sector, **m})
    filas.sort(key=lambda f: -(f["monto"] or 0))
    return {"universo": universo, "moneda": moneda, "filas": filas,
            "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M"),
            "fuente": "Yahoo Finance (cierres diarios, con demora)"}


# ------------------------------------------------------------------ comparador

def _serie_byma(ticker: str, desde: dt.date) -> tuple[pd.Series | None, str]:
    from .datos.mercado import precios
    inst = resolver(ticker)
    if inst.es_futuro or not inst.yahoo_local:
        return None, ticker
    df = precios(inst.yahoo_local, dt.date.today().isoformat(), (dt.date.today() - desde).days + 10)
    if df is None or df.empty:
        return None, ticker
    s = df["Close"].dropna()
    return s[s > 0], NOMBRES.get(inst.ticker, inst.ticker)


def comparar(tickers: list[str], moneda: str = "ars", dias: int = 365) -> dict:
    desde = dt.date.today() - dt.timedelta(days=dias)
    series, nombres, faltan = {}, {}, []
    for t in tickers:
        s, nombre = _serie_byma(t, desde)
        if s is None or len(s) < 10:
            faltan.append(t)
            continue
        series[t], nombres[t] = s, nombre
    if not series:
        return {"error": "No encontré precios para esos activos en BYMA.", "faltan": faltan}
    df = pd.DataFrame(series).sort_index()
    df = df[df.index >= pd.Timestamp(desde)].ffill().dropna()
    if moneda == "usd":
        from .datos.mercado import serie_ccl
        ccl = serie_ccl(dt.date.today().isoformat(), dias + 20)
        ccl.index = pd.to_datetime(ccl.index)
        ccl = ccl.reindex(df.index, method="ffill")
        df = df.div(ccl, axis=0).dropna()
    if len(df) < 10:
        return {"error": "No hay suficientes fechas en común para comparar.", "faltan": faltan}
    base = (df / df.iloc[0] * 100).round(2)
    ret = df.pct_change().dropna()
    met = {}
    for t in df:
        r = ret[t]
        anios = max((df.index[-1] - df.index[0]).days / 365.25, 1 / 365)
        total = float(df[t].iloc[-1] / df[t].iloc[0] - 1)
        caida = float((df[t] / df[t].cummax() - 1).min())
        vol = float(r.std() * np.sqrt(252))
        anual = (1 + total) ** (1 / anios) - 1
        met[t] = {"nombre": nombres[t], "retorno": _r(total * 100), "anual": _r(anual * 100),
                  "vol": _r(vol * 100, 1), "max_caida": _r(caida * 100, 1),
                  "ret_riesgo": _r(anual / vol if vol > 0 else None), "precio": _r(float(df[t].iloc[-1]), 4)}
    corr = ret.corr().round(2)
    return {"moneda": moneda, "fechas": [d.strftime("%Y-%m-%d") for d in df.index],
            "series": {t: base[t].tolist() for t in df}, "metricas": met, "faltan": faltan,
            "correlacion": {a: {b: _r(corr.loc[a, b]) for b in corr.columns} for a in corr.index}}


# ------------------------------------------------------------------ ranking de la semana

_NOMBRES_RANKING = {
    "A3": ("A3 Mercados", "Matba Rofex"),
    "MOLI": ("Molinos Río de la Plata",),
    "AGRO": ("Agrometal",),
    "SAMI": ("San Miguel Global", "San Miguel citrícola", "citrícola San Miguel"),
}


def _normalizar_noticia(texto: str) -> str:
    sin_tildes = unicodedata.normalize("NFKD", texto.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in sin_tildes if not unicodedata.combining(c))))


def _noticias_ranking(f: dict, hoy: str) -> list:
    """No buscar símbolos ambiguos. Si no hay identidad y titular verificables, omitir."""
    from .datos import noticias
    ticker = f["ticker"]
    nombre = f.get("nombre") or NOMBRES.get(ticker) or ""
    nombres = _NOMBRES_RANKING.get(ticker, (nombre,) if nombre and nombre != ticker else ())
    nombres = tuple(n for n in nombres if len(_normalizar_noticia(n)) >= 3)
    if not nombres:
        return []
    consulta = " OR ".join(f'"{n}"' for n in nombres)
    try:
        notas = noticias.lista(consulta, hoy, dias=7, maximo=12)
    except Exception:
        return []
    desde = dt.date.fromisoformat(hoy) - dt.timedelta(days=7)
    hasta = dt.date.fromisoformat(hoy)
    resultado = []
    for nota in notas:
        try:
            fecha = dt.date.fromisoformat(nota.get("fecha", ""))
        except (ValueError, TypeError):
            continue
        if not desde <= fecha <= hasta or urlsplit(nota.get("link", "")).scheme != "https":
            continue
        titulo = " " + _normalizar_noticia(nota.get("titulo", "")) + " "
        if any(" " + _normalizar_noticia(n) + " " in titulo for n in nombres):
            resultado.append(nota)
        if len(resultado) == 2:
            break
    return resultado


def ranking(universo: str, n: int = 5) -> dict:
    """Los que más subieron y bajaron en la semana (1S), con las noticias recientes de cada uno."""
    m = mc.calcular(universo, "1S")
    filas = [f for f in m["filas"] if (f.get("monto") or 0) > 0]
    if universo in ("acciones", "cedears"):        # que no aparezcan papeles casi sin operaciones
        filas = filas[: max(20, len(filas) * 2 // 3)]
    orden = sorted(filas, key=lambda f: f["pct"])
    hoy = dt.datetime.now(AR).date().isoformat()

    def con_noticias(f):
        return {**f, "noticias": _noticias_ranking(f, hoy)}
    return {"universo": universo, "moneda": m["moneda"], "hora": m["hora"],
            "suben": [con_noticias(f) for f in orden[::-1][:n] if f["pct"] > 0],
            "bajan": [con_noticias(f) for f in orden[:n] if f["pct"] < 0],
            "fuente": m["fuente"] + "; noticias de Google News"}


# ------------------------------------------------------------------ mapa de calor de la cartera

def mapa_cartera(valuacion: dict) -> dict:
    """Posiciones de la cartera con su peso en pesos y la variación de hoy en BYMA."""
    from . import alertas
    cot = alertas.cotizaciones()
    filas, sin_dato = [], []
    for p in valuacion.get("posiciones", []):
        valor = float(p.get("valor_ars") or 0)
        if valor <= 0:
            continue
        c = cot.get(p["ticker"])
        if not c:
            sin_dato.append(p["ticker"])
        tipo = p.get("tipo") or ""
        sector = {"cedear": "CEDEARs", "accion": "Acciones argentinas", "local": "Acciones argentinas",
                  "bono": "Bonos y letras", "letra": "Bonos y letras"}.get(tipo, "Otros")
        filas.append({"ticker": p["ticker"], "nombre": NOMBRES.get(p["ticker"], p["ticker"]), "sector": sector,
                      "pct": round(c["pct"], 2) if c else 0.0, "precio": c["precio"] if c else p.get("precio"),
                      "monto": round(valor), "peso": p.get("peso")})
    total = sum(f["monto"] for f in filas)
    var_ars = sum(f["monto"] * f["pct"] / (100 + f["pct"]) for f in filas)
    return {"universo": "cartera", "periodo": "1D", "filas": filas, "resumen": mc._resumen(filas), "moneda": "ARS",
            "total": round(total), "variacion_ars": round(var_ars), "variacion_pct": _r(var_ars / (total - var_ars) * 100 if total else None),
            "sin_dato": sin_dato, "tamano": "valor de cada posición en pesos", "fuente": "data912 (paneles de BYMA, con demora)",
            "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M")}
