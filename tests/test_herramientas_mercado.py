"""Alertas, resumen de la mañana, calendario, screener, comparador, ranking y mapa de la cartera (sin red)."""
import datetime as dt
import os
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import alertas, calendario, db, herramientas, mapa_calor, resumen

PRECIOS = {"GGAL": {"precio": 5000.0, "pct": 1.0}, "AAPL": {"precio": 17000.0, "pct": -6.0},
           "AL30": {"precio": 80000.0, "pct": 0.2}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"SQLITE_PATH": self.tmp.name + "/t.sqlite", "SUSCRIPCIONES_ACTIVAS": ""})
        self.env.start()
        db._conn_sqlite = None
        alertas._INICIADO = False
        db.iniciar()
        self.email = uuid.uuid4().hex + "@example.invalid"
        mapa_calor._CACHE.clear(); mapa_calor._DESCARGAS.clear()

    def tearDown(self):
        db._conn_sqlite.close(); db._conn_sqlite = None
        self.env.stop(); self.tmp.cleanup()


class Alertas(Base):
    def test_reintento_aun_si_precio_revierte(self):
        alertas.crear(self.email, "GGAL", "debajo", 5100, PRECIOS)
        with patch.object(alertas.notificar, "enviar_html", side_effect=[(False, "temporal"), (True, "ok")]) as enviar:
            r = alertas.revisar("https://x/", PRECIOS)
            self.assertEqual(r["fallidos"], 1)
            self.assertTrue(alertas.listar(self.email)[0]["activa"])
            self.assertTrue(alertas.listar(self.email)[0]["disparada"])
            r2 = alertas.revisar("https://x/", {"GGAL": {"precio": 5500, "pct": 4}})
            self.assertEqual(r2["mails"], 1)
            self.assertEqual(enviar.call_count, 2)
        self.assertFalse(alertas.listar(self.email)[0]["activa"])
        self.assertEqual(alertas.listar(self.email)[0]["precio_disparo"], 5000.0)

    def test_una_sola_entrega_con_dos_ejecuciones(self):
        alertas.crear(self.email, "GGAL", "debajo", 5100, PRECIOS)
        iniciado, liberar = threading.Event(), threading.Event()
        errores, enviados = [], []
        def enviar(*args):
            enviados.append(args)
            iniciado.set()
            liberar.wait(5)
            return True, "ok"
        def revisar():
            try:
                alertas.revisar("https://x/", PRECIOS)
            except Exception as e:
                errores.append(e)
        with patch.object(alertas.notificar, "enviar_html", side_effect=enviar):
            t = threading.Thread(target=revisar); t.start()
            self.assertTrue(iniciado.wait(5))
            try:
                t2 = threading.Thread(target=revisar); t2.start(); t2.join(5)
                self.assertFalse(t2.is_alive())
            finally:
                liberar.set(); t.join(5)
        self.assertFalse(errores)
        self.assertEqual(len(enviados), 1)

    def test_no_acepta_infinito(self):
        for invalido in (float("inf"), float("nan"), -1):
            with self.assertRaises(Exception) as c:
                alertas.crear(self.email, "GGAL", "encima", invalido, PRECIOS)
            self.assertEqual(c.exception.status_code, 400)

    def test_recupera_reclamo_vencido(self):
        a = alertas.crear(self.email, "GGAL", "debajo", 5100, PRECIOS)
        db.ejecutar("UPDATE alertas SET disparada=?,precio_disparo=?,pct_disparo=?,reclamo=?,reclamo_hasta=? WHERE id=?",
                    ("2020-01-01T00:00:00+00:00", 5000, 1, "proceso-muerto", "2020-01-01T00:30:00+00:00", a["id"]))
        with patch.object(alertas.notificar, "enviar_html", return_value=(True, "ok")) as enviar:
            self.assertEqual(alertas.revisar("https://x/", {})["mails"], 1)
            self.assertEqual(enviar.call_count, 1)

    def test_crear_validar_y_revisar(self):
        a1 = alertas.crear(self.email, "ggal", "debajo", 5100, PRECIOS)
        alertas.crear(self.email, "AAPL", "baja_dia", 5, PRECIOS)
        alertas.crear(self.email, "AL30", "encima", 90000, PRECIOS)
        self.assertEqual(a1["ticker"], "GGAL")
        with self.assertRaises(Exception):
            alertas.crear(self.email, "NOEXISTE", "debajo", 1, PRECIOS)
        with self.assertRaises(Exception):
            alertas.crear(self.email, "GGAL", "sube_dia", 80, PRECIOS)
        enviados = []
        with patch.object(alertas.notificar, "enviar_html", side_effect=lambda d, a, c: enviados.append((d, a)) or (True, "ok")):
            r = alertas.revisar("https://x/", PRECIOS)
            r2 = alertas.revisar("https://x/", PRECIOS)             # no se repite
        self.assertEqual((r["revisadas"], r["saltaron"], r["mails"]), (3, 2, 1))
        self.assertEqual(r2["saltaron"], 0)
        self.assertEqual(len(enviados), 1)
        self.assertIn("GGAL", enviados[0][1])
        lista = alertas.listar(self.email)
        self.assertEqual(sum(1 for a in lista if a["activa"]), 1)
        disparada = next(a for a in lista if a["ticker"] == "GGAL")
        self.assertEqual(disparada["precio_disparo"], 5000.0)

    def test_tope_por_plan(self):
        with patch.object(alertas, "tope", return_value=2):
            alertas.crear(self.email, "GGAL", "debajo", 1, PRECIOS)
            alertas.crear(self.email, "GGAL", "encima", 9e9, PRECIOS)
            with self.assertRaises(Exception) as c:
                alertas.crear(self.email, "AAPL", "encima", 9e9, PRECIOS)
        self.assertEqual(c.exception.status_code, 402)

    def test_condiciones(self):
        c = {"precio": 100.0, "pct": -3.0}
        self.assertTrue(alertas.cumple({"tipo": "debajo", "valor": 100}, c))
        self.assertFalse(alertas.cumple({"tipo": "encima", "valor": 101}, c))
        self.assertTrue(alertas.cumple({"tipo": "baja_dia", "valor": 3}, c))
        self.assertFalse(alertas.cumple({"tipo": "sube_dia", "valor": 1}, c))


