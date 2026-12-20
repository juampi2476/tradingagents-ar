"""Analista quant: genera la recomendación periódica de cada usuario y la manda por mail y WhatsApp."""
from __future__ import annotations

from . import suscripciones
import copy
import datetime as dt
import threading
import traceback
from urllib.parse import quote

import requests

from . import cartera_modelo as cm
from . import db, notificar, quant
from .datos import mercado
from .datos.cache import cacheado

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


def _registros_modelo(email: str, cfg: dict) -> list:
    """Revisiones guardadas de la cartera modelo (de la más nueva a la más vieja), desde el último reinicio."""
    desde = cfg.get("modelo_reinicio") or ""
    return [h for h in db.quant_historial(email, 400) if h.get("modelo") and (h.get("creado") or "") >= desde]


_LOCKS_ANALISIS: dict = {}
_LOCK_DICT = threading.Lock()


def clave_analisis(hoy: str, perfil: str, uni: str, banda: float) -> str:
    return f"quant|analisis|{quant.VERSION_MODELO}|{hoy}|{perfil}|{uni}|{round(float(banda), 4)}"


def analisis_compartido(hoy: str, perfil: str, uni: str, banda: float) -> dict:
    """quant.analizar depende solo de (día, perfil, universo, banda): no del usuario. Se calcula una vez y se guarda
    (disco y base de datos, con firma) para todos los usuarios con esos datos, y lo puede dejar listo de antemano
    el precálculo en segundo plano. Es exactamente el mismo resultado: solo cambia CUÁNDO se calcula.
    Devuelve una copia (generar le agrega la parte del usuario). Un candado por clave evita calcular dos veces
    lo mismo a la vez (el precálculo y un usuario)."""
    clave = clave_analisis(hoy, perfil, uni, banda)
    with _LOCK_DICT:
        candado = _LOCKS_ANALISIS.setdefault(clave, threading.Lock())
    def calcular():
        r = quant.analizar(hoy, perfil, uni, None, banda=banda)
        if r.get("error"):                       # un error (por ejemplo, sin precios) no se guarda
            raise _SinAnalisis(r)
        return r
    with candado:
        try:
            res = cacheado(clave, calcular, ttl_horas=30)
        except _SinAnalisis as e:
            return e.args[0]
        except Exception:  # noqa: BLE001  - si falla la caché (disco o base), se calcula igual sin guardar
            try:
                res = calcular()
            except _SinAnalisis as e:
                return e.args[0]
    return copy.deepcopy(res)


class _SinAnalisis(Exception):
    pass


