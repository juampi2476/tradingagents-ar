"""Planes y suscripciones mensuales con Mercado Pago (suscripciones sin plan asociado, «preapproval»).

Planes: Free, Investor y Quant Pro. Cada usuario nuevo (o existente, la primera vez que entra después de activar los
planes) tiene 7 días de prueba de Quant Pro sin tarjeta. Los primeros 100 suscriptores pagan el precio fundador
durante sus primeros 3 cobros; después la suscripción pasa sola al precio normal.

Nunca se confía en el contenido de una notificación: cada aviso de Mercado Pago solo dispara una consulta a la API
(con el token del servidor) y el acceso se calcula con lo que devuelve Mercado Pago.

Variables de entorno:
  MP_SUS_ACCESS_TOKEN     token de la cuenta que cobra (TEST-… en pruebas, APP_USR-… en producción)
  MP_SUS_WEBHOOK_SECRET   clave secreta de las notificaciones (panel de Mercado Pago → Webhooks)
  SUSCRIPCIONES_ACTIVAS   "1" aplica los límites por plan. Sin esto, todos usan todo como hasta ahora.
  COBRO_REAL_SOLO_PARA    (solo producción, con SUSCRIPCIONES_ACTIVAS apagado) mail único para el que se prenden
                          planes y cobros reales, para probar un pago de verdad sin afectar a los demás.
  CUENTAS_SIN_CARGO       mails (separados por coma) con acceso completo, sin límites y sin cobro.
  MP_SUS_PAGADOR_PRUEBA   (solo pruebas) mail del usuario de prueba comprador de Mercado Pago
  PUBLIC_URL / RENDER_EXTERNAL_URL  url pública para la vuelta del checkout y las notificaciones
"""
from __future__ import annotations

import datetime as dt
import calendar
import hashlib
import hmac
import logging
import os
import re
import threading
from urllib.parse import urlsplit

import requests
from fastapi import BackgroundTasks, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel

from . import db

LOG = logging.getLogger(__name__)
API = "https://api.mercadopago.com"
UTC = dt.timezone.utc

PLANES = {
    "free": {"nombre": "Free", "precio": 0, "fundador": 0, "analisis_mes": 3, "orden": 0},
    "investor": {"nombre": "Investor", "precio": 7900, "fundador": 5900, "analisis_mes": 15, "orden": 1},
    "quantpro": {"nombre": "Quant Pro", "precio": 14900, "fundador": 10900, "analisis_mes": 40, "orden": 2},
}
PAGOS = ("investor", "quantpro")
CUPO_FUNDADOR = 100
COBROS_FUNDADOR = 3
DIAS_PRUEBA = 7
CARTERA_FREE_MAX = 5          # activos que se pueden cargar en la cartera con el plan Free

# Qué plan mínimo necesita cada herramienta (las claves se usan en app.py con requiere_plan)
FUNCIONES = {
    "optimizar": ("investor", "la optimización Markowitz"),
    "montecarlo": ("investor", "Monte Carlo y las pruebas de estrés"),
    "plan": ("investor", "el plan de rebalanceo"),
    "semanal": ("investor", "el seguimiento semanal por mail"),
    "excel": ("investor", "la exportación a Excel"),
    "mercado": ("quantpro", "la cartera óptima con todo el mercado"),
    "quant": ("quantpro", "el analista quant"),
    "optima": ("quantpro", "la cartera óptima por simulación"),
    "whatsapp": ("quantpro", "los avisos y el bot por WhatsApp"),
    "frecuencia_alta": ("quantpro", "el mail diario o dos veces por día de tus estrategias"),
    "resumen_diario": ("investor", "el resumen diario del mercado"),
    "screener": ("investor", "el screener de activos"),
    "comparador": ("investor", "el comparador de activos"),
    "mapa_cartera": ("investor", "el mapa de calor de tu cartera"),
}

RE_ID = re.compile(r"[A-Za-z0-9-]{1,64}\Z")
_LOCK = threading.Lock()
_INICIADO = False


# ------------------------------------------------------------------ configuración

STAGING = "https://tradingagents-ar-staging.onrender.com"
PRODUCCION = "https://tradingagents-ar.onrender.com"


def piloto() -> bool:
    return os.getenv("MP_SUS_PILOTO") == "1"


def _piloto_valido(email: str | None) -> bool:
    permitido = os.getenv("MP_SUS_TEST_ALLOWED_EMAIL", "").strip().casefold()
    comprador = os.getenv("MP_SUS_PAGADOR_PRUEBA", "").strip()
    vendedor = os.getenv("MP_SUS_VENDEDOR_PRUEBA_ID", "").strip()
    return (url_base() == STAGING
            and (os.getenv("RENDER_EXTERNAL_URL") or STAGING).rstrip("/") == STAGING
            and bool(permitido) and bool(email) and email.strip().casefold() == permitido
            and bool(re.fullmatch(r"test_user_[0-9]+@testuser\.com", comprador, re.I))
            and vendedor.isdigit())


def sin_cargo(email: str | None) -> bool:
    """Cuenta designada en CUENTAS_SIN_CARGO: acceso completo, sin límite de análisis y sin cobro."""
    if not email:
        return False
    lista = {m.strip().casefold() for m in re.split(r"[,;\s]+", os.getenv("CUENTAS_SIN_CARGO", "")) if m.strip()}
    return email.strip().casefold() in lista


def activas(email: str | None = None) -> bool:
    if piloto():
        return _piloto_valido(email)
    if url_base() == STAGING:
        return False  # nunca activar cobros/límites para todos los visitantes del staging público
    if url_base() == PRODUCCION and modo_prueba():
        return False  # las claves/datos de prueba jamás habilitan la producción
    if os.getenv("SUSCRIPCIONES_ACTIVAS") == "1":
        return True
    solo = os.getenv("COBRO_REAL_SOLO_PARA", "").strip().casefold()
    return bool(solo) and url_base() == PRODUCCION and bool(email) and email.strip().casefold() == solo


def cobro_configurado() -> bool:
    return bool(os.getenv("MP_SUS_ACCESS_TOKEN"))


def cobro_habilitado(email: str | None = None) -> bool:
    """Permiso para nuevos cobros, separado de la consulta/cancelación de cobros existentes."""
    return (activas(email) and cobro_configurado() and bool(os.getenv("MP_SUS_WEBHOOK_SECRET", "").strip())
            and urlsplit(url_base()).scheme == "https")


def modo_prueba() -> bool:
    return piloto() or os.getenv("MP_SUS_ACCESS_TOKEN", "").startswith("TEST-") or bool(os.getenv("MP_SUS_PAGADOR_PRUEBA"))


