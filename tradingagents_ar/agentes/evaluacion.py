"""Junta los datos del activo, calcula el puntaje en los seis plazos y arma la decisión que se muestra, se guarda y se manda."""
from __future__ import annotations

import re

import pandas as pd

from ..datos import contexto, fundamentales, mercado
from ..instrumentos import SIMBOLOS
from . import decision as D
from . import puntaje as S


HISTORIA_MINIMA = 500      # ruedas (dos años) para estimar cuánto se mueve un activo con su propia historia


def _poca_historia(s: pd.Series, sim: str, detras, prestada: bool, t: pd.Timestamp) -> str:
    """Si el activo cotiza hace menos de cinco años, se dice desde cuándo y qué se hizo."""
    if not len(s) or (t - s.index[0]).days > 365 * 5:
        return ""
    txt = f"{sim} tiene precios desde el {s.index[0]:%m/%Y}: las caídas y los máximos son de ese tiempo, no de más atrás."
    return txt + (f" Como es poco para estimar cuánto se mueve, para eso se usó también la historia de {detras[1]}, que es lo que copia." if prestada else "")


def _del_subyacente(detras, base: pd.Series, sim) -> list:
    """Lo que copia el fondo, como dato aparte y con su nombre: no es historia del fondo."""
    if not detras or len(base) < 300:
        return []
    c = base / base.cummax() - 1
    return [{"nombre": f"Lo que copia: {detras[1]}", "valor": f"llegó a caer {S._p(-c.min() * 100, 0, False)}",
             "porque": f"Es la historia de {detras[1]} desde {base.index[0]:%m/%Y}, no la de {sim}. Sirve para ver qué puede pasar con lo que hay adentro del fondo."}]


def _balances(inst, fecha: str, clase: str) -> dict:
    if clase in ("cripto", "oro", "etf"):
        return {}
    tk = inst.yahoo_externo or inst.yahoo_local
    try:
        m = fundamentales.multiplos(tk, fecha)
    except Exception:  # noqa: BLE001
        return {}
    f = {k: v[0] for k, v in m.items()}
    f["_pierde"] = "P/E (12 meses)" in m and m["P/E (12 meses)"][0] is None
    f["_aviso"] = "Aviso" in m
    f["_pesos"] = clase == "argentina" and not fundamentales._en_usd(tk)
    return f


