# -*- coding: utf-8 -*-
"""
════════════════════════════════════════════════════════════════════════
  KONSÜL AI — Çoklu Model "Konsey & Kör Jüri" İstasyonu
  Tek dosya FastAPI backend  ·  python app.py  ·  http://127.0.0.1:8888
════════════════════════════════════════════════════════════════════════
  Gereksinimler (tek satır):
      pip install fastapi uvicorn httpx

  Çalıştırma:
      python app.py            (tarayıcıyı kendisi açar)
      KONSUL_HOST=0.0.0.0 KONSUL_PORT=9000 python app.py

  Güvenlik (v1.2):
      • /api/chat, /api/ping vb. uç noktaları yalnızca http(s) kabul eder.
      • Yerel (loopback/özel ağ) hedefler KONSUL_LOCAL_PORTS listesindeki
        portlarla sınırlıdır (varsayılan: 11434,1234,20128). Böylece proxy
        iç servisleri ya da bulut metadata uçlarını hedefleyemez (SSRF kilidi).
      • Genişletme:  KONSUL_LOCAL_PORTS="11434,1234,20128,8080"
      • Acil durum:  KONSUL_ALLOW_ALL_LOCAL=1  (yalnızca tam güvenilir ağlar)
      • BYOK anahtarları tarayıcıda tutulur ve istek gövdesinde proxy'ye iletilir;
        eski sunucu-kasa API'si devre dışıdır. Eski SQLite satırları kendiliğinden silinmez.
      • Sağlayıcı testi POST gövdesi kullanır; anahtarlar URL parametresine konmaz.
      • TTS isteğe bağlıdır; KONSUL_TTS_API_KEY tanımlı değilse istemci tarayıcı sesine döner.

  Uyumlu uçlar (Evrensel OpenAI standardı):
      • 9Router   → http://127.0.0.1:20128/v1
      • Ollama    → http://127.0.0.1:11434/v1
      • LM Studio → http://127.0.0.1:1234/v1
      • OpenAI / DeepSeek / Groq (bulut)
════════════════════════════════════════════════════════════════════════
"""

import asyncio
import ipaddress
import time
import json
import os
import re
import threading
import uuid
import webbrowser
from contextlib import asynccontextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse
from html import escape as html_escape

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Yerel motor: karakter kütüphanesi, hafıza, araştırma, itiraz hakemi
import engine
import neuro_bridge

# ── Sabitler ────────────────────────────────────────────────────────────
HOST = os.environ.get("KONSUL_HOST", "127.0.0.1")
_TRUSTED_PROXY_NETWORKS = []
for _proxy_cidr in os.environ.get("KONSUL_TRUSTED_PROXIES", "").split(","):
    if _proxy_cidr.strip():
        try:
            _TRUSTED_PROXY_NETWORKS.append(ipaddress.ip_network(_proxy_cidr.strip(), strict=False))
        except ValueError:
            pass

# Deploy (Senaryo A): KONSUL_PORT > standart PORT (PaaS) > 8888
PORT = int(os.environ.get("KONSUL_PORT") or os.environ.get("PORT") or "8888")
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CLIENT_TIMEOUT = httpx.Timeout(28.0, connect=8.0, read=25.0, write=10.0)
_AUDIT_SSE_HEARTBEAT_SECONDS = 8.0

# SSRF kilidi: yerel hedeflere yalnızca bu portlarda izin (OpenAI-uyumlu yerel uçlar)
_LOCAL_PORTS = {
    int(p)
    for p in os.environ.get("KONSUL_LOCAL_PORTS", "11434,1234,20128").split(",")
    if p.strip().lstrip("-").isdigit()
}
_ALLOW_ALL_LOCAL = os.environ.get("KONSUL_ALLOW_ALL_LOCAL", "0") == "1"

# v1.4: hız sınırı — dış model çağrısı yapan uçlarda IP başına kayan pencere.
# KONSUL_RATE_LIMIT_PER_MIN=0 ile kapatılır. Not: işlem-içi (in-memory) sayaçtır;
# çok çalışanlı (multi-worker) dağıtımlarda sayaç çalışan başına ayrı tutulur.
try:
    _RATE_LIMIT_PER_MIN = max(0, int(os.environ.get("KONSUL_RATE_LIMIT_PER_MIN", "60")))
except ValueError:
    _RATE_LIMIT_PER_MIN = 60
try:
    _AUDIT_RATE_LIMIT_PER_MIN = max(1, int(os.environ.get("KONSUL_AUDIT_RATE_LIMIT_PER_MIN", "10")))
except ValueError:
    _AUDIT_RATE_LIMIT_PER_MIN = 10
_AUDIT_MAX_TEXT_CHARS = 12000
_AUDIT_MAX_BODY_BYTES = 65536
_RATE_WINDOW_S = 60.0
_MAX_TRACKED_RATE_IPS = 8192
_rate_hits: dict[str, list[float]] = {}
try:
    _TTS_RATE_LIMIT_PER_MIN = max(1, int(os.environ.get("KONSUL_TTS_RATE_LIMIT_PER_MIN", "8")))
except ValueError:
    _TTS_RATE_LIMIT_PER_MIN = 8
try:
    _TTS_MAX_CHARS_PER_MIN = max(600, int(os.environ.get("KONSUL_TTS_MAX_CHARS_PER_MIN", "5000")))
except ValueError:
    _TTS_MAX_CHARS_PER_MIN = 5000
_TTS_MAX_TRACKED_IPS = 4096
_tts_rate_hits: dict[str, list[tuple[float, int]]] = {}
try:
    _TTS_GLOBAL_MAX_CHARS_PER_MIN = max(1000, int(os.environ.get("KONSUL_TTS_GLOBAL_MAX_CHARS_PER_MIN", "20000")))
except ValueError:
    _TTS_GLOBAL_MAX_CHARS_PER_MIN = 20000
_tts_global_hits: list[tuple[float, int]] = []

try:
    FREE_TRIAL_DAILY_SESSIONS = max(1, int(os.environ.get("FREE_TRIAL_DAILY_SESSIONS", "2")))
except ValueError:
    FREE_TRIAL_DAILY_SESSIONS = 2
# v2.6: Tam masa akışı (moderatör girişi + 6 koltuk turu + moderatör derinleştirme
# + karar özeti = 9 çağrı; zarf/open opsiyonlarıyla birlikte 20 çağrıya kadar çıkabiliyor.)
try:
    FREE_TRIAL_MAX_CALLS_PER_SESSION = max(5, int(os.environ.get("FREE_TRIAL_MAX_CALLS_PER_SESSION", "20")))
except ValueError:
    FREE_TRIAL_MAX_CALLS_PER_SESSION = 20

_TR_MONTHS = [
    "", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
]


def _ip_is_trusted_proxy(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in network for network in _TRUSTED_PROXY_NETWORKS)


def _parse_forwarded_ip(value: str):
    candidate = (value or "").strip()
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1:candidate.index("]")]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _client_ip(request: Request) -> str:
    """Trust forwarding headers only when the immediate peer is a configured proxy."""
    peer = request.client.host if request.client else "unknown"
    peer_ip = _parse_forwarded_ip(peer)
    if peer_ip is None or not _ip_is_trusted_proxy(peer_ip):
        return str(peer)[:64]

    cf_ip = _parse_forwarded_ip(request.headers.get("cf-connecting-ip", ""))
    if cf_ip is not None:
        return str(cf_ip)

    forwarded = request.headers.get("x-forwarded-for", "")
    chain = [ip for item in forwarded.split(",") if (ip := _parse_forwarded_ip(item)) is not None]
    # Walk right-to-left through trusted proxies; the first untrusted hop is the client.
    for candidate in reversed(chain):
        if not _ip_is_trusted_proxy(candidate):
            return str(candidate)
    return str(peer_ip)


