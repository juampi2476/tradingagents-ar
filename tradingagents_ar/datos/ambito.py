"""Qué contexto económico le corresponde a cada activo, y el filtro que impide que el otro se cuele.

Tres cosas que no se mezclan:
  1. el análisis financiero del activo original (lo que ven los agentes y el puntaje),
  2. su riesgo y su movimiento esperado,
  3. operar desde Argentina (operar.py): precio del CEDEAR, ratio, CCL, prima, liquidez y costos.
NVIDIA se analiza igual si se compra en Nasdaq o como CEDEAR."""
from __future__ import annotations

import re

# Cuándo la Argentina es relevante para una empresa de afuera. Tres criterios, en orden:
#   1. Es el ADR de una empresa argentina (lista de instrumentos.py): "alta".
#   2. Su propio balance informa a la Argentina por separado, o ahí está su producción: la tabla de abajo, con su motivo y su fuente.
#      Es el criterio de las normas contables (un país se informa aparte cuando es material). "alta" si es casi todo su negocio.
#   3. El registro de la SEC dice que su sede está en la Argentina: "parcial", automático (datos/sec.py).
# Lo que no cumple ninguno se analiza sin contexto argentino. Si no se puede comprobar, no se supone.
EXPOSICION_AR = {
    "VIST": ("alta", "produce petróleo y gas en Vaca Muerta", "20-F de Vista Energy"),
    "MELI": ("parcial", "la Argentina es uno de los tres países que informa por separado en su balance, con Brasil y México; en 2025 fue "
                        "cerca del 14% de los ingresos por servicios de comercio (10-K 2025)", "10-K 2025, nota de segmentos"),
    "CAAP": ("parcial", "opera aeropuertos en la Argentina, además de Brasil, Uruguay, Ecuador, Armenia e Italia", "20-F, segmentos por país"),
    "AGRO": ("parcial", "produce en la Argentina, Brasil y Uruguay", "20-F, tierras y producción por país"),
}

_OPERATIVO = r"\bCCL\b|contado con liq\w*|blue[- ]chip swap|d[óo]lar(?:es)? (?:MEP|bolsa|blue)|\bMEP\b|\bBYMA\b|\bCEDEARs?\b|brecha (?:cambiaria|del d[óo]lar|CCL)|brecha entre (?:el )?(?:oficial|d[óo]lar)"
_PAIS = (r"\bargentin(?:[oae]s?|ean|ians?)\b|\bBuenos Aires\b|\bBCRA\b|\bBanco Central de la Rep[úu]blica\b|riesgo pa[íi]s(?! (?:de |del |en )?(?:Brasil|M[ée]xico|Chile|Colombia|Per[úu]|Turqu[íi]a))|\bMerval\b|\bINDEC\b|\bREM\b|"
         r"\bbrecha\b.{0,25}\b(?:oficial|blue|paralelo)|\b(?:en|a) pesos\b(?! mexicanos| chilenos| colombianos| uruguayos| filipinos)")
RE_OPERATIVO = re.compile(_OPERATIVO, re.I)
RE_LOCAL = re.compile(_OPERATIVO + "|" + _PAIS, re.I)


def _adrs() -> set:
    from ..instrumentos import LOCALES_ADR
    return {a for a, _ in LOCALES_ADR.values()}


def exposicion(inst) -> tuple[str, str] | None:
    """("alta"|"parcial", motivo) si el negocio depende de la Argentina de forma importante y comprobable."""
    sim = (inst.yahoo_externo or inst.ticker or "").upper()
    if sim in _adrs():
        return "alta", "es una empresa argentina"
    if sim in EXPOSICION_AR:
        return EXPOSICION_AR[sim][:2]
    if not sim or "." in sim or "-" in sim or "=" in sim or inst.tipo not in ("cedear", "exterior"):
        return None
    from ..expectativas import META
    from .contexto import _sp500
    if sim in _sp500() or (sim in META and META[sim][2] != "acción"):      # no hace falta consultar
        return None
    from . import sec
    if "ARGENTINA" in (sec.sede(sim) or "").upper():
        return "parcial", "el registro oficial de la SEC dice que su sede está en la Argentina; no tenemos cuánto pesa en sus ventas"
    return None


def internacional(inst) -> bool:
    """Cotiza afuera y no es una empresa argentina: se analiza el activo original, sin CCL ni BYMA."""
    return inst.tipo in ("cedear", "exterior")


_VENTAS = r"\bventas (?:frente a|contra|respecto (?:a|de)l?|en comparaci[oó]n con|interanuales)\b(?:[^.;]{0,12}\baño)?"


def filtro_de(inst):
    """Qué no puede aparecer en los textos de este activo. None: no se filtra nada."""
    if not internacional(inst):
        return None
    from .contexto import clase_de
    base = RE_OPERATIVO if exposicion(inst) else RE_LOCAL
    if clase_de(inst) in ("cripto", "oro", "etf"):      # con IA real, a la caída de un año del bitcoin la llamó "las ventas contra un año atrás"
        return re.compile(f"{base.pattern}|{_VENTAS}", base.flags | re.I)
    return base


def _sin(t: str, patron) -> str:
    return " ".join(f for f in re.split(r"(?<=[.!?;])\s+(?=[^a-záéíóúñ])", t) if not patron.search(f)).strip()


