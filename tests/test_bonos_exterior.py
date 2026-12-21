"""Bonos (TIR, duration, paridad, CER, mapa de calor) y análisis de activos del exterior (sin red)."""
import datetime as dt
import os
import unittest
from unittest.mock import patch

from tradingagents_ar import bonos as B
from tradingagents_ar import instrumentos as I
from tradingagents_ar import mapa_calor

PANEL_BONOS = {
    "AL30": {"c": 84000.0, "pct_change": 0.5, "v": 9e10}, "AL30D": {"c": 52.96, "pct_change": 0.3, "v": 1e6},
    "AL30C": {"c": 52.5, "pct_change": 0.2, "v": 1e5}, "GD30": {"c": 86000.0, "pct_change": 0.4, "v": 5e10},
    "GD30D": {"c": 54.5, "pct_change": 0.2, "v": 1e6}, "GD35D": {"c": 72.0, "pct_change": -0.4, "v": 1e6},
    "GD35": {"c": 114000.0, "pct_change": -0.1, "v": 3e10}, "TZXD7": {"c": 295.8, "pct_change": 0.1, "v": 2e7},
    "TZV27": {"c": 1500.0, "pct_change": 0.0, "v": 1e6}, "PBA27": {"c": 100.0, "pct_change": 1.0, "v": 5e6},
    "BPOA7": {"c": 150000.0, "pct_change": 0.2, "v": 4e6}, "TMF27": {"c": 110.0, "pct_change": 0.3, "v": 3e6},
}
PANEL_LETRAS = {"S30E7": {"c": 101.2, "pct_change": 0.05, "v": 8e9}}
CER = {"bonos": [
    {"ticker": "TZXD7", "precioArs": 295.8, "tirPorcentaje": 10.2, "fechaVencimiento": "2027-12-15", "volumen": 2e7},
    {"ticker": "TX31", "precioArs": 1442, "tirPorcentaje": 14.14, "fechaVencimiento": "2031-12-01", "volumen": 5e4},
    {"ticker": "DICP", "precioArs": 49680, "tirPorcentaje": 12.57, "fechaVencimiento": "2034-01-02", "volumen": 1950},
    {"ticker": "DICPD", "precioArs": 30.15, "tirPorcentaje": 0, "fechaVencimiento": "2034-01-02", "volumen": 0},
    {"ticker": "VENCIDO", "precioArs": 1, "tirPorcentaje": 5, "fechaVencimiento": "2020-01-01", "volumen": 1}]}


def vivo(panel):
    return {"arg_bonds": PANEL_BONOS, "arg_notes": PANEL_LETRAS}.get(panel, {})


class Soberanos(unittest.TestCase):
    def test_amortizan_todo_el_capital(self):
        for serie in B.CUPONES:
            self.assertAlmostEqual(sum(f["amortizacion"] for f in B.flujos(serie)), 100.0, places=6, msg=serie)

    def test_coincide_con_un_dato_publicado(self):
        # AL30 en julio de 2024 (Puente): TIR 12,44 %, duration modificada 2,69, paridad 72,32 %, valor técnico 96,03
        m = B.metricas("AL30", 72.32 * 96.03 / 100, dt.date(2024, 7, 22))
        self.assertAlmostEqual(m["tir"], 12.44, delta=0.1)
        self.assertAlmostEqual(m["duration"], 2.69, delta=0.02)
        self.assertAlmostEqual(m["paridad"], 72.32, delta=0.1)
        self.assertAlmostEqual(m["valor_tecnico"], 96.03, delta=0.02)

    def test_coincide_con_referencias_independientes(self):
        # Puente, diciembre 2026 (paridad y valor técnico publicados -> precio; TIR y duration publicadas)
        for tk, paridad, tecnico, tir, dur in [("AE38", 71.93, 102.26, 13.13, 3.86), ("GD46", 70.53, 92.61, 10.63, 5.62),
                                               ("GD30", 87.57, 64.22, 9.52, 1.60)]:
            m = B.metricas(tk, paridad / 100 * tecnico, dt.date(2026, 12, 21))
            self.assertAlmostEqual(m["valor_tecnico"], tecnico, delta=0.01, msg=tk)
            self.assertAlmostEqual(m["paridad"], paridad, delta=0.1, msg=tk)
            self.assertAlmostEqual(m["tir"], tir, delta=0.15, msg=tk)
            self.assertAlmostEqual(m["duration"], dur, delta=0.02, msg=tk)

    def test_hoy(self):
        m = B.metricas("AL30", 52.96, dt.date(2026, 12, 21))
        self.assertEqual(m["residual"], 64.0)
        self.assertEqual(m["cupon"], 0.75)
        self.assertEqual(m["proximo_pago"]["fecha"], "2027-01-09")
        self.assertAlmostEqual(m["proximo_pago"]["total"], 8.24, places=2)
        self.assertTrue(5 < m["tir"] < 25)
        self.assertLess(m["duration"], m["macaulay"])
        # más barato = más TIR
        self.assertGreater(B.metricas("AL30", 50, dt.date(2026, 12, 21))["tir"], m["tir"])

    def test_casos_invalidos(self):
        self.assertIsNone(B.metricas("XX99", 50))
        self.assertIsNone(B.metricas("AL30", 0))
        self.assertIsNone(B.metricas("AL30", 50, dt.date(2031, 1, 1)))      # ya venció

    def test_panel(self):
        with patch.object(B.mercado_ar, "_live", side_effect=vivo), \
             patch.object(B.mercado_ar, "_get", return_value=CER), \
             patch("tradingagents_ar.datos.macro.riesgo_pais", return_value=None):
            p = B.panel(dt.date(2026, 12, 21))
        self.assertEqual([m["ticker"] for m in p["soberanos"]], ["GD30", "GD35", "AL30"])
        al30 = next(m for m in p["soberanos"] if m["ticker"] == "AL30")
        self.assertAlmostEqual(al30["mep_implicito"], 84000 / 52.96, places=1)
        self.assertEqual(p["pares_ley"][0]["serie"], "2030")
        self.assertEqual([b["ticker"] for b in p["cer"]], ["TZXD7", "TX31", "DICP"])
        self.assertIsNotNone(p["cer"][0]["duration"])                          # cero cupón
        self.assertIsNone(p["cer"][1]["duration"])                             # con cupones: no se estima


