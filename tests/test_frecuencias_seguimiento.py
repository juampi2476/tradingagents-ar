"""Frecuencias del mail de seguimiento por activo (2 veces por día, diaria, semanal, quincenal, mensual)."""
import datetime as dt
import os
import tempfile
import unittest
from unittest.mock import patch

from tradingagents_ar import db, seguimiento as sg

AR = dt.timezone(dt.timedelta(hours=-3))


def h(y, m, d, hh, mm=0):
    return dt.datetime(y, m, d, hh, mm, tzinfo=AR)


def seg(frec, ult=None):
    return {"ticker": "YPF", "frecuencia": frec, "ultimo_envio": ult.astimezone(dt.timezone.utc).isoformat() if ult else None}


class Frecuencias(unittest.TestCase):
    # 2026-12-21 es lunes
    def test_dos_veces_por_dia(self):
        self.assertTrue(sg.le_toca(seg("2xdia"), 0, h(2026, 12, 21, 10), "manana"))
        self.assertTrue(sg.le_toca(seg("2xdia", h(2026, 12, 21, 10)), 0, h(2026, 12, 21, 17, 30), "tarde"))
        self.assertFalse(sg.le_toca(seg("2xdia", h(2026, 12, 21, 10)), 0, h(2026, 12, 21, 10, 30), "manana"))
        self.assertTrue(sg.le_toca(seg("2xdia", h(2026, 12, 21, 17, 30)), 0, h(2026, 12, 22, 10), "manana"))
        self.assertFalse(sg.le_toca(seg("2xdia"), 0, h(2026, 12, 26, 10), "manana"))   # sábado

    def test_diaria_solo_a_la_manana_y_dias_habiles(self):
        self.assertTrue(sg.le_toca(seg("diaria", h(2026, 12, 18, 10)), 0, h(2026, 12, 21, 10)))
        self.assertFalse(sg.le_toca(seg("diaria"), 0, h(2026, 12, 21, 17, 30), "tarde"))
        self.assertFalse(sg.le_toca(seg("diaria"), 0, h(2026, 12, 27, 10)))           # domingo

    def test_semanal_y_quincenal_en_el_dia_elegido(self):
        self.assertTrue(sg.le_toca(seg("semanal", h(2026, 12, 14, 10)), 0, h(2026, 12, 21, 10)))
        self.assertFalse(sg.le_toca(seg("semanal", h(2026, 12, 14, 10)), 1, h(2026, 12, 21, 10)))
        self.assertFalse(sg.le_toca(seg("quincenal", h(2026, 12, 14, 10)), 0, h(2026, 12, 21, 10)))
        self.assertTrue(sg.le_toca(seg("quincenal", h(2026, 12, 7, 10)), 0, h(2026, 12, 21, 10)))
        self.assertTrue(sg.le_toca({"ticker": "KO"}, 0, h(2026, 12, 21, 10)))           # sin frecuencia = semanal

    def test_mensual_primer_dia_habil(self):
        self.assertTrue(sg.le_toca(seg("mensual", h(2026, 12, 1, 10)), 0, h(2027, 1, 1, 10)))   # viernes 1/1
        self.assertFalse(sg.le_toca(seg("mensual", h(2027, 1, 1, 10)), 0, h(2027, 1, 4, 10)))
        self.assertFalse(sg.le_toca(seg("mensual", h(2026, 11, 2, 10)), 0, h(2026, 12, 5, 10)))  # sábado

    def test_sin_quant_pro_las_altas_pasan_a_semanal(self):
        self.assertFalse(sg.le_toca(seg("diaria", h(2026, 12, 18, 10)), 0, h(2026, 12, 22, 10), plan_alto=False))
        self.assertTrue(sg.le_toca(seg("diaria", h(2026, 12, 14, 10)), 0, h(2026, 12, 21, 10), plan_alto=False))


class Columna(unittest.TestCase):
    def test_columna_nueva_y_guardado(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SQLITE_PATH": tmp + "/t.sqlite"}):
            db._conn_sqlite = None
            db.ejecutar("""CREATE TABLE seguimientos (email TEXT, ticker TEXT, tipo TEXT, estrategia TEXT DEFAULT '',
                           activo INTEGER DEFAULT 1, creado TEXT, ultimo_envio TEXT, PRIMARY KEY (email, ticker))""")
            db.ejecutar("INSERT INTO seguimientos (email, ticker, tipo) VALUES ('a@b.c', 'YPF', 'accion')")
            db.iniciar()
            db.iniciar()     # dos veces no rompe
            self.assertEqual(db.seguimientos("a@b.c")[0]["frecuencia"], "semanal")
            db.guardar_frecuencia("a@b.c", "YPF", "2xdia")
            self.assertEqual(db.seguimientos("a@b.c")[0]["frecuencia"], "2xdia")
            db._conn_sqlite.close()
            db._conn_sqlite = None


if __name__ == "__main__":
    unittest.main()
