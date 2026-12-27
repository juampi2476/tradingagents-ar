"""Un activo de afuera se analiza como tal, se lo compre donde se lo compre. Todo con IA simulada y sin red.

La prueba central es la invariancia: con los mismos datos internacionales, cambiar el CCL, la inflación argentina o el riesgo país no puede
cambiar ni una letra de lo que leen los agentes, ni el puntaje, ni el cartel."""
import json
import unittest
import zlib
from contextlib import ExitStack
from unittest.mock import patch

import numpy as np
import pandas as pd

from tests import test_renta_fija as TRF
from tradingagents_ar import instrumentos as I, mercado_ar, operar, reporte_mail, seguimiento
from tradingagents_ar.agentes import evaluacion as EV, grafo, prompts, puntaje as S
from tradingagents_ar.datos import ambito, contexto, fundamentales, macro, mercado, noticias, paquete

FECHA = "2026-12-21"
BASE = {"NVDA": 190., "AAPL": 340., "MSFT": 520., "IBIT": 51., "BTC-USD": 90000., "ETH-USD": 3000., "SPY": 740., "QQQ": 610., "MELI": 1530., "GGAL": 32., "YPF": 40.,
        "^VIX": 16., "^TNX": 4.1, "^GSPC": 7400.}
RATIO = {"NVDA": 24, "AAPL": 20, "MSFT": 30, "IBIT": 10, "SPY": 60, "QQQ": 20, "MELI": 120, "GGAL": 10, "YPF": 1}
NOMINAL = {"ccl": 1750., "riesgo": 790., "inflacion": 1.5}
CRISIS = {"ccl": 4200., "riesgo": 2900., "inflacion": 14.}
# (cómo se pide, tipo, ámbito, clase)
INTERNACIONALES = [("NVDA", "cedear", "empresa"), ("NVDA", "exterior", "empresa"), ("AAPL", "cedear", "empresa"), ("AAPL", "exterior", "empresa"),
                   ("MSFT", "exterior", "empresa"), ("IBIT", "cedear", "cripto"), ("BTC-USD", "exterior", "cripto"), ("ETH-USD", "exterior", "cripto"),
                   ("SPY", "cedear", "etf"), ("QQQ", "cedear", "etf"), ("MELI", "cedear", "empresa")]
LOCALES_IA = ("CCL", "MEP", "BYMA", "CEDEAR", "BCRA", "Merval", "MACRO LOCAL", "expectativas del REM")


def _precios(ccl):
    def original(t, dias):
        idx = pd.date_range(end=FECHA, periods=max(60, int(dias * (1 if t.endswith("-USD") else 5 / 7))), freq="D" if t.endswith("-USD") else "B")
        r = np.random.default_rng(zlib.crc32(t.encode())).normal(.0005, .013, 4000)[-len(idx):]
        c = BASE.get(t, 100.) * np.exp(r.cumsum() - r.sum())
        return pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * .99, "Close": c, "Volume": 5e7}, index=idx)

    def f(t, hasta, dias=400):
        if t.endswith(".BA"):                  # el papel local copia al de afuera por el CCL
            tk = t[:-3]
            adr = {"YPFD": "YPF"}.get(tk, tk)
            d = original(adr, dias)
            k = ccl / RATIO.get(adr, 10)
            return pd.DataFrame({c: d[c] * k for c in ("Open", "High", "Low", "Close")} | {"Volume": 3e5}, index=d.index)
        return original(t, dias)
    return f


def _titulares(consulta, *a, **k):
    n = consulta.split('"')[1] if '"' in consulta else "Nvidia"
    f = pd.Timestamp("2026-12-19")
    return [{"fecha": f, "titulo": t, "link": "https://x/y", "fuente": "Diario"} for t in (
        f"Las acciones de {n} suben tras superar las ventas esperadas", f"Cómo comprar {n} desde Argentina: el CEDEAR que más subió en pesos",
        "Wall Street sube: el S&P 500 marca un récord", "Dólar hoy: el CCL y el MEP suben, el Merval cae")]


