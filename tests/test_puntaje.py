"""El cartel sale de un puntaje fijo: estable, coherente con sus partes, y la IA no lo puede cambiar."""
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import instrumentos as I
from tradingagents_ar import reporte_mail, seguimiento, whatsapp
from tradingagents_ar.agentes import evaluacion as EV
from tradingagents_ar.agentes import grafo
from tradingagents_ar.agentes import puntaje as S
from tests.test_analisis_corregido import correr

BUENA = {"Ventas vs. un año atrás": .25, "Margen neto": .25, "ROE": .3, "Deuda neta": -1e9, "P/E (12 meses)": 14.0,
         "P/E típico de sus últimos años (aprox.)": 20.0, "Caja libre / precio": .07}
MALA = {"Ventas vs. un año atrás": -.15, "Margen neto": -.05, "ROE": -.1, "Deuda / patrimonio": 3.5, "P/E (12 meses)": None, "_pierde": True, "Caja libre / precio": -.02}
BIEN, MAL = ({"clase": "empresa", "vix": 13.0, "spy": {"dist": 6.0, "z": .8}, "tasa": {"nivel": 4.0, "cambio": -.3}, "sector": {"nombre": "su sector (XLK)", "dif": 10.0, "escala": 9.0}},
             {"clase": "empresa", "vix": 34.0, "spy": {"dist": -9.0, "z": -.9}, "tasa": {"nivel": 5.0, "cambio": .4}, "sector": {"nombre": "su sector (XLK)", "dif": -14.0, "escala": 9.0}})


def cierres(deriva, n=420, sd=.012, semilla=1):
    r = np.random.default_rng(semilla).normal(0, sd, n)
    r = r - r.mean() + deriva
    return pd.Series(100 * np.exp(np.cumsum(r)), index=pd.bdate_range(end="2026-12-22", periods=n))


def ins(deriva=.001, f=BUENA, x=BIEN, sd=.012, siete=False):
    return {"serie": S.medir(cierres(deriva, sd=sd), siete), "fundamentos": f, "contexto": x}


