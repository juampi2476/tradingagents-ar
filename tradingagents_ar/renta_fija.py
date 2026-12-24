"""Renta fija: ficha de cada bono o letra para los agentes de IA y el comparador "¿qué rinde más?".

Tipos que se analizan:
  - soberano en dólares (Bonares y Globales 2029-2046): TIR, duration, paridad y flujo calculados en bonos.py,
    serie de precios en dólares MEP (especie D) de data912;
  - bono CER: TIR real (ArgentinaDatos / Docta Capital);
  - letra o bono a tasa fija en pesos (LECAP / BONCAP): TNA, TEA y TEM (ArgentinaDatos).
Para CER y tasa fija no hay serie histórica gratuita: se analizan por su tasa, su lugar en la curva y la
inflación esperada (REM del BCRA). Es información, no una recomendación.
"""
from __future__ import annotations

import datetime as dt

from . import bonos, mercado_ar

AR = dt.timezone(dt.timedelta(hours=-3))


def _hoy() -> dt.date:
    return dt.datetime.now(AR).date()


def letras() -> list[dict]:
    d = mercado_ar._get(f"{mercado_ar.AD}/finanzas/letras", ttl=3) or {}
    out = []
    for x in (d.get("letras", []) if isinstance(d, dict) else []):
        try:
            if str(x.get("monedaCupon", "ARS")).upper() != "ARS" or x.get("teaPorcentaje") is None:
                continue
            out.append({"ticker": str(x["ticker"]).upper(), "precio": x.get("precioArs"), "tna": float(x["tnaPorcentaje"]),
                        "tea": float(x["teaPorcentaje"]), "tem": float(x["temPorcentaje"]),
                        "vence": str(x["fechaVencimiento"])[:10], "dias": int(x["diasAlVencimiento"]),
                        "duration": x.get("duracionAnios"), "var_dia": x.get("variacionPorcentaje")})
        except Exception:  # noqa: BLE001
            continue
    return sorted([x for x in out if x["dias"] > 0], key=lambda x: x["dias"])


def base(ticker: str) -> str:
    """AL30D / AL30C -> AL30 (la ficha es del bono, no de la especie)."""
    t = ticker.upper().strip().replace(".BA", "")
    if len(t) == 5 and t[-1] in "DC" and t[:-1] in bonos.SOBERANOS:
        return t[:-1]
    return t


def clasificar(ticker: str) -> str | None:
    t = base(ticker)
    if t in bonos.SOBERANOS:
        return "soberano_usd"
    if any(b["ticker"] == t for b in bonos._cer(_hoy())):
        return "cer"
    if any(x["ticker"] == t for x in letras()):
        return "tasa_fija"
    return None


def _ajustar_pagos(df, serie: str):
    """Baja los precios anteriores a cada pago en la misma proporción, como se hace con los dividendos: el día que paga, el
    bono baja casi lo mismo que se cobra, y sin esto parecía una caída del 15 %."""
    df = df.copy()
    liq = [bonos._habil_siguiente(d.date()) for d in df.index]          # quien compra ese día cobra los pagos posteriores
    for f in bonos.flujos(serie):
        antes = [k for k, x in enumerate(liq) if x < f["fecha"]]
        if antes and len(antes) < len(df) and f["total"] > 0:
            n = len(antes)
            k = 1 - f["total"] / float(df["Close"].iloc[n - 1])
            if 0 < k < 1:
                df.iloc[:n, [df.columns.get_loc(c) for c in ("Open", "High", "Low", "Close")]] *= k
    return df


def historia(ticker: str):
    """Serie diaria (OHLC) en dólares MEP de un soberano, de data912 (especie D). Vacía si no hay."""
    import pandas as pd
    t = base(ticker)
    if t not in bonos.SOBERANOS:
        return pd.DataFrame()
    d = mercado_ar._get(f"{mercado_ar.D912}/historical/bonds/{t}D", ttl=12) or []
    df = pd.DataFrame(d if isinstance(d, list) else [])
    if df.empty or not {"date", "o", "h", "l", "c"} <= set(df.columns):
        return pd.DataFrame()
    df = df.rename(columns={"o": "Open", "h": "High", "l": "Low", "c": "Close", "v": "Volume"})
    df.index = pd.to_datetime(df.pop("date"))
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if "Volume" not in df:
        df["Volume"] = 0.0
    df = df[["Open", "High", "Low", "Close", "Volume"]].astype(float)
    df = df[df["Close"] > 0]
    df = _ajustar_pagos(df, bonos.SOBERANOS[t][0])
    r = df["Close"].pct_change().abs()
    return df[~(r > 0.15)].tail(500)          # saltos de más de 15 % en un día son errores de carga


