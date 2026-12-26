"""Pedido de auditoría del 26/12 (segunda parte): mismo activo, misma evaluación; entradas limpias; nada del futuro. Sin red, IA simulada."""
import datetime as dt
import json
import unittest
from unittest.mock import patch

import pandas as pd

from tests import test_ambito_internacional as A
from tradingagents_ar import aciertos, instrumentos as I, operar
from tradingagents_ar.agentes import evaluacion as EV, puntaje as S
from tradingagents_ar.datos import ambito, contexto, fundamentales, mercado, noticias, sec, tiempo

A.BASE.update({"ETHA": 23., "GLD": 340., "XLK": 250., "EWZ": 30., "TQQQ": 90., "BRL=X": 5.5, "GC=F": 3600., "PAM": 90., "VIST": 60., "BMA": 80.})
A.RATIO.update({"ETHA": 5, "GLD": 50, "XLK": 46, "EWZ": 2, "PAM": 25, "BMA": 10})


class MismoActivoMismaEvaluacion(unittest.TestCase):
    def test_por_cualquier_camino(self):
        """Bitcoin, Ethereum, oro, índice, sector, país y ADR: el vehículo no cambia puntaje, cartel, riesgo, niveles ni medición."""
        for tk, afuera in (("IBIT", "IBIT"), ("ETHA", "ETHA"), ("GLD", "GLD"), ("SPY", "SPY"), ("XLK", "XLK"), ("EWZ", "EWZ"), ("GGAL", "GGAL"), ("YPFD", "YPF"), ("PAMP", "PAM")):
            with self.subTest(tk=tk):
                a, b = (A.correr(t, tipo)[0]["decision"] for t, tipo in ((tk, None if tk in I.LOCALES_ADR else "cedear"), (afuera, "exterior")))
                for k in ("plazos", "riesgo", "precio", "clase", "puntaje", "decision", "entrada", "stop", "objetivo", "moneda", "nota"):
                    self.assertEqual(a[k], b[k], k)
                self.assertEqual(a["medicion"]["simbolo"], b["medicion"]["simbolo"]); self.assertEqual(a["medicion"]["simbolo"], afuera)
                self.assertAlmostEqual(a["precio"], A.BASE[afuera], places=4)
                self.assertEqual(a["operar"]["costo_pct"], b["operar"]["costo_pct"])

    def test_ibit_nunca_muestra_el_precio_de_bitcoin_como_propio(self):
        r, vistos = A.correr("IBIT", "cedear", paq=True)
        d = r["decision"]
        self.assertLess(d["precio"], 100); self.assertEqual(r["paquete"]["senales"]["simbolo"], "IBIT")
        self.assertTrue(d["historia"]["texto"].startswith("IBIT, ETF de Bitcoin")); self.assertLess(d["historia"]["maximo"], 1000)
        for sis, u in vistos:
            for linea in u.split("\n"):
                if "BTC-USD" in linea or "Bitcoin, lo que copia" in linea:
                    self.assertRegex(linea, "NO (son precios|es la historia) de IBIT")
        self.assertIn("no los de Bitcoin", d["nota"])
        copia = [x for x in d["riesgo"]["datos"] if x["nombre"].startswith("Lo que copia")]
        self.assertEqual(len(copia), 1); self.assertIn("no la de IBIT", copia[0]["porque"])

    def test_fondo_nuevo_avisa_y_solo_toma_prestada_la_volatilidad(self):
        real = A._precios(1750.)

        def nuevo(t, h, dias=400):
            x = real(t, h, dias)
            return x.tail(150) if t.startswith("ETHA") else x
        with patch.object(A, "_precios", return_value=nuevo):
            c, e = A.correr("ETHA", "cedear")[0]["decision"], A.correr("ETHA", "exterior")[0]["decision"]
        self.assertEqual(c["plazos"], e["plazos"]); self.assertIn("tiene precios desde el", c["nota"]); self.assertIn("se usó también la historia de Ether", c["nota"])
        self.assertIsNone(c["historia"])                                                # sin dos años no se compara contra "su historia"
        self.assertFalse(any(x["nombre"].startswith("Peor caída") for x in c["riesgo"]["datos"]))
        with patch.object(A, "_precios", return_value=lambda t, h, dias=400: real(t, h, dias).tail(40) if t.startswith("ETHA") else real(t, h, dias)):
            self.assertRaisesRegex(ValueError, "poca historia", A.correr, "ETHA", "cedear")

    def test_costo_local_avisa_tambien_en_las_argentinas(self):
        d = A.correr("GGAL", None)[0]["decision"]
        self.assertAlmostEqual(d["plazos"]["1d"]["costo_pct"], .2); self.assertAlmostEqual(d["operar"]["costo_pct"], 1.37); self.assertEqual(d["operar"]["tipo"], "local")
        o = operar.desde_argentina.__globals__["papel"](I.resolver_analisis("YPF", "exterior"))
        self.assertEqual((o.ticker, o.tipo), ("YPFD", "local"))

    def test_sin_papel_afuera_sigue_con_su_costo(self):
        i = I.resolver_analisis("ALUA", "local")
        self.assertAlmostEqual(S.costo_ida_vuelta(EV._en_su_mercado(i, False), 100), 1.37)

    def test_nombre_de_un_fondo(self):
        self.assertEqual(aciertos.nombre_corto(I.resolver_analisis("SPY")), "ETF de S&P 500"); self.assertIsNone(I.nombre_fondo("NVDA")); self.assertIsNone(I.nombre_fondo("MSTR"))


