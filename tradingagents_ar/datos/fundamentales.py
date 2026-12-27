"""Fundamentos calculados con los balances que publica Yahoo Finance.

- CEDEAR: se analiza la empresa de EE.UU. (el CEDEAR replica el subyacente).
- Local con ADR: se usa el ADR (los balances en USD son más comparables).
- Local sin ADR: se usa el ticker .BA (cobertura de Yahoo más pobre).
- ETF o cripto: no tiene balances; se dice qué replica.

El perfil de Yahoo (P/E, ROE, sector) está bloqueado para servidores, así que los múltiplos se CALCULAN acá con los
balances y el precio. Los que mezclan precio y balance (P/E, P/VL, P/Ventas) solo se calculan si los dos están en
dólares: una empresa que publica en yuanes, pesos o euros daría un número falso.

Para no mirar el futuro en un backtest, de los balances trimestrales solo se usan los períodos cerrados al menos 45
días antes de la fecha de decisión (plazo típico de publicación).
"""
from __future__ import annotations

import math

import pandas as pd

from .cache import cacheado

VENTAS = ["Total Revenue", "Operating Revenue"]      # Yahoo a veces trae solo la segunda
FILAS = ["Total Revenue", "Operating Revenue", "Gross Profit", "Operating Income", "Net Income", "EBITDA"]
BALANCE_EN_USD = {"MELI", "VIST", "GLOB", "MRVL", "SHOP", "RIO", "VALE", "GOLD", "PAAS", "NU", "CRWV",
                  "ALAB", "MSTR", "RKLB", "APP", "ALNY", "ARCO", "SATL", "GPRK", "SNOW", "RIVN", "COIN",
                  "TS", "TX", "YPF", "PAM", "AGRO", "CAAP", "BRK-B"}
# Cuántas acciones hay en cada papel que cotiza en Nueva York (el balance cuenta acciones, el precio es del papel).
ACCIONES_POR_PAPEL = {"TS": 2, "TX": 10, "PAM": 25, "YPF": 10, "BRK-B": 1 / 1500}      # Berkshire informa en acciones clase A
# Papeles de Nueva York que hay en total, aproximado (acciones / acciones por papel). Yahoo a veces trae la cantidad ya convertida y a
# veces no, según el servidor: con esto se sabe cuál llegó. El 23/12/2026 YPF salió con un P/E de 0,7 en vez de 6,9.
PAPELES = {"TS": 535e6, "TX": 196e6, "PAM": 54e6, "YPF": 393e6, "BRK-B": 2.16e9}


def _papeles(tk: str, acciones: float) -> float:
    """Cantidad de papeles que cotizan, venga la cuenta en acciones o ya convertida."""
    if tk not in ACCIONES_POR_PAPEL:
        return acciones
    return min((acciones, acciones / ACCIONES_POR_PAPEL[tk]), key=lambda x: abs(math.log(x / PAPELES[tk])))


def _info(ticker):
    import yfinance as yf
    return cacheado(f"info|{ticker}", lambda: yf.Ticker(ticker).info, ttl_horas=24) or {}


def _yf(ticker: str, que: str):
    """Tabla de Yahoo (balances). Si falla o viene vacía devuelve None y NO guarda el fallo."""
    def bajar():
        import yfinance as yf
        try:
            df = getattr(yf.Ticker(ticker), que)
        except Exception:  # noqa: BLE001
            return None
        return df if df is not None and not df.empty else None
    df = cacheado(f"qfin|{ticker}" if que == "quarterly_financials" else f"yf|{que}|{ticker}", bajar, ttl_horas=24)
    return _con_sec(ticker, que, df) if que.startswith("quarterly_") else df


CLAVE = {"quarterly_financials": [["Total Revenue", "Operating Revenue"], ["Net Income Common Stockholders", "Net Income"]],
         "quarterly_balance_sheet": [["Common Stock Equity", "Stockholders Equity"]],
         "quarterly_cashflow": [["Free Cash Flow"]]}


