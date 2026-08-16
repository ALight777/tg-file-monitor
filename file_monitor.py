# file_monitor.py
import os
import errno
import json
import time
import shutil
import traceback
import sys
import hashlib
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv

# 直接使用项目本地的 115 API 客户端（不要回退到其他项目路径）
try:
    from app.api_115 import Client115
except Exception:
    # 若本地客户端不可用，则禁用 115 功能
    Client115 = None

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
    "file_monitor_dir_state_check_interval": 0,
    "file_monitor_max_workers": 1,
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
    def __init__(self, client, lock):
        self._client = client
        self._lock = lock
        self.cookie = getattr(client, "cookie", None)

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def locked_call(*args, **kwargs):
            with self._lock:
                return attr(*args, **kwargs)

        return locked_call


def _resolve_file_monitor_max_workers(config):
    default_workers = int(_DEFAULT_CONFIG.get("file_monitor_max_workers", 1) or 1)
    try:
        workers = int((config or {}).get("file_monitor_max_workers", default_workers) or default_workers)
    except Exception:
        workers = default_workers
    return max(1, min(workers, 16))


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


def _move_file_for_sync(source_path, target_path, overwrite=False, display_name=""):
    _ensure_parent_dir(target_path)
    try:
        if overwrite:
            os.replace(source_path, target_path)
        else:
            os.rename(source_path, target_path)
        log_message(f"⚡ 已通过文件系统快速移动: {display_name or os.path.basename(source_path)} -> {target_path}")
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise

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
            if file.startswith("."):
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

