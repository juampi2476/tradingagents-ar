"""Comprueba una afirmación con datos y una cuenta. Acá no interviene la IA: cada veredicto sale de comparar dos números, con la tolerancia a la
vista, y lleva el dato, su fecha, su fuente y la cuenta hecha."""
from __future__ import annotations

import datetime as dt
import math
import re

import pandas as pd

from .afirmaciones import MESES, PERIODOS, RB, RS, Afirmacion, norm

V, P, F, N, A = "verdadero", "parcial", "falso", "no verificable", "aclarar"
INDICES = {"^GSPC": ("S&P 500", "SPY", "USD"), "^IXIC": ("Nasdaq", "QQQ", "USD"), "^DJI": ("Dow Jones", "DIA", "USD"), "^MERV": ("Merval", "", "ARS"), "BZ=F": ("Petróleo Brent", "", "USD"),
           "GC=F": ("Oro", "GLD", "USD"), "SI=F": ("Plata", "SLV", "USD")}
MACRO = {"RIESGO_PAIS": "Riesgo país", "DOLAR_blue": "Dólar blue", "DOLAR_oficial": "Dólar oficial", "DOLAR_bolsa": "Dólar MEP", "DOLAR_contadoconliqui": "Dólar CCL", "DOLAR_mayorista": "Dólar mayorista",
         "INFLACION_AR": "Inflación de la Argentina", "INFLACION_EEUU": "Inflación de EE.UU.", "TASA_FED": "Tasa de la Reserva Federal", "DESEMPLEO_EEUU": "Desempleo de EE.UU."}
SERIES_MACRO = {k for k in MACRO if k.startswith(("RIESGO", "DOLAR"))}
MUCHO = {"1d": 4, "ayer": 4, "sem": 7, "1s": 7, "mes": 10, "1m": 10, "3m": 15, "q": 15, "6m": 20, "ytd": 20, "1a": 25}
YF = "https://finance.yahoo.com/quote/"


def num(x: float, nd: int = 2) -> str:
    return f"{x:,.{nd}f}".replace(",", "·").replace(".", ",").replace("·", ".")


def pct(x: float, nd: int = 1) -> str:
    if abs(x) < .05 and x:
        nd = 2
    return ("+" if x > 0 else "") + num(x, nd) + "%"


def plata(x: float, mon: str = "USD") -> str:
    s, a = {"USD": "US$", "ARS": "$", "EUR": "€"}.get(mon, mon), abs(x)
    if x < 0:
        return "−" + plata(a, mon)
    if a >= 1e12:
        return f"{s} {num(x / 1e12)} billones"
    if a >= 1e9:
        return f"{s} {num(x / 1e9, 1)} mil millones"
    if a >= 1e6:
        return f"{s} {num(x / 1e6, 0)} millones"
    return f"{s} {num(x, 4 if a < 5 else 2)}"


def dia(x) -> str:
    return f"{pd.Timestamp(x):%d/%m/%Y}"


# ------------------------------------------------------------------ tolerancias, a la vista

def tolerancia(valor: float, unidad: str, comparador: str) -> float:
    """Cuánto puede diferir el número dicho del real, según cómo lo dice:
    - «exactamente 29%»: nada, salvo el redondeo a la cantidad de decimales que se muestra (0,05 puntos).
    - «29%»: el redondeo de quien habla. Medio punto, que es redondear al entero, o 2% del número cuando es grande (105 por 104).
    - «casi», «cerca de», «unos 29%»: 1 punto o 10% del número: quien dice «cerca de 30» redondea a la decena más próxima o a la mitad.
    - «más de», «menos de», «al menos», «como mucho»: nada. Son límites, y un límite se cumple o no.
    En plata, 1% y 10%. En múltiplos (P/E), 0,3 o 2%, y 1 o 10%."""
    v = abs(valor)
    if comparador == "==":
        return {"%": .05, "veces": .05}.get(unidad, max(.005, .0001 * v))
    if unidad == "%":
        return max(1.0, .10 * v) if comparador == "~" else max(.5, .02 * v)
    if unidad == "veces":
        return max(1.0, .10 * v) if comparador == "~" else max(.3, .02 * v)
    return (.10 if comparador == "~" else .01) * v


def cumple(real: float, a: Afirmacion) -> tuple[bool, str]:
    """¿El número real es el que dice la afirmación? Devuelve también la regla usada, en palabras."""
    v, c, u = a.valor, a.comparador, a.unidad
    real = round(real, 6)                     # 130 ÷ 100 − 1 no da 0,3 justo en la computadora
    f = (lambda x: num(x, 1) + "%") if u == "%" else (lambda x: num(x, 1)) if u == "veces" else (lambda x: plata(x, a.moneda or "USD"))
    if c == "entre":
        lo, hi = sorted((v, a.valor2))
        return lo <= real <= hi, f"entre {f(lo)} y {f(hi)}, los dos incluidos"
    if c == "><":
        return v < real < a.valor2, f"más de {f(v)} y menos de {f(a.valor2)}, las dos cosas"
    if c in (">", ">=", "<", "<="):
        ok = {">": real > v, ">=": real >= v, "<": real < v, "<=": real <= v}[c]      # sin margen: 30% no es «más de 30%»
        return ok, {">": "más de", ">=": "al menos", "<": "menos de", "<=": "como mucho"}[c] + " " + f(v)
    t = a.medio if c == "==" and a.medio else tolerancia(v, u, c)      # «exactamente»: hasta el último decimal que se dijo
    return abs(real - v) <= t + 1e-9, f"{f(v)}{' aproximado' if c == '~' else ' exacto' if c == '==' else ''}: se acepta de {f(v - t)} a {f(v + t)}"


# ------------------------------------------------------------------ los datos

class Activo:
    """Datos de un activo, bajados recién cuando hacen falta. Las pruebas lo reemplazan por uno inventado con los mismos métodos."""

    def __init__(self, ticker: str, hoy: dt.date):
        self.ticker, self.hoy, self._c = ticker, hoy, {}
        self.inst = None
        if ticker not in INDICES and ticker not in MACRO:
            from . import instrumentos as I
            local = ticker in I.LOCALES_ADR or ticker in I.LOCALES_SIN_ADR or I._es_cedear(ticker)
            self.inst = I.resolver_analisis(ticker, None if local else "exterior")

    def _una(self, clave, f):
        if clave not in self._c:
            try:
                self._c[clave] = f()
            except Exception as e:  # noqa: BLE001
                print(f"[chequeo] {self.ticker} {clave}: {type(e).__name__}", flush=True)
                self._c[clave] = None
        return self._c[clave]

    @property
    def nombre(self) -> str:
        if self.ticker in INDICES:
            return INDICES[self.ticker][0]
        if self.ticker in MACRO:
            return MACRO[self.ticker]
        from .aciertos import nombre_corto
        return nombre_corto(self.inst)

    @property
    def simbolo(self) -> str:
        if self.inst is None:
            return self.ticker
        return self.inst.yahoo_externo or (self.inst.ticker if self.inst.es_exterior else self.inst.yahoo_local)

    @property
    def moneda(self) -> str:
        if self.ticker in MACRO:
            return "ARS" if self.ticker.startswith("DOLAR") else ""
        if self.ticker in INDICES:
            return INDICES[self.ticker][2]
        return "ARS" if self.simbolo.endswith(".BA") else "USD"

    @property
    def argentina(self) -> bool:
        return bool(self.inst is not None and self.inst.tipo == "local")

    @property
    def clase(self) -> str:
        if self.ticker in INDICES:
            return "indice"
        if self.ticker in MACRO:
            return "macro"
        from .datos import contexto
        return self._una("clase", lambda: contexto.clase_de(self.inst)) or "empresa"

    @property
    def tiene_balances(self) -> bool:
        return self.clase in ("empresa", "argentina")

    def fuente(self, moneda: str = "") -> dict:
        if self.ticker in MACRO:
            f = {"INFLACION_AR": ("INDEC, por ArgentinaDatos", "https://argentinadatos.com"), "INFLACION_EEUU": ("Oficina de Estadísticas Laborales de EE.UU. (BLS)", "https://www.bls.gov/cpi/"),
                 "DESEMPLEO_EEUU": ("Oficina de Estadísticas Laborales de EE.UU. (BLS)", "https://www.bls.gov/cps/"), "TASA_FED": ("Reserva Federal de Nueva York", "https://www.newyorkfed.org/markets/reference-rates/effr")}
            n, l = f.get(self.ticker, ("ArgentinaDatos", "https://argentinadatos.com"))
            return {"fuente": n, "link": l}
        s = self.inst.yahoo_local if moneda == "ARS" and self.inst is not None and self.inst.yahoo_local else self.simbolo
        return {"fuente": f"Yahoo Finance ({s})", "link": YF + s.replace("^", "%5E").replace("=", "%3D")}

    def cierres(self, moneda: str = "") -> pd.Series:
        """Cierres ajustados por splits, sin dividendos. En pesos: el papel de BYMA."""
        moneda = moneda or self.moneda

        def f():
            h = self.hoy.isoformat()
            if self.ticker in SERIES_MACRO:
                from .datos import macro
                s = macro.riesgo_pais() if self.ticker == "RIESGO_PAIS" else macro.dolar_historico(self.ticker.split("_", 1)[1])
                return s[s.index <= pd.Timestamp(h)] if s is not None else None
            from .datos import mercado
            sim = self.simbolo
            if moneda == "ARS" and self.moneda != "ARS":
                sim = self.inst.yahoo_local if self.inst is not None and self.inst.tipo in ("cedear", "local") else None
            elif moneda == "USD" and self.moneda == "ARS":
                return None
            if not sim:
                return None
            d = mercado.precios(sim, h, 365 * 30)
            return d["Close"].dropna() if len(d) else None
        s = self._una("c" + moneda, f)
        return s if s is not None else pd.Series(dtype=float, index=pd.DatetimeIndex([]))

    def dividendos(self) -> list | None:
        """[(fecha, monto por acción)], lista vacía si no paga, None si no hay dato."""
        def f():
            if self.inst is None or self.clase in ("cripto", "oro", "indice"):
                return []
            from .dividendos import _bajar
            d = _bajar(self.simbolo)
            return None if d is None else [(x, v) for x, v in d["pagos"] if x <= self.hoy.isoformat()]
        return self._una("div", f)

    def cuentas(self) -> dict:
        """Números de los balances: ver fundamentales.cuentas."""
        def f():
            if not self.tiene_balances:
                return {}
            from .datos import fundamentales
            return fundamentales.cuentas(self.simbolo, self.hoy.isoformat())
        return self._una("cuentas", f) or {}

    def comparables(self) -> list:
        """[(nombre, P/E)] de empresas del mismo sector."""
        def f():
            from .datos import fundamentales
            return fundamentales.comparables(self.simbolo, self.hoy.isoformat())
        return self._una("pares", f) or []

    def mensual(self) -> pd.Series:
        """Para la inflación, la tasa y el desempleo: el valor publicado, por mes o por día."""
        def f():
            from .datos import contexto, macro
            t = pd.Timestamp(self.hoy)
            if self.ticker == "INFLACION_AR":
                s = macro.inflacion_mensual()
                return s[s.index <= t - pd.Timedelta(days=12)] if s is not None else None
            return contexto._eeuu({"INFLACION_EEUU": "CPIAUCNS", "TASA_FED": "DFEDTARU", "DESEMPLEO_EEUU": "UNRATE"}[self.ticker])
        s = self._una("mensual", f)
        return s if s is not None else pd.Series(dtype=float, index=pd.DatetimeIndex([]))


