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

from fastapi import HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import aciertos, db, origen, chequeo, publicos

LOG = logging.getLogger(__name__)
AR = dt.timezone(dt.timedelta(hours=-3))
OFICIAL = "https://tradingagents-ar.onrender.com"
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
E = html.escape


RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _archivo(nombre: str) -> str:
    """Con la fecha del archivo en el link: al publicar una versión nueva, nadie se queda con la vieja guardada."""
    try:
        return f"/static/{nombre}?v={int(os.path.getmtime(os.path.join(RAIZ, 'static', nombre)))}"
    except OSError:
        return f"/static/{nombre}"


def fecha_larga(iso: str) -> str:
    d = dt.date.fromisoformat(iso[:10])
    return f"{d.day} de {MESES[d.month - 1]} de {d.year}"


def pagina(titulo: str, descripcion: str, cuerpo: str, ruta: str, de: str, prueba: bool, js: str = "") -> HTMLResponse:
    menu = "".join(f'<a href="{u}"{" class=on aria-current=page" if ruta.startswith(u) else ""}>{t}</a>' for u, t in (("/chequea-el-dato", "Chequeá el dato"), ("/analisis", "Análisis del día"), ("/aciertos", "Aciertos")))
    return HTMLResponse(f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(titulo)}</title><meta name="description" content="{E(descripcion)}"><link rel="canonical" href="{OFICIAL}{E(ruta)}">{'<meta name="robots" content="noindex">' if prueba else ''}
<meta property="og:title" content="{E(titulo)}"><meta property="og:description" content="{E(descripcion)}"><meta property="og:type" content="website"><meta property="og:url" content="{OFICIAL}{E(ruta)}"><meta property="og:locale" content="es_AR">
<link rel="stylesheet" href="{_archivo('paginas.css')}"></head><body data-de="{de}"><a class="saltar" href="#cuerpo">Ir al contenido</a>
<header><a class="marca" href="/?de={de}"><span>TA</span>TradingAgents AR</a><nav aria-label="Páginas">{menu}</nav></header>
<main id="cuerpo">{cuerpo}</main>
<footer>Información general y experimental. No es asesoramiento financiero ni una recomendación de compra o venta. Los datos pueden tener demoras o errores.<br><a href="/terminos">Términos</a> · <a href="/privacidad">Privacidad</a></footer>
<script src="{_archivo('paginas.js')}" defer></script>{f'<script src="{_archivo(js)}" defer></script>' if js else ""}</body></html>""", headers={"cache-control": "public, max-age=60"})


def boton(texto: str, a: str) -> str:
    return f'<a class="btn" href="{E(a)}">{E(texto)}</a>'


CLASE = {"COMPRAR": "si", "MANTENER": "medio", "VENDER": "no"}


def _cartel(d: str) -> str:
    return f'<b class="cartel {CLASE.get(d, "medio")}">{E(d or "")}</b>'


PLANES = '<p class="planes">Con una cuenta podés analizar cualquier activo y seguir tu cartera. <a href="/?de={de}#lp-planes">Ver los planes</a></p>'


def html_chequeo() -> str:
    return """<h1>Chequeá el dato</h1><p class="lead">Pegá el dato que te pasaron. Lo comparamos con los números reales y te decimos qué tiene de cierto.</p>
