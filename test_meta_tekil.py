"""meta_tekil testleri (2026-12-03).

Kapsam: tarihli arsiv sayfalarinda meta aciklamayi tekillestiren adim —
tarih/dil cikarimi, dil bagimli tarih bicimi, uc meta etiketinin guncellenmesi
ve idempotentlik. Gercek ag yok; her test kendi gecici dizininde calisir.
"""
import tempfile
import unittest
from pathlib import Path

import meta_tekil


class TarihBulTest(unittest.TestCase):
    def test_uzantisiz(self):
        self.assertEqual(meta_tekil.tarih_bul("raporlar/2026-12-02"), "2026-12-02")

    def test_html_uzantili(self):
        self.assertEqual(meta_tekil.tarih_bul("derin-analiz/2026-09-16.html"), "2026-09-16")

    def test_dil_agacinda(self):
        self.assertEqual(meta_tekil.tarih_bul("en/reports/2026-12-02.html"), "2026-12-02")

    def test_tarihsiz(self):
        self.assertIsNone(meta_tekil.tarih_bul("hisse/TUPRS.html"))
        self.assertIsNone(meta_tekil.tarih_bul("index.html"))

    def test_tarih_sonda_olmali(self):
        self.assertIsNone(meta_tekil.tarih_bul("raporlar/2026-12-02/ek.html"))


class DilBulTest(unittest.TestCase):
    def test_dil_dizinleri(self):
        for d in ("en", "de", "ru", "zh"):
            self.assertEqual(meta_tekil.dil_bul(f"{d}/reports/2026-12-02.html"), d)

    def test_turkce_kok(self):
        self.assertEqual(meta_tekil.dil_bul("raporlar/2026-12-02.html"), "tr")
        self.assertEqual(meta_tekil.dil_bul("index.html"), "tr")


class TarihMetniTest(unittest.TestCase):
    def test_bes_dil(self):
        self.assertEqual(meta_tekil.tarih_metni("2026-09-16", "tr"), "16 Eylül 2026")
        self.assertEqual(meta_tekil.tarih_metni("2026-09-16", "en"), "September 16, 2026")
        self.assertEqual(meta_tekil.tarih_metni("2026-09-16", "de"), "16. September 2026")
        self.assertEqual(meta_tekil.tarih_metni("2026-09-16", "ru"), "16 сентября 2026")
        self.assertEqual(meta_tekil.tarih_metni("2026-09-16", "zh"), "2026年9月16日")

    def test_bilinmeyen_dil_turkceye_duser(self):
        self.assertEqual(meta_tekil.tarih_metni("2026-01-05", "xx"), "5 Ocak 2026")

    def test_tek_haneli_gun_sifirsiz(self):
        self.assertEqual(meta_tekil.tarih_metni("2026-01-05", "tr"), "5 Ocak 2026")


class AciklamaEkleTest(unittest.TestCase):
    HTML = (
        '<meta name="description" content="Sablon metin.">\n'
        '<meta property="og:description" content="Sablon metin.">\n'
        '<meta name="twitter:description" content="Sablon metin.">\n'
    )

    def test_uc_etiket_guncellenir(self):
        yeni, n = meta_tekil.aciklama_ekle(self.HTML, "2026-09-16", "tr")
        self.assertEqual(n, 3)
        self.assertEqual(yeni.count("Sablon metin. — 16 Eylül 2026"), 3)

    def test_tarih_varsa_dokunmaz(self):
        yeni, n = meta_tekil.aciklama_ekle(self.HTML, "2026-09-16", "tr")
        yeni2, n2 = meta_tekil.aciklama_ekle(yeni, "2026-09-16", "tr")
        self.assertEqual(n2, 0)
        self.assertEqual(yeni2, yeni)

    def test_iso_tarih_varsa_dokunmaz(self):
        html = '<meta name="description" content="Rapor 2026-09-16 tarihli.">'
        _, n = meta_tekil.aciklama_ekle(html, "2026-09-16", "tr")
        self.assertEqual(n, 0)

    def test_bos_aciklama_atlanir(self):
        html = '<meta name="description" content="">'
        _, n = meta_tekil.aciklama_ekle(html, "2026-09-16", "tr")
        self.assertEqual(n, 0)

    def test_ilgisiz_meta_dokunulmaz(self):
        html = '<meta name="robots" content="noindex">'
        yeni, n = meta_tekil.aciklama_ekle(html, "2026-09-16", "tr")
        self.assertEqual(n, 0)
        self.assertEqual(yeni, html)


class IslevTest(unittest.TestCase):
    def setUp(self):
        self.dizin = tempfile.TemporaryDirectory()
        self.kok = Path(self.dizin.name)
        (self.kok / "raporlar").mkdir()
        (self.kok / "en" / "reports").mkdir(parents=True)
        self._yaz("raporlar/2026-12-02.html", "Sablon.")
        self._yaz("en/reports/2026-12-02.html", "Template.")
        self._yaz("hisse/TUPRS.html", "Hisse.")

    def tearDown(self):
        self.dizin.cleanup()

    def _yaz(self, rel, metin):
        p = self.kok / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'<meta name="description" content="{metin}">', encoding="utf-8")

    def _oku(self, rel):
        return (self.kok / rel).read_text(encoding="utf-8")

    def test_tarihli_sayfalar_guncellenir(self):
        r = meta_tekil.islev(str(self.kok))
        self.assertEqual(r["degisen_sayfa"], 2)
        self.assertIn("2 Aralık 2026", self._oku("raporlar/2026-12-02.html"))
        self.assertIn("December 2, 2026", self._oku("en/reports/2026-12-02.html"))

    def test_tarihsiz_sayfa_dokunulmaz(self):
        meta_tekil.islev(str(self.kok))
        self.assertEqual(self._oku("hisse/TUPRS.html"),
                         '<meta name="description" content="Hisse.">')

    def test_idempotent(self):
        meta_tekil.islev(str(self.kok))
        r = meta_tekil.islev(str(self.kok))
        self.assertEqual(r["degisen_sayfa"], 0)
        self.assertEqual(r["atlanan"], 2)


if __name__ == "__main__":
    unittest.main()
