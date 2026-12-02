"""sitemap lastmod hesabi testleri (2026-12-02).

Kapsam: `sitemap_lastmod` modulunun tamami — arsiv tarihi, icerik ozeti,
durum dosyasi ve lastmod ilerleme kurali. Gercek ag/dosya yazimi yapilmaz;
her test kendi gecici dizininde calisir.
"""
import json
import os
import tempfile
import unittest

import sitemap_lastmod


class ArsivTarihiTest(unittest.TestCase):
    def test_tarihli_dosya(self):
        self.assertEqual(sitemap_lastmod.arsiv_tarihi("2026-09-21.html"), "2026-09-21")

    def test_uzantisiz_tarih(self):
        self.assertEqual(sitemap_lastmod.arsiv_tarihi("2026-09-21"), "2026-09-21")

    def test_index_tarih_degil(self):
        self.assertIsNone(sitemap_lastmod.arsiv_tarihi("index.html"))

    def test_eksik_sifir_tarih_sayilmaz(self):
        self.assertIsNone(sitemap_lastmod.arsiv_tarihi("2026-9-21.html"))

    def test_sonekli_ad_tarih_sayilmaz(self):
        self.assertIsNone(sitemap_lastmod.arsiv_tarihi("2026-09-21-ek.html"))


class IcerikOzetiTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.kok = self.dizin.name

    def tearDown(self):
        self.dizin.cleanup()

    def _yaz(self, ad, metin):
        yol = os.path.join(self.kok, ad)
        with open(yol, "w", encoding="utf-8") as fh:
            fh.write(metin)
        return yol

    def test_ozet_16_karakter(self):
        yol = self._yaz("a.html", "<p>bir</p>")
        ozet = sitemap_lastmod.icerik_ozeti(yol)
        self.assertEqual(len(ozet), 16)
        self.assertTrue(all(c in "0123456789abcdef" for c in ozet))

    def test_ayni_icerik_ayni_ozet(self):
        a = self._yaz("a.html", "<p>bir</p>")
        b = self._yaz("b.html", "<p>bir</p>")
        self.assertEqual(sitemap_lastmod.icerik_ozeti(a), sitemap_lastmod.icerik_ozeti(b))

    def test_farkli_icerik_farkli_ozet(self):
        a = self._yaz("a.html", "<p>bir</p>")
        b = self._yaz("b.html", "<p>iki</p>")
        self.assertNotEqual(sitemap_lastmod.icerik_ozeti(a), sitemap_lastmod.icerik_ozeti(b))

    def test_dizin_index_html_okur(self):
        self._yaz("index.html", "<p>hub</p>")
        self.assertEqual(sitemap_lastmod.icerik_ozeti(self.kok),
                         sitemap_lastmod.icerik_ozeti(os.path.join(self.kok, "index.html")))

    def test_olmayan_dosya_bos(self):
        self.assertEqual(sitemap_lastmod.icerik_ozeti(os.path.join(self.kok, "yok.html")), "")


class SablonDegisikligiTest(unittest.TestCase):
    """Menu/footer/serit/widget degisikligi lastmod'u tetiklememeli."""

    SABLON = (
        "<!doctype html>\n<html><head><title>{baslik}</title>"
        "<meta name=\"x\" content=\"{meta}\"></head>\n<body>\n"
        "<header><nav><a href=\"/\">{menu}</a></nav></header>\n"
        "<div class=\"ticker-bant\"><span>{serit}</span></div>\n"
        "<main class=\"wrap\">\n"
        "  <div class=\"site-widgets\">{widget}</div>\n"
        "  <div class=\"arama-kutusu\">ara</div>\n"
        "  <div class=\"hero\"><h1>{baslik}</h1></div>\n"
        "  <div class=\"card\">{icerik}</div>\n"
        "</main>\n<footer>{footer}</footer>\n</body></html>"
    )

    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.kok = self.dizin.name

    def tearDown(self):
        self.dizin.cleanup()

    def _ozet(self, ad="a.html", **degisim):
        alanlar = {"baslik": "Baslik", "meta": "m", "menu": "Ana",
                   "serit": "GARAN 1 TL", "widget": "07:00", "icerik": "govde",
                   "footer": "alt"}
        alanlar.update(degisim)
        yol = os.path.join(self.kok, ad)
        with open(yol, "w", encoding="utf-8") as fh:
            fh.write(self.SABLON.format(**alanlar))
        return sitemap_lastmod.icerik_ozeti(yol)

    def test_ayni_sayfa_ayni_ozet(self):
        self.assertEqual(self._ozet("a.html"), self._ozet("b.html"))

    def test_menu_degisikligi_ozeti_degistirmez(self):
        self.assertEqual(self._ozet("a.html"), self._ozet("b.html", menu="Raporlar"))

    def test_footer_degisikligi_ozeti_degistirmez(self):
        self.assertEqual(self._ozet("a.html"), self._ozet("b.html", footer="yeni alt"))

    def test_serit_degisikligi_ozeti_degistirmez(self):
        self.assertEqual(self._ozet("a.html"), self._ozet("b.html", serit="GARAN 2 TL"))

    def test_widget_degisikligi_ozeti_degistirmez(self):
        self.assertEqual(self._ozet("a.html"), self._ozet("b.html", widget="08:30"))

    def test_head_meta_degisikligi_ozeti_degistirmez(self):
        self.assertEqual(self._ozet("a.html"), self._ozet("b.html", meta="n"))

    def test_icerik_degisikligi_ozeti_degistirir(self):
        self.assertNotEqual(self._ozet("a.html"), self._ozet("b.html", icerik="yeni govde"))

    def test_baslik_degisikligi_ozeti_degistirir(self):
        self.assertNotEqual(self._ozet("a.html"), self._ozet("b.html", baslik="Yeni Baslik"))

    def test_main_yoksa_tum_icerik_ozetlenir(self):
        yol = os.path.join(self.kok, "duz.html")
        with open(yol, "w", encoding="utf-8") as fh:
            fh.write("<p>main yok</p>")
        self.assertEqual(len(sitemap_lastmod.icerik_ozeti(yol)), 16)


class DurumDosyasiTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.yol = os.path.join(self.dizin.name, "alt", "durum.json")

    def tearDown(self):
        self.dizin.cleanup()

    def test_yoksa_bos(self):
        self.assertEqual(sitemap_lastmod.durum_oku(self.yol), {})

    def test_bozuk_json_bos(self):
        os.makedirs(os.path.dirname(self.yol))
        with open(self.yol, "w", encoding="utf-8") as fh:
            fh.write("{bozuk")
        self.assertEqual(sitemap_lastmod.durum_oku(self.yol), {})

    def test_liste_ise_bos(self):
        os.makedirs(os.path.dirname(self.yol))
        with open(self.yol, "w", encoding="utf-8") as fh:
            json.dump([1, 2], fh)
        self.assertEqual(sitemap_lastmod.durum_oku(self.yol), {})

    def test_yaz_oku_gidis_donus(self):
        veri = {"a": {"ozet": "0123456789abcdef", "tarih": "2026-12-02"}}
        sitemap_lastmod.durum_yaz(veri, self.yol)
        self.assertEqual(sitemap_lastmod.durum_oku(self.yol), veri)


class LastmodHesaplaTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.kok = self.dizin.name
        self.dosya = os.path.join(self.kok, "sayfa.html")
        self._yaz("<p>ilk</p>")

    def tearDown(self):
        self.dizin.cleanup()

    def _yaz(self, metin):
        with open(self.dosya, "w", encoding="utf-8") as fh:
            fh.write(metin)

    def test_ilk_kosu_bugun(self):
        durum = {}
        self.assertEqual(
            sitemap_lastmod.lastmod_hesapla(durum, "sayfa", self.dosya, "2026-12-02"),
            "2026-12-02")
        self.assertIn("sayfa", durum)

    def test_icerik_degismezse_tarih_korunur(self):
        durum = {}
        sitemap_lastmod.lastmod_hesapla(durum, "sayfa", self.dosya, "2026-12-02")
        self.assertEqual(
            sitemap_lastmod.lastmod_hesapla(durum, "sayfa", self.dosya, "2026-12-09"),
            "2026-12-02")

    def test_icerik_degisirse_bugun(self):
        durum = {}
        sitemap_lastmod.lastmod_hesapla(durum, "sayfa", self.dosya, "2026-12-02")
        self._yaz("<p>ikinci</p>")
        self.assertEqual(
            sitemap_lastmod.lastmod_hesapla(durum, "sayfa", self.dosya, "2026-12-09"),
            "2026-12-09")

    def test_olmayan_dosya_bugun(self):
        durum = {}
        self.assertEqual(
            sitemap_lastmod.lastmod_hesapla(
                durum, "yok", os.path.join(self.kok, "yok.html"), "2026-12-02"),
            "2026-12-02")

    def test_anahtar_bagimsiz(self):
        durum = {}
        sitemap_lastmod.lastmod_hesapla(durum, "a", self.dosya, "2026-12-02")
        self.assertEqual(
            sitemap_lastmod.lastmod_hesapla(durum, "b", self.dosya, "2026-12-09"),
            "2026-12-09")


if __name__ == "__main__":
    unittest.main()
