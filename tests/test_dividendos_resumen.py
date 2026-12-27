"""El aviso de dividendos del resumen. Pagos reales de Yahoo al 26/12/2026."""
import datetime as dt
import unittest
from types import SimpleNamespace as N
from unittest.mock import patch

from tradingagents_ar import dividendos as D

HOY = dt.date(2026, 12, 26)


def p(t):
    return [(x.split(":")[0], float(x.split(":")[1])) for x in t.split()]


KO = p("2025-03-14:0.51 2025-06-13:0.51 2025-09-15:0.51 2025-12-01:0.51 2026-03-13:0.53 2026-06-15:0.53 2026-09-15:0.53 2026-12-01:0.53")
SPY = p("2025-03-21:1.696 2025-06-20:1.761 2025-09-19:1.831 2025-12-19:1.993 2026-03-20:1.797 2026-06-18:1.904 2026-09-18:1.889 2026-12-18:2.337")
GGAL = p("2025-06-03:0.269 2025-07-29:0.151 2025-08-29:0.15 2025-09-30:0.138 2025-11-03:0.135 2025-12-01:0.141 2025-12-29:0.142 2026-02-02:0.146 2026-03-02:0.154 "
         "2026-03-30:0.16 2026-05-04:0.164 2026-05-11:0.623 2026-08-03:0.049 2026-08-24:0.048 2026-09-28:0.048")
O = p("2025-10-01:0.27 2025-10-31:0.27 2025-11-28:0.27 2025-12-31:0.27 2026-01-30:0.27 2026-02-27:0.27 2026-03-31:0.271 2026-04-30:0.271 2026-05-29:0.271 "
      "2026-06-30:0.271 2026-07-31:0.271 2026-08-31:0.271 2026-09-30:0.272 2026-10-30:0.272 2026-11-30:0.274")
TXAR = p("2022-08-05:8.71 2023-05-02:30.19 2026-04-07:27.440872")


def aviso(pagos, precio, moneda="US$", ex=None, afuera="X", local="X.BA", clase="empresa"):
    with patch.object(D, "_bajar", return_value={"pagos": pagos, "ex": ex, "pago": None}):
        return D.importante(N(yahoo_externo=afuera, yahoo_local=local), precio, moneda, clase, HOY)


class Aviso(unittest.TestCase):
    def test_coca_cola(self):
        a = aviso(KO, 94.07, ex="2027-03-13")
        self.assertEqual(a["titulo"], "Es importante: paga dividendos cada 3 meses")
        for x in ("US$ 2,12 por acción, en 4 pagos", "Por cada US$ 1.000", "unos US$ 23 por año (2,3%)", "antes del 13/03/2027"):
            self.assertIn(x, a["texto"])

    def test_spy_y_mensual(self):
        self.assertEqual((aviso(SPY, 740.23)["cada"], aviso(SPY, 740.23)["pagos"]), ("cada 3 meses", 4))
        self.assertEqual((aviso(O, 59.93)["cada"], aviso(O, 59.93)["pagos"]), ("todos los meses", 12))

    def test_galicia_no_tiene_ritmo_fijo(self):
        a = aviso(GGAL, 31.96)
        self.assertIsNone(a["cada"]); self.assertIn("sin fecha fija", a["titulo"]); self.assertEqual(a["pagos"], 9)

    def test_local_en_pesos_con_un_pago(self):
        a = aviso(TXAR, 704.5, "$", afuera=None)
        self.assertIn("$ 27,44 por acción, en un solo pago", a["texto"]); self.assertIn("Por cada $ 100.000", a["texto"]); self.assertIsNone(a["cada"])

    def test_los_que_no(self):
        self.assertIsNone(aviso([], 10)); self.assertIsNone(aviso(KO[:3], 10)); self.assertIsNone(aviso(KO, 10, clase="cripto"))
        with patch.object(D, "_bajar", return_value=None):
            self.assertIsNone(D.importante(N(yahoo_externo="KO", yahoo_local=None), 1, "US$", "empresa", HOY))

    def test_san_pablo_sin_monto(self):
        a = aviso(KO, 10, afuera="PETR4.SA")
        self.assertIsNone(a["rinde_pct"]); self.assertNotIn("US$", a["texto"])


if __name__ == "__main__":
    unittest.main()
