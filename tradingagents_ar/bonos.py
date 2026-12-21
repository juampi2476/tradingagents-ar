"""Bonos: soberanos en dólares (Bonares y Globales 2029-2046) y bonos que ajustan por CER.

Para los soberanos en dólares la TIR, la duration, la paridad y el valor técnico se calculan acá con el flujo de
fondos de las condiciones de emisión (canje 2020) y el precio en dólares MEP de BYMA (especie D). Para los CER se
usa la TIR real que publica ArgentinaDatos (Docta Capital).

Convenciones (las de BYMA y la mayoría de los brokers):
  - precios cada 100 de valor nominal ORIGINAL; en BYMA el precio de los bonos en dólares ya INCLUYE los intereses
    corridos (precio sucio): la paridad es precio / valor técnico y la TIR se calcula sobre ese precio. Verificado
    contra Puente (dic. 2026): AE38 TIR 13,12 % vs 13,13 %, GD46 10,62 % vs 10,63 %, duration ±0,01;
  - liquidación a 24 h (próximo día hábil) para calcular intereses corridos y TIR;
  - intereses con base 30/360, pagos el 9 de enero y el 9 de julio;
  - TIR efectiva anual;
  - duration modificada en años = Macaulay / (1 + TIR/2) (pagos semestrales).
Es información, no una recomendación: verificá siempre en tu broker antes de operar.
"""
from __future__ import annotations

import datetime as dt
import time

from . import mercado_ar

AR = dt.timezone(dt.timedelta(hours=-3))

# ------------------------------------------------------------------ condiciones de emisión (canje 2020)
# cupón anual vigente DESDE cada fecha (el cupón se paga cada 9/1 y 9/7 sobre el saldo residual)
CUPONES = {
    "29": [("2020-09-04", 1.00)],
    "30": [("2020-09-04", 0.125), ("2021-07-09", 0.50), ("2023-07-09", 0.75), ("2027-07-09", 1.75)],
    "35": [("2020-09-04", 0.125), ("2021-07-09", 1.125), ("2022-07-09", 1.50), ("2023-07-09", 3.625),
           ("2024-07-09", 4.125), ("2027-07-09", 4.75), ("2028-07-09", 5.00)],
    "38": [("2020-09-04", 0.125), ("2021-07-09", 2.00), ("2022-07-09", 3.875), ("2023-07-09", 4.25),
           ("2024-07-09", 5.00)],
    "41": [("2020-09-04", 0.125), ("2021-07-09", 2.50), ("2022-07-09", 3.50), ("2029-07-09", 4.875)],
    "46": [("2020-09-04", 0.125), ("2021-07-09", 1.125), ("2022-07-09", 1.50), ("2023-07-09", 3.625),
           ("2024-07-09", 4.125), ("2027-07-09", 4.375), ("2028-07-09", 5.00)],
}


def _semestres(desde: str, hasta: str) -> list[dt.date]:
    d, h = dt.date.fromisoformat(desde), dt.date.fromisoformat(hasta)
    out = []
    while d <= h:
        out.append(d)
        d = dt.date(d.year + (d.month == 7), 1 if d.month == 7 else 7, 9)
    return out


def _amortizaciones(serie: str) -> dict[dt.date, float]:
    """Amortización (cada 100 de VN original) por fecha."""
    if serie == "29":
        return {f: 10.0 for f in _semestres("2025-01-09", "2029-07-09")}
    if serie == "30":
        return {dt.date(2024, 7, 9): 4.0, **{f: 8.0 for f in _semestres("2025-01-09", "2030-07-09")}}
    if serie == "35":
        return {f: 10.0 for f in _semestres("2031-01-09", "2035-07-09")}
    if serie == "38":
        fs = _semestres("2027-07-09", "2038-01-09")
        return {f: 100 / len(fs) for f in fs}
    if serie == "41":
        fs = _semestres("2028-01-09", "2041-07-09")
        return {f: 100 / len(fs) for f in fs}
    fs = _semestres("2025-01-09", "2046-07-09")       # 46
    return {f: 100 / len(fs) for f in fs}


