"""Tres cosas distintas que la IA mezclaba en los textos:
- el RANGO dice entre qué precios suele terminar el activo. Es estadística: sus bordes no son objetivos, ni techos, ni pisos;
- el OBJETIVO es dónde se vendería una compra que sale bien. Lo calcula la página y existe solo si el cartel es COMPRAR;
- el RENDIMIENTO ESPERADO no lo calculamos: ni el objetivo ni el rango lo dicen.
Acá se corrige lo escrito, oración por oración, con los números que calculó la página. Lo que contradice esos números se cambia por una frase fija o se saca."""
from __future__ import annotations

import re

_NUM = re.compile(r"(?<![\w.,])\d[\d.,]*\d|(?<![\w.,])\d(?![\w])")
# palabras de una operación. «Objetivo de inflación» o «la empresa cumplió su objetivo» son otra cosa: se pide un precio cerca o que diga de qué es
_OPERAR = re.compile(r"\bobjetivos?\b|\bstop(?:[ -]?loss)?\b|take[ -]?profit|\b(?:zona|precio|nivel|punto|l[ií]mite|orden)(?:es|s)? (?:[oó]ptim[oa]s? )?(?:de|para) (?:entrar|entrada|salir|salida|venta|vender|compra|comprar)\b"
                     r"|\b(?:entrada|salida) (?:sugerida|ideal|recomendada|[oó]ptima|orientativa|exitosa)\b|\b(?:la|una) (?:entrada|salida) (?:en|a|hacia|cerca)\b|\bvender si sale bien\b", re.I)
_DE_PRECIO = re.compile(r"\bobjetivo(?:s)? (?:de (?:venta|salida|precio|largo plazo|corto plazo|mediano plazo|la operaci[oó]n)|orientativo|superior|del plazo|a (?:un|\d+) )|\bprecio objetivo\b|\baspirar al objetivo\b", re.I)
_OTRO_OBJETIVO = re.compile(r"\bobjetivo(?:s)? de (?:inflaci[oó]n|la (?:Reserva|Fed|empresa|compañ[ií]a)|(?:la )?pol[ií]tica|gasto|ventas|emisi[oó]n|producci[oó]n)|\btasa(?:s)? objetivo|\brango objetivo", re.I)
# Solo una atribución explícita y con cierre de fuente; mencionar un banco no autoriza
# otros niveles en la misma oración. El origen de la noticia no se verifica aquí.
_CITA_OBJETIVO = re.compile(
    r"(?:analistas de )?(?:Goldman(?: Sachs)?|Morgan Stanley|JPMorgan|J\.P\. Morgan|Citi|Barclays|UBS|Wedbush|Bernstein|Jefferies|BofA|Bank of America|Wells Fargo|Deutsche Bank|HSBC|Evercore|Oppenheimer|Mizuho|KeyBanc|Piper Sandler|Needham|Rosenblatt|Santander|Ita[uú]|BTG)"
    r" (?:subi[oó]|baj[oó]|elev[oó]|redujo|mantuvo|fij[oó]|recort[oó]|public[oó]) su precio objetivo a "
    r"(?:US\$|USD|\$|€|R\$|¥)\s*\d[\d.,]* "
    r"\([^()\n;]+,\s*\d{1,2}/\d{1,2}/\d{4}\)\.?", re.I)
_ROL = re.compile(r"\b(?:stop(?:[ -]?loss)?|take[ -]?profit|objetivos?|entrada|salida|TP|SL)\b", re.I)

_BORDE = re.compile(r"\bobjetivo|\bsalida\b|\bventa\b|\bvender\b|\bresistencia|\bsoporte|\btecho|\bpiso\b|potencial|esperad|proyect|recorrido|aspirar|apunta|busca|alcanzar", re.I)
_ESPERADO = re.compile(r"\b(?:retorno|rendimiento|ganancia|suba|rentabilidad|alza)s? (?:esperad|potencial|proyectad|estimad)|\bpotencial(?:es)? (?:de (?:suba|alza|ganancia|valorizaci[oó]n)|alcista)|\b(?:podr[ií]a|puede|va a) (?:rendir|ganar)\b|\brendir[ií]a", re.I)