def url_base() -> str:
    return (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "https://tradingagents-ar.onrender.com").rstrip("/")


def _ahora() -> dt.datetime:
    return dt.datetime.now(UTC)


def _iso(d: dt.datetime | None) -> str | None:
    return d.astimezone(UTC).isoformat(timespec="seconds") if d else None


def _fecha(s) -> dt.datetime | None:
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=UTC)
    except ValueError:
        return None


def iniciar() -> None:
    global _INICIADO
    if _INICIADO:
        return
    with _LOCK:
        if _INICIADO:
            return
        db.ejecutar("""CREATE TABLE IF NOT EXISTS suscripciones (
            email TEXT PRIMARY KEY, prueba_hasta TEXT, plan TEXT, estado TEXT, preapproval_id TEXT UNIQUE,
            monto REAL, fundador INTEGER NOT NULL DEFAULT 0, cobros INTEGER NOT NULL DEFAULT 0,
            pagado_hasta TEXT, plan_pagado TEXT, alta TEXT, baja TEXT, init_point TEXT, actualizado TEXT, consultado REAL,
            preapproval_pagado_id TEXT)""")
        # Migración aditiva: distingue un período pago anterior de un pago de la suscripción actual.
        if db.ES_PG:
            db.ejecutar("ALTER TABLE suscripciones ADD COLUMN IF NOT EXISTS preapproval_pagado_id TEXT")
        elif not any(c.get("name") == "preapproval_pagado_id" for c in db.ejecutar("PRAGMA table_info(suscripciones)", todos=True)):
            db.ejecutar("ALTER TABLE suscripciones ADD COLUMN preapproval_pagado_id TEXT")
        db.ejecutar("""CREATE TABLE IF NOT EXISTS plan_uso (
            email TEXT NOT NULL, mes TEXT NOT NULL, analisis INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (email, mes))""")
        db.ejecutar("""CREATE TABLE IF NOT EXISTS suscripciones_eventos (
            clave TEXT PRIMARY KEY, recibido TEXT)""")
        db.ejecutar("""CREATE TABLE IF NOT EXISTS suscripciones_tramites (
            numero TEXT PRIMARY KEY, tipo TEXT NOT NULL, email TEXT NOT NULL, token_hash TEXT, creado TEXT NOT NULL,
            confirmado TEXT, resultado TEXT, preapproval_id TEXT, iniciado TEXT)""")
        for col in ("preapproval_id","iniciado"):
            if db.ES_PG:
                db.ejecutar(f"ALTER TABLE suscripciones_tramites ADD COLUMN IF NOT EXISTS {col} TEXT")
            elif not any(c.get("name") == col for c in db.ejecutar("PRAGMA table_info(suscripciones_tramites)",todos=True)):
                db.ejecutar(f"ALTER TABLE suscripciones_tramites ADD COLUMN {col} TEXT")
        # Enlaces viejos no se asocian a ciegas con una suscripción nueva.
        db.ejecutar("UPDATE suscripciones_tramites SET preapproval_id=(SELECT s.preapproval_id FROM suscripciones s "
                    "WHERE s.email=suscripciones_tramites.email AND s.alta IS NOT NULL AND s.alta<=suscripciones_tramites.creado) "
                    "WHERE preapproval_id IS NULL AND token_hash IS NOT NULL")
        # Reserva persistente, con unicidad por cupo y por cuenta. Incluye checkouts abiertos.
        db.ejecutar("""CREATE TABLE IF NOT EXISTS suscripciones_fundadores (
            email TEXT PRIMARY KEY, cupo INTEGER NOT NULL UNIQUE, asignado TEXT NOT NULL)""")
        db.ejecutar("""CREATE TABLE IF NOT EXISTS suscripciones_fundadores_cobros (
            pid TEXT PRIMARY KEY, email TEXT NOT NULL, cobros INTEGER NOT NULL DEFAULT 0)""")
        # Migración idempotente del historial que aún existe en la tabla antigua.
        for f in db.ejecutar("SELECT email,preapproval_id,cobros FROM suscripciones WHERE fundador=1 AND preapproval_id IS NOT NULL ORDER BY alta,actualizado,email", todos=True) or []:
            if _reservar_fundador(f["email"]):
                _guardar_cobros_fundador(f["email"], f["preapproval_id"], int(f.get("cobros") or 0))
            else:
                LOG.error("historial fundador supera el cupo; requiere conciliación")
        _INICIADO = True


def _fila(email: str) -> dict | None:
    iniciar()
    return db.ejecutar("SELECT * FROM suscripciones WHERE email=?", (email,), uno=True)


def _asegurar(email: str) -> dict:
    """Crea la fila del usuario con sus 7 días de prueba la primera vez que se lo ve con los planes activos."""
    f = _fila(email)
    if f:
        return f
    prueba = _iso(_ahora() + dt.timedelta(days=DIAS_PRUEBA)) if activas(email) else None
    db.ejecutar("INSERT INTO suscripciones (email, prueba_hasta, actualizado) VALUES (?,?,?) ON CONFLICT (email) DO NOTHING",
                (email, prueba, _iso(_ahora())))
    return _fila(email)


def _actualizar(email: str, **campos) -> None:
    campos["actualizado"] = _iso(_ahora())
    sets = ", ".join(f"{k}=?" for k in campos)
    db.ejecutar(f"UPDATE suscripciones SET {sets} WHERE email=?", tuple(campos.values()) + (email,))


def _actualizar_pid(email: str, pid: str, **campos) -> bool:
    campos["actualizado"] = _iso(_ahora())
    sets = ", ".join(f"{k}=?" for k in campos)
    return bool(db.ejecutar(f"UPDATE suscripciones SET {sets} WHERE email=? AND preapproval_id=? RETURNING email",
                            tuple(campos.values()) + (email,pid), uno=True))


# ------------------------------------------------------------------ plan efectivo y límites

def _suscripcion_vigente(f: dict | None) -> str | None:
    """El acceso pago exige un cobro confirmado; la prueba de 7 días se decide aparte."""
    if not f:
        return None
    ahora = _ahora()
    pagado = _fecha(f.get("pagado_hasta"))
    if pagado and pagado > ahora and f.get("plan_pagado") in PAGOS:
        return f["plan_pagado"]
    return None


def plan_de(email: str | None, *, iniciar_prueba: bool = True) -> dict:
    """{"plan", "origen": suscripcion|prueba|free|sin_limites, ...}. Con los planes apagados, todos tienen todo."""
    if not activas(email):
        return {"plan": "quantpro", "origen": "sin_limites"}
    if not email:
        return {"plan": "free", "origen": "free"}
    if sin_cargo(email):
        return {"plan": "quantpro", "origen": "sin_cargo"}
    f = _asegurar(email) if iniciar_prueba else _fila(email)
    if not f:
        return {"plan": "free", "origen": "free"}
    p = _suscripcion_vigente(f)
    if p:
        return {"plan": p, "origen": "suscripcion"}
    prueba = _fecha(f.get("prueba_hasta"))
    if prueba and prueba > _ahora():
        return {"plan": "quantpro", "origen": "prueba", "prueba_hasta": f["prueba_hasta"]}
    return {"plan": "free", "origen": "free"}


