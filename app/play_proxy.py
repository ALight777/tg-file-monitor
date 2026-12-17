# -*- coding: utf-8 -*-
"""播放代理模块（Redia 风格）

功能：
- 为每个 Emby 入口起一个 HTTP 代理端口，反代 Emby；拦截播放请求并 302 到网盘直链
- filepath_mapping 路径映射：`/本地挂载前缀/ => 115账号名` 或 `源账号 >> 播放账号`
- 115 直链：路径解析（逐级列目录，带缓存）→ pickcode → download_url（带 TTL 缓存）
- 跨号秒传播放：主号资源在小号播放目录秒传一份副本，用小号出直链；副本登记后定时清理
- 配置完全独立：playback_proxy.accounts_115，与监控用的 115_cookie / 115_secondary_cookie 互不干扰
"""

import json
import logging
import os
import queue
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

import requests
from requests.adapters import HTTPAdapter

from app.api_115 import Client115
from app.api_guangya import ClientGuangya, GuangyaAuthError

logger = logging.getLogger("play_proxy")

# 复用共享 HTTP 连接池（keep-alive，省去每次查 Emby/代拉/反代的 TCP+TLS 握手）；
# 同时检测 requests.* 是否被单测 patch，确保与既有单测 100% 兼容。
_ORIG_REQUESTS_GET = requests.get
_ORIG_REQUESTS_HEAD = requests.head
_ORIG_REQUESTS_REQUEST = requests.request
_HTTP_SESSION_LOCK = threading.Lock()
_HTTP_SESSION = None


def _get_http_session() -> requests.Session:
    global _HTTP_SESSION
    if _HTTP_SESSION is not None:
        return _HTTP_SESSION
    with _HTTP_SESSION_LOCK:
        if _HTTP_SESSION is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=64, pool_maxsize=128)
            sess.mount("http://", adapter)
            sess.mount("https://", adapter)
            _HTTP_SESSION = sess
    return _HTTP_SESSION


def _http_get(url: str, **kwargs):
    kwargs.setdefault("timeout", 30)
    if requests.get is not _ORIG_REQUESTS_GET:
        return requests.get(url, **kwargs)
    return _get_http_session().get(url, **kwargs)


def _http_head(url: str, **kwargs):
    kwargs.setdefault("timeout", 30)
    if requests.head is not _ORIG_REQUESTS_HEAD:
        return requests.head(url, **kwargs)
    return _get_http_session().head(url, **kwargs)


def _http_request(method: str, url: str, **kwargs):
    kwargs.setdefault("timeout", 30)
    if requests.request is not _ORIG_REQUESTS_REQUEST:
        return requests.request(method, url, **kwargs)
    return _get_http_session().request(method, url, **kwargs)


# 播放下一集后台预热开关（默认开启，可设 PLAY_PROXY_PREWARM_NEXT_EPISODE=0 关闭）
_PREWARM_NEXT_EPISODE_DEFAULT = (
    os.environ.get("PLAY_PROXY_PREWARM_NEXT_EPISODE", "1").strip().lower()
    not in ("0", "false", "no", "off")
)
_PREWARM_TTL_SECONDS = 600
# 下一集预热防刷护栏：延迟触发（秒）与每账号每分钟最大预热次数
_PREWARM_DELAY_SECONDS = max(
    0.0, float(os.environ.get("PLAY_PROXY_PREWARM_DELAY_SECONDS", "15") or "15")
)
_PREWARM_MAX_PER_ACCOUNT_PER_MIN = max(
    1, int(os.environ.get("PLAY_PROXY_PREWARM_MAX_PER_MIN", "2") or "2")
)
# 115 单账号风控熔断退避阶梯（秒）：2 分钟 -> 5 分钟 -> 15 分钟
_RISK_COOLDOWN_LADDER = (120, 300, 900)
_RISK_SOFT_STRIKE_THRESHOLD = 2  # 软失败（如秒传超时）连续达到该次数触发账号级熔断
# 115 单账号 API 温和节流最小间隔（秒），降低高峰期并发触发 405 的概率
_P115_API_MIN_INTERVAL_SECONDS = max(
    0.0, float(os.environ.get("PLAY_PROXY_115_MIN_INTERVAL", "0.18") or "0.18")
)
# 异常客户端刷流风控告警阈值（5 分钟内请求不同影片数）
_CLIENT_BURST_WINDOW_SECONDS = 300
_CLIENT_BURST_WARN_ITEMS = max(
    3, int(os.environ.get("PLAY_PROXY_BURST_WARN_ITEMS", "15") or "15")
)
# 播放副本定时分批删除（降低单次大批量删文件触发 115 风控风险）
_CLEAN_BATCH_SIZE = max(
    1, int(os.environ.get("PLAY_PROXY_CLEAN_BATCH_SIZE", "50") or "50")
)
_CLEAN_BATCH_SLEEP_SECONDS = max(
    0.0, float(os.environ.get("PLAY_PROXY_CLEAN_BATCH_SLEEP", "2.0") or "2.0")
)
# 定时自动清理保护窗（秒）：跳过近 15 分钟内刚秒传落盘的活跃副本；手动清理不受此限
_CLEAN_RECENT_PROTECT_SECONDS = 15 * 60


def _pickcode_to_file_id(pickcode: str) -> str:
    """本地 0ms 将 115 pickcode 解码为 file_id（不调用网络 API）。"""
    pc = str(pickcode or "").strip()
    if not pc:
        return ""
    try:
        from p115pickcode import pickcode_to_id
        fid = pickcode_to_id(pc)
        return str(fid) if fid and int(fid) > 0 else ""
    except Exception:
        return ""


def _parse_item_mtime_epoch(raw_ts) -> float:
    """解析 115 文件时间字段（支持 int/str Unix 时间戳或 YYYY-MM-DD HH:MM[:SS]），无法解析返回 0.0。"""
    if raw_ts is None or raw_ts == "":
        return 0.0
    if isinstance(raw_ts, (int, float)):
        return float(raw_ts) if raw_ts > 0 else 0.0
    s = str(raw_ts).strip()
    if not s:
        return 0.0
    if s.isdigit():
        val = float(s)
        return val if val > 0 else 0.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return time.mktime(time.strptime(s, fmt))
        except ValueError:
            continue
    return 0.0
# 流式转发块大小（256KB：降低 4K 高码率场景 syscall 与 Python 循环开销）
_STREAM_CHUNK_SIZE = 256 * 1024


def _looks_like_115_risk_error(err) -> bool:
    """判断异常或返回消息是否像 115 405 / 频控 / 风控信号。"""
    text = str(err or "").lower()
    if not text:
        return False
    return (
        "405" in text
        or "method not allowed" in text
        or "风控" in text
        or "限流" in text
        or "频繁" in text
        or "too many" in text
        or "429" in text
    )

_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CONFIG_DIR_ENV = os.environ.get("TG_CONFIG_DIR") or os.environ.get("CONFIG_DIR")
CONFIG_DIR = os.path.abspath(_CONFIG_DIR_ENV) if _CONFIG_DIR_ENV else os.path.join(_BASE_DIR, "config")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")
PLAY_COPIES_FILE = os.path.join(CONFIG_DIR, "play_copies.json")
PLAY_PROXY_LOG_FILE = os.path.join(CONFIG_DIR, "logs", "play_proxy.log")
# 播放访问记录（谁/哪个入口/放了什么），落盘环形缓冲
PLAY_ACCESS_FILE = os.path.join(CONFIG_DIR, "play_proxy_access.json")
_PLAY_ACCESS_MAX = 300
# 同一 入口+用户+item 在该时间窗内合并为一条（更新时间与次数）；
# 30 分钟窗口可覆盖 SenPlayer/Infuse 等播放器播片期间每 7~10 分钟续连请求，避免同一集拆成多条
_PLAY_ACCESS_DEDUP_SECONDS = 1800

# 活跃播放登记（用于账号并发阈值路由）：条目 TTL（秒），防止 Emby 会话无法反查时脏数据累积
_ACTIVE_PLAY_TTL = 4 * 3600
# 活跃登记落盘节流间隔（秒）：1s 内多次登记只落盘一次，且放后台线程，避免拖慢 302 起播
_ACTIVE_PLAYS_SAVE_INTERVAL = 1.0
# 跨号秒传失败冷却（秒）：同一 播放账号+资源路径 秒传失败后，该时间窗内跳过重试、直接回退主号出链，
# 避免播放器起播的多次 range 请求反复刷 115 秒传 API（列目录/秒传校验）而拖慢起播
_TRANSFER_FAIL_COOLDOWN_SECONDS = 30
# 跨号秒传总超时（秒）：秒传环节（含 115 反作弊 sign_check 二次校验的 Range 读源文件）整体耗时上限。
# 超过该值仍未返回（115 限流/风控导致的"拖慢不报错"）即放弃小号秒传、直接用主号直链兜底起播，
# 后台线程继续把秒传跑完（副本落盘供下次复用）。可被环境变量覆盖。
_SECOND_TRANSFER_TIMEOUT_SECONDS = max(
    3, int(os.environ.get("SECOND_TRANSFER_TIMEOUT_SECONDS", "8") or "8")
)
# Emby /Sessions 拉取缓存（秒）
_EMBY_SESSIONS_TTL = 10
# 活跃播放登记落盘文件（重启后恢复，重启前开始的播放仍可被会话匹配续上）
ACTIVE_PLAYS_FILE = os.path.join(CONFIG_DIR, "play_proxy_active.json")

# 115 目录路径 -> cid 映射的持久化文件：容器重启后冷启动无需逐级列目录（冷起播最大头，实测 3.7s）
PLAY_DIR_CID_FILE = os.path.join(CONFIG_DIR, "play_dir_cid_cache.json")
# 持久化条目的 wall-clock 有效期（秒）：媒体库目录结构相对稳定，给 24h；
# 陈旧 cid（目录被删/重建）由 locate 路径的失效重试兜底
_DIR_CID_PERSIST_TTL = 24 * 3600

# 异地公网 IP 与播放小号的粘性时长（秒）：同 IP 连续追剧优先粘在同一小号，避免多号串 IP
_IP_STICKY_TTL = 6 * 3600

# IP 归属地/运营商查询（ip-api.com 免费批量接口），结果缓存 24h
_IP_GEO_TTL = 24 * 3600
_IP_GEO_FAIL_TTL = 60
_IP_GEO_MAX_ITEMS = 2048
_ip_geo_cache: dict = {}  # ip -> (expire_ts, {"region": str, "isp": str})
_ip_geo_lock = threading.Lock()
_ip_geo_inflight: set = set()  # 后台异步预热去重集合，避免重复并发查同一 IP


def _normalize_client_ip(ip: str) -> str:
    """规范化客户端 IP 字符串（兼容 ::ffff:a.b.c.d 映射地址）。"""
    raw = str(ip or "").strip()
    if not raw:
        return ""
    try:
        import ipaddress
        addr = ipaddress.ip_address(raw)
        if getattr(addr, "ipv4_mapped", None) is not None:
            addr = addr.ipv4_mapped
        return str(addr)
    except Exception:
        return raw


def _is_private_ip(ip: str) -> bool:
    norm = _normalize_client_ip(ip)
    if not norm:
        return False
    try:
        import ipaddress
        addr = ipaddress.ip_address(norm)
        return bool(addr.is_private or addr.is_loopback or addr.is_link_local)
    except Exception:
        return False


_BUILTIN_LOCAL_NETWORKS = None


def _get_builtin_local_networks():
    global _BUILTIN_LOCAL_NETWORKS
    if _BUILTIN_LOCAL_NETWORKS is None:
        import ipaddress
        _BUILTIN_LOCAL_NETWORKS = tuple(
            ipaddress.ip_network(cidr)
            for cidr in (
                "10.0.0.0/8",
                "172.16.0.0/12",
                "192.168.0.0/16",
                "127.0.0.0/8",
                "169.254.0.0/16",
                "::1/128",
                "fc00::/7",
                "fe80::/10",
            )
        )
    return _BUILTIN_LOCAL_NETWORKS


def _is_local_or_whitelisted_ip(ip: str, extra_cidrs: str = "") -> bool:
    """判断客户端 IP 是否属于本地/内网或配置的白名单网段。

    空 IP（如管理页试解析、内部调用）视为本地，不触发异地拦截。
    内置放行 RFC1918 内网、回环与链路本地地址；Tailscale(100.64.0.0/10) 等可通过 extra_cidrs 放行。
    """
    norm = _normalize_client_ip(ip)
    if not norm:
        return True
    try:
        import ipaddress
        addr = ipaddress.ip_address(norm)
        for net in _get_builtin_local_networks():
            if addr.version == net.version and addr in net:
                return True
        for raw_token in re.split(r"[,，;\s]+", str(extra_cidrs or "")):
            token = raw_token.strip()
            if not token:
                continue
            try:
                net = ipaddress.ip_network(token, strict=False)
                if addr.version == net.version and addr in net:
                    return True
            except Exception:
                continue
        return False
    except Exception:
        return True


_ISP_CN_RULES = (
    (("china mobile", "cmcc", "cmnet", "中国移动", "移动"), "中国移动"),
    (("china unicom", "china169", "cncgroup", "unicom", "中国联通", "联通"), "中国联通"),
    (("chinanet", "china telecom", "chinatelecom", "ctnet", "cn2", "中国电信", "电信"), "中国电信"),
    (("china broadcast", "cbn", "gdcatv", "topway", "中国广电", "广电"), "中国广电"),
    (("cernet", "china education", "教育网"), "教育网"),
    (("cstnet", "科技网"), "科技网"),
    (("china tietong", "railcom", "铁通"), "中国铁通"),
    (("great wall", "dr.peng", "pengboshi", "长城宽带", "鹏博士"), "长城宽带"),
    (("alibaba", "aliyun", "阿里云"), "阿里云"),
    (("tencent", "腾讯云"), "腾讯云"),
    (("huawei", "华为云"), "华为云"),
    (("cloudflare",), "Cloudflare"),
    (("amazon", "aws"), "AWS"),
    (("google",), "Google"),
    (("microsoft", "azure"), "微软云"),
    (("netcup",), "Netcup"),
)


