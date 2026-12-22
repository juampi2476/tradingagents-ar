"""Agentes para bonos y letras, y comparador de renta fija (sin red)."""
import datetime as dt
import os
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import bonos, instrumentos as I, mapa_calor, renta_fija as RF

HOY = dt.date(2026, 12, 21)
PANEL = {"arg_bonds": {"AL30": {"c": 84000.0, "pct_change": 0.5, "v": 9e10}, "AL30D": {"c": 52.96, "pct_change": 0.3, "v": 1e6},
                       "GD30": {"c": 86000.0, "pct_change": 0.4, "v": 5e10}, "GD30D": {"c": 54.5, "pct_change": 0.2, "v": 1e6},
                       "GD35D": {"c": 72.0, "pct_change": -0.4, "v": 1e6}}}
CER = {"bonos": [{"ticker": "TZXM7", "precioArs": 240.6, "tirPorcentaje": 5.48, "fechaVencimiento": "2027-03-31", "volumen": 7e7},
                 {"ticker": "TZXD7", "precioArs": 295.8, "tirPorcentaje": 10.2, "fechaVencimiento": "2027-12-15", "volumen": 2e7}]}
LETRAS = {"letras": [
    {"ticker": "S29E7", "precioArs": 110.0, "tnaPorcentaje": 24.4, "teaPorcentaje": 27.53, "temPorcentaje": 2.05,
     "fechaVencimiento": "2027-01-29", "diasAlVencimiento": 39, "duracionAnios": 0.1, "monedaCupon": "ARS"},
    {"ticker": "T30A7", "precioArs": 130.0, "tnaPorcentaje": 26.0, "teaPorcentaje": 29.7, "temPorcentaje": 2.19,
     "fechaVencimiento": "2027-04-30", "diasAlVencimiento": 130, "duracionAnios": 0.35, "monedaCupon": "ARS"},
    {"ticker": "S16L7", "precioArs": 120.0, "tnaPorcentaje": 27.0, "teaPorcentaje": 31.34, "temPorcentaje": 2.3,
     "fechaVencimiento": "2027-07-16", "diasAlVencimiento": 207, "duracionAnios": 0.55, "monedaCupon": "ARS"}]}
REM = {"inflacion": 0.22, "tc": 1900.0, "fecha": "2026-12-04"}
TASAS = {"pf_tna": 0.25, "caucion_tna": 0.23, "caucion_efectiva": 0.258, "caucion_plazo": 1}


def get(url, ttl=3):
    if "bonos-cer" in url:
        return CER
    if "letras" in url:
        return LETRAS
    if "historical/bonds/AL30D" in url:
        f = pd.bdate_range(end="2026-12-18", periods=200)
        c = 50 + np.cumsum(np.random.default_rng(2).normal(0, .2, 200))
        return [{"date": d.strftime("%Y-%m-%d"), "o": x, "h": x + .1, "l": x - .1, "c": x, "v": 1e6} for d, x in zip(f, c)]
    return None


def serie(valor):
    return pd.Series([valor], index=[pd.Timestamp("2026-12-18")])


class Base(unittest.TestCase):
    def setUp(self):
        self.p = [patch.object(bonos.mercado_ar, "_live", side_effect=lambda p: PANEL.get(p, {})),
                  patch.object(bonos.mercado_ar, "_get", side_effect=get),
                  patch.object(RF, "rem_actual", return_value={**REM, "informe": "2026-11", "fuente": "prueba",
                                                                 "desactualizado": False}),
                  patch.object(RF.mercado_ar, "tasas_hoy", return_value=TASAS),
                  patch.object(RF, "_hoy", return_value=HOY), patch.object(bonos, "AR", bonos.AR),
                  patch("tradingagents_ar.datos.macro.riesgo_pais", return_value=None),
                  patch("tradingagents_ar.datos.macro.dolar_historico",
                        side_effect=lambda c: serie({"bolsa": 1660.0, "mayorista": 1600.0}.get(c, 1600.0)))]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()


