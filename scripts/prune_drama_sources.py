# -*- coding: utf-8 -*-
"""一次性迁移：清掉 drama_library.json 里猫眼/豆瓣来源的存量条目。

保留 calendar（博客源）、manual、mp_ranking_*、custom 等来源；仅移除
maoyan/maoyan_web_heat/maoyan_web_movie/douban/douban_asia/douban_domestic/
douban_variety/douban_animation 这些已停用来源的标签。条目若清完来源后为空则整条删除。

用法：
  python scripts/prune_drama_sources.py --dry-run          # 预览
  python scripts/prune_drama_sources.py --apply            # 执行（自动备份）
"""
import argparse
import json
import os
import shutil
import sys
import time

PRUNE_SOURCES = {
    "maoyan",
    "maoyan_web_heat",
    "maoyan_web_movie",
    "douban",
    "douban_asia",
    "douban_domestic",
    "douban_variety",
    "douban_animation",
}


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def prune(data: dict):
    kept = []
    removed = []
    untagged = 0
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        srcs = [str(s or "").strip() for s in (item.get("sources") or []) if str(s or "").strip()]
        remaining = [s for s in srcs if s not in PRUNE_SOURCES]
        if not srcs:
            # 无来源条目（旧格式）原样保留
            kept.append(item)
            untagged += 1
            continue
        if not remaining:
            removed.append(str(item.get("title") or ""))
        else:
            item["sources"] = remaining
            kept.append(item)
    data["items"] = kept
    return removed, untagged


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--library", default="", help="drama_library.json 路径（默认 config/drama_library.json）")
    ap.add_argument("--dry-run", action="store_true", help="仅预览，不写盘")
    ap.add_argument("--apply", action="store_true", help="执行清空（自动备份）")
    args = ap.parse_args()

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.abspath(args.library or os.path.join(root, "config", "drama_library.json"))
    if not os.path.exists(path):
        print(f"[ERROR] 文件不存在: {path}", file=sys.stderr)
        return 1

    data = load(path)
    before = len(data.get("items") or [])
    removed, untagged = prune(data)
    after = len(data.get("items") or [])

    print(f"名单路径: {path}")
    print(f"迁移前条目: {before} -> 迁移后条目: {after}")
    print(f"整条删除（来源全为猫眼/豆瓣）: {len(removed)}")
    print(f"保留但摘除猫眼/豆瓣标签: {before - after - len(removed)}")
    print(f"无来源旧条目（原样保留）: {untagged}")
    if removed:
        print("\n被删除条目:")
        for t in removed:
            print(f"  - {t}")

    if args.apply:
        backup = path + f".bak-prune-{time.strftime('%Y%m%d_%H%M%S')}"
        shutil.copy2(path, backup)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"\n[OK] 已写盘，备份: {backup}")
    else:
        print("\n（预览模式，未写盘。加 --apply 执行）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