def _normalize_isp_cn(isp: str) -> str:
    """将 ip-api / 兜底接口返回的冗长英文或简写运营商名统一映射为简明中文。"""
    raw = str(isp or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    for keywords, cn in _ISP_CN_RULES:
        if any(k in low for k in keywords):
            return cn
    return raw


_GEO_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def _resolve_ip_geo_baidu(ip: str) -> dict:
    """第一主源（国内直连高精度）：百度 opendata，返回如「江苏省无锡市 移动」「上海市浦东新区 电信」。"""
    try:
        r = requests.get(
            "https://opendata.baidu.com/api.php",
            params={"query": ip, "co": "", "resource_id": "6006", "oe": "utf8"},
            headers=_GEO_HEADERS,
            timeout=3.5,
        )
        if r.status_code == 200:
            data = (r.json() or {}).get("data") or []
            loc = str((data[0] or {}).get("location") or "").strip() if data else ""
            if loc:
                parts = loc.split()
                if len(parts) >= 2:
                    region = " ".join(parts[:-1])
                    isp = _normalize_isp_cn(parts[-1])
                    return {"region": region, "isp": isp}
                return {"region": loc, "isp": ""}
    except Exception:
        pass
    return {}


def _resolve_ip_geo_ip9(ip: str) -> dict:
    """第二备源（国内高精度）：ip9.com.cn，返回省市区与中文运营商。"""
    try:
        r = requests.get(
            "https://ip9.com.cn/get",
            params={"ip": ip},
            headers=_GEO_HEADERS,
            timeout=3.5,
        )
        if r.status_code == 200:
            body = r.json() or {}
            if body.get("ret") == 200:
                dt = body.get("data") or {}
                parts = [str(dt.get(k) or "").strip() for k in ("prov", "city", "area")]
                parts = [x for x in parts if x]
                dedup = list(dict.fromkeys(parts))
                region = " ".join(dedup)
                isp = _normalize_isp_cn(dt.get("isp") or "")
                if region or isp:
                    return {"region": region, "isp": isp}
    except Exception:
        pass
    return {}


def _resolve_ip_geo_single_cn(ip: str) -> tuple:
    geo = _resolve_ip_geo_baidu(ip)
    if not geo:
        geo = _resolve_ip_geo_ip9(ip)
    return ip, geo


def resolve_ip_geo(ips) -> dict:
    """批量查询 IP 归属地与运营商（国内优先三级查询）。

    优先级：百度 opendata（国内直连高精度）→ ip9.com.cn（国内备源）→ ip-api.com（海外兜底）。
    返回 {ip: {"region": "江苏省无锡市", "isp": "中国移动"}}；局域网返回「局域网」。
    成功结果缓存 24h，失败结果仅缓存 60s 避免长时间空白。
    """
    result = {}
    if not ips:
        return result
    now = time.time()
    pending = []
    with _ip_geo_lock:
        for ip in dict.fromkeys(str(i).strip() for i in ips if i):
            if _is_private_ip(ip):
                result[ip] = {"region": "局域网", "isp": ""}
                continue
            hit = _ip_geo_cache.get(ip)
            if hit and hit[0] > now:
                result[ip] = hit[1]
            else:
                pending.append(ip)
    if not pending:
        return result
    resolved = {}
    # 1) 百度主查 + ip9 备查（并发线程池，单批最多查 30 个不同 IP 避免阻塞页面）
    cn_batch = pending[:30]
    try:
        from concurrent.futures import ThreadPoolExecutor
        workers = min(6, max(1, len(cn_batch)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for ip, geo in pool.map(_resolve_ip_geo_single_cn, cn_batch):
                if geo:
                    resolved[ip] = geo
    except Exception as exc:
        logger.debug("[PlayProxy] 国内 IP 归属地并发查询异常: %s", exc)
    # 2) 未命中的 IP（如海外 IP 或国内源偶发超时）走 ip-api.com 批量兜底
    still_missing = [ip for ip in pending[:100] if ip not in resolved]
    if still_missing:
        try:
            resp = requests.post(
                "http://ip-api.com/batch?lang=zh-CN&fields=status,query,regionName,city,isp",
                json=still_missing, timeout=4,
            )
            if resp.status_code == 200:
                for item in resp.json() or []:
                    if item.get("status") != "success":
                        continue
                    parts = [p for p in (item.get("regionName"), item.get("city")) if p]
                    dedup = list(dict.fromkeys(parts))
                    geo = {"region": " ".join(dedup), "isp": _normalize_isp_cn(item.get("isp") or "")}
                    resolved[item.get("query") or ""] = geo
        except Exception as exc:
            logger.debug("[PlayProxy] ip-api 兜底查询失败: %s", exc)
    with _ip_geo_lock:
        expired_ips = [k for k, (exp, _) in _ip_geo_cache.items() if exp <= now]
        for k in expired_ips:
            _ip_geo_cache.pop(k, None)
        for ip in pending:
            hit_geo = resolved.get(ip)
            geo = hit_geo or {"region": "", "isp": ""}
            ttl = _IP_GEO_TTL if hit_geo else _IP_GEO_FAIL_TTL
            _ip_geo_cache.pop(ip, None)
            _ip_geo_cache[ip] = (now + ttl, geo)
            result[ip] = geo
        while len(_ip_geo_cache) > _IP_GEO_MAX_ITEMS:
            _ip_geo_cache.pop(next(iter(_ip_geo_cache)))
    return result


_MUNICIPALITIES = ("北京", "上海", "天津", "重庆", "香港", "澳门")
_AUTONOMOUS_REGION_RE = re.compile(r"(?:壮族|回族|维吾尔)?自治区")


def _normalize_city_key(region: str) -> str:
    """将 IP 归属地文本归一为城市级键（用于同城亲和分流）。

    示例：
    - 上海市浦东新区 / 上海市徐汇区 / 上海 上海 -> 上海
    - 江苏省无锡市 / 江苏省无锡市江阴市 / 江苏 无锡 -> 江苏无锡
    - 广西壮族自治区南宁市 -> 广西南宁
    - 局域网 / 空字符串 -> ""
    """
    s = str(region or "").strip()
    if not s or s == "局域网":
        return ""
    compact = re.sub(r"\s+", "", s)
    if compact.startswith("中国") and len(compact) > 2:
        compact = compact[2:]
    for m in _MUNICIPALITIES:
        if compact.startswith(m):
            return m
    s_clean = _AUTONOMOUS_REGION_RE.sub("省", compact)
    m = re.match(r"^([\u4e00-\u9fff]{2,3}?)省([\u4e00-\u9fff]{2,8}?)(?:市|地区|自治州|盟)", s_clean)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    parts = [p.strip() for p in re.split(r"\s+", s) if p.strip()]
    if len(parts) >= 2 and all(re.search(r"[\u4e00-\u9fff]", p) for p in parts[:2]):
        p0 = _AUTONOMOUS_REGION_RE.sub("", parts[0]).rstrip("省市")
        p1 = re.sub(r"(?:市|地区|自治州|盟)$", "", parts[1])
        if p0 in _MUNICIPALITIES:
            return p0
        if p0 and p1:
            return p0 if p0 == p1 else f"{p0}{p1}"
    if re.fullmatch(r"[\u4e00-\u9fff]{2,12}", compact):
        return re.sub(r"(?:省|市|特别行政区)$", "", compact)
    return s


def get_cached_ip_city(ip: str, warmup: bool = True) -> str:
    """非阻塞读取 IP 的缓存归属城市键（0ms 不拖慢 302 起播）。

    未命中缓存时立即返回空串，并在 warmup=True 时后台异步触发 resolve_ip_geo 预热。
    """
    norm_ip = _normalize_client_ip(ip)
    if not norm_ip or _is_local_or_whitelisted_ip(norm_ip):
        return ""
    now = time.time()
    need_warmup = False
    with _ip_geo_lock:
        hit = _ip_geo_cache.get(norm_ip)
        if hit and hit[0] > now:
            return _normalize_city_key((hit[1] or {}).get("region") or "")
        if warmup and norm_ip not in _ip_geo_inflight:
            _ip_geo_inflight.add(norm_ip)
            need_warmup = True
    if need_warmup:
        def _bg_warmup(target_ip: str):
            try:
                resolve_ip_geo([target_ip])
            except Exception:
                pass
            finally:
                with _ip_geo_lock:
                    _ip_geo_inflight.discard(target_ip)
        threading.Thread(target=_bg_warmup, args=(norm_ip,), daemon=True, name=f"ip-geo-{norm_ip}").start()
    return ""


def _parse_allowed_regions(raw: str) -> tuple:
    """解析账号级允许外网地区白名单（逗号/分号/顿号分隔），归一化为小写关键词元组。"""
    tokens = []
    for part in re.split(r"[,，;；、\n]+", str(raw or "")):
        s = part.strip()
        if not s:
            continue
        norm = (_normalize_city_key(s) or s).strip().lower()
        if norm and norm not in tokens:
            tokens.append(norm)
    return tuple(tokens)


def _region_matches_allowed(raw_region: str, allowed_tokens: tuple) -> bool:
    """判定 IP 归属地文本是否命中账号允许地区白名单（Fail-Closed：空归属地返回 False）。"""
    if not allowed_tokens:
        return True
    raw = str(raw_region or "").strip()
    if not raw:
        return False
    city_key = _normalize_city_key(raw).lower()
    compact = re.sub(r"\s+", "", raw).lower()
    return any((tok in city_key) or (tok in compact) for tok in allowed_tokens)


def get_ip_region_sync(ip: str) -> str:
    """读取 IP 原始归属地文本：优先命中 24h 内存缓存（0ms），仅在未命中时同步快查一次并写入缓存。"""
    norm_ip = _normalize_client_ip(ip)
    if not norm_ip or _is_local_or_whitelisted_ip(norm_ip):
        return ""
    now = time.time()
    with _ip_geo_lock:
        hit = _ip_geo_cache.get(norm_ip)
        if hit and hit[0] > now:
            return str((hit[1] or {}).get("region") or "")
    try:
        geo = (resolve_ip_geo([norm_ip]) or {}).get(norm_ip) or {}
        return str(geo.get("region") or "")
    except Exception:
        return ""


# strm 指向云端真实视频时的候选扩展名
_VIDEO_EXTS = (".mkv", ".mp4", ".ts", ".avi", ".mov", ".wmv", ".flv", ".iso", ".m2ts", ".rmvb", ".webm", ".mpg", ".vob")

# 剧集集号（跨盘模糊匹配用）：S01E02 / s1e12 / S01E1155（长篇动漫4位集号）
_EP_RE = re.compile(r"[Ss](\d{1,2})[Ee](\d{1,4})")

# 质量/版本标签（跨盘文件名差异主要来自这些尾巴，如 光鸭 xxx.DV.mkv vs 115 xxx.mkv）
_QUALITY_TOKEN_RE = re.compile(
    r"(?i)(?<![a-z0-9])(?:1080p|2160p|720p|480p|576p|4k|8k|hdr10\+?|hdr|dolby|vision|"
    r"dv|web[-. ]?dl|webrip|bluray|bdrip|hdtv|remux|x264|x265|h264|h265|hevc|avc|av1|"
    r"aac|ac3|eac3|dts|flac|truehd|atmos|10bit|8bit|60fps)(?![a-z0-9])"
)


def _normalize_video_stem(stem: str) -> str:
    """归一化视频文件名主干：去质量标签/「第N集」/分隔符/emoji标记，用于跨盘模糊匹配。

    两盘文件常带各自盘的 emoji 标记（光鸭 xxx.🦆.mp4 vs 115 xxx.☁️.mkv），
    非文字符号一律剥除，只留中日韩文字与字母数字。"""
    s = str(stem or "").lower()
    s = _QUALITY_TOKEN_RE.sub("", s)
    s = re.sub(r"第\s*\d+\s*集", "", s)
    # 剥 emoji/符号：保留 CJK 统一表意、日文假名、韩文音节、\w（字母数字下划线）
    s = re.sub(r"[^\w\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", "", s)
    return s

# 服务端代拉 302 时请求上游使用的兜底 UA（与 Redia 一致；光鸭/AList 直链不绑定 UA）
_DEFAULT_UA = "Emby/2.1.09g (Linux;Android 11) ExoPlayerLib/2.18.7"


def _resolve_log_level() -> int:
    """读取 playback_proxy.log_level（默认 INFO），非法值回退 INFO。"""
    try:
        cfg = load_playback_config()
        level_name = str(cfg.get("log_level") or "INFO").strip().upper()
    except Exception:
        level_name = "INFO"
    return getattr(logging, level_name, logging.INFO)


def _ensure_log_handler():
    """给 play_proxy logger 挂独立滚动日志文件（幂等）。"""
    if getattr(logger, "_pp_file_handler", None):
        return
    try:
        os.makedirs(os.path.dirname(PLAY_PROXY_LOG_FILE), exist_ok=True)
        from logging.handlers import RotatingFileHandler
        handler = RotatingFileHandler(
            PLAY_PROXY_LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(handler)
        logger._pp_file_handler = handler
    except Exception:
        pass


def apply_log_level():
    """按配置设置 logger/handler 级别（幂等，reload 时可重复调用）。"""
    _ensure_log_handler()
    level = _resolve_log_level()
    logger.setLevel(level)
    handler = getattr(logger, "_pp_file_handler", None)
    if handler is not None:
        handler.setLevel(level)


apply_log_level()

DEFAULT_PLAYBACK_PROXY_CONFIG = {
    "enabled": False,
    "url_cache_expire": 1800,
    "accounts_115": [],
    "accounts_guangya": [],
    "emby_servers": [],
    # 光鸭限速应急开关：命中光鸭账号出链前，先用该 115 账号按同相对路径
    # （集号/归一化文件名模糊匹配）劫持到 115 直链；空字符串 = 关闭。
    "guangya_fallback_115_account": "",
    # 光鸭限速探测：出链后先下载首段实测速度，低于阈值视为限速，
    # 按映射顺序切换到下一个光鸭账号（大号限速 → 小号镜像接管）。
    "guangya_speed_probe_enabled": False,
    "guangya_speed_probe_bytes": 524288,     # 探测下载字节数（512KB）
    "guangya_speed_probe_min_kbps": 1024,    # 最低速度阈值 KB/s（约 1MB/s）
    "guangya_speed_probe_timeout": 15,       # 探测总超时（秒）
    "guangya_slow_cache_seconds": 300,       # 限速账号判定缓存（期间直接跳过该账号）
    # 115 异地 302 防风控策略（方案 C）：
    # - remote_block_primary_fallback: 公网异地 IP 在配置了播放小号时，小号满载/熔断/秒传失败禁止回退主号 302
    # - remote_max_ips_per_account: 单 115 小号同时服务的不同异地公网 IP 上限（0 = 不限）
    # - remote_local_cidrs: 额外视为本地白名单的 IP/CIDR（逗号分隔，如 Tailscale 网段或自家固定公网 IP）
    "remote_block_primary_fallback": True,
    "remote_max_ips_per_account": 0,
    "remote_local_cidrs": "",
    "remote_city_affinity": False,
    # 日志级别：DEBUG/INFO/WARNING/ERROR，默认 INFO（DEBUG 太多会刷屏）
    "log_level": "INFO",
}

# 拦截的播放路径：/emby/videos/{id}/stream*、/videos/{id}/original、/emby/Audio/{id}/universal 等
_PLAY_PATH_RE = re.compile(
    r"^/(?:emby/)?(?:videos|Audio)/(?P<item>[0-9a-fA-F-]+)/(?P<kind>stream|original|universal)(?:\.[^/?]+)?/?$"
)

_HOP_BY_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "host",
    "accept-encoding",
}


def load_playback_config() -> dict:
    """读取 config.json 中的 playback_proxy 块（带默认值补全）。"""
    env_dir = (os.environ.get("TG_CONFIG_DIR") or os.environ.get("CONFIG_DIR") or "").strip()
    cfg_file = os.path.join(env_dir, "config.json") if env_dir else CONFIG_FILE
    cfg = dict(DEFAULT_PLAYBACK_PROXY_CONFIG)
    try:
        with open(cfg_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        block = raw.get("playback_proxy")
        if isinstance(block, dict):
            cfg.update(block)
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.warning("[PlayProxy] 读取配置失败: %s", exc)
    cfg["accounts_115"] = [a for a in (cfg.get("accounts_115") or []) if isinstance(a, dict)]
    cfg["accounts_guangya"] = [a for a in (cfg.get("accounts_guangya") or []) if isinstance(a, dict)]
    cfg["emby_servers"] = [s for s in (cfg.get("emby_servers") or []) if isinstance(s, dict)]
    return cfg


def _split_accounts(text: str) -> list:
    """按逗号（含中文逗号）拆分账号名，去空白/首尾斜杠、去空项。"""
    result = []
    for part in re.split(r"[,，]", str(text or "")):
        part = part.strip().strip("/")
        if part:
            result.append(part)
    return result


def _as_list(value) -> list:
    """归一化为账号名列表：None → []，str → [str]，list/tuple 原样返回。"""
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    return list(value)


def _split_priority_chain(text: str):
    """解析优先级链 `小号@5 > 大号@5 > 主号` → (["小号","大号","主号"], [5,5,None])。

    每个账号可带 @N 并发阈值；末位不带 @N 视为不限（None）。
    """
    names = []
    thresholds = []
    for part in re.split(r">", str(text or "")):
        part = part.strip().strip("/")
        if not part:
            continue
        name, thr = part, None
        if "@" in part:
            name, _, t = part.partition("@")
            name = name.strip().strip("/")
            t = t.strip()
            if t.isdigit():
                thr = int(t)
        if name:
            names.append(name)
            thresholds.append(thr)
    return names, thresholds


def parse_filepath_mapping(text: str) -> list:
    """解析映射文本，返回 [(prefix, source_names, play_names, thresholds, http_base, relay)]。

    source_names / play_names 为账号名列表；thresholds 为优先级链的并发阈值列表
    （与 source_names 平行，非优先级模式为空列表）；http 映射两账号字段为 None。

    行格式：
      /CloudNAS/115open/ => 主号                  # 直接用「主号」出直链
      /CloudNAS/115open/ => 主号,备号            # 随机选择：逗号分隔，随机挑一个账号出链，缺文件秒传兜底
      /CloudNAS/115open/ => 小号@5 > 大号@5 > 主号  # 优先级链：优先小号，小号并发>=5 走大号，大号满走主号兜底
      /CloudNAS/115open/ => 主号 >> 小号          # 主号定位资源，秒传到小号播放
      /CloudNAS/115open/ => 主号 >> 小号1,小号2   # 多目标小号：随机打乱依次秒传，成功即用
      /CloudNAS/光鸭云盘/ => 光鸭                                    # 光鸭原生 API 直出（accounts_guangya）
      /CloudNAS/光鸭云盘/ => http://192.168.1.10:5244/d/光鸭云盘/     # 服务端代拉 302（AList 等 HTTP 源）
      /CloudNAS/光鸭云盘/ => proxy http://192.168.1.10:5244/d/光鸭云盘/  # 服务端代拉流转发
    """
    rules = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=>" not in line:
            continue
        left, right = line.split("=>", 1)
        prefix = left.strip().replace("\\", "/")
        target = right.strip()
        if not prefix or not target:
            continue
        if not prefix.endswith("/"):
            prefix += "/"
        relay = False
        if target.lower().startswith("proxy "):
            relay = True
            target = target[6:].strip()
        if target.lower().startswith("http://") or target.lower().startswith("https://"):
            rules.append((prefix, None, None, [], target.rstrip("/") + "/", relay))
            continue
        if ">>" in target:
            src_raw, dst_raw = target.split(">>", 1)
            src = src_raw.strip().strip("/")
            rules.append((prefix, [src] if src else [], _split_accounts(dst_raw), [], None, False))
        elif ">" in target:
            names, thresholds = _split_priority_chain(target)
            rules.append((prefix, names, [], thresholds, None, False))
        else:
            rules.append((prefix, _split_accounts(target), [], [], None, False))
    # 前缀最长优先
    rules.sort(key=lambda r: len(r[0]), reverse=True)
    return rules


class _TTLCache:
    def __init__(self, max_items: int = 2048):
        self._data = {}
        self._lock = threading.Lock()
        self._max_items = max(1, int(max_items or 2048))

    def get(self, key):
        with self._lock:
            hit = self._data.get(key)
            if not hit:
                return None
            value, expire_at = hit
            if expire_at < time.monotonic():
                self._data.pop(key, None)
                return None
            return value

    def delete(self, key):
        with self._lock:
            self._data.pop(key, None)

    def set(self, key, value, ttl):
        now = time.monotonic()
        with self._lock:
            self._data.pop(key, None)
            self._data[key] = (value, now + max(1, int(ttl)))
            if len(self._data) > self._max_items:
                expired = [k for k, (_, exp) in self._data.items() if exp < now]
                for k in expired:
                    self._data.pop(k, None)
                while len(self._data) > self._max_items:
                    self._data.pop(next(iter(self._data)))

    def items(self):
        now = time.monotonic()
        with self._lock:
            expired = [k for k, (_, exp) in self._data.items() if exp < now]
            for k in expired:
                self._data.pop(k, None)
            return [(k, v) for k, (v, _) in self._data.items()]

    def clear(self):
        with self._lock:
            self._data.clear()

    def stats(self):
        with self._lock:
            now = time.monotonic()
            alive = sum(1 for _, exp in self._data.values() if exp >= now)
            return {"entries": len(self._data), "alive": alive}


class _DirCidStore:
    """115 目录路径 -> cid 映射的磁盘持久化（按播放账号分组）。

    结构: {"<account>": {"<dir_lower>": {"cid": "...", "exp": <wall-clock 过期时间>}}}
    容器重启后冷启动直接从磁盘回填内存缓存，省去逐级列目录的 115 API 调用。
    """

    def __init__(self, path: str = PLAY_DIR_CID_FILE):
        self.path = path
        self._lock = threading.Lock()
        self._data = self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_locked(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def get(self, account: str, dir_lower: str):
        """返回 (cid, 剩余秒数)；不存在或已过期返回 None。"""
        key = str(dir_lower or "").strip("/").lower()
        with self._lock:
            ent = (self._data.get(account) or {}).get(key)
            if not ent:
                return None
            remain = float(ent.get("exp") or 0) - time.time()
            if remain <= 0:
                return None
            cid = str(ent.get("cid") or "")
            return (cid, remain) if cid else None

    def load_account(self, account: str):
        """返回 {dir_lower: (cid, 剩余秒数)}，跳过并清理过期条目。"""
        now = time.time()
        out = {}
        with self._lock:
            entries = self._data.get(account) or {}
            stale = []
            for k, ent in entries.items():
                remain = float(ent.get("exp") or 0) - now
                cid = str(ent.get("cid") or "")
                if remain > 0 and cid:
                    out[str(k or "").strip("/").lower()] = (cid, remain)
                else:
                    stale.append(k)
            if stale:
                for k in stale:
                    entries.pop(k, None)
                try:
                    self._save_locked()
                except Exception as exc:
                    logger.warning("[PlayProxy] 目录 cid 缓存清理落盘失败: %s", exc)
        return out

    def set(self, account: str, dir_lower: str, cid: str, ttl: int = _DIR_CID_PERSIST_TTL):
        key = str(dir_lower or "").strip("/").lower()
        with self._lock:
            self._data.setdefault(account, {})[key] = {
                "cid": str(cid), "exp": time.time() + max(60, int(ttl)),
            }
            try:
                self._save_locked()
            except Exception as exc:
                logger.warning("[PlayProxy] 目录 cid 缓存落盘失败: %s", exc)

    def delete(self, account: str, dir_lower: str):
        key = str(dir_lower or "").strip("/").lower()
        with self._lock:
            entries = self._data.get(account)
            if not entries or key not in entries:
                return
            entries.pop(key, None)
            try:
                self._save_locked()
            except Exception as exc:
                logger.warning("[PlayProxy] 目录 cid 缓存落盘失败: %s", exc)


class PlayAccount115:
    """一个独立的 115 播放账号（cookie 在播放版块内单独配置）。"""

    def __init__(self, name: str, conf: dict, dir_store=None):
        self.name = name
        self.cookie = str(conf.get("cookie") or "").strip()
        self.safe_code = str(conf.get("safe_code") or "").strip()
        self.auto_delete = bool(conf.get("auto_delete", True))
        self.auto_delete_hour = int(conf.get("auto_delete_hour", 3))
        self.auto_delete_minute = int(conf.get("auto_delete_minute", 30))
        self.play_copy_dir = str(conf.get("play_copy_dir") or "RediaPlay").strip().strip("/") or "RediaPlay"
        self.allowed_regions = str(conf.get("allowed_regions") or "").strip()
        self._allowed_region_tokens = _parse_allowed_regions(self.allowed_regions)
        self.client = Client115(self.cookie) if self.cookie else None
        self._dir_cid_cache = _TTLCache()     # 目录路径 -> cid
        self._file_meta_cache = _TTLCache()   # 文件相对路径 -> meta
        self._dir_videos_cache = _TTLCache()  # 目录路径 -> [视频文件名...]（下一集预热用）
        self._play_copy_cache = _TTLCache()   # (play_cid, name_l, size) -> 副本 meta
        self._dir_store = dir_store           # _DirCidStore 或 None（测试构造时无持久化）
        # 账号级风控熔断器状态
        self._risk_lock = threading.Lock()
        self._risk_cooldown_until = 0.0
        self._risk_strikes = 0
        self._risk_soft_strikes = 0
        self._risk_reason = ""
        self._risk_last_event_mono = 0.0
        # 单账号 API 温和节流锁
        self._pace_lock = threading.Lock()
        self._last_api_mono = 0.0
        self._load_persisted_dir_cache()

    def _pace_api(self):
        """单账号温和节流：两次实际 115 API 调用至少间隔 _P115_API_MIN_INTERVAL_SECONDS。"""
        interval = _P115_API_MIN_INTERVAL_SECONDS
        if interval <= 0:
            return
        pace_lock = getattr(self, "_pace_lock", None)
        if pace_lock is None:
            return
        with pace_lock:
            now = time.monotonic()
            last = float(getattr(self, "_last_api_mono", 0.0) or 0.0)
            wait = interval - (now - last)
            if wait > 0:
                time.sleep(wait + random.uniform(0.0, 0.03))
            self._last_api_mono = time.monotonic()

    def is_risk_cooled_down(self) -> bool:
        """账号是否处于 115 风控熔断静默期（含底层 fs_files 405 冷却）。"""
        now = time.monotonic()
        if now < float(getattr(self, "_risk_cooldown_until", 0.0) or 0.0):
            return True
        client = getattr(self, "client", None)
        if client is not None and callable(getattr(client, "is_fs_files_rate_limited", None)):
            try:
                if client.is_fs_files_rate_limited() is True:
                    return True
            except Exception:
                pass
        return False

    def risk_cooldown_remaining(self) -> float:
        now = time.monotonic()
        rem = max(0.0, float(getattr(self, "_risk_cooldown_until", 0.0) or 0.0) - now)
        if rem > 0:
            return rem
        client = getattr(self, "client", None)
        if client is not None and callable(getattr(client, "is_fs_files_rate_limited", None)):
            try:
                if client.is_fs_files_rate_limited() is True:
                    return max(1.0, float(getattr(client, "_fs_files_405_until", 0.0) or 0.0) - now)
            except Exception:
                pass
        return 0.0

    def mark_risk_event(self, reason: str, *, severe: bool = False) -> float:
        """记录 115 风控/限流事件；达到阈值后触发账号级指数退避静默（2m -> 5m -> 15m）。"""
        lock = getattr(self, "_risk_lock", None)
        if lock is None:
            return 0.0
        now = time.monotonic()
        with lock:
            if now - float(getattr(self, "_risk_last_event_mono", 0.0) or 0.0) > 1800:
                self._risk_strikes = 0
                self._risk_soft_strikes = 0
            self._risk_last_event_mono = now
            if not severe:
                self._risk_soft_strikes = int(getattr(self, "_risk_soft_strikes", 0) or 0) + 1
                if self._risk_soft_strikes < _RISK_SOFT_STRIKE_THRESHOLD:
                    return 0.0
                self._risk_soft_strikes = 0
            self._risk_strikes = int(getattr(self, "_risk_strikes", 0) or 0) + 1
            idx = min(self._risk_strikes - 1, len(_RISK_COOLDOWN_LADDER) - 1)
            cooldown = float(_RISK_COOLDOWN_LADDER[idx])
            self._risk_cooldown_until = max(float(getattr(self, "_risk_cooldown_until", 0.0) or 0.0), now + cooldown)
            self._risk_reason = str(reason or "115 风控限流")
            logger.warning(
                "[PlayProxy][风控熔断] 账号 %s 触发账号级静默 %.0fs（第 %d 次，原因：%s），期间优先跳过该账号",
                self.name, cooldown, self._risk_strikes, self._risk_reason,
            )
            return cooldown

    def mark_risk_healthy(self) -> None:
        """正常出链或秒传成功后清零软计数；若熔断已结束则重置阶梯。"""
        lock = getattr(self, "_risk_lock", None)
        if lock is None:
            return
        now = time.monotonic()
        with lock:
            self._risk_soft_strikes = 0
            if now >= float(getattr(self, "_risk_cooldown_until", 0.0) or 0.0):
                self._risk_strikes = 0
                self._risk_reason = ""

    def _load_persisted_dir_cache(self):
        """启动时把磁盘上未过期的 目录->cid 回填进内存缓存，冷启动免逐级列目录。"""
        if not self._dir_store:
            return
        try:
            for dir_lower, (cid, remain) in self._dir_store.load_account(self.name).items():
                self._dir_cid_cache.set(dir_lower, cid, max(60, int(remain)))
        except Exception as exc:
            logger.warning("[PlayProxy] %s 加载目录 cid 缓存失败: %s", self.name, exc)

    def _persist_dir_cid(self, dir_lower: str, cid: str):
        if not self._dir_store:
            return
        try:
            self._dir_store.set(self.name, dir_lower, cid)
        except Exception as exc:
            logger.debug("[PlayProxy:%s] 持久化目录 cid 缓存失败(%s): %s", self.name, dir_lower, exc)

    def _invalidate_dir_cid(self, rel_dir: str):
        """目录 cid 疑似陈旧（目录被删/重建）时，同时清掉内存与磁盘缓存。"""
        key = rel_dir.strip("/").lower()
        self._dir_cid_cache.delete(key)
        if self._dir_store:
            try:
                self._dir_store.delete(self.name, key)
            except Exception as exc:
                logger.debug("[PlayProxy:%s] 清理目录 cid 缓存失败(%s): %s", self.name, key, exc)

    def _peek_dir_cid(self, rel_dir: str):
        """仅查询缓存（内存或磁盘），不触发列目录；无缓存返回 None。"""
        key = rel_dir.strip("/").lower()
        hit = self._dir_cid_cache.get(key)
        if hit is not None:
            return hit
        if self._dir_store:
            try:
                ent = self._dir_store.get(self.name, key)
                if ent:
                    return ent[0]
            except Exception as exc:
                logger.debug("[PlayProxy:%s] 读取目录 cid 缓存失败(%s): %s", self.name, key, exc)
        return None

    @property
    def available(self) -> bool:
        return bool(self.client and self.client.p115_client)

    def status(self) -> dict:
        return {
            "name": self.name,
            "cloud": "115",
            "configured": bool(self.cookie),
            "available": self.available,
            "init_error": getattr(self.client, "p115_client_init_error", "") if self.client else "未配置 Cookie",
            "risk_cooldown_remaining": round(self.risk_cooldown_remaining(), 1),
            "risk_reason": str(getattr(self, "_risk_reason", "") or ""),
        }

    # ---------- 目录 / 文件定位 ----------
    def _find_child(self, parent_cid: str, name: str, want_dir: bool, _state=None):
        """在 parent_cid 下找 name（want_dir 区分目录/文件），找不到返回 None。

        若传入 _state dict，则仅当 API 调用失败时置 _state["dir_invalid"]=True——
        用于区分「目录有效但文件不存在」（如 .strm 在云端只有同名 .mkv）和「目录
        cid 已失效」（API 报错），避免把前者误判为后者而触发昂贵的逐级重解析。
        """
        offset = 0
        name_l = name.lower()
        while True:
            self._pace_api()
            resp = self.client.list_folder_items(parent_cid, offset=offset, limit=200)
            if not resp.get("success"):
                if _state is not None:
                    _state["dir_invalid"] = True
                return None
            items = resp.get("items") or []
            for item in items:
                if bool(item.get("is_dir")) == want_dir and str(item.get("name", "")).lower() == name_l:
                    return item
            if len(items) < 200:
                return None
            offset += 200

    def resolve_dir_cid(self, rel_dir: str, ttl: int = 600):
        """把相对目录路径解析成 cid（逐级列目录，带多级前缀缓存）。失败返回 None。

        缓存层级：内存 TTLCache -> 磁盘持久化（重启存活）-> 最深已缓存前缀往下逐级列目录。
        """
        rel_dir = rel_dir.strip("/")
        if not rel_dir:
            return "0"
        cache_key = rel_dir.lower()
        cached = self._dir_cid_cache.get(cache_key)
        if cached is not None:
            return cached
        # 内存 miss 回查磁盘：容器重启后冷启动免逐级列目录
        if self._dir_store:
            try:
                ent = self._dir_store.get(self.name, cache_key)
            except Exception:
                ent = None
            if ent:
                cid, remain = ent
                self._dir_cid_cache.set(cache_key, cid, max(60, int(remain)))
                return cid

        parts = rel_dir.split("/")
        # 从最深父前缀往上找已有缓存，同库换剧直接从父目录续查、免从根目录 "0" 重列
        cid = "0"
        start_idx = 0
        for idx in range(len(parts) - 1, 0, -1):
            prefix_rel = "/".join(parts[:idx])
            prefix_cid = self._peek_dir_cid(prefix_rel)
            if prefix_cid is not None:
                cid = str(prefix_cid)
                self._dir_cid_cache.set(prefix_rel.lower(), cid, ttl)
                start_idx = idx
                break

        for idx in range(start_idx, len(parts)):
            part = parts[idx]
            item = self._find_child(cid, part, want_dir=True)
            if not item:
                # 若从已缓存的中间前缀续查失败（中间目录可能被删/重建），回退从根目录重查一次
                if start_idx > 0 and idx == start_idx:
                    stale_prefix = "/".join(parts[:start_idx])
                    self._invalidate_dir_cid(stale_prefix)
                    return self.resolve_dir_cid(rel_dir, ttl=ttl)
                return None
            cid = str(item["id"])
            prefix_key = "/".join(parts[:idx + 1]).lower()
            self._dir_cid_cache.set(prefix_key, cid, ttl)
            self._persist_dir_cid(prefix_key, cid)
        return cid

    @staticmethod
    def _item_to_meta(item: dict, fallback_name: str = "") -> dict:
        return {
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or fallback_name),
            "sha1": str(item.get("sha1") or "").upper(),
            "size": int(item.get("size") or 0),
            "pickcode": str(item.get("pickcode") or ""),
        }

    def _scan_dir_for_file(self, dir_cid: str, parent: str, target_name: str,
                           ttl: int = 300, _state=None):
        """单次列目录同时完成：精确匹配、.strm 同主干视频匹配、同目录兄弟文件缓存预填。

        收益：
        1. .strm 不再先列一遍目录找 .strm 再列第二遍找 .mkv（API 请求直接减半）；
        2. 同季/同目录下其他集数同步写入 _file_meta_cache，换集连播 0 次列目录；
        3. 记录同目录视频列表供下一集后台预热使用。
        """
        target_l = target_name.lower()
        is_strm = target_l.endswith(".strm")
        strm_stem = target_l[:-5] if is_strm else ""
        parent_l = parent.strip("/").lower()
        exact_match = None
        strm_match = None
        video_names = []
        dir_videos_cache = getattr(self, "_dir_videos_cache", None)
        offset = 0

        while True:
            self._pace_api()
            resp = self.client.list_folder_items(dir_cid, offset=offset, limit=200)
            if not resp.get("success"):
                if _state is not None:
                    _state["dir_invalid"] = True
                return None
            raw_items = resp.get("items") or []
            for entry in raw_items:
                if entry.get("is_dir"):
                    continue
                cname = str(entry.get("name") or "")
                if not cname:
                    continue
                cname_l = cname.lower()
                meta = self._item_to_meta(entry, cname)
                # 顺手缓存同目录所有兄弟文件，换集连播直接命中内存
                sibling_key = f"{parent_l}/{cname_l}" if parent_l else cname_l
                self._file_meta_cache.set(sibling_key, meta, ttl)
                cstem, cext = os.path.splitext(cname)
                if cext.lower() in _VIDEO_EXTS:
                    video_names.append(cname)
                    # 同时缓存同名 .strm 键（不覆盖真实 .strm 文件）
                    strm_alias = f"{parent_l}/{cstem.lower()}.strm" if parent_l else f"{cstem.lower()}.strm"
                    if self._file_meta_cache.get(strm_alias) is None:
                        self._file_meta_cache.set(strm_alias, meta, ttl)
                if exact_match is None and cname_l == target_l:
                    exact_match = entry
                elif is_strm and strm_match is None and cstem.lower() == strm_stem and cext.lower() in _VIDEO_EXTS:
                    strm_match = entry

            # 精确命中即可提前结束（当页兄弟文件已完成预填）
            if exact_match is not None:
                if dir_videos_cache is not None and video_names:
                    dir_videos_cache.set(parent_l, video_names, ttl)
                return exact_match
            if len(raw_items) < 200:
                break
            offset += 200

        if dir_videos_cache is not None and video_names:
            dir_videos_cache.set(parent_l, video_names, ttl)
        if strm_match is not None:
            logger.info("[PlayProxy] strm 命中云端文件: %s -> %s", target_name, strm_match.get("name"))
            return strm_match
        return None

    def locate_file(self, rel_path: str, ttl: int = 300):
        """按网盘相对路径定位文件，返回 {id,name,sha1,size,pickcode} 或 None。"""
        rel_path = rel_path.strip("/")
        if not rel_path:
            return None
        cache_key = rel_path.lower()
        cached = self._file_meta_cache.get(cache_key)
        if cached is not None:
            return cached or None
        parts = rel_path.split("/")
        parent = "/".join(parts[:-1])
        had_cached_dir = bool(parent) and self._peek_dir_cid(parent) is not None
        dir_cid = self.resolve_dir_cid(parent)
        if dir_cid is None:
            self._file_meta_cache.set(cache_key, False, 60)
            return None
        state = {}
        item = self._scan_dir_for_file(dir_cid, parent, parts[-1], ttl=ttl, _state=state)
        if not item and had_cached_dir and state.get("dir_invalid"):
            # 仅当 API 调用失败（目录 cid 可能陈旧，被删/重建）才兜底重解析；文件翻页
            # 没找到（如 .strm 云端只有同名 .mkv）不在此列，否则每次 strm 起播都白付逐级列目录
            self._invalidate_dir_cid(parent)
            dir_cid2 = self.resolve_dir_cid(parent)
            if dir_cid2 and dir_cid2 != dir_cid:
                logger.info("[PlayProxy] %s 目录 cid 已更新 %s -> %s，重找文件: %s",
                            self.name, dir_cid, dir_cid2, rel_path)
                dir_cid = dir_cid2
                item = self._scan_dir_for_file(dir_cid, parent, parts[-1], ttl=ttl, _state=state)
        if not item:
            self._file_meta_cache.set(cache_key, False, 60)
            return None
        meta = self._item_to_meta(item, parts[-1])
        self._file_meta_cache.set(cache_key, meta, ttl)
        return meta

    # ---------- 跨盘模糊定位（光鸭劫持115用） ----------
    def locate_file_fuzzy(self, rel_path: str, ttl: int = 300):
        """模糊定位：同目录下按集号/归一化文件名匹配。失败返回 None。

        场景：光鸭路径劫持到 115 出链——两盘目录结构一致，但文件名可能带不同
        质量标签尾巴（如 光鸭「xxx.S01E01.第1集.DV.mkv」 vs 115「xxx.S01E01.
        第1集.mkv」）。匹配优先级：SxxExx 集号 → 归一化主干相等/互为前缀 →
        目录内唯一视频文件。
        """
        rel_path = (rel_path or "").strip("/")
        if not rel_path:
            return None
        cache_key = "fz:" + rel_path.lower()
        cached = self._file_meta_cache.get(cache_key)
        if cached is not None:
            return cached or None
        meta = self._locate_file_fuzzy_uncached(rel_path)
        self._file_meta_cache.set(cache_key, meta or False, ttl if meta else 60)
        return meta

    def _locate_file_fuzzy_uncached(self, rel_path: str):
        parts = rel_path.split("/")
        target = parts[-1]
        stem, ext = os.path.splitext(target)
        # .strm 对应同主干真实视频；非视频后缀（nfo/jpg 等）不参与模糊定位
        if ext.lower() not in _VIDEO_EXTS and ext.lower() != ".strm":
            return None
        parent = "/".join(parts[:-1])
        had_cached_dir = bool(parent) and self._peek_dir_cid(parent) is not None
        dir_cid = self.resolve_dir_cid(parent)
        if dir_cid is None:
            return None
        candidates = []
        offset = 0
        retried_stale = False
        while True:
            self._pace_api()
            resp = self.client.list_folder_items(dir_cid, offset=offset, limit=200)
            if not resp.get("success"):
                # 列目录失败且 cid 来自缓存：可能是陈旧 cid（目录被删/重建），失效重解析一次
                if offset == 0 and had_cached_dir and not retried_stale:
                    retried_stale = True
                    self._invalidate_dir_cid(parent)
                    dir_cid2 = self.resolve_dir_cid(parent)
                    if dir_cid2 and dir_cid2 != dir_cid:
                        logger.info("[PlayProxy] %s 目录 cid 已更新 %s -> %s，重列目录: %s",
                                    self.name, dir_cid, dir_cid2, parent)
                        dir_cid = dir_cid2
                        continue
                return None
            items = [i for i in (resp.get("items") or []) if not i.get("is_dir")]
            for it in items:
                nm = str(it.get("name") or "")
                cstem, cext = os.path.splitext(nm)
                if cext.lower() in _VIDEO_EXTS:
                    candidates.append((cstem, it))
            if len(items) < 200:
                break
            offset += 200
        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0].lower())
        # 1) SxxExx 集号匹配（须叠加剧名主干校验，防止同目录混剧错配）
        stem_l = stem.lower()
        m_ep = _EP_RE.search(stem_l)
        if m_ep:
            se = (int(m_ep.group(1)), int(m_ep.group(2)))
            norm_t_noep = _EP_RE.sub("", _normalize_video_stem(stem))
            ep_hits = []
            for cstem, it in candidates:
                cm = _EP_RE.search(cstem.lower())
                if not cm or (int(cm.group(1)), int(cm.group(2))) != se:
                    continue
                if norm_t_noep:
                    norm_c_noep = _EP_RE.sub("", _normalize_video_stem(cstem))
                    if not (norm_c_noep and (norm_c_noep == norm_t_noep
                            or norm_t_noep.startswith(norm_c_noep)
                            or norm_c_noep.startswith(norm_t_noep))):
                        continue
                ep_hits.append((cstem, it))
            if ep_hits:
                return self._fuzzy_meta(self._pick_fuzzy(ep_hits, stem_l), rel_path, "ep")
        # 2) 归一化主干匹配（相等或互为前缀，覆盖质量尾巴差异）
        norm_t = _normalize_video_stem(stem)
        if norm_t:
            norm_hits = []
            for cstem, it in candidates:
                norm_c = _normalize_video_stem(cstem)
                if norm_c and (norm_c == norm_t or norm_t.startswith(norm_c) or norm_c.startswith(norm_t)):
                    norm_hits.append((cstem, it))
            if norm_hits:
                return self._fuzzy_meta(self._pick_fuzzy(norm_hits, stem_l), rel_path, "norm")
        # 3) 目录内唯一视频文件
        if len(candidates) == 1:
            return self._fuzzy_meta(candidates[0], rel_path, "single")
        return None

    @staticmethod
    def _pick_fuzzy(hits, target_stem_l: str):
        """多候选时选与目标共同前缀最长的（同集多质量版取命名最相近的）。"""
        if len(hits) == 1:
            return hits[0]
        from os.path import commonprefix
        return max(hits, key=lambda h: len(commonprefix([h[0].lower(), target_stem_l])))

    def _fuzzy_meta(self, chosen, rel_path: str, via: str):
        cstem, item = chosen
        meta = {
            "id": str(item.get("id") or ""),
            "name": str(item.get("name") or cstem),
            "sha1": str(item.get("sha1") or "").upper(),
            "size": int(item.get("size") or 0),
            "pickcode": str(item.get("pickcode") or ""),
        }
        logger.info("[PlayProxy] %s 模糊定位命中(%s): %s -> %s", self.name, via, rel_path, meta["name"])
        return meta

    def get_download_url(self, pickcode: str, user_agent: str = ""):
        if not self.available:
            return None
        try:
            self._pace_api()
            download = self.client.p115_client.download_url(
                str(pickcode), strict=True, user_agent=user_agent or None)
            url = str(download)
            if url:
                self.mark_risk_healthy()
            return url or None
        except Exception as exc:
            logger.warning("[PlayProxy] %s 获取直链失败: %s", self.name, exc)
            if _looks_like_115_risk_error(exc):
                self.mark_risk_event(f"download_url 限流/405: {exc}", severe=True)
            return None

    # ---------- 播放副本 ----------
    def ensure_play_copy_cid(self):
        return self.resolve_dir_cid(self.play_copy_dir) or self._create_play_copy_dir()

    def _create_play_copy_dir(self):
        if not self.available:
            init_err = getattr(self.client, "p115_client_init_error", "") if self.client else "未配置 Cookie"
            logger.warning("[PlayProxy] %s 账号不可用，无法创建/解析播放目录 %s（init_error=%s）",
                           self.name, self.play_copy_dir, init_err or "无")
            return None
        resp = self.client.ensure_folder_path("0", [self.play_copy_dir])
        if resp.get("success") and resp.get("cid"):
            cid = str(resp["cid"])
            self._dir_cid_cache.set(self.play_copy_dir.lower(), cid, 3600)
            self._persist_dir_cid(self.play_copy_dir.lower(), cid)
            return cid
        # ensure_folder_path 失败：打印具体原因（限流/风控/目录被删/创建失败等），避免「播放目录不可用」静默吞错
        logger.warning("[PlayProxy] %s 播放目录 %s 创建/解析失败: %s（error=%s code=%s errno=%s）",
                       self.name, self.play_copy_dir,
                       resp.get("message") or "无", resp.get("error") or "无",
                       resp.get("error_code"), resp.get("errno"))
        # ensure_folder_path 失败时兜底再查一次（可能并发已建）
        return self.resolve_dir_cid(self.play_copy_dir)

    def find_play_copy(self, play_cid: str, name: str, size: int):
        name_l = name.lower()
        size_i = int(size or 0)
        copy_cache = getattr(self, "_play_copy_cache", None)
        cache_key = (str(play_cid), name_l, size_i)
        if copy_cache is not None:
            hit = copy_cache.get(cache_key)
            if hit is not None:
                return hit
        offset = 0
        matched = None
        while True:
            self._pace_api()
            resp = self.client.list_folder_items(play_cid, offset=offset, limit=200)
            if not resp.get("success"):
                return None
            raw_items = resp.get("items") or []
            for item in raw_items:
                if item.get("is_dir"):
                    continue
                iname_l = str(item.get("name", "")).lower()
                isize = int(item.get("size") or 0)
                if copy_cache is not None and iname_l and item.get("pickcode"):
                    copy_cache.set((str(play_cid), iname_l, isize), item, 600)
                    if isize:
                        copy_cache.set((str(play_cid), iname_l, 0), item, 600)
                if matched is None and iname_l == name_l:
                    if size_i and isize != size_i:
                        continue
                    matched = item
            if matched is not None or len(raw_items) < 200:
                return matched
            offset += 200

    def list_play_copy_items(self) -> list:
        """列出专用播放副本目录（play_copy_dir）中的全部文件（非递归，严禁根目录）。"""
        if not self.available or not self.client:
            return []
        if not callable(getattr(self.client, "list_folder_items", None)):
            return []
        dir_name = str(self.play_copy_dir or "").strip().strip("/")
        if not dir_name or dir_name == "0":
            return []
        play_cid = self.resolve_dir_cid(dir_name)
        if not play_cid or str(play_cid).strip() == "0":
            return []
        collected = []
        seen_ids = set()
        offset = 0
        for _ in range(50):  # 最多扫 50 页（10,000 个文件）
            self._pace_api()
            resp = self.client.list_folder_items(play_cid, offset=offset, limit=200)
            if not isinstance(resp, dict) or not resp.get("success"):
                logger.warning(
                    "[PlayProxy] 扫描 %s 播放副本目录 %s 失败: %s",
                    self.name, dir_name, (resp or {}).get("message") if isinstance(resp, dict) else resp,
                )
                break
            raw_items = resp.get("items") or []
            for item in raw_items:
                if item.get("is_dir"):
                    continue
                fid = str(item.get("id") or "").strip()
                if not fid or fid == "0" or fid in seen_ids:
                    continue
                seen_ids.add(fid)
                collected.append({
                    "file_id": fid,
                    "name": str(item.get("name") or ""),
                    "mtime": item.get("mtime", 0),
                })
            if len(raw_items) < 200:
                break
            offset += 200
        return collected

    def second_transfer_from(self, source: "PlayAccount115", meta: dict, play_cid: str):
        """把 source 账号里的文件秒传到本账号的播放目录，返回 {'pickcode','file_id','name'} 或 None。"""
        if not (self.available and source.available):
            return None
        if not meta.get("sha1") or not meta.get("size"):
            return None

        existing = self.find_play_copy(play_cid, meta["name"], meta["size"])
        if existing and existing.get("pickcode"):
            return {"pickcode": str(existing["pickcode"]), "file_id": str(existing.get("id") or ""), "name": meta["name"], "reused": True}

        range_reader = None
        if meta.get("pickcode"):
            src_client = source.client
            src_pickcode = meta["pickcode"]
            range_reader = lambda sign_check: src_client.read_remote_range(src_pickcode, sign_check)

        self._pace_api()
        check = self.client.check_file_exists(
            meta["sha1"], int(meta["size"]), meta["name"],
            target=f"U_1_{play_cid}", file_path=None, range_reader=range_reader,
        )
        if not (check.get("success") and check.get("can_transfer")):
            msg = check.get("message")
            logger.warning("[PlayProxy] 秒传到 %s 失败: %s", self.name, msg)
            if _looks_like_115_risk_error(msg) or check.get("http_status") == 405:
                self.mark_risk_event(f"upload_init 限流/405: {msg}", severe=True)
            return None
        self.mark_risk_healthy()

        pickcode = str(check.get("pickcode") or "")
        raw_fid = check.get("file_id") or ""
        file_id = str(raw_fid) if raw_fid and str(raw_fid) != "0" else ""
        if not pickcode:
            copied = self.find_play_copy(play_cid, meta["name"], meta["size"])
            if copied:
                pickcode = str(copied.get("pickcode") or "")
                file_id = file_id or str(copied.get("id") or "")
        if not pickcode:
            return None
        if not file_id:
            file_id = _pickcode_to_file_id(pickcode)
        # 仅写入播放副本缓存，不再全局清空 _file_meta_cache（避免误伤其他剧的元数据缓存）
        copy_cache = getattr(self, "_play_copy_cache", None)
        if copy_cache is not None:
            copy_item = {"pickcode": pickcode, "id": file_id, "name": meta["name"], "size": int(meta.get("size") or 0)}
            copy_cache.set((str(play_cid), meta["name"].lower(), int(meta.get("size") or 0)), copy_item, 600)
        return {"pickcode": pickcode, "file_id": file_id, "name": meta["name"], "reused": False}


class PlayAccount123:
    """123 云盘播放账号。

    优先账密登录（user.123pan.cn 登录 + www.123684.com/b/api 业务接口，与 Redia 同链路，无需开发者权益包）；
    未配账密时回退 OpenAPI（clientID/clientSecret，业务接口需开发者权益包权益）。
    """

    cloud = "123"
    OPEN_API = "https://open-api.123pan.com"
    WEB_LOGIN_URL = "https://user.123pan.cn/api/user/sign_in"   # 123 账密登录（明文密码走 HTTPS，密码规则 6-16 位）
    WEB_API = "https://www.123684.com"                          # 123 Web 业务接口（123 轮换域名之一，Redia 同款）

    def __init__(self, name: str, conf: dict):
        self.name = name
        self.username = str(conf.get("username") or "").strip()
        self.password = str(conf.get("password") or "")
        self.client_id = str(conf.get("client_id") or "").strip()
        self.client_secret = str(conf.get("client_secret") or "").strip()
        self._mode = "web" if (self.username and self.password) else "open"
        self._token = ""
        self._token_expire_ts = 0.0
        self._init_error = ""
        self._token_dir = os.path.join(CONFIG_DIR, "123_token")
        safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", self.username or self.client_id)
        self._token_file = os.path.join(self._token_dir, f"{safe_id}.json") if safe_id else ""
        self._file_id_cache = _TTLCache()   # 目录路径 -> fileId
        self._meta_cache = _TTLCache(max_items=2048)  # fileId -> 定位时缓存的文件元数据（web download_info 需要 Size/S3KeyFlag/Etag）
        self._load_cached_token()

    @property
    def available(self) -> bool:
        return bool((self.username and self.password) or (self.client_id and self.client_secret))

    def status(self) -> dict:
        return {
            "name": self.name,
            "cloud": "123",
            "mode": self._mode,
            "configured": self.available,
            "available": self.available,
            "init_error": self._init_error,
        }

    # ---------- token ----------
    def _load_cached_token(self):
        try:
            if self._token_file and os.path.isfile(self._token_file):
                with open(self._token_file, encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("token") and float(data.get("expire_ts") or 0) > time.time() + 300:
                    self._token = data["token"]
                    self._token_expire_ts = float(data["expire_ts"])
        except Exception:
            pass

    def _save_token(self):
        try:
            os.makedirs(self._token_dir, exist_ok=True)
            with open(self._token_file, "w", encoding="utf-8") as f:
                json.dump({"token": self._token, "expire_ts": self._token_expire_ts}, f)
        except Exception as exc:
            logger.debug("[PlayProxy] 123 token 缓存写入失败: %s", exc)

    def _login(self) -> bool:
        if self._mode == "web":
            return self._login_web()
        return self._login_open()

    @staticmethod
    def _jwt_expire(token: str):
        """解码 JWT 的 exp（123 Web 账密登录返回的是长效 JWT，约 90 天）。"""
        try:
            import base64
            payload = token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(payload))
            return float(data["exp"]) if data.get("exp") else None
        except Exception:
            return None

    def _login_web(self) -> bool:
        try:
            resp = requests.post(
                self.WEB_LOGIN_URL,
                json={"passport": self.username, "password": self.password, "remember": True},
                headers={"Content-Type": "application/json", "platform": "web", "User-Agent": _DEFAULT_UA},
                timeout=30,
            )
            data = resp.json() or {}
            info = data.get("data") or {}
            token = str(info.get("accessToken") or info.get("token") or "")
            if token:
                self._token = token
                self._token_expire_ts = self._jwt_expire(token) or time.time() + 30 * 24 * 3600
                self._save_token()
                logger.info("[PlayProxy] %s 123 账密登录成功（Web 接口），token 有效期至 %s", self.name,
                            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self._token_expire_ts)))
                return True
            self._init_error = f"123 账密登录失败: {data.get('message') or resp.status_code}"
            logger.warning("[PlayProxy] %s %s", self.name, self._init_error)
            return False
        except Exception as exc:
            self._init_error = f"123 账密登录异常: {exc}"
            logger.warning("[PlayProxy] %s %s", self.name, self._init_error)
            return False

    def _login_open(self) -> bool:
        try:
            resp = requests.post(
                f"{self.OPEN_API}/api/v1/access_token",
                json={"clientID": self.client_id, "clientSecret": self.client_secret},
                headers={"Content-Type": "application/json", "Platform": "open_platform"},
                timeout=30,
            )
            data = resp.json() or {}
            # 注意：不能写 `data.get("code") or -1`——code=0 是成功，会被 or 短路成 -1 误判失败
            raw_code = data.get("code")
            code = -1 if raw_code is None else int(raw_code)
            if code != 0:
                self._init_error = f"123 获取 access_token 失败: {data.get('message') or resp.status_code}"
                logger.warning("[PlayProxy] %s %s", self.name, self._init_error)
                return False
            info = data.get("data") or {}
            self._token = str(info.get("accessToken") or "")
            expire_str = str(info.get("expiredAt") or "").replace("/", "-")
            try:
                self._token_expire_ts = time.mktime(time.strptime(expire_str[:19], "%Y-%m-%d %H:%M:%S"))
            except Exception:
                self._token_expire_ts = time.time() + 7 * 24 * 3600
            if self._token:
                self._save_token()
                logger.info("[PlayProxy] %s 123 access_token 获取成功，有效期至 %s", self.name, expire_str[:19])
                return True
            self._init_error = "123 access_token 返回为空"
            return False
        except Exception as exc:
            self._init_error = f"123 获取 access_token 异常: {exc}"
            logger.warning("[PlayProxy] %s %s", self.name, self._init_error)
            return False

    def _ensure_token(self) -> bool:
        if self._token and self._token_expire_ts > time.time() + 300:
            return True
        return self._login()

    def _api_get(self, path: str, params: dict, _retried: bool = False):
        if not self._ensure_token():
            return None
        try:
            resp = requests.get(
                f"{self.OPEN_API}{path}",
                params=params,
                headers={"Authorization": f"Bearer {self._token}", "Platform": "open_platform"},
                timeout=30,
            )
            data = resp.json() or {}
        except Exception as exc:
            logger.warning("[PlayProxy] %s 123 API 异常 %s: %s", self.name, path, exc)
            return None
        # 注意：不能写 `int(data.get("code") or -1)`——code=0 是成功，会被 or 短路成 -1 误判失败
        raw_code = data.get("code")
        code = -1 if raw_code is None else int(raw_code)
        if code == 0:
            return data.get("data")
        if code in (401, 1001, 1002) and not _retried:
            self._token = ""
            return self._api_get(path, params, _retried=True)
        logger.warning("[PlayProxy] %s 123 API 失败 %s: code=%s %s", self.name, path, code, str(data.get("message"))[:120])
        return None

    def _web_get(self, path: str, params: dict, _retried: bool = False):
        """123 Web 老接口 GET（b/api/file/list 等，与 Redia 同链路）。"""
        if not self._ensure_token():
            return None
        try:
            resp = requests.get(
                f"{self.WEB_API}{path}",
                params=params,
                headers={"Authorization": f"Bearer {self._token}", "platform": "web", "User-Agent": _DEFAULT_UA},
                timeout=30,
            )
            data = resp.json() or {}
        except Exception as exc:
            logger.warning("[PlayProxy] %s 123 Web API 异常 %s: %s", self.name, path, exc)
            return None
        raw_code = data.get("code")
        code = -1 if raw_code is None else int(raw_code)
        if code == 0:
            return data.get("data")
        if code == 401 and not _retried:
            self._token = ""
            return self._web_get(path, params, _retried=True)
        logger.warning("[PlayProxy] %s 123 Web API 失败 %s: code=%s %s", self.name, path, code, str(data.get("message"))[:120])
        return None

    def _web_post(self, path: str, body: dict, _retried: bool = False):
        """123 Web 老接口 POST（b/api/file/download_info 等）。"""
        if not self._ensure_token():
            return None
        try:
            resp = requests.post(
                f"{self.WEB_API}{path}",
                json=body,
                headers={"Authorization": f"Bearer {self._token}", "platform": "web", "User-Agent": _DEFAULT_UA},
                timeout=30,
            )
            data = resp.json() or {}
        except Exception as exc:
            logger.warning("[PlayProxy] %s 123 Web API 异常 %s: %s", self.name, path, exc)
            return None
        raw_code = data.get("code")
        code = -1 if raw_code is None else int(raw_code)
        if code == 0:
            return data.get("data")
        if code == 401 and not _retried:
            self._token = ""
            return self._web_post(path, body, _retried=True)
        logger.warning("[PlayProxy] %s 123 Web API 失败 %s: code=%s %s", self.name, path, code, str(data.get("message"))[:120])
        return None

    # ---------- 目录 / 文件定位 ----------
    def _list_children(self, parent_id: str):
        if self._mode == "web":
            items = []
            next_id = 0
            seen = set()
            while True:
                data = self._web_get("/b/api/file/list", {
                    "parentfileid": parent_id, "next": next_id, "driveid": 0, "limit": 100,
                    "orderby": "file_id", "orderdirection": "asc",
                    "indirectspace": "false", "event": "homeListFile", "trashed": "false",
                })
                if data is None:
                    return items
                batch = data.get("InfoList") or []
                items.extend(batch)
                try:
                    nxt = int(data.get("Next") or -1)
                except (TypeError, ValueError):
                    nxt = -1
                if not batch or nxt < 0 or nxt in seen:
                    return items
                seen.add(nxt)
                next_id = nxt
        items = []
        last_id = 0
        while True:
            data = self._api_get("/api/v2/file/list", {
                "parentFileId": parent_id, "limit": 100, "lastFileId": last_id,
            })
            if not data:
                return items
            items.extend(data.get("fileList") or [])
            last_id = int(data.get("lastFileId") or -1)
            if last_id < 0:
                return items

    def _find_child_id(self, parent_id: str, name: str, want_dir: bool):
        name_l = name.lower()
        for item in self._list_children(parent_id):
            is_dir = bool(int(item.get("Type") or item.get("type") or 0) == 1)
            fname = str(item.get("FileName") or item.get("filename") or "")
            if is_dir == want_dir and fname.lower() == name_l:
                return item
        return None

    def locate_file(self, rel_path: str):
        parts = [p for p in str(rel_path).split("/") if p]
        if not parts:
            return None
        parent_id = "0"
        for part in parts[:-1]:
            cache_key = f"dir:{parent_id}:{part.lower()}"
            dir_id = self._file_id_cache.get(cache_key)
            if dir_id is None:
                item = self._find_child_id(parent_id, part, want_dir=True)
                dir_id = str(item.get("FileId") or item.get("fileId")) if item else ""
                if dir_id:
                    self._file_id_cache.set(cache_key, dir_id, 3600)
            if not dir_id:
                logger.warning("[PlayProxy] %s 中未找到目录: %s（%s）", self.name, part, rel_path)
                return None
            parent_id = dir_id
        item = self._find_child_id(parent_id, parts[-1], want_dir=False)
        if not item:
            logger.warning("[PlayProxy] %s 中未找到文件: %s", self.name, rel_path)
            return None
        meta = {
            "file_id": str(item.get("FileId") or item.get("fileId")),
            "name": str(item.get("FileName") or item.get("filename")),
            "size": int(item.get("Size") or item.get("size") or 0),
            "s3_key_flag": str(item.get("S3KeyFlag") or ""),
            "etag": str(item.get("Etag") or ""),
        }
        self._meta_cache.set(meta["file_id"], meta, 3600)
        return meta

    def get_download_url(self, file_id: str, user_agent: str = ""):
        if not self.available:
            return None
        if self._mode == "web":
            meta = self._meta_cache.get(file_id) or {}
            try:
                fid_num = int(file_id)
            except (TypeError, ValueError):
                fid_num = file_id
            data = self._web_post("/b/api/file/download_info", {
                "driveId": 0,
                "fileID": fid_num,
                "Size": meta.get("size") or 0,
                "FileName": meta.get("name") or "",
                "S3KeyFlag": meta.get("s3_key_flag") or "",
                "Etag": meta.get("etag") or "",
            })
            url = str((data or {}).get("DownloadUrl") or "") or None
            return self._unwrap_download_url(url) if url else None
        data = self._api_get("/api/v1/file/download_info", {"fileID": file_id})
        url = str((data or {}).get("downloadUrl") or "")
        if not url:
            # 兼容部分账号用 fileId 参数名
            data = self._api_get("/api/v1/file/download_info", {"fileId": file_id})
            url = str((data or {}).get("downloadUrl") or "")
        return url or None

    def _unwrap_download_url(self, url: str):
        """123 Web 出链统一返回中转页（cjjd18.com/download-v2/?params=base64）。

        这里解码 params 得到 vip-download-cdn 地址，再请求它拿 210 JSON 里的最终流地址
        (data.redirect_url，cjjd19.com，实测不绑定 IP)，直接 302 给播放器即可直连播放，
        与 Redia 效果一致。失败回退原 url（至少给到中转页）。
        """
        if "params=" not in url or "download-v2" not in url:
            return url  # 已是直链形式，直接用
        try:
            import base64
            from urllib.parse import unquote
            p = url.split("params=", 1)[1].split("&", 1)[0]  # 去掉 &s3=0 等后续参数
            p = unquote(p)
            p += "=" * (-len(p) % 4)
            real = base64.urlsafe_b64decode(p).decode()
            resp = requests.get(
                real,
                headers={"User-Agent": _DEFAULT_UA, "Referer": f"{self.WEB_API}/"},
                timeout=20,
                allow_redirects=False,
            )
            data = resp.json() or {}
            ru = str((data.get("data") or {}).get("redirect_url") or "")
            if ru:
                logger.info("[PlayProxy] %s 123 解中转出最终流", self.name)
                return ru
            return url
        except Exception as exc:
            logger.warning("[PlayProxy] %s 123 解中转失败: %s，回退中转页", self.name, exc)
            return url


