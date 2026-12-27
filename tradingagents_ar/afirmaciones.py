"""De un mensaje a afirmaciones que se puedan comprobar: activo, medida, signo, magnitud, unidad, moneda, período y comparación.

Los números y los períodos SIEMPRE salen del texto con reglas fijas, nunca de la IA: si no, un «50%» se podía perder en el camino. La IA solo se
usa cuando las reglas no entienden una parte, para decir de qué tipo es (chequeo.py)."""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass, field, replace

# ---------------------------------------------------------------- texto y números


def norm(s: str) -> str:
    """Minúsculas y sin acentos, del MISMO largo que el original (así las posiciones coinciden)."""
    out = []
    for c in s:
        b = unicodedata.normalize("NFD", c.lower())[:1] or " "
        out.append(b if len(b) == 1 else " ")
    return "".join(out)


UNI = {"cero": 0, "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "quince": 15,
       "veinte": 20, "veinticinco": 25, "treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70, "ochenta": 80, "noventa": 90, "cien": 100, "ciento": 100,
       "doscientos": 200, "trescientos": 300, "quinientos": 500, "mil": 1000}
_PAL = "|".join(sorted(UNI, key=len, reverse=True))
_NUM = r"\d{1,3}(?:[.\u00a0 ]\d{3})+(?:,\d+)?|\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:[.,]\d+)?"
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
_MES = "|".join(MESES) + "|setiembre"


def numero(t: str) -> float | None:
    """1.234,5 · 1,234.5 · 2,5 · 2.5 · 1.500 (mil quinientos)."""
    t = t.strip().replace("\u00a0", " ").replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", t):
        t = t.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", t) and (t.count(",") > 1 or "." in t):
        t = t.replace(",", "")
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


@dataclass
class Afirmacion:
    dice: str                        # las palabras del mensaje
    activos: list = field(default_factory=list)
    clase: str = "ambigua"           # hecho, comparacion, opinion, pronostico, rumor, ambigua
    medida: str = ""                 # variacion, precio, maximo, minimo, dividendo, ventas, ganancia, margen, deuda, pe, capitalizacion, barata, cara, nivel, ...
    signo: int = 0                   # +1 sube / más, -1 baja / menos
    valor: float | None = None
    valor2: float | None = None      # «entre 10 y 20»
    unidad: str = ""                 # %, dinero, veces
    comparador: str = "="            # =, == (exactamente), ~ (aproximado), >, >=, <, <=, entre, >< (más de tanto y menos de tanto)
    moneda: str = ""                 # USD, ARS o vacío
    periodo: str = ""                # ver PERIODOS y periodo_de()
    negada: bool = False
    mucho: bool = False
    total: bool = False              # con dividendos incluidos
    condicional: bool = False        # «habría subido»
    ironia: bool = False
    historico: bool = False          # máximo histórico, no del año
    sin_leer: bool = False           # dice algo que no entendimos (otra cantidad, una condición, un «o»): no se contesta, se pregunta
    duda: str = ""                   # qué es lo que no se entendió
    medio: float | None = None       # la mitad del último decimal que se dijo: «27,15%» llega hasta 0,005
    por_anio: bool = False           # «10% por año durante 5 años»
    aviso: str = ""


# ---------------------------------------------------------------- tipo de afirmación

FUTURO = re.compile(
    r"\b(va[ns]? a (?!la|el|los|las|un)\w+[aei]r(?:se|le|la|lo)?\b|vas a|explota\b|explote|seguro que (?!subio|bajo|gano|cayo)|se (viene|dispara)\b|(?<!no )llega(ra)? a|la semana que viene|el (mes|ano) que viene|proxim[oa]s? (ano|mes|semana|dia)|manana|(?:de aca|de ahora|de hoy) (?:a|en) |"
    r"duplica(ra|r)?\b|triplica(ra|r)?\b|sube si o si|no (baja|cae) mas|para (el |fin de |fines de |marzo|junio)?(20(2[7-9]|3\d))|"
    r"(subi|baja|cae|vald|se|llega|vola|explota|crece|gana|perde|paga|rendi|quebra|supera|toca|alcanza)ra[n]?\b|en \d+ (anos|meses|dias) (va|vale|llega))", re.I)
RUMOR = re.compile(r"\b(se rumorea|rumor(es)?|se dice que|dicen (por ahi )?que|andan diciendo|me (dijeron|contaron|llego|soplaron)|escuche que|de buena fuente|dato de adentro|info(rmacion)? privilegiada|"
                   r"estaria[n]? (por|a punto)|la (van a|estarian por) comprar)", re.I)
OPINION = re.compile(r"\b(la mejor|el mejor|la peor|el peor|buen(a|isima)? (inversion|compra|empresa|momento)|gran (empresa|inversion|oportunidad)|conviene|recomiend|recomendable|segur[ao] para|es segur[ao]|solida|riesgos[ao]|una joya|"
                     r"imperdible|oportunidad|no tiene techo|tiene (?:techo|piso)|para mi\\b|pinchad[ao]|burbuja|me gusta|esta para|hay que (comprar|vender|entrar|salir)|vale la pena|sobrevalorad|subvaluad|infravalorad|subvalorad)", re.I)
IRONIA = re.compile(r"(si,? claro|ponele|y yo soy|mira vos|aja,|jaja|🙄|🤡|😂|😏|obvio que si|como no,)", re.I)
BARATA = re.compile(r"\b(regalad|barat|de oferta|ganga|tirad[ao]|subvaluad|infravalorad|subvalorad)", re.I)
CARA = re.compile(r"\b(car[ao]s?\b|carisim[ao]|inflad[ao]|sobrevaluad[ao]|sobrevalorad[ao])", re.I)
CONDICIONAL = re.compile(r"\b(habria[n]?|tendria[n]?|seria[n]?|estaria[n]?|podria[n]?)\b", re.I)