<form id="fp" class="card"><label for="dato">¿Qué te dijeron?</label><textarea id="dato" maxlength="400" rows="3" required aria-describedby="ep" placeholder="Apple subió 50% este año"></textarea>
<button class="btn" id="bp">Revisar el dato</button><p class="err" id="ep" role="alert"></p>
<div class="ej" aria-label="Ejemplos"><button type="button">Nvidia subió 50% en el último mes</button><button type="button">Tesla está regalada y va a explotar</button><button type="button">Coca-Cola paga dividendos</button><button type="button">El dólar blue subió 15% este año</button></div>
<p class="nota">No guardamos lo que escribís. Sirve para acciones, CEDEARs, ETFs, criptos, dólar, inflación y riesgo país.</p></form><section id="rp" aria-live="polite" tabindex="-1"></section>
<details class="card"><summary>Cómo lo revisamos</summary><ul><li>Las cuentas las hace el programa con precios y balances publicados. La IA solo ayuda a separar opiniones, rumores y pronósticos: nunca lee el número ni decide si algo es verdadero.</li>
<li>Miramos también el número. Si te dicen «subió 50%» y subió 2%, es falso.</li>
<li>Si dice «30%», aceptamos medio punto de diferencia, que es redondear, o 2% del número si es grande. Si dice «cerca de», un punto o 10% del número. En «más de», «menos de» y «como máximo» no hay margen. «Exactamente» se mira hasta el último decimal que escribas.</li><li>Primero miramos para qué lado se movió. Si subió, «bajó menos de 10%» es falso.</li><li>Las ventas y las ganancias pueden ser del trimestre, de 12 meses o del año cerrado. Si no lo dice y el resultado cambia, te preguntamos.</li>
<li>Los pronósticos, los rumores y las opiniones no se pueden verificar, aunque suenen razonables.</li><li>Si falta el período o la moneda, o no entendemos la frase, te preguntamos antes de contestar.</li></ul></details>""" + PLANES.format(de="chequeo")


def html_aciertos() -> str:
    return f"""<h1>Aciertos</h1><p class="lead">Anotamos lo que dice la página después de cada cierre y miramos qué hizo el precio. Con los errores incluidos.</p>
