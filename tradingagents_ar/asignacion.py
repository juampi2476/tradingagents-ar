"""Métodos para repartir el capital entre activos o estrategias (todos long-only, pesos >= 0 que suman 1).

- iguales: 1/N (DeMiguel, Garlappi y Uppal 2009 muestran que es difícil de superar fuera de muestra).
- paridad: paridad de riesgo (cada uno aporta el mismo riesgo; Maillard, Roncalli y Teïletche 2010).
- hrp: Hierarchical Risk Parity (López de Prado 2016): agrupa por correlación y reparte por bisección.
- markowitz: máximo Sharpe con la covarianza encogida hacia la diagonal (estimador tipo Ledoit-Wolf
  con intensidad fija 0,5, extensión propia para estabilizar con pocos datos).
- cvar: mínimo CVaR al 95 % (Rockafellar y Uryasev 2000), programa lineal sobre escenarios históricos.
"""
from __future__ import annotations

import math
from functools import lru_cache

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


def _markowitz_exacto(mu: np.ndarray, S: np.ndarray) -> np.ndarray | None:
    """min y'Σy s.a. μ'y = 1, y ≥ 0 resuelto EXACTO: para cada soporte posible la solución es cerrada,
    y_S = Σ_S⁻¹μ_S / (μ_S'Σ_S⁻¹μ_S); el óptimo global es la de menor varianza entre las factibles (y_S > 0).
    Es álgebra lineal, sin tolerancias de un optimizador iterativo: da lo mismo en cualquier versión o
    máquina (salvo redondeo de punto flotante). Hasta 12 activos (4095 soportes)."""
    from itertools import combinations
    n = len(mu)
    if n > 12:
        return None
    mejor, var_mejor = None, np.inf
    for k in range(1, n + 1):
        for sop in combinations(range(n), k):
            sop = list(sop)
            m = mu[sop]
            if not np.any(m > 0):
                continue
            try:
                x = np.linalg.solve(S[np.ix_(sop, sop)], m)
            except np.linalg.LinAlgError:
                continue
            den = float(m @ x)
            if den <= 0:
                continue
            y = x / den
            if np.any(y <= 0):
                continue
            var = float(y @ S[np.ix_(sop, sop)] @ y)
            if var < var_mejor * (1 - 1e-12):          # desempate determinista: el primer soporte en orden
                full = np.zeros(n)
                full[sop] = y
                mejor, var_mejor = full, var
    return mejor


def markowitz(mu: np.ndarray, S: np.ndarray, maximo: float = 1.0) -> np.ndarray:
    """Máximo Sharpe long-only (mu en exceso de la tasa libre). Si ningún mu es positivo: iguales.

    Es el problema cuadrático CONVEXO equivalente (Cornuejols y Tütüncü 2007, cap. 8):
    min y'Σy  s.a.  μ'y = 1, y ≥ 0 (y_i ≤ máximo·Σy si hay tope)  →  w = y / Σy, con solución única.
    Sin tope se resuelve en forma exacta (_markowitz_exacto); con tope, con SLSQP."""
    n = len(mu)
    if not np.any(mu > 0):
        return iguales(n)
    S = encoger(S)
    if maximo >= 1:
        y = _markowitz_exacto(np.asarray(mu, float), S)
        if y is not None:
            return y / y.sum()
    cons = [{"type": "eq", "fun": lambda y: y @ mu - 1, "jac": lambda y: mu}]
    if maximo < 1:
        cons.append({"type": "ineq", "fun": lambda y: maximo * y.sum() - y, "jac": lambda y: maximo * np.ones((n, n)) - np.eye(n)})
    y0 = np.where(mu > 0, 1.0, 0.0)
    y0 = y0 / (y0 @ mu)
    r = minimize(lambda y: y @ S @ y, y0, jac=lambda y: 2 * S @ y, method="SLSQP", bounds=[(0, None)] * n,
                 constraints=cons, options={"maxiter": 1000, "ftol": 1e-15})
    y = np.clip(r.x, 0, None)
    if not r.success or y.sum() <= 0 or abs(y @ mu - 1) > 1e-6:
        return iguales(n)
    return y / y.sum()


