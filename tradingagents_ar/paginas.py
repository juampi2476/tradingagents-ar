"""Páginas abiertas, sin registrarse: /chequea-el-dato, /aciertos y /analisis. También la cuenta de dónde viene la gente."""
from __future__ import annotations

import datetime as dt
import html
import json
import logging
import os
import re
import threading
import time

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import aciertos, db, origen, chequeo, publicos

LOG = logging.getLogger(__name__)
AR = dt.timezone(dt.timedelta(hours=-3))
OFICIAL = "https://tradingagents-ar.onrender.com"
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
E = html.escape


def fecha_larga(iso: str) -> str:
    d = dt.date.fromisoformat(iso[:10])
    return f"{d.day} de {MESES[d.month - 1]} de {d.year}"


def pagina(titulo: str, descripcion: str, cuerpo: str, ruta: str, de: str, prueba: bool, js: str = "") -> HTMLResponse:
    menu = "".join(f'<a href="{u}"{" class=on aria-current=page" if ruta.startswith(u) else ""}>{t}</a>' for u, t in (("/chequea-el-dato", "Chequeá el dato"), ("/analisis", "Análisis del día"), ("/aciertos", "Aciertos")))
    return HTMLResponse(f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(titulo)}</title><meta name="description" content="{E(descripcion)}"><link rel="canonical" href="{OFICIAL}{E(ruta)}">{'<meta name="robots" content="noindex">' if prueba else ''}
<meta property="og:title" content="{E(titulo)}"><meta property="og:description" content="{E(descripcion)}"><meta property="og:type" content="website"><meta property="og:url" content="{OFICIAL}{E(ruta)}"><meta property="og:locale" content="es_AR">
<link rel="stylesheet" href="/static/paginas.css"></head><body data-de="{de}">
<header><a class="marca" href="/?de={de}"><span>TA</span>TradingAgents AR</a><nav aria-label="Páginas">{menu}</nav></header>
<main>{cuerpo}</main>
<footer>Información general y experimental. No es asesoramiento financiero ni una recomendación de compra o venta. Los datos pueden tener demoras o errores.<br><a href="/terminos">Términos</a> · <a href="/privacidad">Privacidad</a></footer>
<script src="/static/paginas.js" defer></script>{js}</body></html>""", headers={"cache-control": "public, max-age=300"})


def boton(texto: str, a: str) -> str:
    return f'<a class="btn" href="{E(a)}">{E(texto)}</a>'


CLASE = {"COMPRAR": "si", "MANTENER": "medio", "VENDER": "no"}


def _cartel(d: str) -> str:
    return f'<b class="cartel {CLASE.get(d, "medio")}">{E(d or "")}</b>'


def html_chequeo() -> str:
    return """<h1>Chequeá el dato</h1><p class="lead">Pegá el dato que te pasaron. Lo comparamos con los números reales y te decimos qué tiene de cierto.</p>
<form id="fp" class="card"><label for="dato">¿Qué te dijeron?</label><textarea id="dato" maxlength="400" rows="3" required placeholder="Mi cuñado dice que Tesla está regalada y que va a explotar"></textarea>
<button class="btn" id="bp">Revisar el dato</button><p class="err" id="ep" role="alert"></p>
<div class="ej" aria-label="Ejemplos"><button type="button">Apple vende cada vez menos</button><button type="button">Mercado Libre ya subió un montón este año</button><button type="button">Nvidia va a duplicar en un mes</button></div>
<p class="nota">No guardamos lo que escribís. Sirve para acciones, CEDEARs, ETFs y criptos.</p></form><section id="rp" aria-live="polite"></section>"""


def html_aciertos() -> str:
    return """<h1>Aciertos</h1><p class="lead">Qué cartel mostramos y qué hizo el precio después. Con los errores incluidos.</p>
