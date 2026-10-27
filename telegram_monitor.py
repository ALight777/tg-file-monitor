import os
import json
import asyncio
import random
import time
import threading
import traceback
import sys
import sqlite3
import re
import codecs
import shutil
import hashlib
from functools import lru_cache
from collections import deque
from dataclasses import dataclass
from typing import Optional, List, Tuple, Dict
from types import SimpleNamespace
import html
from urllib.parse import urlparse, parse_qs, urlencode, urlunparse

import requests
from telethon.sync import TelegramClient
from telethon import events, functions
from telethon.tl.types import MessageMediaPhoto, MessageMediaDocument, MessageMediaWebPage
from telethon.errors import FloodWaitError
from dotenv import load_dotenv

# Add app directory to path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(BASE_DIR, 'app')
if APP_DIR not in sys.path:
    sys.path.append(APP_DIR)
from proxy_helpers import (
    build_proxy_url_from_scope_config,
    build_requests_proxies_from_scope_config,
    build_telethon_proxy_from_scope_config,
    extract_proxy_scope_config,
    normalize_proxy_scope,
)

# --- Paths & Config ---
CONFIG_DIR = os.path.join(BASE_DIR, 'config')
if not os.path.exists(CONFIG_DIR):
    CONFIG_DIR = os.path.abspath('config')

CONFIG_FILE = os.path.join(CONFIG_DIR, 'config.json')
LOG_DIR = os.path.join(CONFIG_DIR, 'logs')
HDHIVE_RELAY_BRIDGE_LOG_FILE = os.path.join(LOG_DIR, 'hdhive_relay_bridge.log')
TV_CHANNEL_FILTERS_FILE = os.path.join(CONFIG_DIR, 'tvchannel_filters.json')
MESSAGE_QUEUE_FILE = os.path.join(CONFIG_DIR, 'message_queue.json')
DOWNLOAD_RISK_STATS_FILE = os.path.join(CONFIG_DIR, 'download_risk_stats.json')
DOWNLOAD_QUEUE_STATS_FILE = os.path.join(CONFIG_DIR, 'download_queue_stats.json')
HDHIVE_UNLOCK_EPISODE_STATE_FILE = os.path.join(CONFIG_DIR, 'hdhive_unlock_episode_state.json')

# Load environment variables (optional)
try:
    load_dotenv(os.path.join(CONFIG_DIR, '.env'))
except Exception:
    pass


DEBUG_MODE = False
_CHANNEL_FILTERS_CACHE = None
_CHANNEL_FILTERS_MTIME = None
_CHANNEL_FILTERS_LAST_CHECK = 0.0
_CHANNEL_FILTERS_CHECK_INTERVAL = 2.0
_LAST_GOOD_CONFIG = None
_HANDLER_CLIENT = None
STARTUP_TV_WHITELIST_SCAN_LIMIT = 20
_HDHIVE_OPEN_API_RATE_LIMIT_LOCK = threading.Lock()
_HDHIVE_OPEN_API_RATE_LIMIT_CACHE = {}
_HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS = 60
_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS = 3
_HDHIVE_OPEN_API_RATE_LIMIT_CODES = frozenset({
    "GLOBAL_RATE_LIMIT_EXCEEDED",
    "OPENAPI_COOLDOWN",
    "APP_RATE_LIMIT_EXCEEDED",
    "USER_RATE_LIMIT_EXCEEDED",
    "IP_COUNT_EXCEEDED",
    "RATE_LIMIT_EXCEEDED",
    "ENDPOINT_QUOTA_EXCEEDED",
    "QUOTA_EXCEEDED",
})
_HDHIVE_OPEN_API_BACKOFF_LOCK = threading.Lock()
_HDHIVE_OPEN_API_BACKOFF_CACHE = {}
_HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS = 10 * 60
_HDHIVE_OPEN_API_TOKEN_LOCK = threading.Lock()
_HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK = threading.Lock()
_HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE = {}
_HDHIVE_SYMEDIA_BRIDGE_TOKEN_TTL_SECONDS = 50 * 60
HDHIVE_LEGACY_CONFIG_KEYS = (
    *(f"hdhive_{suffix}" for suffix in (
        "cookie",
        "auth",
        "cookie_monitor",
        "checkin",
        "auto_unlock_points_threshold",
    )),
)


def log_message(message: str, level: str = "INFO"):
    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    if level == "DEBUG" and not DEBUG_MODE:
        return
    print(f"[{ts}] [{level}] {message}", flush=True)


def debug_log(message: str):
    log_message(message, level="DEBUG")


def trace_log(message: str):
    enabled = False
    try:
        enabled = bool(current_config.get('trace_media_detection', False))
    except Exception:
        enabled = False
    if enabled:
        log_message(message, level="INFO")


def get_extension_from_mime(mime_type: str) -> str:
    """根据MIME类型返回正确的文件扩展名"""
    mime_map = {
        'video/mp4': '.mp4',
        'video/webm': '.webm',
        'video/x-matroska': '.mkv',
        'video/quicktime': '.mov',
        'video/x-msvideo': '.avi',
        'video/x-flv': '.flv',
        'video/mpeg': '.mpeg',
        'audio/mpeg': '.mp3',
        'audio/ogg': '.ogg',
        'audio/wav': '.wav',
        'audio/x-m4a': '.m4a',
        'image/jpeg': '.jpg',
        'image/png': '.png',
        'image/gif': '.gif',
        'image/webp': '.webp',
    }
    
    if mime_type in mime_map:
        return mime_map[mime_type]
    
    # 降级方案：从MIME类型中提取扩展名
    if '/' in mime_type:
        ext = mime_type.split('/')[-1]
        # 处理特殊格式
        if ext.startswith('x-'):
            ext = ext[2:]
        return f'.{ext}'
    
    return ''


def _extract_first_url_from_text(text: str) -> str:
    if not text:
        return ''
    m = REAL_URL_RE.search(text)
    return (m.group(0).strip() if m else '')


def _extract_video_resolution_text(msg) -> str:
    document = _get_primary_document(msg)

    def _fmt(w, h):
        try:
            iw = int(w)
            ih = int(h)
            if iw > 0 and ih > 0:
                return f"{iw}x{ih}"
        except Exception:
            pass
        return ''

    if getattr(msg, 'video', None):
        w = getattr(msg.video, 'w', None) or getattr(msg.video, 'width', None)
        h = getattr(msg.video, 'h', None) or getattr(msg.video, 'height', None)
        txt = _fmt(w, h)
        if txt:
            return txt

    if document:
        for attr in getattr(document, 'attributes', []) or []:
            if attr.__class__.__name__ == 'DocumentAttributeVideo':
                txt = _fmt(getattr(attr, 'w', None), getattr(attr, 'h', None))
                if txt:
                    return txt

    return ''


def _extract_title_for_download(msg, original_filename: str) -> str:
    title = (getattr(msg, 'message', None) or '').strip()
    if title:
        title = re.sub(r'\s+', ' ', title)
        return title[:120]

    if original_filename:
        return os.path.splitext(os.path.basename(original_filename))[0][:120]

    return ''


def create_progress_callback(file_path: str, media_type: str):
    """创建下载进度回调函数，用于大文件下载 - 单行更新进度"""
    last_log_time = [0]
    last_log_percent = [0]
    
    def progress_callback(current, total):
        # 每1秒或每5%更新一次进度（Web UI 会自动替换同一行）
        current_time = time.time()
        percent = (current / total * 100) if total > 0 else 0
        
        time_threshold = current_time - last_log_time[0] >= 1
        percent_threshold = percent - last_log_percent[0] >= 5
        is_complete = percent >= 100
        
        if time_threshold or percent_threshold or is_complete:
            size_mb = current / (1024 * 1024)
            total_mb = total / (1024 * 1024)
            
            # ANSI 颜色代码：青色醒目进度
            cyan = "\033[96m"
            green = "\033[92m"
            reset = "\033[0m"
            
            if is_complete:
                # 完成时用绿色
                log_message(f"{green}下载完成 [{media_type}]: {size_mb:.1f}MB / {total_mb:.1f}MB (100%){reset}")
            else:
                # 进行中用青色
                log_message(f"{cyan}下载进度 [{media_type}]: {size_mb:.1f}MB / {total_mb:.1f}MB ({percent:.1f}%){reset}")
            
            last_log_time[0] = current_time
            last_log_percent[0] = percent
    
    return progress_callback


def load_config() -> dict:
    global _LAST_GOOD_CONFIG
    default_config = {
        "telegram": {
            "api_id": None,
            "api_hash": "",
            "session_name": "telegram_monitor",
        },
        "download_concurrency": 2,
        "download_queue_maxsize": 200,
        "download_queue_alert": {
            "enabled": False,
            "threshold": 100,
            "cooldown_seconds": 600,
            "notify_user_ids": "",
        },
        "download_queue_throttle": {
            "enabled": True,
            "threshold": 100,
            "recover_threshold": 0,
            "min_concurrency": 1,
        },
        "startup_tv_whitelist_scan_limit": STARTUP_TV_WHITELIST_SCAN_LIMIT,
        "restricted_channels": [],
        "proxy": {
            "telegram": {},
            "service": {},
            "downloader": {},
        },
        "debug_mode": False,
        "trace_media_detection": False,
        "hdhive_base_url": "https://re0.me",
        "hdhive_open_api_key": "",
        "hdhive_open_api_access_token": "",
        "hdhive_open_api_refresh_token": "",
        "hdhive_open_api_direct_unlock": False,
        "hdhive_auto_unlock_max_points": 0,
        "hdhive_open_api_relay_enabled": False,
        "hdhive_open_api_relay_base_url": "",
        "hdhive_open_api_relay_token": "",
        "hdhive_symedia_bridge_enabled": False,
        "hdhive_symedia_bridge_base_url": "",
        "hdhive_symedia_bridge_username": "",
        "hdhive_symedia_bridge_password": "",
        "hdhive_symedia_bridge_cloud_type": "channel_115",
        "hdhive_symedia_bridge_transfer_mode": "local_115",
        "hdhive_symedia_bridge_share_resolve_path": "",
        "hdhive_symedia_bridge_115_parent_id": "",
        "hdhive_symedia_bridge_relay_enabled": False,
        "hdhive_symedia_bridge_relay_base_url": "",
        "hdhive_symedia_bridge_relay_token": "",
        "download_risk_control": {
            "enabled": True,
            "per_channel_max_downloads_per_minute": 6,
            "duplicate_cooldown_seconds": 300,
            "max_single_file_size_mb": 4096,
            "min_free_space_gb": 5,
            "download_timeout_dynamic_enabled": True,
            "download_timeout_base_seconds": 1800,
            "download_timeout_max_seconds": 10800,
            "download_timeout_buffer_seconds": 300,
            "download_timeout_min_speed_mb_s": 1.0,
        },
    }

    if not os.path.exists(CONFIG_FILE):
        _LAST_GOOD_CONFIG = default_config
        return default_config
    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = json.load(f)
        if not isinstance(config, dict):
            _LAST_GOOD_CONFIG = default_config
            return default_config
        if 'telegram' not in config:
            config['telegram'] = default_config['telegram']
        if 'download_concurrency' not in config:
            config['download_concurrency'] = default_config['download_concurrency']
        if 'download_queue_maxsize' not in config:
            config['download_queue_maxsize'] = default_config['download_queue_maxsize']
        if 'download_queue_alert' not in config or not isinstance(config.get('download_queue_alert'), dict):
            config['download_queue_alert'] = default_config['download_queue_alert']
        else:
            merged_alert = default_config['download_queue_alert'].copy()
            merged_alert.update(config.get('download_queue_alert') or {})
            config['download_queue_alert'] = merged_alert
        if 'download_queue_throttle' not in config or not isinstance(config.get('download_queue_throttle'), dict):
            config['download_queue_throttle'] = default_config['download_queue_throttle']
        else:
            merged_throttle = default_config['download_queue_throttle'].copy()
            merged_throttle.update(config.get('download_queue_throttle') or {})
            config['download_queue_throttle'] = merged_throttle
        if 'startup_tv_whitelist_scan_limit' not in config:
            config['startup_tv_whitelist_scan_limit'] = default_config['startup_tv_whitelist_scan_limit']
        if 'restricted_channels' not in config:
            config['restricted_channels'] = []
        if 'proxy' not in config:
            config['proxy'] = json.loads(json.dumps(default_config['proxy']))
        else:
            raw_proxy = config.get('proxy')
            if not isinstance(raw_proxy, dict):
                config['proxy'] = json.loads(json.dumps(default_config['proxy']))
            else:
                legacy_keys = {"addr", "port", "username", "password"}
                if legacy_keys & set(raw_proxy.keys()):
                    legacy_proxy = {
                        "addr": str(raw_proxy.get("addr") or "").strip(),
                        "port": str(raw_proxy.get("port") or "").strip(),
                        "username": str(raw_proxy.get("username") or "").strip(),
                        "password": str(raw_proxy.get("password") or "").strip(),
                    }
                    config['proxy'] = {
                        "telegram": dict(legacy_proxy),
                        "service": dict(legacy_proxy),
                        "downloader": {},
                    }
                else:
                    normalized_proxy = json.loads(json.dumps(default_config['proxy']))
                    for scope in ("telegram", "service", "downloader"):
                        scope_cfg = raw_proxy.get(scope)
                        if not isinstance(scope_cfg, dict):
                            continue
                        normalized_proxy[scope] = {
                            "addr": str(scope_cfg.get("addr") or "").strip(),
                            "port": str(scope_cfg.get("port") or "").strip(),
                            "username": str(scope_cfg.get("username") or "").strip(),
                            "password": str(scope_cfg.get("password") or "").strip(),
                        }
                    config['proxy'] = normalized_proxy
        if 'trace_media_detection' not in config:
            config['trace_media_detection'] = False
        if 'debug_mode' not in config:
            config['debug_mode'] = False
        if 'hdhive_base_url' not in config:
            config['hdhive_base_url'] = 'https://re0.me'
        if 'hdhive_open_api_key' not in config:
            config['hdhive_open_api_key'] = ''
        if 'hdhive_open_api_access_token' not in config:
            config['hdhive_open_api_access_token'] = ''
        if 'hdhive_open_api_refresh_token' not in config:
            config['hdhive_open_api_refresh_token'] = ''
        if 'hdhive_open_api_direct_unlock' not in config:
            config['hdhive_open_api_direct_unlock'] = False
        config['hdhive_auto_unlock_max_points'] = _normalize_hdhive_auto_unlock_max_points(
            config.get('hdhive_auto_unlock_max_points'),
        )
        for hdhive_key in (
            'hdhive_open_api_relay_enabled',
            'hdhive_open_api_relay_base_url',
            'hdhive_open_api_relay_token',
            'hdhive_symedia_bridge_enabled',
            'hdhive_symedia_bridge_base_url',
            'hdhive_symedia_bridge_username',
            'hdhive_symedia_bridge_password',
            'hdhive_symedia_bridge_cloud_type',
            'hdhive_symedia_bridge_transfer_mode',
            'hdhive_symedia_bridge_share_resolve_path',
            'hdhive_symedia_bridge_115_parent_id',
            'hdhive_symedia_bridge_relay_enabled',
            'hdhive_symedia_bridge_relay_base_url',
            'hdhive_symedia_bridge_relay_token',
        ):
            if hdhive_key not in config:
                config[hdhive_key] = default_config.get(hdhive_key, '')
        env_hdhive_open_api_key = (os.environ.get('HDHIVE_OPEN_API_KEY') or '').strip()
        if env_hdhive_open_api_key:
            config['hdhive_open_api_key'] = env_hdhive_open_api_key
        env_hdhive_open_api_access_token = (os.environ.get('HDHIVE_OPEN_API_ACCESS_TOKEN') or '').strip()
        if env_hdhive_open_api_access_token:
            config['hdhive_open_api_access_token'] = env_hdhive_open_api_access_token
        env_hdhive_open_api_refresh_token = (os.environ.get('HDHIVE_OPEN_API_REFRESH_TOKEN') or '').strip()
        if env_hdhive_open_api_refresh_token:
            config['hdhive_open_api_refresh_token'] = env_hdhive_open_api_refresh_token
        for legacy_key in HDHIVE_LEGACY_CONFIG_KEYS:
            config.pop(legacy_key, None)
        if 'download_risk_control' not in config or not isinstance(config.get('download_risk_control'), dict):
            config['download_risk_control'] = default_config['download_risk_control']
        else:
            merged_risk = default_config['download_risk_control'].copy()
            merged_risk.update(config.get('download_risk_control') or {})
            config['download_risk_control'] = merged_risk
        _LAST_GOOD_CONFIG = config
        return config
    except Exception as e:
        if _LAST_GOOD_CONFIG is not None:
            log_message(f"读取 config.json 失败，使用上次有效配置: {e}")
            return _LAST_GOOD_CONFIG
        _LAST_GOOD_CONFIG = default_config
        return default_config


def _normalize_proxy_scope(scope: Optional[str]) -> str:
    return normalize_proxy_scope(scope)


def _get_proxy_scope_config(config: Optional[dict] = None, scope: Optional[str] = None) -> dict:
    cfg = config if isinstance(config, dict) else load_config()
    return extract_proxy_scope_config(cfg, scope, allow_legacy_proxy=True)


def _build_proxy_url_from_config(config: Optional[dict] = None, scope: Optional[str] = None) -> Optional[str]:
    proxy_cfg = _get_proxy_scope_config(config, scope)
    return build_proxy_url_from_scope_config(proxy_cfg)


def _build_requests_proxies(config: Optional[dict] = None, scope: Optional[str] = None) -> Optional[dict]:
    proxy_cfg = _get_proxy_scope_config(config, scope)
    return build_requests_proxies_from_scope_config(proxy_cfg)


def _build_telethon_proxy_from_config(config: Optional[dict] = None) -> Optional[tuple]:
    proxy_cfg = _get_proxy_scope_config(config, "telegram")
    return build_telethon_proxy_from_scope_config(proxy_cfg)


def _requests_request(method: str, url: str, *, config: Optional[dict] = None, proxy_scope: Optional[str] = None, **kwargs):
    if proxy_scope and 'proxies' not in kwargs:
        proxies = _build_requests_proxies(config, proxy_scope)
        if proxies:
            kwargs['proxies'] = proxies
    return requests.request(method, url, **kwargs)


def _requests_get(url: str, *, config: Optional[dict] = None, proxy_scope: Optional[str] = None, **kwargs):
    return _requests_request('GET', url, config=config, proxy_scope=proxy_scope, **kwargs)


def _requests_post(url: str, *, config: Optional[dict] = None, proxy_scope: Optional[str] = None, **kwargs):
    return _requests_request('POST', url, config=config, proxy_scope=proxy_scope, **kwargs)


def _atomic_write_json(path: str, data: dict, *, indent: int = 4) -> None:
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}.{int(time.time() * 1000)}"
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        os.replace(tmp_path, path)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def save_config(config: dict):
    if isinstance(config, dict):
        for legacy_key in HDHIVE_LEGACY_CONFIG_KEYS:
            config.pop(legacy_key, None)
    _atomic_write_json(CONFIG_FILE, config, indent=4)


def _default_channel_filters():
    return {
        "global": {
            "whitelist": [],
            "blacklist": [],
        },
        "drama": {
            "whitelist": [],
        },
        "channels": {},
    }


def load_channel_filters():
    """Load channel filter config from config/tvchannel_filters.json (auto-create if missing)."""
    global _CHANNEL_FILTERS_CACHE, _CHANNEL_FILTERS_MTIME, _CHANNEL_FILTERS_LAST_CHECK
    now = time.monotonic()
    if _CHANNEL_FILTERS_CACHE is not None and (now - _CHANNEL_FILTERS_LAST_CHECK) < _CHANNEL_FILTERS_CHECK_INTERVAL:
        return _CHANNEL_FILTERS_CACHE
    _CHANNEL_FILTERS_LAST_CHECK = now

    try:
        mtime = os.path.getmtime(TV_CHANNEL_FILTERS_FILE)
    except Exception:
        mtime = None

    if _CHANNEL_FILTERS_CACHE is not None and mtime == _CHANNEL_FILTERS_MTIME:
        return _CHANNEL_FILTERS_CACHE

    if not os.path.exists(TV_CHANNEL_FILTERS_FILE):
        try:
            os.makedirs(os.path.dirname(TV_CHANNEL_FILTERS_FILE) or '.', exist_ok=True)
            with open(TV_CHANNEL_FILTERS_FILE, 'w', encoding='utf-8') as f:
                json.dump(_default_channel_filters(), f, ensure_ascii=False, indent=2)
        except Exception as e:
            debug_log(f"写入 tvchannel_filters.json 失败: {e}")
            _CHANNEL_FILTERS_CACHE = _default_channel_filters()
            _CHANNEL_FILTERS_MTIME = mtime
            return _CHANNEL_FILTERS_CACHE

    try:
        with open(TV_CHANNEL_FILTERS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("invalid channel_filters format")
    except Exception as e:
        debug_log(f"读取 tvchannel_filters.json 失败: {e}")
        if _CHANNEL_FILTERS_CACHE is not None:
            return _CHANNEL_FILTERS_CACHE
        data = _default_channel_filters()

    if "global" not in data or not isinstance(data.get("global"), dict):
        data["global"] = {"whitelist": [], "blacklist": []}
    if "drama" not in data or not isinstance(data.get("drama"), dict):
        data["drama"] = {"whitelist": []}
    if "channels" not in data or not isinstance(data.get("channels"), dict):
        data["channels"] = {}

    _CHANNEL_FILTERS_CACHE = data
    _CHANNEL_FILTERS_MTIME = mtime
    return data


# --- 追剧总名单（drama_library.json） ---
_DRAMA_LIBRARY_CACHE: Optional[List[str]] = None
_DRAMA_LIBRARY_MTIME = None
_DRAMA_LIBRARY_LAST_CHECK = 0.0
_DRAMA_LIBRARY_CHECK_INTERVAL = 5.0


def load_drama_library_terms() -> Optional[List[str]]:
    """读取追剧总名单的匹配词（标题+别名）。

    返回 None 表示总名单文件不存在（调用方回退到旧的 drama.whitelist 正则）；
    返回列表（可为空）表示以总名单为准。
    """
    global _DRAMA_LIBRARY_CACHE, _DRAMA_LIBRARY_MTIME, _DRAMA_LIBRARY_LAST_CHECK
    now = time.monotonic()
    if (now - _DRAMA_LIBRARY_LAST_CHECK) < _DRAMA_LIBRARY_CHECK_INTERVAL:
        return _DRAMA_LIBRARY_CACHE
    _DRAMA_LIBRARY_LAST_CHECK = now

    try:
        import drama_library
        fp = drama_library.library_file_path(CONFIG_DIR)
        mtime = os.path.getmtime(fp)
    except Exception:
        # 文件不存在或模块不可用：回退旧逻辑
        if _DRAMA_LIBRARY_CACHE is not None:
            _DRAMA_LIBRARY_CACHE = None
            _DRAMA_LIBRARY_MTIME = None
        return None

    if _DRAMA_LIBRARY_CACHE is not None and mtime == _DRAMA_LIBRARY_MTIME:
        return _DRAMA_LIBRARY_CACHE

    try:
        import drama_library
        data = drama_library.load_library(fp)
        terms = drama_library.match_terms(data)
    except Exception as e:
        debug_log(f"读取 drama_library.json 失败: {e}")
        return _DRAMA_LIBRARY_CACHE

    _DRAMA_LIBRARY_CACHE = terms
    _DRAMA_LIBRARY_MTIME = mtime
    return terms


def _drama_whitelist_terms(drama_rule) -> List[str]:
    """追剧白名单匹配词：优先总名单，缺失时回退旧 drama.whitelist 正则。"""
    terms = load_drama_library_terms()
    if terms is not None:
        return terms
    if isinstance(drama_rule, dict):
        return _normalize_keyword_list(drama_rule.get('whitelist'))
    return []


# --- Regex & Types ---
REAL_URL_RE = re.compile(r"https?://[^\s\"<>']+", re.IGNORECASE)
ED2K_URL_RE = re.compile(r'ed2k://\|file\|[^\s"<>]+\|/', re.IGNORECASE)
MAGNET_URL_RE = re.compile(r"magnet:\?[^\s\"<>']+", re.IGNORECASE)
# HDHive was rebranded and is now served from re0.me. Keep accepting the
# legacy hostname so links already present in Telegram history still resolve.
HDHIVE_CANONICAL_DOMAIN = "re0.me"
HDHIVE_LEGACY_DOMAIN = "hdhive.com"
HDHIVE_115_URL_RE = re.compile(
    # Support both legacy /resource/115/<slug> and current /resource/<slug>
    # links on the re0.me domain (plus historical HDHive domains).
    r"(?:(?:https?://)|(?<![A-Za-z0-9.-]))(?:www\.)?(?:re0\.me/resource/(?:115/)?[0-9A-Za-z]{16,64}|[^/\s]*hdhive\.[a-z]{2,}/resource/(?:115/)?[0-9A-Za-z]{16,64})",
    re.IGNORECASE,
)

TELEGRAM_MEDIA_CAPTION_MAX_LENGTH = 1024
TELEGRAM_TEXT_MESSAGE_MAX_LENGTH = 4096

# Resource links that may trigger a bot-side 115 transfer/offline task.
# Used to decide whether a per-channel offline_target_cid marker line
# (`cid=...`) should be appended to the copied text so the bot can route
# the download even when the copy loses Telegram's forward metadata.
RESOURCE_LINK_FOR_CID_MARKER_RE = re.compile(
    r"(?:ed2k://|magnet:\?|115\.com/s/|115cdn(?:\d+)?\.|115\.com/upload|anxia\.com)",
    re.IGNORECASE,
)


def _append_offline_cid_marker(text: str, restricted_entry: dict) -> str:
    """Append a `cid=<值>` marker line for the bot when the channel entry
    configures offline_target_cid and the message carries a resource link."""
    marker = str((restricted_entry or {}).get('offline_target_cid') or '').strip()
    if not marker:
        return text
    body = str(text or '')
    if not RESOURCE_LINK_FOR_CID_MARKER_RE.search(body):
        return text
    if re.search(rf"(?:cid|目录|目标)\s*[:=]\s*{re.escape(marker)}", body, re.IGNORECASE):
        return text
    return body.rstrip() + f"\ncid={marker}"


# --- 按钮自动点击 + 机器人回链回收 ---
# 部分受限频道改成按钮交互：卡片消息带「获取资源链接」回调按钮，点击后
# 频道机器人会私聊监控账号发真正的资源链接。auto_click_button_texts
# 配置要点击的按钮文字（子串匹配），auto_click_bot 配置回链机器人
# （用户名或数字 ID），收到的链接文本追加 cid 标记后发给转发目标。
_AUTO_CLICK_DONE = set()
_AUTO_CLICK_DONE_MAX = 5000
# 拟人化默认点击延迟区间（秒）：管理员上按钮机制就是防机器人，
# 秒点特征太明显，默认随机等 5~30 秒再点，可在频道配置里调。
AUTO_CLICK_DELAY_MIN_DEFAULT = 5.0
AUTO_CLICK_DELAY_MAX_DEFAULT = 30.0
# 待点击任务持久化：进程重启时正在睡觉的任务不会丢，启动后按剩余时间补点。
_AUTO_CLICK_PENDING_FILE = os.path.join(CONFIG_DIR, 'auto_click_pending.json')


def _load_auto_click_pending() -> list:
    try:
        with open(_AUTO_CLICK_PENDING_FILE, 'r', encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict)]
    except Exception:
        pass
    return []


def _save_auto_click_pending(items: list) -> None:
    try:
        with open(_AUTO_CLICK_PENDING_FILE, 'w', encoding='utf-8') as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception as e:
        debug_log(f" 保存待点击任务失败: {e}")


def _auto_click_pending_add(channel_id, msg_id, button_texts, planned_at) -> None:
    items = _load_auto_click_pending()
    key = (int(channel_id), int(msg_id))
    items = [i for i in items
             if (int(i.get('channel_id') or 0), int(i.get('msg_id') or 0)) != key]
    items.append({
        'channel_id': int(channel_id),
        'msg_id': int(msg_id),
        'button_texts': [str(t) for t in (button_texts or []) if str(t).strip()],
        'planned_at': float(planned_at),
    })
    _save_auto_click_pending(items)


def _auto_click_pending_remove(channel_id, msg_id) -> None:
    items = _load_auto_click_pending()
    key = (int(channel_id), int(msg_id))
    kept = [i for i in items
            if (int(i.get('channel_id') or 0), int(i.get('msg_id') or 0)) != key]
    if len(kept) != len(items):
        _save_auto_click_pending(kept)


