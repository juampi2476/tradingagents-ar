"""HTTP/SQLite aislado, sin enviar mails ni salir a internet.
Ejecutar con HOME temporal y TA_SIN_PRECALENTAR=1, DATABASE_URL=sqlite-local.
"""
import os
import unittest
import uuid
from unittest.mock import patch
from fastapi.testclient import TestClient

# No importa app si existe la posibilidad de conectar con producción.
if os.getenv('DATABASE_URL') != 'sqlite-local' or os.getenv('TA_SIN_PRECALENTAR') != '1' or not os.getenv('SQLITE_PATH'):
    raise unittest.SkipTest('Ejecutar con configuración SQLite aislada.')
import app as A
from test_importacion_portafolio import precios,ccl,DIA

class PortafolioHttp(unittest.TestCase):
    def setUp(self):
        self.email=uuid.uuid4().hex+'@example.invalid';self.otro=uuid.uuid4().hex+'@example.invalid'
        self.client=TestClient(A.app);self.h={'x-sesion':A.db.crear_sesion(self.email)};self.h2={'x-sesion':A.db.crear_sesion(self.otro)}
        for patcher in (patch.object(A,'_hoy',return_value=DIA),patch.object(A.cartera.mercado,'precios',side_effect=precios),patch.object(A.cartera.mercado,'serie_ccl',side_effect=ccl)):
            patcher.start(); self.addCleanup(patcher.stop)
        A.db.guardar_portafolio(self.email,[{'ticker':'KO','cantidad':1}],{},'ficticio')
        self.antes=A.db.leer_portafolio(self.email)
    def test_preview_confirmacion_no_muta_hasta_confirmar(self):
        r=self.client.post('/api/portafolio/texto',json={'texto':'NVDA 3\nKO 2'},headers=self.h);self.assertEqual(r.status_code,200,r.text);j=r.json()
        self.assertTrue(j['preview']); self.assertEqual(A.db.leer_portafolio(self.email),self.antes)
        self.assertEqual(self.client.post('/api/portafolio/confirmar',json={'token':j['token']},headers=self.h2).status_code,400)
        res=self.client.post('/api/portafolio/confirmar',json={'token':j['token']},headers=self.h);self.assertEqual(res.status_code,200,res.text)
        self.assertEqual(res.json()['valuacion']['total_ars'],45000)
        self.assertEqual(self.client.post('/api/portafolio/confirmar',json={'token':j['token']},headers=self.h).status_code,400)
    def test_archivo_monedas_mezcladas_y_nombre_privado(self):
        datos=b'Ticker;Cantidad;Valor actual;Moneda\nNVDA;3;18;ARS\nSMH;5;60;USD\n'
        r=self.client.post('/api/portafolio/archivo',files={'archivo':('nombre_privado.csv',datos,'text/csv')},headers=self.h)
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()['portafolio']['fuente'],'archivo del broker')
        self.assertEqual(r.json()['valuacion']['total_ars'],111000);self.assertEqual(A.db.leer_portafolio(self.email),self.antes)
    def test_borrador_anterior_invalido(self):
        a=self.client.post('/api/portafolio/texto',json={'texto':'NVDA 3'},headers=self.h).json()
        b=self.client.post('/api/portafolio/texto',json={'texto':'KO 2'},headers=self.h).json()
        self.assertNotEqual(a['token'],b['token']);self.assertEqual(self.client.post('/api/portafolio/confirmar',json={'token':a['token']},headers=self.h).status_code,400)
        self.assertEqual(A.db.leer_portafolio(self.email),self.antes)
    def test_manual_invalido_no_sobrescribe(self):
        for data in ({'posiciones':[{'ticker':'NVDA','cantidad':'NaN'}]},{'posiciones':[{'ticker':'KO','cantidad':1}], 'efectivo':{'USD':'infinity'}},{'posiciones':[{'ticker':'KO','cantidad':-1}]}):
            self.assertEqual(self.client.post('/api/portafolio/manual',json=data,headers=self.h).status_code,400)
        self.assertEqual(A.db.leer_portafolio(self.email),self.antes)
    def test_no_calcula_con_valuacion_incompleta(self):
        A.db.guardar_portafolio(self.email,[{'ticker':'KO','cantidad':2},{'ticker':'ZZZ','cantidad':5,'valor_informado':9000}],{},'sintetico')
        j=self.client.get('/api/portafolio',headers=self.h).json();self.assertFalse(j['valuacion']['valuacion_completa'])
        for endpoint in ('optimizar','robustez','verificacion','situacion','expectativas','simular','optima','plan'):
            r=self.client.post('/api/portafolio/'+endpoint,json={},headers=self.h);self.assertEqual(r.status_code,400,(endpoint,r.text));self.assertIn('Valuación incompleta',r.text)
        self.assertEqual(self.client.get('/api/portafolio/excel',headers=self.h).status_code,400)
    def test_manual_requiere_confirmar(self):
        j=self.client.post('/api/portafolio/manual',json={'posiciones':[{'ticker':'NVDA','cantidad':2}, {'ticker':'NVDA','cantidad':1}], 'efectivo':{'USD':2}},headers=self.h).json()
        self.assertTrue(j['preview']); self.assertEqual(j['portafolio']['posiciones'][0]['cantidad'],3);self.assertEqual(A.db.leer_portafolio(self.email),self.antes)
    def test_precio_actual_alimenta_markowitz(self):
        A.db.guardar_portafolio(self.email,[{'ticker':'NVDA','cantidad':3,'valor_informado':9},{'ticker':'KO','cantidad':2,'valor_informado':80}],{},'sintetico')
        with patch.object(A.cartera,'optimizar',return_value={'carteras':[]}) as m:
            r=self.client.post('/api/portafolio/optimizar',json={},headers=self.h);self.assertEqual(r.status_code,200,r.text)
            v=m.call_args.args[0];self.assertEqual(v['total_ars'],45000);self.assertAlmostEqual(dict((p['ticker'],p['peso']) for p in v['posiciones'])['NVDA'],.4667)
    def test_costo_confirmado_en_ars(self):
        A.db.guardar_portafolio(self.email,[{'ticker':'NVDA','cantidad':3,'valor_informado':9,'costo':2,'moneda_costo':'USD','importe_es_referencia':True}],{},'sintetico')
        r=self.client.post('/api/portafolio/costos',json={'costos':{'NVDA':5000}},headers=self.h);self.assertEqual(r.status_code,200,r.text)
        self.assertEqual(r.json()['valuacion']['posiciones'][0]['ganancia_ars'],6000)

if __name__=='__main__':unittest.main()
