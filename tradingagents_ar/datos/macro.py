"""Contexto macro argentino: dólares (oficial, MEP, CCL, blue, mayorista),
brecha cambiaria, riesgo país e inflación mensual.

Fuentes públicas y gratuitas:
  - https://dolarapi.com              (cotización actual)
  - https://api.argentinadatos.com    (históricos: dólares, riesgo país, inflación)
"""
from __future__ import annotations

import pandas as pd
import requests

from .cache import cacheado

AD = "https://api.argentinadatos.com/v1"
TIMEOUT = 15


def _get(url):
    try:
        r = requests.get(url, timeout=TIMEOUT, headers={"User-Agent": "tradingagents-ar"})
        r.raise_for_status()
        return r.json()
    except Exception as e:  # noqa: BLE001
        print(f"[macro] no se pudo leer {url}: {e}")
        return None


def dolar_historico(casa: str) -> pd.Series | None:
    """casa: oficial, blue, bolsa (MEP), contadoconliqui, mayorista, cripto, tarjeta."""
    def bajar():
        data = _get(f"{AD}/cotizaciones/dolares/{casa}")
        if not data:
            return None
        df = pd.DataFrame(data)
        df["fecha"] = pd.to_datetime(df["fecha"])
        return df.set_index("fecha")["venta"].astype(float).sort_index()
    return cacheado(f"dolar|{casa}", bajar, ttl_horas=6)


def _serie_indice(ruta: str) -> pd.Series | None:
    def bajar():
        data = _get(f"{AD}/{ruta}")
        if not data:
            return None
        df = pd.DataFrame(data)
        df["fecha"] = pd.to_datetime(df["fecha"])
        return df.set_index("fecha")["valor"].astype(float).sort_index()
    return cacheado(f"indice|{ruta}", bajar, ttl_horas=6)


def riesgo_pais() -> pd.Series | None:
    return _serie_indice("finanzas/indices/riesgo-pais")


def inflacion_mensual() -> pd.Series | None:
    return _serie_indice("finanzas/indices/inflacion")


def _ultimo(s: pd.Series | None, hasta: pd.Timestamp, atras_dias: int = 0):
    if s is None or s.empty:
        return None
    s = s[s.index <= hasta - pd.Timedelta(days=atras_dias)]
    return None if s.empty else float(s.iloc[-1])


def reporte_macro(hasta: str) -> str:
    """Resumen macro a la fecha `hasta` (sin datos futuros)."""
    t = pd.Timestamp(hasta)
    lineas = [f"### Contexto macro Argentina al {t.date()}"]
    casas = {"oficial": "Oficial", "mayorista": "Mayorista (A3500 aprox.)", "bolsa": "MEP",
             "contadoconliqui": "CCL", "blue": "Blue"}
    valores = {}
    for casa, nombre in casas.items():
        s = dolar_historico(casa)
        hoy, hace30 = _ultimo(s, t), _ultimo(s, t, 30)
        valores[casa] = hoy
        if hoy:
            var = f" ({(hoy / hace30 - 1) * 100:+.1f}% en 30d)" if hace30 else ""
            lineas.append(f"- Dólar {nombre}: {hoy:,.2f}{var}")
    if valores.get("contadoconliqui") and valores.get("oficial"):
        lineas.append(f"- Brecha CCL vs oficial: {(valores['contadoconliqui'] / valores['oficial'] - 1) * 100:+.1f}%")
    rp = riesgo_pais()
    rp_hoy, rp_30 = _ultimo(rp, t), _ultimo(rp, t, 30)
    if rp_hoy:
        lineas.append(f"- Riesgo país: {rp_hoy:,.0f} pb" + (f" (hace 30d: {rp_30:,.0f})" if rp_30 else ""))
    inf = inflacion_mensual()
    if inf is not None and not inf.empty:
        # la inflación de un mes se publica ~mitad del mes siguiente: usamos la publicada
        inf_vis = inf[inf.index <= t - pd.Timedelta(days=16)]  # el INDEC publica a mediados del mes siguiente
        if not inf_vis.empty:
            ult = inf_vis.tail(3)
            txt = ", ".join(f"{i.strftime('%m/%Y')}: {v:.1f}%" for i, v in ult.items())
            lineas.append(f"- Inflación mensual (últimos datos publicados): {txt}")
    if len(lineas) == 1:
        lineas.append("- No se pudieron obtener datos macro (sin conexión a las APIs).")
    return "\n".join(lineas) + "\n"