def _mas_cercano(lista: list[dict], dias: int) -> dict | None:
    return min(lista, key=lambda x: abs(x["dias"] - dias)) if lista else None


NOTICIAS = {"soberano_usd": "bonos argentinos riesgo país", "cer": "bonos CER inflación Argentina",
            "tasa_fija": "LECAP tasa fija licitación Tesoro"}


# ------------------------------------------------------------------ REM (expectativas del BCRA)
# ArgentinaDatos tarda en cargar cada REM nuevo (en diciembre de 2026 todavía tenía el de octubre: 21,8 % de inflación
# a 12 meses, cuando el de noviembre ya decía 23,5 %). Por eso primero se prueba la planilla oficial del BCRA de los
# últimos dos meses y, si no se puede leer, se usa ArgentinaDatos avisando de qué mes es.
URL_REM = ("https://www.bcra.gob.ar/archivos/Pdfs/PublicacionesEstadisticas/informes/"
           "relevamiento-expectativas-mercado-tablas-{a}-{m:02d}.xlsx")
MESES = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "oct": 10,
         "nov": 11, "dic": 12}


def _fecha_ref(texto: str) -> str | None:
    """'var. % i.a.; nov-27' o '$/USD; nov-27' -> '2027-11-01'."""
    import re
    m = re.search(r"([a-záé]{3})[-/ ](\d{2,4})", str(texto).lower())
    if not m or m.group(1)[:3] not in MESES:
        return None
    anio = int(m.group(2)) + (2000 if len(m.group(2)) == 2 else 0)
    return f"{anio}-{MESES[m.group(1)[:3]]:02d}-01"


def leer_planilla_rem(contenido: bytes) -> dict | None:
    """Busca en la planilla del REM la mediana de inflación (IPC nivel general) y de tipo de cambio para los próximos
    12 meses. Tolerante al formato: recorre todas las hojas buscando la fila de encabezados con 'Mediana'."""
    import io
    from openpyxl import load_workbook
    try:
        libro = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
    except Exception:  # noqa: BLE001
        return None
    out = {}
    for hoja in libro.worksheets:
        col_med = None
        var_en_col0 = False
        indicador = ""
        for fila in hoja.iter_rows(values_only=True):
            celdas = [("" if c is None else str(c)).strip() for c in fila]
            llenas = [c for c in celdas if c]
            # Fila de título de un bloque (p. ej. "Precios minoristas (IPC nivel general-Nacional; INDEC)" o
            # "Tipo de cambio nominal"): una sola celda con texto. Las de encabezados ("Período | Referencia |
            # Mediana ...") y las de datos tienen varias.
            if len(llenas) == 1 and not llenas[0].lower().startswith(("próx", "prox")):
                indicador = llenas[0].lower()
                continue
            if any(c.lower() == "mediana" for c in celdas):
                col_med = next(i for i, c in enumerate(celdas) if c.lower() == "mediana")
                # Si la primera columna del encabezado no es el período, ahí va el nombre de la variable.
                var_en_col0 = celdas[0].lower() not in ("período", "periodo")
                continue
            if col_med is None:
                continue
            if var_en_col0 and celdas[0] and not celdas[0].lower().startswith(("próx", "prox")):
                indicador = celdas[0].lower()
            texto = " ".join(celdas).lower()
            if "próx. 12 meses" not in texto and "proximos 12 meses" not in texto and "próximos 12 meses" not in texto:
                continue
            try:
                med = float(str(fila[col_med]).replace(",", "."))
            except (TypeError, ValueError, IndexError):
                continue
            ref = next((_fecha_ref(c) for c in celdas if _fecha_ref(c)), None)
            if "ipc nivel general" in indicador and "inflacion" not in out and 0 < med < 300:
                out["inflacion"], out["inflacion_ref"] = med / 100, ref
            elif indicador.startswith("tipo de cambio") and "tc" not in out and 50 < med < 100000:
                out["tc"], out["tc_ref"] = med, ref
    return out if {"inflacion", "tc"} <= set(out) else None


