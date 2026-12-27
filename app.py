"""Servidor web de TradingAgents-AR.

  GET  /                    página
  GET  /api/config          configuración pública (si pide código, sugerencias)
  POST /api/analizar        {ticker, tipo, email, clave} -> {id}
  GET  /api/estado/{id}     progreso y, al terminar, el resultado completo
  GET  /api/reporte/{id}    resultado guardado (para el link del mail)

Variables de entorno (en Hugging Face: Settings -> Variables and secrets):
  TA_PROVEEDOR, ANTHROPIC_API_KEY / OPENAI_API_KEY / GEMINI_API_KEY, TA_MODELO_RAPIDO, TA_MODELO_PROFUNDO
  BREVO_API_KEY, MAIL_REMITENTE           -> envío de mails
  APP_CLAVE                               -> código de acceso (recomendado: protege tus créditos)
  MAX_ANALISIS_DIA (30), PUBLIC_URL       -> límite diario y URL pública para el link del mail
"""
from __future__ import annotations

import datetime as dt
import math
import json

import numpy as np
import pandas as pd
import os
import re
import secrets
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict


class PedidoBase(BaseModel):
    """Base de todos los pedidos: NaN o Infinity en un número se rechazan (422) en vez de colarse en cálculos,
    límites (max/min con NaN no acotan) o conversiones a entero (int(inf) → error 500)."""
    model_config = ConfigDict(allow_inf_nan=False)

from tradingagents_ar.agentes import puntaje
from tradingagents_ar import CONFIG
from tradingagents_ar.agentes.grafo import TradingAgentsAR
from tradingagents_ar.instrumentos import CEDEARS, LOCALES_ADR, LOCALES_SIN_ADR, NOMBRES, resolver, resolver_analisis
from tradingagents_ar import quant as quant_mod, quant_envio, mercado_ar
from tradingagents_ar import notificar, reporte_mail
from tradingagents_ar import llm as motor_ia
from tradingagents_ar import db, seguimiento, mapa_calor
from tradingagents_ar.datos.cache import cacheado
from tradingagents_ar import portafolio as cartera
from tradingagents_ar import expectativas as expect

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.getenv("DATA_DIR", "/tmp/reportes")
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG["cache_dir"] = os.getenv("CACHE_DIR", "/tmp/ta_cache")

APP_CLAVE = os.getenv("APP_CLAVE", "")
MAX_DIA = int(os.getenv("MAX_ANALISIS_DIA", "30"))
ETAPAS = ["datos", "analistas", "debate", "trader", "riesgo", "gestor", "final"]

app = FastAPI(title="TradingAgents-AR")


@app.exception_handler(RequestValidationError)
async def _pedido_invalido(request: Request, exc: RequestValidationError):
    """422 sin repetir el valor recibido: un NaN o Infinity enviado no se puede volver a escribir en JSON
    (FastAPI lo devolvía en el detalle y terminaba en error 500)."""
    errores = [{"campo": ".".join(str(x) for x in e.get("loc", ())[1:]), "error": str(e.get("msg", ""))[:200]}
               for e in exc.errors()]
    return JSONResponse({"detail": "Datos inválidos en el pedido.", "errores": errores}, status_code=422)
db.iniciar()
COOKIE = "ta_sesion"


def _email_sesion(request: Request) -> Optional[str]:
    return db.email_de_sesion(request.cookies.get(COOKIE) or request.headers.get("x-sesion"))


def _requiere_sesion(request: Request) -> str:
    e = _email_sesion(request)
    if not e:
        raise HTTPException(401, "Entrá con tu mail para usar esta función.")
    return e


from tradingagents_ar import pagos_mp
pagos_mp.register(app, _requiere_sesion, BASE)

from tradingagents_ar import whatsapp
from tradingagents_ar import suscripciones as planes
planes.register(app, _requiere_sesion, _email_sesion)
from tradingagents_ar import asistente
asistente.register(app, _email_sesion)
whatsapp.register(app, _requiere_sesion, lambda: _wa_contexto())   # _wa_contexto se define al final del archivo
from tradingagents_ar import oficina_wa
oficina_wa.register(app, lambda: _wa_url_base())
from tradingagents_ar import paginas
paginas.register(app, _email_sesion, _requiere_sesion, lambda *a: _limite(*a), lambda r: _ip_cliente(r), lambda e: _valuar_guardada(e))   # se definen más abajo


def _hoy() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).date().isoformat()
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")

TRABAJOS: dict[str, dict] = {}
LOCK = threading.Lock()
POOL = ThreadPoolExecutor(max_workers=int(os.getenv("TRABAJOS_SIMULTANEOS", "2")))
CONTADOR = {"dia": dt.date.today(), "n": 0}
RE_MAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
RE_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9./\-]{0,14}$")


class Pedido(PedidoBase):
    ticker: str
    email: Optional[str] = ""
    tipo: Optional[str] = None
    clave: Optional[str] = ""
    ia: Optional[str] = "auto"
    plazo: Optional[str] = None      # 1d, 1s, 1m, 3m, 6m o 1a (ver agentes/puntaje.py)
    modo: Optional[str] = "rapido"   # "rapido" o "completo" (como el paper)


def _guardar(id_: str, resultado: dict):
    with open(os.path.join(DATA_DIR, f"{id_}.json"), "w", encoding="utf-8") as f:
        json.dump(resultado, f, ensure_ascii=False, default=str)


def _correr(id_: str, ped: Pedido, url_base: str, email_usuario: Optional[str] = None):
    t = TRABAJOS[id_]
    t["estado"] = "corriendo"
    t["inicio"] = time.time()

    def progreso(etapa, texto):
        t["etapa"] = etapa
        t["pasos"].append({"etapa": etapa, "texto": texto, "t": round(time.time() - t["inicio"], 1)})

    try:
        res = seguimiento.analizar_para(email_usuario, ped.ticker, ped.tipo or None, _hoy(), progreso=progreso,
                                        proveedor=ped.ia or None,
                                        modo="completo" if ped.modo == "completo" else "rapido", plazo=ped.plazo)
        res["duracion_seg"] = round(time.time() - t["inicio"], 1)
        id_ = res["id"]
        t["id_reporte"] = id_
        t["resultado"] = res
        progreso("mail", "Enviando el informe por mail")      # sin la dirección: el estado se consulta por ID
        try:
            asunto, cuerpo = reporte_mail.armar(res, f"{url_base}?r={id_}")
            ok, det = notificar.enviar_html(ped.email, asunto, cuerpo)
        except Exception as e:  # noqa: BLE001
            ok, det = False, f"Error al enviar: {e}"
        t["mail"] = {"ok": ok, "detalle": det}
        try:
            r_wa = whatsapp.aviso_analisis(email_usuario, res, f"{url_base}?r={id_}")
            if r_wa:
                t["whatsapp"] = {"ok": r_wa[0], "detalle": r_wa[1]}
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        t["estado"] = "listo"
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        try:
            planes.devolver_analisis(email_usuario)       # si falló, no se descuenta del plan
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        t["estado"] = "error"
        t["error"] = str(e)


@app.get("/")
def inicio():
    return FileResponse(os.path.join(BASE, "static", "index.html"))


@app.get("/api/config")
def config():
    sugerencias = ([{"ticker": k, "tipo": "cedear", "nombre": NOMBRES.get(k, k)} for k in CEDEARS] +
                   [{"ticker": k, "tipo": "local", "nombre": NOMBRES.get(k, k)} for k in list(LOCALES_ADR) + LOCALES_SIN_ADR])
    mock = CONFIG["proveedor"] == "mock"
    return {"requiere_clave": bool(APP_CLAVE), "mock": mock, "sugerencias": sugerencias, "max_dia": MAX_DIA,
            "alfa_experimental": os.getenv("ALFA_LAB_HABILITADO", "1") == "1",
            "ias": [] if mock else motor_ia.disponibles(),
            "ias_todas": [{k: v for k, v in p.items() if k != "mascara"} for p in motor_ia.estado_proveedores()]}


# ------------------------------------------------------------------ panel de IA (claves y ajustes)

ARCHIVO_CLAVES = os.getenv("CLAVES_ARCHIVO", os.path.expanduser("~/.tradingagents_ar.env"))
AJUSTES_PERMITIDOS = {"TA_CALIDAD": ("maxima", "economica"), "TA_ESFUERZO": ("low", "medium", "high")}


class PedidoAdmin(PedidoBase):
    codigo: Optional[str] = ""
    proveedor: Optional[str] = None
    clave: Optional[str] = None
    calidad: Optional[str] = None
    esfuerzo: Optional[str] = None


def _autorizar(request: Request, codigo: Optional[str]):
    if APP_CLAVE:
        if (codigo or "") != APP_CLAVE:
            raise HTTPException(401, "Código de acceso incorrecto.")
    elif (request.client.host if request.client else "") not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "En la página publicada las IA no se configuran desde acá: cargalas en ⚙️ IA de tu Mac y corré publicar.py.")


def _leer_archivo() -> dict:
    d = {}
    if os.path.exists(ARCHIVO_CLAVES):
        with open(ARCHIVO_CLAVES, encoding="utf-8") as f:
            for linea in f:
                if "=" in linea and not linea.strip().startswith("#"):
                    k, v = linea.strip().split("=", 1)
                    d[k.strip()] = v.strip()
    return d


def _guardar_archivo(cambios: dict):
    d = _leer_archivo()
    for k, v in cambios.items():
        if v:
            d[k] = v
        else:
            d.pop(k, None)
    with open(ARCHIVO_CLAVES, "w", encoding="utf-8") as f:
        f.write("# Claves de TradingAgents-AR (no compartir)\n" + "".join(f"{k}={v}\n" for k, v in d.items()))
    try:
        os.chmod(ARCHIVO_CLAVES, 0o600)
    except OSError:
        pass


def _estado_admin():
    return {"proveedores": motor_ia.estado_proveedores(), "calidad": CONFIG.get("calidad"),
            "esfuerzo": CONFIG.get("esfuerzo_razonamiento"), "mock": CONFIG["proveedor"] == "mock",
            "en_servidor_publico": bool(os.getenv("SPACE_ID"))}


@app.post("/api/ia/estado")
def ia_estado(p: PedidoAdmin, request: Request):
    _autorizar(request, p.codigo)
    return _estado_admin()


@app.post("/api/ia/clave")
def ia_clave(p: PedidoAdmin, request: Request):
    _autorizar(request, p.codigo)
    if p.proveedor not in motor_ia.PROVEEDORES:
        raise HTTPException(400, "IA desconocida.")
    var = (motor_ia.PROVEEDORES[p.proveedor]["env"] or ["OLLAMA_URL"])[0]
    valor = (p.clave or "").strip().strip('"').strip("'")
    if valor and (len(valor) > 400 or any(c.isspace() for c in valor)):
        raise HTTPException(400, "La clave no parece válida (tiene espacios o es demasiado larga).")
    _guardar_archivo({var: valor})
    for v in motor_ia.PROVEEDORES[p.proveedor]["env"] or ["OLLAMA_URL"]:
        os.environ.pop(v, None)
    if valor:
        os.environ[var] = valor
        if CONFIG["proveedor"] == "mock":
            CONFIG["proveedor"] = "auto"
    motor_ia.olvidar_modelos(p.proveedor)
    return _estado_admin()


@app.post("/api/ia/probar")
def ia_probar(p: PedidoAdmin, request: Request):
    _autorizar(request, p.codigo)
    if p.proveedor not in motor_ia.PROVEEDORES:
        raise HTTPException(400, "IA desconocida.")
    return motor_ia.probar(p.proveedor)


