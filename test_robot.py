"""robot.py hafta sonu kapisi testleri (2026-12-02).

Kapsam: `durum_yazilabilir_mi` ve `main()`'in hafta sonu erken cikisi.
Gercek ag/dosya yazimi yapilmaz; `_simdi` sabitlenir.
"""
import datetime
import hashlib
import os
import unittest
from unittest import mock

import robot


def _t(yil, ay, gun, saat=12, dakika=0):
    return datetime.datetime(yil, ay, gun, saat, dakika, tzinfo=robot.TZ)


class DurumYazilabilirTest(unittest.TestCase):
    def test_cumartesi_yazilmaz(self):
        self.assertFalse(robot.durum_yazilabilir_mi(_t(2026, 11, 28, 3, 4)))

    def test_pazar_yazilmaz(self):
        self.assertFalse(robot.durum_yazilabilir_mi(_t(2026, 11, 29)))

    def test_cuma_yazilir(self):
        self.assertTrue(robot.durum_yazilabilir_mi(_t(2026, 11, 27, 19, 15)))

    def test_pazartesi_yazilir(self):
        self.assertTrue(robot.durum_yazilabilir_mi(_t(2026, 11, 30, 10, 0)))

    def test_varsayilan_simdi(self):
        # Arguman verilmezse _simdi() kullanilir; tip hatasi vermemeli.
        self.assertIsInstance(robot.durum_yazilabilir_mi(), bool)


class HaftaSonuErkenCikisTest(unittest.TestCase):
    """Gecikmis Cuma kosusu Cumartesi'ye kaydiginda durum/sayfa yazilmamali."""

    def _ozet(self, yol):
        if not os.path.exists(yol):
            return None
        with open(yol, "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()

    def _gecmis(self):
        kok = "data/robot/gecmis"
        return sorted(os.listdir(kok)) if os.path.isdir(kok) else []

    def test_cumartesi_main_dosya_yazmaz(self):
        dosyalar = ["data/robot/durum.json", "robot.html"]
        once = {y: self._ozet(y) for y in dosyalar}
        gecmis_once = self._gecmis()
        with mock.patch.object(robot, "_simdi", return_value=_t(2026, 11, 28, 3, 4)):
            robot.main()
        sonra = {y: self._ozet(y) for y in dosyalar}
        self.assertEqual(once, sonra, "Hafta sonu kosusu durum/sayfa yazdi")
        self.assertEqual(gecmis_once, self._gecmis(), "Hafta sonu gecmis dosyasi yazdi")

    def test_pazar_main_dosya_yazmaz(self):
        dosyalar = ["data/robot/durum.json", "robot.html"]
        once = {y: self._ozet(y) for y in dosyalar}
        gecmis_once = self._gecmis()
        with mock.patch.object(robot, "_simdi", return_value=_t(2026, 11, 29, 12, 0)):
            robot.main()
        sonra = {y: self._ozet(y) for y in dosyalar}
        self.assertEqual(once, sonra, "Pazar kosusu durum/sayfa yazdi")
        self.assertEqual(gecmis_once, self._gecmis(), "Pazar gecmis dosyasi yazdi")


if __name__ == "__main__":
    unittest.main()
