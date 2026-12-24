"""El puntaje de los bonos y las letras: las mismas reglas de puntaje.py (0 a 100, cuentas fijas, la IA solo explica) con las
preguntas que importan en renta fija: cuánto paga (TIR), si lo van a pagar, cuándo se cobra y cómo viene el precio.

Los pesos y las escalas son criterio propio, no salen de una prueba histórica: la página lo dice en "Cómo calculamos"."""
from __future__ import annotations

import datetime as dt
import math

import pandas as pd

from .. import bonos
from . import puntaje as S
from .puntaje import _tabla

COSTO = 0.6                  # % ida y vuelta en BYMA
PLAZOS = {"1m": ("1 mes", 30), "3m": ("3 meses", 91), "6m": ("6 meses", 182), "1a": ("1 año", 365), "venc": ("Hasta que vence", None)}
PARTES = {"tir": "TIR", "pago": "¿Te van a pagar?", "tiempo": "Cuándo cobrás", "precio": "El precio", "alternativas": "Contra otras opciones"}
# en plazos cortos manda el precio (que sigue al riesgo país); si se guarda hasta el final, lo único que importa es cuánto paga y si pagan
PESOS_USD = {"1m": {"tir": 15, "pago": 35, "tiempo": 5, "precio": 45}, "3m": {"tir": 20, "pago": 35, "tiempo": 10, "precio": 35},
             "6m": {"tir": 25, "pago": 40, "tiempo": 10, "precio": 25}, "1a": {"tir": 30, "pago": 40, "tiempo": 15, "precio": 15},
             "venc": {"tir": 35, "pago": 50, "tiempo": 15}}
PESOS_ARS = {"1m": {"tir": 20, "alternativas": 30, "pago": 35, "tiempo": 15}, "3m": {"tir": 25, "alternativas": 30, "pago": 30, "tiempo": 15},
             "6m": {"tir": 30, "alternativas": 30, "pago": 25, "tiempo": 15}, "1a": {"tir": 30, "alternativas": 30, "pago": 25, "tiempo": 15},
             "venc": {"tir": 30, "alternativas": 30, "pago": 25, "tiempo": 15}}
FRASES = {"tir": ("paga una buena TIR", "paga una TIR baja"), "pago": ("hay más señales buenas que malas sobre si la Argentina va a pagar", "hay dudas de que la Argentina pague"),
          "tiempo": ("devuelve la plata bastante rápido", "tarda en devolver la plata"), "precio": ("el precio viene en suba", "el precio viene en baja"),
          "alternativas": ("le gana a otras opciones en pesos", "rinde menos que otras opciones en pesos")}


def _p(x, nd=1, signo=True) -> str:          # 13,45 se muestra 13,5 igual que en la pantalla (Python redondeaba a 13,4)
    return S._p(x + math.copysign(1e-9, x), nd, signo)


def _d(x, nd=2) -> str:
    return S._d(x + math.copysign(1e-9, x), nd)


def _x(id_, nombre, valor, puntos, peso, porque, simple, importa) -> dict:
    """porque, simple e importa: (a favor, en contra) o (a favor, en contra, neutral)."""
    d = S._dato(id_, nombre, valor, puntos, peso, "")
    i = {"a favor": 0, "en contra": 1, "neutral": 2}[d["lectura"]]
    d["porque"] = porque if isinstance(porque, str) else porque[i]
    return {**d, "simple": simple[min(i, 1)], "importa": importa[min(i, 1)]}


def _anos(x: float) -> str:
    m = round(x * 12)
    return f"{round(x * 365)} días" if x < .12 else f"{m} meses" if m < 12 else "1 año" if x < 1.05 else f"{_d(x, 1)} años"


# ------------------------------------------------------------------ insumos

def reunir(ficha: dict, df: pd.DataFrame | None, fecha: str, rp: dict | None, tasa_usa: float | None) -> dict:
    """Los números que usa el puntaje. `rp`: {nivel, cambio en % de un mes}; `tasa_usa`: tasa de EE.UU. a 10 años, en %."""
    hoy, m, usd = dt.date.fromisoformat(fecha), ficha["metricas"], ficha["tipo"] == "soberano_usd"
    liq = bonos._habil_siguiente(hoy)
    dias = (dt.date.fromisoformat(m["vence"]) - hoy).days
    ins = {"tipo": ficha["tipo"], "ticker": ficha["ticker"], "ley": m.get("ley"), "hoy": hoy, "precio": float(ficha["precio"]), "dias": dias, "rp": rp, "tasa_usa": tasa_usa,
           "tir": float(m["tea"] if ficha["tipo"] == "tasa_fija" else m["tir"]), "inflacion": ficha.get("inflacion_rem_12m"),
           "breakeven": _empate(ficha, dias), "pf": None, "serie": None, "m": m, "par": ficha.get("par_ley")}
    if ficha.get("plazo_fijo_tna"):
        ins["pf"] = ((1 + ficha["plazo_fijo_tna"] / 100 * 30 / 365) ** (365 / 30) - 1) * 100
    if usd:
        ins["pagos"] = [(dt.date.fromisoformat(f["fecha"]), f["total"]) for f in m["flujos"]]
        ins["anos"] = m["macaulay"]
    else:
        ins["pagos"] = [(dt.date.fromisoformat(m["vence"]), None)] if _un_pago(m, ficha["tipo"]) else []
        ins["anos"] = m.get("duration") if not ins["pagos"] and m.get("duration") else dias / 365
    ins["comparar"] = _comparables(ficha, hoy, liq)
    ins["parecidos"] = _parecidos(ins)
    c = df["Close"].dropna() if df is not None and len(df) else pd.Series(dtype=float)
    if usd and len(c) >= 60:
        ins["serie"] = S.medir(c)
    return ins


