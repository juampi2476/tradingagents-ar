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
    """{pagos: [(fecha, monto por acción)], splits: [(fecha, ratio)], hasta, ex, pago}. None si Yahoo no contestó (no se guarda).
    «No contestó» y «no paga» son cosas distintas: solo se da por no pagador si vino la historia de precios y no trae ningún dividendo.
    `hasta` es el último día que cubre: de ahí en adelante, los dividendos no se conocen."""
    def f():
        import yfinance as yf
        t = yf.Ticker(simbolo)
        try:
            h = t.history(period="max", auto_adjust=False, actions=True)
        except Exception:  # noqa: BLE001
            return None
        if h is None or h.empty or "Dividends" not in h.columns:
            return None
        d, sp = h["Dividends"].dropna(), h["Stock Splits"].dropna() if "Stock Splits" in h.columns else []
        try:
            cal = t.calendar
            cal = cal if isinstance(cal, dict) else {}
        except Exception:  # noqa: BLE001
            cal = {}
        pagos = [(i.date().isoformat(), float(v)) for i, v in d.items() if float(v) > 0][-60:]
        return {"pagos": pagos, "splits": [(i.date().isoformat(), float(v)) for i, v in sp.items() if float(v) > 0] if len(sp) else [], "hasta": h.index[-1].date().isoformat(), "ex": _fecha(cal.get("Ex-Dividend Date")), "pago": _fecha(cal.get("Dividend Date"))}
    return cacheado(f"dividendos2|{simbolo}|{dt.datetime.now(AR).date().isoformat()}", f, ttl_horas=20)


def _d(x: float, nd: int = 2) -> str:
    return f"{x:,.{nd}f}".replace(",", "_").replace(".", ",").replace("_", ".")


CADA = [(25, 38, 12, "todos los meses"), (55, 70, 6, "cada 2 meses"), (80, 100, 4, "cada 3 meses"), (110, 132, 3, "cada 4 meses"),
        (160, 205, 2, "cada 6 meses"), (330, 400, 1, "una vez por año")]


def _cada(fechas: list[dt.date], hoy: dt.date) -> tuple[int, str] | None:
    """(pagos por año, "cada 3 meses") solo si de verdad paga con un ritmo parejo y no se cortó. Si no, None."""
    if len(fechas) < 3:
        return None
    ult = fechas[-9:]
    huecos = sorted((b - a).days for a, b in zip(ult, ult[1:]))
    medio = huecos[len(huecos) // 2]
    for lo, hi, n, frase in CADA:
        if lo <= medio <= hi:
            parejos = sum(abs(h - medio) <= medio * .3 for h in huecos)
            return (n, frase) if parejos >= len(huecos) - (len(huecos) >= 6) and (hoy - fechas[-1]).days <= medio * 1.5 else None
    return None


def importante(inst, precio: float | None, moneda: str, clase: str, hoy: dt.date | None = None) -> dict | None:
    """El aviso del resumen del análisis: cuánto paga de dividendos y cada cuánto. None si no paga o no hay dato."""
    if clase in ("cripto", "oro") or getattr(inst, "es_futuro", False) or getattr(inst, "es_bono", False):
        return None
    sim = inst.yahoo_externo or inst.yahoo_local
    d = _bajar(sim) if sim else None
    if not d:
        return None
    hoy = hoy or dt.datetime.now(AR).date()
    pagos = [(dt.date.fromisoformat(f), v) for f, v in d["pagos"] if f <= hoy.isoformat()]
    ultimos = [x for x in pagos if x[0] > hoy - dt.timedelta(days=365)]
    if not ultimos:
        return None
    cada = _cada([f for f, _ in pagos], hoy)
    if cada:                         # un año corrido puede agarrar un pago de más o de menos: se cuentan los que tocan
        ultimos = pagos[-cada[0]:]
    n, total = len(ultimos), sum(v for _, v in ultimos)
    veces = "1 vez" if n == 1 else f"{n} veces"
    # en San Pablo se paga en reales y acá se muestra en otra moneda: se dice cada cuánto, sin inventar un monto
    con_monto = bool(precio) and not (inst.yahoo_externo and "." in inst.yahoo_externo)
    titulo = f"Es importante: paga dividendos {cada[1]}" if cada else "Es importante: paga dividendos, sin fecha fija"
    if con_monto:
        base = 1000 if moneda != "$" else 100000
        texto = (f"En el último año pagó {moneda} {_d(total)} por acción" + (f", en {n} pagos. " if n > 1 else ", en un solo pago. ")
                 + f"Por cada {moneda} {_d(base, 0)} puestos al precio de hoy, son unos {moneda} {_d(total / precio * base, 0)} por año ({_d(total / precio * 100, 1)}%).")
    else:
        texto = f"En el último año pagó {veces}."
    from .datos.tiempo import es_hoy
    ex = d.get("ex") if es_hoy(hoy) else None       # el próximo pago que se conoce hoy no se conocía en una fecha pasada
    if ex and ex > hoy.isoformat():
        texto += f" El próximo lo cobra quien la tenga comprada antes del {ex[8:10]}/{ex[5:7]}/{ex[:4]}."
    return {"titulo": titulo, "texto": texto, "ojo": "Es antes de impuestos y comisiones. El monto puede cambiar o cortarse. No cambia el puntaje.",
            "cada": cada[1] if cada else None, "pagos": n, "rinde_pct": round(total / precio * 100, 2) if con_monto else None}


def _ratio(inst, precio_local: float, ccl: float, hasta: str) -> float | None:
    """Papeles de BYMA por cada acción de afuera, controlado contra los precios de hoy."""
    from .datos import mercado
    ext = mercado.precios_usd(inst.yahoo_externo, hasta, 20)
    if ext.empty or not (precio_local and ccl):
        return None
    return mercado.ratio_real(inst.ratio, float(ext["Close"].dropna().iloc[-1]) * ccl / precio_local)


def _uno(p: dict, ccl: float | None, hoy: dt.date) -> dict | None:
    from .aciertos import nombre_corto
    from .instrumentos import resolver_analisis
    if p["tipo"] not in ("cedear", "local"):
        return None
    inst = resolver_analisis(p["ticker"])
    afuera = bool(inst.yahoo_externo)
    d = _bajar(inst.yahoo_externo or inst.yahoo_local)
    base = {"ticker": p["ticker"], "nombre": nombre_corto(inst), "cantidad": p["cantidad"]}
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
