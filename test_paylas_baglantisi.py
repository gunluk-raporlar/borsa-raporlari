"""paylas_baglantisi testleri: gomulu paylas adresi kanonige cevrilir."""

import os
import tempfile
import unittest
from urllib.parse import quote_plus

import paylas_baglantisi as pb

KANONIK = "https://borsa-raporlari.pages.dev/de/berichte/2026-09-05"


def sayfa(gomulu, kanonik=KANONIK, kopyala=None):
    """Ornek bir sayfa uretir: canonical + X/Telegram/WhatsApp + kopyala."""
    g = quote_plus(gomulu)
    k = kopyala if kopyala is not None else gomulu
    return (
        '<html><head>'
        f'<link rel="canonical" href="{kanonik}">'
        '</head><body>'
        f'<a class="paylas" href="https://twitter.com/intent/tweet?text=Baslik&url={g}" '
        'target="_blank" rel="noopener">X</a>'
        f'<a class="paylas" href="https://t.me/share/url?url={g}&text=Baslik" '
        'target="_blank" rel="noopener">TG</a>'
        f'<a class="paylas" href="https://wa.me/?text=Baslik%20{g}" '
        'target="_blank" rel="noopener">WA</a>'
        "<a class=\"paylas\" href=\"javascript:void(0)\" "
        f"onclick=\"navigator.clipboard.writeText('{k}')\">link</a>"
        '</body></html>'
    )


class PaylasTest(unittest.TestCase):
    def test_yanlis_dil_yolu_ve_html_kanonige_doner(self):
        html = sayfa("https://borsa-raporlari.pages.dev/reports/2026-09-05.html")
        yeni, n = pb.icerik_temizle(html)
        self.assertEqual(n, 4)  # 3 paylas + 1 kopyala
        self.assertNotIn("%2Freports%2F", yeni)
        self.assertNotIn("2026-09-05.html", yeni)
        self.assertIn(quote_plus(KANONIK), yeni)

    def test_kopyala_uzantisiz_olur(self):
        html = sayfa(
            KANONIK,
            kopyala="https://borsa-raporlari.pages.dev/de/berichte/2026-09-05.html",
        )
        yeni, n = pb.icerik_temizle(html)
        self.assertEqual(n, 1)
        self.assertIn(f"writeText('{KANONIK}')", yeni)
        self.assertNotIn("berichte/2026-09-05.html", yeni)

    def test_idempotent(self):
        html = sayfa("https://borsa-raporlari.pages.dev/reports/2026-09-05.html")
        bir, n1 = pb.icerik_temizle(html)
        iki, n2 = pb.icerik_temizle(bir)
        self.assertGreater(n1, 0)
        self.assertEqual(n2, 0)
        self.assertEqual(bir, iki)

    def test_kanonik_yoksa_dokunulmaz(self):
        html = sayfa("https://borsa-raporlari.pages.dev/reports/2026-09-05.html")
        html = html.replace('<link rel="canonical" href="%s">' % KANONIK, "")
        yeni, n = pb.icerik_temizle(html)
        self.assertEqual(n, 0)
        self.assertEqual(yeni, html)

    def test_site_disi_kanonik_dokunulmaz(self):
        html = sayfa(
            "https://borsa-raporlari.pages.dev/reports/2026-09-05.html",
            kanonik="https://baska.example/2026-09-05",
        )
        yeni, n = pb.icerik_temizle(html)
        self.assertEqual(n, 0)
        self.assertEqual(yeni, html)

    def test_baska_sayfaya_normal_baglanti_korunur(self):
        html = sayfa(KANONIK).replace(
            "</body>",
            '<a href="/raporlar/2026-09-05.html">Baska rapor</a></body>',
        )
        yeni, _ = pb.icerik_temizle(html)
        self.assertIn('href="/raporlar/2026-09-05.html"', yeni)

    def test_harici_baglanti_korunur(self):
        html = sayfa(KANONIK).replace(
            "</body>",
            '<a href="https://borsa-raporlari.pages.dev/baska.html">dis</a></body>',
        )
        yeni, _ = pb.icerik_temizle(html)
        self.assertIn('href="https://borsa-raporlari.pages.dev/baska.html"', yeni)

    def test_duz_gomulu_adres_de_cevrilir(self):
        html = (
            f'<link rel="canonical" href="{KANONIK}">'
            '<a href="https://wa.me/?text=x%20https://borsa-raporlari.pages.dev/'
            'reports/2026-09-05.html">WA</a>'
        )
        yeni, n = pb.icerik_temizle(html)
        self.assertEqual(n, 1)
        self.assertIn(KANONIK, yeni)
        self.assertNotIn("reports/2026-09-05.html", yeni)

    def test_dosya_uzerinde_temizle(self):
        with tempfile.TemporaryDirectory() as d:
            alt = os.path.join(d, "de", "berichte")
            os.makedirs(alt)
            hedef = os.path.join(alt, "2026-09-05.html")
            with open(hedef, "w", encoding="utf-8", newline="") as f:
                f.write(sayfa("https://borsa-raporlari.pages.dev/reports/2026-09-05.html"))
            s = pb.temizle(d)
            self.assertEqual(s["dosya"], 1)
            self.assertEqual(s["baglanti"], 4)
            with open(hedef, encoding="utf-8", newline="") as f:
                icerik = f.read()
            self.assertNotIn("2026-09-05.html", icerik)
            # ikinci gecis degisiklik uretmez
            self.assertEqual(pb.temizle(d), {"dosya": 0, "baglanti": 0})


if __name__ == "__main__":
    unittest.main(verbosity=2)
