"""Carga de tenencias BYMA, valuación actual en ARS y conversión a USD CCL.
Los importes del broker son sólo referencias históricas: nunca son cotizaciones actuales.
"""
from __future__ import annotations

import io
import math
import re
import unicodedata

import numpy as np
import pandas as pd
import requests

from .datos import mercado
from .instrumentos import CEDEARS, LOCALES_ADR, LOCALES_SIN_ADR, resolver

COL_TICKER = ["ticker", "símbolo", "simbolo", "especie", "instrumento", "activo", "código", "codigo", "symbol", "titulo", "título"]
COL_CANT = ["cantidad", "nominales", "tenencia", "cant", "qty", "cantidad disponible", "valor nominal", "vn", "unidades"]
COL_VALOR = ["valorizado", "valuación", "valuacion", "monto", "total", "valor actual", "importe", "valor"]
COL_COSTO = ["precio promedio", "ppc", "costo promedio", "precio promedio de compra", "precio de compra", "p. promedio",
             "precio compra", "costo unitario", "pcio. promedio", "promedio", "costo"]
COL_PRECIO = ["último precio", "ultimo precio", "precio", "cotización", "cotizacion", "último", "ultimo", "precio actual"]
COL_MONEDA = ["moneda", "currency", "moneda de cotizacion", "moneda del instrumento"]
COL_TIPO = ["tipo de instrumento", "tipo", "clase de activo"]
COL_MERCADO = ["mercado", "bolsa", "exchange"]
EFECTIVO = {"$": "ARS", "PESOS": "ARS", "ARS": "ARS", "CAUCION": "ARS", "US$": "USD", "USD": "USD",
            "DOLARES": "USD", "DÓLARES": "USD", "MEP": "USD", "DOLAR MEP": "USD", "USD MEP": "USD"}
RE_TICKER = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
_MAX_NUMERO = 1e15
_MAX_POSICIONES = 200
_MAX_ANTIGUEDAD_DIAS = 10


def _norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s).strip().lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s)


def _vacio(v) -> bool:
    return v is None or (isinstance(v, (float, np.floating)) and not math.isfinite(float(v))) or str(v).strip() in ("", "-")


def _ticker(valor) -> str | None:
    if _vacio(valor):
        return None
    t = str(valor).strip().upper().removesuffix(".BA")
    t = re.split(r"[\s\-–(/|]+", t)[0] if t else ""
    return t if RE_TICKER.fullmatch(t) else None


def _numero(v) -> float | None:
    """Formato argentino por defecto; también números nativos de Excel y formato 1,234.56."""
    if _vacio(v) or isinstance(v, (bool, np.bool_)):
        return None
    if isinstance(v, (int, float, np.number)):
        n = float(v)
    else:
        s = re.sub(r"(?i)(?:ARS|USD|U\$S|US\$|\$)", "", str(v).strip())
        s = re.sub(r"\s+", "", s).replace("−", "-")
        if s.startswith("(") and s.endswith(")"):
            s = "-" + s[1:-1]
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                if not re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+,\d+", s): return None
                s = s.replace(".", "").replace(",", ".")
            else:
                if not re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+\.\d+", s): return None
                s = s.replace(",", "")
        elif "," in s:
            if re.fullmatch(r"[+-]?\d{1,3}(,\d{3}){2,}", s): s = s.replace(",", "")
            elif re.fullmatch(r"[+-]?\d+,\d+", s): s = s.replace(",", ".")
            else: return None
        elif re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+", s):
            s = s.replace(".", "")
        if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", s):
            return None
        try: n = float(s)
        except (TypeError, ValueError, OverflowError): return None
    return n if math.isfinite(n) and abs(n) <= _MAX_NUMERO else None


def _moneda(v) -> str | None:
    s = _norm(v).upper()
    if s in ("ARS", "$", "PESO", "PESOS", "PESOS ARGENTINOS", "PESO_ARGENTINA", "MONEDA LOCAL"): return "ARS"
    if s in ("USD", "DOLAR", "DOLARES", "DOLARES ESTADOUNIDENSES", "DOLAR_ESTADOUNIDENSE", "US$", "U$S", "USD MEP", "DOLAR MEP", "MEP"): return "USD"
    return None


def _moneda_col(c) -> str | None:
    s = _norm(c)
    if re.search(r"(?:\busd\b|\bdolares?\b|us\$|u\$s)", s): return "USD"
    if re.search(r"(?:\bars\b|\bpesos?\b)", s) or s.endswith("($)"): return "ARS"
    return None


def _buscar_col(columnas, opciones):
    """Nunca busca subcadenas: 'valor nominal' no puede ser 'valor actual'."""
    candidatos = list(columnas)
    for op in opciones:
        v = _norm(op)
        for c in candidatos:
            if _norm(c) == v:
                return c
    for op in opciones:
        v = _norm(op)
        for c in candidatos:
            n = _norm(c)
            if n.startswith(v + " ") and _moneda_col(n[len(v):]):
                return c
    return None


def _tipo_importado(v):
    s = _norm(v)
    if "cedear" in s: return "cedear"
    if "accion" in s: return "local"
    if any(x in s for x in ("bono", "obligacion negociable", "letra", "titulo publico")): return "bono"
    return None


def _agregar(pos, p):
    t = p["ticker"]
    if t not in pos:
        pos[t] = p
        return
    prev = pos[t]
    if prev.get("tipo_importado") and p.get("tipo_importado") and prev["tipo_importado"] != p["tipo_importado"]:
        raise ValueError(f"Hay dos tipos de instrumento para {t}. Revisá el archivo.")
    a, b = prev["cantidad"], p["cantidad"]
    if prev.get("costo") and p.get("costo") and prev.get("moneda_costo") == p.get("moneda_costo"):
        prev["costo"] = (prev["costo"] * a + p["costo"] * b) / (a + b)
    else:
        prev.pop("costo", None)
    # No sumar importes en monedas distintas ni mostrar referencias parciales.
    if prev.get("valor_informado") is not None and p.get("valor_informado") is not None and prev.get("moneda_informada") == p.get("moneda_informada"):
        prev["valor_informado"] += p["valor_informado"]
    else:
        prev.pop("valor_informado", None)
    prev.pop("precio_informado", None)
    prev["cantidad"] = a + b
    if prev["cantidad"] > _MAX_NUMERO: raise ValueError(f"Cantidad inválida para {t}.")
    if not prev.get("tipo_importado") and p.get("tipo_importado"): prev["tipo_importado"] = p["tipo_importado"]