def _empate(ficha: dict, dias: int) -> float | None:
    """La inflación que empata CER con tasa fija, solo si los dos vencen en fechas parecidas. A menos de dos meses la TIR de un
    CER es puro ruido: daba un empate de -0,8 % anual."""
    otro = (ficha.get("tasa_fija_comparable") or ficha.get("cer_comparable") or {}).get("dias")
    return None if not otro or min(otro, dias) < 60 or abs(otro - dias) > .35 * dias else ficha.get("inflacion_breakeven")


def _un_pago(m: dict, tipo: str) -> bool:
    """Si paga todo junto al vencimiento: ahí el flujo se conoce sin tener las condiciones de emisión."""
    if tipo == "cer":
        return bool(m.get("cero_cupon"))
    return not m.get("duration") or float(m["duration"]) > .9 * m["dias"] / 365 - .05


def _comparables(ficha: dict, hoy: dt.date, liq: dt.date) -> list:
    """Los bonos del mismo tipo, con su TIR, en cuánto se recupera la plata y los pagos por cada 1 invertido (para el VAN)."""
    out = []
    for x in ficha.get("pares") or []:
        if ficha["tipo"] == "soberano_usd":
            fl = [[round((dt.date.fromisoformat(f["fecha"]) - liq).days / 365, 5), round(f["total"] / x["precio_usd"], 7)] for f in x["flujos"]]
            out.append({"ticker": x["ticker"], "ley": x["ley"], "vence": x["vence"], "tir": x["tir"], "anos": x["macaulay"], "flujos": fl})
        else:
            tir, t = float(x["tea"] if ficha["tipo"] == "tasa_fija" else x["tir"]), x["dias"] / 365
            un = _un_pago(x, ficha["tipo"])
            out.append({"ticker": x["ticker"], "ley": None, "vence": x["vence"], "tir": tir, "anos": round(t if un else float(x.get("duration") or t), 2),
                        "dual": _dual(x["ticker"]), "aprox": not un and not x.get("duration"), "flujos": [[round(t, 5), round((1 + tir / 100) ** t, 7)]] if un else None, "corto": x["dias"] < 60})
    yo = next((x for x in out if x["ticker"] == ficha["ticker"]), None)
    return ([yo] if yo else []) + sorted([x for x in out if x is not yo and not (ficha["tipo"] == "cer" and x.get("corto"))], key=lambda x: abs(x["anos"] - (yo or x)["anos"]))


def _dual(t: str) -> bool:
    """TXMJ8, TXMD9...: pagan lo mejor entre CER y una tasa variable (TAMAR). Por esa ventaja su TIR de CER es más baja y no se comparan con los comunes."""
    return t.startswith("TXM")


def _parecidos(ins: dict) -> list:
    """Hasta cuatro bonos que devuelven la plata en un tiempo parecido: solo con esos tiene sentido comparar la TIR."""
    margen = max(1.5, ins["anos"] * .5)
    return [x for x in ins["comparar"] if x["ticker"] != ins["ticker"] and _dual(x["ticker"]) == _dual(ins["ticker"]) and abs(x["anos"] - ins["anos"]) <= margen][:4]


def van(flujos: list | None, tasa: float) -> float | None:
    """Ganancia de hoy por cada 1 invertido, por encima de una tasa exigida (en %). A la propia TIR da cero."""
    return None if not flujos else sum(c / (1 + tasa / 100) ** t for t, c in flujos) - 1


# ------------------------------------------------------------------ las partes