def reunir(inst, d: dict, fecha: str) -> dict:
    """Los números que necesita el puntaje, de las mismas fuentes que leen los agentes."""
    orig, local = d.get("original") or {}, d.get("df")
    larga = pd.Series(dtype=float)
    if not orig and (local is None or local.empty):
        raise ValueError(f"No encontré precios para {inst.ticker}.")
    if orig:
        c, moneda = orig["df"]["Close"].dropna(), "US$"
        factor = mercado.factor_pesos(local, orig["df"], inst.ticker)
    else:
        c, moneda, factor = local["Close"].dropna(), "$" if inst.tipo == "local" else SIMBOLOS.get(inst.moneda, inst.moneda), None
        if inst.tipo == "local":        # sin acción en Nueva York: se mide en dólares y se muestra en pesos de hoy
            usd = mercado.serie_en_usd(local, fecha)
            if len(usd) < 60 or usd.index[-1] != c.index[-1]:
                raise ValueError(f"No hay cobertura reciente y suficiente de dólar CCL para {inst.ticker}. "
                                 "No se emite una señal en pesos que pueda confundir la inflación con una suba.")
            k = float(c.iloc[-1] / usd.iloc[-1])
            c = usd * k
            try:
                larga = mercado.serie_en_usd(mercado.precios(inst.yahoo_local, fecha, 800), fecha) * k
            except Exception:  # noqa: BLE001
                pass
    if len(c) < 60:
        raise ValueError(f"{inst.ticker} tiene muy poca historia ({len(c)} ruedas) para evaluarlo: hacen falta al menos 60.")
    sim = orig.get("simbolo") or inst.yahoo_local or ""
    try:
        ctx = contexto.numeros(inst, fecha)
    except Exception:  # noqa: BLE001
        ctx = {"clase": contexto.clase_de(inst)}
    fondo, detras = contexto.propia(inst), contexto.subyacente(inst)
    larga = contexto._cierre(fondo, fecha, 365 * 6) if fondo else larga
    siete = sim.endswith("-USD")
    # Un ETF negociado en bolsa tiene ruedas, aunque lo que copia opere 24/7: todo se mira en días hábiles.
    if not siete and len(larga):
        larga = larga[larga.index.dayofweek < 5]
    base = contexto._cierre(detras[0], fecha, 365 * 6) if detras else pd.Series(dtype=float)
    base = base[base.index.dayofweek < 5] if not siete and len(base) else base
    # Un fondo nuevo no tiene años de historia: su movimiento habitual se estima con lo que copia, y se avisa. Precios y caídas, nunca.
    prestada = detras is not None and len(larga) < HISTORIA_MINIMA and len(base) >= HISTORIA_MINIMA
    ins = {"serie": S.medir(c, siete, base if prestada else larga), "contexto": ctx, "fundamentos": _balances(inst, fecha, ctx["clase"]),
           "moneda": moneda, "factor_pesos": factor, "clase": ctx["clase"]}
    ins["riesgo"] = S.riesgo(larga if len(larga) > 200 else c, contexto._cierre("SPY", fecha, 365 * 6), ins, {"datos": _otros_riesgos(inst, None if orig else local, fondo, fecha, ctx["clase"]) + _del_subyacente(detras, base, fondo)})
    # la serie larga tiene que ser del mismo precio que se muestra arriba
    igual = len(larga) and abs(float(larga.iloc[-1]) / float(c.iloc[-1]) - 1) < .1
    from ..instrumentos import nombre_fondo
    ins["historia"] = S.historia(larga if igual else None, moneda, nombre_fondo(fondo) or (
        (orig.get("nombre") or "").split(" en ")[0].split(" (")[0] if orig else inst.nombre_busqueda.split(" (")[0] if inst.es_exterior else ""),
                                 negocio=ctx["clase"] not in ("cripto", "oro", "etf"))
    ins["poca_historia"] = _poca_historia(larga if fondo else c, fondo or inst.ticker, detras, prestada, pd.Timestamp(fecha))
    ins["balance"] = contexto.balance_en_dias(fondo, fecha) if ctx["clase"] in ("empresa", "argentina") else None
    return ins


def _otros_riesgos(inst, local, fondo, fecha, clase) -> list:
    out = []
    b = contexto.balance_en_dias(fondo, fecha) if clase in ("empresa", "argentina") else None
    if b:
        out.append({"nombre": "Próximo balance", "valor": f"en {b[0]} días", "porque": f"Presenta resultados alrededor del {b[1]}. Ese día el precio puede saltar para cualquier lado y pasar de largo un stop."})
    # en un CEDEAR y en una acción que también cotiza afuera, la liquidez, el CCL y los costos de BYMA van en "Operar desde Argentina" (operar.py): no son riesgo del activo
    if inst.tipo == "local" and local is not None and len(local) > 20 and "Volume" in local:
        v = float((local["Close"] * local["Volume"]).tail(20).median())
        if v > 0:
            q = "Se opera mucho: es fácil entrar y salir." if v > 1e9 else "Se opera lo suficiente para montos chicos." if v > 5e7 else "Se opera poco: puede costar vender rápido o a buen precio."
            out.append({"nombre": "Cuánto se opera por día en BYMA", "valor": f"$ {S._d(v / 1e6, 0)} millones", "porque": q})
    from ..expectativas import META
    if META.get(inst.ticker, ("", "", ""))[2] == "apalancado":
        out.append({"nombre": "Es apalancado", "valor": "muy riesgoso", "porque": "Multiplica el movimiento de cada día. Si el mercado sube y baja mucho, pierde valor aunque termine igual: no está pensado para tenerlo meses."})
    return out