def _rem_bcra(hoy: dt.date) -> dict:
    """Baja la planilla del REM del BCRA (último o anteúltimo mes). Devuelve los datos o {"error": motivo}."""
    import requests
    errores = []
    for atras in (1, 2):
        a, m = hoy.year, hoy.month - atras
        while m <= 0:
            a, m = a - 1, m + 12
        try:
            r = requests.get(URL_REM.format(a=a, m=m), timeout=15, headers={"User-Agent": "Mozilla/5.0"})
        except Exception as e:  # noqa: BLE001
            errores.append(f"{a}-{m:02d}: {type(e).__name__}")
            continue
        if r.status_code != 200 or len(r.content) < 5000:
            errores.append(f"{a}-{m:02d}: HTTP {r.status_code}")
            continue
        datos = leer_planilla_rem(r.content)
        if datos:
            return {**datos, "informe": f"{a}-{m:02d}", "fuente": "BCRA (planilla del REM)"}
        errores.append(f"{a}-{m:02d}: formato no reconocido")
    return {"error": "; ".join(errores)}


def _rem_argentinadatos() -> dict | None:
    crudo = mercado_ar._get(f"{mercado_ar.AD}/finanzas/rem/ultimo", ttl=24) or []
    out = {"fuente": "ArgentinaDatos (REM del BCRA)"}
    for x in crudo if isinstance(crudo, list) else []:
        if x.get("muestra") != "todos" or x.get("periodoTipo") != "proximos_12_meses":
            continue
        ind = (x.get("indicador") or "").lower()
        if "ipc nivel general" in ind:
            out.update(inflacion=float(x["mediana"]) / 100, inflacion_ref=x.get("referenciaFecha"))
        elif ind.startswith("tipo de cambio"):
            out.update(tc=float(x["mediana"]), tc_ref=x.get("referenciaFecha"))
        out["informe"] = x.get("informe") or str(x.get("fecha", ""))[:7]
    return out if "inflacion" in out else None


def rem_actual() -> dict:
    """Expectativas del REM más nuevas disponibles, con el mes del relevamiento y si está desactualizado.
    Primero la planilla del BCRA (se guarda 12 h si se pudo leer; si falla se reintenta a la hora siguiente)
    y si no, ArgentinaDatos, que a veces tarda semanas en cargar el relevamiento nuevo."""
    from .datos.cache import cacheado
    hoy = _hoy()
    ahora = dt.datetime.now()
    d = cacheado(f"rem_bcra|{hoy.isoformat()}", lambda: (lambda x: None if "error" in x else x)(
        cacheado(f"rem_bcra_intento|{hoy.isoformat()}|{ahora:%H}", lambda: _rem_bcra(hoy), ttl_horas=1)), ttl_horas=12)
    if not d:
        fallo = cacheado(f"rem_bcra_intento|{hoy.isoformat()}|{ahora:%H}", lambda: _rem_bcra(hoy), ttl_horas=1) or {}
        d = dict(cacheado("rem_argentinadatos", _rem_argentinadatos, ttl_horas=6) or {})
        if d and fallo.get("error"):
            d["error_bcra"] = fallo["error"]
    d = dict(d)
    if d.get("informe"):
        a, m = (int(x) for x in d["informe"].split("-")[:2])
        # el REM de un mes se publica a principios del mes siguiente: más de 70 días es que hay uno más nuevo
        d["desactualizado"] = (hoy - dt.date(a, m, 1)).days > 70
    return d


def _inflacion_esperada() -> float | None:
    return rem_actual().get("inflacion")


