"""Mail HTML completo con el análisis: decisión, gráficos, indicadores, macro,
informes de los analistas, debate, noticias y fundamentos.

Los gráficos van como imágenes de QuickChart (https://quickchart.io): el gráfico
se dibuja a partir de la URL, así que funciona en Gmail sin adjuntos.
"""
from __future__ import annotations

import html
import json
import urllib.parse

from .agentes.decision import TITULO_CONTEXTO, texto_niveles, texto_prob, titulo

try:
    import markdown as _md
except ImportError:  # pragma: no cover
    _md = None

COLORES = {"COMPRAR": "#16a34a", "LARGO": "#16a34a", "VENDER": "#dc2626", "CORTO": "#dc2626",
           "MANTENER": "#d97706", "NEUTRAL": "#d97706"}


def _md2html(t: str) -> str:
    if not t:
        return ""
    if _md:
        return _md.markdown(t, extensions=["tables"])
    return "<p>" + html.escape(t).replace("\n", "<br>") + "</p>"


def _num(x, nd=2, suf=""):
    if x is None:
        return "–"
    s = f"{x:,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return s + suf


def _signo(x, nd=2, suf="%"):
    if x is None:
        return "–"
    color = "#16a34a" if x > 0 else "#dc2626" if x < 0 else "#6b7280"
    return f'<span style="color:{color};font-weight:600">{"+" if x > 0 else ""}{_num(x, nd)}{suf}</span>'


def _redondeo(v):
    if v is None:
        return None
    a = abs(v)
    return round(v) if a >= 1000 else round(v, 1) if a >= 100 else round(v, 2) if a >= 1 else round(v, 4)


