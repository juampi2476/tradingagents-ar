"""Métodos de cartera más robustos que el Markowitz clásico.

Basados en:
- López de Prado, Simonian, Fabozzi y Fabozzi (2025), "Enhancing Markowitz's portfolio
  selection paradigm with machine learning", Annals of Operations Research 346:
  covarianza sin ruido (Marchenko-Pastur), HRP y NCO.
- Butler y Kwon (2022), "Integrating prediction in mean-variance portfolio optimization"
  (arXiv 2102.09287): IPO, que ajusta el modelo de predicción para minimizar el costo
  media-varianza de la cartera resultante, no el error de predicción.

Todas las funciones reciben retornos logarítmicos DIARIOS (DataFrame fechas × activos)
y devuelven pesos long-only que suman 1, con un máximo por activo.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import fcluster, leaves_list, linkage
from scipy.optimize import minimize
from scipy.spatial.distance import squareform

ANUAL = 252


# ------------------------------------------------------------------ utilidades

def tope(w: np.ndarray, peso_max: float) -> np.ndarray:
    """Recorta pesos por encima del máximo y reparte el excedente entre el resto."""
    w = np.clip(np.asarray(w, float), 0, None)
    w = w / w.sum() if w.sum() > 0 else np.ones(len(w)) / len(w)
    peso_max = max(peso_max, 1.0 / len(w))
    for _ in range(50):
        exceso = w > peso_max + 1e-12
        if not exceso.any():
            break
        sobra = (w[exceso] - peso_max).sum()
        w[exceso] = peso_max
        libres = ~exceso & (w < peso_max)
        if not libres.any():
            break
        w[libres] += sobra * w[libres] / w[libres].sum() if w[libres].sum() > 0 else sobra / libres.sum()
    return w / w.sum()


def max_sharpe(mu: np.ndarray, cov: np.ndarray, tasa: float, peso_max: float) -> np.ndarray:
    n = len(mu)
    peso_max = max(peso_max, 1.0 / n + 1e-6)

    def obj(w):
        v = np.sqrt(max(w @ cov @ w, 1e-12))
        return -(w @ mu - tasa) / v

    r = minimize(obj, np.ones(n) / n, method="SLSQP", bounds=[(0, peso_max)] * n,
                 constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}], options={"maxiter": 300, "ftol": 1e-10})
    return tope(r.x, peso_max)


def min_var(cov: np.ndarray, peso_max: float) -> np.ndarray:
    n = len(cov)
    peso_max = max(peso_max, 1.0 / n + 1e-6)
    r = minimize(lambda w: w @ cov @ w, np.ones(n) / n, method="SLSQP", bounds=[(0, peso_max)] * n,
                 constraints=[{"type": "eq", "fun": lambda w: w.sum() - 1}], options={"maxiter": 300, "ftol": 1e-12})
    return tope(r.x, peso_max)


def _cov_a_corr(cov):
    d = np.sqrt(np.diag(cov))
    c = cov / np.outer(d, d)
    return np.clip(c, -1, 1), d


# ------------------------------------------------------------------ 1) covarianza sin ruido

def _mp_pdf(var, q, pts=1000):
    lmin, lmax = var * (1 - np.sqrt(1 / q)) ** 2, var * (1 + np.sqrt(1 / q)) ** 2
    x = np.linspace(lmin, lmax, pts)
    pdf = q / (2 * np.pi * var * x) * np.sqrt(np.clip((lmax - x) * (x - lmin), 0, None))
    return x, pdf


def _ajustar_var(autoval, q, ancho=0.01):
    """Busca la varianza del ruido que mejor ajusta Marchenko-Pastur a los autovalores."""
    from scipy.optimize import minimize_scalar

    def err(var):
        x, pdf = _mp_pdf(var, q)
        # densidad empírica con núcleo gaussiano en los mismos puntos
        k = np.exp(-0.5 * ((x[:, None] - autoval[None, :]) / ancho) ** 2) / (ancho * np.sqrt(2 * np.pi))
        emp = k.mean(axis=1)
        return float(((pdf - emp) ** 2).sum())

    r = minimize_scalar(err, bounds=(1e-5, 1 - 1e-5), method="bounded")
    return float(r.x)


def covarianza_limpia(R: pd.DataFrame) -> tuple[np.ndarray, dict]:
    """Covarianza anual sin ruido: los autovalores de la correlación que caen dentro del rango
    de Marchenko-Pastur se reemplazan por su promedio (método del autovalor constante)."""
    X = R.values
    T, n = X.shape
    cov = np.cov(X, rowvar=False) * ANUAL
    if n < 3:
        return cov, {"senales": n, "ruido": 0}
    corr, d = _cov_a_corr(cov)
    val, vec = np.linalg.eigh(corr)
    orden = val.argsort()[::-1]
    val, vec = val[orden], vec[:, orden]
    q = T / n
    # con pocos activos el ajuste de la curva no es confiable: se usa el umbral de ruido puro (σ²=1)
    var = _ajustar_var(val, q) if n >= 10 else 1.0
    lmax = var * (1 + np.sqrt(1 / q)) ** 2
    k = int(max(1, (val > lmax).sum()))
    val2 = val.copy()
    if k < n:
        val2[k:] = val[k:].sum() / (n - k)
    c2 = vec @ np.diag(val2) @ vec.T
    dd = np.sqrt(np.diag(c2))
    c2 = c2 / np.outer(dd, dd)
    return c2 * np.outer(d, d), {"senales": k, "ruido": n - k, "lambda_max": round(float(lmax), 3)}


def cov_ewma(X: np.ndarray, decaimiento: float = 0.94) -> np.ndarray:
    """Covarianza diaria exponencial (RiskMetrics), como en Butler y Kwon."""
    pesos = decaimiento ** np.arange(len(X))[::-1]
    pesos /= pesos.sum()
    m = (X * pesos[:, None]).sum(0)
    Z = X - m
    return (Z * pesos[:, None]).T @ Z


# ------------------------------------------------------------------ 2) HRP

def _distancia(corr):
    return np.sqrt(np.clip((1 - corr) / 2, 0, None))


def hrp(R: pd.DataFrame, peso_max: float = 1.0, cov: np.ndarray | None = None) -> np.ndarray:
    """Hierarchical Risk Parity (López de Prado, 2016): agrupa, ordena y reparte por bisección
    inversamente a la varianza de cada mitad. No invierte la matriz de covarianza."""
    cov = np.cov(R.values, rowvar=False) * ANUAL if cov is None else cov
    n = len(cov)
    if n == 1:
        return np.ones(1)
    corr, _ = _cov_a_corr(cov)
    dist = _distancia(corr)
    np.fill_diagonal(dist, 0)
    link = linkage(squareform(dist, checks=False), "single")
    orden = list(leaves_list(link))
    w = np.ones(n)
    grupos = [orden]
    while grupos:
        nuevos = []
        for g in grupos:
            if len(g) <= 1:
                continue
            m = len(g) // 2
            a, b = g[:m], g[m:]

            def var_grupo(idx):
                c = cov[np.ix_(idx, idx)]
                iv = 1 / np.diag(c)
                iv /= iv.sum()
                return float(iv @ c @ iv)

            va, vb = var_grupo(a), var_grupo(b)
            alfa = 1 - va / (va + vb)
            w[a] *= alfa
            w[b] *= 1 - alfa
            nuevos += [a, b]
        grupos = nuevos
    return tope(w, peso_max)


# ------------------------------------------------------------------ 3) NCO

def _silueta(dist, etiquetas):
    n = len(etiquetas)
    s = np.zeros(n)
    for i in range(n):
        propio = etiquetas == etiquetas[i]
        if propio.sum() <= 1:
            continue
        a = dist[i, propio & (np.arange(n) != i)].mean()
        b = min(dist[i, etiquetas == e].mean() for e in set(etiquetas) if e != etiquetas[i])
        s[i] = (b - a) / max(a, b) if max(a, b) > 0 else 0
    return s.mean()


def grupos_nco(cov: np.ndarray) -> np.ndarray:
    n = len(cov)
    corr, _ = _cov_a_corr(cov)
    dist = _distancia(corr)
    np.fill_diagonal(dist, 0)
    if n < 4:
        return np.arange(n)
    link = linkage(squareform(dist, checks=False), "ward")
    mejor, et_mejor = -2, None
    for k in range(2, max(3, n // 2 + 1)):
        et = fcluster(link, k, criterion="maxclust")
        if len(set(et)) < 2:
            continue
        s = _silueta(dist, et)
        if s > mejor:
            mejor, et_mejor = s, et
    return et_mejor if et_mejor is not None else np.ones(n, int)


def nco(mu: np.ndarray, cov: np.ndarray, tasa: float, peso_max: float) -> tuple[np.ndarray, list]:
    """Nested Clustered Optimization: optimiza dentro de cada grupo de activos parecidos y
    después entre grupos, tratando cada grupo como un solo activo."""
    n = len(mu)
    et = grupos_nco(cov)
    ids = sorted(set(et))
    W = np.zeros((n, len(ids)))
    for j, g in enumerate(ids):
        idx = np.where(et == g)[0]
        if len(idx) == 1:
            W[idx, j] = 1
        else:
            W[idx, j] = max_sharpe(mu[idx], cov[np.ix_(idx, idx)], tasa, 1.0)
    mu_g, cov_g = W.T @ mu, W.T @ cov @ W
    wg = max_sharpe(mu_g, cov_g, tasa, 1.0) if len(ids) > 1 else np.ones(1)
    return tope(W @ wg, peso_max), [int(x) for x in et]


# ------------------------------------------------------------------ 4) IPO (Butler y Kwon)

def _tendencia(X: np.ndarray, t: int, ventana: int = 252) -> np.ndarray:
    return X[t - ventana:t].mean(axis=0)


def ipo_entrenar(X: np.ndarray, desde: int, hasta: int, ventana: int = 252, paso: int = 5,
                 ridge: float = 1e-6) -> np.ndarray | None:
    """θ* = H⁻¹ d. Predicción por activo ŷ_i = θ_i · tendencia_i (cada activo usa solo su variable).
    Con z = V⁻¹ŷ/δ el costo realizado −zᵀy + δ/2 zᵀVz es cuadrático en θ:
    H = Σ diag(x) V⁻¹ diag(x),  d = Σ diag(x) V⁻¹ y  (δ se cancela)."""
    n = X.shape[1]
    H, d, usados = np.zeros((n, n)), np.zeros(n), 0
    for t in range(max(desde, ventana + 60), hasta - 1, paso):
        x = _tendencia(X, t, ventana)
        V = cov_ewma(X[max(0, t - 250):t])
        try:
            Vi = np.linalg.inv(V + np.eye(n) * 1e-10)
        except np.linalg.LinAlgError:
            continue
        D = np.diag(x)
        H += D @ Vi @ D
        d += D @ Vi @ X[t]
        usados += 1
    if usados < 20:
        return None
    return np.linalg.solve(H + np.eye(n) * ridge * np.trace(H) / n, d)


def ipo_pesos(X: np.ndarray, theta: np.ndarray, t: int, tasa: float, peso_max: float,
              ventana: int = 252) -> tuple[np.ndarray, np.ndarray]:
    mu = theta * _tendencia(X, t, ventana) * ANUAL
    V = cov_ewma(X[max(0, t - 250):t]) * ANUAL
    if np.all(mu <= tasa):
        return min_var(V, peso_max), mu
    return max_sharpe(mu, V, tasa, peso_max), mu


# ------------------------------------------------------------------ todos los métodos sobre una ventana

METODOS = ["Markowitz clásico", "Covarianza limpia", "Mín. varianza limpia", "HRP", "NCO", "IPO (experimental)"]
DESCRIPCION = {
    "Markowitz clásico": "Máximo Sharpe con medias y covarianzas históricas. Es el que se vuelve inestable.",
    "Covarianza limpia": "Máximo Sharpe con la covarianza sin ruido (Marchenko-Pastur). López de Prado et al.",
    "Mín. varianza limpia": "La de menor riesgo con la covarianza sin ruido: no usa retornos esperados, que son lo más difícil de estimar.",
    "HRP": "Hierarchical Risk Parity: agrupa activos parecidos y reparte riesgo sin invertir la covarianza.",
    "NCO": "Nested Clustered Optimization: optimiza dentro de cada grupo y después entre grupos.",
    "IPO (experimental)": "Butler y Kwon: predice retornos con la tendencia de 1 año ajustando el modelo para que la cartera rinda mejor, no para acertar el pronóstico.",
}


def pesos_metodos(R: pd.DataFrame, tasa: float, peso_max: float, X_largo: np.ndarray | None = None,
                  theta: np.ndarray | None = None, incluir_ipo: bool = True) -> dict:
    """Pesos de cada método usando la ventana R (retornos log diarios)."""
    mu = R.mean().values * ANUAL
    cov = np.cov(R.values, rowvar=False) * ANUAL
    cov_l, _ = covarianza_limpia(R)
    out = {
        "Markowitz clásico": max_sharpe(mu, cov, tasa, peso_max),
        "Covarianza limpia": max_sharpe(mu, cov_l, tasa, peso_max),
        "Mín. varianza limpia": min_var(cov_l, peso_max),
        "HRP": hrp(R, peso_max, cov_l),
        "NCO": nco(mu, cov_l, tasa, peso_max)[0],
    }
    if incluir_ipo and X_largo is not None and theta is not None:
        out["IPO (experimental)"] = ipo_pesos(X_largo, theta, len(X_largo), tasa, peso_max)[0]
    return out


# ------------------------------------------------------------------ backtest fuera de muestra

def costo_ida() -> float:
    from .config import CONFIG
    return CONFIG["comision_broker"] * (1 + CONFIG["iva_sobre_comision"]) + CONFIG["derechos_mercado"]


def _metricas(r: pd.Series, tasa: float) -> dict:
    eq = (1 + r).cumprod()
    años = len(r) / ANUAL
    cagr = eq.iloc[-1] ** (1 / años) - 1 if años > 0 else 0
    vol = r.std() * np.sqrt(ANUAL)
    from .riesgo import max_drawdown, sharpe_exceso
    dd = -max_drawdown(r)                       # con el capital inicial como primer pico
    sh = sharpe_exceso(r, tasa, ANUAL)          # misma definición de Sharpe que el analista quant
    return {"retorno": round(float(cagr) * 100, 2), "vol": round(float(vol) * 100, 2),
            "sharpe": round(sh, 2) if sh is not None else None,
            "max_dd": round(float(dd) * 100, 2), "total": round(float(eq.iloc[-1] - 1) * 100, 2)}


def backtest(R: pd.DataFrame, tasa: float, peso_max: float, pesos_actuales: np.ndarray,
             ventana: int = 504, cada: int = 21, minimo: int = 126) -> dict:
    """Walk-forward: cada `cada` ruedas recalcula los pesos SOLO con datos pasados
    (ventana móvil de hasta `ventana` ruedas), opera al día siguiente y cobra costos BYMA ida y vuelta."""
    X = R.values
    T, n = X.shape
    simples = np.expm1(X)
    con_ipo = T >= 504 + 3 * cada
    # con poca historia se arranca antes (6 meses de datos como mínimo para estimar)
    inicio = 504 if con_ipo else (252 if T >= 252 + 6 * cada else minimo)
    if T < inicio + 2 * cada:
        return {"error": f"Hace falta más historia en común entre tus activos para el backtest "
                         f"(hay {T} ruedas, se necesitan al menos {inicio + 2 * cada})."}
    nombres = [m for m in METODOS if con_ipo or not m.startswith("IPO")] + ["Partes iguales (1/N)", "Tus pesos de hoy"]
    c = costo_ida()
    w_act = {m: np.zeros(n) for m in nombres}
    ret = {m: [] for m in nombres}
    rot = {m: [] for m in nombres}
    theta, entreno = None, -10 ** 9
    for t in range(inicio, T, cada):
        ini = max(0, t - ventana)
        Rw = pd.DataFrame(X[ini:t])
        if con_ipo and (theta is None or t - entreno >= 252):
            theta, entreno = ipo_entrenar(X, 0, t), t
        nuevos = pesos_metodos(Rw, tasa, peso_max, X[:t], theta, incluir_ipo=con_ipo and theta is not None)
        nuevos["Partes iguales (1/N)"] = np.ones(n) / n
        nuevos["Tus pesos de hoy"] = pesos_actuales
        fin = min(T, t + cada)
        for m in nombres:
            w_obj = nuevos.get(m, w_act[m] if w_act[m].sum() else np.ones(n) / n)
            giro = np.abs(w_obj - w_act[m]).sum()
            rot[m].append(giro / 2)
            w = w_obj.copy()
            for k, dia in enumerate(range(t, fin)):
                r_dia = float(w @ simples[dia])
                if k == 0:
                    r_dia -= giro * c
                ret[m].append(r_dia)
                w = w * (1 + simples[dia])
                w = w / w.sum() if w.sum() > 0 else w
            w_act[m] = w
    fechas = list(R.index[inicio:inicio + len(ret[nombres[0]])])
    paso = max(1, len(fechas) // 260)
    res = []
    for m in nombres:
        r = pd.Series(ret[m], index=fechas)
        eq = (1 + r).cumprod() * 100
        met = _metricas(r, tasa)
        met.update({"nombre": m, "rotacion": round(float(np.mean(rot[m][1:]) * 100), 1) if len(rot[m]) > 1 else 0,
                    "curva": [round(float(x), 2) for x in eq.values[::paso]]})
        res.append(met)
    return {"desde": fechas[0].strftime("%Y-%m-%d"), "hasta": fechas[-1].strftime("%Y-%m-%d"),
            "fechas": [f.strftime("%Y-%m-%d") for f in fechas[::paso]], "metodos": res,
            "rebalanceo_dias": cada, "ventana_dias": ventana, "costo_ida_pct": round(c * 100, 3),
            "con_ipo": con_ipo,
            "theta_ipo": [round(float(x), 3) for x in theta] if theta is not None else None}


# ------------------------------------------------------------------ estabilidad (bootstrap)

def estabilidad(R: pd.DataFrame, tasa: float, peso_max: float, veces: int = 60, bloque: int = 21,
                semilla: int = 7) -> dict:
    """Remuestrea la historia por bloques de un mes y recalcula los pesos: cuanto menos se mueven,
    más confiable es el método."""
    rng = np.random.default_rng(semilla)
    T, n = R.shape
    nb = int(np.ceil(T / bloque))
    acumulado = {m: [] for m in METODOS if not m.startswith("IPO")}
    for _ in range(veces):
        idx = np.concatenate([np.arange(s, min(s + bloque, T)) for s in rng.integers(0, max(1, T - bloque), nb)])[:T]
        Rb = pd.DataFrame(R.values[idx])
        for m, w in pesos_metodos(Rb, tasa, peso_max, incluir_ipo=False).items():
            acumulado[m].append(w)
    out = []
    for m, ws in acumulado.items():
        A = np.array(ws)
        out.append({"nombre": m, "desvio_medio": round(float(A.std(axis=0).mean() * 100), 2),
                    "p10": [round(float(x) * 100, 1) for x in np.percentile(A, 10, axis=0)],
                    "p50": [round(float(x) * 100, 1) for x in np.percentile(A, 50, axis=0)],
                    "p90": [round(float(x) * 100, 1) for x in np.percentile(A, 90, axis=0)]})
    return {"veces": veces, "metodos": out, "tickers": list(R.columns)}
