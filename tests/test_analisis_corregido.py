"""Errores del análisis encontrados el 23/12/2026 en los informes reales: que no vuelvan."""
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import instrumentos as I
from tradingagents_ar import seguimiento
from tradingagents_ar.agentes import decision as D
from tradingagents_ar.agentes import grafo, prompts
from tradingagents_ar.datos import contexto, fundamentales, macro, mercado, noticias, paquete


def serie(n=420, fin="2026-12-21", base=100.0, paso=.05, freq="B"):
    idx = pd.date_range(end=fin, periods=n, freq=freq)
    c = base + np.arange(n) * paso + np.sin(np.arange(n) / 5)
    return pd.DataFrame({"Open": c, "High": c + 1, "Low": c - 1, "Close": c, "Volume": 1000.0}, index=idx)


def correr(tk, bases):
    """Análisis completo sin red ni IA. Devuelve (resultado, [(consigna, pedido)])."""
    vistos, chat = [], grafo.LLM.chat

    def espia(s, sis, usr, *a, **k):
        vistos.append((sis, usr))
        return chat(s, sis, usr, *a, **k)
    with patch.object(mercado, "precios", side_effect=lambda t, h, d=400: serie(min(1500, d), base=bases.get(t, 100.0))), \
         patch.object(mercado, "serie_ccl", return_value=pd.Series(1700.0, index=pd.date_range(end="2026-12-21", periods=900))), \
         patch.object(macro, "reporte_macro", return_value="MACRO"), patch.object(contexto, "expectativas_rem", return_value="REM"), \
         patch.object(noticias, "lista", return_value=[]), patch.object(noticias, "_resumenes_yahoo", return_value=[]), \
         patch.object(noticias, "_buscar", return_value=[]), patch.object(grafo.LLM, "chat", espia), \
         patch.object(grafo, "_mock_accion", return_value="COMPRAR"):
        r = grafo.TradingAgentsAR("mock", verbose=False).decidir(tk, "2026-12-21")
        r["_local"] = mercado.precios(f"{tk}.BA", "").Close.iloc[-1]
    return r, vistos


class Clasificar(unittest.TestCase):
    def test_todo_cedear_mira_nueva_york(self):
        with patch("tradingagents_ar.mercado_ar._live", side_effect=lambda p: {"arg_cedears": {"IBIT": {}, "MU": {}, "ZZT": {}}, "arg_stocks": {"AGRO": {}}}[p]):
            for t in ("IBIT", "MU", "ZZT"):
                for tipo in (None, "", "local", "cedear"):       # los seguimientos viejos quedaron guardados como "local"
                    i = I.resolver_analisis(t, tipo)
                    self.assertEqual((i.tipo, i.yahoo_externo), ("cedear", t))
            self.assertEqual(I.resolver_analisis("AGRO").tipo, "local")
            self.assertEqual(I.resolver_analisis("GGAL").yahoo_externo, "GGAL")
            self.assertEqual(I.resolver_analisis("ALUA").tipo, "local")
            self.assertEqual(I.resolver_analisis("DLR/ENE27").tipo, "futuro")
            self.assertEqual(I.resolver_analisis("DISN").yahoo_externo, "DIS")

    def test_sin_panel_usa_las_listas(self):
        with patch("tradingagents_ar.mercado_ar._live", return_value={}):
            self.assertEqual(I.resolver_analisis("IBIT").tipo, "cedear")

    def test_el_motor_no_cambia(self):
        self.assertEqual(I.resolver("IBIT").tipo, "local")        # resolver() lo usan la cartera y el quant

    def test_ibit_es_bitcoin(self):
        self.assertEqual(contexto.serie_de_fondo(I.resolver_analisis("IBIT", "cedear"))[0], "BTC-USD")


class RendimientoEnDolares(unittest.TestCase):
    def test_cuenta_ruedas_y_no_dias(self):
        loc = serie()
        ccl = pd.Series(1700.0 + np.arange(700), index=pd.date_range(end="2026-12-21", periods=700))   # con fines de semana
        with patch.object(mercado, "serie_ccl", return_value=ccl):
            u = mercado.serie_en_usd(loc, "2026-12-21")
        self.assertEqual(list(u.index), list(loc.index))
        a, b = loc.index[-1], loc.index[-21]
        self.assertAlmostEqual(u.pct_change(20).iloc[-1], (loc.Close[a] / ccl[a]) / (loc.Close[b] / ccl[b]) - 1)


class Descargas(unittest.TestCase):
    def test_no_usa_la_descarga_que_mezcla_activos(self):
        import yfinance as yf

        class T:
            def __init__(self, t): self.t = t
            def history(self, **k):
                d = serie(40, base=ord(self.t[0]))
                return d.set_axis(d.index.tz_localize("America/New_York"))
        with patch.object(yf, "download", side_effect=AssertionError), patch.object(yf, "Ticker", T), \
             patch.object(mercado, "cacheado", side_effect=lambda c, f, *a, **k: f()):
            self.assertNotEqual(mercado.precios("AAA", "2026-12-21").Close.iloc[-1], mercado.precios("ZZZ", "2026-12-21").Close.iloc[-1])


