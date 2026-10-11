"""Resolve Emby TV aliases by exact TMDB identity in the deployed 115 adapter."""

import ast
from pathlib import Path
import sys


def patch(source: str) -> str:
    marker = "# MP_EMBY_SERIES_IDENTITY_V1"
    if marker in source:
        raise ValueError("Source is already patched")
    old = '    def __get_emby_series_id_by_name(self, name: str, year: str) -> Optional[str]:'
    new = '''    # MP_EMBY_SERIES_IDENTITY_V1
    def __get_emby_series_id_by_name(
            self, name: str, year: str,
            media_source: Optional[MediaSource] = None,
            media_id: Optional[str] = None) -> Optional[str]:'''
    assert source.count(old) == 1
    source = source.replace(old, new, 1)
    start = source.index(marker)
    end = source.index('    def get_movies(', start)
    part = source[start:end]
    anchor = '        url = f"{self._host}emby/Items"'
    insert = '''        # Provider identity survives renamed titles and alternate translations.
        # Validate returned IDs locally: some servers ignore query filters.
        provider = str(getattr(media_source, "value", media_source) or "")
        identity = str(media_id or "").strip()
        if provider == "themoviedb" and identity:
            offset = 0
            try:
                while True:
                    response = RequestUtils().get_res(f"{self._host}emby/Items", {
                        "IncludeItemTypes": "Series",
                        "Fields": "ProviderIds,ProductionYear,Path",
                        "Recursive": "true",
                        "AnyProviderIdEquals": f"tmdb.{identity}",
                        "StartIndex": offset, "Limit": 100,
                        "api_key": self._apikey,
                    })
                    if response is None or not response:
                        return None
                    payload = response.json()
                    items = payload.get("Items") or []
                    for item in items:
                        ids = item.get("ProviderIds") or {}
                        tmdb = next((v for k, v in ids.items() if k.lower() == "tmdb"), None)
                        if (str(tmdb or "") == identity
                                and _is_115_series_path(item.get("Path") or "")
                                and item.get("Id")):
                            return item["Id"]
                    offset += len(items)
                    if not items or offset >= int(payload.get("TotalRecordCount", offset)):
                        break
            except Exception as error:
                logger.error(f"Emby按TMDB身份查询剧集失败：{type(error).__name__}")
                return None
            # An explicit identity must not fall through to an unrelated title.
            return ""
'''
    assert part.count(anchor) == 1
    part = part.replace(anchor, insert + anchor, 1)
    source = source[:start] + part + source[end:]
    call = 'self.__get_emby_series_id_by_name(title, year)'
    assert source.count(call) == 2
    source = source.replace(call, 'self.__get_emby_series_id_by_name(title, year, media_source, media_id)')
    ast.parse(source)
    return source


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: patch_moviepilot_emby_series_identity.py INPUT OUTPUT")
    result = patch(Path(sys.argv[1]).read_text())
    with Path(sys.argv[2]).open("x") as output:
        output.write(result)