class MapaBonos(unittest.TestCase):
    def test_sectores(self):
        cer = {"TX31"}
        self.assertEqual(B.sector_bono("GD30", cer), "Soberanos USD · ley NY")
        self.assertEqual(B.sector_bono("AL30", cer), "Soberanos USD · ley argentina")
        self.assertEqual(B.sector_bono("TZXD7", cer), "Ajustan por CER")
        self.assertEqual(B.sector_bono("TZV27", cer), "Dólar linked")
        self.assertEqual(B.sector_bono("TMF27", cer), "Tasa variable (TAMAR)")
        self.assertEqual(B.sector_bono("BPOA7", cer), "BOPREAL (BCRA)")
        self.assertEqual(B.sector_bono("S30E7", cer), "Tasa fija (LECAP / BONCAP)")
        self.assertEqual(B.sector_bono("PBA27", cer), "Provinciales")
        self.assertEqual(B.sector_bono("D29E7", cer), "Dólar linked")
        self.assertEqual(B.sector_bono("AO27", cer), "Otros soberanos en dólares")
        self.assertEqual(B.sector_bono("DICP", cer), "Ajustan por CER")

    def test_mapa_sin_especies_en_dolares(self):
        mapa_calor._CACHE.clear()
        with patch.object(B.mercado_ar, "_live", side_effect=vivo), patch.object(B.mercado_ar, "_get", return_value=CER):
            r = mapa_calor.calcular("bonos", "1D")
        tks = {f["ticker"] for f in r["filas"]}
        self.assertIn("AL30", tks)
        self.assertIn("S30E7", tks)
        self.assertNotIn("AL30D", tks)
        self.assertNotIn("AL30C", tks)
        self.assertEqual(r["moneda"], "ARS")
        self.assertEqual(r["filas"][0]["ticker"], "AL30")                     # el más operado primero


class Exterior(unittest.TestCase):
    def test_resolver(self):
        btc = I.resolver("btc", "exterior")
        self.assertEqual((btc.ticker, btc.tipo, btc.yahoo_local, btc.yahoo_externo, btc.moneda),
                         ("BTC-USD", "exterior", "BTC-USD", None, "USD"))
        self.assertTrue(btc.es_exterior)
        self.assertEqual(I.resolver("PETR4.SA", "exterior").moneda, "BRL")
        self.assertEqual(I.resolver("7203.T", "exterior").moneda, "JPY")
        self.assertEqual(I.resolver("SAP.DE", "exterior").moneda, "EUR")
        self.assertEqual(I.resolver("BRK.B", "exterior").ticker, "BRK-B")
        self.assertNotEqual(I.resolver("NVDA", "exterior").nombre_busqueda, "NVDA")
        # lo de BYMA no cambia
        self.assertEqual(I.resolver("AAPL").tipo, "cedear")
        self.assertEqual(I.resolver("GGAL").tipo, "local")
        self.assertEqual(I.resolver("AAPL").moneda, "ARS")

    def test_nota_exterior(self):
        from tradingagents_ar.agentes import grafo
        with patch("tradingagents_ar.mercado_ar._live", return_value={"PLTR": {"c": 1}}):
            self.assertIn("CEDEAR PLTR", grafo._nota_exterior(I.resolver("PLTR", "exterior")))
            self.assertIn("cripto", grafo._nota_exterior(I.resolver("ETH", "exterior")))
            self.assertIn("broker del exterior", grafo._nota_exterior(I.resolver("PETR4.SA", "exterior")))