def correr(tk, tipo, mundo=NOMINAL, modo="rapido", ia=None, plazo="1a", paq=False):
    """(resultado, [(sistema, pedido)]) con datos inventados y siempre iguales. `ia(sistema, pedido, mock)` reemplaza la respuesta simulada."""
    vistos, chat = [], grafo.LLM.chat

    def espia(s, sis, usr, *a, **k):
        vistos.append((sis, usr))
        r = chat(s, sis, usr, *a, **k)
        return ia(sis, usr, r) if ia else r
    dias = pd.date_range(end=FECHA, periods=900)
    with ExitStack() as st:
        for x in (patch.object(mercado, "precios", side_effect=_precios(mundo["ccl"])), patch.object(mercado, "serie_ccl", return_value=pd.Series(mundo["ccl"], index=dias)),
                  patch.object(macro, "dolar_historico", side_effect=lambda c: pd.Series({"contadoconliqui": mundo["ccl"], "mayorista": mundo["ccl"] * .92}.get(c, mundo["ccl"]), index=dias)),
                  patch.object(macro, "riesgo_pais", return_value=pd.Series(mundo["riesgo"], index=dias)),
                  patch.object(macro, "inflacion_mensual", return_value=pd.Series(mundo["inflacion"], index=pd.date_range(end="2026-11-30", periods=24, freq="ME"))),
                  patch.object(contexto, "expectativas_rem", return_value=f"### Expectativas del REM\n- dólar {mundo['ccl'] * 1.2:.0f}\n"),
                  patch.object(contexto, "_eeuu", return_value=pd.Series(dtype=float, index=pd.DatetimeIndex([]))),
                  patch.object(noticias, "_buscar", side_effect=lambda q, *a, **k: _titulares(q)), patch.object(noticias, "_resumenes_yahoo", return_value=[]),
                  patch.object(fundamentales, "_trimestrales", return_value=None), patch.object(mercado_ar, "_live", return_value={}),
                  patch.object(EV, "_balances", side_effect=lambda i, f, c: {} if c in ("cripto", "oro", "etf") else {
                      "Ventas vs. un año atrás": .2, "Margen neto": .25, "ROE": .3, "Deuda neta": -1e9, "P/E (12 meses)": 30., "P/E típico de sus últimos años (aprox.)": 35.,
                      "Caja libre / precio": .03, "_pierde": False, "_aviso": False, "_pesos": False}),
                  patch.object(fundamentales, "multiplos", return_value={"P/E (12 meses)": (30., "30,0"), "Margen neto": (.25, "25%")}),
                  patch("tradingagents_ar.dividendos._bajar", return_value=None), patch.object(grafo.LLM, "chat", espia)):
            st.enter_context(x)
        r = grafo.TradingAgentsAR("mock", verbose=False).decidir(tk, FECHA, tipo, modo=modo, plazo=plazo, incluir_paquete=paq)
    return r, vistos


def financiero(r):
    """Lo que dice del activo, sin la parte de operar en BYMA."""
    d = r["decision"]
    return json.dumps({k: d[k] for k in ("decision", "puntaje", "plazos", "riesgo", "historia", "nota", "moneda", "precio", "clase", "contexto", "porque", "mirar", "resumen",
                                         "entrada", "stop", "objetivo", "ratio", "exposicion")} | {k: r[k] for k in ("informes", "debate", "plan", "debate_riesgo")}, sort_keys=True, default=str)


