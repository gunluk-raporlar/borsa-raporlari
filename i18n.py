#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
borsa-raporlari · cok dilli katman (i18n)
=========================================

Amac: Turkce siteyi HIC DEGISTIRMEDEN /en/ /de/ /ru/ /zh/ alt dizinlerinde
gercek (statik, indekslenebilir, hreflang'li) dil sayfalari uretmek.

TASARIM KURALI
--------------
Bu betik Turkce sayfalari ASLA yazmaz. Yalnizca {dil}/... altina yeni dosya uretir.
Calismanin basinda ve sonunda tum Turkce .html dosyalarinin sha256'si alinir;
degisiklik varsa calisma HATA ile durur (--zorla ile gecilebilir).

KULLANIM
--------
  # 1) Yapisal pilot (ceviri motoru yok, mekanik isaret koyar):
  python i18n.py --diller en --sayfalar index.html --provider mock

  # 2) Gercek uretim (mevcut LLM anahtarlariyla):
  python i18n.py --diller en,de,ru,zh --provider llm

  # 3) Uretilenleri dogrula (kirik ic baglanti + hreflang simetrisi):
  python i18n.py --diller en,de,ru,zh --dogrula

  # 4) Sitemap'e dil alternatiflerini ekle (opt-in, Turkce kayitlar korunur):
  python i18n.py --diller en,de,ru,zh --sitemap

  # 5) Uretilen dil dizinlerini sil:
  python i18n.py --temizle

ANAHTARLAR (env)
----------------
  DISCOVERY_API_KEY / TOKENPLAN_API_KEY -> intern-ai discovery servisi; ayni adres,
  iki ayri hesap (DISCOVERY_BASE_URL ile override; varsayilan
  https://discovery-api.intern-ai.org.cn/v1). Zincirin en onunde, sirayla denenir.
  Varsayilan modeller (yalnizca metin; DISCOVERY_MODELS ile override):
  deepseek-v4.1-flash-1017, glm-5.3, minimax-m3, deepseek-v4-pro-0813
  NVIDIA_API_KEY / OPENROUTER_API_KEY /
  ORCAROUTER_API_KEY / OPENCODE_API_KEY  -> --provider llm
  OLLAMA_BASE_URL (opsiyonel, yerel)  -> --provider llm
"""

from __future__ import annotations

import argparse
import hashlib
import json

try:  # istege bagli: bozuk JSON'lari kurtarir (pip install json-repair)
    from json_repair import repair_json as _json_repair_kurtar
except Exception:  # kurulu degilse kendi toleransli ayristiricimiz devrede
    _json_repair_kurtar = None
import os
import re
import shutil
import socket
import sys
import time
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

# ----------------------------------------------------------------------------
# 1) DIL TANIMLARI
# ----------------------------------------------------------------------------

SITE_URL = "https://borsa-raporlari.pages.dev/"

DILLER = {
    "tr": {"lang": "tr", "locale": "tr_TR", "hreflang": "tr", "ad": "Türkçe"},
    "en": {"lang": "en", "locale": "en_US", "hreflang": "en", "ad": "English"},
    "de": {"lang": "de", "locale": "de_DE", "hreflang": "de", "ad": "Deutsch"},
    "ru": {"lang": "ru", "locale": "ru_RU", "hreflang": "ru", "ad": "Русский"},
    "zh": {"lang": "zh-Hans", "locale": "zh_CN", "hreflang": "zh-Hans", "ad": "简体中文"},
}

# Sayfa uretimi disinda tutulacak dosyalar (dogrulama dosyalari vb.)
# ara.html: sorgu-parametreli arama sonuclari sayfasi — noindex, TR-only.
# temettu.html (2026-11-01): hesaplayici tek sayfa uygulamasidir; JS icindeki
# Turkce dizeler makine cevirisine girerse hesap motoru kirilir, TR-only kalir.
HARIC_DOSYALAR = {"404.html", "onizleme-mobil.html", "ara.html", "temettu.html"}
# Dil KOPYASI uretilmeyecek ama sitemap'te TR canonical olarak kalacak sayfalar:
# muhasebe-terimleri.html zaten 5 dilli (her kartta EN/DE/RU/ZH tanim kutulari);
# makine cevirisi karisik dilli icerigi bozar.
# 2026-11-04: muhasebe-terimleri/ klasoru (harf-grup sayfari) da ayni
# kapsamdadir — terimler dil-sayfasi gibi VERIDEN uretilen en/de/ru/zh tekil
# sayfalara sahiptir; TR grup sayfalari makine cevirisine gitmez. Onek kontrolu
# üç kullanim yerinde yapilir (GENERASYON_HARIC tam dosya adi tutar):
# eksik-kayit denetimi, ceviri hedef listesi, sitemap url bloklari.
GENERASYON_HARIC = {"muhasebe-terimleri.html"}
MUHASEBE_GRUP_ONEKI = "muhasebe-terimleri/"
# Dil sayfasi makine cevirisiyle DEGIL, dogrudan veriden uretilen sayfalar:
# bot.py -> muhasebe_diller.yaz() en/de/ru/zh surumlerini yazar; bu yuzden
# sitemap'te dil alternatifleri ve ayri <url> kayitlari gecerlidir.
DIL_SAYFASI_VERIDEN = {"muhasebe-terimleri.html"}
# Arama motoru dogrulama dosyalari (google/yandex/bing/baidu...) ve gecici onizleme sayfalari cevrilmez.
# "_" ile baslayan her ad gecicidir: 25.10'da _tmp/_denetim sizmisti, 17.11'de
# _kap_* (gunluk.yml'in calistirdigi _kap_sirket_topla.py'nin biraktigi ham HTML).
HARIC_DESEN_RE = re.compile(r"^(google|yandex|baidu|bing|naver|indexnow|site-?verification|onizleme-|_)", re.I)

# 9.11.2026: tarihsiz NAV/veri sayfalari. Kuyrugun EN BASINA alinirlar
# (_oncelik_anahtari). Sebep: 31.10 oncelik duzenlemesi tarihli icerigi en one
# alinca hub sayfalari (raporlar.html, derin-analiz.html...) kuyrugun sonuna
# dustu; 60 dk'lik sure butcesi tarihli sayfalarda bitince hub'lar hic
# yenilenmiyor ve dil agaclarindaki tum rapor listeleri 30.10'da kaldi
# (09.11 kullanici bulgusu). Bu sayfalar gunluk degisir ama kucuktur;
# onbellek sayesinde her kosuda ilk dakikalarda tazelenirler.
HUB_SAYFALARI = frozenset({
    "index.html", "raporlar.html", "derin-analiz.html", "makro-analiz.html",
    "haftasonu.html", "haftasonu-egitimi.html", "haberler.html",
    "sirket-haberleri.html", "teknik-analiz.html", "sinyal-karnesi.html",
    "takvim.html", "borsapy-analiz.html", "portfoy.html", "hisse/index.html",
})

# ----------------------------------------------------------------------------
# 2) ARAYUZ SOZLUGU (elle yazilmis; makine cevirisine birakilmaz)
#    Anahtar = Turkce kaynak metin (bastaki emoji/isaret ayiklandiktan sonraki hali)
# ----------------------------------------------------------------------------

SOZLUK = {
    # --- ust menu ---
    "Raporlar": {"en": "Reports", "de": "Berichte", "ru": "Отчёты", "zh": "报告"},
    "Hisseler": {"en": "Stocks", "de": "Aktien", "ru": "Акции", "zh": "股票"},
    "Derin Analiz": {"en": "Deep Analysis", "de": "Tiefenanalyse", "ru": "Глубокий анализ", "zh": "深度分析"},
    "Makro Analiz": {"en": "Macro Analysis", "de": "Makroanalyse", "ru": "Макроанализ", "zh": "宏观分析"},
    "Teknik Tarama": {"en": "Technical Scan", "de": "Technischer Scan", "ru": "Технический анализ", "zh": "技术扫描"},
    "Sinyal Karnesi": {"en": "Signal Scorecard", "de": "Signal-Bilanz", "ru": "Сводка сигналов", "zh": "信号记分卡"},
    "Borsapy Sinyal": {"en": "Borsapy Signals", "de": "Borsapy-Signale", "ru": "Сигналы Borsapy", "zh": "Borsapy 信号"},
    "Haberler": {"en": "News", "de": "Nachrichten", "ru": "Новости", "zh": "新闻"},
    "Şirket Haberleri": {"en": "Company News", "de": "Unternehmensnachrichten", "ru": "Новости компаний", "zh": "公司新闻"},
    "Deneme Portföyü": {"en": "Demo Portfolio", "de": "Demo-Portfolio", "ru": "Демо-портфель", "zh": "模拟投资组合"},
    "Hafta Sonu": {"en": "Weekend", "de": "Wochenende", "ru": "Выходные", "zh": "周末"},
    "Borsa Okulu": {"en": "Market School", "de": "Börsenschule", "ru": "Школа рынка", "zh": "股市学堂"},
    "Takvim": {"en": "Calendar", "de": "Kalender", "ru": "Календарь", "zh": "日历"},
    # KALICI KATMAN (2026-10-22 kullanici karari): menu/altbar etiketleri dahil
    # degismeyecek UI kelimeleri burada yasir — LLM/önbellegi beklemez, degismez.
    "Ana Sayfa": {"en": "Home Page", "de": "Startseite", "ru": "Главная страница", "zh": "首页"},
    "📅 Takvim": {"en": "📅 Calendar", "de": "📅 Kalender", "ru": "📅 Календарь", "zh": "📅 日历"},
    "Robot": {"en": "Robot", "de": "Robot", "ru": "Робот", "zh": "机器人"},
    # Bing SEO kalite kurallari (23.10 kullanici bildirimi): ana sayfa aciklamasi
    # en/de/ru'da 160 karakteri asiydi — yeni TR kaynagina gore boylanmis degerler
    # burada sabitlenir (LLM'e birakilmaz). Baslik zh duzeltmesi asagida
    # mevcut "BIST 30 Günlük Raporlar" girişlerinde yapilir (tek anahtar kurali).
    # 2026-11-08 (Search Console verisi, kullanici karari "duzelt"): ana sayfa
    # 110 gosterim / konum 3,4 / TO %0,91 — baslikta "borsa" kelimesi yoktu.
    # Yeni baslik + aciklama sorgu kelimeleri tasir; Bing kurali (<=160) korunur.
    # Eski ana sayfa aciklama/baslik anahtarlari bu degisiklikle oksuz kalinca
    # kaldirildi (marka dizgesi "BIST 30 Günlük Raporlar" SITE_ADI olarak durur).
    "BIST 30 Günlük Borsa Raporu ve Hisse Analizi": {
        "en": "BIST 30 Daily Stock Market Report & Analysis",
        "de": "BIST 30 Tagesbericht: Börsenreport & Aktienanalyse",
        "ru": "BIST 30: ежедневный биржевой отчёт и анализ акций",
        "zh": "BIST 30 每日股市报告与个股分析",
    },
    "BIST 30 günlük borsa raporu: yapay zekâ destekli teknik tarama, osilatör sinyalleri, hisse analizleri ve sanal portföy takibi — her işlem günü güncellenir.": {
        "en": "Daily BIST 30 market report: AI-powered technical screening, oscillator signals, stock analysis and virtual portfolio tracking — updated every trading day.",
        "de": "Täglicher BIST-30-Börsenbericht: KI-gestützte technische Scans, Oszillatorsignale, Aktienanalysen und virtuelles Portfolio — jeden Handelstag aktuell.",
        "ru": "Ежедневный биржевой отчёт по BIST 30: ИИ-скрининг, сигналы осцилляторов, анализ акций и виртуальный портфель — каждый торговый день.",
        "zh": "BIST 30 每日股市报告：AI技术扫描、振荡器信号、个股分析与虚拟投资组合跟踪——每个交易日更新。",
    },
    # Sabit SEO aciklamalari (2026-10-31): sozluk + robot sayfalarinin meta
    # aciklamalari LLM kuyrugunda sure bütcesine takilip Turkce kaliyordu
    # (8 sayfa, 4 dil). Sabit metin olduklari icin burada sabitlenir.
    # 2026-11-08 (kullanıcı kararı): "kurgusal" ifadesi kullanıcıya dönük
    # metinlerden kaldırıldı (profesyonel dil); kimlik dürüstlüğü "yapay zekâ"
    # etiketiyle korunur. Ela & Mert kişilikleri ve 23.10 ses kararları aynen durur.
    "Yalnızca dinlemek içindir • Yapay zekâ sunuculu bülten • Bilgilendirme amaçlıdır, yatırım tavsiyesi değildir.": {
        "en": "For listening purposes only • AI-hosted bulletin • For informational purposes, not investment advice.",
        "de": "Nur zum Hören • KI-moderierte Sendung • Zu Informationszwecken, keine Anlageberatung.",
        "ru": "Только для прослушивания • Выпуск с ИИ-ведущими • Носит информационный характер, не является инвестиционной рекомендацией.",
        "zh": "仅供收听 • 人工智能主播播报 • 仅供参考，不构成投资建议。",
    },
    "BIST Radyo: yapay zekâ sunucuları Ela ve Mert ile gün başlangıcı, öğle ve kapanış piyasa bültenleri. Siteden dinle veya podcast uygulamanla abone ol.": {
        "en": "BIST Radio: AI hosts Ela and Mert with market opening, noon, and closing bulletins. Listen on the site or subscribe via podcast app.",
        "de": "BIST Radio: KI-Moderatoren Ela und Mert mit Morgen-, Mittags- und Schlussmarkt-Bulletins. Hier online hören oder in Podcast-App abonnieren.",
        "ru": "BIST Радио: ведущие-ИИ Эла и Мерт — выпуски открытия, середины и закрытия рынка. Слушайте на сайте или подпишитесь в подкаст-приложении.",
        "zh": "BIST 电台：人工智能主播 Ela 和 Mert 为您带来开盘、午间和收盘市场简报。可在网站收听或通过播客应用订阅。",
    },
    "Hafta sonu borsa eğitimi: yapay zekâ eğitmeni her Cumartesi/Pazar bir terim, gösterge veya grafik konusunu gerçek BIST verisiyle anlatır.": {
        "en": "Weekend stock market education: an AI instructor explains one term, indicator, or chart topic each Saturday/Sunday using real BIST data.",
        "de": "Wochenend-Börsenbildung: ein KI-Trainer erklärt jeden Samstag/Sonntag einen Begriff, Indikator oder Chart auf Basis echter BIST-Daten.",
        "ru": "Выходные уроки биржи: ИИ-преподаватель каждую субботу/воскресенье разбирает термин, индикатор или график на реальных данных BIST.",
        "zh": "周末股市学堂：人工智能讲师每周六/周日结合真实 BIST 数据讲解一个术语、指标或图表主题。",
    },
    # 2026-12-03: bu uc hub sayfasi _sayfa()'nin varsayilan aciklamasini
    # kullaniyordu; ayni metin 3 sayfada tekrar ediyordu (snippet kilavuzu:
    # her sayfaya ozel aciklama). Sabit metin olduklari icin burada sabitlenir.
    "BIST 30 şirketlerinin tamamı tek listede: güncel fiyat, teknik durum, temel rasyolar, KAP bildirimleri ve son haberler.": {
        "en": "All BIST 30 companies in one list: current price, technical status, fundamental ratios, KAP filings and latest news.",
        "de": "Alle BIST-30-Unternehmen in einer Liste: aktueller Kurs, technischer Status, Fundamentalkennzahlen, KAP-Meldungen und aktuelle Nachrichten.",
        "ru": "Все компании BIST 30 в одном списке: текущая цена, технический статус, фундаментальные коэффициенты, раскрытия KAP и последние новости.",
        "zh": "BIST 30 全部公司一览：最新价格、技术状态、基本面比率、KAP 公告与最新新闻。",
    },
    "Sinyal karnesi: geçmiş AL sinyallerinin gerçekleşen getirisi, isabet oranı, profit factor ve evren karşılaştırması — ham veriyle.": {
        "en": "Signal scorecard: realised returns of past BUY signals, hit rate, profit factor and benchmark comparison — with raw data.",
        "de": "Signal-Bilanz: realisierte Renditen früherer KAUF-Signale, Trefferquote, Profit-Faktor und Benchmark-Vergleich — mit Rohdaten.",
        "ru": "Карточка сигналов: фактическая доходность прошлых сигналов ПОКУПКА, доля попаданий, профит-фактор и сравнение с рынком — с сырыми данными.",
        "zh": "信号成绩单：历史买入信号的实际收益、命中率、盈利因子与基准对比——附原始数据。",
    },
    "Ekonomik takvim: TCMB, TÜİK ve ABD verilerinin açıklanma tarihleri, beklenti ve önceki değerler; BIST 30 için yüksek etkili günler.": {
        "en": "Economic calendar: release dates for CBRT, TurkStat and US data with forecasts and previous values; high-impact days for BIST 30.",
        "de": "Wirtschaftskalender: Veröffentlichungstermine für CBRT-, TÜİK- und US-Daten mit Prognosen und Vorwerten; hochrelevante Tage für BIST 30.",
        "ru": "Экономический календарь: даты публикации данных ЦБ Турции, TÜİK и США с прогнозами и предыдущими значениями; важные дни для BIST 30.",
        "zh": "经济日历：土耳其央行、土耳其统计局与美国数据的公布日期、预期值与前值；对 BIST 30 影响重大的日子。",
    },
    "Temel borsa ve finans kavramlarının sade tanımları: emir tipleri, göstergeler, endeksler ve piyasa mekanizması.": {
        "en": "Plain-language definitions of core stock-market and finance terms: order types, indicators, indexes and market mechanics.",
        "de": "Verständliche Definitionen zentraler Börsen- und Finanzbegriffe: Ordertypen, Indikatoren, Indizes und Marktmechanik.",
        "ru": "Простые определения ключевых биржевых и финансовых терминов: типы ордеров, индикаторы, индексы и механика рынка.",
        "zh": "以浅显语言解释核心股市与金融概念：订单类型、技术指标、指数与市场机制。",
    },
    "BIST 30 kâğıt üzerinde işlem (simülasyon) robotunun canlı defteri: piyasa saatlerinde 15 dakikada bir güncellenen simüle AL/SAT emirleri, açık pozisyonlar, gün içi özkaynak eğrisi ve strateji kuralları. Gerçek para kullanılmaz; yatırım tavsiyesi değildir.": {
        "en": "Live ledger of the BIST 30 paper-trading (simulation) robot: simulated BUY/SELL orders refreshed every 15 minutes during market hours, open positions, intraday equity curve and strategy rules. No real money is used; not investment advice.",
        "de": "Live-Buch des BIST-30-Paper-Trading-Roboters (Simulation): simulierte KAUF/VERKAUF-Orders, während der Handelszeiten alle 15 Minuten aktualisiert, offene Positionen, Intraday-Eigenkapitalkurve und Strategieregeln. Kein echtes Geld; keine Anlageberatung.",
        "ru": "Живой журнал бумажного (симуляционного) робота по BIST 30: смоделированные ордера ПОКУПКА/ПРОДАЖА, обновляемые каждые 15 минут в часы торгов, открытые позиции, внутридневная кривая капитала и правила стратегии. Реальные деньги не используются; не является инвестиционной рекомендацией.",
        "zh": "BIST 30 模拟交易（纸面交易）机器人的实时账本：交易时段每 15 分钟更新的模拟买入/卖出指令、未平仓头寸、日内净值曲线与策略规则。不使用真实资金；不构成投资建议。",
    },
    "Sözlük": {"en": "Glossary", "de": "Glossar", "ru": "Глоссарий", "zh": "词典"},
    "Terimler": {"en": "Terms", "de": "Begriffe", "ru": "Термины", "zh": "术语"},
    "Muhasebe": {"en": "Accounting", "de": "Rechnungswesen", "ru": "Бухучёт", "zh": "会计"},
    "Muhasebe Terimleri": {"en": "Accounting Terms", "de": "Rechnungslegungsbegriffe",
                           "ru": "Бухгалтерские термины", "zh": "会计术语"},
    "Tüm derin analizlere dön": {"en": "Back to all deep analyses",
                                 "de": "Zurück zu allen Tiefenanalysen",
                                 "ru": "Ко всем глубоким анализам", "zh": "返回所有深度分析"},
    "Tüm makro analizlere dön": {"en": "Back to all macro analyses",
                                 "de": "Zurück zu allen Makroanalysen",
                                 "ru": "Ко всем макроанализам", "zh": "返回所有宏观分析"},
    "Tüm hafta sonu gündemine dön": {"en": "Back to all weekend editions",
                                     "de": "Zurück zu allen Wochenend-Ausgaben",
                                     "ru": "Ко всем выпускам выходного дня", "zh": "返回所有周末综述"},
    "Tüm borsa derslerine dön": {"en": "Back to all market school lessons",
                                 "de": "Zurück zu allen Börsenschule-Lektionen",
                                 "ru": "Ко всем урокам школы рынка", "zh": "返回所有股市学堂课程"},
    "İşlem Robotu": {"en": "Trading Robot", "de": "Handelsroboter", "ru": "Торговый робот", "zh": "交易机器人"},
    "İşlem Robotu (Simülasyon)": {"en": "Trading Robot (Simulation)", "de": "Handelsroboter (Simulation)",
                                  "ru": "Торговый робот (симуляция)", "zh": "交易机器人（模拟）"},
    "simülasyon": {"en": "simulation", "de": "Simulation", "ru": "симуляция", "zh": "模拟"},
    # --- ana sayfa kartlari ---
    # Anahtar dugum metninin TAMAMI olmalidir; kartta ok ayni dugumde durur,
    # bu yuzden ok-ekli anahtar kullanilir ("Yapay zeka... dersi" olurse hic eslesmez).
    "Yapay zeka eğitmenden günün dersi →": {
        "en": "Lesson of the day from the AI trainer →",
        "de": "Lektion des Tages vom KI-Trainer →",
        "ru": "Урок дня от ИИ-тренера →",
        "zh": "来自AI讲师的今日课程 →",
    },
    "Terim ara: amortisman, şerefiye, goodwill...": {
        "en": "Search a term: depreciation, goodwill, deferred tax...",
        "de": "Begriff suchen: Abschreibung, Firmenwert, latente Steuern...",
        "ru": "Найти термин: амортизация, гудвилл, отложенный налог...",
        "zh": "搜索术语：折旧、商誉、递延税项……"},
    # --- terimler/sozluk sayfasi (elle sabitlenir) ---
    "Terimler ve Tanımlar": {"en": "Terms & Definitions", "de": "Begriffe & Definitionen",
                             "ru": "Термины и определения", "zh": "术语与定义"},

    "İngilizce tanım": {"en": "English definition", "de": "Englische Definition",
                        "ru": "Определение на английском", "zh": "英文定义"},
    "Örnek": {"en": "Example", "de": "Beispiel", "ru": "Пример", "zh": "示例"},
    "A–Z liste": {"en": "A–Z list", "de": "A–Z-Liste", "ru": "Список A–Я", "zh": "A–Z 列表"},
    "Tanımlar ilgili kurumların kamuya açık sözlüklerinden alıntılanmıştır; yatırım tavsiyesi değildir.": {
        "en": "Definitions are quoted from the publicly available glossaries of the respective institutions; they do not constitute investment advice.",
        "de": "Die Definitionen sind Zitate aus den öffentlich zugänglichen Glossaren der jeweiligen Institutionen; sie stellen keine Anlageberatung dar.",
        "ru": "Определения процитированы из общедоступных глоссариев соответствующих учреждений; они не являются инвестиционной рекомендацией.",
        "zh": "定义引自相关机构的公开词汇表；不构成投资建议。"},
    "Terim ara: enflasyon, temettü, zorunlu karşılık...": {
        "en": "Search a term: inflation, dividend, reserve requirement...",
        "de": "Begriff suchen: Inflation, Dividende, Mindestreserve...",
        "ru": "Найти термин: инфляция, дивиденд, резервные требования...",
        "zh": "搜索术语：通货膨胀、股息、存款准备金……"},
    # --- mobil alt menu ---
    "Teknik": {"en": "Technical", "de": "Technik", "ru": "Технический", "zh": "技术"},
    "Portföy": {"en": "Portfolio", "de": "Portfolio", "ru": "Портфель", "zh": "投资组合"},
    # --- basliklar / bolum adlari ---
    "BIST 30 Günlük Piyasa Raporları": {
        "en": "BIST 30 Daily Market Reports",
        "de": "BIST 30 Tagesmarktberichte",
        "ru": "Ежедневные отчёты по рынку BIST 30",
        "zh": "BIST 30 每日市场报告",
    },
    "Rapor Arşivi": {"en": "Report Archive", "de": "Berichtsarchiv", "ru": "Архив отчётов", "zh": "报告存档"},
    "Güncel Derin Analiz": {"en": "Latest Deep Analysis", "de": "Aktuelle Tiefenanalyse", "ru": "Актуальный глубокий анализ", "zh": "最新深度分析"},
    "Güncel Makro Analiz": {"en": "Latest Macro Analysis", "de": "Aktuelle Makroanalyse", "ru": "Актуальный макроанализ", "zh": "最新宏观分析"},
    "Haftalık makro göstergelerin derinlemesine değerlendirmesi": {
        "en": "In-depth weekly assessment of macro indicators",
        "de": "Tiefgehende Wochenbewertung der Makroindikatoren",
        "ru": "Углублённая недельная оценка макропоказателей",
        "zh": "宏观指标的每周深度评估",
    },
    "Hafta Sonu Gündemi": {"en": "Weekend Agenda", "de": "Wochenendagenda", "ru": "Повестка выходных", "zh": "周末议程"},
    "Hafta Sonu Borsa Okulu": {"en": "Weekend Market School", "de": "Wochenend-Börsenschule", "ru": "Школа рынка выходного дня", "zh": "周末股市学堂"},
    "Teknik Taramada Öne Çıkanlar": {"en": "Technical Scan Highlights", "de": "Highlights des technischen Scans", "ru": "Лидеры технического анализа", "zh": "技术扫描亮点"},
    "Hisse Kartları": {"en": "Stock Cards", "de": "Aktienkarten", "ru": "Карточки акций", "zh": "股票卡片"},
    "Canlı Piyasa Isı Haritası": {"en": "Live Market Heatmap", "de": "Live-Markt-Heatmap", "ru": "Живая карта рынка", "zh": "实时市场热力图"},
    # --- buton / baglanti metinleri ---
    "Günlük raporu aç": {"en": "Open daily report", "de": "Tagesbericht öffnen", "ru": "Открыть дневной отчёт", "zh": "打开每日报告"},
    "Tüm teknik tarama tablosu": {"en": "Full technical scan table", "de": "Vollständige Scan-Tabelle", "ru": "Полная таблица сканирования", "zh": "完整技术扫描表"},
    "Detaylı portföy geçmişi": {"en": "Detailed portfolio history", "de": "Detaillierte Portfolio-Historie", "ru": "Подробная история портфеля", "zh": "详细投资组合历史"},
    "Borsa Okulu sayfası": {"en": "Market School page", "de": "Seite der Börsenschule", "ru": "Страница школы рынка", "zh": "股市学堂页面"},
    "Daha fazla göster": {"en": "Show more", "de": "Mehr anzeigen", "ru": "Показать больше", "zh": "显示更多"},
    "Yenile": {"en": "Refresh", "de": "Aktualisieren", "ru": "Обновить", "zh": "刷新"},
    "Şimdi yenile": {"en": "Refresh now", "de": "Jetzt aktualisieren", "ru": "Обновить сейчас", "zh": "立即刷新"},
    "Ara": {"en": "Search", "de": "Suchen", "ru": "Поиск", "zh": "搜索"},
    "Sor": {"en": "Ask", "de": "Fragen", "ru": "Спросить", "zh": "提问"},
    "Fiyatlar yükleniyor...": {"en": "Loading prices…", "de": "Preise werden geladen…", "ru": "Загрузка цен…", "zh": "正在加载价格…"},
    "Sayfa dili seçin": {"en": "Select page language", "de": "Seitensprache wählen", "ru": "Выберите язык страницы", "zh": "选择页面语言"},
    "Hızlı menü": {"en": "Quick menu", "de": "Schnellmenü", "ru": "Быстрое меню", "zh": "快捷菜单"},
    "Sitede ara: hisse, konu, tarih... (ör. PETKM, RSI, portföy)": {
        "en": "Search the site: stock, topic, date… (e.g. PETKM, RSI, portfolio)",
        "de": "Website durchsuchen: Aktie, Thema, Datum… (z. B. PETKM, RSI, Portfolio)",
        "ru": "Поиск по сайту: акция, тема, дата… (напр. PETKM, RSI, портфель)",
        "zh": "站内搜索：股票、主题、日期…（例如 PETKM、RSI、投资组合）",
    },
    "BIST AI asistanına sorun...": {
        "en": "Ask the BIST AI assistant…",
        "de": "Fragen Sie den BIST-KI-Assistenten…",
        "ru": "Спросите ИИ-ассистента BIST…",
        "zh": "询问 BIST AI 助手…",
    },
    "BIST 30 Günlük Raporlar": {
        "en": "BIST 30 Daily Reports",
        "de": "BIST 30 Tagesberichte",
        "ru": "Ежедневные отчёты BIST 30",
        # 23.10 Bing "başlık çok kısa" bayrağı: 12 kr -> 18 kr (kalıcı katman)
        "zh": "BIST 30 每日股市报告与分析",
    },
    "Tema değiştir": {"en": "Change theme", "de": "Design wechseln", "ru": "Сменить тему", "zh": "切换主题"},
    "Açık/Koyu tema": {"en": "Light/dark theme", "de": "Helles/dunkles Design", "ru": "Светлая/тёмная тема", "zh": "浅色/深色主题"},
    "Gizlilik & KVKK": {"en": "Privacy & Data Protection", "de": "Datenschutz", "ru": "Конфиденциальность", "zh": "隐私与数据保护"},
    "Güncel Değer": {"en": "Current value", "de": "Aktueller Wert", "ru": "Текущая стоимость", "zh": "当前价值"},
    "Günlük Değişim": {"en": "Daily change", "de": "Tagesänderung", "ru": "Дневное изменение", "zh": "日变化"},
    "Toplam Getiri": {"en": "Total return", "de": "Gesamtrendite", "ru": "Общая доходность", "zh": "总收益率"},
    "Başlangıç": {"en": "Start", "de": "Start", "ru": "Старт", "zh": "开始"},
    "Hisse": {"en": "Stock", "de": "Aktie", "ru": "Акция", "zh": "股票"},
    "Adet": {"en": "Qty", "de": "Stück", "ru": "Кол-во", "zh": "数量"},
    "İlk Alım": {"en": "Entry price", "de": "Einstiegspreis", "ru": "Цена входа", "zh": "买入价"},
    "Son Fiyat": {"en": "Last price", "de": "Letzter Preis", "ru": "Последняя цена", "zh": "最新价"},
    "Getiri": {"en": "Return", "de": "Rendite", "ru": "Доходность", "zh": "收益率"},
    "Destek": {"en": "Support", "de": "Unterstützung", "ru": "Поддержка", "zh": "支撑"},
    "Direnç": {"en": "Resistance", "de": "Widerstand", "ru": "Сопротивление", "zh": "阻力"},
    "Sinyal": {"en": "Signal", "de": "Signal", "ru": "Сигнал", "zh": "信号"},
    # --- sinyal / kisa islem sozcukleri (ticker filtresine takilmamali) ---
    "AL": {"en": "BUY", "de": "KAUFEN", "ru": "ПОКУПКА", "zh": "买入"},
    "SAT": {"en": "SELL", "de": "VERKAUFEN", "ru": "ПРОДАЖА", "zh": "卖出"},
    "TUT": {"en": "HOLD", "de": "HALTEN", "ru": "ДЕРЖАТЬ", "zh": "持有"},
    "NÖTR": {"en": "NEUTRAL", "de": "NEUTRAL", "ru": "НЕЙТРАЛЬНО", "zh": "中性"},
    "NAKİT": {"en": "CASH", "de": "BAR", "ru": "НАЛИЧНЫЕ", "zh": "现金"},
    "GÜÇLÜ AL": {"en": "STRONG BUY", "de": "STARKER KAUF", "ru": "СИЛЬНАЯ ПОКУПКА", "zh": "强力买入"},
    "GÜÇLÜ SAT": {"en": "STRONG SELL", "de": "STARKER VERKAUF", "ru": "СИЛЬНАЯ ПРОДАЖА", "zh": "强力卖出"},
    "Günlük %": {"en": "Daily %", "de": "Täglich %", "ru": "За день %", "zh": "日涨跌 %"},
    "60 Gün %": {"en": "60-Day %", "de": "60 Tage %", "ru": "60 дней %", "zh": "60 日 %"},
    "Sayfa dili seçin": {"en": "Select page language", "de": "Seitensprache wählen", "ru": "Выбрать язык страницы", "zh": "选择页面语言"},
    # --- hukuki uyari (elle sabitlenir; makineye birakilmaz) ---
    "Burada yer alan bilgi, yorum ve öneriler bilgilendirme amaçlıdır; yatırım danışmanlığı kapsamında değildir, yatırım tavsiyesi değildir.": {
        "en": "The information, comments and suggestions here are for informational purposes only; they do not constitute investment advisory services or investment advice.",
        "de": "Die hier enthaltenen Informationen, Kommentare und Empfehlungen dienen ausschließlich Informationszwecken; sie stellen keine Anlageberatung und keine Anlageempfehlung dar.",
        "ru": "Приведённая здесь информация, комментарии и рекомендации носят исключительно информационный характер; они не являются инвестиционным консультированием или инвестиционной рекомендацией.",
        "zh": "本页所载信息、评论与建议仅供信息参考；不构成投资顾问服务或投资建议。",
    },
}

# Cevrilmeyecek metinler (ticker, sayi, kisaltma)
TICKER_RE = re.compile(r"^[A-ZÇĞİÖŞÜ0-9]{2,6}$")
SAYI_RE = re.compile(r"^[\s\d\.,%+\-–—()\[\]/|·•:;<>₺$€]*$")
KISALTMA_RE = re.compile(r"^(RSI|MACD|EMA|SMA|ADX|CCI|WT|BIST|TL|USD|EUR)[\s\d%\.\-]*$", re.I)

# Tarihli sayfa basligi: "<baslik> - YYYY-MM-DD" (or. "Hafta Sonu Borsa Okulu -
# 2026-11-08"). SOZLUK tam eslesmeyle yakalamadigi icin bu basliklar LLM'e
# gidiyordu; sonuc tarihe gore degisiyordu (2026-12-02 GSC denetimi: de'de 4
# baslik cevrilmeden Turkce kalmis, zh'de 6 baslik "Tüpraş (图普拉什)" olmus,
# ayni baslik 2-3 farkli ceviriyle dolasmis). Baslik koku SOZLUK'te varsa tarih
# eklenerek deterministik ceviri uretilir.
BASLIK_TARIH_RE = re.compile(r"^(.+?) - (\d{4}-\d{2}-\d{2})$")

# Ticker filtresine ragmen MUTLAKA cevrilecek kisa islem/sinyal sozcukleri.
ZORLA_CEVIR = {
    "AL", "SAT", "TUT", "NÖTR", "NAKİT", "GÜÇLÜ AL", "GÜÇLÜ SAT",
    "ZAYIF AL", "ZAYIF SAT", "NÖTR-ZAYIF", "Günlük %", "60 Gün %",
    "Sayfa dili seçin", "BIST 30 Günlük Raporlar",
}

# Sayi bicimi: Turkce (1.234,56 / +2,55%) -> hedef dil (1,234.56 / +2.55%)
SAYI_BICIM_RE = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+,\d+")


def sayilari_cevir(metin: str, dil: str) -> str:
    """Site 21.09.2026'dan beri tum sayilari Turkce bicimde yaziyor (1.234,56 / +2,55%).
    Turkce disi dillerde bu bicim yanlistir; ayiricilar yer degistirir."""
    if dil == "tr" or not metin:
        return metin

    def degistir(m):
        s = m.group(0)
        if "." in s and "," in s:
            return s.replace(".", "\u0000").replace(",", ".").replace("\u0000", ",")
        if "," in s:
            return s.replace(",", ".")      # 21,44 -> 21.44
        return s.replace(".", ",")          # 98.908 -> 98,908

    # Yuzde isareti ONCE tasinir, ayirici cevrimi SONRA yapilir.
    # 2026-11-25: TR bicimi artik `%`-onde (`%1.234,57`). Ters sirada
    # `SAYI_BICIM_RE` once kosup `1.234,57` -> `1,234.57` yapiyor, ardindan
    # `%(\d+)` deseni `%1,234`i yakalayip `1,234%.57` uretiyordu.
    # Desen binlik ayracini da kapsar: `%1.234,57` -> `1.234,57%`.
    metin = re.sub(r"%(\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?)", r"\1%", metin)
    return SAYI_BICIM_RE.sub(degistir, metin)


# Tercume edilecek ozellikler
OZELLIK_ANAHTARLARI = ("title", "alt", "placeholder", "aria-label", "content", "data-aciklama", "data-fx")
# content="..." yalnizca bu meta/etiketlerde cevrilir
ICERIK_META_RE = re.compile(r'<(?:meta)\b[^>]*\b(?:name|property)\s*=\s*"(description|og:description|og:title|og:site_name|og:image:alt|twitter:description|twitter:title|keywords)"[^>]*>', re.I)

# ----------------------------------------------------------------------------
# 3) CEVIRI SAGLAYICILARI
# Bir gecici hata (timeout / 5xx / yumusak 429) kac kez olunca saglayici devre disi olur?
# 2026-10-13: eskiden 6'ydi ama log "(3 hata)" yaziyordu ve yumusak 429 dalinda sayac
# hic artmiyordu -> ucretsiz katmanlar sonsuza kadar denendi, kosu 60 dk surdu.
HATA_ESIGI = int(os.environ.get("I18N_HATA_ESIGI", "3"))
# Bir model kac kez ardisik zaman asimi yiyorsa gecici olarak atlanir.
# Tek seferlik zaman asimi YETMEZ: canli kosumda AMD 60 dizeyi sorunsuz cevirdi,
# sonra tek bir takilma modeli tum kosu boyunca devre disi birakip her seyi atlatti.
MODEL_ESIGI_ADET = int(os.environ.get("I18N_MODEL_ESIGI", "2"))
# Bir saglayici bu pencere icinde en fazla kac saniye harcayabilir?
# Canli kosum 19:11'de AMD 4 model x 75 sn = 225 sn harcayip butun pencereyi
# yedi; "pencere zaman asimi" ile NVIDIA/OpenRouter2/OrcaRouter/Groq hic denenmedi.
# Yavas bir ucun hizli ve saglam yedekleri engellemesini bu pay engeller.
UC_PAYI_SN = float(os.environ.get("I18N_UC_PAYI", "45"))
# AMD tek basina 75 sn yiyebiliyor; yedeklere sira gelebilmesi icin pencere
# butcesi birkacin uc payini kapsayacak kadar olmali. 11 uc x 45 sn = 495 sn
# demeydi; canli kosumda 220 sn AMD tarafindan tek basina tuketildi.
PENCERE_ASIMI_TAVAN = float(os.environ.get("I18N_PENCERE_TAVAN", "150"))
# "hicbir saglayici calismiyor" karari icin iki ek esik (2026-10-13).
# Canli kosumda tek dilde 2 bos pencere yeterli sayilip de/en/ru hic denenmeden
# atlandi (diller: zh=21, de=0, en=0, ru=0). Simdi hem daha cok bos pencere istenir
# hem de kosu basindan belli bir sure gecmis olmalidir — kisa bir takilma tum
# kosuyu iptal etmemeli.
BOS_PENCERE_ESIGI = int(os.environ.get("I18N_BOS_PENCERE", "3"))
BOS_SURE_ESIGI_SN = float(os.environ.get("I18N_BOS_SURE_SN", "90"))

# --- intern-ai discovery: DERIN DUSUNMEYI KAPATMA (2026-10-15, kullanici karari) ---
# Katalogdaki 5 metin modelinin tamami "derin dusunme / akil yurutme" sinifi; dusunme
# acikken 20 dizelik parti 30-90 sn surebiliyor ve hizli zaman asimina (30 sn)
# takiliyor. Kapatma parametresi servisin kamuya kapali dokumanlarinda aciklanmadigi
# icin standart stiller sirayla denenir; 400'un govdesi "bilinmeyen/extra parametre"
# anlami tasiyirse o stil surec boyunca bir daha denenmez. Model adindan kaynaklanan
# 400'ler ("invalid model" vb.) bu mantiga dusmez, normal akisa doner.
# DISCOVERY_DUSUNME_STIL ile stil zorlanabilir: thinking | enable_thinking |
# chat_template_kwargs | yok
_DISC_DUSUNME_STILLERI = (
    # GLM (z.ai/bigmodel) + Anthropic Messages tarzi (servis Anthropic uyumlulugu duyuruyor)
    ("thinking", "thinking", {"type": "disabled"}),
    # Qwen/DashScope tarzi ust-seviye anahtar
    ("enable_thinking", "enable_thinking", False),
    # vLLM tarzi sohbet-sablonu anahtari
    ("chat_template_kwargs", "chat_template_kwargs", {"enable_thinking": False}),
)
_disc_reddedilen_stiller: set[str] = set()   # "stil|model" — 400 veren kombolar (surec geneli)
_disc_calisan_stil: dict[str, str] = {}      # model -> dogrulanan stil; o model yalnizca onu ekler


def _disc_dusunme_kapat(istek_govdesi: dict, model: str) -> str | None:
    """Discovery istegine dusunme-kapama alanini ekler; uygulanan stil adini dondurur.

    Stil reddi MODEL BAZINA yapilir: glm-5.3 "thinking:{type:disabled}"i 400 (bos
    govde, z.ai bulgusuyla ayni) ile reddederken deepseek ayni parametreyi kabul
    ediyor (15.10 canli test: deepseek 4/4 gecerli, glm-5.3 HTTP 400)."""
    stil_env = os.environ.get("DISCOVERY_DUSUNME_STIL", "").strip().lower() or None
    if stil_env == "yok":
        return None
    if model in _disc_calisan_stil and (not stil_env or stil_env == _disc_calisan_stil[model]):
        for ad, alan, deger in _DISC_DUSUNME_STILLERI:
            if ad == _disc_calisan_stil[model]:
                istek_govdesi[alan] = deger
                return ad
        return None
    adaylar = [stil_env] if stil_env else [a for a, _, _ in _DISC_DUSUNME_STILLERI
                                           if f"{a}|{model}" not in _disc_reddedilen_stiller]
    for a in adaylar:
        for ad, alan, deger in _DISC_DUSUNME_STILLERI:
            if ad == a:
                istek_govdesi[alan] = deger
                return ad
    return None


# --- 15.10.2026 KULLANICI KARARI: Turkce proper noun ceviri politikasi ---
# Turkce sirket/marka/kisi adlari HICBIR dile cevrilmez. en/de: Turkce yazimi aynen
# kalir. ru/zh: Turkce yazim aynen kalir + parantez icinde o dilin okunusu eklenir.
# DIKKAT: kural bilincli olarak KARAKTER bazli degil ANLAM bazli — "turkce karakter
# iceren kelime" demek, 'icin/değeri' gibi siradan kelimeleri de kilitlerdi.
ISIM_KURALI = {
    "en": "Turkish proper nouns — company names, brands, organizations and people (e.g. Şişecam, Tüpraş, İş Yatırım, Cevdet Yılmaz, Yukarı Adım Kuralı) must stay EXACTLY as written in Turkish: never translate, transliterate or respell them. Ordinary Turkish words that are NOT names must of course still be translated.",
    "de": "Turkish proper nouns — company names, brands, organizations and people (e.g. Şişecam, Tüpraş, İş Yatırım, Cevdet Yılmaz, Yukarı Adım Kuralı) must stay EXACTLY as written in Turkish: never translate, transliterate or respell them. Ordinary Turkish words that are NOT names must of course still be translated.",
    "ru": "Turkish proper nouns — company names, brands, organizations and people (e.g. Şişecam, Tüpraş, İş Yatırım, Cevdet Yılmaz, Yukarı Adım Kuralı) must stay EXACTLY as written in Turkish: never translate or respell them. Additionally, right after the FIRST occurrence of each Turkish proper noun in an item, add its Russian pronunciation in parentheses: Şişecam (Шишеджам), Tüpraş (Тюпраш), Cevdet Yılmaz (Джевдет Ылмаз), İş Yatırım (Иш Ятырым). Ordinary Turkish words that are NOT names must of course still be translated.",
    "zh": "Turkish proper nouns — company names, brands, organizations and people (e.g. Şişecam, Tüpraş, İş Yatırım, Cevdet Yılmaz, Yukarı Adım Kuralı) must stay EXACTLY as written in Turkish: never translate or respell them. Additionally, right after the FIRST occurrence of each Turkish proper noun in an item, add its Chinese phonetic rendering in parentheses: Şişecam (希舍卡姆), Tüpraş (图普拉什), Cevdet Yılmaz (杰夫代特·伊尔马兹), İş Yatırım (伊什·亚特伦). Ordinary Turkish words that are NOT names must of course still be translated.",
}


class Cevirmen:
    """Onbellek + saglayici zinciri (llm -> mock)."""

    def __init__(self, provider: str = "mock", onbellek_yolu: str = "i18n-cache.json"):
        self.provider = provider
        # Onbellek yalnizca gercek saglayicilarda kullanilir; mock/off ciktilari
        # gercek onbellege sizmamali (test isaretleri uretime karismasin).
        self.gecerli_onbellek = provider in ("llm",)
        self.onbellek_yolu = Path(onbellek_yolu if self.gecerli_onbellek
                                  else f"i18n-cache-{provider}.json")
        self.onbellek = {}
        # Elle yazilmis ceviriler (asistan): onbellekten ONCE gelir, kosudan bagimsiz yasar.
        self.elle = {}
        self.elle_yolu = Path("i18n-elle.json")
        if self.elle_yolu.exists():
            try:
                self.elle = json.loads(self.elle_yolu.read_text(encoding="utf-8"))
            except Exception:
                self.elle = {}
        if self.gecerli_onbellek and self.onbellek_yolu.exists():
            try:
                self.onbellek = json.loads(self.onbellek_yolu.read_text(encoding="utf-8"))
            except Exception:
                self.onbellek = {}
        # --- koruma mekanizmalari (2026-09-21: kosu timeout'undan sonra eklendi) ---
        self.baslangic = time.time()
        self.sure_siniri = float(os.environ.get("I18N_SURE_SINIRI_DK", "20")) * 60
        # SAGA LAYAN ZAMAN ASIMI. 2026-10-13: kullanici NVIDIA'i arayuzden test ederken
        # glm-5.3 / glm-5.3-flash / nemotron-3-ultra'nin KALDIRILMIS bir anahtarla calistigini
        # ve ilk cevabin ~2 DAKIKA surdugunu gordu. Tek global 60 sn degeri istegi
        # cevap gelmeden iptal ediyordu; logdaki "The read operation timed out" bu yuzden
        # NVIDIA'in kotasi/yavasligi degil, YANLIS ZAMAN ASIMI'ydi.
        # Yavas ilk cevap veren uca daha fazla süre veriliyor.
        self.yavas_uc = {u.strip() for u in os.environ.get(
            "I18N_YAVAS_UC", "NVIDIA,NVIDIA2,NVIDIA3,NVIDIA4").split(",") if u.strip()}
        self.yavas_timeout = float(os.environ.get("I18N_YAVAS_TIMEOUT", "200"))
        # ORTA hiz: RPM sinirli saglayicilar. 2026-10-13 kullanicinin AMD paneli:
        #   "RPM Limit 20", günde 139 basarili DeepSeek istegi, kota kullanimi %1.97.
        # Yani kota YOK; sorun 20 istek/dk siniri. Bir model basarisiz olup siradaki
        # denendiginde istekler arasi bekleme olmadan arka arkaya gidiyor, AMD kuyruga
        # aliyor ve cevap 30 sn'yi asiyor -> "The read operation timed out".
        # Bu grupta model basina daha cok sure verilir.
        self.orta_uc = {u.strip() for u in os.environ.get(
            "I18N_ORTA_UC", "AMD").split(",") if u.strip()}
        self.orta_timeout = float(os.environ.get("I18N_ORTA_TIMEOUT", "75"))
        self.hizli_timeout = float(os.environ.get("I18N_TIMEOUT", "30"))
        self.istek_timeout = self.hizli_timeout
        self.devre_disi: set[str] = set()      # devre disi saglayici ETIKETLERI (ad; NVIDIA ile NVIDIA2 gibi)
        self.hata_sayaci: dict[str, int] = {}  # gecici hatalar (timeout/429/5xx)
        # Zaman asimi yiyen MODEL -> bu kosuda bir daha denenmez (saglayici basina 1).
        # Canli test: AMD/GLM-5.3-Flash 60 sn sonra dustu, her pencerede tekrar tekrar
        # denenmesi kosuyu uzatirdi.
        self._model_esik: dict[str, str] = {}
        self._model_esik_sayi: dict[str, int] = {}
        # 404 veren MODELLER (ad/model) — bu kosuda bir daha denenmez ama UC
        # yasamaya devam eder (2026-10-21: yanlis model kimligi, ultra calisirken
        # butun NVIDIA ucunu devre disi birakmışti).
        self._bozuk_modeller: set[str] = set()
        self._uc_pay: dict[str, float] = {}   # uc -> bu pencerede basladigi an
        # ADIL SIRA: tamamen bos gecen pencereden sonra zincir basi kaydirilir;
        # saglikli pencerede tercih sirasi korunur (0'a doner).
        self._kaydirma = 0
        self.atlanan_parca = 0
        self.sure_doldu = False
        self.hicbiri_calismadi = False      # ust uste bircok pencere cevrilemedi -> calisan saglayici yok
        self._ust_uste_bos = 0              # ardisik cevrilemeyen pencere sayaci
        self.yeni = 0
        self.onbellekten = 0
        self.elle_adedi = 0
        self.sozlukten = 0
        self.kirilli_elle = 0
        self.reddedilen_ceviri = 0
        # Kosu-bazli harcama sayaci (2026-11-12): ceviri cagrilari bot.llm_call
        # zincirine girmez; kullanim defterindeki "ceviri" satiri buradan beslenir.
        # Kutu semantigi bot._LLM_KOSU_TOKEN ile aynidir: kabul edilmeyen
        # denemelerin token'i dahil GERCEK harcama.
        self.harcama = {"in": 0, "out": 0, "istek": 0}
        self.harcama_uctan = {}
        # Ceviriyi URETEN uc/model (basarili pencerede set edilir). Defter
        # kolonlari bunu yazsin: harcama-baskin secim, basarisiz denemelerin
        # token'iyla islemeyen modeli gosterebiliyordu (2026-11-12 defter
        # bulgusu: deepseek cevirdi, defter GLM yazdi).
        self.harcama_ureten = None

    # -- RPM korumasi ----------------------------------------------------
    def _rpm_bekle(self, ad: str, katsayi: float = 1.0) -> None:
        """Basarisiz bir denemeden sonra bu saglayiciye gore kisa bekleme.

        2026-10-13: AMD panelinde RPM Limit 20. Bir model dustugunde sirayi dogrudan
        denemek istekleri arka arkaya yigiyor, AMD kuyruga aliyor ve sonraki istekler
        de zaman asimina tasiyordu. Bekleme, saglayicinin kendi RPM sinirindan turetilir.
        """
        # NVIDIA (2026-10-21): NIM ucretsiz katmani anahtar basina ~40 RPM;
        # basarisiz denemeden sonra 1.5 sn bekleyip yeniden dener.
        rpm = {"AMD": float(os.environ.get("AMD_RPM", "20")),
               "NVIDIA": float(os.environ.get("NVIDIA_RPM", "40")),
               "NVIDIA2": float(os.environ.get("NVIDIA_RPM", "40"))}.get(ad, 0.0)
        if rpm <= 0:
            return
        sn = (60.0 / rpm) * katsayi
        if sn > 0:
            time.sleep(min(sn, 6.0))

    # -- onbellek --------------------------------------------------------
    @staticmethod
    def _anahtar(dil: str, metin: str) -> str:
        return f"{dil}:{hashlib.sha1(metin.encode('utf-8')).hexdigest()[:20]}"

    def kaydet(self):
        if self.gecerli_onbellek:
            self.onbellek_yolu.write_text(
                json.dumps(self.onbellek, ensure_ascii=False, indent=0, sort_keys=True),
                encoding="utf-8",
            )

    # -- ana giris -------------------------------------------------------
    def cevir_liste(self, metinler: list[str], dil: str) -> list[str]:
        """Metin listesini cevirir; sozluk > onbellek > saglayici sirasi."""
        sonuc: list[str] = []
        bekleyen: list[tuple[int, str]] = []

        for i, m in enumerate(metinler):
            sonuc.append(m)  # yer tutucu
            saf, _onek = metni_ayikla(m)
            if not cevrilecek_mi(saf):
                continue
            if saf in SOZLUK and dil in SOZLUK[saf]:
                sonuc[i] = m.replace(saf, SOZLUK[saf][dil])
                self.sozlukten += 1
                continue
            # Tarihli baslik: "<baslik> - YYYY-MM-DD". Baslik koku SOZLUK'te
            # varsa ceviri deterministik uretilir; onbellege/LLM'e birakilmaz
            # (onbellekteki kimlik ceviri gecerli sayildigi icin de'de baslik
            # Turkce kaliyordu, zh'de sirket adina donusuyordu).
            _bt = BASLIK_TARIH_RE.match(saf)
            if _bt and _bt.group(1) in SOZLUK and dil in SOZLUK[_bt.group(1)]:
                sonuc[i] = m.replace(
                    saf, f"{SOZLUK[_bt.group(1)][dil]} - {_bt.group(2)}")
                self.sozlukten += 1
                continue
            k = self._anahtar(dil, saf)
            if k in self.elle and self.elle[k] and ceviri_gecerli_mi(saf, self.elle[k]):
                # Elle yazilmis ceviri (asistan) en yuksek oncelik: insan denetiminden gecti.
                _saf, onek = metni_ayikla(m)
                sonuc[i] = (onek + self.elle[k]) if onek else self.elle[k]
                self.elle_adedi += 1
                continue
            if k in self.elle:
                self.kirilli_elle += 1
            # onbellekteki deger kaynakla AYNI veya sahte ise gecersiz say
            if k in self.onbellek and self.onbellek[k] and ceviri_gecerli_mi(saf, self.onbellek[k]):
                _saf, onek = metni_ayikla(m)
                sonuc[i] = (onek + self.onbellek[k]) if onek else self.onbellek[k]
                self.onbellekten += 1
                continue
            bekleyen.append((i, saf))

        if bekleyen:
            parcalar = [s for _, s in bekleyen]
            ham = self._saglayici(parcalar, dil)
            for (i, saf), cev in zip(bekleyen, ham):
                # Ceviri yoksa saglayici BOS doner ("").
                # Ama ceviri kaynakla birebir ayni olabilir: sayilar, ticker'lar, kodlar
                # ("BIST 30", "414,75 TL", "RSI"), tablo satirlari. Bunlar GECERLI ceviridir;
                # onbellege yazilmazsa her kosuda bosuna yeniden denenir.
                # --- zehir guardi: kimlik/tirnakli-Turkce/Turkce-harf iceren cikti
                # onbellege YAZILMAZ ve ciktiya konmaz (kaynak metin kalir).
                if not cev or not isinstance(cev, str) or not ceviri_gecerli_mi(saf, cev):
                    if cev:
                        self.reddedilen_ceviri += 1
                    self.atlanan_parca += 1
                    continue
                self.onbellek[self._anahtar(dil, saf)] = cev
                self.yeni += 1
                # metnin basindaki emoji/isaret korunur
                _saf, onek = metni_ayikla(metinler[i])
                sonuc[i] = (onek + cev) if onek else cev
        if dil != "tr":
            sonuc = [sayilari_cevir(s, dil) for s in sonuc]
        return sonuc

    # -- saglayicilar ----------------------------------------------------
    def _saglayici(self, parcalar: list[str], dil: str) -> list[str]:
        if self.provider == "mock":
            return [f"[{DILLER[dil]['ad']}] {p}" for p in parcalar]
        if self.provider == "off":
            return list(parcalar)  # gercek passthrough: hicbir sey eklenmez
        return self._llm(parcalar, dil)

    def _uclari_kur(self) -> list:
        """Saglayici + model listesi (oncelik sirasiyla). Test modu da bunu kullanir.

        Her uc 4'lu demet dondurur: (ad, url, anahtar, modeller).
        - `ad`: log ve devre-disi anahtari. NVIDIA ve NVIDIA2 ayni host'i paylastigi icin
          devre kesici URL'e gore tutulursa biri cok kotalaninca digeri de yanlislikla
          devre disi olurdu. Anahtar benzersiz `ad` etiketidir.
        - `url`: gercek uc (rapor/teshis icin).

        SIRALAMA (2026-10-21 gece kullanici karari — 39663928877 kosusunun dersi):
        NVIDIA ailesi ZINCIRIN BASINA alindi. Onceki duzende (11191aae4) NVIDIA
        yalnizca "son pencere"de izinliydi; AMD timeout'a digince hicbir tasiyici
        kalmiyor, NVIDIA'ya siraya gelmeden kosu cokuyordu. OpenRouter ise zincirin
        onunde gunluk 50 ucretsiz istekligini erkenden yakiyordu. Yeni duzen:
        NVIDIA(+NVIDIA2) -> AMD -> OrcaRouter -> Groq -> intern-ai -> OpenRouter(SON).
        NVIDIA istekleri RPM korumasi + parti araligiyla sinirlidir (I18N_ARALIK_NVIDIA);
        OpenRouter gunluk ~50 ucretsiz istek kaldirabildiginden bilincli olarak SON
        care konumundadir. Devre kesici + hata esigi aynen gecerlidir; zincirdeki son
        aktif uc yavas uc (NVIDIA ailesi) ise "son pencere" modu yine calisir.
        """
        uclar = []
        # ZINCIRIN BASI (2026-11-12 kullanici karari): Mistral — kullanicinin
        # ucretli aboneligi (aylik kredi), stabil. TEK MODEL DeepSeek V4.1 Flash:
        # GLM 5.3 Flash listeden cikarildi (2026-11-12 kullanici karari —
        # "cift para oduyoruz"): multimodal content + read-timeout denemeleri
        # basarisiz de olsa faturalaniyordu; DeepSeek i18n'de saglam kanitli
        # (0.9-1.3 sn / 20 dize). Secret 2026-11-12 gecesi "MISRAL_API_KEY"
        # (yazim hatasi) adiyla da eklendi; eski ad da okunur (duzeltilince cikarilir).
        mistral_taban = os.environ.get("MISTRAL_BASE_URL", "https://api.mistral.ai/v1").rstrip("/")
        mistral_anahtar = os.environ.get("MISTRAL_API_KEY") or os.environ.get("MISRAL_API_KEY", "")
        if mistral_anahtar:
            mistral_modeller = [m.strip() for m in os.environ.get(
                "MISTRAL_MODELS",
                "deepseek-v4-1-flash-1017").split(",") if m.strip()]
            mistral_modeller = list(dict.fromkeys(mistral_modeller))
            uclar.append(("MISTRAL", mistral_taban + "/chat/completions",
                          mistral_anahtar, mistral_modeller))
        # 0) NVIDIA NIM (build.nvidia.com) — ZINCIRIN BASI (2026-10-21 gece karari).
        #    Anahtarlar ayni host'u gosterdiginden devre kesici `ad` ile ayrilir; boylece
        #    biri kotalaninca digeri hizla devreye girer. istek temposu _rpm_bekle +
        #    I18N_ARALIK_NVIDIA ile sinirlanir (NIM ucretsiz katman ~40 RPM/anahtar).
        nvid_taban = os.environ.get("NVID_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
        # NVIDIA SIRASI: nemotron ailesi — hizli olcumler (2026-10-13 test kosumu):
        # ultra 2.3-3.1 sn, super 2.4-3.3 sn. z-ai/glm modelleri 36-97 sn surdugunden
        # ve pencere payini yediginden listeden cikarildi (2026-10-21).
        nvid_varsayilan = ("nvidia/nemotron-3-ultra-550b-a55b,"
                           "nvidia/nemotron-3.5-super-vl-120b-a12b,"   # TAM kimlik; kisa takma ad NIM'de 404
                           "nvidia/nemotron-3-super-120b-a12b")
        for _ad, _ortam in (("NVIDIA", "NVIDIA_API_KEY"), ("NVIDIA2", "NVIDIA2_API_KEY"),
                           ("NVIDIA3", "NVIDIA3_API_KEY"), ("NVIDIA4", "NVIDIA4_API_KEY")):
            nvid_anahtar = os.environ.get(_ortam)
            if not nvid_anahtar and _ad == "NVIDIA":
                nvid_anahtar = os.environ.get("NIM_API_KEY")      # eski adlandirma
            if not nvid_anahtar:
                continue
            nvid_modeller = [m.strip() for m in
                             (os.environ.get("NVID_MODELS") or os.environ.get("NVIDIA_MODELS")
                              or nvid_varsayilan).split(",") if m.strip()]
            nvid_modeller = list(dict.fromkeys(nvid_modeller))
            uclar.append((_ad, nvid_taban + "/chat/completions", nvid_anahtar, nvid_modeller))
        # 1) AMD Radeon Developer Cloud — kullanicinin "bazen calisiyor" dedigi saglayici.
        amd_anahtar = os.environ.get("AMD_API_KEY")
        if amd_anahtar:
            modeller = [m.strip() for m in os.environ.get(
                "AMD_MODELS",
                "DeepSeek-V4-Flash,DeepSeek-V4-Flash-Vision-Exp,"
                "Qwen3.8-Flash-Next,GLM-5.3-Flash").split(",") if m.strip()]
            # Eski tekil degiskenler geriye donuk uyum icin.
            if os.environ.get("AMD_MODEL"):
                modeller.insert(0, os.environ["AMD_MODEL"].strip())
            modeller += [m.strip() for m in os.environ.get(
                "AMD_FALLBACK_MODELS", "").split(",") if m.strip()]
            modeller = list(dict.fromkeys(modeller))
            uclar.append(("AMD", "https://developer.amd.com.cn/radeon/api/v1/chat/completions",
                          amd_anahtar, modeller))
        # 2) OrcaRouter — ucretsiz katman (deepseek/deepseek-v4-flash-free, tencent/hy4-preview-free)
        #    Not: OrcaRouter OpenAI uyumlu; -free ekli modeller kotasi ayri ve ucretsiz.
        orca_taban = os.environ.get("ORCA_BASE_URL", "https://api.orcarouter.ai/v1").rstrip("/")
        for _ad, _ortam in (("OrcaRouter", "ORCAROUTER_API_KEY"),
                            ("OrcaRouter2", "ORCAROUTER2_API_KEY")):
            orca_anahtar = os.environ.get(_ortam)
            if not orca_anahtar:
                continue
            orca_modeller = [m.strip() for m in
                             os.environ.get("ORCA_MODELS",
                                            "deepseek/deepseek-v4-flash-free,tencent/hy4-preview-free").split(",")
                             if m.strip()]
            uclar.append((_ad, orca_taban + "/chat/completions", orca_anahtar, orca_modeller))
        # 3) Groq — KART GEREKTIRMEYEN deneme katmani (Developer Plan).
        #    DIKKAT: Groq'ta OpenRouter gibi ":free" ekli model YOKTUR; her model
        #    normal fiyatlidir. Ekledigin GROQ2 ayni sinirli kotayi paylasir.
        #    Bos bir kutu olmamasi icin varsayilan model gercek bir Groq modelidir.
        groq_taban = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
        for _ad, _ortam in (("Groq", "GROQ_API_KEY"), ("Groq2", "GROQ2_API_KEY")):
            groq_anahtar = os.environ.get(_ortam)
            if not groq_anahtar and _ad == "Groq":
                groq_anahtar = os.environ.get("ALT_API_KEY")     # bot.py'nin eski adi
            if not groq_anahtar:
                continue
            # On ek ONEMLI: Groq tam model adi ister ("gpt-oss-120b" -> 404).
            groq_modeller = [m.strip() for m in os.environ.get(
                "GROQ_MODELS",
                "openai/gpt-oss-120b,openai/gpt-oss-20b,llama-3.3-70b-versatile").split(",")
                if m.strip()]
            uclar.append((_ad, groq_taban + "/chat/completions", groq_anahtar, groq_modeller))
        # 4) intern-ai (TokenPlan + Discovery) — ARTIK ZINCIRIN SONUNA YAKIN.
        #    20-21 Ekim'de discovery hesabi 429 "quota exceeded" verdi; oncelik
        #    konumundayken her pencereyi bos harciyordu. Kotası yenilenirse
        #    devre kesici kendiliginden acar; ama zincir artik NVIDIA'yla baslar.
        disc_taban = os.environ.get("DISCOVERY_BASE_URL",
                                    "https://discovery-api.intern-ai.org.cn/v1").rstrip("/")
        for _ad, _ortam in (("TokenPlan", "TOKENPLAN_API_KEY"), ("Discovery", "DISCOVERY_API_KEY")):
            disc_anahtar = os.environ.get(_ortam)
            if not disc_anahtar:
                continue
            disc_modeller = [m.strip() for m in os.environ.get(
                "DISCOVERY_MODELS",
                # 2026-10-31: deepseek-v4-flash-0731 kalkti, yerine
                # deepseek-v4.1-flash-1017 (kullanici bildirimi — model yenilendi).
                "deepseek-v4.1-flash-1017,glm-5.3,minimax-m3,"
                "deepseek-v4-pro-0813").split(",") if m.strip()]
            # atria-dawn 15.10'da cikarildi: bu planda 404 "not supported by
            # TokenPlan" donduruyor; 404 kalici hatadir ve hesabi devre disi birakir.
            disc_modeller = list(dict.fromkeys(disc_modeller))
            uclar.append((_ad, disc_taban + "/chat/completions", disc_anahtar, disc_modeller))
        # 5) OpenRouter — Nemotron ucretsiz modelleri, ZINCIRIN SONU.
        #    Gunluk ~50 ucretsiz istek/anahtar; zincirin onundayken bu hak erkenden
        #    biterdi (39663928877: OR 429 free-models-per-day). Son care olarak
        #    korunur; iki nemotron modeli de denenir.
        or_taban = os.environ.get("OR_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
        for _ad, _ortam in (("OpenRouter", "OPENROUTER_API_KEY"),
                            ("OpenRouter2", "OPENROUTER2_API_KEY")):
            or_anahtar = os.environ.get(_ortam)
            if not or_anahtar and _ad == "OpenRouter":
                or_anahtar = os.environ.get("OR_API_KEY")
            if not or_anahtar:
                continue
            or_modeller = [m.strip() for m in
                           os.environ.get("OR_MODELS", os.environ.get("OR_MODEL",
                                                                    "nvidia/nemotron-3-ultra-550b-a55b:free,nvidia/nemotron-3.5-super-vl:free")).split(",")
                           if m.strip()]
            uclar.append((_ad, or_taban + "/chat/completions", or_anahtar, or_modeller))
        # Cloudflare Workers AI 2026-10-14'te KALDIRILDI (Free planda buyuk modeller
        # yok); Gemini uclari 2026-10-21'de cikarildi.
        return uclar

    # -- harcama muhasebesi (2026-11-12) -----------------------------------
    def _harcama_ekle(self, uc: str, model: str, kutu: list) -> None:
        """Bir istek baglaminin usage kutusunu kosu harcamasina ekler.

        Kutu, _llm_istek'in usage dict'lerini ekledigi LISTE'dir (bölme
        tekrarında aynı pencere birden çok usage biriktirebilir); JSON
        bozuk olsa bile (parse hatasi firlatsa da) gercek harcama
        kutudadir. Saglayici usage donmediyse kutu bos kalir, istek yine
        sayilir.
        """
        self.harcama["istek"] += 1
        _d = self.harcama_uctan.setdefault(f"{uc}/{model}", [0, 0, 0])
        _d[2] += 1
        for _kutu in kutu or ():
            _i = int(_kutu.get("prompt_tokens") or 0)
            _c = int(_kutu.get("completion_tokens") or 0)
            self.harcama["in"] += _i
            self.harcama["out"] += _c
            _d[0] += _i
            _d[1] += _c

    def harcama_ozeti(self):
        """Defter 'ceviri' satiri icin (saglayici, model, in, out, istek, dagilim).

        Saglayici/model kolonlari CEVIRIYI URETEN uc/modelden gelir
        (harcama_ureten); harcama-baskin secim yalniz hicbir pencere
        basarili olmadiysa yedege dusar. Harcama yoksa None doner.
        Dagilim kolonu istek sayisinin yanina uc-bazli in+out token
        toplamlarini da tasiyor: UÇ/modelxistek(in+out).
        """
        if not self.harcama["istek"]:
            return None
        if self.harcama_ureten:
            _uc, _mdl = self.harcama_ureten
        elif self.harcama_uctan:
            _b = max(self.harcama_uctan.items(),
                     key=lambda kv: (kv[1][0] + kv[1][1], kv[1][2]))
            _uc, _, _mdl = _b[0].partition("/")
        else:
            _uc, _mdl = "-", "-"
        _dagilim = ", ".join(
            f"{ad}x{d[2]}({d[0]}+{d[1]})" for ad, d in sorted(
                self.harcama_uctan.items(), key=lambda x: -(x[1][0] + x[1][1])))
        return (_uc or "-", _mdl or "-", self.harcama["in"],
                self.harcama["out"], self.harcama["istek"], _dagilim)

    def _llm(self, parcalar: list[str], dil: str) -> list[str]:
        hedef = {
            "en": "English", "de": "German", "ru": "Russian", "zh": "Simplified Chinese",
        }[dil]
        sistem = (
            "You are a professional translator for a Turkish finance website. "
            "The user sends a JSON array of strings. Translate EVERY item into " + hedef + ". "
            "Return ONLY a JSON array of the exact same length — no explanations, no markdown fences. "
            "Every element must be a JSON string: escape any double quote as \\\" and never put a raw line break inside a string. "
            "Keep stock tickers (KCHOL, PETKM, THYAO...), numbers, currency amounts, dates and indicator "
            "acronyms (RSI, MACD, EMA, ADX, CCI, WT) exactly as they are. "
            + ISIM_KURALI[dil]
        )
        uclar = self._uclari_kur()
        if not uclar:
            raise SystemExit(
                "[i18n] HATA: --provider llm icin MISTRAL / DISCOVERY / TOKENPLAN / OPENROUTER / ORCAROUTER / OPENCODE anahtarlarindan en az biri gerekli."
            )

        cikti: list[str] = []
        PENCERE = int(os.environ.get("I18N_PENCERE", "10"))  # istek basina dize sayisi (kucuk parti = daha az JSON bozulmasi)
        # Tek pencerede harcanacak max saniye. Cok saglayici sirasiyla zaman asimi
        # yerse (hepsi kotasiz/5xx) pencereyi birakir; yoksa log basilmadan dakikalarca
        # sessiz kalir, kullaniciya "takildi" gibi gorunur.
        # Pencere butcesi en az bir YAVAS ucun zaman asimi kadar olmali; aksi halde
        # NVIDIA'ın 2 dakikalik soguk cevabi (kullanicinin arayuzde dogruladigi gibi)
        # pencere kapisina takilip "pencere zaman asimi" ile atlanirdi.
        PENCERE_ZAMAN_ASIMI = float(os.environ.get(
            "I18N_PENCERE_ASIMI",
            str(min(PENCERE_ASIMI_TAVAN,
                    max(90, self.yavas_timeout + 20, self.orta_timeout + 20)))))
        for bas in range(0, len(parcalar), PENCERE):
            # sure butcesi: asilirsa kalanlari cevirmeden don (site uretimi asla bloke olmasin)
            if time.time() - self.baslangic > self.sure_siniri:
                self.sure_doldu = True
                self.atlanan_parca += len(parcalar) - bas
                print(f"[i18n] sure butcesi doldu ({self.sure_siniri/60:.0f} dk); kalan {len(parcalar)-bas} parca sonraki kosuya birakildi", file=sys.stderr)
                break
            # tum LLM uclari devre disi kaldiysa bosuna beklemeyi birak.
            # Kume boyutlari yerine uc listesinden sayilir: gelecekte LLM olmayan
            # etiketler de devre_disi'ye girebilir.
            olu_uclar = [ad for ad, *_ in uclar if ad in self.devre_disi]
            if uclar and len(olu_uclar) >= len(uclar):
                self.atlanan_parca += len(parcalar) - bas
                print(f"[i18n] tum LLM saglayicilari devre disi ({', '.join(olu_uclar)}); "
                      f"kalan {len(parcalar)-bas} parca atlaniyor", file=sys.stderr)
                break
            dilim = parcalar[bas:bas + PENCERE]
            # Her pencerede kisa ilerleme logu bas: CI logu canli aksar, sessiz
            # "takildi" izlenimi olusmaz.
            print(f"[i18n] {dil}: {bas}/{len(parcalar)} dize (atlanan: {self.atlanan_parca})", flush=True)
            pencere_t0 = time.time()
            self._uc_pay.clear()          # her pencerede uc paylari sifirlanir
            son = None
            son_uc = None
            # ADIL SIRA (2026-10-15): onceki pencere tamamen bos gectiyse zincir bir uc
            # kaydirilir. Sabit sirada basta yavaslayan uc'ler (45 sn'lik pay) pencere
            # butcesini yiyip sondaki saglayicilari HER pencerede kisirdan cikariyordu
            # (log: "pencere zaman asimi (150 sn); kalan saglayicilar bu pencere icin
            # atlandi"). Kaydirma ile bos pencereler sirayla farkli uclari dener;
            # basari elde edilince tercih sirasi geri gelir.
            sira = (uclar[self._kaydirma:] + uclar[:self._kaydirma]) if self._kaydirma else uclar
            # SON PENCERE (2026-10-21 kullanici karari): "nvidia anahtarlari son
            # pencerede calissin". Canli log 21.10: NVIDIA/NVIDIA2 45 sn'lik paya
            # takilip ceviremedi; kosuyu tek basina Gemini tasidi (ayni gun cikarildi).
            # Zincirdeki SON AKTIF uc yavas uc (NVIDIA ailesi) ise: pay kirpilmasi ve
            # pencere butcesi denetimi o uc icin uygulanmaz, tam yavas timeout ile
            # denenir. Devre kesici + hata esigi (HATA_ESIGI) yine gecerlidir.
            aktif_uclar = [a for a in sira if a[0] not in self.devre_disi]
            son_aday = aktif_uclar[-1][0] if aktif_uclar else None
            for ad, url, anahtar, modeller in sira:
                if ad in self.devre_disi:
                    continue
                son_pencere = (ad == son_aday and ad in self.yavas_uc and son is None)
                # UC BASINA PENCERE PAYI (2026-10-13 canli kosum duzeltmesi).
                # Kosu 19:11'de su sekilde coktu:
                #   AMD/DeepSeek-V4-Flash 75 sn -> Vision-Exp 75 sn -> Qwen3.8 75 sn
                #   = 225 sn, sonra "pencere zaman asimi (220 sn); kalan saglayicilar
                #     bu pencere icin atlandi".
                # Yani AMD butun pencereyi yiyince NVIDIA, OpenRouter2, OrcaRouter,
                # Groq HICBIRESI denenmedi. Yavas uc, hizli ve saglam yedekleri
                # engelliyordu. Artik her uc pencere icin sinirli sure alir.
                if ad not in self._uc_pay:
                    self._uc_pay[ad] = time.time()
                uc_t0 = self._uc_pay[ad]
                if not son_pencere and UC_PAYI_SN > 0 and time.time() - uc_t0 > UC_PAYI_SN:
                    print(f"[i18n] '{ad}' pencere payini ({UC_PAYI_SN:.0f} sn) doldurdu; "
                          f"bu uc bu pencerede bir daha denenmiyor", file=sys.stderr)
                    continue
                # Bu pencerede cok zaman gectiyse (saglayicilar sirayla zaman asimi
                # yiyor) kalan saglayicilari denemeden pencereyi birak -> log canli
                # akmaya devam eder, "takildi" izlenimi olusmaz.
                if not son_pencere and time.time() - pencere_t0 > PENCERE_ZAMAN_ASIMI:
                    print(f"[i18n] pencere zaman asimi ({PENCERE_ZAMAN_ASIMI:.0f} sn); "
                          f"kalan saglayicilar bu pencere icin atlandi", file=sys.stderr)
                    break
                for model in modeller:
                    # Bu kosuda 404 ile cikarilmis modeli tekrar deneme (uc yasar).
                    if f"{ad}/{model}" in self._bozuk_modeller:
                        continue
                    # PENCERE PAYI TEKRAR: model dongusunun basinda olmak ZARUNLU.
                    # Yalnizca uc basinda bir kez kontrol etmek yetmiyordu: uc
                    # basindaki kontrol gecmis olur, sonraki modeller sinirsiz
                    # deneniyordu (canli kosumda AMD 3 modeli arka arkaya denedi).
                    if not son_pencere and UC_PAYI_SN > 0 and time.time() - uc_t0 > UC_PAYI_SN:
                        print(f"[i18n] '{ad}' pencere payini ({UC_PAYI_SN:.0f} sn) doldurdu; "
                              f"bu uc bu pencerede bir daha denenmiyor", file=sys.stderr)
                        break
                    # Yavas uc (NVIDIA) daha cok zaman alir; hizlilere 30 sn yeter.
                    zaman_asimi = (self.yavas_timeout if ad in self.yavas_uc
                                   else self.orta_timeout if ad in self.orta_uc
                                   else self.hizli_timeout)
                    # ISTEK ZAMAN ASIMINI KALAN PAYA SIINIRLA (2026-10-13 canli kosum).
                    # Canli log:
                    #   19:48:37 'AMD' payini (45 sn) doldurdu
                    #   19:51:57 'NVIDIA' payini (45 sn) doldurdu   (3 DAKIKA 20 SN!)
                    # NVIDIA'nin istek zaman asimi 200 sn, payi ise 45 sn. Yani tek
                    # bir istek payin 4 kati kadar bekliyor, pencere butcesi (150 sn)
                    # AMD + NVIDIA tarafindan tuketiliyor ve 1.9 sn'de cevap veren
                    # OpenRouter2'YE HIC SIRA GELMIYORDU. Artik istek, kalan paya
                    # gore kirpilir: hicbir uc pencereyi tek basina yiyemez.
                    if UC_PAYI_SN > 0 and not son_pencere:
                        kalan_pay = UC_PAYI_SN - (time.time() - uc_t0)
                        if kalan_pay <= 5:
                            break
                        zaman_asimi = min(zaman_asimi, max(10.0, kalan_pay))
                    # MODEL BASINA KISA YOL (2026-10-13): canli testte AMD'nin
                    # GLM-5.3-Flash'i 60 sn sonra zaman asimina dustu. Bir model
                    # yanit vermediginde butun sureyi harcayarak siradaki modele
                    # gecmek yerine kisa bir esik uygulanir; esigi gecen model
                    # bu saglayici icin bir daha denenmez (donem ici).
                    # Canli olcum: DeepSeek-V4-Flash 2 sn, Qwen3.8-Flash-Next 7 sn.
                    if self._model_esik.get(ad) == model:
                        continue
                    try:
                        _t0 = time.time()
                        kutu: list = []   # usage dict'leri; bolme tekrarinda birden cok eleman birikebilir
                        try:
                            aday = self._llm_istek_dayanikli(url, anahtar, model, sistem, dilim, zaman_asimi, kutu)
                        finally:
                            self._harcama_ekle(ad, model, kutu)
                        if aday and len(aday) == len(dilim):
                            son = aday
                            son_uc = ad
                            self.harcama_ureten = (ad, model)
                            # BASARILI PENCEREDE KAZANAN UC/MODEL LOGA YAZILIR (2026-10-15):
                            # basarili istekler sessizdi; hangi saglayicinin canli oldugu
                            # yalnizca hata aninda anlasiliyordu (kullanicinin istegi).
                            print(f"[i18n] {ad}/{model}: {len(dilim)} dize cevrildi "
                                  f"({time.time() - _t0:.1f} sn)", flush=True)
                            # BASARI SAYACI SIFIRLAR. Canli kosum 13.10'da gosterdi:
                            # AMD ilk 60 dizeyi sorunsuz cevirdi, TEK bir zaman asimi
                            # sonrasi model "bu kosuda bir daha denenmez" ile o kosuda
                            # tamamen devre disi kaldi ve geri kalan her sey atlandi.
                            self.hata_sayaci[ad] = 0
                            self._model_esik.pop(ad, None)
                            break
                    except urllib.error.HTTPError as hata:
                        kod = hata.code
                        # hata govdesini de yaz: 403/402'nin gercek sebebi (anahtar mi, model mi, bolge mi) gorunsun
                        try:
                            govde_hata = hata.read().decode("utf-8", errors="replace")[:200]
                        except Exception:
                            govde_hata = ""
                        print(f"[i18n] LLM hatasi ({ad}/{model}): HTTP {kod} :: {govde_hata}", file=sys.stderr)
                        if kod == 404:
                            # 404 = BU MODEL bu saglayicida yok (NIM'de yanlis kimlik
                            # "404 page not found" doner). Ucu oldurme, modeli bu
                            # kosu icin listeden cik (2026-10-21 duzeltmesi: yanlis
                            # takma ad, calisan ultra'yu da beraber goturuyordu).
                            self._bozuk_modeller.add(f"{ad}/{model}")
                            print(f"[i18n] model bu kosuda cikarildi (HTTP 404): {ad}/{model}; "
                                  f"uc calismaya devam eder", file=sys.stderr)
                            son = None
                            continue
                        if kod in (401, 402, 403):           # kalici: anahtar/kota/yetki — UC duzeyinde
                            self.devre_disi.add(ad)
                            print(f"[i18n] saglayici devre disi: {ad} (HTTP {kod})", file=sys.stderr)
                            break
                        if kod == 429:                        # hiz siniri: bekle, bir kez daha dene
                            # 429 = gecici yogunluk. Saglayiciyi hemen devre disi BIRAKMA.
                            # AMA: "Limit Exhausted / reset at ..." gibi KALICI kota tukenmesinde
                            # bekleyip tekrar denemek israf -> saglayiciyi hemen devre disi birak.
                            if _kalici_kota_mi(govde_hata):
                                self.devre_disi.add(ad)
                                print(f"[i18n] kota tukendi ({ad}/{model}) :: {govde_hata[:120]}", file=sys.stderr)
                                break
                            # YUMUSAK 429 SAYACI (2026-10-13): bu dal sayaci hic artirmiyordu,
                            # bu yuzden ucretsiz katmanlar (OrcaRouter) her pencerede 30 sn
                            # bekleyip tekrar tekrar deniyor, "tum saglayicilar devre disi"
                            # kontrolu hiç tetiklenmiyor ve kosu 60 dakika suruyordu.
                            self.hata_sayaci[ad] = self.hata_sayaci.get(ad, 0) + 1
                            if self.hata_sayaci[ad] >= HATA_ESIGI:
                                self.devre_disi.add(ad)
                                print(f"[i18n] saglayici devre disi ({HATA_ESIGI} x 429): {ad}", file=sys.stderr)
                                break
                            bekle = min(float(hata.headers.get("Retry-After") or 6), 30)
                            print(f"[i18n] 429 hiz siniri ({ad}/{model}); {bekle:.0f} sn bekleniyor", file=sys.stderr)
                            time.sleep(bekle)
                            try:
                                kutu2: list = []
                                try:
                                    aday = self._llm_istek_dayanikli(url, anahtar, model, sistem, dilim, zaman_asimi, kutu2)
                                finally:
                                    self._harcama_ekle(ad, model, kutu2)
                                if aday and len(aday) == len(dilim):
                                    son = aday
                                    son_uc = ad
                                    self.harcama_ureten = (ad, model)
                                    print(f"[i18n] {ad}/{model}: {len(dilim)} dize cevrildi (429 sonrasi)", flush=True)
                                    break
                            except Exception:
                                pass
                            son = None
                            continue
                        self.hata_sayaci[ad] = self.hata_sayaci.get(ad, 0) + 1
                        if self.hata_sayaci[ad] >= HATA_ESIGI:
                            self.devre_disi.add(ad)
                            print(f"[i18n] saglayici devre disi ({HATA_ESIGI} hata): {ad}", file=sys.stderr)
                            break
                        son = None
                    except Exception as hata:
                        print(f"[i18n] LLM hatasi ({ad}/{model}): {hata}", file=sys.stderr)
                        # RPM KORUMASI (2026-10-13): AMD panelinde "RPM Limit: 20".
                        # Bir model basarisiz olunca hemen siradaki deneniyordu; istekler
                        # arka arkaya gidince AMD kuyruga alip cevabi geciktiriyor ve
                        # zincir zaman asimina tasiyordu. Basarisiz denemeden sonra kisa
                        # bir bekleme RPM payini korur.
                        self._rpm_bekle(ad)
                        # Zaman asimi GECICIDIR. Canli kosum 13.10'da gosterdi:
                        # AMD 60 dize sorunsuz cevirdi, sonra tek bir zaman asimi
                        # modeli "bu kosuda bir daha denenmez" ile tamamen devre disi
                        # birakti ve kalan her sey atlandi (atlanan: 61, 62, 63...).
                        # Duzeltme: esik KALICI degil; asagidaki dongu kendiliginden
                        # sifirlar. Model ancak ardisik 2 zaman asiminin ardindan atlanir.
                        if isinstance(hata, (TimeoutError, socket.timeout)):
                            self._model_esik[ad] = model
                            self._model_esik_sayi[ad] = self._model_esik_sayi.get(ad, 0) + 1
                            if self._model_esik_sayi[ad] >= MODEL_ESIGI_ADET:
                                print(f"[i18n] model gecici olarak atlandi "
                                      f"({self._model_esik_sayi[ad]} x zaman asimi): {ad}/{model}",
                                      file=sys.stderr)
                        self.hata_sayaci[ad] = self.hata_sayaci.get(ad, 0) + 1
                        if self.hata_sayaci[ad] >= HATA_ESIGI:
                            self.devre_disi.add(ad)
                            print(f"[i18n] saglayici devre disi ({HATA_ESIGI} hata): {ad}", file=sys.stderr)
                            break
                        son = None
                if son:
                    break
            # PENCERE SONU: gecici engelleri birak (2026-10-13 canli kosum duzeltmesi).
            # Model esigi ve ardisik-hata sayaci kalici degildir. Aksi halde AMD 60 dize
            # cevirdikten sonra tek bir zaman asimi modeli tum kosu boyunca olduruyordu.
            # Sifirlama yalnizca ARDISIK (consecutive) hata mantigini korur: art arda
            # basarisiz pencerelerde sayac birikir ve devre kesici yine devreye girer.
            if son_uc:
                self._model_esik_sayi.pop(son_uc, None)
                self._model_esik.pop(son_uc, None)
            if not son:
                self.atlanan_parca += len(dilim)
                self._ust_uste_bos += 1
                # bos pencere: sonraki pencere zinciri bir uc kaydir (adil sira)
                if uclar:
                    self._kaydirma = (self._kaydirma + 1) % len(uclar)
                # 2 pencere ust uste hicbir saglayicidan sonuc gelmediyse (tumu kota/
                # zaman asimi/5xx) bosuna beklemeyi birak: kalan sayfalari erken birak.
                if self._ust_uste_bos >= BOS_PENCERE_ESIGI and (time.time() - self.baslangic) >= BOS_SURE_ESIGI_SN:
                    self.hicbiri_calismadi = True
                    # Negatif sayi yaziliyordu (bas+PENCERE sonu gecmis olabiliyor).
                    kalan = max(0, len(parcalar) - bas - PENCERE)
                    print(f"[i18n] {self._ust_uste_bos} pencere ust uste cevrilemedi; hicbir saglayici su an calismiyor. "
                          f"Kalan {kalan} parca erken birakildi.", file=sys.stderr)
                    break
            else:
                self._ust_uste_bos = 0
                self._kaydirma = 0        # basari: tercih sirasi geri gelsin
            # DIKKAT: cevrilemeyen parca icin kaynak metin yerine BOS dondurulur.
            # (Aksi halde cagiran taraf bunu "cevrildi" sanip onbellege yazar ve bir daha denemez.)
            cikti.extend(son if son else [""] * len(dilim))
            # hiz sinirina karsi ara: AMD 20/dk -> uzun; discovery 50 RPM (panel, 15.10)
            # -> 1.5 sn ~ 40/dk guvenli marj; digerleri genel
            if bas + PENCERE < len(parcalar):
                if son_uc == "AMD":
                    # AMD 20 istek/dk -> istekler arasi ~3 sn (canli test: 2-7 sn/yanit)
                    aralik = float(os.environ.get("I18N_ARALIK_AMD", "3.5"))
                elif son_uc in ("NVIDIA", "NVIDIA2"):
                    # NVIDIA ~40 RPM/anahtar (ucretsiz katman) -> 1.5 sn guvenli marj
                    aralik = float(os.environ.get("I18N_ARALIK_NVIDIA", "1.5"))
                elif son_uc in ("Discovery", "TokenPlan"):
                    aralik = float(os.environ.get("I18N_ARALIK_DISCOVERY", "1.5"))
                else:
                    aralik = float(os.environ.get("I18N_ARALIK", "1.0"))
                if aralik > 0:
                    time.sleep(aralik)
        return cikti

    @staticmethod
    def _llm_istek(url, anahtar, model, sistem, dilim, timeout=30, usage_kutusu=None):
        istek_govdesi = {
            "model": model,
            "messages": [
                {"role": "system", "content": sistem},
                {"role": "user", "content": json.dumps(dilim, ensure_ascii=False)},
            ],
            "temperature": 0.2,
        }
        # Z.AI: glm-5.3 ailesi dusunmeyi kapatmiyor (kod 1210) -> alani hic gondermeyelim.
        # glm-5.3 ailesi daima dusunur; "disabled" 400/1210 verir -> dusuk
        # dusunme (kota icin en ucuzu). Diger modellerde dusunme kapali.
        if "z.ai" in url:
            istek_govdesi["thinking"] = {"type": "low" if model.startswith("glm-5.3") else "disabled"}
        # Mistral prompt-cache ipucu (docs.mistral.ai; bot.py'deki kararla ayni
        # anahtar): i18n isteklerinin sabit sistem mesaji cache'lenirse cached
        # input fiyati GLM'de 5x, DeepSeek'te 43x ucuz (2026-11-12 kota hesabi).
        if "mistral.ai" in url:
            istek_govdesi["prompt_cache_key"] = "borsa-raporlari-uretim"
        # intern-ai discovery: derin dusunmeyi kapat (yukaridaki stil zinciri; 400'e
        # karsi MODEL bazinda kendini iyilestirir — reddedilen stil bu modelde bir
        # daha denenmez, diger modeller etkilenmez).
        dusunme_stili = _disc_dusunme_kapat(istek_govdesi, model) if "intern-ai.org.cn" in url else None
        while True:
            govde = json.dumps(istek_govdesi).encode("utf-8")
            istek = urllib.request.Request(url, data=govde, headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {anahtar}",
            })
            try:
                with urllib.request.urlopen(istek, timeout=timeout) as yanit:
                    veri = json.loads(yanit.read().decode("utf-8"))
                if dusunme_stili and model not in _disc_calisan_stil:
                    _disc_calisan_stil[model] = dusunme_stili      # dogrulandi; bu model artik yalnizca bunu ekler
                break
            except urllib.error.HTTPError as _h:
                if dusunme_stili and _h.code == 400:
                    # parametrenin o model tarafindan reddedilmesi en olasi sebep
                    # (glm-5.3 "disabled"i 400/bos govde ile red ediyor — z.ai bulgusu).
                    # Govde anahtar kelime tasimasa da bu varsayim güvenli: butun
                    # stiller reddedilirse ciplak istek kullanilir, onceki davranisa doner.
                    print(f"[i18n] discovery dusunme-kapama stili bu modelde reddedildi "
                          f"({dusunme_stili}/{model}); siradaki stil deneniyor", file=sys.stderr)
                    _disc_reddedilen_stiller.add(f"{dusunme_stili}|{model}")
                    for _ad, _alan, _ in _DISC_DUSUNME_STILLERI:
                        if _ad == dusunme_stili:
                            istek_govdesi.pop(_alan, None)
                    dusunme_stili = _disc_dusunme_kapat(istek_govdesi, model)
                    if dusunme_stili:
                        continue
                raise
        if usage_kutusu is not None and isinstance(veri.get("usage"), dict):
            usage_kutusu.append(veri["usage"])
        _icerik = veri["choices"][0]["message"]["content"]
        if isinstance(_icerik, list):
            # Parcali content (multimodal modellerde goruldu — Mistral'daki
            # zai-glm-5-3-flash soyle donduruyor): [{"type": "text", "text": ...},
            # ...] -> metin parcalari birlestirilir; string'de degisiklik yok.
            _icerik = "".join(p.get("text") or "" for p in _icerik if isinstance(p, dict))
        icerik = _icerik.strip()
        sonuc = Cevirmen._json_ayikla(icerik, len(dilim))
        if not isinstance(sonuc, list) or len(sonuc) != len(dilim):
            raise ValueError("LLM ciktisi ayristirilamadi")
        return [x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in sonuc]

    @staticmethod
    def _json_ayikla(icerik: str, beklenen: int):
        """LLM ciktisindan ceviri listesini dayanikli sekilde cikarir (yaygin JSON bozulmalarini onarir)."""
        metin = icerik.strip()
        metin = re.sub(r"^```(?:json)?\s*", "", metin)
        metin = re.sub(r"\s*```$", "", metin)
        adaylar = [metin]
        try:
            i, j = metin.index("["), metin.rindex("]")
            adaylar.append(metin[i:j + 1])
        except Exception:
            pass
        for aday in adaylar:
            try:  # strict=False: dize icindeki ham satir sonu / kontrol karakterine izin ver
                d = json.loads(aday, strict=False)
                if isinstance(d, list) and len(d) == beklenen:
                    return d
            except Exception:
                pass
            try:  # sondaki fazla virgulleri temizle
                d = json.loads(re.sub(r",\s*([\]\}])", r"\1", aday), strict=False)
                if isinstance(d, list) and len(d) == beklenen:
                    return d
            except Exception:
                pass
        if _json_repair_kurtar is not None:  # eksik virgul / kacissiz tirnak kurtarici
            try:
                d = _json_repair_kurtar(metin, return_objects=True)
                if isinstance(d, list) and len(d) == beklenen:
                    return [x if isinstance(x, str) else json.dumps(x, ensure_ascii=False) for x in d]
            except Exception:
                pass
        satirlar = []  # son care: satir tabanli ('1. ceviri' / '"ceviri",')
        for s in metin.splitlines():
            s = s.strip().rstrip(",")
            if not s or s in ("[", "]"):
                continue
            m = re.match(r'^(?:\d+\s*[\.\)]\s*)?"?(.*?)"?$', s, re.S)
            if m and m.group(1).strip():
                satirlar.append(m.group(1))
        return satirlar if len(satirlar) == beklenen else None

    @classmethod
    def _llm_istek_dayanikli(cls, url, anahtar, model, sistem, dilim, timeout=30, usage_kutusu=None):
        """Parti bozulursa ikiye bolup yeniden dener; kucuk partilerde JSON bozulmasi cogu kez kaybolur."""
        try:
            return cls._llm_istek(url, anahtar, model, sistem, dilim, timeout, usage_kutusu)
        except (json.JSONDecodeError, ValueError):
            if len(dilim) <= 1:
                raise
            orta = len(dilim) // 2
            a = cls._llm_istek_dayanikli(url, anahtar, model, sistem, dilim[:orta], timeout, usage_kutusu)
            b = cls._llm_istek_dayanikli(url, anahtar, model, sistem, dilim[orta:], timeout, usage_kutusu)
            if a and b and len(a) == orta and len(b) == len(dilim) - orta:
                return list(a) + list(b)
            raise

def metni_ayikla(metin: str) -> tuple[str, str]:
    """'📅 Takvim' -> ('Takvim', '📅 '): bastaki emoji/isaretleri ayirir."""
    m = re.match(r"^([^\wÇĞİÖŞÜçğıöşü]*)(.*)$", metin, re.S)
    if m:
        return m.group(2), metni_boslukla(m.group(1))
    return metin, ""


def metni_boslukla(onek: str) -> str:
    return (onek + " ") if onek and not onek.endswith((" ", "\u00a0")) else onek


# Ticker / kur / gosterge gibi sayisal metinler ceviriye GONDERILMEZ.
# (Sayi bicimi ayrica sayilari_cevir ile duzeltilir; fiyatin LLM'e gitmesi risklidir.)
BIRIMLER = ("TL", "TRY", "USD", "EUR", "RSI", "MACD", "EMA", "SMA", "ADX", "CCI", "WT")

# --- zehir guardi (2026-10-05): onbellek/elle girdilerinin icine sizan sahte
# ceviriler (kaynagin birebir kendisi, tirnak icine alinmis Turkce, bozuk kod)
# tarih boyunca sayfalarda yasamisti. Okuma ve yazma yollarinda tek fonksiyon
# ile engellenir; kimlik ceviri "reddi" ciktiyi degistirmez, yalnizca yeniden
# deneme maliyeti getirir (cevrilebilir dizeler icin dogru davranis).
TURKCE_OZEL_RE = re.compile(r"[çğışİÇĞİŞ]")   # u/ö bilinçli hariç: Almanca ile paylasilir
ALINTI_KARAKTERLERI = "\"'«»“”‘’"
# Turkce harf iceren ama gecerli olan degerler (kurum/urun adlari)
OZEL_ADLAR = ("İş Yatırım", "Yeni Şafak", "Tüpraş", "Doğuş Otomotiv", "Sasa Şeker",
              "Şimşek", "Türkiye Varlık Fonu")


# Kimlik-istisnasi kaynak kalibi: yalnizca ASCII-Latin harf/rakam + teknik isaretler.
KIMLIK_KAYNAK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,%()&/+\-–—:%·•]*$")
# Yapisal isaret: icinde rakam ya da teknik ayirac tasiyan kaynaklar (tarih-dosya
# adlari, gosterge adlari, "Stoch %K" gibi) Turkce cumle degildir.
KIMLIK_YAPISAL_RE = re.compile(r"[\d()./%:–—-]")
# Yapisal isaret tasimayan ama aynen kalmasi dogru tek-kelimelik yabanci adlar.
KIMLIK_ISTISNA = {"english", "deutsch", "stop", "chart", "trend"}


def _kimlik_ceviri_gecerli_mi(saf: str) -> bool:
    """Kaynak kendisi Turkce olmayan kisa teknik/yabanci dizede kimlik ceviri gecerli mi?

    Kural (2026-10-21): ASCII-Latin disinda hicbir harf yok (Turkce ozel karakter
    YOK), uzunluk <= 64, ve ya (a) icinde rakam/teknik isaret var, ya (b) tek
    kelime ve bilinen istisna listesinde. Turkce cumleler bu kaliba giremez
    (uzunluk + Turkce karakter + kural yapisi); bu yuzden zehir-guardi'nin
    asil hedefi olan tembel eko'yu korumaya devam eder.
    """
    s = (saf or "").strip()
    if not s or len(s) > 64:
        return False
    if not KIMLIK_KAYNAK_RE.match(s):
        return False
    if TURKCE_OZEL_RE.search(s):
        return False
    if KIMLIK_YAPISAL_RE.search(s):
        return True
    return len(s.split()) == 1 and s.lower() in KIMLIK_ISTISNA


def ceviri_gecerli_mi(saf: str, cev: str) -> bool:
    """Onbellek/elle/saglayici ciktisinin sahte-ceviri olup olmadigini ayirt eder.

    2026-10-15 ONCESI: ciktida tek bir ç/ğ/ı/ş/İ bile varsa RED ediliyordu. Canli
    veri bunun yanlis-pozitif yangini oldugunu gosterdi (gunluk 1084 red): dogru
    ceviriler Turkce proper noun tasiyor — "Cevdet Yılmaz", "Yukarı Adım Kuralı",
    "Şişecam" — model bunlari cevirmeden korur, kaynak dizelerde bu adlar her yerde.
    YENI KURAL: turkce ozel karakterli kelime, KAYNAKTA gecen bir kelimenin kokunu
    tasiyorsa (proper noun/türetilmis hali) muaf; kaynakta olmayan yeni turkce kelime
    varsa ceviri turkce kalmis demektir -> red. Ek olarak ard arda >= 8 token'i tamamen
    kaynakta olan koşu varsa cikti kaynagin eko'sudur -> red (zehir guardi'nin asil
    hedefi: onbellege sizan birebir kaynak).
    Kimlik ceviri (kaynakla birebir ayni): 2026-10-21'e kadar HER kosulda gecersizdi.
    Ama kaynagin kendisi Turkce olmayan kisa teknik/yabanci dizeyse kimlik GECERLI
    ceviridir ("English", "CCI (Commodity Channel Index)", "Stoch %K",
    "2026-09-09-derin-analiz") — yoksa bu segmentler her kosuda yeniden cevrilip
    reddediliyor, onbellege yazilamiyor ve kuyruktan HIC dusmuyordu (tam-site
    yoklamasi: 7.387 segment×dil bu capta; kullanicinin elle teslimi de bu yuzden
    her kosuda yeniden deniyordu). Istisna _kimlik_ceviri_gecerli_mi'de."""
    if not isinstance(cev, str):
        return False
    v = cev.strip().strip(ALINTI_KARAKTERLERI).strip()
    if not v:
        return False
    if v == saf.strip():
        return _kimlik_ceviri_gecerli_mi(saf)
    v_kelimeler_ory = re.findall(r"[^\W\d_]+(?:[‘’\-][^\W\d_]+)*", v, re.UNICODE)
    v_kelimeler = [w.lower() for w in v_kelimeler_ory]
    s_kelimeler = {w.lower() for w in
                   re.findall(r"[^\W\d_]+(?:[‘’\-][^\W\d_]+)*", saf)}
    # 1) TURKCE KELIME TESTI: kaynakta koku tasimayan yeni turkce kelime -> red
    for w in set(v_kelimeler):
        if TURKCE_OZEL_RE.search(w) and w not in s_kelimeler:
            if any(ad in v for ad in OZEL_ADLAR):
                continue        # beyaz liste (Is Yatirim, Tupras...) muafiyeti korunur
            if not any(w.startswith(k) or k.startswith(w)
                       for k in s_kelimeler if len(k) >= 3):
                return False
    # 2) EKO TESTI: ard arda >= 8 token’i kaynakta birebir bulunan kosu -> red.
    # Tamami buyuk harf olan token’lar (hisse kodlari: BINBN, BTCIM...) SAYILMAZ:
    # KAP duyuru satirlarinda 40 kod dogru ceviride de birebir kalir ve 8’lik
    # kosuyu doldurup haksiz red uretir (15.10 bulgusu).
    kosu = 0
    for w_ory in v_kelimeler_ory:
        if w_ory.isupper():
            continue        # hisse kodlari sayilmaz (15.10 bulgusu)
        if not any(c.islower() for c in w_ory):
            # Buyuk/kucuk harf ayrimi olmayan token (CJK vb.): kaynakta
            # bulunamiyorsa kosuyu KIRAR — aksi halde zh/ja gibi alfabelerde
            # veri-yogun gercek ceviriler haksiz ekol-redi alir (24.10 bulgusu:
            # 8x StochK zinciri Cinli metinde kosuyu doldurdu).
            if w_ory.lower() not in s_kelimeler:
                kosu = 0
            continue
        kosu = kosu + 1 if w_ory.lower() in s_kelimeler else 0
        if kosu >= 8:
            return False
    return True


