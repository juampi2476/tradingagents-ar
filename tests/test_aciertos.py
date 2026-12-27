"""Aciertos: el registro no se toca, las cuentas se rehacen por otro camino y no se afirma nada sin muestra. Precios sintéticos, con semilla fija."""
import csv
import datetime as dt
import io
import math
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import aciertos, db, estadistica as X, publicos
from tradingagents_ar.agentes.puntaje import PLAZOS
from tradingagents_ar.datos import eventos, ruedas

DIAS = pd.DatetimeIndex(ruedas.entre(dt.date(2027, 1, 4), dt.date(2028, 6, 30)))
AR = aciertos.AR


def precios(n=8, semilla=3):
    rng = np.random.default_rng(semilla)
    bolsa = rng.normal(.0003, .009, len(DIAS))
    c = pd.DataFrame({f"T{i}": 50 * np.exp(np.cumsum(.8 * bolsa + rng.normal(0, .013, len(DIAS)))) for i in range(n)}, index=DIAS)
    c["SPY"], c["ARGT"] = 500 * np.exp(np.cumsum(bolsa)), 80 * np.exp(np.cumsum(bolsa * .7 + rng.normal(0, .01, len(DIAS))))
    return c


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"SQLITE_PATH": self.tmp.name + "/t.sqlite", "TA_SIN_PRECALENTAR": "1"})
        self.env.start()
        db._conn_sqlite = None
        aciertos._LISTO = publicos._LISTO = eventos._LISTO = False
        db.iniciar()
        self.C = precios()
        self.O = self.C.shift(1).bfill() * np.exp(np.random.default_rng(8).normal(0, .004, self.C.shape))      # cada apertura es distinta del cierre anterior
        self.splits = []                                           # lo que confirma la fuente independiente
        self.lista = [f"T{i}" for i in range(8)]
        self.p1 = patch.object(aciertos, "LISTA", self.lista); self.p1.start()
        self.rng = np.random.default_rng(11)

    def tearDown(self):
        self.p1.stop()
        db._conn_sqlite.close(); db._conn_sqlite = None
        aciertos._LISTO = publicos._LISTO = eventos._LISTO = False
        self.env.stop(); self.tmp.cleanup()

    def cartel(self, t, f):
        d = pd.Timestamp(f)
        if d not in self.C.index:
            return None
        return {"simbolo": t, "nombre": t, "fecha": f, "precio": float(self.C.at[d, t]), "clase": "empresa", "plazos": {k: (str(self.rng.choice(["COMPRAR", "MANTENER", "VENDER"], p=[.4, .35, .25])), 50) for k in PLAZOS},
                "rangos": {k: (float(self.C.at[d, t]) * .9, float(self.C.at[d, t]) * 1.1) for k in PLAZOS}}

    def serie(self, sim, desde, hasta):
        return pd.DataFrame({"Open": self.O[sim], "Close": self.C[sim]}).loc[desde:hasta]

    def buscar(self, sim, desde, hasta):
        return [x[1:] for x in self.splits if x[0] == sim and desde < x[1] <= hasta]

    def activa(self, dia, hora=12):
        with patch.object(aciertos, "_ahora", return_value=dt.datetime.combine(dia, dt.time(hora), AR)):
            return aciertos.activar()

    def pasar(self, i, j):
        """Del día i al j: cada noche se anota la apertura de esa rueda y al final se cierran los plazos vencidos."""
        for d in DIAS[i:j]:
            aciertos.abrir(d.date().isoformat(), self.serie)
        return aciertos.cerrar(DIAS[j - 1].date().isoformat(), self.serie, None, self.buscar)

    def anotar(self, dia, cartel=None):
        with patch.object(aciertos, "_ahora", return_value=dt.datetime.combine(dia, dt.time(20), AR)):
            return aciertos.anotar(dia.isoformat(), cartel or self.cartel)

    def llenar(self, n):
        self.activa(DIAS[0].date())
        for d in DIAS[:n]:
            self.anotar(d.date())
            aciertos.abrir(d.date().isoformat(), self.serie)
        aciertos.cerrar(DIAS[n - 1].date().isoformat(), self.serie, None, self.buscar)