<div id="aviso" role="status"></div>
<div class="filtros card"><div class="subtabs" id="pl" role="group" aria-label="Plazo"></div>
<div class="fila2"><label>Activo <select id="fa"><option value="">Los {len(aciertos.LISTA)}</option></select></label><label>Versión del puntaje <select id="fv"></select></label><a class="btn2" id="csv" href="/api/aciertos.csv" download>Bajar el registro (CSV)</a></div></div>
<section id="ra" aria-live="polite"><p class="nota">Cargando…</p></section>
<section class="card"><h2>Cuatro cosas distintas</h2><dl class="cuatro"><dt>Evidencia histórica</dt><dd>Cuánto se puede mover un precio lo probamos con 334 empresas de EE.UU., calibrando con 2010 a 2018 y probando con 2019 a 2026. Sirvió para el rango, no para los carteles. Son empresas que siguen existiendo: las que quebraron no están, y eso mejora los números.</dd>
<dt>Prueba con el pasado (backtest)</dt><dd>En nuestras pruebas no pudimos demostrar que carteles de este tipo elijan mejor que el azar.</dd>
<dt>Simulación</dt><dd>La curva de esta página: qué habría pasado siguiendo los carteles ya anotados, con una regla fija y costos. Nadie operó esa plata.</dd>
<dt>Validación en vivo</dt><dd>Los registros de esta página. Es lo único que cuenta como prueba, y recién empieza.</dd></dl></section>
<section class="card"><h2>Cómo lo medimos</h2><ul><li>Son siempre los mismos {len(aciertos.LISTA)} activos, elegidos antes de empezar. Se anotan todos, todos los días de mercado, salga lo que salga.</li>
<li>Se anota después de las 19:30, con el cierre de ese día, la hora y la versión. Si un activo no se pudo evaluar, queda escrito por qué. No completamos días pasados: los que faltan bajan la cobertura.</li>
<li>El cartel sale cuando el mercado ya cerró, así que nadie pudo comprar a ese precio. El resultado se mide desde la apertura siguiente hasta el cierre del último día del plazo. Ese día sale del calendario de la bolsa de Nueva York: si falta un precio, no usamos el de otro día.</li>
<li>Lo anotado no se cambia. Si la fuente cambia un precio viejo, solo lo pasamos a otra escala cuando un split figura en el calendario de Nasdaq o en un balance oficial. Si no, ese caso queda como «no evaluable».</li>
<li>Cada señal lleva una huella que resume todo lo que se anotó: activo, hora, precio, rango, puntaje y datos. Con el CSV se puede rehacer.</li>
<li>COMPRAR acierta si el precio subió. VENDER acierta si bajó. MANTENER no suma ni resta, pero aparece en todas las tablas.</li>
<li>El resultado es la variación del precio en dólares, sin dividendos ni costos. Los dividendos van aparte y, si no se conocen, se dice: no se cuentan como cero. Acertar la dirección no es lo mismo que ganar plata.</li>
<li>Las señales de días seguidos miran casi los mismos días, y los activos se mueven juntos. Por eso el margen de error se calcula con bloques de días enteros y no como si cada señal fuera independiente. Además, como miramos seis plazos a la vez, para decir «le gana» pedimos un margen más exigente.</li>
<li>Antes de {aciertos.MINIMO} casos no mostramos porcentajes. Antes de 10 períodos completos que no se pisan no mostramos margen de error.</li></ul>
<h3>La regla de la simulación</h3><ul><li>La plata se divide en {len(aciertos.LISTA)} partes iguales, una por activo.</li><li>COMPRAR: se compra esa parte. VENDER: se vende y queda en efectivo, sin interés. MANTENER: no se toca. Nunca se apuesta a la baja.</li>
<li>El cartel sale después del cierre, así que se opera en la apertura siguiente.</li><li>Cada compra o venta paga {str(aciertos.COSTO_LADO * 100).replace(".", ",")}% (comisión y diferencia entre puntas, un supuesto).</li></ul>
<p class="nota">Que algo haya funcionado antes no quiere decir que vuelva a funcionar.</p></section>""" + PLANES.format(de="aciertos")


def _num(x, nd: int = 2) -> str:
    return f"{x:,.{nd}f}".replace(",", " ").replace(".", ",").replace(" ", ".")


def _pct(x, nd: int = 1) -> str:
    x = round(x, nd) or 0.0
    return ("+" if x > 0 else "") + _num(x, nd) + "%"


def _precio(x: float, moneda: str) -> str:
    return f"{moneda} {_num(x, 4 if abs(x) < 5 else 2)}"


def _rango(y: dict, m: str) -> str:
    r = y.get("rango") or {}
    return f"<span class=nw>{_precio(r['bajo'], m)}</span> a <span class=nw>{_precio(r['alto'], m)}</span>" if r.get("bajo") and r.get("alto") else "–"


def _hora_ar(iso: str) -> str:
    try:
        d = dt.datetime.fromisoformat(iso).astimezone(AR)
    except ValueError:
        return ""
    return f"{d:%d/%m/%Y} a las {d:%H:%M}"


def _d(iso: str) -> str:
    return f"{dt.date.fromisoformat(iso[:10]):%d/%m/%Y}"


def html_lista(filas: list, buscar: str = "", proximos: list | None = None) -> str:
    def una(f):
        fi = json.loads(f["ficha"]) if f.get("ficha") else None
        p = (fi or {}).get("plazos", {}).get((fi or {}).get("plazo"))
        cola = f'<small>a {E(p["nombre"])} · {p["puntaje"]} de 100</small>' if p else ""
        return (f'<a class="card fila" href="/analisis/{E(f["slug"])}"><div><small>{fecha_larga(f["fecha"])}</small><h2>{E(f["nombre"])} <span>{E(f["ticker"])}</span></h2>'
                f'<p>{E((f["resumen"] or "")[:170])}{"…" if len(f["resumen"] or "") > 170 else ""}</p></div><div class="der">{_cartel(f["decision"])}{cola}</div></a>')
    vacio = (f'<div class="card"><p>No hay ningún análisis de «{E(buscar)}» todavía. <a href="/analisis">Ver todos</a></p></div>' if buscar else '<div class="card"><p>El primero sale el próximo día de mercado a la mañana.</p></div>')
    busca = f'<form class="busca" role="search" action="/analisis"><label class="oculto" for="q">Buscar un activo</label><input id="q" name="buscar" value="{E(buscar)}" maxlength="40" placeholder="Buscar: Apple, GGAL…"><button class="btn2">Buscar</button></form>'
    sig = "".join(f"<li><b>{_d(d)[:5]}</b> {E(n)}</li>" for d, n in (proximos or []))
    return ('<h1>Análisis del día</h1><p class="lead">Un activo por día de mercado, abierto para todos. No hace falta registrarse.</p>' + busca
            + ("".join(map(una, filas)) or vacio) + (f'<section class="card"><h2>Los que siguen</h2><ul class="sig">{sig}</ul><p class="nota">El orden está fijado de antemano: no elegimos los que vienen bien.</p></section>' if sig else "")
            + boton("Analizar el que yo quiera", "/?v=analizar&de=analisis") + PLANES.format(de="analisis"))


def _motivos(titulo: str, xs: list) -> str:
    if not xs:
        return f"<div><h3>{titulo}</h3><p class=nota>Nada que se destaque.</p></div>"
    return f"<div><h3>{titulo}</h3><ul>" + "".join(f"<li><b>{E(str(x.get('que', '')))}</b> {E(str(x.get('porque', '')))}</li>" for x in xs[:3]) + "</ul></div>"


def _link(x: dict) -> str:
    u = str(x.get("link") or "")
    return f'<a href="{E(u)}" target="_blank" rel="noopener nofollow">{E(x["fuente"])}</a>' if u.startswith("https://") else E(x["fuente"])


def _seguimiento(p: dict, f: dict) -> str:
    from .agentes.puntaje import PLAZOS
    if not f.get("operable"):                 # publicadas antes de medir desde la apertura siguiente
        return ""
    filas = ""
    for k, x in f["plazos"].items():
        r = p["resultados"].get(k)
        if r and r["final_pct"] is not None:
            bien = aciertos._bien(x["decision"], r["final_pct"])
            como = "" if bien is None else '<span class="si">Acertó</span>' if bien else '<span class="no">Erró</span>'
            v = f"{E(NOMBRE_VARA.get(r['vara'], r['vara']))} {_pct(r['vara_pct'])}" if r["vara_pct"] is not None else "sin dato"
            filas += f"<tr><td class=nw>{E(x['nombre'])}</td><td>{_cartel(x['decision'])}</td><td>{_d(r['cierre'])}</td><td>{_pct(r['final_pct'])}</td><td>{v}</td><td>{como}</td></tr>"
        elif r and r["traba"]:
            filas += f"<tr><td class=nw>{E(x['nombre'])}</td><td>{_cartel(x['decision'])}</td><td colspan=4 class=mut>No evaluable: {E(r['traba'])}</td></tr>"
        else:
            n = PLAZOS[k][1] if k in PLAZOS else 0
            filas += f"<tr><td class=nw>{E(x['nombre'])}</td><td>{_cartel(x['decision'])}</td><td colspan=4 class=mut>Pendiente: {'al cierre de esa rueda' if n == 1 else f'al cierre de la rueda {n}'}</td></tr>"
    ap = next((r["entrada"] for r in p["resultados"].values() if r.get("entrada")), None)
    entrada = f", {_precio(ap, f['moneda'])}" if ap else ""
    avisos = "".join(f'<p class="nota">{E(a)}</p>' for a in sorted({r["aviso"] for r in p["resultados"].values() if r.get("aviso")}))
    return f"""<section class="card ancho" id="resultado"><h2>Qué pasó después</h2><p class="nota arriba">El análisis se hizo con {_precio(f['precio'], f['moneda'])}, un precio que ya había pasado. Por eso el resultado se mide desde la primera apertura después de publicarlo: la del {_d(f['operable'])}{entrada}. La señal que anotamos después de cada cierre es otra y está en <a href="/aciertos?ticker={E(p['ticker'])}">Aciertos</a>.</p>