def _limites(pos, ef):
    if len(pos) > _MAX_POSICIONES: raise ValueError(f"Máximo {_MAX_POSICIONES} instrumentos por cartera.")
    if not pos and not ef: raise ValueError("No encontré activos ni efectivo válidos.")
    if any(_numero(v) is None for v in ef.values()): raise ValueError("Saldo de efectivo inválido.")
    return list(pos.values()), ef


def leer_texto(texto: str) -> tuple[list, dict]:
    """Un activo por línea: AAPL 10, GGAL 200, NVDA 25 5000, pesos 150000, US$ 500."""
    pos, ef = {}, {}
    for i, linea in enumerate(texto.splitlines(), 1):
        linea = linea.strip()
        if not linea: continue
        # Coma como separador sólo entre ticker y número, no dentro del decimal.
        linea = re.sub(r"^([A-Za-z][A-Za-z0-9.]*),\s*(?=\d)", r"\1 ", linea)
        partes = [p for p in re.split(r"[\s;:\t=]+", linea) if p and p != "@"]
        if len(partes) < 2: raise ValueError(f"Línea {i}: escribí ticker y cantidad.")
        if _numero(partes[0]) is not None and len(partes) == 2:
            partes = [partes[1], partes[0]]
        mon = _moneda(" ".join(partes[:-1])) or EFECTIVO.get(" ".join(partes[:-1]).upper())
        if mon:
            cant = _numero(partes[-1])
            if cant is None: raise ValueError(f"Línea {i}: saldo inválido.")
            ef[mon] = ef.get(mon, 0) + cant
            continue
        t, cant = _ticker(partes[0]), _numero(partes[1])
        if not t or cant is None or cant <= 0 or len(partes) > 3:
            raise ValueError(f"Línea {i}: ticker o cantidad inválidos.")
        p = {"ticker": t, "cantidad": cant}
        if len(partes) == 3:
            costo = _numero(partes[2])
            if costo is None or costo <= 0: raise ValueError(f"Línea {i}: costo inválido.")
            p.update(costo=costo, moneda_costo="ARS")
        _agregar(pos,p)
    return _limites(pos, ef)


def leer_archivo(contenido: bytes, nombre: str) -> tuple[list, dict]:
    """Excel/CSV de tenencia BYMA. Conserva importes originales separados por moneda."""
    nombre = nombre.lower()
    if nombre.endswith((".xlsx", ".xls")):
        hojas = list(pd.read_excel(io.BytesIO(contenido), sheet_name=None, header=None, dtype=object).values())
    else:
        try: txt = contenido.decode("utf-8-sig")
        except UnicodeDecodeError: txt = contenido.decode("cp1252")
        primeras = [s for s in txt.splitlines() if s.strip()]
        if not primeras: raise ValueError("El archivo está vacío.")
        if not any(s in primeras[0] for s in (",", ";", "\t")):
            return leer_texto(txt)
        hojas = [pd.read_csv(io.StringIO(txt), sep=None, engine="python", header=None, dtype=str)]
    encontradas = []
    for crudo in hojas:
        crudo = crudo.dropna(how="all")
        for i in range(min(25, len(crudo))):
            fila = [str(x) for x in crudo.iloc[i].tolist()]
            if _buscar_col(fila, COL_TICKER) and _buscar_col(fila, COL_CANT):
                encontradas.append((crudo, i)); break
    if not encontradas: raise ValueError("No encontré columnas de ticker y cantidad. El valor monetario no reemplaza la cantidad.")
    if len(encontradas) != 1: raise ValueError("Hay varias hojas con tenencias. Exportá una sola para evitar duplicar activos.")
    crudo, enc = encontradas[0]
    df = crudo.iloc[enc + 1:].copy()
    df.columns = [str(x) for x in crudo.iloc[enc].tolist()]
    ct, cc = _buscar_col(df.columns, COL_TICKER), _buscar_col(df.columns, COL_CANT)
    if list(df.columns).count(ct)!=1 or list(df.columns).count(cc)!=1: raise ValueError("Hay columnas de ticker o cantidad repetidas.")
    ck = _buscar_col([c for c in df.columns if c not in (ct,cc)], COL_COSTO)
    cv = _buscar_col([c for c in df.columns if c not in (ct,cc,ck)], COL_VALOR)
    cp = _buscar_col([c for c in df.columns if c not in (ct,cc,ck,cv)], COL_PRECIO)
    cm, ci, cmdo = (_buscar_col(df.columns, x) for x in (COL_MONEDA,COL_TIPO,COL_MERCADO))
    for c in (ck,cv,cp,cm,ci,cmdo):
        if c and list(df.columns).count(c)!=1: raise ValueError("Hay columnas repetidas. Revisá la exportación.")
    pos, ef = {}, {}
    for k, (_, f) in enumerate(df.iterrows(), enc+2):
        raw = f.get(ct)
        if _vacio(raw): continue
        crudo_t = str(raw).strip().upper()
        if _norm(crudo_t) in ("total","totales","subtotal","total general","total cartera"): continue
        cant, valor = _numero(f.get(cc)), _numero(f.get(cv))
        mon = _moneda(f.get(cm)) if cm else None
        cash = EFECTIVO.get(crudo_t) or _moneda(crudo_t)
        if cash:
            saldo = valor if valor is not None else cant
            if saldo is None: raise ValueError(f"Fila {k}: saldo inválido.")
            if mon and mon != cash: raise ValueError(f"Fila {k}: moneda de efectivo inconsistente.")
            ef[cash] = ef.get(cash,0) + saldo
            continue
        t = _ticker(raw)
        if not t or cant is None or cant < 0: raise ValueError(f"Fila {k}: ticker o cantidad inválidos.")
        if cant == 0:
            if valor: raise ValueError(f"Fila {k}: valor sin cantidad positiva.")
            continue
        if cmdo and any(x in _norm(f.get(cmdo)) for x in ("nasdaq", "nyse", "usa", "estados unidos")):
            raise ValueError(f"Fila {k}: mercado extranjero no compatible con la valuación BYMA.")
        p = {"ticker":t,"cantidad":cant,"moneda_informada":_moneda_col(cv) or mon,"importe_es_referencia":True}
        tipo = _tipo_importado(f.get(ci)) if ci else None
        if tipo: p["tipo_importado"] = tipo
        if valor is not None: p["valor_informado"] = valor
        precio = _numero(f.get(cp)) if cp else None
        if precio is not None and precio > 0: p["precio_informado"] = precio
        costo = _numero(f.get(ck)) if ck else None
        if costo is not None and costo > 0:
            p.update(costo=costo, moneda_costo=_moneda_col(ck) or mon)
        _agregar(pos,p)
    return _limites(pos,ef)