class Invariancia(unittest.TestCase):
    def test_el_ccl_la_inflacion_y_el_riesgo_pais_no_cambian_nada(self):
        for tk, tipo, _ in INTERNACIONALES:
            if tk == "MELI":
                continue
            for modo in ("rapido", "completo"):
                with self.subTest(tk=tk, tipo=tipo, modo=modo):
                    (a, va), (b, vb) = correr(tk, tipo, NOMINAL, modo), correr(tk, tipo, CRISIS, modo)
                    self.assertEqual(sorted(va), sorted(vb))                  # ni una letra distinta en lo que lee la IA
                    self.assertEqual(financiero(a), financiero(b))
                    if a["decision"].get("operar"):                         # y lo local sí cambia, en su lugar
                        self.assertNotEqual(a["decision"]["operar"]["ccl"], b["decision"]["operar"]["ccl"])

    def test_meli_solo_cambia_el_texto_de_su_negocio_no_el_puntaje(self):
        (a, va), (b, vb) = correr("MELI", "cedear", NOMINAL), correr("MELI", "cedear", CRISIS)
        self.assertEqual(a["decision"]["plazos"], b["decision"]["plazos"])
        self.assertNotEqual(sorted(va), sorted(vb))
        self.assertFalse(any("CCL" in u or "CEDEAR" in u for _, u in va))

    def test_en_lo_argentino_si_cambia(self):
        (a, va), (b, vb) = correr("GGAL", None, NOMINAL), correr("GGAL", None, CRISIS)
        self.assertNotEqual(sorted(va), sorted(vb))
        self.assertGreater(a["decision"]["plazos"]["1m"]["puntaje"], b["decision"]["plazos"]["1m"]["puntaje"])      # el riesgo país cuenta


class MismoActivo(unittest.TestCase):
    def test_accion_y_cedear_dan_lo_mismo(self):
        for tk in ("NVDA", "AAPL", "MSFT", "SPY", "QQQ", "MELI"):
            for modo in ("rapido", "completo"):
                with self.subTest(tk=tk, modo=modo):
                    (a, va), (b, vb) = correr(tk, "cedear", modo=modo), correr(tk, "exterior", modo=modo)
                    self.assertEqual(sorted(va), sorted(vb))
                    self.assertEqual(a["decision"]["plazos"], b["decision"]["plazos"])
                    self.assertEqual(financiero(a), financiero(b))

    def test_el_costo_de_byma_va_aparte(self):
        d = correr("NVDA", "cedear")[0]["decision"]
        self.assertAlmostEqual(d["plazos"]["1d"]["costo_pct"], .2)
        self.assertAlmostEqual(d["operar"]["costo_pct"], 1.37)
        self.assertNotIn("movimientos", d); self.assertNotIn("_mov", d["plazos"]["1d"])
        with patch.object(mercado, "precios", side_effect=_precios(1750.)), patch.object(mercado, "serie_ccl", return_value=pd.Series(1750., index=pd.date_range(end=FECHA, periods=900))), \
             patch.object(I, "_panel", return_value={}):
            o = operar.desde_argentina(I.resolver_analisis("NVDA", "cedear"), FECHA, {"1 día": (.0145, .0145), "1 año": (.22, .0145)})      # 1,45% de movimiento: más que la comisión, y aun así no conviene
        self.assertEqual(o["no_cubre"], ["1 día"]); self.assertIn("es caro", o["texto"])


