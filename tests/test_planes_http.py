"""Controles de permisos en las rutas reales de FastAPI, DB y credenciales ficticias."""
import datetime as dt
import os
import unittest
import uuid
from unittest.mock import patch
from fastapi.testclient import TestClient

if os.getenv('DATABASE_URL') != 'sqlite-local' or os.getenv('TA_SIN_PRECALENTAR') != '1' or not os.getenv('SQLITE_PATH'):
    raise unittest.SkipTest('Requiere DB SQLite aislada')
import app as A
from tradingagents_ar import suscripciones as S

class PlanesHTTP(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {'SUSCRIPCIONES_ACTIVAS':'1','PUBLIC_URL':'https://pruebas.example.invalid',
                                          'MP_SUS_PILOTO':'0','MP_SUS_ACCESS_TOKEN':'','MP_SUS_PAGADOR_PRUEBA':'',
                                          'WA_TOKEN':'ficticio','WA_PHONE_ID':'1','WA_APP_SECRET':'ficticio',
                                          'WA_VERIFY_TOKEN':'ficticio','WA_NUMERO':'15550000000'})
        self.env.start(); self.addCleanup(self.env.stop)
        self.cli = TestClient(A.app)
        self.headers = {}
        for plan in S.PLANES:
            email = uuid.uuid4().hex + '@example.invalid'
            S._asegurar(email)
            S._actualizar(email, prueba_hasta=S._iso(S._ahora()-dt.timedelta(days=1)),
                          plan_pagado=plan if plan != 'free' else None,
                          pagado_hasta=S._iso(S._ahora()+dt.timedelta(days=10)) if plan != 'free' else None)
            self.headers[plan] = {'x-sesion':A.db.crear_sesion(email)}

    def test_matriz_de_permisos_rutas_reales(self):
        # Sin portafolio ni configuración: las rutas permitidas llegan a su validación de datos (400).
        investor = [('POST','/api/portafolio/'+p) for p in ('optimizar','robustez','verificacion','plan','simular')]+[('GET','/api/portafolio/excel')]
        quant = [('POST','/api/portafolio/optima'),('POST','/api/mercado/armar'),('POST','/api/quant/config'),
                 ('POST','/api/quant/analizar'),('POST','/api/quant/reiniciar'),('POST','/api/quant/enviar'),('POST','/api/whatsapp/vincular')]
        for plan, h in self.headers.items():
            for grupo, minplan in [(investor,'investor'),(quant,'quantpro')]:
                for metodo, ruta in grupo:
                    with self.subTest(plan=plan,ruta=ruta):
                        kw={'headers':h}
                        if metodo=='POST': kw['json']={}
                        r=self.cli.request(metodo,ruta,**kw)
                        if S.PLANES[plan]['orden'] < S.PLANES[minplan]['orden']:
                            self.assertEqual(r.status_code,402,(ruta,r.text))
                        else:
                            self.assertIn(r.status_code,(200,400),(ruta,r.text))
        r=self.cli.post('/api/quant/reiniciar',json={}); self.assertEqual(r.status_code,401)
        r=self.cli.post('/api/estrategias/enviar-ahora',headers=self.headers['free']);self.assertEqual(r.status_code,402)

    def test_resumen_diario_segun_plan_y_baja(self):
        for plan, h in self.headers.items():
            with self.subTest(plan=plan):
                email = A.db.email_de_sesion(h['x-sesion'])
                permitido = plan != 'free'
                self.assertEqual(self.cli.get('/api/yo', headers=h).json()['resumen_disponible'], permitido)
                r = self.cli.post('/api/preferencias', headers=h, json={'resumen_diario': True})
                self.assertEqual(r.status_code, 200 if permitido else 402)
                self.assertEqual(bool(A.db.usuario(email)['resumen_diario']), permitido)
                # No disparar hilos de correo reales durante la prueba.
                with patch.object(A.threading, 'Thread') as hilo:
                    r = self.cli.post('/api/resumen/probar', headers=h)
                    self.assertEqual(r.status_code, 200 if permitido else 402)
                    self.assertEqual(hilo.call_count, int(permitido))
                # Incluso quien haya perdido el plan puede apagar la preferencia anterior.
                A.db.actualizar_usuario(email, resumen_diario=1)
                r = self.cli.post('/api/preferencias', headers=h, json={'resumen_diario': False})
                self.assertEqual(r.status_code, 200)
                self.assertFalse(r.json()['resumen_diario'])
                # El resto de las preferencias sigue siendo independiente del resumen.
                r = self.cli.post('/api/preferencias', headers=h, json={'dia_mail': 3})
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json()['dia_mail'], 3)
        self.assertEqual(self.cli.post('/api/resumen/probar').status_code, 401)
        self.assertEqual(self.cli.post('/api/preferencias', json={'resumen_diario': True}).status_code, 401)

    def test_fallo_real_del_flujo_devuelve_cupo(self):
        # Ruta y trabajador reales, proveedor externo simulado agotando cuota.
        # El executor se vuelve síncrono para observar el estado sin carreras.
        for plan, h in self.headers.items():
            email = A.db.email_de_sesion(h['x-sesion'])
            for modo in ("rapido", "completo"):
                with self.subTest(plan=plan, modo=modo), \
                     patch.object(A.POOL, "submit", side_effect=lambda f,*args: f(*args)), \
                     patch.object(A.seguimiento, "analizar_para", side_effect=RuntimeError("429 cuota de IA agotada")), \
                     patch.dict(A.CONFIG, {"proveedor": "mock"}):
                    antes = S.uso_mes(email)
                    r = self.cli.post('/api/analizar', headers=h,
                                      json={'ticker': 'AAPL', 'tipo': 'cedear', 'modo': modo})
                    self.assertEqual(r.status_code, 200, r.text)
                    estado = self.cli.get('/api/estado/' + r.json()['id']).json()
                    self.assertEqual(estado['estado'], 'error')
                    self.assertEqual(S.uso_mes(email), antes)

    def test_topes_plan_y_estado(self):
        for plan,h in self.headers.items():
            with self.subTest(plan=plan):
                v=self.cli.get('/api/suscripcion',headers=h).json()
                self.assertEqual(v['plan'],plan)
                self.assertEqual(v['uso']['tope'],{'free':3,'investor':15,'quantpro':40}[plan])
                email=A.db.email_de_sesion(h['x-sesion'])
                for _ in range(v['uso']['tope']):S.consumir_analisis(email)
                from fastapi import HTTPException
                with self.assertRaises(HTTPException) as exc:S.consumir_analisis(email)
                self.assertEqual(exc.exception.status_code,402)
                self.assertEqual(S.uso_mes(email),v['uso']['tope'])
                self.assertEqual(S.max_activos_cartera(email),5 if plan=='free' else None)


