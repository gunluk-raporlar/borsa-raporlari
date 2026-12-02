"""Tarihli arsiv sayfalarinda meta aciklamayi tekillestirir (2026-12-03).

Sorun: tarihli arsivler tek sablon aciklama tasiyordu. 45 derin analiz sayfasi
ayni metni, 24 hafta sonu sayfasi ayni metni, 24 borsa okulu dersi ayni metni
paylasiyordu (1.332 sayfada 862 benzersiz aciklama). Google snippet kilavuzu:
"Ayni veya benzer aciklamalar sitenin her sayfasinda yardimci olmaz... mumkun
olan her yerde o sayfaya ozel aciklamalar uretin."

Cozum: aciklamaya sayfanin KENDI tarihini eklemek. Tarih dil bagimli bicimde
ve LLM'e gitmeden eklenir; boylece ceviri maliyeti artmaz ve ceviri anahtari
(sablon metin) degismez.

Islem idempotent: tarih zaten aciklamada varsa dokunulmaz. Gunluk raporlar
aciklamasinda tarihi zaten tasidigi icin atlanir.
"""
from __future__ import annotations

import pathlib
import re

DILLER = ("en", "de", "ru", "zh")

AYLAR = {
    "tr": ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
           "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"],
    "en": ["January", "February", "March", "April", "May", "June",
           "July", "August", "September", "October", "November", "December"],
    "de": ["Januar", "Februar", "März", "April", "Mai", "Juni",
           "Juli", "August", "September", "Oktober", "November", "Dezember"],
    "ru": ["января", "февраля", "марта", "апреля", "мая", "июня",
           "июля", "августа", "сентября", "октября", "ноября", "декабря"],
    "zh": ["1月", "2月", "3月", "4月", "5月", "6月",
           "7月", "8月", "9月", "10月", "11月", "12月"],
}

# Yayina girmeyen agaclar (build.sh ile ayni kapsam)
ATLA = ("/.git/", "/web/", "/node_modules/", "/dist/", "/_SILME-KUYRUGU/",
        "/functions/", "/pipeline/")

_TARIH_RE = re.compile(r"/(\d{4})-(\d{2})-(\d{2})(?:\.html)?$")
_META_RE = re.compile(
    r'(<meta (?:name|property)="(?:description|og:description|twitter:description)"'
    r' content=")([^"]*)(")')


def tarih_bul(yol: str) -> str | None:
    """Yolun sonundaki YYYY-MM-DD tarihini dondurur; yoksa None."""
    m = _TARIH_RE.search(yol.replace("\\", "/"))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


def dil_bul(yol: str) -> str:
    """Yolun ilk parcasi bir dil diziniyse onu, degilse 'tr' dondurur."""
    parcalar = yol.replace("\\", "/").lstrip("./").split("/")
    return parcalar[0] if parcalar and parcalar[0] in DILLER else "tr"


def tarih_metni(iso: str, dil: str = "tr") -> str:
    """'2026-09-16' -> '16 Eylül 2026' / 'September 16, 2026' / '2026年9月16日'."""
    y, a, g = iso.split("-")
    ay = AYLAR.get(dil, AYLAR["tr"])[int(a) - 1]
    if dil == "en":
        return f"{ay} {int(g)}, {y}"
    if dil == "de":
        return f"{int(g)}. {ay} {y}"
    if dil == "zh":
        return f"{y}年{int(a)}月{int(g)}日"
    return f"{int(g)} {ay} {y}"


def aciklama_ekle(html: str, tarih: str, dil: str) -> tuple[str, int]:
    """Uc meta aciklamasina tarihi ekler; zaten varsa dokunmaz.

    Donus: (yeni_html, degisen_etiket_sayisi)
    """
    ek = tarih_metni(tarih, dil)
    sayi = 0

    def _degistir(m: re.Match) -> str:
        nonlocal sayi
        govde = m.group(2).strip()
        if not govde or ek in govde or tarih in govde:
            return m.group(0)
        sayi += 1
        return f"{m.group(1)}{govde} — {ek}{m.group(3)}"

    return _META_RE.sub(_degistir, html), sayi


def islev(kok: str = ".") -> dict:
    """Kok dizindeki tarihli arsiv sayfalarini gezer; ozet dondurur."""
    kok_p = pathlib.Path(kok)
    degisen = etiket = atlanan = 0
    for p in sorted(kok_p.rglob("*.html")):
        rel = p.relative_to(kok_p).as_posix()
        if any(x in "/" + rel for x in ATLA):
            continue
        tarih = tarih_bul(rel)
        if not tarih:
            continue
        html = p.read_text(encoding="utf-8", errors="replace")
        yeni, n = aciklama_ekle(html, tarih, dil_bul(rel))
        if n:
            p.write_text(yeni, encoding="utf-8")
            degisen += 1
            etiket += n
        else:
            atlanan += 1
    return {"degisen_sayfa": degisen, "degisen_etiket": etiket, "atlanan": atlanan}


if __name__ == "__main__":
    import sys

    sonuc = islev(sys.argv[1] if len(sys.argv) > 1 else ".")
    print("[meta-tekil] %(degisen_sayfa)d sayfada %(degisen_etiket)d etiket "
          "guncellendi, %(atlanan)d sayfa atlandi" % sonuc)
