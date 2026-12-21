"""Calendario: datos económicos que mueven el mercado (INDEC, Fed, inflación y empleo de EE.UU.) y fechas de
presentación de balances de las empresas (las que sigue el usuario y las de los CEDEARs más conocidos).

Las fechas de balances salen de Yahoo Finance (son estimadas hasta que la empresa las confirma).
"""
from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor

from .datos.cache import cacheado
from .datos.calendario_macro import EVENTOS
from .instrumentos import CEDEARS, NOMBRES, resolver

AR = dt.timezone(dt.timedelta(hours=-3))
DESTACADOS = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA", "MELI", "KO", "JPM", "XOM", "GGAL", "YPFD",
              "BMA", "PAMP", "VIST"]


def _hoy() -> dt.date:
    return dt.datetime.now(AR).date()


def macro(desde: dt.date, hasta: dt.date) -> list:
    out = []
    for fecha, pais, titulo, fuente, hora in EVENTOS:
        f = dt.date.fromisoformat(fecha)
        if desde <= f <= hasta:
            out.append({"fecha": fecha, "tipo": "macro", "pais": pais, "titulo": titulo, "fuente": fuente, "hora": hora})
    return out


def _simbolo_yahoo(ticker: str) -> str | None:
    try:
        inst = resolver(ticker)
    except Exception:  # noqa: BLE001
        return None
    if inst.es_futuro:
        return None
    return inst.yahoo_externo or inst.yahoo_local


def _proximo_balance(simbolo: str) -> str | None:
    """Próxima fecha de balance según Yahoo (guardada un día)."""
    def bajar():
        import yfinance as yf
        try:
            cal = yf.Ticker(simbolo).calendar or {}
        except Exception:  # noqa: BLE001
            return {"fecha": None}
        fechas = cal.get("Earnings Date") if isinstance(cal, dict) else None
        fechas = [f for f in (fechas or []) if isinstance(f, (dt.date, dt.datetime))]
        return {"fecha": min(fechas).isoformat()[:10] if fechas else None}
    return (cacheado(f"balance|{simbolo}|{_hoy().isoformat()}", bajar, ttl_horas=24) or {}).get("fecha")


def balances(tickers: list[str], desde: dt.date, hasta: dt.date) -> list:
    pares = [(t, _simbolo_yahoo(t)) for t in dict.fromkeys(tickers)]
    pares = [(t, s) for t, s in pares if s]
    with ThreadPoolExecutor(max_workers=8) as ex:
        fechas = list(ex.map(lambda p: _proximo_balance(p[1]), pares))
    out = []
    for (t, s), f in zip(pares, fechas):
        if f and desde <= dt.date.fromisoformat(f) <= hasta:
            out.append({"fecha": f, "tipo": "balance", "pais": "", "ticker": t, "fuente": "Yahoo Finance",
                        "titulo": f"Balance de {NOMBRES.get(t, t)} ({t})", "hora": None})
    return out


def eventos(seguidos: list[str] | None = None, dias: int = 45) -> dict:
    hoy = _hoy()
    hasta = hoy + dt.timedelta(days=dias)
    seguidos = [t for t in (seguidos or []) if t]
    lista = macro(hoy, hasta) + balances(seguidos + [t for t in DESTACADOS if t in CEDEARS or t in NOMBRES], hoy, hasta)
    for e in lista:
        e["tuyo"] = e.get("ticker") in seguidos
    lista.sort(key=lambda e: (e["fecha"], e["tipo"] != "macro", e["titulo"]))
    return {"desde": hoy.isoformat(), "hasta": hasta.isoformat(), "eventos": lista}