def sayisal_mi(metin: str) -> bool:
    temiz = re.sub(r"[\d\.,%+\-–—()\[\]/|:;·•₺$€°\s]", "", metin)
    if not temiz:
        return True
    return len(temiz) <= 4 and temiz.upper() in BIRIMLER


def cevrilecek_mi(metin: str) -> bool:
    m = metin.strip()
    if len(m) < 2:
        return False
    if m in ZORLA_CEVIR:
        return True
    if SAYI_RE.match(m) or TICKER_RE.match(m) or KISALTMA_RE.match(m):
        return False
    if sayisal_mi(m):        # fiyat, yuzde, oran, "TL" iceren sayisal metin
        return False
    # en az bir harf olmali
    return bool(re.search(r"[A-Za-zÇĞİÖŞÜçğıöşüА-Яа-я]", m))


# ----------------------------------------------------------------------------
# 4) HTML DONUSTURUCU
# ----------------------------------------------------------------------------


class MetinToplayici(HTMLParser):
    """Sayfayi tarar, cevrilecek metin/ozellik parcalarini toplar ve
    yerlerine ⟦n⟧ yer tutucusu koyar."""

    def __init__(self, dil: str = "tr"):
        super().__init__(convert_charrefs=True)
        self.dil = dil
        self.parcalar: list[dict] = []
        self.cikti: list[str] = []
        self.korunan = 0  # script/style derinligi
        self._ic_meta = False

    def _kaydet(self, metin: str, tur: str) -> int:
        self.parcalar.append({"kaynak": metin, "tur": tur})
        return len(self.parcalar) - 1

    # -- etiketler --
    def handle_starttag(self, tag, attrs):
        ham = self.get_starttag_text() or f"<{tag}>"
        if tag in ("script", "style"):
            self.korunan += 1
            self.cikti.append(ham)
            return
        kapanis = ham.endswith("/>")
        govde = ham[:-2] if kapanis else ham[:-1]

        icerik_izi = ICERIK_META_RE.match(govde + ">") is not None

        def degistir(m):
            ad, deger = m.group(1), m.group(2)
            if ad == "content" and not icerik_izi:
                return m.group(0)
            saf, onek = metni_ayikla(deger)
            if not cevrilecek_mi(saf):
                # ceviriye gitmiyor ama sayi bicimi yine de duzeltilir (fiyat, yuzde…)
                return f'{ad}="{sayilari_cevir(deger, self.dil)}"'
            i = self._kaydet(deger, "ozellik")
            return f'{ad}="⟦{i}⟧"'

        desen = r'(?<![\w-])(' + "|".join(re.escape(a) for a in OZELLIK_ANAHTARLARI) + r')="([^"]*)"'
        yeni = re.sub(desen, degistir, govde)
        self.cikti.append(yeni + ("/>" if kapanis else ">"))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.korunan:
            self.korunan -= 1
        self.cikti.append(f"</{tag}>")

    def handle_data(self, veri):
        if self.korunan:
            self.cikti.append(veri)  # script/style -> dokunma
            return
        saf, _onek = metni_ayikla(veri)
        if not cevrilecek_mi(saf):
            # ceviriye gitmeyen sayisal metinlerde de sayi bicimi duzeltilir
            self.cikti.append(_kacir(sayilari_cevir(veri, self.dil)))
            return
        i = self._kaydet(veri, "metin")
        self.cikti.append(f"⟦{i}⟧")

    def handle_comment(self, veri):
        self.cikti.append(f"<!--{veri}-->")

    def handle_decl(self, decl):
        self.cikti.append(f"<!{decl}>")

    def handle_pi(self, veri):
        self.cikti.append(f"<?{veri}>")

    def bilinmeyen(self, veri):
        self.cikti.append(veri)


