#!/usr/bin/env python3
"""Reconcile persisted STRM episode streams after Emby metadata refreshes.

Runs outside Emby, so plugin updates and lost in-memory catchup events do not
disable recovery. Never writes Emby's database or fabricates media metadata.
"""
import argparse
import concurrent.futures
import fcntl
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime


FIELDS = "Path,MediaSources,MediaStreams,DateCreated"
PAGE_SIZE = 500


def matching_cache(item, root):
    path = item.get("Path", "")
    if not os.path.isabs(path):
        return None
    cache_path = os.path.realpath(os.path.join(root, os.path.splitext(path)[0].lstrip("/") + "-mediainfo.json"))
    if os.path.commonpath((cache_path, os.path.realpath(root))) != os.path.realpath(root):
        return None
    try:
        if os.path.getmtime(cache_path) < os.path.getmtime(path):
            return None
        with open(cache_path, encoding="utf-8") as handle:
            bundles = json.load(handle)
        # Per-file persistence must describe exactly this source, never a merged
        # alternate. Validate both retained identity fields before importing.
        if not isinstance(bundles, list) or len(bundles) != 1:
            return None
        cached = bundles[0]["MediaSourceInfo"]
        sources = [s for s in item.get("MediaSources", [])
                   if s.get("Id") == "mediasource_" + str(item["Id"])]
        if len(sources) != 1:
            return None
        source = sources[0]
        for key in ("Size", "RunTimeTicks"):
            if not source.get(key) or source[key] != cached.get(key):
                return None
        if not any(s.get("Type") == "Video" and s.get("Codec") for s in cached.get("MediaStreams", [])):
            return None
        return bundles
    except (OSError, ValueError, TypeError, KeyError):
        return None


def log(message):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + message, flush=True)


