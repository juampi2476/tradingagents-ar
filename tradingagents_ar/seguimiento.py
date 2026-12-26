"""Memoria de estrategias y seguimiento semanal.

- contexto_usuario(): lo que el inversor anotó sobre ese activo (su estrategia,
  su posición en el portafolio y lo que se le recomendó la última vez).
- avance(): cómo le fue a la recomendación anterior (precio en pesos y en USD CCL, stop/objetivo).
- correr_semanal(): para cada usuario con activos seguidos, vuelve a analizar cada uno con su
  contexto, guarda el resultado y le manda un mail con el avance de cada estrategia.
"""
from __future__ import annotations

from . import suscripciones
import datetime as dt
import html
import threading
import traceback
import uuid

from . import db, notificar, reporte_mail
from .config import CONFIG
from .agentes.decision import linea_corta, titulo
from .agentes.grafo import TradingAgentsAR

ESTADO = {"corriendo": False, "inicio": None, "fin": None, "log": [], "enviados": 0, "errores": 0}
_LOCK = threading.Lock()
DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
AR = dt.timezone(dt.timedelta(hours=-3))
# Frecuencia del mail de cada activo seguido. Las dos primeras son del plan Quant Pro.
FRECUENCIAS = {"2xdia": "dos veces por día", "diaria": "diaria", "semanal": "semanal",
               "quincenal": "quincenal", "mensual": "mensual"}
FRECUENCIAS_ALTAS = ("2xdia", "diaria")
TURNOS = ("manana", "tarde")     # 10:00 y 17:30 (hora argentina), lo dispara GitHub Actions


def le_toca(seg: dict, dia_mail: int, ahora: dt.datetime, turno: str = "manana", plan_alto: bool = True) -> bool:
    """¿Corresponde mandar este activo en esta corrida?
    2xdia: días hábiles a la mañana y a la tarde · diaria: días hábiles a la mañana ·
    semanal / quincenal: el día elegido, cada 7 / 14 días · mensual: el primer día hábil del mes."""
    f = seg.get("frecuencia") or "semanal"
    if f not in FRECUENCIAS or (f in FRECUENCIAS_ALTAS and not plan_alto):
        f = "semanal"
    local = ahora.astimezone(AR)
    hoy, habil = local.date(), local.weekday() < 5
    ult = None
    if seg.get("ultimo_envio"):
        try:
            ult = dt.datetime.fromisoformat(seg["ultimo_envio"]).astimezone(AR)
        except ValueError:
            ult = None
    if turno == "tarde":
        return f == "2xdia" and habil and (ult is None or local - ult >= dt.timedelta(hours=4))
    if f in FRECUENCIAS_ALTAS:
        return habil and (ult is None or ult.date() < hoy)
    if f == "mensual":
        return habil and (ult is None or (ult.year, ult.month) != (hoy.year, hoy.month))
    minimo = 13 if f == "quincenal" else 6
    return local.weekday() == int(dia_mail or 0) and (ult is None or (hoy - ult.date()).days >= minimo)


def _fecha_corta(iso: str | None) -> str:
    try:
        return dt.date.fromisoformat(str(iso)[:10]).strftime("%d/%m")
    except Exception:  # noqa: BLE001
        return str(iso or "")


def contexto_usuario(email: str | None, ticker: str) -> str:
    if not email:
        return ""
    partes = []
    seg = [s for s in db.seguimientos(email) if s["ticker"] == ticker]
    if seg and seg[0].get("estrategia"):
        partes.append(f"- Estrategia que el inversor anotó para {ticker}: «{seg[0]['estrategia']}»")
    return "\n".join(partes)


