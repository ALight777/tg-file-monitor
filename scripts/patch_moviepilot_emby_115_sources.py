"""Patch the deployed Emby v3 override to count both verified 115 media trees.

Usage: python3 scripts/patch_moviepilot_emby_115_sources.py INPUT OUTPUT
The output must be tested against the target MP version before deployment.
"""

import ast
from pathlib import Path
import sys


def patch(source: str) -> str:
    marker = "# MP_115_SOURCE_SCOPE_V1"
    if marker in source:
        raise ValueError("Source is already patched")
    replacements = [
        (
            "class Emby:\n",
            marker + '\n'
            + 'def _is_115_series_path(path: str) -> bool:\n'
            + '    return bool(path) and path.startswith(("/media/电视剧/", "/media/动漫/"))\n\n\n'
            + "class Emby:\n",
        ),
        (
            "if res_item.get('Name') == name and (",
            "if _is_115_series_path(res_item.get('Path') or '')\n"
            "                        and res_item.get('Name') == name and (",
        ),
        (
            'preferred_roots = ("/media/电视剧/",)',
            'preferred_roots = ("/media/电视剧/", "/media/动漫/")',
        ),
        (
            'if not item_info and cached_item_id and title:',
            'if (not item_info or not _is_115_series_path(item_info.path or "")) and cached_item_id and title:',
        ),
        (
            'if not MediaServerIdentityHelper.is_compatible(item_info, media_source, media_id):',
            'if not _is_115_series_path(item_info.path or ""):\n'
            '            return None, {}\n'
            '        if not MediaServerIdentityHelper.is_compatible(item_info, media_source, media_id):',
        ),
        (
            'if series_path and episode_path and not episode_path.startswith(f"{series_path}/"):',
            '# Emby can merge episodes across series folders with the same identity.\n'
            '                    # Both roots are verified 115 trees; never count light-duck or unknown paths.\n'
            '                    if not _is_115_series_path(episode_path):',
        ),
        (
            'f"Emby剧集统计已按来源路径 {series_path} 过滤，"',
            'f"Emby剧集统计仅合并115电视剧/动漫来源，当前条目 {series_path}，"',
        ),
    ]
    for old, new in replacements:
        if source.count(old) != 1:
            raise ValueError(f"Unsupported override version: expected one occurrence of {old!r}")
        source = source.replace(old, new)
    ast.parse(source)
    return source


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: patch_moviepilot_emby_115_sources.py INPUT OUTPUT")
    result = patch(Path(sys.argv[1]).read_text())
    with Path(sys.argv[2]).open("x") as output:
        output.write(result)
