"""Make non-HQ TV upgrades fill only missing episodes in this MP deployment."""

import ast
from pathlib import Path
import sys


def patch(source: str) -> str:
    marker = "# MP_MISSING_ONLY_FALLBACK_V1"
    if marker in source:
        raise ValueError("Source is already patched")
    source = source.replace("from collections.abc import Mapping", "import re\n\nfrom collections.abc import Mapping", 1)
    start = source.index("def get_best_version_interested_episodes(")
    end = source.index("\ndef prepare_best_version_tv_candidate(", start)
    part = source[start:end]
    old = "    target_episodes = set(get_best_version_target_episodes(subscribe))"
    new = old + '''
    # MP_MISSING_ONLY_FALLBACK_V1
    # The user's fallback policy permits ordinary versions only for missing
    # episodes. Do not invent quality priorities for legacy library imports.
    torrent = context.torrent_info
    candidate_text = " ".join(str(getattr(torrent, key, "") or "")
                              for key in ("title", "description"))
    if not re.search(r"HQ|高码|EDR", candidate_text, re.IGNORECASE):
        target_episodes.difference_update(get_downloaded_best_version_episodes(subscribe))
'''
    assert part.count(old) == 1
    part = part.replace(old, new)
    source = source[:start] + part + source[end:]
    start = source.index("def should_prefer_full_pack_for_episode_best_version(")
    end = source.index("\ndef build_full_pack_first_no_exists(", start)
    part = source[start:end]
    old = "    target_episodes = get_best_version_target_episodes(subscribe)"
    new = '''    # Existing download facts require per-episode selection, even when
    # legacy imports have no quality priority. Avoid the whole-pack shortcut.
    if get_downloaded_best_version_episodes(subscribe):
        return False

''' + old
    assert part.count(old) == 1
    part = part.replace(old, new)
    source = source[:start] + part + source[end:]
    ast.parse(source)
    return source


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: patch_moviepilot_missing_only_fallback.py INPUT OUTPUT")
    with Path(sys.argv[2]).open("x") as output:
        output.write(patch(Path(sys.argv[1]).read_text()))