def _tir(i: dict) -> list:
    out, t = [], i["tir"]
    if i["tipo"] == "soberano_usd" and i["tasa_usa"] is not None:
        e = t - i["tasa_usa"]
        # pagar muchísimo más no es mejor: es el mercado diciendo que duda de cobrar
        pt = _tabla(e, (0, 2, 4, 7, 10, 15, 25), (10, 35, 55, 70, 72, 55, 30))
        out.append(_x("tir", "TIR", f"{_p(t, signo=False)} anual en dólares", pt, 45, f"Es lo que ganás por año si lo guardás hasta el final y te pagan todo. Son {_d(e, 1)} puntos más que un bono de EE.UU. a 10 años, "
                      "que es de los más seguros del mundo. Ese extra es el premio por el riesgo argentino." + (" Un premio tan alto quiere decir que el mercado duda de cobrar." if e > 13 else ""),
                      (f"TIR del {_p(t, signo=False)} anual en dólares", "La TIR es muy baja para el riesgo" if e < 13 else "La TIR es tan alta que preocupa"),
                      ("Es lo que ganás por año si lo guardás hasta el final y te pagan todo.", "Paga poco más que un bono de EE.UU., que es mucho más seguro." if e < 13 else "Cuando paga tanto es porque el mercado duda de cobrar.")))
    if i["tipo"] == "cer":
        pt = _tabla(t, (-5, 0, 3, 6, 10, 20), (10, 35, 55, 70, 82, 75))
        out.append(_x("tir", "TIR por encima de la inflación", f"{_p(t)} anual", pt, 50, ("Le gana bien a la inflación.", "Casi no le gana a la inflación, o pierde contra ella.", "Le gana un poco a la inflación."),
                      (f"TIR de inflación más {_p(t, signo=False)}", f"TIR de apenas inflación {'más' if t >= 0 else 'menos'} {_p(abs(t), signo=False)}"),
                      ("Es lo que ganás por año, sin contar los precios que suben.", "Tu plata casi no crece en lo que puede comprar.")))
    if i["tipo"] == "tasa_fija" and i["inflacion"] is not None:
        real = ((1 + t / 100) / (1 + i["inflacion"] / 100) - 1) * 100
        pt = _tabla(real, (-5, 0, 3, 6, 12), (10, 35, 55, 70, 88))
        out.append(_x("tir", "TIR contra la inflación esperada", f"{_p(t, signo=False)} contra {_p(i['inflacion'], signo=False)}", pt, 50,
                      f"Si la inflación es la que esperan los analistas (REM del Banco Central), {'ganarías' if real >= 0 else 'perderías'} {_p(abs(real), signo=False)} por año por {'encima' if real >= 0 else 'debajo'} de los precios.",
                      (f"TIR del {_p(t, signo=False)} anual en pesos", "La TIR casi no le gana a la inflación esperada" if real >= 0 else "La TIR pierde contra la inflación esperada"),
                      ("Es más que la inflación que esperan los analistas.", "Tu plata compraría casi lo mismo, o menos.")))
    ps = i["parecidos"]
    if ps and not (i["tipo"] == "cer" and i["dias"] < 60):
        med = sum(x["tir"] for x in ps) / len(ps)
        dif = t - med
        pt = _tabla(dif, (-3, -1, 0, 1, 3), (12, 35, 50, 65, 85))
        q = ", ".join(f"{x['ticker']} {_p(x['tir'], signo=False)}" for x in ps)
        out.append(_x("parecidos", "TIR contra bonos que duran parecido", f"{_d(dif, 1) if dif < 0 else '+' + _d(dif, 1)} puntos", pt, 55 if i["tipo"] == "soberano_usd" else 50,
                      f"El promedio de los parecidos es {_p(med, signo=False)} ({q})." + (" Fijate en la ley: los de ley argentina pagan más porque protegen menos." if i["tipo"] == "soberano_usd" else ""),
                      ("Su TIR es más alta que la de bonos parecidos", "Su TIR es más baja que la de bonos parecidos"),
                      (f"Paga {_d(abs(dif), 1)} puntos más por año que los que duran parecido.", f"Paga {_d(abs(dif), 1)} puntos menos por año que los que duran parecido.")))
    return out


def _pago(i: dict) -> list:
    out, rp, usd = [], i["rp"], i["tipo"] == "soberano_usd"
    if rp:
        n, c = rp["nivel"], rp["cambio"]
        pt = _tabla(n, (300, 600, 900, 1500, 2500), (85, 65, 45, 20, 5))
        out.append(_x("riesgo_pais", "Riesgo país", f"{_d(n, 0)} puntos", pt, 45 if usd else 60, "Mide cuánta desconfianza hay en que la Argentina pague sus deudas en dólares. " + {"a favor": "Hoy es bajo para la Argentina.",
                      "en contra": "Hoy es alto.", "neutral": "Hoy está en un nivel intermedio."}[S.lectura(pt)] + ("" if usd else " Este bono es en pesos, pero lo paga el mismo Estado."),
                      ("El riesgo país está bajo", "El riesgo país está alto"), ("Hay más confianza en que la Argentina pague.", "Hay menos confianza en que la Argentina pague.")))
        pt = _tabla(c, (-25, -8, 0, 8, 25), (85, 62, 50, 38, 15))
        out.append(_x("rp_mes", "Riesgo país en el último mes", _p(c, 0), pt, 25 if usd else 40, ("Viene bajando: crece la confianza y eso empuja el precio de los bonos.", "Viene subiendo: crece la desconfianza y eso baja el precio de los bonos.", "Casi no cambió."),
                      ("El riesgo país viene bajando", "El riesgo país viene subiendo"), ("Cuando baja, los bonos suelen subir de precio.", "Cuando sube, los bonos suelen bajar de precio.")))
    if not usd:
        out.append(_x("moneda", "En qué moneda paga", "pesos", 30, 40, "Cobrás en pesos. Si el dólar sube más que lo que paga el bono, medido en dólares perdés, aunque te paguen todo.",
                      ("Paga en pesos", "Paga en pesos"), ("Si el dólar sube más que lo que paga, en dólares perdés.", "Si el dólar sube más que lo que paga, en dólares perdés.")))
    if usd:
        ny = i["ley"] == "Nueva York"
        par = i.get("par") or {}
        dif = par.get("diferencia_tir")
        otro = par.get("bonar") if ny else par.get("global")
        extra = f" Su gemelo {otro} paga {_d(abs(dif), 1)} puntos {'más' if (dif > 0) == ny else 'menos'} de TIR por ser de ley {'argentina' if ny else 'Nueva York'}." if dif else ""
        out.append(_x("ley", "Con qué ley se emitió", f"ley {'Nueva York' if ny else 'argentina'}", 70 if ny else 30, 30,
                      ("Si la Argentina no paga, podés reclamar en los tribunales de Nueva York." if ny else "Si la Argentina no paga, el reclamo va a la justicia argentina, y el Congreso puede cambiar las reglas.") + extra,
                      ("Es de ley Nueva York", "Es de ley argentina"), ("Si hay problemas, te protege más que la ley argentina.", "Si hay problemas, uno de ley Nueva York te protege más.")))
    return out


