"""Las cuentas de Aciertos: qué tan seguro es un porcentaje y cuánto habría rendido seguir los carteles. Funciones puras, sin red ni base.

Por qué no se usa un intervalo común: los 20 activos se mueven juntos y las señales de días seguidos miran casi los mismos días. Mil señales
así valen como unas pocas. El remuestreo toma bloques enteros de días seguidos, con todos los activos de esos días."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

BLOQUES_MINIMOS = 10          # menos de 10 períodos que no se pisan no alcanzan para un intervalo
PLAZOS_PROBADOS = 6           # se miran seis plazos a la vez: para afirmar algo se exige más (Bonferroni)
RUEDAS_ANIO = 252
MIN_RATIOS = 60               # ruedas de simulación para mostrar Sharpe, Sortino y Calmar


def bloques(n_fechas: int, ruedas: int) -> int:
    """Cuántos períodos completos que no se pisan entran en la muestra: el tamaño que de verdad cuenta."""
    return n_fechas // max(1, ruedas)


def intervalo(fechas, bien, sube, ruedas: int, veces: int = 5000, semilla: int = 20261226) -> dict | None:
    """Intervalos del porcentaje de aciertos y de su diferencia contra comprar siempre los mismos casos. None si no hay muestra.
    fechas: día de cada señal; bien: si acertó; sube: si el precio subió."""
    d = pd.DataFrame({"f": list(fechas), "b": np.asarray(bien, float), "s": np.asarray(sube, float)})
    g = d.groupby("f").agg(n=("b", "size"), b=("b", "sum"), s=("s", "sum")).sort_index()
    T, nb = len(g), bloques(len(g), ruedas)
    if nb < BLOQUES_MINIMOS:
        return None
    largo = min(max(ruedas, 5), T // 2)
    M = g.to_numpy(float)
    rng = np.random.default_rng(semilla)
    k = math.ceil(T / largo)
    ini = rng.integers(0, T, size=(veces, k))                          # bloques circulares: todos los días pesan igual
    idx = ((ini[:, :, None] + np.arange(largo)) % T).reshape(veces, -1)[:, :T]
    S = M[idx].sum(axis=1)
    tasa, dif = S[:, 1] / S[:, 0], (S[:, 1] - S[:, 2]) / S[:, 0]
    corr = 5 / PLAZOS_PROBADOS / 2
    q = lambda x, a: [round(float(v) * 100, 1) for v in np.percentile(x, [a, 100 - a])]  # noqa: E731
    c = q(dif, corr)
    return {"aciertos": q(tasa, 2.5), "diferencia": q(dif, 2.5), "diferencia_corregida": c, "bloques": nb, "largo": largo, "veces": veces,
            "lectura": "mejor que comprar siempre" if c[0] > 0 else "peor que comprar siempre" if c[1] < 0 else "no se distingue de comprar siempre"}


def simular(senales: pd.DataFrame, abre: pd.DataFrame, cierra: pd.DataFrame, costo_lado: float, dividendos: pd.DataFrame | None = None) -> dict:
    """La regla, fijada de antemano:
      - el capital se divide en partes iguales, una por activo de la lista;
      - COMPRAR: esa parte se compra; VENDER: se vende y queda en efectivo (sin interés); MANTENER: no se toca. Nunca se vende en corto;
      - la señal sale después del cierre y se ejecuta a la APERTURA de la rueda siguiente;
      - cada compra o venta paga `costo_lado` (comisión y diferencia entre puntas);
      - no se rebalancea entre partes.
    senales: fechas x activos con COMPRAR/MANTENER/VENDER. abre y cierra: precios ajustados por splits. dividendos: por acción, en la fecha ex."""
    act = [a for a in senales.columns if a in cierra.columns]
    dias = cierra.index[cierra.index > senales.index[0]] if len(senales) else cierra.index[:0]
    n = len(senales.columns)
    efectivo = {a: 1.0 / n for a in senales.columns}
    bruto_ef, acciones, bruto_ac = dict(efectivo), {a: 0.0 for a in act}, {a: 0.0 for a in act}
    orden: dict = {}
    neto, bruto, exp, movido, ops = [], [], [], 0.0, 0
    ultimo: dict = {}
    fs = list(senales.index)
    j = 0
    for t in dias:
        while j < len(fs) and fs[j] < t:                 # solo señales de días anteriores: nunca la de hoy
            orden.update({a: x for a, x in senales.iloc[j].items() if a in act and isinstance(x, str)})
            j += 1
        for a in act:
            o, c = abre.at[t, a] if t in abre.index and a in abre.columns else np.nan, cierra.at[t, a]
            dv = float(dividendos.at[t, a]) if dividendos is not None and a in dividendos.columns and t in dividendos.index and dividendos.at[t, a] == dividendos.at[t, a] else 0.0
            if dv and acciones[a]:                       # lo cobra quien la tenía antes de la fecha ex
                efectivo[a] += acciones[a] * dv
                bruto_ef[a] += bruto_ac[a] * dv
            x = orden.get(a)
            if x in ("COMPRAR", "VENDER") and np.isfinite(o) and o > 0:
                if x == "COMPRAR" and not acciones[a]:
                    movido += efectivo[a]
                    acciones[a], efectivo[a] = efectivo[a] * (1 - costo_lado) / o, 0.0
                    bruto_ac[a], bruto_ef[a] = bruto_ef[a] / o, 0.0
                    ops += 1
                elif x == "VENDER" and acciones[a]:
                    v = acciones[a] * o
                    movido += v
                    efectivo[a] += v * (1 - costo_lado)
                    bruto_ef[a] += bruto_ac[a] * o
                    acciones[a] = bruto_ac[a] = 0.0
                    ops += 1
                orden.pop(a)
            if np.isfinite(c) and c > 0:
                ultimo[a] = float(c)
        inv = sum(acciones[a] * ultimo.get(a, 0.0) for a in act)
        tot = inv + sum(efectivo.values())
        neto.append(tot)
        bruto.append(sum(bruto_ac[a] * ultimo.get(a, 0.0) for a in act) + sum(bruto_ef.values()))
        exp.append(inv / tot if tot else 0.0)
    eq = pd.Series(neto, index=dias, dtype=float)
    return {"neto": eq, "bruto": pd.Series(bruto, index=dias, dtype=float), "exposicion": float(np.mean(exp)) if exp else 0.0,
            "rotacion_anual": movido / (len(dias) / RUEDAS_ANIO) if len(dias) else 0.0, "operaciones": ops}


def comprar_y_mantener(abre: pd.DataFrame, cierra: pd.DataFrame, desde, costo_lado: float, dividendos: pd.DataFrame | None = None, universo=None) -> pd.Series:
    """La vara: el mismo capital, comprado entero en la primera apertura posible y nunca vendido. `universo`: la misma lista que la estrategia. El
    capital se parte entre toda la lista; la parte de un activo sin precios queda en efectivo, igual que en la estrategia."""
    s = pd.DataFrame("COMPRAR", index=[pd.Timestamp(desde)], columns=list(universo if universo is not None else cierra.columns))
    return simular(s, abre, cierra, costo_lado, dividendos)["neto"]


def metricas(eq: pd.Series) -> dict:
    """Rendimiento, peor caída y, con muestra suficiente, volatilidad y relaciones entre rendimiento y riesgo. Base 1 al empezar."""
    if not len(eq):
        return {"ruedas": 0}
    s = pd.concat([pd.Series([1.0]), eq.reset_index(drop=True)], ignore_index=True)
    r = s.pct_change().dropna()
    mdd = float((s / s.cummax() - 1).min())
    out = {"ruedas": len(eq), "rendimiento": round(float(s.iloc[-1] - 1) * 100, 2), "peor_caida": round(mdd * 100, 2), "volatilidad": None, "sharpe": None, "sortino": None, "calmar": None}
    if len(r) >= MIN_RATIOS and r.std() > 0:
        anual = float(s.iloc[-1]) ** (RUEDAS_ANIO / len(r)) - 1
        abajo = math.sqrt(float((r.clip(upper=0) ** 2).mean()))
        out.update(volatilidad=round(float(r.std()) * RUEDAS_ANIO ** .5 * 100, 1), sharpe=round(float(r.mean() / r.std()) * RUEDAS_ANIO ** .5, 2),
                   sortino=round(float(r.mean()) / abajo * RUEDAS_ANIO ** .5, 2) if abajo > 0 else None, calmar=round(anual / -mdd, 2) if mdd < 0 else None)
    return out