def numeros(t: str) -> list[float]:
    """Los números de un texto, escritos a la argentina o a la inglesa."""
    out = []
    for m in _NUM.finditer(t):
        x = m[0]
        if "," in x and "." in x:
            x = x.replace(".", "").replace(",", ".") if x.rfind(",") > x.rfind(".") else x.replace(",", "")
        elif re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", x):
            out.append(float(re.sub(r"[.,]", "", x)))           # 59.386 puede ser miles o decimales: se prueban los dos
            x = x.replace(",", ".") if x.count(".") + x.count(",") == 1 else re.sub(r"[.,]", "", x)
        else:
            x = x.replace(",", ".")
        try:
            out.append(float(x))
        except ValueError:
            pass
    return out


def _ar(v: float) -> str:
    return f"{v:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


class Niveles:
    def __init__(self, p: dict | None = None, moneda: str = "US$"):
        self.p, self.m, self.tocadas = p, moneda, 0
        r = (p or {}).get("rango") or {}
        # en los bonos el rango sale de escenarios y no hay niveles: ahí solo se evita que aparezca una operación
        self.bajo, self.alto, self.bajo_pct, self.alto_pct = (r.get(k) for k in ("bajo", "alto", "bajo_pct", "alto_pct"))
        self.hay = bool(p and p.get("decision") == "COMPRAR" and all(p.get(k) is not None for k in ("entrada", "stop", "objetivo")))
        self.cambia = (p or {}).get("cambia") or {}

    def _esta(self, v, ns, tol=.002) -> bool:
        return v is not None and any(abs(n - abs(v)) <= max(abs(v) * tol, .006) for n in ns)

    def _frases_fijas(self, ns: list) -> list:
        """Lo que sí se puede decir de esos números."""
        out = []
        if self._esta(self.alto, ns) or self._esta(self.bajo, ns) or self._esta(self.alto_pct, ns) or self._esta(self.bajo_pct, ns):
            out.append(f"El rango a {self.p['nombre']} va de {self.m} {_ar(self.bajo)} a {self.m} {_ar(self.alto)}: es cuánto suele moverse, para cualquier lado. Sus bordes no son un objetivo ni lo que se espera que rinda.")
        if self.hay and any(self._esta(self.p.get(k), ns) for k in ("entrada", "stop", "objetivo", "stop_pct", "objetivo_pct")):
            out.append(self._operacion())
        for c, v in self.cambia.items():
            if self._esta(v, ns):
                out.append(f"Si todo lo demás sigue igual, cerca de {self.m} {_ar(v)} el cartel pasaría a {c}. Es una cuenta, no una meta.")
        return out

    def _operacion(self) -> str:
        # Los tres niveles salen exclusivamente del cálculo estructurado. No intentamos
        # inferir a qué rol corresponde cada número escrito por el modelo.
        return (f"Entrada de referencia: {self.m} {_ar(self.p['entrada'])}. "
                f"El objetivo está en {self.m} {_ar(self.p['objetivo'])} y el stop en {self.m} {_ar(self.p['stop'])}. "
                "No es lo que se espera que rinda.")

    def _operativa(self, f: str) -> bool:
        g = _OTRO_OBJETIVO.sub("", f)
        return bool(_OPERAR.search(g) or (_ROL.search(g) and re.search(r"[:=|]", g))
                    or re.search(r"\b(?:comprar|vender|entrar|salir)\s+(?:a|en|cerca de)\b", g, re.I))

    def _mal(self, f: str) -> bool:
        if _CITA_OBJETIVO.fullmatch(f.strip()):
            return False
        ns = numeros(f)
        en_alto = self._esta(self.alto, ns)
        pct = self._esta(self.alto_pct, ns, .001) and "%" in f
        if (en_alto or pct) and _BORDE.search(re.sub(r"\brango (?:esperado|proyectado|estimado|probable)", "rango", f)):
            return True
        if self._esta((self.p or {}).get("objetivo_pct"), ns, .001) and "%" in f and _ESPERADO.search(f):
            return True
        if not self._operativa(f):
            return False
        # Una afirmación operativa con números nunca se conserva como texto del LLM,
        # aunque uno (o todos) coincidan. Incluye valores fuera del rango de cotización.
        return bool(ns) or bool(_DE_PRECIO.search(f)) or bool(re.search(
            r"\bstop\b|take[ -]?profit|\b(?:entrada|salida) (?:sugerida|ideal|recomendada|[oó]ptima)|\bobjetivo de (?:venta|salida)", f, re.I))

    def _tabla(self, m: re.Match) -> str:
        t = m[0]
        if any(self._operativa(f) for f in t.splitlines()):
            self.tocadas += 1
            return ""
        return t

    def __call__(self, t: str) -> str:
        if not self.p or not isinstance(t, str) or not t:
            return t
        t = re.sub(r"\b([Rr])ango (?:de precios )?(?:esperado|proyectado|probable|estimado)\b", r"\1ango habitual", t)
        t = re.sub(r"\b((?:zona|parte|banda|borde|l[ií]mite) (?:baja|alta|bajo|alto|superior|inferior)) (?:proyectad|estimad|esperad)[oa]\b", r"\1 del rango", t, flags=re.I)
        # el borde de abajo no es un piso ni un soporte: se lo llama por su nombre
        t = re.sub(r"\b(el|un|su|al|del) (?:piso|soporte)(?: (?:inferior|estimado|clave))?(?: del rango(?: habitual)?)?(?=(?: estimado)? (?:de|en) (?:los )?(?:US\$|USD|\$)? ?(\d[\d.,]*\d))",
                   lambda m: f"{m[1]} borde bajo del rango" if self._esta(self.bajo, numeros(m[2])) else m[0], t, flags=re.I)
        dichas, L, titulo = set(), [], False
        # Una tabla puede tener el rol en la cabecera y los números en otra fila.
        # No conservar tablas operativas generadas por la IA, aun si cada fila aislada
        # parece inocua.
        t = re.sub(r"(?m)(?:^[ \t]*\|[^\n]*(?:\n|$))+", self._tabla, t)
        t = re.sub(r"(?im)^([ \t]*(?:[-*#]+[ \t]*)?(?:\*\*)?(?:entrada|salida|objetivo|stop(?:[ -]?loss)?|take[ -]?profit|TP|SL)(?:\*\*)?[ \t]*:?[ \t]*)\n([ \t]*(?:US\$|USD|\$|€|R\$|¥)?[ \t]*\d[^\n]*)", r"\1: \2", t)
        for linea in t.split("\n"):
            tabla = linea.lstrip().startswith("|")
            if tabla:
                if self._mal(linea):
                    self.tocadas += 1
                    continue
                L.append(linea)
                continue
            m = re.match(r"(\s*(?:[-*•]|\d+[.)])\s+)?(\*\*[^*]{3,60}\*\*:?\s*)?(.*)", linea, re.S)
            encabezado = m[2] or ""
            if encabezado and self._operativa(encabezado):
                # El nombre del nivel puede estar en negrita y fuera del cuerpo.
                f = encabezado + m[3]
                if self._mal(f):
                    self.tocadas += 1
                    fijo = self._operacion() if self.hay else "La página no propone una operación con este cartel."
                    if fijo not in dichas:
                        L.append(fijo)
                        dichas.add(fijo)
                    continue
            fs, out = re.split(r"(?<=[.!?;])\s+(?=[^\d\s])", m[3]), []
            for f in fs:
                if not f or not self._mal(f):
                    out.append(f)
                    continue
                self.tocadas += 1
                fijas = self._frases_fijas(numeros(f))
                if self.hay and self._operativa(f) and not fijas:
                    fijas = [self._operacion()]
                nuevas = [x for x in fijas if x not in dichas]
                dichas.update(nuevas)
                out += nuevas
            r = " ".join(x for x in out if x)
            r = re.sub(r";\s*$", ".", r)
            if r or not m[3]:
                L.append(((m[1] or "") + (m[2] or "") + r) if r else linea)
            elif m[2] or titulo:                    # el subtítulo se queda sin texto
                L.append((m[1] or "") + (m[2] or "") + ("La página no propone una operación con este cartel." if not self.hay else "Los niveles de la operación son los que calculó la página."))
            titulo = bool(m[2] and not m[3]) or (titulo and not linea.strip())
        return re.sub(r"\n{3,}", "\n\n", "\n".join(L)).strip("\n") if L else ""


AVISO_SIN = ("- NO HAY OPERACIÓN PROPUESTA: no hay entrada, stop ni objetivo, y no los inventes (tampoco con bandas, medias, soportes o resistencias).")
AVISO_RANGO = ("- El rango es estadística: entre qué precios suele terminar, para cualquier lado. Su borde de arriba NO es un objetivo de venta y su borde de abajo NO es un stop. "
               "Ni el rango ni el objetivo son lo que se espera que rinda: el rendimiento esperado no se calcula.")


def avisos(p: dict) -> str:
    """Lo mismo, dicho antes: va al lado de la evaluación que reciben todos los agentes."""
    return AVISO_RANGO + "\n" + ("- No redactes tablas ni niveles operativos propios: la página muestra entrada, stop y objetivo calculados.\n" if p.get("stop") else AVISO_SIN + "\n")