<div class="subtabs" id="pl" role="group" aria-label="Plazo"></div><section id="ra" aria-live="polite"><p class="nota">Cargando…</p></section>
<section class="card"><h2>Cómo lo medimos</h2><ul><li>Seguimos una lista fija de 20 activos. Si falta un cierre válido, no inventamos un registro.</li>
<li>Solo registramos el cierre del mismo día después de las 19:30 (Argentina), para dejar margen a la actualización del cierre, con hora y versión. No reconstruimos señales anteriores como prospectivas.</li><li>COMPRAR acierta si el precio subió. VENDER acierta si bajó. MANTENER no suma ni resta.</li>
<li>Se mide la variación del precio en dólares desde el cierre de referencia; no incluye dividendos, costos ni ejecución de operaciones.</li><li>Comparamos con comprar siempre en los mismos casos direccionales. Los plazos se solapan: porcentajes descriptivos, no prueba de significancia ni rentabilidad.</li></ul>
<p class="nota">Que algo haya funcionado antes no quiere decir que vuelva a funcionar.</p></section>"""


def html_lista(filas: list) -> str:
    L = "".join(f'<a class="card fila" href="/analisis/{E(f["slug"])}"><div><small>{fecha_larga(f["fecha"])}</small><h2>{E(f["nombre"])} <span>{E(f["ticker"])}</span></h2>'
                f'<p>{E((f["resumen"] or "")[:170])}{"…" if len(f["resumen"] or "") > 170 else ""}</p></div>{_cartel(f["decision"])}</a>' for f in filas)
    return ('<h1>Análisis del día</h1><p class="lead">Un activo por día hábil, abierto para todos. No hace falta registrarse.</p>'
            + (L or '<div class="card"><p>El primero sale el próximo día hábil a la mañana.</p></div>') + boton("Analizar el que yo quiera", "/?v=analizar&de=analisis"))


def _motivos(titulo: str, xs: list) -> str:
    if not xs:
        return ""
    return f"<div><h3>{titulo}</h3><ul>" + "".join(f"<li><b>{E(str(x.get('que', '')))}</b> {E(str(x.get('porque', '')))}</li>" for x in xs[:3]) + "</ul></div>"


def html_uno(p: dict) -> str:
    d = p["datos"]["decision"]
    pl = d["plazos"]
    k = d.get("plazo") if d.get("plazo") in pl else list(pl)[-1]
    s = pl[k].get("simple") or {}
    filas = "".join(f"<tr><td>{E(x['nombre'])}</td><td>{_cartel(x['decision'])}</td><td>{int(x['puntaje'])} de 100</td></tr>" for x in pl.values())
    n, t = E(p["nombre"]), E(p["ticker"])
    v = d.get("dividendos")
    div = f'<section class="card div"><h2>💸 {E(v["titulo"])}</h2><p>{E(v["texto"])}</p><p class="nota">{E(v["ojo"])}</p></section>' if v else ""
    return f"""<p class="migas"><a href="/analisis">Análisis del día</a> · {fecha_larga(p['fecha'])}</p><h1>{n} <span class="tk">{t}</span></h1>