class LoQueRecibenLosAgentes(unittest.TestCase):
    def test_nada_local_en_lo_internacional(self):
        for tk, tipo, clase in INTERNACIONALES:
            for modo in ("rapido", "completo"):
                r, vistos = correr(tk, tipo, modo=modo)
                self.assertGreaterEqual(len(vistos), 11)
                with self.subTest(tk=tk, tipo=tipo, modo=modo):
                    self.assertEqual(contexto.clase_de(I.resolver_analisis(tk, tipo)), clase)
                    for sis, usr in vistos:
                        for x in LOCALES_IA:
                            self.assertNotIn(x, usr)
                        if tk != "MELI":
                            self.assertNotRegex(usr, r"(?i)argentin|riesgo país")
                        # en las consignas solo puede aparecer la prohibición
                        self.assertNotRegex(sis.replace("No hables de la Argentina", "").replace("No hables del dólar CCL, del MEP ni de instrumentos locales", ""), r"CCL|MEP|BYMA|CEDEAR|REM\b|BCRA")

    def test_cada_clase_con_su_consigna(self):
        def todo(tk, tipo): return "\n".join(s for s, _ in correr(tk, tipo)[1])
        spy, btc, ibit, nv = todo("SPY", "cedear"), todo("BTC-USD", "exterior"), todo("IBIT", "cedear"), todo("NVDA", "cedear")
        self.assertIn("Es un FONDO (ETF), no una empresa", spy); self.assertIn("ANALISTA DE FONDOS", spy); self.assertNotIn("Es una EMPRESA", spy)
        self.assertIn("Es una CRIPTO", btc); self.assertIn("on-chain", btc); self.assertIn("separá lo que hace la cripto", ibit)
        self.assertIn("Es una EMPRESA", nv); self.assertNotIn("Es un FONDO", nv)
        for t in (spy, btc):                    # no se les pide explicar una "empresa" que no existe
            self.assertNotIn('"empresa": "<', t)

    def test_etf_lleva_su_ficha_y_dice_lo_que_falta(self):
        u = "\n".join(x for _, x in correr("SPY", "cedear")[1])
        self.assertIn("### Ficha del fondo (SPY)", u); self.assertIn("No hay dato de", u)
        self.assertNotIn("Ficha del fondo", "\n".join(x for _, x in correr("NVDA", "cedear")[1]))

    def test_noticias_locales_no_entran(self):
        r, vistos = correr("NVDA", "cedear", paq=True)
        u = "\n".join(x for _, x in vistos)
        self.assertIn("superar las ventas esperadas", u); self.assertNotIn("Cómo comprar", u); self.assertNotIn("Dólar hoy", u)
        self.assertEqual(r["paquete"]["noticias"]["local"], [])
        self.assertTrue(r["paquete"]["mundo"])

    def test_argentinos_conservan_su_contexto(self):
        for tk in ("GGAL", "YPFD"):
            r, vistos = correr(tk, None)
            u = "\n".join(x for _, x in vistos)
            for x in ("Riesgo país", "Inflación mensual", "MEP", "CCL", "REM"):
                self.assertIn(x, u, tk)
            self.assertIn("argentina", r["decision"]["contexto"]); self.assertEqual(r["decision"]["ambito"], "argentina"); self.assertEqual(r["decision"]["operar"]["tipo"], "local")      # desde p4 se puntúa con el costo de su ADR y el local va aparte

    def test_sin_datos_del_mundo_lo_dice(self):
        u = "\n".join(x for _, x in correr("NVDA", "exterior")[1])
        self.assertIn("No disponible hoy: decilo si hace falta y no completes con lo que recuerdes", u)


class SegundaBarrera(unittest.TestCase):
    SUCIO = ("**Qué muestran los datos**\nLas ventas suben 20%. El dólar CCL bajó y frena al CEDEAR. El margen es de 25%.\n- La brecha cambiaria preocupa.\n- La demanda de chips crece.\n"
             "| Dato | Qué significa |\n|---|---|\n| Riesgo país 790 | Desconfianza en la Argentina |\n| RSI 55 | Neutral |")

    def test_limpiar(self):
        t, n = ambito.limpiar(self.SUCIO, ambito.RE_LOCAL)
        self.assertEqual(n, 3)
        self.assertEqual(t, "**Qué muestran los datos**\nLas ventas suben 20%. El margen es de 25%.\n- La demanda de chips crece.\n| Dato | Qué significa |\n|---|---|\n| RSI 55 | Neutral |")

    def test_no_se_come_lo_que_corresponde(self):
        for ok in ("La inflación de EE.UU. bajó a 2,7%.", "El riesgo país de Brasil subió.", "Las ventas en pesos mexicanos crecieron 20%.", "El dólar contra las monedas fuertes subió 2%."):
            self.assertEqual(ambito.limpiar(ok, ambito.RE_LOCAL), (ok, 0))

    def test_una_ia_que_insiste_no_contamina_el_debate_ni_el_informe(self):
        def terca(sis, usr, r):
            return r if "```json" in r else self.SUCIO
        for modo in ("rapido", "completo"):
            r, vistos = correr("NVDA", "cedear", modo=modo, ia=terca)
            self.assertFalse(any("CCL" in u or "CEDEAR" in u or "Argentina" in u for _, u in vistos))       # no pasa al siguiente agente
            self.assertNotRegex(financiero(r), r"CCL|CEDEAR|Riesgo país|Argentina")
            self.assertGreater(r["decision"]["filtrado_local"], 5)

    def test_el_json_final_tambien(self):
        def terca(sis, usr, r):
            if "```json" not in r:
                return r
            return '```json\n' + json.dumps({"resumen": "El CCL manda.", "porque": {"tendencia": "Sube hace meses. El CCL la frena.", "riesgo": "Se mueve mucho."},
                                            "contexto": {"global": {"efecto": "a favor", "texto": "Bajan las tasas."}, "argentina": {"efecto": "en contra", "texto": "Riesgo país alto."}, "activo": {"efecto": "neutral", "texto": "El CEDEAR está caro."}},
                                            "mirar": ["El dólar MEP", "El balance del 25/02"]}) + '\n```'
        d = correr("NVDA", "cedear", ia=terca)[0]["decision"]
        self.assertEqual(d["resumen"], d["plazos"]["1a"]["resumen"]); self.assertEqual(d["porque"]["tendencia"], "Sube hace meses.")
        self.assertEqual(list(d["contexto"]), ["global"]); self.assertEqual(d["mirar"], ["El balance del 25/02"])
        g = correr("GGAL", None, ia=terca)[0]["decision"]
        self.assertEqual(g["resumen"], "El CCL manda."); self.assertIn("argentina", g["contexto"])