def _con_sec(ticker: str, que: str, df):
    """Si a Yahoo le falta un trimestre (o un rubro clave), se completa con los balances oficiales de la SEC."""
    if "." in ticker or "-USD" in ticker or que not in CLAVE:
        return df
    if df is not None:
        cols = sorted(df.columns, reverse=True)[:4]
        nuevo = (pd.Timestamp.today() - pd.Timestamp(cols[0])).days <= 80      # recién a las 2-3 semanas hay uno nuevo
        if nuevo and len(cols) == 4 and all(_val(df, f, c) is not None for f in CLAVE[que] for c in cols):
            return df
    try:
        from . import sec
        return sec.completar(ticker, que, df)
    except Exception:  # noqa: BLE001
        return df


def _trimestrales(ticker):
    return _yf(ticker, "quarterly_financials")


def _publicados(df, t: pd.Timestamp, dias: int = 45) -> list:
    if df is None or df.empty:
        return []
    from .tiempo import es_hoy
    if es_hoy(t):
        dias = 0                 # si se analiza hoy, lo que Yahoo ya muestra está publicado
    return sorted([c for c in df.columns if pd.Timestamp(c) <= t - pd.Timedelta(days=dias)], reverse=True)


def _val(df, filas, col):
    for f in ([filas] if isinstance(filas, str) else filas):
        if df is not None and f in df.index and col in df.columns and pd.notna(df.loc[f, col]):
            return float(df.loc[f, col])
    return None


def _es_banco(tk: str) -> bool:
    from .contexto import sector_de
    return tk in {"GGAL", "BMA", "BBAR", "SUPV", "HSBC", "ITUB", "BBD", "NU", "SAN", "BCS", "XP"} or (
        sector_de(tk) == "Financiero" and tk not in {"V", "MA", "PYPL", "SPGI", "MCO", "MSCI", "FICO", "BLK"})


def balance_viejo(tk: str, hasta: str) -> str:
    """Las empresas de EE.UU. presentan 2 a 6 semanas después de cerrar el trimestre. Si el último que trae Yahoo cerró hace
    más de 105 días, seguramente ya salió uno más nuevo que todavía no cargaron: hay que decirlo."""
    cols = _publicados(_trimestrales(tk), pd.Timestamp(hasta))
    if not cols:
        return ""
    dias = (pd.Timestamp(hasta) - pd.Timestamp(cols[0])).days
    return (f"el último balance que tenemos es del trimestre cerrado en {pd.Timestamp(cols[0]):%m/%Y}; seguramente ya hay uno más "
            "nuevo que cambia el P/E y los márgenes") if dias > 105 else ""


def _en_usd(tk: str) -> bool:
    if tk in BALANCE_EN_USD:
        return True
    from .contexto import _sp500
    if tk in _sp500():
        return True
    from . import sec
    return "." not in tk and "-USD" not in tk and sec.presenta_trimestral(tk)


