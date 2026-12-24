"""Futuros con los cierres públicos del mercado: sin claves, contratos bien nombrados y mensajes que ayuden."""
import datetime as dt
import unittest
from unittest import mock

import pandas as pd

from tradingagents_ar import instrumentos as I
from tradingagents_ar.agentes import decision
from tradingagents_ar.datos import rofex


def fila(simbolo, dia, ajuste, **k):
    return {"symbol": simbolo, "dateTime": f"{dia}T00:00:00", "settlement": ajuste, "open": 0, "high": 0, "low": 0, "close": 0, "volume": 0, "openInterest": 10, **k}


FILAS = [fila("DLR122026", "2026-12-23", 1630.0, volume=5), fila("DLR012027", "2026-12-22", 1663.0),
         fila("DLR012027", "2026-12-23", 1665.0, open=1663, high=1665.5, low=1662.5, close=1665, volume=315940),
         fila("DLR022027", "2026-12-23", 1695.0), fila("GGAL022027", "2026-12-23", 9000.0), fila("SOJ.ROS/MAY27", "2026-12-23", 330.0)]


class Futuros(unittest.TestCase):
    def setUp(self):
        r = mock.Mock()
        r.json.return_value = {"data": FILAS}
        self.ps = [mock.patch("requests.get", return_value=r), mock.patch.object(rofex, "cacheado", lambda c, f, ttl_horas=0: f()),
                   mock.patch.object(rofex, "primary", return_value=False)]
        for x in FILAS:
            x["product"] = "P-" + rofex._normal(x["symbol"]).split("/")[0]
        self.get = self.ps[0].start()
        [p.start() for p in self.ps[1:]]
        self.addCleanup(mock.patch.stopall)

    def test_nombres(self):
        self.assertEqual(rofex._normal("DLR012027"), "DLR/ENE27")
        self.assertEqual(rofex._normal("RFX20022027"), "RFX20/FEB27")
        self.assertEqual(rofex._normal("SOJ.ROS/MAY27"), "SOJ.ROS/MAY27")

    def test_dolar_enero_sin_claves(self):
        h = rofex.historico("DLR/ENE27", "2026-12-24")
        self.assertEqual(list(h["Close"]), [1663.0, 1665.0])
        self.assertEqual(list(h["Low"]), [1663.0, 1662.5])        # sin operaciones: vale el ajuste, nunca cero

    def test_solo_el_producto_pedido(self):
        self.assertEqual(rofex.contratos("DLR", "2026-12-24"), ["DLR/DIC26", "DLR/ENE27", "DLR/FEB27"])
        self.assertEqual(float(rofex.historico("SOJ.ROS/MAY27", "2026-12-24")["Close"].iloc[-1]), 330.0)

    def test_mensajes(self):
        self.assertIn("DLR/ENE27", rofex.sin_precio("DLR/ENE35", "2026-12-24"))
        self.get.side_effect = OSError("caído")
        self.assertIn("A3", rofex.sin_precio("DLR/ENE27", "2026-12-24"))

    def test_vencidos_tasas_y_disponible(self):
        extra = [{**fila("DLR112026", "2026-11-27", 1600.0), "product": "P-DLR"}, {**fila("SOJ.ROS/DIS26", "2026-12-23", 300.0), "product": "P-SOJ.ROS"},
                 {**fila("YPFD022027", "2026-10-01", 6610.0), "product": "P-YPFD"}]
        self.get.return_value.json.return_value = {"data": FILAS + extra}
        self.assertTrue(rofex.historico("DLR/NOV26", "2026-12-24").empty)
        self.assertIn("ya venció", rofex.sin_precio("DLR/NOV26", "2026-12-24"))
        self.assertTrue(rofex.historico("YPFD/FEB27", "2026-12-24").empty)          # precio viejo: no se usa
        self.assertEqual(rofex.contratos("SOJ.ROS", "2026-12-24"), ["SOJ.ROS/MAY27"])
        self.assertIn("tasa", rofex.sin_precio("CAUC/ENE27", "2026-12-24"))
        self.assertEqual(rofex.vencimiento("DLR/DIC26"), dt.date(2026, 12, 30))

    def test_curva(self):
        c = {x["ticker"]: x for x in rofex.curva("2026-12-24", 1620.0)}["DLR/ENE27"]
        self.assertAlmostEqual(c["devaluacion"], 2.7778, 3)
        self.assertEqual(rofex.vencimiento("DLR/ENE27"), dt.date(2027, 1, 29))

    def test_monedas(self):
        for t, m in (("DLR/ENE27", "ARS"), ("SOJ.ROS/MAY27", "USD"), ("ORO/ENE27", "USD"), ("GGAL/FEB27", "ARS")):
            self.assertEqual(I.resolver_analisis(t).moneda, m, t)
        self.assertLess(decision.COSTO["futuro"], decision.COSTO["exterior"])

    def test_noticias_por_lo_que_hay_detras(self):
        from tradingagents_ar.datos.noticias import nombres_prensa as n
        self.assertIn("dólar futuro", n(I.resolver_analisis("DLR/ENE27")))
        self.assertEqual(n(I.resolver_analisis("SOJ.ROS/MAY27")), ("soja",))
        self.assertIn("Grupo Galicia", n(I.resolver_analisis("GGAL/FEB27")))


if __name__ == "__main__":
    unittest.main()
