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
from tradingagents_ar.datos import ruedas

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
        aciertos._LISTO = publicos._LISTO = False
        db.iniciar()
        self.C = precios()
        self.lista = [f"T{i}" for i in range(8)]
        self.p1 = patch.object(aciertos, "LISTA", self.lista); self.p1.start()
        self.rng = np.random.default_rng(11)

    def tearDown(self):
        self.p1.stop()
        db._conn_sqlite.close(); db._conn_sqlite = None
        self.env.stop(); self.tmp.cleanup()

    def cartel(self, t, f):
        d = pd.Timestamp(f)
        if d not in self.C.index:
            return None
        return {"simbolo": t, "nombre": t, "fecha": f, "precio": float(self.C.at[d, t]), "clase": "empresa", "plazos": {k: (str(self.rng.choice(["COMPRAR", "MANTENER", "VENDER"], p=[.4, .35, .25])), 50) for k in PLAZOS},
                "rangos": {k: (float(self.C.at[d, t]) * .9, float(self.C.at[d, t]) * 1.1) for k in PLAZOS}}

    def serie(self, sim, desde, hasta):
        return self.C[sim].loc[desde:hasta]

    def anotar(self, dia, cartel=None):
        with patch.object(aciertos, "_ahora", return_value=dt.datetime.combine(dia, dt.time(20), AR)):
            return aciertos.anotar(dia.isoformat(), cartel or self.cartel)

    def llenar(self, n):
        for d in DIAS[:n]:
            self.anotar(d.date())
        aciertos.cerrar(DIAS[n - 1].date().isoformat(), self.serie)


