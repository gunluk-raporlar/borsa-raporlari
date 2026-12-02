"""dist/ altindaki HTML sayfalarinda <script> bloklarindaki JS yorumlarini siler.

Amac: gelistirici notlari (tarih, kullanici karari, denetim kaydi, eski hata
anlatimi) yayina cikmasin. Yalnizca <script> govdesi islenir; JSON-LD semalari
ve <style> bloklari dokunulmaz.

Kural: YALNIZCA tam-satir yorumlari silinir (satir basinda // ya da /* ... */).
Satir sonundaki yorumlar korunur — bunlar teknik aciklamadir ve silinmesi
JS'i bozma riski tasir (regex literalleri, dizge icindeki //).

Fail-open: bir dosya islenemezse uyari basilir, dosya degismeden birakilir.
"""
from __future__ import annotations

import os
import re
import sys

SCRIPT_RE = re.compile(r"(<script\b)([^>]*)(>)(.*?)(</script\s*>)", re.S | re.I)
ATTR_RE = re.compile(r"""type\s*=\s*["']?([^"'\s>]+)""", re.I)
JS_TIPLERI = {"", "text/javascript", "application/javascript", "module", "text/ecmascript"}


def _js_mi(attrs: str) -> bool:
    """<script> etiketi JS mi? JSON-LD ve diger veri bloklari atlanir."""
    m = ATTR_RE.search(attrs)
    if not m:
        return True
    return m.group(1).strip().lower() in JS_TIPLERI


def _yorumlari_sil(govde: str) -> tuple[str, int]:
    """Tam-satir JS yorumlarini siler; (yeni_govde, silinen_satir) dondurur."""
    kalan: list[str] = []
    silinen = 0
    blokta = False
    for satir in govde.splitlines(keepends=True):
        gov = satir.rstrip("\r\n")
        son = satir[len(gov):]
        if blokta:
            k = gov.find("*/")
            silinen += 1
            if k == -1:
                continue
            blokta = False
            artan = gov[k + 2:].strip()
            if artan:
                kalan.append(artan + son)
            continue
        if re.match(r"^\s*//", gov):
            silinen += 1
            continue
        m = re.match(r"^\s*/\*", gov)
        if m:
            k = gov.find("*/", m.end())
            silinen += 1
            if k == -1:
                blokta = True
                continue
            artan = gov[k + 2:].strip()
            if artan:
                kalan.append(artan + son)
            continue
        kalan.append(satir)
    return "".join(kalan), silinen


def main(kok: str = "dist") -> int:
    dosya = 0
    toplam = 0
    for kkd, _alt, adlar in os.walk(kok):
        for ad in adlar:
            if not ad.endswith(".html"):
                continue
            yol = os.path.join(kkd, ad)
            try:
                with open(yol, encoding="utf-8", newline="") as fh:
                    icerik = fh.read()
            except (OSError, UnicodeDecodeError) as hata:
                print("::warning::js-yorum okunamadi %s: %s" % (yol, hata))
                continue

            sayac = 0

            def _degistir(m, _sayac=None):
                nonlocal sayac
                if not _js_mi(m.group(2)):
                    return m.group(0)
                yeni, n = _yorumlari_sil(m.group(4))
                sayac += n
                return m.group(1) + m.group(2) + m.group(3) + yeni + m.group(5)

            yeni_icerik = SCRIPT_RE.sub(_degistir, icerik)
            if not sayac:
                continue
            try:
                with open(yol, "w", encoding="utf-8", newline="") as fh:
                    fh.write(yeni_icerik)
            except OSError as hata:
                print("::warning::js-yorum yazilamadi %s: %s" % (yol, hata))
                continue
            dosya += 1
            toplam += sayac

    print("[js-yorum] %d dosyada %d yorum satiri silindi" % (dosya, toplam))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "dist"))
