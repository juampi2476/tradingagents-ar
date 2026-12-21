"""Calendario: datos económicos que mueven el mercado (INDEC, Fed, inflación y empleo de EE.UU.) y fechas de
presentación de balances de las empresas (las que sigue el usuario y las de los CEDEARs más conocidos).

Las fechas de balances salen del calendario de resultados de Nasdaq (empresas de EE.UU. y ADRs): en vivo si el
servidor llega a Nasdaq y, si no, de la copia guardada en datos/balances_nasdaq.py. Para las que no figuran ahí se prueba
Yahoo Finance. Son estimadas hasta que la empresa las confirma.
"""
from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor

import logging

import requests

from .datos.cache import cacheado
from .datos import balances_nasdaq
from .datos.calendario_macro import EVENTOS
from .instrumentos import CEDEARS, NOMBRES, resolver

log = logging.getLogger(__name__)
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


HORAS_NASDAQ = {"time-pre-market": "antes de la apertura", "time-after-hours": "después del cierre"}
CABECERAS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/124.0 Safari/537.36", "Accept": "application/json, text/plain, */*",
             "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip, deflate",
             "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
ESTADO = {"nasdaq_ok": 0, "nasdaq_error": None, "caido_hasta": 0.0}


def _nasdaq_dia(fecha: dt.date) -> dict | None:
    """Empresas que presentan resultados ese día según Nasdaq: {símbolo: hora}. None si no se pudo leer."""
    def bajar():
        try:
            r = requests.get("https://api.nasdaq.com/api/calendar/earnings", params={"date": fecha.isoformat()},
                             headers=CABECERAS, timeout=12)
            r.raise_for_status()
            filas = ((r.json() or {}).get("data") or {}).get("rows") or []
        except Exception as e:  # noqa: BLE001
            ESTADO["nasdaq_error"] = f"{type(e).__name__}: {str(e)[:120]}"
            log.warning("Calendario de Nasdaq %s: %s", fecha, ESTADO["nasdaq_error"])
            return None                      # no se guarda: se vuelve a intentar la próxima vez
        ESTADO["nasdaq_ok"] += 1
        return {"filas": {str(f.get("symbol", "")).upper(): HORAS_NASDAQ.get(f.get("time")) for f in filas if f.get("symbol")}}
    v = cacheado(f"nasdaq_balances|{fecha.isoformat()}", bajar, ttl_horas=12)
    return v["filas"] if v else None


def _nasdaq(desde: dt.date, hasta: dt.date) -> dict:
    """{símbolo: (fecha, hora)} con la primera fecha de cada empresa en el período (solo días hábiles).

    Primero en vivo; si Nasdaq no responde (suele bloquear servidores en la nube), se usa la copia guardada y no se
    vuelve a intentar por 6 horas, para que la agenda no tarde."""
    import time
    dias = [desde + dt.timedelta(days=i) for i in range((hasta - desde).days + 1)]
    dias = [d for d in dias if d.weekday() < 5]
    por_dia = []
    if dias and time.time() >= ESTADO["caido_hasta"]:
        primero = _nasdaq_dia(dias[0])
        if primero is None:
            ESTADO["caido_hasta"] = time.time() + 6 * 3600
        else:
            with ThreadPoolExecutor(max_workers=6) as ex:
                por_dia = [primero] + list(ex.map(_nasdaq_dia, dias[1:]))
    out = {}
    for d, filas in zip(dias, por_dia):
        for s, hora in (filas or {}).items():
            out.setdefault(s, (d.isoformat(), hora))
    vivo = {d for d, filas in zip(dias, por_dia) if filas is not None}
    for s, (f, hora) in balances_nasdaq.balances().items():          # copia guardada para los días no leídos
        if s not in out and desde.isoformat() <= f <= hasta.isoformat() and dt.date.fromisoformat(f) not in vivo:
            out[s] = (f, hora)
    return out


def _proximo_balance(simbolo: str) -> str | None:
    """Próxima fecha de balance según Yahoo (guardada un día; si Yahoo no responde, no se guarda)."""
    def bajar():
        import yfinance as yf
        try:
            cal = yf.Ticker(simbolo).calendar or {}
        except Exception:  # noqa: BLE001
            return None
        fechas = cal.get("Earnings Date") if isinstance(cal, dict) else None
        fechas = [f for f in (fechas or []) if isinstance(f, (dt.date, dt.datetime))]
        return {"fecha": min(fechas).isoformat()[:10] if fechas else None}
    return (cacheado(f"balance|{simbolo}|{_hoy().isoformat()}", bajar, ttl_horas=24) or {}).get("fecha")


def balances(tickers: list[str], desde: dt.date, hasta: dt.date) -> list:
    pares = [(t, _simbolo_yahoo(t)) for t in dict.fromkeys(tickers)]
    pares = [(t, s) for t, s in pares if s]
    nq = _nasdaq(desde, hasta)
    resto = [(t, s) for t, s in pares if s.upper() not in nq]
    with ThreadPoolExecutor(max_workers=8) as ex:
        fechas_yahoo = dict(zip([t for t, _ in resto], ex.map(lambda p: _proximo_balance(p[1]), resto)))
    out = []
    for t, s in pares:
        if s.upper() in nq:
            f, hora = nq[s.upper()]
            fuente = "Nasdaq"
        else:
            f, hora, fuente = fechas_yahoo.get(t), None, "Yahoo Finance"
        if f and desde <= dt.date.fromisoformat(f) <= hasta:
            out.append({"fecha": f, "tipo": "balance", "pais": "", "ticker": t, "fuente": fuente,
                        "titulo": f"Balance de {NOMBRES.get(t, t)} ({t})", "hora": hora})
    return out


def eventos(seguidos: list[str] | None = None, dias: int = 45) -> dict:
    hoy = _hoy()
    hasta = hoy + dt.timedelta(days=dias)
    seguidos = [t for t in (seguidos or []) if t]
    lista = macro(hoy, hasta) + balances(seguidos + [t for t in DESTACADOS if t in CEDEARS or t in NOMBRES], hoy, hasta)
    for e in lista:
        e["tuyo"] = e.get("ticker") in seguidos
    lista.sort(key=lambda e: (e["fecha"], e["tipo"] != "macro", e["titulo"]))
    return {"desde": hoy.isoformat(), "hasta": hasta.isoformat(), "eventos": lista,
            "fuentes": {"nasdaq_en_vivo": ESTADO["nasdaq_ok"] > 0 and not ESTADO["nasdaq_error"],
                        "copia_nasdaq": balances_nasdaq.ACTUALIZADO}}