def _organized_filename(filename, task):
    """Apply ordered regex rename rules to the destination filename."""
    name = os.path.basename(str(filename or ""))
    rules = (task or {}).get("sync_rename_rules") or []
    if isinstance(rules, str):
        rules = [rules]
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
            name = re.sub(str(pattern), str(replacement), name)
        except re.error:
            log_message(f"⚠️ 无效重命名正则，已跳过: {pattern}", level="ERROR")
    # Legacy prefix/suffix fields remain supported for old saved tasks.
    prefix = str((task or {}).get("sync_name_prefix") or "")
    suffix = str((task or {}).get("sync_name_suffix") or "")
    if not prefix and not suffix:
        return name
    stem, ext = os.path.splitext(name)
    return f"{prefix}{stem}{suffix}{ext}"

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
):
    files = list(_iter_recursive_sync_files(filepath, extension_whitelist, task.get("extension_filter_mode", "whitelist")))
    eligible_files = []
    for source_file, rel_path in files:
        if _file_meets_sync_size(source_file, task):
            eligible_files.append((source_file, rel_path))
            continue
        if task.get("sync_delete_small_files", False):
            try:
                os.remove(source_file)
                log_message(f"🗑️ 115 目录同步删除低于大小下限文件: {source_file}")
            except OSError as exc:
                log_message(f"⚠️ 删除低于大小下限文件失败: {source_file}: {exc}", level="ERROR")
        else:
            log_message(f"⏭️ 115 目录同步跳过低于大小下限文件: {source_file}")
    files = eligible_files
    if not files:
        log_message(f"⚠️ 目录中没有可处理文件: {filename}")
        return {"success": False}
    if len(files) == 1:
        only_file, _rel_path = files[0]
        flat_name = _organized_filename(os.path.basename(only_file), task)
        log_message(f"📁 单文件目录扁平化: {os.path.basename(only_file)} -> {flat_name}")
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

    root_result = ensure_folder(target_cid, [filename])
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
                check = client_115.check_file_exists(
                    compute_sha1(source_file),
                    os.path.getsize(source_file),
                    basename,
                    target=f"U_1_{remote_cid}",
                    file_path=source_file,
                )
            except Exception as e:
                check = {"success": False, "message": str(e)}

        if remote_cid and _complete_second_transfer_hit(
            check,
            source_file,
            basename,
            action_type,
            task.get("delete_source_after_transfer", False),
            client_115,
            f"U_1_{remote_cid}",
        ):
            transferred += 1
            continue

        local_dir = os.path.join(local_root, rel_dir) if rel_dir else local_root
        os.makedirs(local_dir, exist_ok=True)
        if perform_local_action(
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
    if all_files_processed and task.get("sync_remove_empty_subdirs", False) and os.path.isdir(filepath):
        try:
            shutil.rmtree(filepath)
            log_message(f"🗑️ 115 目录同步完成，已删除源子目录: {filepath}")
        except OSError as exc:
            failed += 1
            log_message(f"⚠️ 删除 115 源子目录失败: {filepath}: {exc}", level="ERROR")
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

def perform_local_action(filepath, filename, destination_dir, action_type, handle_duplicate, enable_mid_copy_check=False, client_115=None, file_sha1=None, file_size=None, target=None, check_interval=30, chunk_size=8 * 1024 * 1024, delete_source_after_transfer=False, extension_whitelist=None, group_recordings_by_prefix=False, sync_rename_rules=None, sync_min_file_size_bytes=0, sync_delete_small_files=False):
    if not destination_dir:
        log_message(f"⚠️  未配置本地目标目录，跳过 {action_type} 操作: {filename}")
        return False
    if not os.path.isdir(destination_dir):
        log_message(
            f"❌ 目标目录不存在或不可访问，已取消{action_type}并保留源文件: {destination_dir}\n"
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
                organized_name = _organized_filename(os.path.basename(only_file), {"sync_rename_rules": sync_rename_rules})
                flattened = perform_local_action(
                    only_file, organized_name, destination_dir, action_type,
                    handle_duplicate, enable_mid_copy_check=enable_mid_copy_check,
                    client_115=client_115, file_sha1=file_sha1, file_size=file_size,
                    target=target, check_interval=check_interval, chunk_size=chunk_size,
                    delete_source_after_transfer=delete_source_after_transfer,
                    extension_whitelist=extension_whitelist,
                    group_recordings_by_prefix=group_recordings_by_prefix,
                    sync_rename_rules=sync_rename_rules,
                    sync_min_file_size_bytes=sync_min_file_size_bytes,
                    sync_delete_small_files=sync_delete_small_files,
                )
                if flattened and os.path.exists(filepath):
                    shutil.rmtree(filepath)
                return flattened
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


def process_stable_item(filepath, filename, destination_dir, action_type, handle_duplicate, task, is_file, is_dir, current_state, client_115, last_check):
    extension_whitelist = _normalize_extension_whitelist(task.get("extension_whitelist", task.get("allowed_extensions", [])))
    sync_min_file_size_bytes = task.get("sync_min_file_size_bytes", 0)
    sync_delete_small_files = bool(task.get("sync_delete_small_files", False))
    if is_file and extension_whitelist:
        matched = _filename_matches_extension_whitelist(os.path.basename(filepath), extension_whitelist)
        if (str(task.get("extension_filter_mode") or "whitelist").lower() == "blacklist" and matched) or (str(task.get("extension_filter_mode") or "whitelist").lower() != "blacklist" and not matched):
            return {"success": True, "filtered": True}
    if is_file and not _file_meets_sync_size(filepath, task):
        if task.get("sync_delete_small_files", False):
            try:
                os.remove(filepath)
                log_message(f"🗑️ 已删除低于整理阈值的文件: {filename}")
                return {"success": True, "filtered": True}
            except OSError as exc:
                log_message(f"⚠️ 删除低于阈值文件失败: {filename}: {exc}", level="ERROR")
        else:
            log_message(f"⏭️ 跳过低于整理阈值的文件: {filename}")
        return {"success": True, "filtered": True}
    filename = _organized_filename(filename, task)
    enable_mid_copy_check = task.get("enable_mid_copy_check", False)
    mid_copy_check_interval = task.get("mid_copy_check_interval", 30)
    mid_copy_chunk_size = task.get("mid_copy_chunk_size", 8 * 1024 * 1024)
    extension_whitelist = _normalize_extension_whitelist(
        task.get("extension_whitelist", task.get("allowed_extensions", []))
    )
    group_recordings_by_prefix = bool(task.get("group_recordings_by_prefix", False))
    recursive_file_sync = _is_recursive_file_sync_task(task)
    if recursive_file_sync:
        group_recordings_by_prefix = False

    enable_second_transfer = task.get('enable_second_transfer', True)
    if recursive_file_sync:
        enable_second_transfer = False
    target_cid = (task.get('target_cid') or '').strip()
    target = f"U_1_{target_cid}" if target_cid else task.get('target', 'U_1_0')

    if action_type == "move":
        log_message(f"同挂载移动优先交由文件系统处理，跨挂载时自动回退复制: {filename}")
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
        )
        return {"success": success, "filesystem_move": success}

    if is_dir and client_115 and enable_second_transfer and target_cid:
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
        )
        if success and task.get("sync_remove_empty_subdirs", False) and is_dir:
            try:
                shutil.rmtree(filepath)
                log_message(f"🗑️ 同步完成后已删除源子文件夹: {filepath}")
            except OSError as exc:
                log_message(f"⚠️ 删除源子文件夹失败: {filepath}: {exc}", level="ERROR")
        elif success and task.get("sync_remove_empty_subdirs", False) and is_file:
            # Never remove the monitored root itself; only prune empty children.
            source_root = os.path.abspath(str(task.get("source_dir") or ""))
            current = os.path.abspath(os.path.dirname(filepath))
            while current and current != source_root and current.startswith(source_root + os.sep):
                try:
                    os.rmdir(current)
                except OSError:
                    break
                current = os.path.dirname(current)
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
            return {"success": success, "last_check": now_check}

        check_error = _format_second_transfer_failure(check)
        disable_mid_check = _should_disable_mid_second_transfer_check(check)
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
    log_message("文件监控程序已启动。")
    log_message(f"DEBUG 模式: {'[开启]' if DEBUG_MODE else '[关闭]'}")
    monitored_file_states = {}
    last_reported_task_count = None
    last_115_cleanup_run_mono = 0.0
    last_115_cleanup_signature = None
    last_115_cleanup_skip_key = None
    
    # 115 客户端（如果配置中提供 cookie 会初始化）
    client_115 = None
    client_115_lock = threading.Lock()
    transfer_executor = None
    transfer_executor_workers = 0
    pending_transfers = {}

    while True:
        config = load_config()
        max_workers = _resolve_file_monitor_max_workers(config)
        if transfer_executor is None or (max_workers != transfer_executor_workers and not pending_transfers):
            if transfer_executor is not None:
                transfer_executor.shutdown(wait=False)
            transfer_executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="file-sync")
            transfer_executor_workers = max_workers
            debug_log(f"文件同步并行任务数: {transfer_executor_workers}")

        for future, info in list(pending_transfers.items()):
            if not future.done():
                continue
            pending_transfers.pop(future, None)
            filepath = info.get("filepath")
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
                if result.get("last_check"):
                    state["last_check"] = result.get("last_check")

        tasks = config.get("file_monitoring_tasks", [])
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
                            if state.get("in_progress"):
                                continue

                            state["in_progress"] = True
                            client_for_task = _LockedClientProxy(client_115, client_115_lock) if client_115 else None
                            future = transfer_executor.submit(
                                process_stable_item,
                                filepath,
                                filename,
                                destination_dir,
                                action_type,
                                handle_duplicate,
                                dict(task),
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
                            }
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
                        if entry.name.startswith('.'):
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

                        if is_file and extension_whitelist and not _filename_matches_extension_whitelist(filename, extension_whitelist):
                            monitored_file_states.pop(filepath, None)
                            debug_log(
                                f"跳过非白名单后缀文件: {filename} "
                                f"(白名单: {_format_extension_whitelist(extension_whitelist)})"
                            )
                            continue

                        now_mono = time.monotonic()
                        prev = monitored_file_states.get(filepath)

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
                            if extension_whitelist and int(current_state.get("file_count") or 0) <= 0:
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
                            if state.get("in_progress"):
                                continue

                            state["in_progress"] = True
                            client_for_task = _LockedClientProxy(client_115, client_115_lock) if client_115 else None
                            future = transfer_executor.submit(
                                process_stable_item,
                                filepath,
                                filename,
                                destination_dir,
                                action_type,
                                handle_duplicate,
                                dict(task),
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
                            }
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