class EntradasLimpias(unittest.TestCase):
    YAHOO = [{"fecha": "2026-12-20", "titulo": "Nvidia stock rises after earnings beat", "link": "https://x/1", "fuente": "Yahoo",
              "resumen": "Nvidia reported record revenue. Argentine investors bought the CEDEAR as the CCL jumped. Data center sales doubled."},
             {"fecha": "2026-12-20", "titulo": "Nvidia CEDEARs lead BYMA as shares rally", "link": "https://x/2", "fuente": "Yahoo", "resumen": "x"}]

    def _notas(self, tk, tipo):
        with patch.object(noticias, "_buscar", return_value=[]), patch.object(noticias, "_resumenes_yahoo", side_effect=lambda s, *a: self.YAHOO if s == "NVDA" else []):
            return noticias.lista_activo(I.resolver_analisis(tk, tipo), "2026-12-21")

    def test_titulos_y_resumenes_de_yahoo(self):
        for tipo in ("cedear", "exterior"):
            n = self._notas("NVDA", tipo)
            self.assertEqual(len(n), 1)
            self.assertEqual(n[0]["resumen"], "Nvidia reported record revenue. Data center sales doubled.")
        self.assertIn("CEDEAR", self.YAHOO[0]["resumen"])                                # no toca lo guardado en el caché

    def test_ultima_puerta_antes_de_los_agentes(self):
        """Aunque una fuente nueva traiga algo local, no llega ni al analista ni al debate."""
        sucio = "- Margen neto: 25%\n- El CCL subió 3% y los CEDEARs volaron en BYMA\n- La inflación argentina fue 2%"
        with patch.object(fundamentales, "reporte_fundamental", return_value=sucio), patch.object(contexto, "mundo", return_value="- VIX 15\n- Riesgo país argentino: 700\n"):
            r, vistos = A.correr("NVDA", "cedear")
            _, meli = A.correr("MELI", "cedear")
            _, ggal = A.correr("GGAL", None)
        self.assertGreaterEqual(r["decision"]["filtrado_entrada"], 3)
        u = "\n".join(x for _, x in vistos)
        self.assertIn("Margen neto: 25%", u); self.assertNotRegex(u, r"CCL|BYMA|argentin|Riesgo país")
        u = "\n".join(x for _, x in meli)
        self.assertIn("inflación argentina", u); self.assertNotIn("CCL", u)              # con exposición real, el país sí; el envase no
        self.assertIn("CCL subió", "\n".join(x for _, x in ggal))

    def test_ingles(self):
        for t in ("Argentine stocks rally", "Argentinian peso", "traders in Buenos Aires", "the blue-chip swap rate"):
            self.assertRegex(t, ambito.RE_LOCAL)

    def test_exposicion_con_criterio_y_sin_inventar(self):
        def e(tk, sede): 
            with patch.object(sec, "sede", return_value=sede):
                return ambito.exposicion(I.resolver_analisis(tk, "exterior"))
        self.assertEqual(e("ZZZQ", "Argentina")[0], "parcial"); self.assertIn("no tenemos cuánto pesa", e("ZZZQ", "Argentina")[1])
        self.assertIsNone(e("ZZZQ", "CA")); self.assertIsNone(e("ZZZQ", None)); self.assertIsNone(e("NVDA", "Argentina"))      # del S&P 500 ni se consulta
        self.assertEqual(e("VIST", None)[0], "alta"); self.assertEqual(e("GGAL", None)[0], "alta")
        for v in ambito.EXPOSICION_AR.values():
            self.assertEqual(len(v), 3)                                                 # toda entrada manual lleva su fuente