# ticker de BYMA -> (serie, ley, nombre)
SOBERANOS = {
    "AL29": ("29", "Argentina", "Bonar 2029"), "GD29": ("29", "Nueva York", "Global 2029"),
    "AL30": ("30", "Argentina", "Bonar 2030"), "GD30": ("30", "Nueva York", "Global 2030"),
    "AL35": ("35", "Argentina", "Bonar 2035"), "GD35": ("35", "Nueva York", "Global 2035"),
    "AE38": ("38", "Argentina", "Bonar 2038"), "GD38": ("38", "Nueva York", "Global 2038"),
    "AL41": ("41", "Argentina", "Bonar 2041"), "GD41": ("41", "Nueva York", "Global 2041"),
    "GD46": ("46", "Nueva York", "Global 2046"),
}


def _cupon(serie: str, fecha: dt.date) -> float:
    """Cupón anual (%) que devenga el período que empieza en `fecha`."""
    vig = 0.0
    for desde, c in CUPONES[serie]:
        if dt.date.fromisoformat(desde) <= fecha:
            vig = c
    return vig


def _d360(a: dt.date, b: dt.date) -> int:
    d1, d2 = min(a.day, 30), b.day
    if d1 == 30 and d2 == 31:
        d2 = 30
    return (b.year - a.year) * 360 + (b.month - a.month) * 30 + (d2 - d1)


def flujos(serie: str) -> list[dict]:
    """Todos los pagos del bono, cada 100 de VN original: fecha, interés, amortización, total y residual previo."""
    amort = _amortizaciones(serie)
    fin = max(amort)
    fechas = _semestres("2021-01-09", fin.isoformat())
    residual, out, anterior = 100.0, [], dt.date(2020, 9, 4)
    for f in fechas:
        cup = _cupon(serie, anterior if anterior > dt.date(2020, 9, 4) else dt.date(2020, 9, 4))
        interes = residual * cup / 100 * _d360(anterior, f) / 360
        a = amort.get(f, 0.0)
        out.append({"fecha": f, "interes": interes, "amortizacion": a, "total": interes + a, "residual_previo": residual,
                    "cupon": cup})
        residual -= a
        anterior = f
    return out


def _habil_siguiente(d: dt.date) -> dt.date:
    d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def metricas(ticker: str, precio: float, hoy: dt.date | None = None) -> dict | None:
    """TIR, duration, paridad y valor técnico de un soberano en dólares, con su precio de BYMA en USD cada 100 VN
    original (precio sucio: ya incluye los intereses corridos)."""
    if ticker not in SOBERANOS or not precio or precio <= 0:
        return None
    serie, ley, nombre = SOBERANOS[ticker]
    liq = _habil_siguiente(hoy or dt.datetime.now(AR).date())
    fl = flujos(serie)
    futuros = [f for f in fl if f["fecha"] > liq]
    if not futuros:
        return None
    previos = [f for f in fl if f["fecha"] <= liq]
    ultimo = previos[-1]["fecha"] if previos else dt.date(2020, 9, 4)
    residual = futuros[0]["residual_previo"]
    cupon = _cupon(serie, ultimo)
    corridos = residual * cupon / 100 * _d360(ultimo, liq) / 360
    sucio = precio
    t = [(f["fecha"] - liq).days / 365.0 for f in futuros]
    c = [f["total"] for f in futuros]

    def vp(r):
        return sum(ci / (1 + r) ** ti for ci, ti in zip(c, t))

    lo, hi = -0.5, 5.0                     # TIR por bisección (el VP baja cuando sube la tasa)
    if not (vp(hi) <= sucio <= vp(lo)):
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        if vp(mid) > sucio:
            lo = mid
        else:
            hi = mid
    tir = (lo + hi) / 2
    pesos = [ci / (1 + tir) ** ti for ci, ti in zip(c, t)]
    macaulay = sum(p * ti for p, ti in zip(pesos, t)) / sum(pesos)
    semestral = (1 + tir) ** 0.5 - 1
    tecnico = residual + corridos
    prox = futuros[0]
    return {
        "ticker": ticker, "nombre": nombre, "ley": ley, "serie": serie, "vence": max(f["fecha"] for f in fl).isoformat(),
        "precio_usd": round(precio, 2), "tir": round(tir * 100, 2), "duration": round(macaulay / (1 + semestral), 2),
        "macaulay": round(macaulay, 2), "residual": round(residual, 2), "corridos": round(corridos, 3),
        "precio_limpio": round(precio - corridos, 2),
        "valor_tecnico": round(tecnico, 2), "paridad": round(precio / tecnico * 100, 1),
        "cupon": cupon, "current_yield": round(cupon * residual / precio, 2),
        "proximo_pago": {"fecha": prox["fecha"].isoformat(), "interes": round(prox["interes"], 4),
                         "amortizacion": round(prox["amortizacion"], 4), "total": round(prox["total"], 4)},
        "flujos": [{"fecha": f["fecha"].isoformat(), "interes": round(f["interes"], 4),
                    "amortizacion": round(f["amortizacion"], 4), "total": round(f["total"], 4)} for f in futuros],
    }