@app.post("/api/ia/ajustes")
def ia_ajustes(p: PedidoAdmin, request: Request):
    _autorizar(request, p.codigo)
    cambios = {}
    if p.calidad in AJUSTES_PERMITIDOS["TA_CALIDAD"]:
        CONFIG["calidad"] = p.calidad
        cambios["TA_CALIDAD"] = p.calidad
    if p.esfuerzo in AJUSTES_PERMITIDOS["TA_ESFUERZO"]:
        CONFIG["esfuerzo_razonamiento"] = p.esfuerzo
        cambios["TA_ESFUERZO"] = p.esfuerzo
    if cambios:
        _guardar_archivo(cambios)
    return _estado_admin()


def _detectar_tipo(t: str) -> Optional[str]:
    """Si el ticker no es de BYMA ni un futuro, pero es una acción o cripto del exterior conocida, se analiza afuera.
    Lo que ya funcionaba (CEDEARs, acciones locales, futuros) no cambia."""
    from tradingagents_ar import instrumentos as I
    if "/" in t or t in I.CEDEARS or t in I.LOCALES_ADR or t in I.LOCALES_SIN_ADR:
        return None
    try:
        from tradingagents_ar import renta_fija
        if renta_fija.clasificar(t):
            return "bono"
    except Exception:  # noqa: BLE001
        pass
    try:
        from tradingagents_ar import mercado_ar
        if t in (mercado_ar._live("arg_cedears") or {}) or t in (mercado_ar._live("arg_stocks") or {}):
            return None
    except Exception:  # noqa: BLE001
        return None
    sim = I.simbolo_exterior(t)
    if "." in t or "-" in t or I.nombre_exterior(sim) != sim:
        return "exterior"
    return None


@app.post("/api/analizar")
def analizar(ped: Pedido, request: Request):
    ped.ticker = ped.ticker.strip().upper().replace(".BA", "")
    ped.email = (ped.email or "").strip()
    email_usuario = _email_sesion(request)
    if APP_CLAVE and not email_usuario and (ped.clave or "") != APP_CLAVE:
        raise HTTPException(401, "Código de acceso incorrecto.")
    if planes.activas() and not email_usuario:
        raise HTTPException(401, "Entrá con tu mail para pedir análisis con IA.")
    if email_usuario and not ped.email:
        ped.email = email_usuario
    if not RE_MAIL.match(ped.email or ""):
        raise HTTPException(400, "El mail no parece válido.")
    if not RE_TICKER.match(ped.ticker):
        raise HTTPException(400, "Ticker inválido.")
    if ped.tipo not in (None, "", "cedear", "local", "futuro", "exterior", "bono"):
        raise HTTPException(400, "Tipo inválido.")
    if ped.plazo not in (None, "", "venc", *puntaje.PLAZOS):
        raise HTTPException(400, "Plazo inválido.")
    if not ped.tipo:
        ped.tipo = _detectar_tipo(ped.ticker)
    url_base = os.getenv("PUBLIC_URL") or str(request.base_url)
    return _encolar(ped, email_usuario, url_base.rstrip("/") + "/")


def _encolar(ped: Pedido, email_usuario: Optional[str], url_base: str) -> dict:
    """Controla la IA y los límites, y pone el análisis en cola. La usan la página y el bot de WhatsApp."""
    if CONFIG["proveedor"] == "mock":
        ped.ia = "mock"
    else:
        validas = ["auto"] + [p["id"] for p in motor_ia.disponibles()]
        if (ped.ia or "auto") not in validas:
            raise HTTPException(400, "Esa IA no está configurada en el servidor.")
        if len(validas) == 1:
            raise HTTPException(409, "Esta versión no tiene ninguna IA configurada: no se puede pedir un análisis.")
    planes.consumir_analisis(email_usuario)      # límite mensual del plan (solo con los planes activos)
    try:
        with LOCK:
            hoy = dt.date.today()
            if CONTADOR["dia"] != hoy:
                CONTADOR.update(dia=hoy, n=0)
            if CONTADOR["n"] >= MAX_DIA:
                raise HTTPException(429, f"Se alcanzó el límite de {MAX_DIA} análisis por día.")
            CONTADOR["n"] += 1
            en_curso = sum(1 for t in TRABAJOS.values() if t["estado"] in ("en_cola", "corriendo"))
            if en_curso >= 6:
                raise HTTPException(429, "Hay muchos análisis en curso. Probá en unos minutos.")
        inst = resolver_analisis(ped.ticker, ped.tipo or None)
    except Exception:
        planes.devolver_analisis(email_usuario)
        raise
    id_ = uuid.uuid4().hex       # 128 bits: el ID funciona como enlace para compartir, no tiene que ser adivinable
    TRABAJOS[id_] = {"estado": "en_cola", "etapa": None, "pasos": [], "ticker": inst.ticker,
                     "tipo": inst.tipo, "creado": time.time()}
    POOL.submit(_correr, id_, ped, url_base, email_usuario)
    return {"id": id_, "ticker": inst.ticker, "tipo": inst.tipo}


@app.get("/api/estado/{id_}")
def estado(id_: str, desde: int = 0):
    t = TRABAJOS.get(id_)
    if not t:
        raise HTTPException(404, "No encontré ese análisis (puede que el servidor se haya reiniciado).")
    out = {k: t.get(k) for k in ("estado", "etapa", "ticker", "tipo", "error", "id_reporte")}
    m = t.get("mail")
    out["mail"] = ({"ok": m.get("ok"), "detalle": "" if m.get("ok") else "revisá la dirección o probá más tarde"}
                   if m else None)        # sin la dirección ni el error crudo del proveedor de mail
    out["pasos"] = t["pasos"][desde:]
    out["n_pasos"] = len(t["pasos"])
    out["segundos"] = round(time.time() - t.get("inicio", time.time()), 1) if t.get("inicio") else 0
    if t["estado"] == "listo":
        out["resultado"] = t["resultado"]
    return JSONResponse(json.loads(json.dumps(out, default=str)))


@app.get("/api/reporte/{id_}")
def reporte(id_: str):
    if not re.match(r"^(?:[a-f0-9]{14}|[a-f0-9]{32})$", id_):
        raise HTTPException(404)
    try:
        guardado = db.leer_analisis(id_)
    except Exception:  # noqa: BLE001
        guardado = None
    if guardado:
        return JSONResponse(json.loads(json.dumps(guardado, default=str)))
    ruta = os.path.join(DATA_DIR, f"{id_}.json")
    if not os.path.exists(ruta):
        raise HTTPException(404, "El informe ya no está en el servidor (se borra cuando se reinicia). Lo tenés en tu mail.")
    with open(ruta, encoding="utf-8") as f:
        return JSONResponse(json.load(f))


@app.get("/salud")
def salud():
    return {"ok": True}


# ================================================================== LOGIN POR MAIL

class PedidoLogin(PedidoBase):
    email: str
    codigo: Optional[str] = None
    de: Optional[str] = None         # con qué link llegó: solo se cuenta, no se guarda con la persona


def _es_local(request: Request) -> bool:
    """Solo la compu del usuario (iniciar_local.py): conexión directa desde 127.0.0.1, sin ningún encabezado de
    proxy y fuera de Render. En Render también llegan pedidos internos desde 127.0.0.1 (se ven en los logs), así
    que la IP sola no alcanza: el modo local muestra el código de acceso en pantalla y nunca debe activarse ahí."""
    if os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"):
        return False
    if any(request.headers.get(h) for h in ("x-forwarded-for", "cf-connecting-ip", "true-client-ip", "forwarded",
                                            "x-real-ip", "cf-ray")):
        return False
    return (request.client.host if request.client else "") in ("127.0.0.1", "::1")


def _ip_cliente(request: Request) -> str:
    """IP del cliente para los límites.
    - CF-Connecting-IP: Render tiene Cloudflare adelante y Cloudflare lo PISA en cada pedido (el cliente no lo
      puede fijar a través de Cloudflare).
    - True-Client-IP NO se usa: Cloudflare solo lo agrega en planes Enterprise; si no lo agrega, pasa el valor
      que mande el cliente.
    - X-Forwarded-For: Render no lo limpia (solo agrega al final): el primer valor lo elige el cliente, así que
      se usa el último.
    Si alguien llegara al servidor sin pasar por Cloudflare podría inventar CF-Connecting-IP: para eso están
    además los topes por mail y global de login_codigo, que no dependen de ningún encabezado."""
    v = (request.headers.get("cf-connecting-ip") or "").strip()
    if v:
        return v[:64]
    xff = [x.strip() for x in (request.headers.get("x-forwarded-for") or "").split(",") if x.strip()]
    if xff:
        return xff[-1][:64]
    return request.client.host if request.client else "?"


def _limite(clave: tuple, maximo: int, ventana_seg: int, mensaje: str) -> None:
    """Ventana deslizante guardada en la base (db.contar_intento): no se pierde al reiniciar el servidor, vale
    para todas las instancias y no se puede saltear con pedidos en paralelo."""
    if db.contar_intento("|".join(str(x) for x in clave), ventana_seg) > maximo:
        raise HTTPException(429, mensaje)


def _reiniciar_limites() -> None:
    """Solo para pruebas."""
    db.borrar_limites()


def _limite_ip(request: Request, accion: str, maximo: int, ventana_seg: int = 900) -> None:
    """Límite por IP para el login: frena que alguien pida o pruebe códigos en masa desde una dirección."""
    _limite((accion, _ip_cliente(request)), maximo, ventana_seg,
            "Demasiados intentos desde tu conexión. Esperá unos minutos.")


ESPERA_CODIGO_SEG = 45          # entre dos códigos para el mismo mail
CODIGOS_POR_MAIL_HORA = 5        # además de la espera de 45 s entre códigos (db.crear_codigo)
CODIGOS_GLOBAL_15MIN = 300       # tope total: protege la cuota de mails aunque se falsifique la IP


@app.get("/api/diagnostico/ip")
def diagnostico_ip(request: Request):
    """SOLO en staging (TA_STAGING=1): muestra qué IP usa el servidor para los límites y qué encabezados llegaron,
    para verificar en Render que Cloudflare pisa CF-Connecting-IP. En producción no existe (404)."""
    if os.getenv("TA_STAGING") != "1":
        raise HTTPException(404, "No encontrado")
    h = request.headers
    return {"ip_usada_para_limites": _ip_cliente(request), "cf_connecting_ip": h.get("cf-connecting-ip"),
            "true_client_ip": h.get("true-client-ip"), "x_forwarded_for": h.get("x-forwarded-for"),
            "cf_ray": bool(h.get("cf-ray")), "cliente_tcp": request.client.host if request.client else None,
            "modo_local": _es_local(request)}


@app.post("/api/login/codigo")
def login_codigo(p: PedidoLogin, request: Request):
    _limite_ip(request, "codigo", 6)
    email = p.email.strip().lower()
    if not RE_MAIL.match(email):
        raise HTTPException(400, "El mail no parece válido.")
    _limite(("mail45", email), 1, ESPERA_CODIGO_SEG, "Ya te mandamos un código hace unos segundos. Revisá tu mail (y Spam).")
    _limite(("global", "codigo"), CODIGOS_GLOBAL_15MIN, 900,
            "Hay demasiados pedidos de código en este momento. Probá de nuevo en unos minutos.")
    _limite(("mail", email), CODIGOS_POR_MAIL_HORA, 3600,
            "Ya pediste varios códigos para este mail en la última hora. Revisá tu mail (y Spam) o esperá un rato.")
    codigo = db.crear_codigo(email)
    if codigo is None:
        raise HTTPException(429, "Ya te mandamos un código hace unos segundos. Revisá tu mail (y Spam).")
    cuerpo = (f'<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;padding:20px">'
              f'<h2 style="color:#4f46e5">TradingAgents-AR</h2><p>Tu código para entrar es:</p>'
              f'<p style="font-size:34px;font-weight:800;letter-spacing:6px">{codigo}</p>'
              f'<p style="color:#6b7280;font-size:13px">Vence en 15 minutos. Si no lo pediste, ignorá este mail.</p></div>')
    ok, det = notificar.enviar_html(email, f"Tu código de TradingAgents-AR: {codigo}", cuerpo)
    if ok:
        return {"enviado": True}
    if _es_local(request):
        return {"enviado": False, "modo_local": True, "codigo": codigo,
                "aviso": "Todavía no hay servicio de mail configurado; como estás en tu compu, te muestro el código acá."}
    raise HTTPException(503, f"No se pudo mandar el mail con el código: {det}")