SUBE = (r"(?:sub(?:io|ieron|e|en|iendo|ido|ia|ieran?|a|ian)|trep(?:o|aron|a|ando)|vol(?:o|aron|ando)|vuela[n]?|gan(?:o|aron|a|an|ando)|avanz(?:o|aron|a|ando)|aument(?:o|aron|a|an|ando|ado)|crec(?:io|ieron|e|en|iendo|ido)|"
        r"rebot(?:o|aron|a)|se dispar(?:o|aron)|salt(?:o|aron)|acumula[n]? (?:una )?(?:suba|ganancia)|suba|alza|rend?i(?:o|eron|ndio)|rindio|rindieron|rinde[n]?|se aprecio|recupero|mejor(?:o|aron))")
BAJA = (r"(?:baj(?:o|aron|a|an|ando|ado|aba|aran?)|cay(?:o|eron|endo)|cae[n]?|caid[oa]|perd(?:io|ieron|iendo|ido)|pierde[n]?|retroced(?:io|ieron|e)|se desplom(?:o|aron)|desplome|se derrumb(?:o|aron)|se hund(?:io|ieron)|"
        r"abajo(?! de)|se desinfl(?:o|aron)|se desvalorizo|se deprecio|baja|resto|cedi(?:o|eron)|recort(?:o|aron))")
RS, RB = re.compile(rf"\b{SUBE}\b"), re.compile(rf"\b{BAJA}\b")
MUCHO = re.compile(r"\b(mucho|muchisimo|un monton|una locura|una barbaridad|fuerte|fuertemente|un disparate|se disparo|se desplomo|se derrumbo|se hundio|volo|vuela|bocha)\b")

APROX = r"(?:aproximadamente|aprox\.?|mas o menos|cerca de(?:l)?|alrededor de(?:l)?|casi|unos|unas|como un|en torno a(?:l)?|rondando|practicamente|un poco (?:mas|menos) de)"
EXACTO = r"(?:exactamente|exacto|exactos|justo|justito|clavados?|precisamente|ni mas ni menos(?: que| de)?|ni un punto mas ni un punto menos)"
MAS = r"(?:mas de(?:l)?|mas que|por encima de(?:l)?|supera(?:ndo)?(?: el| los)?|supero(?: el| los)?|arriba de(?:l)?|sobre los|mayor a)"
AL_MENOS = r"(?:al menos|por lo menos|como minimo|cuanto menos|no menos de(?:l)?)"
MENOS = r"(?:menos de(?:l)?|menos que|por debajo de(?:l)?|debajo de(?:l)?|no llega a|menor a|ni)"
HASTA = r"(?:como mucho|como maximo|cuanto mucho|a lo sumo|hasta un|no mas de(?:l)?)"
TOPE = r"(?:(?:un )?{} (?:de(?:l)? )?)(?:un |el )?"                    # «máximo 30%», «un mínimo de 30%»: solo pegado a un porcentaje, para no confundirlo con el precio máximo

# ---------------------------------------------------------------- períodos

PERIODOS = {"1d": "en el último día con mercado", "ayer": "en la rueda anterior", "1s": "en los últimos 7 días", "sem": "en lo que va de la semana", "1m": "en los últimos 30 días", "mes": "en lo que va del mes",
            "3m": "en los últimos 3 meses", "6m": "en los últimos 6 meses", "1a": "en los últimos 12 meses", "ytd": "en lo que va del año"}


def periodo_de(n: str, hoy: dt.date) -> tuple[str, tuple[int, int]] | None:
    """(período, posición en el texto). Formas: las de PERIODOS, 'd:45' (días corridos), 'a:3' (años), 'y:2025', 'm:2026-11', 'desde:2026-03-01', 'q' (último trimestre)."""
    def r(rx):
        return re.search(rx, n)
    m = r(rf"\bdesde (?:el )?(\d{{1,2}}) de ({_MES})(?: (?:de(?:l)? )?(20\d\d))?")
    if m:
        mes = _mes(m[2])
        a = int(m[3]) if m[3] else hoy.year if (mes, int(m[1])) <= (hoy.month, hoy.day) else hoy.year - 1
        try:
            return f"desde:{dt.date(a, mes, int(m[1])).isoformat()}", m.span()
        except ValueError:
            return None
    m = r(rf"\bdesde (?:principios de |comienzos de |inicios de )?({_MES})(?: (?:de(?:l)? )?(20\d\d))?")
    if m:
        mes = _mes(m[1])
        a = int(m[2]) if m[2] else hoy.year if mes <= hoy.month else hoy.year - 1
        return f"desde:{dt.date(a, mes, 1).isoformat()}", m.span()
    m = r(r"\bdesde (?:principios de |comienzos de |inicios de )?(?:el )?(20\d\d|19\d\d)\b")
    if m:
        return f"desde:{m[1]}-01-01", m.span()
    m = r(r"\b(?:desde )?(?:que )?(?:arranco|empezo|comenzo) el ano|\b(?:desde|a) (?:el |los )?(?:principio|comienzo|inicio)s? de(?:l| este)? ano|\bdesde que empezo el ano|\ben lo que va del? (?:ano|20\d\d)\b|\beste ano\b|\ben el ano\b|\ben lo que va de 20\d\d")
    if m:
        return "ytd", m.span()
    m = r(rf"\b(?:en|durante|de)(?: el mes de)? ({_MES})(?: (?:de(?:l)? )?(20\d\d))?\b")
    if m:
        mes = _mes(m[1])
        a = int(m[2]) if m[2] else hoy.year if mes <= hoy.month else hoy.year - 1
        return f"m:{a}-{mes:02d}", m.span()
    m = r(r"\b(?:en|durante|cerro|termino)(?: el)?(?: ano)? (20\d\d)\b")
    if m:
        return ("ytd" if int(m[1]) == hoy.year else f"y:{m[1]}"), m.span()
    m = r(r"\bel ano pasado\b")
    if m:
        return f"y:{hoy.year - 1}", m.span()
    m = r(r"\bel mes pasado\b")
    if m:
        p = hoy.replace(day=1) - dt.timedelta(days=1)
        return f"m:{p.year}-{p.month:02d}", m.span()
    m = r(rf"\b(?:en |durante |hace )?(?:los |las )?(?:ultim[oa]s? |pasad[oa]s? )?(\d+|{_PAL}) (dia|semana|mes|ano|trimestre|rueda)(?:s|es)?\b(?! que viene)")
    if m and (re.match(r"\b(en|durante|hace|los|las|ultim)", m[0]) or r(r"ultim[oa]s? (?:\d+|\w+) (dia|semana|mes|ano)")):
        k = int(m[1]) if m[1].isdigit() else UNI.get(m[1], 0)
        u = m[2]
        if k and u == "ano":
            return ("1a" if k == 1 else f"a:{k}"), m.span()
        if k and u == "mes":
            return ({1: "1m", 3: "3m", 6: "6m", 12: "1a"}.get(k) or f"d:{round(k * 30.44)}"), m.span()
        if k and u == "semana":
            return ("1s" if k == 1 else f"d:{k * 7}"), m.span()
        if k and u in ("dia", "rueda"):
            return ("1d" if k == 1 else f"d:{k}"), m.span()
        if k and u == "trimestre":
            return ("q" if k == 1 else f"d:{k * 91}"), m.span()
    for k, rx in (("ayer", r"\bayer\b"), ("1d", r"\bhoy\b|\ben el dia\b|\ben un dia\b|\bultimo dia\b|\bultima (?:rueda|jornada|sesion)\b"), ("sem", r"\besta semana\b"), ("1s", r"\b(?:ultima|una|la) semana\b|\bsemanal(?:mente)?\b"),
                  ("mes", r"\beste mes\b"), ("1m", r"\b(?:ultimo|un|el) mes\b"), ("q", r"\b(?:este|ultimo|el) trimestre\b|\btrimestral\b"), ("6m", r"\b(?:ultimo|un|este) semestre\b"),
                  ("1a", r"\b(?:ultimo|un) ano\b|\bcontra (?:hace )?un ano\b|\binteranual\b|\banual(?:es)?\b|\bdoce meses\b|\bhace un ano\b|\b(?:por|al|cada) ano\b")):
        m = r(rx)
        if m:
            return k, m.span()
    return None


