"""Mapa de calor por sectores: BYMA (acciones y CEDEARs) y S&P 500, con períodos (sin red: datos simulados)."""
import datetime as dt
import os
import time
import unittest
import uuid
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import mapa_calor

PANEL_ACC = {
    "GGAL": {"symbol": "GGAL", "c": 5790.0, "pct_change": 3.57, "v": 453856.0},
    "YPFD": {"symbol": "YPFD", "c": 41000.0, "pct_change": -1.2, "v": 900000.0},
    "SINOP": {"symbol": "SINOP", "c": 100.0, "pct_change": 0.0, "v": 0.0},           # sin operaciones
    "ROTO": {"symbol": "ROTO", "c": 10.0, "pct_change": 900.0, "v": 5.0},            # dato roto
    "MAL": {"symbol": "MAL", "c": "x", "pct_change": None, "v": 3.0},
}
PANEL_CED = {
    "AAPL": {"symbol": "AAPL", "c": 17000.0, "pct_change": 0.8, "v": 1e6},
    "AAPLD": {"symbol": "AAPLD", "c": 11.0, "pct_change": 0.5, "v": 2e6},           # especie en dólares: fuera
    "ZZZZ": {"symbol": "ZZZZ", "c": 100.0, "pct_change": -0.5, "v": 10.0},           # sin sector conocido
}


def live(p):
    return PANEL_ACC if p == "arg_stocks" else PANEL_CED


def cierres_falsos(simbolos):
    idx = pd.bdate_range(end=dt.date.today(), periods=300)
    c = pd.DataFrame({s: np.linspace(100, 100 + 10 * (k + 1), 300) for k, s in enumerate(simbolos)}, index=idx)
    v = pd.DataFrame({s: 1000.0 for s in simbolos}, index=idx)
    return c, v