class Ficha(Base):
    def test_clasificar(self):
        self.assertEqual(RF.clasificar("al30d"), "soberano_usd")
        self.assertEqual(RF.clasificar("TZXD7"), "cer")
        self.assertEqual(RF.clasificar("T30A7"), "tasa_fija")
        self.assertIsNone(RF.clasificar("GGAL"))

    def test_soberano(self):
        f = RF.ficha("AL30")
        self.assertEqual((f["tipo"], f["moneda"]), ("soberano_usd", "USD"))
        self.assertEqual(f["par_ley"]["bonar"], "AL30")
        txt = RF.reporte(f)
        for x in ("TIR", "duration", "paridad", "ley argentina", "Flujo de fondos"):
            self.assertIn(x, txt)
        h = RF.historia("AL30")
        self.assertEqual(list(h.columns), ["Open", "High", "Low", "Close", "Volume"])
        self.assertGreater(len(h), 100)

    def test_cer_con_breakeven(self):
        f = RF.ficha("TZXD7")
        self.assertEqual(f["tasa_fija_comparable"]["ticker"], "S16L7")            # la de plazo más parecido
        self.assertAlmostEqual(f["inflacion_breakeven"], (1.3134 / 1.102 - 1) * 100, places=1)
        self.assertIn("breakeven", RF.reporte(f))
        pag = RF.fundamentos_pagina(f)
        self.assertTrue(all("texto" in m for m in pag["multiplos"]))

    def test_tasa_fija(self):
        f = RF.ficha("S29E7")
        self.assertEqual(f["plazo_fijo_tna"], 25.0)
        self.assertEqual(f["cer_comparable"]["ticker"], "TZXM7")
        txt = RF.reporte(f)
        self.assertIn("TEA 27.53", txt)
        self.assertIn("Tasa real esperada", txt)

    def test_instrumento_bono(self):
        b = I.resolver("AL30D", "bono")
        self.assertEqual((b.ticker, b.tipo, b.moneda, b.yahoo_local), ("AL30", "bono", "USD", None))
        self.assertTrue(b.es_bono)
        self.assertEqual(I.resolver("TZXD7", "bono").moneda, "ARS")


class Comparador(Base):
    def test_ordena_y_convierte(self):
        c = RF.comparador()
        self.assertEqual([p["dias"] for p in c["plazos"]], list(RF.PLAZOS))
        self.assertAlmostEqual(c["devaluacion_esperada_12m"], (1900 / 1600 - 1) * 100, delta=0.06)   # contra el mayorista
        p90 = next(p for p in c["plazos"] if p["dias"] == 90)
        ars = [o["ars"] for o in p90["opciones"]]
        self.assertEqual(ars, sorted(ars, reverse=True))
        nombres = [o["que"] for o in p90["opciones"]]
        self.assertTrue(any(n.startswith("Plazo fijo") for n in nombres))
        self.assertTrue(any(n.startswith("Bono en dólares GD30") for n in nombres))
        e = p90["empate_dolar"]
        gd30 = next(o for o in p90["opciones"] if o["que"].startswith("Bono en dólares"))
        pact = max((o for o in p90["opciones"] if o["tipo"] == "pactada"), key=lambda o: o["ars"])
        self.assertAlmostEqual((1 + gd30["usd"] / 100) * (1 + e["devaluacion"] / 100), 1 + pact["ars"] / 100, places=2)
        dolar = next(o for o in p90["opciones"] if o["que"] == "Dólar MEP quieto")
        self.assertEqual(dolar["usd"], 0.0)
        p30 = next(p for p in c["plazos"] if p["dias"] == 30)
        self.assertFalse(any(o["que"].startswith("CER") for o in p30["opciones"]))      # CER de menos de 2 meses: no
        pf = next(o for o in p90["opciones"] if o["que"].startswith("Plazo fijo"))
        self.assertAlmostEqual(pf["usd"], ((1 + pf["ars"] / 100) / (1900 / 1600) - 1) * 100, places=0)


