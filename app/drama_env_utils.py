from __future__ import annotations

import html
import re
import unicodedata
from typing import Any, List, Sequence, Set


DOUBAN_AMERICAN_TV_URL = "https://m.douban.com/subject_collection/tv_american"


def normalize_douban_collection_url(
    raw_url: str,
    fallback_url: str = DOUBAN_AMERICAN_TV_URL,
) -> str:
    text = (raw_url or "").strip()
    if not text:
        return fallback_url

    url_matches = re.findall(
        r"https?://m\.douban\.com/subject_collection/[^,\s?#]+",
        text,
        flags=re.IGNORECASE,
    )
    if url_matches:
        return url_matches[0]

    slug_match = re.search(r"/subject_collection/([^,\s/?#]+)", text)
    if slug_match:
        return f"https://m.douban.com/subject_collection/{slug_match.group(1).strip()}"

    return fallback_url


def strip_env_quotes(value: str) -> str:
    v = (value or "").strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        return v[1:-1]
    return v


def detect_env_quote_style(value: str) -> str:
    s = (value or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return "double"
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return "single"
    return "bare"


def format_env_value(value: str, style: str) -> str:
    if style == "single":
        safe = (value or "").replace("'", "'\\''")
        return f"'{safe}'"
    if style == "bare":
        return value or ""
    safe = (value or "").replace('"', '\\"')
    return f'"{safe}"'


def extract_env_value_by_key(env_content: str, key: str) -> str:
    for line in (env_content or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            continue
        left, raw_v = line.split("=", 1)
        if left.strip() == key:
            return strip_env_quotes(raw_v)
    return ""


def parse_env_keys(raw_env_key: str) -> List[str]:
    if not raw_env_key:
        return []
    result: List[str] = []
    seen: Set[str] = set()
    for part in re.split(r"[\n,]+", raw_env_key):
        item = (part or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def normalize_title_for_match(title: str) -> str:
    # NFKC：全角数字/字母/标点归一为半角（如 坠落２ → 坠落2），
    # TMDB/Emby 中文名常用全角字符，不归一会导致精确匹配漏判。
    t = unicodedata.normalize("NFKC", (title or "").strip()).lower()
    t = re.sub(r"[\s\-_:：·\.\,，。\(\)\[\]【】]+", "", t)
    return t


def clean_extracted_title(title: str, *, require_space_before_season: bool = False) -> str:
    s = (title or "").strip()
    if not s:
        return ""
    s = html.unescape(s)
    s = s.replace("\u3000", " ")
    season_pattern = (
        r"\s+第[一二三四五六七八九十百零两0-9]+季$"
        if require_space_before_season
        else r"\s*第[一二三四五六七八九十百零两0-9]+季$"
    )
    s = re.sub(season_pattern, "", s).strip()
    s = re.sub(r"[`~!@#$%^&*=|\\\\/;\"'<>,.?•…\-—_]", "", s)
    s = re.sub(r"[！＠＃￥％……＆＊［\[\]］【】｛{}｝「」『』《》〈〉〔〕〖〗“”‘’、，。；？～｜×✕]", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s if any(char.isalnum() for char in s) else ""


def extract_titles_from_regex_value(regex_value: str) -> List[str]:
    if not regex_value:
        return []
    found: List[str] = []
    seen: Set[str] = set()
    for token in re.findall(r"\^\(\?=\.\*(.*?)\)\.\*\$", regex_value):
        title = re.sub(r"\\(.)", r"\1", token).strip()
        title = clean_extracted_title(title)
        if not title or title in seen:
            continue
        seen.add(title)
        found.append(title)
    return found


def escape_title_for_regex(title: str) -> str:
    return re.sub(r"([.^$*+?{}\\[\\]\\\\|()])", r"\\\\\\1", title)


def build_regex_from_titles(titles: Sequence[str]) -> str:
    if not titles:
        return ""
    unique_titles: List[str] = []
    seen_norm: Set[str] = set()
    for t in titles:
        s = (t or "").strip()
        if not s:
            continue
        norm = normalize_title_for_match(s)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        unique_titles.append(s)
    escaped = [escape_title_for_regex(t) for t in unique_titles]
    if not escaped:
        return ""
    escaped.sort(key=len, reverse=True)
    return "|".join([f"^(?=.*{item}).*$" for item in escaped])


def merge_regex_values(existing_value: str, add_value: str, remove_values: Sequence[str]) -> str:
    existing_titles = extract_titles_from_regex_value(existing_value)
    remove_norms: Set[str] = set()
    for old_value in remove_values or []:
        for title in extract_titles_from_regex_value(old_value):
            norm = normalize_title_for_match(title)
            if norm:
                remove_norms.add(norm)

    kept_titles: List[str] = []
    kept_norms: Set[str] = set()
    for title in existing_titles:
        norm = normalize_title_for_match(title)
        if not norm or norm in remove_norms or norm in kept_norms:
            continue
        kept_titles.append(title)
        kept_norms.add(norm)

    for title in extract_titles_from_regex_value(add_value):
        norm = normalize_title_for_match(title)
        if not norm or norm in kept_norms:
            continue
        kept_titles.append(title)
        kept_norms.add(norm)

    return build_regex_from_titles(kept_titles)


def collect_removed_titles(before_titles: Sequence[str], after_titles: Sequence[str]) -> List[str]:
    removed: List[str] = []
    seen_norm: Set[str] = set()
    after_norms: Set[str] = set()
    for title in after_titles or []:
        norm = normalize_title_for_match(title)
        if norm:
            after_norms.add(norm)
    for title in before_titles or []:
        norm = normalize_title_for_match(title)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        if norm in after_norms:
            continue
        removed.append(str(title or "").strip())
    return removed


def collect_added_titles(before_titles: Sequence[str], after_titles: Sequence[str]) -> List[str]:
    added: List[str] = []
    seen_norm: Set[str] = set()
    before_norms: Set[str] = set()
    for title in before_titles or []:
        norm = normalize_title_for_match(title)
        if norm:
            before_norms.add(norm)
    for title in after_titles or []:
        norm = normalize_title_for_match(title)
        if not norm or norm in seen_norm:
            continue
        seen_norm.add(norm)
        if norm in before_norms:
            continue
        added.append(str(title or "").strip())
    return added


def normalize_moviepilot_base_url(base_url: str) -> str:
    text = str(base_url or "").strip()
    if not text:
        return ""
    if not re.match(r"^https?://", text, flags=re.IGNORECASE):
        text = f"http://{text}"
    return text.rstrip("/")


def is_moviepilot_tv_type(raw_type: str) -> bool:
    value = str(raw_type or "").strip().lower()
    if not value:
        return False
    if value in ("tv", "tvshow", "tv_show", "series", "电视剧"):
        return True
    if ("剧" in value) and ("电影" not in value):
        return True
    return False


def is_moviepilot_media_type(raw_type: str) -> bool:
    value = str(raw_type or "").strip().lower()
    if not value:
        return False
    if is_moviepilot_tv_type(value):
        return True
    if value in ("movie", "movies", "电影"):
        return True
    if "电影" in value:
        return True
    return False
