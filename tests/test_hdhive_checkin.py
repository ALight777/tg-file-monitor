import unittest
from unittest.mock import patch

from app.app import (
    _HDHIVE_CHECKIN_ENDPOINT_404_MESSAGE,
    _extract_hdhive_checkin_action_ids_from_js,
    _extract_hdhive_checkin_action_id_from_js,
    _extract_hdhive_next_chunk_paths,
    _extract_hdhive_login_action_id_from_js,
    _get_hdhive_auth_config,
    _hdhive_do_checkin,
    _hdhive_do_checkin_via_server_action,
    _merge_hdhive_cookie_header,
    _test_hdhive_cookie,
)


class HDHiveCheckinTestCase(unittest.TestCase):
    class _FakeCookie:
        def __init__(self, name, value, expires=None):
            self.name = name
            self.value = value
            self.expires = expires

    class _FakeResp:
        def __init__(self, status_code=200, text="", json_data=None, headers=None, cookies=None):
            self.status_code = status_code
            self.text = text
            self.content = text.encode("utf-8")
            self.headers = headers or {}
            self.cookies = cookies or []
            self._json_data = json_data

        def json(self):
            if self._json_data is None:
                raise ValueError("no json")
            return self._json_data

    def test_extract_checkin_action_id_supports_legacy_server_reference_syntax(self):
        js_text = 'let x=createServerReference("409539c7faa0ad25d3e3e8c21465c10661896ca5a2",callServer,void 0,findSourceMapURL,"checkIn");'
        self.assertEqual(
            _extract_hdhive_checkin_action_id_from_js(js_text),
            "409539c7faa0ad25d3e3e8c21465c10661896ca5a2",
        )

    def test_extract_checkin_action_id_supports_current_wrapped_server_reference_syntax(self):
        js_text = 'let j=(0,k.createServerReference)("40efbc107064215e9eff178b0466274739ba7d9cb4",k.callServer,void 0,k.findSourceMapURL,"checkIn");'
        self.assertEqual(
            _extract_hdhive_checkin_action_id_from_js(js_text),
            "40efbc107064215e9eff178b0466274739ba7d9cb4",
        )

    def test_extract_checkin_action_ids_supports_whitespace_single_quote_and_checkin_alias(self):
        js_text = "let j=(0,k.createServerReference) ( '40efbc107064215e9eff178b0466274739ba7d9cb4',k.callServer,void 0,k.findSourceMapURL,'checkin');"
        self.assertEqual(
            _extract_hdhive_checkin_action_ids_from_js(js_text),
            ["40efbc107064215e9eff178b0466274739ba7d9cb4"],
        )

    def test_extract_next_chunk_paths_includes_flight_embedded_static_chunks(self):
        html_text = '1d:I[80733,["6300","static/chunks/6300-39e322369d1d0d1c.js","4944","static/chunks/app/(app)/layout-324227863d0b7ccc.js"],"default"]'
        paths = _extract_hdhive_next_chunk_paths(html_text)
        self.assertIn("/_next/static/chunks/6300-39e322369d1d0d1c.js", paths)
        self.assertIn("/_next/static/chunks/app/(app)/layout-324227863d0b7ccc.js", paths)

    def test_extract_login_action_id_from_current_next_server_reference(self):
        js_text = 'let c=(0,d.createServerReference)("606d20a46e0074d49b770087367bfc31019dda989e",d.callServer,void 0,d.findSourceMapURL,"login");'
        self.assertEqual(
            _extract_hdhive_login_action_id_from_js(js_text),
            "606d20a46e0074d49b770087367bfc31019dda989e",
        )

    def test_extract_login_action_id_ignores_telegram_login_action_in_same_chunk(self):
        js_text = (
            'let r=(0,t.createServerReference)("40f887a6cf17de227bd0049e173e0331502a135466",'
            't.callServer,void 0,t.findSourceMapURL,"telegramLogin");'
            'let c=(0,d.createServerReference)("606d20a46e0074d49b770087367bfc31019dda989e",'
            'd.callServer,void 0,d.findSourceMapURL,"login");'
        )
        self.assertEqual(
            _extract_hdhive_login_action_id_from_js(js_text),
            "606d20a46e0074d49b770087367bfc31019dda989e",
        )

    def test_hdhive_auth_config_supports_env_override(self):
        cfg = {"hdhive_auth": {"auto_login": False, "username": "cfg-user", "password": "cfg-pass"}}
        with patch.dict(
            "os.environ",
            {"HDHIVE_USERNAME": "env-user", "HDHIVE_PASSWORD": "env-pass", "HDHIVE_AUTO_LOGIN": "true"},
            clear=False,
        ):
            auth = _get_hdhive_auth_config(cfg)

        self.assertTrue(auth["auto_login"])
        self.assertEqual(auth["username"], "env-user")
        self.assertEqual(auth["password"], "env-pass")

    def test_server_action_404_retries_with_forced_refresh(self):
        action_force_flags = []
        tree_force_flags = []

        def fake_refresh(_base_url, _cookie="", force_refresh=False):
            action_force_flags.append(force_refresh)
            return "action-refreshed" if force_refresh else "action-stale"

        def fake_tree(_base_url, _cookie="", force_refresh=False):
            tree_force_flags.append(force_refresh)
            return '["root"]'

        with patch("app.app._refresh_hdhive_checkin_action_id_if_needed", side_effect=fake_refresh), \
             patch("app.app._get_hdhive_home_router_state_tree_json", side_effect=fake_tree), \
             patch(
                 "app.app._hdhive_next_action_call_sync",
                 side_effect=[
                     (None, 404, "404 Not Found"),
                     (None, 404, "404 Not Found"),
                     (None, 404, "404 Not Found"),
                     ({"response": {"message": "签到成功", "points": 88}}, 200, '1:{"response":{"message":"签到成功","points":88}}'),
                 ],
             ):
            ok, msg, points = _hdhive_do_checkin_via_server_action("https://hdhive.com", "foo=bar", "normal")

        self.assertTrue(ok)
        self.assertEqual(msg, "签到成功")
        self.assertEqual(points, 88)
        self.assertEqual(action_force_flags, [False, True])
        self.assertEqual(tree_force_flags, [False, True])

    def test_server_action_tries_multiple_page_paths_before_force_refresh(self):
        call_paths = []

        def fake_next_action_call(**kwargs):
            call_paths.append(kwargs.get("page_path"))
            if kwargs.get("page_path") == "/":
                return None, 404, "404 Not Found"
            return {"response": {"message": "签到成功", "points": 66}}, 200, '1:{"response":{"message":"签到成功","points":66}}'

        with patch("app.app._refresh_hdhive_checkin_action_id_if_needed", return_value="action"), \
             patch("app.app._get_hdhive_home_router_state_tree_json", return_value='["root"]'), \
             patch("app.app._hdhive_next_action_call_sync", side_effect=fake_next_action_call):
            ok, msg, points = _hdhive_do_checkin_via_server_action("https://hdhive.com", "foo=bar", "normal")

        self.assertTrue(ok)
        self.assertEqual(msg, "签到成功")
        self.assertEqual(points, 66)
        self.assertEqual(call_paths, ["/", "/manager"])

    def test_legacy_checkin_404_returns_informative_message(self):
        with patch("app.app._hdhive_do_checkin_via_server_action", return_value=(False, "签到响应异常", None)), \
             patch("app.app._hdhive_request_json", side_effect=[(None, "404 Not Found", 404)] * 6), \
             patch("app.app._hdhive_fetch_points", return_value=None):
            ok, msg, points = _hdhive_do_checkin("https://hdhive.com", "foo=bar", "normal", {})

        self.assertFalse(ok)
        self.assertEqual(msg, _HDHIVE_CHECKIN_ENDPOINT_404_MESSAGE)
        self.assertIsNone(points)

    def test_cookie_test_classifies_network_failure_as_site_error(self):
        with patch("app.app._requests_get", side_effect=TimeoutError("boom")), \
             patch("app.app._hdhive_fetch_points", return_value=None):
            result = _test_hdhive_cookie("https://hdhive.com", "token=old")

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "site_error")
        self.assertIn("暂不判定 Cookie 失效", result["message"])

    def test_cookie_test_classifies_partial_api_outage_as_site_error(self):
        public_page = self._FakeResp(status_code=200, text="<html>HDHive</html>")
        api_down = self._FakeResp(status_code=502, text="Bad Gateway")
        with patch("app.app._requests_get", side_effect=[public_page, api_down, api_down, api_down, api_down]), \
             patch("app.app._hdhive_fetch_points", return_value=None):
            result = _test_hdhive_cookie("https://hdhive.com", "token=old")

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "site_error")

    def test_cookie_test_classifies_login_required_as_invalid(self):
        response = self._FakeResp(
            status_code=401,
            json_data={"success": False, "message": "未登录"},
            headers={"Content-Type": "application/json"},
        )
        with patch("app.app._requests_get", return_value=response), \
             patch("app.app._hdhive_fetch_points", return_value=None):
            result = _test_hdhive_cookie("https://hdhive.com", "token=old")

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "invalid")
        self.assertIn("已失效", result["message"])

    def test_cookie_test_returns_refreshed_cookie_only_after_valid_response(self):
        response = self._FakeResp(
            status_code=200,
            json_data={"success": True, "data": {"points": 12}},
            headers={"Content-Type": "application/json"},
            cookies=[self._FakeCookie("token", "new"), self._FakeCookie("csrf_access_token", "new-csrf")],
        )
        with patch("app.app._requests_get", return_value=response):
            result = _test_hdhive_cookie("https://hdhive.com", "token=old; keep=1")

        self.assertTrue(result["success"])
        self.assertTrue(result["cookie_refreshed"])
        self.assertEqual(
            result["refreshed_cookie"],
            "token=new; keep=1; csrf_access_token=new-csrf",
        )

    def test_merge_hdhive_cookie_header_strips_set_cookie_attributes(self):
        merged = _merge_hdhive_cookie_header(
            "token=old; Path=/; HttpOnly; keep=1",
            {"token": "new", "Path": "/", "csrf_access_token": "csrf"},
        )
        self.assertEqual(merged, "token=new; keep=1; csrf_access_token=csrf")


if __name__ == "__main__":
    unittest.main()
