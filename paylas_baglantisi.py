"""Paylas ve kopyala bloklarindaki site adresini sayfanin kanonigine cevirir.

Neden: her sayfada X/Telegram/WhatsApp paylas butonlari ve "baglantiyi kopyala"
dugmesi, sayfanin kendi adresini gomulu tasiyor. Arsiv sayfalarinda bu adres
2026-11 slug gocu oncesi sablondan kalma: dil agacinda Ingilizce yol
(/de/berichte/2026-09-05 sayfasi /reports/2026-09-05.html paylasiyor) ve .html
uzantili. Paylasilan her link iki yonlendirme yiyor ve GSC "Yonlendirmeli
sayfa" sinifini besliyor (2026-12-03: 68 URL'nin 39'u .html bicimi, 200 sayfa
yanlis dil yolunu gomulu tasiyor).

Cozum: gomulu adres, sayfanin <link rel="canonical"> degerine esitlenir.
Canonical zaten yerellesmis ve uzantisiz; boylece paylas butonu da dogru adresi
yayar. Canonical yoksa veya site disi ise dosyaya dokunulmaz.

Kapsam:
  href="https://(twitter.com/intent/tweet|t.me/share/url|wa.me/)?..." icindeki
  site adresi (yuzde-kodlu ya da duz) -> canonical
  writeText('<site>/....html') -> uzantisiz canonical

Baska sayfalara verilen normal <a href> degerleri, harici baglantilar ve
site-arama.json degistirilmez; yalnizca paylas/kopyala bloklari ele alinir.

Idempotenttir: kanonik deger yeniden islemede degismez.
Kullanim: python paylas_baglantisi.py [kok]   (varsayilan ".")
"""

import os
import re
import sys
from urllib.parse import quote_plus

SITE = "https://borsa-raporlari.pages.dev"

# Yurunmeyecek dizinler (site HTML'i icermeyen kaynak/veri/arac agaclari).
HARIC_DIZIN = {".git", "dist", "__pycache__", "web", "data", "docs",
               "functions", "pipeline", "logs", "node_modules",
               "ajan-uyumlulugu", ".github", "ceviri-kuyrugu", "kalite"}

KANONIK_RE = re.compile(r'<link\s+rel="canonical"\s+href="([^"]+)"', re.IGNORECASE)

# Yalnizca paylas servislerinin href'leri; govde grup 1'de kalir.
PAYLAS_RE = re.compile(
    r'(href="https://(?:twitter\.com/intent/tweet|t\.me/share/url|wa\.me/)'
    r'\?[^"]*)"',
    re.IGNORECASE,
)

# Paylas href'i icindeki gomulu site adresi (yuzde-kodlu veya duz).
GOMULU_RE = re.compile(
    r"(?:https?%3A%2F%2F|https?://)borsa-raporlari\.pages\.dev(?:%2F|/)[^\"'&\s]*",
    re.IGNORECASE,
)

KOPYALA_RE = re.compile(r"(writeText\(')([^']*)(')")


def _gomulu_degistir(govde, kanonik):
    """govde icindeki gomulu site adreslerini kanonige cevirir."""
    kodlu = quote_plus(kanonik)
    sayac = {"n": 0}

    def _degistir(m):
        ham = m.group(0)
        yeni = kodlu if "%" in ham else kanonik
        if yeni != ham:
            sayac["n"] += 1
            return yeni
        return ham

    return GOMULU_RE.sub(_degistir, govde), sayac["n"]


def icerik_temizle(icerik):
    """Tek bir HTML metnini temizler; (yeni_icerik, degisen_sayi) doner."""
    m = KANONIK_RE.search(icerik)
    if not m:
        return icerik, 0
    kanonik = m.group(1)
    if not kanonik.startswith(SITE):
        return icerik, 0
    sayac = {"n": 0}

    def _paylas(mm):
        yeni, n = _gomulu_degistir(mm.group(1), kanonik)
        if n:
            sayac["n"] += n
            return yeni + '"'
        return mm.group(0)

    icerik = PAYLAS_RE.sub(_paylas, icerik)

    def _kopyala(mm):
        deger = mm.group(2)
        if SITE in deger and deger.endswith(".html"):
            sayac["n"] += 1
            return mm.group(1) + deger[:-len(".html")] + mm.group(3)
        return mm.group(0)

    icerik = KOPYALA_RE.sub(_kopyala, icerik)
    return icerik, sayac["n"]


def temizle(kok="."):
    """kok altindaki tum *.html dosyalarinin paylas adreslerini duzeltir.

    Donus: {"dosya": degisen dosya sayisi, "baglanti": cevrilen adres sayisi}
    """
    istat = {"dosya": 0, "baglanti": 0}
    for kok_dizin, dizinler, dosyalar in os.walk(kok):
        dizinler[:] = [d for d in dizinler if d not in HARIC_DIZIN]
        for ad in dosyalar:
            if not ad.endswith(".html"):
                continue
            tam = os.path.join(kok_dizin, ad)
            try:
                with open(tam, encoding="utf-8", newline="") as f:
                    icerik = f.read()
            except (OSError, UnicodeDecodeError):
                continue
            yeni, n = icerik_temizle(icerik)
            if not n or yeni == icerik:
                continue
            try:
                with open(tam, "w", encoding="utf-8", newline="") as f:
                    f.write(yeni)
            except OSError:
                continue
            istat["dosya"] += 1
            istat["baglanti"] += n
    return istat


if __name__ == "__main__":
    kok = sys.argv[1] if len(sys.argv) > 1 else "."
    s = temizle(kok)
    print("[Paylas] %d dosyada %d paylas/kopyala adresi kanonige cevrildi (kok=%s)."
          % (s["dosya"], s["baglanti"], kok))
