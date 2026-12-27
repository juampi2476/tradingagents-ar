"""Noticias en español desde Google News (edición Argentina), acotadas por fecha.

El paper usa Bloomberg/Yahoo/EODHD/Finnhub/Reddit. Para Argentina lo más útil y
gratuito es Google News con edición es-419/AR, que agrega Ámbito, Cronista,
Infobae, La Nación, iProfesional, etc. Los operadores `after:`/`before:`
permiten pedir solo noticias anteriores a la fecha de decisión (backtest).
"""
from __future__ import annotations

import urllib.parse

import re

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
    from .tiempo import es_hoy
    items = [i for i in items if (i["fecha"] is None and es_hoy(hasta)) or (i["fecha"] is not None and i["fecha"] < hasta + pd.Timedelta(days=1))]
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


def noticias_global(hasta: str, dias: int = 7, maximo: int = 8, consulta: str | None = None, sin_locales: bool = False) -> str:
    t = pd.Timestamp(hasta)
    notas = _buscar(consulta or CONSULTA_GLOBAL, t - pd.Timedelta(days=dias), t, maximo * 3 if sin_locales else maximo)
    if sin_locales:
        notas = [x for x in notas if not _es_local(x["titulo"]) and not _AJENAS.search(x["titulo"])][:maximo]
    return _formatear(notas, f"Contexto global (últimos {dias} días)")


_AJENAS = re.compile(r"wall street journal|\bWSJ\b|hor[oó]scopo|k-?pop|\bBTS\b|loter[ií]a|far[aá]ndula", re.I)      # nombran el tema pero no son de mercados


def _es_local(titulo: str) -> bool:
    from .ambito import noticia_local
    return noticia_local(titulo)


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
CONSULTA_CRIPTO = "\"ETF de bitcoin\" OR \"regulación cripto\" OR stablecoins OR \"SEC cripto\" OR \"Reserva Federal\""
CONSULTA_SECTOR = {
    "Tecnología": "semiconductores OR \"inteligencia artificial\" OR chips OR \"centros de datos\" OR \"Reserva Federal\"",
    "Comunicaciones": "\"publicidad digital\" OR streaming OR \"inteligencia artificial\" OR antimonopolio OR \"Reserva Federal\"",
    "Financiero": "\"bancos de EE.UU.\" OR \"Reserva Federal\" OR \"tasas de interés\" OR Basilea",
    "Salud": "FDA OR farmacéuticas OR Medicare OR \"Reserva Federal\"", "Energía": "petróleo OR OPEP OR \"gas natural\" OR \"Reserva Federal\"",
    "Consumo discrecional": "\"consumo en EE.UU.\" OR \"comercio electrónico\" OR aranceles OR \"Reserva Federal\"",
    "Consumo básico": "\"consumo en EE.UU.\" OR aranceles OR \"inflación en EE.UU.\" OR \"Reserva Federal\""}


def consulta_global(inst) -> str:
    """Las noticias del mundo que le importan a este activo: las de cripto para bitcoin, las de su sector para una empresa."""
    from .contexto import clase_de, sector_de
    if clase_de(inst) == "cripto":
        return CONSULTA_CRIPTO
    return CONSULTA_SECTOR.get(sector_de((inst.yahoo_externo or inst.ticker or "").upper()) or "", CONSULTA_GLOBAL)


# ------------------------------------------------------------------ noticias de UN activo, filtradas
# Buscar solo "Apple" o "MU" trae ofertas, cadenas de opciones y otras empresas. Acá se pide que el titular nombre al
# activo y hable de algo que mueva el precio, se descartan las páginas de cotización y se sacan las repetidas.

import re            # noqa: E402
import unicodedata   # noqa: E402

