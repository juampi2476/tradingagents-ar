"""Analista quant: genera la recomendación periódica de cada usuario y la manda por mail y WhatsApp."""
from __future__ import annotations

import datetime as dt
import traceback
from urllib.parse import quote

import requests

from . import db, notificar, quant
from . import portafolio as cartera
from .datos import mercado

FRECUENCIAS = {"diaria": 1, "semanal": 7, "quincenal": 14, "mensual": 28}


def _hoy() -> str:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=-3))).date().isoformat()


def precios_ars(tickers: list[str], hoy: str) -> dict:
    out = {}
    for t in tickers:
        try:
            df = mercado.precios(f"{t}.BA", hoy, 15)
            if not df.empty:
                out[t] = float(df["Close"].iloc[-1])
        except Exception:  # noqa: BLE001
            pass
    return out


def generar(email: str, cfg: dict, hoy: str | None = None, guardar: bool = True) -> dict:
    hoy = hoy or _hoy()
    pf = db.leer_portafolio(email)
    propios = [p["ticker"] for p in (pf or {}).get("posiciones", []) if p.get("tipo") != "futuro"]
    res = quant.analizar(hoy, cfg.get("perfil", "moderado"), cfg.get("universo", "con_cripto"), propios,
                         banda=float(cfg.get("banda", 3)) / 100)
    if res.get("error"):
        return res
    if pf:
        v = cartera.valuar(pf["posiciones"], pf["efectivo"], hoy)
        pos = {p["ticker"]: p for p in v["posiciones"]}
        faltan = [t for t in res["pesos"] if t not in pos or not pos[t].get("precio")]
        pa = {t: float(p["precio"]) for t, p in pos.items() if p.get("precio")}
        pa.update(precios_ars(faltan, hoy))
        res["ordenes"] = quant.ordenes(v, res["pesos"], pa, banda=float(cfg.get("banda", 3)) / 100,
                                       tasa=float((res.get("metodo_combo") or {}).get("tasa", 1.0)))
        res["total_ars"] = v.get("total_ars")
    hist = db.quant_historial(email)
    try:
        nuc = quant.nucleo(hoy, cfg.get("universo", "con_cripto"), propios, float(cfg.get("banda", 3)) / 100)
        diario = nuc[0] if nuc else quant.diario_universo(hoy, cfg.get("universo", "con_cripto"), propios)
        res["papel"] = quant.seguimiento_papel(hist, diario)
    except Exception:  # noqa: BLE001
        res["papel"] = None
    if guardar:
        db.guardar_quant_historial(email, hoy, {"pesos": res["pesos"], "perfil": cfg.get("perfil"),
                                                "exposicion": res["exposicion"]})
    return res


def _n(x, d=1):
    return "–" if x is None else f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def texto_whatsapp(res: dict, url: str) -> str:
    p = res["perfil"]["nombre"]
    lineas = [f"📊 *Analista quant* ({p}) — señales al {res['fecha_señal']}"]
    o = res.get("ordenes")
    if o:
        ops = [f for f in o["filas"] if f["accion"] != "mantener"]
        if not ops:
            lineas.append("✅ Tu cartera está alineada: no hace falta operar.")
        for f in ops[:12]:
            ic = "🔴 VENDER" if f["accion"] == "vender" else "🟢 COMPRAR"
            u = f" {f['unidades']} u." if f["unidades"] else ""
            lineas.append(f"{ic} {f['ticker']}{u} ({_n(f['peso_actual'])}% → {_n(f['peso_objetivo'])}%)")
    else:
        top = sorted(res["pesos"].items(), key=lambda x: -x[1])[:10]
        lineas.append("Cartera objetivo: " + ", ".join(f"{t} {_n(w * 100, 0)}%" for t, w in top))
    lineas.append(f"💵 Liquidez: {_n(res['liquidez'], 0)}% · vol. estimada {_n(res['vol_estimada'])}%")
    c = next(e for e in res["estrategias"] if e["id"] == "cartera")
    pf = c["prueba_final"]
    if pf:
        lineas.append(f"Prueba final (últimos 3 años): {_n(pf['cagr'])}% anual, peor caída −{_n(pf['max_dd'], 0)}%.")
    lineas.append("Sugerencia automática basada en papers, no asesoramiento. Detalle: " + url)
    return "\n".join(lineas)