class Mapa(unittest.TestCase):
    def setUp(self):
        mapa_calor._CACHE.clear()
        mapa_calor._DESCARGAS.clear()

    def test_una_sola_descarga_para_varios_periodos(self):
        with patch.object(mapa_calor, "_cierres", side_effect=cierres_falsos) as cz:
            mapa_calor.calcular("sp500", "1D"); mapa_calor.calcular("sp500", "1M"); mapa_calor.calcular("sp500", "YTD")
        self.assertEqual(cz.call_count, 1)

    def test_byma_1d_filtra_ordena_y_resume(self):
        with patch.object(mapa_calor.mercado_ar, "_live", side_effect=live):
            a = mapa_calor.calcular("acciones", "1D")
            c = mapa_calor.calcular("cedears", "1D")
        self.assertEqual([f["ticker"] for f in a["filas"]], ["YPFD", "GGAL"])          # por monto operado
        self.assertEqual([f["sector"] for f in a["filas"]], ["Petróleo y gas", "Bancos y financieras"])
        self.assertEqual(a["filas"][1]["monto"], round(5790.0 * 453856.0))
        self.assertEqual(a["resumen"], {"suben": 1, "bajan": 1, "sin_cambio": 0, "promedio": 1.19})
        self.assertEqual([(f["ticker"], f["sector"]) for f in c["filas"]], [("AAPL", "Tecnología"), ("ZZZZ", "Otros")])
        self.assertEqual(a["moneda"], "ARS")

    def test_byma_otro_periodo_usa_cierres_ba(self):
        with patch.object(mapa_calor.mercado_ar, "_live", side_effect=live), \
             patch.object(mapa_calor, "_cierres", side_effect=cierres_falsos) as cz:
            a = mapa_calor.calcular("acciones", "1M")
        self.assertEqual(sorted(cz.call_args[0][0]), ["GGAL.BA", "YPFD.BA"])
        self.assertTrue(all(f["pct"] > 0 for f in a["filas"]))
        self.assertIn("Yahoo", a["fuente"])

    def test_sp500_todas_las_empresas_con_sector(self):
        with patch.object(mapa_calor, "_cierres", side_effect=cierres_falsos) as cz:
            m = mapa_calor.calcular("sp500", "1D")
        pedidos = cz.call_args[0][0]
        self.assertEqual(len(pedidos), len(mapa_calor.SP500))
        self.assertIn("BRK-B", pedidos)                       # formato de Yahoo
        self.assertEqual(len(m["filas"]), len(mapa_calor.SP500))
        self.assertTrue({f["sector"] for f in m["filas"]} <= {"Tecnología", "Comunicaciones", "Consumo discrecional",
                        "Consumo básico", "Financiero", "Salud", "Energía", "Materiales", "Industria",
                        "Servicios públicos", "Inmobiliario"})
        self.assertEqual(m["moneda"], "USD")

    def test_todos_los_indices(self):
        esperado = {"sp500": 503, "ndx": 101, "dow": 30, "europa": 50}
        for u in ("sp500", "ndx", "dow", "brasil", "europa", "japon", "cripto", "etfs"):
            with self.subTest(u=u), patch.object(mapa_calor, "_cierres", side_effect=cierres_falsos):
                mapa_calor._DESCARGAS.clear()
                m = mapa_calor.calcular(u, "1M")
                lista = mapa_calor._lista(u)
                self.assertEqual(len(m["filas"]), len(lista))
                if u in esperado:
                    self.assertEqual(len(lista), esperado[u])
                self.assertNotIn("Otros", {f["sector"] for f in m["filas"]})
                self.assertEqual(len({f["ticker"] for f in m["filas"]}), len(m["filas"]))   # sin repetidos
        self.assertEqual(mapa_calor.MONEDAS["japon"], "JPY")
        self.assertIn(("BTC", "BTC-USD", "Bitcoin", "Capa 1"), mapa_calor._lista("cripto"))
        self.assertIn("GOOGL", [x[0] for x in mapa_calor._lista("dow")])
        self.assertNotIn("VZ", [x[0] for x in mapa_calor._lista("dow")])

    def test_cripto_usa_el_volumen_en_dolares(self):
        with patch.object(mapa_calor, "_cierres", side_effect=cierres_falsos):
            m = mapa_calor.calcular("cripto", "1D")
        self.assertTrue(all(f["monto"] == 1000 for f in m["filas"]))

    def test_variacion_por_periodo(self):
        idx = pd.bdate_range("2025-12-01", periods=60)
        s = pd.Series(np.arange(100.0, 160.0), index=idx)
        hoy = idx[-1].date()
        self.assertEqual(mapa_calor._variacion(s, "1D", hoy), round((159 / 158 - 1) * 100, 2))
        self.assertEqual(mapa_calor._variacion(s, "1S", hoy), round((159 / 154 - 1) * 100, 2))
        base_ytd = float(s[s.index < pd.Timestamp(hoy.year, 1, 1)].iloc[-1])
        self.assertEqual(mapa_calor._variacion(s, "YTD", hoy), round((159 / base_ytd - 1) * 100, 2))
        self.assertIsNone(mapa_calor._variacion(s, "1A", hoy))      # no hay un año de datos

    def test_calculo_en_segundo_plano_y_cache(self):
        lento = lambda u, p: (time.sleep(0.6), {"filas": [{"ticker": "X"}]})[1]
        with patch.object(mapa_calor, "calcular", side_effect=lento):
            self.assertIsNone(mapa_calor.obtener("sp500", "1A", esperar=0.1))
            self.assertTrue(mapa_calor.calculando("sp500", "1A"))
            time.sleep(0.8)
            self.assertEqual(mapa_calor.obtener("sp500", "1A", esperar=0.1)["filas"][0]["ticker"], "X")
            self.assertFalse(mapa_calor.calculando("sp500", "1A"))


