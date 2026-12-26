"""Contexto que los agentes usan además del precio y los balances: el mundo (tasas, dólar, bolsas), el sector, las
expectativas del REM y la película larga (años) del activo. Todo con fuentes que la página ya usa.

Cada función devuelve texto y nunca rompe el análisis: si una fuente falla, dice qué dato falta."""
from __future__ import annotations

import pandas as pd

from . import mercado
from .tiempo import es_hoy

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


REGION = {".SA": [("^BVSP", "Bolsa de Brasil (Bovespa)", "pct"), ("BRL=X", "Reales por dólar", "pct")],
          "EUR": [("^STOXX50E", "Bolsa europea (Euro Stoxx 50)", "pct"), ("EURUSD=X", "Dólares por euro", "pct")],
          ".T": [("^N225", "Bolsa de Japón (Nikkei)", "pct"), ("JPY=X", "Yenes por dólar", "pct")],
          "LATAM": [("^BVSP", "Bolsa de Brasil (Bovespa)", "pct"), ("BRL=X", "Reales por dólar", "pct"), ("^MXX", "Bolsa de México (IPC)", "pct"),
                    ("MXN=X", "Pesos mexicanos por dólar", "pct")]}
MERCADOS_DE = {"MELI": "LATAM", "NU": "LATAM", "XP": ".SA", "ITUB": ".SA", "BBD": ".SA", "PBR": ".SA", "VALE": ".SA", "EWZ": ".SA", "ABEV": ".SA"}


def mercados_del_activo(inst, hasta: str) -> str:
    """Las bolsas y monedas de los países donde trabaja la empresa, si no es EE.UU."""
    sim = (inst.yahoo_externo or inst.ticker or "").upper()
    suf = "." + sim.rsplit(".", 1)[1] if "." in sim else ""
    k = MERCADOS_DE.get(sim) or (suf if suf in REGION else "EUR" if suf in (".DE", ".PA", ".AS", ".MI", ".MC", ".BR", ".HE", ".IR") else None)
    if not k:
        return ""
    L = []
    for tk, nombre, _ in REGION[k]:
        s = _cierre(tk, hasta)
        if len(s) > 60:
            L.append(f"- {nombre}: {s.iloc[-1]:,.2f} (20 ruedas {_t(_ret(s, 20))}, 60 ruedas {_t(_ret(s, 60))})")
    return "### Mercados donde trabaja la empresa\n" + ("\n".join(L) or "- No se pudieron bajar.") + "\n"


FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv?id="
BLS = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
NYFED = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/300.json"
_EEUU_FALLO: dict = {}


def _de_origen(serie: str) -> pd.Series:
    """La serie, del organismo que la publica: IPC y desempleo de la Oficina de Estadísticas Laborales (BLS), y el techo del
    rango de la tasa de la Reserva Federal de Nueva York."""
    import requests
    if serie == "DFEDTARU":
        r = requests.get(NYFED, timeout=8)
        r.raise_for_status()
        d = {x["effectiveDate"]: x.get("targetRateTo") for x in r.json()["refRates"]}
    else:
        n = pd.Timestamp.now().year
        r = requests.get(BLS + {"CPIAUCNS": "CUUR0000SA0", "UNRATE": "LNS14000000"}[serie],
                         params={"startyear": n - 3, "endyear": n}, timeout=8)
        r.raise_for_status()
        j = r.json()
        if j.get("status") != "REQUEST_SUCCEEDED":
            raise ValueError("BLS: " + str(j.get("message"))[:80])
        d = {f"{x['year']}-{x['period'][1:]}-01": x["value"] for x in j["Results"]["series"][0]["data"] if "M01" <= x["period"] <= "M12"}
    s = pd.Series(pd.to_numeric(pd.Series(list(d.values())), errors="coerce").values, index=pd.to_datetime(list(d)))
    return s.dropna().sort_index()


def _de_fred(serie: str) -> pd.Series:
    import io
    import requests
    r = requests.get(FRED + serie, timeout=8, headers={"User-Agent": "tradingagents-ar"})
    r.raise_for_status()
    d = pd.read_csv(io.StringIO(r.text))
    return pd.Series(pd.to_numeric(d.iloc[:, 1], errors="coerce").values, index=pd.to_datetime(d.iloc[:, 0])).dropna()