def multiplos(tk: str, hasta: str) -> dict:
    """Múltiplos y salud financiera calculados con los últimos 4 trimestres publicados.
    Devuelve {nombre: (valor, texto)}; lo que no se puede calcular no aparece."""
    t = pd.Timestamp(hasta)
    q = _trimestrales(tk)
    cols = _publicados(q, t)[:4]
    if len(cols) < 4 or (pd.Timestamp(cols[0]) - pd.Timestamp(cols[3])).days > 300:
        return {}                # sin 4 trimestres seguidos no hay "últimos 12 meses"
    def ttm(f):
        v = [_val(q, f, c) for c in cols]
        return None if any(x is None for x in v) else sum(v)
    # en un banco la deuda es el negocio y la "caja libre" se mueve con los depósitos: esos números confunden
    banco = _es_banco(tk)
    ventas, neta, oper = ttm(VENTAS), ttm(["Net Income Common Stockholders", "Net Income"]), ttm("Operating Income")
    out = {}
    def pct(x):
        return f"{x * 100:.1f}%"
    if ventas and neta is not None:
        out["Margen neto"] = (neta / ventas, pct(neta / ventas))
    if ventas and oper is not None:
        out["Margen operativo"] = (oper / ventas, pct(oper / ventas))
    anteriores = _publicados(q, t)[4:5]
    if anteriores and _val(q, VENTAS, cols[0]) and _val(q, VENTAS, anteriores[0]):
        c = _val(q, VENTAS, cols[0]) / _val(q, VENTAS, anteriores[0]) - 1
        out["Ventas vs. un año atrás"] = (c, f"{c * 100:+.1f}%")
    b = _yf(tk, "quarterly_balance_sheet")
    cb = _publicados(b, t)
    pn = _val(b, ["Common Stock Equity", "Stockholders Equity"], cb[0]) if cb else None
    # deuda y caja: del último balance que las traiga (la SEC completa solo el patrimonio), las dos de la misma fecha
    cd = next((c for c in cb[:2] if _val(b, "Total Debt", c) is not None), None)
    deuda = _val(b, "Total Debt", cd) if cd is not None else None
    caja = _val(b, ["Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"], cd) if cd is not None else None
    if pn and pn > 0 and neta is not None:
        # sobre el patrimonio promedio del año, como lo publican todos; si hace un año era negativo no significa nada
        hace_un_ano = next((_val(b, ["Common Stock Equity", "Stockholders Equity"], c) for c in cb
                            if 340 <= (pd.Timestamp(cb[0]) - pd.Timestamp(c)).days <= 390), None)
        if hace_un_ano is None or hace_un_ano > 0:
            base = (pn + (hace_un_ano or pn)) / 2
            out["ROE"] = (neta / base, pct(neta / base))
    if pn and pn > 0 and deuda is not None and not banco:
        out["Deuda / patrimonio"] = (deuda / pn, f"{deuda / pn:.2f}")
    if deuda is not None and caja is not None and not banco:
        out["Deuda neta"] = (deuda - caja, ("tiene más caja que deuda" if caja > deuda else
                             f"{(deuda - caja) / 1e9:,.1f} mil millones" + ("" if _en_usd(tk) else " (en su moneda)")))
    cf = _yf(tk, "quarterly_cashflow")
    ccf = _publicados(cf, t)[:4]
    fcl = [_val(cf, "Free Cash Flow", c) for c in ccf]
    fcl = sum(fcl) if len(fcl) == 4 and all(x is not None for x in fcl) else None
    if not _en_usd(tk):
        return out
    from . import mercado
    px = mercado.precios(tk, hasta, 30)
    acc = _val(q, ["Diluted Average Shares", "Basic Average Shares"], cols[0]) or (
        _val(b, ["Ordinary Shares Number", "Share Issued"], cb[0]) if cb else None)
    if px.empty or not acc:
        return out
    acc = _papeles(tk, acc)
    precio = float(px["Close"].iloc[-1])
    cap = precio * acc
    if neta and neta > 0 and cap / neta < 2:       # nadie vende una empresa por menos de dos años de ganancia: la cuenta de acciones está mal
        print(f"[fundamentales] {tk}: P/E {cap / neta:.2f} imposible, no se usan los múltiplos de precio")
        return out
    out["Capitalización"] = (cap, f"US$ {cap / 1e9:,.0f} mil millones")
    if neta is not None:
        out["P/E (12 meses)"] = (cap / neta, f"{cap / neta:.1f}") if neta > 0 else (None, "pierde plata")
    if oper and oper > 0:
        out["Precio / resultado operativo"] = (cap / oper, f"{cap / oper:.1f}")
    porq = [_val(q, ["Net Income Common Stockholders", "Net Income"], c) for c in cols]
    if neta and neta > 0 and max(porq) >= neta:
        out["Aviso"] = (None, "toda la ganancia del año salió de un solo trimestre (en los otros tres, sumados, no ganó): el P/E "
                              "no es representativo")
    elif neta and oper and neta > oper > 0:
        out["Aviso"] = (None, "la ganancia neta supera a la operativa: hay ingresos extraordinarios y el P/E parece más barato de lo que es")
    if ventas:
        out["Precio / ventas"] = (cap / ventas, f"{cap / ventas:.1f}")
    if pn and pn > 0:
        out["Precio / valor libro"] = (cap / pn, f"{cap / pn:.1f}")
    if fcl is not None and not banco and not (neta and neta > 0 and fcl > 2.5 * neta):     # MELI: son depósitos de clientes
        out["Caja libre / precio"] = (fcl / cap, pct(fcl / cap))
    prom = _pe_historico(tk, t, acc)
    if prom and neta and neta > 0:
        out["P/E típico de sus últimos años (aprox.)"] = (prom, f"{prom:.1f}")
    return out