class ExteriorSinSesgoArgentino(unittest.TestCase):
    def test_prompts(self):
        from tradingagents_ar.agentes import prompts as P
        ar, ext = P.version(False), P.version(True)
        self.assertEqual(ar.TRADER, P.TRADER)                           # lo argentino no cambia
        for nombre in ("ANALISTA_TECNICO", "ANALISTA_FUNDAMENTOS", "ANALISTA_NOTICIAS", "ANALISTA_MACRO",
                       "INVESTIGADOR_ALCISTA", "INVESTIGADOR_BAJISTA", "FACILITADOR", "TRADER", "GESTOR"):
            txt = getattr(ext, nombre)
            self.assertNotIn(P.CONTEXTO_AR, txt, nombre)
            self.assertNotIn("BYMA", txt, nombre)
            self.assertIn(P.CONTEXTO_EXT, txt, nombre)
        self.assertIn("{acciones}", ext.TRADER)
        self.assertIn("```json```", ext.GESTOR)
        self.assertNotIn("BYMA", ext.RIESGO["conservador"])

    def test_costos_del_backtest(self):
        from tradingagents_ar import backtest
        from tradingagents_ar.config import CONFIG
        self.assertAlmostEqual(backtest.costo_fraccion(I.resolver("NOW", "exterior"), 100), CONFIG["costo_exterior_acciones"])
        self.assertAlmostEqual(backtest.costo_fraccion(I.resolver("BTC", "exterior"), 100), CONFIG["costo_exterior_cripto"])
        self.assertGreater(backtest.costo_fraccion(I.resolver("AAPL"), 100), 0.006)     # BYMA: comisión + IVA + derechos

    def test_moneda_en_mail_y_seguimiento(self):
        from tradingagents_ar import reporte_mail, seguimiento
        res = {"ticker": "NOW", "tipo": "exterior", "fecha": "2026-12-21",
               "decision": {"decision": "COMPRAR", "exposicion": .5, "stop_loss_pct": 8, "take_profit_pct": 15,
                            "horizonte_dias": 30, "confianza": .6, "resumen": "x"},
               "paquete": {"instrumento": {"ticker": "NOW", "tipo": "exterior", "nombre": "ServiceNow", "moneda": "USD"},
                           "resumen": {"ultimo": 900.0, "var_1d": 1.0}}}
        _, cuerpo = reporte_mail.armar(res)
        self.assertIn("US$ 900", cuerpo)
        av = seguimiento.avance({"fecha": "2026-12-01", "decision": "COMPRAR", "precio": 800.0, "stop": 8, "objetivo": 15}, res)
        self.assertIn("en dólares", av["texto"])
        self.assertIn("US$ 800", av["texto"])
        self.assertNotIn("en pesos", av["texto"])


@unittest.skipUnless(os.getenv("DATABASE_URL") == "sqlite-local" and os.getenv("TA_SIN_PRECALENTAR") == "1"
                     and os.getenv("SQLITE_PATH"), "Requiere DB SQLite aislada")
class Rutas(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import app as A
        self.A, self.cli = A, TestClient(A.app)
        mapa_calor._CACHE.clear()

    def test_detectar_tipo(self):
        paneles = {"arg_cedears": {"PLTR": {}}, "arg_stocks": {"AGRO": {}}}
        with patch("tradingagents_ar.mercado_ar._live", side_effect=lambda p: paneles.get(p, {})):
            d = self.A._detectar_tipo
            self.assertIsNone(d("AAPL"))            # CEDEAR conocido
            self.assertIsNone(d("PLTR"))            # tiene CEDEAR en BYMA: se analiza en pesos
            self.assertIsNone(d("AGRO"))            # acción de BYMA
            self.assertIsNone(d("DLR/ENE27"))       # futuro
            self.assertEqual(d("NOW"), "exterior")  # S&P 500 sin CEDEAR en el panel
            self.assertEqual(d("BTC"), "exterior")
            self.assertEqual(d("PETR4.SA"), "exterior")
            self.assertIsNone(d("ZZZQ"))            # desconocido: como siempre

    def test_bonos_http(self):
        with patch.object(B, "obtener", return_value={"soberanos": [{"ticker": "GD30"}], "cer": []}):
            r = self.cli.get("/api/bonos")
            for _ in range(20):
                if r.status_code != 202:
                    break
                r = self.cli.get("/api/bonos")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["soberanos"][0]["ticker"], "GD30")

    def test_bonos_no_en_ranking_ni_screener(self):
        self.assertEqual(self.cli.get("/api/ranking?universo=bonos").status_code, 400)

    def test_analizar_acepta_exterior(self):
        r = self.cli.post("/api/analizar", json={"ticker": "PLTR", "tipo": "raro", "email": "a@b.co"})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