class PlayAccountGuangya:
    """光鸭云盘播放账号（原生 API 直出 signedURL，不经过 AList）。

    配置：name + access_token（refresh_token 可选，access_token 失效时自动续期）。
    出链：逐级 fs_files 定位 fileId（目录/文件缓存）→ get_res_download_url 拿 CDN 签名直链。
    与 123 一样不支持跨号秒传，不参与 115 并发阈值路由。
    """

    cloud = "guangya"

    def __init__(self, name: str, conf: dict):
        self.name = name
        self.access_token = str(conf.get("access_token") or "").strip()
        self.refresh_token = str(conf.get("refresh_token") or "").strip()
        self._init_error = ""
        self.client = None
        if self.access_token or self.refresh_token:
            try:
                self.client = ClientGuangya(self.access_token, self.refresh_token)
            except Exception as exc:
                self._init_error = f"光鸭客户端初始化失败: {exc}"
        self._dir_id_cache = _TTLCache()    # "dir:{parent_id}:{名称小写}" -> fileId
        self._file_meta_cache = _TTLCache() # "file:{parent_id}:{名称小写}" -> meta / False

    @property
    def available(self) -> bool:
        return bool(self.client and (self.access_token or self.refresh_token))

    def status(self) -> dict:
        return {
            "name": self.name,
            "cloud": "guangya",
            "configured": bool(self.access_token or self.refresh_token),
            "available": self.available,
            "init_error": self._init_error or ("" if self.client else "未配置光鸭 Token"),
        }

    # ---------- 目录 / 文件定位 ----------
    def _list_children(self, parent_id: str):
        items = []
        page = 0
        while True:
            data = self.client.fs_files(parent_id=parent_id, page=page, page_size=100)
            if not ClientGuangya._ok(data):
                logger.warning("[PlayProxy] %s 光鸭列目录失败: %s", self.name,
                               ClientGuangya._message(data, "未知错误"))
                return items
            batch = [ClientGuangya._normalize_item(raw) for raw in ClientGuangya._extract_items(data)]
            items.extend(batch)
            if len(batch) < 100:
                return items
            page += 1

    def _find_child(self, parent_id: str, name: str, want_dir: bool):
        name_l = name.lower()
        for item in self._list_children(parent_id):
            if bool(item.get("is_dir")) == want_dir and str(item.get("name", "")).lower() == name_l:
                return item
        return None

    def locate_file(self, rel_path: str):
        """按网盘相对路径定位文件，返回 {file_id,name,size} 或 None（.strm 自动回退同名视频文件）。"""
        parts = [p for p in str(rel_path).split("/") if p]
        if not parts:
            return None
        try:
            parent_id = ""
            for part in parts[:-1]:
                cache_key = f"dir:{parent_id}:{part.lower()}"
                dir_id = self._dir_id_cache.get(cache_key)
                if dir_id is None:
                    item = self._find_child(parent_id, part, want_dir=True)
                    dir_id = str(item.get("id") or "") if item else ""
                    if dir_id:
                        self._dir_id_cache.set(cache_key, dir_id, 3600)
                if not dir_id:
                    logger.warning("[PlayProxy] %s 中未找到目录: %s（%s）", self.name, part, rel_path)
                    return None
                parent_id = dir_id

            file_key = f"file:{parent_id}:{parts[-1].lower()}"
            cached = self._file_meta_cache.get(file_key)
            if cached is not None:
                return cached or None

            item = self._find_child(parent_id, parts[-1], want_dir=False)
            if not item and parts[-1].lower().endswith(".strm"):
                # Emby 的 .strm 在云端对应同名真实视频文件
                stem = parts[-1][:-5].lower()
                for cand in self._list_children(parent_id):
                    if cand.get("is_dir"):
                        continue
                    cstem, cext = os.path.splitext(str(cand.get("name") or ""))
                    if cstem.lower() == stem and cext.lower() in _VIDEO_EXTS:
                        logger.info("[PlayProxy] strm 命中云端文件: %s -> %s", parts[-1], cand.get("name"))
                        item = cand
                        break
            if not item:
                logger.warning("[PlayProxy] %s 中未找到文件: %s", self.name, rel_path)
                self._file_meta_cache.set(file_key, False, 60)
                return None
            try:
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            meta = {
                "file_id": str(item.get("id") or ""),
                "name": str(item.get("name") or parts[-1]),
                "size": size,
            }
            if not meta["file_id"]:
                return None
            self._file_meta_cache.set(file_key, meta, 300)
            return meta
        except GuangyaAuthError as exc:
            self._init_error = str(exc)
            logger.warning("[PlayProxy] %s 光鸭鉴权失败: %s", self.name, exc)
            return None
        except Exception as exc:
            logger.warning("[PlayProxy] %s 光鸭定位文件异常 %s: %s", self.name, rel_path, exc)
            return None

    def get_download_url(self, file_id: str, user_agent: str = ""):
        if not self.available:
            return None
        try:
            url, err = self.client.get_download_url(file_id)
        except GuangyaAuthError as exc:
            self._init_error = str(exc)
            logger.warning("[PlayProxy] %s 光鸭鉴权失败: %s", self.name, exc)
            return None
        except Exception as exc:
            logger.warning("[PlayProxy] %s 获取光鸭直链异常: %s", self.name, exc)
            return None
        if not url:
            logger.warning("[PlayProxy] %s 获取光鸭直链失败: %s", self.name, err or "未知错误")
            return None
        return url