class NadaDelFuturo(unittest.TestCase):
    def test_ayer_no_es_hoy(self):
        with patch.object(tiempo, "hoy_ar", return_value=dt.date(2026, 12, 26)):
            self.assertEqual([tiempo.es_hoy(x) for x in ("2026-12-26", "2026-12-25", "2026-12-19", pd.Timestamp("2026-12-26"))], [True, False, False, True])

    def test_composicion_rem_y_desempleo_solo_para_hoy(self):
        """Antes se aceptaba la composición de hoy para fechas de hasta siete días atrás."""
        i = I.resolver_analisis("SPY", "cedear")
        with patch.object(tiempo, "hoy_ar", return_value=dt.date(2026, 12, 26)), patch.object(contexto, "_seguimiento_indice", return_value=[]), \
                patch("tradingagents_ar.datos.cache.cacheado", return_value={"mayores": [("Apple", .08)], "costo": .0009}), \
                patch("tradingagents_ar.renta_fija.rem_actual", return_value={"inflacion": .2, "informe": "x"}):
            for f, esta in (("2026-12-26", True), ("2026-12-25", False), ("2026-12-20", False)):
                self.assertEqual("Apple 8.0%" in contexto.ficha_fondo(i, f), esta, f); self.assertEqual("20.0%" in contexto.expectativas_rem(f), esta, f)
                if not esta:
                    self.assertIn("No hay dato de la composición", contexto.ficha_fondo(i, f))

    def test_balances_recientes_solo_para_hoy(self):
        q = pd.DataFrame({pd.Timestamp("2026-12-10"): [1.], pd.Timestamp("2026-09-10"): [1.]})
        with patch.object(tiempo, "hoy_ar", return_value=dt.date(2026, 12, 26)):
            self.assertEqual(len(fundamentales._publicados(q, pd.Timestamp("2026-12-26"))), 2)
            self.assertEqual(len(fundamentales._publicados(q, pd.Timestamp("2026-12-25"))), 1)

    def test_calendario_de_balances(self):
        with patch("tradingagents_ar.datos.balances_nasdaq.balances", return_value={"AAPL": ("2027-01-28", None)}):
            self.assertIsNotNone(contexto.balance_en_dias("AAPL", "2026-12-26")); self.assertIsNone(contexto.balance_en_dias("AAPL", "2026-11-26"))
            self.assertEqual(contexto.proximo_balance("AAPL", "2026-11-26"), "")

    def test_tipo_de_cambio_no_se_rellena_para_atras(self):
        idx = pd.bdate_range("2026-12-14", "2026-12-18")
        p = pd.DataFrame({c: 10. for c in ("Open", "High", "Low", "Close")} | {"Volume": 1.}, index=idx)
        fx = pd.DataFrame({"Close": [5., 6.]}, index=[idx[2], idx[4]])
        with patch.object(mercado, "precios", side_effect=lambda t, *a: fx if t == "BRL=X" else p):
            r = mercado.precios_usd("PETR4.SA", "2026-12-18")
        self.assertEqual(list(r.index), list(idx[2:])); self.assertEqual([round(x, 3) for x in r.Close], [2., 2., 1.667])

    def test_noticias_sin_fecha_o_posteriores(self):
        n = [{"fecha": f, "titulo": str(f), "link": "", "fuente": ""} for f in (None, pd.Timestamp("2026-12-20 10:00"), pd.Timestamp("2026-12-21 00:00"))]
        with patch.object(noticias, "cacheado", return_value=n), patch.object(tiempo, "hoy_ar", return_value=dt.date(2026, 12, 26)):
            r = noticias._buscar("x", pd.Timestamp("2026-12-10"), pd.Timestamp("2026-12-20"), 9)
        self.assertEqual([x["fecha"] for x in r], [pd.Timestamp("2026-12-20 10:00")])

    def test_dividendo_anunciado_despues(self):
        from tradingagents_ar import dividendos
        d = {"pagos": [("2026-03-01", 1.), ("2026-06-01", 1.), ("2026-09-01", 1.), ("2026-12-01", 1.)], "ex": "2027-03-01", "pago": None}
        i = I.resolver_analisis("KO", "exterior")
        with patch.object(dividendos, "_bajar", return_value=d), patch.object(tiempo, "hoy_ar", return_value=dt.date(2026, 12, 26)):
            self.assertIn("El próximo", dividendos.importante(i, 60., "US$", "empresa", dt.date(2026, 12, 26))["texto"])
            r = dividendos.importante(i, 60., "US$", "empresa", dt.date(2026, 10, 1))
        self.assertNotIn("El próximo", r["texto"]); self.assertEqual(r["pagos"], 3)