def ficha(ticker: str) -> dict | None:
    """Todo lo que hace falta para analizar el bono: tasa, plazo, riesgo y con qué compararlo."""
    t, tipo = base(ticker), clasificar(ticker)
    hoy = _hoy()
    if tipo == "soberano_usd":
        p = bonos.panel(hoy)
        m = next((x for x in p["soberanos"] if x["ticker"] == t), None)
        if not m:
            return None
        par = next((x for x in p["pares_ley"] if t in (x["global"], x["bonar"])), None)
        return {"ticker": t, "tipo": tipo, "nombre": m["nombre"], "moneda": "USD", "precio": m["precio_usd"],
                "var_dia": m.get("var_dia"), "metricas": m, "par_ley": par, "riesgo_pais": p.get("riesgo_pais"),
                "curva": [{"ticker": x["ticker"], "ley": x["ley"], "tir": x["tir"], "duration": x["duration"]}
                          for x in p["soberanos"]], "pares": p["soberanos"]}
    if tipo == "cer":
        cer = bonos._cer(hoy)
        b = next(x for x in cer if x["ticker"] == t)
        lecap = _mas_cercano(letras(), b["dias"])
        infl = _inflacion_esperada()
        out = {"ticker": t, "tipo": tipo, "nombre": f"Bono CER {t}", "moneda": "ARS", "pares": cer, "precio": b["precio"],
               "var_dia": None, "metricas": b, "curva": [{"ticker": x["ticker"], "tir": x["tir"], "dias": x["dias"]}
                                                          for x in cer],
               "inflacion_rem_12m": round(infl * 100, 1) if infl is not None else None}
        pf = mercado_ar.tasas_hoy().get("pf_tna")
        out["plazo_fijo_tna"] = round(pf * 100, 2) if pf else None
        if lecap:   # inflación que hace empatar al bono CER con la tasa fija del mismo plazo
            out["tasa_fija_comparable"] = lecap
            out["inflacion_breakeven"] = round(((1 + lecap["tea"] / 100) / (1 + b["tir"] / 100) - 1) * 100, 1)
        return out
    if tipo == "tasa_fija":
        ls = letras()
        x = next(y for y in ls if y["ticker"] == t)
        tasas = mercado_ar.tasas_hoy()
        cer = bonos._cer(hoy)
        c = _mas_cercano([b for b in cer if b["dias"] > 20], x["dias"])
        infl = _inflacion_esperada()
        out = {"ticker": t, "tipo": tipo, "nombre": f"Letra / bono a tasa fija {t}", "moneda": "ARS", "pares": ls,
               "precio": x["precio"], "var_dia": x.get("var_dia"), "metricas": x,
               "curva": [{"ticker": y["ticker"], "tea": y["tea"], "dias": y["dias"]} for y in ls],
               "plazo_fijo_tna": round(tasas["pf_tna"] * 100, 2) if tasas.get("pf_tna") else None,
               "caucion_tna": round(tasas["caucion_tna"] * 100, 2) if tasas.get("caucion_tna") else None,
               "inflacion_rem_12m": round(infl * 100, 1) if infl is not None else None}
        if c:
            out["cer_comparable"] = c
            out["inflacion_breakeven"] = round(((1 + x["tea"] / 100) / (1 + c["tir"] / 100) - 1) * 100, 1)
        return out
    return None