def importar_iol(usuario: str, clave: str) -> tuple[list, dict]:
    """API de lectura. Nunca conserva las credenciales ni usa importes viejos como cotización."""
    r = requests.post("https://api.invertironline.com/token", timeout=30,
                      data={"username": usuario, "password": clave, "grant_type": "password"})
    if r.status_code != 200:
        raise ValueError("IOL rechazó el usuario o la clave (¿tenés habilitada la API en tu cuenta de IOL?).")
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = requests.get("https://api.invertironline.com/api/v2/portafolio/argentina", headers=h, timeout=30)
    if r.status_code != 200: raise ValueError(f"IOL no devolvió el portafolio ({r.status_code}).")
    pos, ef = {}, {}
    for a in r.json().get("activos", []):
        t = a.get("titulo", {}) or {}
        tick, cant = _ticker(t.get("simbolo")), _numero(a.get("cantidad"))
        if not tick or cant is None or cant < 0: raise ValueError("IOL devolvió una posición inválida.")
        if cant == 0: continue
        mon = _moneda(a.get("moneda") or t.get("moneda"))
        p = {"ticker":tick,"cantidad":cant,"moneda_informada":mon,"moneda_costo":mon,"importe_es_referencia":True}
        for k,c in [("valor_informado","valorizado"),("precio_informado","ultimoPrecio"),("costo","ppc")]:
            n = _numero(a.get(c))
            if n is not None: p[k]=n
        tipo = _tipo_importado(t.get("tipo"))
        if tipo: p["tipo_importado"]=tipo
        _agregar(pos,p)
    r = requests.get("https://api.invertironline.com/api/v2/estadocuenta", headers=h, timeout=30)
    if r.status_code != 200: raise ValueError("No pude obtener el efectivo de IOL; no se guardó una cartera incompleta.")
    for c in r.json().get("cuentas", []):
        mon, saldo = _moneda(c.get("moneda")), _numero(c.get("disponible"))
        if not mon or saldo is None: raise ValueError("IOL devolvió un saldo o moneda no reconocido.")
        ef[mon] = ef.get(mon,0)+saldo
    return _limites(pos,ef)


def _tipo(ticker: str) -> str:
    if ticker in CEDEARS: return "cedear"
    if ticker in LOCALES_ADR or ticker in LOCALES_SIN_ADR: return "local"
    if re.match(r"^(AL|GD|AE|TX|TZ|TV|BPO|BA|PR|DICP|PARP|CUAP|S\d|X\d|T\d)", ticker): return "bono"
    return "otro"


def _ultimo_vigente(s, hasta):
    """No usa precios futuros, no positivos, infinitos ni demasiado antiguos."""
    if s is None or s.empty: return None, None
    fecha = pd.Timestamp(hasta).normalize()
    s = s[s.index <= fecha].sort_index()
    if s.empty: return None,None
    d = pd.Timestamp(s.index[-1]).normalize()
    n = _numero(s.iloc[-1])
    if n is None or n <= 0 or (fecha-d).days > _MAX_ANTIGUEDAD_DIAS: return None, d.date().isoformat()
    return n,d.date().isoformat()


def valuar(posiciones: list, efectivo: dict, hasta: str) -> dict:
    """La cantidad se concilia con la cotización local por unidad y el CCL vigente.
    Sin unidad verificable, precio o CCL, se informa cobertura parcial y no se simula.
    """
    adv, faltantes, filas = [], [], []
    try: ccl, fecha_ccl = _ultimo_vigente(mercado.serie_ccl(hasta,30),hasta)
    except Exception: ccl, fecha_ccl = None,None
    if not ccl: adv.append("No hay dólar CCL válido y vigente: no se puede obtener el total en USD.")
    for p in posiciones:
        t = p.get("ticker", "")
        tipo = p.get("tipo_importado") or _tipo(t)
        cant = _numero(p.get("cantidad"))
        if not _ticker(t) or cant is None or cant <= 0:
            faltantes.append(t); adv.append(f"{t}: cantidad inválida. Volvé a importar o corregí la tenencia."); continue
        if tipo == "bono":
            # No inferir escala según el precio. Falta metadata verificable para este feed.
            faltantes.append(t); adv.append(f"{t}: no está verificada la unidad de cotización de este bono. No se incluye en el total."); continue
        try:
            df = mercado.precios(f"{t}.BA",hasta,15)
            precio, fecha_precio = _ultimo_vigente(df["Close"] if not df.empty else None,hasta)
        except Exception: precio, fecha_precio = None,None
        if precio is None:
            faltantes.append(t); adv.append(f"{t}: sin precio BYMA válido y vigente; no se usa el importe del archivo."); continue
        valor = cant*precio
        f = {"ticker":t,"tipo":tipo,"cantidad":cant,"precio":precio,"fecha_precio":fecha_precio,
             "fuente_precio":"Yahoo Finance (.BA)","unidad_cotizacion":1,"valor_ars":round(valor,2),
             "valor_usd":round(valor/ccl,2) if ccl else None}
        if p.get("valor_informado") is not None or p.get("precio_informado") is not None:
            f.update(valor_informado=_numero(p.get("valor_informado")),moneda_informada=p.get("moneda_informada"),precio_informado=_numero(p.get("precio_informado")))
        costo = _numero(p.get("costo"))
        # Los costos legacy de origen ambiguo no pueden convertirse sin su moneda y fecha.
        moneda_costo = p.get("moneda_costo")
        if moneda_costo is None and "moneda_costo" not in p and not any(k in p for k in ("valor_informado","precio_informado","importe_es_referencia")):
            moneda_costo = "ARS"
        if costo is not None and costo>0:
            if moneda_costo=="ARS" and (p.get("costo_confirmado") or not p.get("importe_es_referencia")):
                inv=cant*costo
                f.update(costo=costo,invertido_ars=round(inv,2),ganancia_ars=round(valor-inv,2),ganancia_pct=round((valor/inv-1)*100,2))
            else:
                adv.append(f"{t}: precio de compra importado sin unidad/moneda de costo verificada. Confirmalo manualmente en ARS antes de calcular ganancias.")
        filas.append(f)
    ef_ars0, ef_usd0 = _numero(efectivo.get("ARS",0)), _numero(efectivo.get("USD",0))
    efectivo_valido = ef_ars0 is not None and ef_usd0 is not None
    if not efectivo_valido: adv.append("Hay saldos de efectivo inválidos. Revisá la importación.")
    ef_ars = (ef_ars0 or 0)+(ef_usd0 or 0)*(ccl or 0)
    total = sum(f["valor_ars"] for f in filas)+ef_ars
    completa = bool(ccl and not faltantes and efectivo_valido and total>0)
    if faltantes: adv.append("Valuación parcial. Las métricas de cartera y simulaciones se bloquean hasta resolver los faltantes.")
    if any(p.get("valor_informado") is not None or p.get("precio_informado") is not None for p in posiciones):
        adv.insert(0,"Los importes del broker son referencia, pueden tener otra moneda o escala. El total usa cantidades y precios BYMA actuales; verificá las cantidades.")
    for f in filas: f["peso"] = round(f["valor_ars"]/total,4) if completa else None
    filas.sort(key=lambda f:-f["valor_ars"])
    return {"fecha":hasta,"ccl":ccl,"fecha_ccl":fecha_ccl,"posiciones":filas,"efectivo":efectivo,
            "efectivo_ars":round(ef_ars,2),"total_ars":round(total,2),"total_usd":round(total/ccl,2) if completa else None,
            "sin_precio":faltantes,"valuacion_completa":completa,"advertencias":adv}