def _check_rate_limit(request: Request, limit_override: int | None = None):
    """Sınır aşıldıysa 429 JSONResponse, yoksa None döner."""
    if limit_override is None:
        effective_limit = _RATE_LIMIT_PER_MIN
    elif _RATE_LIMIT_PER_MIN <= 0:
        effective_limit = max(1, int(limit_override))
    else:
        effective_limit = min(_RATE_LIMIT_PER_MIN, max(1, int(limit_override)))
    if effective_limit <= 0:
        return None
    import time as _time
    ip = _client_ip(request)
    now = _time.monotonic()
    cutoff = now - _RATE_WINDOW_S
    hits = _rate_hits.get(ip)
    if hits is None:
        if len(_rate_hits) >= _MAX_TRACKED_RATE_IPS:
            for old_ip, old_hits in list(_rate_hits.items()):
                while old_hits and old_hits[0] <= cutoff:
                    old_hits.pop(0)
                if not old_hits:
                    _rate_hits.pop(old_ip, None)
        if len(_rate_hits) >= _MAX_TRACKED_RATE_IPS:
            return JSONResponse({"ok": False, "error": "Hız sınırı tablosu dolu; biraz sonra tekrar deneyin."}, status_code=429, headers={"Retry-After": "60"})
        hits = _rate_hits[ip] = []
    while hits and hits[0] <= cutoff:
        hits.pop(0)
    if len(hits) >= effective_limit:
        retry_after = max(1, int(hits[0] + _RATE_WINDOW_S - now) + 1)
        return JSONResponse(
            {"ok": False, "error": f"Hız sınırı aşıldı — dakikada en fazla {effective_limit} çağrı. {retry_after} sn sonra tekrar deneyin.",
             "retry_after": retry_after},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    hits.append(now)
    return None


def _check_tts_rate_limit(request: Request, text: str):
    """Bound TTS request count and characters per IP in a rolling minute."""
    ip = _client_ip(request)
    now = time.monotonic()
    cutoff = now - _RATE_WINDOW_S
    hits = _tts_rate_hits.get(ip)
    if hits is None:
        if len(_tts_rate_hits) >= _TTS_MAX_TRACKED_IPS:
            for old_ip, old_hits in list(_tts_rate_hits.items()):
                while old_hits and old_hits[0][0] <= cutoff:
                    old_hits.pop(0)
                if not old_hits:
                    _tts_rate_hits.pop(old_ip, None)
        if len(_tts_rate_hits) >= _TTS_MAX_TRACKED_IPS:
            return JSONResponse(
                {"ok": False, "error": "Ses üretim servisi geçici olarak yoğun; biraz bekleyip tekrar deneyin.", "error_code": "tts_rate_limit"},
                status_code=429,
                headers={"Retry-After": "60"},
            )
        hits = _tts_rate_hits[ip] = []
    while hits and hits[0][0] <= cutoff:
        hits.pop(0)
    while _tts_global_hits and _tts_global_hits[0][0] <= cutoff:
        _tts_global_hits.pop(0)
    chars = sum(item[1] for item in hits)
    global_chars = sum(item[1] for item in _tts_global_hits)
    if (len(hits) >= _TTS_RATE_LIMIT_PER_MIN
            or chars + len(text) > _TTS_MAX_CHARS_PER_MIN
            or global_chars + len(text) > _TTS_GLOBAL_MAX_CHARS_PER_MIN):
        retry_after = max(1, int(hits[0][0] + _RATE_WINDOW_S - now) + 1) if hits else 60
        return JSONResponse(
            {"ok": False, "error": "Ses üretim kotası doldu; biraz bekleyip tekrar deneyin.", "error_code": "tts_rate_limit"},
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    hits.append((now, len(text)))
    _tts_global_hits.append((now, len(text)))
    return None


# ── Paylaşımlı HTTP istemcisi (bağlantı havuzu — her istekte yeniden kurulum yok) ──
_HTTP: httpx.AsyncClient | None = None


def _get_http() -> httpx.AsyncClient:
    global _HTTP
    if _HTTP is None or _HTTP.is_closed:
        _HTTP = httpx.AsyncClient(timeout=CLIENT_TIMEOUT)
    return _HTTP


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _get_http()
    yield
    global _HTTP
    if _HTTP is not None:
        await _HTTP.aclose()
        _HTTP = None
        _HTTP = None


app = FastAPI(
    title="KONSÜL AI", version="1.3.0",
    docs_url=None, redoc_url=None, lifespan=lifespan,
)

# Faz 5 (denetim S-borca): CORS artık '*' değil. Arayüz aynı kökten (FastAPI
# statik) servis edildiği için varsayılan same-origin yeterli. Gerekirse
# KONSUL_CORS_ORIGINS="https://a.example,https://b.example" ile beyan edilir.
_cors_origins = [o.strip() for o in os.getenv("KONSUL_CORS_ORIGINS", "").split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )


# ── Yardımcılar ─────────────────────────────────────────────────────────
def _clean_base(url: str) -> str:
    return (url or "").strip().rstrip("/")


def _auth_headers(api_key: str) -> dict:
    headers = {"Content-Type": "application/json"}
    if api_key and api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    return headers


def _friendly_error(exc: Exception, is_pool: bool = False) -> str:
    if isinstance(exc, httpx.ConnectError):
        if is_pool:
            return "Paylaşımlı deneme havuzuna şu an bağlanılamadı. Tekrar dene veya her koltuğa ayrı sağlayıcı/model anahtarı bağla."
        return "Yapay zeka sunucusuna bağlanılamadı. Bağlantını veya seçili sağlayıcıyı kontrol et."
    if isinstance(exc, (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.TimeoutException, asyncio.TimeoutError)):
        if is_pool:
            return "Paylaşımlı deneme havuzu zaman aşımına uğradı. Tekrar dene veya her koltuğa ayrı sağlayıcı/model bağla; ücretsiz erişim koşulları sağlayıcıya bağlıdır."
        return "Model yanıtı zaman aşımına uğradı (25 sn). Lütfen tekrar dene."
    if is_pool:
        return "Paylaşımlı deneme havuzunda geçici bir bağlantı sorunu oluştu. Tekrar dene veya sağlayıcı bağlantılarını kontrol et."
    return "Yapay zeka sunucusuyla geçici bir bağlantı sorunu oluştu. Lütfen tekrar dene."


def _is_pollinations(url: str) -> bool:
    return "pollinations.ai" in (url or "").lower()


def _clean_upstream_error(status_code: int, raw_detail: str = "", is_pool: bool = False) -> tuple[str, str]:
    """Ham HTTP/JSON hatalarını kullanıcıya asla sızdırmadan anlaşılır Türkçe mesaja çevirir.
    (mesaj, hata_kodu) döndürür."""
    low = (raw_detail or "").lower()
    if status_code in (429, 402) or "rate_limited" in low or "free_limit" in low or "still running" in low:
        if is_pool:
            return (
                "Paylaşımlı deneme havuzu şu an yoğun. Tekrar deneyebilir veya her tartışmacı koltuğunu ayrı sağlayıcı/model ile yapılandırabilirsin; ücretsiz erişim koşulları sağlayıcıya göre değişir.",
                "pool_rate_limit",
            )
        if status_code == 402:
            return (
                "Bağlı API hesabının kotası dolmuş görünüyor. Sağlayıcı panelindeki kotayı kontrol et veya başka bir sağlayıcı/model bağla.",
                "quota_exceeded",
            )
        return (
            "Bağlı API anahtarının anlık hız sınırına ulaşıldı. Birkaç saniye bekleyip tekrar dene.",
            "rate_limit",
        )
    if status_code in (401, 403):
        return (
            "API anahtarı geçersiz veya yetkisiz görünüyor. Sağlayıcı ayarlarından anahtarı kontrol et.",
            "auth_error",
        )
    if status_code == 404:
        return (
            "Seçili yapay zeka modeli şu an kullanılamıyor. Sağlayıcı ayarlarından farklı bir model seçebilirsin.",
            "model_not_found",
        )
    if is_pool:
        return (
            "Paylaşımlı deneme havuzu şu an yanıt vermedi. Tekrar deneyebilir veya her koltuğa ayrı sağlayıcı/model bağlayabilirsin.",
            "pool_unavailable",
        )
    return (
        "Yapay zeka sunucusu şu an geçici olarak yanıt veremedi. Birkaç saniye sonra tekrar dene.",
        "upstream_error",
    )


def _validate_base_url(url: str) -> str | None:
    """Base URL'yi SSRF kilidinden geçirir; sorun varsa hata metni, yoksa None döner."""
    base = _clean_base(url)
    if not base:
        return "Base URL boş."
    p = urlparse(base)
    if p.scheme not in ("http", "https"):
        return "Yalnızca http/https uçları desteklenir."
    if not p.hostname:
        return "Base URL geçersiz (host eksik)."
    try:
        port = p.port or (443 if p.scheme == "https" else 80)
    except ValueError:
        return "Base URL geçersiz (port hatalı)."

    host = p.hostname.lower().strip(".")
    if host in ("localhost", "localhost.localdomain"):
        host = "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None  # adlı host (bulut uçları) — doğrudan IP engeli uygulanmaz

    if ip is not None:
        if ip.is_loopback:
            reason = "loopback"
        elif ip.is_private:
            reason = "özel ağ (RFC1918)"
        elif ip.is_link_local:
            reason = "link-local (metadata/yerel servis)"
        elif ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            reason = "özel kullanım aralığı"
        else:
            reason = None  # herkese açık IP
        if reason and not _ALLOW_ALL_LOCAL and port not in _LOCAL_PORTS:
            return (
                f"Yerel hedef ({reason}:{port}) izin listesinde yok. "
                f"İzinli yerel portlar: {', '.join(str(x) for x in sorted(_LOCAL_PORTS))}. "
                "Genişletmek için KONSUL_LOCAL_PORTS ortam değişkenini kullanın."
            )
    return None


# ── OpenAI-compatible sağlayıcı kataloğu ve koltuk tercihleri ────────────
# Ortam anahtarı tanımlı sağlayıcıları koltuk tercihlerine göre eşler. Eksik
# anahtarlar farklı koltuklarda aynı hazır havuza düşebilir; arayüz oturumdan
# önce gerçek provider/model kimliklerini doğrular. Ortam anahtarları tarayıcıya dönmez.
PROVIDER_CATALOG = [
    {
        "id": "groq",
        "name": "Groq",
        "badge": "Erişim koşulları değişebilir",
        "free_tier_may_be_available": True,
        "multi_model": False,
        "base_url": "https://api.groq.com/openai/v1",
        "env_key": "GROQ_API_KEY",
        "key_url": "https://console.groq.com/keys",
        "note": "Sağlayıcıdaki kullanılabilir modeller, kota ve kayıt koşulları değişebilir.",
        "default_model": "qwen/qwen3.8-27b",
        "models": [
            "qwen/qwen3.8-27b",
            "openai/gpt-oss-120b",
            "openai/gpt-oss-20b",
        ],
    },
    {
        "id": "gemini",
        "name": "Google Gemini",
        "badge": "Erişim koşulları değişebilir",
        "free_tier_may_be_available": True,
        "multi_model": False,
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "env_key": "GEMINI_API_KEY",
        "key_url": "https://aistudio.google.com/apikey",
        "note": "Anahtar ve ücretsiz kota koşulları sağlayıcı hesabına göre değişebilir.",
        "default_model": "gemini-2.5-flash",
        "models": [
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
            "gemini-2.0-flash",
        ],
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "badge": "Model erişimi değişebilir",
        "free_tier_may_be_available": True,
        "multi_model": True,
        "base_url": "https://openrouter.ai/api/v1",
        "env_key": "OPENROUTER_API_KEY",
        "key_url": "https://openrouter.ai/keys",
        "note": "Model yönlendiricisi; erişim ve ücretsiz model koşulları zamanla değişir. Model üreticisi olarak ayrıca gösterilir.",
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        "models": [
            "meta-llama/llama-3.3-70b-instruct:free",
            "deepseek/deepseek-r1-0528:free",
            "qwen/qwen3-235b-a22b:free",
            "google/gemma-3-27b-it:free",
            "mistralai/mistral-small-3.1-24b-instruct:free",
        ],
    },
    {
        "id": "nvidia",
        "name": "NVIDIA NIM",
        "badge": "Erişim koşulları değişebilir",
        "free_tier_may_be_available": True,
        "multi_model": True,
        "base_url": "https://integrate.api.nvidia.com/v1",
        "env_key": "NVIDIA_API_KEY",
        "key_url": "https://build.nvidia.com/explore/discover",
        "note": "Model listesi ve kota koşulları sağlayıcı hesabına göre değişebilir.",
        "default_model": "meta/llama-3.3-70b-instruct",
        "models": [
            "meta/llama-3.3-70b-instruct",
            "nvidia/llama-3.1-nemotron-70b-instruct",
            "deepseek-ai/deepseek-r1",
            "qwen/qwen2.5-72b-instruct",
        ],
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "badge": "Erişim koşulları değişebilir",
        "free_tier_may_be_available": False,
        "multi_model": False,
        "base_url": "https://api.deepseek.com/v1",
        "env_key": "DEEPSEEK_API_KEY",
        "key_url": "https://platform.deepseek.com/api_keys",
        "note": "Model, erişim ve kota koşullarını sağlayıcı panelinden doğrula.",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat"],
    },
    {
        "id": "mistral",
        "name": "Mistral AI",
        "badge": "Erişim koşulları değişebilir",
        "free_tier_may_be_available": True,
        "multi_model": False,
        "base_url": "https://api.mistral.ai/v1",
        "env_key": "MISTRAL_API_KEY",
        "key_url": "https://console.mistral.ai/api-keys",
        "note": "Model listesi, deneme erişimi ve kota koşulları sağlayıcıda değişebilir.",
        "default_model": "mistral-small-latest",
        "models": [
            "mistral-small-latest",
            "mistral-medium-latest",
            "open-mistral-nemo",
        ],
    },
    {
        "id": "arena",
        "name": "Arena API",
        "badge": "Çoklu Model · 20 Model",
        "free_tier_may_be_available": False,
        "multi_model": True,
        "base_url": "https://api.arena.ai/v1",
        "env_key": "ARENA_API_KEY",
        "key_url": "https://platform.arena.ai/dashboard/keys",
        "note": "Model yönlendiricisi; API sağlayıcısı ile model üreticisini ayrı değerlendir ve gerçek model kimliğini doğrula.",
        "default_model": "claude-haiku-5-5",
        "models": [
            "claude-haiku-5-5",
            "gpt-6-luna",
            "gemini-3.8-flash",
            "minimax-m3p1-flash",
            "grok-4.7",
            "claude-sonnet-5",
            "qwen3p8-max",
        ],
    },
]

_PROVIDER_BY_ID = {p["id"]: p for p in PROVIDER_CATALOG}
_SEAT_DEFAULT_PROVIDER = {
    "A": "groq",
    "B": "gemini",
    "C": "openrouter",
    "D": "nvidia",
    "K": "mistral",
    "E": "deepseek",
    "F": "arena",
    "G": "gemini",
    "H": "openrouter",
}
_POLLINATIONS_FALLBACK = ("https://text.pollinations.ai/openai", "", "openai", "Hazır Ücretsiz Havuz")


def _strip_think_tags(text: str) -> str:
    return re.sub(r"<think>[\s\S]*?</think>\s*", "", text or "", flags=re.IGNORECASE).strip()


def _provider_label_for_url(base_url: str) -> str:
    low = (base_url or "").lower()
    host = (urlparse(base_url).hostname or "").lower()
    for p in PROVIDER_CATALOG:
        provider_host = (urlparse(p["base_url"]).hostname or "").lower()
        if p["id"] in low or (provider_host and provider_host == host):
            return p["name"]
    if "pollinations.ai" in low:
        return "Pollinations (tek sağlayıcı havuzu)"
    if host in ("127.0.0.1", "localhost", "::1"):
        return "Yerel Model"
    return "Özel Sağlayıcı"


def _provider_id_for_url(base_url: str) -> str:
    parsed = urlparse(base_url or "")
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    for p in PROVIDER_CATALOG:
        provider_host = (urlparse(p["base_url"]).hostname or "").lower()
        if provider_host and provider_host == host:
            return p["id"]
    if host.endswith("pollinations.ai"):
        return "pollinations"
    if host:
        return "custom:" + host + (f":{port}" if port else "")
    return "unknown"


def _configured_server_providers() -> list[dict]:
    """Ortam değişkeninde anahtarı tanımlı sunucu sağlayıcılarını döndürür."""
    ready = []
    for p in PROVIDER_CATALOG:
        val = (os.environ.get(p["env_key"]) or "").strip()
        if val:
            ready.append({
                "id": p["id"],
                "name": p["name"],
                "base_url": p["base_url"],
                "api_key": val,
                "model": os.environ.get(f"{p['id'].upper()}_MODEL", "").strip() or p["default_model"],
            })
    return ready


def _server_pool_for_seat(seat: str):
    """Koltuk için sunucu ortam havuzundan (base_url, api_key, model, label) seçer."""
    ready = _configured_server_providers()
    if not ready:
        return None
    preferred = _SEAT_DEFAULT_PROVIDER.get(seat.upper(), "groq")
    for p in ready:
        if p["id"] == preferred:
            return p["base_url"], p["api_key"], p["model"], p["name"]
    idx = list(engine.VALID_CRED_SEATS).index(seat.upper()) % len(ready) if seat.upper() in engine.VALID_CRED_SEATS else 0
    pick = ready[idx]
    return pick["base_url"], pick["api_key"], pick["model"], pick["name"]


def _fallback_candidates(seat: str, primary_base: str) -> list[tuple[str, str, str, str]]:
    """Birincil sağlayıcı başarısız olursa sırayla denenecek yedek sağlayıcılar."""
    cands: list[tuple[str, str, str, str]] = []
    seen = {_clean_base(primary_base)}
    for p in _configured_server_providers():
        b = _clean_base(p["base_url"])
        if b not in seen:
            seen.add(b)
            cands.append((b, p["api_key"], p["model"], p["name"]))
    if _clean_base(_POLLINATIONS_FALLBACK[0]) not in seen:
        cands.append(_POLLINATIONS_FALLBACK)
    return cands


# ── Koltuk bazlı kimlik çözümleme ───────────────────────────────────────
# BYOK anahtarı istek gövdesinden yalnızca o çağrıda alınır; sunucu kasasına yazılmaz.
def _resolve_endpoint(base_url: str, api_key: str, model: str, seat: str, use_pool: bool = False):
    """(base_url, api_key, model, error) döndürür.
    Anahtarsız isteklerde sunucu ortam havuzu veya açıkça etiketlenmiş Pollinations
    yedeği kullanılır. Eski SQLite kasası kasıtlı olarak okunmaz."""
    b = (base_url or "").strip()
    k = (api_key or "").strip()
    m = (model or "").strip()
    s = (seat or "").strip().upper()
    if not b and use_pool and s in engine.VALID_CRED_SEATS:
        pool_pick = _server_pool_for_seat(s)
        if pool_pick:
            b, k_pool, m_pool, _ = pool_pick
            k = k or k_pool
            m = m or m_pool
        else:
            b, k, m, _ = _POLLINATIONS_FALLBACK
    if not b:
        return None, None, None, "base_url eksik — koltuk yapılandırmasından (veya sunucu kâsasından) çözülemedi."
    return b, k, m, None


_POLLINATIONS_LOCK = asyncio.Lock()


def _extract_retry_seconds(status_code: int, body_text: str) -> int:
    """HTTP 402/429 yanıtındaki 'Retry after Xs' bilgisinden güvenli bekleme süresini çıkarır."""
    m = re.search(r"Retry after\s+(\d+)\s*s", body_text or "", re.IGNORECASE)
    if m:
        return int(m.group(1))
    return 45 if status_code == 402 else 4


@asynccontextmanager
async def _pollinations_guard(base_url: str, max_wait: float = 10.0):
    """Pollinations tek-IP eşzamanlılık sınırını aşmamak için istekleri sınırlı bekleme ile sıraya koyar."""
    if not _is_pollinations(base_url):
        yield
        return
    await asyncio.wait_for(_POLLINATIONS_LOCK.acquire(), timeout=max_wait)
    try:
        yield
    finally:
        try:
            await asyncio.sleep(0.6)
        finally:
            _POLLINATIONS_LOCK.release()


def _cognitive_context_key_for_session(session_id: str) -> str | None:
    """Build a privacy-safe context key from curated topic labels and explicit purpose."""
    sid = (session_id or "").strip()
    topic = engine.get_session_topic(sid) if sid else None
    purpose = engine.get_session_purpose(sid) if sid else None
    topic_key = "topic:general"
    if topic:
        normalized = " ".join(topic.casefold().split())
        for slug, item in TOPICS.items():
            if normalized == " ".join(str(item.get("question", "")).casefold().split()):
                topic_key = f"topic:{slug}"
                break
    if purpose:
        return f"{topic_key}|goal:{purpose}"
    return topic_key if topic else None


def _prepare_cognitive_messages(messages: list[dict], seat: str, character_id: str = "", session_id: str = "") -> list[dict]:
    """Kimliği ve oturumu verilmiş model konuşmalarına bilişsel direktif ekler."""
    s = (seat or "").strip().upper()
    if not s or s == "OP" or not character_id or not session_id or not messages:
        return messages

    for msg in messages:
        if msg.get("role") == "system" and "İÇ SES PROTOKOLÜ" in str(msg.get("content", "")):
            return messages

    last_user_text = ""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            last_user_text = str(msg.get("content", ""))
            break

    # Subjective user ratings are not evidence and must not train the predictor.
    snap = neuro_bridge.step_character(s, character_id, session_id, last_user_text)
    directive = snap.get("directive", "")
    if not directive:
        return messages

    out = [dict(m) for m in messages]
    for m in out:
        if m.get("role") == "system":
            m["content"] = str(m.get("content", "")) + directive
            return out
    out.insert(0, {"role": "system", "content": directive.strip()})
    return out


def _inject_current_date_context(messages: list[dict]) -> list[dict]:
    """Modelin 2023/2024 verilerini 'bugün' sanmaması için sistem istemine güncel ay/yıl ekler."""
    if not messages:
        return messages
    for msg in messages:
        if msg.get("role") == "system" and "GÜNCEL TARİH:" in str(msg.get("content", "")):
            return messages
    now = datetime.now(timezone.utc)
    month_name = _TR_MONTHS[now.month] if 1 <= now.month <= 12 else ""
    note = (
        f"\n\nGÜNCEL TARİH: Bugün {month_name} {now.year} ({now.year} yılındayız). "
        "2023 veya 2024 gibi geçmiş yılları asla 'bugün/güncel' gibi anlatma."
    )
    out = [dict(m) for m in messages]
    for m in out:
        if m.get("role") == "system":
            m["content"] = str(m.get("content", "")) + note
            return out
    out.insert(0, {"role": "system", "content": note.strip()})
    return out


def _check_free_trial_quota(payload: "ChatPayload", request: Request) -> tuple[str | None, str | None]:
    """Ziyaretçi kendi anahtarı olmadan sunucu yedek havuzunu kullanıyorsa
    IP başına günlük 2 tam oturum kotasını uygular."""
    has_user_creds = bool((payload.api_key or "").strip() or (payload.base_url or "").strip())
    if not payload.use_pool or has_user_creds or not _configured_server_providers():
        return None, None
    sid = (payload.cognitive_session_id or "").strip() or "anon"
    allowed, info = engine.consume_free_trial_call(
        _client_ip(request),
        sid,
        daily_sessions=FREE_TRIAL_DAILY_SESSIONS,
        max_calls_per_session=FREE_TRIAL_MAX_CALLS_PER_SESSION,
    )
    if allowed:
        return None, None
    if info.get("reason") == "session_call_limit":
        return (
            "Bu paylaşımlı deneme oturumunun mesaj sınırına ulaşıldı. Kendi anahtarını bağlayabilirsin (tek sağlayıcı yeterlidir; farklı sağlayıcılar önerilir); kota ve ücret koşullarını sağlayıcıdan doğrula.",
            "daily_trial_limit",
        )
    return (
        f"Bugünkü {FREE_TRIAL_DAILY_SESSIONS} paylaşımlı deneme oturum hakkını kullandın. Yarın hak yenilenir; "
        "hemen devam etmek için kendi anahtarını bağlayabilirsin (tek sağlayıcı yeterlidir; farklı sağlayıcılar önerilir).",
        "daily_trial_limit",
    )


# ── Paylaşımlı istem şeması (Pydantic) ─────────────────────────────────
class ChatPayload(BaseModel):
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    seat: str = ""
    use_pool: bool = False
    allow_provider_fallback: bool = False
    messages: list[dict] = Field(default_factory=list)
    user_input_evidence: list[str] = Field(default_factory=list, max_length=24)
    cognitive_character_id: str = Field(default="", max_length=200)
    cognitive_session_id: str = Field(default="", max_length=200)
    owner_token: str = Field(default="", max_length=200)
    auto_audit: bool = True
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_tokens: int = Field(default=520, ge=0, le=2048)


@app.get("/api/providers")
async def providers_info(request: Request):
    """Sağlayıcı kataloğu (anahtar linkleri + sunucu hazır durumu + deneme kotası; ham anahtar ASLA dönmez)."""
    ready_ids = {p["id"] for p in _configured_server_providers()}
    catalog = []
    for p in PROVIDER_CATALOG:
        catalog.append({
            "id": p["id"],
            "name": p["name"],
            "badge": p["badge"],
            "free_tier_may_be_available": p["free_tier_may_be_available"],
            "multi_model": p["multi_model"],
            "base_url": p["base_url"],
            "key_url": p["key_url"],
            "note": p["note"],
            "default_model": p["default_model"],
            "models": p["models"],
            "server_ready": p["id"] in ready_ids,
        })
    seat_status = {}
    for seat in ("A", "B", "C", "D", "E", "F", "G", "H", "I", "K"):
        pool_pick = _server_pool_for_seat(seat)
        if pool_pick:
            p_base, _, p_model, p_label = pool_pick
            seat_status[seat] = {
                "source": "server_pool",
                "provider_id": _provider_id_for_url(p_base),
                "provider_label": p_label,
                "model": p_model,
                "has_key": True,
                "key_hint": "sunucu",
            }
        else:
            seat_status[seat] = {
                "source": "free_fallback",
                "provider_id": _provider_id_for_url(_POLLINATIONS_FALLBACK[0]),
                "provider_label": "Pollinations (tek sağlayıcı havuzu)",
                "model": _POLLINATIONS_FALLBACK[2],
                "has_key": False,
                "key_hint": "",
            }
    trial = engine.get_free_trial_status(_client_ip(request), daily_sessions=FREE_TRIAL_DAILY_SESSIONS)
    return {
        "ok": True,
        "providers": catalog,
        "server_pool_count": len(ready_ids),
        "seat_status": seat_status,
        "trial": trial,
        "current_year": datetime.now(timezone.utc).year,
    }


# ── Sağlık / teşhis rotaları ────────────────────────────────────────────
# v1.3: dürüst teşhis — arayüz "gerçek model mi, demo mu" sorusunu tahminle
# değil bu uçtan öğrenir. Backend'de simülasyon yoktur (demo yalnız tarayıcıdadır).
def _detect_commit() -> str:
    """Çalışan sürümün git commit'i — canlı ortamda tek curl ile doğrulama için.

    Öncelik: KONSUL_COMMIT / RAILWAY_GIT_COMMIT_SHA ortam değişkenleri →
    yerel depoda git → "unknown". (Docker imajında .git bulunmaz — .dockerignore.)"""
    env = (os.environ.get("KONSUL_COMMIT") or os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "").strip()
    if env:
        return env[:40]
    try:
        import subprocess
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=2,
            cwd=str(Path(__file__).resolve().parent),
        )
        if out.returncode == 0:
            sha = out.stdout.strip()
            if sha:
                return sha[:40]
    except Exception:  # noqa: BLE001 — git yoksa "unknown" yeterli
        pass
    return "unknown"


_COMMIT = _detect_commit()

# Bu işaretler yalnızca v2.7+ kodunda bulunur: canlı /api/health yanıtında
# görünürlüğü, dağıtılan sürümün en az bu seviyede olduğunu kanıtlar.
_FEATURE_MARKERS = ["owner_lock", "archive_opt_out", "custom_seats", "commit_report"]


@app.get("/api/health")
async def health():
    loopback = HOST in ("127.0.0.1", "localhost", "::1")
    return {
        "ok": True, "service": "KONSÜL AI", "mode": "canlı", "version": "1.3.0",
        "commit": _COMMIT,
        "features": _FEATURE_MARKERS,
        "ai": "upstream",
        "simulation_in_backend": False,
        "auth": "none",
        "credential_vault": "disabled",
        "key_storage": "browser-local; request-transit; legacy-sqlite-table-inert",
        "legacy_plaintext_rows_may_remain": True,
        "tts_api": "configured" if _TTS_API_KEY else "unconfigured",
        "exposed": not loopback,
        "rate_limit_per_min": _RATE_LIMIT_PER_MIN,
    }


class ProviderPingPayload(BaseModel):
    url: str = Field(default="", max_length=2048)
    key: str = Field(default="", max_length=4096)


async def _ping_provider(url: str, key: str, request: Request):
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    err = _validate_base_url(url)
    if err:
        return {"ok": False, "error": err}
    target = _clean_base(url) + "/models"
    try:
        headers = {"Authorization": f"Bearer {key.strip()}"} if key and key.strip() else {}
        resp = await _get_http().get(target, headers=headers, timeout=5.0)
        if resp.status_code == 401:
            return {"ok": False, "error": "HTTP 401 — anahtar geçersiz ya da bu uç anahtar istiyor. Anahtarı yapıştırıp tekrar deneyin."}
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        data = resp.json()
        models = [m.get("id", "?") for m in data.get("data", [])][:60]
        return {"ok": True, "models": models}
    except Exception as exc:  # noqa: BLE001 — kullanıcıya temiz metin dön
        return {"ok": False, "error": _friendly_error(exc)}


@app.post("/api/ping")
async def ping_post(payload: ProviderPingPayload, request: Request):
    """Test kimlik bilgisini URL yerine istek gövdesinde alır."""
    return await _ping_provider(payload.url, payload.key, request)


@app.get("/api/ping")
async def ping_get(url: str, request: Request, key: str = ""):
    """Anahtarsız eski kontrolleri koru; URL içindeki anahtarları reddet."""
    if key:
        return JSONResponse(
            {"ok": False, "error": "API anahtarını URL parametresinde göndermeyin; POST gövdesi kullanın."},
            status_code=400,
        )
    return await _ping_provider(url, "", request)


class TTSPayload(BaseModel):
    text: str = Field(min_length=1, max_length=1800)
    seat: str = Field(default="A", max_length=4)


_TTS_BASE_URL = os.environ.get("KONSUL_TTS_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
_TTS_API_KEY = os.environ.get("KONSUL_TTS_API_KEY", "").strip()
_TTS_MODEL = os.environ.get("KONSUL_TTS_MODEL", "gpt-4o-mini-tts").strip()
_TTS_VOICES = {
    "A": "alloy", "B": "echo", "C": "fable", "D": "onyx", "E": "nova",
    "F": "shimmer", "G": "ash", "H": "sage", "K": "coral",
}
try:
    _voice_overrides = json.loads(os.environ.get("KONSUL_TTS_VOICE_MAP", "{}"))
    if isinstance(_voice_overrides, dict):
        for _seat, _voice in _voice_overrides.items():
            _seat = str(_seat).strip().upper()
            if _seat in _TTS_VOICES and isinstance(_voice, str) and _voice.strip():
                _TTS_VOICES[_seat] = _voice.strip()[:120]
except (TypeError, ValueError):
    pass


@app.post("/api/tts")
async def synthesize_speech(payload: TTSPayload, request: Request):
    """Optional OpenAI-compatible TTS proxy. Keys stay in server environment."""
    if not _TTS_API_KEY:
        return JSONResponse(
            {"ok": False, "error": "TTS API yapılandırılmamış; tarayıcı sesi kullanılabilir.", "error_code": "tts_not_configured"},
            status_code=503,
        )
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    if not payload.text.strip():
        return JSONResponse({"ok": False, "error": "Seslendirilecek metin boş."}, status_code=400)
    tts_limited = _check_tts_rate_limit(request, payload.text.strip())
    if tts_limited is not None:
        return tts_limited
    url_error = _validate_base_url(_TTS_BASE_URL)
    if url_error:
        return JSONResponse({"ok": False, "error": "TTS API adresi geçersiz."}, status_code=503)
    seat = payload.seat.strip().upper()
    voice = _TTS_VOICES.get(seat, _TTS_VOICES["A"])
    try:
        resp = await _get_http().post(
            _TTS_BASE_URL + "/audio/speech",
            json={"model": _TTS_MODEL, "input": payload.text.strip(), "voice": voice, "response_format": "mp3"},
            headers={"Authorization": f"Bearer {_TTS_API_KEY}", "Accept": "audio/mpeg"},
            timeout=httpx.Timeout(45.0, connect=8.0, read=40.0, write=10.0),
        )
        if resp.status_code != 200:
            return JSONResponse(
                {"ok": False, "error": f"TTS sağlayıcısı HTTP {resp.status_code} döndürdü.", "error_code": "tts_upstream_error"},
                status_code=502,
            )
        content_type = (resp.headers.get("content-type") or "audio/mpeg").split(";", 1)[0].strip().lower()
        if not content_type.startswith("audio/") or not resp.content:
            return JSONResponse({"ok": False, "error": "TTS sağlayıcısından ses verisi alınamadı.", "error_code": "tts_invalid_response"}, status_code=502)
        return Response(
            content=resp.content,
            media_type=content_type,
            headers={"Cache-Control": "no-store", "X-TTS-Provider": "configured-openai-compatible"},
        )
    except Exception:
        return JSONResponse({"ok": False, "error": "TTS sağlayıcısına ulaşılamadı.", "error_code": "tts_connection_error"}, status_code=502)


# ── Ana proxy: tek atış (non-stream) ────────────────────────────────────
# Sunucu tarafındaki eski API anahtarı kasası kaldırıldı: uçlar yeni anahtar
# kabul etmez ve eski SQLite kayıtları sohbet isteklerinde kullanılmaz.
@app.api_route("/api/credentials", methods=["GET", "POST", "PUT", "DELETE"])
async def credentials_vault_disabled():
    return JSONResponse(
        {
            "ok": False,
            "error": "Sunucu anahtarı kasası devre dışı. Sağlayıcı anahtarını tarayıcıdaki koltuk ayarlarından bağlayın.",
            "error_code": "credential_vault_disabled",
        },
        status_code=410,
    )


@app.api_route("/api/credentials/{seat}", methods=["GET", "POST", "PUT", "DELETE"])
async def credentials_seat_vault_disabled(seat: str):
    return await credentials_vault_disabled()


def _extract_usage_telemetry(data: dict) -> dict:
    """Extract token/cost telemetry if reported by upstream; never invent missing values."""
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return {
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "cost_usd": None,
        }

    def _opt_int(key: str):
        val = usage.get(key)
        return int(val) if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    raw_cost = usage.get("cost_usd", usage.get("cost", usage.get("total_cost")))
    cost_usd = (
        float(raw_cost)
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool)
        else None
    )
    return {
        "prompt_tokens": _opt_int("prompt_tokens"),
        "completion_tokens": _opt_int("completion_tokens"),
        "total_tokens": _opt_int("total_tokens"),
        "cost_usd": cost_usd,
    }


async def _call_upstream_once(
    t_base: str,
    t_key: str,
    t_model: str,
    t_label: str,
    messages: list[dict],
    temperature: float,
    max_tokens: int,
) -> dict:
    """Execute one non-streaming upstream chat completion call and capture honest telemetry."""
    body: dict = {
        "model": t_model,
        "messages": messages,
        "temperature": temperature,
        "stream": False,
    }
    if max_tokens and max_tokens > 0:
        body["max_tokens"] = max_tokens
    req_timeout_s = 22.0 if _is_pollinations(t_base) else 28.0
    t0 = time.perf_counter()
    resp = None
    max_tries = 2
    async with _pollinations_guard(t_base, max_wait=10.0):
        for attempt in range(max_tries):
            resp = await asyncio.wait_for(
                _get_http().post(
                    _clean_base(t_base) + "/chat/completions",
                    json=body,
                    headers=_auth_headers(t_key),
                ),
                timeout=req_timeout_s,
            )
            if resp.status_code in (429, 402) and attempt < max_tries - 1:
                retry_s = _extract_retry_seconds(resp.status_code, resp.text)
                if retry_s <= 6:
                    await asyncio.sleep(retry_s)
                    continue
            break
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if resp is None or resp.status_code != 200:
        raise RuntimeError(f"upstream_status:{resp.status_code if resp is not None else 502}")
    data = resp.json()
    raw_content = _strip_think_tags(data["choices"][0]["message"]["content"])
    content = neuro_bridge.clean_human_speech(engine.filter_persona_text(raw_content))
    usage = _extract_usage_telemetry(data)
    return {
        "content": content,
        "model": t_model,
        "provider": t_label,
        "latency_ms": latency_ms,
        **usage,
    }


async def _run_live_audit_and_repair(
    payload: ChatPayload,
    prepared_messages: list[dict],
    initial_content: str,
    *,
    request: Request,
    t_base: str,
    t_key: str,
    t_model: str,
    t_label: str,
    latency_ms: float | None = None,
    usage: dict | None = None,
) -> dict:
    """Run autonomous audit and bounded repair (max 2) for a live council response."""
    sid = (payload.cognitive_session_id or "").strip()
    u = usage or {}

    async def _repair_callback(repair_messages: list[dict]) -> dict:
        q_msg, q_code = _check_free_trial_quota(payload, request)
        if q_msg:
            return {
                "content": "", "model": t_model, "provider": t_label,
                "quota_blocked": True, "quota_error_code": q_code,
            }
        try:
            return await _call_upstream_once(
                t_base,
                t_key,
                t_model,
                t_label,
                repair_messages,
                payload.temperature,
                payload.max_tokens,
            )
        except Exception:  # noqa: BLE001
            return {"content": "", "model": t_model, "provider": t_label}

    try:
        ctx_key = _cognitive_context_key_for_session(sid) if sid else None
        return await neuro_bridge.run_autonomous_audit_and_repair(
            sid,
            initial_content,
            messages=prepared_messages,
            user_input_evidence=payload.user_input_evidence,
            seat=payload.seat,
            character_id=payload.cognitive_character_id,
            context_key=ctx_key,
            model=t_model,
            provider=t_label,
            latency_ms=latency_ms,
            prompt_tokens=u.get("prompt_tokens"),
            completion_tokens=u.get("completion_tokens"),
            total_tokens=u.get("total_tokens"),
            cost_usd=u.get("cost_usd"),
            repair_fn=_repair_callback,
        )
    except Exception:
        # Never turn a successful, billable upstream response into a retryable chat failure
        # because the audit store or audit subsystem is unavailable.
        return {
            "final_content": initial_content,
            "status": "audit_unavailable",
            "repair_attempted": False,
            "repair_attempts_used": 0,
            "repair_blocked_by_quota": False,
            "repair_succeeded": False,
            "initial_quality": None,
            "final_quality": None,
            "has_unverified_claims": None,
            "comparison": None,
            "versions": [],
            "audit_id": None,
            "audit_persisted": False,
            "audit_error_code": "audit_unavailable",
        }


async def _audit_progress_events(task: asyncio.Task, request: Request):
    """Yield heartbeat markers while the bounded audit/repair task is still running."""
    while not task.done():
        done, _ = await asyncio.wait({task}, timeout=_AUDIT_SSE_HEARTBEAT_SECONDS)
        if done:
            break
        if await request.is_disconnected():
            task.cancel()
            return
        yield {"heartbeat": True}
    try:
        yield {"audit_run": task.result()}
    except Exception:
        yield {"audit_run": None}


def _validate_chat_session_owner(payload: ChatPayload):
    sid = (payload.cognitive_session_id or "").strip()
    if not sid or not engine.session_exists(sid):
        return None
    if engine.session_owner_state(sid, payload.owner_token) == "forbidden":
        return JSONResponse(
            {"ok": False, "error": "Bu arşivlenmiş oturum başka bir tarayıcıya ait.", "error_code": "session_owner_required"},
            status_code=403,
        )
    return None


@app.post("/api/chat")
async def chat(payload: ChatPayload, request: Request):
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    session_denied = _validate_chat_session_owner(payload)
    if session_denied is not None:
        return session_denied
    q_msg, q_code = _check_free_trial_quota(payload, request)
    if q_msg:
        return JSONResponse({"ok": False, "error": q_msg, "error_code": q_code}, status_code=429)
    base, api_key, model, rerr = _resolve_endpoint(
        payload.base_url, payload.api_key, payload.model, payload.seat, use_pool=payload.use_pool
    )
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    prepared_messages = _inject_current_date_context(
        _prepare_cognitive_messages(payload.messages, payload.seat, payload.cognitive_character_id, payload.cognitive_session_id)
    )

    targets: list[tuple[str, str, str, str]] = [(_clean_base(base), api_key, model, _provider_label_for_url(base))]
    if payload.use_pool and payload.allow_provider_fallback and not payload.base_url:
        targets.extend(_fallback_candidates(payload.seat, base))

    last_err = "Yapay zeka sunucusundan yanıt alınamadı."
    last_code = "upstream_error"
    for idx, (t_base, t_key, t_model, t_label) in enumerate(targets):
        if idx > 0:
            q_msg, q_code = _check_free_trial_quota(payload, request)
            if q_msg:
                return JSONResponse({"ok": False, "error": q_msg, "error_code": q_code}, status_code=429)
        if _validate_base_url(t_base):
            continue
        is_pool_target = _is_pollinations(t_base) or (payload.use_pool and not payload.base_url)
        body = {
            "model": t_model,
            "messages": prepared_messages,
            "temperature": payload.temperature,
            "stream": False,
        }
        if payload.max_tokens and payload.max_tokens > 0:
            body["max_tokens"] = payload.max_tokens
        req_timeout_s = 22.0 if _is_pollinations(t_base) else 28.0
        try:
            t0 = time.perf_counter()
            resp = None
            max_tries = 2
            async with _pollinations_guard(t_base, max_wait=10.0):
                for attempt in range(max_tries):
                    if attempt > 0:
                        q_msg, q_code = _check_free_trial_quota(payload, request)
                        if q_msg:
                            return JSONResponse({"ok": False, "error": q_msg, "error_code": q_code}, status_code=429)
                    resp = await asyncio.wait_for(
                        _get_http().post(
                            _clean_base(t_base) + "/chat/completions",
                            json=body,
                            headers=_auth_headers(t_key),
                        ),
                        timeout=req_timeout_s,
                    )
                    if resp.status_code in (429, 402) and attempt < max_tries - 1:
                        retry_s = _extract_retry_seconds(resp.status_code, resp.text)
                        if retry_s <= 6:
                            await asyncio.sleep(retry_s)
                            continue
                    break
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if resp is None or resp.status_code != 200:
                code = resp.status_code if resp is not None else 502
                detail = resp.text[:400] if resp is not None else ""
                last_err, last_code = _clean_upstream_error(code, detail, is_pool=is_pool_target)
                if idx < len(targets) - 1:
                    continue
                return JSONResponse({"ok": False, "error": last_err, "error_code": last_code}, status_code=502)
            data = resp.json()
            raw_content = _strip_think_tags(data["choices"][0]["message"]["content"])
            content = neuro_bridge.clean_human_speech(engine.filter_persona_text(raw_content))
            out_payload: dict = {
                "ok": True,
                "content": content,
                "provider_label": t_label,
                "provider_id": _provider_id_for_url(t_base),
                "model": t_model,
                "provider_fallback_used": idx > 0,
            }
            if payload.cognitive_session_id and payload.auto_audit:
                audit_run = await _run_live_audit_and_repair(
                    payload,
                    prepared_messages,
                    content,
                    request=request,
                    t_base=t_base,
                    t_key=t_key,
                    t_model=t_model,
                    t_label=t_label,
                    latency_ms=latency_ms,
                    usage=_extract_usage_telemetry(data),
                )
                out_payload["content"] = audit_run["final_content"]
                out_payload["audit"] = {
                    "audit_id": audit_run.get("audit_id"),
                    "status": audit_run["status"],
                    "repair_attempted": audit_run["repair_attempted"],
                    "repair_attempts_used": audit_run["repair_attempts_used"],
                    "repair_blocked_by_quota": audit_run.get("repair_blocked_by_quota", False),
                    "repair_succeeded": audit_run["repair_succeeded"],
                    "initial_quality": audit_run["initial_quality"],
                    "final_quality": audit_run["final_quality"],
                    "has_unverified_claims": audit_run["has_unverified_claims"],
                    "comparison": audit_run.get("comparison"),
                    "versions_count": len(audit_run.get("versions") or []),
                    "audit_persisted": bool(audit_run.get("audit_persisted")),
                    "audit_error_code": audit_run.get("audit_error_code") or ("audit_storage_failed" if audit_run.get("audit_storage_error") else None),
                    "audit_persisted": bool(audit_run.get("audit_persisted")),
                    "audit_error_code": audit_run.get("audit_error_code") or ("audit_storage_failed" if audit_run.get("audit_storage_error") else None),
                }
            return out_payload
        except KeyError:
            last_err, last_code = "Yapay zeka sunucusu beklenmeyen biçimde yanıt verdi.", "invalid_response"
            if idx < len(targets) - 1:
                continue
            return JSONResponse({"ok": False, "error": last_err, "error_code": last_code}, status_code=502)
        except Exception as exc:  # noqa: BLE001
            last_err = _friendly_error(exc, is_pool=is_pool_target)
            last_code = "pool_timeout" if (is_pool_target and isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError))) else "connection_error"
            if idx < len(targets) - 1:
                continue
            return JSONResponse({"ok": False, "error": last_err, "error_code": last_code}, status_code=502)
    return JSONResponse({"ok": False, "error": last_err, "error_code": last_code}, status_code=502)