def _en_su_mercado(inst, original: bool = True):
    """El costo que entra en el cartel es el de operar el activo original donde cotiza. El de BYMA se informa aparte: si no, la misma
    NVIDIA podía dar COMPRAR como acción y MANTENER como CEDEAR, y Galicia distinto por su ADR que por su acción."""
    if inst.tipo not in ("cedear", "local") or not original:
        return inst
    from ..instrumentos import Instrumento
    return Instrumento(inst.yahoo_externo, "exterior", inst.yahoo_externo, None, None, inst.nombre_busqueda)


def calcular(inst, d: dict, fecha: str) -> dict:
    """Los seis plazos ya decididos, más el riesgo. Sin IA."""
    ins = reunir(inst, d, fecha)
    costo = S.costo_ida_vuelta(_en_su_mercado(inst, bool(d.get("original"))), ins["serie"]["ultimo"])
    plazos, acarreo = {}, {}
    for k in S.PLAZOS:
        p = S.un_plazo(ins, k, costo)
        mov = p.pop("_mov")
        b = ins["balance"]
        if b and b[0] <= p["dias"]:
            p["evento"] = f"Presenta balance el {b[1]}, dentro de este plazo: ese día puede moverse más que lo normal."
        plazos[k] = p
        acarreo[p["nombre"]] = mov
    falta = [S.PARTES[k] for k in ("empresa", "precio") if not any(x["id"] == k for x in plazos["1a"]["partes"])]
    nota = ""
    if falta:
        que = {"cripto": "Una cripto no tiene balances", "oro": "El oro y la plata no tienen balances", "etf": "Un fondo (ETF) no tiene balances propios"}.get(ins["clase"], "No hay datos suficientes y confiables de sus balances")
        if falta == [S.PARTES["precio"]]:
            que = "No pudimos calcular con confianza si está cara o barata (sus balances están en otra moneda, incompletos o con ganancias fuera de lo común)"
        nota = f"{que}: el puntaje sale sin {' ni '.join(x.lower() for x in falta)}. Lo que falta no suma ni resta: su peso se reparte entre lo demás."
    if inst.tipo == "local" and not d.get("original"):
        nota = (nota + " " if nota else "") + "Los cálculos se hacen en dólares CCL (con cobertura reciente), y se muestran en pesos de hoy."
    detras = contexto.subyacente(inst)
    if detras:
        nota = (nota + " " if nota else "") + f"El precio, el puntaje y los niveles son los de {contexto.propia(inst)}, no los de {detras[1]}."
    if ins["poca_historia"]:
        nota = (nota + " " if nota else "") + ins["poca_historia"]
    return {"plazos": plazos, "riesgo": ins["riesgo"], "historia": ins["historia"], "nota": nota, "moneda": ins["moneda"], "factor_pesos": ins["factor_pesos"], "precio": ins["serie"]["ultimo"],
            "clase": ins["clase"], "movimientos": acarreo}


_PUNTOS = re.compile(r"[^\n]*[+\-−‑–]\s?\d+(?:[.,]\d+)?\s?(?:pts?\b|puntos\b(?! b[áa]sicos| porcentuales))[^\n]*\n?", re.I)


def sin_puntos_inventados(t: str) -> str:
    """Saca los renglones donde la IA le pone puntos a un hecho ('MACD positivo: +5 pts'): esa cuenta la hace solo la página."""
    return _YOY.sub("contra un año atrás", _PUNTOS.sub("", t or "")).strip()


_URL = re.compile(r"(https?://\S+)")


def numeros_ar(t: str) -> str:
    """Los números que la IA copia al estilo inglés (1,751.30 o 37.59) quedan como se escriben acá (1.751,30 y 37,59)."""
    def uno(x):
        x = re.sub(r"(?<![\w.,/])(\d{1,3}(?:,\d{3})+)\.(\d+)", lambda m: m[1].replace(",", ".") + "," + m[2], x)
        x = re.sub(r"(?<=\$)(\s?)(\d{1,3}(?:,\d{3})+)(?!\d|[.,]\d)", lambda m: m[1] + m[2].replace(",", "."), x)
        x = re.sub(r"(?<![\w.,/])(\d{1,3}(?:,\d{3})+)(?=\s*(?:USD|ARS|pesos|d[óo]lares)\b)", lambda m: m[1].replace(",", "."), x)
        return re.sub(r"(?<![\w.,/])(\d+)\.(\d{1,2})(?!\d|[.,/]\d)", r"\1,\2", x)
    return "".join(x if x.startswith("http") else uno(x) for x in _URL.split(t or ""))