# ------------------------------------------------------------------ optimización (Markowitz en USD CCL)

def _retornos_usd(tickers: list, hasta: str, dias: int = 730) -> pd.DataFrame:
    ccl = mercado.serie_ccl(hasta, dias + 10)
    series = {}
    for t in tickers:
        df = mercado.precios(f"{t}.BA", hasta, dias)
        if df.empty or ccl is None or ccl.empty:
            continue
        j = pd.concat([df["Close"], ccl], axis=1, keys=["p", "c"]).ffill().dropna()
        j = j[j.index.isin(df.index)]
        if len(j) > 120:
            series[t] = j["p"] / j["c"]
    if not series:
        return pd.DataFrame()
    precios = pd.DataFrame(series).sort_index()
    # un activo poco líquido que no operó un día no debe borrar ese día para toda la cartera:
    # se usa su último precio (hasta 5 ruedas); antes de que empiece a cotizar queda vacío
    precios = precios.ffill(limit=5).dropna()
    r = np.log(precios).diff().dropna()
    # descartar días con saltos absurdos (errores de datos)
    return r[(r.abs() < 0.35).all(axis=1)]


def optimizar(valuacion: dict, hasta: str, tasa_libre: float = 0.04, peso_max: float = 0.40,
              n_frontera: int = 30) -> dict:
    from scipy.optimize import minimize

    pos = [p for p in valuacion["posiciones"] if p["tipo"] in ("cedear", "local", "otro")]
    tickers = [p["ticker"] for p in pos]
    from . import metodos as M
    R_largo = _retornos_usd(tickers, hasta, 1825)
    R = R_largo.tail(504)
    if R.shape[1] < 2:
        return {"error": "Hacen falta al menos 2 acciones o CEDEARs con 6 meses de historia para optimizar."}
    tickers = list(R.columns)
    n = len(tickers)
    mu = R.mean().values * 252
    cov = R.cov().values * 252
    peso_max = max(peso_max, 1.0 / n + 1e-6)
    limites = [(0.0, peso_max)] * n
    suma1 = {"type": "eq", "fun": lambda w: w.sum() - 1}
    w0 = np.ones(n) / n

    def vol(w):
        return float(np.sqrt(w @ cov @ w))

    def ret(w):
        return float(w @ mu)

    def resolver_(obj, extra=()):
        r = minimize(obj, w0, method="SLSQP", bounds=limites, constraints=[suma1, *extra],
                     options={"maxiter": 500, "ftol": 1e-10})
        return np.clip(r.x, 0, 1) / np.clip(r.x, 0, 1).sum()

    w_minvar = resolver_(vol)
    w_sharpe = resolver_(lambda w: -(ret(w) - tasa_libre) / max(vol(w), 1e-9))
    valores = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in tickers}
    tot = sum(valores.values())
    w_actual = np.array([valores[t] / tot for t in tickers]) if tot else w0
    # mismo riesgo que hoy, máximo retorno posible
    v_act = vol(w_actual)
    w_mismo_riesgo = resolver_(lambda w: -ret(w), [{"type": "ineq", "fun": lambda w: v_act - vol(w)}])

    frontera = []
    r_min, r_max = ret(w_minvar), ret(resolver_(lambda w: -ret(w)))
    for objetivo in np.linspace(r_min, r_max, n_frontera):
        w = resolver_(vol, [{"type": "eq", "fun": lambda w, o=objetivo: ret(w) - o}])
        frontera.append({"vol": round(vol(w) * 100, 2), "ret": round(ret(w) * 100, 2)})

    rng = np.random.default_rng(7)
    nube = []
    for _ in range(1200):
        w = rng.dirichlet(np.ones(n) * 0.6)
        if w.max() <= peso_max + 1e-9:
            nube.append({"vol": round(vol(w) * 100, 2), "ret": round(ret(w) * 100, 2),
                         "sharpe": round((ret(w) - tasa_libre) / vol(w), 2)})

    def cartera(nombre, w):
        return {"nombre": nombre, "pesos": {t: round(float(x), 4) for t, x in zip(tickers, w)},
                "ret": round(ret(w) * 100, 2), "vol": round(vol(w) * 100, 2),
                "sharpe": round((ret(w) - tasa_libre) / max(vol(w), 1e-9), 2)}

    carteras = [cartera("Actual", w_actual), cartera("Mínima varianza", w_minvar),
                cartera("Máximo Sharpe", w_sharpe), cartera("Mismo riesgo, más retorno", w_mismo_riesgo)]

    # métodos robustos de los papers (López de Prado et al. 2025; Butler y Kwon 2022)
    X = R_largo.values
    theta = M.ipo_entrenar(X, 0, len(X)) if len(X) >= 504 else None
    robustos = M.pesos_metodos(R, tasa_libre, peso_max, X, theta, incluir_ipo=theta is not None)
    robustos.pop("Markowitz clásico", None)  # es el mismo "Máximo Sharpe" de arriba
    for nombre, w in robustos.items():
        c = cartera(nombre, w)
        c["metodo"] = True
        c["descripcion"] = M.DESCRIPCION[nombre]
        carteras.append(c)
    _, info_ruido = M.covarianza_limpia(R)
    _, grupos = M.nco(mu, M.covarianza_limpia(R)[0], tasa_libre, peso_max)
    ipo_info = None
    if theta is not None:
        mu_ipo = M.ipo_pesos(X, theta, len(X), tasa_libre, peso_max)[1]
        ipo_info = {"theta": {t: round(float(x), 3) for t, x in zip(tickers, theta)},
                    "retorno_previsto": {t: round(float(x) * 100, 2) for t, x in zip(tickers, mu_ipo)}}

    # rebalanceo hacia máximo Sharpe (sobre el valor que hoy está en estos activos)
    precios = {p["ticker"]: p["precio"] for p in pos}
    rebalanceo = []
    for t, w in zip(tickers, w_sharpe):
        objetivo_ars = tot * w
        dif = objetivo_ars - valores[t]
        pr = precios.get(t) or 0
        rebalanceo.append({"ticker": t, "actual_ars": round(float(valores[t]), 2),
                           "objetivo_ars": round(float(objetivo_ars), 2), "diferencia_ars": round(float(dif), 2),
                           "unidades": int(round(dif / pr)) if pr else None})
    rebalanceo.sort(key=lambda x: -abs(x["diferencia_ars"]))

    corr = R.corr().round(2)
    return {"tickers": tickers, "excluidos": [p["ticker"] for p in valuacion["posiciones"] if p["ticker"] not in tickers],
            "desde": R.index[0].strftime("%Y-%m-%d"), "hasta": R.index[-1].strftime("%Y-%m-%d"),
            "tasa_libre": tasa_libre, "peso_max": peso_max,
            "activos": [{"ticker": t, "ret": round(float(m) * 100, 2), "vol": round(float(np.sqrt(cov[i, i])) * 100, 2)}
                        for i, (t, m) in enumerate(zip(tickers, mu))],
            "frontera": frontera, "nube": nube, "carteras": carteras, "rebalanceo": rebalanceo,
            "ruido": info_ruido, "grupos_nco": dict(zip(tickers, grupos)), "ipo": ipo_info,
            "historia_dias": int(len(R_largo)), "mu": [float(x) for x in mu], "cov": cov.tolist(), "precios": {t: precios.get(t) for t in tickers},
            "valores": {t: float(valores[t]) for t in tickers},
            "correlacion": {"tickers": tickers, "matriz": corr.values.tolist()}}


