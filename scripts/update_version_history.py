#!/usr/bin/env python3
"""
Auto-generate the README version history summary block from existing release entries.

Usage:
  python scripts/update_version_history.py --readme README.md --max 8
"""
from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import json
import re
from pathlib import Path
from typing import Dict, List, Tuple


HEADER_RE = re.compile(r"^###\s+v(?P<ver>\d+\.\d+\.\d+)\s*\((?P<date>[^)]+)\)(?:\s*-\s*(?P<tag>.*))?$")
SECTION_RE = re.compile(r"^##\s+")
START_MARK = "<!-- AUTO-GEN:VERSION_HISTORY:START -->"
END_MARK = "<!-- AUTO-GEN:VERSION_HISTORY:END -->"
RELEASE_METADATA_RE = re.compile(
    r"(?:Docker\s*镜像.*(?:发布|更新).*latest|GitHub\s+Release.*(?:同步|源码版本)|"
    r"(?:镜像|页面)版本.*一致|在\s*v?\d+\.\d+\.\d+\s*基础上顺延版本)",
    re.IGNORECASE,
)


def _semver_key(version: str) -> Tuple[int, int, int]:
    parts = version.split(".")
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except Exception:
        return (0, 0, 0)


def _parse_entries(text: str) -> Dict[str, Dict[str, object]]:
    lines = text.splitlines()
    entries: Dict[str, Dict[str, object]] = {}
    i = 0
    while i < len(lines):
        m = HEADER_RE.match(lines[i])
        if not m:
            i += 1
            continue
        ver = m.group("ver")
        date = m.group("date").strip()
        bullets: List[str] = []
        j = i + 1
        while j < len(lines):
            if HEADER_RE.match(lines[j]) or SECTION_RE.match(lines[j]):
                break
            if lines[j].startswith("- "):
                bullets.append(lines[j])
            j += 1

        existing = entries.get(ver)
        if existing is None or len(bullets) > len(existing.get("bullets", [])):
            entries[ver] = {"ver": ver, "date": date, "bullets": bullets}
        i = j
    return entries


def _build_block(entries: Dict[str, Dict[str, object]], max_entries: int, current_label: str) -> str:
    versions = sorted(entries.keys(), key=_semver_key, reverse=True)
    versions = versions[: max_entries]
    out_lines: List[str] = []
    for idx, ver in enumerate(versions):
        data = entries[ver]
        date = data.get("date") or ""
        if idx == 0:
            out_lines.append(f"### v{ver} ({date}) - {current_label}")
        else:
            out_lines.append(f"### v{ver} ({date})")
        bullets = data.get("bullets") or []
        for line in bullets:
            out_lines.append(line)
        out_lines.append("")
    if out_lines and out_lines[-1] == "":
        out_lines.pop()
    return "\n".join(out_lines)


def _replace_block(text: str, new_block: str) -> str:
    if START_MARK not in text or END_MARK not in text:
        raise ValueError("Version history markers not found in README.")
    before, rest = text.split(START_MARK, 1)
    _old, after = rest.split(END_MARK, 1)
    return f"{before}{START_MARK}\n{new_block}\n{END_MARK}{after}"


def _normalize_change(change: str) -> str:
    text = re.sub(r"https?://\S+", "", str(change or "").lower())
    text = re.sub(r"v?\d+\.\d+\.\d+", "", text)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)


def _change_bigrams(text: str) -> set:
    return {text[index:index + 2] for index in range(max(0, len(text) - 1))}


def _changes_are_duplicates(left: str, right: str) -> bool:
    left_norm = _normalize_change(left)
    right_norm = _normalize_change(right)
    if not left_norm or not right_norm:
        return False
    if left_norm == right_norm:
        return True
    shorter, longer = sorted((left_norm, right_norm), key=len)
    if len(shorter) >= 16 and shorter in longer and len(shorter) / len(longer) >= 0.72:
        return True
    if SequenceMatcher(None, left_norm, right_norm).ratio() >= 0.84:
        return True
    left_pairs = _change_bigrams(left_norm)
    right_pairs = _change_bigrams(right_norm)
    union = left_pairs | right_pairs
    return bool(union) and len(left_pairs & right_pairs) / len(union) >= 0.68


def _deduplicate_history(history: List[Dict[str, object]]) -> List[Dict[str, object]]:
    unique_history: List[Dict[str, object]] = []
    newer_changes: List[str] = []
    for release in history:
        unique_changes = []
        for raw_change in release.get("changes") or []:
            change = str(raw_change).strip()
            if not change or RELEASE_METADATA_RE.search(change):
                continue
            if any(_changes_are_duplicates(change, newer) for newer in newer_changes):
                continue
            unique_changes.append(change)
            newer_changes.append(change)
        if unique_changes:
            unique_history.append({**release, "changes": unique_changes})
    return unique_history


def _build_json_history(entries: Dict[str, Dict[str, object]]) -> List[Dict[str, object]]:
    history: List[Dict[str, object]] = []
    for ver in sorted(entries.keys(), key=_semver_key, reverse=True):
        data = entries[ver]
        changes = []
        for bullet in data.get("bullets") or []:
            change = re.sub(r"^-\s+(?:✅\s*)?", "", str(bullet)).replace("`", "").strip()
            if change:
                changes.append(change)
        history.append({
            "version": ver,
            "date": str(data.get("date") or ""),
            "url": f"https://github.com/yinfox/tg-file-monitor/releases/tag/v{ver}",
            "changes": changes,
        })
    return _deduplicate_history(history)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--readme", default="README.md", help="README file to update")
    parser.add_argument("--max", type=int, default=8, help="Max entries to include")
    parser.add_argument("--json-output", default="", help="Write the full release history as JSON")
    parser.add_argument("--json-only", action="store_true", help="Only generate JSON; do not rewrite README")
    args = parser.parse_args()

    readme_path = Path(args.readme)
    text = readme_path.read_text(encoding="utf-8")
    entries = _parse_entries(text)
    if not entries:
        raise SystemExit("No release entries found (### vX.Y.Z ...).")

    if args.json_output:
        json_path = Path(args.json_output)
        json_path.parent.mkdir(parents=True, exist_ok=True)
        history = _build_json_history(entries)
        json_path.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if not args.json_only:
        current_label = "当前版本" if "版本历史" in text else "Current"
        new_block = _build_block(entries, max_entries=max(1, args.max), current_label=current_label)
        updated = _replace_block(text, new_block)
        readme_path.write_text(updated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