def _mes(t: str) -> int:
    return 9 if t == "setiembre" else MESES.index(t) + 1


# ---------------------------------------------------------------- cantidades

def medio(t: str, piso: int = 1) -> float:
    """La mitad del último decimal que se escribió: «27,15» es 0,005. Un entero se toma con `piso` decimales: 27,2% no es «exactamente 27%»."""
    m = re.search(r"[.,](\d+)$", t.strip())
    d = len(m[1]) if m and not re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", t.strip()) else 0
    return .5 * 10 ** -max(d, piso)


def _cantidades(n: str, fuera: tuple | None) -> list[dict]:
    """Porcentajes y montos del texto, con su calificador («casi», «más de»). `fuera`: el tramo del período, que también tiene números."""
    out = []
    pal = rf"(?:{_PAL})(?: y (?:{_PAL}))?"
    for m in re.finditer(rf"(?:entre (?:un |el )?({_NUM}) ?%? y (?:un |el )?)?({_NUM}|\b{pal}) ?(%|por ciento|puntos porcentuales)", n):
        if fuera and m.start() < fuera[1] and m.end() > fuera[0]:
            continue
        v = numero(m[2]) if m[2][0].isdigit() else sum(UNI[x] for x in m[2].split(" y "))
        out.append({"medio": medio(m[2]), "valor": numero(m[1]) if m[1] else v, "valor2": v if m[1] else None, "unidad": "%", "moneda": "", "ini": m.start(), "fin": m.end(), "signo": -1 if n[max(0, m.start() - 1):m.start()] == "-" else 0})
    esc = r"(mil millones|miles de millones|billones|billon|trillones|trillon|millones|millon|mil|bn|b|m|k)?"
    for m in re.finditer(rf"(us\$|u\$s|u\$d|usd|\$|ar\$|€)? ?({_NUM}) ?{esc}\b ?(?:de )?(dolares|usd|us\$|pesos|ars|verdes|euros)?(?! ?%| ?por ciento)", n):
        if any(m.start(2) < x["fin"] and m.end(2) > x["ini"] for x in out) or (fuera and m.start(2) < fuera[1] and m.end(2) > fuera[0]):
            continue
        if n[m.end(2):m.end(2) + 2].strip().startswith("%"):
            continue
        v = numero(m[2])
        if v is None or (not m[1] and not m[3] and not m[4] and re.fullmatch(r"(19|20)\d\d", m[2])):       # un año suelto
            continue
        k = {"mil millones": 1e9, "miles de millones": 1e9, "bn": 1e9, "b": 1e9, "billones": 1e12, "billon": 1e12, "trillones": 1e18, "trillon": 1e18, "millones": 1e6, "millon": 1e6, "m": 1e6, "mil": 1e3, "k": 1e3}.get(m[3] or "", 1)
        mon = "ARS" if (m[4] in ("pesos", "ars") or m[1] == "ar$") else "USD" if (m[1] in ("us$", "u$s", "u$d", "usd") or m[4] in ("dolares", "usd", "us$", "verdes")) else "EUR" if (m[1] == "€" or m[4] == "euros") else "?" if m[1] == "$" else ""
        out.append({"medio": medio(m[2], 1 if k > 1 else 2) * k, "valor": v * k, "valor2": None, "unidad": "dinero" if (mon or k > 1) else "numero", "moneda": mon, "ini": m.start(), "fin": m.end(), "signo": 0, "escala": m[3] or ""})
    for x in out:
        antes = n[max(0, x["ini"] - 34):x["ini"]]
        x["comparador"] = "entre" if x["valor2"] is not None else next((c for c, rx in (("==", EXACTO), (">=", AL_MENOS), ("<=", HASTA), (">", MAS), ("<", MENOS), ("~", APROX)) if re.search(rx + r",?(?: un| el| los| las| al)?\s*$", antes)), "=")
        despues = n[x["fin"]:]
        if x["unidad"] == "%" and x["comparador"] == "=" and re.search(TOPE.format("maximo") + "$", antes):
            x["comparador"] = "<="
        elif x["unidad"] == "%" and x["comparador"] == "=" and re.search(TOPE.format("minimo") + "$", antes):
            x["comparador"] = ">="
        elif x["comparador"] == "=" and re.match(rf",?\s*(?:o menos|{HASTA}|(?:de )?maximo)\b", despues):
            x["comparador"] = "<="
        elif x["comparador"] == "=" and re.match(rf",?\s*(?:o mas|y pico|largos?|{AL_MENOS}|(?:de )?minimo)\b", despues):
            x["comparador"] = ">="
        elif x["comparador"] == "=" and re.match(rf"\s*(?:de forma )?{EXACTO}\b", n[x["fin"]:]):
            x["comparador"] = "=="
        elif x["comparador"] == "=" and re.match(r"\s*(?:aprox|mas o menos|masomenos|y monedas)", n[x["fin"]:]):
            x["comparador"] = "~"
        elif re.search(r"un poco (?:mas|menos) de(?: un| el)?\s*$", antes):
            x["comparador"] = "~"
    return sorted(out, key=lambda x: x["ini"])