@app.post("/api/login/verificar")
def login_verificar(p: PedidoLogin, request: Request, response: Response):
    _limite_ip(request, "verificar", 20)
    email = p.email.strip().lower()
    nuevo = not db.usuario(email)
    token = db.verificar_codigo(email, p.codigo or "")
    if not token:
        raise HTTPException(401, "Código incorrecto o vencido.")
    if nuevo:
        try:
            from tradingagents_ar import origen
            origen.sumar(p.de or "", "registros")
        except Exception:  # noqa: BLE001 — contar nunca puede impedir que alguien entre
            traceback.print_exc()
    seguro = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, token, max_age=60 * 24 * 3600, httponly=True, samesite="lax", secure=seguro)
    return {"email": email}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    t = request.cookies.get(COOKIE)
    if t:
        db.cerrar_sesion(t)
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/yo")
def yo(request: Request):
    e = _email_sesion(request)
    if not e:
        return {"email": None}
    u = db.usuario(e)
    return {"email": e, "dia_mail": u.get("dia_mail", 0), "mail_semanal": bool(u.get("mail_semanal", 1)),
            "resumen_diario": bool(u.get("resumen_diario")),
            "resumen_disponible": planes.alcanza(e, "investor"),
            "seguimientos": len(db.seguimientos(e)), "tiene_portafolio": bool(db.leer_portafolio(e))}


class PedidoPrefs(PedidoBase):
    dia_mail: Optional[int] = None
    mail_semanal: Optional[bool] = None
    resumen_diario: Optional[bool] = None


@app.post("/api/preferencias")
def preferencias(p: PedidoPrefs, request: Request):
    e = _requiere_sesion(request)
    cambios = {}
    if p.dia_mail is not None and 0 <= p.dia_mail <= 6:
        cambios["dia_mail"] = p.dia_mail
    if p.mail_semanal is not None:
        cambios["mail_semanal"] = 1 if p.mail_semanal else 0
    if p.resumen_diario is not None:
        if p.resumen_diario:
            planes.requiere_plan(e, "resumen_diario")
        cambios["resumen_diario"] = 1 if p.resumen_diario else 0
    db.actualizar_usuario(e, **cambios)
    return yo(request)


# ================================================================== MEMORIA: ESTRATEGIAS SEGUIDAS

class PedidoSeguir(PedidoBase):
    ticker: str
    tipo: Optional[str] = None
    estrategia: Optional[str] = ""


class PedidoFrecuencia(PedidoBase):
    ticker: str
    frecuencia: str


@app.get("/api/estrategias")
def estrategias(request: Request):
    e = _requiere_sesion(request)
    out = []
    for s in db.seguimientos(e):
        hist = db.historial(e, s["ticker"], 12)
        out.append({**s, "historial": hist, "ultimo": hist[0] if hist else None})
    otros = [h for h in db.historial(e, None, 40) if h["ticker"] not in {s["ticker"] for s in out}]
    vistos, recientes = set(), []
    for h in otros:
        if h["ticker"] not in vistos:
            vistos.add(h["ticker"])
            recientes.append(h)
    return {"seguidos": out, "buscados": recientes[:12]}


@app.post("/api/seguir")
def seguir(p: PedidoSeguir, request: Request):
    e = _requiere_sesion(request)
    t = p.ticker.strip().upper().replace(".BA", "")
    if not RE_TICKER.match(t):
        raise HTTPException(400, "Ticker inválido.")
    if p.tipo not in (None, "", "cedear", "local", "futuro", "exterior", "bono"):
        raise HTTPException(400, "Tipo inválido.")
    inst = resolver_analisis(t, p.tipo or None)
    db.seguir(e, inst.ticker, inst.tipo, (p.estrategia or "").strip()[:2000])
    return estrategias(request)


@app.post("/api/estrategia")
def estrategia(p: PedidoSeguir, request: Request):
    e = _requiere_sesion(request)
    db.guardar_estrategia(e, p.ticker.strip().upper(), (p.estrategia or "").strip())
    return {"ok": True}


@app.post("/api/seguimiento/frecuencia")
def frecuencia_seguimiento(p: PedidoFrecuencia, request: Request):
    e = _requiere_sesion(request)
    f = (p.frecuencia or "").strip()
    if f not in seguimiento.FRECUENCIAS:
        raise HTTPException(400, "Frecuencia inválida.")
    if f in seguimiento.FRECUENCIAS_ALTAS:
        planes.requiere_plan(e, "frecuencia_alta")
    t = p.ticker.strip().upper()
    if t not in {s["ticker"] for s in db.seguimientos(e)}:
        raise HTTPException(404, "No seguís ese activo.")
    db.guardar_frecuencia(e, t, f)
    return {"ok": True, "frecuencia": f}


@app.get("/api/estrategias/grafico/{ticker}")
def grafico_seguimiento(ticker: str, request: Request):
    """Precio del último año de un activo seguido, con las decisiones de cada análisis guardado."""
    e = _requiere_sesion(request)
    t = ticker.strip().upper()
    seg = next((s for s in db.seguimientos(e) if s["ticker"] == t), None)
    if not seg:
        raise HTTPException(404, "No seguís ese activo.")
    decisiones = [{"id": h["id"], "fecha": (h.get("fecha") or "")[:10], "decision": h.get("decision"),
                   "precio": h.get("precio")} for h in db.historial(e, t, 120) if h.get("fecha")]
    inst = resolver(t, seg.get("tipo"))
    fechas, cierre = [], []
    if inst.yahoo_local:
        from tradingagents_ar.datos.mercado import precios
        hoy = dt.date.today().isoformat()
        df = cacheado(f"graf_seg|{inst.yahoo_local}|{hoy}", lambda: precios(inst.yahoo_local, hoy, 400), ttl_horas=6)
        if df is not None and not df.empty:
            fechas = [d.strftime("%Y-%m-%d") for d in df.index]
            cierre = [round(float(v), 4) for v in df["Close"]]
    return {"ticker": t, "fechas": fechas, "cierre": cierre, "decisiones": sorted(decisiones, key=lambda d: d["fecha"])}


@app.delete("/api/seguir/{ticker}")
def dejar(ticker: str, request: Request):
    e = _requiere_sesion(request)
    db.dejar_de_seguir(e, ticker.strip().upper())
    return estrategias(request)


ULTIMO_ENVIO_MANUAL: dict = {}


@app.post("/api/estrategias/enviar-ahora")
def enviar_ahora(request: Request):
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "semanal")
    if time.time() - ULTIMO_ENVIO_MANUAL.get(e, 0) < 3600:
        raise HTTPException(429, "Ya pediste un informe en la última hora.")
    if seguimiento.ESTADO["corriendo"]:
        raise HTTPException(409, "Ya hay un informe semanal en curso. Probá en unos minutos.")
    ULTIMO_ENVIO_MANUAL[e] = time.time()
    url = (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/") + "/"
    threading.Thread(target=seguimiento.correr_semanal, args=(url, e), daemon=True).start()
    return {"ok": True, "mensaje": "Estamos analizando tus activos. El mail te llega en unos minutos."}


# ================================================================== PORTAFOLIO

class PedidoTexto(PedidoBase):
    texto: str


class PedidoIOL(PedidoBase):
    usuario: str
    clave: str


class PedidoManual(PedidoBase):
    posiciones: list
    efectivo: Optional[dict] = None


class PedidoOptim(PedidoBase):
    tasa_libre: Optional[float] = 4.0
    peso_max: Optional[float] = 40.0


# Borrador efímero, por sesión/usuario: sólo posiciones normalizadas, nunca archivos o credenciales.
# Si se reinicia el proceso, el borrador caduca y la cartera guardada permanece intacta.
_PF_BORRADORES: dict = {}
_PF_LOCK = threading.Lock()
_PF_TTL = 600


class PedidoConfirmar(PedidoBase):
    token: str


def _respuesta_portafolio(e, pf, v):
    seguidos = {s["ticker"] for s in db.seguimientos(e)}
    for p in v["posiciones"]:
        p["seguido"] = p["ticker"] in seguidos
    return {"portafolio": pf, "valuacion": json.loads(json.dumps(v, default=float))}


def _limite_cartera(e: str, pos: list) -> None:
    tope = planes.max_activos_cartera(e)
    if tope is not None and len(pos) > tope:
        raise HTTPException(402, f"Con el plan Free podés cargar hasta {tope} activos. Pasate a Investor en «Mi plan» "
                                 "para gestionar tu cartera completa.")


def _guardar_y_valuar(e: str, pos: list, ef: dict, fuente: str):
    if not pos and not ef:
        raise HTTPException(400, "No encontré activos. Revisá el archivo o el formato (ej.: AAPL 10).")
    _limite_cartera(e, pos)
    v = cartera.valuar(pos, ef, _hoy())
    db.guardar_portafolio(e, pos, ef, fuente)
    return _respuesta_portafolio(e, db.leer_portafolio(e), v)


def _previsualizar(e, pos, ef, fuente, previsualizar):
    if not previsualizar:  # compatibilidad de clientes API que confirman explícitamente su carga
        return _guardar_y_valuar(e, pos, ef, fuente)
    _limite_cartera(e, pos)
    v = cartera.valuar(pos, ef, _hoy())
    if not ef:
        v["advertencias"].append("No se informó efectivo. El borrador contiene sólo los instrumentos importados.")
    token = secrets.token_urlsafe(32)
    ahora = time.monotonic()
    with _PF_LOCK:
        for k in list(_PF_BORRADORES):
            if _PF_BORRADORES[k][0] <= ahora: del _PF_BORRADORES[k]
        if len(_PF_BORRADORES) >= 200 and e not in _PF_BORRADORES:
            raise HTTPException(429, "Hay demasiados borradores. Intentá nuevamente más tarde.")
        _PF_BORRADORES[e] = (ahora + _PF_TTL, token, pos, ef, fuente, db.leer_portafolio(e))
    return {"preview": True, "token": token, "portafolio": {"posiciones": pos, "efectivo": ef, "fuente": fuente},
            "valuacion": v}


@app.post("/api/portafolio/confirmar")
def portafolio_confirmar(p: PedidoConfirmar, request: Request):
    e = _requiere_sesion(request)
    with _PF_LOCK:
        d = _PF_BORRADORES.get(e)
        if not d or d[0] <= time.monotonic() or not secrets.compare_digest(p.token, d[1]):
            raise HTTPException(400, "El borrador venció o cambió. Volvé a previsualizarlo.")
        del _PF_BORRADORES[e]
        if db.leer_portafolio(e) != d[5]:
            raise HTTPException(409, "La cartera guardada cambió. Volvé a previsualizar antes de reemplazarla.")
    return _guardar_y_valuar(e, d[2], d[3], d[4])


def portafolio_ver_(e: str):
    pf = db.leer_portafolio(e)
    if not pf: return {"portafolio": None}
    return _respuesta_portafolio(e, pf, cartera.valuar(pf["posiciones"], pf["efectivo"], _hoy()))


def _valuacion_calculable(pf):
    v = cartera.valuar(pf["posiciones"], pf["efectivo"], _hoy())
    if not v.get("valuacion_completa"):
        raise HTTPException(400, "Valuación incompleta o inválida. Revisá los precios, cantidades y CCL en Mi cartera hoy.")
    return v


def _huella_valuacion(v):
    # Una actualización de precios puede cambiar los pesos sin tocar la tenencia guardada.
    return (v["ccl"], v["total_ars"], tuple((x["ticker"],x["cantidad"],x["precio"]) for x in v["posiciones"]))


@app.get("/api/portafolio")
def portafolio_ver(request: Request):
    return portafolio_ver_(_requiere_sesion(request))


@app.post("/api/portafolio/texto")
def portafolio_texto(p: PedidoTexto, request: Request, previsualizar: bool = True):
    e = _requiere_sesion(request)
    if len(p.texto) > 20000: raise HTTPException(400,"El texto es demasiado largo.")
    try: pos, ef = cartera.leer_texto(p.texto)
    except ValueError as ex: raise HTTPException(400,str(ex))
    return _previsualizar(e,pos,ef,"texto",previsualizar)


@app.post("/api/portafolio/archivo")
async def portafolio_archivo(request: Request, archivo: UploadFile = File(...), previsualizar: bool = True):
    e = _requiere_sesion(request)
    contenido = await archivo.read(5_000_001)
    if len(contenido) > 5_000_000: raise HTTPException(400,"El archivo es muy grande (máx. 5 MB).")
    try: pos, ef = cartera.leer_archivo(contenido, archivo.filename or "archivo.csv")
    except ValueError as ex: raise HTTPException(400, str(ex))
    except Exception: raise HTTPException(400,"No pude leer el archivo. Revisá el formato del broker.")
    # No guardar el nombre original (puede contener datos personales o números de cuenta).
    return _previsualizar(e,pos,ef,"archivo del broker",previsualizar)


@app.post("/api/portafolio/iol")
def portafolio_iol(p: PedidoIOL, request: Request, previsualizar: bool = True):
    e = _requiere_sesion(request)
    try: pos, ef = cartera.importar_iol(p.usuario.strip(),p.clave)
    except ValueError as ex: raise HTTPException(400,str(ex))
    except Exception: raise HTTPException(400,"No se pudo obtener la tenencia y el saldo de IOL.")
    return _previsualizar(e,pos,ef,"InvertirOnline",previsualizar)


@app.post("/api/portafolio/manual")
def portafolio_manual(p: PedidoManual, request: Request, previsualizar: bool = True):
    e = _requiere_sesion(request)
    pos, ef = {}, {}
    if len(p.posiciones)>200: raise HTTPException(400,"Máximo 200 instrumentos.")
    try:
        for x in p.posiciones:
            if not isinstance(x,dict): raise ValueError("Posición inválida.")
            t, c = cartera._ticker(x.get("ticker")), cartera._numero(x.get("cantidad"))
            if not t or c is None or c<=0: raise ValueError("Ticker o cantidad inválidos.")
            cartera._agregar(pos,{"ticker":t,"cantidad":c})
        for k,v in (p.efectivo or {}).items():
            n=cartera._numero(v)
            if k not in ("ARS","USD") or n is None: raise ValueError("Saldo o moneda inválidos.")
            ef[k]=n
        pos,ef=cartera._limites(pos,ef)
    except ValueError as ex: raise HTTPException(400,str(ex))
    return _previsualizar(e,pos,ef,"manual",previsualizar)


@app.post("/api/portafolio/optimizar")
def portafolio_optimizar(p: PedidoOptim, request: Request):
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "optimizar")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    v = _valuacion_calculable(pf)
    o = cartera.optimizar(v, _hoy(), tasa_libre=(p.tasa_libre or 0) / 100, peso_max=(p.peso_max or 100) / 100)
    return JSONResponse(json.loads(json.dumps({"valuacion": v, "optimizacion": o}, default=float)))


