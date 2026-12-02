"""sitemap lastmod hesabi (2026-12-02).

Sorun: her sayfanin lastmod'u derleme gunune esitti — statik sayfalarda
`bugun`, tarihli arsivlerde `os.path.getmtime()`. Site her gun derlendigi
icin 1.331 URL'nin tamami "bugun degisti" diyordu. Google bu sinyali yok
sayar; tarama butcesi degismeyen arsive dagilir.

Kural:
- Tarihli arsiv sayfalari (raporlar/2026-09-21.html gibi) yayin tarihini
  dosya adindan alir; icerik bir daha degismez.
- Statik ve hisse sayfalarinda lastmod YALNIZCA sayfanin KENDI icerigi
  degistiginde ilerler. Ozet, <main> icindeki ortak sablon bloklari
  (saat/hava, dil linkleri, arama kutusu, radyo) atlanarak `hero`dan sonra
  hesaplanir; <head>, header, nav, serit ve footer zaten disaridadir. Boylece
  menu/footer/sablon degisikligi mevcut sayfalarin lastmod'unu tetiklemez.

Durum dosyasi depoda tutulur (data/sitemap-lastmod.json); daily.yml
`git add -A` ile commit eder, boylece koşular arasinda kalici olur.
"""
from __future__ import annotations

import hashlib
import json
import os
import re

DURUM_YOLU = os.path.join("data", "sitemap-lastmod.json")

_MAIN_RE = re.compile(r"<main\b[^>]*>(.*?)</main>", re.S | re.I)
_HERO_RE = re.compile(r'<(?:div|section)\b[^>]*class="[^"]*\bhero\b', re.I)


def _govde(html: str) -> str:
    """Sayfanin kendi icerigi: <main> icinden ortak sablon bloklari atilmis.

    <main> oncesi (head, header, nav, serit) ve sonrasi (footer) disaridadir.
    <main> icindeki ilk bloklar (site-widgets, dil-linkler, arama-kutusu,
    radyo-mini) ortak sablondur; icerik `hero` ile baslar.
    """
    m = _MAIN_RE.search(html)
    ic = m.group(1) if m else html
    h = _HERO_RE.search(ic)
    return ic[h.start():] if h else ic


def arsiv_tarihi(dosya_adi: str) -> str | None:
    """Tarihli arsiv dosya adindan yayin tarihini dondurur; yoksa None.

    'raporlar/2026-09-21.html' -> '2026-09-21'. Bu sayfalar yayindan sonra
    degismez; lastmod'lari dosya adindaki tarihtir.
    """
    kok = dosya_adi[:-5] if dosya_adi.endswith(".html") else dosya_adi
    return kok if re.fullmatch(r"\d{4}-\d{2}-\d{2}", kok) else None


def icerik_ozeti(yol: str) -> str:
    """Sayfanin KENDI iceriginin kisa SHA-1 ozeti; okunamazsa bos dizge."""
    if os.path.isdir(yol):
        yol = os.path.join(yol, "index.html")
    try:
        with open(yol, encoding="utf-8", errors="replace") as f:
            html = f.read()
    except OSError:
        return ""
    return hashlib.sha1(_govde(html).encode("utf-8")).hexdigest()[:16]


def durum_oku(yol: str = DURUM_YOLU) -> dict:
    """Onceki kosunun {anahtar: {"ozet": ..., "tarih": ...}} haritasi."""
    try:
        with open(yol, encoding="utf-8") as f:
            veri = json.load(f)
        return veri if isinstance(veri, dict) else {}
    except (OSError, ValueError):
        return {}


def durum_yaz(durum: dict, yol: str = DURUM_YOLU) -> None:
    """Durum haritasini yazar; yazilamazsa sessizce gecer (fail-open)."""
    try:
        os.makedirs(os.path.dirname(yol), exist_ok=True)
        with open(yol, "w", encoding="utf-8") as f:
            json.dump(durum, f, ensure_ascii=False, indent=0, sort_keys=True)
    except OSError:
        pass


def lastmod_hesapla(durum: dict, anahtar: str, dosya: str, bugun: str) -> str:
    """Icerik degismediyse onceki tarihi korur, degistiyse bugune ceker."""
    ozet = icerik_ozeti(dosya)
    onceki = durum.get(anahtar) or {}
    if ozet and onceki.get("ozet") == ozet and onceki.get("tarih"):
        return onceki["tarih"]
    durum[anahtar] = {"ozet": ozet, "tarih": bugun}
    return bugun


def harita_metni(kok: str = ".") -> str:
    """sitemap.xml metni; dosya bir <sitemapindex> ise alt haritalari birlestirir.

    2026-12-03: kok harita ikiye bolundu (sitemap-canli.xml +
    sitemap-arsiv.xml) ve sitemap.xml bir dizin dosyasi oldu. Dizin
    dosyasindaki <loc> etiketleri SAYFA degil HARITA adresidir; ham
    `<loc>` taramasi yapan cagiranlar iki satir gorup sessizce bos liste
    uretirdi. Bu yardimci iki bicimi de ayni sozlesmeye getirir.
    """
    yol = os.path.join(str(kok), "sitemap.xml")
    try:
        with open(yol, encoding="utf-8") as f:
            xml = f.read()
    except OSError:
        return ""
    if "<sitemapindex" not in xml:
        return xml
    parcalar = []
    for adres in re.findall(r"<loc>([^<]+)</loc>", xml):
        alt = os.path.join(str(kok), adres.rsplit("/", 1)[-1])
        try:
            with open(alt, encoding="utf-8") as f:
                parcalar.append(f.read())
        except OSError:
            continue
    return "\n".join(parcalar)


def loclar(kok: str = ".") -> list[str]:
    """Haritadaki tum sayfa adresleri (dizin dosyasi olsa da)."""
    return re.findall(r"<loc>([^<]+)</loc>", harita_metni(kok))
