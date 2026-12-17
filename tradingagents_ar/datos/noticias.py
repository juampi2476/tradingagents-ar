"""Noticias en español desde Google News (edición Argentina), acotadas por fecha.

El paper usa Bloomberg/Yahoo/EODHD/Finnhub/Reddit. Para Argentina lo más útil y
gratuito es Google News con edición es-419/AR, que agrega Ámbito, Cronista,
Infobae, La Nación, iProfesional, etc. Los operadores `after:`/`before:`
permiten pedir solo noticias anteriores a la fecha de decisión (backtest).
"""
from __future__ import annotations

import urllib.parse

import pandas as pd

from .cache import cacheado

BASE = "https://news.google.com/rss/search?q={q}&hl=es-419&gl=AR&ceid=AR:es-419"


def _buscar(consulta: str, desde: pd.Timestamp, hasta: pd.Timestamp, maximo: int):
    import feedparser

    q = f"{consulta} after:{desde.strftime('%Y-%m-%d')} before:{(hasta + pd.Timedelta(days=1)).strftime('%Y-%m-%d')}"
    url = BASE.format(q=urllib.parse.quote(q))

    def bajar():
        feed = feedparser.parse(url)
        items = []
        for e in feed.entries:
            try:
                fecha = pd.Timestamp(e.get("published", "")).tz_localize(None)
            except Exception:  # noqa: BLE001
                try:
                    fecha = pd.Timestamp(e.get("published", "")).tz_convert(None)
                except Exception:  # noqa: BLE001
                    fecha = None
            items.append({"fecha": fecha, "titulo": e.get("title", ""), "link": e.get("link", ""),
                          "fuente": e.get("source", {}).get("title", "")})
        return items

    items = cacheado(f"news|{q}", bajar, ttl_horas=3) or []
    # doble filtro por si Google devuelve algo fuera de rango
    items = [i for i in items if i["fecha"] is None or i["fecha"] <= hasta + pd.Timedelta(days=1)]
    items.sort(key=lambda i: i["fecha"] or pd.Timestamp(0), reverse=True)
    return items[:maximo]


def _formatear(items, titulo):
    if not items:
        return f"### {titulo}\n(sin noticias encontradas)\n"
    filas = [f"- [{i['fecha'].date() if i['fecha'] is not None else '?'}] {i['titulo']}" for i in items]
    return f"### {titulo}\n" + "\n".join(filas) + "\n"


def noticias_activo(nombre: str, hasta: str, dias: int = 14, maximo: int = 12) -> str:
    t = pd.Timestamp(hasta)
    return _formatear(_buscar(f'"{nombre}"', t - pd.Timedelta(days=dias), t, maximo),
                      f"Noticias de {nombre} (últimos {dias} días)")


def noticias_mercado_local(hasta: str, dias: int = 7, maximo: int = 12) -> str:
    t = pd.Timestamp(hasta)
    q = "Merval OR BYMA OR \"riesgo país\" OR \"dólar CCL\" OR BCRA OR CEDEAR"
    return _formatear(_buscar(q, t - pd.Timedelta(days=dias), t, maximo),
                      f"Noticias del mercado argentino (últimos {dias} días)")


def noticias_global(hasta: str, dias: int = 7, maximo: int = 8) -> str:
    t = pd.Timestamp(hasta)
    q = "Wall Street OR \"Reserva Federal\" OR \"S&P 500\" OR Nasdaq"
    return _formatear(_buscar(q, t - pd.Timedelta(days=dias), t, maximo),
                      f"Contexto global (últimos {dias} días)")


def lista(consulta: str, hasta: str, dias: int = 14, maximo: int = 12) -> list:
    """Noticias como lista de dicts (para la página web)."""
    t = pd.Timestamp(hasta)
    out = []
    for i in _buscar(consulta, t - pd.Timedelta(days=dias), t, maximo):
        titulo = i["titulo"]
        fuente = i.get("fuente") or ""
        if fuente and titulo.endswith(" - " + fuente):
            titulo = titulo[: -len(fuente) - 3]
        out.append({"fecha": i["fecha"].strftime("%Y-%m-%d") if i["fecha"] is not None else "",
                    "titulo": titulo, "fuente": fuente, "link": i.get("link", "")})
    return out


CONSULTA_LOCAL = "Merval OR BYMA OR \"riesgo país\" OR \"dólar CCL\" OR BCRA OR CEDEAR"
CONSULTA_GLOBAL = "Wall Street OR \"Reserva Federal\" OR \"S&P 500\" OR Nasdaq"