def _kacir(metin: str) -> str:
    return metin.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


YER_TUTUCU_RE = re.compile(r"⟦(\d+)⟧")


DIL_SW_RE = re.compile(r'<nav class="dil-linkler".*?</nav>', re.S)
DIL_SW_TOKEN = "<!--@@DIL_SW@@-->"

# Eski (Puter tabanli) anlik ceviri kutusu: sablon guncellenmeden uretilmis sayfalarda
# bu blok bulunursa gercek dil baglantilarina cevrilir (gecis kolayligi).
ESKI_WIDGET_RE = re.compile(
    r'<select id="dil-sec".*?</select>\s*<span id="ceviri-durum".*?</span>\s*<script>.*?</script>',
    re.S,
)
DIL_STIL = (
    "<style>.dil-linkler{display:flex;gap:10px;align-items:center;font-size:12.5px;flex-wrap:wrap}"
    ".dil-linkler a{color:var(--muted);text-decoration:none;border-bottom:1px solid transparent}"
    ".dil-linkler a:hover{color:var(--accent);border-bottom-color:var(--accent)}"
    ".dil-linkler a.aktif{color:var(--accent);font-weight:600}</style>"
)
DIL_ADLARI = (
    ("tr", "tr", "Türkçe"),
    ("en", "en", "English"),
    ("de", "de", "Deutsch"),
    ("ru", "ru", "Русский"),
    ("zh", "zh-Hans", "简体中文"),
)


