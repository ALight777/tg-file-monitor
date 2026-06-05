import unittest
from concurrent.futures import TimeoutError as FuturesTimeoutError
from unittest.mock import patch

from app.api_115 import Client115


class _OfflineP115Client:
    def __init__(self):
        self.calls = []

    def offline_add_url(self, payload):
        self.calls.append(dict(payload))
        return {"state": True, "errno": 0}


class _CleanupP115Client:
    def __init__(self, first_page):
        self.first_page = list(first_page or [])
        self.fs_files_calls = []
        self.fs_delete_calls = []
        self._called = False

    def fs_files(self, payload):
        self.fs_files_calls.append(dict(payload))
        if not self._called:
            self._called = True
            return {"state": True, "data": list(self.first_page)}
        return {"state": True, "data": []}

    def fs_delete(self, payload):
        self.fs_delete_calls.append(list(payload))
        return {"state": True, "errno": 0}


class _ShareP115Client:
    def __init__(self):
        self.share_snap_calls = []
        self.share_receive_calls = []

    def share_snap(self, payload, **kwargs):
        self.share_snap_calls.append((dict(payload), dict(kwargs)))
        return {
            "state": True,
            "data": {
                "list": [
                    {"file_id": "file-1", "file_name": "Example.mkv", "file_size": 123},
                ]
            },
        }

    def share_receive(self, payload, **kwargs):
        self.share_receive_calls.append((dict(payload), dict(kwargs)))
        return {"state": True, "errno": 0}


class Client115OfflineTestCase(unittest.TestCase):
    def test_receive_offline_link_adds_ed2k_to_target_cid(self):
        client = Client115(cookie="")
        fake = _OfflineP115Client()
        client.p115_client = fake
        ed2k = "ed2k://|file|Example.mkv|123456|ABCDEF1234567890ABCDEF1234567890|/"

        result = client.receive_offline_link(ed2k, target_cid="U_1_123456")

        self.assertTrue(result.get("success"))
        self.assertEqual(fake.calls, [{"url": ed2k, "wp_path_id": "123456"}])

    def test_check_file_exists_tries_upload_init_when_credentials_timeout(self):
        client = Client115(cookie="UID=1")
        client.p115_client = object()

        with patch.object(
            client,
            "_resolve_upload_credentials",
            return_value={
                "user_id": "",
                "user_key": "",
                "credential_source": "upload_key",
                "last_credential_error": {
                    "state": False,
                    "error": "upload_key timeout after 30s",
                    "exception_type": "TimeoutError",
                },
            },
        ), patch.object(
            client,
            "_run_upload_init_with_credentials",
            return_value={"status": 2, "state": True, "reuse": True, "data": {"file_id": "fid-1"}},
        ) as init_mock:
            result = client.check_file_exists(
                "abcdef1234567890abcdef1234567890abcdef12",
                123,
                "example.mkv",
                target="U_1_123",
                file_path="/tmp/example.mkv",
            )

        self.assertTrue(result.get("success"))
        self.assertTrue(result.get("already_exists"))
        self.assertEqual(result.get("credential_warning"), "upload_key timeout after 30s")
        self.assertEqual(init_mock.call_args.kwargs["user_key"], "")

    def test_cleanup_folder_deletes_only_files_by_default(self):
        client = Client115(cookie="")
        fake = _CleanupP115Client(
            first_page=[
                {"fid": "f-1", "n": "movie.mkv", "s": 123},
                {"cid": "d-1", "n": "Season 1"},
            ]
        )
        client.p115_client = fake

        result = client.cleanup_folder("U_1_123", include_dirs=False)

        self.assertTrue(result.get("success"))
        self.assertEqual(result.get("deleted_count"), 1)
        self.assertEqual(result.get("listed_total"), 2)
        self.assertEqual(fake.fs_delete_calls, [["f-1"]])

    def test_cleanup_folder_can_delete_dirs_when_enabled(self):
        client = Client115(cookie="")
        fake = _CleanupP115Client(
            first_page=[
                {"fid": "f-1", "n": "movie.mkv", "s": 123},
                {"cid": "d-1", "n": "Season 1"},
            ]
        )
        client.p115_client = fake

        result = client.cleanup_folder("123", include_dirs=True)

        self.assertTrue(result.get("success"))
        self.assertEqual(result.get("deleted_count"), 2)
        self.assertEqual(fake.fs_delete_calls, [["f-1", "d-1"]])

    def test_cleanup_folder_rejects_root_cid(self):
        client = Client115(cookie="")
        fake = _CleanupP115Client(first_page=[{"fid": "f-1", "n": "movie.mkv"}])
        client.p115_client = fake

        result = client.cleanup_folder("0")

        self.assertFalse(result.get("success"))
        self.assertEqual(result.get("error"), "INVALID_TARGET_CID")
        self.assertEqual(fake.fs_files_calls, [])
        self.assertEqual(fake.fs_delete_calls, [])

    def test_receive_share_link_passes_timeout_to_p115_share_apis(self):
        client = Client115(cookie="")
        fake = _ShareP115Client()
        client.p115_client = fake

        with patch(
            "app.api_115.share_extract_payload",
            return_value={"share_code": "share-code", "receive_code": "abcd"},
        ), patch("app.api_115._P115SerializedOperation") as lock_mock:
            result = client.receive_share_link(
                "https://115.com/s/share-code?password=abcd",
                target_cid="123",
                accept_all=True,
                api_timeout_seconds=77,
            )

        self.assertTrue(result.get("success"))
        self.assertEqual(fake.share_snap_calls[0][1].get("timeout"), 77)
        self.assertEqual(fake.share_receive_calls[0][1].get("timeout"), 77)
        self.assertEqual(fake.share_receive_calls[0][0].get("cid"), "123")
        lock_mock.assert_not_called()

    def test_receive_share_link_reports_share_receive_timeout_from_wrapper(self):
        client = Client115(cookie="")
        fake = _ShareP115Client()
        client.p115_client = fake
        calls = []

        def fake_call_with_timeout(method, timeout_seconds=None):
            calls.append(timeout_seconds)
            if len(calls) == 1:
                return method()
            raise FuturesTimeoutError()

        with patch(
            "app.api_115.share_extract_payload",
            return_value={"share_code": "share-code", "receive_code": "abcd"},
        ), patch.object(client, "_call_p115_with_timeout", side_effect=fake_call_with_timeout):
            result = client.receive_share_link(
                "https://115.com/s/share-code?password=abcd",
                target_cid="123",
                accept_all=True,
                api_timeout_seconds=12,
            )

        self.assertFalse(result.get("success"))
        self.assertEqual(result.get("error"), "SHARE_RECEIVE_TIMEOUT")
        self.assertEqual(calls, [12, 12])


if __name__ == "__main__":
    unittest.main()
