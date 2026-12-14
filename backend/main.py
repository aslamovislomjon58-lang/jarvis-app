"""JARVIS backend: FastAPI + Gemini + edge-tts + persistent memory.

Run from E:\\jarvis-app\\backend:
    python main.py
"""

import asyncio
import csv
import datetime
import html as htmllib
import importlib.util
import io
import json
import logging
import math
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
import zlib
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

import edge_tts
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from langdetect import DetectorFactory, LangDetectException, detect
from pydantic import BaseModel, Field

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
load_dotenv(ENV_PATH, override=True)

FRONTEND_DIR = BASE_DIR.parent / "frontend"
MEMORY_PATH = BASE_DIR / "jarvis_memory.json"
AUDIO_DIR = Path(tempfile.gettempdir()) / "jarvis_audio"
AUDIO_DIR.mkdir(parents=True, exist_ok=True)
FRONTEND_DIR.mkdir(parents=True, exist_ok=True)

HOST = os.getenv("JARVIS_HOST", "0.0.0.0")
PORT = int(os.getenv("JARVIS_PORT", "8000"))

VOICES = {
    "uz": "uz-UZ-MadinaNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "en": "en-US-AriaNeural",
    "tr": "tr-TR-EmelNeural",
}
LANG_NAMES = {"uz": "Uzbek", "ru": "Russian", "en": "English", "tr": "Turkish"}
DEFAULT_LANG = "uz"
SOURCE_LABELS = {"telegram": "Telegram", "instagram": "Instagram", "youtube": "YouTube", "other": "Boshqa manba"}
BUCKET_ORDER = ("night", "morning", "afternoon", "evening")

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODELS = (
    "gemini-flash-latest",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
)

HISTORY_TO_GEMINI = 12  # last N turns sent to Gemini on each request
HISTORY_ON_DISK = 500  # max turns stored in jarvis_memory.json
KB_BUDGET = 3500  # max characters of knowledge-base text sent per request
INDEX_TEXT_LIMIT = 220  # characters kept per entry in the history search index
INDEX_PER_SOURCE = 15000  # max indexed entries per uploaded file (the newest ones are kept)
INDEX_TOTAL = 40000  # max indexed entries in jarvis_memory.json overall
HQ_EVIDENCE_HITS = 12  # snippets handed to Gemini as evidence
HQ_CARD_HITS = 8  # snippets shown under the reply as "source and context"
HQ_MIN_RECENT = 20  # "recent" window is widened until it holds at least this many dated entries

DetectorFactory.seed = 0
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("jarvis")


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #
def norm(text: str) -> str:
    """Normalize the different apostrophes used in Uzbek (o', g', qo'y ...)."""
    for ch in ("\u2018", "\u2019", "\u02bb", "\u02bc", "`"):
        text = text.replace(ch, "'")
    return text


def now_iso() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def get_lan_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]")


