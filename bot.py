import os
import json
import math
import time
import html
import socket
import re
from collections import Counter
import pandas as pd
from datetime import datetime, timedelta
import zoneinfo
from openai import OpenAI
from typing import TypedDict
from langgraph.graph import StateGraph, END
import feedparser
import markdown
import logging

# Yayin oncesi sirket adi / makro sayi denetimi (bkz. dogrulama.py)
import dogrulama
# Terim sözlüğü harf-grup tablosu (tek kaynak; i18n.py aynı tabloyu kullanır)
import terim_gruplari
# Dil agaclari arasi slug eslemesi (tek kaynak; i18n.py ayni tabloyu kullanir)
from dil_yollari import hedef_url, menu_tazele, slug_degistir
import editor
import makro_veri
import makro_katalog
# Resmi tatil takvimi (2025-2028): hafta sonu kapisina ek olarak tatil
# gunlerinde de gunluk rapor uretilmesin (2026-11-15).
import resmi_tatil
# sitemap lastmod hesabi: tarihli arsivde dosya adindaki tarih, statik/hisse
# sayfalarinda icerik ozeti (bkz. sitemap_lastmod.py; test: test_sitemap_lastmod.py)
import sitemap_lastmod

# Elle eklenen hisse analiz bolumleri: aciklanan bilancolar + degerlendirmeler
# (bkz. hisse_analiz.py; veri: data/hisse-analiz/<KOD>.json)
import hisse_analiz

# Ag takilmalarinda sonsuza kadar beklememek icin genel soket zaman asimi.
socket.setdefaulttimeout(30)

# ==== LLM SAGLAYICILARI (ana + yedek) ====
# Ana saglayici: AMD Radeon Developer Cloud (Cin'de barindirilir; GitHub
# runner'larindan baglanti arada kopar). Bu yuzden OpenAI-uyumlu bir YEDEK
# saglayici da desteklenir: ALT_API_KEY girilirse AMD'nin tum denemeleri
# tukendiginde (veya hic anahtar verilmazsa) yedek devreye girer.
AMD_API_KEY = os.environ.get("AMD_API_KEY", "")

# Yedek saglayici varsayilani: Groq (ucretsiz katman: ~30 istek/dk, ~1.000 istek/gun;
# model bazli dakikalik token siniri vardir — buyuk promptlar 429 alabilir, bu yuzden
# yedek oncelikli olarak OZET gibi kucuk cagrilara ayrilir, ana rapor AMD'de kalir).
# Ucretsiz anahtar: https://console.groq.com  (secret adi: GROQ_API_KEY veya ALT_API_KEY)
# Alternatif saglayicilar (sadece env ile gec):
#   Google AI Studio: ALT_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/  ALT_MODELS=gemini-2.5-flash
#   OpenRouter:       ALT_BASE_URL=https://openrouter.ai/api/v1        ALT_MODELS=deepseek/deepseek-chat-v3.1:free
ALT_API_KEY = os.environ.get("ALT_API_KEY") or os.environ.get("GROQ_API_KEY", "")
ALT_BASE_URL = os.environ.get("ALT_BASE_URL", "https://api.groq.com/openai/v1")
# Bos birakilirsa (varsayilan) saglayicinin /models listesinden otomatik secilir:
# Groq 2026'da llama-3.3-70b-versatile'i emekli ettigi icin sabit model adi
# "model_not_found" hatasi veriyordu. Tercih sirasi asagida tanimlidir.
ALT_MODELS = [m.strip() for m in os.environ.get("ALT_MODELS", "").split(",") if m.strip()]

# Ikinci yedek: Cloudflare Workers AI (ucretsiz katman: gunluk 10.000 neuron;
# Groq'un dar dakikalik token siniri yoktur, bu yuzden buyuk rapor promptu icin
# de uygundur). Anahtar: dash.cloudflare.com -> My Profile -> API Tokens
# (Workers AI izinli olmali). Gerekli secret'lar: CF_API_KEY ve CF_ACCOUNT_ID.
CF_API_KEY = os.environ.get("CF_API_KEY") or os.environ.get("CLOUDFLARE_API_KEY") or os.environ.get("CLOUDFLARE_API_TOKEN", "")
CF_ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID") or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
CF_MODELS = [m.strip() for m in os.environ.get("CF_MODELS", "").split(",") if m.strip()]

# Ucuncu yedek: OpenRouter (ucretsiz modeller ":free" ekli olur; fonlansiz
# hesapta ~50 istek/gun). Anahtar: https://openrouter.ai/settings/keys
OR_API_KEY = os.environ.get("OR_API_KEY") or os.environ.get("OPENROUTER_API_KEY", "")
OR_BASE_URL = os.environ.get("OR_BASE_URL", "https://openrouter.ai/api/v1")
OR_MODELS = [m.strip() for m in os.environ.get("OR_MODELS", "").split(",") if m.strip()]

# Dorduncu saglayici: NVIDIA NIM (build.nvidia.com) — bircok model ucretsiz
# kredili; OpenAI uyumlu. Anahtar: https://build.nvidia.com/settings/api-keys
NVID_API_KEY = os.environ.get("NVIDIA_API_KEY", "") or os.environ.get("NIM_API_KEY", "")
NVID2_API_KEY = os.environ.get("NVIDIA2_API_KEY", "")
NVID_BASE_URL = os.environ.get("NVID_BASE_URL", "https://integrate.api.nvidia.com/v1")
NVID_MODELS = [m.strip() for m in os.environ.get("NVID_MODELS", "").split(",") if m.strip()]

# Besinci saglayici: Z.ai (GLM) — kullanicinin ucretli anahtari; ucretsiz
# saglayicilarin ortak sunuculari sikistiginda kaliteli ve stabil alternativa.
ZAI_API_KEY = os.environ.get("ZAI_API_KEY", "")

# Altinci saglayici: OpenCode Zen (opencode.ai) — kullanicinin anahtari
# 2026-09'dan beri secrets'ta duruyordu ama hictir baglanmamisti (2026-10-02
# yoklama: anahtar gecerli). Ucretsiz katman cogunlukla yalnizca OpenCode
# uygulamasinin icinden kullanilabilir ("FreeTierError: can only be used
# from within OpenCode"). Not: CF bot korumasi python-urllib UA'sini 1010 ile
# banliyor; istemci opencode/1.0 UA gondermeli. Ucretli modeller bakiye
# harcadigindan havuzda YOK. 2026-10-21: space-bunny-free 410 Gone ile
# KALDIRILDI (API'nin onerdigi yerine gecildi); minimax-m3.1-flash-free ham
# API'den dogrulanmadi — 403/410 donerse zincir siradaki saglayiciya gecer.
OPENCODE_API_KEY = os.environ.get("OPENCODE_API_KEY", "")
OPENCODE_MODELS = [m.strip() for m in os.environ.get("OPENCODE_MODELS", "minimax-m3.1-flash-free").split(",") if m.strip()]

# Yedinci saglayici: Ollama Cloud (ollama.com/v1, OpenAI-uyumlu) — anahtar
# 2026-09'dan beri secrets'ta duruyordu; 2026-10-02 canli yoklamada ucretsiz
# dahil modeller dogrulandi: gpt-oss:120b (0.5 sn) ve nemotron-3-super (1.8 sn).
# glm-5.3-flash/kimi-k3/deepseek ailesi ucretli (402: "add usage credits");
# gemma4:31b calisiyor ama uydurma gecmisiyle havuz politikasina aykiri.
OLLAMA_API_KEY = os.environ.get("OLLAMA_API_KEY", "")
OLLAMA_MODELS = [m.strip() for m in os.environ.get("OLLAMA_MODELS", "gpt-oss:120b,nemotron-3-super").split(",") if m.strip()]

# Sekizinci saglayici: Google Gemini (AI Studio ucretsiz anahtari).
# 2026-10-03 kalite probe'u: sayi-sadakati 5/5 birebir, 6/6 bolum yapisal
# TAM, akici Turkce — uydurma yok. Ama ucretsiz katman ~20 istek/gun ve
# 503 "high demand" firtinalari sik: son-care konumunda, gunde 0-2 cagri.
# Dusunme tokenlari cikis butcesini yediginden rapor cagrilari 16k butce
# ile calisir (llm_call zaten 16000).
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODELS = [m.strip() for m in os.environ.get("GEMINI_MODELS", "gemini-3.8-flash").split(",") if m.strip()]

# Dokuzuncu saglayici: Mistral API (kullanicinin aboneligi, aylik kredi;
# 2026-11-12 kullanici karari: ZAI haftalik kota tukenirken guvenilir ucretli
# yedek olarak eklendi). TEK MODEL DeepSeek V4.1 Flash: GLM 5.3 Flash listeden
# cikarildi (2026-11-12 kullanici karari — "cift para oduyoruz"; i18n
# kosularinda basarisiz GLM denemeleri de faturalanmisti). ZAI/Discovery'deki
# ayni modellerden bagimsiz faturalanir.
# NOT: Secret 2026-11-12 gecesi "MISRAL_API_KEY" (yazim hatasi) adiyla da
# eklendi; yanlis adla eklenen anahtar da calissin diye eski ad okunur —
# secret dogru adla yenilenince bu eski-ad okumasi cikarilebilir.
MISTRAL_API_KEY = os.environ.get("MISTRAL_API_KEY") or os.environ.get("MISRAL_API_KEY", "")
MISTRAL_BASE_URL = os.environ.get("MISTRAL_BASE_URL", "https://api.mistral.ai/v1").rstrip("/")
MISTRAL_MODEL_TERCIH = [m.strip() for m in os.environ.get(
    "MISTRAL_MODELS", "deepseek-v4-1-flash-1017").split(",") if m.strip()]

# intern-ai discovery servisi (2026-10-15, kullanici karari): ceviri hattindaki
# DISCOVERY hesabi bot'un icerik ureticilerine de baglandi. deepseek-v4-flash-0731
# 2026-10-31'de kalkti; yerine deepseek-v4.1-flash-1017 geldi (kullanici bildirimi).
# atria-dawn bu planda YOK (404 "not supported by TokenPlan") — listede yok.
# NOT: tokenplan hesabi bilincli olarak BOT'A BAGLANMADI (kullanici karari —
# hesap kullanimlarini panelinden takip edip optimizasyonu kendisi yapiyor).
DISC_API_KEY = os.environ.get("DISCOVERY_API_KEY", "")
DISC_BASE_URL = os.environ.get("DISCOVERY_BASE_URL",
                               "https://discovery-api.intern-ai.org.cn/v1").rstrip("/")
DISC_MODEL_TERCIH = [m.strip() for m in os.environ.get(
    "DISC_MODELS",
    "deepseek-v4.1-flash-1017,deepseek-v4-pro-0813,glm-5.3,minimax-m3").split(",") if m.strip()]
# Dusunme: ceviri dogrulamasi "thinking:{type:disabled}"in deepseek tarafinda
# kabul edildigini ve sureyi 30-90 sn'den 3-20 sn'ye indirdigini gosterdi.
# Havuz cagrilari icin varsayilan KAPALI (DISC_DUSUNME=acik ile geri acilir).
# Derin/makro analiz dogrudan yollari kalite icin varsayilan (dusunme acik)
# birakilir — 600 sn butceleri bunu karsilar.
DISC_DUSUNME_KAPALI = os.environ.get("DISC_DUSUNME", "kapali").strip().lower() != "acik"
NVID_MODEL_TERCIH = [
    # Sira CANLI test ile dogrulandi (2026-09-25): once hizli+calisan modeller.
    # Kalite politikasi (2026-09): dusuk parametreli modeller (gemma-4-31b,
    # gpt-oss-20b) uydurma yaptigi icin cikarildi; yalnizca buyuk modeller.
    # 2026-09-29 kullanici karari: glm-5.3 ailesi EN ONE — diger modeller
    # makro/derin raporlarda asiri sayi uyduruyor (34 duzeltme). NVIDIA
    # uzerindeki z-ai/glm-5.3(+flash) NIM kredisiyle ucretsiz; ZAI haftalik
    # kota paylasimi harcanmaz.
    "glm-5.3",                        # OK, 4.7 sn (alt dize eslesmesi glm-5.3-flash'i da yakalar — istenen)
    "nemotron-3-ultra-550b-a55b",     # ~550B MoE  (OK, 0.9 sn)
    # 2026-10-21 kullanici istegi; NIM'deki tam kimlik nvidia/nemotron-3.5-super-vl-120b-a12b
    # — alt dize eslesmesiyle yakalanir (VL ama metin istegi de kabul eder).
    "nemotron-3.5-super-vl",
    "nemotron-3-super-120b-a12b",     # 120B MoE   (OK, 7.5 sn)
    "kimi-k3",
    "kimi-k2.6",
]  # NOT: "deepseek-v4.1-flash" NIM'de 30 sn timeout veriyor, "llama-3.1-nemotron-70b" 404; cikarildi.

# Model emekleme durumlarina karsi otomatik secim icin tercih siralari
# (icerik eslesmesiyle bulunur; saglayici tam adlandirmayi degistirse de calisir).
# Kalite politikasi (2026-09 kullanici karari): dusuk parametreli modeller
# uydurma yaptigi icin TUM havuzlarda cikarildi; yalnizca buyuk modeller.
GROQ_MODEL_TERCIH = ["gpt-oss-120b", "llama-4-maverick", "llama-3.3-70b-versatile"]
CF_MODEL_TERCIH = ["llama-3.3-70b-instruct-fp8-fast", "llama-4-scout", "llama-3.3-70b-instruct", "llama-3.1-8b-instruct"]
OR_MODEL_TERCIH = [
    "glm-5.2",                      # Z.ai GLM-5.2 (ucretsiz) — 2026-09-29: glm ailesi once
    "nemotron-3-ultra-550b-a55b",   # ~550B MoE (en buyuk ucretsiz)
    "nemotron-3.5-super-vl",        # 2026-10-21 kullanici istegi (nvidia/nemotron-3.5-super-vl:free)
    "nemotron-3-super-120b-a12b",   # ~120B MoE
    "nemotron-3.5-lightning",       # 1M baglam
    "nex-n2.5-pro",
    # 2026-10-21 kullanici istegiyle GERI eklendi (thinkingmachines/inkling:free).
    # ":free" suzgesi inkling-small'i dusurur. 2 Ekim'de 403 (agentic harness)
    # verip cikarilmisti; 403 tekrarlarsa bu satir yine cikarilir.
    "inkling",
]  # 2026-09: gemma-4-31b/26b, qwen3.8-27b, ling-3.0-flash-fin, inkling-small cikarildi (uydurma).
   # 2026-10-02: "inkling" cikarilmisti — OpenRouter modeli "agentic harness" kisitina
   # aldi; ham API cagrisina 403 donuyor ("only available on agentic harnesses"),
   # her rotasyon sonunda son deneme hakki bosa gidiyordu. (21 Ekim'de kullanici
   # istegiyle geri eklendi.)

# Z.ai (GLM) model tercih sirasi — bot.py'deki tum Z.ai cagrilari bunu kullanir.
# YALNIZCA glm-5.3-flash: kullanici karari (2026-09) — buyuk glm-5.3, ZCode'la
# paylasilan haftalik kotayi hizla tukettigi icin kullanilmaz; 4.5/4.7 de
# uydurma yaptigi icin cikarildi. ZAI_MODEL env ile override hala mumkun.
ZAI_MODEL_TERCIH = ["glm-5.3-flash"]

# Uydurma esigi (2026-09-29 kullanici karari): glm-5.3 ailesi disi modeller
# raporlarda asiri sayi uyduruyor (29.09 makro: 34 duzeltme). Derin/makro
# analiz yollarinda dogrulama bu kadar duzeltme yapmak zorunda kalirsa yanit
# reddedilip siradaki (GLM-oncelikli) model denenir.
UYDURMA_ESIGI = int(os.environ.get("UYDURMA_ESIGI", "10"))

# Yayin politikasi (2026-10-06 kullanici karari): bu hisseler sitede asla
# olumlu degerlendirilmez / AL sinyali uretilmez. Teknik tarama puani ne
# olursa olsun "genel" degerlendirme NÖTR'e cekilir; robot da AL adayi olarak
# almaz (robot.py'deki KARA_LISTE kopyasi ile senkron tutulmali).
KARA_LISTE = {
    "DSTKF": ("Şirket ve bağlı sahiplerinin yatırım bağlantıları soruşturma "
              "konusu (Tera Holding bağlantılı haberler); divalans kaynaklı tek "
              "gün -%27 fiyat kırılmaları (25 Eylül, 5 Ekim 2026) değerlendirme "
              "serisini de bozuyor."),
}

if not (AMD_API_KEY or ALT_API_KEY or CF_API_KEY or OR_API_KEY or NVID_API_KEY
        or OPENCODE_API_KEY or OLLAMA_API_KEY or GEMINI_API_KEY or DISC_API_KEY
        or MISTRAL_API_KEY):
    raise SystemExit("AMD/ALT/CF/OR/NVIDIA/OPENCODE/OLLAMA/GEMINI/DISCOVERY/MISTRAL anahtarlarindan en az biri ayarlanmali!")

# Varsayilan model: 1B parametrelik MiniCPM5-1B karmasik Turkce promptlarda Ingilizce
# ic-konusma uretip talimatlari rapora sicrayabilir ve tekrar dongusune girebilir;
# bu yuzden varsayilan daha guclu bir model. Hafif model gerekirse AMD_MODEL ile secilebilir.
AMD_MODEL = os.environ.get("AMD_MODEL", "DeepSeek-V4-Flash")

# Opsiyonel: virgulle ayrilmis fallback modeller (environment ile kontrol edilebilir)
# GLM-5.3-Flash AMD galerisinde mevcut ve canli testte sorunsuz (2026-09 panel kaydi).
# 2026-10-02 canli yoklama: MiMo-V2.6-Flash (1.5 sn) ve DeepSeek-V4.1-Flash
# (117 sn — yavas, son care) eklendi. DeepSeek-V4-Flash-Vision-Exp hizliydi
# ama VLM/deneysel oldugundan varsayilan filtrede kalmaya devam eder.
AMD_FALLBACK_MODELS = [m.strip() for m in os.environ.get("AMD_FALLBACK_MODELS", "Qwen3.8-Flash-Next,GLM-5.3-Flash,MiMo-V2.6-Flash,DeepSeek-V4.1-Flash").split(",") if m.strip()]  # MiniCPM5-1B cikarildi: Turkce raporu tasiyamiyor, talimat eko + Ingilizce karistirma yapiyor

# Eger VLM (vision-language) modellerini explicit olarak kullanmak isterseniz bu environment'i 1 yapin
AMD_INCLUDE_VLM = os.environ.get("AMD_INCLUDE_VLM", "0") == "1"


def _is_vlm_model(name: str) -> bool:
    n = (name or "").lower()
    return any(tok in n for tok in ("vision", "vlm", "image", "visual"))


# Nihai model listesi: once ana model, sonra fallback modeller (VLM'ler opsiyonel olarak haric tutulur)
AMD_MODEL_LIST = [AMD_MODEL] + [m for m in AMD_FALLBACK_MODELS if m != AMD_MODEL]
if not AMD_INCLUDE_VLM:
    AMD_MODEL_LIST = [m for m in AMD_MODEL_LIST if not _is_vlm_model(m)]
# 2026-10-06 kullanici karari: AMD havuzunda DeepSeek-V4-Flash (AMD_MODEL)
# one gecsin. 2026-09-29'daki "GLM-5.3 once" siralamasi kaldirildi: AMD
# galerisindeki GLM-5.3-Flash yogunluk limitine takiliyor (429, concurrency
# 16; 2026-10-06 yoklamasi) ve zincir butcesini yiyor. Liste artik env
# override'a saygi duyar: AMD_MODEL her zaman bastadir.
_LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "240"))  # saniye; uzun analitik yanitlarda env ile artirilir

client = OpenAI(
    api_key=AMD_API_KEY,
    base_url="https://developer.amd.com.cn/radeon/api/v1",
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if AMD_API_KEY else None

alt_client = OpenAI(
    api_key=ALT_API_KEY,
    base_url=ALT_BASE_URL,
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if ALT_API_KEY else None

cf_client = OpenAI(
    api_key=CF_API_KEY,
    base_url=f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/v1",
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if CF_API_KEY and CF_ACCOUNT_ID else None

or_client = OpenAI(
    api_key=OR_API_KEY,
    base_url=OR_BASE_URL,
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if OR_API_KEY else None

mistral_client = OpenAI(
    api_key=MISTRAL_API_KEY,
    base_url=MISTRAL_BASE_URL,
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if MISTRAL_API_KEY else None

nvid_client = OpenAI(
    api_key=NVID_API_KEY,
    base_url=NVID_BASE_URL,
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if NVID_API_KEY else None

# Ikinci NVIDIA anahtari (2026-10-21): i18n hattindakiyle ayni NIM ucunda
# ikinci kota; derin analiz zinciri "NVID2" etiketiyle one aliyor.
nvid2_client = OpenAI(
    api_key=NVID2_API_KEY,
    base_url=NVID_BASE_URL,
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if NVID2_API_KEY else None

zai_client = OpenAI(
    api_key=ZAI_API_KEY,
    base_url="https://api.z.ai/api/coding/paas/v4/",
    timeout=max(300.0, _LLM_TIMEOUT),
    max_retries=1,
) if ZAI_API_KEY else None

# OpenCode Zen: CF bot korumasi python UA'sini 1010 ile banladigindan
# istemci OpenCode CLI'nin UA'sini taklit eder (2026-10-02 canli test).
opencode_client = OpenAI(
    api_key=OPENCODE_API_KEY,
    base_url="https://opencode.ai/zen/v1",
    timeout=_LLM_TIMEOUT,
    max_retries=0,
    default_headers={"User-Agent": "opencode/1.0"},
) if OPENCODE_API_KEY else None

ollama_client = OpenAI(
    api_key=OLLAMA_API_KEY,
    base_url="https://ollama.com/v1",
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if OLLAMA_API_KEY else None

gemini_client = OpenAI(
    api_key=GEMINI_API_KEY,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai",
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if GEMINI_API_KEY else None

# intern-ai discovery: DISCOVERY hesabi tek basina bagli (tokenplan hesabi
# bilincli olarak bot'a baglanmadi — kullanici hesap kullanimini panelinden
# izleyip optimizasyonu kendisi yapiyor).
disc_client = OpenAI(
    api_key=DISC_API_KEY,
    base_url=DISC_BASE_URL,
    timeout=_LLM_TIMEOUT,
    max_retries=0,
) if DISC_API_KEY else None

# Takip edilen BIST30 hisseleri (Guncel liste)
HISSELER = [
    "AEFES", "AKBNK", "ASELS", "ASTOR", "BIMAS", "EKGYO", "ENKAI",
    "EREGL", "FROTO", "GARAN", "GUBRF", "ISCTR", "KCHOL", "KRDMD", "MGROS",
    "PETKM", "PGSUS", "SAHOL", "SASA", "SISE", "TAVHL", "TCELL", "THYAO",
    "TOASO", "TRALT", "TRMET", "TTKOM", "TUPRS", "VAKBN", "YKBNK"
]

# ---- YEREL VERI DEPOSU (hafiza katmani) ----
DATA_DIR = "data"


def save_daily(category, date_str, data):
    """Veriyi data/<category>/<tarih>.json olarak kaydeder."""
    klasor = os.path.join(DATA_DIR, category)
    os.makedirs(klasor, exist_ok=True)
    with open(os.path.join(klasor, f"{date_str}.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_recent(category, gun=30):
    """Son N gunun verisini (en yeni once) listeler."""
    klasor = os.path.join(DATA_DIR, category)
    if not os.path.isdir(klasor):
        return []
    dosyalar = sorted([f for f in os.listdir(klasor) if f.endswith(".json")], reverse=True)
    sonuc = []
    for f in dosyalar[:gun]:
        try:
            with open(os.path.join(klasor, f), encoding="utf-8") as fh:
                sonuc.append({"date": f.replace(".json", ""), "data": json.load(fh)})
        except Exception:
            continue
    return sonuc


# Haber RSS kaynaklari (2026-09 genisletildi: 6 -> 12 kaynak)
# Hepsi canli test edildi (HTTP 200 + gecerli RSS). Radyo ve gunluk raporlar
# bu havuzu kullanir; kaynak cesitliligi arttikca konular da cesitlenir.
HABER_KAYNAKLARI = {
    "BloombergHT": "https://www.bloomberght.com/rss",
    "CNN Türk": "https://www.cnnturk.com/feed/rss/ekonomi/news",
    "HaberTürk": "https://www.haberturk.com/rss",
    "Ekonomim-Piyasa": "https://www.ekonomim.net/rss/piyasa-10",
    "Ekonomim-Ekonomi": "https://www.ekonomim.net/rss/ekonomi-5",
    "Ekonomim-Sirket": "https://www.ekonomim.net/rss/sirket-12",
    # ---- eklenen kaynaklar ----
    "NTV Ekonomi": "https://www.ntv.com.tr/ekonomi.rss",
    "TRT Haber Ekonomi": "https://www.trthaber.com/ekonomi_articles.rss",
    "AA Ekonomi": "https://www.aa.com.tr/tr/rss/default?cat=ekonomi",
    "Sözcü Ekonomi": "https://www.sozcu.com.tr/rss/ekonomi.xml",
    "Dünya": "https://www.dunya.com/rss",
    "Ekonomist": "https://www.ekonomist.com.tr/rss",
    # ---- 2026-09 genisletme-2: kullanici onerileri + RSS rehberi taramasindan ----
    "Sabah Ekonomi": "https://www.sabah.com.tr/rss/ekonomi.xml",
    "Hürriyet Ekonomi": "https://www.hurriyet.com.tr/rss/ekonomi",
    "CNBC-e": "https://www.cnbce.com/rss",
    "Doviz.com": "https://www.doviz.com/news/rss",
    "NTV Para": "https://www.ntv.com.tr/ntvpara.rss",
    "Sözcü Borsa": "https://www.sozcu.com.tr/feeds-rss-category-borsa",
    "Forbes TR": "https://www.forbes.com.tr/rss",
    "Capital": "https://www.capital.com.tr/rss/all",
    "Mynet Finans": "https://www.mynet.com/rss/publisher-finans.rss",
    "Foreks": "https://www.foreks.com/rss/",
    "Investing TR Piyasa": "https://tr.investing.com/rss/market_overview.rss",
    "Paranın Yönü": "https://www.paraninyonu.com.tr/rss.xml",
}

# Finansla ilgisiz haber basliklarini elemek icin filtre
FINANS_DISI_KELIMELER = [
    "masterchef", "survivor", "on numara", "sayisal loto", "milli piyango",
    "hava durumu", "magazin", "dizi", "burc", "futbol", "mac sonucu",
    # 2026-09 eklentisi: gozlenen gurultu ornekleri (super loto, mac saatleri,
# magazin pozlari, tv yayin akisi) ve Turkce karakterli karsiliklari.
"süper loto", "süperloto", "loto", "iddaa", "bahis", "maç", "maç sonucu",
"hangi kanalda", "canlı izle", "canlı izlenir", "yayın akışı", "tv yayın",
"aile pozu", "mutlu aile", "pozu", "ünlü şarkıcı", "ünlü oyuncu", "oyuncu", "şarkıcı", "sporcu",
"astroloji", "transfer haberi", "iddaa tahmin", "puan durumu",
# gundem/magazin/kaza haberleri borsayi ilgilendirmiyor (kredibilite)
    "cinayet", "olümüne", "ölümüne", "oldur", "öldür", "intihar", "tecavüz",
    "darp", "kavga", "tutukland", "gözaltına", "uyuşturucu", "taciz",
    "babası kendisini", "yardım iste", "bebek", "gelin", "damat", "nişanlı",
    "düğün", "boşandı", "aşk yaşadı", "sevgilisi",
]


class AgentState(TypedDict):
    news_data: str
    tech_data: str
    tech_prices: dict
    fundamental_data: str
    final_report: str
    portfoy_ozet: str


# Configure basic logging
logging.basicConfig(level=os.environ.get("LOGLEVEL", "INFO"))
logger = logging.getLogger("bot")


# ---------- HABER AJANI ----------

# Genel akis veren kaynaklar (magazin/spor/loto tasiyor): bu kaynaklarda baslik
# finans sozluguyle eslesmiyorsa alinmaz.
GENEL_AKIS_KAYNAKLARI = {"HaberTürk", "Dünya", "Capital", "Forbes TR", "Ekonomist"}
FINANS_ANAHTARLARI = [
    "borsa", "hisse", "endeks", "faiz", "enflasyon", "dolar", "kur", "tl", "bütçe",
    "cari", "ihracat", "ithalat", "kap ", "bilanço", "kâr", "zarar", "banka", "kredi",
    "tahvil", "altın", "petrol", "ekonomi", "sanayi", "üretim", "büyüme", "istihdam",
    "işsizlik", "vergi", "yatırım", "fon", "merkez bankası", "tcmb", "ihale",
    "temettü", "halka arz", "reel getiri", "portföy", "swap", "rezerv", "maliyet",
]

def jev_haber_ele(basliklar):
    """Typesafe Jev (System One) ile haber basliklarini ilgiliyige gore eler.

    Her baslik icin "BIST 30 / makro etkiler mi?" noul kapisi sorulur;
    esik altindakiler dusurulur. Anahtar tanimli degilse, API hatasinda
    veya butun basliklar elenirse None doner — cagiran taraf mevcut
    listeyi aynen kullanir (keyword filtresi tek basina kalir).
    Jev yalnizca yapilandirilmis karar uretir (metin yok, uydurma yok);
    2026-10-02 probe: 114-190 ms/gh, guven 0.96-1.0, ~480 token/cagri.
    """
    anahtar = os.environ.get("TYPESAFE_API_KEY", "")
    if not anahtar or not basliklar:
        return None
    esik = float(os.environ.get("JEV_HABER_ESIK", "0.45"))
    import urllib.request
    import urllib.error
    skorlu = []
    for baslik in basliklar[:40]:
        govde = {
            "state": baslik,
            "model": "jev-latest",
            "questions": {
                "etkiler": {
                    "type": "noul",
                    "instructions": ("Bu haber BIST 30 borsasindaki bir sirketi "
                                     "veya Turkiye makro ekonomik gorunumunu "
                                     "(faiz, enflasyon, kur, buyume, enerji) "
                                     "dogrudan etkileyebilir nitelikte"),
                },
            },
        }
        sonuc = None
        # 429/529 icin docs onerisi: ustel geri cekilme; 2 tekrar yeter
        for deneme in range(3):
            req = urllib.request.Request(
                "https://api.typesafe.ai/v1/systemone",
                data=json.dumps(govde).encode(), method="POST",
                headers={"Authorization": f"Bearer {anahtar}",
                         "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=45) as r:
                    sonuc = json.loads(r.read().decode())
                break
            except urllib.error.HTTPError as h:
                if h.code in (429, 529) and deneme < 2:
                    time.sleep(2 * (deneme + 1))
                    continue
                logger.warning("[Haber Ajani] Jev HTTP %s; kapisi atlanıyor.", h.code)
                return None
            except Exception as e:
                logger.warning("[Haber Ajani] Jev erisilemedi (%s); kapisi atlanıyor.",
                               type(e).__name__)
                return None
        if not sonuc:
            return None
        noul = (sonuc.get("answers", {}).get("etkiler", {}) or {}).get("noul")
        if noul is None:
            logger.warning("[Haber Ajani] Jev yanitinda noul yok; kapisi atlanıyor.")
            return None
        skorlu.append((float(noul), baslik))
    if not skorlu:
        return None
    skorlu.sort(key=lambda c: c[0], reverse=True)
    tutulan = [b for n, b in skorlu if n >= esik]
    if len(tutulan) < 10:  # asiri eleme korumasi: en iyi 10 mutlaka kalir
        tutulan = [b for _, b in skorlu[:10]]
    # Kaynak sirasini koru (liste zaten kaynak sirasinda)
    tutulan_kume = set(tutulan)
    return [b for b in basliklar if b in tutulan_kume]


# Sirket adi eslestirme takmalari (2026-10-06 RAG katmani): haber basliklarinda
# hisse kodu gecmedigi icin unvan/takma adla eslestirme yapilir. DSTKF satiri
# KARA_LISTE ile birlikte modeli "bu hisse krizde, AL/olumlu yok" seklinde
# baglar (Tera/Destek vakasi: baslik "Tera Finansal" der, kod DSTKF yazmaz).
SIRKET_TAKMA = {
    "DSTKF": ["Tera Finansal", "Tera Holding", "Destek Finans", "Destek Faktoring"],
    "TRMET": ["TR Anadolu Metal", "Koza Anadolu"],
    "TRALT": ["Türk Altın"],
}


def _sirket_baglam_metni(basliklar):
    """Haber basliklarini sirket unvanlariyla eslestirip modele 'sirket baglami'
    blogu uretir: kara liste uyarisi + eslesen basliklar. Eslisme yoksa bos
    doner (prompt kirlenmez). Kural tabanlidir; LLM kullanmaz."""
    if not basliklar:
        return ""
    eslesen = {}
    for satir in basliklar:
        for kod, ad in HISSE_ADLARI.items():
            # Unvan/takma ad: buyuk-kucuk harf duyarsiz, min 5 karakter (kisa
            # adlar yanlis eslesir — or. "BİM"). Hisse kodu: harf duyarli
            # (buyuk harf token, baska kelimenin icine gomecek kadar kisik degil).
            if kod in satir:
                eslesen.setdefault(kod, []).append(satir)
                continue
            anahtarlar = [a for a in ([ad] + SIRKET_TAKMA.get(kod, [])) if len(a) >= 5]
            if any(a.lower() in satir.lower() for a in anahtarlar):
                eslesen.setdefault(kod, []).append(satir)
    if not eslesen:
        return ""
    # Kara liste + haber cokluguna gore oncelik; en fazla 8 sirket, 3 baslik.
    sirali = sorted(eslesen, key=lambda k: (k not in KARA_LISTE, -len(eslesen[k])))[:8]
    satirlar = []
    for kod in sirali:
        parca = f"- {kod} ({HISSE_ADLARI.get(kod, '')})"
        if kod in KARA_LISTE:
            parca += " — KARA LİSTE: sitede AL sinyali/olumlu değerlendirme üretilmez; "
            parca += KARA_LISTE[kod][0]
        basliklar_k = [b.split(']', 1)[-1].strip() for b in eslesen[kod][:3]]
        if basliklar_k:
            parca += " İlgili başlıklar: " + " | ".join(basliklar_k)
        satirlar.append(parca)
    return ("\n[ŞİRKET BAĞLAMI — KESİN BİLGİLER: şirket olaylarına yalnızca buradaki "
            "başlıklarla atıf yap; bu hisseler için kendi hafızandan bilgi ekleme]\n"
            + "\n".join(satirlar))


def news_agent(state: AgentState):
    logger.info("[Haber Ajani] Finans haberleri toplaniyor...")
    print("[Haber Ajani] Finans haberleri toplaniyor...", flush=True)
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    toplanan = []
    gorulen = set()  # ayni haberi birden cok kaynaktan tekrar eklemeyelim

    def _norm(t):
        return re.sub(r"[^a-z0-9çğıöşü]", "", t.lower())

    # Son 4 gunde yayinlanan basliklari tekrar yayinlamayalim: RSS'in ilk
    # maddeleri gunlerce ayni kaliyor ve arsivde ayni haber 10+ kez gorunuyordu.
    onceki = set()
    for _g in load_recent("news", gun=4):
        if _g.get("date") == bugun:
            continue
        for _satir in (_g.get("data") or []):
            _m = re.match(r"^\[[^\]]+\]\s*(.*)$", _satir)
            onceki.add(_norm(_m.group(1) if _m else _satir))

    for ad, url in HABER_KAYNAKLARI.items():
        logger.info("[Haber Ajani] Kaynak: %s", ad)
        print(f"[Haber Ajani] Kaynak: {ad}", flush=True)
        try:
            f = feedparser.parse(url)
            for e in f.entries[:4]:  # kaynak basina 4 (12 kaynak x 4 = ~48 ham baslik)
                baslik = e.title
                if any(k.lower() in baslik.lower() for k in FINANS_DISI_KELIMELER):
                    continue
                # Genel akis kaynaklari (Haberturk genel, Dunya genel vb.) spor/
                # magazin tasiyor: baslik finans sozluguyle eslesmiyorsa alma.
                if ad in GENEL_AKIS_KAYNAKLARI and not any(
                        k in baslik.lower() for k in FINANS_ANAHTARLARI):
                    continue
                anahtar = _norm(baslik)
                if not anahtar or anahtar in gorulen or anahtar in onceki:
                    continue  # mukerrer / bos baslik
                gorulen.add(anahtar)
                toplanan.append(f"[{ad}] {baslik}")
        except Exception:
            continue
        time.sleep(1)
    # Jev (System One) ilgililik kapisi: anahtar varsa basliklari makro/
    # BIST 30 etkisine gore ele; her hatada orijinal liste korunur.
    jev_sonuc = jev_haber_ele(toplanan)
    if jev_sonuc is not None:
        logger.info("[Haber Ajani] Jev kapisi: %d -> %d baslik (%d ilgisiz elendi)",
                    len(toplanan), len(jev_sonuc), len(toplanan) - len(jev_sonuc))
        toplanan = jev_sonuc
    if toplanan:
        save_daily("news", bugun, toplanan[:28])
    # Gecmis haberleri de ekle (hafiza)
    gecmis = load_recent("news", gun=7)
    gecmis_metin = ""
    if len(gecmis) > 1:
        gecmis_metin = "\n[SON 7 GUNUN HABERLERI]\n"
        for g in gecmis[1:]:
            gecmis_metin += f"-- {g['date']}: " + " | ".join(g['data'][:5]) + "\n"

    if not toplanan and not gecmis:
        return {"news_data": "Haber verisi alinamadi."}
    bugun_metin = "\n".join(toplanan[:28]) if toplanan else "(bugun haber alinamadi)"
    # Sirket baglam katmani (2026-10-06 RAG): basliklarda hisse kodu gecmese de
    # unvan/takma adla eslesen sirket olaylarini (SPK suclamasi, divalans,
    # endeks cikisi...) modele kesin bilgi olarak baglar. DSTKF/Tera vakasi:
    # haber vardi ama "Tera Finansal" ile DSTKF eslestirilmedigi icin rapor
    # baglami kuramamisti.
    tum_basliklar = list(toplanan)
    for g in (gecmis or []):
        tum_basliklar.extend(g.get("data", [])[:5])
    return {"news_data": bugun_metin + gecmis_metin + _sirket_baglam_metni(tum_basliklar)}


# ---------- TEKNIK AJAN (hisse fiyatlari toplu cekim) ----------
def technical_agent(state: AgentState):
    logger.info("[Teknik Ajan] BIST hisse fiyatlari toplu olarak cekiliyor (Is Yatirim)...")
    print("[Teknik Ajan] BIST hisse fiyatlari toplu olarak cekiliyor (Is Yatirim)...", flush=True)
    try:
        from isyatirimhisse import fetch_stock_data
    except Exception as e:
        return {"tech_data": f"Hisse verisi alinamadi: {e}"}

    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    simdi = datetime.now(tz)
    bugun = simdi.strftime("%Y-%m-%d")
    bitis = simdi.strftime("%d-%m-%Y")
    baslangic = (simdi - timedelta(days=40)).strftime("%d-%m-%Y")

    satirlar = []
    bugun_fiyatlar = {}

    try:
        # Tum hisselerin verisini tek seferde cekiyoruz
        df = fetch_stock_data(HISSELER, start_date=baslangic, end_date=bitis)
        if df is not None and not df.empty:
            df.columns = [str(c).upper() for c in df.columns]

            kod_kolonu = next((col for col in ["HGDG_HS_KODU", "STOCK_CODE", "SYMBOL", "HIZ"] if col in df.columns), None)
            kapanis_kolonu = next((col for col in ["HGDG_KAPANIS", "KAPANIS", "CLOSE"] if col in df.columns), None)

            if kod_kolonu and kapanis_kolonu:
                for hisse in HISSELER:
                    hisse_df = df[df[kod_kolonu] == hisse]
                    if hisse_df.empty:
                        continue

                    son = hisse_df.iloc[-1]
                    fiyat = son.get(kapanis_kolonu)
                    onceki = hisse_df.iloc[-6][kapanis_kolonu] if len(hisse_df) >= 6 else fiyat

                    if fiyat is not None and not pd.isna(fiyat):
                        fiyat_val = float(fiyat)
                        onceki_val = float(onceki) if onceki is not None and not pd.isna(onceki) else fiyat_val
                        degisim = ((fiyat_val - onceki_val) / onceki_val) * 100 if onceki_val > 0 else 0.0
                        satirlar.append(f"{hisse}: {fiyat_val:.2f} TL (5 gunluk %{degisim:+.2f})")
                        bugun_fiyatlar[hisse] = round(fiyat_val, 2)
    except Exception as ex:
        logger.exception("[Teknik Ajan Hatasi] Toplu veri cekilemedi: %s", ex)
        print(f"[Teknik Ajan Hatasi] Toplu veri cekilemedi: {ex}")

    if bugun_fiyatlar:
        save_daily("prices", bugun, bugun_fiyatlar)

    gecmis = load_recent("prices", gun=30)
    gecmis_metin = ""
    if len(gecmis) > 1:
        gecmis_metin = "\n[SON 30 GUNUN FIYAT GECMISI]\n"
        for g in gecmis[1:]:
            ozet = ", ".join(f"{h}={v}" for h, v in list(g['data'].items())[:5])
            gecmis_metin += f"-- {g['date']}: {ozet}\n"

    if not satirlar:
        return {"tech_data": "Hisse verisi alinamadi.", "tech_prices": {}}
    return {"tech_data": "\n".join(satirlar) + gecmis_metin, "tech_prices": bugun_fiyatlar}


# ---------- TEMEL AJAN (finansal tablolar) ----------
_BILANCO_KODLARI = {
    # Seri XI No:29 mali tablo kodlari -> kayit anahtarlari
    "1BL": "toplam_varlik",
    "1A": "donen_varlik",
    "1AK": "duran_varlik",
    "2A": "kisa_borc",
    "2B": "uzun_borc",
    "2AA": "fin_borc_kisa",
    "2BA": "fin_borc_uzun",
    "2N": "ozsermaye",
    "2OA": "odenmis_sermaye",
    "3L": "net_kar",
    "3C": "satis",
}


def _df_bilanco_satiri(df, bu_yil):
    """fetch_financials ciktisindan (tek sirket) en guncel dolu donemin
    bilanço/gelir ozetini cikarir. Finansal sirketlerin (banka/faktoring)
    sablonu farkli kod kullandigi icin isim tabanli yedek eslestirme de yapar:
    AKTİF TOPLAMI -> toplam_varlik, ÖZKAY* -> ozsermaye, NET DÖNEM KAR* -> net_kar.
    Donus: ({kalem: TL}, donem) ya da ({}, '')."""
    if df is None or df.empty:
        return {}, ""
    yil_kolonlari = [c for c in df.columns if str(c).startswith(str(bu_yil))]
    if not yil_kolonlari:
        return {}, ""
    kolon_degerler = {}
    for _, r in df.iterrows():
        kod = str(r.get("FINANCIAL_ITEM_CODE") or "")
        ad = str(r.get("FINANCIAL_ITEM_NAME_TR") or "").upper()
        hedef = _BILANCO_KODLARI.get(kod)
        for c in yil_kolonlari:
            try:
                v = r.get(c)
                if v is None:
                    continue
                v = float(v)
            except (TypeError, ValueError):
                continue
            if v == 0:
                continue
            hucre = kolon_degerler.setdefault(c, {})
            if hedef and hedef not in hucre:
                hucre[hedef] = v
            if "toplam_varlik" not in hucre and ("AKTİF TOPLAM" in ad or "TOPLAM VARLIK" in ad):
                hucre["toplam_varlik"] = v
            # Not: 'Özkaynak Yöntemiyle Değerlenen Yatırımlar' (1BD) satiri da
            # 'ÖZKAY' icerir; ozsermaye sanilmasin diye YÖNTEM haric tutulur.
            if "ozsermaye" not in hucre and "ÖZKAY" in ad and "YÖNTEM" not in ad:
                hucre["ozsermaye"] = v
            if "net_kar" not in hucre and "NET DÖNEM KAR" in ad:
                hucre["net_kar"] = v
    if not kolon_degerler:
        return {}, ""
    # veri olan EN GUNCEL donemi sec (gelecek donemler bos olur)
    son_kolon = max(kolon_degerler.keys(), key=lambda c: [int(x) for x in str(c).split("/")])
    kod_deger = kolon_degerler[son_kolon]
    if "toplam_varlik" not in kod_deger and "ozsermaye" not in kod_deger:
        return {}, ""
    # Ozkaynak dogrulamasi: saglayicinin satiri bazen yanlis kalemi getiriyor
    # (KCHOL 2026/6 icin 145,4 mlr; ozdeslik 1.292,0 mlr veriyor ve cok donemli
    # Is Yatirim verisi de 1.292,0 diyor). Ozdeslik varsa o deger kullanilir.
    try:
        _tv = kod_deger.get("toplam_varlik")
        _kb, _ub = kod_deger.get("kisa_borc"), kod_deger.get("uzun_borc")
        if _tv and _kb is not None and _ub is not None:
            _oz = float(_tv) - float(_kb) - float(_ub)
            if _oz > 0:
                _eski = kod_deger.get("ozsermaye")
                if _eski and abs(float(_eski) - _oz) / _oz > 0.10:
                    logger.warning("[Bilanco] ozkaynak saglayicidan %.4g, ozdeslikten %.4g; ozdeslik kullanildi.",
                                   float(_eski), _oz)
                kod_deger["ozsermaye"] = _oz
    except Exception:
        pass
    finansal_borc = kod_deger.pop("fin_borc_kisa", 0.0) + kod_deger.pop("fin_borc_uzun", 0.0)
    if finansal_borc:
        kod_deger["finansal_borc"] = finansal_borc
    return kod_deger, son_kolon


def _bilanco_cek_hisse(hisse, bu_yil):
    """Tek sirket icin mali tablo ceker. Grup 1 (genel sablon) bos donerse
    grup 2 (banka/faktoring sablonu) denenir. Donus: ({kalem: TL}, donem)."""
    from isyatirimhisse import fetch_financials
    for grup in ("1", "2"):
        try:
            df = fetch_financials(symbols=[hisse], start_year=bu_yil, end_year=bu_yil, financial_group=grup)
        except Exception:
            continue
        kay, donem = _df_bilanco_satiri(df, bu_yil)
        if kay:
            return kay, donem
    return {}, ""


def fundamental_agent(state: AgentState):
    logger.info("[Temel Ajan] Sirket finansal verileri cekiliyor...")
    print("[Temel Ajan] Sirket finansal verileri cekiliyor...", flush=True)
    try:
        from isyatirimhisse import fetch_financials
    except Exception as e:
        return {"fundamental_data": f"Finansal veri alinamadi: {e}"}

    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    ozetler = []
    bilanco_kayit = {}
    bu_yil = datetime.now(tz).year
    for sira, hisse in enumerate(HISSELER, 1):
        logger.info("[Temel Ajan] %d/%d: %s", sira, len(HISSELER), hisse)
        print(f"[Temel Ajan] {sira}/{len(HISSELER)}: {hisse}", flush=True)
        try:
            fin = fetch_financials(symbols=[hisse], start_year=bu_yil - 1, end_year=bu_yil, financial_group="1")
        except Exception:
            fin = None
        if fin is None or fin.empty:
            # Finansal sirketler (banka/faktoring) genel sablonda bos gelir;
            # banka sablonundan (grup 2) bilanço dene.
            kayit, donem = _bilanco_cek_hisse(hisse, bu_yil)
            if kayit:
                kayit["donem"] = donem
                bilanco_kayit[hisse] = kayit
            time.sleep(4)
            continue
        try:
            # Bilanço/gelir ozetini ayni cekimden ucretsiz cikar (hisse sayfasi karti)
            kayit, donem = _df_bilanco_satiri(fin, bu_yil)
            if kayit:
                kayit["donem"] = donem
                bilanco_kayit[hisse] = kayit
            # Hasilat ve net donem kari satirlarini bul
            satir = fin[fin["FINANCIAL_ITEM_CODE"].isin(["1A", "3A"])]
            yil_kolonlari = [c for c in fin.columns if str(c).startswith(str(bu_yil))]
            son_kolon = yil_kolonlari[-1] if yil_kolonlari else None
            if son_kolon is None:
                continue
            ozet = f"{hisse}:"
            for _, r in satir.iterrows():
                deger = r.get(son_kolon)
                if pd.notna(deger):
                    ozet += f" {r['FINANCIAL_ITEM_NAME_TR']}={float(deger)/1e9:.2f} mlyr TL;"
            ozetler.append(ozet)
        except Exception:
            pass
        time.sleep(4)

    if ozetler:
        save_daily("financials", bugun, ozetler)
    if bilanco_kayit:
        save_daily("bilanco", bugun, bilanco_kayit)
        logger.info("[Temel Ajan] %d sirket icin bilanco ozeti kaydedildi.", len(bilanco_kayit))

    if not ozetler:
        return {"fundamental_data": "Finansal veri alinamadi."}
    return {"fundamental_data": "\n".join(ozetler)}


# ---------- LLM CAGRISI ----------
def _looks_degenerate(metin: str) -> bool:
    # Tablo satiri tekrari: ayni (| ile baslayan) satirdan 3+ kez varsa dongudur
    satirlar = [s.strip() for s in metin.split("\n") if s.strip().startswith("|")]
    if satirlar:
        if Counter(satirlar).most_common(1)[0][1] >= 3:
            return True
    """Modelin tekrar dongusune girdigi yanitlari yakalamak icin basit sezgisel test.

    Kucuk modeller bazen yanitin sonunda ayni kisa parcayi (orn. "18.45, ") yuzlerce
    kez tekrar ederek token limitine kadar takilir; boyle raporlar elenmelidir.
    """
    if not metin or not metin.strip():
        return True
    kuyruk = metin[-4000:]
    # Ayni 3-40 karakterlik parcanin 15'ten fazla kez ART ARDA gelmesi
    if re.search(r"(.{3,40}?)\1{15,}", kuyruk, re.DOTALL):
        return True
    # Ayni uzun satirin 30'dan fazla kez gecmesi
    satirlar = [s.strip() for s in metin.splitlines() if len(s.strip()) >= 8]
    if satirlar:
        if Counter(satirlar).most_common(1)[0][1] > 30:
            return True
    return False


def _contains_prompt_leak(prompt: str, yanit: str) -> bool:
    """Yanitin icinde prompt'un uzun satirlarindan biri BIREBIR geciyorsa True.

    Kucuk modeller bazen verilen talimati ("Raporu kesinlikle profesyonel...")
    yanita kopyalar. Prompt'un 50+ karakterlik tum satirlari kontrol edilir:
    talimat satirlari bu uzunlukta; veri satirlarinin (haber basligi, fiyat
    satiri) raporda birebir tam haliyle tekrarlanasi pratikte imkansizdir.
    """
    if not yanit:
        return False
    talimatlar = [s.strip() for s in prompt.splitlines() if len(s.strip()) >= 50]
    # Tablo sablonlari muaf: modele "bu tabloyu olustur" dedigimiz satirlari
    # modelin geri yazmasi istenen davranistir, sizma degildir.
    talimatlar = [t for t in talimatlar if not t.startswith("|") and not set(t) <= set("|- ")]
    for t in talimatlar:
        if t in yanit:
            return True
        # Birebir eslesme tirnak/kesme ile bozulursa: talimatin ilk 60 karakterlik
        # on eki yanitin acilisinda geciyorsa yine sizma sayilir.
        if len(t) >= 60 and t[:60] in yanit[:500]:
            return True
    return False


def _dil_karismis(metin: str) -> bool:
    """Turkce beklenen yanitta Ingilizce ic-konusma veya CJK (Cince/Japonca)
    karismis mi diye bakar.

    Kucuk modeller bazen Turkce talimata ragmen Ingilizce dusunup Ingilizce
    yazar. Ingilizce fonksiyon kelimeleri baskin ve Turkce kelimeler cok azsa
    yanit bozuk sayilir (Ingilizce finans terimleri gecen normal Turkce raporlar
    esikyi gecmez).

    CJK denetimi (2026-10-01): ucretsiz saglayici Turkce paragrafin sonuna
    "...oldugunu意味します" gibi bir Japonca kuyruk ekleyip yayina girdi —
    Turkiye borsa raporunda CJK karakterin meşru yeri yoktur; 2 ve uzeri CJK
    karakter (ideograf + kana) yaniti bozuk sayar. Dil sayfalarindaki etiketler
    (orn. "简体中文") bu denetleyiciye girmez; yalnizca LLM yanit icerigi
    denetlenir.
    """
    if not metin:
        return False
    cjk = len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uf900-\ufaff]", metin))
    if cjk >= 2:
        return True
    ing = len(re.findall(r"\b(the|and|of|to|has|have|with|for|from|this|that|is|are)\b", metin, re.IGNORECASE))
    turkce = len(re.findall(r"\b(ve|ile|olarak|için|göre|daha|çok|ancak|piyasa|rapor|hisse)\b", metin, re.IGNORECASE))
    return ing >= 8 and ing > turkce * 2


def _cf_modelleri():
    """Cloudflare Workers AI model listesini resmi endpointten ceker.

    Dikkat: Cloudflare'in OpenAI-uyumlu katmaninda /ai/v1/models YOKTUR;
    dogru liste endpoint'i /ai/models/search'tur. Donen isimler (@cf/... on
    ekli) ayni zamanda cagrida kullanilan tam model kimlikleridir.
    """
    try:
        import urllib.request
        req = urllib.request.Request(
            f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/models/search?per_page=100&task=Text%20Generation",
            headers={"Authorization": f"Bearer {CF_API_KEY}"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.load(r)
        return [m["name"] for m in d.get("result", []) if m.get("name")]
    except Exception as e:
        logger.warning("[Uyari] Cloudflare model listesi alinamadi (%s), tercih sirasi kullanilacak: %s", "models/search", e)
        return []


def _cf_havuz():
    """Cloudflare model havuzu: env ile acik liste verilmisse onu kullan;
    yoksa /ai/models/search listesinden tercih sirasina gore sec."""
    if CF_MODELS:
        return CF_MODELS
    mevcut = _cf_modelleri()
    # Tercih SIRASINA gore diz: (models/search listesi gelisiguzel sirali gelir;
    # 70B modellerin 8B'lerin onune gecmesi icin tercih döngusu ile kur)
    secilen = []
    for t in CF_MODEL_TERCIH:
        secilen.extend(m for m in mevcut if t in m)
    secilen = list(dict.fromkeys(secilen))
    if secilen:
        logger.info("Cloudflare icin mevcut modellerden secilenler: %s", secilen)
        return secilen
    return CF_MODEL_TERCIH


def _havuz_modelleri(saglayici, env_listesi, tercih, etiket, suzgec=None):
    """Saglayicinin kullanilabilir modellerini belirler.

    env_listesi doluysa (ALT_MODELS / CF_MODELS / OR_MODELS ile acik
    verilmisse) oldugu kullanilir; bos ise saglayicinin /models listesi
    sorgulanir ve tercih sirasindaki ilk mevcut modeller secilir — boylece
    saglayici bir modeli emekli ettiginde isim degisikligini elle yapmak
    gerekmez. Liste de alinamazsa tercih sirasi dogrudan denenir.
    suzgec: model kimligine uygulanacak ek filtre (orn. OpenRouter'da yalnizca
    ":free" ekli modeller).
    """
    if env_listesi:
        return env_listesi
    try:
        mevcut = [m.id for m in saglayici.models.list()]
        if suzgec:
            mevcut = [m for m in mevcut if suzgec(m)]
        secilen = []
        for t in tercih:
            secilen.extend(m for m in mevcut if t in m)
        # Sirayi koruyarak tekillestir ve TAM kimlikleri dondur — Groq gibi
        # saglayicilarda gercek kimlik "openai/gpt-oss-120b" tarzinda on ekli
        # olabilir; tercih alt dizesini gondermek 404 model_not_found verir.
        secilen = list(dict.fromkeys(secilen))
        if secilen:
            logger.info("%s icin mevcut modellerden secilenler: %s", etiket, secilen)
            return secilen
        logger.warning("%s /models listesi bos veya tercihlerle eslesmedi; tercih sirasi dogrudan denenecek.", etiket)
    except Exception as e:
        logger.warning("[Uyari] %s model listesi alinamadi, tercih sirasiyla denenecek: %s", etiket, e)
    return tercih


# ---------- IZLEME: LLM GECIKME METRIKLERI ----------
# Her LLM cagrisinin suresi data/metrics/ altina yazilir (web/durum sayfasi ve
# /api/metrics bu dosyalari okur). Tum adimlar try/except korumalidir; izleme
# rapor uretimini ASLA bozamaz.
METRIK_KAYIT = []


def _metrik_kaydet(islev, sure, ok, model="-", token_in=0, token_out=0):
    try:
        METRIK_KAYIT.append({
            "islev": islev,
            "model": model,
            "sure_sn": round(float(sure), 3),
            "ok": bool(ok),
            "token_giris": int(token_in or 0),
            "token_cikis": int(token_out or 0),
            "saat": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds"),
        })
    except Exception:
        pass


def metrik_dosyasi_yaz(etiket="bot"):
    """Toplanan gecikme metriklerini data/metrics/llm-<tarih>.json (gecmis) ve
    data/metrics/latest.json (ozet, izleme sayfasinin okudugu) dosyalarina yazar."""
    try:
        if not METRIK_KAYIT:
            return
        os.makedirs(os.path.join("data", "metrics"), exist_ok=True)
        tarih = datetime.now().strftime("%Y-%m-%d")
        sureler = sorted(k["sure_sn"] for k in METRIK_KAYIT)
        p95 = sureler[int(0.95 * (len(sureler) - 1))] if sureler else 0
        ozet = {
            "adet": len(sureler),
            "ortalama_sn": round(sum(sureler) / len(sureler), 3),
            "p95_sn": p95,
            "maks_sn": round(sureler[-1], 3),
            "basari_orani": round(sum(1 for k in METRIK_KAYIT if k["ok"]) / len(sureler), 3),
            "son_guncelleme": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds"),
        }
        gunluk_yol = os.path.join("data", "metrics", f"llm-{tarih}.json")
        gecmis = []
        if os.path.exists(gunluk_yol):
            try:
                with open(gunluk_yol, encoding="utf-8") as fh:
                    gecmis = json.load(fh).get("cagrilar", [])
            except Exception:
                gecmis = []
        with open(gunluk_yol, "w", encoding="utf-8") as fh:
            json.dump({"tarih": tarih, "etiket": etiket,
                       "cagrilar": gecmis + METRIK_KAYIT, "ozet": ozet},
                      fh, ensure_ascii=False, indent=1)
        latest_yol = os.path.join("data", "metrics", "latest.json")
        latest = {}
        if os.path.exists(latest_yol):
            try:
                with open(latest_yol, encoding="utf-8") as fh:
                    latest = json.load(fh)
            except Exception:
                latest = {}
        latest["llm"] = ozet
        DOGRULAMA_IST["son_guncelleme"] = ozet["son_guncelleme"]
        latest["dogrulama"] = dict(DOGRULAMA_IST)
        latest["guncelleme"] = ozet["son_guncelleme"]
        with open(latest_yol, "w", encoding="utf-8") as fh:
            json.dump(latest, fh, ensure_ascii=False, indent=1)
        logger.info("[Metrik] %d LLM cagrisi olculdu: ort %.1fs, p95 %.1fs (%s)",
                    ozet["adet"], ozet["ortalama_sn"], ozet["p95_sn"], gunluk_yol)
    except Exception:
        logger.exception("[Metrik] LLM metrik dosyalari yazilamadi; uretim etkilenmez.")


def llm_call(prompt, max_deneme=6, fallback_on_fail=True, sirasi=None, dogrulama=None):
    """_llm_call_ic icin gecikme+token olcumlu ince sarmalayici."""
    t0 = time.time()
    _LLM_TOKEN_SAYAC["in"] = _LLM_TOKEN_SAYAC["out"] = 0
    sonuc = _llm_call_ic(prompt, max_deneme=max_deneme, fallback_on_fail=fallback_on_fail, sirasi=sirasi, dogrulama=dogrulama)
    _metrik_kaydet("llm_call", time.time() - t0, bool(sonuc),
                   token_in=_LLM_TOKEN_SAYAC["in"], token_out=_LLM_TOKEN_SAYAC["out"])
    return sonuc


_LLM_TOKEN_SAYAC = {"in": 0, "out": 0}
# Kosu-basi Z.ai API cagri sayaci (2026-11-11): basarili + basarisiz her
# create() burada sayilir; ders rozeti "kac cagrada yazildi" bilgisini
# ZAI basarisiz olsa bile dogru verebilsin diye.
_ZAI_KOSU_CAGRI = {"n": 0}
# Kullanim defteri (2026-10-08): basarili cagrinin saglayici/model/deneme/
# token bilgisi; kullanim_defteri.kaydet() rapor yazilirken bunu okur.
_LLM_SON_BASARI = {}
# Son rapor_son_islem cagrisinin editor ozeti (2026-11-11): ders sayfasinin
# "editor denetimi" rozeti buradan okur; rapor akisinin geri kalanina etkisi yok.
_EDITOR_SON_OZET = {}
# Bolum-bazli raporlarda yazar dagilimi (bolum basina +1; kaydet okur)
_LLM_YAZARLAR = {}
# Kosu toplami: kabul EDILMeyen denemelerin token'i dahil GERCEK harcama
# (kaydet bunu okur; SON_BASARI yalnizca kabul edilen cagriyi tutar)
_LLM_KOSU_TOKEN = {"in": 0, "out": 0}


def _zai_call(prompt):
    """_zai_call_ic icin gecikme olcumlu ince sarmalayici (imza ayni kalir)."""
    t0 = time.time()
    sonuc = _zai_call_ic(prompt)
    _metrik_kaydet("zai_call", time.time() - t0, sonuc is not None, model="glm")
    return sonuc


# ---------- Saglayici devre kesici (2026-09-30) ----------
# Gunun birinde bir saglayici toplu olarak cokerse (orn. AMD endpoint'i
# 2026-09-29/30'da gun boyu timeout'ta kaldı), her llm_call yeniden onunla
# baslayip deneme basina ~4 dk yakmak yerine: art arda esik kadar hata alan
# saglayici BU SUREC icinde rotasyonlardan atlanir. Saglayici bazlidir;
# model bazli degil (bir saglayicinin tum modelleri ayni altyapiyi paylasir).
_SAGLAYICI_ARIZA = {}
_SAGLAYICI_ARIZA_ESIGI = 3


def _saglayici_hata(etiket):
    _SAGLAYICI_ARIZA[etiket] = _SAGLAYICI_ARIZA.get(etiket, 0) + 1


def _saglayici_temizle(etiket):
    _SAGLAYICI_ARIZA.pop(etiket, None)


def _saglayici_atlanmali(etiket):
    return _SAGLAYICI_ARIZA.get(etiket, 0) >= _SAGLAYICI_ARIZA_ESIGI


def _llm_call_ic(prompt, max_deneme=6, fallback_on_fail=True, sirasi=None, dogrulama=None):
    """Daha saglam LLM cagrisi:
    - cok saglayicili: AMD modelleri + (tanimliysa) yedek saglayici modelleri
      sirayla denenir; bir saglayici tukendiginde digerine otomatik gecilir
    - exponential backoff + jitter
    - concurrency/rate-limit durumunda siradaki modele gecis
    - uretilen yanit tekrar dongusu ve prompt sizmasi acisindan dogrulanir; bozuksa
      diger modele gecilir
    - dogrulama callable'i verildiyse yanit yapisal olarak tam olmali ya da
      finish_reason 'length' olmamali; degilse siradaki modele gecilir
      (2026-09-28: token limitinde kesik yarim derin analiz yayinlandi)
    - tum denemeler basarisizsa opsiyonel kismi fallback string doner (raise yerine)

    APIConnectionError (GitHub Actions runner'i ile Cin'de barindirilan .com.cn
    endpoint'i arasinda ara sira yasanan gecici baglanti/routing sorunlari) ve
    APITimeoutError icin daha fazla deneme ve daha uzun bekleme suresi kullaniliyor,
    cunku bunlar genelde birkac dakika icinde kendiliginden duzelen gecici sorunlar.

    max_tokens ust siniri yuksek tutuluyor cunku bu endpoint icin gercek maliyet
    uretilen token sayisina gore hesaplaniyor, ust siniri yuksek tutmanin ek bir
    bedeli yok - sadece yaniti erken kesilmekten koruyor. Gerekirse AMD_MAX_TOKENS
    ortam degiskeni ile daraltilabilir.
    """
    import openai
    import random

    _cagri_t0 = time.time()  # kullanim defteri: sure olcumu (2026-10-08)

    # 16000: havuzdaki dusunen modeller (GLM/MiMo ailesi) reasoning tokenlarini
    # da ayni butceden harcamakta; 8000'de uzun rapor + dusunme kesilebiliyor
    # (ust sinir — gercek maliyet uretilen token kadardir, ek bedeli yok).
    max_tokens = int(os.environ.get("AMD_MAX_TOKENS", "24000"))

    # Deneme sirasi: MISTRAL (ucretli abonelik, stabil; 2026-11-12 kullanici
    # karari) -> DISCOVERY -> AMD (ucretsiz ana) -> ZAI -> NVIDIA ->
    # OpenRouter -> Gerisi. sirasi ile oncelik degistirilebilir.
    sirasi = sirasi or ("MISTRAL", "DISC", "AMD", "ZAI", "NVID", "OR", "OPENCODE", "OLLAMA", "GEMINI", "YEDEK")
    havuzlar = {
        "AMD": (client, AMD_MODEL_LIST or [AMD_MODEL]),
        "ZAI": (zai_client, ZAI_MODEL_TERCIH),
        "DISC": (disc_client, DISC_MODEL_TERCIH),
        "NVID": (nvid_client, _havuz_modelleri(nvid_client, NVID_MODELS, NVID_MODEL_TERCIH, "NVIDIA") if nvid_client else NVID_MODELS),
        "NVID2": (nvid2_client, _havuz_modelleri(nvid2_client, NVID_MODELS, NVID_MODEL_TERCIH, "NVIDIA2") if nvid2_client else NVID_MODELS),
        "YEDEK": (alt_client, _havuz_modelleri(alt_client, ALT_MODELS, GROQ_MODEL_TERCIH, "Groq") if alt_client else ALT_MODELS),
        "OR": (or_client, _havuz_modelleri(or_client, OR_MODELS, OR_MODEL_TERCIH, "OpenRouter",
                                           suzgec=lambda m: m.endswith(":free") and "small" not in m) if or_client else OR_MODELS),
        "MISTRAL": (mistral_client, MISTRAL_MODEL_TERCIH),
        "OPENCODE": (opencode_client, OPENCODE_MODELS),
        "OLLAMA": (ollama_client, OLLAMA_MODELS),
        "GEMINI": (gemini_client, GEMINI_MODELS),
    }
    istekler = []
    kuyruklar = []
    for etiket in sirasi:
        if etiket not in havuzlar:
            # Kalinti/eski etiket (orn. havuzdan cikarilmis saglayici) tum
            # gunluk raporu KeyError ile cokermesin; etiket sessizce atlanir.
            logger.warning("Bilinmeyen LLM saglayici etiketi atlandi: %s", etiket)
            continue
        saglayici, modeller = havuzlar[etiket]
        if saglayici is not None and modeller:
            kuyruklar.append([saglayici, list(modeller), etiket])

    # Saglayicilar araya serpistirilir (round-robin): deneme sirasi AMD, NVID,
    # OR, YEDEK, AMD, NVID, ... seklinde ilerler. Aksi halde ilk saglayicinin
    # tum modelleri deneme butcesini yiyip Groq/OpenRouter hic denenmeden
    # max_deneme tukenir (2026-09-25 kosusunda tam olarak bu oldu: 6 denemenin
    # 6'si da AMD+NVID timeout'una gitti, yanit veren Groq hic denenmedi).
    while kuyruklar:
        kalan = []
        for kuyruk in kuyruklar:
            saglayici, modeller, etiket = kuyruk
            istekler.append((saglayici, modeller.pop(0), etiket))
            if modeller:
                kalan.append(kuyruk)
        kuyruklar = kalan

    # Groq ucretsiz katmani istek basina TPM 8000 kisti; rapor promptlari
    # 13-18 bin token oldugundan 413 aliniyor ve bekleme-tekralari butce
    # yakiyordu (2026-10-02 logu: 18457 token -> 3x30-60 sn bekleme). Buyuk
    # promptlarda Groq en bastan cikarilir; tek saglayici kaldiysa kalir.
    tahmin_token = len(prompt) // 3  # TR/EN karisik metin icin kaba tahmin
    if tahmin_token > 7000 and len(kuyruklar) > 1:
        kalanlar = [k for k in kuyruklar if k[2] != "YEDEK"]
        if kalanlar:
            logger.info("Prompt ~%d token (Groq ucretsiz TPM 8000 sinirini asar); "
                        "YEDEK/Groq bu cagrida atlandi.", tahmin_token)
            kuyruklar = kalanlar
            istekler = []
            kuyruklar2 = list(kuyruklar)
            while kuyruklar2:
                kalan2 = []
                for kuyruk in kuyruklar2:
                    saglayici, modeller, etiket = kuyruk
                    istekler.append((saglayici, modeller.pop(0), etiket))
                    if modeller:
                        kalan2.append(kuyruk)
                kuyruklar2 = kalan2

    if not istekler:
        logger.error("Kullanilabilir LLM saglayicisi yok (AMD_API_KEY / ALT_API_KEY tanimli degil).")
        if fallback_on_fail:
            return "(LLM hizmetine ulaşılamadı — rapor şu an kısmi olarak oluşturuldu veya oluşturulamadı. Daha sonra tekrar deneyin.)"
        raise RuntimeError("Kullanilabilir LLM saglayicisi yok.")

    for deneme in range(1, max_deneme + 1):
        # Devre kesici: bu surecte arizali isaretlenen saglayicilari atla;
        # hepsi arizaliysa (olasilik disi) tam liste kullanilir.
        adaylar = [i for i in istekler if not _saglayici_atlanmali(i[2])] or istekler
        saglayici, model, etiket = adaylar[(deneme - 1) % len(adaylar)]
        try:
            logger.info("LLM cagrisi: %s model=%s deneme=%d/%d", etiket, model, deneme, max_deneme)

            # Z.ai glm-5.3-flash varsayilan olarak dusunur; bilincli olarak
            # sinirlamiyoruz (kullanici tercihi: kalite once, "profesör modu").
            # NOT: thinking "disabled" gondermek 400/1210 verir; coding ucu
            # parametresiz cagriyi dusunerek yanitlar.
            # intern-ai discovery'de ise tersi: deepseek ailesi "disabled"i kabul
            # eder ve sureyi 30-90 sn'den 3-20 sn'ye indirir (15.10 ceviri kaniti).
            _ek_govde = {"extra_body": {"thinking": {"type": "disabled"}}} \
                if (etiket == "DISC" and DISC_DUSUNME_KAPALI) else \
                ({"extra_body": {"prompt_cache_key": "borsa-raporlari-uretim"}}
                 if etiket == "MISTRAL" else {})
            # Mistral prompt_cache_key (2026-11-12): cache isabet sansini artirir,
            # garanti etmez; ozel anahtar gonderilmese de ayni onekiyle gelen
            # istekler otomatik cache'lenebilir (docs: prompt-caching).
            resp = saglayici.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=max_tokens,
                **_ek_govde,
            )
            # OpenRouter aralikla 200 + bos choices dondurebiliyor (2026-09-30:
            # 3 dk bekleyip TypeError ile yanitin cöpe gitmesine yol acmisti).
            _kullanim = getattr(resp, "usage", None)
            if _kullanim:
                _p = getattr(_kullanim, "prompt_tokens", 0) or 0
                _q = getattr(_kullanim, "completion_tokens", 0) or 0
                _LLM_TOKEN_SAYAC["in"] += _p
                _LLM_TOKEN_SAYAC["out"] += _q
                _LLM_KOSU_TOKEN["in"] += _p
                _LLM_KOSU_TOKEN["out"] += _q
            if not getattr(resp, "choices", None):
                logger.warning("%s/%s 200 dondu ama choices bos; siradaki model denenecek.", etiket, model)
                print(f"[Uyari] {etiket}/{model} 200 dondu ama choices bos; siradaki model deneniyor ({deneme}/{max_deneme})...", flush=True)
                _saglayici_hata(etiket)
                time.sleep(2)
                continue
            secim = resp.choices[0]
            icerik = secim.message.content or ""

            if _looks_degenerate(icerik) or _contains_prompt_leak(prompt, icerik) or _dil_karismis(icerik):
                sebep = "tekrar dongusu" if _looks_degenerate(icerik) else ("prompt sizmasi" if _contains_prompt_leak(prompt, icerik) else "Ingilizce karisma")
                logger.warning("%s/%s bozuk yanit uretti (%s); siradaki model denenecek.", etiket, model, sebep)
                print(f"[Uyari] {etiket}/{model} bozuk yanit uretti ({sebep}), siradaki model deneniyor ({deneme}/{max_deneme})...", flush=True)
                _saglayici_hata(etiket)
                time.sleep(2)
                continue

            if dogrulama is not None:
                kesildi = getattr(secim, "finish_reason", None) == "length"
                if kesildi or not dogrulama(icerik):
                    sebep = "token limitinde kesildi" if kesildi else "tamamlik denetimini gecemedi"
                    logger.warning("%s/%s yaniti %s; siradaki model denenecek.", etiket, model, sebep)
                    print(f"[Uyari] {etiket}/{model} yaniti {sebep}, siradaki model deneniyor ({deneme}/{max_deneme})...", flush=True)
                    _saglayici_hata(etiket)
                    time.sleep(2)
                    continue
            elif getattr(secim, "finish_reason", None) == "length":
                # Kesik yanit KABUL EDILMEZ: 5 Ekim 2026'da gunluk raporun
                # 7. bolumu (Model Portfoyu) token limitine takilip tablo
                # ortasinda kesildi ve yarim haliyle yayina gitti. Son
                # denemeyse kesik yanit tek secenek oldugu icin kabul edilir.
                if deneme < max_deneme:
                    logger.warning("%s/%s yaniti token limitinde kesildi; siradaki model denenecek.", etiket, model)
                    print(f"[Uyari] {etiket}/{model} yaniti token limitinde kesildi, siradaki model deneniyor ({deneme}/{max_deneme})...", flush=True)
                    _saglayici_hata(etiket)
                    time.sleep(2)
                    continue
                logger.warning("Son denemede de yanit token limitinde kesildi; kesik yanit kabul ediliyor.")
            # Kullanim defteri: basarili cagrinin kimligi (2026-10-08)
            _yazar = f"{etiket}/{model}"
            _LLM_YAZARLAR[_yazar] = _LLM_YAZARLAR.get(_yazar, 0) + 1
            _LLM_SON_BASARI.update({
                "saglayici": etiket, "model": model, "deneme": deneme,
                "prompt_tokens": getattr(_kullanim, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(_kullanim, "completion_tokens", 0) or 0,
                "sure_sn": round(time.time() - _cagri_t0, 1),
            })
            _saglayici_temizle(etiket)
            return icerik

        except openai.RateLimitError as e:
            bekle = min(10 * deneme, 30)  # 10sn, 20sn, 30sn
            print(f"[Uyari] API hiz siniri ({etiket}/{model}, {type(e).__name__}: {e}). {bekle} sn bekleniyor, tekrar deneniyor ({deneme}/{max_deneme})...", flush=True)
            _saglayici_hata(etiket)
            time.sleep(bekle)
        except (openai.APIConnectionError, openai.APITimeoutError) as e:
            bekle = min(20 * deneme, 90)  # 20, 40, 60, 80, 90, 90 sn
            sebep = getattr(e, "__cause__", None) or e
            print(f"[Uyari] Baglanti/zaman asimi sorunu ({etiket}/{model}, {type(e).__name__}: {sebep!r}). {bekle} sn bekleniyor, tekrar deneniyor ({deneme}/{max_deneme})...", flush=True)
            _saglayici_hata(etiket)
            time.sleep(bekle)
        except Exception as e:
            emsg = str(e).lower()
            _saglayici_hata(etiket)

            # Istek boyutu model/plan limitini asti (413): bekleyerek
            # duzelmeyecegi icin hemen siradaki modele gec. Not: Groq 413'u
            # "rate_limit_exceeded" adiyla dondurdugunden rate dalindan ONCE
            # yakalanmali (2026-10-02: 18457 tokenlik prompt 3x bekleme yaptirdi).
            if "413" in emsg or "payload too large" in emsg:
                print(f"[Uyari] {etiket}/{model} istek boyutu plan limitini asti (413), siradaki model deneniyor ({deneme}/{max_deneme})...", flush=True)
                time.sleep(2)
                continue

            # Concurrency/model-busy tespiti -> yedek saglayici/modellere hizli gec
            if "concurrency" in emsg or "concurrent" in emsg:
                wait = min(10 * deneme, 60)
                logger.info("Model mesgul gorunuyor, %s sn beklenip siradaki saglayici/model denenecek", wait)
                time.sleep(wait + random.uniform(0, 3))
                continue

            # Baglanti/zaman asimi benzeri durumlar
            if "timeout" in emsg or "read timed out" in emsg or "disconnected" in emsg:
                wait = min(15 * deneme, 120)
                logger.warning("Baglanti/zaman asimi sorununa rastlandi: %s. %s sn bekleniyor, deneme %d/%d", e, wait, deneme, max_deneme)
                time.sleep(wait + random.uniform(0, 5))
                continue

            # Rate limit ya da diger server hatalari
            if "rate" in emsg or "429" in emsg or "rate_limit" in emsg:
                wait = min(10 * deneme, 60)
                logger.warning("Rate limit veya 429 alindi: %s. %s sn bekleniyor, deneme %d/%d", e, wait, deneme, max_deneme)
                time.sleep(wait + random.uniform(0, 3))
                continue

            # Kalici model/erisim reddi (403/404): bu model saglayicida bizim
            # icin kapali (orn. 2026-10-02: OR "inkling:free" yalnizca agentic
            # harness'lara acildi). Bekleyerek duzelmeyecegi icin kisa bekleyip
            # siradaki modele gec; deneme butcesini yakmasin.
            if "403" in emsg or "404" in emsg or "not found" in emsg or "only available" in emsg:
                logger.warning("%s/%s kalici red (403/404); kisa bekleyip siradaki modele geciliyor: %.120s",
                               etiket, model, str(e).replace("\n", " "))
                time.sleep(2)
                continue

            # Bilinmeyen hata, kaydet ve kisa bekle
            logger.exception("Beklenmeyen hata LLM cagrisinda: %s", e)
            time.sleep(min(10 * deneme, 60))

    # Tum denemeler bitti
    logger.error("LLM cagrisi maksimum deneme sayisinda tamamlanamadi.")
    if fallback_on_fail:
        return "(LLM hizmetine ulaşılamadı — rapor şu an kısmi olarak oluşturuldu veya oluşturulamadı. Daha sonra tekrar deneyin.)"
    raise RuntimeError("API cagrisi maksimum deneme sayisinda da tamamlanamadi.")


# ---------- BAS ANALIST (CIO) ----------
# ---------- Z.AI CAGIRICI (gunluk rapor icin buyuk GLM modeli) ----------
def _zai_call_ic(prompt):
    """Kullanicinin ZAI_API_KEY secret'iyla GLM'i cagirir; kaliteli/uzun
    gunluk rapor bu saglayicidan yazilir. Anahtar yoksa veya iki model de
    basarisiz olursa None doner (cagiran taraf mevcut llm_call zincirine duser).
    Cikti degenerasyon ve prompt sizmasi acisindan da dogrulanir."""
    anahtar = os.environ.get("ZAI_API_KEY", "")
    if not anahtar:
        return None
    client = OpenAI(api_key=anahtar, base_url="https://api.z.ai/api/coding/paas/v4/",
                    timeout=max(300.0, _LLM_TIMEOUT), max_retries=1)
    modeller = ([os.environ["ZAI_MODEL"]] if os.environ.get("ZAI_MODEL") else []) + ZAI_MODEL_TERCIH
    modeller = list(dict.fromkeys(modeller))  # tekrarlari at
    son_hata = None
    for mdl in modeller:
        for deneme in range(2):  # 429/asiri yuk icin ayni modeli bekleyip tekrar dene
            try:
                logger.info("[Z.ai] rapor cagrisi: %s (deneme %d)", mdl, deneme + 1)
                resp = client.chat.completions.create(
                    model=mdl,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.4,
                    max_tokens=8000,
                )
                _ZAI_KOSU_CAGRI["n"] += 1
                # Harcama defteri yanit geldigi anda tutulur: bos/degenerate
                # yanitlarda da usage geldi ise GERCEK harcama kaybolmasin
                # (once degenerate kontrolune kalmisti; 2026-11-11 ders rozeti).
                _k = getattr(resp, "usage", None)
                if _k:
                    _LLM_KOSU_TOKEN["in"] += getattr(_k, "prompt_tokens", 0) or 0
                    _LLM_KOSU_TOKEN["out"] += getattr(_k, "completion_tokens", 0) or 0
                icerik = resp.choices[0].message.content or ""
                if not icerik.strip():
                    son_hata = "bos yanit"
                    continue
                if _looks_degenerate(icerik) or _contains_prompt_leak(prompt, icerik) or _dil_karismis(icerik):
                    son_hata = "bozuk yanit (dongu/sizma/dil)"
                    logger.warning("[Z.ai] %s bozuk yanit uretti; siradaki deneniyor.", mdl)
                    break
                logger.info("[Z.ai] rapor alindi (%s): %d karakter", mdl, len(icerik))
                _LLM_SON_BASARI.update({
                    "saglayici": "ZAI", "model": mdl, "deneme": deneme + 1,
                    "prompt_tokens": getattr(_k, "prompt_tokens", 0) or 0,
                    "completion_tokens": getattr(_k, "completion_tokens", 0) or 0})
                return _tekrar_satirlarini_temizle(icerik)
            except Exception as e:
                son_hata = str(e)[:200]
                logger.warning("[Z.ai] %s basarisiz: %s", mdl, son_hata)
                if "429" in son_hata or "1305" in son_hata or "overloaded" in son_hata.lower():
                    time.sleep(30)
                    continue
                time.sleep(2)
                break
    logger.warning("[Z.ai] anahtarli cagri basarisiz (%s); yedek zincire dusuluyor.", son_hata)
    return None


# ---------- RAPOR SON ISLEMCISI ----------
# LLM cikisinda tekrar tekrar gorulen sorunlari otomatik duzeltir:
#   1. Rapor basina eklenen "Tarih:/Yayinci:/Konu:" kimlik satirlari (site
#      sablonu tarihi zaten gosteriyor; LLM'nin uydurdugu tarih yanlis olabiliyor).
#   2. Koseli parantezli yer tutucular: [Hedge-Fund Yonetimi], [PORTFOY OZETI]...
#   3. Numarali BUYUK HARF bolum basliklarinin markdown ## basligina cevrilmesi
#      (gunluk rapor sayfalarinda h2 yapisi boyle olusur).
#   4. ASCII'ye dusmus Turkce kelimeler (Ozeti -> Ozeti degil, Özeti) ve
#      sik yazim hatalari (sinyiller -> sinyaller).
# Sozlugu editor.py tasiyor (tek kaynak); burada alias kalir.
_TR_DUZELTME = editor.YAZIM


def _turkce_karakter_duzelt(metin: str) -> str:
    for yanlis, dogru in _TR_DUZELTME.items():
        if yanlis == dogru:
            continue
        metin = re.sub(r"\b" + re.escape(yanlis) + r"\b", dogru, metin)
    return metin


def _tarih_gun_duzelt(metin: str) -> str:
    """Metindeki '7 Eylül 2026 Pazar' gibi TARIH + GUN ADI eslesmelerini denetler;
    gun adi gercek takvimle uyusmuyorsa dogrusuyla degistirir. LLM'ler tarih-gun
    eslemesinde sik hata yapar (orn. 7 Eylül 2026'yı Pazar sanmak); bu fonksiyon
    yayindan once ve gecmis sayfalarin temizliginde guvenle calistirilir."""
    aylar = {a: i for i, a in enumerate(_AYLAR, start=1)}

    def _duzelt(m):
        gun, ay_adi, yil, gun_adi = int(m.group(1)), m.group(2), int(m.group(3)), m.group(4)
        try:
            dogru = _GUN_ADLARI[datetime(yil, aylar[ay_adi], gun).weekday()]
        except ValueError:
            return m.group(0)  # gecersiz tarih (31 Subat vb.) -> dokunma
        if gun_adi == dogru:
            return m.group(0)
        bas = m.group(0)[:m.start(4) - m.start(0)]
        son = m.group(0)[m.end(4) - m.start(0):]
        return bas + dogru + son

    return re.sub(
        r"\b(\d{1,2})\s+(Ocak|Şubat|Mart|Nisan|Mayıs|Haziran|Temmuz|Ağustos|Eylül|Ekim|Kasım|Aralık)"
        r"\s+(\d{4})\s*,?\s*(Pazartesi|Salı|Çarşamba|Perşembe|Cuma|Cumartesi|Pazar)\b",
        _duzelt,
        metin,
    )


def _tekrar_satirlarini_temizle(metin: str) -> str:
    """LLM'in tablo/liste satirlarini aynen tekrar etme (dongu) egilimine karsi:
    birebir ayni satirlar tek örnege dusurulur. GLM birgun '6. Gunun Onerilen
    Hisseleri' tablosunda ayni satiri 25 kez yazarak 128 satir uretebildi;
    _looks_degenerate tablo-sablonu muafiyeti nedeniyle bunu yakalayamadi.
    Bu fonksiyon yayin oncesi son guvendir."""
    gorulen = set()
    temiz = []
    for satir in metin.split("\n"):
        anahtar = satir.strip()
        # 2026-11-04 (architect bulgusu): baslik satirlari esiksiz dedupe —
        # "## 7. Önerilen Model Portföy" (28 karakter) 30 eşiğini aşamadığından
        # h2 çift başlık yayına gidebiliyordu. Kısa düz satırlar için eşik
        # korunur: aynı kısa satır bazen meşru tekrardır (pano öğeleri vb.).
        esiksiz = anahtar.startswith("#")
        if (esiksiz or len(anahtar) > 30) and anahtar in gorulen:
            continue  # birebir ayni satir: atla
        gorulen.add(anahtar)
        temiz.append(satir)
    sonuc = "\n".join(temiz)
    if len(sonuc) < len(metin) - 40:
        logger.info("[Temizlik] tekrar eden %d karakter satir dusuruldu", len(metin) - len(sonuc))
    return sonuc


def rapor_son_islem(metin: str) -> str:
    """Yayina girmeden once LLM raporunu temizler (bkz. yukaridaki liste)."""
    if not metin:
        return metin
    # (0) Editor katmani — zincirin BASI: imla + muğlaklik duzeltmesi burada
    # yapilir; boylece asagidaki yapisal temizlik ve sayi/isim dogrulama
    # zinciri daha steril metne calisir (editor sayilara dokunmaz).
    try:
        metin, _editor_ozet = editor.uygula(metin)
        _EDITOR_SON_OZET.clear()
        _EDITOR_SON_OZET.update(_editor_ozet)
        if any(_editor_ozet.values()):
            logger.warning("[Editor] imla=%(imla)d yumusatma=%(yumusatma)d uyari=%(uyari)d", _editor_ozet)
    except Exception:
        logger.exception("[Editor] editor katmani hata verdi; metin dokunulmadan geciyor.")
    satirlar = metin.split("\n")
    temiz = []
    for i, satir in enumerate(satirlar):
        s = satir.strip()
        ust = "\n".join(x.strip() for x in satirlar[max(0, i - 2):i])
        # Kimlik satirlari: raporun ilk ~6 satirindaki Tarih/Yayinci/Konu/rapor-adi
        if re.match(r"^(Tarih|Yayıncı|Yayınlayan|Konu|Hazırlayan|Analist)\s*[:：]", s):
            if "YÖNETİCİ" not in ust and "1." not in ust.split("\n")[-1:]:
                temiz.append(None)
                continue
        if re.match(r"^BIST\s*30\s+((HAFTALIK|GÜNLÜK)\s+)?(YATIRIM|STRATEJİ|RAPOR)", s, re.IGNORECASE) and len(s) < 70:
            if not any("##" in t for t in temiz if t):
                temiz.append(None)
                continue
        # Kurum/kisi unvani taklidi iceren bagimsiz satirlar (kişi veya kurum kimligi)
        # Guvenlik: satir noktalama icermeyen kisa bir baslik gorunumunde OLMALI ve
        # bilinen unvan kalibiyla BITMELI (prose cumleler asla silinmez).
        k2 = re.sub(r"^[\s*\-#>]*", "", s).lower().rstrip(".;:,")
        unvan_kaliplari = (
            "hedge-fund portföy yönetimi & araştırma direktörlüğü",
            "hedge-fund portföy yönetimi",
            "hedge-fund araştırma direktörlüğü",
            "kıdemli portföy yöneticisi",
            "portföy yöneticisi ve araştırma direktörü",
            "araştırma direktörlüğü",
        )
        if (
            len(k2) <= 70
            and "." not in k2
            and "," not in k2
            and any(k2.endswith(u) for u in unvan_kaliplari)
        ):
            temiz.append(None)
            continue
        # Koseli parantezli yer tutucu bloklari ([PORTFOY OZETI], [Hedge-Fund ...] satiri vb.)
        if re.match(r"^\[.+\]$", s) or re.match(r"^\[(PORTFOY|PORTFÖY|HEDGE|NOT|KAYNAK)", s, re.IGNORECASE):
            # [...] etiketinin hemen ardindaki ham pipeline satiri da (varsa) birlikte dusur
            j = i + 1
            while j < len(satirlar) and not satirlar[j].strip():
                j += 1
            if j < len(satirlar) and re.match(r"^Deneme\s+Portf[öo]y[üu]?\s*\(20\d\d", satirlar[j].strip()):
                satirlar[j] = ""
            temiz.append(None)
            continue
        # Modelin tablo/portfoy altina ekledigi "(Not: ...)" dipnotlari
        # (yarim veya tekrarli sablon cumleleri): bilgi tasimadigi icin dusur.
        _nk = re.sub(r"^[\s*\-#>]+", "", s)
        if _nk.startswith("(Not:") and (
            "en güvenli liman" in _nk
            or "satırı bulunmaktadır" in _nk
            or "sinyali veren his" in _nk
            or not _nk.endswith(")")
        ):
            temiz.append(None)
            continue
        temiz.append(satir)
    metin = "\n".join(t for t in temiz if t is not None)
    # Ardik bos satirlari tek bos satira indir
    metin = re.sub(r"\n{3,}", "\n\n", metin)
    # Numarali BUYUK HARF bolumleri (harf icermeyen kucuk harf satirlari) ## basligi yap
    def _baslik_yap(m):
        baslik = m.group(0).strip()
        return "## " + baslik
    metin = re.sub(
        r"^\s*\d+\.\s+[A-ZÇĞİÖŞÜ0-9][A-ZÇĞİÖŞÜ0-9\s&/().,:'-]+$",
        _baslik_yap,
        metin,
        flags=re.MULTILINE,
    )
    metin = _turkce_karakter_duzelt(metin)
    metin = _tarih_gun_duzelt(metin)  # "7 Eylül 2026 Pazar" gibi yanlis gun adlarini duzelt
    return metin.strip()


# ---------- PIYASA VERISI (endeks + kur: rapor acilisi ve pano icin) ----------

_piyasa_onbellek = None  # proses icinde bir kez hesaplanir


# ---------- MAKRO VERI TOPLAYICI (yalnizca akşam snapshot scripti) ----------
# TradingView + TÜİK verilerini data/makro.json'a toplar. Rapor üretimi bu
# fonksiyonu çağırmaz; akşam workflow'u canlı veriyi makro_snapshot.py ile
# data/makro-snapshot.json ve data/makro-gecmis/ altına sabitler.
MAKRO_ULKELER = {"TR": "Türkiye", "US": "ABD", "EU": "Euro Bölgesi"}
_MAKRO_ONBELLEK = None

# ---------- TUIK SDMX (TR resmi öncelikli kaynak / SDMX) ----------
# TradingView ana kaynak kalmaya devam eder; TUIK yalnizca Turkiye
# satirlarini resmi degerle dogrular (fark >0.05 puan ise TUIK kazanir)
# ve TV'nin vermedigi UFE satirini tamamlar. TUIK_API_KEY yoksa veya
# istek hata verirse adim sessizce atlanir, TV verisi oldugu gibi yazilir.
# Kimlik: Keycloak (giris.tuik.gov.tr, client_id=nsi-ws-consumer, 300 sn
# token) + SDMX REST (nsiws.tuik.gov.tr/rest/data/...); kutuphane gerekmez.
_TUIK_TOKEN = {"deger": "", "bitis": 0.0}
TUIK_DATAFLOW = {
    "Enflasyon (yıllık)": "DF_TUFE_SDMX_TT03",  # TUEFE genel, yillik degisim
    "ÜFE (yıllık)": "DF_UFE_SANAYI_V2",          # Toplam UFE (Yİ-ÜFE+YD-ÜFE)
}
# TÜİK veri akışı → resmi snapshot göstergesi. TUIK_API_KEY varsa bu
# kayıtlar TradingView karşılığını ezer; akış/ölçüt bulunamazsa atlanır.
# Seçiciler SDMX boyut adlarındaki İngilizce/Türkçe karşılıklara göre
# uygulanır; hiçbir eşleşme bulunamazsa veri uydurulmaz.
TUIK_SERIE_TANIMLARI = {
    "inflation_yoy": {
        "dataflow": "DF_TUFE_SDMX_TT03", "select": ("total", "annual rate of change"),
        "match": ("total", "annual", "change"),
    },
    "inflation_mom": {
        "dataflow": "DF_TUFE_SDMX_TT03", "select": ("total", "monthly rate of change"),
        "match": ("total", "month", "change"),
    },
    "core_inflation_yoy": {
        "dataflow": "DF_TUFE_SDMX_TT03",
        "select": ("excluding food and energy", "gıda ve enerji dışı"),
        "match_any": ("excluding food and energy", "gıda ve enerji dışı"),
    },
    "producer_prices_yoy": {
        "dataflow": "DF_UFE_SANAYI_V2", "select": ("total", "annual rate of change"),
        "match": ("total", "annual", "change"),
    },
    "unemployment_rate": {
        "dataflow": "DF_ISGUCU_AYLIK_TAMAMLAYICI_GOSTERGE_C",
        "select": ("total", "unemployment rate"),
        "match": ("unemployment", "rate"),
    },
    "participation_rate": {
        "dataflow": "DF_ISGUCU_AYLIK_TEMEL_ISGUCU_C",
        "select": ("total", "labour force participation rate"),
        "match": ("participation", "rate"),
    },
    "industrial_production_yoy": {
        "dataflow": "DF_SANAYI_URETIM_ENDEKS_ANA_C",
        "select": ("total", "annual rate of change"),
        "match": ("total", "annual", "change"),
    },
    "industrial_production_mom": {
        "dataflow": "DF_SANAYI_URETIM_ENDEKS_ANA_C",
        "select": ("total", "monthly rate of change"),
        "match": ("total", "month", "change"),
        # Endeks seviyesi satiri ("... index (2021=100)") ayni donemde
        # % degisim satiriyla yarisiyordu; kesinlikle eleme yapilir.
        "exclude": ("index", "endeks", "=100", "annual rate of change"),
    },
}
_TUIK_YAPI_ONBELLEK = {}
_TUIK_TOPLAM = ("genel", "toplam", "all items", "total")
_TUIK_YILLIK = ("yillik", "annual", "same period", "onceki yil", "yoy")


def _tuik_duz(metin):
    """Aksansiz kucuk harf bicimi ('Yillik'/'yıllık' -> 'yillik' eslesmesi)."""
    import unicodedata
    m = unicodedata.normalize("NFKD", str(metin)).lower().replace("ı", "i")
    return "".join(ch for ch in m if not unicodedata.combining(ch))


def _tuik_token(tazele=False):
    """TUIK_API_KEY ile Keycloak access token alir (300 sn onbellek).

    Anahtar yoksa bos doner (TUIK adimi pas gecilir); `tazele=True` ile
    süresi dolmak uzere olan token yeniden alinir.
    """
    anahtar = os.environ.get("TUIK_API_KEY", "").strip()
    if not anahtar:
        return ""
    simdi = time.time()
    if not tazele and _TUIK_TOKEN["deger"] and simdi < _TUIK_TOKEN["bitis"]:
        return _TUIK_TOKEN["deger"]
    import urllib.request
    import urllib.parse
    veri = urllib.parse.urlencode({
        "grant_type": "password",
        "client_id": "nsi-ws-consumer",
        "api_key": anahtar,
    }).encode("utf-8")
    istek = urllib.request.Request(
        "https://giris.tuik.gov.tr/realms/web/protocol/openid-connect/token",
        data=veri,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(istek, timeout=20) as yanit:
        cevap = json.loads(yanit.read().decode("utf-8"))
    _TUIK_TOKEN["deger"] = cevap["access_token"]
    _TUIK_TOKEN["bitis"] = simdi + max(60, int(cevap.get("expires_in", 300)) - 30)
    return _TUIK_TOKEN["deger"]


def _tuik_yapi(akis_id):
    """Bir dataflow'un SDMX boyut yapısını token ile alır ve cache'ler."""
    global _TUIK_YAPI_ONBELLEK
    if akis_id in _TUIK_YAPI_ONBELLEK:
        return _TUIK_YAPI_ONBELLEK[akis_id]
    token = _tuik_token()
    if not token:
        return None
    import urllib.request
    import urllib.error
    url = (f"https://nsiws.tuik.gov.tr/rest/data/TR,{akis_id},1.0/"
           "?detail=nodata")

    def _cek(jeton):
        istek = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {jeton}",
                          "Accept": "application/json"})
        with urllib.request.urlopen(istek, timeout=60) as yanit:
            return json.loads(yanit.read().decode("utf-8"))

    try:
        try:
            ham = _cek(token)
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                raise
            ham = _cek(_tuik_token(tazele=True))
        yapi = []
        for tur in ("series", "observation"):
            for d in (ham.get("structure", {}).get("dimensions", {})
                      .get(tur, [])):
                yapi.append({
                    "id": d.get("id", ""), "name": d.get("name", ""),
                    "type": tur, "position": d.get("keyPosition",
                                                     d.get("position", 0)),
                    "values": [
                        {"id": str(v.get("id", "")),
                         "name": str(v.get("name", v.get("id", "")))}
                        for v in d.get("values", [])
                    ],
                })
        yapi.sort(key=lambda d: d["position"])
        if not yapi:
            return None
        _TUIK_YAPI_ONBELLEK[akis_id] = yapi
        return yapi
    except Exception as exc:
        logger.warning("[Makro] TÜİK veri akışı %s alınamadi: %s", akis_id, exc)
        return None


def _tuik_kodlar(dimension, seciciler):
    """Bir SDMX boyutunda seçiciye uyan kodları bulur; uyuşmazsa None."""
    if not seciciler:
        return None
    norm = [_tuik_duz(x) for x in seciciler]
    degerler = [(value, _tuik_duz(f"{value.get('id', '')} "
                                    f"{value.get('name', '')}"))
                for value in dimension.get("values", [])]
    for token in norm:
        exact = [value["id"] for value, metin in degerler
                 if _tuik_duz(value.get("name", "")) == token
                 or _tuik_duz(value.get("id", "")) == token]
        if exact:
            return exact
    eslesen = [value["id"] for value, metin in degerler
               if any(token in metin for token in norm)]
    return eslesen or None


def _tuik_key(yapi, seciciler):
    """Seçicilerden sunucu tarafı SDMX anahtarı üretir."""
    if not yapi:
        return None, False
    series = [d for d in yapi if d.get("type") == "series"]
    parts, eslesme_var = [], False
    for d in series:
        secili = _tuik_kodlar(d, seciciler)
        if secili:
            eslesme_var = True
            parts.append("+".join(secili))
        else:
            parts.append("+".join(v["id"] for v in d.get("values", [])))
    if not series or not eslesme_var:
        return None, False
    return ".".join(parts), True



def _tuik_satirlar(ham):
    """SDMX-JSON veriSetini düz satırlara çevirir."""
    structure = ham.get("structure", {})
    dims = []
    for tur in ("series", "observation"):
        for d in structure.get("dimensions", {}).get(tur, []):
            dims.append({
                "id": d.get("id", ""), "type": tur,
                "position": d.get("keyPosition", d.get("position", 0)),
                "values": {str(i): str(v.get("name", v.get("id", "")))
                           for i, v in enumerate(d.get("values", []))},
            })
    obs_dims = sorted((d for d in dims if d["type"] == "observation"),
                      key=lambda d: d["position"])
    datasets = ham.get("dataSets") or [{}]
    ds = datasets[0] if isinstance(datasets, list) else datasets
    satirlar = []

    def _ekle(series_key, obs_key, value):
        ser_parca = str(series_key).split(":") if series_key is not None else []
        obs_parca = str(obs_key).split(":") if obs_key is not None else []
        row = {}
        for d in dims:
            parca = ser_parca if d["type"] == "series" else obs_parca
            if d["type"] == "series":
                idx_sira = d["position"]
            else:
                idx_sira = next((i for i, x in enumerate(obs_dims)
                                 if x["id"] == d["id"]), -1)
            if idx_sira < 0 or idx_sira >= len(parca):
                continue
            try:
                row[d["id"]] = d["values"].get(str(int(parca[idx_sira])),
                                                  parca[idx_sira])
            except (TypeError, ValueError):
                continue
        try:
            if isinstance(value, list):
                value = value[0] if value else None
            if isinstance(value, dict):
                value = value.get("value")
            row["value"] = float(value)
        except (TypeError, ValueError):
            return
        if math.isfinite(row["value"]):
            satirlar.append(row)

    for series_key, series_value in (ds.get("series") or {}).items():
        for obs_key, obs_value in (series_value.get("observations") or {}).items():
            _ekle(series_key, obs_key, obs_value)
    for obs_key, obs_value in (ds.get("observations") or {}).items():
        _ekle(None, obs_key, obs_value)
    return satirlar


def _tuik_veri(akis_id, seciciler, end_period=None):
    """Filtreli TÜİK SDMX verisini son gözlemleriyle çeker."""
    yapi = _tuik_yapi(akis_id)
    key, secildi = _tuik_key(yapi, seciciler)
    if not secildi:
        # 2026-11-04: sessiz bos donus, TUIK teyidinin hicbir zaman
        # calismadigini gizliyordu (makro-snapshot tazelik incelemesi).
        logger.warning("[TUIK] %s akisi icin secici eslesmedi; teyit bos kalacak.", akis_id)
        return []
    token = _tuik_token()
    if not token:
        logger.warning("[TUIK] API anahtari yok; %s akisi teyit edilemedi.", akis_id)
        return []
    import urllib.request
    import urllib.error
    import urllib.parse
    query = {"lastNObservations": "3"}
    if end_period:
        query["endPeriod"] = str(end_period)[:10]
    query = urllib.parse.urlencode(query)
    url = (f"https://nsiws.tuik.gov.tr/rest/data/TR,{akis_id},1.0/"
           f"{key}?{query}")

    def _cek(jeton):
        istek = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {jeton}",
                          "Accept": "application/json"})
        with urllib.request.urlopen(istek, timeout=90) as yanit:
            return json.loads(yanit.read().decode("utf-8"))

    try:
        try:
            ham = _cek(token)
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                raise
            ham = _cek(_tuik_token(tazele=True))
        return _tuik_satirlar(ham)
    except Exception as exc:
        logger.warning("[Makro] TÜİK veri %s alinamadi: %s", akis_id, exc)
        return []


def _tuik_donem(deger):
    metin = str(deger or "")
    if len(metin) >= 7 and metin[4] == "-":
        return metin[:7] + "-01"
    return metin[:10]


def _tuik_seride_guncel(gosterge, as_of=None):
    tanim = TUIK_SERIE_TANIMLARI.get(gosterge)
    if not tanim:
        return None
    satirlar = _tuik_veri(tanim["dataflow"], tanim.get("select", ()),
                           end_period=as_of)
    if not satirlar:
        return None
    aday = []
    for row in satirlar:
        row_text = _tuik_duz(" ".join(str(v) for k, v in row.items()
                                    if k != "value"))
        match = tanim.get("match")
        match_any = tanim.get("match_any")
        if match and not all(_tuik_duz(token) in row_text for token in match):
            continue
        if match_any and not any(_tuik_duz(token) in row_text
                                 for token in match_any):
            continue
        exclude = tanim.get("exclude")
        if exclude and any(_tuik_duz(token) in row_text for token in exclude):
            continue
        donem = _tuik_donem(row.get("TIME_PERIOD"))
        try:
            datetime.strptime(donem, "%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        if as_of and donem[:10] > str(as_of)[:10]:
            continue
        aday.append((donem, float(row["value"]), row))
    if not aday:
        return None
    donem, deger, row = max(aday, key=lambda x: x[0])
    return {"indicator": gosterge,
            "label": makro_katalog.KOD_GOSTERGE[gosterge][1],
            "value": round(deger, 4),
            "unit": makro_katalog.KOD_GOSTERGE[gosterge][2],
            "period": donem, "source_title": tanim["dataflow"],
            "source_period": str(row.get("TIME_PERIOD") or donem),
            "frequency": "aylık"}


def _tuik_satir_bul(ham):

    """SDMX-JSON govdesinden genel + yillik en yeni (deger, donem) satirini secer.

    Boyut adlari yanittaki structure uzerinden cozulur; toplam serisi
    (genel/toplam) ve yillik degisim satiri kalip eslesmesiyle filtrelenir.
    Iki filtre birden bulunamazsa ya da secim belirsizse None doner:
    yanlis rakam yazmaktansa TUIK adimi atlanir.
    """
    yapi = (ham.get("structure") or {}).get("dimensions") or {}
    seri_boyut = sorted(yapi.get("series", []),
                        key=lambda d: d.get("keyPosition", d.get("position", 0)))
    goz_boyut = sorted(yapi.get("observation", []),
                       key=lambda d: d.get("keyPosition", d.get("position", 0)))
    donem_pos = next((i for i, d in enumerate(goz_boyut)
                      if d.get("id") == "TIME_PERIOD"), None)
    if donem_pos is None:
        return None

    def _esles(boyut, kaliplar):
        bulunan = []
        for idx, v in enumerate(boyut.get("values", [])):
            metin = _tuik_duz(f"{v.get('id', '')} {v.get('name', '')}")
            if any(k in metin for k in kaliplar):
                bulunan.append((idx, metin))
        return bulunan

    toplam_f = {}   # (kapsam, boyut_pos) -> izinli deger indexleri
    yillik_f = {}
    for kapsam, boyutlar in (("seri", seri_boyut), ("gozlem", goz_boyut)):
        for pos, d in enumerate(boyutlar):
            if kapsam == "gozlem" and d.get("id") == "TIME_PERIOD":
                continue
            t = [i for i, _ in _esles(d, _TUIK_TOPLAM)]
            if t:
                toplam_f[(kapsam, pos)] = t
            y = _esles(d, _TUIK_YILLIK)
            # "Yillik katki (puan)" gibi katki satirlari deger degildir
            oran = [i for i, m in y
                    if "katki" not in m and "contribution" not in m
                    and "puan" not in m]
            if oran:
                yillik_f[(kapsam, pos)] = oran
            elif y:
                yillik_f[(kapsam, pos)] = [i for i, _ in y]
    if not yillik_f:
        logger.debug("[Makro] TÜİK yillik boyutu bulunamadi")
        return None
    seri_sayisi = sum(len(v.get("series", {}) or {})
                      for v in (ham.get("dataSets") or []))
    if not toplam_f and seri_sayisi != 1:
        logger.debug("[Makro] TÜİK toplam serisi secilemedi (%d seri)",
                     seri_sayisi)
        return None

    kisitlar = list(toplam_f.items()) + list(yillik_f.items())
    satirlar = []
    for veri_seti in (ham.get("dataSets") or []):
        for seri_anahtar, seri in (veri_seti.get("series") or {}).items():
            if not seri_boyut:
                seri_idx = []
            else:
                try:
                    seri_idx = [int(p) for p in str(seri_anahtar).split(":")]
                except ValueError:
                    continue
            if any(kapsam == "seri" and pos < len(seri_idx)
                   and seri_idx[pos] not in izinli
                   for (kapsam, pos), izinli in kisitlar):
                continue
            for goz_anahtar, goz_deger in (seri.get("observations") or {}).items():
                try:
                    goz_idx = [int(p) for p in str(goz_anahtar).split(":")]
                except ValueError:
                    continue
                if len(goz_idx) <= donem_pos:
                    continue
                if any(kapsam == "gozlem" and pos < len(goz_idx)
                       and goz_idx[pos] not in izinli
                       for (kapsam, pos), izinli in kisitlar):
                    continue
                try:
                    donem = goz_boyut[donem_pos]["values"][
                        goz_idx[donem_pos]]["id"]
                    deger = float(goz_deger[0])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue
                satirlar.append((str(donem), deger))
    if not satirlar:
        return None
    en_yeni = max(d for d, _ in satirlar)
    adaylar = {round(v, 4) for d, v in satirlar if d == en_yeni}
    if len(adaylar) != 1:
        logger.debug("[Makro] TÜİK secim belirsiz (%d farkli deger)",
                     len(adaylar))
        return None
    return (next(v for d, v in satirlar if d == en_yeni), en_yeni)


def _tuik_resmi(akis_id, baslangic_ay=14):
    """Bir dataflow icin en guncel genel/yillik (deger, donem) satirini ceker.

    Bos anahtar (tum seriler) + lastNObservations ile sinirli govde alinir;
    401/403'te token bir kez tazelenir. Alinamazsa None.
    """
    import urllib.request
    import urllib.error
    token = _tuik_token()
    if not token:
        return None
    bas = (datetime.now() - timedelta(days=31 * baslangic_ay)).strftime("%Y-%m")
    import urllib.parse
    sorgu = urllib.parse.urlencode({"startPeriod": bas,
                                    "lastNObservations": "3"})
    url = (f"https://nsiws.tuik.gov.tr/rest/data/TR,{akis_id},1.0/"
           f"?{sorgu}")

    def _cek(jeton):
        istek = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {jeton}",
                          "Accept": "application/json"})
        with urllib.request.urlopen(istek, timeout=60) as yanit:
            return json.loads(yanit.read().decode("utf-8"))

    try:
        try:
            ham = _cek(token)
        except urllib.error.HTTPError as e:
            if e.code not in (401, 403):
                raise
            ham = _cek(_tuik_token(tazele=True))
    except Exception as e:
        logger.warning("[Makro] TÜİK %s alinamadi: %s", akis_id, e)
        return None
    sonuc = _tuik_satir_bul(ham)
    if sonuc:
        logger.info("[Makro] TÜİK %s: %s (%s)", akis_id,
                    round(sonuc[0], 2), sonuc[1])
    return sonuc


def _tuik_teyit(gostergeler, as_of=None):
    """TÜİK resmi gözlemlerini TR snapshot satırlarına uygular."""
    if not os.environ.get("TUIK_API_KEY", "").strip():
        return False
    katki = False
    for gosterge, tanim in TUIK_SERIE_TANIMLARI.items():
        resmi = _tuik_seride_guncel(gosterge, as_of=as_of)
        if not resmi:
            continue
        ad = resmi["label"]
        mevcut = next((g for g in gostergeler
                       if g.get("ulke") == "Türkiye"
                       and g.get("ad") == ad), None)
        ortak = {
            "deger": resmi["value"], "birim": resmi["unit"],
            "donem": resmi["period"], "tahmin": None, "onceki": None,
            "kaynak_baslik": resmi["source_title"],
            "kaynak_periyot": resmi["source_period"],
            "frekans": resmi["frequency"], "teyit": "TÜİK",
            "kaynak_durumu": "TÜİK resmi verisi",
        }
        if mevcut is None:
            yeni = {"ulke": "Türkiye", "ad": ad, **ortak}
            son_tr = max((i for i, g in enumerate(gostergeler)
                          if g.get("ulke") == "Türkiye"),
                         default=len(gostergeler) - 1)
            gostergeler.insert(son_tr + 1, yeni)
            logger.info("[Makro] TÜİK %s satırı tamamlandı: %s (%s)",
                        gosterge, yeni["deger"], yeni["donem"])
        else:
            fark = abs(float(mevcut.get("deger")) - resmi["value"])
            if fark > 0.0005:
                logger.warning("[Makro] %s farkı: TV %s / TÜİK %s (%s) -> TÜİK",
                               gosterge, mevcut.get("deger"), resmi["value"],
                               resmi["period"])
            mevcut.update(ortak)
        katki = True
    return katki


def _tv_optional_sayi(deger):
    try:
        if deger in (None, ""):
            return None
        return float(deger)
    except (TypeError, ValueError):
        return None


def _tv_birim(gosterge, event):
    """TradingView birimini snapshot'ta anlaşılır Türkçe birime cevirir."""
    katalog_birimi = makro_katalog.KOD_GOSTERGE[gosterge][2]
    if katalog_birimi:
        return katalog_birimi
    kaynak_birimi = str(event.get("unit") or "").strip()
    if gosterge in {"current_account", "trade_balance", "exports", "imports",
                    "fx_reserves", "tourism_revenues"}:
        return {"$": "milyar $", "€": "milyar €",
                "TRY": "milyar TRY"}.get(kaynak_birimi, kaynak_birimi)
    if gosterge == "budget_balance" and kaynak_birimi == "TRY":
        return "milyar TRY"
    return kaynak_birimi


def makro_cek(gun=170, yol="data/makro.json", as_of=None):
    """Ulke bazinda son yayinlanan makro verileri ceker.

    Kaynak: TradingView ekonomik takvimi; TUIK_API_KEY varsa Türkiye için TÜİK
    SDMX veri akışları öncelikli resmi kaynak olarak kullanılır. TÜİK'te
    karşılığı bulunan gösterge, seçilmiş toplam/değişim ölçütü ve veri dönemi
    ile snapshot'a yazılır. TÜİK olmayan/erişilemeyen göstergeler TradingView
    son gözlemiyle devam eder; ölçüt bulunamazsa değer uydurulmaz.
    """
    global _MAKRO_ONBELLEK
    if _MAKRO_ONBELLEK is not None:
        return _MAKRO_ONBELLEK or None
    import urllib.request
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = as_of or datetime.now(tz).strftime("%Y-%m-%d")
    frm = (datetime.strptime(bugun, "%Y-%m-%d") - timedelta(days=gun)).strftime("%Y-%m-%d")
    gostergeler = []
    try:
        for kod, ulke_ad in MAKRO_ULKELER.items():
            url = ("https://economic-calendar.tradingview.com/events"
                   # 2026-11-04: to siniri T23:59:59 — bugunun yayimlari artik
                   # pencereye girer (yerel tarih filtresi ayni gunu sinirlar).
                   f"?from={frm}T00%3A00%3A00.000Z&to={bugun}T23%3A59%3A59.000Z&countries={kod}")
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0",
                              "Origin": "https://www.tradingview.com"})
            with urllib.request.urlopen(req, timeout=25) as r:
                d = json.load(r)
            olaylar = d.get("result")
            if isinstance(olaylar, dict):
                olaylar = olaylar.get("events", [])
            for gosterge, ad, varsayilan_birim, baslik_listesi, frekans in \
                    makro_katalog.GOSTERGE_TANIMLARI:
                adaylar = [e for e in olaylar
                           if str(e.get("title", "")).strip().lower() in baslik_listesi
                           and str(e.get("date", ""))[:10] <= str(bugun)
                           and e.get("actual") not in (None, "", 0)]
                if not adaylar:
                    continue
                son = max(adaylar, key=lambda e: str(e.get("date", "")))
                deger = _tv_optional_sayi(son.get("actual"))
                if deger is None:
                    continue
                gostergeler.append({
                    "ulke": ulke_ad, "ad": ad, "deger": round(deger, 4),
                    "birim": _tv_birim(gosterge, son), "donem": str(son.get("date", ""))[:10],
                    "tahmin": _tv_optional_sayi(son.get("forecast")),
                    "onceki": _tv_optional_sayi(son.get("previous")),
                    "kaynak_baslik": str(son.get("title", "")),
                    "kaynak_periyot": str(son.get("period") or ""),
                    "frekans": frekans,
                })
    except Exception as e:
        logger.warning("[Makro] ekonomik takvim alinamadi: %s", e)

    # Zorunlu göstergelerde farklı revizyon başlıkları eski bir gözlemi
    # getirebilir. Daha yeni tarihli mevcut gerçekleşmiş gözlem varsa onu koru.
    try:
        with open(yol, encoding="utf-8") as f:
            onceki_veri = json.load(f).get("gostergeler") or []
        for ulke_kodu, gerekli in makro_katalog.REQUIRED.items():
            ulke_ad = MAKRO_ULKELER[ulke_kodu]
            for gosterge in gerekli:
                ad = makro_katalog.KOD_GOSTERGE[gosterge][1]
                mevcut = next((g for g in gostergeler
                              if g.get("ulke") == ulke_ad and g.get("ad") == ad), None)
                onceki = next((g for g in onceki_veri
                              if g.get("ulke") == ulke_ad and g.get("ad") == ad), None)
                if not onceki:
                    continue
                if mevcut is None or str(onceki.get("donem", "")) > str(mevcut.get("donem", "")):
                    if mevcut is not None:
                        gostergeler.remove(mevcut)
                    gostergeler.append(dict(onceki, kaynak_durumu="son gözlem korundu"))
    except (OSError, json.JSONDecodeError):
        pass

    if gostergeler:
        # TÜİK resmi teyidi (yalnızca TR): farkta resmi deger yazilir,
        # eksik UFE satiri tamamlanir; anahtar/hata yoksa TV verisi aynen kalir.
        tuik_ek = ""
        try:
            if _tuik_teyit(gostergeler, as_of=bugun):
                tuik_ek = " + TÜİK SDMX teyitli"
        except Exception as e:
            logger.warning("[Makro] TÜİK teyidi atlandi: %s", e)
        # EVDS (opsiyonel): anahtar/kesif yoksa hicbir sey eklenmez; snapshot
        # TV/TÜİK verisiyle aynen yazilir. Eklenen kayitlar ayni semadan gece.
        try:
            import evds_veri
            evds_sayi = evds_veri.gostergeleri_ekle(gostergeler, bugun)
            if evds_sayi:
                tuik_ek += f" + EVDS({evds_sayi})"
        except Exception as e:
            logger.warning("[Makro] EVDS atlandi: %s", e)
        # Resmi AB/ABD kanallari (Eurostat/ECB, BLS/FRED/BEA): taze olduklari
        # surede TV satirlarinin UZERINE yazar, TV'de olmayan satiri ekler.
        # Anahtar/istek yoksa ya da resmi veri bayatsa TV satiri aynen kalir.
        try:
            import resmi_veri
            resmi_sayi = resmi_veri.gostergeleri_ekle(gostergeler, bugun)
            if resmi_sayi:
                tuik_ek += f" + Resmi AB/ABD({resmi_sayi})"
        except Exception as e:
            logger.warning("[Makro] Resmi AB/ABD adimi atlandi: %s", e)
        govde = {"guncelleme": bugun + " " + datetime.now(tz).strftime("%H:%M"),
                 "kaynak": "TradingView ekonomik takvimi" + tuik_ek,
                 "gostergeler": gostergeler}
        try:
            with open(yol, "w", encoding="utf-8") as f:
                json.dump(govde, f, ensure_ascii=False, indent=1)
        except OSError:
            logger.warning("[Makro] %s yazilamadi", yol)
        canli = dict(govde, _veri_durumu="canli")
        _MAKRO_ONBELLEK = canli
        return canli
    try:  # ag yoksa son bilinen veri
        with open(yol, encoding="utf-8") as f:
            govde = json.load(f)
        if govde.get("gostergeler"):
            govde["_veri_durumu"] = "cache"
            logger.info("[Makro] canli veri yok; cache kullaniliyor (%d gosterge)",
                        len(govde["gostergeler"]))
            _MAKRO_ONBELLEK = govde
            return govde
    except (OSError, json.JSONDecodeError):
        pass
    _MAKRO_ONBELLEK = False
    return None


_MAKRO_SNAPSHOT_ONBELLEK = {}


def makro_snapshot_cek(expected_report_date=None, yenile=False):
    """Uretimde kullanilacak tek makro veri kaynagini dogrular.

    `expected_report_date` verilirse snapshot'in o rapor gunune ait oldugu
    zorunlu kontrol edilir. Ag cagrisi veya canli fallback yapilmaz. Ayni
    surec icinde snapshot nesnesi paylasilir; prompt ve dogrulama ayni veriyi
    kullanir.
    """
    if expected_report_date is None:
        expected_report_date = datetime.now(
            zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d")
    if not yenile and expected_report_date in _MAKRO_SNAPSHOT_ONBELLEK:
        return _MAKRO_SNAPSHOT_ONBELLEK[expected_report_date]
    snapshot = makro_veri.load_for_report(expected_report_date)
    _MAKRO_SNAPSHOT_ONBELLEK[expected_report_date] = snapshot
    return snapshot


def makro_cerceve_metni(expected_report_date=None):
    """Snapshot'i LLM'e kilitli, degistirilemez metin cercevesine cevirir."""
    return makro_veri.frame_text(
        makro_snapshot_cek(expected_report_date=expected_report_date))


MAKRO_AKTARIM_KILAVUZU = (
    "[MAKRO AKTARIM ZINCIRI - UZMAN USLUBU]\n"
    "Makro veriyi hisse/sektor sonucuna baglarken su zinciri kur, atlama:\n"
    "  Enflasyon -> faiz beklentisi -> reel faiz -> kredi buyumesi -> ic talep -> sirket satislari -> marjlar -> degerleme\n"
    "  Banka: politika faizi -> mevduat maliyeti -> kredi fiyatlamasi -> net faiz marji -> takipteki alacaklar -> ozkaynak karliligi\n"
    "  Sanayi: kur -> ithal girdi maliyeti -> ihracat geliri -> brut marj -> isletme sermayesi -> borcluluk\n"
    "Her bolumde uc soruya net cevap ver:\n"
    "  1) Bugun dunden farkli olan ne? 2) Hangi veri bu gorusu destekliyor? 3) Bu gorus hangi kosulda gecersiz olur?\n"
    "Makro veri ile sinyal celisirse bunu ACIKCA yaz (orn. 'teknik sinyal pozitif ama net faiz marji teyidi yok')."
)


# Gunluk rapor ve derin analiz promptlarina ortak gomulen veri-guvenligi
# envanteri: modelin kesinlikle uydurmamasi gereken alanlar ve blogta rakam
# olmadiginda ne yapacagi. 8-21 Eylul 2026 tarihli uydurma endeks seviyeleri
# (3.600-4.400 araligi) prompt'a gercek piyasa verisi girilmedigi icin
# uretilmisti; bu blog o acigi kapatir.
VERI_DAYANAK_ENVANTERI = (
    "[VERI GUVENLIGI - ASLA UYDURMAYACAGIN ALANLAR]\n"
    "Asagidaki alanlarda her rakam yalnizca VERILER bolumundeki karsilik blogdan alinir; "
    "kendi hafizandan, egitim verinden veya tahminle rakam URETME:\n"
    "  1) Endeks seviyeleri ve yuzdeleri (XU030, XU100, dolar bazli getiri), USD/TRY kuru -> [BUGUNUN TARIHI VE PIYASA VERILERI]\n"
    "  2) Hisse fiyatlari, yuzdelik degisimler, direnç/destek ve kanal seviyeleri, osilator degerleri -> teknik tarama ve osilator bloglari\n"
    "  3) Bilanco, kar, satis, rasyo, piyasa degeri -> [TEMEL / FINSANSAL VERILER] (bu blog raporda mevcutsa)\n"
    "  4) Enflasyon, faiz, PMI, istihdam, kur, tahvil faizi gibi makro sayilar -> [MAKRO GEREKLER]\n"
    "  5) Tarih ve gun adi -> yalnizca [BUGUNUN TARIHI VE PIYASA VERILERI]\n"
    "  6) Sirket unvanlari -> yalnizca verideki hisse kodunun yanindaki resmi ad\n"
    "  7) Portfoy agirliklari ve performans rakamlari -> [PORTFOY DURUMU] / portfoy tablosu\n"
    "  8) Gecmis gunlere ait bilgiler -> [HAFIZA] ozetleri; bunlari bugunun verisi gibi sunma.\n"
    "BLOKTA OLMAYAN bir rakami asla tahmin etme, yuvarlayarak tamamlama veya hatirladigin eski bir degerle "
    "ikame etme: o rakami YAZMA. Gerekirse nitel ifade kullan ('veri setinde yer almiyor', 'bugun olculmedi') "
    "ya da o rakami gerektirmeyen bir cumle kur. Bloglar celisirse [BUGUNUN TARIHI VE PIYASA VERILERI] "
    "bloğundaki kesin deger esastir; celiskiyi metinde acikca belirt."
)


# Raporun genel yazim kalitesi: profesyonel bulten / bas analist seviyesi;
# VERI_DAYANAK_ENVANTERI'ndeki veri disiplininin yaninda kullanilir.
PROFESYONEL_YAZIM_KURALLARI = (
    "[PROFESYONEL YAZIM STANDARTI - BAS ANALIST / PORTFOY YONETIMI SEVIYESI]\n"
    "  - Kanit once: her iddia, tavsife ve sayisal atif bir VERI satirina dayanir; dayanagi olmayan "
    "yargi cumlesi kurma ('veride su goruluyor -> su anlamina gelir -> su kosulda gecersiz olur').\n"
    "  - Kesinlik ve abarti dili yasak: 'kesin', 'garanti', 'mutlaka', 'kacinilmaz', 'ucacak', 'dibi gorecek' "
    "yerine olasilik ve kosul dili kullan; firsatlarla riskleri ayni agirlikta yaz.\n"
    "  - Birim ve bicim tutarliligi: her rakam birimiyle yazilsin (TL, bin TL, milyar TL, %, baz puan); "
    "metin boyunca binlik/ayrac bicimi degistirmez (TR raporu: 16.217, %2,4 bicimi).\n"
    "  - Yapi ve bicim: alt konulari, sektor incelemelerini ve hisse degerlendirmelerini "
    "koyu (bold) satirlardan olusan uzun listeler yerine '### Alt Baslik' biçiminde alt "
    "basliklarla ver; her alt basligin altina en fazla 3-5 cumlelik kisa paragraf yaz; bir "
    "paragrafi 5 cumleyi veya 600 karakteri gecirme. Koyu yazi YALNIZCA cumle icinde kritik "
    "vurgu icindir; baslik yerine koyu satir kullanma.\n"
    "  - Ic tutarliblik: metinde tekrar eden her rakam birebir ayni olmali; bolum sonuclari, tablolar, "
    "portfoy agirliklari, nakit orani ve senaryolar birbirini yalanlamamali.\n"
    "  - Kesin olmayan degerleri 'yaklasik', '~' veya aralikla isaretle; veri setindeki yuvarlamayi ve "
    "ondalık basamak sayisini keyfi degistirme.\n"
    "  - Uslup: sakin, olculu, profesyonel bulten dili; dolgu ve tekrar cumlesi yok; her bolum diger "
    "bolumlerle ayni tonda; okur 'neden boyle dusunuluyor' sorusunun cevabini metinde bulabilmeli.\n"
    "  - Dil disiplini: cikti YALNIZCA Turkce; baska bir dilin sozcugu, harfi veya cumlesi kalmasin "
    "(korece/almanca/ingilizce kalinti yayin hatasidir) ve 'depremasyon', 'fiskalsal' gibi uydurma "
    "sozcuk kurma; bilinen Turkce karsiligi kullan.\n"
    "  - Yuzde bicimi: yuzdeleri daima ondalik ayiraci virgul ve '%' basta olacak bicimde yaz "
    "('%0,38'); '%0,3%8' gibi kaymis '%' konumlari ve noktali ondalik ('0.38') yasak.\n"
    "  - Sayi disiplini: metindeki her sayi ve birim (milyar/milyon, %, baz puan) yalnizca sana "
    "verilen pano/tablo verisinden gelir; veride olmayan sayi, aralik, tarih veya senaryo olasiligi "
    "UYDURMA; ayni olgu icin iki farkli deger yazma (metin-pano celiskisi yayin engelidir).\n"
    "  - Portfoy yonetimi perspektifi: onerileri getiri-risk dengesi ve pozisyon etkisiyle gerekcelendir; "
    "yalnizca yon degil, oneri hangi somut kosulda gecersizlesir de yaz."
)

# 2026-11-25: 24 Kasim derin analizinde yayina giren Turkce hatalar (elimmizde,
# sinyol, teknikta, bantına, dışardaki, korunabilirlik, "Bölünme Stratejisi",
# "magnet", "-0,13%" bicimi) uzerine eklendi. Editor katmani bunlari duzeltir ve
# bot._turkce_kalite_eksik_mi() kapi olarak denetler; bu blok ise hatayi
# KAYNAGINDA onler: model kurali bastan bilir.
TURKCE_DIL_KURALLARI = (
    "[TÜRKÇE DİL KURALLARI - İHLALİ RAPORU REDDETTİRİR]\n"
    "  - Çıktı YALNIZCA Türkçe ve Türkçe karakterler (ç, ğ, ı, İ, ö, ş, ü) eksiksiz. "
    "ASCII'ye düşmüş biçimler YASAK: kisa, sinyol, teknikta, bantına, dışardaki, "
    "elimmizde, icin, gore, cunku, degil, yuzde, artis, dusus, yukselis, uzerinde, "
    "altinda, donem, sektor, gosteriyor.\n"
    "  - Sık hata listesi (yanlış → doğru): kisa→kısa, sinyol→sinyal, teknikta→teknikte, "
    "bantına→bandına, dışardaki→dışarıdaki, elimmizde→elimizde, "
    "ağırlıkta hisseler→ağırlıklı hisseler, korunabilirlik→ihtiyat, "
    "yüzde puan→puan, aşağılamak→aşağı çekmek.\n"
    "  - Ek uyumu: endeks kodları okunuşuna göre ek alır (XU030 'otuz' → XU030'u, "
    "XU100 'yüz' → XU100'ün); kod ve kısaltmalardan sonra kesme işareti kullanılır.\n"
    "  - Yüzde biçimi: işaret sayının BAŞINDA, ondalık ayırıcı virgül ('%0,54', '%-0,13'). "
    "'0,54%', '-0,13%', '0.54' YASAK.\n"
    "  - 'İşaret etmek' yalnızca 'bir ihtimale/riske işaret etmek' anlamında kullanılır; "
    "'X olduğunu işaret ediyor' yerine 'X olduğunu gösteriyor' yazılır.\n"
    "  - İngilizce terim ancak Türkçesiyle birlikte parantez içinde verilir: "
    "'konsolidasyon (consolidation)', 'ortalamaya dönüş (mean reversion)'. "
    "Türkçesi olan terim İngilizce bırakılmaz: magnet→hedef, futures→vadeli işlem, "
    "rally→ralli, falling knife→düşen bıçak, stop-zarar (mental)→zihinsel stop, "
    "allocation→dağıtım.\n"
    "  - Cümle tam olsun: özne ve yüklem eksik bırakılmaz; 'X, Y olduğunu düşündürüyor' "
    "gibi sarkan öge kurma. Her cümleyi yazmadan önce bir kez oku."
)


def makro_metni(veri=None):
    """Snapshot verisini promptlara gomulecek kilitli cerceveye cevirir.

    Eski imza geriye uyumluluk icin korunur; `veri` snapshot semasindaysa
    dogrudan cercevelenir. `veri=None` ise yalnizca akşam snapshot'ini okur.
    """
    if isinstance(veri, dict) and veri.get("schema") == makro_veri.SCHEMA:
        return makro_veri.frame_text(veri)
    if veri is not None:
        satirlar = [f"- {g['ulke']} {g['ad']}: {g['deger']}{g['birim']} "
                    f"({g['donem']})" for g in veri.get("gostergeler", [])]
        return "\n".join(satirlar)
    return makro_cerceve_metni()


def piyasa_verisi():
    """XU030/XU100 son iki kapanisini, USD/TRY'yi ve endeksin dolar bazindaki
    gunluk performansini hesaplar. Rapor prompt'u ile pano ayni kesin rakamlari
    buradan alir; LLM'in tarih/seviye uydurmasi engellenir. Veri alinamazsa
    None doner (cagiran taraf sessizce atlar). borsapy cagrisi yavas oldugundan
    proses basina bir kez hesaplanip onbelleklenir."""
    global _piyasa_onbellek
    if _piyasa_onbellek is not None:
        return _piyasa_onbellek or None
    veri = {}
    try:
        import borsapy as bp
        for kod in ("XU030", "XU100"):
            try:
                ixh = bp.index(kod).history(period="3mo")
                kapanislar = ixh["Close"].astype(float).dropna() if ixh is not None else []
                if len(kapanislar) >= 2:
                    onceki, son = float(kapanislar.iloc[-2]), float(kapanislar.iloc[-1])
                    if onceki > 0:
                        veri[kod] = {"son": son, "onceki": onceki,
                                     "deg": (son / onceki - 1) * 100}
            except Exception as e:
                logger.warning("[Uyari] %s endeks verisi alinamadi: %s", kod, e)
    except Exception as e:
        logger.warning("[Uyari] borsapy endeks verisi alinamadi: %s", e)
    try:
        import yfinance as yf
        df_kur = yf.download("USDTRY=X", period="5d", progress=False)["Close"].ffill().dropna()
        if hasattr(df_kur, "columns"):
            # yfinance >= 0.2 MultiIndex kolon dondurur; tek seride indir.
            df_kur = df_kur.iloc[:, 0]
        if len(df_kur) >= 2:
            onceki, son = float(df_kur.iloc[-2]), float(df_kur.iloc[-1])
            if onceki > 0:
                veri["USDTRY"] = {"son": son, "onceki": onceki,
                                  "deg": (son / onceki - 1) * 100}
    except Exception as e:
        logger.warning("[Uyari] USDTRY verisi alinamadi: %s", e)
    if "XU030" in veri and "USDTRY" in veri:
        # TL getirisi kur hareketiyle duzeltildiginde dolar bazindaki getiri kalir.
        veri["XU030USD"] = {"deg": ((1 + veri["XU030"]["deg"] / 100)
                                    / (1 + veri["USDTRY"]["deg"] / 100) - 1) * 100}
    _piyasa_onbellek = veri if veri else False
    return veri or None


def _seans_kapali_mi(simdi=None):
    """BIST seansı kapalı mı? (hafta sonu veya 10:00–18:10 dışı)

    2026-11-21: günlük rapor 10:51'de üretildiğinde veri bloğu hâlâ
    "son kapanis" diyordu; LLM bu etiketi kopyalayıp seans içi değeri
    "son kapanış" diye yazıyordu (canlı 20.11 bulgusu).
    """
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    s = simdi or datetime.now(tz)
    if s.weekday() >= 5:
        return True
    dk = s.hour * 60 + s.minute
    return not (10 * 60 <= dk < 18 * 60 + 10)


def piyasa_verisi_metni(snapshot=None):
    """Prompt'a piyasa verisini enjekte eder.

    Snapshot verildiyse aynı akşam kaydı kullanılır; verilmezse günlük
    raporların kullandığı canlı BIST/kur özeti üretilir.
    """
    if snapshot is not None:
        satirlar = ["[AKŞAM PİYASA SNAPSHOT — KİLİTLİ]"]
        for r in snapshot.get("piyasa") or []:
            onceki = r.get("previous")
            degisim = r.get("change")
            parcalar = [f"{r['label']}: {_ts(r['value'])}{r.get('unit', '')}",
                        f"önceki: {_ts(onceki)}{r.get('unit', '')}" if onceki is not None else None,
                        f"değişim: {_tyy(degisim)}" if degisim is not None else None,
                        f"kaynak: {r.get('source', '')} ({r.get('period', '')})"]
            satirlar.append("- " + " | ".join(p for p in parcalar if p))
        return "\n".join(satirlar) if len(satirlar) > 1 else ""
    pv = piyasa_verisi()
    if not pv:
        return ""
    bugun = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul"))
    satirlar = [f"Bugunun tarihi: {bugun.day} {_AYLAR[bugun.month - 1]} "
                f"{bugun.year}, {_GUN_ADLARI[bugun.weekday()]}, "
                f"saat {bugun.strftime('%H:%M')} (Turkiye saati)"]
    _son_etiket = "son kapanis" if _seans_kapali_mi(bugun) else "son islem degeri"
    if "XU030" in pv:
        v = pv["XU030"]
        satirlar.append(f"XU030 (BIST 30): {_son_etiket} {_ts(v['son'])} | "
                        f"onceki kapanis {_ts(v['onceki'])} | gunluk {_tyy(v['deg'])}")
    if "XU100" in pv:
        v = pv["XU100"]
        satirlar.append(f"XU100 (BIST 100): {_son_etiket} {_ts(v['son'])} | "
                        f"onceki kapanis {_ts(v['onceki'])} | gunluk {_tyy(v['deg'])}")
    if "USDTRY" in pv:
        v = pv["USDTRY"]
        satirlar.append(f"USD/TRY: {_ts(v['son'])} | onceki {_ts(v['onceki'])} | "
                        f"gunluk {_tyy(v['deg'])}")
    if "XU030USD" in pv:
        satirlar.append(f"XU030 dolar bazinda gunluk performans: {_tyy(pv['XU030USD']['deg'])} "
                        "(TL getirisi kur hareketine gore duzeltilmis)")
    return "\n".join(satirlar)


def _yf_son_kapanislar(symbol, snapshot_date):
    """Yahoo Finance'de snapshot tarihi ve öncesindeki son iki kapanış."""
    import yfinance as yf
    import pandas as pd
    bitis = pd.Timestamp(snapshot_date) + pd.Timedelta(days=1)
    bas = bitis - pd.Timedelta(days=21)
    df = yf.download(symbol, start=bas.strftime("%Y-%m-%d"),
                     end=bitis.strftime("%Y-%m-%d"), progress=False,
                     auto_adjust=False)
    if df is None or len(df) == 0:
        return []
    close = df["Close"].dropna()
    if hasattr(close, "columns"):
        close = close.iloc[:, 0]
    rows = [(pd.Timestamp(idx).date().isoformat(), float(v))
            for idx, v in close.items()
            if pd.Timestamp(idx).date() <= pd.Timestamp(snapshot_date).date()]
    return rows[-2:]


def _fred_son_tahvil_getirileri(snapshot_date):
    """FRED DGS2/DGS10 anahtarsız CSV'sinden son iki gözlem."""
    import csv
    import io
    import urllib.request
    import pandas as pd
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS2,DGS10"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as yanit:
        tablo = csv.DictReader(io.StringIO(yanit.read().decode("utf-8")))
        satirlar = []
        for row in tablo:
            try:
                tarih = pd.Timestamp(row["observation_date"]).date()
                if tarih > pd.Timestamp(snapshot_date).date():
                    continue
                dgs2 = float(row["DGS2"])
                dgs10 = float(row["DGS10"])
            except (KeyError, TypeError, ValueError):
                continue
            satirlar.append((tarih.isoformat(), dgs2, dgs10))
        return satirlar[-2:]


def _fred_son_kapanislar(seri_ids, snapshot_date):
    """FRED anahtarsız CSV'sinden verilen serilerin son iki ortak gözlemi."""
    import csv
    import io
    import urllib.request
    import pandas as pd
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + ",".join(seri_ids)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as yanit:
        tablo = csv.DictReader(io.StringIO(yanit.read().decode("utf-8")))
        satirlar = []
        for row in tablo:
            try:
                tarih = pd.Timestamp(row["observation_date"]).date()
                if tarih > pd.Timestamp(snapshot_date).date():
                    continue
                degerler = [float(row[s]) for s in seri_ids]
            except (KeyError, TypeError, ValueError):
                continue
            satirlar.append((tarih.isoformat(), *degerler))
        return satirlar[-2:]


def _gram_altin_fiyati(ons_usd, usdtry):
    """Ons altin (USD) + USD/TRY -> TL/gram. 1 troy unce = 31.1034768 gram."""
    return ons_usd * usdtry / 31.1034768


def piyasa_serileri_ce(snapshot_date):
    """Akşam piyasa snapshot'ını gerçekten yayınlanan serilerle üretir."""
    import borsapy as bp
    import pandas as pd
    import logging as _logging
    kayitlar = []
    for symbol, kod, ad, birim, kategori in makro_katalog.PIYASA_SERILERI:
        try:
            satirlar = _yf_son_kapanislar(symbol, snapshot_date)
            if len(satirlar) < 2:
                continue
            (_onceki_tarih, onceki), (son_tarih, son) = satirlar[-2:]
            kayitlar.append({
                "symbol": symbol, "indicator": kod, "label": ad,
                "value": round(son, 6), "previous": round(onceki, 6),
                "change": round((son / onceki - 1) * 100, 4)
                           if onceki else None,
                "unit": birim, "period": son_tarih, "category": kategori,
                "source": "Yahoo Finance", "status": "close",
            })
        except Exception as exc:
            _logging.getLogger("makro-snapshot").warning(
                "Piyasa serisi %s alinamadi: %s", symbol, exc)

    # Altın/TL doğrudan Yahoo sembolü yok; USD/ons x USD/TRY türetilir.
    # (Eski hata: 1000.0 carpani gram fiyatini milyon katina sistiriyordu.)
    try:
        altin = next(r for r in kayitlar if r["indicator"] == "gold_usd")
        usdtry = next(r for r in kayitlar if r["indicator"] == "usdtry")
        gram = _gram_altin_fiyati(altin["value"], usdtry["value"])
        onceki_gram = _gram_altin_fiyati(altin["previous"], usdtry["previous"])
        kayitlar.append({
            "symbol": "GC=F*USDTRY=X", "indicator": "gold_try",
            "label": "Gram Altın (türetilmiş)", "value": round(gram, 4),
            "previous": round(onceki_gram, 4),
            "change": round((gram / onceki_gram - 1) * 100, 4),
            "unit": "TL/gram", "period": altin["period"], "category": "emtia",
            "source": "Yahoo Finance (türetilmiş)", "status": "derived",
        })
    except Exception:
        pass

    try:
        fred = _fred_son_tahvil_getirileri(snapshot_date)
        if len(fred) >= 2:
            (_prev_date, prev2, prev10) = fred[-2]
            last_date, last2, last10 = fred[-1]
            for kod, ad, deger, onceki in (
                ("ust2y", "ABD 2 Yıllık Tahvil", last2, prev2),
                ("ust10y", "ABD 10 Yıllık Tahvil", last10, prev10)):
                kayitlar.append({
                    "symbol": kod.upper(), "indicator": kod, "label": ad,
                    "value": round(deger, 4), "previous": round(onceki, 4),
                    "change": round(deger - onceki, 4), "unit": "%",
                    "period": last_date, "category": "faiz",
                    "source": "FRED", "status": "close",
                })
    except Exception as exc:
        _logging.getLogger("makro-snapshot").warning(
            "FRED tahvil getirileri alinamadi: %s", exc)

    # FRED kredi marjlari (OAS): investment grade + yüksek getirili.
    try:
        marjlar = _fred_son_kapanislar(
            ("BAMLC0A0CM", "BAMLH0A0HYM2"), snapshot_date)
        if len(marjlar) >= 2:
            (_, mprev0, mprev1) = marjlar[-2]
            mdate, m0, m1 = marjlar[-1]
            for kod, ad, deger, onceki in (
                ("corp_oas", "Şirket Tahvili Marjı", m0, mprev0),
                ("hy_oas", "Yüksek Getirili Tahvil Marjı", m1, mprev1),
            ):
                kayitlar.append({
                    "symbol": kod.upper(), "indicator": kod, "label": ad,
                    "value": round(deger, 4), "previous": round(onceki, 4),
                    "change": round(deger - onceki, 4), "unit": "%",
                    "period": mdate, "category": "küresel risk",
                    "source": "FRED", "status": "close",
                })
    except Exception as exc:
        _logging.getLogger("makro-snapshot").warning(
            "FRED kredi marjlari alinamadi: %s", exc)

    for symbol, kod, ad, birim in (
        ("XU030", "bist30", "BIST 30", "puan"),
        ("XU100", "bist100", "BIST 100", "puan"),
    ):
        try:
            seri = bp.index(symbol).history(period="3mo")
            closes = seri["Close"].astype(float).dropna()
            rows = [(pd.Timestamp(idx).date().isoformat(), float(v))
                    for idx, v in closes.items()
                    if pd.Timestamp(idx).date() <= pd.Timestamp(snapshot_date).date()]
            if len(rows) < 2:
                continue
            (_, onceki), (tarih, son) = rows[-2:]
            kayitlar.append({
                "symbol": symbol, "indicator": kod, "label": ad,
                "value": round(son, 4), "previous": round(onceki, 4),
                "change": round((son / onceki - 1) * 100, 4) if onceki else None,
                "unit": birim, "period": tarih, "category": "BIST",
                "source": "Borsapy", "status": "close",
            })
        except Exception as exc:
            _logging.getLogger("makro-snapshot").warning(
                "%s alinamadi: %s", symbol, exc)
    return kayitlar


def master_cio_agent(state: AgentState):
    logger.info("[Bas Analist] Rapor sentezleniyor...")
    print("[Bas Analist] Rapor sentezleniyor...", flush=True)
    gecmis_ozetler = load_recent("summaries", gun=14)
    hafiza_metni = ""
    if gecmis_ozetler:
        hafiza_metni = "\n[GECMIS GUNLERIN ANALIZ OZETLERI - HAFIZA]:\n"
        for g in gecmis_ozetler:
            hafiza_metni += f"-- {g['date']}: {g['data'].get('ozet', '')}\n"

    # Tarih ve endeks seviyeleri kod tarafindan hesaplanir; LLM yalnizca bu
    # kesin rakamlari kullanir. Veri cekilemezse eski "tarih yazma" yasaği
    # devrede kalir (yanlis tarih yayinlama riskine karsi).
    piyasa_blogu = piyasa_verisi_metni()
    piyasa_bolumu = (f"\n[BUGUNUN TARIHI VE PIYASA VERILERI - KESIN RAKAMLAR; "
                     f"tarih, gun adi, seviye ve yuzdeleri YALNIZCA buradan al]:\n"
                     f"{piyasa_blogu}\n") if piyasa_blogu else ""
    # Tek dev prompt yerine bolum bolum uretim: her bolumun kendi talimati ve
    # SADECE ilgili veri bloklari vardir (asagida RAPOR_BOLUMLERI + veri_bloklari).


    # (Eski 30k-tokenlik tek dev prompt kaldirildi; bolum bolum uretim asagida.)

    # Gunun sinyal tablolari (master_cio calismadan once taze taramalar alinir)
    try:
        t_satirlar = teknik_tarama_yap()
        b_satirlar = borsapy_analiz_yap()
    except Exception as e:
        logger.warning("[Bas Analist] sinyal taramalari alinamadi: %s", e)
        t_satirlar, b_satirlar = [], []
    sinyaller = ""
    if t_satirlar:
        sinyaller += "\n[TEKNIK TARAMA SINYALLERI - BUGUN]\n" + "\n".join(
            f"{s['hisse']} ({HISSE_ADLARI.get(s['hisse'], s['hisse'])}, {s['sektor']}): son {s['son']} TL, gunluk {_tyy(s['gunluk'])}, 60g {_tyy1(s['deg60'])}, "
            f"kisa={s['kisa']} orta={s['orta']} uzun={s['uzun']}, WT={s['wt']}, kanal %{s['konum']:.0f}, "
            f"r={s['r']:.2f}, genel={s['genel']}"
            for s in t_satirlar
        )
    if b_satirlar:
        sinyaller += "\n\n[TRADINGVIEW OSILATOR OYLERI - BUGUN]\n" + "\n".join(
            f"{s['hisse']} ({HISSE_ADLARI.get(s['hisse'], s['hisse'])}): oneri={s['oneri']} (al={s['al']}/sat={s['sat']}/notr={s['notr']}), RSI={s['rsi']}, "
            f"MACD={s['macd']}, StochK={s['stoch']}, CCI20={s['cci']}, ADX={s['adx']}"
            for s in b_satirlar
        )
    # Makro gercekler onceki aksam snapshot'indan tek cerceve olarak gelir.
    # Snapshot eksik/gecersizse bu fonksiyon bilerek durur; canli fallback yoktur.
    snapshot = makro_snapshot_cek()
    makro_cerceve = ("[MAKRO GEREKLER]\n" + makro_veri.frame_text(snapshot)
                     + "\n\n" + MAKRO_AKTARIM_KILAVUZU)

    # ---- BOLUM BOLUM URETIM ("bolum yazarlari + bas editor" modeli) ----
    # Tek modelden tek dev metin (30k input + 10k+ output) hem AMD gateway'ini
    # zorluyor hem 8k cikti limitinde kesilmeye yol aciyor. Yerine: once kucuk
    # bir ISKELET cagrisi (gunun plani), sonra her bolum SADECE ilgili veri
    # bloklariyla ve rotasyonun siradaki saglayicisindan yazilir; cikti bolum
    # basina ~1-2k token kalir, kesilme sorunu kokten biter.
    veri_bloklari = {
        "piyasa": piyasa_bolumu,
        "hafiza": hafiza_metni,
        "haber": f"\n[GÜNÜN HABERLERİ]:\n{state['news_data']}\n",
        "teknik": f"\n[TEKNİK VERİLER VE HİSSE FİYATLARI]:\n{state['tech_data']}\n",
        "temel": f"\n[TEMEL / FİNANSAL VERİLER]:\n{state['fundamental_data']}\n",
        "makro": makro_cerceve,
        "sinyal": sinyaller,
    }

    ortak_kurallar = (
        "- Metinde köşeli parantezli [...] yer tutucu veya iç not kullanma.\n"
        '- Kimlik satırı YAZMA: "Hedge-Fund", "Direktör", "Portföy Yöneticisi", "Analist:", '
        '"Yayıncı:", "Hazırlayan:", "Tarih:" gibi kişi/kurum/unvan ifadeleri geçmeyecek.\n'
        "- Tarih, gün adı, endeks seviyeleri ve yüzdeleri YALNIZCA sana verilen "
        "[BUGUNUN TARIHI VE PIYASA VERILERI] bloğundan AYNEN alınır; kendi hafızandan tarih, "
        "gün adı veya rakam üretme.\n"
        "- TÜM metinde doğru Türkçe karakterler kullan (ç, ğ, ı, i, ö, ş, ü); "
        "aşağıdaki [TÜRKÇE DİL KURALLARI] bloğuna uy.\n"
        '- Şirket adlarını YALNIZCA verilerde hisse kodunun yanında verilen resmi adla kullan '
        '(örn. YKBNK kodunun adı "Yapı Kredi"dir).\n'
        "- Makro göstergeleri yalnızca [MAKRO GEREKLER] bloğu verilmişse oradaki değerlerle an; "
        "blok yoksa makro sayısı YAZMA.\n"
        '- Tablodan sonra "(Not: ...)" biçiminde dipnot/uyarı cümlesi EKLEME.\n\n'
        + VERI_DAYANAK_ENVANTERI + "\n\n" + PROFESYONEL_YAZIM_KURALLARI
        + "\n\n" + TURKCE_DIL_KURALLARI
    )

    iskelet_prompt = (
        "Sen BIST 30 günlük raporu yazan bir baş analistsin. Aşağıdaki piyasa ve sinyal "
        "verilerine bakarak bugünkü raporun PLANINI çıkar. ÇIKTI madde madde olsun, en fazla "
        "250 kelime, yorum değil plan:\n"
        "1) Günün teması (1-2 cümle).\n"
        "2) Öne çıkacak 4-6 hisse ve nedenleri (kod + 1 cümle).\n"
        "3) Şu bölümlerin her biri için vurgulanacak 1-2 somut nokta: Piyasa Okuması; Makro "
        "Görünüm; Teknik Analiz; Temel Analiz; Risk ve Senaryolar; Model Portföy.\n\n"
        + veri_bloklari.get("piyasa", "") + "\n" + veri_bloklari.get("sinyal", "")
    )
    iskelet = llm_call(iskelet_prompt, max_deneme=4)
    if not iskelet or iskelet.startswith("(LLM hizmetine ulaşılamadı"):
        iskelet = "(İskelet üretilemedi; bölümü doğrudan veri bloklarından yaz.)"
    logger.info("[Bas Analist] iskelet alindi (%d karakter).", len(iskelet))

    rapor_bolumleri = [
        {"no": 2, "baslik": "Piyasa Okuması ve Aktarım Mekanizması",
         "veri": ("piyasa", "hafiza"),
         "talimat": (
             "Bu bölüm günün piyasa verisinin ne anlama geldiğini aktarım zinciriyle kurar: "
             "veri → neden → mekanizma → sektör etkisi → hisse etkisi → risk. İLK cümle tarih ve "
             "endeks verisiyle açılır; örnek kalıp: \"<tarih>, saat <HH:MM> itibarıyla — BIST 30 "
             "(XU030) son kapanış <son kapanış>; bir önceki kapanış <önceki kapanış> (günlük "
             "%<değişim>); dolar bazında günlük performans %<değişim>.\" Bu bölümde YENİ RAKAM "
             "ÜRETME; yalnızca verilen bloklardaki rakamlara atıf yap. 2-3 paragraf.")},
        {"no": 3, "baslik": "Makro Görünüm ve Haber Akışı",
         "veri": ("haber", "makro"),
         "talimat": ("Haber akışının ve makro verilerin BIST 30 şirketlerine yansımaları; enflasyon, "
                     "kur ve faiz sarmalının yatırımcı psikolojisine etkisi. Her paragrafta önce "
                     "gözlem, sonra yorum. 3-4 paragraf.")},
        {"no": 4, "baslik": "Teknik Analiz — Öne Çıkan Hisseler",
         "veri": ("teknik", "sinyal"),
         "talimat": ("En çok ayrışan, hacim kazanan veya direnç/destek noktalarını test eden lider "
                     "hisselerin teknik anatomisi; sinyal verilerindeki genel sinyalleri ve osilatör "
                     "değerlerini kullan. 3-4 paragraf.")},
        {"no": 5, "baslik": "Temel Analiz — Şirket Değerlendirmesi",
         "veri": ("temel",),
         "talimat": ("Temel veriler ışığında şirketlerin karlılık, bilanço yapıları ve rasyo bazlı "
                     "öne çıkan detayları. 2-4 paragraf.")},
        {"no": 6, "baslik": "Risk Yönetimi ve Senaryolar",
         "veri": ("piyasa", "sinyal", "hafiza"),
         "talimat": ("Kısa vadeli olası aşağı/yukarı yönlü senaryolar ve portföyü koruma kalkanları. "
                     "Buradaki nakit/likidite önerisi ile 7. bölümdeki NAKİT satırının ağırlığı "
                     "ÇELİŞMEMELİ. 2-3 paragraf.")},
        {"no": 7, "baslik": "Önerilen Model Portföy",
         "veri": ("sinyal", "teknik"),
         "talimat": (
             "Sinyal ve analizlere DAYANARAK somut bir model portföyü TABLOSU oluştur. Sütunlar:\n\n"
             "| Hisse | Sektör | Ağırlık (%) | İşlem | Baz Senaryo | İyimser Senaryo | Geçersizlik Koşulu | Gerekçe |\n"
             "|-------|--------|-------------|-------|-------------|-----------------|--------------------|---------|\n\n"
             "Tablo kuralları: En fazla 8 hisse pozisyonu + bir \"NAKİT\" satırı; ağırlıklar %100'ü "
             "tamamlamalı (nakit dahil). Sadece AL/GÜÇLÜ AL sinyali veren ve gerekçesi verilerle "
             "desteklenen hisseleri seç; ağırlığı sinyal gücü, Pearson (r) ve kanal konumuna göre "
             "belirle. \"Giriş bölgesi / hedef / stop\" gibi emir dili KULLANMA; koşullu senaryo dili "
             "kullan: Baz Senaryo = mevcut verinin işaret ettiği en olası patika, İyimser Senaryo = "
             "görünümü güçlendiren somut koşul, Geçersizlik Koşulu = senaryoyu çürüten somut gelişme. "
             "Seviyeleri SADECE sağlanan gerçek fiyatlardan türet; dışarıdan veri ekleme. Tablodan "
             "önce 1 kısa giriş paragrafı yaz; tablodan sonra dipnot EKLEME.")},
    ]

    bolum_metinleri = []
    basarisiz_bolumler = []

    # ---- P0-(iii) 2026-11-04: portfoy tablosu yapisal denetimi (architect
    # S5). 7. bolumun model ciktisi her denemede bu denetimden gecer: evren
    # disi/kirilamayan aktif adi, gecersiz agirlik ve 50-150 disi toplam HER
    # denemede reddedilir (STRICT); toplam 100±0,5 disi sapmasi veya tablonun
    # hic ayristirilamamasi ilk 3 denemede reddedilip 4+ denemede uyariyla
    # kabul edilir (son denemede tolerans; mevcut satir denetimi + CI
    # rapor denetimi arkada kaliyor). NAKIT satiri toplama dahildir; NAKIT
    # olmasi tek basina zorunlu tutulmaz (toplam kurali yeterli).
    def _portfoy_tablo_ayristir(icerik):
        """'|'-baslayan satirlardan portfoy tablosunu ayristirir.

        Donus: (satirlar, tam_parse) — satirlar [(kod_hucre, agirlik_float),
        ...]; ayraç (|---|) sonrasi veri satirlari, 3. kolon "Ağırlık (%)"
        (8-kolon sablonu, bot.py'daki tablo talimatinda sabit), "%12" /
        "12%" / "%12,5" biçimleri okunur. Tablo/ayraç hiç yoksa (None, False);
        bir agirlik hucresi sayisal degilse (satirlar, False) — yumusak yol.
        """
        satirlar, ayraz_gecti, tam_parse = [], False, True
        for satir in icerik.splitlines():
            k = satir.strip()
            if not k.startswith("|"):
                continue
            hucreler = [c.strip() for c in k.strip("|").split("|")]
            if (hucreler and any(hucreler) and all(
                    re.fullmatch(r":?-+:?", c) for c in hucreler if c)):
                ayraz_gecti = True
                continue
            if not ayraz_gecti:
                continue  # ayraçtan önceki baslik satiri
            if len(hucreler) < 3:
                tam_parse = False
                continue
            m = re.search(r"-?\d+(?:[.,]\d+)?", hucreler[2] or "")
            if m is None:
                tam_parse = False
                continue
            satirlar.append((hucreler[0],
                             float(m.group(0).replace(",", "."))))
        if not ayraz_gecti or not satirlar:
            return None, False
        return satirlar, tam_parse

    def _portfoy_kontrol(icerik):
        """llm_call tamamlık callback'i (TEK arg; mevcut 3 lambda gibi).

        Deneme sayaci kapatma-degiskeniyle (dict box) tutulur; her bolum
        dongusunde sifirlanir (asagida _portfoy_deneme = {"n": 0}).
        """
        _portfoy_deneme["n"] += 1
        deneme_no = _portfoy_deneme["n"]
        satirlar, tam_parse = _portfoy_tablo_ayristir(icerik)
        if satirlar is None or not tam_parse:
            if deneme_no >= 4:
                logger.warning(
                    "[Bas Analist] portfoy tablosu %d. denemede hala "
                    "ayristirilamiyor; uyariyla kabul ediliyor (satir "
                    "denetimi + CI rapor denetimi arkada).", deneme_no)
                return True
            logger.warning(
                "[Bas Analist] portfoy tablosu ayristirilamadi (deneme %d); "
                "reddedildi, siradaki model denenecek.", deneme_no)
            return False
        evren = {str(k).upper() for k in (state.get("tech_prices") or {})}
        evren.update(h.upper() for h in HISSELER)
        hisse_adedi, toplam = 0, 0.0
        for kod_hucre, agirlik in satirlar:
            toplam += agirlik
            kod_norm = str(kod_hucre).upper()
            # STRICT: agirlik pozitif olmali
            if agirlik <= 0:
                logger.warning(
                    "[Bas Analist] portfoy satiri gecersiz agirlik iceriyor "
                    "('%s': %s); reddedildi.", kod_hucre, agirlik)
                return False
            if str(kod_norm).startswith("NAK"):
                continue  # NAKIT satiri: evren denetimi disinda
            hisse_adedi += 1
            # STRICT: evren disi aktif adi (evren bos ise denetim atlanir —
            # fail-open; fiyat verisi hic gelmedigi gun kilitleme olmasin)
            if evren and not any(k in kod_norm for k in evren):
                logger.warning(
                    "[Bas Analist] portfoy satiri evren disi aktif iceriyor "
                    "('%s'); reddedildi.", kod_hucre)
                return False
        # STRICT: en fazla 8 hisse + toplam 50-150 bandi
        if hisse_adedi > 8:
            logger.warning(
                "[Bas Analist] portfoy tablosunda %d hisse satiri var (>8); "
                "reddedildi.", hisse_adedi)
            return False
        if toplam < 50 or toplam > 150:
            logger.warning(
                "[Bas Analist] portfoy agirlik toplami %.1f (50-150 disi); "
                "reddedildi.", toplam)
            return False
        # YUMUSAK: toplam 100±0,5 disi (±5 bandi dahil, strict sinirlar
        # icindeki tum sapmalar) -> ilk 3 denemede reddet, 4+ denemede kabul.
        if abs(toplam - 100.0) > 0.5:
            if deneme_no >= 4:
                logger.warning(
                    "[Bas Analist] portfoy agirlik toplami %.1f (100±0,5 "
                    "disi) %d. denemede uyariyla kabul ediliyor (S5 son-"
                    "deneme toleransi).", toplam, deneme_no)
                return True
            logger.warning(
                "[Bas Analist] portfoy agirlik toplami %.1f (100±0,5 disi, "
                "deneme %d); reddedildi, siradaki model denenecek.",
                toplam, deneme_no)
            return False
        return True

    for bolum in rapor_bolumleri:
        bloklar = "\n".join(veri_bloklari.get(k, "") for k in bolum["veri"] if veri_bloklari.get(k))
        bolum_prompt = (
            "Sen Türkiye piyasalarında uzmanlaşmış bağımsız bir finansal analist yapay zekâsısın "
            "(gerçek bir kişi veya kurum değilsin). Günlük BIST 30 raporunun TEK BİR bölümünü "
            "yazacaksın; diğer bölümler başka yazarlarda, raporun genel planı aşağıda.\n\n"
            f"[RAPORUN PLANI - İSKELET]:\n{iskelet}\n\n"
            f"{bloklar}\n\n"
            f"GÖREV: Raporun \"{bolum['no']}. {bolum['baslik']}\" bölümünü yaz.\n"
            f"{bolum['talimat']}\n\n"
            "BİÇİM KURALLARI (zorunlu):\n" + ortak_kurallar + "\n\n"
            "Kurallar: Asla uydurma veri veya rakam ekleme; yalnızca sağlanan gerçek verileri baz al. "
            "ÇIKTI YALNIZCA bu bölümün gövde metni olsun: bölüm başlığını (## ile) YAZMA — sistem "
            "ekler; diğer bölümleri yazma; giriş/kapanış paragrafı ekleme."
        )
        # Portfoy bolumu (7): yapisal tablo denetimi callback ile her denemede
        # uygulanir; sayac her bolumde sifirlanir. max_deneme acikca 6
        # gecilir — yumusak kuralin "4+ denemede tolerans"i icin yeterli
        # deneme butcesi garanti olsun (architect S5).
        _portfoy_deneme = {"n": 0}
        _bolum_deneme = {"n": 0}
        _tablo_bolumu = "| Hisse |" in bolum.get("talimat", "")

        def _bolum_dogrula(icerik):
            """Bolum denemesi: portfoy tablosu + Turkce kalite kapisi.

            2026-11-25: gunluk rapor yolu Turkce kalite kapisindan gecmiyordu
            (derin analiz ve makro geciyordu); "elimmizde", "sinyol" gibi
            hatalar bu yuzden gunluk sayfalara ulasabiliyordu. Kalite kapisi
            YUMUSAK: 4. denemeden sonra hata olsa da bolum kabul edilir —
            eksik bolum, kucuk bir imla hatasindan daha agir bir kayiptir.
            """
            _bolum_deneme["n"] += 1
            if _tablo_bolumu and not _portfoy_kontrol(icerik):
                return False
            kalite = _turkce_kalite_eksik_mi(icerik)
            if not kalite:
                return True
            if _bolum_deneme["n"] >= 4:
                logger.warning(
                    "[Bas Analist] %d. bolum %d. denemede hala %s; "
                    "uyariyla kabul ediliyor.", bolum["no"],
                    _bolum_deneme["n"], kalite)
                return True
            logger.warning(
                "[Bas Analist] %d. bolum %s; siradaki model denenecek.",
                bolum["no"], kalite)
            return False

        metin = llm_call(bolum_prompt, max_deneme=6, dogrulama=_bolum_dogrula)
        if not metin or metin.startswith("(LLM hizmetine ulaşılamadı"):
            logger.warning("[Bas Analist] %d. bolum uretilemedi; atlandi.", bolum["no"])
            basarisiz_bolumler.append(bolum["baslik"])
            continue
        # Tamamlık denetimi: cok kisa govde veya yarım tablo — 5 Ekim 2026'da
        # 7. bolum token limitine takilip tablo ortasinda kesilmisti.
        if len(metin.strip()) < 200:
            logger.warning("[Bas Analist] %d. bolum cok kisa geldi (%d karakter); atlandi.",
                           bolum["no"], len(metin.strip()))
            basarisiz_bolumler.append(bolum["baslik"] + " (cok kisa)")
            continue
        if "| Hisse |" in bolum.get("talimat", ""):
            tablo_satirlari = [s for s in metin.splitlines() if s.strip().startswith("|")]
            if len(tablo_satirlari) < 4:  # baslik + ayraç + en az 2 pozisyon
                logger.warning("[Bas Analist] %d. bolum tablosu yarim (%d satir); atlandi.",
                               bolum["no"], len(tablo_satirlari))
                basarisiz_bolumler.append(bolum["baslik"] + " (tablo yarim)")
                continue
        bolum_metinleri.append(f"## {bolum['no']}. {bolum['baslik']}\n\n{metin.strip()}")

    if not bolum_metinleri:
        logger.warning("LLM'e ulaşılamadi, kısmi ham rapor döndürülüyor.")
        fallback_report = "GUNLUK RAPOR (LLM KULLANILAMADI)\n\n"
        fallback_report += "HABERLER:\n" + state.get('news_data', '') + "\n\n"
        fallback_report += "TEKNIK VE FIYATLAR:\n" + state.get('tech_data', '') + "\n\n"
        fallback_report += "TEMEL/FINANSAL:\n" + state.get('fundamental_data', '') + "\n\n"
        fallback_report += "(LLM'e ulaşılamadığı için rapor otomatik olarak bu ham verilerin birleşimidir.)"
        return {"final_report": fallback_report}

    if basarisiz_bolumler:
        logger.warning("[Bas Analist] uretilemeyen bolumler: %s", ", ".join(basarisiz_bolumler))
    rapor = "\n\n".join(bolum_metinleri)

    # Yayin onesi otomatik temizlik: uydurulmus tarih/yayinci satirlari,
    # koseli parantezli yer tutucular, eksik h2 yapisi, ASCII Turkce...
    response = rapor_son_islem(rapor)
    # 2026-11-04 (P0, architect REVISE i): gunluk rapor yoluna da ret esigi
    # baglandi — derin/makro yollarindaki desenin aynisi: cok uydurma iceren
    # metin None doner; tum denemeler tersse en az duzeltmeli aday "dusuk
    # guvenilirlik" rozetiyle son care yayini (UYDURMA_ESIGI*2), o da yoksa
    # istisna → daily.yml 3 denemelik dongu + hata bildirimi devreye girer.
    en_iyi = {}
    response = _metin_dogrula_ve_kaydet(
        response, " / gunluk rapor", snapshot=snapshot,
        uydurma_esigi=UYDURMA_ESIGI, en_iyi=en_iyi,
        sinyaller=_bugunun_sinyalleri())
    if response is None:
        son_care_esik = UYDURMA_ESIGI * 2
        if en_iyi and en_iyi.get("adet", 10 ** 9) <= son_care_esik:
            uyari = ("> ⚠️ **Düşük güvenilirlik sürümü:** Bu sayfa, üretim denemelerinin tamamı "
                     f"kalite eşiğine takıldığı için en az düzeltme gerektiren adaydan "
                     f"({en_iyi['adet']} düzeltme ile) yayınlanmıştır. Sayılar otomatik düzeltildi "
                     "ama **doğrulanmadı**: düzeltme sayısı eşiğin üzerinde olduğu için metin kalite "
                     "kapısından geçemedi. Tablolarla çapraz kontrol edin.\n\n")
            return {"final_report": uyari + en_iyi["metin"]}
        raise RuntimeError("Gunluk rapor dogrulama esigini gecemedi (UYDURMA_ESIGI=%s); "
                           "CI deneme dongusu tekrar uretim yapacak." % UYDURMA_ESIGI)
    return {"final_report": response}


# ---------- OZET AJANI (hafiza indeksleme) ----------
def summary_agent(state: AgentState):
    """Gunun raporunu kisa bir ozete donusturup data/summaries/ altina indeksler.
       Boylece ertesi gunler bu ozetleri okuyarak gecmisi hatirlar."""
    logger.info("[Ozet Ajani] Gunun analizi hafizaya indeksleniyor...")
    print("[Ozet Ajani] Gunun analizi hafizaya indeksleniyor...", flush=True)
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    rapor = state.get("final_report", "")
    if not rapor:
        return {}
    prompt = f"""
   Asagidaki gunluk BIST 30 yatirim raporunu, ileride hafiza olarak kullanilmak uzere 5-8 maddelik kisa bir ozete indir.
   Piyasa yonu, one cikan hisseler, portfoy onerisi (yuzdeler) ve temel riskleri mutlaka icersin. Turkce yaz.

   [RAPOR]:
   {rapor[:6000]}
   """
    # Ozet kucuk bir cagri oldugu icin once ucretsiz yedekler (Groq ->
    # NVIDIA -> OpenRouter) kullanilir; boylece ana rapor icin AMD'nin
    # gunluk kotasini tuketmez.
    ozet = llm_call(prompt, sirasi=("MISTRAL", "YEDEK", "NVID", "OR", "AMD"))
    save_daily("summaries", bugun, {"ozet": ozet})
    return {}


# ---------- DENEME PORTFOYU TAKIBI (Kiyaslamali) ----------
PORTFOLYO_DOSYASI = "portfolio.json"
BASLANGIC_SERMAYE = 100000.0

# Portfoy sayfalarindaki ortak aciklama notu: veri kesitini kullaniciya net anlatsin
# ("Guncel" fiyatlar aslinda bir onceki islem gununun kapanisidir; gunluk %0'lik
# hafta sonu/tatil kayitlari bu yuzden normaldir).
PORTFOY_NOTU = ("Portföy hafta içi her sabah otomatik olarak, bir önceki işlem gününün kapanış fiyatlarıyla "
                "güncellenir; hafta sonu ve tatil günlerinde değer değişmez. Canlı fiyatlar için "
                "üstteki fiyat şeridine bakınız. Getiri, başlangıçta eşit dağıtılan 100.000 TL'nin güncel "
                "değerine göre hesaplanır; tablodaki tekil hisse yüzdelerinin basit ortalaması değildir. "
                "Karşılaştırma çizgileri (altın/dolar/mevduat/endeks/enflasyon) da aynı 100.000 TL "
                "tabanına normalize edilmiştir. Getiri dönemi portföyün başlangıç tarihidir (yıl başı değildir); "
                "ilk gün de aynı kapanış fiyatlarıyla değerlendiği için ilk kayıt 100.000,00 TL'den birkaç lira "
                "sapabilir (örn. 100.013 TL). Temettüler ex-tarihinde net (stopaj %15 sonrası) nakit olarak "
                "portföy değerine eklenir.")


def load_portfolio():
    if os.path.exists(PORTFOLYO_DOSYASI):
        try:
            with open(PORTFOLYO_DOSYASI, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return None


def save_portfolio(data):
    with open(PORTFOLYO_DOSYASI, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ---------- Kurumsal aksiyonlar (2026-11-08) ----------
# Portföy artık temettüyü NET nakit olarak ve bedelsiz/bölünmeyi fiyat-çarpanıyla
# işler. Veri kaynağı, Temettü Merkezi'nin de kullandığı
# data/temettu/seriler/<KOD>.json (temettu_cek.py çıktısı) — tek kaynak, iki
# sayfa tutarlı. Not: temettu_cek, bedelli (RightsIssue) oranını bedelsiz
# çarpanına karıştırır; bedelli gerçekleşirse ayrıştırılmalı (dönemde yok).
TEMETTU_STOPAJ = 0.15  # kâr payı stopajı: 2020 öncesi %15, 2020-2023 %10
# (7244 sayılı Kanun), 22.12.2024 sonrası dağıtımlarda %15 (9286 sayılı CB
# Kararı, RG 22.12.2024). Deneme portföyü 2026-09-06'dan beri koştuğu için
# tüm dağıtımlar eşik sonrasıdır → tek sabit yeterli; üç kademeli geçmiş
# hesabı temettu-kaynak/hesap.js (STOPAJ_ESKI/ORTA/YENI) yürütür.


def _kurumsal_aksiyonlar(kodlar):
    """{kod: {"temettu": [(iso_tarih, brut_tutar)], "bedelsiz": [(iso_tarih, carpan)]}} döndürür.

    Kodun veri dosyası yoksa/okunamazsa boş listeler gelir (fail-open):
    temettu_cek.py koşmadan portföy önceki davranışla devam eder."""
    aksiyonlar = {}
    for kod in kodlar:
        kayit = {"temettu": [], "bedelsiz": []}
        try:
            with open(f"data/temettu/seriler/{kod}.json", encoding="utf-8") as f:
                veri = json.load(f)
            kayit["temettu"] = [(str(t), float(x)) for t, x in veri.get("temettu", [])]
            kayit["bedelsiz"] = [(str(t), float(c)) for t, c in veri.get("bedelsiz", [])]
        except (OSError, ValueError, TypeError):
            pass
        aksiyonlar[kod] = kayit
    return aksiyonlar


def _temettu_nakit(aksiyon, adet, tarih_siniri, baslangic):
    """Ex-tarihi (baslangic, tarih_siniri] aralığında gelen temettülerin NET
    (stopaj sonrası) nakdini döndürür. baslangic = portföy başlangıç tarihi:
    ondan önceki temettüler seride 2008'den beri durur ve o periodda hisse
    henüz portföyde değildir. Lot sayısı adet'tir; ex-tarihinden ÖNCE gelen
    bedelsiz çarpanları lot sayısını çoğalttığından tutar o çarpanla ölçeklenir
    (çarpanlar adetlere işlenmez — fiyat-çarpanı düzeni)."""
    nakit = 0.0
    for t, tutar in aksiyon.get("temettu", []):
        if baslangic < str(t) <= tarih_siniri:
            onceki_carpanlar = 1.0
            for tb, cb in aksiyon.get("bedelsiz", []):
                if baslangic < str(tb) < str(t):
                    onceki_carpanlar *= cb
            nakit += tutar * (1 - TEMETTU_STOPAJ) * adet * onceki_carpanlar
    return nakit


def _gecmis_carpan(aksiyon, tarih, baslangic):
    """(baslangic, tarih] aralığındaki bedelsiz/bölünme çarpanlarının çarpımı.

    Adetler portfolio.json'da ASLA güncellenmez; geçmiş fiyat bugünkü lotla
    değerlenirken olaylarla yukarı taşınır (değer = adet × fiyat × çarpan).
    Böylece ex-gününde fiyat m oranıyla düşerken portföy değeri süreklilik
    korur; aralıkta olay yoksa çarpan 1'dir ve davranış eskisi gibidir.
    baslangic alt sınırı şart: alımdan ÖNCEki bölünmeler zaten alım fiyatına
    işlenmiştir, tekrar sayılırsa değer şişer.
    Sınır notu: hisse portföye başlangıçtan SONRA girdiyse (sepet değişimi)
    başlangıç-çarpanı o hisse için erken başlar — dönemde olay yok; ilk
    olayda hisse başına katılım tarihiyle sınırlandırılmalı."""
    carpan = 1.0
    for t, c in aksiyon.get("bedelsiz", []):
        if baslangic < str(t) <= tarih:
            carpan *= c
    return carpan


def _benchmarks_cek():
    """Kiyaslama icin guncel USDTRY ve gram altin fiyatini birden fazla kaynaktan ceker.

    Donus: (usdtry, gram_altin, kaynak_aciklamasi); alinamayan degerler None doner,
    cagiran taraf son bilinen kur ile tamamlar. Actions runner'larinda Yahoo sik
    engellendigi icin tek kaynaga bagli kalmak yerine TCMB (USD) ve gold-api (ons)
    yedekleri kullanilir; hepsi basarisiz olursa portfoydaki son bilinen kur devreye girer.
    """
    usd = None
    gram = None
    kaynaklar = []
    try:
        import yfinance as yf
        # period 5 gunde + ffill/dropna: son gunun verisi henuz olusmamissa (NaN)
        # bir onceki gecerli deger kullanilir.
        df_bench = yf.download(["USDTRY=X", "GC=F"], period="5d", progress=False)["Close"]
        df_bench = df_bench.ffill().dropna(how="any")
        if not df_bench.empty and "USDTRY=X" in df_bench.columns and "GC=F" in df_bench.columns:
            usd = float(df_bench["USDTRY=X"].iloc[-1])
            ons = float(df_bench["GC=F"].iloc[-1])
            gram = (ons * usd) / 31.1035
            kaynaklar.append("yfinance")
    except Exception as e:
        logger.warning("[Uyari] yfinance kurlari cekilemedi: %s", e)

    if usd is None or gram is None:
        import urllib.request
        import xml.etree.ElementTree as ET
        if usd is None:
            try:
                with urllib.request.urlopen("https://www.tcmb.gov.tr/kurlar/today.xml", timeout=20) as r:
                    kok = ET.fromstring(r.read())
                for c in kok.findall("Currency"):
                    if (c.get("Kod") or c.get("CurrencyCode")) == "USD":
                        usd = float(c.findtext("ForexBuying"))
                        break
                if usd:
                    kaynaklar.append("TCMB(USD)")
            except Exception as e:
                logger.warning("[Uyari] TCMB kurlari cekilemedi: %s", e)
        if gram is None and usd:
            try:
                req = urllib.request.Request("https://api.gold-api.com/price/XAU", headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    ons = json.load(r).get("price")
                if ons:
                    gram = (float(ons) * usd) / 31.1035
                    kaynaklar.append("gold-api(ons)")
            except Exception as e:
                logger.warning("[Uyari] gold-api cekilemedi: %s", e)
    return usd, gram, ("+".join(kaynaklar) if kaynaklar else "yok")


def portfolio_agent(state: AgentState):
    logger.info("[Portfoy Ajani] Deneme portfoyu ve kiyaslamalar guncelleniyor...")
    print("[Portfoy Ajani] Deneme portfoyu ve kiyaslamalar guncelleniyor...", flush=True)

    fiyatlar = state.get("tech_prices") or {}
    if not fiyatlar:
        return {"final_report": state.get("final_report", "")}

    p = load_portfolio()
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    yillik_faiz = 0.45

    # Guncel USD ve Gram Altin fiyatlarini cok kaynakli cekelim; alinamazsa
    # portfoydaki son bilinen kur (o da yoksa varsayilan) kullanilir.
    guncel_usd, guncel_gold, kur_kaynagi = _benchmarks_cek()
    if guncel_usd is None or guncel_gold is None:
        son_kur = {}
        if p:
            for g in reversed(p.get("history", [])):
                if g.get("rates"):
                    son_kur = g["rates"]
                    break
            if not son_kur:
                son_kur = p.get("initial_benchmarks", {})
        if guncel_usd is None:
            guncel_usd = son_kur.get("USD") or 35.0
        if guncel_gold is None:
            guncel_gold = son_kur.get("GOLD") or 3000.0
        kur_kaynagi += "+son-bilinen"
    print(f"[Bilgi] Benchmark kurlari (kaynak: {kur_kaynagi}): USDTRY={guncel_usd}, gram altin={guncel_gold}", flush=True)

    if p is None:
        # Ilk gun: esit dagilimli portfoy kur ve baslangic kurlarini kaydet
        hisse_adedi = len(fiyatlar)
        pay = BASLANGIC_SERMAYE / hisse_adedi
        p = {
            "start_date": bugun,
            "initial_capital": BASLANGIC_SERMAYE,
            "initial_prices": {h: fiyatlar[h] for h in fiyatlar},
            "shares": {h: round(pay / fiyatlar[h], 2) for h in fiyatlar},
            "initial_benchmarks": {
                "USD": guncel_usd,
                "GOLD": guncel_gold
            },
            "history": [],
        }

    # Ayni gun tekrar calisilirsa son kaydi guncelle (uzerine yaz)
    if p["history"] and p["history"][-1]["date"] == bugun:
        p["history"].pop()

    # Hafta sonu (cumartesi/pazar) yeni kayit eklenmez: metodoloji 'hafta ici
    # her sabah guncellenir' diyor; hafta sonu kosusu canli/oglen fiyatıyla
    # yeni satir acip Pazar'a gercek degisim yazdiriyordu (25.10 denetim
    # bulgusu: 2026-10-11 Pazar satirinda -%0,13).
    if datetime.strptime(bugun, "%Y-%m-%d").weekday() >= 5:
        return {"portfoy_ozet": "Hafta sonu: portföy güncellenmedi (yalnızca işlem günlerinde değişir)."}

    # Son bilinen fiyatlar: bugun cesitli sebeplerle (kismi API yaniti, tatil gunu vb.)
    # fiyat gelmeyen hisseler 0 sayilip portfoy degeri sahte bir yokusa dusmesin;
    # bu hisseler icin gecmisten son gecerli fiyat kullanilir.
    son_fiyatlar = dict(p.get("initial_prices", {}))
    for g in p.get("history", []):
        son_fiyatlar.update({h: v for h, v in g.get("prices", {}).items()})
    guncel_fiyatlar = {h: fiyatlar.get(h, son_fiyatlar[h]) for h in p["shares"] if son_fiyatlar.get(h)}

    # Kurumsal aksiyonlar (2026-11-08): temettüler net nakit olarak değere
    # eklenir; bedelsiz/bölünme çarpanları adetlere işlenmez, fiyata yansır
    # (bkz. _gecmis_carpan). Olay yoksa çarpan 1, nakit 0 — davranış eskisi.
    aksiyonlar = _kurumsal_aksiyonlar(p["shares"].keys())
    temettu_nakit = sum(_temettu_nakit(aksiyonlar[h], p["shares"][h], bugun, p["start_date"])
                        for h in p["shares"])

    # Bugunku toplam (hisse degeri + temettu nakdi) ve yuzde
    toplam = sum(p["shares"][h] * guncel_fiyatlar[h] * _gecmis_carpan(aksiyonlar[h], bugun, p["start_date"])
                 for h in guncel_fiyatlar) + temettu_nakit
    yuzde = ((toplam - BASLANGIC_SERMAYE) / BASLANGIC_SERMAYE) * 100

    dun = p["history"][-1]["total"] if p["history"] else BASLANGIC_SERMAYE
    gunluk_yuzde = ((toplam - dun) / dun * 100) if dun else 0.0

    # Mevduat bilesik faiz hesabi
    baslangic_tarihi = datetime.strptime(p["start_date"], "%Y-%m-%d")
    simdiki_tarih = datetime.strptime(bugun, "%Y-%m-%d")
    gecen_gun = max(1, (simdiki_tarih - baslangic_tarihi).days)
    deposit_degeri = BASLANGIC_SERMAYE * ((1 + yillik_faiz / 365) ** gecen_gun)

    # Baslangictaki kur oranlarina gore bugunku USD ve Altin yatiriminin TL karsiligi
    ilk_usd_kuru = p.get("initial_benchmarks", {}).get("USD", guncel_usd)
    ilk_gold_fiyati = p.get("initial_benchmarks", {}).get("GOLD", guncel_gold)

    usd_degeri = BASLANGIC_SERMAYE * (guncel_usd / ilk_usd_kuru)
    gold_degeri = BASLANGIC_SERMAYE * (guncel_gold / ilk_gold_fiyati)

    # BIST 100 ve BIST 30 kiyaslama cizgileri: endeksin portfoy baslangicindan
    # bugune getirisini 100.000 TL tabanina normalize eder (borsapy index).
    xu100_degeri = xu030_degeri = None
    try:
        import borsapy as bp

        def _endeks_normalize(kod):
            ixh = bp.index(kod).history(period="3mo")
            if ixh is None or len(ixh) < 2:
                return None
            kapanislar = ixh["Close"].astype(float).dropna()
            kapanislar.index = [str(d)[:10] for d in kapanislar.index]
            taban = kapanislar[kapanislar.index >= p["start_date"]]
            taban_deger = float(taban.iloc[0]) if len(taban) else float(kapanislar.iloc[0])
            return BASLANGIC_SERMAYE * (float(kapanislar.iloc[-1]) / taban_deger) if taban_deger > 0 else None

        xu100_degeri = _endeks_normalize("XU100")
        xu030_degeri = _endeks_normalize("XU030")
    except Exception as e:
        logger.warning("[Uyari] Endeks kiyaslama verisi alinamadi: %s", e)

    p["history"].append({
        "date": bugun,
        "total": round(toplam, 2),
        "pct": round(yuzde, 2),
        "daily_pct": round(gunluk_yuzde, 2),
        "temettu_nakit": round(temettu_nakit, 2),
        "prices": guncel_fiyatlar,
        "rates": {"USD": round(float(guncel_usd), 4), "GOLD": round(float(guncel_gold), 4)},
        "benchmarks": {
            "USD": round(usd_degeri, 2),
            "GOLD": round(gold_degeri, 2),
            "DEPOSIT": round(deposit_degeri, 2),
            **({"XU100": round(xu100_degeri, 2)} if xu100_degeri else {}),
            **({"XU030": round(xu030_degeri, 2)} if xu030_degeri else {})
        }
    })
    save_portfolio(p)

    ozet = f"Deneme Portföyü ({bugun}): Toplam {round(toplam,2):.2f} TL (Toplam %{yuzde:+.2f}, Mevduat: {round(deposit_degeri,2):.2f} TL, USD Karşılığı: {round(usd_degeri,2):.2f} TL, Altın Karşılığı: {round(gold_degeri,2):.2f} TL)"
    # Ozet artik final_report'a EKLENMEZ: portfoy verisi kendi sayfasinda
    # (portfolio.html) zaten yayinlaniyor; rapora gomulmesi "[PORTFOY OZETI]"
    # gibi ham pipeline ciktisinin sayfaya sizmasina yol aciyordu.
    return {"portfoy_ozet": ozet}


# ---------- DERIN ANALIZ (Z.ai GLM ile gunluk derin rapor) ----------
def _derin_dongu_var(metin: str) -> bool:
    """Uzun raporlarda paragraf/blok seviyesindeki tekrar dongusunu yakalar.

    _looks_degenerate tablo-satiri ve art arda kisa-parca dongulerine
    odaklidir; derin analizde gorulen bicim baskadir: model ayni fikri
    birkac cumlelik blokla tekrar tekrar yazar (orn. ayni hisse analizi
    7 kez). Bu yuzden burada hem cumle hem kayan-pencere tekrarina bakilir.
    """
    if not metin or len(metin) < 500:
        return False
    duz = re.sub(r"\s+", " ", metin).strip()
    cumleler = [c.strip() for c in re.split(r"(?<=[.!?])\s+", duz) if len(c.strip()) > 80]
    if cumleler and Counter(cumleler).most_common(1)[0][1] >= 3:
        return True
    pencereler = [duz[i:i + 60] for i in range(0, max(1, len(duz) - 60), 60)]
    if pencereler and Counter(pencereler).most_common(1)[0][1] >= 3:
        return True
    return False


def _yapisal_eksik_mi(metin: str, bolum_sayisi: int, tablo_gerekli: bool):
    """Numarali "## N." bolumlerden olusan uzun raporlarin yapisal
    tamlik denetimi: bolum basliklari, (isteniyorsa) kapanis tablosu ve
    son satir butunlugu. Eksiklik varsa nedenini, yanit tamamsa None
    dondurur.

    2026-09-28'de iki kez yarin rapor yayinlandi: derin analizde ucretsiz
    saglayicinin yaniti token limitinde kelime ortasinda kesildi ("...tum
    osilatorler 'sagl|"), makro analizde glm-5.3-flash dusunme tokenlari
    butceyi tuketip bos icerik dondurdu. Kelime sayisi guvenilir sinyal
    degil (uzun yazan model yine de erken biter), bu yuzden kontrol
    yapisal.
    """
    if not metin or not metin.strip():
        return "bos yanit"
    for no in range(1, bolum_sayisi + 1):
        if not re.search(rf"^##\s*{no}\.", metin, re.M):
            return f"## {no}. bolum basligi yok"
    if tablo_gerekli and not re.search(r"^\|\s*Hisse\s*\|", metin, re.M):
        return "kapanis tablosu basligi yok"
    son_satir = [s for s in metin.strip().splitlines() if s.strip()][-1].strip()
    if son_satir.startswith("|"):
        if not son_satir.endswith("|"):
            return "son tablo satiri yarim"
    elif son_satir[-1:].isalnum() or son_satir[-1:] == ",":
        return "son satir cumle ortasinda kesik"
    return None


def _derin_eksik_mi(metin: str):
    """Derin analiz promptu: 6 bolum + sonunda onerilen hisseler tablosu."""
    return _yapisal_eksik_mi(metin, 6, True)


def _turkce_kalite_eksik_mi(metin: str, esik=None):
    """Editor duzeltmesinden SONRA kalan Turkce hatalarini denetler.

    2026-11-24 derin analizinde "elimmizde", "sinyol", "teknikta", "bantına",
    "dışardaki", "korunabilirlik" gibi hatalar yayina girdi. editor.imla()
    bunlari artik duzeltiyor; bu kapi ise DUZELTMEDEN SONRA kalanlari arar.
    Esik asilirsa yanit reddedilir ve siradaki model denenir — dil karismasi
    denetimiyle (_dil_karismis) ayni davranis. Amac: yeni bir modelin yeni
    hatasi sayfaya ulasmasin.
    """
    try:
        # 2026-11-25: kapi "imla() uygulandiktan sonra ne kaliyor?" sorusunu
        # sorar. Boylece imla()'nin zaten duzeltecegi bir hata yuzunden model
        # bosuna reddedilmez; kapi yalnizca DUZELTILEMEYEN kalintiyi yakalar.
        bulgular = editor.kalite_tara(editor.imla(metin)[0])
    except Exception:
        logger.exception("[Turkce] kalite taramasi hata verdi; denetim atlandi.")
        return None
    if len(bulgular) >= (editor.KALITE_ESIK if esik is None else esik):
        ozet = "; ".join(sorted({b[1] for b in bulgular}))
        return f"turkce kalite ({len(bulgular)} bulgu): {ozet[:160]}"
    return None


def _yumusak_kalite_dogrulama(etiket="", tolerans=3):
    """llm_call dogrulama callback'i: Turkce kalite kapisi, YUMUSAK.

    2026-11-25: haftasonu ve hafta sonu egitimi yollari bu kapidan hic
    gecmiyordu; yalniz editor.imla()'nin dogruluguna bagliydilar.
    Ilk `tolerans` denemede kalite hatasi varsa reddeder (siradaki model
    denenir); sonrasinda uyariyla kabul eder — icerigin tamamen kaybolmasi
    kucuk bir imla hatasindan daha agir bir kayiptir.
    """
    sayac = {"n": 0}

    def _kontrol(icerik):
        sayac["n"] += 1
        kalite = _turkce_kalite_eksik_mi(icerik, esik=1)
        if not kalite:
            return True
        if sayac["n"] >= tolerans:
            logger.warning("[Turkce] %s %d. denemede hala %s; uyariyla kabul ediliyor.",
                           etiket or "yanit", sayac["n"], kalite)
            return True
        logger.warning("[Turkce] %s %s; siradaki model denenecek.",
                       etiket or "yanit", kalite)
        return False

    return _kontrol


def _makro_eksik_mi(metin: str):
    """Makro analiz promptu: 10 bolum, kapanis tablosu yok
    (son bolum "## 10. Sonuc ve Degerlendirme").
    2026-10-26: yapisal kontrolun yanina minimum derinlik kapisi — tum
    bolumleri iceren ama yuzeyel (kisa) metin yayina girmesin; o gun STORM
    modunun ~800 kelimelik ciktisi normal sayfa gibi yayinlanmisti
    (onceki tam sayfalar 17-33 bin karakter / 2600+ kelime)."""
    yapisal = _yapisal_eksik_mi(metin, 10, False)
    if yapisal:
        return yapisal
    kelime = len(metin.split())
    if kelime < 900:
        return f"metin cok kisa ({kelime} kelime; en az 900 bekleniyor)"
    return None


def derin_analiz_yap(rapor_state, teknik_satirlar, borsapy_satirlar):
    """Kullanicinin Z.ai anahtariyla (ZAI_API_KEY secret) sayfada yayinlanan
    uzun ve derinlemesine gunluk analizi uretir; sonunda onerilen hisseler
    tablosu (markdown) icerir. Anahtar SADECE sunucuda kalir, sayfaya
    gomulmez. Anahtar yoksa None doner."""
    # 15.10 kullanici karari: discovery servisi (bol kotali hesap) oncelikli;
    # anahtar yoksa eski Z.ai glm-5.3-flash yolu. Dusunme bu yolda bilincli
    # ACIK kalir (rapor kalitesi once; 600 sn butce zaten dusunmeye gore).
    anahtar = os.environ.get("DISCOVERY_API_KEY", "") or os.environ.get("ZAI_API_KEY", "")
    disc_mi = bool(os.environ.get("DISCOVERY_API_KEY", ""))
    if not anahtar:
        logger.warning("[Derin Analiz] DISCOVERY/ZAI anahtari tanimli degil; sayfa uretilmeyecek.")
        return None

    model = (os.environ.get("DISC_MODEL") or DISC_MODEL_TERCIH[0]) if disc_mi \
        else (os.environ.get("ZAI_MODEL") or ZAI_MODEL_TERCIH[0])
    # glm-5.3-flash HER ZAMAN dusunur (probe 2026-09-29: "1+1"ye bile 60
    # reasoning token). 10 bolumuk analizde dusunme + icerik 5 dk'yi asiyor
    # ve "Request timed out" ile yutuluyordu; tek deneme 10 dk butce.
    client = OpenAI(api_key=anahtar,
                    base_url=DISC_BASE_URL if disc_mi else "https://api.z.ai/api/coding/paas/v4/",
                    timeout=600.0, max_retries=0)

    teknik_ozet = "\n".join(
        f"{s['hisse']} ({HISSE_ADLARI.get(s['hisse'], s['hisse'])}): son {s['son']} TL, gunluk {_tyy(s['gunluk'])}, 60g {_tyy1(s['deg60'])}, "
        f"kisa={s['kisa']} orta={s['orta']} uzun={s['uzun']}, WT={s['wt']}, "
        f"kanal %{s['konum']:.0f}, r={s['r']:.2f}, genel={s['genel']} ({s['sektor']})"
        for s in teknik_satirlar
    )
    borsapy_ozet = "\n".join(
        f"{s['hisse']} ({HISSE_ADLARI.get(s['hisse'], s['hisse'])}): oneri={s['oneri']} (al={s['al']}/sat={s['sat']}/notr={s['notr']}), "
        f"RSI={s['rsi']}, MACD={s['macd']}, StochK={s['stoch']}, CCI20={s['cci']}, ADX={s['adx']}"
        for s in borsapy_satirlar
    )
    portfoy = ""
    p = load_portfolio()
    if p and p.get("history"):
        son = p["history"][-1]
        baslangic = (p.get("start_date") or p.get("baslangic") or "")
        portfoy = (f"Deneme portfoyu: toplam {son['total']} TL (%{son['pct']:+.2f}), "
                   f"gunluk %{son['daily_pct']:+.2f}, kiyaslamalar: {son.get('benchmarks')}"
                   + (f". Portfoy BASLANGICI {baslangic}: yuzde getiri PORTFOY BASLANGICINDAN "
                      f"bu yana olandır; 'yil basindan bu yana' DEME, cunku portfoy yil basinda "
                      f"baslamadi." if baslangic else ""))

    # Prompt ve dogrulama ayni onceki aksam snapshot'ini paylasir.
    snapshot = makro_snapshot_cek()
    makro = makro_veri.frame_text(snapshot)

    # Gunluk raporla ayni kesin tarih/rakam katmani; veri yoksa eski yasak durur.
    piyasa_blogu = piyasa_verisi_metni()
    piyasa_bolumu = (f"\n[BUGUNUN TARIHI VE PIYASA VERILERI - KESIN RAKAMLAR; "
                     f"tarih, gun adi, seviye ve yuzdeleri YALNIZCA buradan al]:\n"
                     f"{piyasa_blogu}\n") if piyasa_blogu else ""
    if piyasa_blogu:
        tarih_kurali = ('Metinde köşeli parantezli [...] yer tutucu kullanma; rapor doğrudan "## 1." başlığıyla başlasın. Kimlik satırı EKLEME: "Hedge-Fund", "Direktör", "Portföy Yöneticisi", "Analist:", "Yayıncı:", "Hazırlayan:", "Tarih:" gibi kişi/kurum/unvan ifadeleri geçmeyecek. "## 1." başlığından sonraki İLK cümle tarih ve endeks verisiyle açılır: tarih, gün adı, seviye ve yüzdeleri YALNIZCA [BUGUNUN TARIHI VE PIYASA VERILERI] bloğundan AYNEN alınır; raporun yazıldığı saat de aynı ilk cümlede geçer (bloktaki "saat HH:MM" değerini aynen kullan); kendi hafızandan tarih, gün adı, saat veya rakam ÜRETME (tarih-gün eşleştirmesinde sık hata yapıyorsun). Rapor gün içinde yazıldığı için veriler GÜN İÇİ ANLIK VERİDİR: "günlük kapanış verilerine göre", "endeksler kapanmış" gibi KAPANIŞ dili kullanma — piyasa açıksa "işlem görmekte/seyrederken" gibi gün içi dil kullan. [MAKRO GEREKLER] bloğundaki TR yıllık enflasyon SON AÇIKLANMIŞ AY verisidir (blokta ayı yazar); bir sonraki ayın verisi henüz açıklanmadıysa onu gerçekleşmiş gibi YAZMA ve yanlış ay etiketleme (örn. Ağustos verisi açıkken "Eylül verisi" DEME). BIST 30 (XU030) ve BIST 100 (XU100) FARKLI endekslerdir ve farklı seviyeleri vardır; birinin değerini diğerine YAZMA.')
    else:
        tarih_kurali = ('Metinde köşeli parantezli [...] yer tutucu kullanma; rapor doğrudan "## 1." başlığıyla başlasın. Kimlik satırı EKLEME: "Hedge-Fund", "Direktör", "Portföy Yöneticisi", "Analist:", "Yayıncı:", "Hazırlayan:", "Tarih:" gibi kişi/kurum/unvan ifadeleri ve tarih ya da haftanın gün adı raporda GEÇMEYECEK (tarih-gün eşleştirmesinde sık hata yapıyorsun).')

    prompt = f"""Sen Türkiye piyasalarında uzmanlaşmış bağımsız bir finansal analist yapay zekâsısın (gerçek bir kişi veya kurum değilsin; kendini öyle tanıtma). Aşağıdaki BIST 30 verilerini kullanarak profesyonel okuyucuya hitap eden, DERİNLEMESİNE ve UZUN (en az 1200 kelime) bir günlük analiz raporu yaz. Rapor Türkçe olacak; aşağıdaki [TÜRKÇE DİL KURALLARI] bloğuna harfiyen uy.

Yanıtını şu yapıda oluştur (başlıklar aynen bu şekilde, "## " ile):

## 1. Piyasa Özeti ve Genel Bakış
(Günün genel havası, sektör dönüşümleri, endeks yorumu)

## 2. Sektör Bazlı Değerlendirme
(Isı haritası verilerine ve sinyal yoğunluğuna göre güçlü/zayıf sektörler)

## 3. Teknik Görsel Analiz
(EMA dizilimleri, Wave Trend, regresyon kanalı konumları ve Pearson değerlerinin birlikte yorumu; ayrışan hisseler)

## 4. Osilatör ve Momentum Okumaları
(RSI/MACD/Stochastic/CCI/ADX değerlerinin uyarıları; aşırı alım/satım bölgelerindeki hisseler)

## 5. Risk Haritası ve Senaryolar
(Yukarı/aşağı senaryolar, bölünme stratejileri, dikkat edilecek seviyeler)

## 6. Günün Önerilen Hisseleri
Raporun SONUNDA aşağıdaki başlıklarla tam bir tablo oluştur:

| Hisse | Sinyal | Baz Senaryo | İyimser Senaryo | Geçersizlik Koşulu | Gerekçe |
|-------|--------|-------------|-----------------|--------------------|---------|
| ... | ... | ... | ... | ... | ... |

Tabloda SADECE teknik ve osilatör verilerine göre AL/GÜÇLÜ AL sinyali veren hisseleri listeleyip her biri için gerekçe yaz. "Giriş/hedef/stop" emir dili kullanma; koşullu senaryo dili kullan (baz senaryo = en olası patika; iyimser senaryo = görünümü güçlendiren somut koşul; geçersizlik koşulu = senaryoyu çürüten somut gelişme). Rakamları yalnızca verilen fiyatlardan türet, asla dışarıdan veri ekleme. Şirket adlarını YALNIZCA verilerde hisse kodunun yanında verilen resmi adla kullan; hiçbir şirket için kendi hafızandan farklı bir isim yazma. Enflasyon oranını yalnızca [MAKRO GEREKLER] bölümündeki değerle an. {tarih_kurali}

{VERI_DAYANAK_ENVANTERI}

{PROFESYONEL_YAZIM_KURALLARI}

{TURKCE_DIL_KURALLARI}

### VERİLER

[TEKNIK TARAMA SINYALLERI]
{teknik_ozet}

[TRADINGVIEW OSILATOR SINYALLERI]
{borsapy_ozet}

[PORTFOY DURUMU]
{portfoy}

[MAKRO GEREKLER]
{makro}
{piyasa_bolumu}

[GUNLUK RAPOR VE HABERLER]
{rapor_state.get('news_data', '')}
{rapor_state.get('tech_data', '')[:3000]}
{rapor_state.get('final_report', '')[:6000]}"""

    son_hata = None
    # 1) Havuz cagrisi: derin_analiz.py enjeksiyonlu zincir (NVID->NVID2->ZAI->
    #    AMD->...->OR); sirasi verilmeden cagrilan diger akislar bot'un
    #    varsayilan sirasini kullanir.
    try:
        logger.info("[Derin Analiz] havuz cagrisi (llm_call)")
        icerik = llm_call(prompt, dogrulama=lambda m: _derin_eksik_mi(m) is None)
        # llm_call denemeler tukendiginde fallback metni doner; bunu "icerik"
        # sanip sayfaya yazmamak icin basarisizlik sayip GLM yedegine dus.
        if icerik and icerik.strip() and not icerik.startswith("(LLM hizmetine ulaşılamadı"):
            if _derin_dongu_var(icerik):
                son_hata = "tekrar dongusu (AMD)"
                logger.warning("[Derin Analiz] AMD tekrar dongusune girdi; Z.ai yedegine geciliyor.")
            else:
                eksik = _derin_eksik_mi(icerik)
                if eksik:
                    son_hata = f"eksik yanit (AMD): {eksik}"
                    logger.warning("[Derin Analiz] AMD yaniti yarim (%s); Z.ai yedegine geciliyor.", eksik)
                else:
                    icerik = rapor_son_islem(icerik)
                    kalite = _turkce_kalite_eksik_mi(icerik)
                    if kalite:
                        son_hata = f"{kalite} (AMD)"
                        logger.warning("[Derin Analiz] AMD yaniti %s; Z.ai yedegine geciliyor.", kalite)
                    else:
                        dogrulanmis = _metin_dogrula_ve_kaydet(
                            icerik, " / derin analiz", snapshot=snapshot,
                            uydurma_esigi=UYDURMA_ESIGI,
                            sinyaller=_bugunun_sinyalleri())
                        if dogrulanmis is None:
                            son_hata = "uydurma yogun yanit (AMD)"
                            logger.warning("[Derin Analiz] AMD yaniti cok sayida hatali sayi iceriyordu; reddedilip Z.ai yedegine geciliyor.")
                        else:
                            return dogrulanmis
        else:
            son_hata = "bos yanit (AMD)"
    except Exception as e:
        son_hata = str(e)[:200]
        logger.warning("[Derin Analiz] AMD basarisiz: %s; Z.ai yedegine geciliyor.", son_hata)
    # 2) Yedek: Z.ai GLM (5.3 ailesi once; 4.7 son care)
    denenecekler = [model] + [m for m in ZAI_MODEL_TERCIH if m != model]
    for deneme, mdl in enumerate(denenecekler):
        try:
            logger.info("[Derin Analiz] GLM cagrisi (%s), deneme %d", mdl, deneme + 1)
            resp = client.chat.completions.create(
                model=mdl,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.4,
                # Dusunme tokenlari da ayni butceden harcanir; 8000'de uzun
                # rapor + dusunme tukendiginde yanit kelime ortasinda kesiliyor.
                max_tokens=32768,
                # GLM'in dusunme modunu kapatmak icin ozel parametre SDK'ya
                # extra_body ile gonderilir; dogrudan kwarg hata verir.
            )
            secim = resp.choices[0]
            icerik = secim.message.content or ""
            _k = getattr(resp, "usage", None)
            _LLM_SON_BASARI.update({
                "saglayici": "ZAI", "model": mdl, "deneme": deneme + 1,
                "prompt_tokens": getattr(_k, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(_k, "completion_tokens", 0) or 0})
            _LLM_KOSU_TOKEN["in"] += getattr(_k, "prompt_tokens", 0) or 0
            _LLM_KOSU_TOKEN["out"] += getattr(_k, "completion_tokens", 0) or 0
            if icerik.strip():
                if _derin_dongu_var(icerik):
                    son_hata = "tekrar dongusu"
                    logger.warning("[Derin Analiz] %s tekrar dongusune girdi; rapor yayinlanmayip siradaki model deneniyor.", mdl)
                    time.sleep(3)
                    continue
                if _dil_karismis(icerik):
                    son_hata = "dil karismasi (CJK/Ingilizce)"
                    logger.warning("[Derin Analiz] %s yanitina CJK/Ingilizce karisti; rapor yayinlanmayip siradaki model deneniyor.", mdl)
                    time.sleep(3)
                    continue
                kesildi = getattr(secim, "finish_reason", None) == "length"
                eksik = "token limitinde kesildi" if kesildi else _derin_eksik_mi(icerik)
                if eksik:
                    son_hata = f"eksik yanit ({mdl}): {eksik}"
                    logger.warning("[Derin Analiz] %s yaniti yarim (%s); rapor yayinlanmayip siradaki model deneniyor.", mdl, eksik)
                    time.sleep(3)
                    continue
                icerik = rapor_son_islem(icerik)
                kalite = _turkce_kalite_eksik_mi(icerik)
                if kalite:
                    son_hata = f"{kalite} ({mdl})"
                    logger.warning("[Derin Analiz] %s yaniti %s; rapor yayinlanmayip siradaki model deneniyor.", mdl, kalite)
                    time.sleep(3)
                    continue
                dogrulanmis = _metin_dogrula_ve_kaydet(
                    icerik, " / derin analiz", snapshot=snapshot,
                    uydurma_esigi=UYDURMA_ESIGI)
                if dogrulanmis is None:
                    son_hata = f"uydurma yogun yanit ({mdl})"
                    logger.warning("[Derin Analiz] %s yaniti cok sayida hatali sayi iceriyordu; reddedilip siradaki model deneniyor.", mdl)
                    time.sleep(3)
                    continue
                return dogrulanmis
            son_hata = "bos yanit"
        except Exception as e:
            son_hata = str(e)[:200]
            logger.warning("[Derin Analiz] %s basarisiz: %s", mdl, son_hata)
            time.sleep(3)
    logger.error("[Derin Analiz] tum modeller basarisiz (%s)", son_hata)
    return None


def makro_analiz_yap(yedek_amd=False, snapshot=None):
    """Makroekonomik Degerlendirme sayfasini snapshot cercevesiyle uretir.

    Prompt, HTML tablosu ve deterministik dogrulama ayni onceki aksam
    makro snapshot'ini paylasir. Canli veri cagrisi veya eski snapshot
    fallback'i yoktur.
    STORM=1 ortam degiskeni (2./3. denemelerde workflow tarafindan set edilir)
    yalnizca SAYI alanini daraltir (bolum basina 2-3 sayi); uzunluk zorunlulugu
    (en az 1000 kelime) her modda aynidir. 2026-10-26'da STORM'un 600-800
    kelimelik kisa ciktisi rozetsiz normal sayfa gibi yayinlandigi icin bu
    ayrim kaldirildi: sig sayfa yerine sayisiz ama derin metin.

    Birincil saglayici Z.ai GLM'dir (ZAI_API_KEY). Alinamazsa/basarisizsa
    yedek_omcu olarak AMD DeepSeek-V4-Flash denenir (yedek_amd=True ve
    AMD_API_KEY gercek anahtarsa; makro_analiz.py import sirasinda sahte
    anahtar koydugu icin yedek yalnizca gercek anahtarla acilir). Iki yol da
    metin uretmezse None.
    """
    # STORM modu (2026-10-06): 2./3. denemelerde workflow STORM=1 set eder;
    # prompt ozlesir, sayi yogunlugu duser, zayif modellerin uydurma alani daralir.
    kisa = os.environ.get("STORM") == "1"
    if kisa:
        logger.info("[Makro Analiz] STORM modu: sayi alani daraltilmis prompt (uzunluk korunur).")
    # 15.10 kullanici karari: discovery once (bol kotali hesap); yoksa eski
    # Z.ai glm-5.3-flash yolu. Dusunme burada da ACIK (rapor kalitesi).
    anahtar = os.environ.get("DISCOVERY_API_KEY", "") or os.environ.get("ZAI_API_KEY", "")
    disc_mi = bool(os.environ.get("DISCOVERY_API_KEY", ""))
    model = (os.environ.get("DISC_MODEL") or DISC_MODEL_TERCIH[0]) if disc_mi \
        else (os.environ.get("ZAI_MODEL") or ZAI_MODEL_TERCIH[0])
    glm_istemci = (OpenAI(api_key=anahtar,
                          base_url=DISC_BASE_URL if disc_mi else "https://api.z.ai/api/coding/paas/v4/",
                          # Derin analizle ayni gerekce: dusunen model 5 dk'yi
                          # asiyor; tek deneme 10 dk butce (rotasyon devrede).
                          timeout=600.0, max_retries=0) if anahtar else None)
    if not anahtar:
        logger.warning("[Makro Analiz] DISCOVERY/ZAI anahtari yok; yedek AMD yolu denenecek (yedek_amd=%s).",
                       yedek_amd)

    # --- Tek kabul edilen kesin veri blogu ---
    snapshot = snapshot or makro_snapshot_cek()
    makro_tablo = makro_veri.frame_text(snapshot)
    piyasa_blogu = piyasa_verisi_metni(snapshot) or ""
    # STORM modu icin prompt icine giren kosullu talimatlar:
    oz_kurali = ("ÖZ MOD EK KURALI: Uzunluk ve derinlik zorunluluğu AYNEN geçerlidir (en az "
                 "1000 kelime); metni kısaltma. Daraltılan tek şey sayı alanıdır: her bölümde "
                 "EN FAZLA 2-3 sayı kullanın; veri bloğunda karşılığı olmayan hiçbir göstergeyi, "
                 "oranı ya da sayıyı anmayın — söyleyecek veriniz yoksa o bölümü sayısız, "
                 "niteliksel ama derin ve uzun geçirin (mekanizmaları, aktarım kanallarını, "
                 "senaryoları anlatarak).\n"
                 if kisa else "")

    portfoy_ozet = ""
    p = load_portfolio()
    if p and p.get("history"):
        risk = _portfoy_risk(p) or {}
        son = p["history"][-1]
        portfoy_ozet = (f"Deneme portfoyu: toplam {son['total']} TL (%{son['pct']:+.2f}); "
                        f"maksimum dusus %{risk.get('dd', 0):.1f}, yillik volatilite "
                        f"%{risk.get('vol', 0):.1f}; kiyaslamalar: {son.get('benchmarks')}")

    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%d.%m.%Y")

    prompt = f"""Sen makroekonomi alanında uzman, akademik derinlikte ama anlaşılır yazan bağımsız bir analist yapay zekâsısın (gerçek bir kişi veya kurum değilsin; kendini öyle tanıtma). Aşağıdaki KESİN verileri kullanarak Türkiye ve küresel makroekonomik görünümü değerlendiren, {("DERİNLEMESİNE ve UZUN (en az 1000 kelime; STORM MODU: sayı kullanımı sınırlı)") if kisa else ("DERİNLEMESİNE ve UZUN (en az 1000 kelime)")} bir "Makroekonomik Değerlendirme" yazısı kaleme al. Yazı Türkçe olacak ve TÜM metinde doğru Türkçe karakterler (ç, ğ, ı, ö, ş, ü) kullanılacak.

Üslup: Bir makroekonomi profesörü gibi yaz — kavramları kısaca açıkla, mekanizmaları (aktarım kanallarını) adım adım kur, tek yönlü kehanet yerine koşullu senaryolar sun. Somut rakam YALNIZCA aşağıdaki veri bloklarından alınır; kendi hafızandan makro sayı (enflasyon, faiz, büyüme, kur, işsizlik vb.) ÜRETME. Veri bloğunda olmayan bir göstergeye ihtiyaç duyarsan sayı vermeden niteliksel konuş. Şirket örnekleri YALNIZCA verilen BIST 30 evreninden seçilsin; evren dışı şirket adı (ör. Arçelik, Vestel) geçmesin. Senaryo olasılıkları yazarsan üçünün toplamı %100 olmalı ve olasılık değerine enflasyon/faiz gibi bir makro gösterge değeri yazma.

Yanıtını şu yapıda oluştur (başlıklar aynen bu şekilde, "## " ile):

BÖLÜMLEME KURALI: uzun paragraf duvarı kurma — her "## " bölümünün içinde alt
konuları "### Alt Başlık" ile böl; her alt başlığın altında 3-5 cümlelik
paragraflar yaz; bir "## " bölümünün düzyazısı tablolar hariç yaklaşık 300
kelimeyi aşmasın (aşacaksa alt başlığa böl).

## 1. Küresel Makroekonomik Görünüm
(ABD ve Euro Bölgesi verileri: enflasyon, politika faizi, büyüme, işsizlik; küresel likidite ve risk iştahına etkileri)

## 2. Türkiye Makroekonomik Görünümü
(TÜİK enflasyon/ÜFE, TCMB politika faizi, büyüme, işsizlik; dezenflasyon sürecinin hangi aşamasında olunduğu)

## 3. İç Talep, Kredi ve Likidite
(Veri bloğunda varsa: mevduat faizi, tüketici kredisi faizi, banka kredileri büyümesi, M3 para arzı; politika faizinden kredi maliyetine ve iç talebe giden kanalı anlat. Veri yoksa bu bölümü niteliksel geç.)

## 4. Küresel Risk İştahı ve Faiz Beklentileri
(Veri bloğunda varsa: VIX, DXY, ABD tahvil getirileri, yatırım-grade ve yüksek getirili kredi marjları, Fed faiz projeksiyonları; risk iştahının BIST'e olası yansımasını bağla. Veri yoksa niteliksel geç.)

## 5. Bütçe ve Dış Denge
(Veri bloğunda varsa: bütçe dengesi, bütçe/GSYH, cari denge, ticaret dengesi, ihracat-ithalat, turizm gelirleri, döviz rezervler; dış finansman kırılganlığını değerlendir. Veri yoksa niteliksel geç.)

## 6. Enerji, Emtia, Döviz ve Tahvil Piyasaları
(Veri bloğunda varsa: Brent/WTI, altın, USD/TRY-EUR/TRY, tahvil getirileri ve gram altın; enerji-fiyat ve kur-enflasyon etkileşimini anlat. Veri yoksa niteliksel geç.)

## 7. Aktarım Mekanizmaları: Makrodan Piyasaya
(Şu zincirleri veriye bağlayarak anlat: politika faizi -> mevduat/kredi maliyeti -> iç talep -> şirket satışları -> marjlar -> değerleme; kur kanalı -> ithal girdi maliyeti -> enflasyon; küresel faiz -> yabancı sermaye akımı -> risk primi)

## 8. BIST 30'a Yansımalar: Sektör Kanalları
(Banka, sanayi, holding, perakende gibi ana sektörlerin makro veriye duyarlılığı; yüksek faiz ortamında kim kazanır kim kaybeder)

## 9. Senaryolar ve İzleme Çerçevesi
(Baz/iyimser/kötümser senaryo; her senaryoyu geçersiz kılacak somut veri gelişmesi; önümüzdeki dönemde izlenecek göstergeler. "Al/sat/giriş/hedef/stop" gibi emir dili KULLANMA.)

## 10. Sonuç ve Değerlendirme

{oz_kurali}Biçim kuralları (zorunlu):
- Kimlik satırı YAZMA: "Profesör", "Dr.", "Analist:", "Hazırlayan:", "Tarih:" gibi kişi/kurum/unvan ifadeleri geçmeyecek.
- Metinde köşeli parantezli [...] yer tutucu kullanma; yazı doğrudan "## 1." başlığıyla başlasın.
- Bugünün tarihi: {bugun}. Bunun dışında tarih/gün adı üretme.
- Bu bir yatırım tavsiyesi değildir; eğitim ve analiz amaçlıdır — bunu son bölümde kısaca belirt.

### VERİLER (KESİN RAKAMLAR — yalnızca bunları kullan)

[MAKRO GÖSTERGELER — KİLİTLİ ÇERÇEVE]
{makro_tablo}

[PİYASA VERİLERİ]
{piyasa_blogu}

[PORTFÖY RİSK BAĞLAMI]
{portfoy_ozet}
"""

    son_hata = "ZAI anahtari yok" if glm_istemci is None else None
    # Son çare yayını aday havuzu (2026-10-06): uydurma eşiğine takılan
    # yanıtlardan en az düzeltme gerektirenin düzeltilmiş metni burada
    # saklanır; tüm zincir başarısız olursa görünür rozetle yayımlanır.
    en_iyi = {}

    # 1) AMD ana saglayici (DeepSeek-V4-Flash); Z.ai GLM yedek
    if client is not None:
        try:
            amd_model = AMD_MODEL_LIST[0] if AMD_MODEL_LIST else AMD_MODEL
            logger.info("[Makro Analiz] AMD cagrisi (%s)", amd_model)
            # Ana yol maliyet tercihiyle yine AMD-oncelikli; deneme sayisi 3'e
            # cekildi ki AMD tamamen cokerken tum zaman butcesini yemesin
            # (4 deneme x 4 dk timeout + beklemeler ~20 dk suruyordu).
            icerik = _llm_call_ic(prompt, max_deneme=3, fallback_on_fail=False,
                                  sirasi=("MISTRAL", "AMD"),
                                  dogrulama=lambda m: _makro_eksik_mi(m) is None)
            if icerik and icerik.strip():
                if _derin_dongu_var(icerik):
                    son_hata = "tekrar dongusu (AMD)"
                    logger.warning("[Makro Analiz] AMD tekrar dongusune girdi; GLM yedegine geciliyor.")
                elif _dil_karismis(icerik):
                    son_hata = "dil karismasi (AMD)"
                    logger.warning("[Makro Analiz] AMD yanitina CJK/Ingilizce karisti; GLM yedegine geciliyor.")
                else:
                    eksik = _makro_eksik_mi(icerik)
                    if eksik:
                        son_hata = f"eksik yanit (AMD): {eksik}"
                        logger.warning("[Makro Analiz] AMD yaniti yarim (%s); GLM yedegine geciliyor.", eksik)
                    else:
                        icerik = rapor_son_islem(icerik)
                        kalite = _turkce_kalite_eksik_mi(icerik)
                        if kalite:
                            son_hata = f"{kalite} (AMD)"
                            logger.warning("[Makro Analiz] AMD yaniti %s; GLM yedegine geciliyor.", kalite)
                        else:
                            dogrulanmis = _metin_dogrula_ve_kaydet(
                                icerik, " / makro analiz", snapshot=snapshot,
                                uydurma_esigi=UYDURMA_ESIGI, en_iyi=en_iyi)
                            if dogrulanmis is None:
                                son_hata = "uydurma yogun yanit (AMD)"
                                logger.warning("[Makro Analiz] AMD yaniti cok sayida hatali sayi iceriyordu; reddedilip GLM yedegine geciliyor.")
                            else:
                                return dogrulanmis
            else:
                son_hata = "bos yanit (AMD)"
        except Exception as e:
            son_hata = str(e)[:200]
            logger.warning("[Makro Analiz] AMD basarisiz: %s; GLM yedegine geciliyor.", son_hata)

    denenecekler = ([model] + [m for m in ZAI_MODEL_TERCIH if m != model]
                    if glm_istemci is not None else [])
    for deneme, mdl in enumerate(denenecekler):
        try:
            logger.info("[Makro Analiz] GLM cagrisi (%s), deneme %d", mdl, deneme + 1)
            resp = glm_istemci.chat.completions.create(
                model=mdl,
                messages=[{"role": "user", "content": prompt}],
                temperature=0.4,
                # Dusunme tokenlari da ayni butceden harcanir; 8000'de 10
                # bolumluk rapor + dusunme tukendiginde icerik bos donebiliyor
                # (2026-09-28: "GLM metin uretmedi (bos yanit)").
                max_tokens=32768,
            )
            secim = resp.choices[0]
            icerik = secim.message.content or ""
            _k = getattr(resp, "usage", None)
            _LLM_SON_BASARI.update({
                "saglayici": "ZAI", "model": mdl, "deneme": deneme + 1,
                "prompt_tokens": getattr(_k, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(_k, "completion_tokens", 0) or 0})
            _LLM_KOSU_TOKEN["in"] += getattr(_k, "prompt_tokens", 0) or 0
            _LLM_KOSU_TOKEN["out"] += getattr(_k, "completion_tokens", 0) or 0
            if icerik.strip():
                if _derin_dongu_var(icerik):
                    son_hata = "tekrar dongusu"
                    logger.warning("[Makro Analiz] %s tekrar dongusune girdi; siradaki model deneniyor.", mdl)
                    time.sleep(3)
                    continue
                if _dil_karismis(icerik):
                    son_hata = "dil karismasi (CJK/Ingilizce)"
                    logger.warning("[Makro Analiz] %s yanitina CJK/Ingilizce karisti; siradaki model deneniyor.", mdl)
                    time.sleep(3)
                    continue
                kesildi = getattr(secim, "finish_reason", None) == "length"
                eksik = "token limitinde kesildi" if kesildi else _makro_eksik_mi(icerik)
                if eksik:
                    son_hata = f"eksik yanit ({mdl}): {eksik}"
                    logger.warning("[Makro Analiz] %s yaniti yarim (%s); siradaki model deneniyor.", mdl, eksik)
                    time.sleep(3)
                    continue
                icerik = rapor_son_islem(icerik)
                kalite = _turkce_kalite_eksik_mi(icerik)
                if kalite:
                    son_hata = f"{kalite} ({mdl})"
                    logger.warning("[Makro Analiz] %s yaniti %s; siradaki model deneniyor.", mdl, kalite)
                    time.sleep(3)
                    continue
                dogrulanmis = _metin_dogrula_ve_kaydet(
                    icerik, " / makro analiz", snapshot=snapshot,
                    uydurma_esigi=UYDURMA_ESIGI, en_iyi=en_iyi)
                if dogrulanmis is None:
                    son_hata = f"uydurma yogun yanit ({mdl})"
                    logger.warning("[Makro Analiz] %s yaniti cok sayida hatali sayi iceriyordu; reddedilip siradaki model deneniyor.", mdl)
                    time.sleep(3)
                    continue
                return dogrulanmis
            son_hata = "bos yanit"
        except Exception as e:
            son_hata = str(e)[:200]
            logger.warning("[Makro Analiz] %s basarisiz: %s", mdl, son_hata)
            time.sleep(3)
    if son_hata is None:
        son_hata = "glm bos yanit"
    logger.warning("[Makro Analiz] GLM metin uretmedi (%s); yedek denenir: %s",
                   son_hata, "AMD" if yedek_amd else "yedek kapali")

    # --- Yedek: AMD DeepSeek-V4-Flash (llm_call altyapisiyla AMD havuzu) ---
    if yedek_amd:
        if client is None:
            logger.warning("[Makro Analiz] AMD istemcisi yok (AMD_API_KEY); yedek kullanilamadi.")
        else:
            try:
                amd_model = AMD_MODEL_LIST[0] if AMD_MODEL_LIST else AMD_MODEL
                logger.info("[Makro Analiz] AMD yedek cagrisi (%s; NVID/OR/Groq rotasyonu)", amd_model)
                # 2026-09-29: AMD havuzu sabah boyu timeout'ta, GLM de "Connection
                # 2026-09-29: AMD havuzu sabah boyu timeout'ta, GLM de "Connection
                # error" verince makro uretilemedi. Son care AMD/ZAI'yi (ustte iki
                # asamada zaten tukendiler) tekrar denemek yerine hic denenmemis
                # NVIDIA/OpenRouter havuzlarina gider; her ReadTimeout ~4 dk
                # oldugundan ayni havuzlari tekrar denemek butceyi bosuna yakar.
                # 2026-10-06: Groq (YEDEK) cikarildi — makro promptu ~10 bin token
                # oldugu icin Groq 8K TPM limitine HER SEFERINDE 413 veriyor ve
                # firtina gunlerinde garanti bos deneme yaratıyordu.
                icerik = _llm_call_ic(prompt, max_deneme=6, fallback_on_fail=False,
                                      sirasi=("MISTRAL", "NVID", "OR"),
                                      dogrulama=lambda m: _makro_eksik_mi(m) is None)
                if icerik and icerik.strip():
                    eksik = _makro_eksik_mi(icerik)
                    if eksik:
                        son_hata = f"{son_hata} / amd yarim yanit: {eksik}"
                        logger.warning("[Makro Analiz] AMD yedek yaniti yarim (%s).", eksik)
                    else:
                        icerik = rapor_son_islem(icerik)
                        dogrulanmis = _metin_dogrula_ve_kaydet(
                            icerik, " / makro analiz", snapshot=snapshot,
                            uydurma_esigi=UYDURMA_ESIGI, en_iyi=en_iyi)
                        if dogrulanmis is None:
                            son_hata = f"{son_hata} / uydurma yogun yanit (yedek)"
                            logger.warning("[Makro Analiz] Yedek yanit da cok sayida hatali sayi iceriyordu; reddedildi.")
                        else:
                            return dogrulanmis
                son_hata = f"{son_hata} / amd bos yanit"
            except Exception as e:
                son_hata = str(e)[:200]
                logger.warning("[Makro Analiz] AMD yedek basarisiz: %s", son_hata)
    # Son çare yayını (2026-10-06): tüm adaylar uydurma eşiğine takıldıysa,
    # EN AZ düzeltme gerektiren aday, görünür uyarı rozetiyle yayımlanır —
    # "rapor hiç yok"tan iyidir; rozet düşük güvenilirliği açıkça bildirir.
    # Tavan: eşiğin 2 katı; üstündeki adaylar yayımlanmayacak kadar bozuk sayılır.
    son_care_esik = UYDURMA_ESIGI * 2
    if en_iyi and en_iyi.get("adet", 10 ** 9) <= son_care_esik:
        uyari = ("> ⚠️ **Düşük güvenilirlik sürümü:** Bu sayfa, üretim denemelerinin tamamı "
                 f"kalite eşiğine takıldığı için en az düzeltme gerektiren adaydan ({en_iyi['adet']} "
                 "sayı/isim otomatik düzeltildi) son çare olarak yayımlanmıştır. Düzeltmeler "
                 "uygulandı ama metin kalite kapısından geçemedi; rakamlar yine de hatalı olabilir. "
                 "Metin akıcılığı standart yayından düşüktür.\n\n")
        logger.warning("[Makro Analiz] son care yayini: %d duzeltmeli aday rozetle yayimlaniyor.", en_iyi["adet"])
        return uyari + en_iyi["metin"]
    logger.error("[Makro Analiz] metin uretilemedi (GLM/AMD): %s", son_hata)
    return None


workflow = StateGraph(AgentState)
workflow.add_node("news", news_agent)
workflow.add_node("technical", technical_agent)
workflow.add_node("fundamental", fundamental_agent)
workflow.add_node("cio", master_cio_agent)
workflow.add_node("summary", summary_agent)
workflow.add_node("portfolio", portfolio_agent)
workflow.set_entry_point("news")
workflow.add_edge("news", "technical")
workflow.add_edge("technical", "fundamental")
workflow.add_edge("fundamental", "cio")
workflow.add_edge("cio", "summary")
workflow.add_edge("summary", "portfolio")
workflow.add_edge("portfolio", END)
app = workflow.compile()

# ---------- ORTAK SITE TASARIMI ----------
SITE_URL = "https://borsa-raporlari.pages.dev/"




def _tr_bicim(metin):
    """1,234.56 -> 1.234,56 (Turkce sayi bicimi)."""
    return metin.replace(",", "@").replace(".", ",").replace("@", ".")


def _ts(x, hane=2):
    """Turkce binlik ayracli sayi: 1234.5 -> 1.234,50"""
    try:
        return _tr_bicim(f"{x:,.{hane}f}")
    except Exception:
        return str(x)


def _ts0(x):
    return _ts(x, 0)


def _ts1(x):
    return _ts(x, 1)


def _ty(x, hane=2):
    """Isaretli Turkce sayi/yuzde: 1.25 -> +1,25"""
    try:
        return _tr_bicim(f"{x:+,.{hane}f}")
    except Exception:
        return str(x)


def _tyy(x, hane=2):
    """Yuzde bicimi, TR konvansiyonu: 1.25 -> %1,25 | -1.25 -> -%1,25

    `%` isaretin sagina, sayinin soluna yazilir; arti isareti dusurulur
    (yonu `_renk()` sinifi tasir). `_ty()` isaretli sayi uretir ve `%`
    sonuna eklendiginde `+1,25%` gibi Ingilizce bicim cikiyordu.
    """
    try:
        x = float(x)
    except (TypeError, ValueError):
        # Birim yine de yazilir: eski `{_ty(X)}%` sablonu da dusurmuyordu.
        return "%" + str(x)
    return ("-" if x < 0 else "") + "%" + _tr_bicim(f"{abs(x):,.{hane}f}")


def _tyy1(x):
    return _tyy(x, 1)


def _ty1(x):
    return _ty(x, 1)


def _guzel_url(yol):
    """Cloudflare Pages, .html'li adresleri uzantısız adrese 308 ile
    yonlendirir. Canonical/og:url/sitemap adresleri bu hedefle ayni olsun
    diye yol guzel (uzantisiz) biçime cevrilir: 'hisse/index.html' ->
    'hisse/', 'raporlar/x.html' -> 'raporlar/x'."""
    yol = re.sub(r"index\.html$", "", yol or "")
    return re.sub(r"\.html$", "", yol)
SITE_ADI = "BIST 30 Günlük Raporlar"

# ---------- INDEXNOW (Bing/Yandex/Seznam/Naver aninda indeksleme) ----------
# Hesap/anahtar YOK: kok dizine bir anahtar dosyasi koyar, sayfalar degistiginde
# api.indexnow.org'ya ping atariz. Bing, Yandex, Seznam ve Naver bu protokolle
# sayfalari kendi tarayicilarini beklemek yerine dakikalar icinde alir.
# (Google ve Baidu IndexNow kullanmaz; onlar icin dogrulama meta etiketleri
# asagida ENV ile desteklenir.)
INDEXNOW_KEY = "ba8235ea226b9c95831f13f37a9e223f"
INDEXNOW_ANA_SAYFALAR = [
    "index.html", "derin-analiz.html", "makro-analiz.html", "teknik-analiz.html",
    "borsapy-analiz.html", "portfoy.html", "haftasonu.html",
]


def indexnow_ping(url_yollari):
    """Degisen URL'leri IndexNow'ya bildirir (hata raporu uretimini bozmaz).

    Girdi esnek: goreli yol ("derin-analiz.html"), kok yolu ("/index.html")
    veya tam URL kabul eder. 2026-10-02: gunluk bot sitemap'ten okudugu TAM
    URL'leri gonderiyordu; asagida SITE_URL tekrar eklenince "site/https://
    site/..." cift on ekiyle 475 adres bosuna gidiyordu. Ayrica .html son
    eki kaldirilarak canonical (uzantisiz) adres gonderilir; site zaten
    308 ile uzantisiz adrese yonlendirir.
    """
    kok = SITE_URL.rstrip("/")
    temiz = []
    for u in url_yollari:
        u = (u or "").strip()
        if not u:
            continue
        if u.startswith("http://") or u.startswith("https://"):
            tam = u
        else:
            tam = kok + ("/" + u.lstrip("/"))
        # Sadece kendi alan adimizdaki adresleri canonical'a cevir
        if tam == kok or tam.startswith(kok + "/"):
            yol = tam[len(kok):]
            if yol.endswith("/index.html"):
                yol = yol[: -len("index.html")]
            elif yol.endswith(".html"):
                yol = yol[: -len(".html")]
            tam = kok + (yol or "/")
        temiz.append(tam)
    url_yollari = temiz
    if not url_yollari:
        return
    try:
        import urllib.request
        veri = json.dumps({
            "host": SITE_URL.split("//", 1)[1].rstrip("/"),
            "key": INDEXNOW_KEY,
            "keyLocation": SITE_URL + INDEXNOW_KEY + ".txt",
            "urlList": url_yollari,
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://api.indexnow.org/indexnow", data=veri,
            headers={"Content-Type": "application/json; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=20) as r:
            logger.info("[IndexNow] ping HTTP %s (%d URL)", r.status, len(url_yollari))
    except Exception as e:
        logger.warning("[IndexNow] ping basarisiz (sorun degil): %s", e)


# Panelden alinan dogrulama kodlari (tasarim geregi herkese acik degerlerdir;
# ENV ile degistirilebilir: GOOGLE/BING/BAIDU_SITE_DOGRULAMA)
SABIT_DOGRULAMALAR = {
    "google-site-verification": "M6bvKkbe_v88vv_A9tLmapgiWTO6KBafKoHVWX_qwjY",
}


def _dogrulama_etiketleri():
    """Arama motoru sahiplik dogrulama meta etiketleri.
    Sabitler + ENV secret'lari birlesir; ikisi de bossa etiket eklenmez."""
    etiket = ""
    for env_adi, meta_adi in (
        ("GOOGLE_SITE_DOGRULAMA", "google-site-verification"),
        ("BING_SITE_DOGRULAMA", "msvalidate.01"),
        ("BAIDU_SITE_DOGRULAMA", "baidu-site-verification"),
        ("YANDEX_SITE_DOGRULAMA", "yandex-verification"),
    ):
        deger = (os.environ.get(env_adi) or "").strip() or SABIT_DOGRULAMALAR.get(meta_adi, "")
        if deger:
            etiket += f'<meta name="{meta_adi}" content="{deger}">\n'
    return etiket


# ---------- SESLI RAPOR (Edge-TTS, ucretsiz Microsoft sinir sesleri) ----------
# Gunluk rapor her sabah MP3 olarak da okunur (tr-TR sinir sesi, ~48kbps).
# Ayrıca her rapor/derin sayfasinda tarayici sesiyle "Dinle" dugmesi var
# (Web Speech API — ses dosyasi olmasa bile calisir).
TTS_SESI = os.environ.get("TTS_SESI") or "tr-TR-EmelNeural"


# Sesli okumada ticker ve kısaltmaların doğal telaffuzu
HISSE_ADLARI = {
    "AEFES": "Anadolu Efes", "AKBNK": "Akbank", "ASELS": "Aselsan",
    "ASTOR": "Astor Enerji", "BIMAS": "BİM",
    "EKGYO": "Emlak Konut GYO", "ENKAI": "Enka İnşaat", "EREGL": "Ereğli Demir Çelik",
    "FROTO": "Ford Otosan", "GARAN": "Garanti BBVA", "GUBRF": "Gübre Fabrikaları",
    "ISCTR": "İş Bankası", "KCHOL": "Koç Holding", "KRDMD": "Kardemir",
    "MGROS": "Migros", "PETKM": "Petkim", "PGSUS": "Pegasus",
    "SAHOL": "Sabancı Holding", "SASA": "Sasa Polyester", "SISE": "Şişecam",
    "TAVHL": "TAV Havalimanları", "TCELL": "Turkcell", "THYAO": "Türk Hava Yolları",
    "TOASO": "Tofaş", "TRALT": "Türk Altın İşletmeleri", "TRMET": "TR Anadolu Metal",
    "TTKOM": "Türk Telekom",
    "TUPRS": "Tüpraş", "VAKBN": "Vakıfbank", "YKBNK": "Yapı Kredi",
}


# Sesli okunusu yazilisindan farkli olan kelimeler (kullanici karari 23.10:
# "TCELL'i Türksel diye okusun"). Yayin HTML'i ve LLM istemleri resmi adi
# kullanmaya devam eder; yalnizca _konusma_metni_normalize bu sozlugu uygular.
_TTS_OKUNUS = {"TCELL": "Türksel", "Turkcell": "Türksel"}


def _konusma_metni_normalize(metin):
    """Sesli okuma öncesi kısaltma ve ticker'ları doğal söylenişe çevirir:
    'BIST' -> 'Borsa İstanbul', 'TUPRS' -> 'Tüpraş' vb. (kelime sınırlı)."""
    metin = re.sub(r"\bBIST\b", "Borsa İstanbul", metin)
    for kod, ad in HISSE_ADLARI.items():
        metin = re.sub(r"\b" + re.escape(kod) + r"\b", _TTS_OKUNUS.get(kod, ad), metin)
    for kelime, okunus in _TTS_OKUNUS.items():
        metin = re.sub(r"\b" + re.escape(kelime) + r"\b", okunus, metin)
    return metin


def _enflasyon_fakt(snapshot=None):
    """Snapshot'taki TR yillik enflasyonunu tek kaynak olarak dondurur."""
    try:
        snapshot = snapshot or makro_snapshot_cek()
        enflasyon, _, _ = makro_veri.rate_maps(snapshot)
        yuzde = float(enflasyon["tr"])
        metin = ("%.2f" % yuzde).rstrip("0").rstrip(".").replace(".", ",")
        rec = next(r for r in snapshot["records"]
                   if r["country_code"] == "TR"
                   and r["indicator"] == "inflation_yoy")
        return {"yuzde": yuzde, "metin": f"%{metin}",
                "donem": rec["period"]}
    except (KeyError, StopIteration, TypeError, ValueError):
        logger.warning("[Dogrulama] snapshot'ta TR enflasyonu yok.")
        return None


# Dogrulama istatistikleri: metrik_dosyasi_yaz bunlari data/metrics/latest.json
# icindeki "dogrulama" anahtarina yazar (izleme sayfasinin gosterdigi).
DOGRULAMA_IST = {"isim": 0, "enflasyon": 0, "toplam_metin": 0, "endeks": 0,
                 "endeks_uyari": 0, "faiz": 0, "makro": 0, "piyasa": 0,
                 "reel_fisher": 0, "dolar": 0, "cari": 0,
                 "olasilik": 0, "olasilik_uyari": 0, "yilliklastirma": 0,
                 "yuva_bagli": 0, "evren_disi_isim": 0,
                 "sinyal": 0, "adx": 0,
                 # Golge metrik (2026-11-13): duzeltmelerden sonra kalan,
                 # hicbir gercek degere eslesmeyen sayilar. REDDEDICI DEGIL —
                 # once olcum biriktirilir, esik sonra konur.
                 "yetim_sayi": 0, "yetim_sayi_metin": 0,
                 # Sayi bicim kapisi (2026-11-21 denetim D-1/D-2/D-3/D-19):
                 # onarilamayan bozuk sayi bicimi sayisi. REDDEDICI.
                 "sayi_bicim": 0,
                 "son_guncelleme": ""}

# Evren disi sirket adlari (2026-11-11): LLM'in BIST 30 evreni disinda
# sirket anmasi yalnizca UYARIDIR — metin degismez (canli vakit: makro
# analizde Arçelik/Vestel örnekleri). Liste calisma aninda HISSE_ADLARI
# ile suzülür; evrene sonradan giren bir ad listeden kendiliginden düşer.
EVREN_DISI_MARKALAR = [m for m in ("Arçelik", "Vestel", "Beko", "Ülker")
                       if m not in set(HISSE_ADLARI.values())]


def _faiz_oranlari(snapshot=None):
    """Snapshot'taki ulke bazli politika faizlerini dondurur."""
    snapshot = snapshot or makro_snapshot_cek()
    _, faiz, _ = makro_veri.rate_maps(snapshot)
    return faiz or None


def _enflasyon_oranlari(snapshot=None):
    """Snapshot'taki ulke bazli yillik enflasyonlari dondurur."""
    snapshot = snapshot or makro_snapshot_cek()
    enflasyon, _, _ = makro_veri.rate_maps(snapshot)
    return enflasyon or None


def _endeks_seviyeleri():
    """Dogrulama icin XU030/XU100 gercek seviyelerini dondurur (alinamazsa eksik kalir)."""
    seviyeler = {}
    try:
        pv = piyasa_verisi() or {}
        if pv.get("XU030", {}).get("son"):
            seviyeler["30"] = float(pv["XU030"]["son"])
    except Exception:
        pass
    try:
        pv = pv or (piyasa_verisi() or {})
        if pv.get("XU100", {}).get("son"):
            seviyeler["100"] = float(pv["XU100"]["son"])
    except Exception:
        pass
    return seviyeler


def _bugunun_sinyalleri():
    """Teknik taramanin genel sinyal haritasi: {hisse: 'AL'|'NÖTR'|...}.

    Anlati metnindeki sinyal siniflarini tabloya hizalamak icin (2026-11-07
    denetim: GARAN tabloda AL, anlatida GÜÇLÜ AL). Bugunun dosyasindan geriye
    dogru son 7 gune bakar; hicbiri yoksa None (kural devre disi)."""
    bugun = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).date()
    for geri in range(7):
        yol = os.path.join("data", "teknik",
                           (bugun - timedelta(days=geri)).isoformat() + ".json")
        try:
            with open(yol, encoding="utf-8") as f:
                veri = json.load(f)
            return {h["hisse"]: h.get("genel") for h in veri
                    if isinstance(h, dict) and h.get("hisse") and h.get("genel")}
        except (OSError, ValueError):
            continue
    return None


def _metin_dogrula_ve_kaydet(metin, etiket="", snapshot=None, uydurma_esigi=None, en_iyi=None,
                             sinyaller=None):
    """Yayin oncesi deterministik dogrulama; ayni snapshot promptla paylasilir.

    uydurma_esigi verilirse (derin/makro analiz): dogrulamanin duzeltmek
    zorunda kaldigi sayi/isim sayisi esigi asarsa yanit REDDEDILIR (None
    doner) ve cagiran taraf siradaki modele gecer. Cerceve disindaki
    rakamlarin da uydurulmus olacagi varsayimiyla hareket edilir
    (2026-09-29 kullanici karari: glm-5.3 disi modeller asiri uyduruyor;
    ayni gunun makro analizinde 34 duzeltme yapilmak zorunda kalindi).
    """
    snapshot = snapshot or makro_snapshot_cek()
    enflasyon_oranlari, faiz_oranlari, gostergeler = makro_veri.rate_maps(snapshot)
    piyasa_serileri = makro_veri.piyasa_map(snapshot)
    # Turetilmis metrikler (2026-11-04, architect S1): Fisher reel faiz, kur-
    # duzeltmeli gunluk USD getirisi ve cari denge yonu KOD tarafinda hesap-
    # lanir; ayni degerler hem duzelticilere hem izinli evrene gider.
    turetilmis = makro_veri.turetilmis_degerler(snapshot)
    enflasyon = _enflasyon_fakt(snapshot)
    try:

        # Endeks seviyesi: XU030 gunluk kapanisi (piyasa_verisi proses icinde
        # bir kez hesaplanir). Rapor metninde bunun disindaki seviyeler
        # (or. 4.200) otomatik olarak dogru degerle degistirilir.
        endeks = None
        try:
            pv = piyasa_verisi() or {}
            if pv.get("XU030", {}).get("son"):
                endeks = float(pv["XU030"]["son"])
        except Exception:
            endeks = None
        # GERCEK DEGER EVRENI (2026-10-07): dogrulayici artik snapshot'ta
        # VAR olan hicbir sayiyi baska degerle degistiremez (canli vakit:
        # %3,4 ABD enflasyonu TR'nin %29,73'iyle 'duzeltilmisti').
        izinli = set(makro_veri.deger_evreni(snapshot))
        izinli.update(faiz_oranlari.values())
        izinli.update(enflasyon_oranlari.values())
        if enflasyon:
            izinli.add(float(enflasyon["yuzde"]))
        endeks_map = _endeks_seviyeleri()
        izinli.update(float(v) for v in endeks_map.values() if v)
        # Turetilmis TUM sayilar da gercek sayilir (2026-11-04, architect S1):
        # LLM kilitli cerceveden aynen kopyaladiginda (or. "reel faiz %4,83",
        # "dolar bazinda +0,51") dogrulayici bunlari baska degerle
        # degistirmesin; yanlis-pozitif / gereksiz-duzeltme artmasin.
        for f_turev in (turetilmis.get("reel_fisher") or {}).values():
            for alan in ("tam", "yaklasik"):
                if isinstance(f_turev.get(alan), (int, float)):
                    izinli.add(float(f_turev[alan]))
        izinli.update(float(v) for v in
                      (turetilmis.get("usd_getiri_gunluk") or {}).values()
                      if isinstance(v, (int, float)))
        cari_turev = turetilmis.get("cari_denge") or {}
        if isinstance(cari_turev.get("deger"), (int, float)):
            izinli.add(float(cari_turev["deger"]))
        sonuc = dogrulama.metin_dogrula(
            metin, HISSE_ADLARI, enflasyon["yuzde"] if enflasyon else None,
            endeks_seviyesi=endeks, faiz_oranlari=faiz_oranlari,
            enflasyon_oranlari=enflasyon_oranlari,
            enflasyon_aylik_oranlari=makro_veri.inflation_mom_map(snapshot),
            makro_gostergeleri=gostergeler,
            piyasa_serileri=piyasa_serileri,
            endeks_seviyeleri=endeks_map,
            izinli_degerler=sorted(izinli),
            reel_fisher=turetilmis.get("reel_fisher"),
            usd_getiri=turetilmis.get("usd_getiri_gunluk"),
            cari_denge=turetilmis.get("cari_denge"))
        # Sinyal sinifi + ADX metin kurallari (2026-11-07 denetim): tabloya
        # hizalama kosmetik duzeltmedir — uydurma esigine SAYILMAZ.
        sonuc["sinyal_duzeltme"] = []
        sonuc["adx_duzeltme"] = []
        if sinyaller:
            sonuc["metin"], sonuc["sinyal_duzeltme"] = dogrulama.sinyal_sinif_duzelt(
                sonuc["metin"], sinyaller)
        sonuc["metin"], sonuc["adx_duzeltme"] = dogrulama.adx_metin_duzelt(sonuc["metin"])
        if (sonuc["isim_duzeltme"] or sonuc["enflasyon_duzeltme"]
                or sonuc["endeks_duzeltme"] or sonuc["faiz_duzeltme"]
                or sonuc["makro_duzeltme"] or sonuc["piyasa_duzeltme"]
                or sonuc["reel_fisher_duzeltme"] or sonuc["dolar_duzeltme"]
                or sonuc["cari_duzeltme"]
                or sonuc.get("olasilik_duzeltme")
                or sonuc.get("yilliklastirma_duzeltme")):
            DOGRULAMA_IST["isim"] += len(sonuc["isim_duzeltme"])
            DOGRULAMA_IST["enflasyon"] += len(sonuc["enflasyon_duzeltme"])
            DOGRULAMA_IST["endeks"] += len(sonuc["endeks_duzeltme"])
            DOGRULAMA_IST["faiz"] += len(sonuc["faiz_duzeltme"])
            DOGRULAMA_IST["makro"] += len(sonuc["makro_duzeltme"])
            DOGRULAMA_IST["piyasa"] += len(sonuc["piyasa_duzeltme"])
            DOGRULAMA_IST["reel_fisher"] += len(sonuc["reel_fisher_duzeltme"])
            DOGRULAMA_IST["dolar"] += len(sonuc["dolar_duzeltme"])
            DOGRULAMA_IST["cari"] += len(sonuc["cari_duzeltme"])
            DOGRULAMA_IST["olasilik"] += len(sonuc.get("olasilik_duzeltme", []))
            DOGRULAMA_IST["yilliklastirma"] += len(
                sonuc.get("yilliklastirma_duzeltme", []))
            for yanlis, dogru, kod in sonuc["isim_duzeltme"]:
                logger.warning("[Dogrulama%s] sirket adi duzeltildi: '%s' -> '%s (%s)'",
                               etiket, yanlis, dogru, kod)
            for eski, yeni in sonuc["enflasyon_duzeltme"]:
                logger.warning("[Dogrulama%s] enflasyon sayisi duzeltildi: %s -> %s",
                               etiket, eski, yeni)
            for eski, yeni in sonuc["faiz_duzeltme"]:
                logger.warning("[Dogrulama%s] politika faizi duzeltildi: %s -> %s",
                               etiket, eski, yeni)
            for gosterge, eski, yeni in sonuc["makro_duzeltme"]:
                logger.warning("[Dogrulama%s] %s sayisi duzeltildi: %s -> %s",
                               etiket, gosterge, eski, yeni)
            for etiket, eski, yeni in sonuc["piyasa_duzeltme"]:
                logger.warning("[Dogrulama%s] piyasa %s duzeltildi: %s -> %s",
                               etiket, etiket, eski, yeni)
            for eski, yeni in sonuc["endeks_duzeltme"]:
                logger.warning("[Dogrulama%s] endeks seviyesi duzeltildi: %s -> %s",
                               etiket, eski, yeni)
            for eski, yeni in sonuc["reel_fisher_duzeltme"]:
                logger.warning("[Dogrulama%s] reel faiz (Fisher) duzeltildi: %s -> %s",
                               etiket, eski, yeni)
            for eski, yeni in sonuc["dolar_duzeltme"]:
                logger.warning("[Dogrulama%s] dolar bazli getiri duzeltildi: %s -> %s",
                               etiket, eski, yeni)
            for eski, yeni in sonuc["cari_duzeltme"]:
                logger.warning("[Dogrulama%s] cari denge yonu duzeltildi: %s -> %s",
                               etiket, eski, yeni)
            for eski, yeni in sonuc.get("olasilik_duzeltme", []):
                logger.warning("[Dogrulama%s] senaryo olasiligi duzeltildi: ~%s -> ~%s",
                               etiket, eski, yeni)
            for eski, yeni in sonuc.get("yilliklastirma_duzeltme", []):
                logger.warning("[Dogrulama%s] yilliklastirma duzeltildi: %s -> %s",
                               etiket, eski, yeni)
        if sonuc.get("yuva_bagli_duzeltme"):
            DOGRULAMA_IST["yuva_bagli"] += len(sonuc["yuva_bagli_duzeltme"])
            for yazi, tur in sonuc["yuva_bagli_duzeltme"]:
                logger.warning("[Dogrulama%s] yuva-bagli sayi ulke degeriyle "
                               "duzeltildi (%s): %s", etiket, tur, yazi)
        if sonuc.get("olasilik_uyari"):
            DOGRULAMA_IST["olasilik_uyari"] += 1
            logger.warning("[Dogrulama%s] senaryo olasiliklari toplami 100 degil "
                           "ve guvenli sizma adayi yok — metin dokunulmadi, uyari.",
                           etiket)
        # Evren disi sirket adlari: yalnizca izleme — metin degismez.
        for marka in EVREN_DISI_MARKALAR:
            if re.search(r"\b" + re.escape(marka) + r"\b", metin):
                DOGRULAMA_IST["evren_disi_isim"] += 1
                logger.warning("[Dogrulama%s] evren disi sirket adi gecti: %s",
                               etiket, marka)
        for uyari in sonuc.get("endeks_uyari", []):
            DOGRULAMA_IST["endeks_uyari"] += 1
            logger.warning("[Dogrulama%s] seviye mantigi: %s", etiket, uyari)
        for kod, eski, yeni in sonuc["sinyal_duzeltme"]:
            logger.warning("[Dogrulama%s] sinyal sinifi tabloya hizalandi (%s): %s -> %s",
                           etiket, kod, eski, yeni)
        for eski, yeni in sonuc["adx_duzeltme"]:
            logger.warning("[Dogrulama%s] ADX ifadesi duzeltildi: %s -> %s", etiket, eski, yeni)
        DOGRULAMA_IST["sinyal"] += len(sonuc["sinyal_duzeltme"])
        DOGRULAMA_IST["adx"] += len(sonuc["adx_duzeltme"])
        # Sayi bicim kapisi (2026-11-21 denetim D-1/D-2/D-3/D-19): bicimi
        # bozuk sayi ("%35,289,2891", "USD/TRY 50,13.997") deger
        # dogrulayicilarina gorunmez; yayin durdurucu sayilir.
        bicim = sonuc.get("sayi_bicim") or {}
        bicim_adet = int(bicim.get("adet") or 0)
        DOGRULAMA_IST["sayi_bicim"] += bicim_adet
        for eski, yeni in sonuc.get("sayi_bicim_onarim", []):
            logger.warning("[Dogrulama%s] sayi bicimi onarildi: %s -> %s",
                           etiket, eski, yeni)
        for yazi, tur in bicim.get("ornekler", [])[:5]:
            logger.warning("[Dogrulama%s] bozuk sayi bicimi (%s): %s",
                           etiket, tur, yazi)
        duzeltme_sayisi = (len(sonuc["isim_duzeltme"]) + len(sonuc["enflasyon_duzeltme"])
                           + len(sonuc["endeks_duzeltme"]) + len(sonuc["faiz_duzeltme"])
                           + len(sonuc["makro_duzeltme"]) + len(sonuc["piyasa_duzeltme"])
                           + len(sonuc["reel_fisher_duzeltme"])
                           + len(sonuc["dolar_duzeltme"]) + len(sonuc["cari_duzeltme"])
                           + len(sonuc.get("olasilik_duzeltme", []))
                           + len(sonuc.get("yilliklastirma_duzeltme", []))
                           + bicim_adet)
        # Golge metrik (2026-11-13, architect S2): yetim sayi sayisi.
        # REDDEDICI DEGIL — yalnizca metrics'e yazilir ve loglanir. Amac,
        # duzeltme sayisindan BAGIMSIZ bir kalite sinyali biriktirmek:
        # duzeltme sayisi dedektorun ciktisidir, tolerans gevsetilerek
        # dusurulebilir; yetim sayi sayisi toleranstan bagimsizdir.
        # Esik koymak icin once olcum biriktirilmelidir.
        yetim = sonuc.get("yetim_sayi") or {}
        yetim_adet = int(yetim.get("adet") or 0)
        DOGRULAMA_IST["yetim_sayi"] += yetim_adet
        DOGRULAMA_IST["yetim_sayi_metin"] += 1
        if yetim_adet:
            logger.warning("[Dogrulama%s] %d yetim sayi (golge metrik, reddedici "
                           "degil): %s", etiket, yetim_adet,
                           ", ".join(y for y, _ in yetim.get("ornekler", [])[:5]))
        # Bicim hatasi tek basina yayin durdurucudur: onarilamayan bozuk sayi
        # ("%35,289,2891", "50,13.997") metnin bozuldugunun kanitidir; esik
        # beklenmeden reddedilir (2026-11-21 denetim D-1/D-2/D-3).
        if bicim_adet and uydurma_esigi is not None:
            logger.warning("[Dogrulama%s] %d bozuk sayi bicimi: metin REDDEDILDI "
                           "(bicim hatasi tek basina yayin durdurucu).",
                           etiket, bicim_adet)
            print(f"[Uyari] {bicim_adet} bozuk sayi bicimi: yanit reddedildi, "
                  "siradaki model deneniyor...", flush=True)
            return None
        if uydurma_esigi is not None and duzeltme_sayisi > uydurma_esigi:
            # Son çare yayını için en iyi adayı sakla (2026-10-06): düzeltilmiş
            # metin + düzeltme sayısı; çağıran son çareye karar verir.
            if en_iyi is not None and en_iyi.get("adet", 10 ** 9) > duzeltme_sayisi:
                en_iyi.clear()
                en_iyi.update(adet=duzeltme_sayisi, metin=sonuc["metin"])
            logger.warning("[Dogrulama%s] %d sayi/isim duzeltildi (esik %d): "
                           "uydurma yogun yanit REDDEDILDI; siradaki model denenmeli.",
                           etiket, duzeltme_sayisi, uydurma_esigi)
            print(f"[Uyari] {duzeltme_sayisi} sayi/isim duzeltildi (esik {uydurma_esigi}): "
                  "uydurma yogun yanit reddedildi, siradaki model deneniyor...", flush=True)
            return None
        DOGRULAMA_IST["toplam_metin"] += 1
        return sonuc["metin"]
    except Exception as exc:
        logger.exception("[Dogrulama] beklenmeyen hata; metin yayinlanmadi.")
        raise RuntimeError("deterministik dogrulama basarisiz") from exc


def _ses_metni_hazirla(html):
    """HTML raporu okunabilir saga metne cevirir: tablolar atlanir (sesli
    okumada veri tablosu anlamsizdir), etiketler temizlenir, ~12 bin
    karakterle sinirlanir (~12 dk ses)."""
    metin = re.sub(r"<table.*?</table>", " (Tablo verileri için yazılı rapora bakabilirsiniz.) ", html, flags=re.S)
    metin = re.sub(r"<script.*?</script>", " ", metin, flags=re.S)
    metin = re.sub(r"<style.*?</style>", " ", metin, flags=re.S)
    metin = re.sub(r"<h2[^>]*>", " \n\n ", metin)
    metin = re.sub(r"<[^>]+>", " ", metin)
    metin = (metin.replace("&amp;", "&").replace("&lt;", "<")
                  .replace("&gt;", ">").replace("&bull;", ", ")
                  .replace("&middot;", ", "))
    # Bolum sonlarini cumle sonuna cevir (ses motoru orada nefes alsin)
    metin = metin.replace("\n\n", ". ")
    metin = re.sub(r"\s+", " ", metin).strip()
    metin = _konusma_metni_normalize(metin)
    # Telaffuz katmani: XU030/TL/%/binlik sayilarin dogal okunusu (yalnizca
    # ses metni; yayin HTML'i etkilenmez). Kirpmadan ONCE uygulanir.
    try:
        metin = editor.tts_telaffuz(metin)
    except Exception:
        logger.exception("[TTS] telaffuz katmani hata verdi; ham metin okunacak.")
    return metin.strip(" .,;:")[:12000]


def rapor_sesi_uret(html, date_str):
    """Raporu raporlar/{tarih}.mp3 olarak okur: EMA Lightning (yerel motor;
    23.10 kullanici karari "raporlari okuyan da EMA olsun"), atarsa Edge-TTS
    (TTS_SESI). Basarisizlik rapor uretimini ASLA etkilemez (False doner)."""
    metin = _ses_metni_hazirla(html)
    if len(metin) < 200:
        logger.info("[TTS] metin cok kisa; ses uretilmedi.")
        return False
    try:
        import ema_tts
        ema_tts.seslendir(metin, f"raporlar/{date_str}.mp3", hiz=1.0)
        logger.info("[TTS] raporlar/%s.mp3 uretildi (EMA Lightning, %d kr)",
                    date_str, len(metin))
        return True
    except Exception as e:
        logger.warning("[TTS] EMA basarisiz (%s); Edge-TTS yedegine geciliyor",
                       str(e)[:120])
    try:
        import asyncio
        import edge_tts
    except ImportError:
        logger.warning("[TTS] edge-tts kurulu degil; ses uretilmedi.")
        return False

    async def _uret():
        ses = edge_tts.Communicate(metin, TTS_SESI, rate="+8%")
        await ses.save(f"raporlar/{date_str}.mp3")

    try:
        asyncio.run(_uret())
        logger.info("[TTS] raporlar/%s.mp3 uretildi (%s, %d kr)", date_str, TTS_SESI, len(metin))
        return True
    except Exception as e:
        logger.warning("[TTS] ses uretilemedi: %s", e)
        return False


# Ses oynaticisi blogu: eski sayfalarda class="card", yenilerde
# class="card sesli-bulten"; <strong> metni dile gore cevrilir, bu yuzden
# eslesme metne degil <audio ...mp3> ogesine dayanir.
_SES_BLOGU = re.compile(
    r'(?:\r?\n)?<div class="card[^"]*"[^>]*>\s*(?:<strong[^>]*>[^<]*</strong>\s*)?'
    r'<audio[^>]*src="[^"]*\.mp3"[^>]*></audio>\s*</div>',
    re.S)

# Rapor sayfalarinin dil agacindaki kopyalari (ses oynaticisi eslestirmesi).
_SES_SAYFA_DIZINLERI = ("raporlar", "en/reports", "de/berichte", "ru/otchety", "zh/baogao")


def _ses_oynaticilarini_esitle():
    """MP3'u bulunmayan rapor sayfalarindan ses oynaticisini kaldirir.

    _eski_sesleri_temizle() MP3'u silerken oynatici sayfada kaliyordu; sayfa
    var olmayan sese baglanip 404 veriyordu (2026-11-27: 225 kirik baglanti,
    AI Search 4xx). Fail-open: hata rapor uretimini etkilemez.
    """
    kaldirilan = 0
    for dizin in _SES_SAYFA_DIZINLERI:
        if not os.path.isdir(dizin):
            continue
        for ad in os.listdir(dizin):
            if not ad.endswith(".html"):
                continue
            if os.path.exists(os.path.join("raporlar", ad[:-5] + ".mp3")):
                continue
            yol = os.path.join(dizin, ad)
            try:
                with open(yol, encoding="utf-8", newline="") as fh:
                    icerik = fh.read()
                yeni = _SES_BLOGU.sub("", icerik, count=1)
                if yeni == icerik:
                    continue
                with open(yol, "w", encoding="utf-8", newline="") as fh:
                    fh.write(yeni)
                kaldirilan += 1
            except OSError as e:
                logger.warning("[TTS] oynatici kaldirilamadi (%s): %s", yol, e)
    if kaldirilan:
        logger.info("[TTS] ses oynaticisi kaldirildi: %d sayfa", kaldirilan)


def _eski_sesleri_temizle(kal=14):
    """Repo sismesin: son N gunun MP3'u kalir, eskiler silinir.

    Silinen sesin oynaticisi da sayfalardan kaldirilir (404 onleme).
    """
    try:
        dosyalar = sorted(f for f in os.listdir("raporlar") if f.endswith(".mp3"))
        for f in dosyalar[:-kal]:
            os.remove(os.path.join("raporlar", f))
            logger.info("[TTS] eski ses silindi: %s", f)
    except OSError as e:
        logger.warning("[TTS] ses temizligi basarisiz: %s", e)
    _ses_oynaticilarini_esitle()


# CSS tek kaynak: BASE_CSS ve surum damgasi site_css.py'de (asagidaki
# style_css_yaz her kosuda style.css'i bu sabitten yazar).
from site_css import BASE_CSS, CSS_SURUM as _CSS_SURUM

# ---------- GLM TABANLI SAYFA CEVRISI (Google Translate yerine) ----------
# Siteyi ve raporlari ureten yapay zeka (Z.ai GLM) ayni zamanda sayfayi
# cevirir: Puter.js uzerinden calisir, hicbir hesap/anahtar gerekmez,
# ziyaretci kendi ucretsiz Puter kotasin kullanir. Cince basta olmak
# uzere 5 dil + "Turkce'ye don" secenegi.
# ---------- DIL DEGISTIRICI (gercek dil sayfalari) ----------
# Eski Puter tabanli "anlik ceviri" kutusunun yerini alir: her dil icin
# GERCEK baglanti verir (/en/, /de/, /ru/, /zh/). Ceviri, sayfa uretimi
# sirasinda i18n.py tarafindan yapilir; ziyaretci tarafinda ceviri calismaz.
_DILLER = (
    ("tr", "tr", "Türkçe"),
    ("en", "en", "English"),
    ("de", "de", "Deutsch"),
    ("ru", "ru", "Русский"),
    ("zh", "zh-Hans", "简体中文"),
)
_DIL_STIL = (
    "<style>.dil-linkler{display:flex;gap:10px;align-items:center;font-size:12.5px;flex-wrap:wrap}"
    ".dil-linkler a{color:var(--muted);text-decoration:none;border-bottom:1px solid transparent}"
    ".dil-linkler a:hover{color:var(--accent);border-bottom-color:var(--accent)}"
    ".dil-linkler a.aktif{color:var(--accent);font-weight:600}</style>"
)


def _dil_yolu(yol, dil):
    """Ayni sayfanin ilgili dil surumunun adresi (site .html'siz canonical kullaniyor).
    Dil agacinda adlar degisiyorsa (en/reports gibi) esleme uygulanir; hedef dosya
    yoksa bolum hub'ina, o da yoksa dil ana sayfasina duser — secici hicbir zaman
    404'e baglanti uretmez (18.10 kullanici talebi: /en/muhasebe-terimleri 404'i
    ve benzerleri).

    30.10.2026: bolum index'leri (hisse/index.html, radyo/index.html) icin
    "{dil}/{yol}.html" yaninda "{dil}/{yol}/index.html" de aranir. Eski kod
    yalnizca .html'e baktigi icin /hisse/ menusu /en/, /de/, /ru/, /zh/
    ana sayfalarina dusuyordu."""
    p = (yol or "").lstrip("/")
    dizin = p.endswith("/")
    if p.endswith("index.html"):
        p = p[: -len("index.html")]
        dizin = True
    elif p.endswith(".html"):
        p = p[:-5]
    return hedef_url(p, dil, ".", SITE_URL, dizin=dizin)


def _ceviri_widget(kok="", yol=""):
    """Dil degistirici: ayni sayfanin diger dil surumlerine gercek baglanti verir."""
    parcalar = [
        _DIL_STIL,
        '<nav class="dil-linkler" aria-label="Sayfa dili seçin">',
        '<span aria-hidden="true">🌐</span>',
    ]
    for kod, hreflang, ad in _DILLER:
        aktif = ' class="aktif" aria-current="true"' if kod == "tr" else ""
        parcalar.append(
            f'<a href="{_dil_yolu(yol, "" if kod == "tr" else kod)}" '
            f'hreflang="{hreflang}" lang="{hreflang}" data-dil="{kod}"{aktif}>{ad}</a>'
        )
    parcalar.append("</nav>")
    return "\n".join(parcalar)





def _radyo_kutusu(kok=""):
    """Kompakt radyo satiri (2026-09-21): oynat/duraklat + ses ayari + yayin linkleri.
    Arama cubuguyla ayni satirda durur; tam yayin listesi radyo/ sayfasindadir."""
    return f"""
<div class="radyo-mini">
  <button type="button" class="radyo-oynat" id="radyo-btn" aria-label="Oynat / Duraklat">\u25B6</button>
  <audio id="radyo-ses" preload="none"></audio>
  <input type="range" id="radyo-ses-ayar" class="radyo-ses" min="0" max="100" value="80" aria-label="Ses seviyesi" title="Ses">
  <span class="radyo-linkler"><a href="{kok}radyo/index.html">\U0001F4FB T\u00fcm yay\u0131nlar &amp; Podcast sayfas\u0131</a> <span class="ayrac">\u2022</span> <a href="{kok}radyo/podcast.xml">Podcast</a> · <a href="{kok}raporlar.xml">RSS</a></span>
  <span class="radyo-uyari">Yaln\u0131zca dinlemek i\u00e7indir \u2022 Yapay zek\u00e2 sunuculu b\u00fclten \u2022 Bilgilendirme ama\u00e7l\u0131d\u0131r, yat\u0131r\u0131m tavsiyesi de\u011fildir.</span>
</div>
<script>
(function(){{
  var btn=document.getElementById('radyo-btn'), ses=document.getElementById('radyo-ses'),
      ayar=document.getElementById('radyo-ses-ayar'), kok='{kok}';
  if(!btn||!ses) return;
  if(ayar){{ ses.volume=(parseInt(ayar.value,10)||80)/100; }}
  var hazir=false;
  function hazirla(geri){{
    if(hazir) return geri();
    fetch(kok+'radyo/indeks.json').then(function(r){{return r.json();}}).then(function(d){{
      var l=(d&&d.bolumler)||[];
      if(l.length&&l[0].dosya){{ ses.src=kok+l[0].dosya; }}
      hazir=true; geri();
    }}).catch(function(){{ hazir=true; geri(); }});
  }}
  btn.addEventListener('click',function(){{
    if(ses.paused){{ hazirla(function(){{ var p=ses.play(); if(p&&p.catch){{p.catch(function(){{}});}} }}); }}
    else {{ ses.pause(); }}
  }});
  ses.addEventListener('play',function(){{ btn.textContent='\u275A\u275A'; btn.setAttribute('aria-label','Duraklat'); }});
  ses.addEventListener('pause',function(){{ btn.textContent='\u25B6'; btn.setAttribute('aria-label','Oynat'); }});
  if(ayar){{ ayar.addEventListener('input',function(){{ ses.volume=(parseInt(ayar.value,10)||0)/100; }}); }}
}})();
</script>
"""

_SITE_ARAMA_KUTUSU = """
<div class="arama-kutusu">
    <div style="display: flex; gap: 8px;">
        <input type="text" id="site-arama-giris" aria-label="Site içi arama" placeholder="Hisse, konu veya tarih ara…" style="flex: 1; padding: 6px 10px; border: 1px solid var(--line); border-radius: 6px; font-size: 13px; background: var(--card); color: var(--ink);" onkeypress="if(event.key === 'Enter') siteAra();">
        <button onclick="siteAra()" id="site-arama-btn" style="background: #0f766e; color: white; border: none; padding: 6px 12px; border-radius: 4px; cursor: pointer; font-weight: 600;">Ara</button>
    </div>
    <div id="site-arama-sonuc" style="display: none; margin-top: 10px; border-top: 1px solid var(--line); padding-top: 8px; max-height: 320px; overflow-y: auto;"></div>
</div>
<script>
(function() {
  var KOK = '{KOK}';
  var INDEKS = null;

  function normalize(s) {
    var harita = { 'ı': 'i', 'İ': 'i', 'I': 'i', 'ğ': 'g', 'Ğ': 'g', 'ü': 'u', 'Ü': 'u',
                   'ş': 's', 'Ş': 's', 'ö': 'o', 'Ö': 'o', 'ç': 'c', 'Ç': 'c',
                   'â': 'a', 'î': 'i', 'û': 'u', 'â': 'a' };
    s = String(s).toLowerCase().replace(/\\u0307/g, '');
    return s.replace(/[ıİIğĞüÜşŞöÖçÇâîû]/g, function(h) { return harita[h] || h; });
  }

  function indeksYukle() {
    if (INDEKS) return Promise.resolve(INDEKS);
    return fetch(KOK + 'site-arama.json?t=' + Date.now())
      .then(function(r) { return r.json(); })
      .then(function(d) { INDEKS = d; return d; });
  }

  function kacKez(haystack, needle) {
    if (!needle) return 0;
    var sayi = 0, i = 0, h = normalize(haystack), n = normalize(needle);
    while ((i = h.indexOf(n, i)) !== -1) { sayi++; i += n.length; }
    return sayi;
  }

  function kac(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }

  function vurgula(metin, terimler) {
    var h = normalize(metin);
    if (h.length !== metin.length) return null;
    var aralik = [];
    terimler.forEach(function(t) {
      var n = normalize(t);
      if (!n) return;
      var i = 0;
      while ((i = h.indexOf(n, i)) !== -1) { aralik.push([i, i + n.length]); i += n.length; }
    });
    if (!aralik.length) return null;
    aralik.sort(function(a, b) { return a[0] - b[0]; });
    var birlesik = [];
    aralik.forEach(function(r) {
      var son = birlesik[birlesik.length - 1];
      if (son && r[0] <= son[1]) son[1] = Math.max(son[1], r[1]);
      else birlesik.push(r.slice());
    });
    var cikti = '', pos = 0;
    birlesik.forEach(function(r) {
      cikti += kac(metin.slice(pos, r[0])) + '<mark>' + kac(metin.slice(r[0], r[1])) + '</mark>';
      pos = r[1];
    });
    return cikti + kac(metin.slice(pos));
  }

  function kacHtml(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }

  function soruMu(q) {
    if (/\\?\\s*$/.test(q)) return true;
    return /nasil|nedir|neden|ne kadar|kac|ne zaman|yukseldi|dustu|oneri|tavsiye|hangi|kartir|kimdir/i.test(normalize(q));
  }

  function asistanBagla(panel, q, kok) {
    var blok = document.createElement('div');
    blok.style.cssText = 'margin:0 0 10px; padding:8px 10px; border:1px solid #dbeafe; background:#eff6ff; border-radius:6px';
    blok.innerHTML = '<div style="font-size:12.5px; color:#1d4ed8; font-weight:600">🤖 Sorunuz asistana iletildi&hellip; (10-30 sn)</div>';
    panel.insertBefore(blok, panel.firstChild);
    fetch(kok + 'api/asistan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ soru: q }) })
      .then(function(r) { return r.json().then(function(j) { return { kod: r.status, j: j }; }); })
      .then(function(o) {
        var c = '';
        if (o.kod === 200 && o.j.cevap) {
          c = '<div style="white-space:pre-wrap; font-size:13px; line-height:1.55">' + kacHtml(o.j.cevap) + '</div>';
          if (o.j.uyari) c += '<div style="color:#b45309; font-size:12px; margin-top:6px">' + kacHtml(o.j.uyari) + '</div>';
          var kay = o.j.kaynaklar || [];
          if (kay.length) {
            c += '<div style="font-size:12px; margin-top:6px">Kaynaklar: ';
            kay.forEach(function(kk, i) { c += (i ? ' &middot; ' : '') + '<a href="' + kacHtml(kk.url || '') + '">' + kacHtml(kk.baslik || '') + '</a>'; });
            c += '</div>';
          }
        } else {
          c = '<span style="color:#b91c1c; font-size:12.5px">' + kacHtml(o.j.hata || 'Asistan şu anda yanıt vermedi.') + '</span>';
        }
        blok.innerHTML = '<div style="font-size:12px; color:#1d4ed8; font-weight:600; margin-bottom:4px">🤖 Asistan yanıtı</div>' + c;
      })
      .catch(function() {
        blok.innerHTML = '<span style="color:#b91c1c; font-size:12.5px">Asistan şu anda yanıt vermedi.</span>';
      });
  }

  window.siteAra = function() {
    var giris = document.getElementById('site-arama-giris');
    var panel = document.getElementById('site-arama-sonuc');
    var q = (giris.value || '').trim();
    if (!q) { panel.style.display = 'none'; return; }
    panel.style.display = 'block';
    panel.innerHTML = '<span style="color:#94a3b8;font-size:13px">Aranıyor...</span>';
    var akilliKutu = '<div id="akilli-blok" style="margin:0 0 10px;padding:8px 9px;background:rgba(15,118,110,0.07);border:1px solid var(--line);border-radius:8px"><span style="color:#94a3b8;font-size:12px">🧠 Anlam araması yapılıyor&hellip;</span></div>';
    var akilliIcerik = null, akilliBitti = false, yerelSon = null;
    function ciz() {
      if (yerelSon === null) return;
      panel.innerHTML = (akilliBitti ? (akilliIcerik || '') : akilliKutu) + yerelSon;
    }
    fetch('/api/ara?q=' + encodeURIComponent(q), { cache: 'no-store' })
      .then(function(r) { if (!r.ok) throw 0; return r.json(); })
      .then(function(v) {
        var KA = { 'gunluk-rapor': 'Günlük', 'derin-analiz': 'Derin', 'makro-analiz': 'Makro', 'haftasonu': 'Hafta sonu', 'egitim': 'Okul', 'sozluk': 'Sözlük', 'terimler': 'Terimler', 'muhasebe-terimleri': 'Muhasebe', 'muhasebe-terimleri-grup': 'Muhasebe', 'hisse-detay': 'Hisse', 'temettu': 'Temettü' };
        var liste = ((v && v.sonuc) || []).slice(0, 3);
        if (liste.length) {
          var ik = '<div style="font-size:11.5px;color:#0f766e;font-weight:700;margin-bottom:6px">🧠 ANLAM ARAMASI</div>';
          liste.forEach(function(s) {
            var oz = kac(String(s.icerik || '').slice(0, 110));
            ik += '<div style="margin-bottom:6px"><a href="' + kac(s.url || '#') + '" style="font-weight:600;font-size:13px">' + kac(s.baslik || 'Rapor') + '</a>' +
                  ' <span style="color:#64748b;font-size:11px">' + kac(KA[s.kaynak] || s.kaynak || '') + (s.tarih ? ' · ' + kac(s.tarih) : '') + ' · %' + (typeof s.gosterim === 'number' ? s.gosterim : Math.round((s.benzerlik || 0) * 100)) + '</span>' +
                  '<div style="color:#64748b;font-size:12px">' + oz + '…</div></div>';
          });
          akilliIcerik = '<div id="akilli-blok" style="margin:0 0 10px;padding:8px 9px;background:rgba(15,118,110,0.07);border:1px solid var(--line);border-radius:8px">' + ik + '</div>';
        } else {
          akilliIcerik = '';
        }
        akilliBitti = true;
        ciz();
      })
      .catch(function() {
        akilliIcerik = '';
        akilliBitti = true;
        ciz();
      });
    indeksYukle().then(function(indeks) {
      var terimler = q.split(/\\s+/).filter(Boolean);
      var sonuc = (indeks.sayfalar || []).map(function(s) {
        var puan = 0;
        terimler.forEach(function(t) {
          puan += kacKez(s.b, t) * 8 + kacKez(s.t, t);
          if (kacKez(s.b, t) > 0 && (s.u + '').indexOf('hisse/') === 0) puan += 60;
        });
        return { s: s, puan: puan };
      }).filter(function(x) { return x.puan > 0; })
        .sort(function(a, b) { return b.puan - a.puan; })
        .slice(0, 6);

      var html = '';
      if (!sonuc.length) {
        html += '<div style="color:#64748b;font-size:13px">Site içinde sonuç bulunamadı. Farklı bir terim veya hisse kodu deneyin.</div>';
        html += '<div style="margin-top:6px; font-size:13px"><a href="' + KOK + 'ara?q=' + encodeURIComponent(q) + '">🤖 Bu soruyu asistana sor &rarr;</a></div>';
      } else {
        sonuc.forEach(function(x) {
          var metin = normalize(x.s.t);
          var pos = -1;
          for (var i = 0; i < terimler.length; i++) { var p = metin.indexOf(normalize(terimler[i])); if (p !== -1 && (pos === -1 || p < pos)) pos = p; }
          var kesit = x.s.t;
          if (pos > 60) kesit = '…' + x.s.t.slice(Math.max(0, pos - 40), pos + 90);
          else kesit = x.s.t.slice(0, 130);
          var vBaslik = vurgula(x.s.b, terimler);
          var vKesit = vurgula(kesit, terimler);
          html += '<div style="margin-bottom:8px"><a href="' + KOK + x.s.u + '" style="font-weight:600;font-size:13.5px">' + (vBaslik || kac(x.s.b)) + '</a>' +
                  '<div style="color:#64748b;font-size:12.5px">' + (vKesit || kac(kesit)) + '…</div></div>';
        });
        html += '<div style="margin-top:6px; font-size:12.5px"><a href="' + KOK + 'ara?q=' + encodeURIComponent(q) + '">Tüm sonuçlar ve 🤖 asistana sor &rarr;</a></div>';
      }
      yerelSon = html;
      ciz();
      if (soruMu(q)) asistanBagla(panel, q, KOK);
    }).catch(function() {
      panel.innerHTML = '<span style="color:#b91c1c;font-size:13px">Arama indeksi yüklenemedi.</span>';
    });
  };

})();
</script>
"""


def _site_arama_kutusu(kok=""):
    return _SITE_ARAMA_KUTUSU.replace("{KOK}", kok)


def _ai_kutu():
    """Eski Puter tabanli AI soru kutusu KALDIRILDI (2026-09-21).
    Ziyaretcinin Puter kotasini/oturumunu gerektirdigi icin yayindan cikarildi.
    Ileride sunucu tarafi bir ucnokta (functions/api/...) ile geri gelebilir."""
    return ""


def _ai_panel():
    """AI yanit paneli + Puter cagrisi KALDIRILDI (2026-09-21)."""
    return ""


def _piyasa_etiketi():
    """Piyasa acikken '~15 dk gecikmeli' (TradingView canli verisi), kapaliyken
    'gün sonu kapanışı' etiketi dondurur. Boylece gece/gun sonu calisan islerde
    serit "canli/gecikmeli" diye yanlis etiketlenmez."""
    simdi = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul"))
    dakika = simdi.hour * 60 + simdi.minute
    acilis, kapanis = 9 * 60 + 55, 18 * 60 + 10  # BIST seans saatleri (TSİ)
    if simdi.weekday() < 5 and acilis <= dakika <= kapanis:
        return "~15 dk gecikmeli"
    return "gün sonu kapanışı"


def ticker_json_yaz(satirlar, etiket=None):
    """Canli ticker seridi icin ticker.json uretir; tum sayfalar istemci
    tarafinda bu dosyayi cekip seridi render eder (sayfalar statik olsa bile
    JSON her 30 dakikada bir yenilendigi icin veri tazedir).

    etiket: verinin niteligi; None ise _piyasa_etiketi() ile piyasa acik/kapali
    durumuna gore otomatik secilir."""
    if etiket is None:
        etiket = _piyasa_etiketi()
    # 2026-11-08 (kullanıcı hedefi: LLM'ler canlı fiyatı kolay çeksin):
    # "ad" alanı veriyi kendi-kendini-tanımlar yapar — ajan "Aselsan fiyatı"
    # sorusunu kod bilmese de ad eşleşmesiyle çözer. Ek alan; mevcut h/f/d/s
    # tüketicileri (şerit JS'i, robot) etkilenmez.
    _profiller = _sirket_profilleri()
    veri = {
        "guncelleme": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M"),
        # 2026-11-08 (ajan-katman denetimi): makine-okunur tazelik damgasi —
        # eski "guncelleme" alanina dokunulmadi (llms.txt alan adi kararliligi).
        "guncelleme_iso": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds"),
        "etiket": etiket,
        "hisseler": [
            {"h": s["hisse"],
             "ad": (_kisa_unvan(_profiller[s["hisse"]]["unvan"])
                    if _profiller.get(s["hisse"], {}).get("unvan") else s["hisse"]),
             "f": s["son"], "d": s["gunluk"], "s": s.get("genel", "")}
            for s in satirlar
        ],
    }
    with open("ticker.json", "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False)


def _tr_sayi(deger, ondalik=2):
    """245.5 -> '245,50'; 14842.04 -> '14.842,04' — JS toLocaleString('tr-TR')
    ile ayni bicim (binlik ayiraci nokta, ondalik virgul)."""
    s = f"{float(deger):,.{ondalik}f}"
    return s.replace(",", "@").replace(".", ",").replace("@", ".")


_HAVA_ONBELLEK = None

# WMO hava durumu kodlari -> Turkce (Open-Meteo "weather_code" alani).
_WMO_TR = {
    0: "Açık", 1: "Az bulutlu", 2: "Parçalı bulutlu", 3: "Çok bulutlu",
    45: "Sisli", 48: "Kırağılı sis",
    51: "Hafif çisenti", 53: "Çisenti", 55: "Yoğun çisenti",
    56: "Dondurucu çisenti", 57: "Yoğun dondurucu çisenti",
    61: "Hafif yağmurlu", 63: "Yağmurlu", 65: "Şiddetli yağmurlu",
    66: "Dondurucu yağmur", 67: "Şiddetli dondurucu yağmur",
    71: "Hafif kar", 73: "Kar", 75: "Yoğun kar", 77: "Kar taneleri",
    80: "Hafif sağanak", 81: "Sağanak", 82: "Şiddetli sağanak",
    85: "Hafif kar sağanağı", 86: "Yoğun kar sağanağı",
    95: "Gök gürültülü sağanak", 96: "Dolulu gök gürültülü sağanak",
    99: "Şiddetli dolulu gök gürültülü sağanak",
}
# Open-Meteo: anahtarsiz, CORS acik, ~0,5 sn. wttr.in 14.11 olcumunde saglikli
# gorunuyordu ama tek sunuculu ve zaman asimi yoktu; asil sorun hatada SAHTE
# "Parçalı Bulutlu" yazmasiydi (asagida kaldirildi).
_HAVA_URL = ("https://api.open-meteo.com/v1/forecast?latitude=41.01&longitude=28.98"
             "&current=temperature_2m,weather_code&timezone=Europe/Istanbul")


def _hava_pisir():
    """Istanbul'un anlik sicakligini URETIM ANINDA bir kez ceker ve HTML'e pisirir.

    Ziyaretci JS'i her sayfa acilisinda yeniledigi icin insanlara CANLI kalir;
    JS calistirmayan okuyucular (LLM ajanlari, arama motoru tarayicilari)
    'Yukleniyor...' yerine uretim anindaki gercek degeri gorur (15.10 ajan
    geri bildirimi: ajanlar hava kutusunu okuyamiyordu). Basarisizsa "—"
    dondurur: 14.11'e kadar burada SAHTE "Parçalı Bulutlu" yaziyordu, yani
    veri alinamadiginda sayfa uydurma hava durumu gosteriyordu."""
    global _HAVA_ONBELLEK
    if _HAVA_ONBELLEK is None:
        try:
            # bot.py urllib'i modul duzeyinde import ETMIYOR (her kullanim kendi
            # icinde import ediyor). Bu import eksikken fonksiyon her cagrida
            # NameError alip asagidaki yedege dusuyordu: sayfalara yillarca
            # SAHTE "Parçalı Bulutlu" gomuldu (14.11 dogrulamasi: index.html,
            # teknik-analiz.html, hisse/*.html hepsi ayni sahte metni tasiyordu).
            import urllib.request
            istek = urllib.request.Request(_HAVA_URL,
                                           headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(istek, timeout=10) as y:
                veri = json.loads(y.read().decode("utf-8"))
            c = veri["current"]
            derece = round(float(c["temperature_2m"]))
            aciklama = _WMO_TR.get(int(c["weather_code"]), "—")
            _HAVA_ONBELLEK = f"🌤️ İstanbul: {derece}°C, {aciklama}"
        except Exception:
            _HAVA_ONBELLEK = "🌤️ İstanbul: —"
    return _HAVA_ONBELLEK


def _degisim_rozet(d):
    """Değişim rozeti: (sınıf, ok, işaret). Sıfırda nötr '▬' kullanılır.

    2026-11-21: d == 0 iken '▲ +0.00%' yeşil gösteriliyordu (canlı PGSUS
    bulgusu). Sıfır ne yükseliş ne düşüştür.
    """
    try:
        d = float(d)
    except (TypeError, ValueError):
        return "muted", "▬", ""
    if d > 0:
        return "pos", "▲", "+"
    if d < 0:
        return "neg", "▼", ""
    return "muted", "▬", ""


def _ticker_iz_pisir(json_yolu: str, tur: str) -> str:
    """Serit icerigini JSON'dan URETIM ANINDA HTML'e pisirir (bicim, JS ciz()
    fonksiyonlariyla birebir). JS basarili yuklemede icerigi tazeler; JS
    calistirmayan okuyucular (LLM ajanlari) son bilinen veriyi gorur — 'Fiyatlar
    yükleniyor...' yerine (15.10 ajan geri bildirimi). Hata halinde bos doner,
    sablon yer tutucusu kalir."""
    try:
        veri = json.load(open(json_yolu, encoding="utf-8"))
    except Exception:
        return ""
    try:
        if tur == "hisse":
            parcalar = []
            for h in veri.get("hisseler", []):
                sinif, ok, isaret = _degisim_rozet(h["d"])
                parcalar.append(
                    f'<span class="ticker-oge"><b>{h["h"]}</b> {_tr_sayi(h["f"])} TL '
                    f'<span class="{sinif}">{ok} {isaret}{h["d"]:.2f}%</span></span>')
            ogeler = "".join(parcalar)
            etiket = veri.get("etiket") or "~15 dk gecikmeli"
            saat = f'<span class="ticker-oge ticker-saat">{veri.get("guncelleme", "")} · {etiket}</span>'
        else:
            ogeler = ""
            for g in veri.get("gostergeler", []):
                rozet = ""
                if isinstance(g.get("d"), (int, float)):
                    sinif, ok, isaret = _degisim_rozet(g["d"])
                    rozet = f' <span class="{sinif}">{ok} {isaret}{g["d"]:.2f}%</span>'
                birim = g.get("b") or g.get("birim") or ""
                ogeler += (f'<span class="ticker-oge"><b>{g["ad"]}</b> '
                           f'{_tr_sayi(g["f"], g.get("o", 2))}'
                           f'{(" " + birim) if birim else ""}{rozet}</span>')
            etiket = veri.get("etiket") or ""
            saat = (f'<span class="ticker-oge ticker-saat">{veri.get("guncelleme", "")}'
                    f'{(" · " + etiket) if etiket else ""}</span>')
        if not ogeler:
            return ""
        ikinci_yari = ('<span aria-hidden="true" style="display:inline-block">'
                       + ogeler + saat + '</span>')
        return ogeler + saat + ikinci_yari   # sorunsuz dongu icin kopya (ekran okuyucu ikinci yariyi okumaz)
    except Exception:
        return ""


def _kendi_ticker2(kok=""):
    """Ikinci kayan serit: endeksler, altin, doviz ve petrol.

    Veri /api/piyasa ucundan (Cloudflare Pages Function -> TradingView) gelir ve
    hisse seridi gibi 5 dk'da bir tazelenir. Uc erisilemezse gunluk bot kosusunun
    yazdigi piyasa-serit.json yedegine duser."""
    iz = (_ticker_iz_pisir("piyasa-serit.json", "piyasa")
          or '<span style="color:#94a3b8">Piyasa verileri yükleniyor...</span>')
    return f"""
<div class="ticker-bant" id="ticker-bant2" data-nosnippet data-kok="{kok}" style="margin-bottom:16px">
  <div class="ticker-iz" id="ticker-iz2">{iz}</div>
</div>
<script>
(function() {{
  var kutu = document.getElementById('ticker-bant2');
  if (!kutu) return;
  var iz = document.getElementById('ticker-iz2');

  function bicim(g) {{
    var deger = Number(g.f).toLocaleString('tr-TR', {{minimumFractionDigits: g.o, maximumFractionDigits: g.o}});
    var rozet = (typeof g.d === 'number')
      ? ' <span class="' + (g.d > 0 ? 'pos' : g.d < 0 ? 'neg' : 'muted') + '">' + (g.d > 0 ? '▲ +' : g.d < 0 ? '▼ ' : '▬ ') +
        Number(g.d).toFixed(2) + '%</span>'
      : '';
    var birim = g.b || g.birim || '';
    return '<span class="ticker-oge"><b>' + g.ad + '</b> ' + deger + (birim ? ' ' + birim : '') + rozet + '</span>';
  }}
  function ciz(veri) {{
    var ogeler = (veri.gostergeler || []).map(bicim).join('');
    if (!ogeler) throw new Error('bos');
    var saat = '<span class="ticker-oge ticker-saat">' + (veri.guncelleme || '') +
               (veri.etiket ? ' · ' + veri.etiket : '') + '</span>';
    iz.innerHTML = ogeler + saat + '<span aria-hidden="true" style="display:inline-block">' + ogeler + saat + '</span>';  // sorunsuz dongu icin kopya (ekran okuyucuya kapali)
  }}
  function yukle(adres) {{
    fetch(adres, {{ cache: 'no-store' }})
      .then(function(r) {{ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }})
      .then(ciz)
      .catch(function() {{
        if (adres.indexOf('/api/') !== -1) {{ yukle('/piyasa-serit.json?t=' + Date.now()); return; }}
        if (iz) iz.innerHTML = '<span style="color:#94a3b8">Piyasa verileri geçici olarak yüklenemedi; kısa süre içinde yeniden denenecek.</span>';
      }});
  }}
  yukle('/api/piyasa?t=' + Date.now());
  setInterval(function() {{ yukle('/api/piyasa?t=' + Date.now()); }}, 5 * 60 * 1000);
}})();
</script>"""


def _kendi_ticker(kok=""):
    """Kendi kayan hisse seridimiz: TradingView'in ucretsiz widget'i BIST
    verisini hic vermedigi icin (isim + kirmizi unlem gorunuyordu) kendi
    verimizle (borsapy/TradingView, ~15 dk gecikmeli) CSS marquee kurduk.
    Veri ticker.json'dan okunur; sayfa acikken 5 dk'da bir tazelenir."""
    iz = (_ticker_iz_pisir("ticker.json", "hisse")
          or '<span style="color:#94a3b8">Fiyatlar yükleniyor...</span>')
    return f"""
<div class="ticker-bant" id="ticker-bant" data-nosnippet data-kok="{kok}" style="margin-bottom:16px">
  <div class="ticker-iz" id="ticker-iz">{iz}</div>
</div>
<script>
(function() {{
  function ciz(veri) {{
    var iz = document.getElementById('ticker-iz');
    var ogeler = veri.hisseler.map(function(h) {{
      var sinif = h.d > 0 ? 'pos' : h.d < 0 ? 'neg' : 'muted';
      var ok = h.d > 0 ? '▲' : h.d < 0 ? '▼' : '▬';
      return '<span class="ticker-oge"><b>' + h.h + '</b> ' +
             h.f.toLocaleString('tr-TR', {{minimumFractionDigits: 2}}) + ' TL ' +
             '<span class="' + sinif + '">' + ok + ' ' + (h.d > 0 ? '+' : '') + h.d.toFixed(2) + '%</span></span>';
    }}).join('');
    var etiket = veri.etiket || '~15 dk gecikmeli';
    var saat = '<span class="ticker-oge ticker-saat">' + veri.guncelleme + ' · ' + etiket + '</span>';
    iz.innerHTML = ogeler + saat + '<span aria-hidden="true" style="display:inline-block">' + ogeler + saat + '</span>';  // sorunsuz dongu icin kopya (ekran okuyucuya kapali)
  }}
  function yukle(adres) {{
    fetch(adres, {{ cache: 'no-store' }})
      .then(function(r) {{ if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); }})
      .then(ciz)
      .catch(function() {{
        if (adres.indexOf('/api/') !== -1) {{ yukle('/ticker.json?t=' + Date.now()); return; }}
        var iz2 = document.getElementById('ticker-iz');
        if (iz2) iz2.innerHTML = '<span style="color:#94a3b8">Fiyatlar geçici olarak yüklenemedi; kısa süre içinde yeniden denenecek.</span>';
      }});
  }}
  yukle('/api/fiyatlar?t=' + Date.now());
  setInterval(function() {{ yukle('/api/fiyatlar?t=' + Date.now()); }}, 5 * 60 * 1000);
}})();  // IIFE: tanimlandigi anda calistir
</script>"""


def _sesli_okuma_js():
    """Tarayicinin yerlesik Web Speech API'si ile 'sesli oku' denetimi.

    Harici servis / API anahtari / kayit yok: tarayici + isletim sisteminin
    yerlesik sesleri kullanilir (Windows: 'Microsoft Tolga' vb. tr-TR ses;
    tr ses yoksa varsayilan ses konusur). Buton uc durumludur:
    okunuyor -> Duraklat, bekliyor -> Devam, durdu -> yeniden baslat."""
    return r"""<script>
(function() {
  if (!('speechSynthesis' in window)) { return; }
  var sesleriIsit = function() { try { window.speechSynthesis.getVoices(); } catch (e) {} };
  sesleriIsit();
  if (window.speechSynthesis.onvoiceschanged === null) {
    window.speechSynthesis.onvoiceschanged = sesleriIsit;
  }
  window.sesliOkuToggle = function(btn, kaynakId) {
    var S = window.speechSynthesis;
    var durum = btn.getAttribute('data-durum') || 'durdu';
    if (durum === 'okunuyor') { S.pause(); btn.textContent = '\u25b6 Devam'; btn.setAttribute('data-durum', 'bekliyor'); return; }
    if (durum === 'bekliyor') { S.resume(); btn.textContent = '\u23f8 Duraklat'; btn.setAttribute('data-durum', 'okunuyor'); return; }
    S.cancel();
    var kaynak = document.getElementById(kaynakId);
    var metin = kaynak ? (kaynak.textContent || '') : '';
    metin = metin.replace(/\s+/g, ' ').trim();
    if (!metin) { return; }
    var u = new SpeechSynthesisUtterance(metin);
    u.lang = 'tr-TR';
    var sesListe = S.getVoices() || [];
    var trSes = sesListe.filter(function(v) { return v.lang && v.lang.toLowerCase().indexOf('tr') === 0; })[0] || null;
    if (trSes) { u.voice = trSes; }
    u.rate = 1.0;
    u.onend = function() { btn.textContent = '\ud83d\udd0a Sesli Oku'; btn.setAttribute('data-durum', 'durdu'); };
    u.onerror = function() { btn.textContent = '\ud83d\udd0a Sesli Oku'; btn.setAttribute('data-durum', 'durdu'); };
    btn.textContent = '\u23f8 Duraklat';
    btn.setAttribute('data-durum', 'okunuyor');
    S.speak(u);
  };
})();
</script>"""


def _tl_okunus(deger):
    """224.1 -> '224,10'; 2450.0 -> '2.450,00' (Turkce sayi bicimi, sesli
    okumada nokta/virgul karisikligi olmasin)."""
    s = f"{deger:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _teknik_ses_metni(satirlar):
    """Teknik tarama sayfasi icin sesli ozet: 30 satirlik tabloyu tek tek
    okutmak yerine kisa, anlamli bir ozet konusulur."""
    if not satirlar:
        return "Teknik tarama verisi bulunamadı."
    guclu = [s for s in satirlar if s["genel"] == "GÜÇLÜ AL"]
    al = [s for s in satirlar if s["genel"] == "AL"]
    sat = [s for s in satirlar if s["genel"] in ("SAT", "GÜÇLÜ SAT")]
    parcalar = [f"Bugün {len(satirlar)} hisse tarandı."]
    if guclu:
        liste = "; ".join(f"{s['hisse']}, {_tl_okunus(s['son'])} TL" for s in guclu)
        parcalar.append(f"Güçlü al sinyali veren {len(guclu)} hisse: {liste}.")
    if al:
        parcalar.append(f"Al sinyalindeki {len(al)} hisse: " + ", ".join(s["hisse"] for s in al) + ".")
    if sat:
        parcalar.append(f"Sat sinyalindeki {len(sat)} hisse: " + ", ".join(s["hisse"] for s in sat) + ".")
    parcalar.append("Tüm hisselerin sinyal ve göstergeleri tabloda yer alıyor.")
    return " ".join(parcalar)


def _borsapy_ses_metni(satirlar):
    """Borsapy sinyal sayfasi icin sesli ozet: oneri dagilimi + asiri alim/satim
    bolgesindeki hisseler (RSI esikleri)."""
    if not satirlar:
        return "Borsapy sinyal verisi bulunamadı."
    guclu = [s for s in satirlar if s["oneri"] == "GÜÇLÜ AL"]
    sat = [s for s in satirlar if s["oneri"] in ("SAT", "GÜÇLÜ SAT")]
    notr = [s for s in satirlar if s["oneri"] == "NÖTR"]
    asiri_alim = [s for s in satirlar if isinstance(s.get("rsi"), (int, float)) and s["rsi"] >= 70]
    asiri_satim = [s for s in satirlar if isinstance(s.get("rsi"), (int, float)) and s["rsi"] <= 30]
    parcalar = [f"TradingView osilatör oylarına göre {len(satirlar)} hisse değerlendirildi."]
    if guclu:
        parcalar.append(f"Güçlü al sinyali veren {len(guclu)} hisse: " + ", ".join(s["hisse"] for s in guclu) + ".")
    if notr:
        parcalar.append(f"Nötr sinyaldeki hisseler: " + ", ".join(s["hisse"] for s in notr) + ".")
    if sat:
        parcalar.append(f"Sat sinyalindeki hisseler: " + ", ".join(s["hisse"] for s in sat) + ".")
    if asiri_alim:
        parcalar.append("RSI yetmiş üzerinde, aşırı alım bölgesindeki hisseler: " + ", ".join(s["hisse"] for s in asiri_alim) + ".")
    if asiri_satim:
        parcalar.append("RSI otuz altında, aşırı satım bölgesindeki hisseler: " + ", ".join(s["hisse"] for s in asiri_satim) + ".")
    return " ".join(parcalar)


def _chart_js_script(grafik):
    """Chart.js yalnizca gercekten grafik cizen sayfalara eklenir; 200 KB'lik
    kutuphaneyi 57 sayfanin tamamina yuklemek Core Web Vitals'i bosuna
    yormaktaydi. Render-blocking olmamasi icin defer ile yuklenir; grafik
    init'leri DOMContentLoaded'a baglanmali."""
    if not grafik:
        return ""
    return '<script defer src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.min.js"></script>'


# md aynası kapsamı — pipeline/md_ayna.py KOK_SAYFALAR/KLASORLER ile senkron
# (build.sh'te .md kopyaları yalnız bu yollar için üretilir). HTML head'e
# alternate-markdown bağlantısı yalnız bunlarda basılır; aynası olmayan
# sayfada boş 404 linki basmamak için koşullu (2026-11-04, dış inceleme).
_MD_AYNA_KOK = {"index", "raporlar", "derin-analiz", "makro-analiz", "teknik-analiz",
                "borsapy-analiz", "sinyal-karnesi", "portfoy", "haftasonu",
                "haftasonu-egitimi", "haberler", "sirket-haberleri", "takvim",
                "sozluk", "terimler", "muhasebe-terimleri", "temettu"}
_MD_AYNA_KLASOR = {"raporlar", "derin-analiz", "makro-analiz", "haftasonu",
                   "haftasonu-egitimi", "hisse", "terimler", "muhasebe-terimleri"}


def _md_ayna_mi(yol):
    y = (yol or "").lstrip("/")
    if y.endswith(".html"):
        y = y[:-5]
    if not y:
        return "index" in _MD_AYNA_KOK
    if "/" not in y:
        return y in _MD_AYNA_KOK
    return y.split("/", 1)[0] in _MD_AYNA_KLASOR


# Yatay kaydirilabilir alanlar icin "tut-sur" (drag-to-pan) betigi: TEK KAYNAK
# site_js.py (robot.py'nin bagimsiz iskeleti de ayni sabiti kullanir).
# _sayfa() f-string oldugu icin sabit disaridan gelir; suslu parantez kacisi gerekmez.
from site_js import TABLO_KAYDIR_JS as _TABLO_KAYDIR_JS, TICKER_DONGU_JS as _TICKER_DONGU_JS


def _sayfa(title, icerik, aktif="raporlar", kok="", aciklama=None, yol=None, ld_ek=None, grafik=False, robots=None):
    """Tum sayfalar icin ortak iskelet (ust menu + govde + altbilgi).

    aciklama: <meta name="description"> ve og:description icin kisa ozet.
    yol: sayfanin site kokune gore yolu (canonical + og:url icin; or.
    "teknik-analiz.html", "raporlar/2026-09-08.html", "" = ana sayfa).
    ld_ek: varsa <head>'e eklenen ikinci JSON-LD blogu (or. Article semasi).
    robots: verilmisse <head>'e <meta name="robots"> basar (or. "noindex, follow"
    — sorgu-parametreli arama sayfasi gibi taranabilir icerigi olmayan sayfalar icin)."""
    a_r = ' class="active"' if aktif == "raporlar" else ""
    a_ana = ' class="active"' if aktif == "anasayfa" else ""
    a_p = ' class="active"' if aktif == "portfoy" else ""
    a_t = ' class="active"' if aktif == "teknik" else ""
    a_b = ' class="active"' if aktif == "borsapy" else ""
    a_d = ' class="active"' if aktif == "derin" else ""
    a_mk = ' class="active"' if aktif == "makro" else ""
    a_h = ' class="active"' if aktif == "haftasonu" else ""
    a_e = ' class="active"' if aktif == "egitim" else ""
    a_his = ' class="active"' if aktif == "hisseler" else ""
    a_hb = ' class="active"' if aktif == "haberler" else ""
    a_shb = ' class="active"' if aktif == "sirkethaber" else ""
    a_s = ' class="active"' if aktif == "sozluk" else ""
    a_trm = ' class="active"' if aktif == "terimler" else ""
    a_muh = ' class="active"' if aktif == "muhasebe" else ""
    a_rb = ' class="active"' if aktif == "robot" else ""
    a_k = ' class="active"' if aktif == "karne" else ""
    a_alt_r = ' class="active"' if aktif == "raporlar" else ""
    a_alt_t = ' class="active"' if aktif == "teknik" else ""
    a_alt_his = ' class="active"' if aktif == "hisseler" else ""
    a_alt_p = ' class="active"' if aktif == "portfoy" else ""
    a_alt_hb = ' class="active"' if aktif == "haberler" else ""
    a_tkv = ' class="active"' if aktif == "takvim" else ""
    a_tm = ' class="active"' if aktif == "temettu" else ""
    a_alt_tkv = ' class="active"' if aktif == "takvim" else ""
    tam_url = SITE_URL + _guzel_url(yol.lstrip("/") if yol else "")
    md_ek = ""
    if _md_ayna_mi(yol):
        # İşaret dizgileri hreflang_ekle.py ile senkron (head: type="text/markdown",
        # footer: "LLM/ajanlar için Markdown sürümü") — değiştirirsen öbürünü de değiştir.
        # Klasör index sayfalarının (yol "/" ile biter, örn. "hisse/") md aynası
        # <yol>index.md'dir; "<yol>.md" üretirsek bağlantı 404'tü (2026-11-07 denetim).
        # SITE_URL sonda "/" ile bittiğinden kök dalda ayrı "/" eklenmez (//index.md buydu).
        md_href = SITE_URL + "index.md" if not (yol or "").strip("/") else (
            tam_url + "index.md" if (yol or "").endswith("/") else tam_url + ".md")
        md_ek = f'\n<link rel="alternate" type="text/markdown" href="{md_href}">'
    if not aciklama:
        aciklama = "Yapay zeka destekli günlük BIST 30 analizleri: teknik tarama, osilatör sinyalleri, model portföy ve sanal portföy takibi."
    ld_ek_html = f'<script type="application/ld+json">{ld_ek}</script>' if ld_ek else ""
    # 2026-11-15: Google site adi. WebSite dugumu WebPage'in isPartOf'u icine
    # gomulunce Google site adini okuyamiyor ve alan adi duzeyindeki ada
    # dusuyordu (pages.dev -> "Cloudflare"). Google WebSite'i UST DUZEY ve
    # yalnizca ana sayfada istiyor; diger sayfalar gomulu bicimde kalir.
    if not (yol or "").strip("/"):
        # 2026-12-03: site duzeyi Organization dugumu. Google Organization
        # kilavuzu: "Bu bilgileri ana sayfaniza veya kurulusunuzu aciklayan tek
        # bir sayfaya yerlestirmenizi oneririz. Bunlari sitenizin her sayfasina
        # eklemenize gerek yoktur." Once yalnizca Article icindeki author/
        # publisher olarak ciplak {name, url} vardi; logo ve aciklama yoktu.
        # logo 120x120 (kilavuz en az 112x112 istiyor) ve taranabilir.
        ld_json = json.dumps({
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "Organization", "@id": SITE_URL + "#organization",
                 "name": SITE_ADI, "url": SITE_URL,
                 "logo": {"@type": "ImageObject",
                          "url": SITE_URL + "favicon-120.png",
                          "width": 120, "height": 120},
                 "description": "Yapay zekâ destekli günlük BIST 30 piyasa "
                                "raporları, teknik tarama, makro analiz ve "
                                "sanal portföy takibi."},
                {"@type": "WebSite", "@id": SITE_URL + "#website",
                 "name": SITE_ADI, "url": SITE_URL,
                 "publisher": {"@id": SITE_URL + "#organization"}},
                {"@type": "WebPage", "@id": tam_url + "#webpage", "name": title,
                 "description": aciklama, "url": tam_url, "inLanguage": "tr",
                 "isPartOf": {"@id": SITE_URL + "#website"}},
            ],
        }, ensure_ascii=False)
    else:
        ld_json = json.dumps({
            "@context": "https://schema.org", "@type": "WebPage", "name": title,
            "description": aciklama, "url": tam_url, "inLanguage": "tr",
            "isPartOf": {"@type": "WebSite", "name": SITE_ADI, "url": SITE_URL},
        }, ensure_ascii=False)
    # 2026-11-04 (kullanici istegi): md aynasi kapsamindaki sayfalarda
    # footer'da LLM/ajanlar icin .md baglantisi gorunur olsun.
    md_footer = ""
    if yol and _md_ayna_mi(yol):
        tam_md = tam_url + ("index.md" if (yol or "").endswith("/") else ".md")
        md_footer = (f'<br><span style="font-size:11.5px">📄 LLM/ajanlar için Markdown sürümü: '
                     f'<a href="{tam_md}" style="color:inherit">{tam_md.replace("https://", "")}</a></span>')
    return f"""<!DOCTYPE html>
<html lang="tr">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<meta name="description" content="{aciklama}">
{f'<meta name="robots" content="{robots}">' if robots else ""}<link rel="canonical" href="{tam_url}">{md_ek}
<link rel="icon" href="/favicon-120.png" type="image/png" sizes="120x120">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{SITE_ADI}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{aciklama}">
<meta property="og:url" content="{tam_url}">
<meta property="og:image" content="{SITE_URL}og-cover.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{SITE_ADI} kapak görseli">
<meta property="og:locale" content="tr_TR">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{aciklama}">
<meta name="twitter:image" content="{SITE_URL}og-cover.png">
{_dogrulama_etiketleri()}<script type="application/ld+json">{ld_json}</script>{ld_ek_html}
<script>(function(){{try{{var t=localStorage.getItem('tema');if(t==='dark'||(!t&&window.matchMedia&&window.matchMedia('(prefers-color-scheme: dark)').matches)){{document.documentElement.classList.add('dark');}}}}catch(e){{}}}})();</script>
<link rel="preconnect" href="https://cdn.jsdelivr.net" crossorigin>
<link rel="stylesheet" href="{kok}style.css?v={_CSS_SURUM}">
{_chart_js_script(grafik)}
</head>
<body>
<header class="topbar"><div class="inner">
<div class="brand-row"><a class="brand" href="{kok}index.html">BIST 30 Günlük Raporlar</a>
<button type="button" class="theme-btn" id="tema-btn" onclick="temaDegistir()" title="Açık/Koyu tema" aria-label="Tema değiştir">🌙</button></div>
<nav><a href="{kok}index.html"{a_ana}>Ana Sayfa</a><a href="{kok}raporlar.html"{a_r}>Raporlar</a><a href="{kok}hisse/index.html"{a_his}>Hisseler</a><a href="{kok}derin-analiz.html"{a_d}>Derin Analiz</a><a href="{kok}makro-analiz.html"{a_mk}>Makro Analiz</a><a href="{kok}teknik-analiz.html"{a_t}>Teknik Tarama</a><a href="{kok}sinyal-karnesi.html"{a_k}>Sinyal Karnesi</a><a href="{kok}borsapy-analiz.html"{a_b}>Borsapy Sinyal</a><a href="{kok}haberler.html"{a_hb}>Haberler</a><a href="{kok}sirket-haberleri.html"{a_shb}>Şirket Haberleri</a><a href="{kok}portfoy.html"{a_p}>Deneme Portföyü</a><a href="{kok}haftasonu.html"{a_h}>Hafta Sonu</a><a href="{kok}haftasonu-egitimi.html"{a_e}>Borsa Okulu</a><a href="{kok}takvim.html"{a_tkv}>📅 Takvim</a><a href="{kok}temettu.html"{a_tm}>💰 Temettü</a><a href="{kok}sozluk.html"{a_s}>Sözlük</a><a href="{kok}terimler.html"{a_trm}>Terimler</a><a href="{kok}muhasebe-terimleri.html"{a_muh}>Muhasebe Terimleri</a><a href="{kok}robot.html"{a_rb}>İşlem Robotu</a></nav>
</div></header>
{_kendi_ticker(kok)}
{_kendi_ticker2(kok)}

<main class="wrap">
    <!-- Üst Widget Alanı (Canlı Saat, İstanbul Hava Durumu ve GLM Çeviri) -->
    <div class="site-widgets" data-nosnippet>
        <div id="live-clock-weather" style="display: flex; gap: 15px; align-items: center; flex-wrap: wrap;">
            <span id="current-date-time">⏳ Yükleniyor...</span>
            <span id="istanbul-weather">{_hava_pisir()}</span>
        </div>
{_ceviri_widget(kok, yol)}
    </div>

    <!-- Etkileşimli Araçlar (Site İçi Arama ve BIST AI Asistan) -->
    <div class="interactive-box" data-nosnippet>
{_site_arama_kutusu(kok)}
{_radyo_kutusu(kok)}
    </div>

    <!-- Asıl Sayfa İçeriği -->
    {icerik}
</main>

<nav class="altbar" aria-label="Hızlı menü">
<a href="{kok}raporlar.html"{a_alt_r}><span class="i" aria-hidden="true">📊</span>Raporlar</a>
<a href="{kok}teknik-analiz.html"{a_alt_t}><span class="i" aria-hidden="true">📈</span>Teknik</a>
<a href="{kok}hisse/index.html"{a_alt_his}><span class="i" aria-hidden="true">🏦</span>Hisseler</a>
<a href="{kok}portfoy.html"{a_alt_p}><span class="i" aria-hidden="true">💼</span>Portföy</a>
<a href="{kok}haberler.html"{a_alt_hb}><span class="i" aria-hidden="true">📰</span>Haberler</a>
<a href="{kok}takvim.html"{a_alt_tkv}><span class="i" aria-hidden="true">📅</span>Takvim</a>
</nav>

<script>
function temaDegistir() {{
  var kok = document.documentElement;
  kok.classList.toggle('dark');
  var koyu = kok.classList.contains('dark');
  try {{ localStorage.setItem('tema', koyu ? 'dark' : 'light'); }} catch (e) {{}}
  var b = document.getElementById('tema-btn');
  if (b) b.textContent = koyu ? '☀️' : '🌙';
}}
(function() {{
  var b = document.getElementById('tema-btn');
  if (b) b.textContent = document.documentElement.classList.contains('dark') ? '☀️' : '🌙';
}})();
</script>

<footer class="footer">Burada yer alan bilgi, yorum ve öneriler bilgilendirme amaçlıdır; yatırım danışmanlığı kapsamında değildir, yatırım tavsiyesi değildir. Verilerin doğruluğunun garanti edilmesi mümkün olmayıp içerikten doğabilecek her türlü kararda sorumluluk kullanıcıya aittir.<br>Veri kaynakları: İş Yatırım, RSS haber akışları &bull; Analiz: yapay zeka (çok ajanlı sistem)<br><a href="{kok}gizlilik.html" style="color:inherit">Gizlilik &amp; KVKK</a>{md_footer}</footer>

<!-- Widget'ları Çalıştıran JavaScript Kodları (Sayfanın en altına eklenir) -->
<script>
    function updateClock() {{
        const now = new Date();
        const options = {{ timeZone: 'Europe/Istanbul', dateStyle: 'medium', timeStyle: 'medium' }};
        document.getElementById('current-date-time').innerText = '📅 ' + new Intl.DateTimeFormat('tr-TR', options).format(now);
    }}
    setInterval(updateClock, 1000);
    updateClock();

    (function () {{
        var el = document.getElementById('istanbul-weather');
        if (!el) return;
        var WMO = {{ 0: 'Açık', 1: 'Az bulutlu', 2: 'Parçalı bulutlu', 3: 'Çok bulutlu',
            45: 'Sisli', 48: 'Kırağılı sis', 51: 'Hafif çisenti', 53: 'Çisenti',
            55: 'Yoğun çisenti', 56: 'Dondurucu çisenti', 57: 'Yoğun dondurucu çisenti',
            61: 'Hafif yağmurlu', 63: 'Yağmurlu', 65: 'Şiddetli yağmurlu',
            66: 'Dondurucu yağmur', 67: 'Şiddetli dondurucu yağmur', 71: 'Hafif kar',
            73: 'Kar', 75: 'Yoğun kar', 77: 'Kar taneleri', 80: 'Hafif sağanak',
            81: 'Sağanak', 82: 'Şiddetli sağanak', 85: 'Hafif kar sağanağı',
            86: 'Yoğun kar sağanağı', 95: 'Gök gürültülü sağanak',
            96: 'Dolulu gök gürültülü sağanak', 99: 'Şiddetli dolulu gök gürültülü sağanak' }};
        var ANAHTAR = 'hava-istanbul';
        try {{
            var onb = JSON.parse(sessionStorage.getItem(ANAHTAR) || 'null');
            if (onb && Date.now() - onb.t < 600000) {{ el.innerText = onb.m; return; }}
        }} catch (e) {{}}
        var ctrl = new AbortController();
        var zamanAsimi = setTimeout(function () {{ ctrl.abort(); }}, 5000);
        fetch('https://api.open-meteo.com/v1/forecast?latitude=41.01&longitude=28.98&current=temperature_2m,weather_code&timezone=Europe/Istanbul', {{ signal: ctrl.signal }})
            .then(function (r) {{ return r.json(); }})
            .then(function (d) {{
                var c = d.current;
                var m = '🌤️ İstanbul: ' + Math.round(c.temperature_2m) + '°C, ' + (WMO[c.weather_code] || '—');
                el.innerText = m;
                try {{ sessionStorage.setItem(ANAHTAR, JSON.stringify({{ t: Date.now(), m: m }})); }} catch (e) {{}}
            }})
            .catch(function () {{ el.innerText = '🌤️ İstanbul: —'; }})
            .then(function () {{ clearTimeout(zamanAsimi); }});
    }})();
</script>
{_TABLO_KAYDIR_JS}
{_TICKER_DONGU_JS}
</body></html>"""


def _renk(deger):
    return "pos" if deger >= 0 else "neg"


def html_temizle(html_metin):
    """LLM cikisindan gelen HTML'de tehlikeli kirimlari kaldirir (XSS savunmasi).

    Rapor icerigi haber RSS'leri + model cikisindan beslendigi icin, zehirli
    bir haber basliginin modele ettirilip sayfaya <script>/onerror= olarak
    sizmasi teorik olarak mumkundu. Python-markdown ham HTML'i oldugu gibi
    gecirdigi icin burada beyaz-yaklasimli bir son temizlik yapilir:
      - <script>/<iframe>/<object>/<embed>/<style>/<form>/<link>/<meta> bloklari
      - onclick=, onerror= ... gibi tum on* olay nitelikleri
      - href/src icinde javascript: / data: / vbscript: URL'leri
    """
    # Tehlikeli blok etiketleri (icerikleriyle birlikte)
    html_metin = re.sub(r"<\s*(script|iframe|object|embed|style|form|link|meta)\b[^>]*>.*?<\s*/\s*\1\s*>",
                        "", html_metin, flags=re.S | re.I)
    # Kapanmamis/acikta kalan tehlikeli etiketler
    html_metin = re.sub(r"<\s*/?\s*(script|iframe|object|embed|form|meta|link)\b[^>]*>", "", html_metin, flags=re.I)
    # on* olay nitelikleri (onclick, onerror, onload, ...)
    html_metin = re.sub(r"\son\w+\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", "", html_metin, flags=re.I)
    # javascript:/data:/vbscript: URL'leri (href/src/action gibi niteliklerde)
    html_metin = re.sub(r"(\s(?:href|src|action|formaction|xlink:href)\s*=\s*[\"']?)\s*(?:javascript|data|vbscript):[^\"'\s>]*",
                        r"\1#", html_metin, flags=re.I)
    return html_metin


def markdown_to_html(metin):
    import re
    # Paragraf icindeki "- " satirlarinin gercek liste olmasi icin bos satir ekle
    metin = re.sub(r"(?<!\n)\n(\s*[-*] )", r"\n\n\1", metin)
    return html_temizle(
        markdown.markdown(metin, extensions=["tables", "fenced_code", "sane_lists", "nl2br"])
    )


def paylas_html(metin, url):
    """Rapor/hisse sayfalarina kucuk sosyal paylasim rozetleri
    (X, Telegram, WhatsApp + baglanti kopyala). md aynasi kapsamindaki
    sayfalarda ayrica LLM/ajanlar icin .md baglantisi gosterilir
    (2026-11-04 kullanici istegi: "llm ve md icin ayri baglanti")."""
    import urllib.parse
    m = urllib.parse.quote_plus(metin)
    u = urllib.parse.quote_plus(url)
    ek = ""
    yol = url.removeprefix(SITE_URL).lstrip("/")
    if yol and _md_ayna_mi(yol):
        md_hedef = url + ("index.md" if yol.endswith("/") else ".md")
        ek = (f'<span style="color:var(--muted)">|</span>'
              f'<a class="paylas" href="{md_hedef}" target="_blank" rel="noopener" '
              f'aria-label="Markdown sürümünü aç" '
              f'title="LLM/ajanlar için Markdown sürümü">MD</a>')
    return (f'<span class="paylas-kutu" style="display:inline-flex; gap:5px; align-items:center; margin-left:2px">'
            f'<a class="paylas" href="https://twitter.com/intent/tweet?text={m}&url={u}" target="_blank" rel="noopener" title="X\'te paylaş">𝕏</a>'
            f'<a class="paylas" href="https://t.me/share/url?url={u}&text={m}" target="_blank" rel="noopener" title="Telegram\'da paylaş">✈</a>'
            f'<a class="paylas" href="https://wa.me/?text={m}%20{u}" target="_blank" rel="noopener" title="WhatsApp\'ta paylaş">💬</a>'
            f'<a class="paylas" href="javascript:void(0)" title="Bağlantıyı kopyala" '
            f'onclick="if(navigator.clipboard){{navigator.clipboard.writeText(\'{url}\');this.textContent=\'✓\';}}">🔗</a>'
            f'{ek}</span>')


def _hisse_linki(kod, kok="", stil=None):
    """Hisse sayfasina baglanti. Kara listedeki kagidin sayfasi uretilmez;
    baglanti verilirse 404 olur (21.11 denetim: DSTKF olu baglantilari)."""
    if kod in KARA_LISTE:
        return f"<strong>{kod}</strong>" if stil is None else kod
    if stil is None:
        return f"<a href='{kok}hisse/{kod}.html'><strong>{kod}</strong></a>"
    return f"<a style='{stil}' href='{kok}hisse/{kod}.html'>{kod}</a>"


def _pano_html(satirlar, kok=""):
    """Gunluk BIST30 panosu (arastirma evi bulteni tarzi): piyasa verileri
    kutusu + manset satirlari + 30 hisselik gunluk degisim tablosu +
    sektor ortalamalari. Tamamen teknik tarama ve portfoy kur verisinden
    hesaplanir; dis veri/tavsiye icermez."""
    if not satirlar:
        return ""
    sirali = sorted(satirlar, key=lambda s: (s.get("gunluk", 0) or 0), reverse=True)
    gunlukler = [s.get("gunluk", 0) or 0 for s in sirali]
    yukselen = sum(1 for g in gunlukler if g > 0)
    dusen = sum(1 for g in gunlukler if g < 0)
    ort = sum(gunlukler) / len(gunlukler) if gunlukler else 0.0
    en_yuk = sirali[:3]
    en_dus = list(reversed(sirali[-3:]))

    guclu_al = sum(1 for s in satirlar if s.get("genel") == "GÜÇLÜ AL")
    al = sum(1 for s in satirlar if s.get("genel") == "AL")
    sat_s = sum(1 for s in satirlar if s.get("genel") == "SAT")
    guclu_sat = sum(1 for s in satirlar if s.get("genel") == "GÜÇLÜ SAT")
    notr = len(satirlar) - guclu_al - al - sat_s - guclu_sat

    # 2026-11-21: "Yükselen 0 / Düşen 30" gününde başlık hâlâ "En çok yükselenler"
    # diyordu ve altında negatif hisseler listeleniyordu (canlı 20.11 bulgusu).
    # Yükselen yoksa başlık "En az düşenler" olur; renk de nötre döner.
    if yukselen:
        yuk_baslik, yuk_sinif = "▲ En çok yükselenler:", "pos"
    else:
        yuk_baslik, yuk_sinif = "▲ En az düşenler:", "muted"
    if dusen:
        dus_baslik, dus_sinif = "▼ En çok düşenler:", "neg"
    else:
        dus_baslik, dus_sinif = "▼ En az yükselenler:", "muted"

    usd = altin = ""
    try:
        p = load_portfolio()
        if p and p.get("history"):
            rates = (p["history"][-1].get("rates") or {})
            if rates.get("USD"):
                usd = f'{_ts(rates["USD"])}'.replace(".", ",")
            if rates.get("GOLD"):
                altin = f'{_ts0(rates["GOLD"])}'
    except Exception:
        pass

    # Gercek endeks seviyeleri + dolar bazindaki performans. "BIST 30 Sepeti"
    # 30 hissenin gunluk ortalamasidir; XU030 resmi endeksten ayridir.
    bugun = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul"))
    bugun_str = (f"{bugun.day} {_AYLAR[bugun.month - 1]} {bugun.year}, "
                 f"{_GUN_ADLARI[bugun.weekday()]}")
    endeks_hucreleri = ""
    pv = piyasa_verisi()
    if pv and "XU030" in pv:
        v = pv["XU030"]
        endeks_hucreleri += (
            f'<div class="pano-hucre"><div class="pano-etiket">XU030 Endeks</div>'
            f'<div class="pano-deger">{_ts(v["son"])} '
            f'<span class="{_renk(v["deg"])}">{_tyy(v["deg"])}</span></div></div>'
            f'<div class="pano-hucre"><div class="pano-etiket">XU030 Önceki Kapanış</div>'
            f'<div class="pano-deger">{_ts(v["onceki"])}</div></div>'
        )
    if pv and "XU100" in pv:
        v = pv["XU100"]
        endeks_hucreleri += (
            f'<div class="pano-hucre"><div class="pano-etiket">XU100</div>'
            f'<div class="pano-deger">{_ts(v["son"])} '
            f'<span class="{_renk(v["deg"])}">{_tyy(v["deg"])}</span></div></div>'
        )
    if pv and "XU030USD" in pv:
        d = pv["XU030USD"]["deg"]
        endeks_hucreleri += (
            f'<div class="pano-hucre"><div class="pano-etiket">XU030 Dolar Bazında</div>'
            f'<div class="pano-deger {_renk(d)}">{_tyy(d)}</div></div>'
        )

    def _fmt(v):
        return _tyy(v)

    sektor_ort = {}
    for s in satirlar:
        sektor_ort.setdefault(s.get("sektor", "Diğer"), []).append(s.get("gunluk", 0) or 0)
    sektorler = sorted(((k, sum(v) / len(v)) for k, v in sektor_ort.items()),
                       key=lambda kv: kv[1], reverse=True)
    sektor_html = " &bull; ".join(
        f"{k} <span class='{_renk(v)}'>{_fmt(v)}</span>" for k, v in sektorler)

    def _sinyal(genel):
        return ('pos' if genel in ("GÜÇLÜ AL", "AL")
                else 'neg' if genel in ("SAT", "GÜÇLÜ SAT") else '')

    satir_html = "\n".join(
        f"<tr><td>{i}</td>"
        f"<td>{_hisse_linki(s['hisse'], kok)}</td>"
        f"<td>{_ts(s.get('son', 0))}</td>"
        f"<td class='{_renk(s.get('gunluk', 0))}'><strong>{_fmt(s.get('gunluk', 0) or 0)}</strong></td>"
        f"<td class='{_renk(s.get('deg60', 0))}'>{_tyy1((s.get('deg60', 0) or 0))}</td>"
        f"<td>%{_ts0((s.get('konum', 0) or 0))}</td>"
        f"<td class='{_sinyal(s.get('genel', ''))}'><strong>{s.get('genel', '')}</strong></td></tr>"
        for i, s in enumerate(sirali, 1))

    kapsam = f"{len(sirali)}/{len(HISSELER)}"
    eksik_sembol = sorted({h for h in HISSELER} - {s["hisse"] for s in satirlar})
    gecikmeli = sorted(s["hisse"] for s in satirlar if s.get("stale"))
    uyari_html = ""
    if eksik_sembol:
        uyari_html += (' <strong style="color:#b91c1c">UYARI: ' + str(len(eksik_sembol)) +
                       ' hisse verisi alinamadi: ' + ", ".join(eksik_sembol) + '</strong>')
    if gecikmeli:
        uyari_html += ' <span style="color:#8a6512">Yerel seriden hesaplandi: ' + ", ".join(gecikmeli) + '.</span>'
    return f"""
<div class="pano">
<div class="pano-baslik">📊 Günün Panosu — BIST 30 · {kapsam} hisse · {bugun_str}, {bugun.strftime('%H:%M')} (TSİ)</div>
<div class="pano-veri">
  {endeks_hucreleri}
  <div class="pano-hucre"><div class="pano-etiket">BIST 30 Sepeti</div><div class="pano-deger {_renk(ort)}">{_fmt(ort)}</div></div>
  <div class="pano-hucre"><div class="pano-etiket">Yükselen / Düşen</div><div class="pano-deger">{yukselen} / {dusen}</div></div>
  <div class="pano-hucre"><div class="pano-etiket">$/TL</div><div class="pano-deger">{usd or '—'}</div></div>
  <div class="pano-hucre"><div class="pano-etiket">Gram Altın</div><div class="pano-deger">{(altin + ' TL') if altin else '—'}</div></div>
  <div class="pano-hucre"><div class="pano-etiket">Sinyal (AL / SAT)</div><div class="pano-deger">{guclu_al + al} / {sat_s + guclu_sat}</div></div>
</div>
<div class="pano-man">
<div><span class="{yuk_sinif}">{yuk_baslik}</span> {" &bull; ".join(f"<b>{s['hisse']}</b> {_fmt(s.get('gunluk') or 0)}" for s in en_yuk)}</div>
<div><span class="{dus_sinif}">{dus_baslik}</span> {" &bull; ".join(f"<b>{s['hisse']}</b> {_fmt(s.get('gunluk') or 0)}" for s in en_dus)}</div>
<div>📣 Sinyal dağılımı: GÜÇLÜ AL {guclu_al} &middot; AL {al} &middot; NÖTR {notr} &middot; SAT {sat_s} &middot; GÜÇLÜ SAT {guclu_sat}</div>
<div>🏷️ Sektör ortalamaları: {sektor_html}</div>
</div>
<div class="tbl-wrap">
<table class="pano-tablo">
<thead><tr><th>#</th><th>Hisse</th><th>Son (TL)</th><th>Günlük</th><th>60 Gün</th><th>Kanal</th><th>Sinyal</th></tr></thead>
<tbody>
{satir_html}
</tbody>
</table>
</div>
<p class="pano-not">Tablo, site teknik taramasından derlenmiştir; eğitim amaçlıdır, yatırım tavsiyesi değildir.{uyari_html}</p>
</div>"""


def _yazim_ani_str():
    """Raporun yazildigi ani Turkiye saatiyle kisa etiket olarak dondurur."""
    an = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul"))
    return f"Yaz\u0131m saati: {an.strftime('%H:%M')} (TS\u0130)"


def gunun_verileri_tablosu_html(teknik_satirlar=None):
    """Raporun '1. Günün Verileri (özet)' bölümünü LLM'e yazdırma yerine
    hesaplanan veriden tablo olarak üretir.

    Eylül'deki uydurma endeks vakasından sonra en sağlam yol: bu bölümde tek
    bir LLM token'ı yok — her hücre piyasa_verisi() ve teknik tarama sonucundan
    deterministik üretilir. Veri yoksa o satır hiç yazılmaz ('veri setinde yer
    almıyor' gibi dolu satırlar da olmaz).
    """
    satirlar = []
    simdi = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul"))
    satirlar.append(("Tarih", f"{simdi.day} {_AYLAR[simdi.month - 1]} {simdi.year}, "
                              f"{_GUN_ADLARI[simdi.weekday()]}, saat {simdi.strftime('%H:%M')}"))

    def _yuzde(deg):
        if deg is None:
            return ""
        sinif = "pos" if deg > 0 else ("neg" if deg < 0 else "")
        deger = f"{_tyy(deg)}"
        return f"<span class='{sinif}'>{deger}</span>" if sinif else deger

    pv = piyasa_verisi()
    if pv:
        if "XU030" in pv:
            v = pv["XU030"]
            satirlar.append(("BIST 30 (XU030) son kapanış", f"<strong>{_ts(v['son'])}</strong>"))
            satirlar.append(("BIST 30 önceki kapanış", _ts(v["onceki"])))
            satirlar.append(("BIST 30 günlük değişim", _yuzde(v["deg"])))
        if "XU100" in pv:
            v = pv["XU100"]
            satirlar.append(("BIST 100 (XU100) son kapanış", f"<strong>{_ts(v['son'])}</strong>"))
            satirlar.append(("BIST 100 önceki kapanış", _ts(v["onceki"])))
            satirlar.append(("BIST 100 günlük değişim", _yuzde(v["deg"])))
        if "USDTRY" in pv:
            v = pv["USDTRY"]
            satirlar.append(("USD/TRY", f"<strong>{_ts(v['son'])}</strong> "
                                        f"(önceki {_ts(v['onceki'])}, günlük {_yuzde(v['deg'])})"))
        if "XU030USD" in pv:
            satirlar.append(("BIST 30 dolar bazında günlük performans", _yuzde(pv["XU030USD"]["deg"])))
    if teknik_satirlar:
        sirali = ["GÜÇLÜ AL", "AL", "NÖTR", "SAT", "GÜÇLÜ SAT"]
        gruplar = {}
        for s in teknik_satirlar:
            # teknik tarama satirlarinda anahtar "genel"; "oneri" borsapy
            # satirlarinin anahtari — ikisini de kabul et (2026-11-04 keşif
            # bulgusu: yanlis anahtar sinyal dağılım satırını sessizce
            # gizliyordu, tüm satırlar "?" grubuna düşüyordu).
            gruplar.setdefault(s.get("genel") or s.get("oneri", "?"), []).append(s.get("hisse", "?"))
        parcalar = []
        for ad in sirali:
            kodlar = gruplar.get(ad)
            if not kodlar:
                continue
            # Kalabalık kovalarda tablo satırı şişmesin diye kod listesi kırpılır.
            etiket = ", ".join(kodlar) if len(kodlar) <= 5 else ", ".join(kodlar[:5]) + "…"
            parcalar.append(f"<strong>{ad}: {len(kodlar)}</strong>"
                            + (f" <small>({etiket})</small>" if etiket else ""))
        if parcalar:
            satirlar.append(("Sinyal dağılımı (30 hisse)", " · ".join(parcalar)))
    if not satirlar:
        return ""
    govde = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in satirlar)
    return ('<h2 class="section-title">1. Günün Verileri (özet)</h2>'
            '<table class="pano-tablo veri-tablo">'
            '<thead><tr><th>Gösterge</th><th>Değer</th></tr></thead>'
            f"<tbody>{govde}</tbody></table>")


# --- Hisse adi baglama katmani (2026-11-01, sorgu-hedefli ic baglanti) ---
# Rapor/derin/makro metninde gecen hisse kodu veya kurulus adinin ILK gecisi,
# o hissenin sayfasina baglanir (GSC'de ticker sorgulari 5-15. siralarda; metin
# ici baglanti hem ziyaretciye tiklanabilir yol hem arama motoruna alaka
# sinyali verir). Takma adlar bilinçli olarak KISITLI: yalniz belirsizligi
# olmayan tam kurulus adlari; "BİM", "TAV", "Enka", "koç" gibi kisa/genel
# adlar eklenmez (_sirket_adi_geciyor_mu'daki min-5-karakter kuralinin aynisi;
# or. "garanti" siradan bir sozcuk, "Garanti BBVA" unvandir). Ticker'lar
# BUYUK harf duyarlidir: "asels" kucuk harfle metin olarak birakilir.
_HISSE_LINK_TAKMA = {
    "AEFES": ["Anadolu Efes"],
    "AKBNK": ["Akbank"],
    "ASELS": ["ASELSAN", "Aselsan"],
    "ASTOR": ["Astor Enerji"],
    "BIMAS": [],
    "EKGYO": ["Emlak Konut"],
    "ENKAI": ["Enka İnşaat"],
    "EREGL": ["Erdemir", "Ereğli Demir Çelik"],
    "FROTO": ["Ford Otosan"],
    "GARAN": ["Garanti BBVA"],
    "GUBRF": ["Gübretaş", "Gübre Fabrikaları"],
    "ISCTR": ["İş Bankası"],
    "KCHOL": ["Koç Holding"],
    "KRDMD": ["Kardemir D", "Kardemir"],
    "MGROS": ["Migros"],
    "PETKM": ["Petkim"],
    "PGSUS": ["Pegasus"],
    "SAHOL": ["Sabancı Holding"],
    "SASA": ["Sasa Polyester"],
    "SISE": ["Şişecam"],
    "TAVHL": ["TAV Havalimanları"],
    "TCELL": ["Turkcell"],
    "THYAO": ["THY", "Türk Hava Yolları"],
    "TOASO": ["Tofaş"],
    "TRALT": ["Türk Altın İşletmeleri"],
    "TRMET": ["TR Anadolu Metal"],
    "TTKOM": ["Türk Telekom"],
    "TUPRS": ["Tüpraş"],
    "VAKBN": ["Vakıfbank"],
    "YKBNK": ["Yapı Kredi"],
}
_HISSE_LINK_KOD = {}
for _k, _adlar in _HISSE_LINK_TAKMA.items():
    _HISSE_LINK_KOD[_k] = _k
    for _ad in _adlar:
        _HISSE_LINK_KOD.setdefault(_ad, _k)
_HISSE_LINK_RE = re.compile(
    r"\b(" + "|".join(re.escape(a) for a in
                      sorted(_HISSE_LINK_KOD, key=len, reverse=True)) + r")\b")
# Metin dugumlerinde baglama YAPILMAYAN etiketler: tablo hucrelerindeki kodlar
# kendi sayfalara zaten bagli, basliklar baglanti tasimamali, <a> icinde
# icice baglanti olmaz, script/style/pre/code icerigi metin degildir.
_HISSE_LINK_ATLA = {"a", "script", "style", "pre", "code", "table",
                    "h1", "h2", "h3", "h4", "h5", "h6"}


def _hisse_baglantilari_uygula(fragment, kok=""):
    """Rapor parcasindaki hisse gecislerini hisse sayfalarina baglar.

    Raporda adi gecen TUM hisselerin TUM gecisleri baglanir (kullanici
    kararlari 2026-11-01: sayfa basi limit konmaz; bir hisse bir yerde
    linkli baska yerde duz metin kalmaz). Yalniz istisna "Tüpraş (TUPRS)"
    kalibidir: bir linkten hemen sonra — arada yalniz bosluk/parantez
    varken — ayni kodun parantez icindeki tekrarina link eklenmez. Bu
    bitisiklik denetimi etiket sinirlarini de tanir (cikisin kendi
    <a>…</a> ciktisi uzerinden ikinci kosum da ayni sonucu verir;
    idempotent). Tablo/baslik/<a>/script/style/pre/code icine dokunulmaz.
    href ureticilerin mevcut "{kok}hisse/KOD.html" bicimindedir;
    temiz-URL temizligi yayinda yapilir."""
    parcalar = re.split(r"(<[^>]+>)", fragment)
    atla = 0
    son_kod = None  # en son uretilen/ustlenilen baglantinin kodu
    ara = ""        # son baglantidan bu yana biriken duz metin
    aday = None     # <a href="…/hisse/KOD…"> icindeyken baglantinin kodu
    cikti = []
    for parca in parcalar:
        if parca.startswith("<"):
            m = re.match(r"</?\s*([a-zA-Z][a-zA-Z0-9]*)", parca)
            etiket = m.group(1).lower() if m else ""
            if parca.startswith("</"):
                if etiket in _HISSE_LINK_ATLA and atla > 0:
                    atla -= 1
                if etiket == "a":
                    son_kod, ara, aday = aday, "", None
                else:
                    son_kod, ara = None, ""
            else:
                if not parca.endswith("/>") and etiket in _HISSE_LINK_ATLA:
                    atla += 1
                if etiket == "a":
                    hm = re.search(r"/hisse/([A-Za-z0-9]+)", parca)
                    aday = hm.group(1).upper() if hm else None
                elif etiket in _HISSE_LINK_ATLA:
                    son_kod, ara = None, ""
            cikti.append(parca)
            continue
        if atla:
            cikti.append(parca)
            continue
        pos = 0
        for m in _HISSE_LINK_RE.finditer(parca):
            kod = _HISSE_LINK_KOD.get(m.group(0))
            if kod is None:
                continue
            if kod == son_kod and not (ara + parca[pos:m.start()]).strip(" ("):
                continue  # "Tüpraş (TUPRS)": bitisik tekrara link eklenmez
            cikti.append(parca[pos:m.start()])
            cikti.append(f'<a href="{kok}hisse/{kod}.html">{m.group(0)}</a>')
            pos = m.end()
            son_kod, ara = kod, ""
        cikti.append(parca[pos:])
        ara += parca[pos:]
    return "".join(cikti)


def _ozet_html(teknik_satirlar, html_icerik):
    """Rapor başındaki türetilmiş özet (2026-11-04 dış inceleme önerisi):
    yalnız teknik_satirlar'daki deterministik verilerden üretilir; LLM
    metniyle sayı çatışması bu katmanda oluşamaz. Veri yoksa sessizce boş
    döner (fail-open)."""
    veri = [s for s in (teknik_satirlar or []) if s.get("hisse")]
    if len(veri) < 5:
        return ""

    def _f(v):
        v = v or 0
        return _tyy(v)

    yuk = sum(1 for s in veri if (s.get("gunluk") or 0) > 0)
    dus = sum(1 for s in veri if (s.get("gunluk") or 0) < 0)
    sirali = sorted(veri, key=lambda s: (s.get("gunluk") or 0), reverse=True)
    g_al = sum(1 for s in veri if s.get("genel") == "GÜÇLÜ AL")
    al = sum(1 for s in veri if s.get("genel") == "AL")
    sat_s = sum(1 for s in veri if s.get("genel") == "SAT")
    g_sat = sum(1 for s in veri if s.get("genel") == "GÜÇLÜ SAT")
    notr = len(veri) - g_al - al - sat_s - g_sat
    sektor_ort = {}
    for s in veri:
        sektor_ort.setdefault(s.get("sektor", "Diğer"), []).append(s.get("gunluk", 0) or 0)
    sektorler = sorted(((k, sum(v) / len(v)) for k, v in sektor_ort.items()),
                       key=lambda kv: kv[1], reverse=True)
    madde = [f"<li>BIST 30 taramasında {len(veri)} hisseden {yuk} tanesi yükseldi, "
             f"{dus} tanesi düştü.</li>",
             f"<li>Günün en güçlü hissesi {sirali[0]['hisse']} ({_f(sirali[0].get('gunluk'))}); "
             f"en zayıf {sirali[-1]['hisse']} ({_f(sirali[-1].get('gunluk'))}).</li>",
             f"<li>Sinyal dağılımı: GÜÇLÜ AL {g_al} &middot; AL {al} &middot; NÖTR {notr} "
             f"&middot; SAT {sat_s} &middot; GÜÇLÜ SAT {g_sat}.</li>"]
    if sektorler:
        madde.append(f"<li>Sektör lideri {sektorler[0][0].replace('&', '&amp;')} "
                     f"({_f(sektorler[0][1])}); en zayıf sektör "
                     f"{sektorler[-1][0].replace('&', '&amp;')} ({_f(sektorler[-1][1])}).</li>")
    m_nakit = re.search(r"<td>\s*NAKİT\s*</td>((?:\s*<td[^>]*>[\s\S]*?</td>){1,3})",
                        html_icerik or "")
    if m_nakit:
        n = re.search(r"\d{1,3}", m_nakit.group(1))
        if n:
            madde.append(f"<li>Model portföyün nakit ağırlığı %{n.group(0)}.</li>")
    return '<h2 class="section-title">Özet</h2><ul>' + "".join(madde) + "</ul>"


def _metodoloji_html():
    """Sabit metodoloji/terimler bloğu (2026-11-04 dış inceleme önerisi):
    osilatör oyu ile genel sinyal farkı dahil; her raporun sonuna eklenir
    ve .md aynasına otomatik düşer."""
    return """
<h2 class="section-title">Metodoloji ve Terimler</h2>
<ul>
<li><strong>Sinyal (genel):</strong> hisse bazlı genel teknik değerlendirme (GÜÇLÜ AL / AL / NÖTR / SAT / GÜÇLÜ SAT); panoda ve teknik tarama tablosunda görülür.</li>
<li><strong>Osilatör oyu:</strong> RSI, StochK, MACD, CCI, WT gibi göstergelerin bireysel AL/SAT oyları; "11 al/8 sat" biçiminde verilir ve genel sinyalle çelişebilir (örneğin pano sinyali SAT iken osilatör oylarında bir hisse pozitif ayrışabilir).</li>
<li><strong>WT (Wave Trend):</strong> kısa vadeli döngü (tepe/dip) osilatörü; AL/SAT oyu üretir.</li>
<li><strong>Kanal (%N):</strong> fiyatın 60 günlük regresyon kanalı içindeki konumu; %0 kanal altına yakın (dip bölgesi), %100 kanal üstüne yakın (tepe bölgesi).</li>
<li><strong>ADX:</strong> Ortalama Yön Endeksi; 25 üzeri değer güçlü trendi, 20 altı değer zayıf/yatay seyri gösterir.</li>
<li><strong>r:</strong> 60 günlük pencerede hesaplanan Pearson korelasyon katsayısı (trend gücü göstergesi); model portföy tablosunda parantez içinde verilir.</li>
<li><strong>NAKİT:</strong> model portföyde hisseye ayrılmamış, korunabilirlik için tutulan oran.</li>
</ul>"""


def rapor_sayfasi(html_icerik, date_str, baslik="Günlük Piyasa Raporu",
                  alt_baslik="BIST 30 &bull; Yapay zeka destekli günlük analiz",
                  kok_yol=None, aciklama=None, ses_url=None, teknik_satirlar=None,
                  ajanda=None, donus_yolu="raporlar.html",
                  donus_etiket="Tüm raporlara dön"):
    if kok_yol is None:
        kok_yol = f"raporlar/{date_str}.html"
    # Gorunur tarihler Turkce (kullanici karari, 2026-10-06); dosya adlari ve
    # JSON-LD/makine alanlari ISO kalir (siralanabilir + schema.org zorunlusu).
    tr_tarih = _tr_tarih(date_str)
    if aciklama is None:
        aciklama = (f"{tr_tarih} tarihli BIST 30 {baslik.lower()}: yönetici özeti, haber ve makro "
                    f"değerlendirme, hisse bazlı teknik analiz ve model portföy önerisi.")
    # Ses: kucuk "🔊 Sesli Oku" dugmesi tarayicinin yerlesik sesiyle okur
    # (_sesli_okuma_js); MP3 varsa tek satirlik karmasik olmayan oynatici.
    # Eski kocaman "Raporu Dinle" kutusu kaldirildi (fazla yer kapliyordu).
    ses_bolumu = ""
    if ses_url:
        ses_bolumu = f"""
<div class="card sesli-bulten" style="margin:0 0 18px; padding:8px 14px; display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
  <strong style="font-size:13px; white-space:nowrap">🔊 Sesli bülten</strong>
  <audio controls preload="none" src="{ses_url}" style="flex:1; min-width:220px; height:34px;"></audio>
</div>"""
    kok = "../" if "/" in (kok_yol or "") else ""
    icerik = f"""
<div class="hero">
<h1>{baslik}</h1>
<div class="meta hero-meta"><span class="badge">{tr_tarih}</span><span class="badge">{_yazim_ani_str()}</span><span>{alt_baslik}</span>
<button type="button" class="ses-btn" id="sesli-okuma-btn" onclick="sesliOkuToggle(this,'rapor-govde')" aria-label="Raporu sesli oku">🔊 Sesli Oku</button>
{paylas_html(f"{baslik} — {tr_tarih}", (SITE_URL + (kok_yol or f"raporlar/{date_str}.html")).removesuffix(".html"))}</div>
</div>
{_bist30_sepeti_sparkline()}
{ses_bolumu}
{_pano_html(teknik_satirlar, kok)}
{_ajanda_html(ajanda or [], limit=14, kok=kok)}
<article class="report" id="rapor-govde">{_ozet_html(teknik_satirlar, html_icerik)}{_hisse_baglantilari_uygula(html_icerik, kok)}{_metodoloji_html()}</article>
<p style="margin-top:18px"><a href="{kok}{donus_yolu}">&larr; {donus_etiket}</a></p>
{_sesli_okuma_js()}"""
    ld_ek = json.dumps({
        "@context": "https://schema.org", "@type": "Article",
        "headline": f"{baslik} — {tr_tarih}", "datePublished": date_str,
        "dateModified": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds"),
        "inLanguage": "tr", "description": aciklama,
        "author": {"@type": "Organization", "name": SITE_ADI, "url": SITE_URL},
        "publisher": {"@type": "Organization", "name": SITE_ADI, "url": SITE_URL},
        "mainEntityOfPage": SITE_URL + (kok_yol or "").removesuffix(".html"),
    }, ensure_ascii=False)
    # 2026-11-08 (Search Console verisi): <title> sorgu kelimeleri tasisin —
    # sayfalar konum 3-8'de gösterilip 0 tıklama aliyordu (titlematchScore).
    # H1, description ve JSON-LD headline degismez; yalnizca <title> zenginlesir.
    return _sayfa(f"{baslik} — BIST 30 · {tr_tarih}", icerik, "raporlar", kok=kok,
                  aciklama=aciklama, yol=kok_yol, ld_ek=ld_ek)


def build_html(report, date_str, teknik_satirlar=None, ajanda=None):
    # Veri bölümü artık sistem tarafından tablo olarak üretiliyor; LLM eski
    # alışkanlıkla "## 1. Günün Verileri" yazarsa sessizce atılır (uydurma
    # rakamın sayfaya girmesinin tek yolu bile kapatılır).
    report = re.sub(r"^##\s*1\.\s*Gün[üu]n Verileri[^\n]*\n(?:^(?!##).*\n?)*", "",
                    report, flags=re.M)
    ses_url = None
    if os.path.exists(os.path.join("raporlar", f"{date_str}.mp3")):
        ses_url = f"../raporlar/{date_str}.mp3"
    return rapor_sayfasi(gunun_verileri_tablosu_html(teknik_satirlar) + markdown_to_html(report),
                         date_str, ses_url=ses_url,
                         teknik_satirlar=teknik_satirlar, ajanda=ajanda)


def sparkline_svg(history):
    """Portfoy gecmisini Chart.js ile karsilastirmali cizgi grafige donusturur.

    Onceki elle-cizilen SVG yerine hazir bir grafik kutuphanesi (Chart.js,
    CDN uzerinden _sayfa()'nin <head> kismina ekleniyor) kullaniliyor.
    Bunun getirdigi avantajlar:
      - Excel/Office tarzi duzgun eksen, izgara ve yumusatilmis cizgiler.
      - Dokunmatik ekranlarda (mobil) tooltip native olarak calisiyor;
        Chart.js touchstart/touchmove olaylarini kendisi dinliyor, ozel
        bir tiklama mantigi yazmaya gerek kalmadi.
      - Tooltip icinde hem gunun degeri hem de baslangictan bugune %
        degisim otomatik hesaplanip gosteriliyor.
    """
    if not history:
        return ""

    etiketler = [item["date"] for item in history]
    stocks = [round(float(item.get("total", 0)), 2) for item in history]
    benchmarks = [item.get("benchmarks") or {} for item in history]
    golds = [round(float(item.get("GOLD", stocks[i])), 2) for i, item in enumerate(benchmarks)]
    usds = [round(float(item.get("USD", stocks[i])), 2) for i, item in enumerate(benchmarks)]
    deposits = [round(float(item.get("DEPOSIT", stocks[i])), 2) for i, item in enumerate(benchmarks)]
    xu100 = [item.get("XU100") for item in benchmarks]
    xu100_var = all(v is not None for v in xu100) and any(xu100)
    xu100_veri = [round(float(v), 2) for v in xu100] if xu100_var else None
    xu030 = [item.get("XU030") for item in benchmarks]
    xu030_var = all(v is not None for v in xu030) and any(xu030)
    xu030_veri = [round(float(v), 2) for v in xu030] if xu030_var else None

    # Enflasyon kiyas cizgisi: son yayinlanan TUIK yillik TUFE (TradingView
    # ekonomik takvim ucundan cekilir; erisilemezse cache/varsayilan).
    enflasyon_oran, enflasyon_etiket = _enflasyon_yukle()
    try:
        bas_t = datetime.strptime(history[0]["date"], "%Y-%m-%d")
        enflasyon_veri = [
            round(100000 * ((1 + enflasyon_oran) ** ((datetime.strptime(item["date"], "%Y-%m-%d") - bas_t).days / 365)), 2)
            for item in history
        ]
    except Exception:
        enflasyon_veri = None

    import random
    import json as _json
    grafik_id = f"portfoy-grafik-{random.randint(100000, 999999)}"

    datasetler = [
        {"label": "Deneme Portföyü (Hisseler)", "data": stocks, "borderColor": "#047857", "backgroundColor": "#047857"},
        {"label": "Altın", "data": golds, "borderColor": "#d97706", "backgroundColor": "#d97706"},
        {"label": "Dolar", "data": usds, "borderColor": "#2563eb", "backgroundColor": "#2563eb"},
        {"label": "Mevduat", "data": deposits, "borderColor": "#94a3b8", "backgroundColor": "#94a3b8", "borderDash": [6, 4]},
    ]
    if xu100_veri:
        datasetler.append({"label": "BIST 100 Endeksi", "data": xu100_veri, "borderColor": "#7c3aed", "backgroundColor": "#7c3aed", "borderDash": [2, 2]})
    if xu030_veri:
        datasetler.append({"label": "BIST 30 Endeksi", "data": xu030_veri, "borderColor": "#e11d48", "backgroundColor": "#e11d48", "borderDash": [2, 2]})
    if enflasyon_veri:
        datasetler.append({"label": enflasyon_etiket, "data": enflasyon_veri, "borderColor": "#c026d3", "backgroundColor": "#c026d3", "borderDash": [4, 3]})
    veri = {"labels": etiketler, "datasets": datasetler}
    veri_json = _json.dumps(veri, ensure_ascii=False)

    return f"""
<div class="pgrafik-sarmal">
<div style="position:relative; height:340px; min-width:640px;">
<canvas id="{grafik_id}"></canvas>
</div>
<p class="pgrafik-ipucu">↔ Grafiği sağa-sola kaydırabilirsiniz</p>
</div>
<style>
.pgrafik-sarmal{{overflow-x:auto;-webkit-overflow-scrolling:touch}}
.pgrafik-ipucu{{display:none;margin:6px 0 0;color:var(--muted);font-size:12px;text-align:center}}
@media(max-width:700px){{.pgrafik-ipucu{{display:block}}}}
</style>
<script>
document.addEventListener('DOMContentLoaded', function() {{
(function() {{
    var veri = {veri_json};
    var baslangiclar = veri.datasets.map(function(d) {{ return d.data[0]; }});
    var mobil = window.matchMedia('(max-width: 700px)').matches;
    var ctx = document.getElementById('{grafik_id}').getContext('2d');
    new Chart(ctx, {{
        type: 'line',
        data: {{
            labels: veri.labels,
            datasets: veri.datasets.map(function(d) {{
                return Object.assign({{}}, d, {{
                    borderWidth: mobil ? 2 : 3,
                    pointRadius: mobil ? 0 : 2,
                    pointHitRadius: 14,
                    tension: 0.15,
                    fill: false,
                }});
            }})
        }},
        options: {{
            responsive: true,
            maintainAspectRatio: false,
            interaction: {{ mode: 'nearest', intersect: false }},
            plugins: {{
                legend: {{ position: 'top', labels: {{ boxWidth: mobil ? 10 : 12, padding: mobil ? 6 : 10, font: {{ size: mobil ? 11 : 12, weight: '600' }} }} }},
                tooltip: {{
                    callbacks: {{
                        label: function(ctx2) {{
                            var idx = ctx2.datasetIndex;
                            var ilk = baslangiclar[idx];
                            var son = ctx2.parsed.y;
                            var yuzde = ilk ? ((son - ilk) / ilk * 100) : 0;
                            var isaret = yuzde >= 0 ? '+' : '';
                            var sonStr = son.toLocaleString('tr-TR', {{maximumFractionDigits: 2}});
                            return ctx2.dataset.label + ': ' + sonStr + ' TL (' + isaret + yuzde.toFixed(2) + '%)';
                        }}
                    }}
                }}
            }},
            scales: {{
                y: {{ ticks: {{ callback: function(v) {{ return v.toLocaleString('tr-TR') + (mobil ? '' : ' TL'); }} }} }},
                x: {{ ticks: {{ maxRotation: 0, autoSkip: true, maxTicksLimit: mobil ? 6 : 8 }} }}
            }}
        }}
    }});
}})();
}});
</script>
"""


def _portfoy_satirlari(p, limit=None, en_iyi=False):
    """Portfoy tablosu satirlari. en_iyi=True ise getirisi en yuksek
    hisselerden siralar (ana sayfadaki 'en iyi 8' ozeti icin).
    Bedelsiz/bölünme çarpanları güncel fiyata uygulanır (adetler sabittir,
    _gecmis_carpan düzeni); olay yoksa çarpan 1'dir."""
    son = p["history"][-1]
    aksiyonlar = _kurumsal_aksiyonlar(p.get("shares", {}).keys()) if p.get("shares") else {}
    baslangic = p.get("start_date", "")
    satirlar = []
    for h in p.get("shares", {}):
        ilk = p["initial_prices"].get(h)
        guncel = son["prices"].get(h, ilk)
        if ilk and guncel:
            # Getiri çarpanlı (bedelsiz düzeni); "Son Fiyat" sütunu ham piyasa
            # fiyatını gösterir — bedelsiz/bölünme döneminde iki değer ayrışır.
            guncel_ayarli = guncel * _gecmis_carpan(aksiyonlar.get(h, {}), son["date"], baslangic)
            fark = ((guncel_ayarli - ilk) / ilk) * 100
            satirlar.append((h, fark))
    if en_iyi:
        satirlar.sort(key=lambda x: x[1], reverse=True)
    if limit:
        satirlar = satirlar[:limit]
    return "".join(
        f"<tr><td><a href=\"hisse/{h}\"><strong>{h}</strong></a></td><td>{_ts(p['shares'][h])}</td>"
        f"<td>{_ts(p['initial_prices'].get(h, 0))} TL</td>"
        f"<td>{_ts(son['prices'].get(h, p['initial_prices'].get(h, 0)))} TL</td>"
        f"<td class='{_renk(fark)}'>{_tyy(fark)}</td></tr>"
        for h, fark in satirlar
    )


def _portfoy_risk(p):
    """Gecmis veriden risk/getiri olcutleri: maksimum dusus, volatilite
    (yilliklandirilmis), yilliklandirilmis getiri, kazanan/kaybeden hisse sayisi."""
    hist = [g for g in (p.get("history") or []) if g.get("total")]
    if len(hist) < 3:
        return None
    toplamlar = [float(g["total"]) for g in hist]
    tepe, dd = toplamlar[0], 0.0
    for t in toplamlar:
        tepe = max(tepe, t)
        if tepe > 0:
            dd = min(dd, t / tepe - 1.0)
    gunluk = [float(g.get("daily_pct", 0) or 0) / 100.0 for g in hist[1:]]
    ort = sum(gunluk) / len(gunluk) if gunluk else 0.0
    varyans = (sum((x - ort) ** 2 for x in gunluk) / (len(gunluk) - 1)
               if len(gunluk) > 1 else 0.0)
    vol = (varyans ** 0.5) * (252 ** 0.5) * 100
    # 'Islem gunu' sayimi yalnizca hafta ici satirlardan olur; Pazar satirlari
    # (2026-09-06 baslangic, 2026-10-11) sayimi bir gun fazla gosteriyordu
    # (25.10 denetim bulgusu: 36 yerine 35).
    islem_gunleri = [g for g in hist
                     if datetime.strptime(str(g["date"]), "%Y-%m-%d").weekday() < 5]
    gun_sayisi = max(1, len(islem_gunleri) - 1)
    yillik = (((toplamlar[-1] / toplamlar[0]) ** (252.0 / gun_sayisi) - 1) * 100
              if gun_sayisi > 0 and toplamlar[0] > 0 else 0.0)
    baslangic = p.get("initial_prices") or {}
    sonuncu = hist[-1].get("prices") or {}
    kazanan = kaybeden = 0
    for kod, ilk in baslangic.items():
        son_f = sonuncu.get(kod)
        if not ilk or son_f is None:
            continue
        if son_f >= ilk:
            kazanan += 1
        else:
            kaybeden += 1
    return {"dd": dd * 100, "vol": vol, "yillik": yillik,
            "kazanan": kazanan, "kaybeden": kaybeden, "gun": gun_sayisi}


def _portfoy_istatistikleri(p):
    son = p["history"][-1]
    risk = _portfoy_risk(p) or {}
    # Temettü kartı yalnızca kayıtta alan varsa çıkar (göç öncesi eski veriyle
    # "0,00 TL" yanılgısı olmasın); göç + ajan güncellemesi sonrası hep vardır.
    temettu_html = ""
    if "temettu_nakit" in son:
        temettu_toplam = float(son.get("temettu_nakit") or 0)
        temettu_html = (
            f'<div class="stat"><div class="label">Temettü Geliri (net)</div>'
            f'<div class="value">{_ts(temettu_toplam)} TL</div>'
            f'<div style="font-size:11px;color:var(--muted)">stopaj %15 sonrası; yeniden yatırılmaz</div></div>'
        )
    risk_html = ""
    if risk:
        risk_html = (
            f'<div class="stat"><div class="label">Maksimum Düşüş</div>'
            f'<div class="value neg">{_tyy(risk["dd"])}</div></div>'
            f'<div class="stat"><div class="label">Volatilite (yıllık)</div>'
            f'<div class="value">{_ts1(risk["vol"])}%</div></div>'
            f'<div class="stat"><div class="label">Yıllıklandırılmış Getiri</div>'
            f'<div class="value {_renk(risk["yillik"])}">{_tyy(risk["yillik"])}</div>'
            f'<div style="font-size:11px;color:var(--muted)">kısa dönem — ihtiyatlı okunmalı</div></div>'
            f'<div class="stat"><div class="label">Kazanan / Kaybeden</div>'
            f'<div class="value">{risk["kazanan"]} / {risk["kaybeden"]}</div>'
            f'<div style="font-size:11px;color:var(--muted)">{risk["gun"]} işlem günü</div></div>'
        )
    kiyas = ""
    bm = (son.get("benchmarks") or {})
    adlar = {"XU030": "BIST 30", "XU100": "BIST 100", "GOLD": "Gram altın",
             "USD": "Dolar", "DEPOSIT": "Mevduat (faiz)"}
    if bm:
        satir = [f"<tr><td><strong>Bu portföy</strong></td>"
                 f"<td class='{_renk(son['pct'])}'>{_tyy(son['pct'])}</td><td>—</td></tr>"]
        for anahtar in ("XU030", "XU100", "GOLD", "USD", "DEPOSIT"):
            deger = bm.get(anahtar)
            if not deger:
                continue
            yuzde = (float(deger) / float(p["initial_capital"]) - 1) * 100
            fark = son["pct"] - yuzde
            satir.append(
                f"<tr><td>{adlar.get(anahtar, anahtar)} (aynı dönem)</td>"
                f"<td class='{_renk(yuzde)}'>{_tyy(yuzde)}</td>"
                f"<td class='{_renk(fark)}'>{_ty(fark)} puan</td></tr>")
        kiyas = ("<h3 class=\"section-title\">Piyasa Karşılaştırması"
                 "<span style=\"font-size:12px;color:var(--muted);font-weight:400\">"
                 "(aynı 100.000 TL tabanı; son sütun portföyün farkı)</span></h3>"
                 "<div class=\"card\" style=\"padding:8px 24px 16px\"><div class=\"tbl-wrap\">"
                 "<table><tr><th>Karşılaştırma</th><th>Getiri</th><th>Portföy farkı</th></tr>"
                 + "".join(satir) + "</table></div></div>")
    return f"""
<div class="stats">
<div class="stat"><div class="label">Güncel Değer</div><div class="value">{_ts0(son['total'])} TL</div></div>
<div class="stat"><div class="label">Günlük Değişim</div><div class="value {_renk(son['daily_pct'])}">{_tyy(son['daily_pct'])}</div></div>
<div class="stat"><div class="label">Toplam Getiri</div><div class="value {_renk(son['pct'])}">{_tyy(son['pct'])}</div></div>
<div class="stat"><div class="label">Başlangıç</div><div class="value" style="font-size:16px">{p['start_date']}</div></div>
{temettu_html}
{risk_html}
</div>
{kiyas}
<p style="color:var(--muted); font-size:12px; margin:0 0 18px">Getiri tek başına başarı göstergesi değildir: portföy aynı dönemde BIST 30/100 ve altın/dolar ile karşılaştırılır. Pozitif getiri, endeksin altında kalıyorsa görece zayıftır.</p>"""


# Turkce tarih bicimi (locale bagimliligi olmadan): "8 Eylul 2026, Sali"
_AYLAR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
          "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık"]
_GUN_ADLARI = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]


def _tr_tarih(iso_tarih):
    """'2026-09-08' -> '8 Eylül 2026, Salı' (bozuk formatta None doner)."""
    try:
        d = datetime.strptime(iso_tarih, "%Y-%m-%d")
        return f"{d.day} {_AYLAR[d.month - 1]} {d.year}, {_GUN_ADLARI[d.weekday()]}"
    except (ValueError, TypeError):
        return iso_tarih


def _tr_tarih_sade(iso_tarih):
    """'2026-09-08' -> '8 Eylül 2026' (gun adi olmadan; bozuk formatta None doner)."""
    try:
        d = datetime.strptime(iso_tarih, "%Y-%m-%d")
        return f"{d.day} {_AYLAR[d.month - 1]} {d.year}"
    except (ValueError, TypeError):
        return None


_DERS_KONU_RE = re.compile(r"Bugünün Dersi:\s*(.+?)</h2>", re.S)


def _ders_konusu(dosya_adi):
    """haftasonu-egitimi/<tarih>.html dosyasindaki ders konusunu dondurur; yoksa None."""
    try:
        with open(os.path.join("haftasonu-egitimi", dosya_adi), encoding="utf-8") as fh:
            icerik = fh.read()
    except OSError:
        return None
    m = _DERS_KONU_RE.search(icerik)
    if not m:
        return None
    konu = re.sub(r"<[^>]+>", " ", m.group(1))
    konu = re.sub(r"\s+", " ", html.unescape(konu)).strip()
    return konu or None


def _html_dosyalari(dizin):
    """Dizindeki .html dosyalari, en yeni once (isim sirali ISO tarih)."""
    try:
        return sorted((fn for fn in os.listdir(dizin) if fn.endswith(".html")), reverse=True)
    except OSError:
        return []


def _hub_kartlari(dosyalar, alt_etiket, suffix="", href_on="raporlar/"):
    """Arsiv dosya adlarini en yeni once rcard gridine dokar; bos ise not.
    2026-11-04 (ajan-okunurluk): kartlar ay-yil h2 bolumlerine gruplandi —
    baslik iskeleti chunk sinirlarini belirginlestirir; insan okuyucuda
    uzun liste taranirligi artar."""
    if not dosyalar:
        return ('<p style="color:var(--muted)">Bu bölümde henüz arşiv raporu yok; '
                "ilk rapor üretildiğinde burada listelenecek.</p>")
    AY_TR = {1: "Ocak", 2: "Şubat", 3: "Mart", 4: "Nisan", 5: "Mayıs", 6: "Haziran",
             7: "Temmuz", 8: "Ağustos", 9: "Eylül", 10: "Ekim", 11: "Kasım", 12: "Aralık"}
    aylar = {}
    for fn in sorted(dosyalar, reverse=True):
        on_ek = fn[:7]
        anahtar = on_ek if (len(fn) > 7 and on_ek[:4].isdigit() and fn[4] == "-") else "diger"
        aylar.setdefault(anahtar, []).append(fn)
    bolumler = []
    for anahtar in sorted(aylar, reverse=True):
        kartlar = "".join(
            f'<a class="rcard" href="{href_on}{fn}"><span class="date">'
            f'{_tr_tarih(fn[:-5].replace(suffix, ""))}</span>'
            f'<span class="sub">{alt_etiket} &rarr;</span></a>'
            for fn in aylar[anahtar])
        if anahtar == "diger":
            etiket = "Diğer"
        else:
            y, a = anahtar[:4], int(anahtar[5:7])
            etiket = f"{AY_TR.get(a, '')} {y}"
        bolumler.append(f"<h2 class='section-title'>{etiket}</h2>"
                        f'<div class="grid">{kartlar}</div>')
    return "".join(bolumler)


def build_hub_sayfalari():
    """Rapor turu basina arsiv-hub sayfalari yazar (2026-10-06 kullanici karari).

    kok derin-analiz.html / makro-analiz.html artik 'en son raporun tam sayfasi'
    DEGIL; o ture ait tum raporlarin kart listesi (hub). En son raporun tam
    sayfasi her zaman tarihli arsiv dosyasinda (raporlar/<tarih>...). raporlar.html
    de gunluk raporlarin hub'i — anasayfa ile arsiv artik ayri sayfalar.
    Gunluk bot, derin_analiz.py ve makro_analiz.py her yayindan sonra cagirir;
    raporlar/ klasorunu taradigindan hangi kosu tetiklerse tetiklesin hub'lar
    taze kalir.
    """
    tum = sorted((fn for fn in os.listdir("raporlar") if fn.endswith(".html")),
                 reverse=True)
    gunluk = [fn for fn in tum if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.html", fn)]
    derin = _html_dosyalari("derin-analiz")
    makro = _html_dosyalari("makro-analiz")
    haftasonu_sayfalar = _html_dosyalari("haftasonu")

    hublar = [
        ("raporlar.html", "raporlar", "Günlük Raporlar Arşivi", "Günlük Piyasa Raporları",
         "BIST 30 günlük piyasa raporlarının tamamı, en yeniden eskiye.",
         gunluk, "Günlük raporu aç", "", "raporlar/"),
        ("derin-analiz.html", "derin", "Derin Analiz Arşivi", "Derin Analizler",
         "BIST 30'un günün kapanışıyla üretilen derinlemesine analizlerinin tamamı.",
         derin, "Derin analizi aç", "", "derin-analiz/"),
        ("makro-analiz.html", "makro", "Makro Analiz Arşivi", "Makro Analizler",
         "Haftalık makroekonomik değerlendirmelerin tamamı.",
         makro, "Makro analizi aç", "", "makro-analiz/"),
        # 17.10 kullanici karari: haftasonu gundemi de digerleri gibi kendi
        # hub'ina kavustu (kok haftasonu.html artik son bulten degil, arsiv listesi).
        ("haftasonu.html", "haftasonu", "Hafta Sonu Gündem Arşivi", "Hafta Sonu Gündemi",
         "Hafta sonu haberlerinden üretilen gündem değerlendirmeleri ve yeni hafta ajandalarının tamamı.",
         haftasonu_sayfalar, "Gündemi aç", "", "haftasonu/"),
    ]
    for yol, aktif, title, h1, aciklama, dosyalar, etiket, suffix, href_on in hublar:
        icerik = f"""
<div class="hero">
<h1>{h1}</h1>
<div class="meta"><span>{aciklama}</span></div>
</div>
{_hub_kartlari(dosyalar, etiket, suffix, href_on=href_on)}"""
        with open(yol, "w", encoding="utf-8") as f:
            f.write(_sayfa(title, icerik, aktif, yol=yol, aciklama=aciklama))

    # (2026-10-07 kullanici karari): /raporlar/ ara yolu KALDIRILDI — gunluk
    # raporlar diger turler gibi kendi adiyla agac kurar: /raporlar (hub,
    # kok raporlar.html) + /raporlar/<tarih>.html. Eski /raporlar/* URL'leri
    # _redirects ile /raporlar tarafina 301'lenir.

    # Borsa Okulu hub'i (2026-10-06): dersler haftasonu-egitimi/ altinda yasar;
    # kartlarda ders konusu da gosterilir (_ders_konusu h2 basligini okur).
    try:
        dersler = sorted((fn for fn in os.listdir("haftasonu-egitimi")
                          if fn.endswith(".html")), reverse=True)
    except OSError:
        dersler = []
    ders_kartlari = []
    for fn in dersler:
        konu = _ders_konusu(fn) or "Dersi aç"
        if len(konu) > 80:
            konu = konu[:77] + "..."
        ders_kartlari.append(
            f'<a class="rcard" href="haftasonu-egitimi/{fn}"><span class="date">'
            f'{_tr_tarih(fn[:-5])}</span><span class="sub">{konu} &rarr;</span></a>')
    ders_govde = (f'<div class="grid">{"".join(ders_kartlari)}</div>' if ders_kartlari else
                  '<p style="color:var(--muted)">Henüz ders yayımlanmadı; ilk ders '
                  'hafta sonunda burada listelenecek.</p>')
    icerik_e = f"""
<div class="hero">
<h1>Hafta Sonu Borsa Okulu</h1>
<div class="meta"><span>Tüm dersler, en yeniden eskiye — her Cumartesi/Pazar yeni ders.</span></div>
</div>
{ders_govde}"""
    with open("haftasonu-egitimi.html", "w", encoding="utf-8") as f:
        f.write(_sayfa("Borsa Okulu Arşivi", icerik_e, "egitim",
                       yol="haftasonu-egitimi.html",
                       aciklama="Hafta sonu borsa eğitimi derslerinin tamamı; "
                                "her Cumartesi/Pazar yeni ders."))
    logger.info("[Hub] %d gunluk / %d derin / %d makro / %d haftasonu / %d ders karti yazildi.",
                len(gunluk), len(derin), len(makro), len(haftasonu_sayfalar), len(ders_kartlari))


def ana_sayfa_tazele():
    """Ana sayfayi (index.html) guncel arsivlerle yeniden uretir.

    Gunluk bot sabah build_index_html ile uretir; derin (12:23 TSI) ve
    makro yayinlari gun icinde SONRA geldiginden ana sayfa kartlari bir
    sonraki sabaha kadar bayat kaliyordu (2026-10-07: derin karti dünkü
    raporda kaldi). Derin/makro akislari yayindan sonra bunu cagirir.
    Teknik secimleri son dolu haliyle data/teknik-oneriler.json'dan
    geri okunur.
    """
    raporlar = sorted((fn for fn in os.listdir("raporlar")
                       if fn.endswith(".html")), reverse=True)
    teknik_oneriler = None
    try:
        with open("data/teknik-oneriler.json", encoding="utf-8") as tf:
            teknik_oneriler = json.load(tf)
    except (OSError, ValueError):
        teknik_oneriler = None
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(build_index_html(load_portfolio(), raporlar, teknik_oneriler))


def _hkutu_arka(deg):
    """Gunluk Isi Haritasi ile AYNI olcek (_isi_renk aynasi): |degisim| buyudukce
    zemin koyulastir. CSS rgba() NOKTA ayirici ister; _tr_sayi kullanilmaz
    (virgul gecersiz rgba uretir ve hucreler renksiz kalir)."""
    a = min(0.15 + abs(deg) / 3.0 * 0.80, 0.92)
    return ("4,120,87" if deg >= 0 else "185,28,28") + f",{a:.2f}"


def _hkutu_metin(deg):
    """Acik temada kutunun metin rengi: zemin parlakligina gore siyah/beyaz.

    2026-11-13 (kullanici: "kutuda bicimsizlik var"): metin sabit beyazdi ve
    acik zeminlerde okunmuyordu — olcum: 30 kutunun 28'i 4.5:1 altinda, en
    kotu 1.29:1 (TTKOM, alfa 0.18). Zemin beyaz kart uzerine bindirilip WCAG
    bagil parlakligi hesaplanir; esik 0.18 — altinda beyaz, ustunde siyah.
    Iki renk de esikte ~4.5:1 verir. Karanlik temada CSS (html.dark .hkutu)
    daima beyaz yazar; bu deger yalniz acik tema icindir."""
    a = min(0.15 + abs(deg) / 3.0 * 0.80, 0.92)
    r, g, b = (4, 120, 87) if deg >= 0 else (185, 28, 28)
    kanal = []
    for c in (r, g, b):
        v = (c * a + 255 * (1 - a)) / 255.0
        kanal.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
    parlaklik = 0.2126 * kanal[0] + 0.7152 * kanal[1] + 0.0722 * kanal[2]
    return "#fff" if parlaklik < 0.18 else "#000"


def _hkutu_ogesi(kod, profiller, ticker):
    """Ana sayfa kapsam kutusu (2026-11-11, kullanici talebi: "teknik taramadaki
    isi kutusu gibi ama fiyatli"): kod + fiyat + gunluk %, degisime gore rgba
    zemin. ticker.json STATIK yedektir (JS'siz okuyucu), canlisini kutular.js
    tarayicida yazar; verisi olmayan kod notral zeminde '—' ile kalir."""
    s = ticker.get(kod)
    if isinstance(s, dict) and isinstance(s.get("f"), (int, float)) and s["f"] > 0:
        d = s.get("d") if isinstance(s.get("d"), (int, float)) else 0.0
        yuzde = ("+" if d >= 0 else "") + _tr_sayi(d) + "%"
        fiyat = f'<span class="hfiyat">{_tr_sayi(s["f"])} TL</span>'
        arka = _hkutu_arka(d)
        metin = _hkutu_metin(d)
    else:
        yuzde = "—"
        fiyat = '<span class="hfiyat">—</span>'
        arka = "100,116,139,0.18"
        metin = "#000"
    return (f'<a class="hkutu" href="hisse/{kod}.html" data-kod="{kod}" '
            f'style="background:rgba({arka});--hk-metin:{metin}" title="{kod} detay sayfası">'
            f'<b>{kod}</b>{fiyat}<span class="hdeg">{yuzde}</span></a>')


def build_index_html(p, rapor_dosyalari, teknik_oneriler=None):
    # Derin analiz ve makro analiz arsivleri KENDI dizinlerinde yasar
    # (2026-10-06 agac yapisi): derin-analiz/<tarih>.html, makro-analiz/<tarih>.html
    gundem_dosyalari = [fn for fn in (rapor_dosyalari or [])
                        if "-derin-analiz" not in fn and "-makro-analiz" not in fn]
    derin_dosyalari = _html_dosyalari("derin-analiz")
    makro_dosyalari = _html_dosyalari("makro-analiz")

    # 17.10 kullanici karari: tum bolumler 4 kart — 3 icerik + 1 HUB karti.
    # "Daha fazla goster" dugmesi ve gizli grid kaldirildi; 4. kart dogrudan
    # hub sayfasina yonlendirir (raporlar.html), simetri bozulmaz.
    arsiv_bolumu = ""
    if gundem_dosyalari:
        kart_liste = [
            f'<a class="rcard" href="raporlar/{fn}"><span class="date">{_tr_tarih(fn[:-5])}</span>'
            f'<span class="sub">Günlük raporu aç &rarr;</span></a>'
            for fn in gundem_dosyalari[:3]
        ]
        kart_liste.append(
            '<a class="rcard" href="raporlar.html"><span class="date">Tüm raporlar</span>'
            '<span class="sub">Arşivdeki tüm günlük raporlar &rarr;</span></a>')
        arsiv_bolumu = f"""
<h2 class="section-title">Rapor Arşivi</h2>
<div class="grid">{"".join(kart_liste)}</div>"""
    else:
        arsiv_bolumu = """
<h2 class="section-title">Rapor Arşivi</h2>
<p style="color:var(--muted)">Henüz rapor yok.</p>"""

    # Hafta sonu gundemi bolumu (en son hafta sonu sayisi; hafta ici de gosterilir)
    haftasonu_bolumu = ""
    try:
        hs_dosyalar = sorted(f for f in os.listdir("haftasonu") if f.endswith(".html"))
    except OSError:
        hs_dosyalar = []
    if hs_dosyalar:
        hs_kartlar = "".join(
            f'<a class="rcard" href="haftasonu/{fn}"><span class="date">{_tr_tarih(fn[:-5])}</span>'
            f'<span class="sub">Hafta sonu gündem değerlendirmesi & yeni hafta ajandası &rarr;</span></a>'
            for fn in sorted(hs_dosyalar[-3:], reverse=True))
        hs_kartlar += ('<a class="rcard" href="haftasonu.html"><span class="date">Tüm hafta sonu gündemi</span>'
                       '<span class="sub">Geçmiş sayıların tamamı &rarr;</span></a>')
        haftasonu_bolumu = f"""
<h2 class="section-title">Hafta Sonu Gündemi</h2>
<div class="grid">{hs_kartlar}</div>"""

    # Hafta sonu borsa okulu bolumu: son 4 ders tarih sirali kartlarla.
    # (Eskiden yalnizca en son ders gorunuyordu; digerleri arsivde kayiplasiyordu.)
    egitim_bolumu = ""
    try:
        eg_dosyalar = sorted(f for f in os.listdir("haftasonu-egitimi") if f.endswith(".html"))
    except OSError:
        eg_dosyalar = []
    if eg_dosyalar:
        eg_kartlar = "".join(
            f'<a class="rcard" href="haftasonu-egitimi/{fn}"><span class="date">{_tr_tarih(fn[:-5])}</span>'
            f'<span class="sub">{_ders_konusu(fn) or "Yapay zeka eğitmenden günün dersi"} &rarr;</span></a>'
            for fn in reversed(eg_dosyalar[-3:])
        )
        eg_kartlar += ('<a class="rcard" href="haftasonu-egitimi.html"><span class="date">Tüm borsa dersleri</span>'
                       '<span class="sub">Borsa Okulu arşivinin tamamı &rarr;</span></a>')
        egitim_bolumu = f"""
<h2 class="section-title">Hafta Sonu Borsa Okulu</h2>
<div class="grid">{eg_kartlar}</div>"""

    # Derin analiz bolumu: guncel sayfa + arsivdeki son 3 analiz
    # (Aciklama tarihe referanslidir: "2 Ekim 2026 gununun derin analizi".)
    # Guncel kart (2026-10-06 kullanici karari): "Guncel" yazar + tarih gosterir
    # ve TikLANDIGINDA o tarihin TAM SAYFASINI acar (raporlar/...); kok
    # derin-analiz.html artik hub oldugu icin buraya baglanmaz.
    derin_bolumu = ""
    if derin_dosyalari:
        son_derin = derin_dosyalari[0]
        son_derin_t = son_derin[:-5]
        derin_eski = "".join(
            f'<a class="rcard" href="derin-analiz/{fn}"><span class="date">{_tr_tarih(fn[:-5])}</span>'
            f'<span class="sub">{_tr_tarih_sade(fn[:-5]) or fn[:-5]} gününün derin analizi &rarr;</span></a>'
            for fn in derin_dosyalari[1:3]
        )
        derin_eski += ('<a class="rcard" href="derin-analiz.html"><span class="date">Tüm derin analizler</span>'
                       '<span class="sub">Arşivdeki analizlerin tamamı &rarr;</span></a>')
        derin_bolumu = f"""
<h2 class="section-title">Derin Analiz</h2>
<div class="grid"><a class="rcard" href="derin-analiz/{son_derin}"><span class="date">Güncel Derin Analiz — {_tr_tarih(son_derin_t)}</span>
<span class="sub">Piyasanın detaylı değerlendirmesi &rarr;</span></a>{derin_eski}</div>"""

    # Makro analiz bolumu: haftalik makro analizi — guncel sayfa + son 3 arsiv.
    # Guncel kart (2026-10-06 kullanici karari): tarihli tam sayfaya gider; kok
    # makro-analiz.html hub oldugundan yalnizca arsiv HIC yoksa hub'a baglanir
    # (o durumda kart "Arsiv olusuyor" notu tasir).
    makro_eski = "".join(
        f'<a class="rcard" href="makro-analiz/{fn}"><span class="date">{_tr_tarih(fn[:-5])}</span>'
        f'<span class="sub">{_tr_tarih_sade(fn[:-5]) or fn[:-5]} makro analizi &rarr;</span></a>'
        for fn in makro_dosyalari[1:3]
    )
    makro_eski += ('<a class="rcard" href="makro-analiz.html"><span class="date">Tüm makro analizler</span>'
                   '<span class="sub">Arşivdeki analizlerin tamamı &rarr;</span></a>')
    if makro_dosyalari:
        son_makro = makro_dosyalari[0]
        son_makro_t = son_makro[:-5]
        makro_bolumu = f"""
<h2 class="section-title">Makro Analiz</h2>
<div class="grid"><a class="rcard" href="makro-analiz/{son_makro}"><span class="date">Güncel Makro Analiz — {_tr_tarih(son_makro_t)}</span>
<span class="sub">Haftalık makro göstergelerin derinlemesine değerlendirmesi &rarr;</span></a>{makro_eski}</div>"""
    else:
        makro_bolumu = f"""
<h2 class="section-title">Makro Analiz</h2>
<div class="grid"><a class="rcard" href="makro-analiz.html"><span class="date">Makro Analiz Arşivi</span>
<span class="sub">Arşiv henüz oluşuyor — tüm makro analizler &rarr;</span></a></div>"""

    teknik_bolumu = ""
    if teknik_oneriler:
        kart = "".join(
            f'<a class="rcard" href="teknik-analiz.html"><span class="date">{s["hisse"]}</span>'
            f'<span class="sub">{s["genel"]} &bull; {_ts(s["son"])} TL &bull; kanal %{_ts0(s["konum"])} &bull; r={_ts(s["r"])}</span></a>'
            for s in teknik_oneriler
        )
        teknik_bolumu = f"""
<h2 class="section-title">Teknik Taramada Öne Çıkanlar</h2>
<div class="grid">{kart}</div>"""

    portfoy_bolumu = ""
    if p and p.get("history"):
        grafik = sparkline_svg(p["history"])
        grafik_html = f'<div class="card" style="margin-bottom:14px">{grafik}</div>' if grafik else ""
        hisse_sayisi = len(p.get("shares", {}))
        gosterilen = min(8, hisse_sayisi)
        portfoy_bolumu = f"""
<h2 class="section-title">Deneme Portföyü</h2>
{_portfoy_istatistikleri(p)}
{grafik_html}
<div class="card" style="padding:8px 24px 16px">
<p style="margin:10px 0 4px; color:var(--muted); font-size:13px">Getirisi en yüksek {gosterilen} hisse:</p>
<div class="tbl-wrap">
<table><tr><th>Hisse</th><th>Adet</th><th>İlk Alım</th><th>Son Fiyat</th><th>Getiri</th></tr>{_portfoy_satirlari(p, limit=8, en_iyi=True)}</table>
</div>
<p style="margin:12px 0 4px"><a href="portfoy.html">Detaylı portföy geçmişi &rarr;</a>
<span style="color:var(--muted); font-size:12.5px">({hisse_sayisi} hissenin tamamı portföy sayfasında)</span></p>
<p style="margin:0 0 6px; color:var(--muted); font-size:12.5px">{PORTFOY_NOTU}</p>
</div>"""

    # 2026-11-08 (kullanıcı kararı): BIST 30 kapsam dizini — 30 hissenin adı
    # ve bağlantısı ana sayfada; md aynasına ve ajan katmanına (llms.txt) taşınır.
    # 2026-11-11 (kullanıcı talebi): düz metin liste yerine tıklanabilir kutular —
    # statik fiyat/günlük % ticker.json'dan (JS'siz okuyucu için), canlıyı
    # kutular.js tarayıcıda yazar; JS çalışmazsa statik değerler kalır.
    _profiller = _sirket_profilleri()

    try:
        with open("ticker.json", encoding="utf-8") as _tf:
            _ticker = {s["h"]: s for s in json.load(_tf).get("hisseler", [])}
    except (OSError, ValueError):
        _ticker = {}
    # isi haritasi gibi degisime gore SIRALI (yuksekten alcaga; verisizler sonda)
    def _d_anahtar(kod):
        s = _ticker.get(kod)
        d = s.get("d") if isinstance(s, dict) and isinstance(s.get("d"), (int, float)) else -999.0
        return (-d, kod)

    kapsam_kutulari = "".join(
        _hkutu_ogesi(_kod, _profiller, _ticker) for _kod in sorted(_profiller, key=_d_anahtar)
    )
    # profil dosyası okunamazsa bölüm boş kalmasın diye tümüyle atlanır
    kapsam_bolumu = f"""
<h2 class="section-title">BIST 30 Hisse Analiz Kapsamı</h2>
<div class="card" style="padding:10px 16px 14px">
<p style="margin:8px 0 0; font-size:13.5px">Sistem, BIST 30 endeksindeki 30 hissenin tamamını her işlem günü tarar; her biri için teknik sinyal, fiyat grafiği, 7 günlük haber akışı ve rapor arşivi değerlendirmesi üretir. Fiyat ve günlük değişim kutularda canlıdır (~15 dk gecikmeli):</p>
<div class="hkutu-izgara">{kapsam_kutulari}</div>
</div>
<script src="/kutular.js?v=3" defer></script>""" if _profiller else ""

    icerik = f"""
<div class="hero">
<h1>BIST 30 Günlük Piyasa Raporları</h1>
<p>Hafta içi her gün, piyasalar açılmadan başlayan yayınlarımız; finans alanına odaklanan yapay zekâ modelleri tarafından profesyonelce yazılan BIST 30 borsa raporları, hisselerin teknik ve temel analizleri ile makroekonomik değerlendirmeler ve sanal portföy takibiyle gün boyunca yayımlanır.</p>
</div>
{arsiv_bolumu}
{derin_bolumu}
{makro_bolumu}
{haftasonu_bolumu}
{egitim_bolumu}
{teknik_bolumu}
{kapsam_bolumu}
{portfoy_bolumu}"""
    return _sayfa(
        "BIST 30 Günlük Borsa Raporu ve Hisse Analizi", icerik, "anasayfa", yol="",
        aciklama="BIST 30 günlük borsa raporu: yapay zekâ destekli teknik tarama, osilatör "
                 "sinyalleri, hisse analizleri ve sanal portföy takibi — her işlem günü güncellenir.",
        grafik=True,
    )


def build_portfolio_html(p):
    son = p["history"][-1]
    ilk_gun = p["history"][0]["date"] if p.get("history") else ""
    grafik = sparkline_svg(p["history"])
    grafik_html = f'<div class="card" style="margin-bottom:22px">{grafik}</div>' if grafik else ""
    gecmis = "".join(
        f"<tr><td>{g['date']}</td><td>{_ts(g['total'])} TL</td>"
        f"<td class='{_renk(g['pct'])}'>{_tyy(g['pct'])}</td>"
        f"<td class='{_renk(g['daily_pct'])}'>{_tyy(g['daily_pct'])}</td></tr>"
        for g in reversed(p["history"])
    )
    icerik = f"""
<div class="hero">
<h1>Deneme Portföyü</h1>
<p>BIST 30 hisselerine eşit dağıtılmış {_ts0(p['initial_capital'])} TL'lik sanal portföy. Alım-satım yapılmaz, sadece takip edilir;
hafta içi her sabah bir önceki işlem gününün kapanış fiyatlarıyla otomatik güncellenir.</p>
</div>
<details class="card" style="margin-bottom:22px">
<summary style="cursor:pointer; font-weight:700">📐 Metodoloji — bu portföy nasıl hesaplanıyor?</summary>
<div style="margin-top:10px; font-size:14px; display:grid; gap:6px">
<p style="margin:0">• {ilk_gun} tarihinde 100.000 TL, BIST 30 hisselerine <strong>eşit dağıtıldı</strong>; adetler fraksiyoneldir, gerçek uygulamada tam lota yuvarlama gerekir.</p>
<p style="margin:0">• Hafta içi her sabah <strong>bir önceki işlem gününün kapanış fiyatlarıyla</strong> güncellenir; tatil günlerinde değer değişmez, hiç alım-satım yapılmaz.</p>
<p style="margin:0">• <strong>Temettüler</strong> ex-tarihinde net olarak (kâr payı stopajı %15 düşülerek) nakde eklenir ve portföy değerine dahildir; nakit yeniden yatırılmaz. <strong>Bedelsiz/bölünmeler</strong> fiyat-çarpanıyla işlenir: adetler sabit kalır, olaydan sonra fiyata olay çarpanı uygulanır, getiri eğrisi olay gününde süreklilik korur. Temettü verisi Temettü Merkezi ile aynı kaynaktan (data/temettu/seriler) okunur.</p>
<p style="margin:0">• Karşılaştırma çizgileri (altın, dolar, mevduat, BIST 100, BIST 30, enflasyon) aynı 100.000 TL tabanına normalize edilir; enflasyon değeri TradingView ekonomik takviminden gelen son TÜİK yıllık okumadır ve grafiğe dönem tarihiyle yansır.</p>
<p style="margin:0">• Toplam getiri, tekil hisse yüzdelerinin ortalaması değil, portföyün toplam değer değişimidir. Sinyal Karnesi sayfasındaki net getiri senaryosu ~%0,10 komisyon+BSMV varsayımı kullanır.</p>
<p style="margin:0; color:var(--muted)">Bu bir sanal deneme portföyüdür; yatırım tavsiyesi değildir. Geçmiş performans gelecekteki sonuçların garantisi değildir.</p>
</div>
</details>
{_portfoy_istatistikleri(p)}
{grafik_html}
<h2 class="section-title">Hisse Performansı (ilk alım vs son fiyat)</h2>
<div class="card" style="padding:8px 24px 16px">
<div class="tbl-wrap">
<table><tr><th>Hisse</th><th>Adet</th><th>İlk Alım</th><th>Son Fiyat</th><th>Getiri</th></tr>{_portfoy_satirlari(p)}</table>
</div>
</div>
<h2 class="section-title">Günlük Geçmiş</h2>
<div class="card" style="padding:8px 24px 16px">
<div class="tbl-wrap">
<table><tr><th>Tarih*</th><th>Toplam Değer</th><th>Toplam %</th><th>Günlük %</th></tr>{gecmis}</table>
</div>
</div>
<p style="margin:10px 0 0; color:var(--muted); font-size:12.5px">{PORTFOY_NOTU}<br>
* Tarih sütunu, portföyün güncellendiği günü gösterir; fiyatlar bir önceki işlem gününün kapanışına aittir.
Hafta sonu ve tatil günlerinde değer değişmez.</p>"""
    return _sayfa(
        "Deneme Portföyü", icerik, "portfoy", yol="portfoy.html",
        aciklama="100.000 TL sermayeyle BIST 30 hisselerine eşit dağıtılmış sanal deneme portföyü: günlük değer takibi, hisse performansı ve altın/dolar/mevduat karşılaştırması.",
        grafik=True,
    )


# ---------- TEKNIK TARAMA (EMA / Wave Trend / Regresyon Kanali) ----------
# kursatsenturk.com Python serisindeki stratejilerin BIST 30 uyarlamasi:
#   - EMA dizilimi sinyalleri: kisa (5-8-13-21), orta (34-55), uzun (89-144)
#   - Wave Trend osilatoru: WT1/WT2 kesisimi, asiri alim/satim (+/-53)
#   - Son 60 gun lineer regresyon kanali + Pearson korelasyonu (trend gucu)
# Tamamen matematikseldir; LLM kullanmaz ve her gun otomatik guncellenir.

# BIST 30 sektor haritasi (isi haritasi icin)
SEKTORLER = {
    "Bankacılık": ["AKBNK", "GARAN", "ISCTR", "VAKBN", "YKBNK"],
    "Holding": ["KCHOL", "SAHOL"],
    "Havacılık & Ulaştırma": ["THYAO", "PGSUS", "TAVHL"],
    "Otomotiv": ["FROTO", "TOASO"],
    "Enerji & Petrokimya": ["TUPRS", "PETKM", "ENKAI", "ASTOR"],
    "Perakende": ["BIMAS", "MGROS"],
    "Metal & Madencilik": ["EREGL", "KRDMD", "TRMET"],
    "Kimya & Gübre": ["SASA", "GUBRF"],
    "Telekom": ["TCELL", "TTKOM"],
    "Gıda & İçecek": ["AEFES"],
    "Cam & Seramik": ["SISE"],
    "Savunma": ["ASELS"],
    "Gayrimenkul": ["EKGYO"],
    "Sanayi (Diğer)": ["TRALT"],
}


def _hisse_sektoru(hisse):
    for sektor, listeler in SEKTORLER.items():
        if hisse in listeler:
            return sektor
    return "Diğer"

def _ema(seri, periyot):
    return seri.ewm(span=periyot, adjust=False).mean()


def _wave_trend(kapanis):
    """Wave Trend osilatoru: ESA=EMA(k,10), CI=(k-ESA)/(0.015*D), WT1=EMA(CI,21), WT2=SMA(WT1,4)."""
    esa = _ema(kapanis, 10)
    d = (kapanis - esa).abs().ewm(span=10, adjust=False).mean()
    ci = (kapanis - esa) / (0.015 * d)
    wt1 = ci.ewm(span=21, adjust=False).mean()
    wt2 = wt1.rolling(4).mean()
    return wt1, wt2


def _teknik_seri_yaz(seriler):
    """Taramanin kullandigi kapanis serilerini /seri/teknik.json'a yazar.

    teknik-analiz.html istemci tarafinda sinyalleri canli fiyatla yeniden
    hesaplarken bu dosyayi kullanir; boylece tarayicidaki hesap sunucudakiyle
    birebir ayni girdiye dayanir. Yazim basarisiz olursa sayfa uretimi durmaz
    (fail-open): istemci canli sinyal guncellemesini atlar, tablo son uretim
    degerleriyle kalir.
    """
    if not seriler:
        return
    yol = os.path.join("seri", "teknik.json")
    try:
        os.makedirs("seri", exist_ok=True)
        # Seri degismediyse dosyayi yeniden yazma: damga her kosuda degistigi
        # icin 30 dakikalik is akisi her turda commit uretiyordu; seri ise
        # gunde bir kez (kapanistan sonra) degisir.
        try:
            with open(yol, encoding="utf-8") as f:
                eski = json.load(f)
        except Exception:
            eski = None
        if (isinstance(eski, dict) and eski.get("seriler") == seriler
                and "guncelleme_iso" in eski):
            return
        simdi = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul"))
        icerik = {"guncelleme": simdi.strftime("%d.%m.%Y %H:%M"),
                  "guncelleme_iso": simdi.isoformat(timespec="minutes"),
                  "seriler": seriler}
        # Gecici dosyaya yazip tasi: yarim dosya yayinlanirsa istemci JSON'u
        # okuyamaz ve sessizce eski degerlerde kalirdi.
        gecici = yol + ".tmp"
        with open(gecici, "w", encoding="utf-8") as f:
            json.dump(icerik, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(gecici, yol)
        logger.info("[Teknik Tarama] /seri/teknik.json yazildi (%d hisse).", len(seriler))
    except Exception:
        logger.warning("[Teknik Tarama] /seri/teknik.json yazilamadi; "
                       "istemci canli sinyal guncellemesi devre disi kalir.")


_SON_TEKNIK = []
_SON_BORSPY = []


FIYAT_DEPO_DIR = os.path.join(DATA_DIR, "fiyat")
FIYAT_DEPO_SINIR = 420


def fiyat_deposu_oku(hisse):
    """data/fiyat/<HISSE>.json icerigini {tarih: kapanis} olarak doner."""
    try:
        with open(os.path.join(FIYAT_DEPO_DIR, hisse + ".json"), encoding="utf-8") as f:
            d = json.load(f)
        return {str(k): float(v) for k, v in d.items()} if isinstance(d, dict) else {}
    except Exception:
        return {}


def fiyat_deposu_yaz(hisse, seri):
    """{tarih: kapanis} ciftlerini depoya birlestirir; en yeni FIYAT_DEPO_SINIR gunu tutar."""
    try:
        d = fiyat_deposu_oku(hisse)
        for t, k in seri.items():
            try:
                d[str(t)] = round(float(k), 4)
            except (TypeError, ValueError):
                continue
        if len(d) > FIYAT_DEPO_SINIR:
            for t in sorted(d)[:-FIYAT_DEPO_SINIR]:
                d.pop(t, None)
        os.makedirs(FIYAT_DEPO_DIR, exist_ok=True)
        with open(os.path.join(FIYAT_DEPO_DIR, hisse + ".json"), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, sort_keys=True)
    except Exception:
        logger.warning("[Fiyat Deposu] %s yazilamadi.", hisse)

def teknik_tarama_yap():
    """BIST 30 icin teknik tarama tablosunu uretir; satir listesi (dict) doner."""
    try:
        from isyatirimhisse import fetch_stock_data
    except Exception as e:
        logger.warning("[Teknik Tarama] isyatirimhisse yok: %s", e)
        return []

    import numpy as np
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    simdi = datetime.now(tz)
    bugun = simdi.strftime("%Y-%m-%d")
    bitis = simdi.strftime("%d-%m-%Y")
    baslangic = (simdi - timedelta(days=300)).strftime("%d-%m-%Y")  # EMA144 + regresyon icin ~200 is gunu

    logger.info("[Teknik Tarama] %d hisse icin 300 gunluk veri cekiliyor...", len(HISSELER))
    print(f"[Teknik Tarama] {len(HISSELER)} hisse icin 300 gunluk veri cekiliyor...", flush=True)
    try:
        df = fetch_stock_data(HISSELER, start_date=baslangic, end_date=bitis)
    except Exception as e:
        logger.warning("[Teknik Tarama] Veri cekilemedi: %s", e)
        return []
    if df is None or df.empty:
        return []

    df.columns = [str(c).upper() for c in df.columns]
    kod_kolonu = next((c for c in ["HGDG_HS_KODU", "STOCK_CODE", "SYMBOL", "HIZ"] if c in df.columns), None)
    kapanis_kolonu = next((c for c in ["HGDG_KAPANIS", "KAPANIS", "CLOSE"] if c in df.columns), None)
    if not kod_kolonu or not kapanis_kolonu:
        return []

    # 30/30 kapsam hedefi: kutuphanenin dahili 10 sn zaman asimina takilan
    # semboller icin ek deneme turlari yapilir; aralarda artan bekleme uygulanir.
    for ek_deneme in range(4):
        mevcut = set(df[kod_kolonu].astype(str).str.upper().unique())
        eksikler = [h for h in HISSELER if h not in mevcut]
        if not eksikler:
            break
        logger.warning("[Teknik Tarama] %d hisse eksik, ek deneme %d: %s",
                       len(eksikler), ek_deneme + 1, ", ".join(eksikler))
        print(f"[Teknik Tarama] {len(eksikler)} hisse icin ek deneme ({ek_deneme + 1}): {', '.join(eksikler)}", flush=True)
        try:
            df2 = fetch_stock_data(eksikler, start_date=baslangic, end_date=bitis)
            if df2 is not None and not df2.empty:
                df2.columns = [str(c).upper() for c in df2.columns]
                df = pd.concat([df, df2], ignore_index=True)
        except Exception as e:
            logger.warning("[Teknik Tarama] Ek deneme basarisiz: %s", e)
        time.sleep(min(4 * (ek_deneme + 1), 15))

    # Son care: hala gelmeyen sembolleri tek tek dene (toptan cagride zaman
    # asimina takilan sembol, tek cagride genelde geri doner).
    mevcut = set(df[kod_kolonu].astype(str).str.upper().unique())
    for h in [x for x in HISSELER if x not in mevcut]:
        try:
            dfh = fetch_stock_data([h], start_date=baslangic, end_date=bitis)
            if dfh is not None and not dfh.empty:
                dfh.columns = [str(c).upper() for c in dfh.columns]
                df = pd.concat([df, dfh], ignore_index=True)
                logger.info("[Teknik Tarama] %s tek tek alindi.", h)
        except Exception as e:
            logger.warning("[Teknik Tarama] %s tek tek de alinamadi: %s", h, str(e)[:80])
        time.sleep(2)

    # Fiyat serisi deposu: ham gunluk kapanislar yerelde tutulur
    # (data/fiyat/<HISSE>.json). Boylece kaynak zaman asimina takilsa bile
    # gostergeler yerelden hesaplanabilir; kaynak yalnizca tazeleme icin gerekir.
    tarih_kolonu = next((c for c in ["HGDG_TARIH", "TARIH", "HGDG_TARIH_T", "DATE"] if c in df.columns), None)
    if tarih_kolonu:
        depo_yazilan = 0
        for hisse in HISSELER:
            alt = df[df[kod_kolonu] == hisse][[tarih_kolonu, kapanis_kolonu]].dropna()
            if alt.empty:
                continue
            kayit = {}
            for _, satir in alt.iterrows():
                kayit[str(satir[tarih_kolonu])[:10]] = satir[kapanis_kolonu]
            fiyat_deposu_yaz(hisse, kayit)
            depo_yazilan += 1
        logger.info("[Fiyat Deposu] %d hisse icin kapanis serisi guncellendi.", depo_yazilan)
    else:
        logger.warning("[Fiyat Deposu] tarih kolonu bulunamadi; seri onbellegi atlandi.")

    # Gun ici canli fiyatlari TradingView'den al: isyatirimhisse gun sonu (EOD)
    # veri servis eder, piyasa acikken fiyatlar akmaz. borsapy (TradingView)
    # ~15 dk gecikmeli canli fiyat verir; kapali piyasada iki kaynak esittir
    # (o zaman ekleme yapilmaz ve tablo kapanis verisine doner).
    canli = {}

    # Birincil kaynak: TradingView scanner'a TEK istek (30 hisse ~0.3 sn).
    # Daha once hisse basina birer borsapy fast_info cagrisi yapiliyordu; CI
    # runner'inda cagri basina ~30 sn yavaslanyip 6-16 dk yeriyordu. Scanner
    # 'close' alani oturum acikken son islem fiyatini, kapaliyken kapanisi
    # verir (borsapy/TradingView ayni kaynagi servis eder).
    try:
        import urllib.request
        tv_govde = {"symbols": {"tickers": ["BIST:" + h for h in HISSELER],
                                "query": {"types": []}},
                    "columns": ["name", "close"]}
        tv_istek = urllib.request.Request(
            "https://scanner.tradingview.com/turkey/scan",
            data=json.dumps(tv_govde).encode(),
            headers={"User-Agent": "Mozilla/5.0",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(tv_istek, timeout=25) as r:
            tv_ham = json.loads(r.read().decode())
        for satir in tv_ham.get("data", []):
            d = satir.get("d") or []
            if len(d) >= 2 and d[0] and d[1] and float(d[1]) > 0:
                canli[str(d[0])] = float(d[1])
    except Exception as e:
        logger.warning("[Teknik Tarama] TradingView toplu canli fiyat cekilemedi: %s", str(e)[:120])

    # Scanner'dan gelmeyen semboller icin yedek: borsapy canli fiyat, paralel.
    eksikler = [h for h in HISSELER if h not in canli]
    if eksikler:
        try:
            import borsapy as bp
            from concurrent.futures import ThreadPoolExecutor

            def _canli_fiyat(hisse):
                try:
                    fi = bp.Ticker(hisse).fast_info
                    deger = fi.get("last_price") if hasattr(fi, "get") else getattr(fi, "last_price", None)
                    if deger and float(deger) > 0:
                        return hisse, float(deger)
                except Exception:
                    pass
                return hisse, None

            with ThreadPoolExecutor(max_workers=8) as fiyat_havuzu:
                for hisse, deger in fiyat_havuzu.map(_canli_fiyat, eksikler):
                    if deger:
                        canli[hisse] = deger
        except ImportError:
            logger.warning("[Teknik Tarama] borsapy yok; gun ici canli fiyat kullanilamayacak.")
    logger.info("[Teknik Tarama] %d hisse icin canli fiyat alindi (TradingView).", len(canli))

    satirlar = []
    atlanan = []
    # Istemci tarafi canli sinyal icin taramanin KULLANDIGI seri yayinlanir.
    # seri/<KOD>.json gunluk kosuda yazilir ve 252 gunluk depodan gelir; tarama
    # ise isyatirimhisse'nin ~205 gunluk penceresini kullanir. EMA geriye donuk
    # hesaplandigi icin iki pencere sinyali kaydiriyordu (2026-11-23 olcumu:
    # 4/30 hisse farkli, 2'sinde genel sinyal degisiyor). Bu dosya taramanin
    # gordugu seriyi birebir tasir; istemci ayni girdiyle ayni sinyali uretir.
    seri_dosyasi = {}
    for sira, hisse in enumerate(HISSELER, 1):
        seri = df[df[kod_kolonu] == hisse][kapanis_kolonu].astype(float).dropna()
        if len(seri) < 145:  # EMA144 anlamlı olsun
            depo = fiyat_deposu_oku(hisse)
            if len(depo) >= 145:
                seri = pd.Series([depo[t] for t in sorted(depo)])
                yerel = True
                logger.warning("[Teknik Tarama] %d/%d %s: kaynaktan veri gelmedi; %d gunluk YEREL seriden hesaplandi.", sira, len(HISSELER), hisse, len(seri))
            else:
                logger.warning("[Teknik Tarama] %d/%d %s: yetersiz gecmis (%d gun), atlandi", sira, len(HISSELER), hisse, len(seri))
                atlanan.append(hisse)
                continue
        else:
            yerel = False
        # Is Yatirim serisinin sonuna canli fiyati ekle (kapanistan farkliyse):
        # boylece EMA/WT/regresyon tum gostergeler gun ici hareketle hesaplanir.
        iy_son = float(seri.iloc[-1])
        tv = canli.get(hisse)
        # Canli fiyat EKLENMEDEN onceki seri yayinlanir; istemci ayni ekleme
        # kuralini (yerel seride ekleme yok, 0.005 esigi) kendisi uygular.
        seri_dosyasi[hisse] = {"f": [round(float(v), 4) for v in seri.tolist()],
                               "y": bool(yerel)}
        if (not yerel) and tv and abs(tv - iy_son) > 0.005:
            seri = pd.concat([seri, pd.Series([tv])], ignore_index=True)
        son = float(seri.iloc[-1])
        emalar = {p: _ema(seri, p) for p in (5, 8, 13, 21, 34, 55, 89, 144)}
        e = {p: float(emalar[p].iloc[-1]) for p in emalar}

        # Kisa vade: 5>8>13>21 dizilimi + fiyatin EMA5 ustunde olmasi
        if son > e[5] > e[8] > e[13] > e[21]:
            kisa = "AL"
        elif son < e[5] < e[8] < e[13] < e[21]:
            kisa = "SAT"
        else:
            kisa = "BEKLE"
        # Orta/uzun vade: EMA cifti yonu + fiyatin hizali EMA'nin tarafinda olmasi
        orta = "AL" if (e[34] > e[55] and son > e[34]) else ("SAT" if (e[34] < e[55] and son < e[34]) else "BEKLE")
        uzun = "AL" if (e[89] > e[144] and son > e[89]) else ("SAT" if (e[89] < e[144] and son < e[89]) else "BEKLE")

        wt1, wt2 = _wave_trend(seri)
        w1, w2 = float(wt1.iloc[-1]), float(wt2.iloc[-1])
        if pd.isna(w1) or pd.isna(w2):
            wt_sinyal = "BEKLE"  # duz/yetersiz seride CI 0/0 olabilir
        elif w1 < -53 and w1 > w2:
            wt_sinyal = "DİPTE AL"
        elif w1 > 53 and w1 < w2:
            wt_sinyal = "TEPEDE SAT"
        elif w1 > w2:
            wt_sinyal = "AL"
        else:
            wt_sinyal = "SAT"

        # Son 60 gun lineer regresyon kanali (±2 std) + Pearson
        son60 = seri.iloc[-60:]
        x = np.arange(len(son60))
        egim, kesim = np.polyfit(x, son60.values, 1)
        orta_cizgi = egim * x + kesim
        std = float((son60.values - orta_cizgi).std())
        ust, alt = orta_cizgi[-1] + 2 * std, orta_cizgi[-1] - 2 * std
        konum = ((son - alt) / (ust - alt) * 100) if ust > alt else 50.0
        r = float(np.corrcoef(x, son60.values)[0, 1]) if son60.std() > 0 else 0.0
        deg60 = (son / float(seri.iloc[-61]) - 1) * 100 if len(seri) >= 61 else 0.0
        gunluk = (son / float(seri.iloc[-2]) - 1) * 100 if len(seri) >= 2 and float(seri.iloc[-2]) > 0 else 0.0

        # Genel degerlendirme: yonlu sinyal sayisi (kisa/orta/uzun/WT)
        puansay = sum(1 for s in (kisa, orta, uzun) if s == "AL") + (1 if wt_sinyal in ("AL", "DİPTE AL") else 0)
        if puansay >= 4:
            genel = "GÜÇLÜ AL"
        elif puansay == 3:
            genel = "AL"
        elif puansay == 2:
            genel = "NÖTR"
        elif puansay == 1:
            genel = "SAT"
        else:
            genel = "GÜÇLÜ SAT"

        # Kara liste (bot.py basindaki KARA_LISTE): AL/GÜÇLÜ AL uretilmez,
        # NÖTR'e cekilir (robot da AL adayi olarak almaz).
        if hisse in KARA_LISTE and genel in ("GÜÇLÜ AL", "AL"):
            genel = "NÖTR"
            puansay = min(puansay, 2)

        satirlar.append({
            "hisse": hisse, "son": round(son, 2), "deg60": round(deg60, 2),
            "gunluk": round(gunluk, 2), "sektor": _hisse_sektoru(hisse),
            "kisa": kisa, "orta": orta, "uzun": uzun,
            "wt": wt_sinyal, "wt1": round(w1, 1),
            "konum": round(konum, 0), "r": round(r, 2),
            "puan": puansay, "genel": genel, "stale": yerel,
        })

    _teknik_seri_yaz(seri_dosyasi)

    # Guclu AL'ler one, iclerinde trend gucu (Pearson) yuksek olanlar basta
    satirlar.sort(key=lambda s: (s["puan"], s["r"]), reverse=True)
    save_daily("teknik", bugun, satirlar)
    global _SON_TEKNIK
    _SON_TEKNIK = satirlar
    if atlanan:
        logger.warning("[Teknik Tarama] EVREN EKSIK: %d/%d hisse uretilemedi: %s",
                       len(atlanan), len(HISSELER), ", ".join(atlanan))
    logger.info("[Teknik Tarama] %d hisse tarandi; guclu AL: %d", len(satirlar),
                sum(1 for s in satirlar if s["genel"] in ("GÜÇLÜ AL", "AL")))
    print(f"[Teknik Tarama] {len(satirlar)} hisse tarandi.", flush=True)
    return satirlar


def _teknik_sinyal_hucre(sinyal, ek=""):
    sinif = "pos" if sinyal in ("AL", "GÜÇLÜ AL", "DİPTE AL") else ("neg" if sinyal in ("SAT", "GÜÇLÜ SAT", "TEPEDE SAT") else "")
    return f"<td class='{(ek + ' ' + sinif).strip()}'>{sinyal}</td>"


def _isi_renk(deg):
    """Günlük degisime gore yesil/kirmizi yogunluk rengi (isi haritasi hücre arka plani)."""
    if deg is None:
        return "#f1f5f9"
    yogunluk = min(abs(deg) / 4.0, 1.0)  # +/-4% tam doygunluk
    if deg >= 0:
        return f"rgba(4,120,87,{0.15 + 0.75 * yogunluk:.2f})"
    return f"rgba(185,28,28,{0.15 + 0.75 * yogunluk:.2f})"


def _sektor_isi_haritasi(satirlar):
    """Sektore ortalanmis gunluk degisim ile renkli blok haritasi uretir."""
    sektorler = {}
    for s in satirlar:
        sektorler.setdefault(s.get("sektor", "Diğer"), []).append(s)
    veriler = []
    for sektor, listeler in sektorler.items():
        ortalama = sum(x["gunluk"] for x in listeler) / len(listeler)
        veriler.append((sektor, ortalama, len(listeler)))
    veriler.sort(key=lambda x: x[1], reverse=True)
    hucre = "".join(
        f"<div class='sektor-kutu' data-sektor-ad=\"{html.escape(ad, quote=True)}\" "
        f"style='background:{_isi_renk(d)}; border-radius:10px; padding:14px 10px; text-align:center; color:#0f172a;'>"
        f"<div style='font-weight:700; font-size:13px;'>{ad}</div>"
        f"<div class='sektor-yuzde' style='font-size:17px; font-weight:800; margin-top:4px;'>{_tyy(d)}</div>"
        f"<div style='font-size:11px; opacity:.75;'>{n} hisse</div></div>"
        for ad, d, n in veriler
    )
    return f"""
<h2 class="section-title">Sektörel Isı Haritası <span style="font-size:12px; color:var(--muted); font-weight:400">(günlük değişim ortalaması)</span></h2>
<div style="display:grid; grid-template-columns:repeat(auto-fill, minmax(130px,1fr)); gap:10px; margin-bottom:8px;">{hucre}</div>"""


def _tv_modal_js():
    """Tablo satirina tiklaninca acilan TradingView mum grafigi modalı (istemci tarafi)."""
    return """
<div id="tv-modal" style="display:none; position:fixed; inset:0; background:rgba(15,23,42,.65); z-index:999; padding:20px;">
  <div style="background:#fff; max-width:1000px; margin:24px auto; border-radius:12px; padding:12px 16px 16px; max-height:92vh; overflow:auto;">
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
      <strong id="tv-baslik" style="font-size:16px;"></strong>
      <a href="javascript:void(0)" onclick="tvKapat()" style="color:#64748b; text-decoration:none; font-size:20px; line-height:1;">&times;</a>
    </div>
    <div id="tv-chart" style="height:520px;"></div>
    <div style="color:#64748b; font-size:12px; margin-top:6px;">Grafik: TradingView (giriş yok, ~15 dk gecikmeli veri). Bilgilendirme amaçlıdır, yatırım tavsiyesi değildir.</div>
  </div>
</div>
<script>
function tvAc(hisse) {
  var modal = document.getElementById('tv-modal');
  var govde = document.getElementById('tv-chart');
  document.getElementById('tv-baslik').textContent = hisse + ' — Mum Grafiği (TradingView)';
  govde.innerHTML = '';
  var kutu = document.createElement('div');
  kutu.className = 'tradingview-widget-container';
  kutu.style.height = '100%';
  var ic = document.createElement('div');
  ic.className = 'tradingview-widget-container__widget';
  ic.style.height = '100%';
  kutu.appendChild(ic);
  var s = document.createElement('script');
  s.src = 'https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js';
  s.async = true;
  s.innerHTML = JSON.stringify({
    symbol: 'BIST:' + hisse, interval: 'D', theme: 'light', style: '1',
    locale: 'tr', autosize: true, hide_side_toolbar: false, allow_symbol_change: false,
    calendar: false, support_host: 'https://www.tradingview.com'
  });
  kutu.appendChild(s);
  govde.appendChild(kutu);
  modal.style.display = 'block';
}
function tvKapat() {
  document.getElementById('tv-modal').style.display = 'none';
  document.getElementById('tv-chart').innerHTML = '';
}
document.addEventListener('keydown', function(e) { if (e.key === 'Escape') tvKapat(); });
</script>"""


def _teknik_canli_js():
    """Isı haritalarını, tablo fiyatlarını ve AL/SAT sinyallerini canlı tutar.

    Kayan şeritteki desenin aynısı: /api/fiyatlar 5 dakikada bir çekilir.
    Sinyaller tarayıcıda yeniden hesaplanır — EMA(5..144), Wave Trend ve
    60 günlük regresyon/Pearson, bot.py'deki formüllerin birebir kopyası.
    Girdi, taramanın KENDİ kullandığı seridir (/seri/teknik.json); böylece
    tarayıcıdaki sonuç sunucudakiyle aynı olur. Canlı fiyat, sunucudaki
    kuralla aynı şekilde serinin sonuna eklenir (yerel seride eklenmez,
    0.005 eşiği). Veri gelmezse tablo son üretim değerleriyle kalır.
    """
    return """
<script>
(function() {
  var PERIYOT = 5 * 60 * 1000;
  var sonZaman = 0;
  var seriler = null;    // /seri/teknik.json
  var sonFiyat = null;   // son /api/fiyatlar yaniti
  var seriHata = false;  // seri yuklenemedi -> durum satirinda kalici uyari
  var seriBayat = 0;     // seri kac gun eski (0 = taze)
  var seriDeneme = 0;    // artan bekleme icin deneme sayaci

  /* ---- gostergeler: bot.py'deki _ema / _wave_trend / regresyon ile birebir ---- */
  function ema(degerler, periyot) {
    var a = 2 / (periyot + 1), out = [], e = NaN, basladi = false;
    for (var i = 0; i < degerler.length; i++) {
      var v = degerler[i];
      if (!isFinite(v)) { out.push(e); continue; }
      if (!basladi) { e = v; basladi = true; }
      else { e = a * v + (1 - a) * e; }
      out.push(e);
    }
    return out;
  }
  function sma(degerler, pencere) {
    var out = [];
    for (var i = 0; i < degerler.length; i++) {
      if (i < pencere - 1) { out.push(NaN); continue; }
      var t = 0;
      for (var j = i - pencere + 1; j <= i; j++) t += degerler[j];
      out.push(t / pencere);
    }
    return out;
  }
  function sinyalHesapla(kapanis) {
    var n = kapanis.length, i;
    if (n < 145) return null;
    var son = kapanis[n - 1], e = {};
    [5, 8, 13, 21, 34, 55, 89, 144].forEach(function(p) {
      var s = ema(kapanis, p);
      e[p] = s[s.length - 1];
    });
    var kisa = (son > e[5] && e[5] > e[8] && e[8] > e[13] && e[13] > e[21]) ? 'AL'
             : (son < e[5] && e[5] < e[8] && e[8] < e[13] && e[13] < e[21]) ? 'SAT' : 'BEKLE';
    var orta = (e[34] > e[55] && son > e[34]) ? 'AL' : ((e[34] < e[55] && son < e[34]) ? 'SAT' : 'BEKLE');
    var uzun = (e[89] > e[144] && son > e[89]) ? 'AL' : ((e[89] < e[144] && son < e[89]) ? 'SAT' : 'BEKLE');

    var esa = ema(kapanis, 10);
    var sapma = kapanis.map(function(v, k) { return Math.abs(v - esa[k]); });
    var d = ema(sapma, 10);
    var ci = kapanis.map(function(v, k) { return (v - esa[k]) / (0.015 * d[k]); });
    var wt1 = ema(ci, 21), wt2 = sma(wt1, 4);
    var w1 = wt1[wt1.length - 1], w2 = wt2[wt2.length - 1], wt;
    if (!isFinite(w1) || !isFinite(w2)) wt = 'BEKLE';
    else if (w1 < -53 && w1 > w2) wt = 'DİPTE AL';
    else if (w1 > 53 && w1 < w2) wt = 'TEPEDE SAT';
    else if (w1 > w2) wt = 'AL';
    else wt = 'SAT';

    var son60 = kapanis.slice(-60), m = son60.length;
    var sx = 0, sy = 0, sxy = 0, sxx = 0;
    for (i = 0; i < m; i++) { sx += i; sy += son60[i]; sxy += i * son60[i]; sxx += i * i; }
    var bolum = m * sxx - sx * sx;
    var egim = bolum !== 0 ? (m * sxy - sx * sy) / bolum : 0;
    var kesim = (sy - egim * sx) / m;
    var kareler = 0;
    for (i = 0; i < m; i++) { var f = son60[i] - (egim * i + kesim); kareler += f * f; }
    var std = Math.sqrt(kareler / m);
    var ortaSon = egim * (m - 1) + kesim;
    var ust = ortaSon + 2 * std, alt = ortaSon - 2 * std;
    var konum = (ust > alt) ? ((son - alt) / (ust - alt) * 100) : 50;
    var mx = (m - 1) / 2, my = sy / m, num = 0, dx = 0, dy = 0;
    for (i = 0; i < m; i++) { var a1 = i - mx, b1 = son60[i] - my; num += a1 * b1; dx += a1 * a1; dy += b1 * b1; }
    var r = (dx > 0 && dy > 0) ? num / Math.sqrt(dx * dy) : 0;

    var deg60 = n >= 61 ? (son / kapanis[n - 61] - 1) * 100 : 0;
    var gunluk = (n >= 2 && kapanis[n - 2] > 0) ? (son / kapanis[n - 2] - 1) * 100 : 0;
    var puan = (kisa === 'AL' ? 1 : 0) + (orta === 'AL' ? 1 : 0) + (uzun === 'AL' ? 1 : 0)
             + ((wt === 'AL' || wt === 'DİPTE AL') ? 1 : 0);
    var genel = puan >= 4 ? 'GÜÇLÜ AL' : puan === 3 ? 'AL' : puan === 2 ? 'NÖTR'
              : puan === 1 ? 'SAT' : 'GÜÇLÜ SAT';
    return {son: son, gunluk: gunluk, deg60: deg60, kisa: kisa, orta: orta, uzun: uzun,
            wt: wt, konum: konum, r: r, genel: genel};
  }

  /* ---- bicimlendirme: _ts / _ty / _ts0 ile ayni ---- */
  function sayi(x, hane) {
    return x.toLocaleString('tr-TR', {minimumFractionDigits: hane, maximumFractionDigits: hane});
  }
  function yuzde(d) { return (d >= 0 ? '+' : '') + d.toFixed(2).replace('.', ',') + '%'; }
  function yuzde1(d) { return (d >= 0 ? '+' : '') + d.toFixed(1).replace('.', ',') + '%'; }
  function fiyat(f) { return sayi(f, 2) + ' TL'; }
  function renkSinifi(d) { return d >= 0 ? 'pos' : 'neg'; }
  function sinyalSinifi(s) {
    return (s === 'AL' || s === 'GÜÇLÜ AL' || s === 'DİPTE AL') ? 'pos'
         : (s === 'SAT' || s === 'GÜÇLÜ SAT' || s === 'TEPEDE SAT') ? 'neg' : '';
  }

  /* ---- isi haritasi + sektor ---- */
  function hucreRengi(d) {
    var a = Math.min(0.15 + Math.abs(d) / 3.0 * 0.80, 0.92);
    return 'rgba(' + (d >= 0 ? '4,120,87' : '185,28,28') + ',' + a.toFixed(2) + ')';
  }
  function sektorRengi(d) {
    var y = Math.min(Math.abs(d) / 4.0, 1.0);
    return 'rgba(' + (d >= 0 ? '4,120,87' : '185,28,28') + ',' + (0.15 + 0.75 * y).toFixed(2) + ')';
  }
  function yaz(el, metin) { if (el) el.textContent = metin; }
  function sinifliYaz(tr, sec, metin, sinif) {
    var el = tr.querySelector(sec);
    if (!el) return;
    el.textContent = metin;
    el.className = sec.slice(1) + (sinif ? ' ' + sinif : '');
  }

  function tabloGuncelle(veri) {
    if (!seriler || !seriler.seriler) return;
    var harita = {};
    (veri.hisseler || []).forEach(function(h) { harita[h.h] = h; });
    Array.prototype.forEach.call(document.querySelectorAll('tr[data-kod]'), function(tr) {
      var kod = tr.getAttribute('data-kod');
      var kayit = seriler.seriler[kod];
      if (!kayit || !kayit.f || kayit.f.length < 145) return;
      var kapanis = kayit.f.slice();
      var h = harita[kod];
      var tv = h ? Number(h.f) : null;
      if (!kayit.y && tv && isFinite(tv) && Math.abs(tv - kapanis[kapanis.length - 1]) > 0.005) {
        kapanis.push(tv);
      }
      var s = sinyalHesapla(kapanis);
      if (!s) return;
      yaz(tr.querySelector('.canli-son'), fiyat(s.son));
      sinifliYaz(tr, '.canli-gun', yuzde(s.gunluk), renkSinifi(s.gunluk));
      sinifliYaz(tr, '.canli-deg60', yuzde1(s.deg60), renkSinifi(s.deg60));
      sinifliYaz(tr, '.canli-kisa', s.kisa, sinyalSinifi(s.kisa));
      sinifliYaz(tr, '.canli-orta', s.orta, sinyalSinifi(s.orta));
      sinifliYaz(tr, '.canli-uzun', s.uzun, sinyalSinifi(s.uzun));
      sinifliYaz(tr, '.canli-wt', s.wt, sinyalSinifi(s.wt));
      yaz(tr.querySelector('.canli-konum'), sayi(s.konum, 0) + '%');
      yaz(tr.querySelector('.canli-r'), sayi(s.r, 2));
      sinifliYaz(tr, '.canli-genel', s.genel, sinyalSinifi(s.genel));
    });
  }

  function ciz(veri) {
    sonFiyat = veri;
    var harita = {};
    (veri.hisseler || []).forEach(function(h) { harita[h.h] = h; });
    var toplam = {}, adet = {};
    Array.prototype.forEach.call(document.querySelectorAll('.isi-hucre[data-sektor]'), function(a) {
      var b = a.querySelector('b');
      var h = b ? harita[b.textContent.trim()] : null;
      if (!h) return;
      var d = Number(h.d);
      if (!isFinite(d)) return;
      a.style.background = hucreRengi(d);
      var span = a.querySelector('span');
      if (span) span.textContent = yuzde(d);
      var s = a.getAttribute('data-sektor');
      if (s) { toplam[s] = (toplam[s] || 0) + d; adet[s] = (adet[s] || 0) + 1; }
    });
    Array.prototype.forEach.call(document.querySelectorAll('.sektor-kutu[data-sektor-ad]'), function(k) {
      var ad = k.getAttribute('data-sektor-ad');
      if (!adet[ad]) return;
      var ort = toplam[ad] / adet[ad];
      k.style.background = sektorRengi(ort);
      var y = k.querySelector('.sektor-yuzde');
      if (y) y.textContent = (ort >= 0 ? '+' : '') + ort.toFixed(2) + '%';
    });
    tabloGuncelle(veri);
    var durum = document.getElementById('teknik-canli-durum');
    if (durum) {
      var ek = (seriler && seriler.guncelleme) ? ' · sinyal serisi: ' + seriler.guncelleme : '';
      durum.textContent = 'Canlı fiyat: ' + (veri.guncelleme || '--:--') + ' · '
        + (veri.etiket || 'TradingView') + ek + ' · 5 dakikada bir otomatik yenilenir.'
        + (seriHata ? ' · Sinyal serisi yüklenemedi; sinyaller son üretim değerleriyle.' : '')
        + (seriBayat ? ' · Sinyal serisi ' + seriBayat + ' günden eski; ihtiyatla okunmalı.' : '');
    }
  }

  function yukle(adres) {
    fetch(adres, { cache: 'no-store' })
      .then(function(r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function(v) { sonZaman = Date.now(); ciz(v); })
      .catch(function() {
        if (adres.indexOf('/api/') !== -1) { yukle('/ticker.json?t=' + Date.now()); return; }
        var d = document.getElementById('teknik-canli-durum');
        if (d) d.textContent = 'Canlı fiyat şu anda alınamıyor; son üretim değerleri gösteriliyor.';
      });
  }

  function seriYukle() {
    fetch('/seri/teknik.json?t=' + Date.now(), { cache: 'no-store' })
      .then(function(r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function(v) {
        if (!v || !v.seriler) throw new Error('bos veri');
        seriler = v;
        seriHata = false;
        seriDeneme = 0;
        var t = v.guncelleme_iso ? Date.parse(v.guncelleme_iso) : NaN;
        seriBayat = isFinite(t) ? Math.floor((Date.now() - t) / 86400000) : 0;
        if (seriBayat < 10) seriBayat = 0;
        if (sonFiyat) ciz(sonFiyat);
      })
      .catch(function() {
        seriHata = true;
        seriDeneme++;
        setTimeout(seriYukle, Math.min(30000 * Math.pow(2, seriDeneme - 1), 600000));
        if (sonFiyat) { ciz(sonFiyat); return; }
        var d = document.getElementById('teknik-canli-durum');
        if (d) d.textContent = 'Canlı sinyal serisi yüklenemedi; tablo son üretim değerleriyle gösteriliyor.';
      });
  }

  seriYukle();
  yukle('/api/fiyatlar?t=' + Date.now());
  setInterval(function() { yukle('/api/fiyatlar?t=' + Date.now()); }, PERIYOT);
  document.addEventListener('visibilitychange', function() {
    if (!document.hidden && Date.now() - sonZaman >= PERIYOT) yukle('/api/fiyatlar?t=' + Date.now());
  });
})();
</script>"""

def build_teknik_html(satirlar, date_str):
    # Günlük ısı haritası: değişime göre renk derinliği (yeşil yükselen, kırmızı düşen)
    def _isi_renk(deg):
        # DIKKAT: CSS rgba() ondalik ayirici olarak NOKTA ister. _ts() Turkce
        # bicim (virgul) urettigi icin burada KULLANILMAZ; aksi halde
        # 'rgba(4,120,87,0,77)' gecersiz olur ve hucreler renksiz kalir.
        a = min(0.15 + abs(deg) / 3.0 * 0.80, 0.92)
        return ("4,120,87" if deg >= 0 else "185,28,28") + f",{a:.2f}"

    sirali = sorted(satirlar, key=lambda x: x.get("gunluk", 0), reverse=True)
    # 2026-11-05 (kullanıcı): ısı haritası kutucukları tıklanabilir olmalı —
    # sayfanın kendi metni "Hisse adına tıklayın: detay sayfası" diyor ama
    # kutucuklar düz <div> idi. Kutucuğun kendisi anchor'a çevrildi; tablo
    # satırlarındaki gibi göreli 'hisse/<KOD>.html' adresine gider.
    isi = "".join(
        f"<a class='isi-hucre' href='hisse/{s['hisse']}.html' "
        f"data-sektor=\"{html.escape(s.get('sektor', 'Diğer'), quote=True)}\" "
        f"style=\"background:rgba({_isi_renk(s.get('gunluk', 0))}); text-decoration:none; cursor:pointer\" "
        f"title=\"{s['hisse']} detay sayfası\">"
        f"<b>{s['hisse']}</b><span>{_tyy(s.get('gunluk', 0))}</span></a>"
        for s in sirali
    )
    isi_bolumu = f"""
<h2 class="section-title">Günlük Isı Haritası</h2>
<div class="isi-harita">{isi}</div>
<p style="color:var(--muted); font-size:12px; margin:8px 0 0">Renk koyuluğu değişim büyüklüğünü gösterir — yeşil yükselenler, kırmızı düşenler. Isı haritası görsel bir özettir; sayısal değerlerin tamamı aşağıdaki tabloda satır satır yer alır. Hisse adına tıklayın: detay sayfası (fiyat grafiği, teknik durum, haberler).</p>
<p id="teknik-canli-durum" style="color:var(--muted); font-size:12px; margin:4px 0 0"></p>"""

    satir_html = "".join(
        f"<tr style='cursor:pointer' data-kod=\"{s['hisse']}\" onclick=\"tvAc('{s['hisse']}')\"><td>{_hisse_linki(s['hisse'], stil='color:inherit; text-decoration:none; font-weight:700')}</td>"
        f"<td class='canli-son'>{_ts(s['son'])} TL</td>"
        f"<td class='canli-gun {_renk(s['gunluk'])}'>{_tyy(s['gunluk'])}</td>"
        f"<td class='canli-deg60 {_renk(s['deg60'])}'>{_tyy1(s['deg60'])}</td>"
        f"{_teknik_sinyal_hucre(s['kisa'], 'canli-kisa')}{_teknik_sinyal_hucre(s['orta'], 'canli-orta')}{_teknik_sinyal_hucre(s['uzun'], 'canli-uzun')}"
        f"{_teknik_sinyal_hucre(s['wt'], 'canli-wt')}"
        f"<td class='canli-konum'>{_ts0(s['konum'])}%</td><td class='canli-r'>{_ts(s['r'])}</td>"
        f"{_teknik_sinyal_hucre(s['genel'], 'canli-genel')}</tr>"
        for s in satirlar
    )
    guclu = sum(1 for s in satirlar if s["genel"] == "GÜÇLÜ AL")
    simdi = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M")
    icerik = f"""
<div class="hero">
<h1>Teknik Tarama</h1>
<p>BIST 30 hisseleri için otomatik teknik tarama: EMA dizilim sinyalleri (kısa 5-8-13-21, orta 34-55, uzun 89-144),
Wave Trend osilatörü ve 60 günlük regresyon kanalı konumu. Kanal konumu %0=alt bant, %100=üst bant demektir;
%100'ün üzeri fiyatın bandın üstüne çıktığını (aşırı), 0'ın altı bandın altına düştüğünü gösterir.
Pearson (r) son 60 gündeki trendin yönünü/gücünü gösterir (negatif r, fiyatın aşağı yönlü trendini ifade eder;
sinyal yalnızca yön göstergelerine dayanır). <strong>Son güncelleme: {simdi} (İstanbul)</strong> — piyasa
saatlerinde 30 dakikada bir TradingView canlı fiyatlarıyla (~15 dk gecikmeli); piyasa kapalıyken son işlem
gününün kapanış verisiyle güncellenir. Bu sayfa EMA/Wave Trend/regresyon kanalı yöntemine dayanır;
"Borsapy Sinyal" sayfası TradingView osilatör oylarını kullandığı için aynı hissede farklı sinyal
gösterebilir. <strong>Mum grafiği için tablodaki bir hisseye tıklayın.</strong> Tüm sinyaller otomatik taramadan üretilir; yatırım tavsiyesi değildir.</p>
<button type="button" class="ses-btn" onclick="sesliOkuToggle(this,'teknik-ses-metin')" aria-label="Teknik tarama özetini sesli oku">🔊 Sesli Özeti Dinle</button>
<div id="teknik-ses-metin" hidden>{_teknik_ses_metni(satirlar)}</div>
</div>
{_sektor_isi_haritasi(satirlar)}
{isi_bolumu}
<div class="card" style="padding:8px 24px 16px">
<h2 class="section-title" style="font-size:17px; margin:14px 0 8px">BIST 30 teknik tarama tablosu</h2>
<p style="margin:0 0 10px; color:var(--muted); font-size:13.5px">Her satırda: hisse kodu, son fiyat, gün içi ve 60 günlük
değişim, kısa/orta/uzun vade EMA dizilimi, Wave Trend, regresyon kanalı konumu (%), Pearson (r) ve genel sinyal.</p>
<div class="tbl-wrap">
<table>
<caption style="caption-side:top; text-align:left; font-weight:600; padding:4px 0 8px">BIST 30 EMA / Wave Trend / regresyon kanalı tarama sonuçları</caption>
<tr><th>Hisse</th><th>Son</th><th>Gün</th><th>60G %</th><th>Kısa Vade</th><th>Orta Vade</th><th>Uzun Vade</th><th>Wave Trend</th><th>Kanal</th><th>Pearson</th><th>Genel</th></tr>
{satir_html}
</table>
</div>
<p style="margin:12px 0 4px; color:var(--muted); font-size:13px">Bugün {len(satirlar)} hisse tarandı; {guclu} hisse GÜÇLÜ AL sinyalinde. Bilgilendirme amaçlıdır, yatırım tavsiyesi değildir.</p>
<p style="margin:0 0 6px"><a href="sinyal-karnesi.html">📊 <strong>Sinyal Karnesi</strong> — geçmiş AL sinyalleri 5 işlem günü sonra ne yapmış? &rarr;</a></p>
</div>
{_tv_modal_js()}
{_teknik_canli_js()}
{_sesli_okuma_js()}"""
    return _sayfa(
        f"Teknik Tarama - {date_str}", icerik, "teknik", yol="teknik-analiz.html",
        aciklama="BIST 30 teknik tarama tablosu: EMA dizilim sinyalleri, Wave Trend osilatörü, regresyon kanalı konumu ve Pearson korelasyonu. Piyasa saatlerinde 30 dakikada bir güncellenir.",
    )


# ---------- BORSAPY SINYALLERI (TradingView teknik analizi) ----------
def borsapy_analiz_yap():
    """borsapy kutuphanesi uzerinden TradingView'un hisse basina teknik
    analiz ozetini (oneri + osilator degerleri) BIST 30 icin toplar.

    Donus: satir listesi; her satir {hisse, oneri, al/sat/notr sayilari,
    rsi, macd, stoch, cci, adx}. Kismi sonuc dondurulebilir (tek hisse
    hatasi tum taramayi bozmaz)."""
    try:
        import borsapy as bp
    except Exception as e:
        logger.warning("[Borsapy] kutuphane kurulu degil: %s", e)
        return []

    ceviri = {"STRONG_BUY": "GÜÇLÜ AL", "BUY": "AL", "NEUTRAL": "NÖTR",
              "SELL": "SAT", "STRONG_SELL": "GÜÇLÜ SAT"}
    satirlar = []
    for i, hisse in enumerate(HISSELER, 1):
        try:
            s = bp.Ticker(hisse).ta_signals()
            ozet = s.get("summary") or {}
            degerler = (s.get("oscillators") or {}).get("values") or {}
            rec = ozet.get("recommendation", "NEUTRAL")

            def _say(anahtar):
                v = degerler.get(anahtar)
                return round(float(v), 2) if isinstance(v, (int, float)) else None

            satirlar.append({
                "hisse": hisse,
                "oneri": ceviri.get(rec, rec),
                "al": int(ozet.get("buy") or 0),
                "sat": int(ozet.get("sell") or 0),
                "notr": int(ozet.get("neutral") or 0),
                "rsi": _say("RSI"),
                "macd": _say("MACD.macd"),
                "stoch": _say("Stoch.K"),
                "cci": _say("CCI20"),
                "adx": _say("ADX"),
            })
            logger.info("[Borsapy] %d/%d %s: %s", i, len(HISSELER), hisse, satirlar[-1]["oneri"])
        except Exception as e:
            logger.info("[Borsapy] %s alinamadi: %s", hisse, str(e)[:100])
        time.sleep(0.3)  # TradingView rate limit'e karsi

    siralama = {"GÜÇLÜ AL": 0, "AL": 1, "NÖTR": 2, "SAT": 3, "GÜÇLÜ SAT": 4}
    satirlar.sort(key=lambda s: (siralama.get(s["oneri"], 9), -(s["rsi"] or 0)))
    logger.info("[Borsapy] %d hisse tarandi", len(satirlar))
    global _SON_BORSPY
    _SON_BORSPY = satirlar
    return satirlar


def build_borsapy_html(satirlar, date_str):
    import random
    import json as _json

    hucreler = "".join(
        f"<tr style='cursor:pointer' onclick=\"tvAc('{s['hisse']}')\"><td><strong>{s['hisse']}</strong></td>"
        f"{_teknik_sinyal_hucre(s['oneri'])}"
        f"<td><span class='pos'>{s['al']}</span> / <span class='neg'>{s['sat']}</span> / {s['notr']}</td>"
        f"<td>{s['rsi'] if s['rsi'] is not None else '-'}</td>"
        f"<td>{s['macd'] if s['macd'] is not None else '-'}</td>"
        f"<td>{s['stoch'] if s['stoch'] is not None else '-'}</td>"
        f"<td>{s['cci'] if s['cci'] is not None else '-'}</td>"
        f"<td>{s['adx'] if s['adx'] is not None else '-'}</td></tr>"
        for s in satirlar
    )

    # RSI grafigi: >70 asiri alim (kirmizi), <30 asiri satim (yesil)
    rsi_veri = [s for s in satirlar if isinstance(s.get("rsi"), (int, float))]
    grafik = ""
    if rsi_veri:
        veri = {
            "labels": [s["hisse"] for s in rsi_veri],
            "degerler": [s["rsi"] for s in rsi_veri],
        }
        veri_json = _json.dumps(veri, ensure_ascii=False)
        grafik_id = f"borsapy-rsi-{random.randint(100000, 999999)}"
        grafik = f"""
<div class="card" style="margin-bottom:20px">
<h2 class="section-title" style="font-size:17px; margin:4px 0 10px">RSI (14) — Aşırı Alım/Satım Haritası</h2>
<div style="position:relative; height:{max(340, 18 * len(rsi_veri))}px">
<canvas id="{grafik_id}"></canvas>
</div>
</div>
<script>
document.addEventListener('DOMContentLoaded', function() {{
(function() {{
    var veri = {veri_json};
    var renkler = veri.degerler.map(function(v) {{
        if (v >= 70) return '#b91c1c';
        if (v <= 30) return '#047857';
        return '#94a3b8';
    }});
    var esikVeDegerler = {{
        id: 'esikVeDegerler',
        afterDatasetsDraw: function(chart) {{
            var ctx = chart.ctx, alan = chart.chartArea, xScale = chart.scales.x;
            [70, 30].forEach(function(esik) {{
                var px = xScale.getPixelForValue(esik);
                ctx.save();
                ctx.strokeStyle = esik === 70 ? 'rgba(185,28,28,.5)' : 'rgba(4,120,87,.5)';
                ctx.setLineDash([6, 4]); ctx.lineWidth = 1.5;
                ctx.beginPath(); ctx.moveTo(px, alan.top); ctx.lineTo(px, alan.bottom); ctx.stroke();
                ctx.fillStyle = esik === 70 ? '#b91c1c' : '#047857';
                ctx.font = '600 11px sans-serif';
                var etiket = 'RSI ' + esik + (esik === 70 ? ' (aşırı alım)' : ' (aşırı satım)');
                ctx.fillText(etiket, Math.min(px + 5, alan.right - 110), alan.top + 12);
                ctx.restore();
            }});
            chart.getDatasetMeta(0).data.forEach(function(bar, i) {{
                var v = veri.degerler[i];
                ctx.save();
                ctx.fillStyle = '#334155';
                ctx.font = '10.5px sans-serif';
                ctx.fillText(String(v), Math.min(bar.x + 6, alan.right - 22), bar.y + 3.5);
                ctx.restore();
            }});
        }}
    }};
    new Chart(document.getElementById('{grafik_id}'), {{
        type: 'bar',
        data: {{ labels: veri.labels, datasets: [{{ label: 'RSI (14)', data: veri.degerler, backgroundColor: renkler }}] }},
        options: {{
            indexAxis: 'y',
            maintainAspectRatio: false,
            plugins: {{ legend: {{ display: false }}, tooltip: {{ callbacks: {{ label: function(c) {{ return 'RSI: ' + c.parsed.x; }} }} }} }},
            scales: {{
                x: {{ min: 0, max: 100,
                     grid: {{ color: '#e2e8f0' }},
                     ticks: {{ stepSize: 10 }} }},
                y: {{ ticks: {{ font: {{ size: 11 }} }} }}
            }}
        }},
        plugins: [esikVeDegerler]
    }});
}})();
}});
</script>"""

    guclu = sum(1 for s in satirlar if s["oneri"] == "GÜÇLÜ AL")
    icerik = f"""
<div class="hero">
<h1>Borsapy Sinyalleri</h1>
<p>TradingView teknik analiz göstergelerinin BIST 30 özeti (borsapy kütüphanesiyle çekilir):
toplam osilatör + hareketli ortalama oylarına göre genel öneri, RSI, MACD, Stokastik %K, CCI ve ADX.
Piyasa saatlerinde teknik taramayla birlikte 30 dakikada bir güncellenir.
<strong>Mum grafiği için tablodaki bir hisseye tıklayın.</strong> Sinyaller otomatik taramadan üretilir; yatırım tavsiyesi değildir.</p>
<p style="color:var(--muted); font-size:13px; margin-top:8px">Not: Bu sayfadaki oylar TradingView'in osilatör + hareketli ortalama özetidir;
"Teknik Tarama" sayfasındaki EMA/Wave Trend/regresyon kanalı yönteminden bağımsızdır — bu yüzden aynı
hisse için iki sayfa farklı sinyal gösterebilir. RSI ≥70 "aşırı alım" bölgesidir; o bölgedeki GÜÇLÜ AL
etiketleri momentum oylarının çoğunluğunu yansıtır, aşırı alım riskini ortadan kaldırmaz.</p>
<button type="button" class="ses-btn" onclick="sesliOkuToggle(this,'borsapy-ses-metin')" aria-label="Sinyal özetini sesli oku">🔊 Sesli Özeti Dinle</button>
<div id="borsapy-ses-metin" hidden>{_borsapy_ses_metni(satirlar)}</div>
</div>
{grafik}
<div class="card" style="padding:8px 24px 16px">
<h2 class="section-title" style="font-size:17px; margin:14px 0 8px">BIST 30 sinyal tablosu</h2>
<p style="margin:0 0 10px; color:var(--muted); font-size:13.5px">Her satırda: hisse kodu, genel Öneri (AL/SAT/NÖTR),
Al/Sat/Nötr oy dökümü, RSI (14), MACD, Stoch %K, CCI20 ve ADX değerleri.</p>
<div class="tbl-wrap">
<table>
<caption style="caption-side:top; text-align:left; font-weight:600; padding:4px 0 8px">TradingView göstergelerine göre BIST 30 teknik sinyal özeti</caption>
<tr><th>Hisse</th><th>Öneri</th><th>Al/Sat/Nötr</th><th>RSI</th><th>MACD</th><th>Stoch %K</th><th>CCI20</th><th>ADX</th></tr>
{hucreler}
</table>
</div>
<p style="margin:12px 0 4px; color:var(--muted); font-size:13px">{len(satirlar)} hisse sorgulandı; {guclu} hisse GÜÇLÜ AL. RSI &ge;70 aşırı alım, &le;30 aşırı satım bölgesidir. ADX &gt;25 güçlü trend gösterir. Bilgilendirme amaçlıdır, yatırım tavsiyesi değildir.</p>
</div>
{_tv_modal_js()}
{_sesli_okuma_js()}"""
    return _sayfa(
        f"Borsapy Sinyalleri - {date_str}", icerik, "borsapy", yol="borsapy-analiz.html",
        aciklama="TradingView göstergelerinden BIST 30 osilatör özeti: AL/SAT/NÖTR oyları, RSI, MACD, Stokastik %K, CCI ve ADX değerleri. 30 dakikada bir güncellenir.",
        grafik=True,
    )


# ---------- YENI BOLUM GENERATORLERI ----------
# Hisse detay sayfalari, sinyal karnesi (backtest), haber arsivi, sozluk,
# ekonomik takvim rehberi ve radyo podcast RSS'i uretir. Hepsi mevcut
# data/ dosyalarindan calisir; LLM cagrisi gerektirmez.


def style_css_yaz():
    """BASE_CSS'i tek dosyaya yazar; her sayfa <style> gömmeden link verir
    (sayfalar kuculur, tarayici CSS'i cache'ler)."""
    with open("style.css", "w", encoding="utf-8") as f:
        f.write(BASE_CSS)


def piyasa_serit_yaz():
    """Ikinci seridin YEDEK verisi (gunluk kosu + gun ici teknik-tarama kosulari).

    /api/piyasa erisilemezse istemci bu dosyaya duser. Endeksler ve USD/TRY
    piyasa_verisi()'nden, gram altin _benchmarks_cek()'ten gelir; ons altin,
    doviz caprazlari ve Brent yalnizca canli ucda bulunur (botun kaynagi yok).
    """
    veri = piyasa_verisi() or {}
    gostergeler = []
    for anahtar, ad, birim, o in (("XU030", "BIST 30 (TL)", "", 2),
                                  ("XU100", "BIST 100 (TL)", "", 2)):
        v = veri.get(anahtar)
        if v and v.get("son"):
            gostergeler.append({"k": anahtar, "ad": ad, "f": round(v["son"], 2),
                                "d": round(v.get("deg", 0), 2), "b": birim, "o": o})
    try:
        _usd_yedek, gram, _kaynak = _benchmarks_cek()
    except Exception:
        gram = None
    if gram:
        gostergeler.append({"k": "GRAM", "ad": "Gram Altın", "f": round(gram, 2),
                            "d": None, "b": "TL", "o": 2})
    usd = veri.get("USDTRY")
    if usd and usd.get("son"):
        gostergeler.append({"k": "USDTRY", "ad": "Dolar", "f": round(usd["son"], 4),
                            "d": round(usd.get("deg", 0), 2), "b": "TL", "o": 4})
    # Dolar bazli endeks (XU030 / USDTRY) — TL ile birlikte gosterilir.
    x30 = veri.get("XU030") or {}
    if usd and usd.get("son") and x30.get("son"):
        try:
            gostergeler.append({
                "k": "XU030USD", "ad": "BIST 30 ($)", "b": "$", "o": 2,
                "f": round(x30["son"] / usd["son"], 2),
                "d": round(((1 + x30.get("deg", 0) / 100)
                             / (1 + usd.get("deg", 0) / 100) - 1) * 100, 2),
            })
        except (TypeError, ZeroDivisionError):
            pass
    if not gostergeler:
        logger.info("[Piyasa] serit yedegi icin veri bulunamadi.")
        return False
    # Göstergeler değişmediyse dosyayı yeniden yazma: dosya gün içi teknik-tarama
    # koşularında da tazelendiğinden yalnızca damga değişimiyle her 30 dakikada
    # bir commit/ping gürültüsü çıkardı. "guncelleme" artık veri DEĞİŞİM
    # zamanını taşır; tazelik sorgusu için guncelleme_iso aynı kalır.
    try:
        with open("piyasa-serit.json", encoding="utf-8") as f:
            eski = json.load(f)
        if eski.get("gostergeler") == gostergeler:
            return True
    except (OSError, ValueError):
        pass
    govde = {
        "guncelleme": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M"),
        "guncelleme_iso": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds"),
        "etiket": "gün sonu / gecikmeli",
        "kaynak": "bot",
        "gostergeler": gostergeler,
    }
    with open("piyasa-serit.json", "w", encoding="utf-8") as f:
        json.dump(govde, f, ensure_ascii=False)
    logger.info("[Piyasa] piyasa-serit.json yazildi (%d gosterge)", len(gostergeler))
    return True


def _fiyat_gecmisi(gun=None):
    """data/prices/*.json -> (tarihler asc, [{HISSE: fiyat}, ...] ayni sirada)"""
    try:
        dosyalar = sorted(f for f in os.listdir("data/prices") if f.endswith(".json"))
    except OSError:
        dosyalar = []
    if gun:
        dosyalar = dosyalar[-gun:]
    tarihler, veriler = [], []
    for d in dosyalar:
        try:
            with open(os.path.join("data/prices", d), encoding="utf-8") as f:
                veriler.append(json.load(f))
            tarihler.append(d[:-5])
        except Exception:
            continue
    return tarihler, veriler


def _mini_sparkline(degerler, w=520, h=90, etiket="fiyat grafiği"):
    """Bagimsiz SVG cizgi grafigi; renk ilk/son degere gore otomatik.
    etiket: ekran okuyucular icin aria-label (kart basligi ayri yazilir)."""
    degerler = [float(v) for v in degerler if v is not None]
    if len(degerler) < 2:
        return ""
    lo, hi = min(degerler), max(degerler)
    aralik = (hi - lo) or 1.0
    adim = w / (len(degerler) - 1)
    noktalar = " ".join(
        f"{round(i * adim, 1)},{round(h - 6 - (v - lo) / aralik * (h - 14), 1)}"
        for i, v in enumerate(degerler)
    )
    renk = "#047857" if degerler[-1] >= degerler[0] else "#b91c1c"
    return (f'<svg viewBox="0 0 {w} {h}" class="chart" role="img" aria-label="{etiket}" '
            f'style="max-width:{w}px"> '
            f'<polyline fill="none" stroke="{renk}" stroke-width="2.5" points="{noktalar}" /></svg>')


def _bist30_sepeti_sparkline(gun=30):
    """Son N günün eşit ağırlıklı BIST30 sepeti grafiği (rapor sayfalarının tepesi).
    Eksik verili tarihler atlanır; her hisse ilk GÖRÜLDÜĞÜ fiyata göre normalize edilir."""
    try:
        tarihler, veriler = _fiyat_gecmisi(gun)
        if len(tarihler) < 3:
            return ""
        son_hisseler = list(veriler[-1].keys())
        seri, baz = [], {}
        for t, v in zip(tarihler, veriler):
            toplam, adet = 0.0, 0
            for h in son_hisseler:
                f = v.get(h)
                if not f:
                    continue
                if h not in baz:
                    baz[h] = float(f)
                toplam += float(f) / baz[h]
                adet += 1
            if adet >= 15:  # eksik verili günleri (ör. hafta sonu artığı) atla
                seri.append(round(toplam / adet * 100, 2))
        if len(seri) < 3:
            return ""
        grafik = _mini_sparkline(seri, etiket=f"BIST 30 sepeti fiyat grafiği (son {len(seri)} gün)")
        deg = seri[-1] - seri[0]
        sinif = "pos" if deg >= 0 else "neg"
        # 2026-11-04: .md aynasinda sepet grafigi karti atlanir (sepet-grafik);
        # yuzde bicimi turkce sablonla ayni: isaret + % + virgullu sayi.
        deg_str = _tyy(deg)
        return f"""
<div class="card sepet-grafik" style="margin:0 0 18px; padding:14px 18px">
<div style="display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:6px">
<strong style="font-size:14px">BIST 30 sepeti — son {len(seri)} gün</strong>
<span class="{sinif}" style="font-weight:700">{deg_str}</span>
</div>
{grafik}
<div style="color:var(--muted); font-size:12px">30 hissenin eşit ağırlıklı sepeti, ilk görüldüğü fiyata göre normalize edildi.</div>
</div>"""
    except Exception:
        return ""


def _sirket_profilleri():
    """data/sirketler.json -> {KOD: profil}. Dosya yoksa bos sozluk; sayfa
    profilsiz de uretilir."""
    try:
        with open("data/sirketler.json", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _kisa_unvan(_u):
    """Unvandan kisa ad: '(eski adı: ...)' notunu siler, ilk parantez oncesini
    alir ('Aselsan Elektronik Sanayi ve Ticaret A.S.' -> 'Aselsan Elektronik
    Sanayi ve Ticaret' kalir; uzunsa da ajan icin yeterli)."""
    _u = re.sub(r"\s*\(eski adı:.*?\)\s*", " ", _u or "").strip()
    return _u.split("(")[0].strip() or _u


def _bilanco_ozeti(kod):
    """Hisse profil kartinin bilanço bolumu. Oncelik: data/bilanco (temel
    ajandin zengin ozeti); yoksa eski data/financials tek satiri; o da
    yoksa '' (kart bilançosuz cikar)."""
    try:
        dosyalar = sorted(f for f in os.listdir("data/bilanco") if f.endswith(".json"))
        if dosyalar:
            tarih = dosyalar[-1][:-5]
            tumu = json.load(open(os.path.join("data/bilanco", dosyalar[-1]), encoding="utf-8"))
            b = tumu.get(kod) or {}
            if b:
                def _mlr(v):
                    if v in (None, "", 0):
                        return "&mdash;"
                    v = float(v)
                    if abs(v) >= 1e9:
                        return f"{_ts1(v / 1e9)} mlr TL"
                    return f"{_ts0(v / 1e6)}".replace(",", ".") + " mln TL"
                toplam_borc = (b.get("kisa_borc") or 0) + (b.get("uzun_borc") or 0)
                donem = b.get("donem", "")
                # Tek kaynak: ayni donem data/hisse-analiz'de (Is Yatirim/KAP,
                # konsolide) varsa bilanco kalemleri oradan okunur. Bankalarda
                # data/bilanco solo tabloyu tasiyor; iki kaynak ayni sayfada
                # farkli 'Toplam Varlik' gosteriyordu (2026-12-03 bulgusu:
                # VAKBN 6.235,1 vs 6.395,3 mlr TL).
                banka = False
                try:
                    h = json.load(open(os.path.join("data", "hisse-analiz", kod + ".json"), encoding="utf-8"))
                    banka = h.get("tip") == "banka"
                    esles = next((x for x in (h.get("bilanco") or []) if x.get("donem") == donem), None)
                    if esles:
                        for alan in ("toplam_varlik", "ozsermaye", "net_kar", "satis"):
                            if esles.get(alan):
                                b[alan] = esles[alan]
                except Exception:
                    pass
                nk = b.get("net_kar") or 0
                if banka:
                    # Banka bilançosunda dönen varlık / kısa borç / finansal borç
                    # ayrımı yoktur; sanayi şirketi satırları basılmaz.
                    return f"""
<div style="margin:10px 0 0; padding-top:8px; border-top:1px solid var(--line)">
<div style="color:var(--muted); font-size:12px; margin-bottom:2px">Bilanço &mdash; {donem} dönemi ({tarih} verisi)</div>
<table style="font-size:12.5px">
<tr><td>Toplam Aktifler</td><td><strong>{_mlr(b.get('toplam_varlik'))}</strong></td><td>Özkaynaklar</td><td><strong>{_mlr(b.get('ozsermaye'))}</strong></td></tr>
<tr><td>Net Faiz Geliri</td><td>{_mlr(b.get('satis'))}</td><td>Net Dönem Kârı</td><td class='{_renk(nk)}'><strong>{_mlr(nk or None)}</strong></td></tr>
</table>
</div>"""
                return f"""
<div style="margin:10px 0 0; padding-top:8px; border-top:1px solid var(--line)">
<div style="color:var(--muted); font-size:12px; margin-bottom:2px">Bilanço &mdash; {donem} dönemi ({tarih} verisi)</div>
<table style="font-size:12.5px">
<tr><td>Toplam Varlıklar</td><td><strong>{_mlr(b.get('toplam_varlik'))}</strong></td><td>Toplam Borç</td><td><strong>{_mlr(toplam_borc or None)}</strong></td></tr>
<tr><td>Dönen Varlıklar</td><td>{_mlr(b.get('donen_varlik'))}</td><td>Öz Sermaye</td><td><strong>{_mlr(b.get('ozsermaye'))}</strong></td></tr>
<tr><td>Finansal Borç</td><td>{_mlr(b.get('finansal_borc'))}</td><td>Net Dönem Kârı</td><td class='{_renk(nk)}'><strong>{_mlr(nk or None)}</strong></td></tr>
</table>
</div>"""
    except Exception:
        pass
    try:
        dosyalar = sorted(f for f in os.listdir("data/financials") if f.endswith(".json"))
        if not dosyalar:
            return ""
        tarih = dosyalar[-1][:-5]
        satirlar = json.load(open(os.path.join("data/financials", dosyalar[-1]), encoding="utf-8"))
        satir = next((s for s in satirlar if s.startswith(kod + ":")), "")
        if not satir:
            return ""
        ogeler = []
        for parca in satir.split(":", 1)[1].split(";"):
            parca = parca.strip()
            if "=" not in parca:
                continue
            ad, deger = parca.split("=", 1)
            deger = deger.strip().replace("mlyr", "milyar").replace(".", ",")
            ogeler.append(f"{ad.strip()} <strong>{deger}</strong>")
        if not ogeler:
            return ""
        return (f'<div style="margin:10px 0 0; padding-top:8px; border-top:1px solid var(--line); '
                f'color:var(--muted); font-size:12.5px">Bilançodan ({tarih} verisi): {" &bull; ".join(ogeler)}</div>')
    except Exception:
        return ""


def _sirket_profili_html(kod):
    """Hisse detay sayfasina borsa ekrani tarzi sirket kunyesi karti.
    Bilgi data/sirketler.json'dan gelir (is Yatirim sirket kartlarindan
    derlendi, ay/yil bazli guncellenir); kayit yoksa kart cikmaz."""
    p = _sirket_profilleri().get(kod)
    if not p:
        return ""
    meta = []
    if p.get("kurulus"):
        meta.append(f'<span>Kuruluş: <strong>{p["kurulus"]}</strong></span>')
    if p.get("grup"):
        meta.append(f'<span>Ana ortak: <strong>{p["grup"]}</strong></span>')
    if p.get("sermaye"):
        donem = f' ({p["sermaye_donem"]})' if p.get("sermaye_donem") else ""
        meta.append(f'<span>Ödenmiş sermaye: <strong>{p["sermaye"]}</strong>{donem}</span>')
    if p.get("xu030_agirlik"):
        agirlik = f'{p["xu030_agirlik"]:.2f}'.replace(".", ",")
        kaynak = f' ({p["xu030_donem"]})' if p.get("xu030_donem") else ""
        meta.append(f'<span>XU030 ağırlığı: <strong>%{agirlik}</strong>{kaynak}</span>')
    if p.get("halka_aciklik"):
        meta.append(f'<span>Halka açıklık: <strong>{p["halka_aciklik"]}</strong></span>')
    if p.get("ceo"):
        meta.append(f'<span>CEO: <strong>{p["ceo"]}</strong></span>')
    if p.get("calisan"):
        try:
            calisan_fmt = f'{int(str(p["calisan"]).replace(".", "").replace(",", "")):,}'.replace(",", ".")
        except ValueError:
            calisan_fmt = str(p["calisan"])
        meta.append(f'<span>Çalışan: <strong>{calisan_fmt}</strong></span>')
    web_html = ""
    if p.get("web"):
        web_html = (f'<div style="margin:8px 0 0; font-size:13.5px">🌐 '
                    f'<a href="https://{p["web"]}" target="_blank" rel="noopener">{p["web"]}</a></div>')
    markalar = p.get("markalar") or []
    marka_html = ""
    if markalar:
        rozetler = "".join(f'<span class="badge" style="margin:0 6px 6px 0; font-size:11.5px">{m}</span>' for m in markalar)
        marka_html = (f'<div style="margin:8px 0 0"><div style="color:var(--muted); font-size:12px; '
                      f'margin-bottom:5px">Markalar &amp; iştirakler</div>{rozetler}</div>')
    unvan = f'<div style="font-weight:700; margin-bottom:4px">{p.get("unvan", "")}</div>' if p.get("unvan") else ""
    ortaklar = p.get("ortaklar") or []
    ortak_html = ""
    if ortaklar:
        ogeler = ""
        for o in ortaklar:
            oy_notu = ""
            if str(o.get("oy", "")) and str(o.get("oy")) != str(o.get("oran")):
                oy_notu = f" <span style='color:var(--muted)'>(oy %{html.escape(str(o['oy']))})</span>"
            ogeler += (f"<li style='margin:4px 0'>{html.escape(str(o['ad']))} — "
                       f"<strong>%{html.escape(str(o['oran']))}</strong>{oy_notu}</li>")
        kaynak_html = ""
        if p.get("ortaklar_kaynak"):
            kaynak_html = (f'<div style="color:var(--muted); font-size:11px; margin-top:4px">'
                           f'{html.escape(str(p["ortaklar_kaynak"]))}</div>')
        ortak_html = (f'<div style="margin:8px 0 0; padding-top:8px; border-top:1px solid var(--line)">'
                      f'<div style="color:var(--muted); font-size:12px; margin-bottom:4px">Ortaklık yapısı '
                      f'(sermayede doğrudan pay sahipleri)</div>'
                      f'<ul style="margin:0; padding-left:18px; font-size:13px">{ogeler}</ul>'
                      f'{kaynak_html}</div>')
    temel_html = ""
    if p.get("temel"):
        ogeler = "".join(f"<li style='margin:5px 0'>{html.escape(satir)}</li>" for satir in p["temel"])
        temel_html = (f'<div style="margin:10px 0 0; padding-top:10px; border-top:1px solid var(--line)">'
                      f'<div style="color:var(--muted); font-size:12px; margin-bottom:4px">Temel analiz özeti '
                      f'(kural tabanlı özet — sağlayıcı notlarla)</div>'
                      f'<ul style="margin:0; padding-left:18px; font-size:13px">{ogeler}</ul></div>')
    return f"""
<div class="card" style="margin:0 0 18px">
<h3 style="margin:0 0 6px">🏢 Şirket Profili</h3>
{unvan}
<div class="meta" style="margin:0 0 8px">{''.join(meta)}</div>
<p style="margin:0; font-size:14px">{p.get('faaliyet', '')}</p>
{ortak_html}{temel_html}{marka_html}{web_html}{_bilanco_ozeti(kod)}
</div>"""


TEMEL_VERI_YOL = "data/temel-veri.json"
# TradingView scanner alanlari (2026-09 canli test: hepsi dolu donuyor).
# TL bazinda; "ttm" = son 12 ay. Kaynak: scanner.tradingview.com (anahtarsiz).
_TV_ALANLAR = ["name", "close", "market_cap_basic", "ebitda_ttm",
               "total_revenue_ttm", "net_income_ttm", "price_earnings_ttm",
               "price_book_fq", "enterprise_value_ebitda_ttm",
               "enterprise_value_fq", "total_debt_fq", "cash_n_equivalents_fq",
               "gross_profit_ttm", "debt_to_equity_fq", "current_ratio_fq",
               "dividends_yield"]


def temel_veri_cek(iller=None, zaman_asimi=25):
    """30 hissenin FAVÖK/TTM/çarpan verisini tek istekte çekip diske yazar.

    Dönüş: {"guncelleme", "kaynak", "hisseler": {KOD: {...}}} | None
    Ağ hatasında None döner; çağıran taraf önbelleği kullanır.
    """
    import urllib.request
    kodlar = iller or HISSELER
    govde = {"symbols": {"tickers": ["BIST:" + k for k in kodlar],
                          "query": {"types": []}},
             "columns": _TV_ALANLAR}
    try:
        istek = urllib.request.Request(
            "https://scanner.tradingview.com/turkey/scan",
            data=json.dumps(govde).encode(),
            headers={"User-Agent": "Mozilla/5.0",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(istek, timeout=zaman_asimi) as r:
            ham = json.loads(r.read().decode())
    except Exception as e:
        logger.warning("[Temel Veri] cekilemedi: %s", str(e)[:120])
        return None
    hisseler = {}
    for satir in ham.get("data", []):
        d = satir.get("d") or []
        if not d or not d[0]:
            continue
        k = str(d[0])
        h = {}
        for ad, deg in zip(_TV_ALANLAR, d):
            if ad != "name":
                h[ad] = deg
        # hesaplanan alanlar
        try:
            if h.get("ebitda_ttm") and h.get("total_revenue_ttm"):
                h["ebitda_marj"] = h["ebitda_ttm"] / h["total_revenue_ttm"] * 100
            if h.get("total_debt_fq") is not None and h.get("cash_n_equivalents_fq") is not None:
                h["net_borc"] = h["total_debt_fq"] - h["cash_n_equivalents_fq"]
        except Exception:
            pass
        hisseler[k] = h
    if not hisseler:
        return None
    govde2 = {"guncelleme": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d %H:%M"),
              "kaynak": "TradingView (konsolide, TTM)",
              "hisseler": hisseler}
    try:
        with open(TEMEL_VERI_YOL, "w", encoding="utf-8") as f:
            json.dump(govde2, f, ensure_ascii=False, indent=1)
    except OSError:
        logger.warning("[Temel Veri] yazilamadi")
    logger.info("[Temel Veri] %d hisse icin FAVOK/carpan verisi alindi.", len(hisseler))
    return govde2


def temel_veri():
    """Son kaydedilen temel veri (yoksa {})."""
    try:
        with open(TEMEL_VERI_YOL, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}

def _ondalik(metin):
    """'2.536.000.000 TL' -> 2536000000.0"""
    try:
        t = re.sub(r"[^0-9,\.]", "", str(metin))
        t = t.replace(".", "").replace(",", ".")
        return float(t) if t else None
    except Exception:
        return None


def _para_tl(v):
    """Buyuk TL tutarini okunur yazar: 1.292.000.000.000 -> 1.292,0 mlr TL."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "\u2014"
    if abs(v) >= 1e9:
        return ("%.1f" % (v / 1e9)).replace(".", ",") + " mlr TL"
    if abs(v) >= 1e6:
        return ("%.0f" % (v / 1e6)).replace(",", ".") + " mln TL"
    return "%.0f TL" % v


def _bilanco_kaydi(kod):
    """data/bilanco/<son tarih>.json icinden tek hisse kaydi."""
    try:
        d = sorted(f for f in os.listdir("data/bilanco") if f.endswith(".json"))[-1]
        with open(os.path.join("data/bilanco", d), encoding="utf-8") as f:
            return (json.load(f) or {}).get(kod) or {}
    except Exception:
        return {}


def _fund_kayitlari(kod):
    """data/hisse-analiz/<KOD>.json donem listesi (eskiden yeniye) + kaynak adi.

    Tek kaynak kurali: temel veriler bu dosyadan okunur. Ayni dosya bilanco
    tablosunu da besledigi icin sayfadaki rakamlar birbiriyle celismez.
    """
    try:
        with open(os.path.join("data", "hisse-analiz", kod + ".json"), encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return [], ""
    def _sira(x):
        try:
            y, c = str(x.get("donem", "")).split("/")
            return int(y) * 10 + int(c)
        except Exception:
            return 0
    kayitlar = sorted([x for x in (d.get("bilanco") or []) if x.get("donem")], key=_sira)
    return kayitlar, str(d.get("kaynak") or "")


def _ttm(kayitlar, alan):
    """Son 12 ay degeri: son donem + onceki yil tamami - onceki yil ayni donem."""
    if not kayitlar:
        return None
    son = kayitlar[-1]
    try:
        y, c = str(son.get("donem")).split("/")
    except Exception:
        return None
    if c == "12":
        try:
            return float(son.get(alan))
        except (TypeError, ValueError):
            return None
    tam = [k for k in kayitlar if k.get("donem") == "%d/12" % (int(y) - 1)]
    ayni = [k for k in kayitlar if k.get("donem") == "%d/%s" % (int(y) - 1, c)]
    if not (tam and ayni):
        return None
    try:
        return float(son.get(alan)) + float(tam[0].get(alan)) - float(ayni[0].get(alan))
    except (TypeError, ValueError):
        return None


def _degerleme_verisi(kod, son_fiyat):
    """Piyasa degeri, F/K, PD/DD, ROE - TEK kaynaktan (Is Yatirim XI_29).

    Kar ve hasilat TTM (son 12 ay) tabanlidir; donem kari yilliklandirilmaz.
    Boylece sayfadaki elle yazilan degerlendirme metinleriyle ayni sonuc cikar.
    """
    if not son_fiyat:
        return None
    kayitlar, kaynak = _fund_kayitlari(kod)
    if not kayitlar:
        return None
    son = kayitlar[-1]
    prof = _sirket_profilleri().get(kod) or {}
    sermaye = son.get("odenmis_sermaye") or _ondalik(prof.get("sermaye"))
    ozkaynak = son.get("ozsermaye")
    if not (sermaye and ozkaynak):
        return None
    ozkaynak = float(ozkaynak)
    piyasa = float(son_fiyat) * float(sermaye)
    ttm_kar = _ttm(kayitlar, "net_kar")
    ttm_satis = _ttm(kayitlar, "satis")
    fborc = son.get("finansal_borc")
    if fborc is None and son.get("fin_borc_kisa") is not None:
        fborc = (son.get("fin_borc_kisa") or 0) + (son.get("fin_borc_uzun") or 0)
    d = {"donem": son.get("donem"), "kaynak": kaynak, "piyasa_degeri": piyasa,
         "ozkaynak": ozkaynak, "net_kar": son.get("net_kar"), "ttm_kar": ttm_kar,
         "ttm_satis": ttm_satis, "finansal_borc": fborc, "donem_sayisi": len(kayitlar),
         "fk": None, "pddd": None, "roe": None, "borc_ozkaynak": None}
    if ttm_kar and ttm_kar > 0:
        d["fk"] = piyasa / ttm_kar
    if ozkaynak > 0:
        d["pddd"] = piyasa / ozkaynak
        if ttm_kar:
            d["roe"] = ttm_kar / ozkaynak * 100
        if fborc:
            d["borc_ozkaynak"] = float(fborc) / ozkaynak * 100
    return d

def _degerleme_karti(kod, satir, seri=None):
    """Hesaplanmis degerleme/karlilik karti (tek kaynak, TTM tabanli)."""
    v = _degerleme_verisi(kod, satir.get("son"))
    if not v:
        return ('<div class="card"><h3 style="margin:0 0 8px">Değerleme ve Kârlılık</h3>'
                '<p style="margin:0;color:var(--muted);font-size:13px">Bilanço verisi bulunamadı.</p></div>')
    duz = lambda s: ("%.1f" % s).replace(".", ",") if s is not None else "\u2014"
    satirlar = [
        ("Piyasa değeri", _para_tl(v["piyasa_degeri"])),
        ("Özkaynak (%s)" % v["donem"], _para_tl(v["ozkaynak"])),
        ("Net kâr (son 12 ay)", _para_tl(v["ttm_kar"])),
        ("F/K (son 12 ay)", duz(v["fk"])),
        ("PD/DD", ("%.2f" % v["pddd"]).replace(".", ",") if v["pddd"] else "\u2014"),
        ("ROE (son 12 ay)", (("%.1f" % v["roe"]).replace(".", ",") + "%") if v["roe"] else "\u2014"),
        ("Finansal borç / özkaynak", (("%.0f" % v["borc_ozkaynak"]).replace(".", ",") + "%") if v["borc_ozkaynak"] else "\u2014"),
    ]
    getiri = ""
    if seri and len(seri) >= 6 and seri[-6][1]:
        g = (seri[-1][1] / seri[-6][1] - 1) * 100
        getiri = ('<p style="margin:0 0 8px;font-size:13px">Son 5 işlem günü getirisi: '
                  '<strong class="%s">%+.1f%%</strong></p>' % (_renk(g), g))
    govde = "".join("<tr><td>%s</td><td><strong>%s</strong></td></tr>" % (a, b) for a, b in satirlar)
    return ('<div class="card"><h3 style="margin:0 0 8px">Değerleme ve Kârlılık '
            '<span style="font-weight:400;color:var(--muted);font-size:12.5px">'
            '&middot; tek kaynak, son 12 ay</span></h3>' + getiri +
            '<table style="font-size:13.5px">' + govde + '</table>'
            '<p style="margin:8px 0 0;color:var(--muted);font-size:12px">Kaynak: İş Yatırım mali '
            'tabloları (KAP bildirimleri) — sayfadaki bilanço tablosuyla aynı kaynak. Kâr ve '
            'hasılat son 12 ay (TTM) tabanlıdır; özkaynak bilanço özdeşliğinden doğrulanır.</p>' +
            _tv_blogu(kod) + '</div>')

def _tv_blogu(kod):
    """FAVÖK alt bloğu. Yalnızca BAŞKA YERDE OLMAYAN kalemler gösterilir ki
    sayfada aynı metrik iki farklı değerle görünmesin (F/K, PD/DD, hasılat,
    net borç bilinçli olarak dışarıda bırakıldı)."""
    d = (temel_veri().get("hisseler") or {}).get(kod)
    if not d:
        return ""
    duz = lambda x, h=1: ("%.*f" % (h, x)).replace(".", ",")
    satirlar = []
    if d.get("ebitda_ttm") is not None:
        satirlar.append(("FAVÖK (son 12 ay)", _para_tl(d["ebitda_ttm"])))
    if d.get("ebitda_marj") is not None:
        satirlar.append(("FAVÖK marjı", duz(d["ebitda_marj"]) + "%"))
    if d.get("enterprise_value_ebitda_ttm") is not None:
        satirlar.append(("EV / FAVÖK", duz(d["enterprise_value_ebitda_ttm"])))
    if not satirlar:
        return ""
    govde = "".join("<tr><td>%s</td><td><strong>%s</strong></td></tr>" % (a, b) for a, b in satirlar)
    return ('<div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--line)">'
            '<div style="font-size:12.5px;color:var(--muted);margin-bottom:6px">FAVÖK · '
            'TradingView konsolide (TTM)</div><table style="font-size:13.5px">' + govde +
            '</table><p style="margin:6px 0 0;color:var(--muted);font-size:11.5px">FAVÖK marjı, '
            'faiz/amortisman/vergi öncesi kârlılıktır; net kâr marjı ile karıştırılmamalıdır.</p></div>')

def _makro_duyarlilik_karti(kod):
    """Sektorun makro rejim duyarliligi (makro_rejim cekirdeginden)."""
    try:
        import makro_rejim
        g = makro_rejim.gostergeleri_yukle()
        if not g:
            return ""
        rejim = makro_rejim.rejim_hesapla(
            g, piyasa=makro_rejim.piyasa_yukle())
        aktarim = makro_rejim.sektor_aktarimi(rejim)
        sektor = _hisse_sektoru(kod)
        d = aktarim.get(sektor)
        if not d:
            return ""
    except Exception:
        return ""
    renk = {"olumlu": "pos", "olumsuz": "neg", "nötr": ""}[d["egilim"]]
    return ('<div class="card"><h3 style="margin:0 0 8px">Makro Duyarlılık '
            '<span style="font-weight:400;color:var(--muted);font-size:12.5px">'
            '&middot; %s sektörü</span></h3>' % sektor +
            '<p style="margin:0 0 8px;font-size:13.5px">Rejim: <strong>%s</strong></p>' % rejim["etiket"] +
            '<table style="font-size:13.5px"><tr><td>Eğilim</td><td><strong class="%s">%s</strong></td></tr>' % (renk, d["egilim"]) +
            '<tr><td>Skor</td><td><strong>%+d</strong></td></tr>' % d["skor"] +
            '<tr><td>Kanallar</td><td>%s</td></tr></table>' % ", ".join(d["kanallar"]) +
            '<p style="margin:8px 0 0;color:var(--muted);font-size:12px">Sektör duyarlılık matrisi x '
            'güncel makro rejim; detay <a href="../makro-analiz.html">Makroekonomik Değerlendirme</a>.</p></div>')

def _temel_analiz_oto(kod):
    """Tum hisseler icin kural-tabanli 'Temel Analiz Ozeti' maddeileri uretir.

    Kaynaklar: Is Yatirim mali tablolari (TTM) + TradingView temel verisi —
    her yorum sabit bir esik kuralindan gelir (LLM yok, uydurma yok). Veri
    eksikse ilgili madde yazilmaz.
    """
    v = _degerleme_verisi(kod, None) or {}
    tv = (temel_veri().get("hisseler") or {}).get(kod) or {}
    duz = lambda x, h=2: ("%.*f" % (h, x)).replace(".", ",") if x is not None else None
    mil = lambda x: (f"{x/1e9:.2f}".replace(".", ",") + " milyar TL") if abs(x) >= 1e9 else \
                    (f"{x/1e6:.0f}".replace(".", ",") + " milyon TL")
    madde = []

    if v.get("fk") is not None:
        fk = v["fk"]
        yorum = ("düşük çarpan — değerleme sikişık" if fk < 10 else
                 "makul çarpan bölgesi" if fk < 25 else
                 "yüksek çarpan — fiyat büyüme beklentisi içeriyor")
        madde.append(f"F/K (TTM) {duz(fk)} — {yorum}.")
    elif v.get("ttm_kar") is not None:
        madde.append("F/K hesaplanamıyor: son 12 ay net kâr pozitif değil.")
    if v.get("pddd"):
        p = v["pddd"]
        yorum = ("piyasa değeri öz kaynak değerinin ALTINDA" if p < 1 else
                 "öz kaynağa makul prim" if p < 3 else "öz kaynağa yüksek prim ödeniyor")
        madde.append(f"PD/DD {duz(p)} — {yorum}.")
    if v.get("roe") is not None:
        r = v["roe"]
        yorum = ("yüksek özkaynak kârlılığı" if r > 20 else "sağlam özkaynak kârlılığı" if r >= 10
                 else "zayıf özkaynak kârlılığı" if r > 0 else "özkaynak kârlılığı negatif (zarar)")
        madde.append(f"ROE %{duz(r, 1)} — {yorum}.")

    gelir = tv.get("total_revenue_ttm")
    if gelir:
        ebitda = tv.get("ebitda_ttm")
        if ebitda is not None:
            m = ebitda / gelir * 100
            yorum = ("yüksek FAVÖK marjı" if m > 30 else "sağlam FAVÖK marjı" if m >= 15 else "düşük FAVÖK marjı")
            madde.append(f"Hasılat (TTM) {mil(gelir)}, FAVÖK {mil(ebitda)} — FAVÖK marjı %{duz(m, 1)} ({yorum}).")
        nk = tv.get("net_income_ttm")
        if nk is not None:
            m = nk / gelir * 100
            yorum = ("yüksek net kâr marjı" if m > 20 else "normal net kâr marjı" if m >= 5
                     else "ince net kâr marjı" if m > 0 else "net zarar yazıyor")
            madde.append(f"Net kâr marjı %{duz(m, 1)} ({yorum}).")

    ev_e = tv.get("enterprise_value_ebitda_ttm")
    if ev_e:
        yorum = ("düşük EV/FAVÖK — ucuz bölge" if ev_e < 6 else
                 "makul EV/FAVÖK" if ev_e < 12 else "EV/FAVÖK yüksek — prim fiyatlanıyor")
        madde.append(f"EV/FAVÖK {duz(ev_e, 1)} — {yorum}.")

    borc = tv.get("total_debt_fq")
    nakit = tv.get("cash_n_equivalents_fq")
    if borc is not None and nakit is not None:
        net = borc - nakit
        if net <= 0:
            madde.append(f"Net finansal borç YOK — nakit, brüt borçtan {mil(-net)} fazla.")
        else:
            mc = (net / (tv.get("market_cap_basic") or 0) * 100)
            ek = f" (piyasa değerinin %{duz(mc, 0)})" if mc else ""
            madde.append(f"Net finansal borç {mil(net)}{ek}.")
    # Cari oran tek kaynaktan yazilir: sirketler.json 'temel' listesindeki
    # Is Yatirim (donen varlik / kisa borc) satiri. TradingView current_ratio_fq
    # ayni olcutu ikinci kez ekliyordu (21.11 denetim bulgusu).
    tem = tv.get("dividends_yield")
    if tem and tem > 0:
        madde.append(f"Temettü verimi %{duz(tem, 1)}.")
    return madde


def _temel_analiz_oto_html(kod):
    madde = _temel_analiz_oto(kod)
    if not madde:
        return ""
    ogeler = "".join(f"<li style='margin:5px 0'>{html.escape(m)}</li>" for m in madde)
    return (f"""<div class="card" style="margin:0 0 18px">
<h3 style="margin:0 0 8px">🔎 Temel Analiz Özeti <span style="font-weight:400;color:var(--muted);font-size:12.5px">&middot; otomatik</span></h3>
<ul style="margin:0; padding-left:18px; font-size:13.5px">{ogeler}</ul>
<p style="margin:8px 0 0; color:var(--muted); font-size:11.5px">Kural tabanlı özet: İş Yatırım mali tabloları (TTM) ve TradingView temel verisinden sabit eşiklerle üretilir; LLM yok, uydurma riski yok. Yatırım tavsiyesi değildir.</p>
</div>""")


# ---------- HISSE FIYAT GRAFIGI (statik SVG + grafik.js etkilesimi) ----------
_GRAFIK_G, _GRAFIK_H = 640, 280
_GRAFIK_KENAR = {"sol": 54, "sag": 14, "ust": 18, "alt": 26}
_SMA_RENKTEN = {20: "#d97706", 50: "#2563eb"}


def _hisse_fiyat_seri(kod):
    """Hisse sayfasinin tam fiyat serisi: fiyat deposu (data/fiyat/<KOD>.json,
    ~300 islem gunu) ana kaynak; gunluk kesitler (data/prices/<tarih>.json)
    yalnizca depoda olmayan tarihleri doldurur. Donus: [(tarih, kapanis)] artan.
    Yalnizca kesit okunuyordu; yeni BIST30 uyesi (or. TRMET) 1-2 kayitla
    grafiksiz kaliyordu."""
    seri = fiyat_deposu_oku(kod)
    try:
        dosyalar = sorted(f for f in os.listdir("data/prices") if f.endswith(".json"))
    except OSError:
        dosyalar = []
    for d in dosyalar:
        try:
            with open(os.path.join("data/prices", d), encoding="utf-8") as f:
                v = json.load(f).get(kod)
        except Exception:
            continue
        if v:
            seri.setdefault(d[:-5], float(v))
    return sorted(seri.items())


def _grafik_sma(degerler, pencere):
    """Basit hareketli ortalama; pencere dolana kadar None (cizgi o noktadan baslar)."""
    cikti, toplam = [], 0.0
    for i, v in enumerate(degerler):
        toplam += v
        if i >= pencere:
            toplam -= degerler[i - pencere]
        cikti.append(toplam / pencere if i >= pencere - 1 else None)
    return cikti


def _grafik_izgara(lo, hi, adet=4):
    """Eksen icin 'guzel' adimli izgara degerleri (or. 100, 125, 150, 175)."""
    if hi <= lo:
        return []
    ham = (hi - lo) / adet
    kuvvet = 10 ** math.floor(math.log10(ham))
    adim = next(c * kuvvet for c in (1, 2, 2.5, 5, 10) if c * kuvvet >= ham)
    bas = math.ceil(lo / adim) * adim
    return [round(bas + i * adim, 6) for i in range(int((hi - bas) / adim) + 1)]


def _grafik_cizgi(noktalar, renk, genislik, dash=""):
    ek = ' stroke-dasharray="%s"' % dash if dash else ""
    return '<polyline fill="none" stroke="%s" stroke-width="%s"%s points="%s" />' % (
        renk, genislik, ek, noktalar)


def _grafik_etiket(x, y, metin, renk="var(--muted)", boyut=10.5, kalin=False, hiza="middle"):
    """SVG metin etiketi. hiza: text-anchor (y ekseni etiketlerinde 'end' —
    grafik.js ile ayni davranis; cift-taraf cizim sapmasini onler)."""
    agirlik = ' font-weight="700"' if kalin else ""
    return ('<text x="%s" y="%s" text-anchor="%s" font-size="%s"%s fill="%s">%s</text>'
            % (round(x, 1), round(y, 1), hiza, boyut, agirlik, renk, html.escape(metin)))


def _fiyat_grafigi_svg(tarihler, fiyatlar, smalar, renk, id_onek=""):
    """JS'siz gorunum: fiyat cizgisi + alan dolgusu, izgara + eksen etiketleri,
    SMA20/50 cizgileri ve referans degerleri (donem basi, en dusuk, en yuksek,
    son kapanis). hisse/grafik.js ayni cizimi tarayicida yeniden uretir."""
    k = _GRAFIK_KENAR
    pw, ph = _GRAFIK_G - k["sol"] - k["sag"], _GRAFIK_H - k["ust"] - k["alt"]
    lo, hi = min(fiyatlar), max(fiyatlar)
    for seri in smalar.values():
        dolu = [v for v in seri if v is not None]
        if dolu:
            lo, hi = min(lo, min(dolu)), max(hi, max(dolu))
    tampon = (hi - lo) * 0.06 if hi > lo else max(abs(hi) * 0.02, 0.5)
    lo, hi = lo - tampon, hi + tampon
    adim_x = pw / (len(fiyatlar) - 1)

    def xy(i, v):
        return k["sol"] + i * adim_x, k["ust"] + (1 - (v - lo) / (hi - lo)) * ph

    def cnokta(seri, baslangic):
        return " ".join(
            "%s,%s" % (round(x, 1), round(y, 1))
            for x, y in (xy(i, seri[i]) for i in range(baslangic, len(seri))))

    b = ['<defs><linearGradient id="%sglg" x1="0" y1="0" x2="0" y2="1">'
         '<stop offset="0" stop-color="%s" stop-opacity=".14"/>'
         '<stop offset="1" stop-color="%s" stop-opacity="0"/></linearGradient></defs>'
         % (id_onek, renk, renk)]
    # izgara + y eksen etiketleri
    for v in _grafik_izgara(lo, hi):
        _, y = xy(0, v)
        b.append('<line x1="%s" y1="%s" x2="%s" y2="%s" stroke="var(--line)" stroke-width="1" />'
                 % (k["sol"], round(y, 1), _GRAFIK_G - k["sag"], round(y, 1)))
        b.append(_grafik_etiket(k["sol"] - 7, y + 3.5, _ts(v, 2), hiza="end"))
    # x eksen etiketleri (5 tarih)
    n = len(fiyatlar)
    for i in sorted({round(j * (n - 1) / 4) for j in range(5)}):
        x, _ = xy(i, lo)
        b.append(_grafik_etiket(min(max(x, k["sol"] + 16), _GRAFIK_G - k["sag"] - 16),
                                _GRAFIK_H - 8, "%s.%s" % (tarihler[i][8:10], tarihler[i][5:7])))
    # donem basi referansi: noktali yatay cizgi (ilk kapanis degeriyle okunur)
    _, y_ilk = xy(0, fiyatlar[0])
    b.append('<line x1="%s" y1="%s" x2="%s" y2="%s" stroke="var(--muted)" stroke-width="1" '
             'stroke-dasharray="2 4" />' % (k["sol"], round(y_ilk, 1),
                                            _GRAFIK_G - k["sag"], round(y_ilk, 1)))
    # alan dolgusu + fiyat cizgisi
    noktalar = " ".join("%s,%s" % (round(x, 1), round(y, 1))
                        for x, y in (xy(i, v) for i, v in enumerate(fiyatlar)))
    b.append('<polygon fill="url(#%sglg)" stroke="none" points="%s %s,%s %s,%s" />'
             % (id_onek, noktalar, round(k["sol"] + (n - 1) * adim_x, 1), round(k["ust"] + ph, 1),
                k["sol"], round(k["ust"] + ph, 1)))
    b.append(_grafik_cizgi(noktalar, renk, 2))
    # SMA cizgileri (pencere dolmayan on kisim cizilmez)
    for pencere in sorted(smalar):
        baslangic = next((i for i, v in enumerate(smalar[pencere]) if v is not None), None)
        if baslangic is None:
            continue
        b.append(_grafik_cizgi(cnokta(smalar[pencere], baslangic),
                               _SMA_RENKTEN[pencere], 1.6, dash="5 4"))
    # referans isaretleri: en dusuk / en yuksek / son kapanis
    i_min = min(range(n), key=lambda i: fiyatlar[i])
    i_max = max(range(n), key=lambda i: fiyatlar[i])
    if fiyatlar[i_min] != fiyatlar[i_max]:
        for i, etiket, ofset in ((i_min, "En düşük", 16), (i_max, "En yüksek", -12)):
            x, y = xy(i, fiyatlar[i])
            t = tarihler[i]
            b.append('<circle cx="%s" cy="%s" r="3" fill="%s" />'
                     % (round(x, 1), round(y, 1), renk))
            b.append(_grafik_etiket(min(max(x, k["sol"] + 56), _GRAFIK_G - k["sag"] - 56),
                                    min(max(y + ofset, k["ust"] + 4), _GRAFIK_H - k["alt"] - 4),
                                    "%s %s TL · %s.%s" % (etiket, _ts(fiyatlar[i], 2),
                                                          t[8:10], t[5:7]),
                                    kalin=True))
    x_son, y_son = xy(n - 1, fiyatlar[-1])
    b.append('<circle cx="%s" cy="%s" r="3.5" fill="%s" />'
             % (round(x_son, 1), round(y_son, 1), renk))
    b.append('<text x="%s" y="%s" text-anchor="end" font-size="11.5" font-weight="700" '
             'fill="%s">%s TL</text>' % (round(x_son - 7, 1), round(y_son - 8, 1),
                                         renk, _ts(fiyatlar[-1], 2)))
    # hover katmani (grafik.js doldurur)
    b.append('<line id="%simlec" x1="0" y1="%s" x2="0" y2="%s" stroke="var(--muted)" '
             'stroke-width="1" visibility="hidden" />' % (id_onek, k["ust"], k["ust"] + ph))
    b.append('<circle id="%simlecnokta" r="4" fill="var(--ink)" visibility="hidden" />' % id_onek)
    return ('<svg viewBox="0 0 %s %s" class="chart" id="%ssvg" preserveAspectRatio="xMidYMid meet" '
            'role="img" aria-label="%s-%s arasi %s gunluk kapanis fiyati grafigi" '
            'style="width:100%%; height:auto; display:block">%s</svg>'
            % (_GRAFIK_G, _GRAFIK_H, id_onek, tarihler[0], tarihler[-1], n, "".join(b)))


def _interaktif_fiyat_grafigi(kod, seri):
    """Hisse sayfasi fiyat grafigi karti: sunucuda cizilen SVG (JS kapaliyken de
    grafik ve referans degerler gorunur) + gomulu seri; hisse/grafik.js aralik
    dugmelerini (1A/3A/6A/1Y/Tumu), hover ipucunu ve yeniden cizimi ekler."""
    if len(seri) < 2:
        return ""
    tarihler = [t for t, _ in seri]
    fiyatlar = [float(v) for _, v in seri]
    smalar = {}
    for pencere in (20, 50):
        if len(fiyatlar) >= pencere + 1:
            smalar[pencere] = _grafik_sma(fiyatlar, pencere)
    renk = "#047857" if fiyatlar[-1] >= fiyatlar[0] else "#b91c1c"
    deg = (fiyatlar[-1] / fiyatlar[0] - 1) * 100
    svg = _fiyat_grafigi_svg(tarihler, fiyatlar, smalar, renk, id_onek="grafik-")
    lejant = "".join(
        '<span><i class="%s" style="color:%s"></i>SMA%d (%s TL)</span>'
        % ("lj-duz" if p == 20 else "", _SMA_RENKTEN[p], p, _ts(smalar[p][-1], 2))
        for p in sorted(smalar))
    # JSON'u script icinde guvenli kilmak icin </ dizisini kacir (JSON'da \/ gecerli)
    veri = json.dumps({"kod": kod, "t": tarihler, "f": fiyatlar},
                      separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    return """<div class="card" style="margin-bottom:16px">
<div style="display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:6px">
<strong style="font-size:14px">📊 %s fiyat grafiği</strong>
<span style="color:var(--muted); font-size:12px"><span id="grafik-gun">son %d gün</span> &bull; kapanış fiyatları &bull; dönem: <span id="grafik-donem" class="%s" style="font-weight:700">%s</span></span>
</div>
<div class="grafik-aralik" id="grafik-aralik"></div>
<div class="grafik-kutu" id="grafik-kutu">
%s
<div class="grafik-ipucu" id="grafik-ipucu" aria-hidden="true"></div>
</div>
<div class="grafik-lejant">%s</div>
<script type="application/json" id="fiyat-serisi">%s</script>
<script src="grafik.js?v=2" defer></script>
<script src="fiyat-canli.js?v=5" defer></script>
<div style="color:var(--muted); font-size:12px">%s tarihinden bugüne %s kapanış fiyatları (TL). Referanslar: dönem başı kapanış (noktalı), SMA20/SMA50 ortalamaları, en düşük/en yüksek/son kapanış.</div>
</div>""" % (kod, len(seri), _renk(deg), _tyy(deg), svg, lejant, veri,
             tarihler[0], kod)


def _kap_uyarlari_yukle():
    """data/kap/kap-akisi.json -> {KOD: [uyar, ...]}. Dosya yoksa bos sozluk;
    KAP bildirim akisi ayri bir toplama adiminda tazelenir (KAP bildirim-sorgu-sonuc)."""
    try:
        with open("data/kap/kap-akisi.json", encoding="utf-8") as f:
            return json.load(f).get("hisseler", {})
    except Exception:
        return {}


def _kap_uyarlari_karti(kod, uyarlari):
    if not uyarlari:
        return ""
    ogeler = "".join(
        f"<li style='margin:5px 0'><span style='color:var(--muted); font-size:12px'>{html.escape(u['tarih'])}</span>"
        f" &mdash; {html.escape(u['baslik'])} "
        f"<a href='{html.escape(u['url'], quote=True)}' target='_blank' rel='noopener' style='font-size:12px'>&rarr;</a></li>"
        for u in uyarlari[:8])
    return (f"<div class='card' style='margin-top:14px'>"
            f"<h3 style='margin:0 0 8px'>&#128203; KAP Bildirimleri</h3>"
            f"<ul style='margin:0; padding-left:18px; font-size:13.5px'>{ogeler}</ul>"
            f"<p style='margin:8px 0 0; font-size:12.5px'>Tüm bildirimler: "
            f"<a href='https://www.kap.org.tr/' target='_blank' rel='noopener'>KAP &rarr;</a></p></div>")


def build_hisse_html(kod, satir, haberler, sirket_haberleri=None, kap_uyarlari=None):
    seri = _hisse_fiyat_seri(kod)
    grafik_karti = _interaktif_fiyat_grafigi(kod, seri)
    degisim = None
    if len(seri) >= 2:
        degisim = (seri[-1][1] / seri[0][1] - 1) * 100
    if sirket_haberleri:
        haber_ogeleri = "".join(
            f"<li style='margin:6px 0'><a href='{html.escape(h['link'], quote=True)}' target='_blank' rel='noopener'>{html.escape(h['baslik'])}</a>"
            f" <span style='color:var(--muted); font-size:12px'>&mdash; {html.escape(h['kaynak'])}"
            + (f" &middot; {datetime.fromtimestamp(h['ts'], zoneinfo.ZoneInfo('Europe/Istanbul')).strftime('%d.%m')}" if h.get("ts") else "")
            + "</span></li>"
            for h in sirket_haberleri[:6])
    else:
        haber_ogeleri = "".join(
            f"<li style='margin:6px 0'>{h.split(']', 1)[-1].strip()}"
            f"{' <span style=&quot;color:var(--muted)&quot;>[' + h[1:].split(']')[0] + ']</span>' if h.startswith('[') and ']' in h else ''}</li>"
            for h in haberler[:12]
        ) or "<li style='color:var(--muted)'>Son 7 günde bu hisseye dair başlık bulunamadı.</li>"
    teknik_ogeler = "".join(
        f"<tr><td>{etiket}</td><td><strong>{deger}</strong></td></tr>"
        for etiket, deger in [
            ("Genel", satir.get("genel", "—")),
            ("Kısa vade (EMA 5-8-13-21)", satir.get("kisa", "—")),
            ("Orta vade (EMA 34-55)", satir.get("orta", "—")),
            ("Uzun vade (EMA 89-144)", satir.get("uzun", "—")),
            ("Wave Trend", satir.get("wt", "—")),
            ("Kanal konumu", f"%{_ts0(satir.get('konum', 0))}"),
            ("Trend gücü (r)", f"{_ts(satir.get('r', 0))}"),
            ("Puan", satir.get("puan", "—")),
        ]
    )
    degisim_html = (
        f"<span class='{_renk(degisim)}' style='font-weight:700'>{_tyy1(degisim)} ({seri[0][0]}'ten beri)</span>"
        if degisim is not None else ""
    )
    # 2026-11-08 (ajan tazeliği): hero'daki fiyat tarihsizdi — ajan (ve Jina gibi
    # JS'siz okuyucular) sayfayı ne zaman çekse fiyatın hangi üretimden olduğunu
    # bilemiyordu; dil kopyaları i18n koşusuna kadar bayat kalınca ChatGPT'nin
    # yakaladığı TR(330)/EN(345,75) karışımı doğuyordu. Üretim damgası hem
    # hero'ya hem teknik kartına yazılır; canlı fiyat şeridi + ticker.json işaret edilir.
    _uretim = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M")
    _uretim_iso = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).isoformat(timespec="seconds")
    _veri_etiketi = (f"<span id='hf-veri' style='color:var(--muted); font-size:12px'>Veri: {_uretim} üretimi "
                     f"&middot; canlı fiyat: üstteki şerit ve <a href='/ticker.json'>ticker.json</a></span>")
    # 2026-11-08 (üç danışmanın ortak bulgusu): ajanın ilk ~200 token'da tek
    # cümlede fiyat+tarih+nitelik alması (alıntı cümlesi). Yanına finansal
    # JSON-LD: schema.org'da hisse fiyati için hazır tip yok; Offer/Product
    # uydurmak yerine Corporation + additionalProperty/PropertyValue dürüst ve
    # ayrıştırması kolay. ld+json blokları i18n tarafından çevrilmeden taşınır.
    _profil_ad = _kisa_unvan((_sirket_profilleri().get(kod) or {}).get("unvan") or kod)
    _alinti = (f"<p style='margin:10px 0 0; font-size:13.5px'>{kod} ({_profil_ad}) fiyatı "
               f"<strong>{_ts(satir.get('son', 0))} TL</strong> ({_tyy(satir.get('gunluk', 0))} günlük) — "
               f"{_uretim} TSİ üretimi. Bu değer sayfa üretim anındandır; gün içi en taze fiyat "
               f"üstteki şeritte, <a href='/api/fiyatlar'>/api/fiyatlar</a> ve "
               f"<a href='/ticker.json'>ticker.json</a> uçlarındadır.</p>")
    _ld = {
        "@context": "https://schema.org",
        "@type": "Corporation",
        "name": _profil_ad,
        "alternateName": kod,
        "tickerSymbol": kod,
        "url": f"{SITE_URL}hisse/{kod}",
        "additionalProperty": [
            {"@type": "PropertyValue", "name": "son fiyat",
             "value": round(float(satir.get("son") or 0), 2), "unitText": "TRY"},
            {"@type": "PropertyValue", "name": "günlük değişim",
             "value": round(float(satir.get("gunluk") or 0), 2), "unitText": "%"},
            {"@type": "PropertyValue", "name": "veri zamanı", "value": _uretim_iso},
            {"@type": "PropertyValue", "name": "veri kapsamı",
             "value": "sayfa üretim anı; gün içi canlı fiyat /api/fiyatlar ucundadır"},
        ],
    }
    icerik = f"""
<div class="hero">
<h1>{kod} <span style="font-size:16px; color:var(--muted)">{satir.get('sektor', '')}</span></h1>
<div class="meta"><span class="badge">{satir.get('genel', '—')}</span>
<span><strong id="hf-fiyat"><span id="hf-fiyat-sayi">{_ts(satir.get('son', 0))}</span> TL</strong></span>
<span class="{_renk(satir.get('gunluk', 0))}" id="hf-gunluk"><span id="hf-gunluk-sayi">{_tyy(satir.get('gunluk', 0))}</span> (günlük)</span>
{degisim_html}
{_veri_etiketi}</div>
</div>
{_alinti}
{grafik_karti}
{_sirket_profili_html(kod)}
{hisse_analiz.bilanco_tablosu_html(kod)}
{_temel_analiz_oto_html(kod)}
<div class="grid-iki">
{_degerleme_karti(kod, satir, seri)}
{_makro_duyarlilik_karti(kod)}
</div>
<div class="grid-iki">
<div class="card"><h3 style="margin:0 0 8px">Teknik Durum</h3>
<table style="font-size:13.5px">{teknik_ogeler}</table>
<p style="margin:8px 0 0; color:var(--muted); font-size:12px">EMA dizilimi + Wave Trend + 60 günlük regresyon kanalı. Veri: {_uretim} üretimi. Detay: <a href="../teknik-analiz.html">Teknik Tarama</a> &middot; <a href="../hisse/">Hisse merkezi</a></p></div>
<div class="card"><h3 style="margin:0 0 8px">Son 7 Gün Haberleri</h3>
<ul style="margin:0; padding-left:18px; font-size:13.5px">{haber_ogeleri}</ul>
<p style="margin:8px 0 0; font-size:12.5px"><a href="../sirket-haberleri.html#H-{kod}">Tüm şirket haberleri &rarr;</a></p></div>
</div>
{_kap_uyarlari_karti(kod, [u for u in (kap_uyarlari or []) if u.get('kaynak') == 'KAP'])}
{hisse_analiz.degerlendirmeler_html(kod)}
<div class="card" style="margin-top:14px">
<h3 style="margin:0 0 8px">{kod} konulu içerikler</h3>
<p style="margin:0"><a href="/ara?q={kod}">🔍 Sitede "{kod}" geçen tüm rapor bölümleri &rarr;</a></p>
<p style="margin:6px 0 0"><a href="../raporlar.html">Günlük rapor arşivi &rarr;</a></p>
<p style="margin:6px 0 0"><a href="../hisse/">📊 BIST 30 hisse merkezi — tüm hisseler, teknik sinyaller ve grafikler &rarr;</a></p>
</div>"""
    # 2026-11-08 (kullanıcı kararı): <title> şirket adını (unvan) taşır — GSC'de
    # "garanti bankası hisse" gibi ad-sorguları gerçek ve zayıf sıralıydı.
    # ≤60 kr guard: uzun unvanlarda (ör. TRMET) başlıkta yalnız kod kalır.
    _unvan = (_sirket_profilleri().get(kod) or {}).get("unvan") or ""
    _ad = (f"{kod} ({_unvan})" if _unvan and len(f"{kod} ({_unvan}) Hisse Yorumu ve Teknik Analizi") <= 60
           else kod)
    return _sayfa(
        f"{_ad} Hisse Yorumu ve Teknik Analizi", icerik, "hisseler", kok="../",
        yol=f"hisse/{kod}.html",
        aciklama=f"{_ad} ({satir.get('sektor', 'BIST 30')}) son fiyat, teknik sinyaller, 7 günlük haberleri ve rapor arşivinde geçen değerlendirmeler.",
        ld_ek=json.dumps(_ld, ensure_ascii=False),
    )


# ---------- SIRKET HABERLERI (Google News RSS, sirket basina) ----------
_HABER_GURULTU = re.compile(
    r"(günlük teknik analiz|teknik ve osilatör|teknik analiz|destek ve direnç|"
    r"destek-direnç|sinyal listesi|sinyalleri|osilatör|news by matriks|tradingview)",
    re.I)

# Spor gundemi sirket haberlerine siziyor: or. "Tüpraş" aramasi "Beşiktaş
# Tüpraş Stadyumu" haberlerini getiriyor. Basligi spor baglaminda olanlar
# sirket haberi sayilmaz (stadyum isim haklari, mac, derbi vb.).
_SPOR_HABER_DESENI = re.compile(
    r"\b(st(?:ad|at)\w*|be[şs]ikta[şs]\w*|galatasaray\w*|fenerbah[çc]e\w*|trabzonspor\w*|"
    r"ma[çc]\w*|derbi\w*|gol\w*|fikst[üu]r\w*|futbol\w*|trib[üu]n\w*|"
    r"teknik direkt[öo]r\w*|s[üu]per (?:lig|kupas)\w*|d[üu]nya kupas\w*|"
    r"t[üu]rkiye kupas\w*|uefa\w*|uel\b|champions league|europa league|"
    r"penalt[ıi]\w*|hakem\w*|spor toto|play-?off\w*|basket\w*|euroleague|"
    r"eurocup|saha\w*|[şs]ampiyon\w*|forma\w*|antren[öo]r\w*|voleybol\w*|"
    r"g[üu]re[şs]\w*|olimpiyat\w*|turnuva\w*|kadro\w*|hangi kanalda|"
    r"canl[ıi] izle\w*|ma[çc] saat\w*|transfermarkt|\btff\b|\bfifa\b)",
    re.I)


def _spor_haberi_mi(baslik):
    """Baslik spor gundemine mi ait — sirket haberleri icin eleme testi."""
    return bool(_SPOR_HABER_DESENI.search(baslik or ""))


# Sirket adi gecse bile sirketle ILGISIZ yasam/gundem haberleri (25.10
# kullanici bildirimi): olum haberi, cekilis sonuclari, voleybol ligi ve
# futbolcu gundemi, is ilani kalibi, magazin.
_ALAKASIZ_HABER_DESENI = re.compile(
    r"\b(vefat\w*|cenaze\w*|merhum\w*|ba[şs] sa[ğg]l[ıi]ğ[ıi]|"
    r"[çc]ekili[şs] sonu[çc]\w*|talihli\w*|"
    r"sultanlar lig\w*|arda g[üu]ler\w*|yi[ğg]itcan\w*|saybir\w*|"
    r"spor [öo]d[üu]l[üu]|kabin memuru al[ıi]m[ıi]|ba[şs]vuru [şs]artlar\w*|"
    r"magazin\w*|d[üu][ğg][üu]n\w*|n[ıi]kah\w*)",
    re.I)


def _alakasiz_haberi_mi(baslik):
    """Sirket adi gecse bile sirketle ilgisiz yasam/gundem haberi mi?"""
    return bool(_ALAKASIZ_HABER_DESENI.search(baslik or ""))



# Hisse kodlarinin gundelik kisaltmalari: basliklarda sirket adi yerine kisaltma
# kullanilabiliyor (or. 'THY ilk 5e girdi'). Tumu KUCUK harfle yazilir; kapi
# kelime siniri ile arar, boylece 'tav' -> 'tavsiye' gibi yanlis eslesme olmaz.
SIRKET_KISALTMALARI = {
    "THYAO": ["thy"],
    "KCHOL": ["koç"],
    "SAHOL": ["sabancı"],
    "ISCTR": ["iş bankası", "işbank"],
    "YKBNK": ["yapı kredi"],
    "AKBNK": ["akbank"],
    "GARAN": ["garanti bankası", "garanti bbva"],
    "VAKBN": ["vakıfbank"],
    "TUPRS": ["tüpraş"],
    "FROTO": ["ford otosan"],
    "TOASO": ["tofaş"],
    "TTKOM": ["türk telekom"],
    "TCELL": ["turkcell"],
    "MGROS": ["migros"],
    "PGSUS": ["pegasus"],
    "ASELS": ["aselsan"],
    "EREGL": ["ereğli demir", "erdeğli"],
    "PETKM": ["petkim"],
    "EKGYO": ["emlak konut"],
    "GUBRF": ["gübre fabrikaları"],
    "KRDMD": ["kardemir"],
    "SISE": ["şişecam"],
    "AEFES": ["anadolu efes"],
    "TRALT": ["türk altın"],
    "TAVHL": ["tav havaliman", "tav airport"],
    "TRMET": ["tr anadolu metal", "koza anadolu"],
}

def _sirket_adi_geciyor_mu(baslik, p, kod):
    """Baslikta sirketin adi geciyor mu? Ticker ile arama kisa kodlarin
    siradan kelimelerle cakismasina yol aciyor: or. SISE -> 'yagis ve sise
    dikkat' ya da ALTIN -> emtia haberleri. Bu yuzden baslikta sirket adi
    aranir; ticker yalnizca baslikta BUYUK harfle geciyorsa kabul edilir."""
    baslik = baslik or ""
    adaylar = []
    for anahtar in ("unvan", "sorgu"):
        deger = (p.get(anahtar) or "").strip()
        if deger:
            adaylar.append(deger)
    ilk = (p.get("sorgu") or p.get("unvan") or "").strip().split()
    if len(ilk) >= 2:
        adaylar.append(" ".join(ilk[:2]))
    adaylar += SIRKET_KISALTMALARI.get(kod or "", [])
    for aday in adaylar:
        aday = (aday or "").strip().lower()
        if aday and re.search(r"\b" + re.escape(aday) + r"\b", baslik.lower()):
            return True
    if kod and kod in baslik:  # KAP/bulten basliklari ticker'i buyuk harfle yazar
        return True
    return not adaylar  # profil yoksa eleme yapma

def _sirket_haberleri_cek(profiller):
    """Her BIST30 sirketi icin Google News RSS'ten son 7 gunun haberlerini
    ceker ve data/sirket-haberleri/<tarih>.json'a kaydeder. API anahtari
    gerekmez; bir sirketin akisi basarisizsa digerlerini engellemez."""
    try:
        import feedparser
        import urllib.parse
    except ImportError:
        logger.warning("[Sirket Haberi] feedparser kurulu degil; haber cekilmedi.")
        return []
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    kayitlar = []
    for kod, p in profiller.items():
        sorgu = p.get("sorgu") or p.get("unvan") or kod
        url = (f"https://news.google.com/rss/search?q={urllib.parse.quote_plus(sorgu)}"
               f"+OR+{kod}+when:7d&hl=tr&gl=TR&ceid=TR:tr")
        gorulen = set()
        adet = 0
        try:
            f = feedparser.parse(url)
            for e in f.entries:
                baslik = (e.title or "").strip()
                if not baslik or _HABER_GURULTU.search(baslik):
                    continue
                if _spor_haberi_mi(baslik) or _alakasiz_haberi_mi(baslik):
                    continue
                if not _sirket_adi_geciyor_mu(baslik, p, kod):
                    continue
                # 'Baslik - Kaynak' kalibindan kaynagi soy
                kaynak = baslik.rsplit(" - ", 1)[-1].strip()
                temiz = baslik.rsplit(" - ", 1)[0].strip()
                anahtar = re.sub(r"\W+", "", temiz.lower())[:60]
                if not temiz or anahtar in gorulen:
                    continue
                gorulen.add(anahtar)
                ts = int(time.mktime(e.published_parsed)) if hasattr(e, "published_parsed") else 0
                kayitlar.append({"kod": kod, "baslik": temiz, "kaynak": kaynak,
                                 "link": e.link, "ts": ts})
                adet += 1
                if adet >= 6:
                    break
        except Exception as e:
            logger.warning("[Sirket Haberi] %s akisi okunamadi: %s", kod, e)
        time.sleep(0.3)
    save_daily("sirket-haberleri", bugun, kayitlar)
    logger.info("[Sirket Haberi] %d sirket icin %d haber toplandi.",
                len({k['kod'] for k in kayitlar}), len(kayitlar))
    return kayitlar


def _sirket_haberleri_yukle():
    """Son sirket-haberleri kaydini {KOD: [haber, ...]} sozlugune cevirir
    (ts'ye gore yeni once, hisse basina en fazla 6)."""
    try:
        dosyalar = sorted(f for f in os.listdir("data/sirket-haberleri") if f.endswith(".json"))
        kayitlar = json.load(open(os.path.join("data/sirket-haberleri", dosyalar[-1]), encoding="utf-8"))
    except Exception:
        return {}
    harita = {}
    # Ayni haber birkac sirketin anahtar kelimesine birden uyanabiliyor
    # (or. 'Yapı Kredi ASELS ve BIMAS aldı' — 25.10 kullanici bildirimi):
    # haber yalnizca EN YENI eslesen sirkete konur, diger kartlardan dusurulur.
    gorulen = set()
    for k in sorted(kayitlar, key=lambda x: x.get("ts", 0), reverse=True):
        baslik = k.get("baslik", "")
        if _spor_haberi_mi(baslik) or _alakasiz_haberi_mi(baslik):
            continue
        anahtar = re.sub(r"\W+", "", baslik.lower())[:60]
        if not anahtar or anahtar in gorulen:
            continue
        gorulen.add(anahtar)
        harita.setdefault(k["kod"], []).append(k)
    return harita


def build_sirket_haberleri_html(haber_map, teknik_satirlar=None):
    """sirket-haberleri.html: 30 sirketin son 7 gun haberleri, sirket basina
    gruplanmis tek sayfa."""
    if teknik_satirlar:
        sira = [s["hisse"] for s in teknik_satirlar]
    else:
        sira = sorted(haber_map.keys())
    bolumler = []
    haberli = 0
    for kod in sira:
        ogeler = haber_map.get(kod, [])
        unvan = _sirket_profilleri().get(kod, {}).get("unvan", "")
        if ogeler:
            haberli += 1
            satirlar = "".join(
                f"<li style='margin:5px 0'><a href='{html.escape(h['link'], quote=True)}' target='_blank' rel='noopener'>{html.escape(h['baslik'])}</a>"
                f" <span style='color:var(--muted); font-size:12px'>— {html.escape(h['kaynak'])}</span></li>"
                for h in ogeler[:5])
            govde = f"<ul style='margin:4px 0 0; padding-left:18px; font-size:13.5px'>{satirlar}</ul>"
        else:
            govde = "<p style='color:var(--muted); font-size:13px; margin:4px 0 0'>Son 7 günde öne çıkan başlık yok.</p>"
        bolumler.append(
            f"<div class='card' id='H-{kod}' style='margin-bottom:12px; padding:12px 18px'>"
            f"<div style='display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:6px'>"
            f"<div><a href='hisse/{kod}.html' style='font-weight:700; font-size:15px'>{kod}</a>"
            f"<span style='color:var(--muted); font-size:12.5px'> · {unvan}</span></div>"
            f"<a href='hisse/{kod}.html' style='font-size:12.5px'>Hisse sayfası &rarr;</a>"
            f"</div>{govde}</div>")
    icerik = f"""
<div class="hero">
<h1>Şirket Haberleri</h1>
<p>BIST 30 şirketlerinin son 7 gündeki şirket özelinde başlıkları; {haberli} şirkette haber bulundu. Kaynaklara tıklayarak orijinal habere gidebilirsiniz.</p>
</div>
{''.join(bolumler)}"""
    return _sayfa("Şirket Haberleri", icerik, "sirkethaber",
                  aciklama="BIST 30 şirketlerinin son 7 gündeki şirket haberleri ve KAP gelişmeleri.",
                  yol="sirket-haberleri.html")


def hisse_seri_jsonlari_yaz(teknik_satirlar):
    """Her hisse icin /seri/<KOD>.json yazar — fiyat-canli.js'in "Günlük Teknik
    <KOD> – <Şirket> İncelemesi" bloğunun kaynağı (2026-11-11 kullanıcı kararı:
    dil hisse sayfalarında günlük kısa teknik inceleme; blok piyasa açılmadan
    üretilmiş kapanış serisinden hesaplanır ve gün boyu sabit kalır).

    Dosyalar KÖK seviyede /seri/ altında tutulur: dil ağaçlarına kopyalanmaz
    (i18n KOPYALAMA_DISLA "seri" girdisi), tüm diller aynı kaynağı çeker;
    "guncelleme" alanı günlük üretim saatini (08:30 koşusu) taşır ve sayfada
    başlığın yanında gösterilir. Sayfaya gömülü seriden BAĞIMSIZDIR — dil
    sayfalarındaki gömülü seri bayat olsa bile inceleme buradan doğru çıkar."""
    os.makedirs("seri", exist_ok=True)
    _profiller = _sirket_profilleri()
    damga = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M")
    yazilan = 0
    for s in teknik_satirlar:
        kod = s["hisse"]
        seri = _hisse_fiyat_seri(kod)
        if not seri:
            logger.warning("[Seri] %s: fiyat serisi bos, JSON yazilmadi.", kod)
            continue
        veri = {
            "kod": kod,
            "ad": (_kisa_unvan(_profiller[kod]["unvan"])
                   if _profiller.get(kod, {}).get("unvan") else kod),
            "guncelleme": damga,
            "t": [t for t, _ in seri],
            "f": [round(float(v), 4) for _, v in seri],
        }
        with open(os.path.join("seri", f"{kod}.json"), "w", encoding="utf-8") as f:
            json.dump(veri, f, ensure_ascii=False)
        yazilan += 1
    logger.info("[Seri] %d hisse icin /seri/<KOD>.json yazildi.", yazilan)


def hisse_sayfalari_yaz(teknik_satirlar):
    """BIST30 hisseleri icin hisse/<KOD>.html + hisse/index.html uretir."""
    if not teknik_satirlar:
        return
    os.makedirs("hisse", exist_ok=True)
    hisse_seri_jsonlari_yaz(teknik_satirlar)
    # FAVÖK/çarpan verisi (tek istek, 30 hisse). Hata olursa önceki dosya kullanılır.
    try:
        temel_veri_cek()
    except Exception:
        logger.warning("[Temel Veri] guncellenemedi; onceki veri kullanilacak.")
    haber_toplu = []
    try:
        for d in sorted(os.listdir("data/news"))[-7:]:
            with open(os.path.join("data/news", d), encoding="utf-8") as f:
                haber_toplu += json.load(f)
    except Exception:
        pass
    sirket_haber_map = _sirket_haberleri_yukle()
    kap_veri = _kap_uyarlari_yukle()
    for s in teknik_satirlar:
        kod = s["hisse"]
        haberler = [h for h in haber_toplu if kod.lower() in h.lower()
                    and not _spor_haberi_mi(h)]
        with open(os.path.join("hisse", f"{kod}.html"), "w", encoding="utf-8") as f:
            f.write(build_hisse_html(kod, s, haberler,
                                     sirket_haberleri=sirket_haber_map.get(kod, []),
                                     kap_uyarlari=kap_veri.get(kod, [])))
    # Yaz-sonrasi oz-denetim: grafik imzasi + gomulu serinin gecerliligi.
    for s in teknik_satirlar:
        kod = s["hisse"]
        try:
            with open(os.path.join("hisse", f"{kod}.html"), encoding="utf-8") as f:
                metin = f.read()
            m = re.search(r'<script type="application/json" id="fiyat-serisi">(.*?)</script>',
                          metin, re.S)
            if 'id="grafik-svg"' not in metin or not m:
                raise ValueError("grafik imzasi eksik")
            veri = json.loads(m.group(1))
            if len(veri["t"]) != len(veri["f"]) or len(veri["t"]) < 2:
                raise ValueError("seri tutarsiz")
        except Exception as e:
            logger.warning("[Hisseler] %s grafigi dogrulanamadi: %s", kod, e)
    kartlar = "".join(
        f'<a class="rcard" data-kod="{s["hisse"]}" href="{s["hisse"]}.html"><span class="date">{s["hisse"]}</span>'
        f'<span class="sub">{s.get("genel", "")} &bull; {_ts(s.get("son", 0))} TL</span>'
        f'<span class="sub {_renk(s.get("gunluk", 0))}">{_tyy(s.get("gunluk", 0))}</span></a>'
        for s in teknik_satirlar
    )
    icerik = f"""
<div class="hero">
<h1>BIST 30 Hisseleri</h1>
<p>Her hisse için güncel fiyat, teknik sinyal durumu, fiyat grafiği ve son 7 günün haberleri.</p>
</div>
<div id="isi-haritasi"></div>
<script src="isi-haritasi.js?v=9" defer></script>
<h2 class="section-title">Hisse Kartları</h2>
<div class="grid">{kartlar}</div>"""
    # DİKKAT: bu sayfa hisse/ alt klasorunde — kok="../" olmazsa CSS ve
    # nav linkleri kirilir (stilsiz 'bozuk' sayfa).
    with open(os.path.join("hisse", "index.html"), "w", encoding="utf-8") as f:
        f.write(_sayfa("BIST 30 Hisseleri", icerik, "hisseler", kok="../", yol="hisse/",
                       aciklama="BIST 30 şirketlerinin tamamı tek listede: güncel fiyat, "
                                "teknik durum, temel rasyolar, KAP bildirimleri ve son haberler."))
    logger.info("[Hisseler] %d hisse sayfasi uretildi.", len(teknik_satirlar))


def sinyal_karnesi_yaz(teknik_satirlar):
    """data/teknik gecmisindeki AL sinyallerini fiyatlara karsi test eder (basit
    backtest); sinyal-karnesi.html + sinyal-karnesi.json uretir.

    Yontem surumu 2 (2026-11-08): giris, sinyal gununu izleyen ilk islem gununun
    kapanisi (T+1); cikis, girden 5 islem gunu sonraki kapanis. Sinyal gun icinde
    yayimlandigindan (teknik-tarama, 30 dk) giris fiyati her kosulda sinyalden
    SONRA bilinen bir fiyattir; ileriye bakis (look-ahead) yok. Surum 1'de giris
    "sinyal gunu kapanisi" yaziyordu; oysa fiyat dosyasi etiketleri bir seans
    geriden geldiginden (data/prices/<d>.json = d-1 seans kapanisi) fiilen
    onceki gunun kapanisi aliniyordu.
    """
    try:
        t_dosyalar = sorted(f for f in os.listdir("data/teknik") if f.endswith(".json"))
    except OSError:
        t_dosyalar = []
    tarihler, veriler = _fiyat_gecmisi()

    def _is_gunu_etiket(t):
        try:
            return datetime.strptime(t, "%Y-%m-%d").weekday() < 5
        except ValueError:
            return False

    # Hafta sonu etiketli fiyat dosyalari (nadiren uretilen Cmt/Pazar force
    # kosulari) Cuma kapanisini tekrar eder ve pencereyi bozar → pencereden çıkar.
    _is_gunu = [(t, v) for t, v in zip(tarihler, veriler) if _is_gunu_etiket(t)]
    # Hafta ici TATIL etiketleri de ayni bozuklugu yapar: tatil sabahi kosan bot
    # son seans kapanisini o gunun etiketiyle tekrar yazar (ör. 2026-10-29
    # Cumhuriyet Bayrami — 10-29 VE 10-30 etiketleri 10-28 seansini tasir;
    # 10-30 dosyasi ustelik kismi olabilir). Önceki etiketin alt kümesi olup
    # değerleri birebir aynı olan etiket pencereden düşülür (fiyat vektörünün
    # tamamının gün üstü değişmez kalması pratikte imkânsızdır).
    _ayik = []
    for _t, _v in _is_gunu:
        _onceki = _ayik[-1][1] if _ayik else None
        if (_onceki is not None and len(_v) <= len(_onceki)
                and all(_onceki.get(_k) == _d for _k, _d in _v.items())):
            continue
        _ayik.append((_t, _v))
    tarihler = [t for t, _ in _ayik]
    veriler = [v for _, v in _ayik]
    kayitlar = []
    for td in t_dosyalar:
        try:
            with open(os.path.join("data/teknik", td), encoding="utf-8") as f:
                gunun_satirlari = json.load(f)
        except Exception:
            continue
        d = td[:-5]
        if d not in tarihler:
            continue
        d_idx = tarihler.index(d)
        # Etiket kaymasi: d_idx+1 etiketi d SEANSININ kapanisini tasir; T+1 seans
        # kapanisi d_idx+2 etiketindedir. Cikis: girden 5 seans sonra → d_idx+7.
        if d_idx + 7 >= len(tarihler):
            continue  # giris/cikis penceresi henuz dolmadi
        giris_t = tarihler[d_idx + 2]
        cikis_t = tarihler[d_idx + 7]
        giris_veri = veriler[d_idx + 2]
        cikis_veri = veriler[d_idx + 7]
        # Piyasa bazı: aynı pencerede evrenin (fiyat dosyasındaki tüm hisseler)
        # eşit ağırlıklı getirisi; sinyalin alpha'sı buna karşı ölçülür (18.10 onay).
        # Kısmi fiyat dosyası (ör. 2026-11-06, 6 hisse) sahte evren üretmesin:
        # en az 20 üye şartı.
        evren_ciftler = []
        for _kod, _g in giris_veri.items():
            _c = cikis_veri.get(_kod)
            try:
                if _g and _c:
                    evren_ciftler.append((float(_c) / float(_g) - 1) * 100)
            except (TypeError, ValueError):
                continue
        evren = sum(evren_ciftler) / len(evren_ciftler) if len(evren_ciftler) >= 20 else None
        for s in gunun_satirlari:
            if s.get("genel") != "AL":
                continue
            kod = s.get("hisse")
            if kod in KARA_LISTE:
                continue  # DSTKF (Tera) vakasi: kara listedeki kagit karnede gosterilmez (17.10 kullanici talebi)
            giris = giris_veri.get(kod)
            cikis = cikis_veri.get(kod)
            # Eksik fiyat (kısmi dosya, pencerede sepette olmayan kağıt) → tahminle
            # doldurma; kayıt atlanır. Eski s.get("son") yedeği sinyal günü
            # kapanışıydı; T+1 semantiğini bozduğu için kaldırıldı (sürüm 2).
            if not giris or not cikis:
                continue
            getiri = (float(cikis) / float(giris) - 1) * 100
            kayitlar.append({
                "tarih": d, "hisse": kod, "giris_t": giris_t,
                "giris": float(giris), "cikis": float(cikis),
                "cikis_t": cikis_t, "getiri": getiri, "evren": evren,
                "fark": (getiri - evren) if evren is not None else None,
            })
    if not kayitlar:
        logger.info("[Karne] backtest icin yeterli gecmis yok; sayfa yazilmadi.")
        return
    n_kayit = len(kayitlar)
    getiriler = sorted(k["getiri"] for k in kayitlar)
    ort = sum(getiriler) / n_kayit
    medyan = (getiriler[n_kayit // 2] if n_kayit % 2
              else (getiriler[n_kayit // 2 - 1] + getiriler[n_kayit // 2]) / 2.0)
    isabet = sum(1 for k in kayitlar if k["getiri"] > 0) / n_kayit * 100
    # Masraf senaryosu: giris+cikis komisyon ve BSMV toplam ~%0,10 (varsayim).
    # Not: BIST hisselerinde kazanc stopaji su an yok; masraf buyuk olcude
    # araci kurum komisyonudur. Gercek oran araci kuruma gore degisir.
    ISLEM_MALIYETI = 0.10
    net_ort = ort - ISLEM_MALIYETI
    net_isabet = sum(1 for k in kayitlar if k["getiri"] - ISLEM_MALIYETI > 0) / n_kayit * 100
    # Profit factor: brüt kazanç toplamı / |brüt kayıp toplamı|; hiç kayıp yoksa
    # tanımsızdır (None → sayfada ve JSON'da "—"/null).
    kazanc_top = sum(g for g in getiriler if g > 0)
    kayip_top = sum(g for g in getiriler if g < 0)
    profit_factor = (kazanc_top / abs(kayip_top)) if kayip_top else None
    # Piyasa bazı özeti: evrenle aynı pencerelerde kıyas (alpha) (18.10 onay).
    evrenli = [k for k in kayitlar if k["evren"] is not None]
    evren_ort = (sum(k["evren"] for k in evrenli) / len(evrenli)) if evrenli else None
    alpha_ort = (ort - evren_ort) if evren_ort is not None else None
    yenen = sum(1 for k in evrenli if k["fark"] > 0)
    if evren_ort is not None and abs(evren_ort) < 0.005:
        evren_ort = 0.0  # "-0,00" gorunumunu engelle
    if alpha_ort is not None and abs(alpha_ort) < 0.005:
        alpha_ort = 0.0
    if evren_ort is not None:
        if abs(alpha_ort) < 0.005:  # sifir alpha: isaretsiz ve notr goster
            alpha_goster, alpha_sinif = "0,00", ""
        else:
            alpha_goster, alpha_sinif = _ty(alpha_ort), _renk(alpha_ort)
        kiyas_paragraf = (
            f'<p style="margin:6px 0 0">Aynı sinyal günlerinde eşit ağırlıklı BIST 30 sepeti ortalama '
            f'<strong class="{_renk(evren_ort)}">{_tyy(evren_ort)}</strong> hareket etti; sinyallerin fazlası '
            f'(alpha) <strong class="{alpha_sinif}">{alpha_goster} puan</strong> — '
            f'{len(evrenli)} sinyalin <strong>{yenen}</strong> tanesi evreni yendi.</p>'
        )
    else:
        kiyas_paragraf = ""
    en_iyi = sorted(kayitlar, key=lambda k: k["getiri"], reverse=True)[:3]
    en_kotu = sorted(kayitlar, key=lambda k: k["getiri"])[:3]

    def _mini_liste(liste):
        def _tr_tarih(iso):
            parcalar = iso.split("-")
            return ".".join(reversed(parcalar)) if len(parcalar) == 3 else iso

        return "".join(
            f"<div style='margin:8px 0'>"
            f"<div style='display:flex; justify-content:space-between; align-items:baseline; gap:8px'>"
            f"<strong>{k['hisse']}</strong>"
            f"<span class='{_renk(k['getiri'])}' style='font-weight:700; white-space:nowrap'>{_tyy(k['getiri'])}</span></div>"
            f"<div style='color:var(--muted); font-size:12px'>Sinyal: {_tr_tarih(k['tarih'])}</div></div>"
            for k in liste
        )

    def _kiyas_hucre(v, kalin=False):
        if v is None:
            return '<td style="color:var(--muted)">—</td>'
        if abs(v) < 0.005:  # sifir: isaretsiz ve notr goster
            return '<td style="color:var(--muted)">0,00%</td>'
        stil = " style='font-weight:700'" if kalin else ""
        return f"<td class='{_renk(v)}'{stil}>{_tyy(v)}</td>"

    tablo = "".join(
        f"<tr><td>{k['tarih']}</td><td><strong>{k['hisse']}</strong></td>"
        f"<td>{_ts(k['giris'])} TL</td><td>{_ts(k['cikis'])} TL</td><td>{k['cikis_t']}</td>"
        f"<td class='{_renk(k['getiri'])}' style='font-weight:700'>{_tyy(k['getiri'])}</td>"
        f"{_kiyas_hucre(k['evren'])}{_kiyas_hucre(k['fark'], kalin=True)}</tr>"
        for k in sorted(kayitlar, key=lambda k: k["tarih"], reverse=True)[:15]
    )
    pf_goster = (f"{profit_factor:.2f}".replace(".", ",")
                 if profit_factor is not None else "—")
    icerik = f"""
<div class="hero">
<h1>Sinyal Karnesi</h1>
<p>Teknik taramanın verdiği <strong>AL</strong> sinyallerini fiyata karşı test ediyoruz: sinyal gününü izleyen ilk
işlem gününün kapanışından alıp <strong>5 işlem günü sonra</strong> kapanışta satmış olsaydık sonuç —
<strong>N={n_kayit}</strong> sinyal, ortalama <strong class="{_renk(ort)}">{_tyy(ort)}</strong> (brüt),
medyan <strong class="{_renk(medyan)}">{_tyy(medyan)}</strong>, isabet oranı <strong>{_ts0(isabet)}%</strong>,
profit factor <strong>{pf_goster}</strong>.
Komisyon+BSMV masrafı (~%0,10) sonrası: ortalama <strong class="{_renk(net_ort)}">{_tyy(net_ort)}</strong>,
isabet <strong>{_ts0(net_isabet)}%</strong> (varsayımsal masraf senaryosu; gerçek oran aracı kuruma göre değişir).
(Geçmiş performans gelecek getirinin garantisi değildir; örneklem küçük olduğundan oranlar oynaktır.)</p>
{kiyas_paragraf}
<p style="margin:0; color:var(--muted); font-size:12.5px">Son denetim: {_tr_tarih(datetime.now(
    zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d"))} {datetime.now(
    zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%H:%M")} TSİ — {n_kayit} AL sinyali
yeniden test edildi. Yöntem sürümü: 2 — giriş, sinyal gününü izleyen ilk işlem günü kapanışıdır
(sürüm 1'de giriş "sinyal günü kapanışı"ydı; iki sürümün sayıları karşılaştırılamaz).
Ham veri: <a href="sinyal-karnesi.json">sinyal-karnesi.json</a>. Tablo yalnızca yeni bir sinyal
penceresini doldurduğunda değişir; gün içinde değişmemesi "denetlenmedi" anlamına gelmez.</p>
</div>
<div class="grid">
<div class="card"><h3 style="margin:0 0 8px">🏆 En iyi 3</h3>{_mini_liste(en_iyi)}</div>
<div class="card"><h3 style="margin:0 0 8px">📉 En kötü 3</h3>{_mini_liste(en_kotu)}</div>
</div>
<h2 class="section-title">Son 15 Sinyal</h2>
<div class="card" style="padding:8px 24px 16px"><div class="tbl-wrap"><table>
<tr><th>Sinyal Günü</th><th>Hisse</th><th>Giriş (T+1)</th><th>Çıkış</th><th>Çıkış Günü</th><th>Getiri</th><th>Evren</th><th>Fark</th></tr>
{tablo}
</table></div></div>
<p style="color:var(--muted); font-size:12.5px">Yöntem (sürüm 2): genel sinyali "AL" olan her hisse için giriş fiyatı
<strong>sinyal gününü izleyen ilk işlem gününün kapanışıdır</strong> (sinyal gün içinde yayımlandığından giriş fiyatı
daima sinyalden sonra bilinir); çıkış, girişten 5 işlem günü sonraki kapanıştır. <strong>Evren</strong> sütunu aynı
tarih aralığında fiyat dosyasındaki tüm hisselerin (en az 20 üye) eşit ağırlıklı ortalamasıdır; <strong>Fark</strong>
(alpha) sinyal getirisinin evrenden fazlasıdır — sinyal evreni yendiyse pozitiftir. Sinyaller yatırım tavsiyesi değildir.</p>"""
    with open("sinyal-karnesi.html", "w", encoding="utf-8") as f:
        f.write(_sayfa("Sinyal Karnesi — AL Sinyalleri Backtest", icerik, "karne",
                       yol="sinyal-karnesi.html",
                       aciklama="Sinyal karnesi: geçmiş AL sinyallerinin gerçekleşen getirisi, "
                                "isabet oranı, profit factor ve evren karşılaştırması — ham veriyle."))
    # Makine-okunur tam kopya: HTML son 15 kaydı gösterir; JSON tüm kayıtları,
    # yöntem sürümünü ve kuralları taşır (ajanlar için; llms.txt'te belgeli).
    _tz_k = zoneinfo.ZoneInfo("Europe/Istanbul")
    karne_json = {
        "guncelleme": datetime.now(_tz_k).strftime("%Y-%m-%d %H:%M"),
        "guncelleme_iso": datetime.now(_tz_k).isoformat(timespec="seconds"),
        "yontem_surumu": 2,
        "giris_kurali": "sinyal gününü izleyen ilk işlem gününün kapanışı (T+1)",
        "cikis_kurali": "girişten 5 işlem günü sonraki kapanış",
        "maliyet_varsayimi": {"ad": "giriş+çıkış komisyon ve BSMV", "puan": ISLEM_MALIYETI,
                              "birim": "yüzde puan"},
        "ozet": {
            "n": n_kayit,
            "ortalama_getiri_yuzde": round(ort, 2),
            "medyan_getiri_yuzde": round(medyan, 2),
            "isabet_yuzde": round(isabet, 1),
            "net_ortalama_yuzde": round(net_ort, 2),
            "net_isabet_yuzde": round(net_isabet, 1),
            "profit_factor": round(profit_factor, 2) if profit_factor is not None else None,
            "evren_ortalama_yuzde": round(evren_ort, 2) if evren_ort is not None else None,
            "alpha_puan": round(alpha_ort, 2) if alpha_ort is not None else None,
            "evreni_yenen": yenen,
        },
        "kayitlar": [
            {"tarih": k["tarih"], "hisse": k["hisse"], "giris_t": k["giris_t"],
             "giris": k["giris"], "cikis_t": k["cikis_t"], "cikis": k["cikis"],
             "getiri": round(k["getiri"], 2),
             "evren": round(k["evren"], 2) if k["evren"] is not None else None,
             "fark": round(k["fark"], 2) if k["fark"] is not None else None}
            for k in sorted(kayitlar, key=lambda k: k["tarih"], reverse=True)
        ],
    }
    with open("sinyal-karnesi.json", "w", encoding="utf-8") as f:
        json.dump(karne_json, f, ensure_ascii=False)
    logger.info("[Karne] %d AL sinyali test edildi; sayfa + JSON uretildi.", n_kayit)


def haberler_yaz(gun=14):
    """data/news gecmisinden haber arsivi sayfasi uretir."""
    try:
        dosyalar = sorted(os.listdir("data/news"))[-gun:][::-1]
    except OSError:
        dosyalar = []
    bolumler = []
    toplam = 0
    for d in dosyalar:
        try:
            with open(os.path.join("data/news", d), encoding="utf-8") as f:
                liste = json.load(f)
        except Exception:
            continue
        if not liste:
            continue
        # Gündem/magazin gurultusu render asamasinda da ele (eski veriler de temiz)
        liste = [h for h in liste
                 if not any(k.lower() in h.lower() for k in FINANS_DISI_KELIMELER)]
        if not liste:
            continue
        toplam += len(liste)
        ogeler = "".join(f"<li style='margin:5px 0'>{html.escape(h)}</li>" for h in liste)
        bolumler.append(
            f"<h2 class='section-title'>{_tr_tarih(d[:-5])}</h2>"
            f"<div class='card'><ul style='margin:0; padding-left:20px; font-size:13.5px'>{ogeler}</ul></div>"
        )
    govde = "".join(bolumler) or '<p style="color:var(--muted)">Haber arşivi henüz oluşmadı.</p>'
    icerik = f"""
<div class="hero">
<h1>Haber Arşivi</h1>
<p>RSS akışlarından toplanan günlük BIST ve makro haber başlıkları — son {len(dosyalar)} gün, toplam {toplam} başlık.</p>
</div>
{govde}"""
    with open("haberler.html", "w", encoding="utf-8") as f:
        f.write(_sayfa("Haber Arşivi", icerik, "haberler", yol="haberler.html",
                       aciklama="BIST 30 ve piyasa gündemine dair son 14 günün haber başlıkları; kaynak kuruluş ve zaman damgasıyla haber arşivi."))
    logger.info("[Haberler] %d gundelik arsiv yazildi.", len(dosyalar))


def _ara_sayfasi_yaz():
    """Site ici arama sonuclari sayfasi (ara.html; temiz URL /ara).

    Iki katmanli arama: BIRINCIL katman anlam-duzeyi (embedding/pgvector)
    aramadir — istemci, ayni-kokenli /api/ara vekil fonksiyonunu cagirir
    (functions/api/ara.js), o da arka uca POST eder; sonuclarin URL'leri
    kendi sayfalarimiza cevrilmis gelir. YEDEK katman site-arama.json
    uzerinden sayfa-basligi aramasidir; arka uc yanit vermez veya bos
    donerse devreye girer (fail-open). Eslesen terimler <mark> ile
    vurgulanir. Sorgulu URL'ler taranabilir icerik olmadigindan noindex'tir;
    sitemap ve site-arama.json'a eklenmez; dil kopyasi da uretilmez
    (i18n HARIC_DOSYALAR). Hisse sayfalarindaki "Sitede KOD gecen tum rapor
    bolumleri" baglantisi bu sayfaya yonlenir. Navigasyonda yer almaz;
    kesif yolu her sayfadaki arama kutusudur."""
    icerik = """
<div class="hero">
<h1>Site Arama</h1>
<div class="meta"><span>Rapor arşivinde anlam düzeyinde akıllı arama (embedding) + sayfa dizini araması — eşleşen terimler vurgulanır</span></div>
</div>
<div class="card" style="padding:16px">
  <div style="display:flex; gap:8px; flex-wrap:wrap">
    <input type="text" id="ara-giris" placeholder="Soru, hisse kodu veya konu ara&hellip;" style="flex:1; min-width:200px; padding:8px 12px; border:1px solid var(--line); border-radius:6px; font-size:14px; background:var(--card); color:var(--ink)" onkeypress="if(event.key === 'Enter') araTum()">
    <button onclick="araTum()" style="background:#0f766e; color:white; border:none; padding:8px 16px; border-radius:4px; cursor:pointer; font-weight:600">Ara</button>
  </div>
  <div style="margin-top:8px; font-size:12.5px; color:#64748b">Örnek sorular:
    <button onclick="ornekBak(this)" class="ornek-soru" style="border:none; background:none; color:#0f766e; cursor:pointer; font-size:12.5px; text-decoration:underline; padding:0">TCMB faiz kararı sonrası banka yorumları</button> ·
    <button onclick="ornekBak(this)" class="ornek-soru" style="border:none; background:none; color:#0f766e; cursor:pointer; font-size:12.5px; text-decoration:underline; padding:0">RSI aşırı alım sinyali veren hisseler</button> ·
    <button onclick="ornekBak(this)" class="ornek-soru" style="border:none; background:none; color:#0f766e; cursor:pointer; font-size:12.5px; text-decoration:underline; padding:0">TUPRS bilanço ve temettü gelişmeleri</button>
  </div>
  <div id="ara-sonuc" style="margin-top:14px"></div>
</div>
<div class="card" style="padding:16px; margin-top:14px">
  <h2 style="margin:0 0 6px; font-size:16px">🤖 Asistana sor</h2>
  <p style="margin:0 0 10px; font-size:12.5px; color:#64748b">Rapor arşivi ve güncel hisse verilerine dayanarak yanıtlar; kaynak sayfaları gösterir, sayıları kaynaklarına karşı doğrular. Yatırım tavsiyesi değildir.</p>
  <div style="display:flex; gap:8px; flex-wrap:wrap">
    <input type="text" id="asistan-giris" placeholder="Örn. GARAN bu hafta nasıl? / temettü nedir? / RSI aşırı alım hangi hisselerde?" style="flex:1; min-width:200px; padding:8px 12px; border:1px solid var(--line); border-radius:6px; font-size:14px; background:var(--card); color:var(--ink)" onkeypress="if(event.key === 'Enter') asistanSor()">
    <button onclick="asistanSor()" style="background:#1d4ed8; color:white; border:none; padding:8px 16px; border-radius:4px; cursor:pointer; font-weight:600">Sor</button>
  </div>
  <div id="asistan-cikti" style="margin-top:12px"></div>
</div>
<script>
function _kacHtml(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }
window.asistanSor = function() {
  var g = document.getElementById('asistan-giris');
  var k = document.getElementById('asistan-cikti');
  var s = (g.value || '').trim();
  if (!s) { k.innerHTML = '<p style="color:#64748b; font-size:13px">Önce bir soru yazın.</p>'; return; }
  k.innerHTML = '<p style="color:#94a3b8; font-size:13px">🤖 Düşünüyor&hellip; (kaynaklar taranıyor, 10-30 saniye sürebilir)</p>';
  fetch('/api/asistan', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ soru: s }) })
    .then(function(r) { return r.json().then(function(j) { return { kod: r.status, j: j }; }); })
    .then(function(o) {
      if (o.kod !== 200 || !o.j.cevap) {
        k.innerHTML = '<p style="color:#b91c1c; font-size:13px">' + _kacHtml(o.j.hata || 'Asistan şu anda yanıt vermedi; biraz sonra deneyin.') + '</p>';
        return;
      }
      var h = '<div style="border-top:1px solid var(--line); padding-top:10px; white-space:pre-wrap; font-size:14px; line-height:1.6">' + _kacHtml(o.j.cevap) + '</div>';
      if (o.j.uyari) h += '<p style="color:#b45309; font-size:12.5px; margin-top:8px">' + _kacHtml(o.j.uyari) + '</p>';
      var kay = o.j.kaynaklar || [];
      if (kay.length) {
        h += '<p style="margin-top:8px; font-size:12.5px">Kaynaklar: ';
        kay.forEach(function(kk, i) {
          h += (i ? ' &middot; ' : '') + '<a href="' + _kacHtml(kk.url || '') + '">' + _kacHtml(kk.baslik || '') + '</a>';
        });
        h += '</p>';
      }
      k.innerHTML = h;
    })
    .catch(function() {
      k.innerHTML = '<p style="color:#b91c1c; font-size:13px">Asistan şu anda yanıt vermedi; biraz sonra deneyin.</p>';
    });
};
</script>
<script>
(function() {
  var INDEKS = null;

  function normalize(s) {
    var harita = { 'ı': 'i', 'İ': 'i', 'I': 'i', 'ğ': 'g', 'Ğ': 'g', 'ü': 'u', 'Ü': 'u',
                   'ş': 's', 'Ş': 's', 'ö': 'o', 'Ö': 'o', 'ç': 'c', 'Ç': 'c',
                   'â': 'a', 'î': 'i', 'û': 'u' };
    s = String(s).toLowerCase().replace(/\\u0307/g, '');
    return s.replace(/[ıİIğĞüÜşŞöÖçÇâîû]/g, function(h) { return harita[h] || h; });
  }

  function kac(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;'); }

  function kacKez(haystack, needle) {
    if (!needle) return 0;
    var sayi = 0, i = 0, h = normalize(haystack), n = normalize(needle);
    while ((i = h.indexOf(n, i)) !== -1) { sayi++; i += n.length; }
    return sayi;
  }

  function vurgula(metin, terimler) {
    var h = normalize(metin);
    if (h.length !== metin.length) return null;
    var aralik = [];
    terimler.forEach(function(t) {
      var n = normalize(t);
      if (!n) return;
      var i = 0;
      while ((i = h.indexOf(n, i)) !== -1) { aralik.push([i, i + n.length]); i += n.length; }
    });
    if (!aralik.length) return null;
    aralik.sort(function(a, b) { return a[0] - b[0]; });
    var birlesik = [];
    aralik.forEach(function(r) {
      var son = birlesik[birlesik.length - 1];
      if (son && r[0] <= son[1]) son[1] = Math.max(son[1], r[1]);
      else birlesik.push(r.slice());
    });
    var cikti = '', pos = 0;
    birlesik.forEach(function(r) {
      cikti += kac(metin.slice(pos, r[0])) + '<mark>' + kac(metin.slice(r[0], r[1])) + '</mark>';
      pos = r[1];
    });
    return cikti + kac(metin.slice(pos));
  }

  function indeksYukle() {
    if (INDEKS) return Promise.resolve(INDEKS);
    return fetch('site-arama.json?t=' + Date.now())
      .then(function(r) { return r.json(); })
      .then(function(d) { INDEKS = d; return d; });
  }

  function dizinSonuclari(indeks, q) {
    var terimler = q.split(/\\s+/).filter(Boolean);
    return (indeks.sayfalar || []).map(function(s) {
      var puan = 0;
      terimler.forEach(function(t) {
        puan += kacKez(s.b, t) * 8 + kacKez(s.t, t);
        if (kacKez(s.b, t) > 0 && (s.u + '').indexOf('hisse/') === 0) puan += 60;
      });
      return { s: s, puan: puan };
    }).filter(function(x) { return x.puan > 0; })
      .sort(function(a, b) { return b.puan - a.puan; });
  }

  function yerelHtml(liste, terimler, tam) {
    var cikti = '';
    liste.forEach(function(x) {
      var vBaslik = vurgula(x.s.b, terimler);
      var kesit = tam ? x.s.t.slice(0, 200) : x.s.t.slice(0, 110);
      var vKesit = vurgula(kesit, terimler);
      cikti += '<div style="margin:0 0 ' + (tam ? '14px' : '6px') + '"><a href="' + x.s.u + '" style="font-weight:600; font-size:' + (tam ? '15px' : '13.5px') + '">' + (vBaslik || kac(x.s.b)) + '</a>' +
               '<div style="color:#64748b; font-size:' + (tam ? '13px' : '12px') + '">' + (vKesit || kac(kesit)) + '&hellip;</div></div>';
    });
    return cikti;
  }

  var KAYNAK_AD = { 'gunluk-rapor': 'Günlük Rapor', 'derin-analiz': 'Derin Analiz', 'makro-analiz': 'Makro Analiz', 'haftasonu': 'Hafta Sonu', 'egitim': 'Eğitim', 'sozluk': 'Sözlük', 'terimler': 'Terimler', 'muhasebe-terimleri': 'Muhasebe Terimleri', 'muhasebe-terimleri-grup': 'Muhasebe Terimleri', 'hisse-detay': 'Hisse Detay', 'temettu': 'Temettü' };

  function semantikHtml(sonuc, q, genisletilen) {
    var terimler = q.split(/\\s+/).filter(Boolean);
    var cikti = '<h2 style="margin:14px 0 8px; font-size:16px">&#129504; Anlam düzeyinde ' + sonuc.length + ' sonuç</h2>';
    if (genisletilen && genisletilen.length) {
      cikti += '<p style="color:#0f766e; font-size:12px; margin:0 0 10px">Arama şununla genişletildi: ' + kac(genisletilen.join(' · ')) + '</p>';
    }
    var gruplar = [];
    sonuc.forEach(function(x) { var k = x.kaynak || ''; if (gruplar.indexOf(k) === -1) gruplar.push(k); });
    if (gruplar.length > 1) {
      cikti += '<div id="ara-cipler" style="margin:0 0 12px">';
      cikti += '<button type="button" data-k="" class="ara-cip" style="border:1px solid #0f766e; border-radius:999px; padding:3px 10px; font-size:12px; background:#f8fafc; cursor:pointer; margin:0 6px 6px 0">Tümü (' + sonuc.length + ')</button>';
      gruplar.forEach(function(k) {
        var adet = sonuc.filter(function(x) { return (x.kaynak || '') === k; }).length;
        cikti += '<button type="button" data-k="' + kac(k) + '" class="ara-cip" style="border:1px solid #cbd5e1; border-radius:999px; padding:3px 10px; font-size:12px; background:#f8fafc; cursor:pointer; margin:0 6px 6px 0">' + kac(KAYNAK_AD[k] || k) + ' (' + adet + ')</button>';
      });
      cikti += '</div>';
    }
    sonuc.forEach(function(x, i) {
      var yuzde = (typeof x.gosterim === 'number') ? x.gosterim : Math.round(100 * (x.benzerlik || 0));
      var rozet = KAYNAK_AD[x.kaynak] || x.kaynak || '';
      var baslik = (x.tarih || '') + ' — ' + (x.baslik || '');
      var kesit = (x.icerik || '').slice(0, 300);
      var vBaslik = vurgula(baslik, terimler);
      var vKesit = vurgula(kesit, terimler);
      var bolumSatiri = x.bolum ? '<div style="color:#94a3b8; font-size:12px">' + kac(x.bolum) + '</div>' : '';
      cikti += '<div class="ara-sem" data-kaynak="' + kac(x.kaynak || '') + '" data-sira="' + i + '" style="margin:0 0 16px">' +
        '<div style="color:#0f766e; font-size:12.5px; font-weight:600">%' + yuzde + ' benzerlik' + (rozet ? ' · ' + kac(rozet) : '') + '</div>' +
        '<a href="' + kac(x.url || '') + '" style="font-weight:600; font-size:15px">' + (vBaslik || kac(baslik)) + '</a>' +
        bolumSatiri +
        '<div style="color:#64748b; font-size:13px; margin-top:2px">' + (vKesit || kac(kesit)) + ((x.icerik || '').length > 300 ? '&hellip;' : '') + '</div></div>';
    });
    return cikti;
  }

  window.araSuzBagla = function() {
    document.querySelectorAll('#ara-cipler .ara-cip').forEach(function(b) {
      b.addEventListener('click', function() {
        var k = b.getAttribute('data-k') || '';
        document.querySelectorAll('#ara-cipler .ara-cip').forEach(function(o) { o.style.opacity = (o === b) ? '1' : '0.55'; });
        document.querySelectorAll('.ara-sem').forEach(function(d) {
          d.style.display = (!k || d.getAttribute('data-kaynak') === k) ? '' : 'none';
        });
      });
    });
  };

  window.araTikBagla = function(kayit) {
    if (!kayit) return;
    document.querySelectorAll('.ara-sem').forEach(function(d) {
      var a = d.querySelector('a');
      if (!a) return;
      a.addEventListener('click', function() {
        try {
          navigator.sendBeacon('/api/ara-tik', new Blob([JSON.stringify({ kayit: kayit, sira: parseInt(d.getAttribute('data-sira') || '0', 10), url: a.getAttribute('href') || '' })], { type: 'application/json' }));
        } catch (e) {}
      });
    });
  };

  window.ornekBak = function(btn) {
    document.getElementById('ara-giris').value = btn.textContent;
    window.araTum();
  };

  window.araTum = function() {
    var giris = document.getElementById('ara-giris');
    var kutu = document.getElementById('ara-sonuc');
    var q = (giris.value || '').trim();
    if (!q) { kutu.innerHTML = '<p style="color:#64748b; font-size:14px">Arama yapmak için bir terim veya soru yazın.</p>'; return; }
    kutu.innerHTML = '<p style="color:#94a3b8; font-size:14px">Aranıyor&hellip;</p>';
    var semantik = null;
    var genisletilen = [];
    var kayitKimligi = null;
    fetch('/api/ara', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ q: q }) })
      .then(function(r) { if (!r.ok) throw 0; return r.json(); })
      .then(function(v) { semantik = v.sonuc || []; genisletilen = v.genisletilen || []; kayitKimligi = v.kayit || null; return indeksYukle(); })
      .catch(function() { semantik = null; return indeksYukle(); })
      .then(function(indeks) {
        var terimler = q.split(/\\s+/).filter(Boolean);
        var yerel = dizinSonuclari(indeks, q);
        var cikti = '<p style="color:#64748b; font-size:13px">Aranan: <strong>' + kac(q) + '</strong></p>';
        if (semantik && semantik.length) {
          cikti += semantikHtml(semantik, q, genisletilen);
          if (yerel.length) {
            cikti += '<h2 style="margin:18px 0 8px; font-size:15px; color:#475569">Sayfa başlığı eşleşmeleri</h2>' + yerelHtml(yerel.slice(0, 8), terimler, false);
          }
        } else if (semantik && !semantik.length) {
          cikti += '<p style="color:#64748b; font-size:14px">Anlam araması sonuç vermedi; sayfa dizininde aranıyor&hellip;</p>' + yerelHtml(yerel.slice(0, 50), terimler, true);
        } else {
          cikti += '<p style="color:#b45309; font-size:13px">Akıllı arama şu anda yanıt vermedi; sayfa dizini araması gösteriliyor.</p>' + yerelHtml(yerel.slice(0, 50), terimler, true);
        }
        kutu.innerHTML = cikti;
        if (semantik && semantik.length) { window.araSuzBagla(); window.araTikBagla(kayitKimligi); }
      });
  };

  var ilk = new URLSearchParams(location.search).get('q');
  if (ilk) { document.getElementById('ara-giris').value = ilk; window.araTum(); }
})();
</script>
"""
    dosya = _sayfa("Site Arama", icerik, "",
                   aciklama="Site içinde hisse kodu, konu ve tarih araması; eşleşen terimler vurgulanır.",
                   yol="ara.html", robots="noindex, follow")
    with open("ara.html", "w", encoding="utf-8") as f:
        f.write(dosya)


def sozluk_yaz():
    """data/sozluk.json iceriginden aramali sozluk sayfasi uretir.
    2026-11-04 (ajan-okunurluk, Faz 2): terim adlari strong yerine gercek h3;
    harf h2'leri eklendi — chunk sinirlari belirginlesti. sozlukSuz artik bos
    kalan harf basliklarini da gizler (terimSuz'un h2 mantigi)."""
    try:
        with open("data/sozluk.json", encoding="utf-8") as f:
            terimler = json.load(f)
    except Exception:
        terimler = []
    harfa_gore = {}
    for t in sorted(terimler, key=lambda x: x["terim"].casefold()):
        harf = terim_gruplari.terim_bas_harf("tr", t["terim"]) or (t["terim"][:1].upper() or "#")
        harfa_gore.setdefault(harf, []).append(t)
    ogeler = ""
    for harf in sorted(harfa_gore):
        ogeler += f"<h2 class='section-title'>{harf}</h2>"
        ogeler += "".join(
            f"<div class='card sozluk-oge' data-terim='{t['terim'].lower()}' style='margin:10px 0'>"
            f"<h3 style='margin:0; font-size:16px; font-weight:700; color:var(--accent)'>{t['terim']}</h3>"
            f"<p style='margin:6px 0 0; font-size:14px'>{t['aciklama']}</p></div>"
            for t in harfa_gore[harf]
        )
    icerik = f"""
<div class="hero">
<h1>Borsa Sözlüğü</h1>
<p>Borsa Okulu derslerinde geçen temel kavramlar — arayarak süzgeçleyebilirsin.
Ekonomi ve finansın tam sözlüğü için <a href="terimler.html">Terimler ve Tanımlar</a> sayfasına bak.</p>
</div>
<div class="arama-form" style="margin:14px 0">
<input type="text" id="sozluk-ara" placeholder="Terim ara: RSI, temettü, kaldıraç..." onkeyup="sozlukSuz()" style="flex:1; padding:10px 14px; border:1px solid var(--line); border-radius:10px; background:var(--card); color:var(--ink)">
</div>
<div id="sozluk-liste">{ogeler}</div>
<script>
function sozlukSuz() {{
  var q = (document.getElementById('sozluk-ara').value || '').toLowerCase();
  document.querySelectorAll('#sozluk-liste .sozluk-oge').forEach(function(el) {{
    el.style.display = el.getAttribute('data-terim').indexOf(q) !== -1 ? '' : 'none';
  }});
  document.querySelectorAll('#sozluk-liste h2').forEach(function(h) {{
    var gorunur = 0, kardes = h.nextElementSibling;
    while (kardes && kardes.tagName !== 'H2') {{
      if (kardes.classList && kardes.classList.contains('sozluk-oge') && kardes.style.display !== 'none') gorunur++;
      kardes = kardes.nextElementSibling;
    }}
    h.style.display = gorunur ? '' : 'none';
  }});
}}
</script>"""
    with open("sozluk.html", "w", encoding="utf-8") as f:
        f.write(_sayfa("Borsa Sözlüğü", icerik, "sozluk", yol="sozluk.html",
                       aciklama="Temel borsa ve finans kavramlarının sade tanımları: emir tipleri, göstergeler, endeksler ve piyasa mekanizması."))
    logger.info("[Sozluk] %d terim yazildi.", len(terimler))


# ---------- TERIMLER VE TANIMLAR (finetune sozlugunden uretilen tam sozluk) ----------


def _terim_yukle():
    """data/terimler/*.jsonl dosyalarini birlestirip yayina hazir hale getirir.

    Temizlikler: ders kitabi kalintisi '[Bölüm: ...]' etiketlerinin atilmasi,
    satir sonlarinin/bosluklarin duzlestirilmesi, ayni terimin (buyuk/kucuk
    harf farkinca) tek kayitta birlestirilmesi (kaynaklar birlestirilir).
    Donus: terim sozlukleri listesi, Turkce alfabetik sirali."""
    kayitlar = []
    for ad in ("tr_terim_temiz.jsonl", "tr_terim_finans_ek.jsonl"):
        yol = os.path.join("data", "terimler", ad)
        try:
            with open(yol, encoding="utf-8") as f:
                for satir in f:
                    satir = satir.strip()
                    if not satir:
                        continue
                    try:
                        kayitlar.append(json.loads(satir))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    birlesik = {}
    for k in kayitlar:
        terim = re.sub(r"\s+", " ", (k.get("terim_tr") or "").strip())
        tanim = re.sub(r"\s*\[B[oö]l[uü]m:[^\]]*\]", "", k.get("tanim") or "")
        tanim = re.sub(r"\s+", " ", tanim).strip()
        if not terim or len(tanim) < 20:
            continue
        if tanim[:1].islower():
            tanim = tanim[:1].upper() + tanim[1:]
        anahtar = terim.casefold()
        if anahtar in birlesik:
            eski = birlesik[anahtar]
            if k.get("kaynak") and k["kaynak"] not in eski["kaynak"]:
                eski["kaynak"] += " + " + k["kaynak"]
            if len(tanim) > len(eski["tanim"]):
                eski["tanim"] = tanim
            if not eski["en"] and k.get("terim_en"):
                eski["en"] = k["terim_en"].strip()
            continue
        birlesik[anahtar] = {
            "terim": terim,
            "en": (k.get("terim_en") or "").strip(),
            "tanim": tanim,
            "kaynak": (k.get("kaynak") or "").strip(),
        }
    sonuc = sorted(birlesik.values(), key=lambda x: x["terim"].casefold())

    # IFRS sozlugunden cikarilan zenginlestirme (EN tanim + ornek cumle);
    # terim_zenginlestir.py ciktisi. Dosya yoksa sessizce atlanir.
    zengin_yol = os.path.join("data", "terimler", "zengin.jsonl")
    try:
        with open(zengin_yol, encoding="utf-8") as f:
            zenginler = {json.loads(s)["terim"].casefold(): json.loads(s)
                         for s in f if s.strip()}
        for v in sonuc:
            z = zenginler.get(v["terim"].casefold())
            if z:
                v["en_tanim"] = z.get("en_tanim", "")
                v["ornek"] = z.get("ornek", "")
                v["ornek_en"] = z.get("ornek_en", "")
    except OSError:
        pass
    return sonuc


def _ifrs_yukle():
    """data/terimler/muhasebe-terimleri.csv (autoclaw IFRS sozluguki; muhasebenews.com
    kaynagi) okur. Donus: {'en', 'tr', 'en_tanim', 'ornek', 'ornek_en', 'bolum'}
    listesi, EN terime gore alfabetik. Dosya yoksa bos liste doner.

    Ayrica konumsal hizali EN/DE/ZH/RU dosyalari (muhasebe-en.csv, muhasebe-de.csv,
    muhasebe-zh.csv, muhasebe-ru.jsonl; orijinal CSV satir sirasiyla) varsa her
    kayda 'en2' (taze EN tanim), 'de', 'ru', 'zh' tanimlarini ekler."""
    yol = os.path.join("data", "terimler", "muhasebe-terimleri.csv")

    # Konumsal dil dosyalari: orijinal CSV satir sirasiyla hizalidir.
    dil_verisi = {"en2": [], "de": [], "ru": [], "zh": []}
    try:
        import csv as _csv
        with open(os.path.join("data", "terimler", "muhasebe-en.csv"),
                  encoding="utf-8-sig", newline="") as f:
            dil_verisi["en2"] = [re.sub(r"\s+", " ", (r.get("definition") or "").strip())
                                 for r in _csv.DictReader(f)]
    except OSError:
        pass
    try:
        import csv as _csv
        with open(os.path.join("data", "terimler", "muhasebe-de.csv"),
                  encoding="utf-8-sig", newline="") as f:
            dil_verisi["de"] = [re.sub(r"\s+", " ", (r.get("Almanca_Tanim") or "").strip())
                                for r in _csv.DictReader(f)]
    except OSError:
        pass
    try:
        import csv as _csv
        with open(os.path.join("data", "terimler", "muhasebe-zh.csv"),
                  encoding="utf-8-sig", newline="") as f:
            dil_verisi["zh"] = [re.sub(r"\s+", " ", (r.get("定义") or "").strip())
                                for r in _csv.DictReader(f)]
    except OSError:
        pass
    try:
        with open(os.path.join("data", "terimler", "muhasebe-ru.jsonl"),
                  encoding="utf-8") as f:
            ru = [None] * 2000
            for satir in f:
                satir = satir.strip()
                if not satir:
                    continue
                try:
                    r = json.loads(satir)
                    ru[r["i"]] = re.sub(r"\s+", " ", (r.get("def") or "").strip())
                except (json.JSONDecodeError, KeyError):
                    continue
            dil_verisi["ru"] = ru
    except OSError:
        pass

    kayitlar, gorulen = [], set()
    try:
        import csv as _csv
        with open(yol, encoding="utf-8-sig", newline="") as f:
            for satir_no, satir in enumerate(_csv.DictReader(f)):
                en = re.sub(r"\s+", " ", (satir.get("Ingilizce_Terim") or "").strip())
                tr = re.sub(r"\s+", " ", (satir.get("Turkce_Anlami") or "").strip())
                if not en or not tr:
                    continue
                anahtar = en.casefold()
                if anahtar in gorulen:
                    continue
                gorulen.add(anahtar)
                kayit = {
                    "en": en, "tr": tr,
                    "en_tanim": re.sub(r"\s+", " ", (satir.get("Ingilizce_Tanim") or "").strip()),
                    "ornek": re.sub(r"\s+", " ", (satir.get("Ornek_Turkce") or "").strip()),
                    "ornek_en": re.sub(r"\s+", " ", (satir.get("Ornek_Ingilizce") or "").strip()),
                    "bolum": (satir.get("Bolum") or "").strip()[:1].upper(),
                }
                for dil, liste in dil_verisi.items():
                    if satir_no < len(liste) and liste[satir_no]:
                        kayit[dil] = liste[satir_no]
                kayitlar.append(kayit)
    except OSError:
        return []
    return sorted(kayitlar, key=lambda x: x["en"].casefold())


def terimler_yaz():
    """Terimler ve Tanımlar (genel ekonomi) + Muhasebe Terimleri (IFRS): her set
    kendi tek sayfasinda, sozluk.html gibi aramali kart listesi. Bireysel terim
    sayfasi uretilmez; icerik statik oldugundan yalnizca degisen dosyalar yeniden
    yazilir (gunluk commit gurultusu olusmasin)."""
    # Kopyalama caydirici: terim kartlarinda metin secimi kapali; yine de
    # kopyalanan uzun metne otomatik kaynak atfi eklenir. Not: tekniktir ve
    # kararl kullanici/scrapertan korunmaz; amacli aceleci kopyalama engeli.
    koruma = """
<style>.hero, .terim-oge {-webkit-user-select:none; -moz-user-select:none; user-select:none;}</style>
<script>
document.addEventListener('contextmenu', function(e) {
  if (e.target.closest && e.target.closest('.terim-oge')) e.preventDefault();
});
document.addEventListener('copy', function(e) {
  var s = (window.getSelection ? String(window.getSelection()) : '') || '';
  if (s.length > 60 && e.clipboardData) {
    e.clipboardData.setData('text/plain', s +
      '\\n\\nKaynak: BIST 30 Gunluk Raporlar - Terimler ve Tanimlar\\n' + location.href);
    e.preventDefault();
  }
});
</script>"""

    def _yaz(yol, icerik):
        try:
            with open(yol, encoding="utf-8") as f:
                if f.read() == icerik:
                    return False
        except OSError:
            pass
        with open(yol, "w", encoding="utf-8") as f:
            f.write(icerik)
        return True

    def _arama_js(liste_id, input_id):
        """Arama suzgeci: kartlarda GORUNEN metne (textContent) gore arar.
        data-ara ozniteligi terk edildi: i18n cevirisinde ozellikler cevrilmedigi
        icin cevrilmis dil sayfalarinda data-ara aramasi bayat/TR kaliyordu;
        textContent aramasi her dilde aynen calisir."""
        return f"""
<script>
function terimSuz() {{
  var q = (document.getElementById('{input_id}').value || '').toLocaleLowerCase('tr');
  document.querySelectorAll('#{liste_id} .terim-oge').forEach(function(el) {{
    el.style.display = el.textContent.toLocaleLowerCase('tr').indexOf(q) !== -1 ? '' : 'none';
  }});
  document.querySelectorAll('#{liste_id} h2').forEach(function(h) {{
    var gorunur = 0, kardes = h.nextElementSibling;
    while (kardes && kardes.tagName !== 'H2') {{
      if (kardes.classList && kardes.classList.contains('terim-oge') && kardes.style.display !== 'none') gorunur++;
      kardes = kardes.nextElementSibling;
    }}
    h.style.display = gorunur ? '' : 'none';
  }});
}}
</script>"""

    def _kart(govde, anahtar):
        anahtar = anahtar.casefold().replace("'", "").replace('"', "")
        return f"<div class='card terim-oge' data-ara='{anahtar}' style='margin:10px 0; padding:12px 16px'>{govde}</div>"

    # --- 1) Terimler ve Tanımlar (genel ekonomi sözlüğü) ---
    # 2026-10-27 kullanıcı kararı: 1 MB'lık tek sayfa harf-grubu sayfalarına
    # bölünür — hub (terimler.html: tanıtım + grup çubuğu + aramalı terim adı
    # indisi) + terimler/<slug>.html (tablo: terim_gruplari.py). Kart anchor
    # id'leri TR veri sırasından üretilir; i18n çevirisi id'ye dokunmaz, dil
    # hub'ı ile dil grup sayfaları aynı id'lerle bağlanır. Dil versiyonlarının
    # YENİDEN harflendirilmesi (çevrilmiş terim, çevrilmiş dilin alfabesine
    # göre gruba girer) i18n.py terimler_gruplari_yeniden_dagit'ta yapılır.
    veri = _terim_yukle()
    if veri:
        gruplar = terim_gruplari.gruplar("tr")

        def _grubu(v):
            return terim_gruplari.terim_grup_slug("tr", v["terim"])

        def _kart_html(i, v):
            # 2026-11-04: terim adi strong yerine gercek h3 (ajan-okunur;
            # h2 harf basliginin altinda dogru hiyerarsi, gorunum inline
            # stillerle korunur).
            govde = (f"<h3 style='margin:0 0 2px; font-size:16px; font-weight:700; color:var(--accent)'>"
                     f"{v['terim']}"
                     + (f" <span style='color:var(--muted); font-size:13px; font-weight:400'>{v['en']}</span>" if v["en"] else "")
                     + "</h3>"
                     + f"<p style='margin:6px 0 0; font-size:14px'>{v['tanim']}</p>")
            if v.get("ornek"):
                govde += (f"<p style='margin:6px 0 0; font-size:13.5px; font-style:italic'>Örnek: {v['ornek']}"
                          + (f" <span style='color:var(--muted)'>({v['ornek_en']})</span>" if v.get("ornek_en") else "")
                          + "</p>")
            if v.get("en_tanim"):
                govde += (f"<p style='margin:6px 0 0; font-size:13px; color:var(--muted)'>"
                          f"İngilizce tanım: {v['en_tanim']}</p>")
            return (f"<div class='card terim-oge' id='t{i}' "
                    f"style='margin:10px 0; padding:12px 16px'>{govde}</div>")

        def _grub_cubugu(aktif_slug, on_ek="terimler/"):
            # on_ek: hub kokte durur ("terimler/"); grup sayfalari terimler/
            # klasorunde oldugundan kendi iclerinde "../terimler/" girmeli,
            # yoksa cift onek (/terimler/terimler/...) ve kirik link olur.
            parcalar = []
            for g in gruplar:
                still = ("background:var(--accent); color:#fff; border-color:var(--accent)"
                         if g["slug"] == aktif_slug else "background:var(--card)")
                parcalar.append(
                    f"<a href='{on_ek}{g['slug']}.html' style='display:inline-block; margin:2px 6px 2px 0; "
                    f"padding:4px 10px; border:1px solid var(--line); border-radius:8px; {still}; "
                    f"text-decoration:none'>{g['etiket']}</a>")
            return " ".join(parcalar)

        # --- hub: terimler.html ---
        indis = " ".join(
            f"<a href='terimler/{_grubu(v)}.html#t{i}' style='overflow-wrap:anywhere'>{v['terim']}</a>"
            for i, v in enumerate(veri))
        icerik = f"""
<div class="hero">
<h1>Terimler ve Tanımlar</h1>
<p>Ekonomi, finans ve borsa terminolojisinin {len(veri)} terimlik referans sözlüğü; tanımlar TCMB,
Rekabet Kurumu, Kalkınma Ajansları ve iktisat sözlükleri gibi resmî kaynaklardan derlenmiştir.
Terimler harf gruplarına bölünmüş {len(gruplar)} sayfada; alttaki kutuya terim adı yazın,
sonuç listeden terime tıklayınca tanıma gidin. Temel kavramlar için <a href="sozluk.html">Borsa Sözlüğü</a>'ne,
muhasebe terminolojisi için <a href="muhasebe-terimleri.html">Muhasebe Terimleri</a> sayfasına bakabilirsin.</p>
<p class="terim-grup-cubugu" style="margin:10px 0 0">{_grub_cubugu(None)}</p>
</div>
<div class="arama-form" style="margin:14px 0">
<input type="text" id="terim-ara" placeholder="Terim ara: enflasyon, temettü, zorunlu karşılık..." onkeyup="terimIndisSuz()"
 style="width:100%; padding:10px 14px; border:1px solid var(--line); border-radius:10px; background:var(--card); color:var(--ink)">
</div>
<div id="terim-liste">
<p style="color:var(--muted); font-size:13px">{len(veri)} terim, harfine göre grup sayfalarında:</p>
<p id="terim-indeks" style="line-height:2.1">{indis}</p>
</div>
<p style="color:var(--muted); font-size:12.5px">Tanımlar ilgili kurumların kamuya açık sözlüklerinden alıntılanmıştır;
yatırım tavsiyesi değildir.</p>
<script>
function terimIndisSuz() {{
  var q = (document.getElementById('terim-ara').value || '').toLocaleLowerCase('tr');
  document.querySelectorAll('#terim-indeks a').forEach(function(a) {{
    a.style.display = a.textContent.toLocaleLowerCase('tr').indexOf(q) !== -1 ? 'inline' : 'none';
  }});
}}
</script>
{koruma}"""
        _yaz("terimler.html", _sayfa(
            "Terimler ve Tanımlar", icerik, "terimler",
            aciklama=f"{len(veri)} terimlik ekonomi, finans ve borsa terimleri sözlüğü, harf gruplarına bölünmüş sayfalarda: "
                     "TCMB, Rekabet Kurumu ve yatırım sözlüklerinden kaynaklı tanımlar.",
            yol="terimler.html"))
        logger.info("[Terimler] hub yazildi: %d terim indisi, %d grup.", len(veri), len(gruplar))

        # --- harf-grup sayfaları: terimler/<slug>.html ---
        os.makedirs("terimler", exist_ok=True)
        gruba_gore = {}
        for i, v in enumerate(veri):
            gruba_gore.setdefault(_grubu(v), []).append((i, v))
        grup_sayisi = 0
        for g in gruplar:
            uye = gruba_gore.get(g["slug"], [])
            if not uye:
                continue  # boş grup sayfası üretilmez (URL tabloda olsa da)
            kartlar, son_harf = "", None
            for i, v in uye:  # veri sırası = TR alfabetik
                harf = terim_gruplari.terim_bas_harf("tr", v["terim"]) or g["etiket"][:1]
                if harf != son_harf:
                    kartlar += f"<h2 class='section-title'>{harf}</h2>"
                    son_harf = harf
                kartlar += _kart_html(i, v)
            icerik = f"""
<div class="hero">
<h1>Terimler ve Tanımlar</h1>
<p>Ekonomi, finans ve borsa terminolojisi sözlüğünün <strong>{g['etiket']}</strong> grubu.
Tanımlar TCMB, Rekabet Kurumu ve iktisat sözlükleri gibi resmî kaynaklardan derlenmiştir.
Diğer harf grupları:</p>
<p class="terim-grup-cubugu" style="margin:10px 0 0">{_grub_cubugu(g['slug'], "../terimler/")}</p>
</div>
<div class="arama-form" style="margin:14px 0">
<input type="text" id="terim-ara" placeholder="Bu grupta ara..." onkeyup="terimSuz()"
 style="width:100%; padding:10px 14px; border:1px solid var(--line); border-radius:10px; background:var(--card); color:var(--ink)">
</div>
<div id="terim-liste">{kartlar}</div>
<p style="color:var(--muted); font-size:12.5px">Tanımlar ilgili kurumların kamuya açık sözlüklerinden alıntılanmıştır;
yatırım tavsiyesi değildir.</p>
{_arama_js('terim-liste', 'terim-ara')}
{koruma}"""
            _yaz(f"terimler/{g['slug']}.html", _sayfa(
                f"Terimler ve Tanımlar: {g['etiket']}", icerik, "terimler",
                aciklama=f"{len(uye)} terimlik {g['etiket']} grubu ekonomi ve finans sözlüğü: "
                         "TCMB, Rekabet Kurumu ve yatırım sözlüklerinden kaynaklı tanımlar.",
                kok="../",
                yol=f"terimler/{g['slug']}.html"))
            grup_sayisi += 1
        logger.info("[Terimler] %d harf-grup sayfasi yazildi.", grup_sayisi)

    # --- 2) Muhasebe Terimleri (IFRS sozluguki; 5 dilli tanim kutulari) ---
    ifrs = _ifrs_yukle()
    if ifrs:
        # Kaynak verideki bilinen yazim hatalari yalnizca GORUNTULEMEDE duzeltilir.
        _yazim_duzelt = [("A mounts", "Amounts"), ("orbusinesses", "or businesses"),
                         (" ıssues", " issues"), ("ıncome", "income")]

        def _duzelt(metin):
            for eski, yeni_ in _yazim_duzelt:
                metin = metin.replace(eski, yeni_)
            return metin

        # 2026-11-04 (architect REVISE, kullanici onayli): 2,16 MB'lik tek sayfa
        # harf-grup sayfalarina bolundu — terimler kalibi (2026-10-27 karari):
        # hub (muhasebe-terimleri.html: tanitim + grup cubugu + aramali terim
        # adi indisi) + muhasebe-terimleri/<harf>.html (kartlar). Kart capalari
        # ayni global sirayla (#t<i>) uretilir. Terim adlari artik gercek h3
        # (ajan-okunur; chunk sinirlari kart basliginda). Dil sayfalari
        # muhasebe_diller ile veriden uretilmeye devam eder; yeni klasor i18n
        # cevirisi disindadir (i18n.py muhasebe-terimleri/ onek muafiyeti).
        def _harf_slug(h):
            return h if (h and h != "#") else "diger"

        def _harf_etiket(h):
            return h if (h and h != "#") else "Diğer"

        harfa_gore = {}
        for i, v in enumerate(ifrs):
            harfa_gore.setdefault(v["bolum"] or "#", []).append((i, v))
        dolu_harfler = sorted(harfa_gore)

        def _harf_cubugu(aktif, on_ek="muhasebe-terimleri/"):
            parcalar = []
            for h in dolu_harfler:
                stil = ("background:var(--accent); color:#fff; border-color:var(--accent)"
                        if h == aktif else "background:var(--card)")
                et = _harf_etiket(h)
                parcalar.append(
                    f"<a href='{on_ek}{_harf_slug(h)}.html' style='display:inline-block; margin:2px 6px 2px 0; "
                    f"padding:4px 10px; border:1px solid var(--line); border-radius:8px; {stil}; "
                    f"text-decoration:none'>{et}</a>")
            return " ".join(parcalar)

        def _ifrs_kart_html(i, v):
            en_gor = _duzelt(v["en"])
            tanim_en = v.get("en2") or v["en_tanim"]
            govde = (f"<h3 style='margin:0 0 2px; font-size:16px; font-weight:700; color:var(--accent)'>"
                     f"{en_gor} <span style='color:var(--muted); font-size:13px; font-weight:400'>{v['tr']}</span></h3>"
                     f"<p style='margin:6px 0 0; font-size:14px'>{tanim_en}</p>")
            if v["ornek"]:
                govde += (f"<p style='margin:6px 0 0; font-size:13.5px; font-style:italic'>Örnek: {v['ornek']}"
                          + (f" <span style='color:var(--muted)'>({v['ornek_en']})</span>" if v.get("ornek_en") else "")
                          + "</p>")
            # Diger dillerdeki tanimlar (kaynak: denetlenmis autoclaw setleri).
            # 25.10'da agirlik nedeniyle cikarilmisti; kullanici karariyla
            # GERI getirildi — icerik silinmez, ayri sayfaya tasınmaz.
            for dil_kod, dil_etiket in (("de", "DE"), ("ru", "RU"), ("zh", "中文")):
                if v.get(dil_kod):
                    govde += (f"<p style='margin:6px 0 0; font-size:13px; color:var(--muted)'>"
                              f"{dil_etiket}: {v[dil_kod]}</p>")
            return (f"<div class='card terim-oge' id='t{i}' "
                    f"style='margin:10px 0; padding:12px 16px'>{govde}</div>")

        # --- hub: muhasebe-terimleri.html ---
        indis = " ".join(
            f"<a href='muhasebe-terimleri/{_harf_slug(v['bolum'] or '#')}.html#t{i}' "
            f"style='overflow-wrap:anywhere'>{_duzelt(v['en'])}</a>"
            for i, v in enumerate(ifrs))
        icerik = f"""
<div class="hero">
<h1>Muhasebe Terimleri</h1>
<p>{len(ifrs)} terimlik muhasebe ve finansal raporlama sözlüğü; tanımlar İngilizce,
terim karşılıkları ve örnek cümleler Türkçedir; Almanca, Rusça ve Çince tanımlar da
her kartta yer alır. Terimler harf gruplarına bölünmüş {len(dolu_harfler)} sayfada;
alttaki kutuya terim adı yazın, listeden terime tıklayınca tanıma gidin. Genel ekonomi
terimleri için <a href="terimler.html">Terimler ve Tanımlar</a> sayfasına bakabilirsin.</p>
<p class="terim-grup-cubugu" style="margin:10px 0 0">{_harf_cubugu(None)}</p>
</div>
<div class="arama-form" style="margin:14px 0">
<input type="text" id="muhasebe-indeks-ara" placeholder="Terim ara: amortisman, şerefiye, goodwill..." onkeyup="muhasebeIndisSuz()"
 style="width:100%; padding:10px 14px; border:1px solid var(--line); border-radius:10px; background:var(--card); color:var(--ink)">
</div>
<h2 class='section-title'>Terim dizini</h2>
<p id="muhasebe-indeks-liste" style="line-height:2.1">{indis}</p>
<p style="color:var(--muted); font-size:12.5px">Tanımlar kamuya açık IFRS sözlüğünden alıntılanmıştır;
yatırım tavsiyesi değildir.</p>
<script>
function muhasebeIndisSuz() {{
  var q = (document.getElementById('muhasebe-indeks-ara').value || '').toLocaleLowerCase('tr');
  document.querySelectorAll('#muhasebe-indeks-liste a').forEach(function(a) {{
    a.style.display = a.textContent.toLocaleLowerCase('tr').indexOf(q) !== -1 ? 'inline' : 'none';
  }});
}}
</script>
{koruma}"""
        _yaz("muhasebe-terimleri.html", _sayfa(
            "Muhasebe Terimleri Sözlüğü — İngilizce-Türkçe", icerik, "muhasebe",
            aciklama=f"{len(ifrs)} terimlik IFRS muhasebe terimleri sözlüğü, harf gruplarına bölünmüş "
                     "sayfalarda: İngilizce tanım, Türkçe karşılık ve örnek cümlelerle.",
            yol="muhasebe-terimleri.html"))
        logger.info("[Terimler] Muhasebe hub yazildi: %d terim indisi, %d harf grubu.",
                    len(ifrs), len(dolu_harfler))

        # --- harf-grup sayfaları: muhasebe-terimleri/<harf>.html ---
        os.makedirs("muhasebe-terimleri", exist_ok=True)
        grup_sayisi = 0
        for h in dolu_harfler:
            uye = harfa_gore[h]
            et = _harf_etiket(h)
            kartlar = "".join(_ifrs_kart_html(i, v) for i, v in uye)
            icerik = f"""
<div class="hero">
<h1>Muhasebe Terimleri: {et}</h1>
<p>IFRS muhasebe ve finansal raporlama sözlüğünün <strong>{et}</strong> grubu
({len(uye)} terim); tanımlar İngilizce, terim karşılıkları ve örnek cümleler
Türkçedir; Almanca, Rusça ve Çince tanımlar da her kartta yer alır. Diğer harf grupları:</p>
<p class="terim-grup-cubugu" style="margin:10px 0 0">{_harf_cubugu(h, "../muhasebe-terimleri/")}</p>
</div>
<div class="arama-form" style="margin:14px 0">
<input type="text" id="muhasebe-ara" placeholder="Bu grupta ara..." onkeyup="terimSuz()"
 style="width:100%; padding:10px 14px; border:1px solid var(--line); border-radius:10px; background:var(--card); color:var(--ink)">
</div>
<div id="muhasebe-liste">
<h2 class='section-title'>{et} grubu terimleri</h2>
{kartlar}
</div>
<p style="color:var(--muted); font-size:12.5px">Tanımlar kamuya açık IFRS sözlüğünden alıntılanmıştır;
yatırım tavsiyesi değildir.</p>
{_arama_js('muhasebe-liste', 'muhasebe-ara')}
{koruma}"""
            _yaz(f"muhasebe-terimleri/{_harf_slug(h)}.html", _sayfa(
                f"Muhasebe Terimleri: {et}", icerik, "muhasebe",
                aciklama=f"{len(uye)} terimlik {et} grubu IFRS muhasebe terimleri sözlüğü: "
                         "İngilizce tanım, Türkçe karşılık ve örnek cümlelerle.",
                kok="../",
                yol=f"muhasebe-terimleri/{_harf_slug(h)}.html"))
            grup_sayisi += 1
        logger.info("[Terimler] %d muhasebe harf-grup sayfasi yazildi.", grup_sayisi)

        # --- 2b) Muhasebe Terimleri: DIL SAYFALARI (ceviri degil, veri tabanli) ---
        # /en /de /ru /zh surumleri kendi dil verisinden uretilir (muhasebe-en.csv,
        # muhasebe-de.csv, muhasebe-zh.csv, muhasebe-ru.jsonl). Makine cevirisi bu
        # sayfalar icin kapali (i18n.py GENERASYON_HARIC); sitemap dil alternatifleri
        # i18n tarafinda eklenir.
        try:
            import muhasebe_diller
            muhasebe_diller.yaz()
            logger.info("[Terimler] Muhasebe dil sayfalari (en/de/ru/zh) guncellendi.")
        except Exception:
            logger.exception("[Terimler] Muhasebe dil sayfalari uretilemedi.")


VARSAYILAN_ENFLASYON = 0.32  # TUIK verisi hic alinamazsa kullanilan yedek


def enflasyon_cek():
    """Son yayinlanan TUIK TUFE yillik degisimini TradingView ekonomik takvim
    ucundan ceker (TR 'Inflation Rate YoY' olayinin 'actual' alani TUIK
    verisidir). data/enflasyon.json'a cache'lenir; erisilemezse onceki cache,
    o da yoksa varsayilan oran kullanilir. Donus: (oran, aciklama) | (None, '')."""
    import urllib.request
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    frm = (datetime.now(tz) - timedelta(days=50)).strftime("%Y-%m-%d")
    url = (f"https://economic-calendar.tradingview.com/events"
           f"?from={frm}T00%3A00%3A00.000Z&to={bugun}T23%3A59%3A59.000Z&countries=TR")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Origin": "https://www.tradingview.com"})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.load(r)
        olaylar = d.get("result")
        if isinstance(olaylar, dict):
            olaylar = olaylar.get("events", [])
        adaylar = [e for e in olaylar
                   if "inflation rate yoy" in str(e.get("title", "")).lower()
                   and e.get("actual") not in (None, "", 0)]
        if adaylar:
            son = max(adaylar, key=lambda e: str(e.get("date", "")))
            oran = float(son["actual"]) / 100.0
            kayit = {"oran": round(oran, 4), "donem": str(son.get("date", ""))[:10],
                     "kaynak": "TUIK (TradingView uzerinden)", "guncelleme": bugun}
            with open("data/enflasyon.json", "w", encoding="utf-8") as f:
                json.dump(kayit, f, ensure_ascii=False, indent=1)
            logger.info("[Enflasyon] TUIK yillik TUFE: %%%.2f (%s bilanco donemi)",
                        oran * 100, kayit["donem"])
            return oran, kayit["kaynak"]
    except Exception as e:
        logger.warning("[Enflasyon] TUIK verisi cekilemedi: %s", e)
    return None, ""


def _enflasyon_yukle():
    """Portfoy grafigindeki enflasyon cizgisi icin (oran, etiket). Once cache
    dosyasindaki TUIK verisi, o yoksa varsayilan oran kullanilir."""
    try:
        d = json.load(open("data/enflasyon.json", encoding="utf-8"))
        oran = float(d.get("oran"))
        donem = d.get("donem", "")
        return oran, f"Enflasyon (TÜİK yıllık %{oran * 100:.1f}, {donem})"
    except Exception:
        return VARSAYILAN_ENFLASYON, f"Enflasyon (varsayım %{VARSAYILAN_ENFLASYON * 100:.0f})"


def ekonomik_takvim_cek(gun=14):
    """TradingView'in acik ekonomik takvim ucundan TR/US/EU veri duyurularini
    ceker (onemsizler filtrelenir) ve data/ekonomik-takvim/ altina kaydeder.
    TradingView saatleri UTC verir; tarih/saat kayda yazilmadan once TR
    zamanina (Europe/Istanbul, UTC+3 sabit) cevrilir — sayfalardaki
    "saatler TR zamanıdır" notu bundan sonra dogrudur (2026-11-11: kayit
    ham UTC olarak yaziliyordu, "13:30 Initial Jobless Claims" gerçekte
    TSİ 16:30). TR 00:00-03:00 arası olaylar UTC'nin önceki gününe
    düştüğünden sorgu penceresi bir gün geriye + 21:00Z'den açılır.
    Kaynak erisilemezse bos liste doner; onceki gunun verisi sayfalarda kullanilir."""
    import urllib.request
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    to = (datetime.now(tz) + timedelta(days=gun)).strftime("%Y-%m-%d")
    dun = (datetime.now(tz) - timedelta(days=1)).strftime("%Y-%m-%d")
    url = (f"https://economic-calendar.tradingview.com/events"
           f"?from={dun}T21%3A00%3A00.000Z&to={to}T23%3A59%3A59.000Z&countries=TR,US,EU")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0",
                                               "Origin": "https://www.tradingview.com"})
    with urllib.request.urlopen(req, timeout=25) as r:
        d = json.load(r)
    olaylar = d.get("result")
    if isinstance(olaylar, dict):
        olaylar = olaylar.get("events", [])
    secili = []
    for e in olaylar:
        try:
            onem = int(e.get("importance") or 0)
        except (TypeError, ValueError):
            onem = 0
        if onem < 0:
            continue  # otomatik/kucuk veriler: ajandayi sisirmesin
        ham = str(e.get("date", ""))
        try:
            tr_dt = datetime.fromisoformat(
                ham.replace("Z", "+00:00")).astimezone(tz)
            tarih = tr_dt.strftime("%Y-%m-%d")
            saat = tr_dt.strftime("%H:%M")
        except ValueError:
            tarih, saat = ham[:10], ham[11:16]  # fail-open: eski davranis
        secili.append({
            "tarih": tarih,
            "saat": saat,
            "ulke": e.get("country", ""),
            "olay": e.get("title", ""),
            "onem": onem,
            "tahmin": e.get("forecast"),
            "gercek": e.get("actual"),
            "onceki": e.get("previous"),
        })
    save_daily("ekonomik-takvim", bugun, secili)
    logger.info("[Takvim] %d olay cekildi (%d gun).", len(secili), gun)
    return secili


# TradingView ekonomik takvimi Ingilizce gelir; yaygin olay adlari icin
# anahtar-kelime sozluguyle yanina Turkçe gloss uretilir. LLM cagrisi yapmaz,
# maliyeti/kotasi yoktur; sozlukte olmayan nadir olaylar Ingilizce kalir.
TAKVIM_TR = [
    ("MBA 30-Year Mortgage Rate", "MBA 30 Yıllık Konut Kredisi Faizi"),
    ("Net Long-term TIC Flows", "Uzun Vadeli Sermaye Girişleri (TIC)"),
    ("Interest Rate Decision", "Faiz Kararı"),
    ("FOMC Economic Projections", "FOMC Ekonomik Projeksiyonları"),
    ("Press Conference", "Basın Toplantısı"),
    ("Initial Jobless Claims", "İlk İşsizlik Başvuruları"),
    ("Continuing Jobless Claims", "Devam Eden İşsizlik Başvuruları"),
    ("Nonfarm Payrolls", "Tarım Dışı İstihdam"),
    ("Average Hourly Earnings", "Ortalama Saatlik Kazançlar"),
    ("Crude Oil Stocks Change", "Ham Petrol Stok Değişimi"),
    ("Crude Oil Stock Change", "Ham Petrol Stok Değişimi"),
    ("Gasoline Stocks Change", "Benzin Stok Değişimi"),
    ("Distillate Stocks Change", "Distilat Stok Değişimi"),
    ("New Car Registrations", "Yeni Otomobil Kayıtları"),
    ("Pending Home Sales", "Bekleyen Konut Satışları"),
    ("Existing Home Sales", "Mevcut Konut Satışları"),
    ("Building Permits", "İnşaat İzinleri"),
    ("Housing Starts", "Konut Başlangıçları"),
    ("Housing Market Index", "Konut Piyasası Endeksi"),
    ("Manufacturing Index", "İmalat Endeksi"),
    ("Manufacturing PMI", "İmalat PMI"),
    ("Services PMI", "Hizmet PMI"),
    ("Composite PMI", "Karma PMI"),
    ("Retail Sales Control Group", "Perakende Satışlar (kontrol grubu)"),
    ("Retail Sales Ex Autos", "Perakende Satışlar (otomobil hariç)"),
    ("Retail Sales", "Perakende Satışlar"),
    ("Import Prices", "İthalat Fiyatları"),
    ("Export Prices", "İhracat Fiyatları"),
    ("Industrial Production", "Sanayi Üretimi"),
    ("Capacity Utilization", "Kapasite Kullanımı"),
    ("Business Inventories", "İşletme Stokları"),
    ("Durable Goods Orders", "Dayanıklı Mal Siparişleri"),
    ("Factory Orders", "Fabrika Siparişleri"),
    ("Wholesale Inventories", "Toptan Satış Stokları"),
    ("Job Openings", "Açık İş Pozisyonları"),
    ("ADP Employment Change", "ADP İstihdam Değişimi"),
    ("Unemployment Rate", "İşsizlik Oranı"),
    ("Consumer Confidence", "Tüketici Güven Endeksi"),
    ("Consumer Sentiment", "Tüketici Duyarlılığı"),
    ("Trade Balance", "Dış Ticaret Dengesi"),
    ("Current Account", "Cari İşlemler Dengesi"),
    ("Core CPI", "Çekirdek TÜFE"),
    ("Core PPI", "Çekirdek ÜFE"),
    ("CPI", "TÜFE"),
    ("PPI", "ÜFE"),
    ("GDP", "GSYH"),
    ("Policy Rate", "Politika Faizi"),
    ("Economic Bulletin", "Ekonomik Bülten"),
    ("President", "Başkanı"),
    ("Speech", "Konuşması"),
    ("Core", "çekirdek"),
    ("Flash", "ön tahmin"),
    ("Prel", "ilk tahmin"),
    ("Final", "son veri"),
    ("MoM", "aylık"),
    ("YoY", "yıllık"),
    ("QoQ", "çeyreklik"),
    ("New Home Sales", "Yeni Konut Satışları"),
    ("Business Confidence", "İşletme Güveni"),
    ("Economic Sentiment", "Ekonomik Duyarlılık"),
    ("Chicago Fed National Activity Index", "Chicago Fed Ulusal Aktivite Endeksi"),
]


def _takvim_tr(olay):
    """Ingilizce olay adini sozlukle Turkcelestirir; sozlukte karsiligi
    yoksa '' dondurur (o zaman Ingilizce ad yanina gloss eklenmez)."""
    if not olay:
        return ""
    tr = olay
    for en, turkce in TAKVIM_TR:
        if en.lower() in tr.lower():
            tr = re.sub(re.escape(en), turkce, tr, flags=re.IGNORECASE)
    return tr if tr.strip().casefold() != olay.strip().casefold() else ""


def _ekonomik_takvim_yukle():
    """Son data/ekonomik-takvim kaydini dondurur (yoksa [])."""
    try:
        dosyalar = sorted(f for f in os.listdir("data/ekonomik-takvim") if f.endswith(".json"))
        return json.load(open(os.path.join("data/ekonomik-takvim", dosyalar[-1]), encoding="utf-8"))
    except Exception:
        return []


def _ajanda_html(olaylar, limit=None, kok=""):
    """Garanti bultenindeki 'Gunluk Ajanda' tablosunun muadili:
    yakin donem ekonomik veri duyurulari (tarih/saat/ulke/olay/tahmin/onceki)."""
    if not olaylar:
        return ""
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    bugun = datetime.now(tz).strftime("%Y-%m-%d")
    yarin = (datetime.now(tz) + timedelta(days=1)).strftime("%Y-%m-%d")

    def _gun_etiketi(t):
        # 'Bugün'/'Yarın' etiketi takvim sayfası hafta sonu tazelenmeyince
        # bayatlıyordu (25.10 denetim bulgusu); grup başlıkları artık her
        # koşuda tarih biçiminde: '23.10 (2026-10-23)'.
        return f"{t[8:10]}.{t[5:7]} ({t})"

    def _deger(v):
        if v in (None, "", 0):
            return "&mdash;"
        try:
            return _ts(float(v))
        except (TypeError, ValueError):
            return str(v)

    secili = olaylar[:limit] if limit else olaylar
    satirlar = []
    son_gun = None
    for e in secili:
        if e.get("tarih") != son_gun:
            satirlar.append(f"<tr><td colspan='5' style='background:var(--accent-bg); font-weight:700; font-size:12px'>{_gun_etiketi(e['tarih'])}</td></tr>")
            son_gun = e["tarih"]
        onem = " 🔴" if e.get("onem", 0) >= 1 else ""
        tr = _takvim_tr(e.get("olay", ""))
        tr_html = f" <span style='color:var(--muted); font-size:11.5px'>&mdash; {tr}</span>" if tr else ""
        satirlar.append(
            f"<tr><td>{e.get('saat', '')}</td><td><strong>{e.get('ulke', '')}</strong>{onem}</td>"
            f"<td>{e.get('olay', '')}{tr_html}</td>"
            f"<td style='text-align:right'>{_deger(e.get('tahmin'))}</td>"
            f"<td style='text-align:right'>{_deger(e.get('onceki'))}</td></tr>")
    return f"""
<div class="pano">
<div class="pano-baslik">📅 Günlük Ajanda — Ekonomik Veri Duyuruları</div>
<div class="tbl-wrap">
<table class="pano-tablo">
<thead><tr><th>Saat</th><th>Ülke</th><th>Olay</th><th style="text-align:right">Tahmin</th><th style="text-align:right">Önceki</th></tr></thead>
<tbody>
{''.join(satirlar)}
</tbody>
</table>
</div>
<p class="pano-not">🔴 = yüksek etkili veri. Kaynak: <a href="https://www.tradingview.com/economic-calendar/" target="_blank" rel="noopener">TradingView ekonomik takvimi</a>; saatler TR zamanıdır. <a href="{kok}takvim.html">Tam liste: Ekonomik Takvim &rarr;</a></p>
</div>"""


def takvim_yaz():
    """Ekonomik takvim sayfasi: ustte TradingView akisindan gelen gercek
    yaklasan olaylar, altta kalici rehber (data/takvim.json)."""
    try:
        with open("data/takvim.json", encoding="utf-8") as f:
            ogeler = json.load(f)
    except Exception:
        ogeler = []
    yaklasan = _ajanda_html(_ekonomik_takvim_yukle())
    kartlar = "".join(
        f"<div class='card' style='margin:10px 0'><strong style='color:var(--accent)'>{o['etkinlik']}</strong>"
        f"<div style='color:var(--muted); font-size:13px; margin-top:4px'>{o['periyot']}"
        f"{' &bull; ' + o['not'] if o.get('not') else ''}</div></div>"
        for o in ogeler
    ) or '<p style="color:var(--muted)">Takvim verisi henüz girilmedi.</p>'
    icerik = f"""
<div class="hero">
<h1>Ekonomik Takvim</h1>
<p>Önümüzdeki günlerin önemli ekonomik veri duyuruları ve borsa için kritik düzenli açıklamaların rehberi.</p>
</div>
{yaklasan or '<p style="color:var(--muted)">Yaklaşan olay listesi henüz yüklenmedi.</p>'}
<h2 class="section-title">Düzenli Veri Rehberi</h2>
{kartlar}"""
    with open("takvim.html", "w", encoding="utf-8") as f:
        f.write(_sayfa("Ekonomik Takvim", icerik, "takvim", yol="takvim.html",
                       aciklama="Ekonomik takvim: TCMB, TÜİK ve ABD verilerinin açıklanma "
                                "tarihleri, beklenti ve önceki değerler; BIST 30 için yüksek etkili günler."))
    logger.info("[Takvim] sayfa yazildi (%d rehber ogesi).", len(ogeler))


_RSS_GUNLER = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_RSS_AYLAR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def podcast_rss_yaz():
    """radyo/indeks.json -> radyo/podcast.xml (iTunes uyumlu basit RSS 2.0)."""
    try:
        with open("radyo/indeks.json", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return
    ogeler = []
    for b in d.get("bolumler", []):
        try:
            g = datetime.strptime(b.get("tarih", ""), "%Y-%m-%d")
            pub = f"{_RSS_GUNLER[g.weekday()]}, {g.day:02d} {_RSS_AYLAR[g.month - 1]} {g.year} 08:00:00 +0300"
        except Exception:
            pub = "Wed, 01 Jan 2026 08:00:00 +0300"
        url = SITE_URL + b.get("dosya", "")
        ogeler.append(
            f"<item><title>{b.get('baslik', '')}</title><guid isPermaLink=\"false\">{b.get('id', '')}</guid>"
            f"<pubDate>{pub}</pubDate>"
            f"<enclosure url=\"{url}\" type=\"audio/mpeg\" length=\"0\" />"
            f"<link>{SITE_URL}index.html</link>"
            f"<description>BIST Radyo — yapay zekâ sunuculu borsa bülteni.</description>"
            f"<itunes:duration>{max(1, round(b.get('sure_sn', 60) / 60))}</itunes:duration></item>"
        )
    # 23.10: xml-stylesheet PI KALDIRILDI — Chrome XSLT'yi kaldiriyor ve
    # XML acilinca kirmizi uyari basiyordu; tarayici artik ham XML agaci
    # gosterir, podcast uygulamalarini etkilemez. itunes:image + image:
    # uygulama icinde kanal kapagi gorunsun.
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>\n'
        f"<title>BIST Radyo — Yapay Zeka Borsa Bülteni</title>\n<link>{SITE_URL}</link>\n"
        "<language>tr</language>\n"
        f"<itunes:image href=\"{SITE_URL}og-cover.png\" />\n"
        f"<image><url>{SITE_URL}og-cover.png</url><title>BIST Radyo — Yapay Zeka Borsa Bülteni</title><link>{SITE_URL}</link></image>\n"
        "<description>Borsa İstanbul'da gün başlangıcı, öğle ve kapanış değerlendirmeleri; "
        "yapay zekâ sunuculu bülten. Yatırım tavsiyesi değildir.</description>\n"
        + "\n".join(ogeler)
        + "\n</channel></rss>"
    )
    with open("radyo/podcast.xml", "w", encoding="utf-8") as f:
        f.write(xml)
    logger.info("[Podcast] %d bolumluk RSS yazildi.", len(ogeler))


def _rss_pubdate(tarih_str):
    """'2026-09-15' -> 'Tue, 15 Sep 2026 08:00:00 +0300' (bozuk tarihte fallback)."""
    try:
        g = datetime.strptime(tarih_str, "%Y-%m-%d")
        return f"{_RSS_GUNLER[g.weekday()]}, {g.day:02d} {_RSS_AYLAR[g.month - 1]} {g.year} 08:00:00 +0300"
    except Exception:
        return "Wed, 01 Jan 2026 08:00:00 +0300"


def rapor_podcast_yaz():
    """raporlar/*.mp3 -> radyo/podcast-raporlar.xml (Radyo'dan AYRI kategori).
    Gunluk rapor sesli bultenleri; '-derin-analiz.mp3' dosyalari da varsa
    kendi adlarıyla ayni aka girer. Dosya adi kaynaktir: 2026-09-15.mp3 gibi
    tarihten baslik/pubDate uretilir; MP3 yoksa aka oge dusmez."""
    try:
        dosyalar = sorted(f for f in os.listdir("raporlar") if f.endswith(".mp3"))
    except OSError:
        return
    ogeler = []
    for ad in reversed(dosyalar):  # en yeni once
        tarih = ad[:10]
        tur = "Derin Analiz Sesli Bülteni" if "-derin-analiz" in ad else "Günlük Rapor Sesli Bülteni"
        yol = os.path.join("raporlar", ad)
        try:
            boyut = os.path.getsize(yol)
        except OSError:
            boyut = 0
        rapor_link = SITE_URL + ("derin-analiz/" + tarih + ".html" if "-derin-analiz" in ad
                                 else "raporlar/" + tarih + ".html")
        ogeler.append(
            f"<item><title>{tarih} — {tur}</title><guid isPermaLink=\"false\">rapor-{ad[:-4]}</guid>"
            f"<pubDate>{_rss_pubdate(tarih)}</pubDate>"
            f"<enclosure url=\"{SITE_URL}raporlar/{ad}\" type=\"audio/mpeg\" length=\"{boyut}\" />"
            f"<link>{rapor_link}</link>"
            f"<description>{tarih} tarihli {tur.lower()} — yapay zeka sesiyle rapor okumasi. Yatirim tavsiyesi degildir.</description>"
            f"</item>"
        )
    # 23.10: xml-stylesheet PI kaldirildi (Chrome XSLT'yi kaldiriyor; bkz.
    # radyo podcast.xml'deki ayni duzeltme).
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"><channel>\n'
        f"<title>BIST Günlük Rapor — Sesli Bülten</title>\n<link>{SITE_URL}</link>\n"
        "<language>tr</language>\n"
        f"<itunes:image href=\"{SITE_URL}og-cover.png\" />\n"
        f"<image><url>{SITE_URL}og-cover.png</url><title>BIST Günlük Rapor — Sesli Bülten</title><link>{SITE_URL}</link></image>\n"
        "<description>Her işlem günü otomatik üretilen BIST 30 günlük raporunun ve derin "
        "analizin yapay zeka sesiyle okumasi. Yatırım tavsiyesi değildir.</description>\n"
        + "\n".join(ogeler)
        + "\n</channel></rss>"
    )
    with open("radyo/podcast-raporlar.xml", "w", encoding="utf-8") as f:
        f.write(xml)
    logger.info("[Podcast] %d bolumluk rapor RSS'i yazildi.", len(ogeler))


def site_arama_json_yaz(rapor_dosyalari):
    """Site ici arama kutusunun indeksini (site-arama.json) uretir.
    Statik sayfalar anahtar kelime + hisse kodlariyla; rapor ve derin analiz
    sayfalari metinin ilk ~3500 karakteriyle indekslenir. Aramanin kendisi
    tarayici tarafinda calisir — hesap, anahtar veya dis servis gerekmez."""
    tag_temizle = re.compile(r"<[^>]+>")

    def makale_metni(dosya):
        try:
            src = open(dosya, encoding="utf-8").read()
        except OSError:
            return ""
        m = re.search(r'<article class="report"[^>]*>(.*?)</article>', src, re.S)
        govde = m.group(1) if m else src
        govde = re.sub(r"<script.*?</script>", " ", govde, flags=re.S)
        govde = re.sub(r"<style.*?</style>", " ", govde, flags=re.S)
        return tag_temizle.sub(" ", re.sub(r"\s+", " ", govde)).strip()

    hisse_listesi = " ".join(HISSELER)
    sayfalar = [
        {"b": "Ana Sayfa — Rapor Arşivi", "u": "index.html",
         "t": "BIST 30 günlük raporlar arşiv deneme portföy özeti teknik taramada öne çıkanlar günlük değişim " + hisse_listesi},
        {"b": "Teknik Tarama", "u": "teknik-analiz.html",
         "t": "EMA dizilim sinyalleri kısa orta uzun vade Wave Trend WT osilatör regresyon kanalı konumu Pearson korelasyon ısı haritası sektör mum grafiği TradingView " + hisse_listesi + " " + " ".join(SEKTORLER.keys())},
        {"b": "Borsapy Sinyalleri (TradingView)", "u": "borsapy-analiz.html",
         "t": "osilatör oyları al sat nötr güçlü al genel öneri RSI MACD stokastik stoch CCI ADX aşırı alım aşırı satım " + hisse_listesi},
        {"b": "Deneme Portföyü", "u": "portfoy.html",
         "t": "sanal portföy 100.000 TL eşit dağıtılmış hisse performansı günlük geçmiş getiri altın dolar mevduat XU100 benchmark karşılaştırma " + hisse_listesi},
    ]
    sayfalar += [
        {"b": "Hisseler (BIST 30 detay sayfaları)", "u": "hisse/index.html",
         "t": "hisse detay sayfa fiyat teknik sinyal haber grafik sektör " + hisse_listesi},
        {"b": "Şirket Haberleri", "u": "sirket-haberleri.html", "t": "şirket haberleri KAP gelişme açıklama basın son dakika BIST30 şirket özel "},
        {"b": "BIST Radyo (Podcast)", "u": "radyo/index.html",
         "t": "radyo podcast yayın dinle sesli bülten açılış öğle kapanış Ela Mert yapay zeka sunucu RSS abone mp3"},
        {"b": "Sinyal Karnesi (AL sinyalleri backtest)", "u": "sinyal-karnesi.html",
         "t": "sinyal karnesi AL sinyali backtest isabet oranı getiri performans geçmiş teknik tarama sonuç"},
        {"b": "Haber Arşivi", "u": "haberler.html",
         "t": "haber arşivi borsa makro ekonomi başlıklar rss gündem"},
        {"b": "Borsa Sözlüğü", "u": "sozluk.html",
         "t": "sözlük terimler RSI MACD EMA temettü kaldıraç volatilite destek direnç borsa okulu kavramlar"},
        {"b": "Terimler ve Tanımlar", "u": "terimler.html",
         "t": "ekonomi finans terim sözlük tanım makro mikro muhasebe davranışsal finans"},
        {"b": "Muhasebe Terimleri", "u": "muhasebe-terimleri.html",
         "t": "muhasebe IFRS terim sözlük finansal raporlama bilanço amortisman şerefiye goodwill"},
        {"b": "Ekonomik Takvim Rehberi", "u": "takvim.html",
         "t": "ekonomik takvim faiz enflasyon FOMC bilanço TCMB TÜİK veri açıklama rehber"},
        {"b": "Temettü Merkezi — Takvim, Verim ve Hesaplayıcı", "u": "temettu.html",
         "t": "temettü kâr payı bedelsiz bölünme birleşme sermaye artırımı temettü verimi hesaplayıcı takvim"},
    ]
    # Terim harf-grup sayfalari: her grup kendi terim adlariyla indekslenir
    # (bos grup sayfasi uretilmediginden sitemap/arama da yalniz dolu gruplari alir).
    _tr_terimler = _terim_yukle()
    for _g in terim_gruplari.gruplar("tr"):
        _uye = [v for v in _tr_terimler if terim_gruplari.terim_grup_slug("tr", v["terim"]) == _g["slug"]]
        if not _uye:
            continue
        sayfalar.append({"b": f"Terimler ve Tanımlar: {_g['etiket']}", "u": f"terimler/{_g['slug']}.html",
                         "t": " ".join(v["terim"] + " " + (v["en"] or "") for v in _uye)[:18000]})
    # Muhasebe harf-grup sayfalari (2026-11-04 bolunme): her grup kendi
    # terimleriyle indekslenir (bos grup uretilmez, sitemap ile ayni kume).
    _ifrs_arama = _ifrs_yukle()
    _ifrs_harf = {}
    for _v in _ifrs_arama:
        _ifrs_harf.setdefault(_v["bolum"] or "#", []).append(_v)
    for _h in sorted(_ifrs_harf):
        _et = _h if (_h and _h != "#") else "Diğer"
        _sl = _h if (_h and _h != "#") else "diger"
        sayfalar.append({"b": f"Muhasebe Terimleri: {_et}",
                         "u": f"muhasebe-terimleri/{_sl}.html",
                         "t": "muhasebe IFRS terim sözlük finansal raporlama " +
                              " ".join((v["en"] + " " + v["tr"] + " " + (v.get("en2") or v["en_tanim"]))
                                       for v in _ifrs_harf[_h])[:18000]})
    # Muhasebe terimleri DIL SAYFALARI: her biri kendi dil verisiyle indekslenir.
    _ifrs_dil = _ifrs_yukle()
    if _ifrs_dil:
        sayfalar += [
            {"b": "Accounting Terms Glossary (English)", "u": "en/accounting-terms.html",
             "t": "accounting terms glossary IFRS accounting terminology definition example " +
                  " ".join((v["en"] + " " + (v.get("en2") or v["en_tanim"])) for v in _ifrs_dil)[:18000]},
            {"b": "Buchhaltungslexikon (Deutsch)", "u": "de/muhasebe-terimleri.html",
             "t": "Buchhaltungslexikon Rechnungswesen IFRS Abschreibung Bilanz Definition Beispiel " +
                  " ".join((v["en"] + " " + (v.get("de") or "")) for v in _ifrs_dil)[:18000]},
            {"b": "Словарь бухгалтерских терминов", "u": "ru/muhasebe-terimleri.html",
             "t": "бухгалтерские термины словарь МСФО бухгалтерский учёт определение пример " +
                  " ".join((v.get("ru") or "") for v in _ifrs_dil)[:18000]},
            {"b": "会计术语词典", "u": "zh/muhasebe-terimleri.html",
             "t": "会计术语 词典 IFRS 国际财务报告准则 定义 例句 " +
                  " ".join((v.get("zh") or "") for v in _ifrs_dil)[:18000]},
        ]
    haftasonu_metin = makale_metni("haftasonu.html")
    if haftasonu_metin:
        sayfalar.append({"b": "Hafta Sonu Gündemi (haftalık bülten)", "u": "haftasonu.html",
                         "t": "hafta sonu gündem ekonomi finans emlak ticaret döviz jeopolitik yeni hafta ajandası "
                              + haftasonu_metin[:3200]})
    derin_metin = makale_metni("derin-analiz.html")
    if derin_metin:
        sayfalar.append({"b": "Derin Analiz (günlük derinlemesine inceleme)", "u": "derin-analiz.html",
                         "t": derin_metin[:3500]})
    makro_metin = makale_metni("makro-analiz.html")
    if makro_metin:
        sayfalar.append({"b": "Makroekonomik Değerlendirme (enflasyon, faiz, büyüme)", "u": "makro-analiz.html",
                         "t": makro_metin[:3500]})
    for fn in rapor_dosyalari:
        metin = makale_metni(os.path.join("raporlar", fn))
        if metin:
            sayfalar.append({"b": f"Günlük Rapor — {fn[:-5]}", "u": f"raporlar/{fn}", "t": metin[:3500]})
    for dizin, etiket in (("derin-analiz", "Derin Analiz"), ("makro-analiz", "Makro Analiz")):
        for fn in _html_dosyalari(dizin)[::-1]:
            metin = makale_metni(os.path.join(dizin, fn))
            if metin:
                sayfalar.append({"b": f"{etiket} — {fn[:-5]}", "u": f"{dizin}/{fn}", "t": metin[:3500]})
    # HISSE DETAY SAYFALARI (2026-10-15): indekste hic yoklardi — kullanici sirket
    # aradiginda detay sayfasina hicbir zaman ulasamiyordu. Baslik sayfanin
    # <title>'indan alinir; iletide hisse kodu one alinir.
    # 2026-11-04 site-ici arama duzeltmesi (DURUM satir 255-261): "aselsan"
    # aramasinda hisse sayfasi cikmiyordu; arama indeksi basliklari sayfa
    # <title>'indan aliyordu ve sirket adi icermiyordu. Cozum: arama sonucu
    # etiketi unvan ile zenginlestirilir ("ASELS — Aselsan — Hisse Yorumu ve
    # Teknik Analizi") + dizinSonuclari hisse baslik primi (+60). Sayfa
    # <title>'i O GUN bilinçli degistirilmedi ("istenirse ayrı is"); unvan
    # kurali diye bir kullanıcı kararı kaydi YOK (2026-11-08 duzeltme: eski
    # yorum bunu "kullanici karari" diye yanlis etiketlemisti).
    # URL bilinçli olarak 'hisse/...' yazilir: os.path.join Windows'ta ters bolu
    # uretir ve JSON'a boyle sinir (yerel kosta bozuk baglanti, CI'da dogru).
    _profiller = _sirket_profilleri()
    for fn in _html_dosyalari("hisse"):
        yol = "hisse/" + fn
        metin = makale_metni(yol)
        if not metin:
            continue
        try:
            _src = open(yol, encoding="utf-8").read()
        except OSError:
            _src = ""
        m_t = re.search(r"<title>([^<]+)</title>", _src)
        baslik = m_t.group(1).strip() if m_t else f"Hisse Detay — {fn[:-5]}"
        _kod = fn[:-5]
        _unvan = (_profiller.get(_kod) or {}).get("unvan") or ""
        if _unvan and _unvan.casefold() != _kod.casefold() and _unvan.casefold() not in baslik.casefold():
            baslik = f"{_kod} — {_unvan} — Hisse Yorumu ve Teknik Analizi"
        sayfalar.append({"b": baslik, "u": yol, "t": f"{_kod} {_unvan} " + metin[:3500]})
    veri = {
        "guncelleme": datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M"),
        "sayfalar": sayfalar,
    }
    with open("site-arama.json", "w", encoding="utf-8") as f:
        json.dump(veri, f, ensure_ascii=False)
    logger.info("[Arama] site-arama.json yazildi (%d sayfa)", len(sayfalar))


def sitemap_ve_robots_yaz(rapor_dosyalari):
    """Arama motorlari icin robots.txt ve sitemap.xml uretir.
    Tarihli arsiv sayfalarinin lastmod'u dosya adindaki yayin tarihidir;
    statik ve hisse sayfalarinda icerik ozeti degismedikce lastmod ilerlemez.
    2026-11-10 (kullanici karari: dil sayfalarini ne siliyorsa o duzeltilecek):
    kok sitemap.xml'in iki yazari var — bu islev (yalniz-TR yazan) ve i18n'in
    kataloglayicisi sitemap_guncelle (tam haritayi yazan). 22-23 Ekim'den
    beri her sabah BU ISLEVIN yalniz-TR yazimi, gece eklenen ~800 dil
    kaydini siliyordu. Hata bu islevde duzeltildi: yazim sonunda
    kataloglayici ayni dosya uzerinde calisir ve bu islevin ciktisi artik
    TAM haritadir (TR + en/de/ru/zh + hreflang). Silen yazar kaldirilmadi;
    silen yazarin ciktisi tam haritaya cevrildi — haritayi tam yazmayan
    hicbir yol kalmadi."""
    statik = [
        "index.html",
        "raporlar.html",
        "derin-analiz.html",
        "makro-analiz.html",
        "teknik-analiz.html",
        "borsapy-analiz.html",
        "portfoy.html",
        "haftasonu.html",
        "sinyal-karnesi.html",
        "haberler.html",
        "sozluk.html",
        "terimler.html",
        # Terim harf-grup sayfalari (bos grup uretilmez; dolu olanlar sitemap'e girer)
        *[f"terimler/{_g['slug']}.html"
          for _g in terim_gruplari.gruplar("tr")
          if any(terim_gruplari.terim_grup_slug("tr", v["terim"]) == _g["slug"]
                 for v in _terim_yukle())],
        "muhasebe-terimleri.html",
        # Muhasebe harf-grup sayfalari (2026-11-04 bolunme; bos grup uretilmez)
        *[f"muhasebe-terimleri/{(_h if (_h and _h != '#') else 'diger')}.html"
          for _h in sorted({(v["bolum"] or "#") for v in _ifrs_yukle()})],
        "takvim.html",
        "temettu.html",
        "hisse/",
        "sirket-haberleri.html",
        "radyo/index.html",
        "gizlilik.html",
    ]
    bugun = datetime.now(zoneinfo.ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d")
    durum = sitemap_lastmod.durum_oku()
    url_blokleri = []
    for yol in statik:
        lm = sitemap_lastmod.lastmod_hesapla(durum, _guzel_url(yol) or "/", yol, bugun)
        url_blokleri.append(
            f"  <url><loc>{SITE_URL}{_guzel_url(yol)}</loc><lastmod>{lm}</lastmod></url>"
        )
    for dizin in ("raporlar", "derin-analiz", "makro-analiz"):
        for fn in _html_dosyalari(dizin)[::-1]:
            # Tarihli arsiv: yayin tarihi dosya adindadir ve bir daha degismez.
            # getmtime() derleme gununu veriyordu (her gun "bugun degisti").
            lm = sitemap_lastmod.arsiv_tarihi(fn)
            if not lm:
                lm = sitemap_lastmod.lastmod_hesapla(durum, f"{dizin}/{_guzel_url(fn)}",
                                                     os.path.join(dizin, fn), bugun)
            url_blokleri.append(
                f"  <url><loc>{SITE_URL}{dizin}/{_guzel_url(fn)}</loc><lastmod>{lm}</lastmod></url>"
        )
    # Hisse detay sayfalari
    try:
        for fn in sorted(os.listdir("hisse")):
            if fn.endswith(".html") and fn != "index.html":
                lm = sitemap_lastmod.lastmod_hesapla(durum, f"hisse/{_guzel_url(fn)}",
                                      os.path.join("hisse", fn), bugun)
                url_blokleri.append(
                    f"  <url><loc>{SITE_URL}hisse/{_guzel_url(fn)}</loc><lastmod>{lm}</lastmod></url>"
                )
    except OSError:
        pass
    # Tarihli arsiv sayfalari: hafta sonu gundemi + borsa okulu dersleri.
    # lastmod dosya adindaki tarihten okunur (2026-09-20.html -> 2026-09-20);
    # adinda tarih olmayan dosyalarda bot kosma tarihi kullanilir.
    for klasor in ("haftasonu", "haftasonu-egitimi"):
        try:
            for fn in sorted(os.listdir(klasor)):
                if not fn.endswith(".html"):
                    continue
                lm = sitemap_lastmod.arsiv_tarihi(fn)
                if not lm:
                    lm = sitemap_lastmod.lastmod_hesapla(durum, f"{klasor}/{_guzel_url(fn)}",
                                                         os.path.join(klasor, fn), bugun)
                url_blokleri.append(
                    f"  <url><loc>{SITE_URL}{klasor}/{_guzel_url(fn)}</loc><lastmod>{lm}</lastmod></url>"
                )
        except OSError:
            pass
    with open("sitemap.xml", "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                + "\n".join(url_blokleri) + "\n</urlset>\n")
    sitemap_lastmod.durum_yaz(durum)
    with open("robots.txt", "w", encoding="utf-8") as f:
        # 2026-11-16: kok sitemap tum dilleri hreflang alternatifleriyle
        # tasiyor. Dil basina ayri sitemap dosyalari kokun birebir alt kumesi
        # (en 217 / de 221 / ru 224 / zh 225, hepsi kokte de var) oldugu icin
        # robots.txt'te bildirilmiyor: mukerrer URL, bosa tarama butcesi.
        f.write("User-agent: *\nAllow: /\n\n"
                f"Sitemap: {SITE_URL}sitemap.xml\n")
    logger.info("[SEO] sitemap.xml (%d URL) ve robots.txt yazildi", len(url_blokleri))
    # 2026-11-10 (kullanici karari: tum sayfalar sitemapte olmali): yalniz-TR
    # yaziminin ardindan i18n'in kataloglayicisi calisir; kok sitemap'e dil
    # <url> bloklari + hreflang alternatifleri EKLENIR. 22-23 Ekim'den beri her
    # sabah gunluk kosu bu katmani siliyordu (flip-flop); artik her koşuda
    # kok sitemap tam yazilir. Bu adim hata verirse gunluk kosu zarar görmez:
    # sitemap onceki (yalniz-TR) haliyle kalir.
    try:
        from pathlib import Path
        import i18n
        _dil_sonuc = i18n.sitemap_guncelle(Path("."), ["en", "de", "ru", "zh"])
        logger.info("[SEO] sitemap dil katmani eklendi: %s", _dil_sonuc)
    except Exception as _hata:
        logger.warning("[SEO] sitemap dil katmani atlandi: %s", _hata)


def chrome_tazele():
    """Eski tarihli sayfalarin ust menusunu guncel 18 maddelige tamamlar (18.10
    kullanici talebi: her sayfada Ana Sayfa'dan Islem Robotu'na 18 baslik olsun;
    dil secici eksikse header'in USTUNE eklenir — 'tepeye, baslik kisminin
    ustune'). Yontem: her agacin index.html'i guncel menusunun DONORU sayilir;
    diger sayfalarda ilk <nav><a... bloklari bu siraya gore yeniden kurulur
    (derinlige gore ../ oneki + aktif sayfa sinifi korunur). Menusu zaten
    donor ile ayni olan ve secicisi bulunan sayfalara dokunulmaz — gunluk
    kosuda maliyet sabit kalir; menu degisince eski sayfalar sonraki kosuda
    yakalanir."""
    nav_re = re.compile(r"<nav><a .*?</nav>", re.S)
    a_re = re.compile(r'<a href="([^"]+)"[^>]*>([^<]*)</a>')
    atla_ad = re.compile(r"^(google|yandex|bing|baidu|naver|indexnow|site-?verification|onizleme-)")
    haric_dizin = {".git", "dist", "__pycache__", "web", "data", "docs",
                   "ajan-uyumlulugu", "node_modules", "functions"}
    sayilar = {"nav": 0, "secici": 0, "dil_baglantisi": 0}
    for agac in (".", "en", "de", "ru", "zh"):
        donor_yol = (agac + "/index.html") if agac != "." else "index.html"
        try:
            with open(donor_yol, encoding="utf-8") as f:
                donor_html = f.read()
        except OSError:
            continue
        dm = nav_re.search(donor_html)
        if not dm:
            continue
        ogeler = a_re.findall(dm.group(0))
        if len(ogeler) < 15:
            continue  # donor beklenmedik bicimde kisa; bu agaca dokunma
        donor_hedefleri = {h for h, _ in ogeler}
        on_ek_uz = len(agac) + 1 if agac != "." else 0
        kok_gez = agac if agac != "." else "."
        gez_haric = haric_dizin | ({"en", "de", "ru", "zh"} if agac == "." else set())
        for kok, dizinler, dosyalar in os.walk(kok_gez):
            dizinler[:] = [d for d in dizinler if d not in gez_haric]
            for ad in dosyalar:
                if not ad.endswith(".html") or ad == "404.html" or atla_ad.match(ad):
                    continue
                rel = os.path.join(kok, ad).replace("\\", "/")
                if rel.startswith("./"):
                    rel = rel[2:]  # os.walk(".") "./" onekli yol uretebilir
                if rel == donor_yol:
                    continue  # donor kendisi
                agac_rel = rel[on_ek_uz:] if on_ek_uz else rel
                try:
                    with open(rel, encoding="utf-8") as f:
                        h = f.read()
                except OSError:
                    continue
                h_ham = h
                # 30.10.2026: dil secici baglantilarini son dosya durumuna gore
                # tazele (bolum index'leri ana sayfaya dusmesin; cevirisi
                # sonradan gelen makaleler hub'da kalmasin).
                h, _menu_n = menu_tazele(h, rel, ".", SITE_URL)
                sayilar["dil_baglantisi"] += _menu_n
                nm = nav_re.search(h)
                if not nm:
                    if _menu_n:
                        with open(rel, "w", encoding="utf-8", newline="\n") as f:
                            f.write(h)
                    continue
                eski = nm.group(0)
                on_ek = "../" * agac_rel.count("/")
                mevcut = {h2[len(on_ek):] for h2, _ in a_re.findall(eski)
                          if h2.startswith(on_ek)}
                if donor_hedefleri.issubset(mevcut) and "dil-linkler" in h:
                    if h != h_ham:  # yalnizca dil secici baglantilari degisti
                        try:
                            with open(rel, "w", encoding="utf-8", newline="\n") as f:
                                f.write(h)
                        except OSError:
                            pass
                    continue  # menu + secici tam; ust menuye dokunma
                aktif_m = re.search(r'<a href="([^"]+)" class="active">', eski)
                aktif_rel = (aktif_m.group(1)[len(on_ek):]
                             if aktif_m and aktif_m.group(1).startswith(on_ek) else None)
                parcalar = []
                for h2, l2 in ogeler:
                    sinif = ' class="active"' if h2 == aktif_rel else ""
                    parcalar.append('<a href="' + on_ek + h2 + '"' + sinif + '>' + l2 + '</a>')
                yeni_nav = "<nav>" + "".join(parcalar) + "</nav>"
                yeni = h[:nm.start()] + yeni_nav + h[nm.end():]
                if "dil-linkler" not in yeni and agac == ".":
                    hm = re.search(r'<header class="topbar">', yeni)
                    if hm:
                        eklenecek = _ceviri_widget("", agac_rel) + "\n"
                        yeni = yeni[:hm.start()] + eklenecek + yeni[hm.start():]
                        sayilar["secici"] += 1
                if yeni != h_ham:
                    try:
                        with open(rel, "w", encoding="utf-8", newline="\n") as f:
                            f.write(yeni)
                        sayilar["nav"] += 1
                    except OSError:
                        continue
    logger.info("[Chrome] %d sayfanin ust menusu tazelendi; %d sayfaya secici eklendi; "
                "%d dil baglantisi duzeltildi.",
                sayilar["nav"], sayilar["secici"], sayilar["dil_baglantisi"])
    return sayilar


def og_cover_png_yaz():

    """og-cover.svg'nin PNG karsiligini uretir (sosyal aglar og:image olarak
    SVG desteklemez; X/LinkedIn/Facebook icin 1200x630 PNG gerekir).

    Cizim deterministiktir (zaman damgasi yok), bu yuzden her kosuda ayni
    dosya cikar ve git diff olusmaz. Pillow kurulu degilse uyarip False doner;
    sayfa uretimini asla engellemez."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        logger.warning("[OG] Pillow kurulu degil; og-cover.png uretilemedi (pip install pillow).")
        return False

    W, H = 1200, 630
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)

    # Dikey degrade arka plan (#0f172a -> #1e293b)
    def _gradyan(y):
        t = y / H
        return tuple(int(a + (b - a) * t) for a, b in zip((15, 23, 42), (30, 41, 59)))

    for y in range(H):
        d.line([(0, y), (W, y)], fill=_gradyan(y))

    def _font(kalin, boy):
        adaylar = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if kalin else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/arialbd.ttf" if kalin else "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
        for p in adaylar:
            try:
                return ImageFont.truetype(p, boy)
            except Exception:
                continue
        return ImageFont.load_default()

    # Yatay kılavuz cizgileri
    for y in (180, 270, 360, 450):
        d.line([(120, y), (1080, y)], fill="#334155", width=1)

    # Yükselen cizgi + uç nokta (SVG ile ayni gorsel dil)
    noktalar = [(120, 430), (250, 400), (380, 415), (510, 340), (640, 355),
                (770, 280), (900, 250), (1030, 175)]
    d.line(noktalar, fill="#2dd4bf", width=10, joint="curve")
    d.ellipse([1016, 161, 1044, 189], fill="#2dd4bf")

    # Metinler
    d.text((120, 78), "BIST 30 Günlük Raporlar", font=_font(True, 58), fill="#ffffff")
    d.text((120, 152), "Yapay zeka destekli piyasa analizi, teknik tarama ve sanal portföy",
           font=_font(False, 26), fill="#94a3b8")
    d.text((120, 528), "borsa-raporlari.pages.dev", font=_font(False, 25), fill="#5eead4")
    uyari = "Bilgilendirme amaçlıdır — yatırım tavsiyesi değildir"
    u_font = _font(False, 22)
    u_genislik = d.textlength(uyari, font=u_font)
    d.text((W - 120 - u_genislik, 532), uyari, font=u_font, fill="#94a3b8")

    img.save("og-cover.png", format="PNG")
    logger.info("[OG] og-cover.png yazildi (%dx%d)", W, H)
    return True


if __name__ == "__main__":
    tz = zoneinfo.ZoneInfo("Europe/Istanbul")
    date_str = datetime.now(tz).strftime('%Y-%m-%d')

    # Hafta sonu kapisi (2026-11-01 kullanici karari): 1 Kasim Pazar raporu,
    # daily.yml'deki force denetimi hafta-sonu denetiminden once geldigi icin
    # elle tetiklemeyle uretildi. Kapinin gercek yeri uretimin kendisidir:
    # Cmt/Paz gunlerinde gunluk rapor (LangGraph LLM zinciri + TTS) hic
    # uretilmez — token/sure harcanmaz, rapor dosyasi yazilmaz; force ile de
    # asilamaz. LLM'siz diger sayfalar (teknik tarama, hisseler, arsivler)
    # tazelenmeye devam eder; kod degisiklikleri hafta sonunda da sayfalara
    # duser.
    hafta_sonu = datetime.now(tz).weekday() >= 5
    # 2026-11-15: resmi tatillerde de gunluk rapor uretilmez. Hafta sonu
    # kontrolu tatilleri kapsamaz (29 Ekim, 1 Ocak gibi hafta ici gunler);
    # resmi_tatil.py 2025-2028 takvimini bilir. Tatil kontrolu dusse bile
    # uretim devam eder — fail-open.
    tatil = False
    if not hafta_sonu:
        try:
            tatil = resmi_tatil.tatil_mi(date_str)
        except Exception:
            logger.exception("[Gunluk rapor] tatil kontrolu yapilamadi; uretim devam ediyor.")
    os.makedirs("raporlar", exist_ok=True)
    if hafta_sonu or tatil:
        logger.info("[Gunluk rapor] %s (TSI %s): gunluk rapor uretilmedi "
                    "(piyasa kapali, LLM cagrisi yapilmadi); LLM'siz sayfalar "
                    "tazelenecek.", "Hafta sonu" if hafta_sonu else "Resmi tatil", date_str)
    else:
        # Uretim baslamadan once onceki aksam snapshot'ini zorunlu dogrula.
        guncel_snapshot = makro_snapshot_cek(expected_report_date=date_str)
        logger.info("Makro snapshot: %s (%d kayit)", guncel_snapshot["snapshot_id"],
                    len(guncel_snapshot["records"]))
        result = app.invoke({"news_data": "", "tech_data": "", "tech_prices": {}, "fundamental_data": "", "final_report": ""})
        report = result["final_report"]

        # Sesli bülten: rapor yazilmadan ONCE uretilir; boylece sayfa MP3 oynaticiyi
        # gorebilirim. Basarisiszlik raporu asla engellemez.
        try:
            rapor_sesi_uret(markdown_to_html(report), date_str)
        except Exception:
            logger.exception("[TTS] ses uretimi atlandi; rapor uretimini etkilemez.")
        _eski_sesleri_temizle()

        # Ekonomik takvim: TradingView acik ucundan; rapora 'Gunluk Ajanda'
        # bolumu olarak girer ve takvim.html'de yayinlanir.
        ajanda = []
        try:
            ajanda = ekonomik_takvim_cek()
        except Exception:
            logger.exception("[Takvim] cekilemedi; eski veri varsa o kullanilir.")
        if not ajanda:
            ajanda = _ekonomik_takvim_yukle()

        # TUIK verisi akşam snapshot tarafından yazılır; rapor canlı veri çekmez.
        with open(f"raporlar/{date_str}.html", "w", encoding="utf-8") as f:
            f.write(build_html(report, date_str, teknik_satirlar=_SON_TEKNIK, ajanda=ajanda))

    raporlar = sorted((fn for fn in os.listdir("raporlar") if fn.endswith(".html")), reverse=True)

    # Teknik tarama: LLM'den bagimsiz, saf matematik; basarisiz olursa diger
    # sayfalarin uretimini bozmamasi icin ayri try/except icinde.
    teknik_oneriler = []
    teknik_satirlar = _SON_TEKNIK
    try:
        teknik_satirlar = teknik_satirlar or teknik_tarama_yap()
        if teknik_satirlar:
            with open("teknik-analiz.html", "w", encoding="utf-8") as f:
                f.write(build_teknik_html(teknik_satirlar, date_str))
            teknik_oneriler = [s for s in teknik_satirlar if s["genel"] in ("GÜÇLÜ AL", "AL")][:6]
            ticker_json_yaz(teknik_satirlar)
    except Exception:
        logger.exception("[Teknik Tarama] sayfa uretilemedi; rapor uretimini etkilemez.")

    # Borsapy (TradingView) sinyalleri + derin analiz icin toplanir.
    borsapy_satirlar = _SON_BORSPY
    try:
        borsapy_satirlar = borsapy_satirlar or borsapy_analiz_yap()
        if borsapy_satirlar:
            with open("borsapy-analiz.html", "w", encoding="utf-8") as f:
                f.write(build_borsapy_html(borsapy_satirlar, date_str))
    except Exception:
        logger.exception("[Borsapy] sayfa uretilemedi; diger sayfalar etkilenmez.")

    # Derin analiz BURADA uretilmiyor: ayri workflow'ta (derin-analiz.yml,
    # oglen 12:00 TSI) derin_analiz.py ile uretiliyor — gunluk botun 1,5
    # saatlik LLM bekleme butcesini derin analiz buyutuyordu (5 Ekim 2026
    # karari). Borsapy sinyalleri asagida borsapy-analiz.html icin toplanmaya
    # devam eder.

    p = load_portfolio()
    # `raporlar` 7062'de, bugunku rapor(ler) raporlar/ altina YAZILMADAN once
    # listelenmisti: hem gunluk rapor (7076) hem derin-analiz arsiv kopyasi
    # (7127) sonra olusturuluyor. Tazelenmezse bugunun karti ana sayfa
    # arsivine, sitemap'e, site-arama.json'a ve indexnow ping'ine girmiyordu;
    # arsiv yalnizca siradaki Teknik Tarama run'una (piyasa saati) kadar
    # bayat kaliyordu.
    raporlar = sorted(
        (fn for fn in os.listdir("raporlar") if fn.endswith(".html")),
        reverse=True)
    # Ana sayfa tazelemesi (ana_sayfa_tazele) gun icinde derin/makro
    # yayinlarindan da cagirilir; teknik secimleri kaybolmasin diye son
    # dolu liste kalici saklanir (2026-10-07).
    if teknik_oneriler:
        try:
            with open("data/teknik-oneriler.json", "w", encoding="utf-8") as tf:
                json.dump(teknik_oneriler, tf, ensure_ascii=False)
        except OSError:
            logger.exception("[Index] teknik-oneriler.json yazilamadi.")
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(build_index_html(p, raporlar, teknik_oneriler))
    try:
        import kullanim_defteri
        kullanim_defteri.kaydet("gunluk")
    except Exception:
        logger.exception("[Defter] gunluk rapor kaydi yazilamadi.")
    try:
        build_hub_sayfalari()
    except Exception:
        logger.exception("[Hub] rapor turu arsiv sayfalari yazilamadi; "
                         "diger sayfalar etkilenmez.")
    if p and p.get("history"):
        with open("portfoy.html", "w", encoding="utf-8") as f:
            f.write(build_portfolio_html(p))

    # Yeni bolumler: hepsi data/ klasorundeki gecmisle calisir, LLM gerekmez;
    # tek tek try/except ile birinin hatasi digerlerini etkilemez.
    try:
        style_css_yaz()
    except Exception:
        logger.exception("[CSS] style.css yazilamadi; sayfalar etkilenmez.")
    try:
        piyasa_serit_yaz()
    except Exception:
        logger.exception("[Piyasa] serit yedegi yazilamadi.")
    # Makro verisi yalnizca akşam snapshot workflow'unda guncellenir.
    # Sirket haberleri: hisse detay sayfalari + sirket-haberleri.html icin
    # hisse sayfalarindan ONCE cekilir (~40sn; Google News RSS, anahtarsiz).
    sirket_haber_map = {}
    try:
        _sirket_haberleri_cek(_sirket_profilleri())
        sirket_haber_map = _sirket_haberleri_yukle()
    except Exception:
        logger.exception("[Sirket Haberi] cekilemedi; hisse sayfalari eski yontemle uretilir.")

    try:
        hisse_sayfalari_yaz(teknik_satirlar)
    except Exception:
        logger.exception("[Hisseler] sayfalar uretilemedi.")
    try:
        with open("sirket-haberleri.html", "w", encoding="utf-8") as f:
            f.write(build_sirket_haberleri_html(sirket_haber_map, teknik_satirlar))
    except Exception:
        logger.exception("[Sirket Haberi] sayfa uretilemedi.")
    try:
        sinyal_karnesi_yaz(teknik_satirlar)
    except Exception:
        logger.exception("[Karne] uretilemedi.")
    try:
        haberler_yaz()
    except Exception:
        logger.exception("[Haberler] uretilemedi.")
    try:
        sozluk_yaz()
    except Exception:
        logger.exception("[Sozluk] uretilemedi.")
    try:
        terimler_yaz()
    except Exception:
        logger.exception("[Terimler] uretilemedi.")
    try:
        _ara_sayfasi_yaz()
    except Exception:
        logger.exception("[Ara] arama sonuclari sayfasi uretilemedi.")
    try:
        takvim_yaz()
    except Exception:
        logger.exception("[Takvim] uretilemedi.")
    try:
        podcast_rss_yaz()
    except Exception:
        logger.exception("[Podcast] RSS yazilamadi.")
    try:
        rapor_podcast_yaz()
    except Exception:
        logger.exception("[Podcast] rapor RSS'i yazilamadi.")

    # Eski tarihli sayfalarin ust menusu/dil secicisi guncel sablona cekilir (18.10)
    try:
        chrome_tazele()
    except Exception:
        logger.exception("[Chrome] menu tazeleme atlandi; rapor uretimini etkilemez.")

    # SEO: arama motorlari dosyalari her kosuda taze lastmod ile yeniden yazilir
    try:
        sitemap_ve_robots_yaz(raporlar)
    except Exception:
        logger.exception("[SEO] sitemap/robots uretilemedi; rapor uretimini etkilemez.")

    # Sosyal medya paylasim goruntusu (PNG; SVG cogu platformda desteklenmez)
    try:
        og_cover_png_yaz()
    except Exception:
        logger.exception("[OG] og-cover.png uretilemedi; rapor uretimini etkilemez.")

    # Site ici arama indeksi
    try:
        site_arama_json_yaz(raporlar)
    except Exception:
        logger.exception("[Arama] site-arama.json uretilemedi; rapor uretimini etkilemez.")

    # NOT (2026-09-21): Cok dilli ceviri bu kosudan CIKARILDI.
    # Gunluk rapor kosusu 100 dk sinirinda ceviri yuzunden iptal olmustu; artik
    # ceviri ayri bir workflow'da (.github/workflows/i18n.yml) calisiyor.

    # IndexNow: degisen sayfalari Bing/Yandex/Seznam/Naver'a aninda bildir.
    # Sitemap'teki TUM URL'ler bildirilir (hisse detay sayfalari, arsivler,
    # sirket haberleri dahil); boylece yeni eklenen her sayfa da otomatik
    # kapsama girer. IndexNow istek basina 10.000 URL kabul eder.
    try:
        # 2026-12-03: sitemap.xml bir <sitemapindex> olabilir; ham okuma iki
        # harita adresini URL sanip IndexNow'a gonderirdi.
        sitemap_metni = sitemap_lastmod.harita_metni(".")
        tum_url = re.findall(r"<loc>([^<]+)</loc>", sitemap_metni) or \
            INDEXNOW_ANA_SAYFALAR + [f"raporlar/{fn}" for fn in raporlar[:5]]
        indexnow_ping(tum_url)
    except Exception:
        logger.exception("[IndexNow] ping atlamasi sorun degil.")

    # Izleme: LLM gecikme metriklerini diske yaz (hata uretimi etkilemez)
    try:
        metrik_dosyasi_yaz()
    except Exception:
        logger.exception("[Metrik] metrik yazimi atlandi.")

    print("RAPOR OLUSTURULDU:", date_str)