def _tiempo(i: dict) -> list:
    a, out = i["anos"], []
    un = len(i["pagos"]) == 1 or i["tipo"] != "soberano_usd"
    if not i["pagos"] and not i["m"].get("duration"):          # CER con cuotas: no tenemos sus condiciones, solo cuándo termina
        pt = _tabla(a, (.25, .75, 1.5, 3, 5, 8), (90, 80, 68, 50, 33, 16))
        return [_x("tiempo", "Cuánto falta para el último pago", _anos(a), pt, 100, ("Es poco tiempo.", "Es mucho tiempo en la Argentina: pueden pasar varios gobiernos y crisis. Si paga en cuotas, una parte de la plata vuelve antes: no tenemos ese detalle.", "Es un plazo intermedio. Si paga en cuotas, una parte de la plata vuelve antes: no tenemos ese detalle."),
                   (f"Termina de pagar en {_anos(a)}", f"Termina de pagar recién en {_anos(a)}"), ("Menos tiempo es menos riesgo de sorpresas.", "Más tiempo es más riesgo de sorpresas."))]
    pt = _tabla(a, (.25, .75, 1.5, 3, 5, 8), (90, 80, 68, 50, 33, 16))
    out.append(_x("tiempo", "En cuánto recuperás la plata", f"{_anos(a)}{'' if un else ' en promedio'}", pt, 60, ("Es rápido: tu plata queda menos tiempo expuesta a sorpresas.", "Es mucho tiempo en la Argentina: pueden pasar varios gobiernos y crisis.", "Es un plazo intermedio."),
                  (f"Recuperás la plata en {_anos(a)}" + ("" if un else ", en promedio"), f"Tardás {_anos(a)}{'' if un else ', en promedio,'} en recuperar la plata"),
                  ("Menos tiempo es menos riesgo de sorpresas.", "Más tiempo es más riesgo de sorpresas.")))
    if not un:
        prox = sum(t for f, t in i["pagos"] if (f - i["hoy"]).days <= 365) / i["precio"] * 100
        pt = _tabla(prox, (0, 10, 20, 30, 50), (15, 38, 55, 70, 90))
        out.append(_x("cobro_ano", "Cuánto cobrás en los próximos 12 meses", f"{_p(prox, 0, False)} de lo que ponés", pt, 40,
                      f"De cada US$ 1.000 que pongas hoy, en un año ya te devolvieron cerca de US$ {_d(prox * 10, 0)}. Es parte de tu propia plata más los intereses: no es ganancia.",
                      (f"En un año cobrás {_p(prox, 0, False)} de lo que pusiste", f"En un año cobrás solo {_p(prox, 0, False)} de lo que pusiste"),
                      ("Es capital más intereses: lo podés usar o volver a invertir.", "Casi toda tu plata queda adentro por años.")))
    return out


def _alternativas(i: dict) -> list:
    out, be, inf, t = [], i["breakeven"], i["inflacion"], i["tir"]
    if be is not None and inf is not None:
        dif = (inf - be) * (1 if i["tipo"] == "cer" else -1)
        pt = _tabla(dif, (-5, -1, 0, 1, 5), (15, 40, 50, 60, 85))
        gana, pierde = ("CER", "la tasa fija") if i["tipo"] == "cer" else ("tasa fija", "un bono CER")
        out.append(_x("empate", "Inflación que lo hace empatar", f"{_p(be, signo=False)} contra {_p(inf, signo=False)} esperada", pt, 60,
                      f"Con una inflación de {_p(be, signo=False)} por año, un bono CER y uno a tasa fija del mismo plazo dan lo mismo. Con más inflación gana el CER; con menos, la tasa fija. Los analistas esperan {_p(inf, signo=False)} para los próximos 12 meses.",
                      (f"Le ganaría a {pierde}", f"Perdería contra {pierde}"), (f"Con la inflación que esperan los analistas, conviene más {gana}.", f"Con la inflación que esperan los analistas, rinde menos que {pierde} del mismo plazo.")))
    pesos = ((1 + t / 100) * (1 + inf / 100) - 1) * 100 if i["tipo"] == "cer" and inf is not None else t if i["tipo"] == "tasa_fija" else None
    if i["pf"] is not None and pesos is not None and i["dias"] <= 1100:       # a más de tres años ya no son comparables
        dif = pesos - i["pf"]
        pt = _tabla(dif, (-8, 0, 3, 10), (12, 42, 60, 88))
        out.append(_x("plazo_fijo", "Contra un plazo fijo", f"{_p(pesos, signo=False)} contra {_p(i['pf'], signo=False)}", pt, 40,
                      f"Es lo que {'daría con la inflación esperada' if i['tipo'] == 'cer' else 'paga'} por año, contra un plazo fijo de 30 días renovado todo el año (tasa promedio de los bancos).",
                      ("Rinde más que un plazo fijo", "Rinde menos que un plazo fijo"), ("Y lo podés vender antes, aunque el precio cambia.", "El plazo fijo es más simple y, por ahora, paga más.")))
    return out


