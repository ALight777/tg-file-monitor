#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""migrate_drama_library.py — 追剧名单一次性迁移脚本。

把现有分散的名单（drama_calendar_state.json 的 source_titles +
tvchannel_filters.json 的 drama.whitelist 正则）抽取成结构化总名单
config/drama_library.json，逐部通过 TMDB 补全 tmdbid。

默认 dry-run 只打印预览；加 --apply 才真正写文件并备份旧文件。

用法：
  python3 scripts/migrate_drama_library.py            # 预览
  python3 scripts/migrate_drama_library.py --apply    # 执行迁移
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
APP_DIR = os.path.join(ROOT_DIR, "app")
for p in (APP_DIR, ROOT_DIR):
    if p not in sys.path:
        sys.path.append(p)

import drama_library  # noqa: E402
import update_drama_calendar_env as dce  # noqa: E402

TMDB_CACHE_FILE_NAME = "drama_library_tmdb_cache.json"


def _load_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _load_tmdb_cache(config_dir: str) -> Dict[str, Any]:
    data = _load_json(os.path.join(config_dir, TMDB_CACHE_FILE_NAME), {})
    return data if isinstance(data, dict) else {}


def _save_tmdb_cache(config_dir: str, cache: Dict[str, Any]) -> None:
    fp = os.path.join(config_dir, TMDB_CACHE_FILE_NAME)
    try:
        with open(fp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def collect_titles_with_sources(config_dir: str) -> Dict[str, List[str]]:
    """返回 {normalized_title: [source_tag, ...]}，同时保留原始标题映射。"""
    state = _load_json(os.path.join(config_dir, "drama_calendar_state.json"), {})
    result: Dict[str, List[str]] = {}
    source_titles = state.get("source_titles") if isinstance(state, dict) else None
    if isinstance(source_titles, dict):
        for _env_path, keys_map in source_titles.items():
            if not isinstance(keys_map, dict):
                continue
            for _key, tag_map in keys_map.items():
                if not isinstance(tag_map, dict):
                    continue
                for tag, titles in tag_map.items():
                    if not isinstance(titles, list):
                        continue
                    for t in titles:
                        norm = drama_library.normalize_title(t)
                        if not norm:
                            continue
                        bucket = result.setdefault(norm, [])
                        tag = str(tag or "").strip() or "manual"
                        if tag not in bucket:
                            bucket.append(tag)

    # tvchannel_filters.json 的 drama.whitelist 正则
    filters = _load_json(os.path.join(config_dir, "tvchannel_filters.json"), {})
    drama = filters.get("drama") if isinstance(filters, dict) else None
    whitelist = drama.get("whitelist") if isinstance(drama, dict) else None
    if isinstance(whitelist, list):
        for entry in whitelist:
            for t in dce._extract_titles_from_regex_value(str(entry or "")):
                norm = drama_library.normalize_title(t)
                if not norm:
                    continue
                bucket = result.setdefault(norm, [])
                if "manual" not in bucket:
                    bucket.append("manual")
    return result


def pick_category(sources: List[str]) -> str:
    return drama_library.category_for_sources(sources)


def resolve_identity(
    title: str,
    category: str,
    args: argparse.Namespace,
    cache: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], str]:
    media_type = drama_library.media_type_for_category(category)
    cache_key = f"{media_type}|{title}"
    cached = cache.get(cache_key)
    if isinstance(cached, dict) and cached.get("resolved"):
        return cached.get("resolved"), f"cache:{cached.get('reason', '')}"

    resolver = (
        dce._resolve_tmdb_movie_identity_for_sync
        if media_type == drama_library.MEDIA_TYPE_MOVIE
        else dce._resolve_tmdb_tv_identity_for_sync
    )
    resolved, reason = resolver(
        title,
        api_key=args.tmdb_api_key,
        language=args.tmdb_language,
        region=args.tmdb_region,
        timeout=args.timeout,
        year_tolerance=args.year_tolerance,
        min_confidence_score=args.min_score,
    )
    cache[cache_key] = {"resolved": resolved, "reason": reason}
    return resolved, reason


