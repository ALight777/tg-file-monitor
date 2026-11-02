"""黄果短剧栏目抓取与条目解析。

The module intentionally contains no scheduler or Flask imports so its parsing
behavior can be tested independently and reused by the background task.
"""
from __future__ import annotations

import html
import base64
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit


HUANGGUO_DEFAULT_CATEGORY_URL = "https://283.dsqqahhno.cc/ai-duanju/"
HUANGGUO_AI_HUANLIAN_CATEGORY_URL = "https://283.dsqqahhno.cc/ai-huanlian/"
HUANGGUO_AI_MOGAI_CATEGORY_URL = "https://283.dsqqahhno.cc/ai-mogai/"
HUANGGUO_AI_MANJU_CATEGORY_URL = "https://283.dsqqahhno.cc/ai-manju/"
# Hosts the site previously lived on. Saved configurations pointing at a
# retired host are rewritten to the current one at normalize time so old
# installs keep working without relying on the site's 301 redirects.
HUANGGUO_LEGACY_HOSTS = {
    "db6sgy.frmdvopen.cc": "283.dsqqahhno.cc",
}
# The site's crypto-worker decrypts image responses with these values before
# handing the resulting JPEG/PNG bytes to the browser.
_COVER_AES_KEY = bytes((int(value) for value in "102_53_100_57_54_53_100_102_55_53_51_51_54_50_55_48".split("_")))
_COVER_AES_IV = bytes((int(value) for value in "57_55_98_54_48_51_57_52_97_98_99_50_102_98_101_49".split("_")))
_CARD_RE = re.compile(
    r'data-track-id=["\'](?P<id>\d+)["\'][^>]*'
    r'data-track-title=["\'](?P<title>.*?)["\']',
    re.IGNORECASE,
)
_DETAIL_RE = re.compile(r"/detail/(?P<id>\d+)/?", re.IGNORECASE)
_EPISODE_RE = re.compile(
    r'href=["\'](?P<href>[^"\']*/video/\d+(?:/ep-\d+)?/?)["\']'
    r'[^>]*data-ep-id=["\'](?P<episode>\d+)["\']',
    re.IGNORECASE,
)
_VIDEO_RE = re.compile(
    r'href=["\'](?P<href>[^"\']*/video/(?P<id>\d+)/?[^"\']*)["\']',
    re.IGNORECASE,
)
_NEXT_RE = re.compile(
    r'<link[^>]+rel=["\']next["\'][^>]+href=["\'](?P<href>[^"\']+)',
    re.IGNORECASE,
)
# Series cards expose the episode the site currently offers, e.g.
# ``data-ep-base="更新至7集"`` (ongoing) or ``data-ep-base="全21集"`` (complete).
# Single-clip AI categories carry no such badge.
_CARD_EPISODE_RE = re.compile(
    r'data-ep-base=["\'](?:更新至|全|共)\s*(?P<number>\d+)\s*集["\']',
    re.IGNORECASE,
)
_TITLE_RE = re.compile(
    r'<title[^>]*>(?P<title>.*?)</title>', re.IGNORECASE | re.DOTALL
)


@dataclass(frozen=True)
class HuangguoSeries:
    series_id: str
    title: str
    detail_url: str
    # Episodes the site currently offers (0 = unknown / single-clip item).
    latest_episode: int = 0


@dataclass(frozen=True)
class HuangguoEpisode:
    series_id: str
    series_title: str
    episode_number: int
    url: str
    title: str
    cover_url: str = ""
    category_url: str = ""


def normalize_category_url(value: str) -> str:
    raw = str(value or "").strip() or HUANGGUO_DEFAULT_CATEGORY_URL
    if not re.match(r"^https?://", raw, flags=re.IGNORECASE):
        raise ValueError("黄果短剧栏目地址必须以 http:// 或 https:// 开头。")
    parts = urlsplit(raw)
    host = (parts.netloc or "").lower()
    replacement = HUANGGUO_LEGACY_HOSTS.get(host)
    if replacement:
        parts = parts._replace(netloc=replacement)
        raw = urlunsplit(parts)
    return raw.rstrip("/") + "/"


