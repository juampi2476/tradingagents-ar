"""Dividendos de la cartera: cuánto pagó cada activo en los últimos 12 meses por lo que tenés hoy y cuándo es el próximo.

El dividendo es el del activo original (Yahoo Finance), pasado a tus CEDEARs con el ratio que surge de los precios. Es bruto:
antes de la retención de impuestos afuera y de lo que cobre el broker."""
from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor

from .datos.cache import cacheado

AR = dt.timezone(dt.timedelta(hours=-3))


def _fecha(x) -> str | None:
    if isinstance(x, (list, tuple)):
        x = x[0] if x else None
    try:
        return x.isoformat()[:10] if x is not None else None
    except (AttributeError, ValueError):
        return None


def _bajar(simbolo: str) -> dict | None:
    """{pagos: [(fecha, monto por acción)], ex, pago}. None si Yahoo no contestó (no se guarda)."""
    def f():
        import yfinance as yf
        t = yf.Ticker(simbolo)
        try:
            d = t.dividends
        except Exception:  # noqa: BLE001
            return None
        try:
            cal = t.calendar
            cal = cal if isinstance(cal, dict) else {}
        except Exception:  # noqa: BLE001
            cal = {}
        pagos = [(i.date().isoformat(), float(v)) for i, v in d.items() if float(v) > 0][-24:] if d is not None and len(d) else []
        return {"pagos": pagos, "ex": _fecha(cal.get("Ex-Dividend Date")), "pago": _fecha(cal.get("Dividend Date"))}
    return cacheado(f"dividendos|{simbolo}|{dt.datetime.now(AR).date().isoformat()}", f, ttl_horas=20)


def _ratio(inst, precio_local: float, ccl: float, hasta: str) -> float | None:
    """Papeles de BYMA por cada acción de afuera, controlado contra los precios de hoy."""
    from .datos import mercado
    ext = mercado.precios_usd(inst.yahoo_externo, hasta, 20)
    if ext.empty or not (precio_local and ccl):
        return None
    return mercado.ratio_real(inst.ratio, float(ext["Close"].dropna().iloc[-1]) * ccl / precio_local)


def _uno(p: dict, ccl: float | None, hoy: dt.date) -> dict | None:
    from .instrumentos import nombre_empresa, resolver_analisis
    if p["tipo"] not in ("cedear", "local"):
        return None
    inst = resolver_analisis(p["ticker"])
    afuera = bool(inst.yahoo_externo)
    d = _bajar(inst.yahoo_externo or inst.yahoo_local)
    base = {"ticker": p["ticker"], "nombre": nombre_empresa(inst.yahoo_externo or p["ticker"]), "cantidad": p["cantidad"]}
    if d is None:
        return {**base, "estado": "sin_datos"}
    desde = (hoy - dt.timedelta(days=365)).isoformat()
    pagos = [x for x in d["pagos"] if desde < x[0] <= hoy.isoformat()]
    if not pagos and not (d["ex"] and d["ex"] >= hoy.isoformat()):
        return {**base, "estado": "no_paga"}
    ratio = _ratio(inst, p["precio"], ccl, hoy.isoformat()) if afuera else 1
    if not ratio or (not afuera and not ccl):
        return {**base, "estado": "sin_datos"}
    # los de San Pablo se bajan en reales: sin el cambio de cada día, mejor no mostrar una cifra equivocada
    if afuera and "." in inst.yahoo_externo:
        return {**base, "estado": "sin_datos"}
    por_papel = [(f, v / ratio / (1 if afuera else ccl)) for f, v in pagos]
    anual = sum(v for _, v in por_papel) * p["cantidad"]
    prox = d["ex"] if d["ex"] and d["ex"] >= hoy.isoformat() else None
    return {**base, "estado": "paga", "anual_usd": round(anual, 2), "rinde_pct": round(anual / p["valor_usd"] * 100, 2) if p.get("valor_usd") else None,
            "veces": len(por_papel), "ultimo": {"fecha": por_papel[-1][0], "usd": round(por_papel[-1][1] * p["cantidad"], 2)} if por_papel else None,
            "proximo": {"ex": prox, "pago": d["pago"] if d["pago"] and d["pago"] >= prox else None} if prox else None}


def de_cartera(valuacion: dict) -> dict:
    hoy, ccl = dt.datetime.now(AR).date(), valuacion.get("ccl")

    def seguro(p):
        try:
            return _uno(p, ccl, hoy)
        except Exception:  # noqa: BLE001
            return {"ticker": p["ticker"], "nombre": p["ticker"], "cantidad": p["cantidad"], "estado": "sin_datos"}
    with ThreadPoolExecutor(max_workers=4) as ex:
        filas = [f for f in ex.map(seguro, valuacion["posiciones"][:40]) if f]
    pagan = sorted((f for f in filas if f["estado"] == "paga"), key=lambda f: -f["anual_usd"])
    total = sum(f["anual_usd"] for f in pagan)
    return {"filas": pagan, "no_pagan": [f["ticker"] for f in filas if f["estado"] == "no_paga"], "sin_datos": [f["ticker"] for f in filas if f["estado"] == "sin_datos"],
            "total_usd": round(total, 2), "total_ars": round(total * ccl) if ccl else None, "ccl": ccl,
            "proximos": sorted(({"ticker": f["ticker"], **f["proximo"]} for f in pagan if f["proximo"]), key=lambda x: x["ex"])}