def _eeuu(serie: str) -> pd.Series:
    """Serie oficial de EE.UU. Si el organismo no responde se prueba FRED; si tampoco, no se insiste por una hora."""
    import time
    from .cache import cacheado
    vacia = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    if time.time() - _EEUU_FALLO.get(serie, 0) < 3600:
        return vacia

    def bajar():
        for de, f in (("origen", _de_origen), ("fred", _de_fred)):
            try:
                s = f(serie)
                if len(s):
                    return s
            except Exception as e:  # noqa: BLE001
                print(f"[contexto] {de} {serie}: {type(e).__name__}")
        _EEUU_FALLO[serie] = time.time()
        return None
    s = cacheado(f"eeuu2|{serie}", bajar, ttl_horas=12)
    return s if s is not None else vacia


def economia_eeuu(hasta: str) -> str:
    """Inflación, empleo y tasa de la Reserva Federal, solo con lo que ya estaba publicado en esa fecha. Se usan series que no se
    corrigen después (IPC sin ajuste estacional y tasa objetivo); el desempleo sí tiene revisiones chicas y se aclara."""
    t, L = pd.Timestamp(hasta), []
    ipc = _eeuu("CPIAUCNS")
    ipc = ipc[ipc.index + pd.offsets.MonthEnd(0) + pd.Timedelta(days=16) <= t]      # sale a mitad del mes siguiente
    if len(ipc) > 15 and (t - ipc.index[-1]).days < 120:
        def va(i):
            return (ipc.iloc[i] / ipc[ipc.index == ipc.index[i] - pd.DateOffset(years=1)].iloc[0] - 1) * 100
        try:
            hoy = f"- Inflación de EE.UU. ({ipc.index[-1]:%m/%Y}): {va(-1):.1f}% en 12 meses"
        except IndexError:
            hoy = ""
        try:
            j = ipc.index.get_loc(ipc.index[-1] - pd.DateOffset(months=3)) - len(ipc)
            hoy += f" (tres meses antes: {va(j):.1f}%)" if hoy else ""
        except (KeyError, IndexError):
            pass
        if hoy:
            L.append(hoy)
    fed = _eeuu("DFEDTARU")
    fed = fed[fed.index <= t]
    antes = fed[fed.index <= t - pd.DateOffset(months=3)]
    if len(antes) and (t - fed.index[-1]).days < 15:
        L.append(f"- Tasa de la Reserva Federal (techo del rango): {fed.iloc[-1]:.2f}% (hace tres meses: {antes.iloc[-1]:.2f}%)")
    des = _eeuu("UNRATE") if es_hoy(hasta) else pd.Series(dtype=float, index=pd.DatetimeIndex([]))      # se revisa todos los años: para atrás no es el que se conocía
    des = des[des.index + pd.offsets.MonthEnd(0) + pd.Timedelta(days=9) <= t]
    antes = des[des.index == des.index[-1] - pd.DateOffset(years=1)] if len(des) else des      # por fecha: hay meses que no se publicaron
    if len(des) and (t - des.index[-1]).days < 120:
        L.append(f"- Desempleo de EE.UU. ({des.index[-1]:%m/%Y}): {des.iloc[-1]:.1f}% (" + (f"un año antes: {antes.iloc[0]:.1f}%; " if len(antes) else "") + "puede revisarse)")
    return "### Economía de EE.UU. (datos oficiales)\n" + (
        "\n".join(L) if L else "- No disponible hoy: decilo si hace falta y no completes con lo que recuerdes.") + "\n"