def reporte(f: dict) -> str:
    """Texto para los agentes (reemplaza al informe de balances de una empresa)."""
    if not f:
        return "Sin datos del bono."
    m = f["metricas"]
    if f["tipo"] == "soberano_usd":
        txt = (f"### {f['ticker']} ({f['nombre']}), soberano en dólares, ley {m['ley']}, vence {m['vence']}\n"
               f"Precio US$ {m['precio_usd']} cada 100 VN original (incluye {m['corridos']} de intereses corridos). "
               f"TIR {m['tir']} % efectiva anual, duration modificada {m['duration']} años, paridad {m['paridad']} %, "
               f"valor técnico {m['valor_tecnico']}, residual {m['residual']} %, cupón vigente {m['cupon']} %, "
               f"current yield {m['current_yield']} %. Próximo pago {m['proximo_pago']['fecha']}: "
               f"US$ {m['proximo_pago']['total']} c/100 (interés {m['proximo_pago']['interes']}, amortización "
               f"{m['proximo_pago']['amortizacion']}).\n")
        if f.get("riesgo_pais"):
            txt += f"Riesgo país: {f['riesgo_pais']['valor']:.0f} puntos ({f['riesgo_pais']['fecha']}).\n"
        if f.get("par_ley"):
            p = f["par_ley"]
            txt += (f"Diferencia de TIR por ley: {p['bonar']} (ley argentina) rinde {p['diferencia_tir']:+.2f} pp "
                    f"más que {p['global']} (ley Nueva York).\n")
        txt += "Curva soberana en dólares (TIR % / duration): " + ", ".join(
            f"{c['ticker']} {c['tir']}/{c['duration']}" for c in f["curva"]) + ".\n"
        txt += "Flujo de fondos futuro (fecha: total c/100): " + ", ".join(
            f"{x['fecha']}: {x['total']:.2f}" for x in m["flujos"][:12]) + (" …" if len(m["flujos"]) > 12 else "") + "\n"
        return txt
    if f["tipo"] == "cer":
        txt = (f"### {f['ticker']}, bono en pesos que ajusta por inflación (CER), vence {m['vence']} "
               f"({m['dias']} días)\nPrecio $ {m['precio']}. TIR real {m['tir']:+.2f} % anual "
               f"(lo que rinde por encima de la inflación)"
               + (f", duration {m['duration']} años" if m.get("duration") else "") + ". La TIR real puede diferir 1-2 "
               "puntos entre fuentes según cómo se tome el rezago del CER: no sobreinterpretes diferencias chicas.\n")
        if f.get("inflacion_rem_12m") is not None:
            r = rem_actual()
            txt += (f"Inflación esperada a 12 meses (REM del BCRA, mediana, relevamiento {r.get('informe', '?')}"
                    + (", puede haber uno más nuevo" if r.get("desactualizado") else "") + f"): {f['inflacion_rem_12m']} %.\n")
        if f.get("tasa_fija_comparable"):
            l = f["tasa_fija_comparable"]
            txt += (f"Tasa fija de plazo parecido: {l['ticker']} ({l['dias']} días) TEA {l['tea']} %. Inflación "
                    f"'breakeven' (la que hace empatar CER y tasa fija): {f['inflacion_breakeven']} % anual. Si esperás "
                    "más inflación que eso conviene el CER; si esperás menos, la tasa fija.\n")
        txt += "Curva CER (TIR real % / días): " + ", ".join(f"{c['ticker']} {c['tir']}/{c['dias']}" for c in f["curva"]) + ".\n"
        return txt
    txt = (f"### {f['ticker']}, letra/bono a tasa fija en pesos (LECAP/BONCAP), vence {m['vence']} ({m['dias']} días)\n"
           f"Precio $ {m['precio']}. TNA {m['tna']} %, TEA {m['tea']} %, TEM {m['tem']} %.\n")
    if f.get("plazo_fijo_tna"):
        txt += f"Plazo fijo (mediana de bancos, BCRA): TNA {f['plazo_fijo_tna']} %. "
    if f.get("caucion_tna"):
        txt += f"Caución: TNA {f['caucion_tna']} %."
    txt += "\n"
    if f.get("inflacion_rem_12m") is not None:
        txt += f"Inflación esperada a 12 meses (REM): {f['inflacion_rem_12m']} %. Tasa real esperada ≈ " \
               f"{((1 + m['tea'] / 100) / (1 + f['inflacion_rem_12m'] / 100) - 1) * 100:+.1f} % anual.\n"
    if f.get("cer_comparable"):
        c = f["cer_comparable"]
        txt += (f"Bono CER de plazo parecido: {c['ticker']} ({c['dias']} días) TIR real {c['tir']:+.2f} %. Inflación "
                f"breakeven: {f['inflacion_breakeven']} % anual.\n")
    txt += "Curva de tasa fija (TEA % / días): " + ", ".join(f"{c['ticker']} {c['tea']}/{c['dias']}" for c in f["curva"]) + ".\n"
    return txt