class Rem(unittest.TestCase):
    def test_lee_la_planilla_del_bcra(self):
        import io
        from openpyxl import Workbook
        wb = Workbook()
        h = wb.active
        h.append(["Relevamiento de Expectativas de Mercado"])
        h.append(["Variable", "Período", "Referencia", "Mediana", "Promedio"])
        h.append(["Precios minoristas (IPC nivel general-Nacional; INDEC)", "dic-26", "var. % mensual", 1.8, 1.9])
        h.append([None, "próx. 12 meses", "var. % i.a.; nov-27", 23.5, 23.9])
        h.append(["Precios minoristas (IPC núcleo-Nacional; INDEC)", "próx. 12 meses", "var. % i.a.; nov-27", 22.0, 22.1])
        h.append(["Tipo de cambio nominal", "dic-26", "$/USD", 1600, 1610])
        h.append([None, "próx. 12 meses", "$/USD; nov-27", 2010, 2000])
        b = io.BytesIO()
        wb.save(b)
        d = RF.leer_planilla_rem(b.getvalue())
        self.assertAlmostEqual(d["inflacion"], 0.235)
        self.assertEqual(d["inflacion_ref"], "2027-11-01")
        self.assertEqual((d["tc"], d["tc_ref"]), (2010.0, "2027-11-01"))
        self.assertIsNone(RF.leer_planilla_rem(b"no es un excel"))

    def test_lee_el_formato_real_del_bcra(self):
        """Formato de la planilla real (informe de noviembre de 2026): un título por bloque en una fila sola,
        después 'Período | Referencia | Mediana ...' y las filas de datos."""
        import io
        from openpyxl import Workbook
        wb = Workbook()
        h = wb.active
        for fila in (["Relevamiento de Expectativas de Mercado (REM) - noviembre 2026"], [],
                     ["Precios minoristas (IPC nivel general-Nacional; INDEC)"],
                     ["Período", "Referencia", "Mediana", "Promedio", "Desvío"],
                     ["dic-26", "var. % mensual", 2.0, 2.0, 0.2],
                     ["próx. 12 meses", "var. % i.a.; nov-27", 23.5, 23.6, 2.7],
                     ["Precios minoristas (IPC núcleo-Nacional; INDEC)"],
                     ["Período", "Referencia", "Mediana", "Promedio", "Desvío"],
                     ["próx. 12 meses", "var. % i.a.; nov-27", 22.33, 22.8, 2.9],
                     ["Tasa de interés (BADLAR)"],
                     ["Período", "Referencia", "Mediana", "Promedio", "Desvío"],
                     ["próx. 12 meses", "TNA; %; nov-27", 26, 26.1, 5.7],
                     ["Tipo de cambio nominal"],
                     ["Período", "Referencia", "Mediana", "Promedio", "Desvío"],
                     ["próx. 12 meses", "$/USD; nov-27", 2008.26, 2011.9, 145.9]):
            h.append(fila)
        b = io.BytesIO()
        wb.save(b)
        d = RF.leer_planilla_rem(b.getvalue())
        self.assertAlmostEqual(d["inflacion"], 0.235)
        self.assertEqual(d["inflacion_ref"], "2027-11-01")
        self.assertEqual((d["tc"], d["tc_ref"]), (2008.26, "2027-11-01"))

    def test_si_el_bcra_falla_usa_argentinadatos_y_dice_por_que(self):
        with patch.object(RF, "_hoy", return_value=dt.date(2031, 3, 9)), \
             patch.object(RF, "_rem_bcra", return_value={"error": "2031-02: HTTP 403"}), \
             patch.object(RF, "_rem_argentinadatos", return_value={"informe": "2031-01", "inflacion": .2, "fuente": "AD"}):
            d = RF.rem_actual()
        self.assertEqual((d["informe"], d["error_bcra"]), ("2031-01", "2031-02: HTTP 403"))
        with patch.object(RF, "_hoy", return_value=dt.date(2031, 3, 10)), \
             patch.object(RF, "_rem_bcra", return_value={"informe": "2031-02", "inflacion": .21, "tc": 3000}):
            d = RF.rem_actual()
        self.assertEqual(d["informe"], "2031-02")
        self.assertNotIn("error_bcra", d)

    def test_avisa_si_esta_desactualizado(self):
        with patch.object(RF, "_hoy", return_value=dt.date(2026, 12, 21)), \
             patch("tradingagents_ar.datos.cache.cacheado", side_effect=lambda c, f, ttl_horas=0: {"informe": "2026-10", "inflacion": .218}):
            self.assertTrue(RF.rem_actual()["desactualizado"])
        with patch.object(RF, "_hoy", return_value=dt.date(2026, 12, 21)), \
             patch("tradingagents_ar.datos.cache.cacheado", side_effect=lambda c, f, ttl_horas=0: {"informe": "2026-11", "inflacion": .235}):
            self.assertFalse(RF.rem_actual()["desactualizado"])