def min_cvar(esc: np.ndarray, alfa: float = 0.05, maximo: float = 1.0) -> np.ndarray:
    """Mínimo CVaR con desempate determinista. La matriz de rendimientos se
    canonicaliza a 10 decimales (ruido numérico), en orden de estrategias fijo.
    En el óptimo, primero se minimiza la distancia L1 a pesos iguales y luego
    se resuelven empates lexicográficamente. Se preserva el objetivo económico.
    La caché contiene solo resultados numéricos de escenarios idénticos."""
    esc = np.ascontiguousarray(np.round(np.asarray(esc, dtype=np.float64), 10))
    w = _min_cvar_canonico(esc.shape, esc.tobytes(), float(alfa), float(maximo))
    return np.array(w, dtype=float)


@lru_cache(maxsize=512)
def _min_cvar_canonico(shape, datos, alfa, maximo):
    # Escalar retornos a puntos porcentuales para acondicionar el LP.
    esc = 100.0 * np.frombuffer(datos, dtype=np.float64).reshape(shape)
    T, n = esc.shape
    if T == 0 or n == 0 or not (0 < alfa <= 1) or maximo * n < 1 - 1e-12:
        raise ValueError("Escenarios o restricciones CVaR inviables")
    if n == 1:
        return (1.0,)
    # Variables w, z, v: min v + suma(z)/(alfa*T).
    c = np.concatenate([np.zeros(n), np.full(T, 1 / (alfa * T)), [1.0]])
    A = np.hstack([-esc, -np.eye(T), -np.ones((T, 1))])
    b = np.zeros(T)
    Aeq = np.concatenate([np.ones(n), np.zeros(T), [0.0]])[None, :]
    bounds = [(0, maximo)] * n + [(0, None)] * T + [(None, None)]
    opts = {"primal_feasibility_tolerance": 1e-9, "dual_feasibility_tolerance": 1e-9}

    def lp(obj, G, h, E, limites):
        return linprog(obj, A_ub=G, b_ub=h, A_eq=E, b_eq=[1.0],
                       bounds=limites, method="highs-ds", options=opts)

    r = lp(c, A, b, Aeq, bounds)
    if not r.success:
        # No ocultar un fallo del optimizador con una cartera arbitraria.
        raise RuntimeError(f"No se pudo resolver el mínimo CVaR: {r.message}")
    # Segunda etapa: mínima distancia L1 a 1/n sobre la cara óptima.
    m = n + T + 1
    c2 = np.concatenate([np.zeros(m), np.ones(n)])
    A2 = np.vstack([np.hstack([A, np.zeros((T, n))]),
                    np.concatenate([c, np.zeros(n)])[None, :],
                    np.hstack([np.eye(n), np.zeros((n, T + 1)), -np.eye(n)]),
                    np.hstack([-np.eye(n), np.zeros((n, T + 1)), -np.eye(n)])])
    b2 = np.concatenate([b, [float(r.fun) + 1e-8], np.full(n, 1 / n), np.full(n, -1 / n)])
    E2 = np.hstack([Aeq, np.zeros((1, n))])
    bounds2 = bounds + [(0, None)] * n
    r2 = lp(c2, A2, b2, E2, bounds2)
    if not r2.success:
        raise RuntimeError(f"No se pudo resolver el desempate CVaR L1: {r2.message}")
    # Tercera etapa: L1 no es estrictamente convexa. Fijar el óptimo L1 y
    # maximizar cada peso por orden, bloqueándolo antes de pasar al siguiente.
    G = np.vstack([A2, c2])
    h = np.concatenate([b2, [float(r2.fun) + 1e-8]])
    limites = list(bounds2)
    x = r2.x
    for i in range(n - 1):
        objetivo = np.zeros(m + n)
        objetivo[i] = -1.0
        r3 = lp(objetivo, G, h, E2, limites)
        if not r3.success:
            raise RuntimeError(f"No se pudo resolver el desempate CVaR lexicográfico: {r3.message}")
        x = r3.x
        v = float(np.clip(x[i], 0.0, maximo))
        # Cota inferior relajada 1e-8: cada óptimo puede tener un error
        # de factibilidad. La cota superior original permanece inalterada.
        limites[i] = (max(0.0, v - 1e-8), maximo)
    w = np.clip(x[:n], 0, maximo)
    if maximo >= 1.0:
        w[w <= 1e-8] = 0.0
        w /= w.sum()
    else:
        # Con tope, evitar que una renormalización amplifique un peso limitado.
        resto = 1.0 - float(w.sum())
        if resto > 0:
            for i in range(n):
                d = min(resto, float(maximo - w[i]))
                w[i] += d
                resto -= d
                if resto <= 1e-15:
                    break
        elif resto < 0:
            w /= w.sum()
    return tuple(float(v) for v in w)