def generar(email: str, cfg: dict, hoy: str | None = None, guardar: bool = True) -> dict:
    """Arma la cartera del analista desde cero con todo el mercado (sin mirar la cartera del usuario),
    la valoriza desde la última revisión y dice qué comprar y qué vender para seguir a los papers."""
    hoy = hoy or _hoy()
    uni = cfg.get("universo", "con_cripto")
    uni = uni if uni in ("con_cripto", "sin_cripto") else "con_cripto"
    banda = float(cfg.get("banda", 3)) / 100
    res = analisis_compartido(hoy, cfg.get("perfil", "moderado"), uni, banda)
    if res.get("error"):
        return res
    nuc = quant.nucleo(hoy, uni, None, banda)
    diario, rf = (nuc[0], nuc[1]) if nuc else (quant.diario_universo(hoy, uni), None)
    fecha_px = diario.index[-1].strftime("%Y-%m-%d")
    capital = float(cfg.get("capital") or cm.CAPITAL_INICIAL)

    recs = _registros_modelo(email, cfg)
    previos = [r for r in recs if r["fecha"] != hoy]
    ya_hoy = bool(recs) and recs[0]["fecha"] == hoy
    if ya_hoy:                                  # ya hubo revisión hoy: se rehace desde lo de antes (idempotente)
        antes = recs[0].get("antes")
        inicio = recs[0]["modelo"]["inicio"]
        capital = recs[0]["modelo"]["capital"]
    elif previos:
        antes, inicio = previos[0]["modelo"], previos[0]["modelo"]["inicio"]
    else:
        antes, inicio = None, None
    señal = res["fecha_señal"]                  # último mes CERRADO (igual que el backtest)
    tasa = float((res.get("metodo_combo") or {}).get("tasa", 1.0))
    # La MISMA función que reproduce el backtest en las pruebas (cartera_modelo.revision): valoriza, opera
    # solo con una señal mensual nueva y aplica el motor con todas las restricciones netas de comisiones.
    nuevo, ops, info = cm.revision(antes, hoy, diario, rf if rf is not None else 0.0, señal, res["pesos_ejecucion"],
                                   res["perfil"], banda, tasa, quant.COSTO, capital,
                                   dh_ret=quant._habiles(diario).pct_change(fill_method=None), inicio=inicio)
    operar, valor_antes = info["opera"], info["valor_antes"]
    actual = {"spy": nuevo["spy"], "sin_precio": info["sin_precio"]}
    try:
        ccl = float(mercado.serie_ccl(hoy).dropna().iloc[-1])
    except Exception:  # noqa: BLE001
        ccl = None
    px = precios_ars(sorted(set(nuevo["posiciones"]) | {o["ticker"] for o in ops}), hoy) if (ops or nuevo["posiciones"]) else {}
    cm.unidades(ops, px, ccl)
    local = cm.local_discreta(nuevo["posiciones"], px, ccl)      # simulación en BYMA, separada del registro en US$

    evol = [{"fecha": r["fecha"], "valor": round(cm.total(r["modelo"]), 2), "sp500": round(float(r["modelo"]["spy"]), 2)}
            for r in reversed(previos)]
    evol.append({"fecha": hoy, "valor": round(cm.total(nuevo), 2), "sp500": round(float(nuevo["spy"]), 2)})
    ult = previos[0] if previos else None
    desde_ult = None
    if ult:
        v0, s0 = cm.total(ult["modelo"]), float(ult["modelo"]["spy"])
        desde_ult = {"fecha": ult["fecha"], "cartera": round((valor_antes / v0 - 1) * 100, 2) if v0 else None,
                     "sp500": round((float(actual["spy"]) / s0 - 1) * 100, 2) if s0 else None}
    res["modelo"] = {"resumen": cm.resumen(nuevo), "ordenes": ops, "composicion": cm.composicion(nuevo),
                     "evolucion": evol[-60:], "nueva": antes is None, "desde_ultima": desde_ult, "ccl": ccl,
                     "revisiones": len(previos) + 1, "opera": operar, "señal": señal,
                     "sin_precio": actual.get("sin_precio", []), "local_discreta": local,
                     "registro": "US$ fraccionarios al precio del subyacente (igual que el backtest); las unidades en BYMA son una simulación aparte"}
    res["ordenes"] = None
    res["papel"] = None
    if guardar or (antes is None and not ya_hoy):
        db.guardar_quant_historial(email, hoy, {
            "pesos": res["pesos_ejecucion"], "perfil": cfg.get("perfil"), "exposicion": res["exposicion"],
            "modelo": nuevo, "antes": antes, "ordenes": ops,
            "creado": dt.datetime.now(dt.timezone.utc).isoformat()})
    return res


def _n(x, d=1):
    return "–" if x is None else f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fecha(f: str) -> str:
    return "/".join(reversed(f.split("-")))


_CARTERAS = {"conservador": "Conservadora", "moderado": "Moderada", "agresivo": "Agresiva", "muy_agresivo": "Muy agresiva"}


def _cartera(res: dict) -> str:
    p = res.get("perfil") or {}
    return _CARTERAS.get(p.get("id"), p.get("nombre", ""))


def _linea_orden(o: dict) -> str:
    u = f"{o['unidades']} u. · " if o.get("unidades") else ""
    if o["accion"] == "vender":
        que = "VENDE TODO" if o.get("salir") else "VENDE"
        return f"🔴 {que} {o['ticker']}: {u}US$ {_n(o['monto_usd'], 0)} ({_n(o['peso_antes'])}% → {_n(o['peso_despues'])}%)"
    return f"🟢 COMPRA {o['ticker']}{' (nuevo)' if o.get('nuevo') else ''}: {u}US$ {_n(o['monto_usd'], 0)} ({_n(o['peso_antes'])}% → {_n(o['peso_despues'])}%)"