# ---------------------------------------------------------------- partir el mensaje

_PREDICADO = re.compile(
    rf"\b(?:{SUBE}|{BAJA}|vale[n]?|cotiza[n]?|cuesta|esta[n]?|paga[n]?|pago|vend\w+|factur\w+|gan\w+|pierde[n]?|perdio|tiene[n]?|debe[n]?|es|son|fue|va[n]?|duplic\w+|triplic\w+|rind\w+|supero|supera|le gano|toco|marco|"
    r"regalad\w+|barat\w+|carisim\w+|car[ao]s?|quebr\w+|cerro|llego|explot\w+|conviene|sera|habria|ech\w+|despid\w+|compr\w+|anunci\w+|lanz\w+|hizo|quier\w+|mejor\w*|repart\w+|distribuy\w+|capitaliz\w+|margen|endeudad\w+|recort\w+|\w+(?:ra|ran))\b")


def partir(texto: str) -> list[tuple[int, int]]:
    """Tramos del mensaje con una idea cada uno. No corta en la coma de «2,5%» ni en el punto de «1.500»."""
    n = norm(texto)
    cortes = [0]
    for m in re.finditer(r"(?<!\d)[.,;:!?]+(?=\s|$)|(?<=\d)[.,;:!?]+(?=\s|$)|\n+|\s+(?:y|e|pero|aunque|mientras que|ademas|porque|asi que|sino que|sino)\s+(?:que\s+)?|\s+(?=ni (?:\w+ )?(?:sub|baj|cay|gan|perd|pag|trep|vend|factur|cotiz|val))|(?<!\blo)(?<!\bmas)(?<!\bmenos)(?<!\bmejor)(?<!\bpeor)(?<!\btiene)\s+que\s+", n):
        cortes += [m.start(), m.end()]
    cortes.append(len(texto))
    tramos = [(cortes[i], cortes[i + 1]) for i in range(0, len(cortes) - 1, 2) if texto[cortes[i]:cortes[i + 1]].strip(" .,;:!?\n")]
    out: list = []
    for a, b in tramos:
        # sin verbo propio no es una idea aparte: «Apple y Microsoft subieron», «subió, en un mes, 10%». Salvo que traiga su propio número y
        # la anterior ya tenga el suyo: «Apple subió 30% y Tesla 10%», «subió 30% este año y 10% en el mes»
        if out and re.search(r"\d ?(?:%|por ciento)", n[a:b]) and re.search(r"\d ?(?:%|por ciento)", n[out[-1][0]:out[-1][1]]) and not re.search(r"\bentre [^,;]{1,14}$", n[out[-1][0]:out[-1][1]]) and not re.match(rf"\s*(?:{MENOS}|{MAS}|{HASTA}|{AL_MENOS})", n[a:b]):
            out.append((a, b))
        elif out and not _PREDICADO.search(n[a:b]) and not re.search(rf"\b{SUBE}|{BAJA}\b", n[a:b]):
            out[-1] = (out[-1][0], b)
        elif out and not _PREDICADO.search(n[out[-1][0]:out[-1][1]]):
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


_PREFACIO = re.compile(r"^\W*(?:(?:mi|un|una|el|la|tu)\s+(?:\w+\s+){1,3}(?:me\s+)?|me\s+|en \w+(?: \w+)?\s+|segun \w+(?: \w+)?,?\s+)?(?:dice[n]?|dijo|dijeron|contaron|conto|paso|pasaron|jura|asegura|asegur[oa]|leyo|vio|lei|vi|escuche|afirma|comento|tiro)\s+(?:un dato:?\s*)?(?:de\s+)?que\s+")


def sin_prefacio(t: str) -> str:
    """Saca «mi cuñado Juan dice que»: no es parte del dato y puede nombrar a alguien."""
    m = _PREFACIO.search(norm(t))
    return t[m.end():] if m else t


# ---------------------------------------------------------------- una idea -> una afirmación

CANTIDAD = re.compile(rf"\d|\b(?:duplic|triplic|cuadruplic|quintuplic|multiplic)\w+|\b(?:mitad|cuarto|tercio|quinto|decimo|doble|triple|veces)\b|\b(?:{_PAL}) (?:por ciento|veces|puntos)")


MENOR = re.compile(r"\b(?:menos|menor(?:es)?|peor(?:es)?)\b(?! de \d)")


def _multiplo(n: str) -> float | None:
    """Cambio en % que dicen las palabras. «Vale la mitad» y «perdió la mitad» son -50."""
    if re.search(r"\bduplic(?:o|aron|ado|ada)\b|\bal doble\b", n):
        return 100.0
    if re.search(r"\btriplic(?:o|aron|ado|ada)\b|\bal triple\b", n):
        return 200.0
    if re.search(r"\bcuadruplic(?:o|aron|ado)\b", n):
        return 300.0
    m = re.search(rf"\b(?:crecio|subio|aumento|creciendo|trepo) (\d+|{_PAL}) veces\b", n)
    if m:                                       # «creció tres veces»: se lee como que se hizo tres veces lo que era
        k = float(m[1]) if m[1].isdigit() else float(UNI[m[1]])
        if k > 1:
            return (k - 1) * 100
    m = re.search(r"\bmultiplic\w+ por (\d+)", n)
    if m:
        return (float(m[1]) - 1) * 100
    abajo = RB.search(n)
    for rx, v in ((r"\ba la mitad\b|\bla mitad de (?:su|lo)\b", 50.0), (r"\btres cuartos\b", 75.0), (r"\bdos tercios\b", 66.7), (r"\bun tercio\b", 33.3), (r"\bun cuarto\b", 25.0), (r"\bun quinto\b", 20.0), (r"\bun decimo\b", 10.0)):
        if re.search(rx, n):
            return -v if abajo or v == 50.0 else v if RS.search(n) else None
    return None