def _absolute(base_url: str, href: str) -> str:
    return urljoin(base_url, html.unescape(str(href or "")).replace("\\/", "/"))


def _page_number_url(category_url: str, page: int) -> str:
    base = normalize_category_url(category_url)
    if page <= 1:
        return base
    return urljoin(base, f"{page}/")


def parse_category_page(text: str, page_url: str) -> List[HuangguoSeries]:
    """Extract newest series cards in page order, de-duplicated by detail id."""
    source = str(text or "")
    found: List[HuangguoSeries] = []
    seen = set()
    cards = list(_CARD_RE.finditer(source))
    for index, match in enumerate(cards):
        series_id = match.group("id")
        if series_id in seen:
            continue
        seen.add(series_id)
        title = html.unescape(match.group("title") or "").strip() or f"黄果短剧 {series_id}"
        # The episode badge lives inside the card body, so only look ahead to
        # the next card start (bounded for the last card on the page).
        window_end = cards[index + 1].start() if index + 1 < len(cards) else min(len(source), match.end() + 2000)
        episode_match = _CARD_EPISODE_RE.search(source[match.end():window_end])
        latest_episode = int(episode_match.group("number")) if episode_match else 0
        found.append(HuangguoSeries(
            series_id, title, _absolute(page_url, f"/detail/{series_id}/"), latest_episode,
        ))

    # Fallback for markup changes: JSON-LD/detail links still expose stable IDs.
    if not found:
        for match in _DETAIL_RE.finditer(source):
            series_id = match.group("id")
            if series_id in seen:
                continue
            seen.add(series_id)
            found.append(HuangguoSeries(series_id, f"黄果短剧 {series_id}", _absolute(page_url, match.group(0))))
    return found


def parse_next_page(text: str, page_url: str) -> Optional[str]:
    match = _NEXT_RE.search(str(text or ""))
    if not match:
        return None
    return _absolute(page_url, match.group("href"))


def parse_detail_cover_url(text: str, detail_url: str, series_title: str = "") -> str:
    """Extract the detail page's usable cover URL.

    The site's ``og:image`` currently points to an empty preview host, while
    the visible detail cover is in an ``img[data-src]`` tag on ``pic.vjxyrj``.
    Prefer the title-matching lazy image and fall back to any non-placeholder
    image before considering ``og:image``.
    """
    source = str(text or "")
    wanted = html.unescape(str(series_title or "")).strip().casefold()
    candidates = []
    for tag in re.findall(r"<img\b[^>]*>", source, flags=re.IGNORECASE):
        # Lazy-loaded detail covers put the real URL in data-src while src is
        # only the placeholder; prefer data-src explicitly.
        src_match = re.search(r"data-src=[\"']([^\"']+)[\"']", tag, flags=re.IGNORECASE)
        if not src_match:
            src_match = re.search(r"src=[\"']([^\"']+)[\"']", tag, flags=re.IGNORECASE)
        if not src_match:
            continue
        raw_url = html.unescape(src_match.group(1)).replace("\\u0026", "&").replace("\\/", "/")
        if not raw_url or "cover-placeholder" in raw_url.lower() or not re.search(r"\.(?:jpe?g|png|webp)(?:[?#]|$)", raw_url, flags=re.IGNORECASE):
            continue
        alt_match = re.search(r"alt=[\"']([^\"']*)[\"']", tag, flags=re.IGNORECASE)
        alt = html.unescape(alt_match.group(1) if alt_match else "").strip().casefold()
        width_match = re.search(r"width=[\"'](\d+)[\"']", tag, flags=re.IGNORECASE)
        width = int(width_match.group(1)) if width_match else 0
        score = (1 if alt and wanted and (wanted in alt or alt in wanted) else 0, 1 if width and width <= 240 else 0)
        candidates.append((score, _absolute(detail_url, raw_url)))
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]
    og_match = re.search(
        r"<meta\b[^>]+property=[\"']og:image[\"'][^>]+content=[\"']([^\"']+)",
        source,
        flags=re.IGNORECASE,
    )
    return _absolute(detail_url, og_match.group(1)) if og_match else ""


