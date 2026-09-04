# file_monitor.py
import os
import errno
import json
import time
import shutil
import subprocess
import tempfile
import traceback
import sys
import hashlib
import re
import unicodedata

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

# 直接使用项目本地的 115 API 客户端（不要回退到其他项目路径）
try:
    from app.api_115 import Client115
except Exception:
    # 若本地客户端不可用，则禁用 115 功能
    Client115 = None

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
}

_CONFIG_CACHE = None
_CONFIG_MTIME = None
_CONFIG_LAST_CHECK = 0.0
_CONFIG_CHECK_INTERVAL = 2.0
_RECORDING_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}[_:-]\d{2}[_:-]\d{2}")
_POST_COPY_VERIFY_ATTEMPTS = 4
_POST_COPY_VERIFY_RETRY_DELAY_SECONDS = 0.25


def _load_config_from_disk():
    if not os.path.exists(CONFIG_FILE):
        return dict(_DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = json.load(f)
        if not isinstance(config, dict):
            return dict(_DEFAULT_CONFIG)

        # 环境变量覆盖（敏感信息优先）
        if os.environ.get('COOKIE_115'):
            config['115_cookie'] = os.environ.get('COOKIE_115')
        elif os.environ.get('WEB_115_COOKIE'):
            config['115_cookie'] = os.environ.get('WEB_115_COOKIE')

        return config
    except Exception:
        return dict(_DEFAULT_CONFIG)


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
        "check_file_exists", "list_folder_items", "ensure_folder_path",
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


def _file_monitor_pending_kind_count(pending_transfers, kind):
    return sum(1 for info in (pending_transfers or {}).values() if info.get("executor_kind") == kind)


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
    except Exception:
        return None

def _verify_file_integrity_once(source_path, target_path):
    if not os.path.exists(target_path):
        return False, f"目标文件不存在: {target_path}"

    if not os.path.isfile(source_path) or not os.path.isfile(target_path):
        return False, "仅支持文件完整性校验（目录跳过）"

    try:
        source_size = os.path.getsize(source_path)
        target_size = os.path.getsize(target_path)
    except Exception as e:
        return False, f"读取文件大小失败: {e}"

    if source_size != target_size:
        return False, f"文件大小不一致，源: {source_size}，目标: {target_size}"

    source_sha1 = compute_sha1(source_path)
    target_sha1 = compute_sha1(target_path)
    if not source_sha1 or not target_sha1:
        return False, "SHA1 计算失败"

    if source_sha1 != target_sha1:
        return False, f"SHA1 不一致，源: {source_sha1}，目标: {target_sha1}"

    return True, f"校验通过，大小: {source_size}，SHA1: {source_sha1}"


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


def _normalize_destination_relative_path(filename):
    rel_path = os.path.normpath(str(filename or "").replace("\\", os.sep))
    if rel_path in ("", ".") or os.path.isabs(rel_path):
        return os.path.basename(rel_path)
    if rel_path == ".." or rel_path.startswith(f"..{os.sep}"):
        return os.path.basename(rel_path)
    return rel_path


def _ensure_parent_dir(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def _temporary_target_path(target_path):
    target_dir = os.path.dirname(target_path) or "."
    base_name = os.path.basename(target_path) or "file"
    stamp = f"{os.getpid()}-{threading.get_ident()}-{int(time.time() * 1000)}"
    return os.path.join(target_dir, f".{base_name}.part-{stamp}")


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


def _is_incomplete_download_name(filename):
    lower_name = str(filename or "").lower()
    return bool(re.search(r"(?:\.part(?:-|$)|\.tmp$|\.download$|\.crdownload$|\.ytdl$|\.aria2$)", lower_name))


def _directory_has_incomplete_download(directory_path):
    """Return whether a directory still contains a downloader temp/lock file."""
    try:
        for root, _dirs, files in os.walk(directory_path):
            for name in files:
                if not _is_incomplete_download_name(name):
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


def resolve_destination_path(destination_dir, filename, handle_duplicate="rename", group_recordings_by_prefix=False):
    target_dir = destination_dir
    if group_recordings_by_prefix:
        recording_folder = _recording_folder_name_from_filename(filename)
        if recording_folder:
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
        new_name = f"{base} ({index}){ext}"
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
    if raw is None:
        return []

    if isinstance(raw, (list, tuple, set)):
        parts = []
        for item in raw:
            parts.extend(re.split(r"[\s,;，；、]+", str(item or "")))
    else:
        parts = re.split(r"[\s,;，；、]+", str(raw or ""))

    normalized = []
    seen = set()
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


def _iter_recursive_sync_files(source_dir, extension_whitelist, filter_mode="whitelist"):
    normalized = _normalize_extension_whitelist(extension_whitelist)
    for root, dirs, files in os.walk(source_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for file in sorted(files):
            if file.startswith(".") or _is_incomplete_download_name(file):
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
    if not normalized:
        return

    for root, _dirs, files in os.walk(directory_path):
        for file in files:
            if _is_incomplete_download_name(file):
                continue
            if not _filename_matches_extension_whitelist(file, normalized):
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
            target_file = os.path.join(target_dir, rel_path)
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
        target_file = os.path.join(target_dir, rel_path)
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


def _is_second_transfer_relogin_required(check):
    return str((check or {}).get("error") or "").strip() == "COOKIE_RELOGIN_REQUIRED"


def _should_disable_mid_second_transfer_check(check):
    return str((check or {}).get("error") or "").strip() in {
        "COOKIE_RELOGIN_REQUIRED",
        "UPLOAD_INIT_RESTRICTED",
    }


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


def _complete_second_transfer_hit(check, filepath, filename, action_type, delete_source_after_transfer, client_115, target):
    if not (check and check.get('success') and check.get('can_transfer') and check.get('already_exists')):
        return False

    if check.get('transferred'):
        log_message(f"✅ 秒传成功！文件已秒传到目标文件夹: {filename} ({action_type})")
        _delete_source_after_second_transfer(filepath, filename, action_type, delete_source_after_transfer)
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

def _organized_filename(filename, task, sequence_number=None):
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
    if not prefix and not suffix:
        return name
    stem, ext = os.path.splitext(name)
    return f"{prefix}{stem}{suffix}{ext}"


def _organized_relative_path(filename, task, sequence_number=None):
    """Organize only the basename while preserving recursive path parents."""
    raw = str(filename or "").replace("\\", os.sep)
    normalized = os.path.normpath(raw)
    if normalized in ("", ".") or os.path.isabs(normalized):
        return _organized_filename(os.path.basename(normalized), task, sequence_number)
    directory, basename = os.path.split(normalized)
    organized = _organized_filename(basename, task, sequence_number)
    return os.path.join(directory, organized) if directory else organized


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
        name = _organized_filename(os.path.basename(media_path), task)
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


def _organize_directory_filenames(directory_path, sync_rename_rules, handle_duplicate):
    """Apply sync rename rules to files inside a transferred directory."""
    if not sync_rename_rules or not os.path.isdir(directory_path):
        return
    task = {"sync_rename_rules": sync_rename_rules}
    for root, _dirs, files in os.walk(directory_path):
        ordered_files = sorted(files, key=lambda value: value.casefold())
        sequence = 0
        for original_name in ordered_files:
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
            if organized_name == original_name:
                continue
            source_path = os.path.join(root, original_name)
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
            log_message(f"✏️ 目录内文件名整理: {original_name} -> {os.path.basename(target_path)}")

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
    if len(files) == 1:
        only_file, _rel_path = files[0]
        flat_name = _single_file_flatten_name(filepath, only_file, task)
        log_message(f"📁 单文件目录扁平化: {os.path.basename(only_file)} -> {flat_name}")
        if source_client_115 and source_cid:
            source_root = source_client_115.list_folder_items(source_cid, limit=1150)
            source_folder = next((item for item in source_root.get("items") or [] if item.get("is_dir") and _remote_name_key(item.get("name")) == _remote_name_key(filename)), None)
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
                    if _complete_second_transfer_hit(check, only_file, flat_name, "copy", False, client_115, f"U_1_{target_cid}"):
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
                    if _complete_second_transfer_hit(check, only_file, flat_name, "copy", False, client_115, f"U_1_{target_cid}"):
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
            if _complete_second_transfer_hit(check, only_file, flat_name, "copy", False, client_115, f"U_1_{target_cid}"):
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
        try:
            check = client_115.check_file_exists(
                compute_sha1(only_file),
                os.path.getsize(only_file),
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
        ):
            if os.path.isdir(filepath):
                _remove_empty_directory_tree(filepath)
            return {"success": True, "second_transferred": 1, "local_synced": 0, "failed": 0}
        log_message(f"⚠️ 单文件目录秒传未命中，回退本地 {action_type}: {flat_name}")
        flattened = perform_local_action(
            only_file, flat_name, destination_dir, action_type, handle_duplicate,
            extension_whitelist=extension_whitelist,
            delete_source_after_transfer=task.get("delete_source_after_transfer", False),
            sync_rename_rules=task.get("sync_rename_rules"),
        )
        if flattened and os.path.isdir(filepath):
            shutil.rmtree(filepath)
        return {"success": bool(flattened), "local_synced": 1 if flattened else 0, "failed": 0 if flattened else 1}

    ensure_folder = getattr(client_115, "ensure_folder_path", None)
    if not callable(ensure_folder):
        log_message(f"⚠️ 当前115客户端不支持目录层级秒传，回退本地 {action_type}: {filename}")
        success = perform_local_action(
            filepath,
            filename,
            destination_dir,
            action_type,
            handle_duplicate,
            extension_whitelist=extension_whitelist,
        )
        return {"success": success}

    # Upload directly into the configured, verified root. Some 115 accounts
    # return transient child CIDs from fs_mkdir that upload rejects as 10014.
    root_result = {"success": True, "cid": str(target_cid)}
    if not root_result.get("success") or not root_result.get("cid"):
        log_message(
            f"⚠️ 115目标目录创建失败，回退本地 {action_type}: {filename}\n"
            f"原因: {root_result.get('message') or '未知错误'}"
        )
        success = perform_local_action(
            filepath,
            filename,
            destination_dir,
            action_type,
            handle_duplicate,
            extension_whitelist=extension_whitelist,
        )
        return {"success": success}

    remote_dir_cache = {"": str(root_result["cid"])}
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
                and _remote_name_key(item.get("name")) == _remote_name_key(filename)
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
    failed = 0
    delete_source = action_type in ("move", "copy_and_delete") or task.get("delete_source_after_transfer", False)

    for source_file, rel_path in files:
        rel_dir = os.path.dirname(rel_path)
        remote_cid = remote_dir_cache.get(rel_dir)
        if not remote_cid:
            parent_parts = [part for part in re.split(r"[\\/]+", rel_dir) if part]
            folder_result = ensure_folder(root_result["cid"], parent_parts)
            if folder_result.get("success") and folder_result.get("cid"):
                remote_cid = str(folder_result["cid"])
                remote_dir_cache[rel_dir] = remote_cid

        source_basename = os.path.basename(source_file)
        basename = _organized_filename(source_basename, task)
        if extension_whitelist and not _filename_passes_extension_filter(
            source_basename, extension_whitelist, task.get("extension_filter_mode", "whitelist")
        ):
            log_message(f"⏭️ 115 目录秒传跳过非白名单文件: {source_basename}")
            continue
        if basename != source_basename:
            log_message(f"✏️ 115 目录同步重命名: {source_basename} -> {basename}")
        check = {}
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
                    check = client_115.check_file_exists(
                        source_meta["sha1"] if cross_account else compute_sha1(source_file),
                        int(source_meta["size"]) if cross_account else os.path.getsize(source_file),
                        basename, target=f"U_1_{remote_cid}", file_path=source_file,
                        range_reader=None,
                    )
            except Exception as e:
                check = {"success": False, "message": str(e)}

            # A stale target CID (115 status 10014) can be returned after a
            # directory was recreated. Drop the cached child and retry once.
            check_text = str(check.get("message") or check.get("error") or "")
            if "10014" in check_text or "目录不存在" in check_text:
                if rel_dir in remote_dir_cache and rel_dir:
                    remote_dir_cache.pop(rel_dir, None)
                    parent_parts = [part for part in re.split(r"[\\/]+", rel_dir) if part]
                    folder_result = ensure_folder(root_result["cid"], parent_parts)
                    if folder_result.get("success") and folder_result.get("cid"):
                        remote_cid = str(folder_result["cid"])
                        remote_dir_cache[rel_dir] = remote_cid
                        check = client_115.check_file_exists(
                            compute_sha1(source_file), os.path.getsize(source_file), basename,
                            target=f"U_1_{remote_cid}", file_path=source_file,
                        )
                elif not rel_dir:
                    # Root-level child creation can race 115 directory
                    # indexing. Recreate the child once after a short delay.
                    time.sleep(1.0)
                    folder_result = ensure_folder(root_result["cid"], [filename])
                    if folder_result.get("success") and folder_result.get("cid"):
                        remote_cid = str(folder_result["cid"])
                        remote_dir_cache[""] = remote_cid
                        check = client_115.check_file_exists(
                            compute_sha1(source_file), os.path.getsize(source_file), basename,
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
        ):
            if cross_account and delete_source:
                deleted = source_client_115.delete_items([source_meta["id"]])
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

        if api_transfer_failure and action_type in ("move", "copy_and_delete"):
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
            enable_mid_copy_check=False,
            extension_whitelist=extension_whitelist,
            delete_source_after_transfer=task.get("delete_source_after_transfer", False),
        ):
            local_synced += 1
        else:
            failed += 1

    processed = transferred + local_synced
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
                    and _remote_name_key(item.get("name")) == _remote_name_key(filename)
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
    # A task-level sync may create the remote root before a later file fails.
    # Remove that directory only when it is confirmed empty, so existing
    # remote content is never touched.
    if task.get("sync_remove_empty_subdirs", False) and root_result.get("cid"):
        try:
            listed = client_115.list_folder_items(str(root_result["cid"]), limit=20)
            if listed.get("success") and not (listed.get("items") or []):
                deleted = client_115.delete_items([str(root_result["cid"])])
                if deleted.get("success"):
                    log_message(f"🗑️ 115 目标同步目录为空，已删除: {filename}")
        except Exception as exc:
            log_message(f"⚠️ 清理115空目标目录失败: {filename}: {exc}", level="ERROR")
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
        f"✅ 目录处理完成: {filename} | 秒传 {transferred} 个，本地同步 {local_synced} 个，失败 {failed} 个"
    )
    return {
        "success": all_files_processed,
        "second_transferred": transferred,
        "local_synced": local_synced,
        "failed": failed,
        "retry_after": (time.monotonic() + 60) if not all_files_processed else 0,
    }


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

def perform_local_action(filepath, filename, destination_dir, action_type, handle_duplicate, enable_mid_copy_check=False, client_115=None, file_sha1=None, file_size=None, target=None, check_interval=30, chunk_size=8 * 1024 * 1024, delete_source_after_transfer=False, extension_whitelist=None, group_recordings_by_prefix=False, sync_rename_rules=None, sync_min_file_size_bytes=0, sync_delete_small_files=False, sync_inherit_parent_name_for_alnum_single_file=False):
    if not destination_dir:
        log_message(f"⚠️  未配置本地目标目录，跳过 {action_type} 操作: {filename}")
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
        # A single-file source directory is flattened into the destination; retain
        # the directory level when there are multiple eligible files.
        if os.path.isdir(filepath):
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
            if len(eligible_files) == 1:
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
        group_this_file = bool(group_recordings_by_prefix and os.path.isfile(filepath))
        if os.path.isfile(filepath) and extension_whitelist and not _filename_matches_extension_whitelist(filename, extension_whitelist):
            debug_log(f"跳过非白名单后缀文件: {filename} (白名单: {_format_extension_whitelist(extension_whitelist)})")
            return False
        use_mid_check = (
            enable_mid_copy_check
            and client_115
            and file_sha1
            and file_size
            and target
            and action_type in ("copy", "copy_and_delete")
        )

        if use_mid_check:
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
            
            if action_type == "move":
                if os.path.isdir(filepath):
                    if os.path.exists(target_path) and handle_duplicate == "overwrite":
                        shutil.rmtree(target_path) if os.path.isdir(target_path) else os.remove(target_path)
                    if extension_whitelist:
                        _move_directory_with_extension_whitelist(
                            filepath,
                            target_path,
                            extension_whitelist,
                            overwrite=(handle_duplicate == "overwrite"),
                            sync_min_file_size_bytes=sync_min_file_size_bytes,
                            sync_delete_small_files=sync_delete_small_files,
                        )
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
                    if extension_whitelist:
                        copied_directory_items = _copy_directory_with_extension_whitelist(
                            filepath,
                            target_path,
                            extension_whitelist,
                        )
                    else:
                        shutil.copytree(filepath, target_path)
                else:
                    _copy_file_for_sync(filepath, target_path, overwrite=(handle_duplicate == "overwrite"))
                # 验证复制是否成功
                if not os.path.exists(target_path):
                    raise Exception(f"复制完成但目标文件不存在: {target_path}")

        if os.path.isdir(target_path):
            _organize_directory_filenames(target_path, sync_rename_rules, handle_duplicate)

        # 核心逻辑：如果是 'copy_and_delete' 或者是 'copy' 且配置了“删除源文件”，则执行删除
        should_delete = (action_type == "copy_and_delete") or (action_type == "copy" and delete_source_after_transfer)
        if should_delete and os.path.exists(filepath):
            if os.path.isdir(filepath) and extension_whitelist and copied_directory_items:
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
                _organized_filename(name, task), destination_dir, task.get("sync_keyword_routes")
            )
            if keyword:
                return routed, keyword
    return destination_dir, ""