def texto_whatsapp(res: dict, url: str) -> str:
    p = _cartera(res)
    m = res["modelo"]
    r = m["resumen"]
    lineas = [f"📊 *Cartera modelo {p}* del analista quant — {_fecha(res['fecha_señal'])}"]
    if m["nueva"]:
        lineas.append(f"🆕 Cartera armada desde cero con US$ {_n(r['capital'], 0)} ficticios:")
    else:
        lineas.append(f"Desde el {_fecha(r['inicio'])}: *{_n(r['retorno'])}%* (US$ {_n(r['valor'], 0)}) contra "
                      f"{_n(r['sp500'])}% del S&P 500.")
        du = m.get("desde_ultima")
        if du:
            lineas.append(f"Desde la revisión anterior ({_fecha(du['fecha'])}): {_n(du['cartera'])}% vs S&P {_n(du['sp500'])}%.")
    ops = m["ordenes"]
    if not ops:
        lineas.append("✅ Esta vez la cartera modelo no opera: sigue alineada con las estrategias." if m.get("opera", True)
                      else "⏸️ Sin órdenes: las estrategias operan una vez por mes, con el mes cerrado. Esta revisión solo informa cómo va.")
    for o in sorted(ops, key=lambda o: o["accion"] != "vender")[:15]:
        lineas.append(_linea_orden(o))
    comp = [c for c in m["composicion"] if c["ticker"] != "LIQUIDEZ"][:10]
    if comp:
        lineas.append("Queda: " + ", ".join(f"{c['ticker']} {_n(c['peso'], 0)}%" for c in comp))
    liq = next((c for c in m["composicion"] if c["ticker"] == "LIQUIDEZ"), None)
    if liq:
        lineas.append(f"💵 Liquidez: {_n(liq['peso'], 0)}% · vol. estimada {_n(res['vol_estimada'])}%")
    lineas.append("Solo compras (nunca en corto). Información general basada en papers, igual para todos los que siguen esta "
                  "cartera: no es asesoramiento de inversión. " + url)
    return "\n".join(lineas)


