"""Sitemap bolme testleri (2026-12-03).

Kapsam: kok haritanin `sitemap-canli.xml` + `sitemap-arsiv.xml` olarak ikiye
bolunmesi, `sitemap.xml`'in dizin dosyasina donusmesi ve dizin dosyasini
okuyan yardimcilar. Gercek ag yok; her test kendi gecici dizininde calisir.
"""
import os
import tempfile
import unittest
from pathlib import Path

import i18n
import sitemap_lastmod

SITE = "https://borsa-raporlari.pages.dev"


class HaritaMetniTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.kok = Path(self.dizin.name)

    def tearDown(self):
        self.dizin.cleanup()

    def _yaz(self, ad, metin):
        (self.kok / ad).write_text(metin, encoding="utf-8")

    def test_duz_urlset_aynen_doner(self):
        self._yaz("sitemap.xml", "<urlset><url><loc>https://x/a</loc></url></urlset>")
        self.assertIn("https://x/a", sitemap_lastmod.harita_metni(self.kok))

    def test_index_alt_haritalari_birlestirir(self):
        self._yaz("sitemap.xml",
                  "<sitemapindex>"
                  "<sitemap><loc>https://x/sitemap-canli.xml</loc></sitemap>"
                  "<sitemap><loc>https://x/sitemap-arsiv.xml</loc></sitemap>"
                  "</sitemapindex>")
        self._yaz("sitemap-canli.xml", "<urlset><url><loc>https://x/canli</loc></url></urlset>")
        self._yaz("sitemap-arsiv.xml", "<urlset><url><loc>https://x/arsiv</loc></url></urlset>")
        metin = sitemap_lastmod.harita_metni(self.kok)
        self.assertIn("https://x/canli", metin)
        self.assertIn("https://x/arsiv", metin)

    def test_index_eksik_alt_haritayi_atlar(self):
        self._yaz("sitemap.xml",
                  "<sitemapindex>"
                  "<sitemap><loc>https://x/sitemap-canli.xml</loc></sitemap>"
                  "<sitemap><loc>https://x/yok.xml</loc></sitemap>"
                  "</sitemapindex>")
        self._yaz("sitemap-canli.xml", "<urlset><url><loc>https://x/canli</loc></url></urlset>")
        metin = sitemap_lastmod.harita_metni(self.kok)
        self.assertIn("https://x/canli", metin)
        self.assertNotIn("yok.xml", metin)

    def test_dosya_yoksa_bos(self):
        self.assertEqual(sitemap_lastmod.harita_metni(self.kok), "")

    def test_loclar_index_uzerinden_sayfa_dondurur(self):
        self._yaz("sitemap.xml",
                  "<sitemapindex>"
                  "<sitemap><loc>https://x/sitemap-canli.xml</loc></sitemap>"
                  "</sitemapindex>")
        self._yaz("sitemap-canli.xml",
                  "<urlset><url><loc>https://x/a</loc></url>"
                  "<url><loc>https://x/b</loc></url></urlset>")
        self.assertEqual(sitemap_lastmod.loclar(self.kok), ["https://x/a", "https://x/b"])


class ArsivAyrimiTest(unittest.TestCase):
    def test_tarihli_url_arsiv(self):
        self.assertTrue(i18n._arsiv_url_mu(f"{SITE}/raporlar/2026-12-02"))
        self.assertTrue(i18n._arsiv_url_mu(f"{SITE}/en/reports/2026-12-02"))
        self.assertTrue(i18n._arsiv_url_mu(f"{SITE}/haftasonu-egitimi/2026-09-19"))

    def test_tarihsiz_url_canli(self):
        self.assertFalse(i18n._arsiv_url_mu(f"{SITE}/"))
        self.assertFalse(i18n._arsiv_url_mu(f"{SITE}/hisse/TUPRS"))
        self.assertFalse(i18n._arsiv_url_mu(f"{SITE}/raporlar"))
        self.assertFalse(i18n._arsiv_url_mu(f"{SITE}/derin-analiz"))

    def test_tarih_sonda_olmali(self):
        self.assertFalse(i18n._arsiv_url_mu(f"{SITE}/raporlar/2026-12-02/ek"))