<section class="card grande"><small>A {E(pl[k]['nombre'])}</small>{_cartel(pl[k]['decision'])}<p>{E(str(s.get('texto') or d.get('resumen') or ''))}</p></section>{div}
<section class="card dos">{_motivos("A favor", s.get("favor") or [])}{_motivos("En contra", s.get("contra") or [])}</section>
<section class="card"><h2>En cada plazo</h2><table><tr><th>Plazo</th><th>Cartel</th><th>Puntaje</th></tr>{filas}</table>
<p class="nota">El puntaje ordena los datos de hoy: tendencia, empresa, precio y contexto. No predice el futuro. <a href="/aciertos">Mirá cómo nos fue antes</a>.</p></section>
<div class="cta">{boton(f"Pedir el informe de {p['nombre']}", f"/?v=analizar&t={p['ticker']}&de=analisis") if p['datos'].get("solo_numeros") else boton("Ver el informe completo", f"/?r={p['analisis']}&de=analisis")}<button class="btn2" type="button" data-compartir="{n} ({t}): qué dicen los datos hoy">Compartir</button></div>"""


class Dato(BaseModel):
    texto: str = Field(min_length=8, max_length=chequeo.MAXIMO)


class Visita(BaseModel):
    de: str = Field("", max_length=60)


def _reloj():
    """Los carteles de aciertos después de cada cierre y el análisis abierto a la mañana."""
    time.sleep(150)
    while True:
        for nombre, f in (("aciertos", aciertos.tarea), ("publico", publicos.tarea)):
            try:
                r = f()
                if r not in ("ya estaba", "mercado abierto", "no toca", "sin más intentos"):
                    print(f"[{nombre}] {r}", flush=True)
            except Exception:  # noqa: BLE001
                LOG.exception("%s: falló", nombre)
        time.sleep(1200)


def register(app, email_sesion, requiere_sesion, limite, ip, valuar_cartera):
    def prueba(request: Request) -> bool:
        return "tradingagents-ar.onrender.com" != (request.url.hostname or "")

    @app.get("/chequea-el-dato", response_class=HTMLResponse)
    def v_chequeo(request: Request):
        return pagina("Chequeá el dato que te pasaron", "Pegá el dato de bolsa que te pasaron y mirá qué tiene de cierto, con números reales. Gratis y sin registrarte.", html_chequeo(), "/chequea-el-dato", "chequeo", prueba(request))

    @app.get("/aciertos", response_class=HTMLResponse)
    def v_aciertos(request: Request):
        return pagina("Aciertos y errores | TradingAgents AR", "Qué cartel mostramos y qué hizo el precio después, con los errores incluidos.", html_aciertos(), "/aciertos", "aciertos", prueba(request))

    @app.get("/analisis", response_class=HTMLResponse)
    def v_lista(request: Request):
        return pagina("Análisis del día | TradingAgents AR", "Un activo por día, explicado en simple y abierto para todos: CEDEARs, acciones argentinas y ETFs.", html_lista(publicos.lista()), "/analisis", "analisis", prueba(request))

    @app.get("/analisis/{slug}", response_class=HTMLResponse)
    def v_uno(slug: str, request: Request):
        p = publicos.uno(slug) if re.fullmatch(r"[a-z0-9\-]{5,90}", slug) else None
        if not p:
            raise HTTPException(404, "Ese análisis no está.")
        return pagina(f"{p['nombre']} ({p['ticker']}): análisis del {fecha_larga(p['fecha'])}", (p["resumen"] or "")[:155], html_uno(p), f"/analisis/{slug}", "analisis", prueba(request))

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots(request: Request):
        return "User-agent: *\nDisallow: /\n" if prueba(request) else f"User-agent: *\nDisallow: /api/\nSitemap: {OFICIAL}/sitemap.xml\n"

    @app.get("/sitemap.xml")
    def mapa():
        rutas = [("/", ""), ("/chequea-el-dato", ""), ("/aciertos", ""), ("/analisis", "")] + [(f"/analisis/{f['slug']}", f["fecha"]) for f in publicos.lista(500)]
        return Response('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
            f"<url><loc>{OFICIAL}{E(r)}</loc>{f'<lastmod>{f}</lastmod>' if f else ''}</url>" for r, f in rutas) + "</urlset>", media_type="application/xml")

    @app.post("/api/chequeo")
    def api_chequeo(p: Dato, request: Request):
        limite(("chequeo_min", ip(request)), 3, 60, "Esperá un minuto y probá de nuevo.")
        limite(("chequeo", ip(request)), 12, 86400, "Por hoy ya revisaste varios datos. Mañana podés seguir.")
        limite(("chequeo", "total"), int(os.getenv("CHEQUEO_TOPE_DIA", "250")), 86400, "Hoy se revisaron muchos datos y llegamos al tope del día. Volvé mañana.")
        try:
            r = chequeo.revisar(p.texto)
        except RuntimeError:
            raise HTTPException(503, "La IA está ocupada. Probá en unos minutos.") from None
        if r.get("error"):
            raise HTTPException(422, r["error"])
        return r

    @app.get("/api/aciertos")
    def api_aciertos(plazo: str = "1s"):
        return aciertos.resumen(plazo)

    @app.post("/api/visita")
    def visita(v: Visita, request: Request):
        """Una por día, por conexión y por origen."""
        o = origen.limpio(v.de)
        if db.contar_intento(f"visita|{ip(request)}|{o}", 86400) == 1 and db.contar_intento(f"visitas|{ip(request)}", 86400) <= 8:
            origen.sumar(o, "visitas")
        return {"ok": True}

    @app.get("/api/portafolio/dividendos")
    def api_dividendos(request: Request):
        from . import dividendos
        return dividendos.de_cartera(valuar_cartera(requiere_sesion(request)))

    if os.getenv("TA_SIN_PRECALENTAR") != "1":
        threading.Thread(target=_reloj, daemon=True).start()
