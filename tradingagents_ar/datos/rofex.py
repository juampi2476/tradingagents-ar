"""Futuros de A3 Mercados (ex MATba-Rofex).

Los precios salen de los cierres oficiales que el propio mercado publica gratis y sin clave (Centro de Estadísticas de Mercado).
Antes dependía de una cuenta de Primary/reMarkets: sin credenciales la página no tenía ningún futuro y le echaba la culpa al ticker.
La cuenta DEMO de reMarkets además tiene precios de práctica, no los reales: solo se usa Primary si está configurado en LIVE.

Tickers: "DLR/ENE27" (dólar futuro enero 2027), "GGAL/FEB27", "SOJ.ROS/MAY27", "ORO/MAR27", etc.
"""
from __future__ import annotations

import calendar
import datetime as dt
import re

import pandas as pd

from ..config import CONFIG
from .cache import cacheado
from . import macro

MESES = {"ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6,
         "JUL": 7, "AGO": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DIC": 12}
_INICIADO = False


CEM = "https://apicem.matbarofex.com.ar/api/v2/closing-prices"
TASAS = ("CAUC", "TMR")       # futuros de tasa de interés: cotizan en % anual, no en plata


def primary() -> bool:
    return bool(CONFIG["rofex_usuario"] and CONFIG["rofex_password"] and str(CONFIG["rofex_entorno"]).upper() == "LIVE")


def en_dolares(ticker: str) -> bool:
    """Granos, oro y petróleo cotizan en dólares; los terminados en .P (granos en pesos), las acciones y el dólar, en pesos."""
    sub = ticker.split("/")[0].upper()
    return sub in ("ORO", "WTI", "AL30D") or bool(re.search(r"\.(ROS|MIN|CME|VISEC)$", sub))


def _normal(simbolo: str) -> str:
    """El mercado escribe DLR012027 lo que acá es DLR/ENE27; los granos ya vienen como SOJ.ROS/MAY27."""
    m = re.fullmatch(r"([A-Z0-9.]*?[A-Z][A-Z0-9.]*?)(0[1-9]|1[0-2])20(\d{2})", simbolo)
    return simbolo if "/" in simbolo or not m else f"{m[1]}/{[k for k, v in MESES.items() if v == int(m[2])][0]}{m[3]}"


def _pedir(desde: str, hasta: str, producto: str | None = None) -> list[dict]:
    import requests
    p = {"type": "FUT", "excludeEmptyVol": "false", "from": desde, "to": hasta, "page": 1, "pageSize": 20000, "sortDir": "ASC", "market": "ROFX"}
    r = requests.get(CEM, params={**p, "product": producto} if producto else p, timeout=25, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.json().get("data", [])


def productos(hasta: str) -> dict:
    """{subyacente: nombre del producto en la estadística}, leído de lo que se operó en los últimos días. El nombre no se adivina: si está
    mal escrito, el servicio no avisa y devuelve todo mezclado y cortado, con precios viejos."""
    fin = pd.Timestamp(hasta)

    def bajar():
        x = _pedir((fin - pd.Timedelta(days=10)).strftime("%Y-%m-%d"), fin.strftime("%Y-%m-%d"))
        return {_normal(str(q.get("symbol", ""))).split("/")[0]: q.get("product") for q in x if q.get("product")} or None
    return cacheado(f"cem|productos|{fin.date()}", bajar, ttl_horas=12) or {}


def _bajar(producto: str, desde: str, hasta: str) -> pd.DataFrame:
    nombre = productos(hasta).get(producto)
    if not nombre:
        return pd.DataFrame()
    # DIS es el precio disponible (contado) de los granos, no un futuro
    filas = [x for x in _pedir(desde, hasta, nombre) if x.get("settlement") and vencimiento(_normal(str(x.get("symbol", ""))))
             and _normal(str(x["symbol"])).split("/")[0] == producto]
    if not filas:
        return pd.DataFrame()
    d = pd.DataFrame(filas)
    out = pd.DataFrame({"contrato": d["symbol"].map(_normal), "fecha": pd.to_datetime(d["dateTime"].str[:10]), "Close": d["settlement"].astype(float)})
    for k in ("open", "high", "low"):      # sin operaciones vienen en cero: ese día vale el ajuste
        x = pd.to_numeric(d[k], errors="coerce")
        out[k.capitalize()] = x.where(x > 0, out["Close"])
    out["High"], out["Low"] = out[["High", "Close"]].max(axis=1), out[["Low", "Close"]].min(axis=1)
    out["Volume"], out["abierto"] = pd.to_numeric(d["volume"], errors="coerce").fillna(0), pd.to_numeric(d["openInterest"], errors="coerce").fillna(0)
    return out


def tabla(producto: str, hasta: str) -> pd.DataFrame:
    """Todos los contratos de un producto, un año y pico para atrás. Una sola bajada alcanza para el futuro y para la curva."""
    fin = pd.Timestamp(hasta)
    ini = (fin - pd.Timedelta(days=400)).strftime("%Y-%m-%d")

    def bajar():
        for _ in range(2):
            try:
                d = _bajar(producto, ini, fin.strftime("%Y-%m-%d"))
                return None if d.empty else d
            except Exception as e:  # noqa: BLE001
                error = e
        print(f"[rofex] no se pudieron leer los cierres de {producto}: {error}")
        return None
    d = cacheado(f"cem|{producto}|{fin.date()}", bajar, ttl_horas=2)
    return d if d is not None else pd.DataFrame(columns=["contrato", "fecha", "Open", "High", "Low", "Close", "Volume", "abierto"])


def contratos(producto: str, hasta: str) -> list[str]:
    """Los contratos que se operan hoy, por vencimiento."""
    d = tabla(producto, hasta)
    if d.empty:
        return []
    hoy = pd.Timestamp(hasta).date()
    ult = [c for c in d.loc[d["fecha"] == d["fecha"].max(), "contrato"].unique() if (vencimiento(c) or hoy) > hoy]
    return sorted(ult, key=lambda c: vencimiento(c))


def sin_precio(ticker: str, hasta: str) -> str:
    """Qué decirle a la persona cuando no hay precios de ese futuro."""
    sub, v = ticker.split("/")[0], vencimiento(ticker)
    if sub in TASAS:
        return f"{ticker} es un futuro de tasa de interés y todavía no lo analizamos. Probá con uno de dólar, acciones, granos, oro o petróleo."
    cs = contratos(sub, hasta)
    if v and v < pd.Timestamp(hasta).date():
        return f"El futuro {ticker} ya venció." + (f" Los que se operan hoy: {', '.join(cs[:8])}." if cs else "")
    if cs:
        return f"El futuro {ticker} no se opera hoy. Los que sí se operan: {', '.join(cs[:8])}."
    return f"El mercado de futuros (A3) no nos dio precios de {ticker}. Puede ser que no exista o que su servicio esté caído: probá en unos minutos."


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
        while d.weekday() >= 5 or (d.month, d.day) == (12, 31):      # el 31/12 no abren los bancos: vence el hábil anterior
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
    """Serie diaria hasta `hasta`. El cierre es el ajuste oficial del mercado."""
    v = vencimiento(ticker)
    if ticker.split("/")[0] in TASAS or (v and v < pd.Timestamp(hasta).date()):
        return pd.DataFrame()
    d = tabla(ticker.split("/")[0], hasta)
    d = d[d["contrato"] == ticker]
    if len(d) and (pd.Timestamp(hasta) - d["fecha"].max()).days > 10:      # un precio de hace semanas no es el precio de hoy
        return pd.DataFrame()
    if not d.empty:
        g = d.set_index("fecha")[["Open", "High", "Low", "Close", "Volume", "abierto"]].sort_index()
        return g[(g.index > pd.Timestamp(hasta) - pd.Timedelta(days=dias)) & (g.index <= pd.Timestamp(hasta))]
    if primary():
        try:
            return _historico_primary(ticker, hasta, dias)
        except Exception as e:  # noqa: BLE001
            print(f"[rofex] Primary no respondió: {e}")
    return pd.DataFrame()


def _historico_primary(ticker: str, hasta: str, dias: int) -> pd.DataFrame:
    """Serie diaria de Primary (cuenta real)."""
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


def curva(hasta: str, spot: float | None) -> list[dict]:
    """Los contratos de dólar que se operan, con lo que suponen: cuánto subiría el dólar hasta que vencen y a qué tasa anual."""
    hoy, out = pd.Timestamp(hasta).date(), []
    for tk in contratos("DLR", hasta) if spot else []:
        v, h = vencimiento(tk), historico(tk, hasta, 20)
        if h.empty or not v or v <= hoy:
            continue
        p = float(h["Close"].iloc[-1])
        out.append({"ticker": tk, "vencimiento": v.isoformat(), "precio": p, "devaluacion": (p / spot - 1) * 100, "tna": tasa_implicita(p, spot, v, hoy)})
    return out


def spot_mayorista(hasta: str) -> float | None:
    s = macro.dolar_historico("mayorista")
    return macro._ultimo(s, pd.Timestamp(hasta)) if s is not None else None


def reporte_futuro(inst, hasta: str) -> str:
    """Contexto específico de futuros: precio, tasa implícita y curva de dólar futuro."""
    hoy, m = pd.Timestamp(hasta).date(), "US$" if en_dolares(inst.ticker) else "$"
    out = [f"### Futuro {inst.ticker} (A3 Mercados, ex MATba-Rofex), en {'dólares' if m == 'US$' else 'pesos'}"]
    df, v = historico(inst.ticker, hasta), vencimiento(inst.ticker)
    p = None if df.empty else float(df["Close"].iloc[-1])
    if p:
        out.append(f"Último ajuste oficial ({df.index[-1]:%d/%m/%Y}): {m} {p:,.2f} | volumen {df['Volume'].iloc[-1]:,.0f} contratos"
                   + (f" | interés abierto {df['abierto'].iloc[-1]:,.0f} contratos" if "abierto" in df else ""))
    if v:
        # solo el dólar vence siempre el último día hábil; en granos, acciones y metales el día exacto lo fija el mercado
        cuando = f"Vence el {v:%d/%m/%Y}: faltan {(v - hoy).days} días." if inst.ticker.startswith("DLR/") else f"Vence en {v:%m/%Y} o poco antes (el día exacto lo fija el mercado)."
        out.append(cuando + " Después deja de existir: ningún plazo puede pasar de esa fecha.")
    spot = spot_mayorista(hasta)
    if inst.ticker.startswith("DLR/") and spot:
        out.append(f"Dólar mayorista de hoy: $ {spot:,.2f}. El contrato se liquida contra el dólar mayorista (A3500) del día en que vence.")
        if p and v and v > hoy:
            out.append(f"PUNTO DE EQUILIBRIO: quien compra (LARGO) gana solo si el mayorista termina por ENCIMA de $ {p:,.2f}, o sea si sube más de {(p / spot - 1) * 100:.2f}% en "
                       f"{(v - hoy).days} días; quien vende (CORTO) gana si termina por DEBAJO. Que el dólar suba un poco no alcanza para que gane el comprador.")
        try:
            from .. import mercado_ar
            t = mercado_ar.tasas_hoy()
            tna = tasa_implicita(p, spot, v, hoy) if p and v else None
            if tna is not None and t.get("caucion_tna"):
                out.append(f"Tasa implícita del contrato {tna:.1f}% anual contra caución {t['caucion_tna'] * 100:.1f}%"
                           + (f" y plazo fijo {t['pf_tna'] * 100:.1f}%" if t.get("pf_tna") else "") + " (TNA). Más alta que las tasas en pesos: cubrirse es caro; más baja: es barato.")
        except Exception:  # noqa: BLE001
            pass
        filas = [f"  {c['ticker']}: {c['precio']:,.2f} | devaluación implícita {c['devaluacion']:+.2f}% | TNA implícita {c['tna']:.1f}%" for c in curva(hasta, spot)]
        if filas:
            out.append("Curva de dólar futuro:\n" + "\n".join(filas))
        out.append("El precio del futuro baja solo, día a día, hacia el mayorista a medida que se acerca el vencimiento (si el dólar no se mueve): "
                   "esa baja no es una señal técnica.")
        out.append(f"Tamaño del contrato: USD {CONFIG['tamano_contrato_dlr']:,}.")
    out.append("Los futuros exigen una garantía y ajustan todos los días: las pérdidas se debitan en el día y pueden superar la garantía.")
    return "\n".join(out) + "\n"


def listar_instrumentos(filtro: str = "DLR"):
    if not (CONFIG["rofex_usuario"] and CONFIG["rofex_password"]):
        print("Sin credenciales de reMarkets/Primary.")
        return []
    _init()
    import pyRofex
    r = pyRofex.get_all_instruments()
    sims = [i["instrumentId"]["symbol"] for i in r.get("instruments", [])]
    return sorted(s for s in sims if filtro.upper() in s.upper())
