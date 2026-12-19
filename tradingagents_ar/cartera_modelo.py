"""Cartera modelo del analista quant.

El analista NO mira la cartera del usuario: arma desde cero su propia cartera (con un capital ficticio en
dólares), la sigue en el tiempo con los precios reales y, en cada revisión, dice qué comprar y qué vender.
Solo compras: en BYMA no se puede vender en corto, así que una venta nunca supera lo que la cartera tiene.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd

CAPITAL_INICIAL = 10_000.0   # US$ ficticios


DIAS_PRECIO_VIEJO = 5   # días hábiles sin cotización a partir de los cuales el precio se informa como faltante


def nueva(capital: float, fecha: str, inicio: str | None = None) -> dict:
    return {"fecha": fecha, "inicio": inicio or fecha, "capital": float(capital), "posiciones": {},
            "liquidez": float(capital), "spy": float(capital), "costos": 0.0, "operaciones_total": 0, "sin_precio": []}


def _precio(diario: pd.DataFrame, fecha) -> pd.Series | None:
    d = diario.loc[:pd.Timestamp(fecha)]
    return d.ffill().iloc[-1] if len(d) else None


def devengo_liquidez(desde, hasta, rf) -> float:
    """Factor de crecimiento de la liquidez entre dos fechas, con la MISMA convención que el backtest: cada
    mes calendario rinde (1 + rf)^(1/12), con la tasa anual conocida al cierre del mes ANTERIOR, prorrateada
    por los días del mes que cubre el período. `rf`: serie de tasas anuales a fin de mes, o un número."""
    a, b = pd.Timestamp(desde).normalize(), pd.Timestamp(hasta).normalize()
    if b <= a:
        return 1.0
    f, t = 1.0, a
    while t < b:
        fin_mes = t + pd.offsets.MonthEnd(0)
        if fin_mes == t:                              # t es fin de mes: el tramo es el mes siguiente
            fin_mes = t + pd.offsets.MonthEnd(1)
        hasta_t = min(b, fin_mes)
        dias_mes = fin_mes.day
        ref = fin_mes - pd.offsets.MonthEnd(1)        # cierre del mes anterior
        if isinstance(rf, (int, float)):
            tasa = float(rf)
        else:
            r = rf.loc[:ref]
            tasa = float(r.iloc[-1]) if len(r) and pd.notna(r.iloc[-1]) else 0.0
        f *= (1 + max(tasa, 0.0)) ** ((hasta_t - t).days / dias_mes / 12)
        t = hasta_t
    return f


def valuar(estado: dict, diario: pd.DataFrame, rf, bench: str = "SPY", hoy=None) -> dict:
    """Lleva la cartera guardada desde su fecha hasta el último precio disponible (hasta `hoy`). Las
    posiciones se valúan con el último precio de cada activo; si un activo no tiene precio, se deja su
    último valor y se informa en `sin_precio` (no se inventa un precio). También se informa en `sin_precio`
    el activo cuyo último precio tiene más de DIAS_PRECIO_VIEJO días hábiles (se valúa a ese precio)."""
    e = {**estado, "posiciones": dict(estado.get("posiciones") or {})}
    hoy = pd.Timestamp(hoy) if hoy is not None else diario.index[-1]
    d = diario.loc[:hoy]
    p0, p1 = _precio(d, e["fecha"]), d.ffill().iloc[-1]
    if p0 is None:
        return e
    sin_precio = []
    for t, v in list(e["posiciones"].items()):
        a, b = p0.get(t), p1.get(t)
        if a and b and not (pd.isna(a) or pd.isna(b)) and a > 0:
            e["posiciones"][t] = float(v) * (float(b) / float(a))
        else:
            sin_precio.append(t)
            continue
        # Precio viejo (dato faltante o activo deslistado): se valúa al último precio, retorno 0, como el
        # backtest (paso_mes), pero se INFORMA; antes el ffill lo escondía.
        ult = d[t].last_valid_index() if t in d else None
        if ult is not None and len(d.loc[ult:].index[d.loc[ult:].index.day_of_week < 5]) - 1 > DIAS_PRECIO_VIEJO:
            sin_precio.append(t)
    e["sin_precio"] = sin_precio
    e["liquidez"] = float(e["liquidez"]) * devengo_liquidez(e.get("fecha_devengo", e["fecha"]), hoy, rf)
    a, b = p0.get(bench), p1.get(bench)
    if a and b and not (pd.isna(a) or pd.isna(b)):
        e["spy"] = float(e["spy"]) * (float(b) / float(a))
    e["fecha_precios"] = d.index[-1].strftime("%Y-%m-%d")
    e["fecha_devengo"] = hoy.strftime("%Y-%m-%d")
    return e


def total(e: dict) -> float:
    return float(sum(e["posiciones"].values())) + float(e["liquidez"])


def rebalancear(e: dict, pesos: dict, banda: float, tasa: float, costo: float, fecha: str,
                perfil: dict | None = None, vol_fn=None) -> tuple[dict, list]:
    """Mueve la cartera hacia los pesos objetivo con el MISMO motor que el backtest (quant.ejecutar): misma
    banda, operación parcial, mínimo, topes y límite de volatilidad sobre el patrimonio NETO de comisiones,
    y mismo presupuesto. El registro es en US$ fraccionarios (como el backtest); las unidades en BYMA son
    una simulación aparte (local_discreta). `vol_fn(tickers, w_neto)` es el estimador ex ante del motor."""
    from . import quant
    perfil = perfil or {}
    tot = total(e)
    if tot <= 0:
        return {**e, "fecha": fecha}, []
    tickers = sorted(set(e["posiciones"]) | {k for k, w in pesos.items() if w > 0})
    prev = np.array([float(e["posiciones"].get(t, 0.0)) / tot for t in tickers])
    obj = np.array([float(pesos.get(t, 0.0)) for t in tickers])
    i_b = tickers.index(quant.BENCH) if quant.BENCH in tickers else None
    es_cripto = np.array([t in quant.CRIPTO for t in tickers])
    vf = (lambda w: vol_fn(tickers, w)) if vol_fn is not None else None
    w, turn, c = quant.ejecutar(prev, obj, banda=banda, tasa=tasa, costo=costo,
                                maximo=perfil.get("max_activo", 1.0), max_indice=perfil.get("max_indice", 1.0),
                                i_b=i_b, es_cripto=es_cripto, cripto_max=perfil.get("cripto_max", 1.0),
                                minimo=quant.PESO_MINIMO if perfil else 0.0, vol_fn=vf,
                                vol_max=perfil.get("vol_obj") if vf is not None else None)
    pos, ordenes = {}, []
    for k, t in enumerate(tickers):
        antes, despues = prev[k] * tot, w[k] * tot
        if w[k] > 0:
            pos[t] = float(despues)                       # sin redondear: el registro tiene que cerrar exacto
        d = despues - antes
        if abs(d) <= 1e-9 * tot:
            continue
        o = {"ticker": t, "accion": "comprar" if d > 0 else "vender", "monto_usd": round(abs(d), 2),
             "peso_antes": round(prev[k] * 100, 1), "peso_despues": round(w[k] / (1 - c) * 100, 1)}
        if d < 0:
            o["salir"] = w[k] <= 0
        else:
            o["nuevo"] = antes <= 0
        ordenes.append(o)
    ordenes.sort(key=lambda o: (o["accion"] != "vender", -o["monto_usd"]))
    liq = tot * (1.0 - float(w.sum()) - c)
    n = {**e, "fecha": fecha, "posiciones": pos, "liquidez": float(max(liq, 0.0)),
         "costos": float(e.get("costos", 0.0)) + c * tot,
         "operaciones_total": int(e.get("operaciones_total", 0)) + len(ordenes)}
    n.pop("fecha_precios", None)
    return n, ordenes


def revision(estado: dict | None, hoy: str, diario: pd.DataFrame, rf, señal: str, pesos: dict, perfil: dict,
             banda: float, tasa: float, costo: float, capital: float, dh_ret: pd.DataFrame | None = None,
             inicio: str | None = None) -> tuple[dict, list, dict]:
    """Una revisión del seguimiento en papel (lo que corre el servidor cada día, semana o mes):
    1) valoriza la cartera desde la revisión anterior hasta `hoy`; 2) si hay una señal mensual NUEVA (mes
    cerrado), la ejecuta con el motor del backtest; si no, no opera. Idempotente: repetir la misma fecha no
    cambia el estado. `diario` tiene que estar cortado en `hoy` (solo información disponible)."""
    from . import quant
    diario = diario.loc[:pd.Timestamp(hoy)]
    fecha_px = diario.index[-1].strftime("%Y-%m-%d")
    if estado is None:
        actual = nueva(capital, fecha_px, inicio)
        actual["fecha_devengo"] = pd.Timestamp(hoy).strftime("%Y-%m-%d")
        actual["fecha_precios"] = fecha_px
    else:
        actual = valuar(estado, diario, rf, quant.BENCH, hoy=hoy)
    operar = actual.get("señal") != señal
    vol_fn = None
    if operar and dh_ret is not None:
        cols = list(dh_ret.columns)

        def vol_fn(tickers, w):
            idx = [cols.index(t) for t in tickers if t in cols]
            ww = np.array([w[k] for k, t in enumerate(tickers) if t in cols])
            return quant.volatilidad_ex_ante(dh_ret, pd.Timestamp(señal), idx)(ww)
    if operar:
        nuevo, ops = rebalancear(actual, pesos, banda, tasa, costo, fecha_px, perfil=perfil, vol_fn=vol_fn)
        nuevo["señal"] = señal
    else:
        nuevo, ops = {**actual, "fecha": fecha_px}, []
        nuevo.pop("fecha_precios", None)
    nuevo["fecha_devengo"] = pd.Timestamp(hoy).strftime("%Y-%m-%d")
    nuevo["fecha_precios"] = fecha_px
    return nuevo, ops, {"opera": operar, "sin_precio": actual.get("sin_precio", []), "valor_antes": total(actual)}


def local_discreta(posiciones_usd: dict, precios_ars: dict, ccl: float | None) -> dict:
    """Simulación LOCAL y DISCRETA, separada del registro en US$: cuántos CEDEARs o acciones enteras se
    pueden tener en BYMA con estos montos, al último precio en pesos y al CCL, y cuánto queda en efectivo.
    Las posiciones que no llegan a 1 unidad (o sin precio) se marcan como no ejecutables."""
    out = {"unidades": {}, "no_ejecutables": [], "efectivo_ars": 0.0, "ccl": ccl}
    if not ccl or not math.isfinite(ccl) or ccl <= 0:
        out["no_ejecutables"] = list(posiciones_usd)
        return out
    for t, v in posiciones_usd.items():
        p = precios_ars.get(t)
        ars = float(v) * ccl
        if not p or not math.isfinite(float(p)) or float(p) <= 0:
            out["no_ejecutables"].append(t)
            out["efectivo_ars"] += ars
            continue
        u = int(ars // float(p))
        out["unidades"][t] = u
        out["efectivo_ars"] += ars - u * float(p)
        if u == 0:
            out["no_ejecutables"].append(t)
    return out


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
        # el registro de la cartera es en US$ fraccionarios; si en BYMA no llega a 1 unidad, la orden no se
        # puede hacer con este capital y se informa así (no es una compra real)
        o["ejecutable_local"] = bool(o["unidades"])