BUSQUEDA = {         # nombres que usa la prensa (el primero es el principal)
    "IBIT": ("bitcoin", "IBIT"), "FBTC": ("bitcoin",), "ARKB": ("bitcoin",), "BITB": ("bitcoin",), "GBTC": ("bitcoin",),
    "BITO": ("bitcoin",), "BTC-USD": ("bitcoin",), "ETHA": ("ethereum", "ether"), "ETHE": ("ethereum", "ether"),
    "ETH-USD": ("ethereum", "ether"), "SPY": ("S&P 500",), "VOO": ("S&P 500",), "IVV": ("S&P 500",),
    "QQQ": ("Nasdaq",), "DIA": ("Dow Jones",), "IWM": ("Russell 2000",), "GLD": ("oro",), "IAU": ("oro",), "SLV": ("plata",),
    "EWZ": ("Bovespa", "bolsa de Brasil"), "EEM": ("mercados emergentes",), "GOOGL": ("Alphabet", "Google"),
    "GOOG": ("Alphabet", "Google"), "MU": ("Micron",), "META": ("Meta Platforms", "Facebook", "Instagram", "WhatsApp", "Zuckerberg"), "KO": ("Coca-Cola",),
    "MELI": ("Mercado Libre", "MercadoLibre"), "AMZN": ("Amazon",), "BRK-B": ("Berkshire Hathaway", "Berkshire"),
    "JPM": ("JPMorgan", "JP Morgan"), "XOM": ("Exxon",), "TSM": ("TSMC",), "MSTR": ("MicroStrategy", "Saylor"),
    "GGAL": ("Grupo Galicia", "Banco Galicia", "GGAL"), "YPF": ("YPF",), "PAM": ("Pampa Energía",), "V": ("Visa",),
    "T": ("AT&T",), "C": ("Citigroup", "Citi"), "F": ("Ford",), "GM": ("General Motors",), "BA": ("Boeing",),
    "VZ": ("Verizon",), "PG": ("Procter",), "JNJ": ("Johnson & Johnson",), "BMA": ("Banco Macro",), "TGS": ("TGS", "Transportadora de Gas del Sur"),
}
OTRAS_EMPRESAS = {"Apple": ("hospitality", "apple tv", "applebee"), "Coca-Cola": ("europacific", "consolidated", "femsa", "bottling", "music experience", "caravana"),
                  "Visa": ("visa de trabajo", "visa americana", "visas", "waiver", "visa de turista"), "Ford": ("harrison",)}
_NEG = re.compile(r"\b(call|put)\b.*\d|\d{6}[cp]\d{6,}|tasa de cambio|precio de acciones, noticias|datos y precios historicos|"
                  r"grafico de (acciones|rentabilidades)|medidas de valoracion|en tiempo real|\bhoy \| |oferta de lujo|descuento|"
                  r"regalar|cyber|hot sale|amigo invisible|mas buscad|allanaron|estafa|horario y recorrido|trucos|como usar|"
                  r"xstock|tokeni[sz]|comision del 0|que (ipad|iphone|celular)|ecografo|donad|crea tu cuenta|reloj|iphone usad|sorteo|receta|convertidor|cotizacion e historial", re.I)
_POS = re.compile(r"accion|bolsa|wall street|nasdaq|resultado|balance|trimestre|ingreso|ganancia|beneficio|ventas|margen|"
                  r"precio objetivo|analista|recomend|rebaja|mejora|dividendo|recompra|inversor|inversion|demanda|juici|multa|"
                  r"regulador|antimonopolio|arancel|adquisi|fusion|compra|acuerdo|contrato|millones|produccion|chips|"
                  r"despido|ceo|deuda|bono|cedear|adr|merval|mercado|etf|cotiza|sube|baja|cae|cayo|subio|rally|"
                  r"desplom|maximo|minimo|record|soporte|resistencia|halving|fed\b|tasas|flujos|salidas|entradas|cortos|"
                  r"vaca muerta|petroleo|gas\b|tarifa|stock|shares|earnings|revenue|price target", re.I)
_FUENTES_NO = ("weex", "mexc", "bitget", "coincodex", "changelly", "kucoin")


