"""La decisión final, controlada con cuentas.

La IA propone PRECIOS (entrada, stop, objetivo); los porcentajes se calculan acá, siempre contra el mismo precio de
entrada, y se controla que la operación tenga sentido. Todo lo que se corrige queda escrito en `controles`, a la vista."""
from __future__ import annotations

import re

SINONIMOS = {"COMPRAR": "COMPRAR", "COMPRA": "COMPRAR", "ACUMULAR": "COMPRAR", "AUMENTAR": "COMPRAR", "BUY": "COMPRAR",
             "MANTENER": "MANTENER", "ESPERAR": "MANTENER", "HOLD": "MANTENER", "NEUTRAL": "MANTENER", "NEUTRO": "MANTENER",
             "VENDER": "VENDER", "VENTA": "VENDER", "REDUCIR": "VENDER", "SALIR": "VENDER", "SELL": "VENDER", "EVITAR": "VENDER"}
SIN_FUT = {"LARGO": "LARGO", "COMPRAR": "LARGO", "LONG": "LARGO", "CORTO": "CORTO", "VENDER": "CORTO", "SHORT": "CORTO",
           "NEUTRAL": "NEUTRAL", "MANTENER": "NEUTRAL", "ESPERAR": "NEUTRAL"}
MIN_ATR = 1.5          # un stop más cerca que 1,5 días normales salta por ruido
MIN_RATIO = 1.5        # ganancia posible / pérdida posible, después de costos
# La decisión sale de las probabilidades, con la misma vara para los dos lados
PROB_ACCION = 0.5       # comprar pide 50% de suba (vender, 50% de baja)...
VENTAJA = 0.2           # ...y 20 puntos más que lo contrario
VENTAJA_SESGO = 0.15    # con menos convicción que eso se espera, pero se dice para qué lado se inclina
MIN_PROB = 0.4          # menos que esto no es "lo más probable"
COSTO = {"exterior": 0.4, "futuro": 0.1}          # % ida y vuelta; el resto de los activos, 1,2 %


def numero(x):
    """'$ 4.300,50', '4300.5', '-4,8%' o 4300.5 -> float. None si no es un número."""
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x) if x == x and abs(x) != float("inf") else None
    t = re.sub(r"[^\d,.\-]", "", str(x)).strip(".,")
    if not re.search(r"\d", t):
        return None
    if "," in t and "." in t:
        t = t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".") else t.replace(",", "")
    elif "," in t:
        t = t.replace(",", ".") if len(t.split(",")[-1]) != 3 or t.count(",") == 1 and t.startswith("0") else t.replace(",", "")
    elif t.count(".") > 1 or (t.count(".") == 1 and len(t.split(".")[-1]) == 3 and not t.lstrip("-").startswith("0")):
        t = t.replace(".", "")
    try:
        return float(t)
    except ValueError:
        return None


def leer_accion(x, es_futuro: bool = False) -> str | None:
    """La acción en una de las tres válidas, o None si no se entiende (nunca se inventa un 'mantener')."""
    t = re.sub(r"[^A-ZÁÉÍÓÚÑ ]", "", str(x or "").upper()).strip()
    tabla = SIN_FUT if es_futuro else SINONIMOS
    if t in tabla:
        return tabla[t]
    if t.startswith("NO "):
        return None
    halladas = {tabla[p] for p in t.split() if p in tabla}
    return halladas.pop() if len(halladas) == 1 else None


TITULO_CONTEXTO = {"global": "El mundo", "argentina": "La Argentina", "activo": "La empresa o el activo"}


def _acotar(x, defecto, lo, hi):
    n = numero(x)
    return defecto if n is None else float(min(max(n, lo), hi))


def _contexto(x) -> dict:
    """{global, argentina, activo}: {efecto, texto}. Solo lo que vino bien formado."""
    out = {}
    for k in ("global", "argentina", "activo"):
        v = x.get(k) if isinstance(x, dict) else None
        v = {"texto": v} if isinstance(v, str) else v
        if isinstance(v, dict) and str(v.get("texto") or "").strip():
            e = str(v.get("efecto") or "").strip().lower()
            out[k] = {"efecto": e if e in ("a favor", "en contra", "neutral") else "neutral", "texto": str(v["texto"]).strip()}
    return out