def html_mail(res: dict, url: str) -> tuple[str, str]:
    p = res["perfil"]
    asunto = f"Analista quant ({p['nombre']}): qué comprar y qué vender — {res['fecha_señal']}"
    filas = ""
    o = res.get("ordenes")
    if o:
        for f in o["filas"]:
            col = {"vender": "#dc2626", "comprar": "#16a34a", "mantener": "#6b7280"}[f["accion"]]
            filas += (f"<tr><td style='padding:6px 10px;color:{col};font-weight:700'>{f['accion'].upper()}</td>"
                      f"<td style='padding:6px 10px'><b>{f['ticker']}</b></td>"
                      f"<td style='padding:6px 10px;text-align:right'>{f['unidades'] or ''}</td>"
                      f"<td style='padding:6px 10px;text-align:right'>{_n(f['peso_actual'])}% → <b>{_n(f['peso_objetivo'])}%</b></td>"
                      f"<td style='padding:6px 10px;text-align:right'>{'$ ' + _n(f['monto_ars'], 0) if f['monto_ars'] else ''}</td></tr>")
        tabla = ("<table style='border-collapse:collapse;font-size:14px'><tr style='background:#f3f4f6'><th>Acción</th>"
                 "<th>Activo</th><th>Unidades</th><th>Peso hoy → objetivo</th><th>Monto</th></tr>" + filas + "</table>")
    else:
        tabla = "<p>Cargá tu cartera en la página para recibir órdenes concretas. Cartera objetivo:</p><ul>" + "".join(
            f"<li>{t}: {_n(w * 100)}%</li>" for t, w in sorted(res["pesos"].items(), key=lambda x: -x[1])) + "</ul>"
    est = ""
    for e in res["estrategias"]:
        t, pf = e["todo"], e["prueba_final"]
        est += (f"<tr><td style='padding:5px 8px'>{e['nombre']}<br><span style='color:#6b7280;font-size:12px'>{e['paper']}</span></td>"
                f"<td style='padding:5px 8px;text-align:right'>{_n(t.get('cagr'))}%</td><td style='padding:5px 8px;text-align:right'>{_n(t.get('sharpe'), 2)}</td>"
                f"<td style='padding:5px 8px;text-align:right'>{_n(pf.get('cagr')) if pf else '–'}%</td>"
                f"<td style='padding:5px 8px;text-align:right'>−{_n(t.get('max_dd'), 0)}%</td></tr>")
    papel = res.get("papel")
    txt_papel = (f"<p>📒 <b>Seguimiento en papel</b> desde {papel['desde']}: siguiendo las recomendaciones, "
                 f"<b>{_n(papel['cartera'])}%</b> contra {_n(papel['sp500'])}% del S&amp;P 500 (en dólares, sin costos).</p>"
                 if papel else "")
    html = f"""<div style="font-family:Arial,sans-serif;max-width:720px;color:#111">
<h2 style="margin:0 0 6px">📊 Analista quant — perfil {p['nombre']}</h2>
<p style="color:#555;margin:0 0 14px">Señales con datos hasta {res['fecha_señal']}. {p['desc']}</p>
<h3>Qué hacer</h3>{tabla}
<p>💵 Liquidez objetivo: <b>{_n(res['liquidez'], 0)}%</b> (el control de volatilidad deja parte en efectivo cuando el mercado está nervioso).
Volatilidad estimada de la cartera: {_n(res['vol_estimada'])}% anual.</p>
{txt_papel}
<h3>Cómo les fue a las estrategias (backtest {res['desde'][:7]} a {res['hasta'][:7]}, con costos BYMA)</h3>
<table style="border-collapse:collapse;font-size:13px"><tr style="background:#f3f4f6"><th>Estrategia</th><th>Anual</th><th>Sharpe</th><th>Últimos 3 años</th><th>Peor caída</th></tr>{est}</table>
<p style="color:#6b7280;font-size:12px">Los "últimos 3 años" son una prueba final que no se usó para armar nada. Sesgo de supervivencia: el universo son los CEDEARs de hoy.
Es una sugerencia automática basada en papers académicos, no asesoramiento financiero. No se ejecuta ninguna operación por vos.</p>
<p><a href="{url}">Ver todo en la página</a></p></div>"""
    return asunto, html


def enviar_whatsapp(tel: str, clave: str, texto: str) -> tuple[bool, str]:
    """CallMeBot: servicio gratuito para mandarte WhatsApp a vos mismo (pide activarlo una vez)."""
    try:
        r = requests.get("https://api.callmebot.com/whatsapp.php",
                         params={"phone": tel, "text": texto, "apikey": clave}, timeout=30)
        ok = r.status_code == 200 and "error" not in r.text.lower()[:300]
        return ok, "enviado por WhatsApp" if ok else f"CallMeBot: {r.status_code} {r.text[:150]}"
    except Exception as e:  # noqa: BLE001
        return False, f"CallMeBot: {e}"


def enviar(email: str, cfg: dict, res: dict, url: str) -> list[str]:
    det = []
    canal = cfg.get("canal", "mail")
    if canal in ("mail", "ambos"):
        asunto, html = html_mail(res, url)
        ok, d = notificar.enviar_html(email, asunto, html)
        det.append(("✅ " if ok else "⚠️ ") + d)
    if canal in ("whatsapp", "ambos"):
        if cfg.get("tel") and cfg.get("clave_wa"):
            ok, d = enviar_whatsapp(cfg["tel"], cfg["clave_wa"], texto_whatsapp(res, url))
            det.append(("✅ " if ok else "⚠️ ") + d)
        else:
            det.append("⚠️ Falta tu número o tu clave de CallMeBot para WhatsApp.")
    return det


def le_toca(cfg: dict, ahora: dt.datetime) -> bool:
    if not cfg.get("activo", True):
        return False
    ar = dt.timezone(dt.timedelta(hours=-3))
    hoy = ahora.astimezone(ar).date()
    frec = cfg.get("frecuencia", "mensual")
    if frec == "diaria" and hoy.weekday() >= 5:   # la diaria solo en días hábiles
        return False
    ult = cfg.get("ultimo_envio")
    if not ult:
        return True
    dias = (hoy - dt.datetime.fromisoformat(ult).astimezone(ar).date()).days
    return dias >= max(1, FRECUENCIAS.get(frec, 28) - 1)


def correr(url: str, log=print, forzar_email: str | None = None) -> int:
    ahora = dt.datetime.now(dt.timezone.utc)
    enviados = 0
    for cfg in db.quant_usuarios():
        email = cfg["email"]
        if forzar_email and email != forzar_email:
            continue
        if not forzar_email and not le_toca(cfg, ahora):
            continue
        try:
            log(f"{email}: analista quant ({cfg.get('perfil')}, {cfg.get('frecuencia')})")
            res = generar(email, cfg)
            if res.get("error"):
                log(f"{email}: quant sin resultado ({res['error']})")
                continue
            for d in enviar(email, cfg, res, url):
                log(f"{email}: {d}")
            db.marcar_quant_envio(email)
            enviados += 1
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            log(f"{email}: error en el analista quant: {e}")
    return enviados