# ------------------------------------------------------------------ CER

def _cer(hoy: dt.date) -> list[dict]:
    datos = mercado_ar._get(f"{mercado_ar.AD}/finanzas/bonos-cer", ttl=3) or {}
    bonos = datos.get("bonos", []) if isinstance(datos, dict) else []
    out = []
    for b in bonos:
        try:
            tk = str(b["ticker"]).upper()
            if tk.endswith("D") and tk[:-1] in {str(x.get("ticker", "")).upper() for x in bonos}:
                continue                               # especie en dólares de un bono en pesos
            v = dt.date.fromisoformat(str(b["fechaVencimiento"])[:10])
            dias = (v - hoy).days
            tir = b.get("tirPorcentaje")
            if dias <= 0 or tir is None or not -20 < float(tir) < 60:
                continue
            tir = float(tir)
            cero = tk.startswith(("TZX", "X"))          # Boncer cero cupón (pagan todo al vencimiento)
            out.append({"ticker": tk, "vence": v.isoformat(), "dias": dias, "precio": b.get("precioArs"),
                        "tir": round(tir, 2), "volumen": float(b.get("volumen") or 0),
                        "duration": round(dias / 365 / (1 + tir / 100), 2) if cero else None,
                        "cero_cupon": cero})
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda b: b["dias"])
    return out


# ------------------------------------------------------------------ todo junto

def panel(hoy: dt.date | None = None) -> dict:
    hoy = hoy or dt.datetime.now(AR).date()
    vivo = mercado_ar._live("arg_bonds") or {}
    sob = []
    for tk in SOBERANOS:
        d = vivo.get(tk + "D") or {}
        pesos = vivo.get(tk) or {}
        precio = float(d.get("c") or d.get("px_bid") or 0)
        m = metricas(tk, precio, hoy)
        if not m:
            continue
        m.update(var_dia=d.get("pct_change"), precio_ars=pesos.get("c"), var_dia_ars=pesos.get("pct_change"),
                 volumen_ars=float(pesos.get("v") or 0), mep_implicito=round(float(pesos["c"]) / precio, 2)
                 if pesos.get("c") and precio else None)
        sob.append(m)
    sob.sort(key=lambda m: (m["ley"] != "Nueva York", m["duration"]))
    rp = None
    try:
        from .datos import macro
        s = macro.riesgo_pais()
        if s is not None and len(s):
            rp = {"valor": float(s.iloc[-1]), "fecha": s.index[-1].strftime("%Y-%m-%d")}
    except Exception:  # noqa: BLE001
        pass
    # diferencia de TIR entre ley Nueva York y ley argentina para el mismo año (el "premio" por la ley)
    pares = []
    por = {(m["serie"], m["ley"]): m for m in sob}
    for serie in ("29", "30", "35", "38", "41"):
        ny, ar = por.get((serie, "Nueva York")), por.get((serie, "Argentina"))
        if ny and ar:
            pares.append({"serie": "20" + serie, "global": ny["ticker"], "bonar": ar["ticker"],
                          "diferencia_tir": round(ar["tir"] - ny["tir"], 2)})
    try:
        from .renta_fija import letras
        fija = letras()
    except Exception:  # noqa: BLE001
        fija = []
    return {"soberanos": sob, "cer": _cer(hoy), "tasa_fija": fija, "pares_ley": pares, "riesgo_pais": rp,
            "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M"),
            "fuentes": "Precios: BYMA vía data912 (con demora). TIR CER: ArgentinaDatos (Docta Capital). "
                       "Soberanos en dólares: cálculo propio con las condiciones de emisión."}