# «no es cierto que…» niega todo lo que sigue, no solo el verbo
NEGADOR = re.compile(r"^\W*(?:(?:pero|y|bueno|che|mira|para mi|en realidad),? )*(?P<no>no )?(?:es |seria |era )?(?P<que>(?<=no es )(?=que )|cierto|verdad|correcto|asi|mentira|falso|mentiras|un mito|un invento|un verso|verso|cuento|puro cuento|una mentira|una falsedad)(?: eso)?(?: de)? ?que (?:es (?:cierto|verdad) que )?")


def quitar_negador(texto: str) -> tuple[str, bool]:
    """(lo que sigue, si lo que sigue está negado). «No es mentira que» afirma."""
    m = NEGADOR.search(norm(texto))
    if not m:
        return texto, False
    positivo = m["que"] in ("", "cierto", "verdad", "correcto", "asi")
    return texto[m.end():], positivo == bool(m["no"])


# lo que cambia el sentido y no sabemos calcular: se pregunta en vez de adivinar
DUDAS = ((re.compile(r"\brespectivamente\b"), "Decís varios números para varios activos."), (re.compile(r"\b(?:excepto|salvo|a menos que|a no ser que)\b"), "Hay una excepción en la frase."),
         (re.compile(r"\d ?(?:%|por ciento)? o (?:del? |un |el )?\d|\b(?:subio|bajo|cayo|gano|perdio) o (?:subio|bajo|cayo|gano|perdio)\b"), "La frase da dos opciones con «o»."), (re.compile(r"^\W*o \w+.* o (?:yo |no |es |estoy )"), "La frase da dos opciones con «o»."),
         (re.compile(r"^\W*si (?!claro|senor|,|compra|hubiera|hubiese|inverti|pon|tenia|ibas|ganabas)\w+ \w+"), "Es una condición («si pasa tal cosa…»)."),
         (re.compile(r"\b(?:nadie|dudo|no creo|no estoy segur[oa]|no se si)\b"), "No queda claro si lo afirmás o lo negás."),
         (re.compile(r"\bhasta (?:un |el )?\d"), "«Hasta» puede ser un tope o lo que subió."),
         (re.compile(r"\bpuntos? porcentual\w*|\bveces mas que\b"), ""))


def _negada(n: str) -> bool:
    n = re.sub(EXACTO, " ", n)                 # «ni más ni menos que 30%» no niega
    n = re.sub(r"\bni ((?:\w+ ){1,3})ni (?=\w)", r"ni \1 y ", n)      # «ni Apple ni Microsoft bajaron»: una sola negación
    n = re.sub(r"\bno (?:solo|solamente|obstante|se si)\b|\bni (?=(?:un |el |siquiera )*\d)", " ", n)
    n = re.sub(r"\b(?:no|ni) (?=(?:menos|mas) de)", " ", n)
    veces = len(re.findall(r"\bdej(?:o|aron|a) de\b|\b(?:no|jamas|tampoco|nunca)\b|^\W*ni\b|\bni (?=\w+ (?:ni\b|sub|baj|cay|gan|perd))", n))
    return veces > 0 if re.search(r"\bno \w+(?: \w+){0,2} (?:nunca|jamas|tampoco)\b", n) else veces % 2 == 1      # «no subió nunca» es una sola negación