def evaluar(i: dict, plazo: str) -> dict:
    pesos = (PESOS_USD if i["tipo"] == "soberano_usd" else PESOS_ARS)[plazo]
    crudas = {"tir": _tir(i), "pago": _pago(i), "tiempo": _tiempo(i), "alternativas": _alternativas(i) if "alternativas" in pesos else [],
              "precio": S._tendencia(i["serie"], plazo, i["serie"]["ultimo"]) if i["serie"] and "precio" in pesos else []}
    partes = [p for p in (S._parte(k, crudas[k], w, PARTES[k]) for k, w in pesos.items()) if p]
    total = sum(p["peso"] for p in partes)
    exacto = sum(p["exacto"] * p["peso"] for p in partes) / total if total else 50.0
    for p in partes:
        p["peso"] = round(p["peso"] / total * 100, 1)
        p["suma"] = round(p["exacto"] * p["peso"] / 100, 1)
    return {"puntaje": round(exacto), "exacto": exacto, "partes": partes}


# ------------------------------------------------------------------ cuánta plata queda

def escenarios(i: dict, dias: int | None) -> dict:
    """Qué pasa con la plata si se vende a los `dias` (None: hasta que vence). Son cuentas de ejemplo, no pronósticos."""
    fin = dias is None or dias >= i["dias"]
    n, t, inf, casos = min(dias or i["dias"], i["dias"]), i["tir"] / 100, i["inflacion"], []
    if i["tipo"] == "soberano_usd":
        corte = i["hoy"] + dt.timedelta(days=n)
        cobrado = sum(x for f, x in i["pagos"] if f <= corte)
        def valor(p):
            return (cobrado + sum(x / (1 + t + p / 1e4) ** ((f - corte).days / 365) for f, x in i["pagos"] if f > corte)) / i["precio"]
        if fin:
            casos.append({"que": "Te pagan todo, hasta el final", "factor": sum(x for _, x in i["pagos"]) / i["precio"]})
        else:
            baja = 300 if (i["rp"] or {}).get("nivel", 800) >= 600 else 100
            casos = [{"que": f"El riesgo país baja {baja} puntos", "factor": valor(-baja)}, {"que": "Todo sigue igual", "factor": valor(0)},
                     {"que": "El riesgo país sube 500 puntos", "factor": valor(500)}, {"que": "El riesgo país sube 1.000 puntos", "factor": valor(1000)}]
        nota = (f"Suma los {len(i['pagos'])} pagos que faltan. No incluye comisiones." if fin else
                "Cuenta los pagos que cobrás en ese tiempo más lo que valdría el bono. Supone que la TIR se mueve igual que el riesgo país. No incluye comisiones.")
        base, moneda = 1000, "US$"
    else:
        a, T = n / 365, i["dias"] / 365
        if i["tipo"] == "cer":
            if inf is not None:
                casos = [{"que": f"La inflación es de {_p(x, signo=False)} por año{q}", "factor": ((1 + t) * (1 + x / 100)) ** a} for x, q in
                         ((max(0, inf - 5), ""), (inf, " (la que esperan los analistas)"), (inf + 10, ""))]
                if not fin:
                    casos.append({"que": "La TIR del bono sube 5 puntos", "factor": (1 + t) ** T / (1 + t + .05) ** (T - a) * (1 + inf / 100) ** a})
            nota = "Son pesos de ese momento: con más inflación cobrás más, pero cada peso compra menos. No incluye comisiones."
        else:
            casos = [{"que": "Lo guardás hasta que vence", "factor": (1 + t) ** a}] if fin else [
                {"que": "Las tasas bajan 5 puntos", "factor": (1 + t) ** T / (1 + t - .05) ** (T - a)}, {"que": "Todo sigue igual", "factor": (1 + t) ** a},
                {"que": "Las tasas suben 10 puntos", "factor": (1 + t) ** T / (1 + t + .10) ** (T - a)}]
            nota = "En una letra a tasa fija sabés hoy cuántos pesos cobrás al final. No sabés cuánto van a valer. No incluye comisiones." if fin else "Si la vendés antes de que venza, el precio depende de las tasas de ese día. No incluye comisiones."
        base, moneda = 100000, "$"
    for c in casos:
        c["valor"] = round(base * c["factor"])
        c["pct"] = round((c.pop("factor") - 1) * 100, 1)
    return {"base": base, "moneda": moneda, "casos": casos, "malo": "La Argentina deja de pagar" if i["tipo"] == "soberano_usd" else "El Estado cambia las condiciones o demora el pago", "nota": nota}