<table><tr><th>Plazo</th><th>Decía</th><th>Fecha</th><th>El precio</th><th>Referencia</th><th></th></tr>{filas}</table>{avisos}</section>"""


NOMBRE_VARA = {"SPY": "S&P 500", "ARGT": "Acciones argentinas (ARGT)"}


def _navegar(p: dict) -> str:
    L = [f'<a rel="prev" href="/analisis/{E(x["slug"])}">← {E(x["nombre"])}<small>{_d(x["fecha"])}</small></a>' if (x := p.get("antes")) else "<span></span>",
         f'<a rel="next" href="/analisis/{E(x["slug"])}">{E(x["nombre"])} →<small>{_d(x["fecha"])}</small></a>' if (x := p.get("despues")) else "<span></span>"]
    return f'<nav class="vecinos" aria-label="Otros análisis">{"".join(L)}</nav>'


def html_uno(p: dict) -> str:
    f = p["ficha"]
    n, t = E(p["nombre"]), E(p["ticker"])
    if not f:
        return _html_viejo(p, n, t)
    k = f["plazo"] if f["plazo"] in f["plazos"] else list(f["plazos"])[-1]
    x, m = f["plazos"][k], f["moneda"]
    s = x.get("simple") or {}
    cierre = f"precio de las {_hora_ar(f.get('leido') or f['generado'])[-5:]} del {_d(f['dato_del'])}, con el mercado abierto" if f["abierto"] else f"cierre del {_d(f['dato_del'])}"
    cambios = "".join(f"<div><b class={'si' if v > 0 else 'no' if v < 0 else 'mut'}>{_pct(v)}</b><span>{q}</span></div>" for c, q in (("1d", "último día"), ("1m", "30 días"), ("ytd", "en el año"), ("1a", "12 meses")) if (v := f["cambios"].get(c)) is not None)
    filas = "".join(f"<tr><td class=nw>{E(y['nombre'])}</td><td>{_cartel(y['decision'])}</td><td>{y['puntaje']} de 100</td><td>{_rango(y, m)}</td></tr>" for y in f["plazos"].values())
    v, rg, nu = f.get("dividendos"), f.get("riesgo") or {}, f.get("numeros")
    div = f'<section class="card div"><h2>💸 {E(v["titulo"])}</h2><p>{E(v["texto"])}</p><p class="nota">{E(v["ojo"])}</p></section>' if v else ""
    riesgos = "".join(f"<li><b>{E(str(y['nombre']))}: {E(str(y['valor']))}.</b> {E(str(y['porque']))}</li>" for y in (rg.get("datos") or [])[:6])
    eventos = "".join(f"<li><b>{E(y['que'])}.</b> {E(y['porque'])}</li>" for y in f["eventos"])
    numeros = (f'<section class="card ancho"><h2>{E(nu["titulo"])}</h2><table>' + "".join(f"<tr><td>{E(a)}</td><td>{E(b)}</td></tr>" for a, b in nu["filas"]) + f'</table><p class="nota">{E(nu["fecha"])}. {E(" ".join(nu["ojo"]))}</p></section>') if nu else ""
    fuentes = "".join(f"<li>{E(y['dato'])}: {_link(y)}, {E(y['fecha'])}</li>" for y in f["fuentes"])
    como = "Los números y el cartel los calcula el programa. La IA solo escribió la explicación." if f["ia"] else "Hecho solo con números: esta vez no participó la IA."
    texto = f["resumen"] if f["ia"] and f["resumen"] else s.get("texto") or f["resumen"]
    datos = json.dumps({"serie": f["serie"], "moneda": m, "nombre": p["nombre"], "ticker": p["ticker"], "decision": x["decision"], "plazo": x["nombre"], "puntaje": x["puntaje"], "fecha": _d(p["fecha"]), "precio": _precio(f["precio"], m), "dato": cierre,
                        "favor": [str(y.get("que", "")) for y in (s.get("favor") or [])[:2]], "contra": [str(y.get("que", "")) for y in (s.get("contra") or [])[:2]]}, ensure_ascii=False).replace("<", "\\u003c")
    pedir = boton(f"Analizar {p['nombre']} hoy", f"/?v=analizar&t={p['ticker']}&de=analisis")
    completo = f'<a class="btn2" href="/?r={E(p["analisis"])}&de=analisis">Leer el informe completo</a>' if f["ia"] and p["datos"] else ""
    return f"""<p class="migas"><a href="/analisis">Análisis del día</a> · {fecha_larga(p['fecha'])}</p><h1>{n} <span class="tk">{t}</span></h1>