def leer(tramo: str, activos: list, hoy: dt.date) -> Afirmacion:
    """`activos`: [(ticker, posición en el tramo)] de lo que nombra. Devuelve lo que se entendió; medida vacía si nada."""
    n = re.sub(r"(s&p ?|sp|nasdaq |russell |cac )(\d{2,4})\b", lambda m: m[1] + "x" * len(m[2]), norm(tramo))
    n = re.sub(r"\bmedio (?=billon|millon)", "0,5 ", re.sub(r"\bun (?=billon|millon)", "1 ", n))
    if "no llega a" in n:                       # quiere decir «menos de», no es una negación
        n_neg = n.replace("no llega a", "")
    else:
        n_neg = n      # el 500 de «S&P 500» no es una cantidad
    a = Afirmacion(dice=" ".join(tramo.split()).strip(" .,;:!?"), activos=[t for t, _ in activos])
    a.negada, a.condicional, a.mucho = _negada(n_neg), bool(CONDICIONAL.search(n)), bool(MUCHO.search(n))
    a.total = bool(re.search(r"dividendos (?:incluidos|reinvertidos)|(?:con|contando|sumando|incluyendo)(?: los)? dividendos|retorno total|rendimiento total|rentabilidad total", n))
    if re.search(r"\ben (?:pesos|ars)\b|\bpesos\b", n):
        a.moneda = "ARS"
    elif re.search(r"\ben (?:dolares|usd|dolar)\b|\bdolares\b|us\$|u\$s|\busd\b", n):
        a.moneda = "USD"
    pe = periodo_de(n, hoy)
    if pe:
        a.periodo = pe[0]
        a.por_anio = pe[0][:2] in ("a:", "y:", "de") and bool(re.search(r"(?:por|al|cada) ano|anual", n))
    q = _cantidades(n, pe[1] if pe else None)
    pcs = [x for x in q if x["unidad"] == "%"]
    if len(pcs) == 2 and {x["comparador"] for x in pcs} <= {">", ">=", "<", "<="} and pcs[0]["comparador"][0] != pcs[1]["comparador"][0]:      # «más de 20% pero menos de 40%»: las dos juntas
        pcs.sort(key=lambda x: x["comparador"][0] == "<")
        una = {**pcs[0], "valor2": pcs[1]["valor"], "comparador": "><"}
        q = [una] + [x for x in q if x["unidad"] != "%"]
    elif len(pcs) > 1:
        a.sin_leer, a.duda = True, "Hay más de un porcentaje y no sabemos cuál va con qué."
    for rx, por in DUDAS:
        if rx.search(n) and por:
            a.sin_leer, a.duda = True, por
    if re.search(r"\bno \w+ ni (?:un |el |siquiera )*\d", n):           # «no subió ni 10%» niega que haya subido 10% o más: también es cierto si bajó
        a.negada = True
        for x in q:
            x["comparador"] = ">=" if x["comparador"] == "<" else x["comparador"]
    pc = next((x for x in q if x["unidad"] == "%"), None)
    din = next((x for x in q if x["unidad"] == "dinero"), None)
    num = next((x for x in q if x["unidad"] == "numero"), None)

    def poner(x):
        a.valor, a.valor2, a.unidad, a.comparador = x["valor"], x["valor2"], x["unidad"], x["comparador"]
        a.medio = x.get("medio")
        if x["moneda"] in ("USD", "ARS", "EUR"):
            a.moneda = x["moneda"]
        if x["signo"]:
            a.signo = x["signo"]
        if x.get("escala") in ("trillones", "trillon", "billones", "billon", "bn", "b"):
            a.aviso = "escala"

    def hecho(medida, signo=None):
        a.clase, a.medida = "hecho", medida
        if signo is not None and not (a.signo and a.valor is not None and a.unidad == "%"):
            a.signo = signo
        return a

    sube, baja = RS.search(n), RB.search(n)
    if FUTURO.search(n) and not re.search(r"\b(ya|se) (?:duplico|triplico)\b", n):
        a.clase, a.medida = "pronostico", "futuro"
        return a
    direccion = 1 if sube and (not baja or sube.start() < baja.start()) else -1 if baja else 0

    # -- comparación entre dos cosas
    cmp_ = re.search(r"\b(mas|menos|mejor|peor) (?:plata |ventas )?(?:caro |cara |barat[oa] )?(?:que|de lo que)\b|\ble (?:gano|gana|saco|saca)(?: ventaja)? a|\bsupero a|\bsupera a|\ble gano al|\bpor (encima|debajo) de(?:l)?\b", n)
    if cmp_ and len(a.activos) >= 2:
        a.clase = "comparacion"
        menos = bool(re.search(r"\b(menos|peor|debajo)\b", cmp_[0]))
        if re.search(r"\b(barat|car[ao]\b|caro\b)", n):
            a.clase, a.medida, a.signo = "opinion", "barata" if BARATA.search(n) else "cara", 1
            return a
        if re.search(r"\b(vale[n]?|capitaliz|tamano|grande)", n) and not (sube or baja):
            a.medida = "capitalizacion"
        elif re.search(r"\b(vend\w+|factur\w+|ventas|ingresos)\b", n):
            a.medida = "ventas_nivel"
        elif re.search(r"\bgan\w+ (?:mas|menos) (?:plata|dinero)|\bganancias?\b|\bgan(?:o|a|aron) (?:mas|menos) que\b.*\btrimestre", n):      # en un trimestre se gana plata: la bolsa se mide en meses
            a.medida = "ganancia_nivel"
        elif re.search(r"\bpaga[n]?\b.*dividendo|dividendo", n):
            a.medida = "dividendo"
        else:
            a.medida = "variacion"
        a.signo = -1 if menos else 1
        if a.medida == "variacion" and direccion < 0 and not menos:       # «cayó más que Tesla»
            a.signo, a.aviso = -1, "cayo_mas"
        elif a.medida == "variacion" and direccion < 0 and menos:
            a.signo, a.aviso = 1, "cayo_menos"
        if pc:
            poner(pc)
            a.signo = -1 if menos else 1
        return a

    # -- «duplicó», «a la mitad», «un cuarto»: cantidades en palabras, para el precio, las ventas o las ganancias
    mult = _multiplo(n)
    if mult and not pc and not din:
        pc = {"valor": abs(mult), "valor2": None, "unidad": "%", "moneda": "", "signo": 0, "comparador": "~"}
        direccion = direccion or (1 if mult > 0 else -1)

    # -- balances y valuación
    if re.search(r"\bp ?/ ?e\b|\bper\b|\bprecio (?:sobre|/|dividido) (?:la )?ganancias?", n):
        if re.search(r"histor|promedio|habitual|de siempre|sus ultimos anos", n):
            return hecho("pe_historico", -1 if re.search(r"menor|bajo|debajo|descuento|inferior|menos|barat", n) else 1)
        x = num or din
        if x:
            poner(x)
            a.unidad, a.moneda = "veces", ""
            return hecho("pe")
    if re.search(r"(?:descuento|prima) (?:contra|respecto|frente|vs)[\w ]*(?:histor|promedio)", n):
        return hecho("pe_historico", -1 if "descuento" in n else 1)
    if "dividendo" in n and not a.total:
        if pc:
            poner(pc)
            return hecho("dividendo_rinde", 1)
        m = re.search(r"\b(subio|aumento|recorto|bajo|suspendio|corto|elimino)\b", n)
        if m:
            return hecho("dividendo_cambio", 1 if m[1] in ("subio", "aumento") else -1)
        return hecho("dividendo", 1)
    if re.search(r"\bmargen(?:es)?\b", n):
        if pc:
            poner(pc)
        return hecho("margen", direccion or 1)
    if re.search(r"\b(ventas?|ingresos|facturacion|facturo|factura|factur\w+)\b|\bvend\w+ (?:cada vez |mucho |bastante )?(?:mas|menos)\b|\bvendio\b", n) and not re.search(r"en venta|punto de venta", n):
        s = -1 if (baja or MENOR.search(n)) else 1
        if pc:
            poner(pc)
            return hecho("ventas", s)
        if din:
            poner(din)
            return hecho("ventas_nivel", 1)
        return hecho("ventas", s)
    if re.search(r"\b(pierde[n]?|perdio|perdiendo|perdieron) (?:mucha |un monton de |muchisima )?(?:plata|dinero)|\bda(?:n)? perdidas?|\ben rojo\b|\btuvo perdidas?|\bperdidas\b", n):
        if din:
            poner(din)
            return hecho("ganancia_nivel", -1)
        return hecho("ganancia", -1)
    if re.search(r"\b(gan\w+) (?:mucha |un monton de |muchisima |(?:cada vez |mucho |bastante )?(?:mas |menos ))?(?:plata|dinero)|\bgan(?:o|a|aron) (?:mas|menos) (?:plata )?que hace un ano|\bda(?:n)? ganancias?|\bes rentable\b|\btuvo ganancias?|\b(?:ganancias?|utilidades|beneficios?|resultado neto)\b", n) or (din and re.search(r"\bgan(?:o|a|aron)\b", n)):
        if pc:
            poner(pc)
            return hecho("ganancia_crece", direccion or 1)
        if din:
            poner(din)
            return hecho("ganancia_nivel", 1)
        if re.search(r"\bgan\w+ (?:cada vez |mucho |bastante )?(?:mas|menos) (?:plata|dinero|que hace un ano)|\b(?:ganancias?|utilidades|beneficios) .*\b(?:mayor|menor|mas|menos)", n):      # «gana cada vez menos plata» habla del cambio, no de si gana o pierde
            return hecho("ganancia_crece", -1 if MENOR.search(n) else 1)
        if re.search(r"ganancias?|utilidades|beneficios", n) and direccion and not re.search(r"\bda(?:n)? ganancia|tuvo ganancia", n):
            return hecho("ganancia_crece", direccion)
        return hecho("ganancia", 1)
    if re.search(r"\bdeudas?\b|endeudad", n):
        if re.search(r"mas caja que deuda|mas deuda que caja|caja neta", n):
            return hecho("deuda_neta", 1 if "mas deuda que caja" in n else -1)
        if din:
            poner(din)
            return hecho("deuda_nivel", 1)
        if re.search(r"\b(sin|no tiene|cero|nada de) (?:nada de )?deudas?", n):
            a.negada = True
            return hecho("deuda", 1)
        if re.search(r"muy endeudad|mucha deuda|hasta (?:las|el) (?:manos|cuello)|sobreendeudad|poca deuda", n):
            a.clase, a.medida = "opinion", "endeudada"
            return a
        return hecho("deuda", 1)
    if re.search(r"\bcapitaliz\w+|valor de mercado|valor en bolsa|\bvale en bolsa\b|market cap", n) or (din and re.search(r"\b(vale[n]?|valen)\b", n) and din["valor"] >= 1e8):
        if din:
            poner(din)
        return hecho("capitalizacion", 1)

    # -- precio
    if re.search(r"\bcasi (?:sube|baja|cae|se duplica|llega|gana|pierde)\b", n):       # «casi cae 10%»: dice que NO pasó, y qué tan cerca es casi no se puede medir
        return a
    if pc and re.search(r"(?:de)?bajo (?:de )?(?:su |del )?(?:precio )?maximo|(?:desde|contra|respecto (?:a|de)) (?:su |el )?maximo", n):
        poner(pc)
        a.historico = "histor" in n
        return hecho("desde_maximo", -1)
    if din and re.search(r"\b(?:no|nunca|jamas) (?:ha )?(?:baj|perfor|perd)\w+ (?:de |los |por debajo de )", n):
        poner(din)
        a.negada = False
        return hecho("no_bajo_de", 0)
    alto = re.search(r"\b(maximos?|precio mas alto|record)\b|\b(?:toco|en su) (?:techo|pico)", n)
    if (alto or re.search(r"\b(minimos?|precio mas bajo)\b|\b(?:toco|en su) piso", n)) and not re.search(rf"como minimo|como maximo|(?:de )?(?:minimo|maximo) (?:de(?:l)? )?(?:un |el )?{_NUM} ?(?:%|por ciento)|(?:%|por ciento),? (?:de )?(?:minimo|maximo)\b", n):
        a.historico = bool(re.search(r"histor|de todos los tiempos|record|jamas|nunca (?:antes|valio)", n))
        return hecho("maximo" if alto else "minimo", 1)
    if mult and not din:
        poner(pc)
        return hecho("variacion", 1 if mult > 0 else -1)
    niv = re.search(r"\b(vale[n]?|cotiza[n]? (?:a|en)|cuesta[n]?|cerro (?:a|en)|toco los|llego a(?: valer)?|supero|supera[n]?|paso los|pasa los|rompio los|perforo los|no llega a|precio (?:es )?de|esta[n]? (?:a|en|cerca de|arriba de|por encima de|por debajo de|debajo de))\b", n)
    if niv and din:                              # «valía 124 mil y ahora está en 49.500»: el número que va con el verbo en presente
        din = next((q_ for q_ in q if q_["unidad"] == "dinero" and q_["fin"] > niv.start()), din)
    x = din or (num if niv else None)
    if x and niv and not (pc and (sube or baja)):
        poner(x)
        a.unidad = "dinero"
        return hecho("precio", 0)
    if direccion:
        if pc:
            poner(pc)
        elif din and re.search(r"\b(subio|bajo|cayo|perdio|gano)\b", n):
            poner(din)
            return hecho("variacion_dinero", direccion)
        return hecho("variacion", direccion)
    if re.search(r"\b(no se movio|quedo igual|estable|sin cambios|planchad[oa]|lateral)\b", n):
        a.negada = False
        return hecho("quieta", 0)
    if CARA.search(n) or BARATA.search(n):
        a.clase, a.medida, a.signo = "opinion", "barata" if BARATA.search(n) else "cara", 1
        return a
    if pc and a.activos:            # «Apple +5% hoy»
        poner(pc)
        return hecho("variacion", a.signo or 1)
    if RUMOR.search(n):
        a.clase, a.medida = "rumor", "rumor"
        return a
    if OPINION.search(n):
        a.clase, a.medida = "opinion", "opinion"
        return a
    return a


