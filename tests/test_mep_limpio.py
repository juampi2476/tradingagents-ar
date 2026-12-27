"""El MEP mal cargado en la fuente no entra a la página; los saltos de verdad sí."""
import unittest
from unittest.mock import patch

import pandas as pd

from tradingagents_ar.datos import macro as M


def _s(v, desde="2026-12-21"):
    return pd.Series([float(x) for x in v], index=pd.date_range(desde, periods=len(v)))


def _df(venta, compra=None):
    i = pd.date_range("2026-12-21", periods=len(venta))
    return pd.DataFrame({"compra": compra or [v * .995 for v in venta], "venta": venta}, index=i)


class Mep(unittest.TestCase):
    def test_caso_real_del_24_de_diciembre(self):
        df = _df([1672.6, 1673.7, 1663.1, 1928.8, 1928.8], [1657.3, 1662.6, 1655.9, 1597, 1597])
        s = M.limpiar_mep(df, [_s([1757, 1757.6, 1751.3, 1751.3, 1751.3]), _s([1705] * 5)])
        self.assertEqual((s.iloc[-1], str(s.index[-1].date())), (1663.1, "2026-12-23"))

    def test_vuelve_solo_cuando_la_fuente_se_corrige(self):
        s = M.limpiar_mep(_df([1663.1, 1928.8, 1670]), [_s([1751] * 3)])
        self.assertEqual(list(s), [1663.1, 1670])

    def test_salto_real_se_muestra(self):
        s = M.limpiar_mep(_df([1000, 1300]), [_s([1050, 1340])])
        self.assertEqual(s.iloc[-1], 1300)

    def test_si_se_sostiene_con_puntas_normales_se_acepta(self):
        s = M.limpiar_mep(_df([1000] + [1300] * 7), [_s([1050] * 8)])
        self.assertEqual((s.iloc[-1], len(s)), (1300, 3))

    def test_sin_otros_dolares_solo_saca_puntas_imposibles(self):
        self.assertEqual(M.limpiar_mep(_df([1000, 1300]), []).iloc[-1], 1300)
        self.assertEqual(M.limpiar_mep(_df([1000, 1300], [995, 900]), [None]).iloc[-1], 1000)

    def test_la_fecha_vieja_se_avisa(self):
        d = {"bolsa": _s([1, 2, 3]), "contadoconliqui": _s([1, 2, 3, 3])}
        with patch.object(M, "dolar_historico", side_effect=d.get):
            self.assertEqual(M.fecha_vieja("bolsa", pd.Timestamp("2026-12-26")), "23/12")
            self.assertIsNone(M.fecha_vieja("bolsa", pd.Timestamp("2026-12-23")))
            self.assertIsNone(M.fecha_vieja("blue", pd.Timestamp("2026-12-26")))


if __name__ == "__main__":
    unittest.main()
