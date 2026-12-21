"""Piloto aislado de Checkout Pro Orders. Nunca habilita permisos comerciales."""
from __future__ import annotations
import datetime as dt
import hashlib
import hmac
import logging
import os
import re
import uuid
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, parse_qs

import requests
from fastapi import BackgroundTasks, HTTPException, Request
from . import db

STAGE = "https://tradingagents-ar-staging.onrender.com"
AMOUNT = "1000.00"
ID = re.compile(r"ORDTST[A-Z0-9]{10,80}\Z")
API = "https://api.mercadopago.com/v1/orders"
LOG = logging.getLogger(__name__)


def enabled():
    return (os.getenv("MP_TEST_MODE") == "1"
            and os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/") == STAGE
            and bool(os.getenv("MP_TEST_ALLOWED_EMAIL"))
            and os.getenv("MP_APPLICATION_ID", "").isdigit()
            and bool(os.getenv("MP_TEST_ACCESS_TOKEN"))
            and bool(os.getenv("MP_TEST_WEBHOOK_SECRET")))


def guard():
    if not enabled():
        raise HTTPException(404, "Prueba de pagos deshabilitada.")


def init():
    db.ejecutar("""CREATE TABLE IF NOT EXISTS mp_test_orders (
      reference TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
      order_id TEXT UNIQUE, checkout TEXT, status TEXT NOT NULL,
      detail TEXT, updated REAL NOT NULL DEFAULT 0, activated TEXT, expires TEXT
    )""")
    db.ejecutar("""CREATE TABLE IF NOT EXISTS mp_test_notifications (
      event_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, pending INTEGER NOT NULL DEFAULT 1
    )""")


def fail():
    raise HTTPException(502, "No se pudo verificar la orden de prueba con Mercado Pago.")


def request(method, order_id=None, **kw):
    guard()
    if order_id is not None and not ID.fullmatch(order_id):
        fail()
    headers = {"Authorization": "Bearer " + os.environ["MP_TEST_ACCESS_TOKEN"],
               "Accept": "application/json"}
    headers.update(kw.pop("headers", {}))
    try:
        r = requests.request(method, API + ("/" + order_id if order_id else ""),
                             headers=headers, timeout=(4, 10), allow_redirects=False, **kw)
        if r.status_code not in (200, 201):
            LOG.warning("MP test API HTTP %s", r.status_code)
            fail()
        obj = r.json()
        if not isinstance(obj, dict):
            fail()
        return obj
    except (requests.RequestException, ValueError):
        fail()


def valid_checkout(value, oid):
    try:
        u = urlsplit(value)
        return (u.scheme == "https" and u.netloc == "www.mercadopago.com.ar"
                and u.path == "/checkout/v1/redirect"
                and parse_qs(u.query).get("order_id") == [oid] and not u.fragment)
    except (ValueError, TypeError):
        return False


def validate(obj, local):
    try:
        oid = obj["id"]
        stamp = dt.datetime.fromisoformat(obj["last_updated_date"].replace("Z", "+00:00"))
        amount = Decimal(obj["total_amount"])
        status = str(obj["status"])
        # Checkout Pro Orders omite estos campos en la respuesta real antes de pagar.
        paid = Decimal(obj.get("total_paid_amount", "0")) if status != "processed" else Decimal(obj["total_paid_amount"])
        if not (ID.fullmatch(oid) and (not local["order_id"] or local["order_id"] == oid)
                and obj["external_reference"] == local["reference"]
                and str(obj["integration_data"]["application_id"]) == os.environ["MP_APPLICATION_ID"]
                and obj["currency"] == "ARS" and obj["country_code"] == "ARG"
                and obj["type"] == "online" and obj["processing_mode"] == "manual"
                and amount == Decimal(AMOUNT) and paid.is_finite() and paid >= 0
                and obj.get("live_mode", False) is False and stamp.tzinfo):
            fail()
        detail = str(obj.get("status_detail", "created" if status == "created" else ""))
        if len(status) > 80 or len(detail) > 80:
            fail()
        active = status == "processed" and detail == "accredited" and paid == amount
        if status == "processed" and detail == "accredited" and not active:
            detail = "amount_mismatch"
        checkout = obj.get("checkout_url") or local["checkout"]
        if not valid_checkout(checkout, oid):
            fail()
        return oid, checkout, status, detail, stamp.timestamp(), active
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError):
        fail()