def _escenarios(x) -> dict | None:
    """{sube, lateral, baja} que suman 1, o None si no vinieron bien."""
    v = [numero(x.get(k)) for k in ("sube", "lateral", "baja")] if isinstance(x, dict) else [None]
    if any(n is None or n < 0 for n in v) or sum(v) <= 0:
        return None
    return dict(zip(("sube", "lateral", "baja"), (round(n / sum(v), 2) for n in v)))


def regla(esc: dict, es_futuro: bool = False) -> tuple[str, str | None]:
    """(decisión, sesgo) a partir de las probabilidades."""
    dif = round(esc["sube"] - esc["baja"], 4)
    sesgo = "alcista" if dif >= VENTAJA_SESGO else "bajista" if dif <= -VENTAJA_SESGO else None
    if abs(dif) >= VENTAJA and max(esc["sube"], esc["baja"]) >= PROB_ACCION:
        return (("LARGO", "CORTO") if es_futuro else ("COMPRAR", "VENDER"))[dif < 0], sesgo
    return "NEUTRAL" if es_futuro else "MANTENER", sesgo


def _promedio(lista: list) -> dict | None:
    lista = [e for e in lista if e]
    return {k: round(sum(e[k] for e in lista) / len(lista), 2) for k in ("sube", "lateral", "baja")} if lista else None


def combinar(respuestas: list, inst, ultimo: float | None, atr: float | None = None) -> dict | None:
    """Une varias estimaciones del gestor: promedia las probabilidades, aplica la regla y usa el texto de la más parecida al
    promedio. Si las estimaciones no coinciden entre sí, queda dicho. None si ninguna se pudo leer."""
    from statistics import median
    ok = [(j, _escenarios(j.get("escenarios"))) for j in respuestas if isinstance(j, dict)]
    ok = [(j, e) for j, e in ok if e]
    if not ok:
        return None
    esc = _promedio([e for _, e in ok])
    dec, sesgo = regla(esc, inst.es_futuro)
    j = dict(min(ok, key=lambda x: sum(abs(x[1][k] - esc[k]) for k in esc))[0])
    for k in ("entrada", "stop", "objetivo", "exposicion"):
        v = [n for n in (numero(x.get(k)) for x, _ in ok) if n is not None]
        j[k] = median(v) if v else None
    def bloque(k):
        return dict(j[k]) if isinstance(j.get(k), dict) else {"razon": str(j.get(k) or "")}
    largo = _promedio([_escenarios(x.get("escenarios_largo")) for x, _ in ok])
    dl, sl = regla(largo, inst.es_futuro) if largo else (None, None)
    j.update(escenarios=esc, corto_plazo={**bloque("corto_plazo"), "decision": dec}, largo_plazo={**bloque("largo_plazo"), "decision": dl})
    d = armar(j, inst, ultimo, atr)
    if d is None:
        return None
    votos = [regla(e, inst.es_futuro)[0] for _, e in ok]
    d.update(sesgo=sesgo, sesgo_largo=sl, escenarios_largo=largo, acuerdo={"iguales": votos.count(dec), "total": len(votos)})
    if len(votos) > 1 and votos.count(dec) < len(votos):
        d["controles"].append(f"Se estimó {len(votos)} veces y {votos.count(dec)} dieron {dec}: la señal es floja, tomala con cuidado.")
    if d["decision"] in ("MANTENER", "NEUTRAL") and sesgo == "alcista":
        d["espera"] = _precio_espera(j, inst, ultimo, atr)
    return d


def _precio_espera(j: dict, inst, ultimo, atr) -> float | None:
    """A qué precio la compra pagaría lo que se pide por el riesgo, con el stop y el objetivo de la IA. None si ya cierra al
    precio de hoy (falta convicción, no precio) o si los niveles no sirven."""
    s, o = numero(j.get("stop")), numero(j.get("objetivo"))
    if not ultimo or s is None or o is None or not 0 < s < ultimo < o:
        return None
    c = COSTO.get(inst.tipo, 1.2) / 100
    e = (o + MIN_RATIO * s) / ((1 + MIN_RATIO) * (1 + c))
    return round(e, 4) if s + MIN_ATR * (atr or 0) <= e < ultimo * 0.995 else None


def texto_prob(d: dict, largo: bool = False) -> str:
    e = d.get("escenarios_largo" if largo else "escenarios")
    return f"Sube {e['sube'] * 100:.0f}% · parecido {e['lateral'] * 100:.0f}% · baja {e['baja'] * 100:.0f}%" if e else ""