def robustez(valuacion: dict, hasta: str, tasa_libre: float = 0.04, peso_max: float = 0.40) -> dict:
    """Backtest fuera de muestra de todos los métodos + estabilidad de los pesos."""
    from . import metodos as M
    pos = [p for p in valuacion["posiciones"] if p["tipo"] in ("cedear", "local", "otro")]
    R = _retornos_usd([p["ticker"] for p in pos], hasta, 1825)
    if R.shape[1] < 2:
        return {"error": "Hacen falta al menos 2 acciones o CEDEARs con historia para comparar métodos."}
    # si un activo nuevo acorta mucho la historia en común, se deja fuera SOLO del backtest
    excluidos_bt = []
    while len(R) < 567 and R.shape[1] > 2:
        largos = {t: len(_retornos_usd([t], hasta, 1825)) for t in R.columns}
        corto = min(largos, key=largos.get)
        R2 = _retornos_usd([t for t in R.columns if t != corto], hasta, 1825)
        if len(R2) <= len(R) + 21:
            break
        excluidos_bt.append({"ticker": corto, "ruedas": largos[corto]})
        R = R2
    tickers = list(R.columns)
    peso_max = max(peso_max, 1.0 / len(tickers) + 1e-6)
    valores = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in tickers}
    tot = sum(valores.values()) or 1
    w_hoy = np.array([valores[t] / tot for t in tickers])
    bt = M.backtest(R, tasa_libre, peso_max, w_hoy)
    bt["excluidos"] = excluidos_bt
    est = M.estabilidad(R.tail(504), tasa_libre, peso_max)
    est["tickers"] = tickers
    return {"tickers": tickers, "backtest": bt, "estabilidad": est, "descripciones": M.DESCRIPCION}


# ------------------------------------------------------------------ plan de acción (los dos papers juntos)

ROBUSTOS = ["Mín. varianza limpia", "HRP", "NCO", "Covarianza limpia", "Partes iguales (1/N)"]


def _n(x, d=2):
    return f"{x:.{d}f}".replace(".", ",")