def alcanza(email: str | None, minimo: str) -> bool:
    return PLANES[plan_de(email)["plan"]]["orden"] >= PLANES[minimo]["orden"]


def requiere_plan(email: str | None, funcion: str) -> None:
    """Corta con 402 si el plan del usuario no incluye esa herramienta."""
    minimo, que = FUNCIONES[funcion]
    if not alcanza(email, minimo):
        raise HTTPException(402, f"Para usar {que} necesitás el plan {PLANES[minimo]['nombre']}. "
                                 "Mirá los planes en «Mi plan».")


def _mes() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).strftime("%Y-%m")


def uso_mes(email: str) -> int:
    iniciar()
    f = db.ejecutar("SELECT analisis FROM plan_uso WHERE email=? AND mes=?", (email, _mes()), uno=True)
    return int(f["analisis"]) if f else 0


def consumir_analisis(email: str | None) -> None:
    """Cuenta un análisis con IA del mes; corta con 402 si ya usó los de su plan."""
    if not activas(email) or sin_cargo(email):
        return
    if not email:
        raise HTTPException(401, "Entrá con tu mail para pedir análisis con IA.")
    tope = PLANES[plan_de(email)["plan"]]["analisis_mes"]
    iniciar()
    db.ejecutar("INSERT INTO plan_uso (email, mes, analisis) VALUES (?,?,1) "
                "ON CONFLICT (email, mes) DO UPDATE SET analisis=plan_uso.analisis+1", (email, _mes()))
    if uso_mes(email) > tope:
        devolver_analisis(email)
        raise HTTPException(402, f"Ya usaste los {tope} análisis con IA de este mes de tu plan. "
                                 "Pasate a un plan superior en «Mi plan» o esperá al mes que viene.")


def devolver_analisis(email: str | None) -> None:
    if activas(email) and email:
        db.ejecutar("UPDATE plan_uso SET analisis=analisis-1 WHERE email=? AND mes=? AND analisis>0", (email, _mes()))


def max_activos_cartera(email: str | None) -> int | None:
    return None if alcanza(email, "investor") else CARTERA_FREE_MAX


# ------------------------------------------------------------------ Mercado Pago

class ErrorMP(Exception):
    pass


def _mp(metodo: str, ruta: str, **kw) -> dict:
    token = os.getenv("MP_SUS_ACCESS_TOKEN", "")
    if not token:
        raise ErrorMP("cobro no configurado")
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    headers.update(kw.pop("headers", {}))
    try:
        r = requests.request(metodo, API + ruta, headers=headers, timeout=(5, 15), allow_redirects=False, **kw)
    except requests.RequestException as e:
        raise ErrorMP(f"sin conexión con Mercado Pago ({type(e).__name__})") from None
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code not in (200, 201):
        # El mensaje del proveedor puede contener información del titular o del pagador.
        LOG.warning("Mercado Pago %s respondió %s", metodo, r.status_code)
        raise ErrorMP(f"Mercado Pago respondió {r.status_code}")
    if not isinstance(j, dict):
        raise ErrorMP("respuesta inesperada de Mercado Pago")
    return j


def _tiene_cupo(email: str) -> bool:
    return bool(db.ejecutar("SELECT cupo FROM suscripciones_fundadores WHERE email=?", (email,), uno=True))


def _reservar_fundador(email: str) -> bool:
    """La restricción UNIQUE arbitra solicitudes concurrentes, incluso en distintos procesos."""
    if _tiene_cupo(email):
        return True
    ocupados = {r["cupo"] for r in db.ejecutar("SELECT cupo FROM suscripciones_fundadores", todos=True) or []}
    for cupo in range(1, CUPO_FUNDADOR + 1):
        if cupo in ocupados:
            continue
        if db.ejecutar("INSERT INTO suscripciones_fundadores (email,cupo,asignado) VALUES (?,?,?) "
                       "ON CONFLICT DO NOTHING RETURNING cupo", (email, cupo, _iso(_ahora())), uno=True):
            return True
        if _tiene_cupo(email):
            return True
    return False


def _guardar_cobros_fundador(email: str, pid: str, n: int) -> None:
    # El conteo por contrato no retrocede con un reintegro ni se reinicia al cambiar de plan.
    db.ejecutar("INSERT INTO suscripciones_fundadores_cobros (pid,email,cobros) VALUES (?,?,?) "
                "ON CONFLICT (pid) DO UPDATE SET cobros=CASE WHEN excluded.cobros > suscripciones_fundadores_cobros.cobros "
                "THEN excluded.cobros ELSE suscripciones_fundadores_cobros.cobros END "
                "WHERE suscripciones_fundadores_cobros.email=excluded.email",
                (pid, email, n))


def _cobros_fundador(email: str) -> int:
    f = db.ejecutar("SELECT COALESCE(SUM(cobros),0) AS n FROM suscripciones_fundadores_cobros WHERE email=?", (email,), uno=True)
    return int((f or {}).get("n") or 0)


def _registrar_fundador(email: str, pid: str, facturas: list[dict]) -> None:
    if not _tiene_cupo(email):
        return
    ids = {str(c["payment"]["id"]) for c in facturas
           if str(c.get("preapproval_id")) == pid and isinstance(c.get("payment"), dict)
           and c["payment"].get("id") and c["payment"].get("status") in ("approved", "refunded", "charged_back")}
    _guardar_cobros_fundador(email, pid, len(ids))


def cupos_fundador_restantes() -> int:
    iniciar()
    f = db.ejecutar("SELECT COUNT(*) AS n FROM suscripciones_fundadores", uno=True)
    return max(0, CUPO_FUNDADOR - int((f or {}).get("n") or 0))


def _fundador_restantes(email: str) -> int:
    if not (_tiene_cupo(email) or cupos_fundador_restantes() > 0):
        return 0
    return max(0, COBROS_FUNDADOR - _cobros_fundador(email))