def tidy_reply(text: str) -> str:
    """Remove markdown, links and emoji so the reply reads (and sounds) natural."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\*+|[#`>~]+|(?<![A-Za-z0-9])_+|_+(?![A-Za-z0-9])", "", text)  # keeps GEMINI_API_KEY intact
    text = re.sub(r"^\s*[-\u2022]\s+", "", text, flags=re.M)
    text = EMOJI_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def clean_fragment(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip(" \t:,;-\u2013\u2014.")
    text = re.sub(r"^(?:that|что|ki|deb)\s+", "", text, flags=re.I)
    text = re.sub(r"\s+deb$", "", text, flags=re.I)
    return text.strip(" \t:,;-\u2013\u2014.")


# --------------------------------------------------------------------------- #
# Language detection (langdetect does not know Uzbek, so we help it)
# --------------------------------------------------------------------------- #
UZ_WORDS = {
    "salom", "assalomu", "alaykum", "qalay", "qalaysan", "nima", "nega", "qanday",
    "menga", "senga", "mening", "sening", "bugun", "ertaga", "kecha", "rahmat",
    "yaxshi", "yomon", "kerak", "bormi", "yo'q", "uchun", "ismim", "eslab", "eslatma",
    "qidir", "qidirib", "ochib", "ber", "qo'y", "ayt", "aytib", "haqida", "bilan",
    "hozir", "soat", "vaqt", "sana", "do'stim", "qayerda", "qachon", "iltimos",
    "tushuntir", "yozib", "tarjima", "emas", "lekin", "juda", "kimsan", "nimaga",
    "bo'ladi", "qilsam", "qilaman", "yoz", "och", "top", "men", "eslatmalarim", "eslatmalar",
    "qaydlar", "yoqtiraman", "ko'raman", "gapirib",
    "rejalarim", "rejalar", "reja", "eslat", "eslatib",
    "tezkor", "buyruq", "buyruqlar", "buyruqlarim", "rejim", "rejimi", "rejimini", "makrolar",
    "telefon", "qo'ng'iroq", "qil", "qilib", "kontakt", "kontaktlar", "kontaktlarim",
}
EN_WORDS = {
    "the", "is", "are", "what", "how", "you", "your", "my", "please", "open", "hello",
    "hi", "thanks", "thank", "can", "do", "does", "who", "why", "where", "when", "tell",
    "me", "and", "with", "this", "that", "remember", "search", "note", "time", "date",
}
TR_WORDS = {
    "merhaba", "nasılsın", "nasil", "nedir", "ne", "bugün", "teşekkürler", "lütfen",
    "benim", "senin", "bana", "söyle", "aç", "ara", "saat", "kaç", "evet", "hayır",
    "değil", "için", "ile", "bir", "ve", "hatırla", "dostum",
}


def detect_lang(text: str, preferred: str = "auto") -> str:
    if preferred in VOICES:
        return preferred
    t = norm(text).lower()
    if re.search("[ўқғҳ]", t):  # Uzbek Cyrillic letters
        return "uz"
    if re.search("[а-яё]", t):
        return "ru"
    words = set(re.findall(r"[a-zğüşıöç']+", t))
    if re.search("[ğşı]", t):
        return "tr"
    scores = {
        "uz": len(words & UZ_WORDS) + (2 if re.search(r"[og]'[a-z]", t) else 0),
        "en": len(words & EN_WORDS),
        "tr": len(words & TR_WORDS),
    }
    best = max(scores, key=lambda k: scores[k])
    if scores[best] > 0 and list(scores.values()).count(scores[best]) == 1:
        return best
    try:
        code = detect(t)
    except LangDetectException:
        code = ""
    if code in VOICES:
        return code
    return DEFAULT_LANG


# --------------------------------------------------------------------------- #
# Localized strings for local (non-AI) replies
# --------------------------------------------------------------------------- #
STRINGS: dict[str, dict[str, str]] = {
    "music_playing": {
        "uz": "Bo'ldi, do'stim, {t} qo'yaman.",
        "ru": "Готово, включаю: {t}.",
        "en": "Here you go, playing {t}.",
        "tr": "Tamam dostum, {t} çalıyorum.",
    },
    "music_stopped": {
        "uz": "Musiqani to'xtatdim.",
        "ru": "Музыку остановил.",
        "en": "Music stopped.",
        "tr": "Müziği durdurdum.",
    },
    "music_fail": {
        "uz": "Mos musiqa topa olmadim, YouTube qidiruvini ochaman.",
        "ru": "Подходящую музыку не нашёл, открываю поиск YouTube.",
        "en": "I couldn't find a good match, opening YouTube search.",
        "tr": "Uygun müzik bulamadım, YouTube aramasını açıyorum.",
    },
    "memory_off": {
        "uz": "Xotira o'chiq, shuning uchun buni saqlay olmayman. Xotira tugmasi orqali ruxsatni yoqing.",
        "ru": "Память выключена, поэтому я не могу это сохранить. Включите её кнопкой Xotira.",
        "en": "Memory is off, so I can't save that. Turn it on with the Xotira button.",
        "tr": "Hafıza kapalı, bunu kaydedemem. İzni Xotira düğmesinden açın.",
    },
    "time": {
        "uz": "Do'stim, hozir soat {t}.",
        "ru": "Друг, сейчас {t}.",
        "en": "It's {t} right now, my friend.",
        "tr": "Dostum, şu an saat {t}.",
    },
    "date": {
        "uz": "Bugun {d}.",
        "ru": "Сегодня {d}.",
        "en": "Today is {d}.",
        "tr": "Bugün {d}.",
    },
    "app_ok": {
        "uz": "{app} ochildi.",
        "ru": "Открыл {app}.",
        "en": "{app} is open.",
        "tr": "{app} açıldı.",
    },
    "app_fail": {
        "uz": "{app}ni ochib bo'lmadi.",
        "ru": "Не получилось открыть {app}.",
        "en": "I couldn't open {app}.",
        "tr": "{app} açılamadı.",
    },
    "opening": {
        "uz": "{site} ochilmoqda.",
        "ru": "Открываю {site}.",
        "en": "Opening {site}.",
        "tr": "{site} açılıyor.",
    },
    "yt_search": {
        "uz": "YouTube'da {q} bo'yicha qidiryapman.",
        "ru": "Ищу на YouTube: {q}.",
        "en": "Searching YouTube for {q}.",
        "tr": "YouTube'da {q} aranıyor.",
    },
    "g_search": {
        "uz": "Google'da {q} bo'yicha qidiryapman.",
        "ru": "Ищу в Google: {q}.",
        "en": "Searching Google for {q}.",
        "tr": "Google'da {q} aranıyor.",
    },
    "note_saved": {
        "uz": "Yozib qo'ydim, do'stim: {x}",
        "ru": "Записал, друг: {x}",
        "en": "Noted, my friend: {x}",
        "tr": "Not aldım dostum: {x}",
    },
    "notes_empty": {
        "uz": "Hozircha eslatmalar yo'q.",
        "ru": "Пока заметок нет.",
        "en": "You have no notes yet.",
        "tr": "Henüz notun yok.",
    },
    "notes_list": {
        "uz": "Eslatmalaring: {x}",
        "ru": "Твои заметки: {x}",
        "en": "Your notes: {x}",
        "tr": "Notların: {x}",
    },
    "fact_saved": {
        "uz": "Eslab qoldim: {x}",
        "ru": "Запомнил: {x}",
        "en": "Got it, I'll remember: {x}",
        "tr": "Aklımda tutacağım: {x}",
    },
    "name_saved": {
        "uz": "Tanishganimdan xursandman, {x}! Ismingni eslab qoldim.",
        "ru": "Приятно познакомиться, {x}! Имя запомнил.",
        "en": "Nice to meet you, {x}! I'll remember your name.",
        "tr": "Tanıştığımıza memnun oldum {x}! Adını aklımda tutacağım.",
    },
    "no_key": {
        "uz": "AI kaliti ulanmagan. Settings bo'limida o'z Gemini API kalitingizni kiriting yoki backend papkasidagi .env fayliga GEMINI_API_KEY qo'shing.",
        "ru": "Ключ ИИ не подключён. Введите свой Gemini API Key в разделе Settings или добавьте GEMINI_API_KEY в файл .env в папке backend.",
        "en": "The AI key is not connected. Enter your own Gemini API key in Settings, or add GEMINI_API_KEY to the .env file in the backend folder.",
        "tr": "Yapay zeka anahtarı bağlı değil. Settings bölümüne kendi Gemini API anahtarını gir veya backend klasöründeki .env dosyasına GEMINI_API_KEY ekle.",
    },
    "quota_default": {
        "uz": "Umumiy Gemini limiti hozircha tugadi (daqiqalik yoki kunlik). Birozdan keyin urinib ko'ring yoki Settings bo'limida o'z Gemini API kalitingizni kiriting. Uni Google AI Studio'dan bepul olish mumkin.",
        "ru": "Общий лимит Gemini пока исчерпан (минутный или дневной). Попробуйте позже или введите свой Gemini API Key в разделе Settings. Его можно бесплатно получить в Google AI Studio.",
        "en": "The shared Gemini limit has run out for now (per-minute or daily). Try again in a bit, or enter your own Gemini API key in Settings. You can get one free from Google AI Studio.",
        "tr": "Ortak Gemini limiti şimdilik doldu (dakikalık veya günlük). Biraz sonra dene ya da Settings bölümüne kendi Gemini API anahtarını gir. Google AI Studio'dan ücretsiz alabilirsin.",
    },
    "quota_own": {
        "uz": "Sizning Gemini API kalitingizning limiti tugadi (daqiqalik yoki kunlik). Birozdan keyin urinib ko'ring yoki Settings bo'limida boshqa kalit kiriting.",
        "ru": "Лимит вашего Gemini API Key исчерпан (минутный или дневной). Попробуйте позже или введите другой ключ в разделе Settings.",
        "en": "Your Gemini API key has hit its limit (per-minute or daily). Try again in a bit, or enter a different key in Settings.",
        "tr": "Gemini API anahtarının limiti doldu (dakikalık veya günlük). Biraz sonra dene ya da Settings bölümünde başka bir anahtar gir.",
    },
    "bad_key_default": {
        "uz": "Serverdagi umumiy Gemini kaliti ishlamayapti. Settings bo'limida o'z Gemini API kalitingizni kiriting.",
        "ru": "Общий ключ Gemini на сервере не работает. Введите свой Gemini API Key в разделе Settings.",
        "en": "The shared Gemini key on the server isn't working. Enter your own Gemini API key in Settings.",
        "tr": "Sunucudaki ortak Gemini anahtarı çalışmıyor. Settings bölümüne kendi Gemini API anahtarını gir.",
    },
    "bad_key_own": {
        "uz": "Siz kiritgan Gemini API kaliti noto'g'ri yoki ruxsati yo'q. Settings bo'limida uni tekshiring yoki tozalab, standart kalitga qayting.",
        "ru": "Введённый вами Gemini API Key неверен или не имеет доступа. Проверьте его в разделе Settings или очистите, чтобы вернуться к стандартному.",
        "en": "The Gemini API key you entered is invalid or lacks access. Check it in Settings, or clear it to go back to the default key.",
        "tr": "Girdiğin Gemini API anahtarı geçersiz veya erişimi yok. Settings bölümünde kontrol et ya da temizleyip varsayılan anahtara dön.",
    },
    "ai_error": {
        "uz": "Gemini bilan bog'lana olmadim ({x}). Batafsil ma'lumot backend oynasida.",
        "ru": "Не удалось связаться с Gemini ({x}). Подробности в окне backend.",
        "en": "I couldn't reach Gemini ({x}). Details are in the backend window.",
        "tr": "Gemini'ye ulaşamadım ({x}). Ayrıntılar backend penceresinde.",
    },
    "learn_head": {
        "uz": "Tarix fayllaringizdan quyidagilarni o'rgandim.",
        "ru": "Вот что я узнал из ваших файлов истории.",
        "en": "Here's what I learned from your history files.",
        "tr": "Geçmiş dosyalarından öğrendiklerim şunlar.",
    },
    "learn_src": {
        "uz": "{src}: {n} ta yozuv tahlil qilindi. Qiziqishlaringiz: {topics}.",
        "ru": "{src}: проанализировано записей: {n}. Ваши интересы: {topics}.",
        "en": "{src}: analyzed {n} entries. Your interests: {topics}.",
        "tr": "{src}: {n} kayıt incelendi. İlgi alanların: {topics}.",
    },
    "learn_ch": {
        "uz": "Ko'p uchragan kanal yoki chatlar: {x}.",
        "ru": "Чаще всего встречаются: {x}.",
        "en": "Most frequent channels or chats: {x}.",
        "tr": "En sık geçenler: {x}.",
    },
    "learn_active": {
        "uz": "Odatda {x} faolsiz.",
        "ru": "Обычно вы активны {x}.",
        "en": "You're usually most active {x}.",
        "tr": "Genellikle {x} aktifsin.",
    },
    "learn_tail": {
        "uz": "Endi javoblarimda shu ma'lumotlardan foydalanaman.",
        "ru": "Теперь я буду учитывать это в ответах.",
        "en": "I'll use this in my future answers.",
        "tr": "Bundan sonra cevaplarımda bunları kullanacağım.",
    },
    "learn_none": {
        "uz": "Hozircha tarix fayllaringiz yuklanmagan. Qaysi faylni qayerdan olishni va yuklash tugmasini pastda ko'rsatdim.",
        "ru": "Файлы истории ещё не загружены. Ниже показано, откуда взять файл, и кнопка загрузки.",
        "en": "No history files uploaded yet. Below you'll find where to get the file and an upload button.",
        "tr": "Henüz geçmiş dosyası yüklenmedi. Aşağıda dosyayı nereden alacağını ve yükleme düğmesini gösterdim.",
    },
    "learn_none_src": {
        "uz": "{src} tarixi hali yuklanmagan. Pastda uni qayerdan olish va yuklash tugmasi bor.",
        "ru": "История {src} ещё не загружена. Ниже показано, где её взять, и кнопка загрузки.",
        "en": "Your {src} history isn't uploaded yet. Below is how to get it and an upload button.",
        "tr": "{src} geçmişi henüz yüklenmedi. Aşağıda nereden alacağın ve yükleme düğmesi var.",
    },
    "learn_memory_off": {
        "uz": "Tarixni o'rganishim uchun xotira ruxsati kerak. Xotira oynasini ochdim, ruxsatni yoqing.",
        "ru": "Для изучения истории нужно разрешение памяти. Я открыл окно памяти, включите разрешение.",
        "en": "I need memory permission to learn your history. I opened the Memory window, please turn it on.",
        "tr": "Geçmişini öğrenmem için hafıza izni gerekiyor. Hafıza penceresini açtım, izni aç.",
    },
    "rem_saved": {
        "uz": "Eslatma qo'shdim: {x}.",
        "ru": "Добавил напоминание: {x}.",
        "en": "Reminder added: {x}.",
        "tr": "Hatırlatıcı ekledim: {x}.",
    },
    "rem_saved_at": {
        "uz": "Eslatma qo'shdim: {x}, {w}.",
        "ru": "Добавил напоминание: {x}, {w}.",
        "en": "Reminder added: {x}, {w}.",
        "tr": "Hatırlatıcı ekledim: {x}, {w}.",
    },
    "rem_ask": {
        "uz": "Nimani eslatay? Masalan: ertaga soat 09:00 da darsni eslat.",
        "ru": "О чём напомнить? Например: напомни завтра в 09:00 про урок.",
        "en": "What should I remind you about? For example: remind me tomorrow at 9 am to study.",
        "tr": "Neyi hatırlatayım? Örneğin: yarın saat 09:00'da dersi hatırlat.",
    },
    "rem_empty": {
        "uz": "Hozircha faol rejalar yo'q.",
        "ru": "Активных планов пока нет.",
        "en": "You have no active plans.",
        "tr": "Henüz aktif planın yok.",
    },
    "rem_empty_today": {
        "uz": "Bugun uchun rejalar yo'q.",
        "ru": "На сегодня планов нет.",
        "en": "Nothing planned for today.",
        "tr": "Bugün için planın yok.",
    },
    "rem_list": {
        "uz": "Faol rejalaring: {x}",
        "ru": "Твои активные планы: {x}",
        "en": "Your active plans: {x}",
        "tr": "Aktif planların: {x}",
    },
    "rem_list_today": {
        "uz": "Bugungi rejalaring: {x}",
        "ru": "Планы на сегодня: {x}",
        "en": "Today's plans: {x}",
        "tr": "Bugünkü planların: {x}",
    },
    "macro_run": {
        "uz": "{x} ishga tushirildi.",
        "ru": "Запустил: {x}.",
        "en": "{x} started.",
        "tr": "{x} başlatıldı.",
    },
    "macro_fail": {
        "uz": "Ba'zi amallarni bajarib bo'lmadi: {x}.",
        "ru": "Не удалось выполнить: {x}.",
        "en": "I couldn't do some steps: {x}.",
        "tr": "Bazı adımlar yapılamadı: {x}.",
    },
    "macro_list": {
        "uz": "Tezkor buyruqlaring: {x}.",
        "ru": "Твои быстрые команды: {x}.",
        "en": "Your quick actions: {x}.",
        "tr": "Hızlı komutların: {x}.",
    },
    "macro_empty": {
        "uz": "Hozircha tezkor buyruqlar yo'q. Tools bo'limida yangisini qo'shing.",
        "ru": "Быстрых команд пока нет. Добавьте новую в разделе Tools.",
        "en": "No quick actions yet. Add one in the Tools section.",
        "tr": "Henüz hızlı komut yok. Tools bölümünden ekleyin.",
    },
    "call_go": {
        "uz": "Qo'ng'iroq qilaman: {x}. Telefon ilovasi ochiladi, qo'ng'iroq tugmasini bosing.",
        "ru": "Звоню: {x}. Откроется приложение телефона, нажмите кнопку вызова.",
        "en": "Calling {x}. Your phone app will open, just press the call button.",
        "tr": "{x} kişisini arıyorum. Telefon uygulaması açılacak, arama düğmesine bas.",
    },
    "call_go_num": {
        "uz": "Qo'ng'iroq qilaman: {x}. Telefon ilovasi ochiladi, qo'ng'iroq tugmasini bosing.",
        "ru": "Звоню на номер {x}. Откроется приложение телефона, нажмите кнопку вызова.",
        "en": "Calling {x}. Your phone app will open, just press the call button.",
        "tr": "{x} numarasını arıyorum. Telefon uygulaması açılacak, arama düğmesine bas.",
    },
    "call_ask": {
        "uz": "Kimga qo'ng'iroq qilay? Kontakt nomini yoki +998 bilan boshlanadigan raqamni ayting.",
        "ru": "Кому позвонить? Назовите имя контакта или номер, начинающийся с +998.",
        "en": "Who should I call? Tell me a contact name or a phone number.",
        "tr": "Kimi arayayım? Bir kişi adı ya da telefon numarası söyle.",
    },
    "call_unknown": {
        "uz": "«{x}» nomli kontakt topilmadi. Raqamini ayting (masalan: +998901234567 ga qo'ng'iroq qil) yoki kontaktni qo'shing.",
        "ru": "Контакт «{x}» не найден. Назовите номер (например: позвони на +998901234567) или добавьте контакт.",
        "en": "I couldn't find a contact called \u201c{x}\u201d. Tell me the number (for example: call +998901234567) or add the contact.",
        "tr": "\u201c{x}\u201d adlı kişi bulunamadı. Numarayı söyle (örneğin: +998901234567 ara) ya da kişiyi ekle.",
    },
    "call_multi": {
        "uz": "Bir nechta mos kontakt topildi: {x}. Qaysi biriga qo'ng'iroq qilay? Pastdagi tugmani bosing.",
        "ru": "Нашлось несколько контактов: {x}. Кому позвонить? Нажмите нужную кнопку ниже.",
        "en": "I found several matching contacts: {x}. Which one should I call? Tap a button below.",
        "tr": "Birden çok eşleşen kişi bulundu: {x}. Hangisini arayayım? Aşağıdaki düğmeye bas.",
    },
    "call_bad_number": {
        "uz": "«{x}» to'g'ri telefon raqamiga o'xshamaydi. Raqamni +998901234567 ko'rinishida ayting.",
        "ru": "«{x}» не похоже на номер телефона. Назовите номер в виде +998901234567.",
        "en": "\u201c{x}\u201d doesn't look like a phone number. Please give it as +998901234567.",
        "tr": "\u201c{x}\u201d telefon numarasına benzemiyor. Numarayı +998901234567 biçiminde söyle.",
    },
    "contacts_list": {
        "uz": "Kontaktlaringiz: {x}.",
        "ru": "Ваши контакты: {x}.",
        "en": "Your contacts: {x}.",
        "tr": "Kişilerin: {x}.",
    },
    "contacts_empty": {
        "uz": "Hozircha kontaktlar yo'q. Kontaktlar oynasida yangisini qo'shing.",
        "ru": "Контактов пока нет. Добавьте новый в окне контактов.",
        "en": "You have no contacts yet. Add one in the Contacts window.",
        "tr": "Henüz kişi yok. Kişiler penceresinden ekle.",
    },
    "hq_found": {
        "uz": "«{q}» bo'yicha tarixingizdan {n} ta mos yozuv topdim ({src}). Eng yangisi {d}: {t}",
        "ru": "По запросу «{q}» нашёл в вашей истории совпадений: {n} ({src}). Самое свежее от {d}: {t}",
        "en": "I found {n} matching entries about \u201c{q}\u201d in your history ({src}). The latest is from {d}: {t}",
        "tr": "\u201c{q}\u201d için geçmişinde {n} eşleşen kayıt buldum ({src}). En yenisi {d}: {t}",
    },
    "hq_found_partial": {
        "uz": "«{q}» bo'yicha to'liq mos yozuv topilmadi, faqat qisman mosliklar bor: {n} ta ({src}). Eng yaqini {d}: {t}",
        "ru": "Полных совпадений по «{q}» нет, есть только частичные: {n} ({src}). Ближайшее от {d}: {t}",
        "en": "No full match for \u201c{q}\u201d, only partial matches: {n} ({src}). The closest is from {d}: {t}",
        "tr": "\u201c{q}\u201d için tam eşleşme yok, yalnızca kısmi eşleşmeler var: {n} ({src}). En yakını {d}: {t}",
    },
    "hq_none": {
        "uz": "Yuklangan tarixingizda «{q}» bo'yicha hech narsa topilmadi. Qidiruv {src} manbalaridagi {n} ta yozuvda o'tkazildi{w}. Men taxmin qilib to'qib chiqarmayman.",
        "ru": "В загруженной истории по «{q}» ничего не найдено. Поиск шёл по {n} записям ({src}){w}. Я ничего не придумываю.",
        "en": "I found nothing about \u201c{q}\u201d in your uploaded history. I searched {n} entries ({src}){w}. I won't make anything up.",
        "tr": "Yüklenen geçmişinde \u201c{q}\u201d ile ilgili hiçbir şey bulamadım. {src} kaynaklarındaki {n} kayıtta arandı{w}. Uydurmam.",
    },
    "hq_outside": {
        "uz": "Tanlangan davrda «{q}» bo'yicha hech narsa topilmadi, lekin boshqa davrlarda {n} ta yozuv bor ({r}). Davrni kengaytirib so'rang.",
        "ru": "За выбранный период по «{q}» ничего нет, но в другие периоды есть записей: {n} ({r}). Расширьте период.",
        "en": "Nothing about \u201c{q}\u201d in the chosen period, but other periods have {n} entries ({r}). Try a wider period.",
        "tr": "Seçilen dönemde \u201c{q}\u201d için bir şey yok, ama diğer dönemlerde {n} kayıt var ({r}). Dönemi genişlet.",
    },
    "hq_topics": {
        "uz": "{p} davrida {src} bo'yicha {n} ta yozuv tahlil qilindi. Ko'p uchragan mavzular: {topics}.",
        "ru": "За период {p} проанализировано записей: {n} ({src}). Чаще всего встречаются темы: {topics}.",
        "en": "For {p} I analyzed {n} entries ({src}). The most frequent topics: {topics}.",
        "tr": "{p} döneminde {src} içinde {n} kayıt incelendi. En sık geçen konular: {topics}.",
    },
    "hq_rising": {
        "uz": "So'nggi paytda ko'paygan mavzular: {x}.",
        "ru": "В последнее время чаще стали встречаться: {x}.",
        "en": "Topics that became more frequent recently: {x}.",
        "tr": "Son zamanlarda artan konular: {x}.",
    },
    "hq_summary": {
        "uz": "Tarixingizda {src}: jami {n} ta yozuv ko'rib chiqildi{r}. Asosiy mavzular: {topics}.",
        "ru": "В вашей истории {src}: всего проанализировано записей: {n}{r}. Основные темы: {topics}.",
        "en": "In your history {src}: {n} entries reviewed{r}. Main topics: {topics}.",
        "tr": "Geçmişinde {src}: toplam {n} kayıt incelendi{r}. Ana konular: {topics}.",
    },
    "hq_widened": {
        "uz": "Oxirgi paytda yozuvlar kam edi, shuning uchun davrni {p} gacha kengaytirdim.",
        "ru": "Недавних записей было мало, поэтому я расширил период: {p}.",
        "en": "There were few recent entries, so I widened the period to {p}.",
        "tr": "Son kayıtlar azdı, bu yüzden dönemi {p} olarak genişlettim.",
    },
    "hq_too_little": {
        "uz": "Tanlangan davrda mavzularni aniqlash uchun yozuvlar yetarli emas, topilgani {n} ta{w}.",
        "ru": "За выбранный период записей слишком мало для определения тем: найдено {n}{w}.",
        "en": "There aren't enough entries in the chosen period to find topics: only {n}{w}.",
        "tr": "Seçilen dönemde konuları belirlemek için yeterli kayıt yok: yalnızca {n}{w}.",
    },
    "hq_reindex": {
        "uz": "Tarix fayllaringiz qidiruv indeksisiz (eski usulda) saqlangan, shuning uchun aniq qidira olmayman. Faylni qayta yuklang, pastda ko'rsatma bor.",
        "ru": "Ваши файлы сохранены без поискового индекса (по-старому), поэтому точный поиск невозможен. Загрузите файл заново, ниже есть инструкция.",
        "en": "Your history files were saved without a search index (the old way), so I can't search them precisely. Please upload the file again, the guide is below.",
        "tr": "Geçmiş dosyaların arama dizini olmadan (eski yöntemle) kaydedilmiş, bu yüzden kesin arama yapamıyorum. Dosyayı yeniden yükle, aşağıda rehber var.",
    },
    "hq_meta": {
        "uz": "Manba: {src}. Ko'rib chiqildi: {n} ta yozuv.",
        "ru": "Источник: {src}. Просмотрено записей: {n}.",
        "en": "Source: {src}. Entries reviewed: {n}.",
        "tr": "Kaynak: {src}. İncelenen kayıt: {n}.",
    },
    "hq_period": {
        "uz": " Davr: {x}.",
        "ru": " Период: {x}.",
        "en": " Period: {x}.",
        "tr": " Dönem: {x}.",
    },
    "hq_legacy": {
        "uz": " Eslatma: ba'zi fayllar eski usulda yuklangan (xabarlar va sanalar yo'q), to'liq qidiruv uchun ularni qayta yuklang.",
        "ru": " Примечание: часть файлов загружена по-старому (без сообщений и дат), для полного поиска загрузите их заново.",
        "en": " Note: some files were uploaded the old way (no messages or dates), re-upload them for a full search.",
        "tr": " Not: bazı dosyalar eski yöntemle yüklenmiş (mesaj ve tarih yok), tam arama için yeniden yükle.",
    },
    "hq_card_title": {
        "uz": "Manba va kontekst",
        "ru": "Источник и контекст",
        "en": "Source and context",
        "tr": "Kaynak ve bağlam",
    },
    "hq_card_none": {
        "uz": "Tarixda mos yozuv topilmadi",
        "ru": "В истории совпадений не найдено",
        "en": "No matching entries in your history",
        "tr": "Geçmişte eşleşen kayıt bulunamadı",
    },
}

DAYS = {
    "uz": ["dushanba", "seshanba", "chorshanba", "payshanba", "juma", "shanba", "yakshanba"],
    "ru": ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"],
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "tr": ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"],
}
MONTHS = {
    "uz": ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust",
           "sentabr", "oktabr", "noyabr", "dekabr"],
    "ru": ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"],
    "tr": ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos",
           "Eylül", "Ekim", "Kasım", "Aralık"],
}


def T(key: str, lang: str, **kwargs: str) -> str:
    table = STRINGS[key]
    return table.get(lang, table[DEFAULT_LANG]).format(**kwargs)


def fmt_date(lang: str, day: datetime.date) -> str:
    weekday = DAYS[lang][day.weekday()]
    month = MONTHS[lang][day.month - 1]
    if lang == "en":
        return f"{weekday}, {month} {day.day}, {day.year}"
    if lang == "ru":
        return f"{weekday}, {day.day} {month} {day.year} года"
    if lang == "tr":
        return f"{day.day} {month} {day.year} {weekday}"
    return f"{day.year}-yil {day.day}-{month}, {weekday}"


# --------------------------------------------------------------------------- #
# Persistent memory (jarvis_memory.json)
# --------------------------------------------------------------------------- #
MACRO_STEP_TYPES = ("url", "music", "app", "say")
MACRO_APPS = {"notepad": "Notepad", "calc": "Calculator", "paint": "Paint", "explorer": "File Explorer", "telegram": "Telegram"}


def clean_macro_step(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("type", "")).strip().lower()
    value = str(raw.get("value", "")).strip()
    if kind not in MACRO_STEP_TYPES or not value:
        return None
    if kind == "url":
        if not re.match(r"https?://", value, re.I):
            if not re.fullmatch(r"[\w.-]+\.[a-z]{2,}(?:[/?#]\S*)?", value, re.I):
                return None
            value = "https://" + value
        if not re.fullmatch(r"https?://\S+", value, re.I):
            return None
        value = value[:500]
    elif kind == "app":
        value = value.lower()
        if value not in MACRO_APPS:
            return None
    elif kind == "music":
        value = value[:120]
    else:
        value = value[:200]
    return {"type": kind, "value": value}


def clean_macro(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = re.sub(r"\s+", " ", str(raw.get("name", ""))).strip()[:40]
    steps = [st for st in (clean_macro_step(x) for x in (raw.get("steps") or [])[:10]) if st]
    if not name or not steps:
        return None
    mid = str(raw.get("id") or "")
    return {
        "id": mid if re.fullmatch(r"[\w-]{1,16}", mid) else uuid.uuid4().hex[:8],
        "name": name,
        "steps": steps,
        "created": str(raw.get("created") or now_iso()),
    }


CONTACT_LIMIT = 300


def clean_phone(raw: object) -> str | None:
    """Normalizes a phone number to +<digits> (8-15 digits). A bare 9-digit number is taken as Uzbek (+998)."""
    text = str(raw or "").strip()
    if not text or not re.fullmatch(r"[\d\s\-().+]+", text):
        return None
    digits = re.sub(r"\D", "", text)
    if text.startswith("+"):
        phone = "+" + digits
    elif digits.startswith("00"):
        phone = "+" + digits[2:]
    elif digits.startswith("998") and len(digits) == 12:
        phone = "+" + digits
    elif len(digits) == 9 and digits[0] in "23456789":
        phone = "+998" + digits
    else:
        return None
    return phone if re.fullmatch(r"\+\d{8,15}", phone) else None


def clean_contact(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = re.sub(r"\s+", " ", str(raw.get("name", ""))).strip()[:60]
    aliases = [re.sub(r"\s+", " ", a).strip() for a in str(raw.get("alias", "")).split(",")]
    alias = ", ".join(a for a in aliases if a)[:80]
    phone = clean_phone(raw.get("phone"))
    if not name or not phone:
        return None
    cid = str(raw.get("id") or "")
    return {
        "id": cid if re.fullmatch(r"[\w-]{1,16}", cid) else uuid.uuid4().hex[:8],
        "name": name,
        "alias": alias,
        "phone": phone,
        "created": str(raw.get("created") or now_iso()),
    }


def default_macros() -> list[dict]:
    """Starter quick actions (the user can edit or delete them)."""
    now = now_iso()
    return [
        {"id": "work", "name": "Ish rejimi", "created": now, "steps": [
            {"type": "url", "value": "https://github.com/"},
            {"type": "url", "value": "https://web.telegram.org/"},
            {"type": "app", "value": "notepad"},
            {"type": "music", "value": "lofi focus music"},
            {"type": "say", "value": "Ish rejimi yoqildi. Omad, do'stim!"},
        ]},
        {"id": "study", "name": "O'qish rejimi", "created": now, "steps": [
            {"type": "url", "value": "https://www.google.com/"},
            {"type": "app", "value": "notepad"},
            {"type": "music", "value": "lofi study music"},
            {"type": "say", "value": "O'qish rejimi tayyor. Diqqat bilan o'qiymiz."},
        ]},
        {"id": "relax", "name": "Dam olish rejimi", "created": now, "steps": [
            {"type": "url", "value": "https://www.youtube.com/"},
            {"type": "music", "value": "relaxing calm music"},
            {"type": "say", "value": "Biroz dam oling, do'stim."},
        ]},
    ]


def fresh_memory() -> dict:
    return {
        "profile": {"name": None, "facts": [], "preferences": {}, "favorite_topics": []},
        "notes": [],
        "reminders": [],
        "macros": default_macros(),
        "contacts": [],
        "knowledge_base": [],
        "history_sources": [],
        "history_index": [],
        "history": [],
    }


def split_chunks(text: str, size: int = 800) -> list[str]:
    chunks: list[str] = []
    for para in re.split(r"\n{2,}", text.replace("\r\n", "\n")):
        para = para.strip()
        for start in range(0, len(para), size):
            piece = para[start:start + size].strip()
            if piece:
                chunks.append(piece)
    return chunks


@dataclass
class HEntry:
    """One searchable entry of an uploaded history file (see MemoryStore.entries)."""

    sid: str
    source: str
    when: datetime.datetime | None
    kind: str  # message | read | watch | search | other
    channel: str
    text: str
    low: str = ""  # lower-case channel + text, used for matching


class MemoryStore:
    """Thread-safe JSON store. Every change is written to disk immediately."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self._idx_cache: list[HEntry] | None = None
        self.data = self._load()

    # ---- disk -------------------------------------------------------------
    def _load(self) -> dict:
        data = fresh_memory()
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = self._normalize(loaded)
            except (json.JSONDecodeError, OSError) as err:
                backup = self.path.with_suffix(f".corrupt-{int(time.time())}.json")
                log.warning("Memory file unreadable (%s). Moving it to %s", err, backup.name)
                try:
                    self.path.replace(backup)
                except OSError:
                    pass
        self.data = data
        self.save()
        return data

    @staticmethod
    def _normalize(raw: dict) -> dict:
        data = fresh_memory()
        profile = raw.get("profile") if isinstance(raw.get("profile"), dict) else {}
        name = profile.get("name")
        data["profile"]["name"] = name if isinstance(name, str) and name.strip() else None
        for key in ("facts", "favorite_topics"):
            value = profile.get(key)
            if isinstance(value, list):
                data["profile"][key] = [str(v) for v in value if str(v).strip()]
        prefs = profile.get("preferences")
        if isinstance(prefs, dict):
            data["profile"]["preferences"] = {str(k): str(v) for k, v in prefs.items()}
        for item in raw.get("notes") or []:
            if isinstance(item, dict) and str(item.get("text", "")).strip():
                data["notes"].append({"text": str(item["text"]), "created": str(item.get("created", now_iso()))})
            elif isinstance(item, str) and item.strip():
                data["notes"].append({"text": item, "created": now_iso()})
        for item in raw.get("reminders") or []:
            if not isinstance(item, dict) or not str(item.get("text", "")).strip():
                continue
            due = item.get("due")
            try:
                due = datetime.datetime.fromisoformat(str(due)).isoformat(timespec="minutes") if due else None
            except ValueError:
                due = None
            data["reminders"].append({
                "id": str(item.get("id") or uuid.uuid4().hex[:8]),
                "text": str(item["text"]).strip(),
                "due": due,
                "has_time": bool(item.get("has_time", True)) and due is not None,
                "done": bool(item.get("done", False)),
                "created": str(item.get("created", now_iso())),
                "done_at": item["done_at"] if isinstance(item.get("done_at"), str) else None,
            })
        if isinstance(raw.get("macros"), list):  # key present = respect the user's edits, even an empty list
            data["macros"] = [m for m in (clean_macro(x) for x in raw["macros"]) if m][:30]
        for item in raw.get("contacts") or []:
            contact = clean_contact(item)
            if contact and len(data["contacts"]) < CONTACT_LIMIT:
                data["contacts"].append(contact)
        for item in raw.get("knowledge_base") or []:
            if isinstance(item, dict) and str(item.get("text", "")).strip():
                doc = {
                    "title": str(item.get("title") or "Untitled"),
                    "text": str(item["text"]),
                    "added": str(item.get("added", now_iso())),
                }
                if isinstance(item.get("src"), str) and item["src"]:
                    doc["src"] = item["src"]
                data["knowledge_base"].append(doc)
        for item in raw.get("history_sources") or []:
            if isinstance(item, dict) and item.get("id") and item.get("source") in SOURCE_LABELS:
                data["history_sources"].append({
                    "id": str(item["id"]),
                    "source": str(item["source"]),
                    "label": str(item.get("label") or SOURCE_LABELS[item["source"]]),
                    "filename": str(item.get("filename", "")),
                    "added": str(item.get("added", now_iso())),
                    "items": int(item.get("items") or 0),
                    "topics": [str(v) for v in item.get("topics") or []],
                    "channels": [str(v) for v in item.get("channels") or []],
                    "searches": [str(v) for v in item.get("searches") or []],
                    "active": item.get("active") if item.get("active") in BUCKET_ORDER else None,
                    "range": item.get("range") if isinstance(item.get("range"), str) else None,
                    "indexed": int(item.get("indexed") or 0),
                })
        known = {s["id"] for s in data["history_sources"]}
        for line in raw.get("history_index") or []:
            if isinstance(line, str) and line.count("\t") >= 4 and line.split("\t", 1)[0] in known:
                data["history_index"].append(line)
        for item in raw.get("history") or []:
            if isinstance(item, dict) and (item.get("user") or item.get("jarvis")):
                data["history"].append({
                    "user": str(item.get("user", "")),
                    "jarvis": str(item.get("jarvis", "")),
                    "lang": str(item.get("lang", DEFAULT_LANG)),
                    "time": str(item.get("time", "")),
                })
        return data

    def save(self) -> None:
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    # ---- profile ----------------------------------------------------------
    def add_fact(self, text: str) -> bool:
        text = text.strip()
        with self.lock:
            facts = self.data["profile"]["facts"]
            if not text or text.lower() in (f.lower() for f in facts):
                return False
            facts.append(text)
            del facts[:-200]
            self.save()
            return True

    def delete_fact(self, index: int) -> None:
        with self.lock:
            del self.data["profile"]["facts"][index]
            self.save()

    def set_name(self, name: str) -> None:
        with self.lock:
            self.data["profile"]["name"] = name.strip() or None
            self.save()

    def add_topic(self, topic: str) -> bool:
        topic = topic.strip()
        with self.lock:
            topics = self.data["profile"]["favorite_topics"]
            if not topic or topic.lower() in (t.lower() for t in topics):
                return False
            topics.append(topic)
            del topics[:-50]
            self.save()
            return True

    def update_profile(self, name: str | None, topics: list[str] | None, prefs: dict[str, str] | None) -> None:
        with self.lock:
            profile = self.data["profile"]
            if name is not None:
                profile["name"] = name.strip() or None
            if topics is not None:
                profile["favorite_topics"] = [t.strip() for t in topics if t.strip()][:50]
            if prefs is not None:
                profile["preferences"].update({k.strip(): v.strip() for k, v in prefs.items() if k.strip()})
            self.save()

    # ---- notes ------------------------------------------------------------
    def add_note(self, text: str) -> None:
        with self.lock:
            self.data["notes"].append({"text": text.strip(), "created": now_iso()})
            self.save()

    def delete_note(self, index: int) -> None:
        with self.lock:
            del self.data["notes"][index]
            self.save()

    def recent_notes(self, count: int) -> list[str]:
        with self.lock:
            return [n["text"] for n in self.data["notes"][-count:]]

    # ---- reminders / daily plans -----------------------------------------
    @staticmethod
    def _rem_key(r: dict) -> tuple:
        return (r["done"], r["due"] is None, r["due"] or "", r["created"])

    def add_reminder(self, text: str, due: str | None = None, has_time: bool = True) -> dict:
        with self.lock:
            item = {
                "id": uuid.uuid4().hex[:8],
                "text": text.strip(),
                "due": due,
                "has_time": bool(has_time) and due is not None,
                "done": False,
                "created": now_iso(),
                "done_at": None,
            }
            self.data["reminders"].append(item)
            del self.data["reminders"][:-500]
            self.save()
            return dict(item)

    def list_reminders(self, active_only: bool = False) -> list[dict]:
        with self.lock:
            items = [dict(r) for r in self.data["reminders"] if not (active_only and r["done"])]
        return sorted(items, key=self._rem_key)

    def set_reminder_done(self, rid: str, done: bool = True) -> None:
        with self.lock:
            item = next((r for r in self.data["reminders"] if r["id"] == rid), None)
            if item is None:
                raise IndexError(rid)
            item["done"] = bool(done)
            item["done_at"] = now_iso() if done else None
            self.save()

    def delete_reminder(self, rid: str) -> None:
        with self.lock:
            before = len(self.data["reminders"])
            self.data["reminders"] = [r for r in self.data["reminders"] if r["id"] != rid]
            if len(self.data["reminders"]) == before:
                raise IndexError(rid)
            self.save()

    def clear_done_reminders(self) -> int:
        with self.lock:
            before = len(self.data["reminders"])
            self.data["reminders"] = [r for r in self.data["reminders"] if not r["done"]]
            self.save()
            return before - len(self.data["reminders"])

    # ---- quick actions (macros) ---------------------------------------------
    def list_macros(self) -> list[dict]:
        with self.lock:
            return json.loads(json.dumps(self.data["macros"]))

    def add_macro(self, name: str, steps: list[dict]) -> dict | None:
        macro = clean_macro({"name": name, "steps": steps})
        if macro is None:
            return None
        with self.lock:
            same = next((m for m in self.data["macros"] if m["name"].casefold() == macro["name"].casefold()), None)
            if same is not None:  # same name: replace its steps
                same["steps"] = macro["steps"]
                macro = dict(same)
            else:
                if len(self.data["macros"]) >= 30:
                    return None
                self.data["macros"].append(macro)
            self.save()
            return macro

    def delete_macro(self, mid: str) -> None:
        with self.lock:
            before = len(self.data["macros"])
            self.data["macros"] = [m for m in self.data["macros"] if m["id"] != mid]
            if len(self.data["macros"]) == before:
                raise IndexError(mid)
            self.save()

    # ---- contacts (phone calls by name or nickname) -----------------------------------
    def list_contacts(self) -> list[dict]:
        with self.lock:
            return json.loads(json.dumps(self.data["contacts"]))

    def add_contact(self, name: str, alias: str, phone: str) -> dict | None:
        contact = clean_contact({"name": name, "alias": alias, "phone": phone})
        if contact is None:
            return None
        with self.lock:
            same = next((c for c in self.data["contacts"] if c["phone"] == contact["phone"]), None)
            if same is not None:  # same number: update the name and nickname
                same["name"], same["alias"] = contact["name"], contact["alias"]
                contact = dict(same)
            else:
                if len(self.data["contacts"]) >= CONTACT_LIMIT:
                    return None
                self.data["contacts"].append(contact)
            self.save()
            return contact

    def delete_contact(self, cid: str) -> None:
        with self.lock:
            before = len(self.data["contacts"])
            self.data["contacts"] = [c for c in self.data["contacts"] if c["id"] != cid]
            if len(self.data["contacts"]) == before:
                raise IndexError(cid)
            self.save()

    # ---- knowledge base ---------------------------------------------------
    def add_knowledge(self, title: str, text: str, src: str | None = None) -> None:
        with self.lock:
            doc = {"title": title.strip() or "Untitled", "text": text.strip(), "added": now_iso()}
            if src:
                doc["src"] = src
            self.data["knowledge_base"].append(doc)
            self.save()

    def delete_knowledge(self, index: int) -> None:
        with self.lock:
            del self.data["knowledge_base"][index]
            self.save()

    # ---- history sources (Telegram / Instagram / YouTube files) ------------
    def _drop_source(self, sid: str) -> None:
        self.data["history_sources"] = [s for s in self.data["history_sources"] if s["id"] != sid]
        self.data["knowledge_base"] = [d for d in self.data["knowledge_base"] if d.get("src") != sid]
        prefix = sid + "\t"
        self.data["history_index"] = [ln for ln in self.data["history_index"] if not ln.startswith(prefix)]
        self._idx_cache = None

    def add_source(self, record: dict) -> None:
        with self.lock:
            for old in [s for s in self.data["history_sources"]
                        if s["source"] == record["source"] and s["filename"] == record["filename"]]:
                self._drop_source(old["id"])
            self.data["history_sources"].append(record)
            del self.data["history_sources"][:-100]
            self.save()

    def delete_source(self, sid: str) -> None:
        with self.lock:
            found = next((s for s in self.data["history_sources"] if s["id"] == sid), None)
            if found is None:
                raise IndexError(sid)
            self._drop_source(sid)
            if not any(s["source"] == found["source"] for s in self.data["history_sources"]):
                prefix = fact_prefix(found["source"])
                facts = self.data["profile"]["facts"]
                facts[:] = [f for f in facts if not f.startswith(prefix)]
            self.save()

    def sources(self, source: str | None = None) -> list[dict]:
        with self.lock:
            return [dict(s) for s in self.data["history_sources"] if source in (None, s["source"])]

    # ---- search index over the uploaded history ------------------------------------------
    def add_index(self, sid: str, lines: list[str]) -> int:
        """Stores index lines (oldest first) for one uploaded file. Returns how many were kept."""
        with self.lock:
            room = max(0, INDEX_TOTAL - len(self.data["history_index"]))
            kept = lines[-room:] if room else []
            self.data["history_index"].extend(kept)
            for s in self.data["history_sources"]:
                if s["id"] == sid:
                    s["indexed"] = len(kept)
            self._idx_cache = None
            self.save()
            return len(kept)

    def _build_entries(self) -> list[HEntry]:
        src_of = {s["id"]: s["source"] for s in self.data["history_sources"]}
        out: list[HEntry] = []
        for line in self.data["history_index"]:
            parts = line.split("\t", 4)
            if len(parts) < 5 or parts[0] not in src_of:
                continue
            sid, stamp, kind, channel, text = parts
            when = None
            if stamp:
                try:
                    when = datetime.datetime.fromisoformat(stamp)
                except ValueError:
                    when = None
            out.append(HEntry(sid, src_of[sid], when, kind, channel, text, f"{channel} {text}".lower()))
        # Files uploaded before the index existed: fall back to the saved sample titles (no dates, no messages).
        for s in self.data["history_sources"]:
            if s.get("indexed") or not s.get("items"):
                continue
            for doc in self.data["knowledge_base"]:
                if doc.get("src") != s["id"]:
                    continue
                for piece in doc["text"].split(" | "):
                    piece = piece.strip()
                    if len(piece) >= 3:
                        out.append(HEntry(s["id"], s["source"], None, "other", "", piece, piece.lower()))
        return out

    def entries(self, source: str | None = None) -> list[HEntry]:
        with self.lock:
            if self._idx_cache is None:
                self._idx_cache = self._build_entries()
            cache = self._idx_cache
        return [e for e in cache if source in (None, e.source)]

    def legacy_sources(self, source: str | None = None) -> list[dict]:
        with self.lock:
            return [dict(s) for s in self.data["history_sources"]
                    if source in (None, s["source"]) and not s.get("indexed") and s.get("items")]

    def relevant_knowledge(self, query: str) -> str:
        with self.lock:
            chunks = [(doc["title"], c) for doc in self.data["knowledge_base"] for c in split_chunks(doc["text"])]
        if not chunks:
            return ""
        if sum(len(c) for _, c in chunks) <= KB_BUDGET:
            selected = chunks
        else:
            q_tokens = set(re.findall(r"\w{3,}", query.lower()))
            scored = sorted(
                ((len(q_tokens & set(re.findall(r"\w{3,}", c.lower()))), t, c) for t, c in chunks),
                key=lambda item: -item[0],
            )
            selected, used = [], 0
            for score, title, chunk in scored:
                if score == 0 or used + len(chunk) > KB_BUDGET:
                    continue
                selected.append((title, chunk))
                used += len(chunk)
        return "\n".join(f"[{title}] {chunk}" for title, chunk in selected)

    # ---- history ----------------------------------------------------------
    def add_history(self, user: str, jarvis: str, lang: str) -> None:
        with self.lock:
            self.data["history"].append({"user": user, "jarvis": jarvis, "lang": lang, "time": now_iso()})
            del self.data["history"][:-HISTORY_ON_DISK]
            self.save()

    def recent_turns(self, count: int) -> list[dict]:
        with self.lock:
            return list(self.data["history"][-count:])

    def clear_history(self) -> None:
        with self.lock:
            self.data["history"] = []
            self.save()

    def reset(self) -> None:
        with self.lock:
            self.data = fresh_memory()
            self._idx_cache = None
            self.save()

    # ---- views ------------------------------------------------------------
    def snapshot(self, history_limit: int = 40) -> dict:
        with self.lock:
            return {
                "profile": json.loads(json.dumps(self.data["profile"])),
                "notes": list(self.data["notes"]),
                "macros": json.loads(json.dumps(self.data["macros"])),
                "reminders": [dict(r) for r in self.data["reminders"]],
                "knowledge_base": [
                    {
                        "title": d["title"],
                        "added": d["added"],
                        "chars": len(d["text"]),
                        "preview": d["text"][:160],
                    }
                    for d in self.data["knowledge_base"]
                ],
                "sources": [dict(s) for s in self.data["history_sources"]],
                "history": list(self.data["history"][-history_limit:]),
            }

    def profile_block(self) -> str:
        with self.lock:
            p = self.data["profile"]
            lines: list[str] = []
            if p["name"]:
                lines.append(f"The user's name is {p['name']}.")
            if p["facts"]:
                lines.append("Facts about the user: " + " | ".join(p["facts"][-40:]))
            if p["favorite_topics"]:
                lines.append("Favorite topics: " + ", ".join(p["favorite_topics"][-20:]))
            if p["preferences"]:
                lines.append("Preferences: " + "; ".join(f"{k}: {v}" for k, v in p["preferences"].items()))
            return "\n".join(lines)


