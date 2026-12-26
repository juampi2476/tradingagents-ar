"""Chequeá el dato, aciertos, análisis del día, dividendos y de dónde viene la gente (sin red)."""
import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tradingagents_ar.datos import eventos
from tradingagents_ar import aciertos, db, dividendos, origen, paginas, chequeo, publicos



class Paginas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"SQLITE_PATH": self.tmp.name + "/t.sqlite", "TA_SIN_PRECALENTAR": "1"})
        self.env.start()
        db._conn_sqlite = None
        eventos._LISTO = aciertos._LISTO = origen._LISTO = publicos._LISTO = False
        db.iniciar()
        app = FastAPI()

        def limite(clave, tope, seg, msg):
            if db.contar_intento("|".join(clave), seg) > tope:
                raise HTTPException(429, msg)

        def sesion(r):
            if not r.headers.get("x-yo"):
                raise HTTPException(401, "no")
            return "yo"
        self.val = {"ccl": 1500.0, "posiciones": []}
        paginas.register(app, None, sesion, limite, lambda r: r.headers.get("x-ip", "1"), lambda e: self.val)
        self.cli = TestClient(app)

    def tearDown(self):
        db._conn_sqlite.close(); db._conn_sqlite = None
        self.env.stop(); self.tmp.cleanup()

    # ---- aciertos
    def _cartel(self, dec, precio=100.0, fecha="2026-12-28"):
        return lambda t, f: {"simbolo": t, "nombre": t, "fecha": fecha, "precio": precio, "plazos": {k: (dec[t] if t in dec else "MANTENER", 50) for k in ("1d", "1s")}}

    def test_aciertos_anota_una_vez_y_cierra_en_la_rueda_justa(self):
        with patch.object(aciertos, "LISTA", ["AAA", "BBB", "CCC"]), patch.object(
            aciertos, "_ahora", return_value=dt.datetime(2026, 12, 28, 20, tzinfo=aciertos.AR)
        ):
            self.assertEqual(aciertos.anotar("2026-12-28", self._cartel({"AAA": "COMPRAR", "BBB": "VENDER"})), 6)
            self.assertEqual(aciertos.anotar("2026-12-28", self._cartel({"AAA": "VENDER"})), 0)        # no se cambia
        # se mide desde la apertura siguiente a la señal (acá, 100 el 29/12), que es el primer precio operable
        s = pd.DataFrame({"Open": [99, 100, 103, 90, 95, 97.0], "Close": [100, 103, 90, 95, 97, 98.0]}, index=pd.to_datetime(["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05"]))
        self.assertEqual((aciertos.abrir("2026-12-28", lambda *a: s[:1]), aciertos.cerrar("2026-12-28", lambda *a: s[:1])), (0, 0))
        self.assertEqual(aciertos.abrir("2026-12-29", lambda *a: s[:2]), 6)
        self.assertEqual(aciertos.cerrar("2026-12-29", lambda *a: s[:2]), 3)
        self.assertEqual(aciertos.cerrar("2027-01-04", lambda *a: s[:5]), 0)
        self.assertEqual(aciertos.cerrar("2027-01-05", lambda *a: s), 3)
        r = self.cli.get("/api/aciertos?plazo=1d").json()
        self.assertEqual((r["cerrados"], r["jugados"], r["aciertos"], r["todos"]["subieron"]), (3, 2, 1, 3))
        self.assertEqual({u["ticker"]: u["bien"] for u in r["ultimos"]}, {"AAA": True, "BBB": False, "CCC": None})
        self.assertEqual(self.cli.get("/api/aciertos?plazo=1s").json()["ultimos"][0]["final_pct"], -2.0)

    def test_aciertos_no_anota_con_el_mercado_abierto(self):
        self.assertTrue(aciertos._mercado_abierto(dt.datetime(2026, 12, 28, 15, 0)))
        self.assertFalse(aciertos._mercado_abierto(dt.datetime(2026, 12, 28, 19, 0)))
        self.assertFalse(aciertos._mercado_abierto(dt.datetime(2026, 12, 27, 15, 0)))

    # ---- chequeá el dato
    def test_activo_de(self):
        for t, e in {"mi cuñado dice que Tesla explota": "TSLA", "comprá NVDA ya": "NVDA", "galicia ganó un montón": "GGAL", "bitcoin a un millón": "BTC-USD", "COMPRA YPF QUE VUELA": "YPFD",
                     "no se nada": None, "la macro del país": None, "mi meta es ahorrar": None, "ggal está regalada": "GGAL"}.items():
            self.assertEqual(chequeo.activo_de(t), e, t)

    def test_que_habla_del_futuro(self):
        for t, e in {"Va a explotar": 1, "Sube sí o sí": 1, "Subirá mucho": 1, "Va a duplicar en un mes": 1, "Bajó 10% en un mes": 0, "Ahora está cara": 0, "Es la primera en ventas": 0, "Compra otras empresas": 0, "Duplicó las ventas": 0}.items():
            self.assertEqual(bool(chequeo.FUTURO.search(chequeo._norm(t))), bool(e), t)

    def test_api_chequeo_y_su_tope(self):
        """Las reglas nuevas del chequeo se prueban en test_chequeo.py. Acá, la dirección pública: que conteste, que tenga tope y que no guarde el mensaje."""
        from tests import mercado_inventado as M
        real = chequeo.revisar
        with patch.object(chequeo, "revisar", lambda t: real(t, lambda *a: "{}", M.activo, M.HOY, lambda *a: [])), patch("tradingagents_ar.mercado_ar._live", lambda *a: {}):
            r = self.cli.post("/api/chequeo", json={"texto": "Mi cuñado Rodolfo dice que Apple subió 50% este año"})
            self.assertEqual((r.status_code, r.json()["veredicto"]), (200, "falso"))
            self.assertEqual(self.cli.post("/api/chequeo", json={"texto": "no se nada de nada"}).status_code, 422)
            self.cli.post("/api/chequeo", json={"texto": "Tesla bajó este mes"}); self.assertEqual(self.cli.post("/api/chequeo", json={"texto": "Tesla bajó este mes"}).status_code, 429)
        self.assertEqual(self.cli.post("/api/chequeo", json={"texto": "x" * 401}).status_code, 422)
        self.assertNotIn("Rodolfo", "\n".join(db._conn_sqlite.iterdump()))

    # ---- análisis del día
    def test_publico_uno_por_dia_y_su_pagina(self):
        pl = {"1a": {"nombre": "1 año", "decision": "COMPRAR", "puntaje": 70, "simple": {"texto": "La empresa <b>anda</b> bien.", "favor": [{"que": "Vende más", "porque": "Crece."}], "contra": []}}}
        an = {"id": "a" * 32, "ticker": "AAPL", "decision": {"decision": "COMPRAR", "plazo": "1a", "plazos": pl, "resumen": "Anda bien <script>"}}
        n, fi = [], lambda t, d, ia, a: {"version": "p", "ia": ia, "generado": "2026-12-28T11:05:00+00:00", "simbolo": t, "clase": "empresa", "precio": 100.0, "moneda": "US$", "dato_del": "2026-12-24", "abierto": False, "sin_mercado": "",
                                         "cambios": {"1d": 1.0}, "serie": [["2026-12-23", 99.0], ["2026-12-24", 100.0]], "plazo": "1a", "plazos": d["plazos"], "resumen": d.get("resumen", ""), "riesgo": None, "dividendos": None, "eventos": [], "numeros": None, "fuentes": []}
        T = lambda cuando, *f: publicos.tarea(cuando, *(f or (analizar,)), armar=fi)  # noqa: E731

        def analizar(t, f):
            n.append(t); db.guardar_analisis(an["id"] if len(n) == 1 else "b" * 32, None, {**an, "ticker": t}); return an
        lunes = dt.datetime(2026, 12, 28, 9, 0)
        self.assertEqual(T(lunes.replace(hour=7)), "no toca")
        self.assertEqual(T(lunes), "listo AAPL"); self.assertEqual(T(lunes), "ya estaba"); self.assertEqual(n, ["AAPL"])
        self.assertEqual(T(dt.datetime(2027, 1, 2, 9)), "no toca")
        s = publicos.lista()[0]["slug"]; h = self.cli.get("/analisis/" + s)
        self.assertEqual(h.status_code, 200); self.assertIn("COMPRAR", h.text); self.assertIn("Anda bien &lt;script&gt;", h.text); self.assertNotIn("<script>\"", h.text); self.assertIn(s, self.cli.get("/sitemap.xml").text)
        self.assertEqual(self.cli.get("/analisis/no-existe-2026").status_code, 404)
        falla = lambda t, f: (_ for _ in ()).throw(RuntimeError("sin cupo"))  # noqa: E731
        martes = lunes + dt.timedelta(days=1)
        for _ in range(5):
            self.assertRaises(RuntimeError, T, martes, falla, falla)
        self.assertEqual(T(martes, falla, falla), "sin más intentos")
        ev = {"simbolo": "X", "nombre": "X", "fecha": "2026-12-30", "precio": 1.0, "moneda": "US$", "clase": "empresa", "plazos": pl, "foto": {"simbolo": "X", "precio": 1.0, "moneda": "US$", "dato_del": "2026-12-29", "leido": "2026-12-30T11:00:00+00:00", "serie": [["2026-12-29", 1.0]]}}
        with patch.object(aciertos, "evaluar", return_value=ev):
            self.assertEqual(T(lunes + dt.timedelta(days=2), falla), "listo NVDA")
        h = self.cli.get("/analisis/" + publicos.lista()[0]["slug"]).text
        self.assertIn("Analizar Nvidia hoy", h); self.assertIn("Vende más", h); self.assertNotIn("/?r=", h)
        self.assertEqual([publicos.de_que_toca(dt.date(2026, 12, d)) for d in (28, 29, 31)], ["AAPL", "GGAL", "MELI"])

    def test_el_codigo_abre_en_el_python_del_servidor(self):
        """El servidor usa Python 3.11. Con uno más nuevo pasan cosas que allá no arrancan (comillas repetidas dentro de un texto con f)."""
        import re as _re
        import shutil
        import subprocess
        raiz = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(raiz, "Dockerfile"), encoding="utf8") as fh:
            v = _re.search(r"FROM python:(\d\.\d+)", fh.read())[1]
        py = shutil.which("python" + v)
        if not py:
            self.skipTest("falta python" + v)
        codigo = "import ast,glob,sys\nfor f in ['app.py', *glob.glob('tradingagents_ar/**/*.py', recursive=True)]: ast.parse(open(f, encoding='utf8').read(), f)"
        r = subprocess.run([py, "-I", "-c", codigo], cwd=raiz, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-600:])

    def test_paginas_abren_y_prueba_no_se_indexa(self):
        for r in ("/chequea-el-dato", "/aciertos", "/analisis"):
            h = self.cli.get(r); self.assertEqual(h.status_code, 200); self.assertIn("noindex", h.text)
        self.assertNotIn("noindex", self.cli.get("/aciertos", headers={"host": "tradingagents-ar.onrender.com"}).text)
        self.assertIn("Sitemap", self.cli.get("/robots.txt", headers={"host": "tradingagents-ar.onrender.com"}).text)

    # ---- origen
    def test_visitas_una_por_dia_y_sin_datos_personales(self):
        for ip, de in (("1", "ig-aguinaldo"), ("1", "ig-aguinaldo"), ("2", "ig-aguinaldo"), ("2", "<x>"), ("3", "")):
            self.assertEqual(self.cli.post("/api/visita", json={"de": de}, headers={"x-ip": ip}).status_code, 200)
        origen.sumar("ig-aguinaldo", "registros")
        f = {r["origen"]: (r["visitas"], r["registros"]) for r in db.ejecutar("SELECT * FROM origenes", todos=True)}
        self.assertEqual(f, {"ig-aguinaldo": (2, 1), "directo": (2, 0)})
        for i in range(150):
            origen.sumar(f"x{i}", "visitas")
        self.assertLessEqual(db.ejecutar("SELECT count(*) AS n FROM origenes", uno=True)["n"], 100)

    # ---- dividendos
    def test_dividendos_por_cedear(self):
        hoy = dt.datetime.now(dividendos.AR).date(); d = lambda n: (hoy + dt.timedelta(days=n)).isoformat()  # noqa: E731
        datos = {"KO": {"pagos": [(d(-400), 9.0), (d(-200), 0.5), (d(-100), 0.5)], "ex": d(20), "pago": d(35)}, "TSLA": {"pagos": [], "ex": None, "pago": None}, "AAPL": None}
        self.val["posiciones"] = [{"ticker": t, "tipo": "cedear", "cantidad": 50, "precio": 21000.0, "valor_usd": 700.0} for t in ("KO", "TSLA", "AAPL")] + [{"ticker": "AL30", "tipo": "bono", "cantidad": 1, "precio": 1, "valor_usd": 1}]
        with patch.object(dividendos, "_bajar", lambda s: datos[s]), patch("tradingagents_ar.datos.mercado.precios_usd", return_value=pd.DataFrame({"Close": [70.0]}, index=pd.to_datetime([hoy]))):
            self.assertEqual(self.cli.get("/api/portafolio/dividendos").status_code, 401)
            r = self.cli.get("/api/portafolio/dividendos", headers={"x-yo": "1"}).json()
        self.assertEqual(r["total_usd"], 10.0)               # 50 CEDEARs / 5 = 10 acciones × US$ 1
        self.assertEqual((r["filas"][0]["veces"], r["filas"][0]["rinde_pct"], r["proximos"][0]["ex"]), (2, 1.43, d(20)))
        self.assertEqual((r["no_pagan"], r["sin_datos"], r["total_ars"]), (["TSLA"], ["AAPL"], 15000))


if __name__ == "__main__":
    unittest.main()