class TodosConSuOriginal(unittest.TestCase):
    PANEL = {"AAPL": {"c": 30120}, "AAPLD": {"c": 18.11}, "BA": {"c": 11810}, "BA.C": {"c": 20600}, "BAC": {"c": 6.73}, "DISN": {"c": 19720},
             "PETR3": {"c": 14390}, "AMD": {"c": 84475}, "ANT": {"c": 17860}, "META": {"c": 53400}, "XROX": {"c": 2090}}

    def r(self, t, tipo=None):
        with patch("tradingagents_ar.mercado_ar._live", side_effect=lambda p: self.PANEL if p == "arg_cedears" else {"AGRO": {}}):
            i = I.resolver_analisis(t, tipo)
            return i.ticker, i.tipo, i.yahoo_externo

    def test_equivalencias(self):
        self.assertEqual(self.r("BA"), ("BA", "cedear", "BA"))              # Boeing
        self.assertEqual(self.r("BA.C"), ("BA.C", "cedear", "BAC"))         # Bank of America
        self.assertEqual(self.r("BAC"), ("BA.C", "cedear", "BAC"))
        self.assertEqual(self.r("DIS"), ("DISN", "cedear", "DIS"))
        self.assertEqual(self.r("AAPLD"), ("AAPL", "cedear", "AAPL"))
        self.assertEqual(self.r("AMD"), ("AMD", "cedear", "AMD"))
        self.assertEqual(self.r("PETR3")[2], "PETR3.SA")
        self.assertEqual(self.r("XROX")[2], "XRX")
        self.assertEqual(self.r("AGRO")[1], "local")                         # Agrometal, no Adecoagro

    def test_brasil_en_dolares(self):
        def p(t, h, d=400):
            return serie(60, base=5.0, paso=0) if t == "BRL=X" else serie(60, base=50.0, paso=0)
        with patch.object(mercado, "precios", side_effect=p):
            x = mercado.precios_usd("PETR3.SA", "2026-12-21")
        self.assertAlmostEqual(x.Close.iloc[-1], serie(60, base=50.0, paso=0).Close.iloc[-1] / serie(60, base=5.0, paso=0).Close.iloc[-1])

    def test_un_cedear_nunca_se_analiza_con_byma(self):
        i = I.Instrumento("RARO", "cedear", "RARO.BA", "RARO", None, "RARO")
        with patch.object(mercado, "precios", side_effect=lambda t, h, d=400: serie() if t == "RARO.BA" else pd.DataFrame()):
            with self.assertRaisesRegex(ValueError, "original"):
                mercado.senales_de(i, "2026-12-21")

    def test_recien_listado_y_sin_serie_en_byma(self):
        i = I.Instrumento("ANT", "cedear", "ANT.BA", "ANT", None, "ANT")
        with patch.object(mercado, "precios", side_effect=lambda t, h, d=400: serie(15) if t == "ANT" else pd.DataFrame()):
            df, sim, _ = mercado.senales_de(i, "2026-12-21")
        self.assertIn("solo 15 ruedas", mercado.reporte_tecnico(df, "ANT"))
        with patch("tradingagents_ar.mercado_ar._live", return_value=self.PANEL):
            self.assertAlmostEqual(mercado.factor_pesos(pd.DataFrame(), df, "ANT"), 17860 / df.Close.iloc[-1])


class DecisionCoherente(unittest.TestCase):
    def d(self, dec, sube, lat, baja):
        from tradingagents_ar.agentes import decision
        i = I.Instrumento("AAPL", "cedear", "AAPL.BA", "AAPL", 20, "Apple")
        return decision.armar({"corto_plazo": {"decision": dec, "razon": "x"}, "largo_plazo": {"decision": "COMPRAR"}, "confianza": 0.9,
                               "escenarios": {"sube": sube, "lateral": lat, "baja": baja}, "entrada": 100, "stop": 90, "objetivo": 130,
                               "exposicion": 0.2, "horizonte_dias": 1, "resumen": "r"}, i, 100.0, 2.0)

    def test_vender_y_comprar_piden_lo_mismo(self):
        for dec, malo, bueno in (("VENDER", (0.35, 0.35, 0.3), (0.2, 0.25, 0.55)), ("COMPRAR", (0.3, 0.35, 0.35), (0.55, 0.25, 0.2))):
            m, b = self.d(dec, *malo), self.d(dec, *bueno)
            self.assertEqual((m["decision"], m["corto_plazo"]["decision"]), ("MANTENER", "MANTENER"))
            self.assertIn("proponía " + dec, m["controles"][0])
            self.assertEqual((b["decision"], b["confianza"]), (dec, 0.55))
            self.assertEqual(m["largo_plazo"]["decision"], "COMPRAR")

    def test_sin_escenarios_sigue_andando(self):
        from tradingagents_ar.agentes import decision
        i = I.Instrumento("AAPL", "cedear", "AAPL.BA", "AAPL", 20, "Apple")
        r = decision.armar({"corto_plazo": {"decision": "VENDER"}, "confianza": 0.7}, i, 100.0, 2.0)
        self.assertEqual((r["decision"], r["confianza"], r["horizonte_dias"]), ("VENDER", 0.7, 20))


