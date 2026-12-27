"""Balances oficiales de la SEC (gratis, sin clave) para cuando a Yahoo le falta un trimestre.

Yahoo tarda semanas en cargar algunos balances (Micron, Nvidia) y a veces no trae los de una empresa (Boeing). La SEC los
publica el mismo día. Solo sirve para empresas que presentan 10-Q (las de EE.UU.), siempre en dólares.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from .cache import cacheado


def _cabecera() -> dict:
    """La SEC exige que el programa se identifique con un mail de contacto (si no, responde 403). Es el mismo desde
    el que la página manda los informes; solo lo ve la SEC."""
    mail = os.getenv("SEC_CONTACTO") or os.getenv("MAIL_REMITENTE") or os.getenv("GMAIL_USUARIO")
    return {"User-Agent": f"TradingAgents-AR {mail or 'tradingagents-ar.onrender.com'}", "Accept-Encoding": "gzip, deflate"}


TABLAS = {
    "quarterly_financials": {
        "Total Revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "RevenuesNetOfInterestExpense",
                          "RevenueFromContractWithCustomerIncludingAssessedTax"],
        "Operating Income": ["OperatingIncomeLoss"],
        "Net Income": ["NetIncomeLoss"],
        "Net Income Common Stockholders": ["NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLoss"],
        "Diluted Average Shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"]},
    "quarterly_balance_sheet": {"Common Stock Equity": ["StockholdersEquity"]},
    "quarterly_cashflow": {
        "Operating Cash Flow": ["NetCashProvidedByUsedInOperatingActivities"],
        "Capital Expenditure": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"]},
}


def _bajar(url: str):
    import requests
    try:
        r = requests.get(url, headers=_cabecera(), timeout=12)
        if not r.ok and r.status_code != 404:
            print(f"[sec] {url.split('/')[-1]}: HTTP {r.status_code}")
        return r.json() if r.ok else None
    except Exception as e:  # noqa: BLE001
        print(f"[sec] {type(e).__name__}")
        return None


def _cik(tk: str) -> str | None:
    def bajar():
        d = _bajar("https://www.sec.gov/files/company_tickers.json")
        return {v["ticker"]: f"{int(v['cik_str']):010d}" for v in d.values()} if d else None
    return (cacheado("sec|ciks", bajar, ttl_horas=24 * 7) or {}).get(tk)


_SEDE_FALLO: dict = {}


def sede(tk: str) -> str | None:
    """País o estado de la sede que la empresa declaró en la SEC ("Argentina", "CA"). None si no presenta ahí o la SEC no responde."""
    import time
    if time.time() - max(_SEDE_FALLO.get(tk, 0), _SEDE_FALLO.get("*", 0)) < 3600:
        return None

    def bajar():
        cik = _cik(tk)
        if not cik:
            return None
        d = _bajar(f"https://data.sec.gov/submissions/CIK{cik}.json")
        a = ((d or {}).get("addresses") or {}).get("business") or {}
        return {"sede": a.get("country") or a.get("stateOrCountryDescription") or a.get("stateOrCountry") or ""} if d else None
    r = cacheado(f"sec|sede|{tk}", bajar, ttl_horas=24 * 30)
    if r is None:
        _SEDE_FALLO[tk] = time.time()
        if not cacheado("sec|ciks", lambda: None, ttl_horas=24 * 7):       # la SEC no contesta: no se insiste por cada empresa
            _SEDE_FALLO["*"] = time.time()
    return (r or {}).get("sede") or None


def _concepto(tk: str, nombre: str) -> list:
    cik = _cik(tk)
    if not cik:
        return []
    def bajar():
        d = _bajar(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{nombre}.json")
        if not d:
            return None
        u = d.get("units") or {}
        desde = (pd.Timestamp.today() - pd.Timedelta(days=1000)).strftime("%Y-%m-%d")
        return [x for x in (u.get("USD") or u.get("shares") or []) if x["end"] >= desde and x.get("form", "")[:4] in ("10-Q", "10-K")]
    return cacheado(f"sec|{tk}|{nombre}", bajar, ttl_horas=12) or []


def _dias(a, b) -> int:
    return (pd.Timestamp(b) - pd.Timestamp(a)).days


def por_trimestre(hechos: list, acciones: bool = False) -> dict:
    """{fecha de cierre: valor del trimestre}. Los 10-Q y 10-K muchas veces informan solo el acumulado del año: el trimestre
    es el acumulado menos el acumulado anterior. Si un dato se corrigió después, vale el último presentado."""
    v = {}
    for x in sorted(hechos, key=lambda x: x["filed"]):
        v[(x.get("start"), x["end"])] = float(x["val"])
    out = {}
    for (ini, fin), val in v.items():
        if ini is None:
            out[fin] = val
        elif 75 <= _dias(ini, fin) <= 105:
            out[fin] = val
    for (ini, fin), val in v.items():
        if ini is None or fin in out:
            continue
        if acciones:                                     # un promedio de acciones no se resta
            out[fin] = val
            continue
        previo = [w for (i2, f2), w in v.items() if i2 == ini and 75 <= _dias(f2, fin) <= 105]
        if previo:
            out[fin] = val - previo[0]
    return out


def tabla(tk: str, que: str) -> pd.DataFrame | None:
    """La misma forma que las tablas de Yahoo: filas = rubros, columnas = cierre del trimestre (el más nuevo primero)."""
    filas = TABLAS.get(que)
    if not filas or not _cik(tk):
        return None
    nombres = sorted({c for cs in filas.values() for c in cs})
    with ThreadPoolExecutor(4) as ex:
        datos = dict(zip(nombres, ex.map(lambda c: _concepto(tk, c), nombres)))
    out = {}
    for fila, conceptos in filas.items():
        series = [por_trimestre(datos[c], "Shares" in fila) for c in conceptos if datos[c]]
        series = [s for s in series if s]
        if not series:
            continue
        ultimo = max(max(s) for s in series)             # el rubro que la empresa usa hoy, no uno abandonado
        vigentes = [s for s in series if max(s) == ultimo]
        out[fila] = max(vigentes, key=lambda s: s[ultimo]) if fila == "Total Revenue" else vigentes[0]
    if not out:
        return None
    df = pd.DataFrame(out).T
    df.columns = pd.to_datetime(df.columns)
    if "Operating Cash Flow" in df.index and "Capital Expenditure" in df.index:
        df.loc["Free Cash Flow"] = df.loc["Operating Cash Flow"] - df.loc["Capital Expenditure"]
        df = df.drop(index="Capital Expenditure")
    return df[sorted(df.columns, reverse=True)[:8]]


def presenta_trimestral(tk: str) -> bool:
    """¿Es una empresa que presenta 10-Q en dólares? (las extranjeras presentan 20-F, a veces con ADR de varias acciones)"""
    h = [x for x in _concepto(tk, "NetIncomeLoss") if x["form"].startswith("10-Q")]
    return bool(h) and _dias(max(x["end"] for x in h), pd.Timestamp.today()) < 300


def completar(tk: str, que: str, yahoo: pd.DataFrame | None) -> pd.DataFrame | None:
    """Yahoo manda; la SEC solo llena lo que falta (un trimestre entero o un rubro vacío)."""
    s = tabla(tk, que)
    if s is None:
        return yahoo
    if yahoo is None or yahoo.empty:
        return s
    y = yahoo.copy()
    y.columns = pd.to_datetime(y.columns)
    # Yahoo redondea el cierre a fin de mes (31/08 en vez de 03/09): es el mismo trimestre
    s = s.rename(columns={c: next((d for d in y.columns if abs((d - c).days) <= 20), c) for c in s.columns})
    s = s.loc[:, ~s.columns.duplicated()]
    if "Diluted Average Shares" in s.index and "Diluted Average Shares" in y.index:
        a, b = y.loc["Diluted Average Shares"].dropna(), s.loc["Diluted Average Shares"].dropna()
        if len(a) and len(b) and not 0.8 < float(b[b.index.max()]) / float(a[a.index.max()]) < 1.25:
            s = s.drop(index="Diluted Average Shares")   # hubo un split en el medio: las acciones no son comparables
    z = y.astype(float, errors="ignore").combine_first(s)
    return z[sorted(z.columns, reverse=True)]
