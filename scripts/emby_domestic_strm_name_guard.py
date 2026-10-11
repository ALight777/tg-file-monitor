#!/usr/bin/env python3
"""Keep Symedia-generated domestic-adult STRM components safe for sidecars."""
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request


ROOT = "/media/av/国内成人"
MAX_NAME_BYTES = 210
CONFIG = "/data/docker_app/symedia/config/config.yaml"
LIBRARY_ID = "615591"


def shorten(name):
    stem, ext = os.path.splitext(name)
    if ext.lower() != ".strm" or len(name.encode()) <= MAX_NAME_BYTES:
        return name
    digest = hashlib.sha256(name.encode()).hexdigest()[:12]
    budget = MAX_NAME_BYTES - len(ext.encode()) - len(digest) - 1
    prefix = stem.encode()[:budget].decode("utf-8", errors="ignore")
    return f"{prefix}-{digest}{ext}"


def emby_refresh():
    text = open(CONFIG, encoding="utf-8").read()
    section = text.split("\nemby_server:", 1)[1]
    host = re.search(r"(?m)^\s+host:\s*(\S+)", section).group(1).strip("'\"").rstrip("/")
    key = re.search(r"(?m)^\s+api_key:\s*(\S+)", section).group(1).strip("'\"")
    query = urllib.parse.urlencode({
        "Recursive": "true", "MetadataRefreshMode": "Default",
        "ImageRefreshMode": "Default", "ReplaceAllImages": "false",
        "ReplaceAllMetadata": "false", "api_key": key,
    })
    request = urllib.request.Request(
        f"{host}/emby/Items/{LIBRARY_ID}/Refresh?{query}",
        data=b"", method="POST", headers={"X-Emby-Token": key},
    )
    with urllib.request.urlopen(request, timeout=60):
        pass


def main():
    renamed = 0
    for directory, _, names in os.walk(ROOT):
        for name in list(names):
            new_name = shorten(name)
            if new_name == name:
                continue
            old_path = os.path.join(directory, name)
            new_path = os.path.join(directory, new_name)
            if os.path.exists(new_path):
                continue
            os.rename(old_path, new_path)
            old_base, _ = os.path.splitext(old_path)
            new_base, _ = os.path.splitext(new_path)
            for suffix in ("-poster.jpg", "-thumb.jpg", "-mediainfo.json", ".nfo"):
                old_sidecar = old_base + suffix
                new_sidecar = new_base + suffix
                if os.path.exists(old_sidecar) and not os.path.exists(new_sidecar):
                    os.rename(old_sidecar, new_sidecar)
            renamed += 1
    if renamed:
        emby_refresh()
    print(f"domestic STRM name guard: renamed={renamed}", flush=True)


if __name__ == "__main__":
    main()