class Exposicion(unittest.TestCase):
    def test_quien_depende_de_la_argentina(self):
        def e(tk, tipo="cedear"): return ambito.exposicion(I.resolver_analisis(tk, tipo))
        self.assertIsNone(e("NVDA")); self.assertIsNone(e("SPY")); self.assertEqual(e("MELI")[0], "parcial"); self.assertEqual(e("VIST")[0], "alta"); self.assertEqual(e("YPF", "exterior")[0], "alta")

    def test_meli_ve_a_la_argentina_como_un_mercado_mas(self):
        r, vistos = correr("MELI", "cedear")
        u = "\n".join(x for _, x in vistos)
        for x in ("La Argentina como negocio de la empresa (peso parcial", "Bolsa de Brasil", "Bolsa de México", "una entre varias"):
            self.assertIn(x, u)
        self.assertNotIn("argentina", r["decision"]["contexto"]); self.assertEqual(r["decision"]["exposicion_ar"]["nivel"], "parcial")

    def test_vista_conserva_ese_contexto_sin_ccl(self):
        r, vistos = correr("VIST", "cedear")
        self.assertIn("argentina", r["decision"]["contexto"])
        self.assertFalse(any("CCL" in u for _, u in vistos))


class Operar(unittest.TestCase):
    def test_datos_de_la_orden(self):
        o = correr("NVDA", "cedear")[0]["decision"]["operar"]
        self.assertEqual((o["ticker"], o["original"], o["ratio"], o["ccl"], o["faltan"]), ("NVDA", "NVDA", 24, 1750., []))
        self.assertAlmostEqual(o["prima_pct"], 0, places=2); self.assertAlmostEqual(o["valor_teorico"], o["precio"], delta=1); self.assertAlmostEqual(o["precio"], 190 * 1750 / 24, delta=1)
        self.assertIsNone(o["puntas"]["spread_pct"]); self.assertIn("No hay puntas", o["puntas"]["texto"])

    def test_tambien_si_se_pide_la_accion_y_no_si_no_hay_cedear(self):
        self.assertEqual(correr("NVDA", "exterior")[0]["decision"]["operar"]["ticker"], "NVDA")
        self.assertIsNone(correr("BTC-USD", "exterior")[0]["decision"]["operar"])

    def test_spread(self):
        with patch.object(I, "_panel", return_value={"NVDA": {"px_bid": 10000., "px_ask": 10050.}}):
            self.assertEqual(operar._puntas("NVDA"), {"compra": 10000., "venta": 10050., "spread_pct": .5})
        with patch.object(I, "_panel", return_value={"NVDA": {"px_bid": None, "px_ask": 10050.}}):
            self.assertIsNone(operar._puntas("NVDA")["spread_pct"])