def avance(previo: dict | None, res: dict) -> dict | None:
    """Comparación entre el análisis anterior y el actual."""
    if not previo:
        return None
    p = res.get("paquete") or {}
    from .instrumentos import NOMBRE_MONEDA, SIMBOLOS
    mon = (p.get("instrumento") or {}).get("moneda") or "ARS"
    precio = (p.get("resumen") or {}).get("ultimo")
    usd = (p.get("arbitraje") or {}).get("precio_usd")
    out = {"desde": previo["fecha"], "decision_anterior": previo["decision"],
           "decision_nueva": res["decision"]["decision"], "precio_anterior": previo["precio"], "precio": precio}
    if precio and previo.get("precio"):
        out["var_ars"] = round((precio / previo["precio"] - 1) * 100, 2)
    if usd and previo.get("precio_usd"):
        out["var_usd"] = round((usd / previo["precio_usd"] - 1) * 100, 2)
    v = out.get("var_ars")
    v_nivel = out.get("var_usd", v)      # stop y objetivo se deciden en dólares del activo original
    if v is not None and previo["decision"] in ("COMPRAR", "LARGO"):
        out["stop_tocado"] = bool(previo.get("stop") and v_nivel <= -previo["stop"])
        out["objetivo_tocado"] = bool(previo.get("objetivo") and v_nivel >= previo["objetivo"])
    nuevo = res["decision"]
    if nuevo.get("plazos"):
        return _avance_puntaje(out, previo, nuevo, v, mon)
    cambio = "mantiene" if out["decision_anterior"] == out["decision_nueva"] else "cambia"
    txt = f"Desde el {_fecha_corta(out['desde'])} ({out['decision_anterior']}"
    if previo.get("precio"):
        txt += f" a {SIMBOLOS.get(mon, mon)} {previo['precio']:,.2f}"
    txt += ")"
    if v is not None:
        txt += f" el precio {'subió' if v >= 0 else 'bajó'} {abs(v):.1f}% en {NOMBRE_MONEDA.get(mon, mon)}"
        if out.get("var_usd") is not None:
            txt += f" y {'subió' if out['var_usd'] >= 0 else 'bajó'} {abs(out['var_usd']):.1f}% en dólares CCL"
    txt += f". La recomendación {cambio}: {out['decision_nueva']}."
    if out.get("stop_tocado"):
        txt += " ⚠️ Tocó el stop loss que se había sugerido."
    if out.get("objetivo_tocado"):
        txt += " 🎯 Alcanzó el objetivo que se había sugerido."
    out["texto"] = txt
    return out


def _avance_puntaje(out: dict, previo: dict, d: dict, v, mon: str) -> dict:
    """Si cambió el cartel desde la última vez y por qué, comparando el mismo plazo parte por parte."""
    from .instrumentos import NOMBRE_MONEDA
    k, p = d["plazo"], d["plazos"][d["plazo"]]
    vd: dict = {}
    try:
        vd = db.leer_analisis(previo["id"])["decision"]
        viejos = vd.get("plazos") or {}
        antes = viejos.get(k)
    except Exception:  # noqa: BLE001
        viejos, antes = {}, None
    if d.get("ambito") == "internacional":        # se compara el activo original en su moneda: los pesos del CEDEAR mezclan el dólar
        mon = {"US$": "USD", "R$": "BRL", "€": "EUR", "¥": "JPY"}.get(d.get("moneda"), "USD")
        mismo = (vd.get("medicion") or {}).get("simbolo") == (d.get("medicion") or {}).get("simbolo") and vd.get("moneda") == d.get("moneda")
        v = (d["precio"] / vd["precio"] - 1) * 100 if mismo and vd.get("precio") and d.get("precio") else None
        out.pop("stop_tocado", None), out.pop("objetivo_tocado", None)
        if v is not None and antes and antes.get("stop"):
            out["stop_tocado"], out["objetivo_tocado"] = d["precio"] <= antes["stop"], d["precio"] >= antes["objetivo"]
    pct = f"{abs(v):.1f}".replace(".", ",") if v is not None else ""
    mov = f" El precio {'subió' if v >= 0 else 'bajó'} {pct}% en {NOMBRE_MONEDA.get(mon, mon)} desde entonces." if pct else ""
    desde = _fecha_corta(out["desde"])
    if not antes:
        out["texto"] = f"El análisis del {desde} {'era a otro plazo' if viejos else 'usaba otro método'}, así que los carteles no se comparan.{mov}"
        out["decision_anterior"] = out["decision_nueva"]        # para no marcar un cambio que no hubo
        return out
    out.update(decision_anterior=antes["decision"], decision_nueva=p["decision"], puntaje_anterior=antes["puntaje"], puntaje=p["puntaje"])
    a = {x["id"]: x for x in antes["partes"]}
    difs = sorted(((x["puntos"] - a[x["id"]]["puntos"], x, a[x["id"]]["puntos"]) for x in p["partes"] if x["id"] in a), key=lambda t: -abs(t[0]) * t[1]["peso"])
    porque = "; ".join(f"{x['nombre'].lower()} pasó de {b} a {x['puntos']}" for dif, x, b in difs[:2] if abs(dif) >= 3)
    cartel = (f"sigue en {p['decision']}" if antes["decision"] == p["decision"] else f"cambió de {antes['decision']} a {p['decision']}")
    out["texto"] = (f"{'Hasta que vence' if k == 'venc' else 'A ' + p['nombre']}, desde el {desde} {cartel}: el puntaje fue de {antes['puntaje']} a {p['puntaje']}"
                    + (f" ({porque})" if porque else "") + "." + mov)
    if out.get("stop_tocado"):
        out["texto"] += " ⚠️ Tocó el stop que se había mostrado."
    elif out.get("objetivo_tocado"):
        out["texto"] += " 🎯 Llegó al objetivo que se había mostrado."
    return out