def persist(obj, local):
    oid, checkout, status, detail, stamp, active = validate(obj, local)
    now = dt.datetime.now(dt.timezone.utc)
    activated, expires = now.isoformat(), (now + dt.timedelta(days=30)).isoformat()
    # No repeated activation or extension; old responses cannot overwrite newer data.
    # Equal timestamps may revoke access but cannot restore revoked access.
    db.ejecutar("""UPDATE mp_test_orders SET order_id=?, checkout=?, status=?, detail=?, updated=?,
        activated=COALESCE(activated, CASE WHEN ?=1 THEN ? ELSE NULL END),
        expires=COALESCE(expires, CASE WHEN ?=1 THEN ? ELSE NULL END)
        WHERE reference=? AND (updated<? OR (updated=? AND ?=0))""",
        (oid, checkout, status, detail, stamp, int(active), activated, int(active), expires,
         local["reference"], stamp, stamp, int(active)))
    return db.ejecutar("SELECT * FROM mp_test_orders WHERE reference=?", (local["reference"],), uno=True)


def view(row):
    if not row:
        return {"amount": AMOUNT, "status": "sin_orden", "active": False}
    active = (row["status"] == "processed" and row["detail"] == "accredited"
              and row["expires"] and dt.datetime.fromisoformat(row["expires"]) > dt.datetime.now(dt.timezone.utc))
    return {"amount": AMOUNT, "status": row["status"], "detail": row["detail"],
            "active": bool(active), "expires": row["expires"] if active else None,
            "checkout": row["checkout"] if row["status"] in ("created", "action_required") else None}


def local(email):
    return db.ejecutar("SELECT * FROM mp_test_orders WHERE email=?", (email,), uno=True)


def refresh(row):
    if row and row["order_id"]:
        return persist(request("GET", row["order_id"]), row)
    return row


def create(email):
    # UNIQUE on email makes two concurrent clicks reuse the same key, even across workers.
    db.ejecutar("""INSERT INTO mp_test_orders (reference,email,status) VALUES (?,?,?)
                   ON CONFLICT (email) DO NOTHING""", (str(uuid.uuid4()), email, "iniciando"))
    row = local(email)
    if row["order_id"]:
        return view(refresh(row))
    payload = {"type": "online", "processing_mode": "manual", "total_amount": AMOUNT,
               "external_reference": row["reference"], "expiration_time": "P1D",
               "items": [{"title": "TradingAgents AR - PRUEBA", "unit_price": AMOUNT, "quantity": 1}],
               "config": {"online": {k: STAGE + "/prueba-pagos" for k in ("success_url","failure_url","pending_url")}}}
    obj = request("POST", headers={"X-Idempotency-Key": row["reference"]}, json=payload)
    return view(persist(obj, row))


def signature_ok(oid, request_id, signature):
    # Diagnóstico de staging sin claves, firmas, ID de pedido ni encabezados.
    def reject(reason):
        LOG.warning("MP test webhook signature rejected: %s", reason)
        return False

    try:
        if not signature:
            return reject("missing_signature_header")
        if not request_id:
            return reject("missing_request_id_header")
        pairs = [p.strip().split("=", 1) for p in signature.split(",")]
        if any(len(p) != 2 for p in pairs) or len({p[0] for p in pairs}) != len(pairs):
            return reject("malformed_signature_fields")
        parts = dict(pairs)
        ts = parts.get("ts", "")
        sig = parts.get("v1", "")
        if not re.fullmatch(r"\d{10,13}", ts):
            return reject("invalid_timestamp_format")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", sig):
            return reject("invalid_digest_format")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,128}", request_id):
            return reject("invalid_request_id_format")
        # Accept seconds or milliseconds according to provider format; old retries harmless
        # because authenticated orders are fetched afresh and recorded idempotently.
        secret = os.environ["MP_TEST_WEBHOOK_SECRET"]
        # El simulador firma el ID tal como llega; las notificaciones de
        # Orders pueden normalizarlo a minúsculas. Solo evaluamos esas dos
        # representaciones del mismo ID de prueba, con HMAC completo y la
        # misma clave. Nunca se confía en el cuerpo para activar acceso.
        if not ID.fullmatch(oid):
            return reject("invalid_order_id")
        matches = []
        for case in (oid, oid.lower()):
            canonical = f"id:{case};request-id:{request_id};ts:{ts};"
            expected = hmac.new(secret.encode(),canonical.encode(),hashlib.sha256).hexdigest()
            matches.append(hmac.compare_digest(expected, sig.lower()))
        if any(matches):
            LOG.info("MP test webhook signature verified (%s)", "raw" if matches[0] else "lowercase")
            return True
        if secret != secret.strip():
            return reject("digest_mismatch_secret_has_whitespace")
        return reject("digest_mismatch")
    except (TypeError, ValueError, KeyError, AttributeError):
        return reject("invalid_input")