class Resumen(Base):
    def test_arma_y_manda_solo_a_quien_lo_pidio(self):
        db.ejecutar("INSERT INTO usuarios (email, creado) VALUES (?, ?)", (self.email, db.ahora()))
        db.actualizar_usuario(self.email, resumen_diario=1)
        db.ejecutar("INSERT INTO usuarios (email, creado) VALUES (?, ?)", ("otro@example.invalid", db.ahora()))
        db.seguir(self.email, "GGAL", "local")
        mercado = {"dolares": {"contadoconliqui": {"valor": 1748}}, "brecha": 6.0, "riesgo_pais": {"valor": 805},
                   "indices": [{"nombre": "Merval", "valor": 3864.6, "var": -0.36}]}
        comunes = {"hoy": dt.date(2026, 12, 22), "mercado": mercado, "calendario": [
            {"fecha": "2026-12-22", "tipo": "macro", "titulo": "Dato X", "hora": "16:00"}],
            "mapas": {"acciones": {"filas": [{"ticker": "GGAL", "pct": 2.0}, {"ticker": "YPFD", "pct": -1.0}]}}}
        asunto, cuerpo = resumen.armar(self.email, comunes, "https://x/", PRECIOS)
        self.assertIn("Resumen del mercado", asunto)
        for txt in ("1.748", "805", "GGAL", "Dato X", "HOY", "Merval"):
            self.assertIn(txt, cuerpo)
        enviados = []
        with patch.object(resumen, "comunes", return_value=comunes), patch.object(resumen.alertas, "cotizaciones", return_value=PRECIOS), \
             patch.object(resumen.notificar, "enviar_html", side_effect=lambda d, a, c: enviados.append(d) or (True, "ok")), \
             patch.object(resumen.dt, "datetime", wraps=dt.datetime) as fecha:
            fecha.now.return_value = dt.datetime(2026, 12, 22, 9, 30, tzinfo=resumen.AR)
            r = resumen.correr("https://x/", mercado)
            r2 = resumen.correr("https://x/", mercado)
        self.assertEqual(enviados, [self.email])
        self.assertEqual(r["enviados"], 1)
        self.assertEqual(r2["enviados"], 0)

    def test_resumen_solo_planes_pagos_y_prueba_vigente_no_inicia_pruebas(self):
        from tradingagents_ar import suscripciones as sus
        planes = ("free", "investor", "quantpro", "prueba", "sin_fila", "no_optin")
        correos = {p: f"{p}-{self.email}" for p in planes}
        with patch.dict(os.environ, {"SUSCRIPCIONES_ACTIVAS": "1", "PUBLIC_URL": "https://pruebas.example.invalid",
                                     "MP_SUS_PILOTO": "0", "MP_SUS_ACCESS_TOKEN": "", "MP_SUS_PAGADOR_PRUEBA": "",
                                     "CUENTAS_SIN_CARGO": ""}), patch.object(sus, "_INICIADO", False):
            for p, email in correos.items():
                db.ejecutar("INSERT INTO usuarios (email, creado) VALUES (?,?)", (email, db.ahora()))
                db.actualizar_usuario(email, resumen_diario=int(p != "no_optin"))
                if p != "sin_fila":
                    sus._asegurar(email)
                    if p != "prueba":
                        sus._actualizar(email, prueba_hasta=sus._iso(sus._ahora()-dt.timedelta(days=1)),
                                        plan_pagado=p if p in ("investor","quantpro") else None,
                                        pagado_hasta=sus._iso(sus._ahora()+dt.timedelta(days=10)))
            hoy = sus._ahora()
            if hoy.weekday() >= 5:
                hoy += dt.timedelta(days=7-hoy.weekday())
            with patch.object(resumen, "comunes", return_value={}), patch.object(resumen.alertas, "cotizaciones", return_value={}), \
                 patch.object(resumen, "armar", return_value=("asunto","cuerpo")), \
                 patch.object(resumen.notificar, "enviar_html", return_value=(True,"ok")) as enviar, \
                 patch.object(resumen.dt, "datetime", wraps=dt.datetime) as reloj:
                # Usar un día hábil dentro del período pagado y de prueba, sin depender del día de ejecución.
                reloj.now.return_value = hoy
                r = resumen.correr("https://x/", {})
                self.assertEqual(r["enviados"], 3)
                self.assertEqual({x.args[0] for x in enviar.call_args_list},
                                 {correos[p] for p in ("investor","quantpro","prueba")})
                self.assertEqual(resumen.correr("https://x/", {}, forzar_email=correos["free"])["enviados"], 0)
                self.assertEqual(resumen.correr("https://x/", {}, forzar_email=correos["investor"])["enviados"], 1)
            self.assertIsNone(sus._fila(correos["sin_fila"]))