# ------------------------------------------------------------------ el tramo del que se habla

def tramo(c: pd.Series, periodo: str, hoy: dt.date) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """(cierre de partida, cierre final). La partida es el último cierre ANTERIOR al período. None si la historia no llega."""
    if len(c) < 2:
        return None
    ult = c.index[-1]

    def antes(x) -> pd.Timestamp | None:
        s = c.index[c.index < pd.Timestamp(x)]
        return s[-1] if len(s) else None

    def hasta(x) -> pd.Timestamp | None:
        s = c.index[c.index <= pd.Timestamp(x)]
        return s[-1] if len(s) else None
    fin = ult
    if periodo == "1d":
        ini = c.index[-2]
    elif periodo == "ayer":
        if ult.date() >= hoy:
            if len(c) < 3:
                return None
            fin, ini = c.index[-2], c.index[-3]
        else:
            ini = c.index[-2]
    elif periodo == "sem":
        ini = antes(ult - pd.Timedelta(days=ult.weekday()))
    elif periodo == "mes":
        ini = antes(ult.replace(day=1))
    elif periodo == "ytd":
        ini = antes(ult.replace(month=1, day=1))
    elif periodo in ("1s", "1m", "3m", "6m", "1a", "q"):
        ini = hasta(ult - {"1s": pd.DateOffset(days=7), "1m": pd.DateOffset(days=30), "3m": pd.DateOffset(months=3), "q": pd.DateOffset(months=3), "6m": pd.DateOffset(months=6), "1a": pd.DateOffset(years=1)}[periodo])
    elif periodo[:2] == "d:":
        ini = hasta(ult - pd.Timedelta(days=int(periodo[2:])))
    elif periodo[:2] == "a:":
        ini = hasta(ult - pd.DateOffset(years=int(periodo[2:])))
    elif periodo[:2] == "y:":
        a = int(periodo[2:])
        ini, fin = antes(f"{a}-01-01"), hasta(f"{a}-12-31")
        if fin is None or fin.year != a:
            return None
    elif periodo[:2] == "m:":
        p = pd.Timestamp(periodo[2:] + "-01")
        ini, fin = antes(p), hasta(p + pd.offsets.MonthEnd(0))
        if fin is None or (fin.year, fin.month) != (p.year, p.month):
            return None
    elif periodo[:6] == "desde:":
        ini = antes(periodo[6:])
    else:
        return None
    return (ini, fin) if ini is not None and fin is not None and ini < fin else None


def nombre_periodo(p: str) -> str:
    if p in PERIODOS:
        return PERIODOS[p]
    k, _, v = p.partition(":")
    if k == "q":
        return "en los últimos 3 meses"
    if k == "d":
        return f"en los últimos {v} días"
    if k == "a":
        return f"en los últimos {v} años"
    if k == "y":
        return f"en {v}"
    if k == "m":
        return f"en {MESES[int(v[5:]) - 1]} de {v[:4]}"
    return f"desde el {dia(v)}"


# ------------------------------------------------------------------ la respuesta de una afirmación

CLASES = {"hecho": "Hecho que se puede comprobar", "comparacion": "Comparación", "opinion": "Opinión", "pronostico": "Pronóstico", "rumor": "Rumor", "ambigua": "No queda claro qué afirma"}


def _res(a: Afirmacion, x: Activo | None, estado: str, explica: str, datos: list | None = None, calculo: str = "", limites: list | None = None, regla: str = "", afirma: str = "", **otros) -> dict:
    lim = list(limites or [])
    if a.condicional and estado in (V, P, F):
        lim.append("Está dicho en condicional («habría»): comprobamos si pasó.")
    if a.ironia:
        lim.append("Suena a ironía. Lo tomamos al pie de la letra.")
    return {"dice": a.dice[:160], "clase": a.clase, "tipo": CLASES[a.clase], "medida": a.medida, "estado": estado, "explica": explica, "datos": datos or [], "calculo": calculo, "regla": regla,
            "limites": lim, "afirma": afirma or (f"Un dato sobre {x.nombre}" if x is not None else "Un dato de bolsa"), "ticker": x.ticker if x is not None else "",
            "leimos": {k: v for k, v in (("activo", x.nombre if x is not None else ""), ("signo", {1: "sube o más", -1: "baja o menos"}.get(a.signo, "")), ("magnitud", a.valor), ("magnitud_hasta", a.valor2), ("unidad", a.unidad),
                                        ("comparador", a.comparador if a.valor is not None else ""), ("moneda", a.moneda), ("periodo", nombre_periodo(a.periodo) if a.periodo else ""), ("negada", a.negada)) if v not in ("", None, False)}, **otros}


def _preguntar(a: Afirmacion, x: Activo, que: str, opciones: list) -> dict:
    """opciones: [(texto del botón, cómo queda la frase)]."""
    return _res(a, x, A, que, opciones=[{"boton": b, "agrega": t} for b, t in opciones])


def _dato(texto: str, fecha, x: Activo, moneda: str = "") -> dict:
    return {"texto": texto, "fecha": dia(fecha) if fecha is not None else "", **x.fuente(moneda)}


def _invertir(estado: str) -> str:
    return {V: F, F: V}.get(estado, estado)


def _vieja(c: pd.Series, hoy: dt.date) -> list:
    d = (hoy - c.index[-1].date()).days if len(c) else 0
    return [f"El último precio que tenemos es del {dia(c.index[-1])}: puede estar atrasado."] if d > 5 else []


def _al(x, f, hoy: dt.date) -> str:
    """Un precio de hoy con la rueda abierta (o de una cripto, que no cierra) no es un cierre."""
    if x.clase == "macro":
        return f"en la cotización del {dia(f)}"
    vivo = pd.Timestamp(f).date() >= hoy and (x.clase == "cripto" or bool(_en_curso(x, pd.Series([1.0], index=[pd.Timestamp(f)]), hoy)))
    return f"en la última cotización del {dia(f)}" if vivo else f"al cierre del {dia(f)}"


def _en_curso(x: Activo, c: pd.Series, hoy: dt.date) -> list:
    if len(c) and c.index[-1].date() == hoy and not x.simbolo.endswith("-USD"):
        ahora = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).time()
        if dt.time(10, 30) <= ahora < dt.time(18, 15):
            return ["El mercado está abierto: el precio de hoy todavía puede cambiar."]
    return []


def _cambio(x: Activo, moneda: str, periodo: str, hoy: dt.date, total: bool = False, por_anio: bool = False):
    """(variación %, precio inicial, precio final, día inicial, día final, dividendos) o None."""
    c = x.cierres(moneda)
    t = tramo(c, periodo, hoy)
    if not t:
        return None
    a, b = float(c[t[0]]), float(c[t[1]])
    div = 0.0
    if total:
        d = x.dividendos()
        if d is None:
            return None
        div = sum(v for f, v in d if t[0] < pd.Timestamp(f) <= t[1])
    r = (b + div) / a
    if por_anio and (t[1] - t[0]).days > 370:
        r **= 365.25 / (t[1] - t[0]).days
    return (r - 1) * 100, a, b, t[0], t[1], div


OPC_PERIODO = [("Hoy", "hoy"), ("Último mes", "en el último mes"), ("Este año", "este año"), ("Último año", "en el último año")]
ALTERNATIVA = {"mes": "1m", "sem": "1s"}      # «este mes» puede ser desde el día 1 o los últimos 30 días


def _dicho(a: Afirmacion) -> str:
    """El número tal como lo dice la frase: «más de 30%», «exactamente 29%»."""
    dec = round(-math.log10(2 * a.medio)) if a.medio else 1
    f = lambda v: (num(v, dec) if a.comparador == "==" and dec > 1 else num(v, 2).rstrip("0").rstrip(",")) + "%"  # noqa: E731
    if a.comparador == "><":
        return f"más de {f(a.valor)} y menos de {f(a.valor2)}"
    if a.valor2 is not None:
        return f"entre {f(a.valor)} y {f(a.valor2)}"
    return {">": "más de ", ">=": "al menos ", "<": "menos de ", "<=": "como mucho ", "~": "cerca de ", "==": "exactamente "}.get(a.comparador, "") + f(a.valor)


