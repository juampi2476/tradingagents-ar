"""WhatsApp con la API oficial de Meta (WhatsApp Cloud API).

Qué hace:
  - Vincula el WhatsApp de cada usuario con su cuenta: la página da un código y el usuario manda «ALTA <código>»
    desde su teléfono. Eso prueba que el número es suyo y deja registrado su consentimiento (opt-in).
  - Manda los avisos (analista quant, seguimiento semanal, análisis terminado). Si el usuario nos escribió en las
    últimas 24 h, va un mensaje común (más completo; Meta regala 1.000 por mes); si no, una plantilla aprobada.
  - Recibe el webhook de Meta (firma X-Hub-Signature-256 verificada con el secreto de la app) y responde un bot de
    comandos fijos: un ticker, ANALIZAR <ticker>, CARTERA, SEGUIDOS, AYUDA, BAJA. No es un chat libre: las reglas de
    WhatsApp (desde el 15/1/2026) no permiten asistentes de IA de propósito general.

Variables de entorno (ninguna se muestra nunca):
  WA_TOKEN         token permanente de un usuario del sistema de Meta Business
  WA_PHONE_ID      ID del número de WhatsApp Business que envía
  WA_APP_SECRET    secreto de la app de Meta (para verificar la firma del webhook)
  WA_VERIFY_TOKEN  texto que inventás vos y cargás también en Meta al suscribir el webhook
  WA_NUMERO        el número que envía, solo dígitos con código de país (para el enlace wa.me)
  WA_API_VERSION   opcional, por defecto v23.0
  WA_IDIOMA        idioma de las plantillas, por defecto es_AR
  WA_MAX_MES       tope de mensajes salientes por usuario y por mes (por defecto 90)
  WA_MAX_GLOBAL_MES tope total de mensajes salientes por mes (por defecto 3000)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import unicodedata

import requests
from fastapi import BackgroundTasks, HTTPException, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from . import db, oficina_wa
from .agentes.decision import linea_corta, texto_niveles, titulo

LOG = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com"
AVISOS = ("quant", "semanal", "analisis")
RE_TICKER = re.compile(r"^[A-Z0-9][A-Z0-9./\-]{0,14}$")
ALFABETO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # sin 0/O ni 1/I, para que no se confundan al tipear
VENTANA = dt.timedelta(hours=24)                  # ventana de atención de WhatsApp

# Plantillas (categoría «utilidad»). Las variables no pueden tener saltos de línea: se limpian en _var().
PLANTILLAS = {
    "ta_cartera_modelo": {
        "texto": ("📊 Cartera modelo {{1}} del analista quant, al {{2}}.\n\n{{3}}\n\nDetalle: {{4}}\n\n"
                  "Información general basada en papers académicos, igual para todos los que siguen esta cartera. "
                  "No es asesoramiento de inversión."),
        "ejemplo": ["Moderada", "19/12/2026",
                    "2 cambios: la cartera VENDE SPY US$ 450 y COMPRA GLD US$ 430. Cartera +4,2% contra +3,1% del S&P 500.",
                    "https://tradingagents-ar.onrender.com/?v=quant"],
    },
    "ta_semanal": {
        "texto": ("📈 Tu seguimiento semanal del {{1}}: {{2}}\n\nInforme completo: {{3}}\n\n"
                  "Sistema experimental de agentes de IA, no es asesoramiento financiero."),
        "ejemplo": ["19/12/2026", "AAPL: MANTENER · GGAL: COMPRAR · YPF: VENDER",
                    "https://tradingagents-ar.onrender.com/?v=estrategias"],
    },
    "ta_analisis_listo": {
        "texto": ("✅ Terminó el análisis de {{1}}: {{2}}\n\nInforme completo: {{3}}\n\n"
                  "Sistema experimental de agentes de IA, no es asesoramiento financiero."),
        "ejemplo": ["AAPL", "MANTENER, exposición 40%, confianza 70%.",
                    "https://tradingagents-ar.onrender.com/?r=ejemplo"],
    },
}

_LOCK = threading.Lock()
_INICIADO = False


# ------------------------------------------------------------------ configuración

def _cfg(nombre: str, defecto: str = "") -> str:
    return (os.getenv(nombre) or defecto).strip()


def habilitado() -> bool:
    return all(_cfg(k) for k in ("WA_TOKEN", "WA_PHONE_ID", "WA_APP_SECRET", "WA_VERIFY_TOKEN", "WA_NUMERO"))


def numero() -> str:
    return re.sub(r"\D", "", _cfg("WA_NUMERO"))


def _url(ruta: str) -> str:
    return f"{GRAPH}/{_cfg('WA_API_VERSION', 'v23.0')}/{ruta}"


# ------------------------------------------------------------------ base de datos

def iniciar():
    global _INICIADO
    if _INICIADO:
        return
    with _LOCK:
        if _INICIADO:
            return
        db.ejecutar("""CREATE TABLE IF NOT EXISTS wa_vinculos (
            email TEXT PRIMARY KEY, wa_id TEXT, estado TEXT NOT NULL DEFAULT 'pendiente',
            codigo_hash TEXT, codigo_expira TEXT, avisos TEXT, alta TEXT, baja TEXT, ultimo_entrante TEXT)""")
        db.ejecutar("CREATE UNIQUE INDEX IF NOT EXISTS wa_vinculos_wa_id ON wa_vinculos (wa_id)")
        db.ejecutar("CREATE INDEX IF NOT EXISTS wa_vinculos_codigo ON wa_vinculos (codigo_hash)")
        try:
            db.ejecutar("ALTER TABLE wa_vinculos ADD COLUMN envio_a TEXT")
        except Exception:  # noqa: BLE001 — ya existía
            pass
        db.ejecutar("""CREATE TABLE IF NOT EXISTS wa_mensajes (
            wamid TEXT PRIMARY KEY, email TEXT, direccion TEXT, tipo TEXT, estado TEXT,
            creado TEXT, actualizado TEXT, error TEXT)""")
        db.ejecutar("CREATE INDEX IF NOT EXISTS wa_mensajes_email_creado ON wa_mensajes (email, creado)")
        _INICIADO = True


def _hash_codigo(codigo: str) -> str:
    return hashlib.sha256(f"wa:{codigo.strip().upper()}:{os.getenv('SECRETO', 'ta-ar')}".encode()).hexdigest()


def _avisos_de(fila: dict | None) -> dict:
    base = {k: True for k in AVISOS}
    try:
        base.update({k: bool(v) for k, v in json.loads((fila or {}).get("avisos") or "{}").items() if k in AVISOS})
    except (ValueError, TypeError, AttributeError):
        pass
    return base


def _vinculo(email: str) -> dict | None:
    iniciar()
    return db.ejecutar("SELECT * FROM wa_vinculos WHERE email=?", (email,), uno=True)


def _vinculo_por_wa(wa_id: str) -> dict | None:
    iniciar()
    return db.ejecutar("SELECT * FROM wa_vinculos WHERE wa_id=? AND estado='activo'", (wa_id,), uno=True)


def _enmascarar(wa_id: str | None) -> str:
    d = re.sub(r"\D", "", wa_id or "")
    return f"+{d[:2]} ··· {d[-4:]}" if len(d) >= 8 else ""


def estado(email: str) -> dict:
    """Lo que ve la página. Nunca devuelve el número completo."""
    v = _vinculo(email)
    activo = bool(v and v["estado"] == "activo" and v.get("wa_id"))
    return {"disponible": habilitado(), "vinculado": activo, "numero": _enmascarar(v.get("wa_id")) if activo else "",
            "avisos": _avisos_de(v), "baja": bool(v and v["estado"] == "baja"),
            "enviados_mes": _salientes_mes(email), "tope_mes": int(_cfg("WA_MAX_MES", "90")),
            "bot": f"+{numero()}" if habilitado() and numero() else "",
            "bot_enlace": f"https://wa.me/{numero()}?text=HOLA" if habilitado() and numero() else ""}


def nuevo_codigo(email: str) -> dict:
    """Código de 6 caracteres válido 15 minutos y el enlace que abre WhatsApp con «ALTA <código>» ya escrito."""
    iniciar()
    codigo = "".join(secrets.choice(ALFABETO) for _ in range(6))
    expira = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15)).isoformat(timespec="seconds")
    previo = _vinculo(email)
    estado_nuevo = previo["estado"] if previo and previo["estado"] == "activo" else "pendiente"
    db._upsert("wa_vinculos", {"email": email}, {"codigo_hash": _hash_codigo(codigo), "codigo_expira": expira,
                                                 "estado": estado_nuevo,
                                                 "avisos": (previo or {}).get("avisos") or json.dumps({k: True for k in AVISOS})})
    texto = f"ALTA {codigo}"
    return {"codigo": codigo, "texto": texto, "numero": f"+{numero()}" if numero() else "",
            "enlace": f"https://wa.me/{numero()}?text={requests.utils.quote(texto)}" if numero() else "",
            "expira_min": 15}


def guardar_avisos(email: str, avisos: dict) -> dict:
    iniciar()
    v = _vinculo(email)
    if not v:
        db._upsert("wa_vinculos", {"email": email}, {"estado": "pendiente", "avisos": "{}"})
    actual = _avisos_de(v)
    actual.update({k: bool(avisos[k]) for k in AVISOS if k in (avisos or {})})
    db.ejecutar("UPDATE wa_vinculos SET avisos=? WHERE email=?", (json.dumps(actual), email))
    return estado(email)


def dar_de_baja(email: str) -> dict:
    iniciar()
    db.ejecutar("UPDATE wa_vinculos SET estado='baja', baja=?, codigo_hash=NULL WHERE email=?", (db.ahora(), email))
    return estado(email)


def _vincular(codigo: str, wa_id: str) -> str | None:
    """Activa el vínculo cuyo código coincide. Devuelve el mail o None si el código no sirve."""
    fila = db.ejecutar("SELECT * FROM wa_vinculos WHERE codigo_hash=?", (_hash_codigo(codigo),), uno=True)
    if not fila or not fila.get("codigo_expira"):
        return None
    if dt.datetime.fromisoformat(fila["codigo_expira"]) < dt.datetime.now(dt.timezone.utc):
        return None
    # Un número va con una sola cuenta: si ya estaba con otra, se desvincula de aquella.
    db.ejecutar("UPDATE wa_vinculos SET wa_id=NULL, estado='baja', baja=? WHERE wa_id=? AND email<>?",
                (db.ahora(), wa_id, fila["email"]))
    db.ejecutar("UPDATE wa_vinculos SET wa_id=?, estado='activo', alta=?, baja=NULL, codigo_hash=NULL, "
                "codigo_expira=NULL, ultimo_entrante=? WHERE email=?", (wa_id, db.ahora(), db.ahora(), fila["email"]))
    return fila["email"]


# ------------------------------------------------------------------ envío

def _salientes_mes(email: str | None = None) -> int:
    iniciar()
    desde = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-01")
    if email:
        r = db.ejecutar("SELECT count(*) AS n FROM wa_mensajes WHERE direccion='out' AND email=? AND creado>=?",
                        (email, desde), uno=True)
    else:
        r = db.ejecutar("SELECT count(*) AS n FROM wa_mensajes WHERE direccion='out' AND creado>=?", (desde,), uno=True)
    return int((r or {}).get("n") or 0)


def _registrar(wamid: str, email: str | None, direccion: str, tipo: str, estado_: str, error: str = ""):
    try:
        db._upsert("wa_mensajes", {"wamid": wamid}, {"email": email, "direccion": direccion, "tipo": tipo,
                                                       "estado": estado_, "creado": db.ahora(), "actualizado": db.ahora(),
                                                       "error": error[:300]})
    except Exception:  # noqa: BLE001
        LOG.exception("No se pudo registrar el mensaje de WhatsApp")


def _variantes_ar(wa_id: str) -> list[str]:
    """Celulares de Argentina: Meta identifica al usuario como 549 + característica + número, pero a veces solo acepta
    enviarle a 54 + característica + 15 + número (pasa con el número de prueba). La característica tiene 2 a 4 dígitos."""
    d = re.sub(r"\D", "", wa_id)
    if not (d.startswith("549") and len(d) == 13):
        return []
    nac = d[3:]
    return [f"54{nac[:n]}15{nac[n:]}" for n in (3, 2, 4)]


def _enviar(wa_id: str, cuerpo: dict) -> tuple[bool, str, str]:
    """Envía al destino guardado para ese número (o al wa_id); si Meta dice que el destinatario no está permitido o no
    existe, prueba las variantes argentinas y recuerda la que funcionó."""
    fila = db.ejecutar("SELECT envio_a FROM wa_vinculos WHERE wa_id=?", (wa_id,), uno=True) if wa_id else None
    primero = (fila or {}).get("envio_a") or wa_id
    ok, wamid, det = _post({**cuerpo, "to": primero})
    if ok or not any(c in det for c in ("131030", "131026")):
        return ok, wamid, det
    for alt in _variantes_ar(wa_id):
        if alt == primero:
            continue
        ok, wamid, det2 = _post({**cuerpo, "to": alt})
        if ok:
            db.ejecutar("UPDATE wa_vinculos SET envio_a=? WHERE wa_id=?", (alt, wa_id))
            return ok, wamid, det2
    return False, "", det


def _post(cuerpo: dict) -> tuple[bool, str, str]:
    """Llama a la API. Devuelve (ok, wamid, detalle). Nunca incluye el token en el detalle."""
    try:
        r = requests.post(_url(f"{_cfg('WA_PHONE_ID')}/messages"), json=cuerpo, timeout=(5, 20),
                          headers={"Authorization": "Bearer " + _cfg("WA_TOKEN")}, allow_redirects=False)
        j = r.json() if r.content else {}
    except (requests.RequestException, ValueError) as e:
        return False, "", f"WhatsApp: sin respuesta ({type(e).__name__})"
    if r.status_code == 200 and j.get("messages"):
        return True, j["messages"][0].get("id", ""), "enviado por WhatsApp"
    err = (j.get("error") or {}) if isinstance(j, dict) else {}
    return False, "", f"WhatsApp {r.status_code}: {err.get('code', '')} {str(err.get('message', ''))[:160]}".strip()


def _puede_enviar(email: str | None) -> str | None:
    if not habilitado():
        return "WhatsApp no está configurado en el servidor."
    if _salientes_mes() >= int(_cfg("WA_MAX_GLOBAL_MES", "3000")):
        return "Se alcanzó el tope mensual de mensajes de WhatsApp del servidor."
    if email and _salientes_mes(email) >= int(_cfg("WA_MAX_MES", "90")):
        return "Llegaste al tope mensual de mensajes de WhatsApp."
    return None


def enviar_texto(wa_id: str, texto: str, email: str | None = None, tipo: str = "texto") -> tuple[bool, str]:
    """Mensaje común: solo funciona dentro de la ventana de 24 h desde el último mensaje del usuario."""
    motivo = _puede_enviar(email)
    if motivo:
        return False, motivo
    ok, wamid, det = _enviar(wa_id, {"messaging_product": "whatsapp", "recipient_type": "individual",
                                     "type": "text", "text": {"preview_url": False, "body": texto[:4000]}})
    if ok:
        _registrar(wamid, email, "out", tipo, "accepted")
    return ok, det


def _var(x, largo: int = 700) -> str:
    """Las variables de plantilla no admiten saltos de línea, tabs ni más de 4 espacios seguidos."""
    s = re.sub(r"[\r\n\t]+", " · ", str(x if x is not None else "-"))
    s = re.sub(r" {4,}", "   ", s).strip() or "-"
    return s[:largo]


def enviar_plantilla(wa_id: str, nombre: str, variables: list, email: str | None = None) -> tuple[bool, str]:
    motivo = _puede_enviar(email)
    if motivo:
        return False, motivo
    ok, wamid, det = _enviar(wa_id, {"messaging_product": "whatsapp", "recipient_type": "individual",
                                     "type": "template", "template": {
                                "name": nombre, "language": {"code": _cfg("WA_IDIOMA", "es_AR")},
                                "components": [{"type": "body", "parameters": [{"type": "text", "text": _var(v)} for v in variables]}]}})
    if ok:
        _registrar(wamid, email, "out", f"plantilla:{nombre}", "accepted")
    return ok, det


def _ventana_abierta(v: dict) -> bool:
    try:
        return dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(v["ultimo_entrante"]) < VENTANA
    except (TypeError, ValueError, KeyError):
        return False


def avisar(email: str, aviso: str, plantilla: str, variables: list, texto_largo: str) -> tuple[bool, str] | None:
    """Avisa al usuario si tiene WhatsApp vinculado y ese aviso activado. None = no corresponde mandar nada."""
    if not habilitado():
        return None
    from . import suscripciones as sus
    if not sus.alcanza(email, "quantpro"):
        return None
    v = _vinculo(email)
    if not v or v["estado"] != "activo" or not v.get("wa_id") or not _avisos_de(v).get(aviso):
        return None
    if _ventana_abierta(v):
        ok, det = enviar_texto(v["wa_id"], texto_largo, email, tipo=f"aviso:{aviso}")
        if ok:
            return ok, det
    return enviar_plantilla(v["wa_id"], plantilla, variables, email)


def vinculado(email: str) -> bool:
    v = _vinculo(email) if habilitado() else None
    return bool(v and v["estado"] == "activo" and v.get("wa_id"))


def _fecha(iso: str | None) -> str:
    try:
        return dt.date.fromisoformat(str(iso)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(iso or "")


def _pct(x) -> str:
    return f"{float(x):+.1f}%".replace(".", ",")


def _usd(x) -> str:
    return f"US$ {float(x):,.0f}".replace(",", ".")


def _ars(x) -> str:
    return f"$ {float(x):,.0f}".replace(",", ".")


def texto_portafolio(v: dict, url: str) -> str:
    """Resumen de la valuación de la cartera del usuario (portafolio.valuar) para mandar por WhatsApp."""
    lin = [f"💼 *Tu cartera hoy* ({_fecha(v.get('fecha'))})"]
    tot = _ars(v.get("total_ars") or 0)
    if v.get("total_usd") is not None:
        tot += f" · {_usd(v['total_usd'])}"
    lin.append(f"Total: {tot}")
    if v.get("ccl"):
        lin.append(f"Dólar CCL: {_ars(v['ccl'])}")
    pos = v.get("posiciones") or []
    if pos:
        lin.append("")
    for x in pos[:12]:
        peso = f"{x['peso']:.0%} · " if x.get("peso") is not None else ""
        gan = f" · {_pct(x['ganancia_pct'])} desde la compra" if x.get("ganancia_pct") is not None else ""
        lin.append(f"• *{x['ticker']}*: {peso}{_ars(x['valor_ars'])}{gan}")
    if len(pos) > 12:
        lin.append(f"…y {len(pos) - 12} activos más.")
    if v.get("efectivo_ars"):
        lin.append(f"• Efectivo: {_ars(v['efectivo_ars'])}")
    if v.get("sin_precio"):
        lin.append(f"\n⚠️ Sin precio hoy: {', '.join(v['sin_precio'][:8])}. El total no los incluye.")
    lin.append(f"\nDetalle, frontera eficiente y simulaciones: {url}?v=portafolio\nNo es asesoramiento financiero.")
    return "\n".join(lin)[:3900]


CARTERAS = {"conservador": "Conservadora", "moderado": "Moderada", "agresivo": "Agresiva", "muy_agresivo": "Muy agresiva"}


def aviso_quant(email: str, res: dict, url: str, texto_largo: str) -> tuple[bool, str] | None:
    if not vinculado(email):
        return None
    m, r = res["modelo"], res["modelo"]["resumen"]
    ops = sorted(m["ordenes"], key=lambda o: o["accion"] != "vender")
    if ops:
        resumen = f"{len(ops)} cambio{'s' if len(ops) != 1 else ''}: la cartera " + ", ".join(
            f"{'VENDE' if o['accion'] == 'vender' else 'COMPRA'} {o['ticker']} {_usd(o['monto_usd'])}"
            for o in ops[:6]) + ("…" if len(ops) > 6 else "") + "."
    else:
        resumen = "Esta vez la cartera modelo no opera."
    if not m.get("nueva"):
        resumen += f" Cartera {_pct(r['retorno'])} contra {_pct(r['sp500'])} del S&P 500."
    nombre = CARTERAS.get(res["perfil"].get("id"), res["perfil"]["nombre"])
    return avisar(email, "quant", "ta_cartera_modelo",
                  [nombre, _fecha(res.get("fecha_señal")), resumen, url], texto_largo)


def aviso_semanal(email: str, resultados: list, url: str) -> tuple[bool, str] | None:
    if not vinculado(email):
        return None
    partes = [f"{r['ticker']}: {r['decision']['decision']}" for r in resultados if "decision" in r]
    if not partes:
        return None
    hoy = dt.date.today().strftime("%d/%m/%Y")
    largo = ["📈 *Tu seguimiento semanal* — " + hoy]
    for r in resultados:
        if "decision" in r:
            d = r["decision"]
            largo.append(f"• *{r['ticker']}*: {titulo(d)} · {linea_corta(d)}")
    largo += ["", f"Informe completo: {url}", "No es asesoramiento financiero."]
    return avisar(email, "semanal", "ta_semanal", [hoy, " · ".join(partes), url], "\n".join(largo))


def _largo_plazo(d: dict) -> str:
    lp = (d.get("largo_plazo") or {}).get("decision")
    return f"A largo plazo: {lp}\n" if lp else ""


def aviso_analisis(email: str | None, res: dict, url: str) -> tuple[bool, str] | None:
    if not email or "decision" not in res or not vinculado(email):
        return None
    d = res["decision"]
    if d.get("plazos"):
        otros = " · ".join(f"{p['nombre']}: {p['decision']}" for k, p in d["plazos"].items() if k != d["plazo"])
        corto = f"{titulo(d)}, puntaje {d['puntaje']} de 100, riesgo {d['riesgo']['nivel'].lower()}."
        largo = (f"✅ *Terminó el análisis de {res['ticker']}*\n*{titulo(d)}*\n{linea_corta(d)}\n\n{(d['plazos'][d['plazo']].get('simple') or {}).get('texto') or str(d.get('resumen', ''))[:700]}\n\n"
                 + (f"💸 *{d['dividendos']['titulo']}*\n{d['dividendos']['texto']}\n\n" if d.get("dividendos") else "") +
                 f"En otros plazos: {otros}\n\nInforme completo: {url}\nEs una evaluación de la página, no una predicción. No es "
                 "asesoramiento financiero.")
        return avisar(email, "analisis", "ta_analisis_listo", [res["ticker"], corto, url], largo)
    corto = f"{d['decision']}, exposición {d['exposicion']:.0%}, confianza {d['confianza']:.0%}."
    largo = (f"✅ *Terminó el análisis de {res['ticker']}*\n{titulo(d)} · exposición {d['exposicion']:.0%} · "
             f"confianza {d['confianza']:.0%}\n{_largo_plazo(d)}Stop {texto_niveles(d)[0]} · objetivo {texto_niveles(d)[1]} · "
             f"horizonte {d['horizonte_dias']} días\n\n{str(d.get('resumen', ''))[:700]}\n\nInforme completo: {url}\n"
             "No es asesoramiento financiero.")
    return avisar(email, "analisis", "ta_analisis_listo", [res["ticker"], corto, url], largo)


# ------------------------------------------------------------------ webhook

def firma_valida(cuerpo: bytes, cabecera: str | None) -> bool:
    secreto = _cfg("WA_APP_SECRET")
    if not secreto or not cabecera or not cabecera.startswith("sha256="):
        return False
    esperado = hmac.new(secreto.encode(), cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado, cabecera.split("=", 1)[1].strip().lower())


def _eventos(payload: dict):
    """Recorre el webhook y devuelve ('mensaje', datos) o ('estado', datos)."""
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return
    for entrada in payload.get("entry") or []:
        for cambio in entrada.get("changes") or []:
            if cambio.get("field") != "messages":
                continue
            v = cambio.get("value") or {}
            if str((v.get("metadata") or {}).get("phone_number_id", "")) != _cfg("WA_PHONE_ID"):
                continue   # eventos de otro número: no son nuestros
            for m in v.get("messages") or []:
                yield "mensaje", m
            for s in v.get("statuses") or []:
                yield "estado", s


def procesar(payload: dict, ctx: "Contexto"):
    iniciar()
    for tipo, d in _eventos(payload):
        try:
            if tipo == "estado":
                errores = "; ".join(f"{e.get('code')} {e.get('title', '')}" for e in d.get("errors") or [])
                db.ejecutar("UPDATE wa_mensajes SET estado=?, actualizado=?, error=? WHERE wamid=?",
                            (str(d.get("status", ""))[:20], db.ahora(), errores[:300], str(d.get("id", ""))))
                continue
            wamid, wa_id = str(d.get("id", "")), re.sub(r"\D", "", str(d.get("from", "")))
            if not wamid or not wa_id:
                continue
            # Meta reintenta, y al despertar el servidor pueden entrar dos copias a la vez: solo una logra anotarlo
            if not db.ejecutar("INSERT INTO wa_mensajes (wamid, direccion, creado) VALUES (?,'in',?) ON CONFLICT (wamid) DO NOTHING "
                               "RETURNING wamid", (wamid, db.ahora()), uno=True):
                continue
            texto = (d.get("text") or {}).get("body") if d.get("type") == "text" else ""
            if d.get("type") == "button":
                texto = (d.get("button") or {}).get("text", "")
            v = _vinculo_por_wa(wa_id)
            _registrar(wamid, v["email"] if v else None, "in", str(d.get("type", ""))[:20], "recibido")
            if v:
                db.ejecutar("UPDATE wa_vinculos SET ultimo_entrante=? WHERE email=?", (db.ahora(), v["email"]))
            if oficina_wa.atender(d, wa_id, ctx.url_base()):
                continue                             # era un botón o un pedido del administrador para la oficina
            respuesta = responder(texto or "", wa_id, v, ctx)
            if respuesta:
                v2 = _vinculo_por_wa(wa_id)          # puede haber quedado vinculado recién, con «ALTA»
                enviar_texto(wa_id, respuesta, v2["email"] if v2 else None, tipo="respuesta")
        except Exception:  # noqa: BLE001
            LOG.exception("Error procesando un evento de WhatsApp")


# ------------------------------------------------------------------ bot de comandos

class Contexto:
    """Lo que el bot necesita de la aplicación, inyectado desde app.py (así este módulo no depende de app.py)."""

    def __init__(self, url_base, analizar=None, ultimo_analisis=None, cartera_quant=None, seguidos=None,
                 portafolio=None):
        self.url_base = url_base            # función () -> url pública con «/» al final
        self.analizar = analizar            # función (email, ticker) -> (ok, mensaje)
        self.ultimo_analisis = ultimo_analisis or db.ultimo_analisis
        self.cartera_quant = cartera_quant  # función (email) -> texto o None
        self.seguidos = seguidos or (lambda e: [s["ticker"] for s in db.seguimientos(e)])
        self.portafolio = portafolio        # función (email) -> texto o None (si no cargó su cartera)


def _menu(url: str) -> str:
    return ("🤖 *TradingAgents-AR* — escribí en mayúsculas o minúsculas:\n"
            "• Un ticker (ej. *AAPL*, *GGAL*): el último análisis\n"
            "• *ANALIZAR AAPL*: un análisis nuevo (tarda unos minutos, te aviso)\n"
            "• *PORTAFOLIO*: cómo está tu cartera hoy\n"
            "• *CARTERA*: la cartera modelo que seguís y sus cambios\n"
            "• *SEGUIDOS*: los activos que seguís\n"
            "• *PLANES*: precios y opciones de suscripción\n"
            "• *PAGAR INVESTOR* o *PAGAR QUANT PRO*: obtener el enlace de pago, si está habilitado\n"
            "• *PERSONA* y tu consulta: hablar con alguien del equipo\n"
            "• *BAJA*: dejar de recibir mensajes\n\n"
            f"Todo lo demás, en la página: {url}\nNo es asesoramiento financiero.")


def _normalizar_comando(texto: str) -> str:
    """Acepta las variantes de escritura/copia de WhatsApp sin interpretar texto libre como comandos."""
    texto = unicodedata.normalize("NFKC", texto)
    # Los mensajes copiados pueden incluir marcas invisibles de formato/dirección.
    texto = "".join(c for c in texto if unicodedata.category(c) != "Cf")
    t = re.sub(r"\s+", " ", texto).strip()
    # Elimina solo envolturas completas y equilibradas (Markdown/comillas).
    # El contenido sigue sujeto a los patrones exactos de cada comando.
    pares = (("```", "```"), ("**", "**"), ("*", "*"), ("`", "`"),
             ("_", "_"), ('"', '"'), ("'", "'"), ("«", "»"), ("“", "”"), ("‘", "’"))
    for _ in range(4):
        for inicio, fin in pares:
            if len(t) > len(inicio) + len(fin) and t.startswith(inicio) and t.endswith(fin):
                t = t[len(inicio):-len(fin)].strip()
                break
        else:
            break
    return t.upper()


# ------------------------------------------------------------------ consultas a una persona

def _admin_wa() -> str | None:
    """Número vinculado del administrador (WA_ADMIN_EMAIL), para reenviarle las consultas."""
    adm = os.getenv("WA_ADMIN_EMAIL", "").strip().lower()
    if not adm:
        return None
    f = db.ejecutar("SELECT wa_id FROM wa_vinculos WHERE email=? AND estado='activo'", (adm,), uno=True)
    return f["wa_id"] if f else None


def _consulta_persona(wa_id: str, texto: str, email: str | None) -> str:
    """Guarda la consulta, avisa al administrador (mail y, si se puede, WhatsApp) y le da un código para responder."""
    import secrets
    from . import notificar
    db.ejecutar("""CREATE TABLE IF NOT EXISTS wa_consultas (
        codigo TEXT PRIMARY KEY, wa_id TEXT NOT NULL, email TEXT, texto TEXT, creado TEXT, respondida TEXT)""")
    codigo = secrets.token_hex(2).upper()
    db.ejecutar("INSERT INTO wa_consultas (codigo, wa_id, email, texto, creado) VALUES (?,?,?,?,?)",
                (codigo, wa_id, email, texto[:1500], db.ahora()))
    numero_oculto = f"+{wa_id[:4]}···{wa_id[-3:]}"
    aviso = (f"💬 Consulta {codigo} de {numero_oculto}{' (' + email + ')' if email else ''}:\n{texto[:1500]}\n\n"
             f"Para contestarle escribí acá: RESPONDER {codigo} y tu respuesta (tenés 24 h).")
    adm = os.getenv("WA_ADMIN_EMAIL", "").strip()
    if adm:
        html = "<div style='font-family:Arial'><pre style='white-space:pre-wrap;font-family:inherit'>" + \
               __import__("html").escape(aviso) + "</pre></div>"
        try:
            notificar.enviar_html(adm, f"Consulta {codigo} por WhatsApp — TradingAgents AR", html)
        except Exception:  # noqa: BLE001
            LOG.exception("no se pudo mandar el mail de la consulta")
    adm_wa = _admin_wa()
    if adm_wa and adm_wa != wa_id:
        enviar_texto(adm_wa, aviso, os.getenv("WA_ADMIN_EMAIL", "").strip().lower(), tipo="consulta")
    return ("Gracias 🙌 Le pasamos tu consulta a una persona del equipo y te contestamos por acá lo antes posible "
            "(normalmente en el día). Mientras tanto podés escribir HOLA para ver lo que puedo hacer solo.")


def _responder_consulta(texto: str, wa_id: str) -> str | None:
    """El administrador contesta: RESPONDER <código> <texto>."""
    if wa_id != _admin_wa():
        return None
    m = re.fullmatch(r"(?is)\s*RESPONDER\s+([0-9A-F]{4})\s+(.+)", texto)
    if not m:
        return "Para contestar: RESPONDER <código> <tu respuesta>."
    f = db.ejecutar("SELECT * FROM wa_consultas WHERE codigo=?", (m.group(1).upper(),), uno=True)
    if not f:
        return "No encontré esa consulta."
    ok, det = enviar_texto(f["wa_id"], "👤 Respuesta del equipo de TradingAgents AR:\n" + m.group(2).strip()[:3500],
                           f.get("email"), tipo="respuesta")
    if not ok:
        return f"No se pudo enviar (puede que hayan pasado más de 24 h desde su mensaje): {det[:160]}"
    db.ejecutar("UPDATE wa_consultas SET respondida=? WHERE codigo=?", (db.ahora(), f["codigo"]))
    return f"✅ Respuesta enviada a la consulta {f['codigo']}."


def responder(texto: str, wa_id: str, v: dict | None, ctx: Contexto) -> str | None:
    url = ctx.url_base()
    t = _normalizar_comando(texto)
    if t.startswith("RESPONDER "):
        r = _responder_consulta(texto, wa_id)
        if r:
            return r
    mp = re.match(r"(?is)\s*(?:PERSONA|CONSULTA|HABLAR CON UNA PERSONA)\b[\s:,.-]*(.*)", unicodedata.normalize("NFKC", texto))
    if mp:
        if not mp.group(1).strip():
            return "Contanos tu consulta en un solo mensaje, empezando con PERSONA. Por ejemplo: PERSONA ¿cómo cancelo mi plan?"
        return _consulta_persona(wa_id, mp.group(1).strip(), v["email"] if v else None)
    m = re.fullmatch(r"(?:ALTA|VINCULAR)\s*([A-Z0-9]{6})", t)
    if m:
        email = _vincular(m.group(1), wa_id)
        if not email:
            return ("Ese código no sirve o ya venció. Pedí uno nuevo en la página, en Mis estrategias → WhatsApp: " + url)
        usuario, dominio = email.split("@", 1)
        return (f"✅ Listo: este WhatsApp quedó vinculado a {usuario[:2]}***@{dominio}.\n"
                "Te vamos a avisar acá según lo que elegiste en la página. Para dejar de recibir mensajes, escribí BAJA.\n\n"
                + _menu(url))
    if t in ("BAJA", "STOP", "CANCELAR", "DESUSCRIBIR"):
        if v:
            dar_de_baja(v["email"])
            return "Listo, no te mandamos más mensajes por WhatsApp. Para volver, vinculá el número de nuevo desde la página."
        return "Este número no está vinculado a ninguna cuenta: no te vamos a mandar mensajes."
    if not v:
        return ("Hola 👋 Para usar TradingAgents-AR por WhatsApp, entrá a la página con tu mail y en "
                f"Mis estrategias → WhatsApp tocá «Conectar»: {url}\n\n"
                "Si querés hablar con una persona del equipo, escribí PERSONA y tu consulta.")
    email = v["email"]
    if t in ("", "HOLA", "AYUDA", "MENU", "MENÚ", "?", "INICIO"):
        return _menu(url)
    if t in ("PLANES", "PRECIO", "PRECIOS", "SUSCRIPCION", "SUSCRIPCIÓN"):
        from . import suscripciones as sus
        mensaje = ("*TradingAgents AR — Planes mensuales (ARS)*\n"
                   "• Free: $0\n• Investor: $7.900\n• Quant Pro: $14.900\n"
                   "Oferta fundadora: Investor $5.900 y Quant Pro $10.900 durante los primeros 3 cobros, si hay cupo.\n")
        if not sus.cobro_habilitado(email):
            return mensaje + f"Los cobros todavía no están habilitados. Más información: {url}"
        modo = "PILOTO DE PRUEBA — sin dinero real.\n" if sus.piloto() else ""
        return (modo + mensaje + "Para recibir el enlace oficial de Mercado Pago, escribí *PAGAR INVESTOR* "
                "o *PAGAR QUANT PRO*. La suscripción es mensual y se puede cancelar. "
                "No se activa un plan pago hasta que Mercado Pago confirme el cobro.")
    pago = re.fullmatch(r"PAGAR\s+(INVESTOR|QUANT\s*PRO)", t)
    if pago:
        from . import suscripciones as sus
        plan = "investor" if pago.group(1) == "INVESTOR" else "quantpro"
        if not sus.cobro_habilitado(email):
            return "Los cobros todavía no están habilitados."
        try:
            j = sus.crear(email, plan)
        except HTTPException as exc:
            return f"No se pudo generar el enlace: {exc.detail}"
        monto = f"$ {j['monto']:,.0f}".replace(",", ".")
        fundador = (f" Durante tus próximos {j.get('cobros_fundador_restantes',3)} cobros con descuento; después $ {sus.PLANES[plan]['precio']:,.0f}."
                    .replace(",", ".") if j["fundador"] else "")
        modo = "PILOTO DE PRUEBA — sin dinero real.\n" if sus.piloto() else ""
        return (f"{modo}*TradingAgents AR – {sus.PLANES[plan]['nombre']}*\n{monto} ARS por mes."
                f"{fundador} Cobro mensual automático, cancelable.\n"
                f"Continuá solo si querés contratar, en Mercado Pago: {j['init_point']}\n"
                "TradingAgents AR no recibe los datos de tu tarjeta.")
    # El vínculo puede seguir existiendo tras una baja o vencimiento. Los comandos de
    # contratación y BAJA siguen disponibles, pero no las herramientas del plan pago.
    from . import suscripciones as sus
    if not sus.alcanza(email, "quantpro"):
        return ("Tu plan actual no incluye las herramientas de WhatsApp. Escribí *PLANES* para ver las opciones "
                "o *PAGAR QUANT PRO* para contratar, si está habilitado.")
    if t in ("PORTAFOLIO", "PORTFOLIO", "MI CARTERA", "MICARTERA", "TENENCIA"):
        txt = ctx.portafolio(email) if ctx.portafolio else None
        return txt or ("Todavía no cargaste tu cartera. Subila en la página, en Mi cartera hoy: "
                       f"{url}?v=portafolio")
    if t in ("CARTERA", "QUANT"):
        txt = ctx.cartera_quant(email) if ctx.cartera_quant else None
        return txt or ("Todavía no tenés cartera del analista quant. Armala en la página, en Analista quant: "
                       f"{url}?v=quant")
    if t in ("SEGUIDOS", "ESTRATEGIAS", "LISTA"):
        lista = ctx.seguidos(email)
        return ("Seguís: " + ", ".join(lista) + f".\nEscribí un ticker para ver su último análisis.") if lista else \
            f"Todavía no seguís ningún activo. Agregalos en la página: {url}?v=estrategias"
    m = re.fullmatch(r"ANALIZ(?:AR|A)\s+([A-Z0-9./\-]{1,15})", t)
    if m:
        tk = m.group(1).replace(".BA", "")
        if not RE_TICKER.match(tk):
            return "Ese ticker no parece válido. Probá, por ejemplo, ANALIZAR AAPL."
        if not ctx.analizar:
            return f"Los análisis nuevos se piden desde la página: {url}"
        ok, msg = ctx.analizar(email, tk)
        return msg
    tk = t.replace(".BA", "")
    if RE_TICKER.match(tk) and " " not in tk and len(tk) <= 10:
        a = ctx.ultimo_analisis(email, tk)
        if not a:
            return f"Todavía no hay un análisis tuyo de {tk}. Escribí *ANALIZAR {tk}* y te aviso cuando esté listo."
        cuando = _fecha(a.get("fecha"))
        expo = f"{a['exposicion']:.0%}" if a.get("exposicion") is not None else "-"
        return (f"📄 *{tk}* — análisis del {cuando}\n{a.get('decision', '-')} · exposición {expo}\n"
                f"{str(a.get('resumen') or '')[:600]}\n\nCompleto: {url}?r={a['id']}\n"
                f"Para uno nuevo: ANALIZAR {tk}. No es asesoramiento financiero.")
    return "No entendí 🙂\n\n" + _menu(url)


# ------------------------------------------------------------------ rutas

class PedidoAvisos(BaseModel):
    quant: bool | None = None
    semanal: bool | None = None
    analisis: bool | None = None


def register(app, requiere_sesion, ctx_factory):
    """Agrega las rutas. ctx_factory() devuelve un Contexto (se arma cuando la app ya está lista)."""
    @app.get("/api/whatsapp/webhook")
    def verificar(request: Request):
        q = request.query_params
        if (habilitado() and q.get("hub.mode") == "subscribe"
                and hmac.compare_digest(q.get("hub.verify_token", ""), _cfg("WA_VERIFY_TOKEN"))):
            return PlainTextResponse(q.get("hub.challenge", ""))
        raise HTTPException(403, "Verificación inválida.")

    @app.post("/api/whatsapp/webhook")
    async def recibir(request: Request, tareas: BackgroundTasks):
        if not habilitado():
            raise HTTPException(404, "WhatsApp no está configurado.")
        cuerpo = await request.body()
        if len(cuerpo) > 1_000_000 or not firma_valida(cuerpo, request.headers.get("x-hub-signature-256")):
            raise HTTPException(401, "Firma inválida.")
        try:
            payload = json.loads(cuerpo)
        except ValueError:
            raise HTTPException(400, "Cuerpo inválido.") from None
        tareas.add_task(procesar, payload, ctx_factory())   # se responde 200 enseguida, como pide Meta
        return {"ok": True}

    @app.get("/api/whatsapp")
    def ver(request: Request):
        return estado(requiere_sesion(request))

    @app.post("/api/whatsapp/vincular")
    def vincular(request: Request):
        email = requiere_sesion(request)
        from . import suscripciones
        suscripciones.requiere_plan(email, "whatsapp")
        if not habilitado():
            raise HTTPException(503, "WhatsApp todavía no está disponible.")
        return nuevo_codigo(email)

    @app.post("/api/whatsapp/avisos")
    def avisos(p: PedidoAvisos, request: Request):
        return guardar_avisos(requiere_sesion(request), p.model_dump(exclude_none=True))

    @app.post("/api/whatsapp/baja")
    def baja(request: Request):
        return dar_de_baja(requiere_sesion(request))
