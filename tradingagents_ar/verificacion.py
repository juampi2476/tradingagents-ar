"""Verificación independiente de los cálculos de cartera con PyPortfolioOpt.

PyPortfolioOpt (Robert Martin, https://github.com/robertmartin8/PyPortfolioOpt) es una
librería abierta, muy usada y con tests propios, que resuelve Markowitz con cvxpy y trae HRP.
Acá recalculamos con ella las mismas carteras, con los MISMOS datos y restricciones, y
comparamos pesos y Sharpe contra nuestro optimizador (scipy SLSQP).
"""
from __future__ import annotations

import io

import numpy as np
import pandas as pd

from . import metodos as M

TOL_PESO = 1.0      # puntos porcentuales
TOL_SHARPE = 0.005
TOL_VOL = 0.05      # puntos porcentuales de volatilidad


def _sharpe(w, mu, cov, tasa):
    v = float(np.sqrt(w @ cov @ w))
    return (float(w @ mu) - tasa) / v if v else 0.0


def _fila(nombre, detalle, tickers, w_nos, w_lib, mu, cov, tasa, criterio):
    dif = np.abs(w_nos - w_lib) * 100
    s_n, s_l = _sharpe(w_nos, mu, cov, tasa), _sharpe(w_lib, mu, cov, tasa)
    v_n, v_l = float(np.sqrt(w_nos @ cov @ w_nos)) * 100, float(np.sqrt(w_lib @ cov @ w_lib)) * 100
    if criterio == "sharpe":
        ok_obj, txt = s_n >= s_l - TOL_SHARPE, f"Sharpe {s_n:.3f} nuestro vs {s_l:.3f} librería".replace(".", ",")
    elif criterio == "vol":
        ok_obj, txt = v_n <= v_l + TOL_VOL, f"riesgo {v_n:.2f} % nuestro vs {v_l:.2f} % librería".replace(".", ",")
    else:
        ok_obj, txt = False, ""
    ok = bool(dif.max() <= TOL_PESO or ok_obj)
    return {"nombre": nombre, "detalle": detalle, "ok": ok,
            "dif_max_pp": round(float(dif.max()), 2), "objetivo": txt,
            "sharpe_nuestro": round(s_n, 3), "sharpe_libreria": round(s_l, 3),
            "vol_nuestra": round(v_n, 2), "vol_libreria": round(v_l, 2),
            "pesos": [{"ticker": t, "nuestro": round(float(a) * 100, 2), "libreria": round(float(b) * 100, 2)}
                      for t, a, b in zip(tickers, w_nos, w_lib)]}