def _muestreo(fechas, *series, n=60):
    paso = max(1, len(fechas) // n)
    idx = list(range(len(fechas) - 1, -1, -paso))[::-1]
    lab = [fechas[i][8:10] + "/" + fechas[i][5:7] for i in idx]
    return lab, [[_redondeo(s[i]) for i in idx] for s in series]


def _qc(config: dict, w=640, h=260) -> str:
    c = json.dumps(config, separators=(",", ":"))
    return f"https://quickchart.io/chart?w={w}&h={h}&bkg=white&devicePixelRatio=2&c={urllib.parse.quote(c)}"


def _grafico_linea(fechas, series, titulo, w=640, h=260, ymin=None, ymax=None):
    labels, vals = _muestreo(fechas, *[s["data"] for s in series])
    ds = []
    for s, v in zip(series, vals):
        ds.append({"label": s["label"], "data": v, "fill": s.get("fill", False), "borderColor": s["color"],
                   "backgroundColor": s.get("bg", s["color"]), "pointRadius": 0,
                   "borderWidth": s.get("ancho", 2), "borderDash": s.get("dash", [])})
    escalas = {"xAxes": [{"ticks": {"maxTicksLimit": 8, "fontSize": 10}}],
               "yAxes": [{"ticks": {"fontSize": 10, **({"min": ymin} if ymin is not None else {}),
                                    **({"max": ymax} if ymax is not None else {})}}]}
    cfg = {"type": "line", "data": {"labels": labels, "datasets": ds},
           "options": {"title": {"display": True, "text": titulo, "fontSize": 13},
                       "legend": {"labels": {"boxWidth": 10, "fontSize": 10}}, "scales": escalas}}
    return f'<img src="{_qc(cfg, w, h)}" width="100%" style="max-width:{w}px;display:block;margin:8px 0" alt="{html.escape(titulo)}">'


def _tabla(filas, encabezado=None):
    th = ""
    if encabezado:
        th = "<tr>" + "".join(f'<th style="text-align:left;padding:6px 8px;background:#f3f4f6;font-size:12px">{h}</th>'
                              for h in encabezado) + "</tr>"
    tr = "".join("<tr>" + "".join(f'<td style="padding:6px 8px;border-bottom:1px solid #eee;font-size:13px">{c}</td>'
                                  for c in f) + "</tr>" for f in filas)
    return f'<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%">{th}{tr}</table>'


def _seccion(titulo, contenido):
    return (f'<div style="margin:22px 0"><h2 style="font-size:17px;color:#111827;border-left:4px solid #6366f1;'
            f'padding-left:10px;margin:0 0 10px">{titulo}</h2>{contenido}</div>')


def _noticias(lst):
    if not lst:
        return "<p style='color:#6b7280'>Sin noticias.</p>"
    return "".join(
        f'<p style="margin:6px 0;font-size:13px"><span style="color:#6b7280">{n["fecha"]} · {html.escape(n["fuente"] or "")}</span><br>'
        f'<a href="{html.escape(n["link"])}" style="color:#4f46e5;text-decoration:none">{html.escape(n["titulo"])}</a></p>'
        for n in lst)


def _evaluacion(d: dict) -> list:
    """Puntaje, por qué, rango y niveles del plazo elegido, y el cartel en los demás."""
    p, e, m = d["plazos"][d["plazo"]], html.escape, html.escape(d["moneda"])
    f = d.get("factor_pesos")
    gris = "font-size:12px;color:#6b7280"
    r = p["rango"]
    inter = d.get("ambito") == "internacional"      # un activo de afuera: todo en su moneda; lo de BYMA, en su propia sección
    nivel = lambda x, pesos=False: f"{m} {_num(x)}" + (f" <span style='{gris}'>(aprox. $ {_num(x * f, 0)} en BYMA)</span>" if f and (pesos or not inter) else "")  # noqa: E731
    base, sig = (1000, m) if inter else (100000, "$")
    s = p.get("simple") or {"texto": p["resumen"], "favor": [], "contra": []}
    lado = lambda t, xs, c: (f'<td valign="top" width="50%" style="padding:12px;background:{c};border-radius:12px;font-size:14px"><b>{t}</b>'  # noqa: E731
                             + ("".join(f'<p style="margin:9px 0 0"><b>{e(x["que"])}</b><br><span style="font-size:13px;color:#4b5563">{e(x["porque"])}</span></p>' for x in xs) or '<p style="margin:7px 0 0;color:#6b7280">Nada fuerte por ahora.</p>') + "</td>")
    es = p.get("escenarios")
    if es:          # bonos y letras: cuánta plata queda en cada caso, sin rango estadístico
        plata = lambda x: f"{e(es['moneda'])} {_num(x, 0)}"  # noqa: E731
        quedaria = (f'<p style="font-size:14px;margin:12px 0">Riesgo <b>{d["riesgo"]["nivel"].lower()}</b>. Si ponés {plata(es["base"])} ({e(p["nombre"].lower())}):</p>'
                    + _tabla([[e(c["que"]), f"<b>{plata(c['valor'])}</b>"] for c in es["casos"]] + [[e(es["malo"]), "<b style='color:#dc2626'>podés perder gran parte</b>"]])
                    + f'<p style="{gris};margin:6px 0">{e(es["nota"])}</p>')
    else:
        quedaria = (f'<p style="font-size:14px;margin:12px 0">Riesgo <b>{d["riesgo"]["nivel"].lower()}</b>. {r["acierto"]}, {sig} {_num(base, 0)} terminarían entre '
                    f'<b>{sig} {_num(base * (1 + r["bajo_pct"] / 100), 0)}</b> y <b>{sig} {_num(base * (1 + r["alto_pct"] / 100), 0)}</b> en {p["nombre"]}'
                    + (", si el dólar no cambia" if f and not inter else "") + ". También puede ser peor.</p>")
    out = [f'<p style="{gris};margin:8px 0">Es una evaluación de la página, no una predicción ni un consejo.</p>',
           (f'<div style="background:#f3f4f6;padding:12px 14px;border-radius:12px;font-size:14px"><b style="font-size:16px">📏 {e(d["historia"]["titulo"])}</b>'
            f'<br>{e(d["historia"]["texto"])}<br><span style="{gris}">{e(d["historia"]["ojo"])}</span></div>') if d.get("historia") else "",
           (f'<div style="background:#ecfdf5;padding:12px 14px;border-radius:12px;font-size:14px;margin-top:10px"><b style="font-size:16px">💸 {e(d["dividendos"]["titulo"])}</b>'
            f'<br>{e(d["dividendos"]["texto"])}<br><span style="{gris}">{e(d["dividendos"]["ojo"])}</span></div>') if d.get("dividendos") else "",
           f'<p style="font-size:17px;line-height:1.6;margin:14px 0">{e(s["texto"])}</p>',
           f'<table width="100%" cellspacing="6"><tr>{lado("👍 A favor", s["favor"], "#f0fdf4")}{lado("👎 En contra", s["contra"], "#fff1f2")}</tr></table>',
           quedaria,
           '<h2 style="font-size:18px;margin:26px 0 8px;border-top:1px solid #e5e7eb;padding-top:18px">Si querés profundizar</h2>',
           f'<div style="background:#f9fafb;padding:14px;border-radius:12px"><b style="font-size:18px">Puntaje: {p["puntaje"]} de 100</b>'
           f'<p style="font-size:14px;margin:8px 0 0">{e(d["resumen"])}</p>'
           + (f'<p style="font-size:13px;color:#92400e;margin:8px 0 0">{e(p["aviso"])}</p>' if p["aviso"] else "")
           + (f'<p style="font-size:13px;color:#92400e;margin:8px 0 0">📅 {e(p["evento"])}</p>' if p.get("evento") else "")
           + (f'<p style="{gris};margin:8px 0 0">{e(d["nota"])}</p>' if d.get("nota") else "") + "</div>"]
    por = "".join(
        f'<h3 style="font-size:15px;margin:16px 0 4px">{x["nombre"]}: {x["puntos"]} de 100 <span style="{gris}">pesa {x["peso"]:.0f}%</span></h3>'
        + (f'<p style="font-size:13px;margin:4px 0">{e(d["porque"][x["id"]])}</p>' if d["porque"].get(x["id"]) else "")
        + _tabla([[f"{e(y['nombre'])}<br><b>{e(y['valor'])}</b>", f"<b>{y['lectura']}</b>. {e(y['porque'])}"] for y in x["datos"]]) for x in p["partes"])
    out.append(_seccion(f"Por qué {p['decision']}{' a ' if p['plazo'] != 'venc' else ': '}{p['nombre'].lower()}", por))
    b = d.get("bono")
    if b:
        out.append(_seccion("TIR contra otros bonos", _tabla([[f"<b>{x['ticker']}</b>" + (" (dual)" if x.get("dual") else ""), *([e(x["ley"])] if x["ley"] else []), f"{x['vence'][8:]}/{x['vence'][5:7]}/{x['vence'][:4]}", f"<b>{'+' if b['tipo'] == 'cer' and x['tir'] > 0 else ''}{_num(x['tir'] + 1e-9, 1)}%</b>", f"{'hasta ' if x.get('aprox') else ''}{_num(x['anos'], 1)} años"] for x in b["comparar"][:6]],
                                                              ["Bono", *(["Ley"] if b["ley"] else []), "Vence", "TIR", "Recuperás la plata en"])))
    filas = [[f"Dónde suele terminar ({r['acierto'].lower()})", f"de {nivel(r['bajo'])} a {nivel(r['alto'])}<br>{_signo(r['bajo_pct'])} a {_signo(r['alto_pct'])}"]]
    if p.get("stop"):
        filas += [["Entrada", nivel(p["entrada"], True)], ["Stop", f"{nivel(p['stop'], True)} · -{_num(p['stop_pct'], 1)}%"], ["Objetivo", f"{nivel(p['objetivo'], True)} · +{_num(p['objetivo_pct'], 1)}%"],
                  ["Relación", f"Si llega al objetivo se gana {_num(p['ratio'], 1)} por cada 1 que se arriesga, ya con comisiones"]]
    filas += [[f"Pasaría a {c}", f"cerca de {nivel(v)}, si todo lo demás sigue igual"] for c, v in p["cambia"].items()]
    if not b:
        out.append(_seccion("Precios", _tabla(filas)))
    out.append(_seccion("En otros plazos", _tabla([[x["nombre"], f"<b style='color:{COLORES[x['decision']]}'>{x['decision']}</b>", f"{x['puntaje']} de 100"] for x in d["plazos"].values()])))
    if p.get("si_pasa"):
        out.append(_seccion(f"Qué lo haría cambiar (hoy: {p['puntaje']} puntos)", _tabla([[e(c["que"]), f"{c['puntaje']} puntos", f"<b style='color:{COLORES[c['decision']]}'>{c['decision']}</b>"] for c in p["si_pasa"]])))
    if d.get("mirar"):
        out.append(_seccion("Qué mirar", "<ul style='font-size:14px'>" + "".join(f"<li>{e(x)}</li>" for x in d["mirar"]) + "</ul>"))
    return out


def _operar(o: dict) -> str:
    """Los datos para mandar la orden en BYMA. No entran en el cartel."""
    e, nd = html.escape, "sin dato hoy"
    L, u = o.get("liquidez"), o.get("puntas") or {}
    pesos = lambda x: f"$ {_num(x)}" if x else nd  # noqa: E731
    return ("<p style='font-size:13px;color:#6b7280'>Es para mandar la orden. No cambia el cartel ni el puntaje.</p>" + _tabla([
        [f"Precio de {e(o['ticker'])} en BYMA", pesos(o.get("precio"))], ["Ratio", f"{o['ratio']:g} a 1" if o.get("ratio") else nd],
        ["Precio justo según el dólar CCL", pesos(o.get("valor_teorico"))], ["Diferencia contra ese precio", _signo(o["prima_pct"]) if o.get("prima_pct") is not None else nd],
        ["CCL implícito", pesos(o.get("ccl_implicito"))], ["Cuánto se opera por día", f"$ {_num(L['pesos_por_dia'] / 1e6, 0)} millones. {e(L['texto'])}" if L else nd],
        ["Diferencia entre compra y venta", f"{_num(u['spread_pct'])}%" if u.get("spread_pct") is not None else e(u.get("texto") or nd)],
        ["Costo de comprar y vender", f"{_num(o['costo_pct'])}%"]]) + f"<p style='font-size:13px'>{e(o['texto'])}</p>")


def _riesgo(d: dict) -> str:
    r, e = d["riesgo"], html.escape
    return (f"<p style='font-size:15px'><b>Riesgo {r['nivel']}</b></p>" + (f"<p style='font-size:13px'>{e(d['porque']['riesgo'])}</p>" if d["porque"].get("riesgo") else "")
            + _tabla([[f"{e(x['nombre'])}<br><b>{e(x['valor'])}</b>", e(x["porque"])] for x in r["datos"]])
            + "<p style='font-size:12px;color:#6b7280'>El riesgo no suma ni resta puntos: dice cuánto se puede perder, no si conviene.</p>")


def armar(res: dict, url_reporte: str | None = None) -> tuple[str, str]:
    """Devuelve (asunto, html)."""
    d = res["decision"]
    p = res.get("paquete") or {}
    inst = p.get("instrumento", {"ticker": res["ticker"], "tipo": res["tipo"], "nombre": res["ticker"]})
    r = p.get("resumen") or {}
    color = COLORES.get(d["decision"], "#6b7280")
    from .instrumentos import NOMBRE_MONEDA, SIMBOLOS
    mon = inst.get("moneda") or "ARS"
    sim = SIMBOLOS.get(mon, mon)
    asunto = f"{res['ticker']}: {titulo(d)} — TradingAgents-AR {res['fecha']}"

    inter = d.get("ambito") == "internacional"
    sen = p.get("senales") or {}            # el activo original: Nueva York, bitcoin o el ADR
    de_que = f" de {sen['nombre']}" if sen else ""
    linea_precio = f"Último: <b>{sim} {_num(r.get('ultimo'))}</b> &nbsp; {_signo(r.get('var_1d'))} en el día"
    if sen:
        so = sen["resumen"]
        linea_precio = (f"{html.escape(sen['nombre'])}: <b>US$ {_num(so.get('ultimo'))}</b> &nbsp; {_signo(so.get('var_1d'))} en el día"
                        + (f"<br><span style='font-size:13px;opacity:.8'>En BYMA: $ {_num(r.get('ultimo'))}</span>" if r.get("ultimo") and not inter else ""))

    # ---- cabecera y decisión
    partes = [f'''
<div style="background:linear-gradient(135deg,#111827,#312e81);color:#fff;padding:22px;border-radius:14px">
  <div style="font-size:12px;opacity:.75">TradingAgents-AR · {res['fecha']} · {inst.get('tipo','').upper()}</div>
  <div style="font-size:26px;font-weight:700;margin:4px 0">{html.escape(inst.get('ticker',''))}
    <span style="font-size:15px;font-weight:400;opacity:.8">{html.escape(str(inst.get('nombre','')))}</span></div>
  <div style="font-size:15px;opacity:.9">{linea_precio}</div>
  <div style="margin-top:14px;display:inline-block;background:{color};padding:10px 18px;border-radius:999px;font-size:20px;font-weight:800;letter-spacing:.5px">{titulo(d)}</div>
</div>''']
    if d.get("plazos"):
        partes += _evaluacion(d)
    st, ob = texto_niveles(d)
    sd, ep = ("US$" if d.get("original") else sim), d.get("en_pesos") or {}

    def nivel(k):
        return f"{sd} {_num(d[k])}" + (f" · aprox. $ {_num(ep[k], 0)} en BYMA" if ep.get(k) else "")
    if d.get("niveles") and d.get("stop"):
        st, ob = f"{nivel('stop')} ({st})", (f"{nivel('objetivo')} ({ob})" if d.get("objetivo") else "—")
    lp, cp = d.get("largo_plazo") or {}, d.get("corto_plazo") or {}
    filas = []
    if cp.get("razon"):
        filas.append(["Corto plazo (semanas)", f"<b>{titulo(d)}</b>. {html.escape(cp['razon'])}"])
    if d.get("escenarios"):
        filas.append(["Probabilidades en un mes", texto_prob(d)])
    if d.get("espera"):
        filas.append(["Precio que haría cerrar la compra", nivel("espera")])
    if lp.get("decision"):
        filas.append(["Largo plazo (años)", f"<b>{lp['decision']}</b>. {html.escape(lp.get('razon') or '')}"])
    if d.get("entrada"):
        filas.append(["Precio de entrada", nivel("entrada")])
    if not d.get("plazos"):
        partes.append('<div style="margin-top:14px"></div>' + _tabla(filas + [
            ["Exposición sugerida", f"<b>{d['exposicion']:.0%}</b> del capital"],
            ["Stop loss", st], ["Objetivo", ob],
            ["Horizonte", f"{d['horizonte_dias']} días"], ["Confianza", "No calibrada"],
        ]))
    if d.get("contexto"):
        col = {"a favor": "#16a34a", "en contra": "#dc2626"}
        partes.append(_seccion("El contexto", _tabla([[
            f"<b>{TITULO_CONTEXTO[k]}</b><br><span style='color:{col.get(v['efecto'], '#6b7280')}'>{v['efecto']}</span>",
            html.escape(v["texto"])] for k, v in d["contexto"].items()])))
    if not d.get("plazos"):
        partes.append(f'<p style="font-size:14px;background:#f9fafb;padding:12px;border-radius:10px">{html.escape(d["resumen"])}</p>')
    for c in d.get("controles") or []:
        partes.append(f'<p style="font-size:12px;color:#92400e">⚙️ Control automático: {html.escape(c)}</p>')
    if res.get("modelos"):
        grupos = {}
        for m in res["modelos"]:
            grupos.setdefault(m["nombre"], []).append(m["modelo"])
        ia = " · ".join(f"{html.escape(k)} ({html.escape(' + '.join(v))})" for k, v in grupos.items())
        partes.append(f'<p style="font-size:12px;color:#6b7280">🤖 Analizado con {ia}</p>')
    if url_reporte:
        partes.append(f'<p style="text-align:center;margin:18px 0"><a href="{url_reporte}" style="background:#4f46e5;color:#fff;'
                      f'padding:12px 22px;border-radius:10px;text-decoration:none;font-weight:600">Ver el informe interactivo</a></p>')

    # ---- gráficos
    pr = p.get("precio")
    if pr:
        g = ""
        if sen:
            ps = sen["precio"]
            g = _grafico_linea(ps["fechas"], [
                {"label": "Cierre", "data": ps["close"], "color": "#4f46e5", "ancho": 2},
                {"label": "SMA 50", "data": ps["sma50"], "color": "#f59e0b", "ancho": 1.5},
                {"label": "SMA 200", "data": ps["sma200"], "color": "#ef4444", "ancho": 1.5},
            ], f"{sen['nombre']} (dólares)")
        if not (sen and inter):
            g += _grafico_linea(pr["fechas"], [
            {"label": "Cierre", "data": pr["close"], "color": "#4f46e5", "ancho": 2},
            {"label": "SMA 50", "data": pr["sma50"], "color": "#f59e0b", "ancho": 1.5},
            {"label": "SMA 200", "data": pr["sma200"], "color": "#ef4444", "ancho": 1.5},
        ], f"{inst.get('ticker')} en pesos (BYMA)" if mon == "ARS" else f"{inst.get('ticker')} en {NOMBRE_MONEDA.get(mon, mon)}")
        po = sen.get("precio") or pr
        g += _grafico_linea(po["fechas"], [{"label": "RSI 14", "data": po["rsi"], "color": "#8b5cf6"}],
                            f"RSI 14{de_que} (sobrecompra > 70, sobreventa < 30)", h=170, ymin=0, ymax=100)
        g += _grafico_linea(po["fechas"], [{"label": "MACD", "data": po["macd"], "color": "#0ea5e9"},
                                           {"label": "Señal", "data": po["macd_senal"], "color": "#f97316"}],
                            f"MACD{de_que}", h=170)
        partes.append(_seccion("Gráficos", g))
    a = p.get("arbitraje")
    if d.get("operar"):
        partes.append(_seccion("Operar desde Argentina", _operar(d["operar"])))
    if a and not inter:
        s = a["serie"]
        g = _grafico_linea(s["fechas"], [{"label": "Precio en USD CCL", "data": s["usd_ccl"], "color": "#16a34a"}],
                           "Precio en dólares CCL", h=200)
        g += _grafico_linea(s["fechas"], [{"label": "Prima / descuento %", "data": s["prima"], "color": "#db2777",
                                           "fill": True, "bg": "rgba(219,39,119,0.12)"}],
                            "Prima (+) / descuento (–) vs subyacente", h=170)
        aviso = ("<p style='color:#b45309;font-size:13px'>⚠️ El ratio cargado no coincide con el implícito: "
                 "puede haber habido un split. Verificá en BYMA.</p>") if a.get("ratio_dudoso") else ""
        partes.append(_seccion("Dólares y arbitraje", _tabla([
            ["CCL de mercado", f"$ {_num(a['ccl_mercado'])}"], ["CCL implícito", f"$ {_num(a['ccl_implicito'])}"],
            ["Prima / descuento", _signo(a["prima"])], ["Precio en USD CCL", f"US$ {_num(a['precio_usd'], 4)}"],
            ["Retorno 20d en USD CCL", _signo(a["ret_usd_20d"])], ["Retorno 20d del subyacente", _signo(a["ret_ext_20d"])],
            ["Ratio", f"{a['ratio']}:1 (implícito {_num(a['ratio_implicito'], 1)})"],
        ]) + aviso + g))

    # ---- indicadores
    rs = sen.get("resumen") or r
    if rs and rs.get("rsi") is not None:       # un bono sin serie de precios no los tiene
        partes.append(_seccion("Indicadores técnicos" + html.escape(de_que) + (" (en dólares)" if sen else ""), _tabla([
            ["Retorno 20 ruedas", _signo(rs.get("ret_20d"))], ["Retorno 60 ruedas", _signo(rs.get("ret_60d"))],
            ["RSI 14", _num(rs.get("rsi"), 1)], ["MFI 14", _num(rs.get("mfi"), 1)],
            ["Volumen contra su promedio de 20 ruedas", _num(rs.get("vol_rel"), 2, "x")],
            ["MACD histograma", _num(rs.get("macd_hist"), 3)], ["SMA 50 / SMA 200", f"{_num(rs.get('sma50'))} / {_num(rs.get('sma200'))}"],
            ["Volatilidad del último mes (anualizada)", _num(rs.get("volat"), 1, "%")], ["Máx / mín 52 semanas", f"{_num(rs.get('max_52s'))} / {_num(rs.get('min_52s'))}"],
        ])))

    # ---- decisión razonada
    if d.get("plazos"):
        partes.append(_seccion("Riesgo", _riesgo(d)))
        partes.append(_seccion("El debate en limpio", _md2html(res.get("plan", ""))))
    else:
        partes.append(_seccion("Plan de inversión (facilitador)", _md2html(res.get("plan", ""))))
        partes.append(_seccion("Propuesta del trader", _md2html(res.get("propuesta_trader", ""))))
    nombres = {"tecnico": "Analista técnico", "fundamentos": "Analista de fundamentos",
               "noticias": "Analista de noticias", "macro": "Analista de contexto mundial" if inter else "Analista macro argentino"}
    inf = "".join(f'<h3 style="font-size:15px;color:#4f46e5;margin:14px 0 4px">{nombres.get(k, k)}</h3>{_md2html(v)}'
                  for k, v in res.get("informes", {}).items())
    partes.append(_seccion("Informes de los analistas", inf))
    deb = "".join(
        f'<div style="margin:8px 0;padding:10px 12px;border-radius:10px;background:{"#ecfdf5" if m["quien"]=="alcista" else "#fef2f2"};'
        f'border-left:4px solid {"#16a34a" if m["quien"]=="alcista" else "#dc2626"}"><b style="font-size:12px">'
        f'{"🐂 Alcista" if m["quien"]=="alcista" else "🐻 Bajista"} · ronda {m["ronda"]}</b>{_md2html(m["texto"])}</div>'
        for m in res.get("debate", []))
    partes.append(_seccion("Debate alcista vs bajista", deb))
    rk = "".join(f'<div style="margin:8px 0;padding:10px 12px;border-radius:10px;background:#f9fafb">'
                 f'<b style="font-size:12px;text-transform:capitalize">{m["quien"]}</b>{_md2html(m["texto"])}</div>'
                 for m in res.get("debate_riesgo_lista", []))
    partes.append(_seccion("Debate de riesgo", rk))

    # ---- macro
    m = {} if inter else p.get("macro") or {}
    if inter and p.get("mundo"):
        partes.append(_seccion("El mundo", _tabla([[html.escape(x["nombre"]), _num(x["valor"]), _signo(x["var_20"]) if x["modo"] == "pct" else f"era {_num(x['antes'])}"] for x in p["mundo"]],
                                                  ["Variable", "Hoy", "20 ruedas"])))
    if m.get("dolares"):
        filas = [[v["nombre"], f"$ {_num(v['valor'])}", _signo(v.get("var_30d"))] for v in m["dolares"].values()]
        if m.get("brecha") is not None:
            filas.append(["Brecha CCL / oficial", _signo(m["brecha"]), ""])
        if m.get("riesgo_pais"):
            filas.append(["Riesgo país", f"{_num(m['riesgo_pais']['valor'], 0)} pb",
                          f"hace 30d: {_num(m['riesgo_pais'].get('hace_30d'), 0)}"])
        if m.get("inflacion"):
            u = m["inflacion"][-1]
            filas.append([f"Inflación {u['mes']}", f"{_num(u['valor'], 1)}%", ""])
        partes.append(_seccion("Macro argentina", _tabla(filas, ["Variable", "Valor", "Var. 30 días"])))

    # ---- fundamentos
    f = p.get("fundamentos")
    if f:
        cont = f"<p style='font-size:13px'><b>{html.escape(str(f.get('empresa','')))}</b> · {f.get('sector') or ''} · {f.get('industria') or ''}</p>"
        if f.get("descripcion"):
            cont += f"<p style='font-size:12px;color:#4b5563'>{html.escape(f['descripcion'])}…</p>"
        if f.get("multiplos"):
            cont += _tabla([[x["nombre"], html.escape(x["texto"]) if x.get("texto") else _num(x["valor"])] for x in f["multiplos"]])
        if f.get("balances"):
            b = f["balances"]
            cont += "<p style='font-size:12px;color:#6b7280;margin-top:10px'>Balances trimestrales (millones, moneda del emisor)</p>"
            cont += _tabla([[k] + [_num(v, 0) for v in vals] for k, vals in b["filas"].items()], [""] + b["periodos"])
        partes.append(_seccion("Fundamentos", cont))

    # ---- noticias
    n = p.get("noticias") or {}
    partes.append(_seccion(f"Noticias de {html.escape(str(inst.get('nombre','')))}", _noticias(n.get("activo"))))
    if not inter:
        partes.append(_seccion("Mercado argentino", _noticias(n.get("local"))))
    partes.append(_seccion("Contexto global", _noticias(n.get("global"))))
    fu = d.get("fuentes") or []
    if fu:
        partes.append(_seccion("De dónde salen los datos", "<ul style='font-size:13px'>" + "".join(
            f"<li>{html.escape(x['dato'])}: {html.escape(x['fuente'])}, {html.escape(x['fecha'])}</li>" for x in fu) + "</ul>"))

    cuerpo = (
        '<html><body style="margin:0;background:#f3f4f6;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1f2937">'
        '<div style="max-width:680px;margin:0 auto;padding:18px;background:#ffffff">'
        + "".join(partes) +
        '<hr style="border:none;border-top:1px solid #e5e7eb;margin:24px 0">'
        '<p style="font-size:11px;color:#9ca3af">Análisis generado por un sistema experimental de agentes de IA '
        '(adaptación de TradingAgents, arXiv:2412.20138). No es asesoramiento financiero. Los datos pueden tener '
        'errores o demoras.</p></div></body></html>'
    )
    return asunto, cuerpo