def _si_pasa(i: dict, plazo: str, hoy: int) -> list:
    casos = []

    def caso(que, **cambios):
        n = evaluar({**i, **cambios}, plazo)["puntaje"]
        if abs(n - hoy) >= 2:
            casos.append({"que": que, "puntaje": n, "decision": S.cartel(n)})
    rp, usd = i["rp"], i["tipo"] == "soberano_usd"
    if rp:
        for q, k, c in (("suba", 1.4, 40.0), ("baje", .7, -30.0)):
            dt_ = rp["nivel"] * (k - 1) / 100 if usd else 0      # la TIR de todos se mueve con el riesgo país
            caso(f"Que el riesgo país {q} a {_d(rp['nivel'] * k, 0)}", rp={"nivel": rp["nivel"] * k, "cambio": c}, tir=i["tir"] + dt_, parecidos=[{**x, "tir": x["tir"] + dt_} for x in i["parecidos"]])
    be, k = i["breakeven"], (100 + i["tir"] - 2) / (100 + i["tir"])
    if be is not None:          # si cambia su TIR, también cambia la inflación que lo hace empatar
        be = ((100 + be) * k if i["tipo"] == "tasa_fija" else (100 + be) / k) - 100
    caso("Que su TIR baje 2 puntos porque lo compran mucho", tir=i["tir"] - 2, breakeven=be)
    if i["inflacion"] is not None:
        for s in (5, -5):
            if i["inflacion"] + s > 0:
                caso(f"Que se espere una inflación de {_p(i['inflacion'] + s, signo=False)}", inflacion=i["inflacion"] + s)
    return sorted(casos, key=lambda c: -abs(c["puntaje"] - hoy))[:6]


def _resumen(d: dict) -> str:
    n = {"tir": "la TIR", "pago": "la confianza en que pague", "tiempo": "cuándo cobrás", "precio": "cómo viene el precio", "alternativas": "la comparación con otras opciones"}
    ps = sorted(d["partes"], key=lambda p: (p["puntos"] - 50) * p["peso"])
    q = [f"lo que más empuja a favor es {n[x['id']]} ({x['puntos']})" for x in ps[::-1][:1] if x["puntos"] >= 60] + [f"lo que más frena es {n[x['id']]} ({x['puntos']})" for x in ps[:1] if x["puntos"] <= 45]
    q = " y ".join(q) or "ninguna parte se destaca, ni a favor ni en contra"
    return f"{'Si lo guardás hasta que vence' if d['plazo'] == 'venc' else 'A ' + d['nombre']} suma {d['puntaje']} de 100. {q[0].upper() + q[1:]}." + (" " + d["aviso"] if d["aviso"] else "")


def un_plazo(i: dict, plazo: str) -> dict:
    nombre, dias = PLAZOS[plazo]
    dias = dias or i["dias"]
    ev, es = evaluar(i, plazo), escenarios(i, None if plazo == "venc" else dias)
    pc = [c["pct"] for c in es["casos"]] or [0.0]
    d = {"plazo": plazo, "nombre": nombre, "dias": dias, "puntaje": ev["puntaje"], "partes": [{k: v for k, v in p.items() if k != "exacto"} for p in ev["partes"]],
         "rango": {"bajo": round(i["precio"] * (1 + min(pc) / 100), 4), "alto": round(i["precio"] * (1 + max(pc) / 100), 4), "bajo_pct": min(pc), "alto_pct": max(pc), "acierto": "En los ejemplos que calculamos", "cola": 20},
         "normal_pct": 0.0, "costo_pct": COSTO, "aviso": "", "escenarios": es, "cambia": {}}
    dec = S.cartel(ev["puntaje"])
    t = i["tir"] / 100
    if i["tipo"] == "cer":
        t = (1 + t) * (1 + (i["inflacion"] or 0) / 100) - 1
    gana = ((1 + t) ** (dias / 365) - 1) * 100
    if dec == "COMPRAR" and gana < 2 * COSTO:
        dec, d["aviso"] = "MANTENER", f"El puntaje alcanza para COMPRAR, pero en {nombre.lower() if plazo != 'venc' else 'lo que le queda'} pagaría cerca de {_p(gana, signo=False)} y comprar y vender cuesta {_p(COSTO, signo=False)}: la comisión se lleva buena parte."
    elif dec == "COMPRAR" and i["tipo"] == "cer" and i["dias"] < 60:
        dec, d["aviso"] = "MANTENER", "Le quedan menos de dos meses: con tan poco tiempo, unas pocas compras y ventas mueven mucho la TIR y no es confiable para decidir."
    d["decision"] = dec
    d["si_pasa"] = _si_pasa(i, plazo, ev["puntaje"])
    if d["aviso"]:
        for c in d["si_pasa"]:
            c["decision"] = "MANTENER" if c["decision"] == "COMPRAR" else c["decision"]
    if i["tipo"] == "soberano_usd":
        prox = i["pagos"][0]
        if (prox[0] - i["hoy"]).days <= dias:
            d["evento"] = f"El {prox[0]:%d/%m/%Y} paga US$ {_d(prox[1] / i['precio'] * 1000, 0)} por cada US$ 1.000 que pongas hoy. Ese día el precio baja más o menos lo mismo que cobrás: no es una pérdida."
    todos = [(x["puntos"], x["peso"] * p["peso"], x) for p in ev["partes"] for x in p["datos"]]
    def lado(signo):
        xs = sorted((t for t in todos if t[2]["lectura"] == ("a favor" if signo > 0 else "en contra")), key=lambda t: -(t[0] - 50) * signo * t[1])
        return [{k: x[k] for k in ("nombre", "valor", "porque")} for _, _, x in xs[:3]]
    d["a_favor"], d["en_contra"] = lado(1), lado(-1)
    d["resumen"] = _resumen(d)
    d["simple"] = S.en_simple(d, FRASES, "Los datos alcanzarían para COMPRAR, pero hay un motivo para esperar: " + d["aviso"][0].lower() + d["aviso"][1:] if d["aviso"] else "")
    return d