def crear(email: str, plan: str, email_mp: str | None = None, confirmar_cambio: bool = False) -> dict:
    """Crea la suscripción pendiente en Mercado Pago y devuelve el enlace donde el usuario carga su tarjeta."""
    if plan not in PAGOS:
        raise HTTPException(400, "Plan inválido.")
    if sin_cargo(email):
        raise HTTPException(409, "Tu cuenta ya tiene acceso completo sin cargo; no hace falta suscribirse.")
    if not cobro_habilitado(email):
        raise HTTPException(503, "Las suscripciones todavía no están habilitadas.")
    if piloto():
        # Comprobación con Mercado Pago antes de cada alta: no basta con el prefijo del token.
        try:
            vendedor = _mp("GET", "/users/me")
        except ErrorMP:
            raise HTTPException(503, "No se pudo verificar al vendedor de prueba.")
        if (str(vendedor.get("id")) != os.getenv("MP_SUS_VENDEDOR_PRUEBA_ID")
                or "test_user" not in (vendedor.get("tags") or [])
                or vendedor.get("site_id") != "MLA"):
            raise HTTPException(503, "El piloto requiere un vendedor de prueba argentino verificado.")
    _asegurar(email)
    reserva = "crear:" + hashlib.sha256(email.encode()).hexdigest()
    # Reserva atómica persistida: bloquea duplicados incluso entre procesos del servidor.
    if not db.ejecutar("INSERT INTO suscripciones_eventos (clave, recibido) VALUES (?,?) "
                       "ON CONFLICT (clave) DO NOTHING RETURNING clave", (reserva, _iso(_ahora())), uno=True):
        raise HTTPException(409, "Ya hay una solicitud en revisión. Revisá Mi plan o contactá a soporte.")
    try:
        return _crear_reservada(email, plan, email_mp, reserva, confirmar_cambio)
    except HTTPException as exc:
        # Ante un resultado remoto incierto no repetir automáticamente la creación.
        # Una reserva retenida requiere reconciliación con Mercado Pago antes de quitarla.
        if exc.status_code != 502:
            db.ejecutar("DELETE FROM suscripciones_eventos WHERE clave=?", (reserva,))
        raise


def _crear_reservada(email: str, plan: str, email_mp: str | None, reserva: str, confirmar_cambio: bool) -> dict:
    f = _fila(email)
    if db.ejecutar("SELECT numero FROM suscripciones_tramites WHERE email=? AND tipo='arrepentimiento' "
                   "AND iniciado IS NOT NULL AND confirmado IS NULL AND preapproval_id=?",
                   (email,f.get("preapproval_id")),uno=True):
        raise HTTPException(409, "Hay un reintegro pendiente. Reintentá desde el enlace de tu trámite antes de contratar otro plan.")
    if f.get("estado") == "pending" and f.get("preapproval_id") and f.get("init_point"):
        if f.get("plan") != plan:
            raise HTTPException(409, "Tenés una suscripción pendiente. Cancelala antes de elegir otra.")
        if not _link_mp_valido(f["init_point"]):
            raise HTTPException(502, "El enlace pendiente requiere revisión.")
        resultado = {"init_point": f["init_point"], "monto": f["monto"],
                     "fundador": bool(f["fundador"]), "plan": plan,
                     "cobros_fundador_restantes": _fundador_restantes(email)}
        db.ejecutar("DELETE FROM suscripciones_eventos WHERE clave=?", (reserva,))
        return resultado
    if f.get("estado") == "authorized" and f.get("plan") == plan:
        raise HTTPException(409, "Ya tenés ese plan activo.")
    # No superponer dos débitos automáticos: el usuario conserva lo ya pagado, pero la
    # renovación anterior debe quedar cancelada antes de abrir el nuevo checkout.
    if f.get("preapproval_id") and f.get("estado") in ("authorized", "paused"):
        if not confirmar_cambio:
            raise HTTPException(409, "Para cambiar de plan, confirmá el cambio desde Mi plan en la página. Se cancela la renovación anterior y conservás lo ya pagado.")
        try:
            _cancelar_mp(f["preapproval_id"])
            _cancelar_pendientes(email, estricta=True)
            f = _sincronizar(f)
            if f.get("estado") != "cancelled":
                raise ErrorMP("baja todavía no conciliada")
        except ErrorMP:
            raise HTTPException(503, "No se confirmó la baja del plan anterior. No se creó un nuevo cobro.")
    if f.get("preapproval_id") and _tiene_cupo(email):
        try:
            _registrar_fundador(email, f["preapproval_id"], _facturas(f["preapproval_id"]))
        except ErrorMP:
            raise HTTPException(503, "No se pudo verificar el historial de cobros. Probá de nuevo.")
    fundador = _cobros_fundador(email) < COBROS_FUNDADOR and _reservar_fundador(email)
    restantes = max(0, COBROS_FUNDADOR - _cobros_fundador(email)) if fundador else 0
    monto = PLANES[plan]["fundador"] if fundador else PLANES[plan]["precio"]
    pagador = os.getenv("MP_SUS_PAGADOR_PRUEBA") or (email_mp or email).strip()
    base = url_base()
    cuerpo = {
        "reason": f"TradingAgents AR - Plan {PLANES[plan]['nombre']}" + (" (precio fundador)" if fundador else ""),
        "external_reference": f"{plan}:{hashlib.sha256(email.encode()).hexdigest()[:24]}",
        "payer_email": pagador,
        "auto_recurring": {"frequency": 1, "frequency_type": "months", "transaction_amount": monto, "currency_id": "ARS"},
        "back_url": f"{base}/api/suscripcion/volver",
        "status": "pending",
    }
    try:
        j = _mp("POST", "/preapproval", json=cuerpo)
    except ErrorMP as e:
        raise HTTPException(502, f"No se pudo crear la suscripción: {e}")
    pid, link = str(j.get("id") or ""), j.get("init_point") or ""
    if not RE_ID.fullmatch(pid) or not _link_mp_valido(link):
        raise HTTPException(502, "Mercado Pago no devolvió el enlace de pago.")
    anterior = f.get("preapproval_id") if f.get("estado") == "authorized" else None
    _actualizar(email, plan=plan, estado="pending", preapproval_id=pid, monto=monto, fundador=int(fundador),
                cobros=0, alta=None, baja=None, init_point=link, consultado=0,
                pagado_hasta=f.get("pagado_hasta"))
    if anterior:
        # cambio de plan: la suscripción vieja se cancela cuando la nueva queda autorizada (ver _sincronizar)
        db.ejecutar("INSERT INTO suscripciones_eventos (clave, recibido) VALUES (?,?) ON CONFLICT (clave) DO NOTHING",
                    (f"cancelar:{anterior}:{email}", _iso(_ahora())))
    db.ejecutar("DELETE FROM suscripciones_eventos WHERE clave=?", (reserva,))
    return {"init_point": link, "monto": monto, "fundador": fundador, "plan": plan,
            "cobros_fundador_restantes": restantes}