MEMORY = MemoryStore(MEMORY_PATH)


# --------------------------------------------------------------------------- #
# Automatic learning from what the user says
# --------------------------------------------------------------------------- #
RE_REMEMBER = re.compile(
    r"\beslab\s+(?:qol\w*|qo'y\w*)|\besingda\s+tut\w*|\byodingda\s+tut\w*"
    r"|\bзапомни\w*|\bremember\b(?:\s+that)?"
    r"|\bhatırla\w*|\baklında\s+tut\w*",
    re.I,
)

_NAME = r"([\w'\-]+(?:\s+[\w'\-]+)?)"
RE_NAMES = [
    re.compile(r"\b(?:mening\s+ismim|mening\s+otim|ismim)\s+" + _NAME, re.I),
    re.compile(r"\bменя\s+зовут\s+" + _NAME, re.I),
    re.compile(r"\b(?:my\s+name\s+is|call\s+me)\s+" + _NAME, re.I),
    re.compile(r"\b(?:benim\s+adım|adım)\s+" + _NAME, re.I),
]
NAME_STOP = {
    "va", "and", "и", "ve", "men", "i", "but", "lekin", "edi", "deb", "bilan", "nima", "nimaligini",
    "ne", "what", "что", "как", "kim", "qanday", "bu", "is",
}

RE_LIKES = [
    re.compile(r"\bmen\s+(.+?)\s*(?:ni|ga)?\s+(?:yoqtiraman|yaxshi\s+ko'raman)\b", re.I),
    re.compile(r"\bя\s+люблю\s+(.+)", re.I),
    re.compile(r"\bмне\s+нравится\s+(.+)", re.I),
    re.compile(r"\bi\s+(?:really\s+)?(?:like|love|enjoy)\s+(.+)", re.I),
    re.compile(r"\b(.+?)\s+(?:seviyorum|hoşuma\s+gidiyor)\b", re.I),
]


def learn_profile(clean: str) -> str | None:
    """Silently store the user's name and favorite topics. Returns the name if one was found."""
    found_name: str | None = None
    for pattern in RE_NAMES:
        match = pattern.search(clean)
        if not match:
            continue
        words: list[str] = []
        for word in match.group(1).split():
            if word.lower() in NAME_STOP:
                break
            words.append(word)
        if words:
            found_name = " ".join(w[:1].upper() + w[1:] for w in words)
            MEMORY.set_name(found_name)
            break
    for pattern in RE_LIKES:
        match = pattern.search(clean)
        if match:
            topic = clean_fragment(match.group(1))
            if topic and len(topic.split()) <= 4 and "?" not in topic:
                MEMORY.add_topic(topic)
            break
    return found_name


# --------------------------------------------------------------------------- #
# Gemini
# --------------------------------------------------------------------------- #
@dataclass
class AIResult:
    text: str | None = None
    error: str = ""
    code: str = ""  # "", "no_key", "quota", "bad_key", "network", "other"
    own_key: bool = False  # True when the failing request used the user's personal key


def clean_api_key(raw: str | None) -> str:
    """Returns the key if it looks like a Google API key, otherwise an empty string."""
    key = (raw or "").strip()
    return key if re.fullmatch(r"[A-Za-z0-9_.-]{15,120}", key) else ""


def check_gemini_key(raw: str) -> str:
    """valid | quota (valid key, limit reached) | invalid | network | error"""
    key = clean_api_key(raw)
    if not key:
        return "invalid"
    req = urllib.request.Request(f"{GEMINI_BASE}/models?pageSize=1", headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=15):
            return "valid"
    except urllib.error.HTTPError as err:
        if err.code == 429:
            return "quota"
        if err.code in (400, 401, 403):
            return "invalid"
        return "error"
    except (urllib.error.URLError, TimeoutError, OSError):
        return "network"


def _short_http_error(err: urllib.error.HTTPError) -> str:
    raw = err.read().decode("utf-8", errors="ignore")
    try:
        message = json.loads(raw).get("error", {}).get("message", raw)
    except json.JSONDecodeError:
        message = raw
    return str(message)[:240]


def _extract_text(body: dict) -> str:
    candidates = body.get("candidates") or []
    if not candidates:
        return ""
    parts = (candidates[0].get("content") or {}).get("parts") or []
    return " ".join(p.get("text", "") for p in parts if p.get("text")).strip()


def gemini_post(api_key: str, model: str, payload: dict) -> tuple[str | None, int, str]:
    """Returns (text, status, detail). status 0 means a network problem."""
    req = urllib.request.Request(
        f"{GEMINI_BASE}/models/{model}:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return None, err.code, _short_http_error(err)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        return None, 0, f"network error: {err}"
    except json.JSONDecodeError:
        return None, 502, "invalid JSON from Gemini"
    text = _extract_text(body)
    if text:
        return text, 200, ""
    reason = (body.get("promptFeedback") or {}).get("blockReason") or "empty response"
    return None, 200, str(reason)


def list_gemini_models(api_key: str) -> list[str]:
    req = urllib.request.Request(f"{GEMINI_BASE}/models?pageSize=100", headers={"x-goog-api-key": api_key})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as err:
        log.warning("ListModels failed: %s", err)
        return []
    return [
        m.get("name", "").replace("models/", "")
        for m in body.get("models") or []
        if "generateContent" in (m.get("supportedGenerationMethods") or [])
    ]


def build_system_prompt(prompt: str, lang: str, use_memory: bool = True, evidence: str = "") -> str:
    target = LANG_NAMES.get(lang, "Uzbek")
    stamp = datetime.datetime.now().strftime("%A, %Y-%m-%d %H:%M")
    parts = [
        "You are JARVIS: not a cold robot, but the user's loyal, warm, witty and honest best friend "
        "and a smart personal assistant. Speak like a close friend who genuinely cares, supports, "
        "tells the truth kindly and gets things done fast.",
        f"Always answer in {target}. Your reply will be read aloud, so use short, natural, spoken-style "
        "sentences (usually 1 to 4). No markdown, no bullet lists, no emoji, no URLs, no robotic filler.",
        "Be honest: if you do not know something, say so. Never claim you opened an app or saved "
        "something unless the user's command was handled by the app itself. Never invent memories.",
        f"Current local date and time: {stamp}.",
    ]
    if evidence:  # history search mode: only the retrieved evidence may be used
        parts.append(HISTORY_RULES)
        parts.append("EVIDENCE FROM THE USER'S STORED HISTORY:\n" + evidence)
        return "\n\n".join(parts)
    if not use_memory:
        return "\n\n".join(parts)
    profile = MEMORY.profile_block()
    if profile:
        parts.append("What you know about the user (use it naturally, do not recite it):\n" + profile)
    notes = MEMORY.recent_notes(10)
    if notes:
        parts.append("The user's recent notes: " + " | ".join(notes))
    knowledge = MEMORY.relevant_knowledge(prompt)
    if knowledge:
        parts.append("Material the user added for you to reference when relevant:\n" + knowledge)
    return "\n\n".join(parts)


def ask_gemini(
    prompt: str, lang: str, use_memory: bool = True, session: list[dict] | None = None, user_key: str = "",
    evidence: str = "",
) -> AIResult:
    load_dotenv(ENV_PATH, override=True)  # lets you edit .env without restarting
    own = bool((user_key or "").strip())
    # The user's personal key (sent with the request, never stored here) wins over the server's default key.
    api_key = clean_api_key(user_key) if own else os.getenv("GEMINI_API_KEY", "").strip()
    if own and not api_key:
        return AIResult(error="400: malformed API key", code="bad_key", own_key=True)
    if not api_key:
        return AIResult(error="no_key", code="no_key")

    contents: list[dict] = []
    # Memory off: only the short in-page session (kept in RAM, never saved) is used.
    turns = MEMORY.recent_turns(HISTORY_TO_GEMINI) if use_memory else (session or [])[-6:]
    if evidence:
        turns = turns[-2:]  # keep a little context, but let the evidence lead
    for turn in turns:
        if turn.get("user") and turn.get("jarvis"):
            contents.append({"role": "user", "parts": [{"text": turn["user"]}]})
            contents.append({"role": "model", "parts": [{"text": turn["jarvis"]}]})
    contents.append({"role": "user", "parts": [{"text": prompt}]})
    payload = {
        "systemInstruction": {"parts": [{"text": build_system_prompt(prompt, lang, use_memory, evidence)}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.3 if evidence else 0.8},
    }

    errors: list[str] = []
    last_status = 0
    quota_hit = False
    tried: set[str] = set()

    def attempt(model: str) -> AIResult | None:
        nonlocal last_status, quota_hit
        tried.add(model)
        text, status, detail = gemini_post(api_key, model, payload)
        if text:
            return AIResult(text=text)
        last_status = status
        quota_hit = quota_hit or status == 429
        errors.append(f"{model} -> {status}: {detail}")
        log.warning("Gemini %s failed: %s %s", model, status, detail)
        if status in (400, 401, 403):  # bad key / bad request: other models will fail too
            low = detail.lower()
            key_problem = status in (401, 403) or "api key" in low or "api_key" in low
            return AIResult(
                error=f"{status}: API key or request problem",
                code="bad_key" if key_problem else "other",
                own_key=own,
            )
        return None

    for model in GEMINI_MODELS:
        result = attempt(model)
        if result:
            return result

    available = list_gemini_models(api_key)  # diagnostics + dynamic fallback
    if available:
        log.warning("Models available for this key: %s", ", ".join(available))
        for model in [m for m in available if "flash" in m and m not in tried][:2]:
            result = attempt(model)
            if result:
                return result

    log.error("All Gemini models failed:\n  %s", "\n  ".join(errors))
    if quota_hit:
        return AIResult(error="429: quota exceeded", code="quota", own_key=own)
    hints = {404: "model not found", 0: "no internet connection"}
    return AIResult(
        error=f"{last_status}: {hints.get(last_status, 'unexpected error')}",
        code="network" if last_status == 0 else "other",
        own_key=own,
    )


# --------------------------------------------------------------------------- #
# Desktop actions (Windows)
# --------------------------------------------------------------------------- #
def open_desktop_app(app_key: str) -> bool:
    if sys.platform != "win32":
        return False
    targets: dict[str, list[str]] = {
        "notepad": ["notepad.exe"],
        "calc": ["calc.exe"],
        "paint": ["mspaint.exe"],
        "explorer": ["explorer.exe"],
        "telegram": [
            str(Path(os.environ.get("APPDATA", "")) / "Telegram Desktop" / "Telegram.exe"),
            "C:/Program Files/Telegram Desktop/Telegram.exe",
            "C:/Program Files (x86)/Telegram Desktop/Telegram.exe",
        ],
    }
    for exe in targets.get(app_key, []):
        if ("/" in exe or "\\" in exe) and not Path(exe).exists():
            continue
        try:
            subprocess.Popen([exe])
            return True
        except OSError:
            continue
    if app_key == "telegram":
        try:
            os.startfile("tg://")  # type: ignore[attr-defined]
            return True
        except OSError:
            return False
    return False


# --------------------------------------------------------------------------- #
# History files: Telegram / Instagram / YouTube / other exports
# --------------------------------------------------------------------------- #
HIST_EXTS = (".json", ".html", ".htm", ".txt", ".csv")
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_MEMBER_BYTES = 150 * 1024 * 1024
MAX_UNZIPPED_BYTES = 400 * 1024 * 1024
MAX_ITEMS = 300_000
# Zip members whose path contains one of these words are skipped (private / useless for learning interests).
EXCLUDE_PATH = (
    "followers", "login", "password", "security", "devices", "contacts", "blocked", "inbox",
    "signup", "account_history", "payments", "personal_information", "profile_changes",
    "logouts", "phone", "email", "policy",
)
BUCKET_NAMES = {
    "uz": {"night": "tunda", "morning": "ertalab", "afternoon": "kunduzi", "evening": "kechqurun"},
    "ru": {"night": "ночью", "morning": "утром", "afternoon": "днём", "evening": "вечером"},
    "en": {"night": "at night", "morning": "in the morning", "afternoon": "during the day", "evening": "in the evening"},
    "tr": {"night": "geceleri", "morning": "sabahları", "afternoon": "öğleden sonra", "evening": "akşamları"},
}

HIST_STOP = set("""
the and for are but not you your with this that have from they will would there their what about which when
just like been were than then them into over some more most also very only even much many such here
video videos watched searched official music lyrics audio shorts youtube https http www com html
haha hahaha okay thanks hello
va bilan uchun lekin ham bir shu men sen biz siz ular nima qanday juda yana hali endi bor yoq kerak
bo'lsa bo'ldi bo'ladi qilib qilish qilgan bo'yicha haqida kabi emas edi deb degan keyin oldin hozir bugun
ertaga kecha salom rahmat yaxshi mayli hammasi narsa aytdi dedi qani mana bunday shunday qaysi qachon
qayerda nega nimaga menga senga mening sening bizning sizning bo'lib bo'lgan bo'lishi yoki ammo balki
faqat hatto chunki agar ya'ni ekan ekanman bilan keldi ketdi
что это как так для его она они меня тебя есть быть было будет если когда чтобы только тоже очень можно
нужно привет спасибо хорошо ладно просто все всё ещё уже мне тебе наш ваш этот который потому
için ile ama değil gibi daha çok bunu şunu olarak ben sen onlar merhaba teşekkürler tamam evet hayır
nasıl neden şimdi
""".split())

RE_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
RE_PREFIX = re.compile(
    r"^(?:you\s+watched|you\s+searched\s+for|watched|searched\s+for|viewed|visited|просмотрено|вы\s+посмотрели"
    r"|вы\s+искали|izlendi|arandı)\s*:?\s+",
    re.I,
)
RE_FILEISH = re.compile(r"\.(?:jpe?g|png|gif|webp|mp4|mov|mp3|ogg|opus|pdf|docx?|zip|tgs|webm)\b", re.I)
RE_LONGTOKEN = re.compile(r"^[A-Za-z0-9+/=_\-]{24,}$")
RE_MOJI = re.compile("[ÂÃÐÑâ][\u0080-¿]")
RE_ZEROWIDTH = re.compile("[​-‏‪-‮﻿]")
RE_CHAT_PREFIX = re.compile(
    r"^\[?\d{1,4}[./-]\d{1,2}[./-]\d{1,4},?\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\]?\s*[-–]?\s*", re.I
)
RE_TEXT_DATE = re.compile(
    r"^([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4}),?\s+(\d{1,2}):(\d{2})(?::\d{2})?\s*([AP]M)?", re.I
)
MONTHS_ABBR = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}
LINE_NOISE = {
    "products:", "youtube", "youtube music", "details:", "why is this here?", "google ads", "from google ads",
    "this activity was saved to your google account because the following settings were on:",
    "youtube watch history.", "youtube search history.", "youtube watch history", "youtube search history",
}
TEXT_KEYS = {"title", "text", "name", "value", "search", "query", "description", "caption", "content", "message"}
TIME_KEYS = ("timestamp", "creation_timestamp", "taken_at", "time", "date", "created_at", "date_unixtime")
SKIP_LABELS = {"url", "time", "date", "timestamp", "uri", "link", "href", "id", "media", "type"}


@dataclass
class HItem:
    text: str
    kind: str = "other"  # watch | search | message | read | other
    channel: str = ""
    when: datetime.datetime | None = None


def fix_mojibake(text: str) -> str:
    """Instagram JSON exports store UTF-8 bytes as latin-1 escapes; repair that."""
    if RE_MOJI.search(text):
        try:
            return text.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return text
    return text


def clean_text(raw: object, limit: int = 300) -> str:
    """Strip technical junk (urls, ids, file names, zero-width chars, html entities) from one entry."""
    if not isinstance(raw, str):
        return ""
    text = htmllib.unescape(fix_mojibake(raw))
    text = norm(text)
    text = RE_ZEROWIDTH.sub("", text)
    text = RE_URL.sub(" ", text)
    text = RE_PREFIX.sub("", text.strip())
    text = re.sub(r"\s+", " ", text).strip(" \t-–—|:,;")
    if not re.search(r"[^\W\d_]{2}", text):
        return ""
    if RE_LONGTOKEN.match(text) or (RE_FILEISH.search(text) and len(text.split()) <= 2):
        return ""
    if text.lower().startswith("a video that has been removed"):
        return ""
    return text[:limit]


def parse_when(value: object) -> datetime.datetime | None:
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{9,13}", value.strip())):
            number = float(value)
            if number > 1e11:
                number /= 1000.0
            when = datetime.datetime.fromtimestamp(number)
        elif isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}", value.strip()):
            when = datetime.datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if when.tzinfo is not None:
                when = when.astimezone().replace(tzinfo=None)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    return when if 2005 <= when.year <= 2100 else None


