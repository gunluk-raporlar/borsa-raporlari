// /ru/* eski Turkce slug'li URL'leri transliterasyon (Kiril degil) adlara 301 (2026-10-22).
// Yalnizca /ru/ onekli isteklerde calisir: kotanin patlama yaricapi ve Functions
// harcamasi dil agaci trafigiyle sinirli kalir (architect duzeltmesi 1).
// Eslenme yoksa next(): statik sunum ve _redirects aynen isler (fail-open).
//
// Kapsam: /ru/raporlar -> /ru/otchety, /ru/hisse/TOASO.html ->
// /ru/aktsii/TOASO.html, /ru/derin-analiz/2026-09-09 -> /ru/glubokiy-analiz/...,
// legacy "<tarih>-derin-analiz.html" eki -> "<tarih>-glubokiy-analiz.html".
const ESLEME = {
  "muhasebe-terimleri": "bukhgalterskie-terminy",
  "sirket-haberleri": "korporativnye-novosti",
  "haftasonu-egitimi": "shkola-rinka",
  "borsapy-analiz": "borsapy-signaly",
  "sinyal-karnesi": "svodka-signalov",
  "teknik-analiz": "tekhnicheskiy-analiz",
  "derin-analiz": "glubokiy-analiz",
  "makro-analiz": "makroanaliz",
  "haftasonu": "vykhodnye",
  "haberler": "novosti",
  "raporlar": "otchety",
  "takvim": "kalendar",
  "sozluk": "glossariy",
  "terimler": "terminy",
  "gizlilik": "konfidencialnost",
  "radyo": "radio",
  "hisse": "aktsii",
  "robot": "torgovyy-robot",
};

function segmentDegistir(seg) {
  const html = seg.endsWith(".html");
  let s = html ? seg.slice(0, -5) : seg;
  let degisti = false;
  for (const [eski, yeni] of Object.entries(ESLEME)) {
    if (s === eski) {
      // tam eslesme her zaman eslenir (ru: robot -> torgovyy-robot)
      s = yeni;
      degisti = true;
      continue;
    }
    // idempotans: hedef ad eskiyi iceriyorsa (torgovyy-robot icindeki "robot")
    // sonek eslemesi atlanir — aksi halde her istekte bir 'torgovyy-' daha eklenir
    if (yeni.endsWith(eski)) continue;
    if (s.endsWith("-" + eski)) {
      s = s.slice(0, s.length - eski.length - 1) + "-" + yeni;
      degisti = true;
    }
  }
  return degisti ? s + (html ? ".html" : "") : seg;
}

export async function onRequest(context) {
  try {
    const url = new URL(context.request.url);
    // Sonda egik cizgi + .html birlesimi gecersiz hedef uretiyordu:
    // /ru/haberler.html/ -> /ru/novosti.html/ -> 404. Cizgiyi at.
    const yol = /\.html\/$/.test(url.pathname) ? url.pathname.slice(0, -1) : url.pathname;
    const seg = yol.split("/");
    if (seg[1] !== "ru") return context.next();
    // Legacy duz yapi (2026-12-02, GSC "Bulunamadi (404)"): eski
    // /ru/raporlar/<tarih>-derin-analiz adresi segment eslemesiyle
    // /ru/otchety/<tarih>-glubokiy-analiz oluyordu; oyle bir dosya yok ve
    // hedef 404 veriyordu. Dogru hedef /ru/glubokiy-analiz/<tarih>.
    // `reports` de kabul edilir: Ingilizce agac adiyla gelen ayni yol segment
    // eslemesinde "<tarih>-glubokiy-analiz" olup /ru/otchety altina dusuyor ve
    // 404 veriyordu (2026-12-03 GSC: /zh/reports/2026-09-28-derin-analiz).
    const _legacy = yol.match(/^\/ru\/(?:raporlar|reports)\/(\d{4}-\d{2}-\d{2})-(derin|makro)-analiz(\.html)?$/);
    if (_legacy) {
      const _bolum = _legacy[2] === "derin" ? "glubokiy-analiz" : "makroanaliz";
      return Response.redirect(
        new URL(`/ru/${_bolum}/${_legacy[1]}${_legacy[3] || ""}${url.search}`, url.origin).toString(), 301);
    }
    let degisti = false;
    for (let i = 2; i < seg.length; i++) {
      if (!seg[i]) continue;
      const yeniSeg = segmentDegistir(seg[i]);
      if (yeniSeg !== seg[i]) {
        seg[i] = yeniSeg;
        degisti = true;
      }
    }
    if (degisti) {
      const hedef = new URL(seg.join("/") + url.search, url.origin);
      return Response.redirect(hedef.toString(), 301);
    }
  } catch (hata) {
    // fail-open: yonlendirme hatasi siteyi indirmesin
  }
  return context.next();
}
