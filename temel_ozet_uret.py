"""sirketler.json 'temel' listelerini yerel mali verilerden uretir.

Kaynaklar (hepsi repoda, ag yok):
  - data/hisse-analiz/<KOD>.json  -> Is Yatirim cevrelik mali tablolar (10 donem)
  - data/temel-veri.json          -> TradingView TTM alanlari (nakit, cari oran, EV/FAVOK ...)
  - data/sirketler.json           -> mevcut profiller (TRMET'in elle girilen Midas
                                     notlari gibi) korunur; 'temel' yoksa/saftar ise
                                     uretilen maddeler yazilir.

Kullanim: python temel_ozet_uret.py [--force]
  --force: mevcut 'temel' listesi olsa bile uzerine yazar.
  Cikti tarih damgalidir; veriler guncellendikce tekrar calistirilabilir.
"""
import json
import os
import sys

import editor


def _kaynak_damgasi(son_donem, temel_veri):
    """Kaynak notunun tarih damgasi — sabit yazilmaz, veriden turetilir.

    22.11'e kadar `TARIH = "06.10.2026"` sabitti; betik gunluk akisa
    baglandiginda not her gun ayni tarihi gosterirdi.
    """
    parcalar = []
    if son_donem:
        parcalar.append(f"İş Yatırım {son_donem}")
    g = str(temel_veri.get("guncelleme") or "")
    try:
        y, a, gun = g.split(" ")[0].split("-")
        parcalar.append(f"TradingView {gun}.{a}.{y}")
    except ValueError:
        pass
    return " + ".join(parcalar) if parcalar else "kaynak tarihi bilinmiyor"