class Registro(Base):
    def test_lo_anotado_no_cambia_nunca(self):
        self.llenar(12)
        fijo = lambda: db.ejecutar("SELECT ticker, fecha, plazo, decision, puntaje, precio, anotado, version, bajo, alto, datos, huella FROM aciertos ORDER BY 1,2,3", todos=True)  # noqa: E731
        antes = fijo()
        res = db.ejecutar("SELECT ticker, fecha, plazo, final_pct FROM aciertos WHERE final_pct IS NOT NULL ORDER BY 1,2,3", todos=True)
        self.C *= 1.004                                             # la fuente «corrige» toda la historia
        self.anotar(DIAS[5].date(), lambda t, f: {**self.cartel(t, f), "precio": 1.0})
        aciertos.cerrar(DIAS[20].date().isoformat(), self.serie)
        self.assertEqual(fijo(), antes)
        self.assertEqual([r for r in db.ejecutar("SELECT ticker, fecha, plazo, final_pct FROM aciertos WHERE final_pct IS NOT NULL ORDER BY 1,2,3", todos=True) if r in res], res)
        for r in antes:
            self.assertEqual(r["huella"], aciertos.huella(r["ticker"], r["fecha"], r["plazo"], r["decision"], r["puntaje"], r["precio"], r["anotado"], r["version"]))

    def test_precio_revisado_y_split(self):
        with patch.object(aciertos, "LISTA", ["T0", "T1"]):
            self.anotar(DIAS[0].date())
        p0, p1 = float(self.C.iat[0, 0]), float(self.C.iat[0, 1])
        self.C["T0"] *= 1.01                                       # corrección de 1%
        self.C["T1"] /= 4                                          # split 4 a 1
        aciertos.cerrar(DIAS[1].date().isoformat(), self.serie)
        f = {r["ticker"]: r for r in db.ejecutar("SELECT * FROM aciertos WHERE plazo='1d'", todos=True)}
        self.assertAlmostEqual(f["T0"]["final_pct"], (float(self.C.iat[1, 0]) / p0 - 1) * 100, places=1)      # vale el precio anotado
        self.assertIn("corrigió", f["T0"]["aviso"]); self.assertEqual(f["T0"]["precio"], p0)
        self.assertAlmostEqual(f["T1"]["final_pct"], (float(self.C.iat[1, 1]) / float(self.C.iat[0, 1]) - 1) * 100, places=1)
        self.assertIn("split", f["T1"]["aviso"]); self.assertEqual(f["T1"]["precio"], p1)

    def test_faltas_y_cobertura(self):
        def c(t, f):
            if t == "T0":
                raise ConnectionError("x")
            return None if t == "T1" else {**self.cartel(t, f), "fecha": "2027-01-01"} if t == "T2" else {**self.cartel(t, f), "precio": math.nan} if t == "T3" else self.cartel(t, f)
        self.anotar(DIAS[0].date(), c)
        self.anotar(DIAS[2].date())                                # el día 1 no corrió nada
        with patch.object(aciertos, "_ahora", return_value=dt.datetime.combine(DIAS[3].date(), dt.time(9), AR)):
            r = aciertos.cobertura(aciertos._version())
        self.assertEqual((r["previstos"], r["anotados"]), (24, 12))
        self.assertEqual({(x["fecha"], x["ticker"]) for x in r["faltas"]}, {(DIAS[0].date().isoformat(), f"T{i}") for i in range(4)} | {(DIAS[1].date().isoformat(), "Todos")})
        self.assertEqual(len({x["motivo"] for x in r["faltas"]}), 5)

    def test_versiones_no_se_mezclan(self):
        self.llenar(3)
        with patch.object(aciertos, "_version", return_value="otra"):
            for d in DIAS[3:5]:
                self.anotar(d.date())
            aciertos.cerrar(DIAS[8].date().isoformat(), self.serie)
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
                v = (self.C[f["activo"]].iloc[i] / self.C[f["activo"]].iloc[i - m] - 1) * 100
                self.assertAlmostEqual(float(f["variacion_pct"]), v, places=1); self.assertEqual(f["fecha_resultado"], DIAS[i].date().isoformat())
                self.assertAlmostEqual(float(f["sp500_pct"]), (self.C["SPY"].iloc[i] / self.C["SPY"].iloc[i - m] - 1) * 100, places=1)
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
    def test_se_sigue_con_su_precio_y_no_se_reescribe(self):
        d = {"plazos": {k: {"nombre": PLAZOS[k][0], "decision": "COMPRAR", "puntaje": 70} for k in PLAZOS}, "decision": "COMPRAR", "resumen": "x"}
        fi = {"dato_del": DIAS[0].date().isoformat(), "precio": float(self.C.iat[0, 0]), "simbolo": "T0", "abierto": False, "plazos": d["plazos"], "plazo": "1a", "cambios": {}}
        publicos.tarea(dt.datetime.combine(DIAS[1].date(), dt.time(9), AR), lambda t, f: {"id": "a" * 32, "decision": d}, armar=lambda *a: fi)
        antes = db.ejecutar("SELECT * FROM publicos", todos=True)
        self.assertEqual(publicos.seguir(DIAS[0].date().isoformat(), self.serie), 0)
        self.assertEqual(publicos.seguir(DIAS[30].date().isoformat(), self.serie), 3)
        self.assertEqual(publicos.seguir(DIAS[30].date().isoformat(), self.serie), 0)
        r = {x["plazo"]: x for x in db.ejecutar("SELECT * FROM publicos_resultados", todos=True)}
        self.assertAlmostEqual(r["1m"]["final_pct"], (self.C.iat[21, 0] / self.C.iat[0, 0] - 1) * 100, places=1); self.assertEqual(r["1m"]["cierre"], DIAS[21].date().isoformat())
        self.assertEqual(db.ejecutar("SELECT * FROM publicos", todos=True), antes)

    def test_no_sigue_un_precio_de_mitad_de_rueda(self):
        fi = {"dato_del": DIAS[0].date().isoformat(), "precio": 1.0, "simbolo": "T0", "abierto": True, "plazos": {"1d": {"decision": "COMPRAR"}}, "plazo": "1d"}
        publicos.tarea(dt.datetime.combine(DIAS[0].date(), dt.time(14), AR), lambda t, f: {"id": "b" * 32, "decision": {"decision": "COMPRAR", "plazos": fi["plazos"]}}, armar=lambda *a: fi)
        self.assertEqual(publicos.seguir(DIAS[9].date().isoformat(), self.serie), 0)

    def test_calendario(self):
        self.assertEqual(publicos.de_que_toca(dt.date(2027, 1, 4)), publicos.ORDEN[4])          # el 1/1 no hubo rueda y no consume turno
        fi = {"plazos": {}, "abierto": True, "dato_del": "2027-01-04"}
        an = lambda t, f: {"id": "c" * 32, "decision": {"decision": "COMPRAR", "plazos": {"1d": {}}}}  # noqa: E731
        self.assertEqual(publicos.tarea(dt.datetime(2027, 1, 4, 9), an, armar=lambda *a: fi), "listo " + publicos.ORDEN[4])
        self.assertEqual(publicos.tarea(dt.datetime(2027, 1, 18, 9), an, armar=lambda *a: fi), "no toca")      # feriado en Nueva York


if __name__ == "__main__":
    unittest.main()