def _tr_yolu(rel: Path) -> str:
    """Cevirilmis dosya yolunun TR karsiligini turetir
    (en/stocks/GARAN.html -> hisse/GARAN; de/index.html -> '').
    25.10 bulgusu: eski kod ceviri yolunu dogrudan slug_degistir'e veriyordu;
    '/en/' oneki baska dilde korunmayan onek oldugundan '/en/en/stocks',
    '/de/en/stocks' gibi 404 adresler uretiliyordu (dil degistirici ana
    sayfaya dusuyor hissi). 30.10: cozumleyici dil_yollari.tr_yolu'ya tasindi;
    bolum index'leri de ({dil}/{yol}/index.html) taninir."""
    return tr_yolu(rel)


def dil_switcher_html(rel: Path, aktif: str, kok: Path = Path(".")) -> str:
    """Dil degistirici blogu: ayni sayfanin her dildeki surumune gercek baglanti.
    Baglantilar TR karsiligindan turetilir; hedef dosya agacta yoksa bolum
    hub'ina, o da yoksa dil ana sayfasina duser — secici 404 uretmez."""
    y0 = _tr_yolu(rel)
    parcalar = [DIL_STIL, '<nav class="dil-linkler" aria-label="Sayfa dili seçin">',
                '<span aria-hidden="true">🌐</span>']
    for kod, hl, ad in DIL_ADLARI:
        url = hedef_url(y0, "" if kod == "tr" else kod, kok, SITE_URL)
        a = ' class="aktif" aria-current="true"' if kod == aktif else ""
        parcalar.append(f'<a href="{url}" hreflang="{hl}" lang="{hl}" data-dil="{kod}"{a}>{ad}</a>')
    parcalar.append("</nav>")
    return "\n".join(parcalar)