def fundamentos_pagina(f: dict) -> dict | None:
    """Mismo formato que los fundamentos de una empresa, para mostrar la ficha en la página."""
    if not f:
        return None
    m = f["metricas"]
    if f["tipo"] == "soberano_usd":
        mult = [("TIR", f"{m['tir']:.2f} %"), ("Duration", f"{m['duration']:.2f} años"), ("Paridad", f"{m['paridad']:.1f} %"),
                ("Valor técnico", f"{m['valor_tecnico']:.2f}"), ("Residual", f"{m['residual']:.1f} %"),
                ("Cupón", f"{m['cupon']:.3f} %"), ("Current yield", f"{m['current_yield']:.2f} %"),
                ("Próximo pago", f"{m['proximo_pago']['fecha']} · US$ {m['proximo_pago']['total']:.2f}")]
        desc = (f"Bono de la República Argentina en dólares, ley {m['ley']}, vence el {m['vence']}. Paga intereses y "
                "amortiza cada 9 de enero y 9 de julio. La TIR supone que el país paga todo en término.")
        sector, ind = "Renta fija · soberano en dólares", f"Ley {m['ley']}"
    elif f["tipo"] == "cer":
        mult = [("TIR real", f"{m['tir']:+.2f} %"), ("Vence", m["vence"]), ("Días", str(m["dias"]))]
        if m.get("duration"):
            mult.append(("Duration", f"{m['duration']:.2f} años"))
        if f.get("inflacion_breakeven") is not None:
            mult.append(("Inflación breakeven", f"{f['inflacion_breakeven']:.1f} %"))
        if f.get("inflacion_rem_12m") is not None:
            mult.append(("Inflación esperada (REM)", f"{f['inflacion_rem_12m']:.1f} %"))
        desc = ("Bono del Tesoro en pesos que ajusta el capital por inflación (CER): rinde la inflación más la TIR real. "
                "La inflación breakeven es la que lo hace empatar con una tasa fija del mismo plazo.")
        sector, ind = "Renta fija · ajusta por CER", "Pesos"
    else:
        mult = [("TEA", f"{m['tea']:.2f} %"), ("TEM", f"{m['tem']:.2f} %"), ("TNA", f"{m['tna']:.2f} %"),
                ("Vence", m["vence"]), ("Días", str(m["dias"]))]
        if f.get("plazo_fijo_tna"):
            mult.append(("Plazo fijo TNA", f"{f['plazo_fijo_tna']:.2f} %"))
        if f.get("inflacion_breakeven") is not None:
            mult.append(("Inflación breakeven", f"{f['inflacion_breakeven']:.1f} %"))
        desc = "Letra o bono del Tesoro en pesos a tasa fija: sabés hoy cuánto cobrás al vencimiento."
        sector, ind = "Renta fija · tasa fija en pesos", "LECAP / BONCAP"
    return {"ticker": f["ticker"], "empresa": f["nombre"], "sector": sector, "industria": ind, "pais": "Argentina",
            "descripcion": desc, "multiplos": [{"nombre": n, "texto": v} for n, v in mult]}


# ------------------------------------------------------------------ comparador: ¿qué rinde más?

PLAZOS = (30, 90, 180, 365)


