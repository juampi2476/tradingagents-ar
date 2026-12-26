"""Chequeá el dato, aciertos, análisis del día, dividendos y de dónde viene la gente (sin red)."""
import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from tradingagents_ar import aciertos, db, dividendos, origen, paginas, chequeo, publicos

HECHOS = {"ticker": "TSLA", "nombre": "Tesla", "datos": ["Vale US$ 400,00.", "En el último mes bajó 12,0%.", "En el último año subió 3,0%."],
          "n": {"1m": (-12.0, 1), "1a": (3.0, 2)}, "notas": [{"fecha": "2026-12-20", "titulo": "Tesla entrega menos autos", "fuente": "Diario", "link": "https://x.y/z"}]}


class Paginas(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"SQLITE_PATH": self.tmp.name + "/t.sqlite", "TA_SIN_PRECALENTAR": "1"})
        self.env.start()
        db._conn_sqlite = None
        aciertos._LISTO = origen._LISTO = publicos._LISTO = False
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
        s = pd.Series([100, 103, 90, 95, 97, 98.0], index=pd.to_datetime(["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05"]))
        self.assertEqual(aciertos.cerrar("2026-12-28", lambda *a: s[:1]), 0)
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

    def _j(self, *puntos, n=None):
        h = {**HECHOS, "datos": [f"d{i}" for i in range(9)], "n": n or HECHOS["n"]}
        return chequeo.armar({"puntos": [dict(zip(("dice", "tema", "plazo", "mucho"), p)) for p in puntos]}, h, "x")

    def test_decide_la_cuenta_y_no_la_ia(self):
        caro = {"P/E (12 meses)": (432.7, 4), "P/E típico de sus últimos años (aprox.)": (127.9, 5)}
        r = self._j(("Tesla está regalada", "barata"), ("Tesla cayó este mes", "bajo", "1m"), ("va a explotar", "subio"), n={**caro, "1m": (2.3, 1)})      # el caso real que la IA juzgó mal
        self.assertEqual([p["estado"] for p in r["puntos"]], ["falso", "falso", "no se sabe"]); self.assertEqual(r["puntos"][0]["datos"], ["d4", "d5"]); self.assertEqual(r["veredicto"], "falso")
        e = lambda *p, n=None: self._j(p, n=n)["puntos"][0]["estado"]  # noqa: E731
        self.assertEqual(e("está regalada", "cara", n=caro), "falso")                   # manda la palabra, no el tema de la IA
        self.assertEqual(e("está carísima", "otro", n=caro), "cierto")
        self.assertEqual(e("está barata", "barata", n={"P/E (12 meses)": (10, 0), "P/E típico de sus últimos años (aprox.)": (20, 1)}), "cierto")
        self.assertEqual(e("está barata", "barata", n={"P/E (12 meses)": (None, 0)}), "falso")
        self.assertEqual(e("está barata", "barata", n={"P/E (12 meses)": (5, 0), "P/E típico de sus últimos años (aprox.)": (20, 1), "aviso": (None, 2)}), "no se sabe")
        self.assertEqual(e("está barata", "barata"), "no se sabe")
        self.assertEqual((e("bajó este mes", "bajo", "1m"), e("subió este mes", "subio", "1m"), e("subió un montón", "subio", "1a", True), e("subió", "subio", "")), ("cierto", "falso", "falso", "cierto"))
        self.assertEqual(e("vende menos", "vende_menos", n={"Ventas vs. un año atrás": (0.12, 0)}), "falso")
        self.assertEqual(e("está en máximos", "maximo", n={"max": (1.2, 0), "min": (80, 0)}), "cierto")
        self.assertEqual(e("pierde plata", "pierde_plata", n={"Margen neto": (0.2, 0)}), "falso")
        self.assertEqual(e("echó a mil personas", "otro"), "no se sabe"); self.assertEqual(e("cualquiera", "inventado"), "no se sabe")
        self.assertEqual(e("subió este año", "subio", "1a", n={"1a": (20, 0), "ytd": (-5, 1)}), "falso")
        self.assertEqual(self._j(("x", "otro"), ("bajó", "bajo", "1m"))["titulo"], "Lo comprobable es cierto")
        self.assertEqual(r["titulo"], "Lo comprobable es falso")
        self.assertIsNone(chequeo.armar({"puntos": []}, HECHOS, "x"))

    def test_que_habla_del_futuro(self):
        for t, e in {"Va a explotar": 1, "Sube sí o sí": 1, "Subirá mucho": 1, "Va a duplicar en un mes": 1, "Bajó 10% en un mes": 0, "Ahora está cara": 0, "Es la primera en ventas": 0, "Compra otras empresas": 0, "Duplicó las ventas": 0}.items():
            self.assertEqual(bool(chequeo.FUTURO.search(chequeo._norm(t))), bool(e), t)

    def test_sin_ia_igual_contesta(self):
        f = lambda t: [(p["dice"], p["tema"], p.get("mucho")) for p in chequeo._sin_ia(t)["puntos"]]  # noqa: E731
        self.assertEqual([x[1] for x in f("Mi cuñado dice que Tesla está regalada, que cayó este mes y que va a explotar")], ["barata", "bajo", "futuro"])
        self.assertEqual([x[1:] for x in f("Mercado Libre subió un montón este año y vende cada vez más")], [("subio", True), ("vende_mas", False)])
        self.assertEqual([x[1] for x in f("Galicia está carísima y pierde plata")], ["cara", "pierde_plata"]); self.assertEqual(f("Apple echó gente")[0][1], "otro")
        with patch.object(chequeo, "hechos", return_value=HECHOS), patch.object(chequeo, "cacheado", lambda k, f, ttl_horas: f()):
            def nada(*a): raise RuntimeError("sin cupo")
            self.assertEqual(chequeo.revisar("Tesla bajó este mes", nada)["veredicto"], "cierto"); self.assertIn("error", chequeo.revisar("no se nada", nada))

    def test_api_chequeo_y_su_tope(self):
        with patch.object(chequeo, "hechos", return_value=HECHOS), patch.object(chequeo, "cacheado", lambda k, f, ttl_horas: f()), patch("tradingagents_ar.llm.LLM") as L:
            L.return_value.chat.return_value = '{"puntos":[{"dice":"Bajó","tema":"bajo","plazo":"1m","mucho":false}]}'
            r = self.cli.post("/api/chequeo", json={"texto": "Tesla bajó este mes"})
            self.assertEqual((r.status_code, r.json()["veredicto"]), (200, "cierto"))
            L.return_value.chat.return_value = '{"ticker":""}'
            self.assertEqual(self.cli.post("/api/chequeo", json={"texto": "no se nada de nada"}).status_code, 422)
            self.cli.post("/api/chequeo", json={"texto": "Tesla bajó este mes"}); self.assertEqual(self.cli.post("/api/chequeo", json={"texto": "Tesla bajó este mes"}).status_code, 429)
        self.assertEqual(self.cli.post("/api/chequeo", json={"texto": "x" * 401}).status_code, 422)

    # ---- análisis del día
    def test_publico_uno_por_dia_y_su_pagina(self):
        pl = {"1a": {"nombre": "1 año", "decision": "COMPRAR", "puntaje": 70, "simple": {"texto": "La empresa <b>anda</b> bien.", "favor": [{"que": "Vende más", "porque": "Crece."}], "contra": []}}}
        an = {"id": "a" * 32, "ticker": "AAPL", "decision": {"decision": "COMPRAR", "plazo": "1a", "plazos": pl, "resumen": "Anda bien <script>"}}
        n = []

        def analizar(t, f):
            n.append(t); db.guardar_analisis(an["id"] if len(n) == 1 else "b" * 32, None, {**an, "ticker": t}); return an
        lunes = dt.datetime(2026, 12, 28, 9, 0)
        self.assertEqual(publicos.tarea(lunes.replace(hour=7), analizar), "no toca")
        self.assertEqual(publicos.tarea(lunes, analizar), "listo AAPL"); self.assertEqual(publicos.tarea(lunes, analizar), "ya estaba"); self.assertEqual(n, ["AAPL"])
        self.assertEqual(publicos.tarea(dt.datetime(2027, 1, 2, 9), analizar), "no toca")
        s = publicos.lista()[0]["slug"]; h = self.cli.get("/analisis/" + s)
        self.assertEqual(h.status_code, 200); self.assertIn("COMPRAR", h.text); self.assertIn("&lt;b&gt;anda", h.text); self.assertNotIn("<script>\"", h.text); self.assertIn(s, self.cli.get("/sitemap.xml").text)
        self.assertEqual(self.cli.get("/analisis/no-existe-2026").status_code, 404)
        falla = lambda t, f: (_ for _ in ()).throw(RuntimeError("sin cupo"))  # noqa: E731
        martes = lunes + dt.timedelta(days=1)
        for _ in range(5):
            self.assertRaises(RuntimeError, publicos.tarea, martes, falla, falla)
        self.assertEqual(publicos.tarea(martes, falla, falla), "sin más intentos")
        ev = {"simbolo": "X", "nombre": "X", "fecha": "2026-12-30", "precio": 1.0, "plazos": pl}
        with patch.object(aciertos, "evaluar", return_value=ev):
            self.assertEqual(publicos.tarea(lunes + dt.timedelta(days=2), falla), "listo NVDA")
        h = self.cli.get("/analisis/" + publicos.lista()[0]["slug"]).text
        self.assertIn("Pedir el informe de Nvidia", h); self.assertIn("Vende más", h); self.assertNotIn("/?r=", h)
        self.assertEqual([publicos.de_que_toca(dt.date(2026, 12, d)) for d in (28, 29, 31)], ["AAPL", "GGAL", "MELI"])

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
