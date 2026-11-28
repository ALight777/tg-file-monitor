from __future__ import annotations

import json
import os
import re
import time
import uuid
from typing import Any, Callable, Optional

try:
    from .hdhive_openapi import (
        coerce_hdhive_unlock_points,
        hdhive_open_api_extract_unlock_points,
        is_generic_hdhive_title,
    )
except ImportError:
    from hdhive_openapi import (
        coerce_hdhive_unlock_points,
        hdhive_open_api_extract_unlock_points,
        is_generic_hdhive_title,
    )


TRANSFER_LOG_STATUS_LABELS = {
    "success": "成功",
    "failed": "失败",
    "partial": "部分成功",
    "pending": "待选择",
    "skipped": "跳过",
}

MEDIA_TITLE_META_BOUNDARY_RE = re.compile(
    r"(?:^|\s)(?:HiveWeb\s*)?(?:剧情简介|简介|介绍|概述|描述|分享|标签|字幕|大小|TMDB|豆瓣|导演|主演)\s*[:：].*$",
    re.IGNORECASE,
)
MEDIA_TITLE_TYPE_PREFIX_RE = re.compile(
    r"^\s*(?:影片\s*)?[\\[【](?:剧集|电影|动漫|动画|综艺|纪录片|短剧|资源)[\]】]\s*"
)
MEDIA_TITLE_SEASON_TOKEN_RE = re.compile(
    r"S\d{1,2}(?:E\d{1,3})?(?:[-_. ]?E?\d{1,3})?",
    re.IGNORECASE,
)
MEDIA_TITLE_EPISODE_TOKEN_RE = re.compile(
    r"S\d{1,2}E\d{1,3}(?:[-_. ]?E?\d{1,3})?",
    re.IGNORECASE,
)

TRANSFER_LOG_RELEASE_MARKER_RE = re.compile(
    r"(?:\b(?:2160p|1080p|720p|480p|4k|8k|uhd|web[-_. ]?dl|webrip|bluray|bdrip|hdtv|remux|hdr|dv|hlg|sdr|"
    r"hevc|avc|x26[45]|h[ ._-]?26[45]|aac|ddp\d?(?:\.\d)?|dts|atmos|truehd|flac|nf|amzn|hmax|"
    r"50fps|60fps|10bit|8bit|s\d{1,2}e\d{1,3}(?:[-_. ]?e?\d{1,3})?)\b|hiveweb|pure@hiveweb)",
    re.IGNORECASE,
)

TRANSFER_LOG_NOISY_TITLE_RE = re.compile(
    r"(?:<!doctype\b|<html\b|class\s*=\s*[\"']no-js|<!--\s*\[?if\b|"
    r"\bHTTP\s*5\d\d\b|OpenAPI\s+fallback|未配置\s*HDHive\s*OpenAPI|"
    r"已尝试\s*[:：]\s*/(?:discover|plugin)/|115\s*(?:资源)?(?:正在)?(?:审核|审查)|"
    r"资源(?:正在)?被\s*115\s*(?:审核|审查))",
    re.IGNORECASE,
)


def transfer_log_clean_text(value: Any, limit: int = 1200) -> str:
    text = re.sub(r"\s+", " ", str("" if value is None else value)).strip()
    if limit and len(text) > limit:
        return text[: max(0, limit - 1)] + "…"
    return text


def transfer_log_items_summary(
    items: Any,
    fallback: str = "",
    limit: int = 6,
    *,
    selected_ids: Any = None,
) -> str:
    selected_set = {str(item).strip() for item in (selected_ids or []) if str(item).strip()}
    names: list[str] = []
    if isinstance(items, (list, tuple)):
        for item in items:
            raw_id = ""
            if isinstance(item, dict):
                raw_id = str(item.get("id") or item.get("file_id") or item.get("fid") or item.get("cid") or "").strip()
                name = (
                    item.get("name")
                    or item.get("title")
                    or item.get("n")
                    or item.get("file_name")
                    or item.get("filename")
                    or item.get("display_name")
                    or raw_id
                )
            else:
                name = item
            if selected_set and raw_id and raw_id not in selected_set:
                continue
            cleaned = transfer_log_clean_text(name, 180)
            if cleaned and cleaned not in names:
                names.append(cleaned)
            if len(names) >= limit:
                break
    if names:
        suffix = ""
        if isinstance(items, (list, tuple)) and len(items) > len(names):
            suffix = f" 等 {len(items)} 项"
        return "、".join(names) + suffix
    return transfer_log_clean_text(fallback, 300)


