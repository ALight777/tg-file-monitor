#!/usr/bin/env python3
"""Clean leftover CloudFS staging directories.

The file monitor stages uploads under ``<mount>/.tg-file-monitor-staging`` and
only publishes them after the cloud backend confirms the upload.  When a mount
dies mid-request, or when the persistence gate can never succeed, the staged
copies stay behind.  On the netcup deployment that accumulated 13788 entries
inside ``/CloudNAS/115open/.tg-file-monitor-staging``.

This helper is deliberately conservative:

* it only ever looks inside ``*/.tg-file-monitor-staging`` directories;
* it never touches the media destinations themselves;
* it runs as a dry run unless ``--apply`` is given;
* it keeps directories still referenced by the staging journal;
* it deletes at most ``--max-delete`` entries per run (default 500) so a slow
  FUSE mount cannot turn into an unbounded delete storm.

Examples::

    # what is in there?
    python3 scripts/clean_cloudfs_staging.py

    # remove empty husks left by interrupted publishes
    python3 scripts/clean_cloudfs_staging.py --empty-only --older-than-hours 1 --apply

    # remove everything older than 3 days, at most 2000 entries
    python3 scripts/clean_cloudfs_staging.py --older-than-hours 72 --max-delete 2000 --apply
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

STAGING_DIRNAME = ".tg-file-monitor-staging"
DEFAULT_MAX_DELETE = 500
DEFAULT_OLDER_THAN_HOURS = 24.0


def _iter_staging_roots(explicit_root: str | None) -> list[str]:
    if explicit_root:
        return [os.path.abspath(explicit_root)]
    roots = []
    base = "/CloudNAS"
    try:
        for name in sorted(os.listdir(base)):
            candidate = os.path.join(base, name, STAGING_DIRNAME)
            if os.path.isdir(candidate):
                roots.append(candidate)
    except OSError as exc:
        print(f"无法扫描 {base}: {exc}", file=sys.stderr)
    return roots


def _live_file_stage_keys(db_path: str) -> set[str]:
    """Keys still waiting for publication, so their staging must be kept."""
    if not os.path.isfile(db_path):
        return set()
    keys: set[str] = set()
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10) as db:
            for key, state in db.execute("SELECT key, state FROM cloudfs_stages"):
                try:
                    payload = json.loads(state or "{}")
                except (TypeError, ValueError):
                    payload = {}
                if not payload.get("published"):
                    keys.add(str(key))
    except sqlite3.Error as exc:
        print(f"读取暂存日志失败（将保守跳过 file-*）: {exc}", file=sys.stderr)
        return set()
    return keys


def _directory_size(path: str, max_entries: int = 20000) -> tuple[int, int]:
    """Return ``(bytes, entries)`` with a hard entry cap for slow mounts."""
    total = 0
    seen = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            seen += 1
            if seen > max_entries:
                return total, seen
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total, seen


def _is_empty(path: str) -> bool:
    try:
        with os.scandir(path) as entries:
            for _entry in entries:
                return False
    except OSError:
        return False
    return True


def _format_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", help="staging root, e.g. /CloudNAS/115open/.tg-file-monitor-staging")
    parser.add_argument("--config-dir", default="/app/config", help="directory holding file_sync_receipts.sqlite3")
    parser.add_argument("--older-than-hours", type=float, default=DEFAULT_OLDER_THAN_HOURS)
    parser.add_argument("--prefix", action="append", default=[], help="only entries with this prefix (repeatable)")
    parser.add_argument("--empty-only", action="store_true", help="only remove directories that are already empty")
    parser.add_argument("--max-delete", type=int, default=DEFAULT_MAX_DELETE)
    parser.add_argument("--apply", action="store_true", help="actually delete (default is a dry run)")
    parser.add_argument("--list", type=int, default=20, help="how many entries to print")
    args = parser.parse_args()

    roots = _iter_staging_roots(args.root)
    if not roots:
        print("没有找到任何 .tg-file-monitor-staging 目录", file=sys.stderr)
        return 1

    db_path = os.path.join(args.config_dir, "file_sync_receipts.sqlite3")
    live_keys = _live_file_stage_keys(db_path)
    cutoff = time.time() - max(0.0, args.older_than_hours) * 3600.0
    prefixes = tuple(args.prefix) if args.prefix else ()

    total_scanned = 0
    total_candidates = 0
    total_bytes = 0
    deleted = 0
    failed = 0

    for root in roots:
        print(f"=== {root}")
        try:
            names = sorted(os.listdir(root))
        except OSError as exc:
            print(f"  无法读取: {exc}", file=sys.stderr)
            continue

        keep_live = 0
        candidates: list[tuple[str, int, float]] = []
        for name in names:
            if name in (".keep",) or name.startswith("."):
                continue
            total_scanned += 1
            if prefixes and not name.startswith(prefixes):
                continue
            path = os.path.join(root, name)
            try:
                stat = os.stat(path)
            except OSError:
                continue
            if stat.st_mtime > cutoff:
                continue
            if name.startswith("file-") and name[len("file-"):] in live_keys:
                keep_live += 1
                continue
            if args.empty_only and not _is_empty(path):
                continue
            candidates.append((path, stat.st_size, stat.st_mtime))

        candidates.sort(key=lambda item: item[2])
        total_candidates += len(candidates)
        print(f"  条目 {len(names)}，符合条件 {len(candidates)}，保留在途暂存 {keep_live}")

        for index, (path, _size, _mtime) in enumerate(candidates[: max(0, args.max_delete - deleted)]):
            entries_bytes, entries = _directory_size(path)
            total_bytes += entries_bytes
            if index < args.list:
                print(
                    "   - {}{} ({} 项, {})".format(
                        os.path.basename(path),
                        "" if args.apply else "  [dry-run]",
                        entries,
                        _format_size(entries_bytes),
                    )
                )
            if not args.apply:
                deleted += 1
                continue
            try:
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                deleted += 1
            except OSError as exc:
                failed += 1
                print(f"   删除失败 {path}: {exc}", file=sys.stderr)

    mode = "已删除" if args.apply else "待删除（dry-run）"
    print()
    print(f"扫描 {total_scanned} 项，命中 {total_candidates} 项，{mode} {deleted} 项，失败 {failed} 项")
    print(f"预计释放约 {_format_size(total_bytes)}")
    if not args.apply:
        print("加上 --apply 才会真正删除。")
    elif total_candidates > deleted:
        print(f"注意：本次有删除上限 {args.max_delete}，还有 {total_candidates - deleted} 项未处理，可再跑一次。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