_ROBUSTEZ: dict = {}


@app.post("/api/portafolio/robustez")
def portafolio_robustez(p: PedidoOptim, request: Request):
    """Backtest fuera de muestra de todos los métodos y estabilidad de los pesos."""
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "optimizar")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    v = _valuacion_calculable(pf)
    clave = (e, pf["actualizado"], _hoy(), p.tasa_libre, p.peso_max, _huella_valuacion(v))
    if clave not in _ROBUSTEZ:
        _ROBUSTEZ[clave] = json.loads(json.dumps(
            cartera.robustez(v, _hoy(), tasa_libre=(p.tasa_libre or 0) / 100, peso_max=(p.peso_max or 100) / 100),
            default=float))
        while len(_ROBUSTEZ) > 50:
            _ROBUSTEZ.pop(next(iter(_ROBUSTEZ)))
    return JSONResponse(_ROBUSTEZ[clave])


class PedidoPlan(PedidoBase):
    tasa_libre: Optional[float] = 4.0
    peso_max: Optional[float] = 40.0
    banda: Optional[float] = 5.0
    usar_efectivo: Optional[bool] = False
    objetivo: Optional[str] = "recomendada"
    conservar: Optional[float] = 25.0
    pesos: Optional[dict] = None  # para "Óptima por simulación"


@app.post("/api/portafolio/plan")
def portafolio_plan(p: PedidoPlan, request: Request):
    """Cartera objetivo según los dos papers y los pasos para llegar."""
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "plan")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    po = PedidoOptim(tasa_libre=p.tasa_libre, peso_max=p.peso_max)
    rob = json.loads(portafolio_robustez(po, request).body)
    v = _valuacion_calculable(pf)
    o = cartera.optimizar(v, _hoy(), tasa_libre=(p.tasa_libre or 0) / 100, peso_max=(p.peso_max or 100) / 100)
    if o.get("error"):
        raise HTTPException(400, o["error"])
    objetivo = p.objetivo or "recomendada"
    info_exp = None
    if objetivo in ("Mismo riesgo, más retorno", "Máximo Sharpe", "Mínima varianza", "Óptima por simulación"):
        # destinos con expectativas hacia adelante (Black-Litterman) y mínimos por activo
        ex = _expectativas(e, pf, v, (p.tasa_libre or 0) / 100)
        if not ex.get("error"):
            C = expect.carteras(ex, (p.tasa_libre or 0) / 100, (p.peso_max or 100) / 100, _minimos(pf),
                                conservar=max(0.0, min(1.0, (p.conservar or 0) / 100)))
            extra = []
            if objetivo == "Óptima por simulación":
                if not p.pesos:
                    raise HTTPException(400, "Primero calculá la cartera óptima en la pestaña Simular.")
                pw = {x: max(0.0, float(p.pesos.get(x, 0))) for x in ex["tickers"]}
                tot = sum(pw.values()) or 1.0
                extra = [{"nombre": objetivo, "pesos": {x: y / tot for x, y in pw.items()}}]
            o = {**o, "tickers": ex["tickers"], "mu": ex["mu"], "cov": ex["cov"],
                 "carteras": list(C["carteras"].values()) + extra + [c for c in o["carteras"] if c.get("metodo")]}
            info_exp = {"minimos": C["minimos"], "conservar": p.conservar}
    pl = cartera.plan(v, o, rob, banda=max(0.5, min(20.0, p.banda or 5)) / 100, usar_efectivo=bool(p.usar_efectivo),
                      objetivo=objetivo, con_expectativas=info_exp is not None)
    pl["expectativas"] = info_exp
    # verificación: misma cuenta con PyPortfolioOpt y simulación de las órdenes
    try:
        from tradingagents_ar import verificacion
        if info_exp is not None:
            pl["verificacion"] = verificacion.verificar_destino(ex, C["carteras"], C["minimos"], (p.tasa_libre or 0) / 100,
                                                               (p.peso_max or 100) / 100)
        mu_d = dict(zip(o["tickers"], o["mu"]))
        pl["simulacion"] = verificacion.simular_ordenes(v, pl, mu_d, pd.DataFrame(o["cov"], o["tickers"], o["tickers"]),
                                                        (p.tasa_libre or 0) / 100)
    except Exception as err:  # noqa: BLE001
        pl["verificacion"] = {"error": f"No se pudo verificar: {err}"}
    return JSONResponse(json.loads(json.dumps(pl, default=float)))


@app.post("/api/portafolio/verificacion")
def portafolio_verificacion(p: PedidoOptim, request: Request):
    """Recalcula las carteras con PyPortfolioOpt y compara."""
    from tradingagents_ar import verificacion
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "optimizar")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    v = _valuacion_calculable(pf)
    R = cartera.retornos_optimizacion(v, _hoy())
    if R.shape[1] < 2:
        raise HTTPException(400, "Hacen falta al menos 2 acciones o CEDEARs con historia.")
    res = verificacion.verificar(R, (p.tasa_libre or 0) / 100, (p.peso_max or 100) / 100)
    return JSONResponse(json.loads(json.dumps(res, default=float)))