def _juzga_cambio(a: Afirmacion, r: float) -> tuple[str, str, str]:
    """(estado, explicación corta, regla) de un cambio porcentual real `r`, sin mirar la negación."""
    real, dijo = ("subió" if r > 0 else "bajó"), ("subió" if a.signo > 0 else "bajó")
    if a.valor is None:
        if abs(r) < .05:
            return F, "Prácticamente no se movió.", "tenía que moverse para ese lado"
        if (r > 0) != (a.signo > 0):
            return F, f"Fue al revés: {real} {num(abs(r), 1)}%.", "tenía que moverse para ese lado"
        if a.mucho and a.periodo:
            tope = MUCHO.get(a.periodo) or 25
            if abs(r) < tope:
                return P, f"Es verdad que {real}, pero fue {num(abs(r), 1)}%: no llega a lo que tomamos como mucho en ese plazo ({tope}%).", f"«mucho» es una opinión: acá usamos {tope}% o más para ese plazo"
        return V, f"Es así: {real} {num(abs(r), 1)}%.", "alcanza con que se haya movido para ese lado"
    m = r * (1 if a.signo >= 0 else -1)                       # cuánto se movió para el lado que dice
    ok, regla = cumple(m, a)
    if a.valor == 0 and a.comparador in ("=", "~", "=="):      # «varió 0%», «subió exactamente 0%»: dice que quedó igual (lo dudoso ya se preguntó en _cero_dudoso)
        return (V, f"Es así: quedó prácticamente igual ({pct(r, 2)}).", regla) if ok else (F, f"No quedó igual: {real} {num(abs(r), 1 if abs(r) >= .1 else 2)}%.", regla)
    if a.signo and round(m, 6) <= 0 and not (a.valor == 0 and ok):         # primero el lado y después la magnitud: una suba no confirma «bajó menos de 10%»
        return F, f"Fue al revés: {real} {num(abs(r), 1)}%, y dice que {dijo} {_dicho(a)}." if abs(r) >= .05 else f"Prácticamente no se movió, y dice que {dijo} {_dicho(a)}.", regla
    fino = max(1, min(4, round(-math.log10(2 * a.medio)))) if a.comparador == "==" and a.medio and a.medio < .05 else 2 if min(abs(m - z) for z in (a.valor, a.valor2) if z is not None) < .1 and abs(m - round(m, 1)) > 1e-6 else 1      # cerca del límite se muestran dos decimales
    if a.comparador in (">", ">=", "<", "<=", "><", "==", "entre") and not ok and m > 0:
        return F, f"Es verdad que {real}, pero no eso: fue {num(abs(r), fino)}% y dice {_dicho(a)}.", regla
    if ok:
        return V, f"Es así: {real} {num(abs(r), fino if a.comparador in ('>', '<', '><', '==') else 1)}%.", regla
    return F, f"Es verdad que {dijo}, pero no eso: fue {num(abs(r), 1)}% y dice {_dicho(a)}.", regla