def _precio_byma(ticker: str) -> float | None:
    from .instrumentos import _panel
    for p in ("arg_cedears", "arg_stocks"):
        try:
            return float(_panel(p)[ticker]["c"]) or None
        except (KeyError, TypeError, ValueError):
            pass
    return None


def _del_dia(ticker: str, tipo: str | None, hoy: str, modo: str, correr, plazo: str = "") -> dict:
    """Un solo análisis por activo y por día: dos personas (o la misma dos veces) ven la misma conclusión. Se rehace si el precio
    se movió más de lo que se mueve en un día normal. No guarda nada personal."""
    import copy
    from .agentes.grafo import VERSION_ANALISIS
    from .datos import cache, mercado
    from .instrumentos import resolver_analisis
    inst = resolver_analisis(ticker, tipo)
    clave = f"analisis|{VERSION_ANALISIS}|{inst.ticker}|{inst.tipo}|{hoy}|{modo}|{plazo}"
    ahora, previo = _precio_byma(inst.ticker), cache.leer(clave, 24)
    if previo:
        antes, normal = previo.get("precio_byma"), previo["res"]["decision"].get("atr_pct") or 3.0
        if not (ahora and antes) or abs(ahora / antes - 1) * 100 <= normal:
            return {**copy.deepcopy(previo["res"]), "hora_analisis": previo["hora"]}
        for s in {inst.yahoo_local, inst.yahoo_externo}:
            mercado.olvidar_precios(s, hoy)
    res = correr()
    hora = dt.datetime.now(AR).strftime("%H:%M")
    cache.guardar(clave, {"res": copy.deepcopy(res), "precio_byma": ahora, "hora": hora})
    return {**res, "hora_analisis": hora}


def analizar_para(email: str | None, ticker: str, tipo: str | None, hoy: str, progreso=None,
                  proveedor: str | None = None, semanal: bool = False, modo: str = "rapido",
                  plazo: str | None = None) -> dict:
    """Corre los agentes con el contexto del usuario y guarda el resultado en su memoria."""
    from .agentes import puntaje
    previo = db.ultimo_analisis(email, ticker) if email else None
    if plazo not in (*puntaje.PLAZOS, "venc"):       # el seguimiento usa el plazo que la persona eligió la última vez para ese activo
        try:
            plazo = ((db.leer_analisis(previo["id"]) or {}).get("decision") or {}).get("plazo") if previo else None
        except Exception:  # noqa: BLE001
            plazo = None
        plazo = plazo or puntaje.DEFECTO
    ctx = contexto_usuario(email, ticker)

    def correr():
        ta = TradingAgentsAR(proveedor=proveedor, verbose=False)
        r = ta.decidir(ticker, hoy, tipo, progreso=progreso, incluir_paquete=True, contexto_usuario=ctx, modo=modo, plazo=plazo)
        r["proveedor"] = ta.llm.proveedor
        return r
    # si el inversor anotó su estrategia o eligió una IA, el análisis es suyo y no se comparte
    compartible = not ctx and proveedor in (None, "", "auto") and CONFIG["proveedor"] == "auto"
    res = _del_dia(ticker, tipo, hoy, modo, correr, plazo) if compartible else correr()
    res["avance"] = avance(previo, res)
    res["id"] = uuid.uuid4().hex       # 128 bits (enlace para compartir el informe)
    db.guardar_analisis(res["id"], email, res, semanal=semanal)
    return res


