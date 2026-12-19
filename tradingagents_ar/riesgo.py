"""Modelos de riesgo de MesaRisk (versión integrada a TradingAgents-AR).

Cada función indica de qué paper sale. Lo que no sale de un paper está marcado como EXTENSIÓN.

- Politis, D. y Romano, J. (1994). The Stationary Bootstrap. JASA 89(428).
- Glasserman, P., Heidelberger, P. y Shahabuddin, P. (2000). Variance Reduction Techniques for
  Estimating Value-at-Risk. Management Science 46(10).
- Glasserman, P., Heidelberger, P. y Shahabuddin, P. (2002). Portfolio Value-at-Risk with
  Heavy-Tailed Risk Factors. Mathematical Finance 12(3).
- Rockafellar, R. T. y Uryasev, S. (2000). Optimization of Conditional Value-at-Risk. J. of Risk 2(3).
- Chekhlov, A., Uryasev, S. y Zabarankin, M. (2003/2005). Drawdown Measure in Portfolio Optimization.
- Breuer, T., Jandačka, M., Rheinberger, K. y Summer, M. (2009). How to Find Plausible, Severe,
  and Useful Stress Scenarios. International Journal of Central Banking 5(3).
- Kupiec, P. (1995) y Christoffersen, P. (1998): tests de backtesting de VaR (citados por el pedido
  del usuario; no estaban entre los papers adjuntos).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import optimize, stats

SEM = 52


# ------------------------------------------------------------------ generadores de escenarios

def indices_bootstrap(T: int, H: int, n: int, bloque: float, rng) -> np.ndarray:
    """Politis y Romano (1994): bloques de largo geométrico con media `bloque`, circulares."""
    p = 1.0 / bloque
    idx = np.empty((n, H), dtype=np.int32)
    idx[:, 0] = rng.integers(0, T, n)
    for h in range(1, H):
        salto = rng.random(n) < p
        idx[:, h] = np.where(salto, rng.integers(0, T, n), (idx[:, h - 1] + 1) % T)
    return idx


def ajustar_t(Xlog: np.ndarray) -> float:
    """Grados de libertad de una t multivariada por máxima verosimilitud (Glasserman et al. 2002
    modelan los factores con t multivariada). Con media y dispersión fijas, d² = Mahalanobis
    al cuadrado sigue k·F(k, ν); se maximiza en ν."""
    T, k = Xlog.shape
    m = Xlog.mean(0)
    S = np.cov(Xlog, rowvar=False)
    if k == 1:
        S = np.atleast_2d(S)
    Si = np.linalg.pinv(S)
    d2 = np.einsum("ij,jk,ik->i", Xlog - m, Si, Xlog - m)
    mejor, nu_m = -np.inf, 30.0
    for nu in np.concatenate([np.arange(2.5, 10, 0.25), np.arange(10, 60, 2)]):
        # dispersión de la t con la misma covarianza: Σ_t = S (ν-2)/ν
        esc = (nu - 2) / nu
        ll = (stats.f.logpdf(d2 / esc / k, k, nu) - np.log(esc * k)).sum()
        if ll > mejor:
            mejor, nu_m = ll, float(nu)
    return nu_m


def generar(modelo: str, Xs: np.ndarray, n: int, H: int, rng, bloque: float = 8.0, nu: float | None = None,
            lote: int = 1000):
    """Genera escenarios semanales de retornos SIMPLES de los activos, por lotes de trayectorias.
    bootstrap: Politis-Romano sobre la historia real.
    normal: log-retornos normales multivariados iid (movimiento browniano geométrico).
    t: log-retornos t multivariados (colas pesadas, Glasserman et al. 2002): X = m + Z·sqrt(ν/Y)."""
    T, k = Xs.shape
    Xl = np.log1p(Xs)
    m, S = Xl.mean(0), np.cov(Xl, rowvar=False).reshape(k, k)
    L = np.linalg.cholesky(S + np.eye(k) * 1e-12)
    for i0 in range(0, n, lote):
        b = min(lote, n - i0)
        if modelo == "bootstrap":
            idx = indices_bootstrap(T, H, b, bloque, rng)
            yield Xs[idx]
        elif modelo == "normal":
            Z = rng.standard_normal((b, H, k)) @ L.T
            yield np.expm1(m + Z)
        elif modelo == "t":
            Z = rng.standard_normal((b, H, k)) @ L.T * np.sqrt((nu - 2) / nu)
            Y = rng.chisquare(nu, (b, H, 1))
            yield np.expm1(m + Z * np.sqrt(nu / Y))
        else:
            raise ValueError(modelo)


# ------------------------------------------------------------------ métricas

def var_cvar(perdidas: np.ndarray, beta: float = 0.95) -> tuple[float, float]:
    """Rockafellar y Uryasev (2000): VaR = cuantil β de la pérdida; CVaR = α + E[(L-α)⁺]/(1-β),
    que con escenarios equiprobables es el promedio de la cola por encima del VaR."""
    a = float(np.quantile(perdidas, beta))
    cvar = a + float(np.maximum(perdidas - a, 0).mean()) / (1 - beta)
    return a, cvar


def cdar(dd: np.ndarray, alfa: float = 0.95) -> float:
    """Chekhlov, Uryasev y Zabarankin: Conditional Drawdown = promedio del peor (1-α) de los
    drawdowns (sobre todas las fechas y todos los escenarios). α→1 da el drawdown máximo y α→0 el
    drawdown promedio."""
    x = dd.ravel()
    return var_cvar(x, alfa)[1]


# ------------------------------------------------------------------ métricas comunes a todo el sistema

TOL_VAR = 1e-12


def max_drawdown(r) -> float:
    """Máxima caída de una serie de retornos simples, con el capital inicial (1) como primer pico."""
    r = np.asarray(pd.Series(r).dropna(), float)
    if len(r) == 0:
        return float("nan")
    eq = np.concatenate([[1.0], np.cumprod(1 + r)])
    return float((1 - eq / np.maximum.accumulate(eq)).max())


def sharpe_exceso(r, tasa_anual: float, periodos: int) -> float | None:
    """Sharpe anualizado con la MISMA definición que el analista quant: media / desvío (ddof=1) del retorno
    en exceso de la tasa libre del período, × √periodos. Serie constante: None."""
    r = np.asarray(pd.Series(r).dropna(), float)
    if len(r) < 2:
        return None
    rf = (1 + tasa_anual) ** (1 / periodos) - 1
    x = r - rf
    sd = x.std(ddof=1)
    return float(x.mean() / sd * np.sqrt(periodos)) if sd > TOL_VAR else None


def drawdowns(indice: np.ndarray) -> np.ndarray:
    """Caída desde el máximo previo de un índice que arrancó en 1 (el capital inicial cuenta como pico):
    un índice [0,8; 0,8] tiene caídas [20 %, 20 %]."""
    indice = np.asarray(indice, float)
    pico = np.maximum.accumulate(np.maximum(indice, 1.0) if indice.ndim == 1 else
                                 np.concatenate([np.ones(indice.shape[:-1] + (1,)), indice], axis=-1), axis=-1)
    if indice.ndim > 1:
        pico = pico[..., 1:]
    return 1 - indice / pico


# ------------------------------------------------------------------ importance sampling para VaR (cartera lineal)

def var_is(m: np.ndarray, S: np.ndarray, w: np.ndarray, beta: float, nu: float | None, n: int, rng) -> dict:
    """Glasserman, Heidelberger y Shahabuddin (2000): importance sampling para la probabilidad de
    pérdidas grandes. Con una cartera lineal (CEDEARs y acciones, sin opciones) la aproximación
    delta-gamma es exacta con gamma = 0, y el cambio de medida óptimo es correr la media de los
    factores en la dirección de la pérdida. Para la t (2002) se aplica condicionando en la variable
    chi-cuadrado. Se estima P(L > VaR) y se compara contra Monte Carlo simple con la misma n.
    Retorna el VaR (exacto para normal/t lineales) y la reducción de varianza lograda."""
    k = len(w)
    sp = float(np.sqrt(w @ S @ w))
    mp = float(w @ m)
    if nu is None:
        q = -(mp + sp * stats.norm.ppf(1 - beta))  # pérdida (positiva)
    else:
        esc = np.sqrt((nu - 2) / nu)
        q = -(mp + sp * esc * stats.t.ppf(1 - beta, nu))
    L = np.linalg.cholesky(S + np.eye(k) * 1e-12)
    a = L.T @ w  # pérdida = -(mp + a·Z·s), Z estándar
    dirn = -a / np.linalg.norm(a)
    # simple
    Z = rng.standard_normal((n, k))
    s = np.sqrt(nu / rng.chisquare(nu, n)) * np.sqrt((nu - 2) / nu) if nu else np.ones(n)
    loss = -(mp + (Z @ a) * s)
    ind = (loss > q).astype(float)
    p_mc, se_mc = ind.mean(), ind.std() / np.sqrt(n)
    na = float(np.linalg.norm(a))
    if nu is None:
        # IS: correr la media de Z en la dirección de pérdida hasta el umbral
        mu_is = dirn * (q + mp) / na
        Z2 = rng.standard_normal((n, k)) + mu_is
        lr = np.exp(-Z2 @ mu_is + 0.5 * mu_is @ mu_is)  # razón de verosimilitud
        est = (-(mp + Z2 @ a) > q) * lr
    else:
        # t: (1) condicionar en la chi-cuadrado Y: dado Y, P(pérdida > q) = Φ(-(q+mp)/(|a|·s)) exacto;
        # (2) importance sampling sobre Y (cambio de escala de la chi-cuadrado, como en Glasserman et
        # al. 2002), para que salgan más seguido los Y chicos que producen las pérdidas grandes.
        c = np.sqrt((nu - 2) / nu)
        def _est(lam, Y):
            lr_ = lam ** (nu / 2) * np.exp(-Y / 2 * (1 - 1 / lam))
            return stats.norm.cdf(-(q + mp) / (na * np.sqrt(nu / Y) * c)) * lr_
        # escala de la chi-cuadrado elegida con una corrida piloto chica (mínima varianza)
        lam = min((0.1, 0.2, 0.3, 0.4, 0.6, 1.0), key=lambda l: _est(l, rng.gamma(nu / 2, 2 * l, 2000)).var())
        Y = rng.gamma(nu / 2, 2 * lam, n)
        est = _est(lam, Y)
    p_is, se_is = est.mean(), est.std() / np.sqrt(n)
    return {"var": float(q), "p_objetivo": 1 - beta, "p_mc": float(p_mc), "se_mc": float(se_mc),
            "p_is": float(p_is), "se_is": float(se_is),
            "reduccion_varianza": float((se_mc / se_is) ** 2) if se_is > 0 else None}


# ------------------------------------------------------------------ cartera de mínimo CVaR (programa lineal)

def min_cvar(escenarios: np.ndarray, mu: np.ndarray, lo: np.ndarray, hi: np.ndarray, beta: float = 0.95,
             ret_min: float | None = None) -> np.ndarray | None:
    """Rockafellar y Uryasev (2000), formulación lineal con q escenarios y_k:
    min α + 1/(q(1-β)) Σ u_k  s.a.  u_k ≥ 0,  xᵀy_k + α + u_k ≥ 0,  Σx = 1,  lo ≤ x ≤ hi,  μᵀx ≥ R."""
    q, n = escenarios.shape
    c = np.concatenate([np.zeros(n), [1.0], np.full(q, 1 / (q * (1 - beta)))])
    # -(y_k x) - α - u_k ≤ 0
    A = np.hstack([-escenarios, -np.ones((q, 1)), -np.eye(q)])
    b = np.zeros(q)
    if ret_min is not None:
        A = np.vstack([A, np.concatenate([-mu, [0.0], np.zeros(q)])])
        b = np.append(b, -ret_min)
    Aeq = np.concatenate([np.ones(n), [0.0], np.zeros(q)])[None, :]
    bounds = [(float(l), float(h)) for l, h in zip(lo, hi)] + [(None, None)] + [(0, None)] * q
    r = optimize.linprog(c, A_ub=A, b_ub=b, A_eq=Aeq, b_eq=[1.0], bounds=bounds, method="highs")
    if not r.success:
        return None
    x = np.clip(r.x[:n], 0, None)
    return x / x.sum()


# ------------------------------------------------------------------ escenarios de estrés plausibles

def breuer(m: np.ndarray, S: np.ndarray, w: np.ndarray, tickers: list, k: float | None = None,
           umbral: float | None = None, nivel: float = 0.99) -> dict:
    """Breuer et al. (2009): la pérdida máxima dentro de la región de plausibilidad
    {x : (x-m)ᵀS⁻¹(x-m) ≤ k²}. Para una cartera lineal el peor escenario es
    x* = m - k·S w / sqrt(wᵀSw) y la pérdida máxima es -wᵀm + k·sqrt(wᵀSw).
    El radio k sale del cuantil chi-cuadrado con tantos grados de libertad como factores.
    Stress inverso: el escenario MÁS plausible (menor Mahalanobis) que produce una pérdida ≥ umbral:
    x = m - (umbral + wᵀm)/(wᵀSw) · S w, con plausibilidad k = (umbral + wᵀm)/sqrt(wᵀSw)."""
    n = len(w)
    sp = float(np.sqrt(w @ S @ w))
    if k is None:
        k = float(np.sqrt(stats.chi2.ppf(nivel, n)))
    x = m - k * (S @ w) / sp
    out = {"k": round(k, 2), "nivel": nivel, "perdida_max": round(float(-np.expm1(-(-(w @ m) + k * sp))) * 100, 1),
           "escenario": [{"ticker": t, "mov": round(float(np.expm1(v)) * 100, 1)} for t, v in zip(tickers, x)]}
    if umbral is not None:
        kk = (umbral + float(w @ m)) / sp
        xr = m - (umbral + float(w @ m)) / sp ** 2 * (S @ w)
        out["inverso"] = {"umbral": round(umbral * 100, 1), "k": round(float(kk), 2),
                          # probabilidad de que un escenario sea al menos así de "extraño" (χ² con n gl)
                          "prob_region": round(float(1 - stats.chi2.cdf(kk ** 2, n)) * 100, 4),
                          # probabilidad de perder al menos el umbral en el período (normal)
                          "prob_perdida": round(float(stats.norm.sf(kk)) * 100, 3),
                          "escenario": [{"ticker": t, "mov": round(float(np.expm1(v)) * 100, 1)} for t, v in zip(tickers, xr)]}
    return out


# ------------------------------------------------------------------ validación de VaR

def kupiec(excepciones: int, n: int, p: float) -> dict:
    """Test de proporción de fallas (POF): ¿la frecuencia de excepciones coincide con p?"""
    x = excepciones
    if n == 0:
        return {}
    ph = x / n
    ll0 = (n - x) * np.log(1 - p) + x * np.log(p)
    ll1 = (n - x) * np.log(1 - ph) + x * np.log(ph) if 0 < x < n else 0.0
    lr = -2 * (ll0 - ll1)
    return {"lr": round(float(lr), 3), "p_valor": round(float(1 - stats.chi2.cdf(lr, 1)), 3)}


def christoffersen(hits: np.ndarray) -> dict:
    """Test de independencia: ¿las excepciones vienen en rachas?"""
    h = hits.astype(int)
    n00 = n01 = n10 = n11 = 0
    for a, b in zip(h[:-1], h[1:]):
        if a == 0 and b == 0: n00 += 1
        elif a == 0 and b == 1: n01 += 1
        elif a == 1 and b == 0: n10 += 1
        else: n11 += 1
    pi0 = n01 / (n00 + n01) if n00 + n01 else 0
    pi1 = n11 / (n10 + n11) if n10 + n11 else 0
    pi = (n01 + n11) / max(1, n00 + n01 + n10 + n11)

    def ll(p, a, b):
        return (a * np.log(1 - p) if a and p < 1 else 0) + (b * np.log(p) if b and p > 0 else 0)
    lr = -2 * (ll(pi, n00 + n10, n01 + n11) - ll(pi0, n00, n01) - ll(pi1, n10, n11))
    return {"lr": round(float(lr), 3), "p_valor": round(float(1 - stats.chi2.cdf(lr, 1)), 3)}


_NU_GRID = np.concatenate([np.arange(2.5, 10, 0.25), np.arange(10, 62, 2)])


def nu_univariado(x: np.ndarray) -> float:
    """Grados de libertad de una t (con la misma varianza que la muestra) por máxima verosimilitud
    en una grilla: es lo mismo que stats.t.fit con media y varianza fijas, pero cien veces más rápido."""
    z = (x - x.mean()) / x.std(ddof=1)
    nu = _NU_GRID[:, None]
    esc = np.sqrt((nu - 2) / nu)
    ll = (stats.t.logpdf(z[None, :] / esc, nu) - np.log(esc)).sum(axis=1)
    return float(_NU_GRID[int(np.argmax(ll))])


def validar_var(Rc: pd.DataFrame, w: np.ndarray, ventana: int = 104, betas=(0.95, 0.99)) -> dict:
    """Walk-forward: cada semana estima el VaR semanal con los 2 años anteriores (histórico,
    normal y t) y cuenta cuántas veces la pérdida real lo superó."""
    rp = Rc.values @ w
    T = len(rp)
    if T < ventana + 52:
        return {"error": "Hace falta más historia para validar el VaR."}
    ts = range(ventana, T)
    vent = np.lib.stride_tricks.sliding_window_view(rp, ventana)[: T - ventana]  # ventana anterior a cada t
    lg = np.log1p(vent)
    mu_, sd = lg.mean(1), lg.std(1, ddof=1)
    nus = np.empty(len(vent))
    for j in range(0, len(vent), 26):  # la t se re-estima cada medio año
        nus[j:j + 26] = nu_univariado(lg[j])
    real = -rp[ventana:]
    out = {"histórico": {}, "normal": {}, "t": {}}
    for beta in betas:
        vars_ = {"histórico": -np.quantile(vent, 1 - beta, axis=1),
                 "normal": -np.expm1(mu_ + sd * stats.norm.ppf(1 - beta)),
                 "t": -np.expm1(mu_ + sd * np.sqrt((nus - 2) / nus) * stats.t.ppf(1 - beta, nus))}
        for modelo, var in vars_.items():
            hits = real > var
            x, n = int(hits.sum()), len(hits)
            k1, c1 = kupiec(x, n, 1 - beta), christoffersen(hits)
            out[modelo][str(beta)] = {"excepciones": x, "esperadas": round(n * (1 - beta), 1), "semanas": n,
                                      "kupiec": k1, "christoffersen": c1,
                                      "aprobado": bool(k1.get("p_valor", 0) > 0.05 and c1.get("p_valor", 0) > 0.05)}
    return out
