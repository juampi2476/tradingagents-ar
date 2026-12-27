"""Revisión de la v12: el rango no es un objetivo ni un rendimiento esperado, y el 0% dudoso se pregunta."""
import unittest

from tests.test_chequeo import revisar
from tradingagents_ar import comprobar as C
from tradingagents_ar.agentes import puntaje as S
from tradingagents_ar.agentes.niveles import Niveles, avisos, numeros

AAPL = {"nombre": "1 año", "decision": "MANTENER", "rango": {"bajo": 246.82, "alto": 534.87, "bajo_pct": -28.6, "alto_pct": 54.7}, "cambia": {"COMPRAR": 348.57}}
GGAL = {"nombre": "1 año", "decision": "VENDER", "rango": {"bajo": 15.78, "alto": 79.74, "bajo_pct": -64.0, "alto_pct": 81.9}, "cambia": {"MANTENER": 54.48}}
NVDA = {"nombre": "1 año", "decision": "COMPRAR", "entrada": 194.3, "stop": 160.1, "objetivo": 244.88, "stop_pct": 17.6, "objetivo_pct": 26.0,
        "rango": {"bajo": 110.2, "alto": 518.88, "bajo_pct": -43.3, "alto_pct": 167.0}, "cambia": {}}

# oraciones que escribió la IA de verdad el 26/12/2026
REALES = [
    (AAPL, "El objetivo orientativo, donde se evaluaría la salida si todo sale bien, es el límite superior del rango probable en US$ 534,87, mientras que el límite inferior de ese rango está en US$ 246,82."),
    (AAPL, "El objetivo de salida si el escenario resulta favorable se ubica cerca del límite superior del rango estimado en 534,87 USD, mientras que la zona de entrada para mejorar la evaluación se acerca a los 348,57 USD."),
    (AAPL, "El objetivo orientativo de salida se ubica en US$ 534,87."),
    (AAPL, "El escenario sugiere esperar la entrada en 348,57 USD para evaluar una salida hacia el objetivo de 534,87 USD."),
    (AAPL, "El activo podría permanecer en su rango habitual, cuya zona de salida óptima estimada se ubica cerca del objetivo superior de US$ 534,87."),
    (AAPL, "La entrada sugerida es en la zona de la media de 50 ruedas (US$ 345,69), el stop es la banda inferior de Bollinger (US$ 324,85) y el objetivo de venta si sale bien es la banda superior (US$ 361,98)."),
    (AAPL, "El stop loss sugerido según la volatilidad y el ATR se ubica en US$ 325,85 para limitar pérdidas ante un retroceso imprevisto."),
    (AAPL, "El rango esperado a un año se extiende desde un soporte de US$ 246,82 hasta una resistencia de US$ 534,87."),
    (GGAL, "El objetivo de venta se ubicaría cerca de los 54,48 USD (nivel donde la evaluación pasaría a MANTENER)."),
    (GGAL, "Si esto mejora los próximos balances, el precio podría buscar la zona de salida cerca de 54,48 USD (donde la evaluación pasa a MANTENER)."),
]