def _llano(t: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", t.casefold()) if not unicodedata.combining(c))


_ACCION = {"GGAL": BUSQUEDA["GGAL"], "YPFD": ("YPF",), "PAMP": ("Pampa Energía",), "TXAR": ("Ternium",)}
BUSQUEDA_FUTUROS = {**_ACCION, "DLR": ("dólar futuro", "futuros de dólar", "dólar mayorista", "BCRA"), "ORO": ("oro",), "WTI": ("petróleo", "WTI"),
                    "BTC": ("bitcoin",), "RFX20": ("Merval", "acciones argentinas"), "SOJ": ("soja",), "SOY": ("soja",), "MAI": ("maíz",), "CRN": ("maíz",),
                    "TRI": ("trigo",), "GIR": ("girasol",), "SOR": ("sorgo",), "AL30": ("AL30", "bonos en dólares"), "AL30D": ("AL30", "bonos en dólares")}


def nombres_prensa(inst) -> tuple:
    if getattr(inst, "tipo", None) == "futuro":
        sub = inst.ticker.split("/")[0]
        return BUSQUEDA_FUTUROS.get(sub) or BUSQUEDA_FUTUROS.get(sub.split(".")[0]) or (inst.nombre_busqueda,)
    sim = inst.yahoo_externo or inst.ticker
    for k in (sim, inst.ticker):
        if k in BUSQUEDA:
            return BUSQUEDA[k]
    nombre = re.sub(r"\s*\(.*?\)|,? (Inc|Corp|Corporation|Company|Co|Ltd|plc|N\.V|S\.A|Technology|Technologies|Holdings?|Group|Platforms|"
                    r"Systems|Class [ABC])\b\.?", "", inst.nombre_busqueda or "").strip(" .,&")
    return (nombre or inst.nombre_busqueda or sim,)


def _repetida(titulo: str, vistos: list) -> bool:
    pal = {w for w in re.findall(r"[a-z0-9]+", _llano(titulo)) if len(w) > 3}
    for v in vistos:
        if pal and len(pal & v) / len(pal | v) > 0.45:
            return True
    vistos.append(pal)
    return False


def filtrar(notas: list, nombres: tuple, maximo: int = 10) -> list:
    """Se queda con los titulares que nombran al activo y hablan de algo que puede mover el precio."""
    out, vistos = [], []
    for n in notas:
        t = _llano(n["titulo"])
        if any(f in _llano(n.get("fuente") or "") for f in _FUENTES_NO) or _NEG.search(t) or not _POS.search(t):
            continue
        if not any(re.search(rf"(?<![a-z0-9]){re.escape(_llano(x))}(?![a-z0-9])", t) for x in nombres):
            continue
        if any(o in t for x in nombres for o in OTRAS_EMPRESAS.get(x, ())):
            continue
        if _repetida(n["titulo"], vistos):
            continue
        out.append(n)
        if len(out) >= maximo:
            break
    return out


def _resumenes_yahoo(simbolo: str | None, hasta: str, dias: int) -> list:
    """Noticias de Yahoo Finance con su bajada (en inglés). Si Yahoo no responde, lista vacía."""
    if not simbolo or simbolo.endswith(".BA"):
        return []

    def bajar():
        import yfinance as yf
        out = []
        for x in yf.Ticker(simbolo).news or []:
            c = x.get("content") or x
            link = (c.get("canonicalUrl") or {}).get("url") or (c.get("clickThroughUrl") or {}).get("url") or ""
            out.append({"fecha": str(c.get("pubDate") or "")[:10], "titulo": c.get("title") or "", "link": link,
                        "fuente": (c.get("provider") or {}).get("displayName") or "Yahoo Finance",
                        "resumen": re.sub(r"<[^>]+>", " ", c.get("summary") or "")[:400].strip()})
        return out or None
    try:
        notas = cacheado(f"yfnews|{simbolo}", bajar, ttl_horas=3) or []
    except Exception:  # noqa: BLE001
        return []
    desde = (pd.Timestamp(hasta) - pd.Timedelta(days=dias)).strftime("%Y-%m-%d")
    return [n for n in notas if n["titulo"] and n["link"].startswith("https://") and desde <= n["fecha"] <= hasta]


def lista_activo(inst, hasta: str, dias: int = 14, maximo: int = 10) -> list:
    """Noticias del activo: en español y filtradas (Google News) más las de Yahoo, que traen un resumen."""
    nombres = nombres_prensa(inst)
    consulta = "(" + " OR ".join(f'"{n}"' for n in nombres) + ") (acciones OR bolsa OR resultados OR ETF OR inversores OR precio)"
    from .ambito import internacional
    crudas = lista(consulta, hasta, dias, 60)
    from .ambito import noticias_limpias
    inter = internacional(inst)
    if inter:                        # "los CEDEARs que más subieron en pesos" no es una noticia de la empresa
        crudas = noticias_limpias(crudas, inst)
    es = filtrar(crudas, nombres, maximo)
    from .contexto import serie_de_fondo
    ya = []
    for sim in dict.fromkeys([inst.yahoo_externo or (inst.ticker if inst.tipo == "exterior" else None), serie_de_fondo(inst)[0]]):
        ya += _resumenes_yahoo(sim, hasta, dias)
    if inter:                        # Yahoo trae título Y resumen: los dos pueden hablar del CCL o de BYMA
        ya = noticias_limpias(ya, inst)
    ya = filtrar(ya, nombres + tuple(x for x in (inst.yahoo_externo,) if x and len(x) > 2), 5)
    return es[: maximo - min(len(ya), 4)] + ya[:4]


def texto_activo(inst, hasta: str, dias: int = 14) -> str:
    notas = lista_activo(inst, hasta, dias)
    if not notas:
        return (f"### Noticias de {inst.nombre_busqueda} (últimos {dias} días)\n(No hay noticias relevantes. Decilo así; no "
                "inventes ni rellenes con temas ajenos.)\n")
    return f"### Noticias de {inst.nombre_busqueda} (últimos {dias} días)\n" + "\n".join(
        f"- [{n['fecha']}] {n['titulo']} ({n['fuente']})" + (f"\n  Resumen: {n['resumen']}" if n.get("resumen") else "")
        for n in notas) + "\n"