class UrlBlokuTest(unittest.TestCase):
    def test_changefreq_priority_yazilmaz(self):
        blok = i18n._url_bloku(f"{SITE}/hisse/TUPRS", {"lastmod": "2026-12-02"}, [])
        self.assertNotIn("changefreq", blok)
        self.assertNotIn("priority", blok)
        self.assertIn("<lastmod>2026-12-02</lastmod>", blok)

    def test_lastmod_yoksa_etiket_yazilmaz(self):
        blok = i18n._url_bloku(f"{SITE}/x", {}, [])
        self.assertNotIn("<lastmod>", blok)

    def test_sitemap_index_bicimi(self):
        metin = i18n._sitemap_index([("sitemap-canli.xml", "2026-12-03")])
        self.assertIn("<sitemapindex", metin)
        self.assertIn(f"<loc>{SITE}/sitemap-canli.xml</loc>", metin)
        self.assertIn("<lastmod>2026-12-03</lastmod>", metin)

    def test_sitemap_index_bos_lastmod_yazmaz(self):
        metin = i18n._sitemap_index([("sitemap-canli.xml", "")])
        self.assertNotIn("<lastmod>", metin)


class BolmeTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.kok = Path(self.dizin.name)
        self.eski_cwd = os.getcwd()
        os.chdir(self.kok)
        (self.kok / "index.html").write_text(
            "<html><main><h1>Ana</h1></main></html>", encoding="utf-8")
        (self.kok / "raporlar").mkdir()
        (self.kok / "raporlar" / "2026-12-02.html").write_text(
            "<html><main><h1>Rapor</h1></main></html>", encoding="utf-8")
        (self.kok / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f"  <url><loc>{SITE}/</loc><lastmod>2026-12-01</lastmod></url>\n"
            f"  <url><loc>{SITE}/raporlar/2026-12-02</loc>"
            "<lastmod>2026-12-02</lastmod></url>\n"
            "</urlset>\n", encoding="utf-8")

    def tearDown(self):
        os.chdir(self.eski_cwd)
        self.dizin.cleanup()

    def _oku(self, ad):
        return (self.kok / ad).read_text(encoding="utf-8")

    def test_iki_harita_ve_index_yazilir(self):
        i18n.sitemap_guncelle(self.kok, [])
        self.assertTrue((self.kok / "sitemap-canli.xml").exists())
        self.assertTrue((self.kok / "sitemap-arsiv.xml").exists())
        index = self._oku("sitemap.xml")
        self.assertIn("<sitemapindex", index)
        self.assertIn("sitemap-canli.xml", index)
        self.assertIn("sitemap-arsiv.xml", index)

    def test_tarihli_url_arsivde_tarihsiz_canlida(self):
        i18n.sitemap_guncelle(self.kok, [])
        self.assertIn("/raporlar/2026-12-02", self._oku("sitemap-arsiv.xml"))
        self.assertNotIn("/raporlar/2026-12-02", self._oku("sitemap-canli.xml"))
        self.assertIn(f"<loc>{SITE}/</loc>", self._oku("sitemap-canli.xml"))

    def test_changefreq_priority_hicbir_dosyada_yok(self):
        i18n.sitemap_guncelle(self.kok, [])
        for ad in ("sitemap.xml", "sitemap-canli.xml", "sitemap-arsiv.xml"):
            metin = self._oku(ad)
            self.assertNotIn("changefreq", metin, ad)
            self.assertNotIn("<priority>", metin, ad)

    def test_ikinci_kosu_degistirmez(self):
        i18n.sitemap_guncelle(self.kok, [])
        once = {ad: self._oku(ad)
                for ad in ("sitemap.xml", "sitemap-canli.xml", "sitemap-arsiv.xml")}
        i18n.sitemap_guncelle(self.kok, [])
        for ad, metin in once.items():
            self.assertEqual(self._oku(ad), metin, ad)

    def test_index_okunur_kayit_bugune_cekilmez(self):
        i18n.sitemap_guncelle(self.kok, [])
        i18n.sitemap_guncelle(self.kok, [])
        self.assertIn("<lastmod>2026-12-01</lastmod>", self._oku("sitemap-canli.xml"))

    def test_dogrulama_index_uzerinden_calisir(self):
        i18n.sitemap_guncelle(self.kok, [])
        d = i18n.sitemap_dogrula(self.kok, [])
        self.assertEqual(d["eksik_sayilar"]["turkce_eksik"], 0)
        self.assertEqual(d["eksik_sayilar"]["dosyasi_olmayan"], 0)
        self.assertEqual(d["eksik_sayilar"]["tekrarlanan"], 0)


if __name__ == "__main__":
    unittest.main()
