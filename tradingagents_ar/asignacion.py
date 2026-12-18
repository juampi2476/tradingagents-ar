"""Métodos para repartir el capital entre activos o estrategias (todos long-only, pesos >= 0 que suman 1).

- iguales: 1/N (DeMiguel, Garlappi y Uppal 2009 muestran que es difícil de superar fuera de muestra).
- paridad: paridad de riesgo (cada uno aporta el mismo riesgo; Maillard, Roncalli y Teïletche 2010).
- hrp: Hierarchical Risk Parity (López de Prado 2016): agrupa por correlación y reparte por bisección.
- markowitz: máximo Sharpe con la covarianza encogida hacia la diagonal (estimador tipo Ledoit-Wolf
  con intensidad fija 0,5, extensión propia para estabilizar con pocos datos).
- cvar: mínimo CVaR al 95 % (Rockafellar y Uryasev 2000), programa lineal sobre escenarios históricos.
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import linprog, minimize


def iguales(n: int) -> np.ndarray:
    return np.full(n, 1.0 / n)


def paridad(S: np.ndarray, iter_max: int = 500) -> np.ndarray:
    """Contribución al riesgo igual para todos (algoritmo de punto fijo de Spinu / Chaves et al.)."""
    n = len(S)
    w = 1 / np.sqrt(np.clip(np.diag(S), 1e-12, None))
    w = w / w.sum()
    for _ in range(iter_max):
        m = S @ w
        nuevo = 1 / np.clip(m, 1e-12, None)
        nuevo = nuevo / nuevo.sum()
        nuevo = 0.5 * w + 0.5 * nuevo
        if np.abs(nuevo - w).max() < 1e-9:
            w = nuevo
            break
        w = nuevo
    return w / w.sum()


def hrp(S: np.ndarray) -> np.ndarray:
    """Hierarchical Risk Parity: 1) distancia d = sqrt((1-ρ)/2), 2) enlace simple, 3) orden
    cuasi-diagonal, 4) bisección recursiva repartiendo por la varianza inversa de cada mitad."""
    from scipy.cluster.hierarchy import leaves_list, linkage
    from scipy.spatial.distance import squareform
    n = len(S)
    if n == 1:
        return np.ones(1)
    sd = np.sqrt(np.clip(np.diag(S), 1e-12, None))
    rho = np.clip(S / np.outer(sd, sd), -1, 1)
    d = np.sqrt(np.clip((1 - rho) / 2, 0, None))
    np.fill_diagonal(d, 0)
    orden = list(leaves_list(linkage(squareform(d, checks=False), method="single")))
    w = np.ones(n)
    grupos = [orden]
    while grupos:
        nuevos = []
        for g in grupos:
            if len(g) < 2:
                continue
            a, b = g[: len(g) // 2], g[len(g) // 2:]

            def var_grupo(ix):
                s = S[np.ix_(ix, ix)]
                iv = 1 / np.clip(np.diag(s), 1e-12, None)
                iv = iv / iv.sum()
                return float(iv @ s @ iv)
            va, vb = var_grupo(a), var_grupo(b)
            alfa = 1 - va / (va + vb)
            w[a] *= alfa
            w[b] *= 1 - alfa
            nuevos += [a, b]
        grupos = nuevos
    return w / w.sum()


def encoger(S: np.ndarray, intensidad: float = 0.5) -> np.ndarray:
    return (1 - intensidad) * S + intensidad * np.diag(np.diag(S))


def markowitz(mu: np.ndarray, S: np.ndarray, maximo: float = 1.0) -> np.ndarray:
    """Máximo Sharpe long-only (mu en exceso de la tasa libre). Si ningún mu es positivo: iguales."""
    n = len(mu)
    if not np.any(mu > 0):
        return iguales(n)
    S = encoger(S)
    neg = lambda w: -(w @ mu) / np.sqrt(max(w @ S @ w, 1e-16))  # noqa: E731
    r = minimize(neg, iguales(n), method="SLSQP", bounds=[(0, maximo)] * n,
                 constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}], options={"maxiter": 300})
    w = np.clip(r.x if r.success else iguales(n), 0, None)
    return w / w.sum()


def min_cvar(esc: np.ndarray, alfa: float = 0.05, maximo: float = 1.0) -> np.ndarray:
    """Mínimo CVaR (pérdida promedio en el peor alfa de los escenarios). esc: T x n retornos."""
    T, n = esc.shape
    # variables: w (n), z (T), v (1)   →  min v + 1/(alfa T) Σ z
    c = np.concatenate([np.zeros(n), np.full(T, 1 / (alfa * T)), [1.0]])
    A = np.hstack([-esc, -np.eye(T), -np.ones((T, 1))])  # -r·w - z - v <= 0  ⇔  z >= -r·w - v
    b = np.zeros(T)
    Aeq = np.concatenate([np.ones(n), np.zeros(T), [0.0]])[None, :]
    bounds = [(0, maximo)] * n + [(0, None)] * T + [(None, None)]
    r = linprog(c, A_ub=A, b_ub=b, A_eq=Aeq, b_eq=[1.0], bounds=bounds, method="highs")
    if not r.success:
        return iguales(n)
    w = np.clip(r.x[:n], 0, None)
    return w / w.sum()


def cvar_hist(r: np.ndarray, alfa: float = 0.05) -> float:
    """CVaR histórico (pérdida promedio en el peor alfa), positivo = pérdida."""
    r = np.asarray(r, float)
    r = r[~np.isnan(r)]
    if len(r) == 0:
        return float("nan")
    q = np.quantile(r, alfa)
    return float(-r[r <= q].mean())


def max_caida(r: np.ndarray) -> float:
    eq = np.cumprod(1 + np.asarray(r, float))
    return float((1 - eq / np.maximum.accumulate(eq)).max()) if len(eq) else float("nan")


METODOS = {
    "iguales": "Partes iguales (1/N)",
    "paridad": "Paridad de riesgo",
    "hrp": "Hierarchical Risk Parity (López de Prado)",
    "markowitz": "Markowitz (máximo Sharpe, covarianza encogida)",
    "cvar": "Mínimo CVaR 95 % (Rockafellar y Uryasev)",
}


def pesos(metodo: str, R: np.ndarray, rf_m: float = 0.0, maximo: float = 1.0) -> np.ndarray:
    """Pesos con la historia R (T x n) de retornos mensuales, según el método."""
    n = R.shape[1]
    if n == 1:
        return np.ones(1)
    S = np.cov(R, rowvar=False) + np.eye(n) * 1e-10
    if metodo == "iguales":
        return iguales(n)
    if metodo == "paridad":
        return paridad(S)
    if metodo == "hrp":
        return hrp(S)
    if metodo == "markowitz":
        return markowitz(R.mean(0) - rf_m, S, maximo)
    if metodo == "cvar":
        return min_cvar(R, maximo=maximo)
    raise ValueError(metodo)
