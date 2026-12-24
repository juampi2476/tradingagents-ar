"""El análisis de bonos y letras: puntaje fijo, VAN, pagos y textos (sin red)."""
import datetime as dt
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import bonos, renta_fija as RF, reporte_mail
from tradingagents_ar.agentes import decision, evaluacion, grafo, prompts, puntaje as S, puntaje_bono as B
from tests.test_renta_fija import Base

FECHA = "2026-12-21"
RP = {"nivel": 792.0, "cambio": -27.6}


def precios(n=300, ult=52.96, deriva=0.0):
    r = np.random.default_rng(3).normal(deriva, .004, n)
    c = np.exp(np.cumsum(r)); c = c / c[-1] * ult
    return pd.DataFrame({"Close": c}, index=pd.bdate_range(end="2026-12-18", periods=n))


class PuntajeBono(Base):
    def cal(self, t, rp=RP, usa=5.03, df=None):
        f = RF.ficha(t)
        return B.calcular(f, precios() if df is None and f["tipo"] == "soberano_usd" else df, FECHA, rp, usa)

    def test_misma_forma_que_las_acciones(self):
        for t in ("AL30", "GD30", "TZXD7", "TZXM7", "S29E7", "S16L7"):
            c = self.cal(t)
            self.assertIn("venc", c["plazos"])
            for k, p in c["plazos"].items():
                self.assertAlmostEqual(sum(x["peso"] for x in p["partes"]), 100, delta=.3)
                self.assertAlmostEqual(sum(x["suma"] for x in p["partes"]), p["puntaje"], delta=1)
                self.assertIn(p["decision"], ("COMPRAR", "MANTENER", "VENDER"))
                self.assertTrue(p["simple"]["texto"] and p["resumen"] and p["escenarios"]["casos"])
            json.dumps(evaluacion.armar(c, "venc", None))

    def test_van_cero_a_su_propia_tir_y_baja_con_la_tasa(self):
        for t in ("AL30", "TZXD7", "S16L7"):
            for x in self.cal(t)["bono"]["comparar"]:
                if x["flujos"]:
                    self.assertAlmostEqual(B.van(x["flujos"], x["tir"]), 0, delta=.0006, msg=x["ticker"])
                    self.assertGreater(B.van(x["flujos"], x["tir"] - 2), 0)
                    self.assertLess(B.van(x["flujos"], x["tir"] + 2), 0)
        self.assertIsNone(B.van(None, 10))

    def test_plazos_que_no_pasan_del_vencimiento(self):
        self.assertEqual(list(self.cal("S29E7")["plazos"]), ["1m", "venc"])
        c = self.cal("TZXD7")
        self.assertEqual(B.plazo_valido(c, "1a"), "venc")
        self.assertEqual(B.plazo_valido(c, "1d"), "1m")
        self.assertEqual(B.plazo_valido(self.cal("AL30"), "1a"), "1a")

    def test_mas_riesgo_pais_nunca_suma(self):
        for t in ("AL30", "S16L7"):
            alto = self.cal(t, {"nivel": 2200.0, "cambio": 45.0})
            for k, p in self.cal(t)["plazos"].items():
                self.assertLess(alto["plazos"][k]["puntaje"], p["puntaje"])
                self.assertNotEqual(alto["plazos"][k]["decision"], "COMPRAR")

    def test_tir_desmedida_no_es_mejor(self):
        i = B.reunir(RF.ficha("AL30"), precios(), FECHA, RP, 5.0)
        alta = next(x for x in B._tir({**i, "tir": 35.0}) if x["id"] == "tir")
        normal = next(x for x in B._tir({**i, "tir": 13.0}) if x["id"] == "tir")
        self.assertLess(alta["puntos"], normal["puntos"])
        self.assertIn("duda", alta["porque"])

    def test_ley(self):
        ley = {t: next(x for p in self.cal(t)["plazos"]["1a"]["partes"] for x in p["datos"] if x["id"] == "ley") for t in ("AL30", "GD30")}
        self.assertEqual((ley["AL30"]["lectura"], ley["GD30"]["lectura"]), ("en contra", "a favor"))
        self.assertIn("gemelo GD30", ley["AL30"]["porque"])
        self.assertEqual(self.cal("AL30")["bono"]["referencia"]["nombre"], "la TIR del GD30, que es casi igual pero de ley Nueva York")

    def test_escenarios(self):
        c = {x["que"]: x["valor"] for x in self.cal("AL30")["plazos"]["1a"]["escenarios"]["casos"]}
        self.assertGreater(c["El riesgo país baja 300 puntos"], c["Todo sigue igual"])
        self.assertGreater(c["Todo sigue igual"], c["El riesgo país sube 1.000 puntos"])
        p = self.cal("AL30")
        venc = p["plazos"]["venc"]["escenarios"]["casos"][0]["valor"]
        self.assertAlmostEqual(venc, sum(x["monto"] for x in p["bono"]["pagos"]), delta=5)

    def test_cer_corto_no_dice_comprar_ni_usa_el_empate(self):
        f = RF.ficha("S29E7")
        f["cer_comparable"]["dias"] = 40
        ids = [x["id"] for x in B._alternativas(B.reunir(f, None, FECHA, RP, None))]
        self.assertNotIn("empate", ids)

    def test_los_duales_no_se_comparan_con_los_comunes(self):
        i = {"ticker": "TX31", "anos": 5, "comparar": [{"ticker": t, "anos": 5, "tir": 7} for t in ("TXMJ0", "DICP", "TX31")]}
        self.assertEqual([x["ticker"] for x in B._parecidos(i)], ["DICP"])

    def test_sin_macro_ni_precios_sale_igual_y_avisa(self):
        c = self.cal("AL30", None, None, pd.DataFrame())
        self.assertIn("riesgo país", c["nota"])
        self.assertTrue(c["plazos"]["1a"]["partes"])

    def test_los_pagos_no_parecen_caidas(self):
        f = pd.bdate_range("2026-06-25", "2026-07-24")
        fila = next(x for x in bonos.flujos("30") if x["fecha"] == dt.date(2026, 7, 9))
        c = np.where(np.array([bonos._habil_siguiente(d.date()) < fila["fecha"] for d in f]), 60.0, 60.0 - fila["total"])
        df = pd.DataFrame({k: c for k in ("Open", "High", "Low", "Close")}, index=f)
        a = RF._ajustar_pagos(df, "30")
        self.assertLess(a["Close"].pct_change().abs().max(), 1e-9)
        self.assertEqual(a["Close"].iloc[-1], c[-1])

    def test_analisis_completo_y_mail(self):
        with patch.object(grafo, "_macro_bono", return_value=(RP, 5.03)):
            for t, plazo in (("AL30", "1a"), ("S16L7", "1a"), ("TZXD7", "venc")):
                r = grafo.TradingAgentsAR("mock", verbose=False).decidir(t, FECHA, "bono", plazo=plazo)
                d = r["decision"]
                self.assertEqual(d["clase"], "bono")
                self.assertEqual(r["propuesta_trader"], "")
                self.assertEqual(d["plazo"], "1a" if t == "AL30" else "venc")
                html = reporte_mail.armar(r)[1]
                self.assertIn("TIR contra otros bonos", html)
                self.assertNotIn("a Hasta", html + decision.titulo(d))
                self.assertNotIn("nan", html.lower().replace("financier", "").replace("finan", "").replace("ganan", ""))

    def test_la_ia_la_llama_siempre_tir(self):
        self.assertEqual(evaluacion.limpiar("La Tasa Interna de Retorno (TIR) es 13%"), "La TIR es 13%")
        self.assertEqual(evaluacion.limpiar("una Tasa Interna de Retorno (TIR, lo que se gana) de 13%"), "una TIR (lo que se gana) de 13%")
        self.assertEqual(evaluacion.limpiar("TIR (Tasa Interna de Retorno, lo que rinde) de 12%"), "TIR (lo que rinde) de 12%")
        self.assertEqual(evaluacion.limpiar("TIR (tasa interna de retorno) de 12%"), "TIR de 12%")
        P = prompts.explicar(prompts.version("bono"), bono=True)
        self.assertIn('"tir"', P.RESUMEN)
        self.assertNotIn('"empresa"', P.RESUMEN)
        self.assertIn('"empresa"', prompts.explicar(prompts.version(False)).RESUMEN)


if __name__ == "__main__":
    unittest.main()
