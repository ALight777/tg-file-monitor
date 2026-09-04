#!/usr/bin/env python3
import concurrent.futures
import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone


CONFIG_PATH = "/data/docker_app/symedia/config/config.yaml"
LIBRARY_ID = "615591"
LIBRARY_ROOT = "/media/av/国内成人"
USER_ID = "60b421357d4d40e59bd2474da8945334"
WORKERS = 2
FULL_RECONCILE_SECONDS = 24 * 60 * 60
LOG_PATH = "/var/log/emby-domestic-mediainfo-backfill.log"
STATE_PATH = "/var/lib/emby-domestic-mediainfo-backfill.json"
lock = threading.Lock()


def log(message):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    with lock:
        print(line, flush=True)
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def load_emby_config():
    text = open(CONFIG_PATH, encoding="utf-8").read()
    section = text.split("\nemby_server:", 1)[1]
    host = re.search(r"(?m)^\s+host:\s*(\S+)", section).group(1).rstrip("/")
    api_key = re.search(r"(?m)^\s+api_key:\s*(\S+)", section).group(1)
    return host, api_key


def request_json(url, *, body=None, timeout=90):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def stream_count(item):
    count = len(item.get("MediaStreams") or [])
    for source in item.get("MediaSources") or []:
        count += len(source.get("MediaStreams") or [])
    return count


def save_state(state):
    temp_path = STATE_PATH + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    os.replace(temp_path, STATE_PATH)


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            state = json.load(handle)
        return state if isinstance(state, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def parse_emby_time(value):
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def fetch_items(host, api_key, *, cutoff=0.0):
    items = []
    start_index = 0
    page_size = 500
    while True:
        query = urllib.parse.urlencode({
            "ParentId": LIBRARY_ID,
            "Recursive": "true",
            "IncludeItemTypes": "Movie,Video",
            "Fields": "Path,MediaSources,MediaStreams,ParentId,DateCreated",
            "SortBy": "DateCreated",
            "SortOrder": "Descending",
            "StartIndex": str(start_index),
            "Limit": str(page_size),
            "api_key": api_key,
        })
        payload = request_json(f"{host}/emby/Items?{query}", timeout=120)
        page = payload.get("Items") or []
        if cutoff:
            recent = [item for item in page if parse_emby_time(item.get("DateCreated")) > cutoff]
            items.extend(recent)
            if len(recent) < len(page):
                break
        else:
            items.extend(page)
        start_index += len(page)
        if not page or start_index >= int(payload.get("TotalRecordCount") or 0):
            break
    return items


def process_item(host, api_key, item):
    item_id = str(item.get("Id") or "")
    name = str(item.get("Name") or item_id)
    query = urllib.parse.urlencode({
        "UserId": USER_ID,
        "AutoOpenLiveStream": "true",
        "IsPlayback": "true",
        "api_key": api_key,
    })
    url = f"{host}/emby/Items/{item_id}/PlaybackInfo?{query}"
    try:
        request_json(url, body={
            "UserId": USER_ID,
            "IsPlayback": True,
            "AutoOpenLiveStream": True,
            "StartTimeTicks": 0,
        })
        detail_query = urllib.parse.urlencode({
            "Fields": "Path,MediaSources,MediaStreams,ImageTags",
            "api_key": api_key,
        })
        detail = request_json(
            f"{host}/emby/Users/{USER_ID}/Items/{item_id}?{detail_query}",
            timeout=30,
        )
        streams = stream_count(detail)
        if streams > 0:
            return item_id, name, True, f"streams={streams}"
        return item_id, name, False, "request completed but streams=0"
    except Exception as exc:
        return item_id, name, False, f"{type(exc).__name__}: {exc}"


def is_library_item_path(path):
    try:
        return os.path.commonpath((os.path.abspath(path), LIBRARY_ROOT)) == LIBRARY_ROOT
    except (TypeError, ValueError):
        return False


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true", help="ignore the incremental cutoff")
    parser.add_argument("--max-items", type=int, default=0, help="limit candidates for a test run")
    return parser.parse_args()


def main():
    args = parse_args()
    host, api_key = load_emby_config()
    previous = load_state()
    now = time.time()
    previous_full_at = float(previous.get("last_full_at") or previous.get("finished_at") or 0)
    previous_incremental_at = float(previous.get("last_incremental_at") or previous.get("finished_at") or 0)
    full_scan = args.full or not previous_full_at or (now - previous_full_at) >= FULL_RECONCILE_SECONDS
    cutoff = 0.0 if full_scan else previous_incremental_at
    items = fetch_items(host, api_key, cutoff=cutoff)
    candidates = []
    seen_ids = set()
    for item in items:
        path = str(item.get("Path") or "").rstrip("/")
        if not is_library_item_path(path) or stream_count(item) > 0:
            continue
        seen_ids.add(str(item.get("Id") or ""))
        candidates.append(item)

    for failed_id in (previous.get("failures") or {}):
        if failed_id in seen_ids:
            continue
        detail_query = urllib.parse.urlencode({
            "Fields": "Path,MediaSources,MediaStreams,ParentId,DateCreated",
            "api_key": api_key,
        })
        try:
            item = request_json(
                f"{host}/emby/Users/{USER_ID}/Items/{failed_id}?{detail_query}", timeout=30,
            )
        except Exception:
            continue
        path = str(item.get("Path") or "").rstrip("/")
        if is_library_item_path(path) and stream_count(item) == 0:
            candidates.append(item)

    if args.max_items > 0:
        candidates = candidates[:args.max_items]

    state = {
        "started_at": now,
        "scan_mode": "full" if full_scan else "incremental",
        "scanned": len(items),
        "total": len(candidates),
        "done": 0,
        "succeeded": 0,
        "failed": 0,
        "failures": {},
        "last_full_at": previous_full_at,
        "last_incremental_at": previous_incremental_at,
    }
    save_state(state)
    log(f"start mode={state['scan_mode']} scanned={len(items)} total={len(candidates)} workers={WORKERS}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as executor:
        futures = [executor.submit(process_item, host, api_key, item) for item in candidates]
        for future in concurrent.futures.as_completed(futures):
            item_id, name, ok, detail = future.result()
            state["done"] += 1
            if ok:
                state["succeeded"] += 1
            else:
                state["failed"] += 1
                state["failures"][item_id] = {"name": name, "error": detail}
            save_state(state)
            log(f"progress={state['done']}/{state['total']} ok={state['succeeded']} "
                f"failed={state['failed']} item={item_id} result={detail}")
    state["finished_at"] = time.time()
    state["last_incremental_at"] = now
    if full_scan:
        state["last_full_at"] = now
    save_state(state)
    log(f"complete total={state['total']} ok={state['succeeded']} failed={state['failed']}")
    # Per-item failures remain in state for the next retry. The timer itself
    # completed normally, so do not leave the systemd unit in a failed state.
    return 0


if __name__ == "__main__":
    sys.exit(main())
