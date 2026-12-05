# file_monitor.py
import os
import errno
import json
import time
import shutil
import subprocess
import tempfile
import hashlib
import re
import glob
import unicodedata
import uuid
import sqlite3
import traceback
import urllib.request

def _remote_name_key(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    # CloudFS mounts commonly expose simplified Chinese while the 115 API
    # retains traditional names. Use the same normalization for both sides
    # before matching source folders and relative file paths.
    if _TRAD_TO_SIMP is not None:
        try:
            text = _TRAD_TO_SIMP.convert(text)
        except Exception:
            pass
    return re.sub(r"\s+", "", text).casefold()
import threading
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

from app.config_utils import (
    load_json_dict_from_disk as _shared_load_json_dict_from_disk,
    normalize_extension_whitelist as _shared_normalize_extension_whitelist,
)

# 直接使用项目本地的 115 API 客户端（不要回退到其他项目路径）
try:
    from app.api_115 import Client115
except Exception:
    # 若本地客户端不可用，则禁用 115 功能
    Client115 = None

try:
    from app.api_guangya import ClientGuangya, GuangyaAuthError, calculate_gcid
except Exception:
    ClientGuangya = None

    class GuangyaAuthError(Exception):
        pass

    def calculate_gcid(_path):
        return ""

try:
    from opencc import OpenCC
except Exception:
    OpenCC = None

_TRAD_TO_SIMP = None
_RAR_EXTRACT_SEMAPHORE = threading.BoundedSemaphore(1)
if OpenCC is not None:
    try:
        _TRAD_TO_SIMP = OpenCC("t2s")
    except Exception:
        _TRAD_TO_SIMP = None

# --- Paths & Config ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 尝试定位 config 目录
CONFIG_DIR = os.path.join(BASE_DIR, 'config')
if not os.path.exists(CONFIG_DIR):
    CONFIG_DIR = os.path.abspath('config')

CONFIG_FILE = os.path.join(CONFIG_DIR, 'config.json')

# 加载环境变量 (优先加载 config/.env)
try:
    load_dotenv(os.path.join(CONFIG_DIR, '.env'))
except Exception:
    pass

# 全局 DEBUG 标志
DEBUG_MODE = False

_DEFAULT_CONFIG = {
    "file_monitoring_tasks": [],
    "debug_mode": False,
    "file_monitor_scan_interval": 5,
    "file_monitor_dir_state_check_interval": 30,
    "file_monitor_max_workers": 1,
    "file_monitor_rar_max_workers": 1,
    "115_auto_cleanup_enabled": False,
    "115_auto_cleanup_cid": "",
    "115_auto_cleanup_interval_minutes": 1440,
    "115_auto_cleanup_include_dirs": False,
    "115_jav_rename_enabled": False,
    "115_jav_rename_cid": "",
    "115_jav_rename_interval_minutes": 5,
    "115_jav_rename_min_age_seconds": 120,
    "guangya_flash_sync_enabled": False,
    "cloudfs_guangya_mount_roots": [],
}

_CONFIG_CACHE = None
_CONFIG_MTIME = None
_CONFIG_LAST_CHECK = 0.0
_CONFIG_CHECK_INTERVAL = 2.0
_RECORDING_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}[_:-]\d{2}[_:-]\d{2}")
_POST_COPY_VERIFY_ATTEMPTS = 4
_POST_COPY_VERIFY_RETRY_DELAY_SECONDS = 0.25
_CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS = 30 * 60
_CLOUDFS_PERSISTENCE_CONFIRM_POLL_SECONDS = 10
_SYNC_STEM_MAX_BYTES = 220
_SYNC_NAME_MAX_BYTES = 240

_JAV_CODE_FC2_RE = re.compile(r"FC2-\d{5,8}(?![\d.])", re.IGNORECASE)
_JAV_CODE_GENERIC_RE = re.compile(r"[A-Za-z]{2,6}-\d{2,5}(?![\d.])")
_JAV_VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".rmvb", ".m4v", ".mpg", ".mpeg", ".flv", ".iso"}


def _extract_jav_code(filename: str):
    """从文件名中提取番号。返回大写番号；无法可靠识别返回 None。

    编号数字后紧跟数字或小数点的（如 HMN-7880.11.2）视为脏编号，不识别，
    避免错误改名——这种文件留给人工处理。
    """
    stem = os.path.splitext(str(filename or ""))[0]
    if not stem:
        return None
    m = _JAV_CODE_FC2_RE.search(stem)
    if not m:
        m = _JAV_CODE_GENERIC_RE.search(stem)
    if not m:
        return None
    return m.group(0).upper()


def _rename_jav_files_in_115_folder(client_115, target_cid: str, min_age_seconds: int = 120):
    """把指定 115 目录里"番号+长标题"的视频文件重命名为 纯番号.扩展名。

    幂等：已是纯番号名 / 识别不出番号 / 目标名已存在 / 太新的文件均跳过。
    返回 (renamed, scanned, message)。
    """
    renamed = 0
    scanned = 0
    errors = []
    offset = 0
    now_ts = time.time()
    while True:
        result = client_115.list_folder_items(target_cid, offset=offset, limit=1150)
        if not result.get("success"):
            return renamed, scanned, f"读取目录失败: {result.get('message') or '未知错误'}"
        items = result.get("items") or []
        if not items:
            break
        names_seen = {str(it.get("name") or "") for it in items}
        for item in items:
            scanned += 1
            if item.get("is_dir"):
                continue
            name = str(item.get("name") or "")
            ext = os.path.splitext(name)[1].lower()
            if ext not in _JAV_VIDEO_EXTS:
                continue
            stem = name[: len(name) - len(ext)]
            code = _extract_jav_code(name)
            if not code or stem.upper() == code:
                continue
            mtime = item.get("mtime") or 0
            if mtime and (now_ts - float(mtime)) < min_age_seconds:
                continue
            new_name = f"{code}{ext}"
            if new_name in names_seen:
                errors.append(f"目标名已存在，跳过: {name}")
                continue
            rename_result = client_115.rename_item(item.get("id"), new_name)
            if rename_result.get("success"):
                renamed += 1
                log_message(f"🏷️ 115 番号改名: {name} -> {new_name}")
            else:
                errors.append(f"{name}: {rename_result.get('message') or '重命名失败'}")
        # 改名后目录已变化，继续翻页风险高；一轮最多扫 1150 条，剩余下轮处理
        break
    message = "; ".join(errors[:5]) if errors else ""
    return renamed, scanned, message


def _load_config_from_disk():
    config = _shared_load_json_dict_from_disk(CONFIG_FILE, default=_DEFAULT_CONFIG)
    if os.environ.get('COOKIE_115'):
        config['115_cookie'] = os.environ.get('COOKIE_115')
    elif os.environ.get('WEB_115_COOKIE'):
        config['115_cookie'] = os.environ.get('WEB_115_COOKIE')
    return config


def load_config():
    global _CONFIG_CACHE, _CONFIG_MTIME, _CONFIG_LAST_CHECK, DEBUG_MODE
    now = time.monotonic()
    if _CONFIG_CACHE is not None and (now - _CONFIG_LAST_CHECK) < _CONFIG_CHECK_INTERVAL:
        return _CONFIG_CACHE

    _CONFIG_LAST_CHECK = now
    try:
        mtime = os.path.getmtime(CONFIG_FILE)
    except Exception:
        mtime = None

    if _CONFIG_CACHE is not None and mtime == _CONFIG_MTIME:
        return _CONFIG_CACHE

    config = _load_config_from_disk()
    _CONFIG_CACHE = config
    _CONFIG_MTIME = mtime
    DEBUG_MODE = bool(config.get('debug_mode', False))
    return config

def log_message(message, level="INFO"):
    """输出日志，level 可以是 INFO, DEBUG, ERROR，支持 ANSI 颜色"""
    timestamp = time.strftime('%Y-%m-%d %H:%M:%S')
    if level == "DEBUG" and not DEBUG_MODE:
        return  # DEBUG 模式关闭时不输出 DEBUG 日志
    
    # ANSI 颜色代码
    color_reset = '\033[0m'
    color_map = {
        'DEBUG': '\033[90m',    # 灰色
        'ERROR': '\033[91m',    # 红色
        'INFO': ''              # 默认颜色
    }
    
    # 根据消息内容添加颜色
    msg_color = ''
    if '✅' in message or '成功' in message:
        msg_color = '\033[92m'  # 绿色
    elif '⚡' in message or '秒传' in message:
        msg_color = '\033[96m'  # 青色
    elif '🗑️' in message or '删除' in message:
        msg_color = '\033[93m'  # 黄色
    elif '❌' in message or '失败' in message:
        msg_color = '\033[91m'  # 红色
    elif '⚠️' in message or '警告' in message:
        msg_color = '\033[93m'  # 黄色
    
    level_color = color_map.get(level, '')
    
    if msg_color or level_color:
        print(f"{msg_color or level_color}[{timestamp}] [{level}] {message}{color_reset}")
    else:
        print(f"[{timestamp}] [{level}] {message}")

def debug_log(message):
    """便捷的 DEBUG 日志函数"""
    log_message(message, level="DEBUG")


class _LockedClientProxy:
    _CONCURRENT_METHODS = frozenset({
        "check_file_exists", "list_folder_items", "ensure_folder_path", "_call_p115_metadata",
    })

    def __init__(self, client, lock):
        self._client = client
        self._lock = lock
        self.cookie = getattr(client, "cookie", None)

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def locked_call(*args, **kwargs):
            if name in self._CONCURRENT_METHODS:
                return attr(*args, **kwargs)
            with self._lock:
                return attr(*args, **kwargs)

        return locked_call


def _resolve_file_monitor_max_workers(config):
    default_workers = int(_DEFAULT_CONFIG.get("file_monitor_max_workers", 1) or 1)
    try:
        workers = int((config or {}).get("file_monitor_max_workers", default_workers) or default_workers)
    except Exception:
        workers = default_workers
    return max(1, min(workers, 10))


def _resolve_rar_max_workers(config):
    try:
        workers = int((config or {}).get("file_monitor_rar_max_workers", 1) or 1)
    except Exception:
        workers = 1
    return max(1, min(workers, 4))


def _file_monitor_can_submit(pending_transfers, max_workers):
    """Apply a lowered runtime limit even before the old executor is replaced."""
    return len(pending_transfers or {}) < max(1, int(max_workers or 1))


# A worker blocked inside an uninterruptible FUSE/CloudDrive request can never
# be interrupted or killed, so it would otherwise reserve its slot forever and
# starve every later item.  Observed in production: two wedged workers made the
# whole recursive sync stop submitting for hours while still logging "检测到稳定".
_FILE_MONITOR_STUCK_TASK_TIMEOUT_SECONDS = 30 * 60
_FILE_MONITOR_STUCK_LOG_INTERVAL_SECONDS = 300
_FILE_MONITOR_SLOT_FULL_LOG_INTERVAL_SECONDS = 60
_file_monitor_stuck_task_log_state = {}
_file_monitor_slot_full_log_state = {}
_file_monitor_watchdog_lock = threading.Lock()


def _file_monitor_prune_stale_pending(pending_transfers):
    """Flag tasks wedged past the watchdog window so they stop holding slots.

    Threads that are stuck inside a mount syscall cannot be killed; the only
    way to keep the sync queue alive is to stop counting them against the pool
    limit.  The path stays in ``active_transfer_paths`` so the same item is not
    dispatched twice.
    """
    now = time.monotonic()
    stale = []
    for future, info in list((pending_transfers or {}).items()):
        if not isinstance(info, dict) or info.get("stuck"):
            continue
        try:
            if future.done():
                continue
        except Exception:
            continue
        started = info.get("started_at")
        if started is None:
            info["started_at"] = now
            continue
        try:
            started = float(started)
        except (TypeError, ValueError):
            info["started_at"] = now
            continue
        if now - started < _FILE_MONITOR_STUCK_TASK_TIMEOUT_SECONDS:
            continue
        info["stuck"] = True
        stale.append((str(info.get("filepath") or info.get("filename") or "?"), now - started))

    if stale:
        reported = []
        with _file_monitor_watchdog_lock:
            for key, elapsed in stale:
                if now - _file_monitor_stuck_task_log_state.get(key, 0.0) >= _FILE_MONITOR_STUCK_LOG_INTERVAL_SECONDS:
                    _file_monitor_stuck_task_log_state[key] = now
                    reported.append((key, elapsed))
        for key, elapsed in reported:
            log_message(
                "🚨 同步任务已卡死 {:.0f} 分钟（疑似卡在网盘挂载的系统调用上，线程无法中断），"
                "已释放其工作槽位以保证队列继续: {}".format(
                    elapsed / 60.0,
                    os.path.basename(key),
                ),
                level="ERROR",
            )
    return stale


def _file_monitor_log_slot_exhausted(kind, pending_transfers, limit):
    """Make a saturated worker pool visible instead of silently skipping."""
    now = time.monotonic()
    with _file_monitor_watchdog_lock:
        if now - _file_monitor_slot_full_log_state.get(kind, 0.0) < _FILE_MONITOR_SLOT_FULL_LOG_INTERVAL_SECONDS:
            return
        _file_monitor_slot_full_log_state[kind] = now
    ages = []
    wedged = 0
    for info in (pending_transfers or {}).values():
        if not isinstance(info, dict) or info.get("executor_kind") != kind:
            continue
        if info.get("stuck"):
            # Already released by the watchdog; counting it here used to make
            # the log claim "4/2 slots full, oldest 49 min" and hid the fact
            # that the queue was actually still moving.
            wedged += 1
            continue
        try:
            ages.append(now - float(info.get("started_at") or now))
        except (TypeError, ValueError):
            continue
    oldest = max(ages) if ages else 0.0
    suffix = (
        f"；另有 {wedged} 个任务已判定卡死在挂载调用上并释放槽位"
        f"（需修复或重启对应挂载才能让其退出）"
        if wedged
        else ""
    )
    log_message(
        f"⏳ {kind} 同步槽位已满（{len(ages)}/{max(1, int(limit or 1))}），"
        f"最旧在途任务已运行 {oldest / 60.0:.0f} 分钟；新任务排队等待，未丢任务{suffix}",
        level="WARN",
    )


def _file_monitor_pending_kind_count(pending_transfers, kind):
    """Count live workers; wedged ones must not reserve a slot forever."""
    return sum(
        1
        for info in (pending_transfers or {}).values()
        if isinstance(info, dict)
        and info.get("executor_kind") == kind
        and not info.get("stuck")
    )


def _file_monitor_task_priority(task):
    """Schedule fast directory second-transfer work before local copies."""
    task = task or {}
    if task.get("enable_second_transfer") and task.get("sync_remove_empty_subdirs"):
        return 0
    if task.get("enable_second_transfer"):
        return 1
    return 2


def _is_recursive_file_sync_task(task):
    return bool(
        (task or {}).get("recursive_file_sync")
        or (task or {}).get("incremental_directory_sync")
    )


def _uses_atomic_recursive_directory_publish(task):
    """Publish Huangguo recursive tasks one complete series at a time."""
    task = task or {}
    if "atomic_recursive_directory_publish" in task:
        return bool(task.get("atomic_recursive_directory_publish"))
    if not _is_recursive_file_sync_task(task):
        return False
    paths = " ".join(
        str(task.get(key) or "")
        for key in ("source_dir", "destination_dir")
    ).casefold()
    return any(
        marker in paths
        for marker in ("黄果", "huangguo", "ai换脸", "ai魔改", "ai成人漫剧", "ai_huanlian", "ai_mogai", "ai_manju")
    )


def _requires_video_for_poster(task):
    """AI clip tasks must not publish a poster without its video."""
    task = task or {}
    if "require_video_for_poster" in task:
        return bool(task.get("require_video_for_poster"))
    paths = " ".join(str(task.get(key) or "") for key in ("source_dir", "destination_dir"))
    return "ai换脸" in paths or "ai魔改" in paths


def compute_sha1(file_path, chunk_size=8 * 1024 * 1024):
    """按块计算文件的 SHA1 哈希值，默认 8MB 块大小。"""
    h = hashlib.sha1()
    try:
        with open(file_path, 'rb') as f:
            while True:
                data = f.read(chunk_size)
                if not data:
                    break
                h.update(data)
        return h.hexdigest()
    except Exception as e:
        log_message(f"⚠️ 计算文件 SHA1 失败（文件可能被占用/移动或挂载暂不可读）: {file_path}: {e}", level="WARNING")
        return None

def _verify_file_integrity_with_metadata_once(source_path, target_path):
    if not os.path.exists(target_path):
        return False, f"目标文件不存在: {target_path}", {}

    if not os.path.isfile(source_path) or not os.path.isfile(target_path):
        return False, "仅支持文件完整性校验（目录跳过）", {}

    try:
        source_size = os.path.getsize(source_path)
        target_size = os.path.getsize(target_path)
    except Exception as e:
        return False, f"读取文件大小失败: {e}", {}

    if source_size != target_size:
        return False, f"文件大小不一致，源: {source_size}，目标: {target_size}", {}

    source_sha1 = compute_sha1(source_path)
    target_sha1 = compute_sha1(target_path)
    if not source_sha1 or not target_sha1:
        return False, "SHA1 计算失败", {}

    if source_sha1 != target_sha1:
        return False, f"SHA1 不一致，源: {source_sha1}，目标: {target_sha1}", {}

    metadata = {"size": source_size, "sha1": source_sha1.upper()}
    return True, f"校验通过，大小: {source_size}，SHA1: {source_sha1}", metadata


def _verify_file_integrity_once(source_path, target_path):
    verified, detail, _metadata = _verify_file_integrity_with_metadata_once(
        source_path,
        target_path,
    )
    return verified, detail


def verify_file_integrity(source_path, target_path, attempts=1, retry_delay=0.25):
    """校验文件完整性：先比大小，再比 SHA1；网盘挂载允许短暂重试。"""
    try:
        attempts = max(1, int(attempts or 1))
    except Exception:
        attempts = 1
    try:
        retry_delay = max(0.0, float(retry_delay or 0.0))
    except Exception:
        retry_delay = 0.0

    last_result = (False, "校验未执行")
    for index in range(attempts):
        last_result = _verify_file_integrity_once(source_path, target_path)
        if last_result[0]:
            return last_result
        if index < attempts - 1:
            time.sleep(retry_delay)
    return last_result


def verify_file_integrity_with_metadata(source_path, target_path, attempts=1, retry_delay=0.25):
    """Integrity verification that also returns the trusted local size/SHA1."""
    try:
        attempts = max(1, int(attempts or 1))
    except Exception:
        attempts = 1
    try:
        retry_delay = max(0.0, float(retry_delay or 0.0))
    except Exception:
        retry_delay = 0.0

    last_result = (False, "校验未执行", {})
    for index in range(attempts):
        last_result = _verify_file_integrity_with_metadata_once(source_path, target_path)
        if last_result[0]:
            return last_result
        if index < attempts - 1:
            time.sleep(retry_delay)
    return last_result

def _recording_folder_name_from_filename(filename):
    stem = os.path.splitext(str(filename or ""))[0]
    match = _RECORDING_TIMESTAMP_RE.search(stem)
    if not match:
        return ""
    folder_name = stem[:match.start()].strip(" ._-")
    if not folder_name:
        return ""
    folder_name = re.sub(r"[\\/]+", "_", folder_name)
    folder_name = folder_name.replace("\x00", "").strip(" ._-")
    return folder_name


def _shorten_sync_name(name):
    """Bound UTF-8 components, leaving room for Emby sidecars and duplicates.

    Hash the uncut stem so equal prefixes do not silently become one target;
    media and same-stem NFO files retain matching names. The result is stable
    across retries and repeated calls. Only conventional extensions are kept.
    """
    stem, ext = os.path.splitext(name)
    if len(ext.encode("utf-8")) > _SYNC_NAME_MAX_BYTES - _SYNC_STEM_MAX_BYTES:
        stem, ext = name, ""
    encoded = stem.encode("utf-8")
    if len(encoded) <= _SYNC_STEM_MAX_BYTES:
        return name
    digest = hashlib.sha256(encoded).hexdigest()[:12]
    prefix = encoded[:_SYNC_STEM_MAX_BYTES - len(digest) - 1].decode("utf-8", errors="ignore")
    return f"{prefix}_{digest}{ext}"


def _normalize_destination_relative_path(filename):
    rel_path = os.path.normpath(str(filename or "").replace("\\", os.sep))
    if rel_path in ("", ".") or os.path.isabs(rel_path):
        return _shorten_sync_name(os.path.basename(rel_path))
    if rel_path == ".." or rel_path.startswith(f"..{os.sep}"):
        return _shorten_sync_name(os.path.basename(rel_path))
    return os.path.join(*(_shorten_sync_name(part) for part in rel_path.split(os.sep)))


def _ensure_parent_dir(path):
    parent = os.path.dirname(path)
    if parent:
        # Never let a dead CloudDrive mount degrade into an ordinary host
        # directory.  This gate runs immediately before every low-level write
        # helper (copy, overwrite-copy, and FUSE rename).
        _ensure_cloudfs_destination_ready(parent)
        os.makedirs(parent, exist_ok=True)


def _temporary_target_path(target_path):
    target_dir = os.path.dirname(target_path) or "."
    # A legal final name plus the old .part suffix could exceed NAME_MAX.
    return os.path.join(target_dir, f".tg-sync.part-{uuid.uuid4().hex}")


def _atomic_staging_digest(source_dir, destination_dir, filename):
    """Stable identity of one source publication's staged copy.

    A random directory made every retry look like a new upload to CloudFS.
    Stable identity makes retries and process restarts resume the same remote
    objects instead of creating another batch of uploads.
    """
    identity = "\0".join(
        os.path.normpath(os.path.abspath(str(value or "")))
        for value in (source_dir, destination_dir, filename)
    )
    return hashlib.sha256(identity.encode("utf-8", errors="surrogatepass")).hexdigest()[:32]


def _atomic_staging_directory(staging_root, source_dir, destination_dir, filename):
    """Return the sharded staging directory for a source publication."""
    digest = _atomic_staging_digest(source_dir, destination_dir, filename)
    return os.path.join(str(staging_root), digest[:2], f"series-{digest}")


def _copy_file_for_sync(source_path, target_path, overwrite=False):
    _ensure_parent_dir(target_path)
    if not overwrite:
        shutil.copy2(source_path, target_path)
        return

    temp_path = _temporary_target_path(target_path)
    try:
        shutil.copy2(source_path, temp_path)
        os.replace(temp_path, target_path)
    finally:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass


def _cloudfs_mount_key(path):
    normalized = os.path.abspath(str(path or "")).replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if len(parts) < 2 or parts[0].casefold() != "cloudnas":
        return ""
    return f"/cloudnas/{parts[1].casefold()}"


class CloudFSMountUnavailable(OSError):
    """Raised when a configured CloudNAS destination is not mounted by FUSE."""


_MOUNTINFO_PATH = "/proc/self/mountinfo"


def _decode_mountinfo_field(value):
    """Decode the octal escaping used for paths in ``/proc/*/mountinfo``."""
    raw = str(value or "")
    output = bytearray()
    index = 0
    while index < len(raw):
        if (
            raw[index] == "\\"
            and index + 3 < len(raw)
            and re.fullmatch(r"[0-7]{3}", raw[index + 1:index + 4])
        ):
            output.append(int(raw[index + 1:index + 4], 8))
            index += 4
            continue
        output.extend(raw[index].encode("utf-8", "surrogateescape"))
        index += 1
    return output.decode("utf-8", "surrogateescape")


def _read_mountinfo(path=_MOUNTINFO_PATH):
    """Return ``(mountpoint, fstype)`` entries from Linux mountinfo.

    Keeping this parser separate makes the safety gate deterministic in unit
    tests and, more importantly, avoids treating an ordinary ext4 bind mount
    at ``/CloudNAS`` as a live CloudDrive mount after the FUSE process died.
    """
    entries = []
    try:
        with open(path, "r", encoding="utf-8", errors="surrogateescape") as handle:
            lines = handle
            for line in lines:
                left_right = line.rstrip("\n").split(" - ", 1)
                if len(left_right) != 2:
                    continue
                left, right = left_right
                left_fields = left.split()
                right_fields = right.split()
                if len(left_fields) < 5 or not right_fields:
                    continue
                mountpoint = _decode_mountinfo_field(left_fields[4])
                fstype = _decode_mountinfo_field(right_fields[0])
                entries.append((os.path.normpath(mountpoint), fstype))
    except (OSError, UnicodeError):
        return []
    return entries


def _is_fuse_filesystem(fstype):
    value = str(fstype or "").strip().casefold()
    return value.startswith("fuse")


def _cloudfs_mount_root(path):
    """Return the deepest FUSE mount containing *path*, or ``""``.

    A path outside ``/CloudNAS/<mount>`` is a normal local destination and is
    intentionally left unrestricted.  For CloudNAS paths, callers must use
    the returned mount root for staging/rename operations so a directory
    publish stays on one CloudDrive filesystem.
    """
    if not _cloudfs_mount_key(path):
        return ""
    candidate = os.path.normpath(os.path.abspath(str(path)))
    matches = []
    for mountpoint, fstype in _read_mountinfo():
        if not _is_fuse_filesystem(fstype):
            continue
        if candidate == mountpoint or candidate.startswith(mountpoint.rstrip("/") + os.sep):
            matches.append(mountpoint)
    if not matches:
        return ""
    return max(matches, key=len)


def _cloudfs_destination_status(path):
    """Validate a destination before any mkdir/copy/rename can touch it."""
    if not _cloudfs_mount_key(path):
        return True, ""
    candidate = os.path.normpath(os.path.abspath(str(path)))
    mount_root = _cloudfs_mount_root(candidate)
    if mount_root:
        return True, mount_root
    return False, (
        f"CloudNAS 目标未检测到 FUSE/CloudFS 挂载: {candidate}；"
        "为避免写入未挂载时的本地 ext4，已保留源文件并等待挂载恢复"
    )


