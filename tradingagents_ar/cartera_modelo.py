"""Cartera modelo del analista quant.

El analista NO mira la cartera del usuario: arma desde cero su propia cartera (con un capital ficticio en
dólares), la sigue en el tiempo con los precios reales y, en cada revisión, dice qué comprar y qué vender.
Solo compras: en BYMA no se puede vender en corto, así que una venta nunca supera lo que la cartera tiene.
"""
from __future__ import annotations

import datetime as dt
import math

import pandas as pd

CAPITAL_INICIAL = 10_000.0   # US$ ficticios


def nueva(capital: float, fecha: str, inicio: str | None = None) -> dict:
    return {"fecha": fecha, "inicio": inicio or fecha, "capital": float(capital), "posiciones": {},
            "liquidez": float(capital), "spy": float(capital), "costos": 0.0, "operaciones_total": 0}


def _precio(diario: pd.DataFrame, fecha) -> pd.Series | None:
    d = diario.loc[:pd.Timestamp(fecha)]
    return d.ffill().iloc[-1] if len(d) else None


def valuar(estado: dict, diario: pd.DataFrame, rf_anual: float, bench: str = "SPY") -> dict:
    """Lleva la cartera guardada desde su fecha hasta el último precio disponible."""
    e = {**estado, "posiciones": dict(estado.get("posiciones") or {})}
    p0, p1 = _precio(diario, e["fecha"]), diario.ffill().iloc[-1]
    if p0 is None:
        return e
    for t, v in list(e["posiciones"].items()):
        a, b = p0.get(t), p1.get(t)
        if a and b and not (pd.isna(a) or pd.isna(b)) and a > 0:
            e["posiciones"][t] = float(v) * float(b) / float(a)
    dias = max(0, (diario.index[-1] - pd.Timestamp(e["fecha"])).days)
    e["liquidez"] = float(e["liquidez"]) * (1 + max(0.0, rf_anual or 0.0)) ** (dias / 365)
    a, b = p0.get(bench), p1.get(bench)
    if a and b and not (pd.isna(a) or pd.isna(b)):
        e["spy"] = float(e["spy"]) * float(b) / float(a)
    e["fecha_precios"] = diario.index[-1].strftime("%Y-%m-%d")
    return e


def total(e: dict) -> float:
    return float(sum(e["posiciones"].values())) + float(e["liquidez"])


def rebalancear(e: dict, pesos: dict, banda: float, tasa: float, costo: float, fecha: str) -> tuple[dict, list]:
    """Mueve la cartera hacia los pesos objetivo. Devuelve el estado nuevo y las órdenes (en US$ y %).
    Ventas primero (nunca más de lo que hay) y compras con la liquidez que queda."""
    tot = total(e)
    pos = dict(e["posiciones"])
    liq = float(e["liquidez"])
    filas = []
    for t in sorted(set(pos) | {k for k, w in pesos.items() if w > 0}):
        va = pos.get(t, 0.0)
        w_act = va / tot if tot else 0.0
        meta = float(pesos.get(t, 0.0))
        w_obj = 0.0 if meta == 0 else w_act + tasa * (meta - w_act)
        dif = w_obj - w_act
        salir = meta == 0 and va > 0
        if abs(dif) < banda and not salir:
            continue
        filas.append({"ticker": t, "dif": dif, "w_act": w_act, "w_obj": w_obj, "meta": meta})
    ordenes = []
    costos = 0.0
    for f in sorted([f for f in filas if f["dif"] < 0], key=lambda f: f["dif"]):
        t = f["ticker"]
        monto = pos.get(t, 0.0) if f["meta"] == 0 else min(-f["dif"] * tot, pos.get(t, 0.0))
        if monto <= 0.5:
            continue
        pos[t] = pos.get(t, 0.0) - monto
        if pos[t] < 0.5:
            monto += pos.pop(t)            # el resto chico se vende junto
        c = monto * costo
        liq += monto - c
        costos += c
        ordenes.append({"ticker": t, "accion": "vender", "monto_usd": round(monto, 2),
                        "peso_antes": round(f["w_act"] * 100, 1), "peso_despues": round(f["w_obj"] * 100, 1),
                        "salir": t not in pos})
    compras = sorted([f for f in filas if f["dif"] > 0], key=lambda f: -f["dif"])
    pedido = sum(f["dif"] * tot * (1 + costo) for f in compras)
    escala = min(1.0, liq / pedido) if pedido > 0 else 1.0
    for f in compras:
        t = f["ticker"]
        monto = f["dif"] * tot * escala
        if monto <= 0.5:
            continue
        c = monto * costo
        liq -= monto + c
        costos += c
        nuevo = t not in pos
        pos[t] = pos.get(t, 0.0) + monto
        ordenes.append({"ticker": t, "accion": "comprar", "monto_usd": round(monto, 2),
                        "peso_antes": round(f["w_act"] * 100, 1),
                        "peso_despues": round(f["w_act"] * 100 + monto / tot * 100, 1), "nuevo": nuevo})
    n = {**e, "fecha": fecha, "posiciones": {t: round(v, 4) for t, v in pos.items()}, "liquidez": round(max(liq, 0.0), 4),
         "costos": round(float(e.get("costos", 0.0)) + costos, 4),
         "operaciones_total": int(e.get("operaciones_total", 0)) + len(ordenes)}
    n.pop("fecha_precios", None)
    return n, ordenes


def composicion(e: dict) -> list:
    tot = total(e)
    filas = [{"ticker": t, "valor_usd": round(v, 2), "peso": round(v / tot * 100, 1)}
             for t, v in sorted(e["posiciones"].items(), key=lambda x: -x[1]) if v > 0.5]
    filas.append({"ticker": "LIQUIDEZ", "valor_usd": round(float(e["liquidez"]), 2),
                  "peso": round(float(e["liquidez"]) / tot * 100, 1) if tot else 0})
    return filas


def resumen(e: dict) -> dict:
    tot = total(e)
    cap = float(e["capital"])
    ini = dt.date.fromisoformat(e["inicio"])
    fin = dt.date.fromisoformat(e.get("fecha_precios") or e["fecha"])
    dias = max(0, (fin - ini).days)
    r = tot / cap - 1
    rs = float(e["spy"]) / cap - 1
    anual = (1 + r) ** (365 / dias) - 1 if dias >= 90 else None
    return {"inicio": e["inicio"], "capital": cap, "valor": round(tot, 2), "ganancia_usd": round(tot - cap, 2),
            "retorno": round(r * 100, 2), "sp500": round(rs * 100, 2), "sp500_valor": round(float(e["spy"]), 2),
            "anual": None if anual is None or math.isnan(anual) else round(anual * 100, 2), "dias": dias,
            "costos_usd": round(float(e.get("costos", 0.0)), 2), "operaciones": int(e.get("operaciones_total", 0))}


def unidades(ordenes: list, precios_ars: dict, ccl: float | None) -> None:
    """Agrega cuántos CEDEARs o acciones son, al último precio en pesos y al dólar CCL."""
    ccl = ccl if ccl and math.isfinite(ccl) and ccl > 0 else None
    for o in ordenes:
        p = precios_ars.get(o["ticker"])
        p = float(p) if p is not None and math.isfinite(float(p)) and float(p) > 0 else None
        o["precio_ars"] = p
        o["monto_ars"] = round(o["monto_usd"] * ccl, 0) if ccl else None
        o["unidades"] = int(o["monto_usd"] * ccl // p) if (p and ccl) else None