<p class="meta">Publicado el {_hora_ar(f['generado'])} (hora argentina). Precio de referencia: {cierre}. {E(f['sin_mercado'])}</p>
<section class="card grande"><div class="arriba2"><div><small>A {E(x['nombre'])}</small>{_cartel(x['decision'])}</div><div class="px"><b>{_precio(f['precio'], m)}</b><small>{E(f['simbolo'])}</small></div></div>
<div class="barra" role="img" aria-label="Puntaje {x['puntaje']} de 100"><i style="left:{x['puntaje']}%"></i></div><div class="escala"><span>0 vender</span><span>puntaje {x['puntaje']}</span><span>100 comprar</span></div>
<p>{E(str(texto or ''))}</p><p class="nota">{como}</p></section>{div}
<section class="card"><h2>El precio</h2><div class="cambios">{cambios}</div><div id="graf" class="graf"></div><p class="nota">Variación del precio en {'dólares' if m != '$' else 'pesos'}, sin dividendos.</p></section>
<section class="card dos">{_motivos("A favor", s.get("favor") or [])}{_motivos("En contra", s.get("contra") or [])}</section>
<section class="card ancho"><h2>En cada plazo</h2><table><tr><th>Plazo</th><th>Cartel</th><th>Puntaje</th><th>Dónde puede estar el precio</th></tr>{filas}</table>
<p class="nota">El puntaje ordena los datos de hoy: tendencia, empresa, precio y contexto. No predice el futuro. El rango dice cuánto suele moverse, no para dónde va: la mayoría de las veces el precio termina adentro.</p></section>
{_seguimiento(p, f)}
{f'<section class="card"><h2>Riesgo: {E(str(rg["nivel"]).lower())}</h2><ul>{riesgos}</ul></section>' if riesgos else ''}
{f'<section class="card"><h2>Lo que viene</h2><ul>{eventos}</ul></section>' if eventos else ''}
{numeros}
<section class="card"><h2>De dónde salen los datos</h2><ul>{fuentes or '<li>Yahoo Finance.</li>'}</ul><p class="nota">Versión del puntaje: {E(str(f['version']))}. Este análisis queda como se publicó: después solo se le agrega el resultado.</p></section>
<div class="cta">{pedir}{completo}<button class="btn2" type="button" data-compartir="{n} ({t}): qué dicen los datos hoy">Compartir</button><button class="btn2" type="button" id="img">Descargar imagen</button></div>
{_navegar(p)}{PLANES.format(de="analisis")}<script type="application/json" id="ficha">{datos}</script>"""


def _html_viejo(p: dict, n: str, t: str) -> str:
    """Los que se publicaron antes de guardar la ficha: se muestran con lo que quedó guardado, sin completar nada."""
    d = p["datos"]["decision"]
    pl = d["plazos"]
    k = d.get("plazo") if d.get("plazo") in pl else list(pl)[-1]
    s = pl[k].get("simple") or {}
    filas = "".join(f"<tr><td>{E(x['nombre'])}</td><td>{_cartel(x['decision'])}</td><td>{int(x['puntaje'])} de 100</td></tr>" for x in pl.values())
    v = d.get("dividendos")
    div = f'<section class="card div"><h2>💸 {E(v["titulo"])}</h2><p>{E(v["texto"])}</p><p class="nota">{E(v["ojo"])}</p></section>' if v else ""
    return f"""<p class="migas"><a href="/analisis">Análisis del día</a> · {fecha_larga(p['fecha'])}</p><h1>{n} <span class="tk">{t}</span></h1>
