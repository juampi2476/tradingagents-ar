"""Matriz de confusión, precisión por categoría y falsos positivos de la evaluación ciega.  python -m tests.datos.medir_ciega
Lee las corridas guardadas (las que se hicieron una sola vez, con el código congelado) y vuelve a correr las mismas frases con el código de hoy."""
import json
from pathlib import Path

from tests import mercado_inventado as M
from tests.datos import afirmaciones as AJUSTE
from tests.datos.evaluacion_ciega import CIEGAS, CIEGAS_2, CIEGAS_3, MAL_ETIQUETADAS_2
from tradingagents_ar import chequeo, mercado_ar

mercado_ar._live = lambda *a: {}          # sin red: el mercado es inventado

AQUI = Path(__file__).parent
CORTO = {"verdadero": "V", "parcial": "P", "falso": "F", "no verificable": "N", "aclarar": "A"}
NOMBRE = {"V": "Verdadero", "P": "Parcial", "F": "Falso", "N": "No verificable", "A": "Aclarar"}

VISTAS = {" ".join(c[0].lower().split()) for k in ("CASOS", "CASOS_NUEVOS", "CASOS_ULTIMOS", "CASOS_REALES", "CASOS_AUDITORIA", "CASOS_AUDITORIA_V11") for c in getattr(AJUSTE, k)}


def nuevas(filas):
    """Sin las frases que, sin querer, ya estaban en los casos de ajuste: esas no prueban nada."""
    return [x for x in filas if " ".join(x["frase"].lower().split()) not in VISTAS]


def correr(casos):
    def sin_ia(*_):
        raise RuntimeError("sin IA")
    out = []
    for t, e, c in casos:
        r = chequeo.revisar(t, sin_ia, M.activo, M.HOY, lambda *a: [])
        out.append({"frase": t, "categoria": c, "esperado": MAL_ETIQUETADAS_2.get(t, e), "dio": "A" if r.get("error") else CORTO[r["veredicto"]]})
    return out


def medidas(filas):
    """Un falso positivo es decir «verdadero» o «falso» cuando no correspondía ese veredicto: lo que engaña a quien lee. Preguntar de más molesta, pero no engaña."""
    bien = [x for x in filas if x["esperado"] == x["dio"]]
    dio = {k: [x for x in filas if x["dio"] == k] for k in NOMBRE}
    es = {k: [x for x in filas if x["esperado"] == k] for k in NOMBRE}
    ok = {k: sum(x["esperado"] == k for x in dio[k]) for k in NOMBRE}
    return {"n": len(filas), "bien": len(bien), "por_veredicto": {k: {"dio": len(dio[k]), "bien": ok[k], "eran": len(es[k])} for k in NOMBRE},
            "falsos_verdadero": [x["frase"] for x in dio["V"] if x["esperado"] != "V"], "falsos_falso": [x["frase"] for x in dio["F"] if x["esperado"] != "F"],
            "matriz": {a: {b: sum(x["esperado"] == a and x["dio"] == b for x in filas) for b in NOMBRE} for a in NOMBRE},
            "categorias": {c: [sum(x["categoria"] == c for x in bien), sum(x["categoria"] == c for x in filas)] for c in dict.fromkeys(x["categoria"] for x in filas)}}


def texto(titulo, m):
    p = lambda a, b: f"{a}/{b} ({a / b * 100:.0f}%)" if b else "—"  # noqa: E731
    s = [f"### {titulo}", "", f"Bien: **{p(m['bien'], m['n'])}**", "", "| Esperado ↓ / Dio → | " + " | ".join(NOMBRE.values()) + " |", "|---" * 6 + "|"]
    s += [f"| {NOMBRE[a]} | " + " | ".join(str(m["matriz"][a][b]) for b in NOMBRE) + " |" for a in NOMBRE]
    s += ["", "| Veredicto | Precisión (de lo que dijo) | Cobertura (de lo que era) |", "|---|---|---|"]
    s += [f"| {NOMBRE[k]} | {p(v['bien'], v['dio'])} | {p(v['bien'], v['eran'])} |" for k, v in m["por_veredicto"].items()]
    s += ["", "| Categoría | Bien |", "|---|---|"] + [f"| {c} | {p(*v)} |" for c, v in m["categorias"].items()]
    for k, t in (("falsos_verdadero", "Dijo «verdadero» y no era"), ("falsos_falso", "Dijo «falso» y no era")):
        s += ["", f"{t}: {len(m[k])}." + "".join(f"\n- {x}" for x in m[k])]
    return "\n".join(s) + "\n"


if __name__ == "__main__":
    for i, (casos, arch) in enumerate(((CIEGAS, "evaluacion_ciega_resultado.json"), (CIEGAS_2, "evaluacion_ciega_resultado_2.json"), (CIEGAS_3, "evaluacion_ciega_resultado_3.json")), 1):
        print(texto(f"Tanda {i}: corrida ciega, código congelado (el resultado que vale)", medidas(nuevas(json.loads((AQUI / arch).read_text(encoding="utf8"))))))
        print(f"Se sacaron {len(casos) - len(nuevas([{'frase': c[0]} for c in casos]))} de {len(casos)} frases que ya estaban, iguales, en los casos de ajuste.\n")
        print(texto(f"Tanda {i}: las mismas frases con el código final (ya no es ciega)", medidas(nuevas(correr(casos)))))