def _link_mp_valido(link: str) -> bool:
    try:
        u = urlsplit(link)
        return (u.scheme == "https" and u.hostname in {"mercadopago.com.ar", "www.mercadopago.com.ar",
                                                       "mercadopago.com", "www.mercadopago.com"}
                and u.username is None and u.password is None and u.port in (None, 443))
    except (TypeError, ValueError):
        return False


def _cancelar_mp(pid: str) -> None:
    """Idempotente: una suscripción ya cancelada es una baja confirmada, no un error."""
    if not RE_ID.fullmatch(pid):
        raise ErrorMP("identificador de suscripción inválido")
    actual = _mp("GET", f"/preapproval/{pid}")
    if str(actual.get("id")) != pid:
        raise ErrorMP("suscripción inesperada")
    if actual.get("status") == "cancelled":
        return
    try:
        j = _mp("PUT", f"/preapproval/{pid}", json={"status": "cancelled"})
        if j.get("status") == "cancelled" and str(j.get("id")) == pid:
            return
    except ErrorMP:
        pass
    actual = _mp("GET", f"/preapproval/{pid}")
    if str(actual.get("id")) != pid or actual.get("status") != "cancelled":
        raise ErrorMP("Mercado Pago no confirmó la cancelación")


def _cancelar_pendientes(email: str, estricta: bool = False) -> None:
    fallos = False
    for ev in db.ejecutar("SELECT clave FROM suscripciones_eventos WHERE clave LIKE ?", (f"cancelar:%:{email}",), todos=True) or []:
        # LIKE puede contener comodines en el mail: verificar el destinatario exacto.
        _, pid, destinatario = ev["clave"].split(":", 2)
        if destinatario != email:
            continue
        try:
            _cancelar_mp(pid)
            if _tiene_cupo(email):
                _registrar_fundador(email,pid,_facturas(pid))
            db.ejecutar("DELETE FROM suscripciones_eventos WHERE clave=?", (ev["clave"],))
        except ErrorMP:
            fallos = True
            LOG.warning("no se pudo cancelar la suscripción anterior; se reintenta en la próxima sincronización")
    if fallos and estricta:
        raise ErrorMP("quedó una suscripción anterior pendiente de cancelación")


def _facturas(pid: str) -> list[dict]:
    """La API de facturas admite hasta 15 resultados por página. No usar resultados parciales."""
    if not RE_ID.fullmatch(pid):
        raise ErrorMP("identificador de suscripción inválido")
    limite, offset, filas = 15, 0, []
    for _ in range(1000):
        j = _mp("GET", f"/authorized_payments/search?preapproval_id={pid}&limit={limite}&offset={offset}")
        pagina = j.get("results")
        if not isinstance(pagina, list) or any(not isinstance(c, dict) for c in pagina):
            raise ErrorMP("respuesta de facturas inválida")
        try:
            total = int(j["paging"]["total"])
        except (KeyError, TypeError, ValueError):
            raise ErrorMP("paginación de facturas inválida") from None
        if total < 0 or len(pagina) > limite or (not pagina and offset < total):
            raise ErrorMP("página de facturas incompleta")
        filas.extend(pagina)
        offset += len(pagina)
        if offset >= total:
            return filas
    raise ErrorMP("demasiadas páginas de facturas; revisar suscripción")


def _pago_real(pago_id: str) -> dict:
    if not pago_id.isdigit():
        raise ErrorMP("identificador de pago inválido")
    j = _mp("GET",f"/v1/payments/{pago_id}")
    if str(j.get("id")) != pago_id or not j.get("status"):
        raise ErrorMP("respuesta de pago inesperada")
    return j


def _pago_reintegrado(j: dict) -> bool:
    if j.get("status") == "refunded":
        return True
    try:
        importe = float(j.get("transaction_amount") or 0)
        devuelto = float(j.get("transaction_amount_refunded") or 0)
        return importe > 0 and devuelto >= importe
    except (TypeError,ValueError):
        raise ErrorMP("importe de pago inesperado") from None


def _pagos_aprobados(pid: str, facturas: list[dict] | None = None) -> list[dt.datetime]:
    """Fechas de los cobros aprobados de una suscripción (cuotas de Mercado Pago)."""
    fechas = []
    vistos = set()
    for c in (_facturas(pid) if facturas is None else facturas):
        pago = c.get("payment") or {}
        if str(c.get("preapproval_id")) != pid:
            continue
        pago_id = str(pago.get("id") or "")
        if pago_id and pago_id not in vistos and pago.get("status") == "approved":
            d = _fecha(c.get("date") or c.get("debit_date") or c.get("date_created") or c.get("last_modified"))
            if d:
                vistos.add(pago_id)
                # Las cuotas pueden estar desactualizadas tras un reembolso externo.
                # Consultar el pago individual si puede otorgar acceso en el período vigente.
                if _mes_siguiente(d) > _ahora():
                    real = _pago_real(pago_id)
                    if real.get("status") != "approved" or _pago_reintegrado(real):
                        continue
                fechas.append(d)
    return sorted(fechas)


def _mes_siguiente(fecha: dt.datetime) -> dt.datetime:
    """Un mes calendario, no 31 días fijos (suscripciones mensuales)."""
    anio, mes = fecha.year + (fecha.month == 12), fecha.month % 12 + 1
    return fecha.replace(year=anio, month=mes, day=min(fecha.day, calendar.monthrange(anio, mes)[1]))