class Puntaje(unittest.TestCase):
    def test_extremos(self):
        for k in ("1m", "3m", "6m", "1a"):
            self.assertEqual(S.un_plazo(ins(.0015), k, 1.2)["decision"], "COMPRAR", k)
            self.assertEqual(S.un_plazo(ins(-.0015, MALA, MAL), k, 1.2)["decision"], "VENDER", k)

    def test_siempre_igual_y_las_partes_suman(self):
        for k in S.PLAZOS:
            a, b = S.un_plazo(ins(), k, 1.2), S.un_plazo(ins(), k, 1.2)
            self.assertEqual(json.dumps(a), json.dumps(b))
            self.assertAlmostEqual(sum(p["peso"] for p in a["partes"]), 100, delta=.3)
            self.assertAlmostEqual(sum(p["suma"] for p in a["partes"]), a["puntaje"], delta=1)
            for p in a["partes"]:
                self.assertTrue(all(0 <= x["puntos"] <= 100 and x["porque"] for x in p["datos"]))
        self.assertTrue(all(sum(v) == 100 for v in S.PESOS.values()))
        self.assertTrue(all(sum(v.values()) == 100 for v in S.TENDENCIA.values()))

    def test_media_exacta(self):
        c = cierres(.001)
        m = S.medir(c)
        self.assertAlmostEqual(m["m50"] + m["ultimo"] / 50, c.tail(50).mean())
        self.assertAlmostEqual(m["m200"] + m["ultimo"] / 200, c.tail(200).mean())
        self.assertAlmostEqual(m["ema"] * 9 / 11 + m["ultimo"] * 2 / 11, c.ewm(span=10, adjust=False).mean().iloc[-1])

    def test_mejor_dato_nunca_baja_el_puntaje(self):
        base = S.evaluar(ins(), "1a")["exacto"]
        for k, v in {"Ventas vs. un año atrás": .4, "Margen neto": .3, "ROE": .38, "P/E (12 meses)": 11.0, "Caja libre / precio": .09}.items():
            self.assertGreaterEqual(S.evaluar(ins(f={**BUENA, k: v}), "1a")["exacto"], base, k)

    def test_sin_balances(self):
        p = S.un_plazo(ins(f={}, x={"clase": "cripto", "vix": 15.0, "dxy": -2.0}, siete=True), "1a", 1.2)
        self.assertEqual([x["id"] for x in p["partes"]], ["tendencia", "contexto"])
        self.assertAlmostEqual(sum(x["peso"] for x in p["partes"]), 100, delta=.2)
        vacio = S.un_plazo(ins(f={}, x={}), "1d", 1.2)
        self.assertEqual([x["id"] for x in vacio["partes"]], ["tendencia"])

    def test_pesos_no_cuentan_como_crecimiento(self):
        self.assertNotIn("ventas", [x["id"] for x in S._empresa({"Ventas vs. un año atrás": .9, "Margen neto": .1, "_pesos": True})])

    def test_aviso_descarta_el_pe(self):
        self.assertNotIn("pe", [x["id"] for x in S._precio({"P/E (12 meses)": 6.0, "_aviso": True}, 1)])

    def test_caja_sola_no_dice_si_esta_cara(self):
        """Pampa 24/12/2026: sin P/E confiable, la caja libre negativa dejaba el precio en 8 de 100."""
        self.assertEqual(S._precio({"_aviso": True, "P/E (12 meses)": 5.0, "Caja libre / precio": -.117}, 1), [])
        self.assertEqual(len(S._precio({"P/E (12 meses)": 12.0, "Caja libre / precio": .05}, 1)), 2)

    def test_comision(self):
        """En un día un activo tranquilo no paga la comisión de BYMA: nunca COMPRAR, y se explica."""
        x = ins(.004, sd=.008)
        d = S.un_plazo(x, "1d", 1.2)
        if d["puntaje"] >= S.COMPRAR:
            self.assertEqual(d["decision"], "MANTENER")
            self.assertIn("comisión", d["aviso"])
            self.assertFalse({"COMPRAR", "MANTENER"} & set(d["cambia"]))      # ya es MANTENER: no puede "pasar a" eso
            self.assertNotIn("COMPRAR", [c["decision"] for c in d["si_pasa"]])
        self.assertGreaterEqual(d["puntaje"], S.COMPRAR)        # que el caso se pruebe de verdad
        self.assertNotIn("stop", d)

    def test_niveles(self):
        for k in S.PLAZOS:
            for sd in (.008, .02, .05):
                p = S.un_plazo(ins(.0015, sd=sd), k, 1.2)
                r = p["rango"]
                self.assertLess(r["bajo"], p.get("entrada") or r["alto"])
                if p["decision"] == "COMPRAR":
                    self.assertTrue(0 < p["stop"] < p["entrada"] < p["objetivo"])
                    self.assertGreaterEqual(p["ratio"], 1.0)
                    self.assertLessEqual(p["ratio"], 2.0)

    def test_precio_que_cambia_el_cartel(self):
        x = ins(.0004, {**BUENA, "P/E (12 meses)": 22.0, "ROE": .15, "Ventas vs. un año atrás": .06}, {**BIEN, "vix": 20.0})
        for k in S.PLAZOS:
            p = S.un_plazo(x, k, 1.2)
            for cartel, precio in p["cambia"].items():
                self.assertEqual(S.cartel(S.evaluar(x, k, precio)["puntaje"]), cartel)

    def test_rango_como_en_la_prueba(self):
        """En una caminata con las colas normales, el rango de un día junta cerca de 90% (o más)."""
        dentro = []
        for s in range(150):
            c = cierres(0, n=400, semilla=s)
            m = S.medir(c.iloc[:-1])
            q = [m["ultimo"] * np.exp(x * m["s1"]) for x in S.CUANTILES["1d"]]
            dentro.append(q[0] <= c.iloc[-1] <= q[4])
        self.assertGreater(np.mean(dentro), .82)

    def test_resumen_simple(self):
        siglas = ("P/E", "ROE", "RSI", "SMA", "VIX", "MACD", "margen", "media de")
        for d, f, x in ((.0015, BUENA, BIEN), (-.0015, MALA, MAL), (0, BUENA, MAL), (.001, MALA, BIEN), (0, {}, {}), (.004, {}, {"clase": "cripto", "vix": 15.0})):
            for k in S.PLAZOS:
                p = S.un_plazo(ins(d, f, x), k, 1.2)
                s = p["simple"]
                self.assertIn(p["decision"], s["texto"])
                self.assertLess(len(s["texto"].split()), 60)
                self.assertTrue(len(s["favor"]) <= 3 and len(s["contra"]) <= 3)
                for t in [s["texto"], *(y for x in s["favor"] + s["contra"] for y in x.values())]:
                    self.assertFalse([y for y in siglas if y in t], t)
                self.assertTrue(all(len(y) < 62 for x in s["favor"] + s["contra"] for y in x.values()))
        todos = {x for v in S.TENDENCIA.values() for x in v} | {"ventas", "margen", "roe", "deuda", "pe", "pe_tipico", "caja", "vix", "spy", "tasa", "dxy", "sector", "riesgo_pais"}
        for i in todos:
            for lec, val in (("a favor", "+20,0%"), ("en contra", "-20,0%")):
                x = {"id": i, "lectura": lec, "valor": val}
                self.assertTrue(S._simple(x) and S._importa(x))

    def test_que_lo_cambiaria(self):
        x = ins()
        p = S.un_plazo(x, "1a", 1.2)
        self.assertTrue(p["si_pasa"])
        for c in p["si_pasa"]:
            self.assertEqual(c["decision"], S.cartel(c["puntaje"]))
            self.assertGreaterEqual(abs(c["puntaje"] - p["puntaje"]), 2)
        peor = next(c for c in p["si_pasa"] if "dejen de crecer" in c["que"])
        self.assertLess(peor["puntaje"], p["puntaje"])
        S.un_plazo(ins(f={}, x={}), "1d", 1.2)

    def test_numeros_como_se_escriben_aca(self):
        t = "Cotiza a US$ 37.59 y en BYMA a $6,625 con el CCL en 1,751.30; bajó 18.5%. Ver https://x.com/a/1.25 y 41,2%. RSI 56.48."
        self.assertEqual(EV.numeros_ar(t), "Cotiza a US$ 37,59 y en BYMA a $6.625 con el CCL en 1.751,30; bajó 18,5%. Ver https://x.com/a/1.25 y 41,2%. RSI 56,48.")
        self.assertEqual(EV.numeros_ar("US$ 1,234,567.8 y 1.751,30 y 2.008 pesos y 1. Primero"), "US$ 1.234.567,8 y 1.751,30 y 2.008 pesos y 1. Primero")
        self.assertEqual(EV.numeros_ar("un dólar a 2,008 pesos y objetivo de 1,250 USD, 41,2 pesos"), "un dólar a 2.008 pesos y objetivo de 1.250 USD, 41,2 pesos")
        self.assertEqual(EV.limpiar("Hola, soy el analista.\n\n**Qué muestran los datos**\nSube.", True), "**Qué muestran los datos**\nSube.")
        self.assertEqual(EV._sin_ccl("El VIX está bajo. El dólar CCL bajó y frena al CEDEAR."), "El VIX está bajo.")

    def test_perfil_en_un_parrafo(self):
        """Galicia 24/12/2026: el neutral copió un informe entero debajo de su opinión."""
        op = "Un inversor neutral lee la evaluación buscando equilibrio. " * 4
        self.assertEqual(EV.solo_perfil(op + "\n\n**El contexto y los fundamentos**\n\n1. Mundo: ..."), op.strip())
        self.assertEqual(EV.solo_perfil("**Corto**\n\n" + op), "**Corto**\n\n" + op)
        self.assertEqual(EV.limpiar("CCL (Contado con Liquidation, dólar para fugar divisas mediante bonos)"), "CCL (Contado con Liquidación, dólar para tener dólares afuera mediante bonos)")

    def test_un_solo_plazo_en_las_consignas(self):
        from tradingagents_ar.agentes import prompts as PR
        for v in (True, False, "cedear"):
            P = PR.version(v)
            self.assertIn("CORTO PLAZO", P.ANALISTA_TECNICO)
            self.assertNotIn("CORTO PLAZO", PR.explicar(P).ANALISTA_TECNICO)

    def test_la_ia_no_pone_puntos(self):
        t = "**Seguir**\n1. MACD positivo → +5 pts (tendencia).\n2. CCL baja → +4 puntos\nEl riesgo país bajó -242 puntos básicos.\nSuma 64 puntos."
        self.assertEqual(EV.sin_puntos_inventados(t), "**Seguir**\nEl riesgo país bajó -242 puntos básicos.\nSuma 64 puntos.")

    def test_acierto_por_tipo(self):
        self.assertEqual(S.acierto("empresa", "1a"), ("Casi 9 de cada 10 veces", 20))
        self.assertEqual(S.acierto("argentina", "1d")[1], 20)
        self.assertEqual(S.acierto("argentina", "1a"), ("Unas 8 de cada 10 veces", 7))
        self.assertIn("Unas 8", S.un_plazo(ins(x={"clase": "cripto"}, f={}), "1a", 1.2)["rango"]["acierto"])

    def test_riesgo(self):
        self.assertEqual(S.riesgo(cierres(.001, 1500, .006), None, ins(sd=.006))["nivel"], "BAJO")
        self.assertEqual(S.riesgo(cierres(.001, 1500, .05), None, ins(sd=.05))["nivel"], "MUY ALTO")
        r = S.riesgo(cierres(.001, 1500), cierres(.0005, 1500, semilla=1), ins())
        self.assertIn("Peor caída en 6 años", [x["nombre"] for x in r["datos"]])


