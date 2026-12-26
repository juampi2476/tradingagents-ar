"""Qué contexto económico le corresponde a cada activo, y el filtro que impide que el otro se cuele.

Tres cosas que no se mezclan:
  1. el análisis financiero del activo original (lo que ven los agentes y el puntaje),
  2. su riesgo y su movimiento esperado,
  3. operar desde Argentina (operar.py): precio del CEDEAR, ratio, CCL, prima, liquidez y costos.
NVIDIA se analiza igual si se compra en Nasdaq o como CEDEAR."""
from __future__ import annotations

import re

# Empresas que cotizan afuera y tienen un negocio importante en la Argentina. Es una lista corta, a mano y comprobable: lo que no
# está acá se analiza sin contexto argentino. "alta": su negocio está sobre todo en el país. "parcial": es uno de sus mercados.
EXPOSICION_AR = {
    "VIST": ("alta", "produce petróleo y gas en Vaca Muerta"),
    "MELI": ("parcial", "la Argentina es uno de los tres países que informa por separado en su balance, con Brasil y México; en 2025 fue "
                        "cerca del 14% de los ingresos por servicios de comercio (10-K 2025)"),
    "CAAP": ("parcial", "opera aeropuertos en la Argentina, además de Brasil, Uruguay, Ecuador, Armenia e Italia"),
    "AGRO": ("parcial", "produce en la Argentina, Brasil y Uruguay"),
}

_OPERATIVO = r"\bCCL\b|contado con liq\w*|d[óo]lar(?:es)? (?:MEP|bolsa|blue)|\bMEP\b|\bBYMA\b|\bCEDEARs?\b|brecha (?:cambiaria|del d[óo]lar|CCL)|brecha entre (?:el )?(?:oficial|d[óo]lar)"
_PAIS = (r"\bargentin[oa]s?\b|\bArgentina\b|\bBCRA\b|\bBanco Central de la Rep[úu]blica\b|riesgo pa[íi]s(?! (?:de |del |en )?(?:Brasil|M[ée]xico|Chile|Colombia|Per[úu]|Turqu[íi]a))|\bMerval\b|\bINDEC\b|\bREM\b|"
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
    return EXPOSICION_AR.get(sim)


def internacional(inst) -> bool:
    """Cotiza afuera y no es una empresa argentina: se analiza el activo original, sin CCL ni BYMA."""
    return inst.tipo in ("cedear", "exterior")


def filtro_de(inst):
    """Qué no puede aparecer en los textos de este activo. None: no se filtra nada."""
    if not internacional(inst):
        return None
    return RE_OPERATIVO if exposicion(inst) else RE_LOCAL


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
        self.patron, self.quitados = filtro_de(inst), 0

    def __call__(self, t):
        if not isinstance(t, str):
            return t
        t, n = limpiar(t, self.patron)
        self.quitados += n
        return t


def noticia_local(titulo: str) -> bool:
    """Un titular sobre el envase local ("los CEDEARs que más subieron en pesos") y no sobre la empresa."""
    return bool(RE_OPERATIVO.search(titulo) or re.search(r"\bMerval\b|desde (?:la )?Argentina|\ben pesos\b|d[óo]lar hoy", titulo, re.I))


def titulo_contexto(inst) -> str:
    return "CONTEXTO DEL MUNDO" + (" Y DE LA ARGENTINA" if not internacional(inst) or exposicion(inst) else "")
