"""Análisis del día, de punta a punta: el análisis (IA simulada y sin IA), la ficha congelada, la página y sus vecinos. Sin red, precios inventados."""
import datetime as dt
import json
import os
import re
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests import test_ambito_internacional as A
from tradingagents_ar import aciertos, db, instrumentos as I, paginas, publicos
from tradingagents_ar.agentes import evaluacion as EV
from tradingagents_ar.datos import contexto, mercado

LUNES = dt.datetime(2026, 12, 28, 8, 7, tzinfo=publicos.AR)


class DelDia(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"SQLITE_PATH": self.tmp.name + "/t.sqlite", "TA_SIN_PRECALENTAR": "1"}); self.env.start()
        db._conn_sqlite = None; publicos._LISTO = aciertos._LISTO = False
        db.iniciar()
        self.ps = [patch.object(mercado, "precios", side_effect=A._precios(1750.)), patch.object(EV, "_balances", return_value={}), patch.object(contexto, "balance_en_dias", return_value=(31, "28/01/2027")),
                   patch("tradingagents_ar.dividendos._bajar", return_value=None), patch.object(publicos, "_numeros_de", return_value={"titulo": "Los números", "filas": [["P/E", "30"]], "fecha": "x", "ojo": []})]
        for p in self.ps:
            p.start()
        app = FastAPI(); paginas.register(app, None, None, lambda *a: None, lambda r: "1", None); self.cli = TestClient(app)

    def tearDown(self):
        for p in self.ps:
            p.stop()
        db._conn_sqlite.close(); db._conn_sqlite = None; self.env.stop(); self.tmp.cleanup()

    def con_ia(self, t, f):
        r = A.correr(t, None if t in I.LOCALES_ADR else "cedear")[0]
        r["id"] = "d" * 32
        db.guardar_analisis(r["id"], None, json.loads(json.dumps(r, default=str)))
        return r

    def falla(self, t, f):
        raise RuntimeError("sin cupo")

    def test_con_ia_y_sin_ia(self):
        self.assertEqual(publicos.tarea(LUNES, self.con_ia), "listo AAPL"); self.assertEqual(publicos.tarea(LUNES + dt.timedelta(days=1), self.falla), "listo GGAL")
        a, b = publicos.lista()[::-1]
        ha, hb = self.cli.get("/analisis/" + a["slug"]).text, self.cli.get("/analisis/" + b["slug"]).text
        fa, fb = json.loads(a["ficha"]), json.loads(b["ficha"])
        self.assertEqual((fa["ia"], fb["ia"]), (True, False)); self.assertIn("La IA solo escribió la explicación", ha); self.assertIn("Hecho solo con números", hb)
        for f, h in ((fa, ha), (fb, hb)):
            self.assertEqual(len(f["plazos"]), 6); self.assertFalse(f["abierto"]); self.assertEqual(f["moneda"], "US$")
            for x in ("08:07 (hora argentina)", "cierre del ", "Qué pasó después", "Pendiente", "Riesgo:", "28/01/2027", "finance.yahoo.com", "Descargar imagen", "Versión del puntaje"):
                self.assertIn(x, h)
        self.assertEqual(fb["simbolo"], "GGAL")                                                 # el ADR, en dólares
        self.assertIn('rel="next"', ha); self.assertNotIn('rel="prev"', ha); self.assertIn(f'rel="prev" href="/analisis/{a["slug"]}"', hb)
        j = json.loads(re.search(r'id="ficha">(.*?)</script>', ha, re.S)[1])
        self.assertEqual((j["decision"], j["puntaje"]), (fa["plazos"]["1a"]["decision"], fa["plazos"]["1a"]["puntaje"]))      # la imagen sale de lo publicado
        self.assertEqual(aciertos._bien("MANTENER", 5), None)

    def test_buscar(self):
        publicos.tarea(LUNES, self.con_ia); publicos.tarea(LUNES + dt.timedelta(days=1), self.falla)
        for q, n in (("apple", 1), ("AAPL", 1), ("galicia", 1), ("ggal", 1), ("tesla", 0), ("", 2), ("<script>", 0), ("%", 2), ("' OR 1=1 --", 0)):
            h = self.cli.get("/analisis", params={"buscar": q}); self.assertEqual(h.status_code, 200); self.assertEqual(h.text.count('class="card fila"'), n, q); self.assertNotIn("«<script>", h.text)

    def test_con_la_rueda_abierta_no_dice_cierre(self):
        d = self.con_ia("AAPL", "x")["decision"]
        dia = dt.date.fromisoformat(d["foto"]["dato_del"])

        def con(hora):
            t = dt.datetime.combine(dia, hora, publicos.AR)
            return publicos.ficha("AAPL", {**d, "foto": {**d["foto"], "leido": t.isoformat()}}, True, t + dt.timedelta(minutes=9))
        f, g = con(dt.time(13, 5)), con(dt.time(20, 0))
        self.assertEqual((f["abierto"], g["abierto"]), (True, False))
        p = {"fecha": "2026-12-28", "nombre": "Apple", "ticker": "AAPL", "analisis": "d" * 32, "datos": {}, "ficha": f, "resultados": {}, "antes": None, "despues": None}
        h = paginas.html_uno(p); self.assertIn("13:05", h); self.assertIn("13:14 (hora argentina)", h); self.assertIn("con el mercado abierto", h); self.assertNotIn("cierre del", h)

    def test_la_ficha_es_la_foto_del_calculo(self):
        """La auditoría: la ficha volvía a bajar el precio después de calcular el cartel. Ahora no toca la red y sale con lo que se usó."""
        real = A._precios(1750.)
        for hacer in (self.con_ia, publicos._con_numeros):
            d = hacer("AAPL", "2026-12-28")["decision"]
            self.assertEqual(d["foto"]["precio"], d["precio"])

            def nada(*a, **k):
                raise AssertionError("la ficha no tiene que bajar precios")
            with patch.object(mercado, "precios", side_effect=nada), patch.object(mercado, "senales_de", side_effect=nada), patch.object(contexto, "_cierre", side_effect=nada), patch.object(contexto, "balance_en_dias", side_effect=nada):
                f = publicos.ficha("AAPL", d, True, LUNES)
            self.assertEqual((f["precio"], f["dato_del"], f["serie"], f["leido"]), (d["foto"]["precio"], d["foto"]["dato_del"], d["foto"]["serie"], d["foto"]["leido"]))
            self.assertEqual(f["serie"][-1][1], round(float(real("AAPL", A.FECHA)["Close"].iloc[-1]), 6))
        self.assertRaises(ValueError, publicos.ficha, "AAPL", {**d, "foto": None}, True, LUNES)
        self.assertRaises(ValueError, publicos.ficha, "AAPL", {**d, "precio": d["precio"] * 1.01}, True, LUNES)

    def test_vale_la_hora_en_que_sale(self):
        """Empieza antes de que abra Nueva York y sale después: el primer precio operable es el del día siguiente."""
        empieza, sale = LUNES.replace(hour=11, minute=25), LUNES.replace(hour=11, minute=36)
        publicos.tarea(empieza, self.con_ia, reloj=lambda: sale)
        f = json.loads(publicos.lista()[0]["ficha"])
        self.assertEqual((f["generado"], f["operable"]), ("2026-12-28T14:36:00+00:00", "2026-12-29"))

    def test_fin_de_semana_se_dice(self):
        self.assertEqual(publicos.tarea(dt.datetime(2026, 12, 26, 10, tzinfo=publicos.AR), self.con_ia), "listo KO")
        self.assertIn("Salió un día sin mercado", self.cli.get("/analisis/" + publicos.lista()[0]["slug"]).text)
        self.assertEqual(publicos.tarea(dt.datetime(2026, 12, 27, 10, tzinfo=publicos.AR), self.con_ia), "no toca")

    def test_un_fallo_no_toca_lo_anterior(self):
        publicos.tarea(LUNES, self.con_ia); antes = db.ejecutar("SELECT * FROM publicos", todos=True)
        rota = lambda *a: (_ for _ in ()).throw(ValueError("x"))  # noqa: E731
        self.assertRaises(ValueError, publicos.tarea, LUNES + dt.timedelta(days=1), self.falla, rota)
        self.assertEqual(db.ejecutar("SELECT * FROM publicos", todos=True), antes)
        self.assertEqual(publicos.tarea(LUNES + dt.timedelta(days=1, minutes=20), self.falla), "listo GGAL")
        self.assertEqual(db.ejecutar("SELECT * FROM publicos WHERE fecha='2026-12-28'", todos=True), antes)


if __name__ == "__main__":
    unittest.main()