def cuentas(tk: str, hasta: str) -> dict:
    """Los números de los balances, sin redondear, para comprobar afirmaciones. Lo que falta no aparece. {} si no hay cuatro trimestres."""
    t, out = pd.Timestamp(hasta), {}
    q = _trimestrales(tk)
    cols = _publicados(q, t)
    if not cols:
        return {}
    neto, seguidos = ["Net Income Common Stockholders", "Net Income"], len(cols) >= 4 and (pd.Timestamp(cols[0]) - pd.Timestamp(cols[3])).days <= 300
    hace = next((c for c in cols if 340 <= (pd.Timestamp(cols[0]) - pd.Timestamp(c)).days <= 390), None)
    for k, f in (("ventas", VENTAS), ("ganancia", neto), ("operativo", "Operating Income")):
        v = [_val(q, f, c) for c in cols[:4]]
        out[k] = v[0]
        out[k + "_hace_un_ano"] = _val(q, f, hace) if hace is not None else None
        out[k + "_12m"] = sum(v) if seguidos and all(x is not None for x in v) else None
    a = _yf(tk, "financials")
    ca = _publicados(a, t, 90)
    if len(ca) >= 2:
        out["cierre_anual"] = pd.Timestamp(ca[0])
        for k, f in (("ventas_anual", VENTAS), ("ganancia_anual", neto)):
            out[k], out[k + "_previa"] = _val(a, f, ca[0]), _val(a, f, ca[1])
    out["cierre"], out["banco"] = pd.Timestamp(cols[0]), _es_banco(tk)
    out["moneda"] = "USD" if _en_usd(tk) else "ARS" if tk.endswith(".BA") or tk in _adr_locales() else "otra"
    out["viejo"] = bool(balance_viejo(tk, hasta))
    if not out["banco"]:
        b = _yf(tk, "quarterly_balance_sheet")
        cd = next((c for c in _publicados(b, t)[:2] if _val(b, "Total Debt", c) is not None), None)
        if cd is not None:
            out["deuda"], out["caja"] = _val(b, "Total Debt", cd), _val(b, ["Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"], cd)
    m = multiplos(tk, hasta)
    for k, n in (("capitalizacion", "Capitalización"), ("pe", "P/E (12 meses)"), ("pe_historico", "P/E típico de sus últimos años (aprox.)")):
        if n in m and m[n][0] is not None:
            out[k] = m[n][0]
    if "Aviso" in m:
        out["aviso"] = m["Aviso"][1]
    from . import mercado
    px = mercado.precios(tk, hasta, 30)
    if len(px):
        out["precio_fecha"] = px.index[-1]
    return {k: v for k, v in out.items() if v is not None}


def _adr_locales() -> set:
    from ..instrumentos import LOCALES_ADR
    return {a for a, _ in LOCALES_ADR.values()}


GRANDES = "NVDA AAPL MSFT GOOGL AMZN META AVGO TSLA JPM WMT V LLY ORCL MA NFLX XOM COST JNJ HD PG BAC ABBV KO CVX CSCO GE CRM AMD IBM MRK PEP DIS MCD CAT BA RTX NKE".split()


def comparables(tk: str, hasta: str, maximo: int = 5) -> list:
    """[(símbolo, P/E)] de otras empresas grandes de su sector con ganancias normales. Es una referencia, no un grupo de estudio."""
    from .contexto import sector_de
    from ..mapa_calor import SECTORES_EEUU
    sec = sector_de(tk)
    todos = [s for s in str(SECTORES_EEUU.get(sec) or "").split() if s != tk and _en_usd(s)] if sec else []
    otros = sorted(todos, key=lambda s: GRANDES.index(s) if s in GRANDES else 99)[:maximo + 2]

    def uno(s):
        def f():
            m = multiplos(s, hasta)
            v = m.get("P/E (12 meses)")
            return {"pe": v[0] if v and v[0] and "Aviso" not in m and v[0] < 200 else None} if m else None
        try:
            return s, (cacheado(f"pe|{s}|{hasta}", f, ttl_horas=24) or {}).get("pe")
        except Exception:  # noqa: BLE001
            return s, None
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as ex:
        return [(s, v) for s, v in ex.map(uno, otros) if v][:maximo]


