"""Resumen del mercado de la mañana (mail opcional, días hábiles a las 9:30).

Junta: dólares, brecha y riesgo país; Merval y S&P 500; lo que más se movió ayer en BYMA; cómo vienen los activos
que sigue el usuario; y el calendario de hoy y de la semana. Datos de mercado, no recomendaciones.
"""
from __future__ import annotations

import datetime as dt
import uuid
import html

from . import alertas, calendario, db, mapa_calor, notificar, suscripciones

AR = dt.timezone(dt.timedelta(hours=-3))
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
         "noviembre", "diciembre"]


def _n(x, d=0):
    if x is None:
        return "–"
    return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _pct(x):
    if x is None:
        return "–"
    color = "#16a34a" if x > 0 else "#dc2626" if x < 0 else "#6b7280"
    return f'<span style="color:{color};font-weight:700">{"+" if x > 0 else ""}{_n(x, 2)}%</span>'


def _fecha_larga(f: dt.date) -> str:
    return f"{DIAS[f.weekday()]} {f.day} de {MESES[f.month - 1]}"


def comunes(mercado: dict) -> dict:
    """Lo que es igual para todos: se arma una sola vez por mañana."""
    hoy = dt.datetime.now(AR).date()
    mapas = {}
    for u in ("acciones", "cedears"):
        try:
            mapas[u] = mapa_calor.calcular(u, "1D")
        except Exception:  # noqa: BLE001
            mapas[u] = {"filas": []}
    try:
        cal = calendario.eventos(dias=7)["eventos"]
    except Exception:  # noqa: BLE001
        cal = calendario.macro(hoy, hoy + dt.timedelta(days=7))
    return {"hoy": hoy, "mercado": mercado or {}, "mapas": mapas, "calendario": cal}


def _bloque_movidas(m: dict, titulo: str) -> str:
    filas = [f for f in m.get("filas", [])][:40]
    if not filas:
        return ""
    suben = sorted(filas, key=lambda f: -f["pct"])[:3]
    bajan = sorted(filas, key=lambda f: f["pct"])[:3]
    li = lambda fs: "".join(f'<li><b>{html.escape(f["ticker"])}</b> {_pct(f["pct"])}</li>' for f in fs)
    return (f'<td style="vertical-align:top;padding:6px 10px"><div style="font-weight:800;margin-bottom:4px">{titulo}</div>'
            f'<div style="font-size:12px;color:#6b7280">Más subieron</div><ul style="margin:2px 0 8px;padding-left:18px">{li(suben)}</ul>'
            f'<div style="font-size:12px;color:#6b7280">Más bajaron</div><ul style="margin:2px 0;padding-left:18px">{li(bajan)}</ul></td>')


def armar(email: str, c: dict, url: str, precios: dict | None = None) -> tuple[str, str]:
    m, hoy = c["mercado"], c["hoy"]
    D = m.get("dolares") or {}
    datos = []
    for k, n in (("contadoconliqui", "Dólar CCL"), ("bolsa", "Dólar MEP"), ("oficial", "Dólar oficial"), ("blue", "Dólar blue")):
        if D.get(k):
            datos.append((n, "$ " + _n(D[k].get("valor")), f"del {D[k]['del']}" if D[k].get("del") else ""))
    if m.get("brecha") is not None:
        datos.append(("Brecha CCL", _n(m["brecha"], 1) + "%", ""))
    rp = m.get("riesgo_pais") or {}
    if rp.get("valor"):
        datos.append(("Riesgo país", _n(rp["valor"]), ""))
    for x in m.get("indices") or []:
        if x.get("nombre") in ("Merval", "S&P 500"):
            datos.append((x["nombre"], _n(x["valor"], 0 if x["valor"] > 10000 else 2), _pct(x.get("var"))))
    celdas = "".join(f'<td style="padding:8px;border:1px solid #e5e7eb;border-radius:8px"><div style="font-size:11px;color:#6b7280">{n}</div>'
                     f'<div style="font-size:16px;font-weight:800">{v}</div><div style="font-size:12px">{s}</div></td>' for n, v, s in datos)
    # activos que sigue
    precios = precios if precios is not None else alertas.cotizaciones()
    segs = [s["ticker"] for s in db.seguimientos(email)]
    tuyos = ""
    if segs:
        li = "".join(f'<tr><td style="padding:4px 0"><b>{html.escape(t)}</b></td><td style="text-align:right">'
                     f'{("$ " + _n(precios[t]["precio"], 2)) if t in precios else "–"}</td>'
                     f'<td style="text-align:right;padding-left:12px">{_pct(precios[t]["pct"]) if t in precios else ""}</td></tr>'
                     for t in segs[:15])
        tuyos = (f'<h3 style="margin:18px 0 6px">Tus activos (último cierre)</h3>'
                 f'<table style="width:100%;font-size:14px;border-collapse:collapse">{li}</table>')
    # calendario
    eventos = [e for e in c["calendario"] if e["tipo"] == "macro" or e.get("ticker") in segs or e.get("tuyo")]
    hoy_iso = hoy.isoformat()
    cal = ""
    if eventos:
        li = "".join(f'<li>{"<b>HOY</b> · " if e["fecha"] == hoy_iso else _fecha_larga(dt.date.fromisoformat(e["fecha"])) + " · "}'
                     f'{html.escape(e["titulo"])}{" (" + e["hora"] + ")" if e.get("hora") else ""}</li>' for e in eventos[:8])
        cal = f'<h3 style="margin:18px 0 6px">Agenda de la semana</h3><ul style="padding-left:18px;font-size:14px;margin:0">{li}</ul>'
    movidas = _bloque_movidas(c["mapas"].get("acciones", {}), "Acciones BYMA") + _bloque_movidas(c["mapas"].get("cedears", {}), "CEDEARs")
    asunto = f"☕ Resumen del mercado · {_fecha_larga(hoy)}"
    cuerpo = ('<html><body style="margin:0;background:#f3f4f6;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#1f2937">'
              '<div style="max-width:660px;margin:0 auto;padding:18px;background:#fff">'
              '<div style="background:linear-gradient(135deg,#111827,#312e81);color:#fff;padding:18px;border-radius:14px">'
              f'<div style="font-size:12px;opacity:.75">TradingAgents-AR · resumen de la mañana · {_fecha_larga(hoy)}</div>'
              '<div style="font-size:22px;font-weight:800;margin-top:4px">Cómo arranca el mercado</div></div>'
              f'<table style="width:100%;border-collapse:separate;border-spacing:6px;margin-top:10px"><tr>{celdas}</tr></table>'
              f'<h3 style="margin:18px 0 6px">Lo que más se movió en el último cierre</h3><table style="width:100%;font-size:14px"><tr>{movidas}</tr></table>'
              + tuyos + cal +
              f'<p style="margin-top:18px"><a href="{url}?v=calor" style="color:#4f46e5;font-weight:700">Ver el mapa de calor →</a></p>'
              f'<p style="font-size:12px;color:#6b7280">Para dejar de recibir este resumen, desactivalo en <a href="{url}?v=estrategias">Mis estrategias</a>. '
              'Precios con demora. Es información de mercado, no asesoramiento financiero.</p></div></body></html>')
    return asunto, cuerpo