@app.get("/api/portafolio/excel")
def portafolio_excel(request: Request, tasa_libre: float = 4.0, peso_max: float = 40.0):
    """Excel con retornos, covarianzas, pesos, backtest y verificación para rehacer las cuentas."""
    from tradingagents_ar import verificacion
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "excel")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    v = _valuacion_calculable(pf)
    R = cartera.retornos_optimizacion(v, _hoy())
    o = cartera.optimizar(v, _hoy(), tasa_libre=tasa_libre / 100, peso_max=peso_max / 100)
    if o.get("error"):
        raise HTTPException(400, o["error"])
    rob = json.loads(portafolio_robustez(PedidoOptim(tasa_libre=tasa_libre, peso_max=peso_max), request).body)
    ver = verificacion.verificar(R, tasa_libre / 100, peso_max / 100)
    datos = verificacion.excel(R, o, rob, ver)
    return Response(datos, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="portafolio_{_hoy()}.xlsx"'})


@app.post("/api/portafolio/situacion")
def portafolio_situacion(p: PedidoOptim, request: Request):
    """Cómo está la cartera hoy: ganancia, rendimientos por plazo, caída y riesgo."""
    e = _requiere_sesion(request)
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    v = _valuacion_calculable(pf)
    s = cartera.situacion(v, _hoy(), tasa_libre=(p.tasa_libre or 0) / 100)
    return JSONResponse(json.loads(json.dumps({"valuacion": v, "situacion": s}, default=float)))


class PedidoCostos(PedidoBase):
    costos: dict


@app.post("/api/portafolio/costos")
def portafolio_costos(p: PedidoCostos, request: Request):
    """Guarda el precio promedio de compra de cada activo (en pesos por unidad)."""
    e = _requiere_sesion(request)
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    for x in pf["posiciones"]:
        if x["ticker"] in p.costos:
            try:
                c = float(p.costos[x["ticker"]] or 0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(c) and c > 0:
                x["costo"] = c
                x["moneda_costo"] = "ARS"
                x["costo_confirmado"] = True
            elif math.isfinite(c):
                x.pop("costo", None)
                x.pop("costo_confirmado", None)
    db.guardar_portafolio(e, pf["posiciones"], pf["efectivo"], pf.get("fuente") or "manual")
    return portafolio_ver_(e)


def _minimos(pf: dict) -> dict:
    return {x["ticker"]: float(x["minimo"]) / 100 for x in pf["posiciones"] if x.get("minimo")}


def _expectativas(email: str, pf: dict, v: dict, tasa: float) -> dict:
    vistas = {x["ticker"]: x["vista"] for x in pf["posiciones"] if x.get("vista")}
    agentes = {}
    hoy = dt.date.fromisoformat(_hoy())
    limite = hoy - dt.timedelta(days=30)
    # Usa el horizonte anual real del informe (no el cartel seleccionado).
    # También se exige que corresponda al tipo de instrumento y a la fecha de sus datos.
    for x in v["posiciones"]:
        t = x["ticker"]
        for u in db.historial(email, t, 20):
            try:
                fecha = dt.date.fromisoformat(str(u["fecha"])[:10])
                creado = dt.datetime.fromisoformat(str(u["creado"])).astimezone(dt.timezone(dt.timedelta(hours=-3))).date()
            except (KeyError, TypeError, ValueError):
                continue
            if not (limite <= fecha <= creado <= hoy) or u.get("tipo") != x.get("tipo"):
                continue
            d = (db.leer_analisis(u["id"]) or {}).get("decision") or {}
            anual = (d.get("plazos") or {}).get("1a")
            if anual and anual.get("decision") in ("COMPRAR", "MANTENER", "VENDER"):
                agentes[t] = {"decision": anual["decision"], "puntaje": anual.get("puntaje"), "plazo": "1a",
                              "fecha": fecha.isoformat(), "id": u["id"]}
                break
    return expect.calcular(v, hoy.isoformat(), tasa, vistas, agentes)


@app.post("/api/portafolio/expectativas")
def portafolio_expectativas(p: PedidoOptim, request: Request):
    """Qué sabe el programa de cada activo: qué replica, si está caro o barato, agentes, tu vista."""
    e = _requiere_sesion(request)
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    v = _valuacion_calculable(pf)
    ex = _expectativas(e, pf, v, (p.tasa_libre or 0) / 100)
    guardado = {x["ticker"]: {"vista": x.get("vista"), "minimo": x.get("minimo")} for x in pf["posiciones"]}
    ex.pop("cov", None)
    ex.pop("_series", None)
    return JSONResponse(json.loads(json.dumps({**ex, "guardado": guardado}, default=float)))


class PedidoVistas(PedidoBase):
    vistas: dict = {}
    minimos: dict = {}


@app.post("/api/portafolio/vistas")
def portafolio_vistas(p: PedidoVistas, request: Request):
    """Guarda tu expectativa de retorno y el peso mínimo de cada activo."""
    e = _requiere_sesion(request)
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    for x in pf["posiciones"]:
        t = x["ticker"]
        if t in p.vistas:
            vv = p.vistas[t] or {}
            try:
                r = float(vv.get("retorno")) if vv.get("retorno") not in (None, "") else None
            except (TypeError, ValueError):
                r = None
            if r is None:
                x.pop("vista", None)
            else:
                x["vista"] = {"retorno": max(-90.0, min(300.0, r)),
                              "confianza": vv.get("confianza") if vv.get("confianza") in ("baja", "media", "alta") else "media"}
        if t in p.minimos:
            try:
                m = float(p.minimos[t] or 0)
            except (TypeError, ValueError):
                m = 0
            if m > 0:
                x["minimo"] = max(0.0, min(90.0, m))
            else:
                x.pop("minimo", None)
    db.guardar_portafolio(e, pf["posiciones"], pf["efectivo"], pf.get("fuente") or "manual")
    return {"ok": True}


class PedidoSimular(PedidoBase):
    tasa_libre: Optional[float] = 4.0
    peso_max: Optional[float] = 40.0
    conservar: Optional[float] = 25.0
    monto_usd: Optional[float] = None
    aporte_mensual: Optional[float] = 0.0
    supuesto: Optional[str] = "expectativas"
    modelo: Optional[str] = "bootstrap"
    objetivo_usd: Optional[float] = None


_SIM_BASE: dict = {}
_SIMULACIONES: dict = {}


@app.post("/api/portafolio/simular")
def portafolio_simular(p: PedidoSimular, request: Request):
    """Monte Carlo, pruebas de estrés y backtest de cada cartera de destino."""
    from tradingagents_ar import simulacion as sim
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "montecarlo")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    tasa, pmax = (p.tasa_libre or 0) / 100, (p.peso_max or 100) / 100
    cons = max(0.0, min(1.0, (p.conservar or 0) / 100))
    v = _valuacion_calculable(pf)
    monto = float(p.monto_usd) if p.monto_usd else float(v.get("total_usd") or 0)
    if monto <= 0:
        raise HTTPException(400, "Indicá un monto para simular.")
    clave = (e, pf["actualizado"], _hoy(), tasa, pmax, cons, _huella_valuacion(v), monto, p.aporte_mensual or 0, p.supuesto,
             p.modelo, p.objetivo_usd)
    if clave in _SIMULACIONES:
        return JSONResponse(_SIMULACIONES[clave])
    base_clave = (e, pf["actualizado"], _hoy(), tasa, pmax, cons, _huella_valuacion(v))
    B = _SIM_BASE.get(base_clave)
    if B is None:
        ex = _expectativas(e, pf, v, tasa)
        if ex.get("error"):
            raise HTTPException(400, ex["error"])
        series = ex["_series"]
        t = ex["tickers"]
        mins = _minimos(pf)
        C = expect.carteras(ex, tasa, pmax, mins, conservar=cons)
        # cartera recomendada por los papers (métodos robustos)
        rec, metodo_rec = None, "HRP"
        try:
            o = cartera.optimizar(v, _hoy(), tasa_libre=tasa, peso_max=pmax)
            if not o.get("error"):
                rob = json.loads(portafolio_robustez(PedidoOptim(tasa_libre=p.tasa_libre, peso_max=p.peso_max), request).body)
                pl = cartera.plan(v, o, rob, objetivo="recomendada")
                metodo_rec = pl["objetivo"]["ancla"]
                w = np.array([pl["objetivo"]["pesos"].get(x, 0.0) for x in t])
                rec = w / w.sum() if w.sum() > 0 else None
        except Exception:  # noqa: BLE001
            rec = None
        destinos = {"Tu cartera actual": np.array([ex["pesos_actuales"][x] for x in t])}
        for k in ("Mismo riesgo, más retorno", "Máximo Sharpe", "Mínima varianza"):
            destinos[k] = np.array([C["carteras"][k]["pesos"][x] for x in t])
        if rec is not None:
            destinos["Recomendada por los papers"] = rec
        Rfull = sim.retornos(series)[t]
        Rc = Rfull.dropna()
        if len(Rc) < 104:
            raise HTTPException(400, "Hacen falta al menos 2 años de historia en común entre tus activos para simular.")
        mu_exp = np.array(ex["mu"])
        # Mínimo CVaR (Rockafellar y Uryasev): programa lineal sobre los escenarios semanales
        try:
            from tradingagents_ar import riesgo as rsk
            Xc = Rc.values - Rc.values.mean(0) + mu_exp / 52
            lo = np.array([C["minimos"].get(x, 0) for x in t])
            wc = rsk.min_cvar(Xc, Xc.mean(0), lo, np.maximum(np.full(len(t), pmax), lo), 0.95)
            if wc is not None:
                destinos["Mínimo CVaR"] = wc
        except Exception:  # noqa: BLE001
            pass
        clases = {f["ticker"]: f["clase"] for f in ex["fichas"]}
        try:
            bt = sim.backtest(series, destinos["Tu cartera actual"], tasa, pmax, cons, mins, metodo_rec, clases)
        except Exception as err:  # noqa: BLE001
            bt = {"error": f"No se pudo hacer el backtest: {err}"}
        B = {"ex": ex, "t": t, "destinos": destinos, "metodo_rec": metodo_rec, "Rfull": Rfull, "Rc": Rc,
             "mu": mu_exp, "bt": bt, "cola": {}, "veredicto": {}, "optimas": {},
             "lo": np.array([C["minimos"].get(x, 0) for x in t]), "pmax": pmax}
        _SIM_BASE.clear()  # una sola cartera en memoria (el servidor gratis tiene poca RAM)
        _SIM_BASE[base_clave] = B
    ex, t, destinos, metodo_rec, Rfull, Rc, bt = (B[x] for x in ("ex", "t", "destinos", "metodo_rec", "Rfull", "Rc", "bt"))
    modelo = p.modelo if p.modelo in ("bootstrap", "normal", "t") else "bootstrap"
    mu_sim = B["mu"] if p.supuesto != "historia" else None
    mc = sim.montecarlo(Rc, destinos, monto, p.aporte_mensual or 0.0, mu_anual=mu_sim, modelo=modelo,
                        objetivo=p.objetivo_usd or None)
    sup = "historia" if p.supuesto == "historia" else "expectativas"
    if sup not in B["cola"]:
        try:
            B["cola"][sup] = sim.riesgo_cola(Rc, destinos, 1.0, mu_anual=mu_sim)
        except Exception as err:  # noqa: BLE001
            B["cola"][sup] = {"error": str(err)}
    cola = json.loads(json.dumps(B["cola"][sup]))
    for c in cola.get("carteras", {}).values():  # el VaR en plata depende del monto
        c["var99_t_plata"] = round(c["var99_t"] / 100 * monto, 0)
    es = sim.estres(Rfull, destinos, monto, _hoy())
    vk = (monto, p.aporte_mensual or 0)
    if vk not in B["veredicto"]:
        try:
            B["veredicto"][vk] = sim.veredicto(Rc, destinos, monto, p.aporte_mensual or 0.0, B["mu"], tasa,
                                               estres_filas=es.get("filas"), cola=B["cola"].get("expectativas") or cola,
                                               backtest=bt)
        except Exception as err:  # noqa: BLE001
            B["veredicto"][vk] = {"error": f"No se pudo calcular el veredicto: {err}"}
    ver = B["veredicto"][vk]
    cubierto = sum(x["valor_ars"] for x in v["posiciones"] if x["ticker"] in t)
    res = {"monto": round(monto, 2), "aporte_mensual": p.aporte_mensual or 0, "supuesto": p.supuesto,
           "tickers": t, "pesos": {k: {x: round(float(w), 4) for x, w in zip(t, ws)} for k, ws in destinos.items()},
           "fuera": [x["ticker"] for x in v["posiciones"] if x["ticker"] not in t],
           "cobertura": round(cubierto / v["total_ars"] * 100, 1) if v.get("total_ars") else None,
           "metodo_recomendado": metodo_rec, "montecarlo": mc, "estres": es, "backtest": bt, "cola": cola, "veredicto": ver,
           "mu": {x: round(float(m) * 100, 1) for x, m in zip(t, ex["mu"])}}
    res = json.loads(json.dumps(res, default=float))
    _SIMULACIONES[clave] = res
    while len(_SIMULACIONES) > 30:
        _SIMULACIONES.pop(next(iter(_SIMULACIONES)))
    return JSONResponse(res)


# ================================================================== MERCADO EN VIVO (franja de la portada)

_MERCADO = {"t": 0, "datos": None}



class PedidoOptima(PedidoSimular):
    limite: Optional[float] = 25.0  # pérdida promedio máxima aceptada en el peor 5 % de los futuros a 5 años (%)


@app.post("/api/portafolio/optima")
def portafolio_optima(p: PedidoOptima, request: Request):
    """Cartera óptima por simulación: máximo crecimiento a 5 años con CVaR 95 % ≤ límite en los 3 modelos."""
    from tradingagents_ar import simulacion as sim
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "optima")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(400, "Primero cargá tu portafolio.")
    tasa, pmax = (p.tasa_libre or 0) / 100, (p.peso_max or 100) / 100
    cons = max(0.0, min(1.0, (p.conservar or 0) / 100))
    v = _valuacion_calculable(pf)
    base_clave = (e, pf["actualizado"], _hoy(), tasa, pmax, cons, _huella_valuacion(v))
    if base_clave not in _SIM_BASE:
        portafolio_simular(p, request)  # arma y guarda los datos en común
    B = _SIM_BASE.get(base_clave)
    if B is None: raise HTTPException(409, "Los precios se actualizaron. Reintentá la simulación.")
    monto = float(p.monto_usd) if p.monto_usd else float(v.get("total_usd") or 0)
    limite = max(0.03, min(0.80, (p.limite or 25) / 100))
    clave = (round(limite, 3), monto, p.aporte_mensual or 0)
    if clave in B["optimas"]:
        return JSONResponse(B["optimas"][clave])
    t, Rc = B["t"], B["Rc"]
    hi = np.maximum(np.full(len(t), B["pmax"]), B["lo"])
    r = sim.optimo(Rc, B["mu"], B["lo"], hi, limite)
    if r.get("error"):
        raise HTTPException(400, r["error"])
    w = r["pesos"]
    w0 = B["destinos"]["Tu cartera actual"]
    destinos = {"Tu cartera actual": w0, "Óptima por simulación": w}
    es = sim.estres(B["Rfull"], destinos, monto, _hoy())
    try:
        cola = sim.riesgo_cola(Rc, destinos, 1.0, mu_anual=B["mu"])
    except Exception:  # noqa: BLE001
        cola = None
    ver = sim.veredicto(Rc, destinos, monto, p.aporte_mensual or 0.0, B["mu"], tasa, estres_filas=es.get("filas"),
                        cola=cola, backtest=None)
    filas = sorted(({"ticker": x, "actual": round(float(a) * 100, 1), "optima": round(float(b) * 100, 1),
                     "cambio": round(float(b - a) * 100, 1), "minimo": round(float(m) * 100, 1)}
                    for x, a, b, m in zip(t, w0, w, B["lo"])), key=lambda f: -f["optima"])
    res = {"limite": round(limite * 100, 1), "cumple": r["cumple"],
           "minimo_posible": round(r["minimo_posible"] * 100, 1) if r.get("minimo_posible") else None,
           "pesos": {x: round(float(y), 4) for x, y in zip(t, w)}, "filas": filas,
           "fuera_de_muestra": r["fuera_de_muestra"], "n_por_modelo": r["n_por_modelo"],
           "veredicto": ver, "estres": es, "peso_max": round(B["pmax"] * 100, 0)}
    res = json.loads(json.dumps(res, default=float))
    B["optimas"][clave] = res
    return JSONResponse(res)

