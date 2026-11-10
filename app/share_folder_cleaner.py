# -*- coding: utf-8 -*-
"""115 分享转存顶层文件夹名清洗。

部分频道/分享者把质量标签直接写进文件夹名（如「玫瑰战争4K HDR 高码率」），
symedia 以上级目录名提取标题时会带入杂质，导致 TMDB 识别失败。
本模块负责：
1. clean_media_folder_name: 剥离质量/字幕/编码等噪声标签，保留标题与季信息；
2. lookup_media_year: 用 TMDB 查询标题年份（带内存缓存）；
3. build_clean_folder_name: 组装最终目录名（标题 + 年份）。

纯逻辑模块，无 Flask 依赖，可独立单测。
"""

import os
import re
import threading
import time

_NOISE_PATTERNS = [
    # 分辨率 / 画质
    r"(?<![0-9])\d{3,4}[pP](?![0-9a-zA-Z])",
    r"(?<![0-9a-zA-Z])[48][kK](?![0-9a-zA-Z])",
    r"超高清|超清|高清|标清",
    # HDR / 杜比
    r"HDR10\+?|HDR|SDR",
    r"Dolby[\s._-]*Vision|Dolby[\s._-]*Atmos",
    r"杜比视界|杜比全景声|杜比音效|杜比",
    # 码率 / 帧率
    r"高码率|高码|低码率",
    r"(?<![0-9])\d{2,3}(?:\.\d+)?\s*(?:fps|FPS|帧)",
    # 编码
    r"[Hh][\s._-]?26[45]|[Xx][\s._-]?26[45]|HEVC|AVC|AV1",
    r"10[\s._-]?bit|8[\s._-]?bit|12[\s._-]?bit",
    # 音频编码
    r"DDP[\s._-]?\d(?:\.\d)?|DD[\s._-]?\d(?:\.\d)?|EAC3|AC[\s._-]?3|AAC|FLAC|DTS(?:[\s._-]?HD(?:[\s._-]?MA)?)?|TrueHD|Atmos|MA[\s._-]?\d\.\d|LPCM",
    # 语言 / 字幕
    r"国英双语|中英双语|国语配音|国语|粤语",
    r"中英字幕|中文字幕|中字|简繁字幕|简繁|特效字幕|内封字幕|内封|内嵌字幕|内嵌中字|内嵌|硬字幕|外挂字幕",
    # 其他噪声
    r"无水印|收藏版|修复版",
]

_NOISE_REGEXES = [re.compile(p, re.IGNORECASE) for p in _NOISE_PATTERNS]

_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_BRACKET_PAIR = {
    "【": "】", "[": "]", "(": ")", "（": "）", "{": "}", "｛": "｝", "「": "」", "『": "』",
}
_LEFT_BRACKETS = set(_BRACKET_PAIR.keys())
_RIGHT_BRACKETS = set(_BRACKET_PAIR.values())

_TMDB_YEAR_CACHE = {}
_TMDB_YEAR_CACHE_LOCK = threading.Lock()
_TMDB_YEAR_CACHE_TTL = 24 * 3600
_TMDB_YEAR_CACHE_MAX = 2000


def _strip_noise_text(text: str) -> str:
    out = str(text or "")
    for rx in _NOISE_REGEXES:
        out = rx.sub(" ", out)
    return out


def _is_noise_only(text: str) -> bool:
    cleaned = _strip_noise_text(text)
    cleaned = re.sub(r"[\s._\-·,，、|]+", "", cleaned)
    return not cleaned


def _strip_noise_brackets(name: str) -> str:
    """去掉整体都是噪声的成对括号；噪声词两侧粘连的括号一并清理。"""
    text = str(name or "")
    changed = True
    while changed:
        changed = False
        for left, right in _BRACKET_PAIR.items():
            pattern = re.compile(re.escape(left) + r"([^" + re.escape(left + right) + r"]*)" + re.escape(right))
            def _repl(m):
                nonlocal changed
                inner = m.group(1)
                if inner.strip() and not _is_noise_only(inner):
                    return m.group(0)
                changed = True
                return " "
            text = pattern.sub(_repl, text)
    return text


def extract_year(text: str) -> str:
    m = _YEAR_RE.search(str(text or ""))
    return m.group(1) if m else ""


def clean_media_folder_name(name: str) -> str:
    """剥离质量/字幕/编码噪声标签，返回干净的标题（含原有年份、季信息）。"""
    text = str(name or "").strip()
    if not text:
        return ""
    text = _strip_noise_brackets(text)
    text = _strip_noise_text(text)
    # 去掉孤立括号与成串分隔符
    text = re.sub(r"[\[\]【】()（）{}｛｝「」『』]+", " ", text)
    text = re.sub(r"[\s._\-·,，、|]+", " ", text).strip()
    # 去掉首尾的季/集分隔残留
    text = re.sub(r"^[\s\-_~]+|[\s\-_~]+$", "", text)
    return text


def lookup_media_year(title: str, tmdb_api_key: str, timeout: int = 10, language: str = "zh-CN") -> str:
    """用 TMDB 查标题年份（先 tv 后 movie），带 24h 内存缓存。失败返回 ''。"""
    api_key = str(tmdb_api_key or "").strip()
    query = str(title or "").strip()
    if not api_key or not query:
        return ""
    cache_key = (query.lower(), language)
    now = time.time()
    with _TMDB_YEAR_CACHE_LOCK:
        cached = _TMDB_YEAR_CACHE.get(cache_key)
        if isinstance(cached, tuple) and (now - cached[0]) < _TMDB_YEAR_CACHE_TTL:
            return cached[1]
    year = ""
    try:
        import requests
        for media_type, date_field in (("tv", "first_air_date"), ("movie", "release_date")):
            resp = requests.get(
                f"https://api.themoviedb.org/3/search/{media_type}",
                params={"api_key": api_key, "query": query, "language": language},
                timeout=timeout,
            )
            if int(getattr(resp, "status_code", 0) or 0) != 200:
                continue
            data = resp.json()
            results = data.get("results") if isinstance(data, dict) else None
            if not results:
                continue
            first = results[0]
            raw_date = str(first.get(date_field) or "")
            m = _YEAR_RE.search(raw_date)
            if m:
                year = m.group(1)
                break
    except Exception:
        year = ""
    with _TMDB_YEAR_CACHE_LOCK:
        if len(_TMDB_YEAR_CACHE) >= _TMDB_YEAR_CACHE_MAX:
            _TMDB_YEAR_CACHE.clear()
        _TMDB_YEAR_CACHE[cache_key] = (now, year)
    return year


def build_clean_folder_name(name: str, tmdb_api_key: str = "", append_year: bool = True) -> str:
    """组装最终目录名。返回 '' 表示无需改名（清洗后与原名一致或清洗结果为空）。"""
    original = str(name or "").strip()
    cleaned = clean_media_folder_name(original)
    if not cleaned or cleaned == original:
        return ""
    if append_year:
        if not extract_year(cleaned):
            year = lookup_media_year(cleaned, tmdb_api_key)
            if year:
                cleaned = f"{cleaned} ({year})"
    if cleaned == original:
        return ""
    return cleaned


def resolve_tmdb_api_key(config: dict) -> str:
    """从运行配置里取 TMDB key：drama_calendar.tmdb_api_key > 环境变量。"""
    cfg = config if isinstance(config, dict) else {}
    drama = cfg.get("drama_calendar") if isinstance(cfg.get("drama_calendar"), dict) else {}
    return str(drama.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()
