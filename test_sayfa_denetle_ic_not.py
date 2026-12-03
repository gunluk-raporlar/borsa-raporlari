"""sayfa_denetle ic-not kurallari: yayin HTML'inde gelistirici notu yakalanir."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import sayfa_denetle as sd  # noqa: E402

TEMIZ = (
    "<html><body><p>BIST 30 gunluk rapor.</p>"
    "<script>var a = 1;</script></body></html>"
)


def bulgu(html):
    return [a for a, _ in sd.ic_not_bulgulari(html)]


class IcNotTest(unittest.TestCase):
    def test_temiz_sayfa_bulgu_vermez(self):
        self.assertEqual(bulgu(TEMIZ), [])

    def test_atif_yorumda_yakalanir(self):
        html = TEMIZ.replace("var a = 1;", "// 2026-11-04 (kullanici karari): x\nvar a = 1;")
        self.assertIn("ic not: gelistirici atfi", bulgu(html))

    def test_tarihli_yorum_satiri_yakalanir(self):
        html = TEMIZ.replace("var a = 1;", "// 2026-10-22: iki yan bosluk\nvar a = 1;")
        self.assertIn("ic not: tarihli yorum satiri", bulgu(html))

    def test_model_adi_yorumda_yakalanir(self):
        html = TEMIZ.replace("var a = 1;", "/* deepseek-v4-flash */\nvar a = 1;")
        self.assertIn("ic not: model adi (yorum)", bulgu(html))

    def test_gelistirici_notu_ve_denetim_kaydi(self):
        html = TEMIZ.replace("BIST 30 gunluk rapor.",
                             "BIST 30 gunluk rapor. gelistirici notu: denetim kaydi")
        b = bulgu(html)
        self.assertIn("ic not: gelistirici notu", b)
        self.assertIn("ic not: denetim kaydi", b)

    def test_uyari_sinifi_bloklamaz(self):
        html = TEMIZ.replace("BIST 30 gunluk rapor.",
                             "BIST 30 gunluk rapor. LLM yok, uydurma riski yok. elle hazirlanir.")
        self.assertEqual(bulgu(html), [])
        toplam = sum(len(k.findall(html)) for k, _ in sd.IC_NOT_UYARI)
        self.assertEqual(toplam, 2)

    def test_tara_temiz_dizinde_sifir_doner(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.html"), "w", encoding="utf-8", newline="") as fh:
                fh.write(TEMIZ)
            self.assertEqual(sd.ic_not_tara(d), 0)

    def test_tara_kirli_dizinde_bir_doner(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.html"), "w", encoding="utf-8", newline="") as fh:
                fh.write(TEMIZ.replace("var a = 1;", "// 2026-11-04 (kullanici istegi): y\nvar a = 1;"))
            self.assertEqual(sd.ic_not_tara(d), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