# ------------------------------------------------------------------ riesgo

def riesgo(i: dict) -> dict:
    usd, a, datos = i["tipo"] == "soberano_usd", i["anos"], []
    n = (i["rp"] or {}).get("nivel", 900)
    if usd:
        nivel = "MUY ALTO" if n > 1200 or a > 6 and n > 700 else "ALTO" if n > 350 or a > 4 else "MEDIO"
        dur = i["m"]["duration"]
        datos += [{"nombre": "Si la Argentina no paga", "valor": "podés perder gran parte", "porque": "Ya pasó: dejó de pagar en 2001 y en 2020 cambió sus bonos por otros que pagan menos y más tarde. Es el riesgo principal, y no se puede evitar guardándolo hasta el final."},
                  {"nombre": "Si el riesgo país sube 500 puntos", "valor": f"baja cerca de {_p(dur * 5 * (1 - dur * .03), 0, False)}", "porque": "Es cuánto caería el precio en ese momento. Cuanto más tarda en pagar, más cae. Solo lo perdés si vendés antes del final."},
                  {"nombre": "Paridad", "valor": _p(i["m"]["paridad"], 1, False), "porque": "Es el precio contra lo que el bono te debe hoy. " + ("Está lejos de 100: el mercado todavía descuenta riesgo." if i["m"]["paridad"] < 85 else "Está cerca de 100: ya queda poco para subir por este lado." if i["m"]["paridad"] < 105 else "Pagás más de lo que te debe.")}]
        if i["serie"]:
            datos.append({"nombre": "Cuánto se mueve en un día normal", "valor": f"±{_p((2.71828 ** i['serie']['s1'] - 1) * 100, 1, False)}", "porque": "Si un día cae menos que esto, es ruido y no una señal."})
    else:
        nivel = "ALTO" if i["dias"] > 730 or n > 1200 else "MEDIO"
        datos += [{"nombre": "El dólar", "valor": "puede ganarle", "porque": "Cobrás en pesos. Si el dólar sube más que lo que paga el bono, en dólares perdés, aunque te paguen todo."},
                  {"nombre": "La inflación", "valor": "te cubre" if i["tipo"] == "cer" else "te puede comer la ganancia", "porque": "El capital sube con la inflación que publica el INDEC, con unas semanas de demora." if i["tipo"] == "cer" else "La tasa ya está fijada. Si los precios suben más de lo esperado, tu plata compra menos."},
                  {"nombre": "Si las tasas suben 5 puntos", "valor": f"{'puede bajar hasta' if not i['pagos'] and not i['m'].get('duration') else 'baja cerca de'} {_p((1 - ((1 + i['tir'] / 100) / (1.05 + i['tir'] / 100)) ** a) * 100, 1 if a < 1 else 0, False)}", "porque": "Es cuánto caería el precio ese día. Solo lo perdés si vendés antes: si lo guardás hasta el final, no te afecta."},
                  {"nombre": "Que el Estado no pague en fecha", "valor": "poco común, pero pasó", "porque": "En 2019 la Argentina atrasó los pagos de sus letras en pesos."}]
    return {"nivel": nivel, "volatilidad": None, "datos": datos}


# ------------------------------------------------------------------ todo junto

