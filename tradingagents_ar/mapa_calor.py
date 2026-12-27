"""Mapa de calor por sectores, estilo terminal: acciones argentinas, CEDEARs o todo el S&P 500.

- Color: variación en el período elegido (1D, 1S, 1M, 3M, YTD, 1A).
- Tamaño: monto operado (en BYMA, el de hoy según data912; en el S&P 500, el promedio de los últimos
  20 días en dólares según Yahoo Finance).
- Acciones y CEDEARs en 1D salen de los paneles en vivo de data912; los demás períodos y el S&P 500,
  de los cierres diarios de Yahoo Finance. Todo con demora y con caché.
Solo muestra precios y variaciones: no es una recomendación.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
import traceback

import pandas as pd

from . import mercado_ar
from .instrumentos import NOMBRES

AR = dt.timezone(dt.timedelta(hours=-3))
MAX_ACCIONES = 70
MAX_CEDEARS = 120
UNIVERSOS = ("acciones", "cedears", "bonos", "sp500", "ndx", "dow", "brasil", "europa", "japon", "cripto", "etfs")
PERIODOS = {"1D": 1, "1S": 5, "1M": 21, "3M": 63, "YTD": None, "1A": 252}
TTL = {"1D": 300, "otro": 1800}          # segundos de caché

SECTORES_AR = {
    "Bancos y financieras": "GGAL BMA BBAR SUPV VALO BHIP BPAT BYMA BRIO FIPL A3 MTR",
    "Petróleo y gas": "YPFD PAMP TGSU2 TGNO4 CGPA2 DGCU2 CAPX GBAN METR VIST PGR ECOG",
    "Electricidad": "CEPU EDN TRAN CECO2 DGCE CAPU EDSH GCDI",
    "Materiales y construcción": "ALUA TXAR LOMA HARG FERR CELU CARC LONG GAMI CADO DYCA IEB",
    "Telecomunicaciones": "TECO2 CVH GCLA",
    "Consumo y alimentos": "MOLI MOLA LEDE MORI SAMI INVJ PATA SEMI RIGO ESME GRIM HAVA",
    "Agro e inmobiliario": "CRES IRSA AGRO IRCP POLL INAG",
    "Industria e infraestructura": "MIRG COME BOLT GARO INTR OEST AUSO CTIO",
    "Salud": "RICH ROSE",
}
SECTORES_EEUU = {
    "Tecnología": "SNDK MRVL NBIS CRWV ALAB ANET SKHY AMAT LRCX RGTI KLAC ON AAPL MSFT NVDA AMD INTC ORCL CSCO IBM "
                  "ADBE CRM QCOM AVGO TSM TXN SAP PLTR MU ASML GLOB SHOP SNOW UBER ARM SMCI DELL HPQ ACN INFY NOW PANW CRWD",
    "Comunicaciones": "ASTS RBLX DISN GOOGL GOOG META NFLX DIS T VZ SPOT BIDU SNAP TMUS",
    "Consumo discrecional": "XPEV NIO STLA EBAY ANF JMIA LI RIVN AMZN TSLA MELI BABA NKE MCD SBUX HD JD PDD GM F TM "
                            "ABNB ARCO DESP LVS RACE BKNG LOW TGT",
    "Consumo básico": "ADGO KO PEP WMT PG COST MO PM KMB BRFS MDLZ CL",
    "Financiero": "XP JPM BAC C WFC GS MS V MA PYPL AXP BRKB HSBC ITUB BBD NU SCHW BLK SAN BCS",
    "Salud": "RDOR3 JNJ PFE MRK ABBV LLY UNH AMGN GILD BMY NVO AZN MRNA ABT TMO",
    "Energía": "VST CEG FSLR GPRK PETR3 ENPH XOM CVX SHEL BP PBR OXY SLB HAL COP VIST E",
    "Materiales y minería": "B NG LAC MP SID VALE RIO BHP GOLD NEM FCX SCCO HMY AUY PAAS",
    "Industria": "GEV RKLB SATL BA CAT GE MMM HON LMT UPS DE RTX",
    "Cripto": "HUT RIOT IREN MARA MSTR COIN IBIT ETHA",
    "ETFs e índices": "TQQQ IVV SMH CIBR RSP XLU XLP XLC SPXL ACWI VIG VXX EWY SPY QQQ DIA IWM EEM EWZ GLD SLV XLE "
                      "XLF ARKK EFA FXI VEA VWO XLK XLV URA",
}


def _mapa_sectores(d: dict) -> dict:
    out = {}
    for sector, tickers in d.items():
        for t in tickers.split():
            out.setdefault(t, sector)
    return out


SECTOR_AR = _mapa_sectores(SECTORES_AR)
SECTOR_EEUU = _mapa_sectores(SECTORES_EEUU)
with open(os.path.join(os.path.dirname(__file__), "datos", "sp500.json"), encoding="utf-8") as _f:
    SP500 = [tuple(x) for x in json.load(_f)]          # (símbolo, nombre, sector)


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


# ------------------------------------------------------------------ cierres diarios (Yahoo Finance)

def _cierres(simbolos: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Cierres y volúmenes diarios del último año (+ margen) para muchos símbolos en una sola descarga."""
    import yfinance as yf
    df = yf.download(simbolos, period="400d", interval="1d", auto_adjust=True, progress=False, threads=True,
                     group_by="column")
    if df is None or df.empty:
        return pd.DataFrame(), pd.DataFrame()
    cierre, volumen = df["Close"], df["Volume"]
    if isinstance(cierre, pd.Series):                       # un solo símbolo
        cierre, volumen = cierre.to_frame(simbolos[0]), volumen.to_frame(simbolos[0])
    cierre.index = pd.to_datetime(cierre.index).tz_localize(None)
    volumen.index = cierre.index
    return cierre.sort_index(), volumen.sort_index()