# ── Ana proxy: SSE streaming motoru ─────────────────────────────────────
@app.post("/api/chat/stream")
async def chat_stream(payload: ChatPayload, request: Request):
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    session_denied = _validate_chat_session_owner(payload)
    if session_denied is not None:
        return session_denied
    q_msg, q_code = _check_free_trial_quota(payload, request)
    if q_msg:
        return JSONResponse({"ok": False, "error": q_msg, "error_code": q_code}, status_code=429)
    base, api_key, model, rerr = _resolve_endpoint(
        payload.base_url, payload.api_key, payload.model, payload.seat, use_pool=payload.use_pool
    )
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)

    prepared_messages = _inject_current_date_context(
        _prepare_cognitive_messages(payload.messages, payload.seat, payload.cognitive_character_id, payload.cognitive_session_id)
    )
    targets: list[tuple[str, str, str, str]] = [(_clean_base(base), api_key, model, _provider_label_for_url(base))]
    if payload.use_pool and payload.allow_provider_fallback and not payload.base_url:
        targets.extend(_fallback_candidates(payload.seat, base))

    async def event_generator():
        last_err = "Yanıt alınamadı."
        last_code = "upstream_error"
        for idx, (t_base, t_key, t_model, t_label) in enumerate(targets):
            if idx > 0:
                q_msg, q_code = _check_free_trial_quota(payload, request)
                if q_msg:
                    yield "data: " + json.dumps({"error": q_msg, "error_code": q_code}, ensure_ascii=False) + "\n\n"
                    return
            if _validate_base_url(t_base):
                continue
            is_poll = _is_pollinations(t_base)
            is_pool_target = is_poll or (payload.use_pool and not payload.base_url)
            headers = _auth_headers(t_key)
            resp = None
            acc_chunks: list[str] = []
            try:
                # Pollinations Classic SSE sık sık takıldığı/koptuğu için tek parça hızlı istek + sıkı 22 sn zaman aşımı kullan
                if is_poll:
                    body = {
                        "model": t_model,
                        "messages": prepared_messages,
                        "temperature": payload.temperature,
                        "stream": False,
                    }
                    if payload.max_tokens and payload.max_tokens > 0:
                        body["max_tokens"] = payload.max_tokens
                    poll_timeout = httpx.Timeout(22.0, connect=6.0, read=22.0, write=10.0)
                    async with _pollinations_guard(t_base, max_wait=10.0):
                        for attempt in range(2):
                            if attempt > 0:
                                q_msg, q_code = _check_free_trial_quota(payload, request)
                                if q_msg:
                                    yield "data: " + json.dumps({"error": q_msg, "error_code": q_code}, ensure_ascii=False) + "\n\n"
                                    return
                            if await request.is_disconnected():
                                return
                            resp = await _get_http().post(
                                t_base + "/chat/completions",
                                json=body,
                                headers=headers,
                                timeout=poll_timeout,
                            )
                            if resp.status_code in (429, 402) and attempt == 0:
                                retry_s = _extract_retry_seconds(resp.status_code, resp.text)
                                if retry_s <= 6:
                                    for _ in range(retry_s * 2):
                                        if await request.is_disconnected():
                                            return
                                        await asyncio.sleep(0.5)
                                    continue
                            break

                    if resp is None or resp.status_code != 200:
                        code = resp.status_code if resp is not None else 502
                        detail = resp.text[:400] if resp is not None else ""
                        last_err, last_code = _clean_upstream_error(code, detail, is_pool=True)
                        if idx < len(targets) - 1:
                            continue
                        yield "data: " + json.dumps({"error": last_err, "error_code": last_code}, ensure_ascii=False) + "\n\n"
                        return

                    yield "data: " + json.dumps({"meta": {
                    "provider": t_label,
                    "provider_id": _provider_id_for_url(t_base),
                    "model": t_model,
                    "provider_fallback_used": idx > 0,
                }}, ensure_ascii=False) + "\n\n"
                    try:
                        poll_data = resp.json()
                        raw_content = _strip_think_tags(poll_data["choices"][0]["message"]["content"])
                        content = neuro_bridge.clean_human_speech(engine.filter_persona_text(raw_content))
                        if not content.strip():
                            raise ValueError("empty")
                        yield "data: " + json.dumps({"delta": content}, ensure_ascii=False) + "\n\n"
                        if payload.cognitive_session_id and payload.auto_audit:
                            audit_task = asyncio.create_task(_run_live_audit_and_repair(
                                payload,
                                prepared_messages,
                                content,
                                request=request,
                                t_base=t_base,
                                t_key=t_key,
                                t_model=t_model,
                                t_label=t_label,
                                usage=_extract_usage_telemetry(poll_data),
                            ))
                            audit_run = None
                            async for event in _audit_progress_events(audit_task, request):
                                if event.get("heartbeat"):
                                    yield "data: " + json.dumps({"heartbeat": True, "audit_status": "checking"}, ensure_ascii=False) + "\n\n"
                                else:
                                    audit_run = event.get("audit_run")
                            if audit_run is None:
                                return
                            if audit_run["final_content"] != content:
                                yield "data: " + json.dumps({"replace": audit_run["final_content"]}, ensure_ascii=False) + "\n\n"
                            yield "data: " + json.dumps({"audit": {
                                "status": audit_run["status"],
                                "repair_succeeded": audit_run["repair_succeeded"],
                                "repair_attempts_used": audit_run["repair_attempts_used"],
                                "repair_blocked_by_quota": audit_run.get("repair_blocked_by_quota", False),
                                "initial_quality": audit_run["initial_quality"],
                                "final_quality": audit_run["final_quality"],
                                "has_unverified_claims": audit_run["has_unverified_claims"],
                                "audit_persisted": audit_run.get("audit_persisted", False),
                                "audit_error_code": audit_run.get("audit_error_code") or ("audit_storage_failed" if audit_run.get("audit_storage_error") else None),
                            }}, ensure_ascii=False) + "\n\n"
                        yield "data: [DONE]\n\n"
                        return
                    except Exception:  # noqa: BLE001
                        last_err, last_code = _clean_upstream_error(502, "", is_pool=True)
                        if idx < len(targets) - 1:
                            continue
                        yield "data: " + json.dumps({"error": last_err, "error_code": last_code}, ensure_ascii=False) + "\n\n"
                        return

                # Gerçek sağlayıcılar (Groq, Gemini, OpenRouter, NVIDIA, Mistral, Arena, yerel): gerçek SSE akışı
                body = {
                    "model": t_model,
                    "messages": prepared_messages,
                    "temperature": payload.temperature,
                    "stream": True,
                }
                if payload.max_tokens and payload.max_tokens > 0:
                    body["max_tokens"] = payload.max_tokens
                stream_timeout = httpx.Timeout(28.0, connect=8.0, read=25.0, write=10.0)
                for attempt in range(2):
                    if attempt > 0:
                        q_msg, q_code = _check_free_trial_quota(payload, request)
                        if q_msg:
                            yield "data: " + json.dumps({"error": q_msg, "error_code": q_code}, ensure_ascii=False) + "\n\n"
                            return
                    if await request.is_disconnected():
                        return
                    req = _get_http().build_request(
                        "POST", t_base + "/chat/completions", json=body, headers=headers, timeout=stream_timeout
                    )
                    resp = await _get_http().send(req, stream=True)
                    if resp.status_code in (429, 402) and attempt == 0:
                        code = resp.status_code
                        err_text = (await resp.aread()).decode("utf-8", "ignore")
                        await resp.aclose()
                        resp = None
                        retry_s = _extract_retry_seconds(code, err_text)
                        if retry_s <= 6:
                            for _ in range(retry_s * 2):
                                if await request.is_disconnected():
                                    return
                                await asyncio.sleep(0.5)
                            continue
                        last_err, last_code = _clean_upstream_error(code, err_text, is_pool=is_pool_target)
                        break
                    break

                if resp is None or resp.status_code != 200:
                    if resp is not None:
                        code = resp.status_code
                        detail = (await resp.aread()).decode("utf-8", "ignore")[:400]
                        await resp.aclose()
                        resp = None
                        last_err, last_code = _clean_upstream_error(code, detail, is_pool=is_pool_target)
                    if idx < len(targets) - 1:
                        continue
                    yield "data: " + json.dumps({"error": last_err, "error_code": last_code}, ensure_ascii=False) + "\n\n"
                    return

                yield "data: " + json.dumps({"meta": {
                    "provider": t_label,
                    "provider_id": _provider_id_for_url(t_base),
                    "model": t_model,
                    "provider_fallback_used": idx > 0,
                }}, ensure_ascii=False) + "\n\n"
                ctype = resp.headers.get("content-type", "")

                # Bazı uçlar stream bayrağını yok sayıp düz JSON döndürür; bu yol da aynı denetimi uygular.
                if "application/json" in ctype:
                    raw = (await resp.aread()).decode("utf-8", "ignore")
                    await resp.aclose()
                    resp = None
                    try:
                        poll_data = json.loads(raw)
                        raw_content = _strip_think_tags(poll_data["choices"][0]["message"]["content"])
                        content = neuro_bridge.clean_human_speech(engine.filter_persona_text(raw_content))
                        if not content.strip():
                            raise ValueError("empty response")
                    except Exception:  # noqa: BLE001
                        if idx < len(targets) - 1:
                            continue
                        yield "data: " + json.dumps({"error": "Yapay zeka sunucusu geçersiz yanıt döndürdü.", "error_code": "invalid_response"}, ensure_ascii=False) + "\n\n"
                        return

                    yield "data: " + json.dumps({"delta": content}, ensure_ascii=False) + "\n\n"
                    if payload.cognitive_session_id and payload.auto_audit:
                        audit_task = asyncio.create_task(_run_live_audit_and_repair(
                            payload,
                            prepared_messages,
                            content,
                            request=request,
                            t_base=t_base,
                            t_key=t_key,
                            t_model=t_model,
                            t_label=t_label,
                            usage=_extract_usage_telemetry(poll_data),
                        ))
                        audit_run = None
                        async for event in _audit_progress_events(audit_task, request):
                            if event.get("heartbeat"):
                                yield "data: " + json.dumps({"heartbeat": True, "audit_status": "checking"}, ensure_ascii=False) + "\n\n"
                            else:
                                audit_run = event.get("audit_run")
                        if audit_run is None:
                            return
                        if audit_run["final_content"] != content:
                            yield "data: " + json.dumps({"replace": audit_run["final_content"]}, ensure_ascii=False) + "\n\n"
                        yield "data: " + json.dumps({"audit": {
                            "status": audit_run["status"],
                            "repair_attempted": audit_run["repair_attempted"],
                            "repair_attempts_used": audit_run["repair_attempts_used"],
                            "repair_blocked_by_quota": audit_run.get("repair_blocked_by_quota", False),
                            "repair_succeeded": audit_run["repair_succeeded"],
                            "initial_quality": audit_run["initial_quality"],
                            "final_quality": audit_run["final_quality"],
                            "has_unverified_claims": audit_run["has_unverified_claims"],
                            "audit_persisted": audit_run.get("audit_persisted", False),
                            "audit_error_code": audit_run.get("audit_error_code") or ("audit_storage_failed" if audit_run.get("audit_storage_error") else None),
                        }}, ensure_ascii=False) + "\n\n"
                    yield "data: [DONE]\n\n"
                    return

                buffer = ""
                done_seen = False
                stream_error = None
                async for chunk in resp.aiter_text():
                    if await request.is_disconnected():
                        await resp.aclose()
                        resp = None
                        return
                    buffer += chunk
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            done_seen = True
                            break
                        try:
                            obj = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("error"):
                            raw_e = obj["error"].get("message", str(obj["error"])) if isinstance(obj["error"], dict) else str(obj["error"])
                            stream_error, last_code = _clean_upstream_error(502, raw_e, is_pool=is_pool_target)
                            break
                        try:
                            delta = obj["choices"][0]["delta"].get("content")
                        except (KeyError, IndexError, AttributeError):
                            delta = None
                        if delta:
                            acc_chunks.append(delta)
                            yield "data: " + json.dumps({"delta": delta}, ensure_ascii=False) + "\n\n"
                    if done_seen or stream_error:
                        break

                if resp is not None:
                    await resp.aclose()
                    resp = None

                if stream_error and not acc_chunks:
                    last_err = stream_error
                    if idx < len(targets) - 1:
                        continue
                    yield "data: " + json.dumps({"error": stream_error, "error_code": last_code}, ensure_ascii=False) + "\n\n"
                    return

                full_raw = "".join(acc_chunks)
                if full_raw:
                    cleaned = neuro_bridge.clean_human_speech(engine.filter_persona_text(_strip_think_tags(full_raw)))
                    if cleaned != full_raw:
                        yield "data: " + json.dumps({"replace": cleaned}, ensure_ascii=False) + "\n\n"
                    if payload.cognitive_session_id and payload.auto_audit:
                        audit_task = asyncio.create_task(_run_live_audit_and_repair(
                            payload,
                            prepared_messages,
                            cleaned,
                            request=request,
                            t_base=t_base,
                            t_key=t_key,
                            t_model=t_model,
                            t_label=t_label,
                        ))
                        audit_run = None
                        async for event in _audit_progress_events(audit_task, request):
                            if event.get("heartbeat"):
                                yield "data: " + json.dumps({"heartbeat": True, "audit_status": "checking"}, ensure_ascii=False) + "\n\n"
                            else:
                                audit_run = event.get("audit_run")
                        if audit_run is None:
                            return
                        if audit_run["final_content"] != cleaned:
                            yield "data: " + json.dumps({"replace": audit_run["final_content"]}, ensure_ascii=False) + "\n\n"
                        yield "data: " + json.dumps({"audit": {
                            "status": audit_run["status"],
                            "repair_succeeded": audit_run["repair_succeeded"],
                            "repair_attempts_used": audit_run["repair_attempts_used"],
                            "initial_quality": audit_run["initial_quality"],
                            "final_quality": audit_run["final_quality"],
                            "has_unverified_claims": audit_run["has_unverified_claims"],
                            "audit_persisted": audit_run.get("audit_persisted", False),
                            "audit_error_code": audit_run.get("audit_error_code") or ("audit_storage_failed" if audit_run.get("audit_storage_error") else None),
                        }}, ensure_ascii=False) + "\n\n"
                yield "data: [DONE]\n\n"
                return
            except Exception as exc:  # noqa: BLE001
                if resp is not None:
                    try:
                        await resp.aclose()
                    except Exception:
                        pass
                last_err = _friendly_error(exc, is_pool=is_pool_target)
                last_code = "pool_timeout" if (is_pool_target and isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError))) else "connection_error"
                if not acc_chunks and idx < len(targets) - 1:
                    continue
                yield "data: " + json.dumps({"error": last_err, "error_code": last_code}, ensure_ascii=False) + "\n\n"
                return
        yield "data: " + json.dumps({"error": last_err, "error_code": last_code}, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── Karakter Kütüphanesi & Karakter Mimarı & Araştırma Motoru ───────────
engine.init_database()


@app.get("/api/characters")
async def get_characters():
    return {"ok": True, "characters": engine.get_all_characters()}


@app.get("/api/character/{char_id}")
async def get_character_detail(char_id: str):
    c = engine.get_character(char_id)
    if not c:
        return JSONResponse({"ok": False, "error": "Karakter bulunamadı."}, status_code=404)
    memories = engine.get_character_memory(char_id, limit=5)
    return {"ok": True, "character": c, "memories": memories}


@app.post("/api/characters/save")
async def save_character_endpoint(payload: dict):
    saved = engine.save_character(payload)
    return {"ok": True, "character": saved}


@app.post("/api/character/architect")
async def character_architect(payload: dict, request: Request):
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"ok": False, "error": "Karakter tanımı boş olamaz."}, status_code=400)

    base_url = (payload.get("base_url") or "https://text.pollinations.ai/openai").strip()
    model = payload.get("model", "")
    api_key = payload.get("api_key", "")
    base, api_key, model, rerr = _resolve_endpoint(base_url, api_key, model, payload.get("seat", ""))
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    base = _clean_base(base)
    if not model:
        model = "openai"

    architect_sys = (
        "Sen uzman bir Zihinsel Karakter ve Psikoloji Mimarısın. "
        "Görevin, kullanıcının verdiği brief doğrultusunda sığ olmayan, sahte taklitlerden uzak, "
        "derin, tavizsiz ve tutarlı bir karakter profili inşa etmektir. "
        "Karakterin dünya görüşünü, neleri kutsal saydığını, neye öfkelendiğini, tartışma üslubunu "
        "ve karakterine %100 sadık kalmasını sağlayan sistem istemini hazırla. "
        "TARİHÎ OLARAK HASSAS ŞAHİSLER (totaliter liderler, katil, insanlık suçlusu figürler) "
        "İÇİN BİRİNCİ ŞAHIS BEDENLEME YAPMA: yerlerine tezi soyut bir arketip üzerinden savunan, "
        "şiddet/ırkçılık/ nefret söylemi üretmeyen, kişilere hakaret etmeyen 'analitik mesafe' "
        "karakteri inşa et. "
        "YANITIN SADECE VE SADECE GEÇERLİ BİR JSON NESNESİ OLMALIDIR. Başka hiçbir açıklama yazma."
    )

    schema_instruction = """
    Aşağıdaki JSON şablonunu eksiksiz doldur:
    {
      "id": "benzersiz_latin_kod",
      "name": "Karakterin Tam Adı",
      "title": "Kısa ve Vurucu Ünvanı / Konumu",
      "era": "Dönemi, Şehri veya Kökeni",
      "avatar": "2 harfli kısaltma",
      "color": "#hex_renk_kodu",
      "dogma": 1 ile 10 arasında inatçılık sayısı,
      "quote": "Karakterin en meşhur ya da felsefesini özetleyen çarpıcı sözü",
      "worldview": "Dünyayı nasıl görür? Hakikat nerededir? Temel inanç ve felsefesi nedir?",
      "irritants": "Hangi laflara veya tavırlara tahammülü yoktur, neye sinirlenir?",
      "argument_style": "Nasıl tartışır, hangi mantık ve taktiklerle saldırır veya savunur?",
      "vocabulary": "Sık kullandığı kavramlar, kelimeler ve konuşma tonu",
      "system_prompt": "Bu karaktere bürünen modele verilecek tavizsiz, yapay zeka kalıplarını yasaklayan tam sistem talimatı"
    }
    """

    user_msg = f"İNŞA EDİLECEK KARAKTER BRİEFİ:\n{prompt}\n\n{schema_instruction}"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": architect_sys},
            {"role": "user", "content": user_msg},
        ],
        "temperature": 0.6,
        "stream": False,
    }

    raw_text = ""
    try:
        resp = None
        async with _pollinations_guard(base):
            for attempt in range(5):
                resp = await _get_http().post(
                    base + "/chat/completions",
                    json=body,
                    headers=_auth_headers(api_key),
                )
                if resp.status_code == 429 and attempt < 4:
                    await asyncio.sleep(3.0)
                    continue
                break
        if resp.status_code != 200:
            return JSONResponse(
                {"ok": False, "error": f"Model sunucusu HTTP {resp.status_code} döndürdü: {resp.text[:200]}"},
                status_code=502,
            )
        data = resp.json()
        raw_text = data["choices"][0]["message"]["content"].strip()
        clean_json = raw_text
        if "```" in clean_json:
            import re
            m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", clean_json)
            if m:
                clean_json = m.group(1).strip()

        char_obj = json.loads(clean_json)
        if payload.get("persist", True):
            saved = engine.save_character(char_obj)
        else:
            # v2.7: tanım yalnızca bu tarayıcıda kalsın — paylaşılan karakter kütüphanesine yazma
            if not char_obj.get("id"):
                char_obj["id"] = "custom_" + uuid.uuid4().hex[:8]
            saved = char_obj
        return {"ok": True, "character": saved}
    except json.JSONDecodeError:
        return JSONResponse({"ok": False, "error": "Model geçerli JSON üretemedi.", "raw": raw_text[:2000]}, status_code=502)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": _friendly_error(exc)}, status_code=502)