def limpiar(t: str, informe: bool = False) -> str:
    """Lo que escribió la IA, sin puntos inventados y con los números al estilo argentino."""
    t = numeros_ar(sin_puntos_inventados(t))
    t = re.sub(r"\btasa interna de (?:retorno|rendimiento)\s*\(TIR,\s*", "TIR (", t, flags=re.I)        # se la llama siempre TIR
    t = re.sub(r"\btasa interna de (?:retorno|rendimiento)(?:\s*\(TIR\))?", "TIR", t, flags=re.I)
    t = re.sub(r"\bTIR \(TIR(?:,\s*([^)]*))?\)", lambda m: f"TIR ({m[1]})" if m[1] else "TIR", t)
    t = re.sub(r"contado con liquidation", "Contado con Liquidación", t, flags=re.I)
    t = re.sub(r"\bfugar (?:divisas|d[óo]lares|capitales)(?: al exterior)?", "tener dólares afuera", t, flags=re.I)
    # los rótulos sirven para que la IA separe el dato de la opinión; a quien lee se le muestran en palabras comunes
    t = re.sub(r"\bHECHO:\s*(\w)", lambda m: m[1].upper(), t)
    t = re.sub(r"\bINTERPRETACI[OÓ]N:\s*", "Cómo lo leemos: ", re.sub(r"\bESCENARIO:\s*", "Un caso posible: ", t))
    t = sin_promesas(t)
    if informe and 0 < t.find("**Qué muestran los datos") < 400:       # saludos y presentaciones ("Como analista de la mesa...")
        t = t[t.find("**Qué muestran los datos"):]
    return t


_LLEGA = r"(?:buscará|alcanzará|tocará|llegará (?:a|al|hasta)|irá (?:a|al|hacia|hasta)|subirá (?:a|al|hasta)|bajará (?:a|al|hasta)|caerá (?:a|al|hasta))"      # solo con tilde: «si alcanzara» ya es condicional


def sin_promesas(t: str) -> str:
    """El objetivo es un precio para ordenar la salida y el que cambia el cartel es una cuenta: ninguno es un pronóstico. La IA a veces los escribe como si lo fueran."""
    t = re.sub(rf"\b(?:{_LLEGA}) (?:el |la |un |una )?(objetivo|stop)\b", lambda m: f"podría llegar al {m[1].lower()}", t, flags=re.I)
    t = re.sub(rf"\b{_LLEGA}(?= (?:los |las |la zona de |los? )?(?:US\$|USD|\$)? ?\d)", "podría llegar a", t, flags=re.I)
    t = re.sub(r"\b(p)recio (?:proyectado|esperado|objetivo)\b", r"\1recio de salida", t, flags=re.I)
    return re.sub(r",? como objetivo(?= (?:a un|a \d|de largo|de mediano|donde|\.|,)|[.,;])", "", t, flags=re.I)


def solo_perfil(t: str) -> str:
    """Cada perfil de riesgo da su lectura en un párrafo: a veces la IA sigue y copia un informe entero abajo, con sus títulos."""
    m = re.search(r"\n\s*(?:\*\*|#)", t or "")
    return t[:m.start()].strip() if m and m.start() >= 150 else t


def _sin_ccl(t: str) -> str:
    """En un activo de afuera el dólar CCL no entra en el puntaje: no puede aparecer como el porqué de ninguna parte."""
    return " ".join(f for f in _frases(t) if not re.search(r"\bCCL\b|contado con liq", f, re.I)).strip()


