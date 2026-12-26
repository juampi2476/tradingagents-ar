"""Splits, comprobados con una fuente distinta de la de los precios.

La serie de precios es de Yahoo. Cuando hay un split, Yahoo reescribe toda la historia en otra escala; cuando corrige un error, también cambia el
pasado. Desde el precio solo no se distinguen. Acá un split vale recién si lo confirma alguien más:
  1. el calendario de splits de Nasdaq (publica unos tres meses: se consulta todos los días y se guarda lo de los activos que seguimos), o
  2. el balance presentado ante la SEC, con el mismo ratio que informa Yahoo en esa fecha.
Si nadie lo confirma no se corrige nada: el resultado queda como no evaluable."""
from __future__ import annotations

import datetime as dt
import re

from .. import db
from .cache import cacheado

NASDAQ = "https://api.nasdaq.com/api/calendar/splits"
PARECIDO = .03          # cuánto puede diferir el salto del precio del ratio oficial (redondeos y dividendos en acciones)
_LISTO = False


def iniciar():
    global _LISTO
    if not _LISTO:
        db.ejecutar("CREATE TABLE IF NOT EXISTS splits (simbolo TEXT, fecha TEXT, ratio DOUBLE PRECISION, fuente TEXT, visto TEXT, PRIMARY KEY (simbolo, fecha))")
        _LISTO = True


def ratio(t: str) -> float | None:
    """«3 : 1» es 3 (cada acción pasa a ser tres); «1:20» es 0,05."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?::|for|-for-)\s*(\d+(?:\.\d+)?)\s*", str(t), re.I)
    return float(m[1]) / float(m[2]) if m and float(m[1]) > 0 and float(m[2]) > 0 else None


def _nasdaq() -> list:
    import requests
    r = requests.get(NASDAQ, timeout=12, headers={"User-Agent": "Mozilla/5.0 (compatible; tradingagents-ar)", "Accept": "application/json"})
    r.raise_for_status()
    out = []
    for x in ((r.json().get("data") or {}).get("rows")) or []:
        k = ratio(x.get("ratio"))
        try:
            f = dt.datetime.strptime(str(x.get("executionDate")), "%m/%d/%Y").date().isoformat()
        except ValueError:
            continue
        if k:
            out.append((str(x.get("symbol") or "").upper(), f, k))
    return out


def registrar(simbolos, bajar=_nasdaq) -> int:
    """Guarda los splits anunciados de los activos que se siguen. Una vez por día alcanza."""
    iniciar()
    s, n = {x.upper() for x in simbolos}, 0
    for sim, f, k in bajar():
        if sim in s:
            db._upsert("splits", {"simbolo": sim, "fecha": f}, {"ratio": k, "fuente": "Nasdaq", "visto": db.ahora()})
            n += 1
    return n


def _sec(sim: str) -> list:
    """[(fecha, ratio)] que la empresa declaró en sus balances."""
    from . import sec

    def f():
        cik = sec._cik(sim)
        d = sec._bajar(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/StockholdersEquityNoteStockSplitConversionRatio1.json") if cik else None
        return sorted({(x["end"], float(x["val"])) for u in (d.get("units") or {}).values() for x in u if x.get("end") and x.get("val")}) if d else None
    return cacheado(f"sec|splits|{sim}", f, ttl_horas=24) or []


def _yahoo(sim: str) -> list:
    from ..dividendos import _bajar
    return (_bajar(sim) or {}).get("splits") or []


def verificados(sim: str, desde: str, hasta: str) -> list:
    """[(fecha, ratio, quién lo confirma)] con fecha efectiva después de `desde` y hasta `hasta` inclusive."""
    iniciar()
    out = {r["fecha"]: (r["fecha"], float(r["ratio"]), "Nasdaq") for r in db.ejecutar("SELECT fecha, ratio FROM splits WHERE simbolo=? AND fecha>? AND fecha<=?", (sim, desde, hasta), todos=True)}
    try:
        pendientes = [(f, k) for f, k in _yahoo(sim) if desde < f <= hasta and f not in out]
        oficiales = _sec(sim) if pendientes else []
        for f, k in pendientes:
            cerca = lambda g: abs((dt.date.fromisoformat(g) - dt.date.fromisoformat(f)).days) <= 120  # noqa: E731, B023
            if any(cerca(g) and abs(v / k - 1) < .001 for g, v in oficiales):
                out[f] = (f, float(k), "SEC")
    except Exception as e:  # noqa: BLE001
        print(f"[eventos] {sim}: {type(e).__name__}", flush=True)
    return [out[f] for f in sorted(out)]


def escala(sim: str, desde: str, hasta: str, anotado: float, ahora: float, buscar=None) -> tuple[float | None, str]:
    """Por cuánto hay que dividir un precio anotado el día `desde` para compararlo con los que muestra hoy la fuente.
    (1, "") si no cambió; (ratio, explicación) si hay un split confirmado que lo explica; (None, motivo) si no se puede saber."""
    salto = anotado / ahora
    ev = (buscar or verificados)(sim, desde, hasta)
    k = 1.0
    for _, r, _ in ev:
        k *= r
    if ev and abs(salto / k - 1) <= PARECIDO:
        return k, "Hubo un split confirmado por " + " y ".join(sorted({q for *_, q in ev})) + ": " + ", ".join(f"{_txt(r)} el {f[8:10]}/{f[5:7]}/{f[:4]}" for f, r, _ in ev) + ". El precio anotado se pasa a la escala nueva con ese ratio."
    if ev:
        return None, f"Hay un split confirmado, pero la fuente de precios todavía no lo refleja bien: anotamos {anotado:.2f} y hoy muestra {ahora:.2f} para ese día."
    if abs(salto - 1) <= .001:
        return 1.0, ""
    if abs(salto - 1) <= .01:
        return 1.0, f"La fuente corrigió el precio de ese día a {ahora:.2f}. Vale el que anotamos: {anotado:.2f}."
    return None, f"La fuente cambió el precio de ese día de {anotado:.2f} a {ahora:.2f} y ninguna otra fuente confirma un split. No se evalúa."


def _txt(k: float) -> str:
    return f"{k:g} por 1" if k >= 1 else f"1 por {1 / k:g}"