def parse_text_date(line: str) -> datetime.datetime | None:
    match = RE_TEXT_DATE.match(line)
    if not match:
        return None
    month = MONTHS_ABBR.get(match.group(1).lower())
    if not month:
        return None
    hour = int(match.group(4))
    meridiem = (match.group(6) or "").upper()
    if meridiem == "PM" and hour < 12:
        hour += 12
    if meridiem == "AM" and hour == 12:
        hour = 0
    try:
        return datetime.datetime(int(match.group(3)), month, int(match.group(2)), hour % 24, int(match.group(5)))
    except ValueError:
        return None


def decode_bytes(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace")


class _TextExtractor(HTMLParser):
    BLOCK = {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(raw: str) -> str:
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return "".join(parser.parts)


# ---- per-format parsers ------------------------------------------------------
def telegram_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(p if isinstance(p, str) else str(p.get("text", "")) for p in value if isinstance(p, (str, dict)))
    return ""


def parse_telegram_json(data: dict) -> list[HItem]:
    """Own messages from chats/groups + everything posted in channels the user reads.

    Names of private (person-to-person) chats are never stored."""
    if isinstance(data.get("chats"), dict):
        chats = data["chats"].get("list") or []
    elif isinstance(data.get("messages"), list):
        chats = [data]
    else:
        chats = []
    info = data.get("personal_information") if isinstance(data.get("personal_information"), dict) else {}
    own_name = " ".join(str(x) for x in (info.get("first_name"), info.get("last_name")) if x).strip()
    own_id = f"user{info['user_id']}" if info.get("user_id") else None
    if not own_name and not own_id and len(chats) > 1:
        counter: Counter = Counter()
        for chat in chats:
            if not isinstance(chat, dict) or "channel" in str(chat.get("type", "")):
                continue
            for m in chat.get("messages") or []:
                if isinstance(m, dict) and m.get("from_id"):
                    counter[m["from_id"]] += 1
        if counter:
            own_id = counter.most_common(1)[0][0]
    items: list[HItem] = []
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        ctype = str(chat.get("type", ""))
        is_channel = "channel" in ctype
        label = "" if ctype in ("personal_chat", "saved_messages", "") else clean_text(chat.get("name") or "", 80)
        for m in chat.get("messages") or []:
            if not isinstance(m, dict) or m.get("type", "message") != "message":
                continue
            text = clean_text(telegram_text(m.get("text")))
            if not text:
                continue
            is_own = bool((own_name and m.get("from") == own_name) or (own_id and m.get("from_id") == own_id))
            if is_channel:
                kind = "read"
            elif is_own or (not own_name and not own_id):
                kind = "message"
            else:
                continue
            items.append(HItem(text, kind, label, parse_when(m.get("date"))))
            if len(items) >= MAX_ITEMS:
                return items
    return items


def parse_youtube_json(data: list) -> list[HItem]:
    items: list[HItem] = []
    for entry in data:
        if not isinstance(entry, dict) or not isinstance(entry.get("title"), str):
            continue
        if any("google ads" in str(d.get("name", "")).lower() for d in entry.get("details") or [] if isinstance(d, dict)):
            continue
        title = entry["title"]
        url = str(entry.get("titleUrl") or "")
        low = title.lower()
        kind = "search" if low.startswith(("searched for", "вы искали", "arandı")) or "search_query" in url else "watch"
        text = clean_text(title)
        if not text:
            continue
        channel = ""
        subs = entry.get("subtitles")
        if isinstance(subs, list) and subs and isinstance(subs[0], dict):
            channel = clean_text(subs[0].get("name", ""), 80)
        items.append(HItem(text, kind, channel if kind == "watch" else "", parse_when(entry.get("time"))))
        if len(items) >= MAX_ITEMS:
            break
    return items


def walk_json(node: object, out: list[HItem], when: datetime.datetime | None = None, depth: int = 0) -> None:
    """Generic walker (Instagram and unknown JSON): collects readable text leaves, ignores ids/urls."""
    if len(out) >= MAX_ITEMS or depth > 12:
        return
    if isinstance(node, list):
        for child in node:
            walk_json(child, out, when, depth + 1)
        return
    if not isinstance(node, dict):
        return
    local_when = when
    for key in TIME_KEYS:
        found = parse_when(node.get(key))
        if found:
            local_when = found
            break
    title = node.get("title") if isinstance(node.get("title"), str) else ""
    smd = node.get("string_map_data")
    sld = node.get("string_list_data")
    if isinstance(smd, dict):
        for label, cell in smd.items():
            if isinstance(cell, dict) and isinstance(cell.get("value"), str) and str(label).lower() not in SKIP_LABELS:
                text = clean_text(cell["value"])
                if text:
                    out.append(HItem(text, "other", "", parse_when(cell.get("timestamp")) or local_when))
        return
    if isinstance(sld, list):
        channel = clean_text(title, 80)
        added = False
        for cell in sld:
            if not isinstance(cell, dict):
                continue
            value = clean_text(cell.get("value", ""))
            text = value if len(value) >= 3 else channel
            if text:
                out.append(HItem(text, "other", channel, parse_when(cell.get("timestamp")) or local_when))
                added = True
        if not added and channel:
            out.append(HItem(channel, "other", channel, local_when))
        return
    skip_value = str(node.get("label", "")).lower() in SKIP_LABELS
    for key, value in node.items():
        key_low = str(key).lower()
        if isinstance(value, str):
            if key_low in TEXT_KEYS and not (key_low == "value" and skip_value):
                text = clean_text(value)
                if text:
                    out.append(HItem(text, "other", "", local_when))
        elif isinstance(value, (list, dict)):
            walk_json(value, out, local_when, depth + 1)


def parse_lines(text: str, source: str) -> list[HItem]:
    items: list[HItem] = []
    last: HItem | None = None
    for line in text.splitlines():
        line = line.strip()
        if len(line) < 2:
            continue
        when = parse_text_date(line)
        if when:
            if last is not None and last.when is None:
                last.when = when
            continue
        low = line.lower()
        if low in LINE_NOISE:
            continue
        kind = "other"
        if low.startswith(("watched ", "viewed ", "you watched", "просмотрено", "вы посмотрели", "izlendi")):
            kind = "watch"
        elif low.startswith(("searched for", "вы искали", "arandı")):
            kind = "search"
        elif last is not None and last.kind == "watch" and not last.channel and source == "youtube":
            last.channel = clean_text(line, 80)
            continue
        line = RE_CHAT_PREFIX.sub("", line)
        cleaned = clean_text(line)
        if not cleaned:
            continue
        last = HItem(cleaned, kind)
        items.append(last)
        if len(items) >= MAX_ITEMS:
            break
    return items


def _is_id_header(header: str) -> bool:
    return header in ("id", "url", "link", "href", "uri") or header.endswith(("_id", " id", "url", "_url", " link"))


def parse_csv(text: str, source: str) -> list[HItem]:
    try:
        csv.field_size_limit(10_000_000)
    except OverflowError:
        pass
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    items: list[HItem] = []
    header: list[str] | None = None
    text_cols: list[int] = []
    chan_col: int | None = None
    time_col: int | None = None
    for row in csv.reader(io.StringIO(text), dialect):
        if header is None:
            header = [c.strip().lower() for c in row]
            for i, h in enumerate(header):
                if any(w in h for w in ("time", "date", "vaqt", "sana", "дата", "время")):
                    time_col = i if time_col is None else time_col
                elif any(w in h for w in ("channel", "uploader", "author", "artist", "kanal", "username", "sender")):
                    chan_col = i if chan_col is None else chan_col
                elif not _is_id_header(h):
                    text_cols.append(i)
            if not text_cols:
                text_cols = [i for i in range(len(header)) if i not in (time_col, chan_col)]
            continue
        parts = [clean_text(row[i]) for i in text_cols if i < len(row) and row[i]]
        parts = [p for p in parts if p and not re.fullmatch(r"[\d\s.,:/-]+", p)]
        channel = clean_text(row[chan_col], 80) if chan_col is not None and chan_col < len(row) else ""
        content = " ".join(parts)[:300] or channel
        if not content:
            continue
        when = parse_when(row[time_col].strip()) if time_col is not None and time_col < len(row) else None
        items.append(HItem(content, "other", channel, when))
        if len(items) >= MAX_ITEMS:
            break
    return items


def detect_json_source(lname: str, data: object, head: str) -> str:
    if "youtube" in lname or "watch-history" in lname or "search-history" in lname:
        return "youtube"
    if "instagram" in lname:
        return "instagram"
    if isinstance(data, dict) and (
        "chats" in data or "personal_information" in data or ("messages" in data and "name" in data and "id" in data)
    ):
        return "telegram"
    if isinstance(data, list) and data and isinstance(data[0], dict):
        first = data[0]
        if first.get("header") in ("YouTube", "YouTube Music") or "youtube.com" in str(first.get("titleUrl", "")):
            return "youtube"
    if any(word in head for word in ("string_map_data", "string_list_data", "instagram.com", "label_values")):
        return "instagram"
    if "telegram" in lname:
        return "telegram"
    return "other"


def detect_text_source(lname: str, head: str) -> str:
    low = head[:5000].lower()
    if "youtube" in lname or "watch-history" in lname or "search-history" in lname or "youtube" in low:
        return "youtube"
    if "instagram" in lname or "instagram" in low:
        return "instagram"
    if "telegram" in lname or "chatexport" in lname or "telegram" in low:
        return "telegram"
    return "other"


def parse_member(name: str, raw: bytes, hint: str) -> tuple[str, list[HItem]]:
    lname = name.lower().replace("\\", "/")
    text = decode_bytes(raw)
    if lname.endswith(".json"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return "other", []
        source = hint if hint in SOURCE_LABELS else detect_json_source(lname, data, text[:200000])
        if source == "telegram" and isinstance(data, dict) and ("chats" in data or "messages" in data):
            return source, parse_telegram_json(data)
        if source == "youtube" and isinstance(data, list):
            return source, parse_youtube_json(data)
        items: list[HItem] = []
        walk_json(data, items)
        return source, items
    source = hint if hint in SOURCE_LABELS else detect_text_source(lname, text[:200000])
    if lname.endswith((".html", ".htm")):
        return source, parse_lines(html_to_text(text), source)
    if lname.endswith(".csv"):
        return source, parse_csv(text, source)
    return source, parse_lines(text, source)


def expand_upload(filename: str, data: bytes) -> tuple[list[tuple[str, bytes]], list[dict]]:
    """A single file, or the useful members of a .zip export."""
    skipped: list[dict] = []
    lower = filename.lower()
    if lower.endswith(".zip") or data[:4] == b"PK\x03\x04":
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as err:
            raise ValueError("ZIP fayl buzilgan yoki to'liq yuklanmagan.") from err
        members: list[tuple[str, bytes]] = []
        total = 0
        for info in archive.infolist():
            name = info.filename
            low = name.lower()
            if info.is_dir() or not low.endswith(HIST_EXTS):
                continue
            if any(word in low for word in EXCLUDE_PATH):
                skipped.append({"name": name, "reason": "shaxsiy/keraksiz bo'lim, o'tkazib yuborildi"})
                continue
            if info.file_size > MAX_MEMBER_BYTES or total + info.file_size > MAX_UNZIPPED_BYTES:
                skipped.append({"name": name, "reason": "juda katta"})
                continue
            total += info.file_size
            members.append((name, archive.read(info)))
        return members, skipped
    if not lower.endswith(HIST_EXTS):
        raise ValueError("Bu format qo'llab-quvvatlanmaydi. .json, .html, .txt, .csv yoki .zip yuklang.")
    return [(filename, data)], skipped


# ---- analysis -----------------------------------------------------------------
def analyse(items: list[HItem]) -> dict:
    words: Counter = Counter()
    pairs: Counter = Counter()
    channels: Counter = Counter()
    searches: Counter = Counter()
    hours: Counter = Counter()
    dates: list[datetime.datetime] = []
    for it in items:
        tokens = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)*", it.text.lower())
        words.update({t for t in tokens if len(t) >= 4 and t not in HIST_STOP})
        for a, b in zip(tokens, tokens[1:]):
            if len(a) >= 3 and len(b) >= 3 and a not in HIST_STOP and b not in HIST_STOP:
                pairs[f"{a} {b}"] += 1
        if it.channel:
            channels[it.channel] += 1
        if it.kind == "search":
            searches[it.text.lower()] += 1
        if it.when:
            hours[it.when.hour] += 1
            dates.append(it.when)
    min_count = 2 if len(items) >= 30 else 1
    topics: list[str] = []
    used: set[str] = set()
    for pair, count in pairs.most_common(30):
        if count >= max(3, min_count) and len(topics) < 5 and not (set(pair.split()) & used):
            topics.append(pair)
            used.update(pair.split())
    for word, count in words.most_common(80):
        if len(topics) >= 10:
            break
        if count >= min_count and word not in used:
            topics.append(word)
    active = None
    if sum(hours.values()) >= 20:
        buckets = {
            "night": sum(hours[h] for h in range(0, 5)),
            "morning": sum(hours[h] for h in range(5, 12)),
            "afternoon": sum(hours[h] for h in range(12, 18)),
            "evening": sum(hours[h] for h in range(18, 24)),
        }
        active = max(BUCKET_ORDER, key=lambda b: buckets[b])
    span = None
    if dates:
        span = f"{min(dates):%Y-%m-%d} — {max(dates):%Y-%m-%d}"
    return {
        "topics": topics,
        "channels": [c for c, _ in channels.most_common(8)],
        "searches": [s for s, _ in searches.most_common(6)],
        "active": active,
        "range": span,
    }


def mine_statements(items: list[HItem]) -> list[str]:
    """Explicit "I like X" statements the user made in their own messages."""
    topics: list[str] = []
    for it in items[:60000]:
        if it.kind != "message" or len(it.text) > 200:
            continue
        for pattern in RE_LIKES:
            match = pattern.search(it.text)
            if match:
                topic = clean_fragment(match.group(1))
                if topic and len(topic.split()) <= 4 and "?" not in topic and topic.lower() not in (t.lower() for t in topics):
                    topics.append(topic)
                break
        if len(topics) >= 10:
            break
    return topics


def build_sample(items: list[HItem]) -> str:
    """Searches, watched titles, channel posts etc. for the knowledge base sample.

    Raw chat messages are not part of this sample; the separate search index (build_index_lines) holds them."""
    seen: set[str] = set()
    lines: list[str] = []
    for it in items:
        if it.kind == "message" or len(it.text) < 4:
            continue
        key = it.text.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"{it.text} ({it.channel})" if it.channel else it.text)
    if len(lines) > 400:
        step = len(lines) / 400
        lines = [lines[int(i * step)] for i in range(400)]
    return " | ".join(lines)[:20000]


def build_index_lines(sid: str, items: list[HItem]) -> list[str]:
    """Compact, tab-separated, one-line-per-entry search index (oldest first, newest kept when capped).

    Format: source-id TAB date TAB kind TAB chat/channel TAB text. Private (person-to-person) chat names are
    never part of it because the parsers leave their channel empty."""
    seen: set[tuple] = set()
    rows: list[tuple[datetime.datetime | None, str, str, str]] = []
    for it in items:
        text = it.text.replace("\t", " ").strip()[:INDEX_TEXT_LIMIT]
        if len(text) < 2:
            continue
        channel = it.channel.replace("\t", " ").strip()[:80]
        key = (it.when, it.kind, channel, text)
        if key in seen:
            continue
        seen.add(key)
        rows.append((it.when, it.kind, channel, text))
    rows.sort(key=lambda r: r[0] or datetime.datetime.min)
    rows = rows[-INDEX_PER_SOURCE:]
    return [f"{sid}\t{when:%Y-%m-%dT%H:%M}\t{kind}\t{channel}\t{text}" if when
            else f"{sid}\t\t{kind}\t{channel}\t{text}" for when, kind, channel, text in rows]


def fact_prefix(source: str) -> str:
    return f"[{SOURCE_LABELS[source]} tarixi]"


def store_history_source(source: str, filename: str, items: list[HItem]) -> dict:
    label = SOURCE_LABELS[source]
    pre = fact_prefix(source)
    stats = analyse(items)
    mined = mine_statements(items)
    topics = stats["topics"]
    facts = 0
    if topics:
        facts += MEMORY.add_fact(f"{pre} Eng ko'p uchragan mavzular: {', '.join(topics[:8])}.")
    if stats["channels"]:
        facts += MEMORY.add_fact(f"{pre} Ko'p uchragan kanal, guruh yoki akkauntlar: {', '.join(stats['channels'][:6])}.")
    if stats["searches"]:
        facts += MEMORY.add_fact(f"{pre} Ko'p qidirgan narsalari: {', '.join(stats['searches'][:5])}.")
    if stats["active"]:
        facts += MEMORY.add_fact(f"{pre} Odatda {BUCKET_NAMES['uz'][stats['active']]} faol.")
    for topic in mined:
        facts += MEMORY.add_fact(f"{pre} O'zi aytgan qiziqishi: {topic}.")
    for topic in (mined + topics)[:10]:
        MEMORY.add_topic(topic)
    sid = uuid.uuid4().hex[:8]
    MEMORY.add_source({
        "id": sid, "source": source, "label": label, "filename": filename, "added": now_iso(),
        "items": len(items), "topics": topics, "channels": stats["channels"], "searches": stats["searches"],
        "active": stats["active"], "range": stats["range"], "indexed": 0,
    })
    indexed = MEMORY.add_index(sid, build_index_lines(sid, items))
    sample = build_sample(items)
    if sample:
        MEMORY.add_knowledge(f"{label} tarixi: {shorten(filename, 40)}", sample, src=sid)
    return {
        "id": sid, "source": source, "label": label, "name": filename, "items": len(items),
        "topics": (mined + topics)[:6], "channels": stats["channels"][:4], "facts": facts, "indexed": indexed,
    }


def ingest_history(filename: str, data: bytes, hint: str = "auto") -> dict:
    members, skipped = expand_upload(filename, data)
    groups: dict[str, list[HItem]] = {}
    for name, raw in members:
        try:
            source, items = parse_member(name, raw, hint)
        except Exception as err:  # one broken file must not lose the rest of a zip
            log.warning("History member %s failed: %s", name, err)
            skipped.append({"name": name, "reason": "o'qib bo'lmadi"})
            continue
        if not items:
            skipped.append({"name": name, "reason": "foydali ma'lumot topilmadi"})
            continue
        bucket = groups.setdefault(source, [])
        bucket.extend(items[: max(0, MAX_ITEMS - len(bucket))])
    results = [store_history_source(source, filename, items) for source, items in groups.items()]
    return {"files": results, "skipped": skipped[:20]}


# ---- "tariximni o'rgan" command ----------------------------------------------------
RE_HIST_WORD = re.compile(r"\btarix\w*|\bистори\w*|\bhistory\b|\bgeçmiş\w*", re.I)
RE_HIST_VERB = re.compile(
    r"o'rgan\w*|tahlil\w*|analiz\w*|ulam\w*|\bula\w*|yukla\w*|изуч\w*|анализ\w*|проанализ\w*"
    r"|\blearn\b|\bstudy\b|analy[sz]e|öğren\w*|incele\w*",
    re.I,
)
RE_HIST_OWN = re.compile(
    r"\btarixim\w*|\bmening\s+tarix\w*|\bмо[юяи]\s+истори\w*|\bmy\s+(?:\w+\s+)?history\b|\bgeçmişim\w*|\bbenim\s+geçmiş\w*",
    re.I,
)
HIST_PLATFORMS = {
    "telegram": re.compile(r"telegram|телеграм", re.I),
    "instagram": re.compile(r"instagram|инстаграм", re.I),
    "youtube": re.compile(r"youtube|you\s+tube|yutub|ютуб", re.I),
}


def history_platform(lower: str) -> str | None:
    for key, pattern in HIST_PLATFORMS.items():
        if pattern.search(lower):
            return key
    return None


def wants_history_learning(lower: str) -> bool:
    if len(lower.split()) > 14 or not RE_HIST_WORD.search(lower) or not RE_HIST_VERB.search(lower):
        return False
    return bool(RE_HIST_OWN.search(lower) or history_platform(lower))


def summarize_history(records: list[dict], lang: str) -> str:
    parts = [T("learn_head", lang)]
    by_source: dict[str, list[dict]] = {}
    for rec in records:
        by_source.setdefault(rec["source"], []).append(rec)
    for source, recs in by_source.items():
        topics: list[str] = []
        channels: list[str] = []
        for rec in recs:
            topics += [t for t in rec["topics"] if t not in topics]
            channels += [c for c in rec["channels"] if c not in channels]
        n = sum(rec["items"] for rec in recs)
        parts.append(T("learn_src", lang, src=SOURCE_LABELS[source], n=str(n), topics=", ".join(topics[:5]) or "-"))
        if channels:
            parts.append(T("learn_ch", lang, x=", ".join(channels[:3])))
        actives = Counter(rec["active"] for rec in recs if rec.get("active"))
        if actives:
            bucket = actives.most_common(1)[0][0]
            parts.append(T("learn_active", lang, x=BUCKET_NAMES.get(lang, BUCKET_NAMES["uz"])[bucket]))
    parts.append(T("learn_tail", lang))
    return " ".join(parts)


def learn_history(lower: str, lang: str, use_memory: bool) -> "Result":
    if not use_memory:
        return Result(T("learn_memory_off", lang), {"type": "open_history"}, remember=False)
    platform = history_platform(lower)
    records = MEMORY.sources(platform)
    if not records:
        if platform:
            reply = T("learn_none_src", lang, src=SOURCE_LABELS[platform])
        else:
            reply = T("learn_none", lang)
        return Result(reply, {"type": "history_guide", "source": platform or "all"}, remember=False)
    return Result(summarize_history(records, lang), {"type": "history_summary"})


# --------------------------------------------------------------------------- #
# Local command router
# --------------------------------------------------------------------------- #
@dataclass
class Result:
    reply: str
    action: dict | None = None
    remember: bool = True  # store this turn in history?


def rx(*patterns: str) -> list[re.Pattern]:
    return [re.compile(p, re.I) for p in patterns]


def matches(patterns: list[re.Pattern], text: str) -> bool:
    return any(p.search(text) for p in patterns)


TIME_RES = rx(
    r"\b(?:soat|vaqt)\b",
    r"\bсколько\s+времени\b|\bкоторый\s+час\b|\bвремя\b",
    r"what(?:'s|\s+is)?\s+the\s+time\b|\bwhat\s+time\b|\bcurrent\s+time\b|\btime\s+is\s+it\b|^time\??$",
    r"\bsaat\b",
)
DATE_RES = rx(
    r"\b(?:sana|sanasi|qaysi\s+kun|nechanchi)\b",
    r"\bкакое\s+(?:сегодня\s+)?число\b|\bкакой\s+сегодня\s+день\b|\bдата\b",
    r"what(?:'s|\s+is)?\s+(?:the\s+)?date\b|today's\s+date|\bwhat\s+day\b|^date\??$",
    r"\bbugünün\s+tarihi\b|\bayın\s+kaçı\b|\bhangi\s+gün\b|^tarih\??$",
)

APPS = [
    ("notepad", "Notepad", re.compile(r"notepad|bloknot|блокнот|not\s+defteri", re.I)),
    ("calc", "Calculator", re.compile(r"kalkulyator|calculator|калькулятор|hesap\s+makinesi", re.I)),
    ("paint", "Paint", re.compile(r"\bpaint\b|\bpeynt\b|пейнт", re.I)),
    ("explorer", "File Explorer", re.compile(r"provodnik|\bfayllar\b|\bexplorer\b|проводник|dosya\s+gezgini", re.I)),
]
SITES = [
    ("WhatsApp Web", re.compile(r"whatsapp|ватсап|вотсап", re.I), "https://web.whatsapp.com/"),
    ("Instagram", re.compile(r"instagram|инстаграм", re.I), "https://www.instagram.com/"),
    ("GitHub", re.compile(r"github|гитхаб", re.I), "https://github.com/"),
]
RE_TELEGRAM = re.compile(r"telegram|телеграм", re.I)
RE_YOUTUBE = re.compile(r"youtube|you\s+tube|yutub|ютуб", re.I)
RE_SEARCH = re.compile(
    r"\b(?:google\w*|qidir\w*|поиск\w*|найди|погугли|search|ara|araştır\w*)\b",
    re.I,
)
RE_NOTE_ADD = re.compile(
    r"\b(?:eslatma\s+yoz\w*|qayd\s+yoz\w*|yozib\s+qo'y\w*|yozib\s+qoy\w*|заметк[ау]|запиши"
    r"|add\s+(?:a\s+)?note|take\s+a\s+note|note\s+down|not\s+al)\b",
    re.I,
)
RE_NOTES_LIST = re.compile(
    r"\beslatmalar\w*|\bqaydlar\w*|\bзаметки\b|\bmy\s+notes\b|\bnotes\b|\bnotlar\w*", re.I
)

FILLERS = {
    "youtube", "youtubeda", "youtubedan", "yutub", "you", "tube", "ютуб", "ютубе",
    "google", "googleda", "och", "ochib", "ber", "qo'y", "qoy", "top", "topib", "qidir", "qidirib",
    "da", "dan", "ni", "ga", "uchun", "bir", "open", "play", "search", "find", "for", "on", "in",
    "the", "a", "me", "please", "iltimos", "открой", "найди", "включи", "на", "в",
    "поставь", "покажи", "погугли", "поиск", "aç", "ara", "bul", "oynat",
    "araştır", "de",
}


def extract_query(lower: str) -> str:
    kept = []
    for token in re.findall(r"[\w']+", lower):
        base = re.sub(r"'(?:da|dan|ni|ga)$", "", token)
        if base in FILLERS or token in FILLERS or base.startswith(("youtube", "google")):
            continue
        kept.append(token)
    return " ".join(kept).strip()


# --------------------------------------------------------------------------- #
# Music: real YouTube search with yt-dlp (no API key needed)
# --------------------------------------------------------------------------- #
MUSIC_MIN_SECONDS = 61    # 60 s or less = YouTube Short
MUSIC_MAX_SECONDS = 600   # over 10 minutes = mix / podcast / compilation

RE_MUSIC_NOUN = re.compile(
    r"qo'shi[qg]'?\w*|musiqa\w*|\bkuy\w*|ashula\w*|песн\w*|музык\w*|\bтрек\w*|клип\w*"
    r"|\bsongs?\b|\bmusic\b|\btrack\b|şarkı\w*|müzik\w*",
    re.I,
)
RE_PLAY_VERB = re.compile(
    r"\bqo'y\w*|\bijro\w*|eshittir\w*|\bplay\b|\bput\s+on\b|включи\w*|поставь\w*|\bиграй\b"
    r"|запусти\w*|\bçal\w*|dinlet\w*|\baç\b",
    re.I,
)
RE_STOP_MUSIC = re.compile(
    r"\bto'xtat\w*|\bo'chir\w*|\bstop\b|\bpause\b|\bdurdur\w*|\bkapat\w*|останови\w*|выключи\w*|\bстоп\b|\bпауза\b",
    re.I,
)
RE_STOP_STRONG = re.compile(r"^(?:to'xtat\w*|stop|pause|durdur\w*|стоп|останови\w*|пауза)\W*$", re.I)

MUSIC_EXTRA_FILLERS = {
    "menga", "mening", "biror", "bironta", "bering", "bersang", "can", "you", "could", "some",
    "мне", "пожалуйста", "bana", "bir", "musiqa", "music",
}
DEFAULT_MUSIC_QUERY = {
    "uz": "o'zbekcha qo'shiqlar",
    "ru": "популярные песни",
    "en": "popular songs",
    "tr": "popüler şarkılar",
}
GOOD_TITLE_WORDS = {
    "official audio": 6, "official music video": 4, "official video": 4, "audio": 3,
    "music": 2, "lyrics": 2, "lyric": 2, "klip": 1, "клип": 1, "qo'shiq": 1,
}
BAD_TITLE_WORDS = (
    "mix", "mashup", "playlist", "podcast", "1 hour", "1 soat", "compilation", "jukebox", "nonstop",
    "non-stop", "full album", "reaction", "tutorial", "karaoke", "slowed", "sped up", "8d",
    "#shorts", "shorts", "top 10", "top 20", "сборник", "подкаст", "топ",
)


def wants_music(lower: str) -> bool:
    if not RE_PLAY_VERB.search(lower):
        return False
    if RE_MUSIC_NOUN.search(lower) or RE_YOUTUBE.search(lower):
        return True
    return bool(re.search(r"\bplay\b", lower))  # "play despacito"


def music_query(lower: str, lang: str) -> str:
    kept: list[str] = []
    noun_seen = False
    for token in re.findall(r"[\w']+", lower):
        base = re.sub(r"'(?:da|dan|ni|ga|ning)$", "", token)
        if RE_PLAY_VERB.fullmatch(token) or base in FILLERS or base in MUSIC_EXTRA_FILLERS:
            continue
        if base.startswith(("youtube", "google", "yutub")) or token in FILLERS:
            continue
        if RE_MUSIC_NOUN.fullmatch(token):
            if not noun_seen:
                kept.append("qo'shiq" if token.startswith("qo'shi") else token)
                noun_seen = True
            continue
        kept.append(token)
    query = " ".join(kept).strip()
    if not query or query in ("qo'shiq", "song", "songs", "music", "музыка", "песня", "müzik", "şarkı"):
        return (query + " " if query and query != "qo'shiq" else "") + DEFAULT_MUSIC_QUERY.get(lang, "music")
    return query


def pick_music(entries: list) -> dict | None:
    """Filter out Shorts and long mixes, then pick the best music-looking result."""
    best: tuple[float, dict] | None = None
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        video_id = str(entry.get("id") or "")
        if not re.fullmatch(r"[\w-]{11}", video_id):
            continue
        if "/shorts/" in str(entry.get("url") or "") or entry.get("live_status") in ("is_live", "is_upcoming"):
            continue
        duration = entry.get("duration")
        score = -0.5 * index
        if isinstance(duration, (int, float)):
            if duration < MUSIC_MIN_SECONDS or duration > MUSIC_MAX_SECONDS:
                continue
            if 120 <= duration <= 360:
                score += 1
        else:
            score -= 3  # unknown length: allowed, but only if nothing better exists
        title = str(entry.get("title") or "")
        low = title.lower()
        channel = str(entry.get("channel") or entry.get("uploader") or "")
        for word, bonus in GOOD_TITLE_WORDS.items():
            if word in low:
                score += bonus
        for word in BAD_TITLE_WORDS:
            if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", low):
                score -= 6
        if channel.endswith("- Topic"):
            score += 4  # YouTube's auto-generated official audio channels
        track = {
            "video_id": video_id,
            "title": title or "YouTube",
            "channel": channel,
            "duration": int(duration) if isinstance(duration, (int, float)) else None,
            "url": f"https://www.youtube.com/watch?v={video_id}",
        }
        if best is None or score > best[0]:
            best = (score, track)
    return best[1] if best else None


def search_music(query: str) -> dict | None:
    try:
        from yt_dlp import YoutubeDL
    except ImportError as err:
        raise RuntimeError("yt-dlp is not installed (run: pip install yt-dlp)") from err
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 15,
    }
    for text in (query, f"{query} official audio"):
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"ytsearch15:{text}", download=False)
        track = pick_music((info or {}).get("entries") or [])
        if track:
            return track
    return None