@app.get("/api/mapa-calor")
def mapa_de_calor(universo: str = "acciones", periodo: str = "1D"):
    """Mapa de calor por sectores (acciones de BYMA, CEDEARs o S&P 500) para el período pedido.
    Si todavía se está calculando, responde 202 y la página vuelve a preguntar en unos segundos."""
    from tradingagents_ar import mapa_calor
    if universo not in mapa_calor.UNIVERSOS or periodo not in mapa_calor.PERIODOS:
        raise HTTPException(400, "Mapa o período inválido.")
    datos = mapa_calor.obtener(universo, periodo)
    if datos:
        return datos
    if mapa_calor.calculando(universo, periodo):
        return JSONResponse({"calculando": True}, status_code=202)
    raise HTTPException(503, "Las cotizaciones no están disponibles por el momento.")


# ================================================================== ALERTAS, CALENDARIO Y HERRAMIENTAS DE MERCADO

class PedidoAlerta(PedidoBase):
    ticker: str
    tipo: str
    valor: float


@app.get("/api/alertas")
def alertas_ver(request: Request):
    from tradingagents_ar import alertas
    e = _requiere_sesion(request)
    return {"alertas": alertas.listar(e), "tope": alertas.tope(e)}


@app.post("/api/alertas")
def alertas_crear(p: PedidoAlerta, request: Request):
    from tradingagents_ar import alertas
    e = _requiere_sesion(request)
    if db.contar_intento(f"alerta|{e}", 3600) > 60:
        raise HTTPException(429, "Creaste muchas alertas en la última hora. Probá más tarde.")
    alertas.crear(e, p.ticker, p.tipo, p.valor)
    return alertas_ver(request)


@app.delete("/api/alertas/{id_}")
def alertas_borrar(id_: str, request: Request):
    from tradingagents_ar import alertas
    e = _requiere_sesion(request)
    alertas.borrar(e, id_)
    return alertas_ver(request)


def _token_tarea(request: Request, token: str):
    esperado = os.getenv("TAREA_TOKEN", "")
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer "):
        token = auth[7:]
    if not esperado or not secrets.compare_digest(token.encode(), esperado.encode()):
        raise HTTPException(401, "Token inválido.")


@app.post("/api/tareas/alertas")
def tarea_alertas(request: Request, token: str = ""):
    """La llama GitHub Actions cada 15 minutos en horario de mercado."""
    from tradingagents_ar import alertas
    _token_tarea(request, token)
    url = (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/") + "/"
    return alertas.revisar(url)


_RESUMEN = {"corriendo": False, "ultimo": None, "error": False}
_RESUMEN_LOCK = threading.Lock()


@app.get("/api/tareas/resumen")
def estado_resumen(request: Request, token: str = ""):
    _token_tarea(request, token)
    with _RESUMEN_LOCK:
        return dict(_RESUMEN)


@app.post("/api/tareas/resumen")
def tarea_resumen(request: Request, token: str = ""):
    """La llama GitHub Actions los días hábiles a las 9:30 (hora argentina)."""
    from tradingagents_ar import resumen
    _token_tarea(request, token)
    with _RESUMEN_LOCK:
        if _RESUMEN["corriendo"]:
            return {"iniciada": False, "corriendo": True}
        _RESUMEN.update(corriendo=True, ultimo=None, error=False)
    url = (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/") + "/"

    def correr():
        try:
            _RESUMEN["ultimo"] = resumen.correr(url, mercado_hoy())
            _RESUMEN["error"] = bool(_RESUMEN["ultimo"].get("fallidos"))
            db.marcar_tarea("resumen", f"ok: {_RESUMEN['ultimo']}")
        except Exception as err:  # noqa: BLE001
            _RESUMEN["error"] = True
            traceback.print_exc()
            db.marcar_tarea("resumen", f"error: {err}")
        finally:
            with _RESUMEN_LOCK:
                _RESUMEN["corriendo"] = False
    threading.Thread(target=correr, daemon=True).start()
    return {"iniciada": True}


@app.post("/api/resumen/probar")
def resumen_probar(request: Request):
    """Manda el resumen de hoy al usuario, para que vea cómo llega (una vez por hora)."""
    from tradingagents_ar import resumen
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "resumen_diario")
    if db.contar_intento(f"resumen|{e}", 3600) > 1:
        raise HTTPException(429, "Ya pediste el resumen en la última hora.")
    url = (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/") + "/"
    threading.Thread(target=lambda: resumen.correr(url, mercado_hoy(), forzar_email=e), daemon=True).start()
    return {"ok": True, "mensaje": "Te mandamos el resumen de hoy. Llega en un par de minutos."}


def _lento(clave: tuple, datos):
    """Respuesta de un cálculo en segundo plano: el resultado, 202 si sigue calculando o 503 si falló."""
    if datos:
        return datos
    if mapa_calor.calculando(*clave):
        return JSONResponse({"calculando": True}, status_code=202)
    motivo = mapa_calor.ultimo_error(*clave)
    raise HTTPException(503, "No pudimos traer los datos en este momento. Probá de nuevo en unos minutos."
                        + (f" (detalle: {motivo})" if motivo else ""))


@app.get("/api/calendario")
def calendario_ver(request: Request, dias: int = 45):
    from tradingagents_ar import calendario
    e = _email_sesion(request)
    seguidos = [s["ticker"] for s in db.seguimientos(e)] if e else []
    clave = ("calendario", tuple(sorted(seguidos)), max(7, min(dias, 120)))
    datos = mapa_calor.en_segundo_plano(clave, lambda: calendario.eventos(seguidos, clave[2]), 6 * 3600)
    return _lento(clave, datos)


@app.get("/api/screener")
def screener_ver(request: Request, universo: str = "cedears"):
    from tradingagents_ar import herramientas
    planes.requiere_plan(_requiere_sesion(request), "screener")
    if universo not in mapa_calor.UNIVERSOS or universo == "bonos":
        raise HTTPException(400, "Mapa inválido.")
    datos = mapa_calor.en_segundo_plano(("screener", universo), lambda: herramientas.screener(universo), 1800)
    return _lento(("screener", universo), datos)


@app.get("/api/comparar")
def comparar_ver(request: Request, tickers: str, moneda: str = "ars", dias: int = 365):
    from tradingagents_ar import herramientas
    planes.requiere_plan(_requiere_sesion(request), "comparador")
    ts = [t.strip().upper().replace(".BA", "") for t in tickers.split(",") if t.strip()][:3]
    if len(ts) < 2 or any(not RE_TICKER.match(t) for t in ts):
        raise HTTPException(400, "Elegí de 2 a 3 activos.")
    if moneda not in ("ars", "usd") or not 30 <= dias <= 1825:
        raise HTTPException(400, "Moneda o período inválido.")
    clave = ("comparar", tuple(ts), moneda, dias, _hoy())
    res = cacheado(json.dumps(clave), lambda: herramientas.comparar(ts, moneda, dias), ttl_horas=3)
    if res.get("error"):
        raise HTTPException(400, res["error"])
    return _finito(json.loads(json.dumps(res, default=float)))


@app.get("/api/bonos")
def bonos_ver():
    """Soberanos en dólares (TIR, duration, paridad, flujo de fondos) y bonos CER. Gratis para todos."""
    from tradingagents_ar import bonos
    datos = mapa_calor.en_segundo_plano(("bonos",), bonos.obtener, 600)
    return _lento(("bonos",), datos)


@app.get("/api/renta-fija/comparador")
def renta_fija_comparador():
    """¿Qué rinde más a cada plazo? Plazo fijo, caución, tasa fija, CER, bono en dólares y dólar. Gratis."""
    from tradingagents_ar import renta_fija
    datos = mapa_calor.en_segundo_plano(("comparador_rf",), renta_fija.comparador, 1800)
    return _lento(("comparador_rf",), datos)


@app.get("/api/ranking")
def ranking_ver(universo: str = "acciones"):
    from tradingagents_ar import herramientas
    if universo not in mapa_calor.UNIVERSOS or universo == "bonos":
        raise HTTPException(400, "Mapa inválido.")
    datos = mapa_calor.en_segundo_plano(("ranking", universo), lambda: herramientas.ranking(universo), 6 * 3600)
    return _lento(("ranking", universo), datos)


def _valuar_guardada(e: str) -> dict:
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(404, "Todavía no cargaste tu portafolio.")
    return cartera.valuar(pf["posiciones"], pf["efectivo"], _hoy())


@app.get("/api/portafolio/mapa")
def portafolio_mapa(request: Request):
    from tradingagents_ar import herramientas
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "mapa_cartera")
    pf = db.leer_portafolio(e)
    if not pf:
        raise HTTPException(404, "Todavía no cargaste tu portafolio.")
    return herramientas.mapa_cartera(cartera.valuar(pf["posiciones"], pf["efectivo"], _hoy()))


@app.get("/api/mercado")
def mercado_hoy():
    if _MERCADO["datos"] and time.time() - _MERCADO["t"] < 600:
        return _MERCADO["datos"]
    from tradingagents_ar.datos import paquete, mercado as mk
    hoy = _hoy()
    m = paquete._macro(hoy)
    datos = {"dolares": m.get("dolares"), "brecha": m.get("brecha"), "riesgo_pais": m.get("riesgo_pais"),
             "inflacion": (m.get("inflacion") or [None])[-1], "indices": []}
    for tk, nombre in [("^MERV", "Merval"), ("^GSPC", "S&P 500"), ("GGAL.BA", "GGAL"), ("YPFD.BA", "YPF")]:
        try:
            df = mk.precios(tk, hoy, 10)
            if len(df) >= 2:
                c = df["Close"]
                datos["indices"].append({"nombre": nombre, "valor": float(c.iloc[-1]),
                                         "var": float((c.iloc[-1] / c.iloc[-2] - 1) * 100)})
        except Exception:  # noqa: BLE001
            pass
    _MERCADO.update(t=time.time(), datos=json.loads(json.dumps(datos, default=float)))
    return _MERCADO["datos"]


# ================================================================== TAREA SEMANAL (la llama GitHub Actions)

# ================================================================== mejor cartera de Argentina

class PedidoMercado(PedidoBase):
    respuestas: Optional[dict] = None
    horizonte_meses: Optional[int] = 36
    presupuesto: Optional[float] = 1000000
    moneda_presupuesto: Optional[str] = "ARS"
    moneda_medida: Optional[str] = "usd"
    aporte_mensual: Optional[float] = 0
    sin_cripto: Optional[bool] = False
    metodo: Optional[str] = "markowitz"


_MERCADO_CACHE: dict = {}


def _mercado_resultado(perfil: str, m: dict) -> dict:
    """Mejor cartera para estos datos, guardada en memoria y en la base (sobrevive a reinicios)."""
    clave = json.dumps(["res_mercado", quant_mod.VERSION_MODELO, _hoy(), perfil, m["horizonte_meses"], round(m["presupuesto"]), m["moneda_presupuesto"],
                        m["moneda_medida"], bool(m.get("sin_cripto")), m.get("metodo", "markowitz")])
    if clave in _MERCADO_CACHE:
        return _MERCADO_CACHE[clave]

    def calcular():
        try:
            res = mercado_ar.armar(perfil, m["horizonte_meses"], m["presupuesto"], m["moneda_presupuesto"], m["moneda_medida"],
                                   bool(m.get("sin_cripto")), m.get("metodo", "markowitz"))
        except Exception as err:  # noqa: BLE001
            raise HTTPException(502, f"No se pudieron bajar los datos del mercado: {err}")
        if res.get("error"):
            raise HTTPException(400, res["error"])
        return _finito(json.loads(json.dumps(res, default=float)))
    res = cacheado(clave, calcular, ttl_horas=6)
    if len(_MERCADO_CACHE) > 30:
        _MERCADO_CACHE.clear()
    _MERCADO_CACHE[clave] = res
    return res


@app.get("/api/mercado/config")
def mercado_config(request: Request):
    e = _requiere_sesion(request)
    cfg = db.leer_quant_config(e) or {}
    return {"perfil": cfg.get("perfil"), "respuestas": cfg.get("respuestas"), "mercado": cfg.get("mercado"),
            "perfiles": quant_mod.PERFILES, "clases": mercado_ar.CLASES}


@app.post("/api/mercado/armar")
def mercado_armar(p: PedidoMercado, request: Request):
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "mercado")
    cfg = db.leer_quant_config(e) or {}
    cfg.pop("actualizado", None)
    cfg.pop("ultimo_envio", None)
    if p.respuestas:
        try:
            cfg["perfil"], cfg["puntos"] = quant_mod.perfil_de_respuestas(p.respuestas)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from None
        cfg["respuestas"] = quant_mod.respuestas_validas(p.respuestas)
    if not cfg.get("perfil"):
        raise HTTPException(400, "Respondé las 5 preguntas del perfil de riesgo.")
    meses = max(1, min(360, int(p.horizonte_meses or 36)))
    presupuesto = max(0.0, float(p.presupuesto or 0))
    if presupuesto <= 0:
        raise HTTPException(400, "Poné cuánto querés invertir.")
    mon_p = "USD" if (p.moneda_presupuesto or "").upper() == "USD" else "ARS"
    mon_m = "ars_real" if p.moneda_medida == "ars_real" else "usd"
    cfg["mercado"] = {"horizonte_meses": meses, "presupuesto": presupuesto, "moneda_presupuesto": mon_p,
                      "moneda_medida": mon_m, "aporte_mensual": max(0.0, float(p.aporte_mensual or 0)),
                      "sin_cripto": bool(p.sin_cripto),
                      "metodo": p.metodo if p.metodo in mercado_ar.METODOS_CARTERA else "markowitz"}
    cfg.setdefault("frecuencia", "mensual")
    cfg.setdefault("universo", "con_cripto")
    cfg.setdefault("canal", "mail")
    cfg.setdefault("activo", False)  # guardar acá no activa los envíos del analista quant
    db.guardar_quant_config(e, cfg)
    out = dict(_mercado_resultado(cfg["perfil"], cfg["mercado"]))
    out["perfil_info"] = quant_mod.PERFILES[cfg["perfil"]]
    out["aporte_mensual"] = cfg["mercado"]["aporte_mensual"]
    return JSONResponse(out)