def _pe_historico(tk: str, t: pd.Timestamp, acciones: float) -> float | None:
    """Mediana del P/E al cierre de cada año fiscal (contra qué comparar el de hoy)."""
    from . import mercado
    a = _yf(tk, "financials")
    cols = _publicados(a, t, 90)
    if len(cols) < 3:
        return None
    px = mercado.precios(tk, t.strftime("%Y-%m-%d"), 365 * 6)
    pes = []
    for c in cols:
        # sin ganancia por acción se aproxima con las acciones de hoy (el precio ya viene ajustado por splits)
        eps = _val(a, "Diluted EPS", c)
        if eps is None:
            g = _val(a, ["Net Income Common Stockholders", "Net Income"], c)
            eps = g / acciones if g else None
        s = px["Close"][px.index <= pd.Timestamp(c)] if not px.empty else []
        if eps and eps > 0 and len(s) and (pd.Timestamp(c) - s.index[-1]).days < 10:
            pes.append(float(s.iloc[-1]) / eps)
    return float(pd.Series(pes).median()) if len(pes) >= 3 else None


def perfil(inst) -> dict:
    """Quién es, sin depender del perfil de Yahoo."""
    from ..expectativas import META
    from ..instrumentos import nombre_empresa
    from .contexto import sector_de
    tk = inst.yahoo_externo or inst.yahoo_local
    base = (tk or "").replace(".BA", "")
    if base in META and META[base][2] != "acción":
        return {"ticker": tk, "empresa": META[base][0], "sector": f"ETF ({META[base][2]})", "etf": True}
    if inst.tipo == "local":
        from ..mapa_calor import SECTOR_AR
        return {"ticker": tk, "empresa": inst.nombre_busqueda, "sector": SECTOR_AR.get(inst.ticker), "pais": "Argentina"}
    return {"ticker": tk, "empresa": nombre_empresa(base), "sector": sector_de(base),
            "etf": base.endswith("-USD")}


def reporte_fundamental(inst, hasta: str) -> str:
    t = pd.Timestamp(hasta)
    tk = inst.yahoo_externo or inst.yahoo_local
    if not tk:
        return "Sin fundamentos (instrumento derivado)."
    p = perfil(inst)
    out = [f"### Fundamentos ({tk})", f"Qué es: {p['empresa']} | Sector: {p.get('sector') or 's/d'}"]
    if p.get("etf"):
        out.append("NO es una empresa: no tiene balances, ventas ni P/E. Su valor es el de lo que replica. Evaluá eso (tendencia "
                   "larga, qué lo mueve, sus riesgos) y no inventes datos que no estén acá.")
    else:
        try:
            m = multiplos(tk, hasta)
            if m:
                out.append("Valuación y salud (calculado con los últimos 4 trimestres publicados y el precio de hoy): "
                           + " | ".join(f"{k}: {v[1]}" for k, v in m.items()))
            viejo = balance_viejo(tk, hasta)
            if viejo:
                out.append(f"ATENCIÓN, DATO ATRASADO: {viejo}. Usá las noticias de resultados si las hay y aclaralo en el informe.")
            if inst.tipo == "local":
                out.append("Los balances en pesos incluyen inflación: un crecimiento de ventas en pesos no es crecimiento real.")
            if not m.get("P/E (12 meses)"):
                out.append("No se pudo calcular el P/E (faltan trimestres o el balance está en otra moneda): decilo, no lo inventes.")
        except Exception as e:  # noqa: BLE001
            out.append(f"(no se pudo calcular la valuación: {type(e).__name__})")
        try:
            q = _trimestrales(tk)
            cols = _publicados(q, t)[:5]
            filas = [f for f in FILAS if q is not None and f in q.index]
            if "Total Revenue" in filas and "Operating Revenue" in filas:
                filas.remove("Operating Revenue")
            if cols and filas:
                tabla = (q.loc[filas, cols] / 1e6).round(1)
                tabla.columns = [pd.Timestamp(c).strftime("%Y-%m") for c in cols]
                out.append("Balances trimestrales publicados (millones, moneda del emisor; el primero es el más nuevo y el último "
                           "es de un año antes, sirve para comparar sin estacionalidad):\n" + tabla.to_string())
        except Exception as e:  # noqa: BLE001
            out.append(f"(no se pudieron leer balances: {type(e).__name__})")
    return "\n".join(out) + "\n"
