"""Fixtures inventados. No se usa ni se guarda información real de inversores.
Ejecutar desde la raíz: python -m unittest discover -s tests -v
"""
import io
import math
import os
import tempfile
import unittest
from unittest.mock import patch, Mock

import pandas as pd
from tradingagents_ar import portafolio as P

DIA = '2026-12-19'
FECHA = pd.to_datetime(['2026-12-18'])


def precios(ticker, hasta, dias):
    d = {'NVDA.BA': 7000., 'KO.BA': 12000., 'SMH.BA': 18000., 'AAPL.BA': 20000.}
    return pd.DataFrame({'Close': [d[ticker]]}, index=FECHA) if ticker in d else pd.DataFrame()


def ccl(hasta, dias):
    return pd.Series([1500.], index=FECHA)


class Importacion(unittest.TestCase):
    def setUp(self):
        self.p1 = patch.object(P.mercado, 'precios', side_effect=precios); self.p1.start(); self.addCleanup(self.p1.stop)
        self.p2 = patch.object(P.mercado, 'serie_ccl', side_effect=ccl); self.p2.start(); self.addCleanup(self.p2.stop)

    def test_excel_monedas_mixtas_importes_no_se_usan(self):
        # Misma estructura, números y cantidades inventados.
        df = pd.DataFrame({'Ticker':['NVDA','SMH'], 'Tipo de Instrumento':['Cedears','Cedears'],
            'Nominales':[4,6],'Precio':[7.0,9.0],'Valor actual':[28,54],
            'Precio promedio de compra':[8., 11.], 'Moneda':['Pesos','Dólares']})
        b=io.BytesIO(); df.to_excel(b,index=False)
        pos,ef=P.leer_archivo(b.getvalue(),'test.xlsx')
        self.assertEqual([p['cantidad'] for p in pos],[4,6]); self.assertEqual([p['moneda_informada'] for p in pos],['ARS','USD'])
        self.assertEqual(ef,{})
        v=P.valuar(pos,ef,DIA); self.assertTrue(v['valuacion_completa']); self.assertEqual(v['total_ars'],136000)
        self.assertAlmostEqual(v['total_usd'],90.67); self.assertAlmostEqual(sum(x['peso'] for x in v['posiciones']),1,places=3)
        self.assertEqual(v['posiciones'][0]['ticker'],'SMH'); self.assertNotIn('ganancia_ars',v['posiciones'][0]); self.assertTrue(v['advertencias'])

    def test_legacy_mal_valorado(self):
        p=[{'ticker':'NVDA','cantidad':4,'valor_informado':28,'precio_informado':7,'costo':8}]
        v=P.valuar(p,{},DIA); self.assertEqual(v['total_ars'],28000); self.assertNotIn('ganancia_ars',v['posiciones'][0])

    def test_columna_nominal_no_es_importe(self):
        s='Ticker;Valor nominal;Precio;Moneda\nNVDA;4;7000;ARS\n'
        p,e=P.leer_archivo(s.encode(),'x.csv'); self.assertNotIn('valor_informado',p[0]); self.assertEqual(p[0]['cantidad'],4)

    def test_formato_argentino_y_eeuu(self):
        for valor, esper in [('1.234,56',1234.56),('1,234.56',1234.56),('2,5',2.5),('28.000',28000),('USD 50.25',50.25),('US$ 80',80),('150,00',150)]:
            self.assertEqual(P._numero(valor),esper)
        for valor in ('NaN','Infinity','1,2,3','1.2.3',True,float('inf')): self.assertIsNone(P._numero(valor))

    def test_texto_efectivo_y_decimal(self):
        pos,ef=P.leer_texto('NVDA 4\nKO,2\npesos 1.234,56\nUS$ 500')
        self.assertEqual(ef,{'ARS':1234.56,'USD':500}); self.assertEqual(len(pos),2)
        v=P.valuar(pos,ef,DIA); self.assertEqual(v['total_ars'],803234.56)

    def test_duplicados_se_suman_costo_ponderado(self):
        pos,e=P.leer_texto('NVDA 2 5000\nNVDA 3 6000')
        self.assertEqual(pos[0]['cantidad'],5); self.assertEqual(pos[0]['costo'],5600)
        v=P.valuar(pos,e,DIA); self.assertEqual(v['posiciones'][0]['ganancia_ars'],7000)

    def test_moneda_distinta_no_se_suma_en_referencia(self):
        p,e=P.leer_archivo(b'Ticker;Cantidad;Valor actual;Moneda\nNVDA;2;20;ARS\nNVDA;3;15;USD\n','x.csv')
        self.assertEqual(p[0]['cantidad'],5); self.assertNotIn('valor_informado',p[0])

    def test_cantidad_invalida_no_desaparece(self):
        for txt in ('NVDA NaN','NVDA -2','NVDA 0','NVDA 2\nKO texto'):
            with self.assertRaises(ValueError): P.leer_texto(txt)
        for s in ('Ticker;Valor actual\nNVDA;15\n','Ticker;Cantidad;Valor actual\nNVDA;0;30\n','Ticker;Cantidad\nNVDA;NAN\n'):
            with self.assertRaises(ValueError): P.leer_archivo(s.encode(),'x.csv')

    def test_excel_dos_hojas_ambiguedad(self):
        b=io.BytesIO(); d=pd.DataFrame({'Ticker':['NVDA'],'Cantidad':[2]})
        with pd.ExcelWriter(b,engine='openpyxl') as w:
            d.to_excel(w,sheet_name='Tenencia',index=False);d.to_excel(w,sheet_name='Detalle',index=False)
        with self.assertRaises(ValueError): P.leer_archivo(b.getvalue(),'x.xlsx')

    def test_sin_precio_no_usa_valor_del_broker(self):
        v=P.valuar([{'ticker':'KO','cantidad':2},{'ticker':'ZZZ','cantidad':5,'valor_informado':9000}],{},DIA)
        self.assertFalse(v['valuacion_completa']); self.assertEqual(v['sin_precio'],['ZZZ']);self.assertIsNone(v['total_usd']);self.assertIsNone(v['posiciones'][0]['peso'])
        self.assertEqual(v['total_ars'],24000)

    def test_precio_obsoleto_y_futuro(self):
        for date in ('2026-12-01','2026-12-20'):
            with patch.object(P.mercado,'precios',return_value=pd.DataFrame({'Close':[20.]},index=pd.to_datetime([date]))):
                self.assertFalse(P.valuar([{'ticker':'KO','cantidad':2}],{},DIA)['valuacion_completa'])

    def test_ccl_invalido_bloquea(self):
        for n in (0,-1,float('inf'),float('nan')):
            with patch.object(P.mercado,'serie_ccl',return_value=pd.Series([n],index=FECHA)):
                v=P.valuar([{'ticker':'KO','cantidad':2}],{'USD':500},DIA)
                self.assertFalse(v['valuacion_completa']);self.assertIsNone(v['total_usd'])

    def test_bonos_sin_unidad_verificada_no_se_adivinan(self):
        v=P.valuar([{'ticker':'AL30','cantidad':100}],{},DIA)
        self.assertFalse(v['valuacion_completa']);self.assertIn('AL30',v['sin_precio'])

    def test_iol_mock_solo_lectura_y_monedas(self):
        def resp(data):
            r=Mock();r.status_code=200;r.json.return_value=data;return r
        with patch.object(P.requests,'post',return_value=resp({'access_token':'ficticio'})), patch.object(P.requests,'get',side_effect=[resp({'activos':[{'titulo':{'simbolo':'NVDA','tipo':'CEDEAR','moneda':'peso_Argentina'},'cantidad':3,'valorizado':12}]}),resp({'cuentas':[{'moneda':'dolar_Estadounidense','disponible':250}]})]):
            pos,ef=P.importar_iol('dummy','dummy');self.assertEqual(ef,{'USD':250});self.assertEqual(pos[0]['moneda_informada'],'ARS')
            v=P.valuar(pos,ef,DIA);self.assertEqual(v['total_ars'],396000)


if __name__=='__main__': unittest.main()