class Calendario(unittest.TestCase):
    def test_macro_y_balances(self):
        calendario.ESTADO["caido_hasta"] = 0
        ev = calendario.macro(dt.date(2027, 1, 1), dt.date(2027, 1, 31))
        titulos = [e["titulo"] for e in ev]
        self.assertTrue(any("IPC" in t for t in titulos))
        self.assertTrue(any("FOMC" in t for t in titulos))
        self.assertTrue(all("2027-01" in e["fecha"] for e in ev))
        with patch.object(calendario, "_proximo_balance", side_effect=lambda s: "2027-01-20" if s == "AAPL" else None), \
             patch.object(calendario, "_nasdaq_dia", side_effect=lambda d: {"MSFT": "después del cierre"} if d == dt.date(2027, 1, 27) else {}), \
             patch.object(calendario, "_hoy", return_value=dt.date(2027, 1, 2)):
            r = calendario.eventos(["AAPL"], dias=30)
        bal = [e for e in r["eventos"] if e["tipo"] == "balance"]
        self.assertEqual([(e["ticker"], e["fecha"], e["fuente"]) for e in bal],
                         [("AAPL", "2027-01-20", "Yahoo Finance"), ("MSFT", "2027-01-27", "Nasdaq")])
        self.assertTrue(bal[0]["tuyo"])
        self.assertEqual(bal[1]["hora"], "después del cierre")
        with patch.object(calendario.requests, "get", side_effect=OSError("caído")):
            self.assertIsNone(calendario._nasdaq_dia(dt.date(2030, 1, 7)))

    def test_balances_sin_nasdaq_en_vivo_usa_la_copia(self):
        calendario.ESTADO["caido_hasta"] = 0
        with patch.object(calendario, "_nasdaq_dia", return_value=None) as vivo, \
             patch.object(calendario, "_proximo_balance", return_value=None), \
             patch.object(calendario, "_hoy", return_value=dt.date(2027, 1, 10)):
            r = calendario.eventos(["NFLX"], dias=30)
            calendario.eventos(["NFLX"], dias=30)
        self.assertEqual(vivo.call_count, 1)                 # después del primer fallo no insiste
        bal = {e["ticker"]: e for e in r["eventos"] if e["tipo"] == "balance"}
        self.assertEqual(bal["JPM"]["fecha"], "2027-01-14")
        self.assertEqual(bal["NFLX"]["hora"], "después del cierre")
        self.assertTrue(bal["NFLX"]["tuyo"])
        self.assertIn("MSFT", bal)
        calendario.ESTADO["caido_hasta"] = 0
        self.assertEqual(r["eventos"], sorted(r["eventos"], key=lambda e: (e["fecha"], e["tipo"] != "macro", e["titulo"])))