async def _execute_delayed_auto_click(msg, button_texts, channel_id, delay, *, persist=True) -> None:
    """Sleep the given delay then click; persisted so a restart can resume it."""
    msg_id = int(getattr(msg, 'id', 0) or 0)
    if persist:
        _auto_click_pending_add(channel_id, msg_id, button_texts, time.time() + delay)
    try:
        debug_log(
            f" 自动点击等待 {delay:.1f}s 后执行 ch={channel_id} msg={msg_id}"
        )
        await asyncio.sleep(max(0.0, delay))
        await _auto_click_message_buttons(msg, button_texts, channel_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_message(f"延迟自动点击执行失败 ch={channel_id} msg={msg_id}: {e}")
    finally:
        _auto_click_pending_remove(channel_id, msg_id)


async def _delayed_auto_click(msg, button_texts, channel_id, delay_min, delay_max) -> None:
    """Pick a random human-like delay in [delay_min, delay_max], then click."""
    try:
        lo = max(0.0, float(delay_min))
        hi = max(lo, float(delay_max))
    except (TypeError, ValueError):
        lo, hi = AUTO_CLICK_DELAY_MIN_DEFAULT, AUTO_CLICK_DELAY_MAX_DEFAULT
    await _execute_delayed_auto_click(msg, button_texts, channel_id, random.uniform(lo, hi))


def _parse_hhmm(value) -> Optional[int]:
    """Parse 'HH:MM' to minutes-of-day; None when invalid."""
    m = re.match(r'^\s*(\d{1,2}):(\d{2})\s*$', str(value or ''))
    if not m:
        return None
    hh, mm = int(m.group(1)), int(m.group(2))
    if hh > 23 or mm > 59:
        return None
    return hh * 60 + mm


def _auto_click_quiet_defer_seconds(entry: dict) -> float:
    """夜间免打扰：当前处于 quiet_start~quiet_end（支持跨天）时，返回推迟到
    时段结束后再随机磨蹭 1~30 分钟的总秒数；不在时段内返回 0。
    凌晨点按钮太像机器人，真人都是睡醒才点。"""
    start = _parse_hhmm(entry.get('auto_click_quiet_start'))
    end = _parse_hhmm(entry.get('auto_click_quiet_end'))
    if start is None or end is None or start == end:
        return 0.0
    now = time.localtime()
    now_min = now.tm_hour * 60 + now.tm_min + now.tm_sec / 60.0
    if start < end:
        in_quiet = start <= now_min < end
        minutes_to_end = end - now_min if in_quiet else 0.0
    else:
        in_quiet = now_min >= start or now_min < end
        if not in_quiet:
            minutes_to_end = 0.0
        elif now_min >= start:
            minutes_to_end = (1440 - now_min) + end
        else:
            minutes_to_end = end - now_min
    if not in_quiet:
        return 0.0
    return minutes_to_end * 60 + random.uniform(60, 1800)


def _auto_click_spread_day_delay(entry: dict) -> float:
    """全天随机分散：把点击时间随机撒到「现在 ~ 今日截止」之间，当天消息
    当天点完。配了夜间免打扰时截止=当晚 quiet_start；正处于免打扰时段时
    从早上醒来（quiet_end + 磨蹭）撒到下一个 quiet_start。未配免打扰时
    截止=午夜。无规律长延迟更像真人全天随手点。"""
    now = time.localtime()
    now_min = now.tm_hour * 60 + now.tm_min + now.tm_sec / 60.0
    quiet_start = _parse_hhmm(entry.get('auto_click_quiet_start'))
    quiet_end = _parse_hhmm(entry.get('auto_click_quiet_end'))
    quiet_ok = quiet_start is not None and quiet_end is not None and quiet_start != quiet_end

    base_seconds = random.uniform(0, 300)  # 最早：几分钟内
    if quiet_ok:
        if quiet_start < quiet_end:
            in_quiet = quiet_start <= now_min < quiet_end
        else:
            in_quiet = now_min >= quiet_start or now_min < quiet_end
        if in_quiet:
            # 睡到免打扰结束 + 磨蹭 1~30 分钟，撒到下一个 quiet_start
            if quiet_start < quiet_end:
                wake_min = quiet_end - now_min
                span_min = 1440 - quiet_end + quiet_start
            else:
                if now_min >= quiet_start:
                    wake_min = (1440 - now_min) + quiet_end
                else:
                    wake_min = quiet_end - now_min
                span_min = quiet_start - quiet_end
            base_seconds = wake_min * 60 + random.uniform(60, 1800)
            deadline_seconds = base_seconds + max(0.0, span_min * 60)
        else:
            # 撒到当晚 quiet_start
            deadline_min = quiet_start - now_min if now_min < quiet_start else (1440 - now_min) + quiet_start
            deadline_seconds = deadline_min * 60
    else:
        # 撒到午夜
        deadline_seconds = (1440 - now_min) * 60
    if deadline_seconds <= base_seconds:
        return max(base_seconds, 0.0)
    return random.uniform(base_seconds, deadline_seconds)


def _auto_click_pick_delay(entry: dict) -> float:
    """Final click delay: quiet hours defer to wake-up, else random in range."""
    if (entry or {}).get('auto_click_spread_day'):
        return _auto_click_spread_day_delay(entry)
    quiet = _auto_click_quiet_defer_seconds(entry or {})
    if quiet > 0:
        return quiet
    try:
        lo = max(0.0, float(entry.get('auto_click_delay_min', AUTO_CLICK_DELAY_MIN_DEFAULT)))
        hi = max(lo, float(entry.get('auto_click_delay_max', AUTO_CLICK_DELAY_MAX_DEFAULT)))
    except (TypeError, ValueError):
        lo, hi = AUTO_CLICK_DELAY_MIN_DEFAULT, AUTO_CLICK_DELAY_MAX_DEFAULT
    return random.uniform(lo, hi)


async def _resume_pending_auto_clicks() -> None:
    """Re-schedule clicks that were pending when the process last stopped."""
    pending = _load_auto_click_pending()
    if not pending:
        return
    log_message(f"恢复 {len(pending)} 条待执行的自动点击任务。")
    for item in pending:
        try:
            channel_id = int(item.get('channel_id'))
            msg_id = int(item.get('msg_id'))
        except (TypeError, ValueError):
            continue
        texts = [str(t) for t in (item.get('button_texts') or []) if str(t).strip()]
        if not texts:
            _auto_click_pending_remove(channel_id, msg_id)
            continue
        try:
            msg = await client.get_messages(channel_id, ids=msg_id)
        except Exception as e:
            log_message(f"恢复自动点击时拉取消息失败 ch={channel_id} msg={msg_id}: {e}，丢弃该任务。")
            _auto_click_pending_remove(channel_id, msg_id)
            continue
        if not msg:
            _auto_click_pending_remove(channel_id, msg_id)
            continue
        try:
            planned_at = float(item.get('planned_at') or 0)
        except (TypeError, ValueError):
            planned_at = 0.0
        remaining = planned_at - time.time()
        if remaining < 0:
            remaining = random.uniform(1.0, 5.0)
        asyncio.create_task(
            _execute_delayed_auto_click(msg, texts, channel_id, remaining, persist=False)
        )


async def _auto_click_message_buttons(msg, button_texts, channel_id) -> bool:
    """Click the first inline callback button whose text matches one of the
    configured strings. Returns True when a click was performed."""
    targets = [str(t).strip().lower() for t in (button_texts or []) if str(t).strip()]
    if not targets:
        return False
    buttons = getattr(msg, 'buttons', None)
    if not buttons:
        return False
    key = (int(channel_id), int(getattr(msg, 'id', 0) or 0))
    if key in _AUTO_CLICK_DONE:
        return False
    for r, row in enumerate(buttons):
        for c, button in enumerate(row or []):
            text = str(getattr(button, 'text', '') or '').lower()
            if not text or not any(t in text for t in targets):
                continue
            try:
                await msg.click(i=r, j=c)
            except Exception as e:
                log_message(
                    f"自动点击按钮失败 ch={channel_id} msg={getattr(msg, 'id', '-')} "
                    f"text={text!r}: {e}"
                )
                continue
            if len(_AUTO_CLICK_DONE) >= _AUTO_CLICK_DONE_MAX:
                _AUTO_CLICK_DONE.clear()
            _AUTO_CLICK_DONE.add(key)
            log_message(
                f"已自动点击按钮 ch={channel_id} msg={getattr(msg, 'id', '-')} text={text!r}"
            )
            return True
    return False


def _auto_click_bot_entries() -> list:
    """Restricted channel entries that enabled button auto-click with a bot."""
    return [
        entry for entry in (current_config.get('restricted_channels') or [])
        if str(entry.get('auto_click_bot') or '').strip()
        and entry.get('enabled', True) is not False
    ]


async def _handle_auto_click_bot_reply(event, msg) -> bool:
    """Relay a resource-link private reply from an auto-click bot to the
    channel's forward targets, appending the offline_target_cid marker so
    the bot routes the download. Returns True when the message was handled."""
    if not getattr(event, 'is_private', False):
        return False
    entries = _auto_click_bot_entries()
    if not entries:
        return False

    sender_id = getattr(msg, 'sender_id', None)
    sender = getattr(msg, 'sender', None)
    sender_username = str(getattr(sender, 'username', '') or '').lower()

    def _match(entry) -> bool:
        ref = str(entry.get('auto_click_bot') or '').strip().lstrip('@').lower()
        if not ref:
            return False
        if ref.isdigit():
            return sender_id is not None and str(sender_id) == ref
        return bool(sender_username) and sender_username == ref

    matched = None
    for entry in entries:
        if _match(entry):
            matched = entry
            break
    if matched is None and sender is None:
        # 需要按用户名比对但 sender 未缓存时，拉取一次再比对。
        try:
            sender = await event.get_sender()
            sender_username = str(getattr(sender, 'username', '') or '').lower()
        except Exception:
            sender_username = ''
        for entry in entries:
            if _match(entry):
                matched = entry
                break
    if matched is None:
        return False

    text = str(getattr(msg, 'message', '') or '').strip()
    if not text or not RESOURCE_LINK_FOR_CID_MARKER_RE.search(text):
        debug_log(
            f" 自动点击机器人 {matched.get('auto_click_bot')} 的私聊消息不含资源链接，忽略 msg={getattr(msg, 'id', '-')}"
        )
        return True

    targets = matched.get('target_user_ids') or []
    if not targets:
        log_message(
            f"机器人 {matched.get('auto_click_bot')} 回复了资源链接，但频道 "
            f"{matched.get('channel_id')} 未配置转发目标，跳过。"
        )
        return True

    out_text = _append_offline_cid_marker(text, matched)
    for target in targets:
        try:
            target_entity = await client.get_entity(target)
            await reliable_action(
                f"转发机器人回链到 {target}",
                client.send_message,
                target_entity,
                out_text,
            )
            log_message(
                f"已将机器人 {matched.get('auto_click_bot')} 的资源链接转发到 {target} "
                f"（频道 {matched.get('channel_id')}，cid 标记: {matched.get('offline_target_cid') or '无'}）。"
            )
        except Exception as e:
            log_message(f"转发机器人回链到 {target} 失败: {e}")
    return True


@dataclass(frozen=True)
class HdhiveLinkHit:
    hdhive_url: str
    display_text: str
    source: str


def _extract_hdhive_slug(hdhive_url: str) -> Optional[str]:
    if not hdhive_url:
        return None
    m = re.search(r"/resource/(?:115/)?([0-9A-Za-z]{16,64})(?:[/?#]|$)", hdhive_url)
    if m:
        return m.group(1)
    # Best-effort fallback
    tail = hdhive_url.rstrip('/').split('/')[-1]
    tail = tail.split('?', 1)[0].split('#', 1)[0]
    return tail or None


_hdhive_resolve_cache: Dict[str, Tuple[float, Optional[str]]] = {}
_HDHIVE_CACHE_TTL_SECONDS = 6 * 60 * 60
_HDHIVE_NEGATIVE_CACHE_TTL_SECONDS = 5 * 60
_HDHIVE_UNLOCK_RECENT_REUSE_SECONDS = 2 * 60 * 60
_HDHIVE_UNLOCK_INFLIGHT_WAIT_SECONDS = 180
_HDHIVE_UNLOCK_INFLIGHT_LOCK = threading.Lock()
_HDHIVE_UNLOCK_INFLIGHT: Dict[str, dict] = {}
_HDHIVE_UNLOCK_EPISODE_STATE_LOCK = threading.Lock()
_HDHIVE_UNLOCK_EPISODE_STATE_CACHE: Optional[Dict[str, dict]] = None
_HDHIVE_UNLOCK_EPISODE_STATE_MAX_ITEMS = 3000
_album_folder_cache: Dict[int, str] = {}

_download_attempt_timestamps: Dict[int, deque] = {}
_download_dedup_cache: Dict[str, float] = {}
_download_risk_stats = {
    'blocked_total': 0,
    'reasons': {},
    'last_blocked_reason': '',
    'last_blocked_at': '',
}

_download_queue_stats = {
    'queue_size': 0,
    'maxsize': 0,
    'queued_total': 0,
    'dropped_total': 0,
    'last_queued_at': '',
    'last_dropped_at': '',
    'last_drop_reason': '',
    'last_alert_at': '',
    'config_concurrency': 0,
    'effective_concurrency': 0,
    'throttle_active': False,
    'throttle_target_concurrency': 0,
    'throttle_threshold': 0,
    'throttle_recover_threshold': 0,
    'last_throttle_at': '',
    'last_throttle_reason': '',
    'updated_at': '',
}


def _load_hdhive_unlock_episode_state() -> Dict[str, dict]:
    global _HDHIVE_UNLOCK_EPISODE_STATE_CACHE
    with _HDHIVE_UNLOCK_EPISODE_STATE_LOCK:
        if isinstance(_HDHIVE_UNLOCK_EPISODE_STATE_CACHE, dict):
            return _HDHIVE_UNLOCK_EPISODE_STATE_CACHE

        state: Dict[str, dict] = {}
        try:
            if os.path.exists(HDHIVE_UNLOCK_EPISODE_STATE_FILE):
                with open(HDHIVE_UNLOCK_EPISODE_STATE_FILE, 'r', encoding='utf-8') as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    resources = raw.get("resources")
                    if isinstance(resources, dict):
                        for key, value in resources.items():
                            if isinstance(key, str) and key.strip() and isinstance(value, dict):
                                state[key.strip()] = dict(value)
                    else:
                        # Backward compatibility: allow flat {slug: {...}} structure.
                        for key, value in raw.items():
                            if isinstance(key, str) and key.strip() and isinstance(value, dict):
                                state[key.strip()] = dict(value)
        except Exception:
            state = {}

        _HDHIVE_UNLOCK_EPISODE_STATE_CACHE = state
        return _HDHIVE_UNLOCK_EPISODE_STATE_CACHE


def _persist_hdhive_unlock_episode_state() -> None:
    with _HDHIVE_UNLOCK_EPISODE_STATE_LOCK:
        state = _HDHIVE_UNLOCK_EPISODE_STATE_CACHE if isinstance(_HDHIVE_UNLOCK_EPISODE_STATE_CACHE, dict) else {}
        if len(state) > _HDHIVE_UNLOCK_EPISODE_STATE_MAX_ITEMS:
            try:
                items = sorted(
                    state.items(),
                    key=lambda kv: float((kv[1] or {}).get("updated_at") or 0),
                    reverse=True,
                )[:_HDHIVE_UNLOCK_EPISODE_STATE_MAX_ITEMS]
                state = {k: v for k, v in items}
                _HDHIVE_UNLOCK_EPISODE_STATE_CACHE.clear()
                _HDHIVE_UNLOCK_EPISODE_STATE_CACHE.update(state)
            except Exception:
                pass

        payload = {"resources": state}
    try:
        _atomic_write_json(HDHIVE_UNLOCK_EPISODE_STATE_FILE, payload, indent=2)
    except Exception:
        pass


def _get_hdhive_unlock_episode_entry(slug: str) -> dict:
    key = str(slug or "").strip()
    if not key:
        return {}
    state = _load_hdhive_unlock_episode_state()
    entry = state.get(key)
    return dict(entry) if isinstance(entry, dict) else {}


def _set_hdhive_unlock_episode_entry(
    slug: str,
    *,
    episode_marker: str,
    title: str = "",
    resolved_url: str = "",
    unlock_points: Optional[int] = None,
    resolve_note: str = "",
) -> None:
    key = str(slug or "").strip()
    marker = str(episode_marker or "").strip()
    resolved = str(resolved_url or "").strip()
    if not key:
        return
    if not marker and not resolved:
        return
    state = _load_hdhive_unlock_episode_state()
    with _HDHIVE_UNLOCK_EPISODE_STATE_LOCK:
        current = state.get(key) if isinstance(state.get(key), dict) else {}
        updated = dict(current or {})
        if marker:
            updated["episode_marker"] = marker
        if isinstance(title, str) and title.strip():
            updated["title"] = title.strip()[:220]
        if resolved:
            updated["resolved_url"] = resolved
        parsed_points = _coerce_hdhive_unlock_points(unlock_points)
        if parsed_points is not None:
            updated["unlock_points"] = parsed_points
        elif resolved:
            updated.pop("unlock_points", None)
        if isinstance(resolve_note, str) and resolve_note.strip():
            updated["resolve_note"] = resolve_note.strip()[:800]
        elif resolved:
            updated.pop("resolve_note", None)
        updated["updated_at"] = float(time.time())
        state[key] = updated
    _persist_hdhive_unlock_episode_state()


def _get_hdhive_recent_unlocked_url(slug: str) -> str:
    key = str(slug or "").strip()
    if not key:
        return ""
    entry = _get_hdhive_unlock_episode_entry(key)
    if str(entry.get("episode_marker") or "").strip():
        return ""
    resolved = str(entry.get("resolved_url") or "").strip()
    if not resolved:
        return ""
    try:
        updated_at = float(entry.get("updated_at") or 0)
    except Exception:
        updated_at = 0.0
    if updated_at <= 0:
        return ""
    if (time.time() - updated_at) > _HDHIVE_UNLOCK_RECENT_REUSE_SECONDS:
        return ""
    return resolved


def _get_hdhive_recent_unlocked_result(slug: str) -> Tuple[str, str]:
    resolved = _get_hdhive_recent_unlocked_url(slug)
    if not resolved:
        return "", ""
    entry = _get_hdhive_unlock_episode_entry(slug)
    note = str(entry.get("resolve_note") or "").strip()
    points = _coerce_hdhive_unlock_points(entry.get("unlock_points"))
    if points is not None:
        note = _append_hdhive_unlock_points_note(note, points)
    return resolved, note


def _hdhive_unlock_inflight_key(slug: str, fallback_url: str = "") -> str:
    key = str(slug or "").strip()
    if key:
        return key
    return str(fallback_url or "").strip()


def _begin_hdhive_unlock_inflight(key: str) -> Tuple[bool, Optional[dict]]:
    clean_key = str(key or "").strip()
    if not clean_key:
        return True, None
    with _HDHIVE_UNLOCK_INFLIGHT_LOCK:
        existing = _HDHIVE_UNLOCK_INFLIGHT.get(clean_key)
        if isinstance(existing, dict):
            return False, existing
        entry = {"event": threading.Event(), "result": None}
        _HDHIVE_UNLOCK_INFLIGHT[clean_key] = entry
        return True, entry


def _finish_hdhive_unlock_inflight(key: str, entry: Optional[dict], result: Tuple[Optional[str], str]) -> None:
    clean_key = str(key or "").strip()
    if not clean_key or not isinstance(entry, dict):
        return
    with _HDHIVE_UNLOCK_INFLIGHT_LOCK:
        entry["result"] = result
        event = entry.get("event")
        if isinstance(event, threading.Event):
            event.set()
        if _HDHIVE_UNLOCK_INFLIGHT.get(clean_key) is entry:
            _HDHIVE_UNLOCK_INFLIGHT.pop(clean_key, None)


def _wait_hdhive_unlock_inflight(entry: Optional[dict]) -> Optional[Tuple[Optional[str], str]]:
    if not isinstance(entry, dict):
        return None
    event = entry.get("event")
    if not isinstance(event, threading.Event):
        return None
    event.wait(_HDHIVE_UNLOCK_INFLIGHT_WAIT_SECONDS)
    result = entry.get("result")
    if isinstance(result, tuple) and len(result) == 2:
        return result
    return None


def _persist_download_risk_stats():
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(DOWNLOAD_RISK_STATS_FILE, 'w', encoding='utf-8') as f:
            json.dump(_download_risk_stats, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _record_download_risk_block(reason: str):
    reason_key = (reason or 'unknown').strip()
    _download_risk_stats['blocked_total'] = int(_download_risk_stats.get('blocked_total', 0)) + 1
    reasons = _download_risk_stats.setdefault('reasons', {})
    reasons[reason_key] = int(reasons.get(reason_key, 0)) + 1
    _download_risk_stats['last_blocked_reason'] = reason_key
    _download_risk_stats['last_blocked_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    _persist_download_risk_stats()


def _persist_download_queue_stats():
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(DOWNLOAD_QUEUE_STATS_FILE, 'w', encoding='utf-8') as f:
            json.dump(_download_queue_stats, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _update_download_queue_stats(
    action: str,
    *,
    queue_size: Optional[int] = None,
    reason: str = "",
    apply_throttle: bool = True,
) -> None:
    if queue_size is None:
        try:
            queue_size = download_queue.qsize()
        except Exception:
            queue_size = 0
    _download_queue_stats['queue_size'] = int(queue_size or 0)
    _download_queue_stats['maxsize'] = int(DOWNLOAD_QUEUE_MAXSIZE or 0)
    now_str = time.strftime('%Y-%m-%d %H:%M:%S')
    action = (action or '').strip().lower()
    if action == 'enqueue':
        _download_queue_stats['queued_total'] = int(_download_queue_stats.get('queued_total', 0)) + 1
        _download_queue_stats['last_queued_at'] = now_str
    elif action == 'drop':
        _download_queue_stats['dropped_total'] = int(_download_queue_stats.get('dropped_total', 0)) + 1
        _download_queue_stats['last_dropped_at'] = now_str
        _download_queue_stats['last_drop_reason'] = (reason or '').strip()
    if apply_throttle:
        try:
            _maybe_auto_throttle(int(queue_size or 0))
        except Exception:
            pass

    throttle_cfg = _get_download_queue_throttle_config(current_config if isinstance(current_config, dict) else {})
    _download_queue_stats['config_concurrency'] = int(CONFIG_DOWNLOAD_CONCURRENCY or 0)
    _download_queue_stats['effective_concurrency'] = int(DOWNLOAD_CONCURRENCY or 0)
    _download_queue_stats['throttle_active'] = bool(
        DOWNLOAD_CONCURRENCY_OVERRIDE is not None and DOWNLOAD_CONCURRENCY_OVERRIDE < CONFIG_DOWNLOAD_CONCURRENCY
    )
    _download_queue_stats['throttle_target_concurrency'] = int(DOWNLOAD_CONCURRENCY_OVERRIDE or 0)
    _download_queue_stats['throttle_threshold'] = int(throttle_cfg.get('threshold', 0) or 0)
    _download_queue_stats['throttle_recover_threshold'] = int(throttle_cfg.get('recover_threshold', 0) or 0)
    _download_queue_stats['updated_at'] = now_str
    _persist_download_queue_stats()


def _parse_notify_targets(raw: str) -> List:
    items = []
    for part in re.split(r'[,\n]+', str(raw or '')):
        value = (part or '').strip()
        if not value:
            continue
        if value.isdigit():
            items.append(int(value))
        else:
            items.append(value)
    return items


def _get_download_queue_alert_config(cfg: dict) -> dict:
    alert_cfg = {}
    if isinstance(cfg, dict):
        alert_cfg = cfg.get('download_queue_alert') if isinstance(cfg.get('download_queue_alert'), dict) else {}
    enabled = bool(alert_cfg.get('enabled', False))
    threshold = int(alert_cfg.get('threshold', 100) or 100)
    cooldown = int(alert_cfg.get('cooldown_seconds', 600) or 600)
    notify_ids_raw = (alert_cfg.get('notify_user_ids') or '').strip()
    if not notify_ids_raw:
        notify_ids_raw = (cfg.get('self_service_notify_user_ids') or cfg.get('self_service_target_user_ids') or '').strip() if isinstance(cfg, dict) else ''
    targets = _parse_notify_targets(notify_ids_raw)
    return {
        'enabled': enabled,
        'threshold': max(1, threshold),
        'cooldown_seconds': max(30, cooldown),
        'targets': targets,
    }


def _get_download_queue_throttle_config(cfg: dict) -> dict:
    throttle_cfg = {}
    if isinstance(cfg, dict):
        throttle_cfg = cfg.get('download_queue_throttle') if isinstance(cfg.get('download_queue_throttle'), dict) else {}

    enabled = bool(throttle_cfg.get('enabled', True))
    threshold = int(throttle_cfg.get('threshold', 0) or 0)
    if threshold <= 0:
        threshold = int(_get_download_queue_alert_config(cfg).get('threshold', 100) or 100)

    min_concurrency = int(throttle_cfg.get('min_concurrency', 1) or 1)
    recover_threshold = int(throttle_cfg.get('recover_threshold', 0) or 0)
    if recover_threshold <= 0 or recover_threshold >= threshold:
        recover_threshold = max(1, int(threshold * 0.7))
        if recover_threshold >= threshold:
            recover_threshold = max(1, threshold - 1)

    return {
        'enabled': enabled,
        'threshold': max(1, threshold),
        'recover_threshold': max(0, recover_threshold),
        'min_concurrency': max(1, min_concurrency),
    }


def _compute_throttled_concurrency(queue_size: int, base_concurrency: int, threshold: int, min_concurrency: int) -> Optional[int]:
    if queue_size < threshold:
        return None
    if base_concurrency <= 1:
        return None
    if threshold <= 0:
        return None
    desired = int((base_concurrency * threshold) // max(queue_size, 1))
    desired = max(min_concurrency, min(base_concurrency, desired))
    if desired >= base_concurrency:
        return None
    return max(1, desired)


def _maybe_auto_throttle(queue_size: int) -> None:
    cfg = _get_download_queue_throttle_config(current_config if isinstance(current_config, dict) else {})
    if not cfg.get('enabled'):
        if DOWNLOAD_CONCURRENCY_OVERRIDE is not None:
            _set_download_concurrency_override(
                None,
                queue_size=queue_size,
                threshold=int(cfg.get('threshold', 0) or 0),
                announce=False,
                reason="自动降速已关闭",
                persist_stats=False,
            )
        return

    base = int(CONFIG_DOWNLOAD_CONCURRENCY or 0)
    threshold = int(cfg.get('threshold', 0) or 0)
    recover_threshold = int(cfg.get('recover_threshold', 0) or 0)
    min_concurrency = int(cfg.get('min_concurrency', 1) or 1)

    if base <= 1:
        if DOWNLOAD_CONCURRENCY_OVERRIDE is not None:
            _set_download_concurrency_override(
                None,
                queue_size=queue_size,
                threshold=threshold,
                announce=False,
                reason="并发已是最低值",
                persist_stats=False,
            )
        return

    if queue_size >= threshold:
        desired = _compute_throttled_concurrency(queue_size, base, threshold, min_concurrency)
        if desired is None:
            if DOWNLOAD_CONCURRENCY_OVERRIDE is not None:
                _set_download_concurrency_override(
                    None,
                    queue_size=queue_size,
                    threshold=threshold,
                    announce=False,
                    reason="无需降速",
                    persist_stats=False,
                )
            return
        if DOWNLOAD_CONCURRENCY_OVERRIDE != desired:
            _set_download_concurrency_override(
                desired,
                queue_size=queue_size,
                threshold=threshold,
                announce=True,
                reason=f"队列积压 {queue_size}/{DOWNLOAD_QUEUE_MAXSIZE}",
                persist_stats=False,
            )
        return

    if queue_size <= recover_threshold and DOWNLOAD_CONCURRENCY_OVERRIDE is not None:
        _set_download_concurrency_override(
            None,
            queue_size=queue_size,
            threshold=threshold,
            announce=True,
            reason=f"队列回落 {queue_size}/{DOWNLOAD_QUEUE_MAXSIZE}",
            persist_stats=False,
        )


def _schedule_download_queue_alert(queue_size: int) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    cfg = _get_download_queue_alert_config(current_config if isinstance(current_config, dict) else {})
    if not cfg.get('enabled'):
        return
    if queue_size < cfg.get('threshold', 0):
        return
    targets = cfg.get('targets') or []
    if not targets:
        return
    now_ts = time.time()
    last_alert_ts = float(_download_queue_stats.get('last_alert_ts', 0) or 0)
    if now_ts - last_alert_ts < cfg.get('cooldown_seconds', 600):
        return
    _download_queue_stats['last_alert_ts'] = now_ts
    _download_queue_stats['last_alert_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    _persist_download_queue_stats()
    message = (
        f"⚠️ 下载队列积压: {queue_size}/{DOWNLOAD_QUEUE_MAXSIZE}\n"
        f"时间: {_download_queue_stats.get('last_alert_at')}"
    )
    loop.create_task(_send_download_queue_alert(targets, message))


async def _send_download_queue_alert(targets: List, message: str) -> None:
    if not targets:
        return
    if not client or not client.is_connected():
        return
    for tid in targets:
        try:
            await client.send_message(tid, message)
        except Exception as e:
            log_message(f"下载队列告警发送失败: target={tid} err={e}")


def _get_download_risk_control_config() -> Dict[str, float]:
    risk_cfg = (current_config or {}).get('download_risk_control', {}) if isinstance(current_config, dict) else {}
    if not isinstance(risk_cfg, dict):
        risk_cfg = {}

    enabled = bool(risk_cfg.get('enabled', True))
    per_channel_max = int(risk_cfg.get('per_channel_max_downloads_per_minute', 6) or 0)
    duplicate_cooldown = int(risk_cfg.get('duplicate_cooldown_seconds', 300) or 0)
    max_single_file_size_mb = int(risk_cfg.get('max_single_file_size_mb', 4096) or 0)
    min_free_space_gb = float(risk_cfg.get('min_free_space_gb', 5) or 0)
    timeout_dynamic_enabled = bool(risk_cfg.get('download_timeout_dynamic_enabled', True))
    timeout_base_seconds = int(risk_cfg.get('download_timeout_base_seconds', 1800) or 0)
    timeout_max_seconds = int(risk_cfg.get('download_timeout_max_seconds', 10800) or 0)
    timeout_buffer_seconds = int(risk_cfg.get('download_timeout_buffer_seconds', 300) or 0)
    timeout_min_speed_mb_s = float(risk_cfg.get('download_timeout_min_speed_mb_s', 1.0) or 0)

    return {
        'enabled': enabled,
        'per_channel_max_downloads_per_minute': max(0, per_channel_max),
        'duplicate_cooldown_seconds': max(0, duplicate_cooldown),
        'max_single_file_size_mb': max(0, max_single_file_size_mb),
        'min_free_space_gb': max(0.0, min_free_space_gb),
        'download_timeout_dynamic_enabled': timeout_dynamic_enabled,
        'download_timeout_base_seconds': max(60, timeout_base_seconds),
        'download_timeout_max_seconds': max(60, timeout_max_seconds),
        'download_timeout_buffer_seconds': max(0, timeout_buffer_seconds),
        'download_timeout_min_speed_mb_s': max(0.1, timeout_min_speed_mb_s),
    }


def _compute_download_timeout_seconds(expected_size: int) -> int:
    cfg = _get_download_risk_control_config()
    base_timeout = int(cfg.get('download_timeout_base_seconds', 1800) or 1800)
    max_timeout = int(cfg.get('download_timeout_max_seconds', 10800) or 10800)
    buffer_seconds = int(cfg.get('download_timeout_buffer_seconds', 300) or 300)
    min_speed_mb_s = float(cfg.get('download_timeout_min_speed_mb_s', 1.0) or 1.0)
    dynamic_enabled = bool(cfg.get('download_timeout_dynamic_enabled', True))

    if max_timeout < base_timeout:
        max_timeout = base_timeout

    if (not dynamic_enabled) or expected_size <= 0:
        return max(60, min(base_timeout, max_timeout))

    expected_seconds = int((expected_size / (1024 * 1024)) / min_speed_mb_s) + buffer_seconds
    timeout = max(base_timeout, expected_seconds)
    timeout = min(timeout, max_timeout)
    return max(60, timeout)


def _build_download_fingerprint(msg, restricted_channel_id: int) -> str:
    document = getattr(msg, 'document', None)
    if document and getattr(document, 'id', None):
        return f"ch:{restricted_channel_id}:doc:{document.id}:{getattr(document, 'size', 0)}"

    video = getattr(msg, 'video', None)
    if video and getattr(video, 'id', None):
        return f"ch:{restricted_channel_id}:video:{video.id}:{getattr(video, 'size', 0)}"

    photo = getattr(msg, 'photo', None)
    if photo and getattr(photo, 'id', None):
        return f"ch:{restricted_channel_id}:photo:{photo.id}"

    grouped_id = getattr(msg, 'grouped_id', None)
    if grouped_id:
        return f"ch:{restricted_channel_id}:group:{grouped_id}:msg:{msg.id}"

    return f"ch:{restricted_channel_id}:msg:{msg.id}"


def _cleanup_download_risk_state(now_ts: float, window_seconds: int, dedup_cooldown_seconds: int):
    for channel_id in list(_download_attempt_timestamps.keys()):
        ts_queue = _download_attempt_timestamps.get(channel_id)
        if not ts_queue:
            _download_attempt_timestamps.pop(channel_id, None)
            continue
        while ts_queue and (now_ts - ts_queue[0]) > window_seconds:
            ts_queue.popleft()
        if not ts_queue:
            _download_attempt_timestamps.pop(channel_id, None)

    if dedup_cooldown_seconds <= 0:
        return
    expire_before = now_ts - dedup_cooldown_seconds
    for fp in list(_download_dedup_cache.keys()):
        if _download_dedup_cache.get(fp, 0) < expire_before:
            _download_dedup_cache.pop(fp, None)


def _check_download_risk_controls(*, restricted_channel_id: int, download_directory: str, msg, expected_size: int) -> Tuple[bool, str, int]:
    cfg = _get_download_risk_control_config()
    if not cfg.get('enabled'):
        return True, '', 0

    now_ts = time.time()
    window_seconds = 60
    per_channel_max = int(cfg.get('per_channel_max_downloads_per_minute', 0) or 0)
    dedup_cooldown_seconds = int(cfg.get('duplicate_cooldown_seconds', 0) or 0)
    max_single_file_size_mb = int(cfg.get('max_single_file_size_mb', 0) or 0)
    min_free_space_gb = float(cfg.get('min_free_space_gb', 0) or 0)

    _cleanup_download_risk_state(now_ts, window_seconds, dedup_cooldown_seconds)

    def blocked(reason: str, retry_after: int = 0) -> Tuple[bool, str, int]:
        _record_download_risk_block(reason)
        return False, reason, max(0, int(retry_after or 0))

    if max_single_file_size_mb > 0 and expected_size > 0:
        max_size_bytes = max_single_file_size_mb * 1024 * 1024
        if expected_size > max_size_bytes:
            return blocked(f"文件体积超限: {expected_size / (1024 * 1024):.1f}MB > {max_single_file_size_mb}MB")

    if min_free_space_gb > 0 and download_directory:
        try:
            _, _, free_bytes = shutil.disk_usage(download_directory)
            min_free_bytes = int(min_free_space_gb * 1024 * 1024 * 1024)
            if free_bytes < min_free_bytes:
                return blocked(
                    f"磁盘剩余空间不足: {free_bytes / (1024 ** 3):.2f}GB < {min_free_space_gb:.2f}GB"
                )
        except Exception as e:
            log_message(f"下载风控: 磁盘空间检查失败，继续下载。原因: {e}", level="DEBUG")

    if per_channel_max > 0:
        channel_queue = _download_attempt_timestamps.setdefault(restricted_channel_id, deque())
        while channel_queue and (now_ts - channel_queue[0]) > window_seconds:
            channel_queue.popleft()
        if len(channel_queue) >= per_channel_max:
            oldest_ts = channel_queue[0] if channel_queue else now_ts
            retry_after = max(1, int(window_seconds - (now_ts - oldest_ts)) + 1)
            return blocked(f"频道每分钟下载上限触发: {len(channel_queue)}/{per_channel_max}", retry_after=retry_after)

    if dedup_cooldown_seconds > 0:
        fingerprint = _build_download_fingerprint(msg, restricted_channel_id)
        last_ts = _download_dedup_cache.get(fingerprint)
        if last_ts and (now_ts - last_ts) < dedup_cooldown_seconds:
            remaining = max(1, int(dedup_cooldown_seconds - (now_ts - last_ts)) + 1)
            return blocked(f"重复下载冷却中，剩余 {remaining}s", retry_after=remaining)
        _download_dedup_cache[fingerprint] = now_ts

    if per_channel_max > 0:
        _download_attempt_timestamps[restricted_channel_id].append(now_ts)

    return True, '', 0


def _resolve_non_conflicting_path(file_path: str, msg_id: int) -> str:
    """避免同名覆盖：若目标文件已存在，附加消息ID和序号。"""
    if not os.path.exists(file_path):
        return file_path

    directory, filename = os.path.split(file_path)
    base, ext = os.path.splitext(filename)

    candidate = os.path.join(directory, f"{base}_msg{msg_id}{ext}")
    if not os.path.exists(candidate):
        return candidate

    index = 1
    while True:
        candidate = os.path.join(directory, f"{base}_msg{msg_id}_{index}{ext}")
        if not os.path.exists(candidate):
            return candidate
        index += 1


def _extract_document_filename(msg) -> str:
    document = _get_primary_document(msg)
    if not document:
        return ''
    try:
        for attr in getattr(document, 'attributes', []) or []:
            file_name = getattr(attr, 'file_name', None)
            if file_name:
                return str(file_name)
    except Exception:
        pass
    return ''


def _get_primary_document(msg):
    document = getattr(msg, 'document', None)
    if document:
        return document

    media = getattr(msg, 'media', None)
    if isinstance(media, MessageMediaDocument):
        return getattr(media, 'document', None)

    if isinstance(media, MessageMediaWebPage):
        webpage = getattr(media, 'webpage', None)
        return getattr(webpage, 'document', None)

    return None


def _is_video_like_message(msg) -> bool:
    if getattr(msg, 'video', None) or getattr(msg, 'video_note', None) or getattr(msg, 'gif', None):
        return True

    document = _get_primary_document(msg)

    if not document:
        return False

    mime_type = (getattr(document, 'mime_type', '') or '').lower()
    if mime_type.startswith('video/'):
        return True

    try:
        for attr in getattr(document, 'attributes', []) or []:
            if attr.__class__.__name__ == 'DocumentAttributeVideo':
                return True
            if attr.__class__.__name__ == 'DocumentAttributeAnimated':
                return True
    except Exception:
        pass

    filename = _extract_document_filename(msg).lower()
    if filename:
        video_exts = ('.mp4', '.mkv', '.mov', '.webm', '.avi', '.flv', '.mpeg', '.mpg', '.m4v', '.3gp', '.gif')
        if filename.endswith(video_exts):
            return True

    if mime_type in ('image/gif', 'application/x-mpegurl'):
        return True

    return False


def _build_media_trace(msg) -> str:
    """构建可读的媒体追踪信息，便于定位漏检。"""
    try:
        media = getattr(msg, 'media', None)
        media_cls = media.__class__.__name__ if media else 'None'
        document = _get_primary_document(msg)
        mime_type = (getattr(document, 'mime_type', '') or '') if document else ''
        attributes = []
        if document and getattr(document, 'attributes', None):
            attributes = [a.__class__.__name__ for a in document.attributes]
        file_name = _extract_document_filename(msg)

        return (
            f"media={media_cls}, mime={mime_type or '-'}, attrs={attributes or []}, "
            f"file={file_name or '-'}, flags=(video={bool(getattr(msg, 'video', None))},"
            f" video_note={bool(getattr(msg, 'video_note', None))}, gif={bool(getattr(msg, 'gif', None))},"
            f" photo={bool(getattr(msg, 'photo', None))}, audio={bool(getattr(msg, 'audio', None) or getattr(msg, 'voice', None))})"
        )
    except Exception as e:
        return f"trace_build_failed={e}"


def _get_hdhive_base_url() -> str:
    try:
        base_url = (current_config or {}).get('hdhive_base_url', '')  # type: ignore[name-defined]
    except Exception:
        base_url = ''
    base_url = (base_url or 'https://re0.me').strip()
    if not base_url:
        base_url = 'https://re0.me'
    return base_url.rstrip('/')


def _get_hdhive_open_api_key() -> str:
    try:
        return ((current_config or {}).get('hdhive_open_api_key', '') or '').strip()  # type: ignore[name-defined]
    except Exception:
        return ''


def _get_hdhive_open_api_tokens(config_obj: Optional[dict] = None) -> Tuple[str, str]:
    try:
        cfg = config_obj if isinstance(config_obj, dict) else (current_config or {})  # type: ignore[name-defined]
    except Exception:
        cfg = {}
    return (
        str((cfg or {}).get('hdhive_open_api_access_token') or '').strip(),
        str((cfg or {}).get('hdhive_open_api_refresh_token') or '').strip(),
    )


def _persist_hdhive_open_api_tokens(access_token: str = '', refresh_token: str = '') -> None:
    access_token = str(access_token or '').strip()
    refresh_token = str(refresh_token or '').strip()
    if not access_token and not refresh_token:
        return
    with _HDHIVE_OPEN_API_TOKEN_LOCK:
        try:
            cfg = current_config if isinstance(current_config, dict) else load_config()  # type: ignore[name-defined]
        except Exception:
            cfg = load_config()
        changed = False
        if access_token and access_token != str(cfg.get('hdhive_open_api_access_token') or ''):
            cfg['hdhive_open_api_access_token'] = access_token
            changed = True
        if refresh_token and refresh_token != str(cfg.get('hdhive_open_api_refresh_token') or ''):
            cfg['hdhive_open_api_refresh_token'] = refresh_token
            changed = True
        if changed:
            save_config(cfg)


def _reserve_hdhive_open_api_slot(
    url: str,
    api_key: str,
    *,
    now_ts: Optional[float] = None,
    window_seconds: int = _HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS,
    max_requests: int = _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
) -> float:
    token = str(api_key or "").strip()
    if not token:
        return 0.0
    base = str(url or "").strip().lower()
    if "/api/open" in base:
        base = base.split("/api/open", 1)[0]
    key = (base, token)
    now = float(now_ts) if now_ts is not None else time.monotonic()
    window = max(1, int(window_seconds or 60))
    cap = max(1, int(max_requests or 3))
    cutoff = now - window

    with _HDHIVE_OPEN_API_RATE_LIMIT_LOCK:
        history = _HDHIVE_OPEN_API_RATE_LIMIT_CACHE.get(key, [])
        history = [ts for ts in history if ts >= cutoff]
        if len(history) < cap:
            history.append(now)
            _HDHIVE_OPEN_API_RATE_LIMIT_CACHE[key] = history
            return 0.0
        oldest = min(history) if history else now
        _HDHIVE_OPEN_API_RATE_LIMIT_CACHE[key] = history
        return max(0.0, window - (now - oldest))


def _wait_for_hdhive_open_api_slot(url: str, api_key: str) -> None:
    while True:
        wait_seconds = _reserve_hdhive_open_api_slot(
            url,
            api_key,
            max_requests=_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
        )
        if wait_seconds <= 0:
            return
        time.sleep(min(60.0, wait_seconds + 0.05))


def _hdhive_open_api_backoff_key(url: str, api_key: str) -> Tuple[str, str]:
    token = str(api_key or "").strip()
    base = str(url or "").strip().lower()
    if "/api/open" in base:
        base = base.split("/api/open", 1)[0]
    return base, token


def _get_hdhive_open_api_backoff_seconds(url: str, api_key: str, *, now_ts: Optional[float] = None) -> int:
    key = _hdhive_open_api_backoff_key(url, api_key)
    if not key[1]:
        return 0
    now = float(now_ts) if now_ts is not None else time.time()
    with _HDHIVE_OPEN_API_BACKOFF_LOCK:
        until_ts = float(_HDHIVE_OPEN_API_BACKOFF_CACHE.get(key) or 0)
        if until_ts <= now:
            _HDHIVE_OPEN_API_BACKOFF_CACHE.pop(key, None)
            return 0
        return int(max(1, round(until_ts - now)))


def _set_hdhive_open_api_backoff(url: str, api_key: str, seconds: int) -> None:
    key = _hdhive_open_api_backoff_key(url, api_key)
    if not key[1]:
        return
    wait_seconds = max(1, min(int(seconds or 0), _HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS))
    with _HDHIVE_OPEN_API_BACKOFF_LOCK:
        current_until = float(_HDHIVE_OPEN_API_BACKOFF_CACHE.get(key) or 0)
        new_until = max(current_until, time.time() + wait_seconds)
        _HDHIVE_OPEN_API_BACKOFF_CACHE[key] = new_until


def _hdhive_open_api_base_from_url(url: str) -> str:
    try:
        parsed = urlparse(str(url or '').strip())
    except Exception:
        return ''
    if not parsed.scheme or not parsed.netloc:
        return ''
    return f"{parsed.scheme}://{parsed.netloc}".rstrip('/')


def _extract_hdhive_open_api_token_pair(resp: dict, old_refresh_token: str = '') -> Tuple[str, str]:
    data = resp.get('data') if isinstance(resp, dict) else None
    if not isinstance(data, dict):
        data = resp if isinstance(resp, dict) else {}
    access_token = str(data.get('access_token') or data.get('accessToken') or '').strip()
    refresh_token = str(data.get('refresh_token') or data.get('refreshToken') or old_refresh_token or '').strip()
    return access_token, refresh_token


def _config_bool(value, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "enabled", "enable", "开启", "启用"}:
        return True
    if text in {"0", "false", "no", "off", "disabled", "disable", "关闭", "禁用"}:
        return False
    return default


def _get_hdhive_runtime_config(config_obj: Optional[dict] = None) -> dict:
    if isinstance(config_obj, dict):
        return config_obj
    try:
        if isinstance(current_config, dict):  # type: ignore[name-defined]
            return current_config  # type: ignore[name-defined]
    except Exception:
        pass
    return load_config()


def _normalize_hdhive_auto_unlock_max_points(raw, default: int = 0) -> int:
    """影巢自动解锁积分上限：0 = 不限制；>0 时解锁请求携带 max_score 封顶。
    仅作用于监控频道的自动解锁；自助解析（app.py）不走此限制。"""
    try:
        value = int(raw if raw not in (None, "") else default)
    except Exception:
        value = int(default or 0)
    return max(0, min(value, 100000))


def _get_hdhive_auto_unlock_max_points(config_obj: Optional[dict] = None) -> int:
    cfg = _get_hdhive_runtime_config(config_obj)
    return _normalize_hdhive_auto_unlock_max_points((cfg or {}).get("hdhive_auto_unlock_max_points"))


def _hdhive_is_score_cap_refusal(resp) -> bool:
    """判定解锁失败是否为「积分超封顶」类拒绝。

    命中后监控自动解锁应终止回退链：这是人工设定的上限，换通道重试没意义。
    来源：Symedia 预检（"resource score X exceeds max_score Y"）、
    中转站/影巢服务端的封顶拒绝、max_score 相关错误码。
    """
    if not isinstance(resp, dict):
        return False
    code = str(resp.get("code") or "").strip().upper()
    if code in {"MAX_SCORE_EXCEEDED", "SCORE_CAP_EXCEEDED", "SCORE_LIMIT_EXCEEDED"}:
        return True
    msg = str(resp.get("message") or resp.get("description") or "")
    if "exceeds max_score" in msg:
        return True
    return ("超过积分上限" in msg) or ("超出积分上限" in msg) or ("超过积分封顶" in msg) or ("超出积分封顶" in msg)


_HDHIVE_OPEN_API_META_PATHS = frozenset({
    "/api/open/ping",
    "/api/open/quota",
    "/api/open/usage",
    "/api/open/usage/today",
})


def _hdhive_open_api_requires_user_token(url: str) -> bool:
    try:
        path = urlparse(str(url or "").strip()).path.rstrip("/")
    except Exception:
        path = ""
    if not path:
        return True
    return path not in _HDHIVE_OPEN_API_META_PATHS


def _hdhive_open_api_missing_secret_response() -> dict:
    return {
        "success": False,
        "code": "MISSING_API_KEY",
        "status": 401,
        "message": "Open API 应用 Secret 为空",
    }


def _hdhive_open_api_user_required_response() -> dict:
    return {
        "success": False,
        "code": "OPENAPI_USER_REQUIRED",
        "status": 401,
        "message": "Open API 非 meta 接口需要用户 OAuth 授权 Token，请先完成授权。",
    }


def _hdhive_open_api_refresh_access_token(
    base_url: str,
    api_key: str,
    refresh_token: str,
    *,
    timeout: int = 20,
) -> dict:
    base = str(base_url or '').strip().rstrip('/')
    token = str(refresh_token or '').strip()
    if not base:
        return {"success": False, "code": "OPENAPI_REAUTH_REQUIRED", "message": "Open API base_url 为空"}
    if not api_key:
        return {"success": False, "code": "OPENAPI_REAUTH_REQUIRED", "message": "Open API 应用 Secret 为空"}
    if not token:
        return {"success": False, "code": "OPENAPI_REAUTH_REQUIRED", "message": "Open API Refresh Token 为空"}
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    try:
        resp = _requests_request(
            'POST',
            f"{base}/api/public/openapi/oauth/refresh",
            headers=headers,
            json={"refresh_token": token},
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        return {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}
    status_code = int(getattr(resp, 'status_code', 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        return data
    try:
        raw_text = (resp.text or '').strip()
    except Exception:
        raw_text = ''
    compact_text = re.sub(r"\s+", " ", raw_text)[:240] or "Invalid JSON response"
    return {"success": False, "code": str(status_code), "message": compact_text}


def _parse_retry_after_seconds(value, default_seconds: int = 20) -> int:
    text = str(value or "").strip()
    if not text:
        return int(default_seconds)
    try:
        retry_after = int(float(text))
    except Exception:
        retry_after = int(default_seconds)
    return max(1, min(retry_after, 300))


def _simple_cache_get(cache: dict, lock: threading.Lock, key, ttl_seconds: int):
    now = time.time()
    with lock:
        rec = cache.get(key)
        if not isinstance(rec, tuple) or len(rec) != 2:
            return None
        ts, value = rec
        try:
            ts = float(ts)
        except Exception:
            cache.pop(key, None)
            return None
        if (now - ts) > max(1, int(ttl_seconds or 1)):
            cache.pop(key, None)
            return None
        return value


def _simple_cache_set(cache: dict, lock: threading.Lock, key, value, max_items: int = 2048) -> None:
    with lock:
        cache[key] = (time.time(), value)
        if len(cache) <= max_items:
            return
        try:
            for stale_key, _ in sorted(cache.items(), key=lambda kv: float(kv[1][0]))[: max(1, len(cache) - max_items)]:
                cache.pop(stale_key, None)
        except Exception:
            pass


def _hdhive_open_api_request(
    method: str,
    url: str,
    api_key: str,
    json_body: dict = None,
    timeout: int = 20,
    *,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
) -> dict:
    if access_token is None or refresh_token is None:
        configured_access_token, configured_refresh_token = _get_hdhive_open_api_tokens()
        if access_token is None:
            access_token = configured_access_token
        if refresh_token is None:
            refresh_token = configured_refresh_token
    api_key = str(api_key or "").strip()
    access_token = str(access_token or "").strip()
    refresh_token = str(refresh_token or "").strip()
    if not api_key:
        return _hdhive_open_api_missing_secret_response()
    requires_user_token = _hdhive_open_api_requires_user_token(url)
    refreshed_once = False
    if requires_user_token and not access_token:
        if not refresh_token:
            return _hdhive_open_api_user_required_response()
        refresh_resp = _hdhive_open_api_refresh_access_token(
            _hdhive_open_api_base_from_url(url),
            api_key,
            refresh_token,
            timeout=timeout,
        )
        if isinstance(refresh_resp, dict) and refresh_resp.get("success") is True:
            new_access_token, new_refresh_token = _extract_hdhive_open_api_token_pair(refresh_resp, refresh_token)
            if new_access_token:
                access_token = new_access_token
                refresh_token = new_refresh_token or refresh_token
                refreshed_once = True
                headers_token = access_token
                try:
                    _persist_hdhive_open_api_tokens(access_token, refresh_token)
                except Exception:
                    pass
            else:
                headers_token = ""
        else:
            headers_token = ""
        if not access_token:
            return refresh_resp if isinstance(refresh_resp, dict) else _hdhive_open_api_user_required_response()
    else:
        headers_token = access_token
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
    }
    if headers_token:
        headers["Authorization"] = f"Bearer {headers_token}"
    if method.upper() in ("POST", "PATCH"):
        headers["Content-Type"] = "application/json"
    backoff_seconds = _get_hdhive_open_api_backoff_seconds(url, api_key)
    if backoff_seconds > 0:
        return {"success": False, "code": "429", "message": f"Open API 冷却中，请 {backoff_seconds} 秒后重试"}
    max_attempts = 3 if refresh_token else 2
    for attempt in range(max_attempts):
        _wait_for_hdhive_open_api_slot(url, api_key)
        try:
            resp = _requests_request(method, url, headers=dict(headers), json=json_body, timeout=timeout, proxy_scope="service")
        except Exception as e:
            return {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}

        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code == 429:
            try:
                rate_data = resp.json()
            except Exception:
                rate_data = None
            retry_after = _parse_retry_after_seconds(
                ((rate_data or {}).get("retry_after_seconds") if isinstance(rate_data, dict) else None)
                or (getattr(resp, "headers", {}) or {}).get("Retry-After"),
                default_seconds=20,
            )
            _set_hdhive_open_api_backoff(url, api_key, retry_after)
            if attempt < (max_attempts - 1):
                time.sleep(retry_after)
                continue
            return {"success": False, "code": "429", "message": f"Open API 请求过于频繁，请 {retry_after} 秒后重试"}

        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            if status_code >= 400 and "status" not in data:
                data = dict(data)
                data["status"] = status_code
            code = str(data.get("code") or "").strip()
            try:
                data_status = int(data.get("status") or 0)
            except Exception:
                data_status = 0
            if code == "429" or code in _HDHIVE_OPEN_API_RATE_LIMIT_CODES or data_status == 429:
                retry_after = _parse_retry_after_seconds(
                    data.get("retry_after_seconds") or (getattr(resp, "headers", {}) or {}).get("Retry-After"),
                    default_seconds=20,
                )
                _set_hdhive_open_api_backoff(url, api_key, retry_after)
                if attempt < (max_attempts - 1):
                    time.sleep(retry_after)
                    continue
                return {"success": False, "code": code or "429", "status": 429, "message": f"Open API 请求过于频繁，请 {retry_after} 秒后重试"}
            if code == "OPENAPI_REFRESH_REQUIRED" and refresh_token and not refreshed_once:
                refreshed_once = True
                refresh_resp = _hdhive_open_api_refresh_access_token(
                    _hdhive_open_api_base_from_url(url),
                    api_key,
                    refresh_token,
                    timeout=timeout,
                )
                if isinstance(refresh_resp, dict) and refresh_resp.get("success") is True:
                    new_access_token, new_refresh_token = _extract_hdhive_open_api_token_pair(refresh_resp, refresh_token)
                    if new_access_token:
                        access_token = new_access_token
                        refresh_token = new_refresh_token or refresh_token
                        headers["Authorization"] = f"Bearer {access_token}"
                        try:
                            _persist_hdhive_open_api_tokens(access_token, refresh_token)
                        except Exception:
                            pass
                        continue
                return refresh_resp if isinstance(refresh_resp, dict) else data
            return data

        try:
            raw_text = (resp.text or "").strip()
        except Exception:
            raw_text = ""
        compact_text = re.sub(r"\s+", " ", raw_text)[:240]
        if "Attention Required!" in compact_text and "Cloudflare" in compact_text:
            compact_text = "Cloudflare challenge blocked request"
        if not compact_text:
            compact_text = "Invalid JSON response"
        return {"success": False, "code": str(status_code), "message": compact_text}

    return {"success": False, "code": "429", "message": "Open API 请求过于频繁，请稍后重试"}


def _hdhive_open_api_unlock(base_url: str, api_key: str, slug: str, *, max_score: int = 0) -> dict:
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/resources/unlock"
    json_body = {"slug": slug}
    if max_score and int(max_score) > 0:
        json_body["max_score"] = int(max_score)
    return _hdhive_open_api_request("POST", url, api_key, json_body=json_body)


def _normalize_hdhive_open_api_relay_base_url(raw_base_url: str) -> str:
    base = str(raw_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    suffix = "/api/hdhive/relay"
    if base.endswith(suffix):
        return base
    return base + suffix


def _hdhive_relay_log_clean_value(value) -> str:
    return re.sub(r"\s+", " ", str("" if value is None else value)).strip()[:240]


def _hdhive_relay_log_action_from_path(path: str) -> str:
    text = "/" + str(path or "").strip().lstrip("/")
    lowered = text.lower()
    for key in ("status", "search", "resolve", "transfer", "unlock", "resources", "check_resource", "revoke"):
        if key in lowered:
            return key
    return text.strip("/") or "-"


def _append_hdhive_relay_bridge_client_log(
    relay: str,
    method: str,
    path: str,
    *,
    start_ts: float,
    status_code: int = 0,
    success: Optional[bool] = None,
    message: str = "",
    relay_base_url: str = "",
    relay_token: str = "",
    **fields,
) -> None:
    try:
        try:
            duration_ms = int(max(0, (time.time() - float(start_ts or time.time())) * 1000))
        except Exception:
            duration_ms = 0
        code = int(status_code or 0)
        level = "INFO" if 200 <= code < 400 and success is not False else ("WARN" if code < 500 else "ERROR")
        token_hash = hashlib.sha256(str(relay_token or "").encode("utf-8")).hexdigest()[:12] if relay_token else ""
        action = _hdhive_relay_log_action_from_path(path)
        parsed_base = ""
        try:
            parsed = urlparse(str(relay_base_url or ""))
            parsed_base = parsed.netloc or parsed.path
        except Exception:
            parsed_base = str(relay_base_url or "")
        parts = [
            f"[{time.strftime('%Y-%m-%d %H:%M:%S')}]",
            f"[{level}]",
            "[RELAY-BRIDGE]",
            _hdhive_relay_log_clean_value(relay),
            _hdhive_relay_log_clean_value(action),
            _hdhive_relay_log_clean_value(message or "客户端调用"),
            "direction=client",
            f"method={_hdhive_relay_log_clean_value(str(method or 'GET').upper())}",
            f"path={_hdhive_relay_log_clean_value('/' + str(path or '').lstrip('/'))}",
            f"status={code}",
            f"ok={'1' if success else '0' if success is False else ''}",
            f"duration_ms={duration_ms}",
        ]
        if parsed_base:
            parts.append(f"base={_hdhive_relay_log_clean_value(parsed_base)}")
        if token_hash:
            parts.append(f"token={token_hash}")
        for key, value in fields.items():
            if value in (None, ""):
                continue
            parts.append(f"{key}={_hdhive_relay_log_clean_value(value)}")
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(HDHIVE_RELAY_BRIDGE_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(" ".join(parts).rstrip() + "\n")
    except Exception:
        debug_log("Failed to append HDHive relay bridge client log")


def _hdhive_relay_unlock_log_fields(response: dict, *, body: Optional[dict] = None) -> dict:
    response = response if isinstance(response, dict) else {}
    body = body if isinstance(body, dict) else {}
    data = response.get("data") if isinstance(response.get("data"), dict) else {}
    fields = {}

    slug = str(
        data.get("slug")
        or response.get("slug")
        or body.get("slug")
        or ""
    ).strip()
    if slug:
        fields["slug"] = _extract_hdhive_slug(slug) or slug

    title = str(
        data.get("title")
        or response.get("title")
        or body.get("title")
        or body.get("request_title")
        or ""
    ).strip()
    if title and not _is_generic_hdhive_title(title):
        fields["title"] = title

    share_url = _build_hdhive_full_url(data) or _hdhive_symedia_bridge_extract_115_share_url(response)
    if share_url:
        fields["share_url"] = share_url

    unlock_points = _hdhive_open_api_extract_unlock_points(response)
    if unlock_points is not None:
        fields["unlock_points"] = unlock_points

    storage = _hdhive_symedia_bridge_storage_from_url(share_url) if share_url else ""
    if not storage and share_url:
        storage = "115" if _hdhive_is_115_url(share_url) else ""
    if storage:
        fields["storage"] = storage
    return fields


def _get_hdhive_open_api_relay_config(config_obj: Optional[dict] = None) -> dict:
    cfg = _get_hdhive_runtime_config(config_obj)
    enabled = _config_bool((cfg or {}).get("hdhive_open_api_relay_enabled"), default=False)
    base_url = str((cfg or {}).get("hdhive_open_api_relay_base_url") or "").strip().rstrip("/")
    token = str((cfg or {}).get("hdhive_open_api_relay_token") or "").strip()
    return {
        "enabled": enabled,
        "base_url": base_url,
        "api_base": _normalize_hdhive_open_api_relay_base_url(base_url),
        "token": token,
        "ready": bool(enabled and base_url and token),
    }


def _hdhive_open_api_relay_request(
    relay_base_url: str,
    relay_token: str,
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    timeout: int = 20,
) -> dict:
    base = _normalize_hdhive_open_api_relay_base_url(relay_base_url)
    token = str(relay_token or "").strip()
    if not base or not token:
        return {"success": False, "code": "OPENAPI_RELAY_NOT_CONFIGURED", "message": "Open API 中转站地址或 Token 缺失"}
    route_path = "/" + str(path or "").lstrip("/")
    method_upper = str(method or "GET").upper()
    start_ts = time.time()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if method_upper in ("POST", "PATCH"):
        headers["Content-Type"] = "application/json"
    try:
        resp = _requests_request(
            method_upper,
            f"{base}{route_path}",
            headers=headers,
            json=json_body,
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        result = {"success": False, "code": "NETWORK_ERROR", "message": f"{type(e).__name__}: {e}"}
        _append_hdhive_relay_bridge_client_log(
            "openapi",
            method_upper,
            route_path,
            start_ts=start_ts,
            status_code=599,
            success=False,
            message="客户端请求异常",
            relay_base_url=base,
            relay_token=token,
            err=result.get("message"),
        )
        return result
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        log_fields = {"code": data.get("code") or ""}
        if any(marker in route_path.lower() for marker in ("/unlock", "/resolve", "/check/resource")):
            log_fields.update(_hdhive_relay_unlock_log_fields(data, body=json_body))
        _append_hdhive_relay_bridge_client_log(
            "openapi",
            method_upper,
            route_path,
            start_ts=start_ts,
            status_code=status_code,
            success=data.get("success") is True,
            message="客户端调用",
            relay_base_url=base,
            relay_token=token,
            **log_fields,
        )
        return data
    try:
        raw_text = (resp.text or "").strip()
    except Exception:
        raw_text = ""
    compact_text = re.sub(r"\s+", " ", raw_text)[:240] or "Invalid JSON response"
    result = {"success": False, "code": str(status_code), "message": compact_text}
    _append_hdhive_relay_bridge_client_log(
        "openapi",
        method_upper,
        route_path,
        start_ts=start_ts,
        status_code=status_code,
        success=False,
        message="客户端响应异常",
        relay_base_url=base,
        relay_token=token,
        err=compact_text,
    )
    return result


def _hdhive_open_api_relay_unlock(relay_base_url: str, relay_token: str, slug: str, *, max_score: int = 0) -> dict:
    clean_slug = _extract_hdhive_slug(str(slug or "")) or str(slug or "").strip()
    if not clean_slug:
        return {"success": False, "code": "400", "message": "Open API 中转解锁参数无效，缺少资源 slug", "local_validation": True}
    json_body = {"slug": clean_slug}
    if max_score and int(max_score) > 0:
        json_body["max_score"] = int(max_score)
    return _hdhive_open_api_relay_request(
        relay_base_url,
        relay_token,
        "POST",
        "/unlock",
        json_body=json_body,
    )


def _normalize_hdhive_symedia_bridge_cloud_type(raw) -> str:
    value = str(raw or "").strip().lower()
    aliases = {
        "115": "channel_115",
        "115网盘": "channel_115",
        "115云盘": "channel_115",
        "channel115": "channel_115",
        "channel_115": "channel_115",
        "123": "channel_123",
        "123pan": "channel_123",
        "123网盘": "channel_123",
        "channel123": "channel_123",
        "channel_123": "channel_123",
    }
    return aliases.get(value, value or "channel_115")


def _hdhive_symedia_bridge_storage_from_cloud_type(raw) -> str:
    cloud_type = _normalize_hdhive_symedia_bridge_cloud_type(raw)
    if cloud_type == "channel_115":
        return "115"
    if cloud_type == "channel_123":
        return "123"
    return ""


def _normalize_hdhive_symedia_bridge_relay_base_url(raw_base_url: str) -> str:
    base = str(raw_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    suffix = "/api/hdhive/symedia-relay"
    if base.endswith(suffix):
        return base
    return base + suffix


def _hdhive_symedia_bridge_api_base(raw_base_url: str) -> str:
    base = str(raw_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/api/v1"):
        return base
    return base + "/api/v1"


def _get_hdhive_symedia_bridge_relay_config(config_obj: Optional[dict] = None) -> dict:
    cfg = _get_hdhive_runtime_config(config_obj)
    enabled = _config_bool(
        (cfg or {}).get("hdhive_symedia_bridge_relay_enabled", (cfg or {}).get("relay_enabled")),
        default=False,
    )
    base_url = str(
        (cfg or {}).get("hdhive_symedia_bridge_relay_base_url")
        or (cfg or {}).get("relay_base_url")
        or ""
    ).strip().rstrip("/")
    token = str(
        (cfg or {}).get("hdhive_symedia_bridge_relay_token")
        or (cfg or {}).get("relay_token")
        or ""
    ).strip()
    return {
        "enabled": enabled,
        "base_url": base_url,
        "api_base": _normalize_hdhive_symedia_bridge_relay_base_url(base_url),
        "token": token,
        "ready": bool(enabled and base_url and token),
    }


def _get_hdhive_symedia_bridge_config(config_obj: Optional[dict] = None) -> dict:
    # Keep this flow aligned with docs/hdhive-symedia-bridge-mechanism.md.
    cfg = _get_hdhive_runtime_config(config_obj)
    relay = _get_hdhive_symedia_bridge_relay_config(cfg)
    direct_enabled = _config_bool(
        (cfg or {}).get("hdhive_symedia_bridge_enabled", (cfg or {}).get("enabled")),
        default=False,
    )
    relay_enabled = bool(relay.get("enabled"))
    base_url = str((cfg or {}).get("hdhive_symedia_bridge_base_url") or (cfg or {}).get("base_url") or "").strip().rstrip("/")
    username = str((cfg or {}).get("hdhive_symedia_bridge_username") or (cfg or {}).get("username") or "").strip()
    password = str((cfg or {}).get("hdhive_symedia_bridge_password") or (cfg or {}).get("password") or "").strip()
    cloud_type = _normalize_hdhive_symedia_bridge_cloud_type(
        (cfg or {}).get("hdhive_symedia_bridge_cloud_type")
        or (cfg or {}).get("cloud_type")
        or "channel_115"
    )
    share_resolve_path = str(
        (cfg or {}).get("hdhive_symedia_bridge_share_resolve_path")
        or (cfg or {}).get("share_resolve_path")
        or ""
    ).strip()
    direct_auth_ready = bool(direct_enabled and base_url and username and password)
    relay_ready = bool(relay.get("ready"))
    return {
        "enabled": bool(direct_enabled or relay_enabled),
        "direct_enabled": direct_enabled,
        "base_url": base_url,
        "api_base": _hdhive_symedia_bridge_api_base(base_url),
        "username": username,
        "password": password,
        "direct_auth_ready": direct_auth_ready,
        "relay_enabled": relay_enabled,
        "relay_base_url": relay.get("base_url") or "",
        "relay_api_base": relay.get("api_base") or "",
        "relay_token": relay.get("token") or "",
        "relay_ready": relay_ready,
        "cloud_type": cloud_type,
        "storage": _hdhive_symedia_bridge_storage_from_cloud_type(cloud_type),
        "share_resolve_path": share_resolve_path,
        "auth_ready": bool(direct_auth_ready or relay_ready),
        "ready": bool(direct_auth_ready or relay_ready),
    }


def _hdhive_symedia_bridge_token_cache_key(bridge: dict) -> tuple:
    return (
        str((bridge or {}).get("api_base") or ""),
        str((bridge or {}).get("username") or ""),
        str((bridge or {}).get("password") or ""),
    )


def _hdhive_symedia_bridge_login(bridge: dict, *, force: bool = False, timeout: int = 15) -> tuple[str, str]:
    if not (bridge or {}).get("direct_auth_ready"):
        return "", "Symedia 桥接未配置地址、账号或密码"
    cache_key = _hdhive_symedia_bridge_token_cache_key(bridge)
    now_ts = time.time()
    if not force:
        with _HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK:
            cached = _HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE.get(cache_key)
            if isinstance(cached, dict):
                token = str(cached.get("token") or "").strip()
                try:
                    created_at = float(cached.get("created_at") or 0)
                except Exception:
                    created_at = 0
                if token and (now_ts - created_at) < _HDHIVE_SYMEDIA_BRIDGE_TOKEN_TTL_SECONDS:
                    return token, ""
    try:
        resp = _requests_request(
            "POST",
            f"{bridge.get('api_base')}/login/access-token",
            headers={"Accept": "application/json"},
            data={
                "username": bridge.get("username") or "",
                "password": bridge.get("password") or "",
            },
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        return "", f"Symedia 登录异常: {type(e).__name__}: {e}"
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        token = str(data.get("access_token") or data.get("accessToken") or "").strip()
        if token:
            with _HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK:
                _HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE[cache_key] = {"token": token, "created_at": now_ts}
            return token, ""
        msg = str(data.get("message") or data.get("detail") or data.get("error") or "").strip()
        return "", f"Symedia 登录失败: {msg or status_code or '未返回 Token'}"
    try:
        raw_text = re.sub(r"\s+", " ", (resp.text or "").strip())[:160]
    except Exception:
        raw_text = ""
    return "", f"Symedia 登录响应异常: {status_code} {raw_text}".strip()


def _hdhive_symedia_bridge_relay_request(
    bridge: dict,
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    timeout: int = 20,
) -> dict:
    base = str((bridge or {}).get("relay_api_base") or "").strip().rstrip("/")
    token = str((bridge or {}).get("relay_token") or "").strip()
    if not base or not token:
        return {"success": False, "code": "SYMEDIA_RELAY_NOT_CONFIGURED", "message": "Symedia 授权网关地址或 Token 缺失"}
    route_path = "/" + str(path or "").lstrip("/")
    method_upper = str(method or "GET").upper()
    start_ts = time.time()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if method_upper in ("POST", "PATCH", "PUT"):
        headers["Content-Type"] = "application/json"
    try:
        resp = _requests_request(
            method_upper,
            f"{base}{route_path}",
            headers=headers,
            json=json_body,
            timeout=timeout,
            proxy_scope="service",
        )
    except Exception as e:
        result = {"success": False, "code": "NETWORK_ERROR", "message": f"Symedia 授权网关请求异常: {type(e).__name__}: {e}"}
        _append_hdhive_relay_bridge_client_log(
            "symedia",
            method_upper,
            route_path,
            start_ts=start_ts,
            status_code=599,
            success=False,
            message="客户端请求异常",
            relay_base_url=base,
            relay_token=token,
            err=result.get("message"),
        )
        return result
    status_code = int(getattr(resp, "status_code", 0) or 0)
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        if status_code >= 400 and "status" not in data:
            data = dict(data)
            data["status"] = status_code
        log_fields = {"code": data.get("code") or ""}
        if any(marker in route_path.lower() for marker in ("/share/resolve", "/resolve", "/transfer")):
            log_fields.update(_hdhive_relay_unlock_log_fields(data, body=json_body))
        _append_hdhive_relay_bridge_client_log(
            "symedia",
            method_upper,
            route_path,
            start_ts=start_ts,
            status_code=status_code,
            success=data.get("success") is True,
            message="客户端调用",
            relay_base_url=base,
            relay_token=token,
            **log_fields,
        )
        return data
    try:
        raw_text = re.sub(r"\s+", " ", (resp.text or "").strip())[:240]
    except Exception:
        raw_text = ""
    result = {"success": False, "code": str(status_code), "message": raw_text or "Symedia 授权网关响应不是 JSON"}
    _append_hdhive_relay_bridge_client_log(
        "symedia",
        method_upper,
        route_path,
        start_ts=start_ts,
        status_code=status_code,
        success=False,
        message="客户端响应异常",
        relay_base_url=base,
        relay_token=token,
        err=result.get("message"),
    )
    return result


def _hdhive_symedia_bridge_request(
    bridge: dict,
    method: str,
    path: str,
    *,
    json_body: Optional[dict] = None,
    timeout: int = 20,
) -> dict:
    if (bridge or {}).get("relay_ready") and not (bridge or {}).get("direct_auth_ready"):
        return _hdhive_symedia_bridge_relay_request(
            bridge,
            method,
            path,
            json_body=json_body,
            timeout=timeout,
        )
    if not (bridge or {}).get("direct_auth_ready"):
        return {"success": False, "code": "SYMEDIA_BRIDGE_NOT_CONFIGURED", "message": "Symedia 桥接未配置地址、账号或密码"}
    route_path = "/" + str(path or "").lstrip("/")
    method_upper = str(method or "GET").upper()
    last_login_error = ""
    for attempt in range(2):
        token, login_error = _hdhive_symedia_bridge_login(bridge, force=attempt > 0, timeout=timeout)
        last_login_error = login_error
        if not token:
            break
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        if method_upper in ("POST", "PATCH", "PUT"):
            headers["Content-Type"] = "application/json"
        try:
            resp = _requests_request(
                method_upper,
                f"{bridge.get('api_base')}{route_path}",
                headers=headers,
                json=json_body,
                timeout=timeout,
                proxy_scope="service",
            )
        except Exception as e:
            return {"success": False, "code": "NETWORK_ERROR", "message": f"Symedia 请求异常: {type(e).__name__}: {e}"}
        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code == 401 and attempt == 0:
            with _HDHIVE_SYMEDIA_BRIDGE_TOKEN_LOCK:
                _HDHIVE_SYMEDIA_BRIDGE_TOKEN_CACHE.pop(_hdhive_symedia_bridge_token_cache_key(bridge), None)
            continue
        try:
            data = resp.json()
        except Exception:
            data = None
        if isinstance(data, dict):
            if status_code >= 400 and "status" not in data:
                data = dict(data)
                data["status"] = status_code
            return data
        try:
            raw_text = re.sub(r"\s+", " ", (resp.text or "").strip())[:240]
        except Exception:
            raw_text = ""
        return {"success": False, "code": str(status_code), "message": raw_text or "Symedia 响应不是 JSON"}
    return {"success": False, "code": "SYMEDIA_LOGIN_FAILED", "message": last_login_error or "Symedia 登录失败"}


def _hdhive_is_hdhive_resource_url(url: str) -> bool:
    text = str(url or "").strip()
    if not text.startswith(("http://", "https://")):
        return False
    try:
        parsed = urlparse(text)
    except Exception:
        return False
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").strip("/")
    return _is_hdhive_host(host) and path.startswith("resource/")


def _is_hdhive_host(host: str) -> bool:
    """Return whether *host* belongs to HDHive/RE0."""
    normalized = str(host or "").lower().rstrip(".")
    if ":" in normalized and not normalized.startswith("["):
        normalized = normalized.split(":", 1)[0]
    return bool(
        normalized == HDHIVE_CANONICAL_DOMAIN
        or normalized.endswith(f".{HDHIVE_CANONICAL_DOMAIN}")
        or normalized == HDHIVE_LEGACY_DOMAIN
        or normalized.endswith(f".{HDHIVE_LEGACY_DOMAIN}")
        or re.search(r"(?:^|\.)hdhive\.[a-z]{2,}$", normalized)
    )


def _hdhive_symedia_bridge_storage_from_url(url: str) -> str:
    try:
        path = (urlparse(str(url or "")).path or "").strip("/")
    except Exception:
        path = ""
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 2 and parts[0].lower() == "resource":
        pan_type = parts[1].lower()
        if pan_type in ("115", "channel_115"):
            return "115"
        if pan_type in ("123", "123pan", "channel_123"):
            return "123"
    return ""


def _hdhive_resource_url_for_slug(slug: str, base_url: str = "https://re0.me", pan_type: str = "115") -> str:
    clean_slug = _extract_hdhive_slug(str(slug or "")) or str(slug or "").strip()
    if not clean_slug:
        return ""
    clean_pan_type = str(pan_type or "115").strip().lower()
    if clean_pan_type in ("channel_115", "115网盘", "115云盘"):
        clean_pan_type = "115"
    elif clean_pan_type in ("channel_123", "123pan", "123网盘"):
        clean_pan_type = "123"
    elif clean_pan_type not in ("115", "123"):
        clean_pan_type = "115"
    normalized_base = str(base_url or 'https://re0.me').strip().rstrip('/')
    return f"{normalized_base}/resource/{clean_pan_type}/{clean_slug}"


def _hdhive_symedia_bridge_normalize_api_path(raw_path: str) -> str:
    text = str(raw_path or "").strip()
    if not text:
        return ""
    if text.startswith(("http://", "https://")):
        try:
            text = urlparse(text).path or ""
        except Exception:
            text = ""
    if text.startswith("/api/v1/"):
        text = text[len("/api/v1"):]
    elif text == "/api/v1":
        text = ""
    return "/" + text.lstrip("/") if text else ""


def _hdhive_symedia_bridge_share_resolve_paths(bridge: dict) -> list:
    configured = _hdhive_symedia_bridge_normalize_api_path((bridge or {}).get("share_resolve_path") or "")
    paths = [
        configured,
        "/discover/hdhive/share/resolve",
        "/discover/share/resolve",
        "/plugin/hdhive/share/resolve",
        "/plugin/hdhive/resolve",
    ]
    result = []
    for path in paths:
        if path and path not in result:
            result.append(path)
    return result


def _hdhive_is_115_url(url: str) -> bool:
    lower = str(url or "").lower()
    return ("115.com" in lower) or ("115cdn" in lower)


def _hdhive_symedia_bridge_extract_115_share_url(node) -> str:
    preferred_keys = (
        "full_url",
        "share_url",
        "shareUrl",
        "share_link",
        "shareLink",
        "cloud_link",
        "cloudLink",
        "url",
        "link",
    )
    found = []

    def _maybe_add(value):
        text = str(value or "").strip()
        normalized = _normalize_hdhive_direct_share_url(text) if text else None
        if normalized and _hdhive_is_115_url(normalized) and normalized not in found:
            found.append(normalized)

    def _walk(value):
        if len(found) >= 5:
            return
        if isinstance(value, dict):
            for key in preferred_keys:
                if key in value:
                    _maybe_add(value.get(key))
            for child in value.values():
                _walk(child)
                if found:
                    return
        elif isinstance(value, (list, tuple, set)):
            for child in value:
                _walk(child)
                if found:
                    return
        elif isinstance(value, str):
            _maybe_add(value)

    _walk(node)
    return found[0] if found else ""


def _hdhive_symedia_bridge_response_message(resp: dict, fallback: str = "") -> str:
    if not isinstance(resp, dict):
        return fallback
    for key in ("message", "detail", "error", "description"):
        value = resp.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    data = resp.get("data")
    if isinstance(data, dict):
        for key in ("message", "detail", "error", "description"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return fallback


def _hdhive_symedia_bridge_resolve_115_share_url(
    hdhive_url_or_slug: str,
    *,
    config_obj: Optional[dict] = None,
    title: str = "",
    max_score: int = 0,
) -> dict:
    cfg = _get_hdhive_runtime_config(config_obj)
    bridge = _get_hdhive_symedia_bridge_config(cfg)
    if not bridge.get("auth_ready"):
        return {"success": False, "code": "SYMEDIA_BRIDGE_NOT_CONFIGURED", "message": "Symedia 桥接未配置或未授权"}
    base_url = str((cfg or {}).get("hdhive_base_url") or "https://re0.me").strip() or "https://re0.me"
    target_url = str(hdhive_url_or_slug or "").strip()
    slug = _extract_hdhive_slug(target_url) or target_url
    if not _hdhive_is_hdhive_resource_url(target_url):
        target_url = _hdhive_resource_url_for_slug(
            slug,
            base_url=base_url,
            pan_type=bridge.get("storage") or "115",
        )
    if not target_url or not _hdhive_is_hdhive_resource_url(target_url):
        return {"success": False, "code": "400", "message": "Symedia 桥接解析参数无效，无法识别影巢资源链接"}
    storage = _hdhive_symedia_bridge_storage_from_url(target_url) or bridge.get("storage") or ""
    if storage != "115":
        return {"success": False, "code": "NOT_115_URL", "message": "Symedia 桥接资源不是 115 网盘"}
    body = {
        "url": target_url,
        "resource_url": target_url,
        "share_url": target_url,
        "source_type": "hdhive",
        "cloud_type": bridge.get("cloud_type") or "channel_115",
        "target": "hdhive",
    }
    if max_score and int(max_score) > 0:
        body["max_score"] = int(max_score)
    clean_slug = _extract_hdhive_slug(target_url)
    if clean_slug:
        body["slug"] = clean_slug
    clean_title = re.sub(r"\s+", " ", str(title or "")).strip()
    if _is_generic_hdhive_title(clean_title):
        clean_title = ""
    if clean_title:
        clean_title = clean_title[:220]
        body["title"] = clean_title
        body["request_title"] = clean_title
        body["content"] = clean_title
    tried = []
    last_message = ""
    resolve_timeout = 55 if bridge.get("relay_ready") and not bridge.get("direct_auth_ready") else 35
    for path in _hdhive_symedia_bridge_share_resolve_paths(bridge):
        tried.append(path)
        resp = _hdhive_symedia_bridge_request(
            bridge,
            "POST",
            path,
            json_body=body,
            timeout=resolve_timeout,
        )
        if not isinstance(resp, dict):
            last_message = "响应不是 JSON"
            break
        status_value = str(resp.get("status") or resp.get("status_code") or resp.get("code") or "").strip()
        if status_value in ("404", "405"):
            continue
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        resolved_url = _build_hdhive_full_url(data) or _hdhive_symedia_bridge_extract_115_share_url(resp)
        if resolved_url:
            unlock_points = _hdhive_open_api_extract_unlock_points(resp)
            data = {
                "full_url": resolved_url,
                "url": resolved_url,
                "slug": clean_slug or slug,
            }
            if unlock_points is not None:
                data["unlock_points"] = unlock_points
            return {
                "success": True,
                "message": "解析成功",
                "data": data,
            }
        last_message = _hdhive_symedia_bridge_response_message(resp, status_value or "未返回 115 分享链接")
        break
    suffix = f"；已尝试: {', '.join(tried)}" if tried else ""
    return {
        "success": False,
        "code": "SYMEDIA_SHARE_RESOLVE_UNAVAILABLE",
        "message": (last_message or "Symedia 未提供 115 分享链接解析接口") + suffix,
    }


def _coerce_hdhive_unlock_points(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, int):
            return abs(value)
        if isinstance(value, float):
            return abs(int(value))
    except Exception:
        pass

    text = str(value).strip()
    if not text:
        return None

    try:
        parsed = int(text)
        return abs(parsed)
    except Exception:
        pass

    try:
        parsed_float = float(text)
        return abs(int(parsed_float))
    except Exception:
        pass

    m = re.search(r"(\d+)\s*积分", text)
    if not m:
        m = re.search(r"(\d+)", text)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None


def _hdhive_open_api_extract_unlock_points(data: dict) -> Optional[int]:
    point_keys = {
        "unlock_points",
        "unlockpoints",
        "unlock_point",
        "unlockpoint",
        "points",
        "point",
        "score",
        "cost",
        "need_points",
        "needpoints",
        "points_cost",
        "pointscost",
        "point_cost",
        "pointcost",
        "deducted_points",
        "deductedpoints",
        "consumed_points",
        "consumedpoints",
        "spent_points",
        "spentpoints",
        "credits_used",
        "creditsused",
        "credit_cost",
        "creditcost",
        "jifen",
    }
    text_keys = {"message", "description", "__error", "detail", "error"}

    def _extract(value, depth: int = 0) -> Optional[int]:
        if depth > 8:
            return None
        if isinstance(value, dict):
            for key, item in value.items():
                key_text = str(key or "").strip()
                key_norm = re.sub(r"[^a-z0-9_]+", "", key_text.lower())
                if key_norm in point_keys or re.search(r"(unlock.*points?|points?|积分|score|cost|credits?|jifen|deduct|consume|spent|扣除|消耗|花费)", key_text, flags=re.I):
                    parsed = _coerce_hdhive_unlock_points(item)
                    if parsed is not None:
                        return parsed
            for key in text_keys:
                if key not in value:
                    continue
                text_value = str(value.get(key) or "")
                if not re.search(r"(积分|points?|point|score|cost|credits?|jifen|扣除|消耗|花费)", text_value, flags=re.I):
                    continue
                parsed = _coerce_hdhive_unlock_points(text_value)
                if parsed is not None:
                    return parsed
            for item in value.values():
                if isinstance(item, (dict, list, tuple)):
                    parsed = _extract(item, depth + 1)
                    if parsed is not None:
                        return parsed
        elif isinstance(value, (list, tuple)):
            for item in value:
                parsed = _extract(item, depth + 1)
                if parsed is not None:
                    return parsed
        return None

    return _extract(data)


def _append_hdhive_unlock_points_note(note: str, points: Optional[int]) -> str:
    note = str(note or "").strip()
    if points is None:
        return note
    point_text = f"解锁积分: {points}"
    if "解锁积分" in note or re.search(rf"(?:积分[:：]?\s*{points}|{points}\s*积分)", note):
        return note
    if not note:
        return point_text
    return f"{note}；{point_text}"


def _build_hdhive_full_url(data: dict) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    access_code = data.get("access_code")
    return _build_hdhive_direct_url(
        data.get("full_url") or "",
        data.get("url") or "",
        access_code,
    )




def _normalize_115_url(u: str) -> str:
    if not u:
        return u
    u = html.unescape(u).strip()
    u = u.replace('\\', '')
    u = re.sub(r';\d+(?=[?#]|$)', '', u)
    while u.endswith('&#') or u.endswith('&'):
        u = u[:-1]
    if u.endswith('#') and '?#' not in u:
        u = u[:-1]
    u = re.sub(r';+$', '', u)

    try:
        parsed = urlparse(u)
        qs = parse_qs(parsed.query, keep_blank_values=True)
        if 'access_code' in qs and 'password' not in qs:
            qs['password'] = qs.pop('access_code')
            new_query = urlencode(qs, doseq=True)
            u = urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))
    except Exception:
        if 'access_code=' in u and 'password=' not in u:
            u = u.replace('access_code=', 'password=')

    return u


def _normalize_hdhive_direct_share_url(u: str) -> Optional[str]:
    if not u:
        return None
    text = html.unescape(str(u)).strip().strip('"').strip("'")
    if not text:
        return None
    text = text.replace('\\/', '/').replace('\\', '')
    while text.endswith('&#') or text.endswith('&'):
        text = text[:-1]
    text = text.strip().strip('"').strip("'")
    if not text:
        return None

    lower = text.lower()
    if lower.startswith(('http://', 'https://')):
        return _normalize_115_url(text)
    if lower.startswith('ed2k://'):
        return text
    if lower.startswith('magnet:?'):
        return text
    return None


def _hdhive_direct_share_success_note(url: str) -> str:
    lower = str(url or "").strip().lower()
    if lower.startswith("ed2k://"):
        return "ED2K 链接解析成功"
    if lower.startswith("magnet:?"):
        return "磁力链接解析成功"
    if _hdhive_is_115_url(url):
        return "115 链接解析成功"
    return "解析成功"


def _build_hdhive_direct_url(full_url, url, access_code=None) -> Optional[str]:
    resolved = _normalize_hdhive_direct_share_url(full_url)
    if resolved:
        return resolved

    resolved = _normalize_hdhive_direct_share_url(url)
    if not resolved:
        return None

    lower = resolved.lower()
    if (
        isinstance(access_code, str)
        and access_code
        and lower.startswith(('http://', 'https://'))
        and ('115.com' in lower or '115cdn' in lower)
        and access_code not in resolved
    ):
        sep = '&' if '?' in resolved else '?'
        resolved = _normalize_115_url(f"{resolved}{sep}password={access_code}")
    return resolved


def _extract_hdhive_urls_from_text(text: str) -> List[str]:
    if not text:
        return []
    urls: List[str] = []
    for m in HDHIVE_115_URL_RE.finditer(text):
        u = m.group(0)
        if not u:
            continue
        if not u.lower().startswith('http'):
            u = f"https://{u}"
        urls.append(u)
    return list(dict.fromkeys(urls))


def _extract_hdhive_hits_from_message(msg) -> List[HdhiveLinkHit]:
    hits: List[HdhiveLinkHit] = []
    text = getattr(msg, 'message', None) or ""

    for url in _extract_hdhive_urls_from_text(text):
        hits.append(HdhiveLinkHit(hdhive_url=url, display_text=url, source='text'))

    entities = getattr(msg, 'entities', None) or []
    for ent in entities:
        url = getattr(ent, 'url', None)
        try:
            offset = int(getattr(ent, 'offset', 0))
            length = int(getattr(ent, 'length', 0))
            display = text[offset:offset + length] if length else url
        except Exception:
            display = url
        candidate = url or display
        if not candidate:
            continue
        if not HDHIVE_115_URL_RE.search(candidate):
            continue
        if not candidate.lower().startswith('http'):
            candidate = f"https://{candidate}"
        hits.append(HdhiveLinkHit(hdhive_url=candidate, display_text=display or candidate, source='entity'))

    reply_markup = getattr(msg, 'reply_markup', None)
    rows = getattr(reply_markup, 'rows', None) if reply_markup else None
    if rows:
        for row in rows:
            buttons = getattr(row, 'buttons', None) or []
            for btn in buttons:
                btn_url = getattr(btn, 'url', None)
                if not btn_url or not HDHIVE_115_URL_RE.search(btn_url):
                    continue
                btn_text = getattr(btn, 'text', None) or btn_url
                if not btn_url.lower().startswith('http'):
                    btn_url = f"https://{btn_url}"
                hits.append(HdhiveLinkHit(hdhive_url=btn_url, display_text=btn_text, source='button'))

    try:
        if isinstance(getattr(msg, 'media', None), MessageMediaWebPage):
            wp = getattr(msg.media, 'webpage', None)
            wp_url = getattr(wp, 'url', None) if wp else None
            wp_display = getattr(wp, 'display_url', None) if wp else None
            for candidate in (wp_url, wp_display):
                if candidate and HDHIVE_115_URL_RE.search(candidate):
                    if not candidate.lower().startswith('http'):
                        candidate = f"https://{candidate}"
                    hits.append(HdhiveLinkHit(hdhive_url=candidate, display_text=candidate, source='webpage'))
                    break
    except Exception:
        pass

    seen: set[str] = set()
    deduped: List[HdhiveLinkHit] = []
    for hit in hits:
        if hit.hdhive_url in seen:
            continue
        seen.add(hit.hdhive_url)
        deduped.append(hit)
    return deduped


def _pick_real_url_from_response(resp: requests.Response) -> Optional[str]:
    try:
        if resp.url and ('/login' in resp.url.lower() or 'redirect=' in resp.url.lower()):
            return None
        if resp.url and not HDHIVE_115_URL_RE.search(resp.url):
            try:
                response_host = urlparse(resp.url).netloc
            except Exception:
                response_host = ""
            if _is_hdhive_host(response_host):
                return None
            if '115.com' in resp.url or '115cdn' in resp.url:
                return _normalize_115_url(resp.url)
            return resp.url
    except Exception:
        pass

    content_type = (resp.headers.get('Content-Type') or '').lower()
    text = ''
    if 'application/json' in content_type:
        try:
            payload = resp.json()
            stack = [payload]
            while stack:
                item = stack.pop()
                if isinstance(item, dict):
                    stack.extend(item.values())
                elif isinstance(item, list):
                    stack.extend(item)
                elif isinstance(item, str):
                    ed2k_match = ED2K_URL_RE.search(item)
                    if ed2k_match:
                        return _normalize_hdhive_direct_share_url(ed2k_match.group(0))
                    magnet_match = MAGNET_URL_RE.search(item)
                    if magnet_match:
                        return _normalize_hdhive_direct_share_url(magnet_match.group(0))
                    for m in REAL_URL_RE.finditer(item):
                        u = m.group(0)
                        if '115.com' in u or '115cdn' in u:
                            return _normalize_115_url(u)
        except Exception:
            pass
    else:
        try:
            text = resp.text or ''
        except Exception:
            text = ''

    if text:
        if 'NEXT_REDIRECT' in text and '/login?redirect=' in text:
            return None

        ed2k_match = ED2K_URL_RE.search(text)
        if ed2k_match:
            return _normalize_hdhive_direct_share_url(ed2k_match.group(0))

        magnet_match = MAGNET_URL_RE.search(text)
        if magnet_match:
            return _normalize_hdhive_direct_share_url(magnet_match.group(0))

        candidates = []
        for m in REAL_URL_RE.finditer(text):
            u = m.group(0)
            if '115.com' in u or '115cdn' in u:
                candidates.append(u)
        if candidates:
            return _normalize_115_url(candidates[0])

    return None


def _extract_hdhive_page_title(html_text: str) -> str:
    text = str(html_text or "")
    if not text:
        return ""
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.I | re.S)
    if m:
        title = m.group(1)
    if not title:
        m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\'](.*?)["\']', text, flags=re.I | re.S)
        if m:
            title = m.group(1)
    title = html.unescape(str(title or ""))
    title = re.sub(r"\s+", " ", title).strip()
    if not title:
        return ""
    title = re.sub(r"\s*[-|_]\s*(?:HDHive|RE0)\s*$", "", title, flags=re.I).strip()
    if _is_generic_hdhive_title(title):
        return ""
    return title[:220]


def _is_generic_hdhive_title(value: str) -> bool:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return False
    lowered = text.lower().strip(" -_|")
    if lowered in {
        "hdhive",
        "hd hive",
        "hdhive.com",
        "www.hdhive.com",
        "re0",
        "re0.me",
        "www.re0.me",
        "影巢",
    }:
        return True
    if "attention required" in lowered and "cloudflare" in lowered:
        return True
    if lowered in {"just a moment", "just a moment...", "please wait", "cloudflare"}:
        return True
    return False


def _fetch_hdhive_resource_title_sync(hdhive_url: str) -> str:
    url = str(hdhive_url or "").strip()
    if not url:
        return ""
    headers = {
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    }
    try:
        resp = _requests_get(url, allow_redirects=True, timeout=15, headers=headers, proxy_scope="service")
    except Exception:
        return ""
    try:
        html_text = resp.text or ""
    except Exception:
        html_text = ""
    return _extract_hdhive_page_title(html_text)


def _extract_hdhive_episode_marker(title: str) -> str:
    text = str(title or "")
    if not text:
        return ""

    season = None
    episodes: List[int] = []

    for m in re.finditer(r"(?i)\bS(?:EASON)?\s*0*(\d{1,2})\s*E(?:P)?\s*0*(\d{1,3})\b", text):
        try:
            season = int(m.group(1))
        except Exception:
            season = season
        try:
            ep = int(m.group(2))
            if ep > 0:
                episodes.append(ep)
        except Exception:
            pass

    if season is None:
        m = re.search(r"(?i)\bS(?:EASON)?\s*0*(\d{1,2})\b", text)
        if m:
            try:
                season = int(m.group(1))
            except Exception:
                season = None

    for m in re.finditer(r"第\s*([0-9]{1,3})\s*[集话期]", text):
        try:
            ep = int(m.group(1))
            if ep > 0:
                episodes.append(ep)
        except Exception:
            pass

    for m in re.finditer(r"(?i)\bE(?:P)?\s*0*(\d{1,3})\b", text):
        try:
            ep = int(m.group(1))
            if ep > 0:
                episodes.append(ep)
        except Exception:
            pass

    for m in re.finditer(r"全\s*([0-9]{1,3})\s*[集话]", text):
        try:
            ep = int(m.group(1))
            if ep > 0:
                episodes.append(ep)
        except Exception:
            pass

    for m in re.finditer(r"([0-9]{1,3})\s*[集话]\s*(?:完|全)", text):
        try:
            ep = int(m.group(1))
            if ep > 0:
                episodes.append(ep)
        except Exception:
            pass

    if not episodes:
        return ""

    latest_ep = max(episodes)
    if isinstance(season, int) and season > 0:
        return f"s{season:02d}e{latest_ep:03d}"
    return f"e{latest_ep:03d}"


def _resolve_hdhive_115_url_sync(hdhive_url: str) -> Optional[str]:
    now = time.time()
    cached = _hdhive_resolve_cache.get(hdhive_url)
    if cached:
        ts, val = cached
        if val is None and (now - ts) < _HDHIVE_NEGATIVE_CACHE_TTL_SECONDS:
            return None
        _hdhive_resolve_cache.pop(hdhive_url, None)

    headers = {
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7',
    }

    real_url: Optional[str] = None
    try:
        session = requests.Session()
        resp = session.get(hdhive_url, allow_redirects=True, timeout=20, headers=headers)
        real_url = _pick_real_url_from_response(resp)
    except Exception:
        real_url = None

    debug_log(f"[HDHive] public resolver: {hdhive_url} -> {real_url}")

    if real_url:
        log_message(f"成功: HDHive 真实链接: {real_url}")
    else:
        _hdhive_resolve_cache[hdhive_url] = (now, None)
    return real_url


async def resolve_hdhive_115_url(hdhive_url: str) -> Optional[str]:
    to_thread = getattr(asyncio, 'to_thread', None)
    if to_thread:
        return await to_thread(_resolve_hdhive_115_url_sync, hdhive_url)
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _resolve_hdhive_115_url_sync, hdhive_url)


def _resolve_hdhive_115_url_with_note_uncached_sync(
    hdhive_url: str,
    *,
    episode_hint_text: str = "",
) -> Tuple[Optional[str], str]:
    """Resolve HDHive url through public links first, then OpenAPI-style resolvers."""
    slug = _extract_hdhive_slug(hdhive_url) or hdhive_url.rstrip('/').split('/')[-1]
    open_api_key = _get_hdhive_open_api_key()
    base_url = _get_hdhive_base_url()
    # Preserve the origin of legacy links when no custom endpoint was
    # configured. This keeps historical ``hdhive.com`` resources functional
    # after the canonical default moved to ``re0.me``.
    try:
        parsed_input = urlparse(str(hdhive_url or ""))
        input_host = (parsed_input.netloc or "").lower().rstrip(".")
        configured_base = str((current_config or {}).get("hdhive_base_url") or "").strip()  # type: ignore[name-defined]
        configured_host = urlparse(configured_base).netloc.lower().rstrip(".") if configured_base else ""
        if (
            input_host
            and input_host != HDHIVE_CANONICAL_DOMAIN
            and _is_hdhive_host(input_host)
            and (not configured_host or configured_host == HDHIVE_CANONICAL_DOMAIN)
        ):
            base_url = f"{parsed_input.scheme or 'https'}://{parsed_input.netloc}"
    except Exception:
        pass
    open_api_note = ""
    episode_title = ""
    episode_marker = ""
    skip_unlock_by_episode = False
    episode_skip_note = ""
    saved_resolved_url = ""

    def _remember_resolved_url(
        value: str,
        *,
        unlock_points: Optional[int] = None,
        resolve_note: str = "",
    ) -> str:
        resolved = _normalize_hdhive_direct_share_url(value) or str(value or "").strip()
        if resolved:
            _set_hdhive_unlock_episode_entry(
                slug,
                episode_marker=episode_marker,
                title=episode_title,
                resolved_url=resolved,
                unlock_points=unlock_points,
                resolve_note=resolve_note,
            )
        return resolved

    try:
        saved_entry = _get_hdhive_unlock_episode_entry(slug)
        saved_marker = str(saved_entry.get("episode_marker") or "").strip()
        saved_resolved_url = str(saved_entry.get("resolved_url") or "").strip()
        hint_text = str(episode_hint_text or "").strip()
        hint_marker = _extract_hdhive_episode_marker(hint_text)
        if hint_marker:
            episode_marker = hint_marker
            if hint_text:
                episode_title = hint_text[:220]
        else:
            episode_title = _fetch_hdhive_resource_title_sync(hdhive_url)
            episode_marker = _extract_hdhive_episode_marker(episode_title)
        if episode_marker and saved_marker == episode_marker:
            skip_unlock_by_episode = True
            episode_skip_note = f"标题集数未更新（{episode_marker}），跳过重复解锁"
    except Exception:
        pass

    allow_open_api_direct = False
    try:
        allow_open_api_direct = bool((current_config or {}).get('hdhive_open_api_direct_unlock', False))  # type: ignore[name-defined]
    except Exception:
        allow_open_api_direct = False
    if skip_unlock_by_episode:
        open_api_note = episode_skip_note or "标题集数未更新，跳过重复解锁"
        if saved_resolved_url:
            saved_note = str(saved_entry.get("resolve_note") or "").strip()
            saved_points = _coerce_hdhive_unlock_points(saved_entry.get("unlock_points"))
            if saved_points is not None:
                saved_note = _append_hdhive_unlock_points_note(saved_note, saved_points)
            note = f"{open_api_note}；复用已保存链接"
            if saved_note:
                note = f"{note}；{saved_note}"
            return _remember_resolved_url(
                saved_resolved_url,
                unlock_points=saved_points,
                resolve_note=saved_note,
            ), note

    def _try_open_api_unlock_fallback(reason: str) -> Tuple[Optional[str], str]:
        reason = str(reason or "").strip()
        relay_cfg = _get_hdhive_open_api_relay_config()
        symedia_cfg = _get_hdhive_symedia_bridge_config()
        relay_ready = bool(relay_cfg.get("ready"))
        symedia_ready = bool(symedia_cfg.get("ready"))
        if not (open_api_key or relay_ready or symedia_ready):
            missing_note = "未配置 HDHive Open API 应用 Secret、中转站或 Symedia 桥接"
            if reason:
                return None, f"{reason}；{missing_note}"
            return None, missing_note
        if not allow_open_api_direct:
            if reason:
                return None, f"{reason}；Open API 直链解锁已关闭"
            return None, "Open API 直链解锁已关闭"

        def _with_reason(note: str, *, success: bool = False) -> str:
            note = str(note or "").strip()
            if success and reason == "未解析到公开直链":
                return note
            if reason and note:
                return f"{reason}；{note}"
            return reason or note

        def _result_from_unlock_response(resp: dict, label: str) -> Tuple[Optional[str], str]:
            if isinstance(resp, dict) and resp.get("success") is True:
                data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
                real = _build_hdhive_full_url(data)
                already_owned = bool(data.get("already_owned", False) or data.get("is_unlocked", False)) if isinstance(data, dict) else False
                unlock_points = _hdhive_open_api_extract_unlock_points(data)
                if unlock_points is None:
                    unlock_points = _hdhive_open_api_extract_unlock_points(resp)
                msg = str(resp.get("message") or "解锁成功")
                if real:
                    if already_owned:
                        note = f"{label}：已拥有该资源，获取当前链接"
                    else:
                        note = f"{label}：{msg}"
                    note = _append_hdhive_unlock_points_note(note, unlock_points)
                    final_note = _with_reason(note, success=True)
                    return _remember_resolved_url(
                        real,
                        unlock_points=unlock_points,
                        resolve_note=final_note,
                    ), final_note
                return None, _with_reason(f"{label}：{msg}，但未返回链接")

            code = str((resp or {}).get("code") or "")
            msg = str((resp or {}).get("message") or (resp or {}).get("description") or "解锁失败")
            if code.upper() == "INSUFFICIENT_POINTS" or code == "402":
                return None, _with_reason(f"{label}：积分不足（{msg}）")
            if code == "404":
                return None, _with_reason(f"{label}：资源不存在（{msg}）")
            if code == "400":
                return None, _with_reason(f"{label}：资源参数无效（{msg}）")
            if code == "OPENAPI_USER_REQUIRED":
                return None, _with_reason(f"{label}：需要用户 OAuth 授权 Token（{msg}）")
            if code in {"INVALID_OPENAPI_USER_TOKEN", "OPENAPI_REFRESH_REQUIRED", "OPENAPI_REAUTH_REQUIRED", "USER_NOT_FOUND"}:
                return None, _with_reason(f"{label}：用户授权已失效，需要重新授权（{msg}）")
            if code in {"SCOPE_NOT_ALLOWED", "USER_SCOPE_NOT_ALLOWED", "INSUFFICIENT_SCOPE", "OPENAPI_SCOPE_REQUIRED"}:
                return None, _with_reason(f"{label}：授权 scope 不足（{msg}）")
            if code in {"401", "MISSING_API_KEY", "INVALID_API_KEY", "OPENAPI_RELAY_NOT_CONFIGURED", "SYMEDIA_RELAY_NOT_CONFIGURED", "SYMEDIA_BRIDGE_NOT_CONFIGURED"}:
                return None, _with_reason(f"{label}：认证或配置失败（{msg}）")
            if code == "NETWORK_ERROR":
                return None, _with_reason(f"{label}：网络错误（{msg}）")
            if code in {"NOT_115_URL", "SYMEDIA_SHARE_RESOLVE_UNAVAILABLE"}:
                return None, _with_reason(f"{label}：解析失败（{msg}）")
            return None, _with_reason(f"{label}：解锁失败（{msg}）")

        failure_notes: List[str] = []

        # 监控自动解锁积分上限（自助解析不受影响）：>0 时把 max_score 带给
        # 各解锁通道，积分花费超过上限时由服务端拒绝解锁，避免高额消耗。
        auto_unlock_max_points = _get_hdhive_auto_unlock_max_points()

        if relay_ready:
            resp = _hdhive_open_api_relay_unlock(
                relay_cfg.get("base_url") or "",
                relay_cfg.get("token") or "",
                slug,
                max_score=auto_unlock_max_points,
            )
            real, note = _result_from_unlock_response(resp, "Open API 中转")
            if real:
                return real, note
            if _hdhive_is_score_cap_refusal(resp):
                return None, _with_reason(f"Open API 中转：积分超封顶，放弃解锁（{str((resp or {}).get('message') or '').strip()}）")
            if note:
                failure_notes.append(note)

        if symedia_ready:
            resp = _hdhive_symedia_bridge_resolve_115_share_url(
                _hdhive_resource_url_for_slug(
                    slug,
                    base_url=base_url,
                    pan_type=symedia_cfg.get("storage") or "115",
                ),
                title=episode_title or episode_hint_text,
                max_score=auto_unlock_max_points,
            )
            real, note = _result_from_unlock_response(resp, "Symedia 桥接")
            if real:
                return real, note
            if _hdhive_is_score_cap_refusal(resp):
                return None, _with_reason(f"Symedia 桥接：积分超封顶，放弃解锁（{str((resp or {}).get('message') or '').strip()}）")
            if note:
                failure_notes.append(note)

        official_access_token, official_refresh_token = _get_hdhive_open_api_tokens()
        should_try_official = bool(open_api_key) and (not failure_notes or official_access_token or official_refresh_token)
        if not should_try_official:
            if failure_notes:
                return None, failure_notes[-1]
            missing_note = "未配置 HDHive Open API OAuth Token"
            return None, _with_reason(missing_note)

        resp = _hdhive_open_api_unlock(base_url, open_api_key, slug, max_score=auto_unlock_max_points)
        real, note = _result_from_unlock_response(resp, "Open API")
        if real:
            return real, note
        if note:
            return None, note
        if failure_notes:
            return None, failure_notes[-1]
        return None, _with_reason("Open API：解锁失败")

    real = _resolve_hdhive_115_url_sync(hdhive_url)
    if real:
        note = _hdhive_direct_share_success_note(real)
        if open_api_note:
            note = f"{open_api_note}；{note}"
        return _remember_resolved_url(real, resolve_note=note), note

    fallback_reason = open_api_note if skip_unlock_by_episode else "未解析到公开直链"
    return _try_open_api_unlock_fallback(fallback_reason)


def _resolve_hdhive_115_url_with_note_sync(
    hdhive_url: str,
    *,
    episode_hint_text: str = "",
) -> Tuple[Optional[str], str]:
    slug = _extract_hdhive_slug(hdhive_url) or str(hdhive_url or "").rstrip("/").split("/")[-1]
    inflight_key = _hdhive_unlock_inflight_key(slug, hdhive_url)
    cached_url, cached_note = _get_hdhive_recent_unlocked_result(slug)
    if cached_url:
        note = "复用近期已解锁链接"
        if cached_note:
            note = f"{note}；{cached_note}"
        return cached_url, note

    is_owner, entry = _begin_hdhive_unlock_inflight(inflight_key)
    if not is_owner:
        result = _wait_hdhive_unlock_inflight(entry)
        if result is not None:
            real, note = result
            if real:
                return real, f"复用同资源解析结果；{note or '已处理'}"
            return real, note or "同一资源解析失败"
        cached_url, cached_note = _get_hdhive_recent_unlocked_result(slug)
        if cached_url:
            note = "复用近期已解锁链接"
            if cached_note:
                note = f"{note}；{cached_note}"
            return cached_url, note
        return None, "同一资源正在解析/解锁中，请稍后重试"

    result: Tuple[Optional[str], str] = (None, "HDHive 解析失败")
    try:
        result = _resolve_hdhive_115_url_with_note_uncached_sync(
            hdhive_url,
            episode_hint_text=episode_hint_text,
        )
        return result
    except Exception as e:
        result = (None, f"HDHive 解析异常: {type(e).__name__}: {e}")
        return result
    finally:
        _finish_hdhive_unlock_inflight(inflight_key, entry, result)


async def resolve_hdhive_115_url_with_note(
    hdhive_url: str,
    *,
    episode_hint_text: str = "",
) -> Tuple[Optional[str], str]:
    to_thread = getattr(asyncio, 'to_thread', None)
    if to_thread:
        return await to_thread(
            _resolve_hdhive_115_url_with_note_sync,
            hdhive_url,
            episode_hint_text=episode_hint_text,
        )
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        lambda: _resolve_hdhive_115_url_with_note_sync(
            hdhive_url,
            episode_hint_text=episode_hint_text,
        ),
    )


# ---------------------------------------------------------------------------
# HDHive 解析瞬时故障自动重试
#
# 桥接机器失联、服务端 502/503/504、网络抖动都属于瞬时故障，隔几分钟重试
# 通常就能成功。解析失败被判定为瞬时故障时进入持久化重试队列（进程重启
# 不丢），由后台协程延迟重试；成功后把真实链接发回原转发目标——目标里
# 包含 Bot 时 Bot 会自动接续转存，实现「失败 → 几分钟后自动转存成功」。
# 消息统一使用「【HDHive重试】」标记，注意它不能进入 bot_monitor 的
# MONITOR_RELAY_MARKERS 忽略名单，否则 Bot 不会处理其中的真实链接。
# ---------------------------------------------------------------------------

HDHIVE_RESOLVE_RETRY_QUEUE_FILE = os.path.join(CONFIG_DIR, 'hdhive_resolve_retry_queue.json')
HDHIVE_RESOLVE_RETRY_SCAN_SECONDS = 30
HDHIVE_RESOLVE_RETRY_DEFAULT_DELAY_MINUTES = 5
HDHIVE_RESOLVE_RETRY_DEFAULT_MAX_ATTEMPTS = 5
HDHIVE_RESOLVE_RETRY_MAX_ENTRIES = 200
HDHIVE_RESOLVE_RETRY_HINT_MAX_CHARS = 500

_HDHIVE_RESOLVE_TRANSIENT_RE = re.compile(
    r"(?:\bHTTP\s*5\d\d\b|\b(?:500|502|503|504)\b|Bad\s*Gateway|Gateway\s*Timeout"
    r"|Service\s*Unavailable|Internal\s*Server\s*Error|网关|<!doctype\b|<html\b"
    r"|网络错误|NETWORK_ERROR|timed?\s*out|超时"
    r"|connection\s*(?:refused|reset|aborted|error)|连接(?:失败|中断|被拒绝|重置|异常)"
    r"|remote\s*(?:server|host)|远程(?:主机|服务器)|暂时不可用|失联)",
    re.IGNORECASE,
)

_HDHIVE_RESOLVE_RETRY_LOCK = threading.Lock()
_hdhive_retry_worker_task = None


def _get_hdhive_resolve_retry_settings(config_obj: Optional[dict] = None) -> dict:
    cfg = _get_hdhive_runtime_config(config_obj) or {}

    def _int(key: str, default: int, lo: int, hi: int) -> int:
        try:
            val = int(cfg.get(key) or default)
        except Exception:
            val = default
        return max(lo, min(hi, val))

    return {
        "enabled": _config_bool(cfg.get("hdhive_resolve_retry_enabled"), default=True),
        "delay_minutes": _int("hdhive_resolve_retry_delay_minutes",
                              HDHIVE_RESOLVE_RETRY_DEFAULT_DELAY_MINUTES, 1, 120),
        "max_attempts": _int("hdhive_resolve_retry_max_attempts",
                             HDHIVE_RESOLVE_RETRY_DEFAULT_MAX_ATTEMPTS, 1, 20),
    }


def _hdhive_resolve_is_transient(note: str) -> bool:
    text = str(note or "")
    return bool(text and _HDHIVE_RESOLVE_TRANSIENT_RE.search(text))


def _hdhive_retry_short_reason(note: str, limit: int = 90) -> str:
    text = re.sub(r"<[^>]{0,200}>", " ", str(note or ""))
    text = re.sub(r"\s+", " ", text).strip(" ；;，,")
    if len(text) > limit:
        text = text[: max(1, limit - 1)] + "…"
    return text or "未知错误"


def _load_hdhive_resolve_retry_queue() -> list:
    try:
        with open(HDHIVE_RESOLVE_RETRY_QUEUE_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list):
            return [entry for entry in raw if isinstance(entry, dict) and entry.get("hdhive_url")]
    except (OSError, ValueError, TypeError):
        pass
    return []


def _save_hdhive_resolve_retry_queue(entries: list) -> None:
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        tmp_path = HDHIVE_RESOLVE_RETRY_QUEUE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(entries, f, ensure_ascii=False, indent=1)
        os.replace(tmp_path, HDHIVE_RESOLVE_RETRY_QUEUE_FILE)
    except Exception as e:
        log_message(f"[HDHive重试] 重试队列写入失败: {e}")


def _enqueue_hdhive_resolve_retry(hdhive_url: str, *, episode_hint_text: str = "",
                                  target_user_ids=None, note: str = "",
                                  settings: Optional[dict] = None) -> Optional[dict]:
    """瞬时下失败入队（按 slug 去重），返回队列条目；配置关闭时返回 None。"""
    settings = settings or _get_hdhive_resolve_retry_settings()
    if not settings.get("enabled"):
        return None
    hdhive_url = str(hdhive_url or "").strip()
    if not hdhive_url:
        return None
    slug = _extract_hdhive_slug(hdhive_url) or hdhive_url.rstrip("/").split("/")[-1]
    hint = str(episode_hint_text or "")[:HDHIVE_RESOLVE_RETRY_HINT_MAX_CHARS]
    targets = [str(uid).strip() for uid in (target_user_ids or []) if str(uid).strip()]
    now_ts = time.time()
    with _HDHIVE_RESOLVE_RETRY_LOCK:
        entries = _load_hdhive_resolve_retry_queue()
        for entry in entries:
            if str(entry.get("slug") or "") == str(slug):
                # 已有同资源在排队：合并目标与最新原因，不重复排队。
                merged = list(dict.fromkeys([*(entry.get("target_user_ids") or []), *targets]))
                entry["target_user_ids"] = merged
                entry["last_note"] = _hdhive_retry_short_reason(note)
                _save_hdhive_resolve_retry_queue(entries)
                return entry
        entry = {
            "slug": slug,
            "hdhive_url": hdhive_url,
            "episode_hint_text": hint,
            "target_user_ids": targets,
            "attempts": 0,
            "max_attempts": settings.get("max_attempts"),
            "delay_minutes": settings.get("delay_minutes"),
            "next_attempt_at": now_ts + int(settings.get("delay_minutes") or 5) * 60,
            "created_at": now_ts,
            "last_note": _hdhive_retry_short_reason(note),
        }
        entries.append(entry)
        # 上限保护：超量时丢弃最旧的条目。
        entries.sort(key=lambda item: float(item.get("created_at") or 0))
        entries = entries[-HDHIVE_RESOLVE_RETRY_MAX_ENTRIES:]
        _save_hdhive_resolve_retry_queue(entries)
    log_message(
        f"[HDHive重试] 已加入自动重试队列 slug={slug} "
        f"delay={entry.get('delay_minutes')}分钟 max={entry.get('max_attempts')} 原因={entry.get('last_note')}"
    )
    return entry


async def _notify_hdhive_retry_result(entry: dict, *, success: bool, real_url: str = "",
                                      note: str = "", attempts_done: int = 1,
                                      final_reason: str = "") -> None:
    targets = [uid for uid in (entry.get("target_user_ids") or []) if str(uid).strip()]
    if not targets or client is None:
        return
    if success:
        # 成功消息只放真实链接：若再附原始 re0.me 链接，Bot 会把两条链接
        # 各解析/转存一次，造成重复转存。
        text = (
            "【HDHive重试】\n"
            f"✅ 第 {attempts_done} 次自动重试解析成功（{_hdhive_retry_short_reason(note, 120)}）\n"
            f"真实链接：{real_url}"
        )
    else:
        text = (
            "【HDHive重试】\n"
            f"❌ 自动重试 {attempts_done} 次仍失败，已放弃\n"
            f"原因：{_hdhive_retry_short_reason(final_reason, 200)}\n"
            f"原始资源：{entry.get('hdhive_url')}"
        )
    for uid in targets:
        try:
            target_entity = await client.get_entity(uid)
            await client.send_message(target_entity, text)
            log_message(f"[HDHive重试] 重试结果已发送到 {uid}（success={success}）")
        except Exception as e:
            log_message(f"[HDHive重试] 发送重试结果到 {uid} 失败: {e}")


async def _process_hdhive_resolve_retries() -> None:
    if client is None:
        return
    now_ts = time.time()
    with _HDHIVE_RESOLVE_RETRY_LOCK:
        entries = _load_hdhive_resolve_retry_queue()
    due = [
        entry for entry in entries
        if float(entry.get("next_attempt_at") or 0) <= now_ts
    ]
    if not due:
        return
    changed = False
    for entry in due:
        hdhive_url = str(entry.get("hdhive_url") or "").strip()
        if not hdhive_url:
            entries.remove(entry)
            changed = True
            continue
        try:
            max_attempts = int(entry.get("max_attempts") or HDHIVE_RESOLVE_RETRY_DEFAULT_MAX_ATTEMPTS)
        except Exception:
            max_attempts = HDHIVE_RESOLVE_RETRY_DEFAULT_MAX_ATTEMPTS
        try:
            delay_minutes = int(entry.get("delay_minutes") or HDHIVE_RESOLVE_RETRY_DEFAULT_DELAY_MINUTES)
        except Exception:
            delay_minutes = HDHIVE_RESOLVE_RETRY_DEFAULT_DELAY_MINUTES
        attempts_done = int(entry.get("attempts") or 0) + 1
        log_message(
            f"[HDHive重试] 开始第 {attempts_done}/{max_attempts} 次重试 slug={entry.get('slug')}"
        )
        real_url, note = await resolve_hdhive_115_url_with_note(
            hdhive_url,
            episode_hint_text=str(entry.get("episode_hint_text") or ""),
        )
        if real_url:
            await _notify_hdhive_retry_result(
                entry, success=True, real_url=real_url, note=note, attempts_done=attempts_done,
            )
            entries.remove(entry)
            changed = True
            continue
        if _hdhive_resolve_is_transient(note):
            entry["attempts"] = attempts_done
            entry["last_note"] = _hdhive_retry_short_reason(note)
            if attempts_done >= max_attempts:
                await _notify_hdhive_retry_result(
                    entry, success=False, attempts_done=attempts_done, final_reason=note,
                )
                entries.remove(entry)
                log_message(
                    f"[HDHive重试] slug={entry.get('slug')} 重试 {attempts_done} 次仍失败，放弃"
                )
            else:
                entry["next_attempt_at"] = time.time() + delay_minutes * 60
                log_message(
                    f"[HDHive重试] slug={entry.get('slug')} 第 {attempts_done} 次仍失败，"
                    f"{delay_minutes} 分钟后再试（{entry.get('last_note')}）"
                )
            changed = True
            continue
        # 非瞬时失败（资源不存在、积分不足、授权失效等）重试无意义，直接放弃并告知。
        await _notify_hdhive_retry_result(
            entry, success=False, attempts_done=attempts_done,
            final_reason=f"非瞬时故障，不再重试：{note}",
        )
        entries.remove(entry)
        changed = True
        log_message(
            f"[HDHive重试] slug={entry.get('slug')} 非瞬时故障，移出重试队列（{_hdhive_retry_short_reason(note)}）"
        )
    if changed:
        with _HDHIVE_RESOLVE_RETRY_LOCK:
            _save_hdhive_resolve_retry_queue(entries)


async def _hdhive_resolve_retry_worker() -> None:
    log_message(
        f"[HDHive重试] 自动重试协程已启动，每 {HDHIVE_RESOLVE_RETRY_SCAN_SECONDS} 秒扫描一次队列。"
    )
    while True:
        await asyncio.sleep(HDHIVE_RESOLVE_RETRY_SCAN_SECONDS)
        try:
            await _process_hdhive_resolve_retries()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log_message(f"[HDHive重试] 处理重试队列异常: {type(e).__name__}: {e}")


def _ensure_hdhive_retry_worker() -> None:
    global _hdhive_retry_worker_task
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    if _hdhive_retry_worker_task is None or _hdhive_retry_worker_task.done():
        _hdhive_retry_worker_task = asyncio.create_task(_hdhive_resolve_retry_worker())


async def convert_message_hdhive_links(msg, retry_targets=None) -> Tuple[bool, str]:
    """If message contains HDHive 115 links (explicit/implicit/buttons), resolve and convert.

    Returns: (changed, new_text)
    """
    original_text = getattr(msg, 'message', None) or ""
    hits = _extract_hdhive_hits_from_message(msg)
    if not hits:
        # If text or web preview hints HDHive but regex didn't match, log for diagnostics
        hint_sources = []
        if original_text:
            hint_sources.append(original_text)
        try:
            if isinstance(getattr(msg, 'media', None), MessageMediaWebPage):
                wp = getattr(msg.media, 'webpage', None)
                wp_url = getattr(wp, 'url', None) if wp else None
                wp_display = getattr(wp, 'display_url', None) if wp else None
                if wp_url:
                    hint_sources.append(str(wp_url))
                if wp_display:
                    hint_sources.append(str(wp_display))
        except Exception:
            pass
        hint_text = " | ".join(hint_sources)
        if 'hdhive' in hint_text.lower() or 're0.me' in hint_text.lower() or '/resource/' in hint_text.lower():
            log_message(f"[HDHive] 未匹配到链接，text='{original_text[:200]}'")
        return False, original_text

    log_message(f"[HDHive] 命中 {len(hits)} 个链接，开始解析。")

    resolved_map: Dict[str, Optional[str]] = {}
    note_map: Dict[str, str] = {}
    for hit in hits:
        if hit.hdhive_url in resolved_map:
            continue
        real_url, note = await resolve_hdhive_115_url_with_note(
            hit.hdhive_url,
            episode_hint_text=original_text,
        )
        log_message(f"[HDHive] 解析结果: {hit.hdhive_url} -> {real_url or 'None'} | {note}")
        resolved_map[hit.hdhive_url] = real_url
        note_map[hit.hdhive_url] = note

    new_text = original_text
    # Replace explicit occurrences in the visible text
    for hdhive_url, real_url in resolved_map.items():
        if real_url:
            new_text = new_text.replace(hdhive_url, real_url)

    # Append a single prominent summary block, avoiding repeating URLs that already appear in message text.
    summary_lines: List[str] = []
    for hit in hits:
        note = (note_map.get(hit.hdhive_url) or '').strip() or '已处理'
        real = resolved_map.get(hit.hdhive_url)

        if real:
            # If real link is already visible in message (explicit replacement), do not repeat it.
            if real in new_text:
                summary_lines.append(f"✅ HDHive：{note}")
            else:
                summary_lines.append(f"✅ 真实链接（{note}）：{real}")
        else:
            # 瞬时故障（桥接失联/服务端 5xx/网络抖动）→ 进自动重试队列，
            # 几分钟后后台协程重新解析，成功会把真实链接发回目标并触发转存。
            retried_entry = None
            if _hdhive_resolve_is_transient(note):
                retried_entry = _enqueue_hdhive_resolve_retry(
                    hit.hdhive_url,
                    episode_hint_text=original_text,
                    target_user_ids=retry_targets,
                    note=note,
                )
            if retried_entry is not None:
                reason = _hdhive_retry_short_reason(note)
                attempt_label = (
                    f"第 {int(retried_entry.get('attempts') or 0) + 1}"
                    f"/{retried_entry.get('max_attempts')} 次"
                )
                retry_text = (
                    f"⏳ 暂时未解析（{reason}），"
                    f"{retried_entry.get('delay_minutes')} 分钟后自动重试（{attempt_label}）"
                )
                if hit.hdhive_url and hit.hdhive_url in new_text:
                    summary_lines.append(retry_text)
                else:
                    summary_lines.append(f"{retry_text}：{hit.hdhive_url}")
            # Avoid repeating the original URL if it already exists in the message text.
            elif hit.hdhive_url and hit.hdhive_url in new_text:
                summary_lines.append(f"⚠️ 未解析（{note}）")
            else:
                summary_lines.append(f"⚠️ 未解析（{note}）：{hit.hdhive_url}")

    summary_lines = list(dict.fromkeys(summary_lines))
    if summary_lines:
        new_text = (new_text + "\n\n【HDHive解析】\n" + "\n".join(summary_lines)).strip()

    return True, new_text


def _find_telegram_split_index(text: str, hard_limit: int) -> int:
    if hard_limit <= 0:
        return 0
    if len(text) <= hard_limit:
        return len(text)
    for sep in ("\n", " "):
        idx = text.rfind(sep, 0, hard_limit + 1)
        if idx > 0:
            return idx
    return hard_limit


def _split_text_for_telegram_messages(
    text: str,
    max_length: int = TELEGRAM_TEXT_MESSAGE_MAX_LENGTH,
) -> List[str]:
    normalized = str(text or "").strip()
    if not normalized:
        return []
    if max_length <= 0:
        return [normalized]

    chunks: List[str] = []
    remaining = normalized
    while remaining:
        if len(remaining) <= max_length:
            chunks.append(remaining)
            break

        split_idx = _find_telegram_split_index(remaining, max_length)
        if split_idx <= 0:
            split_idx = max_length
        chunk = remaining[:split_idx].strip()
        if not chunk:
            chunk = remaining[:max_length]
            split_idx = len(chunk)
        chunks.append(chunk)

        remaining = remaining[split_idx:]
        if remaining and remaining[0] in ("\n", " "):
            remaining = remaining[1:]
        remaining = remaining.strip()

    return [item for item in chunks if item]


def _message_contains_guangya_link(msg, text: str = "") -> bool:
    """Detect Guangya links in text, entities, buttons, or a web preview."""
    candidates = [str(text or "")]
    for ent in getattr(msg, 'entities', None) or []:
        candidates.append(str(getattr(ent, 'url', None) or ''))
    markup = getattr(msg, 'reply_markup', None)
    buttons = []
    for row in getattr(markup, 'rows', None) or []:
        buttons.extend(getattr(row, 'buttons', None) or [])
    for row in getattr(msg, 'buttons', None) or []:
        buttons.extend(row if isinstance(row, (list, tuple)) else [row])
    for button in buttons:
        raw = getattr(button, 'button', None) or button
        button_type = getattr(raw, 'type', None)
        candidates.extend((
            str(getattr(button, 'url', None) or ''),
            str(getattr(raw, 'url', None) or ''),
            str(getattr(button_type, 'url', None) or ''),
            str(getattr(raw, 'copy_text', None) or ''),
            str(getattr(button_type, 'copy_text', None) or ''),
        ))
    webpage = getattr(getattr(msg, 'media', None), 'webpage', None)
    candidates.extend((str(getattr(webpage, 'url', None) or ''), str(getattr(webpage, 'display_url', None) or '')))
    return any('guangyapan.com' in candidate.lower() for candidate in candidates)


def _append_message_button_links(msg, text: str, *, resolved_hdhive: bool = False) -> Tuple[str, bool]:
    """将 URL/复制按钮的链接补到正文，兼容新版 Telegram 按钮结构。"""
    buttons = []
    markup = getattr(msg, 'reply_markup', None)
    for row in getattr(markup, 'rows', None) or []:
        buttons.extend(getattr(row, 'buttons', None) or [])
    for row in getattr(msg, 'buttons', None) or []:
        buttons.extend(row if isinstance(row, (list, tuple)) else [row])

    seen = set()
    links = []
    for button in buttons:
        raw = getattr(button, 'button', None) or button
        button_type = getattr(raw, 'type', None)
        url = str(
            getattr(button, 'url', None)
            or getattr(raw, 'url', None)
            or getattr(button_type, 'url', None)
            or getattr(raw, 'copy_text', None)
            or getattr(button_type, 'copy_text', None)
            or ''
        ).strip()
        try:
            parsed = urlparse(url)
        except ValueError:
            continue
        if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
            continue
        if resolved_hdhive and HDHIVE_115_URL_RE.search(url):
            continue
        if url in seen:
            continue
        seen.add(url)
        if url in text:
            continue
        label = str(getattr(button, 'text', None) or getattr(raw, 'text', None) or '').strip()
        links.append(f"{label}：{url}" if label and label != url else url)
    return (text + '\n\n' + '\n'.join(links) if links else text), bool(seen)


def _formatting_entities_for_unchanged_text_copy(msg, copied_text: str, chunk_count: int):
    """Reuse Telegram entities only while their original offsets remain valid."""
    original_text = getattr(msg, 'message', None) or ""
    if chunk_count != 1 or not original_text or (
        copied_text != original_text and not copied_text.startswith(original_text + '\n')
    ):
        return None
    entities = getattr(msg, 'entities', None) or []
    return list(entities) if entities else None


def _split_media_caption_and_followups(
    text: str,
    caption_limit: int = TELEGRAM_MEDIA_CAPTION_MAX_LENGTH,
    message_limit: int = TELEGRAM_TEXT_MESSAGE_MAX_LENGTH,
) -> Tuple[str, List[str]]:
    normalized = str(text or "").strip()
    if not normalized:
        return "", []
    if len(normalized) <= caption_limit:
        return normalized, []

    split_idx = _find_telegram_split_index(normalized, caption_limit)
    if split_idx <= 0:
        split_idx = caption_limit
    caption = normalized[:split_idx].strip()
    if not caption:
        caption = normalized[:caption_limit]
        split_idx = len(caption)

    remaining = normalized[split_idx:]
    if remaining and remaining[0] in ("\n", " "):
        remaining = remaining[1:]
    remaining = remaining.strip()
    # A media caption may be delivered to the bot target as a new incoming
    # message.  Preserve the HDHive relay marker on every continuation so the
    # bot can ignore the already-processed result instead of interpreting an
    # ed2k chunk as a fresh user request.
    continuation_prefix = ""
    if "【HDHive解析】" in normalized:
        continuation_prefix = "【HDHive解析续】\n"
    chunk_limit = max(1, message_limit - len(continuation_prefix))
    overflow_chunks = _split_text_for_telegram_messages(remaining, max_length=chunk_limit)
    if continuation_prefix:
        overflow_chunks = [f"{continuation_prefix}{chunk}" for chunk in overflow_chunks]

    continuation_hint = "…\n\n[其余内容见后续消息]"
    if overflow_chunks and len(caption) + len(continuation_hint) <= caption_limit:
        caption = f"{caption}{continuation_hint}"

    return caption, overflow_chunks


def _should_send_copy_instead_of_forward(
    media_type_detected: str,
    convert_hdhive_enabled: bool,
    has_hdhive: bool,
    has_button_links: bool = False,
) -> bool:
    """Decide whether to resend a rewritten copy instead of forwarding the original message.

    URL buttons are flattened into the copied text because Telegram can strip
    inline keyboards when a user forwards a resource card to a bot. Messages
    without converted links or URL buttons retain their original forwarding policy.
    """
    if has_hdhive or has_button_links:
        return True
    if convert_hdhive_enabled:
        return False
    return media_type_detected == 'text'

async def message_queue_loop():
    """Background loop to send pending messages from app.py"""
    log_message("消息发送队列轮询已启动。")
    while True:
        try:
            try:
                sender_mode = str((current_config or {}).get('self_service_notify_sender', 'telegram_monitor')).lower()
            except Exception:
                sender_mode = 'telegram_monitor'
            if sender_mode not in ('telegram_monitor', 'userbot', 'telegram', 'tg'):
                await asyncio.sleep(3)
                continue

            if client is None or not client.is_connected():
                await asyncio.sleep(2)
                continue

            if os.path.exists(MESSAGE_QUEUE_FILE):
                pending = []
                # Use a lock-free approach for simplicity, but we should be careful
                # We'll read, clear the file, then process
                try:
                    with open(MESSAGE_QUEUE_FILE, 'r+', encoding='utf-8') as f:
                        content = f.read().strip()
                        if content:
                            pending = json.loads(content)
                            f.seek(0)
                            f.truncate()
                except Exception as e:
                    log_message(f"读取消息队列失败: {e}")
                
                if pending:
                    for msg in pending:
                        chat_id = msg.get('chat_id')
                        text = msg.get('text')
                        if chat_id and text:
                            try:
                                log_message(f"发送队列消息到 {chat_id}...")
                                await client.send_message(chat_id, text)
                            except Exception as e:
                                log_message(f"发送队列消息失败: {e}")
            
            await asyncio.sleep(2)
        except Exception as e:
            log_message(f"消息队列循环异常: {e}")
            await asyncio.sleep(5)

# Global client and configuration
client = None
current_config = load_config()
_CLIENT_CONNECT_LOCK = None

_TELEGRAM_CLIENT_TUNING_ENV = {
    "auto_reconnect": ("TELEGRAM_AUTO_RECONNECT", "TG_TELEGRAM_AUTO_RECONNECT"),
    "connection_retries": ("TELEGRAM_CONNECTION_RETRIES", "TG_TELEGRAM_CONNECTION_RETRIES"),
    "retry_delay": ("TELEGRAM_RETRY_DELAY", "TG_TELEGRAM_RETRY_DELAY"),
    "timeout": ("TELEGRAM_CONNECT_TIMEOUT", "TG_TELEGRAM_CONNECT_TIMEOUT"),
}
_TELEGRAM_HEARTBEAT_INTERVAL_ENV = (
    "TELEGRAM_HEARTBEAT_INTERVAL_SECONDS",
    "TG_TELEGRAM_HEARTBEAT_INTERVAL_SECONDS",
)


def _parse_bool_value(value, *, default: bool = False) -> bool:
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "enable", "enabled"):
        return True
    if text in ("0", "false", "no", "off", "disable", "disabled"):
        return False
    return default


def _first_env_value(names: Tuple[str, ...]) -> Optional[str]:
    for name in names:
        value = os.environ.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


def _telegram_config_value(cfg: Optional[dict], key: str):
    if not isinstance(cfg, dict):
        return None
    telegram_cfg = cfg.get("telegram")
    if isinstance(telegram_cfg, dict) and key in telegram_cfg:
        return telegram_cfg.get(key)
    top_level_key = f"telegram_{key}"
    if top_level_key in cfg:
        return cfg.get(top_level_key)
    return None


def _resolve_int_setting(
    value,
    *,
    default: Optional[int],
    min_value: Optional[int] = None,
    max_value: Optional[int] = None,
) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return default
    try:
        resolved = int(value)
    except Exception:
        return default
    if min_value is not None:
        resolved = max(min_value, resolved)
    if max_value is not None:
        resolved = min(max_value, resolved)
    return resolved


def _resolve_telegram_client_tuning(cfg: Optional[dict] = None) -> dict:
    cfg = cfg if isinstance(cfg, dict) else current_config
    auto_reconnect_value = _first_env_value(_TELEGRAM_CLIENT_TUNING_ENV["auto_reconnect"])
    if auto_reconnect_value is None:
        auto_reconnect_value = _telegram_config_value(cfg, "auto_reconnect")

    retries_value = _first_env_value(_TELEGRAM_CLIENT_TUNING_ENV["connection_retries"])
    if retries_value is None:
        retries_value = _telegram_config_value(cfg, "connection_retries")

    delay_value = _first_env_value(_TELEGRAM_CLIENT_TUNING_ENV["retry_delay"])
    if delay_value is None:
        delay_value = _telegram_config_value(cfg, "retry_delay")

    timeout_value = _first_env_value(_TELEGRAM_CLIENT_TUNING_ENV["timeout"])
    if timeout_value is None:
        timeout_value = _telegram_config_value(cfg, "connect_timeout")

    tuning = {
        # Let Telethon repair short transport interruptions in-place. The outer
        # monitor loop remains the fallback after these retries are exhausted.
        "auto_reconnect": _parse_bool_value(auto_reconnect_value, default=True),
        "connection_retries": _resolve_int_setting(
            retries_value,
            default=5,
            min_value=-1,
            max_value=100,
        ),
        "retry_delay": _resolve_int_setting(
            delay_value,
            default=3,
            min_value=1,
            max_value=300,
        ),
    }
    timeout = _resolve_int_setting(
        timeout_value,
        default=None,
        min_value=5,
        max_value=300,
    )
    if timeout is not None:
        tuning["timeout"] = timeout
    return tuning


def _resolve_telegram_heartbeat_interval_seconds(cfg: Optional[dict] = None) -> int:
    cfg = cfg if isinstance(cfg, dict) else current_config
    value = _first_env_value(_TELEGRAM_HEARTBEAT_INTERVAL_ENV)
    if value is None:
        value = _telegram_config_value(cfg, "heartbeat_interval_seconds")
    resolved = _resolve_int_setting(value, default=30, min_value=0, max_value=3600)
    return int(resolved if resolved is not None else 30)


def _resolve_telegram_transient_reconnect_delay_seconds(cfg: Optional[dict] = None) -> int:
    cfg = cfg if isinstance(cfg, dict) else current_config
    value = _first_env_value((
        "TELEGRAM_TRANSIENT_RECONNECT_DELAY_SECONDS",
        "TG_TELEGRAM_TRANSIENT_RECONNECT_DELAY_SECONDS",
    ))
    if value is None:
        value = _telegram_config_value(cfg, "transient_reconnect_delay_seconds")
    resolved = _resolve_int_setting(value, default=5, min_value=1, max_value=300)
    return int(resolved if resolved is not None else 5)


def _build_telegram_ping_request():
    ping_id = (time.time_ns() // 1000) & 0x7FFFFFFFFFFFFFFF
    return functions.PingRequest(ping_id=ping_id)


async def _telegram_connection_heartbeat_loop(target_client, interval_seconds: int) -> None:
    if not target_client or interval_seconds <= 0:
        return
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            if not target_client.is_connected():
                return
        except Exception:
            return
        try:
            await target_client(_build_telegram_ping_request())
            debug_log(f"Telegram 心跳保活成功，间隔 {interval_seconds} 秒")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log_message(f"Telegram 心跳保活失败，准备重连: {e}")
            await _disconnect_client_safely(target_client)
            return


def _get_client_connect_lock() -> asyncio.Lock:
    global _CLIENT_CONNECT_LOCK
    if _CLIENT_CONNECT_LOCK is None:
        _CLIENT_CONNECT_LOCK = asyncio.Lock()
    return _CLIENT_CONNECT_LOCK


async def _disconnect_client_safely(target_client) -> None:
    if target_client is None:
        return
    try:
        await target_client.disconnect()
    except Exception as e:
        debug_log(f"断开 Telegram 客户端时忽略异常: {e}")


def _compute_reconnect_backoff_seconds(
    failure_count: int,
    *,
    base_delay: int = 5,
    max_delay: int = 300,
) -> int:
    try:
        count = int(failure_count)
    except Exception:
        count = 1
    if count <= 0:
        count = 1

    try:
        base = int(base_delay)
    except Exception:
        base = 5
    if base <= 0:
        base = 5

    try:
        cap = int(max_delay)
    except Exception:
        cap = 300
    if cap < base:
        cap = base

    # 5, 10, 20, 40, 80, 160, 300, 300...
    step = min(count - 1, 6)
    delay = base * (2 ** step)
    return max(base, min(delay, cap))


def _is_likely_transient_disconnect_error(err: Exception) -> bool:
    text = str(err or "").strip().lower()
    if not text:
        return False
    markers = (
        "server closed the connection",
        "0 bytes read on a total of 8 expected bytes",
        "incompletereaderror",
        "connection reset",
        "connection aborted",
        "broken pipe",
        "timed out",
        "timeout",
        "eof",
    )
    return any(marker in text for marker in markers)

# Semaphore for concurrency limiting
# Limit concurrent "expensive" operations (download/forward)
def _resolve_download_concurrency(cfg: dict) -> int:
    raw = None
    if isinstance(cfg, dict):
        raw = cfg.get('download_concurrency')
    if raw is None:
        raw = os.environ.get('TELEGRAM_DOWNLOAD_CONCURRENCY') or os.environ.get('DOWNLOAD_CONCURRENCY')
    try:
        val = int(raw)
    except Exception:
        val = 2
    return max(1, min(val, 8))


CONFIG_DOWNLOAD_CONCURRENCY = _resolve_download_concurrency(current_config)
DOWNLOAD_CONCURRENCY = CONFIG_DOWNLOAD_CONCURRENCY
DOWNLOAD_CONCURRENCY_OVERRIDE: Optional[int] = None
concurrency_semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
download_semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)


def _set_effective_download_concurrency(new_val: int, *, announce: bool = False, reason: str = "") -> None:
    global DOWNLOAD_CONCURRENCY, concurrency_semaphore, download_semaphore
    try:
        new_val = int(new_val)
    except Exception:
        new_val = 1
    new_val = max(1, new_val)
    if new_val == DOWNLOAD_CONCURRENCY:
        return
    DOWNLOAD_CONCURRENCY = new_val
    concurrency_semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
    download_semaphore = asyncio.Semaphore(DOWNLOAD_CONCURRENCY)
    _ensure_download_workers(DOWNLOAD_CONCURRENCY)
    if announce:
        suffix = f"{reason}" if reason else ""
        log_message(f"下载并发已更新: {DOWNLOAD_CONCURRENCY}{suffix}")


def _set_download_concurrency_override(
    new_override: Optional[int],
    *,
    queue_size: int = 0,
    threshold: int = 0,
    announce: bool = True,
    reason: str = "",
    persist_stats: bool = True,
) -> None:
    global DOWNLOAD_CONCURRENCY_OVERRIDE
    prev_override = DOWNLOAD_CONCURRENCY_OVERRIDE
    prev_effective = DOWNLOAD_CONCURRENCY

    if new_override is not None:
        try:
            new_override = int(new_override)
        except Exception:
            new_override = None
    if new_override is not None:
        new_override = max(1, new_override)
        if new_override > CONFIG_DOWNLOAD_CONCURRENCY:
            new_override = CONFIG_DOWNLOAD_CONCURRENCY

    if new_override == prev_override:
        return

    now_str = time.strftime('%Y-%m-%d %H:%M:%S')

    if new_override is None:
        DOWNLOAD_CONCURRENCY_OVERRIDE = None
        _set_effective_download_concurrency(CONFIG_DOWNLOAD_CONCURRENCY, announce=False)
        _download_queue_stats['last_throttle_at'] = now_str
        _download_queue_stats['last_throttle_reason'] = reason or "队列恢复"
        if announce and prev_override is not None:
            log_message(f"队列恢复，下载并发已恢复: {prev_effective} -> {DOWNLOAD_CONCURRENCY}")
    else:
        DOWNLOAD_CONCURRENCY_OVERRIDE = new_override
        new_effective = min(CONFIG_DOWNLOAD_CONCURRENCY, new_override)
        _set_effective_download_concurrency(new_effective, announce=False)
        _download_queue_stats['last_throttle_at'] = now_str
        if reason:
            _download_queue_stats['last_throttle_reason'] = reason
        else:
            _download_queue_stats['last_throttle_reason'] = f"队列积压 {queue_size}/{DOWNLOAD_QUEUE_MAXSIZE}"
        if announce:
            log_message(
                f"队列积压触发降速: {prev_effective} -> {DOWNLOAD_CONCURRENCY} "
                f"(queue={queue_size}/{DOWNLOAD_QUEUE_MAXSIZE}, threshold={threshold})"
            )

    if persist_stats:
        _update_download_queue_stats('concurrency', apply_throttle=False)


def _resolve_download_queue_maxsize(cfg: dict) -> int:
    raw = None
    if isinstance(cfg, dict):
        raw = cfg.get('download_queue_maxsize')
    if raw is None:
        raw = os.environ.get('TELEGRAM_DOWNLOAD_QUEUE_MAXSIZE') or os.environ.get('DOWNLOAD_QUEUE_MAXSIZE')
    try:
        val = int(raw)
    except Exception:
        val = 200
    return max(10, min(val, 5000))


def _apply_download_queue_config(cfg: dict, *, announce: bool = False) -> None:
    global DOWNLOAD_QUEUE_MAXSIZE, download_queue
    new_val = _resolve_download_queue_maxsize(cfg)
    if new_val == DOWNLOAD_QUEUE_MAXSIZE:
        return
    DOWNLOAD_QUEUE_MAXSIZE = new_val
    try:
        download_queue._maxsize = DOWNLOAD_QUEUE_MAXSIZE
    except Exception:
        pass
    _update_download_queue_stats('resize')
    if announce:
        log_message(f"下载队列上限已更新: {DOWNLOAD_QUEUE_MAXSIZE}")


DOWNLOAD_QUEUE_MAXSIZE = _resolve_download_queue_maxsize(current_config)
download_queue: asyncio.Queue = asyncio.Queue(maxsize=DOWNLOAD_QUEUE_MAXSIZE)
_download_workers: list = []
_update_download_queue_stats('init', queue_size=0)


def _ensure_download_workers(target_count: int) -> None:
    if target_count <= 0:
        target_count = 1
    # Only create/cancel workers when event loop is running.
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    current = len(_download_workers)
    if current < target_count:
        for idx in range(current + 1, target_count + 1):
            task = asyncio.create_task(_download_worker(idx))
            _download_workers.append(task)
        log_message(f"下载队列工作线程已扩展为 {target_count} 个")
    elif current > target_count:
        for _ in range(current - target_count):
            task = _download_workers.pop()
            task.cancel()
        log_message(f"下载队列工作线程已收缩为 {target_count} 个")


def _apply_download_concurrency(cfg: dict, *, announce: bool = False) -> None:
    global CONFIG_DOWNLOAD_CONCURRENCY, DOWNLOAD_CONCURRENCY_OVERRIDE
    new_val = _resolve_download_concurrency(cfg)
    if new_val == CONFIG_DOWNLOAD_CONCURRENCY and DOWNLOAD_CONCURRENCY_OVERRIDE is None:
        return
    CONFIG_DOWNLOAD_CONCURRENCY = new_val
    if DOWNLOAD_CONCURRENCY_OVERRIDE is not None and DOWNLOAD_CONCURRENCY_OVERRIDE > CONFIG_DOWNLOAD_CONCURRENCY:
        DOWNLOAD_CONCURRENCY_OVERRIDE = CONFIG_DOWNLOAD_CONCURRENCY
    effective = CONFIG_DOWNLOAD_CONCURRENCY
    reason = ""
    if DOWNLOAD_CONCURRENCY_OVERRIDE is not None:
        effective = min(CONFIG_DOWNLOAD_CONCURRENCY, DOWNLOAD_CONCURRENCY_OVERRIDE)
        if DOWNLOAD_CONCURRENCY_OVERRIDE < CONFIG_DOWNLOAD_CONCURRENCY:
            reason = " (队列积压降速中)"
    _set_effective_download_concurrency(effective, announce=announce, reason=reason)
    _update_download_queue_stats('concurrency', apply_throttle=False)


def _resolve_startup_tv_whitelist_scan_limit(cfg: dict) -> int:
    raw = None
    if isinstance(cfg, dict):
        raw = cfg.get('startup_tv_whitelist_scan_limit')
    if raw is None:
        raw = os.environ.get('STARTUP_TV_WHITELIST_SCAN_LIMIT') or os.environ.get('TG_STARTUP_TV_WHITELIST_SCAN_LIMIT')
    try:
        val = int(raw)
    except Exception:
        val = STARTUP_TV_WHITELIST_SCAN_LIMIT
    return max(0, min(val, 200))

async def ensure_client_connected():
    """Ensures the Telethon client is connected and authenticated."""
    global client, current_config

    # Prioritize environment variables
    api_id_env = os.environ.get('TELEGRAM_API_ID')
    api_hash_env = os.environ.get('TELEGRAM_API_HASH')

    if api_id_env and api_hash_env:
        api_id = int(api_id_env)
        api_hash = api_hash_env
        log_message("使用环境变量中的 Telegram API 凭据。" )
    else:
        api_id = current_config['telegram'].get('api_id')
        api_hash = current_config['telegram'].get('api_hash')
        if api_id or api_hash:
            log_message("警告: 建议将 Telegram API 凭据存储在环境变量中而不是 config.json 中。" )

    # Construct full path for session file
    session_file_path = os.path.join(CONFIG_DIR, current_config['telegram'].get('session_name', 'telegram_monitor'))
    
    if not api_id or not api_hash:
        log_message("Telegram API 凭据未设置。无法启动监控。" )
        return False

    async with _get_client_connect_lock():
        # If client exists, always prefer reconnecting the same instance first.
        if client is not None:
            try:
                if client.is_connected():
                    if await client.is_user_authorized():
                        return True
                    log_message("现有客户端未授权。" )
                    await _disconnect_client_safely(client)
                    client = None
                else:
                    log_message("检测到现有 Telegram 客户端已断开，尝试复用会话重连...")
                    await client.connect()
                    if not await client.is_user_authorized():
                        log_message("Telethon 客户端未授权。请通过 Web UI 进行认证。" )
                        await _disconnect_client_safely(client)
                        client = None
                        return False
                    log_message("Telethon 客户端已连接并授权。" )
                    return True
            except FloodWaitError as e:
                log_message(f"遇到 FloodWaitError，等待 {e.seconds} 秒...")
                await asyncio.sleep(e.seconds)
                return False
            except Exception as e:
                log_message(f"复用现有 Telegram 会话重连失败: {e}")
                traceback.print_exc()
                stale_client = client
                client = None
                await _disconnect_client_safely(stale_client)

        # Attempt to create and connect client
        # Pre-configure the session database with WAL mode before creating client
        db_file = session_file_path + '.session'
        try:
            conn = sqlite3.connect(db_file, timeout=10)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA busy_timeout=10000')
            conn.commit()
            conn.close()
            log_message("✓ Session数据库已配置为WAL模式")
        except Exception as e:
            log_message(f"警告: 无法预配置数据库 (将继续): {e}")
        
        client_args = {
            'session': session_file_path,
            'api_id': api_id,
            'api_hash': api_hash,
        }
        client_args.update(_resolve_telegram_client_tuning(current_config))

        telethon_proxy = _build_telethon_proxy_from_config(current_config)
        if telethon_proxy:
            try:
                proxy_host = telethon_proxy[1] if len(telethon_proxy) > 1 else "?"
                proxy_port = telethon_proxy[2] if len(telethon_proxy) > 2 else "?"
                log_message(f"使用 Telegram 代理：{proxy_host}:{proxy_port}")
                client_args['proxy'] = telethon_proxy
            except Exception as e:
                log_message(f"解析 Telegram 代理配置失败，将不使用代理: {e}")
                traceback.print_exc()

        new_client = TelegramClient(**client_args) # Modified to use full path and proxy
        client = new_client
        try:
            log_message("尝试连接到 Telegram...")
            await new_client.connect()
            if not await new_client.is_user_authorized():
                log_message("Telethon 客户端未授权。请通过 Web UI 进行认证。" )
                await _disconnect_client_safely(new_client)
                if client is new_client:
                    client = None
                return False
            log_message("Telethon 客户端已连接并授权。" )
            return True
        except FloodWaitError as e:
            log_message(f"遇到 FloodWaitError，等待 {e.seconds} 秒...")
            await asyncio.sleep(e.seconds)
            await _disconnect_client_safely(new_client)
            if client is new_client:
                client = None
            return False
        except Exception as e:
            log_message(f"连接或授权 Telethon 客户端失败: {e}")
            traceback.print_exc() # Add this line
            await _disconnect_client_safely(new_client)
            if client is new_client:
                client = None
            return False

def _register_event_handlers():
    global _HANDLER_CLIENT
    if client is None:
        return
    if _HANDLER_CLIENT is client:
        return
    try:
        if _HANDLER_CLIENT is not None:
            _HANDLER_CLIENT.remove_event_handler(new_message_handler)
    except Exception:
        pass
    client.add_event_handler(new_message_handler, events.NewMessage())
    _HANDLER_CLIENT = client


async def _catch_up_missed_telegram_updates(target_client) -> None:
    """Replay updates missed while the client transport was disconnected."""
    catch_up = getattr(target_client, "catch_up", None)
    if not callable(catch_up):
        return
    try:
        await catch_up()
        log_message("Telegram 断线消息补拉完成。")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log_message(f"Telegram 断线消息补拉失败，将继续在线监听: {e}")


async def keep_client_connected():
    base_reconnect_delay = 5
    max_reconnect_delay = 300
    consecutive_failures = 0
    while True:
        sleep_seconds = base_reconnect_delay
        try:
            ok = await ensure_client_connected()
            if not ok:
                consecutive_failures += 1
                sleep_seconds = _compute_reconnect_backoff_seconds(
                    consecutive_failures,
                    base_delay=base_reconnect_delay,
                    max_delay=max_reconnect_delay,
                )
                log_message(f"Telegram 客户端暂不可用，{sleep_seconds} 秒后重试。")
                await asyncio.sleep(sleep_seconds)
                continue

            _register_event_handlers()
            _ensure_hdhive_retry_worker()
            active_client = client
            await _catch_up_missed_telegram_updates(active_client)
            started_at = time.monotonic()
            heartbeat_task = None
            heartbeat_interval = _resolve_telegram_heartbeat_interval_seconds(current_config)
            if heartbeat_interval > 0:
                log_message(f"Telegram 长连接心跳保活已启用，每 {heartbeat_interval} 秒发送一次 ping。")
                heartbeat_task = asyncio.create_task(
                    _telegram_connection_heartbeat_loop(active_client, heartbeat_interval)
                )
            try:
                await active_client.run_until_disconnected()
                online_seconds = int(max(0.0, time.monotonic() - started_at))
                consecutive_failures = 0
                sleep_seconds = _resolve_telegram_transient_reconnect_delay_seconds(current_config)
                log_message(f"Telegram 长连接已断开（在线 {online_seconds} 秒），{sleep_seconds} 秒后重连...")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if _is_likely_transient_disconnect_error(e):
                    consecutive_failures = 0
                    sleep_seconds = _resolve_telegram_transient_reconnect_delay_seconds(current_config)
                    log_message(f"Telegram 网络连接中断，将在 {sleep_seconds} 秒后重连: {e}")
                else:
                    consecutive_failures += 1
                    sleep_seconds = _compute_reconnect_backoff_seconds(
                        consecutive_failures,
                        base_delay=base_reconnect_delay,
                        max_delay=max_reconnect_delay,
                    )
                    log_message(f"Telegram 长连接异常断开，将在 {sleep_seconds} 秒后重连: {e}")
                    traceback.print_exc()
            finally:
                if heartbeat_task is not None:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass
                if active_client is not None and active_client.is_connected():
                    await _disconnect_client_safely(active_client)
        except Exception as e:
            consecutive_failures += 1
            sleep_seconds = _compute_reconnect_backoff_seconds(
                consecutive_failures,
                base_delay=base_reconnect_delay,
                max_delay=max_reconnect_delay,
            )
            log_message(f"重连检查失败，将在 {sleep_seconds} 秒后重试: {e}")
            traceback.print_exc()
        await asyncio.sleep(sleep_seconds)

async def reliable_action(action_name, coro_func, *args, **kwargs):
    """
    Executes a coroutine with automatic retry on FloodWaitError.
    Uses a semaphore to limit global concurrency.
    Includes a timeout mechanism to prevent indefinite hanging (e.g. stalled downloads).
    """
    timeout = kwargs.pop('timeout', 1800) # Default timeout 30 minutes
    max_retries = 5
    attempt = 0
    
    async with concurrency_semaphore:
        while attempt < max_retries:
            try:
                # Wrap the coroutine with a timeout
                return await asyncio.wait_for(coro_func(*args, **kwargs), timeout=timeout)
            except FloodWaitError as e:
                attempt += 1
                wait_time = e.seconds + 5 # Add a small buffer of 5 seconds
                log_message(f"[{action_name}] 遇到 FloodWaitError。等待 {wait_time} 秒后重试 (尝试次数: {attempt}/{max_retries})...")
                await asyncio.sleep(wait_time)
            except asyncio.TimeoutError:
                log_message(f"[{action_name}] 操作超时 ({timeout}秒)。放弃本次尝试。")
                # Usually timeout means network stuck, retrying immediately might help or might not.
                # Let's count it as a failure for now to release semaphore.
                return None 
            except Exception as e:
                log_message(f"[{action_name}] 发生错误: {e}")
                # traceback.print_exc() # Reduce noise for known errors
                # For non-flood errors, we stop retrying to avoid infinite loops on hard failures.
                raise e 
        
        log_message(f"[{action_name}] 超过最大重试次数，放弃操作。")
        return None


async def reliable_download_action(action_name, coro_func, *args, **kwargs):
    """
    Executes a coroutine with automatic retry on FloodWaitError.
    Uses a dedicated download semaphore to avoid blocking message forwarding.
    Includes a timeout mechanism to prevent indefinite hanging.
    """
    timeout = kwargs.pop('timeout', 1800)
    max_retries = 5
    attempt = 0

    async with download_semaphore:
        while attempt < max_retries:
            try:
                return await asyncio.wait_for(coro_func(*args, **kwargs), timeout=timeout)
            except FloodWaitError as e:
                attempt += 1
                wait_time = e.seconds + 5
                log_message(f"[{action_name}] 遇到 FloodWaitError。等待 {wait_time} 秒后重试 (尝试次数: {attempt}/{max_retries})...")
                await asyncio.sleep(wait_time)
            except asyncio.TimeoutError:
                log_message(f"[{action_name}] 操作超时 ({timeout}秒)。放弃本次尝试。")
                return None
            except Exception as e:
                log_message(f"[{action_name}] 发生错误: {e}")
                raise e

        log_message(f"[{action_name}] 超过最大重试次数，放弃操作。")
        return None


def _enqueue_download_task(task: dict) -> tuple[bool, str]:
    if download_queue is None:
        return False, "queue_not_ready"
    try:
        download_queue.put_nowait(task)
        _update_download_queue_stats('enqueue')
        _schedule_download_queue_alert(download_queue.qsize())
        return True, "queued"
    except asyncio.QueueFull:
        _update_download_queue_stats('drop', reason='queue_full')
        return False, "queue_full"


async def _download_worker(worker_id: int):
    log_message(f"下载队列 Worker#{worker_id} 已启动")
    while True:
        try:
            task = await download_queue.get()
            _update_download_queue_stats('dequeue')
            try:
                await _handle_download_task(task)
            except Exception as e:
                log_message(f"下载队列 Worker#{worker_id} 处理异常: {e}")
            finally:
                download_queue.task_done()
        except asyncio.CancelledError:
            log_message(f"下载队列 Worker#{worker_id} 已停止")
            break
        except Exception as e:
            log_message(f"下载队列 Worker#{worker_id} 循环异常: {e}")
            await asyncio.sleep(1)


async def _handle_download_task(task: dict) -> None:
    msg = task.get('msg')
    if not msg:
        return
    restricted_entry = task.get('restricted_entry') or {}
    restricted_channel_id = task.get('restricted_channel_id')
    media_type_detected = task.get('media_type_detected') or 'unknown'
    chat_id = task.get('chat_id')

    download_directory = (task.get('download_directory') or restricted_entry.get('download_directory') or '').strip()
    if not download_directory:
        log_message(f"跳过下载 {media_type_detected}，因为未配置下载目录。")
        return

    try:
        os.makedirs(download_directory, exist_ok=True)
    except Exception as e:
        log_message(f"创建下载目录失败: {download_directory} err={e}")
        return

    # Smart filename generation
    base_name = str(msg.id)
    download_target = msg
    primary_document = _get_primary_document(msg)
    if isinstance(getattr(msg, 'media', None), MessageMediaWebPage) and primary_document:
        download_target = primary_document
    original_ext = ".mp4"
    original_filename = None
    expected_size = 0

    if media_type_detected == 'photo':
        original_ext = ".jpg"
    elif media_type_detected == 'audio':
        original_ext = ".mp3"

    if primary_document:
        expected_size = primary_document.size if hasattr(primary_document, 'size') else 0
        for attr in getattr(primary_document, 'attributes', []) or []:
            if hasattr(attr, 'file_name') and attr.file_name:
                original_filename = attr.file_name
                if '.' in original_filename:
                    original_ext = os.path.splitext(original_filename)[1].lower()
                break

    if not original_filename:
        if msg.video and hasattr(msg.video, 'mime_type') and msg.video.mime_type:
            ext = get_extension_from_mime(msg.video.mime_type)
            if ext:
                original_ext = ext
            expected_size = msg.video.size if hasattr(msg.video, 'size') else 0
        elif primary_document and hasattr(primary_document, 'mime_type') and primary_document.mime_type:
            ext = get_extension_from_mime(primary_document.mime_type)
            if ext:
                original_ext = ext

    final_filename = ""
    final_folder_path = download_directory

    # Check for Album/Grouped Media
    if msg.grouped_id:
        try:
            search_min_id = msg.id - 10
            search_max_id = msg.id + 10
            nearby_msgs = await client.get_messages(
                chat_id,
                limit=50,
                min_id=search_min_id if search_min_id > 0 else 0,
                max_id=search_max_id
            )
            if nearby_msgs is None:
                nearby_msgs = []
            else:
                nearby_msgs = list(nearby_msgs)
            album_msgs = [m for m in nearby_msgs if m.grouped_id == msg.grouped_id]
            if not any(m.id == msg.id for m in album_msgs):
                album_msgs.append(msg)
            album_msgs.sort(key=lambda m: m.id)

            album_caption = ""
            for m in album_msgs:
                if m.message:
                    album_caption = m.message
                    break

            grouped_id_key = int(msg.grouped_id)
            folder_name = _album_folder_cache.get(grouped_id_key, "")
            if not folder_name:
                folder_name = str(msg.grouped_id)
                if album_caption:
                    keywords = extract_keywords(album_caption, limit=30)
                    if keywords:
                        folder_name = keywords
                _album_folder_cache[grouped_id_key] = folder_name

            final_folder_path = os.path.join(download_directory, folder_name)
            os.makedirs(final_folder_path, exist_ok=True)

            try:
                type_sequence = []
                for m in album_msgs:
                    m_ext = ".jpg"
                    if m.video:
                        m_ext = ".mp4"
                    elif m.document:
                        if hasattr(m.document, 'mime_type') and m.document.mime_type:
                            m_ext = "." + m.document.mime_type.split('/')[-1]
                    if m_ext == original_ext:
                        type_sequence.append(m.id)

                if msg.id in type_sequence:
                    index = type_sequence.index(msg.id) + 1
                else:
                    index = len(type_sequence) + 1
            except ValueError:
                index = msg.id

            final_filename = f"{folder_name}_{index}{original_ext}"
            log_message(
                f"检测到相册消息 (Group: {msg.grouped_id})。按类型编号 - {media_type_detected}: {index}。"
                f"归档至: '{folder_name}/{final_filename}'"
            )
        except Exception as e:
            final_filename = f"{base_name}{original_ext}"
    if not final_filename:
        try:
            potential_name = msg.message or ""
            if potential_name:
                clean_name = sanitize_filename(potential_name, limit=60)
                if clean_name:
                    final_filename = f"{clean_name}{original_ext}"
                else:
                    final_filename = f"{base_name}{original_ext}"
            elif original_filename:
                clean_name = sanitize_filename(os.path.splitext(original_filename)[0], limit=60)
                if clean_name:
                    final_filename = f"{clean_name}{original_ext}"
                else:
                    final_filename = f"{base_name}{original_ext}"
            else:
                final_filename = f"{base_name}{original_ext}"
        except Exception:
            final_filename = f"{base_name}{original_ext}"

    file_path = os.path.join(final_folder_path, final_filename)
    safe_file_path = _resolve_non_conflicting_path(file_path, msg.id)
    if safe_file_path != file_path:
        log_message(f"检测到同名文件，改用防覆盖路径: {os.path.basename(safe_file_path)}")
    file_path = safe_file_path

    size_info = f" (预计 {expected_size / (1024*1024):.1f}MB)" if expected_size > 0 else ""
    source_url = _extract_first_url_from_text(msg.message or "")
    source_title = _extract_title_for_download(msg, original_filename or "")
    source_resolution = _extract_video_resolution_text(msg)
    details = []
    if source_url:
        details.append(f"原链接: {source_url}")
    if source_title:
        details.append(f"标题: {source_title}")
    if source_resolution:
        details.append(f"分辨率: {source_resolution}")
    detail_text = f" | {' | '.join(details)}" if details else ""
    log_message(f"开始下载 {media_type_detected}{size_info} 到 {file_path}...{detail_text}")

    while True:
        can_download, risk_reason, retry_after = _check_download_risk_controls(
            restricted_channel_id=restricted_channel_id,
            download_directory=final_folder_path,
            msg=msg,
            expected_size=expected_size,
        )
        if can_download:
            break

        if retry_after > 0:
            log_message(f"触发下载风控，已进入队列等待 {retry_after}s 后重试: {risk_reason}")
            await asyncio.sleep(retry_after)
            continue

        log_message(f"触发下载风控，已跳过下载: {risk_reason}")
        return

    try:
        progress_cb = None
        if expected_size > 50 * 1024 * 1024:
            progress_cb = create_progress_callback(file_path, media_type_detected)
        download_timeout = _compute_download_timeout_seconds(expected_size)
        log_message(
            f"下载超时设置 [{media_type_detected}]: {download_timeout}s "
            f"(文件大小: {expected_size / (1024 * 1024):.1f}MB)"
        )

        downloaded_file = await reliable_download_action(
            f"下载 {media_type_detected} {msg.id}",
            client.download_media,
            download_target,
            file=file_path,
            progress_callback=progress_cb,
            timeout=download_timeout,
        )

        if downloaded_file:
            actual_size = os.path.getsize(downloaded_file) if os.path.exists(downloaded_file) else 0
            completion_details = []
            if source_url:
                completion_details.append(f"原链接: {source_url}")
            if source_title:
                completion_details.append(f"标题: {source_title}")
            if source_resolution:
                completion_details.append(f"分辨率: {source_resolution}")
            completion_detail_text = f" | {' | '.join(completion_details)}" if completion_details else ""
            if expected_size > 0 and actual_size > 0:
                size_diff_percent = abs(actual_size - expected_size) / expected_size * 100
                if size_diff_percent > 5:
                    log_message(
                        f"警告: 下载文件大小异常 - 预期{expected_size/(1024*1024):.1f}MB，"
                        f"实际{actual_size/(1024*1024):.1f}MB (差异{size_diff_percent:.1f}%)"
                    )
                else:
                    log_message(
                        f"{media_type_detected} 已成功下载到 {downloaded_file} "
                        f"({actual_size/(1024*1024):.1f}MB)。{completion_detail_text}"
                    )
            else:
                log_message(f"{media_type_detected} 已成功下载到 {downloaded_file}。{completion_detail_text}")
        else:
            log_message(f"{media_type_detected} 下载失败。")
    except Exception as e:
        log_message(f"{media_type_detected} 下载异常: {e}")

def extract_keywords(text, limit=30):
    """
    极简提取关键词 - 去除停用词和描述词，只保留核心内容。
    常见停用词：的、和、是、了、在、有、也、被、以、为、与、并、或、等
    """
    import re
    import emoji
    
    if not text:
        return ""
    
    # 1. Remove URLs
    text = re.sub(r'http[s]?://\S+', '', text)
    text = re.sub(r'www\.\S+', '', text)
    text = re.sub(r'(?:t\.me|telegram\.me|telegram\.dog)/\S+', '', text, flags=re.IGNORECASE)

    # 2. Remove User Mentions (@username)
    text = re.sub(r'@\w+', '', text)

    # 3. Remove Emojis
    try:
        text = emoji.replace_emoji(text, replace='')
    except:
        pass

    # 4. Remove illegal chars
    text = re.sub(r'[\\/*?:"<>|]', '', text)
    
    # 5. Remove blacklist keywords
    filename_blacklist = current_config.get('filename_blacklist', [])
    for keyword in filename_blacklist:
        try:
            if keyword:
                text = re.sub(re.escape(keyword), '', text, flags=re.IGNORECASE)
        except:
            pass
    
    # 6. Normalize separators and tokenize
    # 目标：尽量保持语义词组，避免“硬截断”导致断句断词
    text = re.sub(r'[\r\n\t]+', ' ', text)
    text = re.sub(r'[，。！？、；：,!.?;:【】\[\]()（）“”"\'<>《》·•…—\-]+', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()

    stopwords = {
        '的', '和', '是', '了', '在', '有', '也', '被', '以', '为', '与', '并', '或', '等',
        '这', '那', '就', '还', '把', '给', '向', '一个', '一些', '我们', '你们', '他们'
    }

    # 词元提取：英文/数字串 + 连续中文串(>=2)
    tokens = re.findall(r'[A-Za-z0-9]+|[\u4e00-\u9fff]{2,}', text)
    if not tokens:
        # 兜底：若无法分词，至少返回清洗后的整句（不再硬截词）
        return text[:limit].strip() if len(text) <= limit else text[:limit].rstrip()

    filtered_tokens = []
    seen = set()
    for token in tokens:
        token = token.strip()
        if not token:
            continue
        if token in stopwords:
            continue
        if len(token) == 1 and re.match(r'[\u4e00-\u9fff]', token):
            continue
        if token.lower() in {'tg', 'telegram', '频道', '视频', '图片'}:
            # 通用噪声词降权（可根据需要保留）
            continue
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        filtered_tokens.append(token)

    if not filtered_tokens:
        filtered_tokens = tokens[:]

    # 7. 按词元拼接到 limit，避免中间截断
    result_tokens = []
    current_len = 0
    for token in filtered_tokens:
        add_len = len(token) if not result_tokens else len(token) + 1  # +1 for underscore
        if current_len + add_len > limit:
            break
        result_tokens.append(token)
        current_len += add_len

    if not result_tokens:
        # 极端情况下取首词前缀
        token = filtered_tokens[0]
        return token[:limit].strip()

    return '_'.join(result_tokens).strip('_ ').strip()

def sanitize_filename(text, limit=60):
    """
    Sanitizes a string to be safe for filenames.
    Removes illegal chars, emojis, URLs, mentions, and promotional spam.
    Truncates to a specified limit.
    """
    import re
    import emoji # Make sure to import emoji if not top-level
    
    if not text:
        return ""
    
    # 1. Remove URLs
    text = re.sub(r'http[s]?://\S+', '', text)
    text = re.sub(r'www\.\S+', '', text)
    text = re.sub(r'(?:t\.me|telegram\.me|telegram\.dog)/\S+', '', text, flags=re.IGNORECASE)

    # 2. Remove User Mentions (@username)
    text = re.sub(r'@\w+', '', text)

    # 3. Remove Spam Phrases (Regex for common promotional text)
    # spam_patterns removed as per user request to use only custom blacklist
    pass
    filename_blacklist = current_config.get('filename_blacklist', [])
    for keyword in filename_blacklist:
        try:
            if keyword:
                text = re.sub(re.escape(keyword), '', text, flags=re.IGNORECASE)
        except:
            pass

    # 5. Remove Emojis
    try:
        text = emoji.replace_emoji(text, replace='')
    except:
        pass # If emoji module fails or not loaded

    # 5. Simple Illegal Char Removal
    # Windows: \ / : * ? " < > |
    text = re.sub(r'[\\/*?:"<>|]', '', text)
    
    # 6. Collapse multiple spaces and trim
    text = re.sub(r'\s+', ' ', text).strip()
    
    # 7. Truncate
    if len(text) > limit:
        text = text[:limit].rstrip()
        
    return text.strip()

@lru_cache(maxsize=1024)
def _compile_keyword_regex(pattern_str: str):
    try:
        return re.compile(pattern_str, re.IGNORECASE | re.DOTALL)
    except Exception:
        return None


def match_keyword(pattern, text, text_lower: Optional[str] = None):
    """Checks if a pattern (regex or string) matches the text."""
    if not pattern:
        return False
    if text is None:
        text = ""  # Ensure text is at least an empty string

    pattern_str = str(pattern).strip()
    if not pattern_str:
        return False
    text_str = str(text)
    if text_lower is None:
        text_lower = text_str.lower()

    try:
        # 1. 优先尝试完全匹配字符串（忽略大小写）
        if pattern_str.lower() in text_lower:
            return True

        # 2. 尝试作为正则表达式匹配
        regex = _compile_keyword_regex(pattern_str)
        if regex and regex.search(text_str):
            return True
    except Exception:
        # 如果正则解析失败，上面已经做了字符串包含检查，这里直接返回 False
        pass
    return False


def _normalize_keyword_list(value) -> List[str]:
    if not value:
        return []
    if isinstance(value, list):
        items = value
    elif isinstance(value, str):
        items = [v.strip() for v in value.split(',')]
    else:
        items = [str(value).strip()]
    return [str(v).strip() for v in items if str(v).strip()]


# 正文行起始标记：命中后即认为进入简介/正文区，不再属于标题域
_DRAMA_BODY_LINE_RE = re.compile(
    r'^\s*(?:简介|剧情简介|剧情介绍|剧情|内容简介|内容|介绍|梗概|synopsis|plot)\s*[:：]?',
    re.IGNORECASE,
)
_HASHTAG_RE = re.compile(r'#[^\s#]+')
_TITLE_SCOPE_MAX_LINES = 3


def extract_title_match_scope(text: Optional[str]) -> str:
    """追剧大名单匹配用的「标题域」：消息头部的标题/集数行 + 全文 #标签。

    大名单词条是机器批量生成的（榜单抓取 + 季数后缀剥离），难免出现
    「重生」「潜伏」这类本身是常用词的短标题；若对整条 caption 做子串匹配，
    简介里出现该词（如“意外重生在封神大战之前”）就会误中不相关的剧。
    因此大名单词条只在标题域匹配；用户自定义黑白名单仍走全文匹配。
    """
    if not text:
        return ""
    raw = str(text)
    scope_lines: List[str] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if _DRAMA_BODY_LINE_RE.match(line):
            break
        scope_lines.append(line)
        if len(scope_lines) >= _TITLE_SCOPE_MAX_LINES:
            break
    tags = _HASHTAG_RE.findall(raw)
    if tags:
        scope_lines.append(" ".join(tags))
    return "\n".join(scope_lines)


def _evaluate_channel_whitelists(
    message_text: str,
    channel_whitelist,
    tv_whitelist,
    tv_drama_whitelist,
) -> Tuple[bool, bool, str]:
    """Require each configured whitelist source to match independently.

    tv_whitelist（全局/频道自定义关键词）走全文匹配；
    tv_drama_whitelist（追剧大名单词条）只在标题域匹配，防短标题误中简介正文。
    """
    text = str(message_text or "")
    text_lower = text.lower()
    channel_keywords = _normalize_keyword_list(channel_whitelist)
    tv_keywords = _normalize_keyword_list(tv_whitelist)
    drama_keywords = _normalize_keyword_list(tv_drama_whitelist)

    def matches_any(keywords: List[str], target: str, target_lower: str) -> bool:
        return bool(target) and any(
            match_keyword(keyword, target, target_lower) for keyword in keywords
        )

    channel_hit = matches_any(channel_keywords, text, text_lower)
    tv_hit = matches_any(tv_keywords, text, text_lower)
    drama_scope = extract_title_match_scope(text)
    drama_hit = matches_any(drama_keywords, drama_scope, drama_scope.lower())

    if channel_keywords and not channel_hit:
        return False, drama_hit, "channel"
    if (tv_keywords or drama_keywords) and not (tv_hit or drama_hit):
        return False, drama_hit, "tv"
    return True, drama_hit, ""


async def _extract_message_text_for_filter(msg, chat_id: int) -> str:
    message_text_for_filter = msg.message or ""
    if message_text_for_filter:
        return message_text_for_filter
    if not msg.grouped_id:
        return ""
    try:
        nearby_msgs = await client.get_messages(
            chat_id,
            limit=50,
            min_id=max(msg.id - 20, 0),
            max_id=msg.id + 20
        )
        nearby_msgs = list(nearby_msgs) if nearby_msgs else []
        for m in nearby_msgs:
            if m.grouped_id == msg.grouped_id and m.message:
                return m.message or ""
    except Exception:
        pass
    return ""


def _build_tv_whitelist_for_channel(channel_id: int, channel_filters_cfg: dict, use_drama_library: bool = True) -> List[str]:
    if not isinstance(channel_filters_cfg, dict):
        return []
    channel_filters = channel_filters_cfg.get('channels', {}) if isinstance(channel_filters_cfg, dict) else {}
    channel_rule = channel_filters.get(str(channel_id), {}) if isinstance(channel_filters, dict) else {}
    global_rule = channel_filters_cfg.get('global', {}) if isinstance(channel_filters_cfg, dict) else {}
    drama_rule = channel_filters_cfg.get('drama', {}) if isinstance(channel_filters_cfg, dict) else {}
    return (
        _normalize_keyword_list(global_rule.get('whitelist'))
        + _normalize_keyword_list(channel_rule.get('whitelist'))
        + (_drama_whitelist_terms(drama_rule) if use_drama_library else [])
    )


async def _startup_scan_tv_whitelist(limit: int = STARTUP_TV_WHITELIST_SCAN_LIMIT) -> None:
    if client is None:
        return
    restricted_channels = current_config.get('restricted_channels', [])
    if not restricted_channels:
        return
    channel_filters_cfg = load_channel_filters()

    for restricted_entry in restricted_channels:
        if restricted_entry.get('enabled', True) is False:
            continue
        restricted_channel_id = restricted_entry.get('channel_id')
        try:
            restricted_channel_id = int(restricted_channel_id)
        except (ValueError, TypeError):
            continue

        tv_whitelist = _build_tv_whitelist_for_channel(
            restricted_channel_id, channel_filters_cfg, use_drama_library=False)
        drama_terms = (
            _drama_whitelist_terms(channel_filters_cfg.get('drama', {}))
            if restricted_entry.get('use_drama_library', True) is not False
            else []
        )
        if not tv_whitelist and not drama_terms:
            continue

        try:
            recent_msgs = await client.get_messages(restricted_channel_id, limit=limit)
        except Exception as e:
            log_message(f"获取频道 {restricted_channel_id} 最近消息失败: {e}")
            continue

        if not recent_msgs:
            continue
        for msg in reversed(list(recent_msgs)):
            if not msg:
                continue
            message_text_for_filter = await _extract_message_text_for_filter(msg, restricted_channel_id)
            if not message_text_for_filter:
                continue
            message_text_lower = message_text_for_filter.lower()
            if any(match_keyword(keyword, message_text_for_filter, message_text_lower) for keyword in tv_whitelist):
                prefilter_hit = True
            else:
                # 大名单词条只在标题域匹配（防短标题误中简介正文）
                title_scope = extract_title_match_scope(message_text_for_filter)
                title_scope_lower = title_scope.lower()
                prefilter_hit = any(
                    match_keyword(keyword, title_scope, title_scope_lower)
                    for keyword in drama_terms
                )
            if not prefilter_hit:
                continue
            event = SimpleNamespace(chat_id=restricted_channel_id, message=msg, chat=getattr(msg, 'chat', None))
            try:
                await new_message_handler(event, backfill=True)
            except Exception as e:
                log_message(f"回溯处理消息失败: ch={restricted_channel_id} msg={getattr(msg, 'id', '-')}, err={e}")


# --- Message Handler ---
async def new_message_handler(event, *, backfill: bool = False):
    try:
        chat_title = "Unknown"
        if hasattr(event, 'chat') and hasattr(event.chat, 'title'):
            chat_title = event.chat.title
        debug_log(f" 收到原始消息 - 来源: {chat_title} (ID: {event.chat_id}) | MsgID: {event.message.id}")
    except Exception as e:
        debug_log(f" 解析消息来源时报错: {e}")

    msg = event.message
    if not msg:
        debug_log(" 消息内容为空，忽略")
        return

    # 自动点击机器人的私聊回链（按钮交互频道）：优先于其它处理
    if not backfill:
        try:
            if await _handle_auto_click_bot_reply(event, msg):
                return
        except Exception as e:
            log_message(f"处理机器人回链失败: {e}")

    # --- 全局黑名单检查 ---
    global_blacklist = current_config.get('global_blacklist_keywords', [])
    if global_blacklist and msg.message:
        msg_text = msg.message
        msg_text_lower = msg_text.lower()
        for keyword in global_blacklist:
            if match_keyword(keyword, msg_text, msg_text_lower):
                debug_log(f" 触发全局黑名单关键词 '{keyword}'，跳过消息 {msg.id}")
                return

    # Check for restricted channels first
    debug_log(f" 当前配置中有 {len(current_config.get('restricted_channels', []))} 个关注频道")
    for restricted_entry in current_config.get('restricted_channels', []):
        restricted_channel_id = restricted_entry.get('channel_id')
        try:
            restricted_channel_id = int(restricted_channel_id)
        except (ValueError, TypeError):
            continue

        if event.chat_id == restricted_channel_id:
            debug_log(f" 命中关注频道: {chat_title} ({restricted_channel_id})")

            if restricted_entry.get('enabled', True) is False:
                debug_log(f"频道 {restricted_channel_id} 任务已暂停，跳过消息 {getattr(msg, 'id', '-')}")
                return

            # --- Auto-update Channel Name if Empty ---
            if not restricted_entry.get('channel_name') and chat_title != "Unknown":
                try:
                    # Find index in actual config list
                    for i, entry in enumerate(current_config.get('restricted_channels', [])):
                        if int(entry.get('channel_id')) == event.chat_id:
                            current_config['restricted_channels'][i]['channel_name'] = chat_title
                            save_config(current_config)
                            log_message(f"已自动补全频道名称: {chat_title}")
                            break
                except Exception as e:
                    debug_log(f" 自动补全名称失败: {e}")

            msg = event.message
            if not msg:
                debug_log(" 消息内容为空，忽略")
                return

            media_trace = _build_media_trace(msg)

            message_text_for_filter = msg.message or ""
            if not message_text_for_filter and msg.grouped_id:
                try:
                    nearby_msgs = await client.get_messages(
                        event.chat_id,
                        limit=50,
                        min_id=max(msg.id - 20, 0),
                        max_id=msg.id + 20
                    )
                    nearby_msgs = list(nearby_msgs) if nearby_msgs else []
                    for m in nearby_msgs:
                        if m.grouped_id == msg.grouped_id and m.message:
                            message_text_for_filter = m.message
                            break
                except Exception:
                    pass

            force_forward_all = bool(restricted_entry.get('force_forward_all', False))
            message_text_lower = message_text_for_filter.lower() if message_text_for_filter else ""

            if not force_forward_all:
                # tvchannel_filters.json 的全局/频道规则始终生效（无需旧开关）；
                # 追剧大名单有独立开关：关掉后该频道只用自定义黑白名单
                extra_blacklist = []
                extra_whitelist = []
                tv_drama_whitelist = []
                channel_filters_cfg = load_channel_filters()
                channel_filters = channel_filters_cfg.get('channels', {}) if isinstance(channel_filters_cfg, dict) else {}
                channel_rule = channel_filters.get(str(restricted_channel_id), {}) if isinstance(channel_filters, dict) else {}
                global_rule = channel_filters_cfg.get('global', {}) if isinstance(channel_filters_cfg, dict) else {}
                drama_rule = channel_filters_cfg.get('drama', {}) if isinstance(channel_filters_cfg, dict) else {}

                extra_blacklist = _normalize_keyword_list(global_rule.get('blacklist')) + _normalize_keyword_list(channel_rule.get('blacklist'))
                use_drama_library = restricted_entry.get('use_drama_library', True) is not False
                drama_terms = _drama_whitelist_terms(drama_rule) if use_drama_library else []
                # 大名单词条不再并入 extra_whitelist：它走标题域匹配（见
                # _evaluate_channel_whitelists），用户自定义关键词仍走全文匹配。
                extra_whitelist = (
                    _normalize_keyword_list(global_rule.get('whitelist'))
                    + _normalize_keyword_list(channel_rule.get('whitelist'))
                )
                tv_drama_whitelist = drama_terms

                # --- Blacklist Check ---
                blacklist = _normalize_keyword_list(restricted_entry.get('blacklist_keywords')) + extra_blacklist
                if blacklist and message_text_for_filter:
                    for keyword in blacklist:
                        if match_keyword(keyword, message_text_for_filter, message_text_lower):
                            if getattr(msg, 'media', None):
                                trace_log(
                                    f"[TRACE_SKIP] ch={restricted_channel_id} msg={msg.id} reason=blacklist keyword='{keyword}' | {media_trace}",
                                )
                            debug_log(f"在频道 {restricted_channel_id} 中检测到黑名单关键词或正则 '{keyword}'，跳过。")
                            return

                # --- Whitelist Check ---
                # The channel whitelist (configured in the monitor dialog) and the TV
                # whitelist are separate gates. When both exist, both must match.
                whitelist_allowed, tv_whitelist_hit, missed_whitelist = _evaluate_channel_whitelists(
                    message_text_for_filter,
                    restricted_entry.get('whitelist_keywords'),
                    extra_whitelist,
                    tv_drama_whitelist,
                )
                if not whitelist_allowed:
                    if getattr(msg, 'media', None):
                        trace_log(
                            f"[TRACE_SKIP] ch={restricted_channel_id} msg={msg.id} "
                            f"reason={missed_whitelist}_whitelist_miss | {media_trace}",
                        )
                    whitelist_label = "频道白名单" if missed_whitelist == "channel" else "TV 追剧白名单"
                    debug_log(
                        f"在频道 {restricted_channel_id} 中未命中{whitelist_label}关键词或正则，"
                        f"跳过消息 {msg.id}。"
                    )
                    return
            else:
                debug_log("已开启强制转发，跳过黑白名单过滤。")

            # --- Detect Message Type ---
            media_type_detected = 'text'
            debug_log(f" 原始媒体: {media_trace}")

            if _is_video_like_message(msg):
                media_type_detected = 'video'
            elif msg.photo:
                media_type_detected = 'photo'
            elif msg.audio or msg.voice:
                media_type_detected = 'audio'
            elif isinstance(msg.media, MessageMediaDocument):
                media_type_detected = 'document'
            
            debug_log(f" 消息类型: {media_type_detected}")

            # --- Pre-check HDHive hits (used to override monitor type mismatch) ---
            target_user_ids_for_hdhive = restricted_entry.get('target_user_ids', [])
            has_hdhive_hit = False
            try:
                if target_user_ids_for_hdhive:
                    has_hdhive_hit = bool(_extract_hdhive_hits_from_message(msg))
            except Exception:
                has_hdhive_hit = False


            # --- Check Monitor Type ---
            monitor_types = restricted_entry.get('monitor_types')
            if isinstance(monitor_types, list) and monitor_types:
                normalized_types = [str(t).strip().lower() for t in monitor_types if str(t).strip()]
            else:
                single_type = str(restricted_entry.get('monitor_type', 'all')).strip().lower()
                normalized_types = [single_type] if single_type else ['all']

            type_allowed = ('all' in normalized_types) or (media_type_detected in normalized_types)
            if not type_allowed:
                if has_hdhive_hit:
                    debug_log(
                        f" 频道监控类型为 '{','.join(normalized_types)}'，"
                        f"但检测到 HDHive 链接，继续处理。"
                    )
                elif tv_whitelist_hit:
                    debug_log(
                        f" 频道监控类型为 '{','.join(normalized_types)}'，"
                        f"但 TV 白名单已命中，继续处理。"
                    )
                elif force_forward_all:
                    debug_log(
                        f" 频道监控类型为 '{','.join(normalized_types)}'，"
                        f"但已开启强制转发，继续处理。"
                    )
                else:
                    if getattr(msg, 'media', None):
                        trace_log(
                            f"[TRACE_SKIP] ch={restricted_channel_id} msg={msg.id} reason=monitor_type_mismatch "
                            f"configured={normalized_types} detected={media_type_detected} | {media_trace}"
                        )
                    debug_log(
                        f" 频道监控类型为 '{','.join(normalized_types)}'，"
                        f"与消息类型 '{media_type_detected}' 不匹配，跳过。"
                    )
                    return

            # --- Enable Forward/Download Flags ---
            download_directory = restricted_entry.get('download_directory', '').strip()
            should_forward = restricted_entry.get('keep_video_message', False)
            # If download_directory is set, we consider download enabled for non-text media
            should_download = bool(download_directory) and media_type_detected != 'text'
            forward_only = bool(restricted_entry.get('forward_only', False))

            # Special case: if message contains HDHive 115 links (explicit/implicit/buttons),
            # always send the resolved real link(s) to configured target users.
            if has_hdhive_hit:
                should_forward = True
            if force_forward_all:
                should_forward = True

            if forward_only:
                should_forward = True
                should_download = False
            elif not type_allowed and not has_hdhive_hit:
                # Force-forwarded messages should not trigger downloads for mismatched types.
                should_download = False
            
            debug_log(f" 配置读取 - 转发开关(keep_video_message): {should_forward}, 下载目录: '{download_directory}'")
            debug_log(f" 最终判定 - 下载: {should_download}, 转发: {should_forward}")
            if getattr(msg, 'media', None):
                trace_log(
                    f"[TRACE_DETECT] ch={restricted_channel_id} msg={msg.id} detected={media_type_detected} "
                    f"download={should_download} forward={should_forward} | {media_trace}"
                )
            
            # --- Decision Logic ---
            # 按钮交互频道：命中过滤后自动点击「获取资源链接」类按钮，
            # 真正的资源链接由频道机器人私聊发回（见 _handle_auto_click_bot_reply），
            # 卡片本身不再下载/转发。
            auto_click_texts = [
                str(t).strip() for t in (restricted_entry.get('auto_click_button_texts') or [])
                if str(t).strip()
            ]
            if auto_click_texts and not backfill and getattr(msg, 'buttons', None):
                delay = _auto_click_pick_delay(restricted_entry)
                if delay > max(0.0, float(restricted_entry.get('auto_click_delay_max', AUTO_CLICK_DELAY_MAX_DEFAULT) or AUTO_CLICK_DELAY_MAX_DEFAULT)) + 60:
                    log_message(
                        f"夜间免打扰时段，按钮点击推迟 {delay/60:.0f} 分钟后执行 "
                        f"ch={restricted_channel_id} msg={msg.id}"
                    )
                # 后台随机延迟点击，不阻塞消息处理；卡片本身不再下载/转发
                asyncio.create_task(
                    _execute_delayed_auto_click(msg, auto_click_texts, restricted_channel_id, delay)
                )
                return
            # Use the flags we already determined based on monitor_type
            is_monitored = True # We already filtered by monitor_type above

            if not should_download and not should_forward:
                 if getattr(msg, 'media', None):
                     trace_log(
                         f"[TRACE_SKIP] ch={restricted_channel_id} msg={msg.id} reason=no_action "
                         f"detected={media_type_detected} | {media_trace}"
                     )
                 debug_log(f" 消息 {msg.id} 既不需要下载也不需要转发，跳过")
                 return

            log_message(f"在频道 {restricted_channel_id} 中检测到 {media_type_detected} 消息 (ID: {msg.id})。")

            # --- 1. Queue Download (non-blocking) ---
            if should_download:
                task = {
                    "msg": msg,
                    "chat_id": event.chat_id,
                    "restricted_channel_id": restricted_channel_id,
                    "restricted_entry": dict(restricted_entry or {}),
                    "media_type_detected": media_type_detected,
                    "download_directory": download_directory,
                }
                queued, reason = _enqueue_download_task(task)
                if queued:
                    log_message(
                        f"下载任务已入队 ch={restricted_channel_id} msg={msg.id} "
                        f"queue={download_queue.qsize()}/{DOWNLOAD_QUEUE_MAXSIZE}"
                    )
                else:
                    log_message(
                        f"下载队列已满，跳过下载 ch={restricted_channel_id} msg={msg.id} reason={reason}"
                    )

            # --- 2. Execute Forward ---
            if should_forward:
                target_user_ids = restricted_entry.get('target_user_ids', [])
                if not target_user_ids:
                    log_message(f"跳过转发，因为未配置目标用户。")
                else:
                    log_message(f"正在尝试将 {media_type_detected} 消息发送到 {len(target_user_ids)} 个目标。")
                    
                    final_msg_text = msg.message or ""
                    has_hdhive, converted_text = await convert_message_hdhive_links(
                        msg, retry_targets=target_user_ids,
                    )
                    if has_hdhive:
                        final_msg_text = converted_text
                    final_msg_text, has_button_links = _append_message_button_links(
                        msg, final_msg_text, resolved_hdhive=has_hdhive,
                    )
                    final_msg_text = _append_offline_cid_marker(final_msg_text, restricted_entry)
                    convert_hdhive_enabled = bool(restricted_entry.get('convert_hdhive', False))
                    should_send_copy = _should_send_copy_instead_of_forward(
                        media_type_detected,
                        convert_hdhive_enabled,
                        has_hdhive,
                        has_button_links=has_button_links,
                    )
                    # The Bot resolves the per-channel Guangya title switch
                    # from Telegram's forwarded source metadata. Preserve the
                    # original forward for channels that explicitly keep
                    # Guangya's directory names; copied text loses that ID.
                    if (
                        should_send_copy
                        and restricted_entry.get('guangya_use_message_title') is False
                        and _message_contains_guangya_link(msg, final_msg_text)
                    ):
                        should_send_copy = False
                    # 禁止转发（noforwards）的频道里 forward_messages 必抛
                    # "protected chat"，直接改走复制模式重发媒体/文本。
                    # 该判定放在 Guangya 保留转发逻辑之后，优先级最高。
                    if not should_send_copy and getattr(msg, 'noforwards', False):
                        should_send_copy = True
                        debug_log(f" 消息 {msg.id} 来自禁止转发频道，改用复制模式发送。")

                    for user_id in target_user_ids:
                        try:
                            target_entity = await client.get_entity(user_id)
                            
                            # Use send_message for text, forward or send_file for media
                            if should_send_copy:
                                if media_type_detected == 'text':
                                    if len(final_msg_text) <= TELEGRAM_TEXT_MESSAGE_MAX_LENGTH:
                                        text_chunks = [final_msg_text]
                                    else:
                                        text_chunks = _split_text_for_telegram_messages(
                                            final_msg_text,
                                            max_length=TELEGRAM_TEXT_MESSAGE_MAX_LENGTH,
                                        )
                                    if not text_chunks:
                                        text_chunks = [""]
                                    for idx, text_chunk in enumerate(text_chunks, start=1):
                                        action_name = f"发送文字消息到 {user_id}"
                                        if len(text_chunks) > 1:
                                            action_name = f"{action_name} ({idx}/{len(text_chunks)})"
                                        text_kwargs = {}
                                        formatting_entities = _formatting_entities_for_unchanged_text_copy(
                                            msg,
                                            text_chunk,
                                            len(text_chunks),
                                        )
                                        if formatting_entities:
                                            text_kwargs["formatting_entities"] = formatting_entities
                                        await reliable_action(
                                            action_name,
                                            client.send_message,
                                            target_entity,
                                            text_chunk,
                                            **text_kwargs,
                                        )
                                else:
                                    safe_caption, overflow_chunks = _split_media_caption_and_followups(
                                        final_msg_text,
                                        caption_limit=TELEGRAM_MEDIA_CAPTION_MAX_LENGTH,
                                        message_limit=TELEGRAM_TEXT_MESSAGE_MAX_LENGTH,
                                    )
                                    media_kwargs = {}
                                    if safe_caption:
                                        media_kwargs["caption"] = safe_caption
                                    formatting_entities = _formatting_entities_for_unchanged_text_copy(
                                        msg, safe_caption, 1 + len(overflow_chunks),
                                    )
                                    if formatting_entities:
                                        media_kwargs["formatting_entities"] = formatting_entities
                                    # Media message with potentially modified caption
                                    await reliable_action(
                                        f"发送媒体消息到 {user_id}",
                                        client.send_file,
                                        target_entity,
                                        msg.media,
                                        **media_kwargs
                                    )
                                    if overflow_chunks:
                                        log_message(
                                            f"媒体 caption 超长，已为 {user_id} 拆分补发 {len(overflow_chunks)} 条文本消息。"
                                        )
                                    for idx, overflow_text in enumerate(overflow_chunks, start=1):
                                        await reliable_action(
                                            f"发送媒体补充文本到 {user_id} ({idx}/{len(overflow_chunks)})",
                                            client.send_message,
                                            target_entity,
                                            overflow_text
                                        )
                            else:
                                # Normal forward preserves the original forward tag and non-HDHive links/buttons.
                                await reliable_action(
                                    f"转发消息到 {user_id}",
                                    client.forward_messages,
                                    target_entity,
                                    event.message
                                )
                            log_message(
                                f"成功发送/转发消息 ch={restricted_channel_id} "
                                f"msg={msg.id} target={user_id}。"
                            )
                        except Exception as e:
                            log_message(f"发送消息到 {user_id} 失败: {e}")
    
            return

async def monitor_config_changes():
    global current_config, DEBUG_MODE
    last_config_mtime = 0
    initialized = False  # 用于记录是否已显示初始化日志
    last_heartbeat_ts = 0.0
    
    while True:
        try:
            # Heartbeat log - DEBUG模式下每60秒显示一次，非DEBUG模式下只显示一次
            if DEBUG_MODE:
                now_ts = time.time()
                if now_ts - last_heartbeat_ts >= 60:
                    debug_log(f"监控运行中... 当前关注 {len(current_config.get('restricted_channels', []))} 个频道。")
                    last_heartbeat_ts = now_ts
            elif not initialized:
                log_message(f"监控运行中... 当前关注 {len(current_config.get('restricted_channels', []))} 个频道。")
                initialized = True
            
            # Check for config changes
            if os.path.exists(CONFIG_FILE):
                mtime = os.path.getmtime(CONFIG_FILE)
                if mtime > last_config_mtime:
                    try:
                        new_config = load_config()
                        # Only update if config has actually changed
                        if new_config != current_config:
                            current_config = new_config
                            # Update Debug Mode
                            DEBUG_MODE = current_config.get('debug_mode', False)
                            _apply_download_concurrency(current_config, announce=True)
                            _apply_download_queue_config(current_config, announce=True)
                            initialized = False  # 重置标志，便于在模式切换时重新显示初始化日志
                            
                            last_config_mtime = mtime
                            log_message("config.json 已更新，重新加载配置。" )
                            
                            # --- 自动补全缺失的频道名称 ---
                            updated_any_name = False
                            for i, entry in enumerate(current_config.get('restricted_channels', [])):
                                if not entry.get('channel_name'):
                                    try:
                                        cid = int(entry.get('channel_id'))
                                        entity = await client.get_entity(cid)
                                        title = getattr(entity, 'title', str(cid))
                                        current_config['restricted_channels'][i]['channel_name'] = title
                                        log_message(f"检测到新频道 {cid}，自动补全名称: {title}")
                                        updated_any_name = True
                                    except Exception as e:
                                        debug_log(f"后台自动获取名称失败 ({entry.get('channel_id')}): {e}")
                            
                            if updated_any_name:
                                save_config(current_config)
                                last_config_mtime = os.path.getmtime(CONFIG_FILE) # 更新 mtime 避免重复加载
                            
                            log_message(f"当前监控 {len(current_config.get('restricted_channels', []))} 个频道。" )
                            debug_log(f"Debug 模式: {'开启' if DEBUG_MODE else '关闭'}")
                    except Exception as e:
                        log_message(f"虽然检测到配置变更，但重新加载失败: {e}")
        except Exception as e:
            log_message(f"监控配置文件变更时发生错误: {e}")
                 
        await asyncio.sleep(5) # Check for config changes every 5 seconds

async def main():
    global client
    
    # 1. First, ensure the client is connected and authorized
    # This also sets the global 'client' variable
    if not await ensure_client_connected():
        log_message("Telegram 客户端未连接或未授权，无法启动监控。" )
        return

    # 2. Add event handler after client is connected
    _register_event_handlers()
    log_message(f"已成功连接并授权 Telegram 客户端。")
    _ensure_download_workers(DOWNLOAD_CONCURRENCY)
    
    # --- DIAGNOSIS: List all available dialogs ---
    try:
        debug_log("[DIAG] 正在获取账号可见的频道列表...")
        async for dialog in client.iter_dialogs(limit=50):
            if dialog.is_channel or dialog.is_group:
                debug_log(f"[DIAG] 发现频道/群组: {dialog.name} | ID: {dialog.id}")
    except Exception as e:
        debug_log(f"[DIAG] 获取频道列表失败: {e}")
    
    # --- Proactive Channel Name Update on Startup ---
    log_message("正在主动更新频道名称信息...")
    config_updated = False
    import json # Ensure json is imported
    
    # Create a unified list of channels to check (both forward and restricted)
    # But usually we only care about restricted ones for names in config
    channels_to_check = current_config.get('restricted_channels', [])
    
    for i, entry in enumerate(channels_to_check):
        channel_id = entry.get('channel_id')
        # Check if we should update (missing name or force check on startup)
        # Let's check even if name exists, to keep it fresh
        try:
            # We need to ensure channel_id is int
            cid = int(channel_id)
            entity = await client.get_entity(cid)
            title = getattr(entity, 'title', str(cid))
            
            if entry.get('channel_name') != title:
                 current_config['restricted_channels'][i]['channel_name'] = title
                 log_message(f"已更新频道 {cid} 名称: {title}")
                 config_updated = True
        except Exception as e:
            log_message(f"无法获取频道 {channel_id} 的名称: {e}")
            
    if config_updated:
        try:
            save_config(current_config)
            log_message("频道名称已更新并保存到配置。")
        except Exception as e:
            log_message(f"保存更新后的配置失败: {e}")

    log_message(f"开始监控 {len(current_config.get('restricted_channels', []))} 个频道。")
    try:
        await _resume_pending_auto_clicks()
    except Exception as e:
        log_message(f"恢复待执行自动点击任务失败: {e}")
    startup_scan_limit = _resolve_startup_tv_whitelist_scan_limit(current_config)
    if startup_scan_limit > 0:
        log_message(f"启动回溯检测：最近 {startup_scan_limit} 条 TV 白名单消息（仅限启用 TV 过滤的频道）")
        try:
            await _startup_scan_tv_whitelist(limit=startup_scan_limit)
        except Exception as e:
            log_message(f"启动回溯检测失败: {e}")
    else:
        log_message("启动回溯检测已关闭。")

    try:
        # 3. Run loops
        await asyncio.gather(
            monitor_config_changes(), # Monitors config file for changes
            # periodic_checkin_loop(),   # HDHive 签到功能已移除
            message_queue_loop(),      # Sends messages requested by app.py
            keep_client_connected(),   # Keeps the Telegram long connection alive and reconnects on disconnect
            # resource_request_loop(),   # HDHive 功能已移除
        )
    except Exception as e:
        log_message(f"监控主循环发生错误: {e}")
        traceback.print_exc()
    finally:
        # Ensure client disconnects cleanly if main loop exits
        if client and client.is_connected():
            await client.disconnect()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log_message("用户中断，程序退出。" )
    except Exception as e:
        log_message(f"发生未预期错误: {e}")
        traceback.print_exc() # Add this line
    finally:
        # Client disconnection is now handled within main() function's finally block
        # Only print status here
        if client and client.is_connected():
            log_message("Telethon 客户端已断开连接。" )
        elif client:
            log_message("Telethon 客户端未连接。" )