def plan(valuacion: dict, opt: dict, rob: dict | None, banda: float = 0.05, usar_efectivo: bool = False,
         castigo_inestabilidad: float = 0.03, objetivo: str = "recomendada", con_expectativas: bool = False) -> dict:
    """Arma la cartera objetivo y los pasos concretos para llegar a ella.

    1) Ancla robusta (López de Prado et al.): entre los métodos que no dependen de pronósticos
       frágiles, el de mejor Sharpe fuera de muestra, castigado por cuánto se mueven sus pesos.
    2) Inclinación por predicción (Butler y Kwon): solo si IPO le ganó al ancla fuera de muestra,
       se mezcla 70 % ancla + 30 % IPO. Si no demostró valor, no se usa.
    3) Pasos: banda de no operar (no tocar lo que está cerca), vender primero, comprar con lo que
       entra, en tramos si el cambio es grande; costos BYMA estimados."""
    from . import metodos as M
    tickers, tasa = opt["tickers"], opt["tasa_libre"]
    mu, cov = np.array(opt["mu"]), np.array(opt["cov"])
    car = {c["nombre"]: c for c in opt["carteras"]}
    car["Partes iguales (1/N)"] = {"pesos": {t: 1 / len(tickers) for t in tickers}}
    B = (rob or {}).get("backtest") or {}
    bt = {m["nombre"]: m for m in B.get("metodos", [])} if not B.get("error") else {}
    inest = {m["nombre"]: m["desvio_medio"] for m in ((rob or {}).get("estabilidad") or {}).get("metodos", [])}
    porque = []

    # 1) ancla
    candidatos = []
    for n in ROBUSTOS:
        if n in car and n in bt and bt[n].get("sharpe") is not None:
            puntaje = bt[n]["sharpe"] - castigo_inestabilidad * inest.get(n, 0)  # 1/N no tiene inestabilidad
            candidatos.append((puntaje, n))
    if candidatos:
        candidatos.sort(reverse=True)
        ancla = candidatos[0][1]
        if ancla == "Partes iguales (1/N)":
            porque.append(f"Base: partes iguales. Fuera de muestra ningún método optimizado le ganó a repartir igual "
                          f"entre tus activos (Sharpe {_n(bt[ancla]['sharpe'])}). Pasa seguido en la literatura: con poca "
                          "historia, estimar retornos y covarianzas mete más error del que ahorra.")
        else:
            porque.append(f"Base: {ancla}. Entre los métodos robustos fue el mejor fuera de muestra "
                          f"(Sharpe {_n(bt[ancla]['sharpe'])}, contra {_n(bt['Partes iguales (1/N)']['sharpe'])} de repartir "
                          f"en partes iguales) teniendo en cuenta su estabilidad (sus pesos se mueven "
                          f"±{_n(inest.get(ancla, 0), 1)} puntos si cambian un poco los datos).")
        clasico = bt.get("Markowitz clásico")
        if clasico and inest.get("Markowitz clásico") is not None:
            porque.append(f"No se usa el Markowitz clásico de máximo Sharpe: sus pesos se mueven "
                          f"±{_n(inest['Markowitz clásico'], 1)} puntos, así que te haría rotar la cartera por ruido "
                          "(el problema central del paper de López de Prado).")
    else:
        ancla = "HRP" if "HRP" in car else "Mín. varianza limpia"
        porque.append(f"Base: {ancla}. No hay suficiente historia para el backtest, así que se elige el método "
                      "que en la literatura resulta más estable fuera de muestra.")
    w_ancla = np.array([car[ancla]["pesos"][t] for t in tickers])

    # 2) inclinación IPO
    w_obj, nombre, ipo_usado = w_ancla, ancla, False
    ipo = "IPO (experimental)"
    if ipo in car and ipo in bt and bt[ipo].get("sharpe") is not None and ancla in bt:
        if bt[ipo]["sharpe"] > bt[ancla]["sharpe"]:
            w_ipo = np.array([car[ipo]["pesos"][t] for t in tickers])
            w_obj = M.tope(0.7 * w_ancla + 0.3 * w_ipo, opt["peso_max"])
            nombre, ipo_usado = f"70 % {ancla} + 30 % IPO", True
            porque.append(f"Se suma un 30 % de IPO (Butler y Kwon) porque fuera de muestra le ganó a la base "
                          f"(Sharpe {_n(bt[ipo]['sharpe'])} contra {_n(bt[ancla]['sharpe'])}). Se limita a 30 % "
                          "porque es experimental y depende de pronósticos.")
        else:
            porque.append(f"No se usa IPO (Butler y Kwon): fuera de muestra no le ganó a la base "
                          f"(Sharpe {_n(bt[ipo]['sharpe'])} contra {_n(bt[ancla]['sharpe'])}). Usar pronósticos que no "
                          "demostraron valor solo agrega riesgo.")
    elif ipo not in car:
        porque.append("IPO (Butler y Kwon) no se usa: hacen falta 2 años de historia en común entre tus activos.")

    # el usuario puede pedir otra cartera de destino en vez de la recomendada
    if objetivo != "recomendada" and objetivo in car:
        w_obj, nombre, ipo_usado = np.array([car[objetivo]["pesos"][t] for t in tickers]), objetivo, False
        porque = [{"Mismo riesgo, más retorno": "Destino elegido: la cartera con el MISMO riesgo que la tuya pero el mayor retorno "
                                                 "esperado posible con tus activos (Markowitz clásico).",
                   "Máximo Sharpe": "Destino elegido: la cartera con el mejor retorno por unidad de riesgo (Markowitz clásico).",
                   "Mínima varianza": "Destino elegido: la cartera de menor riesgo posible con tus activos."}.get(
                      objetivo, f"Destino elegido: {objetivo}.")]
        if con_expectativas:
            porque[0] = porque[0].replace(" (Markowitz clásico)", " (con expectativas hacia adelante y tus mínimos)")
            porque.append("El retorno esperado de cada activo NO es el promedio de los últimos 2 años: parte de tu cartera actual "
                          "y lo ajusta según qué tan caro o barato está cada activo contra su tendencia larga, lo que dicen "
                          "los agentes si lo analizaste, y tu propia expectativa (modelo Black-Litterman). Mirá la tabla "
                          "'Qué sabe el programa de cada activo' para ver el detalle.")
        elif objetivo in ("Mismo riesgo, más retorno", "Máximo Sharpe"):
            porque.append("Ojo: el retorno esperado sale del promedio de los últimos 2 años, que es lo más difícil de estimar. "
                          + (f"En el backtest, el Markowitz clásico tuvo Sharpe {_n(bt['Markowitz clásico']['sharpe'])} fuera de muestra"
                             f" y sus pesos se mueven ±{_n(inest.get('Markowitz clásico', 0), 1)} puntos si cambian un poco los datos. "
                             if bt.get("Markowitz clásico") else "")
                          + "Por eso conviene no ir todo de una y revisar cada mes.")

    def met(w):
        r, v = float(w @ mu), float(np.sqrt(w @ cov @ w))
        return {"ret": round(r * 100, 2), "vol": round(v * 100, 2), "sharpe": round((r - tasa) / v, 2) if v else None}

    # 3) pasos
    pos = {p["ticker"]: p for p in valuacion["posiciones"]}
    valores = {t: float(pos[t]["valor_ars"]) for t in tickers}
    invertido = sum(valores.values())
    efectivo = float(valuacion.get("efectivo_ars") or 0) if usar_efectivo else 0.0
    total = invertido + efectivo
    w_act = np.array([valores[t] / invertido for t in tickers]) if invertido else np.zeros(len(tickers))
    filas = []
    for i, t in enumerate(tickers):
        monto_obj = total * w_obj[i]
        dif = monto_obj - valores[t]
        p_act, p_obj = valores[t] / total if total else 0, w_obj[i]
        precio = pos[t].get("precio") or 0
        filas.append({"ticker": t, "peso_actual": round(p_act * 100, 1), "peso_objetivo": round(float(p_obj) * 100, 1),
                      "desvio": round((p_act - p_obj) * 100, 1), "precio": precio, "cantidad": pos[t]["cantidad"],
                      "dif_ars": dif})
    for f in filas:
        f["accion"] = "mantener" if abs(f["desvio"]) < banda * 100 else ("vender" if f["dif_ars"] < 0 else "comprar")
    ventas = [f for f in filas if f["accion"] == "vender"]
    compras = [f for f in filas if f["accion"] == "comprar"]
    for f in ventas:
        u = int(min(f["cantidad"], np.floor(-f["dif_ars"] / f["precio"]))) if f["precio"] else 0
        f["unidades"], f["monto_ars"] = u, round(u * f["precio"], 2)
    disponible = sum(f["monto_ars"] for f in ventas) + efectivo
    pedido = sum(f["dif_ars"] for f in compras)
    escala = min(1.0, disponible / pedido) if pedido > 0 else 1.0
    for f in compras:
        u = int(np.floor(f["dif_ars"] * escala / f["precio"])) if f["precio"] else 0
        f["unidades"], f["monto_ars"] = u, round(u * f["precio"], 2)
    for f in filas:
        if f["accion"] == "mantener":
            f["unidades"], f["monto_ars"] = 0, 0.0
        elif f["unidades"] == 0:
            f["accion"] = "mantener"
        tope = round(opt["peso_max"] * 100, 1)
        f["motivo"] = (f"Pesa {_n(f['peso_actual'], 1)} % y supera el máximo por activo de {_n(tope, 0)} % (lo cambiás en Análisis)"
                       if f["accion"] == "vender" and f["peso_actual"] > tope + 0.5 and f["peso_objetivo"] >= tope - 0.5 else
                       f"Está {_n(abs(f['desvio']), 1)} puntos {'arriba' if f['desvio'] > 0 else 'abajo'} del objetivo"
                       if f["accion"] != "mantener" else
                       f"Desvío de {'+' if f['desvio'] > 0 else ''}{_n(f['desvio'], 1)} puntos: dentro de la banda de ±{banda * 100:.0f}, no conviene pagar comisión")
        f.pop("dif_ars")
    operado = sum(f["monto_ars"] for f in filas)
    rotacion = operado / 2 / total if total else 0
    tramos = 3 if rotacion > 0.25 else 2 if rotacion > 0.10 else 1
    costo = operado * M.costo_ida()
    orden = sorted([f for f in filas if f["accion"] == "vender"], key=lambda f: -f["monto_ars"]) + \
        sorted([f for f in filas if f["accion"] == "comprar"], key=lambda f: -f["monto_ars"]) + \
        [f for f in filas if f["accion"] == "mantener"]

    reglas = [
        f"Revisá la cartera una vez por mes, pero operá solo los activos que se alejen más de {banda * 100:.0f} puntos del objetivo. "
        "Rebalancear de más es pagar comisiones por ruido.",
        "Volvé a correr el backtest cada 3 meses: si otro método pasa a ser mejor y estable, el plan cambia solo.",
        "Antes de cada compra grande, pedile el análisis a los agentes (botón 🔍): si la evaluación muestra una señal desfavorable, "
        "esperá o comprá en partes.",
        "Seguí con ⭐ los activos del plan para que te llegue el avance cada semana por mail.",
        "Medí el resultado en dólares CCL, no en pesos.",
    ]
    if tramos > 1:
        reglas.insert(0, f"El cambio es grande (rotás {rotacion * 100:.0f} % de la cartera): hacelo en {tramos} tramos, "
                         f"uno por semana, en vez de todo junto. Así no dependés del precio de un solo día.")
    if escala < 0.98:
        reglas.append(f"Con lo que vendés{' y tu efectivo' if usar_efectivo else ''} no alcanza para todas las compras: "
                      f"se ajustaron al {escala * 100:.0f} %." + ("" if usar_efectivo else " Si querés completar, tildá 'Usar mi efectivo'."))
    excl = [p["ticker"] for p in valuacion["posiciones"] if p["ticker"] not in tickers]
    if excl:
        reglas.append(f"No se tocan {', '.join(excl)} (bonos, futuros o sin historia suficiente): quedan como están.")

    return {"destino": objetivo, "recomendada": {"nombre": f"70 % {ancla} + 30 % IPO" if ipo_usado else ancla} if objetivo == "recomendada" else None,
            "objetivo": {"nombre": nombre, "ancla": ancla, "con_ipo": ipo_usado,
                         "pesos": {t: round(float(x), 4) for t, x in zip(tickers, w_obj)}, **met(w_obj)},
            "backtest_destino": bt.get(ancla) if objetivo == "recomendada" else
            None if con_expectativas else
            bt.get("Markowitz clásico") if objetivo in ("Mismo riesgo, más retorno", "Máximo Sharpe") else None,
            "con_expectativas": con_expectativas,
            "actual": met(w_act), "backtest_ancla": bt.get(ancla), "backtest_ipo": bt.get(ipo) if ipo_usado else None,
            "backtest_1n": bt.get("Partes iguales (1/N)"), "porque": porque, "pasos": orden,
            "resumen": {"total_ars": round(total, 2), "ventas_ars": round(sum(f["monto_ars"] for f in ventas), 2),
                        "compras_ars": round(sum(f["monto_ars"] for f in compras), 2), "efectivo_usado_ars": round(efectivo, 2),
                        "rotacion_pct": round(rotacion * 100, 1), "costo_ars": round(costo, 2), "tramos": tramos,
                        "banda_pp": round(banda * 100, 1), "escala_compras": round(escala, 3)},
            "reglas": reglas}