def main() -> int:
    parser = argparse.ArgumentParser(description="迁移追剧名单到 drama_library.json")
    parser.add_argument("--config-dir", default=drama_library.resolve_config_dir())
    parser.add_argument("--apply", action="store_true", help="实际写入；默认 dry-run")
    parser.add_argument("--tmdb-api-key", default="")
    parser.add_argument("--tmdb-language", default="zh-CN")
    parser.add_argument("--tmdb-region", default="CN")
    parser.add_argument("--year-tolerance", type=int, default=2)
    parser.add_argument("--min-score", type=int, default=70)
    parser.add_argument("--timeout", type=int, default=10)
    args = parser.parse_args()

    config_dir = os.path.abspath(args.config_dir)
    if not args.tmdb_api_key:
        cfg = _load_json(os.path.join(config_dir, "config.json"), {})
        drama_cfg = cfg.get("drama_calendar") if isinstance(cfg, dict) else None
        if isinstance(drama_cfg, dict):
            args.tmdb_api_key = str(drama_cfg.get("tmdb_api_key") or "")
            args.tmdb_language = str(drama_cfg.get("tmdb_language") or args.tmdb_language)
            args.tmdb_region = str(drama_cfg.get("tmdb_region") or args.tmdb_region)
            try:
                args.year_tolerance = int(drama_cfg.get("tmdb_year_tolerance") or args.year_tolerance)
                args.min_score = int(drama_cfg.get("tmdb_min_score") or args.min_score)
            except Exception:
                pass

    title_sources = collect_titles_with_sources(config_dir)
    if not title_sources:
        print("未发现任何现有名单条目，无需迁移。")
        return 0

    # 恢复原始标题（normalize 会破坏大小写/空格，直接从 state 里再取一遍原文）
    raw_titles: Dict[str, str] = {}
    state = _load_json(os.path.join(config_dir, "drama_calendar_state.json"), {})
    source_titles = state.get("source_titles") if isinstance(state, dict) else None
    if isinstance(source_titles, dict):
        for keys_map in source_titles.values():
            if not isinstance(keys_map, dict):
                continue
            for tag_map in keys_map.values():
                if not isinstance(tag_map, dict):
                    continue
                for titles in tag_map.values():
                    if isinstance(titles, list):
                        for t in titles:
                            norm = drama_library.normalize_title(t)
                            if norm and norm not in raw_titles:
                                raw_titles[norm] = str(t).strip()
    filters = _load_json(os.path.join(config_dir, "tvchannel_filters.json"), {})
    drama = filters.get("drama") if isinstance(filters, dict) else None
    for entry in (drama.get("whitelist") if isinstance(drama, dict) else None) or []:
        for t in dce._extract_titles_from_regex_value(str(entry or "")):
            norm = drama_library.normalize_title(t)
            if norm and norm not in raw_titles:
                raw_titles[norm] = t

    cache = _load_tmdb_cache(config_dir)
    library = drama_library._empty_library()
    matched: List[str] = []
    pending: List[Tuple[str, str]] = []

    for idx, (norm, sources) in enumerate(sorted(title_sources.items())):
        if idx % 10 == 0:
            _save_tmdb_cache(config_dir, cache)
        title = raw_titles.get(norm) or norm
        category = pick_category(sources)
        resolved, reason = resolve_identity(title, category, args, cache)
        if resolved:
            item, _ = drama_library.upsert_item(
                library,
                resolved.get("name") or title,
                tmdbid=resolved.get("tmdbid"),
                category=category,
                year=resolved.get("year") or "",
                status=drama_library.STATUS_ONGOING,
            )
            if item is None:
                pending.append((title, "黑名单已拉黑"))
                continue
            if drama_library.normalize_title(title) != drama_library.normalize_title(item.get("title")):
                item.setdefault("aliases", [])
                if title not in item["aliases"]:
                    item["aliases"].append(title)
            for s in sources:
                drama_library.upsert_item(library, item["title"], tmdbid=item.get("tmdbid"), category=category, source=s)
            matched.append(f"{title} -> tmdbid={resolved.get('tmdbid')} ({reason})")
        else:
            for s in sources:
                drama_library.upsert_item(
                    library, title, category=category, source=s,
                    status=drama_library.STATUS_PENDING,
                )
            pending.append((title, reason))

    _save_tmdb_cache(config_dir, cache)

    print(f"\n共 {len(title_sources)} 部：匹配 {len(matched)}，待确认 {len(pending)}")
    for line in matched:
        print(f"  [OK] {line}")
    for title, reason in pending:
        print(f"  [待确认] {title} — {reason}")

    if not args.apply:
        print("\n(dry-run，未写入；加 --apply 执行迁移)")
        return 0

    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = os.path.join(config_dir, "backups", f"migrate_drama_library_{ts}")
    os.makedirs(backup_dir, exist_ok=True)
    for name in ("tvchannel_filters.json", "drama_calendar_state.json"):
        src = os.path.join(config_dir, name)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(backup_dir, name))
    if drama_library.save_library(library, os.path.join(config_dir, "drama_library.json")):
        print(f"\n已写入 {os.path.join(config_dir, 'drama_library.json')}")
        print(f"旧文件已备份到 {backup_dir}")
    else:
        print("写入 drama_library.json 失败！", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
