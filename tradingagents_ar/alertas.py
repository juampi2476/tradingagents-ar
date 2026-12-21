"""Alertas de precio: "avisame si GGAL baja de $5.000" o "si AAPL sube más de 5 % en el día".

- Funcionan con lo que cotiza en BYMA (acciones, CEDEARs, bonos y letras), con los paneles de data912.
- Cada alerta salta una sola vez: se manda el mail y queda marcada como cumplida (se puede volver a crear).
- La revisa una tarea programada cada 15 minutos en horario de mercado (GitHub Actions → /api/tareas/alertas).
"""
from __future__ import annotations

import datetime as dt
import html
import math
import re
import threading
import uuid

from fastapi import HTTPException

from . import db, mercado_ar, notificar, suscripciones

AR = dt.timezone(dt.timedelta(hours=-3))
TIPOS = {
    "debajo": "baja de",
    "encima": "sube de",
    "sube_dia": "sube más de",
    "baja_dia": "baja más de",
}
PANELES = ("arg_stocks", "arg_cedears", "arg_bonds", "arg_notes")
TOPE = {"free": 3, "investor": 20, "quantpro": 100}
RE_TICKER = re.compile(r"[A-Z0-9.]{1,12}\Z")
_INICIADO = False
_INICIO_LOCK = threading.Lock()
_LEASE = dt.timedelta(minutes=30)


def iniciar():
    global _INICIADO
    with _INICIO_LOCK:
        if _INICIADO:
            return
        db.ejecutar("""CREATE TABLE IF NOT EXISTS alertas (
            id TEXT PRIMARY KEY, email TEXT, ticker TEXT, tipo TEXT, valor REAL, activa INTEGER DEFAULT 1,
            creada TEXT, disparada TEXT, precio_disparo REAL, pct_disparo REAL, reclamo TEXT, reclamo_hasta TEXT)""")
        # Migración aditiva de las bases que ya tenían alertas en staging.
        for col, tipo in (("pct_disparo", "REAL"), ("reclamo", "TEXT"), ("reclamo_hasta", "TEXT")):
            db._agregar_columna("alertas", col, tipo)
        db.ejecutar("CREATE INDEX IF NOT EXISTS alertas_email ON alertas (email)")
        _INICIADO = True


def cotizaciones() -> dict:
    """{ticker: {"precio", "pct"}} de todos los paneles de BYMA (caché de media hora en mercado_ar)."""
    out = {}
    for panel in PANELES:
        for sym, x in mercado_ar._live(panel).items():
            try:
                precio = float(x.get("c") or 0)
                pct = float(x.get("pct_change") or 0)
            except (TypeError, ValueError):
                continue
            if math.isfinite(precio) and math.isfinite(pct) and precio > 0 and sym not in out:
                out[sym] = {"precio": precio, "pct": pct}
    return out


def tope(email: str) -> int:
    return TOPE[suscripciones.plan_de(email)["plan"]]


def listar(email: str) -> list:
    iniciar()
    return db.ejecutar("SELECT id, ticker, tipo, valor, activa, creada, disparada, precio_disparo FROM alertas "
                       "WHERE email=? ORDER BY activa DESC, creada DESC", (email,), todos=True)


def crear(email: str, ticker: str, tipo: str, valor: float, precios: dict | None = None) -> dict:
    iniciar()
    t = (ticker or "").strip().upper().replace(".BA", "")
    if not RE_TICKER.match(t):
        raise HTTPException(400, "Ticker inválido.")
    if tipo not in TIPOS:
        raise HTTPException(400, "Tipo de alerta inválido.")
    try:
        valor = float(valor)
    except (TypeError, ValueError):
        raise HTTPException(400, "Poné un número.")
    if not math.isfinite(valor) or not (valor > 0) or (tipo in ("sube_dia", "baja_dia") and valor > 50):
        raise HTTPException(400, "El valor tiene que ser mayor a 0 (y en las de variación diaria, hasta 50 %).")
    activas = db.ejecutar("SELECT COUNT(*) AS n FROM alertas WHERE email=? AND activa=1", (email,), uno=True)["n"]
    if activas >= tope(email):
        raise HTTPException(402, f"Tu plan permite hasta {tope(email)} alertas activas. Borrá alguna o mirá «Mi plan».")
    precios = precios if precios is not None else cotizaciones()
    if precios and t not in precios:
        raise HTTPException(400, f"No encuentro {t} en BYMA. Las alertas funcionan con acciones, CEDEARs, bonos y letras.")
    fila = {"id": uuid.uuid4().hex[:16], "email": email, "ticker": t, "tipo": tipo, "valor": round(valor, 4),
            "activa": 1, "creada": db.ahora()}
    db.ejecutar("INSERT INTO alertas (id, email, ticker, tipo, valor, activa, creada) VALUES (?,?,?,?,?,?,?)",
                tuple(fila.values()))
    return fila


def borrar(email: str, id_: str) -> None:
    iniciar()
    db.ejecutar("DELETE FROM alertas WHERE id=? AND email=?", (id_, email))


def cumple(alerta: dict, cot: dict) -> bool:
    p, pct, v = cot["precio"], cot["pct"], float(alerta["valor"])
    return {"debajo": p <= v, "encima": p >= v, "sube_dia": pct >= v, "baja_dia": pct <= -v}[alerta["tipo"]]