def _referencia(i: dict) -> dict | None:
    """Una tasa real para el que no sabe qué exigir: la TIR del bono más parecido o, en tasa fija, el plazo fijo."""
    if i["tipo"] == "tasa_fija" and i["pf"] is not None:
        return {"tasa": round(i["pf"], 1), "nombre": "un plazo fijo renovado todo el año"}
    par = i.get("par") or {}
    otro = next((t for t in (par.get("global"), par.get("bonar")) if t and t != i["ticker"]), None)
    x = next((x for x in i["comparar"] if x["ticker"] == otro), None) or next(iter(i["parecidos"]), None)
    return {"tasa": round(x["tir"], 1), "nombre": f"la TIR del {x['ticker']}" + (f", que es casi igual pero de ley {x['ley'][0].lower() + x['ley'][1:] if x['ley'] == 'Argentina' else x['ley']}" if otro == x["ticker"] else ", el que más se le parece")} if x else None


def calcular(ficha: dict, df: pd.DataFrame | None, fecha: str, rp: dict | None, tasa_usa: float | None) -> dict:
    """Los plazos ya decididos, el riesgo y la comparación con otros bonos. Sin IA. Misma forma que evaluacion.calcular."""
    i = reunir(ficha, df, fecha, rp, tasa_usa)
    usd = i["tipo"] == "soberano_usd"
    plazos = {k: un_plazo(i, k) for k, (_, dias) in PLAZOS.items() if dias is None or dias < i["dias"]}
    falta = []
    if usd and not i["serie"]:
        falta.append("No hay historia suficiente de su precio: esa parte no suma ni resta.")
    if usd and i["serie"]:
        falta.append("Los precios de antes de cada pago están ajustados, como se hace con los dividendos.")
    if not usd:
        falta.append("No hay una serie gratuita de su precio, así que el puntaje sale de su TIR, sus pagos y la comparación con otras opciones.")
    if _dual(i["ticker"]):
        falta.append("Es un bono dual: paga lo que más rinda entre la inflación (CER) y una tasa variable de los bancos (TAMAR). La TIR que ves es la de CER; si la otra rinde más, cobrás más.")
    if not rp:
        falta.append("No se pudo leer el riesgo país: esa parte quedó afuera.")
    base = 1000 if usd else 100000
    if usd:
        pagos = [{"fecha": f.isoformat(), "monto": round(x / i["precio"] * base)} for f, x in i["pagos"]]
    else:
        pagos = [{"fecha": i["pagos"][0][0].isoformat(), "monto": round(base * (1 + i["tir"] / 100) ** (i["dias"] / 365))}] if i["pagos"] and i["tipo"] == "tasa_fija" else []
    return {"plazos": plazos, "riesgo": riesgo(i), "nota": " ".join(falta), "moneda": "US$" if usd else "$", "factor_pesos": None, "precio": i["precio"], "clase": "bono",
            "bono": {"tipo": i["tipo"], "tir": round(i["tir"], 2), "anos": round(i["anos"], 2), "ley": i["ley"], "vence": i["m"]["vence"], "base": base, "pagos": pagos,
                     "comparar": i["comparar"][:12], "parecidos": [x["ticker"] for x in i["parecidos"]], "referencia": _referencia(i), "inflacion": i["inflacion"]}}


def plazo_valido(cal: dict, plazo: str) -> str:
    """Un día o una semana no tienen sentido en un bono: se mira a un mes. Si vence antes de lo pedido, hasta que vence."""
    plazo = {"1d": "1m", "1s": "1m"}.get(plazo, plazo)
    return plazo if plazo in cal["plazos"] else "venc"


def texto(cal: dict, plazo: str) -> str:
    """El resultado ya calculado, para que la IA lo explique."""
    p, rg, b, es = cal["plazos"][plazo], cal["riesgo"], cal["bono"], cal["plazos"][plazo]["escenarios"]
    t = [f"## EVALUACIÓN YA CALCULADA POR LA PÁGINA ({p['nombre']}): {p['decision']}, {p['puntaje']} de 100", "La calculó una regla fija y no se cambia. Tu trabajo es explicar POR QUÉ, con los datos."]
    for x in p["partes"]:
        t.append(f"- {x['nombre']}: {x['puntos']}/100, pesa {x['peso']:.0f}%")
        t += [f"  - {y['nombre']}: {y['valor']} → {y['puntos']}/100 ({y['lectura']}). {y['porque']}" for y in x["datos"]]
    if p["aviso"]:
        t.append("- " + p["aviso"])
    if p.get("evento"):
        t.append("- " + p["evento"])
    t.append(f"- Con {es['moneda']} {_d(es['base'], 0)}: " + "; ".join(f"{c['que'][0].lower() + c['que'][1:]} → {es['moneda']} {_d(c['valor'], 0)} ({_p(c['pct'])})" for c in es["casos"]) + ". Son ejemplos, no pronósticos.")
    t.append("- TIR de los que duran parecido: " + (", ".join(f"{x['ticker']} {_p(x['tir'], signo=False)}" for x in b["comparar"] if x["ticker"] in b["parecidos"]) or "no hay") + ".")
    t += [f"- Cuenta hecha por la página: {c['que'][0].lower() + c['que'][1:]} → {c['puntaje']} puntos ({c['decision']})." for c in p["si_pasa"]]
    t.append(f"- Riesgo {rg['nivel']}: " + "; ".join(f"{x['nombre']}: {x['valor']}" for x in rg["datos"]) + ".")
    return "\n".join(t) + "\n"