class Sectores(unittest.TestCase):
    def test_cada_ticker_en_un_solo_sector_y_especies_en_dolares(self):
        self.assertEqual(mapa_calor.SECTOR_EEUU["NVDA"], "Tecnología")
        self.assertEqual(mapa_calor.SECTOR_AR["CEPU"], "Electricidad")
        panel = {"KO": {}, "KOD": {}, "KOC": {}, "YPFD": {}, "BBAR": {}, "TGSU2": {}, "TGSUD": {}, "BMA.D": {}}
        self.assertTrue(mapa_calor._es_especie_dolar("TGSUD", panel))
        self.assertTrue(mapa_calor._es_especie_dolar("BMA.D", panel))
        self.assertFalse(mapa_calor._es_especie_dolar("TGSU2", panel))
        self.assertTrue(mapa_calor._es_especie_dolar("KOD", panel))
        self.assertTrue(mapa_calor._es_especie_dolar("KOC", panel))
        self.assertFalse(mapa_calor._es_especie_dolar("YPFD", panel))
        self.assertFalse(mapa_calor._es_especie_dolar("KO", panel))


@unittest.skipUnless(os.getenv("DATABASE_URL") == "sqlite-local" and os.getenv("TA_SIN_PRECALENTAR") == "1"
                     and os.getenv("SQLITE_PATH"), "Requiere DB SQLite aislada")
class RutasHTTP(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import app as A
        self.A = A
        self.cli = TestClient(A.app)
        mapa_calor._CACHE.clear()
        mapa_calor._DESCARGAS.clear()

    def test_mapa_calor_publico_y_cacheado(self):
        with patch.object(mapa_calor.mercado_ar, "_live", side_effect=live) as lv:
            r1 = self.cli.get("/api/mapa-calor?universo=acciones&periodo=1D")
            r2 = self.cli.get("/api/mapa-calor?universo=acciones&periodo=1D")
        self.assertEqual(r1.status_code, 200, r1.text)
        self.assertEqual(r1.json(), r2.json())
        self.assertEqual(lv.call_count, 1)            # la segunda vez sale de la caché

    def test_parametros_invalidos_y_sin_datos(self):
        self.assertEqual(self.cli.get("/api/mapa-calor?universo=nasdaq").status_code, 400)
        self.assertEqual(self.cli.get("/api/mapa-calor?periodo=5A").status_code, 400)
        with patch.object(mapa_calor.mercado_ar, "_live", return_value={}):
            self.assertEqual(self.cli.get("/api/mapa-calor?universo=cedears&periodo=1D").status_code, 503)

    def test_mientras_calcula_responde_202(self):
        lento = lambda u, p: (time.sleep(9.5), {"filas": []})[1]
        with patch.object(mapa_calor, "calcular", side_effect=lento):
            r = self.cli.get("/api/mapa-calor?universo=sp500&periodo=3M")
        self.assertEqual(r.status_code, 202)
        self.assertTrue(r.json()["calculando"])

    def test_grafico_de_decisiones(self):
        A = self.A
        email = uuid.uuid4().hex + "@example.invalid"
        h = {"x-sesion": A.db.crear_sesion(email)}
        self.assertEqual(self.cli.get("/api/estrategias/grafico/GGAL", headers=h).status_code, 404)
        A.db.seguir(email, "GGAL", "local")
        idx = pd.date_range("2026-11-02", periods=30, freq="B")
        df = pd.DataFrame({"Close": range(100, 130)}, index=idx)
        with patch("tradingagents_ar.datos.mercado.precios", return_value=df), \
             patch.object(A, "cacheado", lambda clave, f, ttl_horas=12: f()):
            r = self.cli.get("/api/estrategias/grafico/GGAL", headers=h)
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual(len(j["fechas"]), 30)
        self.assertEqual(j["cierre"][0], 100.0)
        self.assertEqual(j["decisiones"], [])
        self.assertEqual(self.cli.get("/api/estrategias/grafico/GGAL").status_code, 401)


if __name__ == "__main__":
    unittest.main()