def describir(a: dict) -> str:
    v = float(a["valor"])
    if a["tipo"] in ("sube_dia", "baja_dia"):
        return f"{a['ticker']} {TIPOS[a['tipo']]} {v:g} % en el día"
    return f"{a['ticker']} {TIPOS[a['tipo']]} $ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _mail(email: str, saltadas: list, url: str) -> tuple[str, str]:
    filas = "".join(
        f'<tr><td style="padding:8px 0;font-weight:700">{html.escape(a["ticker"])}</td>'
        f'<td style="padding:8px">{html.escape(describir(a))}</td>'
        f'<td style="padding:8px;text-align:right">$ {c["precio"]:,.2f} · {c["pct"]:+.2f}% hoy</td></tr>'
        for a, c in saltadas)
    asunto = "🔔 Alerta: " + ", ".join(describir(a) for a, _ in saltadas[:3])
    cuerpo = ('<html><body style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#1f2937">'
              '<div style="max-width:620px;margin:0 auto;padding:18px">'
              '<div style="background:linear-gradient(135deg,#111827,#312e81);color:#fff;padding:18px;border-radius:14px">'
              '<div style="font-size:12px;opacity:.75">TradingAgents-AR · alertas de precio</div>'
              '<div style="font-size:21px;font-weight:800;margin-top:4px">Se cumplió tu alerta</div></div>'
              f'<table style="width:100%;border-collapse:collapse;margin:14px 0;font-size:14px">{filas}</table>'
              f'<p><a href="{url}?v=analizar" style="color:#4f46e5">Analizar en la página →</a> · '
              f'<a href="{url}?v=estrategias" style="color:#4f46e5">Mis alertas</a></p>'
              '<p style="font-size:12px;color:#6b7280">Cada alerta salta una sola vez. Precios de BYMA con demora. '
              'Es un aviso automático, no una recomendación de compra o venta.</p></div></body></html>')
    return asunto, cuerpo


def revisar(url: str, precios: dict | None = None, log=print) -> dict:
    """Guarda el cruce antes de enviar y reclama atómicamente cada aviso.

    Si falla el correo se reintenta aunque el precio haya revertido. La concesión
    vence tras 30 min si el proceso muere. Una caída después de la aceptación
    del proveedor y antes del UPDATE puede provocar un reenvío (at-least-once).
    """
    iniciar()
    activas = db.ejecutar("SELECT * FROM alertas WHERE activa=1", todos=True)
    if not activas:
        return {"revisadas": 0, "saltaron": 0, "mails": 0}
    if precios is None:
        precios = cotizaciones() if any(not a["disparada"] for a in activas) else {}
    por_usuario: dict = {}
    saltaron = 0
    for a in activas:
        if a["disparada"]:
            continue
        c = precios.get(a["ticker"])
        if c and cumple(a, c):
            r = db.ejecutar("UPDATE alertas SET disparada=?, precio_disparo=?, pct_disparo=? "
                            "WHERE id=? AND activa=1 AND disparada IS NULL RETURNING id",
                            (db.ahora(), c["precio"], c["pct"], a["id"]), uno=True)
            saltaron += int(bool(r))
    pendientes = db.ejecutar("SELECT * FROM alertas WHERE activa=1 AND disparada IS NOT NULL", todos=True)
    for a in pendientes:
        por_usuario.setdefault(a["email"], []).append(a)
    mails = fallidos = 0
    for email, saltadas in por_usuario.items():
        token = uuid.uuid4().hex
        ahora = dt.datetime.now(dt.timezone.utc)
        hasta = (ahora + _LEASE).isoformat(timespec="seconds")
        reclamadas = []
        for a in saltadas:
            r = db.ejecutar("UPDATE alertas SET reclamo=?, reclamo_hasta=? WHERE id=? AND activa=1 "
                            "AND disparada IS NOT NULL AND (reclamo_hasta IS NULL OR reclamo_hasta<=?) RETURNING id",
                            (token, hasta, a["id"], ahora.isoformat(timespec="seconds")), uno=True)
            if r:
                reclamadas.append(a)
        if not reclamadas:
            continue
        try:
            lote = [(a, {"precio": a["precio_disparo"], "pct": a["pct_disparo"] or 0.0}) for a in reclamadas]
            asunto, cuerpo = _mail(email, lote, url)
            ok, det = notificar.enviar_html(email, asunto, cuerpo)
        except Exception as exc:
            ok, det = False, type(exc).__name__
        if ok:
            db.ejecutar("UPDATE alertas SET activa=0, reclamo=NULL, reclamo_hasta=NULL WHERE reclamo=?", (token,))
        else:
            db.ejecutar("UPDATE alertas SET reclamo=NULL, reclamo_hasta=NULL WHERE reclamo=?", (token,))
            fallidos += len(reclamadas)
        mails += int(ok)
        log(f"[alertas] {len(reclamadas)} alerta(s), mail {'enviado' if ok else 'pendiente de reintento'}")
    return {"revisadas": len(activas), "saltaron": saltaron, "mails": mails, "fallidos": fallidos}