def _ensure_cloudfs_destination_ready(path):
    ready, detail = _cloudfs_destination_status(path)
    if not ready:
        raise CloudFSMountUnavailable(detail, str(path))
    return detail


def _flush_file_to_mount(path):
    """Flush a staged file before the directory-level publish rename."""
    try:
        with open(path, "rb") as handle:
            os.fsync(handle.fileno())
    except (OSError, ValueError):
        # Some FUSE implementations do not expose fsync.  The closed copy is
        # still valid; the later rename remains the transaction boundary.
        return


def _extract_remote_directory_id(response):
    """Extract a directory CID from the varying ``fs_dir_getid`` responses."""
    if not isinstance(response, dict):
        return ""
    candidates = []
    for key in ("cid", "id", "file_id", "folder_id"):
        value = response.get(key)
        if value not in (None, "", 0, "0"):
            candidates.append(value)
    data = response.get("data")
    if isinstance(data, dict):
        for key in ("cid", "id", "file_id", "folder_id"):
            value = data.get(key)
            if value not in (None, "", 0, "0"):
                candidates.append(value)
        for key in ("data", "result", "info"):
            nested = data.get(key)
            if isinstance(nested, dict):
                nested_id = _extract_remote_directory_id(nested)
                if nested_id:
                    candidates.append(nested_id)
    for value in candidates:
        text = str(value or "").strip()
        if text and text not in ("0", "None"):
            return text
    return ""


def _remote_persistence_path(mount_root, local_path):
    try:
        relative = os.path.relpath(os.path.abspath(local_path), os.path.abspath(mount_root))
    except (OSError, ValueError):
        return ""
    if relative in (".", "") or relative == ".." or relative.startswith(".." + os.sep):
        return ""
    return "/" + relative.replace(os.sep, "/")


# Name of the hidden staging directory inside a CloudFS account.  Every file
# uploaded into one account shares this single directory, so once a mount stops
# serving it the whole sync queue is stuck: on netcup 13788 leftovers made the
# FUSE layer answer nothing, and every touch wedged the caller in D state.
# Overriding the name lets a broken staging directory be abandoned without
# waiting for the cloud side to be repaired.  Default keeps the historical name.
CLOUDFS_STAGING_DIRNAME_DEFAULT = ".tg-file-monitor-staging"
_CLOUDFS_STAGING_DIRNAME_ENV = "CLOUDFS_STAGING_DIRNAME"


def _cloudfs_staging_dirname():
    """Return the staging directory name, honouring CLOUDFS_STAGING_DIRNAME."""
    raw = (os.environ.get(_CLOUDFS_STAGING_DIRNAME_ENV) or "").strip()
    if not raw or raw in (".", "..") or "/" in raw or os.sep in raw:
        return CLOUDFS_STAGING_DIRNAME_DEFAULT
    return raw


# The staging area is an upload relay, not a cache: a complete copy is written
# there, confirmed against the cloud backend, then renamed into the final
# directory.  Only that happy path removed it, so a long-lived instance kept
# every failed or interrupted copy forever - on netcup 13788 entries piled up
# inside ONE directory until CloudDrive's readdir stopped answering and every
# caller wedged in D state.  Three guards replace that: shard the root so no
# single directory can grow unbounded, reclaim stale stages on a timer, and
# warn before the entry count becomes dangerous.
CLOUDFS_STAGING_TTL_ENV = "CLOUDFS_STAGING_TTL_HOURS"
CLOUDFS_STAGING_MAX_ENTRIES_ENV = "CLOUDFS_STAGING_MAX_ENTRIES"
CLOUDFS_STAGING_RECLAIM_ENV = "CLOUDFS_STAGING_RECLAIM"
CLOUDFS_MOUNT_BASE = "/CloudNAS"
_CLOUDFS_STAGING_TTL_HOURS_DEFAULT = 24.0
_CLOUDFS_STAGING_MAX_ENTRIES_DEFAULT = 2000
_CLOUDFS_STAGING_ENTRY_PREFIXES = ("series-", "file-", "backup-")
# A stage younger than this is never touched: it is still being written, and
# the directory mtime moves forward while files land inside it.
_CLOUDFS_STAGING_MIN_AGE_SECONDS = 3600.0
_CLOUDFS_STAGING_RECLAIM_INTERVAL_SECONDS = 3600.0
_CLOUDFS_STAGING_RECLAIM_FIRST_DELAY_SECONDS = 300.0
_CLOUDFS_STAGING_RECLAIM_MAX_DELETES_PER_RUN = 200
_CLOUDFS_STAGING_WARN_INTERVAL_SECONDS = 24 * 3600.0
_cloudfs_staging_warn_state = {}
_cloudfs_staging_reclaim_thread = None
_cloudfs_staging_reclaim_lock = threading.Lock()


def _cloudfs_staging_shard(name):
    """Return the digest shard a staged entry belongs to.

    Two hex characters give 256 buckets, so 13788 leftovers spread over about
    54 entries per directory instead of one directory CloudDrive cannot list.
    """
    text = str(name or "")
    for prefix in _CLOUDFS_STAGING_ENTRY_PREFIXES:
        if text.startswith(prefix):
            tail = text[len(prefix):]
            if len(tail) >= 2:
                return tail[:2].lower()
            break
    return "00"


def _cloudfs_staging_entry_paths(staging_root, name, shard=None):
    """Candidate locations for one staged entry, current layout first.

    Sharding keeps any single directory small enough for CloudDrive to
    enumerate quickly and stops one sick shard from taking the whole queue
    with it.  The flat layout written by older versions is still probed, so an
    upgrade reuses the uploads it already published instead of queueing them
    again.
    """
    root = os.path.normpath(str(staging_root or ""))
    if not root:
        return []
    bucket = _cloudfs_staging_shard(name) if shard is None else str(shard or "")
    paths = []
    if bucket:
        paths.append(os.path.join(root, bucket, name))
    paths.append(os.path.join(root, name))
    return paths


def _resolve_cloudfs_staging_entry(staging_root, name, shard=None):
    """Existing staged entry when there is one, otherwise the sharded path."""
    candidates = _cloudfs_staging_entry_paths(staging_root, name, shard)
    for candidate in candidates:
        try:
            if os.path.isdir(candidate):
                return candidate
        except OSError:
            continue
    return candidates[0] if candidates else ""


def _remove_empty_staging_dirs(staging_root, stage_path=None):
    """Drop the shard and root left behind once a stage has been published.

    Without this the shard level keeps one empty directory per digest and the
    root survives forever because it is never empty.
    """
    candidates = []
    if stage_path:
        candidates.append(os.path.dirname(os.path.normpath(str(stage_path))))
    candidates.append(os.path.normpath(str(staging_root or "")))
    seen = set()
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        try:
            if os.path.isdir(candidate) and not os.listdir(candidate):
                os.rmdir(candidate)
        except OSError:
            continue


def _cloudfs_staging_ttl_seconds():
    try:
        hours = float(str(os.environ.get(CLOUDFS_STAGING_TTL_ENV) or "").strip())
    except (TypeError, ValueError):
        hours = _CLOUDFS_STAGING_TTL_HOURS_DEFAULT
    if hours <= 0:
        hours = _CLOUDFS_STAGING_TTL_HOURS_DEFAULT
    return hours * 3600.0


def _cloudfs_staging_max_entries():
    try:
        value = int(str(os.environ.get(CLOUDFS_STAGING_MAX_ENTRIES_ENV) or "").strip())
    except (TypeError, ValueError):
        value = _CLOUDFS_STAGING_MAX_ENTRIES_DEFAULT
    return value if value > 0 else _CLOUDFS_STAGING_MAX_ENTRIES_DEFAULT


