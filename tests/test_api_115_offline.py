import unittest
from unittest.mock import patch

from app.api_115 import Client115


class _OfflineP115Client:
    def __init__(self):
        self.calls = []

    def offline_add_url(self, payload):
        self.calls.append(dict(payload))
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


if __name__ == "__main__":
    unittest.main()
