import hashlib
import hmac
import unittest

from hdhive_openapi import (
    HDHiveOAuthClient,
    HDHiveOpenAPIError,
    TokenSet,
    request_with_refresh_retry,
    verify_webhook_signature,
)


class PythonSDKTests(unittest.TestCase):
    def test_build_authorize_url(self) -> None:
        client = HDHiveOAuthClient("https://hdhive.com", "app_client", "app_secret")
        url = client.build_authorize_url(
            redirect_uri="https://client.example.com/callback",
            state="state-123",
            response_mode="webhook",
            scope="meta query",
        )
        self.assertIn("client_id=app_client", url)
        self.assertIn("response_mode=webhook", url)

    def test_request_with_refresh_retry(self) -> None:
        calls = {"request": 0, "refresh": 0}
        tokens = TokenSet(access_token="expired", refresh_token="refresh-1")

        def request(access_token: str) -> dict:
            calls["request"] += 1
            if calls["request"] == 1:
                raise HDHiveOpenAPIError("OPENAPI_REFRESH_REQUIRED", "expired", "refresh now", 401, {"code": "OPENAPI_REFRESH_REQUIRED"})
            return {"success": True, "data": {"pong": "ok"}, "access_token_seen": access_token}

        def refresh(refresh_token: str) -> TokenSet:
            calls["refresh"] += 1
            return TokenSet(access_token="fresh", refresh_token="refresh-2", token_type="Bearer")

        response, updated_tokens = request_with_refresh_retry(tokens, request, refresh)
        self.assertEqual(calls, {"request": 2, "refresh": 1})
        self.assertEqual(updated_tokens.access_token, "fresh")
        self.assertEqual(response["data"]["pong"], "ok")

    def test_request_with_refresh_retry_surfaces_reauth_required(self) -> None:
        tokens = TokenSet(access_token="expired", refresh_token="refresh-1")

        def request(_access_token: str) -> dict:
            raise HDHiveOpenAPIError("OPENAPI_REFRESH_REQUIRED", "expired", "refresh now", 401, {"code": "OPENAPI_REFRESH_REQUIRED"})

        def refresh(_refresh_token: str) -> TokenSet:
            raise HDHiveOpenAPIError("OPENAPI_REAUTH_REQUIRED", "reauthorize", "login again", 401, {"code": "OPENAPI_REAUTH_REQUIRED"})

        with self.assertRaises(HDHiveOpenAPIError) as context:
            request_with_refresh_retry(tokens, request, refresh)

        self.assertEqual(context.exception.code, "OPENAPI_REAUTH_REQUIRED")

    def test_verify_webhook_signature_accepts_valid_signature(self) -> None:
        secret_hash = hashlib.sha256("webhook-secret".encode("utf-8")).hexdigest()
        payload = "1716055200.oauth-code.demo-state.app_client".encode("utf-8")
        signature = hmac.new(secret_hash.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        result = verify_webhook_signature(
            raw_secret="webhook-secret",
            signature_header=f"t=1716055200,v1={signature}",
            code="oauth-code",
            state="demo-state",
            client_id="app_client",
        )
        self.assertTrue(result["valid"])


if __name__ == "__main__":
    unittest.main()
