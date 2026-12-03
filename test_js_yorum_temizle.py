"""js_yorum_temizle testleri: yayin agacindaki gelistirici notlari silinir."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "pipeline"))

import js_yorum_temizle as jt  # noqa: E402

SAYFA = (
    '<html><head>'
    '<script type="application/ld+json">{"@type": "NewsArticle"}</script>'
    '<style>/* stil yorumu kalir */ .a{color:#000}</style>'
    '</head><body>'
    '<script>'
    '// 2026-11-04 (gelistirici notu): bu satir yayina cikmamali\n'
    'var a = 1;\n'
    '/* blok not\n'
    '   ikinci satir */\n'
    'var b = 2; // satir sonu yorum KALIR\n'
    '</script>'
    '</body></html>'
)


class JsYorumTest(unittest.TestCase):
    def test_tam_satir_yorumlar_silinir(self):
        yeni, n = jt._yorumlari_sil(
            "// gelistirici notu\nvar a = 1;\n/* blok */\nvar b = 2;\n"
        )
        self.assertEqual(n, 2)
        self.assertNotIn("gelistirici", yeni)
        self.assertNotIn("blok", yeni)
        self.assertIn("var a = 1;", yeni)
        self.assertIn("var b = 2;", yeni)

    def test_satir_sonu_yorum_korunur(self):
        yeni, n = jt._yorumlari_sil("var b = 2; // aciklama\n")
        self.assertEqual(n, 0)
        self.assertIn("// aciklama", yeni)

    def test_jsonld_ve_stil_dokunulmaz(self):
        with tempfile.TemporaryDirectory() as d:
            yol = os.path.join(d, "a.html")
            with open(yol, "w", encoding="utf-8", newline="") as fh:
                fh.write(SAYFA)
            jt.main(d)
            with open(yol, encoding="utf-8", newline="") as fh:
                sonuc = fh.read()
        self.assertNotIn("gelistirici notu", sonuc)
        self.assertIn('{"@type": "NewsArticle"}', sonuc)
        self.assertIn("/* stil yorumu kalir */", sonuc)
        self.assertIn("var a = 1;", sonuc)
        self.assertIn("// satir sonu yorum KALIR", sonuc)

    def test_idempotan(self):
        with tempfile.TemporaryDirectory() as d:
            yol = os.path.join(d, "a.html")
            with open(yol, "w", encoding="utf-8", newline="") as fh:
                fh.write(SAYFA)
            jt.main(d)
            with open(yol, encoding="utf-8", newline="") as fh:
                birinci = fh.read()
            jt.main(d)
            with open(yol, encoding="utf-8", newline="") as fh:
                ikinci = fh.read()
        self.assertEqual(birinci, ikinci)


if __name__ == "__main__":
    unittest.main(verbosity=2)