def retornos_optimizacion(valuacion: dict, hasta: str) -> pd.DataFrame:
    """Exactamente los mismos retornos que usa optimizar() (últimas 504 ruedas, USD CCL)."""
    pos = [p for p in valuacion["posiciones"] if p["tipo"] in ("cedear", "local", "otro")]
    return _retornos_usd([p["ticker"] for p in pos], hasta, 1825).tail(504)


# ------------------------------------------------------------------ cómo está la cartera hoy

def situacion(valuacion: dict, hasta: str, tasa_libre: float = 0.04) -> dict:
    """Rendimiento de la cartera TAL COMO ESTÁ HOY (mismas cantidades) en distintos plazos,
    en pesos y en dólares CCL, más ganancia contra el precio de compra si se conoce."""
    pos = valuacion["posiciones"]
    ccl = mercado.serie_ccl(hasta, 420)
    precios = {}
    for p in pos:
        df = mercado.precios(f"{p['ticker']}.BA", hasta, 400)
        if not df.empty:
            div = p.get("unidad_cotizacion", 1)
            precios[p["ticker"]] = df["Close"] * p["cantidad"] / div
    out = {"fecha": hasta}
    # ganancia contra precio de compra
    con_costo = [p for p in pos if p.get("invertido_ars")]
    if con_costo:
        inv = sum(p["invertido_ars"] for p in con_costo)
        val = sum(p["valor_ars"] for p in con_costo)
        out["ganancia"] = {"invertido_ars": round(inv, 2), "valor_ars": round(val, 2),
                           "ganancia_ars": round(val - inv, 2), "ganancia_pct": round((val / inv - 1) * 100, 2) if inv else None,
                           "activos_con_costo": len(con_costo), "activos_total": len(pos)}
    if not precios:
        return out
    V = pd.DataFrame(precios).sort_index().ffill(limit=5)
    V = V[V.index >= V.dropna().index.min()] if not V.dropna().empty else V
    V = V.fillna(0)
    total_ars = V.sum(axis=1) + float(valuacion.get("efectivo_ars") or 0)
    c = ccl.sort_index().reindex(total_ars.index, method="ffill") if ccl is not None and not ccl.empty else None
    if c is not None and c.isna().any():      # sin dólar de esos días la historia empieza después; no se rellena con uno posterior
        c = c.dropna()
        total_ars = total_ars.reindex(c.index)
        c = c if len(c) else None
    total_usd = total_ars / c if c is not None else None
    paso = max(1, len(total_ars) // 260)
    out["serie"] = {"fechas": [d.strftime("%Y-%m-%d") for d in total_ars.index[::paso]],
                    "ars": [round(float(x), 2) for x in total_ars.values[::paso]],
                    "usd": [round(float(x), 2) for x in total_usd.values[::paso]] if total_usd is not None else None}

    def rend(serie, dias):
        if serie is None or len(serie) < 2:
            return None
        ini = serie[serie.index <= serie.index[-1] - pd.Timedelta(days=dias)]
        if ini.empty:
            return None
        return round(float(serie.iloc[-1] / ini.iloc[-1] - 1) * 100, 2)

    plazos = [("1 semana", 7), ("1 mes", 30), ("3 meses", 91), ("6 meses", 182), ("1 año", 365)]
    inicio_anio = pd.Timestamp(year=pd.Timestamp(hasta).year, month=1, day=1)
    filas = [{"plazo": n, "ars": rend(total_ars, d), "usd": rend(total_usd, d)} for n, d in plazos]
    ya = total_ars[total_ars.index < inicio_anio]
    if not ya.empty:
        filas.insert(4, {"plazo": "En el año", "ars": round(float(total_ars.iloc[-1] / ya.iloc[-1] - 1) * 100, 2),
                         "usd": round(float(total_usd.iloc[-1] / total_usd[total_usd.index < inicio_anio].iloc[-1] - 1) * 100, 2)
                         if total_usd is not None else None})
    out["rendimientos"] = filas
    base = total_usd if total_usd is not None else total_ars
    r = np.log(base).diff().dropna()
    r = r[r.abs() < 0.35]
    pico = base.cummax()
    out["riesgo"] = {"vol_anual": round(float(r.std() * np.sqrt(252)) * 100, 2),
                     "max_caida": round(float((base / pico - 1).min()) * 100, 2),
                     "caida_actual": round(float(base.iloc[-1] / pico.iloc[-1] - 1) * 100, 2),
                     "max_valor": round(float(pico.iloc[-1]), 2),
                     "fecha_max": pico.idxmax().strftime("%Y-%m-%d"),
                     "moneda": "USD" if total_usd is not None else "ARS"}
    anual = rend(base, 365)
    if anual is not None and out["riesgo"]["vol_anual"]:
        out["riesgo"]["sharpe_1a"] = round((anual / 100 - tasa_libre) / (out["riesgo"]["vol_anual"] / 100), 2)
    # por activo: rendimiento y aporte al riesgo
    act = []
    Ru = {}
    for t, serie_v in precios.items():
        pr = serie_v.dropna()
        pu = (pr / c.reindex(pr.index).ffill()).dropna() if c is not None else pr
        Ru[t] = np.log(pu).diff()
        act.append({"ticker": t, "r_1m_usd": rend(pu, 30), "r_1a_usd": rend(pu, 365), "r_1m_ars": rend(pr, 30), "r_1a_ars": rend(pr, 365)})
    R = pd.DataFrame(Ru).dropna()
    R = R[(R.abs() < 0.35).all(axis=1)].tail(252)
    if len(R) > 30 and R.shape[1] >= 1:
        pesos = {p["ticker"]: p["valor_ars"] for p in pos if p["ticker"] in R.columns}
        tot = sum(pesos.values()) or 1
        w = np.array([pesos[t] / tot for t in R.columns])
        S = R.cov().values * 252
        var = float(w @ S @ w)
        aporte = w * (S @ w) / var if var > 0 else w
        for a in act:
            if a["ticker"] in R.columns:
                a["aporte_riesgo"] = round(float(aporte[list(R.columns).index(a["ticker"])]) * 100, 1)
    pesos_v = {p["ticker"]: p.get("peso", 0) for p in pos}
    for a in act:
        a["peso"] = round(pesos_v.get(a["ticker"], 0) * 100, 1)
    act.sort(key=lambda a: -(a["peso"] or 0))
    out["activos"] = act
    validos = [a for a in act if a.get("r_1a_usd") is not None]
    if validos:
        out["mejor"] = max(validos, key=lambda a: a["r_1a_usd"])["ticker"]
        out["peor"] = min(validos, key=lambda a: a["r_1a_usd"])["ticker"]
    return out