def _cloudfs_staging_reclaim_enabled():
    raw = str(os.environ.get(CLOUDFS_STAGING_RECLAIM_ENV) or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _cloudfs_staging_roots(dirname=None):
    """Every account's staging root below the CloudNAS mount point."""
    name = dirname or _cloudfs_staging_dirname()
    roots = []
    try:
        entries = sorted(os.listdir(CLOUDFS_MOUNT_BASE))
    except OSError:
        return roots
    for entry in entries:
        candidate = os.path.join(CLOUDFS_MOUNT_BASE, entry, name)
        try:
            if os.path.isdir(candidate):
                roots.append(candidate)
        except OSError:
            continue
    return roots


def _cloudfs_staging_reclaim_once(now=None):
    """Delete staged copies that outlived their usefulness.

    Only the happy path used to clean up, which is exactly how tens of
    thousands of leftovers accumulated.  A stage is kept for the whole TTL so
    a retry still resumes the same cloud objects; past that the source file is
    untouched and the entry only costs mount health.
    """
    now = time.time() if now is None else float(now)
    ttl = _cloudfs_staging_ttl_seconds()
    budget = _CLOUDFS_STAGING_RECLAIM_MAX_DELETES_PER_RUN
    stats = {"scanned": 0, "deleted": 0, "bytes": 0, "truncated": False}
    for root in _cloudfs_staging_roots():
        pending = [(root, 0)]
        while pending:
            directory, depth = pending.pop()
            try:
                with os.scandir(directory) as iterator:
                    children = list(iterator)
            except OSError:
                continue
            for child in children:
                name = child.name
                if name.startswith("."):
                    continue
                if not name.startswith(_CLOUDFS_STAGING_ENTRY_PREFIXES):
                    # Exactly one shard level; anything deeper is not ours.
                    if depth == 0:
                        try:
                            if child.is_dir(follow_symlinks=False):
                                pending.append((child.path, depth + 1))
                        except OSError:
                            continue
                    continue
                stats["scanned"] += 1
                try:
                    info = child.stat(follow_symlinks=False)
                except OSError:
                    continue
                age = now - float(info.st_mtime)
                if age < _CLOUDFS_STAGING_MIN_AGE_SECONDS:
                    continue
                try:
                    is_dir = child.is_dir(follow_symlinks=False)
                    empty = is_dir and not os.listdir(child.path)
                except OSError:
                    continue
                # Empty shells go as soon as they are provably abandoned; a
                # stage that still holds a copy is kept until the TTL expires
                # so a retry can resume it without another upload.
                if not empty and age < ttl:
                    continue
                if budget <= 0:
                    stats["truncated"] = True
                    continue
                try:
                    if is_dir:
                        shutil.rmtree(child.path)
                    else:
                        os.remove(child.path)
                except OSError:
                    continue
                budget -= 1
                stats["deleted"] += 1
                if not is_dir:
                    try:
                        stats["bytes"] += int(info.st_size)
                    except (TypeError, ValueError, AttributeError):
                        pass
        _prune_empty_staging_shards(root)
    _cloudfs_staging_warn_if_crowded(stats["scanned"])
    return stats


def _prune_empty_staging_shards(root):
    """Remove shard directories that no longer hold any staged entry."""
    try:
        with os.scandir(root) as iterator:
            children = list(iterator)
    except OSError:
        return
    for child in children:
        name = child.name
        if name.startswith(".") or name.startswith(_CLOUDFS_STAGING_ENTRY_PREFIXES):
            continue
        try:
            if child.is_dir(follow_symlinks=False) and not os.listdir(child.path):
                os.rmdir(child.path)
        except OSError:
            continue


def _cloudfs_staging_warn_if_crowded(count):
    """Warn long before the entry count makes the mount unusable."""
    limit = _cloudfs_staging_max_entries()
    if count <= limit:
        return
    now = time.monotonic()
    with _cloudfs_staging_reclaim_lock:
        last = _cloudfs_staging_warn_state.get("crowded")
        # ``monotonic`` starts near zero on a fresh boot, so treating "never
        # warned" as 0.0 used to swallow the first warning for a whole day.
        if last is not None and now - float(last) < _CLOUDFS_STAGING_WARN_INTERVAL_SECONDS:
            return
        _cloudfs_staging_warn_state["crowded"] = now
    log_message(
        f"⚠️ 上传暂存区条目过多（{count} 条，阈值 {limit}）："
        f"请排查长期失败的同步任务，或用 scripts/clean_cloudfs_staging.py 清理",
        level="WARN",
    )


# Bound at import time: the monitor's own tests replace ``time.sleep`` with a
# call counter that eventually raises, and a background reclaimer must neither
# consume those iterations nor inherit that exception.
_reclaim_sleep = time.sleep


def _cloudfs_staging_reclaim_loop():
    delay = _CLOUDFS_STAGING_RECLAIM_FIRST_DELAY_SECONDS
    while True:
        try:
            _reclaim_sleep(max(30.0, delay))
        except Exception:
            return
        delay = _CLOUDFS_STAGING_RECLAIM_INTERVAL_SECONDS
        if not _cloudfs_staging_reclaim_enabled():
            continue
        try:
            stats = _cloudfs_staging_reclaim_once()
        except Exception as exc:
            debug_log(f"暂存区回收失败，下轮重试: {exc}")
            continue
        if stats.get("deleted"):
            log_message(
                "🧹 暂存区回收完成: 删除 {} 项（扫描 {} 项）{}".format(
                    stats["deleted"],
                    stats["scanned"],
                    "；本轮达到删除上限，其余留待下轮" if stats.get("truncated") else "",
                )
            )


def _start_cloudfs_staging_reclaim_thread():
    """Reclaim staging in the background so the sync queue never blocks on it."""
    global _cloudfs_staging_reclaim_thread
    if not _cloudfs_staging_reclaim_enabled():
        return None
    with _cloudfs_staging_reclaim_lock:
        thread = _cloudfs_staging_reclaim_thread
        if thread is not None and thread.is_alive():
            return thread
        thread = threading.Thread(
            target=_cloudfs_staging_reclaim_loop,
            name="cloudfs-staging-reclaim",
            daemon=True,
        )
        _cloudfs_staging_reclaim_thread = thread
    thread.start()
    return thread


_CLOUDFS_115_MOUNT_ROOTS = set()


def _normalize_cloudfs_mount_root(path):
    text = os.path.normpath(os.path.abspath(str(path or ""))).rstrip(os.sep)
    return text or os.sep


def _set_cloudfs_115_mount_roots(roots):
    """Record which CloudFS mounts are backed by the 115 account.

    Only these mounts may be verified through the 115 API.  Every other
    CloudDrive account (123云盘 / 大猫玩 / PikPak ...) has no client here, so
    asking 115 about their staging paths can never succeed and used to block a
    file forever ("115 尚未返回暂存目录 CID").
    """
    normalized = set()
    for value in roots or ():
        text = str(value or "").strip()
        if not text or not _cloudfs_mount_key(text):
            continue
        normalized.add(_normalize_cloudfs_mount_root(text))
    _CLOUDFS_115_MOUNT_ROOTS.clear()
    _CLOUDFS_115_MOUNT_ROOTS.update(normalized)
    return set(normalized)


def _cloudfs_115_mount_roots_from_config(config):
    """Collect configured 115-backed mounts (config first, then env)."""
    roots = []
    raw = (config or {}).get("cloudfs_115_mount_roots")
    if isinstance(raw, (list, tuple, set)):
        roots.extend(str(item) for item in raw if str(item or "").strip())
    elif isinstance(raw, str) and raw.strip():
        roots.append(raw)
    for key in ("CLOUDFS_REQUIRED_MOUNT", "CLOUDFS_REQUIRED_MOUNTS"):
        value = str(os.environ.get(key) or "").strip()
        if value:
            roots.append(value)
    expanded = []
    for item in roots:
        expanded.extend(part.strip() for part in str(item).replace(",", "\n").splitlines())
    return [item for item in expanded if item]


def _cloudfs_mount_is_115(mount_root):
    """True when staged files on this mount can be verified through 115.

    An unconfigured deployment keeps the historical behaviour (assume 115) so
    existing installs do not silently lose their persistence gate.
    """
    if not _CLOUDFS_115_MOUNT_ROOTS:
        return True
    candidate = _normalize_cloudfs_mount_root(mount_root)
    for root in _CLOUDFS_115_MOUNT_ROOTS:
        if candidate == root or candidate.startswith(root + os.sep):
            return True
    return False


# --- 光鸭云盘 GCID 秒传（文件同步目标为光鸭挂载时优先走 API 秒传） ---
_GUANGYA_FLASH_CLIENT = None
_GUANGYA_FLASH_CLIENT_KEY = None
_GUANGYA_FLASH_AUTH_DISABLED = False
_GUANGYA_FLASH_LOCK = threading.Lock()
_GUANGYA_FLASH_FOLDER_CACHE = {}


def _guangya_flash_mount_roots_from_config(config):
    """Configured local mount roots that are backed by 光鸭云盘."""
    raw = (config or {}).get("cloudfs_guangya_mount_roots")
    items = []
    if isinstance(raw, (list, tuple, set)):
        items.extend(str(item) for item in raw)
    elif isinstance(raw, str):
        items.append(raw)
    roots = []
    for item in items:
        for part in str(item).replace(",", "\n").splitlines():
            part = part.strip()
            if part:
                roots.append(_normalize_cloudfs_mount_root(part))
    return roots


def _guangya_flash_mount_root_for(path, roots):
    """Longest matching configured 光鸭 mount root for a local path, or ''."""
    candidate = _normalize_cloudfs_mount_root(path)
    best = ""
    for root in roots or ():
        if candidate == root or candidate.startswith(root.rstrip(os.sep) + os.sep):
            if len(root) > len(best):
                best = root
    return best


def _guangya_flash_client_from_config(config):
    """Build/cache the 光鸭 client from config tokens.

    Returns (client, err). A rebuilt client (token changed) re-enables the
    feature after an earlier auth failure.
    """
    global _GUANGYA_FLASH_CLIENT, _GUANGYA_FLASH_CLIENT_KEY, _GUANGYA_FLASH_AUTH_DISABLED
    if ClientGuangya is None:
        return None, "光鸭组件未安装（api_guangya 不可用）"
    token = str((config or {}).get("guangya_access_token") or (config or {}).get("guangya_token") or "").strip()
    refresh = str((config or {}).get("guangya_refresh_token") or "").strip()
    if not token and not refresh:
        return None, "未配置光鸭 Access Token"
    key = (token, refresh)
    with _GUANGYA_FLASH_LOCK:
        if _GUANGYA_FLASH_CLIENT is not None and _GUANGYA_FLASH_CLIENT_KEY == key:
            return _GUANGYA_FLASH_CLIENT, ""
        try:
            _GUANGYA_FLASH_CLIENT = ClientGuangya(access_token=token, refresh_token=refresh)
            _GUANGYA_FLASH_CLIENT_KEY = key
            _GUANGYA_FLASH_AUTH_DISABLED = False
            _GUANGYA_FLASH_FOLDER_CACHE.clear()
        except Exception as exc:
            return None, f"初始化光鸭客户端失败: {exc}"
        return _GUANGYA_FLASH_CLIENT, ""


def _guangya_flash_ensure_folder(client, mount_root, rel_dir):
    """Resolve the cloud folder id for a mount-relative directory (cached)."""
    key = (mount_root, rel_dir)
    with _GUANGYA_FLASH_LOCK:
        cached = _GUANGYA_FLASH_FOLDER_CACHE.get(key)
    if cached is not None:
        return cached, ""
    if not rel_dir or rel_dir == ".":
        parent_id, err = "", ""
    else:
        cloud_path = rel_dir.replace(os.sep, "/")
        parent_id, err = client.ensure_folder_path(cloud_path)
    if err:
        return "", err
    with _GUANGYA_FLASH_LOCK:
        _GUANGYA_FLASH_FOLDER_CACHE[key] = parent_id
    return parent_id, ""


def _try_guangya_flash_sync(filepath, target_path, action_type, delete_source_after_transfer=False):
    """Flash-upload a local file into 光鸭 when the destination is a 光鸭 mount.

    Returns True only when the file was fully handled (uploaded to the cloud
    and the source handled per action semantics); False means the caller
    should fall back to the normal local copy/move.
    """
    global _GUANGYA_FLASH_AUTH_DISABLED
    try:
        if ClientGuangya is None or not os.path.isfile(filepath):
            return False
        config = load_config()
        if not config.get("guangya_flash_sync_enabled"):
            return False
        if _GUANGYA_FLASH_AUTH_DISABLED:
            return False
        roots = _guangya_flash_mount_roots_from_config(config)
        if not roots:
            return False
        destination_dir = os.path.dirname(target_path)
        mount_root = _guangya_flash_mount_root_for(destination_dir, roots)
        if not mount_root:
            return False
        client, err = _guangya_flash_client_from_config(config)
        if not client:
            debug_log(f"光鸭秒传不可用: {err}")
            return False
        rel_dir = os.path.relpath(destination_dir, mount_root)
        parent_id, err = _guangya_flash_ensure_folder(client, mount_root, rel_dir)
        if err:
            log_message(f"⚠️ 光鸭秒传定位目标目录失败（{err}），回退本地同步: {os.path.basename(target_path)}", level="ERROR")
            return False
        file_name = os.path.basename(target_path)
        file_size = os.path.getsize(filepath)
        if file_size <= 0:
            return False
        debug_log(f"🔍 计算光鸭 GCID: {file_name}")
        gcid = calculate_gcid(filepath)
        if not gcid:
            return False
        result = client.flash_import_file(
            parent_id=parent_id,
            file_name=file_name,
            size=file_size,
            gcid=gcid,
        )
        if result.get("success"):
            should_delete = (
                action_type == "move"
                or action_type == "copy_and_delete"
                or (action_type == "copy" and delete_source_after_transfer)
            )
            if should_delete:
                try:
                    os.remove(filepath)
                except OSError as exc:
                    log_message(
                        f"⚠️ 光鸭秒传完成但删除源文件失败: {file_name}: {exc}",
                        level="ERROR",
                    )
                    return True
            log_message(f"⚡ 光鸭秒传成功，已直接写入云端目标目录: {file_name} ({action_type})")
            return True
        if result.get("not_found"):
            debug_log(f"光鸭未命中 GCID，回退本地同步: {file_name}")
            return False
        log_message(
            f"⚠️ 光鸭秒传失败（{result.get('message') or '未知原因'}），回退本地同步: {file_name}",
            level="ERROR",
        )
        return False
    except GuangyaAuthError as exc:
        _GUANGYA_FLASH_AUTH_DISABLED = True
        log_message(f"⚠️ 光鸭秒传凭证失效，本会话内停用光鸭秒传: {exc}", level="ERROR")
        return False
    except Exception as exc:
        log_message(f"⚠️ 光鸭秒传异常，回退本地同步: {exc}", level="ERROR")
        return False


def _confirm_cloudfs_mount_staging_persistence(staging_path, expected_files):
    """Fallback verification for CloudFS mounts without an API client.

    A mount that is not backed by 115 cannot be queried through the 115 API, so
    confirm what the mount itself reports instead of blocking the item forever.
    """
    missing = []
    for relative, expected in (expected_files or {}).items():
        expected_size = expected.get("size") if isinstance(expected, dict) else expected
        parts = str(relative).replace("\\", "/").split("/")
        target = os.path.join(str(staging_path), *parts)
        try:
            if not os.path.isfile(target):
                missing.append(str(relative))
                continue
            if expected_size:
                if os.path.getsize(target) != int(expected_size):
                    missing.append(str(relative))
        except OSError:
            missing.append(str(relative))
    if missing:
        return False, f"{len(missing)} 个暂存文件在当前挂载上尚不可见"
    return True, "非 115 后端挂载，已按挂载视图确认暂存文件"


def _confirm_cloudfs_staging_persistence(client_115, mount_root, staging_path, expected_files):
    """Confirm staged files through 115 metadata before deleting local source."""
    if not mount_root:
        # Local destinations have no remote backend to query.
        return True, "local destination"
    if not _cloudfs_mount_is_115(mount_root):
        # 123云盘 / 大猫玩 / PikPak 等挂载没有对应客户端，115 API 永远查不到
        # 这些路径，必须改用挂载级校验。
        return _confirm_cloudfs_mount_staging_persistence(staging_path, expected_files)
    if client_115 is None:
        # 115 挂载但本实例没有 115 Cookie：API 确认不可用，退化为挂载视图校验，
        # 否则这类部署的同步会永远停在“等待云端上传完成”。
        return _confirm_cloudfs_mount_staging_persistence(staging_path, expected_files)
    # fs_files 被 115 风控（405）冷却期内，改走挂载视图校验，不再刷读目录接口。
    cooling = getattr(client_115, "fs_files_cooling_down", None)
    if callable(cooling) and cooling():
        return _confirm_cloudfs_mount_staging_persistence(staging_path, expected_files)
    remote_path = _remote_persistence_path(mount_root, staging_path)
    if not remote_path:
        return False, "无法把 CloudFS 暂存路径转换为 115 目录路径"

    # Tests/integrations may provide a stronger backend-specific checker.  It
    # receives the exact relative paths and sizes expected under staging.
    custom_checker = getattr(client_115, "confirm_remote_persistence", None)
    if callable(custom_checker):
        try:
            result = custom_checker(remote_path, dict(expected_files))
            if isinstance(result, tuple):
                return bool(result[0]), str(result[1] or "")
            return bool(result), "自定义后端确认"
        except Exception as exc:
            return False, f"后端确认异常: {exc}"

    raw_client = getattr(client_115, "p115_client", None)
    getid = getattr(raw_client, "fs_dir_getid", None)
    if not callable(getid):
        return False, "115 客户端不支持 fs_dir_getid，无法确认后端持久化"
    metadata_call = getattr(client_115, "_call_p115_metadata", None)
    def resolve_path(path):
        if callable(metadata_call):
            return metadata_call(getid, {"path": path})
        return getid({"path": path})

    try:
        response = resolve_path(remote_path)
        cid = _extract_remote_directory_id(response)
        if not cid:
            # Some deployments accept a path without a leading slash.
            response = resolve_path(remote_path.lstrip("/"))
            cid = _extract_remote_directory_id(response)
        if not cid:
            return False, f"115 尚未返回暂存目录 CID: {remote_path}"

        pending = {}
        for path, expected in (expected_files or {}).items():
            if isinstance(expected, dict):
                try:
                    expected_size = int(expected.get("size") or 0)
                except (TypeError, ValueError):
                    expected_size = 0
                expected_sha1 = str(expected.get("sha1") or "").strip().upper()
            else:
                try:
                    expected_size = int(expected or 0)
                except (TypeError, ValueError):
                    expected_size = 0
                expected_sha1 = ""
            pending[str(path).replace(os.sep, "/")] = {
                "size": expected_size,
                "sha1": expected_sha1,
            }
        stack = [(cid, "")]
        visited = set()
        while stack and pending:
            current_cid, prefix = stack.pop()
            if current_cid in visited:
                continue
            visited.add(current_cid)
            offset = 0
            while True:
                listed = client_115.list_folder_items(current_cid, offset=offset, limit=1150)
                if not listed.get("success"):
                    return False, listed.get("message") or "115 暂存目录列表失败"
                items = listed.get("items") or []
                for item in items:
                    name = str(item.get("name") or "")
                    relative = f"{prefix}/{name}".strip("/")
                    if item.get("is_dir"):
                        stack.append((str(item.get("id") or ""), relative))
                        continue
                    if relative not in pending:
                        continue
                    expected = pending[relative]
                    expected_size = int(expected.get("size") or 0)
                    expected_sha1 = str(expected.get("sha1") or "").upper()
                    try:
                        actual_size = int(item.get("size") or 0)
                    except (TypeError, ValueError):
                        actual_size = 0
                    actual_sha1 = str(item.get("sha1") or "").strip().upper()
                    size_matches = expected_size <= 0 or actual_size == expected_size
                    sha1_matches = not expected_sha1 or actual_sha1 == expected_sha1
                    if size_matches and sha1_matches:
                        pending.pop(relative, None)
                if len(items) < 1150:
                    break
                offset += len(items)
        if pending:
            return False, f"115 暂存目录仍缺少 {len(pending)} 个文件"
        return True, f"115 已确认暂存目录持久化: {remote_path}"
    except Exception as exc:
        return False, f"115 持久化确认异常: {exc}"


def _wait_for_cloudfs_staging_persistence(
    client_115,
    mount_root,
    staging_path,
    expected_files,
    *,
    timeout_seconds=_CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS,
    poll_seconds=_CLOUDFS_PERSISTENCE_CONFIRM_POLL_SECONDS,
):
    """Poll 115 until every staged file, size, and SHA1 is visible."""
    try:
        timeout = min(
            _CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS,
            max(0.0, float(timeout_seconds)),
        )
    except (TypeError, ValueError):
        timeout = float(_CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS)
    try:
        poll = min(60.0, max(0.0, float(poll_seconds)))
    except (TypeError, ValueError):
        poll = float(_CLOUDFS_PERSISTENCE_CONFIRM_POLL_SECONDS)

    deadline = time.monotonic() + timeout
    attempt = 0
    last_detail = "后端确认尚未执行"
    while True:
        attempt += 1
        confirmed, last_detail = _confirm_cloudfs_staging_persistence(
            client_115,
            mount_root,
            staging_path,
            expected_files,
        )
        if confirmed:
            return True, f"{last_detail}（第 {attempt} 次确认）"
        # These cannot recover merely by waiting for an asynchronous upload.
        # client_115 is None now falls back to mount-view confirmation, which
        # can legitimately flip to visible after a poll, so keep waiting.
        if "不支持 fs_dir_getid" in last_detail:
            return False, last_detail
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, f"等待 115 后端持久化超时（{attempt} 次）: {last_detail}"
        if attempt == 1 or attempt % 6 == 0:
            log_message(
                f"⏳ 等待 CloudDrive 后端完成整剧暂存（第 {attempt} 次）: {last_detail}"
            )
        time.sleep(min(poll, remaining))


def _merge_replaced_directory_into_final(backup_path, final_path, display_name=""):
    """Move files unique to a replaced destination directory into the new one.

    An incremental Huangguo batch republishes a series directory that only
    contains the latest episodes.  Without this merge the overwrite policy
    would delete every episode published by earlier batches (they end up in
    the 115 recycle bin via the CloudFS mount).  Files already present in the
    new build (poster/NFO refreshed by the latest batch) stay in the backup
    and are discarded with it.
    """
    if not os.path.isdir(backup_path) or not os.path.isdir(final_path):
        return
    merged = 0
    for root, dirs, files in os.walk(backup_path, topdown=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.startswith("."):
                continue
            source_path = os.path.join(root, name)
            relative = os.path.relpath(source_path, backup_path)
            target_path = os.path.join(final_path, relative)
            if os.path.exists(target_path):
                continue
            _ensure_parent_dir(target_path)
            os.rename(source_path, target_path)
            merged += 1
    if merged:
        log_message(
            f"🔀 已将上一批旧目录中的 {merged} 个文件合并回新剧目录: {display_name or os.path.basename(final_path)}"
        )


def _atomic_publish_directory(
    source_dir,
    filename,
    destination_dir,
    handle_duplicate,
    *,
    extension_whitelist=None,
    extension_filter_mode="whitelist",
    sync_min_file_size_bytes=0,
    remove_source=False,
    client_115=None,
    persistence_confirmed=False,
    persistence_timeout_seconds=_CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS,
    persistence_poll_seconds=_CLOUDFS_PERSISTENCE_CONFIRM_POLL_SECONDS,
):
    """Copy a complete series into hidden staging, then publish it by rename.

    The staging root is outside the organizer's watched destination whenever
    the target is CloudNAS.  No final-name directory exists until every
    eligible file has been copied and verified, so a poster/NFO cannot trigger
    the downstream organizer while episode files are still queued.
    """
    mount_root = _ensure_cloudfs_destination_ready(destination_dir)
    final_path = resolve_destination_path(destination_dir, filename, handle_duplicate)
    if os.path.exists(final_path) and handle_duplicate == "skip":
        log_message(f"⏭️  目标目录已存在，按重复策略跳过整部剧: {filename} -> {final_path}")
        return {
            "target_path": final_path,
            "copied_items": [],
            "skipped": True,
            "source_removed": False,
        }

    staging_base = mount_root or destination_dir
    staging_root = os.path.join(staging_base, _cloudfs_staging_dirname())
    _ensure_parent_dir(os.path.join(staging_root, ".keep"))
    os.makedirs(staging_root, exist_ok=True)
    stage_digest = _atomic_staging_digest(source_dir, destination_dir, filename)
    stage_path = _resolve_cloudfs_staging_entry(
        staging_root,
        f"series-{stage_digest}",
        stage_digest[:2],
    )
    # Migrate stages created by older versions, which used a random UUID. If
    # one has exactly the current source manifest, reuse it instead of adding
    # yet another upload batch after an upgrade or restart.
    if not os.path.isdir(stage_path):
        source_manifest = _atomic_media_manifest(
            source_dir,
            extension_whitelist,
            extension_filter_mode,
        )
        if source_manifest:
            try:
                candidates = sorted(
                    path
                    for path in glob.glob(os.path.join(staging_root, "series-*"))
                    if os.path.isdir(path)
                )
            except OSError:
                candidates = []
            for candidate in candidates:
                if _atomic_stage_manifest(candidate) == source_manifest:
                    stage_path = candidate
                    log_message(
                        f"♻️ 复用旧版黄果暂存目录，避免重复上传: {os.path.basename(candidate)}"
                    )
                    break
    copied_items = []
    expected_files = {}
    backup_path = ""
    stage_ready = False
    try:
        # Reuse a stage left by a previous process or a timed-out persistence
        # check.  Recreating it with a new UUID would enqueue the same files a
        # second time in CloudFS.
        os.makedirs(stage_path, exist_ok=True)
        normalized = _normalize_extension_whitelist(extension_whitelist)
        has_video = False
        expected_relative_paths = set()
        for root, dirs, files in os.walk(source_dir):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in list(files):
                if _is_incomplete_download_name(name) and _remove_orphan_fragment_file(root, name):
                    files.remove(name)
            if any(
                name in {".huangguo-downloading.part", ".huangguo-video-missing"}
                or _is_incomplete_download_name(name)
                for name in files
            ):
                raise RuntimeError("剧目录仍有下载锁/临时文件，已取消整目录发布")
            for name in sorted(files):
                if name.startswith(".") or _is_incomplete_download_name(name):
                    continue
                if not _recursive_filter_allows(name, normalized, extension_filter_mode):
                    continue
                source_path = os.path.join(root, name)
                if not os.path.isfile(source_path):
                    continue
                if not _file_meets_sync_size(
                    source_path,
                    {"sync_min_file_size_bytes": sync_min_file_size_bytes},
                ):
                    continue
                rel_path = _normalize_destination_relative_path(os.path.relpath(source_path, source_dir))
                target_path = os.path.join(stage_path, rel_path)
                expected_relative_paths.add(rel_path)
                verified = False
                detail = ""
                verified_metadata = {}
                if os.path.isfile(target_path):
                    cached_metadata = _atomic_stage_cached_metadata(
                        stage_path,
                        rel_path,
                        source_path,
                        target_path,
                    )
                    if cached_metadata:
                        # Reading a staged CloudFS file back for a full SHA1 on
                        # every retry is what wedged workers inside the mount.
                        verified = True
                        detail = "复用本次运行已验证的暂存清单"
                        verified_metadata = cached_metadata
                    else:
                        verified, detail, verified_metadata = _verify_file_integrity_with_metadata_once(
                            source_path,
                            target_path,
                        )
                if not verified:
                    _copy_file_for_sync(source_path, target_path, overwrite=True)
                    _flush_file_to_mount(target_path)
                    verified, detail, verified_metadata = verify_file_integrity_with_metadata(
                        source_path,
                        target_path,
                        attempts=_POST_COPY_VERIFY_ATTEMPTS,
                        retry_delay=_POST_COPY_VERIFY_RETRY_DELAY_SECONDS,
                    )
                if not verified:
                    raise RuntimeError(f"整剧暂存校验失败: {rel_path}: {detail}")
                _atomic_stage_remember_metadata(
                    stage_path,
                    rel_path,
                    source_path,
                    target_path,
                    verified_metadata,
                )
                copied_items.append(source_path)
                expected_files[rel_path.replace(os.sep, "/")] = verified_metadata
                if os.path.splitext(name)[1].lower() in _ATOMIC_PUBLISH_VIDEO_EXTENSIONS:
                    has_video = True
        # A source directory can change while a previous attempt is waiting
        # for CloudFS. Remove stage entries no longer present in the source so
        # a retry cannot publish deleted episodes or sidecars.
        for root, dirs, files in os.walk(stage_path, topdown=False):
            for name in files:
                staged = os.path.join(root, name)
                relative = os.path.relpath(staged, stage_path)
                if relative not in expected_relative_paths:
                    try:
                        os.remove(staged)
                    except OSError:
                        pass
            for name in dirs:
                directory = os.path.join(root, name)
                try:
                    if not os.listdir(directory):
                        os.rmdir(directory)
                except OSError:
                    pass
        if not copied_items or not has_video:
            raise RuntimeError("剧目录没有可发布的视频文件，已保留源目录")
        # From this point onward the stage is a complete, verified publication
        # candidate. Keep it when persistence or rename fails so a retry can
        # resume the same CloudFS objects.
        stage_ready = True

        if not persistence_confirmed:
            persisted, persistence_detail = _wait_for_cloudfs_staging_persistence(
                client_115,
                mount_root,
                stage_path,
                expected_files,
                timeout_seconds=persistence_timeout_seconds,
                poll_seconds=persistence_poll_seconds,
            )
            if not persisted:
                raise RuntimeError(f"整剧暂存未获 115 后端确认，已保留源目录: {persistence_detail}")

        final_parent = os.path.dirname(final_path)
        _ensure_cloudfs_destination_ready(final_parent)
        os.makedirs(final_parent, exist_ok=True)
        if os.path.exists(final_path):
            if handle_duplicate != "overwrite":
                # ``resolve_destination_path`` normally handles rename; this
                # protects against a concurrent organizer creating the name.
                raise RuntimeError(f"目标目录已存在: {final_path}")
            backup_path = os.path.join(
                staging_root,
                f"backup-{uuid.uuid4().hex}",
            )
            os.rename(final_path, backup_path)
        try:
            os.rename(stage_path, final_path)
        except OSError as exc:
            # CloudFS can return a stale negative exists() result and then
            # reject the publish with EEXIST. The destination is authoritative
            # in this case; replace that directory and publish the already
            # verified stage instead of copying/uploading the source again.
            if exc.errno != errno.EEXIST or handle_duplicate != "overwrite":
                raise
            # CloudFS may keep reporting EEXIST after a local delete because
            # the remote directory already exists. Treat that as an idempotent
            # completion: discard this verified staging copy and remove the
            # local source, avoiding another upload attempt on every scan.
            try:
                if os.path.isdir(stage_path):
                    shutil.rmtree(stage_path)
            except OSError:
                pass
            if backup_path and not os.path.exists(final_path) and os.path.exists(backup_path):
                try:
                    os.rename(backup_path, final_path)
                except OSError:
                    pass
            if remove_source:
                for source_path in copied_items:
                    if os.path.exists(source_path):
                        os.remove(source_path)
                _remove_empty_directory_tree(source_dir)
            source_removed = not os.path.exists(source_dir)
            log_message(f"⏭️  目标目录已存在，按幂等策略收敛: {filename} -> {final_path}")
            return {
                "target_path": final_path,
                "copied_items": copied_items,
                "skipped": True,
                "source_removed": source_removed,
            }
        if backup_path:
            # Overwrite publish must not destroy episodes from earlier
            # batches: the local source only carries the newly downloaded
            # files, so the replaced destination is the sole copy of every
            # previously published episode.  Merge anything the new build
            # lacks back into the final directory (same-mount rename, no
            # re-upload) and only discard true duplicates afterwards.
            try:
                _merge_replaced_directory_into_final(backup_path, final_path, filename)
            except OSError as exc:
                log_message(
                    f"⚠️ 合并旧剧目录失败，已保留备份目录待人工处理: {backup_path}: {exc}",
                    level="ERROR",
                )
                backup_path = ""
            if backup_path:
                if os.path.isdir(backup_path):
                    shutil.rmtree(backup_path)
                elif os.path.exists(backup_path):
                    os.remove(backup_path)
        source_removed = False
        if remove_source:
            # Remove only files that were copied and verified.  Filtered
            # sidecars or a newly-created downloader marker stay in the source
            # directory instead of being lost as a side effect of publishing.
            for source_path in copied_items:
                if os.path.exists(source_path):
                    os.remove(source_path)
            _remove_empty_directory_tree(source_dir)
            source_removed = not os.path.exists(source_dir)
        log_message(f"✅ 已按整剧事务发布: {filename} -> {final_path}")
        return {
            "target_path": final_path,
            "copied_items": copied_items,
            "skipped": False,
            "source_removed": source_removed,
        }
    except Exception:
        # A failed copy/verification never removes the source. Restore an
        # overwritten destination if the final rename did not complete.
        if backup_path and not os.path.exists(final_path) and os.path.exists(backup_path):
            try:
                os.rename(backup_path, final_path)
            except OSError:
                pass
        try:
            if os.path.isdir(stage_path) and not stage_ready:
                shutil.rmtree(stage_path)
        except OSError:
            pass
        raise
    finally:
        try:
            _remove_empty_staging_dirs(staging_root, stage_path)
        except OSError:
            pass


def _move_file_for_sync(source_path, target_path, overwrite=False, display_name=""):
    _ensure_parent_dir(target_path)
    same_cloudfs_mount = bool(
        _cloudfs_mount_key(source_path)
        and _cloudfs_mount_key(source_path) == _cloudfs_mount_key(target_path)
    )
    try:
        if overwrite:
            if os.path.exists(target_path):
                try:
                    os.remove(target_path)
                except OSError as remove_exc:
                    if remove_exc.errno != errno.ENOENT:
                        raise
            os.rename(source_path, target_path)
        else:
            os.rename(source_path, target_path)
        log_message(f"⚡ 已通过文件系统快速移动: {display_name or os.path.basename(source_path)} -> {target_path}")
        return
    except OSError as exc:
        if overwrite and exc.errno == errno.EEXIST:
            # CloudFS can report a stale negative exists() result, then reject
            # the rename because the destination is actually present. Honor
            # the overwrite policy by removing that stale target and retrying.
            try:
                os.remove(target_path)
            except OSError as remove_exc:
                if remove_exc.errno == errno.ENOENT:
                    raise OSError(
                        errno.EAGAIN,
                        "CloudFS 目标冲突状态尚未刷新，已保留源文件等待重试",
                        target_path,
                    ) from remove_exc
                if remove_exc.errno != errno.ENOENT:
                    raise
            try:
                os.rename(source_path, target_path)
                log_message(
                    f"⚡ 已清理冲突目标并完成移动: {display_name or os.path.basename(source_path)} -> {target_path}"
                )
                return
            except OSError as retry_exc:
                if retry_exc.errno == errno.EEXIST:
                    raise OSError(
                        errno.EAGAIN,
                        "CloudFS 目标持续冲突，已保留源文件等待重试",
                        target_path,
                    ) from retry_exc
                if retry_exc.errno != errno.EXDEV:
                    raise
        if exc.errno != errno.EXDEV:
            raise
        if same_cloudfs_mount:
            raise OSError(
                errno.EXDEV,
                "同一 CloudDrive 挂载内 rename 失败，已禁止回退本地复制以避免整文件下载",
                source_path,
            ) from exc

    log_message(f"⚠️ 跨文件系统移动，回退到复制校验: {display_name or os.path.basename(source_path)}")
    _copy_file_for_sync(source_path, target_path, overwrite=overwrite)
    verified, detail = verify_file_integrity(
        source_path,
        target_path,
        attempts=_POST_COPY_VERIFY_ATTEMPTS,
        retry_delay=_POST_COPY_VERIFY_RETRY_DELAY_SECONDS,
    )
    if not verified:
        raise Exception(f"移动前校验失败，已取消删除源文件: {detail}")
    log_message(f"✅ 移动前校验通过（大小+SHA1）: {display_name or os.path.basename(source_path)} | {detail}")
    os.remove(source_path)
    if os.path.exists(source_path):
        raise Exception(f"源文件删除失败: {source_path}")


def _has_hidden_path_part(rel_path):
    return any(part.startswith(".") for part in re.split(r"[\\/]+", str(rel_path or "")) if part)


_ORPHAN_FRAG_RE = re.compile(r"^(?P<base>.+)\.part-frag\d+(?:\.part)?$", re.IGNORECASE)


def _remove_orphan_fragment_file(root, name):
    """Remove a yt-dlp concurrent-fragment temp file whose final file exists.

    Concurrent HLS downloads write `<target>.part-FragNN[.part]` next to the
    target.  If the download later completed (the final file is present) the
    leftover fragment is orphaned and must not block the directory from
    syncing.  Returns True when `name` is an orphan that was deleted.
    """
    match = _ORPHAN_FRAG_RE.match(str(name or ""))
    if not match:
        return False
    if not os.path.isfile(os.path.join(root, match.group("base"))):
        return False
    try:
        os.remove(os.path.join(root, name))
        log_message(f"清理孤儿分片临时文件: {os.path.join(root, name)}", "INFO")
        return True
    except OSError:
        return False


def _is_incomplete_download_name(filename):
    lower_name = str(filename or "").lower()
    return bool(re.search(r"(?:\.part(?:-|$)|\.tmp$|\.download$|\.crdownload$|\.ytdl$|\.aria2$|\.!qb$)", lower_name))


def _directory_has_incomplete_download(directory_path):
    """Return whether a directory still contains a downloader temp/lock file."""
    try:
        for root, _dirs, files in os.walk(directory_path):
            for name in files:
                if not _is_incomplete_download_name(name):
                    continue
                # Orphaned yt-dlp fragment from an attempt that later
                # completed: delete it instead of blocking the sync.
                if _remove_orphan_fragment_file(root, name):
                    continue
                # Huangguo creates a directory lock before fetching a video.
                # Do not let a lock left by a crashed process block a folder
                # forever; normal yt-dlp temp files remain protected until
                # explicitly removed by the downloader.
                if name == ".huangguo-downloading.part":
                    try:
                        if time.time() - os.path.getmtime(os.path.join(root, name)) > 24 * 3600:
                            os.remove(os.path.join(root, name))
                            continue
                    except OSError:
                        return True
                return True
    except OSError:
        return True
    return False


def _directory_has_complete_media_file(directory_path):
    """Return whether a directory has a finished video beside temp files."""
    media_extensions = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts"}
    try:
        for root, _dirs, files in os.walk(directory_path):
            for name in files:
                if (
                    not name.startswith(".")
                    and not _is_incomplete_download_name(name)
                    and os.path.splitext(name)[1].lower() in media_extensions
                    and os.path.isfile(os.path.join(root, name))
                    and os.path.getsize(os.path.join(root, name)) > 0
                ):
                    return True
    except OSError:
        return False
    return False


def resolve_destination_path(destination_dir, filename, handle_duplicate="rename", group_recordings_by_prefix=False):
    target_dir = destination_dir
    if group_recordings_by_prefix:
        recording_folder = _recording_folder_name_from_filename(filename)
        if recording_folder:
            recording_folder = _shorten_sync_name(recording_folder)
            target_dir = os.path.join(destination_dir, recording_folder)
            os.makedirs(target_dir, exist_ok=True)

    rel_filename = _normalize_destination_relative_path(filename)
    base, ext = os.path.splitext(rel_filename)
    candidate = os.path.join(target_dir, rel_filename)
    if not os.path.exists(candidate):
        return candidate
    if handle_duplicate != "rename":
        return candidate
    index = 1
    while True:
        new_name = _normalize_destination_relative_path(f"{base} ({index}){ext}")
        candidate = os.path.join(target_dir, new_name)
        if not os.path.exists(candidate):
            return candidate
        index += 1


def _extract_target_cid(target):
    raw = str(target or '').strip()
    if not raw:
        return ''
    if raw.startswith('U_'):
        parts = raw.split('_')
        return parts[-1] if parts else ''
    return raw


def _normalize_extension_whitelist(raw):
    return _shared_normalize_extension_whitelist(raw)


def _iter_recursive_sync_files(
    source_dir,
    extension_whitelist,
    filter_mode="whitelist",
    require_video_for_poster=False,
):
    normalized = _normalize_extension_whitelist(extension_whitelist)
    for root, dirs, files in os.walk(source_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        # Huangguo creates this marker in the item directory before writing
        # its poster and keeps it until the video attempt finishes.  Recursive
        # sync processes individual files (rather than the directory), so the
        # directory-level incomplete-download guard in ``process_stable_item``
        # is otherwise bypassed and the poster can be moved on its own.
        # Once a marker is present at this root, do not expose any file below
        # it during this scan.  Clearing ``dirs`` also protects nested files
        # without repeatedly walking the same subtree.
        if ".huangguo-downloading.part" in files or ".huangguo-video-missing" in files:
            dirs[:] = []
            continue
        has_video = any(
            not _is_incomplete_download_name(name)
            and os.path.splitext(name)[1].lower() in {".mp4", ".mkv", ".webm", ".mov", ".avi", ".ts"}
            for name in files
        )
        for file in sorted(files):
            if file.startswith(".") or _is_incomplete_download_name(file):
                continue
            if (
                require_video_for_poster
                and os.path.splitext(file)[1].lower() in {".jpg", ".jpeg", ".png", ".webp"}
                and not has_video
            ):
                continue
            if normalized and (_filename_matches_extension_whitelist(file, normalized) == (str(filter_mode).lower() == "blacklist")):
                continue
            file_path = os.path.join(root, file)
            if not os.path.isfile(file_path):
                continue
            rel_path = os.path.relpath(file_path, source_dir)
            if _has_hidden_path_part(rel_path):
                continue
            yield file_path, rel_path


_ATOMIC_PUBLISH_VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".ts", ".m2ts",
})


def _recursive_filter_allows(filename, extension_whitelist, filter_mode="whitelist"):
    normalized = _normalize_extension_whitelist(extension_whitelist)
    if not normalized:
        return True
    matched = _filename_matches_extension_whitelist(filename, normalized)
    return not matched if str(filter_mode).lower() == "blacklist" else matched


def _iter_recursive_sync_directories(source_dir, extension_whitelist, filter_mode="whitelist"):
    """Yield complete media directories for one-shot recursive publication.

    Huangguo stores one series per directory.  A directory is eligible only
    after its downloader marker is gone and at least one allowed video exists;
    poster/NFO files therefore can never become an independent transfer job.
    """
    source_root = os.path.normpath(os.path.abspath(str(source_dir)))
    for root, dirs, files in os.walk(source_root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        if any(
            name in {".huangguo-downloading.part", ".huangguo-video-missing"}
            or _is_incomplete_download_name(name)
            for name in files
        ):
            dirs[:] = []
            continue
        if os.path.normpath(root) == source_root:
            continue
        allowed_files = [
            name for name in sorted(files)
            if not name.startswith(".")
            and not _is_incomplete_download_name(name)
            and _recursive_filter_allows(name, extension_whitelist, filter_mode)
            and os.path.isfile(os.path.join(root, name))
        ]
        if not any(os.path.splitext(name)[1].lower() in _ATOMIC_PUBLISH_VIDEO_EXTENSIONS for name in allowed_files):
            continue
        rel_path = os.path.relpath(root, source_root)
        if _has_hidden_path_part(rel_path):
            dirs[:] = []
            continue
        # This directory is the series boundary.  Do not also schedule a
        # nested child as a second transaction.
        dirs[:] = []
        yield root, rel_path


def _atomic_directory_state(directory_path, extension_whitelist, filter_mode="whitelist"):
    """Build a stable-state snapshot in the background scanner worker."""
    try:
        latest_mtime = os.path.getmtime(directory_path)
    except OSError:
        return None
    file_count = 0
    total_size = 0
    incomplete = False
    try:
        for root, dirs, files in os.walk(directory_path):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in files:
                if name.startswith(".") or _is_incomplete_download_name(name):
                    if _remove_orphan_fragment_file(root, name):
                        continue
                    if name in {".huangguo-downloading.part", ".huangguo-video-missing"} or _is_incomplete_download_name(name):
                        incomplete = True
                    continue
                if not _recursive_filter_allows(name, extension_whitelist, filter_mode):
                    continue
                file_path = os.path.join(root, name)
                try:
                    stat_result = os.stat(file_path)
                except OSError:
                    return None
                latest_mtime = max(latest_mtime, stat_result.st_mtime)
                total_size += stat_result.st_size
                file_count += 1
    except OSError:
        return None
    return {
        "mtime": latest_mtime,
        "file_count": file_count,
        "total_size": total_size,
        "incomplete": incomplete,
        "is_dir": True,
    }


def _atomic_media_manifest(directory_path, extension_whitelist=None, filter_mode="whitelist"):
    """Return the eligible relative files and sizes for stage recovery."""
    normalized = _normalize_extension_whitelist(extension_whitelist)
    manifest = {}
    try:
        for root, dirs, files in os.walk(directory_path):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            if any(
                name in {".huangguo-downloading.part", ".huangguo-video-missing"}
                or _is_incomplete_download_name(name)
                for name in files
            ):
                return None
            for name in sorted(files):
                if (
                    name.startswith(".")
                    or _is_incomplete_download_name(name)
                    or not _recursive_filter_allows(name, normalized, filter_mode)
                ):
                    continue
                path = os.path.join(root, name)
                if not os.path.isfile(path):
                    continue
                relative = _normalize_destination_relative_path(os.path.relpath(path, directory_path))
                manifest[relative] = os.path.getsize(path)
    except OSError:
        return None
    return manifest


def _atomic_stage_manifest(directory_path):
    """Return a stage manifest without following hidden paths."""
    manifest = {}
    try:
        for root, dirs, files in os.walk(directory_path):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(files):
                if name.startswith("."):
                    continue
                path = os.path.join(root, name)
                if os.path.isfile(path):
                    relative = os.path.relpath(path, directory_path)
                    manifest[relative] = os.path.getsize(path)
    except OSError:
        return None
    return manifest


# Verified staging fingerprints for the current process run.  A retry that
# waits for CloudFS used to re-read (and re-hash) every staged episode straight
# from the mount, which both wasted bandwidth and blocked workers forever when
# the FUSE daemon died mid-request.  The cache is validated against the source
# size/mtime and the staged size, so any real change falls back to a full check.
_atomic_stage_metadata_cache = {}
_atomic_stage_metadata_cache_lock = threading.Lock()
_ATOMIC_STAGE_METADATA_CACHE_LIMIT = 500


def _atomic_stage_cache_key(stage_path):
    return os.path.normpath(str(stage_path or ""))


def _atomic_stage_cached_metadata(stage_path, rel_path, source_path, target_path):
    key = _atomic_stage_cache_key(stage_path)
    with _atomic_stage_metadata_cache_lock:
        entry = dict((_atomic_stage_metadata_cache.get(key) or {}).get(rel_path) or {})
    if not entry:
        return {}
    try:
        expected_size = int(entry.get("size") or 0)
        if expected_size <= 0:
            return {}
        if expected_size != os.path.getsize(source_path):
            return {}
        if int(entry.get("source_mtime_ns") or -1) != os.stat(source_path).st_mtime_ns:
            return {}
        if expected_size != os.path.getsize(target_path):
            return {}
    except (OSError, TypeError, ValueError):
        return {}
    sha1 = str(entry.get("sha1") or "")
    if not sha1:
        return {}
    return {"size": expected_size, "sha1": sha1}


def _atomic_stage_remember_metadata(stage_path, rel_path, source_path, target_path, metadata):
    if not isinstance(metadata, dict):
        return
    sha1 = str(metadata.get("sha1") or "")
    try:
        size = int(metadata.get("size") or 0)
    except (TypeError, ValueError):
        return
    if not sha1 or size <= 0:
        return
    try:
        if os.path.getsize(target_path) != size:
            return
        source_mtime_ns = os.stat(source_path).st_mtime_ns
    except OSError:
        return
    key = _atomic_stage_cache_key(stage_path)
    with _atomic_stage_metadata_cache_lock:
        if len(_atomic_stage_metadata_cache) > _ATOMIC_STAGE_METADATA_CACHE_LIMIT:
            _atomic_stage_metadata_cache.clear()
        _atomic_stage_metadata_cache.setdefault(key, {})[rel_path] = {
            "size": size,
            "sha1": sha1,
            "source_mtime_ns": source_mtime_ns,
        }


def _recursive_scan_components(
    source_dir,
    extension_whitelist,
    filter_mode,
    require_video_for_poster,
    atomic_directory_publish,
):
    if atomic_directory_publish:
        iterator = iter(
            _iter_recursive_sync_directories(
                source_dir,
                extension_whitelist,
                filter_mode,
            )
        )

        def state_loader(path):
            return _atomic_directory_state(path, extension_whitelist, filter_mode)

        return iterator, state_loader
    return (
        iter(
            _iter_recursive_sync_files(
                source_dir,
                extension_whitelist,
                filter_mode,
                require_video_for_poster,
            )
        ),
        None,
    )


def _recursive_scan_batch(iterator, max_items=64, state_loader=None):
    """Advance a recursive scanner off the monitor thread.

    CloudFS/FUSE directory reads can block in the kernel for a long time.  The
    file monitor must therefore never call ``next(os.walk(...))`` on its main
    scheduling thread.  This helper performs the potentially blocking stat in
    the scanner worker as well and returns a bounded batch for the scheduler
    to process without touching the mount.
    """
    items = []
    try:
        limit = max(1, int(max_items or 1))
    except (TypeError, ValueError):
        limit = 64
    while len(items) < limit:
        try:
            filepath, filename = next(iterator)
        except StopIteration:
            return items, True
        if state_loader is not None:
            try:
                current_state = state_loader(filepath)
            except OSError:
                continue
            if current_state is None:
                continue
        else:
            try:
                stat = os.stat(filepath)
            except OSError:
                continue
            current_state = {"size": stat.st_size, "mtime": stat.st_mtime}
        items.append(
            (
                filepath,
                filename,
                current_state,
            )
        )
    return items, False


def _format_extension_whitelist(extension_whitelist):
    normalized = _normalize_extension_whitelist(extension_whitelist)
    return ", ".join(f".{ext}" for ext in normalized)


def _filename_matches_extension_whitelist(filename, extension_whitelist):
    normalized = _normalize_extension_whitelist(extension_whitelist)
    if not normalized:
        return True
    lower_name = str(filename or "").lower()
    return any(lower_name.endswith(f".{ext}") for ext in normalized)

def _filename_passes_extension_filter(filename, extensions, mode="whitelist"):
    normalized = _normalize_extension_whitelist(extensions)
    if not normalized:
        return True
    matched = _filename_matches_extension_whitelist(filename, normalized)
    return not matched if str(mode or "whitelist").lower() == "blacklist" else matched


def _iter_allowed_directory_files(directory_path, extension_whitelist):
    normalized = _normalize_extension_whitelist(extension_whitelist)
    for root, _dirs, files in os.walk(directory_path):
        for file in files:
            if _is_incomplete_download_name(file):
                continue
            if normalized and not _filename_matches_extension_whitelist(file, normalized):
                continue
            file_path = os.path.join(root, file)
            rel_path = os.path.relpath(file_path, directory_path)
            yield file_path, rel_path


def _copy_directory_with_extension_whitelist(source_dir, target_dir, extension_whitelist):
    copied_items = []
    if os.path.exists(target_dir):
        raise FileExistsError(f"目标目录已存在: {target_dir}")

    os.makedirs(target_dir, exist_ok=False)
    try:
        for source_file, rel_path in _iter_allowed_directory_files(source_dir, extension_whitelist):
            target_file = os.path.join(target_dir, _normalize_destination_relative_path(rel_path))
            os.makedirs(os.path.dirname(target_file), exist_ok=True)
            shutil.copy2(source_file, target_file)
            copied_items.append((source_file, target_file, rel_path))

        if not copied_items:
            raise Exception("目录中没有匹配后缀白名单的文件")
        return copied_items
    except Exception:
        try:
            if os.path.isdir(target_dir):
                shutil.rmtree(target_dir)
        except Exception:
            pass
        raise


def _move_directory_with_extension_whitelist(source_dir, target_dir, extension_whitelist, overwrite=False, sync_min_file_size_bytes=0, sync_delete_small_files=False):
    moved_items = []
    if os.path.exists(target_dir):
        raise FileExistsError(f"目标目录已存在: {target_dir}")
    os.makedirs(target_dir, exist_ok=False)
    for source_file, rel_path in _iter_allowed_directory_files(source_dir, extension_whitelist):
        if not _file_meets_sync_size(source_file, {"sync_min_file_size_bytes": sync_min_file_size_bytes}):
            if sync_delete_small_files:
                try:
                    os.remove(source_file)
                    log_message(f"🗑️ 已删除低于整理阈值的文件: {rel_path}")
                except OSError as exc:
                    log_message(f"⚠️ 删除低于整理阈值文件失败: {source_file}: {exc}", level="ERROR")
            continue
        target_file = os.path.join(target_dir, _normalize_destination_relative_path(rel_path))
        _move_file_for_sync(source_file, target_file, overwrite=overwrite, display_name=rel_path)
        moved_items.append((source_file, target_file, rel_path))
    if not moved_items:
        raise Exception("目录中没有匹配后缀白名单的文件")
    _remove_empty_directory_tree(source_dir)
    return moved_items


def _delete_copied_directory_sources(source_dir, copied_items):
    for source_file, target_file, rel_path in copied_items:
        verified, detail = verify_file_integrity(source_file, target_file)
        if not verified:
            raise Exception(f"删除源文件前校验失败，已取消删除: {rel_path} | {detail}")

    for source_file, _target_file, _rel_path in copied_items:
        if os.path.exists(source_file):
            os.remove(source_file)

    for root, _dirs, _files in os.walk(source_dir, topdown=False):
        try:
            os.rmdir(root)
        except OSError:
            pass


def _delete_source_after_second_transfer(filepath, filename, action_type, delete_source_after_transfer):
    should_delete_after_115 = (action_type in ["move", "copy_and_delete"]) or delete_source_after_transfer
    if not should_delete_after_115 or not os.path.exists(filepath):
        return
    try:
        if os.path.isdir(filepath):
            shutil.rmtree(filepath)
        else:
            os.remove(filepath)
        log_message(f"🗑️  已根据策略 ( {action_type} ) 删除源文件: {filename}")
        debug_log(f"删除文件路径: {filepath}")
    except Exception as e:
        log_message(f"⚠️  根据策略删除源文件失败: {filename}, 原因: {e}", level="ERROR")


def _should_disable_mid_second_transfer_check(check):
    return str((check or {}).get("error") or "").strip() in {
        "COOKIE_RELOGIN_REQUIRED",
        "UPLOAD_INIT_RESTRICTED",
    }


def _sync_copy_receipt(source, destination, task, target_cid, *, save=False, expected=None):
    """Persist successful copies so a directory retry only handles pending files."""
    stat = os.stat(source)
    fingerprint = f"{stat.st_size}:{stat.st_mtime_ns}"
    if expected is not None and fingerprint != expected:
        return False
    identity = json.dumps([os.path.abspath(source), os.path.abspath(destination),
                           str(target_cid), task.get("target_115_account", "primary")])
    key = hashlib.sha256(identity.encode()).hexdigest()
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with sqlite3.connect(os.path.join(CONFIG_DIR, "file_sync_receipts.sqlite3"), timeout=10) as db:
        db.execute("CREATE TABLE IF NOT EXISTS receipts (key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL)")
        if save:
            db.execute("INSERT OR REPLACE INTO receipts VALUES (?, ?)", (key, fingerprint))
            return True
        row = db.execute("SELECT fingerprint FROM receipts WHERE key=?", (key,)).fetchone()
        return bool(row and row[0] == fingerprint)


def _format_second_transfer_failure(check):
    check = check or {}
    error = str(check.get("error") or "").strip()
    message = str(check.get("message") or "").strip()
    if error == "COOKIE_RELOGIN_REQUIRED" and message:
        return f"{message} [{error}]"
    return message or error


def _remote_missing_result(result) -> bool:
    text = str((result or {}).get("message") or (result or {}).get("error") or "").lower()
    return any(token in text for token in ("文件不存在", "目录不存在", "已删除", "not found", "70005"))



def _notify_symedia_file_created(cloud_path):
    """秒传走 115 API 直达云端，CD2 挂载无写入事件，symedia Webhook 监控收不到通知。
    这里按 CD2 file_notify webhook 格式补发一条 create 事件，让 symedia 生成 strm。"""
    try:
        cfg = load_config() or {}
        if not cfg.get("symedia_webhook_notify_enabled", True):
            return
        base_url = str(cfg.get("symedia_webhook_url")
                       or "http://192.168.5.7:8099/api/v1/webhook/clouddrive2/file_notify").strip()
        sep = "&" if "?" in base_url else "?"
        url = f"{base_url}{sep}device_name=tg-file-monitor&user_name=tg&type=notify"
        now = str(int(time.time()))
        body = {
            "device_name": "tg-file-monitor",
            "user_name": "tg",
            "version": "tg-file-monitor",
            "event_category": "file",
            "event_name": "notify",
            "event_time": now,
            "send_time": now,
            "data": [{
                "action": "create",
                "is_dir": "false",
                "source_file": cloud_path,
                "destination_file": "",
            }],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            resp.read()
        debug_log(f"已通知 symedia 生成 strm: {cloud_path}")
    except Exception as exc:
        debug_log(f"通知 symedia 失败（不影响同步结果）: {cloud_path}; {exc}")

def _complete_second_transfer_hit(check, filepath, filename, action_type, delete_source_after_transfer, client_115, target, notify_path=None):
    if not (check and check.get('success') and check.get('can_transfer') and check.get('already_exists')):
        return False

    if check.get('transferred'):
        log_message(f"✅ 秒传成功！文件已秒传到目标文件夹: {filename} ({action_type})")
        _delete_source_after_second_transfer(filepath, filename, action_type, delete_source_after_transfer)
        if notify_path:
            _notify_symedia_file_created(notify_path)
        return True

    file_id = check.get('file_id')
    target_cid = _extract_target_cid(target)
    if file_id and target_cid:
        log_message(f"📋 找到File ID: {file_id}，开始复制到目标文件夹...")
        copy_result = client_115.copy_file_to_folder(
            file_id=file_id,
            target_cid=target_cid,
            file_name=filename
        )
        if copy_result.get('success') and copy_result.get('transferred'):
            log_message(f"✅ 完整秒传成功！文件已添加到目标文件夹: {filename}")
            _delete_source_after_second_transfer(filepath, filename, action_type, delete_source_after_transfer)
            if notify_path:
                _notify_symedia_file_created(notify_path)
            return True
        error_msg = copy_result.get('message', '未知错误')
        log_message(f"❌ 文件复制失败: {filename}\n原因: {error_msg}", level="ERROR")
        log_message("⚠️  115 目标目录补全失败，回退到本地同步。")
        return False

    log_message(f"⚠️  秒传命中但未返回可用 file_id/target_cid，回退到本地同步: {filename}")
    return False


def _remove_empty_directory_tree(directory_path):
    for root, _dirs, _files in os.walk(directory_path, topdown=False):
        try:
            os.rmdir(root)
        except OSError:
            pass

def _organized_filename(filename, task, sequence_number=None, *, shorten=True):
    """Convert Traditional Chinese, then apply ordered regex rename rules."""
    name = os.path.basename(str(filename or ""))
    if _TRAD_TO_SIMP is not None:
        try:
            name = _TRAD_TO_SIMP.convert(name)
        except Exception as exc:
            debug_log(f"繁体转简体失败，保留原文件名: {name}: {exc}")
    rules = (task or {}).get("sync_rename_rules") or []
    if isinstance(rules, str):
        rules = [rules]
    if sequence_number is None and any(
        "{n}" in (str(rule.get("replacement", "")) if isinstance(rule, dict) else str(rule))
        for rule in rules
    ):
        # A standalone file is the first (and only) member of its sequence.
        sequence_number = 1
    for rule in rules:
        if isinstance(rule, dict):
            pattern, replacement = rule.get("pattern", ""), rule.get("replacement", "")
        elif isinstance(rule, (list, tuple)) and len(rule) >= 2:
            pattern, replacement = rule[0], rule[1]
        else:
            parts = str(rule).split("=>", 1)
            if len(parts) != 2:
                continue
            pattern, replacement = parts
        try:
            replacement_text = str(replacement)
            if sequence_number is not None:
                replacement_text = replacement_text.replace("{n}", str(sequence_number))
            name = re.sub(str(pattern), replacement_text, name)
        except re.error:
            log_message(f"⚠️ 无效重命名正则，已跳过: {pattern}", level="ERROR")
    # Legacy prefix/suffix fields remain supported for old saved tasks.
    prefix = str((task or {}).get("sync_name_prefix") or "")
    suffix = str((task or {}).get("sync_name_suffix") or "")
    if prefix or suffix:
        stem, ext = os.path.splitext(name)
        name = f"{prefix}{stem}{suffix}{ext}"
    return _shorten_sync_name(name) if shorten else name


def _organized_relative_path(filename, task, sequence_number=None, *, shorten=True):
    """Organize only the basename while preserving recursive path parents."""
    raw = str(filename or "").replace("\\", os.sep)
    normalized = os.path.normpath(raw)
    if normalized in ("", ".") or os.path.isabs(normalized):
        return _organized_filename(os.path.basename(normalized), task, sequence_number, shorten=shorten)
    directory, basename = os.path.split(normalized)
    organized = _organized_filename(basename, task, sequence_number, shorten=shorten)
    relative = os.path.join(directory, organized) if directory else organized
    return _normalize_destination_relative_path(relative) if shorten else relative


def _single_file_flatten_name(directory_path, media_path, task):
    """Use the directory title when a single media file only has an ASCII code name."""
    organized_name = _organized_filename(os.path.basename(media_path), task)
    if not (task or {}).get("sync_inherit_parent_name_for_alnum_single_file", False):
        return organized_name
    stem, extension = os.path.splitext(organized_name)
    if not stem or not re.fullmatch(r"[A-Za-z0-9]+", stem):
        return organized_name
    directory_name = os.path.basename(os.path.normpath(str(directory_path or ""))).strip(" .")
    if not directory_name or re.match(r"^b(?:t)?ih_[0-9a-f]+$", directory_name, re.IGNORECASE):
        return organized_name
    inherited_name = _organized_filename(f"{directory_name}{extension}", task)
    return inherited_name or organized_name


def _directory_name_from_eligible_file(filepath, eligible_files, task):
    """Use a meaningful media filename for hash-named torrent directories."""
    current = os.path.basename(os.path.normpath(str(filepath or "")))
    if not re.match(r"^b(?:t)?ih_[0-9a-f]+$", current, re.IGNORECASE):
        return ""
    stems = []
    for media_path in sorted(eligible_files or []):
        name = _organized_filename(os.path.basename(media_path), task, shorten=False)
        stem, _ext = os.path.splitext(name)
        stem = re.sub(r"\s+", " ", stem).strip(" .")
        if stem:
            stems.append(stem)
    if not stems:
        return ""
    if len(stems) == 1:
        return re.sub(r"(?:[ ._-]+(?:第\s*)?\d{1,4}|[ ._-]+\(\d+\))$", "", stems[0]).strip(" ._-()") or stems[0]
    common = os.path.commonprefix(stems)
    common = re.sub(r"(?:[ ._-]+(?:第\s*)?\d{1,4}|[ ._-]+\(\d+\))$", "", common)
    common = common.rstrip(" ._-()")
    return common or stems[0]


def _organize_directory_filenames(directory_path, sync_rename_rules, handle_duplicate, original_names=None):
    """Apply sync rename rules to files inside a transferred directory."""
    renamed = {}
    if not os.path.isdir(directory_path):
        return renamed
    task = {"sync_rename_rules": sync_rename_rules}
    for root, _dirs, files in os.walk(directory_path):
        ordered_files = sorted(files, key=lambda value: value.casefold())
        sequence = 0
        for current_name in ordered_files:
            source_path = os.path.join(root, current_name)
            original_name = (original_names or {}).get(source_path, current_name)
            uses_sequence = any(
                "{n}" in (str(rule.get("replacement", "")) if isinstance(rule, dict) else str(rule))
                for rule in (sync_rename_rules or [])
            )
            if uses_sequence:
                matched = False
                for rule in sync_rename_rules or []:
                    pattern = rule.get("pattern", "") if isinstance(rule, dict) else str(rule).split("=>", 1)[0]
                    try:
                        if re.search(str(pattern), original_name):
                            matched = True
                            break
                    except re.error:
                        continue
                if matched:
                    sequence += 1
            organized_name = _organized_filename(
                original_name, task, sequence_number=sequence if sequence else None
            )
            if organized_name == current_name:
                continue
            target_path = resolve_destination_path(root, organized_name, handle_duplicate)
            if target_path == source_path:
                continue
            if os.path.exists(target_path):
                if handle_duplicate == "skip":
                    log_message(f"⏭️ 目录内整理目标已存在，跳过重命名: {source_path} -> {target_path}")
                    continue
                if handle_duplicate == "overwrite":
                    os.remove(target_path)
            os.replace(source_path, target_path)
            renamed[source_path] = target_path
            log_message(f"✏️ 目录内文件名整理: {original_name} -> {os.path.basename(target_path)}")
    return renamed


def _directory_has_long_names(directory_path):
    return any(
        _shorten_sync_name(name) != name
        for _root, dirs, files in os.walk(directory_path)
        for name in dirs + files
    )

def _file_meets_sync_size(filepath, task):
    try:
        minimum = int((task or {}).get("sync_min_file_size_bytes") or 0)
        return minimum <= 0 or os.path.getsize(filepath) >= minimum
    except (OSError, TypeError, ValueError):
        return True


def _process_directory_with_second_transfer(
    filepath,
    filename,
    destination_dir,
    action_type,
    handle_duplicate,
    task,
    client_115,
    target_cid,
    extension_whitelist,
    source_client_115=None,
    source_cid="",
):
    files = list(_iter_recursive_sync_files(filepath, extension_whitelist, task.get("extension_filter_mode", "whitelist")))
    eligible_files = []
    filtered_small_files = []
    for source_file, rel_path in files:
        if _file_meets_sync_size(source_file, task):
            eligible_files.append((source_file, rel_path))
            continue
        filtered_small_files.append(source_file)
        log_message(f"⏭️ 115 目录同步跳过低于大小下限文件: {source_file}")
    files = eligible_files
    if not files:
        if task.get("sync_delete_small_files", False):
            for source_file in filtered_small_files:
                try:
                    os.remove(source_file)
                    log_message(f"🗑️ 115 目录同步删除低于大小下限文件: {source_file}")
                except OSError as exc:
                    log_message(f"⚠️ 删除低于大小下限文件失败: {source_file}: {exc}", level="ERROR")
        _cleanup_completed_source_subdir(filepath, task, True)
        log_message(f"✅ 目录无可同步文件，按过滤策略完成: {filename}")
        return {"success": True, "filtered": True, "failed": 0}
    if len(files) == 1 and not (action_type == "copy" and not task.get("delete_source_after_transfer", False)):
        only_file, _rel_path = files[0]
        flat_name = _single_file_flatten_name(filepath, only_file, task)
        log_message(f"📁 单文件目录扁平化: {os.path.basename(only_file)} -> {flat_name}")
        if source_client_115 and source_cid:
            source_root = source_client_115.list_folder_items(source_cid, limit=1150)
            source_folder = next((item for item in source_root.get("items") or [] if item.get("is_dir") and _remote_name_key(item.get("name")) == _remote_name_key(os.path.basename(filepath))), None)
            if not source_folder and _remote_missing_result(source_root):
                log_message(f"ℹ️ 源账号已不存在该目录，停止监控本地残留: {filename}")
                return {"success": True, "stale_remote": True, "failed": 0}
            source_items = source_client_115.list_folder_items(source_folder["id"], limit=1150) if source_folder else {"items": []}
            source_meta = next((item for item in source_items.get("items") or [] if not item.get("is_dir") and _remote_name_key(item.get("name")) == _remote_name_key(os.path.basename(only_file))), None)
            if not source_meta or not source_meta.get("sha1") or not source_meta.get("size"):
                same_account = task.get("source_115_account", "primary") == task.get("target_115_account", "primary")
                if same_account:
                    log_message(
                        f"⚠️ 源账号 API 未找到完整文件元数据，改用挂载文件本地校验: {filename}",
                        level="WARNING",
                    )
                    check = client_115.check_file_exists(
                        compute_sha1(only_file), os.path.getsize(only_file), flat_name,
                        target=f"U_1_{target_cid}", file_path=only_file,
                    )
                    if _complete_second_transfer_hit(check, only_file, flat_name, "copy", False, client_115, f"U_1_{target_cid}", notify_path=os.path.join(destination_dir, flat_name)):
                        if action_type in ("move", "copy_and_delete") or task.get("delete_source_after_transfer", False):
                            os.remove(only_file)
                        _cleanup_completed_source_subdir(filepath, task, True)
                        return {"success": True, "second_transferred": 1, "local_synced": 0, "failed": 0}
                    log_message(f"⚠️ 挂载文件本地校验未命中，保留源文件: {filename}", level="ERROR")
                    return {"success": False, "failed": 1, "retry_after": time.monotonic() + 60}
                else:
                    log_message(f"⚠️ 源账号 API 未找到完整文件元数据，改用挂载文件本地校验: {filename}", level="WARNING")
                    check = client_115.check_file_exists(
                        compute_sha1(only_file), os.path.getsize(only_file), flat_name,
                        target=f"U_1_{target_cid}", file_path=only_file,
                    )
                    if _complete_second_transfer_hit(check, only_file, flat_name, "copy", False, client_115, f"U_1_{target_cid}", notify_path=os.path.join(destination_dir, flat_name)):
                        if action_type in ("move", "copy_and_delete") or task.get("delete_source_after_transfer", False):
                            os.remove(only_file)
                        _cleanup_completed_source_subdir(filepath, task, True)
                        return {"success": True, "second_transferred": 1, "local_synced": 0, "failed": 0}
                    return {"success": False, "failed": 1, "retry_after": time.monotonic() + 60}
            check = client_115.check_file_exists(
                source_meta["sha1"], int(source_meta["size"]), flat_name,
                target=f"U_1_{target_cid}", file_path=None,
                range_reader=(
                    (lambda sign_check, pc=source_meta.get("pickcode"): source_client_115.read_remote_range(pc, sign_check))
                    if source_meta.get("pickcode") else None
                ),
            )
            if _complete_second_transfer_hit(check, only_file, flat_name, "copy", False, client_115, f"U_1_{target_cid}", notify_path=os.path.join(destination_dir, flat_name)):
                if action_type in ("move", "copy_and_delete") or task.get("delete_source_after_transfer", False):
                    deleted = source_client_115.delete_items([source_meta["id"]])
                    if deleted.get("success"):
                        folder_deleted = False
                        for attempt in range(5):
                            listed = source_client_115.list_folder_items(source_folder["id"], limit=1150)
                            remaining_items = listed.get("items") or []
                            extensions = _normalize_extension_whitelist(
                                task.get("extension_whitelist", task.get("allowed_extensions", []))
                            )
                            filter_mode = task.get("extension_filter_mode", "whitelist")
                            pending_items = []
                            for item in remaining_items:
                                if item.get("is_dir"):
                                    pending_items.append(item)
                                    continue
                                item_name = str(item.get("name") or "")
                                if _is_incomplete_download_name(item_name):
                                    continue
                                if extensions and not _filename_passes_extension_filter(item_name, extensions, filter_mode):
                                    continue
                                try:
                                    if int(item.get("size") or 0) < int(task.get("sync_min_file_size_bytes") or 0):
                                        continue
                                except (TypeError, ValueError):
                                    pass
                                pending_items.append(item)
                            if listed.get("success") and not pending_items:
                                folder_result = source_client_115.delete_items([source_folder["id"]])
                                if folder_result.get("success"):
                                    folder_deleted = True
                                    break
                            if attempt < 4:
                                time.sleep(2)
                        if folder_deleted:
                            log_message(f"🗑️ 跨账号秒传完成，已删除源账号空目录: {filename}")
                        else:
                            log_message(f"⚠️ 源文件已删除，但源账号目录暂未清空，将由后续扫描重试: {filename}")
                        if os.path.isdir(filepath):
                            try:
                                os.rmdir(filepath)
                            except OSError:
                                pass
                return {"success": True, "second_transferred": 1, "local_synced": 0, "failed": 0}
            log_message(f"⚠️ 跨账号 API 秒传未命中，保留源文件且不回退下载: {flat_name}", level="ERROR")
            return {"success": False, "failed": 1, "second_transfer_missed": True}
        # Reuse these on the local fallback below instead of hashing the file
        # twice; a multi-gigabyte episode would otherwise pay for it again.
        flat_sha1 = None
        flat_size = 0
        try:
            flat_sha1 = compute_sha1(only_file)
            flat_size = os.path.getsize(only_file)
            check = client_115.check_file_exists(
                flat_sha1,
                flat_size,
                flat_name,
                target=f"U_1_{target_cid}",
                file_path=only_file,
            )
        except Exception as exc:
            check = {"success": False, "message": str(exc)}
        if _complete_second_transfer_hit(
            check,
            only_file,
            flat_name,
            action_type,
            task.get("delete_source_after_transfer", False),
            client_115,
            f"U_1_{target_cid}",
            notify_path=os.path.join(destination_dir, flat_name),
        ):
            if os.path.isdir(filepath):
                _remove_empty_directory_tree(filepath)
            return {"success": True, "second_transferred": 1, "local_synced": 0, "failed": 0}
        if not check.get("need_upload"):
            log_message(f"⚠️ 115 秒传失败，保留源文件: {flat_name}; {_format_second_transfer_failure(check)}", level="ERROR")
            return {"success": False, "failed": 1, "retry_after": time.monotonic() + 60}
        log_message(f"⚠️ 单文件目录秒传未命中，回退本地 {action_type}: {flat_name}")
        flattened = perform_local_action(
            only_file, flat_name, destination_dir, action_type, handle_duplicate,
            # The fallback still publishes through the same 115 backend.  It
            # used to omit the client, so CloudFS targets died with a misleading
            # "115 client not configured" error and the item failed every round
            # (same SHA1 keep failing with "目标路径: 未定义").
            client_115=client_115,
            file_sha1=flat_sha1,
            file_size=flat_size,
            target=f"U_1_{target_cid}",
            extension_whitelist=extension_whitelist,
            delete_source_after_transfer=task.get("delete_source_after_transfer", False),
            sync_rename_rules=task.get("sync_rename_rules"),
        )
        if flattened and os.path.isdir(filepath):
            _remove_empty_directory_tree(filepath)
        return {"success": bool(flattened), "local_synced": 1 if flattened else 0, "failed": 0 if flattened else 1}

    ensure_folder = getattr(client_115, "ensure_folder_path", None)
    if not callable(ensure_folder):
        log_message(f"⚠️ 115 客户端不支持目录秒传，保留源文件: {filename}", level="ERROR")
        return {"success": False, "failed": len(files), "retry_after": time.monotonic() + 60}

    root_result = ensure_folder(str(target_cid), [filename])
    if not root_result.get("success") or not root_result.get("cid"):
        log_message(
            f"⚠️ 115 目标目录不可用，保留源文件并等待重试: {filename}; "
            f"{root_result.get('message') or root_result.get('error') or '未返回目录 CID'}",
            level="ERROR",
        )
        return {"success": False, "failed": len(files), "retry_after": time.monotonic() + 60}

    source_meta_by_path = {}
    cross_account = bool(source_client_115 and source_cid) and (
        task.get("source_115_account", "primary") != task.get("target_115_account", "primary")
    )
    if cross_account:
        source_root = source_client_115.list_folder_items(source_cid, limit=1150)
        source_folder = next(
            (
                item for item in source_root.get("items") or []
                if item.get("is_dir")
                and _remote_name_key(item.get("name")) == _remote_name_key(os.path.basename(filepath))
            ),
            None,
        )
        source_meta_by_name = {}

        def collect_source_metadata(folder_id, prefix=""):
            listed = source_client_115.list_folder_items(folder_id, limit=1150)
            if not listed.get("success"):
                return False
            for item in listed.get("items") or []:
                item_name = str(item.get("name") or "")
                rel_item = os.path.join(prefix, item_name) if prefix else item_name
                if item.get("is_dir"):
                    if not collect_source_metadata(item.get("id"), rel_item):
                        return False
                else:
                    source_meta_by_path[os.path.normpath(rel_item)] = item
                    source_meta_by_path[_remote_name_key(os.path.normpath(rel_item))] = item
                    name_key = _remote_name_key(item_name)
                    source_meta_by_name.setdefault(name_key, []).append(item)
                    # CloudFS appends "(1)", "(2)", ... to duplicate names;
                    # the 115 API returns the original duplicate name. Keep a
                    # second key so size can disambiguate those entries.
                    deduped_name = re.sub(r"\(\d+\)(?=\.[^.]+$)", "", item_name)
                    deduped_key = _remote_name_key(deduped_name)
                    if deduped_key != name_key:
                        source_meta_by_name.setdefault(deduped_key, []).append(item)
            return True

        if not source_folder:
            if _remote_missing_result(source_root):
                log_message(f"ℹ️ 源账号已不存在该目录，停止监控本地残留: {filename}")
                return {"success": True, "stale_remote": True, "failed": 0}
            log_message(
                f"⚠️ 源账号 API 未能读取目录树，改用挂载文件本地校验: {filename}",
                level="WARNING",
            )
        elif not collect_source_metadata(source_folder.get("id")):
            log_message(
                f"⚠️ 源账号 API 未能读取完整目录树，改用挂载文件本地校验: {filename}",
                level="WARNING",
            )
    local_root = os.path.join(destination_dir, filename)
    transferred = 0
    local_synced = 0
    skipped = 0
    failed = 0
    delete_source = action_type in ("move", "copy_and_delete") or task.get("delete_source_after_transfer", False)

    for source_file, rel_path in files:
        rel_dir = os.path.dirname(_normalize_destination_relative_path(rel_path))
        source_basename = os.path.basename(source_file)
        basename = _organized_filename(source_basename, task)
        local_dir = os.path.join(local_root, rel_dir) if rel_dir else local_root
        receipt_enabled = action_type == "copy" and not delete_source and not cross_account
        if receipt_enabled and _sync_copy_receipt(source_file, os.path.join(local_dir, basename), task, target_cid):
            skipped += 1
            log_message(f"⏭️ 文件未变化且已同步，跳过重复上传: {rel_path}")
            continue
        if _cloudfs_mount_key(local_dir) and not _cloudfs_mount_key(source_file):
            _, stage_state = _cloudfs_file_stage_state(source_file, os.path.join(local_dir, basename))
            if stage_state:
                synced = perform_local_action(
                    source_file, basename, local_dir, action_type, handle_duplicate,
                    client_115=client_115, delete_source_after_transfer=delete_source,
                )
                if synced:
                    local_synced += 1
                    if receipt_enabled:
                        _sync_copy_receipt(source_file, os.path.join(local_dir, basename), task, target_cid, save=True)
                else:
                    failed += 1
                continue
        source_stat = os.stat(source_file)
        source_fingerprint = f"{source_stat.st_size}:{source_stat.st_mtime_ns}"
        parent_parts = [filename] + [part for part in re.split(r"[\\/]+", rel_dir) if part]
        folder_result = ensure_folder(str(target_cid), parent_parts)
        if not folder_result.get("success") or not folder_result.get("cid"):
            failed += 1
            log_message(f"⚠️ 115 子目录不可用，保留源文件并等待重试: {rel_path}; "
                        f"{folder_result.get('message') or folder_result.get('error')}", level="ERROR")
            continue
        remote_cid = str(folder_result["cid"])

        if extension_whitelist and not _filename_passes_extension_filter(
            source_basename, extension_whitelist, task.get("extension_filter_mode", "whitelist")
        ):
            log_message(f"⏭️ 115 目录秒传跳过非白名单文件: {source_basename}")
            continue
        if basename != source_basename:
            log_message(f"✏️ 115 目录同步重命名: {source_basename} -> {basename}")
        check = {}
        file_sha1 = None
        if remote_cid:
            try:
                source_meta = (source_meta_by_path.get(os.path.normpath(rel_path)) or
                               source_meta_by_path.get(_remote_name_key(os.path.normpath(rel_path)))) if cross_account else None
                if cross_account:
                    local_size = os.path.getsize(source_file)
                    local_basename = os.path.basename(source_file)
                    name_key = _remote_name_key(local_basename)
                    candidates = source_meta_by_name.get(name_key) or []
                    if not candidates:
                        deduped_local = re.sub(r"\(\d+\)(?=\.[^.]+$)", "", local_basename)
                        candidates = source_meta_by_name.get(_remote_name_key(deduped_local)) or []
                    # Prefer the metadata whose remote size matches the
                    # mounted file. This resolves duplicate API names such as
                    # G1103.mp4 / G1103(1).mp4 deterministically.
                    size_match = next(
                        (item for item in candidates if str(item.get("size") or "") == str(local_size)),
                        None,
                    )
                    if size_match:
                        source_meta = size_match
                if cross_account and (
                    not source_meta or not source_meta.get("sha1") or not source_meta.get("size") or not source_meta.get("id")
                ):
                    log_message(f"⚠️ 源账号 API 未找到完整文件元数据，改用挂载文件本地校验: {rel_path}", level="WARNING")
                    check = client_115.check_file_exists(
                        compute_sha1(source_file), os.path.getsize(source_file), basename,
                        target=f"U_1_{remote_cid}", file_path=source_file,
                    )
                else:
                    log_message(f"🔍 秒传前校验文件 SHA1（读取源文件，不上传内容）: {rel_path}")
                    file_sha1 = source_meta["sha1"] if cross_account else compute_sha1(source_file)
                    if not file_sha1:
                        failed += 1
                        log_message(f"⏳ 源文件暂不可读（SHA1 计算失败），保留源文件等待重试: {rel_path}", level="WARNING")
                        continue
                    if not cross_account:
                        after_hash = os.stat(source_file)
                        if f"{after_hash.st_size}:{after_hash.st_mtime_ns}" != source_fingerprint:
                            failed += 1
                            log_message(f"⏳ 校验期间源文件发生变化，等待稳定后重试: {rel_path}")
                            continue
                    # Hashing a NAS file can take minutes. A downstream organizer
                    # may remove empty target directories during that time.
                    folder_result = ensure_folder(str(target_cid), parent_parts)
                    if not folder_result.get("success") or not folder_result.get("cid"):
                        failed += 1
                        log_message(f"⚠️ 校验后无法重新定位 115 目录: {rel_path}; "
                                    f"{folder_result.get('message') or folder_result.get('error')}", level="ERROR")
                        continue
                    remote_cid = str(folder_result["cid"])
                    check = client_115.check_file_exists(
                        file_sha1,
                        int(source_meta["size"]) if cross_account else os.path.getsize(source_file),
                        basename, target=f"U_1_{remote_cid}", file_path=source_file,
                        range_reader=None,
                    )
            except Exception as e:
                check = {"success": False, "message": str(e)}

            check_text = str(check.get("message") or check.get("error") or "")
            if "10014" in check_text or "目录不存在" in check_text:
                folder_result = ensure_folder(str(target_cid), parent_parts)
                if folder_result.get("success") and folder_result.get("cid"):
                    remote_cid = str(folder_result["cid"])
                    check = client_115.check_file_exists(
                        file_sha1 or compute_sha1(source_file), os.path.getsize(source_file), basename,
                        target=f"U_1_{remote_cid}", file_path=source_file,
                    )

        if remote_cid and _complete_second_transfer_hit(
            check,
            source_file,
            basename,
            "copy" if cross_account else action_type,
            False if cross_account else task.get("delete_source_after_transfer", False),
            client_115,
            f"U_1_{remote_cid}",
            notify_path=os.path.join(local_dir, basename),
        ):
            if cross_account and delete_source:
                source_id = source_meta.get("id") if isinstance(source_meta, dict) else None
                if not source_id:
                    log_message(
                        f"⚠️ 目标秒传成功，但源账号文件元数据缺失（API 未返回 id），"
                        f"改用挂载侧删除源文件: {rel_path}",
                        level="WARNING",
                    )
                    try:
                        os.remove(source_file)
                    except OSError:
                        pass
                else:
                    deleted = source_client_115.delete_items([source_id])
                    if not deleted.get("success"):
                        log_message(
                            f"⚠️ 目标秒传成功，源账号文件 API 删除暂未完成，将由目录清理继续处理: {rel_path}; "
                            f"{deleted.get('message') or deleted.get('error') or deleted.get('response') or '未知错误'}",
                            level="WARNING",
                        )
                    else:
                        try:
                            os.remove(source_file)
                        except OSError:
                            pass
            transferred += 1
            if receipt_enabled:
                _sync_copy_receipt(source_file, os.path.join(local_dir, basename), task, target_cid,
                                   save=True, expected=source_fingerprint)
            continue

        check_message = str(check.get("message") or check.get("error") or "")
        api_transfer_failure = any(
            marker in check_message.lower()
            for marker in ("目录不存在", "upload_init", "初始化上传", "源账号 api", "metadata", "sign_check", "二次校验")
        ) or bool(check.get("source_metadata_missing"))
        if cross_account:
            # A cross-account source cannot be copied through the mounted
            # CloudFS path. If the target probe did not confirm a remote
            # receive, retain the source and retry the 115 API later; falling
            # through to perform_local_action only creates Errno 131 loops.
            failed += 1
            log_message(
                f"⚠️ 115 秒传链路失败，跳过 CloudFS 跨挂载回退并保留源文件: {source_basename}"
                f"; {check_message or '等待下次重试'}",
                level="ERROR",
            )
            continue

        if api_transfer_failure or not check.get("need_upload"):
            failed += 1
            log_message(
                f"⚠️ 115 秒传链路失败，跳过 CloudFS 跨挂载回退并保留源文件: {source_basename}"
                f"; {check_message or '等待下次重试'}",
                level="ERROR",
            )
            continue

        local_dir = os.path.join(local_root, rel_dir) if rel_dir else local_root
        os.makedirs(local_dir, exist_ok=True)
        if perform_local_action(
            # A confirmed 115/API failure must be retried through 115. Falling
            # back to a cross-mount CloudFS move produces Errno 131 and hides
            # the real failure while repeatedly creating partial files.
            source_file,
            basename,
            local_dir,
            action_type,
            handle_duplicate,
            enable_mid_copy_check=bool(task.get("enable_mid_copy_check")),
            client_115=client_115,
            file_sha1=file_sha1,
            file_size=source_stat.st_size,
            target=f"U_1_{remote_cid}",
            check_interval=task.get("mid_copy_check_interval", 30),
            chunk_size=task.get("mid_copy_chunk_size", 8 * 1024 * 1024),
            extension_whitelist=extension_whitelist,
            delete_source_after_transfer=task.get("delete_source_after_transfer", False),
        ):
            local_synced += 1
            if receipt_enabled:
                _sync_copy_receipt(source_file, os.path.join(local_dir, basename), task, target_cid,
                                   save=True, expected=source_fingerprint)
        else:
            failed += 1

    processed = transferred + local_synced + skipped
    all_files_processed = bool(files) and processed == len(files) and failed == 0
    if (
        all_files_processed
        and source_client_115
        and source_cid
        and (action_type in ("move", "copy_and_delete") or task.get("delete_source_after_transfer", False))
    ):
        try:
            source_root = source_client_115.list_folder_items(source_cid, limit=1150)
            source_folder = next(
                (
                    item for item in source_root.get("items") or []
                    if item.get("is_dir")
                    and _remote_name_key(item.get("name")) == _remote_name_key(os.path.basename(filepath))
                ),
                None,
            )
            if source_folder:
                remaining = source_client_115.list_folder_items(source_folder["id"], limit=1150)
                extensions = _normalize_extension_whitelist(task.get("extension_whitelist", task.get("allowed_extensions", [])))
                pending = []
                for item in remaining.get("items") or []:
                    if item.get("is_dir"):
                        pending.append(item)
                        continue
                    name = str(item.get("name") or "")
                    if _is_incomplete_download_name(name):
                        continue
                    if extensions and not _filename_passes_extension_filter(name, extensions, task.get("extension_filter_mode", "whitelist")):
                        continue
                    if int(item.get("size") or 0) < int(task.get("sync_min_file_size_bytes") or 0):
                        continue
                    pending.append(item)
                if remaining.get("success") and not pending:
                    deleted = source_client_115.delete_items([source_folder["id"]])
                    if deleted.get("success"):
                        log_message(f"🗑️ 跨账号目录整理完成，已删除源账号目录: {filename}")
        except Exception as exc:
            log_message(f"⚠️ 删除源账号目录失败，保留目录: {filename}: {exc}", level="ERROR")
    # root_result currently refers to the task's configured target_cid. It is
    # never owned by this transfer and must never be deleted as empty: a FUSE
    # write may still be queued and therefore absent from the remote listing.
    if all_files_processed and task.get("sync_remove_empty_subdirs", False) and os.path.isdir(filepath):
        # Source cleanup is best-effort after every eligible file has already
        # been confirmed on the target. A transient FUSE/115 delete error
        # must not turn a completed transfer into a retrying failed task.
        _cleanup_completed_source_subdir(filepath, task, True)
    elif delete_source and all_files_processed:
        _remove_empty_directory_tree(filepath)
    if not all_files_processed:
        log_message(
            f"⚠️ 115 目录同步未完整完成，保留源目录: {filename} | 候选 {len(files)}，成功 {processed}，失败 {failed}",
            level="ERROR",
        )
    log_message(
        f"✅ 目录处理完成: {filename} | 秒传 {transferred} 个，本地同步 {local_synced} 个，已同步跳过 {skipped} 个，失败 {failed} 个"
    )
    return {
        "success": all_files_processed,
        "second_transferred": transferred,
        "local_synced": local_synced,
        "skipped": skipped,
        "failed": failed,
        "retry_after": (time.monotonic() + 60) if not all_files_processed else 0,
    }


def _cloudfs_file_stage_state(source, destination, update=None):
    stat = os.stat(source)
    identity = [os.path.abspath(source), os.path.abspath(destination), stat.st_size, stat.st_mtime_ns]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with sqlite3.connect(os.path.join(CONFIG_DIR, 'file_sync_receipts.sqlite3'), timeout=10) as db:
        db.execute('CREATE TABLE IF NOT EXISTS cloudfs_stages (key TEXT PRIMARY KEY, state TEXT NOT NULL)')
        if update is not None:
            db.execute('INSERT OR REPLACE INTO cloudfs_stages VALUES (?, ?)', (key, json.dumps(update)))
            return key, update
        row = db.execute('SELECT state FROM cloudfs_stages WHERE key=?', (key,)).fetchone()
    return key, json.loads(row[0]) if row else {}


def _cloudfs_file_stage_state_clear(source, destination):
    """Drop a journal row whose staged copy no longer exists on the mount."""
    try:
        key, _state = _cloudfs_file_stage_state(source, destination)
    except OSError:
        return None
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with sqlite3.connect(os.path.join(CONFIG_DIR, 'file_sync_receipts.sqlite3'), timeout=10) as db:
            db.execute('DELETE FROM cloudfs_stages WHERE key=?', (key,))
    except sqlite3.Error:
        return key
    return key


def _cloudfs_account_root(path):
    if not _cloudfs_mount_key(path):
        raise ValueError('非 CloudNAS 目标')
    return os.sep + os.path.join(*os.path.abspath(path).split(os.sep)[1:3])


def _publish_cloudfs_file(source, filename, destination_dir, handle_duplicate, client_115, *, remove_source=False):
    """Expose a local upload to organizers only after 115 confirms size and SHA1.

    Stable staging and a local journal survive restarts and downstream moves.
    An unconfirmed upload stays outside the watched destination and is never
    recopied merely because cloud metadata has not caught up.
    """
    _ensure_cloudfs_destination_ready(destination_dir)
    # CloudDrive may mount all accounts together or mount each account alone.
    # Stage inside the destination account, outside its watched inbox.
    account_root = _cloudfs_account_root(destination_dir)
    if client_115 is None and _cloudfs_mount_is_115(account_root):
        # 该实例未配置 115 Cookie（例如纯录播转发机），API 确认无从谈起。
        # 历史行为是硬抛错导致文件永远卡住在本地；改为告警并走挂载视图兜底，
        # 与 123云盘 / 光鸭云盘 等非 115 挂载同一条确认路径。
        log_message(
            f'⚠️ 未配置 115 Cookie，无法走 115 API 确认，改用挂载视图确认上传完成: {filename}',
            level='WARN',
        )
    destination = os.path.join(destination_dir, filename)
    key, state = _cloudfs_file_stage_state(source, destination)
    if state.get('published'):
        if remove_source:
            os.remove(source)
        return True
    before = os.stat(source)
    fingerprint = (before.st_size, before.st_mtime_ns)
    staging_root = os.path.join(account_root, _cloudfs_staging_dirname())
    stage_dir = _resolve_cloudfs_staging_entry(staging_root, 'file-' + key, key[:2])
    stage_file = os.path.join(stage_dir, os.path.basename(filename))
    if os.path.commonpath([stage_dir, os.path.abspath(destination_dir)]) == os.path.abspath(destination_dir):
        raise RuntimeError('上传暂存区位于整理目标内，请使用独立的待归档子目录')
    if state:
        # A journal row whose staged copy vanished (CloudDrive restart, mount
        # rebuild, manual cleanup) used to retry the cloud confirmation forever,
        # so the source file could never move.  Detect it and stage again.
        metadata = state.get('metadata') or {}
        try:
            expected_size = int(metadata.get('size') or 0)
        except (TypeError, ValueError):
            expected_size = 0
        try:
            staged_ok = os.path.isfile(stage_file) and (
                expected_size <= 0 or os.path.getsize(stage_file) == expected_size
            )
        except OSError:
            staged_ok = False
        if not staged_ok:
            log_message(f'♻️ 暂存副本已丢失或大小不符，重新写入上传暂存区: {filename}')
            _cloudfs_file_stage_state_clear(source, destination)
            state = {}
    if not state:
        final_path = resolve_destination_path(destination_dir, filename, handle_duplicate)
        if os.path.exists(final_path) and handle_duplicate == 'skip':
            return True
        _ensure_parent_dir(stage_file)
        # Reuse a complete staged copy left by a crash before the journal commit.
        verified, _, metadata = verify_file_integrity_with_metadata(source, stage_file) if os.path.isfile(stage_file) else (False, '', {})
        if not verified:
            log_message(f'📤 秒传未命中，写入监控范围外的上传暂存区: {filename}')
            digest = hashlib.sha1()
            with open(source, 'rb') as src, open(stage_file, 'wb') as dst:
                while True:
                    data = src.read(8 * 1024 * 1024)
                    if not data:
                        break
                    digest.update(data)
                    dst.write(data)
                dst.flush()
                os.fsync(dst.fileno())
            metadata = {'size': before.st_size, 'sha1': digest.hexdigest().upper()}
        after = os.stat(source)
        if (after.st_size, after.st_mtime_ns) != fingerprint:
            raise RuntimeError('暂存期间源文件变化，保留源文件，禁止发布到待归档')
        state = {'metadata': metadata, 'final_path': final_path}
        _cloudfs_file_stage_state(source, destination, state)
    confirmed, detail = _confirm_cloudfs_staging_persistence(
        client_115, account_root, stage_dir, {os.path.basename(stage_file): state['metadata']}
    )
    if not confirmed:
        log_message(f'⏳ 等待云端上传完成，暂不交给整理程序，下轮复用暂存文件: {filename}; {detail}')
        return False
    after = os.stat(source)
    if (after.st_size, after.st_mtime_ns) != fingerprint:
        raise RuntimeError('确认上传期间源文件变化，禁止发布旧文件')
    final_path = state['final_path']
    _ensure_parent_dir(final_path)
    if os.path.exists(final_path) and handle_duplicate != 'overwrite':
        raise RuntimeError(f'发布前目标已存在，保留已上传暂存文件: {final_path}')
    # Rename only; never fall back to another download/copy across mounts.
    os.rename(stage_file, final_path)
    _cloudfs_file_stage_state(source, destination, {**state, 'published': True})
    if remove_source:
        os.remove(source)
    _remove_empty_staging_dirs(staging_root, stage_dir)
    log_message(f'✅ 115 已确认大小和 SHA1，已移入待整理目录: {filename} -> {final_path}')
    return True


def copy_with_mid_check(filepath, filename, destination_dir, handle_duplicate, client_115, file_sha1, file_size, target, check_interval, chunk_size, group_recordings_by_prefix=False):
    target_path = resolve_destination_path(
        destination_dir,
        filename,
        handle_duplicate,
        group_recordings_by_prefix=group_recordings_by_prefix,
    )
    if os.path.exists(target_path) and handle_duplicate == "skip":
        log_message(f"⏭️  目标已存在，按重复策略跳过: {filename} -> {target_path}")
        return {"stopped": False, "target_path": target_path, "skipped": True}

    temp_path = _temporary_target_path(target_path)
    last_check = time.monotonic()
    mid_check_disabled = False

    try:
        _ensure_parent_dir(target_path)
        with open(filepath, 'rb') as src, open(temp_path, 'wb') as dst:
            while True:
                data = src.read(chunk_size)
                if not data:
                    break
                dst.write(data)

                now = time.monotonic()
                if not mid_check_disabled and now - last_check >= check_interval:
                    last_check = now
                    try:
                        check = client_115.check_file_exists(
                            file_sha1,
                            file_size,
                            filename,
                            target=target,
                            file_path=filepath
                        )
                    except Exception as e:
                        log_message(f"⚠️  复制中秒传检测失败，继续本地复制: {filename}\n原因: {e}", level="ERROR")
                        continue
                    if check.get('success') and check.get('can_transfer') and check.get('already_exists'):
                        log_message(f"⚡ 复制过程中检测到可秒传，停止本地复制: {filename}")
                        dst.close()
                        try:
                            os.remove(temp_path)
                        except Exception:
                            pass
                        return {"stopped": True, "check": check}
                    if _should_disable_mid_second_transfer_check(check):
                        reason = _format_second_transfer_failure(check)
                        log_message(
                            f"⚠️  复制中秒传检测提示 115 上传链路不可用，本次复制不再重复检查: {filename}\n原因: {reason}",
                            level="ERROR",
                        )
                        mid_check_disabled = True

        os.replace(temp_path, target_path)
        return {"stopped": False, "target_path": target_path}
    except Exception as e:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except Exception:
            pass
        raise e

def perform_local_action(filepath, filename, destination_dir, action_type, handle_duplicate, enable_mid_copy_check=False, client_115=None, file_sha1=None, file_size=None, target=None, check_interval=30, chunk_size=8 * 1024 * 1024, delete_source_after_transfer=False, extension_whitelist=None, group_recordings_by_prefix=False, sync_rename_rules=None, sync_min_file_size_bytes=0, sync_delete_small_files=False, sync_inherit_parent_name_for_alnum_single_file=False, atomic_directory_publish=False, extension_filter_mode="whitelist", persistence_timeout_seconds=_CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS, persistence_poll_seconds=_CLOUDFS_PERSISTENCE_CONFIRM_POLL_SECONDS):
    if not destination_dir:
        log_message(f"⚠️  未配置本地目标目录，跳过 {action_type} 操作: {filename}")
        return False
    mount_ready, mount_detail = _cloudfs_destination_status(destination_dir)
    if not mount_ready:
        log_message(
            f"⏸️ {mount_detail}",
            level="ERROR",
        )
        return False
    # Keyword routes may point at a directory that has not been created yet.
    # Create it before resolving the final file path; a failed mkdir still
    # leaves the source untouched and produces the usual actionable error.
    if not os.path.isdir(destination_dir):
        try:
            os.makedirs(destination_dir, exist_ok=True)
        except OSError as exc:
            log_message(
                f"❌ 目标目录不存在且自动创建失败，已取消{action_type}并保留源文件: {destination_dir}\n"
                f"原因: {exc}\n"
                f"提示：若在 Docker 中运行，请确认已将该路径正确挂载到容器。",
                level="ERROR"
            )
            return False
        if not os.path.isdir(destination_dir):
            log_message(
                f"❌ 自动创建目标目录后仍不可访问，已取消{action_type}并保留源文件: {destination_dir}\n"
                f"提示：若在 Docker 中运行，请确认已将该路径正确挂载到容器。",
                level="ERROR"
            )
            return False
    try:
        extension_whitelist = _normalize_extension_whitelist(extension_whitelist)
        incomplete_directory = bool(os.path.isdir(filepath) and _directory_has_incomplete_download(filepath))
        # A single-file source directory is flattened into the destination; retain
        # the directory level when there are multiple eligible files. Atomic
        # Huangguo publication deliberately bypasses this legacy flattening so
        # one-episode series still arrive as a complete directory transaction.
        if os.path.isdir(filepath) and not atomic_directory_publish:
            eligible_files = []
            for p, _rel in _iter_recursive_sync_files(filepath, extension_whitelist):
                if _file_meets_sync_size(p, {"sync_min_file_size_bytes": sync_min_file_size_bytes}):
                    eligible_files.append(p)
                elif sync_delete_small_files:
                    try:
                        os.remove(p)
                        log_message(f"🗑️ 已删除低于整理阈值的文件: {os.path.basename(p)}")
                    except OSError as exc:
                        log_message(f"⚠️ 删除低于整理阈值文件失败: {p}: {exc}", level="ERROR")
            # Do not flatten a mixed qBittorrent directory: flattening removes
            # the whole source directory and would delete its active temp file.
            if len(eligible_files) == 1 and not incomplete_directory:
                only_file = eligible_files[0]
                organized_name = _single_file_flatten_name(filepath, only_file, {
                    "sync_rename_rules": sync_rename_rules,
                    "sync_inherit_parent_name_for_alnum_single_file": sync_inherit_parent_name_for_alnum_single_file,
                })
                flattened = perform_local_action(
                    only_file, organized_name, destination_dir, action_type,
                    handle_duplicate, enable_mid_copy_check=enable_mid_copy_check,
                    client_115=client_115, file_sha1=file_sha1, file_size=file_size,
                    target=target, check_interval=check_interval, chunk_size=chunk_size,
                    delete_source_after_transfer=delete_source_after_transfer,
                    extension_whitelist=extension_whitelist,
                    # A directory containing one media file is intentionally
                    # flattened; do not recreate a prefix-group folder while
                    # moving the inner file.
                    group_recordings_by_prefix=False,
                    sync_rename_rules=sync_rename_rules,
                    sync_min_file_size_bytes=sync_min_file_size_bytes,
                    sync_delete_small_files=sync_delete_small_files,
                    sync_inherit_parent_name_for_alnum_single_file=sync_inherit_parent_name_for_alnum_single_file,
                )
                if flattened and os.path.exists(filepath):
                    shutil.rmtree(filepath)
                return flattened
            hash_directory_name = _directory_name_from_eligible_file(filepath, eligible_files, {
                "sync_rename_rules": sync_rename_rules,
            })
            if hash_directory_name:
                filename = hash_directory_name
                log_message(f"📁 哈希目录改名为目录内媒体名: {os.path.basename(filepath)} -> {filename}")
        copied_directory_items = []
        original_directory_names = {}
        atomic_source_removed = False
        group_this_file = bool(group_recordings_by_prefix and os.path.isfile(filepath))
        if os.path.isfile(filepath) and extension_whitelist and not _filename_matches_extension_whitelist(filename, extension_whitelist):
            debug_log(f"跳过非白名单后缀文件: {filename} (白名单: {_format_extension_whitelist(extension_whitelist)})")
            return False
        if os.path.isfile(filepath) and _cloudfs_mount_key(destination_dir) and not _cloudfs_mount_key(filepath):
            publish_dir = destination_dir
            if group_this_file:
                group_name = _recording_folder_name_from_filename(filename)
                if group_name:
                    publish_dir = os.path.join(publish_dir, _shorten_sync_name(group_name))
            return _publish_cloudfs_file(
                filepath, filename, publish_dir, handle_duplicate, client_115,
                remove_source=action_type in ('move', 'copy_and_delete') or delete_source_after_transfer,
            )
        # move 的本地回退同样是「复制+删源」，中途检测命中可提前止损，与 copy 等价。
        # 但同一文件系统内 move 是瞬时 rename（快速移动），无需中途检测，保持原路径。
        move_is_cross_device = False
        if action_type == "move" and os.path.isfile(filepath):
            try:
                move_is_cross_device = os.stat(filepath).st_dev != os.stat(destination_dir).st_dev
            except OSError:
                move_is_cross_device = False
        use_mid_check = (
            enable_mid_copy_check
            and client_115
            and file_sha1
            and file_size
            and target
            and (
                action_type in ("copy", "copy_and_delete")
                or (action_type == "move" and move_is_cross_device)
            )
        )
        mid_check_copy_used = False

        if atomic_directory_publish and os.path.isdir(filepath):
            atomic_result = _atomic_publish_directory(
                filepath,
                filename,
                destination_dir,
                handle_duplicate,
                extension_whitelist=extension_whitelist,
                extension_filter_mode=extension_filter_mode,
                sync_min_file_size_bytes=sync_min_file_size_bytes,
                remove_source=(
                    action_type == "move"
                    or action_type == "copy_and_delete"
                    or (action_type == "copy" and delete_source_after_transfer)
                ),
                client_115=client_115,
                persistence_timeout_seconds=persistence_timeout_seconds,
                persistence_poll_seconds=persistence_poll_seconds,
            )
            target_path = atomic_result.get("target_path")
            copied_directory_items = atomic_result.get("copied_items") or []
            original_directory_names = {
                os.path.join(target_path, _normalize_destination_relative_path(os.path.relpath(source, filepath))): os.path.basename(source)
                for source in copied_directory_items
            }
            atomic_source_removed = bool(
                atomic_result.get("source_removed")
                or (
                    atomic_result.get("copied_items")
                    and not os.path.exists(filepath)
                    and (
                        action_type == "move"
                        or action_type == "copy_and_delete"
                        or (action_type == "copy" and delete_source_after_transfer)
                    )
                )
            )
            if atomic_result.get("skipped"):
                return True
        elif use_mid_check:
            mid_check_copy_used = True
            result = copy_with_mid_check(
                filepath,
                filename,
                destination_dir,
                handle_duplicate,
                client_115,
                file_sha1,
                file_size,
                target,
                check_interval,
                chunk_size,
                group_recordings_by_prefix=group_this_file
            )
            if result.get("stopped"):
                log_message(f"✅ 已停止本地复制（检测到可秒传）: {filename}")
                if _complete_second_transfer_hit(
                    result.get("check"),
                    filepath,
                    filename,
                    action_type,
                    delete_source_after_transfer,
                    client_115,
                    target,
                    notify_path=os.path.join(destination_dir, filename),
                ):
                    return True
                log_message(f"⚠️  中途秒传命中但未能完成 115 入目标，回退到完整本地{action_type}: {filename}")
                return perform_local_action(
                    filepath,
                    filename,
                    destination_dir,
                    action_type,
                    handle_duplicate,
                    enable_mid_copy_check=False,
                    client_115=client_115,
                    file_sha1=file_sha1,
                    file_size=file_size,
                    target=target,
                    check_interval=check_interval,
                    chunk_size=chunk_size,
                    delete_source_after_transfer=delete_source_after_transfer,
                    extension_whitelist=extension_whitelist,
                    group_recordings_by_prefix=group_recordings_by_prefix
                )
            if result.get("skipped"):
                return True
            target_path = result.get("target_path")
        else:
            target_path = resolve_destination_path(
                destination_dir,
                filename,
                handle_duplicate,
                group_recordings_by_prefix=group_this_file,
            )
            if os.path.exists(target_path) and handle_duplicate == "skip":
                log_message(f"⏭️  目标已存在，按重复策略跳过: {filename} -> {target_path}")
                return True

            # 目标是光鸭云盘挂载时，优先尝试 GCID 秒传（云端已有相同文件则免上传）。
            # overwrite 且目标已存在时无法经 API 替换云端文件，保持本地覆盖语义。
            if not os.path.isdir(filepath) and not (
                handle_duplicate == "overwrite" and os.path.exists(target_path)
            ):
                if _try_guangya_flash_sync(
                    filepath,
                    target_path,
                    action_type,
                    delete_source_after_transfer=delete_source_after_transfer,
                ):
                    return True

            if action_type == "move":
                if os.path.isdir(filepath):
                    if os.path.exists(target_path) and handle_duplicate == "overwrite":
                        shutil.rmtree(target_path) if os.path.isdir(target_path) else os.remove(target_path)
                    if (
                        extension_whitelist
                        or _directory_has_long_names(filepath)
                        or _directory_has_incomplete_download(filepath)
                    ):
                        moved_items = _move_directory_with_extension_whitelist(
                            filepath,
                            target_path,
                            extension_whitelist,
                            overwrite=(handle_duplicate == "overwrite"),
                            sync_min_file_size_bytes=sync_min_file_size_bytes,
                            sync_delete_small_files=sync_delete_small_files,
                        )
                        original_directory_names = {target: os.path.basename(source) for source, target, _relative in moved_items}
                    else:
                        shutil.move(filepath, target_path)
                        if not os.path.exists(target_path):
                            raise Exception(f"移动完成但目标目录不存在: {target_path}")
                        if os.path.exists(filepath):
                            raise Exception(f"源目录仍然存在，移动可能未完成: {filepath}")
                else:
                    _move_file_for_sync(
                        filepath,
                        target_path,
                        overwrite=(handle_duplicate == "overwrite"),
                        display_name=filename,
                    )
            else:
                if os.path.isdir(filepath):
                    if os.path.exists(target_path) and handle_duplicate == "overwrite":
                        shutil.rmtree(target_path) if os.path.isdir(target_path) else os.remove(target_path)
                    if (
                        extension_whitelist
                        or _directory_has_long_names(filepath)
                        or _directory_has_incomplete_download(filepath)
                    ):
                        copied_directory_items = _copy_directory_with_extension_whitelist(
                            filepath,
                            target_path,
                            extension_whitelist,
                        )
                        original_directory_names = {target: os.path.basename(source) for source, target, _relative in copied_directory_items}
                    else:
                        shutil.copytree(filepath, target_path)
                else:
                    _copy_file_for_sync(filepath, target_path, overwrite=(handle_duplicate == "overwrite"))
                # 验证复制是否成功
                if not os.path.exists(target_path):
                    raise Exception(f"复制完成但目标文件不存在: {target_path}")

        if os.path.isdir(target_path):
            renamed = _organize_directory_filenames(target_path, sync_rename_rules, handle_duplicate, original_directory_names)
            if copied_directory_items and not atomic_directory_publish:
                copied_directory_items = [
                    (source, renamed.get(target, target), relative)
                    for source, target, relative in copied_directory_items
                ]

        # 核心逻辑：如果是 'copy_and_delete' 或者是 'copy' 且配置了“删除源文件”，则执行删除
        # move 经中途秒传检测路径时是「复制+删源」，同样需要在复制完成后删除源文件
        should_delete = (
            (action_type == "copy_and_delete")
            or (action_type == "copy" and delete_source_after_transfer)
            or (action_type == "move" and mid_check_copy_used)
        )
        if (
            should_delete
            and os.path.exists(filepath)
            and not atomic_source_removed
            and not (atomic_directory_publish and copied_directory_items)
        ):
            if os.path.isdir(filepath) and copied_directory_items:
                _delete_copied_directory_sources(filepath, copied_directory_items)
                log_message(f"🗑️  已根据后缀白名单删除源目录中 {len(copied_directory_items)} 个文件: {filename}")
            elif os.path.isfile(filepath):
                verified, detail = verify_file_integrity(
                    filepath,
                    target_path,
                    attempts=_POST_COPY_VERIFY_ATTEMPTS,
                    retry_delay=_POST_COPY_VERIFY_RETRY_DELAY_SECONDS,
                )
                if not verified:
                    raise Exception(f"删除源文件前校验失败，已取消删除: {detail}")
                log_message(f"✅ 删除前校验通过（大小+SHA1）: {filename} | {detail}")
                os.remove(filepath)
                log_message(f"🗑️  已根据策略 ( {action_type} ) 成功删除源文件: {filename}")
            else:
                is_dir_now = os.path.isdir(filepath)
                if is_dir_now:
                    shutil.rmtree(filepath)
                else:
                    os.remove(filepath)
                log_message(f"🗑️  已根据策略 ( {action_type} ) 成功删除源{'目录' if is_dir_now else '文件'}: {filename}")

        log_message(f"✅ 本地{('移动' if action_type == 'move' else '复制')}成功: {filename} -> {target_path}")
        return True
    except Exception as e:
        log_message(f"❌ 本地{action_type}失败: {filename}\n原因: {e}\n源路径: {filepath}\n目标路径: {target_path if 'target_path' in locals() else '未定义'}", level="ERROR")
        return False


def _cleanup_completed_source_subdir(filepath, task, is_dir):
    source_root = os.path.abspath(str(task.get("source_dir") or ""))
    candidate_dir = os.path.abspath(filepath if is_dir else os.path.dirname(filepath))
    if (
        not source_root
        or candidate_dir == source_root
        or not candidate_dir.startswith(source_root + os.sep)
        or not os.path.isdir(candidate_dir)
    ):
        return

    # A successful move should never leave an empty source directory behind.
    # The explicit option below additionally allows pruning directories that
    # only contain filtered/non-eligible files.
    if not task.get("sync_remove_empty_subdirs", False):
        try:
            if not any(os.scandir(candidate_dir)):
                os.rmdir(candidate_dir)
                log_message(f"🗑️ 转移完成后已删除空源子文件夹: {candidate_dir}")
        except OSError:
            pass
        return

    extensions = _normalize_extension_whitelist(
        task.get("extension_whitelist", task.get("allowed_extensions", []))
    )
    filter_mode = str(task.get("extension_filter_mode") or "whitelist").lower()
    for root, _dirs, files in os.walk(candidate_dir):
        for name in files:
            matched = _filename_matches_extension_whitelist(name, extensions) if extensions else True
            allowed = not matched if filter_mode == "blacklist" and extensions else matched
            if allowed and _file_meets_sync_size(os.path.join(root, name), task):
                log_message(f"⏳ 源子目录仍有待整理文件，暂不删除: {candidate_dir}")
                return

    try:
        shutil.rmtree(candidate_dir)
        log_message(f"🗑️ 整理完成后已删除源子文件夹: {candidate_dir}")
    except OSError as exc:
        log_message(f"⚠️ 删除源子文件夹失败: {candidate_dir}: {exc}", level="ERROR")


def _directory_has_eligible_sync_file(directory_path, task):
    extensions = _normalize_extension_whitelist(
        task.get("extension_whitelist", task.get("allowed_extensions", []))
    )
    filter_mode = str(task.get("extension_filter_mode") or "whitelist").lower()
    for root, _dirs, files in os.walk(directory_path):
        for name in files:
            if _is_incomplete_download_name(name):
                continue
            matched = _filename_matches_extension_whitelist(name, extensions) if extensions else True
            allowed = not matched if filter_mode == "blacklist" and extensions else matched
            if allowed and _file_meets_sync_size(os.path.join(root, name), task):
                return True
    return False


def _directory_has_any_sync_file(directory_path):
    """Return whether a directory contains files pending remote inspection."""
    try:
        for root, _dirs, files in os.walk(directory_path):
            if any(not _is_incomplete_download_name(name) for name in files):
                return True
    except OSError:
        return False
    return False


def cleanup_empty_remote_dirs_for_task(client, source_cid, task, limit=1150):
    """Delete remote child directory trees containing no task-eligible files."""
    cid = str(source_cid or '').strip()
    if cid.startswith('U_'):
        cid = cid.split('_')[-1]
    if not cid or cid == '0':
        return {'success': False, 'message': '拒绝清理根目录或空 CID'}
    safe_limit = max(1, min(1150, int(limit or 1150)))
    scanned = 0
    deleted = 0

    extensions = _normalize_extension_whitelist(task.get('extension_whitelist', task.get('allowed_extensions', [])))
    mode = task.get('extension_filter_mode', 'whitelist')

    def list_all(parent):
        entries = []
        offset = 0
        while True:
            result = client.list_folder_items(parent, offset=offset, limit=safe_limit)
            if not result.get('success'):
                raise RuntimeError(result.get('message') or '读取源目录失败')
            page = result.get('items') or []
            entries.extend(page)
            if len(page) < safe_limit:
                return entries
            offset += len(page)

    def walk(parent):
        nonlocal scanned
        items = list_all(parent)
        scanned += len(items)
        has_pending = False
        deletable = []
        for item in items:
            if not item.get('is_dir'):
                name = str(item.get('name') or '')
                if _is_incomplete_download_name(name):
                    continue
                if extensions and not _filename_passes_extension_filter(name, extensions, mode):
                    continue
                try:
                    if int(item.get('size') or 0) < int(task.get('sync_min_file_size_bytes') or 0):
                        continue
                except (TypeError, ValueError):
                    pass
                has_pending = True
                continue
            child = str(item.get('id') or '').strip()
            if not child:
                continue
            child_pending, child_deletable = walk(child)
            if child_pending:
                has_pending = True
                deletable.extend(child_deletable)
            else:
                deletable.append(child)
        return has_pending, deletable

    _has_pending, candidates = walk(cid)
    if candidates:
        deleted_result = client.delete_items(candidates)
        if not deleted_result.get('success'):
            raise RuntimeError(deleted_result.get('message') or '删除空目录失败')
        deleted = len(candidates)
    return {'success': True, 'message': f'一次性清理完成：扫描 {scanned} 项，删除 {deleted} 个远端空目录', 'scanned': scanned, 'deleted_count': deleted}


def _sync_keyword_destination(filename, destination_dir, rules):
    name = str(filename or "").casefold()
    for rule in rules if isinstance(rules, list) else []:
        if not isinstance(rule, dict):
            continue
        keyword = str(rule.get("keyword") or "").strip()
        target_dir = str(rule.get("destination") or "").strip()
        alternatives = [part.strip() for part in re.split(r"[|｜]", keyword) if part.strip()]
        matched = next((part for part in alternatives if part.casefold() in name), "")
        if not matched or not target_dir:
            continue
        if not os.path.isabs(target_dir):
            target_dir = os.path.join(destination_dir, target_dir)
        return os.path.abspath(target_dir), matched
    return destination_dir, ""


def _extract_rar_in_place(filepath):
    """Extract a stable RAR beside itself, then remove it only on success."""
    if not _RAR_EXTRACT_SEMAPHORE.acquire(blocking=False):
        log_message(f"⏳ 已有 RAR 正在解压，排队等待: {os.path.basename(filepath)}")
        _RAR_EXTRACT_SEMAPHORE.acquire()
    try:
        return _extract_rar_in_place_locked(filepath)
    finally:
        _RAR_EXTRACT_SEMAPHORE.release()


def _extract_rar_in_place_locked(filepath):
    """Run one extraction while the process-wide RAR slot is held."""
    parent = os.path.dirname(filepath)
    archive_name = os.path.basename(filepath)
    try:
        _ensure_cloudfs_destination_ready(parent)
    except CloudFSMountUnavailable as exc:
        log_message(f"⏸️ RAR 输出目标挂载不可用，已保留压缩包: {archive_name}\n原因: {exc}", level="ERROR")
        return False
    # Keep growing extraction outputs off the CloudFS mount. CloudDrive2
    # observes hidden directories too and otherwise starts uploading partial
    # media before 7z has finished writing it.
    temp_dir = tempfile.mkdtemp(prefix="tg-file-monitor-rar-")
    try:
        result = subprocess.run(
            ["7z", "x", "-y", f"-o{temp_dir}", filepath],
            capture_output=True, text=True, timeout=3600,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "7z 解压失败").strip()[-500:]
            log_message(f"❌ RAR 解压失败，已保留压缩包: {archive_name}\n原因: {detail}", level="ERROR")
            return False
        extracted = list(os.scandir(temp_dir))
        if not extracted:
            log_message(f"❌ RAR 解压结果为空，已保留压缩包: {archive_name}", level="ERROR")
            return False
        for entry in extracted:
            target = resolve_destination_path(parent, entry.name, "rename")
            shutil.move(entry.path, target)
        os.remove(filepath)
        log_message(f"✅ RAR 已解压到当前目录并删除压缩包: {archive_name}")
        return True
    except Exception as exc:
        log_message(f"❌ RAR 解压异常，已保留压缩包: {archive_name}\n原因: {exc}", level="ERROR")
        return False
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _extract_rars_in_directory(directory_path):
    """Extract stable RAR archives nested in a download directory."""
    extracted_any = False
    for root, _dirs, files in os.walk(directory_path):
        for name in files:
            if not name.lower().endswith('.rar'):
                continue
            archive = os.path.join(root, name)
            if _extract_rar_in_place(archive):
                extracted_any = True
    return extracted_any


def _directory_has_rar(directory_path):
    for root, _dirs, files in os.walk(directory_path):
        if any(name.lower().endswith('.rar') for name in files):
            return True
    return False


def _sync_keyword_destination_for_item(filepath, filename, destination_dir, task):
    """Route directories by an eligible contained filename when needed."""
    routed, keyword = _sync_keyword_destination(filename, destination_dir, task.get("sync_keyword_routes"))
    if keyword or not os.path.isdir(filepath):
        return routed, keyword
    extension_whitelist = _normalize_extension_whitelist(
        task.get("extension_whitelist", task.get("allowed_extensions", []))
    )
    filter_mode = str(task.get("extension_filter_mode") or "whitelist").lower()
    for root, _dirs, files in os.walk(filepath):
        for name in files:
            matched = _filename_matches_extension_whitelist(name, extension_whitelist) if extension_whitelist else True
            allowed = not matched if filter_mode == "blacklist" and extension_whitelist else matched
            if not allowed or not _file_meets_sync_size(os.path.join(root, name), task):
                continue
            routed, keyword = _sync_keyword_destination(
                _organized_filename(name, task, shorten=False), destination_dir, task.get("sync_keyword_routes")
            )
            if keyword:
                return routed, keyword
    return destination_dir, ""


def _find_source_file_meta_via_api(filepath, task):
    """Locate the source file through the 115 API and return its metadata.

    When the task carries ``source_client_115`` + ``source_cid`` the source
    tree lives on a 115 account we can query.  Walking the API instead of
    hashing the mounted file avoids reading the whole file through CloudFS
    (which shows up as a CD2 "download task") before the second transfer.
    Returns ``None`` whenever the API path cannot confirm the file, so the
    caller falls back to the mounted-file SHA1.
    """
    source_client = task.get("source_client_115")
    source_cid = str(task.get("source_cid") or "").strip()
    source_dir = str(task.get("source_dir") or "").strip()
    if not source_client or not source_cid or not source_dir:
        return None
    # fs_files 被 115 风控（405）冷却期内，不走 API 目录读取，回退本地 SHA1。
    cooling = getattr(source_client, "fs_files_cooling_down", None)
    if callable(cooling) and cooling():
        return None
    try:
        rel = os.path.relpath(filepath, source_dir)
    except ValueError:
        return None
    if not rel or rel.startswith("..") or rel == os.curdir:
        return None
    parts = [part for part in rel.split(os.sep) if part and part != os.curdir]
    if not parts:
        return None
    try:
        cid = source_cid
        for part in parts[:-1]:
            listing = source_client.list_folder_items(cid, limit=1150)
            items = listing.get("items") or []
            nxt = next(
                (
                    item
                    for item in items
                    if item.get("is_dir") and _remote_name_key(item.get("name")) == _remote_name_key(part)
                ),
                None,
            )
            if not nxt:
                return None
            cid = nxt["id"]
        listing = source_client.list_folder_items(cid, limit=1150)
        items = listing.get("items") or []
        meta = next(
            (
                item
                for item in items
                if not item.get("is_dir") and _remote_name_key(item.get("name")) == _remote_name_key(parts[-1])
            ),
            None,
        )
        if meta and meta.get("sha1") and meta.get("size"):
            return meta
    except Exception:
        return None
    return None


def process_stable_item(filepath, filename, destination_dir, action_type, handle_duplicate, task, is_file, is_dir, current_state, client_115, last_check):
    incomplete_directory = bool(is_dir and _directory_has_incomplete_download(filepath))
    if incomplete_directory and (
        _uses_atomic_recursive_directory_publish(task)
        or not _directory_has_complete_media_file(filepath)
    ):
        log_message(f"⏳ 目录仍有下载未完成或占用标记，暂不整理: {filename}")
        return {"success": False, "incomplete_download": True, "retry_after": time.monotonic() + 60}
    if is_file and task.get("sync_extract_rar", False) and filename.lower().endswith(".rar"):
        success = _extract_rar_in_place(filepath)
        return {"success": success, "archive_extracted": success}
    if is_dir and task.get("sync_extract_rar", False):
        if _extract_rars_in_directory(filepath):
            # Let the next stable scan organize the newly extracted media.
            return {"success": True, "archive_extracted": True}
    extension_whitelist = _normalize_extension_whitelist(task.get("extension_whitelist", task.get("allowed_extensions", [])))
    sync_min_file_size_bytes = task.get("sync_min_file_size_bytes", 0)
    sync_delete_small_files = bool(task.get("sync_delete_small_files", False))
    if (
        is_dir
        and task.get("sync_remove_empty_subdirs", False)
        and not _directory_has_eligible_sync_file(filepath, task)
        and not (
            task.get("enable_second_transfer", False)
            and _directory_has_any_sync_file(filepath)
        )
    ):
        _cleanup_completed_source_subdir(filepath, task, True)
        removed = not os.path.exists(filepath)
        if not removed:
            log_message(f"⚠️ 无待整理文件，但源子目录仍存在，下轮继续清理: {filepath}", level="ERROR")
        return {"success": removed, "filtered": True, "cleanup_only": True}
    if is_file and extension_whitelist:
        matched = _filename_matches_extension_whitelist(os.path.basename(filepath), extension_whitelist)
        if (str(task.get("extension_filter_mode") or "whitelist").lower() == "blacklist" and matched) or (str(task.get("extension_filter_mode") or "whitelist").lower() != "blacklist" and not matched):
            return {"success": True, "filtered": True}
    if is_file and not _file_meets_sync_size(filepath, task):
        if task.get("sync_delete_small_files", False) and not task.get("enable_second_transfer", False):
            try:
                os.remove(filepath)
                log_message(f"🗑️ 已删除低于整理阈值的文件: {filename}")
                return {"success": True, "filtered": True}
            except OSError as exc:
                log_message(f"⚠️ 删除低于阈值文件失败: {filename}: {exc}", level="ERROR")
        else:
            log_message(f"⏭️ 跳过低于整理阈值的文件: {filename}")
        return {"success": True, "filtered": True}
    recursive_file_sync = _is_recursive_file_sync_task(task)
    atomic_directory_publish = bool(
        recursive_file_sync
        and is_dir
        and _uses_atomic_recursive_directory_publish(task)
    )
    # Normalize the name before routing so routes can match generated names.
    # Recursive scans pass a relative path; retain its parent directories.
    filename = (
        _organized_relative_path(filename, task, shorten=False)
        if recursive_file_sync
        else _organized_filename(filename, task, shorten=False)
    )
    destination_dir, matched_keyword = _sync_keyword_destination_for_item(
        filepath, filename, destination_dir, task
    )
    if matched_keyword:
        log_message(f"📂 文件命中关键词「{matched_keyword}」，路由到: {destination_dir}")
    unshortened_filename = filename
    filename = _normalize_destination_relative_path(filename)
    mount_ready, mount_detail = _cloudfs_destination_status(destination_dir)
    if not mount_ready:
        log_message(f"⏸️ {mount_detail}", level="ERROR")
        return {
            "success": False,
            "mount_unavailable": True,
            "retry_after": time.monotonic() + 60,
        }
    enable_mid_copy_check = task.get("enable_mid_copy_check", False)
    mid_copy_check_interval = task.get("mid_copy_check_interval", 30)
    mid_copy_chunk_size = task.get("mid_copy_chunk_size", 8 * 1024 * 1024)
    persistence_timeout_seconds = task.get(
        "cloudfs_persistence_confirm_timeout_seconds",
        task.get(
            "cloudfs_persistence_timeout_seconds",
            _CLOUDFS_PERSISTENCE_CONFIRM_TIMEOUT_SECONDS,
        ),
    )
    persistence_poll_seconds = task.get(
        "cloudfs_persistence_confirm_poll_seconds",
        task.get(
            "cloudfs_persistence_poll_seconds",
            _CLOUDFS_PERSISTENCE_CONFIRM_POLL_SECONDS,
        ),
    )
    extension_whitelist = _normalize_extension_whitelist(
        task.get("extension_whitelist", task.get("allowed_extensions", []))
    )
    group_recordings_by_prefix = bool(task.get("group_recordings_by_prefix", False))
    if recursive_file_sync:
        group_recordings_by_prefix = False
    elif is_file and group_recordings_by_prefix:
        # Extract the recording timestamp before shortening can remove it.
        recording_folder = _recording_folder_name_from_filename(unshortened_filename)
        if recording_folder:
            destination_dir = os.path.join(destination_dir, _shorten_sync_name(recording_folder))
            group_recordings_by_prefix = False

    enable_second_transfer = task.get('enable_second_transfer', True)
    if recursive_file_sync:
        enable_second_transfer = False
    target_cid = (task.get('target_cid') or '').strip()
    target = f"U_1_{target_cid}" if target_cid else task.get('target', 'U_1_0')

    # For cross-account 115 mounts, use the server-side second-transfer path
    # below before attempting a filesystem move. A plain rename/copy between
    # CloudFS mounts cannot perform a 115 cross-account transfer and may fail
    # with ENOTRECOVERABLE (Errno 131).
    if action_type == "move" and not (client_115 and enable_second_transfer):
        log_message(f"移动优先使用文件系统 rename；同一 CloudDrive 挂载失败时禁止回退下载: {filename}")
        success = perform_local_action(
            filepath,
            filename,
            destination_dir,
            action_type,
            handle_duplicate,
            enable_mid_copy_check=False,
            client_115=client_115,
            extension_whitelist=extension_whitelist,
            group_recordings_by_prefix=group_recordings_by_prefix,
            sync_rename_rules=task.get("sync_rename_rules"),
            sync_min_file_size_bytes=sync_min_file_size_bytes,
            sync_delete_small_files=sync_delete_small_files,
            sync_inherit_parent_name_for_alnum_single_file=task.get(
                "sync_inherit_parent_name_for_alnum_single_file", False
            ),
            atomic_directory_publish=atomic_directory_publish,
            extension_filter_mode=task.get("extension_filter_mode", "whitelist"),
            persistence_timeout_seconds=persistence_timeout_seconds,
            persistence_poll_seconds=persistence_poll_seconds,
        )
        if success:
            _cleanup_completed_source_subdir(filepath, task, is_dir)
        result = {"success": success, "filesystem_move": success}
        if not success and _cloudfs_mount_key(destination_dir):
            result["retry_after"] = time.monotonic() + 60
        return result

    if is_dir and client_115 and enable_second_transfer:
        target_cid = target_cid or "0"
        return _process_directory_with_second_transfer(
            filepath,
            filename,
            destination_dir,
            action_type,
            handle_duplicate,
            task,
            client_115,
            target_cid,
            extension_whitelist,
            task.get("source_client_115"),
            str(task.get("source_cid") or "").strip(),
        )

    if is_dir or not client_115 or not enable_second_transfer:
        if recursive_file_sync:
            reason = "递归增量同步保持目录层级，跳过秒传"
        else:
            reason = "目录跳过秒传" if is_dir else "秒传被禁用 or 未配置"
        log_message(f"{reason}，执行本地 {action_type} 操作: {filename}")
        success = perform_local_action(
            filepath,
            filename,
            destination_dir,
            action_type,
            handle_duplicate,
            enable_mid_copy_check=enable_mid_copy_check if not is_dir else False,
            client_115=client_115,
            file_sha1=None,
            file_size=current_state['size'] if is_file else 0,
            target=None,
            check_interval=mid_copy_check_interval,
            chunk_size=mid_copy_chunk_size,
            delete_source_after_transfer=task.get('delete_source_after_transfer', False),
            extension_whitelist=extension_whitelist,
            group_recordings_by_prefix=group_recordings_by_prefix,
            sync_rename_rules=task.get("sync_rename_rules"),
            sync_inherit_parent_name_for_alnum_single_file=task.get(
                "sync_inherit_parent_name_for_alnum_single_file", False
            ),
            atomic_directory_publish=atomic_directory_publish,
            extension_filter_mode=task.get("extension_filter_mode", "whitelist"),
            persistence_timeout_seconds=persistence_timeout_seconds,
            persistence_poll_seconds=persistence_poll_seconds,
        )
        if success:
            _cleanup_completed_source_subdir(filepath, task, is_dir)
        result = {"success": success}
        if not success and _cloudfs_mount_key(destination_dir):
            result["retry_after"] = time.monotonic() + 60
        return result

    try:
        cooldown = task.get('second_transfer_cooldown', 300)
        now_check = time.monotonic()

        if now_check - float(last_check or 0.0) < cooldown:
            remaining = int(cooldown - (now_check - float(last_check or 0.0)))
            debug_log(f"⏰ 秒传冷却中（剩余{remaining}秒），等待: {filename}")
            return {"success": False, "cooldown": True}

        debug_log(f"🔍 检查秒传: {filename}")
        api_meta = _find_source_file_meta_via_api(filepath, task) if is_file else None
        if api_meta:
            debug_log(f"源账号 API 元数据命中，跳过本地 SHA1 计算: {filename}")
            sha1 = api_meta["sha1"]
            file_size = int(api_meta.get("size") or 0)
            source_client_for_range = task.get("source_client_115")
            pickcode = api_meta.get("pickcode")
            range_reader = (
                (lambda sign_check, _pc=pickcode, _sc=source_client_for_range: _sc.read_remote_range(_pc, sign_check))
                if pickcode and source_client_for_range
                else None
            )
            check = client_115.check_file_exists(
                api_meta["sha1"],
                file_size,
                filename,
                target=target,
                file_path=None,
                range_reader=range_reader,
            )
        else:
            debug_log(f"计算 SHA1: {filename}")
            sha1 = compute_sha1(filepath)
            file_size = current_state.get('size', 0) if is_file else 0
            check = client_115.check_file_exists(
                sha1,
                file_size,
                filename,
                target=target,
                file_path=filepath,
            )
        debug_log(f"秒传检查结果: {check}")

        if check.get('success') and check.get('can_transfer') and check.get('already_exists'):
            delete_source_after_transfer = task.get('delete_source_after_transfer', False)
            if _complete_second_transfer_hit(
                check,
                filepath,
                filename,
                action_type,
                delete_source_after_transfer,
                client_115,
                target,
            ):
                _cleanup_completed_source_subdir(filepath, task, is_dir)
                return {"success": True, "last_check": now_check}

            log_message(f"⚠️  秒传命中但未能完成 115 目标目录同步，改为执行本地 {action_type}: {filename}")
            success = perform_local_action(
                filepath,
                filename,
                destination_dir,
                action_type,
                handle_duplicate,
                enable_mid_copy_check=False,
                client_115=client_115,
                file_sha1=sha1,
                file_size=file_size,
                target=target,
                check_interval=mid_copy_check_interval,
                chunk_size=mid_copy_chunk_size,
                delete_source_after_transfer=delete_source_after_transfer,
                extension_whitelist=extension_whitelist,
                group_recordings_by_prefix=group_recordings_by_prefix,
            )
            if success:
                _cleanup_completed_source_subdir(filepath, task, is_dir)
            return {"success": success, "last_check": now_check}

        check_error = _format_second_transfer_failure(check)
        disable_mid_check = _should_disable_mid_second_transfer_check(check)
        api_transfer_failure = any(
            marker in str(check_error or "").lower()
            for marker in ("目录不存在", "upload_init", "初始化上传", "源账号 api", "metadata", "sign_check", "二次校验")
        )
        if api_transfer_failure or not check.get("need_upload"):
            log_message(
                f"⚠️ 115 秒传链路失败，跳过 CloudFS 跨挂载回退并保留源文件: {filename}; "
                f"{check_error or '等待下次重试'}",
                level="ERROR",
            )
            return {"success": False, "last_check": now_check, "retry_after": time.monotonic() + 60}
        if check.get('need_upload'):
            log_message(f"⚠️  秒传未命中，执行本地 {action_type} 操作: {filename}")
        elif check_error:
            log_message(f"⚠️  秒传检查失败，执行本地 {action_type} 操作: {filename}\n原因: {check_error}")
        else:
            log_message(f"⚠️  秒传未完成，执行本地 {action_type} 操作: {filename}")

        success = perform_local_action(
            filepath,
            filename,
            destination_dir,
            action_type,
            handle_duplicate,
            enable_mid_copy_check=(enable_mid_copy_check and not disable_mid_check),
            client_115=client_115,
            file_sha1=sha1,
            file_size=file_size,
            target=target,
            check_interval=mid_copy_check_interval,
            chunk_size=mid_copy_chunk_size,
            delete_source_after_transfer=task.get('delete_source_after_transfer', False),
            extension_whitelist=extension_whitelist,
            group_recordings_by_prefix=group_recordings_by_prefix,
        )
        return {"success": success, "last_check": now_check}
    except Exception as e:
        log_message(f"秒传检查异常，保留源文件: {e}")
        return {"success": False}


def get_directory_state(directory_path, extension_whitelist=None):
    """递归获取目录状态（最近修改时间、文件数、总大小）用于稳定性判断。"""
    try:
        extension_whitelist = _normalize_extension_whitelist(extension_whitelist)
        latest_mtime = os.path.getmtime(directory_path)
        file_count = 0
        total_size = 0

        for root, dirs, files in os.walk(directory_path):
            for file in files:
                if _is_incomplete_download_name(file):
                    continue
                if extension_whitelist and not _filename_matches_extension_whitelist(file, extension_whitelist):
                    continue
                file_path = os.path.join(root, file)
                try:
                    stat = os.stat(file_path)
                    file_count += 1
                    total_size += stat.st_size
                    if stat.st_mtime > latest_mtime:
                        latest_mtime = stat.st_mtime
                except Exception:
                    pass

        return {
            "mtime": latest_mtime,
            "file_count": file_count,
            "total_size": total_size
        }
    except Exception:
        return {
            "mtime": time.time(),
            "file_count": 0,
            "total_size": 0
        }


def _initial_monitor_time(current_state, now_mono, stable_seconds):
    """Preserve the real age of items found when monitoring starts.

    The monitor's in-memory state is recreated whenever the process starts.
    Using the process start time for an already-existing file makes the
    backlog wait a full stability interval and, in practice, can leave files
    behind when the monitor is restarted or stopped again.  Use the file or
    directory mtime to carry its age into the monotonic stability timer while
    still waiting for items written shortly before startup.
    """
    try:
        threshold = max(0.0, float(stable_seconds or 0))
    except (TypeError, ValueError):
        threshold = 0.0
    try:
        mtime = float((current_state or {}).get("mtime") or 0.0)
        age = max(0.0, time.time() - mtime)
    except (TypeError, ValueError, OverflowError):
        age = 0.0
    return float(now_mono) - min(age, threshold)

def _pop_file_states_for_path(states, filepath):
    """Drop every per-task state entry recorded for a source path.

    monitored_file_states keys are (task_scope, filepath) so tasks sharing a
    source directory keep independent stability/completion state; cleanup must
    therefore remove all matching keys, not just one.
    """
    for key in [k for k in states if k[1] == filepath]:
        states.pop(key, None)


def monitor_files():
    global _RAR_EXTRACT_SEMAPHORE
    log_message("文件监控程序已启动。")
    log_message(f"DEBUG 模式: {'[开启]' if DEBUG_MODE else '[关闭]'}")
    monitored_file_states = {}
    last_reported_task_count = None
    last_115_cleanup_run_mono = 0.0
    last_115_cleanup_signature = None
    last_115_cleanup_skip_key = None
    last_115_jav_rename_run_mono = 0.0
    last_115_jav_rename_signature = None
    last_115_jav_rename_skip_key = None
    
    # 115 客户端（如果配置中提供 cookie 会初始化）
    client_115 = None
    task_clients_by_cookie = {}
    client_115_lock = threading.Lock()
    transfer_executor = None
    transfer_executor_workers = 0
    local_executor = None
    local_executor_workers = 0
    rar_extract_workers = 0
    pending_transfers = {}
    active_transfer_paths = set()
    # Stale staging entries used to pile up until CloudDrive could no longer
    # list the directory and every caller wedged inside the mount.  Reclaim
    # them from a background thread so a slow mount never blocks this loop.
    _start_cloudfs_staging_reclaim_thread()
    # Recursive CloudFS scans run independently from the scheduler.  A single
    # FUSE readdir may block for minutes; keeping one scanner per recursive
    # task prevents it from starving the other tasks and the transfer workers.
    recursive_scan_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="file-scan")
    recursive_scan_states = {}
    recursive_monitored_paths = set()

    while True:
        config = load_config()
        max_workers = _resolve_file_monitor_max_workers(config)
        local_workers = max(1, min(int(config.get("file_monitor_local_workers", 2) or 2), 4))
        configured_rar_workers = _resolve_rar_max_workers(config)
        if configured_rar_workers != rar_extract_workers and not pending_transfers:
            _RAR_EXTRACT_SEMAPHORE = threading.BoundedSemaphore(configured_rar_workers)
            rar_extract_workers = configured_rar_workers
            debug_log(f"RAR 解压并行任务数: {rar_extract_workers}")
        if transfer_executor is None or (max_workers != transfer_executor_workers and not pending_transfers):
            if transfer_executor is not None:
                transfer_executor.shutdown(wait=False)
            transfer_executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="file-sync")
            transfer_executor_workers = max_workers
            debug_log(f"文件同步并行任务数: {transfer_executor_workers}")
        if local_executor is None or (local_workers != local_executor_workers and not pending_transfers):
            if local_executor is not None:
                local_executor.shutdown(wait=False)
            local_executor = ThreadPoolExecutor(max_workers=local_workers, thread_name_prefix="file-local")
            local_executor_workers = local_workers

        for future, info in list(pending_transfers.items()):
            if not future.done():
                continue
            pending_transfers.pop(future, None)
            filepath = info.get("filepath")
            active_transfer_paths.discard(filepath)
            try:
                result = future.result() or {}
            except Exception as e:
                log_message(f"❌ 文件同步任务异常: {info.get('filename') or filepath}\n原因: {e}\n{traceback.format_exc()}", level="ERROR")
                result = {"success": False}

            state_key = info.get("state_key")
            state = monitored_file_states.get(state_key)
            if result.get("success"):
                monitored_file_states[state_key] = {
                    "completed": True,
                    "state": dict(info.get("current_state") or {}),
                    "time": time.monotonic(),
                    "is_dir": bool(info.get("is_dir")),
                    "last_check": result.get("last_check") or (state or {}).get("last_check", 0.0),
                    "last_success": time.monotonic(),
                    "dir_state_last_check": time.monotonic() if info.get("is_dir") else 0.0,
                }
                continue

            if state is not None:
                state["in_progress"] = False
                if not result.get("success") and result.get("retry_after"):
                    # Remote 115 metadata outages must not hot-loop every scan.
                    # Keep the item eligible for recovery, but back off up to
                    # 30 minutes while preserving the source file.
                    failures = int(state.get("remote_retry_failures") or 0) + 1
                    state["remote_retry_failures"] = failures
                    delay = min(1800, 60 * (2 ** min(failures - 1, 4)))
                    result["retry_after"] = time.monotonic() + delay
                if result.get("last_check"):
                    state["last_check"] = result.get("last_check")
                if result.get("retry_after"):
                    state["retry_after"] = float(result.get("retry_after"))

        tasks = sorted(
            config.get("file_monitoring_tasks", []),
            key=_file_monitor_task_priority,
        )
        scan_interval = _DEFAULT_CONFIG.get("file_monitor_scan_interval", 5)
        try:
            scan_interval = int(config.get("file_monitor_scan_interval", scan_interval) or scan_interval)
        except Exception:
            scan_interval = _DEFAULT_CONFIG.get("file_monitor_scan_interval", 5)
        scan_interval = max(1, scan_interval)
        # Collect completed recursive scan batches and start the next bounded
        # batch for each task.  The worker owns all potentially blocking FUSE
        # iteration/stat calls; the monitor loop only handles in-memory data.
        now_scan = time.monotonic()
        active_recursive_keys = set()
        for task_index, task in enumerate(tasks):
            if isinstance(task, dict) and task.get("enabled", True) is False:
                continue
            if not _is_recursive_file_sync_task(task):
                continue
            source_dir = task.get("source_dir")
            destination_dir = task.get("destination_dir")
            action_type = task.get("action")
            extension_whitelist = _normalize_extension_whitelist(
                task.get("extension_whitelist", task.get("allowed_extensions", []))
            )
            filter_mode = task.get("extension_filter_mode", "whitelist")
            require_video_for_poster = _requires_video_for_poster(task)
            atomic_directory_publish = _uses_atomic_recursive_directory_publish(task)
            task_key = (task_index, source_dir, destination_dir, action_type)
            active_recursive_keys.add(task_key)
            signature = (
                source_dir,
                destination_dir,
                action_type,
                tuple(extension_whitelist),
                str(filter_mode),
                require_video_for_poster,
                atomic_directory_publish,
            )
            state = recursive_scan_states.get(task_key)
            if state is None or state.get("signature") != signature:
                # Do not discard an in-flight worker on a config reload.  It
                # will be collected below, after which a fresh iterator uses
                # the new task definition.
                if state is not None and state.get("future") is not None and not state["future"].done():
                    continue
                iterator, state_loader = _recursive_scan_components(
                    source_dir,
                    extension_whitelist,
                    filter_mode,
                    require_video_for_poster,
                    atomic_directory_publish,
                )
                state = {
                    "signature": signature,
                    "iterator": iterator,
                    "state_loader": state_loader,
                    "future": None,
                    "items": [],
                    "known_paths": set(),
                    "generation_paths": set(),
                    "next_submit": 0.0,
                }
                recursive_scan_states[task_key] = state

            future = state.get("future")
            if future is not None and future.done():
                state["future"] = None
                try:
                    items, scan_done = future.result()
                except Exception as exc:
                    log_message(
                        f"❌ 递归扫描异常: {source_dir}\n原因: {exc}",
                        level="ERROR",
                    )
                    iterator, state_loader = _recursive_scan_components(
                        source_dir,
                        extension_whitelist,
                        filter_mode,
                        require_video_for_poster,
                        atomic_directory_publish,
                    )
                    state["iterator"] = iterator
                    state["state_loader"] = state_loader
                    state["generation_paths"] = set()
                    state["next_submit"] = now_scan + max(5, scan_interval)
                else:
                    state["items"].extend(items)
                    state["generation_paths"].update(item[0] for item in items)
                    if scan_done:
                        current_paths = state.get("generation_paths", set())
                        previous_paths = state.get("known_paths", set())
                        for stale_path in previous_paths - current_paths:
                            recursive_monitored_paths.discard(stale_path)
                            if stale_path not in active_transfer_paths:
                                _pop_file_states_for_path(monitored_file_states, stale_path)
                        state["known_paths"] = set(current_paths)
                        state["generation_paths"] = set()
                        iterator, state_loader = _recursive_scan_components(
                            source_dir,
                            extension_whitelist,
                            filter_mode,
                            require_video_for_poster,
                            atomic_directory_publish,
                        )
                        state["iterator"] = iterator
                        state["state_loader"] = state_loader
                        state["next_submit"] = now_scan + max(1, scan_interval)

            if (
                state.get("future") is None
                and now_scan >= float(state.get("next_submit") or 0.0)
            ):
                state["future"] = recursive_scan_executor.submit(
                    _recursive_scan_batch,
                    state["iterator"],
                    64,
                    state.get("state_loader"),
                )
                # Do not submit another batch until this one is collected.
                state["next_submit"] = now_scan + max(1, scan_interval)

        for stale_key in list(recursive_scan_states):
            if stale_key in active_recursive_keys:
                continue
            state = recursive_scan_states.pop(stale_key)
            future = state.get("future")
            if future is not None:
                future.cancel()
            for stale_path in state.get("known_paths", set()):
                recursive_monitored_paths.discard(stale_path)
                if stale_path not in active_transfer_paths:
                    _pop_file_states_for_path(monitored_file_states, stale_path)
        scan_seen = set()
        global_dir_state_interval = _DEFAULT_CONFIG.get("file_monitor_dir_state_check_interval", 0)
        try:
            global_dir_state_interval = float(
                config.get("file_monitor_dir_state_check_interval", global_dir_state_interval) or global_dir_state_interval
            )
        except Exception:
            global_dir_state_interval = _DEFAULT_CONFIG.get("file_monitor_dir_state_check_interval", 0)
        if global_dir_state_interval < 0:
            global_dir_state_interval = 0.0
        if DEBUG_MODE:
            current_task_count = len(tasks)
            if last_reported_task_count is None or current_task_count != last_reported_task_count:
                debug_log(f"当前监控任务数: {current_task_count}")
                last_reported_task_count = current_task_count
        # Which CloudFS mounts can be verified through the 115 API.
        _set_cloudfs_115_mount_roots(_cloudfs_115_mount_roots_from_config(config))
        # 尝试从配置读取115 cookie
        cookie_115 = config.get('115_cookie') or config.get('web_115_cookie')
        if cookie_115 and Client115:
            if not client_115 or client_115.cookie != cookie_115:
                client_115 = Client115(cookie=cookie_115)
                debug_log("115 客户端已初始化")

        cleanup_enabled = bool(config.get("115_auto_cleanup_enabled", _DEFAULT_CONFIG.get("115_auto_cleanup_enabled", False)))
        cleanup_cid_raw = str(
            config.get("115_auto_cleanup_cid")
            or config.get("115_target_cid")
            or _DEFAULT_CONFIG.get("115_auto_cleanup_cid", "")
        ).strip()
        cleanup_cid = _extract_target_cid(cleanup_cid_raw)
        try:
            cleanup_interval_minutes = int(
                config.get(
                    "115_auto_cleanup_interval_minutes",
                    _DEFAULT_CONFIG.get("115_auto_cleanup_interval_minutes", 1440),
                ) or _DEFAULT_CONFIG.get("115_auto_cleanup_interval_minutes", 1440)
            )
        except Exception:
            cleanup_interval_minutes = int(_DEFAULT_CONFIG.get("115_auto_cleanup_interval_minutes", 1440))
        cleanup_interval_minutes = max(1, cleanup_interval_minutes)
        cleanup_interval_seconds = cleanup_interval_minutes * 60
        cleanup_include_dirs = bool(
            config.get("115_auto_cleanup_include_dirs", _DEFAULT_CONFIG.get("115_auto_cleanup_include_dirs", False))
        )

        cleanup_signature = (
            cleanup_enabled,
            cleanup_cid,
            cleanup_interval_minutes,
            cleanup_include_dirs,
        )
        if cleanup_signature != last_115_cleanup_signature:
            last_115_cleanup_signature = cleanup_signature
            last_115_cleanup_run_mono = 0.0
            last_115_cleanup_skip_key = None
            if cleanup_enabled:
                mode_text = "文件+目录" if cleanup_include_dirs else "仅文件"
                log_message(
                    f"🧹 115 定时清理已启用: CID={cleanup_cid or '未设置'} | 间隔={cleanup_interval_minutes}分钟 | 模式={mode_text}"
                )

        if cleanup_enabled:
            if not cleanup_cid:
                skip_key = "cleanup_missing_cid"
                if last_115_cleanup_skip_key != skip_key:
                    log_message("⚠️ 115 定时清理已启用，但未配置目录 CID，已跳过本轮。", level="ERROR")
                    last_115_cleanup_skip_key = skip_key
            elif not client_115:
                skip_key = "cleanup_client_unavailable"
                if last_115_cleanup_skip_key != skip_key:
                    log_message("⚠️ 115 定时清理已启用，但 115 客户端不可用（请检查 Cookie/依赖）。", level="ERROR")
                    last_115_cleanup_skip_key = skip_key
            else:
                now_cleanup = time.monotonic()
                if (now_cleanup - last_115_cleanup_run_mono) >= cleanup_interval_seconds:
                    last_115_cleanup_run_mono = now_cleanup
                    last_115_cleanup_skip_key = None
                    mode_text = "文件+目录" if cleanup_include_dirs else "仅文件"
                    log_message(f"🧹 开始执行 115 定时清理: CID={cleanup_cid} | 模式={mode_text}")
                    try:
                        with client_115_lock:
                            cleanup_result = client_115.cleanup_folder(
                                target_cid=cleanup_cid,
                                include_dirs=cleanup_include_dirs,
                            )
                        if cleanup_result.get("success"):
                            deleted_count = int(cleanup_result.get("deleted_count") or 0)
                            listed_total = int(cleanup_result.get("listed_total") or 0)
                            log_message(f"✅ 115 定时清理完成: 已删除 {deleted_count} 项（扫描 {listed_total} 项）")
                        else:
                            log_message(
                                f"❌ 115 定时清理失败: {cleanup_result.get('message') or '未知错误'}",
                                level="ERROR",
                            )
                    except Exception as e:
                        log_message(f"❌ 115 定时清理异常: {e}", level="ERROR")

        # ============ 115 番号改名（云下载目录长文件名 -> 纯番号） ============
        jav_rename_enabled = bool(config.get("115_jav_rename_enabled", _DEFAULT_CONFIG.get("115_jav_rename_enabled", False)))
        jav_rename_cid_raw = str(
            config.get("115_jav_rename_cid")
            or _DEFAULT_CONFIG.get("115_jav_rename_cid", "")
        ).strip()
        jav_rename_cid = _extract_target_cid(jav_rename_cid_raw)
        try:
            jav_rename_interval_minutes = int(
                config.get(
                    "115_jav_rename_interval_minutes",
                    _DEFAULT_CONFIG.get("115_jav_rename_interval_minutes", 5),
                ) or 5
            )
        except Exception:
            jav_rename_interval_minutes = 5
        jav_rename_interval_minutes = max(1, jav_rename_interval_minutes)
        try:
            jav_rename_min_age = int(
                config.get(
                    "115_jav_rename_min_age_seconds",
                    _DEFAULT_CONFIG.get("115_jav_rename_min_age_seconds", 120),
                ) or 120
            )
        except Exception:
            jav_rename_min_age = 120

        jav_rename_signature = (
            jav_rename_enabled,
            jav_rename_cid,
            jav_rename_interval_minutes,
            jav_rename_min_age,
        )
        if jav_rename_signature != last_115_jav_rename_signature:
            last_115_jav_rename_signature = jav_rename_signature
            last_115_jav_rename_run_mono = 0.0
            last_115_jav_rename_skip_key = None
            if jav_rename_enabled:
                log_message(
                    f"🏷️ 115 番号改名已启用: CID={jav_rename_cid or '未设置'} | 间隔={jav_rename_interval_minutes}分钟 | 最小年龄={jav_rename_min_age}秒"
                )

        if jav_rename_enabled:
            if not jav_rename_cid:
                skip_key = "jav_rename_missing_cid"
                if last_115_jav_rename_skip_key != skip_key:
                    log_message("⚠️ 115 番号改名已启用，但未配置目录 CID（115_jav_rename_cid），已跳过本轮。", level="ERROR")
                    last_115_jav_rename_skip_key = skip_key
            elif not client_115:
                skip_key = "jav_rename_client_unavailable"
                if last_115_jav_rename_skip_key != skip_key:
                    log_message("⚠️ 115 番号改名已启用，但 115 客户端不可用（请检查 Cookie/依赖）。", level="ERROR")
                    last_115_jav_rename_skip_key = skip_key
            else:
                now_jav = time.monotonic()
                if (now_jav - last_115_jav_rename_run_mono) >= jav_rename_interval_minutes * 60:
                    last_115_jav_rename_run_mono = now_jav
                    last_115_jav_rename_skip_key = None
                    try:
                        with client_115_lock:
                            renamed_count, scanned_count, rename_err = _rename_jav_files_in_115_folder(
                                client_115,
                                jav_rename_cid,
                                min_age_seconds=jav_rename_min_age,
                            )
                        if renamed_count:
                            log_message(f"✅ 115 番号改名完成: 本轮改名 {renamed_count} 个（扫描 {scanned_count} 项）")
                        if rename_err:
                            log_message(f"⚠️ 115 番号改名部分失败: {rename_err}", level="WARNING")
                    except Exception as e:
                        log_message(f"❌ 115 番号改名异常: {e}", level="ERROR")

        if not tasks:
            time.sleep(max(3, scan_interval))
            continue

        # Release slots held by workers wedged inside an uninterruptible mount
        # call before deciding whether new work may be submitted.
        _file_monitor_prune_stale_pending(pending_transfers)

        for task_index, task in enumerate(tasks):
            if isinstance(task, dict) and task.get("enabled", True) is False:
                continue
            task_submitted_this_scan = 0
            source_dir = task.get("source_dir")
            destination_dir = task.get("destination_dir")
            action_type = task.get("action")
            handle_duplicate = task.get("handle_duplicate", "rename")
            enable_mid_copy_check = task.get("enable_mid_copy_check", False)
            mid_copy_check_interval = task.get("mid_copy_check_interval", 30)
            mid_copy_chunk_size = task.get("mid_copy_chunk_size", 8 * 1024 * 1024)
            dir_state_check_interval = task.get("dir_state_check_interval", 0)
            group_recordings_by_prefix = bool(task.get("group_recordings_by_prefix", False))
            recursive_file_sync = _is_recursive_file_sync_task(task)
            extension_whitelist = _normalize_extension_whitelist(
                task.get("extension_whitelist", task.get("allowed_extensions", []))
            )
            try:
                dir_state_check_interval = float(dir_state_check_interval or 0)
            except Exception:
                dir_state_check_interval = global_dir_state_interval
            if dir_state_check_interval < 0:
                dir_state_check_interval = global_dir_state_interval
            if dir_state_check_interval <= 0:
                dir_state_check_interval = global_dir_state_interval
            
            if not source_dir or (not recursive_file_sync and not os.path.isdir(source_dir)):
                continue

            if recursive_file_sync:
                task_key = (task_index, source_dir, destination_dir, action_type)
                scan_state = recursive_scan_states.get(task_key)
                if not scan_state:
                    continue
                # Per-task state scope: tasks sharing the same source directory
                # must not share stability/completion state, or the first task
                # to finish an item hides it from the others forever.
                task_scope = (str(source_dir or ""), str(destination_dir or ""), str(action_type or ""))
                try:
                    # Batches are produced by a scanner worker.  Never walk
                    # the CloudFS mount from this scheduling thread.
                    batch = scan_state.get("items") or []
                    scan_state["items"] = []
                    for filepath, filename, current_state in batch:
                        now_mono = time.monotonic()
                        state_key = (task_scope, filepath)
                        prev = monitored_file_states.get(state_key)
                        item_is_dir = bool(current_state.get("is_dir"))
                        item_label = "剧目录" if item_is_dir else "文件"
                        scan_seen.add(filepath)
                        recursive_monitored_paths.add(filepath)

                        if prev is None:
                            file_stable_time = task.get('stable_time', 10)
                            effective_stable_time = (
                                task.get('dir_stable_time', max(file_stable_time, 30))
                                if item_is_dir
                                else file_stable_time
                            )
                            monitored_file_states[state_key] = {
                                "state": current_state,
                                "time": _initial_monitor_time(current_state, now_mono, effective_stable_time),
                                "is_dir": item_is_dir,
                                "last_check": 0.0,
                                "last_success": 0.0,
                                "dir_state_last_check": 0.0,
                            }
                            debug_log(f"新递归{item_label}进入监控: {filename} (state: {current_state})")
                            prev = monitored_file_states[state_key]

                        state_unchanged = current_state == prev.get("state")
                        if prev.get("completed"):
                            if state_unchanged:
                                continue
                            monitored_file_states[state_key] = {
                                "state": current_state,
                                "time": now_mono,
                                "is_dir": item_is_dir,
                                "last_check": prev.get("last_check", 0.0),
                                "last_success": prev.get("last_success", 0.0),
                                "dir_state_last_check": 0.0,
                            }
                            debug_log(f"已完成{item_label}发生变化，重新进入稳定监控: {filename}")
                            continue

                        file_stable_time = task.get('stable_time', 10)
                        effective_stable_time = (
                            task.get('dir_stable_time', max(file_stable_time, 30))
                            if item_is_dir
                            else file_stable_time
                        )
                        time_stable = (now_mono - prev['time']) >= effective_stable_time

                        if state_unchanged and time_stable:
                            debug_log(f"检测到稳定递归{item_label}: {filename}")
                            debug_log(
                                f"信息: state={current_state}, stable_time={now_mono - prev['time']:.1f}s"
                                f" / 阈值={effective_stable_time}s"
                            )

                            state = monitored_file_states.get(state_key, {})
                            if float(state.get("retry_after") or 0) > now_mono:
                                continue
                            if state.get("in_progress"):
                                continue
                            # CloudFS can report the same path again while a prior
                            # transfer is still deleting/renaming its children.
                            # Do not let a second worker race the first one.
                            if filepath in active_transfer_paths:
                                continue

                            state["in_progress"] = True
                            task_cookie = cookie_115
                            if task.get('target_115_account') == 'secondary':
                                task_cookie = config.get('115_secondary_cookie') or cookie_115
                            if task_cookie and Client115:
                                task_client = task_clients_by_cookie.get(task_cookie)
                                if task_client is None:
                                    task_client = Client115(cookie=task_cookie)
                                    task_clients_by_cookie[task_cookie] = task_client
                            else:
                                task_client = client_115
                            client_for_task = _LockedClientProxy(task_client, client_115_lock) if task_client else None
                            runtime_task = dict(task)
                            source_cookie = cookie_115
                            if task.get('source_115_account') == 'secondary':
                                source_cookie = config.get('115_secondary_cookie') or cookie_115
                            if source_cookie and task.get('source_cid') and Client115:
                                source_client = task_clients_by_cookie.get(source_cookie)
                                if source_client is None:
                                    source_client = Client115(cookie=source_cookie)
                                    task_clients_by_cookie[source_cookie] = source_client
                                runtime_task['source_client_115'] = _LockedClientProxy(source_client, client_115_lock)
                            # Recursive jobs intentionally use the local/FUSE
                            # path. Atomic series directories must never enter
                            # the API directory-transfer executor.
                            executor_kind = "local"
                            limit = max_workers if executor_kind == "fast" else local_workers
                            if _file_monitor_pending_kind_count(pending_transfers, executor_kind) >= limit:
                                state["in_progress"] = False
                                _file_monitor_log_slot_exhausted(executor_kind, pending_transfers, limit)
                                continue
                            executor = transfer_executor if executor_kind == "fast" else local_executor
                            future = executor.submit(
                                process_stable_item,
                                filepath,
                                filename,
                                destination_dir,
                                action_type,
                                handle_duplicate,
                                runtime_task,
                                not item_is_dir,
                                item_is_dir,
                                dict(current_state),
                                client_for_task,
                                state.get('last_check', 0.0),
                            )
                            pending_transfers[future] = {
                                "filepath": filepath,
                                "state_key": state_key,
                                "filename": filename,
                                "current_state": dict(current_state),
                                "is_dir": item_is_dir,
                                "executor_kind": executor_kind,
                                "started_at": time.monotonic(),
                            }
                            active_transfer_paths.add(filepath)
                            task_submitted_this_scan += 1
                            debug_log(f"已提交递归{item_label}同步任务: {filename}")
                        else:
                            monitored_file_states[state_key] = {
                                "state": current_state,
                                "time": prev['time'] if state_unchanged else now_mono,
                                "is_dir": item_is_dir,
                                "last_check": prev.get('last_check', 0.0),
                                "last_success": prev.get('last_success', 0.0),
                                "dir_state_last_check": 0.0,
                            }
                except Exception as e:
                    debug_log(f"无法递归扫描目录: {source_dir}, 原因: {e}")
                    continue
                continue

            # Per-task state scope: see the recursive branch above. Tasks
            # sharing a source directory keep independent monitor state.
            task_scope = (str(source_dir or ""), str(destination_dir or ""), str(action_type or ""))
            try:
                with os.scandir(source_dir) as entries:
                    for entry in entries:
                        if entry.name.startswith('.') or _is_incomplete_download_name(entry.name):
                            continue
                        filename = entry.name
                        filepath = entry.path

                        # 检查是文件还是文件夹
                        try:
                            is_file = entry.is_file()
                            is_dir = entry.is_dir()
                        except OSError:
                            continue
                        if not is_file and not is_dir:
                            continue  # 跳过管道等特殊文件

                        is_enabled_rar = bool(task.get("sync_extract_rar", False) and filename.lower().endswith(".rar"))
                        state_key = (task_scope, filepath)
                        if is_file and extension_whitelist and not is_enabled_rar and not _filename_matches_extension_whitelist(filename, extension_whitelist):
                            monitored_file_states.pop(state_key, None)
                            debug_log(
                                f"跳过非白名单后缀文件: {filename} "
                                f"(白名单: {_format_extension_whitelist(extension_whitelist)})"
                            )
                            continue

                        now_mono = time.monotonic()
                        prev = monitored_file_states.get(state_key)

                        # Avoid recursively walking CloudFS directories when no
                        # matching worker slot is available. The old ordering
                        # scanned the entire backlog before collecting finished
                        # futures, causing long idle gaps between transfer waves.
                        executor_kind_hint = "fast" if task.get("enable_second_transfer") else "local"
                        worker_limit_hint = max_workers if executor_kind_hint == "fast" else local_workers
                        if _file_monitor_pending_kind_count(pending_transfers, executor_kind_hint) >= worker_limit_hint:
                            continue
                        if prev and float(prev.get("retry_after") or 0) > now_mono:
                            continue

                        if is_dir and prev and dir_state_check_interval > 0:
                            last_dir_check = prev.get('dir_state_last_check', 0.0)
                            if now_mono - last_dir_check < dir_state_check_interval:
                                continue

                        # 对于文件使用大小和修改时间，对于文件夹递归检查内部文件修改时间
                        if is_file:
                            try:
                                stat = entry.stat()
                            except FileNotFoundError:
                                continue
                            current_state = {"size": stat.st_size, "mtime": stat.st_mtime}
                        else:
                            # 对于目录，综合最近修改时间 + 文件数 + 总大小判断是否稳定
                            current_state = get_directory_state(filepath, extension_whitelist)
                            has_enabled_rar = bool(
                                task.get("sync_extract_rar", False) and _directory_has_rar(filepath)
                            )
                            if (
                                extension_whitelist
                                and int(current_state.get("file_count") or 0) <= 0
                                and not has_enabled_rar
                                and not task.get("sync_remove_empty_subdirs", False)
                            ):
                                monitored_file_states.pop(state_key, None)
                                debug_log(
                                    f"跳过未包含白名单后缀文件的目录: {filename} "
                                    f"(白名单: {_format_extension_whitelist(extension_whitelist)})"
                                )
                                continue

                        scan_seen.add(filepath)

                        if is_dir and prev is not None:
                            prev['dir_state_last_check'] = now_mono

                        if prev is None:
                            file_stable_time = task.get('stable_time', 10)
                            dir_stable_time = task.get('dir_stable_time', max(file_stable_time, 30))
                            effective_stable_time = dir_stable_time if is_dir else file_stable_time
                            monitored_file_states[state_key] = {
                                "state": current_state,
                                "time": _initial_monitor_time(current_state, now_mono, effective_stable_time),
                                "is_dir": is_dir,
                                "last_check": 0.0,
                                "last_success": 0.0,
                                "dir_state_last_check": now_mono if is_dir else 0.0,
                            }
                            debug_log(f"新{'目录' if is_dir else '文件'}进入监控: {filename} (state: {current_state})")
                            prev = monitored_file_states[state_key]
                        state_unchanged = current_state == prev['state']
                        # 已完成的对象如果又发生变化，重新进入稳定检测。
                        if monitored_file_states[state_key].get("completed"):
                            if state_unchanged:
                                continue
                            monitored_file_states[state_key] = {
                                "state": current_state,
                                "time": now_mono,
                                "is_dir": is_dir,
                                "last_check": prev.get('last_check', 0.0),
                                "last_success": prev.get('last_success', 0.0),
                                "dir_state_last_check": now_mono if is_dir else prev.get('dir_state_last_check', 0.0),
                            }
                            debug_log(f"已完成{'目录' if is_dir else '文件'}发生变化，重新进入稳定监控: {filename}")
                            continue

                        file_stable_time = task.get('stable_time', 10)
                        dir_stable_time = task.get('dir_stable_time', max(file_stable_time, 30))
                        effective_stable_time = dir_stable_time if is_dir else file_stable_time
                        time_stable = (now_mono - prev['time']) >= effective_stable_time
                        
                        if state_unchanged and time_stable:
                            debug_log(f"检测到稳定{'目录' if is_dir else '文件'}: {filename}")
                            debug_log(
                                f"信息: state={current_state}, stable_time={now_mono - prev['time']:.1f}s"
                                f" / 阈值={effective_stable_time}s"
                            )

                            state = monitored_file_states.get(state_key, {})
                            if float(state.get("retry_after") or 0) > now_mono:
                                continue
                            if state.get("in_progress"):
                                continue
                            if filepath in active_transfer_paths:
                                continue

                            state["in_progress"] = True
                            task_cookie = cookie_115
                            if task.get('target_115_account') == 'secondary':
                                task_cookie = config.get('115_secondary_cookie') or cookie_115
                            if task_cookie and Client115:
                                task_client = task_clients_by_cookie.get(task_cookie)
                                if task_client is None:
                                    task_client = Client115(cookie=task_cookie)
                                    task_clients_by_cookie[task_cookie] = task_client
                            else:
                                task_client = client_115
                            client_for_task = _LockedClientProxy(task_client, client_115_lock) if task_client else None
                            runtime_task = dict(task)
                            source_cookie = cookie_115
                            if task.get('source_115_account') == 'secondary':
                                source_cookie = config.get('115_secondary_cookie') or cookie_115
                            if source_cookie and task.get('source_cid') and Client115:
                                source_client = task_clients_by_cookie.get(source_cookie)
                                if source_client is None:
                                    source_client = Client115(cookie=source_cookie)
                                    task_clients_by_cookie[source_cookie] = source_client
                                runtime_task['source_client_115'] = _LockedClientProxy(source_client, client_115_lock)
                            executor_kind = "fast" if task.get("enable_second_transfer") else "local"
                            limit = max_workers if executor_kind == "fast" else local_workers
                            if _file_monitor_pending_kind_count(pending_transfers, executor_kind) >= limit:
                                state["in_progress"] = False
                                _file_monitor_log_slot_exhausted(executor_kind, pending_transfers, limit)
                                continue
                            executor = transfer_executor if executor_kind == "fast" else local_executor
                            future = executor.submit(
                                process_stable_item,
                                filepath,
                                filename,
                                destination_dir,
                                action_type,
                                handle_duplicate,
                                runtime_task,
                                is_file,
                                is_dir,
                                dict(current_state),
                                client_for_task,
                                state.get('last_check', 0.0),
                            )
                            pending_transfers[future] = {
                                "filepath": filepath,
                                "state_key": state_key,
                                "filename": filename,
                                "current_state": dict(current_state),
                                "is_dir": is_dir,
                                "executor_kind": executor_kind,
                                "started_at": time.monotonic(),
                            }
                            active_transfer_paths.add(filepath)
                            task_submitted_this_scan += 1
                            debug_log(f"已提交文件同步任务: {filename}")
                        else:
                            # 更新状态，如果状态没变则保持 initial time
                            monitored_file_states[state_key] = {
                                "state": current_state, 
                                "time": prev['time'] if state_unchanged else now_mono,
                                "is_dir": is_dir,
                                "last_check": prev.get('last_check', 0.0),
                                "last_success": prev.get('last_success', 0.0),
                                "dir_state_last_check": now_mono if is_dir else prev.get('dir_state_last_check', 0.0),
                            }
            except Exception as e:
                debug_log(f"无法扫描目录: {source_dir}, 原因: {e}")
                continue
        
        if monitored_file_states:
            for state_key in list(monitored_file_states.keys()):
                source_path = state_key[1]
                if source_path in scan_seen:
                    continue
                # Recursive paths are observed incrementally by scanner
                # workers.  They are removed only when a worker completes a
                # full generation; probing every missing CloudFS path here
                # would reintroduce a blocking FUSE call on the main thread.
                if source_path in recursive_monitored_paths:
                    continue
                if not os.path.exists(source_path):
                    monitored_file_states.pop(state_key, None)

        time.sleep(scan_interval)

if __name__ == '__main__':
    monitor_files()