def _sincronizar(f: dict) -> dict:
    """Consulta la suscripción en Mercado Pago y recalcula estado, cobros y hasta cuándo está pago."""
    pid = f.get("preapproval_id")
    if not pid or not RE_ID.fullmatch(pid):
        return f
    try:
        j = _mp("GET", f"/preapproval/{pid}")
    except ErrorMP:
        return f
    if str(j.get("id")) != pid:
        return f
    estado = str(j.get("status") or "")
    ar = j.get("auto_recurring") or {}
    try:
        facturas = _facturas(pid)
        fechas = _pagos_aprobados(pid, facturas)
        _registrar_fundador(f["email"], pid, facturas)
        if db.ejecutar("SELECT numero FROM suscripciones_tramites WHERE preapproval_id=? AND tipo='arrepentimiento' "
                       "AND confirmado IS NOT NULL AND resultado LIKE ?",(pid,"%cobro(s) devuelto(s)%"),uno=True):
            # Una notificación tardía no puede restituir el acceso de una revocación ya confirmada.
            fechas = []
    except ErrorMP:
        # Una consulta fallida no significa que no hubo cobros: conservar la última evidencia y reintentar.
        LOG.warning("no se pudo reconciliar las facturas de Mercado Pago")
        return f
    pagado = _mes_siguiente(max(fechas)) if fechas else None
    anterior = _fecha(f.get("pagado_hasta"))
    fuente = f.get("preapproval_pagado_id")
    # Si el cliente está cambiando de suscripción, conserva el período anterior mientras
    # no se acredite la nueva. Si la API confirma un reembolso de la actual, no lo conserva.
    conserva_anterior = not fechas and anterior and (fuente not in (None, pid) or
                          (fuente is None and f.get("plan_pagado") != f.get("plan")))
    if conserva_anterior:
        pagado = anterior
    campos = {"estado": estado, "cobros": len(fechas), "pagado_hasta": _iso(pagado), "consultado": _ahora().timestamp()}
    if fechas:
        campos["plan_pagado"] = f.get("plan")
        campos["preapproval_pagado_id"] = pid
    elif not conserva_anterior:
        campos["plan_pagado"] = None
        campos["preapproval_pagado_id"] = None
    if ar.get("transaction_amount") is not None:
        campos["monto"] = float(ar["transaction_amount"])
    if estado == "authorized" and not f.get("alta"):
        campos["alta"] = _iso(_ahora())
    if estado in ("cancelled", "paused") and not f.get("baja"):
        campos["baja"] = _iso(_ahora())
    if not _actualizar_pid(f["email"], pid, **campos):
        return _fila(f["email"])
    if estado == "authorized":
        if fechas:
            _cancelar_pendientes(f["email"])
        normal = PLANES.get(f.get("plan"), {}).get("precio")
        if _tiene_cupo(f["email"]) and normal and _cobros_fundador(f["email"]) >= COBROS_FUNDADOR and float(campos.get("monto") or 0) < normal:
            try:
                cambiado = _mp("PUT", f"/preapproval/{pid}", json={"auto_recurring": {"transaction_amount": normal}})
                if str(cambiado.get("id")) != pid or float((cambiado.get("auto_recurring") or {}).get("transaction_amount") or 0) != normal:
                    raise ErrorMP("precio nuevo no confirmado")
                _actualizar_pid(f["email"], pid, monto=normal, fundador=0)
            except ErrorMP:
                LOG.warning("no se pudo pasar la suscripción fundadora al precio normal; se reintenta")
    if estado == "cancelled" and _tiene_cupo(f["email"]) and _cobros_fundador(f["email"]) == 0 and not facturas:
        if _actualizar_pid(f["email"], pid, fundador=0):
            db.ejecutar("DELETE FROM suscripciones_fundadores WHERE email=? AND "
                        "EXISTS (SELECT 1 FROM suscripciones WHERE email=? AND preapproval_id=? AND estado='cancelled') AND "
                        "NOT EXISTS (SELECT 1 FROM suscripciones_fundadores_cobros WHERE email=? AND cobros>0)",
                        (f["email"],f["email"],pid,f["email"]))
    return _fila(f["email"])


def sincronizar(email: str, forzar: bool = False) -> dict | None:
    f = _fila(email)
    if not f or not f.get("preapproval_id") or not cobro_configurado():
        return f
    viejo = _ahora().timestamp() - float(f.get("consultado") or 0)
    if forzar or (f.get("estado") in ("pending", "authorized") and viejo > 600):
        return _sincronizar(f)
    return f


def dar_de_baja(email: str) -> dict:
    f = _fila(email)
    if not f or not f.get("preapproval_id") or not f.get("estado"):
        raise HTTPException(400, "No tenés una suscripción activa.")
    try:
        _cancelar_mp(f["preapproval_id"])
        _cancelar_pendientes(email, estricta=True)
    except ErrorMP as e:
        raise HTTPException(502, f"No se pudo cancelar en Mercado Pago: {e}. Probá de nuevo en unos minutos.")
    _sincronizar(_fila(email))
    _actualizar(email, estado="cancelled", baja=_iso(_ahora()))
    return estado(email)


def estado(email: str) -> dict:
    f = sincronizar(email) if activas(email) or cobro_configurado() else _fila(email)
    if activas(email):
        f = f or _asegurar(email)
    p = plan_de(email)
    f = f or {}
    plan_actual = p["plan"]
    return {
        "activas": activas(email), "cobro": cobro_habilitado(email), "prueba_mp": modo_prueba() if activas(email) else False,
        "plan": plan_actual, "plan_nombre": PLANES[plan_actual]["nombre"], "origen": p["origen"],
        "prueba_hasta": f.get("prueba_hasta") if p["origen"] == "prueba" else None,
        "suscripcion": {"plan": f.get("plan"), "estado": f.get("estado"), "monto": f.get("monto"),
                        "fundador": bool(f.get("fundador")), "cobros": f.get("cobros") or 0,
                        "pagado_hasta": f.get("pagado_hasta"),
                        "pendiente_link": f.get("init_point") if f.get("estado") == "pending" else None}
        if f.get("preapproval_id") else None,
        "uso": {"analisis": uso_mes(email) if activas(email) else 0, "tope": PLANES[plan_actual]["analisis_mes"],
                "ilimitado": p["origen"] == "sin_cargo"},
        "planes": [{"id": k, **{c: v[c] for c in ("nombre", "precio", "fundador", "analisis_mes")}} for k, v in PLANES.items()],
        "cupos_fundador": cupos_fundador_restantes(), "cobros_fundador": COBROS_FUNDADOR,
        "cobros_fundador_restantes": _fundador_restantes(email),
    }


# ------------------------------------------------------------------ botón de baja y de arrepentimiento (sin iniciar sesión)

DIAS_ARREPENTIMIENTO = 10