def cierres_falsos(simbolos):
    idx = pd.bdate_range(end=dt.date.today(), periods=300)
    rng = np.random.default_rng(1)
    c = pd.DataFrame({s: 100 * np.exp(np.cumsum(rng.normal(0.001, 0.02, 300))) for s in simbolos}, index=idx)
    v = pd.DataFrame({s: 1000.0 for s in simbolos}, index=idx)
    return c, v


class Herramientas(unittest.TestCase):
    def setUp(self):
        mapa_calor._CACHE.clear(); mapa_calor._DESCARGAS.clear()

    def test_rsi_y_metricas(self):
        sube = pd.Series(np.linspace(100, 200, 60), index=pd.bdate_range("2026-01-01", periods=60))
        self.assertEqual(herramientas._rsi(sube), 100.0)
        m = herramientas.metricas(sube, pd.Series(10.0, index=sube.index), sube.index[-1].date())
        self.assertTrue(m["sobre_sma50"])
        self.assertEqual(m["dist_max"], 0.0)
        self.assertEqual(m["monto"], round(float((sube * 10).tail(20).mean())))

    def test_screener_dow(self):
        with patch.object(mapa_calor, "_cierres", side_effect=cierres_falsos):
            r = herramientas.screener("dow")
        self.assertEqual(len(r["filas"]), 30)
        self.assertTrue(all(0 <= f["rsi"] <= 100 for f in r["filas"]))
        self.assertTrue({"ytd", "a1", "vol", "dist_max", "sobre_sma200"} <= set(r["filas"][0]))

    def test_comparar_en_pesos_y_dolares(self):
        idx = pd.bdate_range(end=dt.date.today(), periods=300)
        series = {"AAPL.BA": pd.Series(np.linspace(100, 150, 300), index=idx), "GGAL.BA": pd.Series(np.linspace(100, 80, 300), index=idx)}
        with patch("tradingagents_ar.datos.mercado.precios", side_effect=lambda y, h, d: pd.DataFrame({"Close": series[y]})), \
             patch("tradingagents_ar.datos.mercado.serie_ccl", return_value=pd.Series(np.linspace(1000, 1500, 300), index=idx)):
            ars = herramientas.comparar(["AAPL", "GGAL"], "ars", 365)
            usd = herramientas.comparar(["AAPL", "GGAL"], "usd", 365)
        self.assertEqual(ars["series"]["AAPL"][0], 100.0)
        self.assertGreater(ars["metricas"]["AAPL"]["retorno"], 0)
        self.assertLess(usd["metricas"]["AAPL"]["retorno"], ars["metricas"]["AAPL"]["retorno"])
        self.assertEqual(ars["correlacion"]["AAPL"]["AAPL"], 1.0)

    def test_ranking_con_noticias(self):
        filas = [{"ticker": t, "nombre": t, "sector": "X", "pct": p, "precio": 1.0, "monto": 10} for t, p in
                 (("A", 9.0), ("B", -7.0), ("C", 2.0), ("D", -1.0))]
        filas[0]["nombre"] = "Empresa Alfa"
        hoy = dt.datetime.now(herramientas.AR).date().isoformat()
        with patch.object(mapa_calor, "calcular", return_value={"filas": filas, "moneda": "USD", "hora": "h", "fuente": "f"}), \
             patch("tradingagents_ar.datos.noticias.lista", return_value=[{"titulo": "Empresa Alfa publicó balance", "fuente": "F", "link": "https://n", "fecha": hoy}, {"titulo": "Nota de otro activo", "fuente": "F", "link": "https://n", "fecha": hoy}]):
            r = herramientas.ranking("sp500", n=2)
        self.assertEqual([f["ticker"] for f in r["suben"]], ["A", "C"])
        self.assertEqual([f["ticker"] for f in r["bajan"]], ["B", "D"])
        self.assertEqual([n["titulo"] for n in r["suben"][0]["noticias"]], ["Empresa Alfa publicó balance"])
        self.assertEqual(r["suben"][1]["noticias"], [])

    def test_ranking_descarta_colisiones_de_ticker(self):
        hoy = "2026-12-21"
        def nota(titulo, fecha=hoy, link="https://news.example"):
            return {"titulo": titulo, "fecha": fecha, "link": link}
        with patch("tradingagents_ar.datos.noticias.lista", return_value=[nota("Audi A3 en Argentina"),
                nota("A3 Mercados anunció nuevos contratos"), nota("A3 Mercados noticia vieja", "2025-12-21"),
                nota("A3 Mercados enlace inválido", link="javascript:bad")]) as buscar:
            res = herramientas._noticias_ranking({"ticker": "A3", "nombre": "A3"}, hoy)
            self.assertEqual([n["titulo"] for n in res], ["A3 Mercados anunció nuevos contratos"])
            self.assertIn('"A3 Mercados"', buscar.call_args.args[0])

    def test_mapa_cartera(self):
        v = {"posiciones": [{"ticker": "GGAL", "tipo": "local", "valor_ars": 100000, "peso": .5, "precio": 5000},
                            {"ticker": "AAPL", "tipo": "cedear", "valor_ars": 100000, "peso": .5, "precio": 17000},
                            {"ticker": "XXXX", "tipo": "otro", "valor_ars": 0}]}
        with patch.object(herramientas.alertas if hasattr(herramientas, "alertas") else alertas, "cotizaciones", return_value=PRECIOS):
            m = herramientas.mapa_cartera(v)
        self.assertEqual(len(m["filas"]), 2)
        self.assertEqual({f["sector"] for f in m["filas"]}, {"Acciones argentinas", "CEDEARs"})
        self.assertLess(m["variacion_pct"], 0)          # +1 % y -6 % con el mismo peso


