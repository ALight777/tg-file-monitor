import unittest
from unittest.mock import patch

from app.app import _emby_fetch_series_identity, _emby_fetch_series_tmdb_id


class EmbyFetchSeriesIdentityTestCase(unittest.TestCase):
    def test_returns_original_title_and_year(self):
        with patch("app.app._emby_request_json", return_value=(
            True,
            {"Items": [{"Id": "591381", "Name": "英雄", "OriginalTitle": "Heroes",
                        "ProductionYear": 2006,
                        "ProviderIds": {"Tmdb": "1639"}}], "TotalRecordCount": 1},
            "",
        )):
            identity = _emby_fetch_series_identity("http://emby:8096", "key", "591381")
        self.assertEqual(identity, {"tmdb_id": "1639", "original_title": "Heroes",
                                    "name": "英雄", "year": "2006"})

    def test_returns_empty_identity_on_failure(self):
        with patch("app.app._emby_request_json", return_value=(False, None, "timeout")):
            identity = _emby_fetch_series_identity("http://emby:8096", "key", "591381")
        self.assertEqual(identity, {"tmdb_id": "", "original_title": "", "name": "", "year": ""})


class EmbyFetchSeriesTmdbIdTestCase(unittest.TestCase):
    def test_returns_tmdb_id_from_provider_ids(self):
        with patch(
            "app.app._emby_request_json",
            return_value=(
                True,
                {
                    "Items": [
                        {
                            "Id": "591381",
                            "Name": "英雄",
                            "ProviderIds": {"Tmdb": "1639", "Imdb": "tt0898136"},
                        }
                    ],
                    "TotalRecordCount": 1,
                },
                "",
            ),
        ) as request_json:
            self.assertEqual(_emby_fetch_series_tmdb_id("http://emby:8096", "key", "591381"), "1639")
        params = request_json.call_args.kwargs["params"]
        self.assertEqual(params["Ids"], "591381")
        # OriginalTitle/ProductionYear 供 MoviePilot 侧做身份校验使用。
        self.assertEqual(params["Fields"], "ProviderIds,OriginalTitle,ProductionYear")

    def test_accepts_alternate_key_case(self):
        with patch(
            "app.app._emby_request_json",
            return_value=(True, {"Items": [{"ProviderIds": {"tmdb": "1639"}}], "TotalRecordCount": 1}, ""),
        ):
            self.assertEqual(_emby_fetch_series_tmdb_id("http://emby:8096", "key", "591381"), "1639")

    def test_returns_empty_when_provider_ids_missing(self):
        with patch(
            "app.app._emby_request_json",
            return_value=(True, {"Items": [{"Id": "591381"}], "TotalRecordCount": 1}, ""),
        ):
            self.assertEqual(_emby_fetch_series_tmdb_id("http://emby:8096", "key", "591381"), "")

    def test_returns_empty_on_request_failure(self):
        with patch("app.app._emby_request_json", return_value=(False, None, "timeout")):
            self.assertEqual(_emby_fetch_series_tmdb_id("http://emby:8096", "key", "591381"), "")

    def test_returns_empty_on_blank_inputs(self):
        self.assertEqual(_emby_fetch_series_tmdb_id("", "key", "591381"), "")
        self.assertEqual(_emby_fetch_series_tmdb_id("http://emby:8096", "", "591381"), "")
        self.assertEqual(_emby_fetch_series_tmdb_id("http://emby:8096", "key", ""), "")


if __name__ == "__main__":
    unittest.main()
