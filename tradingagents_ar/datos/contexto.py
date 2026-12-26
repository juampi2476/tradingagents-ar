"""Contexto que los agentes usan además del precio y los balances: el mundo (tasas, dólar, bolsas), el sector, las
expectativas del REM y la película larga (años) del activo. Todo con fuentes que la página ya usa.

Cada función devuelve texto y nunca rompe el análisis: si una fuente falla, dice qué dato falta."""
from __future__ import annotations

import pandas as pd

from . import mercado

MUNDO = [("^GSPC", "S&P 500", "pct"), ("^IXIC", "Nasdaq", "pct"), ("^VIX", "VIX (miedo en Wall Street)", "nivel"),
         ("^TNX", "Tasa de EE.UU. a 10 años (%)", "nivel"), ("DX-Y.NYB", "Dólar contra monedas fuertes (DXY)", "pct"),
         ("BZ=F", "Petróleo Brent (US$)", "pct"), ("GC=F", "Oro (US$)", "pct")]

ETF_SECTOR = {"Tecnología": "XLK", "Comunicaciones": "XLC", "Consumo discrecional": "XLY", "Consumo básico": "XLP",
              "Financiero": "XLF", "Salud": "XLV", "Energía": "XLE", "Industria": "XLI", "Materiales": "XLB",
              "Materiales y minería": "XLB", "Inmobiliario": "XLRE", "Servicios públicos": "XLU"}


def _ret(s: pd.Series, n: int):
    return (s.iloc[-1] / s.iloc[-1 - n] - 1) * 100 if len(s) > n else None


def _t(x, nd=1):
    return "s/d" if x is None or pd.isna(x) else f"{x:+.{nd}f}%"


def _cierre(tk: str, hasta: str, dias: int = 400) -> pd.Series:
    try:
        df = mercado.precios_usd(tk, hasta, dias)
        return df["Close"].dropna() if not df.empty else pd.Series(dtype=float)
    except Exception:  # noqa: BLE001
        return pd.Series(dtype=float)


def mundo(hasta: str) -> str:
    lineas = []
    for tk, nombre, modo in MUNDO:
        s = _cierre(tk, hasta)
        if len(s) < 25:
            continue
        if modo == "pct":
            lineas.append(f"- {nombre}: {s.iloc[-1]:,.2f} (20 ruedas {_t(_ret(s, 20))}, 60 ruedas {_t(_ret(s, 60))})")
        else:
            lineas.append(f"- {nombre}: {s.iloc[-1]:.2f} (hace 20 ruedas: {s.iloc[-21]:.2f})")
    return "### Mercados del mundo\n" + ("\n".join(lineas) or "- No se pudieron bajar.") + "\n"


def expectativas_rem(hasta: str) -> str:
    """REM del BCRA. Solo si se analiza hoy: en un backtest sería mirar el futuro."""
    if abs((pd.Timestamp.today().normalize() - pd.Timestamp(hasta)).days) > 7:
        return ""
    try:
        from .. import renta_fija
        r = renta_fija.rem_actual() or {}
    except Exception:  # noqa: BLE001
        r = {}
    partes = []
    if r.get("inflacion"):
        partes.append(f"inflación a 12 meses {r['inflacion'] * 100:.1f}%")
    if r.get("tc"):
        partes.append(f"dólar mayorista a 12 meses ${r['tc']:,.0f}")
    if not partes:
        return "### Expectativas (REM del BCRA)\n- No disponible hoy.\n"
    viejo = " (OJO: relevamiento viejo)" if r.get("desactualizado") else ""
    return f"### Expectativas (REM del BCRA, relevamiento {r.get('informe', 's/d')}){viejo}\n- Mediana: {'; '.join(partes)}.\n"


_SP: dict = {}


def _sp500() -> dict:
    """{símbolo de Yahoo: sector} del S&P 500."""
    if not _SP:
        import json
        import os
        with open(os.path.join(os.path.dirname(__file__), "sp500.json"), encoding="utf-8") as f:
            _SP.update({s.replace(".", "-"): sec for s, _, sec in json.load(f)})
    return _SP


def proximo_balance(simbolo: str | None, hasta: str) -> str:
    """Fecha estimada del próximo balance (calendario de Nasdaq que ya usa la página)."""
    if not simbolo or simbolo.endswith("-USD"):
        return ""
    try:
        from .balances_nasdaq import balances
        f, hora = balances().get(simbolo, (None, None))
    except Exception:  # noqa: BLE001
        return ""
    if not f or f < hasta:
        return ""
    dias = (pd.Timestamp(f) - pd.Timestamp(hasta)).days
    return (f"### Próximo evento\n- Presenta balance alrededor del {pd.Timestamp(f):%d/%m/%Y} (en {dias} días{', ' + hora if hora else ''}): "
            "ese día el precio puede saltar y pasar de largo un stop.\n")