# ------------------------------------------------------------------ mail semanal

def _mail_semanal(email: str, resultados: list, url_base: str) -> tuple[str, str]:
    filas = []
    for r in resultados:
        if "error" in r:
            filas.append(f'<div style="padding:12px;border:1px solid #fecaca;border-radius:10px;margin:10px 0">'
                         f'<b>{html.escape(r["ticker"])}</b>: no se pudo analizar ({html.escape(r["error"][:200])})</div>')
            continue
        d = r["decision"]
        color = reporte_mail.COLORES.get(d["decision"], "#6b7280")
        av = (r.get("avance") or {}).get("texto") or "Primer análisis de seguimiento de este activo."
        est = html.escape(r.get("estrategia") or "")
        pr = (r.get("paquete") or {}).get("precio")
        graf = ""
        if pr:
            graf = reporte_mail._grafico_linea(pr["fechas"][-90:], [
                {"label": "Cierre", "data": pr["close"][-90:], "color": "#4f46e5"},
                {"label": "SMA 50", "data": pr["sma50"][-90:], "color": "#f59e0b", "ancho": 1.5}],
                f"{r['ticker']} (3 meses, pesos)", w=600, h=200)
        filas.append(f'''
<div style="border:1px solid #e5e7eb;border-radius:14px;padding:16px;margin:14px 0">
  <table width="100%"><tr><td style="font-size:20px;font-weight:800">{html.escape(r["ticker"])}</td>
  <td align="right"><span style="background:{color};color:#fff;padding:6px 14px;border-radius:999px;font-weight:800">{titulo(d)}</span></td></tr></table>
  {f'<p style="font-size:12px;color:#6b7280;margin:6px 0">Tu estrategia: «{est}»</p>' if est else ''}
  <p style="font-size:14px;background:#f9fafb;padding:10px;border-radius:8px">{html.escape(av)}</p>
  <p style="font-size:13px">{html.escape(d["resumen"])}</p>
  <p style="font-size:12px;color:#374151">{linea_corta(d)}</p>
  {graf}
  <p><a href="{url_base}?r={r["id"]}" style="color:#4f46e5">Ver el análisis completo →</a></p>
</div>''')
    pf_html = ""
    pf = db.leer_portafolio(email)
    if pf:
        try:
            from .portafolio import valuar
            v = valuar(pf["posiciones"], pf["efectivo"], dt.date.today().isoformat())
            top = ", ".join(f"{p['ticker']} {p['peso']:.0%}" for p in v["posiciones"][:6])
            pf_html = (f'<div style="background:#eef2ff;border-radius:12px;padding:14px;margin:14px 0">'
                       f'<b>Tu portafolio hoy</b><br><span style="font-size:22px;font-weight:800">$ {v["total_ars"]:,.0f}</span>'
                       f' <span style="color:#4b5563">(US$ {v["total_usd"] or 0:,.0f} al CCL)</span><br>'
                       f'<span style="font-size:12px;color:#4b5563">Pesos: {html.escape(top)}</span><br>'
                       f'<a href="{url_base}#portafolio" style="font-size:13px;color:#4f46e5">Ver frontera eficiente y pesos óptimos →</a></div>')
        except Exception:  # noqa: BLE001
            pass
    resumen = ", ".join(f"{r['ticker']}: {r['decision']['decision']}" for r in resultados if "decision" in r)
    asunto = f"El avance de tus estrategias — {resumen}" if resumen else "El avance de tus estrategias"
    cuerpo = ('<html><body style="margin:0;background:#f3f4f6;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#1f2937">'
              '<div style="max-width:660px;margin:0 auto;padding:18px;background:#fff">'
              '<div style="background:linear-gradient(135deg,#111827,#312e81);color:#fff;padding:20px;border-radius:14px">'
              f'<div style="font-size:12px;opacity:.75">TradingAgents-AR · seguimiento · {dt.datetime.now(AR).strftime("%d/%m/%Y %H:%M")}</div>'
              '<div style="font-size:22px;font-weight:800;margin-top:4px">El avance de tus estrategias</div></div>'
              + pf_html + "".join(filas) +
              f'<p style="font-size:12px;color:#6b7280;margin-top:20px">Para cambiar cada cuánto te llega cada activo, dejar de seguir uno o '
              f'anotar tu estrategia, entrá a <a href="{url_base}#estrategias">Mis estrategias</a>.</p>'
              '<p style="font-size:11px;color:#9ca3af">Sistema experimental de agentes de IA. No es asesoramiento financiero.</p>'
              '</div></body></html>')
    return asunto, cuerpo