def transfer_log_is_probable_link(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    return bool(re.match(r"^[a-z][a-z0-9+.-]*://", text, flags=re.IGNORECASE)) or text.startswith("www.")


def transfer_log_is_noisy_title(value: Any) -> bool:
    text = transfer_log_clean_text(value, 500)
    if not text:
        return False
    if TRANSFER_LOG_NOISY_TITLE_RE.search(text):
        return True
    return text.count("<") >= 2 and text.count(">") >= 2


def transfer_log_title_from_release_name(value: Any) -> str:
    text = transfer_log_clean_text(value, 260)
    if not text or transfer_log_is_probable_link(text) or transfer_log_is_noisy_title(text):
        return ""
    text = MEDIA_TITLE_META_BOUNDARY_RE.sub("", text).strip()
    if not text:
        return ""
    first = re.split(r"\s*、\s*", text, maxsplit=1)[0]
    first = re.sub(r"\s+等\s+\d+\s+项$", "", first).strip()
    first = re.sub(r"\.(?:mkv|mp4|avi|mov|wmv|flv|ts|m2ts|iso|strm)$", "", first, flags=re.IGNORECASE)
    normalized = re.sub(r"[._]+", " ", first)
    normalized = re.sub(r"\s+", " ", normalized).strip(" -_")
    normalized = re.sub(
        rf"(?<=[^\s])(?={MEDIA_TITLE_SEASON_TOKEN_RE.pattern}\b)",
        " ",
        normalized,
        flags=re.IGNORECASE,
    )
    if not normalized:
        return ""
    pieces: list[str] = []
    for token in normalized.split(" "):
        token = token.strip()
        if not token:
            continue
        if pieces and TRANSFER_LOG_RELEASE_MARKER_RE.search(token):
            break
        pieces.append(token)
    title = " ".join(pieces).strip(" -_")
    title = re.sub(rf"\s*{MEDIA_TITLE_EPISODE_TOKEN_RE.pattern}\s*$", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", title)
    if len(title) < 2:
        return ""
    if title == text:
        return ""
    return title


def transfer_log_pick_title(*values: Any) -> str:
    for value in values:
        text = transfer_log_clean_text(value, 260)
        if not text:
            continue
        if transfer_log_is_probable_link(text):
            continue
        if transfer_log_is_noisy_title(text):
            continue
        if is_generic_hdhive_title(text):
            continue
        if text.lower() in {"transfer_ok", "transfer_failed", "not_115_url", "missing_115_config"}:
            continue
        release_title = transfer_log_title_from_release_name(text)
        if release_title:
            return release_title
        if MEDIA_TITLE_META_BOUNDARY_RE.search(text):
            continue
        return text
    return ""


def transfer_log_status_label(status: str) -> str:
    return TRANSFER_LOG_STATUS_LABELS.get(str(status or "").strip().lower(), status or "未知")


def transfer_log_status_class(status: str) -> str:
    status = str(status or "").strip().lower()
    if status == "success":
        return "success"
    if status in ("partial", "pending", "skipped"):
        return "warning"
    return "danger"


def append_transfer_log_record(
    record: Optional[dict] = None,
    *,
    log_file: str,
    log_dir: Optional[str] = None,
    trim_fn: Optional[Callable[[str], None]] = None,
    format_ts_fn: Optional[Callable[[float], str]] = None,
    default_source: str = "unknown",
    default_source_label: Optional[str] = None,
    logger: Any = None,
    **fields,
) -> dict:
    data = dict(record) if isinstance(record, dict) else {}
    data.update(fields)
    now_ts = data.get("created_at_ts") or time.time()
    try:
        now_ts = float(now_ts)
    except Exception:
        now_ts = time.time()

    status = str(data.get("status") or "").strip().lower()
    if status not in TRANSFER_LOG_STATUS_LABELS:
        status = "success" if data.get("success") is True else "failed" if data.get("success") is False else "partial"

    extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
    source_detail = transfer_log_clean_text(data.get("source_detail") or "", 220)
    unlock_points = coerce_hdhive_unlock_points(data.get("unlock_points"))
    if unlock_points is None:
        unlock_points = hdhive_open_api_extract_unlock_points(extra)
    if unlock_points is None:
        combined_msg = "；".join(
            part for part in (source_detail, str(data.get("message") or data.get("note") or "")) if part
        )
        if combined_msg:
            unlock_points = hdhive_open_api_extract_unlock_points({"message": combined_msg})
    if unlock_points is not None:
        extra = {**extra, "unlock_points": unlock_points}

    content = data.get("content")
    if not content:
        content = transfer_log_items_summary(data.get("items"), data.get("title") or data.get("name") or "")
    title = transfer_log_pick_title(
        data.get("movie_title"),
        data.get("media_title"),
        data.get("title"),
        data.get("name"),
        content,
        extra.get("title"),
        extra.get("request_title"),
        extra.get("media_title"),
        extra.get("query"),
        extra.get("primary"),
    )
    if transfer_log_is_probable_link(content):
        content = title

    source = transfer_log_clean_text(data.get("source") or default_source, 80) or default_source
    fallback_label = default_source_label if default_source_label is not None else source
    source_label = transfer_log_clean_text(data.get("source_label") or data.get("source_name") or fallback_label, 120)
    link = transfer_log_clean_text(
        data.get("link")
        or data.get("share_url")
        or data.get("resource_url")
        or data.get("url")
        or data.get("full_url")
        or "",
        700,
    )
    created_at_raw = data.get("created_at")
    if not created_at_raw:
        if format_ts_fn is not None:
            created_at_raw = format_ts_fn(now_ts)
        else:
            created_at_raw = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now_ts))

    record_out = {
        "id": transfer_log_clean_text(data.get("id") or uuid.uuid4().hex, 64),
        "created_at_ts": now_ts,
        "created_at": transfer_log_clean_text(created_at_raw, 32),
        "status": status,
        "status_label": transfer_log_status_label(status),
        "title": title,
        "content": transfer_log_clean_text(content or title, 500),
        "link": link,
        "source": source,
        "source_label": source_label,
        "source_detail": source_detail,
        "cloud": transfer_log_clean_text(data.get("cloud") or "115", 40),
        "target_cid": transfer_log_clean_text(data.get("target_cid") or data.get("parent_id") or "", 80),
        "request_id": transfer_log_clean_text(data.get("request_id") or "", 80),
        "message": transfer_log_clean_text(data.get("message") or data.get("note") or "", 400),
        "unlock_points": unlock_points,
        "duration_ms": data.get("duration_ms") if data.get("duration_ms") not in (None, "") else "",
        "extra": extra,
    }
    try:
        target_dir = log_dir or os.path.dirname(log_file)
        if target_dir:
            os.makedirs(target_dir, exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record_out, ensure_ascii=False, default=str) + "\n")
        if trim_fn is not None:
            trim_fn(log_file)
    except Exception:
        if logger is not None:
            logger.debug("Failed to append transfer log", exc_info=True)
    return record_out