class Registro(Base):
    def test_lo_anotado_no_cambia_nunca(self):
        self.llenar(12)
        campos = ", ".join((*aciertos.FIRMA, "huella"))
        fijo = lambda: db.ejecutar(f"SELECT {campos} FROM aciertos ORDER BY ticker, fecha, plazo", todos=True)  # noqa: E731
        antes = fijo()
        res = db.ejecutar("SELECT ticker, fecha, plazo, entrada, final_pct FROM aciertos WHERE final_pct IS NOT NULL ORDER BY 1,2,3", todos=True)
        self.C *= 1.004; self.O *= 1.004                           # la fuente «corrige» toda la historia
        self.anotar(DIAS[5].date(), lambda t, f: {**self.cartel(t, f), "precio": 1.0})
        self.pasar(12, 21)
        self.assertEqual(fijo(), antes)
        self.assertEqual([x for x in db.ejecutar("SELECT ticker, fecha, plazo, entrada, final_pct FROM aciertos WHERE final_pct IS NOT NULL ORDER BY 1,2,3", todos=True) if x in res], res)

    def test_la_huella_cubre_toda_la_senal(self):
        with patch.object(aciertos, "LISTA", ["T0"]):
            self.anotar(DIAS[0].date(), lambda t, f: {**self.cartel(t, f), "datos": {k: {"rsi": [55, 60]} for k in PLAZOS}})
        self.assertEqual(aciertos.resumen("1d")["huellas"], {"n": 1, "mal": 0})
        f = db.ejecutar("SELECT * FROM aciertos WHERE plazo='1d'", uno=True)
        self.assertEqual(f["huella"], aciertos.huella(f))
        for c in aciertos.FIRMA:                                    # cambiar cualquier dato la rompe
            otro = {"puntaje": 51, "precio": f["precio"] + .0001, "bajo": 1.0, "alto": 1.0, "datos": '{"rsi": [56, 60]}'}.get(c, "x")
            self.assertNotEqual(aciertos.huella({**f, c: otro}), f["huella"], c)
        db.ejecutar("UPDATE aciertos SET alto=alto+1 WHERE plazo='1d'")
        self.assertEqual(aciertos.resumen("1d")["huellas"], {"n": 1, "mal": 1})
        # y se puede rehacer solo con el CSV, sin usar el código de la página
        import hashlib, json
        db.ejecutar("UPDATE aciertos SET alto=alto-1 WHERE plazo='1d'")
        x = list(csv.DictReader(io.StringIO(aciertos.en_csv("1d"))))[0]
        de = {"metodo": "metodo", "version": "version", "ticker": "activo", "simbolo": "simbolo", "nombre": "nombre", "clase": "clase", "fecha": "fecha_senal", "anotado": "anotado_utc", "plazo": "plazo", "decision": "cartel",
              "precio": "precio_referencia_usd", "bajo": "rango_bajo", "alto": "rango_alto", "datos": "datos_usados"}
        y = {**{k: x[v] for k, v in de.items()}, "puntaje": int(x["puntaje"])}
        self.assertEqual("h2:" + hashlib.sha256(json.dumps(y, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest(), x["huella"])

    def _dos(self):
        with patch.object(aciertos, "LISTA", ["T0", "T1", "T2"]):
            self.anotar(DIAS[0].date())
        aciertos.abrir(DIAS[1].date().isoformat(), self.serie)
        return {x["ticker"]: x for x in db.ejecutar("SELECT * FROM aciertos WHERE plazo='1s'", todos=True)}

    def _escalar(self, t, k):
        self.C[t] /= k; self.O[t] /= k

    def test_revision_grande_no_es_un_split(self):
        """La auditoría: una revisión mayor a 10% se tomaba por split. Ahora hace falta que otra fuente lo confirme."""
        a = self._dos()
        real = {t: (self.C.at[DIAS[5], t] / a[t]["entrada"] - 1) * 100 for t in a}
        self._escalar("T0", 1.25); self._escalar("T1", 4); self._escalar("T2", 1.005)
        self.splits = [("T1", DIAS[3].date().isoformat(), 4.0, "Nasdaq")]
        self.pasar(2, 6)
        f = {x["ticker"]: x for x in db.ejecutar("SELECT * FROM aciertos WHERE plazo='1s'", todos=True)}
        self.assertIsNone(f["T0"]["final_pct"]); self.assertIn("ninguna otra fuente confirma", f["T0"]["traba"])      # no evaluable
        self.assertAlmostEqual(f["T1"]["final_pct"], real["T1"], places=3); self.assertIn("Nasdaq", f["T1"]["aviso"]); self.assertEqual(f["T1"]["escala"], 4)
        self.assertIn("corrigió", f["T2"]["aviso"]); self.assertAlmostEqual(f["T2"]["final_pct"], (self.C.at[DIAS[5], "T2"] / a["T2"]["entrada"] - 1) * 100, places=3)
        for t in f:
            self.assertEqual((f[t]["precio"], f[t]["entrada"]), (a[t]["precio"], a[t]["entrada"]))      # lo anotado, intacto
        r = aciertos.resumen("1s")
        self.assertEqual((r["trabados"], r["cerrados"]), (1, 2))
        self.assertEqual({x["activo"]: x["estado"] for x in csv.DictReader(io.StringIO(aciertos.en_csv("1s")))}, {"T0": "no evaluable", "T1": "evaluado", "T2": "evaluado"})
        self.splits.append(("T0", DIAS[2].date().isoformat(), 1.25, "SEC"))      # si después aparece la confirmación, se completa
        self.pasar(6, 7)
        self.assertAlmostEqual(db.ejecutar("SELECT final_pct FROM aciertos WHERE plazo='1s' AND ticker='T0'", uno=True)["final_pct"], real["T0"], places=3)

    def test_split_confirmado_que_la_fuente_no_refleja(self):
        self._dos()
        self.splits = [("T0", DIAS[3].date().isoformat(), 10.0, "Nasdaq")]
        self.pasar(2, 6)
        f = db.ejecutar("SELECT final_pct, traba FROM aciertos WHERE plazo='1s' AND ticker='T0'", uno=True)
        self.assertIsNone(f["final_pct"]); self.assertIn("todavía no lo refleja", f["traba"])

    def test_se_mide_desde_un_precio_operable(self):
        a = self._dos()["T0"]
        self.assertEqual((a["fecha"], a["entrada_fecha"]), (DIAS[0].date().isoformat(), DIAS[1].date().isoformat()))
        self.assertEqual(a["entrada"], float(self.O.at[DIAS[1], "T0"])); self.assertEqual(a["precio"], float(self.C.at[DIAS[0], "T0"])); self.assertNotEqual(a["entrada"], a["precio"])
        self.pasar(2, 6)
        f = db.ejecutar("SELECT * FROM aciertos WHERE plazo='1d' AND ticker='T0'", uno=True)
        self.assertEqual(f["cierre"], DIAS[1].date().isoformat())
        self.assertAlmostEqual(f["final_pct"], (self.C.at[DIAS[1], "T0"] / self.O.at[DIAS[1], "T0"] - 1) * 100, places=3)
        self.assertAlmostEqual(f["ref_pct"], (self.C.at[DIAS[1], "T0"] / self.C.at[DIAS[0], "T0"] - 1) * 100, places=3)
        self.assertAlmostEqual(f["sp_pct"], (self.C.at[DIAS[1], "SPY"] / self.O.at[DIAS[1], "SPY"] - 1) * 100, places=3)

    def test_primera_apertura_despues_de_publicar(self):
        N = lambda *x: ruedas.proxima_apertura(dt.datetime(*x, tzinfo=AR)).isoformat()  # noqa: E731
        self.assertEqual(N(2026, 12, 28, 8, 0), "2026-12-28")       # antes de abrir (11:30 acá, 9:30 allá)
        self.assertEqual(N(2026, 12, 28, 11, 29), "2026-12-28"); self.assertEqual(N(2026, 12, 28, 11, 30), "2026-12-29"); self.assertEqual(N(2026, 12, 28, 20, 0), "2026-12-29")
        self.assertEqual(N(2027, 7, 6, 10, 30), "2027-07-07")       # en verano de EE.UU. abre 10:30 de acá
        self.assertEqual(N(2026, 12, 24, 20, 0), "2026-12-28"); self.assertEqual(N(2026, 12, 31, 20, 0), "2027-01-04")

    def test_dividendo_desconocido_no_es_cero(self):
        self._dos()
        fin = DIAS[5].date().isoformat()
        div = {"T0": {"pagos": [(DIAS[1].date().isoformat(), 9.0), (DIAS[3].date().isoformat(), 2.0)], "hasta": fin}, "T1": None, "T2": {"pagos": [], "hasta": fin}}
        for d in DIAS[2:6]:
            aciertos.abrir(d.date().isoformat(), self.serie)
        aciertos.cerrar(fin, self.serie, lambda s: div[s], self.buscar)
        f = {x["ticker"]: x for x in db.ejecutar("SELECT * FROM aciertos WHERE plazo='1s'", todos=True)}
        self.assertAlmostEqual(f["T0"]["total_pct"] - f["T0"]["final_pct"], 2 / f["T0"]["entrada"] * 100, places=3)      # el del día de la compra no se cobra
        self.assertIsNone(f["T1"]["total_pct"]); self.assertIsNotNone(f["T1"]["final_pct"]); self.assertEqual(f["T2"]["total_pct"], f["T2"]["final_pct"])
        self.assertIsNone(aciertos.dividendos_entre({"pagos": [], "hasta": "2027-01-05"}, "2027-01-04", "2027-01-08"))      # la fuente no llega hasta el final

    def test_yahoo_vacio_no_es_que_no_paga(self):
        from types import SimpleNamespace as N
        from tradingagents_ar import dividendos
        for h, espera in ((pd.DataFrame(), None), (pd.DataFrame({"Close": [1.0], "Dividends": [0.0], "Stock Splits": [0.0]}, index=pd.to_datetime(["2027-01-04"])), [])):
            with patch("tradingagents_ar.dividendos.cacheado", lambda k, f, ttl_horas: f()), patch("yfinance.Ticker", return_value=N(history=lambda **k: h, calendar={})):
                x = dividendos._bajar("X")
            self.assertEqual(x and x["pagos"], espera)

    def test_faltas_y_cobertura(self):
        def c(t, f):
            if t == "T0":
                raise ConnectionError("x")
            b = self.cartel(t, f)
            return None if t == "T1" else {**b, "fecha": "2027-01-01"} if t == "T2" else {**b, "precio": math.nan} if t == "T3" else {**b, "plazos": {k: v for k, v in b["plazos"].items() if k != "1a"}} if t == "T4" else b
        self.activa(DIAS[0].date())                                # la versión arranca el día 0, pero recién el día 1 anota algo
        self.anotar(DIAS[1].date(), c)
        self.anotar(DIAS[3].date())
        r = aciertos.cobertura(aciertos._version(), DIAS[4].date())
        self.assertEqual((r["desde"], r["ruedas"], r["previstos"]), (DIAS[0].date().isoformat(), 4, 4 * 8 * 6))
        P = {x["id"]: (x["anotados"], x["previstos"]) for x in r["por_plazo"]}
        self.assertEqual((P["1d"], P["1a"]), ((12, 32), (11, 32))); self.assertEqual(r["anotados"], 12 * 5 + 11)
        self.assertEqual({(x["fecha"], x["ticker"]) for x in r["faltas"]}, {(DIAS[1].date().isoformat(), f"T{i}") for i in range(5)} | {(DIAS[i].date().isoformat(), "Todos") for i in (0, 2)})
        self.assertIn("(1 año)", next(x["motivo"] for x in r["faltas"] if x["ticker"] == "T4"))

    def test_si_se_caen_los_proveedores(self):
        """Sin Nasdaq, sin SEC y sin Yahoo: ningún reparto se da por confirmado, ningún dividendo se da por cero y no se inventa un precio."""
        from tradingagents_ar import dividendos
        from tradingagents_ar.datos import eventos

        def cae(*a, **k):
            raise OSError("sin conexión")
        with patch.object(eventos, "_nasdaq", cae), patch.object(eventos, "_sec", cae), patch.object(eventos, "_yahoo", cae):
            r, motivo = eventos.escala("AAA", "2026-01-05", "2026-02-05", 100.0, 50.0)
            self.assertIsNone(r)
            self.assertTrue(motivo)
        with patch.object(dividendos, "_bajar", cae):
            self.assertIsNone(aciertos.dividendos_entre(None, "2026-01-05", "2026-02-05"))
        self.assertEqual(aciertos.abrir("2026-12-29", cae), 0)
        self.assertEqual(aciertos.cerrar("2026-12-29", cae), 0)

    def test_cobertura_sin_una_sola_senal(self):
        self.activa(DIAS[0].date())
        r = aciertos.cobertura(aciertos._version(), DIAS[3].date())
        self.assertEqual((r["previstos"], r["anotados"], len(r["faltas"])), (3 * 8 * 6, 0, 3))

    def test_cada_version_cuenta_desde_que_se_activa(self):
        self.assertTrue(self.activa(DIAS[0].date())); self.assertFalse(self.activa(DIAS[1].date()))
        with patch.object(aciertos, "_version", return_value="nueva"):
            self.activa(DIAS[3].date(), 21)                        # después de las 19:30: ese día todavía era de la anterior
        self.assertEqual(aciertos.cobertura(aciertos._version(), DIAS[9].date())["ruedas"], 4)
        self.assertEqual(aciertos.cobertura("nueva", DIAS[9].date())["ruedas"], 5)

    def test_versiones_no_se_mezclan(self):
        self.llenar(3)
        with patch.object(aciertos, "_version", return_value="otra"):
            for d in DIAS[3:5]:
                self.anotar(d.date())
            self.pasar(3, 9)
            n = aciertos.resumen("1d")
        self.assertEqual((n["cerrados"], n["version"]), (16, "otra"))
        v = aciertos.resumen("1d", version=[x for x in n["versiones"] if x != "otra"][0])
        self.assertEqual(v["cerrados"], 24)
        self.assertEqual({h["version"] for h in v["historial"]}, {v["version"]})

    def test_feriados_no_cuentan(self):
        self.assertFalse(ruedas.abre(dt.date(2027, 1, 1))); self.assertFalse(ruedas.abre(dt.date(2027, 3, 26))); self.assertTrue(ruedas.abre(dt.date(2027, 3, 25)))
        with patch.object(aciertos, "_ahora", return_value=dt.datetime(2027, 1, 18, 20, tzinfo=AR)):      # día de Martin Luther King
            self.assertEqual(aciertos.tarea(), "no toca")


class Cuentas(Base):
    def test_se_rehacen_por_otro_camino(self):
        """Con el CSV y los precios se recalcula todo sin usar el código de la página."""
        self.llenar(60)
        for k in ("1d", "1s", "1m"):
            r = aciertos.resumen(k)
            F = list(csv.DictReader(io.StringIO(aciertos.en_csv(k))))
            self.assertEqual(len(F), 480)
            m, bien, jug, sube, vara = PLAZOS[k][1], 0, 0, 0, []
            for f in F:
                i = DIAS.get_loc(f["fecha_senal"]) + m
                if i >= 60:
                    self.assertEqual((f["estado"], f["variacion_pct"], f["acerto"]), ("pendiente", "", "")); continue
                e = i - m + 1                                      # la rueda siguiente a la señal
                self.assertEqual((f["fecha_apertura_operable"], float(f["apertura_operable_usd"])), (DIAS[e].date().isoformat(), float(self.O[f["activo"]].iloc[e])))
                v = (self.C[f["activo"]].iloc[i] / self.O[f["activo"]].iloc[e] - 1) * 100
                self.assertAlmostEqual(float(f["variacion_pct"]), v, places=1); self.assertEqual(f["fecha_resultado"], DIAS[i].date().isoformat())
                self.assertAlmostEqual(float(f["sp500_pct"]), (self.C["SPY"].iloc[i] / self.O["SPY"].iloc[e] - 1) * 100, places=1)
                vara.append(float(f["sp500_pct"]))
                if f["cartel"] != "MANTENER":
                    ok = v > 0 if f["cartel"] == "COMPRAR" else v < 0
                    jug += 1; bien += ok; sube += v > 0
                    self.assertEqual(f["acerto"], "si" if ok else "no")
            self.assertEqual((r["jugados"], r["aciertos"], r["errores"], r["referencia_comprar"]["subieron"]), (jug, bien, jug - bien, sube))
            self.assertEqual((r["abiertos"], r["cerrados"]), (8 * m, 480 - 8 * m)); self.assertAlmostEqual(r["vara"]["sp"], np.mean(vara), places=1)
            self.assertEqual(sum(h["n"] for h in r["histograma"]), r["cerrados"]); self.assertEqual(sum(r["frecuencia"].values()), 480)
            self.assertEqual(sum(a["aciertos"] for a in r["por_activo"]), bien)

    def test_muestra_chica_no_muestra_nada(self):
        self.llenar(3)
        r = aciertos.resumen("1d")
        self.assertLess(r["jugados"], aciertos.MINIMO)
        for k in ("intervalo", "movimientos", "histograma", "evolucion", "vara", "rangos"):
            self.assertIsNone(r[k], k)

    def test_cien_senales_solapadas_no_alcanzan(self):
        self.llenar(60)                                            # a un mes: cientos de señales, pero menos de 3 períodos que no se pisan
        r = aciertos.resumen("1m")
        self.assertGreater(r["jugados"], 150); self.assertIsNone(r["intervalo"]); self.assertLess(r["muestra"]["independientes"], X.BLOQUES_MINIMOS)
        self.assertIsNotNone(aciertos.resumen("1d")["intervalo"])

    def test_el_intervalo_no_descubre_lo_que_no_hay(self):
        """Carteles al azar: casi nunca puede decir que le gana (o pierde) a comprar siempre. Y el margen es más ancho que el binomial ingenuo."""
        rng, avisos, anchos, reps = np.random.default_rng(5), 0, [], 120
        for _ in range(reps):
            fechas = np.repeat(np.arange(260), 20)
            comun = np.repeat(rng.normal(0, 1, 260), 20)
            r = pd.Series(comun + rng.normal(0, .8, 5200))
            r5 = r.groupby(np.tile(np.arange(20), 260)).transform(lambda s: s[::-1].rolling(5, min_periods=1).sum()[::-1])      # plazo de 5 ruedas: se pisan
            compra = np.repeat(rng.random(260) < .6, 20)
            sube = (r5 > 0).to_numpy()
            x = X.intervalo(fechas, np.where(compra, sube, ~sube), sube, 5, veces=600)
            avisos += x["lectura"] != "no se distingue de comprar siempre"
            anchos.append(x["aciertos"][1] - x["aciertos"][0])
        self.assertLessEqual(avisos / reps, .06)
        self.assertGreater(np.mean(anchos), 3 * 2 * 1.96 * math.sqrt(.25 / 5200) * 100)


class SimulacionGuardada(Base):
    def test_faltantes_y_dividendos(self):
        self.llenar(20)
        fin = DIAS[19].date().isoformat()
        pre = lambda s, a, z: pd.DataFrame() if s in ("T6", "T7") else self.serie(s, a, z)  # noqa: E731
        import json
        for div, hay in ((lambda s: {"pagos": [], "hasta": fin}, True), (lambda s: None if s == "T3" else {"pagos": [], "hasta": fin}, False)):
            aciertos.simular(fin, pre, div)
            d = json.loads(db.ejecutar("SELECT datos FROM aciertos_simulacion WHERE plazo='1d'", uno=True)["datos"])
            self.assertEqual(d["sin_precio"], ["T6", "T7"]); self.assertEqual(d["con_dividendos"]["carteles"] is not None, hay); self.assertEqual(d["dividendos_desconocidos"], [] if hay else ["T3"])
        q = [self.C.at[DIAS[19], f"T{i}"] / self.O.at[DIAS[1], f"T{i}"] for i in range(6)]
        self.assertAlmostEqual(d["comprar_todo"]["rendimiento"], (2 / 8 + sum(q) / 8 * (1 - aciertos.COSTO_LADO) - 1) * 100, places=2)


class Simulacion(unittest.TestCase):
    D = pd.bdate_range("2027-01-04", periods=5)

    def marco(self, **k):
        return pd.DataFrame(k, index=self.D, dtype=float)

    def test_a_mano(self):
        """Dos activos, mitad y mitad. Se compra A el día 2 a la apertura (110, no al cierre de 100 en que salió la señal) y se vende el día 4."""
        ab, ci = self.marco(A=[99, 110, 120, 130, 90], B=[50] * 5), self.marco(A=[100, 115, 125, 128, 80], B=[50] * 5)
        s = pd.DataFrame({"A": ["COMPRAR", "MANTENER", "VENDER"], "B": ["VENDER", "VENDER", "MANTENER"]}, index=self.D[:3])
        c = .0015
        r = X.simular(s, ab, ci, c)
        acc = .5 * (1 - c) / 110
        esperado = [.5 + acc * 115, .5 + acc * 125, .5 + acc * 130 * (1 - c), .5 + acc * 130 * (1 - c)]
        np.testing.assert_allclose(r["neto"].to_numpy(), esperado, rtol=1e-12)
        np.testing.assert_allclose(r["bruto"].iloc[-1], .5 + .5 / 110 * 130, rtol=1e-12)
        self.assertEqual(r["operaciones"], 2)                      # vender lo que no se tiene no hace nada: no hay ventas en corto

    def test_mismo_universo_y_mismo_capital(self):
        """La auditoría: si faltaban precios, «comprar todo» repartía el capital entre menos activos. Ahora las dos dejan esa parte en efectivo."""
        ab, ci = self.marco(A=[100, 100, 110, 120, 130]), self.marco(A=[100, 105, 115, 125, 200])
        lista = ["A", "B", "C", "D"]                               # B, C y D no tienen precio
        s = pd.DataFrame("COMPRAR", index=self.D[:1], columns=lista)
        e, t = X.simular(s, ab, ci, .001)["neto"], X.comprar_y_mantener(ab, ci, self.D[0], .001, universo=lista)
        pd.testing.assert_series_equal(e, t)
        self.assertAlmostEqual(t.iloc[-1], .75 + .25 * .999 / 100 * 200)

    def test_dividendos_y_primera_apertura(self):
        ab = ci = self.marco(A=[100] * 5)
        s = pd.DataFrame({"A": ["COMPRAR"]}, index=self.D[:1])
        d = self.marco(A=[np.nan, 5, np.nan, 2, np.nan])           # el del día 2 no se cobra: se compró ese mismo día
        self.assertAlmostEqual(X.simular(s, ab, ci, 0, d)["neto"].iloc[-1], 1.02)
        self.assertAlmostEqual(X.simular(s, ab, ci, 0)["neto"].iloc[-1], 1.0)

    def test_metricas(self):
        self.assertIsNone(X.metricas(pd.Series([1.01, .99]))["sharpe"])
        e = pd.Series(np.cumprod(1 + np.random.default_rng(1).normal(.0005, .01, 300)))
        m, r = X.metricas(e), pd.concat([pd.Series([1.0]), e]).pct_change().dropna()
        self.assertAlmostEqual(m["sharpe"], r.mean() / r.std() * 252 ** .5, places=2)
        pico, peor = 1.0, 0.0
        for v in e:
            pico = max(pico, v); peor = min(peor, v / pico - 1)
        self.assertAlmostEqual(m["peor_caida"], peor * 100, places=2)

    def test_nunca_mira_el_futuro(self):
        rng = np.random.default_rng(2); D = pd.bdate_range("2027-01-04", periods=80)
        ci = pd.DataFrame(100 * np.exp(np.cumsum(rng.normal(0, .01, (80, 3)), axis=0)), index=D, columns=list("ABC")); ab = ci.shift(1).fillna(100)
        s = pd.DataFrame(rng.choice(["COMPRAR", "MANTENER", "VENDER"], (80, 3)), index=D, columns=list("ABC"))
        e = X.simular(s, ab, ci, .001)["neto"]
        ci2, ab2, s2 = ci.copy(), ab.copy(), s.copy(); ci2.iloc[50:] *= 3; ab2.iloc[50:] *= 3; s2.iloc[49:] = "VENDER"
        pd.testing.assert_series_equal(X.simular(s2, ab2, ci2, .001)["neto"].iloc[:49], e.iloc[:49])


class Publicos(Base):
    def _publicar(self, momento, dato, **k):
        d = {"plazos": {x: {"nombre": PLAZOS[x][0], "decision": "COMPRAR", "puntaje": 70} for x in PLAZOS}, "decision": "COMPRAR", "resumen": "x"}
        fi = lambda t, d_, ia, pub: {"dato_del": DIAS[dato].date().isoformat(), "precio": float(self.C.iat[dato, 0]), "simbolo": "T0", "abierto": False, "plazos": d["plazos"], "plazo": "1a", "cambios": {}, "generado": pub.isoformat(), **k}  # noqa: E731
        return publicos.tarea(momento, lambda t, f: {"id": "a" * 32, "decision": d}, armar=fi)

    def test_se_sigue_desde_la_apertura_posterior_y_no_se_reescribe(self):
        self._publicar(dt.datetime.combine(DIAS[1].date(), dt.time(9), AR), 0)      # sale a la mañana del día 1, con el cierre del día 0
        antes = db.ejecutar("SELECT * FROM publicos", todos=True)
        seg = lambda i: publicos.seguir(DIAS[i].date().isoformat(), self.serie, self.buscar)  # noqa: E731
        self.assertEqual(seg(0), 0); self.assertEqual(seg(1), 1); self.assertEqual(seg(30), 2); self.assertEqual(seg(30), 0)
        r = {x["plazo"]: x for x in db.ejecutar("SELECT * FROM publicos_seguimiento", todos=True)}
        self.assertEqual({x["entrada_fecha"] for x in r.values()}, {DIAS[1].date().isoformat()})
        self.assertEqual(r["1a"]["entrada"], float(self.O.iat[1, 0]))
        self.assertAlmostEqual(r["1m"]["final_pct"], (self.C.iat[21, 0] / self.O.iat[1, 0] - 1) * 100, places=3); self.assertEqual(r["1m"]["cierre"], DIAS[21].date().isoformat())
        self.assertAlmostEqual(r["1m"]["ref_pct"], (self.C.iat[21, 0] / self.C.iat[0, 0] - 1) * 100, places=3)
        self.assertEqual(db.ejecutar("SELECT * FROM publicos", todos=True), antes)
        self.assertEqual(antes[0]["huella"], publicos.huella(antes[0]["ticker"], antes[0]["fecha"], antes[0]["ficha"]))

    def test_publicada_con_la_rueda_abierta_entra_al_dia_siguiente(self):
        self._publicar(dt.datetime.combine(DIAS[0].date(), dt.time(14), AR), 0, abierto=True)
        publicos.seguir(DIAS[1].date().isoformat(), self.serie, self.buscar)
        self.assertEqual({x["entrada_fecha"] for x in db.ejecutar("SELECT * FROM publicos_seguimiento", todos=True)}, {DIAS[1].date().isoformat()})

    def test_revision_sin_confirmar(self):
        self._publicar(dt.datetime.combine(DIAS[1].date(), dt.time(9), AR), 0)
        publicos.seguir(DIAS[2].date().isoformat(), self.serie, self.buscar)
        self.C["T0"] /= 1.3; self.O["T0"] /= 1.3
        self.assertEqual(publicos.seguir(DIAS[8].date().isoformat(), self.serie, self.buscar), 0)
        self.assertIn("confirma", db.ejecutar("SELECT traba FROM publicos_seguimiento WHERE plazo='1s'", uno=True)["traba"])

    def test_calendario(self):
        self.assertEqual(publicos.de_que_toca(dt.date(2027, 1, 4)), publicos.ORDEN[4])          # el 1/1 no hubo rueda y no consume turno
        fi = {"plazos": {}, "abierto": True, "dato_del": "2027-01-04", "generado": "2027-01-04T12:00:00+00:00"}
        an = lambda t, f: {"id": "c" * 32, "decision": {"decision": "COMPRAR", "plazos": {"1d": {}}}}  # noqa: E731
        self.assertEqual(publicos.tarea(dt.datetime(2027, 1, 4, 9), an, armar=lambda *a: fi), "listo " + publicos.ORDEN[4])
        self.assertEqual(publicos.tarea(dt.datetime(2027, 1, 18, 9), an, armar=lambda *a: fi), "no toca")      # feriado en Nueva York


class Splits(Base):
    FILAS = [("T0", "2027-02-01", 4.0), ("ZZZ", "2027-02-01", 2.0)]

    def test_leer_el_ratio(self):
        for t, e in (("3 : 1", 3), ("1:20", .05), ("5-for-4", 1.25), ("1:0", None), ("", None), (None, None)):
            self.assertEqual(eventos.ratio(t), e, t)

    def test_solo_vale_confirmado_por_otra_fuente(self):
        with patch.object(eventos, "_yahoo", return_value=[("2027-03-01", 2.0)]), patch.object(eventos, "_sec", return_value=[]):
            self.assertEqual(eventos.verificados("T0", "2027-01-04", "2027-06-01"), [])          # lo dice solo la fuente de los precios
            self.assertEqual(eventos.registrar(["T0"], lambda: self.FILAS), 1)
            self.assertEqual(eventos.verificados("T0", "2027-01-04", "2027-06-01"), [("2027-02-01", 4.0, "Nasdaq")])
            self.assertEqual(eventos.verificados("T0", "2027-02-01", "2027-06-01"), [])          # el mismo día de la apertura ya está en la escala nueva
        for oficial, n in (([("2027-03-10", 2.0)], 1), ([("2027-03-10", 3.0)], 0), ([("2025-03-10", 2.0)], 0)):
            with patch.object(eventos, "_yahoo", return_value=[("2027-03-01", 2.0)]), patch.object(eventos, "_sec", return_value=oficial):
                self.assertEqual(len(eventos.verificados("T1", "2027-01-04", "2027-06-01")), n, oficial)

    def test_el_ratio_tiene_que_explicar_el_salto(self):
        ev = lambda *a: [("2027-02-01", 4.0, "Nasdaq")]  # noqa: E731
        self.assertEqual(eventos.escala("X", "2027-01-04", "2027-06-01", 100, 25, ev)[0], 4)
        self.assertIsNone(eventos.escala("X", "2027-01-04", "2027-06-01", 100, 50, ev)[0])
        self.assertIsNone(eventos.escala("X", "2027-01-04", "2027-06-01", 100, 95, lambda *a: [])[0])
        self.assertEqual(eventos.escala("X", "2027-01-04", "2027-06-01", 100, 100.05, lambda *a: []), (1.0, ""))


class RuedaAbiertaYCalendario(Base):
    """Auditoría de la v11: un precio de mitad de rueda no es un cierre, y el vencimiento sale del calendario y no de los días que trae la fuente."""

    def en(self, dia, h, m=0):
        return patch.object(aciertos, "_ahora", return_value=dt.datetime.combine(dia, dt.time(h, m), AR))

    def test_un_movimiento_normal_durante_la_rueda_no_es_un_split(self):
        d0, d1 = DIAS[5], DIAS[6]
        cierre_ayer, cierre_hoy = float(self.C.at[d0, "T0"]), float(self.C.at[d1, "T0"])
        s = aciertos._limpia(self.serie("T0", DIAS[0], DIAS[12]), DIAS[12].date().isoformat())
        base = {"fecha": d1.date().isoformat(), "entrada_fecha": DIAS[7].date().isoformat(), "entrada": float(self.O.at[DIAS[7], "T0"])}
        for mov in (.88, .97, 1.06, 1.5):                       # a mitad de rueda valía 12% menos, 3% menos, 6% más, 50% más que al cierre
            a = {**base, "precio": cierre_hoy * mov, "control_fecha": d0.date().isoformat(), "control": cierre_ayer}
            r = aciertos.medir(s, a, 1, DIAS[12].date().isoformat(), self.buscar, "T0")
            self.assertIsNone(r["traba"], mov)
            self.assertAlmostEqual(r["ref_pct"], (float(self.C.at[DIAS[7], "T0"]) / (cierre_hoy * mov) - 1) * 100, places=3)
            self.assertAlmostEqual(r["final_pct"], (float(self.C.at[DIAS[7], "T0"]) / float(self.O.at[DIAS[7], "T0"]) - 1) * 100, places=3)
            self.assertIsNotNone(aciertos.medir(s, {k: v for k, v in a.items() if "control" not in k}, 1, DIAS[12].date().isoformat(), self.buscar, "T0")["traba"], "con un cierre sí sería una revisión")
        # una revisión de verdad se sigue viendo, porque se compara cierre contra cierre
        self.assertIn("ninguna otra fuente", aciertos.medir(s, {**base, "precio": cierre_hoy, "control_fecha": d0.date().isoformat(), "control": cierre_ayer * 2}, 1, DIAS[12].date().isoformat(), self.buscar, "T0")["traba"])
        # y un split confirmado también corrige el precio de mitad de rueda
        self.splits = [("T0", DIAS[8].date().isoformat(), 2.0, "Nasdaq")]
        r = aciertos.medir(s, {**base, "entrada": base["entrada"] * 2, "precio": cierre_hoy * .97 * 2, "control_fecha": d0.date().isoformat(), "control": cierre_ayer * 2}, 1, DIAS[12].date().isoformat(), self.buscar, "T0")
        self.assertAlmostEqual(r["ref_pct"], (float(self.C.at[DIAS[7], "T0"]) / (cierre_hoy * .97) - 1) * 100, places=3)

    def test_analisis_publicado_con_el_mercado_abierto(self):
        """De punta a punta: la ficha guarda un precio de las 13:00 que está 8% lejos del cierre de ese día."""
        import json
        publicos.iniciar()
        d = DIAS[6].date()
        serie = [[x.date().isoformat(), float(v)] for x, v in self.C["T0"].iloc[:6].items()] + [[d.isoformat(), float(self.C.at[DIAS[6], "T0"]) * .92]]
        fi = {"generado": dt.datetime.combine(d, dt.time(13), AR).isoformat(), "simbolo": "T0", "dato_del": d.isoformat(), "precio": serie[-1][1], "abierto": True, "serie": serie, "plazos": {k: {} for k in PLAZOS}}
        db.ejecutar("INSERT INTO publicos (fecha, ticker, nombre, slug, ficha) VALUES (?,?,?,?,?)", (d.isoformat(), "T0", "T0", "t0", json.dumps(fi)))
        publicos.seguir(DIAS[8].date().isoformat(), self.serie, self.buscar)
        r = db.ejecutar("SELECT * FROM publicos_seguimiento WHERE plazo='1d'", uno=True)
        self.assertIsNone(r["traba"])
        self.assertEqual((r["entrada_fecha"], r["cierre"]), (DIAS[7].date().isoformat(),) * 2)
        self.assertAlmostEqual(r["ref_pct"], (float(self.C.at[DIAS[7], "T0"]) / fi["precio"] - 1) * 100, places=3)

    def test_la_rueda_en_curso_no_tiene_cierre(self):
        d = DIAS[0].date()
        for h, hay in ((12, False), (17, False), (19, True)):       # enero: Nueva York cierra a las 18 de la Argentina
            with self.en(d, h):
                x = aciertos._limpia(self.serie("T0", DIAS[0], DIAS[0]), d.isoformat())[d.isoformat()]
            self.assertIsNotNone(x[0]); self.assertEqual(x[1] is not None, hay, h)
        self.assertTrue(ruedas.cerrada(dt.date(2027, 11, 26), dt.datetime(2027, 11, 26, 15, 30, tzinfo=AR)))      # rueda corta: cierra a las 13 de Nueva York
        self.assertFalse(ruedas.cerrada(dt.date(2027, 7, 6), dt.datetime(2027, 7, 6, 16, 30, tzinfo=AR)))
        self.assertTrue(ruedas.cerrada(dt.date(2027, 7, 6), dt.datetime(2027, 7, 6, 17, 30, tzinfo=AR)))          # horario de verano: una hora antes

    def test_pedir_el_cierre_a_mitad_de_rueda_no_cierra_nada(self):
        self.activa(DIAS[0].date()); self.anotar(DIAS[0].date())
        d = DIAS[1].date()
        with self.en(d, 14):
            aciertos.abrir(d.isoformat(), self.serie)
            self.assertEqual(aciertos.cerrar(d.isoformat(), self.serie, None, self.buscar), 0)
        self.assertEqual(db.ejecutar("SELECT count(*) AS n FROM aciertos WHERE final_pct IS NOT NULL OR traba IS NOT NULL", uno=True)["n"], 0)
        with self.en(d, 20):
            self.assertEqual(aciertos.cerrar(d.isoformat(), self.serie, None, self.buscar), 8)

    def test_si_falta_un_dia_del_indice_la_fecha_no_se_corre(self):
        """El S&P 500 sin cotización en la entrada, en el medio y en el vencimiento: el resultado del activo es el mismo y en la misma fecha."""
        self.activa(DIAS[0].date()); self.anotar(DIAS[0].date())
        n = PLAZOS["1s"][1]
        fin = DIAS[n].date().isoformat()                            # la entrada es DIAS[1]: a n ruedas vence en DIAS[n]
        self.assertEqual(aciertos.vence(DIAS[1].date().isoformat(), n), fin)
        for falta in ([DIAS[1]], [DIAS[3]], [DIAS[n]], [DIAS[1], DIAS[2], DIAS[n]]):
            db.ejecutar("UPDATE aciertos SET entrada=NULL, entrada_fecha=NULL, final_pct=NULL, cierre=NULL, traba=NULL, sp_pct=NULL, vara_pct=NULL")
            con_hueco = lambda s, a, z, f=falta: self.serie(s, a, z).drop(index=f, errors="ignore") if s == "SPY" else self.serie(s, a, z)  # noqa: E731
            for d in DIAS[1:n + 2]:
                aciertos.abrir(d.date().isoformat(), con_hueco)
            aciertos.cerrar(DIAS[n + 1].date().isoformat(), con_hueco, None, self.buscar)
            f = db.ejecutar("SELECT * FROM aciertos WHERE ticker='T0' AND plazo='1s'", uno=True)
            self.assertEqual(f["cierre"], fin, falta)
            self.assertAlmostEqual(f["final_pct"], (float(self.C.at[DIAS[n], "T0"]) / float(self.O.at[DIAS[1], "T0"]) - 1) * 100, places=3)
            esperado = round((float(self.C.at[DIAS[n], "SPY"]) / float(self.O.at[DIAS[1], "SPY"]) - 1) * 100, 4)
            self.assertEqual(f["sp_pct"], None if DIAS[1] in falta or DIAS[n] in falta else esperado)      # sin inventar la referencia
            aciertos.cerrar(DIAS[n + 2].date().isoformat(), self.serie, None, self.buscar)                 # cuando el dato aparece se completa, con las mismas fechas
            g = db.ejecutar("SELECT * FROM aciertos WHERE ticker='T0' AND plazo='1s'", uno=True)
            self.assertEqual((g["sp_pct"], g["vara_pct"], g["cierre"], g["final_pct"]), (esperado, esperado, fin, f["final_pct"]))

    def test_si_falta_el_dia_del_activo_no_se_usa_otro(self):
        self.activa(DIAS[0].date()); self.anotar(DIAS[0].date())
        n = PLAZOS["1s"][1]
        hueco = lambda s, a, z: self.serie(s, a, z).drop(index=[DIAS[n]], errors="ignore") if s == "T0" else self.serie(s, a, z)  # noqa: E731
        aciertos.abrir(DIAS[1].date().isoformat(), hueco)
        aciertos.cerrar(DIAS[n + 3].date().isoformat(), hueco, None, self.buscar)
        f = db.ejecutar("SELECT * FROM aciertos WHERE ticker='T0' AND plazo='1s'", uno=True)
        self.assertIsNone(f["final_pct"]); self.assertIn("Falta el cierre", f["traba"])

    def test_vencimientos_con_feriados(self):
        self.assertEqual(aciertos.vence("2026-12-23", 3), "2026-12-28")       # Navidad y fin de semana
        self.assertEqual(aciertos.vence("2027-03-25", 2), "2027-03-29")       # Viernes Santo
        self.assertEqual(aciertos.vence("2027-07-02", 2), "2027-07-06")       # la Independencia cae domingo: feriado el lunes
        self.assertEqual(aciertos.vence("2025-01-08", 2), "2025-01-10")       # duelo nacional, cargado a mano

    def test_la_simulacion_no_pierde_dias_por_el_indice(self):
        self.llenar(15)
        hueco = lambda s, a, z: self.serie(s, a, z).drop(index=[DIAS[7]], errors="ignore") if s == "SPY" else self.serie(s, a, z)  # noqa: E731
        import json
        r = []
        for f in (self.serie, hueco):
            aciertos.simular(DIAS[14].date().isoformat(), f, lambda s: None)
            r.append(json.loads(db.ejecutar("SELECT datos FROM aciertos_simulacion WHERE plazo='1d'", uno=True)["datos"]))
        self.assertEqual(r[0]["carteles"], r[1]["carteles"]); self.assertEqual(r[0]["comprar_todo"], r[1]["comprar_todo"]); self.assertEqual(r[0]["hasta"], r[1]["hasta"])


if __name__ == "__main__":
    unittest.main()