_YOY = re.compile(r"\b(?:YoY|a/a|y/y)\b", re.I)
_PESA = re.compile(r"\b(pes[ao]n?|rest[ao]n?|baj[ao]n?|puntaje|puntuaci[oó]n|evaluaci[oó]n|cartel|nota|en contra)\b", re.I)
_RIESGO = re.compile(r"volatil|\briesgo\b(?! pa[ií]s)", re.I)


def _frases(t) -> list:
    return re.split(r"(?<=[.!?])\s+", str(t or "").strip())


def riesgo_sin_puntaje(t: str) -> str:
    """El riesgo no suma ni resta puntos: se saca la frase donde la IA dice que pesa en el cartel."""
    return " ".join(f for f in _frases(t) if not re.search(r"\bpes[ao]n?\b|puntaje|puntuaci|evaluaci|cartel", f, re.I)).strip()


def _resumen(t, calculado: str) -> str:
    """El resumen de la IA, salvo que le cargue el cartel al riesgo o a la volatilidad: ahí vale el calculado."""
    t = limpiar(str(t or ""))
    return calculado if not t or any(_RIESGO.search(f) and _PESA.search(f) for f in _frases(t)) else t


def _lista(x, n=4) -> list:
    return [str(t).strip() for t in x if str(t).strip()][:n] if isinstance(x, list) else []


def armar(cal: dict, plazo: str, j: dict | None, filtro=None, con_argentina: bool = True) -> dict:
    """La decisión completa. `j` es lo que explicó la IA; si no vino bien, queda el texto calculado. `filtro`: en un activo de afuera, saca
    lo que hable del dólar o de la plaza local. `con_argentina`: si corresponde mostrar ese bloque del contexto."""
    j = j if isinstance(j, dict) else {}
    p, f = cal["plazos"][plazo], cal["factor_pesos"]
    pq = j.get("porque") if isinstance(j.get("porque"), dict) else {}
    d = {"decision": p["decision"], "plazo": plazo, "plazo_nombre": p["nombre"], "puntaje": p["puntaje"], "plazos": cal["plazos"], "riesgo": cal["riesgo"], "historia": cal.get("historia"), "nota": cal["nota"],
         "moneda": cal["moneda"], "factor_pesos": f, "precio": cal["precio"], "clase": cal["clase"], "contexto": {k: {**v, "texto": limpiar(v.get("texto"))} for k, v in (D._contexto(j.get("contexto")) or {}).items()},
         "porque": {k: t for k in [x["id"] for x in p["partes"]] + ["riesgo"] if (t := limpiar(riesgo_sin_puntaje(pq.get(k)) if k == "riesgo" else _sin_ccl(pq.get(k)) if cal["clase"] != "argentina" else str(pq.get(k) or "")))}, "mirar": [limpiar(x) for x in _lista(j.get("mirar"))],
         "resumen": _resumen(j.get("resumen"), p["resumen"]), "horizonte_dias": p["dias"],
         "confianza": None, "confianza_calibrada": False, "version_puntaje": S.VERSION,
         "niveles": p["decision"] == "COMPRAR",
         "entrada": p.get("entrada"), "stop": p.get("stop"), "objetivo": p.get("objetivo"), "ratio": p.get("ratio"),
         "stop_loss_pct": p.get("stop_pct", 0.0), "take_profit_pct": p.get("objetivo_pct", 0.0), "controles": [],
         # con este tamaño, si se toca el stop se pierde cerca de 1% del capital
         "exposicion": round(min(.2, 1 / p["stop_pct"]), 2) if p.get("stop_pct") else 0.0}
    if filtro is not None:
        d["contexto"] = {k: {**v, "texto": t} for k, v in d["contexto"].items() if (con_argentina or k != "argentina") and (t := filtro(v["texto"]))}
        d["porque"] = {k: t for k, v in d["porque"].items() if (t := filtro(v))}
        d["mirar"] = [t for x in d["mirar"] if (t := filtro(x))]
        d["resumen"] = filtro(d["resumen"]) or p["resumen"]
    if cal.get("bono"):
        d["bono"] = cal["bono"]
    d["en_pesos"] = {k: round(d[k] * f, 2) if f and d.get(k) else None for k in ("entrada", "stop", "objetivo")}
    return d
