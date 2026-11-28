from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional


def atomic_write_json(path: str, data: Any, *, indent: int = 4) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{int(time.time() * 1000)}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        os.replace(tmp_path, path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def load_json_dict_from_disk(
    path: str,
    *,
    default: Optional[dict] = None,
    logger: Any = None,
) -> dict:
    fallback = dict(default) if isinstance(default, dict) else {}
    if not path or not os.path.exists(path):
        return fallback
    try:
        with open(path, "r", encoding="utf-8") as f:
            config = json.load(f)
        if not isinstance(config, dict):
            if logger is not None:
                logger.error("Invalid config format: top-level JSON must be an object")
            return fallback
        return config
    except Exception as e:
        if logger is not None:
            logger.error(f"Failed to load config: {e}")
        return fallback


def normalize_extension_whitelist(raw: Any) -> list[str]:
    if raw is None:
        return []

    if isinstance(raw, (list, tuple, set)):
        parts: list[str] = []
        for item in raw:
            parts.extend(re.split(r"[\s,;，；、]+", str(item or "")))
    else:
        parts = re.split(r"[\s,;，；、]+", str(raw or ""))

    normalized: list[str] = []
    seen: set[str] = set()
    allow_all = False
    for part in parts:
        ext = str(part or "").strip().lower()
        if not ext:
            continue
        if ext in ("*", "*.*"):
            allow_all = True
            break
        ext = ext.lstrip("*.").strip(".")
        if not ext or "/" in ext or "\\" in ext:
            continue
        if ext not in seen:
            normalized.append(ext)
            seen.add(ext)

    return [] if allow_all else normalized


def is_netscape_cookie_data_line(line: str, *, httponly_prefix: str = "#HttpOnly_") -> bool:
    text = str(line or "").strip()
    return bool(text and (not text.startswith("#") or text.startswith(httponly_prefix)))


def normalize_cookie_domain(domain: str, *, httponly_prefix: str = "#HttpOnly_") -> str:
    text = str(domain or "").strip()
    if text.startswith(httponly_prefix):
        text = text[len(httponly_prefix):]
    return text.lower()


def get_115_cookie(data: Optional[dict]) -> str:
    if not isinstance(data, dict):
        return ""
    return str(
        data.get("115_cookie")
        or data.get("web_115_cookie")
        or data.get("cookie_115")
        or ""
    ).strip()
