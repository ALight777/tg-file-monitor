"""Transfer log normalization, querying, and 115 transfer attempt recording service.

Extracted from ``app/app.py`` while preserving full symbol compatibility via
re-exports in ``app/app.py``.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import time
import uuid
from typing import Optional


def _app():
    mod = sys.modules.get("app.app")
    if mod is None:
        import app.app as mod
    return mod


_TRANSFER_LOG_STATUS_LABELS = {
    "success": "成功",
    "failed": "失败",
    "partial": "部分成功",
    "pending": "待选择",
    "skipped": "跳过",
}


def _transfer_log_clean_text(value, limit: int = 1200) -> str:
    return _app()._transfer_log.transfer_log_clean_text(value, limit)


def _transfer_log_items_summary(items, fallback: str = "", limit: int = 6) -> str:
    return _app()._transfer_log.transfer_log_items_summary(items, fallback=fallback, limit=limit)


def _transfer_log_is_probable_link(value) -> bool:
    return _app()._transfer_log.transfer_log_is_probable_link(value)


def _transfer_log_is_noisy_title(value) -> bool:
    return _app()._transfer_log.transfer_log_is_noisy_title(value)


def _transfer_log_title_from_release_name(value) -> str:
    return _app()._transfer_log.transfer_log_title_from_release_name(value)


def _transfer_log_pick_title(*values) -> str:
    return _app()._transfer_log.transfer_log_pick_title(*values)


def _transfer_log_status_label(status: str) -> str:
    return _app()._transfer_log.transfer_log_status_label(status)


def _transfer_log_status_class(status: str) -> str:
    return _app()._transfer_log.transfer_log_status_class(status)


def _append_transfer_log_record(record: Optional[dict] = None, **fields) -> dict:
    return _app()._transfer_log.append_transfer_log_record(
        record,
        log_file=_app().TRANSFER_LOG_FILE,
        log_dir=_app().LOG_DIR,
        trim_fn=_app()._trim_business_log_file_if_needed,
        format_ts_fn=_app()._format_scheduler_ts,
        default_source="unknown",
        **fields,
    )


def _normalize_transfer_log_record(raw: dict) -> dict:
    data = dict(raw) if isinstance(raw, dict) else {}
    try:
        ts = float(data.get("created_at_ts") or 0)
    except Exception:
        ts = 0.0
    if ts <= 0:
        ts = time.time()
    status = str(data.get("status") or "").strip().lower() or "partial"
    if status not in _TRANSFER_LOG_STATUS_LABELS:
        status = "partial"
    link = _transfer_log_clean_text(
        data.get("link")
        or data.get("share_url")
        or data.get("resource_url")
        or data.get("url")
        or data.get("full_url")
        or "",
        700,
    )
    source = _transfer_log_clean_text(data.get("source") or "unknown", 80) or "unknown"
    source_label = _transfer_log_clean_text(data.get("source_label") or data.get("source_name") or source, 120)
    extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
    source_detail = _transfer_log_clean_text(data.get("source_detail") or "", 220)
    unlock_points = _app()._coerce_hdhive_unlock_points(data.get("unlock_points"))
    if unlock_points is None:
        unlock_points = _app()._hdhive_open_api_extract_unlock_points(extra)
    if unlock_points is None:
        unlock_points = _app()._hdhive_open_api_extract_unlock_points({
            "message": "；".join(
                part for part in (source_detail, str(data.get("message") or data.get("note") or "")) if part
            )
        })
    content = _transfer_log_clean_text(data.get("content") or "", 500)
    title = _transfer_log_pick_title(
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
    if _transfer_log_is_probable_link(content):
        content = title
    if not title:
        title = "未记录影片名"
    normalized = {
        "id": _transfer_log_clean_text(data.get("id") or uuid.uuid4().hex, 64),
        "created_at_ts": ts,
        "created_at": _transfer_log_clean_text(data.get("created_at") or _app()._format_scheduler_ts(ts), 32),
        "status": status,
        "status_label": _transfer_log_status_label(status),
        "status_class": _transfer_log_status_class(status),
        "title": title,
        "content": content or title,
        "link": link,
        "link_is_url": link.startswith(("http://", "https://")),
        "source": source,
        "source_label": source_label,
        "source_detail": source_detail,
        "cloud": _transfer_log_clean_text(data.get("cloud") or "115", 40),
        "target_cid": _transfer_log_clean_text(data.get("target_cid") or data.get("parent_id") or "", 80),
        "request_id": _transfer_log_clean_text(data.get("request_id") or "", 80),
        "message": _transfer_log_clean_text(data.get("message") or data.get("note") or "", 400),
        "unlock_points": unlock_points,
        "duration_ms": data.get("duration_ms") if data.get("duration_ms") not in (None, "") else "",
        "extra": extra,
    }
    return normalized


def _read_transfer_log_records(
    max_lines: int = _app().TRANSFER_LOG_QUERY_MAX_LINES,
    max_bytes: int = _app().TRANSFER_LOG_QUERY_MAX_BYTES,
) -> list:
    try:
        if not os.path.exists(_app().TRANSFER_LOG_FILE):
            return []
        records = []
        for line in _app()._tail_file_lines(_app().TRANSFER_LOG_FILE, max_lines=max_lines, max_bytes=max_bytes):
            text = str(line or "").strip()
            if not text:
                continue
            try:
                records.append(_normalize_transfer_log_record(json.loads(text)))
            except Exception:
                continue
        records.sort(key=lambda item: item.get("created_at_ts") or 0, reverse=True)
        return records
    except Exception:
        return []


def _parse_transfer_log_date(value: str, *, end_of_day: bool = False) -> Optional[float]:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.datetime.strptime(text, fmt)
            if end_of_day and fmt == "%Y-%m-%d":
                dt = dt.replace(hour=23, minute=59, second=59)
            return dt.timestamp()
        except Exception:
            continue
    return None


def _transfer_log_distinct_options(records: list, key: str, label_key: str = "") -> list:
    seen = {}
    for record in records or []:
        value = _transfer_log_clean_text(record.get(key) or "", 120)
        if not value:
            continue
        label = _transfer_log_clean_text(record.get(label_key) or value, 120) if label_key else value
        seen.setdefault(value, label)
    return [{"value": value, "label": label} for value, label in sorted(seen.items(), key=lambda item: item[1])]


def _query_transfer_log_records(args) -> dict:
    all_records = _read_transfer_log_records()
    query = str(args.get("query") or args.get("q") or "").strip()
    source = str(args.get("source") or "").strip()
    status = str(args.get("status") or "").strip().lower()
    cloud = str(args.get("cloud") or "").strip()
    start_date = str(args.get("start_date") or "").strip()
    end_date = str(args.get("end_date") or "").strip()
    start_ts = _parse_transfer_log_date(start_date)
    end_ts = _parse_transfer_log_date(end_date, end_of_day=True)
    try:
        per_page = int(args.get("per_page") or _app().TRANSFER_LOG_PAGE_SIZE_DEFAULT)
    except Exception:
        per_page = _app().TRANSFER_LOG_PAGE_SIZE_DEFAULT
    per_page = min(100, max(10, per_page))
    try:
        page = int(args.get("page") or 1)
    except Exception:
        page = 1
    page = max(1, page)

    filtered = []
    query_lower = query.lower()
    for record in all_records:
        if status and record.get("status") != status:
            continue
        if source and record.get("source") != source and record.get("source_label") != source:
            continue
        if cloud and record.get("cloud") != cloud:
            continue
        ts = record.get("created_at_ts") or 0
        if start_ts is not None and ts < start_ts:
            continue
        if end_ts is not None and ts > end_ts:
            continue
        if query_lower:
            haystack = " ".join(
                str(record.get(key) or "")
                for key in (
                    "created_at", "title", "content", "link", "source", "source_label",
                    "source_detail", "cloud", "target_cid", "request_id", "message", "unlock_points",
                )
            ).lower()
            if query_lower not in haystack:
                continue
        filtered.append(record)

    total = len(filtered)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    start_idx = (page - 1) * per_page
    page_records = filtered[start_idx:start_idx + per_page]
    window_start = max(1, page - 2)
    window_end = min(pages, page + 2)
    page_numbers = list(range(window_start, window_end + 1))
    if 1 not in page_numbers:
        page_numbers = [1, None] + page_numbers
    if pages not in page_numbers:
        page_numbers = page_numbers + [None, pages]

    return {
        "records": page_records,
        "total": total,
        "all_total": len(all_records),
        "page": page,
        "pages": pages,
        "per_page": per_page,
        "page_numbers": page_numbers,
        "showing_start": start_idx + 1 if total else 0,
        "showing_end": min(start_idx + per_page, total),
        "source_options": _transfer_log_distinct_options(all_records, "source", "source_label"),
        "cloud_options": _transfer_log_distinct_options(all_records, "cloud"),
        "status_options": [
            {"value": key, "label": label}
            for key, label in _TRANSFER_LOG_STATUS_LABELS.items()
        ],
        "filters": {
            "query": query,
            "source": source,
            "status": status,
            "cloud": cloud,
            "start_date": start_date,
            "end_date": end_date,
            "per_page": per_page,
        },
    }


def _record_115_transfer_attempt(
    real_url: str,
    payload: dict,
    success: bool,
    note: str,
    *,
    started_at: Optional[float] = None,
    log_context: Optional[dict] = None,
    transfer_link: str = "",
) -> None:
    context = log_context if isinstance(log_context, dict) else {}
    try:
        duration_ms = int(max(0, (time.time() - float(started_at or time.time())) * 1000))
    except Exception:
        duration_ms = ""
    target_cid = (
        context.get("target_cid")
        or _app()._get_115_target_cid(payload if isinstance(payload, dict) else {})
        or context.get("parent_id")
        or ""
    )
    link = transfer_link or real_url or context.get("link") or ""
    _app()._append_transfer_log_record(
        status="success" if success else "failed",
        title=(
            context.get("title")
            or (payload or {}).get("title")
            or (payload or {}).get("request_title")
            or (payload or {}).get("query")
            or ""
        ),
        content=context.get("content") or context.get("title") or (payload or {}).get("title") or (payload or {}).get("query") or "",
        link=link,
        source=context.get("source") or "self_service",
        source_label=context.get("source_label") or "自助观影",
        source_detail=context.get("source_detail") or "",
        cloud=context.get("cloud") or "115",
        target_cid=target_cid,
        request_id=context.get("request_id") or (payload or {}).get("request_id") or "",
        message=note or ("transfer_ok" if success else "transfer_failed"),
        duration_ms=duration_ms,
        extra={
            "original_url": _transfer_log_clean_text(real_url, 700),
            **(context.get("extra") if isinstance(context.get("extra"), dict) else {}),
        },
    )