def titulo(d: dict) -> str:
    """La decisión como se muestra: 'COMPRAR a 6 meses' o, en bonos y futuros, 'MANTENER · sesgo alcista'."""
    if d.get("plazos"):
        return f"{d['decision']} hasta que vence" if d["plazo"] == "venc" else f"{d['decision']} a {d['plazo_nombre']}"
    return d["decision"] + (f" · sesgo {d['sesgo']}" if d.get("sesgo") and d["decision"] in ("MANTENER", "NEUTRAL") else "")


def linea_corta(d: dict) -> str:
    """Una línea para mails y WhatsApp."""
    st, ob = texto_niveles(d)
    if d.get("plazos"):
        r = d["plazos"][d["plazo"]]["rango"]
        t = f"Puntaje {d['puntaje']} de 100 · riesgo {d['riesgo']['nivel'].lower()}"
        if d.get("bono"):
            return t + f" · TIR {d['bono']['tir'] + 1e-9:.1f}%".replace(".", ",")
        t += f" · stop {st} · objetivo {ob}" if d.get("niveles") else ""
        return t + f" · en {d['plazo_nombre']} suele terminar entre {r['bajo_pct']:+.0f}% y {r['alto_pct']:+.0f}%"
    return f"Exposición {d['exposicion']:.0%} · stop {st} · objetivo {ob} · horizonte {d['horizonte_dias']} días"


