"""Mapa de calor del día por sectores: acciones argentinas y CEDEARs coloreados por la variación de hoy
y con un tamaño proporcional al monto operado.

Usa los paneles en vivo de data912 (los mismos que ya usa "Mejor cartera"), con caché corta.
Solo muestra precios y variaciones: no es una recomendación.
"""
from __future__ import annotations

import datetime as dt

from . import mercado_ar
from .instrumentos import NOMBRES

AR = dt.timezone(dt.timedelta(hours=-3))
MAX_ACCIONES = 70
MAX_CEDEARS = 120

SECTORES_AR = {
    "Bancos y financieras": "GGAL BMA BBAR SUPV VALO BHIP BPAT BYMA BRIO FIPL A3 MTR",
    "Petróleo y gas": "YPFD PAMP TGSU2 TGNO4 CGPA2 DGCU2 CAPX GBAN METR VIST PGR ECOG",
    "Electricidad": "CEPU EDN TRAN CECO2 DGCE CAPU EDSH GCDI",
    "Materiales y construcción": "ALUA TXAR LOMA HARG FERR CELU CARC LONG GAMI CADO DYCA IEB",
    "Telecomunicaciones": "TECO2 CVH GCLA",
    "Consumo y alimentos": "MOLI MOLA LEDE MORI SAMI INVJ PATA SEMI RIGO ESME GRIM HAVA",
    "Agro e inmobiliario": "CRES IRSA AGRO IRCP POLL INAG",
    "Industria e infraestructura": "MIRG COME BOLT GARO INTR OEST AUSO CTIO FIPL",
    "Salud": "RICH ROSE",
}
SECTORES_EEUU = {
    "Tecnología": "SNDK MRVL NBIS CRWV ALAB ANET SKHY AMAT LRCX RGTI KLAC ON AAPL MSFT NVDA AMD INTC ORCL CSCO IBM ADBE CRM QCOM AVGO TSM TXN SAP PLTR MU ASML GLOB SHOP "
                  "SNOW UBER ARM SMCI DELL HPQ ACN INFY NOW PANW CRWD",
    "Comunicaciones": "ASTS RBLX DISN GOOGL GOOG META NFLX DIS T VZ SPOT BIDU SNAP TMUS",
    "Consumo discrecional": "XPEV NIO STLA EBAY ANF JMIA LI RIVN AMZN TSLA MELI BABA NKE MCD SBUX HD JD PDD GM F TM ABNB ARCO DESP LVS RACE BKNG LOW TGT",
    "Consumo básico": "ADGO KO PEP WMT PG COST MO PM KMB BRFS MDLZ CL",
    "Financiero": "XP JPM BAC C WFC GS MS V MA PYPL AXP BRKB HSBC ITUB BBD NU SCHW BLK SAN BCS",
    "Salud": "RDOR3 JNJ PFE MRK ABBV LLY UNH AMGN GILD BMY NVO AZN MRNA ABT TMO",
    "Energía": "VST CEG FSLR GPRK PETR3 ENPH XOM CVX SHEL BP PBR OXY SLB HAL COP VIST E",
    "Materiales y minería": "B NG LAC MP SID VALE RIO BHP GOLD NEM FCX SCCO HMY AUY PAAS",
    "Industria": "GEV RKLB SATL BA CAT GE MMM HON LMT UPS DE RTX",
    "Cripto": "HUT RIOT IREN MARA MSTR COIN IBIT ETHA",
    "ETFs e índices": "TQQQ IVV SMH CIBR RSP XLU XLP XLC SPXL ACWI VIG VXX EWY SPY QQQ DIA IWM EEM EWZ GLD SLV XLE XLF ARKK EFA FXI VEA VWO XLK XLV URA",
}


def _mapa_sectores(d: dict) -> dict:
    out = {}
    for sector, tickers in d.items():
        for t in tickers.split():
            out.setdefault(t, sector)
    return out


SECTOR_AR = _mapa_sectores(SECTORES_AR)
SECTOR_EEUU = _mapa_sectores(SECTORES_EEUU)


def _es_especie_dolar(sym: str, panel: dict) -> bool:
    """AAPLD / AAPLC (o TGSUD para TGSU2) son la misma especie en dólares MEP o cable: se muestra solo la de pesos."""
    if "." in sym:
        return True
    if len(sym) < 3 or sym[-1] not in ("D", "C"):
        return False
    base = sym[:-1]
    return base in panel or any(o != sym and o[:-1] == base and o[-1] not in ("D", "C") for o in panel)


def _filas(panel: dict, maximo: int, sectores: dict) -> list:
    out = []
    for sym, x in panel.items():
        if not sym or _es_especie_dolar(sym, panel):
            continue
        try:
            pct = float(x.get("pct_change"))
            precio = float(x.get("c") or 0)
            vol = float(x.get("v") or 0)
        except (TypeError, ValueError):
            continue
        if precio <= 0 or vol <= 0 or abs(pct) > 60:      # sin operaciones hoy o dato roto
            continue
        out.append({"ticker": sym, "nombre": NOMBRES.get(sym, sym), "sector": sectores.get(sym, "Otros"),
                    "pct": round(pct, 2), "precio": precio, "monto": round(precio * vol)})
    out.sort(key=lambda r: -r["monto"])                     # los de más monto operado primero
    return out[:maximo]


def _resumen(filas: list) -> dict:
    if not filas:
        return {"suben": 0, "bajan": 0, "sin_cambio": 0, "promedio": None}
    suben = sum(1 for f in filas if f["pct"] > 0.05)
    bajan = sum(1 for f in filas if f["pct"] < -0.05)
    return {"suben": suben, "bajan": bajan, "sin_cambio": len(filas) - suben - bajan,
            "promedio": round(sum(f["pct"] for f in filas) / len(filas), 2)}


def mapa() -> dict:
    acciones = _filas(mercado_ar._live("arg_stocks"), MAX_ACCIONES, SECTOR_AR)
    cedears = _filas(mercado_ar._live("arg_cedears"), MAX_CEDEARS, SECTOR_EEUU)
    return {"acciones": acciones, "cedears": cedears,
            "resumen": {"acciones": _resumen(acciones), "cedears": _resumen(cedears)},
            "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M"),
            "fuente": "data912 (paneles de BYMA, con demora)"}
