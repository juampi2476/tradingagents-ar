"""Correcciones del 26/12: datos ausentes, límites, costos y validez prospectiva."""
import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tradingagents_ar import aciertos, db, expectativas as X, instrumentos as I
from tradingagents_ar.agentes import evaluacion as EV, puntaje as S
from tradingagents_ar.backtest import costo_fraccion
from tradingagents_ar.datos import contexto, mercado

FECHA = "2026-12-24"


def cierres(dias=420, freq="B", semilla=7):
    r = np.random.default_rng(semilla).normal(.0004, .012, dias)
    return pd.Series(100 * np.exp(r.cumsum()), index=pd.date_range(end=FECHA, periods=dias, freq=freq))


class Datos(unittest.TestCase):
    def test_ccl_no_existe_ni_se_arrastra(self):
        c = cierres().to_frame("Close")
        for fx in (pd.Series(dtype=float), pd.Series(1000., index=c.index[:-10]),
                   pd.Series(1000., index=c.index[-20:])):
            with patch.object(mercado, "serie_ccl", return_value=fx):
                if len(fx) < 60 or (c.index[-1] - fx.index[-1]).days > 4:
                    self.assertLess(len(mercado.serie_en_usd(c, FECHA)), 60)
                with self.assertRaisesRegex(ValueError, "dólar CCL"):
                    EV.reunir(I.resolver_analisis("ALUA", "local"), {"df": c}, FECHA)

    def test_ccl_contiguo_sin_rellenar_futuro(self):
        c = cierres().to_frame("Close")
        fx = pd.Series(1000., index=c.index).drop(c.index[-20:-10])
        with patch.object(mercado, "serie_ccl", return_value=fx):
            u = mercado.serie_en_usd(c, FECHA)
            self.assertLess(len(u), 20)
            self.assertEqual(u.index[-1], c.index[-1])
            self.assertAlmostEqual(u.iloc[-1], c.Close.iloc[-1] / 1000)
        with patch.object(mercado, "serie_ccl", return_value=pd.Series([1000.], index=[c.index[-1] + pd.Timedelta(days=1)])):
            self.assertTrue(mercado.serie_en_usd(c, FECHA).empty)

    def test_ccl_valido_convierte_y_conserva_precio_actual(self):
        c = cierres().to_frame("Close")
        fx = pd.Series(np.linspace(900, 1300, len(c)), index=c.index)
        with patch.object(mercado, "serie_ccl", return_value=fx), patch.object(mercado, "precios", return_value=c),              patch.object(contexto, "numeros", return_value={"clase": "argentina"}), patch.object(contexto, "_cierre", return_value=pd.Series(dtype=float)),              patch.object(contexto, "balance_en_dias", return_value=None), patch.object(EV, "_balances", return_value={}):
            r = EV.calcular(I.resolver_analisis("ALUA", "local"), {"df": c}, FECHA)
        self.assertAlmostEqual(r["precio"], c.Close.iloc[-1])
        self.assertIn("dólares CCL", r["nota"])

    def test_volatilidad_cero_y_precios_invalidos(self):
        for datos in (pd.Series(100., index=cierres().index),
                      cierres().where(lambda v: v != v.iloc[-1], -100),
                      cierres().where(lambda v: v != v.iloc[-1], np.inf)):
            with self.assertRaises(ValueError):
                S.medir(datos)
        self.assertEqual(S._rsi([100.] * 100, 100.), 50.)

    def test_costos_coinciden(self):
        for tk, tipo, esperado in (("AAPL", "exterior", .2), ("BTC-USD", "exterior", .4), ("IBIT", "exterior", .2), ("GGAL", "local", 1.37), ("AAPL", "cedear", 1.37)):
            inst = I.resolver_analisis(tk, tipo)
            self.assertAlmostEqual(S.costo_ida_vuelta(inst, 100), 200 * costo_fraccion(inst, 100))
            self.assertAlmostEqual(S.costo_ida_vuelta(inst, 100), esperado)

    def test_clases_sin_perfil_remoto(self):
        with patch("tradingagents_ar.datos.fundamentales.perfil", side_effect=RuntimeError("sin red")):
            for tk, tipo, clase in (("IBIT","cedear","cripto"),("IBIT","exterior","cripto"),("QQQ","cedear","etf"),("GLD","cedear","oro"),("ALUA","local","argentina"),("AAPL","exterior","empresa")):
                self.assertEqual(contexto.clase_de(I.resolver_analisis(tk,tipo)), clase)

    def test_ibit_exterior_no_mezcla_calendarios(self):
        c = cierres()
        larga = cierres(1400, "D")
        inst = I.resolver_analisis("IBIT", "exterior")
        with patch.object(contexto, "numeros", return_value={"clase":"cripto"}), patch.object(contexto, "_cierre", return_value=larga):
            ins = EV.reunir(inst, {"df":c.to_frame("Close")}, FECHA)
        self.assertFalse(ins["serie"]["siete"])
        h = larga[larga.index.dayofweek < 5]
        self.assertAlmostEqual(ins["serie"]["sl"], np.log(h).diff().tail(1250).std())

    def test_puntaje_no_es_confianza(self):
        c = cierres()
        with patch.object(contexto,"numeros",return_value={"clase":"empresa"}), patch.object(contexto,"_cierre",return_value=c),              patch.object(contexto,"balance_en_dias",return_value=None), patch.object(EV,"_balances",return_value={}):
            cal = EV.calcular(I.resolver_analisis("AAPL","exterior"), {"df":c.to_frame("Close")}, FECHA)
        d = EV.armar(cal,"1a",{})
        self.assertIsNone(d["confianza"])
        self.assertFalse(d["confianza_calibrada"])
        self.assertEqual(d["version_puntaje"],S.VERSION)
        self.assertEqual(d["puntaje"],cal["plazos"]["1a"]["puntaje"])


