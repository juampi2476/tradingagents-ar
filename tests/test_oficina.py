"""La oficina de agentes: el archivo se sirve y conoce todas las etapas que manda el servidor."""
import os
import re
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Oficina(unittest.TestCase):
    def test_etapas_y_pasos_reales(self):
        js = open(os.path.join(RAIZ, "static", "oficina.js"), encoding="utf-8").read()
        html = open(os.path.join(RAIZ, "static", "index.html"), encoding="utf-8").read()
        grafo = open(os.path.join(RAIZ, "tradingagents_ar", "agentes", "grafo.py"), encoding="utf-8").read()
        self.assertIn('src="static/oficina.js"', html)
        etapas = set(re.findall(r'avisar\("(\w+)"', grafo))
        self.assertTrue(etapas)
        for e in etapas:
            self.assertRegex(js, rf"\b{e}: \[", e)
            self.assertRegex(html, rf"OFI_SUB = .*\b{e}:", e)


if __name__ == "__main__":
    unittest.main()
