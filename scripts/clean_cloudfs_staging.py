#!/usr/bin/env python3
"""Clean leftover CloudFS staging directories.

The file monitor stages uploads under ``<mount>/.tg-file-monitor-staging`` and
only publishes them after the cloud backend confirms the upload.  When a mount
dies mid-request, or when the persistence gate can never succeed, the staged
copies stay behind.  On the netcup deployment that accumulated 13788 entries
inside ``/CloudNAS/115open/.tg-file-monitor-staging``.

This helper is deliberately conservative:

* it only ever looks inside ``*/.tg-file-monitor-staging`` directories;
* entries are sharded one level deep (``<root>/ab/series-<digest>``) as of
  v0.10.93; legacy flat entries are still found and cleaned;
* it never touches the media destinations themselves;
* it runs as a dry run unless ``--apply`` is given;
* it keeps directories still referenced by the staging journal;
* it deletes at most ``--max-delete`` entries per run (default 500) so a slow
  FUSE mount cannot turn into an unbounded delete storm;
* every blocking mount operation is guarded by a watchdog alarm so a dead
  FUSE mount fails loudly instead of hanging silently in D state.

Examples::

    # what is in there?
    python3 scripts/clean_cloudfs_staging.py

    # remove empty husks left by interrupted publishes
    python3 scripts/clean_cloudfs_staging.py --empty-only --older-than-hours 1 --apply

    # remove everything older than 3 days, at most 2000 entries
    python3 scripts/clean_cloudfs_staging.py --older-than-hours 72 --max-delete 2000 --apply

Notes::

    --prefix matches entry NAMES inside the staging directory (e.g.
    "series-", "file-"), NOT mount paths.  Do not pass the staging path itself.

    --config-dir must point at the directory holding
    file_sync_receipts.sqlite3.  Inside the container that is /app/config; on
    the host it is whatever path is bind-mounted to /app/config (find it with
    ``docker inspect tg-file-monitor --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{"\\n"}}{{end}}'``).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path

STAGING_DIRNAME = ".tg-file-monitor-staging"
STAGING_DIRNAME_ENV = "CLOUDFS_STAGING_DIRNAME"
# Staged entries are sharded by digest prefix (``<root>/ab/series-<digest>``)
# so one directory can never grow into the thousands of entries that make
# CloudDrive stop answering.  Flat entries from older versions are still found
# directly under the root.
ENTRY_PREFIXES = ("series-", "file-", "backup-")
DEFAULT_MAX_DELETE = 500
DEFAULT_OLDER_THAN_HOURS = 24.0
DEFAULT_TIMEOUT_SECONDS = 30.0


def _resolve_dirname(explicit: str | None) -> str:
    """Staging dir name to clean; follows the override used by file_monitor."""
    raw = str(explicit or "").strip()
    if not raw:
        raw = (os.environ.get(STAGING_DIRNAME_ENV) or "").strip()
    if not raw or raw in (".", "..") or "/" in raw:
        return STAGING_DIRNAME
    return raw


class MountTimeout(TimeoutError):
    """A mount operation exceeded the watchdog budget."""


def _alarm_guard(seconds: float, description: str, fn, *args):
    """Run ``fn`` under a SIGALRM watchdog (Linux only, no-op elsewhere)."""
    if seconds <= 0 or not hasattr(signal, "SIGALRM"):
        return fn(*args)

    def _on_alarm(signum, frame):
        raise MountTimeout(f"{description} 超过 {seconds:g}s 未响应（挂载可能已卡死）")

    old_handler = signal.signal(signal.SIGALRM, _on_alarm)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return fn(*args)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old_handler)


def _iter_staging_roots(explicit_root: str | None, timeout: float, dirname: str) -> list[str]:
    if explicit_root:
        return [os.path.abspath(explicit_root)]
    roots = []
    base = "/CloudNAS"
    try:
        names = _alarm_guard(
            timeout, f"枚举 {base}", lambda: sorted(os.listdir(base))
        )
    except MountTimeout as exc:
        print(f"挂载根 {base} 无响应: {exc}", file=sys.stderr)
        return []
    except OSError as exc:
        print(f"无法扫描 {base}: {exc}", file=sys.stderr)
        return roots
    for name in names:
        candidate = os.path.join(base, name, dirname)
        try:
            if _alarm_guard(timeout, f"stat {candidate}", os.path.isdir, candidate):
                roots.append(candidate)
        except MountTimeout as exc:
            print(f"跳过无响应的挂载 {candidate}: {exc}", file=sys.stderr)
        except OSError:
            continue
    return roots


def _probe_readdir(path: str, timeout: float) -> None:
    """Open the directory and read one entry to prove the mount responds."""
    def _probe() -> str | None:
        with os.scandir(path) as entries:
            for entry in entries:
                return entry.name
        return None

    try:
        _alarm_guard(timeout, f"读取目录 {path}", _probe)
    except MountTimeout:
        print(
            f"\n[ABORT] 目录 {path} 在 {timeout:g}s 内连第一个条目都读不出来，"
            f"挂载对这一层已卡死（此前实测会永远停在 D 状态）。",
            file=sys.stderr,
        )
        print(
            "处置：先 Ctrl+C 本脚本（无效也无妨，它还没删任何东西）；"
            "停文件监控 → 重启 clouddrive2 容器解除挂死请求后再试。",
            file=sys.stderr,
        )
        raise SystemExit(2)
    except OSError as exc:
        print(f"\n[ABORT] 无法读取目录 {path}: {exc}", file=sys.stderr)
        raise SystemExit(2)


def _iter_entry_names(path: str, timeout: float, progress_every: int = 500) -> list[str]:
    """Stream directory entries with progress lines so slow mounts stay visible."""
    names: list[str] = []
    started = time.monotonic()
    handle = _alarm_guard(timeout, f"打开目录 {path}", os.scandir, path)
    with handle as entries:
        for entry in entries:
            name = _alarm_guard(
                timeout, f"读取 {path} 下一项", lambda e=entry: e.name
            )
            names.append(name)
            if len(names) % progress_every == 0:
                rate = len(names) / max(1e-9, time.monotonic() - started)
                print(f"  …已枚举 {len(names)} 项（{rate:.0f} 项/s），仍在继续", flush=True)
    return names


def _expand_staging_entries(root: str, names: list[str], timeout: float):
    """Yield ``(entry_name, path)`` for sharded and legacy layouts alike.

    Current versions shard the staging root by digest prefix
    (``<root>/ab/series-<digest>``) so no single directory can grow into the
    thousands of entries that make CloudDrive stop answering.  Entries written
    by older versions sit directly under the root and are handled the same way.
    """
    for name in names:
        if name in (".keep",) or name.startswith("."):
            continue
        path = os.path.join(root, name)
        if name.startswith(ENTRY_PREFIXES):
            yield name, path
            continue
        try:
            children = _iter_entry_names(path, timeout, progress_every=2000)
        except (MountTimeout, OSError) as exc:
            print(f"  跳过无法枚举的分片目录 {name}: {exc}", file=sys.stderr)
            continue
        for child in sorted(children):
            if child.startswith("."):
                continue
            yield child, os.path.join(path, child)


def _stat_guarded(path: str, timeout: float) -> os.stat_result | None:
    try:
        return _alarm_guard(timeout, f"stat {path}", os.stat, path)
    except MountTimeout:
        print(f"  stat 超时，跳过 {path}", file=sys.stderr)
        return None
    except OSError:
        return None


def _resolve_journal_path(config_dir: str) -> tuple[str, bool]:
    db_path = os.path.join(config_dir, "file_sync_receipts.sqlite3")
    if os.path.isfile(db_path):
        return db_path, True
    script_dir = Path(__file__).resolve().parent
    fallbacks = [
        script_dir.parent / "config" / "file_sync_receipts.sqlite3",
        Path("config") / "file_sync_receipts.sqlite3",
    ]
    for candidate in fallbacks:
        if candidate.is_file():
            return str(candidate), True
    return db_path, False


def _live_file_stage_keys(db_path: str) -> set[str]:
    """Keys still waiting for publication, so their staging must be kept."""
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


def _is_empty(path: str, timeout: float) -> bool:
    def _first_entry() -> str | None:
        with os.scandir(path) as entries:
            for entry in entries:
                return entry.name
        return None

    try:
        return _alarm_guard(timeout, f"检查是否为空 {path}", _first_entry) is None
    except (MountTimeout, OSError):
        print(f"  无法确认是否为空（按非空处理，跳过）: {path}", file=sys.stderr)
        return False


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
    parser.add_argument("--dirname", default="", help=f"staging directory name (default: ${STAGING_DIRNAME_ENV} or {STAGING_DIRNAME})")
    parser.add_argument("--config-dir", default="", help="directory holding file_sync_receipts.sqlite3 (container: /app/config; host: the bind-mounted source)")
    parser.add_argument("--older-than-hours", type=float, default=DEFAULT_OLDER_THAN_HOURS)
    parser.add_argument("--prefix", action="append", default=[], help="only entries whose NAME starts with this prefix, e.g. --prefix series- (repeatable; NOT a mount path)")
    parser.add_argument("--empty-only", action="store_true", help="only remove directories that are already empty")
    parser.add_argument("--ignore-live-journal", action="store_true", help="also clean file-* entries the journal still marks as unpublished; only when those tasks are known to be wedged")
    parser.add_argument("--max-delete", type=int, default=DEFAULT_MAX_DELETE)
    parser.add_argument("--apply", action="store_true", help="actually delete (default is a dry run)")
    parser.add_argument("--list", type=int, default=20, help="how many entries to print")
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS, help="watchdog for each blocking mount call (default 30; 0 disables)")
    args = parser.parse_args()

    prefixes = tuple(args.prefix) if args.prefix else ()
    for prefix in prefixes:
        if "/" in prefix:
            print(
                f"[用法错误] --prefix 匹配的是暂存目录里的条目名（如 series-、file-），"
                f"不是挂载路径：{prefix!r} 含 /，这样永远匹配不到任何条目。",
                file=sys.stderr,
            )
            return 1

    timeout = max(0.0, args.timeout_seconds)
    dirname = _resolve_dirname(args.dirname)
    roots = _iter_staging_roots(args.root, timeout, dirname)
    if not roots:
        print(f"没有找到任何 {dirname} 目录", file=sys.stderr)
        return 1
    print(f"暂存目录名: {dirname}")

    db_path, journal_found = _resolve_journal_path(args.config_dir)
    if journal_found:
        print(f"暂存日志: {db_path}")
    else:
        print(
            f"[警告] 找不到暂存日志 {db_path}\n"
            "  → journal 保留逻辑失效，file-* 开头的在途暂存不会被识别，\n"
            "    --apply 模式下可能误删仍在使用的暂存。先找到宿主机上的真实路径：\n"
            "    docker inspect tg-file-monitor --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{\"\\n\"}}{{end}}'\n"
            "    然后用 --config-dir 指向它。",
            file=sys.stderr,
        )
        if args.apply:
            print("[ABORT] --apply 模式下不允许在缺少暂存日志时继续，请先补 --config-dir。", file=sys.stderr)
            return 1

    live_keys = (
        _live_file_stage_keys(db_path)
        if journal_found and not args.ignore_live_journal
        else set()
    )
    cutoff = time.time() - max(0.0, args.older_than_hours) * 3600.0

    total_scanned = 0
    total_candidates = 0
    total_bytes = 0
    total_live = 0
    deleted = 0
    failed = 0

    for root in roots:
        print(f"=== {root}")
        _probe_readdir(root, timeout)
        print(f"  枚举中（每 {500} 项报一次进度，首次枚举大目录可能需要数分钟）…", flush=True)
        try:
            names = _iter_entry_names(root, timeout)
        except MountTimeout as exc:
            print(f"  [ABORT] 枚举中断: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"  无法读取: {exc}", file=sys.stderr)
            continue
        names = sorted(names)

        keep_live = 0
        scanned_before = total_scanned
        candidates: list[tuple[str, int, float]] = []
        for name, path in _expand_staging_entries(root, names, timeout):
            total_scanned += 1
            if prefixes and not name.startswith(prefixes):
                continue
            stat = _stat_guarded(path, timeout)
            if stat is None:
                continue
            if stat.st_mtime > cutoff:
                continue
            if name.startswith("file-") and name[len("file-"):] in live_keys:
                keep_live += 1
                continue
            if args.empty_only and not _is_empty(path, timeout):
                continue
            candidates.append((path, stat.st_size, stat.st_mtime))

        candidates.sort(key=lambda item: item[2])
        total_candidates += len(candidates)
        total_live += keep_live
        print(
            f"  条目 {total_scanned - scanned_before}，符合条件 {len(candidates)}，"
            f"保留在途暂存 {keep_live}"
        )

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
                    _alarm_guard(timeout * 10, f"删除 {path}", shutil.rmtree, path)
                else:
                    _alarm_guard(timeout, f"删除 {path}", os.remove, path)
                deleted += 1
                if deleted % 50 == 0:
                    print(f"  …已删除 {deleted} 项", flush=True)
            except MountTimeout as exc:
                failed += 1
                print(f"   删除超时（挂载无响应，停止本次运行避免卡死）: {exc}", file=sys.stderr)
                break
            except OSError as exc:
                failed += 1
                print(f"   删除失败 {path}: {exc}", file=sys.stderr)

    mode = "已删除" if args.apply else "待删除（dry-run）"
    print()
    print(f"扫描 {total_scanned} 项，命中 {total_candidates} 项，{mode} {deleted} 项，失败 {failed} 项")
    print(f"预计释放约 {_format_size(total_bytes)}")
    if total_live:
        print(
            f"保留在途暂存 {total_live} 项（journal 标记为未发布）。"
            "确认这些任务已卡死、不会再重试时，可加 --ignore-live-journal 一并清理。"
        )
    if not args.apply:
        print("加上 --apply 才会真正删除。")
    elif total_candidates > deleted:
        print(f"注意：本次有删除上限 {args.max_delete}，还有 {total_candidates - deleted} 项未处理，可再跑一次。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