class Informe(unittest.TestCase):
    def test_la_ia_no_cambia_el_cartel(self):
        trampa = lambda cal, plazo: '```json\n{"decision": "VENDER", "puntaje": 1, "resumen": "hola", "porque": {"tendencia": "x"}, "plazos": {}}\n```'  # noqa: E731
        with patch.object(grafo, "_mock_explica", trampa):
            a = correr("AAPL", {"AAPL.BA": 30000.0, "AAPL": 340.0})[0]["decision"]
        with patch.object(grafo, "_mock_explica", lambda *x: "no es un json"):
            b = correr("AAPL", {"AAPL.BA": 30000.0, "AAPL": 340.0})[0]["decision"]
        self.assertEqual((a["decision"], a["puntaje"], len(a["plazos"])), (b["decision"], b["puntaje"], 6))
        self.assertEqual((a["resumen"], a["porque"]), ("hola", {"tendencia": "x"}))
        self.assertEqual(b["resumen"], b["plazos"]["1a"]["resumen"])

    def test_los_agentes_reciben_el_resultado(self):
        r, vistos = correr("AAPL", {"AAPL.BA": 30000.0, "AAPL": 340.0})
        self.assertGreaterEqual(len(vistos), 11)
        for sis, usr in vistos:
            self.assertIn("EVALUACIÓN YA CALCULADA", usr)
            self.assertIn("ESTO MANDA SOBRE LO ANTERIOR", sis)
        self.assertEqual(r["propuesta_trader"], "")

    def test_mail_y_whatsapp(self):
        r = correr("AAPL", {"AAPL.BA": 30000.0, "AAPL": 340.0})[0]
        asunto, cuerpo = reporte_mail.armar(r)
        self.assertIn(" a 1 año", asunto)
        for x in ("Por qué", "Riesgo", "En otros plazos", "no una predicción"):
            self.assertIn(x, cuerpo)
        self.assertNotIn("Confianza", cuerpo)
        with patch.object(whatsapp, "vinculado", return_value=True), patch.object(whatsapp, "avisar", side_effect=lambda *a: a):
            a = whatsapp.aviso_analisis("a@b.co", r, "https://x")
        self.assertIn("a 1 año", a[3][1])
        self.assertIn("1 semana:", a[4])
        json.dumps(r, default=str)

    def test_bonos_y_futuros_siguen_igual(self):
        self.assertTrue(I.resolver_analisis("DLR/ENE27").es_futuro)
        self.assertIn('"escenarios"', grafo.P_BASE.version("bono").GESTOR)

    def test_avance(self):
        r = correr("AAPL", {"AAPL.BA": 30000.0, "AAPL": 340.0})[0]
        previo = {"id": "x", "fecha": "2026-12-01", "decision": "VENDER", "precio": 29000.0, "horizonte": 365}
        viejo = json.loads(json.dumps(r["decision"]))
        viejo["plazos"]["1a"].update(decision="VENDER", puntaje=20)
        viejo["plazos"]["1a"]["partes"][0]["puntos"] = 5
        with patch.object(seguimiento.db, "leer_analisis", return_value={"decision": viejo}):
            t = seguimiento.avance(previo, r)["texto"]
        self.assertIn("cambió de VENDER a", t)
        self.assertIn("tendencia pasó de 5 a", t)
        with patch.object(seguimiento.db, "leer_analisis", return_value={"decision": {"decision": "VENDER"}}):
            self.assertIn("otro método", seguimiento.avance(previo, r)["texto"])



class ContraSuHistoria(unittest.TestCase):
    def serie(self, xs):
        import numpy as np
        return pd.Series(np.interp(range(1300), [0, 700, 1299], xs), index=pd.bdate_range(end="2026-12-24", periods=1300))

    def test_abajo_arriba_y_sin_historia(self):
        a = S.historia(self.serie([50000, 120000, 48000]), "US$", "Bitcoin")
        self.assertEqual(a["donde"], "abajo"); self.assertIn("por debajo de su precio histórico", a["titulo"]); self.assertIn("60% más abajo", a["texto"])
        self.assertIn("puede seguir bajando", a["ojo"]); self.assertIn("No cambia el puntaje", a["ojo"])
        b = S.historia(self.serie([100, 150, 300]), "US$")
        self.assertEqual(b["donde"], "arriba"); self.assertIn("precio más alto", b["texto"])
        self.assertIsNone(S.historia(self.serie([1, 2, 3]).tail(200), "US$")); self.assertIsNone(S.historia(None, "$"))


if __name__ == "__main__":
    unittest.main()