def _log(txt):
    ESTADO["log"].append(f"{dt.datetime.now().strftime('%H:%M:%S')} {txt}")
    ESTADO["log"] = ESTADO["log"][-200:]
    print("[semanal]", txt, flush=True)


def correr_semanal(url_base: str, forzar_email: str | None = None, ignorar_dia: bool = False, turno: str = "manana"):
    """Recorre los usuarios y les manda un mail con los activos a los que les toca en esta corrida,
    según la frecuencia elegida para cada uno (ver le_toca)."""
    turno = turno if turno in TURNOS else "manana"
    with _LOCK:
        if ESTADO["corriendo"]:
            return False
        ESTADO.update(corriendo=True, inicio=db.ahora(), fin=None, log=[], enviados=0, errores=0)
    try:
        hoy = dt.datetime.now(dt.timezone(dt.timedelta(hours=-3)))
        usuarios = db.usuarios_con_seguimientos()
        if forzar_email:
            usuarios = [u for u in usuarios if u["email"] == forzar_email] or [{"email": forzar_email, "dia_mail": hoy.weekday()}]
        _log(f"{len(usuarios)} usuario(s) con activos seguidos")
        for u in usuarios:
            email = u["email"]
            if not forzar_email and not suscripciones.alcanza(email, "investor"):
                _log(f"{email}: su plan no incluye el mail de seguimiento")
                continue
            segs = db.seguimientos(email)
            if not forzar_email and not ignorar_dia:
                alto = suscripciones.alcanza(email, "quantpro")
                segs = [s for s in segs if le_toca(s, u.get("dia_mail"), hoy, turno, alto)]
                if not segs:
                    continue
            resultados = []
            for s in segs:
                _log(f"{email}: analizando {s['ticker']}")
                try:
                    r = analizar_para(email, s["ticker"], s["tipo"], hoy.date().isoformat(), semanal=True, modo="completo")
                    r["estrategia"] = s.get("estrategia")
                    resultados.append(r)
                    db.marcar_envio(email, s["ticker"])
                except Exception as e:  # noqa: BLE001
                    traceback.print_exc()
                    ESTADO["errores"] += 1
                    resultados.append({"ticker": s["ticker"], "error": str(e)})
            if resultados:
                asunto, cuerpo = _mail_semanal(email, resultados, url_base)
                ok, det = notificar.enviar_html(email, asunto, cuerpo)
                _log(f"{email}: mail {'enviado' if ok else 'NO enviado'} ({det})")
                ESTADO["enviados"] += int(ok)
                try:
                    from . import whatsapp
                    r_wa = whatsapp.aviso_semanal(email, resultados, f"{url_base}?v=estrategias")
                    if r_wa:
                        _log(f"{email}: WhatsApp {'enviado' if r_wa[0] else 'NO enviado'} ({r_wa[1]})")
                except Exception as e:  # noqa: BLE001
                    _log(f"{email}: WhatsApp con error ({type(e).__name__})")
        # analista quant: a cada usuario según la frecuencia que eligió (solo en la corrida de la mañana)
        if turno == "manana" or forzar_email:
            try:
                from . import quant_envio
                ESTADO["enviados"] += quant_envio.correr(url_base, log=_log, forzar_email=forzar_email)
            except Exception as e:  # noqa: BLE001
                traceback.print_exc()
                _log(f"analista quant: error {e}")
        db.marcar_tarea("semanal", f"ok: {ESTADO['enviados']} mails, {ESTADO['errores']} errores")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _log(f"error general: {e}")
        db.marcar_tarea("semanal", f"error: {e}")
    finally:
        ESTADO.update(corriendo=False, fin=db.ahora())
    return True