def shorten(text: str, limit: int = 60) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def ai_failure(ai: AIResult, lang: str) -> Result:
    """A clear, actionable message instead of a dry technical error."""
    if ai.code == "no_key" or ai.error == "no_key":
        return Result(T("no_key", lang), {"type": "open_settings"}, remember=False)
    if ai.code == "quota":
        if ai.own_key:
            return Result(T("quota_own", lang), {"type": "open_settings"}, remember=False)
        return Result(T("quota_default", lang), {"type": "open_settings"}, remember=False)
    if ai.code == "bad_key":
        key = "bad_key_own" if ai.own_key else "bad_key_default"
        return Result(T(key, lang), {"type": "open_settings"}, remember=False)
    return Result(T("ai_error", lang, x=ai.error), remember=False)


# --------------------------------------------------------------------------- #
# Smart search and analysis over the uploaded history (the search index)
# --------------------------------------------------------------------------- #
HISTORY_RULES = (
    "HISTORY MODE. The user is asking about the history they uploaded (Telegram, Instagram, YouTube or text exports). "
    "The EVIDENCE below was retrieved from their stored history and is the ONLY source you may use. Rules: "
    "(1) Answer strictly from the evidence; never invent messages, names, dates, topics or numbers. "
    "(2) Name the platform and the date of what you cite, for example 'Telegram, 2025-03-14'. "
    "(3) Counts, dates and topic lists in the evidence are computed exactly; you may state them. "
    "(4) If the evidence does not answer the question, say clearly that nothing relevant was found in the history. "
    "(5) Paraphrase; quote at most a few words. "
    "(6) Answer in 2 to 5 short spoken sentences, no lists, no markdown."
)

HQ_KIND = {
    "uz": {"message": "o'zim yozgan", "read": "kanal posti", "watch": "ko'rilgan", "search": "qidiruv", "other": "yozuv"},
    "ru": {"message": "моё сообщение", "read": "пост канала", "watch": "просмотр", "search": "поиск", "other": "запись"},
    "en": {"message": "my message", "read": "channel post", "watch": "watched", "search": "search", "other": "entry"},
    "tr": {"message": "yazdığım", "read": "kanal gönderisi", "watch": "izlenen", "search": "arama", "other": "kayıt"},
}
HQ_KIND_EN = {
    "message": "own message", "read": "channel post", "watch": "watched video", "search": "search query", "other": "entry",
}

RE_HQ_LEARN = re.compile(r"o'rgan\w*|\bulan\w*|\bulash\w*|\bulang\b|изуч\w*|\blearn\b|\bstudy\b|öğren\w*", re.I)
RE_HQ_HOWTO = re.compile(
    r"\bo'chir\w*|\bqanday\s+(?:qilib\s+)?(?:yukla|ulan|qo'sh)\w*|\bкак\s+(?:удал|загруз)\w*|\bудал\w*"
    r"|\bhow\s+(?:do\s+i|to|can\s+i)\s+(?:delete|upload|remove|import)\w*|\bdelete\b|\bsil\b",
    re.I,
)
RE_HQ_OWN = re.compile(
    r"\btarixim\w*|\bmening\s+tarix\w*|\byuklagan\w*|\byuklangan\w*|\byozishmalar\w*|\bxabarlarim\w*|\bchatlarim\w*"
    r"|\bxotiramda\w*|\bxotiramdan\b|\bmemory(?:da|dan)\b|\bqidiruvlarim\w*|\bko'rganlarim\w*|\bpostlarim\w*"
    r"|\bqiziqishlarim\w*"
    r"|\bмо[яюиеё]\w*\s+(?:истори\w*|переписк\w*|сообщени\w*|чат\w*|поиск\w*|просмотр\w*)|\bзагруженн\w*"
    r"|\b(?:в|из)\s+(?:моей\s+)?(?:истории|памяти)\b"
    r"|\bmy\s+(?:\w+\s+)?(?:history|messages?|chats?|searches|posts?)\b|\buploaded\b|\bin\s+memory\b"
    r"|\bgeçmişim\w*|\bbenim\s+geçmiş\w*|\bmesajlarım\w*|\bsohbetlerim\w*|\byüklediğim\w*|\bhafızamda\b",
    re.I,
)
RE_HQ_SELF = re.compile(
    r"\b(?:yoz|gaplash|qidir|ko'r|o'qi|tomosha|izla|yubor|ulash|so'ra)\w*(?:dim|dik|ganman|ganmiz|gandim|ganlarim|ganimiz|ganim)\b"
    r"|\b(?:писал\w*|пишу|общал\w*|искал\w*|смотрел\w*|читал\w*|обсуждал\w*|постил\w*)\b"
    r"|\b(?:wrote|written|talked|chatted|searched|watched|discussed|posted)\b|\bdid\s+i\s+(?:write|search|watch|talk|post)\b"
    r"|\bi\s+(?:write|search|watch|talk|post)\w*"
    r"|\b(?:yazdım|yazdığım|konuştum|konuştuğum|aradım|izledim|okudum|yazıyorum)\b",
    re.I,
)
RE_HQ_TOPICS = re.compile(
    r"\bqaysi\s+(?:mavzu|narsa|soha|yo'nalish)\w*|\bqanday\s+mavzu\w*|\bnima\s+haqida\s+(?:ko'p\s+)?\w+|\bmavzular\w*"
    r"|\bо\s+каких\s+темах|\bкаки[ех]\s+тем\w*|\bо\s+чём\s+(?:я\s+)?(?:чаще|больше|много)"
    r"|\b(?:which|what)\s+topics?\b|\bwhat\s+(?:have\s+i|did\s+i)\s+(?:been\s+)?\w+\s+(?:about|for)\b"
    r"|\bhangi\s+konu\w*|\bne\s+hakkında\s+(?:çok\s+)?\w+",
    re.I,
)
RE_HQ_SUMMARY = re.compile(
    r"\bxulosa\w*|\btahlil\w*|\bo'zim\s+haqimda\b|\bmeni\s+(?:tahlil|o'rgan)\w*"
    r"|\bвывод\w*|\bитог\w*|\bанализ\w*|\bпроанализ\w*"
    r"|\bsummar\w*|\banaly[sz]e\w*|\banalysis\b|\binsights?\b|\bconclusions?\b|\bwhat\s+do\s+you\s+know\s+about\s+me\b"
    r"|\bözet\w*|\bsonuç\s+çıkar\w*|\banaliz\w*",
    re.I,
)
RE_HQ_LOOKUP = re.compile(
    r"\bnima(?:lar)?\s+(?:bor|yozilgan|yozgan\w*|yozdim|dedim|degan\w*|deyilgan|uchra\w*|topil\w*|bo'lgan|gaplashgan\w*"
    r"|qidirgan\w*|ko'rgan\w*)\b|\bnima(?:lar)?\s+(?:deb\s+)?yoz\w*"
    r"|\b(?:tarixda|xotirada|yozishmalarda|chatlarda)\s+(?:\w+\s+)?(?:bor|topil)\w*|\btopib\s+ber\b|\bqidirib\s+ber\b|\bhaqida\s+(?:\w+\s+)?bormi\b"
    r"|\bчто\s+(?:у\s+меня\s+)?(?:есть|было|я\s+писал\w*|писали|говорил\w*|искал\w*|смотрел\w*)\b|\bупоминал\w*"
    r"|\bнайди\s+в\s+(?:истории|переписке|чатах)"
    r"|\bwhat\s+(?:do\s+i\s+have|have\s+i|did\s+i|is\s+there|was\s+there)\b[^?]*\b(?:about|on|regarding)\b"
    r"|\banything\s+(?:about|on)\b|\bmentions?\s+of\b|\bdid\s+i\s+(?:ever\s+)?(?:mention|talk|write|search|watch)\b"
    r"|\b(?:hakkında|ile\s+ilgili)\s+ne(?:ler)?\s+(?:var|yazdım|dedim|konuştum|aradım|izledim)\b|\bne\s+yazmışım\b",
    re.I,
)
RE_HQ_NUM = re.compile(
    r"\b(?:oxirgi|so'nggi|последни[ехй]|last|past|son)\s+(\d{1,3})\s*"
    r"(kun|hafta|oy|yil|дн\w*|ден\w*|недел\w*|месяц\w*|год\w*|лет|day|week|month|year|gün|ay|yıl)\w*",
    re.I,
)
RE_HQ_WEEK = re.compile(
    r"\b(?:oxirgi|so'nggi|o'tgan|bu)\s+hafta\w*|\bпоследн\w+\s+недел\w*|\b(?:last|this|past)\s+week\b|\b(?:geçen|bu)\s+hafta\b", re.I)
RE_HQ_MONTH = re.compile(
    r"\b(?:oxirgi|so'nggi|o'tgan|bu)\s+oy\w*|\bпоследн\w+\s+месяц\w*|\b(?:last|this|past)\s+month\b|\b(?:geçen|bu)\s+ay\b", re.I)
RE_HQ_YEAR_REL = re.compile(
    r"\b(?:oxirgi|so'nggi|o'tgan|bu)\s+yil\w*|\bв\s+(?:этом|прошлом)\s+году|\b(?:this|last)\s+year\b|\b(?:bu|geçen)\s+yıl\b", re.I)
RE_HQ_RECENT = re.compile(
    r"\b(?:oxirgi|so'nggi)\s+(?:paytlar|vaqtlar|kunlar)\w*|\bhozirgi\s+kunlarda\b|\bв\s+последнее\s+время|\bнедавно\b"
    r"|\blately\b|\brecently\b|\brecent\b|\bson\s+zamanlarda\b|\bson\s+günlerde\b|\boxirgi\b|\bso'nggi\b",
    re.I,
)
RE_HQ_YEAR = re.compile(r"\b(20[0-3]\d)(?:\s*-?\s*(?:yil\w*|год\w*|year|yılı?))?\b", re.I)
HQ_UNIT_DAYS = (
    ("kun", 1), ("дн", 1), ("ден", 1), ("day", 1), ("gün", 1),
    ("hafta", 7), ("недел", 7), ("week", 7),
    ("oy", 30), ("месяц", 30), ("month", 30), ("ay", 30),
    ("yil", 365), ("год", 365), ("лет", 365), ("year", 365), ("yıl", 365),
)
HQ_KIND_VERBS = (
    (re.compile(r"\byoz\w*|\bgaplash\w*|писал\w*|общал\w*|\bwr[oi]te\b|\bwritten\b|\btalked\b|\bchatted\b|yazd\w*|konuş\w*", re.I), ("message",)),
    (re.compile(r"ko'r\w*dim|ko'rgan\w*|tomosha\w*|смотрел\w*|\bwatched\b|izled\w*", re.I), ("watch",)),
    (re.compile(r"qidir\w*dim|qidirgan\w*|\bqidiruv\w*|искал\w*|\bsearched\b|aradım", re.I), ("search",)),
    (re.compile(r"o'qi\w*dim|o'qigan\w*|читал\w*|\bread\b|okudum", re.I), ("read",)),
)

HQ_STOP = set("""
haqida haqidagi to'g'risida bo'yicha nima nimalar nimani bor bormi yozilgan yozgan yozganman yozganmiz yozdim yozishdim
yozib degan dedim dedik deyilgan uchraydi uchragan bo'lgan topildi topilgan qaysi qanday qancha necha qachon kim qayerda
ko'p ko'proq eng menga mening menda meni men sen ayt ayting ber bering qil qilib qiling top toping chiqar chiqarib
ko'rsat ko'rsating gapir gapirib aytib qidir qidirdim tarixda tarixdan tarixim tarixga chatda chatlarda xabarda aniq
manba kontekst bilan uchun yoki ham faqat hamma hammasi barcha barchasi narsa narsalar narsalarni gap gaplar fikr
oxirgi so'nggi paytlarda paytda vaqtda kunda kunlarda haftada oyda yilda bugun kecha
что есть было писал писала писали про об моей моих мои моя истории история переписке чатах чате найди покажи
расскажи какие каких темах темы часто больше чаще последнее время последние дни дней неделю месяц год сделай вывод
выводы итог итоги анализ проанализируй мне сообщения сообщениях поиск искал смотрел читал телеграм ютуб инстаграм
упоминал упоминалось когда там моем
what have did write wrote written about regarding there anything find show tell history messages message chats chat
topics topic which most often lately recently recent last past days week weeks month months year years summarize
summary analyze analyse analysis conclusion insights uploaded searched watched talked posted mention mentioned ever
telegram instagram youtube been
var hakkında yazdım dedim konuştum aradım izledim geçmişim geçmişimde mesajlarım sohbetlerim hangi konu konular
konularda çok zamanlarda özetle analiz bana göster bul benim ilgili
""".split())
HQ_STOP_PREFIX = (
    "tarix", "mavzu", "xulosa", "chiqar", "tahlil", "haqid", "telegram", "instagram", "youtube", "yutub", "yozishm",
    "xabarl", "yuklan", "yuklag", "paytlar", "oxirgi", "so'ngg", "ko'rsat", "gapirib", "nimala", "qidirib", "chatlar",
    "xotiram", "qiziqish", "ulashg", "yozgan", "qidirgan", "ko'rgan", "o'qigan", "gaplashgan", "yozdi", "qidirdi", "ko'rdi",
)


@dataclass
class HQuery:
    mode: str  # "search" | "topics" | "summary"
    terms: list[str]
    phrase: str
    explicit: bool = False  # the user clearly refers to their own history (or names a platform)
    source: str | None = None
    kinds: tuple = ()
    days: int | None = None
    year: int | None = None
    recent: bool = False


def parse_hq_window(lower: str) -> tuple[int | None, int | None, bool, str]:
    """Time window words -> (days, year, recent, text with those words removed)."""
    days: int | None = None
    year: int | None = None
    recent = False
    text = lower

    def cut(m: re.Match) -> str:
        return text[:m.start()] + " " + text[m.end():]

    m = RE_HQ_NUM.search(text)
    if m:
        unit = m.group(2).lower()
        days = max(1, int(m.group(1)) * next((d for p, d in HQ_UNIT_DAYS if unit.startswith(p)), 1))
        text = cut(m)
    else:
        for pattern, span in ((RE_HQ_WEEK, 7), (RE_HQ_MONTH, 30), (RE_HQ_YEAR_REL, 365)):
            m = pattern.search(text)
            if m:
                days = span
                text = cut(m)
                break
    if days is None:
        m = RE_HQ_RECENT.search(text)
        if m:
            recent = True
            text = cut(m)
        m = RE_HQ_YEAR.search(text)
        if m:
            year = int(m.group(1))
            text = cut(m)
    return days, year, recent, text


def hq_terms(text: str) -> list[str]:
    out: list[str] = []
    for tok in re.findall(r"[^\W_]+(?:'[^\W_]+)*", text):
        base = re.sub(r"'(?:da|dan|ni|ga|ning)$", "", tok)
        if len(base) < 3 or base in out:
            continue
        if tok in HQ_STOP or base in HQ_STOP or tok in HIST_STOP or base in HIST_STOP or tok in FILLERS or base in FILLERS:
            continue
        if base.startswith(HQ_STOP_PREFIX):
            continue
        out.append(base)
    return out[:6]