class DecisionPorProbabilidades(unittest.TestCase):
    i = I.Instrumento("AAPL", "cedear", "AAPL.BA", "AAPL", 20, "Apple")

    def j(self, s, l, b, **k):
        return {"escenarios": {"sube": s, "lateral": l, "baja": b}, "escenarios_largo": {"sube": .6, "lateral": .2, "baja": .2},
                "corto_plazo": {"razon": "c"}, "largo_plazo": {"razon": "l"}, "entrada": 100, "stop": 92, "objetivo": 125, "exposicion": .1,
                "resumen": f"s{s}", **k}

    def test_la_misma_vara_para_los_dos_lados(self):
        for a in range(0, 101, 5):
            for b in range(0, 101 - a, 5):
                e = {"sube": a / 100, "lateral": (100 - a - b) / 100, "baja": b / 100}
                x, y = D.regla(e), D.regla({**e, "sube": e["baja"], "baja": e["sube"]})
                self.assertEqual({"COMPRAR": "VENDER", "VENDER": "COMPRAR"}.get(x[0], x[0]), y[0])
                self.assertEqual({"alcista": "bajista", "bajista": "alcista"}.get(x[1], x[1]), y[1])

    def test_promedia_y_avisa_si_no_coinciden(self):
        d = D.combinar([self.j(.6, .25, .15), self.j(.55, .25, .2), self.j(.35, .4, .25)], self.i, 100.0, 2.0)
        self.assertEqual((d["decision"], d["escenarios"], d["acuerdo"]), ("COMPRAR", {"sube": .5, "lateral": .3, "baja": .2}, {"iguales": 2, "total": 3}))
        self.assertIn("2 dieron COMPRAR", d["controles"][0])
        self.assertEqual((d["resumen"], d["largo_plazo"]["decision"]), ("s0.55", "COMPRAR"))

    def test_sesgo_y_precio_de_espera(self):
        d = D.combinar([self.j(.45, .4, .15, objetivo=112)], self.i, 100.0, 2.0)
        self.assertEqual((D.titulo(d), d["exposicion"]), ("MANTENER · sesgo alcista", 0.0))
        e = d["espera"]
        self.assertTrue(92 < e < 100)
        gana, pierde = (112 / e - 1) * 100 - 1.2, (1 - 92 / e) * 100 + 1.2
        self.assertAlmostEqual(gana / pierde, 1.5, places=2)
        self.assertEqual(D.titulo(D.combinar([self.j(.35, .35, .3)], self.i, 100.0, 2.0)), "MANTENER")

    def test_respuestas_ilegibles(self):
        self.assertIsNone(D.combinar([{}, {"escenarios": {"sube": "x"}}], self.i, 100.0, 2.0))
        self.assertEqual(D.combinar([{}, self.j(60, 25, 15)], self.i, 100.0, 2.0)["decision"], "COMPRAR")      # en porcentaje también vale

    def test_vara(self):
        c = serie(1500, paso=0.0).Close * (1 + pd.Series(np.random.default_rng(1).normal(0, .02, 1500), index=serie(1500).index))
        v = contexto.vara(c.tail(260), c)
        self.assertAlmostEqual(sum(v["historia"].values()), 1, places=2)
        self.assertGreater(v["umbral"], 2)
        self.assertIn("SUBE si gana más de", contexto.texto_vara(v))
        self.assertIsNone(contexto.vara(None)["historia"])

    def test_pedido_muy_largo_se_acorta(self):
        """AL30 24/12/2026: Groq rechazó el último paso (límite 8000, pedido 12928) y el análisis entero se perdía."""
        from tradingagents_ar import llm
        c, vistos = llm.LLM("mock"), []

        def llamar(prov, modelo, sistema, usuario, profundo):
            vistos.append(len(usuario))
            if len(sistema) + len(usuario) > 32000:
                raise RuntimeError("Error code: 413 - Request too large for model on tokens per minute (TPM): Limit 8000, Requested 12928, please reduce your message size")
            return usuario
        with patch.object(c, "_llamar", side_effect=llamar), patch.object(llm.time, "sleep"):
            r = c._con_reintentos("groq", "x", "s" * 8000, "INICIO" + "m" * 40000 + "FINAL", True)
        self.assertTrue(r.startswith("INICIO") and r.endswith("FINAL") and len(vistos) == 2)
        self.assertIsNone(llm._acortar("s", "u" * 9000, "rate limit exceeded"))

    def test_para_decidir_usa_un_modelo_grande(self):
        from tradingagents_ar import llm
        def chat(prov, modelo, sis, usr, prof, n=None):
            if modelo in ("gemini-3.8-flash", "gemini-3.1-pro-preview"):
                raise llm.ErrorModelo("quota")
            return modelo
        with patch.dict(llm._AGOTADOS, clear=True), patch.dict(llm._SIN_GRANDE_HASTA, clear=True), patch.object(llm, "configurado", lambda p: p in ("gemini", "mistral")), \
                patch.object(llm, "listar_modelos", return_value=[]), patch.dict("os.environ", {"TA_EVITAR_BASICOS": "si"}):
            c = llm.LLM("auto")
            with patch.object(c, "_con_reintentos", side_effect=chat):
                self.assertEqual(c.chat("", "", profundo=True), "mistral-large-latest")
                self.assertEqual(c.chat("", "", profundo=False), "gemini-3.5-flash-lite")
                self.assertNotIn("gemini", c._muertos)

    def test_sin_modelo_grande_no_da_vueltas(self):
        from tradingagents_ar import llm
        for m, chico in (("gemini-3.8-flash", False), ("gemini-3.1-pro-preview", False), ("gemini-3.5-flash-lite", True), ("gpt-6-mini", True),
                         ("mistral-large-latest", False), ("mistral-small-latest", True), ("llama-3.1-8b-instant", True), ("openai/gpt-oss-120b", False)):
            self.assertEqual(bool(llm.BASICO.search(m)), chico, m)
        vistos = []
        def chat(prov, modelo, sis, usr, prof, n=None):
            vistos.append(prov)
            if prov == "mistral":
                raise llm.ErrorProveedor("402")
            if llm.BASICO.search(modelo):
                return modelo
            raise llm.ErrorModelo("quota")
        with patch.dict(llm._AGOTADOS, clear=True), patch.dict(llm._SIN_GRANDE_HASTA, clear=True), \
                patch.object(llm, "configurado", lambda p: p in ("gemini", "mistral", "openrouter", "groq")), \
                patch.object(llm, "listar_modelos", return_value=[]), patch.dict("os.environ", {"TA_EVITAR_BASICOS": "si"}):
            c = llm.LLM("auto")
            with patch.object(c, "_con_reintentos", side_effect=chat):
                self.assertEqual([c.chat("", "", profundo=True) for _ in range(3)], ["gemini-3.5-flash-lite"] * 3)
        self.assertEqual((vistos.count("mistral"), "openrouter" in vistos), (1, False))

    def test_un_analisis_por_dia(self):
        from tradingagents_ar import seguimiento as S
        from tradingagents_ar.datos import cache
        guardado, n, px = {}, [], [100.0]
        def correr():
            n.append(1)
            return {"decision": {"decision": "MANTENER", "atr_pct": 2.0}, "n": len(n)}
        with patch.object(cache, "leer", lambda k, t: guardado.get(k)), patch.object(cache, "guardar", guardado.__setitem__), \
                patch.object(S, "_precio_byma", lambda t: px[0]), patch.object(mercado, "olvidar_precios") as olv, \
                patch("tradingagents_ar.mercado_ar._live", return_value={}):
            self.assertEqual([S._del_dia("AAPL", None, "2026-12-23", "rapido", correr)["n"] for _ in range(2)], [1, 1])
            px[0] = 103.0
            self.assertEqual(S._del_dia("AAPL", None, "2026-12-23", "rapido", correr)["n"], 2)
            self.assertTrue(olv.called)
            self.assertEqual(S._del_dia("AAPL", None, "2026-12-24", "rapido", correr)["n"], 3)


