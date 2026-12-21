"""Pruebas de planes y suscripciones, sin red ni credenciales reales (la API de Mercado Pago se simula)."""
import datetime as dt
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from tradingagents_ar import db, suscripciones as sus

EMAIL = "cliente@example.invalid"
UTC = dt.timezone.utc


class Respuesta:
    def __init__(self, status=200, cuerpo=None):
        self.status_code = status
        self._j = cuerpo if cuerpo is not None else {}

    def json(self):
        return self._j


class MPFalso:
    """Simula /preapproval y /authorized_payments de Mercado Pago."""

    def __init__(self):
        self.subs, self.pagos, self.pedidos, self.n, self.devoluciones = {}, [], [], 0, []
        self.pago_actual = {}

    def __call__(self, metodo, url, json=None, headers=None, **kw):
        self.pedidos.append((metodo, url, json))
        ruta = url.replace(sus.API, "")
        if metodo == "POST" and ruta == "/preapproval":
            self.n += 1
            pid = f"2c93808{self.n:025d}"
            self.subs[pid] = {"id": pid, "status": "pending", "auto_recurring": dict(json["auto_recurring"]),
                              "payer_email": json["payer_email"], "reason": json["reason"]}
            return Respuesta(201, {**self.subs[pid], "init_point": f"https://www.mercadopago.com.ar/subscriptions/checkout?preapproval_id={pid}"})
        if ruta.startswith("/preapproval/"):
            pid = ruta.split("/")[2]
            if pid not in self.subs:
                return Respuesta(404, {"message": "not found"})
            if metodo == "PUT":
                if "status" in json:
                    self.subs[pid]["status"] = json["status"]
                if "auto_recurring" in json:
                    self.subs[pid]["auto_recurring"].update(json["auto_recurring"])
            return Respuesta(200, self.subs[pid])
        if metodo == "GET" and ruta.startswith("/v1/payments/"):
            pago_id=ruta.split("/")[3]
            for c in self.pagos:
                if str(c["payment"]["id"])==pago_id:
                    estado=self.pago_actual.get(pago_id,c["payment"]["status"])
                    return Respuesta(200,{"id":int(pago_id),"status":estado,
                                          "transaction_amount":5900,"transaction_amount_refunded":5900 if estado=="refunded" else 0})
            return Respuesta(404,{})
        if ruta.startswith("/v1/payments/") and ruta.endswith("/refunds"):
            self.devoluciones.append(ruta.split("/")[3])
            for c in self.pagos:
                if str(c["payment"]["id"]) == ruta.split("/")[3]:
                    c["payment"]["status"] = "refunded"
                    self.pago_actual[str(c["payment"]["id"])] = "refunded"
            return Respuesta(201, {"id": 1, "status": "approved"})
        if ruta.startswith("/authorized_payments/search"):
            from urllib.parse import parse_qs, urlsplit
            filtros = parse_qs(urlsplit(ruta).query)
            pid = filtros["preapproval_id"][0]
            limite = int(filtros.get("limit", [12])[0])
            offset = int(filtros.get("offset", [0])[0])
            if not 1 <= limite <= 15 or offset < 0:
                return Respuesta(400, {"message": "invalid paging"})
            pagos = [p for p in self.pagos if p["preapproval_id"] == pid]
            return Respuesta(200, {"paging": {"offset": offset, "limit": limite, "total": len(pagos)},
                                   "results": pagos[offset:offset+limite]})
        if ruta.startswith("/authorized_payments/"):
            aid = ruta.split("/")[2]
            for p in self.pagos:
                if str(p["id"]) == aid:
                    return Respuesta(200, p)
            return Respuesta(404, {})
        return Respuesta(400, {"message": "ruta desconocida"})

    def autorizar(self, pid):
        self.subs[pid]["status"] = "authorized"

    def cobrar(self, pid, dias_atras=0, ok=True):
        fecha = (dt.datetime.now(UTC) - dt.timedelta(days=dias_atras)).isoformat()
        self.pagos.append({"id": 9000 + len(self.pagos), "preapproval_id": pid, "status": "processed", "date": fecha,
                           "payment": {"id": 777 + len(self.pagos), "status": "approved" if ok else "rejected"}})


class SuscripcionesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self._p(patch.dict(os.environ, {"SQLITE_PATH": tmp.name + "/t.sqlite", "SUSCRIPCIONES_ACTIVAS": "1",
                                        "MP_SUS_ACCESS_TOKEN": "TEST-token-falso", "MP_SUS_WEBHOOK_SECRET": "clave-aviso",
                                        "PUBLIC_URL": "https://staging.example.invalid"}))
        for k in ("MP_SUS_PAGADOR_PRUEBA",):
            os.environ.pop(k, None)
        self._p(patch.object(db, "ES_PG", False))
        self._p(patch.object(db, "_conn_sqlite", None))
        self._p(patch.object(sus, "_INICIADO", False))
        db.iniciar()
        self.addCleanup(lambda: db._conn_sqlite and db._conn_sqlite.close())
        self.mp = MPFalso()
        self._p(patch.object(sus.requests, "request", side_effect=self.mp))
        app = FastAPI()

        def sesion(req: Request):
            e = req.headers.get("x-test-email")
            if not e:
                raise HTTPException(401, "sin sesión")
            return e
        sus.register(app, sesion, lambda req: req.headers.get("x-test-email"))
        self.cli = TestClient(app)

    def _p(self, p):
        r = p.start()
        self.addCleanup(p.stop)
        return r

    def _vencer_prueba(self, email=EMAIL):
        sus._asegurar(email)
        db.ejecutar("UPDATE suscripciones SET prueba_hasta=? WHERE email=?",
                    ((dt.datetime.now(UTC) - dt.timedelta(days=1)).isoformat(), email))

    def _suscribir(self, plan="investor", email=EMAIL):
        r = self.cli.post("/api/suscripcion", json={"plan": plan, "confirmar_cambio": True}, headers={"x-test-email": email})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json(), list(self.mp.subs)[-1]

    # ---------------------------------------------------------------- planes y límites

    def test_sin_planes_activos_todos_tienen_todo(self):
        with patch.dict(os.environ, {"SUSCRIPCIONES_ACTIVAS": ""}):
            self.assertEqual(sus.plan_de(EMAIL)["plan"], "quantpro")
            sus.requiere_plan(EMAIL, "quant")
            for _ in range(50):
                sus.consumir_analisis(EMAIL)
            self.assertIsNone(sus.max_activos_cartera(EMAIL))

    def test_usuario_nuevo_tiene_7_dias_de_quant_pro(self):
        p = sus.plan_de(EMAIL)
        self.assertEqual((p["plan"], p["origen"]), ("quantpro", "prueba"))
        hasta = sus._fecha(p["prueba_hasta"])
        self.assertAlmostEqual((hasta - dt.datetime.now(UTC)).days, 6, delta=1)
        sus.requiere_plan(EMAIL, "quant")

    def test_prueba_vencida_pasa_a_free_con_limites(self):
        self._vencer_prueba()
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")
        with self.assertRaises(HTTPException) as c:
            sus.requiere_plan(EMAIL, "optimizar")
        self.assertEqual(c.exception.status_code, 402)
        self.assertIn("Investor", c.exception.detail)
        self.assertEqual(sus.max_activos_cartera(EMAIL), sus.CARTERA_FREE_MAX)
        for _ in range(3):
            sus.consumir_analisis(EMAIL)
        with self.assertRaises(HTTPException) as c:
            sus.consumir_analisis(EMAIL)
        self.assertEqual(c.exception.status_code, 402)
        self.assertEqual(sus.uso_mes(EMAIL), 3)       # el intento rechazado no cuenta

    def test_cuenta_sin_cargo_tiene_todo_sin_limites_ni_cobro(self):
        self._vencer_prueba()
        with patch.dict(os.environ, {"CUENTAS_SIN_CARGO": "otro@example.invalid, CLIENTE@example.invalid"}):
            p = sus.plan_de(EMAIL)
            self.assertEqual((p["plan"], p["origen"]), ("quantpro", "sin_cargo"))
            sus.requiere_plan(EMAIL, "quant")
            sus.requiere_plan(EMAIL, "optimizar")
            for _ in range(60):
                sus.consumir_analisis(EMAIL)
            self.assertEqual(sus.uso_mes(EMAIL), 0)
            with self.assertRaises(HTTPException) as c:
                sus.crear(EMAIL, "quantpro")
            self.assertEqual(c.exception.status_code, 409)
            self.assertFalse(sus.sin_cargo("nadie@example.invalid"))
            self.assertFalse(sus.sin_cargo(None))
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_cobro_real_solo_para_un_mail(self):
        with patch.dict(os.environ, {"SUSCRIPCIONES_ACTIVAS": "", "COBRO_REAL_SOLO_PARA": "Prueba@Example.invalid",
                                     "PUBLIC_URL": sus.PRODUCCION, "MP_SUS_ACCESS_TOKEN": "APP_USR-x",
                                     "MP_SUS_PAGADOR_PRUEBA": "", "MP_SUS_PILOTO": ""}):
            self.assertTrue(sus.activas("prueba@example.invalid"))
            self.assertFalse(sus.activas(EMAIL))
            self.assertFalse(sus.activas(None))
            self.assertEqual(sus.plan_de(EMAIL)["origen"], "sin_limites")
        with patch.dict(os.environ, {"SUSCRIPCIONES_ACTIVAS": "", "COBRO_REAL_SOLO_PARA": "prueba@example.invalid",
                                     "PUBLIC_URL": sus.STAGING}):
            self.assertFalse(sus.activas("prueba@example.invalid"))

    def test_analisis_sin_sesion_con_planes_activos(self):
        with self.assertRaises(HTTPException) as c:
            sus.consumir_analisis(None)
        self.assertEqual(c.exception.status_code, 401)

    def test_devolver_analisis(self):
        sus.consumir_analisis(EMAIL)
        sus.devolver_analisis(EMAIL)
        sus.devolver_analisis(EMAIL)
        self.assertEqual(sus.uso_mes(EMAIL), 0)

    # ---------------------------------------------------------------- suscripción con Mercado Pago

    def test_flujo_completo_investor_fundador(self):
        self._vencer_prueba()
        j, pid = self._suscribir("investor")
        self.assertTrue(j["fundador"])
        self.assertEqual(j["monto"], 5900)
        self.assertTrue(j["init_point"].startswith("https://www.mercadopago.com.ar/"))
        cuerpo = self.mp.pedidos[0][2]
        self.assertEqual(cuerpo["status"], "pending")
        self.assertEqual(cuerpo["payer_email"], EMAIL)
        self.assertEqual(cuerpo["auto_recurring"]["frequency_type"], "months")
        self.assertEqual(cuerpo["back_url"], "https://staging.example.invalid/api/suscripcion/volver")
        self.assertNotIn(EMAIL, cuerpo["external_reference"])         # sin datos personales en la referencia
        # pendiente: todavía Free
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")
        # el usuario paga en Mercado Pago → llega el aviso
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        self.assertEqual(self._aviso("subscription_preapproval", pid).status_code, 200)
        e = sus.estado(EMAIL)
        self.assertEqual((e["plan"], e["origen"]), ("investor", "suscripcion"))
        self.assertEqual(e["suscripcion"]["cobros"], 1)
        self.assertEqual(e["cupos_fundador"], sus.CUPO_FUNDADOR - 1)
        sus.requiere_plan(EMAIL, "montecarlo")
        with self.assertRaises(HTTPException):
            sus.requiere_plan(EMAIL, "quant")

    def test_precio_fundador_pasa_a_normal_despues_de_3_cobros(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        for d in (60, 30, 0):
            self.mp.cobrar(pid, dias_atras=d)
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(self.mp.subs[pid]["auto_recurring"]["transaction_amount"], 14900)
        self.assertEqual(sus.estado(EMAIL)["suscripcion"]["monto"], 14900)

    def test_cupos_concurrentes_nunca_superan_el_maximo(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        n=24
        b=Barrier(n)
        def pedir(i):
            b.wait()
            return sus.crear(f"fundador{i}@example.invalid","investor")
        with patch.object(sus,"CUPO_FUNDADOR",3):
            with ThreadPoolExecutor(max_workers=n) as pool:
                resultados=list(pool.map(pedir,range(n)))
            self.assertEqual(sum(j["fundador"] for j in resultados),3)
            self.assertEqual(sum(j["monto"]==5900 for j in resultados),3)
            self.assertEqual(sus.cupos_fundador_restantes(),0)

    def test_cien_cupos_reales_y_reinicio_persisten(self):
        from concurrent.futures import ThreadPoolExecutor
        sus.iniciar()
        def pedir(i):
            return sus.crear(f"cuenta{i}@example.invalid","investor")
        with ThreadPoolExecutor(max_workers=16) as pool:
            r=list(pool.map(pedir,range(120)))
        self.assertEqual(sum(j["fundador"] for j in r),100)
        self.assertEqual(sus.cupos_fundador_restantes(),0)
        sus._INICIADO=False
        sus.iniciar()
        self.assertEqual(sus.cupos_fundador_restantes(),0)
        j=sus.crear("cuenta-final@example.invalid","quantpro")
        self.assertEqual(j["monto"],14900)

    def test_cupo_pendiente_se_libera_solo_tras_baja_sin_cobros(self):
        with patch.object(sus,"CUPO_FUNDADOR",1):
            j,pid=self._suscribir(email=EMAIL)
            self.assertTrue(j["fundador"])
            self.assertEqual(sus.cupos_fundador_restantes(),0)
            j,_=self._suscribir(email="otro@example.invalid")
            self.assertFalse(j["fundador"])
            sus.dar_de_baja(EMAIL)
            self.assertEqual(sus.cupos_fundador_restantes(),1)
            j,_=self._suscribir(email="tercero@example.invalid")
            self.assertTrue(j["fundador"])

    def test_fundador_no_reinicia_descuento_al_cambiar_o_recontratar(self):
        _,viejo=self._suscribir("investor")
        self.mp.autorizar(viejo)
        self.mp.cobrar(viejo,dias_atras=30)
        self.mp.cobrar(viejo)
        sus.sincronizar(EMAIL,forzar=True)
        j,nuevo=self._suscribir("quantpro")
        self.assertTrue(j["fundador"])
        self.assertEqual(j["cobros_fundador_restantes"],1)
        self.mp.autorizar(nuevo)
        self.mp.cobrar(nuevo)
        sus.sincronizar(EMAIL,forzar=True)
        self.assertEqual(sus.estado(EMAIL)["suscripcion"]["monto"],14900)
        self.assertEqual(sus.estado(EMAIL)["cobros_fundador_restantes"],0)
        sus.dar_de_baja(EMAIL)
        j,_=self._suscribir("investor")
        self.assertFalse(j["fundador"])
        self.assertEqual(j["monto"],7900)
        self.assertEqual(sus.cupos_fundador_restantes(),sus.CUPO_FUNDADOR-1)

    def test_cambio_activo_requiere_confirmacion_explicita(self):
        _,viejo=self._suscribir("investor")
        self.mp.autorizar(viejo)
        self.mp.cobrar(viejo)
        sus.sincronizar(EMAIL,forzar=True)
        r=self.cli.post("/api/suscripcion",json={"plan":"quantpro"},headers={"x-test-email":EMAIL})
        self.assertEqual(r.status_code,409)
        self.assertEqual(self.mp.subs[viejo]["status"],"authorized")
        self.assertEqual(len(self.mp.subs),1)

    def test_sin_cupo_fundador_cobra_precio_normal(self):
        with patch.object(sus, "CUPO_FUNDADOR", 0):
            j, _ = self._suscribir("investor")
        self.assertFalse(j["fundador"])
        self.assertEqual(j["monto"], 7900)

    def test_cobro_rechazado_no_da_acceso_y_vence(self):
        self._vencer_prueba()
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid, dias_atras=40)          # el último cobro aprobado fue hace 40 días
        self.mp.cobrar(pid, dias_atras=5, ok=False)  # y el de este mes fue rechazado
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_baja_conserva_el_mes_pago(self):
        self._vencer_prueba()
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid, dias_atras=10)
        sus.sincronizar(EMAIL, forzar=True)
        r = self.cli.post("/api/suscripcion/baja", headers={"x-test-email": EMAIL})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.mp.subs[pid]["status"], "cancelled")
        e = r.json()
        self.assertEqual(e["suscripcion"]["estado"], "cancelled")
        self.assertEqual(e["plan"], "investor")        # pagó hace 10 días: sigue hasta fin del período
        db.ejecutar("UPDATE suscripciones SET pagado_hasta=? WHERE email=?",
                    ((dt.datetime.now(UTC) - dt.timedelta(hours=1)).isoformat(), EMAIL))
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_cambio_de_plan_cancela_renovacion_anterior_antes_del_checkout(self):
        self._vencer_prueba()
        _, viejo = self._suscribir("investor")
        self.mp.autorizar(viejo)
        self.mp.cobrar(viejo, dias_atras=3)
        sus.sincronizar(EMAIL, forzar=True)
        _, nuevo = self._suscribir("quantpro")
        # mientras la nueva está pendiente, sigue con lo que pagó (Investor), no con Quant Pro gratis
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "investor")
        self.assertEqual(self.mp.subs[viejo]["status"], "cancelled")
        self.mp.autorizar(nuevo)
        self.mp.cobrar(nuevo)
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(self.mp.subs[viejo]["status"], "cancelled")
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "quantpro")

    def test_mismo_plan_activo_no_se_duplica(self):
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
        self.assertEqual(r.status_code, 409)

    def test_plan_invalido_y_sin_sesion(self):
        self.assertEqual(self.cli.post("/api/suscripcion", json={"plan": "free"}, headers={"x-test-email": EMAIL}).status_code, 400)
        self.assertEqual(self.cli.post("/api/suscripcion", json={"plan": "investor"}).status_code, 401)

    def test_sin_token_no_se_puede_suscribir(self):
        with patch.dict(os.environ, {"MP_SUS_ACCESS_TOKEN": ""}):
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
        self.assertEqual(r.status_code, 503)

    def test_pagador_de_prueba(self):
        with patch.dict(os.environ, {"MP_SUS_PAGADOR_PRUEBA": "test_user_123@testuser.com"}):
            self._suscribir("investor")
        self.assertEqual(self.mp.pedidos[0][2]["payer_email"], "test_user_123@testuser.com")

    def test_cobros_desactivados_no_crean_suscripcion(self):
        with patch.dict(os.environ, {"SUSCRIPCIONES_ACTIVAS": ""}):
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
            self.assertEqual(r.status_code, 503)
            self.assertFalse(self.cli.get("/api/suscripcion").json()["cobro"])
        self.assertFalse(self.mp.subs)

    def test_falta_firma_no_crea_cobro_ni_acepta_aviso(self):
        with patch.dict(os.environ, {"MP_SUS_WEBHOOK_SECRET": ""}):
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
            self.assertEqual(r.status_code, 503)
            self.assertEqual(self._aviso("subscription_preapproval", "123", firma=False).status_code, 401)
        self.assertFalse(self.mp.subs)

    def test_autorizado_sin_pago_no_da_acceso(self):
        self._vencer_prueba()
        _, pid = self._suscribir()
        self.mp.autorizar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_pago_procesado_sin_estado_aprobado_no_da_acceso(self):
        self._vencer_prueba()
        _, pid = self._suscribir()
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        self.mp.pagos[-1]["payment"].pop("status")
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_repetir_checkout_pendiente_devuelve_el_mismo_link(self):
        j, pid = self._suscribir()
        otro, _ = self._suscribir()
        self.assertEqual(otro["init_point"], j["init_point"])
        self.assertEqual(list(self.mp.subs), [pid])
        r = self.cli.post("/api/suscripcion", json={"plan": "quantpro"}, headers={"x-test-email": EMAIL})
        self.assertEqual(r.status_code, 409)

    def test_duplicar_cuota_no_aumenta_cobros(self):
        _, pid = self._suscribir()
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        self.mp.pagos.append(dict(self.mp.pagos[0]))
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus._fila(EMAIL)["cobros"], 1)

    def test_cuotas_se_consultan_en_paginas_de_hasta_15(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        for i in range(33):
            self.mp.cobrar(pid, dias_atras=30*i)
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus._fila(EMAIL)["cobros"], 33)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "quantpro")
        consultas = [url for metodo,url,_ in self.mp.pedidos if "/authorized_payments/search" in url]
        self.assertTrue(any("offset=30" in url for url in consultas))
        self.assertEqual(sus._fila(EMAIL)["monto"], 14900)

    def test_fallo_busqueda_cuotas_no_borra_estado_pago(self):
        self._vencer_prueba()
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        anterior = sus._fila(EMAIL)
        def falla(metodo, url, **kw):
            if "/authorized_payments/search" in url:
                return Respuesta(503, {})
            return self.mp(metodo, url, **kw)
        with patch.object(sus.requests, "request", side_effect=falla):
            sus.sincronizar(EMAIL, forzar=True)
        posterior = sus._fila(EMAIL)
        self.assertEqual(posterior["cobros"], anterior["cobros"])
        self.assertEqual(posterior["pagado_hasta"], anterior["pagado_hasta"])

    def test_reembolso_externo_revoca_acceso_del_pago_actual(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "quantpro")
        self.mp.pagos[-1]["payment"]["status"] = "refunded"
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_renovacion_mensual_fin_de_mes(self):
        self.assertEqual(sus._mes_siguiente(dt.datetime(2027,1,31,tzinfo=UTC)), dt.datetime(2027,2,28,tzinfo=UTC))
        self.assertEqual(sus._mes_siguiente(dt.datetime(2028,1,31,tzinfo=UTC)), dt.datetime(2028,2,29,tzinfo=UTC))
        self.assertEqual(sus._mes_siguiente(dt.datetime(2026,12,21,tzinfo=UTC)), dt.datetime(2027,1,21,tzinfo=UTC))

    def test_cambio_autorizado_sin_cobro_conserva_acceso_anterior(self):
        self._vencer_prueba()
        _, viejo = self._suscribir("investor")
        self.mp.autorizar(viejo)
        self.mp.cobrar(viejo)
        sus.sincronizar(EMAIL, forzar=True)
        _, nuevo = self._suscribir("quantpro")
        self.mp.autorizar(nuevo)
        sus.sincronizar(EMAIL, forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "investor")
        self.assertEqual(self.mp.subs[viejo]["status"], "cancelled")

    def test_baja_de_cambio_pendiente_cancela_ambas_renovaciones(self):
        self._vencer_prueba()
        _, viejo = self._suscribir("investor")
        self.mp.autorizar(viejo)
        self.mp.cobrar(viejo)
        sus.sincronizar(EMAIL, forzar=True)
        _, nuevo = self._suscribir("quantpro")
        sus.dar_de_baja(EMAIL)
        self.assertEqual(self.mp.subs[viejo]["status"], "cancelled")
        self.assertEqual(self.mp.subs[nuevo]["status"], "cancelled")
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "investor")

    def test_reintentar_devolucion_no_repite_baja_ya_confirmada(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        _, mails = self._tramite("arrepentimiento")
        self.mp.subs[pid]["status"] = "cancelled"
        def proveedor(metodo, url, **kw):
            if metodo == "PUT" and url.endswith(pid):
                return Respuesta(400, {})
            return self.mp(metodo, url, **kw)
        with patch.object(sus.requests, "request", side_effect=proveedor):
            r = self._confirmar(mails)
        self.assertIn("devuelto", r.text)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")
        self.assertEqual(len(self.mp.devoluciones), 1)

    def test_arrepentimiento_fallido_no_informa_devolucion_exitosa(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        _, mails = self._tramite("arrepentimiento")
        def falla(metodo, url, **kw):
            if url.endswith("/refunds"):
                return Respuesta(503, {})
            return self.mp(metodo, url, **kw)
        with patch.object(sus.requests, "request", side_effect=falla):
            r = self._confirmar(mails)
        self.assertIn("pendiente", r.text.lower())
        self.assertNotIn("0 cobro(s) devuelto(s)", r.text)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "quantpro")
        r = self._confirmar(mails)
        self.assertIn("devuelto", r.text)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_webhook_estructura_invalida_no_da_error_500(self):
        r = self.cli.post("/api/suscripcion/webhook", json={"data": ["malformado"]})
        self.assertEqual(r.status_code, 200)

    def test_varios_pedidos_en_paralelo_no_crean_varias_suscripciones(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        self._vencer_prueba()
        barrera = threading.Barrier(8)
        def pedido(_):
            barrera.wait(timeout=5)
            try:
                return sus.crear(EMAIL, "investor")
            except HTTPException as e:
                return e.status_code
        with ThreadPoolExecutor(max_workers=8) as pool:
            respuestas = list(pool.map(pedido, range(8)))
        self.assertEqual(len(self.mp.subs), 1)
        links = [r["init_point"] for r in respuestas if isinstance(r, dict)]
        self.assertTrue(links)
        self.assertEqual(len(set(links)), 1)
        self.assertTrue(all(isinstance(r, dict) or r == 409 for r in respuestas))

    def test_error_remoto_incierto_no_repite_solicitud(self):
        with patch.object(sus, "_mp", side_effect=sus.ErrorMP("sin conexión")) as llamada:
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
            self.assertEqual(r.status_code, 502)
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
            self.assertEqual(r.status_code, 409)
            self.assertEqual(llamada.call_count, 1)

    def test_no_muestra_error_del_proveedor_con_datos_personales(self):
        personal = "titular@example.invalid"
        with patch.object(sus.requests, "request", return_value=Respuesta(400, {"message": personal})):
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
            self.assertEqual(r.status_code, 502)
            self.assertNotIn(personal, r.text)

    def test_checkout_solo_admite_destinos_oficiales(self):
        for url in ("http://www.mercadopago.com.ar/", "https://www.mercadopago.com.ar.example.invalid/",
                    "https://www.mercadopago.com.ar@otro.example.invalid/", "https://uno@www.mercadopago.com.ar/"):
            self.assertFalse(sus._link_mp_valido(url))
        self.assertTrue(sus._link_mp_valido("https://www.mercadopago.com.ar/subscriptions/checkout"))

    def test_no_permite_cobros_si_retorno_no_es_https(self):
        with patch.dict(os.environ, {"PUBLIC_URL": "http://staging.example.invalid"}):
            r = self.cli.post("/api/suscripcion", json={"plan": "investor"}, headers={"x-test-email": EMAIL})
            self.assertEqual(r.status_code, 503)
        self.assertFalse(self.mp.subs)

    def test_piloto_privado_solo_autoriza_el_email_y_vendedor_de_prueba(self):
        cfg = {"MP_SUS_PILOTO": "1", "PUBLIC_URL": sus.STAGING, "RENDER_EXTERNAL_URL": sus.STAGING,
               "MP_SUS_TEST_ALLOWED_EMAIL": EMAIL, "MP_SUS_PAGADOR_PRUEBA": "test_user_123@testuser.com",
               "MP_SUS_VENDEDOR_PRUEBA_ID": "555", "SUSCRIPCIONES_ACTIVAS": "0"}
        with patch.dict(os.environ, cfg):
            self.assertFalse(self.cli.get("/api/suscripcion").json()["cobro"])
            self.assertFalse(self.cli.get("/api/suscripcion", headers={"x-test-email":"otro@example.invalid"}).json()["cobro"])
            self.assertTrue(self.cli.get("/api/suscripcion", headers={"x-test-email":EMAIL}).json()["cobro"])
            self.assertEqual(sus.plan_de("otro@example.invalid")["origen"], "sin_limites")
            with patch.object(sus, "_mp", wraps=sus._mp) as mp:
                r = self.cli.post("/api/suscripcion", json={"plan":"investor"}, headers={"x-test-email":"otro@example.invalid"})
                self.assertEqual(r.status_code, 503)
                self.assertEqual(mp.call_count, 0)
            # Usar un token cuyo vendedor no coincide debe abortar antes de crear un checkout.
            with patch.object(sus, "_mp", return_value={"id":555,"site_id":"MLA","tags":["normal"]}) as mp:
                r = self.cli.post("/api/suscripcion", json={"plan":"investor"}, headers={"x-test-email":EMAIL})
                self.assertEqual(r.status_code, 503)
                self.assertEqual(mp.call_count, 1)
            original = sus._mp
            def llamada(metodo, ruta, **kw):
                if ruta == "/users/me":
                    return {"id":555,"site_id":"MLA","tags":["test_user"]}
                return original(metodo,ruta,**kw)
            with patch.object(sus, "_mp", side_effect=llamada):
                r = self.cli.post("/api/suscripcion", json={"plan":"investor","email_mp":"otro@example.invalid"}, headers={"x-test-email":EMAIL})
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(self.mp.pedidos[-1][2]["payer_email"], cfg["MP_SUS_PAGADOR_PRUEBA"])
            with patch.dict(os.environ, {"PUBLIC_URL":sus.PRODUCCION,"RENDER_EXTERNAL_URL":sus.PRODUCCION}):
                self.assertFalse(sus.cobro_habilitado(EMAIL))
            with patch.dict(os.environ, {"MP_SUS_PAGADOR_PRUEBA":"comprador_real@example.invalid"}):
                self.assertFalse(sus.cobro_habilitado(EMAIL))

    def test_staging_no_activa_cobros_globales_y_produccion_rechaza_test(self):
        with patch.dict(os.environ, {"PUBLIC_URL":sus.STAGING,"MP_SUS_PILOTO":"0","SUSCRIPCIONES_ACTIVAS":"1"}):
            self.assertFalse(sus.cobro_habilitado(EMAIL))
            self.assertEqual(sus.plan_de(EMAIL)["origen"],"sin_limites")
        with patch.dict(os.environ, {"PUBLIC_URL":sus.PRODUCCION,"MP_SUS_PILOTO":"0","SUSCRIPCIONES_ACTIVAS":"1"}):
            self.assertFalse(sus.cobro_habilitado(EMAIL))

    # ---------------------------------------------------------------- avisos

    def _aviso(self, tipo, data_id, firma=True, ts="1734700000", request_id="req-1"):
        headers = {"x-request-id": request_id}
        if firma:
            man = f"id:{data_id.lower()};request-id:{request_id};ts:{ts};"
            v1 = hmac.new(b"clave-aviso", man.encode(), hashlib.sha256).hexdigest()
            headers["x-signature"] = f"ts={ts},v1={v1}"
        return self.cli.post(f"/api/suscripcion/webhook?type={tipo}&data.id={data_id}",
                             content=json.dumps({"type": tipo, "data": {"id": data_id}}), headers=headers)

    def test_aviso_con_firma_falsa_se_rechaza(self):
        _, pid = self._suscribir("investor")
        r = self.cli.post(f"/api/suscripcion/webhook?type=subscription_preapproval&data.id={pid}",
                          headers={"x-request-id": "r", "x-signature": "ts=1734700000,v1=" + "0" * 64})
        self.assertEqual(r.status_code, 401)

    def test_aviso_no_da_acceso_si_mercado_pago_no_lo_confirma(self):
        self._vencer_prueba()
        _, pid = self._suscribir("investor")
        # el aviso llega, pero en Mercado Pago la suscripción sigue pendiente y sin cobros
        self.assertEqual(self._aviso("subscription_preapproval", pid).status_code, 200)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")

    def test_aviso_de_cuota_cobrada(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        aid = str(self.mp.pagos[-1]["id"])
        self.assertEqual(self._aviso("subscription_authorized_payment", aid).status_code, 200)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "quantpro")

    def test_vuelta_del_checkout(self):
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        r = self.cli.get("/api/suscripcion/volver", headers={"x-test-email": EMAIL}, follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(r.headers["location"], "https://staging.example.invalid/?v=plan&mp=volver")
        self.assertEqual(sus._fila(EMAIL)["estado"], "authorized")

    def test_estado_publico_sin_sesion(self):
        j = self.cli.get("/api/suscripcion").json()
        self.assertIsNone(j["plan"])
        self.assertEqual([p["id"] for p in j["planes"]], ["free", "investor", "quantpro"])
        self.assertEqual(j["cupos_fundador"], 100)

    # ---------------------------------------------------------------- botón de baja y de arrepentimiento

    def _tramite(self, tipo, email=EMAIL):
        mails = []
        with patch("tradingagents_ar.notificar.enviar_html", side_effect=lambda d, a, h: mails.append((d, a, h)) or (True, "ok")):
            r = self.cli.post("/api/suscripcion/tramite", json={"tipo": tipo, "email": email})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json(), mails

    def _confirmar(self, mails):
        import re as _re
        t = _re.search(r"t=([A-Za-z0-9_-]+)", mails[-1][2]).group(1)
        return self.cli.post("/api/suscripcion/tramite/confirmar",data={"t":t})

    def test_paginas_publicas(self):
        for ruta in ("/baja", "/arrepentimiento", "/terminos", "/privacidad"):
            r = self.cli.get(ruta)
            self.assertEqual(r.status_code, 200, ruta)
            self.assertIn("<html", r.text)

    def test_baja_sin_sesion_con_confirmacion_por_mail(self):
        self._vencer_prueba()
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid, dias_atras=20)
        sus.sincronizar(EMAIL, forzar=True)
        j, mails = self._tramite("baja")
        self.assertTrue(j["numero"].startswith("B-"))
        self.assertEqual(len(mails), 1)
        self.assertIn(j["numero"], mails[0][2])
        self.assertEqual(self.mp.subs[pid]["status"], "authorized")     # sin confirmar no se cancela
        r = self._confirmar(mails)
        self.assertIn("cancelada", r.text)
        self.assertEqual(self.mp.subs[pid]["status"], "cancelled")
        self.assertEqual(self.mp.devoluciones, [])
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "investor")        # conserva el mes pago
        self.assertIn("ya estaba confirmado", self._confirmar(mails).text)

    def test_arrepentimiento_devuelve_lo_cobrado(self):
        self._vencer_prueba()
        _, pid = self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL, forzar=True)
        j, mails = self._tramite("arrepentimiento")
        self.assertTrue(j["numero"].startswith("A-"))
        r = self._confirmar(mails)
        self.assertIn("devuelto", r.text)
        self.assertEqual(self.mp.subs[pid]["status"], "cancelled")
        self.assertEqual(len(self.mp.devoluciones), 1)
        self.assertEqual(sus.plan_de(EMAIL)["plan"], "free")            # se devolvió: sin plan pago

    def test_arrepentimiento_fuera_de_plazo_es_baja(self):
        self._vencer_prueba()
        _, pid = self._suscribir("investor")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid, dias_atras=15)
        sus.sincronizar(EMAIL, forzar=True)
        db.ejecutar("UPDATE suscripciones SET alta=? WHERE email=?",
                    ((dt.datetime.now(UTC) - dt.timedelta(days=15)).isoformat(), EMAIL))
        _, mails = self._tramite("arrepentimiento")
        r = self._confirmar(mails)
        self.assertIn("más de 10 días", r.text)
        self.assertEqual(self.mp.devoluciones, [])
        self.assertEqual(self.mp.subs[pid]["status"], "cancelled")

    def test_tramite_sin_suscripcion_no_manda_mail_y_responde_igual(self):
        j, mails = self._tramite("baja", "otro@example.invalid")
        self.assertEqual(mails, [])
        self.assertIn("Si hay una suscripción", j["mensaje"])

    def test_abrir_enlace_no_cancela_y_tramite_viejo_no_toca_plan_nuevo(self):
        _,viejo=self._suscribir("investor")
        self.mp.autorizar(viejo)
        self.mp.cobrar(viejo)
        sus.sincronizar(EMAIL,forzar=True)
        _,mails=self._tramite("baja")
        import re
        t=re.search(r"t=([A-Za-z0-9_-]+)",mails[0][2]).group(1)
        r=self.cli.get(f"/api/suscripcion/tramite/confirmar?t={t}")
        self.assertIn("Confirmar trámite",r.text)
        self.assertEqual(self.mp.subs[viejo]["status"],"authorized")
        _,nuevo=self._suscribir("quantpro")
        self.mp.autorizar(nuevo)
        self.mp.cobrar(nuevo)
        sus.sincronizar(EMAIL,forzar=True)
        r=self._confirmar(mails)
        self.assertIn("otra suscripción",r.text)
        self.assertEqual(self.mp.subs[nuevo]["status"],"authorized")

    def test_reintegro_401_no_confirma_y_reintento_resuelve_una_sola_vez(self):
        self._vencer_prueba()
        _,pid=self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL,forzar=True)
        j,mails=self._tramite("arrepentimiento")
        def proveedor(metodo,url,**kw):
            if url.endswith("/refunds"):
                return Respuesta(401,{"error":"unauthorized","message":"Unauthorized use of live credentials"})
            return self.mp(metodo,url,**kw)
        with patch.object(sus.requests,"request",side_effect=proveedor):
            r=self._confirmar(mails)
        self.assertIn("pendiente",r.text)
        self.assertEqual(self.mp.subs[pid]["status"],"cancelled")
        self.assertIsNone(db.ejecutar("SELECT confirmado FROM suscripciones_tramites WHERE numero=?",(j["numero"],),uno=True)["confirmado"])
        with self.assertRaises(HTTPException) as exc:
            sus.crear(EMAIL,"investor")
        self.assertEqual(exc.exception.status_code,409)
        r=self._confirmar(mails)
        self.assertIn("1 cobro(s) devuelto",r.text)
        self.assertEqual(len(self.mp.devoluciones),1)
        self.assertIn("ya estaba confirmado",self._confirmar(mails).text)
        # Notificación tardía con datos viejos no reabre el acceso.
        self.mp.pagos[0]["payment"]["status"]="approved"
        sus.sincronizar(EMAIL,forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"],"free")

    def test_cuota_desactualizada_no_oculta_reintegro_real(self):
        self._vencer_prueba()
        _,pid=self._suscribir("quantpro")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL,forzar=True)
        _,mails=self._tramite("arrepentimiento")
        pago_id=str(self.mp.pagos[0]["payment"]["id"])
        self.mp.pago_actual[pago_id]="refunded"
        self.assertEqual(self.mp.pagos[0]["payment"]["status"],"approved")
        sus.sincronizar(EMAIL,forzar=True)
        self.assertEqual(sus.plan_de(EMAIL)["plan"],"free")
        r=self._confirmar(mails)
        self.assertIn("1 cobro(s) devuelto",r.text)
        self.assertEqual(self.mp.devoluciones,[])

    def test_reintegro_ya_realizado_se_reconoce_sin_repetirlo(self):
        self._vencer_prueba()
        _,pid=self._suscribir("investor")
        self.mp.autorizar(pid)
        self.mp.cobrar(pid)
        sus.sincronizar(EMAIL,forzar=True)
        _,mails=self._tramite("arrepentimiento")
        self.mp.pagos[0]["payment"]["status"]="refunded"
        r=self._confirmar(mails)
        self.assertIn("1 cobro(s) devuelto",r.text)
        self.assertEqual(self.mp.devoluciones,[])

    def test_enlace_invalido(self):
        r = self.cli.get("/api/suscripcion/tramite/confirmar?t=" + "x" * 40)
        self.assertIn("no es válido", r.text)


if __name__ == "__main__":
    unittest.main()