def dil_sw_aktif(sw: str, dil: str) -> str:
    """Dil degistiricisinde aktif dili isaretler (baglantilar her dilde aynidir)."""
    sw = sw.replace(' class="aktif" aria-current="true"', "")
    return sw.replace(f'data-dil="{dil}"', f'data-dil="{dil}" class="aktif" aria-current="true"')


def dil_menulerini_tazele(kok: Path, diller: list[str]) -> int:
    """Dil agaclarindaki dil secici href'lerini SON dosya durumuna gore tazeler.

    30.10.2026: TR makale uretilirken cevirisi henuz yoksa menu hub'a dusuyor;
    ceviri sonradan uretilse bile eski menu hub'da kaliyordu. Bu adim her i18n
    kosusunun sonunda calisir; yalnizca dil dizinlerine dokunur (TR korumasina
    takilmaz) ve ayni sayfanin cevirisi varsa dogrudan ona baglar.
    """
    sayi = 0
    for dil in diller:
        for dosya in sorted((kok / dil).rglob("*.html")):
            rel = dosya.relative_to(kok)
            try:
                html = dosya.read_text(encoding="utf-8")
            except OSError:
                continue
            yeni, n = menu_tazele(html, rel, kok, SITE_URL)
            if not n:
                continue
            with open(dosya, "w", encoding="utf-8", newline="\n") as f:
                f.write(yeni)
            sayi += n
    return sayi


def sayfayi_cevir(ham_html: str, dil: str, cevirmen: Cevirmen, diller: list[str] | None = None,
                  rel: Path | None = None) -> str:
    # (-1) eski widget varsa gercek dil baglantilarina cevir
    if rel is not None and ESKI_WIDGET_RE.search(ham_html):
        ham_html = ESKI_WIDGET_RE.sub(lambda _m: dil_switcher_html(rel, dil), ham_html, count=1)

    # (0) dil degistiriciyi dokunulmaz bolgeye al: baglantilari mutlak ve TUM dillerde
    #     ayni olmali; ayrica ceviriye de girmemeli (dil adlari kendi dilinde yazilir).
    sw_eslesme = DIL_SW_RE.search(ham_html)
    sw_blok = sw_eslesme.group(0) if sw_eslesme else None
    if sw_blok:
        ham_html = ham_html.replace(sw_blok, DIL_SW_TOKEN, 1)

    # (a) mutlak SITE_URL baglantilari dil agacina tasinir (og-cover paylasilan
    #     varlik kalir). URL adi ayni anda dilin slug tablosundan gecirilir:
    #     yoksa paylas/kopyala dugmesi '/en/raporlar/...' gibi yarim cevrilmis
    #     adres kopyaliyordu (25.10 denetim bulgusu). slug_degistir
    #     idempotenttir; zaten dogru adlara dokunmaz.
    govde = re.sub(
        re.escape(SITE_URL) + r"(?!og-cover)[^\"'\s<>]*",
        lambda m: slug_degistir(SITE_URL + dil + "/" + m.group(0)[len(SITE_URL):], dil),
        ham_html,
    )
    # (b) head alanlari
    d = DILLER[dil]
    govde = re.sub(r'(<html[^>]*\blang=")[^"]*(")', lambda m: m.group(1) + d["lang"] + m.group(2), govde, count=1)
    govde = re.sub(r'(<meta property="og:locale" content=")[^"]*(")', lambda m: m.group(1) + d["locale"] + m.group(2), govde, count=1)
    govde = re.sub(r'("inLanguage"\s*:\s*")[^"]*(")', lambda m: m.group(1) + d["lang"].split("-")[0] + m.group(2), govde)

    # (c) metinleri topla
    p = MetinToplayici(dil)
    p.feed(govde)
    p.close()
    sablon = "".join(p.cikti)

    # (d) cevir
    kaynaklar = [x["kaynak"] for x in p.parcalar]
    ceviriler = cevirmen.cevir_liste(kaynaklar, dil) if kaynaklar else []

    def yerlestir(m):
        i = int(m.group(1))
        if i >= len(ceviriler):
            return m.group(0)
        deger = ceviriler[i]
        return _kacir(deger) if p.parcalar[i]["tur"] == "metin" else deger.replace('"', "&quot;")

    sablon = YER_TUTUCU_RE.sub(yerlestir, sablon)

    # (e) hreflang blogu (canonical'dan hemen sonra, bir kez)
    sablon = hreflang_ekle(sablon, dil, diller)

    # (f) dil degistiriciyi yerine geri koy (aktif dil isaretli)
    if sw_blok is not None:
        sablon = sablon.replace(DIL_SW_TOKEN, dil_sw_aktif(sw_blok, dil), 1)
    return sablon


def hreflang_ekle(html: str, dil: str, diller: list[str] | None = None) -> str:
    """Yalnizca gercekten uretilmis diller + tr listelenir (olu hreflang uretmemek icin)."""
    kume = ["tr"] + [d for d in (diller or list(DILLER.keys())) if d != "tr"]
    satirlar = []
    for kod in kume:
        meta = DILLER[kod]
        satirlar.append(f'<link rel="alternate" hreflang="{meta["hreflang"]}" href="@@URL_{kod}@@">')
    satirlar.append('<link rel="alternate" hreflang="x-default" href="@@URL_tr@@">')
    blok = "\n".join(satirlar)
    if 'hreflang="x-default"' in html:
        return html
    return re.sub(r'(<link rel="canonical"[^>]*>)', lambda m: m.group(1) + "\n" + blok, html, count=1)


# ----------------------------------------------------------------------------
# 5) SAYFA KESFI + YAZIM
# ----------------------------------------------------------------------------

DIL_DIZINLERI = set(DILLER.keys())


def turkce_sayfalar(kok: Path) -> list[Path]:
    bulunan: list[Path] = []
    for dosya in sorted(kok.rglob("*.html")):
        rel = dosya.relative_to(kok)
        parcalar = rel.parts
        if parcalar[0] in DIL_DIZINLERI:      # uretilmis dil dizinleri
            continue
        if dosya.name in HARIC_DOSYALAR or HARIC_DESEN_RE.match(dosya.name):
            continue
        if any(x in ("web", "node_modules", "functions", ".git", "dist",
                     "_SILME-KUYRUGU") for x in parcalar):
            continue
        # dist yerel build ciktisi, _SILME-KUYRUGU takipsiz yedeklerdir (08.11):
        # CI'da zaten yokturlar; yerel taramalar yanlis kapsam bulmasin.
        if any(p.startswith("_") for p in parcalar):
            continue  # "_" ile baslayan her yol gecicidir: dil agacina ve sitemap'e girmez
        try:  # dogrulama dosyalari gibi <html> icermeyen parcalari atla
            if "<html" not in dosya.read_text(encoding="utf-8", errors="replace")[:4000].lower():
                continue
        except OSError:
            continue
        bulunan.append(rel)
    return bulunan


def tr_hashleri(kok: Path) -> dict[str, str]:
    return {str(r): hashlib.sha256((kok / r).read_bytes()).hexdigest() for r in turkce_sayfalar(kok)}


# Dil sayfalarina KOPYALANMAYACAK klasorler (site bunlari cagirmiyor; kopyalanirsa
# data/ + functions/ her dil dizininde 150+ gereksiz dosya olusturuyordu).
# "seri": hisse-basi kapanis serisi JSON'lari (/seri/<KOD>.json) — fiyat-canli.js
# bunlari TR kanonik adresten ceker; dil basina 30 kopya gereksizdir (2026-11-11).
KOPYALAMA_DISLA = {"data", "pipeline", "web", "functions", ".github", ".git", "seri"}


# Dil sayfalarindan kok varliklara (css/js/json/png) kopyalanacak dosya turleri
KOPYALA_EKLERI = {".css", ".js", ".json", ".png", ".svg", ".webmanifest", ".ico", ".xml"}
CEVRILMEYEN_MEDYA = {".mp3", ".mp4", ".webm", ".ogg"}


def varliklari_kopyala(kok: Path, dil: str) -> int:
    """Kok dizindeki statik varliklari dil dizinine kopyalar (medya ve site disi klasorler haric)."""
    hedef_kok = kok / dil
    sayi = 0
    # onceden yanlislikla kopyalanmis klasorleri temizle (or. data/ ve functions/)
    for ad in KOPYALAMA_DISLA:
        fazlalik = hedef_kok / ad
        if fazlalik.exists():
            shutil.rmtree(fazlalik)
    for dosya in kok.rglob("*"):
        if not dosya.is_file():
            continue
        rel = dosya.relative_to(kok)
        if rel.parts[0] in DIL_DIZINLERI or rel.parts[0] in KOPYALAMA_DISLA:
            continue
        if dosya.suffix.lower() in CEVRILMEYEN_MEDYA or dosya.suffix.lower() == ".html":
            continue
        if dosya.suffix.lower() not in KOPYALA_EKLERI:
            continue
        hedef = hedef_kok / rel
        hedef.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dosya, hedef)
        sayi += 1
    return sayi


def esdegerlik_denetle(kok: Path, diller: list[str]) -> dict:
    """TR sayfa ile dil sayfasi arasinda YAPISAL esdegerlik denetimi.

    Amac: "dil sayfasi Turkce sayfanin birebir kopyasi, sadece metni cevrilmis" iddiasini
    olcmek. CSS bloklari, JS bloklari ve class kumesi ayni olmali; bagil varliklar yerinde olmali.
    Bilincli farklar: dil degistirici blogu ve eski Puter ceviri bloku.
    """
    rapor = {"karsilastirilan_sayfa": 0, "css_farki": [], "js_farki": [], "sinif_farki": [],
             "eksik_varlik": []}
    style_re = re.compile(r"<style\b.*?</style>", re.S | re.I)
    script_re = re.compile(r"<script\b.*?</script>", re.S | re.I)
    for dil in diller:
        for rel in turkce_sayfalar(kok):
            dosya = kok / dil / rel
            if not dosya.exists():
                continue
            tr = (kok / rel).read_text(encoding="utf-8", errors="replace")
            d = dosya.read_text(encoding="utf-8", errors="replace")
            rapor["karsilastirilan_sayfa"] += 1

            tr_css = [b for b in style_re.findall(tr) if "dil-linkler" not in b]
            d_css = [b for b in style_re.findall(d) if "dil-linkler" not in b]
            if tr_css != d_css:
                rapor["css_farki"].append(f"{dil}/{rel}")

            tr_js = [b for b in script_re.findall(tr) if "dil-sec" not in b and "ld+json" not in b]
            d_js = [b for b in script_re.findall(d) if "ld+json" not in b]
            if tr_js != d_js:
                rapor["js_farki"].append(f"{dil}/{rel}")

            tr_sinif = set(re.findall(r'class="([^"]+)"', tr))
            d_sinif = set(re.findall(r'class="([^"]+)"', d))
            # dil degistirici blogunun kendi siniflari (bilincli fark)
            for s in ("dil-linkler", "aktif"):
                tr_sinif.discard(s)
                d_sinif.discard(s)
            if tr_sinif != d_sinif:
                rapor["sinif_farki"].append(
                    f"{dil}/{rel} (+{sorted(d_sinif - tr_sinif)[:3]} / -{sorted(tr_sinif - d_sinif)[:3]})"
                )

            # bagil varliklar: script/style icerigi haric (JS sablonlari sahte eslesme uretir)
            govde = script_re.sub("", d)
            govde = re.sub(r"<style\b.*?</style>", "", govde, flags=re.S | re.I)
            for h in re.findall(r'(?:href|src)="([^"]+)"', govde):
                if h.startswith(("http", "//", "#", "mailto", "data:", "javascript:")):
                    continue
                hedef = dosya.parent / h.split("#")[0].split("?")[0]
                if not hedef.exists():
                    rapor["eksik_varlik"].append(f"{dil}/{rel} -> {h}")
    return rapor


def sitemap_dogrula(kok: Path, diller: list[str]) -> dict:
    """Sitemap tam mi? Her sayfa kayitli mi, kayitli her adres gercek mi?

    Amac: 'bilinmeyen yol kalmasin' — sitemap'teki her <loc> var olan bir dosyaya
    karsilik gelmeli, her HTML sayfa da (TR + dil) sitemap'te bulunmali.
    """
    from collections import Counter

    yol = kok / "sitemap.xml"
    if not yol.exists():
        return {"durum": "sitemap.xml yok"}
    # 2026-12-03: kok harita bir <sitemapindex> olabilir; ham okuma iki
    # harita adresini "sayfa" sanip tum sayfalari eksik bildirirdi.
    xml = sitemap_lastmod.harita_metni(kok)
    loclar = re.findall(r"<loc>([^<]+)</loc>", xml)
    kayitli = set(loclar)

    def dosya_var(u: str) -> bool:
        if SITE_URL not in u:
            return True
        kismi = u.split(SITE_URL, 1)[1].split("#")[0].split("?")[0]
        adaylar = [kismi, kismi + ".html", kismi + "index.html"] if kismi else ["index.html"]
        return any((kok / a).exists() for a in adaylar)

    yok = [u for u in loclar if not dosya_var(u)]
    tekrar = [u for u, n in Counter(loclar).items() if n > 1]

    eksik_kayit, dil_eksik = [], []
    # Terim harf-grup TR dosyalari dil kopyasi beklemez: dil sayfalari DIL-YEREL
    # grup adlarindadir ve sitemap'te dil bloklari hub'lardan uretilir.
    _grup_deseni = re.compile(r"^terimler/[a-z0-9-]+\.html$")
    _muhasebe_grup_deseni = re.compile(r"^muhasebe-terimleri/[A-Za-z0-9-]+\.html$")
    for rel in turkce_sayfalar(kok):
        sy = seo_yol(rel)
        if _grup_deseni.match(rel.as_posix()) or _muhasebe_grup_deseni.match(rel.as_posix()):
            continue
        if SITE_URL + sy not in kayitli and SITE_URL + rel.as_posix() not in kayitli:
            eksik_kayit.append(sy or "/")
        if sy in {g[:-5] for g in GENERASYON_HARIC} \
                and sy not in {g[:-5] for g in DIL_SAYFASI_VERIDEN}:
            continue  # dil kopyasi uretilmeyen sayfa: yalnizca TR kaydi tutulur
        for dil in diller:
            # Dil agacinda adlar yerellesir (derin-analiz -> en/deep-analysis);
            # ham seo_yol karsilastirmasi yuzlerce yanlis "eksik" uretiyordu.
            yerel = slug_degistir(sy, dil)
            if f"{SITE_URL}{dil}/{yerel}" not in kayitli:
                dil_eksik.append(f"{dil}/{yerel}")
    # Dil-yerel terim harf-gruplari ayri kayitlardir (TR grubuyla 1:1 degil).
    for dil in diller:
        grup_dizini = kok / dil / slug_degistir("terimler", dil)
        if not grup_dizini.is_dir():
            continue
        for dosya in sorted(grup_dizini.glob("*.html")):
            u = SITE_URL + seo_yol(dosya.relative_to(kok))
            if u not in kayitli:
                dil_eksik.append(seo_yol(dosya.relative_to(kok)))

    return {
        "sitemap_loc": len(loclar),
        "benzersiz_loc": len(kayitli),
        "dosyasi_olmayan_loc": yok[:20],
        "tekrarlanan_loc": tekrar[:10],
        "sitemap_te_olmayan_turkce_sayfa": eksik_kayit[:20],
        "sitemap_te_olmayan_dil_sayfasi": dil_eksik[:20],
        "eksik_sayilar": {"dosyasi_olmayan": len(yok), "tekrarlanan": len(tekrar),
                          "turkce_eksik": len(eksik_kayit), "dil_eksik": len(dil_eksik)},
        "hreflang_alternatif_satiri": len(re.findall(r'hreflang="', xml)),
    }


def _kalici_kota_mi(govde: str) -> bool:
    """429 govdesinde KALICI kota tukenmesi var mi? (gecici hiz siniri degil)

    'Weekly/Monthly Limit Exhausted', 'reset at <tarih>', 'quota exceeded' gibi
    ifadeler kota bitince bekleyip tekrar denemenin faydasiz oldugunu bildirir.
    """
    g = (govde or "").lower()
    if not g:
        return False
    return any(k in g for k in (
        "limit exhausted",
        "weekly/monthly limit",
        "limit will reset",
        "reset at",
        "quota exceeded",
        "insufficient_quota",
        "insufficient quota",
        "billing hard limit",
        "credit balance",
    ))


def _modelleri_al(url: str, anahtar: str, timeout: float = 30) -> list:
    """Saglayicinin /models ucundan erisilebilir model kimliklerini ceker."""
    istek = urllib.request.Request(url, headers={"Authorization": f"Bearer {anahtar}"})
    with urllib.request.urlopen(istek, timeout=timeout) as yanit:
        veri = json.loads(yanit.read().decode("utf-8"))
    ham = veri.get("data") or veri.get("models") or []
    cikti = []
    for m in ham:
        if isinstance(m, dict):
            kim = m.get("id") or m.get("model") or m.get("name")
            if kim:
                cikti.append(str(kim))
        elif isinstance(m, str):
            cikti.append(m)
    return cikti


def saglayici_test() -> int:
    """Her saglayiciye ve modeline TEK kisa istek atar; durum kodunu ve hata mesajini yazar.

    Amac: "hangi anahtar/hangi model su an calisiyor?" sorusunu kota yakmadan yanitlamak.
    Hicbir dosya yazmaz, onbellek kullanmaz.
    """
    c = Cevirmen(provider="llm")
    uclar = c._uclari_kur()
    if not uclar:
        print("Hic saglayici yapilandirilmamis (env bos).")
        return 2

    # Uc etiketi artik _uclari_kur()'dan geliyor; URL'den tahmin etmeye gerek yok.
    # (Eskiden NVIDIA ve NVIDIA2 ayni URL'i paylastigi icin ikisi de "NVIDIA" diye
    #  yaziliyordu; hangi anahtarin calistigini ayirt etmek mumkun degildi.)

    for ev, url, anahtar, _m in uclar:
        models_url = url.replace("/chat/completions", "/models")
        try:
            liste = _modelleri_al(models_url, anahtar)
            ilgi = [m for m in liste if any(k in m.lower() for k in ("glm", "deepseek", "qwen", "flash", "nemotron", "bunny", "intern", "minimax", "atria", "kimi"))]
            goster = ilgi if ilgi else liste
            print(f"--- {ev}: {len(liste)} model erisilebilir ---")
            for m in goster[:45]:
                print("    ", m)
            if len(goster) > 45:
                print(f"     ... (+{len(goster) - 45} model daha)")
        except urllib.error.HTTPError as h:
            print(f"--- {ev}: model listesi alinamadi (HTTP {h.code})")
        except Exception as h:
            print(f"--- {ev}: model listesi alinamadi ({h})")

    sistem = "Cevirmen. Sana verilen JSON dizisini ayni uzunlukta cevrilmis JSON dizisi olarak dondur."
    dilim = ["BIST 30 gunluk rapor: destek ve direnc seviyeleri"]
    for ev, url, anahtar, modeller in uclar:
        print(f"--- {ev} ({url.split('/')[2]}) ---")
        for model in modeller:
            baslangic = time.time()
            kutu = []
            try:
                # Sabit 60 sn burada da NVIDIA'in 2 dakikalik soguk cevabini kesiyor ve
                # test "calismiyor" diye yalan soylemeye devam ediyordu.
                _z = c.yavas_timeout if ev in c.yavas_uc else c.hizli_timeout
                sonuc = Cevirmen._llm_istek(url, anahtar, model, sistem, dilim, _z, kutu)
                sure = (time.time() - baslangic) * 1000
                ok = isinstance(sonuc, list) and len(sonuc) == 1
                tok = ""
                if kutu:
                    u = kutu[-1]
                    tok = (f" | token: giris={u.get('prompt_tokens')} cikis={u.get('completion_tokens')} "
                           f"toplam={u.get('total_tokens')}")
                print(f"   {model}: OK ({sure:.0f} ms){tok} -> {str(sonuc[0])[:60] if ok else sonuc}")
            except urllib.error.HTTPError as h:
                sure = (time.time() - baslangic) * 1000
                try:
                    govde = h.read().decode("utf-8", errors="replace")[:160]
                except Exception:
                    govde = ""
                print(f"   {model}: HTTP {h.code} ({sure:.0f} ms) :: {govde}")
            except Exception as h:
                sure = (time.time() - baslangic) * 1000
                print(f"   {model}: HATA ({sure:.0f} ms) :: {h}")
    return 0


