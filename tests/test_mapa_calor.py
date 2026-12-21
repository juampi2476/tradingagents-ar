"""Mapa de calor del día y gráfico de decisiones del seguimiento (sin red: los datos se simulan)."""
import os
import unittest
import uuid
from unittest.mock import patch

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


class Mapa(unittest.TestCase):
    def test_filtra_ordena_y_resume(self):
        with patch.object(mapa_calor.mercado_ar, "_live", side_effect=lambda p: PANEL_ACC if p == "arg_stocks" else PANEL_CED):
            m = mapa_calor.mapa()
        self.assertEqual([f["ticker"] for f in m["acciones"]], ["YPFD", "GGAL"])      # por monto operado
        self.assertEqual([f["ticker"] for f in m["cedears"]], ["AAPL", "ZZZZ"])
        self.assertEqual([f["sector"] for f in m["acciones"]], ["Petróleo y gas", "Bancos y financieras"])
        self.assertEqual([f["sector"] for f in m["cedears"]], ["Tecnología", "Otros"])
        self.assertEqual(m["acciones"][1]["monto"], round(5790.0 * 453856.0))
        self.assertEqual(m["resumen"]["acciones"], {"suben": 1, "bajan": 1, "sin_cambio": 0, "promedio": 1.19})
        self.assertIn("demora", m["fuente"])

    def test_sin_datos(self):
        with patch.object(mapa_calor.mercado_ar, "_live", return_value={}):
            m = mapa_calor.mapa()
        self.assertEqual((m["acciones"], m["cedears"]), ([], []))
        self.assertIsNone(m["resumen"]["acciones"]["promedio"])


@unittest.skipUnless(os.getenv("DATABASE_URL") == "sqlite-local" and os.getenv("TA_SIN_PRECALENTAR") == "1"
                     and os.getenv("SQLITE_PATH"), "Requiere DB SQLite aislada")
class RutasHTTP(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import app as A
        self.A = A
        self.cli = TestClient(A.app)
        A._MAPA.update(t=0.0, datos=None)

    def test_mapa_calor_publico_y_cacheado(self):
        with patch.object(mapa_calor.mercado_ar, "_live", side_effect=lambda p: PANEL_ACC if p == "arg_stocks" else PANEL_CED) as live:
            r1 = self.cli.get("/api/mapa-calor"); r2 = self.cli.get("/api/mapa-calor")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json(), r2.json())
        self.assertEqual(live.call_count, 2)          # la segunda vez sale de la caché

    def test_mapa_calor_sin_datos_503(self):
        with patch.object(mapa_calor.mercado_ar, "_live", return_value={}):
            self.assertEqual(self.cli.get("/api/mapa-calor").status_code, 503)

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
        self.assertFalse(mapa_calor._es_especie_dolar("YPFD", panel))     # no existe "YPF" en el panel
        self.assertFalse(mapa_calor._es_especie_dolar("KO", panel))