def armar(j: dict, inst, ultimo: float | None, atr: float | None = None) -> dict | None:
    """Decisión lista para mostrar. None si la respuesta de la IA no trae una acción que se entienda."""
    corto, largo = j.get("corto_plazo") or {}, j.get("largo_plazo") or {}
    corto = corto if isinstance(corto, dict) else {"decision": corto}
    largo = largo if isinstance(largo, dict) else {"decision": largo}
    dec = leer_accion(corto.get("decision") or j.get("decision"), inst.es_futuro)
    if dec is None:
        return None
    controles = []
    exp = _acotar(j.get("exposicion"), 0.0, 0, 100)
    exp = exp / 100 if exp > 1 else exp
    conf = _acotar(j.get("confianza"), 0.5, 0, 100)
    conf = conf / 100 if conf > 1 else conf
    d = {"decision": dec, "contexto": _contexto(j.get("contexto")), "exposicion": exp, "horizonte_dias": int(_acotar(j.get("horizonte_dias"), 20, 1, 365)),
         "confianza": conf, "resumen": str(j.get("resumen") or "Sin resumen."),
         "corto_plazo": {"decision": dec, "razon": str(corto.get("razon") or "")},
         "largo_plazo": {"decision": leer_accion(largo.get("decision"), inst.es_futuro), "razon": str(largo.get("razon") or "")},
         "stop_loss_pct": 0.0, "take_profit_pct": 0.0, "entrada": None, "stop": None, "objetivo": None, "niveles": False,
         "ratio": None, "controles": controles}
    abre = dec in ("COMPRAR", "LARGO", "CORTO")
    esc = _escenarios(j.get("escenarios"))
    if esc:
        d["escenarios"] = esc
        # la decisión tiene que coincidir con lo que la propia IA cree más probable, en las dos direcciones
        a_favor, en_contra = {"COMPRAR": ("sube", "baja"), "LARGO": ("sube", "baja"), "VENDER": ("baja", "sube"),
                              "CORTO": ("baja", "sube")}.get(dec, (None, None))
        if a_favor and (esc[a_favor] <= esc[en_contra] or esc[a_favor] < MIN_PROB):
            nueva = "NEUTRAL" if inst.es_futuro else "MANTENER"
            motivo = (f"la propia IA le da {esc['sube'] * 100:.0f}% a que suba, {esc['lateral'] * 100:.0f}% a que quede parecido y "
                      f"{esc['baja'] * 100:.0f}% a que baje")
            d["controles"] = [f"La IA proponía {dec}, pero {motivo}: queda en {nueva}."]
            d.update(decision=nueva, exposicion=0.0, confianza=max(esc.values()), horizonte_dias=max(d["horizonte_dias"], 20))
            d["corto_plazo"] = {"decision": nueva, "razon": f"No hay una ventaja clara: {motivo}."}
            d["resumen"] = f"Por ahora conviene esperar: {motivo}. Lo que veía el gestor: " + d["resumen"]
            return d
        d["confianza"] = esc[a_favor] if a_favor else max(esc.values())       # la confianza es esa probabilidad, no un número suelto
    if not abre:
        d["exposicion"] = 0.0
        d["horizonte_dias"] = max(d["horizonte_dias"], 20)       # sin operación, "1 día" no significa nada
    if not ultimo or ultimo <= 0 or not abre:
        return d
    signo = -1 if dec == "CORTO" else 1
    entrada = numero(j.get("entrada"))
    if entrada is None or abs(entrada / ultimo - 1) > 0.15:
        if entrada is not None:
            controles.append("La entrada que propuso la IA estaba a más de 15% del precio: se usa el último cierre.")
        entrada = float(ultimo)
    stop, obj = numero(j.get("stop")), numero(j.get("objetivo"))
    vol = (atr / ultimo) if atr and atr > 0 else 0.03
    if stop is None or stop <= 0 or signo * (entrada - stop) <= 0 or abs(stop / entrada - 1) > 0.6:
        stop = entrada * (1 - signo * 2 * vol)
        controles.append("La IA no dio un stop válido: se puso a 2 veces lo que el activo se mueve en un día normal.")
    if abs(stop / entrada - 1) < MIN_ATR * vol * 0.999:
        stop = entrada * (1 - signo * MIN_ATR * vol)
        controles.append(f"El stop estaba demasiado cerca (se mueve {vol * 100:.1f}% en un día normal): se alejó a "
                         f"{MIN_ATR * vol * 100:.1f}%.")
    valido = obj is not None and obj > 0 and signo * (obj - entrada) > 0
    riesgo = abs(entrada - stop) / entrada * 100
    gan = abs(obj - entrada) / entrada * 100 if valido else 0.0
    costo = COSTO.get(inst.tipo, 1.2)
    ratio = max(gan - costo, 0) / (riesgo + costo)
    d.update(entrada=round(entrada, 4), stop=round(stop, 4), objetivo=round(obj, 4) if valido else None, niveles=True,
             stop_loss_pct=round(riesgo, 2), take_profit_pct=round(gan, 2), ratio=round(ratio, 2))
    # en un bono se gana además la tasa: la relación entre precio de stop y de objetivo no alcanza para descartarlo
    d["controles"] = [_coma(c) for c in controles]
    if inst.es_bono:
        return d
    if not valido or ratio < MIN_RATIO:
        motivo = ("la IA no dio un objetivo válido" if not valido else
                  f"se arriesga {riesgo:.1f}% para ganar {gan:.1f}% (con costos, {ratio:.1f} a 1; se pide {MIN_RATIO:.1f} a 1)")
        nueva = "NEUTRAL" if inst.es_futuro else "MANTENER"
        controles.append(f"La IA proponía {dec}, pero {motivo}: queda en {nueva}, a la espera de un mejor precio.")
        d.update(decision=nueva, exposicion=0.0, niveles=False, stop_loss_pct=0.0, take_profit_pct=0.0,
                 entrada=None, stop=None, objetivo=None)
        d["corto_plazo"] = {"decision": nueva, "razon": _coma(f"La idea de entrar no cierra a este precio: {motivo}.")}
        d["resumen"] = _coma(f"Por ahora conviene esperar: {motivo}. ") + "Lo que veía el gestor: " + d["resumen"]
    d["controles"] = [_coma(c) for c in controles]
    return d


def _coma(t: str) -> str:
    """1.5 -> 1,5 (así se escriben los decimales acá)."""
    return re.sub(r"(?<=\d)\.(?=\d)", ",", t)


def texto_niveles(d: dict) -> tuple[str, str]:
    """(stop, objetivo) para mails y WhatsApp. Sin operación propuesta no se muestra un 0%, que confunde.
    Los informes viejos no traen `niveles`: se muestran si el número es mayor que cero."""
    def f(p, signo):
        return f"{signo}{p:.1f}%".replace(".", ",") if p and d.get("niveles", True) else "—"
    s = -1 if d.get("decision") == "CORTO" else 1
    return f(d.get("stop_loss_pct"), "-" if s > 0 else "+"), f(d.get("take_profit_pct"), "+" if s > 0 else "-")