# ================================================================== analista quant

class PedidoQuantConfig(PedidoBase):
    respuestas: Optional[dict] = None   # cuestionario de riesgo (5 preguntas, 1 a 4 puntos)
    perfil: Optional[str] = None        # o el perfil elegido a mano
    frecuencia: Optional[str] = "mensual"
    universo: Optional[str] = "con_cripto"
    canal: Optional[str] = "mail"
    tel: Optional[str] = None
    clave_wa: Optional[str] = None
    banda: Optional[float] = 3.0
    activo: Optional[bool] = True
    capital: Optional[float] = None     # US$ ficticios con los que arranca la cartera modelo


def _quant_publico(cfg: dict | None) -> dict | None:
    if not cfg:
        return None
    c = {k: v for k, v in cfg.items() if k != "clave_wa"}
    c["tiene_clave_wa"] = bool(cfg.get("clave_wa"))
    c["perfil_info"] = quant_mod.PERFILES.get(cfg.get("perfil", ""), {})
    return c


@app.get("/api/quant/config")
def quant_config(request: Request):
    e = _requiere_sesion(request)
    return {"config": _quant_publico(db.leer_quant_config(e)), "perfiles": quant_mod.PERFILES,
            "estrategias": quant_mod.ESTRATEGIAS}


@app.post("/api/quant/config")
def quant_config_guardar(p: PedidoQuantConfig, request: Request):
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "quant")
    previo = db.leer_quant_config(e) or {}
    if p.respuestas:
        try:
            perfil, puntos = quant_mod.perfil_de_respuestas(p.respuestas)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from None
    elif p.perfil in quant_mod.PERFILES:
        perfil, puntos = p.perfil, previo.get("puntos")
    elif previo.get("perfil"):
        perfil, puntos = previo["perfil"], previo.get("puntos")
    else:
        raise HTTPException(400, "Respondé el cuestionario de riesgo.")
    tel = re.sub(r"[^0-9+]", "", p.tel or previo.get("tel") or "")
    cfg = {"perfil": perfil, "puntos": puntos, "respuestas": quant_mod.respuestas_validas(p.respuestas) if p.respuestas else previo.get("respuestas"),
           "frecuencia": p.frecuencia if p.frecuencia in quant_envio.FRECUENCIAS else "mensual",
           "universo": p.universo if p.universo in ("con_cripto", "sin_cripto") else "con_cripto",
           "canal": p.canal if p.canal in ("mail", "whatsapp", "ambos") else "mail",
           "tel": tel, "clave_wa": (p.clave_wa or "").strip() or previo.get("clave_wa", ""),
           "banda": max(1.0, min(10.0, p.banda or 3.0)), "activo": bool(p.activo),
           "capital": max(100.0, min(10_000_000.0, float(p.capital or previo.get("capital") or 10_000))),
           "modelo_reinicio": previo.get("modelo_reinicio")}
    db.guardar_quant_config(e, cfg)
    _QUANT_CACHE.clear()
    return {"ok": True, "config": _quant_publico(db.leer_quant_config(e))}


_QUANT_CACHE: dict = {}


