"""Yerel sunucunun koruması.

Sunucu yalnızca bu bilgisayarda dinler ve parola istemez. Bu tek başına yetmez: tarayıcıda açık olan
herhangi bir site 127.0.0.1'e istek gönderebilir. Bu yüzden
  - adres (Host) bu bilgisayara ait değilse istek reddedilir (DNS rebinding),
  - istek başka bir siteden geliyorsa reddedilir (CSRF),
  - sayfalara tarayıcı koruma başlıkları eklenir (CSP vb.).
Yüklenen dosyalar da ffmpeg'e verilmeden önce burada denetlenir.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse

LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")  # vite geliştirme sunucusu

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".mts", ".m2ts", ".ts", ".3gp", ".wmv", ".flv", ".mpg", ".mpeg"}

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "media-src 'self' blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def allowed_hosts() -> set[str]:
    """Bu bilgisayar + (isteğe bağlı) KURGU_ALLOWED_HOSTS=ad1,ad2"""
    extra = os.environ.get("KURGU_ALLOWED_HOSTS", "")
    return LOOPBACK | {h.strip().lower() for h in extra.split(",") if h.strip()}


def _hostname(netloc: str) -> str:
    try:
        return (urlsplit(f"//{netloc}").hostname or "").lower()
    except ValueError:
        return ""


def refuse_reason(headers: Headers, path: str) -> str | None:
    host = headers.get("host", "")
    if _hostname(host) not in allowed_hosts():
        return "Bu adresten erişime izin yok"
    origin = headers.get("origin")
    if origin is not None and origin not in DEV_ORIGINS and origin not in (f"http://{host}", f"https://{host}"):
        return "Başka bir siteden gelen istek reddedildi"
    if path.startswith("/api") and headers.get("sec-fetch-site") == "cross-site":
        return "Başka bir siteden gelen istek reddedildi"
    return None


class LocalGuard:
    """Saf ASGI katmanı: olay akışını (SSE) ve video parçalarını tamponlamaz."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket":  # uygulama websocket kullanmıyor
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                h = MutableHeaders(scope=message)
                h["X-Content-Type-Options"] = "nosniff"
                h["X-Frame-Options"] = "DENY"
                h["Referrer-Policy"] = "no-referrer"
                h["Cross-Origin-Resource-Policy"] = "same-origin"
                if path not in ("/docs", "/redoc"):  # FastAPI'nin belge sayfaları dış betik yükler
                    h["Content-Security-Policy"] = CSP
            await send(message)

        reason = refuse_reason(Headers(scope=scope), path)
        if reason:
            await PlainTextResponse(reason, status_code=403)(scope, receive, send_with_headers)
            return
        await self.app(scope, receive, send_with_headers)


def video_suffix(filename: str | None) -> str:
    """Yüklenen dosyanın uzantısı; video değilse ValueError."""
    suffix = Path(filename or "video.mp4").suffix.lower()
    if suffix not in VIDEO_EXTENSIONS:
        raise ValueError(f"Desteklenmeyen dosya türü: {suffix or 'uzantısız'}")
    return suffix


def reject_playlist(path: Path) -> None:
    """Video uzantılı çalma listelerini reddeder: ffmpeg içindeki adresleri/dosyaları açmaya çalışırdı."""
    with open(path, "rb") as f:
        head = f.read(512).lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith((b"#extm3u", b"ffconcat", b"<?xml", b"<mpd", b"<smil", b"[playlist]", b"v=0", b"file ")):
        raise ValueError("Bu dosya video değil, çalma listesi")
