"""De dónde salió cada dato y de qué fecha es. Lo arma la página con los datos usados, no la IA."""
from __future__ import annotations

import pandas as pd

YF = "https://finance.yahoo.com/quote/"


def _f(x) -> str:
    return f"{pd.Timestamp(x):%d/%m/%Y}"


def del_analisis(inst, clase: str, serie_fin, simbolo: str, fecha: str) -> list:
    """[{dato, fuente, fecha, link}] de lo que entra en el puntaje."""
    from .datos import contexto, fundamentales, macro
    out = [{"dato": f"Precio de {simbolo}", "fuente": "Yahoo Finance", "fecha": _f(serie_fin), "link": YF + simbolo}]
    if clase in ("empresa", "argentina"):
        tk = inst.yahoo_externo or inst.yahoo_local
        try:
            cols = fundamentales._publicados(fundamentales._trimestrales(tk), pd.Timestamp(fecha))
        except Exception:  # noqa: BLE001
            cols = []
        if cols:
            out.append({"dato": "Balances", "fuente": "Yahoo Finance y SEC", "fecha": f"último trimestre cerrado el {_f(cols[0])}", "link": f"{YF}{tk}/financials"})
    try:
        s = contexto._cierre("^VIX", fecha)
        if len(s):
            out.append({"dato": "Miedo del mercado (VIX), bolsa y tasa de EE.UU.", "fuente": "Yahoo Finance", "fecha": _f(s.index[-1]), "link": YF + "%5EVIX"})
        if clase == "argentina":
            r = macro.riesgo_pais()
            r = r[r.index <= pd.Timestamp(fecha)]
            if len(r):
                out.append({"dato": "Riesgo país", "fuente": "ArgentinaDatos", "fecha": _f(r.index[-1]), "link": "https://argentinadatos.com"})
    except Exception:  # noqa: BLE001
        pass
    return out
