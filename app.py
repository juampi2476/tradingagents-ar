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
import json
import os
import re
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from tradingagents_ar import CONFIG
from tradingagents_ar.agentes.grafo import TradingAgentsAR
from tradingagents_ar.instrumentos import CEDEARS, LOCALES_ADR, LOCALES_SIN_ADR, NOMBRES, resolver
from tradingagents_ar import notificar, reporte_mail
from tradingagents_ar import llm as motor_ia

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.getenv("DATA_DIR", "/tmp/reportes")
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG["cache_dir"] = os.getenv("CACHE_DIR", "/tmp/ta_cache")

APP_CLAVE = os.getenv("APP_CLAVE", "")
MAX_DIA = int(os.getenv("MAX_ANALISIS_DIA", "30"))
ETAPAS = ["datos", "analistas", "debate", "trader", "riesgo", "gestor", "final"]

app = FastAPI(title="TradingAgents-AR")
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")

TRABAJOS: dict[str, dict] = {}
LOCK = threading.Lock()
POOL = ThreadPoolExecutor(max_workers=int(os.getenv("TRABAJOS_SIMULTANEOS", "2")))
CONTADOR = {"dia": dt.date.today(), "n": 0}
RE_MAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
RE_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9./\-]{0,14}$")


class Pedido(BaseModel):
    ticker: str
    email: str
    tipo: Optional[str] = None
    clave: Optional[str] = ""
    ia: Optional[str] = "auto"


def _guardar(id_: str, resultado: dict):
    with open(os.path.join(DATA_DIR, f"{id_}.json"), "w", encoding="utf-8") as f:
        json.dump(resultado, f, ensure_ascii=False, default=str)


def _correr(id_: str, ped: Pedido, url_base: str):
    t = TRABAJOS[id_]
    t["estado"] = "corriendo"
    t["inicio"] = time.time()

    def progreso(etapa, texto):
        t["etapa"] = etapa
        t["pasos"].append({"etapa": etapa, "texto": texto, "t": round(time.time() - t["inicio"], 1)})

    try:
        hoy = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).date().isoformat()
        ta = TradingAgentsAR(proveedor=ped.ia or None, verbose=False)
        progreso("datos", f"Motor de IA: {ta.llm.descripcion() if ta.llm.proveedor == 'mock' else motor_ia.PROVEEDORES[ta.llm.proveedor]['nombre']}")
        res = ta.decidir(ped.ticker, hoy, ped.tipo or None, progreso=progreso, incluir_paquete=True)
        res["proveedor"] = ta.llm.proveedor
        res["duracion_seg"] = round(time.time() - t["inicio"], 1)
        _guardar(id_, res)
        t["resultado"] = res
        progreso("mail", f"Enviando el informe a {ped.email}")
        try:
            asunto, cuerpo = reporte_mail.armar(res, f"{url_base}?r={id_}")
            ok, det = notificar.enviar_html(ped.email, asunto, cuerpo)
        except Exception as e:  # noqa: BLE001
            ok, det = False, f"Error al enviar: {e}"
        t["mail"] = {"ok": ok, "detalle": det}
        t["estado"] = "listo"
    except Exception as e:  # noqa: BLE001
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
            "ias": [] if mock else motor_ia.disponibles(),
            "ias_todas": [{k: v for k, v in p.items() if k != "mascara"} for p in motor_ia.estado_proveedores()]}


# ------------------------------------------------------------------ panel de IA (claves y ajustes)

ARCHIVO_CLAVES = os.getenv("CLAVES_ARCHIVO", os.path.expanduser("~/.tradingagents_ar.env"))
AJUSTES_PERMITIDOS = {"TA_CALIDAD": ("maxima", "economica"), "TA_ESFUERZO": ("low", "medium", "high")}


class PedidoAdmin(BaseModel):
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


@app.post("/api/analizar")
def analizar(ped: Pedido, request: Request):
    ped.ticker = ped.ticker.strip().upper().replace(".BA", "")
    ped.email = ped.email.strip()
    if APP_CLAVE and (ped.clave or "") != APP_CLAVE:
        raise HTTPException(401, "Código de acceso incorrecto.")
    if not RE_MAIL.match(ped.email):
        raise HTTPException(400, "El mail no parece válido.")
    if not RE_TICKER.match(ped.ticker):
        raise HTTPException(400, "Ticker inválido.")
    if ped.tipo not in (None, "", "cedear", "local", "futuro"):
        raise HTTPException(400, "Tipo inválido.")
    if CONFIG["proveedor"] == "mock":
        ped.ia = "mock"
    else:
        validas = ["auto"] + [p["id"] for p in motor_ia.disponibles()]
        if (ped.ia or "auto") not in validas:
            raise HTTPException(400, "Esa IA no está configurada en el servidor.")
        if len(validas) == 1:
            raise HTTPException(503, "El servidor no tiene ninguna IA configurada todavía.")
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
    inst = resolver(ped.ticker, ped.tipo or None)
    id_ = uuid.uuid4().hex[:14]
    TRABAJOS[id_] = {"estado": "en_cola", "etapa": None, "pasos": [], "ticker": inst.ticker,
                     "tipo": inst.tipo, "creado": time.time()}
    url_base = os.getenv("PUBLIC_URL") or str(request.base_url)
    POOL.submit(_correr, id_, ped, url_base.rstrip("/") + "/")
    return {"id": id_, "ticker": inst.ticker, "tipo": inst.tipo}


@app.get("/api/estado/{id_}")
def estado(id_: str, desde: int = 0):
    t = TRABAJOS.get(id_)
    if not t:
        raise HTTPException(404, "No encontré ese análisis (puede que el servidor se haya reiniciado).")
    out = {k: t.get(k) for k in ("estado", "etapa", "ticker", "tipo", "error", "mail")}
    out["pasos"] = t["pasos"][desde:]
    out["n_pasos"] = len(t["pasos"])
    out["segundos"] = round(time.time() - t.get("inicio", time.time()), 1) if t.get("inicio") else 0
    if t["estado"] == "listo":
        out["resultado"] = t["resultado"]
    return JSONResponse(json.loads(json.dumps(out, default=str)))


@app.get("/api/reporte/{id_}")
def reporte(id_: str):
    if not re.match(r"^[a-f0-9]{14}$", id_):
        raise HTTPException(404)
    ruta = os.path.join(DATA_DIR, f"{id_}.json")
    if not os.path.exists(ruta):
        raise HTTPException(404, "El informe ya no está en el servidor (se borra cuando se reinicia). Lo tenés en tu mail.")
    with open(ruta, encoding="utf-8") as f:
        return JSONResponse(json.load(f))


@app.get("/salud")
def salud():
    return {"ok": True}
