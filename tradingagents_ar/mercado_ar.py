"""Mejor cartera del mercado argentino según los datos de cada usuario.

Mira todo lo que un inversor minorista puede comprar en Argentina (pesos a tasa, plazo fijo, bonos CER,
dólar MEP, bonos soberanos en dólares, CEDEARs de índices, acciones argentinas, oro y cripto vía CEDEAR),
estima retorno esperado y riesgo de cada tipo, y arma la cartera óptima para el perfil, el horizonte,
el presupuesto y la moneda en que la persona mide si gana o pierde.

De dónde sale cada número (sin inventar):
- Retorno esperado de la renta fija = tasas y TIR de HOY (es el mejor estimador de lo que va a rendir):
  caución (ArgentinaDatos), plazo fijo (BCRA vía ArgentinaDatos), TIR real de bonos CER (Docta Capital vía
  ArgentinaDatos), bonos soberanos en dólares = tasa del Tesoro de EE.UU. a 5 años + riesgo país (el riesgo
  país ES el diferencial de TIR de esos bonos contra el Tesoro).
- Inflación y tipo de cambio esperados: mediana del Relevamiento de Expectativas de Mercado (REM) del BCRA.
- Acciones: tasa del Tesoro + prima de riesgo de 5 % (la misma que usa "Qué sabe el programa"); para
  acciones argentinas se suma el riesgo país (método de prima por riesgo país, al estilo Damodaran).
- Riesgo (volatilidad y correlaciones): retornos mensuales reales desde fines de 2021 (data912, Yahoo
  Finance, ArgentinaDatos). Los instrumentos en pesos se miden con la tasa ≈ inflación del mes y el MEP.
- Optimización media-varianza (Markowitz) con aversión al riesgo según el perfil y límites por horizonte.
No se puede vender en corto: todo es long-only.
"""
from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import requests
from scipy.optimize import minimize

from . import asignacion
from .datos import macro
from .datos.cache import cacheado

AD = "https://api.argentinadatos.com/v1"
D912 = "https://data912.com"
ERP = 0.05

CLASES = [
    {"id": "tasa_pesos", "nombre": "Pesos a tasa (caución o LECAP)", "grupo": "liquidez", "moneda": "ARS",
     "explica": "Prestás pesos a muy corto plazo en la bolsa (caución) o comprás una letra del Tesoro a tasa fija (LECAP). Sabés de antemano cuánto vas a cobrar en pesos; el riesgo es que el dólar o la inflación suban más que la tasa."},
    {"id": "plazo_fijo", "nombre": "Plazo fijo", "grupo": "liquidez", "moneda": "ARS",
     "explica": "Depósito en un banco a 30 días o más. Igual que la caución, pero desde el home banking y con garantía de depósitos hasta cierto monto."},
    {"id": "cer", "nombre": "Bonos que ajustan por inflación (CER)", "grupo": "renta_fija", "moneda": "ARS",
     "explica": "Bonos del Tesoro en pesos que suben con la inflación más una tasa (la TIR real). Te protegen si la inflación se acelera."},
    {"id": "mep", "nombre": "Dólar MEP", "grupo": "liquidez", "moneda": "USD",
     "explica": "Dólares comprados en la bolsa, legales y sin límite. No rinden nada en dólares, pero te protegen de una devaluación."},
    {"id": "sob_corto", "nombre": "Bonos del Tesoro en dólares (cortos)", "grupo": "renta_fija", "moneda": "USD",
     "explica": "Bonos del Estado argentino que pagan en dólares y vencen en pocos años (GD30, AL30). Rinden la tasa de EE.UU. más el riesgo país; el riesgo es que Argentina no pague."},
    {"id": "sob_largo", "nombre": "Bonos del Tesoro en dólares (largos)", "grupo": "riesgo", "moneda": "USD",
     "explica": "Los mismos bonos pero que vencen en 2035–2041: pagan más y suben más si el país mejora, pero caen mucho más si empeora."},
    {"id": "sp500", "nombre": "S&P 500 (CEDEAR SPY)", "grupo": "riesgo", "moneda": "USD",
     "explica": "Las 500 empresas más grandes de EE.UU. en un solo CEDEAR. Es la inversión de largo plazo más estudiada del mundo."},
    {"id": "nasdaq", "nombre": "Nasdaq 100 (CEDEAR QQQ)", "grupo": "riesgo", "moneda": "USD",
     "explica": "Las 100 tecnológicas más grandes de EE.UU. Más volátil que el S&P 500."},
    {"id": "merval", "nombre": "Acciones argentinas (líderes)", "grupo": "riesgo", "moneda": "USD",
     "explica": "Una canasta de las acciones argentinas más líquidas (Galicia, YPF, Pampa, Macro). Pueden subir o bajar 50 % en un año según la política y la economía."},
    {"id": "oro", "nombre": "Oro (CEDEAR GLD)", "grupo": "refugio", "moneda": "USD",
     "explica": "Reserva de valor que suele subir cuando hay crisis o inflación en el mundo."},
    {"id": "cripto", "nombre": "Bitcoin (CEDEAR IBIT)", "grupo": "cripto", "moneda": "USD",
     "explica": "Bitcoin a través de un CEDEAR. Muy volátil: puede caer 70 % y también multiplicarse. Solo para una parte chica."},
]
IDS = [c["id"] for c in CLASES]
RIESGOSAS = {"sob_largo", "sp500", "nasdaq", "merval", "cripto"}
ARGENTINA = {"sob_corto", "sob_largo", "merval"}  # riesgo de que a Argentina le vaya mal (default, crisis)
ACCIONES = {"sp500", "nasdaq", "merval"}
LIQUIDEZ = {"tasa_pesos", "plazo_fijo", "mep"}

PERFIL_MV = {  # aversión al riesgo (media-varianza), tope de activos riesgosos y de cripto
    "conservador": {"lambda": 12.0, "riesgo_max": 0.30, "cripto_max": 0.0, "acciones_max": 0.20, "merval_max": 0.05, "arg_max": 0.40},
    "moderado": {"lambda": 6.0, "riesgo_max": 0.60, "cripto_max": 0.05, "acciones_max": 0.45, "merval_max": 0.15, "arg_max": 0.50},
    "agresivo": {"lambda": 3.0, "riesgo_max": 0.85, "cripto_max": 0.10, "acciones_max": 0.70, "merval_max": 0.25, "arg_max": 0.60},
    "muy_agresivo": {"lambda": 1.5, "riesgo_max": 1.00, "cripto_max": 0.20, "acciones_max": 0.90, "merval_max": 0.30, "arg_max": 0.70},
}