def dil_agac_kumesi(kok: Path, hedef_liste) -> set[str]:
    """Dil agacinda bulunacak TUM dosyalarin (sayfa + kopyalanan varlik) kumesi.

    Onarim karari dosya sisteminin o anki haline DEGIL, bu kumeye bakar:
    sayfalar sirayla yazildigi icin 'henuz yazilmamis dosya' yanlis onarim uretirdi.
    """
    kume = {str(Path(r)) for r in hedef_liste}
    for dosya in kok.rglob("*"):
        if not dosya.is_file():
            continue
        rel = dosya.relative_to(kok)
        if rel.parts[0] in DIL_DIZINLERI or rel.parts[0] in (".git", "web", "node_modules"):
            continue
        if dosya.suffix.lower() in CEVRILMEYEN_MEDYA or dosya.suffix.lower() == ".html":
            continue
        if dosya.suffix.lower() not in KOPYALA_EKLERI:
            continue
        kume.add(str(rel))
    return kume


def medya_kumesi(kok: Path) -> set[str]:
    """Dil agacina KOPYALANMAYAN medya dosyalarinin Turkce yollari (or. mp3)."""
    kume = set()
    for dosya in kok.rglob("*"):
        if not dosya.is_file():
            continue
        rel = dosya.relative_to(kok)
        if rel.parts[0] in DIL_DIZINLERI or rel.parts[0] in (".git", "web", "node_modules"):
            continue
        if dosya.suffix.lower() in CEVRILMEYEN_MEDYA:
            kume.add(rel.as_posix())
    return kume


def baglantilari_onar(html: str, rel: Path, agac: set[str], medya: set[str] | None = None) -> tuple[str, int, int]:
    """Dil agacinda cozulemeyen bagil baglantilari onarir.

    1) '../' oneki eksik olan baglantilar bir ust dizine tasinir
       (or. haftasonu/*.html -> 'index.html'; bu Turkce tarafta da kirik).
    2) Dil agacina kopyalanmayan medya (mp3) Turkce mutlak adrese cevrilir.
    """
    medya = medya or set()
    sayac = {"n": 0, "medya": 0}

    def coz(hedef: str) -> str:
        y = os.path.normpath(os.path.join(os.path.dirname(str(rel)), hedef))
        # as_posix: Windows'ta ters bolu agac kumesiyle eslesmez (idempotans
        # kontrolleri iki isletim sisteminde de ayni calissin)
        return Path(y).as_posix()

    def onar(m):
        nitelik, hedef = m.group(1), m.group(3)
        if not hedef or hedef.startswith(("http", "//", "#", "mailto:", "data:", "javascript:")):
            return m.group(0)
        parcalar = hedef.split("#")[0].split("?")
        sorgu = ("?" + parcalar[1]) if len(parcalar) > 1 else ""
        saf = parcalar[0]
        if not saf:
            return m.group(0)
        if coz(saf) in agac:
            return m.group(0)
        if coz("../" + saf) in agac:
            sayac["n"] += 1
            return f'{nitelik}="../{hedef}"'
        if coz(saf) in medya:
            sayac["medya"] += 1
            return f'{nitelik}="{SITE_URL}{coz(saf).replace(chr(92), "/")}{sorgu}"'
        # Medya tam yol eslesmezse dosya adiyla dene: ceviri rapor sayfasindaki
        # '../berichte/X.mp3' agac-ici yol TR medya yolundan (raporlar/X.mp3)
        # farkli cozulur; medya adlari benzersiz oldugundan ad eslestirmesi yeterli.
        ad = saf.rsplit("/", 1)[-1]
        aday_m = next((m for m in medya
                       if m == ad or m.endswith("/" + ad) or m.endswith("\\" + ad)), None)
        if aday_m:
            sayac["medya"] += 1
            return f'{nitelik}="{SITE_URL}{aday_m.replace(chr(92), "/")}{sorgu}"'
        # TR gövdeden gelen göreli bağlantı dil agacının yerelleşmiş dizin
        # adına uymayabilir (../hisse/X → en agacında stocks/, de'de aktien/…);
        # 25.10 denetimi 4 dilde ~3.480 kırık hisse bağlantısı saydı. Aday
        # slug tablosundan geçirilip agaçta bulunursa yerelleşmiş hedef yazılır.
        # Temiz URL'ler (.html'siz) agactaki dosya adıyla eşleşsin diye .html'li
        # karşılaştırma da yapılır.
        if rel.parts and rel.parts[0] in DIL_DIZINLERI:
            aday = slug_degistir(saf, rel.parts[0])
            if aday != saf:
                if coz(aday) in agac or coz(aday) + ".html" in agac:
                    sayac["n"] += 1
                    return f'{nitelik}="{aday}{sorgu}"'
                if coz("../" + aday) in agac or coz("../" + aday) + ".html" in agac:
                    sayac["n"] += 1
                    return f'{nitelik}="../{aday}{sorgu}"'
        return m.group(0)

    # tek/çift tırnaklı özniteliklerin ikisi de işlenir (bot gövdelerinde
    # karışık kullanım var; 25.10 denetiminde tek tırnaklı ../hisse/ linkleri
    # çift tırnak filtresine takılmamıştı)
    return re.sub(r"(href|src)=([\"'])([^\"']+)\2", onar, html), sayac["n"], sayac["medya"]


# 2026-11-08 kullanıcı kararı: Temettü sayfası diğer dillerde OLUŞTURULMAZ.
# temettu.html zaten HARIC_DOSYALAR'da (dil ağacına kopyalanmaz); bu filtre de
# dil sayfalarındaki menü öğesini çıkarır ve gövdede kalan temettu
# bağlantılarını Türkçe sayfaya bağlar — /{dil}/temettu 404'ü hiç oluşmaz.
_TEMETTU_HREF_RE = re.compile(r'href="(?:\.\./)*temettu(?:\.html)?"')


# Hisse sayfalarinin grafik/canli-fiyat scriptleri (2026-11-10, kullanici talebi:
# dil hisse sayfalarinda fiyat canli olmali). Dil sayfalari 30.10 kaynakli eski
# uretimden geldigi icin canli-fiyat script'i hic yoktu ve grafik.js kopyalari
# dinleyicisizdi; fiyat donuk kaliyordu. Dosya adi "fiyat-canli" olmalı: eski
# "hisse-canli" adi dil_yollarini_cevir'in slug yaziminda "hisse" token'i
# stocks/aktien/aktsii/gupiao'ya cevrilip var olmayan dosya adi uretiyordu
# (mimar bulgusu). "grafik"/"fiyat" token'lari slug tablolarinda olmadigindan
# bu iki referans yazim fazlarindan dokunulmadan gecer.
_CANLI_SCRIPT = '<script src="fiyat-canli.js?v=5" defer></script>'
_GRAFIK_SCRIPT_V2 = '<script src="grafik.js?v=2" defer></script>'


def _hisse_canli_scriptleri(html: str, rel: Path) -> str:
    """Hisse detay sayfalarinda grafik.js referansini v=2'ye ayarlar ve yanina
    fiyat-canli.js'i ekler. (Idempotent; yalniz hisse/ altindaki .html'e dokunur,
    dil üretiminde çağrılır. Kaynakta eski hisse-canli satiri kaldiysa temizlenir.)"""
    p = rel.as_posix()
    if not (p.startswith("hisse/") and p.endswith(".html")):
        return html
    # eski addan kalan satirlar (mutlak ya da goreli, her surum) temizlenir
    html = re.sub(
        r'<script src="(?:\./|/hisse/)?hisse-canli\.js\?v=\d+" defer></script>[ \t]*\r?\n?',
        "", html)
    # mevcut fiyat-canli etiketleri güncel sürüme eşitlenir (v3 sayfa + v4 JS
    # karismasinin onu; surum degisince tüm sayfalar sonraki kosuda tazelenir)
    html = re.sub(r'<script src="fiyat-canli\.js\?v=\d+" defer></script>', _CANLI_SCRIPT, html)
    html = html.replace('<script src="grafik.js?v=1" defer></script>',
                        _GRAFIK_SCRIPT_V2)
    if 'id="fiyat-serisi"' in html and 'src="fiyat-canli.js' not in html:
        html = html.replace(_GRAFIK_SCRIPT_V2,
                            _GRAFIK_SCRIPT_V2 + "\n" + _CANLI_SCRIPT, 1)
    return html


def _temettuyu_dil_sayfasindan_cikar(html: str) -> str:
    """Dil sayfasından Temettü menü öğesini çıkarır; gövdede kalan temettu
    bağlantılarını Türkçe sayfaya yönlendirir. (Idempotent; TR sayfalara
    dokunmaz — yalnızca dil üretiminde çağrılır.)"""

    def _nav_temizle(m):
        return re.sub(r'<a\b[^>]*href="[^"]*temettu[^"]*"[^>]*>.*?</a>', "",
                      m.group(0), flags=re.S)

    html = re.sub(r"<nav\b.*?</nav>", _nav_temizle, html, flags=re.S)
    html = _TEMETTU_HREF_RE.sub(f'href="{SITE_URL}temettu"', html)
    return html


def seo_yol(rel: Path) -> str:
    """Sayfanin site kokune gore SEO yolu: site artik .html'siz canonical kullaniyor.

    index.html            -> ''
    hisse/index.html      -> 'hisse/'
    teknik-analiz.html    -> 'teknik-analiz'
    """
    p = rel.as_posix()
    if p.endswith("index.html"):
        return p[: -len("index.html")]
    if p.endswith(".html"):
        return p[: -5]
    return p


def seo_url_formu(html: str) -> str:
    """canonical / og:url / hreflang / JSON-LD url adreslerini .html'siz forma cevirir
    (Turkce sayfalarin 21.09.2026'dan beri kullandigi bicim)."""

    def temizle(u: str) -> str:
        if u.endswith("/index.html"):
            u = u[: -len("index.html")]
        elif u.endswith("index.html"):
            u = u[: -len("index.html")] + "/"
        return re.sub(r"\.html(?=$|[#?])", "", u)

    desenler = (
        r'(<link rel="canonical" href=")([^"]+)(")',
        r'(<meta property="og:url" content=")([^"]+)(")',
        r'(<link rel="alternate" hreflang="[^"]+" href=")([^"]+)(")',
        r'("url"\s*:\s*")([^"]+)(")',
    )
    for d in desenler:
        html = re.sub(d, lambda m: m.group(1) + temizle(m.group(2)) + m.group(3), html)
    return html


META_AD = {
    "en": "BIST 30 Daily Reports", "de": "BIST 30 Tagesberichte",
    "ru": "Ежедневные отчёты BIST 30", "zh": "BIST 30 每日报告",
}
META_ARIA = {
    "tr": "Sayfa dili seçin", "en": "Select page language",
    "de": "Seitensprache wählen", "ru": "Выбрать язык страницы",
    "zh": "选择页面语言",
}


# Sablon icine gomulu (script icinde oldugu icin ceviri akisindan gecmeyen)
# kisa arayuz metinleri; i18n calisirken elle degistirilir.
JS_UI_METINLERI = {
    "Piyasa verileri geçici olarak yüklenemedi; kısa süre içinde yeniden denenecek.": {
        "en": "Market data could not be loaded temporarily; it will be retried shortly.",
        "de": "Marktdaten konnten vorübergehend nicht geladen werden; ein erneuter Versuch folgt in Kürze.",
        "ru": "Рыночные данные временно недоступны; повторная попытка будет выполнена в ближайшее время.",
        "zh": "市场数据暂时无法加载，稍后将自动重试。",
    },
    "Fiyatlar geçici olarak yüklenemedi; kısa süre içinde yeniden denenecek.": {
        "en": "Prices could not be loaded temporarily; they will be retried shortly.",
        "de": "Preise konnten vorübergehend nicht geladen werden; ein erneuter Versuch folgt in Kürze.",
        "ru": "Цены временно недоступны; повторная попытка будет выполнена в ближайшее время.",
        "zh": "价格暂时无法加载，稍后将自动重试。",
    },
    "Arama indeksi yüklenemedi.": {
        "en": "Search index could not be loaded.",
        "de": "Der Suchindex konnte nicht geladen werden.",
        "ru": "Не удалось загрузить поисковый индекс.",
        "zh": "无法加载搜索索引。",
    },
}