class FrecuenciaHTTP(unittest.TestCase):
    setUp = PlanesHTTP.setUp

    def test_frecuencia_por_activo_y_plan(self):
        for plan, h in self.headers.items():
            with self.subTest(plan=plan):
                email = A.db.email_de_sesion(h['x-sesion'])
                A.db.seguir(email, 'YPF', 'accion')
                r = self.cli.post('/api/seguimiento/frecuencia', headers=h, json={'ticker': 'YPF', 'frecuencia': 'mensual'})
                self.assertEqual(r.status_code, 200, r.text)
                r = self.cli.post('/api/seguimiento/frecuencia', headers=h, json={'ticker': 'YPF', 'frecuencia': '2xdia'})
                self.assertEqual(r.status_code, 200 if plan == 'quantpro' else 402, r.text)
                esperado = '2xdia' if plan == 'quantpro' else 'mensual'
                self.assertEqual(A.db.seguimientos(email)[0]['frecuencia'], esperado)
                r = self.cli.post('/api/seguimiento/frecuencia', headers=h, json={'ticker': 'YPF', 'frecuencia': 'horaria'})
                self.assertEqual(r.status_code, 400)
                r = self.cli.post('/api/seguimiento/frecuencia', headers=h, json={'ticker': 'KO', 'frecuencia': 'semanal'})
                self.assertEqual(r.status_code, 404)
        self.assertEqual(self.cli.post('/api/seguimiento/frecuencia', json={'ticker': 'YPF', 'frecuencia': 'semanal'}).status_code, 401)