_CACHE: dict = {}


def obtener(ttl: float = 600) -> dict:
    previo = _CACHE.get("panel")
    if previo and time.time() - previo[0] < ttl:
        return previo[1]
    datos = panel()
    if datos["soberanos"] or datos["cer"]:
        _CACHE["panel"] = (time.time(), datos)
    return datos


# ------------------------------------------------------------------ mapa de calor de bonos

PROVINCIAS = {"PBA": "Buenos Aires", "CO": "Córdoba", "BDC": "CABA", "NDG": "Neuquén", "SFD": "Santa Fe",
              "PM": "Mendoza", "ER": "Entre Ríos", "CHU": "Chubut", "SJO": "San Juan"}


def sector_bono(tk: str, cer: set[str]) -> str:
    if tk in SOBERANOS:
        return "Soberanos USD · ley NY" if tk.startswith("GD") else "Soberanos USD · ley argentina"
    if tk in cer or tk.startswith(("TZX", "TX", "DIC", "PAR", "CUAP", "DIP", "PAP")):
        return "Ajustan por CER"
    if tk.startswith("TZV") or (len(tk) == 5 and tk[0] == "D" and tk[1:3].isdigit()):
        return "Dólar linked"
    if tk[:2] in ("AO", "AN") and tk[2:4].isdigit():
        return "Otros soberanos en dólares"
    if tk.startswith("TM"):
        return "Tasa variable (TAMAR)"
    if tk.startswith("BPO") or tk.startswith("BP"):
        return "BOPREAL (BCRA)"
    if tk.startswith("TVP"):
        return "Cupones PBI"
    if tk.startswith(("S", "T")) and any(ch.isdigit() for ch in tk):
        return "Tasa fija (LECAP / BONCAP)"
    if tk.startswith(tuple(PROVINCIAS)):
        return "Provinciales"
    return "Otros"


def filas_mapa() -> list[dict]:
    """Filas para el mapa de calor: bonos y letras en pesos de BYMA, con su variación del día."""
    bonos = mercado_ar._live("arg_bonds") or {}
    letras = mercado_ar._live("arg_notes") or {}
    todos = {**letras, **bonos}
    hoy = dt.datetime.now(AR).date()
    cer = {b["ticker"] for b in _cer(hoy)}
    out = []
    for tk, x in todos.items():
        tk = str(tk or "").upper()
        if not tk or (tk[-1] in "CD" and tk[:-1] in todos):
            continue                                       # especie en dólares (MEP o cable) de otro bono
        precio, pct, monto = x.get("c"), x.get("pct_change"), float(x.get("v") or 0)
        if not precio or pct is None or monto <= 0:
            continue
        nombre = SOBERANOS[tk][2] if tk in SOBERANOS else tk
        out.append({"ticker": tk, "nombre": nombre, "sector": sector_bono(tk, cer), "pct": round(float(pct), 2),
                    "precio": round(float(precio), 2), "monto": round(monto)})
    out.sort(key=lambda r: -r["monto"])
    return out[:120]