_DESCARGAS: dict = {}
_LOCK_DESCARGA = threading.Lock()


def _cierres_cache(simbolos: list[str], ttl: float = 1800) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Una sola descarga por lista de símbolos cada 30 minutos: los seis períodos salen de la misma."""
    clave = tuple(sorted(simbolos))
    with _LOCK_DESCARGA:                      # dos períodos pedidos a la vez no descargan dos veces
        previo = _DESCARGAS.get(clave)
        if previo and time.time() - previo[0] < ttl:
            return previo[1]
        datos = _cierres(list(clave))
        if not datos[0].empty:
            _DESCARGAS[clave] = (time.time(), datos)
            for vieja in sorted(_DESCARGAS, key=lambda k: _DESCARGAS[k][0])[:-6]:
                del _DESCARGAS[vieja]           # a lo sumo 6 descargas en memoria a la vez
        return datos


def _variacion(serie: pd.Series, periodo: str, hoy: dt.date) -> float | None:
    s = serie.dropna()
    s = s[s > 0]
    if len(s) < 2:
        return None
    if periodo == "YTD":
        previo = s[s.index < pd.Timestamp(hoy.year, 1, 1)]
        if previo.empty:
            return None
        base = float(previo.iloc[-1])
    else:
        n = PERIODOS[periodo]
        if len(s) <= n:
            return None
        base = float(s.iloc[-1 - n])
    return round((float(s.iloc[-1]) / base - 1) * 100, 2)


def _con_periodo(filas: list, periodo: str, sufijo: str) -> list:
    """Recalcula la variación de las filas de BYMA para un período distinto de 1D (cierres de Yahoo, ticker.BA)."""
    simbolos = [f["ticker"] + sufijo for f in filas]
    cierre, _ = _cierres_cache(simbolos)
    hoy, out = dt.date.today(), []
    for f in filas:
        col = f["ticker"] + sufijo
        if col not in cierre:
            continue
        v = _variacion(cierre[col], periodo, hoy)
        if v is not None:
            out.append({**f, "pct": v})
    return out


def _lista(universo: str) -> list:
    """(símbolo, símbolo en Yahoo, nombre, sector) de cada componente del índice."""
    from .datos import indices_mundo as I
    sp = {s: (n, sec) for s, n, sec in SP500}
    if universo == "sp500":
        return [(s, s.replace(".", "-"), n, sec) for s, n, sec in SP500]          # BRK.B -> BRK-B en Yahoo
    if universo in ("ndx", "dow"):
        out = []
        for s in (I.NDX if universo == "ndx" else I.DOW):
            n, sec = I.NDX_FUERA_SP500.get(s) or sp.get(s) or (s, "Otros")
            out.append((s, s, n, sec))
        return out
    return {"brasil": I.BRASIL, "europa": I.EUROPA, "japon": I.JAPON, "cripto": I.CRIPTO, "etfs": I.ETFS}[universo]


MONEDAS = {"sp500": "USD", "ndx": "USD", "dow": "USD", "cripto": "USD", "etfs": "USD", "brasil": "BRL", "europa": "EUR",
           "japon": "JPY"}


def _indice(universo: str, periodo: str) -> list:
    lista = _lista(universo)
    cierre, volumen = _cierres_cache([y for _, y, _, _ in lista])
    hoy, out = dt.date.today(), []
    for s, col, nombre, sector in lista:
        if col not in cierre:
            continue
        v = _variacion(cierre[col], periodo, hoy)
        c = cierre[col].dropna()
        if v is None or c.empty or abs(v) > 300:
            continue
        # en cripto Yahoo ya informa el volumen en dólares; en el resto es cantidad de acciones
        diario = volumen[col] if universo == "cripto" else cierre[col] * volumen[col]
        monto = float(diario.dropna().tail(20).mean() or 0)
        if monto <= 0:
            continue
        out.append({"ticker": s, "yahoo": col, "nombre": nombre, "sector": sector, "pct": v,
                    "precio": round(float(c.iloc[-1]), 2), "monto": round(monto)})
    out.sort(key=lambda r: -r["monto"])
    return out


def calcular(universo: str, periodo: str) -> dict:
    if universo == "bonos":
        from . import bonos
        filas = bonos.filas_mapa()
        if periodo != "1D":
            filas = _con_periodo(filas, periodo, ".BA")
        return {"universo": universo, "periodo": periodo, "filas": filas, "resumen": _resumen(filas), "moneda": "ARS",
                "tamano": "monto operado hoy, en pesos",
                "fuente": "data912 (paneles de bonos y letras de BYMA, con demora)" if periodo == "1D" else
                "Yahoo Finance (cierres diarios de BYMA, con demora)",
                "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M")}
    if universo not in ("acciones", "cedears"):
        filas = _indice(universo, periodo)
        c = _cierres_cache([y for _, y, _, _ in _lista(universo)])[0].dropna(how="all")
        ultimo = c.index[-1].date().isoformat() if len(c) else None      # de qué día es el dato: un feriado repite el anterior
        moneda, fuente = MONEDAS[universo], "Yahoo Finance (cierres diarios, con demora)"
        tam = "promedio de monto operado de los últimos 20 días, en " + \
            {"USD": "dólares", "BRL": "reales", "EUR": "euros", "JPY": "yenes"}[moneda]
    else:
        ultimo = None
        panel = mercado_ar._live("arg_stocks" if universo == "acciones" else "arg_cedears")
        filas = _filas(panel, MAX_ACCIONES if universo == "acciones" else MAX_CEDEARS,
                       SECTOR_AR if universo == "acciones" else SECTOR_EEUU)
        if periodo != "1D":
            filas = _con_periodo(filas, periodo, ".BA")
        moneda = "ARS"
        fuente = "data912 (paneles de BYMA, con demora)" if periodo == "1D" else \
            "Yahoo Finance (cierres diarios de BYMA, con demora)"
        tam = "monto operado hoy, en pesos"
    return {"universo": universo, "periodo": periodo, "filas": filas, "resumen": _resumen(filas), "moneda": moneda,
            "tamano": tam, "fuente": fuente, "ultimo": ultimo, "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M")}


# ------------------------------------------------------------------ caché y cálculo en segundo plano

_CACHE: dict = {}
_EN_CURSO: set = set()
_LOCK = threading.Lock()


_ERRORES: dict = {}


def _trabajo(clave, funcion):
    try:
        datos = funcion()
        if datos and datos.get("filas", True):
            _CACHE[clave] = (time.time(), datos)
            _ERRORES.pop(clave, None)
        else:
            _ERRORES[clave] = "no hubo datos"
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _ERRORES[clave] = f"{type(e).__name__}: {str(e)[:150]}"
    finally:
        with _LOCK:
            _EN_CURSO.discard(clave)


def en_segundo_plano(clave: tuple, funcion, ttl: float, esperar: float = 8.0) -> dict | None:
    """Devuelve el resultado de la caché si está fresco. Si hay que calcularlo, lo hace en segundo plano y espera
    unos segundos; si no termina, devuelve None (la página vuelve a preguntar en unos segundos)."""
    previo = _CACHE.get(clave)
    if previo and time.time() - previo[0] < ttl:
        return previo[1]
    with _LOCK:
        if clave not in _EN_CURSO:
            _EN_CURSO.add(clave)
            threading.Thread(target=_trabajo, args=(clave, funcion), daemon=True).start()
    fin = time.time() + esperar
    while time.time() < fin:
        with _LOCK:
            listo = clave not in _EN_CURSO
        if listo:
            break
        time.sleep(0.25)
    nuevo = _CACHE.get(clave)
    return nuevo[1] if nuevo else None


def obtener(universo: str, periodo: str, esperar: float = 8.0) -> dict | None:
    ttl = TTL["1D"] if periodo == "1D" else TTL["otro"]
    return en_segundo_plano((universo, periodo), lambda: calcular(universo, periodo), ttl, esperar)


def ultimo_error(*clave) -> str | None:
    return _ERRORES.get(tuple(clave))


def calculando(*clave) -> bool:
    with _LOCK:
        return tuple(clave) in _EN_CURSO