def tope_horizonte(meses: int) -> tuple[float, float]:
    """(máximo en activos riesgosos, mínimo en liquidez) según cuándo se necesita la plata."""
    if meses < 12:
        return 0.20, 0.40
    if meses < 36:
        return 0.50, 0.15
    if meses < 60:
        return 0.80, 0.05
    return 1.00, 0.03


# ------------------------------------------------------------------ datos

def _get(url, ttl=3):
    def bajar():
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": "tradingagents-ar"})
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            print(f"[mercado_ar] no se pudo leer {url}: {e}")
            return None
    return cacheado(f"mar|{url}", bajar, ttl_horas=ttl)


def _live(panel: str) -> dict:
    d = _get(f"{D912}/live/{panel}", ttl=0.5) or []
    return {x.get("symbol"): x for x in d if isinstance(x, dict) and x.get("symbol")}


def _hist912(tipo: str, ticker: str) -> pd.Series | None:
    d = _get(f"{D912}/historical/{tipo}/{ticker}", ttl=12)
    if not d:
        return None
    df = pd.DataFrame(d)
    if "date" not in df or "c" not in df:
        return None
    s = pd.Series(df["c"].astype(float).values, index=pd.to_datetime(df["date"])).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    s = s[s > 0]
    # limpieza: data912 tiene filas copiadas y errores de escala; saltos diarios de más de 15 % se descartan
    r = s.pct_change()
    malos = r.abs() > 0.15
    return s[~(malos | malos.shift(-1, fill_value=False) & (r.shift(-1).abs() > 0.15))]


def rem() -> dict:
    d = _get(f"{AD}/finanzas/rem/ultimo", ttl=24) or []
    out = {}
    for x in d if isinstance(d, list) else []:
        if x.get("muestra") != "todos" or x.get("periodoTipo") != "proximos_12_meses":
            continue
        ind = (x.get("indicador") or "").lower()
        if "ipc nivel general" in ind:
            out["inflacion"] = float(x["mediana"]) / 100
            out["referencia"] = x.get("referencia")
        elif ind.startswith("tipo de cambio"):
            out["tc"] = float(x["mediana"])
        out["fecha"] = x.get("fecha")
    return out


def tasas_hoy() -> dict:
    out = {}
    cau = _get(f"{AD}/finanzas/cauciones/ars", ttl=3) or []
    cau = [c for c in cau if isinstance(c, dict) and c.get("tasaActual")]
    if cau:
        c = sorted(cau, key=lambda c: c.get("plazo", 99))[0]
        tna = float(c["tasaActual"]) / 100
        out["caucion_tna"] = tna
        out["caucion_plazo"] = c.get("plazo")
        out["caucion_efectiva"] = (1 + tna * max(1, c.get("plazo") or 1) / 365) ** (365 / max(1, c.get("plazo") or 1)) - 1
    pf = _get(f"{AD}/finanzas/tasas/plazoFijo", ttl=12) or []
    pf = [p for p in pf if isinstance(p, dict) and (p.get("tnaClientes") or 0) > 0]
    if pf:
        mejor = max(pf, key=lambda p: p["tnaClientes"])
        tnas = sorted(p["tnaClientes"] for p in pf)
        tna = float(np.median(tnas))
        out.update(pf_tna=tna, pf_efectiva=(1 + tna * 30 / 365) ** (365 / 30) - 1, pf_mejor=mejor.get("entidad"),
                   pf_mejor_tna=float(mejor["tnaClientes"]))
    cer = _get(f"{AD}/finanzas/bonos-cer", ttl=6) or {}
    bonos = cer.get("bonos", []) if isinstance(cer, dict) else []
    hoy = pd.Timestamp.today().normalize()
    ok = []
    for b in bonos:
        try:
            v = pd.Timestamp(b["fechaVencimiento"])
            if b.get("tirPorcentaje") is None or (v - hoy).days < 150 or abs(float(b["tirPorcentaje"])) > 15:
                continue
            ok.append({"ticker": b["ticker"], "tir": float(b["tirPorcentaje"]) / 100, "vence": v.strftime("%Y-%m-%d"),
                       "dias": (v - hoy).days, "precio": b.get("precioArs"), "volumen": float(b.get("volumen") or 0)})
        except Exception:  # noqa: BLE001
            continue
    ok.sort(key=lambda b: -b["volumen"])
    out["cer"] = ok[:8]
    if ok:
        out["cer_tir"] = float(np.median([b["tir"] for b in ok[:6]]))
    rp = macro.riesgo_pais()
    if rp is not None and len(rp):
        out["riesgo_pais"] = float(rp.iloc[-1])
        out["riesgo_pais_fecha"] = rp.index[-1].strftime("%Y-%m-%d")
    return out


def _yf_mensual(tickers: list[str], desde: str) -> pd.DataFrame:
    import yfinance as yf

    def leer(lista):
        df = yf.download(lista, start=desde, progress=False, auto_adjust=True, group_by="column")
        if df is None or df.empty:
            return pd.DataFrame()
        c = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": lista[0]})
        c.index = pd.to_datetime(c.index).tz_localize(None)
        return c

    def bajar():
        c = leer(tickers)
        # Yahoo a veces devuelve la descarga incompleta (límite de pedidos): los que faltan se piden de a uno
        faltan = [t for t in tickers if t not in c.columns or c[t].dropna().empty]
        for t in faltan:
            try:
                x = leer([t])
                if t in x.columns and not x[t].dropna().empty:
                    c = c.drop(columns=[t], errors="ignore").join(x[[t]], how="outer")
            except Exception:  # noqa: BLE001
                pass
        return c.reindex(columns=tickers)   # siempre las mismas columnas (vacías si Yahoo no dio el dato)
    return cacheado(f"mar|yf|{','.join(tickers)}|{desde}|{dt.date.today()}", bajar, ttl_horas=12)


def tasas_eeuu() -> dict:
    try:
        d = _yf_mensual(["^FVX", "^IRX"], (dt.date.today() - dt.timedelta(days=20)).isoformat())
        return {"ust5": float(d["^FVX"].dropna().iloc[-1]) / 100, "tbill": float(d["^IRX"].dropna().iloc[-1]) / 100}
    except Exception:  # noqa: BLE001
        return {"ust5": 0.04, "tbill": 0.04, "aproximado": True}