def yerelle_meta(html: str, dil: str) -> str:
    """Korunan/atlanan bloklardaki Turkce meta metinleri yerellestirir:
    og:site_name, JSON-LD ad/aciklama ve dil degistirici aria etiketi."""
    ad = META_AD.get(dil)
    if ad:
        html = html.replace('content="BIST 30 Günlük Raporlar"', 'content="' + ad + '"')
    html = html.replace('aria-label="Sayfa dili seçin"',
                        'aria-label="' + META_ARIA.get(dil, "Sayfa dili seçin") + '"')

    # sayfanin cevrilmis basligi ve meta aciklamasi (JSON-LD'yi bunlarla besleyecegiz)
    mt = re.search(r"<title[^>]*>(.*?)</title>", html, re.S)
    baslik = mt.group(1).strip() if mt else None
    md = re.search(r"<meta[^>]*\bname=\"description\"[^>]*\bcontent=\"([^\"]*)\"", html)
    aciklama = md.group(1) if md else None

    # JSON-LD: script icinde oldugu icin normal akisa girmez -> elle yerellestir
    def _ld(m):
        try:
            d = json.loads(m.group(1))
        except Exception:
            return m.group(0)

        def gez(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k == "name" and isinstance(v, str) and v.strip() == "BIST 30 Günlük Raporlar" and ad:
                        o[k] = ad
                    else:
                        gez(v)
            elif isinstance(o, list):
                for v in o:
                    gez(v)
        if baslik and isinstance(d.get("name"), str):
            d["name"] = baslik
        if baslik and isinstance(d.get("headline"), str):
            d["headline"] = baslik
        if aciklama and isinstance(d.get("description"), str) and "description" in d:
            d["description"] = aciklama
        gez(d)
        return ('<script type="application/ld+json">' + json.dumps(d, ensure_ascii=False) + '</script>')

    html = re.sub(r'<script type="application/ld\+json">(.*?)</script>', _ld, html, flags=re.S)

    # script icindeki kisa arayuz metinleri (ceviri akisi bunlara dokunmaz)
    if dil != "tr":
        for _tr_metin, _ceviriler in JS_UI_METINLERI.items():
            _hedef = _ceviriler.get(dil)
            if _hedef:
                html = html.replace(_tr_metin, _hedef)
    return html


def _oncelik_anahtari(r: Path) -> tuple:
    """Kuyruk sirasi: once NAV/veri hub'lari, sonra tarihli gunluk icerik (en yeni
    once), sonra hisse sayfalari, diger sayfalar, en sonda terimler.

    2026-10-31: eski siralama duz alfabetikti; 'raporlar/' 175 sayfalik kuyrukta
    ~120. sirada kaliyor ve sure butcesi dolunca gunluk rapor hic cevrilmiyordu.
    Artik tarihli gunluk icerik kuyrugun basinda ve EN YENI TARIH once.
    2026-11-08: hisse/ sayfalari kuyruga alindi (0.6 katman) — teknik satiri
    gunluk degistigi halde dil kopyalari i18n sirasina kadar bayat kaliyordu
    (ChatGPT bulgusu: en/stocks/ASELS 30.10 verisiyle yayindaydi).
    2026-11-09: HUB_SAYFALARI en one alindi — 31.10 duzenlemesi hub sayfalarini
    kuyrugun sonuna itmis, sure butcesi hub'lara ulasmadan bitince dil
    agaclarindaki tum liste sayfalari 30.10'da kalmisti (kullanici bulgusu).
    """
    s = r.as_posix()
    if s in HUB_SAYFALARI:
        return (0, -1, 0, s)  # navigasyon/gunluk veri sayfalari: her kosuda en once
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    ters_tarih = -int(m.group(1) + m.group(2) + m.group(3)) if m else 0
    if s in ("terimler.html", "muhasebe-terimleri.html") or \
            s.startswith(("terimler/", "muhasebe-terimleri")):
        return (2, 0, ters_tarih, s)
    for i, onek in enumerate(("raporlar/", "derin-analiz/", "makro-analiz/",
                              "haftasonu/", "haftasonu-egitimi/")):
        if s.startswith(onek):
            return (0, i, ters_tarih, s)
    if s == "hisse/index.html" or s.startswith("hisse/"):
        return (1, 0, -1, s)  # diger sayfalardan once, gunluk icerikten sonra
    return (1, 0, ters_tarih, s)


def dil_sayfalari_yaz(kok: Path, diller: list[str], sayfa_listesi: list[Path] | None,
                      cevirmen: Cevirmen, onarim: bool = True) -> dict:
    hedef_liste = sayfa_listesi or turkce_sayfalar(kok)
    if not sayfa_listesi:
        # 2026-10-31: gunluk icerik once (bkz. _oncelik_anahtari), terimler en sonda.
        hedef_liste = sorted(hedef_liste, key=_oncelik_anahtari)
        # 5 dilli tek sayfa: dil kopyasi uretme (sitemap TR canonical olarak kalir)
        # 2026-11-04: muhasebe harf-grup sayfalari da veri tabanli ailedendir.
        hedef_liste = [r for r in hedef_liste
                       if str(r) not in GENERASYON_HARIC
                       and not r.as_posix().startswith(MUHASEBE_GRUP_ONEKI)]
    agac = dil_agac_kumesi(kok, hedef_liste)
    medya = medya_kumesi(kok)
    ozet = {"sayfa": 0, "dil": {}, "aktarilan_metin": 0, "onarilan_baglanti": 0,
            "medya_baglantisi": 0}

    # En az cevrilmis dil once islenir: ayni sayfada butce kalirsa dengeli ilerler.
    def _kapsam(d: str) -> int:
        kume = set()
        for kaynak in (getattr(cevirmen, "elle", {}), getattr(cevirmen, "onbellek", {})):
            kume.update(k for k in kaynak if str(k).startswith(d + ":"))
        return len(kume)

    try:
        diller = sorted(diller, key=_kapsam)
        print("[i18n] dil sirasi (en az cevrilmis once): " +
              ", ".join(f"{d}={_kapsam(d)}" for d in diller), flush=True)
    except Exception:
        pass

    # 2026-10-31: SAYFA-DISI dongu (eskiden dil-disi idi). Tek dil kuyrugun
    # tamamini tuketip sure butcesini bitirince sonraki diller HIC cevrilmiyordu
    # (30.10 gece kosusu: zh 40 sayfada ~50 dk, ardindan en/ru/de 175 sayfayi
    # ~5 saniyede cevirisiz yazdi — govde Turkce kaldi). Artik her sayfa once
    # TUM dillerde yazilir: butce tukenirse kayip her dilde esit olur ve en
    # onemli sayfalar kuyrugun basinda oldugu icin once onlar tamamlanir.
    durdu = False
    for rel in hedef_liste:
        if durdu:
            break
        # 2026-10-13: hicbir saglayici calismiyorsa kalan sayfalari bosuna
        # denemeyelim (her biri yeniden zaman asimi yiyordu).
        if getattr(cevirmen, "hicbiri_calismadi", False):
            print("[i18n] hicbir saglayici calismiyor; kalan sayfalar bu kosuda "
                  "cevrilmiyor (sonraki kosuya birakilir).", file=sys.stderr)
            break
        kaynak = kok / rel
        ham = kaynak.read_text(encoding="utf-8", errors="replace")
        for dil in diller:
            if getattr(cevirmen, "hicbiri_calismadi", False):
                durdu = True
                break
            # Sure butcesi dolduysa CEVRILMEMIS SAYFA YAZILMAZ: eski (dogru
            # cevrilmis) kopya yerinde kalir; sonraki kosu kaldigi yerden devam eder.
            if getattr(cevirmen, "sure_doldu", False):
                print("[i18n] sure butcesi doldu; kalan sayfalar sonraki kosuya "
                      "birakildi (cevrilmemis sayfa yazilmaz).", file=sys.stderr)
                durdu = True
                break
            yeni = sayfayi_cevir(ham, dil, cevirmen, diller, rel)
            if getattr(cevirmen, "sure_doldu", False):
                # Butce BU sayfanin ortasinda doldu: yarim ceviriyi yazma.
                print(f"[i18n] {dil}/{rel}: sure butcesi sayfa ortasinda doldu; "
                      f"sayfa yazilmadi (sonraki kosuya birakildi).", file=sys.stderr)
                durdu = True
                break
            # ceviri onbellekinden donen bozuk tarih bicimi kendini onarir
            # (25.10: '25.04,1946' kalintisi onbellek girdilerinden geliyordu)
            yeni = re.sub(r"(\d{1,2})\.(\d{1,2}),(\d{4})", r"\1.\2.\3", yeni)
            # hreflang yer tutuculari: her sayfanin kendi yoluna gore doldurulur
            for kod in DILLER:
                yeni = yeni.replace("@@URL_" + kod + "@@",
                                    f"{SITE_URL}{kod + '/' if kod != 'tr' else ''}"
                                    + (rel.as_posix() if kod == "tr" else slug_degistir(rel.as_posix(), kod)))
            yeni = seo_url_formu(yeni)
            yeni = yerelle_meta(yeni, dil)
            if onarim:
                yeni, onarilan, medya_n = baglantilari_onar(yeni, rel, agac, medya)
                ozet["onarilan_baglanti"] += onarilan
                ozet["medya_baglantisi"] += medya_n
            # Temettü filtresi onarim bayrağından bağımsız uygulanır (kullanıcı kararı).
            yeni = _temettuyu_dil_sayfasindan_cikar(yeni)
            yeni = _hisse_canli_scriptleri(yeni, rel)
            # 2026-11-10: hedef ad KAYNAKTA yerellesir (dil_yollari.slug_degistir).
            # Eski davranis once TR adla yazip isi kosu sonundaki gocuyle
            # birakiyordu; kosu iptal olursa `if: always()` commit TR-adli
            # dosyayi yayina tasiyordu (10.11: 4 dilde 368+68 kalinti). Dizin
            # adlarina dokunmama karari, _redirects kapsamindadir).
            # Yazici yalnizca YENI dosya uretir; gocun (1b) en-istisnasi ESKI
            # kalinti dosya adlarini korur.
            _parcalar = rel.as_posix().rsplit("/", 1)
            if len(_parcalar) == 2:
                _dizin_adi = slug_degistir(_parcalar[0], dil)
                _dosya_adi = slug_degistir(_parcalar[1], dil)
            else:
                _dizin_adi = ""
                _dosya_adi = slug_degistir(_parcalar[0], dil)
            hedef = kok / dil / ((_dizin_adi + "/" + _dosya_adi) if _dizin_adi else _dosya_adi)
            hedef.parent.mkdir(parents=True, exist_ok=True)
            hedef.write_text(yeni, encoding="utf-8")
            ozet["dil"][dil] = ozet["dil"].get(dil, 0) + 1
            ozet["sayfa"] += 1
            if ozet["sayfa"] % 20 == 0:
                print(f"[i18n] {ozet['sayfa']} sayfa yazildi "
                      f"(son: {dil}/{rel})", flush=True)
    for dil in diller:
        print(f"[i18n] {dil}: {ozet['dil'].get(dil, 0)}/{len(hedef_liste)} sayfa yazildi",
              flush=True)
    return ozet



# ----------------------------------------------------------------------------
# 5.5) INGILIZCE YOL ESLEME (2026-10-07 kullanici karari)
# ----------------------------------------------------------------------------
# Site Turkce; diger diller eklenirken URL adlari da dile gore degisir:
# /en/reports.html, /en/deep-analysis.html, /en/macro-analysis/ ... (2026-10-07)
# Tablo NAV etiketlerinden turetilmistir; UZUNLUGA GORE TERSTEN SIRALI olmali
# (haftasonu-egitimi, haftasonu'dan once; muhasebe-terimleri, terimler'den once).
# Slug tablosu tek kaynaktan (dil_yollari.py): bot.py'nin dil secicisi ayni
# tabloyu kullanir — secici ile sitemap/dosya adlari asla ayrismaz (18.10).
# 2026-10-22: en'e ozel gecis tum dil agaclarina genellesti (de/ru/zh tablolari
# kullanici karariyla eklendi); _en_slug_degistir kopyasi kaldirildi — tek
# mantik dil_yollari.slug_degistir'de.
from dil_yollari import (_SLUG_ESLEME, SLUG_TANILAR, hedef_dosya, hedef_url,
                         menu_tazele, slug_degistir, tr_yolu)
import terim_gruplari
# sitemap lastmod hesabi (2026-12-02): dil terim grubu sayfalarinda mtime
# yerine icerik ozeti kullanilir — CI'da actions/checkout tum dosyalarin
# mtime'ini klon anina esitler, yani mtime derleme gunu demektir.
import sitemap_lastmod


def dil_yollarini_cevir(kok: Path, dil: str) -> int:
    """dil/ altindaki Turkce slug'li yollari o dilin adlarina cevirir (baglantilari
    yeniden yazar + dosya/dizin adlarini degistirir); donus: degisen dosya sayisi.
    en icinde eski davranisin birebir aynisi (en_yollarini_ingilizcele'nin genel hali)."""
    dil_kok = kok / dil
    if dil not in _SLUG_ESLEME or not dil_kok.exists():
        return 0
    tablo = _SLUG_ESLEME[dil]
    tani = SLUG_TANILAR[dil]
    dil_oneki = f"/{dil}/"
    hreflang_kod = DILLER[dil]["hreflang"]
    nitelik_re = re.compile(r"(href|src|content)=(['\"])([^'\"]*)\2")
    jsonld_re = re.compile(r'("(?:url|mainEntityOfPage)"\s*:\s*"[^"]*")')

    def _nitelik(m: "re.Match[str]") -> str:
        nitelik, deger = m.group(1), m.group(3)
        if not tani.search(deger):
            return m.group(0)
        # content= hem og:url (URL) hem og:description (metin) tasiyabilir:
        # yalnizca URL bicimli degerlerde slug degistir, metne dokunma.
        if nitelik == "content" and not deger.startswith(("http://", "https://", "/")):
            return m.group(0)
        # Mutlak URL ve /dil/ icermiyorsa TR canonical veya dis baglantidir.
        if deger.startswith(("http://", "https://")) and dil_oneki not in deger:
            return m.group(0)
        return f'{nitelik}="{slug_degistir(deger, dil)}"'

    sayi = 0
    # (1) DOSYA/DIZIN ADLARI ONCE degisir: asagidaki icerik yazimindaki site-arama
    # varlik filtresi YENI adlari gormeli. Tersi sira ilk kosuda tum kayitlari
    # dusuruyordu (2026-10-22 bulgusu: de/ru/zh 124->2 kayit; en'de gunlerdir
    # idempotent kostugu icin gorulmemisti).
    import os as _os
    for eski, yeni_ad in tablo:
        eski_hub, yeni_hub = dil_kok / (eski + ".html"), dil_kok / (yeni_ad + ".html")
        # is_file korumasi: "<slug>.html" ADLI dizin patolojik; unlink IsADirectory
        # firlatip tum dilin gocunu atlatabilir (2026-11-10 mimar notu).
        if eski_hub.exists() and eski_hub.is_file():
            # 2026-11-10: yazar artik dogrudan yerel adla yaziyor; hedef varsa
            # TAZE ya da kalicidir, eski TR-adli kalinti uzerine yazmasin —
            # kalintiyi sil, hedefi koru (10.11 iptal-kosu kalintilari).
            if yeni_hub.exists():
                eski_hub.unlink()
            else:
                eski_hub.rename(yeni_hub)
            sayi += 1
        eski_dizin, yeni_dizin = dil_kok / eski, dil_kok / yeni_ad
        if eski_dizin.exists() and eski_dizin.is_dir():
            import shutil as _shutil
            if yeni_dizin.exists():
                # 2026-10-31: KISMI AGAC KORUMASI. Sure butcesi doldugunda
                # eski_dizin eksik yazilmis olabilir; eski "rmtree + rename"
                # o durumda hedef dizindeki saglam dosyalari da siliyordu
                # (30.10 kosusu: zh/gupiao/index.html silindi, commit
                # rebase'inde modify/delete cakismasi -> kosu bosa gitti).
                # Artik tasima BIRLESTIRME: yalnizca kaynakta bulunup hedefte
                # OLMAYAN dosyalar tasinir; cakisan ciftte hedef taze/kalicidir,
                # kaynak kalintisi silinir (2026-11-10 yazici duzeltmesi).
                for _f in list(eski_dizin.rglob("*")):
                    if not _f.is_file():
                        continue
                    _hedef = yeni_dizin / _f.relative_to(eski_dizin)
                    if _hedef.exists():
                        if _f.suffix.lower() == ".html":
                            _f.unlink()  # ceviri icerigi: hedef taze/kalicidir
                        else:
                            # 2026-11-10 (mimar bulgusu): varliklar (js/css/xml)
                            # her kosuda varliklari_kopyala ile TR dizinine TAZE
                            # kopyalanir; cakismada silinirlerse dil agacindaki
                            # kopya sonsuza kadar donar. Icerik farkliysa kaynak
                            # (taze) hedefe gecer.
                            if _f.read_bytes() != _hedef.read_bytes():
                                _shutil.move(str(_f), str(_hedef))
                            else:
                                _f.unlink()
                    else:
                        _hedef.parent.mkdir(parents=True, exist_ok=True)
                        _shutil.move(str(_f), str(_hedef))
                _shutil.rmtree(eski_dizin, ignore_errors=True)
            else:
                eski_dizin.rename(yeni_dizin)
            sayi += 1
        # (1b) yenilen dizindeki LEGACY dosya adlari ("<tarih>-derin-analiz.html")
        # da yerellestirilir — yoksa baglanti "<tarih>-<yeni>.html" yazip dosya
        # eski ekta kaliyordu. en HARIC: orada eski adlar _redirects glob'lariyla
        # tasinir, dokunulmaz (07.10'dan beri kanitli davranis).
        if dil != "en" and yeni_dizin.exists():
            for f in list(yeni_dizin.iterdir()):
                if not f.is_file():
                    continue
                hedef_ad = slug_degistir(f.name, dil)
                if hedef_ad != f.name:
                    hedef = f.with_name(hedef_ad)
                    if not hedef.exists():
                        f.rename(hedef)
                        sayi += 1
    # (2) Podcast besleme dosyasi: podcast-raporlar.xml -> podcast-<raporlar-yeni>.xml
    # (en: podcast-reports.xml — eski davranis; de/ru/zh: berichte/otchety/baogao)
    esle = dict(tablo)
    if esle.get("radyo") and esle.get("raporlar"):
        podcast = dil_kok / esle["radyo"] / "podcast-raporlar.xml"
        if podcast.exists():
            podcast.rename(dil_kok / esle["radyo"] / f"podcast-{esle['raporlar']}.xml")
            sayi += 1
    # (2b) Site RSS'i build.sh tarafindan uretilir (dist/raporlar.xml ve dil
    # kopyalari); burada ayrica islem yapilmaz.
    # (3) Icerik yeniden yazimi (baglantilar, JSON-LD, site-arama "u", hreflang)
    hedefler = list(dil_kok.rglob("*.html")) + list(dil_kok.rglob("*.xml")) + [kok / "sitemap.xml"] + [dil_kok / "site-arama.json"]
    for dosya in hedefler:
        if not dosya.exists():
            continue
        metin = dosya.read_text(encoding="utf-8", errors="replace")
        if not tani.search(metin):
            continue
        if dosya.suffix == ".json":
            # 2026-10-11: eski lambda degeri group(1)[5:-1] ile kirpiyordu; bot
            # dosyayi "u": "..." (iki nokta sonrasi bosluklu) yazdigi icin
            # degerin acilis tirnagi iceride kaliyor ve "u":""deger" olusuyordu
            # (en/site-arama.json 9 Ekim'den beri gecersiz JSON). Simdi yalniz
            # deger yakalanip donusturuluyor; bicim (bosluklar) korunur.
            yeni = re.sub(r'("u"\s*:\s*")([^"]*)(")',
                          lambda m: m.group(1) + slug_degistir(m.group(2), dil) + m.group(3), metin)
            # 15.10: hisse detay sayfalari TR indekse eklendi; en sitesinde hisse/
            # dizini YOK (dil agacinda o adla bir dizin yok). Hedef dosyasi bu dil
            # agacinda bulunmayan kayitlar aramayi kirik linklerle doldurur —
            # var-olmayanlar dusurulur (de/ru/zh'de hisse->aktien/aktsii/gupiao
            # olarak yeniden adlandirildigindan kayitlar yerinde bulunur).
            if dosya.name == "site-arama.json":
                try:
                    _veri = json.loads(yeni)
                    _eski_adet = len(_veri.get("sayfalar") or [])
                    _veri["sayfalar"] = [s for s in (_veri.get("sayfalar") or [])
                                         if (dil_kok / (s.get("u") or "")).exists()]
                    if len(_veri["sayfalar"]) != _eski_adet:
                        yeni = json.dumps(_veri, ensure_ascii=False)
                except Exception:
                    pass  # JSON bozuksa dokunma; mevcut davranis (slug rewrite) yeterli
        elif dosya.suffix == ".xml" and dosya.name == "sitemap.xml" and dosya.parent == kok:
            # kok sitemap: yalnizca bu dilin hreflang alternatifleri degisir
            # (zh "zh-Hans" tasir — DILLER tablosundan; duz yazim zh'yi kacirirdi)
            yeni = re.sub(rf'(<xhtml:link[^>]*hreflang="{re.escape(hreflang_kod)}"[^>]*>)',
                          lambda m: slug_degistir(m.group(1), dil), metin)
        else:
            yeni = nitelik_re.sub(_nitelik, metin)

            def _jsonld(m: "re.Match[str]") -> str:
                parca = m.group(1)
                if parca.startswith('"https') and dil_oneki not in parca:
                    return parca  # TR canonical veya dis URL
                return slug_degistir(parca, dil)
            yeni = jsonld_re.sub(_jsonld, yeni)
        if yeni != metin:
            dosya.write_text(yeni, encoding="utf-8")
            sayi += 1
    # Podcast besleme dosyasi yukarida (1. adimdan sonra) ele alindi.
    return sayi


# ----------------------------------------------------------------------------
# 5.6) TERIM HARF-GRUPLARININ DIL-YEREL YENIDEN HARFLENDIRILMESI (2026-10-27)
# ----------------------------------------------------------------------------

# Kart acilis ozellikleri bot üretiminde (id, style) dizili; taklit/eski yapida
# data-ara arada kalabilir — regex nitelik sirasina bagli degil, id yakalayicidir.
_TERIM_KART_RE = re.compile(
    r"<div class='card terim-oge'[^>]*id='t(\d+)'[^>]*>(.*?)</div>", re.S)
_TERIM_ADI_RE = re.compile(r"<strong style='color:var\(--accent\)'>([^<]+)</strong>")
_TERIM_CUBUK_RE = re.compile(r'<p class="terim-grup-cubugu"[^>]*>.*?</p>', re.S)
_TERIM_INDIS_RE = re.compile(r'<p id="terim-indeks"[^>]*>.*?</p>', re.S)


def _div_kapanisi(metin: str, baslangic: int) -> int:
    """baslangic'ta acilan <div>'in kapanis etiketinin BAS indeksi (dengeli
    div sayimi; kart bloklarinda icice div yok, terim-liste div'inin kapanisi
    icin kullanilir)."""
    derinlik = 0
    for m in re.finditer(r"<div\b[^>]*>|</div>", metin[baslangic:]):
        if m.group(0).startswith("</"):
            derinlik -= 1
            if derinlik == 0:
                return baslangic + m.start()
        else:
            derinlik += 1
    return -1


# 2026-10-31: terim harf-grup sayfalarinin <title>/meta alanlari iskelet
# dosyadan (ilk bulunan grup sayfasindan) kopyalaniyordu. Sonuc: en/terms/a-b.html
# basligi "Terimler ve Tanimlar: A-B" (Turkce) kaliyor, en/terms/c-d.html ise
# a-b'nin "134 terimlik A-B grubu..." aciklamasini tasiyordu (39 sayfa, 4 dil).
# Basliklar hub sayfalarinin yerlesik adlariyla ayni tutuldu.
_TERIM_BASLIK = {
    "tr": "Terimler ve Tanımlar",
    "en": "Stock Exchange Dictionary",
    "de": "Börsenlexikon",
    "ru": "Биржевой словарь",
    "zh": "交易所术语词典",
}
_TERIM_META = {
    "tr": "{n} terimlik {etiket} grubu ekonomi ve finans sözlüğü: TCMB, Rekabet "
          "Kurumu ve yatırım sözlüklerinden kaynaklı tanımlar.",
    "en": "{n} terms in the {etiket} group of the stock exchange dictionary: "
          "definitions drawn from central bank, competition authority and "
          "investor glossaries.",
    "de": "{n} Begriffe der Gruppe {etiket} im Börsenlexikon: Definitionen aus "
          "Zentralbank-, Wettbewerbs- und Anlegerglossaren.",
    "ru": "{n} терминов группы {etiket} в биржевом словаре: определения из "
          "глоссариев центрального банка, антимонопольного органа и "
          "инвестиционных справочников.",
    "zh": "{n} 条 {etiket} 组术语：来自央行、竞争管理局与投资词典的定义。",
}


def terimler_gruplari_yeniden_dagit(kok: Path, diller: list[str]) -> dict:
    """Çevrilmiş terim harf-grup sayfalarını, ÇEVİLMİŞ terim adlarına göre o
    dilin harf-gruplarına (terim_gruplari.py) yeniden dağıtır.

    bot.py TR'de grup sayfalarını TR harflerine göre üretir (terimler/a-b.html
    ...); i18n bunları çevirir (en/terms/a-b.html ...). Harflendirme dili
    bağımlıdır: "Letter of Credit" TR'de A'dadır, İngilizce'de L'de — bu yüzden
    TR-alfabesi başlıkları çevrilmiş sayfada anlamsızdı (27.10 ölçümü). Bu adım
    çevrilmiş kartları dilin alfabesine göre gruba atar, DİL-YEREL adlı sayfaları
    yazar (ru: а-в..., zh: pinyin a-c...), TR-adlı dosyaları kaldırır, dil
    hub'ının terim indisini ve grup çubuklarını dil gruplarına bağlar ve dil
    site-arama.json'ındaki terim kayıtlarını tazeler. Kart anchor id'leri
    (t0, t1, ...) çeviride korunur: hub linkleri ile kartlar aynı id'lerle
    bağlanır. Hub çevirisi kuyrukta kaldıysa o dil atlanır (fail-open)."""
    ozet: dict[str, str] = {}
    for dil in diller:
        terimler_ad = slug_degistir("terimler", dil)
        hub = kok / dil / f"{terimler_ad}.html"
        if not hub.exists():
            ozet[dil] = "hub-yok"
            continue
        # 1) TR-adlı çevrilmiş grup dosyalarından kartları topla
        kartlar: dict[str, str] = {}
        adlar: dict[str, str] = {}
        iskelet: str | None = None
        tr_dosyalar: list[Path] = []
        _tr_sluglar = set(terim_gruplari.grup_sluglari("tr"))
        # 2026-10-31: kartlar TR slug listesiyle aranıyordu; hedef dilin grup
        # adları TR'den farklı olabildiği için bazı dosyalar HİÇ okunmuyordu
        # (TR 'r-s' / EN 'q-s': en/terms/q-s.html'deki 190 kart toplanmıyor,
        # yeniden dağıtımda düşüyordu — en 1332 -> 1141 kart, 9 -> 7 grup).
        # Artık dizindeki TÜM grup dosyaları okunur; SİLME kuralı değişmez
        # (yalnızca TR-adlı eski dosyalar, dağıtımda yoksa kaldırılır).
        _grup_dizini = kok / dil / terimler_ad
        _grup_dosyalari = sorted(_grup_dizini.glob("*.html")) if _grup_dizini.exists() else []
        _mevcut_kart = 0
        for dosya in _grup_dosyalari:
            if dosya.stem in _tr_sluglar:
                tr_dosyalar.append(dosya)
            metin = dosya.read_text(encoding="utf-8")
            if iskelet is None:
                iskelet = metin
            for m in _TERIM_KART_RE.finditer(metin):
                _mevcut_kart += 1
                ad_m = _TERIM_ADI_RE.search(m.group(2))
                if ad_m:
                    kartlar["t" + m.group(1)] = m.group(0)
                    adlar["t" + m.group(1)] = ad_m.group(1)
        # Güvenlik ağı: toplanan kart sayısı dizindeki toplamdan azsa dağıtım
        # sözlüğü KÜÇÜLTÜR (terim kaybı). Böyle bir durumda hiç yazmayız.
        if kartlar and len(kartlar) < _mevcut_kart:
            ozet[dil] = f"korundu ({len(kartlar)}/{_mevcut_kart} kart)"
            continue
        if not (kartlar and iskelet):
            ozet[dil] = "kart-yok"
            continue
        # 2) çevrilmiş terim adına göre dilin harf-gruplarına dağıt
        sira_harf = terim_gruplari.harf_sirasi(dil)

        def _sira_anahtar(u):
            _tid, terim, _blok = u
            h = terim_gruplari.terim_bas_harf(dil, terim) or ""
            i = sira_harf.index(h) if h in sira_harf else len(sira_harf)
            return (i, terim.casefold(), int(_tid[1:]))

        dagitim: dict[str, list] = {}
        for tid, terim in adlar.items():
            slug = terim_gruplari.terim_grup_slug(dil, terim)
            dagitim.setdefault(slug, []).append((tid, terim, kartlar[tid]))

        def _cubuk(aktif_slug, on_ek=""):
            # on_ek: dil hub'i dil agaci kokunde durur (""); grup sayfalari
            # terimler_ad/ klasorunde oldugundan kendi iclerinde "../" girmeli
            # (cift onek /en/terms/terms/... kirik link uretir).
            parcalar = []
            for g in terim_gruplari.gruplar(dil):
                if g["slug"] not in dagitim:
                    continue  # bos grup sayfasi uretilmedi
                stil = ("background:var(--accent); color:#fff; border-color:var(--accent)"
                        if g["slug"] == aktif_slug else "background:var(--card)")
                parcalar.append(
                    f"<a href='{on_ek}{terimler_ad}/{g['slug']}.html' style='display:inline-block; "
                    f"margin:2px 6px 2px 0; padding:4px 10px; border:1px solid var(--line); "
                    f"border-radius:8px; {stil}; text-decoration:none'>{g['etiket']}</a>")
            return " ".join(parcalar)

        # 3) dil-yerel grup sayfalarını yaz; TR-adlı dosyaları kaldır
        yazilan = 0
        for slug, uye in dagitim.items():
            uye.sort(key=_sira_anahtar)
            kart_blok, son_harf = [], None
            for _tid, terim, blok in uye:
                h = terim_gruplari.terim_bas_harf(dil, terim) or ""
                if h != son_harf:
                    kart_blok.append(f"<h2 class='section-title'>{h}</h2>")
                    son_harf = h
                kart_blok.append(blok)
            etiket = terim_gruplari.grup_etiketi(dil, slug)
            sayfa = iskelet
            # 2026-10-31: baslik ve meta artik iskeletten KOPYALANMAZ; her grup
            # icin dil-yerel baslik + kendi terim sayisina ve harf grubuna ozel
            # aciklama yazilir (onceden c-d sayfasi a-b'nin aciklamasini tasiyordu).
            _baslik = f"{_TERIM_BASLIK.get(dil, _TERIM_BASLIK['tr'])}: {etiket}"
            _meta = _TERIM_META.get(dil, _TERIM_META["tr"]).format(n=len(uye), etiket=etiket)
            sayfa = re.sub(r"<title>.*?</title>",
                           lambda m: f"<title>{_baslik}</title>", sayfa, count=1)
            for _kalip, _deger in (
                    (r'(<meta name="description" content=")[^"]*(")', _meta),
                    (r'(<meta property="og:title" content=")[^"]*(")', _baslik),
                    (r'(<meta property="og:description" content=")[^"]*(")', _meta),
                    (r'(<meta name="twitter:title" content=")[^"]*(")', _baslik),
                    (r'(<meta name="twitter:description" content=")[^"]*(")', _meta)):
                sayfa = re.sub(_kalip, lambda m, _d=_deger: m.group(1) + _d + m.group(2),
                               sayfa, count=1)
            sayfa = re.sub(r"<strong>([^<]*)</strong>",
                           lambda m: f"<strong>{etiket}</strong>", sayfa, count=1)
            grup_url = f"{SITE_URL}{dil}/{terimler_ad}/{slug}"
            sayfa = re.sub(r'(<link rel="canonical" href=")[^"]*(")',
                           lambda m: m.group(1) + grup_url + m.group(2), sayfa, count=1)
            sayfa = re.sub(r'(property="og:url" content=")[^"]*(")',
                           lambda m: m.group(1) + grup_url + m.group(2), sayfa, count=1)
            # Terim harf-grup sayfalari diller arasi 1:1 karsiliksiz
            # (harflendirme dil-bagimli). Yanlis eslesen hreflang yerine hic
            # hreflang yazilmaz; sitemap de bunlari kendi kaydi olarak listeler
            # (30.10.2026). Kalibi koruyan eski satirlar da temizlenir.
            sayfa = re.sub(
                r'[ \t]*<link rel="alternate" hreflang="[^"]+" href="[^"]*">\n?',
                "", sayfa)
            sayfa = _TERIM_CUBUK_RE.sub(
                f'<p class="terim-grup-cubugu" style="margin:10px 0 0">{_cubuk(slug, "../")}</p>', sayfa)
            lm = re.search(r'<div[^>]*id="terim-liste"[^>]*>', sayfa)
            if not lm:
                continue  # iskelet beklenmedik bicimde; bu grup atlanir
            kapanis = _div_kapanisi(sayfa, lm.start())
            if kapanis < 0:
                continue
            sayfa = sayfa[:lm.end()] + "".join(kart_blok) + sayfa[kapanis:]
            # 30.10.2026: iskelet, kaynak TR grubunun menusunu tasiyor
            # (or. de/begriffe/c-d, terimler/a-b menusuyle kaliyordu). Yeni
            # dil-yerel dosya yoluna gore secici baglantilarini tazele.
            sayfa, _ = menu_tazele(
                sayfa, Path(dil) / terimler_ad / f"{slug}.html", kok, SITE_URL)
            _kart = kok / dil / terimler_ad / f"{slug}.html"
            # 2026-11-10: icerik degismediyse yazma — aksi halde her kosuda
            # ~160 dosyanin mtime'i tazeleniyor; sitemap en sonda yazildigindan
            # bu kayitlarin lastmod'u her kosuda bugune cekiliyordu.
            if not _kart.exists() or _kart.read_text(encoding="utf-8") != sayfa:
                _kart.write_text(sayfa, encoding="utf-8")
            yazilan += 1
        for dosya in tr_dosyalar:
            # Dil-yerel ad TR adıyla çakışıyorsa (ör. en a-b, ru r-s) dosya
            # zaten dil-yerel kartlarla ÜZERİNE YAZILDI — silinirse yeni
            # sayfa da gider; yalnız gerçekten TR-adlı eski dosyalar kalkar.
            if dosya.stem not in dagitim:
                dosya.unlink()

        # 4) dil hub'ı: terim indisi ve grup çubuğu çevrilmiş adlarla tazelenir
        hub_metin = hub.read_text(encoding="utf-8")
        indeks = " ".join(
            f"<a href='{terimler_ad}/{terim_gruplari.terim_grup_slug(dil, adlar[tid])}.html#{tid}' "
            f"style='white-space:nowrap'>{adlar[tid]}</a>"
            for tid in sorted(adlar, key=lambda x: int(x[1:])))
        hub_metin = _TERIM_CUBUK_RE.sub(
            f'<p class="terim-grup-cubugu" style="margin:10px 0 0">{_cubuk(None)}</p>', hub_metin)
        hub_metin = _TERIM_INDIS_RE.sub(
            f'<p id="terim-indeks" style="line-height:2.1">{indeks}</p>', hub_metin)
        hub.write_text(hub_metin, encoding="utf-8")

        # 5) dil site-arama.json: TR-adlı grup kayıtları düştü (dosyalar silindi);
        # dil-yerel kayıtlar çevrilmiş terim adlarıyla eklenir.
        arama_yol = kok / dil / "site-arama.json"
        if arama_yol.exists():
            try:
                _v = json.loads(arama_yol.read_text(encoding="utf-8"))
                _sk = [s for s in (_v.get("sayfalar") or [])
                       if not re.match(rf"^{re.escape(terimler_ad)}/[a-z0-9-]+\.html$",
                                       str(s.get("u") or ""))]
                for slug, uye in dagitim.items():
                    _sk.append({"b": f"Terimler ve Tanımlar: {terim_gruplari.grup_etiketi(dil, slug)}",
                                "u": f"{terimler_ad}/{slug}.html",
                                "t": " ".join(u[1] for u in sorted(uye, key=_sira_anahtar))[:18000]})
                _v["sayfalar"] = _sk
                arama_yol.write_text(json.dumps(_v, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass  # bozuk JSON'a dokunma; mevcut davranis korunur

        ozet[dil] = f"{yazilan} grup sayfasi, {len(adlar)} terim"
    return ozet


# ----------------------------------------------------------------------------
# 6) SITEMAP ALTERNATIFLERI (opt-in)
# ----------------------------------------------------------------------------


def _etiket(blok: str, ad: str) -> str | None:
    m = re.search(rf"<{ad}>([^<]+)</{ad}>", blok)
    return m.group(1).strip() if m else None


def _arsiv_url_mu(loc: str) -> bool:
    """Tarihli arsiv URL'si mi? (/raporlar/2026-12-02, /en/reports/2026-12-02)

    Tarihli arsivler yayindan sonra degismez; kalan her sey yerinde yazilir.
    Ayrim URL'den yapilir cunku dosya adi kurali tum dillerde ayni.
    """
    return bool(re.search(r"/\d{4}-\d{2}-\d{2}$", loc))


def _urlset(kayitlar: list[str]) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
        'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
        + "\n".join(kayitlar)
        + "\n</urlset>\n"
    )


def _sitemap_index(parcalar: list[tuple[str, str]]) -> str:
    satirlar = []
    for ad, lm in parcalar:
        etiket = f"<lastmod>{lm}</lastmod>" if lm else ""
        satirlar.append(f"  <sitemap><loc>{SITE_URL}{ad}</loc>{etiket}</sitemap>")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(satirlar)
        + "\n</sitemapindex>\n"
    )


def _url_bloku(loc: str, attr: dict, alternatifler: list[str]) -> str:
    # 2026-12-03: <changefreq> ve <priority> yazilmiyor. Google bu iki etiketi
    # yok sayiyor (build-sitemap: "Google bu degerleri yok sayar"); 1.331
    # kayitta ~%7 gereksiz bayt ve gercek olmayan bir sinyal uretiyorlardi.
    parcalar = [f"  <url>", f"    <loc>{loc}</loc>"]
    if attr.get("lastmod"):
        parcalar.append(f"    <lastmod>{attr['lastmod']}</lastmod>")
    parcalar.extend(alternatifler)
    parcalar.append("  </url>")
    return "\n".join(parcalar)


def sitemap_guncelle(kok: Path, diller: list[str]) -> dict:
    """Sitemap'i "her sayfa kayitli olsun" ilkesine gore yeniden kurar.

    - Mevcut Turkce kayitlarin lastmod degerleri korunur.
    - Sitemap'te OLMAYAN Turkce sayfalar eklenir (or. haftasonu-egitimi.html).
    - Her kayit icin hreflang alternatifleri + her dil icin ayri <url> blogu yazilir.
    - Islem idempotent: tekrar calistirildiginda ciktii ayni kalir.
    """
    yol = kok / "sitemap.xml"
    if not yol.exists():
        return {"durum": "sitemap.xml yok"}
    # 2026-12-03: sitemap.xml artik bir <sitemapindex> olabilir (harita ikiye
    # bolundu). Ham okuma, dizin dosyasindaki iki <loc>'u sayfa sanip
    # tr_kayitlar'i bosaltirdi; 2. adim da TUM Turkce sayfalari "bugun"
    # lastmod'uyla yeniden eklerdi. harita_metni iki bicimi birlestirir.
    xml = sitemap_lastmod.harita_metni(kok)
    durum = sitemap_lastmod.durum_oku()

    # 1) mevcut kayitlari oku
    tr_kayitlar: dict[str, dict] = {}
    dis_bloklar: list[str] = []
    for blok in re.findall(r"<url>.*?</url>", xml, re.S):
        loc = _etiket(blok, "loc")
        if not loc:
            continue
        attr = {"lastmod": _etiket(blok, "lastmod")}
        if SITE_URL in loc:
            kismi = loc.split(SITE_URL, 1)[1]
            if kismi.split("/")[0] in DILLER:
                continue  # dil kaydi; yeniden uretilecek
            if kismi.split("/")[0].startswith("_"):
                continue  # "_" ile baslayan kayitlar sitemap'ten dusurulur
            tr_kayitlar[kismi] = attr
        else:
            dis_bloklar.append(blok)

    # 1b) Tarihli sayfalarda dosya adindaki tarih ESASDIR (2026-12-02).
    # Onceden yalniz "kayitli deger dosya adindan eskiyse" dosya adi kazaniyordu;
    # daha yeni kayitli deger korunuyordu. Bu kural, bot.py'nin her gun derleme
    # tarihini yazdigi donemde 995 tarihli URL'nin 730'unu bozdu: ornegin
    # /derin-analiz/2026-09-09 kaydi lastmod=2026-12-01 tasiyordu. Google
    # <lastmod>'u yalniz "tutarli ve dogrulanabilir" oldugunda kullanir
    # (build-sitemap: "sayfanin son degisikligiyle karsilastirarak"); gercek
    # tarihten yeni bir deger sinyali guvenilmez kilar. Tarihli arsiv yayindan
    # sonra degismez; bu yuzden dosya adi her kosulda kazanir. i18n.yml sitemap'i
    # bot.py'den bagimsiz yazabildigi icin duzeltme burada da sart.
    for _sy, _attr in tr_kayitlar.items():
        _m = re.search(r"(\d{4}-\d{2}-\d{2})", _sy)
        if _m:
            _attr["lastmod"] = _m.group(1)

    # 2) eksik Turkce sayfalari ekle
    bugun = time.strftime("%Y-%m-%d")
    eklenen: list[str] = []
    for rel in turkce_sayfalar(kok):
        sy = seo_yol(rel)
        if sy not in tr_kayitlar:
            # 2026-11-15: yeni sayfa mevcut kayitlarin EN BUYUK lastmod'unu
            # aliyordu; hafta sonu uretilen sayfa 2 gun geriye tarihleniyordu
            # (15.11 gundem/okul sayfalari 13.11 gorundu, cunku hafta sonu
            # bot.py kosmuyor ve statik kayitlarin lastmod'u cuma gununde
            # kaliyor). Dosya adindaki tarih esastir; tarih yoksa bugun.
            _m = re.search(r"(\d{4}-\d{2}-\d{2})", rel.name)
            _lm = _m.group(1) if _m else bugun
            tr_kayitlar[sy] = {"lastmod": _lm}
            eklenen.append(sy or "/")

    # 3) yeniden yaz
    bloklar: list[str] = []
    dil_sayisi = 0
    # 2026-11-10: dil-basina ayna haritalar (en/de/ru/zh sitemap.xml) da ayni
    # veriden uretilir; robots.txt bu dosyalari duyurur. Eski halde bu
    # dosyalari yazan commitli kod yoktu — yetim artefakt kaliyorlardi.
    dil_bloklari: dict[str, list[str]] = {d: [] for d in diller}
    for sy in sorted(tr_kayitlar):
        attr = tr_kayitlar[sy]
        if re.match(r"^terimler/[a-z0-9-]+$", sy):
            # Terim harf-grup sayfalari diller arasi 1:1 karsiliksizdir (her dil
            # kendi alfabesine harflendirir; terim_gruplari.py). Bu yuzden
            # hreflang alternatifi URETILMEZ: TR grubunu baska dilin hub'ina
            # eslemek "ayni sayfa" iddiasi yanlistir ve karsilikli olmadigi
            # icin Google kumeyi yok sayar. Her grup kendi <url> kaydidir;
            # dil-yerel gruplar 3b adiminda eklenir (30.10.2026).
            bloklar.append(_url_bloku(f"{SITE_URL}{sy}", attr, []))
            continue
        if (sy in {g[:-5] for g in GENERASYON_HARIC}
                or sy.startswith(MUHASEBE_GRUP_ONEKI)) \
                and sy not in {g[:-5] for g in DIL_SAYFASI_VERIDEN}:
            # Dil kopyasi uretilmeyecek sayfalar: yalnizca TR canonical kaydi
            # (sy uzantisiz URL yolu; GENERASYON_HARIC dosya adi tutar).
            # 2026-11-04: muhasebe-terimleri/<harf> grup sayfalari da bu daldadir
            # — dil muadilleri veriden uretilen ayri sayfalardir, 1:1 esleme yok.
            bloklar.append(_url_bloku(f"{SITE_URL}{sy}", attr, []))
            continue
        # Dil ad eslemesi kaynaktan: en/raporlar degil /en/reports yazilir.
        # Eski hali her /en/... dil blokunu ve hreflang alternatifini KIRIK
        # uretiyordu (dosyalar reports.html gibi adliydi) — 18.10 duzeltme.
        # Dil kopyası diskte varsa listele (2026-11-07 denetim: çeviri
        # gecikmesindeki tarihli sayfalar + /{dil}/temettu sitemap'te olmayanı
        # duyuruyordu; hreflang alternatifleri de aynı süzgece bağlandı).
        def _dil_dosyasi_var(d):
            s = slug_degistir(sy, d)
            p = s.strip("/")
            if not p:
                return (kok / d / "index.html").exists()
            if s.endswith("/"):
                return (kok / d / p / "index.html").exists()
            return (kok / d / (p + ".html")).exists()

        mevcut_diller = [k for k in ["tr"] + diller if k == "tr" or _dil_dosyasi_var(k)]
        alternatifler = [
            f'    <xhtml:link rel="alternate" hreflang="{DILLER[k]["hreflang"]}" '
            f'href="{SITE_URL}{k + "/" if k != "tr" else ""}{slug_degistir(sy, k)}"/>'
            for k in mevcut_diller
        ]
        alternatifler.append(
            f'    <xhtml:link rel="alternate" hreflang="x-default" href="{SITE_URL}{sy}"/>'
        )
        bloklar.append(_url_bloku(f"{SITE_URL}{sy}", attr, alternatifler))
        for d in diller:
            if not _dil_dosyasi_var(d):
                continue
            _dil_blok = _url_bloku(f"{SITE_URL}{d}/{slug_degistir(sy, d)}", attr, alternatifler)
            bloklar.append(_dil_blok)
            dil_bloklari[d].append(_dil_blok)
            dil_sayisi += 1

    # 3b) Dil-yerel terim harf-gruplari: TR grubuyla 1:1 eslesmedikleri icin
    # hreflang'siz, kendi <url> kayitlari olarak listelenir (30.10.2026:
    # bu sayfalar sitemap'te hic yoktu; 40 sayfa arama motoruna yalnizca ic
    # baglantidan gorunuyordu).
    for d in diller:
        grup_dizini = kok / d / slug_degistir("terimler", d)
        if not grup_dizini.is_dir():
            continue
        for dosya in sorted(grup_dizini.glob("*.html")):
            rel = dosya.relative_to(kok)
            # mtime degil icerik ozeti: CI'da actions/checkout mtime'i klon
            # anina esitler, yani mtime "derleme gunu" demek olurdu.
            lm = sitemap_lastmod.lastmod_hesapla(
                durum, seo_yol(rel), str(dosya), bugun)
            _grup_blok = _url_bloku(
                f"{SITE_URL}{seo_yol(rel)}",
                {"lastmod": lm}, [])
            bloklar.append(_grup_blok)
            dil_bloklari[d].append(_grup_blok)
            dil_sayisi += 1

    bloklar.extend("  " + b.strip() for b in dis_bloklar)

    # 2026-12-03 (kullanici karari): harita degisebilirlik ekseninde ikiye
    # bolunur. Tarihli arsiv yayindan sonra degismez; canli sayfalar her gun
    # tazelenir. Tek dosyada ikisi birlikteyken Search Console'da "kesfedilen
    # URL" tek sayi olarak gorunuyor, hangi sinifin indekslendigi ayirt
    # edilemiyordu. Google birden fazla site haritasi ve bir dizin dosyasi
    # kullanmayi destekliyor (build-sitemap).
    arsiv_bloklar = [b for b in bloklar if _arsiv_url_mu(_etiket(b, "loc") or "")]
    canli_bloklar = [b for b in bloklar if not _arsiv_url_mu(_etiket(b, "loc") or "")]

    parcalar: list[tuple[str, str]] = []
    for ad, kayitlar in (("sitemap-canli.xml", canli_bloklar),
                         ("sitemap-arsiv.xml", arsiv_bloklar)):
        if not kayitlar:
            continue
        (kok / ad).write_text(_urlset(kayitlar), encoding="utf-8")
        parcalar.append((ad, max(_etiket(b, "lastmod") or "" for b in kayitlar)))

    if parcalar:
        yol.write_text(_sitemap_index(parcalar), encoding="utf-8")
    sitemap_lastmod.durum_yaz(durum)

    # 2026-11-10: dil aynalarini yaz (kok haritayla ayni veriden; her ayna o
    # dilin <url> kayitlarini ayni hreflang alternatifleriyle listeler).
    dil_haritalari: dict[str, int] = {}
    for d in diller:
        if not dil_bloklari[d]:
            continue
        _ayna = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n'
            + "\n".join(dil_bloklari[d])
            + "\n</urlset>\n"
        )
        (kok / d / "sitemap.xml").write_text(_ayna, encoding="utf-8")
        dil_haritalari[d] = len(dil_bloklari[d])
    return {
        "durum": "guncellendi",
        "turkce_url": len(tr_kayitlar),
        "dil_url": dil_sayisi,
        "dil_haritalari": dil_haritalari,
        "toplam_loc": len(bloklar) + len(dis_bloklar),
        "eklenen_turkce": eklenen,
    }