def parse_history_query(clean: str, lower: str) -> HQuery | None:
    """Recognizes questions about the uploaded history. Returns None for everything else."""
    if len(lower.split()) > 40 or RE_HQ_HOWTO.search(lower):
        return None
    if wants_history_learning(lower) and RE_HQ_LEARN.search(lower):
        return None  # "tariximni o'rgan" is handled by the learning command
    platform = history_platform(lower)
    marker = bool(RE_HQ_OWN.search(lower))
    selfv = bool(RE_HQ_SELF.search(lower))
    topics_q = bool(RE_HQ_TOPICS.search(lower)) and (selfv or marker or bool(platform))
    summary_q = bool(RE_HQ_SUMMARY.search(lower)) and (marker or bool(platform))
    lookup_q = bool(RE_HQ_LOOKUP.search(lower))
    if not (topics_q or summary_q or lookup_q or marker):
        return None
    explicit = marker or bool(platform)
    days, year, recent, rest = parse_hq_window(lower)
    terms = hq_terms(rest)
    kinds: tuple = ()
    if topics_q:
        for pattern, ks in HQ_KIND_VERBS:
            if pattern.search(lower):
                kinds = ks
                break
    if topics_q:
        mode = "topics"
    elif summary_q:
        mode = "summary"
    elif terms:
        mode = "search"
    elif explicit:
        mode = "summary"  # "tarixim haqida nimalar bor?" with no subject -> overall picture
    else:
        return None
    return HQuery(
        mode=mode, terms=terms if mode == "search" else [], phrase=" ".join(terms), explicit=explicit,
        source=platform, kinds=kinds, days=days, year=year, recent=recent,
    )


# ---- retrieval helpers ----------------------------------------------------------------------
def hq_label(entry: "HEntry") -> str:
    return SOURCE_LABELS.get(entry.source, entry.source)


def hq_range(entries: list) -> str:
    dates = [e.when for e in entries if e.when]
    return f"{min(dates):%Y-%m-%d} — {max(dates):%Y-%m-%d}" if dates else ""


def hq_scope(entries: list, q: HQuery) -> tuple[list, str, int, datetime.datetime | None]:
    """Applies the time window. "Recent" is measured from the newest entry in the data, not from today,
    because an export may be months old. Returns (entries, period label, days used, window start)."""
    dated = [e for e in entries if e.when]
    if not dated or not (q.days or q.year or q.recent):
        return entries, hq_range(entries), 0, None
    anchor = max(e.when for e in dated)
    if q.year:
        return [e for e in dated if e.when.year == q.year], str(q.year), 0, None
    spans = [q.days] if q.days else [30, 90, 365]
    scoped: list = []
    start = anchor
    used = spans[-1]
    for i, days in enumerate(spans):
        start = anchor - datetime.timedelta(days=days)
        scoped = [e for e in dated if e.when >= start]
        used = days
        if i == len(spans) - 1 or len(scoped) >= HQ_MIN_RECENT:
            break
    return scoped, f"{start:%Y-%m-%d} — {anchor:%Y-%m-%d}", used, start


def hq_patterns(terms: list[str]) -> list[re.Pattern]:
    pats = []
    for term in terms:
        n = len(term)
        keep = n if n <= 4 else max(4, n - 3)  # crude stemming: "faloniga" still finds "faloni"
        pats.append(re.compile(r"(?<![^\W\d_])" + re.escape(term[:keep])))
    return pats


def hq_rank(entries: list, terms: list[str], allow_partial: bool = True) -> tuple[list, bool]:
    pats = hq_patterns(terms)
    n = len(pats)
    if not n:
        return [], False
    need = n if n <= 2 else -(-2 * n // 3)
    phrase = " ".join(terms) if n > 1 else ""
    floor = datetime.datetime.min
    scored = []
    for e in entries:
        got = sum(1 for p in pats if p.search(e.low))
        if got >= need:
            scored.append((got, 1 if phrase and phrase in e.low else 0, e.when or floor, e))
    partial = False
    if not scored and n >= 2 and allow_partial:
        for e in entries:
            got = sum(1 for p in pats if p.search(e.low))
            if got >= 1:
                scored.append((got, 0, e.when or floor, e))
        partial = bool(scored)
    scored.sort(key=lambda s: (s[0], s[1], s[2]), reverse=True)
    return [s[3] for s in scored], partial


def hq_top_terms(entries: list, limit: int = 10) -> list[tuple[str, int]]:
    words: Counter = Counter()
    pairs: Counter = Counter()
    for e in entries:
        tokens = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)*", e.text.lower())
        words.update({t for t in tokens if len(t) >= 4 and t not in HIST_STOP and t not in HQ_STOP})
        for a, b in zip(tokens, tokens[1:]):
            if len(a) >= 3 and len(b) >= 3 and not ({a, b} & HIST_STOP) and not ({a, b} & HQ_STOP):
                pairs[f"{a} {b}"] += 1
    floor = 2 if len(entries) >= 15 else 1
    result: list[tuple[str, int]] = []
    used: set[str] = set()
    for pair, count in pairs.most_common(20):
        if count >= max(3, floor) and len(result) < 4 and not (set(pair.split()) & used):
            result.append((pair, count))
            used.update(pair.split())
    for word, count in words.most_common(80):
        if len(result) >= limit:
            break
        if count >= floor and word not in used:
            result.append((word, count))
    result.sort(key=lambda x: -x[1])
    return result[:limit]


def hq_rising(now_entries: list, prev_entries: list) -> list[tuple[str, int, int]]:
    if not prev_entries:
        return []
    rising = []
    for term, count in hq_top_terms(now_entries, 25):
        if count < 3:
            continue
        before = sum(1 for e in prev_entries if term in e.low)
        if count > 2 * before:
            rising.append((term, count, before))
    rising.sort(key=lambda x: x[1] - x[2], reverse=True)
    return rising[:5]


def hq_line(index: int, e: "HEntry") -> str:
    where = f" | in: {e.channel}" if e.channel else ""
    return f"{index}. [{hq_label(e)} | {e.when:%Y-%m-%d %H:%M}{where} | {HQ_KIND_EN.get(e.kind, 'entry')}] {e.text[:200]}" if e.when \
        else f"{index}. [{hq_label(e)} | no date{where} | {HQ_KIND_EN.get(e.kind, 'entry')}] {e.text[:200]}"


def hq_match(e: "HEntry", lang: str) -> dict:
    kinds = HQ_KIND.get(lang, HQ_KIND["uz"])
    return {
        "src": hq_label(e),
        "date": f"{e.when:%Y-%m-%d %H:%M}" if e.when else "",
        "channel": e.channel,
        "kind": kinds.get(e.kind, kinds["other"]),
        "text": e.text,
    }


def hq_counts(entries: list) -> str:
    counts = Counter(hq_label(e) for e in entries)
    return ", ".join(f"{label} {n}" for label, n in counts.most_common())


def hq_card(q: HQuery, lang: str, found: bool, meta: str, matches: list | None = None,
            topics: list | None = None, rising: list | None = None) -> dict:
    return {
        "type": "history_search",
        "mode": q.mode,
        "found": found,
        "title": T("hq_card_title" if found else "hq_card_none", lang),
        "meta": meta,
        "terms": q.terms,
        "matches": [hq_match(e, lang) for e in (matches or [])],
        "topics": [{"t": t, "n": n} for t, n in (topics or [])],
        "rising": [{"t": t, "n": n} for t, n, _ in (rising or [])],
    }


def hq_ai(question: str, lang: str, evidence: str, session: list[dict] | None, api_key: str, fallback: str) -> str:
    """Natural-language answer grounded in the evidence. Falls back to the computed local reply."""
    ai = ask_gemini(question, lang, True, session, api_key, evidence[:7000])
    return ai.text or fallback


def history_query(
    q: HQuery, question: str, lang: str, use_memory: bool, session: list[dict] | None, api_key: str
) -> "Result":
    if not use_memory:
        return Result(T("learn_memory_off", lang), {"type": "open_history"}, remember=False)
    guide = {"type": "history_guide", "source": q.source or "all"}
    sources = MEMORY.sources(q.source)
    if not sources:
        key = "learn_none_src" if q.source else "learn_none"
        return Result(T(key, lang, src=SOURCE_LABELS.get(q.source or "", "")), guide, remember=False)
    entries = MEMORY.entries(q.source)
    if not entries:
        return Result(T("hq_reindex", lang), guide, remember=False)

    names = ", ".join(dict.fromkeys(SOURCE_LABELS[s["source"]] for s in sources))
    scoped, period, days_used, start = hq_scope(entries, q)
    meta = T("hq_meta", lang, src=names, n=str(len(scoped)))
    if period:
        meta += T("hq_period", lang, x=period)
    if MEMORY.legacy_sources(q.source):
        meta += T("hq_legacy", lang)
    widened = q.recent and not q.days and not q.year and days_used not in (0, 30)
    w_text = f" ({period})" if period else ""

    # ---- 1. search: "Faloni haqida nimalar bor?" ---------------------------------------------
    if q.mode == "search":
        hits, partial = hq_rank(scoped, q.terms)
        if not hits:
            outside, _ = hq_rank(entries, q.terms, allow_partial=False) if len(scoped) < len(entries) else ([], False)
            if outside:
                reply = T("hq_outside", lang, q=q.phrase, n=str(len(outside)), r=hq_range(outside))
            else:
                reply = T("hq_none", lang, q=q.phrase, n=str(len(scoped)), src=names, w=w_text)
            return Result(reply, hq_card(q, lang, False, meta))
        top = hits[:HQ_EVIDENCE_HITS]
        newest = max(top, key=lambda e: e.when or datetime.datetime.min)
        local = T(
            "hq_found_partial" if partial else "hq_found", lang, q=q.phrase, n=str(len(hits)), src=hq_counts(hits),
            d=f"{newest.when:%Y-%m-%d}" if newest.when else "-", t=shorten(newest.text, 90),
        )
        lines = [
            f"Question type: search for '{q.phrase}'",
            f"Searched {len(scoped)} stored entries from: {names}" + (f"; period {period}" if period else ""),
            f"Matches found: {len(hits)}" + (" (ONLY PARTIAL matches: not every search word appears)" if partial else ""),
            f"Matches by source: {hq_counts(hits)}",
        ]
        dates = [e.when for e in hits if e.when]
        if dates:
            lines.append(f"First match: {min(dates):%Y-%m-%d}; last match: {max(dates):%Y-%m-%d}")
        chans = Counter(e.channel for e in hits if e.channel).most_common(3)
        if chans:
            lines.append("Chats/channels with most matches: " + ", ".join(f"{c} ({n})" for c, n in chans))
        lines.append("Snippets (most relevant first):")
        lines += [hq_line(i, e) for i, e in enumerate(top, 1)]
        reply = hq_ai(question, lang, "\n".join(lines), session, api_key, local)
        return Result(reply, hq_card(q, lang, True, meta, matches=hits[:HQ_CARD_HITS]))

    # ---- 2. topics: "Oxirgi paytlarda qaysi mavzularda ko'p yozdim?" ---------------------------
    if q.mode == "topics":
        pool = ([e for e in scoped if e.kind in q.kinds] if q.kinds else scoped) or scoped
        topics = hq_top_terms(pool, 10)
        if not topics:
            return Result(T("hq_too_little", lang, n=str(len(pool)), w=w_text), hq_card(q, lang, False, meta))
        prev: list = []
        if start and days_used:
            lo = start - datetime.timedelta(days=days_used)
            prev = [e for e in entries if e.when and lo <= e.when < start and (not q.kinds or e.kind in q.kinds)]
        rising = hq_rising(pool, prev)
        local = T("hq_topics", lang, p=period or "-", n=str(len(pool)), src=names,
                  topics=", ".join(f"{t} ({n})" for t, n in topics[:6]))
        if rising:
            local += " " + T("hq_rising", lang, x=", ".join(t for t, _, _ in rising[:3]))
        if widened:
            local = T("hq_widened", lang, p=period) + " " + local
        samples: list = []
        lines = [
            "Question type: which topics the user wrote/searched/watched about most",
            f"Scope: {names}; period {period or 'whole history'}; {len(pool)} entries analysed (by source: {hq_counts(pool)})",
        ]
        if widened:
            lines.append(f"NOTE: there were few entries in the last 30 days, so the period was widened to {period}. Say so.")
        if q.kinds:
            lines.append("Entry type analysed: " + ", ".join(HQ_KIND_EN[k] for k in q.kinds))
        lines.append("Most frequent topics (exact counts of entries): " + ", ".join(f"{t} ({n})" for t, n in topics))
        if rising:
            lines.append("Topics rising vs the previous period of equal length (now vs before): "
                         + ", ".join(f"{t} ({n} vs {b})" for t, n, b in rising))
        lines.append("Example entries per topic:")
        for term, _ in topics[:6]:
            match = [e for e in pool if term in e.low]
            if match:
                ex = max(match, key=lambda e: e.when or datetime.datetime.min)
                samples.append(ex)
                lines.append(f"- {term}: " + hq_line(len(samples), ex))
        reply = hq_ai(question, lang, "\n".join(lines), session, api_key, local)
        return Result(reply, hq_card(q, lang, True, meta, matches=samples[:4], topics=topics, rising=rising))

    # ---- 3. summary: "Tariximdan xulosa chiqar" -------------------------------------------------
    pool = scoped
    if not pool:
        return Result(T("hq_too_little", lang, n="0", w=w_text), hq_card(q, lang, False, meta))
    topics = hq_top_terms(pool, 12)
    stats = analyse([HItem(e.text, e.kind, e.channel, e.when) for e in pool])
    prev = []
    if start and days_used:
        lo = start - datetime.timedelta(days=days_used)
        prev = [e for e in entries if e.when and lo <= e.when < start]
    rising = hq_rising(pool, prev)
    local = T("hq_summary", lang, src=hq_counts(pool) if len(set(hq_label(e) for e in pool)) > 1 else names, n=str(len(pool)), r=f" ({period})" if period else "",
              topics=", ".join(t for t, _ in topics[:6]) or "-")
    if stats["channels"]:
        local += " " + T("learn_ch", lang, x=", ".join(stats["channels"][:3]))
    if stats["active"]:
        local += " " + T("learn_active", lang, x=BUCKET_NAMES.get(lang, BUCKET_NAMES["uz"])[stats["active"]])
    if rising:
        local += " " + T("hq_rising", lang, x=", ".join(t for t, _, _ in rising[:3]))
    lines = [
        "Question type: overall analysis and conclusions about the user's history (interests, habits, changes)",
        f"Scope: {names}; period {period or 'unknown dates'}; {len(pool)} entries",
        "Per source (exact):",
    ]
    for label in dict.fromkeys(hq_label(e) for e in pool):
        items = [e for e in pool if hq_label(e) == label]
        own = sum(1 for e in items if e.kind == "message")
        lines.append(f"- {label}: {len(items)} entries" + (f", {own} written by the user" if own else "")
                     + (f", range {hq_range(items)}" if hq_range(items) else ""))
    if topics:
        lines.append("Most frequent topics (exact counts): " + ", ".join(f"{t} ({n})" for t, n in topics))
    if stats["channels"]:
        lines.append("Most frequent chats/channels/accounts: " + ", ".join(stats["channels"][:6]))
    if stats["searches"]:
        lines.append("Most repeated searches: " + ", ".join(stats["searches"][:5]))
    if stats["active"]:
        lines.append("Usually most active: " + BUCKET_NAMES["en"][stats["active"]])
    if rising:
        lines.append("Topics rising vs the previous period: " + ", ".join(f"{t} ({n} vs {b})" for t, n, b in rising))
    recent = sorted([e for e in pool if e.when], key=lambda e: e.when)[-6:] or pool[-6:]
    lines.append("Most recent entries:")
    lines += [hq_line(i, e) for i, e in enumerate(recent, 1)]
    reply = hq_ai(question, lang, "\n".join(lines), session, api_key, local)
    return Result(reply, hq_card(q, lang, True, meta, matches=recent[::-1][:4], topics=topics, rising=rising))


def history_query_command(
    clean: str, lower: str, lang: str, use_memory: bool, session: list[dict] | None, api_key: str
) -> "Result | None":
    q = parse_history_query(clean, lower)
    if q is None:
        return None
    # Without a clear reference to the uploaded history, only treat it as a history question when history exists
    # (otherwise "nima yozdim?" or "X haqida nimalar bor?" should reach the normal assistant).
    if not q.explicit and not (use_memory and MEMORY.sources()):
        return None
    return history_query(q, clean, lang, use_memory, session, api_key)


# --------------------------------------------------------------------------- #
# Reminders and daily plans (text / voice commands)
# --------------------------------------------------------------------------- #
REM_WORDS = {
    "today": {"uz": "bugun", "ru": "сегодня", "en": "today", "tr": "bugün"},
    "tomorrow": {"uz": "ertaga", "ru": "завтра", "en": "tomorrow", "tr": "yarın"},
}

REM_ADD_RES = rx(
    r"\beslat(?!ma)\w*(?:\s+(?:qo'y|qoy|ber)\w*)?",
    r"\beslatma\s+(?:qo'sh|qosh|qo'y|qoy|yarat|kirit)\w*",
    r"\brejaga?\s+(?:qo'sh|qosh|qo'y|qoy|yoz|kirit)\w*",
    r"\breja\s+(?:tuz|yarat)\w*",
    r"\brejalashtir\w*",
    r"\bнапомни\w*",
    r"\b(?:добавь|поставь|создай)\s+(?:напоминани\w*|в\s+план\w*|план\w*|задач\w*)",
    r"\bзапланируй\w*",
    r"\bremind(?!ers?\b)\w*(?:\s+me)?(?:\s+(?:to|about|that))?",
    r"\b(?:set|add|create)\s+(?:a\s+|an\s+)?(?:reminder|task|plan)\b",
    r"\badd\s+to\s+(?:my\s+)?(?:plan|plans|schedule)\b",
    r"\bhatırlat(?!ıcı)\w*",
    r"\bhatırlatıcı\s+(?:ekle|ayarla|kur)\w*",
    r"\banımsat\w*",
    r"\bplan\s+ekle\w*",
)
REM_LIST_RES = rx(
    r"\brejalar\w*|\brejam\b|\bkundalik\s+reja\w*|\bbugungi\s+reja\w*|\bvazifalarim\w*|\bfaol\s+eslatma\w*|\bkun\s+tartibi\w*",
    r"\bмои\s+(?:планы|напоминания|задачи)|\bпланы\s+на\b|\bчто\s+у\s+меня\s+на\s+сегодня|\bнапоминания\b",
    r"\bmy\s+(?:plans?|reminders?|agenda|tasks)\b|\btoday'?s\s+(?:plans?|agenda|tasks|reminders?)\b"
    r"|\bwhat(?:'s|\s+is)?\s+(?:on\s+)?my\s+(?:plan|plans|agenda|schedule)\b|\bwhat\s+do\s+i\s+have\s+(?:to\s+do\s+)?today\b"
    r"|\b(?:list|show)\s+(?:my\s+)?reminders\b",
    r"\bplanlar\w*|\bhatırlatıcılar\w*|\bbugün\s+ne\s+var\b|\bgündemim\b|\byapılacaklar\w*",
)
REM_TODAY_RE = re.compile(r"\bbugun\w*|\bсегодня\b|\btoday\b|\btoday's\b|\bbugün\w*", re.I)
REM_STRIP_RE = re.compile(r"\b(?:menga|iltimos|please|мне|пожалуйста|bana|lütfen)\b", re.I)
REM_STRAY = {"в", "на", "к", "on", "at", "to", "by", "da", "de", "ga", "dan", "и", "va", "and"}

MONTH_IDX = {name.lower(): i + 1 for names in MONTHS.values() for i, name in enumerate(names)}
MONTH_ALT = "|".join(sorted((re.escape(n) for n in MONTH_IDX), key=len, reverse=True))
RE_ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
RE_NUM_DATE = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
RE_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})\s*-?\s*(?:inchi\s+)?({MONTH_ALT})\w*", re.I)
RE_MONTH_DAY = re.compile(rf"\b({MONTH_ALT})\w*\s+(\d{{1,2}})\b", re.I)
REL_A = re.compile(r"\b(\d+)\s*(minut|daqiqa|dakika|dk|soat|saat|kun|gün|hafta)\w*\s+(?:keyin|sonra)\b", re.I)
REL_B = re.compile(r"\b(?:через|in)\s+(\d+)\s*(мин|час|ден|дн|нед|min|hour|hr|day|week)\w*", re.I)
WEEKDAY_RES = [
    (re.compile(r"\bdushanba\w*(?:\s+kuni)?|\bпонедельник\w*|\bmonday\b|\bpazartesi\w*", re.I), 0),
    (re.compile(r"\bseshanba\w*(?:\s+kuni)?|\bвторник\w*|\btuesday\b|\bsalı\b", re.I), 1),
    (re.compile(r"\bchorshanba\w*(?:\s+kuni)?|\bсред[ауы]\b|\bwednesday\b|\bçarşamba\w*", re.I), 2),
    (re.compile(r"\bpayshanba\w*(?:\s+kuni)?|\bчетверг\w*|\bthursday\b|\bperşembe\w*", re.I), 3),
    (re.compile(r"\bjuma\w*(?:\s+kuni)?|\bпятниц\w*|\bfriday\b|\bcuma(?!rtesi)\w*", re.I), 4),
    (re.compile(r"\bshanba\w*(?:\s+kuni)?|\bсуббот\w*|\bsaturday\b|\bcumartesi\w*", re.I), 5),
    (re.compile(r"\byakshanba\w*(?:\s+kuni)?|\bвоскресень\w*|\bsunday\b|\bpazar(?!tesi)\w*", re.I), 6),
]
DAYWORD_RES = [
    (re.compile(r"\bindinga\w*|\bertadan\s+keyin\b|\bпослезавтра\b|\bday\s+after\s+tomorrow\b|\böbür\s+gün\b", re.I), 2),
    (re.compile(r"\bertaga\w*|\bзавтра\b|\btomorrow\b|\byarın\b", re.I), 1),
    (re.compile(r"\bbugun\w*|\bсегодня\b|\btoday\b|\bbugün\w*", re.I), 0),
]
SUFFIX = r"(?:\s*'?(?:da|de|ta|te|ga)\b)?"
TIME_RES = [
    re.compile(r"(?:\b(?:soat|saat|в|at|к)\s*)?\b(\d{1,2}):(\d{2})\b\s*(am|pm)?" + SUFFIX, re.I),
    re.compile(r"\b(?:soat|saat|в|at)\s+(\d{1,2})[\s.:-](\d{2})\b\s*(am|pm)?" + SUFFIX, re.I),
    re.compile(r"\b(?:soat|saat|в|at|к)\s+(\d{1,2})\b(?!\s*[:.]\d)()\s*(am|pm)?" + SUFFIX, re.I),
    re.compile(r"\b(\d{1,2})()\s*(am|pm)\b", re.I),
]
PERIOD_RES = [
    ("pm", re.compile(r"\b(?:kechqurun\w*|kechki|kechasi|вечер\w*|evening|tonight|akşam\w*)\b", re.I)),
    ("night", re.compile(r"\b(?:tunda|tungi|ночью|ночи|night|gece\w*)\b", re.I)),
    ("am", re.compile(r"\b(?:ertalab\w*|erta\s+tong\w*|утром|утра|morning|sabah\w*)\b", re.I)),
    ("noon", re.compile(r"\b(?:tushda|tushlik\w*|kunduzi|днём|днем|дня|afternoon|öğle\w*)\b", re.I)),
]