def cvar_hist(r: np.ndarray, alfa: float = 0.05) -> float:
    """CVaR histórico (pérdida promedio en el peor alfa), positivo = pérdida."""
    r = np.asarray(r, float)
    r = r[~np.isnan(r)]
    if len(r) == 0:
        return float("nan")
    q = np.quantile(r, alfa)
    return float(-r[r <= q].mean())


def max_caida(r: np.ndarray) -> float:
    """Máxima caída desde un pico, contando el capital inicial (1) como primer pico: con retornos
    [-20 %, 0, ...] la caída es 20 %, no 0."""
    r = np.asarray(r, float)
    if len(r) == 0:
        return float("nan")
    eq = np.concatenate([[1.0], np.cumprod(1 + r)])
    return float((1 - eq / np.maximum.accumulate(eq)).max())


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

# ------------------------------------------------------------------ comparación contra 1/N
# Comparación de cada método alternativo de combinación contra 1/N (partes iguales), registrada de antemano en
# METODOLOGIA.md (versión 2026-12-19-1N-v1).
# 
# - Solo período de ENTRENAMIENTO, retornos en exceso de la tasa libre y NETOS de costos (salen del motor único).
# - Diferencia de Sharpe con error estándar HAC por método delta (Ledoit y Wolf, 2008, sección 3.1; Newey-West con
#   rezago de Andrews fijo L = floor(4 (T/100)^(2/9))).
# - p-valor e intervalo por bootstrap circular en bloques estudentizado (Ledoit y Wolf, 2008), bloque b = 6 meses,
#   B = 4999 réplicas, semilla fija. Las mismas réplicas para todos los métodos (dependencia entre comparaciones).
# - Selección múltiple: Holm sobre las 5 comparaciones y prueba de "Reality Check" (White, 2000) con el máximo de
#   las estadísticas estudentizadas: ¿alguna alternativa supera a 1/N?
# - Un p-valor alto NO es evidencia de equivalencia: se informa el intervalo y el efecto mínimo detectable
#   (80 % de potencia, 5 % de nivel a dos colas) para que se vea cuánto no se puede descartar.



COMP_BLOQUE = 6
COMP_REPLICAS = 4999
COMP_SEMILLA = 20261219
COMP_NIVEL_IC = 0.90


def _comp_rezago(T: int) -> int:
    return int(math.floor(4 * (T / 100) ** (2 / 9)))


def _comp_grad(m):
    mu_a, mu_b, g_a, g_b = m
    va, vb = g_a - mu_a ** 2, g_b - mu_b ** 2
    return np.array([g_a / va ** 1.5, -g_b / vb ** 1.5, -0.5 * mu_a / va ** 1.5, 0.5 * mu_b / vb ** 1.5])


def _comp_dif_sharpe(a, b):
    sa, sb = a.std(ddof=0), b.std(ddof=0)
    return a.mean() / sa - b.mean() / sb


def _comp_psi_hac(y: np.ndarray, L: int) -> np.ndarray:
    T = len(y)
    z = y - y.mean(0)
    psi = z.T @ z / T
    for j in range(1, L + 1):
        g = z[j:].T @ z[:-j] / T
        psi += (1 - j / (L + 1)) * (g + g.T)
    return psi


def error_estandar_hac(a: np.ndarray, b: np.ndarray) -> float:
    y = np.column_stack([a, b, a ** 2, b ** 2])
    g = _comp_grad(y.mean(0))
    v = float(g @ _comp_psi_hac(y, _comp_rezago(len(a))) @ g) / len(a)
    return math.sqrt(v) if v > 0 else float("nan")


def _comp_se_bloques(Y: np.ndarray, b: int) -> np.ndarray:
    """Error estándar de la diferencia de Sharpe en cada réplica, con el estimador 'natural' por bloques
    (Ledoit y Wolf, 2008, ec. 9). Y: (B, l, b, 4)."""
    B, l = Y.shape[0], Y.shape[1]
    T = l * b
    m = Y.reshape(B, T, 4).mean(1)
    S = (Y - m[:, None, None, :]).sum(2) / math.sqrt(b)          # (B, l, 4)
    psi = np.einsum("blk,blj->bkj", S, S) / l
    mu_a, mu_b, g_a, g_b = m.T
    va, vb = g_a - mu_a ** 2, g_b - mu_b ** 2
    G = np.stack([g_a / va ** 1.5, -g_b / vb ** 1.5, -0.5 * mu_a / va ** 1.5, 0.5 * mu_b / vb ** 1.5], 1)
    v = np.einsum("bk,bkj,bj->b", G, psi, G) / T
    return np.sqrt(np.where(v > 0, v, np.nan))