class ModeloSaturado(unittest.TestCase):
    def test_se_lo_espera_poco(self):
        from tradingagents_ar import llm
        vistos = []
        def llamar(s, prov, modelo, *a):
            vistos.append((modelo, llm._LIMITE.seg))
            if "lite" in modelo:
                return "ok"
            raise llm.ErrorHTTP(503, "high demand")
        with patch.dict(llm._AGOTADOS, clear=True), patch.dict(llm._SIN_GRANDE_HASTA, clear=True), patch.object(llm.time, "sleep"), \
                patch.object(llm, "configurado", lambda p: p == "gemini"), patch.object(llm.LLM, "_llamar", llamar), \
                patch.object(llm, "listar_modelos", return_value=["gemini-3.8-flash", "gemini-3.5-flash-lite"]), \
                patch.dict("os.environ", {"TA_EVITAR_BASICOS": "si"}):
            c = llm.LLM("auto")
            self.assertEqual([c.chat("", "", profundo=True) for _ in range(2)], ["ok", "ok"])
        self.assertEqual(vistos, [("gemini-3.8-flash", 60)] * 2 + [("gemini-3.5-flash-lite", 240)] * 2)


class BalancesDeLaSEC(unittest.TestCase):
    """Micron el 23/12/2026: Yahoo no tenía el trimestre cerrado el 3/12. Datos reales presentados a la SEC, en millones."""
    P = [("2025-08-29", "2025-11-27"), ("2025-08-29", "2026-02-26"), ("2025-11-28", "2026-02-26"), ("2025-08-29", "2026-05-28"),
         ("2026-02-27", "2026-05-28"), ("2025-08-29", "2026-09-03"), ("2026-09-04", "2026-12-03")]

    def h(self, vals):
        return [{"start": a, "end": b, "val": v * 1e6, "filed": b, "form": "10-Q"} for (a, b), v in zip(self.P, vals) if v is not None]

    def datos(self, tk, c):
        d = {"NetIncomeLoss": [5240, 19025, 13785, 47268, 28243, 84969, 47211],
             "RevenueFromContractWithCustomerExcludingAssessedTax": [13643, 37503, 23860, 78959, 41456, 133188, 63613],
             "OperatingIncomeLoss": [6136, 22271, 16135, 55589, 33318, 99340, 52763],
             "WeightedAverageNumberOfDilutedSharesOutstanding": [1138, 1140, 1142, 1142, 1145, 1143, 1146],
             "NetCashProvidedByUsedInOperatingActivities": [8411, 20314, None, 45702, None, 89675, 48248],
             "PaymentsToAcquirePropertyPlantAndEquipment": [5389, 11776, None, 19602, None, 30712, 13210]}
        if c == "StockholdersEquity":
            return [{"end": e, "val": v * 1e6, "filed": e, "form": "10-Q"} for e, v in
                    (("2025-11-27", 58806), ("2026-05-28", 100724), ("2026-09-03", 138378), ("2026-12-03", 184197))]
        return self.h(d[c]) if c in d else []

    def test_micron_da_lo_mismo_que_la_fuente_externa(self):
        from tradingagents_ar.datos import fundamentales as F, sec
        yahoo = pd.DataFrame({pd.Timestamp(c): v for c, v in {"2026-08-31": [54229e6, 37701e6], "2026-05-31": [41456e6, 28243e6],
                              "2026-02-28": [23860e6, 13785e6], "2025-11-30": [13643e6, 5240e6]}.items()}, index=["Total Revenue", "Net Income"])
        hoy = pd.Timestamp.today().normalize().strftime("%Y-%m-%d")
        px = pd.DataFrame({"Close": [769.32]}, index=[pd.Timestamp(hoy)])
        with patch.object(sec, "_cik", return_value="1"), patch.object(sec, "_concepto", side_effect=self.datos), \
                patch.object(F, "cacheado", side_effect=lambda k, f, ttl_horas=0: yahoo if k == "qfin|MU" else None), \
                patch.object(mercado, "precios", return_value=px), patch.object(F.pd.Timestamp, "today", return_value=pd.Timestamp("2026-12-23")), \
                patch("tradingagents_ar.datos.tiempo.hoy_ar", return_value=pd.Timestamp("2026-12-23").date()):
            t = F._trimestrales("MU")
            self.assertEqual(len(t.columns), 5)                                   # no duplica 31/08 con 03/09
            m = F.multiplos("MU", "2026-12-23")
        self.assertAlmostEqual(m["P/E (12 meses)"][0], 6.94, delta=0.05)          # StockAnalysis: 6,94
        self.assertAlmostEqual(m["ROE"][0], 1.0448, delta=0.002)                  # 104,48%
        self.assertAlmostEqual(m["Margen neto"][0], 0.6931, delta=0.0005)         # 69,31%
        self.assertAlmostEqual(m["Margen operativo"][0], 0.7969, delta=0.0005)    # 79,69%
        self.assertAlmostEqual(m["Precio / valor libro"][0], 4.77, delta=0.03)    # 4,77

    def test_un_adr_puede_traer_varias_acciones(self):
        from tradingagents_ar.datos import fundamentales as F
        self.assertEqual([F.ACCIONES_POR_PAPEL[t] for t in ("YPF", "PAM", "TS", "TX")], [10, 25, 2, 10])

    def test_acumulados_y_correcciones(self):
        from tradingagents_ar.datos import sec
        q = sec.por_trimestre(self.datos("MU", "NetIncomeLoss"))
        self.assertEqual(q["2026-09-03"], (84969 - 47268) * 1e6)                  # el 4.º trimestre solo sale del balance anual
        r = sec.por_trimestre([{"start": "2025-07-01", "end": "2025-09-30", "val": v, "filed": f, "form": "10-Q"} for v, f in
                               ((8332, "2026-10-30"), (8469, "2025-10-31"))])
        self.assertEqual(r["2025-09-30"], 8332)

    def test_si_la_sec_no_responde_queda_yahoo(self):
        from tradingagents_ar.datos import fundamentales as F, sec
        with patch.object(sec, "_cik", return_value=None):
            y = pd.DataFrame({pd.Timestamp("2026-01-31"): [1.0]}, index=["Total Revenue"])
            self.assertIs(F._con_sec("MU", "quarterly_financials", y), y)


