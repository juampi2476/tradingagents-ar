"""Simulador de carteras: qué puede pasar con cada destino, en plata.

1) Monte Carlo por bloques (bootstrap estacionario de Politis y Romano): arma miles de futuros
   pegando tramos de ~2 meses de la historia REAL semanal de tus activos (en dólares). Mantiene
   correlaciones, colas gordas y crisis. Dos supuestos:
   - "expectativas": misma volatilidad y crisis, pero el retorno medio de cada activo es el de
     Black-Litterman (valuación, agentes, tu opinión), no el que tuvo en el pasado.
   - "historia": repite la historia tal cual (retornos medios incluidos).
2) Pruebas de estrés: crisis reales (COVID 2020, 2022, fin de 2018, PASO 2019) y escenarios
   hipotéticos con sensibilidades (betas) al S&P 500 y a bitcoin.
3) Backtest: cada 4 semanas recalcula cada estrategia SOLO con datos de ese momento, cobra
   comisiones de BYMA y mide cómo le hubiera ido.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import expectativas as E
from . import metodos as M
from . import riesgo as R
from .datos import mercado

SEM = 52


# ------------------------------------------------------------------ insumos

def retornos(series: dict) -> pd.DataFrame:
    """Retornos semanales simples en USD (NaN donde un activo todavía no existía)."""
    df = pd.DataFrame(series).sort_index()
    return df.pct_change(fill_method=None).iloc[1:]


# ------------------------------------------------------------------ Monte Carlo

def _indices_bootstrap(T: int, H: int, n: int, bloque: float, rng) -> np.ndarray:
    p = 1.0 / bloque
    idx = np.empty((n, H), dtype=np.int64)
    idx[:, 0] = rng.integers(0, T, n)
    for h in range(1, H):
        salto = rng.random(n) < p
        idx[:, h] = np.where(salto, rng.integers(0, T, n), (idx[:, h - 1] + 1) % T)
    return idx


def montecarlo(Rc: pd.DataFrame, destinos: dict, monto: float, aporte_mensual: float = 0.0,
               mu_anual: np.ndarray | None = None, años: int = 5, n: int = 2000, bloque: float = 8.0,
               semilla: int = 7, modelo: str = "bootstrap", objetivo: float | None = None,
               referencia: str | None = "Tu cartera actual") -> dict:
    """Rc: retornos semanales simples SIN huecos (historia en común). destinos: {nombre: pesos}.
    modelo: "bootstrap" (Politis-Romano), "normal" (browniano geométrico) o "t" (colas pesadas,
    Glasserman et al. 2002). Se usan los mismos futuros para todas las carteras (comparación justa)."""
    X = Rc.values.astype(np.float64)
    T, k = X.shape
    if mu_anual is not None:  # misma forma (volatilidad, crisis, correlación), otro retorno medio
        X = X - X.mean(axis=0) + np.asarray(mu_anual) / SEM
    X = np.clip(X, -0.95, None)
    H = años * SEM
    rng = np.random.default_rng(semilla)
    nu = R.ajustar_t(np.log1p(X)) if modelo == "t" else None
    XS = np.empty((n, H, k), dtype=np.float32)  # se llena por lotes para no duplicar memoria
    i0 = 0
    for lote in R.generar(modelo, X, n, H, rng, bloque=bloque, nu=nu, lote=250):
        XS[i0:i0 + len(lote)] = lote
        i0 += len(lote)
        del lote
    if modelo != "bootstrap" and mu_anual is not None:  # que el retorno medio simple coincida con el pedido
        XS += (np.asarray(mu_anual) / SEM - XS.reshape(-1, k).mean(0)).astype(np.float32)
    XS = np.clip(XS, -0.95, None)
    aporte_4sem = aporte_mensual * 12 / 13  # 13 aportes de 4 semanas = 12 aportes mensuales al año
    horizontes = [h for h in (1, 3, 5) if h <= años]
    out = {"horizontes": horizontes, "n": n, "semanas_historia": T, "bloque_semanas": bloque, "modelo": modelo,
           "nu": round(nu, 1) if nu else None, "objetivo": objetivo,
           "desde": Rc.index[0].strftime("%Y-%m-%d"), "hasta": Rc.index[-1].strftime("%Y-%m-%d"), "carteras": {}}
    finales = {}
    for nombre, w in destinos.items():
        w = np.asarray(w, dtype=np.float64)
        rp = (XS @ w.astype(np.float32)).astype(np.float64)  # (n, H) retorno semanal de la cartera rebalanceada
        indice = np.cumprod(1 + rp, axis=1)
        valor = np.empty_like(rp)
        v = np.full(n, float(monto))
        for h in range(H):
            v = v * (1 + rp[:, h])
            if aporte_4sem and (h + 1) % 4 == 0:
                v = v + aporte_4sem
            valor[:, h] = v
        res = {}
        finales[nombre] = valor
        for a in horizontes:
            h = a * SEM - 1
            vh = valor[:, h]
            invertido = monto + aporte_4sem * ((h + 1) // 4)
            ind = indice[:, : h + 1]
            ddm = R.drawdowns(ind)
            dd = ddm.max(axis=1)
            p = np.percentile(vh, [5, 25, 50, 75, 95])
            perd = invertido - vh  # pérdida en US$ (negativa = ganancia)
            var95, cvar95 = R.var_cvar(perd, 0.95)
            var99, cvar99 = R.var_cvar(perd, 0.99)
            ra = indice[:, h] ** (1 / a) - 1  # retorno anual compuesto de cada futuro
            semanal = rp[:, : h + 1]
            baja = np.sqrt(np.mean(np.minimum(semanal, 0) ** 2)) * np.sqrt(SEM)
            media_anual = float(np.mean(semanal)) * SEM
            r_ = {"invertido": round(invertido, 0), "p5": round(p[0], 0), "p25": round(p[1], 0),
                  "p50": round(p[2], 0), "p75": round(p[3], 0), "p95": round(p[4], 0),
                  "prob_perder": round(float((vh < invertido).mean()) * 100, 1),
                  "prob_perder_20": round(float((vh < invertido * 0.8).mean()) * 100, 1),
                  "peor_5": round(invertido - cvar95, 0),
                  "var95": round(var95, 0), "cvar95": round(cvar95, 0), "var99": round(var99, 0), "cvar99": round(cvar99, 0),
                  "cagr_mediana": round(float(np.median(ra)) * 100, 1),
                  "caida_tipica": round(float(np.median(dd)) * 100, 1),
                  "caida_mala": round(float(np.percentile(dd, 90)) * 100, 1),
                  "cdar95": round(R.cdar(ddm, 0.95) * 100, 1),
                  "sortino": round(media_anual / baja, 2) if baja > 0 else None,
                  "calmar": round(float(np.median(ra)) / float(np.median(dd)), 2) if np.median(dd) > 0 else None}
            if objetivo:
                r_["prob_objetivo"] = round(float((vh >= objetivo).mean()) * 100, 1)
            res[str(a)] = r_
        # recuperación: en cada futuro, cuánto tardó en volver a su máximo previo la peor caída (en meses)
        ind5 = indice
        mx = np.maximum.accumulate(np.maximum(ind5, 1.0), axis=1)     # el capital inicial cuenta como pico
        dd5 = 1 - ind5 / mx
        fondo = dd5.argmax(axis=1)
        recup = []
        for i in range(0, n, 4):
            f = fondo[i]
            if dd5[i, f] < 0.05:
                continue
            nivel = mx[i, f]
            post = np.nonzero(ind5[i, f:] >= nivel)[0]
            recup.append(post[0] if len(post) else np.nan)
        recup = np.array(recup, dtype=float)
        meses = list(range(4, H + 1, 4))
        abanico = {q: [round(float(np.percentile(valor[:, m - 1], q)), 0) for m in meses] for q in (5, 25, 50, 75, 95)}
        out["carteras"][nombre] = {"horizontes": res, "abanico": abanico, "meses": [round(m / 4.33, 1) for m in meses],
                                   "recuperacion": {"no_recupera": round(float(np.isnan(recup).mean()) * 100, 0) if len(recup) else 0,
                                                    "meses_mediana": round(float(np.nanmedian(recup)) / 4.33, 1)
                                                    if len(recup) and not np.isnan(recup).all() else None}}
    if referencia in finales:
        for nombre, valor in finales.items():
            if nombre == referencia:
                continue
            for a in horizontes:
                h = a * SEM - 1
                out["carteras"][nombre]["horizontes"][str(a)]["prob_gana_actual"] = round(
                    float((valor[:, h] > finales[referencia][:, h]).mean()) * 100, 1)
    return out


# ------------------------------------------------------------------ pruebas de estrés

CRISIS = [
    ("Fin de 2018 (suba de tasas de la Fed)", "2018-09-21", "2018-12-24"),
    ("PASO 2019 (Argentina)", "2019-08-09", "2019-09-06"),
    ("COVID 2020", "2020-02-14", "2020-03-27"),
    ("Mercado bajista 2022", "2022-01-07", "2022-10-14"),
    ("Invierno cripto 2022 (FTX)", "2022-03-25", "2022-11-25"),
]


def estres(Rfull: pd.DataFrame, destinos: dict, monto: float, hasta: str) -> dict:
    t = list(Rfull.columns)
    filas = []
    for nombre, ini, fin in CRISIS:
        ventana = Rfull[(Rfull.index >= ini) & (Rfull.index <= fin)]
        if len(ventana) < 2:
            continue
        hay = [c for c in t if ventana[c].notna().all()]
        if not hay:
            continue
        r = {}
        for d, w in destinos.items():
            w = np.asarray(w)
            sub = np.array([w[t.index(c)] for c in hay])
            cobertura = float(sub.sum())
            if cobertura < 0.5:
                r[d] = None
                continue
            sub = sub / sub.sum()
            camino = np.cumprod(1 + ventana[hay].values @ sub)
            r[d] = {"pct": round(float(camino[-1] - 1) * 100, 1), "peor": round(float(camino.min() - 1) * 100, 1),
                    "plata": round(float(camino[-1] - 1) * monto, 0), "cobertura": round(cobertura * 100, 0)}
        filas.append({"escenario": nombre, "tipo": "real", "desde": ini, "hasta": fin,
                      "faltan": [c for c in t if c not in hay], "resultado": r})

    # hipotéticos con betas al S&P 500 y a bitcoin (últimos 3 años)
    f = {}
    for nom, tk in (("spy", "SPY"), ("btc", "BTC-USD")):
        df = mercado.precios(tk, hasta, 3650)
        if not df.empty:
            f[nom] = df["Close"].resample("W-FRI").last().pct_change(fill_method=None)
    if len(f) == 2:
        Fm = pd.DataFrame(f).dropna()
        Fm = Fm[Fm.index >= Fm.index[-1] - pd.Timedelta(days=3 * 365)]
        lf = np.log1p(Fm)
        b_btc_spy = float(np.polyfit(lf["spy"], lf["btc"], 1)[0])
        b_spy_btc = float(np.polyfit(lf["btc"], lf["spy"], 1)[0])
        betas = {}
        for c in t:
            y = np.log1p(Rfull[c]).reindex(lf.index).dropna()
            if len(y) < 52:
                continue
            Xf = np.column_stack([lf.loc[y.index, "spy"], lf.loc[y.index, "btc"], np.ones(len(y))])
            coef = np.linalg.lstsq(Xf, y.values, rcond=None)[0]
            betas[c] = (float(coef[0]), float(coef[1]))
        escenarios = [("Wall Street −25 %", -0.25, None), ("Bitcoin −50 %", None, -0.50),
                      ("Crash global: S&P −30 % y bitcoin −60 %", -0.30, -0.60)]
        for nombre, s_spy, s_btc in escenarios:
            ls = np.log1p(s_spy) if s_spy is not None else b_spy_btc * np.log1p(s_btc)
            lb = np.log1p(s_btc) if s_btc is not None else b_btc_spy * np.log1p(s_spy)
            r = {}
            for d, w in destinos.items():
                tot, cub = 0.0, 0.0
                for i, c in enumerate(t):
                    if c in betas:
                        tot += w[i] * (np.exp(betas[c][0] * ls + betas[c][1] * lb) - 1)
                        cub += w[i]
                r[d] = {"pct": round(tot / cub * 100, 1), "plata": round(tot / cub * monto, 0),
                        "cobertura": round(cub * 100, 0)} if cub > 0.5 else None
            filas.append({"escenario": nombre, "tipo": "hipotético", "resultado": r,
                          "supuesto": f"S&P {np.expm1(ls) * 100:+.0f} %, bitcoin {np.expm1(lb) * 100:+.0f} %"})
    return {"filas": filas}


# ------------------------------------------------------------------ backtest de cada estrategia

def _bl_en(series_t: dict, t_ok: list, w_ancla: np.ndarray, tasa: float, clases: dict):
    """Black-Litterman con SOLO las vistas de valuación que se conocían en esa fecha."""
    R = pd.DataFrame({c: series_t[c].pct_change(fill_method=None) for c in t_ok}).iloc[-156:]
    R = np.log1p(R).fillna(0)
    cov = R.cov().values * SEM
    cov = 0.8 * cov + 0.2 * np.diag(np.diag(cov))
    var_c = float(w_ancla @ cov @ w_ancla)
    delta = E.ERP / var_c if var_c > 0 else 2.5
    pi = delta * cov @ w_ancla
    Q, filas, om = [], [], []
    for i, c in enumerate(t_ok):
        s = series_t[c]
        if len(s) < 52:
            continue
        inc = E.valuacion(s)["inclinacion"] * (0.5 if clases.get(c) == "apalancado" else 1)
        filas.append(i); Q.append(pi[i] + inc); om.append((1 - 0.4) / 0.4 * E.TAU * cov[i, i])
    if filas:
        P = np.zeros((len(filas), len(t_ok))); P[np.arange(len(filas)), filas] = 1
        A = np.linalg.inv(E.TAU * cov) + P.T @ np.diag(1 / np.array(om)) @ P
        b = np.linalg.inv(E.TAU * cov) @ pi + P.T @ np.diag(1 / np.array(om)) @ np.array(Q)
        mu = np.linalg.solve(A, b) + tasa
    else:
        mu = pi + tasa
    return mu, cov


def backtest(series: dict, w_actual: np.ndarray, tasa: float, peso_max: float, conservar: float,
             minimos: dict, metodo_recomendado: str, clases: dict, años: int = 5, cada: int = 4) -> dict:
    t = list(series)
    W = pd.DataFrame(series).sort_index()
    Rw = W.pct_change(fill_method=None).iloc[1:]
    comun = Rw.dropna()
    if len(comun) < 156 + 26:
        return {"error": "Hacen falta al menos 3 años y medio de historia en común entre tus activos para este backtest."}
    inicio = max(156, len(comun) - años * SEM)
    fechas = comun.index
    c = M.costo_ida()
    nombres = ["Tu cartera actual", "Mismo riesgo, más retorno", "Máximo Sharpe", "Mínima varianza",
               "Recomendada por los papers", "Partes iguales"]
    w_prev = {k: np.zeros(len(t)) for k in nombres}
    ret = {k: [] for k in nombres}
    lo = np.array([max(minimos.get(x, 0) or 0, conservar * w_actual[i]) for i, x in enumerate(t)])
    for s in range(inicio, len(comun), cada):
        f = fechas[s - 1]
        series_t = {x: series[x][series[x].index <= f] for x in t}
        mu, cov = _bl_en(series_t, t, w_actual, tasa, clases)
        ex = {"tickers": t, "mu": list(mu), "cov": cov.tolist(), "pesos_actuales": dict(zip(t, w_actual))}
        C = E.carteras(ex, tasa, peso_max, {x: lo[i] for i, x in enumerate(t)}, 0.0)["carteras"]
        Rv = comun.iloc[max(0, s - 104):s]
        nuevos = {"Tu cartera actual": w_actual, "Partes iguales": np.ones(len(t)) / len(t)}
        for k in ("Mismo riesgo, más retorno", "Máximo Sharpe", "Mínima varianza"):
            nuevos[k] = np.array([C[k]["pesos"][x] for x in t])
        cl = M.covarianza_limpia(np.log1p(Rv))[0] * SEM / M.ANUAL
        mu_h = np.log1p(Rv).mean().values * SEM
        rec = {"HRP": lambda: M.hrp(Rv, peso_max, cl), "Mín. varianza limpia": lambda: M.min_var(cl, peso_max),
               "NCO": lambda: M.nco(mu_h, cl, tasa, peso_max)[0],
               "Covarianza limpia": lambda: M.max_sharpe(mu_h, cl, tasa, peso_max),
               "Partes iguales (1/N)": lambda: np.ones(len(t)) / len(t)}
        nuevos["Recomendada por los papers"] = rec.get(metodo_recomendado, rec["HRP"])()
        fin = min(len(comun), s + cada)
        for k in nombres:
            w = np.asarray(nuevos[k], dtype=float)
            giro = np.abs(w - w_prev[k]).sum()
            for j, d in enumerate(range(s, fin)):
                r = float(w @ comun.values[d])
                if j == 0:
                    r -= giro * c
                ret[k].append(r)
                w = w * (1 + comun.values[d]); w = w / w.sum()
            w_prev[k] = w
    idx = fechas[inicio:inicio + len(ret[nombres[0]])]
    out = []
    for k in nombres:
        r = pd.Series(ret[k], idx)
        eq = (1 + r).cumprod()
        a = len(r) / SEM
        cagr = float(eq.iloc[-1] ** (1 / a) - 1)
        vol = float(r.std() * np.sqrt(SEM))
        sh = R.sharpe_exceso(r, tasa, SEM)          # misma definición de Sharpe que el analista quant
        out.append({"nombre": k, "retorno": round(cagr * 100, 1), "vol": round(vol * 100, 1),
                    "sharpe": round(sh, 2) if sh is not None else None,
                    "max_dd": round(-R.max_drawdown(r) * 100, 1),
                    "total": round(float(eq.iloc[-1] - 1) * 100, 1),
                    "peor_año": round(float((eq / eq.shift(SEM) - 1).min()) * 100, 1) if len(eq) > SEM else None,
                    "curva": [round(float(x) * 100, 1) for x in eq.values]})
    return {"desde": idx[0].strftime("%Y-%m-%d"), "hasta": idx[-1].strftime("%Y-%m-%d"),
            "fechas": [d.strftime("%Y-%m-%d") for d in idx], "metodos": out, "costo_ida_pct": round(c * 100, 2),
            "nota": "En dólares, con los subyacentes de cada CEDEAR (bitcoin para IBIT, etc.). Las vistas de "
                    "valuación se calculan con lo que se sabía en cada fecha; no incluye tus opiniones ni las de los "
                    "agentes porque no existían en el pasado."}


# ------------------------------------------------------------------ riesgo de cola y escenarios plausibles (papers)

def riesgo_cola(Rc: pd.DataFrame, destinos: dict, monto: float, mu_anual: np.ndarray | None = None,
                semanas: int = 4, umbral: float = 0.20, semilla: int = 11) -> dict:
    """Para cada destino, a 1 mes (4 semanas):
    - VaR 99 % con modelo t multivariado y su estimación por importance sampling (Glasserman et al.).
    - Peor escenario plausible (Breuer et al. 2009) con región de plausibilidad del 99 %.
    - Stress inverso: el escenario más plausible que hace perder `umbral` del capital.
    - Validación del VaR semanal con datos reales (Kupiec y Christoffersen)."""
    X = np.clip(Rc.values.astype(np.float64), -0.95, None)
    Xl = np.log1p(X)
    m = Xl.mean(0)
    if mu_anual is not None:
        m = np.log1p(np.asarray(mu_anual)) / SEM
    S = np.cov(Xl, rowvar=False) * semanas
    m = m * semanas
    nu = R.ajustar_t(Xl)
    rng = np.random.default_rng(semilla)
    t = list(Rc.columns)
    out = {"semanas": semanas, "nu": round(nu, 1), "umbral": umbral * 100, "carteras": {}}
    for nombre, w in destinos.items():
        w = np.asarray(w, dtype=np.float64)
        isn = R.var_is(m, S, w, 0.99, nu, 20000, rng)
        isg = R.var_is(m, S, w, 0.99, None, 20000, rng)
        br = R.breuer(m, S, w, t, umbral=umbral, nivel=0.99)
        br["escenario"] = sorted(br["escenario"], key=lambda e: e["mov"])
        br["inverso"]["escenario"] = sorted(br["inverso"]["escenario"], key=lambda e: e["mov"])
        val = R.validar_var(Rc, w)
        out["carteras"][nombre] = {
            "var99_t": round(float(-np.expm1(-isn["var"])) * 100, 1),
            "var99_t_plata": round(float(-np.expm1(-isn["var"])) * monto, 0),
            "var99_normal": round(float(-np.expm1(-isg["var"])) * 100, 1),
            "is": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in isn.items()},
            "breuer": br, "validacion": val}
    return out


# ------------------------------------------------------------------ veredicto a 5 años (todos los modelos juntos)

def veredicto(Rc: pd.DataFrame, destinos: dict, monto: float, aporte_mensual: float, mu_exp: np.ndarray,
              tasa: float, estres_filas: list | None = None, cola: dict | None = None,
              backtest: dict | None = None, años: int = 5, n: int = 1000, semilla: int = 21) -> dict:
    """Corre los 3 modelos de los papers (bootstrap estacionario de Politis-Romano, normal, t de
    Glasserman et al.) con 2 supuestos de retorno (lo que sabe el programa / repetir la historia):
    6 mundos posibles x n futuros cada uno. Junta todo y responde, para cada cartera:
    cuánto se espera ganar, cuánto se puede perder, si es rentable y si es robusta."""
    X0 = np.clip(Rc.values.astype(np.float64), -0.95, None)
    T, k = X0.shape
    H = años * SEM
    aporte_4sem = aporte_mensual * 12 / 13
    invertido = monto + aporte_4sem * (H // 4)
    mundos = []
    for sup in ("expectativas", "historia"):
        X = X0 - X0.mean(0) + np.asarray(mu_exp) / SEM if sup == "expectativas" else X0
        X = np.clip(X, -0.95, None)
        for modelo in ("bootstrap", "normal", "t"):
            rng = np.random.default_rng(semilla)
            nu = R.ajustar_t(np.log1p(X)) if modelo == "t" else None
            XS = np.empty((n, H, k), dtype=np.float32)
            i0 = 0
            for lote in R.generar(modelo, X, n, H, rng, nu=nu, lote=250):
                XS[i0:i0 + len(lote)] = lote
                i0 += len(lote)
            if modelo != "bootstrap":
                XS += (X.mean(0) - XS.reshape(-1, k).mean(0)).astype(np.float32)
            np.clip(XS, -0.95, None, out=XS)
            fin, ind = {}, {}
            for nombre, w in destinos.items():
                rp = XS @ np.asarray(w, dtype=np.float32)
                v = np.full(n, float(monto))
                for h in range(H):
                    v = v * (1 + rp[:, h])
                    if aporte_4sem and (h + 1) % 4 == 0:
                        v = v + aporte_4sem
                fin[nombre] = v
                ind[nombre] = np.exp(np.log1p(rp.astype(np.float64)).sum(axis=1))  # cuánto rinde la cartera (sin aportes)
            mundos.append({"supuesto": sup, "modelo": modelo, "finales": fin, "indice": ind})
            del XS
    nombres_mod = {"bootstrap": "Historia por bloques", "normal": "Normal", "t": "Colas pesadas (t)"}
    nombres_sup = {"expectativas": "lo que sabe el programa", "historia": "repetir la historia"}
    out = {"años": años, "invertido": round(invertido, 0), "monto": round(monto, 0), "tasa": round(tasa * 100, 1),
           "n_total": n * len(mundos), "n_principal": n * 3, "mundos": len(mundos), "carteras": {}}
    estres_filas = estres_filas or []
    for nombre in destinos:
        # El número principal sale de los 3 modelos con "lo que sabe el programa" (mezclar con
        # "repetir la historia" daría una mediana sin sentido entre dos mundos muy distintos).
        principal = [m for m in mundos if m["supuesto"] == "expectativas"]
        hist = [m for m in mundos if m["supuesto"] == "historia"]
        todos = np.concatenate([m["finales"][nombre] for m in principal])
        ganancia = todos - invertido
        perdidas = -ganancia[ganancia < 0]
        # retorno anual compuesto de la cartera (no depende de los aportes)
        cagr = np.concatenate([m["indice"][nombre] for m in principal]) ** (1 / años) - 1
        todos_h = np.concatenate([m["finales"][nombre] for m in hist])
        cagr_h = np.concatenate([m["indice"][nombre] for m in hist]) ** (1 / años) - 1
        por_mundo = []
        for m in mundos:
            f = m["finales"][nombre]
            c = m["indice"][nombre] ** (1 / años) - 1
            por_mundo.append({"modelo": nombres_mod[m["modelo"]], "supuesto": nombres_sup[m["supuesto"]],
                              "mediana": round(float(np.median(f)), 0), "cagr": round(float(np.median(c)) * 100, 1),
                              "prob_ganar": round(float((f > invertido).mean()) * 100, 0)})
        var95, cvar95 = R.var_cvar(-ganancia, 0.95)
        med_cagr = float(np.median(cagr))
        p_ganar = float((todos > invertido).mean())
        p_ganarle_tasa = float((cagr > tasa).mean())
        # --- ¿es rentable?
        if med_cagr > tasa + 0.02 and p_ganar >= 0.75:
            rent, rent_txt = "si", "Sí, es rentable"
        elif med_cagr > tasa and p_ganar >= 0.6:
            rent, rent_txt = "algo", "Rentable, pero justo"
        elif med_cagr > 0:
            rent, rent_txt = "dudosa", "Gana poco: no le gana con claridad a una inversión sin riesgo"
        else:
            rent, rent_txt = "no", "No es rentable"
        # --- ¿es robusta? (lista de chequeos)
        checks = []
        gana_todos = all(p["mediana"] > invertido for p in por_mundo)
        checks.append({"ok": gana_todos, "nombre": "Gana en los 6 mundos simulados",
                       "detalle": "Con los 3 modelos y los 2 supuestos de retorno, el futuro típico termina arriba de lo que pusiste."
                       if gana_todos else "En al menos un mundo simulado el futuro típico termina perdiendo plata."})
        cagrs = [p["cagr"] for p in por_mundo if p["supuesto"] == nombres_sup["expectativas"]]
        spread = max(cagrs) - min(cagrs)
        checks.append({"ok": spread <= 4, "nombre": "El resultado no depende del modelo que se use",
                       "detalle": f"Con los 3 modelos, el retorno anual típico va de {min(cagrs):.1f} % a {max(cagrs):.1f} % "
                                  f"({spread:.1f} puntos de diferencia; se pide 4 o menos)."})
        peor_crisis = None
        for f in estres_filas:
            r = f.get("resultado", {}).get(nombre)
            if r is not None and f.get("tipo") == "real":
                x = min(r["pct"], r.get("peor") if r.get("peor") is not None else r["pct"])
                peor_crisis = x if peor_crisis is None else min(peor_crisis, x)
        if peor_crisis is not None:
            checks.append({"ok": peor_crisis > -40, "nombre": "Aguanta las crisis reales",
                           "detalle": f"En la peor crisis de la historia probada llegó a {peor_crisis:.0f} % (se pide que no pase de −40 %)."})
        if cola and not cola.get("error") and nombre in cola.get("carteras", {}):
            br = cola["carteras"][nombre]["breuer"]["perdida_max"]
            checks.append({"ok": br < 35, "nombre": "El peor escenario creíble a 1 mes es tolerable",
                           "detalle": f"Peor caída plausible en un mes: −{br:.0f} % (Breuer et al.; se pide menos de 35 %)."})
            val = cola["carteras"][nombre].get("validacion", {})
            if val and not val.get("error"):
                ok_val = sum(r["aprobado"] for m in val.values() for r in m.values())
                tot = sum(len(m) for m in val.values())
                checks.append({"ok": ok_val >= tot - 1, "nombre": "Las medidas de riesgo acertaron en el pasado",
                               "detalle": f"{ok_val} de {tot} pruebas del VaR aprobadas (Kupiec y Christoffersen)."})
        if backtest and not backtest.get("error"):
            b = next((m for m in backtest["metodos"] if m["nombre"] == nombre), None)
            if b and nombre != "Tu cartera actual":
                checks.append({"ok": b["retorno"] > tasa * 100 and b["sharpe"] > 0.3, "nombre": "Funcionó en el backtest",
                               "detalle": f"Siguiéndola con datos de cada momento y pagando comisiones: {b['retorno']:+.1f} % anual, Sharpe {b['sharpe']:.2f}."})
        checks.append({"ok": p_ganar >= 0.7, "nombre": "Gana plata en la mayoría de los futuros",
                       "detalle": f"Termina arriba de lo que pusiste en el {p_ganar * 100:.0f} % de los {n * len(principal):,} futuros principales (se pide 70 % o más).".replace(",", ".")})
        n_ok = sum(c["ok"] for c in checks)
        if n_ok == len(checks):
            rob, rob_txt = "si", "Sí, es robusta"
        elif n_ok >= len(checks) - 1:
            rob, rob_txt = "algo", "Bastante robusta, con un punto débil"
        elif n_ok >= len(checks) / 2:
            rob, rob_txt = "dudosa", "Robustez media: tiene varios puntos débiles"
        else:
            rob, rob_txt = "no", "No es robusta"
        out["carteras"][nombre] = {
            "esperado_mediana": round(float(np.median(todos)), 0), "esperado_promedio": round(float(np.mean(todos)), 0),
            "ganancia_mediana": round(float(np.median(ganancia)), 0), "cagr_mediana": round(med_cagr * 100, 1),
            "p10": round(float(np.percentile(todos, 10)), 0), "p90": round(float(np.percentile(todos, 90)), 0),
            "prob_ganar": round(p_ganar * 100, 0), "prob_ganarle_tasa": round(p_ganarle_tasa * 100, 0),
            "prob_perder": round((1 - p_ganar) * 100, 0),
            "prob_perder_20": round(float((todos < invertido * 0.8).mean()) * 100, 0),
            "perdida_si_pierde": round(float(perdidas.mean()), 0) if len(perdidas) else 0,
            "var95": round(var95, 0), "cvar95": round(cvar95, 0),
            "rentable": rent, "rentable_txt": rent_txt, "robusta": rob, "robusta_txt": rob_txt,
            "chequeos": checks, "chequeos_ok": n_ok, "mundos": por_mundo,
            "historia": {"mediana": round(float(np.median(todos_h)), 0), "cagr": round(float(np.median(cagr_h)) * 100, 1),
                         "prob_ganar": round(float((todos_h > invertido).mean()) * 100, 0)}}
    return out


# ------------------------------------------------------------------ cartera óptima por simulación

def _escenarios_modelos(Rc: pd.DataFrame, mu_exp: np.ndarray, n: int, años: int, semilla: int) -> list:
    """Futuros semanales de los activos con los 3 modelos (supuesto: lo que sabe el programa)."""
    X0 = np.clip(Rc.values.astype(np.float64), -0.95, None)
    T, k = X0.shape
    X = np.clip(X0 - X0.mean(0) + np.asarray(mu_exp) / SEM, -0.95, None)
    H = años * SEM
    out = []
    for i, modelo in enumerate(("bootstrap", "normal", "t")):
        rng = np.random.default_rng(semilla + i)
        nu = R.ajustar_t(np.log1p(X)) if modelo == "t" else None
        XS = np.empty((n, H, k), dtype=np.float32)
        i0 = 0
        for lote in R.generar(modelo, X, n, H, rng, nu=nu, lote=250):
            XS[i0:i0 + len(lote)] = lote
            i0 += len(lote)
        if modelo != "bootstrap":
            XS += (X.mean(0) - XS.reshape(-1, k).mean(0)).astype(np.float32)
        np.clip(XS, -0.95, None, out=XS)
        out.append((modelo, XS))
    return out


def _crecimiento(XS: np.ndarray, w: np.ndarray) -> np.ndarray:
    """Cuántas veces se multiplica la plata en cada futuro (cartera rebalanceada, sin aportes)."""
    rp = (XS @ w.astype(np.float32)).astype(np.float64)
    return np.exp(np.log1p(np.clip(rp, -0.99, None)).sum(axis=1))


def _pulir(x0: np.ndarray, entr: list, prueba: list, lo, hi, limite: float, beta: float, pasos: int = 14) -> np.ndarray:
    """Pulido con la cuenta EXACTA (sin aproximar el logaritmo): programación lineal sucesiva.
    En cada paso se linealiza el crecimiento de cada futuro alrededor de los pesos actuales y se
    resuelve el programa lineal de Rockafellar-Uryasev (máximo crecimiento con CVaR ≤ límite en cada
    modelo) dentro de una región de confianza; se acepta el paso solo si con la cuenta exacta mejora
    y sigue cumpliendo el límite en los futuros de entrenamiento y en los de prueba."""
    from scipy.optimize import linprog
    k = len(x0)
    sets = [XS for _, XS in entr]

    def evalua(w, ss):
        lg, cv = [], []
        for XS in ss:
            g = _crecimiento(XS, w)
            lg.append(np.mean(np.log(g)))
            cv.append(R.var_cvar(1 - g, beta)[1])
        return float(np.mean(lg)), float(max(cv))

    sets = sets + [XS for _, XS in prueba]  # el pulido usa los 6 juegos de futuros
    x = x0.copy()
    f0, c0 = evalua(x, sets)
    delta = 0.10
    for _ in range(pasos):
        # gradientes exactos de log G y de G en cada futuro
        Gs, Ds, n_tot = [], [], 0
        for XS in sets:
            rp = (XS @ x.astype(np.float32)).astype(np.float64)
            inv = 1 / (1 + np.clip(rp, -0.99, None))
            dlog = np.einsum("nh,nhk->nk", inv, XS.astype(np.float64))  # d log G / dw
            g = np.exp(np.log1p(np.clip(rp, -0.99, None)).sum(axis=1))
            Gs.append(g)
            Ds.append(dlog)
        n = len(Gs[0])
        m = len(sets)
        # variables: d (k), y por modelo: alfa_m, u_m (n)
        nv = k + m * (1 + n)
        c = np.zeros(nv)
        c[:k] = -np.mean([D.mean(0) for D in Ds], axis=0)   # maximizar crecimiento log linealizado
        A, b = [], []
        for j, (g, D) in enumerate(zip(Gs, Ds)):
            base = k + j * (1 + n)
            # pérdida_s ≈ 1 - g_s - g_s·(D_s d)  ;  u_s >= pérdida_s - alfa
            Aj = np.zeros((n, nv))
            Aj[:, :k] = -(g[:, None] * D)
            Aj[:, base] = -1
            Aj[np.arange(n), base + 1 + np.arange(n)] = -1
            A.append(Aj)
            b.append(-(1 - g))
            # alfa + sum(u)/(n(1-beta)) <= limite
            fila = np.zeros(nv)
            fila[base] = 1
            fila[base + 1: base + 1 + n] = 1 / (n * (1 - beta))
            A.append(fila[None, :])
            b.append([limite * 0.995])
        A = np.vstack(A)
        b = np.concatenate([np.ravel(v) for v in b])
        Aeq = np.zeros((1, nv)); Aeq[0, :k] = 1
        bounds = [(max(lo[i] - x[i], -delta), min(hi[i] - x[i], delta)) for i in range(k)]
        for j in range(m):
            bounds += [(None, None)] + [(0, None)] * n
        r = linprog(c, A_ub=A, b_ub=b, A_eq=Aeq, b_eq=[0.0], bounds=bounds, method="highs")
        if not r.success:
            delta /= 2
            if delta < 0.005:
                break
            continue
        xn = np.clip(x + r.x[:k], lo, hi)
        xn = xn / xn.sum()
        f1, c1 = evalua(xn, sets)
        if f1 > f0 + 1e-6 and c1 <= limite:
            x, f0, c0 = xn, f1, c1
        else:
            delta /= 2
            if delta < 0.005:
                break
    return x


def optimo(Rc: pd.DataFrame, mu_exp: np.ndarray, lo: np.ndarray, hi: np.ndarray, limite: float,
           años: int = 5, n: int = 400, beta: float = 0.95, semilla: int = 101) -> dict:
    """Cartera que más hace crecer la plata a `años` años (máximo crecimiento logarítmico esperado,
    el criterio de Kelly) sujeta a que, en el peor (1-beta) de los futuros, la pérdida promedio
    (CVaR de Rockafellar y Uryasev) no pase de `limite`, EN CADA UNO de los 3 modelos de simulación
    (optimización robusta: tiene que cumplir aunque el mundo se parezca al modelo más pesimista).

    Cómo se resuelve: con los futuros simulados, log(1 + wᵀr) ≈ wᵀr - (wᵀr)²/2 semana a semana, así
    el crecimiento de cada futuro es una función cuadrática cóncava de los pesos y el problema es convexo
    (cono de segundo orden; formulación lineal del CVaR de Rockafellar-Uryasev). Después se controla con
    la cuenta exacta sobre OTROS futuros nuevos (fuera de muestra) y, si se pasa del límite, se ajusta."""
    import cvxpy as cp
    k = Rc.shape[1]
    lo = np.clip(np.asarray(lo, dtype=float), 0, 1)
    hi = np.maximum(np.asarray(hi, dtype=float), lo)
    if lo.sum() > 1:
        lo = lo / lo.sum()
    entr = _escenarios_modelos(Rc, mu_exp, n, años, semilla)
    prueba = _escenarios_modelos(Rc, mu_exp, n, años, semilla + 50)
    A, Ls = [], []
    for _, XS in entr:
        X64 = XS.astype(np.float64)
        A.append(X64.sum(axis=1))                                  # (n, k)
        B = np.einsum("nhk,nhj->nkj", X64, X64)                     # (n, k, k)
        Ls.append(np.linalg.cholesky(B + np.eye(k) * 1e-10).transpose(0, 2, 1))  # B = Lᵀ L
        del X64
    Abar = np.mean([a.mean(0) for a in A], axis=0)
    Bbar = np.mean([np.einsum("nij,nik->njk", L, L).mean(0) for L in Ls], axis=0)
    Lbar = np.linalg.cholesky(Bbar + np.eye(k) * 1e-10).T

    w = cp.Variable(k)
    obj = cp.Maximize(Abar @ w - 0.5 * cp.sum_squares(Lbar @ w))
    cvars, cons_base = [], [cp.sum(w) == 1, w >= lo, w <= hi]
    for a, L in zip(A, Ls):
        al = cp.Variable()
        u = cp.Variable(n, nonneg=True)
        Z = cp.reshape(L.reshape(n * k, k) @ w, (n, k), order="C")
        perd = -(a @ w) + 0.5 * cp.sum(cp.square(Z), axis=1)        # -log(crecimiento) aproximado
        cons_base.append(u >= perd - al)
        cvars.append(al + cp.sum(u) / (n * (1 - beta)))

    def exacto(wv, sets):
        res = []
        for modelo, XS in sets:
            g = _crecimiento(XS, wv)
            perd = 1 - g
            _, cv = R.var_cvar(perd, beta)
            res.append({"modelo": modelo, "cvar": float(cv), "mediana": float(np.median(g)),
                        "log_medio": float(np.mean(np.log(g))), "prob_perder": float((g < 1).mean())})
        return res

    def resolver(tope_log):
        cons = list(cons_base) + [c <= tope_log for c in cvars]
        pr = cp.Problem(obj, cons)
        try:
            pr.solve(solver="CLARABEL")
        except Exception:  # noqa: BLE001
            pr.solve(solver="SCS")
        if w.value is None or pr.status not in ("optimal", "optimal_inaccurate"):
            return None
        x = np.clip(np.asarray(w.value).ravel(), 0, None)
        x = np.clip(x, lo, hi)
        return x / x.sum()

    # Búsqueda por bisección del límite interno: el más alto que, con la cuenta exacta en futuros
    # nuevos, todavía cumple tu límite (así no queda ni pasada ni demasiado conservadora).
    def peor_de(xv):
        return max(r["cvar"] for r in exacto(xv, prueba))
    abajo, arriba = 0.0, -np.log(1 - min(0.95, limite)) * 3
    x, cumple, intentos = None, False, 0
    # punto de partida rápido: un solo problema cónico con un límite interno algo más estricto;
    # si cumple, el pulido exacto lo lleva hasta tu límite. Si no, bisección.
    x_ini = resolver(-np.log(1 - limite) * 0.85)
    if x_ini is not None and peor_de(x_ini) <= limite:
        x, cumple = x_ini, True
    else:
        for intentos in range(1, 12):
            medio = (abajo + arriba) / 2
            xm = resolver(medio)
            if xm is None:          # límite interno imposible de cumplir: hay que aflojarlo
                abajo = medio
            elif peor_de(xm) <= limite:
                x, cumple, abajo = xm, True, medio
            else:                   # se pasa de tu límite: hay que ajustarlo
                arriba = medio
            if arriba - abajo < 0.008:
                break
    if cumple and x is not None:
        x = _pulir(x, entr, prueba, lo, hi, limite, beta)
        del entr
        prueba = _escenarios_modelos(Rc, mu_exp, n, años, semilla + 90)  # control final con futuros nunca vistos
    minimo_posible = None
    if not cumple:
        # no se puede cumplir el límite con tus mínimos y topes: la de menor riesgo posible
        t = cp.Variable()
        pr = cp.Problem(cp.Minimize(t), list(cons_base) + [c <= t for c in cvars])
        try:
            pr.solve(solver="CLARABEL")
        except Exception:  # noqa: BLE001
            pr.solve(solver="SCS")
        if w.value is not None:
            x = np.clip(np.asarray(w.value).ravel(), lo, hi)
            x = x / x.sum()
            minimo_posible = max(r["cvar"] for r in exacto(x, prueba))
    if x is None:
        return {"error": "No se pudo resolver la optimización."}
    chequeo = exacto(x, prueba)
    return {"pesos": x, "limite": limite, "cumple": cumple, "minimo_posible": minimo_posible, "intentos": intentos,
            "beta": beta, "n_por_modelo": n, "fuera_de_muestra": [
                {"modelo": {"bootstrap": "Historia por bloques", "normal": "Normal", "t": "Colas pesadas (t)"}[r["modelo"]],
                 "cvar": round(r["cvar"] * 100, 1), "cagr": round((r["mediana"] ** (1 / años) - 1) * 100, 1),
                 "prob_perder": round(r["prob_perder"] * 100, 0)} for r in chequeo]}
