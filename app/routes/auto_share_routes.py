"""Routes for 115 auto-share webhook ingestion and management APIs."""

from __future__ import annotations

import secrets

from flask import jsonify, render_template, request

from app.services import auto_share_115_service as svc


def _extract_webhook_token(req) -> str:
    direct = (
        (req.args.get("token") or "").strip()
        or (req.args.get("api_key") or "").strip()
        or (req.headers.get("X-Webhook-Token") or "").strip()
        or (req.headers.get("X-Webhook-Api-Key") or "").strip()
    )
    if direct:
        return direct
    auth = (req.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def register_auto_share_routes(flask_app, app_mod) -> None:
    @flask_app.route("/auto_share", methods=["GET"])
    @app_mod.login_required
    def auto_share_page():
        return render_template("auto_share.html")

    @flask_app.route("/api/v1/webhook/auto-share", methods=["POST"])
    @flask_app.route("/api/v1/webhook/auto-share/<source>", methods=["POST"])
    def api_auto_share_webhook(source: str = "auto"):
        config = app_mod.load_config()
        share_cfg = svc.normalize_auto_share_115_config((config or {}).get("auto_share_115"))
        if not share_cfg["enabled"]:
            return jsonify({"success": False, "message": "115 自动分享未启用"}), 403

        expected_token = share_cfg["webhook_token"]
        if not expected_token:
            return jsonify({"success": False, "message": "未配置 auto_share_115.webhook_token"}), 400

        provided_token = _extract_webhook_token(request)
        if not provided_token or not secrets.compare_digest(provided_token, expected_token):
            return jsonify({"success": False, "message": "Webhook Token 无效"}), 401

        payload, err = svc.parse_auto_share_webhook_request(request)
        if err:
            return jsonify({"success": False, "message": err}), 400

        res = svc.enqueue_webhook_event(config, payload, source_hint=source)
        app_mod.start_auto_share_115_scheduler()
        return jsonify(res), 202

    @flask_app.route("/api/auto-share/status", methods=["GET"])
    @app_mod.login_required
    def api_auto_share_status():
        config = app_mod.load_config()
        return jsonify(svc.get_auto_share_status(config))

    @flask_app.route("/api/auto-share/config", methods=["GET", "POST"])
    @app_mod.login_required
    def api_auto_share_config():
        config = app_mod.load_config()
        if request.method == "GET":
            return jsonify({
                "success": True,
                "config": svc.mask_auto_share_115_config(config.get("auto_share_115")),
            })

        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"success": False, "message": "请求体必须为 JSON 对象"}), 400

        existing = svc.normalize_auto_share_115_config(config.get("auto_share_115"))
        merged = dict(existing)
        for key, value in body.items():
            if key not in existing:
                continue
            # Keep stored secrets when masked placeholder or empty string is omitted/submitted.
            if key in ("webhook_token", "tg_bot_token") and str(value or "").strip() in ("***", ""):
                continue
            merged[key] = value

        config["auto_share_115"] = svc.normalize_auto_share_115_config(merged)
        app_mod.save_config(config)
        app_mod.start_auto_share_115_scheduler()
        return jsonify({
            "success": True,
            "message": "115 自动分享配置已保存",
            "config": svc.mask_auto_share_115_config(config["auto_share_115"]),
        })

    @flask_app.route("/api/auto-share/pause", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_pause():
        config = app_mod.load_config()
        body = request.get_json(silent=True) or {}
        minutes = body.get("minutes", 180)
        reason = str(body.get("reason") or "手动暂停").strip()
        return jsonify(svc.pause_auto_share(config, minutes=minutes, reason=reason))

    @flask_app.route("/api/auto-share/resume", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_resume():
        config = app_mod.load_config()
        return jsonify(svc.resume_auto_share(config))

    @flask_app.route("/api/auto-share/run-now", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_run_now():
        config = app_mod.load_config()
        body = request.get_json(silent=True) or {}
        force_all = bool(body.get("force_all", False))
        return jsonify(svc.process_due_events_once(config, force_all=force_all))

    @flask_app.route("/api/auto-share/shares", methods=["GET"])
    @app_mod.login_required
    def api_auto_share_list_shares():
        config = app_mod.load_config()
        try:
            limit = int(request.args.get("limit") or 50)
        except Exception:
            limit = 50
        store = svc.get_store_from_config(config)
        return jsonify({"success": True, "shares": store.list_shares(limit=limit)})

    @flask_app.route("/api/auto-share/shares/<path:media_key>/resend", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_resend_share(media_key: str):
        config = app_mod.load_config()
        res = svc.resend_share_record(config, media_key)
        return jsonify(res), (200 if res.get("success") else (404 if res.get("status") == "not_found" else 400))

    @flask_app.route("/api/auto-share/shares/<path:media_key>", methods=["DELETE"])
    @app_mod.login_required
    def api_auto_share_delete_share(media_key: str):
        config = app_mod.load_config()
        res = svc.delete_share_record(config, media_key)
        return jsonify(res), (200 if res.get("success") else 404)

    @flask_app.route("/api/auto-share/approvals/<path:media_key>/approve", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_approve(media_key: str):
        config = app_mod.load_config()
        res = svc.approve_pending_share(config, media_key)
        return jsonify(res), (200 if res.get("success") else 400)

    @flask_app.route("/api/auto-share/approvals/<path:media_key>/skip", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_skip(media_key: str):
        config = app_mod.load_config()
        res = svc.skip_pending_share(config, media_key)
        return jsonify(res), (200 if res.get("success") else 404)

    @flask_app.route("/api/auto-share/emby-search", methods=["GET"])
    @app_mod.login_required
    def api_auto_share_emby_search():
        config = app_mod.load_config()
        q = (request.args.get("q") or "").strip()
        try:
            limit = int(request.args.get("limit") or 20)
        except Exception:
            limit = 20
        res = svc.search_emby_media_for_share(config, q, limit=limit)
        return jsonify(res), (200 if res.get("success") else 400)

    @flask_app.route("/api/auto-share/manual-share", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_manual_share():
        config = app_mod.load_config()
        body = request.get_json(silent=True) or {}
        if not isinstance(body, dict):
            return jsonify({"success": False, "message": "请求体必须为 JSON 对象"}), 400
        res = svc.manual_share_media(config, body)
        code = 200 if res.get("success") else (429 if res.get("status") in ("rate_limited", "paused", "risk_control") else 400)
        return jsonify(res), code

    @flask_app.route("/api/auto-share/test-notify", methods=["POST"])
    @app_mod.login_required
    def api_auto_share_test_notify():
        config = app_mod.load_config()
        body = request.get_json(silent=True) or {}
        target = str(body.get("target") or "admin").strip().lower()
        if target not in ("admin", "share"):
            target = "admin"
        res = svc.send_auto_share_test_message(config, target=target)
        return jsonify(res), (200 if res.get("success") else 400)


__all__ = ["register_auto_share_routes"]