def created_at(item):
    try:
        return datetime.fromisoformat(item.get("DateCreated", "").replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return 0


def own_streams(item):
    # User detail endpoints include alternate versions. A healthy alternate must
    # never hide this item's empty stream list.
    if "MediaStreams" in item:
        return item["MediaStreams"] or []
    expected = "mediasource_" + str(item["Id"])
    for source in item.get("MediaSources") or []:
        if source.get("Id") == expected:
            return source.get("MediaStreams") or []
    return []


def needs_probe(item):
    return (str(item.get("Path", "")).lower().endswith(".strm")
            and not any(s.get("Type") == "Video" and s.get("Codec")
                        for s in own_streams(item)))


class Emby:
    def __init__(self, config, user_id, cache_root="/media/metadataroot2"):
        with open(config, encoding="utf-8") as handle:
            text = handle.read()
        section = text.split("\nemby_server:", 1)[1]
        section = re.split(r"\n[A-Za-z_][\w-]*:", section, maxsplit=1)[0]
        self.host = re.search(r"(?m)^\s+host:\s*(\S+)", section).group(1).strip("'\"").rstrip("/")
        self.key = re.search(r"(?m)^\s+api_key:\s*(\S+)", section).group(1).strip("'\"")
        self.user_id = user_id
        self.cache_root = cache_root

    def request(self, path, params=None, body=None):
        url = self.host + "/emby/" + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url, data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Emby-Token": self.key, "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as response:
            raw = response.read()
        return json.loads(raw) if raw else {}

    def page(self, start):
        return self.request("Items", {
            "Recursive": "true", "IncludeItemTypes": "Episode", "Fields": FIELDS,
            "SortBy": "DateCreated,SortName", "SortOrder": "Descending",
            "StartIndex": start, "Limit": PAGE_SIZE})

    def detail(self, item_id):
        items = self.request("Items", {"Ids": item_id, "Fields": FIELDS}).get("Items", [])
        return items[0] if items else None

    def repair(self, item_id):
        try:
            item = self.detail(item_id)
            if not item or not needs_probe(item):
                return True, "already complete or removed"
            cached = matching_cache(item, self.cache_root)
            if cached:
                try:
                    self.request("Items/SyncMediaInfo", {"Id": item_id, "Path": item["Path"]}, body=cached)
                    detail = self.detail(item_id)
                    if detail and not needs_probe(detail):
                        return True, "restored_streams=" + str(len(own_streams(detail)))
                except (urllib.error.URLError, TimeoutError):
                    pass
            source_id = "mediasource_" + item_id
            self.request("Items/" + item_id + "/PlaybackInfo", body={
                "UserId": self.user_id, "MediaSourceId": source_id,
                "IsPlayback": True, "AutoOpenLiveStream": False,
                "StartTimeTicks": 0})
            # A 200 response is not success: only persisted own-source streams
            # count. Do not send playback progress/played notifications.
            detail = self.detail(item_id)
            if detail and not needs_probe(detail):
                return True, "persisted_streams=" + str(len(own_streams(detail)))
            return False, "probe returned without persisted video stream"
        except urllib.error.HTTPError as exc:
            return False, "HTTP " + str(exc.code)
        except Exception as exc:
            return False, type(exc).__name__


def save_state(path, state):
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    os.replace(temp, path)


def reconcile(api, state, *, now, recent_days, max_items, save):
    pending = state.setdefault("pending", {})
    scanned = 0

    def collect(items):
        nonlocal scanned
        for item in items:
            scanned += 1
            item_id = str(item["Id"])
            if needs_probe(item):
                pending.setdefault(item_id, {
                    "name": item.get("SeriesName", "") + " / " + item.get("Name", ""),
                    "attempts": 0, "next_attempt": max(now, created_at(item) + 120)})
            else:
                pending.pop(item_id, None)

    # Recheck the entire recent window, not only items newer than last run:
    # full metadata refresh can erase streams from an already processed item.
    cutoff = now - recent_days * 86400
    start = 0
    while True:
        payload = api.page(start)
        page = payload.get("Items") or []
        collect([i for i in page if created_at(i) >= cutoff])
        start += len(page)
        if not page or start >= payload.get("TotalRecordCount", 0) or any(created_at(i) < cutoff for i in page):
            break

    # Sweep older items too: DateCreated can be copied from an old file/NFO.
    # Keep unprocessed candidates in state before advancing the cursor.
    cursor = max(int(state.get("cursor", 0)), start)
    older = api.page(cursor)
    collect(older.get("Items") or [])
    cursor += len(older.get("Items") or [])
    state["cursor"] = 0 if cursor >= older.get("TotalRecordCount", 0) else cursor
    state["started_at"] = now
    due = [key for key, value in pending.items() if value.get("next_attempt", 0) <= now][:max_items]
    state["last_run"] = {"scanned": scanned, "selected": len(due), "succeeded": 0, "failed": 0}
    save(state)
    log(f"start scanned={scanned} selected={len(due)} pending={len(pending)}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = {pool.submit(api.repair, item_id): item_id for item_id in due}
        for future in concurrent.futures.as_completed(futures):
            item_id = futures[future]
            ok, result = future.result()
            if ok:
                pending.pop(item_id, None)
                state["last_run"]["succeeded"] += 1
            else:
                entry = pending[item_id]
                entry["attempts"] += 1
                entry["error"] = result
                entry["next_attempt"] = time.time() + min(3600, 120 * 2 ** min(entry["attempts"] - 1, 5))
                state["last_run"]["failed"] += 1
            save(state)
            log(f"item={item_id} ok={ok} {result}")
    state["finished_at"] = time.time()
    save(state)
    log(f"complete {state['last_run']} pending={len(pending)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="/data/docker_app/symedia/config/config.yaml")
    parser.add_argument("--user-id", required=True)
    parser.add_argument("--state", default="/var/lib/emby-episode-mediainfo-guard/state.json")
    parser.add_argument("--cache-root", default="/media/metadataroot2")
    parser.add_argument("--recent-days", type=int, default=7)
    parser.add_argument("--max-items", type=int, default=100)
    args = parser.parse_args()
    if args.recent_days < 1 or args.max_items < 1:
        parser.error("recent-days and max-items must be positive")
    os.makedirs(os.path.dirname(os.path.abspath(args.state)), exist_ok=True)
    with open(args.state + ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            with open(args.state, encoding="utf-8") as handle:
                state = json.load(handle)
        except FileNotFoundError:
            state = {}
        api = Emby(args.config, args.user_id, args.cache_root)
        reconcile(api, state, now=time.time(), recent_days=args.recent_days,
                  max_items=args.max_items, save=lambda s: save_state(args.state, s))


if __name__ == "__main__":
    main()