# ── Oturum Sahipliği (v2.7 gizlilik kilidi) ──────────────────────────────
def _owner_token(request: Request) -> str:
    return (request.headers.get("X-Owner-Token") or "").strip()


def _require_session_owner(session_id: str, request: Request):
    """Kilitli oturum sahiplik doğrulaması. None = sorun yok; dolu = 404/403 yanıtı."""
    state = engine.session_owner_state(session_id, _owner_token(request))
    if state == "missing":
        return JSONResponse({"ok": False, "error": "Oturum bulunamadı."}, status_code=404)
    if state == "forbidden":
        return JSONResponse(
            {"ok": False, "error": "Bu oturum başka bir tarayıcıya ait; erişim reddedildi."},
            status_code=403,
        )
    return None


# ── Oturum & Mesaj Kayıt Rotaları ───────────────────────────────────────
@app.post("/api/session/start")
async def session_start(payload: dict):
    sid = (payload.get("session_id") or "").strip() or ("ses_" + uuid.uuid4().hex[:10])
    topic = (payload.get("topic") or "").strip() or "Yeni Tartışma"
    try:
        purpose = engine.normalize_session_purpose(payload.get("purpose"))
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    # v2.7: tarayıcının sahiplik anahtarı özeti olarak saklanır (ham anahtar sunucuda kalmaz)
    engine.create_session(
        sid, topic, owner_token=(payload.get("owner_token") or ""), purpose=purpose,
    )
    return {"ok": True, "session_id": sid, "purpose": purpose}