def notification_key(oid, request_id, signature):
    """Identidad de una entrega autenticada, también cuando el body no trae id.

    Llamar solo después de signature_ok. No depende de campos no firmados del
    JSON; un reintento con otro request-id puede volver a consultar la orden,
    pero persist() no permite activar o extender dos veces el acceso.
    """
    timestamp = dict(p.strip().split("=", 1) for p in signature.split(","))["ts"]
    return hashlib.sha256(f"{oid};{request_id};{timestamp}".encode()).hexdigest()


def process(event):
    try:
        row = db.ejecutar("SELECT * FROM mp_test_orders WHERE order_id=?", (event["order_id"],), uno=True)
        if row is None:
            # A notification may beat initial order persistence; leave pending.
            return
        refresh(row)
        db.ejecutar("UPDATE mp_test_notifications SET pending=0 WHERE event_id=?", (event["event_id"],))
    except Exception:
        LOG.warning("MP test notification pending for later reconciliation")


def reconcile(email):
    row = local(email)
    if row and row["order_id"]:
        for event in db.ejecutar("SELECT * FROM mp_test_notifications WHERE order_id=? AND pending=1",
                                 (row["order_id"],), todos=True):
            process(event)
        return view(refresh(row))
    return view(row)


def register(app, require_session, base):
    from fastapi.responses import FileResponse, Response

    def authorized(req):
        guard()
        email = require_session(req)
        if email.casefold() != os.environ["MP_TEST_ALLOWED_EMAIL"].casefold():
            raise HTTPException(403, "Piloto privado.")
        return email

    @app.get("/prueba-pagos")
    def page():
        guard()
        return FileResponse(os.path.join(base, "static", "prueba_pagos.html"), headers={"Cache-Control": "no-store"})

    @app.get("/api/pagos/prueba")
    def status(req: Request):
        email = authorized(req)
        init()
        return reconcile(email)

    @app.post("/api/pagos/prueba")
    def new_order(req: Request):
        email = authorized(req)
        if req.headers.get("origin") != STAGE:
            raise HTTPException(403, "Origen inválido.")
        init()
        return create(email)

    @app.post("/api/pagos/webhook")
    async def receive(req: Request, tasks: BackgroundTasks):
        guard()
        oid = req.query_params.get("data.id", "")
        request_id = req.headers.get("x-request-id")
        signature = req.headers.get("x-signature")
        if (req.query_params.get("type") != "order" or not ID.fullmatch(oid)
                or not signature_ok(oid, request_id, signature)):
            raise HTTPException(401, "Notificación inválida.")
        try:
            body = await req.json()
            if (body["data"]["id"] != oid or body["type"] != "order"
                    or body.get("live_mode") is not False):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, "Notificación inválida.")
        # Checkout Pro Orders documenta notificaciones sin id en la raíz.
        event_id = notification_key(oid, request_id, signature)
        init()
        db.ejecutar("""INSERT INTO mp_test_notifications (event_id,order_id) VALUES (?,?)
                       ON CONFLICT (event_id) DO NOTHING""", (event_id, oid))
        tasks.add_task(process, {"event_id": event_id, "order_id": oid})
        return Response(status_code=200)