def sector_de(simbolo: str) -> str | None:
    from ..mapa_calor import SECTOR_EEUU
    return _sp500().get(simbolo) or SECTOR_EEUU.get(simbolo.replace("-", ""))


def contra_sector(simbolo: str | None, hasta: str) -> str:
    """Rendimiento del papel contra el ETF de su sector y el S&P 500, en dólares y en las mismas ruedas."""
    if not simbolo:
        return ""
    sec = sector_de(simbolo)
    etf = ETF_SECTOR.get(sec or "")
    s = _cierre(simbolo, hasta)
    if len(s) < 70:
        return ""
    filas = [(simbolo, s)] + [(n, _cierre(t, hasta)) for n, t in
                              ([(f"Sector {sec} ({etf})", etf)] if etf else []) + [("S&P 500 (SPY)", "SPY")]]
    txt = [f"### Contra su sector (en dólares){'' if etf else ': no hay un ETF de sector para comparar'}"]
    for n, x in filas:
        if len(x) > 60:
            txt.append(f"- {n}: 20 ruedas {_t(_ret(x, 20))}, 60 ruedas {_t(_ret(x, 60))}, 1 año {_t(_ret(x, 250))}")
    return "\n".join(txt) + "\n"


def largo_plazo(simbolo: str | None, hasta: str, nombre: str = "") -> str:
    """La película larga: rendimiento de años, distancia al máximo y a la media de 200 semanas."""
    if not simbolo:
        return ""
    s = _cierre(simbolo, hasta, 365 * 6)
    if len(s) < 300:
        return f"### Largo plazo ({simbolo})\n- Menos de un año y medio de historia: no alcanza para una lectura de largo plazo.\n"
    sem = s.resample("W-FRI").last().dropna()
    por_anio = 365.25 / max((s.index[-1] - s.index[0]).days / len(s), .5)      # cripto cotiza todos los días
    ret = [f"{a} año{'s' if a > 1 else ''} {_t(_ret(s, int(por_anio * a)))}" for a in (1, 3, 5) if len(s) > por_anio * a]
    txt = [f"### Largo plazo ({nombre or simbolo}, en dólares)", f"- Rendimiento: {', '.join(ret)}",
           f"- Máximo del período {s.max():,.2f} ({s.idxmax().date()}): hoy está {(s.iloc[-1] / s.max() - 1) * 100:+.1f}%"]
    if len(sem) >= 200:
        m = sem.tail(200).mean()
        txt.append(f"- Media de 200 semanas {m:,.2f}: hoy {(s.iloc[-1] / m - 1) * 100:+.1f}% contra esa media")
    caida = (s / s.cummax() - 1).min() * 100
    txt.append(f"- Peor caída del período desde un máximo: {caida:.1f}%")
    return "\n".join(txt) + "\n"


def serie_de_fondo(inst) -> tuple[str | None, str]:
    """Qué serie larga representa al activo: bitcoin para IBIT, el papel de Nueva York para un CEDEAR, etc."""
    from ..expectativas import META
    sim = inst.yahoo_externo or (inst.ticker if inst.es_exterior else None)
    base = (sim or "").replace("-USD", "")
    if base in META:
        return META[base][1], META[base][0]
    if sim:
        return sim, inst.nombre_busqueda
    return None, ""


RUEDAS_MES, LARGO_PCT = 20, 10.0


def vara(cierres: pd.Series | None, larga: pd.Series | None = None) -> dict:
    """Qué cuenta como subir o bajar en un mes para ESTE activo (0,43 desvíos: reparte más o menos en tercios) y cuántas veces
    pasó cada cosa en su historia. Así una probabilidad significa algo y después se puede controlar."""
    c = cierres.dropna() if cierres is not None else pd.Series(dtype=float)
    if len(c) < 30:
        return {"umbral": 3.0, "historia": None}
    def umbral(s):
        return 0.43 * s.pct_change().rolling(60, min_periods=20).std() * RUEDAS_MES ** 0.5
    u = float(umbral(c).iloc[-1])
    out = {"umbral": round(max(u * 100, 0.5), 1), "historia": None}
    l = larga.dropna() if larga is not None else pd.Series(dtype=float)
    if len(l) >= 500:
        r, uu = l.shift(-RUEDAS_MES) / l - 1, umbral(l)
        ok = r.notna() & uu.notna()
        out["historia"] = {"sube": round(float((r[ok] > uu[ok]).mean()), 2), "baja": round(float((r[ok] < -uu[ok]).mean()), 2)}
        out["historia"]["lateral"] = round(1 - out["historia"]["sube"] - out["historia"]["baja"], 2)
    return out