class LoQueSeMuestra(unittest.TestCase):
    def test_mail(self):
        r = correr("NVDA", "cedear", paq=True)[0]
        _, c = reporte_mail.armar(r)
        i = c.index("Operar desde Argentina")
        for x in ("Macro argentina", "Mercado argentino", "si el dólar no cambia", "sigue al CCL", "Analista macro argentino", "Dólares y arbitraje"):
            self.assertNotIn(x, c)
        self.assertIn("US$ 1.000 terminarían entre", c); self.assertNotIn("CCL", c[:i]); self.assertIn("CCL implícito", c[i:]); self.assertIn("Analista de contexto mundial", c)
        g = reporte_mail.armar(correr("GGAL", None, paq=True)[0])[1]
        self.assertIn("Macro argentina", g); self.assertIn("Mercado argentino", g)

    def test_avance_compara_el_activo_en_su_moneda(self):
        a, b = correr("NVDA", "cedear")[0], correr("NVDA", "cedear")[0]
        a["decision"]["precio"] = b["decision"]["precio"] / 1.1
        previo = {"id": "x", "fecha": "2026-12-01", "decision": "COMPRAR", "precio": 1.0}
        with patch.object(seguimiento.db, "leer_analisis", return_value={"decision": a["decision"]}):
            t = seguimiento.avance(previo, {**b, "paquete": {"instrumento": {"moneda": "ARS"}, "resumen": {"ultimo": 99.0}}})["texto"]
        self.assertIn("subió 10,0% en dólares", t); self.assertNotIn("pesos", t)

    def test_la_version_descarta_lo_viejo(self):
        self.assertIn("contexto-v13", grafo.VERSION_ANALISIS); self.assertEqual(S.VERSION, "p4")


class BonosYFuturos(TRF.Base):
    def test_bonos_siguen_con_su_contexto(self):
        for tk in ("AL30", "GD30"):
            for modo in ("rapido", "completo"):
                vistos, chat = [], grafo.LLM.chat

                def espia(s, sis, usr, *a, **k):
                    vistos.append((sis, usr)); return chat(s, sis, usr, *a, **k)
                with patch.object(noticias, "_buscar", return_value=[]), patch.object(macro, "reporte_macro", return_value="MACRO LOCAL"), patch.object(grafo.LLM, "chat", espia), \
                     patch.object(macro, "inflacion_mensual", return_value=None), patch.object(contexto, "_cierre", return_value=pd.Series(dtype=float)):
                    r = grafo.TradingAgentsAR("mock", verbose=False).decidir(tk, FECHA, "bono", modo=modo)
                self.assertTrue(all("BONO o LETRA" in s for s, _ in vistos))
                self.assertIn("MACRO LOCAL", "\n".join(u for _, u in vistos)); self.assertIn("argentina", r["decision"]["contexto"]); self.assertEqual(r["decision"]["filtrado_local"], 0)

    def test_consigna_de_futuros_sin_cambios_de_fondo(self):
        p = prompts.version(False)
        self.assertIn("Los futuros de MATba-Rofex", p.GESTOR); self.assertIn("CCL", p.ANALISTA_TECNICO)


