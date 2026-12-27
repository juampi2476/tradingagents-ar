"""Operar desde Argentina: cuánto cuesta y a qué precio está el papel de BYMA que contiene al activo original.

Nada de esto entra en el puntaje, en el cartel ni en lo que leen los agentes: es información para ejecutar una orden."""
from __future__ import annotations

from . import instrumentos as I


def papel(inst):
    """El CEDEAR del activo (o la acción local, si es una empresa argentina), también si se lo pidió como activo del exterior. None si no hay."""
    if inst.tipo == "cedear" or (inst.tipo == "local" and inst.yahoo_externo):
        return inst
    if inst.tipo != "exterior":
        return None
    local = next((t for t, (adr, _) in I.LOCALES_ADR.items() if adr == inst.ticker), None)
    if local:
        return I.resolver_analisis(local)
    t = I.ALIAS_BYMA.get(inst.ticker, inst.ticker)
    return I.resolver_analisis(t, "cedear") if I._es_cedear(t) else None


def _liquidez(df) -> dict | None:
    if df is None or len(df) <= 20 or "Volume" not in df:
        return None
    v = float((df["Close"] * df["Volume"]).tail(20).median())
    if not v > 0:
        return None
    nivel = "alta" if v > 1e9 else "media" if v > 5e7 else "baja"
    return {"pesos_por_dia": round(v), "nivel": nivel, "texto": {
        "alta": "Se opera mucho: es fácil entrar y salir.", "media": "Se opera lo suficiente para montos chicos.",
        "baja": "Se opera poco: puede costar vender rápido o a buen precio."}[nivel]}


def _puntas(ticker: str, tipo: str = "cedear") -> dict:
    x = I._panel("arg_cedears" if tipo == "cedear" else "arg_stocks").get(ticker) or {}
    try:
        c, v = float(x.get("px_bid") or 0), float(x.get("px_ask") or 0)
    except (TypeError, ValueError):
        c = v = 0.0
    if c > 0 and v >= c:
        return {"compra": c, "venta": v, "spread_pct": round((v / c - 1) * 100, 2)}
    return {"spread_pct": None, "texto": "No hay puntas de compra y venta en este momento (mercado cerrado o sin ofertas)."}


def desde_argentina(inst, fecha: str, movimientos: dict | None = None) -> dict | None:
    """Los datos para ejecutar. `movimientos`: cuánto se mueve en cada plazo, para avisar en cuáles
    la comisión de acá no deja una relación razonable entre lo que se puede ganar y perder (la misma regla del puntaje)."""
    from .agentes.puntaje import MIN_RATIO, costo_ida_vuelta, relacion
    from .datos import mercado
    from .datos.paquete import _arbitraje
    p = papel(inst)
    if p is None:
        return None
    loc = mercado.precios(p.yahoo_local, fecha, 400)
    a = _arbitraje(p, fecha)
    out = {"ticker": p.ticker, "tipo": p.tipo, "original": p.yahoo_externo, "precio": None, "fecha": None, "ratio": None, "ccl": None, "ccl_implicito": None,
           "prima_pct": None, "valor_teorico": None, "liquidez": _liquidez(loc), "puntas": _puntas(p.ticker, p.tipo), "faltan": []}
    if not loc.empty:
        out.update(precio=round(float(loc["Close"].iloc[-1]), 2), fecha=loc.index[-1].date().isoformat())
    else:
        out["faltan"].append("precio en BYMA")
    if a:
        out.update(ratio=a["ratio"], ccl=a["ccl_mercado"], ccl_implicito=a["ccl_implicito"], prima_pct=a["prima"], prima_tipica=a["prima_prom_60"])
        if out["precio"] and a["prima"] is not None:
            out["valor_teorico"] = round(out["precio"] / (1 + a["prima"] / 100), 2)
    else:
        out["faltan"].append("ratio, CCL implícito y diferencia con el valor teórico")
    costo = costo_ida_vuelta(p, out["precio"] or 1)
    out["costo_pct"] = round(costo, 2)
    out["no_cubre"] = [n for n, (sh, s1) in (movimientos or {}).items() if relacion(sh, s1, costo)[2] < MIN_RATIO]
    n = f"{out['costo_pct']:.2f}".replace(".", ",")
    out["texto"] = (f"Comprar y vender en BYMA cuesta cerca de {n}% en total (comisión, IVA y derechos). " + (
        f"Para {' y '.join(out['no_cubre'])}, esa comisión se come buena parte de lo que se podría ganar: comprarlo acá tan corto es caro, diga lo que diga el cartel."
        if out["no_cubre"] else "En todos los plazos, lo que suele moverse alcanza para cubrirla."))
    return out