def html_mail(res: dict, url: str) -> tuple[str, str]:
    p = res["perfil"]
    m = res["modelo"]
    r = m["resumen"]
    ops = sorted(m["ordenes"], key=lambda o: o["accion"] != "vender")
    asunto = (f"Cartera modelo {_cartera(res)}: " + (f"{len(ops)} cambios" if ops else "sin cambios")
              + f" — cartera {'+' if r['retorno'] >= 0 else ''}{_n(r['retorno'])}% — {_fecha(res['fecha_señal'])}")
    filas = ""
    for o in ops:
        col = "#dc2626" if o["accion"] == "vender" else "#16a34a"
        acc = ("VENDE TODO" if o.get("salir") else "VENDE") if o["accion"] == "vender" else ("COMPRA (nuevo)" if o.get("nuevo") else "COMPRA")
        filas += (f"<tr><td style='padding:6px 10px;color:{col};font-weight:700'>{acc}</td>"
                  f"<td style='padding:6px 10px'><b>{o['ticker']}</b></td>"
                  f"<td style='padding:6px 10px;text-align:right'>{o.get('unidades') or '–'}</td>"
                  f"<td style='padding:6px 10px;text-align:right'>US$ {_n(o['monto_usd'], 0)}</td>"
                  f"<td style='padding:6px 10px;text-align:right'>{_n(o['peso_antes'])}% → <b>{_n(o['peso_despues'])}%</b></td></tr>")
    tabla = ("<table style='border-collapse:collapse;font-size:14px'><tr style='background:#f3f4f6'><th>Acción</th>"
             "<th>Activo</th><th>Unidades aprox.</th><th>Monto</th><th>Peso antes → después</th></tr>" + filas + "</table>"
             if ops else ("<p>✅ Esta vez la cartera modelo no opera: sigue alineada con las estrategias.</p>" if m.get("opera", True)
                          else "<p>⏸️ Sin órdenes: las estrategias operan una vez por mes, con el mes cerrado (igual que en el backtest). Esta revisión solo informa cómo va la cartera.</p>"))
    comp = "".join(f"<tr><td style='padding:4px 10px'><b>{c['ticker']}</b></td><td style='padding:4px 10px;text-align:right'>{_n(c['peso'])}%</td>"
                   f"<td style='padding:4px 10px;text-align:right'>US$ {_n(c['valor_usd'], 0)}</td></tr>" for c in m["composicion"])
    du = m.get("desde_ultima")
    evo = (f"<p>🆕 <b>Cartera nueva</b>: el analista la armó desde cero con <b>US$ {_n(r['capital'], 0)} ficticios</b>, "
           f"eligiendo entre todo el mercado. A partir de ahora la sigue y te avisa cada vez que cambie.</p>" if m["nueva"] else
           f"<p>📈 <b>Desde el {_fecha(r['inicio'])}</b>: US$ {_n(r['capital'], 0)} → <b>US$ {_n(r['valor'], 0)}</b> "
           f"(<b>{_n(r['retorno'])}%</b>) contra <b>{_n(r['sp500'])}%</b> del S&amp;P 500, ya descontadas las comisiones "
           f"(US$ {_n(r['costos_usd'], 0)}).</p>"
           + (f"<p>Desde la revisión anterior ({_fecha(du['fecha'])}): {_n(du['cartera'])}% contra {_n(du['sp500'])}% del S&amp;P 500.</p>" if du else ""))
    html = f"""<div style="font-family:Arial,sans-serif;max-width:720px;color:#111">
<h2 style="margin:0 0 6px">📊 Cartera modelo {_cartera(res)} del analista quant</h2>
<p style="color:#555;margin:0 0 14px">Datos hasta el {_fecha(res['fecha_señal'])}. Cartera modelo armada con los papers sobre todo el mercado, igual para todos los que la siguen: no mira tu portafolio ni tu situación.</p>
{evo}
<h3>Cambios de la cartera modelo</h3>{tabla}
<p style="color:#555;font-size:13px">La cartera modelo vende primero y compra con lo que entra. Las ventas son siempre de lo que la cartera ya tiene: nunca en corto.
Las unidades salen del último precio en pesos y del dólar CCL{f" (${_n(m['ccl'], 0)})" if m.get('ccl') else ""} para el capital ficticio de la cartera modelo.</p>
<h3>Cómo queda la cartera</h3>
<table style="border-collapse:collapse;font-size:13px"><tr style="background:#f3f4f6"><th>Activo</th><th>Peso</th><th>Valor</th></tr>{comp}</table>
<p>Volatilidad estimada: {_n(res['vol_estimada'])}% anual (objetivo de esta cartera modelo: {_n(p['vol_obj'] * 100, 0)}%).</p>
<p style="color:#6b7280;font-size:12px">Información de carácter general basada en papers académicos, igual para todos los que siguen esta cartera modelo. No tiene en cuenta tu situación personal ni constituye asesoramiento de inversión. Rendimientos pasados o simulados no garantizan rendimientos futuros. No se ejecuta ninguna operación por vos.</p>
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
        from . import whatsapp
        # 1º la API oficial (número vinculado desde la página); si no, CallMeBot para quien ya lo tenía configurado.
        r_wa = whatsapp.aviso_quant(email, res, url, texto_whatsapp(res, url)) if whatsapp.vinculado(email) else None
        if r_wa:
            det.append(("✅ " if r_wa[0] else "⚠️ ") + r_wa[1])
        elif whatsapp.vinculado(email):
            det.append("WhatsApp: el aviso del analista quant está desactivado en tus preferencias.")
        elif cfg.get("tel") and cfg.get("clave_wa"):
            ok, d = enviar_whatsapp(cfg["tel"], cfg["clave_wa"], texto_whatsapp(res, url))
            det.append(("✅ " if ok else "⚠️ ") + d)
        else:
            det.append("⚠️ Conectá tu WhatsApp desde la página (Mis estrategias → WhatsApp) para recibir los avisos.")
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
        if not forzar_email and not suscripciones.alcanza(email, "quantpro"):
            continue          # con los planes activos, el envío programado del analista quant es de Quant Pro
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