def process_stable_item(filepath, filename, destination_dir, action_type, handle_duplicate, task, is_file, is_dir, current_state, client_115, last_check):
    if is_dir and _directory_has_incomplete_download(filepath):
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
    # Normalize the name before routing so routes can match generated names.
    # Recursive scans pass a relative path; retain its parent directories.
    filename = (
        _organized_relative_path(filename, task)
        if recursive_file_sync
        else _organized_filename(filename, task)
    )
    destination_dir, matched_keyword = _sync_keyword_destination_for_item(
        filepath, filename, destination_dir, task
    )
    if matched_keyword:
        log_message(f"📂 文件命中关键词「{matched_keyword}」，路由到: {destination_dir}")
    enable_mid_copy_check = task.get("enable_mid_copy_check", False)
    mid_copy_check_interval = task.get("mid_copy_check_interval", 30)
    mid_copy_chunk_size = task.get("mid_copy_chunk_size", 8 * 1024 * 1024)
    extension_whitelist = _normalize_extension_whitelist(
        task.get("extension_whitelist", task.get("allowed_extensions", []))
    )
    group_recordings_by_prefix = bool(task.get("group_recordings_by_prefix", False))
    if recursive_file_sync:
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
            extension_whitelist=extension_whitelist,
            group_recordings_by_prefix=group_recordings_by_prefix,
            sync_rename_rules=task.get("sync_rename_rules"),
            sync_min_file_size_bytes=sync_min_file_size_bytes,
            sync_delete_small_files=sync_delete_small_files,
            sync_inherit_parent_name_for_alnum_single_file=task.get(
                "sync_inherit_parent_name_for_alnum_single_file", False
            ),
        )
        if success:
            _cleanup_completed_source_subdir(filepath, task, is_dir)
        return {"success": success, "filesystem_move": success}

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
        )
        if success:
            _cleanup_completed_source_subdir(filepath, task, is_dir)
        return {"success": success}

    try:
        cooldown = task.get('second_transfer_cooldown', 300)
        now_check = time.monotonic()

        if now_check - float(last_check or 0.0) < cooldown:
            remaining = int(cooldown - (now_check - float(last_check or 0.0)))
            debug_log(f"⏰ 秒传冷却中（剩余{remaining}秒），等待: {filename}")
            return {"success": False, "cooldown": True}

        debug_log(f"🔍 检查秒传: {filename}")
        debug_log(f"计算 SHA1: {filename}")
        sha1 = compute_sha1(filepath)
        file_size = current_state.get('size', 0) if is_file else 0
        debug_log(f"SHA1: {sha1}, 文件大小: {file_size} bytes, 目标: {target}")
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
        if api_transfer_failure and action_type in ("move", "copy_and_delete"):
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