# ----------------------------------------------------------------------------
# 7) DOGRULAMA
# ----------------------------------------------------------------------------


def _dogrula_hedef_var_mi(taban: Path, yol: str) -> bool:
    """taban dizinine gore yol'un dosya karsiligini arar: yol, yol.html,
    yol/index.html (yol bos ise taban/index.html). Guzel-URL (uzantisiz)
    baglanti ve dizin index'leri icin 08.11 kurallari."""
    yol = yol.strip("/")
    if not yol:
        adaylar = [taban / "index.html"]
    else:
        adaylar = [taban / yol, taban / f"{yol}.html", taban / yol / "index.html"]
    return any(a.exists() for a in adaylar)


def dogrula(kok: Path, diller: list[str]) -> dict:
    rapor = {"kirik_baglanti": [], "hreflang_eksik": [], "canonical_hatali": [], "canonical_baska_sayfa": [], "uretilmemis": [], "kontrol": 0}
    # 2026-11-08 iki evren duzeltmesi:
    # (1) Dil agaclarlari YERELLESIMIS slug kullaniyor (en/reports, zh/baogao,
    #     ru/portfel...); TR yolu dogrudan {dil}/ altina eklemek butun sayfalari
    #     "uretilmemis" sayiyordu (yalniz 4 dil-koku index'i eslesiyordu).
    #     Hedef dosya artik dil_yollari.hedef_dosya ile cozulur; canonical
    #     beklentisi de bulunmus dosyanin kendi yolundan turetilir.
    # (2) Evren git-takipli sayfalara sinirlandi: yerel _kap_*/_SILME-KUYRUGU
    #     taslaklarinin dil kopyasi beklemez (10-22 dist dersinin ailesi).
    #     Git yoksa/tekelirse fail-open: filtresiz devam.
    try:
        import subprocess
        _g = subprocess.run(["git", "ls-files", "*.html"], cwd=Path(kok).resolve(),
                            capture_output=True, text=True, timeout=30)
        takip = set(_g.stdout.splitlines()) if _g.returncode == 0 else None
    except Exception:
        takip = None
    # Terim harf-grup TR dosyalari dil kopyasi beklemez: dil kopyalari DIL-YEREL
    # grup adlariyla terimler_gruplari_yeniden_dagit'tan cikar (TR-adli cevrilmis
    # dosyalar o adimda silinir); TR-list dolasiminda yanlis "uretilmemis" uretmesin.
    tr_sayfalar = {r.as_posix(): r for r in turkce_sayfalar(kok)
                   if not re.match(r"^terimler/[a-z0-9-]+\.html$", r.as_posix())
                   and (takip is None or r.as_posix() in takip)}
    for dil in diller:
        for rel in tr_sayfalar.values():
            dosya = hedef_dosya(seo_yol(rel), dil, kok, dizin=True)
            rel_p = rel.as_posix()  # Windows'ta \ terimler-haric tutmayi bozuyordu
            if dosya is None:
                rapor["uretilmemis"].append(f"{dil}/{rel_p}")
                continue
            html = dosya.read_text(encoding="utf-8", errors="replace")
            rapor["kontrol"] += 1
            if 'hreflang="x-default"' not in html or f'hreflang="{DILLER[dil]["hreflang"]}"' not in html:
                rapor["hreflang_eksik"].append(f"{dil}/{rel_p}")
            beklenen = f"{SITE_URL}{seo_yol(dosya.relative_to(kok))}"
            kok_url = f"{SITE_URL}{dil}/"
            mc = re.search(r'rel="canonical" href="([^"]+)"', html)
            if not mc:
                rapor["canonical_hatali"].append(f"{dil}/{rel_p}: canonical etiketi yok")
            elif not mc.group(1).startswith(kok_url):
                rapor["canonical_hatali"].append(f"{dil}/{rel_p} -> {mc.group(1)}")
            elif mc.group(1) not in (beklenen, kok_url):
                # Tur tarafinda bilincli olarak hub sayfaya isaret ediyor olabilir
                rapor["canonical_baska_sayfa"].append(f"{dil}/{rel_p} -> {mc.group(1)}")
            # ic baglantilar (script/style icerigi haric — JS icindeki "href" metinleri sahte eslesme uretir)
            govde = re.sub(r"<script\b.*?</script>", "", html, flags=re.S | re.I)
            govde = re.sub(r"<style\b.*?</style>", "", govde, flags=re.S | re.I)
            for href in re.findall(r'(?:href|src)="([^"]+)"', govde):
                if href.startswith(("//", "mailto:", "data:", "#", "javascript:")):
                    continue
                temiz = href.split("#")[0].split("?")[0]
                if temiz.endswith((".md", ".xml")):
                    continue  # CI derleme-urunleri: md aynalari (build.sh) + beslemeler; depoda bulunmazlar
                if href.startswith(SITE_URL):  # site mutlak adresi -> uretilen dosyaya karsilik gelmeli
                    if not _dogrula_hedef_var_mi(kok, temiz[len(SITE_URL):]):
                        rapor["kirik_baglanti"].append(f"{dil}/{rel_p} -> {href}")
                    continue
                if href.startswith("http"):
                    continue
                if temiz.startswith("/"):  # kok-goreli ("/favicon-120.png") kokten cozulur
                    if not _dogrula_hedef_var_mi(kok, temiz):
                        rapor["kirik_baglanti"].append(f"{dil}/{rel_p} -> {href}")
                    continue
                if not _dogrula_hedef_var_mi(dosya.parent, temiz):
                    rapor["kirik_baglanti"].append(f"{dil}/{rel_p} -> {href}")
    return rapor


# ----------------------------------------------------------------------------
# 8) ANA AKIS
# ----------------------------------------------------------------------------


def uretim_calistir(kok: str | Path = ".", diller=("en", "de", "ru", "zh"), provider: str = "llm",
                    sitemap: bool = True, onarim: bool = True) -> dict:
    """bot.py icinden tek satirda cagrilacak giris noktasi.

    Turkce sayfalar yazilmaz; yalnizca {dil}/... altina uretilir. Uretim sonunda
    Turkce dosyalarin sha256'si tekrar kontrol edilir; degismisse hata yukseltilir.
    """
    kok = Path(kok).resolve()
    diller = list(diller)
    onceki = tr_hashleri(kok)
    cevirmen = Cevirmen(provider=provider, onbellek_yolu=str(kok / "i18n-cache.json"))
    kopya = 0
    for d in diller:  # varliklar once kopyalanir: onarim karari bu kumeye dayanir
        kopya += varliklari_kopyala(kok, d)
    ozet = dil_sayfalari_yaz(kok, diller, None, cevirmen, onarim=onarim)
    cevirmen.kaydet()
    sm = sitemap_guncelle(kok, diller) if sitemap else None

    sonraki = tr_hashleri(kok)
    degisen = [k for k in onceki if onceki[k] != sonraki.get(k)]
    if degisen:
        raise RuntimeError("[i18n] Turkce sayfalar degisti: " + ", ".join(degisen[:5]))

    return {
        "diller": ozet["dil"],
        "sayfa": ozet["sayfa"],
        "kopyalanan_varlik": kopya,
        "onarilan_baglanti": ozet["onarilan_baglanti"],
        "medya_baglantisi": ozet["medya_baglantisi"],
        "yeni_ceviri": cevirmen.yeni,
        "onbellekten": cevirmen.onbellekten,
        "sozlukten": cevirmen.sozlukten,
        "devre_disi_saglayici": sorted(cevirmen.devre_disi),
        "cevrilmeyen_parca": cevirmen.atlanan_parca,
        "sure_doldu": cevirmen.sure_doldu,
        "sitemap": sm,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="borsa-raporlari cok dilli katman")
    ap.add_argument("--kok", default=".", help="depo koku (varsayilan: .)")
    ap.add_argument("--diller", default="en,de,ru,zh")
    ap.add_argument("--provider", default="mock", choices=["mock", "llm", "off"])
    ap.add_argument("--sayfalar", default="", help="virgulle ayrilmis sayfa listesi (varsayilan: hepsi)")
    ap.add_argument("--sitemap", action="store_true", help="sitemap.xml'e dil alternatiflerini ekle")
    ap.add_argument("--dogrula", action="store_true", help="sadece dogrula, yazma")
    ap.add_argument("--esdeger", action="store_true",
                    help="TR sayfa ile dil sayfasi yapisal olarak ayni mi (CSS/JS/class)")
    ap.add_argument("--sitemap-dogrula", action="store_true",
                    help="sitemap tam mi: her sayfa kayitli mi, her kayit gercek mi")
    ap.add_argument("--saglayici-test", action="store_true",
                    help="her saglayiciya/modeline tek istek atip durumunu gosterir")
    ap.add_argument("--temizle", action="store_true", help="uretilmis dil dizinlerini sil")
    ap.add_argument("--zorla", action="store_true", help="Turkce degisiklik korumasini atla")
    ap.add_argument("--varliklari-kopyala", action="store_true", default=True,
                    help="css/js/json gibi kok varliklari dil dizinlerine kopyala (varsayilan: acik)")
    args = ap.parse_args()

    kok = Path(args.kok).resolve()
    diller = [d.strip() for d in args.diller.split(",") if d.strip()]

    if args.temizle:
        for d in diller:
            hedef = kok / d
            if hedef.exists():
                shutil.rmtree(hedef)
                print(f"[i18n] silindi: {d}/")
        return 0

    tr_once = tr_hashleri(kok)

    if args.dogrula:
        rapor = dogrula(kok, diller)
        print(json.dumps(rapor, ensure_ascii=False, indent=2))
        return 0 if not (rapor["kirik_baglanti"] or rapor["hreflang_eksik"] or rapor["canonical_hatali"]) else 1

    if args.esdeger:
        rapor = esdegerlik_denetle(kok, diller)
        print(json.dumps(rapor, ensure_ascii=False, indent=2))
        temiz = not (rapor["css_farki"] or rapor["js_farki"] or rapor["sinif_farki"] or rapor["eksik_varlik"])
        return 0 if temiz else 1

    if args.saglayici_test:
        return saglayici_test()

    if args.sitemap_dogrula:
        rapor = sitemap_dogrula(kok, diller)
        print(json.dumps(rapor, ensure_ascii=False, indent=2))
        eksik = rapor.get("eksik_sayilar", {})
        return 0 if not any(eksik.values()) else 1

    sayfa_listesi = None
    if args.sayfalar:
        sayfa_listesi = [Path(s.strip()) for s in args.sayfalar.split(",") if s.strip()]

    # Guvenlik kilidi (22.09 olayi): mock/off saglayiciyla TAM SITE uretimi,
    # yerel anahtarsiz ortamda butun dil sayfalarini sahte ceviriyle
    # yeniden yazmisti. Mock yalnizca --sayfalar ile tekil yapisal pilot
    # icin serbest; tam kosuda acik --zorla ister.
    if args.provider in ("mock", "off") and not sayfa_listesi and not args.zorla:
        raise SystemExit(
            "GUVENLIK: --provider mock/off ile tum site uretimi engellendi. "
            "Yapisal pilot icin --sayfalar ile tek sayfa verin; gercek uretim "
            "icin --provider llm kullanin; bilincli overriding icin --zorla."
        )

    cevirmen = Cevirmen(provider=args.provider, onbellek_yolu=str(kok / "i18n-cache.json"))

    kopya = 0
    if args.varliklari_kopyala and not sayfa_listesi:
        for d in diller:  # varliklar once kopyalanir (onarim karari bu kumeye dayanir)
            kopya += varliklari_kopyala(kok, d)

    ozet = dil_sayfalari_yaz(kok, diller, sayfa_listesi, cevirmen)

    cevirmen.kaydet()

    # Defter (2026-11-12): ceviri harcamasi bot.llm_call'a girmedigi icin
    # kendi zincirinden ozetle yazilir; harcama yoksa satir acilmaz.
    try:
        import kullanim_defteri
        _oz = cevirmen.harcama_ozeti()
        if _oz:
            kullanim_defteri.kaydet_ozet("ceviri", saglayici=_oz[0], model=_oz[1],
                                         token_in=_oz[2], token_out=_oz[3],
                                         deneme=_oz[4], yazan_dagilimi=_oz[5])
    except Exception as _e:
        print(f"[i18n] uyari: ceviri defter kaydi yazilamadi: {_e}", file=sys.stderr)

    if not args.dogrula:
        for dil in diller:
            if dil not in _SLUG_ESLEME:
                continue
            try:
                dil_n = dil_yollarini_cevir(kok, dil)
            except Exception as _goc_hata:
                # 2026-11-10: goc hatasi tum kosuyu (ve asagidaki sitemap
                # tazelemesini) dusurmesin; kalintilar sonraki kosuda yeniden
                # denenir. Sitemap zaten en sonda yaziliyor.
                print(f"[i18n] {dil} gocu ATLANDI: {_goc_hata}", file=sys.stderr)
                continue
            if dil_n:
                print(f"[i18n] {dil} yollari yerellestirildi: {dil_n} degisiklik "
                      f"({', '.join(e + '->' + y for e, y in _SLUG_ESLEME[dil][:3])} ...)")
        # Terim harf-gruplari: cevrilmis kartlari dil alfabesine gore yeniden
        # dagit (dil_yollarini_cevir'den SONRA: TR-adli dosyalar orada son haliyle
        # yazilmis olur; sitemap guncellemesi sitemap_guncelle icinde hub'lardan
        # uretildigi icin sira fark etmez). Fail-open: dagitim hatasi kosuyu
        # kirmaz — eski TR-adli dosyalar kalir, sonraki kosu yeniden dener.
        try:
            dagitim_ozeti = terimler_gruplari_yeniden_dagit(kok, diller)
            if dagitim_ozeti:
                print("[i18n] terim gruplari:", json.dumps(dagitim_ozeti, ensure_ascii=False))
        except Exception as _dagitim_hata:
            print(f"[i18n] terim gruplari dagitimi ATLANDI: {_dagitim_hata}")

        # 30.10.2026: ceviri sonradan uretilen makalelerde dil menusu hub'da
        # kaliyordu (TR uretilirken ceviri yoktu). Tum dil sayfalarinda
        # secici baglantilarini son dosya durumuna gore tazele.
        try:
            _menu_n = dil_menulerini_tazele(kok, diller)
            if _menu_n:
                print(f"[i18n] dil menu baglantilari tazelendi: {_menu_n} degisiklik")
        except Exception as _menu_hata:
            print(f"[i18n] dil menu tazeleme ATLANDI: {_menu_hata}")

    # 2026-11-10: sitemap EN SONDA (goc + terimler + menu'den sonra). Eski sira
    # yazimdan hemen sonra haritayi yazardı; o kosuda yeni yazilan, henuz
    # yerellesmemis sayfalar varlik kontrolune (_dil_dosyasi_var) takilip
    # haritaya bir kosu GEC girdi (ChatGPT bulgusu).
    if args.sitemap:
        print("[i18n] sitemap:", json.dumps(sitemap_guncelle(kok, diller), ensure_ascii=False))

    # --- Turkce koruma kontrolu ---
    tr_sonra = tr_hashleri(kok)
    degisen = [k for k in tr_once if tr_once[k] != tr_sonra.get(k)]
    yeni_tr = [k for k in tr_sonra if k not in tr_once]
    print(json.dumps({
        "diller": ozet["dil"],
        "devre_disi_saglayici": sorted(cevirmen.devre_disi),
        "cevrilmeyen_parca": cevirmen.atlanan_parca,
        "sure_doldu": cevirmen.sure_doldu,
        "saglayici_yok": cevirmen.hicbiri_calismadi,
        "toplam_sayfa": ozet["sayfa"],
        "kopyalanan_varlik": kopya,
        "onarilan_baglanti": ozet["onarilan_baglanti"],
        "medya_baglantisi": ozet["medya_baglantisi"],
        "sozlukten": cevirmen.sozlukten,
        "onbellekten": cevirmen.onbellekten,
        "yeni_ceviri": cevirmen.yeni,
        "kirilli_elle": cevirmen.kirilli_elle,
        "reddedilen_ceviri": cevirmen.reddedilen_ceviri,
        "turkce_degisen": degisen,
        "turkce_yeni_dosya": yeni_tr,
    }, ensure_ascii=False, indent=2))

    if degisen and not args.zorla:
        print("[i18n] DURDU: Turkce sayfalar degismis! Bu bir hatadir.", file=sys.stderr)
        return 2
    # Hicbir saglayici calismadiysa (tumu kota/zaman asimi/5xx) kosuyu BASARISIZ bitir.
    # Boylece CI kirmizi gorunur, sessiz "success" ile maskelenmez.
    if cevirmen.hicbiri_calismadi:
        print("[i18n] HATA: hicbir saglayici calismadi (cevrilemedi). Kosu basarisiz.", file=sys.stderr)
        return 1
    print("[i18n] OK — Turkce sayfalar degismedi.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