def extraer(texto: str, activos_de, hoy: dt.date) -> list[Afirmacion]:
    """Todas las afirmaciones del mensaje. `activos_de(tramo)` -> [(ticker, posición)]. Un tramo sin activo hereda el anterior."""
    texto = entero = sin_prefacio(texto)
    texto, niega = quitar_negador(texto)
    if not niega and re.search(r"(?:[,.;:]\s*(?:pero )?(?:eso )?|\s+(?:pero )?eso )(?:es (?:mentira|falso)|no es (?:cierto|verdad|asi)|mentira|falso)\W*$", norm(texto)):      # «Apple subió 30%, mentira»
        m = re.search(r"(?:[,.;:]\s*(?:pero )?(?:eso )?|\s+(?:pero )?eso )(?:es (?:mentira|falso)|no es (?:cierto|verdad|asi)|mentira|falso)\W*$", norm(texto))
        texto, niega = (texto[:m.start()], True) if m.start() > 8 else (texto, False)
    texto = sin_prefacio(texto) if niega else texto
    # «no subió 30% sino 10%» son dos datos con el mismo verbo
    m = re.search(r"\bno (\w+)\b([^.;]*?),?\s+sino\s+(?=(?:un |el |mas |menos |casi |cerca |\d))", norm(texto))
    if m:
        texto = texto[:m.start()] + texto[m.start():m.end(2)] + ", " + texto[m.start(1):m.end(1)] + " " + texto[m.end():]
    m = re.search(r"\bno es que (?=\w)", norm(texto))      # «Apple no es que haya bajado»: niega lo que sigue
    if m:
        texto = texto[:m.start()] + "no " + texto[m.end():]
    out, ultimo, per, ironia, previa = [], [], "", bool(IRONIA.search(norm(texto))), None
    for i, j in partir(texto):
        tramo = texto[i:j]
        act = activos_de(tramo)
        a = leer(tramo, act, hoy)
        a.ironia = ironia
        if previa and previa.medida == "variacion" and a.valor is None and not re.search(rf"\b(?:{SUBE}|{BAJA})\b", norm(tramo)) and a.medida in ("", "variacion"):      # sin verbo: usa el de la idea anterior
            q = [x for x in _cantidades(norm(tramo), (periodo_de(norm(tramo), hoy) or (0, None))[1]) if x["unidad"] == "%"]
            if len(q) == 1:
                a = replace(a, clase="hecho", medida="variacion", signo=previa.signo, valor=q[0]["valor"], valor2=q[0]["valor2"], unidad="%", comparador=q[0]["comparador"], medio=q[0].get("medio"), negada=a.negada)
        elif previa and previa.medida == "variacion" and a.medida == "variacion" and a.valor is not None and not re.search(rf"\b(?:{SUBE}|{BAJA})\b", norm(tramo)) and not re.search(r"[-+] ?\d", norm(tramo)):
            a.signo = previa.signo                 # «y Tesla 10%»
        if previa and previa.medida == a.medida == "variacion" and a.periodo and not previa.periodo:      # «Apple subió 30% y Tesla bajó este año»: el plazo es de los dos
            for x in out:
                x.periodo = x.periodo or (a.periodo if x.medida == "variacion" else "")
        previa = a if a.medida else previa
        if a.signo > 0 and a.valor is None and a.medida in ("ventas", "ganancia", "ganancia_crece", "margen", "dividendo") and MENOR.search(norm(tramo)):
            a.sin_leer, a.duda = True, "Dice «menos» y no nos queda claro de qué."                  # dice «menos» y se leyó como «más»: ante la duda no se confirma
        elif a.medida and a.valor is None:     # ¿quedó una cantidad sin leer? Entonces no se puede confirmar sin decirlo
            m = norm(tramo)
            for t in (r"s&p ?\d+|sp\d+|nasdaq \d+|\bq[1-4]\b", r"\b(19|20)\d\d\b"):
                m = re.sub(t, " ", m)
            pe = periodo_de(m, hoy)
            if CANTIDAD.search(m[:pe[1][0]] + " " + m[pe[1][1]:] if pe else m):
                a.sin_leer, a.duda = True, a.duda or "Dice una cantidad que no pudimos leer."
        if not a.activos:
            a.activos = list(ultimo[:1])
        elif a.clase != "comparacion":
            ultimo = a.activos
        if a.medida in ("variacion", "variacion_dinero") and not a.periodo and per:       # «Tesla subió 10% este mes y Apple bajó»
            a.periodo = per
        if a.clase == "comparacion" and len(a.activos) == 1:
            a.activos = ultimo[:1] + a.activos if ultimo and ultimo[0] != a.activos[0] else a.activos
        per = a.periodo or per
        varios = a.clase not in ("comparacion", "rumor", "ambigua") and len(a.activos) > 1 and a.medida
        out += [replace(a, activos=[t]) for t in dict.fromkeys(a.activos)] if varios else [a]
        if varios:
            for x in out[-len(set(a.activos)):]:
                x.aviso = x.aviso or "varios"
    for rx, por in (DUDAS[0], DUDAS[1], DUDAS[3], DUDAS[4], DUDAS[5]):      # alcanzan a todo el mensaje: «si A, entonces B» no afirma ninguna de las dos
        if rx.search(norm(texto)) and any(a.medida for a in out):
            a = next(a for a in out if a.medida)
            return [replace(a, dice=entero, sin_leer=True, duda=por)]      # una sola pregunta, por la frase completa
    if niega:                                   # la negación de afuera se suma a la de adentro: dos negaciones afirman
        medibles = [a for a in out if a.medida]
        if len(medibles) > 1:                  # «no es cierto que A y B»: alcanza con que falle una, así que no se sabe cuál se niega
            return [replace(medibles[0], dice=entero, sin_leer=True, duda="Negás varias cosas juntas. Escribilas de a una.")]
        for a in medibles:
            a.negada, a.dice = not a.negada, entero      # se muestra con su «no es cierto»: sin eso, el veredicto se leería al revés
    utiles = [a for a in out if a.medida]
    return (utiles or out[:1])[:4]
