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


SALTO_RARO = 0.10    # con 0.10, en la historia 2018-2026 solo saca el error del 24 y 25/12/2026
PUNTAS_RARAS = 0.08  # compra y venta tan separadas no son un precio de mercado
MAX_SEGUIDOS = 5     # si el valor nuevo se sostiene con puntas normales, se acepta


def limpiar_mep(df: pd.DataFrame, otros: list[pd.Series]) -> pd.Series:
    """Saca los valores del MEP mal cargados en la fuente: saltan más de 10 % contra el último bueno sin que
    los otros dólares acompañen. Un salto de verdad mueve también al CCL o al blue, y ese queda."""
    otros = [o for o in otros if o is not None and not o.empty]
    buenos, ult, f_ult, seguidos = [], None, None, 0
    for f, x in df.iterrows():
        venta, compra = float(x["venta"]), float(x.get("compra") or 0)
        malo = False
        if ult and venta > 0 and abs(venta / ult - 1) > SALTO_RARO:
            salto = venta / ult - 1
            puntas = compra > 0 and venta / compra - 1 > PUNTAS_RARAS
            acompanan = False
            for o in otros:
                a, b = _ultimo(o, f_ult), _ultimo(o, f)
                if a and b and (b / a - 1) * salto > 0 and abs(b / a - 1) >= abs(salto) / 2:
                    acompanan = True
            malo = not acompanan and (puntas or (bool(otros) and seguidos < MAX_SEGUIDOS))
        if malo or not venta > 0:
            seguidos += 1
            continue
        buenos.append((f, venta))
        ult, f_ult, seguidos = venta, f, 0
    return pd.Series([v for _, v in buenos], index=pd.DatetimeIndex([f for f, _ in buenos], name="fecha"),
                     name="venta", dtype=float)


def _mep() -> pd.Series | None:
    def bajar():
        data = _get(f"{AD}/cotizaciones/dolares/bolsa")
        if not data:
            return None
        df = pd.DataFrame(data)
        df["fecha"] = pd.to_datetime(df["fecha"])
        df = df.set_index("fecha").sort_index()
        s = limpiar_mep(df, [dolar_historico("contadoconliqui"), dolar_historico("blue")])
        if len(s) and s.index[-1] < df.index[-1]:
            print(f"[macro] MEP raro en la fuente ({df['venta'].iloc[-1]}): se usa el del {s.index[-1].date()} ({s.iloc[-1]})")
        return s if len(s) else None
    return cacheado("dolar|bolsa|limpio1", bajar, ttl_horas=6)


def fecha_vieja(casa: str, hasta: pd.Timestamp) -> str | None:
    """"23/12" si el MEP que se muestra es de un día anterior al del CCL (la fuente vino mal); si no, None."""
    if casa != "bolsa":
        return None
    s, ccl = dolar_historico("bolsa"), dolar_historico("contadoconliqui")
    if s is None or ccl is None:
        return None
    s, ccl = s[s.index <= hasta], ccl[ccl.index <= hasta]
    if s.empty or ccl.empty or s.index[-1] >= ccl.index[-1]:
        return None
    return s.index[-1].strftime("%d/%m")


def dolar_historico(casa: str) -> pd.Series | None:
    """casa: oficial, blue, bolsa (MEP), contadoconliqui, mayorista, cripto, tarjeta."""
    if casa == "bolsa":
        return _mep()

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
            vieja = fecha_vieja(casa, t)
            var += f" (dato del {vieja}: el de hoy vino mal en la fuente)" if vieja else ""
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