def variacion(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    v = "subió" if a.signo > 0 else "bajó"
    cuanto = " " + _dicho(a) if a.valor is not None else ""
    afirma = lambda p: f"{x.nombre} {'no ' if a.negada else ''}{v}{cuanto} {nombre_periodo(p)}" + (" en pesos" if a.moneda == "ARS" and x.moneda != "ARS" else "")  # noqa: E731
    if a.moneda == "EUR":
        return _res(a, x, N, "No comprobamos variaciones en euros.")
    if not a.periodo:
        return _preguntar(a, x, f"Dice que {v}, pero no desde cuándo. ¿En qué período?", OPC_PERIODO)
    mon = a.moneda or x.moneda
    c = _cambio(x, mon, a.periodo, hoy, a.total, a.por_anio)
    if c is None:
        if mon == "ARS" and x.moneda == "USD" and not len(x.cierres("ARS")):
            return _res(a, x, N, "No tenemos su precio en pesos para comprobarlo.")
        s = x.cierres(mon)
        return _res(a, x, N, f"No tenemos precios que cubran ese período: los que hay empiezan el {dia(s.index[0])}." if len(s) else "No conseguimos sus precios ahora. Probá en unos minutos.")

    def juzgar(k):
        e, ex, regla = _juzga_cambio(a, k[0])
        if a.negada:
            e = V if (a.valor is None and abs(k[0]) < .05) else _invertir(e)
            ex = f"{'Subió' if k[0] > 0 else 'Bajó'} {num(abs(k[0]), 1)}%." if abs(k[0]) >= .05 else "Prácticamente no se movió."
            if a.valor is None:
                ex += f" El dato niega que haya {'subido' if a.signo > 0 else 'bajado'}{', y es así' if e == V else ', y eso es lo que pasó'}."
            else:
                ex += f" El dato niega que haya sido {_dicho(a)}, y {'es así' if e == V else 'sí fue eso'}."
        return e, ex, regla
    est, ex, regla = juzgar(c)
    # «este mes»: si desde el día 1 y en los últimos 30 días dan distinto, se pregunta en vez de elegir
    alt = ALTERNATIVA.get(a.periodo)
    if alt:
        o = _cambio(x, mon, alt, hoy, a.total)
        if o and juzgar(o)[0] != est:
            n1, n2 = ("Este mes", "Últimos 30 días") if alt == "1m" else ("Esta semana", "Últimos 7 días")
            return _res(a, x, A, f"Depende de cómo se cuente: {PERIODOS[a.periodo]} {pct(c[0])} y {PERIODOS[alt]} {pct(o[0])}. ¿Cuál querés revisar?",
                        opciones=[{"boton": n1, "agrega": f"desde el {(c[3] + pd.Timedelta(days=1)).day} de {MESES[(c[3] + pd.Timedelta(days=1)).month - 1]}"},
                                  {"boton": n2, "agrega": "en los últimos 30 días" if alt == "1m" else "en los últimos 7 días"}],
                        datos=[_dato(f"{PERIODOS[a.periodo].capitalize()}: {pct(c[0])}", c[4], x, mon), _dato(f"{PERIODOS[alt].capitalize()}: {pct(o[0])}", o[4], x, mon)])
    lim = _vieja(x.cierres(mon), hoy) + _en_curso(x, x.cierres(mon), hoy)
    if x.argentina and not a.moneda:             # la misma acción sube distinto en pesos y en dólares
        o = _cambio(x, "ARS", a.periodo, hoy, a.total, a.por_anio)
        if o and juzgar(o)[0] != est:
            return _res(a, x, A, f"Depende de la moneda: en pesos {pct(o[0])} y en dólares {pct(c[0])}. ¿De cuál habla?", opciones=[{"boton": "En pesos", "agrega": "en pesos"}, {"boton": "En dólares", "agrega": "en dólares"}],
                        datos=[_dato(f"En pesos, en BYMA: {pct(o[0])}", o[4], x, "ARS"), _dato(f"En dólares, en Nueva York: {pct(c[0])}", c[4], x, "USD")])
        if o:
            lim.append(f"En dólares. En pesos fue {pct(o[0])}.")
    elif x.moneda == "USD" and mon == "USD" and x.inst is not None and x.inst.tipo == "cedear" and a.moneda != "USD":
        lim.append("Es la variación en dólares del activo original. El CEDEAR en pesos cambia además con el dólar.")
    s = plata if x.ticker != "RIESGO_PAIS" and x.clase != "indice" else (lambda v_, m_="": num(v_, 0) + " puntos")
    cuenta = f"({s(c[2], mon)}{' + ' + s(c[5], mon) + ' de dividendos' if a.total and c[5] else ''} ÷ {s(c[1], mon)}) − 1 = {pct(((c[2] + c[5]) / c[1] - 1) * 100, 2)}" + (f", que por año es {pct(c[0], 1)}" if a.por_anio else "")
    if not a.total and x.clase in ("empresa", "argentina", "etf"):
        lim.append("Es la variación del precio, sin contar dividendos.")
    if a.periodo == "1d" and c[4].date() < hoy:
        lim.append(f"El último día con mercado fue el {dia(c[4])}.")
    return _res(a, x, est, ex, [_dato(f"{s(c[1], mon)} {_al(x, c[3], hoy)}", c[3], x, mon), _dato(f"{s(c[2], mon)} {_al(x, c[4], hoy)}", c[4], x, mon)], cuenta, lim, regla, afirma(a.periodo),
                medido=round(c[0], 2))


def variacion_dinero(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    if not a.periodo:
        return _preguntar(a, x, "No dice en qué período. ¿Cuál es?", OPC_PERIODO)
    mon = a.moneda or x.moneda
    c = _cambio(x, mon, a.periodo, hoy)
    if c is None:
        return _res(a, x, N, "No tenemos precios que cubran ese período.")
    m = (c[2] - c[1]) * a.signo
    ok, regla = cumple(m, a)
    ok = ok and (m > 0 or a.valor == 0)
    e = _invertir(V if ok else F) if a.negada else V if ok else F
    return _res(a, x, e, f"Pasó de {plata(c[1], mon)} a {plata(c[2], mon)}.", [_dato(f"{plata(c[1], mon)} {_al(x, c[3], hoy)}", c[3], x, mon), _dato(f"{plata(c[2], mon)} {_al(x, c[4], hoy)}", c[4], x, mon)],
                f"{plata(c[2], mon)} − {plata(c[1], mon)} = {plata(c[2] - c[1], mon)}", ["Es por acción."], regla, f"{x.nombre} {'subió' if a.signo > 0 else 'bajó'} {plata(a.valor, mon)} {nombre_periodo(a.periodo)}")


def precio(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    puntos = x.clase == "indice" or x.ticker == "RIESGO_PAIS"
    if x.argentina and not a.moneda:
        return _preguntar(a, x, "No dice si es en pesos o en dólares. ¿Cuál?", [("En pesos", "pesos"), ("En dólares", "dólares")])
    mon = x.moneda if puntos else a.moneda or x.moneda
    c = x.cierres(mon)
    if not len(c):
        return _res(a, x, N, "No conseguimos ese precio para comparar.")
    u = float(c.iloc[-1])
    s = (lambda v: num(v, 0) + " puntos") if puntos else (lambda v: plata(v, mon))
    ok, regla = cumple(u, a if a.moneda else Afirmacion(**{**a.__dict__, "moneda": mon}))
    if puntos:
        regla = regla.replace("US$ ", "").replace("$ ", "")
    if not ok and not a.moneda and x.inst is not None and x.inst.tipo == "cedear":       # «Apple vale 24.000»: es el CEDEAR en pesos
        q = x.cierres("ARS")
        if len(q) and cumple(float(q.iloc[-1]), a)[0]:
            c, mon, u, ok = q, "ARS", float(q.iloc[-1]), True
    e = _invertir(V if ok else F) if a.negada else V if ok else F
    lim = _vieja(c, hoy) + _en_curso(x, c, hoy)
    if mon == "ARS" and x.inst is not None and x.inst.tipo == "cedear":
        lim.append("Es el precio del CEDEAR, que es una parte de la acción.")
    return _res(a, x, e, f"Vale {s(u)}.", [_dato(f"{s(u)} {_al(x, c.index[-1], hoy)}", c.index[-1], x, mon)], "", lim, regla,
                f"{x.nombre} {'no ' if a.negada else ''}vale {({'>': 'más de ', '>=': 'al menos ', '<': 'menos de ', '<=': 'como mucho ', '~': 'cerca de '}).get(a.comparador, '')}{s(a.valor)}", medido=u)


def extremo(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    alto = a.medida == "maximo"
    c = x.cierres(a.moneda or x.moneda)
    if len(c) < 200:
        return _res(a, x, N, "No tenemos suficiente historia de precios para saberlo.")
    mon, u, que = a.moneda or x.moneda, float(c.iloc[-1]), "más alto" if alto else "más bajo"
    anio = c[c.index > c.index[-1] - pd.DateOffset(years=1)]
    s = c if a.historico else anio
    e = s.idxmax() if alto else s.idxmin()
    d = (1 - u / float(s[e])) * 100 if alto else (u / float(s[e]) - 1) * 100
    en = "de su historia" if a.historico else "del último año"
    f = (lambda v: num(v, 0)) if x.clase == "indice" or x.ticker == "RIESGO_PAIS" else (lambda v: plata(v, mon))
    est = V if d <= 1 else P if d <= 3 else F
    ex = f"Está en su precio {que} {en}." if d < .05 else f"Está a {num(d, 1)}% de su precio {que} {en}." + (" Muy cerca, pero no ahí." if est == P else "")
    if a.negada:
        est = _invertir(est)
    lim = ["Son precios de cierre, corregidos por splits. Dentro del día pudo tocar otro valor."] + _vieja(c, hoy)
    if a.historico:
        lim.append(f"Nuestra historia de precios empieza el {dia(c.index[0])}.")
    elif not a.periodo:
        lim.append("No dice de qué tiempo: tomamos los últimos 12 meses.")
    return _res(a, x, est, ex, [_dato(f"Precio {que} {en}: {f(float(s[e]))}, el {dia(e)}", e, x, mon), _dato(f"Hoy: {f(u)}", c.index[-1], x, mon)], f"{f(u)} contra {f(float(s[e]))} = {num(d, 1)}% de distancia", lim,
                "verdadero hasta 1% de distancia; a medias hasta 3%", f"{x.nombre} {'no ' if a.negada else ''}está en su precio {que} {en}", medido=round(d, 2))


def desde_maximo(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    mon = a.moneda or x.moneda
    c = x.cierres(mon)
    if len(c) < 200:
        return _res(a, x, N, "No tenemos suficiente historia de precios para saberlo.")
    u = float(c.iloc[-1])

    def dist(s):
        return (1 - u / float(s.max())) * 100
    anio = c[c.index > c.index[-1] - pd.DateOffset(years=1)]
    (h, sh), (y, sy) = (dist(c), c), (dist(anio), anio)
    (oh, regla), oy = cumple(h, a), cumple(y, a)[0]
    if a.periodo == "1a":
        h, sh, oh = y, sy, oy
    elif not a.historico and oh != oy:
        return _res(a, x, A, f"Depende del máximo: está {num(h, 1)}% abajo del histórico y {num(y, 1)}% abajo del último año. ¿Cuál es?",
                    opciones=[{"boton": "Máximo histórico", "agrega": "histórico"}, {"boton": "Del último año", "agrega": "del último año"}])
    s = sh
    e = V if oh else F
    return _res(a, x, _invertir(e) if a.negada else e, f"Está {num(h, 1)}% por debajo de su máximo.", [_dato(f"Máximo de cierre: {plata(float(s.max()), mon)}, el {dia(s.idxmax())}", s.idxmax(), x, mon), _dato(f"Hoy: {plata(u, mon)}", c.index[-1], x, mon)],
                f"1 − ({plata(u, mon)} ÷ {plata(float(s.max()), mon)}) = {num(h, 1)}%", ["Son precios de cierre, corregidos por splits."], regla, f"{x.nombre} está {num(a.valor, 1).removesuffix(',0')}% abajo de su máximo", medido=round(h, 2))


def no_bajo_de(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    if not a.periodo:
        return _preguntar(a, x, "No dice en qué período. ¿Cuál es?", OPC_PERIODO)
    mon = a.moneda or x.moneda
    c = x.cierres(mon)
    t = tramo(c, a.periodo, hoy)
    if not t:
        return _res(a, x, N, "No tenemos precios que cubran ese período.")
    s = c[(c.index > t[0]) & (c.index <= t[1])]
    m = float(s.min())
    return _res(a, x, V if m >= a.valor else F, f"Su cierre más bajo {nombre_periodo(a.periodo)} fue {plata(m, mon)}.", [_dato(f"{plata(m, mon)} el {dia(s.idxmin())}", s.idxmin(), x, mon)], "", ["Son precios de cierre: dentro del día pudo valer menos."],
                f"todos los cierres en {plata(a.valor, mon)} o más", f"{x.nombre} no bajó de {plata(a.valor, mon)} {nombre_periodo(a.periodo)}")


def quieta(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    if not a.periodo:
        return _preguntar(a, x, "No dice en qué período. ¿Cuál es?", OPC_PERIODO)
    c = _cambio(x, a.moneda or x.moneda, a.periodo, hoy)
    if c is None:
        return _res(a, x, N, "No tenemos precios que cubran ese período.")
    tope = max(1.0, (MUCHO.get(a.periodo) or 25) / 5)
    return _res(a, x, V if abs(c[0]) <= tope else F, f"Se movió {pct(c[0])}.", [_dato(f"Variación {nombre_periodo(a.periodo)}: {pct(c[0])}", c[4], x)], "", [], f"«quieta» es una opinión: acá usamos hasta {num(tope, 1)}% para ese plazo", f"{x.nombre} casi no se movió {nombre_periodo(a.periodo)}")


# ------------------------------------------------------------------ dividendos y balances

def dividendo(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    if x.clase in ("cripto", "indice", "oro", "macro"):
        e = F
        return _res(a, x, _invertir(e) if a.negada else e, "No es una empresa ni un fondo que reparta dividendos." if x.clase != "indice" else "Un índice no paga dividendos: los pagan las empresas que lo forman.", [], "", [], "", f"{x.nombre} {'no ' if a.negada else ''}paga dividendos")
    d = x.dividendos()
    if d is None:
        return _res(a, x, N, "No conseguimos sus dividendos ahora. Probá en unos minutos.")
    lim_f = (hoy - dt.timedelta(days=370)).isoformat()
    ult = [(f, v) for f, v in d if f > lim_f]
    if a.medida == "dividendo":
        paga = bool(ult)
        e = V if paga else F
        return _res(a, x, _invertir(e) if a.negada else e, f"En los últimos 12 meses hizo {len(ult)} pago{'s' if len(ult) != 1 else ''}." if paga else "No pagó ninguno en los últimos 12 meses." + (f" El último que figura es del {dia(d[-1][0])}." if d else ""),
                    [_dato(f"Último: US$ {num(ult[-1][1])} por acción" if paga else "Sin pagos en 12 meses", ult[-1][0] if paga else hoy, x)], "", ["Que haya pagado no asegura que siga pagando."], "al menos un pago en los últimos 12 meses", f"{x.nombre} {'no ' if a.negada else ''}paga dividendos")
    if a.medida == "dividendo_cambio":
        if len(d) < 2:
            return _res(a, x, N, "No tenemos dos pagos para comparar.")
        (f0, v0), (f1, v1) = d[-2], d[-1]
        r = (v1 / v0 - 1) * 100
        e = V if (r > .5) == (a.signo > 0) and abs(r) > .5 else F
        return _res(a, x, _invertir(e) if a.negada else e, f"El último pago fue de US$ {num(v1, 3)} por acción y el anterior de US$ {num(v0, 3)}.", [_dato(f"US$ {num(v0, 3)}", f0, x), _dato(f"US$ {num(v1, 3)}", f1, x)], f"{num(v1, 3)} ÷ {num(v0, 3)} − 1 = {pct(r)}",
                    ["Algunas empresas pagan extras una vez al año: un pago puede no compararse con otro."], "comparamos los dos últimos pagos", f"{x.nombre} {'subió' if a.signo > 0 else 'bajó'} su dividendo")
    c = x.cierres(x.moneda)
    if not len(c):
        return _res(a, x, N, "No conseguimos su precio para hacer la cuenta.")
    total, u = sum(v for _, v in ult), float(c.iloc[-1])
    r = total / u * 100
    ok, regla = cumple(r, a)
    if a.comparador in ("=", "~"):
        t = max(.3, (.15 if a.comparador == "~" else .1) * a.valor)
        ok, regla = abs(r - a.valor) <= t, f"{num(a.valor, 1)}%: se acepta de {num(a.valor - t, 1)}% a {num(a.valor + t, 1)}%"
    e = V if ok else F
    return _res(a, x, _invertir(e) if a.negada else e, f"Rinde {num(r, 1)}% por año." if total else "No pagó dividendos en los últimos 12 meses.", [_dato(f"Pagó US$ {num(total)} por acción en 12 meses, en {len(ult)} pagos", ult[-1][0] if ult else hoy, x), _dato(f"Precio: US$ {num(u)}", c.index[-1], x)],
                f"{num(total)} ÷ {num(u)} = {num(r, 2)}%", ["Antes de impuestos. Con el precio de hoy y los pagos ya hechos."], regla, f"{x.nombre} paga {num(a.valor, 1).removesuffix(',0')}% de dividendos por año", medido=round(r, 2))


def _sin_balance(a, x) -> dict:
    return _res(a, x, N, f"{x.nombre} no es una empresa: no tiene ventas, ganancias ni deudas propias." if not x.tiene_balances else "No conseguimos sus balances completos para comprobarlo.")


def balance(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    """Ventas, ganancias, márgenes, deuda y tamaño."""
    k = x.cuentas()
    if not x.tiene_balances or not k:
        return _sin_balance(a, x)
    mon, m = k.get("moneda", "USD"), a.medida
    fin = k.get("cierre")
    neg = lambda e: _invertir(e) if a.negada else e  # noqa: E731
    d = lambda t, f=fin: _dato(t, f, x)  # noqa: E731
    trimestre = f"trimestre cerrado el {dia(fin)}" if fin is not None else "último trimestre"
    lim = ["Balance publicado por la empresa. Puede corregirse después."]
    if k.get("viejo"):
        lim.append("Es posible que ya haya un balance más nuevo que todavía no tenemos.")
    if mon == "ARS":
        lim.append("El balance está en pesos: una suba incluye la inflación.")

    # un crecimiento, una venta o una ganancia pueden ser del trimestre, de 12 meses o del año cerrado. Si no lo dice y no dan lo mismo, se pregunta
    n = a.dice.lower()
    pide_tri = bool(re.search(r"trimestr", n)) or a.periodo in ("q", "3m")
    pide_ano = not pide_tri and (a.periodo[:2] == "y:" or bool(re.search(r"a[nñ]o (?:cerrado|completo|fiscal)|balance anual|ejercicio", n)))
    pide_12m = not pide_tri and not pide_ano and bool(re.search(r"(?:12|doce) meses", n))
    cierre_anual = f"año cerrado el {dia(k['cierre_anual'])}" if k.get("cierre_anual") is not None else "último año completo"
    BOT = {"q": ("Último trimestre", "en el último trimestre"), "a": ("Últimos 12 meses", "en los últimos 12 meses"), "y": ("Último año cerrado", "en el último año cerrado")}
    botones = lambda cs: [{"boton": BOT[c][0], "agrega": BOT[c][1]} for c in cs]  # noqa: E731
    if m in ("ventas", "ganancia_crece", "ventas_nivel", "ganancia_nivel", "ganancia"):
        if pide_ano and a.periodo[:2] == "y:" and (k.get("cierre_anual") is None or str(k["cierre_anual"])[:4] != a.periodo[2:]):
            return _res(a, x, N, "No tenemos el balance de ese año para comparar.")
        if a.periodo and not (pide_tri or pide_ano or a.periodo in ("1a", "ytd")):
            return _res(a, x, N, "Los balances salen cada tres meses. Comprobamos el último trimestre, los últimos 12 meses o el último año cerrado: de ese período no tenemos el dato.")

    if m in ("ventas", "ganancia_crece"):
        q, y = ("ventas", "ventas_anual") if m == "ventas" else ("ganancia", "ganancia_anual")
        n1 = "ventas" if m == "ventas" else "ganancias"
        pares = {"q": (k.get(q), k.get(q + "_hace_un_ano"), trimestre, "contra el mismo trimestre del año anterior", fin), "y": (k.get(y), k.get(y + "_previa"), cierre_anual, "contra el año anterior", k.get("cierre_anual"))}

        def ver(cual):
            v1, v0, cuando, contra, f = pares[cual]
            if v1 is None or v0 is None or v0 <= 0:
                return None
            r = (v1 / v0 - 1) * 100
            est, _, regla = _juzga_cambio(a, r)
            return {"c": cual, "r": r, "e": neg(est), "ex": f"En el {cuando}, las {n1} {'crecieron' if r >= 0 else 'cayeron'} {num(abs(r), 1)}% {contra}.", "regla": regla, "v": (v1, v0), "f": f}
        L = [z for c in (("q",) if pide_tri else ("y",) if pide_ano else ("y", "q") if a.periodo == "1a" and not re.search(r"hace un a[nñ]o|interanual", n) else ("q", "y")) if (z := ver(c))]
        if not L:
            return _res(a, x, N, f"No tenemos dos balances comparables de sus {n1}" + (" (hace un año perdía plata, y ahí un porcentaje no significa nada)." if m == "ganancia_crece" else "."))
        datos = [d(f"{n1.capitalize()}: {plata(z['v'][0], mon)}, contra {plata(z['v'][1], mon)} un año antes", z["f"]) for z in L]
        if len({z["e"] for z in L}) > 1:
            return _res(a, x, A, f"No dice de qué período habla, y no da lo mismo. {' '.join(z['ex'] for z in L)} ¿Cuál querés revisar?", datos, opciones=botones([z["c"] for z in L]))
        z = L[0]
        return _res(a, x, z["e"], " ".join(w["ex"] for w in L), datos, f"({plata(z['v'][0], mon)} ÷ {plata(z['v'][1], mon)}) − 1 = {pct(z['r'], 1)}", lim + (["No dice de qué período habla: con las dos cuentas da lo mismo."] if len(L) > 1 else []), z["regla"],
                    f"Las {n1} de {x.nombre} {'no ' if a.negada else ''}{'crecieron' if a.signo > 0 else 'cayeron'}" + (f" {_dicho(a)}" if a.valor is not None else ""), medido=round(z["r"], 2))
    if m in ("ventas_nivel", "ganancia_nivel"):
        q = "ventas" if m == "ventas_nivel" else "ganancia"
        n1 = "vendió" if q == "ventas" else "ganó" if a.signo > 0 else "perdió"
        sig = -1 if (q == "ganancia" and a.signo < 0) else 1
        cuales = ("q",) if pide_tri else ("y",) if pide_ano else ("a",) if pide_12m else ("a", "y") if a.periodo in ("1a", "ytd") else ("q", "a", "y")
        op = [(c, v, t, f) for c, v, t, f in (("q", k.get(q), f"en el {trimestre}", fin), ("a", k.get(q + "_12m"), f"en los 12 meses cerrados el {dia(fin)}" if fin is not None else "en 12 meses", fin), ("y", k.get(q + "_anual"), f"en el {cierre_anual}", k.get("cierre_anual"))) if v is not None and c in cuales]
        if not op:
            return _sin_balance(a, x)
        if a.moneda and a.moneda != mon:
            return _res(a, x, N, f"El balance está en {'pesos' if mon == 'ARS' else 'dólares'} y el dato en otra moneda.")
        bien = lambda v: (q == "ventas" or v * sig > 0) and cumple(v * sig, a)[0]        # una pérdida no es «ganó menos de tanto»  # noqa: E731
        hizo = lambda v: "vendió" if q == "ventas" else "ganó" if v >= 0 else "perdió"  # noqa: E731
        datos = [d(f"{'Ventas' if q == 'ventas' else 'Resultado neto'}: {plata(v_, mon)} {t_}", f_) for _, v_, t_, f_ in op]
        if len({bien(v) for _, v, *_ in op}) > 1:
            return _res(a, x, A, "No dice de qué período habla, y no da lo mismo. " + " ".join(f"{t.capitalize()} {hizo(v)} {plata(abs(v), mon)}." for _, v, t, _ in op) + " ¿Cuál es?", datos, opciones=botones([c for c, *_ in op]))
        _, v, t, _ = op[0]
        e, extra = V if bien(v) else F, []
        if e == F and a.aviso == "escala" and any(cumple(v_ * sig * 1000, a)[0] for _, v_, *_ in op):
            extra = ["La cifra parece mal traducida: un «billion» en inglés son mil millones, no un billón."]
        return _res(a, x, neg(e), f"{t.capitalize()} {hizo(v)} {plata(abs(v), mon)}.", datos, "", lim + extra, cumple(v * sig, a)[1], f"{x.nombre} {'no ' if a.negada else ''}{n1} {plata(a.valor, a.moneda or mon)}")
    if m == "ganancia":
        op = [(c, v, t, f) for c, v, t, f in (("a", k.get("ganancia_12m"), "En 12 meses", fin), ("q", k.get("ganancia"), f"En el {trimestre}", fin), ("y", k.get("ganancia_anual"), f"En el {cierre_anual}", k.get("cierre_anual"))) if v is not None
              and c in (("q",) if pide_tri else ("y",) if pide_ano else ("a",) if pide_12m else ("a", "y") if a.periodo else ("a", "q"))]
        if not op:
            return _sin_balance(a, x)
        datos = [d(f"Resultado neto {t[0].lower() + t[1:]}: {plata(v, mon)}", f) for _, v, t, f in op]
        frase = lambda v, t: f"{t} {'ganó' if v > 0 else 'perdió'} {plata(abs(v), mon)}."  # noqa: E731
        if len({v > 0 for _, v, *_ in op}) > 1:
            return _res(a, x, A, "No dice de qué período habla, y no da lo mismo. " + " ".join(frase(v, t) for _, v, t, _ in op) + " ¿Cuál querés revisar?", datos, opciones=botones([c for c, *_ in op]))
        _, g, t, _ = op[0]
        return _res(a, x, neg(V if (g > 0) == (a.signo > 0) else F), frase(g, t), datos, "", lim, "resultado neto del período", f"{x.nombre} {'no ' if a.negada else ''}{'gana' if a.signo > 0 else 'pierde'} plata" + (" en el último trimestre" if pide_tri else ""))
    if m == "margen":
        g, v = k.get("ganancia_12m"), k.get("ventas_12m")
        if a.valor is None or g is None or not v:
            return _res(a, x, N, "Falta un número en el dato para poder compararlo." if a.valor is None else "No tenemos el dato.")
        oper = "operativo" in a.dice.lower()
        r = (k.get("operativo_12m") if oper else g)
        if r is None:
            return _res(a, x, N, "No tenemos su resultado operativo completo.")
        r = r / v * 100
        ok, regla = cumple(r, a)
        z1, z0 = k.get("operativo" if oper else "ganancia"), k.get("ventas")
        if not ok and not pide_12m and z1 is not None and z0 and cumple(z1 / z0 * 100, a)[0]:
            return _res(a, x, A, f"No dice de qué período habla, y no da lo mismo. Su margen {'operativo' if oper else 'neto'} fue {num(r, 1)}% en 12 meses y {num(z1 / z0 * 100, 1)}% en el {trimestre}. ¿Cuál querés revisar?", opciones=botones(["a", "q"])) if not pide_tri else \
                _res(a, x, neg(V), f"Su margen {'operativo' if oper else 'neto'} del {trimestre} fue {num(z1 / z0 * 100, 1)}%.", [d(f"De cada 100 que vendió le quedaron {num(z1 / z0 * 100, 1)}")], f"{plata(z1, mon)} ÷ {plata(z0, mon)} = {num(z1 / z0 * 100, 1)}%", lim, regla, f"{x.nombre} tuvo un margen de {_dicho(a)} en el último trimestre", medido=round(z1 / z0 * 100, 2))
        if pide_tri:
            if z1 is None or not z0:
                return _res(a, x, N, "No tenemos ese margen del último trimestre.")
            return _res(a, x, neg(F), f"Su margen {'operativo' if oper else 'neto'} del {trimestre} fue {num(z1 / z0 * 100, 1)}%.", [d(f"De cada 100 que vendió le quedaron {num(z1 / z0 * 100, 1)}")], f"{plata(z1, mon)} ÷ {plata(z0, mon)} = {num(z1 / z0 * 100, 1)}%", lim, regla, f"{x.nombre} tuvo un margen de {_dicho(a)} en el último trimestre", medido=round(z1 / z0 * 100, 2))
        return _res(a, x, neg(V if ok else F), f"Su margen {'operativo' if oper else 'neto'} de 12 meses es {num(r, 1)}%.", [d(f"De cada 100 que vendió le quedaron {num(r, 1)}")], f"{plata(r * v / 100, mon)} ÷ {plata(v, mon)} = {num(r, 1)}%", lim + ([] if oper or "neto" in a.dice.lower() else ["No dice qué margen: tomamos el neto."]), regla,
                    f"{x.nombre} tiene un margen de {num(a.valor, 1).removesuffix(',0')}%", medido=round(r, 2))
    if m in ("deuda", "deuda_neta", "deuda_nivel"):
        dd, cj = k.get("deuda"), k.get("caja")
        if dd is None:
            return _res(a, x, N, "En un banco la deuda es parte del negocio: esta cuenta no sirve." if k.get("banco") else "No tenemos su deuda en el último balance.")
        datos = [d(f"Deuda: {plata(dd, mon)}")] + ([d(f"Caja e inversiones de corto plazo: {plata(cj, mon)}")] if cj is not None else [])
        if m == "deuda":
            e = V if dd > 0 else F
            if a.negada and dd > 0 and cj is not None and cj > dd:
                return _res(a, x, P, f"Deuda tiene: {plata(dd, mon)}. Pero le alcanza la caja para pagarla toda.", datos, f"{plata(cj, mon)} − {plata(dd, mon)} = {plata(cj - dd, mon)}", lim, "sin deuda es sin deuda financiera", f"{x.nombre} no tiene deuda")
            return _res(a, x, neg(e), f"Tiene una deuda de {plata(dd, mon)}." if dd > 0 else "No tiene deuda financiera.", datos, "", lim, "", f"{x.nombre} {'no ' if a.negada else ''}tiene deuda")
        if m == "deuda_neta":
            if cj is None:
                return _res(a, x, N, "No tenemos su caja en el último balance.")
            e = V if (dd > cj) == (a.signo > 0) else F
            return _res(a, x, neg(e), f"Tiene {'más deuda que caja' if dd > cj else 'más caja que deuda'}.", datos, f"{plata(cj, mon)} − {plata(dd, mon)} = {plata(cj - dd, mon)}", lim, "", f"{x.nombre} tiene {'más deuda que caja' if a.signo > 0 else 'más caja que deuda'}")
        ok, regla = cumple(dd, a)
        return _res(a, x, neg(V if ok else F), f"Su deuda es de {plata(dd, mon)}.", datos, "", lim, regla, f"{x.nombre} debe {plata(a.valor, a.moneda or mon)}")
    if m == "capitalizacion":
        c = k.get("capitalizacion")
        if not c:
            return _res(a, x, N, "No tenemos su valor de mercado.")
        if a.valor is None:
            return _res(a, x, N, "Falta un número en el dato para poder compararlo.")
        if a.moneda in ("", "?"):
            a.moneda = "USD"
        b = Afirmacion(**{**a.__dict__})
        ok, regla = cumple(c, b)
        if b.comparador == "=":                       # la cantidad de acciones es la del último balance: se acepta 5%
            ok, regla = abs(c / a.valor - 1) <= .05, f"{plata(a.valor)}: se acepta 5% para cada lado"
        extra = ["La cifra parece mal traducida: un «billion» en inglés son mil millones y un «trillion», un billón."] if not ok and a.aviso == "escala" and abs(c * 1000 / a.valor - 1) <= .1 else []
        if not ok and a.valor >= 1e15 and abs(c * 1e6 / a.valor - 1) <= .1:
            extra = ["La cifra parece mal traducida: un «trillion» en inglés es un billón."]
        return _res(a, x, neg(V if ok else F), f"Vale {plata(c)} en la bolsa.", [d(f"Valor de mercado: {plata(c)}", k.get("precio_fecha", fin))], "precio de la acción × cantidad de acciones", ["La cantidad de acciones es la del último balance."] + extra, regla, f"{x.nombre} vale {plata(a.valor)} en la bolsa", medido=c)
    return _sin_balance(a, x)


# ------------------------------------------------------------------ valuación

def panel_valuacion(x: Activo) -> dict | None:
    """Todo junto, porque un número solo engaña."""
    k = x.cuentas()
    if not k:
        return None
    pares = x.comparables()
    pe, h = k.get("pe"), k.get("pe_historico")
    med = float(pd.Series([v for _, v in pares]).median()) if len(pares) >= 3 else None
    g1, g0, v1, v0 = (k.get(z) for z in ("ganancia", "ganancia_hace_un_ano", "ventas", "ventas_hace_un_ano"))
    crece = lambda b, a: pct((b / a - 1) * 100) if a and b is not None and a > 0 else "sin dato"  # noqa: E731
    filas = [["P/E de hoy", num(pe, 1) if pe else "no se calcula: pierde plata" if (k.get("ganancia_12m") or 0) < 0 else "sin dato"], ["Su P/E habitual", num(h, 1) if h else "sin dato"],
             ["P/E de otras de su sector", f"{num(med, 1)} (mediana de {', '.join(n for n, _ in pares)})" if med else "sin comparables suficientes"], ["Ganancias contra un año atrás", crece(g1, g0)], ["Ventas contra un año atrás", crece(v1, v0)],
             ["Margen neto", num(k["ganancia_12m"] / k["ventas_12m"] * 100, 1) + "%" if k.get("ganancia_12m") is not None and k.get("ventas_12m") else "sin dato"],
             ["Deuda y caja", f"{plata(k['deuda'], k.get('moneda', 'USD'))} y {plata(k['caja'], k.get('moneda', 'USD'))}" if k.get("deuda") is not None and k.get("caja") is not None else "sin dato"]]
    ojo = ["El P/E mira lo que ganó, no lo que va a ganar.", "Un P/E bajo puede ser porque el mercado espera que gane menos.", "Cada sector tiene un P/E distinto."]
    if k.get("aviso"):
        ojo.insert(0, f"La ganancia de este año no es normal ({k['aviso']}).")
    if k.get("moneda") == "ARS":
        ojo.insert(0, "El balance está en pesos: las subas incluyen la inflación.")
    if k.get("viejo"):
        ojo.insert(0, "Puede haber un balance más nuevo que todavía no tenemos.")
    return {"filas": filas, "ojo": ojo, "fecha": dia(k["cierre"]) if k.get("cierre") is not None else ""}


def valuacion(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    if a.medida in ("pe", "pe_historico"):
        k = x.cuentas()
        pe, h = k.get("pe"), k.get("pe_historico")
        if not pe:
            return _res(a, x, N, "Pierde plata: con pérdidas el P/E no existe, y eso no la hace ni cara ni barata." if (k.get("ganancia_12m") or 0) < 0 else "No tenemos su P/E.", valuacion=panel_valuacion(x))
        dt_ = [_dato(f"P/E de hoy: {num(pe, 1)}", k.get("precio_fecha"), x)]
        lim = ["Comparar con su propia historia no alcanza para decir que está barata o cara."] + ([f"La ganancia de este año no es normal: {k['aviso']}."] if k.get("aviso") else [])
        if a.medida == "pe":
            ok, regla = cumple(pe, a)
            e = V if ok else F
            return _res(a, x, _invertir(e) if a.negada else e, f"Su P/E es {num(pe, 1)}.", dt_, "valor de mercado ÷ ganancia de 12 meses", lim, regla, f"{x.nombre} tiene un P/E de {num(a.valor, 1).removesuffix(',0')}", valuacion=panel_valuacion(x), medido=round(pe, 2))
        if not h:
            return _res(a, x, N, "No tenemos su P/E de años anteriores.", dt_, valuacion=panel_valuacion(x))
        r = (pe / h - 1) * 100
        e = F if abs(r) < 2 else V if (r > 0) == (a.signo > 0) else F
        return _res(a, x, _invertir(e) if a.negada else e, f"Hoy cotiza con {'una prima' if r > 0 else 'un descuento'} de {num(abs(r), 1)}% contra su P/E habitual.", dt_ + [_dato(f"Su P/E habitual (mediana de los últimos años): {num(h, 1)}", k.get("precio_fecha"), x)],
                    f"{num(pe, 1)} ÷ {num(h, 1)} − 1 = {pct(r)}", lim, "más de 2% de diferencia", f"{x.nombre} cotiza con {'descuento' if a.signo < 0 else 'prima'} contra su P/E histórico", valuacion=panel_valuacion(x))
    p = panel_valuacion(x) if x.tiene_balances else None
    que = {"barata": "barata", "cara": "cara", "endeudada": "muy endeudada"}.get(a.medida, "")
    return _res(a, x, N, f"Que esté {que} es una interpretación, no un dato: depende de cuánto gane más adelante." + (" Abajo están los números para que lo pienses." if p else " No tiene balances para compararlos con el precio." if not x.tiene_balances else ""),
                [], "", [], "", f"{x.nombre} está {que}", valuacion=p)


# ------------------------------------------------------------------ comparaciones y macro

def comparacion(a: Afirmacion, x: Activo, y: Activo, hoy: dt.date) -> dict:
    mas = a.signo > 0
    if a.medida == "variacion":
        if not a.periodo:
            return _preguntar(a, x, "No dice en qué período se comparan. ¿Cuál es?", OPC_PERIODO)
        mon = a.moneda or "USD"
        if {x.moneda, y.moneda} == {"ARS"}:
            mon = "ARS"
        c, d = _cambio(x, mon, a.periodo, hoy, a.total), _cambio(y, mon, a.periodo, hoy, a.total)
        if c is None or d is None:
            return _res(a, x, N, "No tenemos los precios de los dos, en la misma moneda, para ese período.")
        dif = c[0] - d[0]
        cola = ""
        if a.aviso in ("cayo_mas", "cayo_menos") and c[0] > 0:
            e = F
            cola = f" {x.nombre} no cayó."
        elif a.valor is not None:
            ok, _ = cumple(dif * (1 if mas else -1), a)
            e = V if ok and (dif > 0) == mas else F
        else:
            e = V if abs(dif) >= .05 and (dif > 0) == mas else F
        regla = "puntos porcentuales de diferencia" + (f": {cumple(0, a)[1]}" if a.valor is not None else "")
        return _res(a, x, _invertir(e) if a.negada else e, f"{x.nombre} {pct(c[0])} y {y.nombre} {pct(d[0])} {nombre_periodo(a.periodo)}.{cola}", [_dato(f"{x.nombre}: {pct(c[0])}, del {dia(c[3])} al {dia(c[4])}", c[4], x, mon), _dato(f"{y.nombre}: {pct(d[0])}, del {dia(d[3])} al {dia(d[4])}", d[4], y, mon)],
                    f"{pct(c[0])} − ({pct(d[0])}) = {num(dif, 1)} puntos", ["Es lo que varió el precio, sin dividendos."] if not a.total else [], regla, f"{x.nombre} rindió {'más' if mas else 'menos'} que {y.nombre} {nombre_periodo(a.periodo)}", medido=round(dif, 2))
    if a.medida == "dividendo":
        rs = []
        for z in (x, y):
            r = dividendo(Afirmacion(a.dice, [z.ticker], "hecho", "dividendo_rinde", 1, 0.0, None, "%", ">"), z, hoy)
            rs.append(r.get("medido") if r["estado"] != N else None)
        if None in rs:
            return _res(a, x, N, "No tenemos los dividendos de los dos.")
        e = V if (rs[0] > rs[1]) == mas and rs[0] != rs[1] else F
        return _res(a, x, _invertir(e) if a.negada else e, f"{x.nombre} rinde {num(rs[0], 1)}% por año en dividendos y {y.nombre} {num(rs[1], 1)}%.", [_dato(f"{z.nombre}: {num(r, 1)}%", hoy, z) for z, r in zip((x, y), rs)], "", ["Comparamos el dividendo anual contra el precio, no el monto por acción."], "", f"{x.nombre} paga {'más' if mas else 'menos'} dividendos que {y.nombre}")
    clave, n1 = {"capitalizacion": ("capitalizacion", "vale en la bolsa"), "ventas_nivel": ("ventas_12m", "vendió en 12 meses"), "ganancia_nivel": ("ganancia_12m", "ganó en 12 meses")}.get(a.medida, ("", ""))
    k, q = x.cuentas(), y.cuentas()
    if not clave or k.get(clave) is None or q.get(clave) is None:
        return _res(a, x, N, "No tenemos ese dato de los dos para compararlos.")
    if clave != "capitalizacion" and k.get("moneda", "USD") != q.get("moneda", "USD"):
        return _res(a, x, N, "Sus balances están en monedas distintas: no se pueden comparar así.")
    e = V if (k[clave] > q[clave]) == mas else F
    corto = {"ventas_12m": "ventas", "ganancia_12m": "ganancia"}.get(clave)
    if corto and k.get(corto) is not None and q.get(corto) is not None:
        otro = V if (k[corto] > q[corto]) == mas else F
        if a.periodo in ("q", "3m") or "trimestr" in a.dice.lower():
            clave, e, n1 = corto, otro, n1.split(" en ")[0] + " en el último trimestre"
        elif otro != e and not a.periodo:
            v_ = n1.split(" en ")[0]
            return _res(a, x, A, f"No dice de qué período habla, y no da lo mismo. En 12 meses {x.nombre} {v_} {plata(k[clave], k.get('moneda', 'USD'))} y {y.nombre} {plata(q[clave], k.get('moneda', 'USD'))}. En el último trimestre, {plata(k[corto], k.get('moneda', 'USD'))} y {plata(q[corto], k.get('moneda', 'USD'))}. ¿Cuál querés revisar?",
                        opciones=[{"boton": "Últimos 12 meses", "agrega": "en los últimos 12 meses"}, {"boton": "Último trimestre", "agrega": "en el último trimestre"}])
    mon = "USD" if clave == "capitalizacion" else k.get("moneda", "USD")
    return _res(a, x, _invertir(e) if a.negada else e, f"{x.nombre} {n1} {plata(k[clave], mon)} y {y.nombre} {plata(q[clave], mon)}.", [_dato(f"{z.nombre}: {plata(w[clave], mon)}", w.get("precio_fecha" if clave == "capitalizacion" else "cierre"), z) for z, w in ((x, k), (y, q))], "", ["Comparamos el valor total de la empresa, no el precio de cada acción."] if clave == "capitalizacion" else [], "",
                f"{x.nombre} {'vale' if clave == 'capitalizacion' else 'vende' if 'ventas' in clave else 'gana'} {'más' if mas else 'menos'} que {y.nombre}")


def macro(a: Afirmacion, x: Activo, hoy: dt.date) -> dict:
    """Inflación, tasa y desempleo."""
    s = x.mensual()
    if len(s) < 14:
        return _res(a, x, N, "No conseguimos ese dato oficial ahora. Probá en unos minutos.")
    ar, eeuu = x.ticker == "INFLACION_AR", x.ticker == "INFLACION_EEUU"
    if eeuu:
        men = (s / s.shift(1) - 1).dropna() * 100
        anu = pd.Series({f: (s[f] / s[f - pd.DateOffset(years=1)] - 1) * 100 for f in s.index if f - pd.DateOffset(years=1) in s.index})
    elif ar:
        men, anu = s, pd.Series({s.index[i]: (math.prod(1 + v / 100 for v in s.iloc[i - 11:i + 1]) - 1) * 100 for i in range(11, len(s))})
    else:
        men = anu = s
    n = a.dice.lower()
    lab = lambda f: f"{MESES[f.month - 1]} de {f.year}" if x.ticker != "TASA_FED" else dia(f)  # noqa: E731
    es_anual = bool(re.search(r"\banual|interanual|12 meses|doce meses|por a[nñ]o|al a[nñ]o", n)) or a.periodo == "1a"
    es_mensual = bool(re.search(r"mensual|por mes|al mes", n)) or a.periodo[:2] == "m:" or a.periodo in ("1m", "mes")
    if a.signo and a.valor is None:                         # «la inflación bajó»
        serie = anu if (eeuu and not es_mensual) or es_anual else men
        if a.periodo and not (a.periodo == "1a" and re.search("interanual|anual", n)):      # «bajó este año»: contra cómo empezó el período
            t = tramo(serie, a.periodo, hoy)
            if t is None or t[0] == t[1]:
                return _res(a, x, N, "No tenemos ese dato oficial para todo el período.")
            serie = serie.loc[[t[0], t[1]]]
        elif x.ticker == "TASA_FED":
            serie = serie[serie.shift(1) != serie]
        if len(serie) < 2:
            return _res(a, x, N, "En lo que tenemos no hubo ningún cambio para comparar.")
        u, p = float(serie.iloc[-1]), float(serie.iloc[-2])
        e = V if abs(u - p) >= .05 and (u > p) == (a.signo > 0) else F
        return _res(a, x, _invertir(e) if a.negada else e, f"Pasó de {num(p, 1 if not x.ticker == 'TASA_FED' else 2)}% a {num(u, 1 if not x.ticker == 'TASA_FED' else 2)}%.", [_dato(f"{num(p)}% en {lab(serie.index[-2])}", serie.index[-2], x), _dato(f"{num(u)}% en {lab(serie.index[-1])}", serie.index[-1], x)], "",
                    ["Comparamos el dato de antes del período con el último publicado." if a.periodo else "Comparamos los dos últimos datos publicados."], "", f"{x.nombre}: {'subió' if a.signo > 0 else 'bajó'}")
    if a.valor is None:
        return _res(a, x, N, "Falta un número en el dato para poder compararlo.")
    a.unidad = "%"
    cand = []
    if a.periodo[:2] == "m:" or a.periodo[:2] == "y:":
        p = a.periodo[2:]
        for nom, se in (("mensual", men), ("en 12 meses", anu)):
            z = [f for f in se.index if (f"{f.year}-{f.month:02d}" == p if a.periodo[0] == "m" else f.year == int(p) and f.month == 12)]
            if z and not (a.periodo[0] == "y" and nom == "mensual"):
                cand.append((nom, z[0], float(se[z[0]])))
        if es_anual:
            cand = [c for c in cand if c[0] != "mensual"]
        elif a.periodo[0] == "m" and (ar or "mensual" in n):
            cand = [c for c in cand if c[0] == "mensual"]
        if not cand:
            return _res(a, x, N, "Ese dato todavía no se publicó o no lo tenemos.")
    elif x.ticker in ("TASA_FED", "DESEMPLEO_EEUU"):
        cand = [("", s.index[-1], float(s.iloc[-1]))]
    else:
        cand = [("en 12 meses", anu.index[-1], float(anu.iloc[-1]))] if es_anual else [("mensual", men.index[-1], float(men.iloc[-1]))] if es_mensual else [("mensual", men.index[-1], float(men.iloc[-1])), ("en 12 meses", anu.index[-1], float(anu.iloc[-1]))]
    if a.comparador in ("=", "~"):
        t = .1 if a.comparador == "=" else max(.3, .1 * a.valor)
        t = max(t, .02 * a.valor)
        js = [(abs(v - a.valor) <= t + 1e-9, nom, f, v) for nom, f, v in cand]
        regla = f"se acepta de {num(a.valor - t, 1)}% a {num(a.valor + t, 1)}%"
    else:
        js = [(cumple(v, a)[0], nom, f, v) for nom, f, v in cand]
        regla = cumple(0, a)[1]
    if x.ticker == "TASA_FED" and not js[0][0] and a.comparador == "=" and abs(js[0][3] - .25 - a.valor) < .01:
        return _res(a, x, V, f"Es el piso del rango: la tasa está entre {num(js[0][3] - .25)}% y {num(js[0][3])}%.", [_dato(f"Rango: {num(js[0][3] - .25)}% a {num(js[0][3])}%", js[0][2], x)], "", [], regla, f"La tasa de la Reserva Federal está en {num(a.valor)}%")
    if len(js) == 2 and js[0][0] != js[1][0]:
        return _res(a, x, A, f"No dice si es del mes o de 12 meses. Del mes: {num(js[0][3], 1)}%. En 12 meses: {num(js[1][3], 1)}%. ¿Cuál es?", opciones=[{"boton": "Del mes", "agrega": "mensual"}, {"boton": "En 12 meses", "agrega": "anual"}])
    ok, nom, f, v = js[0]
    e = V if ok else F
    dec = 2 if x.ticker == "TASA_FED" else 1
    return _res(a, x, _invertir(e) if a.negada else e, f"Fue {num(v, dec)}%{' ' + nom if nom else ''} ({lab(f)}).", [_dato(f"{num(v_, dec)}%{' ' + n_ if n_ else ''}, {lab(f_)}", f_, x) for _, n_, f_, v_ in js], "", [] if x.ticker != "TASA_FED" else ["Tomamos el techo del rango que fija la Reserva Federal."], regla, f"{x.nombre}: {num(a.valor, dec).removesuffix(',0')}%", medido=round(v, 2))


# ------------------------------------------------------------------ la puerta de entrada

def _cero_dudoso(a: Afirmacion) -> bool:
    """«Subió 0%», «bajó menos de 0%», «creció al menos 0%», «0% más que Tesla»: puede querer decir que quedó igual, que se movió algo o lo contrario. No se adivina.
    Sí se entienden: «más de 0%» (se movió para ese lado), «exactamente 0%» (quedó igual), «entre 0% y 10%» y «varió 0%», que no dice para qué lado."""
    if a.valor != 0 or a.valor2 is not None or a.clase not in ("hecho", "comparacion") or a.comparador in (">", "==", "entre", "><"):
        return False
    if a.comparador in ("<", "<=", ">=") or a.clase == "comparacion":
        return True
    n = re.sub(r"\b(?:rend|rind)\w+", "", norm(a.dice))
    return a.medida != "desde_maximo" and bool(RS.search(n) or RB.search(n))


def _preguntar_cero(a: Afirmacion, x: Activo | None) -> dict:
    n = x.nombre if x is not None else "Apple"
    if a.clase == "comparacion":
        return _res(a, x, A, "Con 0% no queda claro qué dice: puede ser que rindieron lo mismo o que uno le ganó al otro por poco. Escribilo sin el 0: por ejemplo, «" + n + " subió más que Tesla este año» o «" + n + " subió menos que Tesla este año».")
    if a.medida in ("variacion", "variacion_dinero", "dividendo_rinde", "dividendo_cambio") and "dividend" not in norm(a.dice):
        ej = f"«{n} no se movió este año», «{n} subió este año» o «{n} bajó este año»"
    else:
        ej = "«crecieron más de 0%», si aumentaron; «cayeron más de 0%», si bajaron; o «crecieron exactamente 0%», si quedaron igual"
    return _res(a, x, A, f"Con 0% no queda claro qué dice: puede ser que quedó igual o que se movió algo. ¿Cuál de las dos? Escribilo así: {ej}.")


def comprobar(a: Afirmacion, activo_de, hoy: dt.date) -> dict:
    """La cuenta, más una regla de prudencia: si hay una parte del mensaje que no supimos leer, se pide que lo aclare."""
    r = _comprobar(a, activo_de, hoy)
    if a.sin_leer and r["estado"] in (V, P, F):        # ni verdadero ni falso: con una parte sin entender, cualquiera de los dos sería adivinar
        r.update(estado=A, explica=f"No estamos seguros de entenderlo. {a.duda or 'Hay una parte que no pudimos leer.'} Escribilo en una frase corta, con un solo dato: por ejemplo, «{r['leimos'].get('activo') or 'Apple'} subió 10% este año».", datos=[], calculo="", regla="", valuacion=None)
    return r


def _comprobar(a: Afirmacion, activo_de, hoy: dt.date) -> dict:
    """`activo_de(ticker)` -> Activo. Nunca lanza: si algo falla, no es verificable y se dice."""
    x = None
    try:
        if a.clase == "pronostico":
            x = activo_de(a.activos[0]) if a.activos else None
            return _res(a, x, N, "Habla de lo que va a pasar. Eso no lo sabe nadie, aunque suene razonable.", afirma=f"Un pronóstico sobre {x.nombre}" if x else "Un pronóstico")
        if not a.activos:
            return _res(a, None, N, "No queda claro de qué activo habla.")
        x = activo_de(a.activos[0])
        if a.clase == "rumor":
            return _res(a, x, N, "Es un rumor. Con precios y balances no se puede comprobar: buscá si lo confirmó la empresa.", afirma=f"Un rumor sobre {x.nombre}")
        if _cero_dudoso(a) and not a.sin_leer:
            return _preguntar_cero(a, x)
        if a.medida == "opinion":
            return _res(a, x, N, "Es una opinión, no un dato: no hay un número que la confirme.", afirma=f"Una opinión sobre {x.nombre}")
        if a.medida in ("barata", "cara", "endeudada", "pe", "pe_historico"):
            return valuacion(a, x, hoy)
        if a.medida == "dato":
            return _res(a, x, A, f"No entendimos bien qué dice. Si habla del precio, las ventas, las ganancias o los dividendos, escribilo en una frase corta: por ejemplo, «{x.nombre} subió 10% este año». Si es una noticia de la empresa, no la podemos comprobar.")
        if not a.medida:
            return _res(a, x, N, "Con precios y balances no lo podemos comprobar. Mirá si alguna noticia seria lo cuenta.")
        if a.clase == "comparacion":
            if len(a.activos) < 2:
                return _res(a, x, N, "No queda claro contra qué se compara.")
            return comparacion(a, x, activo_de(a.activos[1]), hoy)
        if x.ticker in MACRO and x.ticker not in SERIES_MACRO:
            return macro(a, x, hoy)
        f = {"variacion": variacion, "variacion_dinero": variacion_dinero, "precio": precio, "maximo": extremo, "minimo": extremo, "desde_maximo": desde_maximo, "no_bajo_de": no_bajo_de, "quieta": quieta,
             "dividendo": dividendo, "dividendo_rinde": dividendo, "dividendo_cambio": dividendo}.get(a.medida, balance)
        return f(a, x, hoy)
    except Exception as e:  # noqa: BLE001
        print(f"[chequeo] {a.medida} {a.activos[:1]}: {type(e).__name__}: {str(e)[:120]}", flush=True)
        return _res(a, x, N, "No pudimos traer los datos para comprobarlo ahora. Probá en unos minutos.", falla=True)


def veredicto(estados: list) -> tuple[str, str]:
    """(veredicto, título). El título nunca dice más de lo que se comprobó."""
    hay = set(estados)
    firmes = hay & {V, P, F}
    if not firmes:
        return (A, "Falta un dato") if A in hay else (N, "No se puede verificar")
    v = V if firmes == {V} else F if firmes == {F} else P
    if hay - firmes:
        return v, {V: "Lo comprobable es verdadero", F: "Lo comprobable es falso", P: "Lo comprobable es parcialmente verdadero"}[v]
    return v, {V: "Verdadero", F: "Falso", P: "Parcialmente verdadero"}[v]