<section class="card grande"><small>A {E(pl[k]['nombre'])}</small>{_cartel(pl[k]['decision'])}<p>{E(str(s.get('texto') or d.get('resumen') or ''))}</p></section>{div}
<section class="card dos">{_motivos("A favor", s.get("favor") or [])}{_motivos("En contra", s.get("contra") or [])}</section>
<section class="card"><h2>En cada plazo</h2><table><tr><th>Plazo</th><th>Cartel</th><th>Puntaje</th></tr>{filas}</table>
<p class="nota">El puntaje ordena los datos de hoy: tendencia, empresa, precio y contexto. No predice el futuro. Este análisis es anterior a que guardáramos el precio y las fechas, por eso no le seguimos el resultado.</p></section>
<div class="cta">{boton(f"Pedir el informe de {p['nombre']}", f"/?v=analizar&t={p['ticker']}&de=analisis") if p['datos'].get("solo_numeros") else boton("Ver el informe completo", f"/?r={p['analisis']}&de=analisis")}<button class="btn2" type="button" data-compartir="{n} ({t}): qué dicen los datos hoy">Compartir</button></div>{_navegar(p)}"""


class Dato(BaseModel):
    texto: str = Field(min_length=8, max_length=chequeo.MAXIMO)


class Visita(BaseModel):
    de: str = Field("", max_length=60)


def _reloj():
    """Los carteles de aciertos después de cada cierre y el análisis abierto a la mañana."""
    try:
        aciertos.activar()                 # desde ahora, lo que no se anote cuenta como falta
    except Exception:  # noqa: BLE001
        LOG.exception("aciertos: no se pudo activar la versión")
    time.sleep(150)
    while True:
        for nombre, f in (("aciertos", aciertos.tarea), ("publico", publicos.tarea), ("seguimiento", lambda: f"{n} resultados" if (n := publicos.seguir()) else "no toca")):
            try:
                r = f()
                if r not in ("ya estaba", "mercado abierto", "no toca", "sin más intentos"):
                    print(f"[{nombre}] {r}", flush=True)
            except Exception:  # noqa: BLE001
                LOG.exception("%s: falló", nombre)
        time.sleep(1200)


def proximos(cuantos: int = 5) -> list:
    from .datos import ruedas
    from .instrumentos import resolver_analisis
    hoy = dt.datetime.now(AR).date()
    dias = [d for d in ruedas.entre(hoy + dt.timedelta(days=0 if not publicos.lista(1) or publicos.lista(1)[0]["fecha"] < hoy.isoformat() else 1), hoy + dt.timedelta(days=14)) if d >= publicos.INICIO][:cuantos]
    return [(d.isoformat(), aciertos.nombre_corto(resolver_analisis(publicos.de_que_toca(d)))) for d in dias]


def register(app, email_sesion, requiere_sesion, limite, ip, valuar_cartera):
    def prueba(request: Request) -> bool:
        return "tradingagents-ar.onrender.com" != (request.url.hostname or "")

    @app.get("/chequea-el-dato", response_class=HTMLResponse)
    def v_chequeo(request: Request):
        return pagina("Chequeá el dato que te pasaron", "Pegá el dato de bolsa que te pasaron y mirá qué tiene de cierto, con números reales. Gratis y sin registrarte.", html_chequeo(), "/chequea-el-dato", "chequeo", prueba(request), "p_chequeo.js")

    @app.get("/aciertos", response_class=HTMLResponse)
    def v_aciertos(request: Request):
        return pagina("Aciertos y errores | TradingAgents AR", "Qué cartel mostramos y qué hizo el precio después, con los errores incluidos.", html_aciertos(), "/aciertos", "aciertos", prueba(request), "p_aciertos.js")

    @app.get("/analisis", response_class=HTMLResponse)
    def v_lista(request: Request, buscar: str = Query("", max_length=40)):
        buscar = " ".join(buscar.split())
        return pagina("Análisis del día | TradingAgents AR", "Un activo por día, explicado en simple y abierto para todos: CEDEARs, acciones argentinas y ETFs.", html_lista(publicos.lista(60, buscar), buscar, [] if buscar else proximos()), "/analisis", "analisis", prueba(request))

    @app.get("/analisis/{slug}", response_class=HTMLResponse)
    def v_uno(slug: str, request: Request):
        p = publicos.uno(slug) if re.fullmatch(r"[a-z0-9\-]{5,90}", slug) else None
        if not p:
            raise HTTPException(404, "Ese análisis no está.")
        return pagina(f"{p['nombre']} ({p['ticker']}): análisis del {fecha_larga(p['fecha'])}", (p["resumen"] or "")[:155], html_uno(p), f"/analisis/{slug}", "analisis", prueba(request), "p_analisis.js")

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
    def api_aciertos(plazo: str = Query("1s", max_length=4), ticker: str = Query("", max_length=12), version: str = Query("", max_length=40)):
        return aciertos.resumen(plazo, ticker.upper() or None, version or None)

    @app.get("/api/aciertos.csv")
    def csv_aciertos(request: Request, plazo: str = Query("", max_length=4), ticker: str = Query("", max_length=12), version: str = Query("", max_length=40)):
        limite(("aciertos_csv", ip(request)), 20, 3600, "Ya lo bajaste varias veces. Probá en un rato.")
        return Response("\ufeff" + aciertos.en_csv(plazo or None, ticker.upper() or None, version or None), media_type="text/csv; charset=utf-8",
                        headers={"content-disposition": f'attachment; filename="aciertos-tradingagents-{aciertos.hoy()}.csv"'})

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