class PlayCopyRegistry:
    """登记播放副本，供定时清理。"""

    def __init__(self, path: str = PLAY_COPIES_FILE):
        self.path = path
        self._lock = threading.Lock()
        self._records = self._load()

    def _load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._records, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def add(self, account: str, file_id: str, name: str):
        if not file_id:
            return
        with self._lock:
            if any(r.get("account") == account and r.get("file_id") == file_id for r in self._records):
                return
            self._records.append({
                "account": account, "file_id": file_id, "name": name,
                "added_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            })
            try:
                self._save()
            except Exception as exc:
                logger.warning("[PlayProxy] 保存播放副本登记失败: %s", exc)

    def take_account_records(self, account: str):
        with self._lock:
            mine = [r for r in self._records if r.get("account") == account]
            self._records = [r for r in self._records if r.get("account") != account]
            try:
                self._save()
            except Exception as exc:
                logger.warning("[PlayProxy] 保存播放副本登记失败: %s", exc)
            return mine

    def all(self):
        with self._lock:
            return list(self._records)


class EmbyClient:
    def __init__(self, host: str, api_key: str):
        self.host = host.rstrip("/")
        self.api_key = api_key

    def item_path(self, item_id: str, media_source_id: str = ""):
        try:
            # 注意：Emby 4.10 对 GET /Items/{id} 会 404，必须用 Ids= 查询形式
            resp = _http_get(
                f"{self.host}/emby/Items",
                params={"Ids": item_id, "api_key": self.api_key, "Fields": "Path,MediaSources"},
                timeout=10,
            )
            resp.raise_for_status()
            items = (resp.json() or {}).get("Items") or []
            data = items[0] if items else {}
        except Exception as exc:
            logger.warning("[PlayProxy] Emby 取 item %s 失败: %s", item_id, exc)
            return None
        if not data:
            logger.warning("[PlayProxy] Emby 上不存在 item %s", item_id)
            return None
        path = data.get("Path")
        media_sources = data.get("MediaSources") or []
        # 多版本：客户端在播放请求里带 MediaSourceId 指定版本，必须按 Id 取对应源的 Path，
        # 否则永远命中第一个源（选版本失效，全部播放同一版本）
        if media_source_id:
            wanted = str(media_source_id).strip().lower()
            for s in media_sources:
                if str(s.get("Id") or "").strip().lower() == wanted:
                    ms_path = s.get("Path")
                    if ms_path:
                        logger.info("[PlayProxy] item %s 按 MediaSourceId=%s 选版本: %s",
                                    item_id, media_source_id, ms_path)
                        return ms_path
                    break
            else:
                # 分组版本：多文件夹/跨库的多版本在 Emby 里是独立 item 按 PUK 分组，
                # 客户端把所选版本的 msid（形如 mediasource_<版本itemId>）挂在主版本 item 的
                # 播放 URL 上，本 item 的 MediaSources 里匹配不到；从 msid 尾部提取数字
                # 作为候选版本 item id，取回那个 item 的路径
                m = re.search(r"(\d+)$", str(media_source_id))
                alt_id = m.group(1) if m else ""
                if alt_id and alt_id != str(item_id):
                    alt_path = self.item_path(alt_id)
                    if alt_path:
                        logger.info("[PlayProxy] item %s 按 MediaSourceId=%s 落到分组版本 item %s: %s",
                                    item_id, media_source_id, alt_id, alt_path)
                        return alt_path
                logger.info("[PlayProxy] item %s 未匹配到 MediaSourceId=%s，回退默认源",
                            item_id, media_source_id)
        ms_path = next((s.get("Path") for s in media_sources if s.get("Path")), None)
        # strm 项目：Path 是本地 .strm 文件，MediaSources Path 才是 strm 内容（CD2 挂载路径/URL），映射应对齐后者
        if ms_path and str(path or "").lower().endswith(".strm"):
            logger.debug("[PlayProxy] item %s 为 strm，采用 MediaSources 路径: %s", item_id, ms_path)
            return ms_path
        return path or ms_path


class PlayAccessLog:
    """播放访问记录：谁在什么时间通过哪个入口播放了什么。

    落盘 JSON 环形缓冲（最新在前），同 入口+token+item 在时间窗内合并计数，
    避免播放器 Range 请求刷屏。
    """

    def __init__(self, path: str = PLAY_ACCESS_FILE, max_entries: int = _PLAY_ACCESS_MAX):
        self._path = path
        self._max = max_entries
        self._lock = threading.Lock()
        self._records = None  # 惰性加载

    def _load(self):
        if self._records is not None:
            return
        self._records = []
        try:
            if os.path.isfile(self._path):
                with open(self._path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self._records = data[: self._max]
        except Exception:
            self._records = []

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._records, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._path)
        except Exception as exc:
            logger.debug("[PlayProxy] 访问记录落盘失败: %s", exc)

    def record(self, entry: str, token: str, user: str, ua: str, ip: str,
               item_id: str, item_name: str, action: str, account: str = ""):
        now = time.time()
        with self._lock:
            self._load()
            # 用户识别有延迟（Emby 会话注册晚于首个播放请求），
            # 一旦某令牌解析出用户名，回填同入口同令牌的旧「未识别」记录
            if user and token:
                for old in self._records:
                    if old.get("entry") == entry and old.get("token") == token \
                            and not old.get("user"):
                        old["user"] = user
            # 时间窗内同 入口+(token或已识别用户)+item+IP 合并（IP 区分同令牌/无令牌的不同客户端）
            for rec in self._records:
                same_actor = (
                    rec.get("token") == token
                    or (bool(user) and str(rec.get("user") or "").strip().lower() == user.strip().lower())
                )
                if (rec.get("entry") == entry and same_actor
                        and rec.get("item_id") == item_id and rec.get("ip") == ip
                        and now - float(rec.get("ts") or 0) <= _PLAY_ACCESS_DEDUP_SECONDS):
                    rec["ts"] = now
                    rec["count"] = int(rec.get("count") or 1) + 1
                    rec["action"] = action
                    if account:
                        rec["account"] = account
                    if user and not rec.get("user"):
                        rec["user"] = user
                    if item_name and not rec.get("item_name"):
                        rec["item_name"] = item_name
                    self._records.insert(0, self._records.pop(self._records.index(rec)))
                    self._save()
                    return
            self._records.insert(0, {
                "ts": now, "entry": entry, "user": user or "", "ua": ua or "",
                "ip": ip or "", "item_id": item_id or "", "item_name": item_name or "",
                "action": action, "account": account or "", "count": 1, "token": token or "",
            })
            del self._records[self._max:]
            self._save()

    def recent(self, limit: int = 100) -> list:
        with self._lock:
            self._load()
            out = []
            for rec in self._records[: max(1, int(limit))]:
                r = {k: v for k, v in rec.items() if k != "token"}
                out.append(r)
            return out


def _extract_emby_token(full_path: str, headers) -> str:
    """从请求里取 Emby 用户令牌（query api_key / X-Emby-Token / X-Emby-Authorization）。"""
    try:
        query = parse_qs(urlsplit(full_path).query)
        for key in ("api_key", "ApiKey", "apikey"):
            if query.get(key):
                return query[key][0]
        if hasattr(headers, "get"):
            tok = headers.get("X-Emby-Token") or headers.get("X-MediaBrowser-Token") or ""
            if tok:
                return tok
            # SenPlayer 等客户端走 X-Emby-Authorization: MediaBrowser Client=..., Token="xxx"
            auth = headers.get("X-Emby-Authorization") or headers.get("Authorization") or ""
            m = re.search(r'Token="?([0-9a-fA-F]{16,})"?', auth)
            if m:
                return m.group(1)
    except Exception:
        pass
    return ""


def _extract_emby_device_id(full_path: str, headers) -> str:
    """从请求里取 Emby 设备 ID（query deviceId / X-Emby-DeviceId / Authorization 头）。"""
    try:
        query = parse_qs(urlsplit(full_path).query)
        for key in ("deviceId", "DeviceId", "deviceid"):
            if query.get(key):
                return query[key][0]
        if hasattr(headers, "get"):
            did = headers.get("X-Emby-DeviceId") or ""
            if did:
                return did
            auth = headers.get("X-Emby-Authorization") or ""
            m = re.search(r'DeviceId="?([^",]+)"?', auth)
            if m:
                return m.group(1)
    except Exception:
        pass
    return ""


# 用户令牌 → 用户名 缓存（"" 表示解析失败的负缓存）
_pp_user_cache = _TTLCache()
_pp_user_cache_lock = threading.Lock()
# item_id → 片名 缓存
_pp_item_name_cache = _TTLCache()


def _resolve_emby_user_name(host: str, user_token: str) -> str:
    """用用户自己的令牌问 Emby「我是谁」（GET /emby/Users/Me），带缓存。"""
    if not host or not user_token:
        return ""
    key = f"u:{host}|{user_token}"
    with _pp_user_cache_lock:
        cached = _pp_user_cache.get(key)
    if cached is not None:
        return "" if cached == "\x00" else str(cached)
    name = ""
    try:
        resp = _http_get(f"{host.rstrip('/')}/emby/Users/Me",
                         params={"api_key": user_token}, timeout=6)
        if resp.status_code == 200:
            name = str((resp.json() or {}).get("Name") or "")
    except Exception as exc:
        logger.debug("[PlayProxy] 解析 Emby 用户失败: %s", exc)
    # 成功结果缓存 30 分钟，失败负缓存 5 分钟（\x00 哨兵，TTLCache 不存空串）
    with _pp_user_cache_lock:
        _pp_user_cache.set(key, name or "\x00", 1800 if name else 300)
    return name


# 会话列表短缓存（兜底反推用户用，10 秒）
_pp_sessions_cache = _TTLCache()


def _resolve_user_by_session(host: str, api_key: str, item_id: str, device_id: str = "") -> str:
    """用户反查兜底：管理 key 拉 /emby/Sessions，按 正在播放的 item / 设备ID 匹配出用户名。

    匹配优先级（都讲求精确，宁可空也不猜）：
    1. 会话的 NowPlayingItem.Id == item_id → 该会话用户
    2. 会话的 DeviceId == 播放请求里的 deviceId（每台设备+客户端唯一）→ 该设备用户
       （同名用户多会话取其一；多个不同用户名则放弃，防串号）
    """
    if not host or not api_key:
        return ""
    skey = f"s:{host}"
    sessions = _pp_sessions_cache.get(skey)
    if sessions is None:
        sessions = []
        try:
            resp = _http_get(f"{host.rstrip('/')}/emby/Sessions",
                             params={"api_key": api_key}, timeout=6)
            if resp.status_code == 200:
                sessions = resp.json() or []
        except Exception as exc:
            logger.debug("[PlayProxy] 拉 Emby Sessions 失败: %s", exc)
        _pp_sessions_cache.set(skey, sessions, 10)
    # 1. 按正在播放的 item 精确匹配
    if item_id:
        for s in sessions:
            npi = s.get("NowPlayingItem") or {}
            if str(npi.get("Id") or "") == str(item_id):
                name = str(s.get("UserName") or "")
                if name:
                    return name
    # 2. 按设备 ID 匹配
    if device_id:
        matched = [s for s in sessions
                   if str(s.get("DeviceId") or "") == str(device_id) and s.get("UserName")]
        if matched:
            # 正在播放的会话优先
            playing = [s for s in matched if s.get("NowPlayingItem")]
            names = {str(s.get("UserName")) for s in (playing or matched)}
            if len(names) == 1:
                return names.pop()
    return ""


def _resolve_emby_item_name(host: str, api_key: str, item_id: str) -> str:
    """按 item id 取展示名（管理 key），带缓存；失败返回 ""。

    剧集拼「剧名 S01E12 第12集」，电影直接用片名。
    """
    if not host or not api_key or not item_id:
        return ""
    key = f"i:{host}|{item_id}"
    cached = _pp_item_name_cache.get(key)
    if cached is not None:
        return "" if cached == "\x00" else str(cached)
    name = ""
    try:
        resp = _http_get(f"{host.rstrip('/')}/emby/Items",
                         params={"Ids": item_id, "api_key": api_key,
                                 "Fields": "Name,SeriesName,ParentIndexNumber,IndexNumber,ProductionYear"},
                         timeout=6)
        if resp.status_code == 200:
            items = (resp.json() or {}).get("Items") or []
            if items:
                it = items[0]
                base = str(it.get("Name") or "")
                series = str(it.get("SeriesName") or "")
                if series:
                    # 剧集：剧名 + S01E12 + 集名
                    s_no = it.get("ParentIndexNumber")
                    e_no = it.get("IndexNumber")
                    se = ""
                    if isinstance(s_no, int) and isinstance(e_no, int):
                        se = f" S{s_no:02d}E{e_no:02d}"
                    name = f"{series}{se} {base}".strip()
                else:
                    year = it.get("ProductionYear")
                    name = f"{base} ({year})" if year else base
    except Exception as exc:
        logger.debug("[PlayProxy] 取 item 名称失败 %s: %s", item_id, exc)
    _pp_item_name_cache.set(key, name or "\x00", 3600 if name else 300)
    return name


class PlayProxyManager:
    """播放代理总控：账号、映射、缓存、代理端口、副本清理调度。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._servers = {}          # port -> (ThreadingHTTPServer, thread)
        self._accounts = {}         # name -> PlayAccount115
        self._url_cache = _TTLCache()
        self._item_path_cache = _TTLCache()
        self.config = load_playback_config()
        self.registry = PlayCopyRegistry()
        self._stop_event = threading.Event()
        self._scheduler_thread = None
        self._last_clean_mark = {}  # account -> 'YYYY-MM-DD'
        self.access_log = PlayAccessLog()
        # 活跃播放登记： (device_id, item_id) -> {"account", "server", "ts"}，用于账号并发阈值路由
        self._active_plays = {}
        self._active_plays_lock = threading.Lock()
        self._active_plays_file = ACTIVE_PLAYS_FILE
        self._sessions_cache = {}   # host -> {"ts": float, "sessions": list|None}
        self._load_active_plays()
        # 后台异步执行器：访问记录落盘 / 活跃登记落盘等非关键路径操作不阻塞 302 起播
        self._bg_queue = queue.Queue()
        self._bg_thread = threading.Thread(target=self._bg_worker, name="play-proxy-bg", daemon=True)
        self._bg_thread.start()
        # 活跃登记落盘节流状态
        self._active_plays_save_lock = threading.Lock()
        self._last_active_plays_save = 0.0
        # 跨号秒传失败负缓存：(play.name, rel_path.lower()) -> 失败时间戳标记，冷却期内跳过重试
        self._transfer_fail_cache = _TTLCache()
        # 同片并发起播合并（Singleflight）：防止播放器瞬间并发 HEAD+GET 重复跑上游 API 与秒传
        self._inflight_lock = threading.Lock()
        self._inflight_resolves = {}
        # 下一集后台预热去重缓存与每账号限频窗口
        self._prewarm_cache = _TTLCache()
        self._prewarm_rate_lock = threading.Lock()
        self._prewarm_timestamps = {}  # account_name -> [monotonic_ts...]
        # 客户端异常高频刷流检测（5 分钟不同影片数告警，仅日志不拦截正常观影）
        self._client_burst_lock = threading.Lock()
        self._client_cold_items = {}   # actor_key -> [(ts, item_id)...]
        self._client_burst_warned = {} # actor_key -> last_warn_ts
        # 异地公网 IP -> 最近使用的 115 播放小号粘性映射（同 IP 连播优先粘同一小号）
        self._ip_account_sticky = _TTLCache()
        # 异地公网 IP 归属城市 -> 最近使用的 115 播放小号粘性映射（开启同城亲和分流时生效）
        self._city_account_sticky = _TTLCache()

    # ---------- 配置 ----------
    def reload(self):
        apply_log_level()
        with self._lock:
            self.stop_servers()
            self.config = load_playback_config()
            self._accounts = {}
            self._url_cache.clear()
            self._item_path_cache.clear()
            # 目录 cid 磁盘缓存：账号重建（reload/重启）后仍可复用，冷启动免逐级列目录
            self._dir_store = _DirCidStore()
            for conf in self.config.get("accounts_115") or []:
                name = str(conf.get("name") or "").strip()
                if name:
                    self._accounts[name] = PlayAccount115(name, conf, dir_store=self._dir_store)
            for conf in self.config.get("accounts_123") or []:
                name = str(conf.get("name") or "").strip()
                if name:
                    self._accounts[name] = PlayAccount123(name, conf)
            for conf in self.config.get("accounts_guangya") or []:
                name = str(conf.get("name") or "").strip()
                if name:
                    self._accounts[name] = PlayAccountGuangya(name, conf)
        if self.config.get("enabled"):
            self.start_servers()
        self.ensure_scheduler()

    def status(self) -> dict:
        with self._lock:
            servers = []
            for conf in self.config.get("emby_servers") or []:
                port = int(conf.get("proxy_port") or 0)
                servers.append({
                    "name": conf.get("name") or "",
                    "proxy_port": port,
                    "mounted_path": f"/playproxy/{conf.get('name') or ''}",
                    "switch": bool(conf.get("switch")),
                    "running": port in self._servers,
                })
            accounts = []
            # 取第一个启用的入口 host/api_key，用于并发统计（查 Emby Sessions）
            stats_server = next(
                (c for c in (self.config.get("emby_servers") or [])
                 if c.get("switch") and c.get("host") and c.get("api_key")), None)
            concurrency = self._account_concurrency(stats_server)
            remote_ips = self._account_active_remote_ips(stats_server)
            for a in self._accounts.values():
                s = a.status()
                s["active_plays"] = concurrency.get(a.name, 0)
                s["active_remote_ips"] = len(remote_ips.get(a.name, ()))
                accounts.append(s)
            return {
                "enabled": bool(self.config.get("enabled")),
                "servers": servers,
                "accounts": accounts,
                "url_cache": self._url_cache.stats(),
                "play_copies": self.registry.all(),
            }

    def get_server_conf(self, name: str):
        for conf in self.config.get("emby_servers") or []:
            if str(conf.get("name") or "") == str(name or ""):
                return conf
        return None

    # ---------- 异地 302 策略辅助 ----------
    def _is_remote_client_ip(self, client_ip: str) -> bool:
        """判断请求是否来自外网异地公网 IP（非内网/回环/本地白名单）。"""
        cfg = getattr(self, "config", None) or {}
        extra_cidrs = str(cfg.get("remote_local_cidrs") or "")
        return not _is_local_or_whitelisted_ip(client_ip, extra_cidrs=extra_cidrs)

    def _get_remote_max_ips_per_account(self) -> int:
        cfg = getattr(self, "config", None) or {}
        try:
            return max(0, int(cfg.get("remote_max_ips_per_account") or 0))
        except (TypeError, ValueError):
            return 0

    def _is_remote_primary_fallback_blocked(self) -> bool:
        cfg = getattr(self, "config", None) or {}
        if "remote_block_primary_fallback" not in cfg:
            return bool(DEFAULT_PLAYBACK_PROXY_CONFIG.get("remote_block_primary_fallback", True))
        return bool(cfg.get("remote_block_primary_fallback"))

    def _is_remote_city_affinity_enabled(self) -> bool:
        cfg = getattr(self, "config", None) or {}
        if "remote_city_affinity" not in cfg:
            return bool(DEFAULT_PLAYBACK_PROXY_CONFIG.get("remote_city_affinity", False))
        return bool(cfg.get("remote_city_affinity"))

    def _record_ip_sticky(self, client_ip: str, account_name: str):
        norm_ip = _normalize_client_ip(client_ip)
        if not norm_ip or not account_name or not self._is_remote_client_ip(norm_ip):
            return
        acct = getattr(self, "_accounts", {}).get(str(account_name))
        if acct is not None and getattr(acct, "cloud", "115") != "115":
            return
        sticky = getattr(self, "_ip_account_sticky", None)
        if sticky is not None:
            sticky.set(norm_ip, str(account_name), _IP_STICKY_TTL)
        if self._is_remote_city_affinity_enabled():
            city = get_cached_ip_city(norm_ip, warmup=True)
            city_sticky = getattr(self, "_city_account_sticky", None)
            if city and city_sticky is not None:
                city_sticky.set(city, str(account_name), _IP_STICKY_TTL)

    def _get_ip_sticky(self, client_ip: str) -> str:
        norm_ip = _normalize_client_ip(client_ip)
        if not norm_ip:
            return ""
        sticky = getattr(self, "_ip_account_sticky", None)
        if sticky is None:
            return ""
        return str(sticky.get(norm_ip) or "")

    def _get_city_sticky(self, city: str) -> str:
        if not city:
            return ""
        sticky = getattr(self, "_city_account_sticky", None)
        if sticky is None:
            return ""
        return str(sticky.get(city) or "")

    def _accounts_sticky_to_other_cities(self, city: str) -> set:
        sticky = getattr(self, "_city_account_sticky", None)
        if sticky is None or not city:
            return set()
        return {str(acc) for c, acc in sticky.items() if c and c != city and acc}

    def _is_account_allowed_for_remote_ip(self, acct, client_ip: str) -> bool:
        """校验账号级外网地域白名单（Fail-Closed）。

        - 账号未配置 allowed_regions：直接放行（0ms，不查归属地）；
        - 内网 / 本地白名单 IP：直接放行（0ms）；
        - 外网公网 IP：优先读 24h 内存缓存，冷启动未命中时同步快查一次，不匹配或查询失败一律拒绝。
        """
        if acct is None:
            return False
        tokens = getattr(acct, "_allowed_region_tokens", None)
        if tokens is None:
            tokens = _parse_allowed_regions(getattr(acct, "allowed_regions", ""))
        if not tokens:
            return True
        norm_ip = _normalize_client_ip(client_ip)
        if not norm_ip or not self._is_remote_client_ip(norm_ip):
            return True
        raw_region = get_ip_region_sync(norm_ip)
        allowed = _region_matches_allowed(raw_region, tokens)
        if not allowed:
            logger.info(
                "[PlayProxy] 账号 %s 地域白名单(%s)拦截异地 IP %s（归属地: %s）",
                getattr(acct, "name", "?"),
                getattr(acct, "allowed_regions", ",".join(tokens)),
                norm_ip,
                raw_region or "未知",
            )
        return allowed

    def _account_active_remote_ips(self, server_conf: dict = None) -> dict:
        """返回各 115 账号当前活跃的异地公网 IP 集合：{account_name: set(ip)}。"""
        # 先借 _account_concurrency 清理过期与已停播会话
        if getattr(self, "_active_plays_lock", None) is None or getattr(self, "_active_plays", None) is None:
            return {}
        try:
            self._account_concurrency(server_conf)
        except Exception:
            pass
        result: dict = {}
        with self._active_plays_lock:
            for rec in self._active_plays.values():
                acc = rec.get("account") or ""
                ip = _normalize_client_ip(rec.get("ip") or "")
                if not acc or not ip:
                    continue
                if self._is_remote_client_ip(ip):
                    result.setdefault(acc, set()).add(ip)
        return result

    def _order_115_candidates_for_remote_ip(self, candidates, client_ip: str, server_conf: dict = None,
                                            counts: dict = None, preserve_order_on_tie: bool = False,
                                            strict_priority_order: bool = False):
        """按异地防风控策略筛选并排序候选 115 账号。

        规则：
        1. 跳过不可用与处于风控冷却期的账号；
        2. 若配置了 remote_max_ips_per_account > 0，且该账号当前异地 IP 已达上限（且不含当前 IP），则跳过；
        3. 排序优先级：当前 IP 粘性匹配 > 当前活跃异地 IP 数最少 > 当前并发数最少 > 原序/随机。
        """
        norm_ip = _normalize_client_ip(client_ip)
        remote_ip_map = self._account_active_remote_ips(server_conf)
        max_ips = self._get_remote_max_ips_per_account()
        sticky_acc = self._get_ip_sticky(norm_ip)
        city_affinity = self._is_remote_city_affinity_enabled()
        client_city = get_cached_ip_city(norm_ip, warmup=True) if city_affinity else ""
        city_sticky_acc = self._get_city_sticky(client_city) if client_city else ""
        other_city_sticky_accts = self._accounts_sticky_to_other_cities(client_city) if client_city else set()
        scored = []
        for idx, acct in enumerate(candidates):
            if not getattr(acct, "available", False):
                continue
            if callable(getattr(acct, "is_risk_cooled_down", None)) and acct.is_risk_cooled_down():
                logger.info(
                    "[PlayProxy] %s 处于账号级风控熔断期（剩余 %.0fs），跳过分配（client_ip=%s）",
                    acct.name, acct.risk_cooldown_remaining(), norm_ip or "-",
                )
                continue
            if not self._is_account_allowed_for_remote_ip(acct, norm_ip):
                continue
            acct_ips = remote_ip_map.get(acct.name, set())
            already_on = bool(norm_ip and norm_ip in acct_ips)
            if max_ips > 0 and not already_on and len(acct_ips) >= max_ips:
                logger.info(
                    "[PlayProxy] 账号 %s 当前异地 IP 数 %d >= 上限 %d，跳过（client_ip=%s）",
                    acct.name, len(acct_ips), max_ips, norm_ip or "-",
                )
                continue
            if strict_priority_order:
                scored.append((idx, acct))
                continue
            ip_count = len(acct_ips)
            play_count = (counts or {}).get(acct.name, 0)
            tie = idx if preserve_order_on_tie else random.random()
            if client_city:
                acct_cities = {get_cached_ip_city(ip, warmup=True) for ip in acct_ips}
                same_city_active = client_city in acct_cities
                other_cities_count = len({c for c in acct_cities if c and c != client_city})
                other_sticky_penalty = 1 if acct.name in other_city_sticky_accts else 0
                if already_on or (sticky_acc and sticky_acc == acct.name):
                    tier = 0
                elif (same_city_active and other_cities_count == 0) or (
                    city_sticky_acc and city_sticky_acc == acct.name and ip_count == 0
                ):
                    tier = 1
                elif ip_count == 0:
                    tier = 2
                elif same_city_active:
                    tier = 3
                else:
                    tier = 4
                scored.append(((tier, other_cities_count, other_sticky_penalty, ip_count, play_count, tie), acct))
            else:
                sticky_rank = 0 if (already_on or (sticky_acc and sticky_acc == acct.name)) else 1
                scored.append(((sticky_rank, ip_count, play_count, tie), acct))
        scored.sort(key=lambda item: item[0])
        return [acct for _, acct in scored]

    # ---------- 解析主流程 ----------
    def resolve_play_url(self, server_conf: dict, item_id: str, user_agent: str = "",
                         meta: dict = None, media_source_id: str = "", client_ip: str = ""):
        """根据 Emby item id 解析出最终播放 URL；失败返回 None（调用方应回退反代）。

        user_agent: 播放器 UA，115 CDN 直链签名与 UA 绑定，必须用播放器自己的 UA 生成。
        meta: 可选字典，命中时回填 {"account": 实际出链账号名/来源描述}，用于访问记录展示。
        media_source_id: Emby 播放请求里的 MediaSourceId（多版本选择），空则取默认源。
        client_ip: 客户端来源 IP，用于 115 直链 IP 级缓存隔离与异地防风控策略。
        """
        host = str(server_conf.get("host") or "").rstrip("/")
        norm_ip = _normalize_client_ip(client_ip)
        inflight_lock = getattr(self, "_inflight_lock", None)
        inflight_map = getattr(self, "_inflight_resolves", None)
        extra_kwargs = {"client_ip": norm_ip} if norm_ip else {}
        if inflight_lock is None or inflight_map is None:
            return self._resolve_play_url_uncached_flight(
                server_conf, item_id, user_agent=user_agent, meta=meta,
                media_source_id=media_source_id, **extra_kwargs,
            )

        # flight_key 纳入 client_ip：不同外网 IP 并发点播同一影片时不共享同一条 115 签名直链
        flight_key = (host, str(item_id), str(media_source_id or ""), str(user_agent or ""), norm_ip)
        leader = False
        with inflight_lock:
            flight = inflight_map.get(flight_key)
            if flight is None:
                flight = {"event": threading.Event(), "url": None, "account": "", "remote_blocked": False}
                inflight_map[flight_key] = flight
                leader = True
        if not leader:
            flight["event"].wait(timeout=30)
            if meta is not None:
                if flight.get("account"):
                    meta["account"] = flight["account"]
                if flight.get("remote_blocked"):
                    meta["remote_blocked"] = True
            return flight.get("url")

        local_meta = {}
        try:
            url = self._resolve_play_url_uncached_flight(
                server_conf, item_id, user_agent=user_agent, meta=local_meta,
                media_source_id=media_source_id, **extra_kwargs,
            )
            flight["url"] = url
            flight["account"] = str(local_meta.get("account") or "")
            flight["remote_blocked"] = bool(local_meta.get("remote_blocked"))
            if meta is not None and local_meta:
                meta.update(local_meta)
            return url
        finally:
            flight["event"].set()
            with inflight_lock:
                if inflight_map.get(flight_key) is flight:
                    inflight_map.pop(flight_key, None)

    def _resolve_play_url_uncached_flight(self, server_conf: dict, item_id: str, user_agent: str = "",
                                          meta: dict = None, media_source_id: str = "", client_ip: str = ""):
        server_name = server_conf.get("name") or "?"
        host = str(server_conf.get("host") or "").rstrip("/")
        api_key = str(server_conf.get("api_key") or "")
        if not host or not api_key:
            logger.info("[PlayProxy] 入口「%s」缺 host/api_key，放弃拦截 item=%s", server_name, item_id)
            return None

        cache_key = f"item:{host}:{item_id}:{media_source_id}"
        media_path = self._item_path_cache.get(cache_key)
        if media_path is None:
            media_path = EmbyClient(host, api_key).item_path(item_id, media_source_id)
            if media_path:
                self._item_path_cache.set(cache_key, media_path, 600)
        if not media_path:
            logger.info("[PlayProxy] 入口「%s」Emby 未取到 item 路径 item=%s，放弃拦截", server_name, item_id)
            return None
        media_path = str(media_path).replace("\\", "/")
        logger.debug("[PlayProxy] 入口「%s」item=%s 路径: %s", server_name, item_id, media_path)

        # strm 内容本身就是 URL（如 AList 直链）：直接 302，无需映射
        if media_path.lower().startswith(("http://", "https://")):
            logger.info("[PlayProxy] 入口「%s」item=%s 为 URL 型 strm，直接 302: %s", server_name, item_id, media_path)
            if meta is not None:
                meta["account"] = "strm直链"
            return media_path

        rules = parse_filepath_mapping(server_conf.get("filepath_mapping") or "")
        for prefix, src_names, play_names, thresholds, http_base, relay in rules:
            if not media_path.startswith(prefix):
                continue
            remainder = media_path[len(prefix):]
            if http_base is not None:
                if relay:
                    continue  # relay 规则走 resolve_play_relay（服务端代拉流）
                url = http_base + quote(remainder)
                logger.debug("[PlayProxy] 入口「%s」命中 HTTP 映射 %s -> %s", server_name, prefix, url)
                # 服务端代拉 302：HEAD 上游拿到最终 CDN 直链再给播放器（Redia 同款，填内网地址也能外网看）
                if meta is not None:
                    meta["account"] = "HTTP映射"
                return self._resolve_http_redirect(url, user_agent)
            if not src_names:
                continue
            if thresholds:
                logger.debug("[PlayProxy] 入口「%s」命中优先级链 %s => %s，相对路径: %s",
                             server_name, prefix,
                             " > ".join(f"{n}@{t}" if t is not None else n for n, t in zip(src_names, thresholds)),
                             remainder)
            else:
                logger.debug("[PlayProxy] 入口「%s」命中映射 %s => %s%s，相对路径: %s",
                             server_name, prefix, ",".join(src_names),
                             f" >> {','.join(play_names)}" if play_names else "", remainder)
            url = self._resolve_account_url(src_names, play_names, remainder, user_agent, meta,
                                            thresholds=thresholds, server_conf=server_conf,
                                            client_ip=client_ip)
            if url:
                return url
            logger.info("[PlayProxy] 入口「%s」映射命中但解析直链失败，回退反代: %s", server_name, media_path)
            return None
        logger.debug("[PlayProxy] 入口「%s」路径未命中任何映射，透传: %s", server_name, media_path)
        return None

    def resolve_play_local_file(self, server_conf: dict, item_id: str, media_source_id: str = ""):
        """本地回源兜底：映射命中且文件在挂载路径真实存在时返回本地路径（流式播放）。"""
        host = str(server_conf.get("host") or "").rstrip("/")
        api_key = str(server_conf.get("api_key") or "")
        if not host or not api_key:
            return None
        cache_key = f"item:{host}:{item_id}:{media_source_id}"
        media_path = self._item_path_cache.get(cache_key)
        if media_path is None:
            media_path = EmbyClient(host, api_key).item_path(item_id, media_source_id)
            if media_path:
                self._item_path_cache.set(cache_key, media_path, 600)
        media_path = str(media_path or "").replace("\\", "/")
        if not media_path or media_path.lower().startswith(("http://", "https://")):
            return None
        for prefix, _src, _play, _thr, http_base, _relay in parse_filepath_mapping(server_conf.get("filepath_mapping") or ""):
            if http_base is None and media_path.startswith(prefix) and os.path.isfile(media_path):
                return media_path
        return None

    def resolve_play_relay(self, server_conf: dict, item_id: str, media_source_id: str = ""):
        """relay 规则：返回服务端代拉的上游 URL（内网 AList 等），无命中返回 None。"""
        host = str(server_conf.get("host") or "").rstrip("/")
        api_key = str(server_conf.get("api_key") or "")
        if not host or not api_key:
            return None
        cache_key = f"item:{host}:{item_id}:{media_source_id}"
        media_path = self._item_path_cache.get(cache_key)
        if media_path is None:
            media_path = EmbyClient(host, api_key).item_path(item_id, media_source_id)
            if media_path:
                self._item_path_cache.set(cache_key, media_path, 600)
        media_path = str(media_path or "").replace("\\", "/")
        if not media_path or media_path.lower().startswith(("http://", "https://")):
            return None
        for prefix, _src, _play, _thr, http_base, relay in parse_filepath_mapping(server_conf.get("filepath_mapping") or ""):
            if http_base is not None and relay and media_path.startswith(prefix):
                url = http_base + quote(media_path[len(prefix):])
                logger.info("[PlayProxy] relay 代拉流: %s -> %s", media_path, url)
                return url
        return None

    def _resolve_http_redirect(self, url: str, user_agent: str = ""):
        """服务端代拉 302（Redia 同款）：HEAD 上游 HTTP 映射地址，拿到最终直链后 302 给播放器。

        适用场景：映射填内网 AList 地址（如 http://192.168.1.10:5244/d/光鸭云盘/），
        播放器够不着内网地址，由本服务代拉一次拿到 CDN 最终直链（guangyacdn.com 等），
        播放器直连 CDN，既不暴露内网源、又不占本服务带宽。
        失败时回退返回原 url（保持直接 302 行为，内网场景仍可用）。
        """
        cache_key = f"redir:{url}"
        cached = self._url_cache.get(cache_key)
        if cached:
            return cached
        final = url
        try:
            r = _http_head(
                url,
                headers={"User-Agent": user_agent or _DEFAULT_UA},
                allow_redirects=True,
                timeout=20,
            )
            if r.url and r.url != url:
                final = r.url
        except Exception as exc:
            logger.warning("[PlayProxy] 代拉 302 失败 %s: %s，回退直接 302", url, exc)
            return url
        ttl = int(self.config.get("url_cache_expire") or 1800)
        self._url_cache.set(cache_key, final, ttl)
        if final != url:
            logger.info("[PlayProxy] 代拉 302: %s -> %s", url, final)
        return final

    def _resolve_account_url(self, src_name, play_name, rel_path: str, user_agent: str = "",
                             meta: dict = None, thresholds=None, server_conf: dict = None,
                             client_ip: str = ""):
        """按账号类型分发：123 走开放平台出链，115 走原逻辑。

        src_name / play_name 可为单个账号名或账号名列表（多号随机打乱尝试）。
        thresholds 非空时表示优先级链（按序 + 并发阈值路由，不随机）。
        """
        src_list = _as_list(src_name)
        play_list = _as_list(play_name)

        # 123 / 光鸭源优先逐个尝试（均不支持跨号秒传）
        rnd_src = [n for n in src_list if n]
        if not thresholds:
            random.shuffle(rnd_src)
        has_115 = False
        for name in rnd_src:
            acct = self._accounts.get(name)
            if acct is None:
                # 映射引用了没配置的账号名（常见：笔误，如账号叫「光鸭」映射写「光鸭云盘」）
                logger.warning("[PlayProxy] 映射引用了未配置的账号: %s（已配置: %s）",
                               name, "、".join(self._accounts) or "无")
                continue
            if getattr(acct, "cloud", "115") == "123":
                if play_list:
                    logger.warning("[PlayProxy] 123 账号不支持跨号秒传，忽略播放账号 %s", ",".join(play_list))
                url = self._resolve_123_url(acct, rel_path, user_agent)
                if url:
                    if meta is not None:
                        meta["account"] = f"{acct.name}(123)"
                    return url
                continue
            if getattr(acct, "cloud", "115") == "guangya":
                if play_list:
                    logger.warning("[PlayProxy] 光鸭账号不支持跨号秒传，忽略播放账号 %s", ",".join(play_list))
                url = self._try_guangya_fallback_115(acct, rel_path, user_agent, meta, client_ip=client_ip)
                if url:
                    return url
                # 限速判定缓存：命中直接跳过该账号，避免反复探测拖慢起播
                if self._guangya_slow_marked(acct.name):
                    logger.info("[PlayProxy] 光鸭账号 %s 处于限速缓存期，跳过", acct.name)
                    continue
                url, from_cache, cache_key = self._resolve_guangya_url(acct, rel_path, user_agent)
                if url:
                    # 缓存命中的链接此前已通过探测；新生成的链接探测一次
                    if from_cache or self._guangya_speed_ok(url, user_agent, acct.name):
                        if meta is not None:
                            meta["account"] = f"{acct.name}(光鸭)"
                        return url
                    # 探测不达标：驱逐该链接缓存，按映射顺序尝试下一个光鸭账号（镜像小号接管）
                    if cache_key:
                        self._url_cache.delete(cache_key)
                    logger.info("[PlayProxy] 光鸭账号 %s 限速，切换下一账号重试: %s", acct.name, rel_path)
                continue
            has_115 = True
        if not has_115:
            # 全是 123/光鸭源且都失败了：不再落入 115 逻辑刷「无可用 115 源账号」噪音
            return None
        return self._resolve_115_url(src_list, play_list, rel_path, user_agent, meta,
                                     thresholds=thresholds, server_conf=server_conf,
                                     client_ip=client_ip)

    def _resolve_123_url(self, account: "PlayAccount123", rel_path: str, user_agent: str = ""):
        if not account.available:
            logger.warning("[PlayProxy] 123 账号不可用: %s（%s）", account.name, account._init_error or "未配置账密")
            return None
        meta = account.locate_file(rel_path)
        if not meta:
            return None
        cache_key = f"url123:{account.name}:{meta['file_id']}"
        url = self._url_cache.get(cache_key)
        if url:
            logger.debug("[PlayProxy] 123 直链缓存命中: %s / %s", account.name, meta["name"])
            return url
        url = account.get_download_url(meta["file_id"], user_agent=user_agent)
        if url:
            ttl = int(self.config.get("url_cache_expire") or 1800)
            self._url_cache.set(cache_key, url, ttl)
            logger.info("[PlayProxy] 出链成功: 账号=%s(123) 文件=%s 缓存 %ds", account.name, meta["name"], ttl)
        return url

    def _try_guangya_fallback_115(self, gy_account, rel_path: str, user_agent: str,
                                  meta: dict = None, client_ip: str = ""):
        """光鸭限速应急劫持：先用配置的 115 账号按同相对路径模糊定位出 115 直链。

        配置 playback_proxy.guangya_fallback_115_account（115 账号名）非空时启用。
        115 未命中/不可用返回 None，调用方继续走光鸭原链路兜底（限速但可播）。
        """
        fb_name = str(self.config.get("guangya_fallback_115_account") or "").strip()
        if not fb_name:
            return None
        acct = self._accounts.get(fb_name)
        if acct is None or getattr(acct, "cloud", "115") != "115":
            logger.warning("[PlayProxy] 光鸭劫持配置的回退账号不存在或非 115: %s", fb_name)
            return None
        if not acct.available:
            logger.warning("[PlayProxy] 光鸭劫持 115 账号不可用: %s", fb_name)
            return None
        if not self._is_account_allowed_for_remote_ip(acct, client_ip):
            return None
        fmeta = acct.locate_file_fuzzy(rel_path)
        if not fmeta:
            logger.info("[PlayProxy] 光鸭劫持115未命中，回退光鸭原链路: %s", rel_path)
            return None
        pickcode = fmeta.get("pickcode")
        if not pickcode:
            logger.warning("[PlayProxy] 光鸭劫持命中但缺 pickcode: %s", fmeta.get("name"))
            return None
        norm_ip = _normalize_client_ip(client_ip)
        cache_key = f"url:{acct.name}:{pickcode}:{user_agent}:{norm_ip}" if norm_ip else f"url:{acct.name}:{pickcode}:{user_agent}"
        url = self._url_cache.get(cache_key)
        if not url:
            url = acct.get_download_url(pickcode, user_agent=user_agent)
            if url:
                ttl = int(self.config.get("url_cache_expire") or 1800)
                self._url_cache.set(cache_key, url, ttl)
        if url:
            logger.info("[PlayProxy] 光鸭劫持115出链: 账号=%s 文件=%s（%s 限速绕行）",
                        acct.name, fmeta["name"], gy_account.name)
            if meta is not None:
                meta["account"] = f"{acct.name}(115劫持)"
        return url

    def _resolve_guangya_url(self, account: "PlayAccountGuangya", rel_path: str, user_agent: str = ""):
        """返回 (url, from_cache, cache_key)。缓存命中的链接此前已通过限速探测，直接采信。"""
        if not account.available:
            logger.warning("[PlayProxy] 光鸭账号不可用: %s（%s）", account.name,
                           account._init_error or "未配置光鸭 Token")
            return None, False, None
        meta = account.locate_file(rel_path)
        if not meta:
            return None, False, None
        cache_key = f"urlgy:{account.name}:{meta['file_id']}"
        url = self._url_cache.get(cache_key)
        if url:
            logger.debug("[PlayProxy] 光鸭直链缓存命中: %s / %s", account.name, meta["name"])
            return url, True, cache_key
        url = account.get_download_url(meta["file_id"], user_agent=user_agent)
        if url:
            ttl = int(self.config.get("url_cache_expire") or 1800)
            self._url_cache.set(cache_key, url, ttl)
            logger.info("[PlayProxy] 出链成功: 账号=%s(光鸭) 文件=%s 缓存 %ds", account.name, meta["name"], ttl)
        return url, False, cache_key

    def _guangya_slow_marked(self, name: str) -> bool:
        return bool(self._url_cache.get(f"gyslow:{name}"))

    def _mark_guangya_slow(self, name: str, kbps, measured: str = ""):
        ttl = int(self.config.get("guangya_slow_cache_seconds") or 300)
        self._url_cache.set(f"gyslow:{name}", True, ttl)
        logger.warning("[PlayProxy] 光鸭账号 %s 判定限速（%s），%ds 内跳过", name, measured or "探测失败", ttl)

    def _probe_guangya_speed(self, url: str, user_agent: str = ""):
        """下载链接首段实测速度，返回 KB/s（浮点）；异常返回 None。

        只拉前 probe_bytes 字节即中断，代价约一次小文件下载。
        """
        try:
            probe_bytes = max(64 * 1024, int(self.config.get("guangya_speed_probe_bytes") or 524288))
            timeout = max(3, int(self.config.get("guangya_speed_probe_timeout") or 15))
        except (TypeError, ValueError):
            probe_bytes, timeout = 524288, 15
        headers = {"Range": f"bytes=0-{probe_bytes - 1}"}
        if user_agent:
            headers["User-Agent"] = user_agent
        try:
            start = time.monotonic()
            with requests.get(url, headers=headers, stream=True, timeout=timeout,
                              proxies={"http": None, "https": None}) as resp:
                if resp.status_code not in (200, 206):
                    logger.warning("[PlayProxy] 光鸭限速探测 HTTP %s", resp.status_code)
                    return None
                got = 0
                for chunk in resp.iter_content(64 * 1024):
                    if not chunk:
                        continue
                    got += len(chunk)
                    if got >= probe_bytes or time.monotonic() - start > timeout:
                        break
            elapsed = time.monotonic() - start
            if got <= 0 or elapsed <= 0:
                return None
            kbps = got / 1024.0 / elapsed
            return round(kbps, 1)
        except Exception as exc:
            logger.warning("[PlayProxy] 光鸭限速探测异常: %s", exc)
            return None

    def _guangya_speed_ok(self, url: str, user_agent: str, name: str):
        """限速探测判定。探测开关关闭时直接通过；探测异常按通过处理（不误杀）。"""
        if not self.config.get("guangya_speed_probe_enabled"):
            return True
        kbps = self._probe_guangya_speed(url, user_agent)
        if kbps is None:
            logger.warning("[PlayProxy] 光鸭账号 %s 限速探测无结果，按通过处理", name)
            return True
        try:
            min_kbps = float(self.config.get("guangya_speed_probe_min_kbps") or 1024)
        except (TypeError, ValueError):
            min_kbps = 1024.0
        if kbps < min_kbps:
            self._mark_guangya_slow(name, kbps, measured=f"实测 {kbps:.0f} KB/s < 阈值 {min_kbps:.0f} KB/s")
            return False
        logger.info("[PlayProxy] 光鸭账号 %s 限速探测通过: %.0f KB/s", name, kbps)
        return True

    def _resolve_115_url(self, src_name, play_name, rel_path: str, user_agent: str = "",
                         out_meta: dict = None, thresholds=None, server_conf: dict = None,
                         client_ip: str = ""):
        src_list = _as_list(src_name)
        play_list = _as_list(play_name)

        # 只保留 115 账号（123 已在上层 dispatch 处理）
        src_candidates = []
        for name in src_list:
            if not name:
                continue
            acct = self._accounts.get(name)
            if acct is not None and getattr(acct, "cloud", "115") == "115":
                src_candidates.append(acct)

        if thresholds:
            # 优先级链：按序 + 并发阈值（异地 IP 叠加粘性与均衡），不随机
            return self._resolve_priority_select(
                src_candidates, thresholds, rel_path, user_agent, out_meta,
                server_conf=server_conf, client_ip=client_ip,
            )

        random.shuffle(src_candidates)
        if not src_candidates:
            logger.warning("[PlayProxy] 无可用 115 源账号: %s", src_list)
            return None

        play_candidates = []
        for name in play_list:
            if not name:
                continue
            p = self._accounts.get(name)
            if p is not None and getattr(p, "cloud", "115") == "115":
                play_candidates.append(p)
        random.shuffle(play_candidates)

        if not play_candidates:
            # 直出 / 随机选择（多源、无播放账号）：随机挑一个出链，缺文件自动秒传副本兜底
            return self._resolve_random_select(
                src_candidates, rel_path, user_agent, out_meta,
                client_ip=client_ip, server_conf=server_conf,
            )

        is_remote = self._is_remote_client_ip(client_ip)
        allow_src_fallback = not (is_remote and self._is_remote_primary_fallback_blocked())
        if is_remote:
            counts = self._account_concurrency(server_conf)
            ordered_plays = self._order_115_candidates_for_remote_ip(
                play_candidates, client_ip, server_conf=server_conf, counts=counts,
            )
        else:
            ordered_plays = list(play_candidates)

        for src in src_candidates:
            if not src.available:
                logger.warning("[PlayProxy] 源账号不可用: %s", src.name)
                continue
            meta = src.locate_file(rel_path)
            if not meta:
                logger.warning("[PlayProxy] %s 中未找到文件: %s", src.name, rel_path)
                continue
            url = self._emit_115_url(
                src, ordered_plays, meta, rel_path, user_agent, out_meta,
                client_ip=client_ip, allow_src_fallback=allow_src_fallback,
                require_play_account=True,
            )
            if url:
                return url
            if out_meta is not None and out_meta.get("remote_blocked"):
                return None
        return None

    def _resolve_random_select(self, candidates, rel_path: str, user_agent: str, out_meta,
                               client_ip: str = "", server_conf: dict = None):
        """随机选择（`=> 主号,小号` 等）：随机挑一个账号出链；缺文件时从有文件的账号秒传副本兜底。

        candidates 已随机打乱。单账号退化为普通直出（不秒传兜底）。
        异地公网 IP 在多号场景下优先遵循同 IP 粘性与最少异地 IP 均衡。
        """
        if not candidates:
            return None
        if len(candidates) == 1:
            src = candidates[0]
            if not src.available:
                logger.warning("[PlayProxy] 源账号不可用: %s", src.name)
                return None
            if not self._is_account_allowed_for_remote_ip(src, client_ip):
                if out_meta is not None:
                    out_meta["remote_blocked"] = True
                return None
            meta = src.locate_file(rel_path)
            if not meta:
                logger.warning("[PlayProxy] %s 中未找到文件: %s", src.name, rel_path)
                return None
            return self._emit_115_url(src, [], meta, rel_path, user_agent, out_meta, client_ip=client_ip)

        # 找一个有文件的账号作为秒传源
        holder = holder_meta = None
        for src in candidates:
            if not src.available:
                continue
            meta = src.locate_file(rel_path)
            if meta:
                holder, holder_meta = src, meta
                break
        if holder is None:
            logger.warning("[PlayProxy] 所有账号均未找到文件: %s", rel_path)
            return None

        is_remote = self._is_remote_client_ip(client_ip)
        if is_remote:
            counts = self._account_concurrency(server_conf)
            ordered = self._order_115_candidates_for_remote_ip(
                candidates, client_ip, server_conf=server_conf, counts=counts,
            )
            if not ordered:
                logger.warning("[PlayProxy] 异地 IP %s 所有候选 115 账号均被地域白名单/IP上限/熔断拦截: %s",
                               _normalize_client_ip(client_ip), rel_path)
                if out_meta is not None:
                    out_meta["remote_blocked"] = True
                return None
        else:
            ordered = [c for c in candidates if c.available]

        # 逐个尝试可用账号出链（缺文件则秒传兜底）
        for src in ordered:
            if not src.available:
                continue
            if src is holder:
                url = self._emit_115_url(holder, [], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)
                if url:
                    return url
                continue
            meta = src.locate_file(rel_path)
            if meta:
                url = self._emit_115_url(src, [], meta, rel_path, user_agent, out_meta, client_ip=client_ip)
                if url:
                    return url
                continue
            # 该账号缺文件：从 holder 秒传副本后再出链
            logger.info("[PlayProxy] 随机选择秒传兜底: %s 缺文件，从 %s 秒传副本", src.name, holder.name)
            url = self._emit_115_url(holder, [src], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)
            if url:
                return url
        if not self._is_account_allowed_for_remote_ip(holder, client_ip):
            if out_meta is not None:
                out_meta["remote_blocked"] = True
            return None
        return self._emit_115_url(holder, [], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)

    def _resolve_priority_select(self, candidates, thresholds, rel_path: str, user_agent: str,
                                 out_meta, server_conf: dict = None, client_ip: str = ""):
        """优先级链（`=> 小号@5 > 大号@5 > 主号`）：按序选账号，并发超阈值跳过，缺文件秒传兜底。

        candidates / thresholds 平行有序（不随机）。并发数来自代理登记 + Emby Sessions 过滤。
        异地公网 IP 时，前排带阈值的小号按「同 IP 粘性 > 最少异地 IP > 并发最少 > 原序」调度，
        且在开启「异地禁止回退主号」时，小号全部满载/熔断/秒传失败不再回退尾部无阈值主号。
        """
        if not candidates:
            return None

        counts = self._account_concurrency(server_conf)

        # 找一个有文件的账号作为秒传源
        holder = holder_meta = None
        for src in candidates:
            if not src.available:
                continue
            meta = src.locate_file(rel_path)
            if meta:
                holder, holder_meta = src, meta
                break
        if holder is None:
            logger.warning("[PlayProxy] 所有账号均未找到文件: %s", rel_path)
            return None

        frontline_pairs = [(src, thr) for src, thr in zip(candidates, thresholds) if thr is not None]
        fallback_tier = [src for src, thr in zip(candidates, thresholds) if thr is None]
        is_remote = self._is_remote_client_ip(client_ip)
        block_primary = bool(is_remote and frontline_pairs and self._is_remote_primary_fallback_blocked())

        eligible_frontline = []
        for src, thr in frontline_pairs:
            if not src.available:
                continue
            if callable(getattr(src, "is_risk_cooled_down", None)) and src.is_risk_cooled_down():
                logger.info(
                    "[PlayProxy] 账号 %s 处于风控熔断期（剩余 %.0fs），跳过",
                    src.name, src.risk_cooldown_remaining(),
                )
                continue
            cur = counts.get(src.name, 0)
            if cur >= thr:
                logger.info("[PlayProxy] 账号 %s 并发 %d >= %d，跳过", src.name, cur, thr)
                continue
            eligible_frontline.append(src)

        if is_remote and eligible_frontline:
            ordered_frontline = self._order_115_candidates_for_remote_ip(
                eligible_frontline, client_ip, server_conf=server_conf,
                counts=counts, preserve_order_on_tie=True, strict_priority_order=True,
            )
        else:
            ordered_frontline = eligible_frontline

        # 优先尝试前排播放小号（秒传失败时先切下一小号，不立即回退主号）
        for src in ordered_frontline:
            if src is holder:
                url = self._emit_115_url(holder, [], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)
                if url:
                    return url
                continue
            meta = src.locate_file(rel_path)
            if meta:
                url = self._emit_115_url(src, [], meta, rel_path, user_agent, out_meta, client_ip=client_ip)
                if url:
                    return url
                continue
            logger.info("[PlayProxy] 优先级链秒传兜底: %s 缺文件，从 %s 秒传副本", src.name, holder.name)
            url = self._emit_115_url(
                holder, [src], holder_meta, rel_path, user_agent, out_meta,
                client_ip=client_ip, allow_src_fallback=False, require_play_account=True,
            )
            if url:
                return url
            if out_meta is not None:
                out_meta.pop("remote_blocked", None)

        if block_primary:
            logger.warning(
                "[PlayProxy] 异地 IP %s 所有播放小号均满载/熔断/秒传失败，已禁止回退主号 302: %s",
                _normalize_client_ip(client_ip), rel_path,
            )
            if out_meta is not None:
                out_meta["remote_blocked"] = True
            return None

        # 内网/白名单或允许回退主号：尝试尾部无阈值兜底账号
        for src in fallback_tier:
            if not src.available:
                continue
            if is_remote and not self._is_account_allowed_for_remote_ip(src, client_ip):
                continue
            if src is holder:
                url = self._emit_115_url(holder, [], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)
                if url:
                    return url
                continue
            meta = src.locate_file(rel_path)
            if meta:
                url = self._emit_115_url(src, [], meta, rel_path, user_agent, out_meta, client_ip=client_ip)
                if url:
                    return url
                continue
            logger.info("[PlayProxy] 优先级链秒传兜底: %s 缺文件，从 %s 秒传副本", src.name, holder.name)
            url = self._emit_115_url(holder, [src], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)
            if url:
                return url
        # 全部超阈值且允许兜底：走有文件的账号（仍受地域白名单硬保护）
        if is_remote and not self._is_account_allowed_for_remote_ip(holder, client_ip):
            if out_meta is not None:
                out_meta["remote_blocked"] = True
            return None
        return self._emit_115_url(holder, [], holder_meta, rel_path, user_agent, out_meta, client_ip=client_ip)

    # ---------- 后台异步执行器 ----------
    def _run_async(self, fn, *args, **kwargs):
        """把非关键路径操作丢后台线程，不阻塞当前请求（如 302 起播）。

        后台执行器缺失（如测试直接 __new__ 构造、未走 __init__）或队列异常时，
        同步兜底执行，保证功能不丢。
        """
        q = getattr(self, "_bg_queue", None)
        if q is None:
            try:
                fn(*args, **kwargs)
            except Exception:
                logger.debug("[PlayProxy] 后台任务同步兜底失败", exc_info=True)
            return
        try:
            q.put((fn, args, kwargs))
        except Exception:
            try:
                fn(*args, **kwargs)
            except Exception:
                logger.debug("[PlayProxy] 后台任务同步兜底失败", exc_info=True)

    def _bg_worker(self):
        """后台单线程消费者：串行执行访问记录落盘、活跃登记落盘等非关键任务。"""
        while True:
            item = self._bg_queue.get()
            if item is None:
                break
            fn, args, kwargs = item
            try:
                fn(*args, **kwargs)
            except Exception:
                logger.debug("[PlayProxy] 后台任务执行异常", exc_info=True)

    def _flush_bg(self, timeout: float = 2.0):
        """关停前尽量消费完后台队列（超时放弃，避免卡关停）。"""
        try:
            self._bg_queue.put(None)
            self._bg_thread.join(timeout)
        except Exception:
            pass

    def _schedule_active_plays_save(self):
        """活跃登记落盘节流：1s 内多次登记只落盘一次，且放后台线程执行。

        无节流状态（测试直接 __new__ 构造）时直接同步落盘。
        """
        lock = getattr(self, "_active_plays_save_lock", None)
        if lock is None:
            self._save_active_plays()
            return
        now = time.monotonic()
        with lock:
            if now - self._last_active_plays_save < _ACTIVE_PLAYS_SAVE_INTERVAL:
                return
            self._last_active_plays_save = now
        self._run_async(self._save_active_plays)

    # ---------- 并发统计（账号并发阈值路由） ----------
    def register_active_play(self, device_id: str, item_id: str, account: str,
                             server_name: str, client_ip: str = ""):
        """登记一次出链：记录该设备/该 item 当前由哪个账号出链，用于并发计数与异地 IP 统计。

        只登记 115 账号（123 / HTTP 映射 / strm 直链不参与 115 并发路由）。
        内存更新同步（并发计数立即生效）；落盘节流 + 后台执行，不阻塞 302 起播。
        """
        if not item_id or not account:
            return
        acct = self._accounts.get(str(account))
        if acct is None or getattr(acct, "cloud", "115") != "115":
            return
        norm_ip = _normalize_client_ip(client_ip)
        key = (str(device_id or ""), str(item_id))
        rec = {"account": str(account), "server": str(server_name), "ts": time.time()}
        if norm_ip:
            rec["ip"] = norm_ip
        with self._active_plays_lock:
            self._active_plays[key] = rec
        if norm_ip:
            self._record_ip_sticky(norm_ip, str(account))
        self._schedule_active_plays_save()

    def _save_active_plays(self):
        """活跃播放登记落盘（快照，键序列化为 "device|item"）。"""
        try:
            with self._active_plays_lock:
                snapshot = {f"{d}|{i}": rec for (d, i), rec in self._active_plays.items()}
            os.makedirs(os.path.dirname(self._active_plays_file) or ".", exist_ok=True)
            with open(self._active_plays_file, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False)
        except Exception as exc:
            logger.debug("[PlayProxy] 保存活跃播放登记失败: %s", exc)

    def _load_active_plays(self):
        """启动时恢复活跃播放登记（跳过过期条目）。"""
        try:
            if not os.path.isfile(self._active_plays_file):
                return
            with open(self._active_plays_file, encoding="utf-8") as f:
                data = json.load(f) or {}
            now = time.time()
            for k, rec in data.items():
                if not isinstance(rec, dict) or rec.get("ts", 0) < now - _ACTIVE_PLAY_TTL:
                    continue
                d, _, i = str(k).partition("|")
                if d and i:
                    self._active_plays[(d, i)] = rec
        except Exception as exc:
            logger.debug("[PlayProxy] 加载活跃播放登记失败: %s", exc)

    def _get_emby_sessions(self, host: str, api_key: str):
        """拉 Emby /Sessions（10s 缓存）；成功返回 list（可能空），失败返回 None。"""
        if not host or not api_key:
            return None
        host = host.rstrip("/")
        ent = self._sessions_cache.get(host)
        now = time.time()
        if ent and now - ent.get("ts", 0) < _EMBY_SESSIONS_TTL:
            return ent.get("sessions")
        sessions = None
        try:
            resp = _http_get(f"{host}/emby/Sessions", params={"api_key": api_key}, timeout=6)
            if resp.status_code == 200:
                sessions = resp.json() or []
        except Exception as exc:
            logger.debug("[PlayProxy] 拉 Emby Sessions 失败: %s", exc)
        self._sessions_cache[host] = {"ts": now, "sessions": sessions}
        return sessions

    # 会话最后活动时间超过该值视为僵死（客户端被杀/电视关机没停播，Emby 会话会残留）
    _PLAYING_SESSION_STALE_SECONDS = 2 * 3600

    @staticmethod
    def _parse_emby_dt(value: str):
        """解析 Emby 的 ISO 时间（7 位小数的 UTC，如 2026-10-30T01:20:33.0000000Z）。"""
        from datetime import datetime, timezone
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            if raw.endswith("Z"):
                raw = raw[:-1] + "+00:00"
            # fromisoformat 最多接受 6 位小数，截掉第 7 位
            raw = re.sub(r"(\.\d{6})\d+", r"\1", raw)
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return None

    def playing_sessions(self) -> list:
        """Emby 当前正在播放的会话 [{item_id, user}]，用于访问记录「播放中」标记。

        过滤僵死会话：LastActivityDate 超过 2h 未动的会话不算在播
        （客户端被强杀/关机后 Emby 会话会长期残留，会把昨天看同一部片的历史记录误标「播放中」）。
        """
        srv = next((c for c in (self.config.get("emby_servers") or [])
                    if c.get("switch") and c.get("host") and c.get("api_key")), None)
        if not srv:
            return []
        sessions = self._get_emby_sessions(str(srv.get("host") or ""), str(srv.get("api_key") or ""))
        out = []
        if not sessions:
            return out
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for s in sessions:
            npi = s.get("NowPlayingItem") or {}
            item_id = str(npi.get("Id") or "")
            if not item_id:
                continue
            last = self._parse_emby_dt(s.get("LastActivityDate") or "")
            if last is not None and (now - last).total_seconds() > self._PLAYING_SESSION_STALE_SECONDS:
                continue
            out.append({"item_id": item_id, "user": str(s.get("UserName") or "")})
        return out

    def playing_item_ids(self) -> set:
        """当前正在播放的 item id 集合（含僵死会话过滤）。"""
        return {p["item_id"] for p in self.playing_sessions()}

    def _account_concurrency(self, server_conf: dict = None) -> dict:
        """统计各 115 账号当前活跃播放数（精确：代理登记出链 + Emby Sessions 过滤已停播会话）。

        返回 {账号名: 活跃数}。Emby 会话拉取失败时保守不清登记（返回当前计数近似）。
        匹配规则：优先 (device, item) 精确匹配（device 忽略大小写）；device 缺失/不一致时
        降级按 item 匹配（该 item 仍有任意会话在播即算活跃）。
        """
        host = api_key = ""
        if server_conf:
            host = str(server_conf.get("host") or "")
            api_key = str(server_conf.get("api_key") or "")
        sessions = self._get_emby_sessions(host, api_key)
        active_keys = None
        playing_items = None
        if sessions is not None:
            active_keys = set()
            for s in sessions:
                npi = s.get("NowPlayingItem") or {}
                if not npi.get("Id"):
                    continue
                active_keys.add((str(s.get("DeviceId") or "").lower(), str(npi.get("Id"))))
            playing_items = {it for (_d, it) in active_keys}

        dirty = False
        with self._active_plays_lock:
            if not self._active_plays:
                return {}
            now = time.time()
            stale = now - _ACTIVE_PLAY_TTL
            counts = {}
            for key, rec in list(self._active_plays.items()):
                if rec.get("ts", 0) < stale:
                    self._active_plays.pop(key, None)
                    dirty = True
                    continue
                if active_keys is not None:
                    exact = (key[0].lower(), key[1]) in active_keys
                    if not exact and key[1] not in playing_items:
                        # 会话已停播，移除
                        self._active_plays.pop(key, None)
                        dirty = True
                        continue
                acc = rec.get("account") or ""
                if acc:
                    counts[acc] = counts.get(acc, 0) + 1
        if dirty:
            self._schedule_active_plays_save()
        return counts

    def _emit_115_url(self, src, play_candidates, meta, rel_path: str, user_agent: str, out_meta,
                      client_ip: str = "", allow_src_fallback: bool = True,
                      require_play_account: bool = False):
        """由 src 定位到的文件出直链；若配置了播放账号则逐个秒传副本，成功即用副本出链。

        client_ip: 非空时纳入 115 直链缓存 key，防止不同地区客户端共用同一条签名直链。
        allow_src_fallback: False 时若播放小号全部不可用/秒传失败，禁止回退 src 主号出 302。
        require_play_account: True 表示原本配置了播放小号（即便候选在入口被过滤为空也不可回退主号）。
        """
        pickcode = meta.get("pickcode")
        account_for_url = src
        used_play_account = False
        norm_ip = _normalize_client_ip(client_ip)
        # 负缓存：测试用 __new__ 构造时无此字段，缺失则跳过冷却（等价旧行为）
        fail_cache = getattr(self, "_transfer_fail_cache", None)

        for play in play_candidates:
            if play is src or not play.available:
                continue
            if norm_ip and not self._is_account_allowed_for_remote_ip(play, norm_ip):
                continue
            if callable(getattr(play, "is_risk_cooled_down", None)) and play.is_risk_cooled_down():
                logger.info(
                    "[PlayProxy] %s 处于账号级风控熔断期（剩余 %.0fs），跳过秒传并优先回退其他账号: %s",
                    play.name, play.risk_cooldown_remaining(), rel_path,
                )
                continue
            fail_key = (play.name, rel_path.lower())
            if fail_cache is not None and fail_cache.get(fail_key):
                logger.info("[PlayProxy] %s 秒传冷却中，跳过（上次失败，%.0fs 内跳过重试）: %s",
                            play.name, _TRANSFER_FAIL_COOLDOWN_SECONDS, rel_path)
                continue
            # 跨号秒传播放：把资源秒传到播放账号
            logger.info("[PlayProxy] 跨号秒传播放: %s -> %s，文件 %s（%.1fMB）",
                        src.name, play.name, meta["name"], meta.get("size", 0) / 1024 / 1024)
            play_cid = play.ensure_play_copy_cid()
            if not play_cid:
                logger.warning("[PlayProxy] %s 播放目录不可用，尝试下一个播放账号", play.name)
                if fail_cache is not None:
                    fail_cache.set(fail_key, True, _TRANSFER_FAIL_COOLDOWN_SECONDS)
                continue
            copied = self._second_transfer_with_timeout(play, src, meta, play_cid)
            if copied:
                if fail_cache is not None:
                    fail_cache.delete(fail_key)
                pickcode = copied["pickcode"]
                account_for_url = play
                used_play_account = True
                copy_fid = str(copied.get("file_id") or "") or _pickcode_to_file_id(pickcode)
                if copy_fid:
                    self.registry.add(play.name, copy_fid, copied.get("name") or meta["name"])
                if copied.get("reused"):
                    logger.info("[PlayProxy] %s 播放目录已有副本，直接复用: %s", play.name, meta["name"])
                else:
                    logger.info("[PlayProxy] 秒传成功: %s 已复制到 %s 播放目录", meta["name"], play.name)
                break
            logger.warning("[PlayProxy] 跨号秒传失败 %s，尝试下一个播放账号", play.name)
            if fail_cache is not None:
                fail_cache.set(fail_key, True, _TRANSFER_FAIL_COOLDOWN_SECONDS)

        if (play_candidates or require_play_account) and not used_play_account and not allow_src_fallback:
            logger.warning(
                "[PlayProxy] 异地 IP %s 播放小号均不可用/秒传失败，已禁止回退主号 %s 302: %s",
                norm_ip or "-", src.name, rel_path,
            )
            if out_meta is not None:
                out_meta["remote_blocked"] = True
            return None

        if norm_ip and not self._is_account_allowed_for_remote_ip(account_for_url, norm_ip):
            if out_meta is not None:
                out_meta["remote_blocked"] = True
            return None

        if not pickcode:
            logger.warning("[PlayProxy] %s 文件缺少 pickcode，无法出直链: %s", src.name, rel_path)
            return None
        cache_key = (
            f"url:{account_for_url.name}:{pickcode}:{user_agent}:{norm_ip}"
            if norm_ip
            else f"url:{account_for_url.name}:{pickcode}:{user_agent}"
        )
        url = self._url_cache.get(cache_key)
        if url:
            logger.debug("[PlayProxy] 直链缓存命中: %s / %s", account_for_url.name, meta["name"])
            if out_meta is not None:
                out_meta["account"] = account_for_url.name
                self._schedule_next_episode_prewarm(
                    src, play_candidates, rel_path, user_agent,
                    client_ip=norm_ip, allow_src_fallback=allow_src_fallback,
                    require_play_account=require_play_account,
                )
            if norm_ip:
                self._record_ip_sticky(norm_ip, account_for_url.name)
            return url
        url = account_for_url.get_download_url(pickcode, user_agent=user_agent)
        if url:
            ttl = int(self.config.get("url_cache_expire") or 1800)
            self._url_cache.set(cache_key, url, ttl)
            logger.info("[PlayProxy] 出链成功: 账号=%s 文件=%s 缓存 %ds", account_for_url.name, meta["name"], ttl)
            if out_meta is not None:
                out_meta["account"] = account_for_url.name
            if norm_ip:
                self._record_ip_sticky(norm_ip, account_for_url.name)
        if url and out_meta is not None:
            # 仅在真实播放路径（out_meta 非 None）触发下一集后台预热，预热自身传 out_meta=None 防止级联
            self._schedule_next_episode_prewarm(
                src, play_candidates, rel_path, user_agent,
                client_ip=norm_ip, allow_src_fallback=allow_src_fallback,
                require_play_account=require_play_account,
            )
        return url

    @staticmethod
    def _parse_episode_marker(filename: str):
        """从文件名提取 (季号或None, 集号)，无法识别返回 None。"""
        base = os.path.splitext(filename or "")[0]
        if not base:
            return None
        m = re.search(r"[Ss](\d{1,2})[Ee](\d{1,4})(?!\d)", base)
        if m:
            return (int(m.group(1)), int(m.group(2)))
        m = re.search(r"(?<![A-Za-z0-9])[Ee][Pp]?(\d{1,4})(?!\d)", base)
        if m:
            return (None, int(m.group(1)))
        m = re.search(r"第\s*(\d{1,4})\s*[集话話]", base)
        if m:
            return (None, int(m.group(1)))
        return None

    @classmethod
    def _find_next_episode_filename(cls, current_name: str, sibling_names: list):
        """在同目录视频文件名列表中找当前集的下一集（ep+1，同季优先）。"""
        cur = cls._parse_episode_marker(current_name)
        if not cur or not sibling_names:
            return None
        cur_season, cur_ep = cur
        target_ep = cur_ep + 1
        cur_l = (current_name or "").lower()
        fallback = None
        for cand in sibling_names:
            if not cand or cand.lower() == cur_l:
                continue
            parsed = cls._parse_episode_marker(cand)
            if not parsed:
                continue
            cand_season, cand_ep = parsed
            if cand_ep != target_ep:
                continue
            if cur_season is not None and cand_season is not None:
                if cand_season == cur_season:
                    return cand
                continue
            if fallback is None:
                fallback = cand
        return fallback

    def _schedule_next_episode_prewarm(self, src, play_candidates, rel_path: str, user_agent: str,
                                       client_ip: str = "", allow_src_fallback: bool = True,
                                       require_play_account: bool = False):
        """播放 S01E01 返回 302 后，经延迟与频控护栏后后台异步预热同目录下一集。"""
        cfg = getattr(self, "config", None) or {}
        if not cfg.get("prewarm_next_episode", _PREWARM_NEXT_EPISODE_DEFAULT):
            return
        if not rel_path or not getattr(src, "available", False):
            return
        # 账号处于风控冷却期时暂停预热，避免雪上加霜
        if callable(getattr(src, "is_risk_cooled_down", None)) and src.is_risk_cooled_down():
            return
        play_snapshot = [
            p for p in (play_candidates or [])
            if not (callable(getattr(p, "is_risk_cooled_down", None)) and p.is_risk_cooled_down())
        ]
        if play_candidates and not play_snapshot:
            return
        dir_videos_cache = getattr(src, "_dir_videos_cache", None)
        if dir_videos_cache is None:
            return
        parts = rel_path.strip("/").split("/")
        if not parts:
            return
        parent = "/".join(parts[:-1])
        parent_l = parent.lower()
        siblings = dir_videos_cache.get(parent_l)
        if not siblings or len(siblings) < 2:
            return
        next_name = self._find_next_episode_filename(parts[-1], siblings)
        if not next_name:
            return
        next_rel_path = f"{parent}/{next_name}" if parent else next_name
        norm_ip = _normalize_client_ip(client_ip)
        prewarm_cache = getattr(self, "_prewarm_cache", None)
        prewarm_key = (
            src.name,
            tuple(p.name for p in play_snapshot),
            next_rel_path.lower(),
            user_agent or "",
            norm_ip,
        )
        if prewarm_cache is not None:
            if prewarm_cache.get(prewarm_key):
                return
        # 每账号每分钟预热限流，防止快速划集/试播放大 115 API 请求
        rate_lock = getattr(self, "_prewarm_rate_lock", None)
        rate_map = getattr(self, "_prewarm_timestamps", None)
        if rate_lock is not None and rate_map is not None:
            now_m = time.monotonic()
            with rate_lock:
                recent = [t for t in (rate_map.get(src.name) or []) if now_m - t < 60.0]
                if len(recent) >= _PREWARM_MAX_PER_ACCOUNT_PER_MIN:
                    logger.debug("[PlayProxy] %s 下一集预热触发每分钟限频（%d/min），跳过: %s",
                                 src.name, _PREWARM_MAX_PER_ACCOUNT_PER_MIN, next_name)
                    return
                recent.append(now_m)
                rate_map[src.name] = recent
        if prewarm_cache is not None:
            prewarm_cache.set(prewarm_key, True, _PREWARM_TTL_SECONDS)

        raw_delay = cfg.get("prewarm_delay_seconds", _PREWARM_DELAY_SECONDS)
        try:
            delay = max(0.0, float(raw_delay))
        except (TypeError, ValueError):
            delay = _PREWARM_DELAY_SECONDS
        if delay <= 0:
            self._run_async(
                self._prewarm_next_episode_worker, src, play_snapshot, next_rel_path, user_agent,
                norm_ip, allow_src_fallback, require_play_account,
            )
        else:
            def _fire():
                stop_ev = getattr(self, "_stop_event", None)
                if stop_ev is not None and stop_ev.is_set():
                    return
                self._run_async(
                    self._prewarm_next_episode_worker, src, play_snapshot, next_rel_path, user_agent,
                    norm_ip, allow_src_fallback, require_play_account,
                )
            timer = threading.Timer(delay, _fire)
            timer.daemon = True
            timer.name = "play-proxy-prewarm-timer"
            timer.start()

    def _prewarm_next_episode_worker(self, src, play_candidates, next_rel_path: str, user_agent: str,
                                     client_ip: str = "", allow_src_fallback: bool = True,
                                     require_play_account: bool = False):
        stop_ev = getattr(self, "_stop_event", None)
        if stop_ev is not None and stop_ev.is_set():
            return
        if callable(getattr(src, "is_risk_cooled_down", None)) and src.is_risk_cooled_down():
            return
        healthy_plays = [
            p for p in (play_candidates or [])
            if not (callable(getattr(p, "is_risk_cooled_down", None)) and p.is_risk_cooled_down())
        ]
        if play_candidates and not healthy_plays:
            return
        try:
            next_meta = src.locate_file(next_rel_path)
            if not next_meta:
                return
            url = self._emit_115_url(
                src, healthy_plays, next_meta, next_rel_path, user_agent, None,
                client_ip=client_ip, allow_src_fallback=allow_src_fallback,
                require_play_account=require_play_account,
            )
            if url:
                logger.info("[PlayProxy] 下一集后台预热完成: %s -> %s", src.name, next_meta.get("name"))
        except Exception as exc:
            logger.debug("[PlayProxy] 下一集后台预热跳过(%s): %s", next_rel_path, exc)

    def _check_client_burst(self, actor_key: str, item_id: str, server_name: str = "") -> bool:
        """检测单 IP/单用户 5 分钟内高频请求大量不同影片，仅写风控告警日志，不拦截正常观影。"""
        actor = str(actor_key or "").strip()
        item = str(item_id or "").strip()
        if not actor or not item:
            return False
        lock = getattr(self, "_client_burst_lock", None)
        store = getattr(self, "_client_cold_items", None)
        warned = getattr(self, "_client_burst_warned", None)
        if lock is None or store is None or warned is None:
            return False
        now = time.monotonic()
        with lock:
            entries = [(ts, it) for ts, it in (store.get(actor) or []) if now - ts <= _CLIENT_BURST_WINDOW_SECONDS]
            entries.append((now, item))
            # 防止单客户端异常刷爆内存
            if len(entries) > 500:
                entries = entries[-500:]
            store[actor] = entries
            unique_items = {it for _, it in entries}
            if len(unique_items) < _CLIENT_BURST_WARN_ITEMS:
                return False
            last_warn = warned.get(actor)
            if last_warn is not None and (now - float(last_warn)) < _CLIENT_BURST_WINDOW_SECONDS:
                return False
            warned[actor] = now
            count_unique = len(unique_items)
        logger.warning(
            "[PlayProxy][风控告警] 客户端 %s 在 %ds 内请求了 %d 部不同影片（入口=%s），疑似异常刷流或账号共享",
            actor, _CLIENT_BURST_WINDOW_SECONDS, count_unique, server_name or "-",
        )
        return True

    def _second_transfer_with_timeout(self, play, src, meta, play_cid):
        """带总超时预算的跨号秒传：超时未返回即放弃、交由上层回退主号直链。

        115 秒传偶发限流/风控时表现为「拖慢但不报错」（upload_init / sign_check 二次校验的
        Range 读源文件等环节慢而不超时），单次 API 超时（30s）兜不住整体时长，导致首播被卡数分钟。
        这里用后台线程执行秒传并 join 一个较短的预算：预算内返回则正常用副本出链；超时则主线程
        立即返回 None（回退主号直链起播），后台线程继续跑完秒传，副本落盘供下次复用（幂等无害）。
        """
        result = {}
        done = threading.Event()

        def _run():
            try:
                result["copied"] = play.second_transfer_from(src, meta, play_cid)
            except Exception as exc:
                logger.warning("[PlayProxy] 秒传异常: %s -> %s（%s）", src.name, play.name, exc)
                result["copied"] = None
            finally:
                done.set()

        t = threading.Thread(target=_run, name="second-transfer", daemon=True)
        t.start()
        if not done.wait(timeout=_SECOND_TRANSFER_TIMEOUT_SECONDS):
            logger.warning(
                "[PlayProxy] 秒传超时（>%ds）未返回，回退主号直链: %s -> %s，文件 %s",
                _SECOND_TRANSFER_TIMEOUT_SECONDS, src.name, play.name, meta.get("name"),
            )
            if callable(getattr(play, "mark_risk_event", None)):
                play.mark_risk_event(f"跨号秒传超时(>{_SECOND_TRANSFER_TIMEOUT_SECONDS}s)", severe=False)
            return None
        return result.get("copied")

    # ---------- 代理端口 ----------
    def start_servers(self):
        for conf in self.config.get("emby_servers") or []:
            if not conf.get("switch"):
                continue
            port = int(conf.get("proxy_port") or 0)
            if not port or port in self._servers:
                continue
            manager = self

            class Handler(_EmbyProxyRequestHandler):
                proxy_manager = manager
                server_conf = conf

            try:
                httpd = _PlayProxyHTTPServer(("0.0.0.0", port), Handler)
            except OSError as exc:
                logger.error("[PlayProxy] 端口 %s 启动失败: %s", port, exc)
                continue
            thread = threading.Thread(target=httpd.serve_forever, name=f"play-proxy-{port}", daemon=True)
            thread.start()
            self._servers[port] = (httpd, thread)
            logger.info("[PlayProxy] Emby 入口「%s」代理已启动: 0.0.0.0:%s -> %s",
                        conf.get("name") or port, port, conf.get("host"))

    def stop_servers(self):
        for port, (httpd, thread) in list(self._servers.items()):
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
        self._servers.clear()

    # ---------- 副本定时清理 ----------
    def ensure_scheduler(self):
        if self._scheduler_thread and self._scheduler_thread.is_alive():
            return
        self._stop_event.clear()
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, name="play-proxy-cleaner", daemon=True)
        self._scheduler_thread.start()

    def _scheduler_loop(self):
        while not self._stop_event.wait(30):
            now = time.localtime()
            today = time.strftime("%Y-%m-%d", now)
            for name, account in list(self._accounts.items()):
                # 仅 115 账号具备 auto_delete 等清理属性；123/光鸭等账号跳过
                if not getattr(account, "auto_delete", False) or not account.available:
                    continue
                if (now.tm_hour, now.tm_min) < (account.auto_delete_hour, account.auto_delete_minute):
                    continue
                if self._last_clean_mark.get(name) == today:
                    continue
                self._last_clean_mark[name] = today
                try:
                    self.clean_play_copies(account, include_recent=False, scan_dir=True)
                except Exception as exc:
                    logger.warning("[PlayProxy] 清理 %s 播放副本失败: %s", name, exc)

    def clean_play_copies(self, account: PlayAccount115, include_recent: bool = True, scan_dir: bool = True) -> dict:
        """清理指定 115 账号的播放副本：合并登记表 + 专用副本目录实际扫描，确保无历史孤儿残留。

        include_recent=False（定时清理用）：跳过近 15 分钟内刚秒传落盘的文件，避免影响刚起播用户。
        include_recent=True（手动清理用）：立即全量清空副本目录与登记表。
        """
        records = self.registry.take_account_records(account.name)
        now_ts = time.time()
        protect_sec = 0 if include_recent else max(0, int(_CLEAN_RECENT_PROTECT_SECONDS))

        to_delete = []
        seen_ids = set()
        skipped_recent = 0

        # 1) 登记表记录
        for r in records:
            fid = str(r.get("file_id") or "").strip()
            if not fid or fid == "0" or fid in seen_ids:
                continue
            if protect_sec > 0:
                added_ts = _parse_item_mtime_epoch(r.get("added_at"))
                if added_ts > 0 and (now_ts - added_ts) < protect_sec:
                    skipped_recent += 1
                    self.registry.add(account.name, fid, r.get("name") or "")
                    seen_ids.add(fid)
                    continue
            seen_ids.add(fid)
            to_delete.append({"file_id": fid, "name": r.get("name") or ""})

        # 2) 兜底扫描专用播放副本目录（清理历史漏登/超时后台秒传残留）
        dir_scanned = 0
        if scan_dir and callable(getattr(account, "list_play_copy_items", None)):
            try:
                dir_items = account.list_play_copy_items() or []
            except Exception as exc:
                logger.warning("[PlayProxy] 扫描 %s 播放目录异常（仅清理已登记记录）: %s", account.name, exc)
                dir_items = []
            dir_scanned = len(dir_items)
            for item in dir_items:
                fid = str(item.get("file_id") or "").strip()
                if not fid or fid == "0" or fid in seen_ids:
                    continue
                if protect_sec > 0:
                    mtime_ts = _parse_item_mtime_epoch(item.get("mtime"))
                    if mtime_ts > 0 and (now_ts - mtime_ts) < protect_sec:
                        skipped_recent += 1
                        self.registry.add(account.name, fid, item.get("name") or "")
                        seen_ids.add(fid)
                        continue
                seen_ids.add(fid)
                to_delete.append({"file_id": fid, "name": item.get("name") or ""})

        dir_label = getattr(account, "play_copy_dir", "") or "RediaPlay"
        if not to_delete:
            if dir_scanned or skipped_recent:
                logger.info(
                    "[PlayProxy] 清理检查 %s 播放目录(%s)：无待删副本（目录文件 %d，跳过近期保护 %d）",
                    account.name, dir_label, dir_scanned, skipped_recent,
                )
            return {"deleted": 0, "skipped_recent": skipped_recent, "dir": dir_label}

        deleted = 0
        if account.client:
            batch_size = max(1, int(_CLEAN_BATCH_SIZE))
            sleep_sec = max(0.0, float(_CLEAN_BATCH_SLEEP_SECONDS))
            total_batches = (len(to_delete) + batch_size - 1) // batch_size
            for batch_idx in range(total_batches):
                batch = to_delete[batch_idx * batch_size : (batch_idx + 1) * batch_size]
                batch_ids = [r["file_id"] for r in batch]
                resp = account.client.delete_items(batch_ids)
                if resp.get("success"):
                    deleted += len(batch_ids)
                    copy_cache = getattr(account, "_play_copy_cache", None)
                    if copy_cache is not None:
                        copy_cache.clear()
                else:
                    # 删失败：把本批及剩余未处理批次重新登记回去，避免丢失清理记录
                    for r in to_delete[batch_idx * batch_size:]:
                        self.registry.add(account.name, r.get("file_id") or "", r.get("name") or "")
                    logger.warning("[PlayProxy] 删除 %s 播放副本失败（第 %d/%d 批）: %s",
                                   account.name, batch_idx + 1, total_batches, resp.get("message"))
                    break
                if batch_idx + 1 < total_batches and sleep_sec > 0:
                    stop_ev = getattr(self, "_stop_event", None)
                    if stop_ev is not None:
                        if stop_ev.wait(timeout=sleep_sec):
                            for r in to_delete[(batch_idx + 1) * batch_size:]:
                                self.registry.add(account.name, r.get("file_id") or "", r.get("name") or "")
                            break
                    else:
                        time.sleep(sleep_sec)
            if deleted:
                logger.info(
                    "[PlayProxy] 已分批清理 %s 播放目录(%s)的 %d 个副本（共 %d 批，跳过近期保护 %d）",
                    account.name, dir_label, deleted, total_batches, skipped_recent,
                )
        return {"deleted": deleted, "skipped_recent": skipped_recent, "dir": dir_label}

    def shutdown(self):
        self._stop_event.set()
        self.stop_servers()
        # 关停前补一次活跃登记落盘（兜底节流吞掉的最后一次），并尽量消费后台队列
        try:
            self._save_active_plays()
        except Exception as exc:
            logger.warning("[PlayProxy] 关停前保存活跃播放登记失败: %s", exc)
        self._flush_bg()


_EMBY_IMAGE_PATH_RE = re.compile(r"/(?:emby/)?(?:items|users|genres|studios|persons|artists|musicgenres)/[^/]+/images/", re.IGNORECASE)
_IMAGE_CACHE_TAGGED_VALUE = "public, max-age=604800, immutable"
_IMAGE_CACHE_UNTAGGED_VALUE = "public, max-age=3600"


def _apply_emby_image_cache_headers(method: str, full_path: str, status_code: int, out_headers: list) -> list:
    """为 Emby 海报/图片响应补充明确的 max-age，避免移动端跨网反复发 304 校验导致空白慢加载。

    - 带 tag= 内容哈希的图片天然不可变：补 public, max-age=604800, immutable（7 天），换图时 tag 变化自动刷新。
    - 不带 tag= 的图片：补 public, max-age=3600（1 小时），翻页复用同时不影响换图。
    - 若上游已明确带 max-age / no-store / no-cache / private，则尊重原响应头不覆盖。
    """
    if (method or "").upper() not in ("GET", "HEAD") or int(status_code or 0) != 200:
        return out_headers
    path_only, _, query_str = str(full_path or "").partition("?")
    if not _EMBY_IMAGE_PATH_RE.search(path_only):
        return out_headers

    existing_cc = ""
    for k, v in out_headers:
        if k.lower() == "cache-control":
            existing_cc = str(v or "")
            break
    cc_low = existing_cc.lower()
    if any(tok in cc_low for tok in ("max-age", "no-store", "no-cache", "private")):
        return out_headers

    has_tag = False
    if query_str:
        from urllib.parse import parse_qs as _parse_qs
        qs = _parse_qs(query_str, keep_blank_values=False)
        has_tag = bool(qs.get("tag") or qs.get("Tag"))

    target_cc = _IMAGE_CACHE_TAGGED_VALUE if has_tag else _IMAGE_CACHE_UNTAGGED_VALUE
    updated = []
    replaced = False
    for k, v in out_headers:
        if k.lower() == "cache-control":
            updated.append(("Cache-Control", target_cc))
            replaced = True
        else:
            updated.append((k, v))
    if not replaced:
        updated.append(("Cache-Control", target_cc))
    return updated


def _rewrite_location(location: str, upstream_host: str, public_base: str) -> str:
    """把上游 Emby 返回的 Location 重写到外部可见地址。

    - 绝对地址指向上游 host → 换成 public_base + 原路径
    - 相对地址（/开头）→ 拼上 public_base（子路径挂载模式下保住 /playproxy/<入口> 前缀）
    """
    if not location:
        return location
    if upstream_host and location.startswith(upstream_host):
        rest = location[len(upstream_host):]
        return (public_base or "") + rest
    if location.startswith("/"):
        return (public_base or "") + location
    return location


_MIME_BY_EXT = {
    ".mkv": "video/x-matroska", ".mp4": "video/mp4", ".m2ts": "video/mp2t",
    ".ts": "video/mp2t", ".avi": "video/x-msvideo", ".mov": "video/quicktime",
    ".wmv": "video/x-ms-wmv", ".flv": "video/x-flv", ".rmvb": "application/vnd.rn-realmedia-vbr",
    ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".wav": "audio/x-wav",
}


def _stream_file_result(path: str, range_header: str = "", head_only: bool = False):
    """构造本地文件流式响应（支持 Range，播放器可拖进度条）。"""
    size = os.path.getsize(path)
    start, end = 0, size - 1
    status = 200
    if range_header:
        m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                elif start < size:
                    end = size - 1
            else:
                # bytes=-N 后缀范围
                length = int(m.group(2))
                start = max(0, size - length)
                end = size - 1
            if start > end or start >= size:
                return {"type": "stream_file", "status": 416, "headers": [("Content-Range", f"bytes */{size}")], "path": None}
            status = 206
    ext = os.path.splitext(path)[1].lower()
    headers = [
        ("Content-Type", _MIME_BY_EXT.get(ext, "application/octet-stream")),
        ("Accept-Ranges", "bytes"),
        ("Content-Length", str(end - start + 1)),
    ]
    if status == 206:
        headers.append(("Content-Range", f"bytes {start}-{end}/{size}"))
    return {"type": "stream_file", "status": status, "headers": headers,
            "path": path, "start": start, "end": end, "head_only": head_only}


def handle_emby_request(manager: "PlayProxyManager", server_conf: dict, method: str,
                        full_path: str, headers, body=None, head_only: bool = False,
                        public_base: str = "", client_ip: str = ""):
    """拦截/反代核心（端口代理与 Flask 挂载路由共用）。

    public_base: 外部访问该入口的完整前缀（如 https://example.com/playproxy/emby），
    用于重写上游返回的 Location；端口代理模式下可传 ""。
    client_ip: 客户端来源 IP（可选），用于访问记录。

    Returns:
        {"type": "redirect", "url": ...} 命中播放路径且解析出直链
        {"type": "proxy", "status": int, "headers": [(k, v)...], "response": requests.Response}
        {"type": "error", "status": int, "message": str}
    """
    if server_conf.get("token"):
        # 注意：函数内局部 import 会把 parse_qs 变成函数级局部变量，导致后文解析
        # MediaSourceId 时抛 UnboundLocalError（已被此坑过一次），必须复用模块级导入
        query = parse_qs(urlsplit(full_path).query)
        if (query.get("token") or [""])[0] != str(server_conf["token"]):
            return {"type": "error", "status": 403, "message": "invalid token"}

    path = urlsplit(full_path).path
    match = _PLAY_PATH_RE.match(path)

    _resolve_meta: dict = {}  # resolve_play_url 回填的出链账号等附加信息

    def _record_access(action: str, account: str = ""):
        """记录一次播放访问（谁/哪个入口/放了什么/怎么出的流/走哪个账号）。"""
        try:
            token = _extract_emby_token(full_path, headers)
            ua = ""
            try:
                ua = headers.get("User-Agent") or headers.get("user-agent") or ""
            except AttributeError:
                ua = dict(headers).get("User-Agent", "")
            host = str(server_conf.get("host") or "").rstrip("/")
            item_id = match.group("item") if match else ""
            admin_key = str(server_conf.get("api_key") or "")
            device_id = _extract_emby_device_id(full_path, headers)
            user = _resolve_emby_user_name(host, token) if token else ""
            if not user:
                # 兜底：按正在播放的 item / 设备 ID 从 Emby 会话反推用户
                user = _resolve_user_by_session(host, admin_key, item_id, device_id)
            if token and not user:
                logger.info("[PlayProxy] 入口「%s」令牌反查用户失败（item=%s），已尝试会话兜底",
                            server_conf.get("name"), item_id)
            item_name = _resolve_emby_item_name(host, admin_key, item_id)
            manager.access_log.record(
                str(server_conf.get("name") or ""), token, user, ua,
                client_ip, item_id, item_name, action, account)
        except Exception as exc:
            logger.debug("[PlayProxy] 访问记录失败: %s", exc)

    if match and server_conf.get("switch", True):
        try:
            ua = ""
            try:
                ua = headers.get("User-Agent") or headers.get("user-agent") or ""
            except AttributeError:
                ua = dict(headers).get("User-Agent", "")
            # 多版本选择：Emby 播放请求带 MediaSourceId 指定版本，必须透传解析，
            # 否则 item 下多个版本（如 115/光鸭）永远命中第一个源
            media_source_id = ""
            try:
                q = parse_qs(urlsplit(full_path).query)
                for k, v in q.items():
                    if k.lower() == "mediasourceid" and v:
                        media_source_id = v[0]
                        break
            except Exception:
                media_source_id = ""
            logger.info("[PlayProxy] 播放拦截: item=%s msid=%s query=%s",
                        match.group("item"), media_source_id or "-",
                        urlsplit(full_path).query[:300])
            url = manager.resolve_play_url(server_conf, match.group("item"), user_agent=ua,
                                           meta=_resolve_meta, media_source_id=media_source_id,
                                           client_ip=client_ip)
        except Exception as exc:
            logger.warning("[PlayProxy] 解析播放地址异常: %s", exc, exc_info=True)
            url = None
        if url:
            account = str(_resolve_meta.get("account") or "")
            device_id = _extract_emby_device_id(full_path, headers)
            manager.register_active_play(device_id, match.group("item"), account,
                                         str(server_conf.get("name") or ""),
                                         client_ip=client_ip)
            logger.info("[PlayProxy] 302 直链: %s %s -> %s", method, path, url)
            # 访问记录与高频异常检测均非起播关键路径，异步执行，避免阻塞 302
            manager._run_async(_record_access, "302直链", account)
            if client_ip:
                manager._run_async(manager._check_client_burst, client_ip, match.group("item"),
                                   str(server_conf.get("name") or ""))
            return {"type": "redirect", "url": url}
        if _resolve_meta.get("remote_blocked"):
            # 异地风控拦截：禁止回退主号 302，同时也不落回 Emby 反代以免挤占服务器上行带宽
            logger.warning("[PlayProxy] 异地风控拦截（不回退主号/反代）: ip=%s item=%s",
                           client_ip or "-", match.group("item"))
            manager._run_async(_record_access, "异地拦截", str(_resolve_meta.get("account") or ""))
            return {
                "type": "error",
                "status": 503,
                "message": "115 playback sub-accounts busy or cooling down; primary fallback blocked for remote IP",
            }
        # relay 代拉流：内网 HTTP 源（AList 等）由服务端拉取转发，播放器始终直连本代理
        try:
            relay_url = manager.resolve_play_relay(server_conf, match.group("item"), media_source_id)
        except Exception as exc:
            logger.warning("[PlayProxy] relay 检查异常: %s", exc)
            relay_url = None
        if relay_url:
            relay_headers = {"Range": (headers.get("Range") or "") if hasattr(headers, "get") else ""}
            relay_headers = {k: v for k, v in relay_headers.items() if v}
            manager._run_async(_record_access, "relay代拉")
            try:
                r = _http_request(method, relay_url, headers=relay_headers, stream=True,
                                  timeout=60, allow_redirects=True)
            except Exception as exc:
                logger.warning("[PlayProxy] relay 拉流失败 %s: %s", relay_url, exc)
                return {"type": "error", "status": 502, "message": f"relay upstream error: {exc}"}
            out = [(k, v) for k, v in r.headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS]
            if head_only:
                r.close()
                return {"type": "proxy", "status": r.status_code, "headers": out, "response": None}
            return {"type": "proxy", "status": r.status_code, "headers": out, "response": r}
        # 本地回源兜底：123/光鸭等无法 API 出链的云盘，文件在挂载路径时直接流式播放
        try:
            local = manager.resolve_play_local_file(server_conf, match.group("item"), media_source_id)
        except Exception as exc:
            logger.warning("[PlayProxy] 本地回源检查异常: %s", exc)
            local = None
        if local:
            logger.info("[PlayProxy] 本地回源流式播放: %s", local)
            manager._run_async(_record_access, "本地回源")
            return _stream_file_result(
                local,                 (headers.get("Range") or headers.get("range") or "") if hasattr(headers, "get") else "",
                head_only)

    if match:
        # 播放路径但未被拦截（开关关/解析失败回退），记为透传
        manager._run_async(_record_access, "透传反代")

    host = str(server_conf.get("host") or "").rstrip("/")
    if not host:
        return {"type": "error", "status": 502, "message": "upstream host not configured"}

    fwd_headers = {
        k: v for k, v in (headers.items() if hasattr(headers, "items") else headers)
        if k.lower() not in _HOP_BY_HOP_HEADERS
    }
    # Host 改为上游地址，避免 Emby 基于前置反代的内网 Host 生成错误的绝对链接
    from urllib.parse import urlsplit as _urlsplit
    fwd_headers["Host"] = _urlsplit(host).netloc
    # 强制上游不压缩：requests 流式读取会自动解压，透传 Content-Encoding/Content-Length
    # 会导致浏览器二次解压/长度不符，JS 损坏
    fwd_headers["Accept-Encoding"] = "identity"
    try:
        resp = _http_request(
            method, host + full_path,
            data=body if method in ("POST", "PUT", "PATCH") else None,
            headers=fwd_headers,
            stream=True,
            timeout=60,
            allow_redirects=False,
        )
    except Exception as exc:
        logger.warning("[PlayProxy] 反代失败 %s %s: %s", method, full_path, exc)
        return {"type": "error", "status": 502, "message": f"upstream error: {exc}"}

    out_headers = [
        (k, v) for k, v in resp.headers.items()
        if k.lower() not in _HOP_BY_HOP_HEADERS
    ]
    # 上游若仍返回压缩内容，requests 已解压，必须丢弃编码与长度头
    if any(k.lower() == "content-encoding" for k, _ in out_headers):
        out_headers = [
            (k, v) for k, v in out_headers
            if k.lower() not in ("content-encoding", "content-length")
        ]
    out_headers = [
        (k, _rewrite_location(v, host, public_base) if k.lower() == "location" else v)
        for k, v in out_headers
    ]
    out_headers = _apply_emby_image_cache_headers(method, full_path, resp.status_code, out_headers)
    if head_only:
        resp.close()
        return {"type": "proxy", "status": resp.status_code, "headers": out_headers, "response": None}
    return {"type": "proxy", "status": resp.status_code, "headers": out_headers, "response": resp}


class _PlayProxyHTTPServer(ThreadingHTTPServer):
    """高并发 Emby 代理 HTTP 服务：将默认 listen backlog 从 5 提升至 256，
    避免外网/反代（HTTP/2 多路复用）并发拉取几十张海报时触发内核 SYN 丢包与 1s/3s/7s 退避卡顿。"""

    request_queue_size = 256
    allow_reuse_address = True
    daemon_threads = True


class _EmbyProxyRequestHandler(BaseHTTPRequestHandler):
    """反代 Emby；命中播放路径时尝试 302 到网盘直链。"""

    proxy_manager: PlayProxyManager = None
    server_conf: dict = {}
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        logger.debug("[PlayProxy] " + fmt, *args)

    def _serve_stream_file(self, result):
        try:
            self.send_response(result["status"])
            for key, value in result["headers"]:
                self.send_header(key, value)
            self.end_headers()
            path = result.get("path")
            if not path or result.get("head_only"):
                return
            start = result.get("start") or 0
            end = result.get("end")
            if end is None:
                return
            with open(path, "rb") as f:
                f.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    chunk = f.read(min(_STREAM_CHUNK_SIZE, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            logger.warning("[PlayProxy] 本地回源推流失败: %s", exc)

    def do_GET(self):
        self._handle()

    def do_HEAD(self):
        self._handle(head_only=True)

    def do_POST(self):
        self._handle()

    def do_PUT(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return None
        return self.rfile.read(length)

    def _handle(self, head_only: bool = False):
        host_header = self.headers.get("Host") or ""
        public_base = f"http://{host_header}" if host_header else ""
        # 前置反代（Lucky/nginx）会带 X-Forwarded-For / X-Real-IP，优先取真实客户端 IP
        xff = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        real_ip = (self.headers.get("X-Real-IP") or "").strip()
        client_ip = xff or real_ip or (self.client_address[0] if self.client_address else "")
        result = handle_emby_request(
            self.proxy_manager, self.server_conf, self.command, self.path,
            self.headers, body=self._read_body(), head_only=head_only,
            public_base=public_base,
            client_ip=client_ip,
        )
        if result["type"] == "redirect":
            self.close_connection = True
            self.send_response(302)
            self.send_header("Location", result["url"])
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return
        if result["type"] == "stream_file":
            self._serve_stream_file(result)
            return
        if result["type"] == "error":
            self.close_connection = True
            try:
                self.send_error(result["status"], result["message"])
            except Exception:
                pass
            return

        status = int(result["status"])
        no_body = head_only or status in (204, 304) or (100 <= status < 200)
        has_length = any(k.lower() == "content-length" for k, _ in result["headers"])
        has_date = any(k.lower() == "date" for k, _ in result["headers"])

        # 避免 send_response 额外附加重复的 Server/Date 头；仅上游缺失 Date 时补发
        self.send_response_only(status)
        if not has_date:
            self.send_header("Date", self.date_time_string())
        for key, value in result["headers"]:
            self.send_header(key, value)
        # 无 Content-Length 且含响应体时必须真正关闭 TCP 连接（close_connection=True），
        # 否则前置反代（Lucky/Nginx）会苦等 EOF 导致几十秒挂起；304/204/HEAD 保持 Keep-Alive 复用。
        if not has_length and not no_body:
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        resp = result.get("response")
        if no_body or resp is None:
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
            return
        try:
            for chunk in resp.iter_content(chunk_size=_STREAM_CHUNK_SIZE):
                if chunk:
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        finally:
            resp.close()


def read_recent_logs(lines: int = 200, max_bytes: int = 2 * 1024 * 1024, include_debug: bool = False) -> list:
    """读取播放代理日志最后 N 行（新→旧）。

    - 尾部读取：只从文件末尾最多读 max_bytes，不把整个日志文件载入内存
    - include_debug=False 时过滤 [DEBUG] 行（历史 DEBUG 级别写入的存量日志）
    """
    try:
        lines = max(1, min(int(lines), 1000))
    except Exception:
        lines = 200
    try:
        max_bytes = max(64 * 1024, int(max_bytes))
    except Exception:
        max_bytes = 2 * 1024 * 1024
    try:
        size = os.path.getsize(PLAY_PROXY_LOG_FILE)
        start = max(0, size - max_bytes)
        with open(PLAY_PROXY_LOG_FILE, "rb") as f:
            if start > 0:
                f.seek(start)
                f.readline()  # 丢弃半截首行
            raw = f.read()
        rows = raw.decode("utf-8", errors="replace").splitlines()
        if not include_debug:
            rows = [r for r in rows if "[DEBUG]" not in r]
        return rows[-lines:][::-1]
    except FileNotFoundError:
        return []
    except Exception as exc:
        return [f"读取日志失败: {exc}"]


def log_file_cache_key(max_lines: int = 200, max_bytes: int = 2 * 1024 * 1024, include_debug: bool = False) -> str:
    """日志页增量刷新用的缓存键（mtime+size+参数）。"""
    try:
        st = os.stat(PLAY_PROXY_LOG_FILE)
        return f"{int(st.st_mtime)}:{st.st_size}:{max_lines}:{max_bytes}:{int(bool(include_debug))}"
    except Exception:
        return f"missing:{max_lines}:{max_bytes}:{int(bool(include_debug))}"


# ---------- 单例 ----------
_manager = None
_manager_lock = threading.Lock()


def get_manager() -> PlayProxyManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = PlayProxyManager()
        return _manager


def start_if_enabled():
    manager = get_manager()
    manager.reload()
    return manager