class SinMirarElFuturo(unittest.TestCase):
    def test_solo_lo_ya_publicado(self):
        m = pd.date_range("2024-01-01", "2026-12-01", freq="MS")
        ipc = pd.Series(np.linspace(300, 330, len(m)), index=m); ipc.iloc[-1] = 9999.; ipc.iloc[-2] = 8888.
        des = pd.Series(4.1, index=m); des.iloc[-1] = 77.
        fed = pd.Series(3.75, index=pd.date_range("2026-01-01", "2026-12-31")); fed["2026-12-22":] = 55.
        with patch.object(contexto, "_eeuu", side_effect=lambda s: {"CPIAUCNS": ipc, "UNRATE": des, "DFEDTARU": fed}[s]), \
                patch.object(contexto, "es_hoy", return_value=True):       # el desempleo se revisa: solo se usa si se analiza hoy
            t = contexto.economia_eeuu("2026-12-10")
            self.assertIn("(10/2026)", t); self.assertIn("3.75%", t); self.assertIn("(11/2026): 4.1%", t)
            for x in ("8888", "9999", "77.0", "55.0"):
                self.assertNotIn(x, t)

    def test_un_cripto_no_tiene_ventas(self):
        """Encontrado con IA real el 26/12: "las ventas frente a un año atrás muestran una baja del 30,7%", en Bitcoin."""
        from tradingagents_ar.datos import ambito
        malo = "El precio está bajo su media. A esto se suma que las ventas frente a un año atrás muestran una baja del 30,7%. Hay presión de ventas en el mercado."
        for tk in ("BTC-USD", "SPY"):
            r = ambito.Filtro(I.resolver_analisis(tk, "exterior"))(malo)
            self.assertNotIn("30,7", r); self.assertIn("bajo su media", r); self.assertIn("presión de ventas", r)
        self.assertEqual(ambito.Filtro(I.resolver_analisis("NVDA", "exterior"))(malo), malo)
        self.assertNotIn("ventas contra un año atrás", prompts.EXPLICA)

    def test_la_diferencia_con_el_sector_no_es_la_caida_del_sector(self):
        """Encontrado con IA real en NVDA y MELI (y ya pasaba en la versión anterior): "el sector tecnológico (XLK) cae un 22,4%"."""
        from tradingagents_ar.agentes import puntaje
        from tradingagents_ar.datos import ambito
        dato = {"id": "sector", "nombre": "Contra su sector (XLK)", "valor": "-22,4% en tres meses", "puntos": 8, "lectura": "en contra"}
        f = ambito.Filtro(I.resolver_analisis("NVDA", "exterior")); f.diferencia_sector({"partes": [{"datos": [dato]}]})
        for malo in ("El sector tecnológico (XLK) cae un 22,4% en tres meses.", "En contra juega una caída sectorial del 22.4% en tres meses.",
                     "El sector (XLK) cayó 22,4% en tres meses."):
            self.assertEqual(f("El P/E es 15,2. " + malo), "El P/E es 15,2.", malo)
        for bien in ("Rinde 22,4% menos que su sector (XLK) en tres meses.", "Cayó 22,4% contra su sector.", "El sector bajó 3,1% en el mes.", "| Contra su sector | -22,4% |"):
            self.assertEqual(f(bien), bien)
        self.assertEqual(f.corregidos, 3)
        self.assertIn("NO es lo que subió o bajó el sector", puntaje._ACLARA["sector"])

    def test_mes_sin_publicar_y_fuentes(self):
        """En 2025 hubo meses sin dato: la comparación es por fecha, no contando filas. Y si falla el organismo se prueba FRED."""
        m = pd.date_range("2024-01-01", "2026-11-01", freq="MS").drop(pd.Timestamp("2025-10-01"))
        des = pd.Series(4.0, index=m); des["2025-11-01"] = 4.6; des["2025-09-01"] = 9.9
        nada = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
        with patch.object(contexto, "_eeuu", side_effect=lambda s: des if s == "UNRATE" else nada), patch.object(contexto, "es_hoy", return_value=True):
            self.assertIn("(11/2026): 4.0% (un año antes: 4.6%", contexto.economia_eeuu("2026-12-26"))
        with patch.object(contexto, "_de_origen", side_effect=OSError), patch.object(contexto, "_de_fred", return_value=des), \
                patch("tradingagents_ar.datos.cache.cacheado", side_effect=lambda k, f, **kw: f()):
            self.assertEqual(len(contexto._eeuu("UNRATE")), len(des))

    def test_la_composicion_de_hoy_no_se_usa_para_atras(self):
        with patch.object(contexto, "_cierre", return_value=pd.Series(dtype=float)), patch("yfinance.Ticker", side_effect=AssertionError):
            self.assertIn("No hay dato de la composición", contexto.ficha_fondo(I.resolver_analisis("EWZ", "cedear"), "2025-01-10"))


if __name__ == "__main__":
    unittest.main()