def _yukle(yol):
    try:
        with open(yol, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _sira(x):
    try:
        y, c = str(x.get("donem", "")).split("/")
        return int(y) * 10 + int(c)
    except Exception:
        return 0


def _yoy(kayitlar, alan):
    """Son donem ayni cevrek gecen yil karsilastirmasi — (oran, yeni, eski) döner; veri yoksa None."""
    if not kayitlar:
        return None
    son = kayitlar[-1]
    y, c = str(son.get("donem")).split("/")
    gecmis = [k for k in kayitlar if k.get("donem") == f"{int(y) - 1}/{c}"]
    if not gecmis:
        return None
    yeni, eski = son.get(alan), gecmis[0].get(alan)
    try:
        yeni, eski = float(yeni), float(eski)
    except (TypeError, ValueError):
        return None
    if not eski:
        return None
    return ((yeni / eski - 1) * 100, yeni, eski)


def _ttm(kayitlar, alan):
    """Son 12 ay (TTM) değeri. Gelir tablosu kalemleri yıl başından itibaren
    KÜMÜLATİF olduğu için son dört dönemi toplamak çift sayım yapar
    (2026-12-03 bulgusu: VAKBN'de 'aktif devir hızı' 507 mlr TTM ile
    hesaplanıyordu; doğrusu 248 mlr). TTM = son yıllık (/12) + cari YTD -
    geçen yıl aynı YTD. Yıllık dönem yoksa None döner (madde yazılmaz)."""
    if not kayitlar:
        return None
    son = kayitlar[-1]
    try:
        y, c = str(son.get("donem")).split("/")
        y, c = int(y), int(c)
    except (TypeError, ValueError):
        return None
    yillik = next((k for k in reversed(kayitlar) if k.get("donem") == f"{y - 1}/12"), None)
    gecen = next((k for k in kayitlar if k.get("donem") == f"{y - 1}/{c}"), None)
    if yillik is None or gecen is None:
        return None
    try:
        return (float(yillik.get(alan) or 0) + float(son.get(alan) or 0)
                - float(gecen.get(alan) or 0))
    except (TypeError, ValueError):
        return None


def _yorum_cari(x):
    return "güçlü likidite" if x > 2 else "dengeli likidite" if x >= 1 else "kısa vadeli yükümlülük baskısı"


def _yorum_yoy(oran, yeni=None, eski=None):
    """YoY metni; Türkçe ondalık ('%+42.8' degil '%42,8'). Negatif bazda (geçen
    yıl zarar) yüzde oranı yanıltıcıdır; cıkıs/derinlesme metniyle anlatılır
    (25.10 denetim bulgusu: GUBRF '-%233,6' oysa zarar kapanıp kara gecilmisti)."""
    if oran is None:
        return None
    if eski is not None and eski < 0:
        if yeni is not None and yeni > 0:
            return "geçen yılın zararına kıyasla anlamlı değil — zarar kapandı, kâra geçildi"
        return "geçen yılın zararına kıyasla anlamlı değil — zarar devam ediyor"
    ok = ("artış" if oran > 0.5 else "yok denecek düzeyde" if oran > -0.5 else "daralma")
    isaret = "" if oran >= 0 else "-"
    return f"YoY {isaret}%{f'{abs(oran):.1f}'.replace('.', ',')} ({ok})"


def uret(kod, temel_veri):
    tv = (temel_veri.get("hisseler") or {}).get(kod) or {}
    d = _yukle(os.path.join("data", "hisse-analiz", kod + ".json")) or {}
    kayitlar = sorted([x for x in (d.get("bilanco") or []) if x.get("donem")], key=_sira)
    if not kayitlar or not tv:
        return None
    son = kayitlar[-1]
    banka = d.get("tip") == "banka"
    f = lambda x: f"{x:,.0f}".replace(",", ".") if x is not None else "—"
    y1 = lambda x: f"{x:.1f}".replace(".", ",") if x is not None else "—"
    madde = []

    oz = son.get("ozsermaye")
    satis_son = son.get("satis")
    try:
        satis_son = float(satis_son)
    except (TypeError, ValueError):
        satis_son = None

    # 1) Kârlılık + büyüme (çeyreklik YoY)
    if satis_son:
        marj = (float(son.get("net_kar") or 0) / satis_son) * 100
        marj_yorum = ("yüksek" if marj > 20 else "normal" if marj >= 5 else "ince" if marj > 0 else "negatif")
        gelir_ad = "net faiz geliri" if banka else "satış"
        madde.append(f"Son çeyrek ({son.get('donem')}): {gelir_ad} {f(satis_son)} TL, "
                     f"net kâr marjı %{y1(marj)} ({marj_yorum}).")
    for alan, ad in (("satis", "Net faiz geliri" if banka else "Satış"), ("net_kar", "Net kâr")):
        y = _yoy(kayitlar, alan)
        if y is not None:
            madde.append(f"{ad} büyümesi: {_yorum_yoy(*y)}.")
    oz_yoy = None
    if oz:
        eski = [k for k in kayitlar[:-1] if k.get("ozsermaye")]
        if eski:
            try:
                eski_oz = float(eski[-1]["ozsermaye"])
                oz_yoy = (float(oz) / eski_oz - 1) * 100
                madde.append(f"Özkaynak büyümesi: {_yorum_yoy(oz_yoy, float(oz), eski_oz)}.")
            except (TypeError, ValueError, ZeroDivisionError):
                pass

    # 2) Verimlilik: sanayi/ticarette aktif devir hızı, bankada net faiz marjı.
    # Banka bilançosunda 'dönen varlık' ve 'satış' kavramı yoktur; sanayi
    # şirketi kuralını bankaya uygulamak 'ağır varlık tabanı' gibi yanlış
    # yorum üretiyordu (2026-12-03 bulgusu).
    try:
        toplam_varlik = float(son.get("toplam_varlik"))
        ttm_satis = _ttm(kayitlar, "satis")
        if toplam_varlik > 0 and ttm_satis:
            if banka:
                nim = ttm_satis / toplam_varlik * 100
                madde.append(f"Net faiz marjı (TTM net faiz geliri / toplam aktif) %{y1(nim)}.")
            else:
                devir = ttm_satis / toplam_varlik
                yorum = "verimli varlık kullanımı" if devir > 0.5 else "orta varlık kullanımı" if devir > 0.2 else "ağır varlık tabanı (sermaye yoğun sektör normu olabilir)"
                madde.append(f"Aktif devir hızı {y1(devir)} (TTM satış / toplam varlık) — {yorum}.")
    except (TypeError, ValueError):
        pass

    # 2b) Banka kârlılığı: özkaynak kârlılığı (TTM net kâr / özkaynak)
    if banka:
        try:
            ttm_nk = _ttm(kayitlar, "net_kar")
            oz_f = float(oz)
            if ttm_nk is not None and oz_f > 0:
                madde.append(f"Özkaynak kârlılığı (TTM net kâr / özkaynak) %{y1(ttm_nk / oz_f * 100)}.")
        except (TypeError, ValueError):
            pass

    # 3) Borcluluk yapis
    try:
        oz = float(oz)
        fin = float(son.get("finansal_borc") or 0)
        kisa = float(son.get("kisa_borc") or 0)
        uzun = float(son.get("uzun_borc") or 0)
        tv_borc = tv.get("total_debt_fq")
        tv_nakit = tv.get("cash_n_equivalents_fq")
        if oz > 0:
            oran = fin / oz * 100
            # Banka/sigorta bilançolarında Is Yatirim 'finansal borc' alanı
            # dolmaz; %0,0 okunup 'düşük kaldıraç' denmesi yanıltıcıdır
            # (25.10 denetim bulgusu) — sifira yakin deger maddesiz gecer.
            if oran > 0.5:
                yorum = ("düşük kaldıraç" if oran < 20 else "makul kaldıraç" if oran < 60 else "yüksek kaldıraç")
                madde.append(f"Finansal borç / özkaynak %{y1(oran)} ({yorum}); "
                             f"toplam borç (kısa+uzun) / özkaynak %{y1((kisa + uzun) / oz * 100)}.")
        if tv_borc is not None and tv_nakit is not None:
            net = float(tv_borc) - float(tv_nakit)
            if net <= 0:
                madde.append(f"Net finansal borç YOK — nakit, brüt borçtan {f(-net)} TL fazla.")
            else:
                madde.append(f"Net finansal borç {f(net)} TL (TradingView bilanço kesiti).")
    except (TypeError, ValueError):
        pass

    # 4) Likidite: Is Yatirim donen varlik / kisa borc. TradingView cari oran
    # ayni olcutu tekrarliyordu (25.10 denetim bulgusu: cift 'Cari oran'
    # satiri); tek kaynak birakildi. Banka bilançosunda dönen varlık/kısa borç
    # ayrımı yoktur — madde yalnız sanayi/ticaret şirketlerinde yazılır.
    if not banka:
        try:
            cari = float(son.get("donen_varlik")) / float(son.get("kisa_borc"))
            madde.append(f"Cari oran (dönen varlık / kısa borç) {y1(cari)} — {_yorum_cari(cari)}.")
        except (TypeError, ValueError, ZeroDivisionError):
            pass

    # 5) Carpanlar + temettu (TradingView TTM)
    carpanlar = []
    if tv.get("price_earnings_ttm"):
        carpanlar.append(f"F/K {y1(tv['price_earnings_ttm'])}")
    if tv.get("price_book_fq"):
        carpanlar.append(f"PD/DD {y1(tv['price_book_fq'])}")
    if tv.get("enterprise_value_ebitda_ttm"):
        carpanlar.append(f"EV/FAVÖK {y1(tv['enterprise_value_ebitda_ttm'])}")
    tem = tv.get("dividends_yield")
    if tem:
        carpanlar.append(f"temettü verimi %{y1(float(tem))}")
    if carpanlar:
        madde.append("Çarpanlar: " + " · ".join(carpanlar) + ".")

    if not madde:
        return None
    madde.append(f"Kaynak: {_kaynak_damgasi(son.get('donem'), temel_veri)}; "
                 "yorumlar sabit eşik kurallarıyla üretilmiştir, yatırım tavsiyesi değildir.")
    # Yazim sozlugu (editor.YAZIM) bu betikte uygulanmiyordu; "bilanso" gibi
    # hatalar JSON'a ve sayfalara boylece siziyordu (21.11 denetim bulgusu).
    return [editor.imla(m)[0] for m in madde]


def main():
    force = "--force" in sys.argv
    temel_veri = _yukle("data/temel-veri.json") or {}
    sirketler = _yukle("data/sirketler.json") or {}
    yazilan = atlanan = 0
    for kod in sorted(sirketler):
        mevcut = sirketler[kod].get("temel") or []
        if mevcut and not force and any("Midas" in m for m in mevcut):
            # Elle girilen saglayici notlar (orn. TRMET Midas) korunur.
            atlanan += 1
            continue
        madde = uret(kod, temel_veri)
        if madde:
            sirketler[kod]["temel"] = madde
            yazilan += 1
        else:
            atlanan += 1
    # Bicim dosyanin MEVCUT bicimiyle ayni olmali: indent=1 + sondaki satir
    # sonu. indent=2 ile yazildiginda 1678 satirin tamami degisiyor ve gunluk
    # commit okunamaz hale geliyordu (22.11 on-kontrolu).
    with open("data/sirketler.json", "w", encoding="utf-8") as f_:
        json.dump(sirketler, f_, ensure_ascii=False, indent=1)
        f_.write("\n")
    print(f"Temel analiz ozetleri: {yazilan} hisseye yazildi, {atlanan} atlandi (korunan/veri yok).")


if __name__ == "__main__":
    main()