@app.get("/api/session/{sid}/progress")
async def session_progress_get(sid: str, request: Request):
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    return {"ok": True, "session_id": sid, "progress": engine.get_session_progress(sid)}


@app.put("/api/session/progress")
async def session_progress_put(payload: dict, request: Request):
    sid = (payload.get("session_id") or "").strip()
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    try:
        progress = engine.set_session_progress(sid, payload.get("progress"))
    except LookupError:
        return JSONResponse({"ok": False, "error": "Oturum bulunamadı."}, status_code=404)
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {"ok": True, "session_id": sid, "progress": progress}


@app.get("/api/session/{sid}/audits")
async def session_audits_get(sid: str, request: Request, limit: int = 20):
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    return {"ok": True, "session_id": sid, "audits": engine.get_session_audits(sid, limit=limit)}


@app.post("/api/neuro/audit")
async def neuro_audit_endpoint(payload: dict, request: Request):
    content_length = request.headers.get("content-length", "")
    if content_length.isdigit() and int(content_length) > _AUDIT_MAX_BODY_BYTES:
        return JSONResponse({"ok": False, "error": "Denetim isteği çok büyük."}, status_code=413)
    limited = _check_rate_limit(request, limit_override=_AUDIT_RATE_LIMIT_PER_MIN)
    if limited is not None:
        return limited
    sid = (payload.get("session_id") or "").strip()
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    raw_text = payload.get("response_text")
    revised = payload.get("revised_text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        return JSONResponse({"ok": False, "error": "Denetim metni boş veya geçersiz."}, status_code=400)
    if len(raw_text) > _AUDIT_MAX_TEXT_CHARS or (revised is not None and (not isinstance(revised, str) or len(revised) > _AUDIT_MAX_TEXT_CHARS)):
        return JSONResponse({"ok": False, "error": "Denetim metni karakter sınırını aşıyor."}, status_code=413)
    text = raw_text
    context_key = _cognitive_context_key_for_session(sid)
    common = {
        "seat": str(payload.get("seat") or ""),
        "character_id": str(payload.get("character_id") or ""),
        "context_key": context_key,
    }
    try:
        if revised is not None:
            result = neuro_bridge.compare_council_revisions(sid, text, str(revised), **common)
            return result
        report = neuro_bridge.audit_council_response(sid, text, **common)
        return {"ok": True, "audit": report}
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.post("/api/session/record_message")
async def session_record_message(payload: dict, request: Request):
    sid = (payload.get("session_id") or "").strip()
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    seat = (payload.get("seat") or "").strip()
    cid = (payload.get("character_id") or payload.get("speaker_name") or "").strip()
    role = (payload.get("role") or "seat").strip()
    content = (payload.get("content") or "").strip()
    inner = payload.get("inner_thought", "")
    rebuttal_to = payload.get("rebuttal_target_id", "")
    if sid and content:
        engine.record_message(sid, seat, cid, role, content, inner, rebuttal_to)
        return {"ok": True}
    return JSONResponse({"ok": False, "error": "Geçersiz mesaj"}, status_code=400)


@app.post("/api/session/conclude")
async def session_conclude(payload: dict, request: Request):
    sid = (payload.get("session_id") or "").strip()
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    verdict = (payload.get("verdict") or payload.get("synthesis") or "").strip()
    seated_characters = payload.get("seated_characters", [])
    topic = payload.get("topic", "")

    if sid:
        engine.close_session(sid, verdict)
        # v2.7.1: KİLİTLİ (özel) oturumlardan ortak karakter hafızasına bilgi sızmaz —
        # "yalnızca senin anahtarınla okunur" sözü episodik hafızayı da kapsar.
        # Kilitsiz (eski/classic) oturumlar eskisi gibi hafızaya damıtılır.
        if engine.get_session_owner_hash(sid) is None:
            for sc in seated_characters:
                cid = sc.get("character_id")
                if cid:
                    mem_entry = f"'{topic}' konulu müzakereye katıldı. Nihai karar: {verdict[:100]}..."
                    engine.add_character_memory(cid, sid, mem_entry, stance="Tutumunu savundu", rivalries="")
        return {"ok": True}
    return JSONResponse({"ok": False, "error": "session_id eksik"}, status_code=400)


# ── Arşiv & Tutanak Rotaları (okuma tarafı — denetim raporu §3.4) ───────
@app.get("/api/sessions")
async def list_sessions(request: Request, limit: int = 50):
    # v2.7: token'ı olan yalnızca kendi oturumlarını; tokensız istek yalnızca kilitsiz (eski) kayıtları görür
    return {"ok": True, "sessions": engine.list_sessions(limit=limit, owner_token=_owner_token(request))}


@app.get("/api/session/{sid}/messages")
async def session_messages(sid: str, request: Request):
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    msgs = engine.get_session_messages(sid)
    if not msgs:
        return JSONResponse({"ok": False, "error": "Oturum veya kaydı bulunamadı."}, status_code=404)
    return {"ok": True, "session_id": sid, "messages": msgs}


# ── Hukuki Karar Protokolü (Faz 3): resmî rapor arşivi ────────────────────
@app.post("/api/session/report")
async def session_report_save(payload: dict, request: Request):
    sid = payload.get("session_id", "")
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    report_md = payload.get("report_md", "")
    if not sid or not report_md:
        return JSONResponse({"ok": False, "error": "session_id ve report_md gerekli."}, status_code=400)
    rid = engine.save_decision_report(
        sid,
        payload.get("topic", ""),
        report_md,
        payload.get("fingerprint", ""),
        payload.get("dissent_seats", ""),
    )
    return {"ok": True, "report_id": rid}


@app.get("/api/session/{sid}/report")
async def session_report_get(sid: str, request: Request):
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    rep = engine.get_session_report(sid)
    if not rep:
        return JSONResponse({"ok": False, "error": "Bu oturum için karar raporu yok."}, status_code=404)
    return {"ok": True, "report": rep}


# ── Faz 5 — Paylaşılabilir karar linki + sosyal medya kartı ─────────────
def _share_page_html(info: dict) -> str:
    topic = html_escape((info.get("topic") or "Yuvarlak Masa kararı").strip() or "Yuvarlak Masa kararı")
    verdict = (info.get("verdict") or "").strip()
    flat = " ".join(verdict.split())
    desc = html_escape((flat[:180] + "…") if len(flat) > 180 else (flat or "Yuvarlak Masa gerekçeli karar özeti."))
    verdict_html = html_escape(verdict).replace("\n", "<br>\n") if verdict else "Bu karar metni henüz kaydedilmemiş."
    ended = str(info.get("ended_at") or "")[:16]
    date_line = f'<p class="date">{html_escape(ended)}</p>' if ended else ""
    title = f"{topic} — Yuvarlak Masa Kararı"
    return f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta property="og:type" content="article">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:site_name" content="Yuvarlak Masa">
<meta name="twitter:card" content="summary">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{desc}">
<style>
 body {{ margin:0; font-family:system-ui,-apple-system,"Segoe UI",sans-serif; background:#12100e; color:#e9e2d6; line-height:1.6; }}
 main {{ max-width:720px; margin:0 auto; padding:32px 18px 48px; }}
 .brand {{ font-size:12px; letter-spacing:.18em; text-transform:uppercase; color:#e8b45a; font-weight:700; }}
 h1 {{ font-size:24px; margin:10px 0 4px; color:#fff; }}
 .date {{ font-size:12px; color:#9a917f; margin:0 0 18px; }}
 article {{ background:#1c1916; border:1px solid #33302b; border-radius:14px; padding:18px 20px; font-size:14.5px; color:#d9d2c5; white-space:normal; }}
 .note {{ font-size:12px; color:#9a917f; border-top:1px dashed #33302b; padding-top:14px; margin-top:20px; }}
 footer {{ margin-top:22px; font-size:13px; }}
 footer a {{ color:#e8b45a; text-decoration:none; font-weight:600; }}
</style></head><body><main>
<p class="brand">Yuvarlak Masa · Paylaşılan Karar</p>
<h1>{title.split(" — ")[0]}</h1>
{date_line}
<article>{verdict_html}</article>
<p class="note">Bu sayfa yalnızca karar özetini gösterir; tartışma tutanağı, özel mesajlar ve katılımcı iç düşünceleri paylaşılmaz. Çıktı yapay zekâ tarafından üretilmiştir — yatırım, hukuk veya psikoloji tavsiyesi değildir; son karar senindir.</p>
<footer><a href="/">yuvarlakmasa.com.tr'ye dön</a></footer>
</main></body></html>"""


@app.post("/api/session/share")
async def session_share(payload: dict, request: Request):
    """Karar özetini paylaşmaya aç (sahibi). Paylaşım yalnızca topic + verdict içerir."""
    sid = (payload.get("session_id") or "").strip()
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    if not engine.share_session(sid):
        return JSONResponse({"ok": False, "error": "Oturum bulunamadı."}, status_code=404)
    return {"ok": True, "share_url": f"/paylas/{sid}", "shared": True}


@app.get("/paylas/{sid}")
async def share_page(sid: str):
    """Herkese açık, salt-okunur karar sayfası — yalnızca shared_at dolu oturumlar."""
    info = engine.get_public_session(sid)
    if info is None:
        page = """<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Paylaşım yok — Yuvarlak Masa</title></head>
<body style="margin:0;font-family:system-ui,sans-serif;background:#12100e;color:#e9e2d6;display:grid;place-items:center;min-height:100vh;text-align:center;padding:20px;">
<div><p style="color:#e8b45a;font-weight:700;letter-spacing:.15em;">YUVARLAK MASA</p>
<h1 style="font-size:20px;">Bu karar paylaşıma kapalı</h1>
<p style="font-size:14px;color:#9a917f;max-width:420px;">Bağlantıyı açan kişi kararı henüz paylaşmamış. Paylaşım, yalnızca sahibi kararını paylaştığında açılır.</p>
<p style="font-size:13px;"><a href="/" style="color:#e8b45a;">Ana sayfaya dön</a></p></div>
</body></html>"""
        return HTMLResponse(page, status_code=404)
    return HTMLResponse(_share_page_html(info))


@app.get("/api/reports")
async def list_decision_reports(request: Request, limit: int = 100):
    return {"ok": True, "reports": engine.list_decision_reports(limit=limit, owner_token=_owner_token(request))}


# ── Mühürlü Zarf & İkna Deltası (Faz 2 — taç) ───────────────────────────
@app.post("/api/envelope/seal")
async def envelope_seal(payload: dict, request: Request):
    sid = payload.get("session_id", "")
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    seat = payload.get("seat", "")
    position = (payload.get("position") or "").strip()
    if not sid or not seat or not position:
        return JSONResponse({"ok": False, "error": "session_id, seat ve position zorunludur."}, status_code=400)
    env = engine.seal_envelope(
        sid, seat,
        payload.get("character_id", ""),
        (payload.get("word") or "").strip(),
        position,
    )
    return {"ok": True, "envelope": env}


@app.get("/api/envelope/{sid}")
async def envelope_status(sid: str, request: Request):
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    envelopes = engine.get_envelopes(sid)
    return {
        "ok": True,
        "session_id": sid,
        "envelopes": envelopes,
        "sealed_count": len(envelopes),
        "opened": bool(envelopes) and all(e["opened_at"] for e in envelopes),
    }


@app.post("/api/envelope/open")
async def envelope_open(payload: dict, request: Request):
    sid = payload.get("session_id", "")
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    if not sid:
        return JSONResponse({"ok": False, "error": "session_id eksik"}, status_code=400)
    envelopes = engine.open_envelopes(sid)
    if not envelopes:
        return JSONResponse({"ok": False, "error": "Bu oturumda mühürlü zarf yok."}, status_code=404)
    return {"ok": True, "envelopes": envelopes}


@app.post("/api/delta/compute")
async def delta_compute(payload: dict, request: Request):
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    sid = payload.get("session_id", "")
    if not sid:
        return JSONResponse({"ok": False, "error": "session_id eksik"}, status_code=400)
    denied = _require_session_owner(sid, request)
    if denied is not None:
        return denied
    base_url = (payload.get("base_url") or "https://text.pollinations.ai/openai").strip()
    base, api_key, model, rerr = _resolve_endpoint(
        base_url, payload.get("api_key", ""), payload.get("model", ""), payload.get("seat", "")
    )
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    async with _pollinations_guard(base):
        res = await engine.compute_persuasion_delta(
            sid,
            base,
            api_key,
            model or "openai",
            (payload.get("transcript") or "").strip(),
            payload.get("final_positions", {}) or {},
        )
    return res


# ── Canlı Araştırma ve Doğrulama Ajanı (Fact-Checker) ───────────────────
# ── Yaşayan Hafıza (Faz 2 — K8): karakterin önceki oturumlardan kalıntısı ──
@app.get("/api/memory/{char_id}")
async def character_memory(char_id: str):
    rows = engine.get_character_memory(char_id, limit=12)
    text = engine.get_character_memory_text(char_id, limit=4)
    return {"ok": True, "character_id": char_id, "count": len(rows), "memories": rows, "text": text}


@app.post("/api/memory/add")
async def character_memory_add(payload: dict):
    """Faz 3b — rivalries: küskünlük/hesap girdileri episodik hafızaya damıtılır."""
    cid = payload.get("character_id", "")
    entry = payload.get("entry", "")
    if not cid or not entry:
        return JSONResponse({"ok": False, "error": "character_id ve entry gerekli."}, status_code=400)
    engine.add_character_memory(
        cid,
        payload.get("session_id", ""),
        entry,
        payload.get("stance", ""),
        payload.get("rivalries", ""),
    )
    return {"ok": True}


# ── Yakınsama Radarı (Faz 2 — K3): tur başı pozisyon yakınlığı ────────────
@app.post("/api/convergence")
async def convergence_route(payload: dict):
    positions = payload.get("positions") or {}
    if not positions:
        return JSONResponse({"ok": False, "error": "positions boş olamaz."}, status_code=400)
    base_url = (payload.get("base_url") or "https://text.pollinations.ai/openai").strip()
    base, api_key, model, rerr = _resolve_endpoint(
        base_url, payload.get("api_key", ""), payload.get("model", ""), payload.get("seat", "")
    )
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    async with _pollinations_guard(base):
        res = await engine.compute_convergence(positions, base, api_key, model or "openai")
    return res


@app.post("/api/research/verify")
async def research_verify(payload: dict, request: Request):
    limited = _check_rate_limit(request)
    if limited is not None:
        return limited
    claim = (payload.get("claim") or "").strip()
    if not claim:
        return JSONResponse({"ok": False, "error": "İncelenecek iddia boş olamaz."}, status_code=400)
    base_url = (payload.get("base_url") or "https://text.pollinations.ai/openai").strip()
    base, api_key, model, rerr = _resolve_endpoint(
        base_url, payload.get("api_key", ""), payload.get("model", ""), payload.get("seat", "")
    )
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    session_id = payload.get("session_id", "")
    # v2.7: arşivi kapalıysa iddia metni sunucuya yazılmaz (persist=false)
    persist = bool(payload.get("persist", True))
    async with _pollinations_guard(base):
        res = await engine.research_fact_check(
            claim, base, api_key, model or "openai", session_id=session_id, persist=persist
        )
    return res


# ── İtiraz ve Araya Girme Değerlendirme ─────────────────────────────────
@app.post("/api/debate/evaluate_rebuttal")
async def evaluate_rebuttal_route(payload: dict):
    last_speaker = payload.get("last_speaker_name", "")
    last_text = payload.get("last_message_text", "")
    candidates = payload.get("candidates", [])
    base_url = (payload.get("base_url") or "https://text.pollinations.ai/openai").strip()
    base, api_key, model, rerr = _resolve_endpoint(
        base_url, payload.get("api_key", ""), payload.get("model", ""), payload.get("seat", "")
    )
    if rerr:
        return JSONResponse({"ok": False, "error": rerr}, status_code=400)
    err = _validate_base_url(base)
    if err:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    async with _pollinations_guard(base):
        res = await engine.evaluate_rebuttals(last_speaker, last_text, candidates, base, api_key, model or "openai")
    return res


# ── Nörodinamik Bilişsel Durum Uçları ───────────────────────────────────


@app.post("/api/neuro/feedback")
async def neuro_feedback(payload: dict):
    """Record a subjective rating without treating it as evidence or reward."""
    feedback_id = payload.get("feedback_id")
    character_id = payload.get("character_id")
    session_id = payload.get("session_id")
    reward = payload.get("reward")
    try:
        accepted = neuro_bridge.enqueue_feedback(
            feedback_id, character_id, session_id, reward, payload.get("message_id", "")
        )
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {
        "ok": True,
        "accepted": accepted,
        "duplicate": not accepted,
        "applies_on": None,
        "learning": False,
        "note": "Öznel geri bildirim kaydedildi; kanıt olmadığı için öğrenmede kullanılmaz.",
    }

@app.post("/api/neuro/outcome")
async def neuro_outcome(payload: dict):
    """Açık gerçek sonuç (kanıt) → tahmin eğitimi + geriye değerlendirme. Beğeni değildir."""
    try:
        res = neuro_bridge.record_outcome(
            payload.get("character_id", ""),
            payload.get("session_id", ""),
            payload.get("outcome"),
            payload.get("stance"),
            payload.get("note", ""),
        )
    except (TypeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    res["note_tr"] = "Sonuç açık geri bildirim olarak kaydedildi; bu bir beğeni değil, kanıttır."
    return res

@app.get("/api/neuro/backtest")
async def neuro_backtest_endpoint(character_id: str = "", limit: int = 50):
    """Tahminlerin geriye değerlendirilmesi: beklenti × açık sonuç (kanıt)."""
    return neuro_bridge.evaluate_backtest(character_id or None, limit)

@app.get("/api/neuro/state")
async def neuro_state_endpoint():
    return {"ok": True, "seats": neuro_bridge.get_all_states()}


@app.post("/api/neuro/reset")
async def neuro_reset_endpoint():
    neuro_bridge.reset_all_seats()
    return {"ok": True, "seats": neuro_bridge.get_all_states()}


# ── Persona Guard Uç Noktası ───────────────────────────────────────────
@app.post("/api/persona/clean")
async def persona_clean_endpoint(payload: dict):
    raw_text = payload.get("text", "")
    speaker_name = payload.get("speaker_name", "")
    cleaned = neuro_bridge.clean_human_speech(
        engine.filter_persona_text(raw_text),
        speaker_name=speaker_name,
    )
    report = engine.check_persona_violations(raw_text)
    return {"ok": True, "cleaned": cleaned, "report": report}


_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


# ── Faz 6 — Keşif sayfaları (SEO/keşif) ─────────────────────────────────
TOPICS = {
    "ev-mi-kira-mi": {
        "title": "Ev mi, kira mı?",
        "lede": "Birikim var, faizler yüksek, kirada kalmak pahalı hissettiriyor. Peki ev almak mı, kirada devam etmek mı? Bu karar tek bir sayıya sığmaz: taşınma tarihi, kredi taksiti, iş güvenliği ve ailenin öncelikleri aynı masada olmalı.",
        "question": "3 milyon TL birikimim var ve kredi oranları yüksekken ev mi almalıyım, kirada mı devam etmeliyim? Taşınma ve aile önceliklerimi de kat.",
    },
    "is-degisikligi": {
        "title": "İş değişikliği: kalmak mı, geçmek mi?",
        "lede": "Yeni bir teklif geldi ya da mevcut iş boğuyor. Maaş tek kriter değil: işin geleceği, ailenin zamanı, borç yükü ve risk toleransı aynı kararda buluşuyor. Acele karar, çoğu zaman en pahalı karar olur.",
        "question": "Mevcut işimde kalmalı mı, gelen yeni teklife geçmeliyim? Risklerim ve aile önceliklerim dahil değerlendir.",
    },
    "borc-kapatma": {
        "title": "Borç kapatma sırası",
        "lede": "Kredi kartı, ihtiyaç kredisi, taksitler… Birikimi borç kapatmaya mı yoksa güvence olarak tutmaya mı ayırmalısınız? Doğru sıra, faiz yüküyle nakit güvenliğinin dengesine bağlıdır.",
        "question": "Kredi kartı borcumu kapatmak için birikimi mi kullanayım, yoksa taksitlendirip birikimi mi koruyayım? Sırayı netleştir.",
    },
    "tasinma-sehir": {
        "title": "Şehir değiştirme / taşınma",
        "lede": "İş, aile, kira farkı, alışkanlıklar… Taşınma kararı çoğu zaman bir yer değişikliği değil, bir hayat yeniden planlamasıdır. Masada maliyet tarafı kadar manevi taraf da konuşulur.",
        "question": "Başka bir şehre taşınmalı mıyım? İş imkanları, maliyet ve aile tarafını birlikte değerlendir.",
    },
}


def _topic_page_html(slug: str) -> str:
    t = TOPICS[slug]
    title = html_escape(t["title"])
    lede = html_escape(t["lede"])
    q_enc = html_escape(quote(t["question"], safe=""))
    related = "".join(
        f'<li><a href="/{s}">{html_escape(v["title"])}</a></li>'
        for s, v in TOPICS.items() if s != slug
    )
    return f"""<!doctype html>
<html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — Yuvarlak Masa'da tartışılarak karar</title>
<meta name="description" content="{lede[:170]}">
<meta property="og:type" content="article">
<meta property="og:title" content="{title} — Yuvarlak Masa">
<meta property="og:description" content="{lede[:170]}">
<meta property="og:site_name" content="Yuvarlak Masa">
<meta name="twitter:card" content="summary">
<style>
 body {{ margin:0; font-family:system-ui,-apple-system,"Segoe UI",sans-serif; background:#12100e; color:#e9e2d6; line-height:1.65; }}
 main {{ max-width:720px; margin:0 auto; padding:34px 18px 56px; }}
 .brand {{ font-size:12px; letter-spacing:.18em; text-transform:uppercase; color:#e8b45a; font-weight:700; }}
 h1 {{ font-size:27px; margin:10px 0 8px; color:#fff; }}
 .lede {{ font-size:15.5px; color:#cfc6b6; }}
 h2 {{ font-size:16px; color:#f0b45a; margin:28px 0 8px; }}
 ul.plain {{ padding-left:18px; margin:6px 0; }} ul.plain li {{ margin:5px 0; font-size:14px; color:#c9c0b0; }}
 .cta {{ display:inline-block; margin-top:22px; background:#e8b45a; color:#221c12; font-weight:800; text-decoration:none; padding:13px 20px; border-radius:12px; font-size:15px; }}
 .rel {{ margin-top:26px; font-size:13.5px; }} .rel a {{ color:#e8b45a; text-decoration:none; font-weight:600; }}
 .note {{ font-size:12px; color:#9a917f; border-top:1px dashed #33302b; padding-top:14px; margin-top:26px; }}
 footer {{ margin-top:20px; font-size:13px; }} footer a {{ color:#e8b45a; text-decoration:none; font-weight:600; }}
</style></head><body><main>
<p class="brand">Yuvarlak Masa · Karar Masası</p>
<h1>{title}</h1>
<p class="lede">{lede}</p>
<h2>Bu masada ne oluyor?</h2>
<ul class="plain">
 <li>Soru masaya konur: Hesap Uzmanı, Risk/Kriz, Fırsat Stratejisti, Sokak Gerçekçisi, Nörodinamik Ajan ve Karar Hakemi sırayla konuşur.</li>
 <li>Her koltuk kendi açısından yanıt verir; birbirinin sözüne doğrudan yanıt verir, kanıtsız kesin hüküm kullanmaz.</li>
 <li>Çıktı 9 bölümlü gerekçeli karardır: uzlaşılanlar, ayrışıklar, doğrulanamamış iddialar, riskler, eksik bilgiler, olası karar yolları ve <b>48 saat içinde atılacak ilk adım</b>.</li>
</ul>
<a class="cta" href="/?soru={q_enc}">Bu soruyu masaya götür →</a>
<div class="rel"><b>Diğer kararlar:</b><ul class="plain">{related}</ul></div>
<p class="note">Yuvarlak Masa bir tartışma ve karar destek aracıdır; yatırım, hukuk veya psikoloji tavsiyesi değildir. Çıktılar yapay zekâ tarafından üretilir — son karar senindir.</p>
<footer><a href="/">Ana sayfaya dön</a></footer>
</main></body></html>"""


@app.get("/ev-mi-kira-mi")
async def topic_ev_mi_kira_mi():
    return HTMLResponse(_topic_page_html("ev-mi-kira-mi"))


@app.get("/is-degisikligi")
async def topic_is_degisikligi():
    return HTMLResponse(_topic_page_html("is-degisikligi"))


@app.get("/borc-kapatma")
async def topic_borc_kapatma():
    return HTMLResponse(_topic_page_html("borc-kapatma"))


@app.get("/tasinma-sehir")
async def topic_tasinma_sehir():
    return HTMLResponse(_topic_page_html("tasinma-sehir"))


@app.get("/sitemap.xml")
async def sitemap_xml():
    today = datetime.now(timezone.utc).date().isoformat()
    urls = "".join(
        f"<url><loc>https://yuvarlakmasa.com.tr{p}</loc><lastmod>{today}</lastmod></url>"
        for p in ["/"] + [f"/{s}" for s in TOPICS]
    )
    return Response(
        f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>',
        media_type="application/xml",
    )


# ── Faz 7 — Güven: düzenli kalite ölçümü + veri kontrol paneli ──────────
@app.get("/api/quality/report")
async def quality_report():
    """Sistem geneli kalite ölçütleri — yalnızca sayılar, hiçbir içerik dönmez."""
    with engine.get_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_backtest_v1 ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, stance TEXT NOT NULL, expectation REAL NOT NULL, "
                     "outcome REAL NOT NULL, note TEXT NOT NULL DEFAULT '', "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_subjective_ratings ("
                     "feedback_id TEXT PRIMARY KEY, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, message_id TEXT NOT NULL, rating REAL NOT NULL, "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        sessions_total = conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"]
        with_verdict = conn.execute(
            "SELECT COUNT(*) c FROM sessions WHERE referee_verdict IS NOT NULL AND TRIM(referee_verdict)<>''"
        ).fetchone()["c"]
        verdicts = [r[0] for r in conn.execute(
            "SELECT referee_verdict FROM sessions WHERE referee_verdict IS NOT NULL AND TRIM(referee_verdict)<>''"
        ).fetchall()]
        reports_total = conn.execute("SELECT COUNT(*) c FROM decision_reports").fetchone()["c"]
        messages_total = conn.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"]
        backtest_total = conn.execute("SELECT COUNT(*) c FROM neuro_backtest_v1").fetchone()["c"]
        ratings_total = conn.execute("SELECT COUNT(*) c FROM neuro_subjective_ratings").fetchone()["c"]
    sec_counts = [len(re.findall(r"(?m)^#{1,6}\s+", v)) for v in verdicts]
    n = len(verdicts)
    return {
        "ok": True,
        "sessions_total": sessions_total,
        "sessions_with_verdict": with_verdict,
        "verdict_completion_rate": round(with_verdict / sessions_total, 4) if sessions_total else None,
        "verdicts_count": n,
        "avg_sections_per_verdict": round(sum(sec_counts) / n, 2) if n else None,
        "verdicts_with_7plus_sections": sum(1 for c in sec_counts if c >= 7),
        "verdicts_with_first_step": sum(1 for v in verdicts if "ÖNERİLEN İLK ADIM" in v.upper()),
        "verdicts_with_success_metric": sum(1 for v in verdicts if "BAŞARI GÖSTERGESİ" in v.upper()),
        "short_verdicts_under_200": sum(1 for v in verdicts if len(v) < 200),
        "reports_total": reports_total,
        "messages_total": messages_total,
        "backtest_total": backtest_total,
        "subjective_ratings_total": ratings_total,
        "note": "Yalnızca sayılar; oturum içeriği bu rapora dahil değildir.",
    }


@app.get("/api/data/overview")
async def data_overview(request: Request):
    """Veri kontrol paneli: bu sahibin sunucudaki verileri (yalnızca sayılar)."""
    token = (_owner_token(request) or "").strip()
    if not token:
        # Güvenlik (Faz 7 yaması): anahtarsız istek eski kilitsiz kayıtları
        # "sahipsiz" sanıp gösteremez/silemez — sahiplik kanıtlanmadan erişim yok.
        return JSONResponse(
            {"ok": False, "error": "Bu işlem için sahiplik anahtarı gerekir; anahtarsız istek kayıtları göremez."},
            status_code=403,
        )
    with engine.get_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_backtest_v1 ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, stance TEXT NOT NULL, expectation REAL NOT NULL, "
                     "outcome REAL NOT NULL, note TEXT NOT NULL DEFAULT '', "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_subjective_ratings ("
                     "feedback_id TEXT PRIMARY KEY, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, message_id TEXT NOT NULL, rating REAL NOT NULL, "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        sids = engine.owner_session_ids(conn, token)
        if not sids:
            return {"ok": True, "sessions": 0, "messages": 0, "reports": 0, "envelopes": 0,
                    "ratings": 0, "backtest": 0, "shared": 0,
                    "note": "Bu tarayıcıya ait sunucu kaydı yok."}
        ph = ",".join("?" * len(sids))
        def cnt(sql):
            return conn.execute(sql + f" WHERE session_id IN ({ph})", sids).fetchone()[0]
        return {
            "ok": True,
            "sessions": len(sids),
            "messages": cnt("SELECT COUNT(*) FROM messages"),
            "reports": cnt("SELECT COUNT(*) FROM decision_reports"),
            "envelopes": cnt("SELECT COUNT(*) FROM envelopes"),
            "ratings": cnt("SELECT COUNT(*) FROM neuro_subjective_ratings"),
            "backtest": cnt("SELECT COUNT(*) FROM neuro_backtest_v1"),
            "shared": conn.execute(
                f"SELECT COUNT(*) FROM sessions WHERE id IN ({ph}) AND shared_at IS NOT NULL", sids
            ).fetchone()[0],
            "note": "Yalnızca senin oturumların; karakter tahminleri ve API anahtarların dahil değildir.",
        }


@app.delete("/api/data/my")
async def data_delete_my(request: Request):
    """Veri kontrol paneli: bu sahibin TÜM sunucu verilerini sil (geri alınamaz)."""
    token = (_owner_token(request) or "").strip()
    if not token:
        # Güvenlik (Faz 7 yaması): anahtarsız toplu silme YOK — aksi halde
        # kilitsiz eski kayıtlar kimliksiz olarak silinebilirdi.
        return JSONResponse(
            {"ok": False, "error": "Bu işlem için sahiplik anahtarı gerekir; anahtarsız hiçbir kayıt silinemez."},
            status_code=403,
        )
    with engine.get_db() as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_backtest_v1 ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, stance TEXT NOT NULL, expectation REAL NOT NULL, "
                     "outcome REAL NOT NULL, note TEXT NOT NULL DEFAULT '', "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_subjective_ratings ("
                     "feedback_id TEXT PRIMARY KEY, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, message_id TEXT NOT NULL, rating REAL NOT NULL, "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        sids = engine.owner_session_ids(conn, token)
        if not sids:
            return {"ok": True, "deleted": {}, "note": "Silinecek sunucu kaydı yok."}
        ph = ",".join("?" * len(sids))
        deleted = {}
        for table in ("messages", "envelopes", "decision_reports", "fact_checks",
                      "neuro_subjective_ratings", "neuro_backtest_v1"):
            deleted[table] = conn.execute(
                f"DELETE FROM {table} WHERE session_id IN ({ph})", sids
            ).rowcount
        deleted["sessions"] = conn.execute(
            f"DELETE FROM sessions WHERE id IN ({ph})", sids
        ).rowcount
    return {"ok": True, "deleted": deleted,
            "note": "Yalnızca senin oturumların silindi; karakter tahminleri ve API anahtarların korundu."}


@app.get("/api/data/export")
async def data_export(request: Request):
    """Veri dışa aktarma: bu sahibin tüm verileri JSON olarak indirilir.

    Sahiplik anahtarı şart (anahtarsız istek 403); yalnızca bu sahibin
    oturumları paketlenir — başkasının verisine erişilemez.
    """
    token = (_owner_token(request) or "").strip()
    if not token:
        return JSONResponse(
            {"ok": False, "error": "Bu işlem için sahiplik anahtarı gerekir; anahtarsız istek veri dışa aktaramaz."},
            status_code=403,
        )
    with engine.get_db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_backtest_v1 ("
                     "id INTEGER PRIMARY KEY AUTOINCREMENT, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, stance TEXT NOT NULL, expectation REAL NOT NULL, "
                     "outcome REAL NOT NULL, note TEXT NOT NULL DEFAULT '', "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        conn.execute("CREATE TABLE IF NOT EXISTS neuro_subjective_ratings ("
                     "feedback_id TEXT PRIMARY KEY, character_id TEXT NOT NULL, "
                     "session_id TEXT NOT NULL, message_id TEXT NOT NULL, rating REAL NOT NULL, "
                     "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        sids = engine.owner_session_ids(conn, token)
        sessions_out = []
        if sids:
            ph = ",".join("?" * len(sids))
            for sid in sids:
                srow = conn.execute(
                    "SELECT id, topic, status, started_at, ended_at, referee_verdict, shared_at "
                    "FROM sessions WHERE id=?",
                    (sid,),
                ).fetchone()
                if not srow:
                    continue
                msgs = [dict(r) for r in conn.execute(
                    "SELECT seat, character_id, role, content, inner_thought, created_at "
                    "FROM messages WHERE session_id=? ORDER BY created_at ASC",
                    (sid,),
                ).fetchall()]
                rep = conn.execute(
                    "SELECT topic, report_md, fingerprint, dissent_seats, created_at "
                    "FROM decision_reports WHERE session_id=? ORDER BY created_at DESC LIMIT 1",
                    (sid,),
                ).fetchone()
                envs = [dict(r) for r in conn.execute(
                    "SELECT seat, character_id, sealed_word, sealed_position, sealed_at "
                    "FROM envelopes WHERE session_id=?",
                    (sid,),
                ).fetchall()]
                fcs = [dict(r) for r in conn.execute(
                    "SELECT claim, verdict, source, created_at "
                    "FROM fact_checks WHERE session_id=?",
                    (sid,),
                ).fetchall()]
                sessions_out.append({
                    "id": srow["id"],
                    "topic": srow["topic"],
                    "status": srow["status"],
                    "started_at": srow["started_at"],
                    "ended_at": srow["ended_at"],
                    "verdict": srow["referee_verdict"] or "",
                    "shared": bool(srow["shared_at"]),
                    "messages": msgs,
                    "report": dict(rep) if rep else None,
                    "envelopes": envs,
                    "fact_checks": fcs,
                })
            ratings = [dict(r) for r in conn.execute(
                "SELECT feedback_id, character_id, session_id, message_id, rating, created_at "
                f"FROM neuro_subjective_ratings WHERE session_id IN ({ph})", sids
            ).fetchall()]
            backtest = [dict(r) for r in conn.execute(
                "SELECT character_id, session_id, stance, expectation, outcome, note, created_at "
                f"FROM neuro_backtest_v1 WHERE session_id IN ({ph})", sids
            ).fetchall()]
        else:
            ratings, backtest = [], []
    payload = {
        "ok": True,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "scope": "Yalnızca bu sahiplik anahtarına ait kayıtlar; başka kullanıcıların verisi dahil değildir.",
        "sessions": sessions_out,
        "ratings": ratings,
        "backtest": backtest,
    }
    return JSONResponse(
        payload,
        headers={"Content-Disposition": 'attachment; filename="yuvarlak-masa-verilerim.json"'},
    )


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html", headers=_NO_CACHE_HEADERS)


@app.get("/classic")
async def classic_index():
    classic = STATIC_DIR / "classic.html"
    return FileResponse(classic if classic.exists() else STATIC_DIR / "index.html", headers=_NO_CACHE_HEADERS)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ── Giriş noktası ───────────────────────────────────────────────────────
def _open_browser():
    webbrowser.open(f"http://{HOST}:{PORT}")


if __name__ == "__main__":
    print("┌──────────────────────────────────────────────────────────┐")
    print("│  KONSÜL AI — Çoklu Model Konsey & Kör Jüri İstasyonu     │")
    print(f"│  Adres: http://{HOST}:{PORT}")
    if HOST not in ("127.0.0.1", "localhost", "::1"):
        # G3-fix: kâsa düz metin anahtar tutar ve API'de auth yok — dışa açık
        # çalıştırma, erişebilen herkesin kasadaki anahtarla model çağırabilmesi demektir.
        print("│  ⚠ GÜVENLİK: loopback dışına bağlanıyorsunuz. API'de kimlik")
        print("│  doğrulama YOK ve anahtarlar düz metin SQLite'ta. Güvenilmeyen")
        print("│  ağa açmayın; gerekiyorsa önüne auth'lu ters vekil koyun.")
    print("│  Kapatmak için: Ctrl+C                                   │")
    print("└──────────────────────────────────────────────────────────┘")
    threading.Timer(1.1, _open_browser).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