@unittest.skipUnless(os.getenv("DATABASE_URL") == "sqlite-local" and os.getenv("TA_SIN_PRECALENTAR") == "1"
                     and os.getenv("SQLITE_PATH"), "Requiere DB SQLite aislada")
class Rutas(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import app as A
        self.A, self.cli = A, TestClient(A.app)
        self.email = uuid.uuid4().hex + "@example.invalid"
        self.h = {"x-sesion": A.db.crear_sesion(self.email)}
        mapa_calor._CACHE.clear()

    def test_alertas_http(self):
        with patch.object(alertas, "cotizaciones", return_value=PRECIOS):
            r = self.cli.post("/api/alertas", headers=self.h, json={"ticker": "GGAL", "tipo": "debajo", "valor": 4000})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()["alertas"]), 1)
        aid = r.json()["alertas"][0]["id"]
        self.assertEqual(self.cli.get("/api/alertas").status_code, 401)
        self.assertEqual(self.cli.delete(f"/api/alertas/{aid}", headers=self.h).json()["alertas"], [])

    def test_tareas_con_token(self):
        with patch.dict(os.environ, {"TAREA_TOKEN": ""}):
            self.assertEqual(self.cli.post("/api/tareas/alertas").status_code, 401)
        with patch.dict(os.environ, {"TAREA_TOKEN": "x"}):
            self.assertEqual(self.cli.post("/api/tareas/alertas").status_code, 401)
            self.assertEqual(self.cli.post("/api/tareas/resumen?token=mal").status_code, 401)
            with patch.object(alertas, "cotizaciones", return_value=PRECIOS):
                self.assertEqual(self.cli.post("/api/tareas/alertas?token=x").status_code, 200)
                self.assertEqual(self.cli.post("/api/tareas/alertas", headers={"Authorization": "Bearer x"}).status_code, 200)
            self.assertEqual(self.cli.get("/api/tareas/resumen").status_code, 401)
            self.assertEqual(self.cli.get("/api/tareas/resumen", headers={"Authorization": "Bearer x"}).status_code, 200)

    def test_preferencia_resumen(self):
        r = self.cli.post("/api/preferencias", headers=self.h, json={"resumen_diario": True})
        self.assertTrue(r.json()["resumen_diario"])

    def test_calendario_http(self):
        from tradingagents_ar import calendario
        with patch.object(calendario, "balances", return_value=[]):
            r = self.cli.get("/api/calendario", headers=self.h)
            for _ in range(20):
                if r.status_code != 202:
                    break
                r = self.cli.get("/api/calendario", headers=self.h)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("eventos", r.json())

    def test_calculo_que_falla_responde_503_y_no_202_para_siempre(self):
        from tradingagents_ar import herramientas
        mapa_calor._CACHE.clear(); mapa_calor._ERRORES.clear()
        with patch.object(herramientas, "ranking", side_effect=RuntimeError("sin cotizaciones")):
            r = self.cli.get("/api/ranking?universo=dow")
        self.assertEqual(r.status_code, 503)
        self.assertIn("sin cotizaciones", r.json()["detail"])

    def test_herramientas_piden_sesion_y_parametros(self):
        self.assertEqual(self.cli.get("/api/screener?universo=dow").status_code, 401)
        self.assertEqual(self.cli.get("/api/comparar?tickers=AAPL").status_code, 401)
        self.assertEqual(self.cli.get("/api/comparar?tickers=AAPL", headers=self.h).status_code, 400)
        self.assertEqual(self.cli.get("/api/ranking?universo=nada").status_code, 400)
        self.assertEqual(self.cli.get("/api/portafolio/mapa", headers=self.h).status_code, 404)


if __name__ == "__main__":
    unittest.main()