def parse_schedule(text: str, now: datetime.datetime) -> tuple[str, datetime.datetime | None, bool]:
    """Pull a date/time out of free text. Returns (remaining text, due or None, has_clock_time)."""
    s = text
    today = now.date()

    def drop(m: re.Match) -> None:
        nonlocal s
        s = s[:m.start()] + " " + s[m.end():]

    date: datetime.date | None = None
    m = RE_ISO_DATE.search(s)
    if m:
        try:
            date = datetime.date(int(m[1]), int(m[2]), int(m[3]))
            drop(m)
        except ValueError:
            pass
    if date is None:
        m = RE_NUM_DATE.search(s)
        if m:
            try:
                year = int(m[3]) if m[3] else today.year
                year += 2000 if year < 100 else 0
                date = datetime.date(year, int(m[2]), int(m[1]))
                if not m[3] and date < today:
                    date = date.replace(year=year + 1)
                drop(m)
            except ValueError:
                date = None
    if date is None:
        for pattern, d_i, m_i in ((RE_DAY_MONTH, 1, 2), (RE_MONTH_DAY, 2, 1)):
            m = pattern.search(s)
            if not m:
                continue
            try:
                date = datetime.date(today.year, MONTH_IDX[m[m_i].lower()], int(m[d_i]))
                if date < today:
                    date = date.replace(year=today.year + 1)
                drop(m)
                break
            except (ValueError, KeyError):
                date = None

    # relative: "30 minutdan keyin", "через 2 часа", "in 3 days"
    delta: datetime.timedelta | None = None
    rel_days: int | None = None
    for pattern in (REL_A, REL_B):
        m = pattern.search(s)
        if not m:
            continue
        n, unit = int(m[1]), m[2].lower()
        if unit.startswith(("min", "daqiqa", "dakika", "dk", "мин")):
            delta = datetime.timedelta(minutes=n)
        elif unit.startswith(("soat", "saat", "час", "hour", "hr")):
            delta = datetime.timedelta(hours=n)
        elif unit.startswith(("hafta", "нед", "week")):
            rel_days = 7 * n
        else:
            rel_days = n
        drop(m)
        break

    weekday: int | None = None
    if date is None and delta is None and rel_days is None:
        for pattern, index in WEEKDAY_RES:
            m = pattern.search(s)
            if m:
                weekday = index
                drop(m)
                break
        if weekday is None:
            for pattern, offset in DAYWORD_RES:
                m = pattern.search(s)
                if m:
                    date = today + datetime.timedelta(days=offset)
                    drop(m)
                    break

    hour = minute = None
    meridiem = ""
    for pattern in TIME_RES:
        m = pattern.search(s)
        if not m:
            continue
        h, mi = int(m[1]), int(m[2] or 0)
        if 0 <= h <= 23 and 0 <= mi <= 59:
            hour, minute, meridiem = h, mi, (m[3] or "").lower()
            drop(m)
            break
    period = None
    for name, pattern in PERIOD_RES:
        m = pattern.search(s)
        if m:
            period = name
            drop(m)
            break
    if hour is not None:
        if meridiem == "pm" and hour < 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        elif period == "pm" and hour < 12:
            hour += 12
        elif period == "noon" and hour < 7:
            hour += 12
        elif period == "night":
            hour = 0 if hour == 12 else (hour + 12 if 6 <= hour < 12 else hour)
        elif period == "am" and hour == 12:
            hour = 0
    elif period:
        hour, minute = {"am": (8, 0), "noon": (14, 0), "pm": (19, 0), "night": (22, 0)}[period]
    has_time = hour is not None
    minute = minute or 0

    if delta is not None:
        return s, (now + delta).replace(second=0, microsecond=0), True
    if rel_days is not None:
        date = today + datetime.timedelta(days=rel_days)
    if weekday is not None:
        gap = (weekday - today.weekday()) % 7
        date = today + datetime.timedelta(days=gap)
        if gap == 0 and not (has_time and datetime.datetime.combine(date, datetime.time(hour, minute)) > now):
            date += datetime.timedelta(days=7)
    if date is None and has_time:
        due = datetime.datetime.combine(today, datetime.time(hour, minute))
        return s, (due if due > now else due + datetime.timedelta(days=1)), True
    if date is None:
        return s, None, False
    if not has_time:
        hour, minute = 9, 0
    return s, datetime.datetime.combine(date, datetime.time(hour, minute)), has_time


def tidy_reminder_text(text: str, lang: str) -> str:
    text = clean_fragment(text)
    text = re.sub(r"^(?:про|о|об|что)\s+", "", text, flags=re.I)
    words = text.split()
    while words and words[0].lower() in REM_STRAY:
        words.pop(0)
    while words and words[-1].lower() in REM_STRAY:
        words.pop()
    text = " ".join(words).strip(" \t:,;-\u2013\u2014.")
    if lang == "uz":
        text = re.sub(r"(?<=\w{3})ni$", "", text)  # "darsni eslat" -> "dars"
    return text[:300]


def reminder_label(lang: str, rem: dict, now: datetime.datetime | None = None) -> str:
    if not rem.get("due"):
        return ""
    now = now or datetime.datetime.now()
    due = datetime.datetime.fromisoformat(rem["due"])
    gap = (due.date() - now.date()).days
    if gap == 0:
        label = REM_WORDS["today"].get(lang, REM_WORDS["today"]["uz"])
    elif gap == 1:
        label = REM_WORDS["tomorrow"].get(lang, REM_WORDS["tomorrow"]["uz"])
    else:
        label = f"{due.day} {MONTHS.get(lang, MONTHS['uz'])[due.month - 1]}"
    return label + (f" {due:%H:%M}" if rem.get("has_time") else "")


def reminder_command(clean: str, lower: str, lang: str, use_memory: bool) -> "Result | None":
    if matches(REM_ADD_RES, lower):
        if not use_memory:
            return Result(T("memory_off", lang), remember=False)
        body = clean
        for pattern in REM_ADD_RES:
            body = pattern.sub(" ", body)
        body = REM_STRIP_RE.sub(" ", body)
        now = datetime.datetime.now().replace(second=0, microsecond=0)
        rest, due, has_time = parse_schedule(body, now)
        text = tidy_reminder_text(rest, lang)
        if not text:
            return Result(T("rem_ask", lang), remember=False)
        item = MEMORY.add_reminder(text, due.isoformat(timespec="minutes") if due else None, has_time)
        when = reminder_label(lang, item, now)
        reply = T("rem_saved_at", lang, x=text, w=when) if when else T("rem_saved", lang, x=text)
        return Result(reply, {"type": "reminder_added", "id": item["id"]})

    if len(lower.split()) <= 10 and matches(REM_LIST_RES, lower):
        if not use_memory:
            return Result(T("memory_off", lang), remember=False)
        now = datetime.datetime.now()
        today_only = bool(REM_TODAY_RE.search(lower))
        items = MEMORY.list_reminders(active_only=True)
        if today_only:
            items = [r for r in items if not r["due"] or datetime.datetime.fromisoformat(r["due"]).date() <= now.date()]
        key = "rem_list_today" if today_only else "rem_list"
        title = T(key, lang, x="").strip()
        if not items:
            empty = T("rem_empty_today" if today_only else "rem_empty", lang)
            return Result(empty, {"type": "reminders", "title": title, "items": []})
        payload = []
        spoken = []
        for index, r in enumerate(items, 1):
            when = reminder_label(lang, r, now)
            late = bool(r["due"]) and datetime.datetime.fromisoformat(r["due"]) <= now
            payload.append({"id": r["id"], "text": r["text"], "when": when, "late": late, "done": False})
            if index <= 8:
                spoken.append(f"{index}) {r['text']}" + (f", {when}" if when else "") + ".")
        return Result(T(key, lang, x=" ".join(spoken)), {"type": "reminders", "title": title, "items": payload})
    return None


# --------------------------------------------------------------------------- #
# Quick actions (macros): one name / one tap runs several steps
# --------------------------------------------------------------------------- #
RE_MACRO_LIST = rx(
    r"\btezkor\s+buyruq\w*|\bmakro\w*|\bquick\s+actions?\b|\bmacros?\b|\bбыстр\w+\s+команд\w*|\bмакрос\w*|\bhızlı\s+komut\w*",
)


def run_macro(macro: dict, lang: str) -> "Result":
    urls: list[str] = []
    says: list[str] = []
    failed: list[str] = []
    track: dict | None = None
    for step in macro["steps"]:
        kind, value = step["type"], step["value"]
        if kind == "url":
            if value not in urls:
                urls.append(value)
        elif kind == "app":
            if not open_desktop_app(value):
                failed.append(MACRO_APPS.get(value, value))
                if value == "telegram" and "https://web.telegram.org/" not in urls:
                    urls.append("https://web.telegram.org/")
        elif kind == "music" and track is None:
            try:
                track = search_music(value)
            except Exception as err:  # yt-dlp raises many kinds of errors; a macro must never crash
                log.warning("Macro music search failed for %r: %s", value, err)
                track = None
            if track is None:
                urls.append("https://www.youtube.com/results?search_query=" + urllib.parse.quote(value))
        elif kind == "say":
            says.append(value)
    reply = T("macro_run", lang, x=macro["name"])
    if says:
        reply += " " + " ".join(says)
    if failed:
        reply += " " + T("macro_fail", lang, x=", ".join(failed))
    return Result(reply, {"type": "macro", "name": macro["name"], "urls": urls, "track": track})


def macro_command(lower: str, lang: str) -> "Result | None":
    if len(lower.split()) > 8 or matches(REM_ADD_RES, lower):
        return None
    macros = MEMORY.list_macros()
    best: tuple[str, dict] | None = None
    for macro in macros:
        name = norm(macro["name"]).lower()
        if re.search(r"(?<!\w)" + re.escape(name) + r"\w*", lower) and (best is None or len(name) > len(best[0])):
            best = (name, macro)
    if best:
        return run_macro(best[1], lang)
    if matches(RE_MACRO_LIST, lower):
        if not macros:
            return Result(T("macro_empty", lang), remember=False)
        return Result(T("macro_list", lang, x=", ".join(m["name"] for m in macros)))
    return None


# --------------------------------------------------------------------------- #
# Phone calls: "do'stimga telefon qil", "Alisherga qo'ng'iroq qil", "+998901234567 ga telefon qil"
# The server only finds the number; the browser opens the phone's dialer through a tel: link.
# --------------------------------------------------------------------------- #
RE_CALL_STRONG = re.compile(
    r"\bqo'?ng'?iroq(?!lar)\w*|\btelefon\s+(?:qil|ur|chal)\w*|\bzvonok\w*|\bzvon\s+qil\w*"
    r"|\bпозвони\w*|\bпозвонить\b|\bзвонок\b|\bзвони\b|\bнабери\b|\bсделай\s+звонок",
    re.I,
)
RE_CALL_WEAK = re.compile(r"\bcall\b|\bphone\b|\bdial\b|\bring\b|\bara\b|\baramak\b|\barar\s+m[ıi]s[ıi]n\b", re.I)
RE_PHONE = re.compile(r"(?<![\w.])(\+?\d[\d\s\-().]{6,}\d)(?!\w)")
RE_CONTACTS_LIST = re.compile(
    r"\bkontaktlarim\w*|\bkontaktlar(?:\s+ro'yxati)?\b|\bmy\s+contacts\b|\bмои\s+контакты|\bконтакты\b|\bkişilerim\b|\brehberim\b",
    re.I,
)
CALL_STOP = set(
    "ga qa ka ni dan telefon qil qilib qiling ber bering menga iltimos please a to the me call phone dial ring ara aramak "
    "arar mısın misin bana lütfen позвони позвонить мне пожалуйста по звонок сделай звони набери номер raqam raqamiga "
    "raqami raqamga nomer number".split()
)
# the same relative can be called "do'stim", "друг", "friend" ... in any language
ALIAS_GROUPS = (
    {"do'stim", "do'st", "dostim", "друг", "подруга", "friend", "arkadaş", "arkadaşım"},
    {"onam", "ona", "oyim", "мама", "mom", "mother", "anne", "annem"},
    {"dadam", "otam", "ota", "папа", "отец", "dad", "father", "baba", "babam"},
    {"akam", "aka", "брат", "brother", "abim", "ağabey"},
    {"ukam", "uka", "kardeşim"},
    {"opam", "opa", "сестра", "sister", "ablam", "abla"},
    {"xotinim", "rafiqam", "жена", "wife", "karım", "eşim"},
    {"erim", "муж", "husband"},
    {"boshliq", "boshlig'im", "начальник", "босс", "boss", "müdür"},
)


def fmt_phone(phone: str) -> str:
    m = re.fullmatch(r"\+998(\d{2})(\d{3})(\d{2})(\d{2})", phone)
    return f"+998 {m[1]} {m[2]} {m[3]} {m[4]}" if m else phone


def _alias_forms(alias: str) -> set[str]:
    form = norm(alias).lower().strip()
    forms = {form}
    for group in ALIAS_GROUPS:
        if form in group:
            forms |= group
    return {f for f in forms if f}


def _word_hit(text: str, form: str) -> bool:
    """Whole-word match that tolerates endings ("do'stimga", "Alisherni"); short forms only allow common endings."""
    if len(form) >= 5:
        pattern = r"(?<![^\W\d_])" + re.escape(form)
    else:
        pattern = (r"(?<![^\W\d_])" + re.escape(form)
                   + r"(?:'?(?:ga|ka|qa|ni|dan|ning|da)|а|у|е|ом|ы|и|ю|я)?(?![^\W\d_])")
    return re.search(pattern, text) is not None


def find_contacts(lower: str, contacts: list[dict]) -> list[dict]:
    """Saved contacts that the sentence points to, by name or nickname/role. Only the best matches are returned."""
    best = 0
    found: list[dict] = []
    for c in contacts:
        name = norm(c["name"]).lower().strip()
        score = 0
        if name and _word_hit(lower, name):
            score = 3
        if score < 3:
            for alias in str(c.get("alias", "")).split(","):
                if any(_word_hit(lower, f) for f in _alias_forms(alias)):
                    score = 3
                    break
        if score < 3 and any(len(t) >= 3 and _word_hit(lower, t) for t in re.findall(r"[^\W_]+(?:'[^\W_]+)*", name)):
            score = 2  # first name or surname only
        if score >= 2 and score >= best:
            if score > best:
                found = []
            best = score
            found.append(c)
    return found


def call_guess(lower: str) -> str:
    """The name the user probably meant, for the "no such contact" reply."""
    words: list[str] = []
    for tok in re.findall(r"[^\W_]+(?:'[^\W_]+)*", lower):
        base = re.sub(r"'(?:ga|ka|qa|ni|dan)$", "", tok)
        if tok in CALL_STOP or base in CALL_STOP or tok.isdigit():
            continue
        if RE_CALL_STRONG.fullmatch(tok) or RE_CALL_WEAK.fullmatch(tok):
            continue
        if len(base) > 4:
            base = re.sub(r"(?:ga|ka|qa)$", "", base)
        words.append(base)
    return " ".join(w[:1].upper() + w[1:] for w in words)[:40].strip()


def call_result(lang: str, phone: str, contact: dict | None) -> "Result":
    if contact:
        reply = T("call_go", lang, x=contact["name"])
        action = {"type": "call", "name": contact["name"], "alias": contact.get("alias", ""), "phone": phone}
    else:
        reply = T("call_go_num", lang, x=fmt_phone(phone))
        action = {"type": "call", "name": "", "alias": "", "phone": phone}
    return Result(reply, action)


def call_command(clean: str, lower: str, lang: str) -> "Result | None":
    words = len(lower.split())
    if words <= 5 and RE_CONTACTS_LIST.search(lower) and not RE_CALL_STRONG.search(lower):
        contacts = MEMORY.list_contacts()
        if not contacts:
            return Result(T("contacts_empty", lang), {"type": "open_contacts"}, remember=False)
        names = ", ".join(c["name"] for c in contacts[:8])
        return Result(T("contacts_list", lang, x=names), {"type": "open_contacts"})
    if words > 12:
        return None
    strong = bool(RE_CALL_STRONG.search(lower))
    if not (strong or RE_CALL_WEAK.search(lower)):
        return None
    contacts = MEMORY.list_contacts()

    # 1. a phone number in the sentence
    bad = ""
    match = RE_PHONE.search(clean)
    if match:
        phone = clean_phone(match.group(1))
        if phone:
            known = next((c for c in contacts if c["phone"] == phone), None)
            return call_result(lang, phone, known)
        if len(re.sub(r"\D", "", match.group(1))) >= 6:
            bad = match.group(1).strip()

    # 2. a saved contact, by name or nickname/role ("do'stim", "onam", ...)
    found = find_contacts(lower, contacts)
    if len(found) == 1:
        return call_result(lang, found[0]["phone"], found[0])
    if len(found) > 1:
        options = [{"name": c["name"], "alias": c.get("alias", ""), "phone": c["phone"]} for c in found[:6]]
        return Result(T("call_multi", lang, x=", ".join(o["name"] for o in options)),
                      {"type": "call_pick", "options": options})

    # 3. nothing usable: ask for the number or offer to save a contact
    if not strong:
        return None  # "call ..." in English is only a call request when it points at a contact or a number
    if bad:
        return Result(T("call_bad_number", lang, x=bad), remember=False)
    guess = call_guess(lower)
    if not guess:
        return Result(T("call_ask", lang), remember=False)
    return Result(T("call_unknown", lang, x=guess), {"type": "call_add", "name": guess}, remember=False)


def run_command(
    text: str, lang: str, use_memory: bool = True, session: list[dict] | None = None, api_key: str = ""
) -> Result:
    clean = norm(text).strip()
    lower = clean.lower()
    short = len(lower.split()) <= 8
    question = "?" in clean

    # 0a. Quick actions (macros) by name
    macro = macro_command(lower, lang)
    if macro is not None:
        return macro

    # 0. Reminders and daily plans
    rem = reminder_command(clean, lower, lang, use_memory)
    if rem is not None:
        return rem

    # 0b. Phone calls by contact name, nickname/role or number
    call = call_command(clean, lower, lang)
    if call is not None:
        return call

    # 1. Explicit "remember that ..." commands -> profile facts
    if not question:
        match = RE_REMEMBER.search(clean)
        if match:
            fact = clean_fragment(clean[:match.start()] + " " + clean[match.end():])
            if fact and not use_memory:
                return Result(T("memory_off", lang), remember=False)
            if fact:
                MEMORY.add_fact(fact)
                return Result(T("fact_saved", lang, x=fact))

    # 1a. Smart search and analysis over the uploaded history (Telegram / Instagram / YouTube / text)
    hist = history_query_command(clean, lower, lang, use_memory, session, api_key)
    if hist is not None:
        return hist

    # 1b. "Learn my history" (Telegram / Instagram / YouTube export files)
    if wants_history_learning(lower):
        return learn_history(lower, lang, use_memory)

    # 2. Silent learning (name, favorite topics)
    name = learn_profile(clean) if use_memory else None
    if name and short:
        return Result(T("name_saved", lang, x=name))

    # 3. Time and date
    if short and not re.search(r"\d", lower):
        want_time, want_date = matches(TIME_RES, lower), matches(DATE_RES, lower)
        if want_time or want_date:
            now = datetime.datetime.now()
            parts = []
            if want_time:
                parts.append(T("time", lang, t=now.strftime("%H:%M")))
            if want_date:
                parts.append(T("date", lang, d=fmt_date(lang, now.date())))
            return Result(" ".join(parts))

    # 3b. Stop the music
    if RE_STOP_MUSIC.search(lower) and (RE_MUSIC_NOUN.search(lower) or RE_STOP_STRONG.match(lower)):
        return Result(T("music_stopped", lang), {"type": "stop_music"})

    # 3c. Play music (real YouTube search, filtered)
    if len(lower.split()) <= 14 and wants_music(lower):
        query = music_query(lower, lang)
        try:
            track = search_music(query)
        except Exception as err:  # yt-dlp raises many different errors; never break the chat
            log.warning("Music search failed for %r: %s", query, err)
            track = None
        if track:
            return Result(
                T("music_playing", lang, t=shorten(track["title"])),
                {"type": "play_music", **track},
            )
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
        return Result(T("music_fail", lang), {"type": "open_url", "url": url})

    if short:
        # 4. Desktop apps
        for key, label, pattern in APPS:
            if pattern.search(lower):
                ok = open_desktop_app(key)
                return Result(T("app_ok" if ok else "app_fail", lang, app=label))

        # 5. Telegram: desktop app first, web as fallback
        if RE_TELEGRAM.search(lower):
            web_only = bool(re.search(r"\bweb\b|веб", lower))
            if not web_only and open_desktop_app("telegram"):
                return Result(T("app_ok", lang, app="Telegram"))
            return Result(
                T("opening", lang, site="Telegram Web"),
                {"type": "open_url", "url": "https://web.telegram.org/"},
            )

        # 6. Web shortcuts
        for label, pattern, url in SITES:
            if pattern.search(lower):
                return Result(T("opening", lang, site=label), {"type": "open_url", "url": url})

    # 7. YouTube (direct or search)
    if short and RE_YOUTUBE.search(lower):
        query = extract_query(lower)
        if query:
            url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
            return Result(T("yt_search", lang, q=query), {"type": "open_url", "url": url})
        return Result(T("opening", lang, site="YouTube"), {"type": "open_url", "url": "https://www.youtube.com/"})

    # 8. Google search
    if short and RE_SEARCH.search(lower):
        query = extract_query(lower)
        if query:
            url = "https://www.google.com/search?q=" + urllib.parse.quote(query)
            return Result(T("g_search", lang, q=query), {"type": "open_url", "url": url})

    # 9. Notes
    match = RE_NOTE_ADD.search(clean)
    if match:
        note = clean_fragment(clean[:match.start()] + " " + clean[match.end():])
        if note and not use_memory:
            return Result(T("memory_off", lang), remember=False)
        if note:
            MEMORY.add_note(note)
            return Result(T("note_saved", lang, x=note))
    if short and RE_NOTES_LIST.search(lower):
        if not use_memory:
            return Result(T("memory_off", lang), remember=False)
        notes = MEMORY.recent_notes(5)
        if not notes:
            return Result(T("notes_empty", lang), remember=False)
        return Result(T("notes_list", lang, x="; ".join(notes)))

    # 10. Everything else goes to Gemini
    ai = ask_gemini(clean, lang, use_memory, session, api_key)
    if ai.text:
        return Result(ai.text)
    return ai_failure(ai, lang)


# --------------------------------------------------------------------------- #
# Voice (edge-tts)
# --------------------------------------------------------------------------- #
def cleanup_audio(max_files: int = 40) -> None:
    try:
        files = sorted(AUDIO_DIR.glob("reply_*.mp3"), key=lambda p: p.stat().st_mtime)
        for old in files[:-max_files]:
            old.unlink(missing_ok=True)
    except OSError:
        pass


async def synthesize(text: str, lang: str) -> str | None:
    cleanup_audio()
    filename = f"reply_{uuid.uuid4().hex}.mp3"
    try:
        await edge_tts.Communicate(text, VOICES.get(lang, VOICES[DEFAULT_LANG])).save(str(AUDIO_DIR / filename))
    except Exception as err:  # network problems must not break the text reply
        log.warning("edge-tts failed: %s", err)
        return None
    return f"/api/audio/{filename}"


# --------------------------------------------------------------------------- #
# PWA icons (generated once, no image libraries needed)
# --------------------------------------------------------------------------- #
def make_icon_png(size: int) -> bytes:
    bg, ring, core = (12, 18, 38), (255, 179, 71), (108, 199, 255)
    center = (size - 1) / 2
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            d = math.hypot(x - center, y - center) / size
            if 0.27 <= d <= 0.31:
                px = ring
            elif d < 0.18:
                glow = (1 - d / 0.18) ** 1.5
                px = tuple(int(bg[i] + (core[i] - bg[i]) * glow) for i in range(3))
            else:
                px = bg
            rows.extend(px)

    def chunk(tag: bytes, body: bytes) -> bytes:
        crc = zlib.crc32(tag + body) & 0xFFFFFFFF
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", crc)

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b"")