def argentina_negocio(inst, hasta: str) -> str:
    """Para una empresa de afuera que trabaja en la Argentina: solo lo que le cambia el negocio. Sin CCL, MEP ni CEDEAR."""
    from . import ambito, macro
    ex = ambito.exposicion(inst)
    if not ex:
        return ""
    t, L = pd.Timestamp(hasta), []
    s = macro.riesgo_pais()
    hoy, antes = macro._ultimo(s, t), macro._ultimo(s, t, 30)
    if hoy:
        L.append(f"- Riesgo país: {hoy:,.0f} puntos" + (f" (hace 30 días: {antes:,.0f})" if antes else ""))
    inf = macro.inflacion_mensual()
    inf = inf[inf.index <= t - pd.Timedelta(days=16)].tail(3) if inf is not None else pd.Series(dtype=float)
    if len(inf):
        L.append("- Inflación mensual argentina: " + ", ".join(f"{i:%m/%Y} {v:.1f}%" for i, v in inf.items()))
    of = macro.dolar_historico("mayorista")
    hoy, antes = macro._ultimo(of, t), macro._ultimo(of, t, 30)
    if hoy:
        L.append(f"- Dólar mayorista (con el que pasa sus ventas a dólares): {hoy:,.0f}" + (f" ({(hoy / antes - 1) * 100:+.1f}% en 30 días)" if antes else ""))
    return (f"### La Argentina como negocio de la empresa (peso {'alto' if ex[0] == 'alta' else 'parcial'}: {ex[1]})\n" + ("\n".join(L) or "- Sin datos hoy.")
            + "\nSirve solo para juzgar esa parte del negocio" + ("." if ex[0] == "alta" else ", que es una entre varias: no la hagas el centro del análisis.") + "\n")


INDICE_DE = {"SPY": "^SP500TR", "VOO": "^SP500TR", "IVV": "^SP500TR", "QQQ": "^XNDX"}


def ficha_fondo(inst, hasta: str) -> str:
    """Qué tiene adentro un ETF, cuánto cobra y si sigue bien a su índice. Lo que no está publicado se dice."""
    from .cache import cacheado
    sim = (inst.yahoo_externo or inst.ticker or "").upper()
    L = []

    def bajar():
        import yfinance as yf
        f, out = yf.Ticker(sim).funds_data, {}
        try:
            h = f.top_holdings
            col = "Holding Percent"
            out["mayores"] = [(str(r.get("Name") or i), float(r[col])) for i, r in h.iterrows()][:10]
        except Exception:  # noqa: BLE001
            pass
        try:
            out["sectores"] = sorted(((k, float(v)) for k, v in (f.sector_weightings or {}).items() if v), key=lambda x: -x[1])[:5]
        except Exception:  # noqa: BLE001
            pass
        try:
            op = f.fund_operations
            v = float(op.loc["Annual Report Expense Ratio"].iloc[0])
            out["costo"] = v if v > 0 else None
        except Exception:  # noqa: BLE001
            pass
        return out if out.get("mayores") or out.get("costo") else None
    actual = es_hoy(hasta)       # la composición de hoy no se conocía ayer: para cualquier fecha pasada, se dice que falta
    try:
        d = (cacheado(f"fondo|{sim}", bajar, ttl_horas=48) or {}) if actual else {}
    except Exception:  # noqa: BLE001
        d = {}
    if d.get("mayores"):
        L.append("- Lo que más pesa: " + ", ".join(f"{n} {p * 100:.1f}%" for n, p in d["mayores"]))
        L.append(f"- Concentración: los {len(d['mayores'])} más grandes suman {sum(p for _, p in d['mayores']) * 100:.0f}% del fondo")
    if d.get("sectores"):
        L.append("- Sectores (nombres de Yahoo): " + ", ".join(f"{n} {p * 100:.0f}%" for n, p in d["sectores"]))
    if d.get("costo"):
        L.append(f"- Costo de administración: {d['costo'] * 100:.2f}% por año")
    ind = INDICE_DE.get(sim)
    if ind:
        L += _seguimiento_indice(sim, ind, hasta)
    falta = [n for n, k in (("la composición", "mayores"), ("el costo de administración", "costo")) if not d.get(k)]
    if falta:
        L.append(f"- No hay dato de {' ni de '.join(falta)} hoy: decilo y no lo completes de memoria.")
    if not ind:
        L.append("- No calculamos qué tan bien sigue a su índice (tracking error) para este fondo.")
    return f"### Ficha del fondo ({sim})\n" + "\n".join(L) + "\n"