def comparar_contra_1n(exceso: dict, base: str = "iguales") -> dict:
    """exceso: {metodo: np.ndarray de retornos mensuales en exceso, NETOS, solo entrenamiento, mismas fechas}."""
    b0 = np.asarray(exceso[base], float)
    T = len(b0)
    alts = [k for k in exceso if k != base]
    l = T // COMP_BLOQUE
    Tb = l * COMP_BLOQUE
    rng = np.random.default_rng(COMP_SEMILLA)
    inicios = rng.integers(0, T, size=(COMP_REPLICAS, l))
    idx = (inicios[:, :, None] + np.arange(COMP_BLOQUE)) % T          # (B, l, b) circular
    filas, tstats, tboot = {}, [], []
    for k in alts:
        a = np.asarray(exceso[k], float)
        d = float(_comp_dif_sharpe(a, b0))
        se = error_estandar_hac(a, b0)
        Y = np.stack([a[idx], b0[idx], a[idx] ** 2, b0[idx] ** 2], -1)   # (B, l, b, 4)
        Yf = Y.reshape(COMP_REPLICAS, Tb, 4)
        ma, mb = Yf[..., 0].mean(1), Yf[..., 1].mean(1)
        sa = np.sqrt(Yf[..., 2].mean(1) - ma ** 2)
        sb = np.sqrt(Yf[..., 3].mean(1) - mb ** 2)
        d_b = ma / sa - mb / sb
        se_b = _comp_se_bloques(Y, COMP_BLOQUE)
        t_b = (d_b - d) / se_b                                     # centrado en la diferencia observada
        t_obs = d / se if se and se > 0 else float("nan")
        ok = np.isfinite(t_b)
        if not math.isfinite(t_obs) or ok.sum() < 100:          # series idénticas o degeneradas: sin evidencia
            p, q = 1.0, float("nan")
        else:
            p = float((np.sum(np.abs(t_b[ok]) >= abs(t_obs)) + 1) / (ok.sum() + 1))
            q = float(np.quantile(np.abs(t_b[ok]), COMP_NIVEL_IC))
        anual = math.sqrt(12)
        filas[k] = {"dif_sharpe_anual": d * anual, "se_hac_anual": se * anual,
                    "ic90_anual": [(d - q * se) * anual, (d + q * se) * anual], "t": t_obs, "p_bootstrap": p,
                    "efecto_minimo_detectable_anual": (1.959964 + 0.841621) * se * anual}
        tstats.append(t_obs if math.isfinite(t_obs) else -np.inf)
        tboot.append(np.where(np.isfinite(t_b), t_b, -np.inf))
    # Holm (dos colas) sobre las alternativas
    orden = sorted(alts, key=lambda k: filas[k]["p_bootstrap"])
    m, acum = len(orden), 0.0
    for i, k in enumerate(orden):
        acum = max(acum, min(1.0, (m - i) * filas[k]["p_bootstrap"]))
        filas[k]["p_holm"] = acum
    # Reality Check de White: H0 = ninguna alternativa supera a 1/N (una cola, estudentizado)
    tb = np.vstack(tboot)                                          # (m, B)
    mx_obs = max(tstats)
    mx_b = tb.max(0)
    rc = 1.0 if not np.isfinite(mx_obs) else float((np.sum(mx_b >= mx_obs) + 1) / (len(mx_b) + 1))
    return {"base": base, "meses": T, "bloque": COMP_BLOQUE, "replicas": COMP_REPLICAS, "semilla": COMP_SEMILLA, "rezago_hac": _comp_rezago(T),
            "alternativas": filas, "reality_check_p": rc,
            "lectura": ("Ninguna alternativa supera a 1/N con significancia. Un p alto no prueba equivalencia: ver "
                        "intervalos y efecto mínimo detectable." if rc > 0.05 and all(f["p_holm"] > 0.05 for f in filas.values())
                        else "Hay al menos una diferencia significativa contra 1/N: revisar antes de cambiar nada.")}