def decrypt_cover_bytes(content: bytes) -> bytes:
    """Decode the AES-CBC image payload used by the Huangguo CDN."""
    raw = bytes(content or b"")
    if not raw:
        return b""
    # Allow a future/plain CDN response without requiring decryption.
    if raw.startswith((b"\xff\xd8\xff", b"\x89PNG", b"RIFF", b"GIF8", b"BM")):
        return raw
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    except ImportError as exc:
        raise RuntimeError("缺少 cryptography，无法解密黄果短剧封面") from exc
    decryptor = Cipher(algorithms.AES(_COVER_AES_KEY), modes.CBC(_COVER_AES_IV)).decryptor()
    plaintext = decryptor.update(raw) + decryptor.finalize()
    # Some CDN generations return the decrypted image bytes directly with
    # PKCS#7-style padding; older ones wrapped those bytes in Base64 text.
    plaintext = plaintext.rstrip(b"\x00")
    if plaintext.startswith((b"\xff\xd8\xff", b"\x89PNG", b"RIFF", b"GIF8", b"BM")):
        pad_len = plaintext[-1] if plaintext and plaintext[-1] <= 16 else 0
        if pad_len and plaintext.endswith(bytes([pad_len]) * pad_len):
            plaintext = plaintext[:-pad_len]
        return plaintext
    encoded = plaintext.strip()
    if not encoded:
        raise ValueError("黄果短剧封面解密结果为空")
    try:
        return base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise ValueError("黄果短剧封面解密结果不是有效图片编码") from exc


def parse_detail_episodes(
    text: str,
    detail_url: str,
    series: HuangguoSeries,
    cover_url: str = "",
    category_url: str = "",
) -> List[HuangguoEpisode]:
    source = str(text or "")
    found: List[HuangguoEpisode] = []
    seen = set()
    title_match = _TITLE_RE.search(source)
    page_title = html.unescape(title_match.group("title") or "").strip() if title_match else ""
    series_title = series.title or page_title or f"黄果短剧 {series.series_id}"
    for match in _EPISODE_RE.finditer(source):
        number = int(match.group("episode"))
        href = _absolute(detail_url, match.group("href"))
        key = (number, href)
        if key in seen:
            continue
        seen.add(key)
        found.append(HuangguoEpisode(
            series_id=series.series_id,
            series_title=series_title,
            episode_number=number,
            url=href,
            title=f"{series_title} 第{number}集",
            cover_url=cover_url,
            category_url=category_url,
        ))
    # AI 换脸 and other video-only categories expose one playable video
    # instead of the short-drama episode list. Treat the detail's own video
    # URL as episode 1 while ignoring related-video links on the same page.
    if not found:
        wanted_id = str(series.series_id or "").strip()
        for match in _VIDEO_RE.finditer(source):
            if str(match.group("id") or "").strip() != wanted_id:
                continue
            href = _absolute(detail_url, match.group("href"))
            found.append(HuangguoEpisode(
                series_id=series.series_id,
                series_title=series_title,
                episode_number=1,
                url=href,
                title=series_title,
                cover_url=cover_url,
                category_url=category_url,
            ))
            break
    found.sort(key=lambda item: item.episode_number)
    return found


def iter_page_urls(category_url: str, max_pages: int) -> Iterable[str]:
    limit = max(1, min(int(max_pages or 1), 100))
    for page in range(1, limit + 1):
        yield _page_number_url(category_url, page)