class Integral(unittest.TestCase):
    """Lo que apareció al comparar 22 activos con fuentes externas (23/12/2026)."""

    def test_ratio_mal_cargado(self):
        self.assertEqual(mercado.ratio_real(5, 14.97), 15)        # JPM
        self.assertEqual(mercado.ratio_real(1, 9.94), 10)         # YPF
        self.assertEqual(mercado.ratio_real(20, 19.86), 20)
        self.assertEqual(mercado.ratio_real(None, 10.02), 10)
        self.assertEqual((mercado.ratio_real(None, 0.98), mercado.ratio_real(None, 0.251)), (1, 0.25))

    def test_dia_que_falta_se_completa_y_el_feriado_no(self):
        import yfinance as yf
        hoy = pd.Timestamp.today().normalize()
        d = serie(30, fin=hoy).copy()
        ayer, antes = d.index[-2], d.index[-3]

        class T:
            def __init__(self, t): pass
            def history(self, **k):
                i = pd.DatetimeIndex([ayer + pd.Timedelta(hours=h) for h in (10, 11, 12)]).tz_localize("America/New_York")
                return pd.DataFrame({"Open": [1, 2, 3], "High": [4, 9, 5], "Low": [1, .5, 2], "Close": [2, 3, 7], "Volume": [10, 20, 30]}, index=i)
        with patch.object(yf, "Ticker", T):
            r = mercado._completar_huecos("AAPL", d.drop([ayer, antes]), "")
        self.assertEqual((r.Close[ayer], r.High[ayer]), (7, 9))
        self.assertTrue(np.isnan(r.Volume[ayer]))       # sin otros días para comparar no se inventa el volumen
        self.assertNotIn(antes, r.index)

    def test_volumen_del_dia_que_falta(self):
        """Los datos por hora traen dos tercios del volumen: el día completado tiene que quedar con el volumen entero."""
        dias = pd.bdate_range(end=pd.Timestamp.today().normalize() - pd.Timedelta(days=1), periods=8)
        d = pd.DataFrame({c: 100.0 for c in ("Open", "High", "Low", "Close")}, index=dias).assign(Volume=30e6)
        falta = dias[-2]
        hs = pd.DatetimeIndex([x + pd.Timedelta(hours=k) for x in dias for k in (10, 11)]).tz_localize("America/New_York")
        h = pd.DataFrame({c: 100.0 for c in ("Open", "High", "Low", "Close")}, index=hs).assign(Volume=10e6)
        with patch("yfinance.Ticker") as t:
            t.return_value.history.return_value = h
            r = mercado._completar_huecos("AAPL", d.drop(falta), "")
        self.assertAlmostEqual(r.Volume[falta], 30e6)

    def test_acciones_convertidas_o_no(self):
        F = fundamentales
        self.assertEqual(set(F.PAPELES), set(F.ACCIONES_POR_PAPEL))
        for tk, crudo in {"YPF": 3933e6, "PAM": 1360e6, "TS": 1070e6, "TX": 1963e6, "BRK-B": 1.44e6}.items():
            bien = crudo / F.ACCIONES_POR_PAPEL[tk]
            self.assertAlmostEqual(F._papeles(tk, crudo), bien)
            self.assertAlmostEqual(F._papeles(tk, bien), bien)
        self.assertEqual(F._papeles("AAPL", 15e9), 15e9)

    def test_completa_el_cierre_de_hoy(self):
        """23/12/2026 a la noche: Yahoo no traía el cierre del día y Apple quedaba con el precio del 22."""
        hoy = pd.bdate_range(end=pd.Timestamp.now("America/New_York").tz_localize(None).normalize(), periods=6)
        d = pd.DataFrame({c: 100.0 for c in ("Open", "High", "Low", "Close")}, index=hoy).assign(Volume=30e6)
        hs = pd.DatetimeIndex([x + pd.Timedelta(hours=k) for x in hoy for k in (10, 11)]).tz_localize("America/New_York")
        h = pd.DataFrame({c: 105.0 for c in ("Open", "High", "Low", "Close")}, index=hs).assign(Volume=10e6)
        fin = (hoy[-1] + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        with patch("yfinance.Ticker") as t:
            t.return_value.history.return_value = h
            self.assertEqual(mercado._completar_huecos("AAPL", d.iloc[:-1], fin).Close.iloc[-1], 105.0)
            self.assertEqual(len(mercado._completar_huecos("AAPL", d.iloc[:-1], hoy[-1].strftime("%Y-%m-%d"))), 5)     # hacia atrás no agrega
            with patch.object(pd.Timestamp, "now", lambda tz=None: (hoy[-1] + pd.Timedelta(hours=14)).tz_localize(tz)):      # rueda abierta
                self.assertEqual(len(mercado._completar_huecos("GGAL.BA", d.iloc[:-1], fin)), 5)
            with patch.object(pd.Timestamp, "now", lambda tz=None: (hoy[-1] + pd.Timedelta(hours=20)).tz_localize(tz)):
                self.assertEqual(mercado._completar_huecos("GGAL.BA", d.iloc[:-1], fin).Close.iloc[-1], 105.0)

    def test_el_riesgo_no_pesa_en_el_cartel(self):
        """YPF 24/12/2026: la IA escribió que la volatilidad pesaba en contra, y el riesgo no suma ni resta."""
        from tradingagents_ar.agentes import evaluacion as E
        t = "La volatilidad anual es de 67%. Por eso el riesgo pesa fuertemente en la evaluación."
        self.assertEqual(E.riesgo_sin_puntaje(t), "La volatilidad anual es de 67%.")
        self.assertEqual(E._resumen("Es COMPRAR; la tendencia y la alta volatilidad pesan en contra.", "calculado"), "calculado")
        bien = "Es COMPRAR: está barata y el riesgo país baja."
        self.assertEqual(E._resumen(bien, "calculado"), bien)
        self.assertEqual(E.sin_puntos_inventados("Vende 41% YoY"), "Vende 41% contra un año atrás")

    def test_balance_atrasado_y_bancos(self):
        q = lambda f: pd.DataFrame([[1.0]], index=["Net Income"], columns=pd.to_datetime([f]))
        with patch.object(fundamentales, "_trimestrales", return_value=q("2026-08-31")):
            self.assertIn("08/2026", fundamentales.balance_viejo("MU", "2026-12-23"))
        with patch.object(fundamentales, "_trimestrales", return_value=q("2026-09-30")):
            self.assertEqual(fundamentales.balance_viejo("AAPL", "2026-12-23"), "")
        self.assertTrue(fundamentales._es_banco("JPM") and fundamentales._es_banco("GGAL"))
        self.assertFalse(fundamentales._es_banco("V") or fundamentales._es_banco("AAPL"))


class Valuacion(unittest.TestCase):
    def setUp(self):
        c = pd.to_datetime(["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31", "2025-09-30"])
        self.t = {"quarterly_financials": pd.DataFrame({k: [100e9, 90e9, 80e9, 130e9, 80e9] for k in c[:0]}, index=[]),
                  "quarterly_balance_sheet": pd.DataFrame([[50e9]] * 1 + [[25e9]] + [[60e9]], index=["Stockholders Equity", "Total Debt",
                                                          "Cash Cash Equivalents And Short Term Investments"], columns=c[:1]),
                  "quarterly_cashflow": pd.DataFrame([[10e9] * 4], index=["Free Cash Flow"], columns=c[:4]), "financials": None}
        self.t["quarterly_financials"] = pd.DataFrame([[100e9, 90e9, 80e9, 130e9, 80e9], [25e9, 20e9, 20e9, 35e9, 20e9], [30e9] * 5, [10e9] * 5],
                                                      index=["Total Revenue", "Net Income", "Operating Income", "Diluted Average Shares"], columns=c)

    def _m(self, tk):
        with patch.object(fundamentales, "_yf", side_effect=lambda t, q: self.t[q]), \
             patch.object(mercado, "precios", return_value=serie(30, base=300, paso=0)):
            return fundamentales.multiplos(tk, "2026-12-23")

    def test_calcula(self):
        m = self._m("AAPL")
        px = serie(30, base=300, paso=0).Close.iloc[-1]
        self.assertAlmostEqual(m["P/E (12 meses)"][0], px * 10e9 / 100e9)
        self.assertAlmostEqual(m["Margen neto"][0], .25)
        self.assertAlmostEqual(m["ROE"][0], 2.0)
        self.assertAlmostEqual(m["Ventas vs. un año atrás"][0], .25)
        self.assertIn("más caja", m["Deuda neta"][1])
        self.t["quarterly_financials"] = self.t["quarterly_financials"].rename(index={"Total Revenue": "Operating Revenue"}).drop("Diluted Average Shares")
        self.t["quarterly_balance_sheet"].loc["Ordinary Shares Number"] = 10e9        # lo que Yahoo trae de verdad para MU
        self.assertEqual(self._m("AAPL")["P/E (12 meses)"], m["P/E (12 meses)"])

    def test_otra_moneda_no_inventa_pe(self):
        m = self._m("BABA")
        self.assertNotIn("P/E (12 meses)", m)
        self.assertIn("Margen neto", m)

    def test_etf_no_tiene_balance(self):
        with patch.object(fundamentales, "_yf", side_effect=AssertionError):
            txt = fundamentales.reporte_fundamental(I.resolver_analisis("IBIT", "cedear"), "2026-12-23")
        self.assertIn("NO es una empresa", txt)
        self.assertIn("Bitcoin", txt)


class Decision(unittest.TestCase):
    i = I.resolver_analisis("AAPL")

    def d(self, atr=2.0, **k):
        return D.armar({"corto_plazo": {"decision": "COMPRAR"}, "largo_plazo": {"decision": "ESPERAR"}, "exposicion": .05, **k}, self.i, 100.0, atr)

    def test_porcentaje_sale_del_precio(self):
        d = self.d(entrada=98, stop=92, objetivo=115)
        self.assertEqual(d["stop_loss_pct"], round(6 / 98 * 100, 2))
        self.assertEqual(d["take_profit_pct"], round(17 / 98 * 100, 2))
        self.assertEqual((d["decision"], d["largo_plazo"]["decision"], d["controles"]), ("COMPRAR", "MANTENER", []))

    def test_stop_dentro_del_ruido_se_aleja(self):
        d = self.d(atr=6.6, entrada=100, stop=95.2, objetivo=140)        # el caso de IBIT
        self.assertAlmostEqual(d["stop_loss_pct"], 9.9, places=1)
        self.assertTrue(d["controles"])

    def test_mala_relacion_no_es_compra(self):
        d = self.d(entrada=100, stop=93, objetivo=106.6)                 # el caso de MELI
        self.assertEqual((d["decision"], d["niveles"], d["exposicion"]), ("MANTENER", False, 0.0))
        self.assertEqual(D.texto_niveles(d), ("—", "—"))

    def test_stop_negativo_o_ausente(self):
        for s in (-4.8, None, 0, 104, "nada"):
            d = self.d(entrada=100, stop=s, objetivo=130)
            self.assertGreater(d["stop_loss_pct"], 0)
            self.assertLess(d["stop"], 100)

    def test_no_se_inventa_mantener(self):
        self.assertEqual(D.leer_accion("Reducir"), "VENDER")
        self.assertIsNone(D.leer_accion("no comprar"))
        self.assertIsNone(D.leer_accion("COMPRAR o VENDER"))
        self.assertIsNone(D.armar({}, self.i, 100.0))

    def test_corto_en_futuros(self):
        f = I.resolver("DLR/ENE27")
        d = D.armar({"corto_plazo": {"decision": "CORTO"}, "entrada": 100, "stop": 105, "objetivo": 80}, f, 100.0, 1.0)
        self.assertEqual((d["decision"], d["stop_loss_pct"], d["take_profit_pct"]), ("CORTO", 5.0, 20.0))
        self.assertEqual(D.texto_niveles(d), ("+5,0%", "-20,0%"))

    def test_informe_viejo(self):
        self.assertEqual(D.texto_niveles({"decision": "COMPRAR", "stop_loss_pct": 8, "take_profit_pct": 15}), ("-8,0%", "+15,0%"))
        self.assertEqual(D.texto_niveles({"decision": "MANTENER", "stop_loss_pct": 0, "take_profit_pct": 8})[0], "—")


class Noticias(unittest.TestCase):
    def test_filtro(self):
        def f(tk, *t):
            i = I.resolver_analisis(tk, "cedear")
            return [n["titulo"] for n in noticias.filtrar([{"titulo": x, "fuente": ""} for x in t], noticias.nombres_prensa(i))]
        self.assertEqual(f("MU", "Precio de acciones, noticias, cotización e historial de MU Dec 2026 780.000 call (MU261221C00780000)",
                           "Gráfico de rentabilidades estacionales de euglena Co Ltd (8EG.MU)"), [])
        self.assertEqual(f("MELI", "El Samsung Galaxy S25 tiene una oferta de lujo en Mercado Libre", "Millonaria estafa a Mercado Libre: allanaron viviendas"), [])
        self.assertEqual(f("AAPL", "Resumen semanal: Apple Hospitality programa la publicación de resultados"), [])
        self.assertEqual(len(f("MELI", "De Nu a Mercado Libre: las acciones de América Latina favoritas de los 100 mayores gestores de Wall Street",
                               "De Nu a Mercado Libre: las acciones latinoamericanas favoritas de los 100 mayores gestores de Wall Street")), 1)


class VolumenDelSubyacente(unittest.TestCase):
    """El CEDEAR se lee con el activo de afuera; el volumen de BYMA no decide nada. Desde p4 (auditoría del 26/12) IBIT se evalúa con el precio de
    IBIT y bitcoin queda como complemento: antes se evaluaba con bitcoin y daba distinto que pidiéndolo como ETF."""

    def _datos(self, tk):
        vol = {f"{tk}.BA": 111.0, "BTC-USD": 7e9, "AAPL": 5e7, "IBIT": 6e7}
        base = {f"{tk}.BA": 5000.0, "BTC-USD": 47000.0, "AAPL": 340.0, "IBIT": 26.0}

        def p(t, h, d=400):
            x = serie(300, base=base.get(t, 100.0))
            x["Volume"] = vol.get(t, 1.0)
            return x
        with patch.object(mercado, "precios", side_effect=p), patch.object(noticias, "lista", return_value=[]), \
             patch.object(mercado, "serie_ccl", return_value=pd.Series(1700.0, index=pd.date_range(end="2026-12-21", periods=900))), \
             patch.object(macro, "reporte_macro", return_value=""), patch.object(contexto, "expectativas_rem", return_value=""), \
             patch.object(noticias, "_resumenes_yahoo", return_value=[]), patch.object(noticias, "_buscar", return_value=[]), \
             patch.object(paquete, "_macro", return_value={}):
            i = I.resolver_analisis(tk, "cedear")
            return grafo.TradingAgentsAR("mock", verbose=False)._datos(i, "2026-12-21")["tecnico"], paquete.armar(i, "2026-12-21")

    def test_ibit_y_apple(self):
        for tk, sim, v in (("IBIT", "IBIT", 6e7), ("AAPL", "AAPL", 5e7)):
            tec, paq = self._datos(tk)
            self.assertIn(sim, tec.split("\n")[0])
            self.assertNotIn("111", tec)                              # el volumen de BYMA no aparece en ningún lado
            self.assertNotIn(f"{tk} en BYMA (ARS)", tec)
            self.assertEqual(paq["senales"]["simbolo"], sim)
            self.assertEqual(paq["senales"]["precio"]["volumen"][-1], v)

    def test_accion_argentina_sigue_con_su_mercado(self):
        with patch.object(mercado, "precios", return_value=serie()):
            self.assertEqual(mercado.senales_de(I.resolver_analisis("YPFD"), "2026-12-21")[1], "YPF")     # el ADR
            self.assertTrue(mercado.senales_de(I.resolver_analisis("ALUA"), "2026-12-21")[0].empty)       # no tiene original afuera

    def test_niveles_en_dolares_y_equivalente_en_pesos(self):
        r, vistos = correr("IBIT", {"IBIT.BA": 5000.0, "BTC-USD": 47000.0, "IBIT": 26.0})
        d = r["decision"]
        self.assertEqual(d["original"]["simbolo"], "IBIT")
        if d["niveles"]:
            self.assertLess(d["entrada"], 200)
            self.assertAlmostEqual(d["en_pesos"]["entrada"], r["_local"], delta=1)
        todo = "\n".join(s + u for s, u in vistos)
        self.assertNotIn("IBIT en BYMA (ARS)", todo)
        self.assertNotIn("Operás en el mercado argentino", todo)
        self.assertIn("Analizás el activo original", todo)
        self.assertNotIn("Papel en BYMA", todo)

    def test_factor_usa_el_ultimo_dia_en_comun(self):
        loc, btc = serie(60, fin="2026-12-18", base=5000.0, paso=0), serie(60, fin="2026-12-20", base=47000.0, paso=100, freq="D")
        f = mercado.factor_pesos(loc, btc)
        self.assertAlmostEqual(f, loc.Close.iloc[-1] / btc.Close[pd.Timestamp("2026-12-18")])

    def test_rueda_en_curso_no_cuenta(self):
        d = serie(40, fin=pd.Timestamp.today().normalize(), freq="D")
        self.assertEqual(mercado.con_volumen_cerrado(d).name, d.index[-2])


class SinCartera(unittest.TestCase):
    def test_no_mira_portafolio_ni_analisis_anterior(self):
        with patch.object(seguimiento.db, "seguimientos", return_value=[{"ticker": "IBIT", "estrategia": "largo"}]), \
             patch.object(seguimiento.db, "leer_portafolio", side_effect=AssertionError), \
             patch.object(seguimiento.db, "ultimo_analisis", side_effect=AssertionError):
            self.assertIn("largo", seguimiento.contexto_usuario("a@b.co", "IBIT"))

    def test_flujo_completo(self):
        vistos = []
        chat = grafo.LLM.chat

        def espia(s, sis, usr, *a, **k):
            vistos.append((sis, usr))
            return chat(s, sis, usr, *a, **k)
        with patch.object(mercado, "precios", side_effect=lambda t, h, d=400: serie(min(1500, d))), \
             patch.object(mercado, "serie_ccl", return_value=pd.Series(1700.0, index=pd.date_range(end="2026-12-21", periods=900))), \
             patch.object(macro, "reporte_macro", return_value="MACRO"), patch.object(contexto, "expectativas_rem", return_value="REM"), \
             patch.object(noticias, "lista", return_value=[]), patch.object(noticias, "_resumenes_yahoo", return_value=[]), \
             patch.object(noticias, "_buscar", return_value=[]), patch.object(grafo.LLM, "chat", espia):
            r = grafo.TradingAgentsAR("mock", verbose=False).decidir("IBIT", "2026-12-21", "local")
        todo = "\n".join(u for _, u in vistos)
        self.assertEqual(r["tipo"], "cedear")
        for x in ("COMPLEMENTO: Bitcoin", "Largo plazo", "Mercados del mundo", "Economía de EE.UU.", "Ficha del fondo", "Precio de referencia"):
            self.assertIn(x, todo)
        for x in ("Papel en BYMA", "REM", "MACRO", "CCL"):          # lo local no llega a ningún agente
            self.assertNotIn(x, todo)
        self.assertNotIn("Posición actual", todo)
        self.assertEqual(list(r["decision"]["plazos"]), ["1d", "1s", "1m", "3m", "6m", "1a"])

    def test_consignas(self):
        for v in (False, "bono", "internacional"):
            p = prompts.version(v)
            self.assertIn("No sabés si quien lee ya tiene", p.GESTOR)
            self.assertEqual(p.GESTOR.count("REGLAS PARA TODOS"), 1)
            self.assertIn('"largo_plazo"', p.GESTOR)
            self.assertEqual('"argentina"' in p.GESTOR, v != "internacional")
            self.assertIn("el CONTEXTO es la base del análisis", p.ANALISTA_TECNICO)
        self.assertIn("REM", prompts.version(False).ANALISTA_MACRO)
        self.assertNotIn("REM", prompts.version("internacional").ANALISTA_MACRO)

    def test_contexto_llega_a_la_decision(self):
        d = correr("AAPL", {"AAPL.BA": 30000.0, "AAPL": 340.0})[0]["decision"]
        self.assertEqual(list(d["contexto"]), ["global", "activo"])
        g = correr("GGAL", {"GGAL.BA": 6000.0, "GGAL": 32.0})[0]["decision"]
        self.assertEqual(list(g["contexto"]), ["global", "argentina", "activo"])
        self.assertEqual(D._contexto({"global": "sube", "argentina": {"efecto": "raro", "texto": "x"}, "activo": 3}),
                         {"global": {"efecto": "neutral", "texto": "sube"}, "argentina": {"efecto": "neutral", "texto": "x"}})
        self.assertIn("04/02/2027", contexto.proximo_balance("AAPL", "2026-12-23"))


if __name__ == "__main__":
    unittest.main()