class BlackLitterman(unittest.TestCase):
    def test_senales_de_cualquier_plazo_no_modifican_mu(self):
        cartera = {"posiciones":[{"ticker":"AAPL","tipo":"cedear","valor_ars":100}, {"ticker":"QQQ","tipo":"cedear","valor_ars":100}]}
        def serie(t,d,h): return cierres(200,"W-FRI",7 if t=="AAPL" else 8)
        with patch.object(X,"_serie_usd",side_effect=serie):
            base = X.calcular(cartera,FECHA,usar_valuacion=False)
            for k in ("1d","1s","1m","1a"):
                a = X.calcular(cartera,FECHA,analisis_agentes={"AAPL":{"decision":"COMPRAR","confianza":.99,"plazo":k,"puntaje":99}},usar_valuacion=False)
                self.assertEqual(a["bl"],base["bl"])
                self.assertEqual(a["mu"],base["mu"])
                f = a["fichas"][0]
                self.assertEqual("agente_informativo" in f,k=="1a")
            u = X.calcular(cartera,FECHA,vistas_usuario={"AAPL":{"retorno":30,"confianza":"media"}},usar_valuacion=False)
            self.assertNotEqual(u["mu"],base["mu"])

    def test_solo_informe_anual_vigente_y_mismo_instrumento(self):
        import app
        p = {"posiciones":[{"ticker":"IBIT"}]}
        v = {"posiciones":[{"ticker":"IBIT","tipo":"cedear"}]}
        h = [{"id":"exterior","fecha":FECHA,"creado":FECHA+"T18:00:00+00:00","tipo":"exterior"},
             {"id":"viejo","fecha":"2025-01-01","creado":FECHA+"T18:00:00+00:00","tipo":"cedear"},
             {"id":"ok","fecha":FECHA,"creado":FECHA+"T18:00:00+00:00","tipo":"cedear"}]
        d = {"decision":{"plazo":"1d","decision":"VENDER","plazos":{"1a":{"decision":"COMPRAR","puntaje":75}}}}
        with patch.object(app,"_hoy",return_value=FECHA), patch.object(db,"historial",return_value=h),              patch.object(db,"leer_analisis",return_value=d) as leer, patch.object(X,"calcular",side_effect=lambda *args:args[-1]):
            r=app._expectativas("prueba",p,v,.04)
        leer.assert_called_once_with("ok")
        self.assertEqual(r["IBIT"]["decision"],"COMPRAR")
        self.assertEqual(r["IBIT"]["plazo"],"1a")


