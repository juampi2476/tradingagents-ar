"""Mapa de calor del día: acciones argentinas y CEDEARs coloreados por la variación de hoy.

Usa los paneles en vivo de data912 (los mismos que ya usa "Mejor cartera"), con caché corta.
Solo muestra precios y variaciones: no es una recomendación.
"""
from __future__ import annotations

import datetime as dt

from . import mercado_ar
from .instrumentos import CEDEARS, NOMBRES

AR = dt.timezone(dt.timedelta(hours=-3))
MAX_ACCIONES = 40
MAX_CEDEARS = 60


def _filas(panel: dict, maximo: int, solo: set | None = None) -> list:
    out = []
    for sym, x in panel.items():
        if solo is not None and sym not in solo:
            continue
        try:
            pct = float(x.get("pct_change"))
            precio = float(x.get("c") or 0)
            vol = float(x.get("v") or 0)
        except (TypeError, ValueError):
            continue
        if precio <= 0 or vol <= 0 or abs(pct) > 60:      # sin operaciones hoy o dato roto
            continue
        out.append({"ticker": sym, "nombre": NOMBRES.get(sym, sym), "pct": round(pct, 2),
                    "precio": precio, "volumen": vol})
    out.sort(key=lambda r: -r["volumen"])                   # los más operados primero
    return out[:maximo]


def _resumen(filas: list) -> dict:
    if not filas:
        return {"suben": 0, "bajan": 0, "sin_cambio": 0, "promedio": None}
    suben = sum(1 for f in filas if f["pct"] > 0.05)
    bajan = sum(1 for f in filas if f["pct"] < -0.05)
    return {"suben": suben, "bajan": bajan, "sin_cambio": len(filas) - suben - bajan,
            "promedio": round(sum(f["pct"] for f in filas) / len(filas), 2)}


def mapa() -> dict:
    acciones = _filas(mercado_ar._live("arg_stocks"), MAX_ACCIONES)
    cedears = _filas(mercado_ar._live("arg_cedears"), MAX_CEDEARS, solo=set(CEDEARS))
    return {"acciones": acciones, "cedears": cedears,
            "resumen": {"acciones": _resumen(acciones), "cedears": _resumen(cedears)},
            "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M"),
            "fuente": "data912 (paneles de BYMA, con demora)"}
