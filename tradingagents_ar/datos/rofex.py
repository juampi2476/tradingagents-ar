"""MATba-Rofex (A3 Mercados) vía Primary API con la librería oficial pyRofex.

Necesita credenciales. Para practicar sin plata, creá una cuenta demo gratis en
reMarkets (https://remarkets.primary.ventures) y poné usuario/clave/cuenta en
las variables de entorno ROFEX_USUARIO, ROFEX_PASSWORD, ROFEX_CUENTA.

Tickers: "DLR/ENE27" (dólar futuro enero 2027), "GGAL/FEB27", "YPFD/FEB27",
"SOJ.ROS/MAY27", etc. Revisá el nombre exacto con `listar_instrumentos()`.
"""
from __future__ import annotations

import calendar
import datetime as dt

import pandas as pd

from ..config import CONFIG
from .cache import cacheado
from . import macro

MESES = {"ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6,
         "JUL": 7, "AGO": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DIC": 12}
_INICIADO = False


def disponible() -> bool:
    return bool(CONFIG["rofex_usuario"] and CONFIG["rofex_password"])


def _init():
    global _INICIADO
    if _INICIADO:
        return
    import pyRofex
    entorno = getattr(pyRofex.Environment, CONFIG["rofex_entorno"])
    pyRofex.initialize(user=CONFIG["rofex_usuario"], password=CONFIG["rofex_password"],
                       account=CONFIG["rofex_cuenta"], environment=entorno)
    _INICIADO = True


def vencimiento(ticker: str) -> dt.date | None:
    """Último día hábil del mes del contrato (aprox.; los DLR vencen el último hábil)."""
    try:
        mes, anio = ticker.split("/")[1][:3], int("20" + ticker.split("/")[1][3:5])
        d = dt.date(anio, MESES[mes], calendar.monthrange(anio, MESES[mes])[1])
        while d.weekday() >= 5:
            d -= dt.timedelta(days=1)
        return d
    except Exception:  # noqa: BLE001
        return None


def ticker_dlr(fecha: dt.date, meses_adelante: int) -> str:
    inv = {v: k for k, v in MESES.items()}
    m = fecha.month - 1 + meses_adelante
    anio, mes = fecha.year + m // 12, m % 12 + 1
    return f"DLR/{inv[mes]}{str(anio)[2:]}"


def historico(ticker: str, hasta: str, dias: int = 120) -> pd.DataFrame:
    """Serie diaria (último precio operado, volumen) hasta `hasta`."""
    if not disponible():
        return pd.DataFrame()
    _init()
    import pyRofex
    fin = pd.Timestamp(hasta)
    ini = fin - pd.Timedelta(days=dias)

    def bajar():
        r = pyRofex.get_trade_history(ticker=ticker, start_date=ini.strftime("%Y-%m-%d"),
                                      end_date=fin.strftime("%Y-%m-%d"))
        trades = r.get("trades", []) if isinstance(r, dict) else []
        if not trades:
            return pd.DataFrame()
        df = pd.DataFrame(trades)
        df["datetime"] = pd.to_datetime(df["datetime"])
        df["fecha"] = df["datetime"].dt.normalize()
        g = df.sort_values("datetime").groupby("fecha")
        return pd.DataFrame({"Open": g["price"].first(), "High": g["price"].max(),
                             "Low": g["price"].min(), "Close": g["price"].last(),
                             "Volume": g["size"].sum()})

    df = cacheado(f"rofex|{ticker}|{ini.date()}|{fin.date()}", bajar, ttl_horas=6)
    return df if df is not None else pd.DataFrame()


def tasa_implicita(precio_futuro: float, spot: float, venc: dt.date, hoy: dt.date) -> float | None:
    dias = (venc - hoy).days
    if dias <= 0 or not spot:
        return None
    return (precio_futuro / spot - 1) * 365 / dias * 100  # TNA %


def reporte_futuro(inst, hasta: str) -> str:
    """Contexto específico de futuros: precio, tasa implícita y curva de dólar futuro."""
    if not disponible():
        return ("### MATba-Rofex\nSin credenciales de Primary/reMarkets: no hay datos de futuros. "
                "Configurá ROFEX_USUARIO / ROFEX_PASSWORD / ROFEX_CUENTA.\n")
    hoy = pd.Timestamp(hasta).date()
    out = [f"### Futuro {inst.ticker} (MATba-Rofex)"]
    df = historico(inst.ticker, hasta)
    if not df.empty:
        out.append(f"Último ajuste/operado {df['Close'].iloc[-1]:,.2f} | volumen última rueda "
                   f"{df['Volume'].iloc[-1]:,.0f} contratos")
    mayorista = macro.dolar_historico("mayorista")
    spot = None
    if mayorista is not None and not mayorista.empty:
        s = mayorista[mayorista.index <= pd.Timestamp(hasta)]
        spot = float(s.iloc[-1]) if not s.empty else None
    if inst.ticker.startswith("DLR") and spot:
        out.append(f"Spot mayorista (aprox. A3500): {spot:,.2f}")
        filas = []
        for k in range(0, 7):
            tk = ticker_dlr(hoy, k)
            h = historico(tk, hasta, 20)
            v = vencimiento(tk)
            if h.empty or not v or v <= hoy:
                continue
            p = float(h["Close"].iloc[-1])
            tna = tasa_implicita(p, spot, v, hoy)
            filas.append(f"  {tk}: {p:,.2f} | devaluación implícita {(p / spot - 1) * 100:+.2f}% | TNA implícita {tna:.1f}%")
        if filas:
            out.append("Curva de dólar futuro:\n" + "\n".join(filas))
        out.append("Interpretación: TNA implícita del DLR por encima de la tasa en pesos = el mercado "
                   "se cubre contra devaluación (comprar futuro es caro); por debajo = carry trade atractivo.")
    out.append(f"Tamaño contrato DLR: USD {CONFIG['tamano_contrato_dlr']:,}. Los futuros exigen margen "
               "de garantía y ajustan diariamente (pérdidas se debitan todos los días).")
    return "\n".join(out) + "\n"


def listar_instrumentos(filtro: str = "DLR"):
    if not disponible():
        print("Sin credenciales de reMarkets/Primary.")
        return []
    _init()
    import pyRofex
    r = pyRofex.get_all_instruments()
    sims = [i["instrumentId"]["symbol"] for i in r.get("instruments", [])]
    return sorted(s for s in sims if filtro.upper() in s.upper())