class TextosDeLaIA(unittest.TestCase):
    def test_el_ano_sin_el_ultimo_mes_se_aclara(self):
        """Caso real del 26/12: Galicia bajó 41% en 12 meses y la IA escribió «52,5% en el último año», que es sin contar el último mes."""
        f = ambito.Filtro(I.resolver_analisis("GGAL"))
        f.diferencia_sector({"partes": [{"datos": [{"id": "m12", "valor": "-52,5%"}]}]})
        self.assertEqual(f("Acumula una caída del 52,5% en el último año, lo que confirma la baja. El VIX está en 14,8."), "Acumula una caída del 52,5% (sin contar el último mes) en el último año, lo que confirma la baja. El VIX está en 14,8.")
        self.assertIn("(sin contar el último mes)", f("Lo que más pesa es la baja anual del 52,5%."))       # v11: caso real de SPY con IA
        for igual in ("Último año (sin contar el último mes): -52,5%", "El margen es de 52,5%.", "Bajó 152,5% en un año."):
            self.assertEqual(f(igual), igual)
        self.assertIn("sin contar el último mes", S._simple({"id": "m12", "valor": "+39,7%", "lectura": "a favor"}))

    def test_el_objetivo_no_es_un_pronostico(self):
        """v11, casos reales con IA: NVDA, IBIT y la tabla de noticias."""
        for a, b in (("Si las ventas siguen subiendo, la cotización buscará el objetivo de 244,88 USD; si frenan, tocará el stop de 90,73 USD.", "Si las ventas siguen subiendo, la cotización podría llegar al objetivo de 244,88 USD; si frenan, podría llegar al stop de 90,73 USD."),
                     ("| Objetivo US$ 244,88 | Precio proyectado para evaluar una salida |", "| Objetivo US$ 244,88 | Precio de salida para evaluar una salida |"),
                     ("Puede buscar los USD 37,68 (nivel donde la evaluación pasa a MANTENER) como objetivo a un año.", "Puede buscar los USD 37,68 (nivel donde la evaluación pasa a MANTENER) a un año."),
                     ("Si el precio alcanzara los 856,34 USD, pasaría a COMPRAR.", "Si el precio alcanzara los 856,34 USD, pasaría a COMPRAR."), ("El precio alcanzará los 300 USD.", "El precio podría llegar a los 300 USD."), ("La inflación alcanzó 3,7% y el precio tocó los 50.000 USD.", "La inflación alcanzó 3,7% y el precio tocó los 50.000 USD.")):
            self.assertEqual(EV.sin_promesas(a), b)

    def test_rotulos_en_palabras_comunes(self):
        self.assertEqual(EV.limpiar("HECHO: el ETF vale 28. INTERPRETACIÓN: viene en baja. ESCENARIO: si sube, cambia."), "El ETF vale 28. Cómo lo leemos: viene en baja. Un caso posible: si sube, cambia.")


if __name__ == "__main__":
    unittest.main()