def _habilitado(email: str) -> bool:
    # Las tareas automáticas no deben iniciar un nuevo período de prueba.
    return suscripciones.plan_de(email, iniciar_prueba=False)["plan"] in ("investor", "quantpro")


def correr(url: str, mercado: dict, log=print, forzar_email: str | None = None) -> dict:
    """Manda el resumen a quienes lo activaron (o a uno solo, para probar)."""
    hoy = dt.datetime.now(AR).date()
    if not forzar_email and hoy.weekday() >= 5:
        return {"enviados": 0, "motivo": "fin de semana"}
    usuarios = [forzar_email] if forzar_email else [u["email"] for u in db.usuarios_resumen_diario()]
    usuarios = [email for email in usuarios if _habilitado(email)]
    if not usuarios:
        return {"enviados": 0}
    if not forzar_email:
        db.ejecutar("CREATE TABLE IF NOT EXISTS resumen_envios (email TEXT NOT NULL, fecha TEXT NOT NULL, "
                    "enviado INTEGER DEFAULT 0, reclamo TEXT, reclamo_hasta TEXT, PRIMARY KEY(email, fecha))")
    c = comunes(mercado)
    precios = alertas.cotizaciones()
    enviados = fallidos = 0
    for email in usuarios:
        # Revalidar después de calcular los datos comunes, antes del reclamo y el envío.
        if not _habilitado(email) or (not forzar_email and not (db.usuario(email) or {}).get("resumen_diario")):
            continue
        token = uuid.uuid4().hex
        dia = hoy.isoformat()
        if not forzar_email:
            ahora = dt.datetime.now(dt.timezone.utc)
            hasta = (ahora + dt.timedelta(minutes=30)).isoformat(timespec="seconds")
            r = db.ejecutar("INSERT INTO resumen_envios (email, fecha, reclamo, reclamo_hasta) VALUES (?,?,?,?) "
                            "ON CONFLICT (email, fecha) DO UPDATE SET reclamo=excluded.reclamo, "
                            "reclamo_hasta=excluded.reclamo_hasta WHERE resumen_envios.enviado=0 AND "
                            "(resumen_envios.reclamo_hasta IS NULL OR resumen_envios.reclamo_hasta<=?) RETURNING email",
                            (email, dia, token, hasta, ahora.isoformat(timespec="seconds")), uno=True)
            if not r:
                continue
        try:
            asunto, cuerpo = armar(email, c, url, precios)
            ok, det = notificar.enviar_html(email, asunto, cuerpo)
        except Exception as e:  # noqa: BLE001
            ok, det = False, type(e).__name__
        if not forzar_email:
            db.ejecutar("UPDATE resumen_envios SET enviado=?, reclamo=NULL, reclamo_hasta=NULL "
                        "WHERE email=? AND fecha=? AND reclamo=?", (int(ok), email, dia, token))
        enviados += int(ok)
        fallidos += int(not ok)
        log(f"[resumen] {'enviado' if ok else 'pendiente de reintento'}")
    return {"enviados": enviados, "usuarios": len(usuarios), "fallidos": fallidos}
