"""Temel ozet ve bilanco metni testleri (2026-12-03).

Kapsam:
  - `temel_ozet_uret._ttm`: gelir tablosu kalemleri kumulatif oldugu icin
    son dort donemi toplamak cift sayim yapar; TTM = son yillik + cari YTD -
    gecen yil ayni YTD.
  - `hisse_degerlendirme_yenile._metin_veriyle_uyusuyor`: veri revizyonu
    (ayni donem, duzeltilmis tablo) metni tetiklemiyordu; metin kendi
    tablosuyla celisiyorsa tazelenmeli.

Gercek ag yok; bot import'u yalnizca fonksiyon tanimlari icin.
"""
import os
import unittest

os.environ.setdefault("OR_API_KEY", "test-anahtari")

import hisse_degerlendirme_yenile as hdy  # noqa: E402
import temel_ozet_uret as tou  # noqa: E402
from hisse_degerlendirme_yenile import bot  # noqa: E402


def _kayit(donem, satis, net_kar=0.0, ozsermaye=0.0, toplam_varlik=0.0):
    return {"donem": donem, "satis": satis, "net_kar": net_kar,
            "ozsermaye": ozsermaye, "toplam_varlik": toplam_varlik}


class TtmTest(unittest.TestCase):
    def test_kumulatif_seride_cift_sayim_yapmaz(self):
        kayitlar = [
            _kayit("2025/9", 93.10),
            _kayit("2025/12", 162.50),
            _kayit("2026/3", 56.51),
            _kayit("2026/6", 109.42),
            _kayit("2026/9", 178.79),
        ]
        # 162,50 + 178,79 - 93,10 = 248,19 (son dort donemin toplami 507,22 DEGIL)
        self.assertAlmostEqual(tou._ttm(kayitlar, "satis"), 248.19, places=2)

    def test_yillik_donemde_ttm_kendisidir(self):
        kayitlar = [_kayit("2024/12", 100.0), _kayit("2025/12", 140.0)]
        self.assertAlmostEqual(tou._ttm(kayitlar, "satis"), 140.0, places=2)

    def test_gecmis_yil_yoksa_none(self):
        kayitlar = [_kayit("2026/3", 10.0), _kayit("2026/6", 20.0)]
        self.assertIsNone(tou._ttm(kayitlar, "satis"))

    def test_bos_liste_none(self):
        self.assertIsNone(tou._ttm([], "satis"))

    def test_bozuk_donem_none(self):
        self.assertIsNone(tou._ttm([_kayit("2026", 10.0)], "satis"))


class MetinVeriUyumuTest(unittest.TestCase):
    def test_rakamlar_tutuyorsa_tazeleme_yok(self):
        kayitlar = [_kayit("2026/9", 178.79e9, 54.76e9, 394.89e9)]
        metin = "2026/9'da satış 178,79 milyar TL, net kâr 54,76 ve özkaynak 394,89 milyar TL."
        self.assertTrue(hdy._metin_veriyle_uyusuyor(metin, kayitlar))

    def test_rakam_tutmuyorsa_tazele(self):
        kayitlar = [_kayit("2026/9", 178.79e9, 54.76e9, 394.89e9)]
        metin = "2026/9'da satış 169,85 milyar TL, net kâr 45,54 ve özkaynak 357,02 milyar TL."
        self.assertFalse(hdy._metin_veriyle_uyusuyor(metin, kayitlar))

    def test_tek_alan_tutmuyorsa_tazele(self):
        kayitlar = [_kayit("2026/9", 178.79e9, 54.76e9, 394.89e9)]
        metin = "satış 178,79 · net kâr 54,76 · özkaynak 357,02"
        self.assertFalse(hdy._metin_veriyle_uyusuyor(metin, kayitlar))

    def test_metin_bossa_tazeleme_yok(self):
        kayitlar = [_kayit("2026/9", 178.79e9)]
        self.assertTrue(hdy._metin_veriyle_uyusuyor("", kayitlar))

    def test_kayit_yoksa_tazeleme_yok(self):
        self.assertTrue(hdy._metin_veriyle_uyusuyor("herhangi", []))


class BilancoOzetiTest(unittest.TestCase):
    """Profil kartindaki bilanco kutusu: banka/sanayi ayrimi ve sayi bicimi."""

    def test_banka_satirlari_sanayi_degil(self):
        ozet = bot._bilanco_ozeti("VAKBN")
        if not ozet:
            self.skipTest("VAKBN bilanco verisi yok")
        self.assertIn("Toplam Aktifler", ozet)
        self.assertIn("Net Faiz Geliri", ozet)
        self.assertNotIn("Dönen Varlıklar", ozet)
        self.assertNotIn("Finansal Borç", ozet)

    def test_sanayi_satirlari_korunur(self):
        ozet = bot._bilanco_ozeti("AEFES")
        if not ozet:
            self.skipTest("AEFES bilanco verisi yok")
        self.assertIn("Toplam Varlıklar", ozet)
        self.assertIn("Dönen Varlıklar", ozet)

    def test_sayi_bicimi_turkce(self):
        ozet = bot._bilanco_ozeti("VAKBN")
        if not ozet:
            self.skipTest("VAKBN bilanco verisi yok")
        # 6,395.3 gibi Ingilizce bicim sizmamali (2026-12-03 bulgusu).
        self.assertNotRegex(ozet, r"\d,\d{3}\.\d")


if __name__ == "__main__":
    unittest.main(verbosity=2)