class Registro(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{"SQLITE_PATH":self.tmp.name+"/t.sqlite","TA_SIN_PRECALENTAR":"1"})
        self.env.start()
        db._conn_sqlite=None
        aciertos._LISTO=False
        db.iniciar()

    def tearDown(self):
        if db._conn_sqlite is not None:
            db._conn_sqlite.close()
        db._conn_sqlite=None
        aciertos._LISTO=False
        self.env.stop()
        self.tmp.cleanup()

    def registro(self, fecha):
        return {"fecha":fecha,"simbolo":"AAA","nombre":"AAA","precio":100.,"plazos":{"1d":("COMPRAR",80)}}

    def test_no_retroactividad_ni_antes_del_cierre(self):
        f="2026-12-28"
        with patch.object(aciertos,"LISTA",["AAA"]), patch.object(aciertos,"_ahora",return_value=dt.datetime(2026,12,28,20,tzinfo=aciertos.AR)):
            self.assertEqual(aciertos.anotar("2026-12-24",lambda *a:self.registro("2026-12-24")),0)
            self.assertEqual(aciertos.anotar(f,lambda *a:self.registro("2026-12-24")),0)
            self.assertEqual(aciertos.anotar(f,lambda *a:self.registro(f)),1)
            self.assertEqual(aciertos.anotar(f,lambda *a:self.registro(f)),0)
        with patch.object(aciertos,"_ahora",return_value=dt.datetime(2026,12,29,15,tzinfo=aciertos.AR)):
            self.assertEqual(aciertos.anotar("2026-12-29",lambda *a:self.registro("2026-12-29")),0)
        r=db.ejecutar("SELECT * FROM aciertos",uno=True)
        self.assertEqual((r["prospectivo"],r["version"]),(1,f"{S.VERSION}.{aciertos.METODO}"))   # v11: también cambia si cambia la forma de medir
        self.assertEqual(dt.datetime.fromisoformat(r["anotado"]).astimezone(aciertos.AR).date().isoformat(),f)

    def test_migracion_conserva_y_excluye_registros_viejos(self):
        db.ejecutar("""CREATE TABLE aciertos (ticker TEXT, fecha TEXT, plazo TEXT, simbolo TEXT, nombre TEXT,
                    decision TEXT, puntaje INTEGER, precio REAL, cierre TEXT, final_pct REAL, anotado TEXT, PRIMARY KEY(ticker,fecha,plazo))""")
        db.ejecutar("INSERT INTO aciertos VALUES (?,?,?,?,?,?,?,?,?,?,?)",("AAA","2026-12-23","1d","AAA","AAA","COMPRAR",80,100,"2026-12-24",10,"2026-12-26"))
        aciertos.iniciar()
        r=aciertos.resumen("1d")
        self.assertEqual((r["cerrados"],r["aciertos"],r["registros_previos_excluidos"]),(0,0,1))
        self.assertEqual(db.ejecutar("SELECT final_pct FROM aciertos",uno=True)["final_pct"],10)
        aciertos._LISTO=False
        aciertos.iniciar()
        self.assertEqual(aciertos.resumen("1d")["registros_previos_excluidos"],1)

    def test_no_cierra_con_precios_futuros(self):
        f="2026-12-28"
        with patch.object(aciertos,"LISTA",["AAA"]), patch.object(aciertos,"_ahora",return_value=dt.datetime(2026,12,28,20,tzinfo=aciertos.AR)):
            self.assertEqual(aciertos.anotar(f,lambda *a:self.registro(f)),1)
        # v11: el resultado se mide desde la primera apertura posterior a la señal (29/12) y cierra al final de esa rueda
        s=pd.DataFrame({"Open":[100.,100.,109.],"Close":[100.,110.,50.]},index=pd.to_datetime([f,"2026-12-29","2026-12-30"]))
        self.assertEqual(aciertos.cerrar(f,lambda *a:s),0)                    # el mismo día de la señal no hay nada que cerrar
        self.assertEqual(aciertos.cerrar("2026-12-29",lambda *a:s.iloc[:1]),0)      # sin el precio de ese día tampoco
        self.assertEqual(aciertos.abrir("2026-12-28",lambda *a:s),0)          # la apertura del 28 es anterior a la señal: no sirve
        self.assertEqual(aciertos.abrir("2026-12-29",lambda *a:s),1)
        self.assertEqual(aciertos.cerrar("2026-12-30",lambda *a:s),1)
        self.assertAlmostEqual(db.ejecutar("SELECT final_pct FROM aciertos",uno=True)["final_pct"],10)      # y no mira el precio del 30/12
        r=aciertos.resumen("1d")
        self.assertEqual((r["aciertos"],r["referencia_comprar"]["subieron"]),(1,1))


if __name__ == "__main__":
    unittest.main()