class RangoNoEsObjetivo(unittest.TestCase):
    def test_oraciones_reales(self):
        for p, t in REALES:
            n = Niveles(p, "US$")(t)
            with self.subTest(t=t[:60]):
                for mal in ("objetivo de", "objetivo orientativo", "objetivo superior", "salida", "stop", "sugerid", "esperado", "Bollinger", "resistencia"):
                    self.assertNotIn(mal, n.replace("no son un objetivo ni lo que se espera", ""))

    def test_el_borde_de_arriba_se_explica(self):
        n = Niveles(AAPL, "US$")("El objetivo orientativo de salida se ubica en US$ 534,87.")
        self.assertEqual(n, "El rango a 1 año va de US$ 246,82 a US$ 534,87: es cuánto suele moverse, para cualquier lado. Sus bordes no son un objetivo ni lo que se espera que rinda.")

    def test_comprar_solo_con_el_objetivo_calculado(self):
        f = Niveles(NVDA, "US$")
        bien = "El objetivo está en US$ 244,88 y el stop en US$ 160,10."
        self.assertIn(bien, f(bien))
        self.assertNotIn("objetivo de venta", f("El objetivo de venta es el límite superior del rango, US$ 518,88."))
        self.assertIn("Sus bordes no son un objetivo", f("El objetivo de venta es el límite superior del rango, US$ 518,88."))
        self.assertNotIn("300", f("El objetivo de venta se ubica en US$ 300,00."))
        self.assertIn("No es lo que se espera que rinda", f("La ganancia esperada es de 26,0% hasta el objetivo de US$ 244,88."))

    def test_niveles_mezclados_se_reescriben_desde_el_calculo(self):
        esperado = Niveles(NVDA)._operacion()
        for t in (
            "El objetivo está en US$ 244,88 y el stop en US$ 100,00.",
            "El stop está en US$ 244,88 y el objetivo en US$ 160,10.",
            "El objetivo es US$ 9000,00 y Goldman destaca la fortaleza.",
            "El stop debe colocarse en US$ 0,99.",
            "**Stop:** US$ 100,00",
            "Entrada: US$ 100,00",
            "SL: US$ 100,00; TP: US$ 999,00",
            "Stop:\nUS$ 100,00",
        ):
            with self.subTest(t=t):
                self.assertEqual(Niveles(NVDA)(t), esperado)

    def test_mencionar_un_banco_no_es_atribuir_un_objetivo(self):
        for t in (
            "El objetivo de venta es US$ 900,00 y Goldman destaca la fortaleza de la empresa.",
            "Goldman destaca la empresa y nuestro objetivo de venta es US$ 900,00.",
            "Goldman subió su precio objetivo a US$ 400 (Reuters, 24/12/2026), y nuestro stop es US$ 100.",
            "**Objetivo:** US$ 900,00",
        ):
            with self.subTest(t=t):
                resultado = Niveles(AAPL)(t)
                self.assertNotIn("900", resultado)
                self.assertNotIn("100", resultado)

    def test_tabla_operativa_no_conserva_numeros_de_otras_filas(self):
        t = "| Entrada | Stop | Objetivo |\n|---|---|---|\n| 194,30 | 100,00 | 244,88 |"
        self.assertEqual(Niveles(NVDA)(t), "")

    def test_no_toca_lo_que_esta_bien(self):
        for t in ("El rango va de US$ 246,82 a US$ 534,87: 9 de cada 10 veces termina ahí adentro.", "La Reserva Federal mantiene su objetivo de inflación en 2%.", "La salida de capitales presionó a la acción.",
                  "Goldman subió su precio objetivo a US$ 400 (Reuters, 24/12/2026).", "El RSI de 61,7 muestra una toma de ganancias posible.", "Las ventas crecieron 8,7% y el margen neto es 26,9%.", "**Qué muestran los datos**\nEl precio está arriba de su media.",
                  "| Dato | Qué significa |\n|---|---|\n| RSI | neutral |"):
            f = Niveles(AAPL, "US$")
            self.assertEqual(f(t), t)
            self.assertEqual(f.tocadas, 0)

    def test_subtitulo_sin_texto(self):
        self.assertEqual(Niveles(AAPL, "US$")("**Qué mirar**\nEl objetivo de venta es la banda superior (US$ 361,98)."), "**Qué mirar**\nLa página no propone una operación con este cartel.")

    def test_sin_evaluacion_no_hace_nada(self):
        t = "El objetivo de venta es 100."
        self.assertEqual(Niveles(None)(t), t)

    def test_numeros(self):
        self.assertEqual(numeros("US$ 1.063,76 y 1,063.76 y 534,87"), [1063.76, 1063.76, 534.87])
        self.assertIn(59386.97, numeros("cerca de 59.386,97 USD"))

    def test_se_avisa_a_todos_los_agentes(self):
        self.assertIn("NO HAY OPERACIÓN PROPUESTA", avisos(AAPL))
        self.assertNotIn("NO HAY OPERACIÓN PROPUESTA", avisos(NVDA))
        for p in (AAPL, NVDA):
            self.assertIn("NO es un objetivo de venta", avisos(p))

    def test_la_cuenta_no_iguala_objetivo_y_rango(self):
        """El objetivo sale de la relación entre lo que se arriesga y lo que se busca; el rango, de los cuantiles. Son dos cuentas."""
        import inspect
        s = inspect.getsource(S.un_plazo)
        self.assertIn('objetivo=round(u * (1 + ob), 4)', s)
        self.assertNotIn("objetivo=round(q", s)


class CeroPorCiento(unittest.TestCase):
    def test_dudoso_se_pregunta(self):
        for t in ("Apple subió 0% este año", "Apple bajó 0% este año", "Apple subió menos de 0% este año", "Apple bajó menos de 0% este año", "Apple subió al menos 0% este año", "Apple bajó como mucho 0% este año",
                  "Apple subió cerca de 0% este año", "Apple no subió 0% este año", "Apple subió cero por ciento este año", "Tesla bajó 0,0% este año", "Tesla subió 0% o más este año", "Las ventas de Apple crecieron 0% en un año",
                  "Las ganancias de Apple cayeron menos de 0%", "Apple subió 0 dólares este año", "Apple subió 0% más que Tesla este año", "El dividendo de Apple subió 0%", "El riesgo país bajó 0% este año"):
            with self.subTest(t=t):
                r = revisar(t)
                self.assertEqual(r["veredicto"], C.A)
                self.assertIn("Con 0% no queda claro", r["puntos"][0]["explica"])

    def test_claro_se_contesta(self):
        for t, e in (("Apple subió más de 0% este año", C.V), ("Apple bajó más de 0% este año", C.F), ("Tesla bajó más de 0% este año", C.V), ("Tesla subió más de 0% este año", C.F), ("Apple subió exactamente 0% este año", C.F),
                     ("Tesla subió entre 0% y 10% este año", C.F), ("Tesla bajó entre 0% y 10% este año", C.V), ("Apple no subió más de 0% este año", C.F), ("Apple varió 0% este año", C.F), ("Las ventas de Apple crecieron más de 0% en un año", C.V),
                     ("Apple bajó menos de 0,1% este año", C.F)):
            with self.subTest(t=t):
                self.assertEqual(revisar(t)["veredicto"], e)

    def test_las_frases_que_propone_se_entienden(self):
        for t in ("Apple no se movió este año", "Apple subió este año", "Apple bajó este año", "Las ventas de Apple crecieron más de 0%", "Las ventas de Apple crecieron exactamente 0%", "Apple subió más que Tesla este año", "Apple subió menos que Tesla este año"):
            with self.subTest(t=t):
                self.assertIn(revisar(t)["veredicto"], (C.V, C.F))

    def test_otros_puntos_se_contestan_igual(self):
        r = revisar("Apple subió 30% este año y Tesla subió 0% este año")
        self.assertEqual([p["estado"] for p in r["puntos"]], [C.V, C.A])


if __name__ == "__main__":
    unittest.main()
