# app/app.py
import os
import json
import hashlib
import asyncio
import subprocess
import threading
import html # Import for escaping HTML
import inspect # Import for iscoroutinefunction
import sys
import logging
import uuid
import time
import re
import datetime
import shutil
import requests
import copy
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FuturesTimeoutError
from http.cookies import SimpleCookie
from urllib.parse import quote_plus, quote, urlencode, unquote, urljoin
from typing import Tuple, Optional, List
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session, send_file
from telethon.sync import TelegramClient # Using sync version for simpler Flask integration
from telethon.errors import SessionPasswordNeededError, PhoneCodeExpiredError, PhoneCodeInvalidError
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from dotenv import load_dotenv
from croniter import croniter

# Add current directory to path so we can import modules from app/
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
try:
    from .proxy_helpers import (
        build_proxy_url_from_scope_config as _build_proxy_url_from_scope_cfg,
        build_requests_proxies_from_scope_config as _build_requests_proxies_from_scope_cfg,
        build_telethon_proxy_from_scope_config as _build_telethon_proxy_from_scope_cfg,
        normalize_proxy_scope as _shared_normalize_proxy_scope,
        sanitize_proxy_scope_config as _sanitize_proxy_scope_config,
    )
except ImportError:
    from proxy_helpers import (
        build_proxy_url_from_scope_config as _build_proxy_url_from_scope_cfg,
        build_requests_proxies_from_scope_config as _build_requests_proxies_from_scope_cfg,
        build_telethon_proxy_from_scope_config as _build_telethon_proxy_from_scope_cfg,
        normalize_proxy_scope as _shared_normalize_proxy_scope,
        sanitize_proxy_scope_config as _sanitize_proxy_scope_config,
    )

from downloader_module import downloader
try:
    from api_115 import Client115
except Exception:
    Client115 = None

app = Flask(__name__)
# Stable secret key for v0.4.6
app.secret_key = "tg-file-monitor-v0.4.6-rapid-upload-key"
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True

VERSION = "0.6.48"
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.append(ROOT_DIR)
DRAMA_CALENDAR_SCRIPT = os.path.join(ROOT_DIR, 'scripts', 'update_drama_calendar_env.py')

# --- Configuration Management ---
CONFIG_DIR = 'config' # Define the config directory
CONFIG_FILE = os.path.join(CONFIG_DIR, 'config.json')
LOG_DIR = os.path.join(CONFIG_DIR, 'logs')
DOWNLOAD_RISK_STATS_FILE = os.path.join(CONFIG_DIR, 'download_risk_stats.json')
DOWNLOAD_QUEUE_STATS_FILE = os.path.join(CONFIG_DIR, 'download_queue_stats.json')
DRAMA_CALENDAR_LOG_FILE = os.path.join(LOG_DIR, 'drama_calendar.log')
DRAMA_CALENDAR_STATE_FILE = os.path.join(CONFIG_DIR, 'drama_calendar_state.json')
EMBY_GAP_FILL_LOG_FILE = os.path.join(LOG_DIR, 'emby_gap_fill.log')
EMBY_GAP_FILL_STATE_FILE = os.path.join(CONFIG_DIR, 'emby_gap_fill_state.json')
EMBY_DUPLICATE_SCAN_STATE_FILE = os.path.join(CONFIG_DIR, 'emby_duplicate_scan_state.json')
TV_CHANNEL_FILTERS_FILE = os.path.join(CONFIG_DIR, 'tvchannel_filters.json')
TV_FILTERS_STATE_KEY = 'tvchannel_filters.json'
DRAMA_RUN_BUSY_MESSAGE = '当前已有追剧任务在运行（可能是自动调度），请稍后重试。'
MESSAGE_QUEUE_FILE = os.path.join(CONFIG_DIR, 'message_queue.json')
SELF_SERVICE_LOG_FILE = os.path.join(LOG_DIR, 'self_service.log')
SELF_SERVICE_RESULT_FILE = os.path.join(CONFIG_DIR, 'self_service_results.json')
HDHIVE_CHECKIN_LOG_FILE = os.path.join(LOG_DIR, 'hdhive_checkin.log')

# Log performance safeguards
LOG_TAIL_LINES = 200
LOG_TAIL_MAX_BYTES = 2 * 1024 * 1024
LOG_FILE_MAX_BYTES = 50 * 1024 * 1024
LOG_FILE_TRIM_BYTES = 5 * 1024 * 1024
LOG_FILE_SIZE_CHECK_INTERVAL = 15
LOG_REFRESH_INTERVAL_DEFAULT = 10
SELF_SERVICE_RESULT_TTL_SECONDS = None
SELF_SERVICE_RESULT_MAX_ITEMS = 200
SELF_SERVICE_RECENT_DISPLAY_LIMIT = 8
SELF_SERVICE_PUBLIC_EMBY_AUTH_TTL_SECONDS = 24 * 60 * 60
TMDB_SEARCH_CACHE_TTL_SECONDS = 1800
TMDB_TV_DETAIL_CACHE_TTL_SECONDS = 6 * 60 * 60
OPEN_API_RESOURCES_CACHE_TTL_SECONDS = 24 * 60 * 60
OPEN_API_RESOURCES_NEGATIVE_CACHE_TTL_SECONDS = 2 * 60 * 60
SELF_SERVICE_OPEN_API_SEARCH_CACHE_TTL_SECONDS = 6 * 60 * 60
SELF_SERVICE_OPEN_API_SEARCH_MISS_CACHE_TTL_SECONDS = 5 * 60
_TMDB_SEARCH_CACHE_MAX_ITEMS = 1024
_TMDB_TV_DETAIL_CACHE_MAX_ITEMS = 2048
_OPEN_API_RESOURCES_CACHE_MAX_ITEMS = 2048
_OPEN_API_RESOURCES_NEGATIVE_CACHE_MAX_ITEMS = 2048
_SELF_SERVICE_OPEN_API_SEARCH_CACHE_MAX_ITEMS = 1024

_MESSAGE_QUEUE_LOCK = threading.Lock()
_SELF_SERVICE_RESULT_LOCK = threading.Lock()
_TMDB_SEARCH_CACHE_LOCK = threading.Lock()
_TMDB_TV_DETAIL_CACHE_LOCK = threading.Lock()
_OPEN_API_RESOURCES_CACHE_LOCK = threading.Lock()
_OPEN_API_RESOURCES_NEGATIVE_CACHE_LOCK = threading.Lock()
_SELF_SERVICE_OPEN_API_SEARCH_CACHE_LOCK = threading.Lock()
_PUBLIC_RATE_LIMIT_LOCK = threading.Lock()
_EMBY_DUPLICATE_SCAN_LOCK = threading.Lock()
_EMBY_DUPLICATE_SCAN_THREAD = None
_PUBLIC_RATE_LIMIT_CACHE = {}
_TMDB_SEARCH_CACHE = {}
_TMDB_TV_DETAIL_CACHE = {}
_OPEN_API_RESOURCES_CACHE = {}
_OPEN_API_RESOURCES_NEGATIVE_CACHE = {}
_SELF_SERVICE_OPEN_API_SEARCH_CACHE = {}
_HDHIVE_OPEN_API_RATE_LIMIT_LOCK = threading.Lock()
_HDHIVE_OPEN_API_RATE_LIMIT_CACHE = {}
_HDHIVE_OPEN_API_RATE_LIMIT_WINDOW_SECONDS = 60
_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS = 3
_HDHIVE_OPEN_API_BACKOFF_LOCK = threading.Lock()
_HDHIVE_OPEN_API_BACKOFF_CACHE = {}
_HDHIVE_OPEN_API_BACKOFF_MAX_SECONDS = 10 * 60
_HDHIVE_UNLOCK_SHARED_CACHE_RECENT_REUSE_SECONDS = 7 * 24 * 60 * 60

# Load environment variables from config/.env
try:
    load_dotenv(os.path.join(CONFIG_DIR, '.env'))
except Exception:
    pass

TELEGRAM_SESSION_NAME = "telegram_monitor" # This must match what telegram_monitor.py uses

@app.context_processor
def inject_version():
    return dict(version=VERSION)


def _normalize_self_service_storage_mode(mode) -> str:
    normalized = str(mode or "any").strip().lower()
    if normalized not in ("any", "115", "123", "115_123"):
        return "any"
    return normalized


def _normalize_self_service_open_api_rate_limit_per_minute(raw, default: int = _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS) -> int:
    try:
        value = int(raw if raw not in (None, "") else default)
    except Exception:
        value = int(default)
    return max(1, min(value, _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS))


def _normalize_self_service_resource_provider(raw) -> str:
    value = str(raw or "hdhive").strip().lower()
    aliases = {
        "影巢": "hdhive",
        "hdhive": "hdhive",
        "hive": "hdhive",
        "pansou": "pansou",
        "pan_sou": "pansou",
        "盘搜": "pansou",
        "all": "all",
        "both": "all",
        "全部": "all",
        "所有": "all",
    }
    return aliases.get(value, "hdhive")


def _parse_csv_tokens(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        candidates = raw
    else:
        candidates = re.split(r"[\n,;，；]+", str(raw))
    result = []
    seen = set()
    for item in candidates:
        token = str(item or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        result.append(token)
    return result


def _self_service_request_type_to_media_type(request_type: str) -> str:
    normalized = str(request_type or "").strip().lower()
    if normalized in ("电影", "movie"):
        return "movie"
    if normalized in ("电视剧", "tv"):
        return "tv"
    return ""


_DRAMA_SHORT_DRAMA_KEYWORDS = (
    "短剧",
    "微短剧",
    "短剧场",
    "小程序剧",
    "竖屏剧",
    "微剧",
)

DEFAULT_PANSOU_CHANNELS = (
    "Lsp115,oneonefivewpfx,Channel_Shares_115,vip115hot,taoxgzy,"
    "yunpanx,bsbdbfjfjff,yp123pan,zyfb123,wp123zy,gimy115,QukanMovie"
)


def _compose_calendar_blacklist_keywords(raw_keywords, *, exclude_short_drama: bool = True) -> str:
    merged: List[str] = []
    seen = set()
    for part in re.split(r"[\n,]+", str(raw_keywords or "")):
        keyword = str(part or "").strip()
        if not keyword or keyword in seen:
            continue
        merged.append(keyword)
        seen.add(keyword)

    if exclude_short_drama:
        for keyword in _DRAMA_SHORT_DRAMA_KEYWORDS:
            if keyword in seen:
                continue
            merged.append(keyword)
            seen.add(keyword)
    return ",".join(merged)


def _default_emby_gap_fill_config() -> dict:
    return {
        "enabled": False,
        "resource_provider": "self_service",
        "base_url": "",
        "api_key": "",
        "user_id": "",
        "library_ids": "",
        "only_aired": True,
        "max_series": 0,
        "max_missing_requests": 3,
        "request_cooldown_hours": 24,
        "series_workers": 6,
        "auto_sync_interval_minutes": 360,
        "auto_sync_cron_expr": "",
        "notify_user_ids": "",
        "ignore_list": "",
        "tmdb_validate": True,
        "strict_missing_markers_only": False,
        "delete_access_token": "",
        "delete_user_id": "",
        "delete_user_name": "",
        # Duplicate/media-version scan controls (0 = unlimited, use built-in protection cap).
        "duplicate_scan_max_items": 0,
        "duplicate_scan_max_scan_seconds": 0,
        "duplicate_scan_max_enrich_items": 0,
        "duplicate_scan_enrich_timeout_seconds": 0,
        "duplicate_source_rules": [
            {"label": "115", "path": "/CloudNAS/115open/"},
            {"label": "123", "path": "/CloudNAS/123云盘/"},
            {"label": "光鸭", "path": "/CloudNAS/guangya/"},
        ],
    }


def _default_moviepilot_sync_config() -> dict:
    return {
        "enabled": False,
        "base_url": "",
        "api_token": "",
        "timeout_seconds": 15,
    }


def load_config():
    """Loads configuration from config.json with environment variable overrides."""
    default_config = {
        "telegram": {
            "api_id": None,
            "api_hash": None,
            "session_name": TELEGRAM_SESSION_NAME
        },
        "web_auth": {
            "username": "admin",
            "password_hash": None
        },
        "channels_to_forward": [],
        "file_monitoring_tasks": [],
        "file_monitor_scan_interval": 5,
        "file_monitor_dir_state_check_interval": 0,
        "download_concurrency": 2,
        "download_queue_maxsize": 200,
        "startup_tv_whitelist_scan_limit": 20,
        "log_refresh_interval_seconds": LOG_REFRESH_INTERVAL_DEFAULT,
        "log_auto_refresh_enabled": False,
        "log_tail_lines": LOG_TAIL_LINES,
        "log_tail_max_bytes": LOG_TAIL_MAX_BYTES,
        "log_insights_window_minutes": 5,
        "self_service_enabled": False,
        "self_service_target_user_ids": "",
        "self_service_notify_user_ids": "",
        "self_service_notify_sender": "telegram_monitor",
        "self_service_search_max_results": 5,
        "self_service_cookie_check_mode": "warn",
        "self_service_use_open_api": False,
        "self_service_resource_provider": "hdhive",
        "self_service_open_api_rate_limit_per_minute": 3,
        "self_service_open_api_no_site_fallback": True,
        "self_service_storage_mode": "any",
        "pansou_enabled": False,
        "pansou_base_url": "http://127.0.0.1:8888",
        "pansou_auth_token": "",
        "pansou_cloud_types": "115",
        "pansou_source_type": "all",
        "pansou_plugins": "",
        "pansou_channels": DEFAULT_PANSOU_CHANNELS,
        "self_service_public_enabled": False,
        "self_service_public_access_key": "",
        "self_service_public_rate_limit": {
            "enabled": True,
            "window_seconds": 300,
            "max_requests": 3
        },
        "hdhive_base_url": "https://hdhive.com",
        "hdhive_open_api_key": "",
        "hdhive_open_api_direct_unlock": False,
        "hdhive_cookie_monitor": {
            "enabled": False,
            "interval_minutes": 60,
            "notify_user_ids": "",
            "on_invalid": "notify",
            "force_cookie_test": True,
            "auto_refresh": True,
        },
        "hdhive_auth": {
            "auto_login": False,
            "username": "",
            "password": "",
        },
        "hdhive_checkin": {
            "enabled": False,
            "mode": "normal",
            "schedule_time": "09:00",
            "run_on_start": True,
            "notify_user_ids": "",
            "normal_path": "",
            "gamble_path": "",
        },
        "allowed_browse_path": os.getcwd(),
        "restricted_channels": [],
        "proxy": {
            "telegram": {},
            "service": {},
            "downloader": {},
        },
        "115_cookie": "",
        "115_target_cid": "",
        "guangya_access_token": "",
        "guangya_refresh_token": "",
        "guangya_target_cid": "",
        "guangya_target_path": "",
        "bot": {"token": ""},
        "debug_mode": False,
        "trace_media_detection": False,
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
            "download_timeout_min_speed_mb_s": 1.0
        },
        "download_queue_alert": {
            "enabled": False,
            "threshold": 100,
            "cooldown_seconds": 600,
            "notify_user_ids": ""
        },
        "download_queue_throttle": {
            "enabled": True,
            "threshold": 100,
            "recover_threshold": 0,
            "min_concurrency": 1
        },
        "drama_calendar": {
            "source": "calendar",
            "home_url": "https://blog.922928.de/",
            "post_url": "",
            "calendar_whitelist_keywords": "",
            "calendar_blacklist_keywords": "",
            "exclude_short_drama": True,
            "maoyan_url": "https://piaofang.maoyan.com/box-office?ver=normal",
            "maoyan_top_n": 0,
            "include_maoyan_web_heat": True,
            "maoyan_web_heat_url": "https://piaofang.maoyan.com/web-heat",
            "maoyan_web_heat_top_n": 0,
            "maoyan_web_movie_url": "https://piaofang.maoyan.com/web-heat#4",
            "maoyan_web_movie_top_n": 0,
            "maoyan_whitelist_keywords": "",
            "maoyan_blacklist_keywords": "",
            "maoyan_web_movie_whitelist_keywords": "",
            "maoyan_web_movie_blacklist_keywords": "",
            "remove_web_movie_after_days": -1,
            "douban_url": "https://m.douban.com/subject_collection/tv_american",
            "douban_top_n": 0,
            "douban_asia_top_n": 0,
            "douban_domestic_top_n": 0,
            "douban_variety_top_n": 0,
            "douban_animation_top_n": 0,
            "douban_whitelist_keywords": "",
            "douban_blacklist_keywords": "",
            "douban_asia_whitelist_keywords": "",
            "douban_asia_blacklist_keywords": "",
            "douban_domestic_whitelist_keywords": "",
            "douban_domestic_blacklist_keywords": "",
            "douban_variety_whitelist_keywords": "",
            "douban_variety_blacklist_keywords": "",
            "douban_animation_whitelist_keywords": "",
            "douban_animation_blacklist_keywords": "",
            "remove_movie_premiere_after_days": 365,
            "remove_finished_after_days": -1,
            "line_keywords": "上线,开播",
            "title_alias_map": "",
            "env_files": "",
            "env_key": "DRAMA_CALENDAR_REGEX",
            "backup_before_write": True,
            "append_to_whitelist": True,
            "managed_scope_source_only": True,
            "auto_sync_enabled": False,
            "auto_sync_interval_minutes": 60,
            "auto_sync_cron_expr": "",
            "finish_detect_mode": "hybrid",
            "tmdb_api_key": "",
            "tmdb_language": "zh-CN",
            "tmdb_region": "CN",
            "moviepilot_sync": _default_moviepilot_sync_config(),
            "emby_gap_fill": _default_emby_gap_fill_config(),
        }
    }
    if not os.path.exists(CONFIG_FILE):
        config = default_config
    else:
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                config = json.load(f)
                if "allowed_browse_path" not in config:
                    config["allowed_browse_path"] = os.getcwd()
                if "restricted_channels" not in config:
                    config["restricted_channels"] = []
                if not isinstance(config.get("restricted_channels"), list):
                    config["restricted_channels"] = []
                if "group_order" not in config or not isinstance(config.get("group_order"), list):
                    config["group_order"] = []
                normalized_group_order = []
                seen_group_names = set()
                for raw_group_name in config.get("group_order", []):
                    group_name = str(raw_group_name or "").strip()
                    if not group_name or group_name in seen_group_names:
                        continue
                    seen_group_names.add(group_name)
                    normalized_group_order.append(group_name)
                for entry in config.get("restricted_channels", []):
                    if not isinstance(entry, dict):
                        continue
                    group_name = str(entry.get("group_name") or "").strip() or "默认分组"
                    entry["group_name"] = group_name
                    if group_name in seen_group_names:
                        continue
                    seen_group_names.add(group_name)
                    normalized_group_order.append(group_name)
                config["group_order"] = normalized_group_order
                if "file_monitor_scan_interval" not in config:
                    config["file_monitor_scan_interval"] = default_config["file_monitor_scan_interval"]
                if "file_monitor_dir_state_check_interval" not in config:
                    config["file_monitor_dir_state_check_interval"] = default_config["file_monitor_dir_state_check_interval"]
                if "download_concurrency" not in config:
                    config["download_concurrency"] = default_config["download_concurrency"]
                if "startup_tv_whitelist_scan_limit" not in config:
                    config["startup_tv_whitelist_scan_limit"] = default_config["startup_tv_whitelist_scan_limit"]
                if "log_refresh_interval_seconds" not in config:
                    config["log_refresh_interval_seconds"] = default_config["log_refresh_interval_seconds"]
                if "log_auto_refresh_enabled" not in config:
                    config["log_auto_refresh_enabled"] = default_config["log_auto_refresh_enabled"]
                if "log_tail_lines" not in config:
                    config["log_tail_lines"] = default_config["log_tail_lines"]
                if "log_tail_max_bytes" not in config:
                    config["log_tail_max_bytes"] = default_config["log_tail_max_bytes"]
                if "log_insights_window_minutes" not in config:
                    config["log_insights_window_minutes"] = default_config["log_insights_window_minutes"]
                if "self_service_enabled" not in config:
                    config["self_service_enabled"] = default_config["self_service_enabled"]
                if "self_service_target_user_ids" not in config:
                    config["self_service_target_user_ids"] = default_config["self_service_target_user_ids"]
                if "self_service_notify_user_ids" not in config:
                    config["self_service_notify_user_ids"] = default_config["self_service_notify_user_ids"]
                if "self_service_notify_sender" not in config:
                    config["self_service_notify_sender"] = default_config["self_service_notify_sender"]
                if "self_service_search_max_results" not in config:
                    config["self_service_search_max_results"] = default_config["self_service_search_max_results"]
                if "self_service_cookie_check_mode" not in config:
                    config["self_service_cookie_check_mode"] = default_config["self_service_cookie_check_mode"]
                if "self_service_use_open_api" not in config:
                    config["self_service_use_open_api"] = default_config["self_service_use_open_api"]
                if "self_service_resource_provider" not in config:
                    config["self_service_resource_provider"] = default_config["self_service_resource_provider"]
                else:
                    config["self_service_resource_provider"] = _normalize_self_service_resource_provider(config.get("self_service_resource_provider"))
                if "self_service_open_api_rate_limit_per_minute" not in config:
                    config["self_service_open_api_rate_limit_per_minute"] = default_config["self_service_open_api_rate_limit_per_minute"]
                else:
                    config["self_service_open_api_rate_limit_per_minute"] = _normalize_self_service_open_api_rate_limit_per_minute(
                        config.get("self_service_open_api_rate_limit_per_minute"),
                        default=default_config["self_service_open_api_rate_limit_per_minute"],
                    )
                    if str(config.get("self_service_open_api_rate_limit_per_minute") or "").strip() == "2":
                        config["self_service_open_api_rate_limit_per_minute"] = default_config["self_service_open_api_rate_limit_per_minute"]
                if "self_service_open_api_no_site_fallback" not in config:
                    config["self_service_open_api_no_site_fallback"] = default_config["self_service_open_api_no_site_fallback"]
                if "self_service_storage_mode" not in config:
                    legacy_only_115 = bool(config.get("self_service_only_115", False))
                    config["self_service_storage_mode"] = "115" if legacy_only_115 else default_config["self_service_storage_mode"]
                else:
                    mode = _normalize_self_service_storage_mode(config.get("self_service_storage_mode"))
                    if mode != str(config.get("self_service_storage_mode") or "").strip().lower():
                        config["self_service_storage_mode"] = default_config["self_service_storage_mode"]
                for key in (
                    "pansou_enabled",
                    "pansou_base_url",
                    "pansou_auth_token",
                    "pansou_cloud_types",
                    "pansou_source_type",
                    "pansou_plugins",
                    "pansou_channels",
                ):
                    if key not in config:
                        config[key] = default_config[key]
                config["pansou_enabled"] = bool(config.get("pansou_enabled", False))
                config["pansou_base_url"] = str(config.get("pansou_base_url") or default_config["pansou_base_url"]).strip().rstrip("/")
                config["pansou_source_type"] = str(config.get("pansou_source_type") or "all").strip().lower()
                if config["pansou_source_type"] not in ("all", "tg", "plugin"):
                    config["pansou_source_type"] = "all"
                if "self_service_public_enabled" not in config:
                    config["self_service_public_enabled"] = default_config["self_service_public_enabled"]
                if "self_service_public_access_key" not in config:
                    config["self_service_public_access_key"] = default_config["self_service_public_access_key"]
                if "self_service_public_rate_limit" not in config or not isinstance(config.get("self_service_public_rate_limit"), dict):
                    config["self_service_public_rate_limit"] = default_config["self_service_public_rate_limit"].copy()
                else:
                    merged_public_rate = default_config["self_service_public_rate_limit"].copy()
                    merged_public_rate.update(config.get("self_service_public_rate_limit") or {})
                    config["self_service_public_rate_limit"] = merged_public_rate
                if "hdhive_base_url" not in config:
                    config["hdhive_base_url"] = default_config["hdhive_base_url"]
                if "hdhive_open_api_key" not in config:
                    config["hdhive_open_api_key"] = default_config["hdhive_open_api_key"]
                if "hdhive_open_api_direct_unlock" not in config:
                    config["hdhive_open_api_direct_unlock"] = default_config["hdhive_open_api_direct_unlock"]
                if "hdhive_cookie_monitor" not in config or not isinstance(config.get("hdhive_cookie_monitor"), dict):
                    config["hdhive_cookie_monitor"] = default_config["hdhive_cookie_monitor"].copy()
                else:
                    merged_monitor = default_config["hdhive_cookie_monitor"].copy()
                    merged_monitor.update(config.get("hdhive_cookie_monitor") or {})
                    config["hdhive_cookie_monitor"] = merged_monitor
                if "hdhive_auth" not in config or not isinstance(config.get("hdhive_auth"), dict):
                    config["hdhive_auth"] = default_config["hdhive_auth"].copy()
                else:
                    merged_auth = default_config["hdhive_auth"].copy()
                    merged_auth.update(config.get("hdhive_auth") or {})
                    config["hdhive_auth"] = merged_auth
                if "hdhive_checkin" not in config or not isinstance(config.get("hdhive_checkin"), dict):
                    config["hdhive_checkin"] = default_config["hdhive_checkin"].copy()
                else:
                    merged_checkin = default_config["hdhive_checkin"].copy()
                    merged_checkin.update(config.get("hdhive_checkin") or {})
                    config["hdhive_checkin"] = merged_checkin
                if "proxy" not in config:
                    config["proxy"] = json.loads(json.dumps(default_config["proxy"]))
                else:
                    raw_proxy = config.get("proxy")
                    if not isinstance(raw_proxy, dict):
                        config["proxy"] = json.loads(json.dumps(default_config["proxy"]))
                    else:
                        legacy_keys = {"addr", "port", "username", "password"}
                        if legacy_keys & set(raw_proxy.keys()):
                            legacy_proxy = {
                                "addr": str(raw_proxy.get("addr") or "").strip(),
                                "port": str(raw_proxy.get("port") or "").strip(),
                                "username": str(raw_proxy.get("username") or "").strip(),
                                "password": str(raw_proxy.get("password") or "").strip(),
                            }
                            config["proxy"] = {
                                "telegram": dict(legacy_proxy),
                                "service": dict(legacy_proxy),
                                "downloader": {},
                            }
                        else:
                            normalized_proxy = json.loads(json.dumps(default_config["proxy"]))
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
                            config["proxy"] = normalized_proxy
                if "trace_media_detection" not in config:
                    config["trace_media_detection"] = False
                if "download_risk_control" not in config or not isinstance(config.get("download_risk_control"), dict):
                    config["download_risk_control"] = default_config["download_risk_control"]
                else:
                    merged_risk = default_config["download_risk_control"].copy()
                    merged_risk.update(config.get("download_risk_control") or {})
                    config["download_risk_control"] = merged_risk
                if "download_queue_maxsize" not in config:
                    config["download_queue_maxsize"] = default_config["download_queue_maxsize"]
                if "download_queue_alert" not in config or not isinstance(config.get("download_queue_alert"), dict):
                    config["download_queue_alert"] = default_config["download_queue_alert"].copy()
                else:
                    merged_queue_alert = default_config["download_queue_alert"].copy()
                    merged_queue_alert.update(config.get("download_queue_alert") or {})
                    config["download_queue_alert"] = merged_queue_alert
                if "download_queue_throttle" not in config or not isinstance(config.get("download_queue_throttle"), dict):
                    config["download_queue_throttle"] = default_config["download_queue_throttle"].copy()
                else:
                    merged_queue_throttle = default_config["download_queue_throttle"].copy()
                    merged_queue_throttle.update(config.get("download_queue_throttle") or {})
                    config["download_queue_throttle"] = merged_queue_throttle
                if "drama_calendar" not in config or not isinstance(config.get("drama_calendar"), dict):
                    config["drama_calendar"] = default_config["drama_calendar"].copy()
                else:
                    merged_drama = default_config["drama_calendar"].copy()
                    raw_drama = config.get("drama_calendar") or {}
                    merged_drama.update(raw_drama)
                    default_emby_gap_cfg = _default_emby_gap_fill_config()
                    raw_emby_gap_cfg = raw_drama.get("emby_gap_fill")
                    if isinstance(raw_emby_gap_cfg, dict):
                        merged_emby_gap_cfg = default_emby_gap_cfg.copy()
                        merged_emby_gap_cfg.update(raw_emby_gap_cfg)
                        merged_drama["emby_gap_fill"] = merged_emby_gap_cfg
                    else:
                        merged_drama["emby_gap_fill"] = default_emby_gap_cfg
                    default_moviepilot_sync_cfg = _default_moviepilot_sync_config()
                    raw_moviepilot_sync_cfg = raw_drama.get("moviepilot_sync")
                    if isinstance(raw_moviepilot_sync_cfg, dict):
                        merged_moviepilot_sync_cfg = default_moviepilot_sync_cfg.copy()
                        merged_moviepilot_sync_cfg.update(raw_moviepilot_sync_cfg)
                        merged_drama["moviepilot_sync"] = merged_moviepilot_sync_cfg
                    else:
                        merged_drama["moviepilot_sync"] = default_moviepilot_sync_cfg
                    for key in (
                        "douban_asia_top_n",
                        "douban_domestic_top_n",
                        "douban_variety_top_n",
                        "douban_animation_top_n",
                    ):
                        if key not in raw_drama:
                            merged_drama[key] = int(merged_drama.get("douban_top_n", 0) or 0)
                    merged_drama["douban_url"] = _normalize_douban_collection_url(
                        str(merged_drama.get("douban_url") or ""),
                        fallback_url=default_config["drama_calendar"]["douban_url"],
                    )
                    config["drama_calendar"] = merged_drama
        except json.JSONDecodeError:
            flash(f"错误: 无法解析 {CONFIG_FILE}。请检查文件格式。", "error")
            config = default_config
    
    # ==================== 环境变量覆盖（敏感信息） ====================
    # Telegram API 凭证
    if os.environ.get('TELEGRAM_API_ID'):
        try:
            config['telegram']['api_id'] = int(os.environ.get('TELEGRAM_API_ID'))
        except ValueError:
            pass
    
    if os.environ.get('TELEGRAM_API_HASH'):
        config['telegram']['api_hash'] = os.environ.get('TELEGRAM_API_HASH')
    
    # Telegram Bot Token: prefer config value so Web updates can take effect directly.
    # Env var remains a fallback when config token is missing.
    env_bot_token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if env_bot_token:
        if 'bot' not in config:
            config['bot'] = {}
        current_bot_token = (config.get('bot', {}).get('token') or '').strip()
        if not current_bot_token:
            config['bot']['token'] = env_bot_token
    
    # 115 Cookie
    if os.environ.get('COOKIE_115'):
        _set_115_cookie(config, os.environ.get('COOKIE_115'))
    elif os.environ.get('WEB_115_COOKIE'):
        _set_115_cookie(config, os.environ.get('WEB_115_COOKIE'))

    if os.environ.get('GUANGYA_ACCESS_TOKEN'):
        config['guangya_access_token'] = os.environ.get('GUANGYA_ACCESS_TOKEN', '').strip()
    if os.environ.get('GUANGYA_REFRESH_TOKEN'):
        config['guangya_refresh_token'] = os.environ.get('GUANGYA_REFRESH_TOKEN', '').strip()
    if os.environ.get('GUANGYA_TARGET_CID'):
        config['guangya_target_cid'] = os.environ.get('GUANGYA_TARGET_CID', '').strip()

    env_pansou_base_url = (os.environ.get('PANSOU_BASE_URL') or '').strip().rstrip("/")
    if env_pansou_base_url:
        config['pansou_base_url'] = env_pansou_base_url
    env_pansou_enabled = (os.environ.get('PANSOU_ENABLED') or '').strip().lower()
    if env_pansou_enabled in ('1', 'true', 'yes', 'on'):
        config['pansou_enabled'] = True
    elif env_pansou_enabled in ('0', 'false', 'no', 'off'):
        config['pansou_enabled'] = False
    env_pansou_auth_token = (os.environ.get('PANSOU_AUTH_TOKEN') or '').strip()
    if env_pansou_auth_token:
        config['pansou_auth_token'] = env_pansou_auth_token
    
    # 移除 HDHive 配置

    return config


def _normalize_proxy_scope(scope: Optional[str]) -> str:
    return _shared_normalize_proxy_scope(scope)


def _proxy_scope_label(scope: Optional[str]) -> str:
    normalized = _normalize_proxy_scope(scope)
    labels = {
        "telegram": "Telegram 代理",
        "service": "HDHive / TMDB 代理",
        "downloader": "下载器代理",
    }
    return labels.get(normalized, "代理")


def _empty_proxy_scope_config() -> dict:
    return {
        "addr": "",
        "port": "",
        "username": "",
        "password": "",
    }


def _ensure_proxy_config_structure(config: dict) -> dict:
    if not isinstance(config, dict):
        return {
            "telegram": _empty_proxy_scope_config(),
            "service": _empty_proxy_scope_config(),
            "downloader": _empty_proxy_scope_config(),
        }

    proxy_cfg = config.get("proxy", {})
    if not isinstance(proxy_cfg, dict):
        proxy_cfg = {}

    legacy_keys = {"addr", "port", "username", "password"}
    if legacy_keys & set(proxy_cfg.keys()):
        legacy_proxy = _sanitize_proxy_scope_config(proxy_cfg)
        normalized = {
            "telegram": dict(legacy_proxy),
            "service": dict(legacy_proxy),
            "downloader": _empty_proxy_scope_config(),
        }
        config["proxy"] = normalized
        return normalized

    normalized = {
        "telegram": _empty_proxy_scope_config(),
        "service": _empty_proxy_scope_config(),
        "downloader": _empty_proxy_scope_config(),
    }
    for scope in ("telegram", "service", "downloader"):
        scope_cfg = proxy_cfg.get(scope)
        if not isinstance(scope_cfg, dict):
            continue
        normalized[scope] = _sanitize_proxy_scope_config(scope_cfg)
    config["proxy"] = normalized
    return normalized


def _get_proxy_scope_config(config: Optional[dict] = None, scope: Optional[str] = None) -> dict:
    cfg = config if isinstance(config, dict) else load_config()
    if isinstance(cfg, dict):
        proxy_cfg = _ensure_proxy_config_structure(cfg)
    else:
        proxy_cfg = {}
    normalized_scope = _normalize_proxy_scope(scope)
    scoped_cfg = proxy_cfg.get(normalized_scope, {})
    return _sanitize_proxy_scope_config(scoped_cfg)


def _set_proxy_scope(config: dict, scope: Optional[str], *, addr: str = "", port: str = "", username: str = "", password: str = "") -> str:
    proxy_cfg = _ensure_proxy_config_structure(config)
    normalized_scope = _normalize_proxy_scope(scope)
    proxy_cfg[normalized_scope] = {
        "addr": str(addr or "").strip(),
        "port": str(port or "").strip(),
        "username": str(username or "").strip(),
        "password": str(password or "").strip(),
    }
    config["proxy"] = proxy_cfg
    return normalized_scope


def _clear_proxy_scope(config: dict, scope: Optional[str]) -> str:
    proxy_cfg = _ensure_proxy_config_structure(config)
    normalized_scope = _normalize_proxy_scope(scope)
    proxy_cfg[normalized_scope] = _empty_proxy_scope_config()
    config["proxy"] = proxy_cfg
    return normalized_scope


def _build_proxy_url_from_config(config: Optional[dict] = None, scope: Optional[str] = None) -> Optional[str]:
    proxy_cfg = _get_proxy_scope_config(config, scope)
    return _build_proxy_url_from_scope_cfg(proxy_cfg)


def _build_requests_proxies(config: Optional[dict] = None, scope: Optional[str] = None) -> Optional[dict]:
    proxy_cfg = _get_proxy_scope_config(config, scope)
    return _build_requests_proxies_from_scope_cfg(proxy_cfg)


def _build_telethon_proxy_from_config(config: Optional[dict] = None) -> Optional[tuple]:
    proxy_cfg = _get_proxy_scope_config(config, "telegram")
    return _build_telethon_proxy_from_scope_cfg(proxy_cfg)


def _requests_request(method: str, url: str, *, config: Optional[dict] = None, proxy_scope: Optional[str] = None, **kwargs):
    if proxy_scope and "proxies" not in kwargs:
        proxies = _build_requests_proxies(config, proxy_scope)
        if proxies:
            kwargs["proxies"] = proxies
    return requests.request(method, url, **kwargs)


def _requests_get(url: str, *, config: Optional[dict] = None, proxy_scope: Optional[str] = None, **kwargs):
    return _requests_request("GET", url, config=config, proxy_scope=proxy_scope, **kwargs)


def _requests_post(url: str, *, config: Optional[dict] = None, proxy_scope: Optional[str] = None, **kwargs):
    return _requests_request("POST", url, config=config, proxy_scope=proxy_scope, **kwargs)


def _build_tmdb_proxy_env(config: Optional[dict] = None) -> dict:
    env = os.environ.copy()
    proxy_url = _build_proxy_url_from_config(config, "service")
    if proxy_url:
        env["DRAMA_TMDB_PROXY_URL"] = proxy_url
    else:
        env.pop("DRAMA_TMDB_PROXY_URL", None)
    return env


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


def save_config(config):
    """Saves configuration to config.json."""
    _atomic_write_json(CONFIG_FILE, config, indent=4)


def _parse_env_files(raw_env_files: str):
    if not raw_env_files:
        return []
    result = []
    for p in re.split(r'[\n,]+', raw_env_files):
        item = (p or '').strip()
        if item:
            result.append(item)
    return result


def _parse_env_keys(raw_env_key: str):
    if not raw_env_key:
        return []
    result = []
    seen = set()
    for p in re.split(r'[\n,]+', raw_env_key):
        item = (p or '').strip()
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


DRAMA_SOURCE_CHOICES = (
    'calendar',
    'maoyan',
    'maoyan_web_movie',
    'douban',
    'douban_asia',
    'douban_domestic',
    'douban_variety',
    'douban_animation',
    'all',
)


def _normalize_drama_sources(raw_sources):
    if isinstance(raw_sources, str):
        candidates = [item.strip() for item in raw_sources.split(',')]
    elif isinstance(raw_sources, (list, tuple, set)):
        candidates = [str(item).strip() for item in raw_sources]
    else:
        candidates = []

    normalized = []
    seen = set()
    for item in candidates:
        if not item or item not in DRAMA_SOURCE_CHOICES:
            continue
        if item == 'all':
            return ['all']
        if item not in seen:
            normalized.append(item)
            seen.add(item)
    return normalized or ['calendar']


def _drama_sources_csv(raw_sources) -> str:
    return ','.join(_normalize_drama_sources(raw_sources))


def _normalize_douban_collection_url(raw_url: str, fallback_url: str = 'https://m.douban.com/subject_collection/tv_american') -> str:
    text = (raw_url or '').strip()
    if not text:
        return fallback_url

    url_matches = re.findall(r'https?://m\.douban\.com/subject_collection/[^,\s?#]+', text, flags=re.IGNORECASE)
    if url_matches:
        return url_matches[0]

    slug_match = re.search(r'/subject_collection/([^,\s/?#]+)', text)
    if slug_match:
        return f'https://m.douban.com/subject_collection/{slug_match.group(1).strip()}'

    return fallback_url


def _strip_env_quotes(v: str) -> str:
    v = (v or '').strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        return v[1:-1]
    return v


def _detect_env_quote_style(v: str) -> str:
    s = (v or '').strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return 'double'
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return 'single'
    return 'bare'


def _format_env_value(value: str, style: str) -> str:
    if style == 'single':
        safe = (value or '').replace("'", "'\\''")
        return f"'{safe}'"
    if style == 'bare':
        return value or ''
    safe = (value or '').replace('"', '\\"')
    return f'"{safe}"'


def _update_env_key_value(env_content: str, key: str, value: str) -> str:
    lines = (env_content or '').splitlines()
    updated = False
    new_lines = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith('#') or '=' not in line:
            new_lines.append(line)
            continue

        left, raw_v = line.split('=', 1)
        if left.strip() == key:
            quote_style = _detect_env_quote_style(raw_v)
            new_lines.append(f"{left}={_format_env_value(value, quote_style)}")
            updated = True
        else:
            new_lines.append(line)

    if not updated:
        if new_lines and new_lines[-1].strip() != '':
            new_lines.append('')
        new_lines.append(f'{key}="{value}"')

    return '\n'.join(new_lines) + '\n'


def _make_env_backup_if_needed(env_path: str) -> str:
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_path = f"{env_path}.bak_{ts}"
    shutil.copy2(env_path, backup_path)
    return backup_path


def _extract_env_value_by_key(env_content: str, key: str) -> str:
    for line in (env_content or '').splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or '=' not in line:
            continue
        left, raw_v = line.split('=', 1)
        if left.strip() == key:
            return _strip_env_quotes(raw_v)
    return ''


def _normalize_title_for_match(title: str) -> str:
    t = (title or '').strip().lower()
    t = re.sub(r'[\s\-_:：·\.\,，。\(\)\[\]【】]+', '', t)
    return t


_SEASON_TOKEN_RE = re.compile(
    r'(?:\bS(?:eason)?\s*0*(\d{1,2})\b)|(?:第\s*([一二三四五六七八九十百零两0-9]{1,3})\s*季)',
    re.IGNORECASE,
)
_SEASON_RANGE_RE = re.compile(
    r'(?:\bS(?:eason)?\s*0*(\d{1,2})\s*[-~–—〜～至到]\s*(?:S(?:eason)?\s*)?0*(\d{1,2})\b)'
    r'|(?:第\s*([一二三四五六七八九十百零两0-9]{1,3})\s*[-~–—〜～至到]\s*([一二三四五六七八九十百零两0-9]{1,3})\s*季)',
    re.IGNORECASE,
)
_SEASON_PLAIN_RANGE_WITH_SUFFIX_RE = re.compile(
    r'(?<![0-9Ee])(\d{1,2})\s*[-~–—〜～至到]\s*(\d{1,2})\s*季',
    re.IGNORECASE,
)
_SEASON_ZH_RANGE_WITH_SUFFIX_RE = re.compile(
    r'([一二三四五六七八九十百零两0-9]{1,3})\s*[-~–—〜～至到]\s*([一二三四五六七八九十百零两0-9]{1,3})\s*季',
    re.IGNORECASE,
)
_SEASON_TOTAL_RE = re.compile(
    r'(?:全\s*([一二三四五六七八九十百零两0-9]{1,3})\s*季)'
    r'|(?:([一二三四五六七八九十百零两0-9]{1,3})\s*季\s*全)',
    re.IGNORECASE,
)
_SEASON_OPEN_RANGE_RE = re.compile(
    r'\bS(?:eason)?\s*0*(\d{1,2})\s*[-~–—〜～至到]\s*S(?:eason)?\s*(?:完结(?:季)?|全(?:季|集|部)?|END|FINAL)',
    re.IGNORECASE,
)
_SEASON_PLAIN_RANGE_RE = re.compile(r'(?<![0-9Ee])(\d{1,2})\s*[-~–—〜～至到]\s*(\d{1,2})(?!\d)')
_SEASON_PLAIN_TOKEN_RE = re.compile(r'(?<![0-9Ee])(\d{1,2})(?!\d)')
_SEASON_RELAXED_RE = re.compile(
    r'(?<![A-Za-z])S(?:eason)?\s*0*(\d{1,2})(?=[^0-9]|$)',
    re.IGNORECASE,
)
_SEASON_EP_RE = re.compile(
    r'S(?:eason)?\s*0*(\d{1,2})\s*[^0-9A-Za-z]*\s*E\s*\d{1,3}',
    re.IGNORECASE,
)
_EPISODE_TOKEN_RE = re.compile(
    r'(?:\bE(?:pisode)?\s*0*(\d{1,4})\b)|(?:第\s*([0-9]{1,4})\s*集)',
    re.IGNORECASE,
)


def _chinese_numeral_to_int(text: str) -> Optional[int]:
    if not text:
        return None
    text = str(text).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return int(text)
        except Exception:
            return None
    num_map = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}
    total = 0
    num = 0
    for ch in text:
        if ch in num_map:
            num = num_map[ch]
        elif ch == '十':
            if num == 0:
                num = 1
            total += num * 10
            num = 0
        elif ch == '百':
            if num == 0:
                num = 1
            total += num * 100
            num = 0
    total += num
    return total if total > 0 else None


def _coerce_season_int(value) -> Optional[int]:
    try:
        num = int(value)
    except Exception:
        return None
    if 1 <= num <= 99:
        return num
    return None


def _coerce_episode_int(value) -> Optional[int]:
    try:
        num = int(value)
    except Exception:
        return None
    if 1 <= num <= 5000:
        return num
    return None


def _extract_episode_index_from_name(text: str) -> Optional[int]:
    raw = str(text or "").strip()
    if not raw:
        return None
    match = _EPISODE_TOKEN_RE.search(raw)
    if not match:
        return None
    return _coerce_episode_int(match.group(1) or match.group(2))


def _extract_season_candidates(text: str) -> list:
    raw = (text or '').strip()
    if not raw:
        return []
    found = []
    seen = set()

    def _add(val: Optional[int]) -> None:
        if not isinstance(val, int):
            return
        if val <= 0 or val > 99:
            return
        if val in seen:
            return
        seen.add(val)
        found.append(val)

    for match in _SEASON_RANGE_RE.finditer(raw):
        s_start = match.group(1)
        s_end = match.group(2)
        zh_start = match.group(3)
        zh_end = match.group(4)
        if s_start and s_end:
            start = _coerce_season_int(s_start)
            end = _coerce_season_int(s_end)
        else:
            start = _coerce_season_int(_chinese_numeral_to_int(zh_start))
            end = _coerce_season_int(_chinese_numeral_to_int(zh_end))
        if not start or not end:
            continue
        low, high = (start, end) if start <= end else (end, start)
        for val in range(low, high + 1):
            _add(val)

    for match in _SEASON_PLAIN_RANGE_WITH_SUFFIX_RE.finditer(raw):
        start = _coerce_season_int(match.group(1))
        end = _coerce_season_int(match.group(2))
        if not start or not end:
            continue
        low, high = (start, end) if start <= end else (end, start)
        for val in range(low, high + 1):
            _add(val)

    for match in _SEASON_ZH_RANGE_WITH_SUFFIX_RE.finditer(raw):
        start = _coerce_season_int(_chinese_numeral_to_int(match.group(1)))
        end = _coerce_season_int(_chinese_numeral_to_int(match.group(2)))
        if not start or not end:
            continue
        low, high = (start, end) if start <= end else (end, start)
        for val in range(low, high + 1):
            _add(val)

    for match in _SEASON_TOKEN_RE.finditer(raw):
        s_token = match.group(1)
        zh_token = match.group(2)
        if s_token:
            _add(_coerce_season_int(s_token))
            continue
        if zh_token:
            _add(_coerce_season_int(_chinese_numeral_to_int(zh_token)))

    for match in _SEASON_TOTAL_RE.finditer(raw):
        token = match.group(1) or match.group(2)
        total = _coerce_season_int(token)
        if not total and token:
            total = _coerce_season_int(_chinese_numeral_to_int(token))
        if not total:
            continue
        for val in range(1, total + 1):
            _add(val)

    if not found:
        for match in _SEASON_EP_RE.finditer(raw):
            _add(_coerce_season_int(match.group(1)))
    if not found:
        for match in _SEASON_RELAXED_RE.finditer(raw):
            _add(_coerce_season_int(match.group(1)))

    return found


def _parse_season_input(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        raw_str = " ".join([str(x) for x in raw if x is not None])
    else:
        raw_str = str(raw)
    raw_str = raw_str.strip()
    if not raw_str:
        return []
    found = []
    seen = set()

    def _add(val) -> None:
        val = _coerce_season_int(val)
        if not val:
            return
        if val in seen:
            return
        seen.add(val)
        found.append(val)

    for match in _SEASON_PLAIN_RANGE_RE.finditer(raw_str):
        start = _coerce_season_int(match.group(1))
        end = _coerce_season_int(match.group(2))
        if not start or not end:
            continue
        low, high = (start, end) if start <= end else (end, start)
        for val in range(low, high + 1):
            _add(val)

    for val in _extract_season_candidates(raw_str):
        _add(val)

    for match in _SEASON_PLAIN_TOKEN_RE.finditer(raw_str):
        _add(match.group(1))

    return found


def _format_season_label(seasons: list) -> str:
    if not seasons:
        return ""
    seen = set()
    labels = []
    for val in seasons:
        try:
            num = int(val)
        except Exception:
            continue
        if num <= 0:
            continue
        if num in seen:
            continue
        seen.add(num)
        labels.append(f"S{num:02d}")
    return "/".join(labels)


def _extract_season_request(text: str) -> Optional[int]:
    raw = (text or '').strip()
    if not raw:
        return None
    for match in _SEASON_TOKEN_RE.finditer(raw):
        s_token = match.group(1)
        zh_token = match.group(2)
        if s_token:
            try:
                return int(s_token)
            except Exception:
                continue
        if zh_token:
            val = _chinese_numeral_to_int(zh_token)
            if val:
                return val
    return None


def _strip_season_tokens(text: str) -> str:
    raw = (text or '').strip()
    if not raw:
        return ""
    cleaned = _SEASON_TOKEN_RE.sub(' ', raw)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned


def _resource_match_season(item: dict, season: int) -> Optional[bool]:
    if not isinstance(season, int) or season <= 0:
        return None
    if not isinstance(item, dict):
        return None
    season_values = set()
    season_fields = ("season", "season_number", "season_num")
    for key in season_fields:
        if key not in item:
            continue
        val = item.get(key)
        if isinstance(val, (list, tuple, set)):
            for entry in val:
                entry_season = _coerce_season_int(entry)
                if entry_season:
                    season_values.add(entry_season)
                elif isinstance(entry, str):
                    season_values.update(_extract_season_candidates(entry))
        else:
            entry_season = _coerce_season_int(val)
            if entry_season:
                season_values.add(entry_season)
            elif isinstance(val, str):
                season_values.update(_extract_season_candidates(val))

    text_bits = []
    for key in ("title", "name", "resource_title", "resource_name", "subtitle", "release_name", "description"):
        val = item.get(key)
        if val:
            if isinstance(val, (list, tuple, set)):
                text_bits.extend([str(x) for x in val if x])
            else:
                text_bits.append(str(val))

    def _collect_text_strings(obj, out: list, *, max_items: int = 200, depth: int = 3) -> None:
        if len(out) >= max_items or depth < 0:
            return
        if obj is None:
            return
        if isinstance(obj, str):
            if obj:
                out.append(obj)
            return
        if isinstance(obj, (list, tuple, set)):
            for entry in obj:
                if len(out) >= max_items:
                    break
                _collect_text_strings(entry, out, max_items=max_items, depth=depth - 1)
            return
        if isinstance(obj, dict):
            for entry in obj.values():
                if len(out) >= max_items:
                    break
                _collect_text_strings(entry, out, max_items=max_items, depth=depth - 1)
            return

    if not text_bits:
        _collect_text_strings(item, text_bits)
    else:
        extra_text_bits = []
        _collect_text_strings(item, extra_text_bits)
        if extra_text_bits:
            text_bits.extend(extra_text_bits)

    if text_bits:
        joined_text = " ".join(text_bits)
        season_values.update(_extract_season_candidates(joined_text))
    else:
        joined_text = ""

    if season in season_values:
        return True

    if season_values:
        for match in _SEASON_OPEN_RANGE_RE.finditer(joined_text):
            start = _coerce_season_int(match.group(1))
            if start and season >= start:
                # Open-ended pack marker (for example: S01-S完结季): treat as
                # unknown coverage instead of a hard mismatch.
                return None
        return False

    if not season_values:
        return None
    return False


def _resource_match_seasons(item: dict, seasons: list) -> Optional[bool]:
    if not seasons:
        return None
    season_list = [s for s in seasons if isinstance(s, int) and s > 0]
    if not season_list:
        return None
    saw_false = False
    for season in season_list:
        res = _resource_match_season(item, season)
        if res is True:
            return True
        if res is False:
            saw_false = True
    if saw_false:
        return False
    return None


def _resource_has_season_info(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    season_fields = ("season", "season_number", "season_num")
    for key in season_fields:
        if key not in item:
            continue
        val = item.get(key)
        if isinstance(val, (list, tuple, set)):
            for entry in val:
                if _coerce_season_int(entry):
                    return True
                if isinstance(entry, str) and _extract_season_candidates(entry):
                    return True
        else:
            if _coerce_season_int(val):
                return True
            if isinstance(val, str) and _extract_season_candidates(val):
                return True

    text_bits = []
    for key in ("title", "name", "resource_title", "resource_name", "subtitle", "release_name", "description"):
        val = item.get(key)
        if val:
            if isinstance(val, (list, tuple, set)):
                text_bits.extend([str(x) for x in val if x])
            else:
                text_bits.append(str(val))
    if not text_bits:
        def _collect_text_strings(obj, out: list, *, max_items: int = 200, depth: int = 3) -> None:
            if len(out) >= max_items or depth < 0:
                return
            if obj is None:
                return
            if isinstance(obj, str):
                if obj:
                    out.append(obj)
                return
            if isinstance(obj, (list, tuple, set)):
                for entry in obj:
                    if len(out) >= max_items:
                        break
                    _collect_text_strings(entry, out, max_items=max_items, depth=depth - 1)
                return
            if isinstance(obj, dict):
                for entry in obj.values():
                    if len(out) >= max_items:
                        break
                    _collect_text_strings(entry, out, max_items=max_items, depth=depth - 1)
                return
        _collect_text_strings(item, text_bits)
    if text_bits and _extract_season_candidates(" ".join(text_bits)):
        return True
    return False


def _build_season_miss_reason(seasons, items: Optional[list] = None) -> tuple:
    season_list = []
    if isinstance(seasons, int):
        season_list = [seasons]
    elif isinstance(seasons, (list, tuple, set)):
        for s in seasons:
            try:
                season_list.append(int(s))
            except Exception:
                continue
    label = _format_season_label(season_list)
    reason = f"说明: 未找到所选季 ({label})" if label else "说明: 未找到所选季"
    hint = ""
    if isinstance(items, list):
        has_info = any(_resource_has_season_info(item) for item in items if isinstance(item, dict))
        if not has_info:
            reason += "，资源未标注季"
            hint = "提示: 资源未标注季时可不填季或改用直链"
    return reason, hint


def _clean_extracted_title(title: str) -> str:
    s = (title or '').strip()
    if not s:
        return ''
    s = html.unescape(s)
    s = s.replace('\u3000', ' ')
    s = re.sub(r'\s+第[一二三四五六七八九十百零两0-9]+季$', '', s).strip()
    s = re.sub(r'[`~!@#$%^&*=|\\\\/;\"\'<>,.?•…\\-—_]', '', s)
    s = re.sub(r'[！＠＃￥％……＆＊［\\[\\]］【】｛{}｝「」『』《》〈〉〔〕〖〗“”‘’、，。；？～｜×✕]', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _extract_titles_from_regex_value(regex_value: str) -> list:
    if not regex_value:
        return []
    found = []
    seen = set()
    for token in re.findall(r'\^\(\?=\.\*(.*?)\)\.\*\$', regex_value):
        title = re.sub(r'\\(.)', r'\1', token).strip()
        title = _clean_extracted_title(title)
        if not title or title in seen:
            continue
        seen.add(title)
        found.append(title)
    return found


def _escape_title_for_regex(title: str) -> str:
    return re.sub(r'([.^$*+?{}\\[\\]\\\\|()])', r'\\\\\\1', title)


def _build_regex_from_titles(titles: list) -> str:
    if not titles:
        return ''
    unique_titles = []
    seen_norm = set()
    for t in titles:
        s = (t or '').strip()
        if not s:
            continue
        norm = _normalize_title_for_match(s)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        unique_titles.append(s)
    escaped = [_escape_title_for_regex(t) for t in unique_titles]
    if not escaped:
        return ''
    escaped.sort(key=len, reverse=True)
    return '|'.join([f'^(?=.*{item}).*$' for item in escaped])


def _load_drama_calendar_state() -> dict:
    if not DRAMA_CALENDAR_STATE_FILE or not os.path.exists(DRAMA_CALENDAR_STATE_FILE):
        return {'records': []}
    try:
        with open(DRAMA_CALENDAR_STATE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get('records'), list):
            return data
    except Exception:
        pass
    return {'records': []}


def _save_drama_calendar_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(DRAMA_CALENDAR_STATE_FILE) or '.', exist_ok=True)
        with open(DRAMA_CALENDAR_STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _merge_regex_values(existing_value: str, add_value: str, remove_values: list) -> str:
    existing_titles = _extract_titles_from_regex_value(existing_value)
    remove_norms = set()
    for old_value in remove_values or []:
        for title in _extract_titles_from_regex_value(old_value):
            norm = _normalize_title_for_match(title)
            if norm:
                remove_norms.add(norm)

    kept_titles = []
    kept_norms = set()
    for title in existing_titles:
        norm = _normalize_title_for_match(title)
        if not norm or norm in remove_norms or norm in kept_norms:
            continue
        kept_titles.append(title)
        kept_norms.add(norm)

    for title in _extract_titles_from_regex_value(add_value):
        norm = _normalize_title_for_match(title)
        if not norm or norm in kept_norms:
            continue
        kept_titles.append(title)
        kept_norms.add(norm)

    return _build_regex_from_titles(kept_titles)


def _replace_managed_append_value_in_memory(
    env_content: str,
    key: str,
    source_tag: str,
    env_path: str,
    new_value: str,
    records: list,
    managed_scope: str,
) -> tuple:
    target_env = os.path.abspath(env_path)
    old_values = []
    new_records = []
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        rec_env = os.path.abspath(str(rec.get('env_path') or ''))
        rec_key = str(rec.get('key') or '')
        rec_source = str(rec.get('source') or '')
        rec_value = str(rec.get('value') or '')
        should_replace = False
        if managed_scope == 'key':
            should_replace = (rec_env == target_env and rec_key == key)
        else:
            should_replace = (rec_env == target_env and rec_key == key and rec_source == source_tag)

        if should_replace:
            if rec_value:
                old_values.append(rec_value)
            continue
        new_records.append(rec)

    lines = (env_content or '').splitlines()
    replaced_lines = []
    found_key = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('#') or '=' not in line:
            replaced_lines.append(line)
            continue
        left, raw_v = line.split('=', 1)
        if left.strip() != key:
            replaced_lines.append(line)
            continue
        found_key = True
        quote_style = _detect_env_quote_style(raw_v)
        current = _strip_env_quotes(raw_v)
        merged = _merge_regex_values(current, new_value, old_values)
        replaced_lines.append(f"{left}={_format_env_value(merged, quote_style)}")

    if not found_key:
        if replaced_lines and replaced_lines[-1].strip() != '':
            replaced_lines.append('')
        replaced_lines.append(f'{key}="{new_value}"')

    new_records.append(
        {
            'env_path': target_env,
            'key': key,
            'source': source_tag,
            'value': new_value,
            'updated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
    )
    return '\n'.join(replaced_lines) + '\n', new_records


def _label_for_source_tag(source_tag: str) -> str:
    custom_prefix = "custom:"
    if isinstance(source_tag, str) and source_tag.startswith(custom_prefix):
        name = source_tag[len(custom_prefix):].strip()
        return f'自定义：{name}' if name else '自定义分类'
    base_labels = {
        'calendar': '追剧日历',
        'maoyan': '猫眼',
        'maoyan_web_movie': '猫眼网播·网络电影',
        'douban': '豆瓣美剧',
        'douban_asia': '豆瓣日韩',
        'douban_domestic': '豆瓣国产剧',
        'douban_variety': '豆瓣综艺',
        'douban_animation': '豆瓣动漫',
        'all': '全部来源',
        'manual': '手动/未归档',
        'key': '全部自动值',
    }
    tag = (source_tag or '').strip()
    if not tag:
        return '未知来源'
    if tag in base_labels:
        return base_labels[tag]
    if ',' in tag:
        parts = [p.strip() for p in tag.split(',') if p.strip()]
        labels = [base_labels.get(p, p) for p in parts]
        return '合并：' + ' + '.join(labels)
    return f'来源：{tag}'


def _is_builtin_source_tag(tag: str) -> bool:
    return tag in {
        'calendar',
        'maoyan',
        'maoyan_web_movie',
        'douban',
        'douban_asia',
        'douban_domestic',
        'douban_variety',
        'douban_animation',
        'all',
        'manual',
        'key',
        'unknown',
    }


def _is_custom_source_tag(tag: str) -> bool:
    return isinstance(tag, str) and tag.startswith('custom:')


def _normalize_custom_source_tag(name: str) -> str:
    cleaned = (name or '').strip()
    if not cleaned:
        return ''
    return f'custom:{cleaned}'


def _default_tv_channel_filters():
    return {
        "global": {"whitelist": [], "blacklist": []},
        "drama": {"whitelist": []},
        "channels": {},
    }


def _load_tv_channel_filters():
    if not os.path.exists(TV_CHANNEL_FILTERS_FILE):
        return _default_tv_channel_filters()
    try:
        with open(TV_CHANNEL_FILTERS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _default_tv_channel_filters()
    except Exception:
        return _default_tv_channel_filters()

    if "global" not in data or not isinstance(data.get("global"), dict):
        data["global"] = {"whitelist": [], "blacklist": []}
    if "drama" not in data or not isinstance(data.get("drama"), dict):
        data["drama"] = {"whitelist": []}
    if "channels" not in data or not isinstance(data.get("channels"), dict):
        data["channels"] = {}
    return data


def _save_tv_channel_filters(data: dict) -> bool:
    try:
        _atomic_write_json(TV_CHANNEL_FILTERS_FILE, data, indent=2)
        return True
    except Exception:
        return False


def _build_env_edit_source_view(drama_cfg: dict) -> tuple:
    env_files_list = _parse_env_files(drama_cfg.get('env_files', ''))
    env_keys = _parse_env_keys(str(drama_cfg.get('env_key') or 'DRAMA_CALENDAR_REGEX')) or ['DRAMA_CALENDAR_REGEX']
    env_key = env_keys[0]
    state = _load_drama_calendar_state()
    records = state.get('records') if isinstance(state, dict) else []
    if not isinstance(records, list):
        records = []
    source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
    if not isinstance(source_titles_state, dict):
        source_titles_state = {}

    sources_map = {}
    env_errors = []
    group_index = 0

    def _ensure_source(tag: str) -> dict:
        if tag not in sources_map:
            sources_map[tag] = {
                'tag': tag,
                'label': _label_for_source_tag(tag),
                'env_groups': [],
            }
        return sources_map[tag]

    for env_path in env_files_list:
        abs_env = os.path.abspath(env_path)
        if not os.path.exists(abs_env):
            env_errors.append({'env_display': env_path, 'error': '目标 .env 不存在'})
            continue

        try:
            with open(abs_env, 'r', encoding='utf-8') as f:
                env_content = f.read()
        except Exception:
            env_errors.append({'env_display': env_path, 'error': '读取 .env 失败'})
            continue

        current_value = _extract_env_value_by_key(env_content, env_key)
        current_titles = _extract_titles_from_regex_value(current_value)
        current_norms = set()
        for t in current_titles:
            norm = _normalize_title_for_match(t)
            if norm:
                current_norms.add(norm)
        used_norms = set()
        source_titles_map = {}

        source_map_for_env = {}
        if source_titles_state:
            env_entry = source_titles_state.get(abs_env)
            if isinstance(env_entry, dict):
                key_entry = env_entry.get(env_key)
                if isinstance(key_entry, dict):
                    source_map_for_env = key_entry

        if source_map_for_env:
            for source_tag, titles in source_map_for_env.items():
                if not isinstance(titles, list):
                    continue
                cleaned = []
                for t in titles:
                    norm = _normalize_title_for_match(t)
                    if not norm or norm in used_norms or norm not in current_norms:
                        continue
                    used_norms.add(norm)
                    cleaned.append(t)
                if cleaned:
                    source_titles_map.setdefault(source_tag, []).extend(cleaned)
        else:
            for rec in records:
                if not isinstance(rec, dict):
                    continue
                rec_env = os.path.abspath(str(rec.get('env_path') or ''))
                rec_key = str(rec.get('key') or '')
                if rec_env != abs_env or rec_key != env_key:
                    continue
                source_tag = str(rec.get('source') or '').strip() or 'unknown'
                value = str(rec.get('value') or '')
                titles = _extract_titles_from_regex_value(value)
                cleaned = []
                for t in titles:
                    norm = _normalize_title_for_match(t)
                    if not norm or norm in used_norms:
                        continue
                    used_norms.add(norm)
                    cleaned.append(t)
                if cleaned:
                    source_titles_map.setdefault(source_tag, []).extend(cleaned)

        untracked = []
        for t in current_titles:
            norm = _normalize_title_for_match(t)
            if norm and norm not in used_norms:
                untracked.append(t)
        if untracked:
            source_titles_map.setdefault('manual', []).extend(untracked)

        for tag, titles in source_titles_map.items():
            if not titles:
                continue
            group_index += 1
            source_entry = _ensure_source(tag)
            source_entry['env_groups'].append(
                {
                    'id': f'g{group_index}',
                    'tag': tag,
                    'env_path': abs_env,
                    'env_display': env_path,
                    'titles': titles,
                }
            )

    order = [
        'calendar',
        'maoyan',
        'maoyan_web_movie',
        'douban',
        'douban_asia',
        'douban_domestic',
        'douban_variety',
        'douban_animation',
        'all',
        'manual',
        'key',
        'unknown',
    ]
    def _source_sort(item: dict) -> tuple:
        tag = item.get('tag')
        return (order.index(tag) if tag in order else len(order), item.get('label') or '')

    sources = sorted(sources_map.values(), key=_source_sort)
    for source in sources:
        source['env_groups'].sort(key=lambda g: g.get('env_display') or '')

    return sources, env_errors


def _collect_state_source_norms(state: dict) -> dict:
    source_titles = state.get('source_titles') if isinstance(state, dict) else None
    if not isinstance(source_titles, dict):
        source_titles = {}
    norms_by_source = {}
    tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
    for env_path, env_entry in source_titles.items():
        if not isinstance(env_entry, dict):
            continue
        for key, key_entry in env_entry.items():
            if not isinstance(key_entry, dict):
                continue
            if str(key) == TV_FILTERS_STATE_KEY and os.path.abspath(str(env_path)) == tv_abs:
                continue
            for source_tag, titles in key_entry.items():
                if not isinstance(titles, list):
                    continue
                tag = str(source_tag or '').strip() or 'manual'
                norm_set = norms_by_source.setdefault(tag, set())
                for t in titles:
                    norm = _normalize_title_for_match(t)
                    if norm:
                        norm_set.add(norm)
    records = state.get('records') if isinstance(state, dict) else None
    if isinstance(records, list):
        for rec in records:
            if not isinstance(rec, dict):
                continue
            source_tag = str(rec.get('source') or '').strip() or 'manual'
            value = str(rec.get('value') or '')
            titles = _extract_titles_from_regex_value(value)
            if not titles:
                continue
            norm_set = norms_by_source.setdefault(source_tag, set())
            for t in titles:
                norm = _normalize_title_for_match(t)
                if norm:
                    norm_set.add(norm)
    return norms_by_source


def _load_tv_filters_source_map_from_state(state: dict) -> dict:
    if not isinstance(state, dict):
        return {}
    source_titles_state = state.get('source_titles')
    if not isinstance(source_titles_state, dict):
        return {}
    tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
    env_entry = source_titles_state.get(tv_abs)
    if not isinstance(env_entry, dict):
        return {}
    key_entry = env_entry.get(TV_FILTERS_STATE_KEY)
    if not isinstance(key_entry, dict):
        return {}
    return key_entry


def _apply_tv_filters_source_norms(state: dict, titles: list, raw_entries: list, source_norms: dict) -> dict:
    if not titles or not source_norms:
        return {}
    base_order = [
        'calendar',
        'maoyan',
        'maoyan_web_movie',
        'douban',
        'douban_asia',
        'douban_domestic',
        'douban_variety',
        'douban_animation',
        'all',
    ]
    custom_tags = []
    for tag in source_norms.keys():
        if _is_custom_source_tag(tag):
            custom_tags.append(tag)
    custom_tags = sorted(custom_tags, key=lambda x: x or '')
    order = base_order + custom_tags
    per_source_titles = {}
    matched = False
    for title in titles:
        norm = _normalize_title_for_match(title)
        if not norm:
            continue
        assigned = None
        for tag in order:
            if norm in source_norms.get(tag, set()):
                assigned = tag
                matched = True
                break
        if not assigned:
            assigned = 'manual'
        per_source_titles.setdefault(assigned, []).append(title)

    if raw_entries:
        per_source_titles.setdefault('manual', [])

    if not matched:
        return {}

    source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
    if not isinstance(source_titles_state, dict):
        source_titles_state = {}
    tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
    env_entry = source_titles_state.get(tv_abs)
    if not isinstance(env_entry, dict):
        env_entry = {}
    env_entry[TV_FILTERS_STATE_KEY] = dict(per_source_titles)
    source_titles_state[tv_abs] = env_entry
    state['source_titles'] = source_titles_state
    _save_drama_calendar_state(state)
    return per_source_titles


def _backfill_tv_filters_source_titles(state: dict, titles: list, raw_entries: list) -> dict:
    if not titles:
        return {}
    source_norms = _collect_state_source_norms(state)
    return _apply_tv_filters_source_norms(state, titles, raw_entries, source_norms)


def _backfill_tv_filters_source_titles_from_map(state: dict, titles: list, raw_entries: list, source_title_map: dict) -> dict:
    if not titles:
        return {}
    norms_by_source = {}
    for tag, values in (source_title_map or {}).items():
        if not isinstance(values, list):
            continue
        tag_name = str(tag or '').strip() or 'manual'
        norm_set = norms_by_source.setdefault(tag_name, set())
        for t in values:
            norm = _normalize_title_for_match(t)
            if norm:
                norm_set.add(norm)
    # Merge existing custom categories so they won't be overwritten by backfill
    existing_map = _load_tv_filters_source_map_from_state(state)
    for tag, values in (existing_map or {}).items():
        if not _is_custom_source_tag(tag):
            continue
        if not isinstance(values, list):
            continue
        norm_set = norms_by_source.setdefault(tag, set())
        for t in values:
            norm = _normalize_title_for_match(t)
            if norm:
                norm_set.add(norm)
    return _apply_tv_filters_source_norms(state, titles, raw_entries, norms_by_source)


def _build_tv_filters_edit_view() -> tuple:
    errors = []
    data = _load_tv_channel_filters()
    drama = data.get('drama') if isinstance(data, dict) else {}
    whitelist = drama.get('whitelist') if isinstance(drama, dict) else []
    if not isinstance(whitelist, list):
        whitelist = []

    titles = []
    raw_entries = []
    seen_norm = set()
    for entry in whitelist:
        if not isinstance(entry, str):
            continue
        extracted = _extract_titles_from_regex_value(entry)
        if extracted:
            for t in extracted:
                norm = _normalize_title_for_match(t)
                if not norm or norm in seen_norm:
                    continue
                seen_norm.add(norm)
                titles.append(t)
        else:
            raw_entries.append(entry)

    current_norms = set()
    for t in titles:
        norm = _normalize_title_for_match(t)
        if norm:
            current_norms.add(norm)

    state = _load_drama_calendar_state()
    source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
    if not isinstance(source_titles_state, dict):
        source_titles_state = {}
    tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
    source_map_for_env = {}
    env_entry = source_titles_state.get(tv_abs)
    if isinstance(env_entry, dict):
        key_entry = env_entry.get(TV_FILTERS_STATE_KEY)
        if isinstance(key_entry, dict):
            source_map_for_env = key_entry
    if not source_map_for_env and titles:
        source_map_for_env = _backfill_tv_filters_source_titles(state, titles, raw_entries)

    expected_tags = set()
    if source_map_for_env:
        for tag in source_map_for_env.keys():
            normalized = str(tag or '').strip() or 'manual'
            if normalized:
                expected_tags.add(normalized)

    grouped_norms = set()
    source_titles_map = {}
    if source_map_for_env:
        for source_tag, source_titles in source_map_for_env.items():
            if not isinstance(source_titles, list):
                continue
            cleaned = []
            seen_tag = set()
            for t in source_titles:
                norm = _normalize_title_for_match(t)
                if not norm or norm not in current_norms or norm in seen_tag:
                    continue
                seen_tag.add(norm)
                cleaned.append(t)
                grouped_norms.add(norm)
            if cleaned:
                source_titles_map.setdefault(source_tag, []).extend(cleaned)

    if expected_tags:
        for tag in sorted(expected_tags):
            if tag == 'manual':
                continue
            source_titles_map.setdefault(tag, [])

    untracked = []
    for t in titles:
        norm = _normalize_title_for_match(t)
        if norm and norm not in grouped_norms:
            untracked.append(t)
    if untracked:
        source_titles_map.setdefault('manual', []).extend(untracked)
    if raw_entries and 'manual' not in source_titles_map:
        source_titles_map['manual'] = []

    sources_map = {}
    group_index = 0

    def _ensure_source(tag: str) -> dict:
        if tag not in sources_map:
            sources_map[tag] = {
                'tag': tag,
                'label': _label_for_source_tag(tag),
                'env_groups': [],
            }
        return sources_map[tag]

    if source_titles_map:
        for tag, group_titles in source_titles_map.items():
            if not group_titles and not (tag == 'manual' and raw_entries):
                if tag not in expected_tags:
                    continue
            group_index += 1
            source_entry = _ensure_source(tag)
            group = {
                'id': f'tv{group_index}',
                'tag': tag,
                'env_path': TV_CHANNEL_FILTERS_FILE,
                'env_display': os.path.basename(TV_CHANNEL_FILTERS_FILE),
                'titles': group_titles,
            }
            group['allow_add'] = (tag == 'manual' or _is_custom_source_tag(tag))
            if tag == 'manual' and raw_entries:
                group['raw_entries'] = raw_entries
            source_entry['env_groups'].append(group)
    elif raw_entries:
        group_index += 1
        source_entry = _ensure_source('manual')
        source_entry['env_groups'].append(
            {
                'id': f'tv{group_index}',
                'tag': 'manual',
                'env_path': TV_CHANNEL_FILTERS_FILE,
                'env_display': os.path.basename(TV_CHANNEL_FILTERS_FILE),
                'titles': [],
                'raw_entries': raw_entries,
                'allow_add': True,
            }
        )

    order = [
        'calendar',
        'maoyan',
        'maoyan_web_movie',
        'douban',
        'douban_asia',
        'douban_domestic',
        'douban_variety',
        'douban_animation',
        'all',
        'manual',
        'key',
        'unknown',
    ]

    def _source_sort(item: dict) -> tuple:
        tag = item.get('tag')
        return (order.index(tag) if tag in order else len(order), item.get('label') or '')

    sources = sorted(sources_map.values(), key=_source_sort)
    return sources, errors


def _extract_tv_filters_titles(data: dict) -> tuple:
    drama = data.get('drama') if isinstance(data, dict) else {}
    if not isinstance(drama, dict):
        drama = {}
    whitelist = drama.get('whitelist') if isinstance(drama, dict) else []
    if not isinstance(whitelist, list):
        whitelist = []
    titles = []
    raw_entries = []
    seen_norm = set()
    for entry in whitelist:
        if not isinstance(entry, str):
            continue
        extracted = _extract_titles_from_regex_value(entry)
        if extracted:
            for t in extracted:
                norm = _normalize_title_for_match(t)
                if not norm or norm in seen_norm:
                    continue
                seen_norm.add(norm)
                titles.append(t)
        else:
            raw_entries.append(entry)
    return titles, raw_entries, whitelist


def _collect_removed_titles(before_titles: list, after_titles: list) -> list:
    removed = []
    seen_norm = set()
    after_norms = set()
    for title in after_titles or []:
        norm = _normalize_title_for_match(title)
        if norm:
            after_norms.add(norm)
    for title in before_titles or []:
        norm = _normalize_title_for_match(title)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        if norm in after_norms:
            continue
        removed.append(title)
    return removed


def _normalize_moviepilot_base_url(base_url: str) -> str:
    text = str(base_url or "").strip()
    if not text:
        return ""
    if not re.match(r"^https?://", text, flags=re.IGNORECASE):
        text = f"http://{text}"
    return text.rstrip("/")


def _resolve_moviepilot_sync_runtime(drama_cfg: dict) -> dict:
    moviepilot_cfg = drama_cfg.get('moviepilot_sync') if isinstance(drama_cfg, dict) else {}
    if not isinstance(moviepilot_cfg, dict):
        moviepilot_cfg = {}
    enabled = bool(moviepilot_cfg.get('enabled', False))
    base_url = _normalize_moviepilot_base_url(
        moviepilot_cfg.get('base_url') or os.environ.get('MOVIEPILOT_BASE_URL') or ''
    )
    api_token = (moviepilot_cfg.get('api_token') or os.environ.get('MOVIEPILOT_API_TOKEN') or '').strip()
    try:
        timeout = max(3, min(120, int(moviepilot_cfg.get('timeout_seconds', 15) or 15)))
    except Exception:
        timeout = 15
    return {
        "enabled": enabled,
        "base_url": base_url,
        "api_token": api_token,
        "timeout": timeout,
    }


def _is_moviepilot_tv_type(raw_type: str) -> bool:
    value = str(raw_type or "").strip().lower()
    if not value:
        return False
    if value in ("tv", "tvshow", "tv_show", "series", "电视剧"):
        return True
    if ("剧" in value) and ("电影" not in value):
        return True
    return False


def _sync_removed_titles_to_moviepilot(removed_titles: list, drama_cfg: dict, trigger: str) -> None:
    if not removed_titles:
        return

    runtime = _resolve_moviepilot_sync_runtime(drama_cfg or {})
    if not runtime.get("enabled"):
        return

    base_url = runtime.get("base_url") or ""
    api_token = runtime.get("api_token") or ""
    timeout = int(runtime.get("timeout") or 15)
    if not base_url or not api_token:
        return

    dedup_titles = []
    seen_norm = set()
    for title in removed_titles:
        cleaned = str(title or "").strip()
        norm = _normalize_title_for_match(cleaned)
        if not cleaned or not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        dedup_titles.append(cleaned)
    if not dedup_titles:
        return

    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    list_url = f"{base_url}/api/v1/subscribe/list"
    params = {"token": api_token}
    log_lines = []

    try:
        resp = requests.get(list_url, params=params, timeout=timeout)
    except Exception as e:
        _append_drama_calendar_log([
            f'[{ts}] [ERROR] [DRAMA][MP-REMOVE] trigger={trigger} 获取订阅列表失败: {e}',
        ])
        return

    subs_payload = None
    try:
        subs_payload = resp.json()
    except Exception:
        subs_payload = None
    if resp.status_code >= 400:
        detail = ""
        if isinstance(subs_payload, dict):
            detail = str(subs_payload.get("detail") or subs_payload.get("message") or "").strip()
        if not detail:
            detail = (resp.text or "").strip()[:200]
        _append_drama_calendar_log([
            f'[{ts}] [ERROR] [DRAMA][MP-REMOVE] trigger={trigger} 获取订阅列表失败: HTTP {resp.status_code} {detail}',
        ])
        return

    if isinstance(subs_payload, list):
        subscribe_list = subs_payload
    elif isinstance(subs_payload, dict) and isinstance(subs_payload.get("data"), list):
        subscribe_list = subs_payload.get("data") or []
    else:
        subscribe_list = []

    subscribe_ids_by_norm = {}
    for item in subscribe_list:
        if not isinstance(item, dict):
            continue
        if not _is_moviepilot_tv_type(item.get("type")):
            continue
        sid = item.get("id")
        name = str(item.get("name") or "").strip()
        try:
            sid = int(sid)
        except Exception:
            sid = None
        norm = _normalize_title_for_match(name)
        if not sid or not norm:
            continue
        subscribe_ids_by_norm.setdefault(norm, []).append(sid)

    deleted = 0
    missing = 0
    failed = 0
    deleted_ids = set()
    for title in dedup_titles:
        norm = _normalize_title_for_match(title)
        target_ids = subscribe_ids_by_norm.get(norm) or []
        if not target_ids:
            missing += 1
            continue
        for sub_id in target_ids:
            if sub_id in deleted_ids:
                continue
            deleted_ids.add(sub_id)
            delete_url = f"{base_url}/api/v1/subscribe/{sub_id}"
            try:
                del_resp = requests.delete(delete_url, params=params, timeout=timeout)
            except Exception as e:
                failed += 1
                log_lines.append(f'[{ts}] [WARN] [DRAMA][MP-REMOVE] 删除失败 id={sub_id} title={title} err={e}')
                continue

            del_payload = None
            try:
                del_payload = del_resp.json()
            except Exception:
                del_payload = None

            if del_resp.status_code >= 400:
                failed += 1
                detail = ""
                if isinstance(del_payload, dict):
                    detail = str(del_payload.get("detail") or del_payload.get("message") or "").strip()
                if not detail:
                    detail = (del_resp.text or "").strip()[:200]
                log_lines.append(
                    f'[{ts}] [WARN] [DRAMA][MP-REMOVE] 删除失败 id={sub_id} title={title} HTTP {del_resp.status_code} {detail}'
                )
                continue

            if isinstance(del_payload, dict) and ('success' in del_payload) and (not bool(del_payload.get('success'))):
                failed += 1
                detail = str(del_payload.get("message") or "").strip()
                log_lines.append(
                    f'[{ts}] [WARN] [DRAMA][MP-REMOVE] 删除失败 id={sub_id} title={title} {detail or "success=false"}'
                )
                continue

            deleted += 1

    summary = (
        f'[{ts}] [INFO] [DRAMA][MP-REMOVE] trigger={trigger} removed_input={len(dedup_titles)} '
        f'deleted={deleted} missing={missing} failed={failed}'
    )
    _append_drama_calendar_log([summary] + log_lines[:40])


def _ensure_custom_tv_titles_kept() -> None:
    state = _load_drama_calendar_state()
    source_map = _load_tv_filters_source_map_from_state(state)
    if not source_map:
        return
    custom_titles = []
    for tag, values in source_map.items():
        if not _is_custom_source_tag(tag) or not isinstance(values, list):
            continue
        custom_titles.extend([v for v in values if isinstance(v, str) and v.strip()])
    if not custom_titles:
        return
    data = _load_tv_channel_filters()
    titles, raw_entries, whitelist = _extract_tv_filters_titles(data)
    current_norms = {_normalize_title_for_match(t) for t in titles if _normalize_title_for_match(t)}
    added = False
    for t in custom_titles:
        norm = _normalize_title_for_match(t)
        if not norm or norm in current_norms:
            continue
        titles.append(t)
        current_norms.add(norm)
        added = True
    if not added:
        return
    regex_value = _build_regex_from_titles(titles)
    new_whitelist = list(raw_entries)
    if regex_value:
        new_whitelist.append(regex_value)
    if new_whitelist == whitelist:
        return
    drama = data.get('drama') if isinstance(data, dict) else {}
    if not isinstance(drama, dict):
        drama = {}
    drama['whitelist'] = new_whitelist
    data['drama'] = drama
    _save_tv_channel_filters(data)


def _clear_drama_calendar_state_records(env_path: str, key: str) -> None:
    if not DRAMA_CALENDAR_STATE_FILE or not os.path.exists(DRAMA_CALENDAR_STATE_FILE):
        return
    try:
        with open(DRAMA_CALENDAR_STATE_FILE, 'r', encoding='utf-8') as f:
            state = json.load(f)
        records = state.get('records') if isinstance(state, dict) else None
        if not isinstance(records, list):
            return
        filtered = []
        target_env = os.path.abspath(env_path)
        for rec in records:
            if not isinstance(rec, dict):
                continue
            rec_env = os.path.abspath(str(rec.get('env_path') or ''))
            rec_key = str(rec.get('key') or '')
            if rec_env == target_env and rec_key == key:
                continue
            filtered.append(rec)
        state['records'] = filtered
        source_titles = state.get('source_titles') if isinstance(state, dict) else None
        if isinstance(source_titles, dict):
            env_entry = source_titles.get(target_env)
            if isinstance(env_entry, dict) and key in env_entry:
                env_entry.pop(key, None)
                source_titles[target_env] = env_entry
            state['source_titles'] = source_titles
        with open(DRAMA_CALENDAR_STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _clear_drama_calendar_env_values(drama_cfg: dict):
    env_files_list = _parse_env_files(drama_cfg.get('env_files', ''))
    if not env_files_list:
        return False, [], ['请先在追剧日历配置中填写至少一个 .env 路径。']

    env_keys = _parse_env_keys(str(drama_cfg.get('env_key') or 'DRAMA_CALENDAR_REGEX')) or ['DRAMA_CALENDAR_REGEX']
    success_paths = []
    errors = []

    for env_path in env_files_list:
        abs_env_path = os.path.abspath(env_path)
        try:
            original = ''
            env_exists = os.path.exists(abs_env_path)
            if env_exists:
                with open(abs_env_path, 'r', encoding='utf-8') as f:
                    original = f.read()
            updated = original
            for env_key in env_keys:
                updated = _update_env_key_value(updated, env_key, '')

            os.makedirs(os.path.dirname(abs_env_path) or '.', exist_ok=True)
            if env_exists:
                emergency_backup = f"{abs_env_path}.autosnap_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
                shutil.copy2(abs_env_path, emergency_backup)
            if env_exists and bool(drama_cfg.get('backup_before_write', False)):
                _make_env_backup_if_needed(abs_env_path)
            with open(abs_env_path, 'w', encoding='utf-8') as f:
                f.write(updated)
            for env_key in env_keys:
                _clear_drama_calendar_state_records(abs_env_path, env_key)
            success_paths.append(abs_env_path)
        except Exception as e:
            errors.append(f'{abs_env_path}: {e}')

    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    keys_label = ",".join(env_keys)
    log_lines = [
        f'[{ts}] [INFO] [DRAMA] 清空环境变量 key={keys_label} success={len(success_paths)} errors={len(errors)}',
    ]
    for path in success_paths[:20]:
        log_lines.append(f'[{ts}] [INFO] [DRAMA][CLEAR] {path}')
    for item in errors[:20]:
        log_lines.append(f'[{ts}] [ERROR] [DRAMA][CLEAR] {item}')
    _append_drama_calendar_log(log_lines)
    return len(errors) == 0, success_paths, errors


def _clear_drama_calendar_tv_filters():
    tv_path = TV_CHANNEL_FILTERS_FILE
    errors = []
    if not os.path.exists(tv_path):
        errors.append(f"未找到 {tv_path}")
        return False, [], errors
    try:
        with open(tv_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except Exception as e:
        return False, [], [f"读取失败: {e}"]

    drama = data.get('drama') if isinstance(data.get('drama'), dict) else {}
    if not isinstance(drama, dict):
        drama = {}
    existing_titles, _raw_entries, _whitelist = _extract_tv_filters_titles(data)
    drama['whitelist'] = []
    data['drama'] = drama

    try:
        with open(tv_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        return False, [], [f"写入失败: {e}"]

    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    _append_drama_calendar_log([
        f'[{ts}] [INFO] [DRAMA] 已清空 tvchannel_filters.json 的 drama 白名单',
    ])
    try:
        config = load_config()
        _sync_removed_titles_to_moviepilot(
            existing_titles,
            config.get('drama_calendar', {}) if isinstance(config, dict) else {},
            trigger='clear',
        )
    except Exception:
        pass
    return True, [tv_path], []


def _estimate_drama_run_timeout(drama_cfg: dict) -> int:
    sources = _normalize_drama_sources(drama_cfg.get('source'))
    source_count = 7 if 'all' in sources else len(sources)
    finish_mode = str(drama_cfg.get('finish_detect_mode') or 'hybrid').strip().lower()
    has_tmdb_key = bool((drama_cfg.get('tmdb_api_key') or os.environ.get('TMDB_API_KEY') or '').strip())
    remove_finished_days = int(drama_cfg.get('remove_finished_after_days', -1) or -1)
    remove_movie_days = int(drama_cfg.get('remove_movie_premiere_after_days', 365) if drama_cfg.get('remove_movie_premiere_after_days', 365) is not None else 365)

    timeout_seconds = 180
    if source_count >= 3:
        timeout_seconds = max(timeout_seconds, 300)
    if source_count >= 5 or 'all' in sources:
        timeout_seconds = max(timeout_seconds, 600)
    if has_tmdb_key and finish_mode in ('tmdb', 'hybrid') and remove_finished_days >= 0:
        timeout_seconds = max(timeout_seconds, 420 if source_count < 5 else 600)
    if has_tmdb_key and remove_movie_days >= 0 and ('maoyan' in sources or 'all' in sources):
        timeout_seconds = max(timeout_seconds, 420 if source_count < 5 else 600)
    return timeout_seconds


def _decode_subprocess_output(raw: bytes) -> str:
    data = raw or b''
    for encoding in ('utf-8', 'utf-8-sig', 'gb18030'):
        try:
            return data.decode(encoding)
        except Exception:
            continue
    return data.decode('utf-8', errors='replace')


def _select_drama_log_lines(lines, *, max_lines: int = 120):
    cleaned = [str(ln).strip() for ln in (lines or []) if str(ln).strip()]
    if len(cleaned) <= max_lines:
        return cleaned

    noisy_markers = (
        'TMDB 缓存命中',
        'TMDB 发起请求',
        'TMDB 电影缓存命中',
        'TMDB 电影发起请求',
    )
    important_markers = (
        '[INFO] 数据源:',
        '[INFO] 来源链接:',
        '[INFO] 提取剧名数:',
        '[INFO] 已移除完结剧:',
        '[INFO] 已移除超期电影:',
        '[INFO] TMDB 补充判定为完结:',
        '[INFO] 已跳过历史已监控剧名:',
        '[INFO] 生成正则:',
        '[INFO] 本次无新增剧名可写入',
        '[OK] 已写入',
        '[DRY-RUN] 将更新',
        '[WARN] 未提取到任何剧名',
        '[INFO] 猫眼提取前N:',
        '[INFO] 豆瓣前N:',
        '[INFO] 豆瓣日韩前N:',
        '[INFO] 豆瓣国产剧前N:',
        '[INFO] 豆瓣综艺前N:',
        '[INFO] 豆瓣动漫前N:',
        '[INFO] 完结判定模式:',
        '[INFO] 完结移除天数:',
        '[INFO] 电影首映剔除阈值:',
    )

    selected_idx = set()

    for idx, line in enumerate(cleaned):
        if any(marker in line for marker in important_markers):
            selected_idx.add(idx)
            for follow_idx in range(idx + 1, min(len(cleaned), idx + 6)):
                if cleaned[follow_idx].lstrip().startswith('- '):
                    selected_idx.add(follow_idx)
                else:
                    break

    non_noisy_idx = [idx for idx, line in enumerate(cleaned) if not any(marker in line for marker in noisy_markers)]
    for idx in non_noisy_idx[:20]:
        selected_idx.add(idx)
    for idx in non_noisy_idx[-40:]:
        selected_idx.add(idx)

    ordered = [cleaned[idx] for idx in sorted(selected_idx)]
    if len(ordered) > max_lines:
        return ordered[:max_lines]
    return ordered


def _summarize_drama_output_lines(lines, *, prefer_write: bool = False, max_parts: int = 4) -> str:
    cleaned = [str(ln).strip() for ln in (lines or []) if str(ln).strip()]
    if not cleaned:
        return ''

    priority_markers = [
        '[OK] 已写入',
        '[INFO] 提取剧名数:',
        '[INFO] 已移除完结剧:',
        '[INFO] 已移除超期电影:',
        '[INFO] TMDB 补充判定为完结:',
        '[INFO] 已跳过历史已监控剧名:',
        '[INFO] 本次无新增剧名可写入',
        '[WARN] 未提取到任何剧名',
        '[INFO] 数据源:',
        '[INFO] 来源链接:',
    ]
    if prefer_write:
        priority_markers = ['[OK] 已写入', '[INFO] 本次无新增剧名可写入'] + [m for m in priority_markers if m not in ('[OK] 已写入', '[INFO] 本次无新增剧名可写入')]

    picked: List[str] = []
    seen: Set[str] = set()
    for marker in priority_markers:
        for line in cleaned:
            if marker in line and line not in seen:
                picked.append(line)
                seen.add(line)
                break
        if len(picked) >= max_parts:
            break

    if len(picked) < max_parts:
        noisy_markers = (
            'TMDB 缓存命中',
            'TMDB 发起请求',
            'TMDB 电影缓存命中',
            'TMDB 电影发起请求',
        )
        for line in cleaned:
            if line in seen:
                continue
            if any(marker in line for marker in noisy_markers):
                continue
            picked.append(line)
            seen.add(line)
            if len(picked) >= max_parts:
                break

    return ' | '.join(picked[:max_parts]).strip()


def _extract_drama_count(lines, marker: str) -> int:
    for line in (lines or []):
        if marker not in str(line):
            continue
        m = re.search(r':\s*(\d+)', str(line))
        if m:
            try:
                return int(m.group(1))
            except Exception:
                return 0
    return 0


def _build_drama_summary_items(output_lines, err_lines, *, ok: bool, dry_run: bool) -> dict:
    lines = [str(ln).strip() for ln in (output_lines or []) if str(ln).strip()]
    errs = [str(ln).strip() for ln in (err_lines or []) if str(ln).strip()]

    extracted = _extract_drama_count(lines, '[INFO] 提取剧名数:')
    removed_finished = _extract_drama_count(lines, '[INFO] 已移除完结剧:')
    removed_movies = _extract_drama_count(lines, '[INFO] 已移除超期电影:')
    skipped_existing = _extract_drama_count(lines, '[INFO] 已跳过历史已监控剧名:')

    if ok:
        if any('[OK] 已写入' in line for line in lines):
            env_write_count = sum(1 for line in lines if '[OK] 已写入' in line)
            result_text = f'已写入 {env_write_count} 个 .env'
        elif any('本次无新增剧名可写入' in line for line in lines):
            result_text = '无新增，已跳过写入'
        elif dry_run and any('[DRY-RUN] 将更新' in line for line in lines):
            preview_count = sum(1 for line in lines if '[DRY-RUN] 将更新' in line)
            result_text = f'预览 {preview_count} 个 .env'
        else:
            result_text = '执行成功'
    else:
        result_text = _summarize_drama_output_lines(errs or lines, prefer_write=not dry_run, max_parts=2) or '执行失败'

    removed_parts = []
    if removed_finished:
        removed_parts.append(f'完结 {removed_finished}')
    if removed_movies:
        removed_parts.append(f'电影 {removed_movies}')
    if skipped_existing:
        removed_parts.append(f'历史 {skipped_existing}')
    removed_text = ' / '.join(removed_parts) if removed_parts else '无'

    return {
        'extract': (str(extracted) if extracted else '0'),
        'removed': removed_text,
        'result': result_text,
    }


def _append_drama_calendar_log(lines):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(DRAMA_CALENDAR_LOG_FILE, 'a', encoding='utf-8') as f:
            for line in (lines or []):
                f.write(str(line).rstrip('\n') + '\n')
    except Exception:
        pass


def _reset_drama_calendar_log():
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(DRAMA_CALENDAR_LOG_FILE, 'w', encoding='utf-8') as f:
            f.write('')
    except Exception:
        pass


def _prune_tv_filters_finished_titles(drama_cfg: dict, trigger: str = 'scheduler', dry_run: bool = False) -> dict:
    result = {
        "removed": 0,
        "before": 0,
        "after": 0,
        "status": "skipped",
        "message": "",
        "items": [],
    }

    try:
        remove_days = int(drama_cfg.get('remove_finished_after_days', -1) or -1)
    except Exception:
        remove_days = -1
    if remove_days < 0:
        result["message"] = "remove_finished_after_days disabled"
        return result

    finish_mode = str(drama_cfg.get('finish_detect_mode') or 'hybrid').strip().lower()
    if finish_mode not in ('tmdb', 'hybrid'):
        result["message"] = "finish_detect_mode not tmdb/hybrid"
        return result

    tmdb_api_key = (drama_cfg.get('tmdb_api_key') or os.environ.get('TMDB_API_KEY') or '').strip()
    if not tmdb_api_key:
        result["message"] = "tmdb api key missing"
        return result

    data = _load_tv_channel_filters()
    drama = data.get('drama') if isinstance(data, dict) else {}
    if not isinstance(drama, dict):
        drama = {}
    whitelist = drama.get('whitelist') if isinstance(drama, dict) else []
    if not isinstance(whitelist, list):
        whitelist = []

    titles = []
    raw_entries = []
    for entry in whitelist:
        if not isinstance(entry, str):
            continue
        extracted = _extract_titles_from_regex_value(entry)
        if extracted:
            titles.extend(extracted)
        else:
            raw_entries.append(entry)

    seen_norm = set()
    unique_titles = []
    for title in titles:
        norm = _normalize_title_for_match(title)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        unique_titles.append(title)

    if not unique_titles:
        result["message"] = "no titles"
        return result

    result["before"] = len(unique_titles)

    try:
        from scripts import update_drama_calendar_env as drama_env
    except Exception as e:
        result["message"] = f"import_failed: {e}"
        return result

    tmdb_language = (drama_cfg.get('tmdb_language') or 'zh-CN').strip() or 'zh-CN'
    tmdb_region = (drama_cfg.get('tmdb_region') or 'CN').strip() or 'CN'
    try:
        tmdb_year_tolerance = max(0, int(drama_cfg.get('tmdb_year_tolerance', 2) or 2))
    except Exception:
        tmdb_year_tolerance = 2
    try:
        tmdb_min_score = max(1, int(drama_cfg.get('tmdb_min_score', 70) or 70))
    except Exception:
        tmdb_min_score = 70

    tmdb_cache_file = getattr(drama_env, 'DEFAULT_TMDB_CACHE_FILE', os.path.join(CONFIG_DIR, 'tmdb_tv_status_cache.json'))
    tmdb_cache = drama_env._load_tmdb_cache(tmdb_cache_file)
    tmdb_marked = []
    kept, removed, cache_dirty = drama_env._remove_finished_titles_by_tmdb(
        unique_titles,
        remove_days=remove_days,
        tmdb_enabled=True,
        finish_detect_mode=finish_mode,
        tmdb_api_key=tmdb_api_key,
        tmdb_language=tmdb_language,
        tmdb_region=tmdb_region,
        tmdb_timeout=15,
        tmdb_cache=tmdb_cache,
        tmdb_cache_ttl_hours=24,
        tmdb_year_tolerance=tmdb_year_tolerance,
        tmdb_min_score=tmdb_min_score,
        tmdb_marked_finished_titles=tmdb_marked,
        tmdb_max_workers=getattr(drama_env, 'TMDB_MAX_WORKERS_DEFAULT', 6),
    )

    if cache_dirty and not dry_run:
        try:
            drama_env._save_tmdb_cache(tmdb_cache_file, tmdb_cache)
        except Exception:
            pass

    result["after"] = len(kept)
    result["removed"] = len(removed)
    if removed:
        result["items"] = [{"title": title, "days": days} for title, days in removed[:50]]
    if not removed:
        result["status"] = "no_change"
        return result

    if dry_run:
        result["status"] = "preview"
        return result

    regex_value = _build_regex_from_titles(kept)
    new_whitelist = list(raw_entries)
    if regex_value:
        new_whitelist.append(regex_value)

    if new_whitelist == whitelist:
        result["status"] = "no_change"
        return result

    drama['whitelist'] = new_whitelist
    data['drama'] = drama
    if not _save_tv_channel_filters(data):
        result["status"] = "error"
        result["message"] = "save_failed"
        return result

    removed_norms = set()
    for title, _days in removed:
        norm = _normalize_title_for_match(title)
        if norm:
            removed_norms.add(norm)

    if removed_norms:
        state = _load_drama_calendar_state()
        source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
        if not isinstance(source_titles_state, dict):
            source_titles_state = {}
        tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
        env_entry = source_titles_state.get(tv_abs)
        if isinstance(env_entry, dict):
            key_entry = env_entry.get(TV_FILTERS_STATE_KEY)
            if isinstance(key_entry, dict):
                updated_map = {}
                for tag, items in key_entry.items():
                    if not isinstance(items, list):
                        continue
                    filtered = []
                    for title in items:
                        norm = _normalize_title_for_match(title)
                        if norm and norm in removed_norms:
                            continue
                        filtered.append(title)
                    updated_map[tag] = filtered
                env_entry[TV_FILTERS_STATE_KEY] = updated_map
                source_titles_state[tv_abs] = env_entry
                state['source_titles'] = source_titles_state
                _save_drama_calendar_state(state)

    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    log_lines = [
        f'[{ts}] [INFO] [DRAMA][AUTO-PRUNE] 完结清理 {len(removed)} 项 trigger={trigger}',
    ]
    for title, days in removed[:20]:
        log_lines.append(f'[{ts}] [INFO] [DRAMA][AUTO-PRUNE] - {title} (完结已 {days} 天)')
    _append_drama_calendar_log(log_lines)
    try:
        removed_titles = [title for title, _days in removed]
        _sync_removed_titles_to_moviepilot(removed_titles, drama_cfg, trigger=f'prune:{trigger}')
    except Exception:
        pass

    result["status"] = "updated"
    return result


def _read_drama_calendar_log_lines(max_lines: int = 2000, max_bytes: int = LOG_TAIL_MAX_BYTES):
    try:
        if not os.path.exists(DRAMA_CALENDAR_LOG_FILE):
            return []
        lines = _tail_file_lines(DRAMA_CALENDAR_LOG_FILE, max_lines=max_lines, max_bytes=max_bytes)
        return lines
    except Exception:
        return []


def _drama_calendar_log_cache_key(max_lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_MAX_BYTES) -> str:
    try:
        st = os.stat(DRAMA_CALENDAR_LOG_FILE)
        return f"{int(st.st_mtime)}:{st.st_size}:{max_lines}:{max_bytes}"
    except Exception:
        return f"missing:{max_lines}:{max_bytes}"


def _run_drama_calendar_update(drama_cfg: dict, dry_run: bool = True, trigger: str = 'manual'):
    if not os.path.exists(DRAMA_CALENDAR_SCRIPT):
        return False, "", f"脚本不存在: {DRAMA_CALENDAR_SCRIPT}"

    env_files_list = _parse_env_files(drama_cfg.get('env_files', ''))

    if not _DRAMA_RUN_LOCK.acquire(blocking=False):
        ts = time.strftime('%Y-%m-%d %H:%M:%S')
        _append_drama_calendar_log([
            f'[{ts}] [WARN] [DRAMA] 忽略执行，已有任务运行中 trigger={trigger}',
        ])
        return False, '', DRAMA_RUN_BUSY_MESSAGE

    _reset_drama_calendar_log()
    calendar_blacklist_keywords = _compose_calendar_blacklist_keywords(
        drama_cfg.get('calendar_blacklist_keywords') or '',
        exclude_short_drama=bool(drama_cfg.get('exclude_short_drama', True)),
    )

    cmd = [
        sys.executable,
        DRAMA_CALENDAR_SCRIPT,
        '--source', _drama_sources_csv(drama_cfg.get('source')),
        '--home-url', (drama_cfg.get('home_url') or 'https://blog.922928.de/').strip(),
        '--calendar-whitelist-keywords', (drama_cfg.get('calendar_whitelist_keywords') or '').strip(),
        '--calendar-blacklist-keywords', calendar_blacklist_keywords,
        '--maoyan-url', (drama_cfg.get('maoyan_url') or 'https://piaofang.maoyan.com/box-office?ver=normal').strip(),
        '--maoyan-top-n', str(int(drama_cfg.get('maoyan_top_n', 0) or 0)),
        '--maoyan-web-heat-url', (drama_cfg.get('maoyan_web_heat_url') or 'https://piaofang.maoyan.com/web-heat').strip(),
        '--maoyan-web-heat-top-n', str(int(drama_cfg.get('maoyan_web_heat_top_n', 0) or 0)),
        '--maoyan-whitelist-keywords', (drama_cfg.get('maoyan_whitelist_keywords') or '').strip(),
        '--maoyan-blacklist-keywords', (drama_cfg.get('maoyan_blacklist_keywords') or '').strip(),
        '--maoyan-web-movie-url', (drama_cfg.get('maoyan_web_movie_url') or 'https://piaofang.maoyan.com/web-heat#4').strip(),
        '--maoyan-web-movie-top-n', str(int(drama_cfg.get('maoyan_web_movie_top_n', 0) or 0)),
        '--maoyan-web-movie-whitelist-keywords', (drama_cfg.get('maoyan_web_movie_whitelist_keywords') or '').strip(),
        '--maoyan-web-movie-blacklist-keywords', (drama_cfg.get('maoyan_web_movie_blacklist_keywords') or '').strip(),
        '--douban-url', _normalize_douban_collection_url(
            str(drama_cfg.get('douban_url') or ''),
            fallback_url='https://m.douban.com/subject_collection/tv_american',
        ),
        '--douban-top-n', str(int(drama_cfg.get('douban_top_n', 0) or 0)),
        '--douban-asia-top-n', str(int(drama_cfg.get('douban_asia_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-domestic-top-n', str(int(drama_cfg.get('douban_domestic_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-variety-top-n', str(int(drama_cfg.get('douban_variety_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-animation-top-n', str(int(drama_cfg.get('douban_animation_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-whitelist-keywords', (drama_cfg.get('douban_whitelist_keywords') or '').strip(),
        '--douban-blacklist-keywords', (drama_cfg.get('douban_blacklist_keywords') or '').strip(),
        '--douban-asia-whitelist-keywords', (drama_cfg.get('douban_asia_whitelist_keywords') or '').strip(),
        '--douban-asia-blacklist-keywords', (drama_cfg.get('douban_asia_blacklist_keywords') or '').strip(),
        '--douban-domestic-whitelist-keywords', (drama_cfg.get('douban_domestic_whitelist_keywords') or '').strip(),
        '--douban-domestic-blacklist-keywords', (drama_cfg.get('douban_domestic_blacklist_keywords') or '').strip(),
        '--douban-variety-whitelist-keywords', (drama_cfg.get('douban_variety_whitelist_keywords') or '').strip(),
        '--douban-variety-blacklist-keywords', (drama_cfg.get('douban_variety_blacklist_keywords') or '').strip(),
        '--douban-animation-whitelist-keywords', (drama_cfg.get('douban_animation_whitelist_keywords') or '').strip(),
        '--douban-animation-blacklist-keywords', (drama_cfg.get('douban_animation_blacklist_keywords') or '').strip(),
        '--remove-movie-premiere-after-days', str(int(drama_cfg.get('remove_movie_premiere_after_days', 365) if drama_cfg.get('remove_movie_premiere_after_days', 365) is not None else 365)),
        '--remove-web-movie-after-days', str(int(drama_cfg.get('remove_web_movie_after_days', -1) if drama_cfg.get('remove_web_movie_after_days', -1) is not None else -1)),
        '--remove-finished-after-days', str(int(drama_cfg.get('remove_finished_after_days', -1) if drama_cfg.get('remove_finished_after_days', -1) is not None else -1)),
        '--finish-detect-mode', (drama_cfg.get('finish_detect_mode') or 'hybrid').strip(),
        '--line-keywords', (drama_cfg.get('line_keywords') or '上线,开播').strip(),
        '--title-alias-map', (drama_cfg.get('title_alias_map') or '').strip(),
        '--env-files', ','.join(env_files_list),
        '--env-key', (drama_cfg.get('env_key') or 'DRAMA_CALENDAR_REGEX').strip(),
        '--tv-filters-file', TV_CHANNEL_FILTERS_FILE,
        '--managed-scope', ('source' if bool(drama_cfg.get('managed_scope_source_only', True)) else 'key'),
    ]

    tmdb_api_key = (drama_cfg.get('tmdb_api_key') or os.environ.get('TMDB_API_KEY') or '').strip()
    if tmdb_api_key:
        cmd.extend(['--tmdb-api-key', tmdb_api_key])
    tmdb_language = (drama_cfg.get('tmdb_language') or 'zh-CN').strip() or 'zh-CN'
    tmdb_region = (drama_cfg.get('tmdb_region') or 'CN').strip() or 'CN'
    try:
        tmdb_year_tolerance = max(0, int(drama_cfg.get('tmdb_year_tolerance', 2) or 2))
    except Exception:
        tmdb_year_tolerance = 2
    try:
        tmdb_min_score = max(1, int(drama_cfg.get('tmdb_min_score', 70) or 70))
    except Exception:
        tmdb_min_score = 70
    cmd.extend(['--tmdb-language', tmdb_language, '--tmdb-region', tmdb_region])
    cmd.extend(['--tmdb-year-tolerance', str(tmdb_year_tolerance), '--tmdb-min-score', str(tmdb_min_score)])

    moviepilot_sync_cfg = drama_cfg.get('moviepilot_sync') if isinstance(drama_cfg.get('moviepilot_sync'), dict) else {}
    moviepilot_enabled = bool(moviepilot_sync_cfg.get('enabled', False))
    moviepilot_base_url = (
        moviepilot_sync_cfg.get('base_url')
        or os.environ.get('MOVIEPILOT_BASE_URL')
        or ''
    ).strip()
    moviepilot_api_token = (
        moviepilot_sync_cfg.get('api_token')
        or os.environ.get('MOVIEPILOT_API_TOKEN')
        or ''
    ).strip()
    try:
        moviepilot_timeout = max(3, min(120, int(moviepilot_sync_cfg.get('timeout_seconds', 15) or 15)))
    except Exception:
        moviepilot_timeout = 15

    if moviepilot_enabled:
        cmd.append('--moviepilot-sync')
        if moviepilot_base_url:
            cmd.extend(['--moviepilot-url', moviepilot_base_url])
        if moviepilot_api_token:
            cmd.extend(['--moviepilot-token', moviepilot_api_token])
        cmd.extend(['--moviepilot-timeout', str(moviepilot_timeout)])

    post_url = (drama_cfg.get('post_url') or '').strip()
    if post_url:
        cmd.extend(['--post-url', post_url])
    if bool(drama_cfg.get('include_maoyan_web_heat', True)):
        cmd.append('--include-maoyan-web-heat')
    if (not dry_run) and bool(drama_cfg.get('backup_before_write', False)):
        cmd.append('--backup')
    if bool(drama_cfg.get('append_to_whitelist', True)):
        cmd.append('--append')
    if dry_run:
        cmd.append('--dry-run')

    started_at = time.strftime('%Y-%m-%d %H:%M:%S')
    source = _drama_sources_csv(drama_cfg.get('source'))
    run_label = '预览' if dry_run else '写入'
    _append_drama_calendar_log([
        f"[{started_at}] [INFO] [DRAMA] 开始执行 ({run_label}) trigger={trigger} source={source} tv_filters={os.path.basename(TV_CHANNEL_FILTERS_FILE)}",
    ])

    try:
        timeout_seconds = _estimate_drama_run_timeout(drama_cfg)
        proc = subprocess.run(
            cmd,
            cwd=ROOT_DIR,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            env=_build_tmdb_proxy_env(),
        )
        finished_at = time.strftime('%Y-%m-%d %H:%M:%S')
        level = 'INFO' if proc.returncode == 0 else 'ERROR'
        summary = f"[{finished_at}] [{level}] [DRAMA] 执行结束 exit={proc.returncode} trigger={trigger} mode={run_label}"
        log_lines = [summary]
        stdout_text = _decode_subprocess_output(proc.stdout)
        stderr_text = _decode_subprocess_output(proc.stderr)
        out_lines = [ln for ln in (stdout_text or '').splitlines() if ln.strip()]
        err_lines = [ln for ln in (stderr_text or '').splitlines() if ln.strip()]
        for ln in _select_drama_log_lines(out_lines, max_lines=120):
            log_lines.append(f"[{finished_at}] [INFO] [DRAMA][OUT] {ln}")
        for ln in err_lines[:120]:
            log_lines.append(f"[{finished_at}] [ERROR] [DRAMA][ERR] {ln}")
        _append_drama_calendar_log(log_lines)
        if proc.returncode == 0 and not dry_run:
            try:
                _ensure_custom_tv_titles_kept()
            except Exception:
                pass
        return proc.returncode == 0, stdout_text, stderr_text
    except subprocess.TimeoutExpired:
        ts = time.strftime('%Y-%m-%d %H:%M:%S')
        _append_drama_calendar_log([
            f"[{ts}] [ERROR] [DRAMA] 执行超时 ({timeout_seconds}s) trigger={trigger} mode={run_label}",
        ])
        return False, '', f'执行超时（{timeout_seconds}秒），请检查网络连通性后重试。'
    except Exception as e:
        ts = time.strftime('%Y-%m-%d %H:%M:%S')
        _append_drama_calendar_log([
            f"[{ts}] [ERROR] [DRAMA] 执行异常 trigger={trigger} mode={run_label}: {e}",
        ])
        return False, '', f'执行异常: {e}'
    finally:
        _DRAMA_RUN_LOCK.release()


def _run_drama_calendar_source_map(drama_cfg: dict) -> tuple:
    if not os.path.exists(DRAMA_CALENDAR_SCRIPT):
        return False, {}, f"脚本不存在: {DRAMA_CALENDAR_SCRIPT}"

    env_files_list = _parse_env_files(drama_cfg.get('env_files', ''))
    dump_path = os.path.join('/tmp', f"drama_source_map_{uuid.uuid4().hex}.json")
    calendar_blacklist_keywords = _compose_calendar_blacklist_keywords(
        drama_cfg.get('calendar_blacklist_keywords') or '',
        exclude_short_drama=bool(drama_cfg.get('exclude_short_drama', True)),
    )
    cmd = [
        sys.executable,
        DRAMA_CALENDAR_SCRIPT,
        '--source', _drama_sources_csv(drama_cfg.get('source')),
        '--home-url', (drama_cfg.get('home_url') or 'https://blog.922928.de/').strip(),
        '--calendar-whitelist-keywords', (drama_cfg.get('calendar_whitelist_keywords') or '').strip(),
        '--calendar-blacklist-keywords', calendar_blacklist_keywords,
        '--maoyan-url', (drama_cfg.get('maoyan_url') or 'https://piaofang.maoyan.com/box-office?ver=normal').strip(),
        '--maoyan-top-n', str(int(drama_cfg.get('maoyan_top_n', 0) or 0)),
        '--maoyan-web-heat-url', (drama_cfg.get('maoyan_web_heat_url') or 'https://piaofang.maoyan.com/web-heat').strip(),
        '--maoyan-web-heat-top-n', str(int(drama_cfg.get('maoyan_web_heat_top_n', 0) or 0)),
        '--maoyan-whitelist-keywords', (drama_cfg.get('maoyan_whitelist_keywords') or '').strip(),
        '--maoyan-blacklist-keywords', (drama_cfg.get('maoyan_blacklist_keywords') or '').strip(),
        '--maoyan-web-movie-url', (drama_cfg.get('maoyan_web_movie_url') or 'https://piaofang.maoyan.com/web-heat#4').strip(),
        '--maoyan-web-movie-top-n', str(int(drama_cfg.get('maoyan_web_movie_top_n', 0) or 0)),
        '--maoyan-web-movie-whitelist-keywords', (drama_cfg.get('maoyan_web_movie_whitelist_keywords') or '').strip(),
        '--maoyan-web-movie-blacklist-keywords', (drama_cfg.get('maoyan_web_movie_blacklist_keywords') or '').strip(),
        '--douban-url', _normalize_douban_collection_url(
            str(drama_cfg.get('douban_url') or ''),
            fallback_url='https://m.douban.com/subject_collection/tv_american',
        ),
        '--douban-top-n', str(int(drama_cfg.get('douban_top_n', 0) or 0)),
        '--douban-asia-top-n', str(int(drama_cfg.get('douban_asia_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-domestic-top-n', str(int(drama_cfg.get('douban_domestic_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-variety-top-n', str(int(drama_cfg.get('douban_variety_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-animation-top-n', str(int(drama_cfg.get('douban_animation_top_n', drama_cfg.get('douban_top_n', 0)) or 0)),
        '--douban-whitelist-keywords', (drama_cfg.get('douban_whitelist_keywords') or '').strip(),
        '--douban-blacklist-keywords', (drama_cfg.get('douban_blacklist_keywords') or '').strip(),
        '--douban-asia-whitelist-keywords', (drama_cfg.get('douban_asia_whitelist_keywords') or '').strip(),
        '--douban-asia-blacklist-keywords', (drama_cfg.get('douban_asia_blacklist_keywords') or '').strip(),
        '--douban-domestic-whitelist-keywords', (drama_cfg.get('douban_domestic_whitelist_keywords') or '').strip(),
        '--douban-domestic-blacklist-keywords', (drama_cfg.get('douban_domestic_blacklist_keywords') or '').strip(),
        '--douban-variety-whitelist-keywords', (drama_cfg.get('douban_variety_whitelist_keywords') or '').strip(),
        '--douban-variety-blacklist-keywords', (drama_cfg.get('douban_variety_blacklist_keywords') or '').strip(),
        '--douban-animation-whitelist-keywords', (drama_cfg.get('douban_animation_whitelist_keywords') or '').strip(),
        '--douban-animation-blacklist-keywords', (drama_cfg.get('douban_animation_blacklist_keywords') or '').strip(),
        '--remove-movie-premiere-after-days', str(int(drama_cfg.get('remove_movie_premiere_after_days', 365) if drama_cfg.get('remove_movie_premiere_after_days', 365) is not None else 365)),
        '--remove-web-movie-after-days', str(int(drama_cfg.get('remove_web_movie_after_days', -1) if drama_cfg.get('remove_web_movie_after_days', -1) is not None else -1)),
        '--remove-finished-after-days', str(int(drama_cfg.get('remove_finished_after_days', -1) if drama_cfg.get('remove_finished_after_days', -1) is not None else -1)),
        '--finish-detect-mode', (drama_cfg.get('finish_detect_mode') or 'hybrid').strip(),
        '--line-keywords', (drama_cfg.get('line_keywords') or '上线,开播').strip(),
        '--title-alias-map', (drama_cfg.get('title_alias_map') or '').strip(),
        '--env-files', ','.join(env_files_list),
        '--env-key', (drama_cfg.get('env_key') or 'DRAMA_CALENDAR_REGEX').strip(),
        '--tv-filters-file', TV_CHANNEL_FILTERS_FILE,
        '--managed-scope', ('source' if bool(drama_cfg.get('managed_scope_source_only', True)) else 'key'),
        '--dump-source-titles', dump_path,
        '--dry-run',
    ]

    tmdb_api_key = (drama_cfg.get('tmdb_api_key') or os.environ.get('TMDB_API_KEY') or '').strip()
    if tmdb_api_key:
        cmd.extend(['--tmdb-api-key', tmdb_api_key])
    tmdb_language = (drama_cfg.get('tmdb_language') or 'zh-CN').strip() or 'zh-CN'
    tmdb_region = (drama_cfg.get('tmdb_region') or 'CN').strip() or 'CN'
    try:
        tmdb_year_tolerance = max(0, int(drama_cfg.get('tmdb_year_tolerance', 2) or 2))
    except Exception:
        tmdb_year_tolerance = 2
    try:
        tmdb_min_score = max(1, int(drama_cfg.get('tmdb_min_score', 70) or 70))
    except Exception:
        tmdb_min_score = 70
    cmd.extend(['--tmdb-language', tmdb_language, '--tmdb-region', tmdb_region])
    cmd.extend(['--tmdb-year-tolerance', str(tmdb_year_tolerance), '--tmdb-min-score', str(tmdb_min_score)])

    post_url = (drama_cfg.get('post_url') or '').strip()
    if post_url:
        cmd.extend(['--post-url', post_url])
    if bool(drama_cfg.get('include_maoyan_web_heat', True)):
        cmd.append('--include-maoyan-web-heat')
    if bool(drama_cfg.get('append_to_whitelist', True)):
        cmd.append('--append')

    try:
        timeout_seconds = _estimate_drama_run_timeout(drama_cfg)
        proc = subprocess.run(
            cmd,
            cwd=ROOT_DIR,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
            env=_build_tmdb_proxy_env(),
        )
        stdout_text = _decode_subprocess_output(proc.stdout)
        stderr_text = _decode_subprocess_output(proc.stderr)
        if proc.returncode != 0:
            err_summary = (stderr_text or stdout_text or '').strip() or f'执行失败 (exit={proc.returncode})'
            return False, {}, err_summary
        if not os.path.exists(dump_path):
            return False, {}, '未生成来源映射文件，请重试。'
        try:
            with open(dump_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return False, {}, '来源映射格式错误。'
            return True, data, ''
        finally:
            try:
                os.remove(dump_path)
            except Exception:
                pass
    except subprocess.TimeoutExpired:
        return False, {}, '执行超时，请检查网络连通性后重试。'
    except Exception as e:
        return False, {}, f'执行异常: {e}'


_DRAMA_SCHEDULER_STOP_EVENT = threading.Event()
_DRAMA_SCHEDULER_THREAD = None
_DRAMA_SCHEDULER_LOCK = threading.Lock()
_DRAMA_RUN_LOCK = threading.Lock()
_EMBY_GAP_FILL_SCHEDULER_STOP_EVENT = threading.Event()
_EMBY_GAP_FILL_SCHEDULER_THREAD = None
_EMBY_GAP_FILL_SCHEDULER_LOCK = threading.Lock()
_EMBY_GAP_FILL_RUN_LOCK = threading.Lock()
_EMBY_GAP_FILL_STATE_LOCK = threading.Lock()
_HDHIVE_COOKIE_MONITOR_STOP_EVENT = threading.Event()
_HDHIVE_COOKIE_MONITOR_THREAD = None
_HDHIVE_COOKIE_MONITOR_LOCK = threading.Lock()
_HDHIVE_COOKIE_MONITOR_STATE = {
    "enabled": False,
    "last_check_at": "",
    "last_status": "",
    "last_message": "",
    "last_notified_at": "",
}
_HDHIVE_CHECKIN_ENDPOINT_404_MESSAGE = "签到接口返回 404，站点接口可能已改版"
_HDHIVE_CHECKIN_ACTION_ID_DEFAULT = "409539c7faa0ad25d3e3e8c21465c10661896ca5a2"
_HDHIVE_CHECKIN_ACTION_ID = _HDHIVE_CHECKIN_ACTION_ID_DEFAULT
_HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS = 0.0
_HDHIVE_CHECKIN_ACTION_REFRESH_TTL_SECONDS = 6 * 60 * 60
_HDHIVE_LOGIN_ACTION_ID = ""
_HDHIVE_LOGIN_ACTION_LAST_REFRESH_TS = 0.0
_HDHIVE_LOGIN_ACTION_REFRESH_TTL_SECONDS = 6 * 60 * 60
_HDHIVE_HOME_ROUTER_STATE_JSON = "[]"
_HDHIVE_HOME_ROUTER_STATE_LAST_REFRESH_TS = 0.0
_HDHIVE_HOME_ROUTER_STATE_TTL_SECONDS = 30 * 60
_HDHIVE_CHECKIN_STOP_EVENT = threading.Event()
_HDHIVE_CHECKIN_THREAD = None
_HDHIVE_CHECKIN_LOCK = threading.Lock()
_HDHIVE_CHECKIN_STATE = {
    "enabled": False,
    "last_status": "",
    "last_message": "",
    "last_checkin_at": "",
    "last_points": "",
    "last_points_at": "",
    "next_run_at": "未启用",
    "last_mode": "",
}
_DRAMA_SCHEDULER_STATE = {
    'enabled': False,
    'running': False,
    'next_run_at': '未启用',
    'last_run_at': '',
    'last_status': '',
    'last_message': '',
    'last_summary': {
        'extract': '',
        'removed': '',
        'result': '',
    },
    'last_prune_items': [],
    'last_prune_count': 0,
    'last_prune_mode': '',
    'last_prune_status': '',
    'last_prune_message': '',
    'last_prune_at': '',
    'schedule_mode': 'interval',
}
_EMBY_GAP_FILL_SCHEDULER_STATE = {
    'enabled': False,
    'running': False,
    'next_run_at': '未启用',
    'last_run_at': '',
    'last_status': '',
    'last_message': '',
    'last_summary': {
        'scanned': '0',
        'missing': '0',
        'submitted': '0',
        'pending': '0',
    },
    'last_missing_items': [],
    'schedule_mode': 'interval',
}


def _format_scheduler_ts(ts: float) -> str:
    if not ts or ts <= 0:
        return ''
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))


def _set_drama_scheduler_state(**kwargs):
    with _DRAMA_SCHEDULER_LOCK:
        _DRAMA_SCHEDULER_STATE.update(kwargs)


def get_drama_scheduler_state() -> dict:
    _ensure_drama_scheduler_started()
    with _DRAMA_SCHEDULER_LOCK:
        return dict(_DRAMA_SCHEDULER_STATE)


def _set_emby_gap_fill_scheduler_state(**kwargs):
    with _EMBY_GAP_FILL_SCHEDULER_LOCK:
        _EMBY_GAP_FILL_SCHEDULER_STATE.update(kwargs)


def get_emby_gap_fill_scheduler_state() -> dict:
    _ensure_emby_gap_fill_scheduler_started()
    with _EMBY_GAP_FILL_SCHEDULER_LOCK:
        return dict(_EMBY_GAP_FILL_SCHEDULER_STATE)


def _set_hdhive_cookie_monitor_state(**kwargs):
    with _HDHIVE_COOKIE_MONITOR_LOCK:
        _HDHIVE_COOKIE_MONITOR_STATE.update(kwargs)


def get_hdhive_cookie_monitor_state() -> dict:
    with _HDHIVE_COOKIE_MONITOR_LOCK:
        return dict(_HDHIVE_COOKIE_MONITOR_STATE)


def _set_hdhive_checkin_state(**kwargs):
    with _HDHIVE_CHECKIN_LOCK:
        _HDHIVE_CHECKIN_STATE.update(kwargs)


def get_hdhive_checkin_state() -> dict:
    with _HDHIVE_CHECKIN_LOCK:
        return dict(_HDHIVE_CHECKIN_STATE)


def _parse_hdhive_checkin_time(raw: str) -> Tuple[int, int]:
    text = (raw or "").strip()
    if not text:
        return 9, 0
    parts = text.split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except Exception:
        return 9, 0
    hour = max(0, min(hour, 23))
    minute = max(0, min(minute, 59))
    return hour, minute


def _format_hdhive_checkin_time(raw: str) -> str:
    hour, minute = _parse_hdhive_checkin_time(raw)
    return f"{hour:02d}:{minute:02d}"


def _decode_hdhive_text(raw: bytes | str) -> str:
    if isinstance(raw, bytes):
        try:
            return raw.decode("utf-8")
        except Exception:
            return raw.decode("utf-8", errors="replace")
    return raw or ""


def _extract_hdhive_next_f_payload_text(html_text: str) -> str:
    if not html_text:
        return ""
    parts = re.findall(r'self\.__next_f\.push\(\[1,"([\s\S]*?)"\]\)', html_text)
    if not parts:
        parts = re.findall(r"__next_f\.push\(\[\d+,\\\"(.*?)\\\"\\]\)", html_text)
    if not parts:
        return ""
    joined = "\n".join(parts)
    try:
        joined = joined.encode("utf-8").decode("unicode_escape")
    except Exception:
        pass
    return joined


def _extract_hdhive_next_router_tree(html_text: str) -> str:
    if not html_text:
        return _HDHIVE_HOME_ROUTER_STATE_JSON
    joined = _extract_hdhive_next_f_payload_text(html_text)
    if not joined:
        return _HDHIVE_HOME_ROUTER_STATE_JSON
    for line in joined.splitlines():
        if not line.startswith("0:"):
            continue
        try:
            data = json.loads(line[2:])
        except Exception:
            continue
        flight = data.get("f") if isinstance(data, dict) else None
        if not (isinstance(flight, list) and flight):
            continue
        first = flight[0]
        if not (isinstance(first, list) and first):
            continue
        tree = first[0]
        return json.dumps(tree, ensure_ascii=False)
    return _HDHIVE_HOME_ROUTER_STATE_JSON


def _extract_hdhive_current_points_from_html(html_text: str) -> Optional[int]:
    if not html_text:
        return None
    candidates = []
    flight_text = _extract_hdhive_next_f_payload_text(html_text)
    if flight_text:
        candidates.append(flight_text)
    candidates.append(html_text)

    patterns = [
        r'"currentUser":\{[\s\S]{0,16000}?"user_meta":\{[\s\S]{0,4000}?"points":\s*(-?\d+)',
        r'"user_meta":\{[\s\S]{0,4000}?"points":\s*(-?\d+)',
        r'"points":\s*(-?\d+)\s*,\s*"signin_days_total"',
    ]
    for text in candidates:
        for pat in patterns:
            match = re.search(pat, text)
            if not match:
                continue
            try:
                return int(match.group(1))
            except Exception:
                continue
    return None


def _extract_hdhive_checkin_action_ids_from_js(js_text: str) -> list[str]:
    if not js_text:
        return []
    patterns = [
        re.compile(
            r'createServerReference(?:\)|)?\s*\(\s*["\']([0-9a-f]{40,})["\'][\s\S]{0,960}?["\']checkIn["\']',
            re.IGNORECASE,
        ),
        re.compile(
            r'createServerReference(?:\)|)?\s*\(\s*["\']([0-9a-f]{40,})["\'][\s\S]{0,960}?["\'](?:checkin|signIn|signin|dailySign|daySign)["\']',
            re.IGNORECASE,
        ),
    ]
    found: list[str] = []
    seen = set()
    for pattern in patterns:
        for match in pattern.finditer(js_text):
            action_id = match.group(1)
            if not action_id or action_id in seen:
                continue
            seen.add(action_id)
            found.append(action_id)
    return found


def _extract_hdhive_checkin_action_id_from_js(js_text: str) -> str:
    action_ids = _extract_hdhive_checkin_action_ids_from_js(js_text)
    return action_ids[0] if action_ids else ""


def _extract_hdhive_login_action_ids_from_js(js_text: str) -> list[str]:
    if not js_text:
        return []
    found: list[str] = []
    seen = set()
    pattern = re.compile(
        r'createServerReference(?:\))?\s*\(\s*["\']([0-9a-f]{40,})["\'](?P<args>[^)]{0,768})\)',
        re.IGNORECASE,
    )
    for match in pattern.finditer(js_text):
        action_id = match.group(1)
        args = match.group("args") or ""
        if not re.search(r'(?:^|,)\s*["\']login["\']\s*$', args):
            continue
        if not action_id or action_id in seen:
            continue
        seen.add(action_id)
        found.append(action_id)
    return found


def _extract_hdhive_login_action_id_from_js(js_text: str) -> str:
    action_ids = _extract_hdhive_login_action_ids_from_js(js_text)
    return action_ids[0] if action_ids else ""


def _extract_hdhive_next_chunk_paths(html_text: str) -> list[str]:
    if not html_text:
        return []
    matches = re.findall(
        r'(?:(?:https?:)?//[^"\']+)?/?(?:_next/)?static/chunks/[^"\'<>\s]+\.js',
        html_text,
    )
    normalized = []
    seen = set()
    for raw in matches:
        value = str(raw or "").strip()
        if not value:
            continue
        if value.startswith("http://") or value.startswith("https://"):
            try:
                from urllib.parse import urlparse
                parsed = urlparse(value)
                value = parsed.path or ""
            except Exception:
                continue
        value = value.replace("\\/", "/")
        if value.startswith("static/chunks/"):
            value = "/_next/" + value
        elif value.startswith("/static/chunks/"):
            value = "/_next" + value
        elif not value.startswith("/_next/static/chunks/"):
            continue
        if value not in seen:
            seen.add(value)
            normalized.append(value)
    return normalized


def _get_hdhive_home_router_state_tree_json(base_url: str, cookie: str = "", force_refresh: bool = False) -> str:
    global _HDHIVE_HOME_ROUTER_STATE_JSON, _HDHIVE_HOME_ROUTER_STATE_LAST_REFRESH_TS
    now = time.time()
    if (
        not force_refresh
        and _HDHIVE_HOME_ROUTER_STATE_JSON
        and _HDHIVE_HOME_ROUTER_STATE_JSON != "[]"
        and (now - _HDHIVE_HOME_ROUTER_STATE_LAST_REFRESH_TS) < _HDHIVE_HOME_ROUTER_STATE_TTL_SECONDS
    ):
        return _HDHIVE_HOME_ROUTER_STATE_JSON
    headers = {"User-Agent": "Mozilla/5.0"}
    cookie_header = _normalize_hdhive_cookie(cookie)
    if cookie_header:
        headers["Cookie"] = cookie_header
    try:
        resp = _requests_get(base_url.rstrip("/") + "/", timeout=20, headers=headers, proxy_scope="service")
        html_text = _decode_hdhive_text(resp.content)
        tree_json = _extract_hdhive_next_router_tree(html_text)
        if tree_json:
            _HDHIVE_HOME_ROUTER_STATE_JSON = tree_json
            _HDHIVE_HOME_ROUTER_STATE_LAST_REFRESH_TS = now
            return tree_json
    except Exception:
        pass
    return _HDHIVE_HOME_ROUTER_STATE_JSON


def _refresh_hdhive_checkin_action_id_if_needed(base_url: str, cookie: str = "", force_refresh: bool = False) -> str:
    global _HDHIVE_CHECKIN_ACTION_ID, _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS
    now = time.time()
    if (
        not force_refresh
        and _HDHIVE_CHECKIN_ACTION_ID
        and (now - _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS) < _HDHIVE_CHECKIN_ACTION_REFRESH_TTL_SECONDS
    ):
        return _HDHIVE_CHECKIN_ACTION_ID

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    cookie_header = _normalize_hdhive_cookie(cookie)
    if cookie_header:
        headers["Cookie"] = cookie_header
    try:
        candidate_pages = ["/", "/manager", "/manager/account"]
        chunk_paths: list[str] = []
        seen_chunk_paths = set()
        inline_action_ids: list[str] = []
        seen_inline_action_ids = set()

        for page_path in candidate_pages:
            try:
                html_resp = _requests_get(
                    base_url.rstrip("/") + page_path,
                    timeout=20,
                    headers=headers,
                    proxy_scope="service",
                )
                html_text = _decode_hdhive_text(html_resp.content)
            except Exception:
                continue

            for action_id in _extract_hdhive_checkin_action_ids_from_js(html_text):
                if action_id in seen_inline_action_ids:
                    continue
                seen_inline_action_ids.add(action_id)
                inline_action_ids.append(action_id)

            for path in _extract_hdhive_next_chunk_paths(html_text):
                if path in seen_chunk_paths:
                    continue
                seen_chunk_paths.add(path)
                chunk_paths.append(path)

        for path in chunk_paths[:200]:
            try:
                js_headers = {
                    "User-Agent": "Mozilla/5.0",
                    "Cache-Control": "no-cache",
                    "Pragma": "no-cache",
                }
                js_text = _decode_hdhive_text(_requests_get(base_url.rstrip("/") + path, timeout=15, headers=js_headers, proxy_scope="service").content)
            except Exception:
                continue
            action_ids = _extract_hdhive_checkin_action_ids_from_js(js_text)
            if action_ids:
                _HDHIVE_CHECKIN_ACTION_ID = action_ids[0]
                _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS = now
                return _HDHIVE_CHECKIN_ACTION_ID

        if inline_action_ids:
            _HDHIVE_CHECKIN_ACTION_ID = inline_action_ids[0]
            _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS = now
            return _HDHIVE_CHECKIN_ACTION_ID
    except Exception:
        pass

    _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS = now
    return _HDHIVE_CHECKIN_ACTION_ID


def _refresh_hdhive_login_action_id_if_needed(
    base_url: str,
    *,
    html_text: str = "",
    force_refresh: bool = False,
) -> str:
    global _HDHIVE_LOGIN_ACTION_ID, _HDHIVE_LOGIN_ACTION_LAST_REFRESH_TS
    now = time.time()
    if (
        not force_refresh
        and _HDHIVE_LOGIN_ACTION_ID
        and (now - _HDHIVE_LOGIN_ACTION_LAST_REFRESH_TS) < _HDHIVE_LOGIN_ACTION_REFRESH_TTL_SECONDS
    ):
        return _HDHIVE_LOGIN_ACTION_ID

    base_url = (base_url or "https://hdhive.com").rstrip("/")
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }
    candidate_html = html_text or ""
    if not candidate_html:
        try:
            candidate_html = _decode_hdhive_text(
                _requests_get(f"{base_url}/login", timeout=20, headers=headers, proxy_scope="service").content
            )
        except Exception:
            candidate_html = ""

    inline_ids = _extract_hdhive_login_action_ids_from_js(candidate_html)
    if inline_ids:
        _HDHIVE_LOGIN_ACTION_ID = inline_ids[0]
        _HDHIVE_LOGIN_ACTION_LAST_REFRESH_TS = now
        return _HDHIVE_LOGIN_ACTION_ID

    for path in _extract_hdhive_next_chunk_paths(candidate_html)[:120]:
        try:
            js_text = _decode_hdhive_text(
                _requests_get(f"{base_url}{path}", timeout=15, headers=headers, proxy_scope="service").content
            )
        except Exception:
            continue
        action_ids = _extract_hdhive_login_action_ids_from_js(js_text)
        if action_ids:
            _HDHIVE_LOGIN_ACTION_ID = action_ids[0]
            _HDHIVE_LOGIN_ACTION_LAST_REFRESH_TS = now
            return _HDHIVE_LOGIN_ACTION_ID

    _HDHIVE_LOGIN_ACTION_LAST_REFRESH_TS = now
    return _HDHIVE_LOGIN_ACTION_ID


def _normalize_hdhive_checkin_path(base_url: str, path: str) -> str:
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


def _reset_hdhive_checkin_runtime_cache(clear_action_id: bool = False) -> None:
    global _HDHIVE_CHECKIN_ACTION_ID, _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS
    global _HDHIVE_HOME_ROUTER_STATE_JSON, _HDHIVE_HOME_ROUTER_STATE_LAST_REFRESH_TS
    if clear_action_id:
        _HDHIVE_CHECKIN_ACTION_ID = ""
    elif not _HDHIVE_CHECKIN_ACTION_ID:
        _HDHIVE_CHECKIN_ACTION_ID = _HDHIVE_CHECKIN_ACTION_ID_DEFAULT
    _HDHIVE_CHECKIN_ACTION_LAST_REFRESH_TS = 0.0
    _HDHIVE_HOME_ROUTER_STATE_JSON = "[]"
    _HDHIVE_HOME_ROUTER_STATE_LAST_REFRESH_TS = 0.0


def _compact_hdhive_response_text(text: str, limit: int = 120) -> str:
    s = _normalize_hdhive_message_text(text)
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:limit]


def _hdhive_response_is_missing_endpoint(
    *,
    status_code: Optional[int] = None,
    payload: Optional[dict] = None,
    text: str = "",
) -> bool:
    if status_code == 404:
        return True

    parts: List[str] = []
    if isinstance(payload, dict):
        for key in ("message", "description", "code"):
            val = payload.get(key)
            if isinstance(val, (str, int, float)):
                parts.append(str(val))
        err = payload.get("error")
        if isinstance(err, dict):
            for key in ("message", "description", "code", "digest"):
                val = err.get(key)
                if isinstance(val, (str, int, float)):
                    parts.append(str(val))
        elif isinstance(err, (str, int, float)):
            parts.append(str(err))
    if text:
        parts.append(text)

    merged = _compact_hdhive_response_text(" ".join(parts), limit=400).lower()
    if not merged:
        return False
    return (
        merged == "404"
        or "404 not found" in merged
        or "cannot post /" in merged
        or "cannot get /" in merged
        or "failed to find server action" in merged
        or ("server action" in merged and "not found" in merged)
    )


def _extract_points_from_payload(payload) -> Optional[int]:
    if payload is None:
        return None
    candidates = []
    if isinstance(payload, dict):
        for key in ("points", "point", "score", "credit", "integral", "balance"):
            val = payload.get(key)
            if isinstance(val, (int, float, str)):
                candidates.append(val)
        for key in ("data", "user", "profile", "info", "account"):
            if isinstance(payload.get(key), dict):
                candidates.append(payload.get(key))
    for item in candidates:
        if isinstance(item, (int, float)):
            return int(item)
        if isinstance(item, str) and item.strip().isdigit():
            return int(item.strip())
        if isinstance(item, dict):
            nested = _extract_points_from_payload(item)
            if nested is not None:
                return nested
    return None


def _hdhive_request_json(
    method: str,
    url: str,
    headers: dict,
    json_body: Optional[dict] = None,
    params: Optional[dict] = None,
) -> Tuple[Optional[dict], str, Optional[int]]:
    try:
        resp = _requests_request(method, url, headers=headers, json=json_body, params=params, timeout=20, proxy_scope="service")
    except Exception as e:
        return None, f"{type(e).__name__}: {e}", None
    text = resp.text or ""
    try:
        data = resp.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        return data, text, getattr(resp, "status_code", None)
    return None, text, getattr(resp, "status_code", None)


def _parse_next_action_rsc_result_text(text: str):
    if not text:
        return None
    for line in text.splitlines():
        if not line:
            continue
        if line.startswith("1:"):
            payload = line[2:]
            try:
                return json.loads(payload)
            except Exception:
                return payload
    return None


def _hdhive_next_action_call_sync(
    *,
    base_url: str,
    cookie_header: str,
    action_id: str,
    page_path: str,
    router_state_tree_json: str,
    action_args,
):
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        "Cookie": cookie_header,
        "Accept": "text/x-component",
        "next-action": action_id,
        "next-router-state-tree": router_state_tree_json,
        "next-url": page_path,
        "Content-Type": "text/plain;charset=UTF-8",
        "Origin": base_url,
        "Referer": f"{base_url}{page_path}",
    }
    body = json.dumps(action_args, ensure_ascii=False).encode("utf-8")
    rsc_token = int(time.time() * 1000)
    last_status_code = None
    last_text = ""
    try:
        resp = _requests_post(f"{base_url}/?_rsc={rsc_token}", data=body, timeout=25, headers=headers, proxy_scope="service")
        last_status_code = getattr(resp, "status_code", None)
        last_text = _decode_hdhive_text(resp.content)
        parsed = _parse_next_action_rsc_result_text(last_text)
        if parsed is not None:
            return parsed, last_status_code, last_text
    except Exception as e:
        last_text = f"{type(e).__name__}: {e}"
    try:
        alt_url = f"{base_url}{page_path}?_rsc={rsc_token}"
        resp = _requests_post(alt_url, data=body, timeout=25, headers=headers, proxy_scope="service")
        last_status_code = getattr(resp, "status_code", None)
        last_text = _decode_hdhive_text(resp.content)
        return _parse_next_action_rsc_result_text(last_text), last_status_code, last_text
    except Exception as e:
        if not last_text:
            last_text = f"{type(e).__name__}: {e}"
        return None, last_status_code, last_text


def _hdhive_is_checkin_success(data: Optional[dict], text: str = "", status_code: Optional[int] = None) -> Tuple[bool, str]:
    msg = ""
    if isinstance(data, dict):
        msg = str(data.get("message") or data.get("description") or "")
        if data.get("success") is True:
            return True, msg or "success"
    merged = (msg + " " + (text or "")).lower()
    if any(token in merged for token in ("已签到", "已经签到", "已簽到", "signed", "already signed", "already check", "重复签到")):
        return True, msg or "already"
    if _hdhive_response_is_missing_endpoint(status_code=status_code, payload=data, text=text):
        return False, _HDHIVE_CHECKIN_ENDPOINT_404_MESSAGE
    return False, msg or _compact_hdhive_response_text(text)


def _normalize_hdhive_message_text(text: str) -> str:
    s = str(text or "")
    if not s:
        return ""
    try:
        raw = s.encode("latin1", errors="ignore")
        repaired = raw.decode("utf-8")
        if repaired:
            s = repaired
    except Exception:
        pass
    return s


def _hdhive_fetch_points(base_url: str, cookie: str) -> Optional[int]:
    if not cookie:
        return None
    base_url = (base_url or "https://hdhive.com").rstrip("/")
    cookie_header = _normalize_hdhive_cookie(cookie)
    api_headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Origin": base_url,
        "Referer": f"{base_url}/",
        "Cookie": cookie_header,
    }
    for path in ("/go-api/customer/points", "/go-api/customer/info", "/go-api/customer"):
        data, _, _ = _hdhive_request_json("GET", f"{base_url}{path}", headers=api_headers)
        pts = _extract_points_from_payload(data)
        if pts is not None:
            return pts

    page_headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Origin": base_url,
        "Referer": f"{base_url}/",
        "Cookie": cookie_header,
    }
    for path in ("/manager/account", "/manager", "/"):
        try:
            resp = _requests_get(f"{base_url}{path}", timeout=20, headers=page_headers, proxy_scope="service")
        except Exception:
            continue
        pts = _extract_hdhive_current_points_from_html(_decode_hdhive_text(resp.content))
        if pts is not None:
            return pts
    return None


def _hdhive_do_checkin_via_server_action(base_url: str, cookie: str, mode: str) -> Tuple[bool, str, Optional[int]]:
    cookie_header = _normalize_hdhive_cookie(cookie)
    if not cookie_header:
        return False, "未配置 HDHive Cookie", None
    gamble = mode == "gamble"
    parsed = None
    status_code = None
    raw_text = ""
    page_paths = ["/", "/manager", "/manager/account"]
    for attempt in range(2):
        force_refresh = attempt > 0
        if force_refresh:
            _reset_hdhive_checkin_runtime_cache(clear_action_id=True)
        action_id = _refresh_hdhive_checkin_action_id_if_needed(base_url, cookie_header, force_refresh=force_refresh)
        router_state_tree_json = _get_hdhive_home_router_state_tree_json(base_url, cookie_header, force_refresh=force_refresh)
        if not action_id:
            raw_text = "未能定位签到动作"
            status_code = None
            break

        missing_all_paths = True
        for page_path in page_paths:
            parsed, status_code, raw_text = _hdhive_next_action_call_sync(
                base_url=base_url,
                cookie_header=cookie_header,
                action_id=action_id,
                page_path=page_path,
                router_state_tree_json=router_state_tree_json,
                action_args=[gamble],
            )
            if _hdhive_response_is_missing_endpoint(status_code=status_code, payload=parsed, text=raw_text):
                continue
            missing_all_paths = False
            break

        if attempt == 0 and missing_all_paths:
            continue
        break

    if not isinstance(parsed, dict):
        if _hdhive_response_is_missing_endpoint(status_code=status_code, payload=parsed, text=raw_text):
            return False, _HDHIVE_CHECKIN_ENDPOINT_404_MESSAGE, _hdhive_fetch_points(base_url, cookie)
        return False, _compact_hdhive_response_text(raw_text) or "签到响应异常", _hdhive_fetch_points(base_url, cookie)

    if isinstance(parsed.get("response"), dict):
        response = parsed.get("response") or {}
        message = _normalize_hdhive_message_text(response.get("message") or response.get("description") or "")
        points = _extract_points_from_payload(response)
        if points is None:
            points = _hdhive_fetch_points(base_url, cookie)
        return True, message or "签到成功", points

    err = parsed.get("error")
    if isinstance(err, dict):
        message = _normalize_hdhive_message_text(err.get("message") or "")
        description = _normalize_hdhive_message_text(err.get("description") or "")
        merged = " ".join(part for part in (message, description) if part).strip()
        points = _hdhive_fetch_points(base_url, cookie)
        lowered = merged.lower()
        if any(token in merged for token in ("已签到", "已经签到", "已簽到", "重复签到")) or any(
            token in lowered for token in ("already signed", "already check")
        ):
            return True, description or message or "今天已签到", points
        if _hdhive_response_is_missing_endpoint(status_code=status_code, payload=parsed, text=merged):
            return False, _HDHIVE_CHECKIN_ENDPOINT_404_MESSAGE, points
        return False, merged or "签到失败", points

    return False, "签到失败", _hdhive_fetch_points(base_url, cookie)


def _hdhive_do_checkin(base_url: str, cookie: str, mode: str, cfg: dict) -> Tuple[bool, str, Optional[int]]:
    if not cookie:
        return False, "未配置 HDHive Cookie", None
    base_url = (base_url or "https://hdhive.com").rstrip("/")

    mode = (mode or "normal").strip().lower()
    custom_path = (cfg.get("gamble_path") or "").strip() if mode == "gamble" else (cfg.get("normal_path") or "").strip()
    server_action_msg = ""

    if not custom_path:
        ok, msg, points = _hdhive_do_checkin_via_server_action(base_url, cookie, mode)
        if ok:
            return ok, msg, points
        server_action_msg = msg or ""

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Origin": base_url,
        "Referer": f"{base_url}/",
        "Cookie": _normalize_hdhive_cookie(cookie),
    }
    if custom_path:
        paths = [_normalize_hdhive_checkin_path(base_url, custom_path)]
    else:
        paths = [
            f"{base_url}/go-api/customer/sign",
            f"{base_url}/go-api/customer/checkin",
            f"{base_url}/go-api/customer/signin",
        ]

    payloads: List[Optional[dict]] = [None]
    if mode == "gamble":
        payloads = [
            {"mode": "gamble"},
            {"mode": "dog"},
            {"type": 2},
            {"gamble": 1},
            {"bet": 1},
            {"lucky": 1},
        ]
    gamble_params = [
        {"mode": "gamble"},
        {"type": 2},
        {"gamble": 1},
        {"bet": 1},
        {"lucky": 1},
    ] if mode == "gamble" else []

    last_msg = server_action_msg
    for path in paths:
        for payload in payloads:
            data, text, status_code = _hdhive_request_json("POST", path, headers=headers, json_body=payload)
            ok, msg = _hdhive_is_checkin_success(data, text, status_code=status_code)
            last_msg = msg or last_msg
            if ok:
                points = _extract_points_from_payload(data)
                if points is None:
                    points = _hdhive_fetch_points(base_url, cookie)
                return True, msg or "签到成功", points
            if payload is None:
                data, text, status_code = _hdhive_request_json("GET", path, headers=headers)
                ok, msg = _hdhive_is_checkin_success(data, text, status_code=status_code)
                last_msg = msg or last_msg
                if ok:
                    points = _extract_points_from_payload(data)
                    if points is None:
                        points = _hdhive_fetch_points(base_url, cookie)
                    return True, msg or "签到成功", points
            if mode == "gamble":
                for params in gamble_params:
                    data, text, status_code = _hdhive_request_json("GET", path, headers=headers, params=params)
                    ok, msg = _hdhive_is_checkin_success(data, text, status_code=status_code)
                    last_msg = msg or last_msg
                    if ok:
                        points = _extract_points_from_payload(data)
                        if points is None:
                            points = _hdhive_fetch_points(base_url, cookie)
                        return True, msg or "签到成功", points

    return False, last_msg or "签到失败", _hdhive_fetch_points(base_url, cookie)


def _run_hdhive_checkin(config: dict, reason: str = "", force: bool = False, notify: bool = True) -> None:
    cfg = (config or {}).get("hdhive_checkin") if isinstance(config, dict) else {}
    if not isinstance(cfg, dict):
        cfg = {}
    enabled = bool(cfg.get("enabled", False))
    if not enabled and not force:
        _set_hdhive_checkin_state(
            enabled=False,
            last_message="未启用",
            last_status="disabled",
            next_run_at="未启用",
        )
        return

    base_url = (config.get("hdhive_base_url") or "https://hdhive.com").strip()
    cookie = (config.get("hdhive_cookie") or "").strip()
    mode = (cfg.get("mode") or "normal").strip().lower()
    if mode not in ("normal", "gamble"):
        mode = "normal"

    ok, msg, points = _hdhive_do_checkin(base_url, cookie, mode, cfg)
    now_str = _format_scheduler_ts(time.time())
    status = "ok" if ok else "error"
    message = msg or ("签到成功" if ok else "签到失败")
    if reason:
        message = f"{message} ({reason})"
    log_line = f"[{now_str}] [{status.upper()}] mode={mode} result={message}"
    if points is not None:
        log_line += f" points={points}"
    _append_hdhive_checkin_log(log_line)
    _set_hdhive_checkin_state(
        enabled=enabled,
        last_status=status,
        last_message=message,
        last_checkin_at=now_str,
        last_points=points if points is not None else "",
        last_points_at=(now_str if points is not None else ""),
        last_mode=mode,
    )

    if not notify:
        return

    notify_raw = (cfg.get("notify_user_ids") or "").strip()
    if not notify_raw and isinstance(config, dict):
        notify_raw = (config.get("self_service_notify_user_ids") or config.get("self_service_target_user_ids") or "").strip()
    for tid in _parse_target_user_ids(notify_raw):
        summary = f"{'✅' if ok else '❌'} HDHive 签到完成 ({mode})\n结果: {message}"
        if points is not None:
            summary += f"\n当前积分: {points}"
        _enqueue_message(tid, summary)


def _hdhive_checkin_loop():
    last_run_date = ""
    while not _HDHIVE_CHECKIN_STOP_EVENT.is_set():
        try:
            config = load_config()
            cfg = (config or {}).get("hdhive_checkin") if isinstance(config, dict) else {}
            if not isinstance(cfg, dict):
                cfg = {}
            enabled = bool(cfg.get("enabled", False))
            _set_hdhive_checkin_state(enabled=enabled)
            if not enabled:
                _set_hdhive_checkin_state(next_run_at="未启用")
                _HDHIVE_CHECKIN_STOP_EVENT.wait(5)
                continue

            run_on_start = bool(cfg.get("run_on_start", True))
            mode = (cfg.get("mode") or "normal").strip().lower()
            if mode not in ("normal", "gamble"):
                mode = "normal"

            now = datetime.datetime.now()
            today_key = now.strftime("%Y-%m-%d")

            if run_on_start and not last_run_date:
                _run_hdhive_checkin(config, reason="重启自动签到")
                last_run_date = today_key

            hour, minute = _parse_hdhive_checkin_time(cfg.get("schedule_time", "09:00"))
            target_today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if now >= target_today and last_run_date != today_key:
                _run_hdhive_checkin(config, reason="定时签到")
                last_run_date = today_key

            next_run = target_today + datetime.timedelta(days=1) if now >= target_today else target_today
            _set_hdhive_checkin_state(
                next_run_at=_format_scheduler_ts(next_run.timestamp()),
                last_mode=mode,
            )

            wait_seconds = max(5, min(60, int((next_run - now).total_seconds())))
            _HDHIVE_CHECKIN_STOP_EVENT.wait(wait_seconds)
        except Exception:
            _HDHIVE_CHECKIN_STOP_EVENT.wait(5)


def start_hdhive_checkin_scheduler():
    global _HDHIVE_CHECKIN_THREAD
    if _HDHIVE_CHECKIN_THREAD and _HDHIVE_CHECKIN_THREAD.is_alive():
        return
    _HDHIVE_CHECKIN_STOP_EVENT.clear()
    _HDHIVE_CHECKIN_THREAD = threading.Thread(
        target=_hdhive_checkin_loop,
        name="hdhive-checkin",
        daemon=True,
    )
    _HDHIVE_CHECKIN_THREAD.start()


def _normalize_cron_expr(expr: str) -> str:
    return (expr or '').strip()


def _ensure_drama_scheduler_started():
    if _DRAMA_SCHEDULER_THREAD and _DRAMA_SCHEDULER_THREAD.is_alive():
        return
    try:
        config = load_config()
        cfg = config.get('drama_calendar', {}) if isinstance(config, dict) else {}
        enabled = bool(cfg.get('auto_sync_enabled', False))
        cron_expr = _normalize_cron_expr(str(cfg.get('auto_sync_cron_expr', '') or ''))
        if enabled:
            start_drama_scheduler()
            _set_drama_scheduler_state(
                enabled=True,
                running=False,
                schedule_mode=('cron' if cron_expr else 'interval'),
                next_run_at='即将启动',
            )
        else:
            _set_drama_scheduler_state(enabled=False, running=False, schedule_mode='interval', next_run_at='未启用')
    except Exception:
        pass


def _ensure_emby_gap_fill_scheduler_started():
    if _EMBY_GAP_FILL_SCHEDULER_THREAD and _EMBY_GAP_FILL_SCHEDULER_THREAD.is_alive():
        return
    try:
        config = load_config()
        drama_cfg = config.get("drama_calendar", {}) if isinstance(config, dict) else {}
        if not isinstance(drama_cfg, dict):
            drama_cfg = {}
        emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
        enabled = bool(emby_cfg.get("enabled", False))
        cron_expr = _normalize_cron_expr(str(emby_cfg.get("auto_sync_cron_expr") or ""))
        if enabled:
            start_emby_gap_fill_scheduler()
            _set_emby_gap_fill_scheduler_state(
                enabled=True,
                running=False,
                schedule_mode=("cron" if cron_expr else "interval"),
                next_run_at="即将启动",
            )
        else:
            _set_emby_gap_fill_scheduler_state(
                enabled=False,
                running=False,
                schedule_mode="interval",
                next_run_at="未启用",
            )
    except Exception:
        pass


def _hdhive_cookie_monitor_loop():
    last_check_ts = 0.0
    last_action_status = ""
    while not _HDHIVE_COOKIE_MONITOR_STOP_EVENT.is_set():
        config = load_config()
        monitor_cfg = config.get("hdhive_cookie_monitor") if isinstance(config, dict) else {}
        enabled = bool((monitor_cfg or {}).get("enabled", False))
        force_cookie_test = bool((monitor_cfg or {}).get("force_cookie_test", True))
        auto_refresh = bool((monitor_cfg or {}).get("auto_refresh", True))
        try:
            interval_minutes = int((monitor_cfg or {}).get("interval_minutes", 60) or 60)
        except Exception:
            interval_minutes = 60
        interval_minutes = max(1, interval_minutes)
        if not enabled:
            _set_hdhive_cookie_monitor_state(enabled=False)
            _HDHIVE_COOKIE_MONITOR_STOP_EVENT.wait(5)
            continue

        now = time.time()
        if last_check_ts and (now - last_check_ts) < interval_minutes * 60:
            _HDHIVE_COOKIE_MONITOR_STOP_EVENT.wait(5)
            continue

        last_check_ts = now
        base_url = (config.get("hdhive_base_url") or "https://hdhive.com").strip()
        cookie = (config.get("hdhive_cookie") or "").strip()
        api_key = (config.get("hdhive_open_api_key") or "").strip()

        if not force_cookie_test and api_key:
            ping = _hdhive_open_api_ping(base_url, api_key)
            if isinstance(ping, dict) and ping.get("success") is True:
                status = "ok"
                message = "Open API Key 有效"
            else:
                code = str((ping or {}).get("code") or "") if isinstance(ping, dict) else ""
                status = "site_error" if code in ("NETWORK_ERROR", "429") or code.startswith("5") else "invalid"
                message = (ping.get("message") if isinstance(ping, dict) else None) or "Open API Key 无效"
        else:
            if not cookie:
                status = "missing"
                message = "未配置 HDHive Cookie"
            else:
                result = _test_hdhive_cookie(base_url, cookie)
                status = str(result.get("status") or ("ok" if result.get("success") else "invalid"))
                message = result.get("message") or ("Cookie 有效" if status == "ok" else "Cookie 无效")
                if status == "ok" and auto_refresh and result.get("cookie_refreshed"):
                    try:
                        if _persist_hdhive_refreshed_cookie(config, result):
                            message = f"{message}；已自动刷新 Cookie 并写入配置"
                    except Exception as e:
                        message = f"{message}；自动写回 Cookie 失败: {e}"
                elif status == "invalid":
                    login_result = _hdhive_auto_login_refresh_cookie(config, reason=message)
                    if isinstance(login_result, dict) and login_result.get("success") is True:
                        status = "ok"
                        message = login_result.get("message") or "HDHive 自动登录成功，已刷新 Cookie"
                        cookie = str(login_result.get("refreshed_cookie") or "").strip() or cookie
                    elif isinstance(login_result, dict) and login_result.get("status") not in ("disabled", ""):
                        login_msg = str(login_result.get("message") or "").strip()
                        if login_msg:
                            message = f"{message}；自动登录失败：{login_msg}"

        _set_hdhive_cookie_monitor_state(
            enabled=True,
            last_check_at=_format_scheduler_ts(now),
            last_status=status,
            last_message=message,
        )
        if status == "ok":
            last_action_status = ""

        if status != "ok":
            _set_hdhive_cookie_monitor_state(last_notified_at=_format_scheduler_ts(now))
            notify_ids_raw = (monitor_cfg or {}).get("notify_user_ids") or ""
            notify_targets = _parse_target_user_ids(notify_ids_raw)
            if not notify_targets:
                fallback = config.get("self_service_notify_user_ids") or config.get("self_service_target_user_ids") or ""
                notify_targets = _parse_target_user_ids(fallback)

            action = str((monitor_cfg or {}).get("on_invalid", "notify") or "notify").strip().lower()
            action_note = ""
            if status == "site_error":
                action_note = "站点不可达/被风控，暂不执行失效动作"
            elif action in ("switch_open_api", "clear_cookie") and last_action_status != status:
                last_action_status = status
                if action == "switch_open_api":
                    if (config.get("hdhive_open_api_key") or "").strip():
                        config["hdhive_open_api_direct_unlock"] = True
                        config["self_service_use_open_api"] = True
                        save_config(config)
                        action_note = "已切换到 Open API 模式"
                    else:
                        action_note = "未配置 Open API Key，无法切换"
                elif action == "clear_cookie":
                    if config.get("hdhive_cookie"):
                        config.pop("hdhive_cookie", None)
                        save_config(config)
                    action_note = "已清空 Cookie"

            if notify_targets:
                note = f"({action_note})" if action_note else ""
                msg = f"⚠️ HDHive Cookie 状态异常：{message} {note}".strip()
                for tid in notify_targets:
                    _enqueue_message(tid, msg)

        _HDHIVE_COOKIE_MONITOR_STOP_EVENT.wait(2)


def start_hdhive_cookie_monitor():
    global _HDHIVE_COOKIE_MONITOR_THREAD
    if _HDHIVE_COOKIE_MONITOR_THREAD and _HDHIVE_COOKIE_MONITOR_THREAD.is_alive():
        return
    _HDHIVE_COOKIE_MONITOR_STOP_EVENT.clear()
    _HDHIVE_COOKIE_MONITOR_THREAD = threading.Thread(
        target=_hdhive_cookie_monitor_loop,
        name="hdhive-cookie-monitor",
        daemon=True,
    )
    _HDHIVE_COOKIE_MONITOR_THREAD.start()


def _cron_expr_valid(expr: str) -> bool:
    e = _normalize_cron_expr(expr)
    if not e:
        return False
    try:
        return bool(croniter.is_valid(e))
    except Exception:
        return False


def _next_run_by_cron(expr: str, now_ts: float) -> float:
    base_dt = datetime.datetime.fromtimestamp(now_ts)
    it = croniter(_normalize_cron_expr(expr), base_dt)
    return float(it.get_next(float))


def _tail_file_lines(path: str, max_lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_MAX_BYTES):
    if max_lines <= 0:
        return []
    try:
        file_size = os.path.getsize(path)
    except Exception:
        return []

    if file_size <= max_bytes:
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                return [line.rstrip('\n') for line in f]
        except Exception:
            return []

    chunk_size = 64 * 1024
    buffer = b''
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            pos = f.tell()
            while pos > 0 and buffer.count(b'\n') <= max_lines and len(buffer) < max_bytes:
                read_size = chunk_size if pos >= chunk_size else pos
                pos -= read_size
                f.seek(pos)
                buffer = f.read(read_size) + buffer
    except Exception:
        return []

    lines = buffer.splitlines()[-max_lines:]
    return [line.decode('utf-8', errors='replace') for line in lines]


def _append_self_service_log(lines):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(SELF_SERVICE_LOG_FILE, 'a', encoding='utf-8') as f:
            for line in (lines or []):
                f.write(str(line).rstrip('\n') + '\n')
    except Exception:
        pass


def _extract_next_data_json(html_text: str):
    if not html_text:
        return None
    try:
        m = re.search(
            r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
            html_text,
            flags=re.S | re.IGNORECASE,
        )
        if not m:
            return None
        raw = m.group(1).strip()
        if not raw:
            return None
        return json.loads(raw)
    except Exception:
        return None


def _normalize_hdhive_cookie(raw_cookie: str) -> str:
    if not raw_cookie:
        return ''
    cleaned = str(raw_cookie).replace('\r', ';').replace('\n', ';').replace('\t', ';')
    cleaned = re.sub(r';{2,}', ';', cleaned)
    return cleaned.strip(' ;')


_HDHIVE_COOKIE_ATTR_NAMES = {
    "domain",
    "expires",
    "httponly",
    "max-age",
    "path",
    "samesite",
    "secure",
}


def _parse_hdhive_cookie_header(cookie_header: str) -> dict:
    pairs = {}
    for part in str(cookie_header or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name or name.lower() in _HDHIVE_COOKIE_ATTR_NAMES:
            continue
        pairs[name] = value.strip()
    return pairs


def _extract_hdhive_set_cookie_pairs(resp) -> dict:
    pairs = {}
    now_ts = time.time()

    try:
        jar = getattr(resp, "cookies", None)
        if jar:
            for item in jar:
                name = str(getattr(item, "name", "") or "").strip()
                if not name or name.lower() in _HDHIVE_COOKIE_ATTR_NAMES:
                    continue
                expires = getattr(item, "expires", None)
                try:
                    if expires is not None and float(expires) <= now_ts:
                        continue
                except Exception:
                    pass
                value = getattr(item, "value", "")
                if value is None:
                    continue
                pairs[name] = str(value)
    except Exception:
        pass

    raw_set_cookie_headers: list[str] = []
    try:
        raw_headers = getattr(getattr(resp, "raw", None), "headers", None)
        if raw_headers is not None and hasattr(raw_headers, "get_all"):
            raw_set_cookie_headers.extend(raw_headers.get_all("Set-Cookie") or [])
    except Exception:
        pass
    try:
        headers = getattr(resp, "headers", {}) or {}
        set_cookie = headers.get("Set-Cookie") or headers.get("set-cookie")
        if set_cookie:
            raw_set_cookie_headers.append(str(set_cookie))
    except Exception:
        pass

    for header_value in raw_set_cookie_headers:
        if not header_value:
            continue
        try:
            cookie = SimpleCookie()
            cookie.load(str(header_value))
            for name, morsel in cookie.items():
                clean_name = str(name or "").strip()
                if not clean_name or clean_name.lower() in _HDHIVE_COOKIE_ATTR_NAMES:
                    continue
                expires = str(morsel.get("expires") or "").strip().lower()
                max_age = str(morsel.get("max-age") or "").strip()
                if max_age == "0" or max_age.startswith("-") or expires in ("thu, 01 jan 1970 00:00:00 gmt", "0"):
                    continue
                pairs[clean_name] = str(morsel.value or "")
        except Exception:
            first = str(header_value).split(";", 1)[0]
            if "=" not in first:
                continue
            name, value = first.split("=", 1)
            name = name.strip()
            if name and name.lower() not in _HDHIVE_COOKIE_ATTR_NAMES:
                pairs[name] = value.strip()

    return pairs


def _merge_hdhive_cookie_header(cookie_header: str, new_pairs: dict) -> str:
    existing_order: list[str] = []
    merged = {}
    for part in str(cookie_header or "").split(";"):
        if "=" not in part:
            continue
        name, value = part.split("=", 1)
        name = name.strip()
        if not name or name.lower() in _HDHIVE_COOKIE_ATTR_NAMES:
            continue
        if name not in merged:
            existing_order.append(name)
        merged[name] = value.strip()

    for raw_name, raw_value in (new_pairs or {}).items():
        name = str(raw_name or "").strip()
        if not name or name.lower() in _HDHIVE_COOKIE_ATTR_NAMES:
            continue
        if raw_value is None:
            continue
        value = str(raw_value)
        if name not in merged:
            existing_order.append(name)
        merged[name] = value

    return "; ".join(f"{name}={merged[name]}" for name in existing_order if name in merged).strip()


def _hdhive_cookie_headers_equivalent(left: str, right: str) -> bool:
    return _parse_hdhive_cookie_header(left) == _parse_hdhive_cookie_header(right)


def _hdhive_cookie_text_requires_login(text: str) -> bool:
    lowered = str(text or "").lower()
    if not lowered:
        return False
    return any(
        token in lowered
        for token in (
            "未登录",
            "請先登入",
            "请先登录",
            "登录后",
            "login required",
            "please login",
            "unauthorized",
            "unauthenticated",
            "jwt expired",
            "token expired",
            "/login?redirect",
            "next_redirect",
        )
    )


def _hdhive_cookie_response_is_site_issue(status_code: int, text: str) -> bool:
    lowered = str(text or "").lower()
    if status_code >= 500 or status_code in (408, 425, 429):
        return True
    if "attention required" in lowered and "cloudflare" in lowered:
        return True
    if "just a moment" in lowered and "cloudflare" in lowered:
        return True
    if "cf-chl" in lowered or "cloudflare challenge" in lowered:
        return True
    if status_code == 403 and not _hdhive_cookie_text_requires_login(lowered):
        return True
    return False


def _hdhive_cookie_payload_requires_login(payload: dict, status_code: int, text: str = "") -> bool:
    parts = [text or ""]
    if isinstance(payload, dict):
        for key in ("code", "message", "description", "error"):
            value = payload.get(key)
            if isinstance(value, (str, int, float)):
                parts.append(str(value))
            elif isinstance(value, dict):
                for sub_key in ("code", "message", "description"):
                    sub_value = value.get(sub_key)
                    if isinstance(sub_value, (str, int, float)):
                        parts.append(str(sub_value))
    merged = " ".join(parts)
    if _hdhive_cookie_text_requires_login(merged):
        return True
    if status_code in (401, 403) and isinstance(payload, dict) and payload.get("success") is False:
        return True
    return False


def _build_hdhive_cookie_test_success(
    message: str,
    details: list,
    cookie: str,
    set_cookie_pairs: dict,
) -> dict:
    result = {
        "success": True,
        "status": "ok",
        "message": message,
        "details": details,
    }
    refreshed = _merge_hdhive_cookie_header(cookie, set_cookie_pairs)
    if refreshed and not _hdhive_cookie_headers_equivalent(cookie, refreshed):
        result["cookie_refreshed"] = True
        result["refreshed_cookie"] = refreshed
    return result


def _persist_hdhive_refreshed_cookie(config: dict, result: dict) -> bool:
    if not (isinstance(config, dict) and isinstance(result, dict)):
        return False
    if result.get("success") is not True or not result.get("cookie_refreshed"):
        return False
    refreshed = str(result.get("refreshed_cookie") or "").strip()
    if not refreshed:
        return False
    current = str(config.get("hdhive_cookie") or "").strip()
    if _hdhive_cookie_headers_equivalent(current, refreshed):
        return False
    config["hdhive_cookie"] = refreshed
    save_config(config)
    return True


def _requests_session_request(
    session_obj,
    method: str,
    url: str,
    *,
    config: Optional[dict] = None,
    proxy_scope: Optional[str] = None,
    **kwargs,
):
    if proxy_scope and "proxies" not in kwargs:
        proxies = _build_requests_proxies(config, proxy_scope)
        if proxies:
            kwargs["proxies"] = proxies
    return session_obj.request(method, url, **kwargs)


def _hdhive_cookie_header_from_session(session_obj) -> str:
    pairs = []
    try:
        for item in session_obj.cookies:
            name = str(getattr(item, "name", "") or "").strip()
            value = getattr(item, "value", "")
            if not name or name.lower() in _HDHIVE_COOKIE_ATTR_NAMES or value is None:
                continue
            pairs.append(f"{name}={value}")
    except Exception:
        return ""
    return "; ".join(pairs)


def _get_hdhive_auth_config(config: dict) -> dict:
    cfg = config.get("hdhive_auth") if isinstance(config, dict) else {}
    if not isinstance(cfg, dict):
        cfg = {}
    username = (os.environ.get("HDHIVE_USERNAME") or os.environ.get("HDHIVE_LOGIN_USERNAME") or cfg.get("username") or "").strip()
    password = os.environ.get("HDHIVE_PASSWORD") or os.environ.get("HDHIVE_LOGIN_PASSWORD") or cfg.get("password") or ""
    env_auto_login = (os.environ.get("HDHIVE_AUTO_LOGIN") or os.environ.get("HDHIVE_LOGIN_AUTO") or "").strip().lower()
    auto_login = bool(cfg.get("auto_login", False))
    if env_auto_login in ("1", "true", "yes", "on"):
        auto_login = True
    elif env_auto_login in ("0", "false", "no", "off"):
        auto_login = False
    return {
        "auto_login": auto_login,
        "username": username,
        "password": str(password or ""),
    }


def _hdhive_login_response_error(parsed, text: str = "") -> str:
    candidates = []
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            for key in ("message", "description", "code"):
                value = err.get(key)
                if isinstance(value, (str, int, float)):
                    candidates.append(str(value))
        elif isinstance(err, (str, int, float)):
            candidates.append(str(err))
        response = parsed.get("response")
        if isinstance(response, dict):
            for key in ("message", "description", "code"):
                value = response.get(key)
                if isinstance(value, (str, int, float)):
                    candidates.append(str(value))
    if text:
        compact = _compact_hdhive_response_text(text, limit=180)
        if compact:
            candidates.append(compact)
    return " ".join(part for part in candidates if part).strip()


def _hdhive_login_with_credentials(base_url: str, username: str, password: str, config: Optional[dict] = None) -> dict:
    base_url = (base_url or "https://hdhive.com").rstrip("/")
    username = str(username or "").strip()
    password = str(password or "")
    if not username or not password:
        return {"success": False, "status": "missing", "message": "未配置 HDHive 账号或密码"}

    session_obj = requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    try:
        login_page_resp = _requests_session_request(
            session_obj,
            "GET",
            f"{base_url}/login",
            timeout=20,
            headers=headers,
            config=config,
            proxy_scope="service",
        )
    except Exception as e:
        return {"success": False, "status": "site_error", "message": f"HDHive 登录页不可达：{type(e).__name__}: {e}"}

    login_page_text = _decode_hdhive_text(getattr(login_page_resp, "content", b""))
    status_code = int(getattr(login_page_resp, "status_code", 0) or 0)
    if _hdhive_cookie_response_is_site_issue(status_code, login_page_text):
        return {"success": False, "status": "site_error", "message": "HDHive 登录页不可达或被风控拦截"}

    action_id = _refresh_hdhive_login_action_id_if_needed(base_url, html_text=login_page_text)
    if not action_id:
        return {"success": False, "status": "site_error", "message": "未能定位 HDHive 登录动作，站点登录页可能已改版"}

    router_state_tree_json = _extract_hdhive_next_router_tree(login_page_text) or "[]"
    action_args = [{"username": username, "password": password}, "/"]
    action_headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/x-component",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "next-action": action_id,
        "next-router-state-tree": router_state_tree_json,
        "next-url": "/login",
        "Content-Type": "text/plain;charset=UTF-8",
        "Origin": base_url,
        "Referer": f"{base_url}/login",
    }
    body = json.dumps(action_args, ensure_ascii=False).encode("utf-8")
    parsed = None
    raw_text = ""
    last_status_code = None
    for path in ("/login", "/"):
        try:
            resp = _requests_session_request(
                session_obj,
                "POST",
                f"{base_url}{path}?_rsc={int(time.time() * 1000)}",
                data=body,
                timeout=25,
                headers=action_headers,
                allow_redirects=False,
                config=config,
                proxy_scope="service",
            )
        except Exception as e:
            raw_text = f"{type(e).__name__}: {e}"
            continue
        last_status_code = int(getattr(resp, "status_code", 0) or 0)
        raw_text = _decode_hdhive_text(getattr(resp, "content", b""))
        parsed = _parse_next_action_rsc_result_text(raw_text)

        candidate_cookie = _hdhive_cookie_header_from_session(session_obj)
        if candidate_cookie:
            check = _test_hdhive_cookie(base_url, candidate_cookie)
            if check.get("success") is True:
                check["refreshed_cookie"] = candidate_cookie
                check["cookie_refreshed"] = True
                check["message"] = "HDHive 自动登录成功，已获取新 Cookie"
                return check

        if isinstance(parsed, dict) and parsed.get("error"):
            break
        if last_status_code in (301, 302, 303, 307, 308):
            break
        if _hdhive_cookie_response_is_site_issue(last_status_code, raw_text):
            return {"success": False, "status": "site_error", "message": "HDHive 登录动作被站点风控或服务异常拦截"}

    message = _hdhive_login_response_error(parsed, raw_text) or "HDHive 自动登录失败，请检查账号密码或是否需要二次验证"
    status = "site_error" if _hdhive_response_is_missing_endpoint(status_code=last_status_code, payload=parsed, text=raw_text) else "invalid"
    return {"success": False, "status": status, "message": message}


def _hdhive_auto_login_refresh_cookie(config: dict, *, reason: str = "") -> dict:
    auth_cfg = _get_hdhive_auth_config(config)
    if not auth_cfg.get("auto_login"):
        return {"success": False, "status": "disabled", "message": "未启用 HDHive 账号密码自动登录"}
    result = _hdhive_login_with_credentials(
        (config.get("hdhive_base_url") or "https://hdhive.com").strip(),
        auth_cfg.get("username") or "",
        auth_cfg.get("password") or "",
        config=config,
    )
    if isinstance(result, dict) and result.get("success") is True:
        _persist_hdhive_refreshed_cookie(config, result)
        if reason:
            result["message"] = f"{reason}；{result.get('message') or 'HDHive 自动登录成功'}"
    return result


def _collect_hdhive_urls_from_text(text: str, base_url: str, results: list, max_results: int) -> None:
    if not text:
        return
    pattern_full = re.compile(r"/resource/(?:115/)?[0-9A-Za-z]{16,64}", re.IGNORECASE)
    slug_pattern = re.compile(r"resource[^0-9A-Za-z]{0,20}([0-9A-Za-z]{16,64})", re.IGNORECASE)
    json_slug_pattern = re.compile(r'"(?:slug|resourceId|resource_id|id)"\s*:\s*"([0-9A-Za-z]{16,64})"', re.IGNORECASE)

    def _add_url(path: str):
        full_url = f"{base_url}{path}"
        if full_url not in results:
            results.append(full_url)

    for path in pattern_full.findall(text):
        _add_url(path)
        if len(results) >= max_results:
            return
    for slug in slug_pattern.findall(text):
        # Unknown variant: try both /resource/<slug> and /resource/115/<slug>
        _add_url(f"/resource/{slug}")
        if len(results) >= max_results:
            return
        _add_url(f"/resource/115/{slug}")
        if len(results) >= max_results:
            return
    for slug in json_slug_pattern.findall(text):
        _add_url(f"/resource/{slug}")
        if len(results) >= max_results:
            return
        _add_url(f"/resource/115/{slug}")
        if len(results) >= max_results:
            return


def _walk_json_for_hdhive_urls(obj, base_url: str, results: list, max_results: int) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _walk_json_for_hdhive_urls(v, base_url, results, max_results)
    elif isinstance(obj, list):
        for v in obj:
            _walk_json_for_hdhive_urls(v, base_url, results, max_results)
    elif isinstance(obj, str):
        if '/resource/115/' in obj or len(obj) >= 16:
            _collect_hdhive_urls_from_text(obj, base_url, results, max_results)


def _collect_from_next_f(html_text: str, base_url: str, results: list, max_results: int) -> None:
    if not html_text:
        return
    try:
        parts = re.findall(r'self\.__next_f\.push\(\[1,"([\s\S]*?)"\]\)', html_text)
        if not parts:
            parts = re.findall(r'__next_f\.push\(\[\d+,\\\"(.*?)\\\"\\]\)', html_text)
        if not parts:
            return
        joined = "\n".join(parts)
        try:
            joined = joined.encode("utf-8").decode("unicode_escape")
        except Exception:
            pass
        _collect_hdhive_urls_from_text(joined, base_url, results, max_results)
    except Exception:
        return


def _collect_tmdb_urls_from_text(text: str, base_url: str, tmdb_urls: list, max_results: int) -> None:
    if not text:
        return
    pattern = re.compile(r"/tmdb/(movie|tv)/(\d+)", re.IGNORECASE)
    for m in pattern.finditer(text):
        path = m.group(0)
        full_url = f"{base_url}{path}"
        if full_url not in tmdb_urls:
            tmdb_urls.append(full_url)
            if len(tmdb_urls) >= max_results:
                return


def _collect_tmdb_ids_from_json(obj, tmdb_ids: list, max_results: int) -> None:
    if len(tmdb_ids) >= max_results:
        return
    if isinstance(obj, dict):
        # Common keys
        tmdb_id = obj.get("tmdbId") or obj.get("tmdb_id") or obj.get("tmdbID")
        media_type = obj.get("mediaType") or obj.get("media_type") or obj.get("type")
        if tmdb_id:
            try:
                tmdb_id = int(tmdb_id)
            except Exception:
                tmdb_id = None
        if tmdb_id:
            mt = str(media_type or "").lower()
            if mt in ("tv", "series", "电视剧", "tvshow"):
                mt = "tv"
            elif mt in ("movie", "film", "电影"):
                mt = "movie"
            else:
                # Unknown, default tv
                mt = "tv"
            key = f"{mt}:{tmdb_id}"
            if key not in tmdb_ids:
                tmdb_ids.append(key)
                if len(tmdb_ids) >= max_results:
                    return
        for v in obj.values():
            _collect_tmdb_ids_from_json(v, tmdb_ids, max_results)
    elif isinstance(obj, list):
        for v in obj:
            _collect_tmdb_ids_from_json(v, tmdb_ids, max_results)


def _fetch_hdhive_urls_from_url(
    url: str,
    headers: dict,
    base_url: str,
    results: list,
    max_results: int,
    debug_info: list,
    tmdb_urls: list = None,
    tmdb_ids: list = None,
    request_timeout: int = 20,
) -> None:
    try:
        resp = _requests_get(url, timeout=request_timeout, headers=headers, proxy_scope="service")
    except Exception as e:
        debug_info.append(f"url={url} error={type(e).__name__}")
        return
    debug_info.append(f"url={url} status={getattr(resp, 'status_code', 'NA')}")
    if resp.status_code != 200 or not resp.text:
        return
    _collect_hdhive_urls_from_text(resp.text, base_url, results, max_results)
    if tmdb_urls is not None:
        _collect_tmdb_urls_from_text(resp.text, base_url, tmdb_urls, max_results)
    if tmdb_ids is not None:
        _collect_tmdb_ids_from_json(resp.text, tmdb_ids, max_results)
    if len(results) >= max_results:
        return
    _collect_from_next_f(resp.text, base_url, results, max_results)
    if tmdb_urls is not None:
        _collect_tmdb_urls_from_text(resp.text, base_url, tmdb_urls, max_results)
    if tmdb_ids is not None:
        _collect_tmdb_ids_from_json(resp.text, tmdb_ids, max_results)
    if len(results) >= max_results:
        return
    next_data = _extract_next_data_json(resp.text)
    if next_data:
        _walk_json_for_hdhive_urls(next_data, base_url, results, max_results)
        if len(results) >= max_results:
            return

    # Try JSON payload
    try:
        if resp.headers.get('Content-Type', '').startswith('application/json') or resp.text.strip().startswith('{'):
            data = resp.json()
            _walk_json_for_hdhive_urls(data, base_url, results, max_results)
            if tmdb_urls is not None:
                try:
                    _collect_tmdb_urls_from_text(json.dumps(data, ensure_ascii=False), base_url, tmdb_urls, max_results)
                except Exception:
                    pass
            if tmdb_ids is not None:
                _collect_tmdb_ids_from_json(data, tmdb_ids, max_results)
    except Exception:
        pass


def _cache_get(cache: dict, lock: threading.Lock, key, ttl_seconds: int):
    now = time.time()
    with lock:
        entry = cache.get(key)
        if not isinstance(entry, dict):
            return None
        ts = float(entry.get("ts") or 0)
        if ttl_seconds > 0 and now - ts > ttl_seconds:
            cache.pop(key, None)
            return None
        try:
            return copy.deepcopy(entry.get("value"))
        except Exception:
            return entry.get("value")


def _cache_set(cache: dict, lock: threading.Lock, key, value, max_items: int = 1024) -> None:
    with lock:
        cache[key] = {"ts": time.time(), "value": value}
        if isinstance(max_items, int) and max_items > 0 and len(cache) > max_items:
            try:
                items = sorted(cache.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0), reverse=True)
                cache.clear()
                for k, v in items[:max_items]:
                    cache[k] = v
            except Exception:
                while len(cache) > max_items:
                    try:
                        cache.pop(next(iter(cache)))
                    except Exception:
                        break


def _self_service_open_api_search_cache_get(key):
    now = time.time()
    with _SELF_SERVICE_OPEN_API_SEARCH_CACHE_LOCK:
        entry = _SELF_SERVICE_OPEN_API_SEARCH_CACHE.get(key)
        if not isinstance(entry, dict):
            return None
        ts = float(entry.get("ts") or 0)
        hit = bool(entry.get("hit"))
        ttl = (
            SELF_SERVICE_OPEN_API_SEARCH_CACHE_TTL_SECONDS
            if hit else
            SELF_SERVICE_OPEN_API_SEARCH_MISS_CACHE_TTL_SECONDS
        )
        if ttl > 0 and (now - ts) > ttl:
            _SELF_SERVICE_OPEN_API_SEARCH_CACHE.pop(key, None)
            return None
        try:
            return copy.deepcopy(entry)
        except Exception:
            return dict(entry)


def _self_service_open_api_search_cache_set(
    key,
    *,
    hit: bool,
    resources: list,
    tmdb_ids: list,
    tmdb_calls: int,
    keyword_slug_count: int,
    diagnostics: Optional[list] = None,
) -> None:
    entry = {
        "ts": time.time(),
        "hit": bool(hit),
        "resources": list(resources or []),
        "tmdb_ids": [str(x) for x in (tmdb_ids or []) if str(x).strip()],
        "tmdb_calls": int(tmdb_calls or 0),
        "keyword_slug_count": max(0, int(keyword_slug_count or 0)),
        "diagnostics": [str(x).strip() for x in (diagnostics or []) if str(x).strip()][:5],
    }
    with _SELF_SERVICE_OPEN_API_SEARCH_CACHE_LOCK:
        _SELF_SERVICE_OPEN_API_SEARCH_CACHE[key] = entry
        if len(_SELF_SERVICE_OPEN_API_SEARCH_CACHE) > _SELF_SERVICE_OPEN_API_SEARCH_CACHE_MAX_ITEMS:
            try:
                items = sorted(
                    _SELF_SERVICE_OPEN_API_SEARCH_CACHE.items(),
                    key=lambda kv: float((kv[1] or {}).get("ts") or 0),
                    reverse=True,
                )
                _SELF_SERVICE_OPEN_API_SEARCH_CACHE.clear()
                for k, v in items[:_SELF_SERVICE_OPEN_API_SEARCH_CACHE_MAX_ITEMS]:
                    _SELF_SERVICE_OPEN_API_SEARCH_CACHE[k] = v
            except Exception:
                while len(_SELF_SERVICE_OPEN_API_SEARCH_CACHE) > _SELF_SERVICE_OPEN_API_SEARCH_CACHE_MAX_ITEMS:
                    try:
                        _SELF_SERVICE_OPEN_API_SEARCH_CACHE.pop(next(iter(_SELF_SERVICE_OPEN_API_SEARCH_CACHE)))
                    except Exception:
                        break


def _tmdb_search_ids(api_key: str, query: str, year: str, media_type: str, language: str = "zh-CN") -> list:
    api_key = (api_key or '').strip()
    if not api_key or not query:
        return []
    cache_key = (
        media_type,
        str(language or "").strip().lower(),
        str(query or "").strip().lower(),
        str(year or "").strip(),
    )
    cached = _cache_get(_TMDB_SEARCH_CACHE, _TMDB_SEARCH_CACHE_LOCK, cache_key, TMDB_SEARCH_CACHE_TTL_SECONDS)
    if isinstance(cached, list):
        return [int(x) for x in cached if str(x).strip().isdigit()]
    base = "https://api.themoviedb.org/3/search"
    url = f"{base}/{media_type}"
    params = {"api_key": api_key, "query": query, "language": language}
    if year:
        if media_type == "movie":
            params["year"] = year
        else:
            params["first_air_date_year"] = year
    try:
        resp = _requests_get(url, params=params, timeout=20, proxy_scope="service")
        data = resp.json() if resp.status_code == 200 else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        return []
    results = data.get("results") if isinstance(data.get("results"), list) else []
    ids = []
    for item in results:
        if isinstance(item, dict) and item.get("id"):
            ids.append(int(item.get("id")))
    _cache_set(_TMDB_SEARCH_CACHE, _TMDB_SEARCH_CACHE_LOCK, cache_key, ids, max_items=_TMDB_SEARCH_CACHE_MAX_ITEMS)
    return ids


def _build_tmdb_query_candidates(*parts: str, max_items: int = 4) -> list:
    candidates = []
    for raw in parts:
        text = str(raw or "").strip()
        if not text:
            continue
        # Remove common noise words to improve TMDB hit rate.
        text = re.sub(r"\b(tv|movie)\b", " ", text, flags=re.I)
        text = re.sub(r"(电视剧|电影|剧集|影片|资源|自助观影)", " ", text)
        text = _strip_season_tokens(text)
        text = re.sub(r"\s+", " ", text).strip()
        if not text or text in candidates:
            continue
        candidates.append(text)
        if len(candidates) >= max(1, int(max_items)):
            break
    return candidates


def _tmdb_fetch_tv_detail(api_key: str, tv_id: str, language: str = "zh-CN") -> Optional[dict]:
    key = (api_key or "").strip()
    if not key:
        return None
    try:
        tv_id_int = int(tv_id)
    except Exception:
        return None
    if tv_id_int <= 0:
        return None
    lang = str(language or "zh-CN").strip() or "zh-CN"
    cache_key = ("tv", str(tv_id_int), lang)
    cached = _cache_get(_TMDB_TV_DETAIL_CACHE, _TMDB_TV_DETAIL_CACHE_LOCK, cache_key, TMDB_TV_DETAIL_CACHE_TTL_SECONDS)
    if isinstance(cached, dict):
        return cached
    url = f"https://api.themoviedb.org/3/tv/{tv_id_int}"
    params = {"api_key": key, "language": lang}
    try:
        resp = _requests_get(url, params=params, timeout=20, proxy_scope="service")
        data = resp.json() if int(getattr(resp, "status_code", 0) or 0) == 200 else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        return None
    _cache_set(_TMDB_TV_DETAIL_CACHE, _TMDB_TV_DETAIL_CACHE_LOCK, cache_key, data, max_items=_TMDB_TV_DETAIL_CACHE_MAX_ITEMS)
    return data


def _tmdb_fetch_tv_season_detail(api_key: str, tv_id: str, season: int, language: str = "zh-CN") -> Optional[dict]:
    key = (api_key or "").strip()
    if not key:
        return None
    try:
        tv_id_int = int(tv_id)
        season_int = int(season)
    except Exception:
        return None
    if tv_id_int <= 0 or season_int <= 0:
        return None
    lang = str(language or "zh-CN").strip() or "zh-CN"
    cache_key = ("tv-season", str(tv_id_int), str(season_int), lang)
    cached = _cache_get(_TMDB_TV_DETAIL_CACHE, _TMDB_TV_DETAIL_CACHE_LOCK, cache_key, TMDB_TV_DETAIL_CACHE_TTL_SECONDS)
    if isinstance(cached, dict):
        return cached
    url = f"https://api.themoviedb.org/3/tv/{tv_id_int}/season/{season_int}"
    params = {"api_key": key, "language": lang}
    try:
        resp = _requests_get(url, params=params, timeout=20, proxy_scope="service")
        data = resp.json() if int(getattr(resp, "status_code", 0) or 0) == 200 else None
    except Exception:
        data = None
    if not isinstance(data, dict):
        return None
    _cache_set(_TMDB_TV_DETAIL_CACHE, _TMDB_TV_DETAIL_CACHE_LOCK, cache_key, data, max_items=_TMDB_TV_DETAIL_CACHE_MAX_ITEMS)
    return data


def _parse_tmdb_date(raw: str) -> Optional[datetime.date]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text)
    except Exception:
        return None


def _tmdb_expected_episode_count_for_season(season_detail: Optional[dict], *, only_aired: bool = True) -> Optional[int]:
    if not isinstance(season_detail, dict):
        return None
    episodes = season_detail.get("episodes")
    if isinstance(episodes, list):
        episode_list = [ep for ep in episodes if isinstance(ep, dict)]
        if not only_aired:
            return len(episode_list)
        today = datetime.datetime.now(datetime.timezone.utc).date()
        aired_count = 0
        has_known_air_date = False
        for ep in episode_list:
            air_date = _parse_tmdb_date(ep.get("air_date") or "")
            if air_date is not None:
                has_known_air_date = True
            if air_date and air_date <= today:
                aired_count += 1
        if has_known_air_date:
            return aired_count
        # No per-episode air dates means we cannot safely infer "already aired" count.
        # In only_aired mode, prefer unknown over false positives.
        season_air = _parse_tmdb_date(season_detail.get("air_date") or "")
        if season_air and season_air > today:
            return 0
        return None

    episode_count = season_detail.get("episode_count")
    try:
        episode_count = int(episode_count)
    except Exception:
        episode_count = None
    if episode_count is None:
        return None
    if not only_aired:
        return max(0, episode_count)
    season_air = _parse_tmdb_date(season_detail.get("air_date") or "")
    if season_air and season_air > datetime.datetime.now(datetime.timezone.utc).date():
        return 0
    # When only_aired=True and TMDB doesn't provide per-episode air dates,
    # episode_count is often the full planned season size, not aired count.
    return None


def _merge_tmdb_ids(tv_ids: list, movie_ids: list, limit: int = 30) -> list:
    tv_list = [str(x) for x in (tv_ids or []) if str(x)]
    movie_list = [str(x) for x in (movie_ids or []) if str(x)]
    merged = []
    seen = set()
    max_len = max(len(tv_list), len(movie_list))
    for idx in range(max_len):
        if idx < len(tv_list):
            tid = tv_list[idx]
            if tid not in seen:
                seen.add(tid)
                merged.append(tid)
                if limit > 0 and len(merged) >= limit:
                    break
        if idx < len(movie_list):
            mid = movie_list[idx]
            if mid not in seen:
                seen.add(mid)
                merged.append(mid)
                if limit > 0 and len(merged) >= limit:
                    break
    return merged


def _normalize_hdhive_test_slug(raw: str) -> str:
    text = (raw or '').strip()
    if not text:
        return ""
    try:
        import telegram_monitor as tg_monitor
        slug = tg_monitor._extract_hdhive_slug(text)
        if slug:
            return slug
    except Exception:
        pass
    try:
        if '://' in text:
            from urllib.parse import urlparse
            parsed = urlparse(text)
            path = parsed.path or ""
            if path:
                return path.rstrip('/').split('/')[-1]
    except Exception:
        pass
    return text.rstrip('/').split('/')[-1]


def _remember_hdhive_cached_unlocked_url(
    slug: str,
    resolved_url: str,
    *,
    requested_seasons: Optional[list] = None,
    title: str = "",
    episode_hint_text: str = "",
) -> None:
    slug = _normalize_hdhive_test_slug(slug or "")
    normalized_url = str(resolved_url or "").strip()
    if normalized_url and not normalized_url.startswith("http"):
        normalized_url = ""
    if not slug or not normalized_url:
        return
    try:
        import telegram_monitor as tg_monitor
        title_text = str(title or "").strip()
        hint_text = str(episode_hint_text or "").strip()
        marker = ""
        for marker_source in (title_text, hint_text):
            if not marker_source:
                continue
            try:
                marker = str(tg_monitor._extract_hdhive_episode_marker(marker_source) or "").strip()
            except Exception:
                marker = ""
            if marker:
                break
        if not marker:
            marker = _format_season_label(requested_seasons or [])
        if not marker and title_text:
            marker = _format_season_label(_extract_season_candidates(title_text))
        tg_monitor._set_hdhive_unlock_episode_entry(
            slug,
            episode_marker=marker,
            title=title_text,
            resolved_url=normalized_url,
        )
    except Exception:
        return


def _test_hdhive_cookie(base_url: str, cookie: str, *, _allow_set_cookie_refresh: bool = True) -> dict:
    base_url = (base_url or "https://hdhive.com").rstrip('/')
    cookie = _normalize_hdhive_cookie(cookie or '')
    if not cookie:
        return {"success": False, "status": "missing", "message": "未配置 Cookie"}

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Origin": base_url,
        "Referer": f"{base_url}/",
        "Cookie": cookie,
    }

    checks = [
        ("home", f"{base_url}/"),
        ("profile", f"{base_url}/profile"),
        ("points", f"{base_url}/go-api/customer/points"),
        ("info", f"{base_url}/go-api/customer/info"),
        ("user", f"{base_url}/go-api/customer"),
    ]
    details = []
    set_cookie_pairs = {}
    saw_reachable_response = False
    saw_transient_site_issue = False
    saw_login_required = False
    for name, url in checks:
        try:
            resp = _requests_get(url, timeout=15, headers=headers, proxy_scope="service")
        except Exception as e:
            details.append(f"{name}: {type(e).__name__}")
            saw_transient_site_issue = True
            continue
        status_code = int(getattr(resp, "status_code", 0) or 0)
        details.append(f"{name}:{status_code}")
        set_cookie_pairs.update(_extract_hdhive_set_cookie_pairs(resp))
        text = resp.text or ''
        content_type = resp.headers.get('Content-Type', '')
        if _hdhive_cookie_response_is_site_issue(status_code, text):
            saw_transient_site_issue = True
            continue
        saw_reachable_response = True
        if 'application/json' in content_type or text.strip().startswith('{'):
            try:
                data = resp.json()
            except Exception:
                data = None
            if isinstance(data, dict):
                points = _extract_points_from_payload(data)
                if points is not None:
                    details.append(f"points={points}")
                    return _build_hdhive_cookie_test_success(
                        f"Cookie 有效 (账户积分: {points})",
                        details,
                        cookie,
                        set_cookie_pairs,
                    )
                if data.get('success') is True:
                    return _build_hdhive_cookie_test_success(
                        "Cookie 有效 (API 成功)",
                        details,
                        cookie,
                        set_cookie_pairs,
                    )
                msg = str(data.get('message') or data.get('description') or '')
                if _hdhive_cookie_payload_requires_login(data, status_code, msg):
                    saw_login_required = True
                    continue
                if data.get('data') is not None or data.get('user') is not None:
                    return _build_hdhive_cookie_test_success(
                        "Cookie 有效 (API 返回数据)",
                        details,
                        cookie,
                        set_cookie_pairs,
                    )
        else:
            points = _extract_hdhive_current_points_from_html(text)
            if points is not None:
                details.append(f"points={points}")
                return _build_hdhive_cookie_test_success(
                    f"Cookie 有效 (页面积分: {points})",
                    details,
                    cookie,
                    set_cookie_pairs,
                )
            if any(token in text for token in ("退出登录", "个人中心", "账户中心", "logout")):
                return _build_hdhive_cookie_test_success(
                    "Cookie 可能有效 (页面已登录)",
                    details,
                    cookie,
                    set_cookie_pairs,
                )
            if _hdhive_cookie_text_requires_login(text):
                saw_login_required = True

    points = _hdhive_fetch_points(base_url, cookie)
    if points is not None:
        details.append(f"points={points}")
        return _build_hdhive_cookie_test_success(
            f"Cookie 有效 (账户积分: {points})",
            details,
            cookie,
            set_cookie_pairs,
        )

    if _allow_set_cookie_refresh and set_cookie_pairs:
        refreshed_cookie = _merge_hdhive_cookie_header(cookie, set_cookie_pairs)
        if refreshed_cookie and not _hdhive_cookie_headers_equivalent(cookie, refreshed_cookie):
            retry = _test_hdhive_cookie(
                base_url,
                refreshed_cookie,
                _allow_set_cookie_refresh=False,
            )
            if isinstance(retry, dict) and retry.get("success") is True:
                retry_details = list(details)
                retry_details.append("set-cookie refresh validated")
                retry_details.extend(retry.get("details") or [])
                retry["details"] = retry_details
                retry["cookie_refreshed"] = True
                retry["refreshed_cookie"] = refreshed_cookie
                retry["message"] = f"{retry.get('message') or 'Cookie 有效'}；已获取新的 Cookie"
                return retry

    if not saw_reachable_response and saw_transient_site_issue:
        return {
            "success": False,
            "status": "site_error",
            "message": "HDHive 站点不可达或被风控拦截，暂不判定 Cookie 失效",
            "details": details,
        }

    if saw_transient_site_issue and not saw_login_required:
        return {
            "success": False,
            "status": "site_error",
            "message": "HDHive 部分接口不可达或被风控拦截，暂不判定 Cookie 失效",
            "details": details,
        }

    if saw_login_required:
        return {
            "success": False,
            "status": "invalid",
            "message": "Cookie 已失效（站点可访问但要求重新登录）",
            "details": details,
        }

    return {"success": False, "status": "invalid", "message": "Cookie 无效或登录失效", "details": details}


def _parse_target_user_ids(raw) -> list:
    if raw is None:
        return []
    items = []
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        text = str(raw)
        items = re.split(r'[\n,]+', text)
    result = []
    for item in items:
        s = str(item or '').strip()
        if not s:
            continue
        if s.lstrip('-').isdigit():
            try:
                result.append(int(s))
                continue
            except Exception:
                pass
        result.append(s)
    return result


def _resolve_client_ip(req) -> str:
    try:
        forwarded = (req.headers.get('X-Forwarded-For') or '').strip()
        if forwarded:
            return forwarded.split(',')[0].strip() or (req.remote_addr or 'unknown')
        return req.remote_addr or 'unknown'
    except Exception:
        return 'unknown'


def _check_public_rate_limit(req, cfg: dict) -> Tuple[bool, int]:
    if not isinstance(cfg, dict):
        return True, 0
    enabled = bool(cfg.get("enabled", True))
    if not enabled:
        return True, 0
    try:
        window_seconds = int(cfg.get("window_seconds", 300) or 300)
    except Exception:
        window_seconds = 300
    try:
        max_requests = int(cfg.get("max_requests", 3) or 3)
    except Exception:
        max_requests = 3

    window_seconds = max(10, min(window_seconds, 24 * 60 * 60))
    max_requests = max(1, min(max_requests, 100))

    ip = _resolve_client_ip(req)
    now = time.time()
    cutoff = now - window_seconds

    with _PUBLIC_RATE_LIMIT_LOCK:
        history = _PUBLIC_RATE_LIMIT_CACHE.get(ip, [])
        history = [ts for ts in history if ts >= cutoff]
        if len(history) >= max_requests:
            oldest = min(history) if history else now
            retry_after = int(max(1, window_seconds - (now - oldest)))
            _PUBLIC_RATE_LIMIT_CACHE[ip] = history
            return False, retry_after
        history.append(now)
        _PUBLIC_RATE_LIMIT_CACHE[ip] = history

    return True, 0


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


def _wait_for_hdhive_open_api_slot(url: str, api_key: str, *, max_requests: Optional[int] = None) -> None:
    cap = (
        _normalize_self_service_open_api_rate_limit_per_minute(max_requests, default=_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS)
        if max_requests is not None else
        _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS
    )
    cap = max(1, min(cap, _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS))
    while True:
        wait_seconds = _reserve_hdhive_open_api_slot(url, api_key, max_requests=cap)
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


def _parse_retry_after_seconds(value, default_seconds: int = 20) -> int:
    text = str(value or "").strip()
    if not text:
        return int(default_seconds)
    try:
        retry_after = int(float(text))
    except Exception:
        retry_after = int(default_seconds)
    return max(1, min(retry_after, 300))


def _open_api_resource_query_negative_cacheable(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    if resp.get("success") is True:
        return False
    code = str(resp.get("code") or "").strip().lower()
    # Cache deterministic business errors only; skip network/429 transient failures.
    return code in ("400", "404", "not_found", "bad_request", "invalid_argument")


def _describe_hdhive_open_api_failure(resp: dict) -> str:
    if not isinstance(resp, dict):
        return "原因: Open API 返回异常响应"
    code = str(resp.get("code") or "").strip()
    message = str(resp.get("description") or resp.get("message") or "").strip()
    compact = re.sub(r"\s+", " ", message)[:120]
    code_lower = code.lower()
    msg_lower = compact.lower()
    suffix = f"（{compact}）" if compact else (f"（code={code}）" if code else "")

    if code == "429" or "rate limit" in msg_lower or "冷却" in compact or "过于频繁" in compact:
        return f"原因: Open API 风控/冷却{suffix}"
    if code == "NETWORK_ERROR":
        return f"原因: Open API 网络异常{suffix}"
    if "cloudflare" in msg_lower or "attention required" in msg_lower:
        return f"原因: HDHive 被风控/Cloudflare 拦截{suffix}"
    if code.startswith("5"):
        return f"原因: HDHive 服务异常{suffix}"
    if _open_api_resource_query_negative_cacheable(resp):
        return f"原因: Open API 参数无效或资源不存在{suffix}"
    return f"原因: Open API 查询失败{suffix}"


def _hdhive_open_api_failure_is_transient(resp: dict) -> bool:
    if not isinstance(resp, dict):
        return False
    code = str(resp.get("code") or "").strip()
    message = str(resp.get("description") or resp.get("message") or "").strip()
    lower_message = message.lower()
    return (
        code == "429"
        or code == "NETWORK_ERROR"
        or code.startswith("5")
        or "rate limit" in lower_message
        or "冷却" in message
        or "过于频繁" in message
        or "cloudflare" in lower_message
        or "attention required" in lower_message
    )


def _dedupe_detail_lines(lines: list, max_items: int = 4) -> list:
    deduped = []
    seen = set()
    for item in lines or []:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        deduped.append(text)
        if len(deduped) >= max_items:
            break
    return deduped


def _hdhive_open_api_request(
    method: str,
    url: str,
    api_key: str,
    json_body: dict = None,
    timeout: int = 20,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
) -> dict:
    headers = {
        "X-API-Key": api_key,
        "Accept": "application/json",
    }
    if method.upper() in ("POST", "PATCH"):
        headers["Content-Type"] = "application/json"
    local_cap = _normalize_self_service_open_api_rate_limit_per_minute(
        local_rate_limit_per_minute,
        default=_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    )
    local_cap = max(1, min(local_cap, _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS))
    backoff_seconds = _get_hdhive_open_api_backoff_seconds(url, api_key)
    if backoff_seconds > 0:
        return {"success": False, "code": "429", "message": f"Open API 冷却中，请 {backoff_seconds} 秒后重试"}
    max_attempts = 2
    for attempt in range(max_attempts):
        _wait_for_hdhive_open_api_slot(url, api_key, max_requests=local_cap)
        try:
            resp = _requests_request(method, url, headers=headers, json=json_body, timeout=timeout, proxy_scope="service")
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
            code = str(data.get("code") or "").strip()
            if code == "429":
                retry_after = _parse_retry_after_seconds(
                    data.get("retry_after_seconds") or (getattr(resp, "headers", {}) or {}).get("Retry-After"),
                    default_seconds=20,
                )
                _set_hdhive_open_api_backoff(url, api_key, retry_after)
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


def _normalize_hdhive_open_api_resource_query(media_type: str, tmdb_id: str) -> tuple[str, str]:
    mt = str(media_type or "").strip().lower()
    tid = str(tmdb_id or "").strip()
    if ":" in tid:
        maybe_mt, maybe_tid = tid.split(":", 1)
        maybe_mt = maybe_mt.strip().lower()
        maybe_tid = maybe_tid.strip()
        if maybe_mt in ("movie", "tv") and maybe_tid:
            if mt not in ("movie", "tv"):
                mt = maybe_mt
            tid = maybe_tid
    return mt, tid


def _hdhive_open_api_resources(
    base_url: str,
    api_key: str,
    media_type: str,
    tmdb_id: str,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
) -> dict:
    normalized_media_type, normalized_tmdb_id = _normalize_hdhive_open_api_resource_query(media_type, tmdb_id)
    if normalized_media_type not in ("movie", "tv") or not re.fullmatch(r"\d+", normalized_tmdb_id or ""):
        return {
            "success": False,
            "code": "400",
            "message": "Open API 资源查询参数无效，已跳过请求",
            "local_validation": True,
        }
    cache_key = (
        str(base_url or "").rstrip("/").lower(),
        normalized_media_type,
        normalized_tmdb_id,
    )
    cached = _cache_get(
        _OPEN_API_RESOURCES_CACHE,
        _OPEN_API_RESOURCES_CACHE_LOCK,
        cache_key,
        OPEN_API_RESOURCES_CACHE_TTL_SECONDS,
    )
    if isinstance(cached, dict):
        return cached
    cached_negative = _cache_get(
        _OPEN_API_RESOURCES_NEGATIVE_CACHE,
        _OPEN_API_RESOURCES_NEGATIVE_CACHE_LOCK,
        cache_key,
        OPEN_API_RESOURCES_NEGATIVE_CACHE_TTL_SECONDS,
    )
    if isinstance(cached_negative, dict):
        return cached_negative
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/resources/{normalized_media_type}/{normalized_tmdb_id}"
    resp = _hdhive_open_api_request(
        "GET",
        url,
        api_key,
        local_rate_limit_per_minute=local_rate_limit_per_minute,
    )
    if isinstance(resp, dict) and resp.get("success") is True:
        data = resp.get("data")
        if isinstance(data, list) and data:
            _cache_set(
                _OPEN_API_RESOURCES_CACHE,
                _OPEN_API_RESOURCES_CACHE_LOCK,
                cache_key,
                resp,
                max_items=_OPEN_API_RESOURCES_CACHE_MAX_ITEMS,
            )
    elif _open_api_resource_query_negative_cacheable(resp):
        _cache_set(
            _OPEN_API_RESOURCES_NEGATIVE_CACHE,
            _OPEN_API_RESOURCES_NEGATIVE_CACHE_LOCK,
            cache_key,
            resp,
            max_items=_OPEN_API_RESOURCES_NEGATIVE_CACHE_MAX_ITEMS,
        )
    return resp


def _hdhive_open_api_ping(base_url: str, api_key: str, *, local_rate_limit_per_minute: Optional[int] = None) -> dict:
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/ping"
    return _hdhive_open_api_request(
        "GET",
        url,
        api_key,
        local_rate_limit_per_minute=local_rate_limit_per_minute,
    )


def _hdhive_open_api_unlock(
    base_url: str,
    api_key: str,
    slug: str,
    *,
    local_rate_limit_per_minute: Optional[int] = None,
) -> dict:
    api_base = base_url.rstrip("/") + "/api/open"
    url = f"{api_base}/resources/unlock"
    return _hdhive_open_api_request(
        "POST",
        url,
        api_key,
        json_body={"slug": slug},
        local_rate_limit_per_minute=local_rate_limit_per_minute,
    )


def _hdhive_open_api_extract_unlock_points(data: dict) -> Optional[int]:
    if not isinstance(data, dict):
        return None
    for key in ("unlock_points", "unlockPoints", "points", "unlock_point", "unlockPoint"):
        if key in data:
            try:
                return int(data.get(key))
            except Exception:
                return None
    unlock_info = data.get("unlock") if isinstance(data.get("unlock"), dict) else None
    if unlock_info:
        for key in ("points", "unlock_points", "unlockPoints"):
            if key in unlock_info:
                try:
                    return int(unlock_info.get(key))
                except Exception:
                    return None
    return None


def _hdhive_cookie_query_unlock_points(slug: str, cookie: str) -> Optional[int]:
    if not slug or not cookie:
        return None
    try:
        import telegram_monitor as tg_monitor
    except Exception:
        return None
    try:
        cookie_header = tg_monitor._normalize_hdhive_cookie(cookie)
    except Exception:
        cookie_header = cookie
    try:
        info = tg_monitor._hdhive_go_api_get_url_info_sync(cookie_header, slug)
    except Exception:
        info = None
    if isinstance(info, dict):
        if info.get("__unlock_points") is not None:
            try:
                return int(info.get("__unlock_points"))
            except Exception:
                return None
        if info.get("unlock_points") is not None:
            try:
                return int(info.get("unlock_points"))
            except Exception:
                return None
    return None


def _resource_unlock_points(item: dict) -> Optional[int]:
    if not isinstance(item, dict):
        return None
    pts = item.get("unlock_points")
    if pts is None:
        return None
    try:
        return int(pts)
    except Exception:
        return None


def _sort_hdhive_resources(resources: list, *, resolution_preference: str = "") -> list:
    if not resources:
        return []

    def _score(item):
        points = _resource_unlock_points(item)
        unlocked = bool(item.get("is_unlocked", False))
        official = bool(item.get("is_official", False))
        resolution_match = _resource_match_resolution(item, resolution_preference) if resolution_preference else None
        resolution_rank = 0 if resolution_match is True else (1 if resolution_match is None else 2)
        pack_rank = _pansou_pack_sort_key(item)
        return (
            0 if unlocked else 1,
            resolution_rank,
            *pack_rank,
            0 if official else 1,
            points if points is not None else 999999,
        )

    return sorted(resources, key=_score)


def _prioritize_hdhive_candidates(
    candidates: list,
    *,
    base_url: str,
    open_api_key: str = "",
    cookie: str = "",
    season: Optional[int] = None,
    season_strict: bool = False,
    resolution_preference: str = "",
    max_items: int = 10,
) -> list:
    if not candidates:
        return []
    seen = set()
    uniq = []
    for item in candidates:
        if item in seen:
            continue
        seen.add(item)
        uniq.append(item)
    candidates = uniq

    season_list = []
    if isinstance(season, int):
        season_list = [season]
    elif isinstance(season, (list, tuple, set)):
        for s in season:
            try:
                s_val = int(s)
            except Exception:
                continue
            if s_val > 0:
                season_list.append(s_val)
    scored = []
    limit = min(len(candidates), max(1, int(max_items)))
    for idx, cand in enumerate(candidates):
        official = None
        unlocked = None
        points = None
        season_match = None
        resolution_match = None
        if idx < limit:
            slug = _normalize_hdhive_test_slug(cand)
            if slug:
                if isinstance(cand, dict):
                    official = bool(cand.get("is_official", False))
                    unlocked = bool(cand.get("already_owned") or cand.get("is_unlocked"))
                    points = _hdhive_open_api_extract_unlock_points(cand)
                    if season_list:
                        season_match = _resource_match_seasons(cand, season_list)
                    if resolution_preference:
                        resolution_match = _resource_match_resolution(cand, resolution_preference)
                if points is None and cookie:
                    try:
                        points = _hdhive_cookie_query_unlock_points(slug, cookie)
                    except Exception:
                        points = None
        if resolution_match is None and resolution_preference:
            resolution_match = _text_match_resolution(cand, resolution_preference)
        scored.append((idx, cand, official, unlocked, points, season_match, resolution_match))

    def _score(item):
        idx, _cand, official, unlocked, points, season_match, resolution_match = item
        official_rank = 0 if official is True else (1 if official is False else 2)
        unlocked_rank = 0 if unlocked is True else (1 if unlocked is False else 2)
        season_rank = 0 if season_match is True else (1 if season_match is None else 2)
        resolution_rank = 0 if resolution_match is True else (1 if resolution_match is None else 2)
        points_rank = points if isinstance(points, int) else 999999
        return (unlocked_rank, season_rank, resolution_rank, official_rank, points_rank, idx)

    if season_list:
        matched = [item for item in scored if item[5] is True]
        if matched:
            scored = matched
        elif season_strict:
            # When resources have no season metadata at all, keep them as a
            # soft fallback instead of hard-failing the whole request.
            unknown = [item for item in scored if item[5] is None]
            if unknown:
                scored = unknown
            else:
                return []
    if resolution_preference:
        matched = [item for item in scored if item[6] is True]
        if matched:
            scored = matched
    scored.sort(key=_score)
    return [item[1] for item in scored]


def _pick_hdhive_resource(resources: list, threshold: int) -> dict:
    if not resources:
        return {}

    resources_sorted = _sort_hdhive_resources(resources)
    # Prefer already unlocked
    for item in resources_sorted:
        if item.get("is_unlocked"):
            return item
    # Then affordable
    for item in resources_sorted:
        points = _resource_unlock_points(item)
        if points is None:
            continue
        if points <= threshold:
            return item
    return {}


def _format_resource_line(item: dict) -> str:
    title = item.get("title") or "-"
    points = _resource_unlock_points(item)
    unlocked = "已解锁" if item.get("is_unlocked") else (f"{points}积分" if points is not None else "未知积分")
    official = "官方" if item.get("is_official") else "普通"
    resolution = ",".join(item.get("video_resolution") or [])
    return f"{title} | {unlocked} | {official} | {resolution}"


def _resource_display_text(value, max_len: int = 160) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        text = value.strip()
    elif isinstance(value, (list, tuple, set)):
        parts = [_resource_display_text(item, max_len=max_len) for item in value]
        text = " / ".join([part for part in parts if part])
    elif isinstance(value, dict):
        text = ""
    else:
        text = str(value).strip()
    if max_len > 0 and len(text) > max_len:
        text = text[: max_len - 3] + "..."
    return text


def _resource_title(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    for key in ("title", "resource_title", "name", "resource_name", "release_name", "subtitle"):
        text = _resource_display_text(item.get(key), max_len=220)
        if text:
            return text
    return ""


def _resource_source_label(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    provider = str(item.get("provider") or item.get("_provider") or "").strip().lower()
    source_marker = str(item.get("_source") or "").strip().lower()
    source = _resource_display_text(
        item.get("source")
        or item.get("source_title")
        or item.get("channel")
        or item.get("plugin"),
        max_len=80,
    )
    source_norm = source.strip().lower()
    if provider == "pansou" or source_marker == "pansou":
        if source and source_norm not in {"pansou", "pan sou"}:
            return f"PanSou / {source}"
        return "PanSou"
    if provider == "hdhive" or source_marker in {"hdhive", "hdhive_site", "tmdb", "keyword", "open_api"}:
        return "影巢"
    return source


def _resource_query_match_score(item: dict, query_texts: list) -> int:
    if not isinstance(item, dict):
        return 0
    title_norm = _normalize_title_for_match(_resource_title(item))
    if not title_norm:
        return 0
    best = 0
    for text in query_texts or []:
        norm = _normalize_title_for_match(text)
        if not norm:
            continue
        if norm == title_norm:
            best = max(best, 4)
            continue
        if norm in title_norm:
            best = max(best, 3)
            continue
    return best


def _resource_collect_meta_text(
    item: dict,
    *,
    exact_keys=(),
    contains_tokens=(),
    max_items: int = 4,
    max_len: int = 320,
) -> str:
    if not isinstance(item, dict):
        return ""

    exact = {str(key or "").strip().lower() for key in (exact_keys or ()) if str(key or "").strip()}
    contains = tuple(str(token or "").strip().lower() for token in (contains_tokens or ()) if str(token or "").strip())
    found = []
    seen = set()

    def _add(value) -> None:
        text = _resource_display_text(value, max_len=max_len)
        if not text:
            return
        norm = text.strip().lower()
        if not norm or norm in seen:
            return
        seen.add(norm)
        found.append(text)

    def _match_key(key_name: str) -> bool:
        key = str(key_name or "").strip().lower()
        if not key:
            return False
        if key in exact:
            return True
        return any(token and token in key for token in contains)

    def _walk(node) -> None:
        if len(found) >= max_items:
            return
        if isinstance(node, dict):
            for child_key, child_value in node.items():
                key = str(child_key or "").strip().lower()
                if _match_key(key):
                    if isinstance(child_value, dict):
                        for nested_value in child_value.values():
                            _add(nested_value)
                    elif isinstance(child_value, (list, tuple, set)):
                        for nested_value in child_value:
                            _add(nested_value)
                    else:
                        _add(child_value)
                _walk(child_value)
                if len(found) >= max_items:
                    return
        elif isinstance(node, (list, tuple, set)):
            for child in node:
                _walk(child)
                if len(found) >= max_items:
                    return

    _walk(item)
    return "\n".join(found[:max_items])


def _build_hdhive_full_url(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    full_url = data.get("full_url") or ""
    if isinstance(full_url, str) and full_url.startswith("http"):
        return full_url
    url = data.get("url") or ""
    if isinstance(url, str) and url.startswith("http"):
        access_code = data.get("access_code")
        if isinstance(access_code, str) and access_code and access_code not in url:
            sep = "&" if "?" in url else "?"
            return f"{url}{sep}password={access_code}"
        return url
    return ""


def _normalize_pansou_cloud_type(raw) -> str:
    value = str(raw or "").strip().lower()
    aliases = {
        "115网盘": "115",
        "115云盘": "115",
        "123网盘": "123",
        "123云盘": "123",
        "quark": "quark",
        "夸克": "quark",
        "uc网盘": "uc",
        "阿里": "aliyun",
        "阿里云盘": "aliyun",
        "alipan": "aliyun",
        "百度": "baidu",
        "百度网盘": "baidu",
        "天翼": "tianyi",
        "天翼云盘": "tianyi",
        "移动": "mobile",
        "迅雷": "xunlei",
        "光鸭": "guangya",
        "磁力": "magnet",
        "电驴": "ed2k",
    }
    return aliases.get(value, value)


def _pansou_cloud_types_for_storage(configured: list, storage_mode: str) -> list:
    configured_types = [_normalize_pansou_cloud_type(item) for item in (configured or [])]
    configured_types = [item for item in configured_types if item]
    mode = _normalize_self_service_storage_mode(storage_mode)
    if mode == "115":
        return []
    if mode == "123":
        return []
    if mode == "115_123":
        return []
    if mode == "any":
        return []
    return configured_types


_PANSOU_NESTED_115_CACHE_LOCK = threading.Lock()
_PANSOU_NESTED_115_CACHE = {}
_PANSOU_NESTED_115_CACHE_TTL_SECONDS = 30 * 60


def _extract_pansou_115_urls_from_text(text: str) -> list:
    raw = str(text or "")
    if not raw:
        return []
    candidates = [
        raw,
        html.unescape(raw),
        unquote(raw),
        html.unescape(unquote(raw)),
    ]
    normalized_chunks = []
    for candidate in candidates:
        chunk = str(candidate or "")
        if not chunk:
            continue
        chunk = chunk.replace("\\/", "/").replace("\\u0026", "&").replace("\\u003d", "=")
        normalized_chunks.append(chunk)

    urls = []
    seen = set()
    pattern = re.compile(r"https?://[^\s\"'<>\\]+", re.IGNORECASE)
    for chunk in normalized_chunks:
        for match in pattern.finditer(chunk):
            url = html.unescape(unquote(match.group(0))).strip().rstrip(".,;，。；)")
            url = re.split(r"\s+", url, maxsplit=1)[0].strip()
            if not _is_115_url(url):
                continue
            if url in seen:
                continue
            seen.add(url)
            urls.append(url)
    return urls


def _pansou_detail_page_candidates(base_url: str, html_text: str) -> list:
    text = str(html_text or "")
    candidates = []
    seen = set()

    anchor_re = re.compile(
        r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",
        re.IGNORECASE | re.DOTALL,
    )
    for href, label_html in anchor_re.findall(text):
        label = re.sub(r"<[^>]+>", "", html.unescape(label_html or "")).strip()
        href = html.unescape(href or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        if (
            "查看链接" not in label
            and "查看资源" not in label
            and "点击跳转" not in label
            and "跳转" not in label
            and "115" not in label
            and not _is_115_url(href)
        ):
            continue
        absolute = urljoin(base_url, href)
        if absolute in seen:
            continue
        seen.add(absolute)
        candidates.append(absolute)

    for url in _extract_pansou_115_urls_from_text(text):
        if url not in seen:
            seen.add(url)
            candidates.append(url)
    return candidates[:8]


def _pansou_plain_text_from_html(html_text: str) -> str:
    text = str(html_text or "")
    if not text:
        return ""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(?:p|div|h[1-6]|li|tr)>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(unquote(text))
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _pansou_query_match_terms(keyword: str) -> list:
    raw = str(keyword or "").strip()
    terms = []

    def _add(value: str) -> None:
        value = str(value or "").strip()
        value = re.sub(r"\s+", " ", value)
        norm = _normalize_title_for_match(value)
        if len(norm) < 2:
            return
        if norm not in {_normalize_title_for_match(item) for item in terms}:
            terms.append(value)

    _add(raw)
    without_year = re.sub(r"[\(\[【]?\b(?:19|20)\d{2}\b[\)\]】]?", " ", raw)
    _add(without_year)
    without_media_type = re.sub(r"\b(?:movie|tv|film|drama)\b|电影|电视剧|剧集|综艺|动漫", " ", without_year, flags=re.IGNORECASE)
    _add(without_media_type)
    without_season = re.sub(r"\bS(?:eason)?\s*\d{1,2}\b|第\s*[一二三四五六七八九十百零两0-9]{1,3}\s*季", " ", without_media_type, flags=re.IGNORECASE)
    _add(without_season)
    return sorted(terms, key=lambda item: len(_normalize_title_for_match(item)), reverse=True)


def _pansou_text_matches_keyword(text: str, keyword: str) -> bool:
    body_norm = _normalize_title_for_match(_pansou_plain_text_from_html(text))
    if not body_norm:
        return False
    for term in _pansou_query_match_terms(keyword):
        norm = _normalize_title_for_match(term)
        if norm and norm in body_norm:
            return True
    return False


def _pansou_telegram_public_message_blocks(html_text: str) -> list:
    text = str(html_text or "")
    starts = [match.start() for match in re.finditer(r'<div\s+class="tgme_widget_message_wrap\b', text, re.IGNORECASE)]
    if not starts:
        return []
    starts.append(len(text))
    return [text[starts[idx]:starts[idx + 1]] for idx in range(len(starts) - 1)]


def _pansou_clean_detail_title(text: str, fallback: str = "") -> str:
    raw = html.unescape(unquote(str(text or ""))).strip()
    raw = re.sub(r"\s+", " ", raw)
    raw = re.sub(r"\s*[-_]+\s*", " ", raw)
    raw = raw.strip(" -_/\t\r\n")
    if not raw:
        return str(fallback or "").strip()
    return raw[:220]


def _pansou_detail_title_from_url(url: str, fallback: str = "") -> str:
    text = str(url or "").strip()
    if not text:
        return str(fallback or "").strip()
    text = text.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    slug = text.rsplit("/", 1)[-1] if "/" in text else text
    return _pansou_clean_detail_title(slug, fallback=fallback)


def _pansou_detail_title_from_html(html_text: str, fallback: str = "") -> str:
    text = str(html_text or "")
    for pattern in (
        r"(?is)<h1\b[^>]*>(.*?)</h1>",
        r"(?is)<title\b[^>]*>(.*?)</title>",
        r"(?is)<meta\b[^>]*(?:property|name)=[\"'](?:og:title|twitter:title|title)[\"'][^>]*content=[\"']([^\"']+)[\"']",
    ):
        match = re.search(pattern, text)
        if not match:
            continue
        title = _pansou_clean_detail_title(re.sub(r"<[^>]+>", " ", match.group(1) or ""), fallback="")
        if title:
            return title
    return _pansou_detail_title_from_url(fallback, fallback=fallback) if fallback else ""


def _pansou_cached_detail_title(url: str) -> str:
    key = str(url or "").strip()
    if not key:
        return ""
    with _PANSOU_NESTED_115_CACHE_LOCK:
        cached = _PANSOU_NESTED_115_CACHE.get(key)
        if not isinstance(cached, dict):
            return ""
        if (time.time() - float(cached.get("ts") or 0)) >= _PANSOU_NESTED_115_CACHE_TTL_SECONDS:
            return ""
        return str(cached.get("title") or "").strip()


def _pansou_pack_sort_key_from_text(text: str) -> tuple:
    blob = _pansou_clean_detail_title(text)
    compact = re.sub(r"\s+", "", blob).lower()
    complete = bool(
        re.search(r"(?:全|全集|完结|已完结)\d{1,3}集", compact)
        or re.search(r"(?:全集|完结|已完结)", compact)
    )
    updating = bool(re.search(r"更新(?:至|到)?\d{1,3}", compact) or re.search(r"更新\d{1,3}", compact))
    episode_score = 0
    for pattern in (
        r"全(\d{1,3})集",
        r"更新(?:至|到)?(\d{1,3})集",
        r"更新(\d{1,3})(?:至|到)(\d{1,3})集",
        r"(\d{1,3})[\/／](\d{1,3})集",
    ):
        for match in re.finditer(pattern, compact):
            nums = []
            for group in match.groups():
                try:
                    nums.append(int(group))
                except Exception:
                    pass
            if nums:
                episode_score = max(episode_score, max(nums))
    quality = 0
    if "4k" in compact:
        quality -= 2
    if "hdr" in compact:
        quality -= 1
    if "60帧" in compact or "60fps" in compact:
        quality -= 1
    size_score = 0
    for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(t|tb|g|gb)\b", blob, re.IGNORECASE):
        try:
            value = float(match.group(1))
        except Exception:
            continue
        unit = match.group(2).lower()
        if unit in ("t", "tb"):
            value *= 1024
        size_score = max(size_score, int(value * 100))
    return (
        0 if complete else 1,
        1 if updating else 0,
        -episode_score,
        quality,
        -size_score,
        compact,
    )


def _pansou_pack_sort_key(item) -> tuple:
    if isinstance(item, dict):
        text = " ".join(
            str(item.get(key) or "")
            for key in ("title", "resource_title", "release_name", "description", "full_url", "url")
        )
    else:
        text = str(item or "")
    return _pansou_pack_sort_key_from_text(text)


def _pansou_iter_strings(value, *, max_items: int = 200) -> list:
    found = []

    def _walk(node) -> None:
        if len(found) >= max_items:
            return
        if isinstance(node, str):
            if node.strip():
                found.append(node)
            return
        if isinstance(node, dict):
            for key, child in node.items():
                if isinstance(key, str) and key.strip():
                    found.append(key)
                    if len(found) >= max_items:
                        return
                _walk(child)
                if len(found) >= max_items:
                    return
            return
        if isinstance(node, (list, tuple, set)):
            for child in node:
                _walk(child)
                if len(found) >= max_items:
                    return

    _walk(value)
    return found[:max_items]


def _pansou_extract_urls_from_obj(value) -> list:
    seen = set()
    urls = []
    pattern = re.compile(r"https?://[^\s\"'<>\\]+", re.IGNORECASE)
    for text in _pansou_iter_strings(value):
        for match in pattern.finditer(str(text or "")):
            url = html.unescape(unquote(match.group(0))).strip().rstrip(".,;，。；)")
            url = re.split(r"\s+", url, maxsplit=1)[0].strip()
            if url and url not in seen:
                seen.add(url)
                urls.append(url)
    return urls


def _pansou_telegram_refs_from_obj(value) -> list:
    refs = []
    seen = set()
    strings = _pansou_iter_strings(value)
    joined = "\n".join(strings)
    for url in _pansou_extract_urls_from_obj(value):
        m = re.search(r"https?://t\.me/(?:s/)?([^/\s?#]+)/(\d+)", url, re.IGNORECASE)
        if m:
            key = (m.group(1), int(m.group(2)))
            if key not in seen:
                seen.add(key)
                refs.append({"peer": m.group(1), "message_id": int(m.group(2)), "url": url})
            continue
        m = re.search(r"https?://t\.me/c/(\d+)/(\d+)", url, re.IGNORECASE)
        if m:
            key = (f"-100{m.group(1)}", int(m.group(2)))
            if key not in seen:
                seen.add(key)
                refs.append({"peer": int(f"-100{m.group(1)}"), "message_id": int(m.group(2)), "url": url})

    usernames = []
    for m in re.finditer(r"@([A-Za-z0-9_]{4,64})", joined):
        username = m.group(1)
        if username.lower() not in {item.lower() for item in usernames}:
            usernames.append(username)

    id_values = []
    if isinstance(value, dict):
        def _walk_ids(node):
            if isinstance(node, dict):
                for key, child in node.items():
                    key_text = str(key or "").lower()
                    if any(token in key_text for token in ("message_id", "msg_id", "messageid", "msgid")):
                        try:
                            mid = int(str(child).strip())
                            if mid > 0 and mid not in id_values:
                                id_values.append(mid)
                        except Exception:
                            pass
                    _walk_ids(child)
            elif isinstance(node, (list, tuple, set)):
                for child in node:
                    _walk_ids(child)
        _walk_ids(value)

    for username in usernames[:4]:
        if username.lower() not in ("lsp115", "tpbox_bot", "sougou115") and "115" not in username:
            continue
        for mid in id_values[:4]:
            key = (username, mid)
            if key not in seen:
                seen.add(key)
                refs.append({"peer": username, "message_id": mid, "url": ""})
    return refs[:8]


def _fetch_telegram_message_button_urls(peer, message_id: int, *, timeout: int = 18) -> list:
    cfg = load_config()
    telegram_cfg = cfg.get("telegram") if isinstance(cfg.get("telegram"), dict) else {}
    api_id = os.environ.get("TELEGRAM_API_ID") or telegram_cfg.get("api_id")
    api_hash = os.environ.get("TELEGRAM_API_HASH") or telegram_cfg.get("api_hash")
    if not api_id or not api_hash or not message_id:
        return []
    session_name = telegram_cfg.get("session_name") or TELEGRAM_SESSION_NAME
    session_path = os.path.join(CONFIG_DIR, session_name)
    client_args = {
        "session": session_path,
        "api_id": int(api_id),
        "api_hash": api_hash,
    }
    proxy = _build_telethon_proxy_from_config(cfg)
    if proxy:
        client_args["proxy"] = proxy
    urls = []
    seen = set()
    client = TelegramClient(**client_args)
    try:
        client.connect()
        if not client.is_user_authorized():
            return []
        msg = client.get_messages(peer, ids=int(message_id))
        reply_markup = getattr(msg, "reply_markup", None)
        rows = getattr(reply_markup, "rows", None) if reply_markup else None
        for row in rows or []:
            for btn in getattr(row, "buttons", None) or []:
                btn_url = str(getattr(btn, "url", None) or "").strip()
                btn_text = str(getattr(btn, "text", None) or "").strip()
                if not btn_url:
                    continue
                if (
                    "查看资源" not in btn_text
                    and "查看链接" not in btn_text
                    and "点击跳转" not in btn_text
                    and "跳转" not in btn_text
                    and "115" not in btn_text
                    and not _is_115_url(btn_url)
                ):
                    continue
                if btn_url not in seen:
                    seen.add(btn_url)
                    urls.append(btn_url)
    except Exception:
        return []
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
    return urls[:8]


def _telegram_message_resource_button_urls(msg) -> list:
    urls = []
    seen = set()
    reply_markup = getattr(msg, "reply_markup", None)
    rows = getattr(reply_markup, "rows", None) if reply_markup else None
    for row in rows or []:
        for btn in getattr(row, "buttons", None) or []:
            btn_url = str(getattr(btn, "url", None) or "").strip()
            btn_text = str(getattr(btn, "text", None) or "").strip()
            if not btn_url:
                continue
            if (
                "查看资源" not in btn_text
                and "查看链接" not in btn_text
                and "点击跳转" not in btn_text
                and "跳转" not in btn_text
                and "115" not in btn_text
                and not _is_115_url(btn_url)
            ):
                continue
            if btn_url not in seen:
                seen.add(btn_url)
                urls.append(btn_url)
    return urls[:8]


def _pansou_expand_telegram_button_urls(link: dict) -> list:
    urls = []
    seen = set()
    for ref in _pansou_telegram_refs_from_obj(link):
        for url in _fetch_telegram_message_button_urls(ref.get("peer"), int(ref.get("message_id") or 0)):
            if url not in seen:
                seen.add(url)
                urls.append(url)
    return urls[:8]


def _search_telegram_resource_button_urls(peer: str, keyword: str, *, limit: int = 8) -> list:
    keyword = str(keyword or "").strip()
    if not keyword:
        return []
    cfg = load_config()
    telegram_cfg = cfg.get("telegram") if isinstance(cfg.get("telegram"), dict) else {}
    api_id = os.environ.get("TELEGRAM_API_ID") or telegram_cfg.get("api_id")
    api_hash = os.environ.get("TELEGRAM_API_HASH") or telegram_cfg.get("api_hash")
    if not api_id or not api_hash:
        return []
    session_name = telegram_cfg.get("session_name") or TELEGRAM_SESSION_NAME
    session_path = os.path.join(CONFIG_DIR, session_name)
    client_args = {
        "session": session_path,
        "api_id": int(api_id),
        "api_hash": api_hash,
    }
    proxy = _build_telethon_proxy_from_config(cfg)
    if proxy:
        client_args["proxy"] = proxy
    urls = []
    seen = set()
    client = TelegramClient(**client_args)
    try:
        client.connect()
        if not client.is_user_authorized():
            return []
        for msg in client.iter_messages(peer, search=keyword, limit=max(1, int(limit or 8))):
            for url in _telegram_message_resource_button_urls(msg):
                if url not in seen:
                    seen.add(url)
                    urls.append(url)
            if urls:
                break
    except Exception:
        return []
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
    return urls[:8]


def _search_telegram_public_resource_button_urls(peer: str, keyword: str, *, timeout: int = 12, max_results: int = 24) -> list:
    peer = str(peer or "").strip().lstrip("@")
    keyword = str(keyword or "").strip()
    if not peer or not keyword:
        return []
    try:
        max_results = int(max_results or 24)
    except Exception:
        max_results = 24
    max_results = max(1, min(max_results, 40))
    url = f"https://t.me/s/{quote(peer, safe='')}?q={quote_plus(keyword)}"
    try:
        resp = _requests_get(
            url,
            allow_redirects=True,
            timeout=timeout,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; tg-file-monitor/PanSou)",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
            proxy_scope="service",
        )
    except Exception:
        return []
    if not getattr(resp, "ok", False):
        return []
    text = getattr(resp, "text", "") or ""
    # Telegram public search may include the channel header and unrelated buttons.
    # Keep resource/detail links and let the next resolver verify whether they
    # actually contain a 115 share.  Do not require strict title matching here:
    # Lsp115 messages and detail pages often use aliases, punctuation variants,
    # or only put the final title on the detail page.
    result = []
    seen = set()
    blocks = _pansou_telegram_public_message_blocks(text)
    search_blocks = [block for block in blocks if _pansou_text_matches_keyword(block, keyword)]
    if not search_blocks:
        search_blocks = [text]
    for block in search_blocks:
        for candidate in _pansou_detail_page_candidates(getattr(resp, "url", url) or url, block):
            if candidate in seen:
                continue
            lower = candidate.lower()
            if _is_115_url(candidate) or "telegra.ph" in lower or "graph.org" in lower:
                seen.add(candidate)
                result.append(candidate)
    result.sort(key=lambda item: _pansou_pack_sort_key_from_text(_pansou_detail_title_from_url(item, fallback=keyword)))
    return result[:max_results]


def _pansou_build_resource_from_url(
    *,
    url: str,
    source_url: str = "",
    title: str = "",
    source: str = "pansou",
    password: str = "",
) -> dict:
    full_url = str(url or "").strip()
    raw_url = full_url
    if password and full_url.startswith(("http://", "https://")) and "password=" not in full_url and "pwd=" not in full_url:
        sep = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{sep}password={quote_plus(password)}"
    norm_cloud = "115" if _is_115_url(full_url) else ""
    detail_title = ""
    if source_url and not _is_115_url(source_url):
        detail_title = _pansou_cached_detail_title(source_url) or _pansou_detail_title_from_url(source_url, fallback="")
    title_text = str(title or "").strip() or detail_title or f"PanSou {norm_cloud or '资源'}"
    return {
        "title": title_text,
        "resource_title": title_text,
        "release_name": title_text,
        "full_url": full_url,
        "url": raw_url,
        "access_code": password,
        "source": source or "pansou",
        "provider": "pansou",
        "storage_type": norm_cloud,
        "tags": [item for item in ("PanSou", norm_cloud, source) if item],
        "description": "\n".join(part for part in (
            f"来源: {source}" if source else "",
            f"网盘: {norm_cloud}" if norm_cloud else "",
            f"详情页: {source_url}" if source_url and source_url != raw_url else "",
        ) if part),
        "already_owned": True,
        "is_unlocked": True,
        "unlock_points": 0,
    }


def _sort_pansou_resources(resources: list, keyword: str, cloud_types: list) -> list:
    if not resources:
        return []
    query_terms = _pansou_query_match_terms(keyword) or [keyword]
    preferred_clouds = [_normalize_pansou_cloud_type(item) for item in (cloud_types or []) if _normalize_pansou_cloud_type(item)]
    if not preferred_clouds:
        preferred_clouds = ["115", "123", "quark", "uc", "aliyun", "baidu", "tianyi", "xunlei"]

    def _cloud_rank(item: dict) -> int:
        storage = _normalize_pansou_cloud_type(item.get("storage_type") or item.get("type") or "")
        full_url = _build_hdhive_full_url(item)
        if full_url:
            if _is_115_url(full_url):
                storage = "115"
            elif _is_123_url(full_url):
                storage = "123"
        if storage in preferred_clouds:
            return preferred_clouds.index(storage)
        return len(preferred_clouds) + (0 if not storage else 1)

    def _source_rank(item: dict) -> int:
        source_blob = " ".join(str(item.get(key) or "") for key in ("source", "description", "release_name", "title"))
        lower = source_blob.lower()
        if "lsp115" in lower:
            return 0
        if "115" in lower:
            return 1
        return 2

    def _score(item: dict):
        full_url = _build_hdhive_full_url(item)
        query_score = _resource_query_match_score(item, query_terms)
        title_key = _normalize_title_for_match(_resource_title(item))
        return (
            -query_score,
            _cloud_rank(item),
            _source_rank(item),
            *_pansou_pack_sort_key(item),
            0 if full_url and _is_115_url(full_url) else 1,
            title_key,
            full_url,
        )

    return sorted([item for item in resources if isinstance(item, dict)], key=_score)


def _resolve_pansou_nested_115_urls(url: str, *, timeout: int = 10, expected_title: str = "") -> list:
    target = str(url or "").strip()
    if not target.startswith(("http://", "https://")):
        return []
    cache_key = target
    now = time.time()
    with _PANSOU_NESTED_115_CACHE_LOCK:
        cached = _PANSOU_NESTED_115_CACHE.get(cache_key)
        if cached and (now - float(cached.get("ts") or 0)) < _PANSOU_NESTED_115_CACHE_TTL_SECONDS:
            return list(cached.get("urls") or [])

    urls = []
    seen = set()

    def _remember(candidate: str) -> None:
        candidate = str(candidate or "").strip()
        if not _is_115_url(candidate) or candidate in seen:
            return
        seen.add(candidate)
        urls.append(candidate)

    try:
        resp = _requests_get(
            target,
            allow_redirects=True,
            timeout=timeout,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; tg-file-monitor/PanSou)",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
            proxy_scope="service",
        )
    except Exception:
        resp = None

    if resp is not None:
        _remember(getattr(resp, "url", ""))
        text = getattr(resp, "text", "") or ""
        detail_title = _pansou_detail_title_from_html(text, fallback=target)
        for found in _extract_pansou_115_urls_from_text(text):
            _remember(found)
        if not urls:
            for candidate in _pansou_detail_page_candidates(getattr(resp, "url", target) or target, text):
                if _is_115_url(candidate):
                    _remember(candidate)
                    continue
                try:
                    nested = _requests_get(
                        candidate,
                        allow_redirects=True,
                        timeout=timeout,
                        headers={"User-Agent": "Mozilla/5.0 (compatible; tg-file-monitor/PanSou)"},
                        proxy_scope="service",
                    )
                except Exception:
                    continue
                _remember(getattr(nested, "url", ""))
                nested_text = getattr(nested, "text", "") or ""
                for found in _extract_pansou_115_urls_from_text(nested_text):
                    _remember(found)
                if urls:
                    break
    else:
        detail_title = _pansou_detail_title_from_url(target)

    with _PANSOU_NESTED_115_CACHE_LOCK:
        _PANSOU_NESTED_115_CACHE[cache_key] = {"ts": now, "urls": list(urls), "title": detail_title}
        if len(_PANSOU_NESTED_115_CACHE) > 256:
            oldest = sorted(
                _PANSOU_NESTED_115_CACHE.items(),
                key=lambda kv: float((kv[1] or {}).get("ts") or 0),
            )[:64]
            for key, _ in oldest:
                _PANSOU_NESTED_115_CACHE.pop(key, None)
    return urls


def _pansou_search_resources(
    *,
    base_url: str,
    keyword: str,
    max_results: int,
    auth_token: str = "",
    cloud_types: Optional[list] = None,
    source_type: str = "all",
    plugins: Optional[list] = None,
    channels: Optional[list] = None,
    filter_include: Optional[list] = None,
    filter_exclude: Optional[list] = None,
    timeout: int = 16,
) -> tuple[list, str]:
    base = str(base_url or "").strip().rstrip("/")
    kw = str(keyword or "").strip()
    if not base:
        return [], "未配置 PanSou 地址"
    if not kw:
        return [], "缺少 PanSou 搜索关键词"
    source_type = str(source_type or "all").strip().lower()
    if source_type not in ("all", "tg", "plugin"):
        source_type = "all"
    body = {
        "kw": kw,
        "res": "merge",
        "src": source_type,
    }
    normalized_cloud_types = [_normalize_pansou_cloud_type(item) for item in (cloud_types or [])]
    normalized_cloud_types = [item for item in normalized_cloud_types if item]
    if normalized_cloud_types:
        body["cloud_types"] = normalized_cloud_types
    parsed_plugins = _parse_csv_tokens(plugins)
    parsed_channels = _parse_csv_tokens(channels)
    if parsed_plugins:
        body["plugins"] = parsed_plugins
    if parsed_channels:
        body["channels"] = parsed_channels
    include = _parse_csv_tokens(filter_include)
    exclude = _parse_csv_tokens(filter_exclude)
    if include or exclude:
        body["filter"] = {}
        if include:
            body["filter"]["include"] = include
        if exclude:
            body["filter"]["exclude"] = exclude

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "tg-file-monitor/PanSou",
    }
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    candidate_bases = [base]
    if re.search(r"://(?:127\.0\.0\.1|localhost)(?::\d+)?$", base, re.IGNORECASE):
        candidate_bases.append("http://pansou:8888")

    payload = None
    errors = []
    for candidate_base in candidate_bases:
        try:
            resp = _requests_post(
                f"{candidate_base}/api/search",
                json=body,
                headers=headers,
                timeout=timeout,
                proxy_scope="service",
            )
            if resp.status_code >= 400:
                errors.append(f"{candidate_base}: HTTP {resp.status_code}: {resp.text[:160]}")
                continue
            payload = resp.json()
            break
        except Exception as e:
            errors.append(f"{candidate_base}: {type(e).__name__}: {e}")
    if payload is None:
        return [], "PanSou 请求失败：" + "；".join(errors[:2])

    if not isinstance(payload, dict):
        return [], "PanSou 响应格式异常"
    payload_code = str(payload.get("code") or "0")
    if "code" in payload and payload_code not in ("0", ""):
        return [], str(payload.get("message") or "PanSou 搜索失败")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return [], "PanSou data 格式异常"

    merged = data.get("merged_by_type") if isinstance(data.get("merged_by_type"), dict) else {}
    resources = []
    seen = set()

    def _append_link(cloud_type: str, link: dict, source_title: str = "") -> None:
        if not isinstance(link, dict):
            return
        raw_urls = []
        primary_url = str(link.get("url") or "").strip()
        if primary_url:
            raw_urls.append(primary_url)
        for obj_url in _pansou_extract_urls_from_obj(link):
            if obj_url not in raw_urls:
                raw_urls.append(obj_url)
        for button_url in _pansou_expand_telegram_button_urls(link):
            if button_url not in raw_urls:
                raw_urls.append(button_url)
        password = str(link.get("password") or "").strip()
        norm_cloud = _normalize_pansou_cloud_type(cloud_type or link.get("type"))
        note = str(link.get("note") or link.get("work_title") or source_title or "").strip()
        source = str(link.get("source") or "").strip()
        dt = str(link.get("datetime") or "").strip()
        source_blob = " ".join([source, note, source_title] + _pansou_iter_strings(link, max_items=80))
        if (
            not any("115" in item or "resource" in item.lower() for item in raw_urls)
            and ("lsp115" in source_blob.lower() or "@lsp115" in source_blob.lower() or "115网盘资源分享频道" in source_blob)
        ):
            search_keyword = note or source_title or kw
            search_keyword = re.sub(r"\s+S\d{1,2}\b", "", str(search_keyword or ""), flags=re.IGNORECASE).strip()
            for button_url in _search_telegram_resource_button_urls("Lsp115", search_keyword, limit=8):
                if button_url not in raw_urls:
                    raw_urls.append(button_url)
            for button_url in _search_telegram_public_resource_button_urls("Lsp115", search_keyword, max_results=24):
                if button_url not in raw_urls:
                    raw_urls.append(button_url)
        raw_urls = [
            str(item or "").strip()
            for item in raw_urls
            if str(item or "").strip().startswith(("http://", "https://", "magnet:", "ed2k://"))
        ]
        if not raw_urls:
            return

        for url in raw_urls[:12]:
            current_cloud = norm_cloud
            should_expand_nested_115 = (
                url.startswith(("http://", "https://"))
                and not _is_115_url(url)
                and (
                    current_cloud == "115"
                    or "lsp115" in source_blob.lower()
                    or "115" in source_blob
                    or "查看资源" in source_blob
                    or "查看链接" in source_blob
                    or "点击跳转" in source_blob
                    or "跳转" in source_blob
                    or "telegra.ph" in url.lower()
                    or "graph.org" in url.lower()
                )
            )
            candidate_urls = [url]
            if should_expand_nested_115:
                nested_urls = _resolve_pansou_nested_115_urls(url, expected_title=note or source_title or kw)
                if nested_urls:
                    candidate_urls = nested_urls
                    current_cloud = "115"

            for candidate_url in candidate_urls:
                full_url = candidate_url
                if password and candidate_url.startswith(("http://", "https://")) and "password=" not in candidate_url and "pwd=" not in candidate_url:
                    sep = "&" if "?" in candidate_url else "?"
                    full_url = f"{candidate_url}{sep}password={quote_plus(password)}"
                key = (current_cloud, full_url)
                if key in seen:
                    continue
                seen.add(key)
                detail_title = ""
                if url and not _is_115_url(url):
                    detail_title = _pansou_cached_detail_title(url) or _pansou_detail_title_from_url(url, fallback="")
                title_text = detail_title or note or source_title or f"PanSou {current_cloud or '资源'}"
                resources.append({
                    "title": title_text,
                    "resource_title": title_text,
                    "release_name": title_text,
                    "full_url": full_url,
                    "url": candidate_url,
                    "access_code": password,
                    "source": source or "pansou",
                    "provider": "pansou",
                    "storage_type": current_cloud,
                    "tags": [item for item in ("PanSou", current_cloud, source) if item],
                    "description": "\n".join(part for part in (
                        f"来源: {source}" if source else "",
                        f"网盘: {current_cloud}" if current_cloud else "",
                        f"提取码: {password}" if password else "",
                        f"详情页: {url}" if candidate_url != url else "",
                        f"时间: {dt}" if dt else "",
                    ) if part),
                    "already_owned": True,
                    "is_unlocked": True,
                    "unlock_points": 0,
                })

    for cloud_type, links in merged.items():
        if not isinstance(links, list):
            continue
        for link in links:
            _append_link(str(cloud_type or ""), link)
            if len(resources) >= max(max_results * 4, max_results, 20):
                break

    if not resources:
        results = data.get("results") if isinstance(data.get("results"), list) else []
        for result in results:
            if not isinstance(result, dict):
                continue
            source_title = str(result.get("title") or "").strip()
            links = result.get("links") if isinstance(result.get("links"), list) else []
            if not links:
                _append_link(str(result.get("type") or ""), result, source_title=source_title)
                if len(resources) >= max(max_results * 4, max_results, 20):
                    break
                continue
            for link in links:
                enriched_link = dict(result)
                if isinstance(link, dict):
                    enriched_link.update(link)
                _append_link(str((link or {}).get("type") or result.get("type") or ""), enriched_link, source_title=source_title)
                if len(resources) >= max(max_results * 4, max_results, 20):
                    break

    has_requested_115 = "115" in normalized_cloud_types or not normalized_cloud_types
    lsp115_channel_enabled = (
        not parsed_channels
        or any(str(item or "").strip().lstrip("@").lower() == "lsp115" for item in parsed_channels)
    )
    if has_requested_115 and lsp115_channel_enabled:
        public_urls = []
        for search_keyword in [kw, re.sub(r"\s+S\d{1,2}\b", "", kw, flags=re.IGNORECASE).strip()]:
            if not search_keyword:
                continue
            for url in _search_telegram_public_resource_button_urls("Lsp115", search_keyword, max_results=24):
                if url not in public_urls:
                    public_urls.append(url)
        public_urls.sort(key=lambda item: _pansou_pack_sort_key_from_text(_pansou_detail_title_from_url(item, fallback=kw)))
        for detail_url in public_urls[:24]:
            nested_urls = [detail_url] if _is_115_url(detail_url) else _resolve_pansou_nested_115_urls(detail_url, expected_title=kw)
            resource_title = _pansou_cached_detail_title(detail_url) or _pansou_detail_title_from_url(detail_url, fallback=kw)
            for nested_url in nested_urls:
                if not _is_115_url(nested_url):
                    continue
                key = ("115", nested_url)
                if key in seen:
                    continue
                seen.add(key)
                resources.append(_pansou_build_resource_from_url(
                    url=nested_url,
                    source_url=detail_url,
                    title=resource_title,
                    source="Lsp115",
                ))
        if public_urls:
            _append_self_service_log([
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [INFO] pansou lsp115 public supplement keyword={kw} detail_urls={len(public_urls)} total_resources={len(resources)}"
            ])

    if not resources:
        type_label = "、".join(normalized_cloud_types)
        if type_label:
            return [], f"PanSou 未返回 {type_label} 资源（当前已按网盘类型过滤）"
        return [], "PanSou 未返回可解析资源链接"

    matched_resources = [
        item for item in resources
        if isinstance(item, dict) and _resource_query_match_score(item, _pansou_query_match_terms(kw) or [kw]) > 0
    ]
    if matched_resources:
        resources = matched_resources
    resources = _sort_pansou_resources(resources, kw, normalized_cloud_types)

    return resources[:max(max_results * 4, max_results, 20)], ""


def _resource_guess_storage_mode(item) -> str:
    hits = set()

    def _walk(value, key_name: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                _walk(child_value, str(child_key or "").lower())
            return
        if isinstance(value, (list, tuple, set)):
            for child in value:
                _walk(child, key_name)
            return
        if value is None:
            return
        text = str(value).strip()
        if not text:
            return
        lower = text.lower()
        if _is_115_url(lower) or lower in {"115", "115网盘", "115云盘"}:
            hits.add("115")
        if _is_123_url(lower) or lower in {"123", "123pan", "123网盘", "123云盘"}:
            hits.add("123")
        if "115网盘" in lower or "115云盘" in lower:
            hits.add("115")
        if "123pan" in lower or "123网盘" in lower or "123云盘" in lower:
            hits.add("123")
        # Known non-target providers; mark as "other" so we can skip expensive
        # detail probing when storage mode is strict (e.g. only 115).
        if (
            "quark" in lower or "夸克" in lower or
            "uc" == lower or "uc网盘" in lower or
            "189" in lower or "天翼" in lower or
            "aliyun" in lower or "alipan" in lower or "阿里云盘" in lower or
            "baidu" in lower or "百度网盘" in lower or
            "xunlei" in lower or "迅雷" in lower or
            "pikpak" in lower
        ):
            hits.add("other")
        if key_name in {"storage", "pan", "drive", "provider", "source", "cloud", "netdisk", "storage_type"}:
            if "115" in lower:
                hits.add("115")
            if "123" in lower:
                hits.add("123")
            if (
                "quark" in lower or "夸克" in lower or
                "uc" == lower or "uc网盘" in lower or
                "189" in lower or "天翼" in lower or
                "aliyun" in lower or "alipan" in lower or "阿里云盘" in lower or
                "baidu" in lower or "百度网盘" in lower or
                "xunlei" in lower or "迅雷" in lower or
                "pikpak" in lower
            ):
                hits.add("other")

    _walk(item)
    if "115" in hits and "123" in hits:
        return "115_123"
    if "115" in hits:
        return "115"
    if "123" in hits:
        return "123"
    if "other" in hits:
        return "other"
    return ""


def _storage_guess_matches_mode(guess: str, mode: str) -> bool:
    guess = (guess or "").lower()
    mode = (mode or "any").lower()
    if not guess or mode == "any":
        return True
    if mode == "115":
        return guess in {"115", "115_123"}
    if mode == "123":
        return guess in {"123", "115_123"}
    if mode == "115_123":
        return guess in {"115", "123", "115_123"}
    return True


def _storage_guess_label(guess: str) -> str:
    guess = (guess or "").lower()
    if guess == "115":
        return "115"
    if guess == "123":
        return "123"
    if guess == "115_123":
        return "115/123"
    if guess == "other":
        return "其它网盘"
    return "待解析"


def _match_state_label(value, true_label: str, false_label: str, unknown_label: str = "待判断") -> str:
    if value is True:
        return true_label
    if value is False:
        return false_label
    return unknown_label


def _build_self_service_interactive_resources(
    resources: list,
    *,
    base_url: str,
    open_api_key: str,
    requested_seasons: list,
    resolution_preference: str,
    dolby_preference: str,
    storage_mode: str,
    open_api_local_rate_limit_per_minute: Optional[int] = None,
) -> tuple[list, int, int]:
    built = []
    filtered_out = 0
    # Count of resources filtered out because target storage cannot be determined.
    unknown_storage_count = 0
    seen = set()

    for index, raw_item in enumerate(resources or [], start=1):
        if not isinstance(raw_item, dict):
            continue
        base_item = dict(raw_item)
        item_provider = str(base_item.get("provider") or base_item.get("_provider") or "").strip().lower()
        item_source = str(base_item.get("_source") or "").strip().lower()
        is_pansou_item = item_provider == "pansou" or item_source == "pansou"
        slug = str(base_item.get("slug") or "").strip()
        title = _resource_title(base_item)
        full_url_for_key = _build_hdhive_full_url(base_item)
        uniq_key = (
            f"pansou:{full_url_for_key}"
            if is_pansou_item and full_url_for_key
            else (slug or full_url_for_key or f"{index}:{title}")
        )
        if uniq_key in seen:
            continue
        seen.add(uniq_key)

        merged = dict(base_item)

        full_url = _build_hdhive_full_url(merged)
        url_storage_guess = ""
        if full_url:
            if _is_115_url(full_url):
                url_storage_guess = "115"
            elif _is_123_url(full_url):
                url_storage_guess = "123"

        storage_guess = _resource_guess_storage_mode(merged)
        if not storage_guess and url_storage_guess:
            storage_guess = url_storage_guess
        if url_storage_guess and not _storage_guess_matches_mode(url_storage_guess, storage_mode):
            filtered_out += 1
            continue
        if storage_guess and not _storage_guess_matches_mode(storage_guess, storage_mode):
            filtered_out += 1
            continue
        if not storage_guess and storage_mode != "any":
            unknown_storage_count += 1
            filtered_out += 1
            continue

        title = _resource_title(merged) or title or f"资源 {index}"
        points = _resource_unlock_points(merged)
        unlocked = bool(merged.get("already_owned") or merged.get("is_unlocked"))
        official = bool(merged.get("is_official"))
        resolution_text = _resource_display_text(merged.get("video_resolution"))
        tags_text = _resource_display_text(merged.get("tags") or merged.get("video_tags"))
        subtitle_text = _resource_display_text(merged.get("subtitle"))
        release_name = _resource_display_text(merged.get("release_name"))
        description = _resource_display_text(merged.get("description"), max_len=220)
        note_text = _resource_collect_meta_text(
            merged,
            exact_keys=(
                "description", "remark", "remarks", "summary", "overview", "content",
                "desc", "intro", "introduction", "note", "notes", "resource_desc",
                "resource_description", "resource_summary", "resource_overview",
                "resource_intro", "resource_note",
            ),
            contains_tokens=("remark", "summary", "overview", "description", "desc", "intro", "note", "content"),
            max_items=6,
            max_len=420,
        ) or description
        source_label = _resource_source_label(merged)
        season_match = _resource_match_seasons(merged, requested_seasons) if requested_seasons else None
        resolution_match = _resource_match_resolution(merged, resolution_preference) if resolution_preference else None
        is_dolby = _resource_is_dolby(merged)
        if dolby_preference == "exclude" and is_dolby:
            continue

        detail = _build_self_service_detail([
            f"状态: {'已拥有/已解锁' if unlocked else (f'{points} 积分' if points is not None else '积分未知')}",
            f"官方: {'是' if official else '否'}",
            f"来源: {source_label}" if source_label else "",
            f"网盘: {_storage_guess_label(storage_guess)}",
            f"分辨率: {resolution_text}" if resolution_text else "",
            f"标签: {tags_text}" if tags_text else "",
            f"季匹配: {_match_state_label(season_match, '匹配', '不匹配')}" if requested_seasons else "",
            f"分辨率匹配: {_match_state_label(resolution_match, '匹配', '不匹配')}" if resolution_preference else "",
            f"杜比: {'是' if is_dolby else '否'}",
            f"备注: {note_text}" if note_text else "",
            f"副标题: {subtitle_text}" if subtitle_text else "",
            f"发布名: {release_name}" if release_name else "",
            f"链接: {full_url}" if full_url else "",
            f"Slug: {slug}" if slug else "",
        ], max_lines=14, max_line_len=420)

        built.append({
            "slug": slug,
            "title": title,
            "summary": _format_resource_line(merged),
            "detail": detail,
            "note_text": note_text,
            "official": official,
            "unlocked": unlocked,
            "unlock_points": points,
            "resolution_text": resolution_text,
            "tags_text": tags_text,
            "season_match": season_match,
            "resolution_match": resolution_match,
            "is_dolby": is_dolby,
            "storage_guess": storage_guess,
            "storage_guess_label": _storage_guess_label(storage_guess),
            "source_label": source_label,
            "full_url": full_url,
            "last_action_status": "",
            "last_action_note": "",
            "last_action_at": 0,
        })

    if dolby_preference == "prefer" and built:
        built.sort(key=lambda item: (0 if item.get("is_dolby") else 1))

    return built, filtered_out, unknown_storage_count


def _is_115_url(url: str) -> bool:
    if not url:
        return False
    lower = str(url).lower()
    return ("115.com" in lower) or ("115cdn" in lower)


def _is_123_url(url: str) -> bool:
    if not url:
        return False
    lower = str(url).lower()
    return ("123pan.com" in lower) or ("123pan.cn" in lower)


def _build_self_service_detail(lines: list, max_lines: int = 8, max_line_len: int = 240) -> str:
    cleaned = []
    for item in (lines or []):
        text = str(item or '').strip()
        if not text:
            continue
        if len(text) > max_line_len:
            text = text[: max_line_len - 3] + "..."
        cleaned.append(text)
        if len(cleaned) >= max_lines:
            break
    return "\n".join(cleaned)


def _self_service_notify_result(target_ids: list, success: bool, detail: str = "", resolved: bool = False) -> None:
    if success:
        msg = "✅ 资源已入库，请等待3-5分钟后进入服务器观看。"
    elif resolved:
        msg = "⚠️ 已解析到资源链接，但入库失败。"
    else:
        msg = "❌ 资源未找到，请联系管理员。"
    detail = (detail or '').strip()
    if detail:
        msg = msg + "\n" + detail
    for tid in target_ids:
        _enqueue_message(tid, msg)
    return msg


def _self_service_notify_submit(target_ids: list, detail: str = "") -> None:
    msg = "📩 自助观影申请已提交，后台处理中。"
    detail = (detail or '').strip()
    if detail:
        msg = msg + "\n" + detail
    for tid in target_ids:
        _enqueue_message(tid, msg)
    return msg


def _self_service_notify_interactive_ready(target_ids: list, detail: str = "") -> None:
    msg = "🧩 已找到候选资源，请在页面手动选择转存。"
    detail = (detail or "").strip()
    if detail:
        msg = msg + "\n" + detail
    for tid in target_ids:
        _enqueue_message(tid, msg)
    return msg


def _get_self_service_notify_targets(config: dict) -> list:
    targets = _parse_target_user_ids(config.get("self_service_target_user_ids", ""))
    notify_targets = _parse_target_user_ids(config.get("self_service_notify_user_ids", ""))
    return notify_targets or targets


def _get_115_cookie(data: Optional[dict]) -> str:
    if not isinstance(data, dict):
        return ""
    return str(
        data.get("115_cookie")
        or data.get("web_115_cookie")
        or data.get("cookie_115")
        or ""
    ).strip()


def _set_115_cookie(config: dict, cookie: str) -> None:
    if not isinstance(config, dict):
        return
    value = str(cookie or "").strip()
    config["115_cookie"] = value
    config["web_115_cookie"] = value


def _get_115_target_cid(data: Optional[dict]) -> str:
    if not isinstance(data, dict):
        return ""
    return str(data.get("115_target_cid") or data.get("target_115_cid") or "").strip()


def _build_115_transfer_payload(config: dict) -> dict:
    return {
        "115_cookie": _get_115_cookie(config),
        "115_target_cid": _get_115_target_cid(config),
    }


def _build_emby_gap_self_service_queries(title: str, year: str = "") -> tuple[str, str]:
    clean_title = str(title or "").strip()
    clean_year = str(year or "").strip()
    query = " ".join(part for part in (clean_title, clean_year, "电视剧") if part)
    pansou_query = " ".join(part for part in (clean_title, clean_year) if part)
    return query, pansou_query


def _get_self_service_runtime(config: dict) -> dict:
    targets = _parse_target_user_ids(config.get("self_service_target_user_ids", ""))
    notify_targets = _parse_target_user_ids(config.get("self_service_notify_user_ids", ""))
    effective_targets = notify_targets or targets
    try:
        max_results = int(config.get("self_service_search_max_results", 5) or 5)
    except Exception:
        max_results = 5
    max_results = max(1, min(max_results, 20))
    open_api_local_rate_limit = _normalize_self_service_open_api_rate_limit_per_minute(
        config.get("self_service_open_api_rate_limit_per_minute"),
        default=_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    )
    base_url = (config.get("hdhive_base_url") or "https://hdhive.com").strip() or "https://hdhive.com"
    tmdb_key = ""
    try:
        tmdb_key = (config.get("drama_calendar", {}).get("tmdb_api_key") or "").strip()
    except Exception:
        tmdb_key = ""
    return {
        "enabled": bool(config.get("self_service_enabled", False)),
        "targets": targets,
        "notify_targets": notify_targets,
        "effective_targets": effective_targets,
        "max_results": max_results,
        "hdhive_cookie": (config.get("hdhive_cookie") or "").strip(),
        "hdhive_api_key": (config.get("hdhive_open_api_key") or "").strip(),
        "use_open_api": bool(config.get("self_service_use_open_api", False)),
        "resource_provider": _normalize_self_service_resource_provider(config.get("self_service_resource_provider")),
        "open_api_local_rate_limit_per_minute": open_api_local_rate_limit,
        "open_api_no_site_fallback": bool(config.get("self_service_open_api_no_site_fallback", True)),
        "allow_open_api_direct": bool(config.get("hdhive_open_api_direct_unlock", False)),
        "storage_mode": _normalize_self_service_storage_mode(config.get("self_service_storage_mode", "any")),
        "base_url": base_url,
        "tmdb_api_key": tmdb_key,
        "pansou_enabled": bool(config.get("pansou_enabled", False)),
        "pansou_base_url": str(config.get("pansou_base_url") or "").strip().rstrip("/"),
        "pansou_auth_token": str(config.get("pansou_auth_token") or "").strip(),
        "pansou_cloud_types": _parse_csv_tokens(config.get("pansou_cloud_types") or "115"),
        "pansou_source_type": str(config.get("pansou_source_type") or "all").strip().lower(),
        "pansou_plugins": _parse_csv_tokens(config.get("pansou_plugins")),
        "pansou_channels": _parse_csv_tokens(config.get("pansou_channels") or DEFAULT_PANSOU_CHANNELS),
    }


def _normalize_self_service_requester_account(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    # Keep the account concise and stable for matching/logging.
    text = re.sub(r"\s+", " ", text)
    if len(text) > 64:
        text = text[:64]
    return text


def _resolve_self_service_emby_runtime(config: dict) -> dict:
    drama_cfg = config.get("drama_calendar") if isinstance(config.get("drama_calendar"), dict) else {}
    emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
    base_url = str(emby_cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(emby_cfg.get("api_key") or "").strip()
    return {
        "base_url": base_url,
        "api_key": api_key,
    }


def _resolve_self_service_emby_binding(config: dict, requester_account: str) -> tuple[dict, str]:
    account = _normalize_self_service_requester_account(requester_account)
    if not account:
        return {}, "请填写 Emby 账户。"

    binding = {
        "account": account,
        "name": account,
        "id": "",
        "verified": False,
    }

    emby_runtime = _resolve_self_service_emby_runtime(config)
    base_url = emby_runtime.get("base_url") or ""
    api_key = emby_runtime.get("api_key") or ""

    # If Emby runtime is not configured, keep textual account binding only.
    if not base_url or not api_key:
        return binding, ""

    ok, payload, err = _emby_request_json(
        base_url,
        api_key,
        "/Users/Query",
        params={"Limit": "200"},
        timeout=20,
    )
    if not ok:
        return {}, f"Emby 用户校验失败：{err or '请求失败'}"

    items = payload.get("Items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        return {}, "Emby 用户校验失败：用户列表为空"

    account_norm = _normalize_title_for_match(account)
    account_lower = account.lower()

    matched = None
    for item in items:
        if not isinstance(item, dict):
            continue
        user_id = str(item.get("Id") or item.get("id") or "").strip()
        user_name = str(
            item.get("Name")
            or item.get("name")
            or item.get("UserName")
            or item.get("username")
            or ""
        ).strip()
        user_name_norm = _normalize_title_for_match(user_name)
        user_id_lower = user_id.lower()
        user_name_lower = user_name.lower()
        if account and user_id and (account == user_id or account_lower == user_id_lower):
            matched = item
            break
        if account and user_name and account_lower == user_name_lower:
            matched = item
            break
        if account_norm and user_name_norm and account_norm == user_name_norm:
            matched = item
            break

    if not isinstance(matched, dict):
        return {}, f"未找到对应 Emby 用户：{account}"

    binding["id"] = str(matched.get("Id") or matched.get("id") or "").strip()
    binding["name"] = str(
        matched.get("Name")
        or matched.get("name")
        or matched.get("UserName")
        or matched.get("username")
        or account
    ).strip() or account
    binding["verified"] = True
    return binding, ""


def _format_self_service_emby_binding_label(binding: dict) -> str:
    if not isinstance(binding, dict):
        return ""
    name = str(binding.get("name") or binding.get("account") or "").strip()
    user_id = str(binding.get("id") or "").strip()
    verified = bool(binding.get("verified"))
    if not name:
        return ""
    if user_id:
        return f"{name} ({user_id})"
    if verified:
        return name
    return f"{name}（未校验）"


_SELF_SERVICE_PUBLIC_EMBY_SESSION_KEY = "self_service_public_emby_auth"
_SELF_SERVICE_PUBLIC_ACCESS_SESSION_KEY = "self_service_public_access_granted"


def _self_service_public_access_digest(raw_key: str) -> str:
    token = str(raw_key or "").strip()
    if not token:
        return ""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _set_self_service_public_access_granted(raw_key: str) -> None:
    digest = _self_service_public_access_digest(raw_key)
    if not digest:
        return
    session[_SELF_SERVICE_PUBLIC_ACCESS_SESSION_KEY] = {
        "digest": digest,
        "at": time.time(),
    }


def _has_self_service_public_access_granted(raw_key: str) -> bool:
    token = str(raw_key or "").strip()
    if not token:
        return True
    info = session.get(_SELF_SERVICE_PUBLIC_ACCESS_SESSION_KEY)
    if not isinstance(info, dict):
        return False
    digest = str(info.get("digest") or "").strip()
    return bool(digest and digest == _self_service_public_access_digest(token))


def _clear_self_service_public_access_granted() -> None:
    session.pop(_SELF_SERVICE_PUBLIC_ACCESS_SESSION_KEY, None)


def _set_self_service_public_emby_session(binding: dict) -> None:
    if not isinstance(binding, dict):
        return
    account = _normalize_self_service_requester_account(binding.get("account") or binding.get("name") or "")
    if not account:
        return
    session[_SELF_SERVICE_PUBLIC_EMBY_SESSION_KEY] = {
        "account": account,
        "name": str(binding.get("name") or account).strip() or account,
        "id": str(binding.get("id") or "").strip(),
        "verified": bool(binding.get("verified")),
        "at": time.time(),
    }


def _get_self_service_public_emby_session() -> dict:
    raw = session.get(_SELF_SERVICE_PUBLIC_EMBY_SESSION_KEY)
    if not isinstance(raw, dict):
        return {}

    account = _normalize_self_service_requester_account(raw.get("account") or raw.get("name") or "")
    if not account:
        session.pop(_SELF_SERVICE_PUBLIC_EMBY_SESSION_KEY, None)
        return {}

    try:
        login_ts = float(raw.get("at") or 0)
    except Exception:
        login_ts = 0
    ttl = int(SELF_SERVICE_PUBLIC_EMBY_AUTH_TTL_SECONDS or 0)
    if ttl > 0 and login_ts and (time.time() - login_ts > ttl):
        session.pop(_SELF_SERVICE_PUBLIC_EMBY_SESSION_KEY, None)
        return {}

    binding = {
        "account": account,
        "name": str(raw.get("name") or account).strip() or account,
        "id": str(raw.get("id") or "").strip(),
        "verified": bool(raw.get("verified")),
    }
    return binding


def _clear_self_service_public_emby_session() -> None:
    session.pop(_SELF_SERVICE_PUBLIC_EMBY_SESSION_KEY, None)


def _clear_self_service_public_auth_session() -> None:
    _clear_self_service_public_emby_session()
    _clear_self_service_public_access_granted()


def _emby_authenticate_public_user(base_url: str, username: str, password: str, timeout: int = 20) -> tuple[dict, str]:
    normalized_base = str(base_url or "").strip().rstrip("/")
    account = _normalize_self_service_requester_account(username)
    passwd = str(password or "")
    if not normalized_base:
        return {}, "Emby 未配置（请先在 Emby 管理中设置 Emby 地址）。"
    if not account:
        return {}, "请填写 Emby 账户。"
    if not passwd:
        return {}, "请填写 Emby 密码。"

    try:
        timeout_seconds = max(5, int(timeout or 20))
    except Exception:
        timeout_seconds = 20

    auth_header = (
        'MediaBrowser Client="tg-file-monitor", '
        'Device="SelfServicePublic", DeviceId="tg-file-monitor-self-service-public", Version="1.0.0"'
    )
    headers = {
        "User-Agent": "tg-file-monitor/self-service-public",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Emby-Authorization": auth_header,
    }
    payload = {
        "Username": account,
        "Pw": passwd,
    }

    paths = ["/Users/AuthenticateByName"]
    if "/emby" not in normalized_base.lower():
        paths.append("/emby/Users/AuthenticateByName")

    errors = []
    for path in paths:
        url = f"{normalized_base}{path}"
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout_seconds)
        except Exception as e:
            errors.append(f"{path}: {e}")
            continue

        resp_payload = None
        try:
            resp_payload = resp.json()
        except Exception:
            resp_payload = None

        if resp.status_code >= 400:
            detail = ""
            if isinstance(resp_payload, dict):
                detail = str(
                    resp_payload.get("Message")
                    or resp_payload.get("message")
                    or resp_payload.get("error")
                    or resp_payload.get("ErrorMessage")
                    or ""
                ).strip()
            if not detail:
                detail = (resp.text or "").strip()[:200]
            if not detail:
                detail = f"HTTP {resp.status_code}"
            errors.append(f"{path}: {detail}")
            continue

        data = resp_payload if isinstance(resp_payload, dict) else {}
        user = data.get("User") if isinstance(data.get("User"), dict) else {}
        user_id = str(user.get("Id") or user.get("id") or "").strip()
        user_name = str(
            user.get("Name")
            or user.get("name")
            or user.get("UserName")
            or user.get("username")
            or account
        ).strip() or account
        binding = {
            "account": account,
            "name": user_name,
            "id": user_id,
            "access_token": str(data.get("AccessToken") or data.get("AccessToken".lower()) or "").strip(),
            "verified": True,
        }
        return binding, ""

    if errors:
        return {}, f"Emby 登录失败：{errors[-1]}"
    return {}, "Emby 登录失败。"


def _submit_self_service_request(
    config: dict,
    runtime: dict,
    *,
    source_label: str,
    endpoint: str,
    disabled_message: str,
    missing_targets_message: str,
    strict_cookie_message: str,
    requester_binding_override: Optional[dict] = None,
):
    if not runtime.get("enabled"):
        flash(disabled_message, "warning")
        return redirect(url_for(endpoint))

    effective_use_open_api = bool(runtime.get("use_open_api"))
    resource_provider = _normalize_self_service_resource_provider(runtime.get("resource_provider"))
    wants_hdhive = resource_provider in ("hdhive", "all")
    wants_pansou = resource_provider in ("pansou", "all")
    pansou_ready = bool(runtime.get("pansou_enabled") and runtime.get("pansou_base_url"))
    if wants_hdhive and effective_use_open_api:
        if not runtime.get("hdhive_api_key"):
            flash("未配置 HDHive Open API Key，无法使用 API 搜索。", "error")
            return redirect(url_for(endpoint))
    elif wants_hdhive:
        if not runtime.get("hdhive_cookie"):
            flash("未配置 HDHive Cookie，无法自动解锁/解析。", "error")
            return redirect(url_for(endpoint))
    if wants_pansou and not pansou_ready:
        flash("已选择 PanSou 资源库，但未启用或未配置 PanSou 地址。", "error")
        return redirect(url_for(endpoint))

    if not runtime.get("effective_targets"):
        flash(missing_targets_message, "error")
        return redirect(url_for(endpoint))

    if wants_hdhive and not effective_use_open_api:
        cookie_check_mode = str(config.get("self_service_cookie_check_mode", "warn") or "warn").lower()
        if cookie_check_mode not in ("strict", "warn", "off"):
            cookie_check_mode = "warn"
        if cookie_check_mode != "off":
            cookie_check = _test_hdhive_cookie(
                runtime.get("base_url") or "https://hdhive.com",
                runtime.get("hdhive_cookie") or "",
            )
            if cookie_check.get("success") and cookie_check.get("cookie_refreshed"):
                monitor_cfg = config.get("hdhive_cookie_monitor") if isinstance(config, dict) else {}
                if bool((monitor_cfg or {}).get("auto_refresh", True)):
                    try:
                        if _persist_hdhive_refreshed_cookie(config, cookie_check):
                            runtime["hdhive_cookie"] = str(cookie_check.get("refreshed_cookie") or runtime.get("hdhive_cookie") or "")
                    except Exception:
                        pass
            elif not cookie_check.get("success"):
                msg = cookie_check.get("message") or "Cookie 无效或登录失效"
                status = str(cookie_check.get("status") or "").strip()
                if status == "invalid":
                    login_result = _hdhive_auto_login_refresh_cookie(config, reason=msg)
                    if isinstance(login_result, dict) and login_result.get("success") is True:
                        runtime["hdhive_cookie"] = str(login_result.get("refreshed_cookie") or runtime.get("hdhive_cookie") or "")
                    elif isinstance(login_result, dict) and login_result.get("status") not in ("disabled", ""):
                        login_msg = str(login_result.get("message") or "").strip()
                        if login_msg:
                            msg = f"{msg}；自动登录失败：{login_msg}"
                        if cookie_check_mode == "strict":
                            flash(f"HDHive Cookie 无效：{msg}，{strict_cookie_message}", "error")
                            return redirect(url_for(endpoint))
                        flash(f"HDHive Cookie 可能无效：{msg}，仍尝试提交。", "warning")
                    elif cookie_check_mode == "strict":
                        flash(f"HDHive Cookie 无效：{msg}，{strict_cookie_message}", "error")
                        return redirect(url_for(endpoint))
                    else:
                        flash(f"HDHive Cookie 可能无效：{msg}，仍尝试提交。", "warning")
                elif status == "site_error":
                    if cookie_check_mode == "strict":
                        flash(f"HDHive 站点暂不可达：{msg}，{strict_cookie_message}", "error")
                        return redirect(url_for(endpoint))
                    flash(f"HDHive 站点暂不可达：{msg}，仍尝试提交。", "warning")
                elif cookie_check_mode == "strict":
                    flash(f"HDHive Cookie 无效：{msg}，{strict_cookie_message}", "error")
                    return redirect(url_for(endpoint))
                else:
                    flash(f"HDHive Cookie 可能无效：{msg}，仍尝试提交。", "warning")

    title = (request.form.get("title") or "").strip()
    if not title:
        flash("请填写影片或剧集名称。", "warning")
        return redirect(url_for(endpoint))

    request_type = (request.form.get("type") or "").strip()
    if wants_hdhive and effective_use_open_api and not _self_service_request_type_to_media_type(request_type):
        flash("Open API 模式下请先选择类型：电影/电视剧（避免电影/电视剧双搜以减少 API 调用）。", "error")
        return redirect(url_for(endpoint))
    request_year = (request.form.get("year") or "").strip()
    requester_account = _normalize_self_service_requester_account(request.form.get("requester_account") or "")
    requester_binding = {}
    requester_label = ""
    if isinstance(requester_binding_override, dict) and requester_binding_override:
        binding_account = _normalize_self_service_requester_account(
            requester_binding_override.get("account")
            or requester_binding_override.get("name")
            or requester_account
            or ""
        )
        if not binding_account:
            flash("请先使用 Emby 账号登录。", "error")
            return redirect(url_for(endpoint))
        requester_binding = {
            "account": binding_account,
            "name": str(requester_binding_override.get("name") or binding_account).strip() or binding_account,
            "id": str(requester_binding_override.get("id") or "").strip(),
            "verified": bool(requester_binding_override.get("verified")),
        }
        requester_account = binding_account
        requester_label = _format_self_service_emby_binding_label(requester_binding)
    elif requester_account:
        requester_binding, requester_error = _resolve_self_service_emby_binding(config, requester_account)
        if requester_error:
            flash(requester_error, "error")
            return redirect(url_for(endpoint))
        requester_label = _format_self_service_emby_binding_label(requester_binding)

    request_note = ""
    if requester_label:
        request_note = f"requester={requester_label}"
    dolby_preference = (request.form.get("dolby_preference") or "any").strip().lower()
    if dolby_preference not in ("any", "prefer", "exclude"):
        dolby_preference = "any"
    advanced_mode = (request.form.get("advanced_mode") or "off").strip().lower() == "on"
    season_raw = (request.form.get("season") or "").strip()
    season_val = season_raw or None
    resolution_pref = _normalize_resolution_pref(request.form.get("resolution") or "")

    query_parts = [title]
    if request_year:
        query_parts.append(request_year)
    if request_type:
        query_parts.append(request_type)
    query = " ".join([p for p in query_parts if p])
    pansou_query_parts = [title]
    if request_year:
        pansou_query_parts.append(request_year)
    pansou_query = " ".join([p for p in pansou_query_parts if p])

    request_id = uuid.uuid4().hex
    payload = {
        "query": query,
        "pansou_query": pansou_query,
        "title": title,
        "targets": runtime.get("targets") or [],
        "notify_targets": runtime.get("effective_targets") or [],
        "max_results": runtime.get("max_results", 5),
        "hdhive_cookie": runtime.get("hdhive_cookie") or "",
        "base_url": runtime.get("base_url") or "https://hdhive.com",
        "type": request_type,
        "year": request_year,
        "note": request_note,
        "hdhive_url": "",
        "tmdb_api_key": runtime.get("tmdb_api_key") or "",
        "tmdb_id": "",
        "use_open_api": effective_use_open_api,
        "resource_provider": resource_provider,
        "open_api_local_rate_limit_per_minute": int(runtime.get("open_api_local_rate_limit_per_minute") or _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS),
        "open_api_no_site_fallback": bool(runtime.get("open_api_no_site_fallback", True)),
        "hdhive_open_api_key": runtime.get("hdhive_api_key") or "",
        "pansou_enabled": bool(runtime.get("pansou_enabled")),
        "pansou_base_url": runtime.get("pansou_base_url") or "",
        "pansou_auth_token": runtime.get("pansou_auth_token") or "",
        "pansou_cloud_types": runtime.get("pansou_cloud_types") or [],
        "pansou_source_type": runtime.get("pansou_source_type") or "all",
        "pansou_plugins": runtime.get("pansou_plugins") or [],
        "pansou_channels": runtime.get("pansou_channels") or [],
        "open_api_direct_unlock": bool(runtime.get("allow_open_api_direct")),
        "unlock_threshold": int(config.get("hdhive_auto_unlock_points_threshold", 0) or 0),
        "storage_mode": runtime.get("storage_mode") or "any",
        "dolby_preference": dolby_preference,
        "season": season_val,
        "resolution": resolution_pref,
        "advanced_mode": advanced_mode,
        "request_id": request_id,
        "requester_account": requester_account,
        "emby_user_name": str(requester_binding.get("name") or requester_account or "").strip(),
        "emby_user_id": str(requester_binding.get("id") or "").strip(),
        "emby_user_verified": bool(requester_binding.get("verified")),
    }
    payload.update(_build_115_transfer_payload(config))

    processing_detail = _build_self_service_detail([
        f"Emby用户: {requester_label}" if requester_label else "",
        f"片名: {title}" if title else "",
        f"年份: {request_year}" if request_year else "",
    ])
    _set_self_service_result(
        request_id,
        "processing",
        "正在解析中，请稍候。",
        processing_detail,
        extras={
            "requester_account": requester_account,
            "emby_user_name": str(requester_binding.get("name") or requester_account or "").strip(),
            "emby_user_id": str(requester_binding.get("id") or "").strip(),
            "emby_user_verified": bool(requester_binding.get("verified")),
            "request_title": title,
            "request_year": request_year,
            "request_type": request_type,
            "request_season": season_val or "",
            "request_resolution": resolution_pref or "",
        },
    )
    submit_detail = _build_self_service_detail([
        f"来源: {source_label}",
        f"Emby用户: {requester_label}" if requester_label else "",
        f"片名: {title}" if title else "",
        f"类型: {request_type}" if request_type else "",
        f"年份: {request_year}" if request_year else "",
        f"模式: {'高级交互' if advanced_mode else '自动入库'}",
        f"杜比: {_dolby_preference_label(dolby_preference)}" if dolby_preference != "any" else "",
        f"RID: {request_id}",
    ])
    _self_service_notify_submit(runtime.get("effective_targets") or [], submit_detail)
    threading.Thread(target=_run_self_service_request, args=(payload,), daemon=True).start()
    flash("已提交申请，后台处理中。结果将在页面内展示。", "success")
    return redirect(url_for(endpoint, rid=request_id))


def _try_115_share_transfer(real_url: str, payload: dict) -> tuple[bool, str]:
    if not real_url or not _is_115_url(real_url):
        return False, "not_115_url"
    cookie = _get_115_cookie(payload)
    target_cid = _get_115_target_cid(payload)
    if not cookie or not target_cid:
        return False, "missing_115_config"
    if not Client115:
        return False, "client_missing"
    try:
        client = Client115(cookie=cookie)
    except Exception as e:
        return False, f"client_init:{e}"

    timeout_seconds = 90
    try:
        raw_timeout = payload.get("115_transfer_timeout_seconds") or payload.get("transfer_115_timeout_seconds")
        if raw_timeout:
            timeout_seconds = max(20, min(300, int(raw_timeout)))
    except Exception:
        timeout_seconds = 90

    def _receive_once():
        return client.receive_share_link(real_url, target_cid=target_cid, accept_all=True)

    try:
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(_receive_once)
        try:
            result = future.result(timeout=timeout_seconds)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        if isinstance(result, dict) and result.get("success"):
            return True, "transfer_ok"
        if isinstance(result, dict):
            return False, result.get("message") or "transfer_failed"
        return False, "transfer_failed"
    except FuturesTimeoutError:
        return False, f"115 转存超时（{timeout_seconds}秒），链接已解析，可稍后重试或手动转存"
    except Exception as e:
        return False, str(e)


def _storage_mode_label(mode: str) -> str:
    if mode == "115":
        return "115"
    if mode == "123":
        return "123"
    if mode == "115_123":
        return "115/123"
    return "不限"


def _match_storage_mode(url: str, mode: str) -> bool:
    mode = (mode or "any").lower()
    if mode == "any":
        return True
    if mode == "115":
        return _is_115_url(url)
    if mode == "123":
        return _is_123_url(url)
    if mode == "115_123":
        return _is_115_url(url) or _is_123_url(url)
    return True


_DOLBY_DV_TOKEN_RE = re.compile(r'\bDV\b', re.IGNORECASE)


def _dolby_preference_label(pref: str) -> str:
    pref = (pref or "any").lower()
    if pref == "prefer":
        return "首选杜比"
    if pref == "exclude":
        return "排除杜比"
    return "不指定"


def _normalize_resolution_pref(raw: str) -> str:
    s = (raw or "").strip().lower()
    if not s or s in ("any", "不限", "不指定"):
        return ""
    if s in ("4k", "2160", "2160p", "uhd"):
        return "2160p"
    if s in ("1080", "1080p", "fhd"):
        return "1080p"
    if s in ("720", "720p", "hd"):
        return "720p"
    if s in ("480", "480p", "sd"):
        return "480p"
    return ""


def _resolution_preference_label(pref: str) -> str:
    pref = _normalize_resolution_pref(pref)
    if pref == "2160p":
        return "4K/2160P"
    if pref == "1080p":
        return "1080P"
    if pref == "720p":
        return "720P"
    if pref == "480p":
        return "480P"
    return "不指定"


_RESOLUTION_PATTERNS = {
    "2160p": re.compile(r'(2160p|4k|uhd)', re.IGNORECASE),
    "1080p": re.compile(r'(1080p|1080)', re.IGNORECASE),
    "720p": re.compile(r'(720p|720)', re.IGNORECASE),
    "480p": re.compile(r'(480p|480)', re.IGNORECASE),
}


def _text_match_resolution(text: str, pref: str) -> Optional[bool]:
    pref = _normalize_resolution_pref(pref)
    if not text or not pref:
        return None
    hay = str(text)
    pref_pat = _RESOLUTION_PATTERNS.get(pref)
    if pref_pat and pref_pat.search(hay):
        return True
    for key, pat in _RESOLUTION_PATTERNS.items():
        if key == pref:
            continue
        if pat.search(hay):
            return False
    return None


def _resource_match_resolution(item: dict, pref: str) -> Optional[bool]:
    pref = _normalize_resolution_pref(pref)
    if not pref or not isinstance(item, dict):
        return None
    resolutions = item.get("video_resolution")
    if isinstance(resolutions, (list, tuple)):
        found_other = False
        for res in resolutions:
            res_str = str(res).lower()
            if pref in res_str:
                return True
            if _text_match_resolution(res_str, pref) is False:
                found_other = True
        if found_other:
            return False
    for key in ("title", "name", "resource_title", "resource_name", "subtitle", "release_name", "description"):
        val = item.get(key)
        if val:
            match = _text_match_resolution(str(val), pref)
            if match is not None:
                return match
    return None


def _text_has_dolby(text: str) -> bool:
    if not text:
        return False
    if "杜比" in text or "全景声" in text:
        return True
    lower = text.lower()
    if "dolby" in lower or "atmos" in lower or "dovi" in lower:
        return True
    if _DOLBY_DV_TOKEN_RE.search(text):
        return True
    return False


def _resource_is_dolby(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    parts = []
    for key in ("title", "name", "resource_title", "resource_name", "subtitle", "release_name", "description"):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
    for key in ("tags", "video_resolution", "video_tags"):
        value = item.get(key)
        if isinstance(value, (list, tuple)):
            parts.extend([str(v).strip() for v in value if str(v).strip()])
        elif isinstance(value, str) and value.strip():
            parts.append(value.strip())
    text = " ".join(parts)
    if not text:
        try:
            text = json.dumps(item, ensure_ascii=False)
        except Exception:
            text = ""
    return _text_has_dolby(text)


def _normalize_hdhive_url(url: str, base_url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if url.startswith("http"):
        return url
    base_url = (base_url or "https://hdhive.com").rstrip("/")
    return f"{base_url}/resource/115/{url.strip('/')}"


def _hdhive_url_is_dolby(url: str, base_url: str, cookie_header: str, cache: Optional[dict] = None) -> Optional[bool]:
    if not url:
        return None
    url = _normalize_hdhive_url(url, base_url)
    if cache is not None and url in cache:
        return cache[url]
    if _text_has_dolby(url):
        if cache is not None:
            cache[url] = True
        return True
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": f"{(base_url or 'https://hdhive.com').rstrip('/')}/",
    }
    if cookie_header:
        headers["Cookie"] = cookie_header
    try:
        resp = _requests_get(url, timeout=12, headers=headers, proxy_scope="service")
        html_text = resp.text or ""
    except Exception:
        html_text = ""
    if not html_text:
        if cache is not None:
            cache[url] = None
        return None
    result = _text_has_dolby(html_text)
    if cache is not None:
        cache[url] = result
    return result


def _enqueue_message(chat_id, text: str) -> bool:
    if not chat_id or not text:
        return False
    record = {"chat_id": chat_id, "text": text}
    with _MESSAGE_QUEUE_LOCK:
        pending = []
        try:
            if os.path.exists(MESSAGE_QUEUE_FILE):
                with open(MESSAGE_QUEUE_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    pending = data
        except Exception:
            pending = []
        pending.append(record)
        tmp_path = MESSAGE_QUEUE_FILE + '.tmp'
        try:
            os.makedirs(os.path.dirname(MESSAGE_QUEUE_FILE) or '.', exist_ok=True)
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(pending, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, MESSAGE_QUEUE_FILE)
            return True
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass
    return False


def _append_hdhive_checkin_log(line: str) -> None:
    if not line:
        return
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(HDHIVE_CHECKIN_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(line + "\n")
    except Exception:
        pass


def _load_self_service_results() -> dict:
    if not os.path.exists(SELF_SERVICE_RESULT_FILE):
        return {}
    try:
        with open(SELF_SERVICE_RESULT_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_self_service_results(data: dict) -> None:
    tmp_path = SELF_SERVICE_RESULT_FILE + '.tmp'
    try:
        os.makedirs(os.path.dirname(SELF_SERVICE_RESULT_FILE) or '.', exist_ok=True)
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, SELF_SERVICE_RESULT_FILE)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass


def _prune_self_service_results(data: dict) -> dict:
    if not isinstance(data, dict):
        return {}
    now = time.time()
    ttl = SELF_SERVICE_RESULT_TTL_SECONDS
    for key, value in list(data.items()):
        if not isinstance(value, dict):
            data.pop(key, None)
            continue
        ts = value.get("updated_at") or value.get("created_at") or 0
        try:
            ts_val = float(ts)
        except Exception:
            ts_val = 0
        if isinstance(ttl, (int, float)) and ttl > 0:
            if ts_val and now - ts_val > ttl:
                data.pop(key, None)

    if len(data) > SELF_SERVICE_RESULT_MAX_ITEMS:
        def _score(item):
            value = item[1]
            ts = value.get("updated_at") or value.get("created_at") or 0
            try:
                return float(ts)
            except Exception:
                return 0
        ordered = sorted(data.items(), key=_score, reverse=True)
        data = dict(ordered[:SELF_SERVICE_RESULT_MAX_ITEMS])
    return data


def _extract_self_service_requester_from_entry(entry: dict) -> dict:
    if not isinstance(entry, dict):
        return {}
    account = _normalize_self_service_requester_account(
        entry.get("requester_account")
        or entry.get("emby_user_name")
        or ""
    )
    user_name = str(entry.get("emby_user_name") or account or "").strip()
    user_id = str(entry.get("emby_user_id") or "").strip()
    verified = bool(entry.get("emby_user_verified"))
    if not account and not user_name and not user_id:
        return {}
    return {
        "account": account or _normalize_self_service_requester_account(user_name),
        "name": user_name or account,
        "id": user_id,
        "verified": verified,
    }


def _self_service_entry_belongs_to_binding(entry: dict, binding: dict) -> bool:
    if not isinstance(entry, dict) or not isinstance(binding, dict):
        return False

    bind_id = str(binding.get("id") or "").strip().lower()
    bind_account = _normalize_self_service_requester_account(
        binding.get("account")
        or binding.get("name")
        or ""
    )
    bind_account_norm = _normalize_title_for_match(bind_account)

    owner = _extract_self_service_requester_from_entry(entry)
    owner_id = str(owner.get("id") or "").strip().lower()
    owner_account = _normalize_self_service_requester_account(
        owner.get("account")
        or owner.get("name")
        or ""
    )
    owner_account_norm = _normalize_title_for_match(owner_account)

    if bind_id and owner_id:
        return bind_id == owner_id
    if bind_account_norm and owner_account_norm:
        return bind_account_norm == owner_account_norm
    return False


def _set_self_service_result(request_id: str, status: str, message: str, detail: str = "", extras: Optional[dict] = None) -> None:
    rid = (request_id or "").strip()
    if not rid:
        return
    with _SELF_SERVICE_RESULT_LOCK:
        data = _load_self_service_results()
        data = _prune_self_service_results(data)
        now = time.time()
        entry = data.get(rid) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            entry = {"created_at": now}
        entry.update({
            "status": status,
            "message": message,
            "detail": detail,
            "updated_at": now,
        })
        if isinstance(extras, dict):
            for key, value in extras.items():
                entry[key] = value
        data[rid] = entry
        _save_self_service_results(data)


def _get_self_service_result(request_id: str) -> dict:
    rid = (request_id or "").strip()
    if not rid:
        return {}
    with _SELF_SERVICE_RESULT_LOCK:
        data = _load_self_service_results()
        data = _prune_self_service_results(data)
        _save_self_service_results(data)
        entry = data.get(rid) if isinstance(data, dict) else None
        return entry if isinstance(entry, dict) else {}


def _format_ts(ts_val) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(ts_val)))
    except Exception:
        return ""


def _self_service_status_counts_as_record(status: str) -> bool:
    normalized = str(status or "").strip().lower()
    # 申请记录仅保留已入库成功（以及后续删除成功记录）。
    return normalized in {"success", "deleted"}


def _list_self_service_results(limit: int = 30) -> list:
    with _SELF_SERVICE_RESULT_LOCK:
        data = _load_self_service_results()
        data = _prune_self_service_results(data)
        _save_self_service_results(data)
    if not isinstance(data, dict):
        return []
    items = []
    for rid, entry in data.items():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "").strip().lower()
        if not _self_service_status_counts_as_record(status):
            continue
        ts = entry.get("updated_at") or entry.get("created_at") or 0
        items.append({
            "request_id": rid,
            "status": status,
            "message": entry.get("message") or "",
            "detail": entry.get("detail") or "",
            "updated_at": ts,
            "updated_at_str": _format_ts(ts),
        })
    try:
        items.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
    except Exception:
        pass
    if isinstance(limit, int) and limit > 0:
        items = items[:limit]
    return items


def _list_self_service_results_for_binding(binding: dict, limit: int = 30) -> list:
    if not isinstance(binding, dict) or not binding:
        return []
    with _SELF_SERVICE_RESULT_LOCK:
        data = _load_self_service_results()
        data = _prune_self_service_results(data)
        _save_self_service_results(data)
    if not isinstance(data, dict):
        return []
    items = []
    for rid, entry in data.items():
        if not isinstance(entry, dict):
            continue
        status = str(entry.get("status") or "").strip().lower()
        if not _self_service_status_counts_as_record(status):
            continue
        if not _self_service_entry_belongs_to_binding(entry, binding):
            continue
        ts = entry.get("updated_at") or entry.get("created_at") or 0
        items.append({
            "request_id": rid,
            "status": status,
            "message": entry.get("message") or "",
            "detail": entry.get("detail") or "",
            "updated_at": ts,
            "updated_at_str": _format_ts(ts),
        })
    try:
        items.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
    except Exception:
        pass
    if isinstance(limit, int) and limit > 0:
        items = items[:limit]
    return items


def _get_self_service_result_for_context(request_id: str) -> dict:
    result = _get_self_service_result(request_id)
    if not result:
        return {}
    if session.get("logged_in"):
        return result
    binding = _get_self_service_public_emby_session()
    if not binding:
        return {}
    if not _self_service_entry_belongs_to_binding(result, binding):
        return {}
    return result


def _delete_self_service_result(request_id: str) -> bool:
    rid = (request_id or "").strip()
    if not rid:
        return False
    with _SELF_SERVICE_RESULT_LOCK:
        data = _load_self_service_results()
        data = _prune_self_service_results(data)
        if not isinstance(data, dict) or rid not in data:
            _save_self_service_results(data if isinstance(data, dict) else {})
            return False
        data.pop(rid, None)
        _save_self_service_results(data)
    return True


def _extract_self_service_request_meta(entry: dict) -> dict:
    if not isinstance(entry, dict):
        return {"title": "", "year": "", "type": "", "season": "", "resolution": ""}

    title = str(entry.get("request_title") or "").strip()
    year = str(entry.get("request_year") or "").strip()
    req_type = str(entry.get("request_type") or "").strip()
    season = str(entry.get("request_season") or "").strip()
    resolution = str(entry.get("request_resolution") or "").strip()

    detail = str(entry.get("detail") or "")
    if detail:
        for line in detail.splitlines():
            text = str(line or "").strip()
            if not text:
                continue
            if not title and text.startswith("片名:"):
                title = text.split(":", 1)[1].strip()
            elif not year and text.startswith("年份:"):
                year = text.split(":", 1)[1].strip()
            elif not req_type and text.startswith("类型:"):
                req_type = text.split(":", 1)[1].strip()
            elif not season and text.startswith("季:"):
                season = text.split(":", 1)[1].strip()
            elif not resolution and text.startswith("分辨率:"):
                resolution = text.split(":", 1)[1].strip()

    return {
        "title": title,
        "year": year,
        "type": req_type,
        "season": season,
        "resolution": resolution,
    }


def _emby_item_type_matches_request(item: dict, request_type: str) -> bool:
    req = str(request_type or "").strip().lower()
    if not req:
        return True
    item_type = str((item or {}).get("Type") or "").strip().lower()
    if not item_type:
        return True
    if req in ("电影", "movie"):
        return item_type == "movie"
    if req in ("电视剧", "tv", "series"):
        return item_type in ("series", "tvseries")
    if req in ("综艺", "动画", "纪录片"):
        return item_type in ("series", "tvseries", "movie")
    return True


def _emby_item_year(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    year = str(item.get("ProductionYear") or "").strip()
    if year.isdigit():
        return year
    premiere = str(item.get("PremiereDate") or "").strip()
    m = re.match(r"^(\d{4})", premiere)
    if m:
        return m.group(1)
    return ""


def _emby_search_user_items_for_delete(
    base_url: str,
    api_key: str,
    user_id: str,
    title: str,
    request_type: str,
) -> Tuple[list, str]:
    title_text = str(title or "").strip()
    if not title_text:
        return [], "片名为空"
    uid = str(user_id or "").strip()
    if not uid:
        return [], "Emby 用户为空"

    include_item_types = "Movie,Series"
    req = str(request_type or "").strip().lower()
    if req in ("电影", "movie"):
        include_item_types = "Movie"
    elif req in ("电视剧", "tv", "series", "综艺", "动画", "纪录片"):
        include_item_types = "Series"

    path = f"/Users/{quote(uid, safe='')}/Items"
    params = {
        "SearchTerm": title_text,
        "Recursive": "true",
        "Limit": "80",
        "IncludeItemTypes": include_item_types,
        "Fields": "ProductionYear,PremiereDate,DateCreated,ProviderIds,Path",
        "SortBy": "DateCreated,SortName",
        "SortOrder": "Descending",
    }
    ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=25)
    if not ok or not isinstance(payload, dict):
        return [], err or "查询 Emby 资源失败"
    items = payload.get("Items")
    if not isinstance(items, list):
        return [], "Emby 返回结果异常"
    return items, ""


def _select_emby_delete_candidate(items: list, *, title: str, year: str, request_type: str) -> Tuple[Optional[dict], str]:
    title_norm = _normalize_title_for_match(title)
    if not title_norm:
        return None, "片名为空"

    year_text = str(year or "").strip()
    year_num = year_text if year_text.isdigit() and len(year_text) == 4 else ""

    exact_name_matches = []
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        if _normalize_title_for_match(name) != title_norm:
            continue
        if not _emby_item_type_matches_request(item, request_type):
            continue
        exact_name_matches.append(item)

    if not exact_name_matches:
        return None, "未在 Emby 媒体库找到同名资源"

    if year_num:
        exact_year_matches = [item for item in exact_name_matches if _emby_item_year(item) == year_num]
        if len(exact_year_matches) == 1:
            return exact_year_matches[0], ""
        if len(exact_year_matches) > 1:
            sample = []
            for item in exact_year_matches[:3]:
                sample.append(str(item.get("Name") or "").strip())
            hint = "、".join([s for s in sample if s]) or "多个同名资源"
            return None, f"命中多个同名同年份资源：{hint}"
        return None, f"未找到年份为 {year_num} 的同名资源"

    if len(exact_name_matches) == 1:
        return exact_name_matches[0], ""

    sample = []
    for item in exact_name_matches[:5]:
        sample_name = str(item.get("Name") or "").strip()
        sample_year = _emby_item_year(item)
        sample_type = str(item.get("Type") or "").strip()
        line = sample_name
        if sample_year:
            line += f"({sample_year})"
        if sample_type:
            line += f"[{sample_type}]"
        if line:
            sample.append(line)
    hint = "、".join(sample) if sample else "多个同名资源"
    return None, f"命中多个同名资源，请补充年份再删除：{hint}"


def _emby_delete_item(base_url: str, api_key: str, item_id: str, timeout: int = 25, user_id: str = "") -> Tuple[bool, str]:
    iid = str(item_id or "").strip()
    if not iid:
        return False, "资源 ID 为空"
    base = str(base_url or "").strip().rstrip("/")
    token = str(api_key or "").strip()
    if not base:
        return False, "Emby 地址为空"
    if not token:
        return False, "Emby API Key 为空"

    uid = str(user_id or "").strip()
    auth_value = (
        f'MediaBrowser Client="tg-file-monitor", Device="tg-file-monitor", '
        f'DeviceId="tg-file-monitor", Version="{VERSION}", Token="{token}"'
        + (f', UserId="{uid}"' if uid else "")
    )
    headers = {
        "Accept": "application/json",
        "X-Emby-Token": token,
        "X-MediaBrowser-Token": token,
        "User-Agent": "tg-file-monitor/self-service-delete",
        "X-Emby-Authorization": auth_value,
        "Authorization": auth_value,
    }
    params = {"api_key": token}

    attempts = []
    if uid:
        attempts.extend([
            ("DELETE", f"{base}/Items", {"Ids": iid}),
            ("DELETE", f"{base}/emby/Items", {"Ids": iid}),
            ("DELETE", f"{base}/Users/{quote(uid, safe='')}/Items", {"Ids": iid}),
            ("DELETE", f"{base}/emby/Users/{quote(uid, safe='')}/Items", {"Ids": iid}),
            ("POST", f"{base}/Items/Delete", {"Ids": iid, "UserId": uid}),
            ("POST", f"{base}/emby/Items/Delete", {"Ids": iid, "UserId": uid}),
        ])
    attempts.extend([
        ("DELETE", f"{base}/Items/{quote(iid, safe='')}"),
        ("DELETE", f"{base}/emby/Items/{quote(iid, safe='')}"),
        ("DELETE", f"{base}/Items", {"Ids": iid, "api_key": token}),
        ("DELETE", f"{base}/emby/Items", {"Ids": iid, "api_key": token}),
    ])
    last_err = ""
    for attempt in attempts:
        if len(attempt) == 3:
            method, url, attempt_params = attempt
        else:
            method, url = attempt
            attempt_params = params
        try:
            resp = _requests_request(
                method,
                url,
                params=attempt_params,
                headers=headers,
                timeout=timeout,
                proxy_scope="service",
            )
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            continue

        status = int(getattr(resp, "status_code", 0) or 0)
        if status in (200, 202, 204):
            _append_emby_gap_fill_log([
                f"[{_format_scheduler_ts(time.time())}] [INFO] Emby 删除请求成功 method={method} url={url} item_id={iid}"
            ])
            return True, ""

        body = ""
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                body = str(
                    payload.get("Message")
                    or payload.get("message")
                    or payload.get("error")
                    or payload.get("ErrorMessage")
                    or ""
                ).strip()
        except Exception:
            body = ""
        if not body:
            body = (resp.text or "").strip()[:200]
        if status == 404:
            last_err = "资源不存在或已删除"
        elif body:
            last_err = f"HTTP {status}: {body}"
        else:
            last_err = f"HTTP {status}"
        _append_emby_gap_fill_log([
            f"[{_format_scheduler_ts(time.time())}] [WARN] Emby 删除请求失败 method={method} url={url} item_id={iid} err={last_err}"
        ])
    return False, last_err or "删除 Emby 资源失败"


def _delete_emby_version_via_emby(
    config: dict,
    *,
    action: str,
    item_id: str,
    source_id: str = "",
) -> Tuple[bool, str]:
    drama_cfg = config.get("drama_calendar") or {}
    emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
    base_url = emby_cfg.get("base_url") or ""
    api_key = emby_cfg.get("delete_access_token") or emby_cfg.get("api_key") or ""
    user_id = emby_cfg.get("delete_user_id") or emby_cfg.get("user_id") or ""
    if not user_id:
        user_id, _ = _emby_resolve_user_id(base_url, api_key, "")

    _append_emby_gap_fill_log([
        (
            f"[{_format_scheduler_ts(time.time())}] [INFO] Emby 删除动作收到 "
            f"action={action} item_id={item_id or '-'} source_id={source_id or '-'} "
            f"user_id={user_id or '-'} token_type={'user' if emby_cfg.get('delete_access_token') else 'api_key'}"
        )
    ])

    if action == "item":
        ok, err = _emby_delete_item(base_url, api_key, item_id, timeout=25, user_id=user_id)
    elif action == "alternate":
        ok, err = _emby_delete_item(base_url, api_key, item_id, timeout=25, user_id=user_id)
    else:
        ok, err = False, "未知删除动作"
    return ok, err


def _emby_delete_alternate_sources(base_url: str, api_key: str, item_id: str, source_id: str = "", timeout: int = 25, user_id: str = "") -> Tuple[bool, str]:
    iid = str(item_id or "").strip()
    if not iid:
        return False, "资源 ID 为空"
    base = str(base_url or "").strip().rstrip("/")
    token = str(api_key or "").strip()
    if not base:
        return False, "Emby 地址为空"
    if not token:
        return False, "Emby API Key 为空"

    uid = str(user_id or "").strip()
    auth_value = (
        f'MediaBrowser Client="tg-file-monitor", Device="tg-file-monitor", '
        f'DeviceId="tg-file-monitor", Version="{VERSION}", Token="{token}"'
        + (f', UserId="{uid}"' if uid else "")
    )
    headers = {
        "Accept": "application/json",
        "X-Emby-Token": token,
        "X-MediaBrowser-Token": token,
        "User-Agent": "tg-file-monitor/emby-manage",
        "X-Emby-Authorization": auth_value,
        "Authorization": auth_value,
    }
    params = {"api_key": token}
    sid = str(source_id or "").strip()
    if sid:
        attempts = [
            ("DELETE", f"{base}/Videos/{quote(iid, safe='')}/AlternateSources/{quote(sid, safe='')}", {}),
            ("DELETE", f"{base}/emby/Videos/{quote(iid, safe='')}/AlternateSources/{quote(sid, safe='')}", {}),
            ("DELETE", f"{base}/Videos/{quote(iid, safe='')}/AlternateSources/{quote(sid, safe='')}"),
            ("DELETE", f"{base}/emby/Videos/{quote(iid, safe='')}/AlternateSources/{quote(sid, safe='')}"),
        ]
    else:
        attempts = [
            ("DELETE", f"{base}/Videos/{quote(iid, safe='')}/AlternateSources", {}),
            ("DELETE", f"{base}/emby/Videos/{quote(iid, safe='')}/AlternateSources", {}),
            ("DELETE", f"{base}/Videos/{quote(iid, safe='')}/AlternateSources"),
            ("DELETE", f"{base}/emby/Videos/{quote(iid, safe='')}/AlternateSources"),
        ]
    last_err = ""
    for attempt in attempts:
        if len(attempt) == 3:
            method, url, attempt_params = attempt
        else:
            method, url = attempt
            attempt_params = params
        try:
            resp = _requests_request(
                method,
                url,
                params=attempt_params,
                headers=headers,
                timeout=timeout,
                proxy_scope="service",
            )
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            continue
        status = int(getattr(resp, "status_code", 0) or 0)
        if status in (200, 202, 204):
            return True, ""
        body = (getattr(resp, "text", "") or "").strip()[:200]
        last_err = f"HTTP {status}: {body}" if body else f"HTTP {status}"
    if sid:
        return False, last_err or "删除指定 Emby 附加版本失败"
    return False, last_err or "删除 Emby 附加版本失败"


def _emby_delete_media_for_result(config: dict, result_entry: dict) -> dict:
    emby_runtime = _resolve_self_service_emby_runtime(config)
    base_url = emby_runtime.get("base_url") or ""
    api_key = emby_runtime.get("api_key") or ""
    if not base_url or not api_key:
        return {"ok": False, "message": "未配置 Emby 地址或 API Key。"}

    meta = _extract_self_service_request_meta(result_entry)
    title = str(meta.get("title") or "").strip()
    year = str(meta.get("year") or "").strip()
    request_type = str(meta.get("type") or "").strip()
    if not title:
        return {"ok": False, "message": "该记录缺少片名，无法定位 Emby 实体资源。"}

    preferred_user_id = ""
    try:
        preferred_user_id = str(
            ((config.get("drama_calendar") or {}).get("emby_gap_fill") or {}).get("user_id")
            or ""
        ).strip()
    except Exception:
        preferred_user_id = ""

    user_id, user_err = _emby_resolve_user_id(base_url, api_key, preferred_user_id)
    if not user_id:
        return {"ok": False, "message": f"解析 Emby 用户失败：{user_err or '未知错误'}"}

    items, search_err = _emby_search_user_items_for_delete(
        base_url,
        api_key,
        user_id,
        title,
        request_type,
    )
    if search_err:
        return {"ok": False, "message": search_err}

    picked, pick_err = _select_emby_delete_candidate(
        items,
        title=title,
        year=year,
        request_type=request_type,
    )
    if not isinstance(picked, dict):
        return {"ok": False, "message": pick_err or "未匹配到可删除资源"}

    item_id = str(picked.get("Id") or "").strip()
    item_name = str(picked.get("Name") or title).strip() or title
    item_year = _emby_item_year(picked)
    ok, delete_err = _emby_delete_item(base_url, api_key, item_id, timeout=25)
    if not ok:
        return {"ok": False, "message": delete_err or "删除失败"}

    return {
        "ok": True,
        "item_id": item_id,
        "item_name": item_name,
        "item_year": item_year,
        "title": title,
        "year": year,
        "type": request_type,
    }


def _search_hdhive_resource_urls(
    query: str,
    max_results: int = 5,
    cookie_header: str = "",
    base_url: str = "https://hdhive.com",
    request_timeout: int = 20,
):
    query = (query or "").strip()
    if not query:
        return [], [], [], []
    base_url = (base_url or "https://hdhive.com").rstrip('/')
    encoded = quote_plus(query)
    search_urls = [
        f"{base_url}/search?keyword={encoded}",
        f"{base_url}/search?q={encoded}",
        f"{base_url}/search?query={encoded}",
        f"{base_url}/?keyword={encoded}",
        f"{base_url}/?q={encoded}",
        f"{base_url}/search/{encoded}",
    ]
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": f"{base_url}/",
    }
    json_headers = dict(headers)
    json_headers["Accept"] = "application/json, text/plain, */*"
    if cookie_header:
        headers["Cookie"] = cookie_header
        json_headers["Cookie"] = cookie_header

    debug_info = []

    results = []
    tmdb_urls = []
    tmdb_ids = []
    for url in search_urls:
        _fetch_hdhive_urls_from_url(
            url,
            headers,
            base_url,
            results,
            max_results,
            debug_info,
            tmdb_urls=tmdb_urls,
            tmdb_ids=tmdb_ids,
            request_timeout=request_timeout,
        )
        if len(results) >= max_results:
            return results, debug_info, tmdb_urls, tmdb_ids

        try:
            html_text = _requests_get(url, timeout=request_timeout, headers=headers, proxy_scope="service").text
        except Exception:
            html_text = ""
        next_data = _extract_next_data_json(html_text)
        if next_data:
            debug_info.append("next_data=found")
            _walk_json_for_hdhive_urls(next_data, base_url, results, max_results)
        else:
            debug_info.append("next_data=missing")
        if len(results) >= max_results:
            return results, debug_info, tmdb_urls, tmdb_ids

        # Try Next.js data endpoint
        try:
            build_id = None
            page_path = "/search"
            if isinstance(next_data, dict):
                build_id = next_data.get("buildId") or next_data.get("build_id")
                page_path = next_data.get("page") or page_path
            if not build_id and html_text:
                build_id_match = re.search(r'"buildId"\s*:\s*"([^"]+)"', html_text)
                if build_id_match:
                    build_id = build_id_match.group(1)
            if build_id:
                debug_info.append(f"build_id={build_id}")
                if not str(page_path).startswith("/"):
                    page_path = f"/{page_path}"
                data_urls = [
                    f"{base_url}/_next/data/{build_id}{page_path}.json?keyword={encoded}",
                    f"{base_url}/_next/data/{build_id}{page_path}.json?q={encoded}",
                    f"{base_url}/_next/data/{build_id}{page_path}.json?query={encoded}",
                ]
                for durl in data_urls:
                    try:
                        dresp = _requests_get(durl, timeout=request_timeout, headers=headers, proxy_scope="service")
                    except Exception:
                        continue
                    debug_info.append(f"data_url={durl} status={getattr(dresp, 'status_code', 'NA')}")
                    if dresp.status_code != 200 or not dresp.text:
                        continue
                    raw = dresp.text.strip()
                    if raw.startswith(")]}'"):
                        raw = raw.split("\n", 1)[-1]
                    try:
                        data = json.loads(raw)
                    except Exception:
                        data = None
                    if data is not None:
                        _walk_json_for_hdhive_urls(data, base_url, results, max_results)
                        _collect_tmdb_urls_from_text(raw, base_url, tmdb_urls, max_results)
                        _collect_tmdb_ids_from_json(data, tmdb_ids, max_results)
                        if len(results) >= max_results:
                            return results, debug_info, tmdb_urls, tmdb_ids
        except Exception:
            pass

        # Try x-nextjs-data header for JSON payload
        try:
            headers_json = dict(headers)
            headers_json["x-nextjs-data"] = "1"
            jresp = _requests_get(url, timeout=request_timeout, headers=headers_json, proxy_scope="service")
            debug_info.append(f"nextjs_data={getattr(jresp, 'status_code', 'NA')}")
            if jresp.status_code == 200 and jresp.text:
                raw = jresp.text.strip()
                if raw.startswith(")]}'"):
                    raw = raw.split("\n", 1)[-1]
                try:
                    data = json.loads(raw)
                except Exception as json_err:
                    data = None
                    debug_info.append(f"nextjs_json=err:{type(json_err).__name__}")
                if data is not None:
                    debug_info.append("nextjs_json=ok")
                    _walk_json_for_hdhive_urls(data, base_url, results, max_results)
                    _collect_tmdb_urls_from_text(raw, base_url, tmdb_urls, max_results)
                    _collect_tmdb_ids_from_json(data, tmdb_ids, max_results)
                    if len(results) >= max_results:
                        return results, debug_info, tmdb_urls, tmdb_ids
        except Exception:
            pass

        # Try common JSON API endpoints (best-effort)
        api_urls = [
            f"{base_url}/api/search?keyword={encoded}",
            f"{base_url}/api/search?q={encoded}",
            f"{base_url}/api/search?query={encoded}",
            f"{base_url}/api/resources/search?keyword={encoded}",
            f"{base_url}/api/resource/search?keyword={encoded}",
            f"{base_url}/go-api/search?keyword={encoded}",
            f"{base_url}/go-api/search?q={encoded}",
        ]
        for api_url in api_urls:
            try:
                aresp = _requests_get(api_url, timeout=request_timeout, headers=json_headers, proxy_scope="service")
            except Exception:
                continue
            debug_info.append(f"api_url={api_url} status={getattr(aresp, 'status_code', 'NA')}")
            if aresp.status_code != 200 or not aresp.text:
                continue
            raw = aresp.text.strip()
            if raw.startswith(")]}'"):
                raw = raw.split("\n", 1)[-1]
            try:
                data = json.loads(raw)
            except Exception as json_err:
                debug_info.append(f"api_json=err:{type(json_err).__name__}")
                data = None
            if data is not None:
                debug_info.append("api_json=ok")
                _walk_json_for_hdhive_urls(data, base_url, results, max_results)
                _collect_tmdb_urls_from_text(raw, base_url, tmdb_urls, max_results)
                _collect_tmdb_ids_from_json(data, tmdb_ids, max_results)
                if len(results) >= max_results:
                    return results, debug_info, tmdb_urls, tmdb_ids

        # Try RSC parameter (some pages require _rsc)
        try:
            rsc_url = f"{url}{'&' if '?' in url else '?'}_rsc={int(time.time() * 1000)}"
            rresp = _requests_get(rsc_url, timeout=request_timeout, headers=headers, proxy_scope="service")
            debug_info.append(f"rsc_url={rsc_url} status={getattr(rresp, 'status_code', 'NA')}")
            if rresp.status_code == 200 and rresp.text:
                _collect_hdhive_urls_from_text(rresp.text, base_url, results, max_results)
                _collect_from_next_f(rresp.text, base_url, results, max_results)
                _collect_tmdb_urls_from_text(rresp.text, base_url, tmdb_urls, max_results)
                if len(results) >= max_results:
                    return results, debug_info, tmdb_urls, tmdb_ids
        except Exception:
            pass

        if not results and (tmdb_urls or tmdb_ids):
            for tmdb_url in tmdb_urls[:10]:
                _fetch_hdhive_urls_from_url(
                    tmdb_url,
                    headers,
                    base_url,
                    results,
                    max_results,
                    debug_info,
                    request_timeout=request_timeout,
                )
                if len(results) >= max_results:
                    return results, debug_info, tmdb_urls, tmdb_ids
            for key in tmdb_ids[:10]:
                try:
                    mt, tid = key.split(":", 1)
                except Exception:
                    continue
                tmdb_url = f"{base_url}/tmdb/{mt}/{tid}?_rsc={int(time.time() * 1000)}"
                _fetch_hdhive_urls_from_url(
                    tmdb_url,
                    headers,
                    base_url,
                    results,
                    max_results,
                    debug_info,
                    request_timeout=request_timeout,
                )
                if len(results) >= max_results:
                    return results, debug_info, tmdb_urls, tmdb_ids

        if results:
            break
    return results, debug_info, tmdb_urls, tmdb_ids


def _run_self_service_request(payload: dict) -> None:
    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    request_id = (payload.get("request_id") or "").strip()
    query = payload.get("query", "")
    title = payload.get("title", "") or ""
    target_ids = payload.get("notify_targets") or payload.get("targets", [])
    max_results = int(payload.get("max_results", 5) or 5)
    max_results = max(1, min(max_results, 20))
    # Fetch a wider candidate pool, then rank/filter down to max_results.
    # Keep these caps tighter to reduce overall latency in API mode.
    search_fetch_limit = max(max_results, 8)
    open_api_pick_limit = max(max_results, 8)
    hdhive_cookie = payload.get("hdhive_cookie", "") or ""
    base_url = payload.get("base_url", "") or "https://hdhive.com"
    request_type = payload.get("type", "")
    request_year = payload.get("year", "")
    request_note = payload.get("note", "")
    direct_url = (payload.get("hdhive_url", "") or "").strip()
    use_open_api = bool(payload.get("use_open_api"))
    resource_provider = _normalize_self_service_resource_provider(payload.get("resource_provider"))
    wants_hdhive_provider = resource_provider in ("hdhive", "all")
    wants_pansou_provider = resource_provider in ("pansou", "all")
    open_api_key = (payload.get("hdhive_open_api_key") or "").strip()
    open_api_local_rate_limit = _normalize_self_service_open_api_rate_limit_per_minute(
        payload.get("open_api_local_rate_limit_per_minute"),
        default=_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    )
    open_api_no_site_fallback = bool(payload.get("open_api_no_site_fallback", True))
    tmdb_id_input = (payload.get("tmdb_id") or "").strip()
    unlock_threshold = int(payload.get("unlock_threshold", 0) or 0)
    allow_open_api_direct = bool(payload.get("open_api_direct_unlock", False))
    storage_mode = _normalize_self_service_storage_mode(payload.get("storage_mode", "any"))
    storage_label = _storage_mode_label(storage_mode)
    if storage_mode == "115":
        search_fetch_limit = max(max_results, 6)
        open_api_pick_limit = max(max_results, 5)
    dolby_preference = str(payload.get("dolby_preference", "any") or "any").lower()
    if dolby_preference not in ("any", "prefer", "exclude"):
        dolby_preference = "any"
    dolby_label = _dolby_preference_label(dolby_preference)
    resolution_preference = _normalize_resolution_pref(payload.get("resolution", "") or "")
    resolution_label = _resolution_preference_label(resolution_preference)
    advanced_mode = bool(payload.get("advanced_mode"))
    explicit_seasons = _parse_season_input(payload.get("season"))
    requested_seasons = explicit_seasons or _extract_season_candidates(title) or _extract_season_candidates(query)
    season_strict = bool(explicit_seasons)
    season_label = _format_season_label(requested_seasons)
    title_for_search = _strip_season_tokens(title) if requested_seasons else title
    requester_account = _normalize_self_service_requester_account(
        payload.get("requester_account")
        or payload.get("emby_user_name")
        or ""
    )
    requester_binding = {
        "account": requester_account,
        "name": str(payload.get("emby_user_name") or requester_account or "").strip(),
        "id": str(payload.get("emby_user_id") or "").strip(),
        "verified": bool(payload.get("emby_user_verified")),
    }
    requester_label = _format_self_service_emby_binding_label(requester_binding)
    result_extras_base = {
        "requester_account": requester_account,
        "emby_user_name": str(requester_binding.get("name") or requester_account or "").strip(),
        "emby_user_id": str(requester_binding.get("id") or "").strip(),
        "emby_user_verified": bool(requester_binding.get("verified")),
        "request_title": title,
        "request_year": request_year,
        "request_type": request_type,
        "request_season": str(payload.get("season") or "").strip(),
        "request_resolution": resolution_preference,
        "open_api_local_rate_limit_per_minute": open_api_local_rate_limit,
        "open_api_no_site_fallback": open_api_no_site_fallback,
        "resource_provider": resource_provider,
    }

    def _inject_requester_detail(detail_text: str) -> str:
        text = str(detail_text or "").strip()
        if not requester_label:
            return text
        prefix = f"Emby用户: {requester_label}"
        if not text:
            return prefix
        if text.startswith(prefix):
            return text
        return prefix + "\n" + text

    def _record_result(success: bool, detail: str = "", resolved: bool = False) -> None:
        if success:
            msg = "✅ 资源已入库，请等待3-5分钟后进入服务器观看。"
        elif resolved:
            msg = "⚠️ 已解析到资源链接，但入库失败。"
        else:
            msg = "❌ 资源未找到，请联系管理员。"
        if not detail:
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"年份: {request_year}" if request_year else "",
                f"杜比: {dolby_label}" if dolby_preference != "any" else "",
                f"季: {season_label}" if season_label else "",
                f"分辨率: {resolution_label}" if resolution_preference else "",
            ])
        detail = _inject_requester_detail(detail)
        if request_id:
            status = "success" if success else ("partial" if resolved else "error")
            _set_self_service_result(request_id, status, msg, detail, extras=result_extras_base)
        _self_service_notify_result(target_ids, success, detail=detail, resolved=resolved)

    def _try_interactive_fallback(reason: str = "") -> bool:
        if advanced_mode or not bool(payload.get("allow_interactive_fallback")):
            return False
        if not (use_open_api or wants_pansou_provider):
            return False
        fallback_payload = dict(payload)
        fallback_payload["advanced_mode"] = True
        fallback_payload["allow_interactive_fallback"] = False
        fallback_note = str(fallback_payload.get("note") or "").strip()
        reason_text = str(reason or "").strip()
        marker = "interactive_fallback"
        if reason_text:
            marker = f"{marker}:{reason_text}"
        fallback_payload["note"] = f"{fallback_note}; {marker}" if fallback_note else marker
        _append_self_service_log([
            f"[{ts}] [INFO] fallback_to_interactive query={query} reason={reason_text or '-'}"
        ])
        _run_self_service_request(fallback_payload)
        return True

    if not wants_hdhive_provider:
        use_open_api = False
    if use_open_api and direct_url and not allow_open_api_direct:
        use_open_api = False

    _append_self_service_log([
        f"[{ts}] [INFO] submit query={query} requester={requester_label or '-'} targets={target_ids}"
    ])

    dolby_url_cache: dict = {}

    def _apply_dolby_preference_to_urls(urls: list) -> list:
        if dolby_preference == "any":
            return urls
        if not urls:
            return urls
        detected = {}
        for u in urls:
            detected[u] = _hdhive_url_is_dolby(u, base_url, hdhive_cookie, cache=dolby_url_cache)
        if dolby_preference == "exclude":
            return [u for u in urls if detected.get(u) is not True]
        # prefer
        dolby_urls = [u for u in urls if detected.get(u) is True]
        unknown_urls = [u for u in urls if detected.get(u) is None]
        non_dolby_urls = [u for u in urls if detected.get(u) is False]
        return dolby_urls + unknown_urls + non_dolby_urls

    def _try_cookie_unlock_fallback_for_slug(slug: str, *, reason: str = "", resource_item: Optional[dict] = None) -> tuple[Optional[dict], str, str]:
        slug = _normalize_hdhive_test_slug(slug or "")
        if not slug:
            return None, "", "Cookie 兜底跳过：资源 slug 无效"
        if open_api_no_site_fallback:
            return None, "", "Cookie 兜底跳过：已启用仅走 Open API"
        if not hdhive_cookie:
            return None, "", "Cookie 兜底跳过：未配置 HDHive Cookie"
        try:
            import telegram_monitor as tg_monitor
            tg_config = tg_monitor.load_config()
            if isinstance(tg_config, dict):
                tg_config["hdhive_cookie"] = hdhive_cookie
                tg_config["hdhive_base_url"] = base_url
                tg_config["hdhive_auto_unlock_points_threshold"] = unlock_threshold
            tg_monitor.current_config = tg_config
            hdhive_url = f"{base_url.rstrip('/')}/resource/{slug}"
            episode_hint = " ".join(
                str(part or "").strip()
                for part in (
                    _resource_title(resource_item or {}),
                    title,
                    query,
                    season_label,
                )
                if str(part or "").strip()
            )
            resolved_url, resolved_note = tg_monitor._resolve_hdhive_115_url_with_note_sync(
                hdhive_url,
                episode_hint_text=episode_hint,
            )
        except Exception as e:
            return None, "", f"Cookie 兜底异常: {type(e).__name__}: {e}"

        if not resolved_url:
            return None, "", f"Cookie 兜底失败: {resolved_note or '未解析到链接'}"
        note = "Cookie 兜底成功"
        if resolved_note:
            note = f"{note}（{resolved_note}）"
        if reason:
            note = f"{reason}；{note}"
        data = dict(resource_item or {})
        data["slug"] = slug
        data["url"] = resolved_url
        data["full_url"] = resolved_url
        data["already_owned"] = bool(data.get("already_owned") or data.get("is_unlocked"))
        return data, resolved_url, note

    def _fetch_pansou_resources() -> tuple[list, str]:
        if not wants_pansou_provider or direct_url:
            return [], ""
        if not bool(payload.get("pansou_enabled")):
            return [], "PanSou 未启用"
        pansou_base_url = str(payload.get("pansou_base_url") or "").strip().rstrip("/")
        cloud_types = _pansou_cloud_types_for_storage(payload.get("pansou_cloud_types") or [], storage_mode)
        pansou_keyword = str(payload.get("pansou_query") or "").strip() or title_for_search or title or query
        return _pansou_search_resources(
            base_url=pansou_base_url,
            keyword=pansou_keyword,
            max_results=max(search_fetch_limit, max_results),
            auth_token=str(payload.get("pansou_auth_token") or "").strip(),
            cloud_types=cloud_types,
            source_type=str(payload.get("pansou_source_type") or "all").strip().lower(),
            plugins=payload.get("pansou_plugins") or [],
            channels=payload.get("pansou_channels") or [],
            filter_include=[],
            filter_exclude=["预告", "花絮"],
        )

    def _handle_direct_resources(resources: list, source_label_text: str, provider_key: str) -> bool:
        resource_items = [dict(item) for item in (resources or []) if isinstance(item, dict)]
        if not resource_items:
            return False
        if requested_seasons:
            matched = []
            unknown = []
            for item in resource_items:
                season_res = _resource_match_seasons(item, requested_seasons)
                if season_res is True:
                    matched.append(item)
                elif season_res is None:
                    unknown.append(item)
            if matched:
                resource_items = matched
            elif season_strict and unknown:
                resource_items = unknown
            elif season_strict:
                return False
        if resolution_preference:
            matched = [item for item in resource_items if _resource_match_resolution(item, resolution_preference)]
            if matched:
                resource_items = matched
        if storage_mode in ("115", "115_123"):
            expanded_items = []
            expanded_seen = set()
            expand_count = 0
            for item in resource_items:
                item_provider = str(item.get("provider") or "").strip().lower()
                item_source = str(item.get("_source") or "").strip().lower()
                if provider_key != "pansou" and item_provider != "pansou" and item_source != "pansou":
                    continue
                full_url = _build_hdhive_full_url(item)
                if (
                    full_url
                    and full_url.startswith(("http://", "https://"))
                    and not _is_115_url(full_url)
                    and expand_count < 8
                ):
                    nested_urls = _resolve_pansou_nested_115_urls(full_url, expected_title=_resource_title(item) or title or query)
                    expand_count += 1
                    for nested_url in nested_urls:
                        if not _is_115_url(nested_url) or nested_url in expanded_seen:
                            continue
                        expanded_seen.add(nested_url)
                        copied = dict(item)
                        copied["url"] = nested_url
                        copied["full_url"] = nested_url
                        copied["storage_type"] = "115"
                        tags = copied.get("tags") if isinstance(copied.get("tags"), list) else []
                        copied["tags"] = list(dict.fromkeys([*tags, "115", "二级跳转"]))
                        desc = str(copied.get("description") or "").strip()
                        detail_note = f"详情页: {full_url}"
                        copied["description"] = "\n".join(part for part in (desc, detail_note) if part)
                        expanded_items.append(copied)
            if expanded_items:
                resource_items = expanded_items + resource_items
                _append_self_service_log([
                    f"[{ts}] [INFO] pansou nested 115 expanded query={query} expanded={len(expanded_items)} probed={expand_count}"
                ])
        if storage_mode != "any":
            filtered = []
            for item in resource_items:
                full_url = _build_hdhive_full_url(item)
                guess = _resource_guess_storage_mode(item)
                if full_url:
                    if _is_115_url(full_url):
                        guess = "115"
                    elif _is_123_url(full_url):
                        guess = "123"
                if guess and not _storage_guess_matches_mode(guess, storage_mode):
                    continue
                filtered.append(item)
            if filtered:
                resource_items = filtered
        if dolby_preference != "any":
            tagged = [(item, _resource_is_dolby(item)) for item in resource_items]
            if dolby_preference == "exclude":
                resource_items = [item for item, is_dolby in tagged if not is_dolby]
            else:
                resource_items = [item for item, is_dolby in tagged if is_dolby] + [item for item, is_dolby in tagged if not is_dolby]
        if not resource_items:
            return False

        if advanced_mode:
            interactive_resources, filtered_out, unknown_storage_count = _build_self_service_interactive_resources(
                resource_items,
                base_url=base_url,
                open_api_key=open_api_key,
                requested_seasons=requested_seasons,
                resolution_preference=resolution_preference,
                dolby_preference=dolby_preference,
                storage_mode=storage_mode,
                open_api_local_rate_limit_per_minute=open_api_local_rate_limit,
            )
            if not interactive_resources:
                return False
            manual_transfer_supported = bool(
                _get_115_cookie(payload)
                and _get_115_target_cid(payload)
                and Client115
                and storage_mode != "123"
            )
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                "模式: 高级交互",
                f"来源: {source_label_text}",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"候选资源: {len(interactive_resources)} 条",
                f"已过滤已知非目标网盘: {filtered_out} 条" if filtered_out else "",
                f"待判定网盘已过滤: {unknown_storage_count} 条" if unknown_storage_count and storage_mode != "any" else "",
                "说明: 已跳过自动优先级筛选与自动转存，请手动选择资源",
                "说明: 当前仅支持手动转存到 115" if not manual_transfer_supported else "",
            ], max_lines=10, max_line_len=220)
            detail = _inject_requester_detail(detail)
            extras = {
                "advanced_mode": True,
                "resources": interactive_resources,
                "interactive_meta": {
                    "title": title,
                    "query": query,
                    "storage_mode": storage_mode,
                    "storage_label": storage_label,
                    "request_type": request_type,
                    "request_year": request_year,
                    "season_label": season_label,
                    "resolution_label": resolution_label,
                    "dolby_label": dolby_label,
                    "manual_transfer_supported": manual_transfer_supported,
                    "requester_label": requester_label,
                    "provider": provider_key,
                    "source_label": source_label_text,
                },
            }
            _set_self_service_result(
                request_id,
                "interactive",
                f"已找到 {len(interactive_resources)} 条候选资源，请手动选择转存。",
                detail,
                extras=extras,
            )
            ready_detail = _build_self_service_detail([
                f"Emby用户: {requester_label}" if requester_label else "",
                f"片名: {title}" if title else "",
                f"来源: {source_label_text}",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"候选资源: {len(interactive_resources)} 条",
                "说明: 请到页面手动选择转存",
            ])
            _self_service_notify_interactive_ready(target_ids, ready_detail)
            _append_self_service_log([f"[{ts}] [INFO] {provider_key} interactive ready query={query} resources={len(interactive_resources)}"])
            return True

        sorted_items = _sort_hdhive_resources(resource_items, resolution_preference=resolution_preference)
        fallback_non115 = None
        filtered_count = 0
        for item in sorted_items[:max(search_fetch_limit, max_results)]:
            full_url = _build_hdhive_full_url(item)
            if not full_url:
                continue
            if not _match_storage_mode(full_url, storage_mode):
                filtered_count += 1
                continue
            if storage_mode == "any" and not _is_115_url(full_url):
                if fallback_non115 is None:
                    fallback_non115 = (item, full_url)
                continue
            transfer_ok, transfer_note = _try_115_share_transfer(full_url, payload)
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"来源: {source_label_text}",
                f"资源: {_format_resource_line(item)}",
                f"链接: {full_url}",
                f"入库: {transfer_note}" if transfer_note else "",
                f"杜比: {dolby_label}" if dolby_preference != "any" else "",
                f"分辨率: {resolution_label}" if resolution_preference else "",
            ])
            _record_result(transfer_ok, detail=detail, resolved=bool(full_url))
            _append_self_service_log([f"[{ts}] [INFO] {provider_key} direct transfer={transfer_ok} note={transfer_note} filtered={filtered_count}"])
            return True
        if fallback_non115:
            item, full_url = fallback_non115
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"来源: {source_label_text}",
                f"资源: {_format_resource_line(item)}",
                f"链接: {full_url}",
                "入库: 当前仅支持自动转存 115 链接",
            ])
            _record_result(False, detail=detail, resolved=True)
            _append_self_service_log([f"[{ts}] [WARN] {provider_key} only non115 resource query={query}"])
            return True
        return False

    if not target_ids:
        _append_self_service_log([f"[{ts}] [WARN] no targets configured"])
        if request_id:
            detail = _build_self_service_detail([
                f"Emby用户: {requester_label}" if requester_label else "",
                f"片名: {title}" if title else "",
                f"年份: {request_year}" if request_year else "",
                "说明: 未配置通知用户",
            ])
            _set_self_service_result(request_id, "error", "未配置通知用户。", detail)
        return

    if advanced_mode and not use_open_api and not wants_pansou_provider:
        detail = _build_self_service_detail([
            f"片名: {title}" if title else "",
            "模式: 高级交互",
            "说明: 高级交互模式当前仅支持 HDHive Open API 或 PanSou 搜索",
        ])
        _record_result(False, detail=detail, resolved=False)
        _append_self_service_log([f"[{ts}] [WARN] interactive mode requires open api or pansou query={query}"])
        return

    pansou_resources = []
    pansou_error = ""
    if wants_pansou_provider and not direct_url:
        pansou_resources, pansou_error = _fetch_pansou_resources()
        _append_self_service_log([
            f"[{ts}] [INFO] pansou candidates query={query} resources={len(pansou_resources)} error={pansou_error[:160] if pansou_error else '-'}"
        ])
        if resource_provider == "pansou":
            if _handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
                return
            if pansou_resources and _try_interactive_fallback("pansou_candidates_not_auto_usable"):
                return
            if pansou_resources and not pansou_error:
                filter_notes = []
                if storage_label != "不限":
                    filter_notes.append(f"网盘={storage_label}")
                if season_label:
                    filter_notes.append(f"季={season_label}")
                if resolution_label:
                    filter_notes.append(f"分辨率={resolution_label}")
                if dolby_preference != "any":
                    filter_notes.append(f"杜比={dolby_label}")
                filter_desc = "、".join(filter_notes) if filter_notes else "当前筛选条件"
                pansou_error = f"PanSou 返回 {len(pansou_resources)} 条候选，但被{filter_desc}过滤"
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                "来源: PanSou 搜索",
                f"说明: {pansou_error}" if pansou_error else "说明: 未找到可用资源",
                f"杜比: {dolby_label}" if dolby_preference != "any" else "",
                f"分辨率: {resolution_label}" if resolution_preference else "",
            ], max_lines=10)
            _record_result(False, detail=detail, resolved=False)
            return
        if advanced_mode and not use_open_api:
            if _handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
                return
            fallback_lines = [
                f"片名: {title}" if title else "",
                "模式: 高级交互",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                "来源: PanSou 搜索",
                f"说明: {pansou_error}" if pansou_error else "说明: PanSou 未找到可展示候选",
            ]
            if wants_hdhive_provider:
                fallback_lines.append("说明: 影巢 Cookie 解析不能生成高级候选列表；如需影巢候选请启用 Open API，或关闭高级交互走自动解析")
            detail = _build_self_service_detail(fallback_lines, max_lines=10)
            _record_result(False, detail=detail, resolved=False)
            _append_self_service_log([
                f"[{ts}] [WARN] interactive all cookie mode no pansou resources query={query} error={pansou_error[:160] if pansou_error else '-'}"
            ])
            return

    if use_open_api:
        if not open_api_key:
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                "说明: Open API Key 缺失",
            ])
            _record_result(False, detail=detail, resolved=False)
            _append_self_service_log([f"[{ts}] [WARN] open_api missing api key"])
            return

        # Direct resource slug unlock
        if direct_url:
            slug = _normalize_hdhive_test_slug(direct_url)
            if not slug:
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    "说明: 无法识别资源链接",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] open_api direct invalid slug url={direct_url}"])
                return
            unlock_points = None
            already_owned = False
            full_url = ""
            if hdhive_cookie:
                unlock_points = _hdhive_cookie_query_unlock_points(slug, hdhive_cookie)
            if unlock_points is not None and unlock_points > 0 and unlock_points > unlock_threshold:
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    "来源: Open API 直链",
                    f"说明: 需要 {unlock_points} 积分 > 阈值 {unlock_threshold}，已跳过解锁",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] open_api direct points {unlock_points} > threshold {unlock_threshold} slug={slug}"])
                return
            if not allow_open_api_direct:
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    "来源: Open API 直链",
                    "说明: Open API 直链解锁已关闭，无法通过 slug 获取分享链接",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] open_api direct unlock disabled slug={slug}"])
                return
            direct_source_label = "Open API 直链"
            unlock_resp = _hdhive_open_api_unlock(
                base_url,
                open_api_key,
                slug,
                local_rate_limit_per_minute=open_api_local_rate_limit,
            )
            if not unlock_resp.get("success"):
                open_api_reason = _describe_hdhive_open_api_failure(unlock_resp)
                if _hdhive_open_api_failure_is_transient(unlock_resp):
                    fallback_data, fallback_url, fallback_note = _try_cookie_unlock_fallback_for_slug(
                        slug,
                        reason=open_api_reason,
                    )
                    if fallback_url:
                        data = fallback_data or {}
                        full_url = fallback_url
                        already_owned = bool(data.get("already_owned") or data.get("is_unlocked")) if isinstance(data, dict) else False
                        is_dolby = _resource_is_dolby(data) if isinstance(data, dict) else False
                        direct_source_label = fallback_note
                        _append_self_service_log([f"[{ts}] [INFO] open_api direct cookie_fallback success slug={slug}"])
                    else:
                        msg = str(unlock_resp.get("description") or unlock_resp.get("message") or "Open API 解锁失败")
                        detail = _build_self_service_detail([
                            f"片名: {title}" if title else "",
                            f"网盘: {storage_label}" if storage_label != "不限" else "",
                            "来源: Open API 直链",
                            open_api_reason,
                            fallback_note,
                            f"说明: {msg}",
                            f"分辨率: {resolution_label}" if resolution_preference else "",
                        ], max_lines=10)
                        _record_result(False, detail=detail, resolved=False)
                        _append_self_service_log([f"[{ts}] [WARN] open_api direct cookie_fallback failed slug={slug} note={fallback_note[:120]}"])
                        return
                else:
                    msg = str(unlock_resp.get("description") or unlock_resp.get("message") or "Open API 解锁失败")
                    detail = _build_self_service_detail([
                        f"片名: {title}" if title else "",
                        f"网盘: {storage_label}" if storage_label != "不限" else "",
                        f"说明: {msg}",
                        f"分辨率: {resolution_label}" if resolution_preference else "",
                    ])
                    _record_result(False, detail=detail, resolved=False)
                    _append_self_service_log([f"[{ts}] [WARN] open_api unlock failed slug={slug} msg={msg[:120]}"])
                    return
            else:
                data = unlock_resp.get("data") if isinstance(unlock_resp, dict) else {}
                already_owned = bool(data.get("already_owned") or data.get("is_unlocked")) if isinstance(data, dict) else False
                full_url = _build_hdhive_full_url(data) if isinstance(data, dict) else ""
                is_dolby = _resource_is_dolby(data) if isinstance(data, dict) else False
            if dolby_preference == "exclude" and is_dolby:
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    f"来源: {direct_source_label}",
                    "说明: 杜比资源已排除",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] open_api direct excluded dolby slug={slug}"])
                return
            if not full_url and isinstance(data, dict):
                full_url = _build_hdhive_full_url(data)
            if not full_url:
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    "来源: Open API 直链",
                    "说明: Open API 未返回可用链接",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] open_api direct no url slug={slug} already_owned={already_owned}"])
                return
            if full_url and not _match_storage_mode(full_url, storage_mode):
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    f"来源: {direct_source_label}",
                    "说明: 非目标网盘，已过滤",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] open_api non-115 filtered slug={slug}"])
                return
            if full_url:
                _remember_hdhive_cached_unlocked_url(
                    slug,
                    full_url,
                    requested_seasons=requested_seasons,
                    title=_resource_title(data) if isinstance(data, dict) else title,
                    episode_hint_text=" ".join(part for part in (_resource_title(data) if isinstance(data, dict) else "", title, query, season_label) if part),
                )
            transfer_ok, transfer_note = _try_115_share_transfer(full_url, payload)
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"来源: {direct_source_label}",
                f"链接: {full_url}" if full_url else "",
                f"入库: {transfer_note}" if transfer_note else "",
                f"杜比: {dolby_label}" if dolby_preference != "any" else "",
                f"分辨率: {resolution_label}" if resolution_preference else "",
            ])
            _record_result(transfer_ok, detail=detail, resolved=bool(full_url))
            _append_self_service_log([f"[{ts}] [INFO] open_api direct transfer={transfer_ok} note={transfer_note} slug={slug}"])
            return

        media_type = _self_service_request_type_to_media_type(request_type)

        query_terms = []
        for candidate in (title_for_search, title, query):
            text = str(candidate or "").strip()
            if text and text not in query_terms:
                query_terms.append(text)

        collected_resources = []
        seen_resource_keys = set()

        def _append_open_api_resource(raw_item: dict, **meta) -> None:
            if not isinstance(raw_item, dict):
                return
            item = dict(raw_item)
            provider = str(meta.get("provider") or item.get("provider") or item.get("_provider") or "").strip().lower()
            source_marker = str(meta.get("_source") or item.get("_source") or "").strip().lower()
            is_pansou_item = provider == "pansou" or source_marker == "pansou"
            full_url = _build_hdhive_full_url(item)
            slug = ""
            if not is_pansou_item:
                slug = _normalize_hdhive_test_slug(
                    item.get("slug")
                    or item.get("resource_slug")
                    or item.get("url")
                    or item.get("full_url")
                    or ""
                )
            elif item.get("slug"):
                slug = str(item.get("slug") or "").strip()
            if slug and not is_pansou_item:
                item["slug"] = slug
            key = (
                f"pansou:{full_url or str(item.get('url') or '').strip() or _normalize_title_for_match(_resource_title(item))}"
                if is_pansou_item
                else (slug or full_url or str(item.get("url") or "").strip() or _normalize_title_for_match(_resource_title(item)))
            )
            if not key or key in seen_resource_keys:
                return
            seen_resource_keys.add(key)
            if meta:
                item.update(meta)
            collected_resources.append(item)

        def _append_pansou_resources_to_collection() -> int:
            before_count = len(collected_resources)
            for item in pansou_resources or []:
                _append_open_api_resource(item, _source="pansou", provider="pansou")
            return len(collected_resources) - before_count

        keyword_search_limit = max(max_results * 2, 8)
        keyword_probe_limit = min(max(max_results, 1), 2)
        if storage_mode == "115":
            keyword_search_limit = max(max_results + 1, 6)
            keyword_probe_limit = min(max(max_results, 1), 2)
        keyword_slugs = []
        keyword_slug_count = 0
        tv_tmdb_ids = []
        movie_tmdb_ids = []
        tmdb_ids = []
        tmdb_call_count = 0
        resource_query_success_count = 0
        resource_query_transient_error_count = 0
        resource_query_empty_success_count = 0
        resource_query_error_reasons = []
        open_api_no_resource_diagnostics = []
        search_cache_miss_hit = False
        search_cache_key = (
            str(base_url or "").strip().rstrip("/").lower(),
            str(media_type or "").strip().lower(),
            str(request_type or "").strip().lower(),
            str(request_year or "").strip(),
            str(tmdb_id_input or "").strip(),
            tuple(int(s) for s in (requested_seasons or []) if int(s) > 0),
            str(resolution_preference or "").strip().lower(),
            str(dolby_preference or "").strip().lower(),
            str(storage_mode or "").strip().lower(),
            str(title_for_search or "").strip().lower(),
            str(title or "").strip().lower(),
            str(query or "").strip().lower(),
            bool(open_api_no_site_fallback),
            int(max_results or 5),
        )
        search_cache_entry = _self_service_open_api_search_cache_get(search_cache_key)
        if isinstance(search_cache_entry, dict):
            cached_resources = search_cache_entry.get("resources") if isinstance(search_cache_entry.get("resources"), list) else []
            collected_resources = []
            seen_resource_keys.clear()
            for item in cached_resources:
                _append_open_api_resource(item)
            tmdb_ids = [str(x) for x in (search_cache_entry.get("tmdb_ids") or []) if str(x).strip()]
            tmdb_call_count = int(search_cache_entry.get("tmdb_calls") or 0)
            keyword_slug_count = max(0, int(search_cache_entry.get("keyword_slug_count") or 0))
            if not bool(search_cache_entry.get("hit")) and not collected_resources:
                search_cache_miss_hit = True
                cached_diagnostics = search_cache_entry.get("diagnostics")
                if isinstance(cached_diagnostics, list):
                    open_api_no_resource_diagnostics = _dedupe_detail_lines(cached_diagnostics, max_items=4)
                if not open_api_no_resource_diagnostics:
                    open_api_no_resource_diagnostics = ["原因: 命中最近一次无资源缓存（最多 5 分钟），稍后会重新查询"]
            _append_self_service_log([
                f"[{ts}] [INFO] open_api search_cache_hit query={query} hit={bool(search_cache_entry.get('hit'))} resources={len(collected_resources)} tmdb_ids={len(tmdb_ids)}"
            ])
        else:
            if tmdb_id_input:
                tmdb_ids = [tmdb_id_input]
            else:
                tmdb_key = (payload.get("tmdb_api_key") or "").strip()
                tmdb_query_candidates = _build_tmdb_query_candidates(title_for_search, title, query, max_items=4)
                if tmdb_key and tmdb_query_candidates:
                    search_languages = ("zh-CN", "en-US")
                    if media_type:
                        seen_tmdb_ids = set()
                        for q in tmdb_query_candidates:
                            for lang in search_languages:
                                ids = _tmdb_search_ids(tmdb_key, q, request_year, media_type, language=lang)
                                for tid in ids:
                                    tid_text = str(tid)
                                    if tid_text in seen_tmdb_ids:
                                        continue
                                    seen_tmdb_ids.add(tid_text)
                                    tmdb_ids.append(tid_text)
                                if tmdb_ids:
                                    break
                            if tmdb_ids:
                                break
                    else:
                        seen_tv_ids = set()
                        seen_movie_ids = set()
                        for q in tmdb_query_candidates:
                            for lang in search_languages:
                                tv_ids = _tmdb_search_ids(tmdb_key, q, request_year, "tv", language=lang)
                                movie_ids = _tmdb_search_ids(tmdb_key, q, request_year, "movie", language=lang)
                                for tid in tv_ids:
                                    tid_text = str(tid)
                                    if tid_text in seen_tv_ids:
                                        continue
                                    seen_tv_ids.add(tid_text)
                                    tv_tmdb_ids.append(tid_text)
                                for tid in movie_ids:
                                    tid_text = str(tid)
                                    if tid_text in seen_movie_ids:
                                        continue
                                    seen_movie_ids.add(tid_text)
                                    movie_tmdb_ids.append(tid_text)
                            if tv_tmdb_ids or movie_tmdb_ids:
                                break
                        prefer_tv_first = bool(requested_seasons)
                        if prefer_tv_first:
                            tmdb_ids = tv_tmdb_ids + [x for x in movie_tmdb_ids if x not in tv_tmdb_ids]
                        else:
                            tmdb_ids = movie_tmdb_ids + [x for x in tv_tmdb_ids if x not in movie_tmdb_ids]
                        tmdb_ids = tmdb_ids[:20]

            tmdb_probe_limit = 1
            tv_tmdb_set = set(tv_tmdb_ids)
            movie_tmdb_set = set(movie_tmdb_ids)
            for tid in tmdb_ids[:tmdb_probe_limit]:
                if media_type:
                    mt_candidates = [media_type]
                elif tmdb_id_input:
                    mt_candidates = ["tv"] if requested_seasons else ["movie"]
                else:
                    mt_candidates = []
                    if tid in movie_tmdb_set:
                        mt_candidates.append("movie")
                    if tid in tv_tmdb_set:
                        mt_candidates.append("tv")
                    if not mt_candidates:
                        mt_candidates = ["tv"] if requested_seasons else ["movie"]
                    elif requested_seasons:
                        if "tv" in mt_candidates:
                            mt_candidates = ["tv"]
                        else:
                            mt_candidates = [mt_candidates[0]]
                    else:
                        mt_candidates = [mt_candidates[0]]
                for mt in mt_candidates:
                    tmdb_call_count += 1
                    try:
                        resp = _hdhive_open_api_resources(
                            base_url,
                            open_api_key,
                            mt,
                            tid,
                            local_rate_limit_per_minute=open_api_local_rate_limit,
                        )
                        resp = resp if isinstance(resp, dict) else {}
                        if not resp.get("success"):
                            resource_query_error_reasons.append(_describe_hdhive_open_api_failure(resp))
                            if not _open_api_resource_query_negative_cacheable(resp):
                                resource_query_transient_error_count += 1
                            continue
                        resource_query_success_count += 1
                        data = resp.get("data") if isinstance(resp, dict) else None
                        if isinstance(data, list) and data:
                            for item in data:
                                if isinstance(item, dict):
                                    _append_open_api_resource(item, _tmdb_id=tid, _media_type=mt, _source="tmdb")
                        elif isinstance(data, list):
                            resource_query_empty_success_count += 1
                    except Exception:
                        resource_query_error_reasons.append("原因: Open API 查询异常")
                        resource_query_transient_error_count += 1
                        continue
                if query_terms and collected_resources:
                    try:
                        current_best_score = max(_resource_query_match_score(item, query_terms) for item in collected_resources)
                    except Exception:
                        current_best_score = 0
                    min_candidates_for_break = max(3, min(max_results, 4))
                    if current_best_score >= 4 and len(collected_resources) >= min_candidates_for_break:
                        break
                    if current_best_score >= 3 and len(collected_resources) >= (min_candidates_for_break + 2):
                        break

            best_tmdb_score = 0
            if query_terms and collected_resources:
                best_tmdb_score = max(_resource_query_match_score(item, query_terms) for item in collected_resources)

            need_keyword_fallback = (not collected_resources) or best_tmdb_score < 3
            if need_keyword_fallback and open_api_no_site_fallback:
                _append_self_service_log([
                    f"[{ts}] [INFO] open_api skip_keyword_fallback query={query} no_site_fallback=on score={best_tmdb_score} resources={len(collected_resources)}"
                ])
            elif need_keyword_fallback:
                seen_keyword_slugs = set()
                for term in query_terms[:2]:
                    urls, _debug, _tmdb_urls, _tmdb_ids = _search_hdhive_resource_urls(
                        term,
                        max_results=keyword_search_limit,
                        cookie_header=hdhive_cookie,
                        base_url=base_url,
                        request_timeout=8,
                    )
                    for res_url in urls:
                        slug = _normalize_hdhive_test_slug(res_url)
                        if not slug or slug in seen_keyword_slugs:
                            continue
                        seen_keyword_slugs.add(slug)
                        keyword_slugs.append(slug)
                        if len(keyword_slugs) >= keyword_probe_limit:
                            break
                    if len(keyword_slugs) >= keyword_probe_limit:
                        break

            keyword_slug_count = len(keyword_slugs)

        if not collected_resources and not open_api_no_resource_diagnostics:
            diagnostics = []
            if search_cache_miss_hit:
                diagnostics.append("原因: 命中最近一次无资源缓存（最多 5 分钟），稍后会重新查询")
            if not tmdb_ids and not tmdb_id_input:
                diagnostics.append("原因: TMDB 未命中，无法确定影片 ID")
            diagnostics.extend(_dedupe_detail_lines(resource_query_error_reasons, max_items=3))
            if resource_query_success_count > 0 and resource_query_empty_success_count >= resource_query_success_count:
                diagnostics.append("原因: Open API 查询成功，但当前返回 0 条资源")
            if keyword_slug_count:
                diagnostics.append(f"补充: 关键词搜索找到 {keyword_slug_count} 个候选 slug，但未形成可用资源")
            open_api_no_resource_diagnostics = _dedupe_detail_lines(diagnostics, max_items=5)

        if query_terms and collected_resources:
            scored_items = []
            for idx, item in enumerate(collected_resources):
                score = _resource_query_match_score(item, query_terms)
                scored_items.append((score, idx, item))
            if any(score > 0 for score, _idx, _item in scored_items):
                scored_items.sort(key=lambda x: (-x[0], x[1]))
                collected_resources = [item for _score, _idx, item in scored_items]

        collect_cap = max(open_api_pick_limit * 2, 16)
        if storage_mode == "115":
            collect_cap = max(open_api_pick_limit * 2, 12)
        if len(collected_resources) > collect_cap:
            collected_resources = collected_resources[:collect_cap]
        if search_cache_entry is None:
            can_cache_search_result = True
            if not collected_resources and resource_query_transient_error_count > 0 and resource_query_success_count == 0:
                can_cache_search_result = False
            if can_cache_search_result:
                _self_service_open_api_search_cache_set(
                    search_cache_key,
                    hit=bool(collected_resources),
                    resources=collected_resources,
                    tmdb_ids=tmdb_ids,
                    tmdb_calls=tmdb_call_count,
                    keyword_slug_count=keyword_slug_count,
                    diagnostics=open_api_no_resource_diagnostics if not collected_resources else [],
                )
            else:
                _append_self_service_log([
                    f"[{ts}] [INFO] open_api skip_search_miss_cache query={query} transient_errors={resource_query_transient_error_count}"
                ])
        appended_pansou_count = _append_pansou_resources_to_collection()
        if appended_pansou_count:
            _append_self_service_log([
                f"[{ts}] [INFO] merged pansou candidates query={query} added={appended_pansou_count} total={len(collected_resources)}"
            ])
        _append_self_service_log([
            f"[{ts}] [INFO] open_api candidates query={query} keyword_slugs={keyword_slug_count} tmdb_ids={len(tmdb_ids)} tmdb_calls={tmdb_call_count} resources={len(collected_resources)}"
        ])

        if not collected_resources:
            _append_self_service_log([f"[{ts}] [WARN] open_api no resources query={query}"])
            if open_api_no_site_fallback:
                reason_text = "说明: Open API 未找到可用资源（已禁用站点回退）"
                if not tmdb_ids and not tmdb_id_input:
                    reason_text = "说明: 未命中 TMDB ID，未发起 Open API 资源检索（已禁用站点回退）"
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    reason_text,
                    *open_api_no_resource_diagnostics,
                    f"杜比: {dolby_label}" if dolby_preference != "any" else "",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ], max_lines=10)
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [INFO] open_api stop_without_site_fallback query={query}"])
                return
            fallback_payload = dict(payload)
            fallback_payload["use_open_api"] = False
            fallback_note = (request_note or "").strip()
            if fallback_note:
                fallback_note = f"{fallback_note}; open_api_fallback"
            else:
                fallback_note = "open_api_fallback"
            fallback_payload["note"] = fallback_note
            _append_self_service_log([f"[{ts}] [INFO] open_api fallback_to_site query={query}"])
            _run_self_service_request(fallback_payload)
            return

        if advanced_mode:
            interactive_resources, filtered_out, unknown_storage_count = _build_self_service_interactive_resources(
                collected_resources,
                base_url=base_url,
                open_api_key=open_api_key,
                requested_seasons=requested_seasons,
                resolution_preference=resolution_preference,
                dolby_preference=dolby_preference,
                storage_mode=storage_mode,
                open_api_local_rate_limit_per_minute=open_api_local_rate_limit,
            )
            if not interactive_resources:
                filter_reason = ""
                if filtered_out or unknown_storage_count:
                    filter_reason = "原因: 候选资源被网盘筛选过滤"
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    "模式: 高级交互",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    f"候选资源: {len(collected_resources)} 条" if collected_resources else "",
                    f"已过滤已知非目标网盘: {filtered_out} 条" if filtered_out else "",
                    f"待判定网盘已过滤: {unknown_storage_count} 条" if unknown_storage_count and storage_mode != "any" else "",
                    filter_reason,
                    "说明: 未找到可展示的候选资源",
                ], max_lines=10)
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] interactive mode no resources query={query}"])
                return

            manual_transfer_supported = bool(
                _get_115_cookie(payload)
                and _get_115_target_cid(payload)
                and Client115
                and storage_mode != "123"
            )
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                "模式: 高级交互",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"候选资源: {len(interactive_resources)} 条",
                f"已过滤已知非目标网盘: {filtered_out} 条" if filtered_out else "",
                f"待判定网盘已过滤: {unknown_storage_count} 条" if unknown_storage_count and storage_mode != "any" else "",
                "说明: 已跳过自动优先级筛选与自动转存，请手动选择资源",
                "说明: 当前仅支持手动转存到 115" if not manual_transfer_supported else "",
            ], max_lines=10, max_line_len=220)
            detail = _inject_requester_detail(detail)
            extras = {
                "advanced_mode": True,
                "resources": interactive_resources,
                "interactive_meta": {
                    "title": title,
                    "query": query,
                    "storage_mode": storage_mode,
                    "storage_label": storage_label,
                    "request_type": request_type,
                    "request_year": request_year,
                    "season_label": season_label,
                    "resolution_label": resolution_label,
                    "dolby_label": dolby_label,
                    "manual_transfer_supported": manual_transfer_supported,
                    "requester_label": requester_label,
                },
            }
            _set_self_service_result(
                request_id,
                "interactive",
                f"已找到 {len(interactive_resources)} 条候选资源，请手动选择转存。",
                detail,
                extras=extras,
            )
            ready_detail = _build_self_service_detail([
                f"Emby用户: {requester_label}" if requester_label else "",
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                f"候选资源: {len(interactive_resources)} 条",
                "说明: 请到页面手动选择转存",
            ])
            _self_service_notify_interactive_ready(target_ids, ready_detail)
            _append_self_service_log([f"[{ts}] [INFO] interactive mode ready query={query} resources={len(interactive_resources)}"])
            return

        if requested_seasons:
            season_matched = []
            season_unknown = []
            for item in collected_resources:
                season_res = _resource_match_seasons(item, requested_seasons)
                if season_res is True:
                    season_matched.append(item)
                elif season_res is None:
                    season_unknown.append(item)
            if season_matched:
                collected_resources = season_matched
            elif season_strict:
                if season_unknown:
                    collected_resources = season_unknown
                    _append_self_service_log([
                        f"[{ts}] [WARN] open_api strict season fallback_to_unknown query={query} season={season_label or ''} candidates={len(season_unknown)}"
                    ])
                else:
                    reason, hint = _build_season_miss_reason(requested_seasons, collected_resources)
                    detail = _build_self_service_detail([
                        f"片名: {title}" if title else "",
                        f"网盘: {storage_label}" if storage_label != "不限" else "",
                        reason,
                        hint,
                        f"分辨率: {resolution_label}" if resolution_preference else "",
                    ])
                    _record_result(False, detail=detail, resolved=False)
                    _append_self_service_log([f"[{ts}] [WARN] open_api no season match query={query} season={season_label or ''}"])
                    return
        if resolution_preference:
            res_matched = [item for item in collected_resources if _resource_match_resolution(item, resolution_preference)]
            if res_matched:
                collected_resources = res_matched
        if storage_mode != "any" and collected_resources:
            storage_prefiltered = []
            storage_filtered_out = 0
            for item in collected_resources:
                guess = _resource_guess_storage_mode(item)
                if guess and not _storage_guess_matches_mode(guess, storage_mode):
                    storage_filtered_out += 1
                    continue
                storage_prefiltered.append(item)
            if storage_prefiltered:
                collected_resources = storage_prefiltered
            if storage_filtered_out:
                _append_self_service_log([
                    f"[{ts}] [INFO] open_api prefilter storage query={query} filtered={storage_filtered_out} remain={len(collected_resources)}"
                ])

        candidate_pool = []
        resources_sorted = _sort_hdhive_resources(collected_resources, resolution_preference=resolution_preference)
        already_owned_count = 0
        affordable_count = 0
        over_threshold_count = 0
        unknown_points_count = 0
        for item in resources_sorted:
            guess = _resource_guess_storage_mode(item)
            if guess and not _storage_guess_matches_mode(guess, storage_mode):
                continue
            if item.get("is_unlocked") or item.get("already_owned"):
                already_owned_count += 1
                candidate_pool.append(item)
        for item in resources_sorted:
            if item in candidate_pool:
                continue
            guess = _resource_guess_storage_mode(item)
            if guess and not _storage_guess_matches_mode(guess, storage_mode):
                continue
            points = _resource_unlock_points(item)
            if points is None:
                unknown_points_count += 1
                continue
            if points <= unlock_threshold:
                affordable_count += 1
                candidate_pool.append(item)
            else:
                over_threshold_count += 1

        filtered_out_by_dolby = False
        if dolby_preference != "any" and candidate_pool:
            tagged = [(item, _resource_is_dolby(item)) for item in candidate_pool]
            if dolby_preference == "exclude":
                before_count = len(candidate_pool)
                candidate_pool = [item for item, is_dolby in tagged if not is_dolby]
                filtered_out_by_dolby = before_count > 0 and not candidate_pool
            else:
                dolby_items = [item for item, is_dolby in tagged if is_dolby]
                non_dolby_items = [item for item, is_dolby in tagged if not is_dolby]
                candidate_pool = dolby_items + non_dolby_items

        if not candidate_pool:
            if collected_resources and _try_interactive_fallback("open_api_candidates_not_auto_usable"):
                return
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                "说明: 杜比资源已排除" if filtered_out_by_dolby else "说明: 无可用/可解锁资源",
                f"候选资源: {len(resources_sorted)} 条",
                f"已拥有: {already_owned_count} 条" if already_owned_count else "",
                f"可解锁(<=阈值{unlock_threshold}): {affordable_count} 条" if affordable_count else "",
                f"超过积分阈值: {over_threshold_count} 条" if over_threshold_count else "",
                f"积分未知: {unknown_points_count} 条" if unknown_points_count else "",
                f"杜比: {dolby_label}" if dolby_preference != "any" else "",
                f"分辨率: {resolution_label}" if resolution_preference else "",
            ], max_lines=12)
            _record_result(False, detail=detail, resolved=False)
            _append_self_service_log([f"[{ts}] [WARN] open_api no affordable resources query={query}"])
            return

        picked = None
        picked_slug = ""
        picked_resp = None
        picked_full_url = ""
        picked_fallback_note = ""
        filtered_count = 0
        fallback_non115 = None
        unlock_failure_reasons = []
        for item in candidate_pool[:open_api_pick_limit]:
            slug = item.get("slug") or ""
            unlock_resp = None
            data = item if isinstance(item, dict) else {}
            full_url = _build_hdhive_full_url(data) if isinstance(data, dict) else ""
            if not slug and not full_url:
                continue
            already_owned = bool(item.get("already_owned") or item.get("is_unlocked"))
            if not full_url:
                used_cookie_fallback = False
                unlock_resp = _hdhive_open_api_unlock(
                    base_url,
                    open_api_key,
                    slug,
                    local_rate_limit_per_minute=open_api_local_rate_limit,
                )
                if not unlock_resp.get("success"):
                    open_api_reason = _describe_hdhive_open_api_failure(unlock_resp)
                    if _hdhive_open_api_failure_is_transient(unlock_resp):
                        fallback_data, fallback_url, fallback_note = _try_cookie_unlock_fallback_for_slug(
                            slug,
                            reason=open_api_reason,
                            resource_item=item,
                        )
                        if fallback_url:
                            data = fallback_data or {}
                            full_url = fallback_url
                            picked_fallback_note = fallback_note
                            used_cookie_fallback = True
                            _append_self_service_log([f"[{ts}] [INFO] open_api search cookie_fallback success slug={slug}"])
                        else:
                            unlock_failure_reasons.extend([open_api_reason, fallback_note])
                            _append_self_service_log([f"[{ts}] [WARN] open_api search cookie_fallback failed slug={slug} note={fallback_note[:120]}"])
                            continue
                    else:
                        unlock_failure_reasons.append(open_api_reason)
                        continue
                if not used_cookie_fallback:
                    data = unlock_resp.get("data") if isinstance(unlock_resp, dict) else {}
                    full_url = _build_hdhive_full_url(data) if isinstance(data, dict) else ""
            if full_url and not _match_storage_mode(full_url, storage_mode):
                filtered_count += 1
                continue
            if storage_mode == "any" and full_url and not _is_115_url(full_url):
                if fallback_non115 is None:
                    fallback_non115 = (data, slug, unlock_resp, full_url)
                continue
            picked = data
            picked_slug = slug
            picked_resp = unlock_resp
            picked_full_url = full_url
            break

        if not picked and fallback_non115:
            picked, picked_slug, picked_resp, picked_full_url = fallback_non115
            picked_fallback_note = ""

        if not picked:
            if candidate_pool and _try_interactive_fallback("open_api_no_usable_resource"):
                return
            detail = _build_self_service_detail([
                f"片名: {title}" if title else "",
                f"网盘: {storage_label}" if storage_label != "不限" else "",
                "说明: 未找到可用资源或被过滤",
                f"候选资源: {len(candidate_pool)} 条",
                f"非目标网盘过滤: {filtered_count} 条" if filtered_count else "",
                *_dedupe_detail_lines(unlock_failure_reasons, max_items=3),
                f"分辨率: {resolution_label}" if resolution_preference else "",
            ], max_lines=10)
            _record_result(False, detail=detail, resolved=False)
            _append_self_service_log([f"[{ts}] [WARN] open_api no usable resources query={query} filtered={filtered_count}"])
            return

        if picked_slug and picked_full_url:
            _remember_hdhive_cached_unlocked_url(
                picked_slug,
                picked_full_url,
                requested_seasons=requested_seasons or _extract_season_candidates(_resource_title(picked)),
                title=_resource_title(picked),
                episode_hint_text=" ".join(part for part in (_resource_title(picked), title, query, season_label) if part),
            )
        transfer_ok, transfer_note = _try_115_share_transfer(picked_full_url, payload)
        picked_source_label = "PanSou 搜索" if isinstance(picked, dict) and str(picked.get("provider") or "").lower() == "pansou" else "Open API 搜索"
        detail = _build_self_service_detail([
            f"片名: {title}" if title else "",
            f"网盘: {storage_label}" if storage_label != "不限" else "",
            f"来源: {picked_source_label}",
            f"兜底: {picked_fallback_note}" if picked_fallback_note else "",
            f"资源: {_format_resource_line(picked)}" if picked else "",
            f"链接: {picked_full_url}" if picked_full_url else "",
            f"入库: {transfer_note}" if transfer_note else "",
            f"杜比: {dolby_label}" if dolby_preference != "any" else "",
            f"分辨率: {resolution_label}" if resolution_preference else "",
        ])
        _record_result(transfer_ok, detail=detail, resolved=bool(picked_full_url))
        _append_self_service_log([f"[{ts}] [INFO] open_api success slug={picked_slug} transfer={transfer_ok} note={transfer_note}"])
        return

    candidates = []
    debug_lines = []
    used_query = query
    tmdb_urls = []
    tmdb_ids = []
    dolby_filtered_empty = False

    if direct_url:
        normalized = direct_url
        if not normalized.startswith("http"):
            normalized = f"{base_url.rstrip('/')}/resource/115/{normalized.strip('/')}"
        if dolby_preference == "exclude":
            is_dolby = _hdhive_url_is_dolby(normalized, base_url, hdhive_cookie, cache=dolby_url_cache)
            if is_dolby is True:
                detail = _build_self_service_detail([
                    f"片名: {title}" if title else "",
                    f"网盘: {storage_label}" if storage_label != "不限" else "",
                    "说明: 杜比资源已排除",
                    f"杜比: {dolby_label}",
                    f"分辨率: {resolution_label}" if resolution_preference else "",
                ])
                _record_result(False, detail=detail, resolved=False)
                _append_self_service_log([f"[{ts}] [WARN] direct url excluded dolby"])
                return
        candidates = [normalized]
        used_query = query or title or direct_url
    else:
        query_candidates = []
        if query:
            query_candidates.append(query)
        if title:
            combos = []
            if request_year:
                combos.append(f"{title} {request_year}")
            if request_type:
                combos.append(f"{title} {request_type}")
            combos.append(title)
            if requested_seasons and title_for_search and title_for_search != title:
                combos.insert(0, title_for_search)
                for season in reversed(requested_seasons[:5]):
                    combos.insert(0, f"{title_for_search} S{season:02d}")
                    combos.insert(0, f"{title_for_search} 第{season}季")
            for item in combos:
                if item and item not in query_candidates:
                    query_candidates.append(item)

        for q in query_candidates:
            candidates, debug_info, found_tmdb_urls, found_tmdb_ids = _search_hdhive_resource_urls(
                q,
                max_results=search_fetch_limit,
                cookie_header=hdhive_cookie,
                base_url=base_url,
            )
            for item in (found_tmdb_urls or []):
                if item not in tmdb_urls:
                    tmdb_urls.append(item)
            for item in (found_tmdb_ids or []):
                if item not in tmdb_ids:
                    tmdb_ids.append(item)
            if debug_info:
                debug_lines.extend(debug_info[:8])
            if candidates:
                used_query = q
                break

        # TMDB fallback
        if not candidates:
            tmdb_key = ""
            try:
                tmdb_key = (payload.get("tmdb_api_key") or "").strip()
            except Exception:
                tmdb_key = ""
            tmdb_ids = []
            if tmdb_key and title_for_search:
                if request_type == "电影":
                    tmdb_ids = _tmdb_search_ids(tmdb_key, title_for_search, request_year, "movie")
                elif request_type == "电视剧":
                    tmdb_ids = _tmdb_search_ids(tmdb_key, title_for_search, request_year, "tv")
                else:
                    tv_ids = _tmdb_search_ids(tmdb_key, title_for_search, request_year, "tv")
                    movie_ids = _tmdb_search_ids(tmdb_key, title_for_search, request_year, "movie")
                    tmdb_ids = _merge_tmdb_ids(tv_ids, movie_ids, limit=40)
            if tmdb_ids:
                headers = {
                    "User-Agent": "Mozilla/5.0",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Referer": f"{base_url}/",
                }
                if hdhive_cookie:
                    headers["Cookie"] = hdhive_cookie
                tmdb_probe_limit = 5 if request_type in ("电影", "movie", "电视剧", "tv") else 12
                for tid in tmdb_ids[:tmdb_probe_limit]:
                    for prefix in ("movie", "tv"):
                        tmdb_url = f"{base_url}/tmdb/{prefix}/{tid}?_rsc={int(time.time() * 1000)}"
                        _fetch_hdhive_urls_from_url(tmdb_url, headers, base_url, candidates, search_fetch_limit, debug_lines)
                        if candidates:
                            used_query = f"tmdb:{prefix}:{tid}"
                            break
                    if candidates:
                        break
        if candidates:
            original_count = len(candidates)
            candidates = _apply_dolby_preference_to_urls(candidates)
            if dolby_preference == "exclude" and original_count > 0 and not candidates:
                dolby_filtered_empty = True
        if candidates:
            candidates = _prioritize_hdhive_candidates(
                candidates,
                base_url=base_url,
                open_api_key=open_api_key,
                cookie=hdhive_cookie,
                season=requested_seasons,
                season_strict=season_strict,
                resolution_preference=resolution_preference,
                max_items=max_results,
            )
    if not candidates:
        if pansou_resources and _handle_direct_resources(pansou_resources, "PanSou 搜索", "pansou"):
            return
        if season_strict and requested_seasons:
            reason, hint = _build_season_miss_reason(requested_seasons)
            if hint:
                reason = f"{reason}，{hint}"
        else:
            reason = "说明: 杜比资源已排除" if dolby_filtered_empty else "说明: 未找到可用资源"
        detail = _build_self_service_detail([
            f"片名: {title}" if title else "",
            f"网盘: {storage_label}" if storage_label != "不限" else "",
            reason,
            f"杜比: {dolby_label}" if dolby_preference != "any" else "",
            f"分辨率: {resolution_label}" if resolution_preference else "",
        ])
        _record_result(False, detail=detail, resolved=False)
        log_line = f"[{ts}] [WARN] no results for query={query}"
        if debug_lines:
            _append_self_service_log([log_line] + [f"[{ts}] [DEBUG] {line}" for line in debug_lines])
        else:
            _append_self_service_log([log_line])
        return

    primary = candidates[0]
    real_url = None
    note = ""
    candidate_notes = []
    fallback_non115 = None
    try:
        import telegram_monitor as tg_monitor
        tg_monitor.current_config = tg_monitor.load_config()
        for idx, cand in enumerate(candidates[:max_results], start=1):
            resolved_url, resolved_note = tg_monitor._resolve_hdhive_115_url_with_note_sync(cand)
            if resolved_url and not _match_storage_mode(resolved_url, storage_mode):
                resolved_url = None
                if storage_mode != "any":
                    resolved_note = f"非 {storage_label} 网盘已过滤"
            if resolved_url and storage_mode == "any" and not _is_115_url(resolved_url):
                if fallback_non115 is None:
                    fallback_non115 = (cand, resolved_url, resolved_note or "仅解析到非115网盘")
                candidate_notes.append((cand, (resolved_note or "非115网盘，继续查找115候选")))
                continue
            candidate_notes.append((cand, resolved_note))
            if resolved_url:
                primary = cand
                real_url = resolved_url
                note = resolved_note
                break

        if not real_url and (tmdb_urls or tmdb_ids):
            extra_candidates = []
            headers = {
                "User-Agent": "Mozilla/5.0",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Referer": f"{base_url}/",
            }
            if hdhive_cookie:
                headers["Cookie"] = hdhive_cookie
            for tmdb_url in tmdb_urls[:10]:
                _fetch_hdhive_urls_from_url(tmdb_url, headers, base_url, extra_candidates, search_fetch_limit, debug_lines)
            for key in tmdb_ids[:10]:
                try:
                    mt, tid = key.split(":", 1)
                except Exception:
                    continue
                tmdb_url = f"{base_url}/tmdb/{mt}/{tid}?_rsc={int(time.time() * 1000)}"
                _fetch_hdhive_urls_from_url(tmdb_url, headers, base_url, extra_candidates, search_fetch_limit, debug_lines)
            if extra_candidates:
                extra_candidates = _apply_dolby_preference_to_urls(extra_candidates)
            tried = {url for url, _ in candidate_notes}
            for cand in extra_candidates:
                if cand in tried:
                    continue
                resolved_url, resolved_note = tg_monitor._resolve_hdhive_115_url_with_note_sync(cand)
                if resolved_url and not _match_storage_mode(resolved_url, storage_mode):
                    resolved_url = None
                    if storage_mode != "any":
                        resolved_note = f"非 {storage_label} 网盘已过滤"
                if resolved_url and storage_mode == "any" and not _is_115_url(resolved_url):
                    if fallback_non115 is None:
                        fallback_non115 = (cand, resolved_url, resolved_note or "仅解析到非115网盘")
                    candidate_notes.append((cand, (resolved_note or "非115网盘，继续查找115候选")))
                    continue
                candidate_notes.append((cand, resolved_note))
                if resolved_url:
                    primary = cand
                    real_url = resolved_url
                    note = resolved_note
                    break
        if not real_url and fallback_non115:
            primary, real_url, note = fallback_non115
    except Exception as e:
        real_url = None
        note = f"解析异常: {e}"
        candidate_notes.append((primary, note))

    if real_url:
        transfer_ok, transfer_note = _try_115_share_transfer(real_url, payload)
    else:
        transfer_ok, transfer_note = False, "no_real_url"

    detail = _build_self_service_detail([
        f"片名: {title}" if title else "",
        f"网盘: {storage_label}" if storage_label != "不限" else "",
        f"链接: {real_url}" if real_url else "",
        f"说明: {note}" if note else "",
        f"入库: {transfer_note}" if transfer_note else "",
        f"杜比: {dolby_label}" if dolby_preference != "any" else "",
        f"分辨率: {resolution_label}" if resolution_preference else "",
    ])
    _record_result(transfer_ok, detail=detail, resolved=bool(real_url))

    _append_self_service_log([
        f"[{ts}] [INFO] done query={used_query} primary={primary} ok={bool(real_url)} transfer={transfer_ok} note={transfer_note}"
    ])


def _resolve_log_view_config(cfg: dict):
    interval = cfg.get("log_refresh_interval_seconds", LOG_REFRESH_INTERVAL_DEFAULT)
    try:
        interval = int(interval or LOG_REFRESH_INTERVAL_DEFAULT)
    except Exception:
        interval = LOG_REFRESH_INTERVAL_DEFAULT
    interval = max(2, min(interval, 60))

    auto_refresh = bool(cfg.get("log_auto_refresh_enabled", False))

    max_lines = cfg.get("log_tail_lines", LOG_TAIL_LINES)
    try:
        max_lines = int(max_lines or LOG_TAIL_LINES)
    except Exception:
        max_lines = LOG_TAIL_LINES
    max_lines = max(50, min(max_lines, 2000))

    max_bytes = cfg.get("log_tail_max_bytes", LOG_TAIL_MAX_BYTES)
    try:
        max_bytes = int(max_bytes or LOG_TAIL_MAX_BYTES)
    except Exception:
        max_bytes = LOG_TAIL_MAX_BYTES
    max_bytes = max(256 * 1024, min(max_bytes, 10 * 1024 * 1024))

    return interval, auto_refresh, max_lines, max_bytes


def _normalize_emby_gap_fill_config(raw_cfg: Optional[dict]) -> dict:
    cfg = _default_emby_gap_fill_config()
    if isinstance(raw_cfg, dict):
        cfg.update(raw_cfg)

    cfg["enabled"] = bool(cfg.get("enabled", False))
    provider = str(cfg.get("resource_provider") or "self_service").strip().lower()
    provider_aliases = {
        "inherit": "self_service",
        "default": "self_service",
        "follow": "self_service",
        "self": "self_service",
        "self_service": "self_service",
        "自助": "self_service",
        "跟随自助": "self_service",
        "hdhive": "hdhive",
        "hive": "hdhive",
        "影巢": "hdhive",
        "pansou": "pansou",
        "pan_sou": "pansou",
        "盘搜": "pansou",
        "all": "all",
        "both": "all",
        "全部": "all",
    }
    cfg["resource_provider"] = provider_aliases.get(provider, "self_service")
    cfg["base_url"] = str(cfg.get("base_url") or "").strip().rstrip("/")
    cfg["api_key"] = str(cfg.get("api_key") or "").strip()
    cfg["user_id"] = str(cfg.get("user_id") or "").strip()
    cfg["library_ids"] = str(cfg.get("library_ids") or "").strip()
    cfg["auto_sync_cron_expr"] = _normalize_cron_expr(str(cfg.get("auto_sync_cron_expr") or ""))
    cfg["notify_user_ids"] = str(cfg.get("notify_user_ids") or "").strip()
    cfg["ignore_list"] = str(cfg.get("ignore_list") or "").strip()
    cfg["delete_access_token"] = str(cfg.get("delete_access_token") or "").strip()
    cfg["delete_user_id"] = str(cfg.get("delete_user_id") or "").strip()
    cfg["delete_user_name"] = str(cfg.get("delete_user_name") or "").strip()
    cfg["duplicate_source_rules"] = _normalize_emby_duplicate_source_rules(
        cfg.get("duplicate_source_rules"),
        use_defaults=not (isinstance(raw_cfg, dict) and "duplicate_source_rules" in raw_cfg),
    )

    only_aired_raw = cfg.get("only_aired", True)
    if isinstance(only_aired_raw, str):
        cfg["only_aired"] = only_aired_raw.strip().lower() in ("1", "true", "yes", "on")
    else:
        cfg["only_aired"] = bool(only_aired_raw)

    tmdb_validate_raw = cfg.get("tmdb_validate", True)
    if isinstance(tmdb_validate_raw, str):
        cfg["tmdb_validate"] = tmdb_validate_raw.strip().lower() in ("1", "true", "yes", "on")
    else:
        cfg["tmdb_validate"] = bool(tmdb_validate_raw)

    strict_missing_raw = cfg.get("strict_missing_markers_only", False)
    if isinstance(strict_missing_raw, str):
        cfg["strict_missing_markers_only"] = strict_missing_raw.strip().lower() in ("1", "true", "yes", "on")
    else:
        cfg["strict_missing_markers_only"] = bool(strict_missing_raw)

    max_series_raw = cfg.get("max_series", 0)
    if isinstance(max_series_raw, str):
        max_series_raw = max_series_raw.strip()
    try:
        cfg["max_series"] = int(max_series_raw) if str(max_series_raw or "").strip() else 0
    except Exception:
        cfg["max_series"] = 0
    cfg["max_series"] = max(0, cfg["max_series"])

    try:
        cfg["max_missing_requests"] = int(cfg.get("max_missing_requests", 3) or 3)
    except Exception:
        cfg["max_missing_requests"] = 3
    cfg["max_missing_requests"] = max(1, min(cfg["max_missing_requests"], 20))

    cooldown_raw = cfg.get("request_cooldown_hours", 24)
    if isinstance(cooldown_raw, str):
        cooldown_raw = cooldown_raw.strip()
    if cooldown_raw in (None, ""):
        cfg["request_cooldown_hours"] = 24
    else:
        try:
            cfg["request_cooldown_hours"] = int(cooldown_raw)
        except Exception:
            cfg["request_cooldown_hours"] = 24
    cfg["request_cooldown_hours"] = max(0, min(cfg["request_cooldown_hours"], 24 * 30))

    workers_raw = cfg.get("series_workers", 6)
    if isinstance(workers_raw, str):
        workers_raw = workers_raw.strip()
    if workers_raw in (None, ""):
        cfg["series_workers"] = 6
    else:
        try:
            cfg["series_workers"] = int(workers_raw)
        except Exception:
            cfg["series_workers"] = 6
    cfg["series_workers"] = max(1, min(cfg["series_workers"], 12))

    try:
        cfg["auto_sync_interval_minutes"] = int(cfg.get("auto_sync_interval_minutes", 360) or 360)
    except Exception:
        cfg["auto_sync_interval_minutes"] = 360
    cfg["auto_sync_interval_minutes"] = max(1, min(cfg["auto_sync_interval_minutes"], 24 * 60))

    def _parse_scan_limit(key: str, default: int, max_value: int) -> int:
        raw = cfg.get(key, default)
        if isinstance(raw, str):
            raw = raw.strip()
        if raw in (None, ""):
            return default
        try:
            value = int(raw)
        except Exception:
            return default
        if value <= 0:
            return 0
        return max(1, min(value, max_value))

    cfg["duplicate_scan_max_items"] = _parse_scan_limit("duplicate_scan_max_items", 0, 300000)
    cfg["duplicate_scan_max_scan_seconds"] = _parse_scan_limit("duplicate_scan_max_scan_seconds", 0, 3600)
    cfg["duplicate_scan_max_enrich_items"] = _parse_scan_limit("duplicate_scan_max_enrich_items", 0, 300000)
    cfg["duplicate_scan_enrich_timeout_seconds"] = _parse_scan_limit("duplicate_scan_enrich_timeout_seconds", 0, 3600)
    return cfg


def _normalize_emby_duplicate_source_rules(raw, *, use_defaults: bool = True) -> list:
    default_rules = [
        {"label": "115", "path": "/CloudNAS/115open/"},
        {"label": "123", "path": "/CloudNAS/123云盘/"},
        {"label": "光鸭", "path": "/CloudNAS/guangya/"},
    ]
    if raw is None:
        candidates = default_rules if use_defaults else []
    elif isinstance(raw, str):
        candidates = []
        for line in raw.splitlines():
            text = str(line or "").strip()
            if not text:
                continue
            if "=" in text:
                label, path = text.split("=", 1)
            elif "|" in text:
                label, path = text.split("|", 1)
            else:
                label, path = text.rstrip("/").rsplit("/", 1) if "/" in text.rstrip("/") else (text, text)
            candidates.append({"label": label, "path": path})
    elif isinstance(raw, (list, tuple)):
        candidates = list(raw)
    else:
        candidates = []

    rules = []
    seen = set()
    for idx, item in enumerate(candidates):
        if isinstance(item, dict):
            label = str(item.get("label") or "").strip()
            path = str(item.get("path") or "").strip()
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            label = str(item[0] or "").strip()
            path = str(item[1] or "").strip()
        else:
            continue
        if not path:
            continue
        normalized_path = path.replace("\\", "/")
        if not normalized_path.endswith("/"):
            normalized_path += "/"
        key = normalized_path.lower()
        if key in seen:
            continue
        seen.add(key)
        rules.append({
            "label": label or f"来源 {idx + 1}",
            "path": normalized_path,
        })
    return rules


def _emby_duplicate_source_rules_text(rules) -> str:
    normalized = _normalize_emby_duplicate_source_rules(rules, use_defaults=False)
    return "\n".join(f"{rule['label']}={rule['path']}" for rule in normalized)


def _parse_emby_library_ids(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = [str(v or "") for v in raw]
    else:
        items = re.split(r"[\n,;]+", str(raw))
    result = []
    seen = set()
    for item in items:
        token = str(item or "").strip()
        if not token or token in seen:
            continue
        seen.add(token)
        result.append(token)
    return result


def _parse_emby_gap_ignore_list(raw) -> dict:
    tokens = re.split(r"[\n,;]+", str(raw or ""))
    ignore_series_ids = set()
    ignore_series_titles = set()
    ignore_season_by_id = set()
    ignore_season_by_title = set()

    def _add_series_entry(entry: str) -> None:
        token = str(entry or "").strip()
        if not token:
            return
        ignore_series_ids.add(token.lower())
        norm_title = _normalize_title_for_match(token)
        if norm_title:
            ignore_series_titles.add(norm_title)

    def _add_season_entry(entry: str, seasons: list) -> None:
        token = str(entry or "").strip()
        if not token or not seasons:
            return
        sid_token = token.lower()
        norm_title = _normalize_title_for_match(token)
        for season in seasons:
            season_num = _coerce_season_int(season)
            if not season_num:
                continue
            season_label = f"S{season_num:02d}"
            ignore_season_by_id.add(f"{sid_token}:{season_label}")
            if norm_title:
                ignore_season_by_title.add(f"{norm_title}:{season_label}")

    for raw_token in tokens:
        token = str(raw_token or "").strip()
        if not token:
            continue

        token_base = token
        token_seasons = []

        for sep in (":", "：", "#", "|"):
            if sep not in token:
                continue
            left, right = token.split(sep, 1)
            parsed = _parse_season_input(right)
            if parsed:
                token_base = left.strip()
                token_seasons = parsed
                break

        if not token_seasons:
            match = re.match(
                r"^(.*?)\s+(S(?:eason)?\s*0*\d{1,2}|\d{1,2}|第\s*[一二三四五六七八九十百零两0-9]{1,3}\s*季)$",
                token,
                re.IGNORECASE,
            )
            if match:
                parsed = _parse_season_input(match.group(2))
                if parsed:
                    token_base = str(match.group(1) or "").strip()
                    token_seasons = parsed

        if token_seasons:
            _add_season_entry(token_base, token_seasons)
        else:
            _add_series_entry(token)

    return {
        "series_ids": ignore_series_ids,
        "series_titles": ignore_series_titles,
        "season_by_id": ignore_season_by_id,
        "season_by_title": ignore_season_by_title,
    }


def _emby_gap_ignore_match(ignore_rules: dict, series_id: str, title: str, season: int) -> bool:
    rules = ignore_rules if isinstance(ignore_rules, dict) else {}
    sid_token = str(series_id or "").strip().lower()
    title_token = _normalize_title_for_match(str(title or ""))
    season_num = _coerce_season_int(season) or 0
    season_label = f"S{season_num:02d}" if season_num > 0 else ""

    series_ids = rules.get("series_ids") if isinstance(rules.get("series_ids"), set) else set()
    series_titles = rules.get("series_titles") if isinstance(rules.get("series_titles"), set) else set()
    season_by_id = rules.get("season_by_id") if isinstance(rules.get("season_by_id"), set) else set()
    season_by_title = rules.get("season_by_title") if isinstance(rules.get("season_by_title"), set) else set()

    if sid_token and sid_token in series_ids:
        return True
    if title_token and title_token in series_titles:
        return True
    if season_label:
        if sid_token and f"{sid_token}:{season_label}" in season_by_id:
            return True
        if title_token and f"{title_token}:{season_label}" in season_by_title:
            return True
    return False


def _append_emby_gap_fill_log(lines) -> None:
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(EMBY_GAP_FILL_LOG_FILE, 'a', encoding='utf-8') as f:
            for line in (lines or []):
                f.write(str(line).rstrip('\n') + '\n')
    except Exception:
        pass


def _cleanup_emby_gap_fill_state(data: dict) -> dict:
    cleaned = dict(data or {}) if isinstance(data, dict) else {}
    requested = cleaned.get("requested")
    normalized_requested = {}
    if isinstance(requested, dict):
        for key, raw_ts in requested.items():
            token = str(key or "").strip()
            if not token:
                continue
            try:
                ts = float(raw_ts)
            except Exception:
                continue
            if ts <= 0:
                continue
            normalized_requested[token] = ts
    if len(normalized_requested) > 4000:
        trimmed = sorted(normalized_requested.items(), key=lambda item: item[1], reverse=True)[:4000]
        normalized_requested = dict(trimmed)
    cleaned["requested"] = normalized_requested
    if not isinstance(cleaned.get("last_run"), dict):
        cleaned["last_run"] = {}
    return cleaned


def _load_emby_gap_fill_state_data() -> dict:
    if not os.path.exists(EMBY_GAP_FILL_STATE_FILE):
        return {"requested": {}, "last_run": {}}
    try:
        with open(EMBY_GAP_FILL_STATE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {"requested": {}, "last_run": {}}
    return _cleanup_emby_gap_fill_state(data)


def _save_emby_gap_fill_state_data(data: dict) -> None:
    normalized = _cleanup_emby_gap_fill_state(data)
    with _EMBY_GAP_FILL_STATE_LOCK:
        try:
            _atomic_write_json(EMBY_GAP_FILL_STATE_FILE, normalized, indent=2)
        except Exception:
            pass


def _parse_emby_datetime(raw) -> Optional[datetime.datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.datetime.fromisoformat(text)
    except Exception:
        for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d"):
            try:
                parsed = datetime.datetime.strptime(str(raw), fmt)
                break
            except Exception:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone(datetime.timezone.utc)


def _extract_emby_missing_seasons(items: list, *, only_aired: bool = True) -> dict:
    season_counts = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    explicit_missing_detected = False
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        is_missing = item.get("IsMissing")
        location_type = str(item.get("LocationType") or "").strip().lower()
        # Some Emby/Jellyfin deployments may ignore IsMissing=true filter and return all episodes.
        # Only treat entries with explicit missing markers as real gaps.
        has_missing_marker = (is_missing is True) or (location_type in ("virtual", "missing"))
        if not has_missing_marker:
            continue
        explicit_missing_detected = True

        if only_aired:
            premiere = _parse_emby_datetime(item.get("PremiereDate"))
            # Unknown dates cannot prove the placeholder has aired.
            if not premiere or premiere > now_utc:
                continue

        season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        if not season:
            continue
        season_counts[season] = int(season_counts.get(season, 0) or 0) + 1
    if not explicit_missing_detected:
        return {}
    return dict(sorted(season_counts.items(), key=lambda kv: kv[0]))


def _extract_emby_missing_seasons_by_index_gap(items: list, *, only_aired: bool = True) -> dict:
    """
    Fallback for deployments where IsMissing filter/marker is unavailable.
    Infer missing episodes by checking gaps in episode numbers per season.
    """
    seasons = {}
    future_by_season = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        if not season:
            continue
        episode = _coerce_episode_int(item.get("IndexNumber"))
        if not episode:
            episode = _extract_episode_index_from_name(str(item.get("Name") or ""))
        if not episode:
            continue
        premiere = _parse_emby_datetime(item.get("PremiereDate"))
        is_future = bool(premiere and premiere > now_utc)
        if only_aired and is_future:
            future_by_season.setdefault(season, set()).add(episode)
            continue
        seasons.setdefault(season, set()).add(episode)

    season_counts = {}
    seen_seasons = sorted(seasons.keys())
    for season, episode_nums in seasons.items():
        if not episode_nums:
            continue
        start = min(episode_nums)
        end = max(episode_nums)
        missing = []
        if start > 1 and start <= 20:
            # Detect leading gaps like "missing E01" when first available episode starts at E02+.
            # Skip very large starts to avoid false positives when Emby uses absolute numbering.
            missing.extend(range(1, start))
        if end > start:
            missing.extend(sorted(set(range(start, end + 1)) - set(episode_nums)))
        if only_aired and missing:
            known_future = future_by_season.get(season) or set()
            if known_future:
                # If Emby has out-of-order premiere dates (e.g. E39/E40 aired while
                # E36-E38 are marked future), avoid treating known-future episodes
                # as current gaps.
                missing = [ep for ep in missing if ep not in known_future]
        if missing:
            season_counts[season] = len(missing)
    if seen_seasons:
        max_seen_season = max(seen_seasons)
        # Infer fully missing seasons in range [1, max_seen_season), e.g. only S08 exists => S01-S07 missing.
        for season in range(1, max_seen_season):
            if season not in seasons and season not in season_counts:
                season_counts[season] = 1
    return dict(sorted(season_counts.items(), key=lambda kv: kv[0]))


def _extract_emby_missing_seasons_from_season_items(items: list, *, only_aired: bool = True) -> dict:
    """
    Supplement missing-season detection using /Shows/{id}/Seasons.
    This helps when episode-level missing markers are absent (for example only S01 exists locally).
    """
    season_counts = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        season = _coerce_season_int(item.get("IndexNumber"))
        if not season:
            season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        if not season:
            continue

        if only_aired:
            premiere = _parse_emby_datetime(item.get("PremiereDate"))
            # Unknown season dates are validated by TMDB when available, not counted directly.
            if not premiere or premiere > now_utc:
                continue

        is_missing = item.get("IsMissing")
        location_type = str(item.get("LocationType") or "").strip().lower()
        has_missing_marker = (is_missing is True) or (location_type in ("virtual", "missing"))

        child_count = None
        child_count_raw = item.get("ChildCount")
        if child_count_raw not in (None, ""):
            try:
                child_count = int(child_count_raw)
            except Exception:
                child_count = None

        recursive_item_count = None
        recursive_item_count_raw = item.get("RecursiveItemCount")
        if recursive_item_count_raw not in (None, ""):
            try:
                recursive_item_count = int(recursive_item_count_raw)
            except Exception:
                recursive_item_count = None

        # Some deployments only expose complete-missing seasons via zero child counts.
        empty_season = (
            (child_count is not None and child_count <= 0) or
            (recursive_item_count is not None and recursive_item_count <= 0)
        )
        if not has_missing_marker and not empty_season:
            continue
        season_counts[season] = 1
    return dict(sorted(season_counts.items(), key=lambda kv: kv[0]))


def _normalize_episode_numbers(values) -> list:
    if values in (None, ""):
        return []
    raw_values = []
    if isinstance(values, str):
        text = str(values or "").strip()
        for part in re.split(r"[,，、\s]+", text):
            part = part.strip()
            if not part:
                continue
            range_match = re.match(r"^[Ee]?\s*(\d{1,4})\s*[-~至]\s*[Ee]?\s*(\d{1,4})$", part)
            if range_match:
                start = int(range_match.group(1))
                end = int(range_match.group(2))
                if 0 < start <= end <= 2000 and (end - start) <= 500:
                    raw_values.extend(range(start, end + 1))
                continue
            raw_values.append(part)
    elif isinstance(values, (list, tuple, set)):
        raw_values = list(values)
    else:
        raw_values = [values]

    episodes = []
    seen = set()
    for value in raw_values:
        episode = _coerce_episode_int(value)
        if not episode:
            episode = _extract_episode_index_from_name(str(value or ""))
        if not episode or episode <= 0 or episode > 2000 or episode in seen:
            continue
        seen.add(episode)
        episodes.append(episode)
    return sorted(episodes)


def _format_episode_number(number: int) -> str:
    try:
        num = int(number)
    except Exception:
        num = 0
    if num <= 0:
        return ""
    return f"E{num:02d}" if num < 100 else f"E{num}"


def _format_episode_numbers(values) -> str:
    episodes = _normalize_episode_numbers(values)
    if not episodes:
        return ""
    ranges = []
    start = prev = episodes[0]
    for episode in episodes[1:]:
        if episode == prev + 1:
            prev = episode
            continue
        ranges.append((start, prev))
        start = prev = episode
    ranges.append((start, prev))

    labels = []
    for start, end in ranges:
        if start == end:
            labels.append(_format_episode_number(start))
        else:
            labels.append(f"{_format_episode_number(start)}-{_format_episode_number(end)}")
    return "、".join(label for label in labels if label)


def _format_emby_missing_episode_detail(values, total_count: int = 0) -> str:
    episodes = _normalize_episode_numbers(values)
    label = _format_episode_numbers(episodes)
    try:
        total = max(0, int(total_count or 0))
    except Exception:
        total = 0
    unknown_count = max(0, total - len(episodes))
    if label and unknown_count:
        return f"{label}（另 {unknown_count} 集未知）"
    if label:
        return label
    if total > 0:
        return "未知"
    return ""


def _extract_emby_missing_episode_numbers(items: list, *, only_aired: bool = True) -> dict:
    episode_numbers = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    explicit_missing_detected = False
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        is_missing = item.get("IsMissing")
        location_type = str(item.get("LocationType") or "").strip().lower()
        has_missing_marker = (is_missing is True) or (location_type in ("virtual", "missing"))
        if not has_missing_marker:
            continue
        explicit_missing_detected = True
        if only_aired:
            premiere = _parse_emby_datetime(item.get("PremiereDate"))
            if not premiere or premiere > now_utc:
                continue
        season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        episode = _coerce_episode_int(item.get("IndexNumber"))
        if not episode:
            episode = _extract_episode_index_from_name(str(item.get("Name") or ""))
        if not season or not episode:
            continue
        episode_numbers.setdefault(season, set()).add(episode)
    if not explicit_missing_detected:
        return {}
    return {season: sorted(nums) for season, nums in sorted(episode_numbers.items(), key=lambda kv: kv[0])}


def _extract_emby_missing_episode_numbers_by_index_gap(items: list, *, only_aired: bool = True) -> dict:
    seasons = {}
    future_by_season = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        if not season:
            continue
        episode = _coerce_episode_int(item.get("IndexNumber"))
        if not episode:
            episode = _extract_episode_index_from_name(str(item.get("Name") or ""))
        if not episode:
            continue
        premiere = _parse_emby_datetime(item.get("PremiereDate"))
        is_future = bool(premiere and premiere > now_utc)
        if only_aired and is_future:
            future_by_season.setdefault(season, set()).add(episode)
            continue
        seasons.setdefault(season, set()).add(episode)

    missing_by_season = {}
    for season, episode_nums in seasons.items():
        if not episode_nums:
            continue
        start = min(episode_nums)
        end = max(episode_nums)
        missing = []
        if start > 1 and start <= 20:
            missing.extend(range(1, start))
        if end > start:
            missing.extend(sorted(set(range(start, end + 1)) - set(episode_nums)))
        if only_aired and missing:
            known_future = future_by_season.get(season) or set()
            if known_future:
                missing = [ep for ep in missing if ep not in known_future]
        if missing:
            missing_by_season[season] = _normalize_episode_numbers(missing)
    return dict(sorted(missing_by_season.items(), key=lambda kv: kv[0]))


def _count_emby_present_episode_numbers_by_season(items: list, *, only_aired: bool = True) -> dict:
    season_numbers = {}
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        is_missing = item.get("IsMissing")
        location_type = str(item.get("LocationType") or "").strip().lower()
        if (is_missing is True) or (location_type in ("virtual", "missing")):
            continue
        if only_aired:
            premiere = _parse_emby_datetime(item.get("PremiereDate"))
            if premiere and premiere > now_utc:
                continue
        season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        episode = _coerce_episode_int(item.get("IndexNumber"))
        if not episode:
            episode = _extract_episode_index_from_name(str(item.get("Name") or ""))
        if not season or not episode:
            continue
        season_numbers.setdefault(season, set()).add(episode)
    return {season: sorted(nums) for season, nums in sorted(season_numbers.items(), key=lambda kv: kv[0])}


def _tmdb_expected_episode_numbers_for_season(season_detail: Optional[dict], *, only_aired: bool = True) -> Optional[list]:
    if not isinstance(season_detail, dict):
        return None
    episodes = season_detail.get("episodes")
    if not isinstance(episodes, list):
        return None
    episode_list = [ep for ep in episodes if isinstance(ep, dict)]
    today = datetime.datetime.now(datetime.timezone.utc).date()
    has_known_air_date = False
    expected = []
    for ep in episode_list:
        episode_num = _coerce_episode_int(ep.get("episode_number"))
        if not episode_num:
            continue
        if not only_aired:
            expected.append(episode_num)
            continue
        air_date = _parse_tmdb_date(ep.get("air_date") or "")
        if air_date is not None:
            has_known_air_date = True
        if air_date and air_date <= today:
            expected.append(episode_num)
    if not only_aired:
        return _normalize_episode_numbers(expected)
    if has_known_air_date:
        return _normalize_episode_numbers(expected)
    season_air = _parse_tmdb_date(season_detail.get("air_date") or "")
    if season_air and season_air > today:
        return []
    return None


def _extract_emby_tmdb_id(series_item: dict) -> str:
    if not isinstance(series_item, dict):
        return ""
    provider_ids = series_item.get("ProviderIds")
    if not isinstance(provider_ids, dict):
        provider_ids = {}
    for key in ("Tmdb", "TMDB", "tmdb", "TheMovieDb", "TheMovieDB", "themoviedb"):
        val = provider_ids.get(key)
        token = str(val or "").strip()
        if token.isdigit():
            return token
    for key, val in provider_ids.items():
        if "tmdb" not in str(key or "").strip().lower():
            continue
        token = str(val or "").strip()
        if token.isdigit():
            return token
    return ""


def _count_emby_present_episodes_by_season(items: list, *, only_aired: bool = True) -> dict:
    season_counts = {}
    seen = set()
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        is_missing = item.get("IsMissing")
        location_type = str(item.get("LocationType") or "").strip().lower()
        # Never count explicit virtual/missing placeholders as present episodes.
        if (is_missing is True) or (location_type in ("virtual", "missing")):
            continue
        if only_aired:
            premiere = _parse_emby_datetime(item.get("PremiereDate"))
            if premiere and premiere > now_utc:
                continue
        is_missing = item.get("IsMissing")
        location_type = str(item.get("LocationType") or "").strip().lower()
        if is_missing is True or location_type in ("virtual", "missing"):
            continue
        season = _coerce_season_int(item.get("ParentIndexNumber"))
        if not season:
            season = _coerce_season_int(_extract_season_request(str(item.get("Name") or "")))
        if not season:
            continue
        episode = _coerce_episode_int(item.get("IndexNumber"))
        if not episode:
            episode = _extract_episode_index_from_name(str(item.get("Name") or ""))
        if not episode:
            continue
        pair = (season, episode)
        if pair in seen:
            continue
        seen.add(pair)
        season_counts[season] = int(season_counts.get(season, 0) or 0) + 1
    return season_counts


def _build_emby_gap_key(series_id: str, season: int) -> str:
    sid = str(series_id or "").strip()
    return f"{sid}:S{int(season):02d}"


def _extract_emby_gap_item_key(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    sid = str(item.get("series_id") or "").strip()
    if not sid:
        return ""
    season_num = _coerce_season_int(item.get("season"))
    if not season_num:
        season_label = str(item.get("season_label") or "").strip()
        if season_label:
            m = re.search(r"(\d{1,2})", season_label)
            if m:
                season_num = _coerce_season_int(m.group(1))
    if not season_num:
        return ""
    return _build_emby_gap_key(sid, season_num)


def _prune_emby_gap_missing_items(missing_items: list, submitted_items: list) -> tuple[list, int]:
    missing_list = list(missing_items) if isinstance(missing_items, list) else []
    submitted_list = list(submitted_items) if isinstance(submitted_items, list) else []
    if not missing_list or not submitted_list:
        return missing_list, 0

    submitted_keys = set()
    for entry in submitted_list:
        key = _extract_emby_gap_item_key(entry)
        if key:
            submitted_keys.add(key)
    if not submitted_keys:
        return missing_list, 0

    pruned = []
    removed = 0
    for entry in missing_list:
        key = _extract_emby_gap_item_key(entry)
        if key and key in submitted_keys:
            removed += 1
            continue
        pruned.append(entry)
    return pruned, removed


def _remove_emby_gap_item_from_scheduler_state(series_id: str, season: int) -> int:
    sid = str(series_id or "").strip()
    season_num = _coerce_season_int(season) or 0
    if not sid or season_num <= 0:
        return 0
    current_state = get_emby_gap_fill_scheduler_state()
    missing_items_state = current_state.get("last_missing_items") if isinstance(current_state.get("last_missing_items"), list) else []
    next_missing_items, removed = _prune_emby_gap_missing_items(
        missing_items_state,
        [{"series_id": sid, "season": season_num}],
    )
    if removed > 0:
        _set_emby_gap_fill_scheduler_state(last_missing_items=next_missing_items)
    return removed


def _emby_request_json(
    base_url: str,
    api_key: str,
    path: str,
    *,
    params: Optional[dict] = None,
    timeout: int = 20,
) -> Tuple[bool, Optional[object], str]:
    base = str(base_url or "").strip().rstrip("/")
    token = str(api_key or "").strip()
    normalized_path = "/" + str(path or "").strip().lstrip("/")
    if not base:
        return False, None, "Emby 地址为空"
    if not token:
        return False, None, "Emby API Key 为空"
    if normalized_path == "/":
        return False, None, "Emby 路径为空"

    candidate_paths = [normalized_path]
    if normalized_path.startswith("/emby/"):
        fallback = normalized_path[len("/emby"):]
        if fallback and fallback not in candidate_paths:
            candidate_paths.append(fallback)
    else:
        fallback = "/emby" + normalized_path
        if fallback not in candidate_paths:
            candidate_paths.append(fallback)

    base_params = dict(params or {})
    base_params.setdefault("api_key", token)
    headers = {
        "Accept": "application/json",
        "X-Emby-Token": token,
        "User-Agent": "tg-file-monitor/emby-gap-fill",
    }

    last_error = ""
    for idx, sub_path in enumerate(candidate_paths):
        url = f"{base}{sub_path}"
        try:
            resp = _requests_get(
                url,
                params=base_params,
                headers=headers,
                timeout=timeout,
                proxy_scope="service",
            )
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            continue

        status = int(getattr(resp, "status_code", 0) or 0)
        text = (resp.text or "").strip()
        if status == 404 and idx == 0 and len(candidate_paths) > 1:
            last_error = "HTTP 404"
            continue
        if status >= 400:
            snippet = re.sub(r"\s+", " ", text)[:160]
            if snippet:
                return False, None, f"HTTP {status}: {snippet}"
            return False, None, f"HTTP {status}"
        try:
            payload = resp.json()
        except Exception:
            return False, None, "Emby 响应不是 JSON"
        if isinstance(payload, (dict, list)):
            return True, payload, ""
        return False, None, "Emby 响应格式异常"

    return False, None, last_error or "Emby 请求失败"


_EMBY_SHORT_CACHE = {}
_EMBY_SHORT_CACHE_LOCK = threading.Lock()


def _emby_cache_token_sig(api_key: str) -> str:
    token = str(api_key or "").strip()
    if not token:
        return ""
    return hashlib.sha1(token.encode("utf-8", errors="ignore")).hexdigest()[:12]


def _emby_ttl_cache_get(key, ttl_seconds: int):
    if ttl_seconds <= 0:
        return None
    now = time.time()
    with _EMBY_SHORT_CACHE_LOCK:
        entry = _EMBY_SHORT_CACHE.get(key)
        if not entry:
            return None
        created_at, value = entry
        if now - created_at > ttl_seconds:
            _EMBY_SHORT_CACHE.pop(key, None)
            return None
        return copy.deepcopy(value)


def _emby_ttl_cache_set(key, value) -> None:
    with _EMBY_SHORT_CACHE_LOCK:
        if len(_EMBY_SHORT_CACHE) > 256:
            oldest_keys = sorted(
                _EMBY_SHORT_CACHE,
                key=lambda item: _EMBY_SHORT_CACHE[item][0],
            )[:64]
            for old_key in oldest_keys:
                _EMBY_SHORT_CACHE.pop(old_key, None)
        _EMBY_SHORT_CACHE[key] = (time.time(), copy.deepcopy(value))


def _emby_request_json_cached(
    base_url: str,
    api_key: str,
    path: str,
    *,
    params: Optional[dict] = None,
    timeout: int = 20,
    ttl_seconds: int = 30,
) -> Tuple[bool, Optional[object], str]:
    base = str(base_url or "").strip().rstrip("/")
    normalized_path = "/" + str(path or "").strip().lstrip("/")
    try:
        params_sig = json.dumps(params or {}, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:
        params_sig = repr(sorted((params or {}).items()))
    cache_key = ("emby-json", base, _emby_cache_token_sig(api_key), normalized_path, params_sig)
    cached = _emby_ttl_cache_get(cache_key, ttl_seconds)
    if cached is not None:
        return True, cached, ""
    ok, payload, err = _emby_request_json(
        base_url,
        api_key,
        path,
        params=params,
        timeout=timeout,
    )
    if ok and isinstance(payload, (dict, list)):
        _emby_ttl_cache_set(cache_key, payload)
    return ok, payload, err


def _emby_resolve_user_id(base_url: str, api_key: str, preferred_user_id: str = "") -> Tuple[str, str]:
    preferred = str(preferred_user_id or "").strip()
    if preferred:
        return preferred, ""

    ok, payload, err = _emby_request_json_cached(
        base_url,
        api_key,
        "/Users/Query",
        params={"Limit": "50"},
        timeout=20,
        ttl_seconds=60,
    )
    if not ok or not isinstance(payload, dict):
        return "", err or "获取 Emby 用户失败"
    items = payload.get("Items")
    if not isinstance(items, list) or not items:
        return "", "Emby 用户列表为空"

    admin_id = ""
    first_id = ""
    for item in items:
        if not isinstance(item, dict):
            continue
        user_id = str(item.get("Id") or "").strip()
        if not user_id:
            continue
        if not first_id:
            first_id = user_id
        policy = item.get("Policy") if isinstance(item.get("Policy"), dict) else {}
        if bool(policy.get("IsAdministrator")):
            admin_id = user_id
            break
    resolved = admin_id or first_id
    if not resolved:
        return "", "未找到可用 Emby 用户 ID"
    return resolved, ""


def _emby_version_group_key(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    item_type = str(item.get("Type") or "").strip().lower()
    if item_type == "episode":
        series_id = str(item.get("SeriesId") or "").strip()
        series_name = _normalize_title_for_match(str(item.get("SeriesName") or ""))
        season = _coerce_season_int(item.get("ParentIndexNumber")) or 0
        episode = _coerce_episode_int(item.get("IndexNumber")) or 0
        if (series_id or series_name) and season > 0 and episode > 0:
            series_key = series_id or series_name
            return f"episode:{series_key}:s{season:02d}:e{episode:03d}"

    provider_ids = item.get("ProviderIds") if isinstance(item.get("ProviderIds"), dict) else {}
    for provider in ("Tmdb", "TMDB", "TheMovieDb", "Imdb", "IMDb", "Tvdb", "TVDB"):
        value = str(provider_ids.get(provider) or "").strip()
        if value:
            return f"{item_type}:provider:{provider.lower()}:{value.lower()}"
    name_key = _normalize_title_for_match(str(item.get("Name") or ""))
    year = str(item.get("ProductionYear") or "").strip()
    if not name_key:
        return ""
    return f"{item_type}:title:{name_key}:{year}"


def _emby_media_source_paths(item: dict) -> list:
    paths = []
    seen = set()
    if not isinstance(item, dict):
        return paths
    sources = item.get("MediaSources")
    if isinstance(sources, list):
        for source in sources:
            if not isinstance(source, dict):
                continue
            source_path = str(source.get("Path") or "").strip()
            if not source_path or source_path in seen:
                continue
            seen.add(source_path)
            paths.append(source_path)
    if not paths:
        direct_path = str(item.get("Path") or "").strip()
        if direct_path:
            paths.append(direct_path)
    return paths


def _emby_split_media_sources(item: dict) -> list:
    if not isinstance(item, dict):
        return []
    sources = item.get("MediaSources")
    if not isinstance(sources, list):
        return []
    result = []
    seen = set()
    for source in sources:
        if not isinstance(source, dict):
            continue
        source_id = str(source.get("Id") or "").strip()
        source_path = str(source.get("Path") or "").strip()
        key = source_id or source_path
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(source)
    return result


def _format_bytes_human(value) -> str:
    try:
        size = float(value or 0)
    except Exception:
        size = 0
    if size <= 0:
        return ""
    units = ("B", "KB", "MB", "GB", "TB")
    idx = 0
    while size >= 1024 and idx < len(units) - 1:
        size /= 1024
        idx += 1
    if idx == 0:
        return f"{int(size)} {units[idx]}"
    return f"{size:.1f} {units[idx]}"


def _format_bitrate_human(value) -> str:
    try:
        bitrate = float(value or 0)
    except Exception:
        bitrate = 0
    if bitrate <= 0:
        return ""
    if bitrate >= 1_000_000:
        return f"{bitrate / 1_000_000:.1f} Mbps"
    if bitrate >= 1_000:
        return f"{bitrate / 1_000:.0f} Kbps"
    return f"{int(bitrate)} bps"


def _emby_pick_stream(source: dict, stream_type: str) -> dict:
    streams = source.get("MediaStreams") if isinstance(source, dict) else None
    if not isinstance(streams, list):
        return {}
    target = str(stream_type or "").strip().lower()
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        if str(stream.get("Type") or "").strip().lower() == target and bool(stream.get("IsDefault")):
            return stream
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        if str(stream.get("Type") or "").strip().lower() == target:
            return stream
    return {}


def _emby_video_flags(source: dict, video_stream: dict, audio_stream: dict) -> list:
    flags = []
    text = " ".join(
        str(value or "")
        for value in (
            source.get("Name") if isinstance(source, dict) else "",
            source.get("Container") if isinstance(source, dict) else "",
            video_stream.get("DisplayTitle") if isinstance(video_stream, dict) else "",
            video_stream.get("VideoRange") if isinstance(video_stream, dict) else "",
            video_stream.get("VideoRangeType") if isinstance(video_stream, dict) else "",
            video_stream.get("Profile") if isinstance(video_stream, dict) else "",
            audio_stream.get("DisplayTitle") if isinstance(audio_stream, dict) else "",
            audio_stream.get("Profile") if isinstance(audio_stream, dict) else "",
            audio_stream.get("Codec") if isinstance(audio_stream, dict) else "",
        )
    ).lower()
    if "dolby vision" in text or "dovi" in text or "dvhe" in text:
        flags.append("Dolby Vision")
    if "hdr10+" in text:
        flags.append("HDR10+")
    elif "hdr" in text:
        flags.append("HDR")
    if "truehd" in text or "atmos" in text:
        flags.append("Dolby Atmos")
    elif "dts:x" in text or "dtsx" in text:
        flags.append("DTS:X")
    return flags


def _emby_media_source_details(item: dict) -> list:
    if not isinstance(item, dict):
        return []
    additional_parts = item.get("__additional_parts")
    if isinstance(additional_parts, list) and additional_parts:
        details = []

        def _append_item_version(version_item: dict, idx: int, is_primary: bool) -> None:
            if not isinstance(version_item, dict):
                return
            source_details = _emby_media_source_details({k: v for k, v in version_item.items() if k != "__additional_parts"})
            if source_details:
                detail = dict(source_details[0])
            else:
                detail = {
                    "id": "",
                    "name": str(version_item.get("Name") or f"版本 {idx + 1}").strip(),
                    "path": str(version_item.get("Path") or "").strip(),
                    "resolution": "",
                    "video_codec": "",
                    "audio_codec": "",
                    "audio_channels": "",
                    "container": str(version_item.get("Container") or "").strip(),
                    "size": _format_bytes_human(version_item.get("Size")),
                    "bitrate": _format_bitrate_human(version_item.get("Bitrate")),
                    "flags": [],
                    "is_primary": is_primary,
                }
            detail["name"] = str(version_item.get("Name") or detail.get("name") or f"版本 {idx + 1}").strip()
            detail["is_primary"] = is_primary
            detail["action"] = "item"
            detail["item_id"] = str(version_item.get("Id") or "").strip()
            detail["source_id"] = detail.get("id") or ""
            details.append(detail)

        _append_item_version(item, 0, True)
        for idx, part in enumerate(additional_parts, start=1):
            _append_item_version(part, idx, False)
        return details

    sources = _emby_split_media_sources(item)
    if not sources:
        direct_path = str(item.get("Path") or "").strip()
        if not direct_path:
            return []
        return [{
            "id": "",
            "name": "默认版本",
            "path": direct_path,
            "resolution": "",
            "video_codec": "",
            "audio_codec": "",
            "audio_channels": "",
            "container": "",
            "size": "",
            "bitrate": "",
            "flags": [],
            "is_primary": True,
            "action": "none",
            "item_id": str(item.get("Id") or "").strip(),
            "source_id": "",
        }]

    details = []
    for idx, source in enumerate(sources):
        if not isinstance(source, dict):
            continue
        video = _emby_pick_stream(source, "Video")
        audio = _emby_pick_stream(source, "Audio")
        width = video.get("Width") if isinstance(video, dict) else None
        height = video.get("Height") if isinstance(video, dict) else None
        resolution = f"{width}x{height}" if width and height else str(video.get("DisplayTitle") or "").strip()
        audio_channels = (
            str(audio.get("ChannelLayout") or "").strip()
            or (f"{audio.get('Channels')}ch" if audio.get("Channels") else "")
        )
        source_name = str(source.get("Name") or source.get("Id") or "").strip()
        details.append({
            "id": str(source.get("Id") or "").strip(),
            "name": source_name or f"版本 {idx + 1}",
            "path": str(source.get("Path") or "").strip(),
            "resolution": resolution,
            "video_codec": str(video.get("Codec") or "").strip().upper(),
            "audio_codec": str(audio.get("Codec") or "").strip().upper(),
            "audio_channels": audio_channels,
            "container": str(source.get("Container") or "").strip(),
            "size": _format_bytes_human(source.get("Size")),
            "bitrate": _format_bitrate_human(source.get("Bitrate")),
            "flags": _emby_video_flags(source, video, audio),
            "is_primary": idx == 0,
            "action": "item",
            "item_id": str(item.get("Id") or "").strip(),
            "source_id": str(source.get("Id") or "").strip(),
        })
    return details


def _emby_media_display_path(item: dict) -> str:
    paths = _emby_media_source_paths(item)
    return paths[0] if paths else ""


def _emby_version_count(item: dict) -> int:
    additional_parts = item.get("__additional_parts") if isinstance(item, dict) else None
    if isinstance(additional_parts, list) and additional_parts:
        return 1 + len([part for part in additional_parts if isinstance(part, dict)])
    return max(1, len(_emby_split_media_sources(item)))


def _emby_item_has_inline_media_versions(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    return len(_emby_collapse_strm_proxy_versions(_emby_media_source_details(item))) >= 2


def _emby_is_strm_path(path: str) -> bool:
    normalized = str(path or "").strip().split("?", 1)[0].split("#", 1)[0].lower()
    return normalized.endswith(".strm")


def _emby_detail_is_strm(detail: dict) -> bool:
    if not isinstance(detail, dict):
        return False
    if _emby_is_strm_path(detail.get("path") or ""):
        return True
    container = str(detail.get("container") or "").strip().lower()
    if container == "strm":
        return True
    name = str(detail.get("name") or "").strip().lower()
    return name.endswith(".strm") or name == "strm"


def _emby_path_stem_key(path: str) -> str:
    normalized = str(path or "").strip().replace("\\", "/")
    normalized = normalized.split("?", 1)[0].split("#", 1)[0].rstrip()
    if not normalized:
        return ""
    slash_idx = normalized.rfind("/")
    dot_idx = normalized.rfind(".")
    if dot_idx > slash_idx:
        normalized = normalized[:dot_idx]
    return normalized.rstrip("/").lower()


def _emby_path_dir_and_stem(path: str) -> tuple[str, str]:
    normalized = str(path or "").strip().replace("\\", "/")
    normalized = normalized.split("?", 1)[0].split("#", 1)[0].rstrip()
    if not normalized:
        return "", ""
    slash_idx = normalized.rfind("/")
    directory = normalized[:slash_idx].rstrip("/").lower() if slash_idx >= 0 else ""
    filename = normalized[slash_idx + 1:] if slash_idx >= 0 else normalized
    dot_idx = filename.rfind(".")
    stem = filename[:dot_idx] if dot_idx > 0 else filename
    return directory, stem.strip().lower()


def _emby_detail_has_media_traits(detail: dict) -> bool:
    if not isinstance(detail, dict):
        return False
    for key in ("resolution", "video_codec", "audio_codec", "size", "bitrate"):
        if str(detail.get(key) or "").strip():
            return True
    flags = detail.get("flags")
    return isinstance(flags, list) and bool(flags)


def _emby_collapse_strm_proxy_versions(details: list) -> list:
    source_details = [detail for detail in (details or []) if isinstance(detail, dict)]
    if len(source_details) < 2:
        return source_details

    strm_stem_keys = set()
    physical_stem_keys = set()
    for detail in source_details:
        path = str(detail.get("path") or "").strip()
        directory, stem = _emby_path_dir_and_stem(path)
        if not directory or not stem:
            continue
        key = (directory, stem)
        if _emby_detail_is_strm(detail):
            strm_stem_keys.add(key)
        else:
            physical_stem_keys.add(key)
    proxy_stem_keys = strm_stem_keys & physical_stem_keys
    if proxy_stem_keys:
        source_details = [
            detail for detail in source_details
            if not (
                _emby_detail_is_strm(detail)
                and _emby_path_dir_and_stem(detail.get("path") or "") in proxy_stem_keys
            )
        ]
        if len(source_details) < 2:
            return source_details

    physical_item_ids = {
        str(detail.get("item_id") or "").strip()
        for detail in source_details
        if str(detail.get("item_id") or "").strip()
        and not _emby_detail_is_strm(detail)
    }
    if physical_item_ids:
        source_details = [
            detail for detail in source_details
            if not (
                _emby_detail_is_strm(detail)
                and str(detail.get("item_id") or "").strip() in physical_item_ids
                and not _emby_detail_has_media_traits(detail)
            )
        ]
        if len(source_details) < 2:
            return source_details

    grouped = {}
    passthrough = []
    for detail in source_details:
        path = str(detail.get("path") or "").strip()
        key = _emby_path_stem_key(path)
        if not key:
            passthrough.append(detail)
            continue
        grouped.setdefault(key, []).append(detail)

    collapsed = []
    for key, group in grouped.items():
        if len(group) >= 2 and any(_emby_detail_is_strm(item) for item in group):
            physical = [item for item in group if not _emby_detail_is_strm(item)]
            collapsed.append(physical[0] if physical else group[0])
        else:
            collapsed.extend(group)
    collapsed.extend(passthrough)
    return collapsed


def _emby_media_version_title(item: dict) -> str:
    if not isinstance(item, dict):
        return "未命名媒体"
    item_type = str(item.get("Type") or "").strip()
    name = str(item.get("Name") or "").strip() or "未命名媒体"
    if item_type == "Episode":
        series_name = str(item.get("SeriesName") or "").strip()
        season = _coerce_season_int(item.get("ParentIndexNumber")) or 0
        episode = _coerce_episode_int(item.get("IndexNumber")) or 0
        if series_name and season > 0 and episode > 0:
            return f"{series_name} S{season:02d}E{episode:02d} {name}"
    return name


def _emby_fetch_library_items(base_url: str, api_key: str, user_id: str = "") -> Tuple[list, str]:
    candidates = [
        ("/Library/MediaFolders", {}),
    ]
    uid = str(user_id or "").strip()
    if uid:
        candidates.append((f"/Users/{quote(uid, safe='')}/Views", {}))

    last_err = ""
    seen = set()
    libraries = []
    for path, params in candidates:
        ok, payload, err = _emby_request_json_cached(
            base_url,
            api_key,
            path,
            params=params,
            timeout=20,
            ttl_seconds=60,
        )
        if not ok or not isinstance(payload, dict):
            last_err = err or "媒体库列表查询失败"
            continue
        items = payload.get("Items")
        if not isinstance(items, list):
            last_err = "媒体库列表格式异常"
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            library_id = str(item.get("Id") or "").strip()
            if not library_id or library_id in seen:
                continue
            seen.add(library_id)
            libraries.append({
                "id": library_id,
                "name": str(item.get("Name") or library_id).strip(),
                "type": str(item.get("CollectionType") or item.get("Type") or "").strip(),
            })
        if libraries:
            return libraries, ""
    return libraries, last_err


def _emby_scan_option_int(raw, *, default: int, max_value: int, allow_zero: bool = True) -> int:
    value = raw
    if isinstance(value, str):
        value = value.strip()
    if value in (None, ""):
        return default
    try:
        value = int(value)
    except Exception:
        return default
    if allow_zero and value <= 0:
        return 0
    if value <= 0:
        return default
    return max(1, min(value, max_value))


def _emby_year_filter_request_params(year_filter: Optional[dict]) -> dict:
    filt = year_filter if isinstance(year_filter, dict) else {}
    mode = str(filt.get("mode") or "").strip().lower()
    if mode == "exact":
        year = _normalize_emby_duplicate_year(filt.get("year"))
        return {"Years": year} if year else {}
    if mode == "range":
        year_from = _normalize_emby_duplicate_year(filt.get("year_from"))
        year_to = _normalize_emby_duplicate_year(filt.get("year_to"))
        if not year_from and not year_to:
            return {}
        start = int(year_from or "1900")
        end = int(year_to or str(datetime.datetime.now().year + 1))
        if start > end:
            start, end = end, start
        if end - start <= 50:
            return {"Years": ",".join(str(year) for year in range(start, end + 1))}
    return {}


def _emby_fetch_media_items_for_dedupe(
    base_url: str,
    api_key: str,
    user_id: str,
    library_ids: list,
    limit_total: int = 0,
    max_scan_seconds: int = 0,
    year_filter: Optional[dict] = None,
) -> Tuple[list, str]:
    items_out = []
    seen_ids = set()
    errors = []
    page_size = 500
    hard_cap_total = 300000
    configured_limit = _emby_scan_option_int(limit_total, default=0, max_value=hard_cap_total, allow_zero=True)
    max_total = configured_limit if configured_limit > 0 else hard_cap_total
    scan_seconds = _emby_scan_option_int(max_scan_seconds, default=0, max_value=3600, allow_zero=True)
    parent_ids = [str(v or "").strip() for v in (library_ids or []) if str(v or "").strip()] or [""]
    user_path = f"/Users/{quote(str(user_id or '').strip(), safe='')}/Items"
    started_at = time.time()
    deadline = (started_at + scan_seconds) if scan_seconds > 0 else 0
    year_params = _emby_year_filter_request_params(year_filter)

    def _fetch_parent(parent_id: str, per_parent_limit: int) -> tuple[list, list]:
        parent_items = []
        parent_errors = []
        parent_seen = set()
        start_index = 0
        while len(parent_items) < per_parent_limit:
            if deadline and time.time() > deadline:
                parent_errors.append(f"媒体列表扫描超过 {scan_seconds} 秒，已提前返回部分结果")
                break
            params = {
                "Recursive": "true",
                "IncludeItemTypes": "Movie,Episode",
                "Fields": "Path,ProviderIds,ProductionYear,PremiereDate,DateCreated,MediaSources,Overview,SeriesName,SeriesId,ParentIndexNumber,IndexNumber",
                "SortBy": "SeriesName,ParentIndexNumber,IndexNumber,SortName",
                "SortOrder": "Ascending",
                "Limit": str(min(page_size, per_parent_limit - len(parent_items))),
                "StartIndex": str(start_index),
            }
            params.update(year_params)
            if parent_id:
                params["ParentId"] = parent_id
            ok, payload, err = _emby_request_json(base_url, api_key, user_path, params=params, timeout=20)
            if not ok or not isinstance(payload, dict):
                parent_errors.append(err or "媒体列表查询失败")
                break
            page_items = payload.get("Items")
            if not isinstance(page_items, list) or not page_items:
                break
            for item in page_items:
                if not isinstance(item, dict):
                    continue
                item_id = str(item.get("Id") or "").strip()
                if not item_id or item_id in parent_seen:
                    continue
                parent_seen.add(item_id)
                parent_items.append(item)
                if len(parent_items) >= per_parent_limit:
                    break
            total = int(payload.get("TotalRecordCount") or 0)
            start_index += len(page_items)
            if len(page_items) < page_size or (total and start_index >= total):
                break
        return parent_items, parent_errors

    per_parent_limit = max(page_size, min(max_total, (max_total // max(1, len(parent_ids))) + page_size))
    if len(parent_ids) <= 1:
        parent_results = [_fetch_parent(parent_ids[0], max_total)]
    else:
        parent_results = []
        max_workers = min(6, len(parent_ids))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(_fetch_parent, parent_id, per_parent_limit): parent_id
                for parent_id in parent_ids
            }
            try:
                as_completed_iter = as_completed(future_map, timeout=scan_seconds + 10) if scan_seconds > 0 else as_completed(future_map)
                for future in as_completed_iter:
                    try:
                        parent_results.append(future.result())
                    except Exception as e:
                        errors.append(f"{future_map[future] or '全部库'}: {type(e).__name__}: {e}")
            except FuturesTimeoutError:
                errors.append(f"媒体库并发扫描超过 {scan_seconds} 秒，已提前返回部分结果")
                for future in future_map:
                    future.cancel()

    for parent_items, parent_errors in parent_results:
        errors.extend(parent_errors)
        for item in parent_items:
            item_id = str((item or {}).get("Id") or "").strip()
            if not item_id or item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            items_out.append(item)
            if len(items_out) >= max_total:
                break
        if len(items_out) >= max_total:
            break
    if len(items_out) >= max_total:
        if configured_limit > 0:
            errors.append(f"媒体条目超过配置上限 {max_total} 个，已提前停止；如需扫全请调大 duplicate_scan_max_items")
        else:
            errors.append(f"媒体条目超过保护上限 {hard_cap_total} 个，已提前停止；建议选择具体媒体库或年份")
    return items_out, "；".join([e for e in errors if e])


def _emby_fetch_series_for_dedupe(
    base_url: str,
    api_key: str,
    user_id: str,
    library_ids: list,
    limit_total: int = 10000,
) -> Tuple[list, str]:
    series_out = []
    seen_ids = set()
    errors = []
    page_size = 200
    max_total = max(100, min(int(limit_total or 10000), 50000))
    parent_ids = [str(v or "").strip() for v in (library_ids or []) if str(v or "").strip()] or [""]
    user_path = f"/Users/{quote(str(user_id or '').strip(), safe='')}/Items"
    for parent_id in parent_ids:
        start_index = 0
        while len(series_out) < max_total:
            params = {
                "Recursive": "true",
                "IncludeItemTypes": "Series",
                "Fields": "ProductionYear",
                "SortBy": "SortName",
                "SortOrder": "Ascending",
                "Limit": str(min(page_size, max_total - len(series_out))),
                "StartIndex": str(start_index),
            }
            if parent_id:
                params["ParentId"] = parent_id
            ok, payload, err = _emby_request_json(base_url, api_key, user_path, params=params, timeout=30)
            if not ok or not isinstance(payload, dict):
                errors.append(err or "剧集列表查询失败")
                break
            page_items = payload.get("Items")
            if not isinstance(page_items, list) or not page_items:
                break
            for item in page_items:
                if not isinstance(item, dict):
                    continue
                sid = str(item.get("Id") or "").strip()
                if not sid or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                series_out.append(item)
                if len(series_out) >= max_total:
                    break
            total = int(payload.get("TotalRecordCount") or 0)
            start_index += len(page_items)
            if len(page_items) < page_size or (total and start_index >= total):
                break
        if len(series_out) >= max_total:
            break
    return series_out, "；".join([e for e in errors if e])


def _emby_fetch_episodes_for_series_versions(
    base_url: str,
    api_key: str,
    user_id: str,
    series_id: str,
) -> Tuple[list, str]:
    uid = str(user_id or "").strip()
    sid = str(series_id or "").strip()
    if not uid or not sid:
        return [], "缺少用户 ID 或剧集 ID"
    path = f"/Shows/{quote(sid, safe='')}/Episodes"
    params = {
        "UserId": uid,
        "Fields": "Path,ProviderIds,ProductionYear,DateCreated,MediaSources,MediaStreams,Overview,SeriesName,SeriesId,ParentIndexNumber,IndexNumber",
    }
    ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=40)
    if ok and isinstance(payload, dict):
        items = payload.get("Items")
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)], ""
        return [], "剧集分集列表格式异常"
    return [], err or "剧集分集查询失败"


def _emby_expand_series_episodes_for_versions(base_url: str, api_key: str, user_id: str, series_items: list) -> Tuple[list, str]:
    source_items = [item for item in (series_items or []) if isinstance(item, dict) and str(item.get("Id") or "").strip()]
    if not source_items:
        return [], ""
    all_episodes = []
    errors = []
    max_workers = min(6, max(1, len(source_items)))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(
                _emby_fetch_episodes_for_series_versions,
                base_url,
                api_key,
                user_id,
                str(item.get("Id") or "").strip(),
            ): item
            for item in source_items
        }
        for future in as_completed(future_map):
            series = future_map[future]
            try:
                episodes, err = future.result()
            except Exception as e:
                episodes, err = [], f"{type(e).__name__}: {e}"
            all_episodes.extend(episodes or [])
            if err and len(errors) < 5:
                errors.append(f"{series.get('Name') or series.get('Id')}: {err}")
    if errors:
        return all_episodes, "部分剧集分集获取失败：" + "；".join(errors)
    return all_episodes, ""


def _emby_fetch_item_detail_for_versions(base_url: str, api_key: str, user_id: str, item_id: str) -> Tuple[dict, str]:
    uid = str(user_id or "").strip()
    iid = str(item_id or "").strip()
    if not uid or not iid:
        return {}, "缺少用户 ID 或媒体 ID"
    path = f"/Users/{quote(uid, safe='')}/Items/{quote(iid, safe='')}"
    params = {
        "Fields": "Path,ProviderIds,ProductionYear,DateCreated,MediaSources,MediaStreams,Overview,SeriesName,SeriesId,ParentIndexNumber,IndexNumber",
    }
    ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=20)
    if ok and isinstance(payload, dict):
        return payload, ""
    return {}, err or "媒体详情查询失败"


def _emby_fetch_additional_parts_for_versions(base_url: str, api_key: str, user_id: str, item_id: str) -> Tuple[list, str]:
    uid = str(user_id or "").strip()
    iid = str(item_id or "").strip()
    if not uid or not iid:
        return [], "缺少用户 ID 或媒体 ID"
    params = {
        "UserId": uid,
        "Fields": "Path,ProviderIds,ProductionYear,DateCreated,MediaSources,MediaStreams,Overview,SeriesName,SeriesId,ParentIndexNumber,IndexNumber",
    }
    candidate_paths = [
        f"/Videos/{quote(iid, safe='')}/AdditionalParts",
        f"/Users/{quote(uid, safe='')}/Items/{quote(iid, safe='')}/AdditionalParts",
    ]
    last_err = ""
    for path in candidate_paths:
        ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=25)
        if not ok or not isinstance(payload, dict):
            last_err = err or "拆分版本查询失败"
            continue
        items = payload.get("Items")
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)], ""
        return [], "拆分版本列表格式异常"
    return [], last_err


def _emby_enrich_items_with_version_details(
    base_url: str,
    api_key: str,
    user_id: str,
    items: list,
    *,
    max_enrich_items: int = 0,
    max_enrich_seconds: int = 0,
    progress_cb=None,
) -> Tuple[list, str]:
    source_items = [item for item in (items or []) if isinstance(item, dict) and str(item.get("Id") or "").strip()]
    if not source_items:
        return [], ""

    enriched_by_id = {}
    errors = []
    hard_cap_items = 300000
    enrich_item_limit = _emby_scan_option_int(max_enrich_items, default=0, max_value=hard_cap_items, allow_zero=True)
    enrich_seconds = _emby_scan_option_int(max_enrich_seconds, default=0, max_value=3600, allow_zero=True)
    effective_limit = enrich_item_limit if enrich_item_limit > 0 else hard_cap_items
    truncated = len(source_items) > effective_limit
    if truncated:
        source_items = source_items[:effective_limit]
    max_workers = min(8, max(1, len(source_items)))
    check_additional_parts = len(source_items) <= 300
    skipped_additional_parts = False
    deadline = (time.time() + enrich_seconds) if enrich_seconds > 0 else 0
    executor = ThreadPoolExecutor(max_workers=max_workers)
    timed_out = False
    completed_count = 0
    try:
        future_map = {
            executor.submit(
                _emby_fetch_item_detail_for_versions,
                base_url,
                api_key,
                user_id,
                str(item.get("Id") or "").strip(),
            ): item
            for item in source_items
        }
        as_completed_iter = as_completed(future_map, timeout=enrich_seconds + 5) if enrich_seconds > 0 else as_completed(future_map)
        for future in as_completed_iter:
            original = future_map[future]
            item_id = str(original.get("Id") or "").strip()
            completed_count += 1
            try:
                detail, err = future.result()
            except Exception as e:
                detail, err = {}, f"{type(e).__name__}: {e}"
            if detail:
                merged = dict(original)
                merged.update(detail)
                item_type = str(merged.get("Type") or "").strip().lower()
                source_count = len(_emby_split_media_sources(merged))
                # AdditionalParts 查询很重；全库扫描时优先返回 MediaSources 多版本结果，避免长时间卡住。
                if item_type in ("movie", "episode") and source_count <= 1 and check_additional_parts:
                    additional_parts, parts_err = _emby_fetch_additional_parts_for_versions(
                        base_url,
                        api_key,
                        user_id,
                        item_id,
                    )
                    if additional_parts:
                        merged["__additional_parts"] = additional_parts
                    if parts_err and len(errors) < 5:
                        errors.append(f"{merged.get('Name') or item_id}: {parts_err}")
                elif item_type in ("movie", "episode") and source_count <= 1:
                    skipped_additional_parts = True
                enriched_by_id[item_id] = merged
            else:
                enriched_by_id[item_id] = original
                if err and len(errors) < 5:
                    errors.append(f"{original.get('Name') or item_id}: {err}")
            if deadline and time.time() > deadline:
                timed_out = True
                break
            if progress_cb and (completed_count == 1 or completed_count % 50 == 0 or completed_count == len(source_items)):
                try:
                    progress_cb(completed_count, len(source_items))
                except Exception:
                    pass
    except FuturesTimeoutError:
        timed_out = True
    finally:
        executor.shutdown(wait=not timed_out, cancel_futures=timed_out)
    if timed_out:
        errors.append(f"详情补全超过 {enrich_seconds} 秒，已提前返回已完成的 {completed_count}/{len(source_items)} 个结果")
    if skipped_additional_parts:
        errors.append("候选媒体超过 300 个，已跳过逐条拆分版本补查；MediaSources 多版本仍会正常识别。可选择具体媒体库或年份后重扫以补查拆分版本")

    enriched = []
    for item in source_items:
        item_id = str(item.get("Id") or "").strip()
        enriched.append(enriched_by_id.get(item_id) or item)
    if truncated:
        if enrich_item_limit > 0:
            errors.append(f"候选媒体过多，仅补全前 {effective_limit} 个；如需扫全请调大 duplicate_scan_max_enrich_items")
        else:
            errors.append(f"候选媒体过多，仅补全前 {hard_cap_items} 个（保护上限）；建议先按媒体库或年份缩小范围")
    if errors:
        return enriched, "部分媒体详情获取失败：" + "；".join(errors)
    return enriched, ""


def _emby_library_ids_by_type(libraries: list, selected_ids: list, wanted_types: set) -> list:
    selected = set(str(v or "").strip() for v in (selected_ids or []) if str(v or "").strip())
    result = []
    seen = set()
    wanted = set(str(v or "").strip().lower() for v in (wanted_types or set()))
    for library in (libraries or []):
        if not isinstance(library, dict):
            continue
        lid = str(library.get("id") or "").strip()
        if not lid or lid in seen:
            continue
        if selected and lid not in selected:
            continue
        ltype = str(library.get("type") or "").strip().lower()
        if ltype in wanted:
            result.append(lid)
            seen.add(lid)
    return result


def _normalize_emby_duplicate_year(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        year = int(text)
    except Exception:
        return ""
    current_year = datetime.datetime.now().year + 1
    if year < 1900 or year > current_year:
        return ""
    return str(year)


def _emby_duplicate_year_options(selected_year: str = "", groups: Optional[list] = None) -> list:
    now_year = datetime.datetime.now().year
    years = set(range(now_year + 1, now_year - 41, -1))
    if selected_year:
        try:
            years.add(int(selected_year))
        except Exception:
            pass
    for group in groups or []:
        try:
            year = int(str((group or {}).get("year") or "").strip())
        except Exception:
            continue
        if 1900 <= year <= now_year + 1:
            years.add(year)
    return [str(year) for year in sorted(years, reverse=True)]


def _parse_emby_duplicate_excluded_years(raw) -> list:
    if isinstance(raw, (list, tuple, set)):
        tokens = [str(item or "") for item in raw]
    else:
        tokens = re.split(r"[\s,;，；]+", str(raw or ""))
    years = []
    seen = set()
    for token in tokens:
        year = _normalize_emby_duplicate_year(token)
        if not year or year in seen:
            continue
        seen.add(year)
        years.append(year)
    return years


def _emby_duplicate_year_filter_from_request_args() -> dict:
    mode = str(request.args.get("year_mode") or "").strip().lower()
    legacy_year = _normalize_emby_duplicate_year(request.args.get("year"))
    if legacy_year and not mode:
        mode = "exact"
    if mode not in ("exact", "range", "exclude"):
        mode = ""
    year = _normalize_emby_duplicate_year(request.args.get("year"))
    year_from = _normalize_emby_duplicate_year(request.args.get("year_from"))
    year_to = _normalize_emby_duplicate_year(request.args.get("year_to"))
    excluded_years = _parse_emby_duplicate_excluded_years(request.args.get("exclude_years"))
    if mode == "range" and year_from and year_to and int(year_from) > int(year_to):
        year_from, year_to = year_to, year_from
    return {
        "mode": mode,
        "year": year,
        "year_from": year_from,
        "year_to": year_to,
        "exclude_years": excluded_years,
        "exclude_years_text": ",".join(excluded_years),
    }


def _emby_duplicate_year_filter_from_form() -> dict:
    mode = str(request.form.get("duplicate_year_mode") or "").strip().lower()
    if mode not in ("exact", "range", "exclude"):
        mode = ""
    year = _normalize_emby_duplicate_year(request.form.get("duplicate_year"))
    year_from = _normalize_emby_duplicate_year(request.form.get("duplicate_year_from"))
    year_to = _normalize_emby_duplicate_year(request.form.get("duplicate_year_to"))
    excluded_years = _parse_emby_duplicate_excluded_years(request.form.get("duplicate_exclude_years"))
    if mode == "range" and year_from and year_to and int(year_from) > int(year_to):
        year_from, year_to = year_to, year_from
    return {
        "mode": mode,
        "year": year,
        "year_from": year_from,
        "year_to": year_to,
        "exclude_years": excluded_years,
        "exclude_years_text": ",".join(excluded_years),
    }


def _emby_duplicate_year_filter_label(year_filter: dict) -> str:
    filt = year_filter if isinstance(year_filter, dict) else {}
    mode = str(filt.get("mode") or "")
    if mode == "exact" and filt.get("year"):
        return f"{filt.get('year')} 年"
    if mode == "range" and (filt.get("year_from") or filt.get("year_to")):
        start = filt.get("year_from") or "1900"
        end = filt.get("year_to") or str(datetime.datetime.now().year + 1)
        return f"{start}-{end} 年"
    if mode == "exclude" and filt.get("exclude_years"):
        return "排除 " + "、".join(filt.get("exclude_years") or [])
    return ""


def _filter_emby_duplicate_groups_by_year(groups: list, year_filter: dict) -> list:
    filt = year_filter if isinstance(year_filter, dict) else {}
    mode = str(filt.get("mode") or "")
    if not mode:
        return groups or []
    exact_year = _normalize_emby_duplicate_year(filt.get("year"))
    year_from = _normalize_emby_duplicate_year(filt.get("year_from"))
    year_to = _normalize_emby_duplicate_year(filt.get("year_to"))
    excluded = set(_parse_emby_duplicate_excluded_years(filt.get("exclude_years")))
    if mode == "exact" and not exact_year:
        return groups or []
    if mode == "range" and not year_from and not year_to:
        return groups or []
    if mode == "exclude" and not excluded:
        return groups or []

    def _keep(group: dict) -> bool:
        year_text = str((group or {}).get("year") or "").strip()
        year = _normalize_emby_duplicate_year(year_text)
        if not year:
            return mode == "exclude"
        year_num = int(year)
        if mode == "exact":
            return year == exact_year
        if mode == "range":
            if year_from and year_num < int(year_from):
                return False
            if year_to and year_num > int(year_to):
                return False
            return True
        if mode == "exclude":
            return year not in excluded
        return True

    return [
        group for group in (groups or [])
        if _keep(group)
    ]


def _emby_item_year_text(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    year = _normalize_emby_duplicate_year(item.get("ProductionYear"))
    if year:
        return year
    premiere = str(item.get("PremiereDate") or "").strip()
    match = re.match(r"^((?:19|20)\d{2})", premiere)
    return _normalize_emby_duplicate_year(match.group(1)) if match else ""


def _emby_path_year_text(path: str) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    matches = re.findall(r"[\(\[\{（【]\s*((?:19|20)\d{2})\s*[\)\]\}）】]", text)
    for year in matches:
        normalized = _normalize_emby_duplicate_year(year)
        if normalized:
            return normalized
    return ""


def _emby_item_display_year_text(item: dict) -> str:
    if not isinstance(item, dict):
        return ""
    item_type = str(item.get("Type") or "").strip().lower()
    if item_type == "episode":
        for path in _emby_media_source_paths(item) + [str(item.get("Path") or "").strip()]:
            year = _emby_path_year_text(path)
            if year:
                return year
    return _emby_item_year_text(item)


def _emby_episode_group_meta_from_path(item: dict) -> Optional[dict]:
    if not isinstance(item, dict):
        return None
    item_type = str(item.get("Type") or "").strip().lower()
    if item_type != "episode":
        return None
    paths = _emby_media_source_paths(item) + [str(item.get("Path") or "").strip()]
    for raw_path in paths:
        path = str(raw_path or "").strip().replace("\\", "/")
        if not path:
            continue
        season_match = re.search(r"/Season\s*(\d{1,3})(?:/|$)", path, flags=re.IGNORECASE)
        episode_match = re.search(r"S(\d{1,3})E\d{1,4}", path, flags=re.IGNORECASE)
        season = 0
        if season_match:
            season = _coerce_season_int(season_match.group(1)) or 0
        elif episode_match:
            season = _coerce_season_int(episode_match.group(1)) or 0
        if season <= 0:
            continue
        before_season = path[:season_match.start()] if season_match else path.rsplit("/", 1)[0]
        series_folder = before_season.rstrip("/").rsplit("/", 1)[-1].strip()
        series_name = re.sub(r"\s*[\(\[\{（【]\s*(?:19|20)\d{2}.*$", "", series_folder).strip() or series_folder
        series_key = _normalize_title_for_match(series_folder or series_name)
        if not series_key:
            continue
        return {
            "key": f"episode-season:path:{series_key}:s{season:02d}",
            "title": f"{series_name or '未命名剧集'} S{season:02d}",
            "type": "Season",
            "season": season,
            "series_name": series_name,
        }
    return None


def _emby_episode_year_filter_key(item: dict) -> str:
    group_meta = _emby_episode_group_meta(item)
    if group_meta:
        return str(group_meta.get("key") or "").strip()
    path_meta = _emby_episode_group_meta_from_path(item)
    if path_meta:
        return str(path_meta.get("key") or "").strip()
    return ""


def _filter_emby_items_by_year(items: list, year_filter: dict) -> list:
    filt = year_filter if isinstance(year_filter, dict) else {}
    mode = str(filt.get("mode") or "")
    if not mode:
        return items or []
    groups = []
    by_key = {}
    for idx, item in enumerate(items or []):
        if not isinstance(item, dict):
            continue
        key = str(item.get("Id") or idx)
        group = {"key": key, "year": _emby_item_year_text(item)}
        groups.append(group)
        by_key[key] = item
    kept_keys = {str(group.get("key") or "") for group in _filter_emby_duplicate_groups_by_year(groups, filt)}
    if mode in ("exact", "range"):
        kept_episode_groups = {
            _emby_episode_year_filter_key(by_key.get(key) or {})
            for key in kept_keys
            if _emby_episode_year_filter_key(by_key.get(key) or {})
        }
        if kept_episode_groups:
            for item in items or []:
                item_id = str((item or {}).get("Id") or "").strip()
                episode_key = _emby_episode_year_filter_key(item)
                if item_id and episode_key in kept_episode_groups:
                    kept_keys.add(item_id)
    return [item for item in (items or []) if isinstance(item, dict) and str(item.get("Id") or "") in kept_keys]


def _normalize_emby_organize_filter(raw: Optional[dict]) -> dict:
    raw = raw if isinstance(raw, dict) else {}

    def _to_int(value) -> int:
        try:
            return max(0, int(float(str(value or "").strip())))
        except Exception:
            return 0

    def _to_float(value) -> float:
        try:
            return max(0.0, float(str(value or "").strip()))
        except Exception:
            return 0.0

    def _clean_list(values) -> list:
        result = []
        for value in values or []:
            text = str(value or "").strip()
            if text:
                result.append(text)
        return result

    return {
        "sources": _clean_list(raw.get("sources") or raw.get("source_paths") or []),
        "features": _clean_list(raw.get("features") or []),
        "min_height": _to_int(raw.get("min_height")),
        "max_height": _to_int(raw.get("max_height")),
        "min_size_gb": _to_float(raw.get("min_size_gb")),
        "max_size_gb": _to_float(raw.get("max_size_gb")),
        "max_bitrate_mbps": _to_float(raw.get("max_bitrate_mbps")),
        "video_codec": str(raw.get("video_codec") or "").strip().lower(),
        "audio_codec": str(raw.get("audio_codec") or "").strip().lower(),
        "container": str(raw.get("container") or "").strip().lower().lstrip("."),
    }


def _emby_organize_filter_from_form() -> dict:
    return _normalize_emby_organize_filter({
        "sources": request.form.getlist("organize_source"),
        "features": request.form.getlist("organize_feature"),
        "min_height": request.form.get("organize_min_height"),
        "max_height": request.form.get("organize_max_height"),
        "min_size_gb": request.form.get("organize_min_size_gb"),
        "max_size_gb": request.form.get("organize_max_size_gb"),
        "max_bitrate_mbps": request.form.get("organize_max_bitrate_mbps"),
        "video_codec": request.form.get("organize_video_codec"),
        "audio_codec": request.form.get("organize_audio_codec"),
        "container": request.form.get("organize_container"),
    })


def _emby_organize_filter_from_request_args() -> dict:
    return _normalize_emby_organize_filter({
        "sources": request.args.getlist("organize_source"),
        "features": request.args.getlist("organize_feature"),
        "min_height": request.args.get("organize_min_height"),
        "max_height": request.args.get("organize_max_height"),
        "min_size_gb": request.args.get("organize_min_size_gb"),
        "max_size_gb": request.args.get("organize_max_size_gb"),
        "max_bitrate_mbps": request.args.get("organize_max_bitrate_mbps"),
        "video_codec": request.args.get("organize_video_codec"),
        "audio_codec": request.args.get("organize_audio_codec"),
        "container": request.args.get("organize_container"),
    })


def _emby_organize_filter_active(filt: Optional[dict]) -> bool:
    filt = _normalize_emby_organize_filter(filt)
    return any([
        filt.get("sources"),
        filt.get("features"),
        filt.get("min_height"),
        filt.get("max_height"),
        filt.get("min_size_gb"),
        filt.get("max_size_gb"),
        filt.get("max_bitrate_mbps"),
        filt.get("video_codec"),
        filt.get("audio_codec"),
        filt.get("container"),
    ])


def _emby_duplicate_scan_query(active_tab: str, selected_library_ids: list, year_filter: Optional[dict] = None, organize_filter: Optional[dict] = None) -> list:
    active_tab = str(active_tab or "duplicates").strip()
    if active_tab not in ("duplicates", "organize"):
        active_tab = "duplicates"
    query = [("tab", active_tab), ("scan", "duplicates")]
    query.extend(("library_id", library_id) for library_id in (selected_library_ids or []))
    filt = year_filter if isinstance(year_filter, dict) else {}
    mode = str(filt.get("mode") or "")
    if mode:
        query.append(("year_mode", mode))
    if _normalize_emby_duplicate_year(filt.get("year")):
        query.append(("year", _normalize_emby_duplicate_year(filt.get("year"))))
    if _normalize_emby_duplicate_year(filt.get("year_from")):
        query.append(("year_from", _normalize_emby_duplicate_year(filt.get("year_from"))))
    if _normalize_emby_duplicate_year(filt.get("year_to")):
        query.append(("year_to", _normalize_emby_duplicate_year(filt.get("year_to"))))
    excluded_text = str(filt.get("exclude_years_text") or ",".join(filt.get("exclude_years") or [])).strip()
    if excluded_text:
        query.append(("exclude_years", excluded_text))
    if active_tab == "organize":
        org = _normalize_emby_organize_filter(organize_filter)
        for source in org.get("sources") or []:
            query.append(("organize_source", source))
        for feature in org.get("features") or []:
            query.append(("organize_feature", feature))
        for key, query_key in (
            ("min_height", "organize_min_height"),
            ("max_height", "organize_max_height"),
            ("min_size_gb", "organize_min_size_gb"),
            ("max_size_gb", "organize_max_size_gb"),
            ("max_bitrate_mbps", "organize_max_bitrate_mbps"),
            ("video_codec", "organize_video_codec"),
            ("audio_codec", "organize_audio_codec"),
            ("container", "organize_container"),
        ):
            value = org.get(key)
            if value:
                query.append((query_key, str(value)))
    return query


def _emby_redirect_to_duplicate_scan(selected_library_ids: list, year_filter: Optional[dict] = None):
    active_tab = str(request.form.get("tab") or request.args.get("tab") or "duplicates").strip()
    query = _emby_duplicate_scan_query(active_tab, selected_library_ids, year_filter)
    return redirect(f"{url_for('emby_manage')}?{urlencode(query)}")


def _emby_duplicate_scan_key(active_tab: str, selected_library_ids: list, year_filter: Optional[dict], organize_filter: Optional[dict] = None) -> str:
    filt = year_filter if isinstance(year_filter, dict) else {}
    payload = {
        "tab": str(active_tab or "duplicates").strip(),
        "library_ids": [str(v or "").strip() for v in (selected_library_ids or []) if str(v or "").strip()],
        "year_filter": {
            "mode": str(filt.get("mode") or ""),
            "year": _normalize_emby_duplicate_year(filt.get("year")),
            "year_from": _normalize_emby_duplicate_year(filt.get("year_from")),
            "year_to": _normalize_emby_duplicate_year(filt.get("year_to")),
            "exclude_years": _parse_emby_duplicate_excluded_years(filt.get("exclude_years") or filt.get("exclude_years_text")),
        },
        "organize_filter": _normalize_emby_organize_filter(organize_filter) if str(active_tab or "").strip() == "organize" else {},
    }
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _load_emby_duplicate_scan_state() -> dict:
    if not os.path.exists(EMBY_DUPLICATE_SCAN_STATE_FILE):
        return {}
    try:
        with open(EMBY_DUPLICATE_SCAN_STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_emby_duplicate_scan_state(state: dict) -> None:
    try:
        _atomic_write_json(EMBY_DUPLICATE_SCAN_STATE_FILE, state if isinstance(state, dict) else {}, indent=2)
    except Exception:
        pass


def _emby_duplicate_scan_process_alive(pid) -> bool:
    try:
        pid_int = int(pid or 0)
    except Exception:
        return False
    if pid_int <= 0:
        return False
    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def _emby_duplicate_scan_thread_alive_for_state(state: dict) -> bool:
    if not isinstance(state, dict) or state.get("status") != "running":
        return False
    try:
        pid_int = int(state.get("pid") or 0)
    except Exception:
        pid_int = 0
    if pid_int == os.getpid():
        return bool(_EMBY_DUPLICATE_SCAN_THREAD and _EMBY_DUPLICATE_SCAN_THREAD.is_alive())
    if pid_int > 0:
        return _emby_duplicate_scan_process_alive(pid_int)
    try:
        updated_at = float(state.get("updated_at") or state.get("started_at") or 0)
    except Exception:
        updated_at = 0
    return updated_at > 0 and (time.time() - updated_at) < 15 * 60


def _update_emby_duplicate_scan_progress(scan_key: str, message: str, scanned_count: int = 0) -> None:
    if not scan_key:
        return
    with _EMBY_DUPLICATE_SCAN_LOCK:
        state = _load_emby_duplicate_scan_state()
        if str(state.get("key") or "") != scan_key or state.get("status") != "running":
            return
        state["message"] = message
        if scanned_count:
            state["scanned_count"] = int(scanned_count)
        state["updated_at"] = time.time()
        _save_emby_duplicate_scan_state(state)


def _get_matching_emby_duplicate_scan_state(active_tab: str, selected_library_ids: list, year_filter: Optional[dict], organize_filter: Optional[dict] = None) -> dict:
    wanted_key = _emby_duplicate_scan_key(active_tab, selected_library_ids, year_filter, organize_filter)
    with _EMBY_DUPLICATE_SCAN_LOCK:
        state = _load_emby_duplicate_scan_state()
        if (
            str(state.get("key") or "") == wanted_key
            and state.get("status") == "running"
            and not _emby_duplicate_scan_thread_alive_for_state(state)
        ):
            state["status"] = "error"
            state["message"] = "上一次扫描已中断，请重新扫描。"
            state["error"] = "后台扫描进程已不存在"
            state["finished_at"] = time.time()
            state["updated_at"] = time.time()
            _save_emby_duplicate_scan_state(state)
    if str(state.get("key") or "") != wanted_key:
        return {"status": "idle", "matches": False}
    state["matches"] = True
    return state


def _parse_emby_human_size_gb(text) -> float:
    raw = str(text or "").strip().lower()
    match = re.search(r"([0-9.]+)\s*(tb|gb|mb|kb|b)?", raw)
    if not match:
        return 0.0
    try:
        value = float(match.group(1) or 0)
    except Exception:
        value = 0.0
    unit = match.group(2) or "gb"
    if unit == "tb":
        return value * 1024
    if unit == "gb":
        return value
    if unit == "mb":
        return value / 1024
    if unit == "kb":
        return value / 1024 / 1024
    return value / 1024 / 1024 / 1024


def _parse_emby_human_bitrate_mbps(text) -> float:
    raw = str(text or "").strip().lower()
    match = re.search(r"([0-9.]+)\s*(mbps|kbps|bps)?", raw)
    if not match:
        return 0.0
    try:
        value = float(match.group(1) or 0)
    except Exception:
        value = 0.0
    unit = match.group(2) or "mbps"
    if unit == "mbps":
        return value
    if unit == "kbps":
        return value / 1000
    return value / 1000 / 1000


def _parse_emby_resolution_height(text) -> int:
    raw = str(text or "").strip().lower()
    pair = re.search(r"(\d{3,4})\s*x\s*(\d{3,4})", raw)
    if pair:
        try:
            return int(pair.group(2) or 0)
        except Exception:
            return 0
    progressive = re.search(r"(\d{3,4})p", raw)
    if progressive:
        try:
            return int(progressive.group(1) or 0)
        except Exception:
            return 0
    return 0


def _emby_source_matches_organize_filter(source: dict, filt: dict) -> bool:
    filt = _normalize_emby_organize_filter(filt)
    path = str((source or {}).get("path") or "").strip()
    path_lower = path.lower()
    source_rules = [str(value or "").strip().lower() for value in (filt.get("sources") or []) if str(value or "").strip()]
    if source_rules and not any(path_lower.startswith(rule) for rule in source_rules):
        return False

    height = _parse_emby_resolution_height((source or {}).get("resolution"))
    if filt.get("min_height") and (not height or height < int(filt.get("min_height") or 0)):
        return False
    if filt.get("max_height") and (not height or height > int(filt.get("max_height") or 0)):
        return False

    size_gb = _parse_emby_human_size_gb((source or {}).get("size"))
    if filt.get("min_size_gb") and (not size_gb or size_gb < float(filt.get("min_size_gb") or 0)):
        return False
    if filt.get("max_size_gb") and (not size_gb or size_gb > float(filt.get("max_size_gb") or 0)):
        return False

    bitrate_mbps = _parse_emby_human_bitrate_mbps((source or {}).get("bitrate"))
    if filt.get("max_bitrate_mbps") and (not bitrate_mbps or bitrate_mbps > float(filt.get("max_bitrate_mbps") or 0)):
        return False

    video_codec = str((source or {}).get("video_codec") or "").strip().lower()
    audio_codec = str((source or {}).get("audio_codec") or "").strip().lower()
    container = str((source or {}).get("container") or "").strip().lower().lstrip(".")
    if filt.get("video_codec") and str(filt.get("video_codec")).lower() not in video_codec:
        return False
    if filt.get("audio_codec") and str(filt.get("audio_codec")).lower() not in audio_codec:
        return False
    wanted_container = str(filt.get("container") or "").lower().lstrip(".")
    if wanted_container and wanted_container not in container and not path_lower.endswith(f".{wanted_container}"):
        return False

    flags = " ".join(str(value or "") for value in ((source or {}).get("flags") or [])).lower()
    for feature in filt.get("features") or []:
        feature = str(feature or "").strip().lower()
        if feature == "dolby" and "dolby" not in flags:
            return False
        if feature == "not-dolby" and "dolby" in flags:
            return False
        if feature == "hdr" and "hdr" not in flags:
            return False
        if feature == "not-hdr" and "hdr" in flags:
            return False
        if feature == "strm" and ".strm" not in path_lower:
            return False
        if feature == "not-strm" and ".strm" in path_lower:
            return False
    return True


def _filter_emby_items_by_organize_rules(items: list, organize_filter: Optional[dict]) -> list:
    if not _emby_organize_filter_active(organize_filter):
        return items or []
    kept = []
    filt = _normalize_emby_organize_filter(organize_filter)
    for item in items or []:
        if not isinstance(item, dict):
            continue
        source_details = _emby_collapse_strm_proxy_versions(_emby_media_source_details(item))
        if not source_details:
            source_details = [{
                "path": _emby_media_display_path(item),
                "resolution": "",
                "video_codec": "",
                "audio_codec": "",
                "container": str(item.get("Container") or "").strip(),
                "size": _format_bytes_human(item.get("Size")),
                "bitrate": _format_bitrate_human(item.get("Bitrate")),
                "flags": [],
            }]
        if any(_emby_source_matches_organize_filter(source, filt) for source in source_details):
            kept.append(item)
    return kept


def _build_emby_duplicate_scan_result(config: dict, active_tab: str, selected_library_ids: list, duplicate_year_filter: dict, organize_filter: Optional[dict] = None, scan_key: str = "") -> dict:
    drama_cfg = config.get("drama_calendar") or {}
    emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
    base_url = str(emby_cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(emby_cfg.get("api_key") or "").strip()
    if not base_url or not api_key:
        return {"groups": [], "scanned_count": 0, "error": "未配置 Emby 地址或 API Key"}
    user_id, user_err = _emby_resolve_user_id(base_url, api_key, emby_cfg.get("user_id") or "")
    if not user_id:
        return {"groups": [], "scanned_count": 0, "error": user_err or "未能解析 Emby 用户 ID"}
    scan_max_items = _emby_scan_option_int(
        emby_cfg.get("duplicate_scan_max_items"),
        default=0,
        max_value=300000,
        allow_zero=True,
    )
    scan_max_seconds = _emby_scan_option_int(
        emby_cfg.get("duplicate_scan_max_scan_seconds"),
        default=0,
        max_value=3600,
        allow_zero=True,
    )
    enrich_max_items = _emby_scan_option_int(
        emby_cfg.get("duplicate_scan_max_enrich_items"),
        default=0,
        max_value=300000,
        allow_zero=True,
    )
    enrich_timeout_seconds = _emby_scan_option_int(
        emby_cfg.get("duplicate_scan_enrich_timeout_seconds"),
        default=0,
        max_value=3600,
        allow_zero=True,
    )

    emby_libraries, library_error = _emby_fetch_library_items(base_url, api_key, user_id)
    scan_library_ids = selected_library_ids or []
    movie_library_ids = _emby_library_ids_by_type(emby_libraries, scan_library_ids, {"movies", "boxsets"})
    tv_library_ids = _emby_library_ids_by_type(emby_libraries, scan_library_ids, {"tvshows"})
    unknown_library_ids = []
    if scan_library_ids:
        known_ids = set(movie_library_ids) | set(tv_library_ids)
        unknown_library_ids = [lid for lid in scan_library_ids if lid not in known_ids]

    warning_parts = []
    generic_items = []
    tv_episode_items = []
    if movie_library_ids or unknown_library_ids or not scan_library_ids:
        _update_emby_duplicate_scan_progress(scan_key, "正在读取电影/混合媒体库条目...")
        media_items, media_err = _emby_fetch_media_items_for_dedupe(
            base_url,
            api_key,
            user_id,
            movie_library_ids + unknown_library_ids,
            limit_total=scan_max_items,
            max_scan_seconds=scan_max_seconds,
            year_filter=duplicate_year_filter,
        )
        generic_items = [
            item for item in media_items
            if isinstance(item, dict) and str(item.get("Type") or "").strip().lower() in ("movie", "episode")
        ]
        if media_err:
            warning_parts.append(media_err)

    if tv_library_ids:
        _update_emby_duplicate_scan_progress(scan_key, "正在读取剧集媒体库分集...")
        episodes, episode_err = _emby_fetch_media_items_for_dedupe(
            base_url,
            api_key,
            user_id,
            tv_library_ids,
            limit_total=scan_max_items,
            max_scan_seconds=scan_max_seconds,
            # Do not push year filters to Emby for TV episodes. Emby applies
            # Years per episode, which can slice a cross-year season before the
            # local whole-season filter has a chance to keep it together.
            year_filter=None,
        )
        tv_episode_items.extend([
            item for item in episodes
            if isinstance(item, dict) and str(item.get("Type") or "").strip().lower() == "episode"
        ])
        if episode_err:
            warning_parts.append(episode_err)

    candidates_by_id = {}
    for item in generic_items + tv_episode_items:
        item_id = str((item or {}).get("Id") or "").strip()
        if item_id and item_id not in candidates_by_id:
            candidates_by_id[item_id] = item
    candidate_items = _filter_emby_items_by_year(list(candidates_by_id.values()), duplicate_year_filter)
    if active_tab == "organize":
        candidate_items = _filter_emby_items_by_organize_rules(candidate_items, organize_filter)
    scanned_count = len(candidate_items)
    if active_tab == "organize":
        enriched_items = candidate_items
    else:
        enrich_candidates = candidate_items
        if len(candidate_items) > 300:
            inline_version_candidates = [
                item for item in candidate_items
                if _emby_item_has_inline_media_versions(item)
            ]
            if inline_version_candidates:
                skipped_count = len(candidate_items) - len(inline_version_candidates)
                enrich_candidates = inline_version_candidates
                warning_parts.append(
                    f"电视剧大库快筛已跳过 {skipped_count} 个列表中显示为单版本的条目；"
                    "如需深查拆分版本，请选择更小媒体库或年份后重扫"
                )
            else:
                warning_parts.append("当前 Emby 列表接口未返回可用于快筛的多版本信息，已自动回退为完整详情扫描")
        effective_enrich_timeout_seconds = enrich_timeout_seconds
        if effective_enrich_timeout_seconds <= 0 and len(enrich_candidates) > 1000:
            effective_enrich_timeout_seconds = 300
            warning_parts.append("大库详情补全已启用 300 秒保护时间；如需完整深扫，请在设置中调大 duplicate_scan_enrich_timeout_seconds")

        def _publish_enrich_progress(done: int, total: int) -> None:
            _update_emby_duplicate_scan_progress(
                scan_key,
                f"正在补全媒体详情 {done} / {total}（候选 {len(enrich_candidates)} / {len(candidate_items)}）...",
                scanned_count,
            )

        _update_emby_duplicate_scan_progress(
            scan_key,
            f"正在补全 {len(enrich_candidates)} / {len(candidate_items)} 个候选媒体详情...",
            scanned_count,
        )
        enriched_items, detail_err = _emby_enrich_items_with_version_details(
            base_url,
            api_key,
            user_id,
            enrich_candidates,
            max_enrich_items=enrich_max_items,
            max_enrich_seconds=effective_enrich_timeout_seconds,
            progress_cb=_publish_enrich_progress,
        )
        if detail_err:
            warning_parts.append(detail_err)
    _update_emby_duplicate_scan_progress(scan_key, "正在整理扫描结果...", scanned_count)
    duplicate_groups = _build_emby_organize_groups(enriched_items) if active_tab == "organize" else _build_emby_duplicate_groups(enriched_items)
    duplicate_groups = _filter_emby_duplicate_groups_by_year(duplicate_groups, duplicate_year_filter)
    if library_error:
        warning_parts.append(library_error)
    return {
        "groups": duplicate_groups,
        "scanned_count": scanned_count,
        "error": "；".join(warning_parts),
    }


def _run_emby_duplicate_scan_background(config: dict, active_tab: str, selected_library_ids: list, duplicate_year_filter: dict, organize_filter: Optional[dict], scan_key: str) -> None:
    try:
        result = _build_emby_duplicate_scan_result(config, active_tab, selected_library_ids, duplicate_year_filter, organize_filter=organize_filter, scan_key=scan_key)
        status = "success"
        message = f"扫描完成：已扫描 {int(result.get('scanned_count') or 0)} 个条目，找到 {len(result.get('groups') or [])} 组结果。"
        update = {
            "status": status,
            "message": message,
            "groups": result.get("groups") or [],
            "scanned_count": int(result.get("scanned_count") or 0),
            "error": result.get("error") or "",
            "finished_at": time.time(),
            "updated_at": time.time(),
        }
    except Exception as e:
        update = {
            "status": "error",
            "message": f"扫描失败：{type(e).__name__}: {e}",
            "groups": [],
            "scanned_count": 0,
            "error": f"{type(e).__name__}: {e}",
            "finished_at": time.time(),
            "updated_at": time.time(),
        }
    with _EMBY_DUPLICATE_SCAN_LOCK:
        state = _load_emby_duplicate_scan_state()
        if str(state.get("key") or "") != scan_key:
            return
        state.update(update)
        _save_emby_duplicate_scan_state(state)


def _start_emby_duplicate_scan_background(config: dict, active_tab: str, selected_library_ids: list, duplicate_year_filter: dict, organize_filter: Optional[dict] = None) -> bool:
    global _EMBY_DUPLICATE_SCAN_THREAD
    scan_key = _emby_duplicate_scan_key(active_tab, selected_library_ids, duplicate_year_filter, organize_filter)
    now = time.time()
    with _EMBY_DUPLICATE_SCAN_LOCK:
        state = _load_emby_duplicate_scan_state()
        if (
            state.get("status") == "running"
            and str(state.get("key") or "") == scan_key
            and (now - float(state.get("updated_at") or state.get("started_at") or 0)) < 15 * 60
            and _emby_duplicate_scan_thread_alive_for_state(state)
        ):
            return False
        state = {
            "key": scan_key,
            "status": "running",
            "message": "扫描正在后台运行，切换页面不会中断。",
            "pid": os.getpid(),
            "active_tab": active_tab,
            "selected_library_ids": selected_library_ids or [],
            "year_filter": duplicate_year_filter if isinstance(duplicate_year_filter, dict) else {},
            "organize_filter": _normalize_emby_organize_filter(organize_filter) if active_tab == "organize" else {},
            "groups": [],
            "scanned_count": 0,
            "error": "",
            "started_at": now,
            "updated_at": now,
        }
        _save_emby_duplicate_scan_state(state)
        _EMBY_DUPLICATE_SCAN_THREAD = threading.Thread(
            target=_run_emby_duplicate_scan_background,
            args=(copy.deepcopy(config), active_tab, list(selected_library_ids or []), copy.deepcopy(duplicate_year_filter or {}), copy.deepcopy(organize_filter or {}), scan_key),
            daemon=True,
        )
        _EMBY_DUPLICATE_SCAN_THREAD.start()
    return True


def _wants_json_response() -> bool:
    return (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in str(request.headers.get("Accept") or "").lower()
    )


def _emby_delete_selected_versions(config: dict, version_payloads: list) -> tuple[int, list]:
    success_count = 0
    errors = []
    fallback_notes = []

    for raw_payload in version_payloads or []:
        try:
            payload = json.loads(raw_payload)
        except Exception:
            errors.append("版本参数解析失败")
            continue
        if not isinstance(payload, dict):
            errors.append("版本参数格式异常")
            continue
        action = str(payload.get("action") or "").strip()
        item_id = str(payload.get("item_id") or "").strip()
        source_id = str(payload.get("source_id") or "").strip()
        label = str(payload.get("label") or item_id or source_id or "未命名版本").strip()
        ok, err = _delete_emby_version_via_emby(
            config,
            action=action,
            item_id=item_id,
            source_id=source_id,
        )
        if ok:
            success_count += 1
            if err:
                fallback_notes.append(f"{label}: {err}")
        else:
            errors.append(f"{label}: {err}")

    if fallback_notes:
        errors[:0] = fallback_notes[:3]
    return success_count, errors


def _emby_episode_group_meta(item: dict) -> Optional[dict]:
    item_type = str((item or {}).get("Type") or "").strip().lower()
    if item_type != "episode":
        return None
    series_id = str((item or {}).get("SeriesId") or "").strip()
    series_name = str((item or {}).get("SeriesName") or "").strip()
    season = _coerce_season_int((item or {}).get("ParentIndexNumber")) or 0
    if not series_id and not series_name:
        return _emby_episode_group_meta_from_path(item)
    series_key = series_id or _normalize_title_for_match(series_name)
    season_label = f"S{season:02d}" if season > 0 else "未知季"
    title = f"{series_name or '未命名剧集'} {season_label}"
    return {
        "key": f"episode-season:{series_key}:s{season:02d}",
        "title": title,
        "type": "Season",
        "season": season,
        "series_name": series_name,
    }


def _build_emby_duplicate_groups(items: list, max_groups: int = 80) -> list:
    groups_by_key = {}
    all_episode_numbers_by_group = {}
    duplicate_episode_numbers_by_group = {}
    for item in (items or []):
        if not isinstance(item, dict):
            continue
        group_meta = _emby_episode_group_meta(item)
        if not group_meta:
            continue
        episode_num = _coerce_episode_int(item.get("IndexNumber")) or 0
        if episode_num > 0:
            all_episode_numbers_by_group.setdefault(group_meta["key"], set()).add(episode_num)

    for item in (items or []):
        if not isinstance(item, dict):
            continue
        source_details = _emby_collapse_strm_proxy_versions(_emby_media_source_details(item))
        total_versions = len(source_details)
        if total_versions < 2:
            continue
        item_id = str(item.get("Id") or "").strip()
        if not item_id:
            continue
        source_paths = [str(detail.get("path") or "").strip() for detail in source_details if str(detail.get("path") or "").strip()]
        title = _emby_media_version_title(item)
        year = _emby_item_display_year_text(item)
        media_type = str(item.get("Type") or "").strip()
        group_meta = _emby_episode_group_meta(item)
        if group_meta:
            group_key = group_meta["key"]
            episode_num = _coerce_episode_int(item.get("IndexNumber")) or 0
            if episode_num > 0:
                duplicate_episode_numbers_by_group.setdefault(group_key, set()).add(episode_num)
            group = groups_by_key.setdefault(group_key, {
                "key": group_key,
                "title": group_meta["title"],
                "year": year,
                "type": group_meta["type"],
                "count": 0,
                "item_count": 0,
                "items": [],
                "_sort_season": group_meta["season"],
                "_sort_series": group_meta["series_name"],
            })
            if not group.get("year") and year:
                group["year"] = year
        else:
            group_key = item_id
            group = groups_by_key.setdefault(group_key, {
                "key": item_id,
                "title": title,
                "year": year,
                "type": media_type,
                "count": 0,
                "item_count": 0,
                "items": [],
                "_sort_season": 0,
                "_sort_series": title,
            })

        group["items"].append({
            "id": item_id,
            "name": title,
            "year": year,
            "type": media_type,
            "path": source_paths[0] if source_paths else _emby_media_display_path(item),
            "paths": source_paths or _emby_media_source_paths(item),
            "sources": source_details,
            "version_count": total_versions,
            "date_created": str(item.get("DateCreated") or "").strip(),
            "_sort_season": _coerce_season_int(item.get("ParentIndexNumber")) or 0,
            "_sort_episode": _coerce_episode_int(item.get("IndexNumber")) or 0,
        })
        group["count"] = int(group.get("count") or 0) + total_versions
        group["item_count"] = int(group.get("item_count") or 0) + 1

    groups = list(groups_by_key.values())
    for group in groups:
        group_key = str(group.get("key") or "")
        if not group_key:
            continue
        all_numbers = all_episode_numbers_by_group.get(group_key) or set()
        duplicate_numbers = duplicate_episode_numbers_by_group.get(group_key) or set()
        missing_numbers = sorted(num for num in all_numbers if num not in duplicate_numbers)
        if missing_numbers:
            group["single_version_episode_numbers"] = missing_numbers

    for group in groups:
        group["items"].sort(key=lambda row: (
            int(row.get("_sort_season") or 0),
            int(row.get("_sort_episode") or 0),
            str(row.get("name") or ""),
        ))
        for row in group["items"]:
            row.pop("_sort_season", None)
            row.pop("_sort_episode", None)

    def _sort_key(group: dict) -> tuple:
        return (
            str((group or {}).get("title") or ""),
            int((group or {}).get("_sort_season") or 0),
            -int((group or {}).get("count") or 0),
        )

    groups.sort(key=_sort_key)
    for group in groups:
        group.pop("_sort_season", None)
        group.pop("_sort_series", None)
    return groups[:max(1, int(max_groups or 80))]


def _build_emby_organize_groups(items: list, max_groups: int = 1000) -> list:
    groups_by_key = {}

    for item in (items or []):
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("Id") or "").strip()
        if not item_id:
            continue
        source_details = _emby_collapse_strm_proxy_versions(_emby_media_source_details(item))
        if not source_details:
            source_details = [{
                "id": "",
                "name": "默认版本",
                "path": _emby_media_display_path(item),
                "resolution": "",
                "video_codec": "",
                "audio_codec": "",
                "audio_channels": "",
                "container": str(item.get("Container") or "").strip(),
                "size": _format_bytes_human(item.get("Size")),
                "bitrate": _format_bitrate_human(item.get("Bitrate")),
                "flags": [],
                "is_primary": True,
                "action": "item",
                "item_id": item_id,
                "source_id": "",
            }]
        source_paths = [str(detail.get("path") or "").strip() for detail in source_details if str(detail.get("path") or "").strip()]
        title = _emby_media_version_title(item)
        year = _emby_item_display_year_text(item)
        media_type = str(item.get("Type") or "").strip()
        group_meta = _emby_episode_group_meta(item)
        if group_meta:
            group_key = group_meta["key"]
            group = groups_by_key.setdefault(group_key, {
                "key": group_key,
                "title": group_meta["title"],
                "year": year,
                "type": group_meta["type"],
                "count": 0,
                "item_count": 0,
                "items": [],
                "_sort_season": group_meta["season"],
                "_sort_series": group_meta["series_name"],
            })
            if not group.get("year") and year:
                group["year"] = year
        else:
            group_key = item_id
            group = groups_by_key.setdefault(group_key, {
                "key": item_id,
                "title": title,
                "year": year,
                "type": media_type,
                "count": 0,
                "item_count": 0,
                "items": [],
                "_sort_season": 0,
                "_sort_series": title,
            })

        group["items"].append({
            "id": item_id,
            "name": title,
            "year": year,
            "type": media_type,
            "path": source_paths[0] if source_paths else _emby_media_display_path(item),
            "paths": source_paths or _emby_media_source_paths(item),
            "sources": source_details,
            "version_count": max(1, len(source_details)),
            "date_created": str(item.get("DateCreated") or "").strip(),
            "_sort_season": _coerce_season_int(item.get("ParentIndexNumber")) or 0,
            "_sort_episode": _coerce_episode_int(item.get("IndexNumber")) or 0,
        })
        group["count"] = int(group.get("count") or 0) + max(1, len(source_details))
        group["item_count"] = int(group.get("item_count") or 0) + 1

    groups = list(groups_by_key.values())

    for group in groups:
        group["items"].sort(key=lambda row: (
            int(row.get("_sort_season") or 0),
            int(row.get("_sort_episode") or 0),
            str(row.get("name") or ""),
        ))
        for row in group["items"]:
            row.pop("_sort_season", None)
            row.pop("_sort_episode", None)

    def _sort_key(group: dict) -> tuple:
        try:
            year_num = int(str((group or {}).get("year") or "0").strip() or 0)
        except Exception:
            year_num = 0
        return (
            -year_num,
            str((group or {}).get("_sort_series") or (group or {}).get("title") or ""),
            int((group or {}).get("_sort_season") or 0),
            str((group or {}).get("title") or ""),
        )

    groups.sort(key=_sort_key)
    for group in groups:
        group.pop("_sort_season", None)
        group.pop("_sort_series", None)
    return groups[:max(1, int(max_groups or 1000))]


def _emby_gap_cfg_from_form(base: dict) -> dict:
    emby_gap_fill = _normalize_emby_gap_fill_config(base)
    emby_gap_fill["enabled"] = request.form.get("drama_emby_gap_fill_enabled") == "on"
    emby_gap_fill["resource_provider"] = _normalize_emby_gap_fill_config({
        "resource_provider": request.form.get("drama_emby_resource_provider") or "self_service"
    }).get("resource_provider", "self_service")
    emby_gap_fill["base_url"] = (request.form.get("drama_emby_base_url") or "").strip().rstrip("/")
    emby_gap_fill["api_key"] = (request.form.get("drama_emby_api_key") or "").strip()
    emby_gap_fill["user_id"] = (request.form.get("drama_emby_user_id") or "").strip()
    emby_gap_fill["library_ids"] = (request.form.get("drama_emby_library_ids") or "").strip()
    emby_gap_fill["ignore_list"] = (request.form.get("drama_emby_ignore_list") or "").strip()
    emby_gap_fill["duplicate_source_rules"] = _normalize_emby_duplicate_source_rules(
        request.form.get("drama_emby_duplicate_source_rules") or "",
        use_defaults=False,
    )
    emby_gap_fill["notify_user_ids"] = (request.form.get("drama_emby_notify_user_ids") or "").strip()
    emby_gap_fill["only_aired"] = request.form.get("drama_emby_only_aired") == "on"
    emby_gap_fill["strict_missing_markers_only"] = request.form.get("drama_emby_strict_missing_markers_only") == "on"
    try:
        max_series_raw = (request.form.get("drama_emby_max_series") or "").strip()
        emby_gap_fill["max_series"] = max(0, int(max_series_raw)) if max_series_raw else 0
    except Exception:
        emby_gap_fill["max_series"] = 0
    try:
        emby_gap_fill["max_missing_requests"] = max(
            1,
            min(20, int((request.form.get("drama_emby_max_missing_requests") or "3").strip() or 3)),
        )
    except Exception:
        emby_gap_fill["max_missing_requests"] = 3
    try:
        emby_gap_fill["request_cooldown_hours"] = max(
            0,
            min(24 * 30, int((request.form.get("drama_emby_request_cooldown_hours") or "24").strip() or 24)),
        )
    except Exception:
        emby_gap_fill["request_cooldown_hours"] = 24
    try:
        emby_gap_fill["series_workers"] = max(
            1,
            min(12, int((request.form.get("drama_emby_series_workers") or "6").strip() or 6)),
        )
    except Exception:
        emby_gap_fill["series_workers"] = 6
    for form_key, cfg_key, max_value in (
        ("drama_emby_duplicate_scan_max_items", "duplicate_scan_max_items", 300000),
        ("drama_emby_duplicate_scan_max_scan_seconds", "duplicate_scan_max_scan_seconds", 3600),
        ("drama_emby_duplicate_scan_max_enrich_items", "duplicate_scan_max_enrich_items", 300000),
        ("drama_emby_duplicate_scan_enrich_timeout_seconds", "duplicate_scan_enrich_timeout_seconds", 3600),
    ):
        try:
            raw_value = (request.form.get(form_key) or "").strip()
            value = int(raw_value) if raw_value else 0
        except Exception:
            value = 0
        emby_gap_fill[cfg_key] = max(0, min(max_value, value))
    try:
        emby_gap_fill["auto_sync_interval_minutes"] = max(
            1,
            min(24 * 60, int((request.form.get("drama_emby_auto_sync_interval_minutes") or "360").strip() or 360)),
        )
    except Exception:
        emby_gap_fill["auto_sync_interval_minutes"] = 360
    emby_cron_expr = (request.form.get("drama_emby_auto_sync_cron_expr") or "").strip()
    if emby_cron_expr and not _cron_expr_valid(emby_cron_expr):
        flash("Emby 补缺 Cron 表达式无效，已自动改为按分钟间隔执行。", "warning")
        emby_cron_expr = ""
    emby_gap_fill["auto_sync_cron_expr"] = emby_cron_expr
    return emby_gap_fill


def _format_emby_ticks(value) -> str:
    try:
        seconds = int(float(value or 0) / 10_000_000)
    except Exception:
        seconds = 0
    if seconds <= 0:
        return ""
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _build_emby_playback_stats(sessions_payload) -> dict:
    sessions = sessions_payload if isinstance(sessions_payload, list) else []
    rows = []
    active_count = 0
    paused_count = 0
    transcoding_count = 0
    users = set()
    devices = set()

    for session in sessions:
        if not isinstance(session, dict):
            continue
        item = session.get("NowPlayingItem")
        if not isinstance(item, dict):
            continue
        play_state = session.get("PlayState") if isinstance(session.get("PlayState"), dict) else {}
        transcoding_info = session.get("TranscodingInfo") if isinstance(session.get("TranscodingInfo"), dict) else {}
        user_name = str(session.get("UserName") or "").strip() or "-"
        device_name = str(session.get("DeviceName") or "").strip()
        client = str(session.get("Client") or "").strip()
        device_label = " / ".join([part for part in (client, device_name) if part]) or "-"
        is_paused = bool(play_state.get("IsPaused"))
        is_transcoding = bool(transcoding_info)
        runtime_ticks = item.get("RunTimeTicks") or 0
        position_ticks = play_state.get("PositionTicks") or 0
        try:
            progress = int(round((float(position_ticks or 0) / float(runtime_ticks or 1)) * 100))
        except Exception:
            progress = 0
        progress = max(0, min(100, progress))
        active_count += 1
        if is_paused:
            paused_count += 1
        if is_transcoding:
            transcoding_count += 1
        users.add(user_name)
        devices.add(device_label)
        media_type = str(item.get("Type") or "").strip()
        series_name = str(item.get("SeriesName") or "").strip()
        name = str(item.get("Name") or "").strip() or "-"
        if series_name and media_type.lower() == "episode":
            title = f"{series_name} · {name}"
        else:
            title = name
        rows.append({
            "user": user_name,
            "device": device_label,
            "title": title,
            "type": media_type or "-",
            "year": str(item.get("ProductionYear") or "").strip(),
            "status": "暂停" if is_paused else "播放中",
            "method": str(transcoding_info.get("PlayMethod") or ("转码" if is_transcoding else "直放")).strip(),
            "video": str(transcoding_info.get("VideoCodec") or "").strip(),
            "audio": str(transcoding_info.get("AudioCodec") or "").strip(),
            "bitrate": _format_bitrate_human(transcoding_info.get("Bitrate")),
            "position": _format_emby_ticks(position_ticks),
            "runtime": _format_emby_ticks(runtime_ticks),
            "progress": progress,
            "last_activity": str(session.get("LastActivityDate") or "").strip(),
        })

    rows.sort(key=lambda row: (row.get("user") or "", row.get("title") or ""))
    return {
        "sessions": rows,
        "active_count": active_count,
        "paused_count": paused_count,
        "playing_count": max(0, active_count - paused_count),
        "transcoding_count": transcoding_count,
        "user_count": len([u for u in users if u and u != "-"]),
        "device_count": len([d for d in devices if d and d != "-"]),
    }


def _as_int(value) -> int:
    try:
        return int(float(value or 0))
    except Exception:
        return 0


def _as_float(value) -> float:
    try:
        return float(value or 0)
    except Exception:
        return 0.0


def _emby_reporting_row_value(row: dict, *keys, default=0):
    if not isinstance(row, dict):
        return default
    lowered = {str(k).lower(): v for k, v in row.items()}
    for key in keys:
        if key in row:
            return row.get(key)
        value = lowered.get(str(key).lower())
        if value is not None:
            return value
    return default


def _emby_reporting_usage_series(payload, days: int, *, value_divisor: float = 1.0) -> list:
    today = datetime.datetime.now().date()
    start = today - datetime.timedelta(days=max(1, int(days or 30)) - 1)
    totals = {}
    for idx in range(max(1, int(days or 30))):
        current = start + datetime.timedelta(days=idx)
        totals[current.isoformat()] = 0.0
    if isinstance(payload, list):
        for row in payload:
            if not isinstance(row, dict):
                continue
            if str(row.get("user_name") or "").strip().lower() == "labels_user":
                continue
            usage = row.get("user_usage")
            if not isinstance(usage, dict):
                continue
            for date_key, raw_value in usage.items():
                date_text = str(date_key or "")[:10]
                if date_text in totals:
                    totals[date_text] += _as_float(raw_value) / max(1.0, float(value_divisor or 1.0))
    return [{"date": date_key, "value": value} for date_key, value in totals.items()]


def _emby_reporting_prepare_trend(count_payload, time_payload, days: int) -> list:
    count_rows = _emby_reporting_usage_series(count_payload, days)
    time_rows = _emby_reporting_usage_series(time_payload, days, value_divisor=3600.0)
    count_by_date = {row["date"]: row["value"] for row in count_rows}
    time_by_date = {row["date"]: row["value"] for row in time_rows}
    dates = sorted(set(count_by_date) | set(time_by_date))
    max_count = max([count_by_date.get(date_key, 0) for date_key in dates] or [1])
    max_time = max([time_by_date.get(date_key, 0) for date_key in dates] or [1])
    max_count = max(max_count, 1)
    max_time = max(max_time, 1)
    total = max(len(dates) - 1, 1)
    trend = []
    for idx, date_key in enumerate(dates):
        count_value = count_by_date.get(date_key, 0)
        time_value = time_by_date.get(date_key, 0)
        trend.append({
            "date": date_key,
            "label": date_key[5:],
            "count": int(round(count_value)),
            "time_hours": round(time_value, 1),
            "count_height": max(2, round((count_value / max_count) * 100, 2)) if count_value else 0,
            "time_x": round((idx / total) * 100, 2),
            "time_y": round(96 - ((time_value / max_time) * 88), 2),
        })
    return trend


def _emby_reporting_top_rows(payload, *, label_keys=("label", "name"), limit: int = 10, kind: str = "") -> list:
    rows = []
    if isinstance(payload, list):
        for row in payload:
            if not isinstance(row, dict):
                continue
            label = ""
            for key in label_keys:
                label = str(_emby_reporting_row_value(row, key, default="") or "").strip()
                if label:
                    break
            if not label:
                label = "unknown"
            count = _as_int(_emby_reporting_row_value(row, "count", "play_count", "PlayCount", default=0))
            seconds = _as_float(_emby_reporting_row_value(row, "time", "total_duarion", "total_duration", "Seconds", default=0))
            rows.append({
                "label": label,
                "count": count,
                "time_hours": round(seconds / 3600.0, 1),
                "kind": kind,
            })
    rows.sort(key=lambda item: (item.get("time_hours") or 0, item.get("count") or 0), reverse=True)
    rows = rows[:max(1, int(limit or 10))]
    max_value = max([row.get("time_hours") or row.get("count") or 0 for row in rows] or [1])
    max_value = max(max_value, 1)
    for row in rows:
        value = row.get("time_hours") or row.get("count") or 0
        row["width"] = max(2, round((value / max_value) * 100, 2)) if value else 0
    return rows


def _build_emby_reporting_stats(base_url: str, api_key: str, *, days: int = 30) -> dict:
    cache_key = None
    stats = {
        "available": False,
        "error": "",
        "days": max(1, int(days or 30)),
        "summary": {
            "play_count": 0,
            "total_hours": 0.0,
            "active_users": 0,
            "content_count": 0,
        },
        "trend": [],
        "user_top": [],
        "media_top": [],
    }
    if not base_url or not api_key:
        return stats
    cache_key = (
        "emby-reporting-stats",
        str(base_url or "").strip().rstrip("/"),
        _emby_cache_token_sig(api_key),
        stats["days"],
    )
    cached_stats = _emby_ttl_cache_get(cache_key, 90)
    if isinstance(cached_stats, dict):
        return cached_stats

    params = {"days": stats["days"], "filter": "Movie,Episode"}
    report_requests = {
        "count": ("/user_usage_stats/PlayActivity", {**params, "data_type": "count"}),
        "time": ("/user_usage_stats/PlayActivity", {**params, "data_type": "time"}),
        "users": ("/user_usage_stats/UserId/BreakdownReport", {"days": stats["days"]}),
        "movies": ("/user_usage_stats/MoviesReport", {"days": stats["days"]}),
        "tv": ("/user_usage_stats/TvShowsReport", {"days": stats["days"]}),
    }
    report_results = {}
    with ThreadPoolExecutor(max_workers=min(5, len(report_requests))) as executor:
        future_map = {
            executor.submit(
                _emby_request_json_cached,
                base_url,
                api_key,
                path,
                params=request_params,
                timeout=20,
                ttl_seconds=90,
            ): name
            for name, (path, request_params) in report_requests.items()
        }
        for future in as_completed(future_map):
            name = future_map[future]
            try:
                report_results[name] = future.result()
            except Exception as e:
                report_results[name] = (False, None, f"{type(e).__name__}: {e}")

    ok_count, count_payload, count_err = report_results.get("count", (False, None, "Playback Reporting 插件不可用"))
    if not ok_count:
        stats["error"] = count_err or "Playback Reporting 插件不可用"
        _emby_ttl_cache_set(cache_key, stats)
        return stats
    ok_time, time_payload, _ = report_results.get("time", (False, [], ""))
    ok_users, users_payload, _ = report_results.get("users", (False, [], ""))
    ok_movies, movies_payload, _ = report_results.get("movies", (False, [], ""))
    ok_tv, tv_payload, _ = report_results.get("tv", (False, [], ""))

    count_series = _emby_reporting_usage_series(count_payload, stats["days"])
    time_series = _emby_reporting_usage_series(time_payload if ok_time else [], stats["days"], value_divisor=3600.0)
    play_count = sum(int(round(row.get("value") or 0)) for row in count_series)
    total_hours = sum(_as_float(row.get("value")) for row in time_series)
    user_top = _emby_reporting_top_rows(users_payload if ok_users else [], limit=10)
    movie_top = _emby_reporting_top_rows(movies_payload if ok_movies else [], label_keys=("name", "label"), limit=20, kind="电影")
    tv_top = _emby_reporting_top_rows(tv_payload if ok_tv else [], label_keys=("name", "label"), limit=20, kind="剧集")
    media_top = sorted(movie_top + tv_top, key=lambda item: (item.get("count") or 0, item.get("time_hours") or 0), reverse=True)[:20]
    max_media = max([row.get("count") or 0 for row in media_top] or [1])
    for row in media_top:
        row["width"] = max(2, round(((row.get("count") or 0) / max(1, max_media)) * 100, 2)) if row.get("count") else 0

    stats.update({
        "available": True,
        "trend": _emby_reporting_prepare_trend(count_payload, time_payload if ok_time else [], stats["days"]),
        "user_top": user_top,
        "media_top": media_top,
        "summary": {
            "play_count": play_count,
            "total_hours": round(total_hours, 1),
            "active_users": len(user_top),
            "content_count": len(media_top),
        },
    })
    _emby_ttl_cache_set(cache_key, stats)
    return stats


def _emby_reporting_days_from_request() -> int:
    raw = str(request.args.get("days") or "30").strip().lower()
    if raw in ("year", "365", "all", "全年"):
        return 365
    try:
        days = int(raw)
    except Exception:
        days = 30
    if days not in (7, 30, 90, 365):
        days = 30
    return days


def _build_emby_manage_context(config: dict, *, scan_duplicates: bool = False, active_tab: str = "dashboard") -> dict:
    drama_cfg = config.get("drama_calendar") or {}
    emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
    base_url = str(emby_cfg.get("base_url") or "").strip().rstrip("/")
    api_key = str(emby_cfg.get("api_key") or "").strip()
    library_ids = _parse_emby_library_ids(emby_cfg.get("library_ids"))
    selected_duplicate_library_ids = _parse_emby_library_ids(request.args.getlist("library_id"))
    duplicate_year_filter = _emby_duplicate_year_filter_from_request_args()
    organize_filter = _emby_organize_filter_from_request_args()
    active_tab = active_tab if active_tab in ("dashboard", "playback", "duplicates", "organize", "settings") else "dashboard"
    if (not scan_duplicates) and active_tab in ("duplicates", "organize"):
        with _EMBY_DUPLICATE_SCAN_LOCK:
            latest_duplicate_scan_state = _load_emby_duplicate_scan_state()
        latest_status = str(latest_duplicate_scan_state.get("status") or "")
        try:
            latest_updated_at = float(latest_duplicate_scan_state.get("updated_at") or latest_duplicate_scan_state.get("started_at") or 0)
        except Exception:
            latest_updated_at = 0
        if (
            latest_status == "running"
            and str(latest_duplicate_scan_state.get("active_tab") or "") == active_tab
            and (time.time() - latest_updated_at) < 15 * 60
            and _emby_duplicate_scan_thread_alive_for_state(latest_duplicate_scan_state)
        ):
            scan_duplicates = True
            selected_duplicate_library_ids = _parse_emby_library_ids(latest_duplicate_scan_state.get("selected_library_ids") or [])
            latest_year_filter = latest_duplicate_scan_state.get("year_filter")
            if isinstance(latest_year_filter, dict):
                duplicate_year_filter = latest_year_filter
            latest_organize_filter = latest_duplicate_scan_state.get("organize_filter")
            if isinstance(latest_organize_filter, dict):
                organize_filter = _normalize_emby_organize_filter(latest_organize_filter)
    needs_user = active_tab in ("dashboard", "duplicates", "organize") or bool(scan_duplicates)
    needs_libraries = active_tab in ("dashboard", "duplicates", "organize") or bool(scan_duplicates)
    needs_dashboard = active_tab == "dashboard"
    needs_playback = active_tab in ("dashboard", "playback")
    needs_reporting = active_tab == "playback"
    user_id = ""
    user_err = ""
    if needs_user:
        user_id, user_err = _emby_resolve_user_id(base_url, api_key, emby_cfg.get("user_id") or "")
    connection_error = user_err if (base_url and api_key and needs_user and not user_id) else ""

    system_info = {}
    users = []
    emby_libraries = []
    library_error = ""
    item_counts = {}
    duplicate_groups = []
    duplicate_scan_error = ""
    duplicate_scan_state = {"status": "idle", "matches": False}
    scanned_count = 0
    playback_stats = _build_emby_playback_stats([])
    playback_error = ""
    reporting_days = _emby_reporting_days_from_request()
    reporting_stats = _build_emby_reporting_stats("", "", days=reporting_days)

    if base_url and api_key:
        if needs_dashboard:
            ok, payload, err = _emby_request_json_cached(base_url, api_key, "/System/Info", timeout=15, ttl_seconds=60)
            if ok and isinstance(payload, dict):
                system_info = payload
            elif not connection_error:
                connection_error = err

            ok, payload, err = _emby_request_json_cached(
                base_url,
                api_key,
                "/Users/Query",
                params={"Limit": "100"},
                timeout=15,
                ttl_seconds=60,
            )
            if ok and isinstance(payload, dict) and isinstance(payload.get("Items"), list):
                users = payload.get("Items") or []

        if needs_playback:
            ok, payload, err = _emby_request_json_cached(base_url, api_key, "/Sessions", timeout=15, ttl_seconds=5)
            if ok and isinstance(payload, list):
                playback_stats = _build_emby_playback_stats(payload)
            elif err:
                playback_error = err

        if needs_reporting:
            reporting_stats = _build_emby_reporting_stats(base_url, api_key, days=reporting_days)

        if user_id and needs_libraries:
            emby_libraries, library_error = _emby_fetch_library_items(base_url, api_key, user_id)
            if needs_dashboard:
                ok, payload, _ = _emby_request_json_cached(
                    base_url,
                    api_key,
                    "/Items/Counts",
                    params={"UserId": user_id},
                    timeout=15,
                    ttl_seconds=60,
                )
                if ok and isinstance(payload, dict):
                    item_counts = payload

            if scan_duplicates:
                duplicate_scan_state = _get_matching_emby_duplicate_scan_state(
                    active_tab,
                    selected_duplicate_library_ids,
                    duplicate_year_filter,
                    organize_filter,
                )
                if duplicate_scan_state.get("status") == "success":
                    duplicate_groups = duplicate_scan_state.get("groups") if isinstance(duplicate_scan_state.get("groups"), list) else []
                    scanned_count = int(duplicate_scan_state.get("scanned_count") or 0)
                    duplicate_scan_error = str(duplicate_scan_state.get("error") or "")
                elif duplicate_scan_state.get("status") == "error":
                    duplicate_scan_error = str(duplicate_scan_state.get("error") or duplicate_scan_state.get("message") or "扫描失败")
                elif duplicate_scan_state.get("status") == "running":
                    duplicate_scan_error = ""

    scheduler_state = get_emby_gap_fill_scheduler_state()
    missing_items = scheduler_state.get("last_missing_items") if isinstance(scheduler_state.get("last_missing_items"), list) else []
    submitted_items = scheduler_state.get("last_submitted_items") if isinstance(scheduler_state.get("last_submitted_items"), list) else []
    emby_summary = scheduler_state.get("last_summary") if isinstance(scheduler_state.get("last_summary"), dict) else {}
    duplicate_scan_query = _emby_duplicate_scan_query(active_tab, selected_duplicate_library_ids, duplicate_year_filter, organize_filter)
    return {
        "emby_cfg": emby_cfg,
        "base_url": base_url,
        "has_api_key": bool(api_key),
        "user_id": user_id,
        "configured_library_ids": library_ids,
        "emby_libraries": emby_libraries,
        "library_error": library_error,
        "selected_duplicate_library_ids": selected_duplicate_library_ids,
        "selected_duplicate_year": duplicate_year_filter.get("year") or "",
        "duplicate_year_filter": duplicate_year_filter,
        "organize_filter": organize_filter,
        "duplicate_year_filter_label": _emby_duplicate_year_filter_label(duplicate_year_filter),
        "duplicate_year_options": _emby_duplicate_year_options(duplicate_year_filter.get("year") or "", duplicate_groups),
        "connection_error": connection_error,
        "system_info": system_info,
        "users": users,
        "item_counts": item_counts,
        "playback_stats": playback_stats,
        "playback_error": playback_error,
        "reporting_stats": reporting_stats,
        "reporting_days": reporting_days,
        "scheduler_state": scheduler_state,
        "emby_summary": emby_summary,
        "missing_items": missing_items,
        "submitted_items": submitted_items,
        "duplicate_groups": duplicate_groups,
        "duplicate_scan_error": duplicate_scan_error,
        "duplicate_scan_state": duplicate_scan_state,
        "duplicate_scan_status_url": f"{url_for('emby_scan_status')}?{urlencode(duplicate_scan_query)}",
        "duplicate_scanned_count": scanned_count,
        "scan_duplicates": scan_duplicates,
        "delete_auth_configured": bool(emby_cfg.get("delete_access_token")),
        "delete_user_name": emby_cfg.get("delete_user_name") or emby_cfg.get("delete_user_id") or "",
        "duplicate_source_rules": emby_cfg.get("duplicate_source_rules") or [],
        "duplicate_source_rules_text": _emby_duplicate_source_rules_text(emby_cfg.get("duplicate_source_rules")),
    }


def _emby_fetch_series_items(
    base_url: str,
    api_key: str,
    user_id: str,
    library_ids: list,
    max_series: int,
    progress_cb=None,
) -> Tuple[list, str]:
    series_items = []
    seen_ids = set()
    errors = []
    fetch_started_at = time.time()
    max_fetch_seconds = 300
    max_pages_per_parent = 300
    try:
        max_series_val = int(max_series or 0)
    except Exception:
        max_series_val = 0
    unlimited = max_series_val <= 0
    remain = max(0, max_series_val)
    page_size = 200
    parent_ids = [str(v or "").strip() for v in (library_ids or []) if str(v or "").strip()]
    if not parent_ids:
        parent_ids = [""]

    user_path = f"/Users/{quote(str(user_id or '').strip(), safe='')}/Items"
    for parent_id in parent_ids:
        if not unlimited and remain <= 0:
            break
        start_index = 0
        page_guard = 0
        no_new_pages = 0
        repeat_page_count = 0
        last_page_signature = None
        parent_label = f"库 {parent_id}" if parent_id else "全部库"
        while True:
            if not unlimited and remain <= 0:
                break
            if (time.time() - fetch_started_at) > max_fetch_seconds:
                errors.append(f"{parent_label}: 查询超时（>{max_fetch_seconds}s），已提前停止")
                break
            limit = page_size if unlimited else max(1, min(page_size, remain))
            params = {
                "Recursive": "true",
                "IncludeItemTypes": "Series",
                "Fields": "ProductionYear,Status,PremiereDate,ProviderIds",
                "SortBy": "SortName",
                "SortOrder": "Ascending",
                "Limit": str(limit),
                "StartIndex": str(start_index),
            }
            if parent_id:
                params["ParentId"] = parent_id

            ok, payload, err = _emby_request_json(base_url, api_key, user_path, params=params, timeout=25)
            if not ok or not isinstance(payload, dict):
                errors.append(f"{parent_label}: {err or '查询失败'}")
                break

            items = payload.get("Items")
            if not isinstance(items, list):
                errors.append("剧集列表格式异常")
                break
            if not items:
                break

            new_added = 0
            for item in items:
                if not isinstance(item, dict):
                    continue
                sid = str(item.get("Id") or "").strip()
                if not sid or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                series_items.append(item)
                new_added += 1
                if not unlimited:
                    remain -= 1
                    if remain <= 0:
                        break

            if not unlimited and remain <= 0:
                break

            page_items = len(items)
            first_sid = str((items[0] or {}).get("Id") or "") if items else ""
            last_sid = str((items[-1] or {}).get("Id") or "") if items else ""
            page_signature = (page_items, first_sid, last_sid)
            if page_signature == last_page_signature:
                repeat_page_count += 1
            else:
                repeat_page_count = 0
            last_page_signature = page_signature

            if new_added <= 0:
                no_new_pages += 1
            else:
                no_new_pages = 0

            if progress_cb:
                try:
                    progress_cb({
                        "parent_id": parent_id,
                        "parent_label": parent_label,
                        "pages": page_guard + 1,
                        "collected": len(series_items),
                        "new_added": new_added,
                        "start_index": start_index,
                    })
                except Exception:
                    pass

            if repeat_page_count >= 2:
                errors.append(f"{parent_label}: 分页结果重复，疑似接口未翻页，已提前停止")
                break
            if no_new_pages >= 3:
                errors.append(f"{parent_label}: 连续分页无新增剧集，已提前停止")
                break

            start_index += page_items
            total = payload.get("TotalRecordCount")
            if isinstance(total, int) and total >= 0:
                if start_index >= total:
                    break
            else:
                if page_items < limit:
                    break

            page_guard += 1
            if page_guard >= max_pages_per_parent:
                errors.append(f"{parent_label}: 分页次数过多（>{max_pages_per_parent}），已提前停止")
                break

    if errors and not series_items:
        return [], " | ".join(errors[:3])
    return series_items, ""


def _emby_fetch_episode_items(
    base_url: str,
    api_key: str,
    user_id: str,
    series_id: str,
    *,
    is_missing: Optional[bool] = None,
) -> Tuple[list, str]:
    sid = str(series_id or "").strip()
    if not sid:
        return [], "缺少 series_id"
    params_base = {
        "UserId": str(user_id or "").strip(),
        "Fields": "PremiereDate,ParentIndexNumber,IndexNumber,LocationType,IsMissing,Name,SeriesName,Path",
    }
    if is_missing is True:
        params_base["IsMissing"] = "true"
    elif is_missing is False:
        params_base["IsMissing"] = "false"
    path = f"/Shows/{quote(sid, safe='')}/Episodes"
    page_size = 1000
    max_pages = 60
    all_items = []
    seen_ids = set()
    start_index = 0
    repeat_page_count = 0
    no_new_pages = 0
    last_page_signature = None

    for _ in range(max_pages):
        params = dict(params_base)
        params["Limit"] = str(page_size)
        params["StartIndex"] = str(start_index)
        ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=25)
        if not ok or not isinstance(payload, dict):
            if not all_items:
                return [], err or "查询缺失剧集失败"
            break
        items = payload.get("Items")
        if not isinstance(items, list):
            if not all_items:
                return [], "Emby 剧集响应格式异常"
            break
        if not items:
            break

        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("Id") or "").strip()
            if item_id:
                if item_id in seen_ids:
                    continue
                seen_ids.add(item_id)
            all_items.append(item)
            added += 1

        page_items = len(items)
        first_id = str((items[0] or {}).get("Id") or "") if items else ""
        last_id = str((items[-1] or {}).get("Id") or "") if items else ""
        page_signature = (page_items, first_id, last_id)
        if page_signature == last_page_signature:
            repeat_page_count += 1
        else:
            repeat_page_count = 0
        last_page_signature = page_signature

        if added <= 0:
            no_new_pages += 1
        else:
            no_new_pages = 0

        if repeat_page_count >= 1 or no_new_pages >= 2:
            break

        start_index += page_items
        total = payload.get("TotalRecordCount")
        if isinstance(total, int) and total >= 0:
            if start_index >= total:
                break
        elif page_items < page_size:
            break

    return all_items, ""


def _emby_fetch_missing_episode_items(
    base_url: str,
    api_key: str,
    user_id: str,
    series_id: str,
) -> Tuple[list, str]:
    return _emby_fetch_episode_items(
        base_url=base_url,
        api_key=api_key,
        user_id=user_id,
        series_id=series_id,
        is_missing=True,
    )


def _emby_fetch_missing_episode_items_bulk(
    base_url: str,
    api_key: str,
    user_id: str,
    library_ids: list,
    progress_cb=None,
) -> Tuple[dict, str]:
    uid = str(user_id or "").strip()
    if not uid:
        return {}, "Emby 用户为空"

    parent_ids = [str(v or "").strip() for v in (library_ids or []) if str(v or "").strip()]
    if not parent_ids:
        parent_ids = [""]

    max_fetch_seconds = 300
    max_pages_per_parent = 300
    page_size = 1000

    def _has_missing_marker(item: dict) -> bool:
        if not isinstance(item, dict):
            return False
        location_type = str(item.get("LocationType") or "").strip().lower()
        return item.get("IsMissing") is True or location_type in ("virtual", "missing")

    def _fetch_variant(path: str, *, include_user_id: bool, variant_label: str) -> Tuple[dict, list]:
        grouped = {}
        seen_keys = set()
        errors = []
        fetch_started_at = time.time()
        for parent_id in parent_ids:
            start_index = 0
            page_guard = 0
            no_new_pages = 0
            repeat_page_count = 0
            last_page_signature = None
            raw_parent_label = f"库 {parent_id}" if parent_id else "全部库"
            parent_label = f"{variant_label}/{raw_parent_label}"

            while True:
                if (time.time() - fetch_started_at) > max_fetch_seconds:
                    errors.append(f"{parent_label}: 批量查漏超时（>{max_fetch_seconds}s），已提前停止")
                    break

                params = {
                    "Recursive": "true",
                    "IncludeItemTypes": "Episode",
                    "IsMissing": "true",
                    "Fields": "PremiereDate,ParentIndexNumber,IndexNumber,LocationType,IsMissing,Name,SeriesName,SeriesId,Path",
                    "Limit": str(page_size),
                    "StartIndex": str(start_index),
                }
                if include_user_id:
                    params["UserId"] = uid
                if parent_id:
                    params["ParentId"] = parent_id

                ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=25)
                if not ok or not isinstance(payload, dict):
                    errors.append(f"{parent_label}: {err or '批量查漏失败'}")
                    break

                items = payload.get("Items")
                if not isinstance(items, list):
                    errors.append(f"{parent_label}: Emby 批量查漏响应格式异常")
                    break
                if not items:
                    break

                added = 0
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if not _has_missing_marker(item):
                        # Some Emby/Jellyfin versions ignore IsMissing=true on the
                        # global Items endpoint. Ignore non-marked rows so a full
                        # episode list does not create false gaps.
                        continue
                    sid = str(item.get("SeriesId") or "").strip()
                    if not sid:
                        continue
                    item_id = str(item.get("Id") or "").strip()
                    dedupe_key = (
                        item_id
                        or sid,
                        _coerce_season_int(item.get("ParentIndexNumber")) or 0,
                        _coerce_episode_int(item.get("IndexNumber")) or 0,
                        str(item.get("Name") or "").strip(),
                    )
                    if dedupe_key in seen_keys:
                        continue
                    seen_keys.add(dedupe_key)
                    grouped.setdefault(sid, []).append(item)
                    added += 1

                page_items = len(items)
                first_id = str((items[0] or {}).get("Id") or "") if items else ""
                last_id = str((items[-1] or {}).get("Id") or "") if items else ""
                page_signature = (page_items, first_id, last_id)
                if page_signature == last_page_signature:
                    repeat_page_count += 1
                else:
                    repeat_page_count = 0
                last_page_signature = page_signature

                if added <= 0:
                    no_new_pages += 1
                else:
                    no_new_pages = 0

                if progress_cb:
                    try:
                        progress_cb({
                            "parent_id": parent_id,
                            "parent_label": parent_label,
                            "pages": page_guard + 1,
                            "collected": sum(len(v) for v in grouped.values()),
                            "start_index": start_index,
                        })
                    except Exception:
                        pass

                if repeat_page_count >= 2:
                    errors.append(f"{parent_label}: 批量查漏分页结果重复，已提前停止")
                    break
                if no_new_pages >= 3:
                    break

                start_index += page_items
                total = payload.get("TotalRecordCount")
                if isinstance(total, int) and total >= 0:
                    if start_index >= total:
                        break
                elif page_items < page_size:
                    break

                page_guard += 1
                if page_guard >= max_pages_per_parent:
                    errors.append(f"{parent_label}: 批量查漏分页次数过多（>{max_pages_per_parent}），已提前停止")
                    break
        return grouped, errors

    variants = [
        (f"/Users/{quote(uid, safe='')}/Items", False, "用户库"),
        ("/Items", True, "全库"),
    ]
    variant_errors = []
    for path, include_user_id, variant_label in variants:
        grouped, errors = _fetch_variant(path, include_user_id=include_user_id, variant_label=variant_label)
        if grouped and not errors:
            return grouped, ""
        if grouped and errors:
            variant_errors.extend(errors)
            continue
        if errors:
            variant_errors.extend(errors)

    if variant_errors:
        detail = " | ".join(variant_errors[:3])
        return {}, f"批量查漏未拿到可靠缺集结果，回退逐剧扫描: {detail}"
    return {}, "批量查漏未返回缺失条目，回退逐剧扫描"


def _emby_fetch_season_items(
    base_url: str,
    api_key: str,
    user_id: str,
    series_id: str,
) -> Tuple[list, str]:
    sid = str(series_id or "").strip()
    if not sid:
        return [], "缺少 series_id"
    params = {
        "UserId": str(user_id or "").strip(),
        "Fields": "PremiereDate,IndexNumber,ParentIndexNumber,LocationType,IsMissing,Name,SeriesName,Path,ChildCount,RecursiveItemCount",
        "Limit": "300",
    }
    path = f"/Shows/{quote(sid, safe='')}/Seasons"
    ok, payload, err = _emby_request_json(base_url, api_key, path, params=params, timeout=25)
    if not ok or not isinstance(payload, dict):
        return [], err or "查询季度列表失败"
    items = payload.get("Items")
    if not isinstance(items, list):
        return [], "Emby 季度响应格式异常"
    return items, ""


def _run_emby_gap_fill_once(config: dict, trigger: str = "manual", *, preview_only: bool = False) -> dict:
    now_ts = time.time()
    now_str = _format_scheduler_ts(now_ts)
    trigger_label = str(trigger or "manual").strip().lower() or "manual"
    run_mode = "preview" if preview_only else "apply"
    drama_cfg = config.get("drama_calendar") if isinstance(config, dict) else {}
    if not isinstance(drama_cfg, dict):
        drama_cfg = {}
    emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
    runtime = _get_self_service_runtime(config if isinstance(config, dict) else {})
    configured_resource_provider = str(emby_cfg.get("resource_provider") or "self_service").strip().lower()
    effective_resource_provider = (
        runtime.get("resource_provider") or "hdhive"
        if configured_resource_provider == "self_service"
        else configured_resource_provider
    )
    effective_resource_provider = _normalize_self_service_resource_provider(effective_resource_provider)
    wants_hdhive_provider = effective_resource_provider in ("hdhive", "all")
    wants_pansou_provider = effective_resource_provider in ("pansou", "all")

    result = {
        "ok": False,
        "status": "error",
        "message": "",
        "summary": {
            "scanned": 0,
            "missing": 0,
            "submitted": 0,
            "pending": 0,
            "ignored": 0,
            "inferred_missing": 0,
            "series_with_missing": 0,
            "cooldown_skipped": 0,
            "api_errors": 0,
            "submit_errors": 0,
            "tmdb_checked_series": 0,
            "tmdb_conflicts": 0,
        },
        "missing_items": [],
        "submitted_items": [],
        "strict_missing_markers_only": False,
        "tmdb_validation_enabled": False,
    }

    def _publish_running(message: str, *, scanned: int = 0, missing: int = 0, pending: int = 0, submitted: int = 0) -> None:
        _set_emby_gap_fill_scheduler_state(
            running=True,
            last_status="running",
            last_message=str(message or "后台执行中..."),
            last_summary={
                "scanned": str(int(scanned or 0)),
                "missing": str(int(missing or 0)),
                "submitted": str(int(submitted or 0)),
                "pending": str(int(pending or 0)),
            },
        )

    def _return_early(status: str, message: str) -> dict:
        result["status"] = status
        result["message"] = message
        level = "ERROR" if status == "error" else "WARN"
        _append_emby_gap_fill_log([f"[{now_str}] [{level}] trigger={trigger_label} mode={run_mode} {message}"])
        return result

    if not emby_cfg.get("enabled") and not preview_only:
        return _return_early("disabled", "Emby 自动补缺未启用")

    run_lock_acquired = False
    if preview_only:
        run_lock_acquired = _EMBY_GAP_FILL_RUN_LOCK.acquire(blocking=False)
        if not run_lock_acquired:
            _append_emby_gap_fill_log([
                f"[{now_str}] [WARN] trigger={trigger_label} mode={run_mode} 已有补缺任务在运行，预览改为只读并发执行"
            ])
    else:
        run_lock_acquired = _EMBY_GAP_FILL_RUN_LOCK.acquire(blocking=False)
        if not run_lock_acquired:
            return _return_early("warning", "已有 Emby 补缺任务在运行，已跳过")

    try:
        _append_emby_gap_fill_log([f"[{now_str}] [INFO] trigger={trigger_label} mode={run_mode} Emby 补缺任务开始"])
        _publish_running("后台执行中：正在读取 Emby 剧集列表...", scanned=0, missing=0, pending=0, submitted=0)
        if not preview_only:
            if not runtime.get("enabled"):
                return _return_early("error", "自助观影申请未启用，无法执行 Emby 补缺")
            if not runtime.get("effective_targets"):
                return _return_early("error", "未配置自助观影通知用户，无法执行 Emby 补缺")
            if wants_hdhive_provider:
                if runtime.get("use_open_api"):
                    if not runtime.get("hdhive_api_key"):
                        return _return_early("error", "Emby 补缺选择影巢，但未配置 HDHive Open API Key")
                else:
                    if not runtime.get("hdhive_cookie"):
                        return _return_early("error", "Emby 补缺选择影巢，但未配置 HDHive Cookie")
            if wants_pansou_provider and not (runtime.get("pansou_enabled") and runtime.get("pansou_base_url")):
                return _return_early("error", "Emby 补缺选择 PanSou，但 PanSou 未启用或未配置 API 地址")

        base_url = str(emby_cfg.get("base_url") or "").strip().rstrip("/")
        api_key = str(emby_cfg.get("api_key") or "").strip()
        if not base_url or not api_key:
            return _return_early("error", "请先配置 Emby 地址与 API Key")

        user_id, user_err = _emby_resolve_user_id(base_url, api_key, emby_cfg.get("user_id") or "")
        if not user_id:
            return _return_early("error", f"解析 Emby 用户失败: {user_err or '未知错误'}")

        max_series = int(emby_cfg.get("max_series") or 0)
        try:
            cooldown_hours = int(emby_cfg.get("request_cooldown_hours", 24))
        except Exception:
            cooldown_hours = 24
        cooldown_hours = max(0, cooldown_hours)
        cooldown_seconds = cooldown_hours * 3600
        only_aired = bool(emby_cfg.get("only_aired", True))
        strict_missing_markers_only = bool(emby_cfg.get("strict_missing_markers_only", False))
        library_ids = _parse_emby_library_ids(emby_cfg.get("library_ids"))
        ignore_rules = _parse_emby_gap_ignore_list(emby_cfg.get("ignore_list"))
        tmdb_validate = bool(emby_cfg.get("tmdb_validate", True))
        tmdb_api_key = str((drama_cfg.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "")).strip()
        tmdb_language = str((drama_cfg.get("tmdb_language") or "zh-CN")).strip() or "zh-CN"
        tmdb_validation_enabled = bool(tmdb_validate and tmdb_api_key)
        result["strict_missing_markers_only"] = bool(strict_missing_markers_only)
        result["tmdb_validation_enabled"] = bool(tmdb_validation_enabled)

        def _on_series_page_progress(meta: dict) -> None:
            try:
                pages = int((meta or {}).get("pages") or 0)
            except Exception:
                pages = 0
            try:
                collected = int((meta or {}).get("collected") or 0)
            except Exception:
                collected = 0
            parent_label = str((meta or {}).get("parent_label") or "全部库").strip() or "全部库"
            if pages <= 0:
                _publish_running(
                    f"后台执行中：正在读取 Emby 剧集列表（{parent_label}）...",
                    scanned=0,
                    missing=0,
                    pending=0,
                    submitted=0,
                )
                return
            _publish_running(
                f"后台执行中：正在读取 Emby 剧集列表（{parent_label} 第 {pages} 页，累计 {collected} 部）...",
                scanned=0,
                missing=0,
                pending=0,
                submitted=0,
            )

        series_items, series_err = _emby_fetch_series_items(
            base_url,
            api_key,
            user_id,
            library_ids,
            max_series=max_series,
            progress_cb=_on_series_page_progress,
        )
        valid_series = []
        series_item_map = {}
        for series in series_items:
            if not isinstance(series, dict):
                continue
            sid = str(series.get("Id") or "").strip()
            title = str(series.get("Name") or "").strip()
            if not sid or not title:
                continue
            production_year = str(series.get("ProductionYear") or "").strip()
            valid_series.append((sid, title, production_year))
            series_item_map[sid] = series

        if valid_series:
            filtered_series = []
            ignored_series_count = 0
            for sid, title, production_year in valid_series:
                if _emby_gap_ignore_match(ignore_rules, sid, title, 0):
                    ignored_series_count += 1
                    continue
                filtered_series.append((sid, title, production_year))
            if ignored_series_count > 0:
                _append_emby_gap_fill_log([
                    f"[{now_str}] [INFO] 忽略名单已过滤剧集 {ignored_series_count} 部（按 series_id/剧名）"
                ])
            valid_series = filtered_series

        total_series = len(valid_series)
        try:
            series_workers = int(emby_cfg.get("series_workers", 6) or 6)
        except Exception:
            series_workers = 6
        series_workers = max(1, min(series_workers, 12))
        _publish_running(
            f"后台执行中：已获取剧集 {total_series} 部，准备查漏（并发 {series_workers}）...",
            scanned=0,
            missing=0,
            pending=0,
            submitted=0,
        )
        if series_err:
            _append_emby_gap_fill_log([f"[{now_str}] [WARN] {series_err}"])

        state = _cleanup_emby_gap_fill_state(_load_emby_gap_fill_state_data())
        requested_map = state.get("requested") if isinstance(state.get("requested"), dict) else {}

        candidates = []
        missing_items_out = []
        scanned_count = 0
        missing_count = 0
        inferred_missing_count = 0
        series_with_missing = 0
        cooldown_skipped = 0
        ignored_skipped = 0
        api_errors = 0
        missing_filter_ignored_series = 0
        tmdb_checked_series = 0
        tmdb_conflicts = 0
        tmdb_id_by_series = {}
        if tmdb_validation_enabled:
            for sid, _title, _production_year in valid_series:
                series_meta = series_item_map.get(sid) if isinstance(series_item_map.get(sid), dict) else {}
                tmdb_id = _extract_emby_tmdb_id(series_meta)
                if tmdb_id:
                    tmdb_id_by_series[sid] = tmdb_id
        tmdb_total_series = len(tmdb_id_by_series)

        summary_publish_interval_seconds = 2.0
        preview_sync_interval_seconds = 8.0
        last_summary_publish_ts = 0.0
        last_preview_sync_ts = 0.0

        def _short_progress_title(raw_title: str, *, max_len: int = 18) -> str:
            text = str(raw_title or "").strip()
            if not text:
                return ""
            if len(text) <= max_len:
                return text
            return text[: max(1, max_len - 1)] + "…"

        def _publish_summary_progress(
            current_title: str = "",
            *,
            tmdb_detail: str = "",
            force: bool = False,
            sync_preview: bool = False,
        ) -> None:
            nonlocal last_summary_publish_ts
            nonlocal last_preview_sync_ts
            now_progress_ts = time.time()
            if not force and (now_progress_ts - last_summary_publish_ts) < summary_publish_interval_seconds:
                return
            title_text = _short_progress_title(current_title, max_len=22)
            message = (
                f"后台执行中：结果汇总 {scanned_count}/{total_series}，已发现缺季 {missing_count}，"
                f"待提交 {len(candidates)}。"
            )
            if title_text:
                message += f" 当前：{title_text}"
            tmdb_text = str(tmdb_detail or "").strip()
            if tmdb_text:
                message += f" TMDB：{tmdb_text}"
            _publish_running(
                message,
                scanned=scanned_count,
                missing=missing_count,
                pending=len(candidates),
                submitted=0,
            )
            last_summary_publish_ts = now_progress_ts
            if preview_only:
                should_sync_preview = (
                    force
                    or sync_preview
                    or (now_progress_ts - last_preview_sync_ts) >= preview_sync_interval_seconds
                )
                if should_sync_preview:
                    _set_emby_gap_fill_scheduler_state(last_missing_items=list(missing_items_out))
                    last_preview_sync_ts = now_progress_ts

        bulk_missing_threshold = max(24, series_workers * 4)
        bulk_missing_used = False
        bulk_missing_error = ""
        season_level_probe_limit = max(24, series_workers * 4)
        season_level_probe_enabled = total_series <= season_level_probe_limit
        season_level_probe_skipped = 0
        season_level_probe_skip_logged = False

        def _publish_bulk_missing_progress(meta: dict) -> None:
            try:
                pages = int((meta or {}).get("pages") or 0)
            except Exception:
                pages = 0
            try:
                collected = int((meta or {}).get("collected") or 0)
            except Exception:
                collected = 0
            parent_label = str((meta or {}).get("parent_label") or "全部库").strip() or "全部库"
            _publish_running(
                f"后台执行中：批量查漏（{parent_label} 第 {max(1, pages)} 页，已发现缺集条目 {collected}）...",
                scanned=0,
                missing=0,
                pending=0,
                submitted=0,
            )

        fetch_results = {}
        if valid_series:
            use_bulk_missing_scan = total_series > bulk_missing_threshold
            if use_bulk_missing_scan:
                _publish_running(
                    f"后台执行中：正在批量查漏 {total_series} 部剧集...",
                    scanned=0,
                    missing=0,
                    pending=0,
                    submitted=0,
                )
                bulk_results, bulk_err = _emby_fetch_missing_episode_items_bulk(
                    base_url=base_url,
                    api_key=api_key,
                    user_id=user_id,
                    library_ids=library_ids,
                    progress_cb=_publish_bulk_missing_progress,
                )
                if bulk_err:
                    bulk_missing_error = bulk_err
                    _append_emby_gap_fill_log([
                        f"[{now_str}] [WARN] 批量查漏失败，回退逐剧查漏: {bulk_err}"
                    ])
                else:
                    valid_sid_set = {sid for sid, _title, _production_year in valid_series}
                    bulk_missing_used = True
                    bulk_missing_count = 0
                    for sid, _title, _production_year in valid_series:
                        items = bulk_results.get(sid) if isinstance(bulk_results, dict) else None
                        if not isinstance(items, list):
                            items = []
                        fetch_results[sid] = (items, "")
                        bulk_missing_count += len(items)
                    orphan_count = 0
                    if isinstance(bulk_results, dict):
                        orphan_count = sum(
                            len(items)
                            for sid, items in bulk_results.items()
                            if sid not in valid_sid_set and isinstance(items, list)
                        )
                    _append_emby_gap_fill_log([
                        f"[{now_str}] [INFO] 批量查漏完成 series={total_series} missing_episode_items={bulk_missing_count} orphan_items={orphan_count}"
                    ])
                    _publish_running(
                        f"后台执行中：批量查漏完成，发现缺集条目 {bulk_missing_count}，开始汇总...",
                        scanned=total_series,
                        missing=0,
                        pending=0,
                        submitted=0,
                    )

            if not bulk_missing_used and (total_series <= 1 or series_workers <= 1):
                completed_fetch = 0
                for sid, title, _production_year in valid_series:
                    missing_items, missing_err = _emby_fetch_missing_episode_items(base_url, api_key, user_id, sid)
                    fetch_results[sid] = (missing_items, missing_err)
                    completed_fetch += 1
                    if completed_fetch == 1 or completed_fetch % 20 == 0 or completed_fetch == total_series:
                        _publish_running(
                            f"后台执行中：查漏请求 {completed_fetch}/{total_series}...",
                            scanned=completed_fetch,
                            missing=0,
                            pending=0,
                            submitted=0,
                        )
            elif not bulk_missing_used:
                _publish_running(
                    f"后台执行中：正在并发查漏 {total_series} 部剧集（并发 {series_workers}）...",
                    scanned=0,
                    missing=0,
                    pending=0,
                    submitted=0,
                )
                with ThreadPoolExecutor(max_workers=series_workers) as executor:
                    future_map = {
                        executor.submit(_emby_fetch_missing_episode_items, base_url, api_key, user_id, sid): (sid, title)
                        for sid, title, _production_year in valid_series
                    }
                    completed_fetch = 0
                    for future in as_completed(future_map):
                        sid, title = future_map[future]
                        try:
                            missing_items, missing_err = future.result()
                        except Exception as e:
                            missing_items, missing_err = [], f"{type(e).__name__}: {e}"
                        fetch_results[sid] = (missing_items, missing_err)
                        completed_fetch += 1
                        if completed_fetch == 1 or completed_fetch % 20 == 0 or completed_fetch == total_series:
                            _publish_running(
                                f"后台执行中：查漏请求 {completed_fetch}/{total_series}（并发 {series_workers}）...",
                                scanned=completed_fetch,
                                missing=0,
                                pending=0,
                                submitted=0,
                            )

        _publish_running(
            (
                f"后台执行中：{'批量查漏' if bulk_missing_used else '查漏请求'}完成，开始逐条汇总（共 {total_series} 部"
                + (f"，TMDB 校验 {tmdb_total_series} 部" if tmdb_total_series > 0 else "")
                + "）..."
            ),
            scanned=total_series,
            missing=0,
            pending=0,
            submitted=0,
        )

        for sid, title, production_year in valid_series:
            scanned_count += 1
            _publish_summary_progress(
                title,
                force=(scanned_count == 1 or scanned_count == total_series),
            )
            missing_items, missing_err = fetch_results.get(sid, ([], "未获取到缺集结果"))
            if missing_err:
                api_errors += 1
                _append_emby_gap_fill_log([
                    f"[{now_str}] [WARN] 查询缺失剧集失败 series={title}({sid}) err={missing_err}"
                ])
                _publish_summary_progress(
                    title,
                    force=(scanned_count == 1 or scanned_count == total_series or scanned_count % 20 == 0),
                    sync_preview=(scanned_count % 20 == 0),
                )
                continue

            tmdb_validation_candidate_counts = _extract_emby_missing_seasons(missing_items, only_aired=False)
            missing_seasons = _extract_emby_missing_seasons(missing_items, only_aired=only_aired)
            missing_episode_numbers_by_season = _extract_emby_missing_episode_numbers(
                missing_items,
                only_aired=only_aired,
            )
            if not strict_missing_markers_only and not missing_seasons and not missing_items:
                if season_level_probe_enabled:
                    season_items, season_err = _emby_fetch_season_items(
                        base_url=base_url,
                        api_key=api_key,
                        user_id=user_id,
                        series_id=sid,
                    )
                    if season_err:
                        _append_emby_gap_fill_log([
                            f"[{now_str}] [WARN] 查询季度列表失败 series={title}({sid}) err={season_err}"
                        ])
                    else:
                        season_level_missing = _extract_emby_missing_seasons_from_season_items(
                            season_items,
                            only_aired=only_aired,
                        )
                        season_level_candidates = _extract_emby_missing_seasons_from_season_items(
                            season_items,
                            only_aired=False,
                        )
                        for season_key, season_count in season_level_candidates.items():
                            tmdb_validation_candidate_counts[season_key] = max(
                                int(tmdb_validation_candidate_counts.get(season_key, 0) or 0),
                                int(season_count or 0),
                            )
                        if season_level_missing:
                            missing_seasons = season_level_missing
                else:
                    season_level_probe_skipped += 1
                    if not season_level_probe_skip_logged:
                        season_level_probe_skip_logged = True
                        _append_emby_gap_fill_log([
                            f"[{now_str}] [INFO] 大库扫描已跳过逐剧季度兜底 probe_limit={season_level_probe_limit} total_series={total_series}"
                        ])
            if not strict_missing_markers_only and not missing_seasons and missing_items:
                has_missing_markers = any(
                    isinstance(item, dict) and (
                        item.get("IsMissing") is True or
                        str(item.get("LocationType") or "").strip().lower() in ("virtual", "missing")
                    )
                    for item in missing_items
                )
                if not has_missing_markers:
                    series_filter_ignored = False
                    verify_items, verify_err = _emby_fetch_episode_items(
                        base_url=base_url,
                        api_key=api_key,
                        user_id=user_id,
                        series_id=sid,
                        is_missing=False,
                    )
                    if not verify_err:
                        ids_missing = {str(i.get("Id") or "") for i in missing_items if isinstance(i, dict)}
                        ids_all = {str(i.get("Id") or "") for i in verify_items if isinstance(i, dict)}
                        if ids_missing and ids_all and ids_missing == ids_all:
                            series_filter_ignored = True
                    if series_filter_ignored:
                        inferred = _extract_emby_missing_seasons_by_index_gap(missing_items, only_aired=only_aired)
                        if inferred:
                            missing_seasons = inferred
                            missing_episode_numbers_by_season = _extract_emby_missing_episode_numbers_by_index_gap(
                                missing_items,
                                only_aired=only_aired,
                            )
                            for season_key, season_count in inferred.items():
                                tmdb_validation_candidate_counts[season_key] = max(
                                    int(tmdb_validation_candidate_counts.get(season_key, 0) or 0),
                                    int(season_count or 0),
                                )
                            inferred_missing_count += sum(int(v or 0) for v in inferred.values())
                            missing_filter_ignored_series += 1
            if tmdb_validation_enabled and (tmdb_validation_candidate_counts or missing_seasons):
                tmdb_id = str(tmdb_id_by_series.get(sid) or "").strip()
                if tmdb_id:
                    tmdb_checked_series += 1
                    tmdb_progress_prefix = f"{tmdb_checked_series}/{max(1, tmdb_total_series)} 部剧"
                    _publish_summary_progress(
                        title,
                        tmdb_detail=f"{tmdb_progress_prefix}，准备校验",
                    )
                    tv_detail = _tmdb_fetch_tv_detail(tmdb_api_key, tmdb_id, language=tmdb_language)
                    if not isinstance(tv_detail, dict):
                        _append_emby_gap_fill_log([
                            f"[{now_str}] [WARN] TMDB 校验失败 series={title}({sid}) tmdb_id={tmdb_id} err=tv_detail_unavailable"
                        ])
                    else:
                        present_items, present_err = _emby_fetch_episode_items(
                            base_url=base_url,
                            api_key=api_key,
                            user_id=user_id,
                            series_id=sid,
                            is_missing=None,
                        )
                        if present_err:
                            _append_emby_gap_fill_log([
                                f"[{now_str}] [WARN] TMDB 校验失败 series={title}({sid}) tmdb_id={tmdb_id} err=emby_present_unavailable:{present_err}"
                            ])
                        else:
                            try:
                                tmdb_total_seasons = int(tv_detail.get("number_of_seasons") or 0)
                            except Exception:
                                tmdb_total_seasons = 0
                            # Use full on-disk episode count for present side to avoid
                            # false positives caused by Emby premiere-date drift.
                            present_counts = _count_emby_present_episodes_by_season(present_items, only_aired=False)
                            present_episode_numbers = _count_emby_present_episode_numbers_by_season(
                                present_items,
                                only_aired=False,
                            )

                            tmdb_candidate_seasons = set()
                            for season in list((tmdb_validation_candidate_counts or {}).keys()) + list((missing_seasons or {}).keys()):
                                season_num = _coerce_season_int(season)
                                if season_num and season_num <= 99:
                                    tmdb_candidate_seasons.add(season_num)

                            validated_missing = {}
                            validated_missing_numbers = {}
                            conflict_items = []
                            tmdb_sorted_seasons = sorted(tmdb_candidate_seasons)
                            tmdb_season_total = len(tmdb_sorted_seasons)
                            for season_idx, season_num in enumerate(tmdb_sorted_seasons, start=1):
                                if season_num <= 0:
                                    continue
                                _publish_summary_progress(
                                    title,
                                    tmdb_detail=f"{tmdb_progress_prefix}，第 {season_idx}/{tmdb_season_total} 季",
                                )
                                miss_count = max(0, int((missing_seasons or {}).get(season_num, 0) or 0))
                                if tmdb_total_seasons > 0 and season_num > tmdb_total_seasons:
                                    if miss_count > 0:
                                        conflict_items.append((season_num, "season_out_of_range", 0, int(present_counts.get(season_num, 0) or 0)))
                                    continue
                                season_detail = _tmdb_fetch_tv_season_detail(
                                    tmdb_api_key,
                                    tmdb_id,
                                    season_num,
                                    language=tmdb_language,
                                )
                                if not isinstance(season_detail, dict):
                                    if miss_count > 0:
                                        validated_missing[season_num] = miss_count
                                        existing_numbers = _normalize_episode_numbers(missing_episode_numbers_by_season.get(season_num) or [])
                                        if existing_numbers:
                                            validated_missing_numbers[season_num] = existing_numbers
                                    continue
                                expected_count = _tmdb_expected_episode_count_for_season(season_detail, only_aired=only_aired)
                                if expected_count is None:
                                    if miss_count > 0:
                                        validated_missing[season_num] = miss_count
                                        existing_numbers = _normalize_episode_numbers(missing_episode_numbers_by_season.get(season_num) or [])
                                        if existing_numbers:
                                            validated_missing_numbers[season_num] = existing_numbers
                                    continue
                                present_count = int(present_counts.get(season_num, 0) or 0)
                                expected_numbers = _tmdb_expected_episode_numbers_for_season(
                                    season_detail,
                                    only_aired=only_aired,
                                )
                                tmdb_missing_numbers = []
                                if expected_numbers is not None:
                                    present_numbers = set(_normalize_episode_numbers(present_episode_numbers.get(season_num) or []))
                                    tmdb_missing_numbers = [
                                        ep for ep in _normalize_episode_numbers(expected_numbers)
                                        if ep not in present_numbers
                                    ]
                                    tmdb_gap = len(tmdb_missing_numbers)
                                else:
                                    tmdb_gap = max(0, int(expected_count) - present_count)
                                if tmdb_gap > 0:
                                    # In only_aired mode TMDB gap already reflects aired episodes only.
                                    # Keep it as the authoritative count to avoid counting unaired episodes
                                    # from Emby placeholders/inferred gaps.
                                    if only_aired:
                                        validated_missing[season_num] = tmdb_gap
                                    else:
                                        validated_missing[season_num] = max(miss_count, tmdb_gap)
                                    if tmdb_missing_numbers:
                                        validated_missing_numbers[season_num] = _normalize_episode_numbers(tmdb_missing_numbers)
                                elif miss_count > 0:
                                    conflict_items.append((season_num, "no_gap_by_tmdb", int(expected_count), present_count))
                            if conflict_items:
                                tmdb_conflicts += len(conflict_items)
                                for season_num, reason, expected_count, present_count in conflict_items[:6]:
                                    _append_emby_gap_fill_log([
                                        f"[{now_str}] [INFO] TMDB 校验冲突跳过 series={title}({sid}) season=S{season_num:02d} reason={reason} expected={expected_count} present={present_count}"
                                    ])
                            missing_seasons = validated_missing
                            missing_episode_numbers_by_season = validated_missing_numbers
            if not missing_seasons:
                continue
            series_with_missing += 1
            for season, miss_episodes in sorted(missing_seasons.items(), key=lambda kv: kv[0]):
                season_num = int(season or 0)
                if season_num <= 0:
                    continue
                if _emby_gap_ignore_match(ignore_rules, sid, title, season_num):
                    ignored_skipped += 1
                    continue
                missing_count += 1
                key = _build_emby_gap_key(sid, season_num)
                last_submit_ts = requested_map.get(key)
                try:
                    last_submit_ts = float(last_submit_ts or 0)
                except Exception:
                    last_submit_ts = 0
                cooldown_active = cooldown_seconds > 0 and last_submit_ts > 0 and (now_ts - last_submit_ts) < cooldown_seconds
                remaining_seconds = 0
                if cooldown_active:
                    remaining_seconds = max(0, int(cooldown_seconds - (now_ts - last_submit_ts)))
                season_label = f"S{season_num:02d}"
                missing_episode_numbers = _normalize_episode_numbers(missing_episode_numbers_by_season.get(season_num) or [])
                missing_episode_label = _format_emby_missing_episode_detail(
                    missing_episode_numbers,
                    int(miss_episodes or 0),
                )
                missing_item = {
                    "series_id": sid,
                    "title": title,
                    "season": season_num,
                    "season_label": season_label,
                    "missing_episodes": int(miss_episodes or 0),
                    "missing_episode_numbers": missing_episode_numbers,
                    "missing_episode_label": missing_episode_label,
                    "year": production_year,
                    "cooldown_active": bool(cooldown_active),
                    "cooldown_remaining_hours": round(remaining_seconds / 3600, 1) if cooldown_active else 0,
                    "last_submitted_at": _format_scheduler_ts(last_submit_ts) if last_submit_ts > 0 else "",
                }
                missing_items_out.append(missing_item)
                if cooldown_active:
                    cooldown_skipped += 1
                    continue
                candidates.append({
                    "series_id": sid,
                    "title": title,
                    "season": season_num,
                    "missing_episodes": int(miss_episodes or 0),
                    "missing_episode_numbers": missing_episode_numbers,
                    "missing_episode_label": missing_episode_label,
                    "year": production_year,
                })

            _publish_summary_progress(
                title,
                force=(scanned_count == 1 or scanned_count == total_series or scanned_count % 20 == 0),
                sync_preview=(scanned_count % 20 == 0),
            )

        candidates.sort(
            key=lambda item: (
                -int(item.get("missing_episodes") or 0),
                str(item.get("title") or ""),
                int(item.get("season") or 0),
            )
        )
        missing_items_out.sort(
            key=lambda item: (
                -int(item.get("missing_episodes") or 0),
                str(item.get("title") or ""),
                int(item.get("season") or 0),
            )
        )

        # Publish discovered missing list immediately so the modal can show details
        # while the background task is still submitting requests.
        _set_emby_gap_fill_scheduler_state(last_missing_items=list(missing_items_out))

        submit_errors = 0
        submitted = []
        if not preview_only:
            submit_target_count = len(candidates)
            _publish_running(
                f"后台执行中：查漏完成，准备提交 {submit_target_count} 条补缺任务...",
                scanned=scanned_count,
                missing=missing_count,
                pending=len(candidates),
                submitted=0,
            )
            for item in candidates[:submit_target_count]:
                season = int(item.get("season") or 0)
                if season <= 0:
                    continue
                season_label = f"S{season:02d}"
                title = str(item.get("title") or "").strip()
                year = str(item.get("year") or "").strip()
                query, pansou_query = _build_emby_gap_self_service_queries(title, year)
                missing_episode_numbers = _normalize_episode_numbers(item.get("missing_episode_numbers") or [])
                missing_episode_label = _format_emby_missing_episode_detail(
                    missing_episode_numbers,
                    int(item.get("missing_episodes") or 0),
                )
                missing_note = f"缺失 {int(item.get('missing_episodes') or 0)} 集"
                if missing_episode_label:
                    missing_note += f"：{missing_episode_label}"
                request_id = uuid.uuid4().hex
                payload = {
                    "query": query,
                    "pansou_query": pansou_query,
                    "title": title,
                    "targets": runtime.get("targets") or [],
                    "notify_targets": runtime.get("effective_targets") or [],
                    "max_results": runtime.get("max_results", 5),
                    "hdhive_cookie": runtime.get("hdhive_cookie") or "",
                    "base_url": runtime.get("base_url") or "https://hdhive.com",
                    "type": "电视剧",
                    "year": year,
                    "note": f"Emby 自动补缺 {season_label}（{missing_note}）",
                    "missing_episodes": int(item.get("missing_episodes") or 0),
                    "missing_episode_numbers": missing_episode_numbers,
                    "missing_episode_label": missing_episode_label,
                    "hdhive_url": "",
                    "tmdb_api_key": runtime.get("tmdb_api_key") or "",
                    "tmdb_id": "",
                    "use_open_api": bool(runtime.get("use_open_api")),
                    "resource_provider": effective_resource_provider,
                    "hdhive_open_api_key": runtime.get("hdhive_api_key") or "",
                    "pansou_enabled": bool(runtime.get("pansou_enabled")),
                    "pansou_base_url": runtime.get("pansou_base_url") or "",
                    "pansou_auth_token": runtime.get("pansou_auth_token") or "",
                    "pansou_cloud_types": runtime.get("pansou_cloud_types") or [],
                    "pansou_source_type": runtime.get("pansou_source_type") or "all",
                    "pansou_plugins": runtime.get("pansou_plugins") or [],
                    "pansou_channels": runtime.get("pansou_channels") or [],
                    "open_api_direct_unlock": bool(runtime.get("allow_open_api_direct")),
                    "unlock_threshold": int(config.get("hdhive_auto_unlock_points_threshold", 0) or 0),
                    "storage_mode": runtime.get("storage_mode") or "any",
                    "dolby_preference": "any",
                    "season": season_label,
                    "resolution": "",
                    "advanced_mode": False,
                    "allow_interactive_fallback": True,
                    "request_id": request_id,
                }
                payload.update(_build_115_transfer_payload(config))
                processing_detail = _build_self_service_detail([
                    f"片名: {title}",
                    f"季: {season_label}",
                    f"来源: Emby 自动补缺（{trigger_label}）",
                    f"缺失集数: {int(item.get('missing_episodes') or 0)}",
                    f"具体缺集: {missing_episode_label}" if missing_episode_label else "",
                ])
                _set_self_service_result(request_id, "processing", "Emby 自动补缺已提交，正在解析资源。", processing_detail)
                try:
                    _run_self_service_request(payload)
                except Exception as e:
                    submit_errors += 1
                    _append_emby_gap_fill_log([
                        f"[{now_str}] [ERROR] 提交补缺失败 title={title} season={season_label} err={type(e).__name__}: {e}"
                    ])
                    continue

                key = _build_emby_gap_key(item.get("series_id") or "", season)
                requested_map[key] = now_ts
                submitted.append({
                    "series_id": str(item.get("series_id") or "").strip(),
                    "title": title,
                    "season": int(season),
                    "season_label": season_label,
                    "missing_episodes": int(item.get("missing_episodes") or 0),
                    "missing_episode_numbers": missing_episode_numbers,
                    "missing_episode_label": missing_episode_label,
                })
                _publish_running(
                    f"后台执行中：已提交补缺 {len(submitted)}/{submit_target_count}。",
                    scanned=scanned_count,
                    missing=missing_count,
                    pending=len(candidates),
                    submitted=len(submitted),
                )

        if not preview_only:
            state["requested"] = requested_map
            state["last_run"] = {
                "at": now_ts,
                "trigger": trigger_label,
                "mode": run_mode,
                "summary": {
                    "scanned": scanned_count,
                    "missing": missing_count,
                    "submitted": len(submitted),
                    "pending": len(candidates),
                    "ignored": ignored_skipped,
                    "inferred_missing": inferred_missing_count,
                    "series_with_missing": series_with_missing,
                    "cooldown_skipped": cooldown_skipped,
                    "api_errors": api_errors,
                    "submit_errors": submit_errors,
                    "tmdb_checked_series": tmdb_checked_series,
                    "tmdb_conflicts": tmdb_conflicts,
                },
            }
            _save_emby_gap_fill_state_data(state)

        status = "success"
        if api_errors or submit_errors:
            status = "warning"
        if not series_items and series_err:
            status = "error"

        if preview_only:
            message = f"扫描 {scanned_count} 部剧，发现缺季 {missing_count}，待提交 {len(candidates)}"
        else:
            message = f"扫描 {scanned_count} 部剧，发现缺季 {missing_count}，已提交 {len(submitted)}"
            remaining_count = max(0, len(candidates) - len(submitted))
            if remaining_count > 0:
                message += f"，剩余待提交 {remaining_count}（本次有失败或中断）"
        if cooldown_skipped > 0:
            message += f"，冷却跳过 {cooldown_skipped}"
        if ignored_skipped > 0:
            message += f"，忽略名单跳过 {ignored_skipped}"
        if api_errors > 0:
            message += f"，接口异常 {api_errors}"
        if submit_errors > 0:
            message += f"，提交失败 {submit_errors}"
        if tmdb_conflicts > 0:
            message += f"，TMDB 冲突跳过 {tmdb_conflicts}"
        if not series_items and not series_err:
            message = "未获取到可扫描的 Emby 剧集"
            status = "warning"
        elif missing_filter_ignored_series > 0:
            message += "（Emby 缺集标记不可用，已按集号断档推断）"
            if status == "success":
                status = "warning"
        if tmdb_conflicts > 0 and status == "success":
            status = "warning"

        if not preview_only:
            notify_raw = emby_cfg.get("notify_user_ids") or ""
            if not notify_raw:
                notify_raw = (config.get("self_service_notify_user_ids") or config.get("self_service_target_user_ids") or "").strip()
            notify_targets = _parse_target_user_ids(notify_raw)
            if notify_targets:
                notify_msg = f"Emby 补缺({trigger_label})：{message}"
                for tid in notify_targets:
                    _enqueue_message(tid, notify_msg)

        log_lines = [
            f"[{now_str}] [INFO] trigger={trigger_label} mode={run_mode} scanned={scanned_count} missing={missing_count} "
            f"pending={len(candidates)} submitted={len(submitted)} cooldown_skipped={cooldown_skipped} ignored={ignored_skipped} "
            f"inferred_missing={inferred_missing_count} api_errors={api_errors} submit_errors={submit_errors} "
            f"tmdb_checked_series={tmdb_checked_series} tmdb_conflicts={tmdb_conflicts} "
            f"tmdb_validation_enabled={str(bool(tmdb_validation_enabled)).lower()} "
            f"strict_missing={str(bool(strict_missing_markers_only)).lower()} "
            f"missing_fetch_mode={'bulk' if bulk_missing_used else 'per_series'} "
            f"bulk_missing_error={bulk_missing_error or '-'} "
            f"season_level_probe_skipped={int(season_level_probe_skipped)} "
            f"resource_provider={effective_resource_provider} "
            f"missing_filter_ignored_series={int(missing_filter_ignored_series)} "
            f"missing_filter_ignored={str(missing_filter_ignored_series > 0).lower()}"
        ]
        if preview_only:
            for item in missing_items_out[:20]:
                title = str(item.get("title") or "").strip()
                season_label = str(item.get("season_label") or "").strip()
                miss = int(item.get("missing_episodes") or 0)
                episode_label = str(item.get("missing_episode_label") or "").strip()
                cooldown_note = ""
                if item.get("cooldown_active"):
                    cooldown_note = f" cooldown={item.get('cooldown_remaining_hours', 0)}h"
                log_lines.append(
                    f"[{now_str}] [INFO] missing title={title} season={season_label} miss={miss} episodes={episode_label or '-'}{cooldown_note}"
                )
            if len(missing_items_out) > 20:
                log_lines.append(f"[{now_str}] [INFO] more_missing={len(missing_items_out) - 20}")
        else:
            for item in submitted[:10]:
                season_text = str(item.get("season_label") or "").strip()
                if not season_text:
                    season_num = _coerce_season_int(item.get("season")) or 0
                    season_text = f"S{season_num:02d}" if season_num > 0 else ""
                episode_label = str(item.get("missing_episode_label") or "").strip()
                log_lines.append(
                    f"[{now_str}] [INFO] submitted title={item['title']} season={season_text} miss={item['missing_episodes']} episodes={episode_label or '-'}"
                )
            if len(submitted) > 10:
                log_lines.append(f"[{now_str}] [INFO] more_submitted={len(submitted) - 10}")
        _append_emby_gap_fill_log(log_lines)

        result["ok"] = status in ("success", "warning")
        result["status"] = status
        result["message"] = message
        result["summary"] = {
            "scanned": scanned_count,
            "missing": missing_count,
            "submitted": len(submitted),
            "pending": len(candidates),
            "ignored": ignored_skipped,
            "inferred_missing": inferred_missing_count,
            "series_with_missing": series_with_missing,
            "cooldown_skipped": cooldown_skipped,
            "api_errors": api_errors,
            "submit_errors": submit_errors,
            "tmdb_checked_series": tmdb_checked_series,
            "tmdb_conflicts": tmdb_conflicts,
        }
        result["missing_filter_ignored"] = bool(missing_filter_ignored_series > 0)
        result["missing_filter_ignored_series"] = int(missing_filter_ignored_series)
        result["missing_items"] = missing_items_out
        result["submitted_items"] = submitted
        return result
    except Exception as e:
        _append_emby_gap_fill_log([
            f"[{_format_scheduler_ts(time.time())}] [ERROR] trigger={trigger_label} mode={run_mode} Emby 补缺任务异常: {type(e).__name__}: {e}"
        ])
        result["ok"] = False
        result["status"] = "error"
        result["message"] = f"补缺任务异常：{type(e).__name__}: {e}"
        result["summary"] = {
            "scanned": 0,
            "missing": 0,
            "submitted": 0,
            "pending": 0,
            "ignored": 0,
            "inferred_missing": 0,
            "series_with_missing": 0,
            "cooldown_skipped": 0,
            "api_errors": 0,
            "submit_errors": 1,
            "tmdb_checked_series": 0,
            "tmdb_conflicts": 0,
        }
        result["missing_items"] = []
        result["submitted_items"] = []
        return result
    finally:
        if run_lock_acquired:
            _EMBY_GAP_FILL_RUN_LOCK.release()


def _submit_emby_gap_item(
    config: dict,
    *,
    series_id: str,
    title: str,
    season: int,
    missing_episodes: int = 0,
    missing_episode_numbers=None,
    year: str = "",
    trigger: str = "manual_item",
) -> dict:
    now_ts = time.time()
    now_str = _format_scheduler_ts(now_ts)
    trigger_label = str(trigger or "manual_item").strip().lower() or "manual_item"

    sid = str(series_id or "").strip()
    show_title = str(title or "").strip()
    show_year = str(year or "").strip()
    season_num = _coerce_season_int(season) or 0
    missing_numbers = _normalize_episode_numbers(missing_episode_numbers or [])
    miss_count = max(0, int(missing_episodes or 0))
    if miss_count <= 0 and missing_numbers:
        miss_count = len(missing_numbers)
    missing_episode_label = _format_emby_missing_episode_detail(missing_numbers, miss_count)
    if not sid or not show_title or season_num <= 0:
        return {
            "ok": False,
            "status": "error",
            "message": "缺少提交参数（剧名/季/series_id）",
        }

    runtime = _get_self_service_runtime(config if isinstance(config, dict) else {})
    if not runtime.get("enabled"):
        return {"ok": False, "status": "error", "message": "自助观影申请未启用，无法提交补缺"}
    if not runtime.get("effective_targets"):
        return {"ok": False, "status": "error", "message": "未配置自助观影通知用户，无法提交补缺"}

    drama_cfg = config.get("drama_calendar") if isinstance(config, dict) else {}
    if not isinstance(drama_cfg, dict):
        drama_cfg = {}
    emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
    configured_resource_provider = str(emby_cfg.get("resource_provider") or "self_service").strip().lower()
    effective_resource_provider = (
        runtime.get("resource_provider") or "hdhive"
        if configured_resource_provider == "self_service"
        else configured_resource_provider
    )
    effective_resource_provider = _normalize_self_service_resource_provider(effective_resource_provider)
    wants_hdhive_provider = effective_resource_provider in ("hdhive", "all")
    wants_pansou_provider = effective_resource_provider in ("pansou", "all")
    if wants_hdhive_provider:
        if runtime.get("use_open_api"):
            if not runtime.get("hdhive_api_key"):
                return {"ok": False, "status": "error", "message": "Emby 补缺选择影巢，但未配置 HDHive Open API Key"}
        else:
            if not runtime.get("hdhive_cookie"):
                return {"ok": False, "status": "error", "message": "Emby 补缺选择影巢，但未配置 HDHive Cookie"}
    if wants_pansou_provider and not (runtime.get("pansou_enabled") and runtime.get("pansou_base_url")):
        return {"ok": False, "status": "error", "message": "Emby 补缺选择 PanSou，但 PanSou 未启用或未配置 API 地址"}
    ignore_rules = _parse_emby_gap_ignore_list(emby_cfg.get("ignore_list"))
    if _emby_gap_ignore_match(ignore_rules, sid, show_title, season_num):
        return {
            "ok": False,
            "status": "warning",
            "message": f"{show_title} S{season_num:02d} 已在忽略名单中，已跳过",
        }
    try:
        cooldown_hours = int(emby_cfg.get("request_cooldown_hours", 24))
    except Exception:
        cooldown_hours = 24
    cooldown_hours = max(0, cooldown_hours)
    cooldown_seconds = cooldown_hours * 3600

    state = _cleanup_emby_gap_fill_state(_load_emby_gap_fill_state_data())
    requested_map = state.get("requested") if isinstance(state.get("requested"), dict) else {}
    key = _build_emby_gap_key(sid, season_num)
    last_submit_ts = requested_map.get(key)
    try:
        last_submit_ts = float(last_submit_ts or 0)
    except Exception:
        last_submit_ts = 0
    if cooldown_seconds > 0 and last_submit_ts > 0 and (now_ts - last_submit_ts) < cooldown_seconds:
        remain = max(0, int(cooldown_seconds - (now_ts - last_submit_ts)))
        remain_hours = round(remain / 3600, 1)
        return {
            "ok": False,
            "status": "warning",
            "message": f"{show_title} S{season_num:02d} 仍在冷却中（约 {remain_hours} 小时）",
        }

    season_label = f"S{season_num:02d}"
    query, pansou_query = _build_emby_gap_self_service_queries(show_title, show_year)
    missing_note = f"缺失 {miss_count} 集"
    if missing_episode_label:
        missing_note += f"：{missing_episode_label}"
    request_id = uuid.uuid4().hex
    payload = {
        "query": query,
        "pansou_query": pansou_query,
        "title": show_title,
        "targets": runtime.get("targets") or [],
        "notify_targets": runtime.get("effective_targets") or [],
        "max_results": runtime.get("max_results", 5),
        "hdhive_cookie": runtime.get("hdhive_cookie") or "",
        "base_url": runtime.get("base_url") or "https://hdhive.com",
        "type": "电视剧",
        "year": show_year,
        "note": f"Emby 手动补缺 {season_label}（{missing_note}）",
        "missing_episodes": miss_count,
        "missing_episode_numbers": missing_numbers,
        "missing_episode_label": missing_episode_label,
        "hdhive_url": "",
        "tmdb_api_key": runtime.get("tmdb_api_key") or "",
        "tmdb_id": "",
        "use_open_api": bool(runtime.get("use_open_api")),
        "resource_provider": effective_resource_provider,
        "hdhive_open_api_key": runtime.get("hdhive_api_key") or "",
        "pansou_enabled": bool(runtime.get("pansou_enabled")),
        "pansou_base_url": runtime.get("pansou_base_url") or "",
        "pansou_auth_token": runtime.get("pansou_auth_token") or "",
        "pansou_cloud_types": runtime.get("pansou_cloud_types") or [],
        "pansou_source_type": runtime.get("pansou_source_type") or "all",
        "pansou_plugins": runtime.get("pansou_plugins") or [],
        "pansou_channels": runtime.get("pansou_channels") or [],
        "open_api_direct_unlock": bool(runtime.get("allow_open_api_direct")),
        "unlock_threshold": int(config.get("hdhive_auto_unlock_points_threshold", 0) or 0),
        "storage_mode": runtime.get("storage_mode") or "any",
        "dolby_preference": "any",
        "season": season_label,
        "resolution": "",
        "advanced_mode": False,
        "allow_interactive_fallback": True,
        "request_id": request_id,
    }
    payload.update(_build_115_transfer_payload(config))
    processing_detail = _build_self_service_detail([
        f"片名: {show_title}",
        f"季: {season_label}",
        f"来源: Emby 手动补缺（{trigger_label}）",
        f"缺失集数: {miss_count}",
        f"具体缺集: {missing_episode_label}" if missing_episode_label else "",
    ])
    _set_self_service_result(request_id, "processing", "Emby 手动补缺已提交，正在解析资源。", processing_detail)

    try:
        _run_self_service_request(payload)
    except Exception as e:
        _append_emby_gap_fill_log([
            f"[{now_str}] [ERROR] 手动提交补缺失败 title={show_title} season={season_label} err={type(e).__name__}: {e}"
        ])
        return {
            "ok": False,
            "status": "error",
            "message": f"提交失败：{type(e).__name__}: {e}",
        }

    requested_map[key] = now_ts
    state["requested"] = requested_map
    _save_emby_gap_fill_state_data(state)
    _append_emby_gap_fill_log([
        f"[{now_str}] [INFO] trigger={trigger_label} manual_submit title={show_title} season={season_label} miss={miss_count} episodes={missing_episode_label or '-'}"
    ])
    return {
        "ok": True,
        "status": "success",
        "message": f"已提交 {show_title} {season_label} 补缺申请",
        "submitted_item": {
            "series_id": sid,
            "season": season_num,
            "season_label": season_label,
            "title": show_title,
            "missing_episodes": miss_count,
            "missing_episode_numbers": missing_numbers,
            "missing_episode_label": missing_episode_label,
        },
    }


def _should_preserve_previous_emby_missing_items(result: dict, previous_items: list) -> bool:
    if not isinstance(previous_items, list) or not previous_items:
        return False
    if not isinstance(result, dict):
        return False
    if bool(result.get("strict_missing_markers_only", False)):
        return False
    if not bool(result.get("tmdb_validation_enabled", False)):
        return False
    summary_raw = result.get("summary") if isinstance(result.get("summary"), dict) else {}

    def _to_int(val, default: int = 0) -> int:
        try:
            return int(val or 0)
        except Exception:
            return int(default)

    scanned = _to_int(summary_raw.get("scanned", 0))
    missing = _to_int(summary_raw.get("missing", 0))
    inferred_missing = _to_int(summary_raw.get("inferred_missing", 0))
    series_with_missing = _to_int(summary_raw.get("series_with_missing", 0))
    tmdb_checked_series = _to_int(summary_raw.get("tmdb_checked_series", 0))
    api_errors = _to_int(summary_raw.get("api_errors", 0))
    submit_errors = _to_int(summary_raw.get("submit_errors", 0))
    if scanned <= 0 or missing != 0:
        return False
    if inferred_missing > 0 or series_with_missing > 0:
        return False
    if api_errors > 0 or submit_errors > 0:
        return False
    # This pattern has been observed on some servers when Emby/TMDB probing
    # intermittently returns empty responses. Keep the previous list to avoid
    # wiping known missing items with an obviously suspicious all-zero run.
    return tmdb_checked_series == 0


def _update_emby_gap_fill_state_from_result(result: dict) -> tuple[str, str]:
    status = str((result or {}).get("status") or "error").strip().lower() or "error"
    message = str((result or {}).get("message") or "").strip() or "执行完成"
    summary_raw = (result or {}).get("summary") if isinstance((result or {}).get("summary"), dict) else {}
    summary_state = {
        "scanned": str(summary_raw.get("scanned", 0) or 0),
        "missing": str(summary_raw.get("missing", 0) or 0),
        "submitted": str(summary_raw.get("submitted", 0) or 0),
        "pending": str(summary_raw.get("pending", 0) or 0),
        "ignored": str(summary_raw.get("ignored", 0) or 0),
    }
    missing_items_state = (result or {}).get("missing_items") if isinstance((result or {}).get("missing_items"), list) else []
    submitted_items_state = (result or {}).get("submitted_items") if isinstance((result or {}).get("submitted_items"), list) else []
    if missing_items_state and submitted_items_state:
        missing_items_state, _ = _prune_emby_gap_missing_items(missing_items_state, submitted_items_state)
    current_state = get_emby_gap_fill_scheduler_state()
    previous_missing_items = current_state.get("last_missing_items") if isinstance(current_state.get("last_missing_items"), list) else []
    if _should_preserve_previous_emby_missing_items(result, previous_missing_items):
        missing_items_state = list(previous_missing_items)
        if "已保留上次缺失列表" not in message:
            message = f"{message}（本次查漏结果为空，已保留上次缺失列表）"
        if status == "success":
            status = "warning"
        _append_emby_gap_fill_log([
            f"[{_format_scheduler_ts(time.time())}] [WARN] 本次查漏结果为空，沿用上次缺失列表 count={len(missing_items_state)}"
        ])
    _set_emby_gap_fill_scheduler_state(
        last_run_at=_format_scheduler_ts(time.time()),
        last_status=status,
        last_message=message,
        last_summary=summary_state,
        last_missing_items=missing_items_state,
        schedule_mode=current_state.get("schedule_mode", "interval"),
        next_run_at=current_state.get("next_run_at", "未启用"),
        enabled=current_state.get("enabled", False),
        running=False,
    )
    return status, message


def _start_emby_gap_fill_background_task(*, trigger: str, preview_only: bool = False) -> None:
    trigger_label = str(trigger or "manual").strip().lower() or "manual"
    run_mode = "preview" if preview_only else "apply"
    now_str = _format_scheduler_ts(time.time())
    current_state = get_emby_gap_fill_scheduler_state()
    running_message = "后台执行中：Emby 查漏预览..." if preview_only else "后台执行中：Emby 自动补缺..."
    _set_emby_gap_fill_scheduler_state(
        enabled=current_state.get("enabled", False),
        running=True,
        last_status="running",
        last_message=running_message,
        schedule_mode=current_state.get("schedule_mode", "interval"),
        next_run_at=current_state.get("next_run_at", "未启用"),
    )
    _append_emby_gap_fill_log([
        f"[{now_str}] [INFO] trigger={trigger_label} mode={run_mode} 后台任务已启动"
    ])

    def _worker() -> None:
        try:
            cfg = load_config()
            result = _run_emby_gap_fill_once(cfg, trigger=trigger_label, preview_only=preview_only)
        except Exception as e:
            err_ts = _format_scheduler_ts(time.time())
            _append_emby_gap_fill_log([
                f"[{err_ts}] [ERROR] trigger={trigger_label} mode={run_mode} 后台任务异常: {type(e).__name__}: {e}"
            ])
            result = {
                "ok": False,
                "status": "error",
                "message": f"后台任务异常：{type(e).__name__}: {e}",
                "summary": {
                    "scanned": 0,
                    "missing": 0,
                    "submitted": 0,
                    "pending": 0,
                    "ignored": 0,
                },
                "missing_items": [],
            }
        _update_emby_gap_fill_state_from_result(result)

    threading.Thread(
        target=_worker,
        name=f"emby-gap-fill-{trigger_label}",
        daemon=True,
    ).start()


def _start_emby_gap_item_background_task(
    *,
    series_id: str,
    title: str,
    season: int,
    missing_episodes: int = 0,
    missing_episode_numbers=None,
    year: str = "",
    trigger: str = "manual_item",
) -> None:
    sid = str(series_id or "").strip()
    show_title = str(title or "").strip()
    season_num = _coerce_season_int(season) or 0
    missing_numbers = _normalize_episode_numbers(missing_episode_numbers or [])
    miss_count = max(0, int(missing_episodes or 0))
    if miss_count <= 0 and missing_numbers:
        miss_count = len(missing_numbers)
    missing_episode_label = _format_emby_missing_episode_detail(missing_numbers, miss_count)
    show_year = str(year or "").strip()
    trigger_label = str(trigger or "manual_item").strip().lower() or "manual_item"
    season_label = f"S{season_num:02d}" if season_num > 0 else ""
    now_str = _format_scheduler_ts(time.time())

    current_state = get_emby_gap_fill_scheduler_state()
    running_message = f"后台执行中：提交 {show_title} {season_label} 补缺..." if show_title and season_label else "后台执行中：提交补缺..."
    _set_emby_gap_fill_scheduler_state(
        enabled=current_state.get("enabled", False),
        running=True,
        last_status="running",
        last_message=running_message,
        schedule_mode=current_state.get("schedule_mode", "interval"),
        next_run_at=current_state.get("next_run_at", "未启用"),
    )
    _append_emby_gap_fill_log([
        f"[{now_str}] [INFO] trigger={trigger_label} mode=item 后台单项补缺任务已启动 title={show_title} season={season_label} miss={miss_count} episodes={missing_episode_label or '-'}"
    ])

    def _worker() -> None:
        try:
            cfg = load_config()
            result = _submit_emby_gap_item(
                cfg,
                series_id=sid,
                title=show_title,
                season=season_num,
                missing_episodes=miss_count,
                missing_episode_numbers=missing_numbers,
                year=show_year,
                trigger=trigger_label,
            )
        except Exception as e:
            err_ts = _format_scheduler_ts(time.time())
            _append_emby_gap_fill_log([
                f"[{err_ts}] [ERROR] trigger={trigger_label} mode=item 后台单项补缺任务异常: {type(e).__name__}: {e}"
            ])
            result = {
                "ok": False,
                "status": "error",
                "message": f"后台单项补缺异常：{type(e).__name__}: {e}",
            }

        status = str((result or {}).get("status") or "error").strip().lower() or "error"
        message = str((result or {}).get("message") or "").strip() or "单项补缺执行完成"
        if status == "success":
            submitted_item = (result or {}).get("submitted_item") if isinstance((result or {}).get("submitted_item"), dict) else {}
            submit_sid = str(submitted_item.get("series_id") or sid).strip()
            submit_season = _coerce_season_int(submitted_item.get("season") or season_num) or 0
            removed_count = _remove_emby_gap_item_from_scheduler_state(submit_sid, submit_season)
            if removed_count > 0:
                message = f"{message}（已从缺失列表移除）"
        state_now = get_emby_gap_fill_scheduler_state()
        _set_emby_gap_fill_scheduler_state(
            last_run_at=_format_scheduler_ts(time.time()),
            last_status=status,
            last_message=message,
            schedule_mode=state_now.get("schedule_mode", "interval"),
            next_run_at=state_now.get("next_run_at", "未启用"),
            enabled=state_now.get("enabled", False),
            running=False,
        )

    threading.Thread(
        target=_worker,
        name=f"emby-gap-item-{trigger_label}",
        daemon=True,
    ).start()


def _tail_lines_by_bytes(lines: list, max_bytes: int) -> list:
    if not lines:
        return []
    if not max_bytes or max_bytes <= 0:
        return list(lines)
    total = 0
    kept = []
    for line in reversed(lines):
        try:
            size = len((str(line) + '\n').encode('utf-8'))
        except Exception:
            size = len(str(line) + '\n')
        if kept and total + size > max_bytes:
            break
        kept.append(line)
        total += size
        if total >= max_bytes:
            break
    return list(reversed(kept))


def _downloader_log_cache_key(max_lines: int, max_bytes: int) -> str:
    try:
        import hashlib
        logs = downloader.download_logs or []
        tail = logs[-1] if logs else ''
        summary = downloader.get_last_download_summary() or {}
        summary_sig = f"{summary.get('file_path','')}|{summary.get('title','')}|{summary.get('resolution','')}"
        raw = f"{len(logs)}|{tail}|{summary_sig}|{max_lines}|{max_bytes}"
        return hashlib.md5(raw.encode('utf-8', errors='ignore')).hexdigest()
    except Exception:
        return f"downloader:{max_lines}:{max_bytes}"


def _downloader_log_output(max_lines: int, max_bytes: int) -> str:
    logs = list(downloader.download_logs or [])
    if max_lines:
        logs = logs[-max_lines:]
    if max_bytes:
        logs = _tail_lines_by_bytes(logs, max_bytes)
    if not logs:
        return "暂无日志。"
    colored = [colorize_log_line(str(line)) for line in logs]
    return "\n".join(reversed(colored))


def _drama_scheduler_loop():
    next_run_ts = 0.0
    last_signature = None

    while not _DRAMA_SCHEDULER_STOP_EVENT.is_set():
        config = load_config()
        cfg = config.get('drama_calendar', {}) if isinstance(config, dict) else {}
        enabled = bool(cfg.get('auto_sync_enabled', False))
        try:
            interval_minutes = int(cfg.get('auto_sync_interval_minutes', 60) or 60)
        except Exception:
            interval_minutes = 60
        interval_minutes = max(1, interval_minutes)
        cron_expr = _normalize_cron_expr(str(cfg.get('auto_sync_cron_expr', '') or ''))
        use_cron = bool(cron_expr)

        signature = (
            enabled,
            interval_minutes,
            cron_expr,
            _drama_sources_csv(cfg.get('source', 'calendar')),
            str(cfg.get('env_key', 'DRAMA_CALENDAR_REGEX')),
            str(cfg.get('env_files', '')),
            bool(cfg.get('include_maoyan_web_heat', True)),
            int(cfg.get('maoyan_top_n', 0) or 0),
            int(cfg.get('maoyan_web_heat_top_n', 0) or 0),
        )

        if signature != last_signature:
            last_signature = signature
            if enabled:
                next_run_ts = time.time() + 5

        if not enabled:
            _set_drama_scheduler_state(enabled=False, running=False, next_run_at='未启用', schedule_mode='interval')
            _DRAMA_SCHEDULER_STOP_EVENT.wait(2)
            continue

        if use_cron and not _cron_expr_valid(cron_expr):
            _set_drama_scheduler_state(
                enabled=True,
                running=False,
                schedule_mode='cron',
                last_status='error',
                last_message=f'Cron 表达式无效: {cron_expr}',
                next_run_at='Cron 表达式无效',
            )
            _DRAMA_SCHEDULER_STOP_EVENT.wait(5)
            continue

        now = time.time()
        if next_run_ts <= 0:
            if use_cron:
                next_run_ts = _next_run_by_cron(cron_expr, now)
            else:
                next_run_ts = now + 5

        if now < next_run_ts:
            _set_drama_scheduler_state(
                enabled=True,
                running=False,
                schedule_mode=('cron' if use_cron else 'interval'),
                next_run_at=_format_scheduler_ts(next_run_ts),
            )
            _DRAMA_SCHEDULER_STOP_EVENT.wait(min(5, max(1, int(next_run_ts - now))))
            continue

        _set_drama_scheduler_state(enabled=True, running=True)
        ok, out, err = _run_drama_calendar_update(cfg, dry_run=False, trigger='scheduler')
        output_lines = [ln for ln in (out or '').splitlines() if ln.strip()]
        err_lines = [ln for ln in (err or '').splitlines() if ln.strip()]
        summary_items = _build_drama_summary_items(output_lines, err_lines, ok=ok, dry_run=False)
        prune_items = []
        prune_count = 0
        prune_mode = ''
        prune_status = ''
        prune_message = ''
        prune_at = ''
        if ok:
            summary = _summarize_drama_output_lines(output_lines, prefer_write=True, max_parts=4) or '自动执行成功'
            status = 'success'
            prune_info = _prune_tv_filters_finished_titles(cfg, trigger='scheduler')
            removed_auto = int(prune_info.get('removed') or 0)
            prune_items = prune_info.get('items') or []
            prune_count = removed_auto
            prune_status = prune_info.get('status') or ''
            prune_message = prune_info.get('message') or ''
            if prune_status == 'skipped':
                prune_mode = 'skipped'
            else:
                prune_mode = 'apply'
                prune_at = _format_scheduler_ts(time.time())
            if removed_auto > 0:
                prune_text = f"自动清理 {removed_auto}"
                current_removed = summary_items.get('removed') if isinstance(summary_items, dict) else ''
                if current_removed and current_removed != '无':
                    summary_items['removed'] = f"{current_removed} / {prune_text}"
                else:
                    summary_items['removed'] = prune_text
                summary = f"{summary} / {prune_text}"
        elif (err or '').strip() == DRAMA_RUN_BUSY_MESSAGE:
            summary = '已有任务在运行，已跳过本次自动调度'
            status = 'success'
            summary_items = {'extract': '', 'removed': '', 'result': '已有任务运行，已跳过'}
        else:
            summary_out = ' | '.join(output_lines[:3]) if output_lines else ''
            summary_err = ' | '.join(err_lines[:3]) if err_lines else '未知错误'
            summary = (summary_out + ' ' + summary_err).strip()
            status = 'error'

        if use_cron:
            next_run_ts = _next_run_by_cron(cron_expr, time.time())
        else:
            next_run_ts = time.time() + interval_minutes * 60
        _set_drama_scheduler_state(
            enabled=True,
            running=False,
            last_run_at=_format_scheduler_ts(time.time()),
            last_status=status,
            last_message=summary,
            last_summary=summary_items,
            last_prune_items=prune_items,
            last_prune_count=prune_count,
            last_prune_mode=prune_mode,
            last_prune_status=prune_status,
            last_prune_message=prune_message,
            last_prune_at=prune_at,
            schedule_mode=('cron' if use_cron else 'interval'),
            next_run_at=_format_scheduler_ts(next_run_ts),
        )

    _set_drama_scheduler_state(running=False, next_run_at='已停止')


def start_drama_scheduler():
    global _DRAMA_SCHEDULER_THREAD
    if _DRAMA_SCHEDULER_THREAD and _DRAMA_SCHEDULER_THREAD.is_alive():
        return
    _DRAMA_SCHEDULER_STOP_EVENT.clear()
    _DRAMA_SCHEDULER_THREAD = threading.Thread(
        target=_drama_scheduler_loop,
        name='drama-calendar-scheduler',
        daemon=True,
    )
    _DRAMA_SCHEDULER_THREAD.start()


def _emby_gap_fill_scheduler_loop():
    next_run_ts = 0.0
    last_signature = None

    while not _EMBY_GAP_FILL_SCHEDULER_STOP_EVENT.is_set():
        config = load_config()
        drama_cfg = config.get("drama_calendar", {}) if isinstance(config, dict) else {}
        if not isinstance(drama_cfg, dict):
            drama_cfg = {}
        emby_cfg = _normalize_emby_gap_fill_config(drama_cfg.get("emby_gap_fill"))
        enabled = bool(emby_cfg.get("enabled", False))
        interval_minutes = int(emby_cfg.get("auto_sync_interval_minutes") or 360)
        interval_minutes = max(1, interval_minutes)
        cron_expr = _normalize_cron_expr(str(emby_cfg.get("auto_sync_cron_expr") or ""))
        use_cron = bool(cron_expr)

        signature = (
            enabled,
            interval_minutes,
            cron_expr,
            str(emby_cfg.get("base_url") or ""),
            bool(emby_cfg.get("api_key")),
            str(emby_cfg.get("user_id") or ""),
            str(emby_cfg.get("library_ids") or ""),
            int(emby_cfg.get("max_series") or 0),
            int(emby_cfg.get("max_missing_requests") or 3),
            int(emby_cfg.get("request_cooldown_hours", 24)),
            bool(emby_cfg.get("only_aired", True)),
        )
        if signature != last_signature:
            last_signature = signature
            if enabled:
                next_run_ts = time.time() + 5

        if not enabled:
            _set_emby_gap_fill_scheduler_state(
                enabled=False,
                running=False,
                next_run_at="未启用",
                schedule_mode="interval",
            )
            _EMBY_GAP_FILL_SCHEDULER_STOP_EVENT.wait(2)
            continue

        if use_cron and not _cron_expr_valid(cron_expr):
            _set_emby_gap_fill_scheduler_state(
                enabled=True,
                running=False,
                schedule_mode="cron",
                last_status="error",
                last_message=f"Cron 表达式无效: {cron_expr}",
                next_run_at="Cron 表达式无效",
            )
            _EMBY_GAP_FILL_SCHEDULER_STOP_EVENT.wait(5)
            continue

        now = time.time()
        if next_run_ts <= 0:
            if use_cron:
                next_run_ts = _next_run_by_cron(cron_expr, now)
            else:
                next_run_ts = now + 5

        if now < next_run_ts:
            _set_emby_gap_fill_scheduler_state(
                enabled=True,
                running=False,
                schedule_mode=("cron" if use_cron else "interval"),
                next_run_at=_format_scheduler_ts(next_run_ts),
            )
            _EMBY_GAP_FILL_SCHEDULER_STOP_EVENT.wait(min(5, max(1, int(next_run_ts - now))))
            continue

        _set_emby_gap_fill_scheduler_state(enabled=True, running=True)
        try:
            result = _run_emby_gap_fill_once(config, trigger="scheduler")
        except Exception as e:
            err_ts = _format_scheduler_ts(time.time())
            _append_emby_gap_fill_log([
                f"[{err_ts}] [ERROR] trigger=scheduler mode=apply 调度任务异常: {type(e).__name__}: {e}"
            ])
            result = {
                "ok": False,
                "status": "error",
                "message": f"调度任务异常：{type(e).__name__}: {e}",
                "summary": {
                    "scanned": 0,
                    "missing": 0,
                    "submitted": 0,
                    "pending": 0,
                },
                "missing_items": [],
            }
        status = str(result.get("status") or "error").strip().lower()
        message = str(result.get("message") or "").strip() or "执行完成"
        summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
        summary_state = {
            "scanned": str(summary.get("scanned", 0) or 0),
            "missing": str(summary.get("missing", 0) or 0),
            "submitted": str(summary.get("submitted", 0) or 0),
            "pending": str(summary.get("pending", 0) or 0),
            "ignored": str(summary.get("ignored", 0) or 0),
        }
        missing_items_state = result.get("missing_items") if isinstance(result.get("missing_items"), list) else []
        submitted_items_state = result.get("submitted_items") if isinstance(result.get("submitted_items"), list) else []
        if missing_items_state and submitted_items_state:
            missing_items_state, _ = _prune_emby_gap_missing_items(missing_items_state, submitted_items_state)
        current_state = get_emby_gap_fill_scheduler_state()
        previous_missing_items = current_state.get("last_missing_items") if isinstance(current_state.get("last_missing_items"), list) else []
        if _should_preserve_previous_emby_missing_items(result, previous_missing_items):
            missing_items_state = list(previous_missing_items)
            if "已保留上次缺失列表" not in message:
                message = f"{message}（本次查漏结果为空，已保留上次缺失列表）"
            if status == "success":
                status = "warning"
            _append_emby_gap_fill_log([
                f"[{_format_scheduler_ts(time.time())}] [WARN] trigger=scheduler mode=apply 本次查漏结果为空，沿用上次缺失列表 count={len(missing_items_state)}"
            ])

        if use_cron:
            next_run_ts = _next_run_by_cron(cron_expr, time.time())
        else:
            next_run_ts = time.time() + interval_minutes * 60

        _set_emby_gap_fill_scheduler_state(
            enabled=True,
            running=False,
            last_run_at=_format_scheduler_ts(time.time()),
            last_status=status,
            last_message=message,
            last_summary=summary_state,
            last_missing_items=missing_items_state,
            schedule_mode=("cron" if use_cron else "interval"),
            next_run_at=_format_scheduler_ts(next_run_ts),
        )

    _set_emby_gap_fill_scheduler_state(running=False, next_run_at="已停止")


def start_emby_gap_fill_scheduler():
    global _EMBY_GAP_FILL_SCHEDULER_THREAD
    if _EMBY_GAP_FILL_SCHEDULER_THREAD and _EMBY_GAP_FILL_SCHEDULER_THREAD.is_alive():
        return
    _EMBY_GAP_FILL_SCHEDULER_STOP_EVENT.clear()
    _EMBY_GAP_FILL_SCHEDULER_THREAD = threading.Thread(
        target=_emby_gap_fill_scheduler_loop,
        name="emby-gap-fill-scheduler",
        daemon=True,
    )
    _EMBY_GAP_FILL_SCHEDULER_THREAD.start()


def load_download_risk_stats():
    default_stats = {
        "blocked_total": 0,
        "reasons": {},
        "last_blocked_reason": "",
        "last_blocked_at": ""
    }
    try:
        if not os.path.exists(DOWNLOAD_RISK_STATS_FILE):
            return default_stats
        with open(DOWNLOAD_RISK_STATS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default_stats
        merged = default_stats.copy()
        merged.update(data)
        if not isinstance(merged.get('reasons'), dict):
            merged['reasons'] = {}
        return merged
    except Exception:
        return default_stats


def load_download_queue_stats():
    default_stats = {
        "queue_size": 0,
        "maxsize": 0,
        "queued_total": 0,
        "dropped_total": 0,
        "last_queued_at": "",
        "last_dropped_at": "",
        "last_drop_reason": "",
        "last_alert_at": "",
        "config_concurrency": 0,
        "effective_concurrency": 0,
        "throttle_active": False,
        "throttle_target_concurrency": 0,
        "throttle_threshold": 0,
        "throttle_recover_threshold": 0,
        "last_throttle_at": "",
        "last_throttle_reason": "",
        "updated_at": ""
    }
    try:
        if not os.path.exists(DOWNLOAD_QUEUE_STATS_FILE):
            return default_stats
        with open(DOWNLOAD_QUEUE_STATS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return default_stats
        merged = default_stats.copy()
        merged.update(data)
        return merged
    except Exception:
        return default_stats


def clear_download_risk_stats():
    try:
        data = {
            "blocked_total": 0,
            "reasons": {},
            "last_blocked_reason": "",
            "last_blocked_at": ""
        }
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(DOWNLOAD_RISK_STATS_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False

# Global Telethon client instance for authentication process in Flask
# This will be short-lived for auth and not the long-running monitor
phone_number_for_auth = None # To store phone number between code request and verification
code_hash_for_auth = None # To store code hash between code request and verification

# --- Web Authentication Decorator ---
def login_required(f):
    is_async_func = inspect.iscoroutinefunction(f)

    @wraps(f)
    async def decorated_function(*args, **kwargs):
        if not session.get('logged_in'):
            flash('请先登录以访问此页面。', 'warning')
            return redirect(url_for('web_login'))
        
        if is_async_func:
            return await f(*args, **kwargs)
        else:
            # If f is synchronous, call it directly.
            # Flask's async context will handle the Response object.
            return f(*args, **kwargs)
            
    return decorated_function

# --- Process Management Logic ---
class ProcessManager:
    def __init__(self, script_path, name, log_buffer_size=200):
        self.script_path = script_path
        self.name = name
        self.process = None
        self.start_time = None
        self.log_buffer = []
        self.log_buffer_size = log_buffer_size
        self.log_file_path = os.path.join(LOG_DIR, f"{self.name.replace(' ', '_')}.log")
        self._log_file_lock = threading.Lock()
        self._log_cache_mtime = None
        self._log_cache_size = None
        self._log_cache_lines = None
        self._log_cache_max_lines = LOG_TAIL_LINES
        self._log_cache_max_bytes = LOG_TAIL_MAX_BYTES
        self._render_cache_key = None
        self._render_cache_output = None
        self._last_size_check = 0.0

    def _append_to_log_file(self, entry):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            with self._log_file_lock:
                with open(self.log_file_path, 'a', encoding='utf-8') as f:
                    f.write(entry + "\n")
                self._trim_log_file_if_needed()
        except Exception:
            pass

    def _trim_log_file_if_needed(self):
        now = time.monotonic()
        if now - self._last_size_check < LOG_FILE_SIZE_CHECK_INTERVAL:
            return
        self._last_size_check = now
        try:
            size = os.path.getsize(self.log_file_path)
        except Exception:
            return
        if size <= LOG_FILE_MAX_BYTES:
            return

        keep_bytes = min(LOG_FILE_TRIM_BYTES, size)
        try:
            with open(self.log_file_path, 'rb') as f:
                if keep_bytes < size:
                    f.seek(-keep_bytes, os.SEEK_END)
                data = f.read()
            with open(self.log_file_path, 'wb') as f:
                f.write(data)
            self._log_cache_mtime = None
            self._log_cache_size = None
            self._log_cache_lines = None
        except Exception:
            pass

    def _current_log_cache_key(self):
        try:
            if os.path.exists(self.log_file_path):
                mtime = os.path.getmtime(self.log_file_path)
                size = os.path.getsize(self.log_file_path)
                return ("file", int(mtime * 1000), size)
        except Exception:
            pass
        return ("buffer", len(self.log_buffer))

    def get_log_cache_key(self, max_lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_MAX_BYTES) -> str:
        key = self._current_log_cache_key()
        return f"{key[0]}:{key[1]}:{key[2] if len(key) > 2 else ''}:{max_lines}:{max_bytes}"

    def get_full_log_lines(self, max_lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_MAX_BYTES):
        """读取日志，进度行只保留最新一条"""
        lines = []
        try:
            if os.path.exists(self.log_file_path):
                mtime = os.path.getmtime(self.log_file_path)
                size = os.path.getsize(self.log_file_path)
                if (
                    self._log_cache_lines is not None
                    and self._log_cache_mtime == mtime
                    and self._log_cache_size == size
                    and self._log_cache_max_lines == max_lines
                    and self._log_cache_max_bytes == max_bytes
                ):
                    lines = list(self._log_cache_lines)
                else:
                    self._trim_log_file_if_needed()
                    lines = _tail_file_lines(self.log_file_path, max_lines=max_lines, max_bytes=max_bytes)
                    self._log_cache_mtime = mtime
                    self._log_cache_size = size
                    self._log_cache_lines = list(lines)
                    self._log_cache_max_lines = max_lines
                    self._log_cache_max_bytes = max_bytes
        except Exception:
            pass
        if not lines:
            lines = list(self.log_buffer)
        
        # 合并连续的进度日志，只保留最新一条
        result = []
        for line in lines:
            is_progress = '下载进度' in line
            if is_progress and result and '下载进度' in result[-1]:
                result[-1] = line  # 替换上一条进度
            else:
                result.append(line)
        return result

    def get_colored_log_output(self, colorizer, empty_text: str = "暂无日志。", max_lines: int = LOG_TAIL_LINES, max_bytes: int = LOG_TAIL_MAX_BYTES) -> str:
        cache_key = self._current_log_cache_key()

        render_key = (cache_key, max_lines, max_bytes)
        if self._render_cache_key == render_key and self._render_cache_output is not None:
            return self._render_cache_output

        lines = self.get_full_log_lines(max_lines=max_lines, max_bytes=max_bytes)
        if not lines:
            output = empty_text
        else:
            colored_log_lines = [colorizer(line) for line in lines]
            output = "\n".join(reversed(colored_log_lines))

        self._render_cache_key = render_key
        self._render_cache_output = output
        return output

    def clear_logs(self):
        self.log_buffer.clear()
        try:
            if os.path.exists(self.log_file_path):
                with open(self.log_file_path, 'w', encoding='utf-8') as f:
                    f.write('')
        except Exception:
            pass

    def start(self):
        if self.process and self.process.poll() is None:
            return True
        try:
            self.log_buffer.clear()
            launch_cmd = [sys.executable, '-u', self.script_path]
            if self.script_path == 'app/bot_monitor.py':
                launch_cmd = [sys.executable, '-u', '-m', 'app.bot_monitor']
            self.process = subprocess.Popen(
                launch_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                cwd=ROOT_DIR,
            )
            self.start_time = time.time()
            threading.Thread(target=self._read_output, args=(self.process.stdout, False), daemon=True).start()
            threading.Thread(target=self._read_output, args=(self.process.stderr, True), daemon=True).start()
            print(f"{self.name} 已启动。")
            return True
        except Exception as e:
            print(f"启动 {self.name} 失败: {e}")
            return False

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
            self.process = None
            self.start_time = None
            return True
        return False

    def status(self):
        if not self.process: return "未启动"
        ret = self.process.poll()
        if ret is None: return "运行中"
        return f"已停止 (Exit Code: {ret})"

    def _read_output(self, pipe, is_error):
        for line in iter(pipe.readline, ''):
            if line:
                entry = f"ERROR: {line.strip()}" if is_error else line.strip()
                if self.script_path == 'app/bot_monitor.py':
                    from downloader_module import downloader
                    downloader.log(line.strip())
                
                # 检测是否为进度日志（单行更新）
                is_progress_log = '下载进度' in entry or '下载完成' in entry
                
                if is_progress_log and len(self.log_buffer) > 0:
                    # 检查最后一条是否也是进度日志
                    last_entry = self.log_buffer[-1]
                    if '下载进度' in last_entry:
                        # 替换最后一条进度日志
                        self.log_buffer[-1] = entry
                    else:
                        # 最后一条不是进度，正常追加
                        self.log_buffer.append(entry)
                else:
                    # 非进度日志或 buffer 为空，正常追加
                    self.log_buffer.append(entry)
                
                # 写入文件时始终追加（保留完整历史）
                self._append_to_log_file(entry)
                
                if len(self.log_buffer) > self.log_buffer_size:
                    self.log_buffer.pop(0)
        pipe.close()

# Initialize managers
tg_monitor_mgr = ProcessManager('telegram_monitor.py', 'Telegram 监控程序')
file_monitor_mgr = ProcessManager('file_monitor.py', '文件监控程序')
bot_monitor_mgr = ProcessManager('app/bot_monitor.py', 'Bot 监控程序')

# Define buffers and processes for backward compatibility with templates and routes
monitor_log_buffer = tg_monitor_mgr.log_buffer
file_monitor_log_buffer = file_monitor_mgr.log_buffer

def _has_file_monitor_tasks(cfg: dict) -> bool:
    tasks = (cfg or {}).get('file_monitoring_tasks', [])
    if not isinstance(tasks, list):
        return False
    for task in tasks:
        if isinstance(task, dict) and (task.get('source_dir') or task.get('destination_dir')):
            return True
    return False

def start_monitor_process(): return tg_monitor_mgr.start()
def stop_monitor_process():
    if tg_monitor_mgr.stop():
        flash("Telegram 监控程序已停止。", "info")
        return True
    return False
def get_monitor_status(): return tg_monitor_mgr.status()

def start_file_monitor_process():
    cfg = load_config()
    if not _has_file_monitor_tasks(cfg):
        # No tasks: keep process stopped to save CPU.
        if file_monitor_mgr.process and file_monitor_mgr.process.poll() is None:
            file_monitor_mgr.stop()
        return False
    return file_monitor_mgr.start()
def stop_file_monitor_process():
    if file_monitor_mgr.stop():
        flash("文件监控程序已停止。", "info")
        return True
    return False
def get_file_monitor_status(): return file_monitor_mgr.status()

def start_bot_monitor_process(): return bot_monitor_mgr.start()
def stop_bot_monitor_process():
    if bot_monitor_mgr.stop():
        flash("Bot 监控程序已停止。", "info")
        return True
    return False
def get_bot_monitor_status(): return bot_monitor_mgr.status()


def _truncate_text(value: str, max_len: int = 120) -> str:
    if not value:
        return ""
    if len(value) <= max_len:
        return value
    if max_len <= 3:
        return value[:max_len]
    return value[: max_len - 3] + "..."


def _parse_log_line(line: str) -> Tuple[str, str, str]:
    """Parse log line like: [ts] [LEVEL] message -> (ts, level, message)."""
    if not line:
        return "", "", ""
    raw = str(line).strip()
    if raw.startswith("ERROR: "):
        raw = raw[len("ERROR: "):].strip()
    ts = ""
    level = ""
    msg = raw
    if raw.startswith("[") and "]" in raw:
        first = raw.find("]")
        ts = raw[1:first]
        rest = raw[first + 1:].strip()
        if rest.startswith("[") and "]" in rest:
            second = rest.find("]")
            level = rest[1:second]
            msg = rest[second + 1:].strip()
        else:
            msg = rest
    return ts, level, msg


def _get_last_log_summary(log_buffer) -> dict:
    last_line = ""
    if log_buffer:
        for item in reversed(log_buffer):
            if isinstance(item, str) and item.strip():
                last_line = item.strip()
                break
    ts, level, msg = _parse_log_line(last_line)
    return {
        "ts": ts,
        "level": level,
        "message": _truncate_text(msg, 120),
    }


def _format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "-"
    try:
        seconds = int(seconds)
    except Exception:
        return "-"
    if seconds < 0:
        seconds = 0
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or parts:
        parts.append(f"{hours}h")
    if minutes or parts:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def _parse_log_ts(ts_str: str) -> Optional[float]:
    if not ts_str:
        return None
    try:
        dt = datetime.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        return dt.timestamp()
    except Exception:
        return None


def _is_within_window(ts_str: str, now_ts: float, window_seconds: int) -> bool:
    if window_seconds <= 0:
        return True
    parsed = _parse_log_ts(ts_str)
    if parsed is None:
        return False
    delta = now_ts - parsed
    return 0 <= delta <= window_seconds


def _get_process_info(manager: ProcessManager) -> dict:
    pid = None
    uptime = "-"
    if manager.process and manager.process.poll() is None:
        try:
            pid = manager.process.pid
        except Exception:
            pid = None
        if manager.start_time:
            uptime = _format_duration(time.time() - manager.start_time)
    return {
        "pid": pid,
        "uptime": uptime,
    }


def _is_error_log(ts: str, level: str, msg: str, raw: str) -> bool:
    if not raw:
        return False
    if str(level or "").upper() == "ERROR":
        return True
    lower = raw.lower()
    if lower.startswith("error:") or "[error]" in lower or " error" in lower or "exception" in lower:
        return True
    if "失败" in raw or "错误" in raw or "异常" in raw:
        return True
    return False


def _find_last_log_match(
    log_buffer,
    *,
    keywords=None,
    predicate=None,
    max_scan: int = 200,
    within_seconds: Optional[int] = None,
    now_ts: Optional[float] = None,
) -> dict:
    if not log_buffer:
        return {"ts": "", "level": "", "message": ""}
    scan = log_buffer[-max_scan:] if len(log_buffer) > max_scan else log_buffer
    keyword_list = [str(k).lower() for k in (keywords or []) if k]
    if within_seconds is not None and now_ts is None:
        now_ts = time.time()
    for item in reversed(scan):
        raw = str(item).strip()
        if not raw:
            continue
        ts, level, msg = _parse_log_line(raw)
        if within_seconds is not None:
            if not _is_within_window(ts, float(now_ts), int(within_seconds)):
                continue
        if predicate:
            if predicate(ts, level, msg, raw):
                return {"ts": ts, "level": level, "message": _truncate_text(msg, 120)}
        elif keyword_list:
            hay = f"{msg}\n{raw}".lower()
            if any(k in hay for k in keyword_list):
                return {"ts": ts, "level": level, "message": _truncate_text(msg, 120)}
    return {"ts": "", "level": "", "message": ""}


def _count_log_matches(
    log_buffer,
    *,
    predicate=None,
    max_scan: int = 200,
    within_seconds: Optional[int] = None,
    now_ts: Optional[float] = None,
) -> int:
    if not log_buffer or not predicate:
        return 0
    count = 0
    scan = log_buffer[-max_scan:] if len(log_buffer) > max_scan else log_buffer
    if within_seconds is not None and now_ts is None:
        now_ts = time.time()
    for item in scan:
        raw = str(item).strip()
        if not raw:
            continue
        ts, level, msg = _parse_log_line(raw)
        if within_seconds is not None:
            if not _is_within_window(ts, float(now_ts), int(within_seconds)):
                continue
        if predicate(ts, level, msg, raw):
            count += 1
    return count


def _build_log_insights(log_buffer, *, window_seconds: Optional[int] = None) -> dict:
    now_ts = time.time() if window_seconds is not None else None
    return {
        "last_activity": _get_last_log_summary(log_buffer),
        "last_error": _find_last_log_match(
            log_buffer,
            predicate=_is_error_log,
            within_seconds=window_seconds,
            now_ts=now_ts,
        ),
        "error_count": _count_log_matches(
            log_buffer,
            predicate=_is_error_log,
            within_seconds=window_seconds,
            now_ts=now_ts,
        ),
        "last_download": _find_last_log_match(
            log_buffer,
            keywords=["下载", "download"],
            within_seconds=window_seconds,
            now_ts=now_ts,
        ),
        "last_transcode": _find_last_log_match(
            log_buffer,
            keywords=["转码", "transcode", "remux"],
            within_seconds=window_seconds,
            now_ts=now_ts,
        ),
        "last_upload": _find_last_log_match(
            log_buffer,
            keywords=["上传", "upload"],
            within_seconds=window_seconds,
            now_ts=now_ts,
        ),
        "last_message": _find_last_log_match(
            log_buffer,
            keywords=["received url", "收到链接", "链接", "url"],
            within_seconds=window_seconds,
            now_ts=now_ts,
        ),
    }


def _load_message_queue_size() -> int:
    try:
        if not os.path.exists(MESSAGE_QUEUE_FILE):
            return 0
        with open(MESSAGE_QUEUE_FILE, "r", encoding="utf-8") as f:
            content = f.read().strip()
        if not content:
            return 0
        data = json.loads(content)
        if isinstance(data, list):
            return len(data)
        return 0
    except Exception:
        return 0

def colorize_log_line(line):
    """Applies CSS classes to log line based on keywords for colorization, supports ANSI color codes."""
    import uuid
    
    # ANSI color code mapping to HTML colors
    ansi_to_html = {
        '\033[0m': '</span>',       # Reset
        '\033[90m': '<span style="color: #888;">',   # Gray (DEBUG)
        '\033[91m': '<span style="color: #dc3545;">',  # Red (ERROR)
        '\033[92m': '<span style="color: #28a745;">',  # Green (Success)
        '\033[93m': '<span style="color: #ffc107;">',  # Yellow (Warning)
        '\033[96m': '<span style="color: #17a2b8;">',  # Cyan (Progress/秒传)
    }
    
    if '\x1b[' not in line:
        return html.escape(line)

    # Step 1: Replace ANSI codes with unique markers before HTML escaping
    markers = {}
    for ansi_code, html_tag in ansi_to_html.items():
        if ansi_code in line:
            marker = f"___ANSI_{uuid.uuid4().hex}___"
            markers[marker] = html_tag
            line = line.replace(ansi_code, marker)
    
    # Step 2: Escape HTML to prevent XSS
    line = html.escape(line)
    
    # Step 3: Restore markers with HTML tags
    for marker, html_tag in markers.items():
        line = line.replace(marker, html_tag)

    # Step 4: Highlight URLs
    try:
        line = re.sub(
            r'(https?://[^\s<]+)',
            r'<span class="text-warning fw-bold text-decoration-underline">\1</span>',
            line,
            flags=re.IGNORECASE,
        )
    except Exception:
        pass
    
    # Step 5: Apply additional colorization based on keywords (only if no ANSI color detected)
    has_ansi_color = any(marker in line for marker in markers.keys()) or '<span style="color:' in line
    if not has_ansi_color:
        if "[ERROR]" in line or "ERROR:" in line or "失败:" in line or "失败。" in line:
            return f'<span class="text-danger fw-bold">{line}</span>'
        elif "[SUCCESS]" in line or "成功" in line or "已启动" in line:
            return f'<span class="text-success fw-bold">{line}</span>'
        elif "[WARNING]" in line or "[WARN]" in line or "警告" in line or "warning" in line:
            return f'<span class="text-warning fw-bold">{line}</span>'
        elif "[INFO]" in line or "INFO:" in line or "info" in line or "正在连接" in line or "已更新" in line:
            return f'<span class="text-info fw-bold">{line}</span>'
    
    return line


# --- Flask Routes ---
@app.route('/')
@login_required
async def index():
    config = load_config()
    download_risk_stats = load_download_risk_stats()
    api_id = config['telegram'].get('api_id')
    api_hash = config['telegram'].get('api_hash')
    bot_token = config.get('bot', {}).get('token')
    
    api_id_env = os.environ.get('TELEGRAM_API_ID')
    api_hash_env = os.environ.get('TELEGRAM_API_HASH')
    bot_token_env = os.environ.get('TELEGRAM_BOT_TOKEN')
    
    # 检查凭证是否直接写在 config.json 中
    # 注意：load_config() 已经尝试用环境变量覆盖了，所以如果 api_id 有值且不是来自环境变量，
    # 那它一定是从 config.json 中读取的基础值且没有对应的环境变量覆盖。
    
    # 这里的逻辑稍作调整：如果环境变量缺失任何一个，且 config.json 中有任何一个值，则提醒
    if not (api_id_env and api_hash_env):
        if api_id or api_hash:
             flash("警告: 建议将 Telegram API 凭据存储在环境变量中而不是 config.json 中。", "warning")
    
    if not bot_token_env and bot_token:
        flash("提示: 建议将 Bot Token 也存储在环境变量 (TELEGRAM_BOT_TOKEN) 中。", "info")

    auth_status = "未认证"
    session_file = os.path.join(CONFIG_DIR, TELEGRAM_SESSION_NAME + '.session') # Updated path
    if os.path.exists(session_file):
        auth_status = "已认证 (会话文件存在)"

    download_queue_stats = load_download_queue_stats()
    
    try:
        log_window_minutes = int(config.get('log_insights_window_minutes', 5) or 0)
    except Exception:
        log_window_minutes = 5
    if log_window_minutes < 0:
        log_window_minutes = 0
    if log_window_minutes > 1440:
        log_window_minutes = 1440
    log_window_seconds = log_window_minutes * 60 if log_window_minutes > 0 else None

    tg_log_insights = _build_log_insights(tg_monitor_mgr.log_buffer, window_seconds=log_window_seconds)
    bot_log_insights = _build_log_insights(bot_monitor_mgr.log_buffer, window_seconds=log_window_seconds)
    _ensure_emby_gap_fill_scheduler_started()
    return render_template('index.html', 
                                  config=config, 
                                  auth_status=auth_status,
                                  monitor_status=get_monitor_status(),
                                  file_monitor_status=get_file_monitor_status(),
                                  bot_monitor_status=get_bot_monitor_status(),
                                  scheduler_state=get_drama_scheduler_state(),
                                  download_risk_stats=download_risk_stats,
                                  download_queue_stats=download_queue_stats,
                                  tg_last_log=tg_log_insights.get('last_activity', {}),
                                  bot_last_log=bot_log_insights.get('last_activity', {}),
                                  bot_log_insights=bot_log_insights,
                                  bot_process_info=_get_process_info(bot_monitor_mgr),
                                  bot_queue_size=_load_message_queue_size(),
                                  log_window_minutes=log_window_minutes)

@app.route('/toggle_debug', methods=['POST'])
@login_required
def toggle_debug():
    config = load_config()
    debug_mode = request.form.get('debug_mode') == 'on'
    config['debug_mode'] = debug_mode
    save_config(config)

    if get_monitor_status() == "运行中":
        stop_monitor_process()
        start_monitor_process()

    flash(f"DEBUG 模式已{'开启' if debug_mode else '关闭'}", "success")
    return redirect(url_for('index'))


@app.route('/update_log_insights_window', methods=['POST'])
@login_required
def update_log_insights_window():
    config = load_config()
    raw = request.form.get('log_insights_window_minutes', config.get('log_insights_window_minutes', 5))
    try:
        minutes = int(raw)
    except Exception:
        minutes = int(config.get('log_insights_window_minutes', 5) or 0)
    if minutes < 0:
        minutes = 0
    if minutes > 1440:
        minutes = 1440
    config['log_insights_window_minutes'] = minutes
    save_config(config)
    label = "全部" if minutes == 0 else f"{minutes} 分钟"
    flash(f"主页概览统计窗口已更新为 {label}。", "success")
    return redirect(url_for('index'))

@app.route('/login', methods=['GET', 'POST'])
async def login():
    global phone_number_for_auth, code_hash_for_auth
    config = load_config()

    api_id_env = os.environ.get('TELEGRAM_API_ID')
    api_hash_env = os.environ.get('TELEGRAM_API_HASH')

    if api_id_env and api_hash_env:
        config['telegram']['api_id'] = int(api_id_env)
        config['telegram']['api_hash'] = api_hash_env
        flash("正在使用环境变量中的 Telegram API 凭据。", "info")

    if request.method == 'POST':
        api_id_input = request.form['api_id']
        api_hash_input = request.form['api_hash']
        phone = request.form['phone']

        try:
            # Save to config only if not using env vars
            if not (api_id_env and api_hash_env):
                config['telegram']['api_id'] = int(api_id_input)
                config['telegram']['api_hash'] = api_hash_input
                save_config(config)

            # Initialize client for authentication
            session_file_path = os.path.join(CONFIG_DIR, TELEGRAM_SESSION_NAME) # Updated path
            telethon_proxy = _build_telethon_proxy_from_config(config)
            telethon_args = {}
            if telethon_proxy:
                telethon_args["proxy"] = telethon_proxy
            flask_telethon_client = TelegramClient(session_file_path, int(api_id_input), api_hash_input, **telethon_args) # Updated session_name
            await flask_telethon_client.connect()

            # Send code request
            send_code_result = await flask_telethon_client.send_code_request(phone)
            
            phone_number_for_auth = phone
            code_hash_for_auth = send_code_result.phone_code_hash
            
            flash(f"验证码已发送到 {phone}，请检查您的 Telegram 应用。", "info")
            
            # Crucially, disconnect the client after sending code request.
            # The session file is already created.
            await flask_telethon_client.disconnect()
            flask_telethon_client = None # Clear global reference
            
            return redirect(url_for('verify_code'))

        except Exception as e:
            flash(f"登录失败: {e}", "error")
            if flask_telethon_client:
                await flask_telethon_client.disconnect()
            flask_telethon_client = None
            return redirect(url_for('login'))
    
    return render_template('login.html', config=config, api_id_env=api_id_env, api_hash_env=api_hash_env)

@app.route('/verify_code', methods=['GET', 'POST'])
async def verify_code():
    global phone_number_for_auth, code_hash_for_auth # No longer need flask_telethon_client globally here

    if not phone_number_for_auth or not code_hash_for_auth:
        flash("请先进行登录。", "warning")
        return redirect(url_for('login'))

    config = load_config()
    api_id_env = os.environ.get('TELEGRAM_API_ID')
    api_hash_env = os.environ.get('TELEGRAM_API_HASH')

    if api_id_env and api_hash_env:
        api_id = int(api_id_env)
        api_hash = api_hash_env
    else:
        api_id = config['telegram'].get('api_id')
        api_hash = config['telegram'].get('api_hash')
    
    session_name = config['telegram'].get('session_name', TELEGRAM_SESSION_NAME)

    # Ensure API credentials are set
    if not api_id or not api_hash:
        flash("Telegram API 凭据未设置。", "error")
        return redirect(url_for('login'))

    # Re-instantiate client, it should load the session created in login
    session_file_path = os.path.join(CONFIG_DIR, session_name) # Updated path
    telethon_proxy = _build_telethon_proxy_from_config(config)
    telethon_args = {}
    if telethon_proxy:
        telethon_args["proxy"] = telethon_proxy
    client_for_verify = TelegramClient(session_file_path, api_id, api_hash, **telethon_args) # Updated session_name
    
    if request.method == 'POST':
        code = request.form['code']
        password = request.form.get('password') # For 2FA

        try:
            await client_for_verify.connect() # Connect the new client

            if password:
                await client_for_verify.sign_in(password=password)
            else:
                await client_for_verify.sign_in(phone=phone_number_for_auth, phone_code_hash=code_hash_for_auth, code=code)
            
            # Authentication successful
            flash("Telegram 认证成功！", "success")
            
            # Disconnect the client used for auth
            await client_for_verify.disconnect()
            # Clear global auth state variables
            phone_number_for_auth = None
            code_hash_for_auth = None

            return redirect(url_for('index'))

        except PhoneCodeExpiredError:
            flash("验证码已过期，请重新发送请求。", "error")
            await client_for_verify.disconnect() # Disconnect on error
            phone_number_for_auth = None
            code_hash_for_auth = None
            return redirect(url_for('login'))
        except PhoneCodeInvalidError:
            flash("验证码错误，请重新输入。", "error")
            # Don't disconnect, user might re-enter code
            if client_for_verify.is_connected():
                await client_for_verify.disconnect()
            return render_template('verify_code.html', show_password_input=True)
        except SessionPasswordNeededError:
            flash("您的账户启用了两步验证。请输入密码。", "info")
            # Don't disconnect, user needs to enter password
            if client_for_verify.is_connected():
                await client_for_verify.disconnect()
            return render_template('verify_code.html', show_password_input=True)
        except Exception as e:
            flash(f"认证失败: {e}", "error")
            if client_for_verify.is_connected():
                await client_for_verify.disconnect() # Disconnect on other errors
            phone_number_for_auth = None
            code_hash_for_auth = None
            return redirect(url_for('login'))
    
    # Ensure client is disconnected if GET request without post
    if client_for_verify.is_connected():
        await client_for_verify.disconnect()
    
    return render_template('verify_code.html')

@app.route('/logout')
@login_required
async def logout():
    session_file = os.path.join(CONFIG_DIR, TELEGRAM_SESSION_NAME + '.session') # Updated path
    if os.path.exists(session_file):
        os.remove(session_file)
        flash("会话文件已清除，您已登出。", "info")
    else:
        flash("没有找到会话文件。", "warning")
    
    # Also stop monitor process if running
    stop_monitor_process()

    return redirect(url_for('index'))

@app.route('/config', methods=['GET', 'POST'])
@login_required
def manage_config():
    config = load_config()
    if request.method == 'POST':
        action = request.form.get('action')
        should_restart_monitor = True
        if action == 'add':
            source_channel = request.form['source_channel']
            target_users = request.form['target_users']
            try:
                source_channel_id = int(source_channel)
                target_user_ids = [uid.strip() for uid in target_users.split(',') if uid.strip()]
                
                # Check if already exists
                if any(entry['source_channel_id'] == source_channel_id for entry in config['channels_to_forward']):
                    flash(f"频道 {source_channel_id} 已存在。", "warning")
                else:
                    config['channels_to_forward'].append({
                        "source_channel_id": source_channel_id,
                        "target_user_ids": target_user_ids
                    })
                    save_config(config)
                    flash("配置添加成功！", "success")
            except ValueError:
                flash("频道 ID 必须是整数；用户 ID 可以是整数或用户名。", "error")
            
        elif action == 'delete':
            channel_id_to_delete = int(request.form['channel_id'])
            config['channels_to_forward'] = [
                entry for entry in config['channels_to_forward'] 
                if entry['source_channel_id'] != channel_id_to_delete
            ]
            save_config(config)
            flash("配置删除成功！", "success")
        
        elif action == 'add_restricted':
            channel_id = request.form['restricted_channel_id']
            download_directory = request.form.get('download_directory', '').strip()
            download_video = request.form.get('download_video') == 'on'
            keep_video_message = request.form.get('keep_video_message') == 'on'
            force_forward_all = request.form.get('force_forward_all') == 'on'
            convert_hdhive = request.form.get('convert_hdhive') == 'on'
            target_user_ids_restricted = request.form['target_user_ids_restricted']
            group_name = request.form.get('group_name', '默认分组').strip()
            channel_name = request.form.get('channel_name', '').strip()
            old_channel_id = request.form.get('old_restricted_channel_id', '').strip()
            
            # 获取关键字和监控类型
            blacklist_keywords = [k.strip() for k in request.form.get('blacklist_keywords', '').split(',') if k.strip()]
            whitelist_keywords = [k.strip() for k in request.form.get('whitelist_keywords', '').split(',') if k.strip()]
            hdhive_include_keywords = [k.strip() for k in request.form.get('hdhive_include_keywords', '').split(',') if k.strip()]
            hdhive_exclude_keywords = [k.strip() for k in request.form.get('hdhive_exclude_keywords', '').split(',') if k.strip()]
            use_tvchannel_filters = request.form.get('use_tvchannel_filters') == 'on'
            monitor_types = request.form.getlist('monitor_types')
            forward_only = False
            forward_enabled = keep_video_message or force_forward_all
            if not monitor_types:
                if forward_enabled:
                    monitor_types = ['all']
                    forward_only = True
                    flash("未选择下载类型，已切换为全类型转发（不下载）。", "info")
                else:
                    monitor_types = ['text']
                    flash("未选择下载类型，已默认改为文本监控。", "info")
            
            # 调试日志
            print(f"DEBUG: channel_id={channel_id}, old_channel_id='{old_channel_id}', keep_video_message={keep_video_message}")
            
            try:
                channel_id_int = int(channel_id)
                target_user_ids_list = [uid.strip() for uid in target_user_ids_restricted.split(',') if uid.strip()]

                # 如果不是转发模式，检查下载目录必须存在
                if not forward_enabled and (not download_directory or not os.path.isdir(download_directory)):
                    # 如果 monitor_types 只包含 'text'，则不需要下载目录
                    if monitor_types != ['text']:
                        flash("下载模式必须指定有效的下载目录。", "error")
                        return redirect(url_for('manage_config'))

                # Check if this is an update (old_channel_id is set)
                if old_channel_id:
                    old_channel_id_int = int(old_channel_id)
                    # Check if channel_id changed and new_id already exists
                    if channel_id_int != old_channel_id_int:
                        if any(entry['channel_id'] == channel_id_int for entry in config['restricted_channels']):
                            flash(f"受限频道 {channel_id_int} 已存在。", "warning")
                            return redirect(url_for('manage_config'))
                    
                    # Update existing channel
                    found = False
                    for entry in config['restricted_channels']:
                        if entry['channel_id'] == old_channel_id_int:
                            entry['channel_id'] = channel_id_int
                            entry['download_directory'] = download_directory
                            entry['download_video'] = download_video
                            entry['keep_video_message'] = keep_video_message
                            entry['force_forward_all'] = force_forward_all
                            entry['convert_hdhive'] = convert_hdhive
                            entry['target_user_ids'] = target_user_ids_list
                            entry['group_name'] = group_name
                            entry['channel_name'] = channel_name
                            entry['blacklist_keywords'] = blacklist_keywords
                            entry['whitelist_keywords'] = whitelist_keywords
                            entry['hdhive_include_keywords'] = hdhive_include_keywords
                            entry['hdhive_exclude_keywords'] = hdhive_exclude_keywords
                            entry['use_tvchannel_filters'] = use_tvchannel_filters
                            entry['monitor_types'] = monitor_types
                            entry['forward_only'] = forward_only
                            found = True
                            break
                    
                    if found:
                        # Update group_order if new group
                        if group_name not in config.get('group_order', []):
                            config.setdefault('group_order', []).append(group_name)
                        save_config(config)
                        flash("受限频道配置已更新！", "success")
                        return redirect(url_for('manage_config'))
                    else:
                        flash("未找到要更新的频道配置。", "error")
                        return redirect(url_for('manage_config'))
                else:
                    # Add new channel
                    if any(entry['channel_id'] == channel_id_int for entry in config['restricted_channels']):
                        flash(f"受限频道 {channel_id_int} 已存在。", "warning")
                        return redirect(url_for('manage_config'))
                    
                    config['restricted_channels'].append({
                        "channel_id": channel_id_int,
                        "download_directory": download_directory,
                        "download_video": download_video,
                        "keep_video_message": keep_video_message,
                        "force_forward_all": force_forward_all,
                        "convert_hdhive": convert_hdhive,
                        "target_user_ids": target_user_ids_list,
                        "group_name": group_name,
                        "channel_name": channel_name,
                        "blacklist_keywords": blacklist_keywords,
                        "whitelist_keywords": whitelist_keywords,
                        "hdhive_include_keywords": hdhive_include_keywords,
                        "hdhive_exclude_keywords": hdhive_exclude_keywords,
                        "use_tvchannel_filters": use_tvchannel_filters,
                        "monitor_types": monitor_types,
                        "forward_only": forward_only
                    })
                    # Update group_order if new group
                    if group_name not in config.get('group_order', []):
                        config.setdefault('group_order', []).append(group_name)
                    save_config(config)
                    flash("受限频道配置添加成功！", "success")
                    return redirect(url_for('manage_config'))
            except ValueError as e:
                flash(f"频道 ID 必须是整数。错误: {str(e)}", "error")

        elif action == 'delete_restricted':
            channel_id_to_delete = int(request.form['restricted_channel_id'])
            config['restricted_channels'] = [
                entry for entry in config['restricted_channels'] 
                if entry['channel_id'] != channel_id_to_delete
            ]
            save_config(config)
            flash("受限频道配置删除成功！", "success")
        
        elif action == 'update_proxy':
            proxy_scope = _normalize_proxy_scope(request.form.get('proxy_scope') or 'service')
            proxy_addr = (request.form.get('proxy_addr') or '').strip()
            proxy_port = (request.form.get('proxy_port') or '').strip()
            proxy_username = (request.form.get('proxy_username') or '').strip()
            proxy_password = (request.form.get('proxy_password') or '').strip()

            _set_proxy_scope(
                config,
                proxy_scope,
                addr=proxy_addr,
                port=proxy_port,
                username=proxy_username,
                password=proxy_password,
            )
            save_config(config)
            flash(f"{_proxy_scope_label(proxy_scope)}已更新！", "success")

        elif action == 'update_hdhive_cookie':
            hdhive_cookie = (request.form.get('hdhive_cookie') or '').strip()
            hdhive_cookie_clear = request.form.get('hdhive_cookie_clear') == 'on'
            threshold_raw = (request.form.get('hdhive_auto_unlock_points_threshold') or '').strip()
            hdhive_base_url = (request.form.get('hdhive_base_url') or '').strip()
            hdhive_open_api_key = (request.form.get('hdhive_open_api_key') or '').strip()
            hdhive_open_api_direct_unlock = (request.form.get('hdhive_open_api_direct_unlock') or 'off').strip().lower() == 'on'
            hdhive_auth_auto_login = request.form.get('hdhive_auth_auto_login') == 'on'
            hdhive_auth_username = (request.form.get('hdhive_auth_username') or '').strip()
            hdhive_auth_password = request.form.get('hdhive_auth_password') or ''
            monitor_enabled = request.form.get('hdhive_cookie_monitor_enabled') == 'on'
            monitor_interval_raw = (request.form.get('hdhive_cookie_monitor_interval_minutes') or '').strip()
            monitor_notify_ids = (request.form.get('hdhive_cookie_monitor_notify_user_ids') or '').strip()
            monitor_on_invalid = (request.form.get('hdhive_cookie_monitor_on_invalid') or 'notify').strip().lower()
            monitor_force_cookie_test = request.form.get('hdhive_cookie_monitor_force_cookie_test') == 'on'
            monitor_auto_refresh = request.form.get('hdhive_cookie_monitor_auto_refresh') == 'on'
            checkin_enabled = request.form.get('hdhive_checkin_enabled') == 'on'
            checkin_mode = (request.form.get('hdhive_checkin_mode') or 'normal').strip().lower()
            checkin_time = (request.form.get('hdhive_checkin_time') or '').strip()
            checkin_run_on_start = request.form.get('hdhive_checkin_run_on_start') == 'on'
            checkin_notify_ids = (request.form.get('hdhive_checkin_notify_user_ids') or '').strip()
            checkin_normal_path = (request.form.get('hdhive_checkin_normal_path') or '').strip()
            checkin_gamble_path = (request.form.get('hdhive_checkin_gamble_path') or '').strip()
            try:
                threshold = int(threshold_raw) if threshold_raw != '' else 0
                if threshold < 0:
                    threshold = 0
            except ValueError:
                threshold = 0
                flash("自动解锁阈值必须是整数，已回退为 0。", "warning")
            try:
                monitor_interval = max(1, int(monitor_interval_raw or 60))
            except Exception:
                monitor_interval = 60
            if monitor_on_invalid not in ("notify", "switch_open_api", "clear_cookie"):
                monitor_on_invalid = "notify"
            if checkin_mode not in ("normal", "gamble"):
                checkin_mode = "normal"
            checkin_time = _format_hdhive_checkin_time(checkin_time or "09:00")

            config['hdhive_auto_unlock_points_threshold'] = threshold
            if hdhive_cookie_clear:
                if 'hdhive_cookie' in config:
                    config.pop('hdhive_cookie', None)
                flash("HDHive Cookie 已清除。", "info")
            elif hdhive_cookie:
                config['hdhive_cookie'] = hdhive_cookie
                flash("HDHive Cookie 已更新！", "success")
            else:
                flash("HDHive Cookie 保持不变。", "info")

            if hdhive_base_url:
                config['hdhive_base_url'] = hdhive_base_url
            if hdhive_open_api_key:
                config['hdhive_open_api_key'] = hdhive_open_api_key
            config['hdhive_open_api_direct_unlock'] = hdhive_open_api_direct_unlock
            existing_hdhive_auth = config.get('hdhive_auth') if isinstance(config.get('hdhive_auth'), dict) else {}
            saved_hdhive_password = str((existing_hdhive_auth or {}).get('password') or '')
            config['hdhive_auth'] = {
                "auto_login": hdhive_auth_auto_login,
                "username": hdhive_auth_username,
                "password": hdhive_auth_password if hdhive_auth_password else saved_hdhive_password,
            }
            config['hdhive_cookie_monitor'] = {
                "enabled": monitor_enabled,
                "interval_minutes": monitor_interval,
                "notify_user_ids": monitor_notify_ids,
                "on_invalid": monitor_on_invalid,
                "force_cookie_test": monitor_force_cookie_test,
                "auto_refresh": monitor_auto_refresh,
            }
            config['hdhive_checkin'] = {
                "enabled": checkin_enabled,
                "mode": checkin_mode,
                "schedule_time": checkin_time,
                "run_on_start": checkin_run_on_start,
                "notify_user_ids": checkin_notify_ids,
                "normal_path": checkin_normal_path,
                "gamble_path": checkin_gamble_path,
            }
            save_config(config)

        elif action == 'update_self_service':
            enabled = request.form.get('self_service_enabled') == 'on'
            public_enabled = request.form.get('self_service_public_enabled') == 'on'
            public_access_key = (request.form.get('self_service_public_access_key') or '').strip()
            public_rate_enabled = request.form.get('self_service_public_rate_limit_enabled') == 'on'
            public_rate_window_raw = (request.form.get('self_service_public_rate_limit_window_seconds') or '').strip()
            public_rate_max_raw = (request.form.get('self_service_public_rate_limit_max_requests') or '').strip()
            target_user_ids = (request.form.get('self_service_target_user_ids') or '').strip()
            notify_user_ids = (request.form.get('self_service_notify_user_ids') or '').strip()
            notify_sender = (request.form.get('self_service_notify_sender') or 'telegram_monitor').strip().lower()
            storage_mode = _normalize_self_service_storage_mode(request.form.get('self_service_storage_mode') or 'any')
            max_results_raw = (request.form.get('self_service_search_max_results') or '').strip()
            cookie_check_mode = (request.form.get('self_service_cookie_check_mode') or 'warn').strip().lower()
            use_open_api = (request.form.get('self_service_use_open_api') or 'off').strip().lower() == 'on'
            resource_provider = _normalize_self_service_resource_provider(request.form.get('self_service_resource_provider') or 'hdhive')
            open_api_rate_limit_raw = (request.form.get('self_service_open_api_rate_limit_per_minute') or '').strip()
            open_api_no_site_fallback_raw = request.form.get('self_service_open_api_no_site_fallback')
            pansou_enabled = request.form.get('pansou_enabled') == 'on'
            pansou_base_url = (request.form.get('pansou_base_url') or '').strip().rstrip("/")
            pansou_auth_token = (request.form.get('pansou_auth_token') or '').strip()
            pansou_cloud_types = ",".join(_parse_csv_tokens(request.form.get('pansou_cloud_types') or '115'))
            pansou_source_type = (request.form.get('pansou_source_type') or 'all').strip().lower()
            pansou_plugins = ",".join(_parse_csv_tokens(request.form.get('pansou_plugins') or ''))
            pansou_channels = ",".join(_parse_csv_tokens(request.form.get('pansou_channels') or DEFAULT_PANSOU_CHANNELS))
            if pansou_source_type not in ("all", "tg", "plugin"):
                pansou_source_type = "all"
            if open_api_no_site_fallback_raw is None:
                open_api_no_site_fallback = bool(config.get("self_service_open_api_no_site_fallback", True))
            else:
                open_api_no_site_fallback = str(open_api_no_site_fallback_raw).strip().lower() in ("1", "true", "on", "yes")
            try:
                max_results = int(max_results_raw) if max_results_raw != '' else 5
            except Exception:
                max_results = 5
            max_results = max(1, min(max_results, 20))
            open_api_rate_limit = _normalize_self_service_open_api_rate_limit_per_minute(
                open_api_rate_limit_raw,
                default=config.get("self_service_open_api_rate_limit_per_minute", _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS) or _HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
            )
            if cookie_check_mode not in ('strict', 'warn', 'off'):
                cookie_check_mode = 'warn'
            try:
                public_rate_window = int(public_rate_window_raw) if public_rate_window_raw != '' else 300
            except Exception:
                public_rate_window = 300
            try:
                public_rate_max = int(public_rate_max_raw) if public_rate_max_raw != '' else 3
            except Exception:
                public_rate_max = 3
            public_rate_window = max(10, min(public_rate_window, 24 * 60 * 60))
            public_rate_max = max(1, min(public_rate_max, 100))

            config['self_service_enabled'] = enabled
            config['self_service_public_enabled'] = public_enabled
            config['self_service_public_access_key'] = public_access_key
            config['self_service_public_rate_limit'] = {
                "enabled": public_rate_enabled,
                "window_seconds": public_rate_window,
                "max_requests": public_rate_max,
            }
            config['self_service_target_user_ids'] = target_user_ids
            config['self_service_notify_user_ids'] = notify_user_ids
            if notify_sender not in ('telegram_monitor', 'userbot', 'bot_monitor', 'bot'):
                notify_sender = 'telegram_monitor'
            config['self_service_notify_sender'] = notify_sender
            config['self_service_storage_mode'] = storage_mode
            config['self_service_search_max_results'] = max_results
            config['self_service_cookie_check_mode'] = cookie_check_mode
            config['self_service_use_open_api'] = use_open_api
            config['self_service_resource_provider'] = resource_provider
            config['self_service_open_api_rate_limit_per_minute'] = open_api_rate_limit
            config['self_service_open_api_no_site_fallback'] = open_api_no_site_fallback
            config['pansou_enabled'] = pansou_enabled
            if pansou_base_url:
                config['pansou_base_url'] = pansou_base_url
            if pansou_auth_token:
                config['pansou_auth_token'] = pansou_auth_token
            config['pansou_cloud_types'] = pansou_cloud_types or '115'
            config['pansou_source_type'] = pansou_source_type
            config['pansou_plugins'] = pansou_plugins
            config['pansou_channels'] = pansou_channels or DEFAULT_PANSOU_CHANNELS
            save_config(config)
            flash("自助观影申请配置已更新！", "success")

        elif action == 'clear_proxy':
            proxy_scope = _normalize_proxy_scope(request.form.get('proxy_scope') or 'service')
            _clear_proxy_scope(config, proxy_scope)
            save_config(config)
            flash(f"{_proxy_scope_label(proxy_scope)}已清除！", "info")

        elif action == 'reorder_groups':
            group_order_str = request.form.get('group_order', '[]')
            try:
                group_order = json.loads(group_order_str)
                config['group_order'] = group_order
                save_config(config)
                return jsonify({"success": True})
            except json.JSONDecodeError as e:
                return jsonify({"error": f"JSON解析错误: {str(e)}"}), 400

        elif action == 'update_bot':
            bot_token = (request.form.get('bot_token') or '').strip()
            if 'bot' not in config:
                config['bot'] = {}
            config['bot']['token'] = bot_token
            save_config(config)
            if get_bot_monitor_status() == "运行中":
                stop_bot_monitor_process()
                start_bot_monitor_process()
                flash("Bot Token 已更新，Bot 监控已自动重启并应用新配置。", "success")
            else:
                flash("Bot Token 已更新！启动 Bot 监控后将使用新配置。", "success")

        elif action == 'update_guangya':
            config['guangya_access_token'] = (request.form.get('guangya_access_token') or '').strip()
            config['guangya_refresh_token'] = (request.form.get('guangya_refresh_token') or '').strip()
            config['guangya_target_cid'] = (request.form.get('guangya_target_cid') or '').strip()
            config['guangya_target_path'] = (request.form.get('guangya_target_path') or '').strip()
            save_config(config)
            if get_bot_monitor_status() == "运行中":
                stop_bot_monitor_process()
                start_bot_monitor_process()
                flash("光鸭云盘配置已更新，Bot 监控已自动重启并应用新配置。", "success")
            else:
                flash("光鸭云盘配置已更新！启动 Bot 监控后将使用新配置。", "success")

        elif action == 'update_filename_blacklist':
            blacklist_str = request.form.get('filename_blacklist_keywords', '')
            blacklist = [k.strip() for k in blacklist_str.split(',') if k.strip()]
            config['filename_blacklist'] = blacklist
            save_config(config)
            flash("文件名清理频率配置已更新！", "success")

        elif action == 'update_global_blacklist':
            global_blacklist_str = request.form.get('global_blacklist_keywords', '')
            global_blacklist = [k.strip() for k in global_blacklist_str.split(',') if k.strip()]
            config['global_blacklist_keywords'] = global_blacklist
            save_config(config)
            flash("全局黑名单关键词已更新！", "success")

        elif action == 'update_monitor_settings':
            raw_limit = (request.form.get('startup_tv_whitelist_scan_limit') or '').strip()
            fallback_limit = int(config.get('startup_tv_whitelist_scan_limit', 20) or 20)
            try:
                limit = int(raw_limit) if raw_limit != '' else fallback_limit
            except Exception:
                limit = fallback_limit
                flash("启动回溯条数必须是整数，已保留原值。", "warning")
            limit = max(0, min(limit, 200))
            config['startup_tv_whitelist_scan_limit'] = limit
            save_config(config)
            flash("监控启动回溯设置已更新！", "success")

        elif action == 'bulk_manage_restricted':
            sub_action = request.form.get('sub_action')
            selected_ids_str = request.form.get('selected_ids', '[]')
            try:
                selected_ids = json.loads(selected_ids_str)
                selected_ids = [int(sid) for sid in selected_ids]
            except:
                flash("选择的频道 ID 无效。", "error")
                return redirect(url_for('manage_config'))

            if sub_action == 'delete':
                config['restricted_channels'] = [
                    entry for entry in config['restricted_channels'] 
                    if entry['channel_id'] not in selected_ids
                ]
                save_config(config)
                flash(f"已批量删除 {len(selected_ids)} 个频道配置。", "success")
            elif sub_action == 'move_group':
                target_group = request.form.get('target_group')
                if not target_group:
                    flash("请选择目标分组。", "warning")
                    return redirect(url_for('manage_config'))
                
                # Handle new group creation
                if target_group == 'NEW_GROUP':
                    flash("请先在单个频道的编辑中手动创建新分组。", "info")
                    return redirect(url_for('manage_config'))

                count = 0
                for entry in config['restricted_channels']:
                    if entry['channel_id'] in selected_ids:
                        entry['group_name'] = target_group
                        count += 1
                
                if count > 0:
                    save_config(config)
                    flash(f"已将 {count} 个频道移动到分组: {target_group}", "success")
                else:
                    flash("未找到匹配的待移动频道。", "warning")

        # After config changes, restart monitor if it was running
        if should_restart_monitor and get_monitor_status() == "运行中":
            stop_monitor_process()
            start_monitor_process()

        return redirect(url_for('manage_config'))

    return render_template(
        'config.html',
        config=config,
        hdhive_cookie_monitor_state=get_hdhive_cookie_monitor_state(),
        hdhive_checkin_state=get_hdhive_checkin_state(),
    )


@app.route('/proxy_config', methods=['GET', 'POST'])
@login_required
def proxy_config():
    config = load_config()
    _ensure_proxy_config_structure(config)

    if request.method == 'POST':
        action = (request.form.get('action') or '').strip()
        proxy_scope = _normalize_proxy_scope(request.form.get('proxy_scope') or 'service')
        if action == 'update_proxy':
            _set_proxy_scope(
                config,
                proxy_scope,
                addr=(request.form.get('proxy_addr') or '').strip(),
                port=(request.form.get('proxy_port') or '').strip(),
                username=(request.form.get('proxy_username') or '').strip(),
                password=(request.form.get('proxy_password') or '').strip(),
            )
            save_config(config)
            flash(f"{_proxy_scope_label(proxy_scope)}已更新！", "success")
        elif action == 'clear_proxy':
            _clear_proxy_scope(config, proxy_scope)
            save_config(config)
            flash(f"{_proxy_scope_label(proxy_scope)}已清除！", "info")
        return redirect(url_for('proxy_config'))

    return render_template('proxy_config.html', config=config)


@app.route('/drama_calendar', methods=['GET', 'POST'])
@login_required
def drama_calendar_settings():
    config = load_config()
    if request.method == 'POST':
        redirect_anchor = ""
        redirect_query = {}
        action_values = request.form.getlist('action')
        action = (action_values[-1] if action_values else request.form.get('action') or '').strip()

        def _drama_cfg_from_form(base: dict) -> dict:
            drama = dict(base or {})
            drama['source'] = _normalize_drama_sources(request.form.getlist('drama_source'))
            drama['home_url'] = (request.form.get('drama_home_url') or '').strip() or 'https://blog.922928.de/'
            drama['post_url'] = (request.form.get('drama_post_url') or '').strip()
            drama['calendar_whitelist_keywords'] = (request.form.get('drama_calendar_whitelist_keywords') or '').strip()
            drama['calendar_blacklist_keywords'] = (request.form.get('drama_calendar_blacklist_keywords') or '').strip()
            exclude_short_drama_raw = request.form.get('drama_exclude_short_drama')
            if exclude_short_drama_raw is None:
                drama['exclude_short_drama'] = bool(drama.get('exclude_short_drama', True))
            else:
                drama['exclude_short_drama'] = exclude_short_drama_raw == 'on'
            drama['maoyan_url'] = (request.form.get('drama_maoyan_url') or '').strip() or 'https://piaofang.maoyan.com/box-office?ver=normal'
            try:
                drama['maoyan_top_n'] = max(0, int((request.form.get('drama_maoyan_top_n') or '0').strip() or 0))
            except Exception:
                drama['maoyan_top_n'] = 0
            drama['include_maoyan_web_heat'] = request.form.get('drama_include_maoyan_web_heat') == 'on'
            drama['maoyan_web_heat_url'] = (request.form.get('drama_maoyan_web_heat_url') or '').strip() or 'https://piaofang.maoyan.com/web-heat'
            try:
                drama['maoyan_web_heat_top_n'] = max(0, int((request.form.get('drama_maoyan_web_heat_top_n') or '0').strip() or 0))
            except Exception:
                drama['maoyan_web_heat_top_n'] = 0
            drama['maoyan_web_movie_url'] = (request.form.get('drama_maoyan_web_movie_url') or '').strip() or 'https://piaofang.maoyan.com/web-heat#4'
            try:
                drama['maoyan_web_movie_top_n'] = max(0, int((request.form.get('drama_maoyan_web_movie_top_n') or '0').strip() or 0))
            except Exception:
                drama['maoyan_web_movie_top_n'] = 0
            drama['maoyan_whitelist_keywords'] = (request.form.get('drama_maoyan_whitelist_keywords') or '').strip()
            drama['maoyan_blacklist_keywords'] = (request.form.get('drama_maoyan_blacklist_keywords') or '').strip()
            drama['maoyan_web_movie_whitelist_keywords'] = (request.form.get('drama_maoyan_web_movie_whitelist_keywords') or '').strip()
            drama['maoyan_web_movie_blacklist_keywords'] = (request.form.get('drama_maoyan_web_movie_blacklist_keywords') or '').strip()
            drama['douban_url'] = _normalize_douban_collection_url(
                (request.form.get('drama_douban_url') or '').strip(),
                fallback_url='https://m.douban.com/subject_collection/tv_american',
            )
            raw_douban_top_n = request.form.get('drama_douban_top_n')
            if raw_douban_top_n is None:
                drama['douban_top_n'] = int(drama.get('douban_top_n', 0) or 0)
            else:
                try:
                    drama['douban_top_n'] = max(0, int((raw_douban_top_n or '0').strip() or 0))
                except Exception:
                    drama['douban_top_n'] = int(drama.get('douban_top_n', 0) or 0)
            def _parse_optional_top_n(field_name: str, fallback_key: str) -> int:
                raw_value = request.form.get(field_name)
                if raw_value is None:
                    return int(drama.get(fallback_key, drama.get('douban_top_n', 0)) or 0)
                try:
                    return max(0, int((raw_value or '0').strip() or 0))
                except Exception:
                    return int(drama.get(fallback_key, drama.get('douban_top_n', 0)) or 0)
            drama['douban_asia_top_n'] = _parse_optional_top_n('drama_douban_asia_top_n', 'douban_asia_top_n')
            drama['douban_domestic_top_n'] = _parse_optional_top_n('drama_douban_domestic_top_n', 'douban_domestic_top_n')
            drama['douban_variety_top_n'] = _parse_optional_top_n('drama_douban_variety_top_n', 'douban_variety_top_n')
            drama['douban_animation_top_n'] = _parse_optional_top_n('drama_douban_animation_top_n', 'douban_animation_top_n')
            drama['douban_whitelist_keywords'] = (request.form.get('drama_douban_whitelist_keywords') or '').strip()
            drama['douban_blacklist_keywords'] = (request.form.get('drama_douban_blacklist_keywords') or '').strip()
            drama['douban_asia_whitelist_keywords'] = (request.form.get('drama_douban_asia_whitelist_keywords') or '').strip()
            drama['douban_asia_blacklist_keywords'] = (request.form.get('drama_douban_asia_blacklist_keywords') or '').strip()
            drama['douban_domestic_whitelist_keywords'] = (request.form.get('drama_douban_domestic_whitelist_keywords') or '').strip()
            drama['douban_domestic_blacklist_keywords'] = (request.form.get('drama_douban_domestic_blacklist_keywords') or '').strip()
            drama['douban_variety_whitelist_keywords'] = (request.form.get('drama_douban_variety_whitelist_keywords') or '').strip()
            drama['douban_variety_blacklist_keywords'] = (request.form.get('drama_douban_variety_blacklist_keywords') or '').strip()
            drama['douban_animation_whitelist_keywords'] = (request.form.get('drama_douban_animation_whitelist_keywords') or '').strip()
            drama['douban_animation_blacklist_keywords'] = (request.form.get('drama_douban_animation_blacklist_keywords') or '').strip()
            try:
                drama['remove_movie_premiere_after_days'] = int((request.form.get('drama_remove_movie_premiere_after_days') or '365').strip() or 365)
            except Exception:
                drama['remove_movie_premiere_after_days'] = 365
            try:
                drama['remove_web_movie_after_days'] = int((request.form.get('drama_remove_web_movie_after_days') or '-1').strip() or -1)
            except Exception:
                drama['remove_web_movie_after_days'] = -1
            try:
                drama['remove_finished_after_days'] = int((request.form.get('drama_remove_finished_after_days') or '-1').strip() or -1)
            except Exception:
                drama['remove_finished_after_days'] = -1
            drama['line_keywords'] = (request.form.get('drama_line_keywords') or '').strip() or '上线,开播'
            drama['title_alias_map'] = (request.form.get('drama_title_alias_map') or '').strip()
            drama['env_files'] = (request.form.get('drama_env_files') or '').strip()
            drama['env_key'] = (request.form.get('drama_env_key') or '').strip() or 'DRAMA_CALENDAR_REGEX'
            drama['backup_before_write'] = request.form.get('drama_backup_before_write') == 'on'
            drama['append_to_whitelist'] = request.form.get('drama_append_to_whitelist') == 'on'
            drama['managed_scope_source_only'] = request.form.get('drama_managed_scope_source_only') == 'on'
            finish_mode = (request.form.get('drama_finish_detect_mode') or 'hybrid').strip().lower()
            if finish_mode not in ('keyword', 'tmdb', 'hybrid'):
                finish_mode = 'hybrid'
            drama['finish_detect_mode'] = finish_mode
            drama['tmdb_api_key'] = (request.form.get('drama_tmdb_api_key') or '').strip()
            drama['tmdb_language'] = (request.form.get('drama_tmdb_language') or '').strip() or 'zh-CN'
            drama['tmdb_region'] = (request.form.get('drama_tmdb_region') or '').strip() or 'CN'
            try:
                drama['tmdb_year_tolerance'] = max(0, int((request.form.get('drama_tmdb_year_tolerance') or '2').strip() or 2))
            except Exception:
                drama['tmdb_year_tolerance'] = 2
            try:
                drama['tmdb_min_score'] = max(1, int((request.form.get('drama_tmdb_min_score') or '70').strip() or 70))
            except Exception:
                drama['tmdb_min_score'] = 70
            drama['auto_sync_enabled'] = request.form.get('drama_auto_sync_enabled') == 'on'
            try:
                drama['auto_sync_interval_minutes'] = max(1, int((request.form.get('drama_auto_sync_interval_minutes') or '60').strip() or 60))
            except Exception:
                drama['auto_sync_interval_minutes'] = 60
            cron_expr = (request.form.get('drama_auto_sync_cron_expr') or '').strip()
            if cron_expr and not _cron_expr_valid(cron_expr):
                flash('Cron 表达式无效，已自动改为按分钟间隔执行。', 'warning')
                cron_expr = ''
            drama['auto_sync_cron_expr'] = cron_expr

            moviepilot_sync = dict(drama.get("moviepilot_sync") or {})
            moviepilot_sync["enabled"] = request.form.get("drama_moviepilot_sync_enabled") == "on"
            moviepilot_sync["base_url"] = (request.form.get("drama_moviepilot_base_url") or "").strip()
            moviepilot_sync["api_token"] = (request.form.get("drama_moviepilot_api_token") or "").strip()
            try:
                moviepilot_sync["timeout_seconds"] = max(
                    3,
                    min(120, int((request.form.get("drama_moviepilot_timeout_seconds") or "15").strip() or 15)),
                )
            except Exception:
                moviepilot_sync["timeout_seconds"] = 15
            drama["moviepilot_sync"] = moviepilot_sync
            return drama

        if action == 'update_drama_calendar_settings':
            drama = _drama_cfg_from_form(config.get('drama_calendar', {}))
            config['drama_calendar'] = drama
            save_config(config)
            _ensure_drama_scheduler_started()
            _ensure_emby_gap_fill_scheduler_started()
            auto_tip = '已开启' if bool(drama.get('auto_sync_enabled')) else '未开启'
            if drama.get('auto_sync_cron_expr'):
                plan_tip = f"Cron: {drama.get('auto_sync_cron_expr')}"
            else:
                plan_tip = f"间隔 {int(drama.get('auto_sync_interval_minutes', 60) or 60)} 分钟"
            flash(f'追剧日历配置已保存。自动抓取：{auto_tip}（{plan_tip}）', 'success')

        elif action == 'add_custom_tv_category':
            raw_name = (request.form.get('custom_category_name') or '').strip()
            raw_keywords = (request.form.get('custom_category_keywords') or '').strip()
            if not raw_name:
                flash('自定义分类名不能为空。', 'warning')
                return redirect(url_for('drama_calendar_settings'))
            tag = _normalize_custom_source_tag(raw_name)
            if not tag:
                flash('自定义分类名无效。', 'warning')
                return redirect(url_for('drama_calendar_settings'))

            keywords = []
            for part in re.split(r'[\n,，]+', raw_keywords):
                cleaned = (part or '').strip()
                if cleaned:
                    keywords.append(cleaned)
            if not keywords:
                flash('请至少填写一个关键词。', 'warning')
                return redirect(url_for('drama_calendar_settings'))

            data = _load_tv_channel_filters()
            titles, raw_entries, whitelist = _extract_tv_filters_titles(data)

            current_norms = set()
            for t in titles:
                norm = _normalize_title_for_match(t)
                if norm:
                    current_norms.add(norm)

            state = _load_drama_calendar_state()
            source_map_for_env = _load_tv_filters_source_map_from_state(state)
            if not source_map_for_env and titles:
                source_map_for_env = _backfill_tv_filters_source_titles(state, titles, raw_entries)

            used_norms = set()
            source_titles_map = {}
            if source_map_for_env:
                for source_tag, source_titles in source_map_for_env.items():
                    if not isinstance(source_titles, list):
                        continue
                    cleaned = []
                    for t in source_titles:
                        norm = _normalize_title_for_match(t)
                        if not norm or norm in used_norms:
                            continue
                        if current_norms and norm not in current_norms:
                            continue
                        used_norms.add(norm)
                        cleaned.append(t)
                    if cleaned:
                        source_titles_map.setdefault(source_tag, []).extend(cleaned)

            untracked = []
            for t in titles:
                norm = _normalize_title_for_match(t)
                if norm and norm not in used_norms:
                    untracked.append(t)
            if untracked:
                source_titles_map.setdefault('manual', []).extend(untracked)
            if raw_entries and 'manual' not in source_titles_map:
                source_titles_map['manual'] = []

            existing = source_titles_map.get(tag, [])
            seen_norm = set()
            for t in existing:
                norm = _normalize_title_for_match(t)
                if norm:
                    seen_norm.add(norm)
            for kw in keywords:
                norm = _normalize_title_for_match(kw)
                if not norm or norm in seen_norm:
                    continue
                seen_norm.add(norm)
                existing.append(kw)
            source_titles_map[tag] = existing

            merged_titles = []
            seen_norm = set()
            for tag_name, tag_titles in source_titles_map.items():
                if not isinstance(tag_titles, list):
                    continue
                for t in tag_titles:
                    norm = _normalize_title_for_match(t)
                    if not norm or norm in seen_norm:
                        continue
                    seen_norm.add(norm)
                    merged_titles.append(t)

            regex_value = _build_regex_from_titles(merged_titles)
            new_whitelist = list(raw_entries)
            if regex_value:
                new_whitelist.append(regex_value)

            if new_whitelist != whitelist:
                drama = data.get('drama') if isinstance(data, dict) else {}
                if not isinstance(drama, dict):
                    drama = {}
                drama['whitelist'] = new_whitelist
                data['drama'] = drama
                if _save_tv_channel_filters(data):
                    flash(f'已新增自定义分类：{raw_name}（{len(existing)} 条）', 'success')
                else:
                    flash('写入 tvchannel_filters.json 失败。', 'error')
                    return redirect(url_for('drama_calendar_settings'))
            else:
                flash('未检测到需要新增的关键词。', 'info')

            tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
            source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
            if not isinstance(source_titles_state, dict):
                source_titles_state = {}
            env_entry = source_titles_state.get(tv_abs)
            if not isinstance(env_entry, dict):
                env_entry = {}
            env_entry[TV_FILTERS_STATE_KEY] = dict(source_titles_map)
            source_titles_state[tv_abs] = env_entry
            state['source_titles'] = source_titles_state
            _save_drama_calendar_state(state)

        elif action == 'update_drama_env_titles':
            group_ids = request.form.getlist('env_group_id')
            if not group_ids:
                flash('没有可更新的条目。', 'warning')
            else:
                data = _load_tv_channel_filters()
                drama = data.get('drama') if isinstance(data, dict) else {}
                if not isinstance(drama, dict):
                    drama = {}
                current_whitelist = drama.get('whitelist') if isinstance(drama, dict) else []
                if not isinstance(current_whitelist, list):
                    current_whitelist = []

                current_titles = []
                current_raw_entries = []
                for entry in current_whitelist:
                    if not isinstance(entry, str):
                        continue
                    extracted = _extract_titles_from_regex_value(entry)
                    if extracted:
                        current_titles.extend(extracted)
                    else:
                        current_raw_entries.append(entry)

                before_norms = set()
                for title in current_titles:
                    norm = _normalize_title_for_match(title)
                    if norm:
                        before_norms.add(norm)
                before_count = len(before_norms)

                tv_abs = os.path.abspath(TV_CHANNEL_FILTERS_FILE)
                current_norms = set()
                for title in current_titles:
                    norm = _normalize_title_for_match(title)
                    if norm:
                        current_norms.add(norm)

                state = _load_drama_calendar_state()
                source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
                if not isinstance(source_titles_state, dict):
                    source_titles_state = {}
                env_entry = source_titles_state.get(tv_abs)
                if not isinstance(env_entry, dict):
                    env_entry = {}
                source_map_for_env = {}
                key_entry = env_entry.get(TV_FILTERS_STATE_KEY)
                if isinstance(key_entry, dict):
                    source_map_for_env = key_entry
                if not source_map_for_env and current_titles:
                    source_map_for_env = _backfill_tv_filters_source_titles(state, current_titles, current_raw_entries)

                base_map = {}
                used_norms = set()
                if source_map_for_env:
                    for source_tag, source_titles in source_map_for_env.items():
                        if not isinstance(source_titles, list):
                            continue
                        cleaned = []
                        for title in source_titles:
                            norm = _normalize_title_for_match(title)
                            if not norm or norm in used_norms or norm not in current_norms:
                                continue
                            used_norms.add(norm)
                            cleaned.append(title)
                        if cleaned:
                            base_map.setdefault(source_tag, []).extend(cleaned)

                untracked = []
                for title in current_titles:
                    norm = _normalize_title_for_match(title)
                    if norm and norm not in used_norms:
                        untracked.append(title)
                if untracked:
                    base_map.setdefault('manual', []).extend(untracked)
                if current_raw_entries and 'manual' not in base_map:
                    base_map['manual'] = []

                edited_titles = {}
                edited_title_tags = set()
                edited_raw_entries = None
                edited_raw_seen = set()
                edited_title_seen = {}
                has_valid_group = False

                def _push_edited_title(tag: str, value: str) -> None:
                    tag = tag or 'manual'
                    cleaned = (value or '').strip()
                    if not cleaned:
                        return
                    norm = _normalize_title_for_match(cleaned)
                    if not norm:
                        return
                    tag_seen = edited_title_seen.setdefault(tag, set())
                    if norm in tag_seen:
                        return
                    tag_seen.add(norm)
                    edited_titles.setdefault(tag, []).append(cleaned)

                def _push_edited_raw(value: str) -> None:
                    cleaned = (value or '').strip()
                    if not cleaned:
                        return
                    if cleaned in edited_raw_seen:
                        return
                    edited_raw_seen.add(cleaned)
                    if edited_raw_entries is None:
                        return
                    edited_raw_entries.append(cleaned)

                for gid in group_ids:
                    tag = (request.form.get(f'group_tag_{gid}') or '').strip() or 'manual'
                    env_path = (request.form.get(f'group_env_{gid}') or '').strip()
                    if env_path and os.path.abspath(env_path) != tv_abs:
                        continue
                    has_valid_group = True

                    titles_key = f'titles_{gid}'
                    titles_list_key = f'title_{gid}[]'
                    if titles_key in request.form:
                        edited_title_tags.add(tag)
                        raw_titles = request.form.get(titles_key) or ''
                        for part in re.split(r'[\n,，]+', raw_titles):
                            _push_edited_title(tag, part)
                    elif titles_list_key in request.form:
                        edited_title_tags.add(tag)
                        orig_list = request.form.getlist(f'orig_{gid}[]')
                        title_list = request.form.getlist(titles_list_key)
                        remove_list = set(request.form.getlist(f'remove_{gid}[]'))
                        for orig, new in zip(orig_list, title_list):
                            if orig in remove_list:
                                continue
                            _push_edited_title(tag, new)

                    raw_text_key = f'raw_{gid}'
                    raw_list_key = f'raw_{gid}[]'
                    if raw_text_key in request.form and raw_list_key not in request.form:
                        if edited_raw_entries is None:
                            edited_raw_entries = []
                        raw_text = request.form.get(raw_text_key) or ''
                        for line in raw_text.splitlines():
                            _push_edited_raw(line)
                    elif raw_list_key in request.form:
                        if edited_raw_entries is None:
                            edited_raw_entries = []
                        orig_raw_list = request.form.getlist(f'orig_raw_{gid}[]')
                        raw_list = request.form.getlist(raw_list_key)
                        remove_raw_list = set(request.form.getlist(f'remove_raw_{gid}[]'))
                        for orig, new in zip(orig_raw_list, raw_list):
                            if orig in remove_raw_list:
                                continue
                            _push_edited_raw(new)

                if not has_valid_group:
                    flash('没有可更新的条目。', 'warning')
                else:
                    candidate_map = {k: list(v) for k, v in base_map.items()}
                    for tag in edited_title_tags:
                        candidate_map[tag] = edited_titles.get(tag, [])

                    if edited_raw_entries is None:
                        raw_entries = list(current_raw_entries)
                    else:
                        raw_entries = list(edited_raw_entries)

                    titles = []
                    per_source_titles = {}
                    seen_norm = set()

                    order = [
                        'calendar',
                        'maoyan',
                        'maoyan_web_movie',
                        'douban',
                        'douban_asia',
                        'douban_domestic',
                        'douban_variety',
                        'douban_animation',
                        'all',
                        'manual',
                        'key',
                        'unknown',
                    ]

                    def _tag_sort(tag_name: str) -> tuple:
                        return (order.index(tag_name) if tag_name in order else len(order), tag_name or '')

                    for tag in sorted(candidate_map.keys(), key=_tag_sort):
                        tag_titles = candidate_map.get(tag) or []
                        cleaned = []
                        tag_seen = set()
                        for title in tag_titles:
                            value = (title or '').strip()
                            if not value:
                                continue
                            norm = _normalize_title_for_match(value)
                            if not norm or norm in tag_seen:
                                continue
                            tag_seen.add(norm)
                            cleaned.append(value)
                            if norm not in seen_norm:
                                seen_norm.add(norm)
                                titles.append(value)
                        if cleaned or (tag == 'manual' and raw_entries):
                            per_source_titles[tag] = cleaned

                    regex_value = _build_regex_from_titles(titles)
                    new_whitelist = list(raw_entries)
                    if regex_value:
                        new_whitelist.append(regex_value)

                    after_count = len(titles)
                    save_ok = True
                    removed_titles_for_mp = _collect_removed_titles(current_titles, titles)
                    if new_whitelist == current_whitelist:
                        flash('未检测到变更。', 'info')
                    else:
                        drama['whitelist'] = new_whitelist
                        data['drama'] = drama
                        if _save_tv_channel_filters(data):
                            flash(f'追剧白名单已更新（{before_count} → {after_count}）。', 'success')
                            ts = time.strftime('%Y-%m-%d %H:%M:%S')
                            _append_drama_calendar_log([
                                f'[{ts}] [INFO] [DRAMA][TV-EDIT] {TV_CHANNEL_FILTERS_FILE} {before_count}->{after_count}',
                            ])
                        else:
                            save_ok = False
                            flash('写入 tvchannel_filters.json 失败。', 'error')
                            ts = time.strftime('%Y-%m-%d %H:%M:%S')
                            _append_drama_calendar_log([
                                f'[{ts}] [ERROR] [DRAMA][TV-EDIT] 写入失败: {TV_CHANNEL_FILTERS_FILE}',
                            ])

                    if save_ok:
                        if removed_titles_for_mp:
                            try:
                                _sync_removed_titles_to_moviepilot(
                                    removed_titles_for_mp,
                                    config.get('drama_calendar', {}) if isinstance(config, dict) else {},
                                    trigger='tv-edit',
                                )
                            except Exception:
                                pass
                        state = _load_drama_calendar_state()
                        source_titles_state = state.get('source_titles') if isinstance(state, dict) else None
                        if not isinstance(source_titles_state, dict):
                            source_titles_state = {}
                        env_entry = source_titles_state.get(tv_abs)
                        if not isinstance(env_entry, dict):
                            env_entry = {}
                        env_entry[TV_FILTERS_STATE_KEY] = dict(per_source_titles)
                        source_titles_state[tv_abs] = env_entry
                        state['source_titles'] = source_titles_state
                        _save_drama_calendar_state(state)

        elif action == 'backfill_tv_filters_sources':
            if not _DRAMA_RUN_LOCK.acquire(blocking=False):
                flash(DRAMA_RUN_BUSY_MESSAGE, 'warning')
            else:
                try:
                    drama_cfg = config.get('drama_calendar', {})
                    ok, source_map, err = _run_drama_calendar_source_map(drama_cfg)
                finally:
                    _DRAMA_RUN_LOCK.release()

                if not ok:
                    flash(f'回填失败：{err}', 'error')
                elif not source_map:
                    flash('未获取到来源数据，无法回填分类。', 'warning')
                else:
                    data = _load_tv_channel_filters()
                    drama = data.get('drama') if isinstance(data, dict) else {}
                    whitelist = drama.get('whitelist') if isinstance(drama, dict) else []
                    if not isinstance(whitelist, list):
                        whitelist = []
                    titles = []
                    raw_entries = []
                    for entry in whitelist:
                        if not isinstance(entry, str):
                            continue
                        extracted = _extract_titles_from_regex_value(entry)
                        if extracted:
                            titles.extend(extracted)
                        else:
                            raw_entries.append(entry)
                    state = _load_drama_calendar_state()
                    per_source = _backfill_tv_filters_source_titles_from_map(state, titles, raw_entries, source_map)
                    if not per_source:
                        flash('未匹配到可分类的剧名，请稍后重试。', 'warning')
                    else:
                        summary_parts = []
                        for tag, items in per_source.items():
                            if not items:
                                continue
                            summary_parts.append(f'{_label_for_source_tag(tag)} {len(items)}')
                        summary = ' / '.join(summary_parts) if summary_parts else '完成'
                        flash(f'已回填分类：{summary}', 'success')
                        ts = time.strftime('%Y-%m-%d %H:%M:%S')
                        _append_drama_calendar_log([
                            f'[{ts}] [INFO] [DRAMA][TV-EDIT] 已回填分类 {summary}',
                        ])

        elif action == 'run_drama_calendar':
            drama_cfg = config.get('drama_calendar', {})
            if request.form.get('drama_source') is not None:
                drama_cfg = _drama_cfg_from_form(drama_cfg)
                config['drama_calendar'] = drama_cfg
                save_config(config)
            run_mode = (request.form.get('run_mode') or 'preview').strip().lower()
            dry_run = run_mode != 'apply'
            ok, out, err = _run_drama_calendar_update(drama_cfg, dry_run=dry_run, trigger='manual')
            output_lines = [ln for ln in (out or '').splitlines() if ln.strip()]
            err_lines = [ln for ln in (err or '').splitlines() if ln.strip()]
            summary_items = _build_drama_summary_items(output_lines, err_lines, ok=ok, dry_run=dry_run)

            if ok:
                label = '预览成功' if dry_run else '写入成功'
                prune_items = []
                prune_count = 0
                prune_mode = ''
                prune_status = ''
                prune_message = ''
                prune_at = ''
                if dry_run:
                    summary = _summarize_drama_output_lines(output_lines, prefer_write=False, max_parts=6) or '无输出'
                    prune_info = _prune_tv_filters_finished_titles(drama_cfg, trigger='preview', dry_run=True)
                    removed_auto = int(prune_info.get('removed') or 0)
                    prune_items = prune_info.get('items') or []
                    prune_count = removed_auto
                    prune_status = prune_info.get('status') or ''
                    prune_message = prune_info.get('message') or ''
                    if prune_status == 'skipped':
                        prune_mode = 'skipped'
                    else:
                        prune_mode = 'preview'
                        prune_at = _format_scheduler_ts(time.time())
                    if removed_auto > 0:
                        prune_text = f"预计清理 {removed_auto}"
                        current_removed = summary_items.get('removed') if isinstance(summary_items, dict) else ''
                        if current_removed and current_removed != '无':
                            summary_items['removed'] = f"{current_removed} / {prune_text}"
                        else:
                            summary_items['removed'] = prune_text
                        summary = f"{summary} / {prune_text}"
                else:
                    summary = _summarize_drama_output_lines(output_lines, prefer_write=True, max_parts=6) or '无输出'
                    prune_info = _prune_tv_filters_finished_titles(drama_cfg, trigger='manual')
                    removed_auto = int(prune_info.get('removed') or 0)
                    prune_items = prune_info.get('items') or []
                    prune_count = removed_auto
                    prune_status = prune_info.get('status') or ''
                    prune_message = prune_info.get('message') or ''
                    if prune_status == 'skipped':
                        prune_mode = 'skipped'
                    else:
                        prune_mode = 'apply'
                        prune_at = _format_scheduler_ts(time.time())
                    if removed_auto > 0:
                        prune_text = f"自动清理 {removed_auto}"
                        current_removed = summary_items.get('removed') if isinstance(summary_items, dict) else ''
                        if current_removed and current_removed != '无':
                            summary_items['removed'] = f"{current_removed} / {prune_text}"
                        else:
                            summary_items['removed'] = prune_text
                        summary = f"{summary} / {prune_text}"
                flash(f'{label}：{summary}', 'success')
                _set_drama_scheduler_state(
                    last_run_at=_format_scheduler_ts(time.time()),
                    last_status='success',
                    last_message=summary,
                    last_summary=summary_items,
                    last_prune_items=prune_items,
                    last_prune_count=prune_count,
                    last_prune_mode=prune_mode,
                    last_prune_status=prune_status,
                    last_prune_message=prune_message,
                    last_prune_at=prune_at,
                )
            elif (err or '').strip() == DRAMA_RUN_BUSY_MESSAGE:
                flash(DRAMA_RUN_BUSY_MESSAGE, 'warning')
                _set_drama_scheduler_state(
                    last_run_at=_format_scheduler_ts(time.time()),
                    last_status='warning',
                    last_message=DRAMA_RUN_BUSY_MESSAGE,
                    last_summary={'extract': '', 'removed': '', 'result': '已有任务运行'},
                    last_prune_items=[],
                    last_prune_count=0,
                    last_prune_mode='',
                    last_prune_status='',
                    last_prune_message='',
                    last_prune_at='',
                )
            else:
                summary_out = ' | '.join(output_lines[:4]) if output_lines else ''
                summary_err = ' | '.join(err_lines[:4]) if err_lines else '未知错误'
                flash(f'追剧日历执行失败：{summary_out} {summary_err}'.strip(), 'error')
                _set_drama_scheduler_state(
                    last_run_at=_format_scheduler_ts(time.time()),
                    last_status='error',
                    last_message=(summary_out + ' ' + summary_err).strip(),
                    last_summary=summary_items,
                    last_prune_items=[],
                    last_prune_count=0,
                    last_prune_mode='',
                    last_prune_status='',
                    last_prune_message='',
                    last_prune_at='',
                )

        elif action == 'run_emby_gap_fill':
            flash("Emby 补缺操作已集中到 Emby 管理页。", "info")
            return redirect(url_for('emby_manage', tab='settings'))

        elif action == 'list_emby_gap_fill':
            flash("Emby 查漏操作已集中到 Emby 管理页。", "info")
            return redirect(url_for('emby_manage', tab='settings'))

        elif action == 'submit_emby_gap_item':
            flash("单项 Emby 补缺提交已集中到 Emby 管理页。", "info")
            return redirect(url_for('emby_manage', tab='settings'))

        elif action == 'clear_drama_calendar_env':
            ok, success_paths, errors = _clear_drama_calendar_tv_filters()
            if ok:
                flash('已清空 tvchannel_filters.json 的追剧白名单。', 'success')
            else:
                flash(f'清空失败：{" | ".join(errors[:3])}', 'error')
        else:
            flash('未识别的提交操作，请刷新页面后重试（如刚升级代码请重启 Web 服务）。', 'warning')

        dest = url_for('drama_calendar_settings', **redirect_query)
        if redirect_anchor:
            dest = f"{dest}{redirect_anchor}"
        return redirect(dest)

    env_edit_sources, env_edit_errors = _build_tv_filters_edit_view()
    return render_template(
        'drama_calendar.html',
        config=config,
        scheduler_state=get_drama_scheduler_state(),
        env_edit_sources=env_edit_sources,
        env_edit_errors=env_edit_errors,
    )

@app.route('/monitor_action', methods=['POST'])
@login_required
def monitor_action():
    action = request.form['action']
    if action == 'start':
        start_monitor_process()
    elif action == 'stop':
        stop_monitor_process()
    
    return redirect(url_for('index'))

@app.route('/monitor_log')
@login_required
def monitor_log():
    cfg = load_config()
    interval, auto_refresh, max_lines, max_bytes = _resolve_log_view_config(cfg)
    log_output = tg_monitor_mgr.get_colored_log_output(
        colorize_log_line,
        empty_text="暂无日志。",
        max_lines=max_lines,
        max_bytes=max_bytes,
    )
    return render_template(
        'log.html',
        log_output=log_output,
        refresh_interval=interval,
        auto_refresh=auto_refresh,
        download_queue_stats=load_download_queue_stats(),
    )

@app.route('/monitor_log_data')
@login_required
def monitor_log_data():
    cfg = load_config()
    _, _, max_lines, max_bytes = _resolve_log_view_config(cfg)
    last_key = (request.args.get("last_key") or "").strip()
    current_key = tg_monitor_mgr.get_log_cache_key(max_lines=max_lines, max_bytes=max_bytes)
    if last_key and last_key == current_key:
        return jsonify({
            "changed": False,
            "key": current_key,
            "download_queue_stats": load_download_queue_stats(),
        })
    log_output = tg_monitor_mgr.get_colored_log_output(
        colorize_log_line,
        empty_text="暂无日志。",
        max_lines=max_lines,
        max_bytes=max_bytes,
    )
    return jsonify({
        "changed": True,
        "key": current_key,
        "log_output": log_output,
        "download_queue_stats": load_download_queue_stats(),
    })


@app.route('/drama_calendar_log')
@login_required
def drama_calendar_log():
    cfg = load_config()
    interval, auto_refresh, max_lines, max_bytes = _resolve_log_view_config(cfg)
    log_lines = _read_drama_calendar_log_lines(max_lines=max_lines, max_bytes=max_bytes)
    colored_log_lines = [colorize_log_line(line) for line in log_lines]
    log_output = "\n".join(reversed(colored_log_lines)) if colored_log_lines else "暂无追剧日志。"
    return render_template(
        'drama_calendar_log.html',
        log_output=log_output,
        refresh_interval=interval,
        auto_refresh=auto_refresh,
    )


@app.route('/drama_calendar_log_data')
@login_required
def drama_calendar_log_data():
    cfg = load_config()
    _, _, max_lines, max_bytes = _resolve_log_view_config(cfg)
    last_key = (request.args.get("last_key") or "").strip()
    current_key = _drama_calendar_log_cache_key(max_lines=max_lines, max_bytes=max_bytes)
    if last_key and last_key == current_key:
        return jsonify({"changed": False, "key": current_key})
    log_lines = _read_drama_calendar_log_lines(max_lines=max_lines, max_bytes=max_bytes)
    colored_log_lines = [colorize_log_line(line) for line in log_lines]
    log_output = "\n".join(reversed(colored_log_lines)) if colored_log_lines else "暂无追剧日志。"
    return jsonify({"changed": True, "key": current_key, "log_output": log_output})

@app.route('/file_config', methods=['GET', 'POST'])
@login_required
def manage_file_config():
    config = load_config()
    download_risk_stats = load_download_risk_stats()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            source_dir = os.path.abspath(request.form['source_dir'])
            destination_dir = os.path.abspath(request.form['destination_dir'])
            action_type = request.form['action_type']
            stable_time = request.form.get('stable_time', 10)
            dir_stable_time = request.form.get('dir_stable_time', 30)
            enable_second_transfer = request.form.get('enable_second_transfer') == 'on'
            enable_mid_copy_check = request.form.get('enable_mid_copy_check') == 'on'
            mid_copy_check_interval = request.form.get('mid_copy_check_interval', 30)
            mid_copy_chunk_size_mb = request.form.get('mid_copy_chunk_size_mb', 8)
            target_cid = (request.form.get('target_cid') or '').strip()
            
            if source_dir == destination_dir:
                flash("源目录和目标目录不能相同。", "error")
                return redirect(url_for('manage_file_config'))

            try:
                stable_time = int(stable_time)
                dir_stable_time = int(dir_stable_time)
                mid_copy_check_interval = int(mid_copy_check_interval)
                mid_copy_chunk_size_mb = int(mid_copy_chunk_size_mb)
                if dir_stable_time < 1:
                    raise ValueError("dir_stable_time must be >= 1")
                if mid_copy_check_interval < 1:
                    raise ValueError("mid_copy_check_interval must be >= 1")
                if mid_copy_chunk_size_mb < 1:
                    raise ValueError("mid_copy_chunk_size_mb must be >= 1")
                delete_source_after_transfer = request.form.get('delete_source_after_transfer') == 'on'
                old_source_dir = request.form.get('old_source_dir') or ''
                old_source_dir = os.path.abspath(old_source_dir) if old_source_dir else ''

                if old_source_dir:
                    if source_dir != old_source_dir and any(
                        task['source_dir'] == source_dir for task in config['file_monitoring_tasks']
                    ):
                        flash(f"源目录 '{source_dir}' 已存在于监控任务中。", "warning")
                    else:
                        updated = False
                        for task in config['file_monitoring_tasks']:
                            if task['source_dir'] == old_source_dir:
                                task.update({
                                    "source_dir": source_dir,
                                    "destination_dir": destination_dir,
                                    "action": action_type,
                                    "stable_time": stable_time,
                                    "dir_stable_time": dir_stable_time,
                                    "handle_duplicate": request.form['handle_duplicate'],
                                    "enable_second_transfer": enable_second_transfer,
                                    "enable_mid_copy_check": enable_mid_copy_check,
                                    "mid_copy_check_interval": mid_copy_check_interval,
                                    "mid_copy_chunk_size": mid_copy_chunk_size_mb * 1024 * 1024,
                                    "target_cid": target_cid,
                                    "delete_source_after_transfer": delete_source_after_transfer
                                })
                                updated = True
                                break
                        if updated:
                            save_config(config)
                            flash("文件监控任务更新成功！", "success")
                        else:
                            flash("未找到要更新的任务，已改为新增。", "warning")
                            config['file_monitoring_tasks'].append({
                                "source_dir": source_dir,
                                "destination_dir": destination_dir,
                                "action": action_type,
                                "stable_time": stable_time,
                                "dir_stable_time": dir_stable_time,
                                "handle_duplicate": request.form['handle_duplicate'],
                                "enable_second_transfer": enable_second_transfer,
                                "enable_mid_copy_check": enable_mid_copy_check,
                                "mid_copy_check_interval": mid_copy_check_interval,
                                "mid_copy_chunk_size": mid_copy_chunk_size_mb * 1024 * 1024,
                                "target_cid": target_cid,
                                "delete_source_after_transfer": delete_source_after_transfer
                            })
                            save_config(config)
                            flash("文件监控任务添加成功！", "success")
                else:
                    # Check if source_dir already exists in tasks
                    if any(task['source_dir'] == source_dir for task in config['file_monitoring_tasks']):
                        flash(f"源目录 '{source_dir}' 已存在于监控任务中。", "warning")
                    else:
                        config['file_monitoring_tasks'].append({
                            "source_dir": source_dir,
                            "destination_dir": destination_dir,
                            "action": action_type,
                            "stable_time": stable_time,
                            "dir_stable_time": dir_stable_time,
                            "handle_duplicate": request.form['handle_duplicate'],
                            "enable_second_transfer": enable_second_transfer,
                            "enable_mid_copy_check": enable_mid_copy_check,
                            "mid_copy_check_interval": mid_copy_check_interval,
                            "mid_copy_chunk_size": mid_copy_chunk_size_mb * 1024 * 1024,
                            "target_cid": target_cid,
                            "delete_source_after_transfer": delete_source_after_transfer
                        })
                        save_config(config)
                        flash("文件监控任务添加成功！", "success")
            except ValueError:
                    flash("稳定时间、目录稳定时间、检测间隔和块大小必须是整数，且大于等于 1。", "error")
            
        elif action == 'delete':
            source_dir_to_delete = request.form['source_dir']
            config['file_monitoring_tasks'] = [
                task for task in config['file_monitoring_tasks'] 
                if task['source_dir'] != source_dir_to_delete
            ]
            save_config(config)
            flash("文件监控任务删除成功！", "success")
        
        elif action == 'update_global':
            allowed_browse_path = request.form.get('allowed_browse_path')
            trace_media_detection = request.form.get('trace_media_detection') == 'on'
            config['trace_media_detection'] = trace_media_detection
            if os.path.isdir(allowed_browse_path):
                config['allowed_browse_path'] = os.path.abspath(allowed_browse_path)
                save_config(config)
                flash(
                    f"浏览与追踪设置已更新！媒体追踪日志: {'[开启]' if trace_media_detection else '[关闭]'}",
                    "success"
                )
            else:
                flash("无效的目录路径。", "error")

        elif action == 'update_115':
            cookie_115 = (request.form.get('cookie_115') or '').strip()
            target_115_cid = (request.form.get('target_115_cid') or '').strip()
            _set_115_cookie(config, cookie_115)
            config['115_target_cid'] = target_115_cid
            save_config(config)
            flash("115 Cookie 已更新！", "success")

        elif action == 'update_guangya':
            config['guangya_access_token'] = (request.form.get('guangya_access_token') or '').strip()
            config['guangya_refresh_token'] = (request.form.get('guangya_refresh_token') or '').strip()
            config['guangya_target_cid'] = (request.form.get('guangya_target_cid') or '').strip()
            config['guangya_target_path'] = (request.form.get('guangya_target_path') or '').strip()
            save_config(config)
            flash("光鸭云盘配置已更新！", "success")

        elif action == 'update_download_risk_control':
            try:
                enabled = request.form.get('risk_enabled') == 'on'
                per_channel_max = int(request.form.get('per_channel_max_downloads_per_minute', 6))
                duplicate_cooldown_seconds = int(request.form.get('duplicate_cooldown_seconds', 300))
                max_single_file_size_mb = int(request.form.get('max_single_file_size_mb', 4096))
                min_free_space_gb = float(request.form.get('min_free_space_gb', 5))
                queue_maxsize = int(request.form.get('download_queue_maxsize', config.get('download_queue_maxsize', 200)))
                queue_alert_threshold = int(request.form.get('download_queue_alert_threshold', config.get('download_queue_alert', {}).get('threshold', 100)))
                queue_alert_cooldown = int(request.form.get('download_queue_alert_cooldown_seconds', config.get('download_queue_alert', {}).get('cooldown_seconds', 600)))
                queue_alert_enabled = request.form.get('download_queue_alert_enabled') == 'on'
                queue_alert_notify = (request.form.get('download_queue_alert_notify_user_ids') or '').strip()
                queue_throttle_enabled = request.form.get('download_queue_throttle_enabled') == 'on'
                queue_throttle_threshold = int(
                    request.form.get(
                        'download_queue_throttle_threshold',
                        config.get('download_queue_throttle', {}).get('threshold', queue_alert_threshold),
                    )
                )
                queue_throttle_recover_threshold = int(
                    request.form.get(
                        'download_queue_throttle_recover_threshold',
                        config.get('download_queue_throttle', {}).get('recover_threshold', 0),
                    )
                )
                queue_throttle_min_concurrency = int(
                    request.form.get(
                        'download_queue_throttle_min_concurrency',
                        config.get('download_queue_throttle', {}).get('min_concurrency', 1),
                    )
                )

                if per_channel_max < 0 or duplicate_cooldown_seconds < 0 or max_single_file_size_mb < 0 or min_free_space_gb < 0:
                    raise ValueError
                if queue_maxsize < 10:
                    raise ValueError
                if queue_alert_threshold < 1 or queue_alert_cooldown < 30:
                    raise ValueError
                if queue_throttle_threshold < 1 or queue_throttle_min_concurrency < 1 or queue_throttle_recover_threshold < 0:
                    raise ValueError
                if queue_throttle_recover_threshold >= queue_throttle_threshold and queue_throttle_recover_threshold > 0:
                    queue_throttle_recover_threshold = 0

                config['download_risk_control'] = {
                    'enabled': enabled,
                    'per_channel_max_downloads_per_minute': per_channel_max,
                    'duplicate_cooldown_seconds': duplicate_cooldown_seconds,
                    'max_single_file_size_mb': max_single_file_size_mb,
                    'min_free_space_gb': min_free_space_gb,
                }
                config['download_queue_maxsize'] = min(5000, max(10, queue_maxsize))
                config['download_queue_alert'] = {
                    'enabled': queue_alert_enabled,
                    'threshold': max(1, queue_alert_threshold),
                    'cooldown_seconds': max(30, queue_alert_cooldown),
                    'notify_user_ids': queue_alert_notify,
                }
                config['download_queue_throttle'] = {
                    'enabled': queue_throttle_enabled,
                    'threshold': max(1, queue_throttle_threshold),
                    'recover_threshold': max(0, queue_throttle_recover_threshold),
                    'min_concurrency': max(1, queue_throttle_min_concurrency),
                }
                save_config(config)
                flash("下载风控设置已更新！", "success")
            except ValueError:
                flash("下载风控参数必须是大于等于 0 的数字。", "error")

        # After config changes, restart monitor if it was running
        if get_file_monitor_status() == "运行中":
            if _has_file_monitor_tasks(config):
                stop_file_monitor_process()
                start_file_monitor_process()
            else:
                stop_file_monitor_process()

        return redirect(url_for('manage_file_config'))

    return render_template('file_config.html', config=config, download_risk_stats=download_risk_stats)

@app.route('/file_monitor_action', methods=['POST'])
@login_required
def file_monitor_action():
    action = request.form['action']
    if action == 'start':
        if not _has_file_monitor_tasks(load_config()):
            flash("未配置文件监控任务，无法启动。", "warning")
        else:
            start_file_monitor_process()
    elif action == 'stop':
        stop_file_monitor_process()
    
    return redirect(url_for('index'))

@app.route('/file_monitor_log')
@login_required
def file_monitor_log():
    cfg = load_config()
    interval, auto_refresh, max_lines, max_bytes = _resolve_log_view_config(cfg)
    log_output = file_monitor_mgr.get_colored_log_output(
        colorize_log_line,
        empty_text="暂无日志。",
        max_lines=max_lines,
        max_bytes=max_bytes,
    )
    return render_template(
        'file_monitor_log.html',
        log_output=log_output,
        refresh_interval=interval,
        auto_refresh=auto_refresh,
    )

@app.route('/file_monitor_log_data')
@login_required
def file_monitor_log_data():
    cfg = load_config()
    _, _, max_lines, max_bytes = _resolve_log_view_config(cfg)
    last_key = (request.args.get("last_key") or "").strip()
    current_key = file_monitor_mgr.get_log_cache_key(max_lines=max_lines, max_bytes=max_bytes)
    if last_key and last_key == current_key:
        return jsonify({"changed": False, "key": current_key})
    log_output = file_monitor_mgr.get_colored_log_output(
        colorize_log_line,
        empty_text="暂无日志。",
        max_lines=max_lines,
        max_bytes=max_bytes,
    )
    return jsonify({"changed": True, "key": current_key, "log_output": log_output})

@app.route('/clear_monitor_log', methods=['POST'])
@login_required
def clear_monitor_log():
    tg_monitor_mgr.clear_logs()
    flash("Telegram 监控日志已清除。", "info")
    return redirect(url_for('monitor_log'))


@app.route('/clear_drama_calendar_log', methods=['POST'])
@login_required
def clear_drama_calendar_log():
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(DRAMA_CALENDAR_LOG_FILE, 'w', encoding='utf-8') as f:
            f.write('')
        flash("追剧日志已清除。", "info")
    except Exception:
        flash("追剧日志清除失败。", "error")
    return redirect(url_for('drama_calendar_log'))

@app.route('/clear_file_monitor_log', methods=['POST'])
@login_required
def clear_file_monitor_log():
    file_monitor_mgr.clear_logs()
    flash("文件监控日志已清除。", "info")
    return redirect(url_for('file_monitor_log'))


@app.route('/clear_download_risk_stats', methods=['POST'])
@login_required
def clear_download_risk_stats_route():
    if clear_download_risk_stats():
        flash("下载风控统计已清零。", "success")
    else:
        flash("下载风控统计清零失败。", "error")
    return redirect(url_for('index'))

@app.route('/download_monitor_log')
@login_required
def download_monitor_log():
    if not os.path.exists(tg_monitor_mgr.log_file_path):
        flash("暂无 Telegram 监控日志可下载。", "warning")
        return redirect(url_for('monitor_log'))
    return send_file(
        tg_monitor_mgr.log_file_path,
        as_attachment=True,
        download_name=f"telegram_monitor_{time.strftime('%Y%m%d_%H%M%S')}.log",
        mimetype='text/plain'
    )


@app.route('/download_drama_calendar_log')
@login_required
def download_drama_calendar_log():
    if not os.path.exists(DRAMA_CALENDAR_LOG_FILE):
        flash("暂无追剧日志可下载。", "warning")
        return redirect(url_for('drama_calendar_log'))
    return send_file(
        DRAMA_CALENDAR_LOG_FILE,
        as_attachment=True,
        download_name=f"drama_calendar_{time.strftime('%Y%m%d_%H%M%S')}.log",
        mimetype='text/plain'
    )

@app.route('/download_file_monitor_log')
@login_required
def download_file_monitor_log():
    if not os.path.exists(file_monitor_mgr.log_file_path):
        flash("暂无文件监控日志可下载。", "warning")
        return redirect(url_for('file_monitor_log'))
    return send_file(
        file_monitor_mgr.log_file_path,
        as_attachment=True,
        download_name=f"file_monitor_{time.strftime('%Y%m%d_%H%M%S')}.log",
        mimetype='text/plain'
    )

@app.route('/bot_monitor_action', methods=['POST'])
@login_required
def bot_monitor_action():
    action = request.form['action']
    if action == 'start':
        start_bot_monitor_process()
    elif action == 'stop':
        stop_bot_monitor_process()
    
    return redirect(url_for('index'))

@app.route('/api/get_channel_info', methods=['POST'])
@login_required
async def api_get_channel_info():
    try:
        data = request.get_json(silent=True)
        if not data:
            return jsonify({"error": "无效的 JSON 请求"}), 400
            
        channel_id = data.get('channel_id')
        if not channel_id:
            return jsonify({"error": "缺少频道 ID"}), 400
        
        config = load_config()
        # 兼容环境变量和配置文件
        api_id = os.environ.get('TELEGRAM_API_ID') or config['telegram'].get('api_id')
        api_hash = os.environ.get('TELEGRAM_API_HASH') or config['telegram'].get('api_hash')
        
        if not api_id or not api_hash:
            return jsonify({"error": "未配置 API ID 或 API Hash"}), 400
            
        session_name = config['telegram'].get('session_name', TELEGRAM_SESSION_NAME)
        # 确保路径正确，如果是相对路径，基于项目的 config 目录
        if not os.path.isabs(CONFIG_DIR):
            project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            actual_config_dir = os.path.join(project_root, 'config')
        else:
            actual_config_dir = CONFIG_DIR
            
        session_file_path = os.path.join(actual_config_dir, session_name)
        
        # 检查会话文件是否存在
        if not os.path.exists(session_file_path + '.session'):
            return jsonify({"error": "Telegram 会话文件不存在，请先登录认证"}), 404

        telethon_proxy = _build_telethon_proxy_from_config(config)
        telethon_args = {}
        if telethon_proxy:
            telethon_args["proxy"] = telethon_proxy
        client = TelegramClient(session_file_path, int(api_id), api_hash, **telethon_args)
        try:
            # 尝试连接，设置等待时间以防卡死
            await asyncio.wait_for(client.connect(), timeout=10)
            
            if not await client.is_user_authorized():
                await client.disconnect()
                return jsonify({"error": "Telegram 未认证，请重新登录"}), 401
                
            try:
                cid = int(channel_id)
                entity = await client.get_entity(cid)
                title = getattr(entity, 'title', None) or getattr(entity, 'username', None) or str(cid)
                await client.disconnect()
                return jsonify({"success": True, "title": title})
            except Exception as e:
                await client.disconnect()
                return jsonify({"error": f"获取频道信息失败: {str(e)}"}), 500
        except asyncio.TimeoutError:
            return jsonify({"error": "连接 Telegram 超时，可能是网络问题或数据库被占用 (请尝试停止监控进程再试)"}), 504
        except Exception as e:
            error_msg = str(e)
            if "database is locked" in error_msg.lower():
                return jsonify({"error": "数据库已锁定。请先停止监控主程序，然后再获取名称 (同一个会话不能同时被两个进程打开)"}), 503
            return jsonify({"error": f"Telegram 连接错误: {error_msg}"}), 500
    except Exception as e:
        # 最后的保底捕获，确保返回的是 JSON 而不是 HTML 错误页
        return jsonify({"error": f"服务器内部错误: {str(e)}"}), 500

@app.route('/downloader')
@login_required
def downloader_page():
    config = load_config()
    interval, auto_refresh, _, _ = _resolve_log_view_config(config)
    # Use project root/downloads as default if not set
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    default_path = config.get('downloader', {}).get('default_path')
    quality_mode = config.get('downloader', {}).get('quality_mode', 'balanced_hd')
    if quality_mode not in ('super_fast_720p', 'fast_compatible', 'balanced_hd', 'ultra_quality'):
        quality_mode = 'balanced_hd'
    if not default_path:
        default_path = os.path.join(project_root, 'downloads')
    return render_template(
        'downloader.html',
        default_path=default_path,
        quality_mode=quality_mode,
        refresh_interval=interval,
        auto_refresh=auto_refresh,
    )


@app.route('/emby_manage', methods=['GET', 'POST'], strict_slashes=False)
@app.route('/emby', methods=['GET', 'POST'], strict_slashes=False)
@login_required
def emby_manage():
    config = load_config()
    scan_duplicates = request.args.get("scan") == "duplicates"
    active_tab = request.args.get("tab") or "dashboard"
    active_tab = active_tab if active_tab in ("dashboard", "playback", "duplicates", "organize", "settings") else "dashboard"

    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "update_emby_settings":
            drama_cfg = config.setdefault("drama_calendar", {})
            drama_cfg["emby_gap_fill"] = _emby_gap_cfg_from_form(drama_cfg.get("emby_gap_fill"))
            config["drama_calendar"] = drama_cfg
            save_config(config)
            _ensure_emby_gap_fill_scheduler_started()
            flash("Emby 配置已保存。", "success")
            return redirect(url_for("emby_manage", tab="settings"))
        if action == "run_emby_gap_fill":
            _ensure_emby_gap_fill_scheduler_started()
            _start_emby_gap_fill_background_task(trigger="manual", preview_only=False)
            flash("Emby 自动补缺任务已提交后台执行，请稍后查看状态区与日志。", "info")
            return redirect(url_for("emby_manage", tab="settings"))
        if action == "list_emby_gap_fill":
            _ensure_emby_gap_fill_scheduler_started()
            _start_emby_gap_fill_background_task(trigger="manual_preview", preview_only=True)
            flash("Emby 查漏任务已提交后台执行，请稍后刷新页面查看缺失列表。", "info")
            return redirect(url_for("emby_manage", tab="settings"))
        if action == "submit_emby_gap_item":
            series_id = (request.form.get("emby_series_id") or "").strip()
            title = (request.form.get("emby_title") or "").strip()
            year = (request.form.get("emby_year") or "").strip()
            season_raw = (request.form.get("emby_season") or "").strip()
            season_label_raw = (request.form.get("emby_season_label") or "").strip()
            missing_raw = (request.form.get("emby_missing_episodes") or "").strip()
            missing_numbers_raw = (request.form.get("emby_missing_episode_numbers") or "").strip()
            season_num = _coerce_season_int(season_raw)
            if not season_num and season_label_raw:
                m = re.search(r"(\d{1,2})", season_label_raw)
                if m:
                    season_num = _coerce_season_int(m.group(1))
            if not season_num:
                season_num = 0
            try:
                missing_episodes = max(0, int(missing_raw or 0))
            except Exception:
                missing_episodes = 0
            missing_episode_numbers = _normalize_episode_numbers(missing_numbers_raw)
            if missing_episodes <= 0 and missing_episode_numbers:
                missing_episodes = len(missing_episode_numbers)
            if not series_id or not title or season_num <= 0:
                flash("缺少提交参数（剧名/季/series_id）。", "danger")
            else:
                _start_emby_gap_item_background_task(
                    series_id=series_id,
                    title=title,
                    season=season_num,
                    missing_episodes=missing_episodes,
                    missing_episode_numbers=missing_episode_numbers,
                    year=year,
                    trigger="manual_emby_manage",
                )
                flash(f"已提交后台补缺任务：{title} S{season_num:02d}，请稍后查看状态与日志。", "info")
            return redirect(url_for("emby_manage", tab="settings"))
        if action in ("scan_duplicates", "save_emby_delete_auth", "bulk_delete_emby_versions", "delete_emby_item", "delete_emby_alternate_sources"):
            return _handle_emby_media_post(config, action)
    context = _build_emby_manage_context(config, scan_duplicates=scan_duplicates, active_tab=active_tab)
    context["active_tab"] = active_tab
    return render_template("emby_manage.html", **context)


@app.route('/emby_manage_scan_status', strict_slashes=False)
@app.route('/emby_scan_status', strict_slashes=False)
@login_required
def emby_scan_status():
    active_tab = request.args.get("tab") or "duplicates"
    active_tab = active_tab if active_tab in ("duplicates", "organize") else "duplicates"
    selected_library_ids = _parse_emby_library_ids(request.args.getlist("library_id"))
    year_filter = _emby_duplicate_year_filter_from_request_args()
    organize_filter = _emby_organize_filter_from_request_args()
    state = _get_matching_emby_duplicate_scan_state(active_tab, selected_library_ids, year_filter, organize_filter)
    query = _emby_duplicate_scan_query(active_tab, selected_library_ids, year_filter, organize_filter)
    status = str(state.get("status") or "idle")
    return jsonify({
        "found": bool(state.get("matches")),
        "status": status,
        "done": status in ("success", "error"),
        "message": state.get("message") or "",
        "error": state.get("error") or "",
        "scanned_count": int(state.get("scanned_count") or 0),
        "group_count": len(state.get("groups") or []) if isinstance(state.get("groups"), list) else 0,
        "updated_at": state.get("updated_at") or 0,
        "redirect_url": f"{url_for('emby_manage')}?{urlencode(query)}",
    })


def _handle_emby_media_post(config: dict, action: str):
    if action == "scan_duplicates":
        selected_library_ids = _parse_emby_library_ids(request.form.getlist("library_id"))
        year_filter = _emby_duplicate_year_filter_from_form()
        organize_filter = _emby_organize_filter_from_form()
        active_tab = str(request.form.get("tab") or request.args.get("tab") or "duplicates").strip()
        if active_tab not in ("duplicates", "organize"):
            active_tab = "duplicates"
        started = _start_emby_duplicate_scan_background(config, active_tab, selected_library_ids, year_filter, organize_filter if active_tab == "organize" else {})
        query = _emby_duplicate_scan_query(active_tab, selected_library_ids, year_filter, organize_filter)
        redirect_url = f"{url_for('emby_manage')}?{urlencode(query)}"
        status_url = f"{url_for('emby_scan_status')}?{urlencode(query)}"
        message = "Emby 扫描已转入后台运行，切换页面不会中断。" if started else "当前已有 Emby 扫描正在后台运行，请稍后查看结果。"
        if _wants_json_response():
            return jsonify({
                "success": True,
                "started": bool(started),
                "message": message,
                "redirect_url": redirect_url,
                "status_url": status_url,
            }), 202
        if started:
            flash(message, "info")
        else:
            flash(message, "warning")
        return redirect(redirect_url)

    if action == "save_emby_delete_auth":
        username = (request.form.get("emby_delete_username") or "").strip()
        password = request.form.get("emby_delete_password") or ""
        drama_cfg = config.setdefault("drama_calendar", {})
        emby_cfg = _normalize_emby_gap_fill_config((drama_cfg or {}).get("emby_gap_fill"))
        binding, err = _emby_authenticate_public_user(
            emby_cfg.get("base_url") or "",
            username,
            password,
            timeout=20,
        )
        access_token = str((binding or {}).get("access_token") or "").strip()
        if not binding or not access_token:
            flash(err or "Emby 登录失败，未获取到 AccessToken。", "danger")
        else:
            emby_cfg["delete_access_token"] = access_token
            emby_cfg["delete_user_id"] = str(binding.get("id") or "").strip()
            emby_cfg["delete_user_name"] = str(binding.get("name") or username).strip()
            drama_cfg["emby_gap_fill"] = emby_cfg
            config["drama_calendar"] = drama_cfg
            save_config(config)
            flash(f"Emby 删除认证已保存：{emby_cfg['delete_user_name']}", "success")
        target_tab = str(request.form.get("tab") or "organize").strip()
        if target_tab not in ("duplicates", "organize"):
            target_tab = "organize"
        return redirect(url_for("emby_manage", tab=target_tab))

    if action == "bulk_delete_emby_versions":
        selected_library_ids = _parse_emby_library_ids(request.form.getlist("library_id"))
        year_filter = _emby_duplicate_year_filter_from_form()
        version_payloads = request.form.getlist("selected_version")
        _append_emby_gap_fill_log([
            f"[{_format_scheduler_ts(time.time())}] [INFO] Emby 批量删除表单收到 count={len(version_payloads)}"
        ])
        if not version_payloads:
            flash("请先勾选要删除的版本。", "warning")
            return _emby_redirect_to_duplicate_scan(selected_library_ids, year_filter)
        success_count, errors = _emby_delete_selected_versions(config, version_payloads)
        if _wants_json_response():
            return jsonify({
                "success": success_count > 0 and not errors,
                "deleted": success_count,
                "errors": errors[:5],
                "message": f"已删除 {success_count} 个版本" if success_count else "没有版本被删除",
            }), (200 if success_count else 400)
        if success_count:
            flash(f"已提交 {success_count} 个 Emby 版本删除请求。如果重新扫描仍显示，请确认 Emby 用户具备媒体删除权限。", "success")
        if errors:
            flash("部分版本删除失败：" + "；".join(errors[:5]), "danger")
        return _emby_redirect_to_duplicate_scan(selected_library_ids, year_filter)

    if action == "delete_emby_item":
        item_id = (request.form.get("item_id") or "").strip()
        item_name = (request.form.get("item_name") or "").strip()
        selected_library_ids = _parse_emby_library_ids(request.form.getlist("library_id"))
        year_filter = _emby_duplicate_year_filter_from_form()
        _append_emby_gap_fill_log([
            f"[{_format_scheduler_ts(time.time())}] [INFO] Emby 单项删除表单收到 action=delete_emby_item item_id={item_id or '-'} name={item_name or '-'}"
        ])
        ok, err = _delete_emby_version_via_emby(
            config,
            action="item",
            item_id=item_id,
        )
        if ok:
            msg = f"已处理删除：{item_name or item_id}。"
            if err:
                msg += err
            if _wants_json_response():
                return jsonify({"success": True, "message": msg, "item_id": item_id})
            flash(msg, "success")
        else:
            if _wants_json_response():
                return jsonify({"success": False, "message": err or "删除失败", "item_id": item_id}), 400
            flash(f"删除失败：{err}", "danger")
        return _emby_redirect_to_duplicate_scan(selected_library_ids, year_filter)

    if action == "delete_emby_alternate_sources":
        item_id = (request.form.get("item_id") or "").strip()
        source_id = (request.form.get("source_id") or "").strip()
        item_name = (request.form.get("item_name") or "").strip()
        selected_library_ids = _parse_emby_library_ids(request.form.getlist("library_id"))
        year_filter = _emby_duplicate_year_filter_from_form()
        _append_emby_gap_fill_log([
            f"[{_format_scheduler_ts(time.time())}] [INFO] Emby 单项删除表单收到 action=delete_emby_alternate_sources item_id={item_id or '-'} source_id={source_id or '-'} name={item_name or '-'}"
        ])
        ok, err = _delete_emby_version_via_emby(
            config,
            action="alternate",
            item_id=item_id,
            source_id=source_id,
        )
        if ok:
            msg = f"已处理删除：{item_name or source_id or item_id}。"
            if err:
                msg += err
            if _wants_json_response():
                return jsonify({"success": True, "message": msg, "item_id": item_id, "source_id": source_id})
            flash(msg, "success")
        else:
            if _wants_json_response():
                return jsonify({"success": False, "message": err or "删除失败", "item_id": item_id, "source_id": source_id}), 400
            flash(f"删除拆分版本失败：{err}", "danger")
        return _emby_redirect_to_duplicate_scan(selected_library_ids, year_filter)

    flash("未知的媒体整理操作。", "warning")
    return redirect(url_for("emby_manage", tab="organize"))


@app.route('/downloader/log')
@login_required
def downloader_log():
    return jsonify({
        "logs": downloader.download_logs,
        "last_download": downloader.get_last_download_summary(),
    })


@app.route('/downloader/log_data')
@login_required
def downloader_log_data():
    cfg = load_config()
    _, _, max_lines, max_bytes = _resolve_log_view_config(cfg)
    last_key = (request.args.get("last_key") or "").strip()
    current_key = _downloader_log_cache_key(max_lines=max_lines, max_bytes=max_bytes)
    if last_key and last_key == current_key:
        return jsonify({"changed": False, "key": current_key})
    return jsonify({
        "changed": True,
        "key": current_key,
        "log_output": _downloader_log_output(max_lines=max_lines, max_bytes=max_bytes),
        "last_download": downloader.get_last_download_summary(),
    })

@app.route('/downloader/clear_log', methods=['POST'])
@login_required
def downloader_clear_log():
    downloader.clear_logs()
    return jsonify({"success": True})


@app.route('/self_service', methods=['GET', 'POST'], strict_slashes=False)
@login_required
def self_service_request():
    config = load_config()
    runtime = _get_self_service_runtime(config)

    if request.method == 'POST':
        return _submit_self_service_request(
            config,
            runtime,
            source_label="登录入口",
            endpoint="self_service_request",
            disabled_message="自助观影申请功能未启用，请先在配置页开启。",
            missing_targets_message="未配置通知用户，请先在配置页填写通知用户 ID。",
            strict_cookie_message="请先更新 Cookie。",
        )

    return render_template(
        'self_service_request.html',
        enabled=runtime.get("enabled"),
        target_display=", ".join([str(t) for t in (runtime.get("effective_targets") or [])]) if runtime.get("effective_targets") else "未配置",
        max_results=runtime.get("max_results"),
        has_cookie=bool(runtime.get("hdhive_cookie")),
        has_open_api_key=bool(runtime.get("hdhive_api_key")),
        use_open_api=runtime.get("use_open_api"),
        resource_provider=runtime.get("resource_provider"),
        pansou_enabled=bool(runtime.get("pansou_enabled")),
        pansou_ready=bool(runtime.get("pansou_enabled") and runtime.get("pansou_base_url")),
        request_id=(request.args.get('rid') or '').strip(),
        request_result=_get_self_service_result(request.args.get('rid') or ''),
        recent_limit=SELF_SERVICE_RECENT_DISPLAY_LIMIT,
        recent_results=_list_self_service_results(SELF_SERVICE_RECENT_DISPLAY_LIMIT),
    )


@app.route('/self_service_result', strict_slashes=False)
def self_service_result():
    rid = (request.args.get('rid') or '').strip()
    result = _get_self_service_result_for_context(rid)
    if not result:
        return jsonify({"found": False})
    return jsonify({"found": True, **result})


@app.route('/self_service_transfer', methods=['POST'], strict_slashes=False)
def self_service_transfer():
    body = request.get_json(silent=True) if request.is_json else request.form
    rid = str((body or {}).get('rid') or (body or {}).get('request_id') or '').strip()
    slug = _normalize_hdhive_test_slug(str((body or {}).get('slug') or '').strip())
    requested_full_url = str((body or {}).get('full_url') or '').strip()
    if not rid or (not slug and not requested_full_url):
        return jsonify({"success": False, "message": "缺少请求 ID 或资源标识。"}), 400

    result = _get_self_service_result_for_context(rid)
    if not result:
        return jsonify({"success": False, "message": "未找到对应的自助观影记录。"}), 404
    if not result.get("advanced_mode"):
        return jsonify({"success": False, "message": "该记录不是高级交互模式，无法手动转存。"}), 400

    resources = result.get("resources") if isinstance(result.get("resources"), list) else []
    selected = None
    copied_resources = []
    for item in resources:
        if not isinstance(item, dict):
            continue
        copied = dict(item)
        copied_resources.append(copied)
        item_slug = str(copied.get("slug") or "").strip()
        item_full_url = _build_hdhive_full_url(copied)
        if (slug and item_slug == slug) or (requested_full_url and item_full_url == requested_full_url):
            selected = copied
    if not selected:
        return jsonify({"success": False, "message": "未找到要转存的资源。"}), 404

    config = load_config()
    open_api_key = (config.get("hdhive_open_api_key") or "").strip()
    base_url = (config.get("hdhive_base_url") or "https://hdhive.com").strip() or "https://hdhive.com"
    local_open_api_rate_limit = _normalize_self_service_open_api_rate_limit_per_minute(
        config.get("self_service_open_api_rate_limit_per_minute"),
        default=_HDHIVE_OPEN_API_RATE_LIMIT_MAX_REQUESTS,
    )
    effective_targets = _get_self_service_notify_targets(config)
    interactive_meta = result.get("interactive_meta") if isinstance(result.get("interactive_meta"), dict) else {}
    storage_mode = _normalize_self_service_storage_mode(
        interactive_meta.get("storage_mode") or config.get("self_service_storage_mode") or "any"
    )
    storage_label = _storage_mode_label(storage_mode)
    title = str(interactive_meta.get("title") or selected.get("title") or "").strip()

    if interactive_meta.get("manual_transfer_supported") is False:
        return jsonify({"success": False, "message": "当前配置不支持手动转存。"}), 400
    if storage_mode == "123":
        return jsonify({"success": False, "message": "当前仅支持手动转存到 115。"}), 400

    resolved = False
    transfer_ok = False
    detail = ""
    note = ""
    full_url = ""
    transfer_payload = _build_115_transfer_payload(config)
    should_attempt_unlock = True

    existing_full_url = _build_hdhive_full_url(selected) if isinstance(selected, dict) else ""

    if existing_full_url:
        full_url = existing_full_url
        resolved = True
        if not _match_storage_mode(full_url, storage_mode):
            note = f"解析结果不是所选网盘（当前要求 {storage_label}）"
        else:
            transfer_ok, transfer_note = _try_115_share_transfer(full_url, transfer_payload)
            if transfer_note == "transfer_ok":
                note = "转存成功"
                should_attempt_unlock = False
            else:
                note = transfer_note or ""
                # Transfer-side failures are usually not fixed by calling unlock repeatedly.
                should_attempt_unlock = False
            if note == "not_115_url":
                note = "当前仅支持转存到 115"
                should_attempt_unlock = False
            elif note == "missing_115_config":
                note = "缺少 115 Cookie 或目标目录配置"
            elif note == "client_missing":
                note = "115 转存组件不可用"

    unlock_resp = None
    if (not transfer_ok) and should_attempt_unlock:
        if not slug:
            note = note or "该资源没有影巢 slug，不能调用 HDHive 解锁"
            should_attempt_unlock = False
        elif not open_api_key:
            note = note or "未配置 HDHive Open API Key，无法手动解锁转存"
            should_attempt_unlock = False

    if (not transfer_ok) and should_attempt_unlock:
        try:
            unlock_resp = _hdhive_open_api_unlock(
                base_url,
                open_api_key,
                slug,
                local_rate_limit_per_minute=local_open_api_rate_limit,
            )
        except Exception as e:
            unlock_resp = {"success": False, "message": f"{type(e).__name__}: {e}"}

        if isinstance(unlock_resp, dict) and unlock_resp.get("success"):
            data = unlock_resp.get("data") if isinstance(unlock_resp.get("data"), dict) else {}
            unlocked_full_url = _build_hdhive_full_url(data)
            if unlocked_full_url:
                full_url = unlocked_full_url
                resolved = True
                _remember_hdhive_cached_unlocked_url(
                    slug,
                    unlocked_full_url,
                    requested_seasons=_parse_season_input(str(interactive_meta.get("season_label") or interactive_meta.get("request_season") or "").strip()),
                    title=_resource_title(data) if isinstance(data, dict) else title,
                    episode_hint_text=" ".join(part for part in (title, str(interactive_meta.get("season_label") or "")) if part),
                )
            if full_url and not _match_storage_mode(full_url, storage_mode):
                note = f"解析结果不是所选网盘（当前要求 {storage_label}）"
            elif not full_url:
                note = "已解锁但未返回可转存链接"
            else:
                transfer_ok, transfer_note = _try_115_share_transfer(full_url, transfer_payload)
                if transfer_note == "transfer_ok":
                    note = "转存成功"
                else:
                    note = transfer_note or ""
                if note == "not_115_url":
                    note = "当前仅支持转存到 115"
                elif note == "missing_115_config":
                    note = "缺少 115 Cookie 或目标目录配置"
                elif note == "client_missing":
                    note = "115 转存组件不可用"
        else:
            code = str((unlock_resp or {}).get("code") or "")
            raw_msg = str((unlock_resp or {}).get("message") or (unlock_resp or {}).get("description") or "解锁失败")
            if code.upper() == "INSUFFICIENT_POINTS" or code == "402":
                note = f"积分不足，手动解锁失败（{raw_msg}）"
            else:
                note = f"手动解锁失败（{raw_msg}）"

    action_status = "success" if transfer_ok else ("partial" if resolved else "error")
    action_message = (
        "✅ 资源已入库，请等待3-5分钟后进入服务器观看。"
        if transfer_ok else
        ("⚠️ 已解析到资源链接，但入库失败。" if resolved else "❌ 手动转存失败，请重试。")
    )
    detail = _build_self_service_detail([
        f"片名: {title}" if title else "",
        "模式: 高级交互手动转存",
        f"网盘: {storage_label}" if storage_label != "不限" else "",
        f"资源: {selected.get('title') or slug}",
        f"链接: {full_url}" if full_url else "",
        f"说明: {note}" if note else "",
    ], max_lines=10, max_line_len=220)

    now = time.time()
    for item in copied_resources:
        item_slug = str(item.get("slug") or "").strip()
        item_full_url = _build_hdhive_full_url(item)
        if slug:
            if item_slug != slug:
                continue
        elif item_full_url != requested_full_url:
            continue
        item["last_action_status"] = action_status
        item["last_action_note"] = note
        item["last_action_at"] = now
        if full_url:
            item["full_url"] = full_url
        break

    extras = {
        "advanced_mode": True,
        "resources": copied_resources,
        "interactive_meta": interactive_meta,
    }
    _set_self_service_result(rid, action_status, action_message, detail, extras=extras)
    updated_result = _get_self_service_result(rid)

    if transfer_ok or resolved:
        _self_service_notify_result(effective_targets, transfer_ok, detail=detail, resolved=resolved)

    return jsonify({
        "success": transfer_ok,
        "resolved": resolved,
        "message": action_message,
        "result": updated_result,
    })


@app.route('/self_service_public_delete', methods=['POST'], strict_slashes=False)
def self_service_public_delete():
    rid = str(request.form.get("rid") or request.form.get("request_id") or "").strip()
    if not rid:
        flash("缺少申请记录 ID。", "warning")
        return redirect(url_for("self_service_public"))

    result = _get_self_service_result_for_context(rid)
    if not result:
        flash("未找到对应申请记录或无权限。", "warning")
        return redirect(url_for("self_service_public"))

    status = str(result.get("status") or "").strip().lower()
    if status != "success":
        flash("仅可删除申请成功的资源记录。", "warning")
        return redirect(url_for("self_service_public"))

    config = load_config()
    delete_result = _emby_delete_media_for_result(config, result)
    if not delete_result.get("ok"):
        flash(f"删除 Emby 实体资源失败：{delete_result.get('message') or '未知错误'}", "error")
        return redirect(url_for("self_service_public"))

    item_name = str(delete_result.get("item_name") or "").strip()
    item_year = str(delete_result.get("item_year") or "").strip()
    item_id = str(delete_result.get("item_id") or "").strip()
    deleted_label = item_name
    if item_year:
        deleted_label += f" ({item_year})"
    if not deleted_label:
        deleted_label = "目标资源"

    detail = _build_self_service_detail([
        f"Emby用户: {_format_self_service_emby_binding_label(_extract_self_service_requester_from_entry(result))}",
        f"片名: {delete_result.get('title')}" if delete_result.get("title") else "",
        f"年份: {delete_result.get('year')}" if delete_result.get("year") else "",
        f"类型: {delete_result.get('type')}" if delete_result.get("type") else "",
        f"说明: 已删除 Emby 媒体库实体资源",
        f"资源: {deleted_label}",
        f"EmbyID: {item_id}" if item_id else "",
    ], max_lines=10, max_line_len=220)
    _set_self_service_result(
        rid,
        "deleted",
        "🗑️ 已删除 Emby 媒体库实体资源。",
        detail,
        extras={"emby_deleted": True, "emby_deleted_at": time.time(), "emby_deleted_item_id": item_id},
    )

    flash(f"已删除 Emby 实体资源：{deleted_label}", "success")
    return redirect(url_for("self_service_public"))

@app.route('/self_service_public', methods=['GET', 'POST'], strict_slashes=False)
def self_service_public():
    config = load_config()
    runtime = _get_self_service_runtime(config)
    enabled = bool(runtime.get("enabled"))
    public_enabled = bool(config.get("self_service_public_enabled", False))
    public_access_key = (config.get("self_service_public_access_key") or "").strip()
    emby_runtime = _resolve_self_service_emby_runtime(config)
    emby_login_available = bool(emby_runtime.get("base_url"))
    emby_binding = _get_self_service_public_emby_session()
    emby_logged_in = bool(emby_binding)
    emby_binding_label = _format_self_service_emby_binding_label(emby_binding)
    access_granted = _has_self_service_public_access_granted(public_access_key)
    request_id = (request.args.get('rid') or '').strip()
    request_result = _get_self_service_result_for_context(request_id) if request_id else {}
    recent_limit = SELF_SERVICE_RECENT_DISPLAY_LIMIT
    public_recent_results = _list_self_service_results_for_binding(emby_binding, recent_limit) if emby_logged_in else []

    if request.method == 'POST':
        if not enabled:
            flash("自助观影申请功能未启用，请联系管理员。", "warning")
            return redirect(url_for('self_service_public'))
        if not public_enabled:
            flash("公共提交入口未启用，请联系管理员。", "warning")
            return redirect(url_for('self_service_public'))

        action = (request.form.get("action") or "submit").strip().lower()
        if action == "public_logout":
            _clear_self_service_public_auth_session()
            flash("已退出 Emby 登录。", "info")
            return redirect(url_for('self_service_public'))

        if action == "public_login":
            if public_access_key:
                provided_key = (request.form.get('access_key') or '').strip()
                if provided_key != public_access_key:
                    flash("访问口令错误。", "error")
                    return redirect(url_for('self_service_public'))
                _set_self_service_public_access_granted(public_access_key)

            if not emby_login_available:
                flash("未配置 Emby 地址，请联系管理员先在 Emby 管理中配置 Emby。", "error")
                return redirect(url_for('self_service_public'))

            username = _normalize_self_service_requester_account(request.form.get("emby_username") or "")
            password = str(request.form.get("emby_password") or "")
            binding, err = _emby_authenticate_public_user(
                emby_runtime.get("base_url") or "",
                username,
                password,
                timeout=20,
            )
            if err:
                flash(err, "error")
                return redirect(url_for('self_service_public'))

            _set_self_service_public_emby_session(binding)
            flash(f"Emby 登录成功：{_format_self_service_emby_binding_label(binding)}", "success")
            return redirect(url_for('self_service_public'))

        if public_access_key and not _has_self_service_public_access_granted(public_access_key):
            flash("请先输入访问口令并完成 Emby 登录。", "warning")
            return redirect(url_for('self_service_public'))

        emby_binding = _get_self_service_public_emby_session()
        if not emby_binding:
            flash("请先使用 Emby 账号登录。", "warning")
            return redirect(url_for('self_service_public'))

        rate_cfg = config.get("self_service_public_rate_limit") if isinstance(config.get("self_service_public_rate_limit"), dict) else {}
        allowed, retry_after = _check_public_rate_limit(request, rate_cfg)
        if not allowed:
            flash(f"请求过于频繁，请在 {retry_after} 秒后再试。", "warning")
            return redirect(url_for('self_service_public'))

        return _submit_self_service_request(
            config,
            runtime,
            source_label="公共入口",
            endpoint="self_service_public",
            disabled_message="自助观影申请功能未启用，请联系管理员。",
            missing_targets_message="未配置通知用户，请联系管理员。",
            strict_cookie_message="请联系管理员。",
            requester_binding_override=emby_binding,
        )

    return render_template(
        'self_service_public.html',
        enabled=enabled,
        public_enabled=public_enabled,
        require_access_key=bool(public_access_key),
        access_granted=access_granted,
        emby_login_available=emby_login_available,
        emby_logged_in=emby_logged_in,
        emby_binding_label=emby_binding_label,
        max_results=runtime.get("max_results"),
        has_cookie=bool(runtime.get("hdhive_cookie")),
        has_open_api_key=bool(runtime.get("hdhive_api_key")),
        use_open_api=runtime.get("use_open_api"),
        resource_provider=runtime.get("resource_provider"),
        pansou_enabled=bool(runtime.get("pansou_enabled")),
        pansou_ready=bool(runtime.get("pansou_enabled") and runtime.get("pansou_base_url")),
        target_display="管理员" if runtime.get("effective_targets") else "未配置",
        request_id=request_id,
        request_result=request_result,
        recent_limit=recent_limit,
        public_recent_results=public_recent_results,
    )

@app.route('/api/download', methods=['POST'])
@login_required
async def api_download():
    url = request.form.get('url')
    output_dir = request.form.get('output_dir')
    browser = request.form.get('browser')
    quality_mode = (request.form.get('quality_mode') or 'balanced_hd').strip()
    if quality_mode not in ('super_fast_720p', 'fast_compatible', 'balanced_hd', 'ultra_quality'):
        quality_mode = 'balanced_hd'
    cookie_file = request.files.get('cookie_file')
    
    if not url or not output_dir:
        return jsonify({"error": "Missing parameters"}), 400

    output_dir = os.path.abspath(os.path.expanduser(output_dir.strip()))
    if not output_dir:
        return jsonify({"error": "保存目录不能为空"}), 400

    try:
        os.makedirs(output_dir, exist_ok=True)
        write_test = os.path.join(output_dir, '.write_test')
        with open(write_test, 'w', encoding='utf-8') as f:
            f.write('ok')
        os.remove(write_test)
    except Exception as e:
        return jsonify({"error": f"保存目录不可写: {e}"}), 400
        
    # Save cookie file if provided
    cookie_path = None
    if cookie_file:
        os.makedirs('temp_cookies', exist_ok=True)
        cookie_path = os.path.join('temp_cookies', f"cookie_{uuid.uuid4()}.txt")
        cookie_file.save(cookie_path)
    
    config = load_config()
    downloader_cfg = config.setdefault('downloader', {})
    if downloader_cfg.get('default_path') != output_dir:
        downloader_cfg['default_path'] = output_dir
    if downloader_cfg.get('quality_mode') != quality_mode:
        downloader_cfg['quality_mode'] = quality_mode
    save_config(config)

    downloader_proxy_url = _build_proxy_url_from_config(config, "downloader")

    # Run download in background
    asyncio.create_task(downloader.download_task(url, output_dir, cookie_path, browser, downloader_proxy_url))
    
    return jsonify({"success": True})


@app.route('/api/downloader/default_path', methods=['POST'])
@login_required
def api_set_downloader_default_path():
    data = request.get_json(silent=True) or {}
    output_dir = str(data.get('output_dir', '')).strip()
    quality_mode = str(data.get('quality_mode', 'balanced_hd')).strip()
    if quality_mode not in ('fast_compatible', 'balanced_hd', 'ultra_quality'):
        quality_mode = 'balanced_hd'

    normalized_output_dir = None
    if output_dir:
        normalized_output_dir = os.path.abspath(os.path.expanduser(output_dir))
        try:
            os.makedirs(normalized_output_dir, exist_ok=True)
            write_test = os.path.join(normalized_output_dir, '.write_test')
            with open(write_test, 'w', encoding='utf-8') as f:
                f.write('ok')
            os.remove(write_test)
        except Exception as e:
            return jsonify({"error": f"保存目录不可写: {e}"}), 400

    config = load_config()
    downloader_cfg = config.setdefault('downloader', {})
    if normalized_output_dir:
        downloader_cfg['default_path'] = normalized_output_dir
    downloader_cfg['quality_mode'] = quality_mode
    save_config(config)

    return jsonify({
        "success": True,
        "default_path": downloader_cfg.get('default_path', ''),
        "quality_mode": quality_mode,
    })


@app.route('/api/115/test_upload_chain', methods=['POST'])
@login_required
def api_test_115_upload_chain():
    config = load_config()
    payload = request.get_json(silent=True) or {}

    merged_115 = dict(config)
    merged_115.update(payload)
    cookie = _get_115_cookie(merged_115)
    target_cid = _get_115_target_cid(merged_115)

    if not cookie:
        return jsonify({
            'success': False,
            'message': '未填写 115 Cookie，无法检测上传链路。',
            'error': 'NO_COOKIE',
        }), 400

    target = f"U_1_{target_cid}" if target_cid else 'U_1_0'

    if not Client115:
        return jsonify({
            'success': False,
            'message': '115 组件不可用，无法检测上传链路。',
            'error': 'CLIENT_NOT_AVAILABLE',
        }), 503

    try:
        client = Client115(cookie=cookie)
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'初始化 115 客户端失败: {e}',
            'error': 'CLIENT_INIT_FAILED',
        }), 500

    result = client.test_upload_chain(target=target)
    status_code = 200 if result.get('success') else (401 if result.get('error') == 'COOKIE_RELOGIN_REQUIRED' else 400)
    return jsonify(result), status_code

# HDHive 资源请求功能已移除

@app.route('/submit_resource_request', methods=['POST'])
@login_required
def submit_resource_request():
    flash("HDHive 资源请求功能已移除", "error")
    return redirect(url_for('index'))

# 所有相关 API 端点已移除

# --- API Routes ---
@app.route('/api/browse_dir', methods=['POST'])
@login_required
def api_browse_dir():
    config = load_config()
    allowed_path = os.path.abspath(config.get("allowed_browse_path", os.getcwd()))

    data = request.get_json()
    current_path = data.get('path')
    if not current_path:
        current_path = allowed_path

    # Normalize path. This will resolve '..' and ensure an absolute path.
    abs_path = os.path.abspath(current_path)

    # Security check: Ensure the requested path is within the allowed base path
    if not abs_path.startswith(allowed_path):
        return jsonify({"error": "Access denied: Path is outside the allowed browsing area."} ), 403

    if not os.path.isdir(abs_path):
        return jsonify({"error": "Path is not a valid directory or does not exist."} ), 400

    items = []
    try:
        # Add parent directory navigation, but don't allow going above the allowed_path
        if abs_path != allowed_path:
            parent_path = os.path.dirname(abs_path)
            items.append({
                "name": "..",
                "type": "dir",
                "path": parent_path
            })

        for entry in os.listdir(abs_path):
            entry_path = os.path.join(abs_path, entry)
            if os.path.isdir(entry_path):
                items.append({
                    "name": entry,
                    "type": "dir",
                    "path": entry_path
                })
    except PermissionError:
        return jsonify({"error": "Permission denied to access this directory."} ), 403
    except Exception as e:
        return jsonify({"error": f"Failed to list directory: {e}"} ), 500

    return jsonify({"path": abs_path, "items": items})


@app.route('/api/hdhive/test_cookie', methods=['POST'])
@login_required
def api_hdhive_test_cookie():
    config = load_config()
    base_url = (config.get('hdhive_base_url') or 'https://hdhive.com').strip()
    api_key = (config.get('hdhive_open_api_key') or '').strip()
    mode = ""
    try:
        payload = request.get_json(silent=True) or {}
        mode = str(payload.get("mode") or "").strip().lower()
    except Exception:
        mode = ""

    if mode not in ("cookie", "api", "auto", ""):
        mode = ""

    monitor_cfg = config.get("hdhive_cookie_monitor") if isinstance(config, dict) else {}
    monitor_enabled = bool((monitor_cfg or {}).get("enabled", False))
    monitor_auto_refresh = bool((monitor_cfg or {}).get("auto_refresh", True))

    def _update_monitor_state(success: bool, message: str, status: str = "") -> None:
        normalized_status = (status or "").strip() or ("ok" if success else "invalid")
        if message == "未配置 Cookie":
            normalized_status = "missing"
        _set_hdhive_cookie_monitor_state(
            enabled=monitor_enabled,
            last_check_at=_format_scheduler_ts(time.time()),
            last_status=normalized_status,
            last_message=message,
        )

    if mode in ("", "auto", "api") and api_key:
        ping = _hdhive_open_api_ping(base_url, api_key)
        if isinstance(ping, dict) and ping.get("success") is True:
            details = []
            data = ping.get("data") if isinstance(ping.get("data"), dict) else {}
            if data:
                if data.get("api_key_id") is not None:
                    details.append(f"api_key_id={data.get('api_key_id')}")
                if data.get("name"):
                    details.append(f"name={data.get('name')}")
            _update_monitor_state(True, "Open API Key 有效")
            return jsonify({"success": True, "message": "Open API Key 有效", "details": details})
        msg = (ping.get("message") if isinstance(ping, dict) else None) or "Open API Key 无效"
        code = (ping.get("code") if isinstance(ping, dict) else None) or ""
        detail = f"code={code}" if code else "code=unknown"
        api_status = "site_error" if str(code) in ("NETWORK_ERROR", "429") or str(code).startswith("5") else "invalid"
        _update_monitor_state(False, msg, api_status)
        return jsonify({"success": False, "message": msg, "details": [detail]})

    cookie = (config.get('hdhive_cookie') or '').strip()
    result = _test_hdhive_cookie(base_url, cookie)
    if result.get("success") is True and monitor_auto_refresh and result.get("cookie_refreshed"):
        try:
            if _persist_hdhive_refreshed_cookie(config, result):
                result["message"] = f"{result.get('message') or 'Cookie 有效'}；已写入配置"
        except Exception as e:
            result["message"] = f"{result.get('message') or 'Cookie 有效'}；写入配置失败: {e}"
    elif result.get("success") is not True and str(result.get("status") or "") == "invalid":
        login_result = _hdhive_auto_login_refresh_cookie(config, reason=result.get("message") or "")
        if isinstance(login_result, dict) and login_result.get("success") is True:
            result = login_result
        elif isinstance(login_result, dict) and login_result.get("status") not in ("disabled", ""):
            login_msg = str(login_result.get("message") or "").strip()
            if login_msg:
                result["message"] = f"{result.get('message') or 'Cookie 无效'}；自动登录失败：{login_msg}"
    _update_monitor_state(
        bool(result.get("success")),
        result.get("message") or "",
        str(result.get("status") or ""),
    )
    safe_result = dict(result)
    safe_result.pop("refreshed_cookie", None)
    return jsonify(safe_result)


@app.route('/api/hdhive/checkin', methods=['POST'])
@login_required
def api_hdhive_checkin():
    config = load_config()
    _run_hdhive_checkin(config, reason="手动签到", force=True, notify=False)
    state = get_hdhive_checkin_state()
    success = state.get("last_status") == "ok"
    message = state.get("last_message") or ("签到成功" if success else "签到失败")
    return jsonify({
        "success": success,
        "message": message,
        "points": state.get("last_points"),
        "last_checkin_at": state.get("last_checkin_at"),
    })


@app.route('/api/hdhive/login_refresh', methods=['POST'])
@login_required
def api_hdhive_login_refresh():
    config = load_config()
    auth_cfg = _get_hdhive_auth_config(config)
    if not (auth_cfg.get("username") and auth_cfg.get("password")):
        return jsonify({
            "success": False,
            "status": "missing",
            "message": "未配置 HDHive 账号或密码",
        }), 400

    base_url = (config.get('hdhive_base_url') or 'https://hdhive.com').strip()
    result = _hdhive_login_with_credentials(
        base_url,
        auth_cfg.get("username") or "",
        auth_cfg.get("password") or "",
        config=config,
    )
    if isinstance(result, dict) and result.get("success") is True:
        try:
            _persist_hdhive_refreshed_cookie(config, result)
        except Exception as e:
            result["message"] = f"{result.get('message') or '登录成功'}；写入配置失败: {e}"
        _set_hdhive_cookie_monitor_state(
            enabled=bool(((config.get("hdhive_cookie_monitor") or {}) if isinstance(config, dict) else {}).get("enabled", False)),
            last_check_at=_format_scheduler_ts(time.time()),
            last_status="ok",
            last_message=result.get("message") or "HDHive 自动登录成功，已刷新 Cookie",
        )
        safe_result = dict(result)
        safe_result.pop("refreshed_cookie", None)
        return jsonify(safe_result)

    safe_result = result if isinstance(result, dict) else {"success": False, "message": "登录刷新失败"}
    safe_result = dict(safe_result)
    safe_result.pop("refreshed_cookie", None)
    return jsonify(safe_result), 502


@app.route('/api/hdhive/points', methods=['POST'])
@login_required
def api_hdhive_points():
    config = load_config()
    base_url = (config.get('hdhive_base_url') or 'https://hdhive.com').strip()
    cookie = (config.get('hdhive_cookie') or '').strip()
    if not cookie:
        return jsonify({"success": False, "message": "未配置 HDHive Cookie"}), 400

    points = _hdhive_fetch_points(base_url, cookie)
    checked_at = _format_scheduler_ts(time.time())
    enabled = bool(((config.get("hdhive_checkin") or {}) if isinstance(config, dict) else {}).get("enabled", False))
    if points is None:
        _set_hdhive_checkin_state(enabled=enabled, last_points_at=checked_at)
        return jsonify({"success": False, "message": "未能获取当前积分", "checked_at": checked_at}), 502

    _set_hdhive_checkin_state(enabled=enabled, last_points=points, last_points_at=checked_at)
    return jsonify({
        "success": True,
        "message": f"当前积分: {points}",
        "points": points,
        "checked_at": checked_at,
    })


@app.route('/web_login', methods=['GET', 'POST'])
async def web_login():
    config = load_config()
    web_auth = config.get('web_auth', {})
    
    # If no password is set, allow setting it
    if not web_auth.get('password_hash'):
        if request.method == 'POST':
            username = request.form.get('username')
            password = request.form.get('password')
            # Use 'admin' as default username for initial setup if not configured
            expected_username = web_auth.get('username', 'admin') 
            if username == expected_username and password:
                web_auth['password_hash'] = generate_password_hash(password)
                web_auth['username'] = expected_username # Ensure username is saved
                config['web_auth'] = web_auth
                save_config(config)
                flash('初始密码已设置成功，请登录。', 'success')
                return redirect(url_for('web_login'))
            else:
                flash('请提供有效的用户名和密码来设置初始密码。', 'error')
        return render_template('web_setup_password.html', username=web_auth.get('username', 'admin'))

    # If password is set, handle login
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        if username == web_auth.get('username') and check_password_hash(web_auth['password_hash'], password):
            session['logged_in'] = True
            flash('登录成功！', 'success')
            return redirect(url_for('index'))
        else:
            flash('用户名或密码错误。', 'error')
    
    return render_template('web_login.html', username=web_auth.get('username', 'admin'))

@app.route('/web_logout')
def web_logout():
    session.pop('logged_in', None)
    flash('您已成功退出登录。', 'info')
    return redirect(url_for('web_login'))

@app.route('/test_accordion')
def test_accordion():
    """Simple test page for Bootstrap Accordion functionality"""
    return render_template('test_accordion.html')


# --- Main execution ---
if __name__ == "__main__":
    config = load_config()
    debug_mode = bool(config.get('debug_mode', False))
    # Allow env override
    if os.environ.get('FLASK_DEBUG') in ('1', 'true', 'True', 'yes', 'on'):
        debug_mode = True

    # When reloader is enabled, Flask starts a parent process and a child process.
    # Only start monitor subprocesses in the child (WERKZEUG_RUN_MAIN==true),
    # otherwise they will be started twice and Telethon's SQLite session will lock.
    should_start_monitors = (not debug_mode) or (os.environ.get("WERKZEUG_RUN_MAIN") == "true")
    if should_start_monitors:
        start_monitor_process()
        start_file_monitor_process()
        start_bot_monitor_process()
        start_drama_scheduler()
        start_emby_gap_fill_scheduler()
        start_hdhive_cookie_monitor()
        start_hdhive_checkin_scheduler()

    app.run(host="0.0.0.0", port=5001, debug=debug_mode, use_reloader=debug_mode)