def _seguimiento_indice(sim: str, ind: str, hasta: str) -> list:
    """Diferencia contra el índice con dividendos incluidos en los dos, y su desvío anualizado (tracking error)."""
    def total():
        import yfinance as yf
        fin = pd.Timestamp(hasta)
        s = yf.Ticker(sim).history(start=(fin - pd.Timedelta(days=400)).strftime("%Y-%m-%d"), end=(fin + pd.Timedelta(days=1)).strftime("%Y-%m-%d"), auto_adjust=True)["Close"]
        s.index = pd.DatetimeIndex(s.index).tz_localize(None).normalize()
        return s if len(s) > 200 else None
    from .cache import cacheado
    try:
        a = cacheado(f"total|{sim}|{hasta}", total, ttl_horas=20)
        b = _cierre(ind, hasta)
        j = pd.concat([a, b], axis=1, keys=["a", "b"]).dropna().tail(253)
        if len(j) < 200:
            return ["- Seguimiento del índice: sin datos suficientes hoy."]
        r = j.pct_change().dropna()
        dif = ((j.a.iloc[-1] / j.a.iloc[0]) / (j.b.iloc[-1] / j.b.iloc[0]) - 1) * 100
        te = float((r.a - r.b).std() * 252 ** .5 * 100)
        return [f"- Contra su índice, con dividendos en los dos, en {len(r)} ruedas: diferencia {dif:+.2f}%, tracking error {te:.2f}% anual"]
    except Exception:  # noqa: BLE001
        return ["- Seguimiento del índice: sin datos hoy."]


def expectativas_rem(hasta: str) -> str:
    """REM del BCRA. Solo si se analiza hoy: en un backtest sería mirar el futuro."""
    if not es_hoy(hasta):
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
        from .balances_nasdaq import ACTUALIZADO, balances
        f, hora = balances().get(simbolo, (None, None))
    except Exception:  # noqa: BLE001
        return ""
    if not f or f < hasta or hasta < ACTUALIZADO:       # antes de esa fecha este calendario no existía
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


def propia(inst) -> str | None:
    """El símbolo del activo que se evalúa: el ETF, la acción o el ADR donde cotiza. Es el mismo se compre como CEDEAR o afuera."""
    return inst.yahoo_externo or (inst.ticker if inst.es_exterior else None)


REPLICA = {"GLD": ("GC=F", "Oro (futuro)"), "IAU": ("GC=F", "Oro (futuro)"), "SLV": ("SI=F", "Plata (futuro)")}


def subyacente(inst) -> tuple[str, str] | None:
    """Lo que copia un fondo cuando cotiza aparte: (símbolo, nombre). Es información complementaria: sus precios nunca son los del fondo."""
    from ..expectativas import META
    sim = propia(inst) or ""
    if sim in REPLICA:
        return REPLICA[sim]
    m = META.get(sim)
    return (m[1], "Bitcoin" if m[1] == "BTC-USD" else "Ether" if m[1] == "ETH-USD" else m[0].split(" (")[0]) if m and m[1] != sim else None


def adr_argentino(inst) -> bool:
    from .ambito import _adrs
    return (propia(inst) or "") in _adrs()


def serie_de_fondo(inst) -> tuple[str | None, str]:
    """Qué hay detrás del activo: bitcoin para IBIT, el papel de Nueva York para un CEDEAR, etc. Sirve para saber de qué clase es y para el
    contexto; el precio, el puntaje, los niveles y la medición salen siempre de `propia`."""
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
    if inst.tipo == "local" or adr_argentino(inst):       # GGAL en Nueva York y en BYMA son la misma empresa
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
        from .balances_nasdaq import ACTUALIZADO, balances
        f, _ = balances().get(simbolo, (None, None))
    except Exception:  # noqa: BLE001
        return None
    return ((pd.Timestamp(f) - pd.Timestamp(hasta)).days, f"{pd.Timestamp(f):%d/%m/%Y}") if f and f >= hasta >= ACTUALIZADO else None
