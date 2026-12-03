// /zh/* eski Turkce slug'li URL'leri pinyin adlara 301 (2026-10-22).
// Yalnizca /zh/ onekli isteklerde calisir: kotanin patlama yaricapi ve Functions
// harcamasi dil agaci trafigiyle sinirli kalir (architect duzeltmesi 1).
// Eslenme yoksa next(): statik sunum ve _redirects aynen isler (fail-open).
//
// Kapsam: /zh/raporlar -> /zh/baogao, /zh/hisse/TOASO.html ->
// /zh/gupiao/TOASO.html, /zh/derin-analiz/2026-09-09 -> /zh/shendu-fenxi/...,
// legacy "<tarih>-derin-analiz.html" eki -> "<tarih>-shendu-fenxi.html".
const ESLEME = {
  "muhasebe-terimleri": "kuaiji-shuyu",
  "sirket-haberleri": "gongsi-xinwen",
  "haftasonu-egitimi": "gushi-xuetang",
  "borsapy-analiz": "borsapy-xinhao",
  "sinyal-karnesi": "xinhao-jifenka",
  "teknik-analiz": "jishu-saomiao",
  "derin-analiz": "shendu-fenxi",
  "makro-analiz": "hongguan-fenxi",
  "haftasonu": "zhoumo",
  "haberler": "xinwen",
  "raporlar": "baogao",
  "takvim": "rili",
  "sozluk": "cidian",
  "terimler": "shuyu",
  "gizlilik": "yinsi",
  "radyo": "guangbo",
  "hisse": "gupiao",
  "robot": "jiaoyi-jiqiren",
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
    // /zh/haberler.html/ -> /zh/xinwen.html/ -> 404. Cizgiyi at.
    const yol = /\.html\/$/.test(url.pathname) ? url.pathname.slice(0, -1) : url.pathname;
    const seg = yol.split("/");
    if (seg[1] !== "zh") return context.next();
    // Legacy duz yapi (2026-12-02, GSC "Bulunamadi (404)"): eski
    // /zh/raporlar/<tarih>-derin-analiz adresi segment eslemesiyle
    // /zh/baogao/<tarih>-shendu-fenxi oluyordu; oyle bir dosya yok ve
    // hedef 404 veriyordu. Dogru hedef /zh/shendu-fenxi/<tarih>.
    // `reports` de kabul edilir: Ingilizce agac adiyla gelen ayni yol segment
    // eslemesinde "<tarih>-shendu-fenxi" olup /zh/baogao altina dusuyor ve
    // 404 veriyordu (2026-12-03 GSC: /zh/reports/2026-09-28-derin-analiz).
    const _legacy = yol.match(/^\/zh\/(?:raporlar|reports)\/(\d{4}-\d{2}-\d{2})-(derin|makro)-analiz(\.html)?$/);
    if (_legacy) {
      const _bolum = _legacy[2] === "derin" ? "shendu-fenxi" : "hongguan-fenxi";
      return Response.redirect(
        new URL(`/zh/${_bolum}/${_legacy[1]}${_legacy[3] || ""}${url.search}`, url.origin).toString(), 301);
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