def _finito(o):
    """NaN o infinito no se pueden mandar en JSON: se reemplazan por vacío."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _finito(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_finito(v) for v in o]
    return o


def _quant_resultado(e: str, cfg: dict) -> dict:
    """Resultado del analista para este usuario, guardado en memoria y en la base (sobrevive a reinicios)."""
    hist = db.quant_historial(e, 12)
    clave = json.dumps(["res_quant5", quant_mod.VERSION_MODELO, e, _hoy(), cfg.get("perfil"), cfg.get("universo"), cfg.get("banda"),
                        cfg.get("capital"), cfg.get("modelo_reinicio"),
                        hist[0]["fecha"] if hist else None, hist[0].get("creado") if hist else None])
    if clave in _QUANT_CACHE:
        return _QUANT_CACHE[clave]

    def calcular():
        res = quant_envio.generar(e, cfg, _hoy(), guardar=False)
        if res.get("error"):
            raise HTTPException(400, res["error"])
        return _finito(json.loads(json.dumps(res, default=float)))
    res = cacheado(clave, calcular, ttl_horas=20)
    res = {**res, "historial": [{"fecha": h["fecha"], "exposicion": h.get("exposicion"), "perfil": h.get("perfil")} for h in hist]}
    if len(_QUANT_CACHE) > 30:
        _QUANT_CACHE.clear()
    _QUANT_CACHE[clave] = res
    return res


@app.post("/api/quant/analizar")
def quant_analizar(request: Request):
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "quant")
    cfg = db.leer_quant_config(e)
    if not cfg:
        raise HTTPException(400, "Primero respondé el cuestionario de riesgo.")
    return JSONResponse(_quant_resultado(e, cfg))


# Laboratorio de investigación independiente: no lee ni modifica la cartera del usuario,
# no envía alertas y no cambia VERSION_MODELO ni las tareas de precálculo de 1/N.
from tradingagents_ar import quant_alpha
_ALPHA_LOCK = threading.Lock()
_ALPHA_STATE = {}
_ALPHA_INFLIGHT = None
_ALPHA_RETRY_SEC = 60


class PedidoAlpha(BaseModel):
    perfil: str
    universo: str = "con_cripto"


def _alpha_worker(clave, fecha, perfil, universo):
    """Un trabajo global por proceso. El cálculo pesado no ocupa una solicitud
    HTTP durante minutos; el cliente consulta el estado del mismo trabajo.
    """
    global _ALPHA_INFLIGHT
    try:
        def calcular():
            r = quant_alpha.analizar(fecha, perfil, universo, .03)
            if r.get("error"):
                raise ValueError("Datos insuficientes para el ensayo.")
            return _finito(json.loads(json.dumps(r, default=float)))
        r = cacheado(clave, calcular, ttl_horas=20)
        if (not isinstance(r,dict) or r.get("version")!=quant_alpha.VERSION
                or r.get("perfil",{}).get("id")!=perfil
                or r.get("universo")!=universo or r.get("supuestos",{}).get("apalancamiento") is not False):
            raise ValueError("Resultado incompatible con la versión solicitada.")
        estado = {"estado":"listo","resultado":{k:v for k,v in r.items() if k!="historial"}}
    except Exception as exc:
        # El proveedor de datos puede incluir detalles sensibles en excepciones.
        # No enviar ni registrar su texto ni el contenido de la respuesta.
        print("[Laboratorio Alfa]",type(exc).__name__,flush=True)
        estado = {"estado":"error","reintentar":time.monotonic()+_ALPHA_RETRY_SEC}
    with _ALPHA_LOCK:
        _ALPHA_STATE[clave] = estado
        if _ALPHA_INFLIGHT == clave:
            _ALPHA_INFLIGHT = None


@app.post("/api/quant/alpha")
def quant_alpha_experimento(p: PedidoAlpha, request: Request):
    global _ALPHA_INFLIGHT
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "quant")
    if os.getenv("ALFA_LAB_HABILITADO","1") != "1":
        raise HTTPException(503, "El laboratorio experimental está temporalmente deshabilitado.")
    if p.perfil not in quant_alpha.VOL_MAX or p.universo not in ("con_cripto", "sin_cripto"):
        raise HTTPException(400, "Elegí un perfil y un universo válidos.")
    fecha=_hoy()
    prefijo=f"quant-alpha|{quant_alpha.VERSION}|{fecha}|"
    clave=f"{prefijo}{p.perfil}|{p.universo}|0.03"
    with _ALPHA_LOCK:
        # 8 combinaciones por día; conservar trabajo del día anterior solo
        # mientras sigue ejecutándose. Nada de datos personales en el caché.
        for k in list(_ALPHA_STATE):
            if not k.startswith(prefijo) and k!=_ALPHA_INFLIGHT:
                del _ALPHA_STATE[k]
        estado = _ALPHA_STATE.get(clave,{})
        if estado.get("estado")=="listo":
            return JSONResponse(estado["resultado"],headers={"Cache-Control":"no-store"})
        if estado.get("estado")=="error" and estado["reintentar"]>time.monotonic():
            raise HTTPException(503,"No se pudo calcular el laboratorio. Probá de nuevo en un minuto.",headers={"Retry-After":"60"})
        if _ALPHA_INFLIGHT==clave:
            return JSONResponse({"estado":"calculando"},status_code=202,headers={"Retry-After":"3","Cache-Control":"no-store"})
        if _ALPHA_INFLIGHT is not None:
            raise HTTPException(429,"El laboratorio está calculando otro perfil. Volvé a consultar al terminar.",headers={"Retry-After":"5"})
        _ALPHA_INFLIGHT=clave
        _ALPHA_STATE[clave]={"estado":"calculando"}
        try:
            threading.Thread(target=_alpha_worker,args=(clave,fecha,p.perfil,p.universo),daemon=True).start()
        except Exception:
            _ALPHA_INFLIGHT=None
            _ALPHA_STATE.pop(clave,None)
            raise HTTPException(503,"No se pudo iniciar el laboratorio.")
        return JSONResponse({"estado":"calculando"},status_code=202,headers={"Retry-After":"3","Cache-Control":"no-store"})


@app.post("/api/quant/reiniciar")
def quant_reiniciar(request: Request):
    """Empieza la cartera modelo de nuevo desde cero (con el capital ficticio elegido)."""
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "quant")
    cfg = db.leer_quant_config(e)
    if not cfg:
        raise HTTPException(400, "Primero configurá el analista.")
    cfg["modelo_reinicio"] = dt.datetime.now(dt.timezone.utc).isoformat()
    db.guardar_quant_config(e, cfg)
    _QUANT_CACHE.clear()
    return JSONResponse(_quant_resultado(e, cfg))


@app.post("/api/quant/enviar")
def quant_enviar(request: Request):
    """Manda ahora mismo la recomendación (y la registra para el seguimiento en papel)."""
    e = _requiere_sesion(request)
    planes.requiere_plan(e, "quant")
    cfg = db.leer_quant_config(e)
    if not cfg:
        raise HTTPException(400, "Primero respondé el cuestionario de riesgo.")
    res = quant_envio.generar(e, cfg, _hoy(), guardar=True)
    if res.get("error"):
        raise HTTPException(400, res["error"])
    url = (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/") + "/"
    det = quant_envio.enviar(e, cfg, res, url)
    db.marcar_quant_envio(e)
    _QUANT_CACHE.clear()
    return {"detalle": det}


@app.post("/api/tareas/semanal")
def tarea_semanal(request: Request, token: str = "", turno: str = "manana"):
    if os.getenv("TAREA_TOKEN") and token != os.getenv("TAREA_TOKEN"):
        raise HTTPException(401, "Token inválido.")
    if seguimiento.ESTADO["corriendo"]:
        return {"iniciada": False, "corriendo": True}
    url = (os.getenv("PUBLIC_URL") or str(request.base_url)).rstrip("/") + "/"

    turno = turno if turno in seguimiento.TURNOS else "manana"

    def correr():
        if turno == "tarde":      # 17:30: solo los activos con mail dos veces por día
            seguimiento.correr_semanal(url, turno="tarde")
            return
        try:
            planes.tarea_diaria()     # reconcilia suscripciones por si se perdió algún aviso de Mercado Pago
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        seguimiento.correr_semanal(url)
        precalentar()
    threading.Thread(target=correr, daemon=True).start()
    return {"iniciada": True}


def precalentar():
    """Deja calculados los resultados del día de cada usuario (analista quant y mejor cartera), para que
    al entrar a la página aparezcan al instante. Corre después del envío diario de las 10:00."""
    for u in db.quant_usuarios():
        e = u["email"]
        try:
            cfg = db.leer_quant_config(e) or {}
            if cfg.get("perfil") and cfg.get("respuestas") is not None and cfg.get("universo"):
                _quant_resultado(e, cfg)
            if cfg.get("perfil") and cfg.get("mercado"):
                _mercado_resultado(cfg["perfil"], {**cfg["mercado"], "metodo": cfg["mercado"].get("metodo", "markowitz")})
        except Exception:  # noqa: BLE001
            traceback.print_exc()


PRECALCULO = {"corriendo": False, "dia": None, "listos": [], "errores": [], "inicio": None, "fin": None}
_LOCK_PRECALCULO = threading.Lock()
UNIVERSOS_PRECALCULO = ("con_cripto", "sin_cripto")


def _precalcular(hoy: str | None = None) -> None:
    """Deja calculado de antemano el análisis del día para los 4 perfiles y los 2 universos con la banda por
    defecto (3 %), uno por vez para no pasarse de memoria. Es el MISMO cálculo (quant.analizar) que se haría
    cuando entra un usuario: solo se adelanta y se guarda en la base (sobrevive a reinicios). Otras bandas se
    calculan la primera vez que alguien las pide y quedan guardadas para el resto."""
    hoy = hoy or _hoy()
    with _LOCK_PRECALCULO:
        if PRECALCULO["corriendo"] or (PRECALCULO["dia"] == hoy and not PRECALCULO["errores"]
                                       and len(PRECALCULO["listos"]) == 4 * len(UNIVERSOS_PRECALCULO)):
            return
        PRECALCULO.update(corriendo=True, dia=hoy, listos=[], errores=[], inicio=db.ahora(), fin=None)
    try:
        for uni in UNIVERSOS_PRECALCULO:
            for perfil in quant_mod.PERFILES:
                try:
                    r = quant_envio.analisis_compartido(hoy, perfil, uni, 0.03)
                    (PRECALCULO["errores"] if r.get("error") else PRECALCULO["listos"]).append(f"{perfil}/{uni}")
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                    PRECALCULO["errores"].append(f"{perfil}/{uni}")
    finally:
        PRECALCULO.update(corriendo=False, fin=db.ahora())


def _calentar_al_arrancar():
    """Cuando el servidor arranca, trae de la base los precios del día (o los baja), arma la parte pesada del
    analista quant y deja precalculados los análisis del día (en segundo plano: la página responde igual)."""
    time.sleep(5)
    try:
        quant_mod.nucleo(_hoy(), "con_cripto", [], 0.03)
        _precalcular()
    except Exception:  # noqa: BLE001
        traceback.print_exc()


@app.post("/api/tareas/precalcular")
def tarea_precalcular(request: Request, token: str = ""):
    """Lo llama la tarea programada gratis de GitHub (automatizacion/precalcular.yml) después de medianoche."""
    if not os.getenv("TAREA_TOKEN") or not secrets.compare_digest(token, os.getenv("TAREA_TOKEN", "")):
        raise HTTPException(403, "Token inválido.")
    if not PRECALCULO["corriendo"]:
        threading.Thread(target=_precalcular, daemon=True).start()
    return {"ok": True, "estado": {k: v for k, v in PRECALCULO.items()}}


@app.get("/api/tareas/precalcular")
def tarea_precalcular_estado():
    return dict(PRECALCULO)


def _calentar_mercados():
    """Deja listos al arrancar los mapas de calor más vistos y los bonos, para que Mercados no aparezca vacío
    mientras se juntan los precios (la primera vez el S&P 500 tarda cerca de un minuto)."""
    time.sleep(20)
    from tradingagents_ar import bonos
    for clave, funcion in [(("acciones", "1D"), lambda: mapa_calor.calcular("acciones", "1D")),
                           (("cedears", "1D"), lambda: mapa_calor.calcular("cedears", "1D")),
                           (("bonos",), bonos.obtener),
                           (("sp500", "1D"), lambda: mapa_calor.calcular("sp500", "1D"))]:
        try:
            mapa_calor.en_segundo_plano(clave, funcion, 600, esperar=120)
        except Exception:  # noqa: BLE001
            traceback.print_exc()


if os.getenv("TA_SIN_PRECALENTAR") != "1":       # las pruebas lo apagan para no tocar la red al importar la app
    threading.Thread(target=_calentar_al_arrancar, daemon=True).start()
    threading.Thread(target=_calentar_mercados, daemon=True).start()


@app.get("/api/tareas/semanal")
def tarea_semanal_estado():
    e = dict(seguimiento.ESTADO)
    e["log"] = e["log"][-15:]
    return e


# ------------------------------------------------------------------ bot de WhatsApp

def _wa_url_base() -> str:
    return (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "https://tradingagents-ar.onrender.com").rstrip("/") + "/"


def _wa_analizar(email: str, ticker: str) -> tuple[bool, str]:
    try:
        _limite(("wa_analizar", email), 3, 86400, "Por WhatsApp se pueden pedir hasta 3 análisis por día.")
        r = _encolar(Pedido(ticker=ticker, email=email, ia="auto", modo="rapido"), email, _wa_url_base())
    except HTTPException as e:
        return False, f"No pude empezar el análisis: {e.detail}"
    return True, (f"🔎 Empecé a analizar {r['ticker']} ({r['tipo']}). Tarda unos minutos: te aviso por acá cuando termine "
                  f"(si tenés activado el aviso de análisis terminado). También podés seguirlo en {_wa_url_base()}?r={r['id']}")


def _wa_cartera(email: str) -> Optional[str]:
    cfg = db.leer_quant_config(email)
    if not cfg:
        return None
    try:
        res = _quant_resultado(email, cfg)
    except HTTPException as e:
        return f"El analista quant no pudo armar la cartera: {e.detail}"
    return quant_envio.texto_whatsapp(res, _wa_url_base() + "?v=quant")


def _wa_portafolio(email: str) -> Optional[str]:
    pf = db.leer_portafolio(email)
    if not pf:
        return None
    try:
        v = cartera.valuar(pf["posiciones"], pf["efectivo"], _hoy())
    except Exception:  # noqa: BLE001 — sin datos de mercado no se rompe el bot
        return "No pude valuar tu cartera en este momento (faltan datos de mercado). Probá en un rato."
    return whatsapp.texto_portafolio(v, _wa_url_base())


def _wa_contexto():
    return whatsapp.Contexto(_wa_url_base, analizar=_wa_analizar, cartera_quant=_wa_cartera, portafolio=_wa_portafolio)