def historia_usd(desde: str = "2021-10-01") -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Retornos mensuales en USD de cada clase (se calcula una vez por día y queda guardado)."""
    return cacheado(f"mercado|historia|{dt.date.today().isoformat()}|{desde}", lambda: _historia_usd(desde), ttl_horas=24)


def _historia_usd(desde: str) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Retornos mensuales en USD de cada clase, más la variación mensual del MEP y la inflación."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as ex:   # todas las descargas a la vez
        f_mep, f_inf = ex.submit(macro.dolar_historico, "bolsa"), ex.submit(macro.inflacion_mensual)
        f_yf = ex.submit(_yf_mensual, ["SPY", "QQQ", "GLD", "BTC-USD", "GGAL", "YPF", "PAM", "BMA"], desde)
        f_b = {tk: ex.submit(_hist912, "bonds", tk) for tk in ("GD30D", "GD35D", "TX26")}
        mep, infl, yfd = f_mep.result(), f_inf.result(), f_yf.result()
        bonos = {tk: f.result() for tk, f in f_b.items()}
    if mep is None or infl is None:
        raise RuntimeError("No se pudieron bajar el dólar MEP o la inflación.")
    mep_m = mep.resample("ME").last().pct_change()
    infl_m = (infl / 100).resample("ME").last()
    yfm = yfd.resample("ME").last().pct_change()
    cols = {}
    yfm = yfm.reindex(columns=["SPY", "QQQ", "GLD", "BTC-USD", "GGAL", "YPF", "PAM", "BMA"])
    cols["sp500"], cols["nasdaq"], cols["oro"], cols["cripto"] = yfm["SPY"], yfm["QQQ"], yfm["GLD"], yfm["BTC-USD"]
    cols["merval"] = yfm[["GGAL", "YPF", "PAM", "BMA"]].mean(axis=1, skipna=True)   # con las que haya
    for clase, tk in (("sob_corto", "GD30D"), ("sob_largo", "GD35D")):
        s = bonos[tk]
        cols[clase] = s.resample("ME").last().pct_change() if s is not None and len(s) > 200 else None
    pesos = (1 + infl_m.reindex(mep_m.index).ffill()) / (1 + mep_m) - 1
    cols["tasa_pesos"] = pesos
    cols["plazo_fijo"] = pesos
    tx = bonos["TX26"]
    cols["cer"] = (tx.resample("ME").last().pct_change() + 1) / (1 + mep_m) - 1 if tx is not None and len(tx) > 200 else pesos
    cols["mep"] = pd.Series(0.0, index=mep_m.index)
    H = pd.DataFrame({k: v for k, v in cols.items() if v is not None})
    H = H[H.index >= pd.Timestamp(desde)].iloc[:-1]  # el mes en curso está incompleto
    if "sp500" not in H or H["sp500"].isna().mean() > 0.3:
        if "nasdaq" in H and H["nasdaq"].isna().mean() <= 0.3:
            H["sp500"] = H["nasdaq"]
        else:
            raise RuntimeError("Yahoo Finance no devolvió los precios del S&P 500. Probá de nuevo en unos minutos.")
    for k in IDS:  # si una serie falta (por ejemplo data912 caído), se usa la más parecida
        if k not in H or H[k].isna().mean() > 0.3:
            H[k] = H["sp500"] if k in ACCIONES else H["tasa_pesos"]
    H = H[IDS].dropna(how="any")
    return H, mep_m.reindex(H.index), infl_m.reindex(H.index).ffill()


# ------------------------------------------------------------------ retornos esperados

PD_SOBERANO = 3 / 36          # defaults de deuda soberana en dólares 1990-2026 (2001, 2014, 2020)
RECUPERO_SOBERANO = 0.45      # recupero promedio aproximado de los canjes 2005 y 2020


def esperados(t: dict, r: dict, us: dict, mep_hoy: float, mayorista_hoy: float | None, meses: int = 12) -> tuple[dict, dict]:
    """Retorno esperado anual EN DÓLARES de cada clase, con la explicación de dónde sale.
    El REM da el dólar esperado a 12 meses. Lo que el dólar suba POR ENCIMA de la inflación en ese año se
    aplica una sola vez; después se supone que acompaña a la inflación (paridad de poder de compra). Así,
    para horizontes largos la devaluación anual promedio converge a la inflación."""
    infl = r.get("inflacion", 0.25)
    base_tc = mayorista_hoy or mep_hoy
    dev12 = (r["tc"] / base_tc - 1) if r.get("tc") and base_tc else infl  # sin REM: paridad
    real12 = (1 + dev12) / (1 + infl)
    dev = (1 + infl) * real12 ** min(1.0, 12 / max(1, meses)) - 1
    rp = t.get("riesgo_pais", 800) / 10000
    ust5, tbill = us["ust5"], us["tbill"]
    # El rendimiento de un bono soberano es lo que paga SI se cumple. El retorno esperado descuenta la
    # pérdida esperada por default: probabilidad anual × (1 − recupero). Supuestos explícitos (escenario,
    # no estimación): PD = 3 defaults de deuda en dólares (2001, 2014, 2020) en 36 años ≈ 8,3 % anual;
    # recupero ≈ 45 % (canjes 2005 ~30 % y 2020 ~55 %, cálculo propio). Nunca más que el spread.
    perdida = min(rp, PD_SOBERANO * (1 - RECUPERO_SOBERANO))
    a_usd = lambda r_ars: (1 + r_ars) / (1 + dev) - 1  # noqa: E731
    cau = t.get("caucion_efectiva", infl)
    pf = t.get("pf_efectiva", infl)
    cer_nom = (1 + t.get("cer_tir", 0.0)) * (1 + infl) - 1
    E = {"tasa_pesos": a_usd(cau), "plazo_fijo": a_usd(pf), "cer": a_usd(cer_nom), "mep": 0.0,
         "sob_corto": ust5 + rp - perdida, "sob_largo": ust5 + rp - perdida, "sp500": ust5 + ERP, "nasdaq": ust5 + ERP,
         "merval": ust5 + ERP + rp, "oro": tbill, "cripto": ust5 + ERP}
    fuente = {
        "tasa_pesos": f"Caución a {t.get('caucion_plazo', '?')} días: TNA {t.get('caucion_tna', 0) * 100:.1f} % ({cau * 100:.1f} % efectivo anual en pesos), menos la devaluación esperada.",
        "plazo_fijo": f"TNA mediana de los bancos: {t.get('pf_tna', 0) * 100:.1f} % (la mejor: {t.get('pf_mejor', '?')}, {t.get('pf_mejor_tna', 0) * 100:.1f} %), menos la devaluación esperada.",
        "cer": f"TIR real mediana de los bonos CER más operados: {t.get('cer_tir', 0) * 100:.1f} % + inflación esperada {infl * 100:.1f} %, menos la devaluación esperada.",
        "mep": "Un dólar sigue siendo un dólar: 0 % en dólares (en pesos gana la devaluación).",
        "sob_corto": f"Tasa del Tesoro de EE.UU. a 5 años {ust5 * 100:.1f} % + riesgo país {rp * 10000:.0f} puntos = {(ust5 + rp) * 100:.1f} % si Argentina cumple, menos la pérdida esperada por default ({perdida * 100:.1f} % anual: probabilidad {PD_SOBERANO * 100:.1f} % × pérdida {(1 - RECUPERO_SOBERANO) * 100:.0f} %, supuesto histórico).",
        "sob_largo": f"Igual que los cortos ({(ust5 + rp - perdida) * 100:.1f} % esperado), con mucho más riesgo de precio y de tasa (duración más larga).",
        "sp500": f"Tasa del Tesoro {ust5 * 100:.1f} % + prima por invertir en acciones 5 %.",
        "nasdaq": f"Tasa del Tesoro {ust5 * 100:.1f} % + prima por invertir en acciones 5 %.",
        "merval": f"Tasa del Tesoro + prima de acciones 5 % + riesgo país {rp * 10000:.0f} puntos.",
        "oro": f"El oro no paga intereses: se supone que rinde como una letra del Tesoro de EE.UU. ({tbill * 100:.1f} %).",
        "cripto": "Sin forma confiable de estimarlo: se le pone el mismo retorno que a las acciones; lo que limita cuánto entra es su riesgo y tu perfil.",
    }
    supuestos = {"pd_soberano": PD_SOBERANO, "recupero_soberano": RECUPERO_SOBERANO, "perdida_esperada_soberano": perdida,
                 "inflacion": infl, "devaluacion": dev, "devaluacion_12m": dev12, "riesgo_pais": rp * 10000, "ust5": ust5, "tbill": tbill,
                 "rem_fecha": r.get("fecha"), "rem_referencia": r.get("referencia"), "tc_esperado": r.get("tc"),
                 "mep_hoy": mep_hoy, "mayorista_hoy": mayorista_hoy}
    return E, {"fuente": fuente, "supuestos": supuestos}


def a_moneda(E_usd: dict, H_usd: pd.DataFrame, mep_m: pd.Series, infl_m: pd.Series, moneda: str, dev: float, infl: float):
    """Pasa retornos a la moneda en que mide el usuario: 'usd' o 'ars_real' (pesos descontada la inflación)."""
    if moneda == "usd":
        return dict(E_usd), H_usd.copy()
    E = {k: (1 + v) * (1 + dev) / (1 + infl) - 1 for k, v in E_usd.items()}
    H = H_usd.apply(lambda c: (1 + c) * (1 + mep_m) / (1 + infl_m) - 1)
    return E, H


# ------------------------------------------------------------------ optimización

VOL_OBJETIVO = {"conservador": 0.08, "moderado": 0.12, "agresivo": 0.18, "muy_agresivo": 0.25}  # igual que el analista quant


def _factible(w: np.ndarray, cons: list, bounds: list, tol: float = 1e-6) -> bool:
    return (all(c["fun"](w) >= -tol for c in cons if c["type"] == "ineq")
            and all(abs(c["fun"](w)) < tol for c in cons if c["type"] == "eq")
            and all(lo - 1e-9 <= x <= hi + 1e-9 for x, (lo, hi) in zip(w, bounds)))


def _podar(w: np.ndarray, cons: list, bounds: list, liq: int, minimo: float = 0.01) -> np.ndarray:
    """Las posiciones de menos de 1 % no valen la comisión: su peso pasa a la mejor clase de liquidez
    (no se renormaliza todo, que podía violar los topes). Si la cartera podada no cumple las restricciones,
    se devuelve la original sin podar."""
    w = np.clip(np.asarray(w, float), 0, None)
    w = w / w.sum()
    chico = (w < minimo) & (np.arange(len(w)) != liq)
    if not chico.any():
        return w
    p = w.copy()
    p[liq] += p[chico].sum()
    p[chico] = 0
    return p if _factible(p, cons, bounds) else w


def _resolver(mu: np.ndarray, S: np.ndarray, vol_max: float, cons_base: list, bounds: list) -> np.ndarray | None:
    """Máximo retorno esperado con volatilidad anual ≤ vol_max (frontera eficiente de Markowitz)."""
    cons = cons_base + [{"type": "ineq", "fun": lambda w: vol_max ** 2 - w @ S @ w * 12}]
    mejor = None
    n = len(mu)
    for w0 in (np.full(n, 1 / n), np.eye(n)[int(np.argmin(np.diag(S)))]):
        w0 = np.clip(w0, [b[0] for b in bounds], [b[1] for b in bounds])
        w0 = w0 / w0.sum()
        r = minimize(lambda w: -(w @ mu), w0, method="SLSQP", bounds=bounds, constraints=cons,
                     options={"maxiter": 600, "ftol": 1e-12})
        x = r.x
        # se acepta si cumple todas las restricciones (SLSQP a veces avisa "fallo" con una solución válida)
        factible = (all(c["fun"](x) >= -1e-6 for c in cons if c["type"] == "ineq")
                    and all(abs(c["fun"](x)) < 1e-6 for c in cons if c["type"] == "eq")
                    and all(lo - 1e-9 <= xi <= hi + 1e-9 for xi, (lo, hi) in zip(x, bounds)))
        if factible and (mejor is None or x @ mu > mejor @ mu):
            mejor = x
    return mejor


def optimizar(E: dict, H: pd.DataFrame, perfil: str, meses: int, sin_cripto: bool = False) -> dict:
    """La cartera que MÁS rinde sin pasarse del riesgo (volatilidad) que acepta tu perfil, respetando los
    topes por horizonte, acciones, riesgo argentino y cripto. Si con esos topes no se llega al riesgo
    objetivo, queda por debajo (más tranquila). También calcula la frontera eficiente para mostrar
    cuánto rendiría aceptando más riesgo."""
    P = PERFIL_MV[perfil]
    riesgo_h, liq_min = tope_horizonte(meses)
    riesgo_max = min(P["riesgo_max"], riesgo_h)
    acc_max = min(P["acciones_max"], riesgo_max)
    cripto_max = 0.0 if sin_cripto else min(P["cripto_max"], riesgo_max)
    mu = np.array([(1 + E[k]) ** (1 / 12) - 1 for k in IDS])
    S = H[IDS].cov().values + np.eye(len(IDS)) * 1e-6
    idx = {k: i for i, k in enumerate(IDS)}
    sel = lambda ks: np.array([1.0 if k in ks else 0.0 for k in IDS])  # noqa: E731

    def restricciones(riesgo_max, acc_max, arg_max, cripto_max, merval_max):
        cons = [{"type": "eq", "fun": lambda w: w.sum() - 1},
                {"type": "ineq", "fun": lambda w: riesgo_max - sel(RIESGOSAS) @ w},
                {"type": "ineq", "fun": lambda w: acc_max - sel(ACCIONES) @ w},
                {"type": "ineq", "fun": lambda w: sel(LIQUIDEZ) @ w - liq_min},
                {"type": "ineq", "fun": lambda w: arg_max - sel(ARGENTINA) @ w}]
        b = [(0, 0.6)] * len(IDS)
        b[idx["cripto"]] = (0, cripto_max)
        b[idx["merval"]] = (0, merval_max)
        return cons, b

    cons, bounds = restricciones(riesgo_max, acc_max, P["arg_max"], cripto_max, min(P["merval_max"], acc_max))
    vol_obj = VOL_OBJETIVO[perfil]
    w = _resolver(mu, S, vol_obj, cons, bounds)
    aviso = None
    if w is None:  # sin solución con el tope de riesgo: la de menor riesgo posible, verificada
        r = minimize(lambda w: w @ S @ w, np.full(len(IDS), 1 / len(IDS)), method="SLSQP", bounds=bounds, constraints=cons,
                     options={"maxiter": 600, "ftol": 1e-12})
        if not _factible(r.x, cons, bounds):
            return {"ok": False, "error": "No hay ninguna cartera que cumpla a la vez todos los topes de tu perfil y horizonte."}
        w = r.x
        aviso = (f"Con los topes de tu perfil y horizonte no se puede llegar a tu volatilidad objetivo ({vol_obj * 100:.0f} %): "
                 "se muestra la de menor riesgo posible, que la supera.")
    liq_i = max((IDS.index(k) for k in LIQUIDEZ if bounds[IDS.index(k)][1] > 0), key=lambda i: mu[i])
    w = _podar(w, cons, bounds, liq_i)
    ret = float((1 + w @ mu) ** 12 - 1)
    vol = float(np.sqrt(w @ S @ w * 12))
    # frontera: con los topes de tu horizonte, pero con los del perfil más agresivo, para ver el trade-off
    Pm = PERFIL_MV["muy_agresivo"]
    c2, b2 = restricciones(riesgo_h, min(Pm["acciones_max"], riesgo_h), Pm["arg_max"],
                           0.0 if sin_cripto else min(Pm["cripto_max"], riesgo_h), Pm["merval_max"])
    frontera = []
    for v in (0.03, 0.05, 0.07, 0.09, 0.12, 0.15, 0.18, 0.22, 0.26, 0.30, 0.35):
        wf = _resolver(mu, S, v, c2, b2)
        if wf is None:
            continue
        vf = float(np.sqrt(wf @ S @ wf * 12))
        rf = float((1 + wf @ mu) ** 12 - 1)
        if not frontera or rf * 100 > frontera[-1]["ret"] + 0.05:
            frontera.append({"vol": round(vf * 100, 1), "ret": round(rf * 100, 1)})
    perfiles = {}
    for pid in PERFIL_MV:  # dónde cae cada perfil con tu horizonte
        if pid == perfil:
            perfiles[pid] = {"vol": round(vol * 100, 1), "ret": round(ret * 100, 1)}
            continue
        Pp = PERFIL_MV[pid]
        rm = min(Pp["riesgo_max"], riesgo_h)
        am = min(Pp["acciones_max"], rm)
        cp, bp = restricciones(rm, am, Pp["arg_max"], 0.0 if sin_cripto else min(Pp["cripto_max"], rm), min(Pp["merval_max"], am))
        wp = _resolver(mu, S, VOL_OBJETIVO[pid], cp, bp)
        if wp is not None:
            perfiles[pid] = {"vol": round(float(np.sqrt(wp @ S @ wp * 12)) * 100, 1),
                             "ret": round(float((1 + wp @ mu) ** 12 - 1) * 100, 1)}
    metodos = comparar_metodos(mu, S, H, w, cons, bounds, vol_obj)
    return {"pesos": {k: float(w[i]) for i, k in enumerate(IDS)}, "ret": ret, "vol": vol, "vol_objetivo": vol_obj,
            "metodos": metodos,
            "limites": {"riesgo_max": riesgo_max, "acciones_max": acc_max, "cripto_max": cripto_max, "liquidez_min": liq_min,
                        "argentina_max": P["arg_max"], "merval_max": min(P["merval_max"], acc_max)},
            "frontera": frontera, "perfiles": perfiles, "ok": True, "aviso": aviso,
            "supera_objetivo": bool(vol > vol_obj + 1e-4)}


METODOS_CARTERA = {
    "markowitz": {"nombre": "Markowitz: máximo retorno con tu riesgo", "explica": "La que más rinde según los retornos esperados de hoy sin pasarse de tu volatilidad objetivo. Es la que mejor usa la información, pero depende mucho de que esos retornos esperados sean correctos."},
    "tendencia": {"nombre": "Markowitz con filtro de tendencia", "explica": "Igual que Markowitz, pero a lo que viene cayendo en los últimos 12 meses no se le cree el premio por riesgo (se le pone el retorno de la liquidez) hasta que vuelva a subir (asignación dinámica según el régimen; Hurst, Ooi y Pedersen 2017)."},
    "cvar": {"nombre": "Máximo retorno con tope de CVaR", "explica": "Controla la pérdida promedio en el peor 5 % de los meses (CVaR, Rockafellar y Uryasev 2000) en vez de la volatilidad, con el mismo tope de pérdida extrema que la de Markowitz: castiga las caídas fuertes y no los vaivenes normales, así que su volatilidad puede quedar algo arriba de tu objetivo."},
    "paridad": {"nombre": "Paridad de riesgo", "explica": "Cada inversión aporta el mismo riesgo. No usa retornos esperados, así que no se equivoca si están mal estimados, pero tampoco aprovecha los que están bien."},
    "hrp": {"nombre": "Hierarchical Risk Parity", "explica": "Agrupa las inversiones que se mueven parecido y reparte el riesgo entre grupos (López de Prado 2016). Muy estable cuando hay pocos datos."},
    "iguales": {"nombre": "Partes iguales", "explica": "Lo mismo en cada inversión permitida. Es la vara más difícil de superar fuera de muestra (DeMiguel, Garlappi y Uppal 2009)."},
}


def _proyectar(w0: np.ndarray, S: np.ndarray, cons: list, bounds: list, vol_max: float) -> np.ndarray:
    """La cartera que cumple todos los topes y el riesgo objetivo más parecida a w0 (mínima distancia)."""
    c = cons + [{"type": "ineq", "fun": lambda w: vol_max ** 2 - w @ S @ w * 12}]
    x0 = np.clip(w0, [b[0] for b in bounds], [b[1] for b in bounds])
    x0 = x0 / x0.sum()
    r = minimize(lambda w: ((w - w0) ** 2).sum(), x0, method="SLSQP", bounds=bounds, constraints=c, options={"maxiter": 500})
    x = np.clip(r.x, 0, None)
    return x / x.sum()


def _max_ret_cvar(mu: np.ndarray, esc: np.ndarray, limite: float, cons_lin: dict, bounds: list) -> np.ndarray | None:
    """Máximo retorno esperado con CVaR 95 % mensual ≤ limite (programa lineal de Rockafellar y Uryasev)."""
    from scipy.optimize import linprog
    T, n = esc.shape
    c = np.concatenate([-mu, np.zeros(T), [0.0]])
    A = [np.hstack([-esc, -np.eye(T), -np.ones((T, 1))])]
    b = [np.zeros(T)]
    A.append(np.concatenate([np.zeros(n), np.full(T, 1 / (0.05 * T)), [1.0]])[None, :])
    b.append([limite])
    for fila, lim in cons_lin["ub"]:
        A.append(np.concatenate([fila, np.zeros(T + 1)])[None, :])
        b.append([lim])
    r = linprog(c, A_ub=np.vstack(A), b_ub=np.concatenate(b), A_eq=np.concatenate([np.ones(n), np.zeros(T + 1)])[None, :],
                b_eq=[1.0], bounds=list(bounds) + [(0, None)] * T + [(None, None)], method="highs")
    if not r.success:
        return None
    x = np.clip(r.x[:n], 0, None)
    return x / x.sum()


def comparar_metodos(mu: np.ndarray, S: np.ndarray, H: pd.DataFrame, w_mv: np.ndarray, cons: list, bounds: list,
                     vol_obj: float) -> dict:
    """Arma la cartera con 6 métodos y las compara con los MISMOS topes y el mismo riesgo máximo.
    No elige 'la que más rinde': muestra retorno esperado, riesgo, CVaR y peor caída históricos."""
    Hv = H[IDS].values
    permitidas = np.array([b[1] > 0 for b in bounds])
    out = {"markowitz": w_mv}
    # tendencia: a lo que cayó en los últimos 12 meses se le saca el premio por riesgo
    r12 = (1 + H[IDS].tail(12)).prod().values - 1
    seguro = max(mu[IDS.index(k)] for k in LIQUIDEZ)
    mu_t = np.where(r12 < 0, np.minimum(mu, seguro), mu)
    wt = _resolver(mu_t, S, vol_obj, cons, bounds)
    out["tendencia"] = wt if wt is not None else w_mv
    # CVaR: escenarios = historia con la media corrida al retorno esperado de hoy
    esc = Hv - Hv.mean(0) + mu
    lin = {"ub": []}
    # mismas restricciones lineales que cons (se reconstruyen evaluando en vértices)
    for c in cons:
        if c["type"] != "ineq":
            continue
        base = c["fun"](np.zeros(len(IDS)))
        fila = np.array([c["fun"](np.eye(len(IDS))[i]) - base for i in range(len(IDS))])
        lin["ub"].append((-fila, base))   # fun(w) = base + fila·w ≥ 0  ⇔  −fila·w ≤ base
    def cvar_esc(w):
        x = esc @ w
        q = np.quantile(x, 0.05)
        return float(-x[x <= q].mean())
    # mismo riesgo de cola que la de Markowitz (o el de una normal con tu volatilidad, lo que sea menor)
    limite = min(2.063 * vol_obj / math.sqrt(12), cvar_esc(w_mv))
    wc = _max_ret_cvar(mu, esc, limite, lin, bounds)
    out["cvar"] = wc if wc is not None else w_mv
    # paridad y HRP: se reparte el riesgo entre las inversiones con riesgo (la liquidez casi no tiene
    # volatilidad y se llevaría todo); después se mezcla con la mejor liquidez para llegar a tu riesgo
    # objetivo, y se ajusta a los topes.
    vol_c = np.sqrt(np.diag(S) * 12)
    sub = np.array([i for i, k in enumerate(IDS) if permitidas[i] and k not in LIQUIDEZ and vol_c[i] > 0.02])
    liq = max((i for i, k in enumerate(IDS) if k in LIQUIDEZ and permitidas[i]), key=lambda i: mu[i])
    Ss = S[np.ix_(sub, sub)]

    def con_liquidez(wr):
        w0 = np.zeros(len(IDS))
        w0[sub] = wr
        mejor = None
        for th in np.linspace(1, 0, 41):   # la mayor parte con riesgo que no pase el objetivo
            w = th * w0
            w[liq] += 1 - th
            if np.sqrt(w @ S @ w * 12) <= vol_obj:
                mejor = w
                break
        return _proyectar(mejor if mejor is not None else w0, S, cons, bounds, vol_obj)
    out["paridad"] = con_liquidez(asignacion.paridad(Ss))
    out["hrp"] = con_liquidez(asignacion.hrp(Ss))
    w0 = np.where(permitidas, 1.0, 0.0)
    out["iguales"] = _proyectar(w0 / w0.sum(), S, cons, bounds, vol_obj)
    res = {}
    for k, w in out.items():
        w = _podar(np.clip(w, 0, None) / np.clip(w, 0, None).sum(), cons, bounds, liq)
        hist = Hv @ w
        res[k] = {**METODOS_CARTERA[k], "pesos": {IDS[i]: round(float(w[i]) * 100, 1) for i in range(len(IDS)) if w[i] > 0},
                  "ret": round(float((1 + w @ mu) ** 12 - 1) * 100, 1), "vol": round(float(np.sqrt(w @ S @ w * 12)) * 100, 1),
                  "cvar_mes": round(asignacion.cvar_hist(hist) * 100, 1), "max_caida": round(asignacion.max_caida(hist) * 100, 1),
                  "peor_mes": round(float(hist.min()) * 100, 1), "n_efectivo": round(float(1 / (w ** 2).sum()), 1),
                  "cumple_topes": _factible(w, cons, bounds),
                  "supera_vol_objetivo": bool(np.sqrt(w @ S @ w * 12) > vol_obj + 1e-4)}
    return res


# ------------------------------------------------------------------ de pesos a órdenes con el presupuesto

def _elegir_lecap(notas: dict, meses: int) -> str | None:
    lecaps = [(s, x) for s, x in notas.items() if s and s.startswith("S") and (x.get("c") or 0) > 0]
    if not lecaps:
        return None
    return max(lecaps, key=lambda sx: float(sx[1].get("v") or 0))[0]


def instrumentos(pesos: dict, presupuesto_ars: float, t: dict, meses: int) -> dict:
    bonos, notas, cedears, acciones = _live("arg_bonds"), _live("arg_notes"), _live("arg_cedears"), _live("arg_stocks")
    filas, sobrante = [], 0.0
    MIN = 20000.0  # menos que esto no vale la comisión mínima de un broker

    def precio(panel, s):
        x = panel.get(s) or {}
        return float(x.get("c") or x.get("px_ask") or 0) or None

    def mas_liquido(panel, opciones):
        disp = [(s, float((panel.get(s) or {}).get("v") or 0)) for s in opciones if precio(panel, s)]
        return max(disp, key=lambda x: x[1])[0] if disp else opciones[0]

    for k in IDS:
        w = pesos.get(k, 0)
        monto = w * presupuesto_ars
        if w <= 0:
            continue
        if monto < MIN and k not in ("tasa_pesos",):
            sobrante += monto
            continue
        items = []
        if k == "tasa_pesos":
            lec = _elegir_lecap(notas, meses)
            if meses <= 3 or not lec:
                items.append({"que": f"Caución colocadora a {t.get('caucion_plazo') or 1}–7 días", "ticker": None, "monto": monto,
                              "detalle": f"TNA {t.get('caucion_tna', 0) * 100:.1f} %. Se hace desde tu broker y se renueva al vencer."})
            else:
                p = precio(notas, lec)
                items.append({"que": f"LECAP {lec}", "ticker": lec, "monto": monto, "precio": p,
                              "unidades": int(monto / (p / 100)) if p else None, "por100": True,
                              "detalle": "Letra del Tesoro a tasa fija, la más operada. Mirá en tu broker la TIR y que venza antes de cuando necesites la plata."})
        elif k == "plazo_fijo":
            items.append({"que": f"Plazo fijo a 30 días en {t.get('pf_mejor', 'tu banco')}", "ticker": None, "monto": monto,
                          "detalle": f"TNA {t.get('pf_mejor_tna', 0) * 100:.1f} % para clientes (la mejor del relevamiento del BCRA)."})
        elif k == "cer":
            cands = t.get("cer") or []
            objetivo_d = meses * 30
            b = min(cands, key=lambda b: abs(b["dias"] - objetivo_d)) if cands else None
            if b:
                p = b.get("precio")
                items.append({"que": f"Bono CER {b['ticker']}", "ticker": b["ticker"], "monto": monto, "precio": p,
                              "unidades": int(monto / (p / 100)) if p else None, "por100": True,
                              "detalle": f"TIR real {b['tir'] * 100:.1f} % + inflación; vence {b['vence']}."})
            else:
                sobrante += monto
                continue
        elif k == "mep":
            p = precio(bonos, "AL30")
            items.append({"que": "Comprar dólar MEP", "ticker": "AL30 → AL30D", "monto": monto, "precio": p,
                          "detalle": "En tu broker: comprás AL30 en pesos y lo vendés en dólares (AL30D) respetando el plazo que pida la norma vigente; o usá el botón 'dólar MEP' si tu broker lo tiene."})
        elif k in ("sob_corto", "sob_largo"):
            tk = mas_liquido(bonos, ["GD30", "AL30"] if k == "sob_corto" else ["GD35", "GD38", "AL35", "GD41"])
            p = precio(bonos, tk)
            items.append({"que": f"Bono {tk}", "ticker": tk, "monto": monto, "precio": p,
                          "unidades": int(monto / (p / 100)) if p else None, "por100": True,
                          "detalle": "Precio en pesos cada 100 de valor nominal; las unidades son valor nominal. Los GD tienen ley de Nueva York (más protección legal)."})
        else:
            canasta = {"sp500": ["SPY"], "nasdaq": ["QQQ"], "oro": ["GLD"], "cripto": ["IBIT"],
                       "merval": ["GGAL", "YPFD", "PAMP", "BMA"]}[k]
            panel = acciones if k == "merval" else cedears
            partes = [s for s in canasta if precio(panel, s)] or canasta
            if k == "merval" and monto / len(partes) < MIN:
                partes = partes[: max(1, int(monto // MIN))]
            for s in partes:
                m = monto / len(partes)
                p = precio(panel, s)
                items.append({"que": ("CEDEAR " if panel is cedears else "Acción ") + s, "ticker": s, "monto": m, "precio": p,
                              "unidades": int(m / p) if p else None})
        clase = next(c for c in CLASES if c["id"] == k)
        filas.append({"clase": k, "nombre": clase["nombre"], "peso": w, "monto": monto, "items": items})
    # Conciliación: cada orden se lleva a lo que se puede comprar de verdad (unidades enteras al precio de
    # hoy). Lo que no alcanza por redondeo, o lo de un instrumento sin precio vigente (que no se recomienda),
    # va a la caución. Así la suma de las órdenes es el presupuesto y el peso final es el ejecutable.
    sin_precio = []
    for f in filas:
        nuevos = []
        for it in f["items"]:
            if it.get("ticker") and "unidades" in it:
                p = it.get("precio")
                if not p:
                    sin_precio.append(it["ticker"])
                    sobrante += it["monto"]
                    continue
                unit = p / 100 if it.get("por100") else p
                real = (it["unidades"] or 0) * unit
                if real <= 0:
                    sobrante += it["monto"]
                    continue
                sobrante += it["monto"] - real
                it["monto"] = real
            nuevos.append(it)
        f["items"] = nuevos
        f["monto"] = sum(it["monto"] for it in nuevos)
    filas = [f for f in filas if f["items"]]
    if sobrante > 0:
        f = next((f for f in filas if f["clase"] == "tasa_pesos"), None)
        if f:
            f["monto"] += sobrante
            f["items"][0]["monto"] += sobrante
            it0 = f["items"][0]
            if it0.get("precio") and "unidades" in it0:          # LECAP: se recalculan unidades y el resto a caución
                unit = it0["precio"] / (100 if it0.get("por100") else 1)
                it0["unidades"] = int(it0["monto"] / unit)
                resto = it0["monto"] - it0["unidades"] * unit
                if resto > 0:
                    it0["monto"] -= resto
                    f["items"].append({"que": "Caución colocadora a 1–7 días", "ticker": None, "monto": resto,
                                       "detalle": "Lo que sobra por redondeo de unidades."})
        else:
            filas.append({"clase": "tasa_pesos", "nombre": CLASES[0]["nombre"], "peso": 0, "monto": sobrante,
                          "items": [{"que": "Caución colocadora a 1–7 días", "ticker": None, "monto": sobrante,
                                     "detalle": "Lo que quedó de montos chicos que no valen la comisión."}]})
    for f in filas:
        f["peso_final"] = f["monto"] / presupuesto_ars if presupuesto_ars else 0
    return {"filas": filas, "sobrante_agrupado": sobrante, "sin_precio": sin_precio,
            "total_ordenes": sum(f["monto"] for f in filas)}


# ------------------------------------------------------------------ todo junto

def armar(perfil: str, meses: int, presupuesto: float, moneda_presupuesto: str, moneda_medida: str,
          sin_cripto: bool = False, metodo: str = "markowitz") -> dict:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=6) as ex:   # todas las fuentes a la vez, no una detrás de otra
        f_t, f_r, f_us = ex.submit(tasas_hoy), ex.submit(rem), ex.submit(tasas_eeuu)
        f_h = ex.submit(historia_usd)
        f_mep, f_may = ex.submit(macro.dolar_historico, "bolsa"), ex.submit(macro.dolar_historico, "mayorista")
        t, r, us = f_t.result(), f_r.result(), f_us.result()
        H_usd, mep_m, infl_m = f_h.result()
        mep, may = f_mep.result(), f_may.result()
    mep_hoy = float(mep.iloc[-1])
    may_hoy = float(may.iloc[-1]) if may is not None and len(may) else None
    E_usd, info = esperados(t, r, us, mep_hoy, may_hoy, meses)
    s = info["supuestos"]
    E, H = a_moneda(E_usd, H_usd, mep_m, infl_m, moneda_medida, s["devaluacion"], s["inflacion"])
    opt = optimizar(E, H, perfil, meses, sin_cripto)
    if not opt.get("ok"):
        return {"error": opt.get("error", "No se pudo armar la cartera.")}
    metodo = metodo if metodo in opt["metodos"] else "markowitz"
    if metodo != "markowitz":   # la cartera con el método que eligió el usuario
        m = opt["metodos"][metodo]
        opt["pesos"] = {k: m["pesos"].get(k, 0.0) / 100 for k in IDS}
        opt["ret"], opt["vol"] = m["ret"] / 100, m["vol"] / 100
        opt["perfiles"][perfil] = {"vol": m["vol"], "ret": m["ret"]}
    opt["metodo"] = metodo
    presupuesto_ars = presupuesto * mep_hoy if moneda_presupuesto == "USD" else presupuesto
    ins = instrumentos(opt["pesos"], presupuesto_ars, t, meses)
    vol_h = H.std() * math.sqrt(12)
    clases = []
    for c in CLASES:
        clases.append({**c, "esperado": round(E[c["id"]] * 100, 1), "esperado_usd": round(E_usd[c["id"]] * 100, 1),
                       "vol": round(float(vol_h[c["id"]]) * 100, 1), "peso": round(opt["pesos"][c["id"]] * 100, 1),
                       "fuente": info["fuente"][c["id"]]})
    # para el simulador de la página: historia mensual de cada clase (en la moneda elegida) y retorno esperado
    mu_m = {k: (1 + E[k]) ** (1 / 12) - 1 for k in IDS}
    return {"fecha": dt.date.today().isoformat(), "perfil": perfil, "meses": meses, "moneda": moneda_medida,
            "presupuesto": presupuesto, "moneda_presupuesto": moneda_presupuesto, "presupuesto_ars": presupuesto_ars,
            "mep_hoy": mep_hoy, "mep_del": macro.fecha_vieja("bolsa", pd.Timestamp.today()), "clases": clases, "cartera": opt, "ordenes": ins, "supuestos": s,
            "tasas": {k: v for k, v in t.items() if k != "cer"}, "cer": t.get("cer"),
            "historia": {"fechas": [d.strftime("%Y-%m") for d in H.index],
                         "series": {k: [round(float(x), 5) for x in H[k].values] for k in IDS}, "mu_mensual": mu_m},
            "desde": H.index[0].strftime("%Y-%m"), "hasta": H.index[-1].strftime("%Y-%m"),
            "limitaciones": [
                "Los bonos soberanos en dólares se proyectan con lo que prometen (Tesoro de EE.UU. + riesgo país) MENOS una pérdida esperada por default con supuestos históricos (probabilidad y recupero); no incluyen el riesgo de tasa por duración. Las letras y bonos en pesos se toman a su TIR, sin ajuste por default.",
                "Para medir el riesgo hay pocos años de historia (desde fines de 2021) y no incluyen todas las crisis posibles.",
                "Los instrumentos en pesos se miden con la tasa ≈ inflación de cada mes y el MEP; la caución y el plazo fijo quedan con el mismo riesgo.",
                "Las LECAP se estiman con la tasa de caución porque no hay una fuente gratuita con la TIR de cada una: mirá la TIR en tu broker.",
                "Las obligaciones negociables (ONs) todavía no están: no hay una fuente gratuita confiable de sus rendimientos.",
                "Los precios son de data912 (gratis, con 20 segundos o más de demora). Revisalos en tu broker antes de operar.",
                "Es una herramienta de análisis, no asesoramiento financiero."]}