class Agentes(Base):
    def test_prompts_de_bonos(self):
        from tradingagents_ar.agentes import prompts as P
        v = P.version("bono")
        for nombre in ("ANALISTA_TECNICO", "ANALISTA_FUNDAMENTOS", "INVESTIGADOR_BAJISTA", "TRADER", "GESTOR"):
            txt = getattr(v, nombre)
            self.assertIn(P.CONTEXTO_RF, txt)
            self.assertNotIn(P.CONTEXTO_AR, txt)
        self.assertIn("{acciones}", v.TRADER)
        self.assertNotIn("CEDEARs o en activos locales", v.ANALISTA_MACRO)

    def test_analisis_completo_simulado(self):
        from tradingagents_ar.agentes.grafo import TradingAgentsAR
        from tradingagents_ar.datos import macro, noticias
        sist = []
        from tradingagents_ar import llm as L
        orig = L.LLM.chat

        def espia(self, s, *a, **k):
            sist.append(s)
            return orig(self, s, *a, **k)
        with patch.object(noticias, "noticias_activo", return_value="n"), patch.object(noticias, "noticias_global", return_value="g"), \
             patch.object(noticias, "noticias_mercado_local", return_value="l"), patch.object(noticias, "lista", return_value=[]), \
             patch.object(macro, "reporte_macro", return_value="MACRO"), patch.object(L.LLM, "chat", espia):
            for tk in ("AL30", "S29E7"):          # con serie de precios y sin serie
                sist.clear()
                r = TradingAgentsAR("mock", verbose=False).decidir(tk, "2026-12-21", "bono", incluir_paquete=True)
                self.assertEqual(r["tipo"], "bono")
                self.assertIn(r["decision"]["decision"], ("COMPRAR", "MANTENER", "VENDER"))
                self.assertTrue(all("BONO o LETRA" in s for s in sist), tk)
                paq = r["paquete"]
                self.assertEqual(paq["fundamentos"]["pais"], "Argentina")
                self.assertIsNotNone(paq["resumen"]["ultimo"])
            self.assertEqual(paq["instrumento"]["moneda"], "ARS")


@unittest.skipUnless(os.getenv("DATABASE_URL") == "sqlite-local" and os.getenv("TA_SIN_PRECALENTAR") == "1"
                     and os.getenv("SQLITE_PATH"), "Requiere DB SQLite aislada")
class Rutas(Base):
    def test_detectar_y_comparador(self):
        from fastapi.testclient import TestClient
        import app as A
        self.assertEqual(A._detectar_tipo("AL30"), "bono")
        self.assertEqual(A._detectar_tipo("T30A7"), "bono")
        self.assertIsNone(A._detectar_tipo("GGAL"))
        mapa_calor._CACHE.clear()
        cli = TestClient(A.app)
        r = cli.get("/api/renta-fija/comparador")
        for _ in range(20):
            if r.status_code != 202:
                break
            r = cli.get("/api/renta-fija/comparador")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["plazos"]), 4)


if __name__ == "__main__":
    unittest.main()