def verificar(R: pd.DataFrame, tasa: float, peso_max: float) -> dict:
    """R: retornos log diarios en USD CCL (los mismos que usa la optimización)."""
    try:
        import pypfopt
        from pypfopt import EfficientFrontier, HRPOpt, expected_returns, risk_models
    except Exception as e:  # noqa: BLE001
        return {"error": f"No está instalada PyPortfolioOpt en el servidor ({e})."}
    tickers = list(R.columns)
    n = len(tickers)
    peso_max = max(peso_max, 1.0 / n + 1e-6)
    filas = []

    # 1) insumos: medias y covarianzas
    mu = R.mean().values * M.ANUAL
    cov = np.cov(R.values, rowvar=False) * M.ANUAL
    mu_l = expected_returns.mean_historical_return(R, returns_data=True, compounding=False, frequency=M.ANUAL).values
    cov_lib = risk_models.sample_cov(R, returns_data=True, frequency=M.ANUAL).values
    insumos = {"dif_media_max": float(np.abs(mu - mu_l).max() * 100),
               "dif_cov_max": float(np.abs(cov - cov_lib).max() * 100)}
    insumos["ok"] = bool(insumos["dif_media_max"] < 1e-6 and insumos["dif_cov_max"] < 1e-6)

    def ef(c):
        return EfficientFrontier(pd.Series(mu, tickers), pd.DataFrame(c, tickers, tickers),
                                 weight_bounds=(0, peso_max))

    def vec(d):
        return np.array([d.get(t, 0.0) for t in tickers], float)

    # 2) máximo Sharpe
    if (mu > tasa).any():
        e = ef(cov)
        e.max_sharpe(risk_free_rate=tasa)
        filas.append(_fila("Máximo Sharpe", "Markowitz clásico: medias y covarianzas históricas, tope por activo",
                           tickers, M.max_sharpe(mu, cov, tasa, peso_max), vec(e.clean_weights(cutoff=0, rounding=None)),
                           mu, cov, tasa, "sharpe"))
    # 3) mínima varianza
    e = ef(cov)
    e.min_volatility()
    filas.append(_fila("Mínima varianza", "Markowitz clásico con tope por activo", tickers,
                       M.min_var(cov, peso_max), vec(e.clean_weights(cutoff=0, rounding=None)), mu, cov, tasa, "vol"))
    # 4) mínima varianza con NUESTRA covarianza limpia (verifica el optimizador; la limpieza no existe en la librería)
    cov_l, _ = M.covarianza_limpia(R)
    e = ef(cov_l)
    e.min_volatility()
    filas.append(_fila("Mín. varianza limpia", "Misma covarianza sin ruido en los dos; se verifica la optimización",
                       tickers, M.min_var(cov_l, peso_max), vec(e.clean_weights(cutoff=0, rounding=None)),
                       mu, cov_l, tasa, "vol"))
    # 5) HRP (sin tope y con covarianza muestral, que es como lo define la librería)
    import scipy.cluster.hierarchy as sch
    if not hasattr(sch, "_LINKAGE_METHODS"):  # scipy nuevo ya no lo expone y PyPortfolioOpt lo consulta
        sch._LINKAGE_METHODS = {"single": 0, "complete": 1, "average": 2, "centroid": 3,
                                "median": 4, "ward": 5, "weighted": 6}
    h = HRPOpt(returns=R)
    h.optimize(linkage_method="single")
    filas.append(_fila("HRP", "Covarianza muestral y sin tope por activo, como en la librería", tickers,
                       M.hrp(R, 1.0, cov), vec(h.clean_weights(rounding=None)), mu, cov, tasa, "igual"))

    return {"libreria": f"PyPortfolioOpt {pypfopt.__version__}", "tickers": tickers, "insumos": insumos,
            "filas": filas, "todo_ok": bool(insumos["ok"] and all(f["ok"] for f in filas)),
            "tolerancias": {"peso_pp": TOL_PESO, "sharpe": TOL_SHARPE, "vol_pp": TOL_VOL},
            "desde": R.index[0].strftime("%Y-%m-%d"), "hasta": R.index[-1].strftime("%Y-%m-%d"),
            "ruedas": int(len(R))}


def excel(R: pd.DataFrame, opt: dict, rob: dict | None, ver: dict | None) -> bytes:
    """Todos los datos para rehacer las cuentas a mano."""
    buf = io.BytesIO()
    tickers = list(R.columns)
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame({
            "Qué es": ["Retornos diarios", "Medias anuales", "Covarianza anual", "Pesos", "Backtest", "Verificación"],
            "Detalle": ["Logaritmo de (precio en pesos / CCL) de un día contra el anterior.",
                        "Promedio de los retornos diarios × 252.",
                        "Covarianza muestral de los retornos diarios × 252 (=COVARIANCE.S × 252 en Excel).",
                        "Pesos de cada cartera, en %.",
                        "Resultados fuera de muestra de cada método.",
                        "Comparación contra PyPortfolioOpt."]}).to_excel(xw, "Léeme", index=False)
        R.rename_axis("Fecha").to_excel(xw, "Retornos diarios")
        mu = R.mean() * M.ANUAL
        pd.DataFrame({"Media anual (%)": mu * 100, "Volatilidad anual (%)": R.std() * np.sqrt(M.ANUAL) * 100}) \
            .rename_axis("Activo").to_excel(xw, "Medias anuales")
        (R.cov() * M.ANUAL).to_excel(xw, "Covarianza anual")
        pd.DataFrame({c["nombre"]: {t: c["pesos"].get(t, 0) * 100 for t in tickers} for c in opt["carteras"]}) \
            .rename_axis("Activo").to_excel(xw, "Pesos")
        B = (rob or {}).get("backtest") or {}
        if B.get("metodos"):
            pd.DataFrame([{k: m[k] for k in ("nombre", "retorno", "vol", "sharpe", "max_dd", "rotacion")} for m in B["metodos"]]) \
                .rename(columns={"nombre": "Método", "retorno": "Retorno anual %", "vol": "Volatilidad %", "sharpe": "Sharpe",
                                 "max_dd": "Caída máx. %", "rotacion": "Rotación mensual %"}).to_excel(xw, "Backtest", index=False)
        if ver and ver.get("filas"):
            filas = []
            for f in ver["filas"]:
                for p in f["pesos"]:
                    filas.append({"Cartera": f["nombre"], "Activo": p["ticker"], "Nuestro %": p["nuestro"],
                                  "PyPortfolioOpt %": p["libreria"], "Diferencia pp": round(p["nuestro"] - p["libreria"], 2)})
            pd.DataFrame(filas).to_excel(xw, "Verificación", index=False)
    return buf.getvalue()