def _hash_token(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def pedir_tramite(tipo: str, email: str) -> dict:
    """Registra el pedido con un número de trámite y manda al mail un enlace para confirmarlo (así nadie puede dar
    de baja la suscripción de otro). La respuesta es la misma exista o no la suscripción."""
    import secrets
    from . import notificar
    iniciar()
    email = email.strip().lower()
    numero = ("B-" if tipo == "baja" else "A-") + _ahora().strftime("%y%m%d") + "-" + secrets.token_hex(3).upper()
    token = secrets.token_urlsafe(32)
    f = _fila(email)
    tiene = bool(f and f.get("preapproval_id") and (f.get("estado") in ("authorized", "pending", "paused")
                 or (tipo == "arrepentimiento" and f.get("estado") == "cancelled" and f.get("cobros"))))
    db.ejecutar("INSERT INTO suscripciones_tramites (numero, tipo, email, token_hash, creado, preapproval_id) VALUES (?,?,?,?,?,?)",
                (numero, tipo, email, _hash_token(token) if tiene else None, _iso(_ahora()), f["preapproval_id"] if tiene else None))
    if tiene:
        que = "dar de baja tu suscripción" if tipo == "baja" else "arrepentirte de tu suscripción (revocación)"
        link = f"{url_base()}/api/suscripcion/tramite/confirmar?t={token}"
        html = (f"<div style='font-family:Arial,sans-serif;max-width:560px'><h2>TradingAgents AR</h2>"
                f"<p>Recibimos tu pedido para {que}. Número de trámite: <b>{numero}</b>.</p>"
                f"<p><a href='{link}' style='display:inline-block;background:#6366f1;color:#fff;padding:12px 18px;"
                f"border-radius:10px;text-decoration:none;font-weight:700'>Confirmar</a></p>"
                f"<p style='color:#555;font-size:13px'>Si no lo pediste vos, ignorá este mail: no se cambia nada.</p></div>")
        notificar.enviar_html(email, f"Confirmá tu pedido {numero} — TradingAgents AR", html)
    return {"numero": numero, "mensaje": "Registramos tu pedido. Si hay una suscripción con ese mail, te mandamos un enlace "
                                         "para confirmarlo. Guardá el número de trámite."}


def _devolver_cobros(pid: str) -> int:
    n = 0
    vistos = set()
    for c in _facturas(pid):
        if str(c.get("preapproval_id")) != pid:
            continue
        pago = c.get("payment") or {}
        pago_id = str(pago.get("id") or "")
        estado_pago = pago.get("status")
        if estado_pago in ("pending","in_process","authorized","in_mediation"):
            raise ErrorMP("hay un cobro todavía no resuelto")
        if estado_pago not in ("approved","refunded") or pago_id in vistos:
            continue
        if not pago_id.isdigit():
            raise ErrorMP("identificador de pago inválido")
        real = _pago_real(pago_id)
        if not _pago_reintegrado(real):
            if real.get("status") != "approved":
                raise ErrorMP("el pago individual todavía no permite confirmar el reintegro")
            try:
                j = _mp("POST", f"/v1/payments/{pago_id}/refunds", json={},
                        headers={"X-Idempotency-Key": f"arrepentimiento-{pago_id}"})
                if j.get("status") != "approved" or (j.get("payment_id") is not None and str(j["payment_id"]) != pago_id):
                    raise ErrorMP("Mercado Pago no confirmó la devolución")
            except ErrorMP:
                # Es posible que se haya devuelto externamente durante el intento.
                if not _pago_reintegrado(_pago_real(pago_id)):
                    raise
        # En un reintento, incluye también los importes ya reintegrados por el proveedor.
        vistos.add(pago_id)
        n += 1
    return n


def confirmar_tramite(token: str) -> str:
    iniciar()
    t = db.ejecutar("SELECT * FROM suscripciones_tramites WHERE token_hash=?", (_hash_token(token),), uno=True)
    if not t:
        return "Este enlace no es válido."
    if t.get("confirmado"):
        return f"El trámite {t['numero']} ya estaba confirmado: {t.get('resultado') or ''}"
    creado = _fecha(t["creado"])
    if creado and not t.get("iniciado") and _ahora() - creado > dt.timedelta(days=2):
        return "El enlace venció. Volvé a pedir el trámite desde la página."
    f = _fila(t["email"])
    if not f or not f.get("preapproval_id"):
        return "No encontramos una suscripción activa con ese mail."
    pid = f["preapproval_id"]
    if t.get("preapproval_id") != pid:
        return "Este trámite corresponde a otra suscripción. No se modificó tu suscripción actual."
    db.ejecutar("UPDATE suscripciones_tramites SET iniciado=COALESCE(iniciado,?) WHERE numero=?", (_iso(_ahora()),t["numero"]))
    try:
        _cancelar_mp(pid)
        _cancelar_pendientes(t["email"], estricta=True)
    except ErrorMP:
        return "No pudimos confirmar todas las cancelaciones en Mercado Pago en este momento. Probá de nuevo en unos minutos con el mismo enlace."
    resultado = "suscripción cancelada; no se te vuelve a cobrar y conservás el plan hasta el final del período pago."
    alta = _fecha(f.get("alta"))
    if t["tipo"] == "arrepentimiento":
        if alta and creado and creado - alta <= dt.timedelta(days=DIAS_ARREPENTIMIENTO):
            try:
                n = _devolver_cobros(pid)
            except ErrorMP:
                _actualizar_pid(t["email"], pid, estado="cancelled", baja=_iso(_ahora()))
                LOG.warning("devolución pendiente de confirmación de Mercado Pago")
                return "Suscripción cancelada. La devolución está pendiente de confirmación. Reintentá con el mismo enlace; no volveremos a cobrar los períodos futuros."
            resultado = (f"suscripción cancelada y {n} cobro(s) devuelto(s) en Mercado Pago. "
                         "La devolución puede tardar unos días en verse según tu medio de pago.")
        else:
            resultado = ("pasaron más de 10 días desde la contratación, así que corresponde la baja (no la revocación): "
                         + resultado)
    _sincronizar(_fila(t["email"]))
    _actualizar_pid(t["email"], pid, estado="cancelled", baja=_iso(_ahora()))
    if t["tipo"] == "arrepentimiento" and "devuelto" in resultado:
        _actualizar_pid(t["email"], pid, pagado_hasta=None, plan_pagado=None, preapproval_pagado_id=None)      # se devolvió lo cobrado: sin plan pago
    db.ejecutar("UPDATE suscripciones_tramites SET confirmado=?, resultado=? WHERE numero=?",
                (_iso(_ahora()), resultado, t["numero"]))
    return f"Trámite {t['numero']} confirmado: {resultado}"


# ------------------------------------------------------------------ notificaciones

def firma_valida(data_id: str, request_id: str | None, firma: str | None) -> bool:
    secreto = os.getenv("MP_SUS_WEBHOOK_SECRET", "")
    if not secreto.strip():
        return False       # sin firma configurada no se acepta ninguna notificación
    try:
        partes = dict(p.strip().split("=", 1) for p in (firma or "").split(","))
        ts, v1 = partes.get("ts", ""), partes.get("v1", "")
        if not (re.fullmatch(r"\d{10,13}", ts) and re.fullmatch(r"[0-9a-fA-F]{64}", v1)):
            return False
        for idv in (data_id, data_id.lower()):
            manifiesto = f"id:{idv};" + (f"request-id:{request_id};" if request_id else "") + f"ts:{ts};"
            esperado = hmac.new(secreto.encode(), manifiesto.encode(), hashlib.sha256).hexdigest()
            if hmac.compare_digest(esperado, v1.lower()):
                return True
    except (ValueError, TypeError):
        return False
    return False


def procesar_aviso(tipo: str, data_id: str) -> None:
    """Un aviso de Mercado Pago: se averigua a qué suscripción corresponde y se la vuelve a consultar."""
    try:
        pid = None
        if tipo in ("subscription_preapproval", "preapproval"):
            pid = data_id
        elif tipo in ("subscription_authorized_payment", "authorized_payment"):
            j = _mp("GET", f"/authorized_payments/{data_id}")
            pid = str(j.get("preapproval_id") or "")
        if not pid or not RE_ID.fullmatch(pid):
            return
        f = db.ejecutar("SELECT * FROM suscripciones WHERE preapproval_id=?", (pid,), uno=True)
        if f:
            _sincronizar(f)
    except ErrorMP:
        LOG.warning("aviso de Mercado Pago sin procesar; se reconcilia cuando el usuario entra")
    except Exception:  # noqa: BLE001
        LOG.exception("error procesando aviso de Mercado Pago")


def tarea_diaria() -> dict:
    """Reconciliación diaria (la llama el cron semanal/diario): por si se perdió algún aviso."""
    if not cobro_configurado():
        return {"ok": True, "revisadas": 0}
    iniciar()
    filas = db.ejecutar("SELECT * FROM suscripciones WHERE preapproval_id IS NOT NULL AND estado IN ('pending','authorized')",
                        todos=True) or []
    for f in filas:
        _sincronizar(f)
    return {"ok": True, "revisadas": len(filas)}


# ------------------------------------------------------------------ rutas

class PedidoTramite(BaseModel):
    tipo: str
    email: str


class PedidoSuscripcion(BaseModel):
    plan: str
    email_mp: str | None = None
    confirmar_cambio: bool = False


def register(app, requiere_sesion, email_sesion):
    @app.get("/api/suscripcion")
    def ver(request: Request):
        e = email_sesion(request)
        if not e:
            return {"activas": activas(), "cobro": cobro_habilitado(), "plan": None,
                    "planes": [{"id": k, **{c: v[c] for c in ("nombre", "precio", "fundador", "analisis_mes")}}
                               for k, v in PLANES.items()],
                    "cupos_fundador": cupos_fundador_restantes()}
        return estado(e)

    @app.post("/api/suscripcion")
    def suscribir(p: PedidoSuscripcion, request: Request):
        e = requiere_sesion(request)
        if p.email_mp and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", p.email_mp.strip()):
            raise HTTPException(400, "El mail de Mercado Pago no parece válido.")
        return crear(e, p.plan, p.email_mp, p.confirmar_cambio)

    @app.post("/api/suscripcion/baja")
    def baja(request: Request):
        return dar_de_baja(requiere_sesion(request))

    @app.get("/api/suscripcion/volver")
    def volver(request: Request):
        e = email_sesion(request)
        if e:
            sincronizar(e, forzar=True)
        return RedirectResponse(url_base() + "/?v=plan&mp=volver", status_code=303)

    estaticos = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")

    for ruta, archivo in (("/terminos", "terminos.html"), ("/privacidad", "privacidad.html"),
                          ("/baja", "tramite.html"), ("/arrepentimiento", "tramite.html")):
        def pagina(archivo=archivo):
            return FileResponse(os.path.join(estaticos, archivo), headers={"Cache-Control": "no-cache"})
        app.add_api_route(ruta, pagina, methods=["GET"], include_in_schema=False)

    @app.post("/api/suscripcion/tramite")
    def tramite(p: PedidoTramite, request: Request):
        if p.tipo not in ("baja", "arrepentimiento"):
            raise HTTPException(400, "Trámite inválido.")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", p.email.strip()):
            raise HTTPException(400, "El mail no parece válido.")
        ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
        if db.contar_intento(f"tramite|{ip}", 3600) > 10 or db.contar_intento(f"tramite|{p.email.strip().lower()}", 3600) > 3:
            raise HTTPException(429, "Demasiados pedidos. Probá en un rato.")
        return pedir_tramite(p.tipo, p.email)

    def _pagina_tramite(msg: str, form: str = ""):
        from fastapi.responses import HTMLResponse
        import html as H
        return HTMLResponse(f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                            f"<title>TradingAgents AR</title><body style='font-family:system-ui;background:#0b111a;color:#e6e9f5;"
                            f"padding:40px;max-width:640px;margin:auto'><h2>TradingAgents AR</h2><p style='line-height:1.6'>{H.escape(msg)}</p>"
                            f"{form}<p><a style='color:#a5b4fc' href='{url_base()}/'>Volver a la página</a></p></body>",
                            headers={"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Frame-Options":"DENY"})

    @app.get("/api/suscripcion/tramite/confirmar")
    def tramite_confirmar(t: str = ""):
        # Abrir el correo o su escáner de enlaces nunca ejecuta una cancelación.
        iniciar()
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,100}",t):
            return _pagina_tramite("Este enlace no es válido.")
        tramite = db.ejecutar("SELECT tipo,numero FROM suscripciones_tramites WHERE token_hash=?",(_hash_token(t),),uno=True)
        if not tramite:
            return _pagina_tramite("Este enlace no es válido.")
        import html as H
        tipo = "arrepentimiento y reintegro" if tramite["tipo"]=="arrepentimiento" else "baja"
        return _pagina_tramite(f"Confirmá tu pedido de {tipo}. Trámite {tramite['numero']}.", 
                              f'<form method="post" action="/api/suscripcion/tramite/confirmar"><input type="hidden" name="t" value="{H.escape(t,quote=True)}"><button style="padding:12px 20px;background:#6366f1;color:white;border:0;border-radius:8px;font-size:16px" type="submit">Confirmar trámite</button></form>')

    @app.post("/api/suscripcion/tramite/confirmar")
    def tramite_ejecutar(t: str = Form("")):
        return _pagina_tramite(confirmar_tramite(t) if re.fullmatch(r"[A-Za-z0-9_-]{20,100}",t) else "Este enlace no es válido.")

    @app.post("/api/suscripcion/webhook")
    async def aviso(request: Request, tareas: BackgroundTasks):
        q = request.query_params
        try:
            cuerpo = await request.json()
        except ValueError:
            cuerpo = {}
        cuerpo = cuerpo if isinstance(cuerpo, dict) else {}
        tipo = str(q.get("type") or q.get("topic") or cuerpo.get("type") or "")
        data = cuerpo.get("data")
        data = data if isinstance(data, dict) else {}
        data_id = str(q.get("data.id") or q.get("id") or data.get("id") or "")
        if not RE_ID.fullmatch(data_id):
            return Response(status_code=200)      # avisos de otros temas: se ignoran sin error
        if not firma_valida(data_id, request.headers.get("x-request-id"), request.headers.get("x-signature")):
            raise HTTPException(401, "Firma inválida.")
        tareas.add_task(procesar_aviso, tipo, data_id)
        return Response(status_code=200)