def texto_vara(v: dict) -> str:
    u, h = f"{v['umbral']:.1f}".replace(".", ","), v.get("historia")
    t = (f"## Qué cuenta como subir o bajar\n- Próximo mes (20 ruedas): SUBE si gana más de {u}%, BAJA si pierde más de {u}%, LATERAL en el "
         f"medio.\n- Próximos 12 meses: SUBE si gana más de {LARGO_PCT:.0f}%, BAJA si pierde más de {LARGO_PCT:.0f}%, LATERAL en el medio.\n")
    if h:
        t += (f"- En sus últimos años, en un mes cualquiera subió más que eso el {h['sube'] * 100:.0f}% de las veces, quedó parecido el "
              f"{h['lateral'] * 100:.0f}% y bajó más que eso el {h['baja'] * 100:.0f}%. Es el punto de partida, no el pronóstico.\n")
    return t


# ------------------------------------------------------------------ los mismos datos, en números, para el puntaje

def clase_de(inst) -> str:
    """argentina | cripto | oro | etf | empresa: qué contexto le importa a este activo."""
    from . import fundamentales
    sim = serie_de_fondo(inst)[0] or ""
    if sim.endswith("-USD"):
        return "cripto"
    if (inst.yahoo_externo or inst.ticker) in ("GLD", "IAU", "SLV") or sim in ("GC=F", "SI=F"):
        return "oro"
    if inst.tipo == "local":
        return "argentina"
    # Los ETF conocidos no dependen de que la fuente de perfiles esté disponible.
    from ..expectativas import META
    meta = META.get(inst.yahoo_externo or inst.ticker)
    if meta and meta[2] in ("índice", "sector", "apalancado"):
        return "etf"
    try:
        return "etf" if fundamentales.perfil(inst).get("etf") else "empresa"
    except Exception:  # noqa: BLE001
        return "empresa"


def numeros(inst, hasta: str) -> dict:
    """VIX, S&P 500, tasa, dólar, sector y riesgo país en números. Lo que no se pudo bajar no aparece."""
    import numpy as np
    clase = clase_de(inst)
    out: dict = {"clase": clase}
    v = _cierre("^VIX", hasta)
    if len(v):
        out["vix"] = float(v.iloc[-1])
    s = _cierre("^GSPC", hasta)
    if len(s) > 210:
        dist = s.iloc[-1] / s.tail(200).mean() - 1
        sd = float(np.log(s).diff().ewm(span=60).std().iloc[-1])
        if np.isfinite(sd) and sd > 1e-10:
            out["spy"] = {"dist": float(dist * 100), "z": float(dist / (sd * 200 ** .5))}
    t = _cierre("^TNX", hasta)
    if len(t) > 21:
        out["tasa"] = {"nivel": float(t.iloc[-1]), "cambio": float(t.iloc[-1] - t.iloc[-22])}
    if clase in ("oro", "cripto"):
        x = _cierre("DX-Y.NYB", hasta)
        if len(x) > 63:
            out["dxy"] = float(_ret(x, 63))
    if clase in ("empresa", "argentina"):
        sim = serie_de_fondo(inst)[0]
        etf = ETF_SECTOR.get(sector_de(sim) or "") if sim and clase == "empresa" else None
        a = _cierre(sim, hasta) if sim else pd.Series(dtype=float)
        b = _cierre(etf or "SPY", hasta)
        j = pd.concat([a, b], axis=1, keys=["a", "b"], sort=True).dropna() if len(a) and len(b) else pd.DataFrame()
        if clase == "empresa" and len(j) > 70:
            r = np.log(j).diff()
            sd = float((r["a"] - r["b"]).ewm(span=60).std().iloc[-1]) * 63 ** .5 * 100
            out["sector"] = {"nombre": f"su sector ({etf})" if etf else "la bolsa de EE.UU.", "dif": float(_ret(j["a"], 63) - _ret(j["b"], 63)),
                             "escala": max(sd, 3.0)}
    if clase == "argentina":
        try:
            from . import macro
            rp, h = macro.riesgo_pais(), pd.Timestamp(hasta)
            hoy, antes = macro._ultimo(rp, h), macro._ultimo(rp, h, 30)
            if hoy and antes:
                out["riesgo_pais"] = {"nivel": hoy, "cambio": (hoy / antes - 1) * 100}
        except Exception:  # noqa: BLE001
            pass
    return out


def balance_en_dias(simbolo: str | None, hasta: str) -> tuple[int, str] | None:
    """(días que faltan, fecha) del próximo balance, si se conoce."""
    if not simbolo or simbolo.endswith("-USD"):
        return None
    try:
        from .balances_nasdaq import balances
        f, _ = balances().get(simbolo, (None, None))
    except Exception:  # noqa: BLE001
        return None
    return ((pd.Timestamp(f) - pd.Timestamp(hasta)).days, f"{pd.Timestamp(f):%d/%m/%Y}") if f and f >= hasta else None