def monitor_files():
    global _RAR_EXTRACT_SEMAPHORE
    log_message("文件监控程序已启动。")
    log_message(f"DEBUG 模式: {'[开启]' if DEBUG_MODE else '[关闭]'}")
    monitored_file_states = {}
    last_reported_task_count = None
    last_115_cleanup_run_mono = 0.0
    last_115_cleanup_signature = None
    last_115_cleanup_skip_key = None
    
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
                log_message(f"❌ 文件同步任务异常: {info.get('filename') or filepath}\n原因: {e}", level="ERROR")
                result = {"success": False}

            state = monitored_file_states.get(filepath)
            if result.get("success"):
                monitored_file_states[filepath] = {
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
        scan_seen = set()
        scan_interval = _DEFAULT_CONFIG.get("file_monitor_scan_interval", 5)
        try:
            scan_interval = int(config.get("file_monitor_scan_interval", scan_interval) or scan_interval)
        except Exception:
            scan_interval = _DEFAULT_CONFIG.get("file_monitor_scan_interval", 5)
        scan_interval = max(1, scan_interval)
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
        
        if not tasks:
            time.sleep(max(3, scan_interval))
            continue

        for task in tasks:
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
            
            if not source_dir or not os.path.isdir(source_dir):
                continue

            if recursive_file_sync:
                try:
                    for filepath, filename in _iter_recursive_sync_files(source_dir, extension_whitelist, task.get("extension_filter_mode", "whitelist")):
                        now_mono = time.monotonic()
                        prev = monitored_file_states.get(filepath)
                        try:
                            stat = os.stat(filepath)
                        except FileNotFoundError:
                            continue

                        current_state = {"size": stat.st_size, "mtime": stat.st_mtime}
                        scan_seen.add(filepath)

                        if prev is None:
                            monitored_file_states[filepath] = {
                                "state": current_state,
                                "time": now_mono,
                                "is_dir": False,
                                "last_check": 0.0,
                                "last_success": 0.0,
                                "dir_state_last_check": 0.0,
                            }
                            debug_log(f"新递归文件进入监控: {filename} (state: {current_state})")
                            continue

                        state_unchanged = current_state == prev.get("state")
                        if prev.get("completed"):
                            if state_unchanged:
                                continue
                            monitored_file_states[filepath] = {
                                "state": current_state,
                                "time": now_mono,
                                "is_dir": False,
                                "last_check": prev.get("last_check", 0.0),
                                "last_success": prev.get("last_success", 0.0),
                                "dir_state_last_check": 0.0,
                            }
                            debug_log(f"已完成文件发生变化，重新进入稳定监控: {filename}")
                            continue

                        file_stable_time = task.get('stable_time', 10)
                        time_stable = (now_mono - prev['time']) >= file_stable_time

                        if state_unchanged and time_stable:
                            debug_log(f"检测到稳定递归文件: {filename}")
                            debug_log(
                                f"信息: state={current_state}, stable_time={now_mono - prev['time']:.1f}s"
                                f" / 阈值={file_stable_time}s"
                            )

                            state = monitored_file_states.get(filepath, {})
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
                            executor_kind = "fast" if (task.get("enable_second_transfer") and is_dir) else "local"
                            limit = max_workers if executor_kind == "fast" else local_workers
                            if _file_monitor_pending_kind_count(pending_transfers, executor_kind) >= limit:
                                state["in_progress"] = False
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
                                True,
                                False,
                                dict(current_state),
                                client_for_task,
                                state.get('last_check', 0.0),
                            )
                            pending_transfers[future] = {
                                "filepath": filepath,
                                "filename": filename,
                                "current_state": dict(current_state),
                                "is_dir": False,
                                "executor_kind": executor_kind,
                            }
                            active_transfer_paths.add(filepath)
                            task_submitted_this_scan += 1
                            debug_log(f"已提交递归文件同步任务: {filename}")
                        else:
                            monitored_file_states[filepath] = {
                                "state": current_state,
                                "time": prev['time'] if state_unchanged else now_mono,
                                "is_dir": False,
                                "last_check": prev.get('last_check', 0.0),
                                "last_success": prev.get('last_success', 0.0),
                                "dir_state_last_check": 0.0,
                            }
                except Exception as e:
                    debug_log(f"无法递归扫描目录: {source_dir}, 原因: {e}")
                    continue
                continue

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
                        if is_file and extension_whitelist and not is_enabled_rar and not _filename_matches_extension_whitelist(filename, extension_whitelist):
                            monitored_file_states.pop(filepath, None)
                            debug_log(
                                f"跳过非白名单后缀文件: {filename} "
                                f"(白名单: {_format_extension_whitelist(extension_whitelist)})"
                            )
                            continue

                        now_mono = time.monotonic()
                        prev = monitored_file_states.get(filepath)

                        # Avoid recursively walking CloudFS directories when no
                        # matching worker slot is available. The old ordering
                        # scanned the entire backlog before collecting finished
                        # futures, causing long idle gaps between transfer waves.
                        executor_kind_hint = "fast" if (task.get("enable_second_transfer") and is_dir) else "local"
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
                                monitored_file_states.pop(filepath, None)
                                debug_log(
                                    f"跳过未包含白名单后缀文件的目录: {filename} "
                                    f"(白名单: {_format_extension_whitelist(extension_whitelist)})"
                                )
                                continue

                        scan_seen.add(filepath)

                        if is_dir and prev is not None:
                            prev['dir_state_last_check'] = now_mono

                        if prev is None:
                            monitored_file_states[filepath] = {
                                "state": current_state,
                                "time": now_mono,
                                "is_dir": is_dir,
                                "last_check": 0.0,
                                "last_success": 0.0,
                                "dir_state_last_check": now_mono if is_dir else 0.0,
                            }
                            debug_log(f"新{'目录' if is_dir else '文件'}进入监控: {filename} (state: {current_state})")
                            continue
                        state_unchanged = current_state == prev['state']
                        # 已完成的对象如果又发生变化，重新进入稳定检测。
                        if monitored_file_states[filepath].get("completed"):
                            if state_unchanged:
                                continue
                            monitored_file_states[filepath] = {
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

                            state = monitored_file_states.get(filepath, {})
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
                            executor_kind = "fast" if (task.get("enable_second_transfer") and is_dir) else "local"
                            limit = max_workers if executor_kind == "fast" else local_workers
                            if _file_monitor_pending_kind_count(pending_transfers, executor_kind) >= limit:
                                state["in_progress"] = False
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
                                "filename": filename,
                                "current_state": dict(current_state),
                                "is_dir": is_dir,
                                "executor_kind": executor_kind,
                            }
                            active_transfer_paths.add(filepath)
                            task_submitted_this_scan += 1
                            debug_log(f"已提交文件同步任务: {filename}")
                        else:
                            # 更新状态，如果状态没变则保持 initial time
                            monitored_file_states[filepath] = {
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
            for path in list(monitored_file_states.keys()):
                if path in scan_seen:
                    continue
                if not os.path.exists(path):
                    monitored_file_states.pop(path, None)

        time.sleep(scan_interval)

if __name__ == '__main__':
    monitor_files()