def limpiar(t: str | None, patron) -> tuple[str, int]:
    """Saca las oraciones, viñetas y filas de tabla que hablan de lo que no corresponde. Devuelve (texto, cuántos renglones tocó).
    Es la segunda barrera: la primera es no darle esos datos a la IA."""
    if not t or patron is None:
        return t or "", 0
    out, n = [], 0
    for linea in str(t).split("\n"):
        if not patron.search(linea):
            out.append(linea)
            continue
        n += 1
        if linea.lstrip().startswith(("|", "#")) or re.fullmatch(r"\s*\*\*[^*]+\*\*:?\s*", linea):
            continue
        m = re.match(r"(\s*(?:[-*•]|\d+[.)])\s+)?(.*)", linea, re.S)
        resto = _sin(m[2], patron)
        if resto:
            out.append((m[1] or "") + resto)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip(), n


class Filtro:
    """Aplica limpiar() y lleva la cuenta, para poder controlarlo después."""
    def __init__(self, inst):
        self.patron, self.quitados, self.dif, self.anual, self.corregidos, self.niveles = filtro_de(inst), 0, None, None, 0, None      # niveles: ver agentes/niveles.py

    def diferencia_sector(self, plazo: dict):
        """Guarda cuánto más o menos rindió que su sector, para que ningún texto lo cuente como la suba o la baja DEL sector."""
        for x in (y for p in plazo.get("partes", []) for y in p.get("datos", []) if y.get("id") == "sector"):
            m = re.search(r"\d+,\d", x["valor"])
            self.dif = m and m[0]
        for x in (y for p in plazo.get("partes", []) for y in p.get("datos", []) if y.get("id") == "m12"):
            m = re.search(r"\d+,\d", x["valor"])
            self.anual = m and m[0]

    def _doce_meses(self, t: str) -> str:
        """El dato del año deja afuera el último mes. La IA suele olvidarse de decirlo y queda un número que no coincide con el del gráfico."""
        if not self.anual or self.anual == self.dif:
            return t

        def aclara(m):
            ini, fin = max(t.rfind(c, 0, m.start()) for c in ".;\n") + 1, m.end()
            corte = re.search(r"[.;\n](?!\d)", t[fin:])
            f = t[ini:fin + (corte.start() if corte else len(t) - fin)]
            if not re.search(r"\ba[ñn]o\b|12 meses|doce meses|\b(?:inter)?anual", f, re.I) or re.search(r"[uú]ltimo mes", f, re.I):
                return m[0]
            self.corregidos += 1
            return m[0] + " (sin contar el último mes)"
        return re.sub(rf"(?<!\d){self.anual.replace(',', '[.,]')}\s?(?:%|por ciento)", aclara, t)

    def _sector(self, t: str) -> str:
        if not self.dif or "sector" not in t.lower():
            return t
        num = re.compile(rf"(?<!\d){self.dif.replace(',', '[.,]')}\s?%")

        def mal(f):
            return (num.search(f) and re.search(r"sector", f, re.I) and re.search(r"\b(?:ca[eyí]\w*|baj\w+|retroc\w+|pierd\w+|sub\w+|gan[aó]\w*|avanz\w+)", f, re.I)
                    and not re.search(r"(?:menos|m[aá]s|mejor|peor) que|(?:contra|frente a|respecto (?:de|a))l? (?:su |el )?(?:propio )?sector|relativ|diferencia", f, re.I))
        L = []
        for linea in t.split("\n"):
            fs = re.split(r"(?<=[.!?;])\s+(?=[^a-záéíóúñ])", linea)
            bien = [f for f in fs if not mal(f)]
            self.corregidos += len(fs) - len(bien)
            if bien or not linea:
                L.append(" ".join(bien))
        return "\n".join(L)

    def __call__(self, t):
        if not isinstance(t, str):
            return t
        t, n = limpiar(t, self.patron)
        self.quitados += n
        t = self._doce_meses(self._sector(t))
        return self.niveles(t) if self.niveles else t


def noticias_limpias(notas: list, inst) -> list:
    """Antes de que las lea nadie: afuera las noticias cuyo título habla de lo que no corresponde, y de los resúmenes, esas oraciones."""
    patron, out = filtro_de(inst), []
    for n in notas:
        if noticia_local(n["titulo"]) or (patron is not None and patron.search(n["titulo"])):
            continue
        out.append({**n, "resumen": limpiar(n["resumen"], patron)[0]} if n.get("resumen") else n)
    return out


CLAVES_IA = ("tecnico", "fundamentos", "noticias", "macro", "contexto")


def entrada_limpia(d: dict, inst) -> int:
    """La última puerta antes de los agentes: revisa TODO lo que van a leer, venga de donde venga. Devuelve cuántos renglones sacó."""
    if not internacional(inst):
        return 0
    patron, n = RE_OPERATIVO if exposicion(inst) else RE_LOCAL, 0
    for k in CLAVES_IA:
        if d.get(k):
            d[k], q = limpiar(d[k], patron)
            n += q
    return n


def noticia_local(titulo: str) -> bool:
    """Un titular sobre el envase local ("los CEDEARs que más subieron en pesos") y no sobre la empresa."""
    return bool(RE_OPERATIVO.search(titulo) or re.search(r"\bMerval\b|desde (?:la )?Argentina|\ben pesos\b|d[óo]lar hoy", titulo, re.I))


def titulo_contexto(inst) -> str:
    return "CONTEXTO DEL MUNDO" + (" Y DE LA ARGENTINA" if not internacional(inst) or exposicion(inst) else "")