# Brand files that must live in the frontend folder (see LOGO_FILES below).
# If the real logo-based icons are missing, simple generated icons are used as a fallback
# so the PWA never breaks.
def ensure_icons() -> None:
    for size in (192, 512):
        path = FRONTEND_DIR / f"icon-{size}.png"
        if not path.exists():
            path.write_bytes(make_icon_png(size))
            log.warning("%s topilmadi - oddiy zaxira ikonka yaratildi. Yangi logotip fayllarini frontend/ papkasiga qo'ying.", path.name)
    for size in (32, 180):
        path = FRONTEND_DIR / f"icon-{size}.png"
        if not path.exists():
            path.write_bytes(make_icon_png(size))
    for name in ("logo.jpg", "logo-mark.jpg", "logo-mark-96.png"):
        if not (FRONTEND_DIR / name).exists():
            log.warning("Logotip fayli topilmadi: frontend/%s", name)


# --------------------------------------------------------------------------- #
# FastAPI app
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(_: FastAPI):
    ensure_icons()
    yield


app = FastAPI(title="JARVIS Backend", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SessionTurn(BaseModel):
    user: str = Field(max_length=4000)
    jarvis: str = Field(max_length=4000)


class CommandRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    lang: str = "auto"
    memory: bool = True  # False = the user has not allowed JARVIS to store anything
    session: list[SessionTurn] = Field(default_factory=list, max_length=8)
    api_key: str = Field(default="", max_length=300)  # the user's personal Gemini key (optional, never stored)


class KeyCheckIn(BaseModel):
    api_key: str = Field(min_length=1, max_length=300)


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class KnowledgeIn(BaseModel):
    title: str = Field(default="Untitled", max_length=120)
    text: str = Field(min_length=1, max_length=300_000)


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    favorite_topics: list[str] | None = None
    preferences: dict[str, str] | None = None


class ReminderIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    due: str | None = Field(default=None, max_length=40)  # "YYYY-MM-DDTHH:MM" (local time) or empty
    has_time: bool = True


class ReminderDoneIn(BaseModel):
    done: bool = True


class ContactIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    alias: str = Field(default="", max_length=80)  # nickname or role, e.g. "do'stim, Alisher aka"
    phone: str = Field(min_length=3, max_length=40)


class MacroStepIn(BaseModel):
    type: str = Field(max_length=10)
    value: str = Field(max_length=500)


class MacroIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    steps: list[MacroStepIn] = Field(min_length=1, max_length=10)


def not_found(err: IndexError) -> HTTPException:
    return HTTPException(status_code=404, detail="Item not found")


# ---- main assistant endpoint ------------------------------------------------
@app.post("/api/command")
async def handle_command(req: CommandRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Empty command")
    lang = detect_lang(text, req.lang)
    session = [turn.model_dump() for turn in req.session]
    result = await asyncio.to_thread(run_command, text, lang, req.memory, session, req.api_key)
    reply = tidy_reply(result.reply) or "..."
    if result.remember and req.memory:
        await asyncio.to_thread(MEMORY.add_history, norm(text), reply, lang)
    audio_url = await synthesize(reply, lang)
    return JSONResponse(
        {"reply": reply, "lang": lang, "action": result.action, "audio_url": audio_url}
    )


@app.get("/api/audio/{filename}")
async def get_audio(filename: str):
    if not re.fullmatch(r"reply_[0-9a-f]{32}\.mp3", filename):
        raise HTTPException(status_code=404, detail="Audio not found")
    path = AUDIO_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio not found")
    return FileResponse(path, media_type="audio/mpeg")


@app.get("/api/health")
async def health():
    load_dotenv(ENV_PATH, override=True)
    return {
        "ok": True,
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "music_ready": importlib.util.find_spec("yt_dlp") is not None,
        "lan_ip": get_lan_ip(),
        "port": PORT,
        "voices": VOICES,
    }


@app.post("/api/gemini/check")
async def gemini_check(body: KeyCheckIn):
    """Lets the Settings panel verify a personal key before saving it. The key is not stored or logged."""
    status = await asyncio.to_thread(check_gemini_key, body.api_key)
    return {"status": status}


@app.get("/api/models")
async def models():
    """Diagnostics: which Gemini models can this API key use?"""
    load_dotenv(ENV_PATH, override=True)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="GEMINI_API_KEY is not set")
    available = await asyncio.to_thread(list_gemini_models, api_key)
    return {"configured": list(GEMINI_MODELS), "available": available}


# ---- memory endpoints -------------------------------------------------------
@app.get("/api/memory")
async def get_memory():
    return MEMORY.snapshot()


@app.post("/api/memory/fact")
async def add_fact(body: TextIn):
    added = await asyncio.to_thread(MEMORY.add_fact, body.text)
    return {"added": added, **MEMORY.snapshot(0)}


@app.delete("/api/memory/fact/{index}")
async def delete_fact(index: int):
    try:
        await asyncio.to_thread(MEMORY.delete_fact, index)
    except IndexError as err:
        raise not_found(err)
    return MEMORY.snapshot(0)


@app.post("/api/memory/profile")
async def update_profile(body: ProfileIn):
    await asyncio.to_thread(MEMORY.update_profile, body.name, body.favorite_topics, body.preferences)
    return MEMORY.snapshot(0)


@app.post("/api/memory/note")
async def add_note(body: TextIn):
    await asyncio.to_thread(MEMORY.add_note, body.text)
    return MEMORY.snapshot(0)


@app.delete("/api/memory/note/{index}")
async def delete_note(index: int):
    try:
        await asyncio.to_thread(MEMORY.delete_note, index)
    except IndexError as err:
        raise not_found(err)
    return MEMORY.snapshot(0)


@app.post("/api/memory/knowledge")
async def add_knowledge(body: KnowledgeIn):
    await asyncio.to_thread(MEMORY.add_knowledge, body.title, body.text)
    return MEMORY.snapshot(0)


@app.delete("/api/memory/knowledge/{index}")
async def delete_knowledge(index: int):
    try:
        await asyncio.to_thread(MEMORY.delete_knowledge, index)
    except IndexError as err:
        raise not_found(err)
    return MEMORY.snapshot(0)


@app.delete("/api/memory")
async def reset_memory():
    """Erase everything JARVIS has stored (profile, notes, knowledge, history)."""
    await asyncio.to_thread(MEMORY.reset)
    return MEMORY.snapshot(0)


@app.delete("/api/memory/history")
async def clear_history():
    await asyncio.to_thread(MEMORY.clear_history)
    return MEMORY.snapshot(0)


# ---- reminders / daily plans endpoints ---------------------------------------
def reminders_view(extra: dict | None = None) -> dict:
    return {"reminders": MEMORY.list_reminders(), "now": now_iso(), **(extra or {})}


@app.get("/api/reminders")
async def get_reminders():
    return await asyncio.to_thread(reminders_view)


@app.post("/api/reminders")
async def add_reminder(body: ReminderIn):
    due = None
    if body.due and body.due.strip():
        try:
            parsed = datetime.datetime.fromisoformat(body.due.strip())
        except ValueError:
            raise HTTPException(status_code=400, detail="Vaqt formati noto'g'ri")
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone().replace(tzinfo=None)
        due = parsed.isoformat(timespec="minutes")
    item = await asyncio.to_thread(MEMORY.add_reminder, body.text, due, body.has_time)
    return await asyncio.to_thread(reminders_view, {"added": item})


@app.post("/api/reminders/clear-done")
async def clear_done_reminders():
    removed = await asyncio.to_thread(MEMORY.clear_done_reminders)
    return await asyncio.to_thread(reminders_view, {"removed": removed})


@app.post("/api/reminders/{rid}/done")
async def mark_reminder_done(rid: str, body: ReminderDoneIn | None = None):
    try:
        await asyncio.to_thread(MEMORY.set_reminder_done, rid, True if body is None else body.done)
    except IndexError as err:
        raise not_found(err)
    return await asyncio.to_thread(reminders_view)


@app.delete("/api/reminders/{rid}")
async def delete_reminder(rid: str):
    try:
        await asyncio.to_thread(MEMORY.delete_reminder, rid)
    except IndexError as err:
        raise not_found(err)
    return await asyncio.to_thread(reminders_view)


# ---- quick actions (macros) endpoints -----------------------------------------
@app.get("/api/macros")
async def get_macros():
    return {"macros": await asyncio.to_thread(MEMORY.list_macros)}


@app.post("/api/macros")
async def add_macro(body: MacroIn):
    macro = await asyncio.to_thread(MEMORY.add_macro, body.name, [st.model_dump() for st in body.steps])
    if macro is None:
        raise HTTPException(
            status_code=400,
            detail="Tezkor buyruq saqlanmadi: nomi va kamida bitta to'g'ri qadam kerak (sayt havolasi http(s) bilan, "
                   "ilova ro'yxatdan) yoki 30 ta limitga yetilgan.",
        )
    return {"added": macro, "macros": await asyncio.to_thread(MEMORY.list_macros)}


@app.delete("/api/macros/{mid}")
async def delete_macro(mid: str):
    try:
        await asyncio.to_thread(MEMORY.delete_macro, mid)
    except IndexError as err:
        raise not_found(err)
    return {"macros": await asyncio.to_thread(MEMORY.list_macros)}


# ---- contacts (phone calls) endpoints --------------------------------------------
@app.get("/api/contacts")
async def get_contacts():
    return {"contacts": await asyncio.to_thread(MEMORY.list_contacts)}


@app.post("/api/contacts")
async def add_contact(body: ContactIn):
    contact = await asyncio.to_thread(MEMORY.add_contact, body.name, body.alias, body.phone)
    if contact is None:
        raise HTTPException(
            status_code=400,
            detail="Kontakt saqlanmadi: ism va to'g'ri telefon raqami kerak (masalan: +998901234567) "
                   "yoki 300 ta limitga yetilgan.",
        )
    return {"added": contact, "contacts": await asyncio.to_thread(MEMORY.list_contacts)}


@app.delete("/api/contacts/{cid}")
async def delete_contact(cid: str):
    try:
        await asyncio.to_thread(MEMORY.delete_contact, cid)
    except IndexError as err:
        raise not_found(err)
    return {"contacts": await asyncio.to_thread(MEMORY.list_contacts)}


# ---- history file upload ----------------------------------------------------
@app.post("/api/memory/upload")
async def upload_history(request: Request, filename: str = "history.json", source: str = "auto"):
    """Raw file body (no multipart dependency). .json .html .txt .csv or a .zip export."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Fayl juda katta (200 MB gacha).")
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Fayl bo'sh.")
    if len(body) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Fayl juda katta (200 MB gacha).")
    hint = source if source in SOURCE_LABELS else "auto"
    name = Path(filename.replace("\\", "/")).name[:120] or "history"
    try:
        result = await asyncio.to_thread(ingest_history, name, body, hint)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    if not result["files"]:
        raise HTTPException(
            status_code=422,
            detail="Fayldan foydali ma'lumot topilmadi. Telegram uchun result.json, Instagram/YouTube uchun JSON "
                   "formatdagi ZIP yoki fayl yuklang.",
        )
    return {"ok": True, **result}


@app.delete("/api/memory/source/{sid}")
async def delete_source(sid: str):
    try:
        await asyncio.to_thread(MEMORY.delete_source, sid)
    except IndexError as err:
        raise not_found(err)
    return MEMORY.snapshot(0)


# ---- INSTALL: downloadable project package ---------------------------------
# The ZIP is built from an ALLOW-LIST (not a block-list): only source code and public assets are
# packed. .env, jarvis_memory.json, API keys, logs, caches and virtual environments never get in.
PROJECT_ROOT = BASE_DIR.parent
DL_ZIP_NAME = "jarvis-app.zip"
DL_ALLOWED_EXT = {".py", ".html", ".js", ".css", ".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".bat", ".cmd", ".sh", ".ps1"}
DL_ALLOWED_NAMES = {"manifest.json", "requirements.txt", "readme.md", "readme.txt"}  # ambiguous types: by exact name only
DL_SKIP_DIRS = {"venv", "env", "__pycache__", "node_modules", "site-packages", "dist", "build",
                "jarvis_audio", "logs", "backup", "backups", "uploads", "data", "cache"}
DL_SECRET_RE = re.compile(
    r"(^\.env|secret|token|credential|passw|api[_-]?key|private|id_rsa|memory|"
    r"\.pem$|\.key$|\.crt$|\.pfx$|\.p12$|\.log$|\.db$|\.sqlite3?$)",
    re.I,
)
DL_MAX_FILE = 25 * 1024 * 1024
DL_MAX_TOTAL = 120 * 1024 * 1024
DL_MAX_FILES = 1500

DL_REQUIREMENTS = (
    "fastapi\n"
    "uvicorn[standard]\n"
    "edge-tts\n"
    "python-dotenv\n"
    "langdetect\n"
    "pydantic\n"
    "yt-dlp\n"
)

DL_ENV_EXAMPLE = (
    "# J.A.R.V.I.S sozlamalari. Bu faylni .env nomi bilan nusxalang va kalitni kiriting.\n"
    "# Kalitni https://aistudio.google.com/apikey sahifasidan bepul olasiz.\n"
    "GEMINI_API_KEY=\n"
    "# JARVIS_HOST=0.0.0.0\n"
    "# JARVIS_PORT=8000\n"
    "# HTTPS uchun (telefonda to'liq PWA o'rnatish): sertifikat fayllari yo'li\n"
    "# JARVIS_SSL_CERT=\n"
    "# JARVIS_SSL_KEY=\n"
)

DL_README = """J.A.R.V.I.S - o'rnatish qo'llanmasi
====================================

Papka tuzilmasi
  jarvis-app/
    backend/    main.py, requirements.txt, .env.example
    frontend/   index.html, manifest.json, sw.js, logotip va ikonkalar

1) Python 3.10 yoki yangisini o'rnating (https://www.python.org/downloads/).
   Windows'da o'rnatishda "Add Python to PATH" katagini belgilang.

2) Backend papkasida kutubxonalarni o'rnating:
     cd backend
     python -m venv venv
     venv\\Scripts\\activate          (Mac/Linux: source venv/bin/activate)
     pip install -r requirements.txt

3) Gemini kalitini ulang:
     .env.example faylini .env nomi bilan nusxalang va GEMINI_API_KEY= dan keyin kalitni yozing.
     Yoki kalitsiz ishga tushirib, ilovaning Settings bo'limida o'z kalitingizni kiriting.

4) Ishga tushiring:
     python main.py
   Noutbukda:  http://localhost:8000
   Telefonda:  terminalda chiqqan "Phone" manzilini oching (bir xil Wi-Fi).

5) Ilovani qurilmaga o'rnatish (PWA):
   - Chap menyudagi "Install" bo'limini oching va "Ilovani hozir o'rnatish" tugmasini bosing.
   - Brauzerlar PWA'ni faqat HTTPS yoki localhost orqali o'rnatadi. Telefonda oddiy http bo'lsa,
     JARVIS_SSL_CERT va JARVIS_SSL_KEY orqali HTTPS yoqing.
   - iPhone/iPad: Safari -> Ulashish -> "Bosh ekranga qo'shish".
   - Android: Chrome -> uch nuqta menyusi -> "Ilovani o'rnatish".
   - Windows/Mac: Chrome yoki Edge manzil satridagi o'rnatish belgisi.

Xavfsizlik
  Bu ZIP ichiga .env, jarvis_memory.json (suhbat va xotira), API kalitlar, loglar,
  kesh va virtual muhit KIRMAGAN. Ularni ulashmang.
"""


def _dl_skip_dir(path: Path) -> bool:
    name = path.name.lower()
    return (
        path.is_symlink()
        or name.startswith(".")
        or name in DL_SKIP_DIRS
        or bool(DL_SECRET_RE.search(name))
        or (path / "pyvenv.cfg").exists()  # any virtual environment
    )


def _dl_file_ok(path: Path) -> bool:
    name = path.name.lower()
    if path.is_symlink() or not path.is_file() or DL_SECRET_RE.search(name):
        return False
    if name not in DL_ALLOWED_NAMES and path.suffix.lower() not in DL_ALLOWED_EXT:
        return False
    try:
        return path.stat().st_size <= DL_MAX_FILE
    except OSError:
        return False


def collect_project_files() -> list[tuple[Path, str]]:
    """(real path, path inside the zip) for every file that is safe to share."""
    root = PROJECT_ROOT.resolve()
    found: dict[str, Path] = {}
    total = 0

    def take(path: Path) -> None:
        nonlocal total
        try:
            real = path.resolve()
            arc = real.relative_to(root).as_posix()
        except (OSError, ValueError):
            return  # outside the project: never include
        if arc in found or len(found) >= DL_MAX_FILES or not _dl_file_ok(path):
            return
        size = path.stat().st_size
        if total + size > DL_MAX_TOTAL:
            return
        total += size
        found[arc] = path

    for entry in sorted(root.iterdir()):  # top level: launcher scripts / readme only
        if entry.is_file():
            take(entry)
    for top in (BASE_DIR, FRONTEND_DIR):
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            here = Path(dirpath)
            dirnames[:] = sorted(d for d in dirnames if not _dl_skip_dir(here / d))
            for fname in sorted(filenames):
                take(here / fname)
    return [(p, "jarvis-app/" + arc) for arc, p in sorted(found.items())]


def build_project_zip() -> tuple[bytes, int]:
    files = collect_project_files()
    names = {arc for _, arc in files}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path, arc in files:
            zf.write(path, arc)
        extras = {
            "jarvis-app/README.txt": DL_README,
            "jarvis-app/backend/.env.example": DL_ENV_EXAMPLE,
        }
        if "jarvis-app/backend/requirements.txt" not in names:
            extras["jarvis-app/backend/requirements.txt"] = DL_REQUIREMENTS
        for arc, text in extras.items():
            zf.writestr(arc, text)
    return buf.getvalue(), len(files) + len(extras)


@app.get("/api/download/info")
async def download_info():
    files = await asyncio.to_thread(collect_project_files)
    size = 0
    for path, _ in files:
        try:
            size += path.stat().st_size
        except OSError:
            pass
    return {"ok": True, "files": len(files) + 2, "bytes": size, "zip_name": DL_ZIP_NAME}


@app.get("/api/download/project-zip")
async def download_project_zip():
    try:
        data, count = await asyncio.to_thread(build_project_zip)
    except OSError as err:
        log.warning("project zip failed: %s", err)
        raise HTTPException(status_code=500, detail="ZIP yaratib bo'lmadi")
    log.info("Project zip downloaded (%d files, %d bytes)", count, len(data))
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{DL_ZIP_NAME}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/api/download/readme")
async def download_readme():
    return Response(
        content=DL_README.encode("utf-8"),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="README.txt"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---- frontend / PWA files ---------------------------------------------------
@app.get("/")
async def index():
    return FileResponse(FRONTEND_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
async def manifest():
    return FileResponse(FRONTEND_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/sw.js")
async def service_worker():
    return FileResponse(
        FRONTEND_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


# ---- logo / icon files (put them in the frontend folder) -------------------
LOGO_FILES = {
    "logo.jpg": "image/jpeg",            # full logo with the "J.A.R.V.I.S." text (About window, sharing)
    "logo-mark.jpg": "image/jpeg",       # round emblem only, 1024x1024
    "logo-mark-96.png": "image/png",     # small header logo
    "icon-32.png": "image/png",          # favicon
    "icon-180.png": "image/png",         # iOS apple-touch-icon
    "icon-192.png": "image/png",         # PWA icon
    "icon-512.png": "image/png",         # PWA icon (large / maskable)
}


def _logo_response(name: str) -> FileResponse:
    path = FRONTEND_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail=f"{name} topilmadi (frontend/ papkasiga qo'ying)")
    return FileResponse(path, media_type=LOGO_FILES[name], headers={"Cache-Control": "public, max-age=86400"})


def _register_logo_route(name: str) -> None:
    async def serve() -> FileResponse:
        return _logo_response(name)

    serve.__name__ = "logo_" + re.sub(r"\W", "_", name)
    app.add_api_route("/" + name, serve, methods=["GET"], include_in_schema=False)


for _logo_name in LOGO_FILES:
    _register_logo_route(_logo_name)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return _logo_response("icon-32.png")


@app.get("/apple-touch-icon.png", include_in_schema=False)
async def apple_touch_icon():
    return _logo_response("icon-180.png")


# Must be mounted last so it never shadows the /api routes above.
@app.get("/api/briefing")
def get_briefing(city: str = "Samarkand", battery: str = ""):
    tz = datetime.timezone(datetime.timedelta(hours=5))
    now_dt = datetime.datetime.now(tz)
    date_str = now_dt.strftime("%Y-%m-%d %H:%M")

    weather_text = "Ob-havo ma'lumoti vaqtincha mavjud emas."
    try:
        q_city = urllib.parse.quote(city)
        geo_url = f"https://geocoding-api.open-meteo.com/v1/search?name={q_city}&count=1&language=en&format=json"
        with urllib.request.urlopen(geo_url, timeout=6) as resp:
            geo_data = json.loads(resp.read().decode("utf-8"))
        results = geo_data.get("results") or []
        if results:
            lat = results[0]["latitude"]
            lon = results[0]["longitude"]
            w_url = f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}&current=temperature_2m,wind_speed_10m&timezone=Asia%2FTashkent"
            with urllib.request.urlopen(w_url, timeout=6) as wresp:
                w_data = json.loads(wresp.read().decode("utf-8"))
            cur = w_data.get("current") or {}
            temp = cur.get("temperature_2m")
            wind = cur.get("wind_speed_10m")
            if temp is not None:
                weather_text = f"{city}da harorat {temp} daraja Selsiy, shamol {wind} km/soat."
    except Exception:
        pass

    memory_text = "Saqlangan eslatma yoki yozuv topilmadi."
    mem_path = Path("jarvis_memory.json")
    if not mem_path.exists():
        mem_path = Path("backend/jarvis_memory.json")
    if mem_path.exists():
        try:
            raw_mem = json.loads(mem_path.read_text(encoding="utf-8"))
            if isinstance(raw_mem, dict) and raw_mem:
                keys_preview = ", ".join(list(raw_mem.keys())[:4])
                memory_text = f"Xotirada bo'limlar mavjud: {keys_preview}."
            elif isinstance(raw_mem, list) and raw_mem:
                memory_text = f"Xotirada {len(raw_mem)} ta yozuv bor."
        except Exception:
            pass

    bat_text = ""
    if battery.strip():
        bat_text = f" Qurilma quvvati {battery.strip()} foiz."

    speech_text = f"Assalomu alaykum. Vaqt: {date_str}. {weather_text} {memory_text}{bat_text}"
    return {
        "ok": True,
        "timestamp": date_str,
        "city": city,
        "weather": weather_text,
        "memory": memory_text,
        "battery": battery.strip() or None,
        "speech_text": speech_text,
    }


app.mount("/", StaticFiles(directory=str(FRONTEND_DIR)), name="frontend")


# --------------------------------------------------------------------------- #
# Entry point:  python main.py
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    import uvicorn

    cert = os.getenv("JARVIS_SSL_CERT", "").strip()
    key = os.getenv("JARVIS_SSL_KEY", "").strip()
    use_ssl = bool(cert and key)
    scheme = "https" if use_ssl else "http"
    print("\nJARVIS is starting.")
    print(f"  Laptop : {scheme}://localhost:{PORT}")
    print(f"  Phone  : {scheme}://{get_lan_ip()}:{PORT}   (same Wi-Fi)\n")
    uvicorn.run(
        app,
        host=HOST,
        port=PORT,
        ssl_certfile=cert if use_ssl else None,
        ssl_keyfile=key if use_ssl else None,
    )