def comparador() -> dict:
    """Rendimiento esperado anualizado, en pesos y en dólares, de cada alternativa a cada plazo.
    Plazo fijo, caución y tasa fija son tasas pactadas; CER y dólares dependen de la inflación y la devaluación
    esperadas (REM del BCRA, mediana) y los soberanos además de que el país pague."""
    hoy = _hoy()
    tasas = mercado_ar.tasas_hoy()
    r = rem_actual()
    infl = r.get("inflacion")
    mep = may = None
    try:
        from .datos import macro
        s1, s2 = macro.dolar_historico("bolsa"), macro.dolar_historico("mayorista")
        mep = float(s1.iloc[-1]) if s1 is not None and len(s1) else None
        may = float(s2.iloc[-1]) if s2 is not None and len(s2) else None
    except Exception:  # noqa: BLE001
        pass
    base_tc = may or mep            # el REM pronostica el dólar mayorista: la brecha se supone constante
    dev = None
    if r.get("tc") and base_tc:
        dev = r["tc"] / base_tc - 1
        if r.get("tc_ref"):          # el pronóstico es el promedio de un mes (p. ej. nov-27): se toma la mitad de ese
            dias = (dt.date.fromisoformat(str(r["tc_ref"])[:10]) + dt.timedelta(days=14) - hoy).days  # mes y se lleva a un año
            if 150 <= dias <= 500:
                dev = (1 + dev) ** (365 / dias) - 1
    # los CER de menos de 2 meses tienen TIR muy ruidosas (unas pocas operaciones mueven mucho la tasa): no se comparan
    ls, cer = letras(), [b for b in bonos._cer(hoy) if b["dias"] >= 60 and -10 < b["tir"] < 15]
    sob = {m["ticker"]: m for m in bonos.panel(hoy)["soberanos"]}

    def en_usd(tea_ars):
        return None if dev is None or tea_ars is None else round(((1 + tea_ars / 100) / (1 + dev) - 1) * 100, 1)

    def en_ars(tea_usd):
        return None if dev is None or tea_usd is None else round(((1 + tea_usd / 100) * (1 + dev) - 1) * 100, 1)

    filas = []
    for d in PLAZOS:
        op = []
        if tasas.get("pf_tna"):
            tea = ((1 + tasas["pf_tna"] * 30 / 365) ** (365 / 30) - 1) * 100
            op.append({"que": "Plazo fijo (mediana bancos)", "detalle": f"TNA {tasas['pf_tna'] * 100:.1f} %", "tipo": "pactada",
                       "ars": round(tea, 1)})
        if tasas.get("caucion_efectiva"):
            op.append({"que": "Caución colocadora", "detalle": f"TNA {tasas['caucion_tna'] * 100:.1f} %, renovando",
                       "tipo": "variable", "ars": round(tasas["caucion_efectiva"] * 100, 1)})
        l = _mas_cercano(ls, d)
        if l and abs(l["dias"] - d) <= max(25, d * 0.35):
            op.append({"que": f"Tasa fija {l['ticker']}", "detalle": f"{l['dias']} días · TEM {l['tem']:.2f} %", "tipo": "pactada",
                       "ars": round(l["tea"], 1), "ticker": l["ticker"]})
        c = _mas_cercano(cer, d)
        if c and infl is not None and abs(c["dias"] - d) <= max(40, d * 0.5):
            op.append({"que": f"CER {c['ticker']}", "detalle": f"{c['dias']} días · TIR real {c['tir']:+.1f} % + inflación",
                       "tipo": "depende de la inflación", "ars": round(((1 + c["tir"] / 100) * (1 + infl) - 1) * 100, 1),
                       "ticker": c["ticker"]})
        tk = "GD30" if d <= 365 else "GD35"
        if tk in sob:
            op.append({"que": f"Bono en dólares {tk}", "detalle": f"TIR {sob[tk]['tir']:.1f} % en dólares (ley NY)",
                       "tipo": "riesgo país", "usd": sob[tk]["tir"], "ars": en_ars(sob[tk]["tir"]), "ticker": tk})
        if dev is not None:
            op.append({"que": "Dólar MEP quieto", "detalle": "sin tasa: solo la devaluación esperada", "tipo": "depende del dólar",
                       "usd": 0.0, "ars": round(dev * 100, 1)})
        for o in op:
            if "usd" not in o:
                o["usd"] = en_usd(o["ars"])
        op.sort(key=lambda o: -(o["ars"] if o["ars"] is not None else -999))
        # sensibilidad: con qué suba del dólar empata el bono en dólares con la mejor tasa pactada en pesos
        pesos = [o for o in op if o["tipo"] == "pactada" and o["ars"] is not None]
        usd = next((o for o in op if o["que"].startswith("Bono en dólares")), None)
        empate = None
        if pesos and usd and usd.get("usd") is not None:
            mejor = max(pesos, key=lambda o: o["ars"])
            empate = {"contra": mejor["que"], "devaluacion": round(((1 + mejor["ars"] / 100) / (1 + usd["usd"] / 100) - 1) * 100, 1)}
        filas.append({"dias": d, "opciones": op, "empate_dolar": empate})
    return {"plazos": filas, "inflacion_rem_12m": round(infl * 100, 1) if infl is not None else None,
            "devaluacion_esperada_12m": round(dev * 100, 1) if dev is not None else None,
            "mep": mep, "mayorista": may, "tc_rem": r.get("tc"), "rem_informe": r.get("informe"),
            "rem_fuente": r.get("fuente"), "rem_desactualizado": r.get("desactualizado"), "rem_error_bcra": r.get("error_bcra"),
            "hora": dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M"),
            "nota": "Rendimientos anualizados. Plazo fijo y tasa fija son tasas pactadas; la caución se renueva a la tasa "
                    "de cada día; el CER y el pase a dólares usan la inflación y el dólar mayorista esperados por el REM "
                    "del BCRA (mediana de analistas, pueden errar; la brecha con el MEP se supone constante); el bono en dólares además supone que el país paga. "
                    "No es una recomendación."}
