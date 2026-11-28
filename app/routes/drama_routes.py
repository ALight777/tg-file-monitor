"""Drama calendar, drama library subscriptions & watch calendar routes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time

from flask import flash, jsonify, redirect, render_template, request, url_for


def _drama_cfg_from_form(app_mod, base: dict) -> dict:
    drama = dict(base or {})
    drama["source"] = app_mod._normalize_drama_sources(request.form.getlist("drama_source"))
    drama["home_url"] = (request.form.get("drama_home_url") or "").strip() or "https://blog.922928.de/"
    drama["post_url"] = (request.form.get("drama_post_url") or "").strip()
    # MP 推荐榜入库过滤规则（类别/地区/在播状态多选，逗号分隔白名单，空=该维度不过滤）
    drama["mp_ranking_categories"] = ",".join(
        c for c in (v.strip() for v in request.form.getlist("drama_mp_ranking_categories")) if c
    )
    drama["mp_ranking_regions"] = ",".join(
        c for c in (v.strip() for v in request.form.getlist("drama_mp_ranking_regions")) if c
    )
    drama["mp_ranking_air_statuses"] = ",".join(
        c for c in (v.strip() for v in request.form.getlist("drama_mp_ranking_air_statuses")) if c
    )
    # 自定义源（博客源）入库过滤规则（同样三维白名单，入库时直接砍掉不符合的）
    drama["calendar_categories"] = ",".join(
        c for c in (v.strip() for v in request.form.getlist("drama_calendar_categories")) if c
    )
    drama["calendar_regions"] = ",".join(
        c for c in (v.strip() for v in request.form.getlist("drama_calendar_regions")) if c
    )
    drama["calendar_air_statuses"] = ",".join(
        c for c in (v.strip() for v in request.form.getlist("drama_calendar_air_statuses")) if c
    )
    try:
        drama["mp_ranking_min_year"] = max(0, int((request.form.get("drama_mp_ranking_min_year") or "0").strip() or 0))
    except Exception:
        drama["mp_ranking_min_year"] = 0
    try:
        drama["mp_ranking_ended_grace_days"] = max(
            0, int((request.form.get("drama_mp_ranking_ended_grace_days") or "14").strip() or 14)
        )
    except Exception:
        drama["mp_ranking_ended_grace_days"] = 14
    drama["calendar_whitelist_keywords"] = (request.form.get("drama_calendar_whitelist_keywords") or "").strip()
    drama["calendar_blacklist_keywords"] = (request.form.get("drama_calendar_blacklist_keywords") or "").strip()
    exclude_short_drama_raw = request.form.get("drama_exclude_short_drama")
    if exclude_short_drama_raw is None:
        drama["exclude_short_drama"] = bool(drama.get("exclude_short_drama", True))
    else:
        drama["exclude_short_drama"] = exclude_short_drama_raw == "on"
    drama["maoyan_url"] = (
        (request.form.get("drama_maoyan_url") or "").strip() or "https://piaofang.maoyan.com/box-office?ver=normal"
    )
    try:
        drama["maoyan_top_n"] = max(0, int((request.form.get("drama_maoyan_top_n") or "0").strip() or 0))
    except Exception:
        drama["maoyan_top_n"] = 0
    drama["maoyan_flaresolverr_url"] = (request.form.get("drama_maoyan_flaresolverr_url") or "").strip()
    drama["maoyan_dashboard_url"] = (
        (request.form.get("drama_maoyan_dashboard_url") or "").strip()
        or "https://piaofang.maoyan.com/i/dashboard/movie"
    )
    drama["include_maoyan_web_heat"] = request.form.get("drama_include_maoyan_web_heat") == "on"
    drama["maoyan_web_heat_url"] = (
        (request.form.get("drama_maoyan_web_heat_url") or "").strip() or "https://piaofang.maoyan.com/web-heat"
    )
    try:
        drama["maoyan_web_heat_top_n"] = max(
            0, int((request.form.get("drama_maoyan_web_heat_top_n") or "0").strip() or 0)
        )
    except Exception:
        drama["maoyan_web_heat_top_n"] = 0
    drama["maoyan_web_movie_url"] = (
        (request.form.get("drama_maoyan_web_movie_url") or "").strip() or "https://piaofang.maoyan.com/web-heat#4"
    )
    try:
        drama["maoyan_web_movie_top_n"] = max(
            0, int((request.form.get("drama_maoyan_web_movie_top_n") or "0").strip() or 0)
        )
    except Exception:
        drama["maoyan_web_movie_top_n"] = 0
    drama["maoyan_whitelist_keywords"] = (request.form.get("drama_maoyan_whitelist_keywords") or "").strip()
    drama["maoyan_blacklist_keywords"] = (request.form.get("drama_maoyan_blacklist_keywords") or "").strip()
    drama["maoyan_web_movie_whitelist_keywords"] = (
        request.form.get("drama_maoyan_web_movie_whitelist_keywords") or ""
    ).strip()
    drama["maoyan_web_movie_blacklist_keywords"] = (
        request.form.get("drama_maoyan_web_movie_blacklist_keywords") or ""
    ).strip()
    drama["douban_url"] = app_mod._normalize_douban_collection_url(
        (request.form.get("drama_douban_url") or "").strip(),
        fallback_url="https://m.douban.com/subject_collection/tv_american",
    )
    raw_douban_top_n = request.form.get("drama_douban_top_n")
    if raw_douban_top_n is None:
        drama["douban_top_n"] = int(drama.get("douban_top_n", 0) or 0)
    else:
        try:
            drama["douban_top_n"] = max(0, int((raw_douban_top_n or "0").strip() or 0))
        except Exception:
            drama["douban_top_n"] = int(drama.get("douban_top_n", 0) or 0)

    def _parse_optional_top_n(field_name: str, fallback_key: str) -> int:
        raw_value = request.form.get(field_name)
        if raw_value is None:
            return int(drama.get(fallback_key, drama.get("douban_top_n", 0)) or 0)
        try:
            return max(0, int((raw_value or "0").strip() or 0))
        except Exception:
            return int(drama.get(fallback_key, drama.get("douban_top_n", 0)) or 0)

    drama["douban_asia_top_n"] = _parse_optional_top_n("drama_douban_asia_top_n", "douban_asia_top_n")
    drama["douban_domestic_top_n"] = _parse_optional_top_n("drama_douban_domestic_top_n", "douban_domestic_top_n")
    drama["douban_variety_top_n"] = _parse_optional_top_n("drama_douban_variety_top_n", "douban_variety_top_n")
    drama["douban_animation_top_n"] = _parse_optional_top_n("drama_douban_animation_top_n", "douban_animation_top_n")
    drama["douban_whitelist_keywords"] = (request.form.get("drama_douban_whitelist_keywords") or "").strip()
    drama["douban_blacklist_keywords"] = (request.form.get("drama_douban_blacklist_keywords") or "").strip()
    drama["douban_asia_whitelist_keywords"] = (request.form.get("drama_douban_asia_whitelist_keywords") or "").strip()
    drama["douban_asia_blacklist_keywords"] = (request.form.get("drama_douban_asia_blacklist_keywords") or "").strip()
    drama["douban_domestic_whitelist_keywords"] = (
        request.form.get("drama_douban_domestic_whitelist_keywords") or ""
    ).strip()
    drama["douban_domestic_blacklist_keywords"] = (
        request.form.get("drama_douban_domestic_blacklist_keywords") or ""
    ).strip()
    drama["douban_variety_whitelist_keywords"] = (
        request.form.get("drama_douban_variety_whitelist_keywords") or ""
    ).strip()
    drama["douban_variety_blacklist_keywords"] = (
        request.form.get("drama_douban_variety_blacklist_keywords") or ""
    ).strip()
    drama["douban_animation_whitelist_keywords"] = (
        request.form.get("drama_douban_animation_whitelist_keywords") or ""
    ).strip()
    drama["douban_animation_blacklist_keywords"] = (
        request.form.get("drama_douban_animation_blacklist_keywords") or ""
    ).strip()
    try:
        drama["remove_movie_premiere_after_days"] = int(
            (request.form.get("drama_remove_movie_premiere_after_days") or "365").strip() or 365
        )
    except Exception:
        drama["remove_movie_premiere_after_days"] = 365
    try:
        drama["remove_web_movie_after_days"] = int(
            (request.form.get("drama_remove_web_movie_after_days") or "-1").strip() or -1
        )
    except Exception:
        drama["remove_web_movie_after_days"] = -1
    drama["remove_finished_after_days"] = app_mod._parse_drama_form_int(
        request.form,
        "drama_remove_finished_after_days",
        drama.get("remove_finished_after_days", -1),
        -1,
    )
    drama["movie_finish_after_days"] = app_mod._parse_drama_form_int(
        request.form,
        "drama_movie_finish_after_days",
        drama.get("movie_finish_after_days", 14),
        0,
    )
    drama["line_keywords"] = (request.form.get("drama_line_keywords") or "").strip() or "上线,开播"
    drama["title_alias_map"] = (request.form.get("drama_title_alias_map") or "").strip()
    drama["env_files"] = (request.form.get("drama_env_files") or "").strip()
    drama["env_key"] = (request.form.get("drama_env_key") or "").strip() or "DRAMA_CALENDAR_REGEX"
    drama["backup_before_write"] = request.form.get("drama_backup_before_write") == "on"
    drama["append_to_whitelist"] = request.form.get("drama_append_to_whitelist") == "on"
    drama["managed_scope_source_only"] = request.form.get("drama_managed_scope_source_only") == "on"
    drama = app_mod._drama_linkage_cfg_from_form(drama, request.form)
    drama["auto_sync_enabled"] = request.form.get("drama_auto_sync_enabled") == "on"
    try:
        drama["auto_sync_interval_minutes"] = max(
            1, int((request.form.get("drama_auto_sync_interval_minutes") or "60").strip() or 60)
        )
    except Exception:
        drama["auto_sync_interval_minutes"] = 60
    cron_expr = (request.form.get("drama_auto_sync_cron_expr") or "").strip()
    if cron_expr and not app_mod._cron_expr_valid(cron_expr):
        flash("Cron 表达式无效，已自动改为按分钟间隔执行。", "warning")
        cron_expr = ""
    drama["auto_sync_cron_expr"] = cron_expr
    return drama


def _handle_add_custom_tv_category(app_mod, config: dict):
    raw_name = (request.form.get("custom_category_name") or "").strip()
    raw_keywords = (request.form.get("custom_category_keywords") or "").strip()
    if not raw_name:
        flash("自定义分类名不能为空。", "warning")
        return redirect(url_for("drama_calendar_settings"))
    tag = app_mod._normalize_custom_source_tag(raw_name)
    if not tag:
        flash("自定义分类名无效。", "warning")
        return redirect(url_for("drama_calendar_settings"))

    keywords = [part.strip() for part in re.split(r"[\n,，]+", raw_keywords) if (part or "").strip()]
    if not keywords:
        flash("请至少填写一个关键词。", "warning")
        return redirect(url_for("drama_calendar_settings"))

    library_data = app_mod.drama_library.load_library(app_mod.DRAMA_LIBRARY_FILE)
    added_custom_titles_for_mp = []
    for kw in keywords:
        existing = app_mod.drama_library.find_item_by_title(library_data, kw)
        if existing is None:
            added_custom_titles_for_mp.append(kw)
        app_mod.drama_library.upsert_item(library_data, kw, source=tag)
    if app_mod.drama_library.save_library(library_data, app_mod.DRAMA_LIBRARY_FILE):
        flash(f"已新增自定义分类：{raw_name}（{len(keywords)} 条）", "success")
    else:
        flash("写入 drama_library.json 失败。", "error")
        return redirect(url_for("drama_calendar_settings"))

    if added_custom_titles_for_mp:
        try:
            app_mod._sync_added_titles_to_moviepilot(
                added_custom_titles_for_mp,
                config.get("drama_calendar", {}) if isinstance(config, dict) else {},
                trigger="tv-custom-add",
            )
        except Exception:
            pass
    return None


def _sync_custom_and_changed_titles(app_mod, config: dict, library_data: dict, before_titles: list, after_titles: list, trigger: str):
    added_for_mp = app_mod._collect_added_titles(before_titles, after_titles)
    removed_for_mp = app_mod._collect_removed_titles(before_titles, after_titles)
    custom_titles_for_mp = [
        str(item.get("title") or "").strip()
        for item in app_mod.drama_library.active_items(library_data)
        if any(app_mod._is_custom_source_tag(s) for s in (item.get("sources") or []))
    ]
    confirm_for_mp = app_mod._collect_added_titles([], list(added_for_mp) + custom_titles_for_mp)
    drama_cfg = config.get("drama_calendar", {}) if isinstance(config, dict) else {}
    if confirm_for_mp:
        try:
            app_mod._sync_added_titles_to_moviepilot(confirm_for_mp, drama_cfg, trigger=trigger)
        except Exception:
            pass
    if removed_for_mp:
        try:
            app_mod._sync_removed_titles_to_moviepilot(removed_for_mp, drama_cfg, trigger=trigger)
        except Exception:
            pass


def _handle_update_drama_env_titles(app_mod, config: dict):
    group_ids = request.form.getlist("env_group_id")
    if not group_ids:
        flash("没有可更新的条目。", "warning")
        return

    library_data = app_mod.drama_library.load_library(app_mod.DRAMA_LIBRARY_FILE)
    current_titles = [
        str(it.get("title") or "").strip() for it in app_mod.drama_library.active_items(library_data)
    ]
    before_count = len(current_titles)

    edited_groups: dict = {}
    has_valid_group = False
    for gid in group_ids:
        tag = (request.form.get(f"group_tag_{gid}") or "").strip() or "manual"
        titles_key = f"titles_{gid}"
        titles_list_key = f"title_{gid}[]"
        group_titles = None
        if titles_key in request.form:
            group_titles = [
                p.strip() for p in re.split(r"[\n,，]+", request.form.get(titles_key) or "") if p.strip()
            ]
        elif titles_list_key in request.form:
            orig_list = request.form.getlist(f"orig_{gid}[]")
            title_list = request.form.getlist(titles_list_key)
            remove_list = set(request.form.getlist(f"remove_{gid}[]"))
            group_titles = []
            for orig, new in zip(orig_list, title_list):
                if orig in remove_list:
                    continue
                value = (new or "").strip()
                if value:
                    group_titles.append(value)
        if group_titles is None:
            continue
        has_valid_group = True
        seen = set()
        dedup = []
        for t in group_titles:
            norm = app_mod._normalize_title_for_match(t)
            if norm and norm not in seen:
                seen.add(norm)
                dedup.append(t)
        edited_groups[tag] = dedup

    if not has_valid_group:
        flash("没有可更新的条目。", "warning")
        return

    for tag, new_titles in edited_groups.items():
        new_norms = {app_mod._normalize_title_for_match(t) for t in new_titles}
        new_norms.discard("")
        for item in list(library_data.get("items") or []):
            if not isinstance(item, dict):
                continue
            srcs = [str(s or "").strip() for s in (item.get("sources") or []) if str(s or "").strip()]
            if tag not in srcs:
                continue
            item_norms = {app_mod._normalize_title_for_match(item.get("title"))}
            item_norms.update(app_mod._normalize_title_for_match(a) for a in (item.get("aliases") or []))
            if item_norms & new_norms:
                continue
            remaining = [s for s in srcs if s != tag]
            if remaining:
                item["sources"] = remaining
            else:
                library_data["items"].remove(item)
        for t in new_titles:
            app_mod.drama_library.upsert_item(library_data, t, source=tag)

    after_titles = [
        str(it.get("title") or "").strip() for it in app_mod.drama_library.active_items(library_data)
    ]
    after_count = len(after_titles)
    if app_mod.drama_library.save_library(library_data, app_mod.DRAMA_LIBRARY_FILE):
        flash(f"追剧名单已更新（{before_count} → {after_count}）。", "success")
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        app_mod._append_drama_calendar_log([
            f"[{ts}] [INFO] [DRAMA][TV-EDIT] {app_mod.DRAMA_LIBRARY_FILE} {before_count}->{after_count}",
        ])
        _sync_custom_and_changed_titles(app_mod, config, library_data, current_titles, after_titles, "tv-edit")
    else:
        flash("写入 drama_library.json 失败。", "error")
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        app_mod._append_drama_calendar_log([
            f"[{ts}] [ERROR] [DRAMA][TV-EDIT] 写入失败: {app_mod.DRAMA_LIBRARY_FILE}",
        ])


def _handle_update_drama_library_items(app_mod, config: dict):
    orig_list = request.form.getlist("orig[]")
    title_list = request.form.getlist("title[]")
    remove_set = set(request.form.getlist("remove[]"))
    add_raw = request.form.get("add_titles") or ""
    add_titles = [p.strip() for p in re.split(r"[\n,，]+", add_raw) if p.strip()]

    library_data = app_mod.drama_library.load_library(app_mod.DRAMA_LIBRARY_FILE)
    before_titles = [
        str(it.get("title") or "").strip() for it in app_mod.drama_library.active_items(library_data)
    ]
    before_count = len(before_titles)

    renamed = 0
    for orig, new in zip(orig_list, title_list):
        orig = (orig or "").strip()
        new = (new or "").strip()
        if not orig:
            continue
        item = app_mod.drama_library.find_item_by_title(library_data, orig)
        if not item:
            continue
        if orig in remove_set:
            app_mod.drama_library.remove_items(library_data, titles=[orig])
        elif new and new != orig:
            item["title"] = new
            renamed += 1

    for t in add_titles:
        app_mod.drama_library.upsert_item(library_data, t, source="manual")

    after_titles = [
        str(it.get("title") or "").strip() for it in app_mod.drama_library.active_items(library_data)
    ]
    after_count = len(after_titles)
    if app_mod.drama_library.save_library(library_data, app_mod.DRAMA_LIBRARY_FILE):
        flash(f"追剧大名单已更新（{before_count} → {after_count}，改名 {renamed} 条）。", "success")
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        app_mod._append_drama_calendar_log([
            f"[{ts}] [INFO] [DRAMA][LIB-EDIT] {app_mod.DRAMA_LIBRARY_FILE} {before_count}->{after_count} renamed={renamed}",
        ])
        _sync_custom_and_changed_titles(app_mod, config, library_data, before_titles, after_titles, "lib-edit")
    else:
        flash("写入 drama_library.json 失败。", "error")


def _handle_backfill_tv_filters_sources(app_mod, config: dict):
    if not app_mod._DRAMA_RUN_LOCK.acquire(blocking=False):
        flash(app_mod.DRAMA_RUN_BUSY_MESSAGE, "warning")
        return
    try:
        drama_cfg = config.get("drama_calendar", {})
        ok, source_map, err = app_mod._run_drama_calendar_source_map(drama_cfg)
    finally:
        app_mod._DRAMA_RUN_LOCK.release()

    if not ok:
        flash(f"回填失败：{err}", "error")
    elif not source_map:
        flash("未获取到来源数据，无法回填分类。", "warning")
    else:
        library_data = app_mod.drama_library.load_library(app_mod.DRAMA_LIBRARY_FILE)
        tagged = {}
        for tag, titles in (source_map or {}).items():
            if not isinstance(titles, list):
                continue
            tag_name = str(tag or "").strip() or "manual"
            count = 0
            for t in titles:
                item = app_mod.drama_library.find_item_by_title(library_data, t)
                if item is None:
                    continue
                srcs = item.setdefault("sources", [])
                if tag_name not in srcs:
                    srcs.append(tag_name)
                    count += 1
            if count:
                tagged[tag_name] = count
        if not tagged:
            flash("未匹配到可分类的剧名，请稍后重试。", "warning")
        else:
            app_mod.drama_library.save_library(library_data, app_mod.DRAMA_LIBRARY_FILE)
            summary = " / ".join(f"{app_mod._label_for_source_tag(tag)} +{n}" for tag, n in tagged.items())
            flash(f"已回填分类：{summary}", "success")
            ts = time.strftime("%Y-%m-%d %H:%M:%S")
            app_mod._append_drama_calendar_log([
                f"[{ts}] [INFO] [DRAMA][TV-EDIT] 已回填分类 {summary}",
            ])


def _handle_run_drama_calendar(app_mod, config: dict):
    drama_cfg = config.get("drama_calendar", {})
    if request.form.get("drama_source") is not None:
        drama_cfg = _drama_cfg_from_form(app_mod, drama_cfg)
        config["drama_calendar"] = drama_cfg
        app_mod.save_config(config)
    run_mode = (request.form.get("run_mode") or "preview").strip().lower()
    dry_run = run_mode != "apply"
    ok, out, err = app_mod._run_drama_calendar_update(drama_cfg, dry_run=dry_run, trigger="manual")
    output_lines = [ln for ln in (out or "").splitlines() if ln.strip()]
    err_lines = [ln for ln in (err or "").splitlines() if ln.strip()]
    summary_items = app_mod._build_drama_summary_items(output_lines, err_lines, ok=ok, dry_run=dry_run)

    if ok:
        label = "预览成功" if dry_run else "写入成功"
        summary = app_mod._summarize_drama_output_lines(output_lines, prefer_write=not dry_run, max_parts=6) or "无输出"
        prune_info = app_mod._prune_tv_filters_finished_titles(
            drama_cfg,
            trigger="preview" if dry_run else "manual",
            **({"dry_run": True} if dry_run else {}),
        )
        removed_auto = int(prune_info.get("removed") or 0)
        prune_items = prune_info.get("items") or []
        prune_status = prune_info.get("status") or ""
        prune_message = prune_info.get("message") or ""
        if prune_status == "skipped":
            prune_mode = "skipped"
            prune_at = ""
        else:
            prune_mode = "preview" if dry_run else "apply"
            prune_at = app_mod._format_scheduler_ts(time.time())
        if removed_auto > 0:
            prune_text = f"预计清理 {removed_auto}" if dry_run else f"自动清理 {removed_auto}"
            current_removed = summary_items.get("removed") if isinstance(summary_items, dict) else ""
            if current_removed and current_removed != "无":
                summary_items["removed"] = f"{current_removed} / {prune_text}"
            else:
                summary_items["removed"] = prune_text
            summary = f"{summary} / {prune_text}"
        if not dry_run:
            try:
                app_mod._queue_emby_badge_refresh_all(force=True)
            except Exception:
                pass
        flash(f"{label}：{summary}", "success")
        app_mod._set_drama_scheduler_state(
            last_run_at=app_mod._format_scheduler_ts(time.time()),
            last_status="success",
            last_message=summary,
            last_summary=summary_items,
            last_prune_items=prune_items,
            last_prune_count=removed_auto,
            last_prune_mode=prune_mode,
            last_prune_status=prune_status,
            last_prune_message=prune_message,
            last_prune_at=prune_at,
        )
    elif (err or "").strip() == app_mod.DRAMA_RUN_BUSY_MESSAGE:
        flash(app_mod.DRAMA_RUN_BUSY_MESSAGE, "warning")
        app_mod._set_drama_scheduler_state(
            last_run_at=app_mod._format_scheduler_ts(time.time()),
            last_status="warning",
            last_message=app_mod.DRAMA_RUN_BUSY_MESSAGE,
            last_summary={"extract": "", "removed": "", "result": "已有任务运行"},
            last_prune_items=[],
            last_prune_count=0,
            last_prune_mode="",
            last_prune_status="",
            last_prune_message="",
            last_prune_at="",
        )
    else:
        summary_out = " | ".join(output_lines[:4]) if output_lines else ""
        summary_err = " | ".join(err_lines[:4]) if err_lines else "未知错误"
        flash(f"追剧日历执行失败：{summary_out} {summary_err}".strip(), "error")
        app_mod._set_drama_scheduler_state(
            last_run_at=app_mod._format_scheduler_ts(time.time()),
            last_status="error",
            last_message=(summary_out + " " + summary_err).strip(),
            last_summary=summary_items,
            last_prune_items=[],
            last_prune_count=0,
            last_prune_mode="",
            last_prune_status="",
            last_prune_message="",
            last_prune_at="",
        )


def register_drama_routes(flask_app, app_mod) -> None:
    @flask_app.route("/drama_calendar", methods=["GET", "POST"])
    @app_mod.login_required
    def drama_calendar_settings():
        config = app_mod.load_config()
        if request.method == "POST":
            action_values = request.form.getlist("action")
            action = (action_values[-1] if action_values else request.form.get("action") or "").strip()

            if action == "update_drama_calendar_settings":
                drama = _drama_cfg_from_form(app_mod, config.get("drama_calendar", {}))
                config["drama_calendar"] = drama
                app_mod.save_config(config)
                app_mod._ensure_drama_scheduler_started()
                app_mod._ensure_emby_gap_fill_scheduler_started()
                auto_tip = "已开启" if bool(drama.get("auto_sync_enabled")) else "未开启"
                plan_tip = (
                    f"Cron: {drama.get('auto_sync_cron_expr')}"
                    if drama.get("auto_sync_cron_expr")
                    else f"间隔 {int(drama.get('auto_sync_interval_minutes', 60) or 60)} 分钟"
                )
                flash(f"追剧日历配置已保存。自动抓取：{auto_tip}（{plan_tip}）", "success")
            elif action == "add_custom_tv_category":
                early_resp = _handle_add_custom_tv_category(app_mod, config)
                if early_resp is not None:
                    return early_resp
            elif action == "update_drama_env_titles":
                _handle_update_drama_env_titles(app_mod, config)
            elif action == "update_drama_library_items":
                _handle_update_drama_library_items(app_mod, config)
            elif action == "backfill_tv_filters_sources":
                _handle_backfill_tv_filters_sources(app_mod, config)
            elif action == "run_drama_calendar":
                _handle_run_drama_calendar(app_mod, config)
            elif action == "run_emby_gap_fill":
                flash("Emby 补缺操作已集中到 Emby 管理页。", "info")
                return redirect(url_for("emby_manage", tab="settings"))
            elif action == "list_emby_gap_fill":
                flash("Emby 查漏操作已集中到 Emby 管理页。", "info")
                return redirect(url_for("emby_manage", tab="settings"))
            elif action == "submit_emby_gap_item":
                flash("单项 Emby 补缺提交已集中到 Emby 管理页。", "info")
                return redirect(url_for("emby_manage", tab="settings"))
            elif action == "clear_drama_calendar_env":
                ok, _success_paths, errors = app_mod._clear_drama_calendar_tv_filters()
                if ok:
                    flash("已清空追剧总名单（drama_library.json）。", "success")
                else:
                    flash(f"清空失败：{' | '.join(errors[:3])}", "error")
            else:
                flash("未识别的提交操作，请刷新页面后重试（如刚升级代码请重启 Web 服务）。", "warning")

            return redirect(url_for("drama_calendar_settings"))

        env_edit_sources, env_edit_errors = app_mod._build_tv_filters_edit_view()
        drama_library_merged = app_mod._build_drama_library_merged_view()
        return render_template(
            "drama_calendar.html",
            config=config,
            scheduler_state=app_mod.get_drama_scheduler_state(),
            env_edit_sources=env_edit_sources,
            env_edit_errors=env_edit_errors,
            drama_library_merged=drama_library_merged,
        )

    @flask_app.route("/api/drama_calendar/subscriptions")
    @app_mod.login_required
    def drama_subscription_data():
        """海报墙数据：以本机追剧总名单为准，MP 订阅数据富化海报/ID，缺的在后台走 TMDB。"""
        drama_cfg = app_mod.load_config().get("drama_calendar") or {}
        merged = app_mod._build_drama_library_merged_view()
        mp_cards = app_mod._moviepilot_subscription_cards_cached(drama_cfg)
        mp_by_tmdb, mp_by_title = {}, {}
        for card in mp_cards:
            if card.get("tmdb_id"):
                mp_by_tmdb.setdefault((card.get("media_type"), card["tmdb_id"]), card)
            norm = app_mod.drama_subscriptions._norm(card.get("title"))
            if norm:
                mp_by_title.setdefault(norm, card)
        items = []
        try:
            remove_days = int(drama_cfg.get("remove_finished_after_days", -1) or -1)
        except Exception:
            remove_days = -1
        now_ts = time.time()
        for it in merged["items"]:
            media_type = it.get("media_type") or ""
            if not media_type:
                media_type = "movie" if it.get("category") == "movie" else "tv"
            tmdb_id = it.get("tmdbid") or 0
            mp = None
            if tmdb_id:
                mp = mp_by_tmdb.get((media_type, tmdb_id))
                if mp is None:
                    for (_kind, tid), card in mp_by_tmdb.items():
                        if tid == tmdb_id:
                            mp = card
                            break
            if mp is None:
                mp = mp_by_title.get(app_mod.drama_subscriptions._norm(it["title"]))
            if mp and not tmdb_id and mp.get("tmdb_id"):
                tmdb_id = mp["tmdb_id"]
            prune_in_days = None
            if it.get("status") == "finished" and remove_days >= 0 and it.get("finished_at"):
                try:
                    finished_ts = time.mktime(time.strptime(str(it["finished_at"])[:19], "%Y-%m-%d %H:%M:%S"))
                    prune_in_days = max(0, remove_days - int((now_ts - finished_ts) // 86400))
                except Exception:
                    prune_in_days = None
            items.append({
                "title": it["title"],
                "media_type": media_type,
                "category": it.get("category") or "",
                "year": (it.get("year") or (mp.get("year") if mp else "") or ""),
                "season": 0,
                "tmdb_id": tmdb_id,
                "tmdb_url": f"https://www.themoviedb.org/{media_type}/{tmdb_id}" if tmdb_id else "",
                "poster": it.get("poster") or ((mp.get("poster") or "") if mp else ""),
                "total_episode": (
                    0
                    if mp and media_type == "tv" and app_mod.drama_subscriptions.positive_int(mp.get("season")) >= 2
                    else app_mod.drama_subscriptions.positive_int((mp or {}).get("total_episode"))
                ),
                "aliases": it.get("aliases") or [],
                "prune_in_days": prune_in_days,
                "sources": it.get("sources") or [],
                "source_labels": [app_mod._short_source_label(t) for t in dict.fromkeys(it.get("sources") or [])],
                "status": it.get("status") or "",
                "region": it.get("region") or "",
                "first_air_date": it.get("first_air_date") or "",
                "last_air_date": it.get("last_air_date") or "",
                "air_status": it.get("air_status") or "",
            })
        api_key = str(drama_cfg.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()
        try:
            _emby_cfg = drama_cfg.get("emby_gap_fill") or {}
            _emby_base = str(_emby_cfg.get("base_url") or "").strip().rstrip("/")
            _emby_key = str(_emby_cfg.get("api_key") or "").strip()
            if _emby_base and _emby_key and items:
                app_mod._load_drama_poster_disk_cache()
                _emby_sig = hashlib.sha256(
                    json.dumps([_emby_base, _emby_key, _emby_cfg.get("user_id"), _emby_cfg.get("path_prefixes") or ""]).encode()
                ).hexdigest()
                for it in items:
                    _ck = ("emby-library", _emby_sig, app_mod.drama_subscriptions.library_key(it))
                    _cached = app_mod._cache_get(
                        app_mod._DRAMA_SUBSCRIPTIONS_CACHE, app_mod._DRAMA_SUBSCRIPTIONS_CACHE_LOCK, _ck, 300
                    )
                    if _cached is not None:
                        it["library"] = _cached
        except Exception:
            pass
        if api_key and items:
            app_mod._load_drama_poster_disk_cache()
            language = str(drama_cfg.get("tmdb_language") or "zh-CN")
            key_digest = hashlib.sha256(api_key.encode()).hexdigest()
            for it in items:
                if it["poster"]:
                    continue
                aliases = tuple(a for a in (it.get("aliases") or []) if a)[:5]
                key = ("poster", key_digest, language, it["title"], it["media_type"], it["tmdb_id"], it["year"], aliases)
                cached = app_mod._cache_get(
                    app_mod._DRAMA_SUBSCRIPTIONS_CACHE, app_mod._DRAMA_SUBSCRIPTIONS_CACHE_LOCK, key, 6 * 3600
                )
                if cached is not None:
                    if cached.get("poster"):
                        it["poster"] = cached["poster"]
                    if cached.get("tmdb_id"):
                        it["tmdb_id"] = cached["tmdb_id"]
                    if cached.get("year") and not it["year"]:
                        it["year"] = cached["year"]
                    if cached.get("media_type"):
                        it["media_type"] = cached["media_type"]
                    if cached.get("tmdb_url"):
                        it["tmdb_url"] = cached["tmdb_url"]
                else:
                    app_mod._queue_poster_prefetch(
                        key, api_key, language, it["title"], it["media_type"], it["tmdb_id"], it["year"], aliases
                    )
        return jsonify(
            success=True,
            items=items,
            source="local",
            source_label="追剧总名单",
            source_tags=merged["source_tags"],
            message="",
            tmdb_configured=bool(api_key),
        )

    @flask_app.route("/api/drama_calendar/library_status", methods=["POST"])
    @app_mod.login_required
    def drama_subscription_library_status():
        payload = request.get_json(silent=True) or {}
        items = payload.get("items") if isinstance(payload, dict) else None
        if not isinstance(items, list) or len(items) > 200 or any(not isinstance(item, dict) for item in items):
            return jsonify(success=False, message="订阅列表格式错误"), 400
        cleaned = [{
            "media_type": app_mod.drama_subscriptions.media_type(item.get("media_type")),
            "tmdb_id": app_mod.drama_subscriptions.positive_int(item.get("tmdb_id")),
            "season": app_mod.drama_subscriptions.positive_int(item.get("season")),
            "total_episode": min(10000, app_mod.drama_subscriptions.positive_int(item.get("total_episode"))),
            "title": str(item.get("title") or "").strip()[:200],
        } for item in items]
        config = app_mod.load_config()
        emby_cfg = (config.get("drama_calendar") or {}).get("emby_gap_fill") or {}
        base_url = str(emby_cfg.get("base_url") or "").strip().rstrip("/")
        api_key = str(emby_cfg.get("api_key") or "").strip()
        states = {}
        if not base_url or not api_key:
            for item in cleaned:
                states[app_mod.drama_subscriptions.library_key(item)] = {
                    "state": "unknown",
                    "label": "Emby 未配置",
                    "episodes": [],
                    "count": 0,
                }
            return jsonify(success=True, states=states)
        signature = hashlib.sha256(
            json.dumps([base_url, api_key, emby_cfg.get("user_id"), emby_cfg.get("path_prefixes") or ""]).encode()
        ).hexdigest()
        app_mod._load_drama_poster_disk_cache()
        for item in cleaned:
            key = app_mod.drama_subscriptions.library_key(item)
            cache_key = ("emby-library", signature, key)
            cached = app_mod._cache_get(
                app_mod._DRAMA_SUBSCRIPTIONS_CACHE, app_mod._DRAMA_SUBSCRIPTIONS_CACHE_LOCK, cache_key, 300
            )
            if cached is not None:
                states[key] = cached
            else:
                states[key] = {"state": "unknown", "label": "等待调度自动刷新", "episodes": [], "count": 0}
        return jsonify(success=True, states=states, pending=0)

    @flask_app.route("/api/drama_calendar/subscription_poster")
    @app_mod.login_required
    def drama_subscription_poster():
        drama_cfg = app_mod.load_config().get("drama_calendar") or {}
        api_key = str(drama_cfg.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()
        language = str(drama_cfg.get("tmdb_language") or "zh-CN")
        title = str(request.args.get("title") or "").strip()[:200]
        kind = app_mod.drama_subscriptions.media_type(request.args.get("media_type"))
        tmdb_id = app_mod.drama_subscriptions.positive_int(request.args.get("tmdb_id"))
        year = str(request.args.get("year") or "").strip()
        year = year if re.fullmatch(r"\d{4}", year) else ""
        try:
            aliases = [str(a or "").strip()[:200] for a in (json.loads(request.args.get("aliases") or "[]") or [])]
            aliases = tuple(a for a in aliases if a)[:5]
        except Exception:
            aliases = ()
        if not title and not (kind and tmdb_id):
            return jsonify(success=False, message="缺少订阅名称"), 400
        if not api_key:
            return jsonify(
                success=True, poster="", tmdb_id=0, tmdb_url="", media_type=kind, year=year, message="未配置 TMDB API Key"
            )
        app_mod._load_drama_poster_disk_cache()
        key = ("poster", hashlib.sha256(api_key.encode()).hexdigest(), language, title, kind, tmdb_id, year, aliases)
        cached = app_mod._cache_get(
            app_mod._DRAMA_SUBSCRIPTIONS_CACHE, app_mod._DRAMA_SUBSCRIPTIONS_CACHE_LOCK, key, 6 * 3600
        )
        if cached is not None:
            return jsonify(success=True, **cached)
        queued = app_mod._queue_poster_prefetch(key, api_key, language, title, kind, tmdb_id, year, aliases)
        return jsonify(
            success=True,
            poster="",
            tmdb_id=0,
            tmdb_url="",
            media_type=kind,
            year=year,
            message="海报加载中" if queued else "暂无匹配海报",
            pending=bool(queued),
        )

    @flask_app.route("/api/drama_calendar/blacklist", methods=["GET", "POST"])
    @app_mod.login_required
    def drama_subscription_blacklist():
        """追剧黑名单：拉黑的标题/tmdbid 不再被任何来源刷新回名单，直到移出黑名单。"""
        data = app_mod.drama_library.load_library(app_mod.DRAMA_LIBRARY_FILE)
        if request.method == "GET":
            entries = [e for e in (data.get("blacklist") or []) if isinstance(e, dict)]
            return jsonify(
                success=True,
                items=[{
                    "title": str(e.get("title") or ""),
                    "tmdb_id": e.get("tmdbid") or 0,
                    "media_type": e.get("media_type") or "",
                    "added_at": e.get("added_at") or "",
                } for e in entries],
            )
        payload = request.get_json(silent=True) or {}
        action = str(payload.get("action") or "").strip().lower()
        title = str(payload.get("title") or "").strip()[:200]
        tmdb_id = app_mod.drama_subscriptions.positive_int(payload.get("tmdb_id"))
        media_type = app_mod.drama_subscriptions.media_type(payload.get("media_type"))
        if not title:
            return jsonify(success=False, message="缺少标题"), 400
        if action == "add":
            app_mod.drama_library.add_to_blacklist(data, title, tmdbid=tmdb_id, media_type=media_type)
            removed = app_mod.drama_library.remove_items(data, titles=[title], tmdbids=[tmdb_id] if tmdb_id else None)
            if not app_mod.drama_library.save_library(data, app_mod.DRAMA_LIBRARY_FILE):
                return jsonify(success=False, message="写入 drama_library.json 失败"), 500
            if removed:
                try:
                    app_mod._sync_removed_titles_to_moviepilot(
                        [str(it.get("title") or "") for it in removed],
                        (app_mod.load_config().get("drama_calendar") or {}),
                        trigger="blacklist",
                    )
                except Exception:
                    pass
            app_mod._append_drama_calendar_log([
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [INFO] [DRAMA][BLACKLIST] 拉黑「{title}」，同步移除名单 {len(removed)} 项"
            ])
            return jsonify(
                success=True,
                removed=len(removed),
                message=f"已将「{title}」加入黑名单" + ("，并从名单移除" if removed else ""),
            )
        if action == "remove":
            removed = app_mod.drama_library.remove_from_blacklist(data, title=title, tmdbid=tmdb_id or None)
            if not removed:
                return jsonify(success=False, message="黑名单里找不到该条目"), 404
            if not app_mod.drama_library.save_library(data, app_mod.DRAMA_LIBRARY_FILE):
                return jsonify(success=False, message="写入 drama_library.json 失败"), 500
            app_mod._append_drama_calendar_log([
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [INFO] [DRAMA][BLACKLIST] 「{title}」移出黑名单"
            ])
            return jsonify(success=True, message=f"「{title}」已移出黑名单，后续来源刷新可重新入库")
        return jsonify(success=False, message="不支持的 action"), 400

    @flask_app.route("/api/drama_calendar/tmdb_search")
    @app_mod.login_required
    def drama_subscription_tmdb_search():
        """手动添加订阅的 TMDB 候选搜索：同步请求但结果集小（top 8），只在弹窗输入时触发。"""
        drama_cfg = app_mod.load_config().get("drama_calendar") or {}
        api_key = str(drama_cfg.get("tmdb_api_key") or os.environ.get("TMDB_API_KEY") or "").strip()
        language = str(drama_cfg.get("tmdb_language") or "zh-CN")
        query = str(request.args.get("query") or "").strip()[:100]
        kind = app_mod.drama_subscriptions.media_type(request.args.get("media_type"))
        if not query:
            return jsonify(success=False, message="缺少搜索词"), 400
        if not api_key:
            return jsonify(success=False, message="未配置 TMDB API Key"), 400
        cache_key = ("tmdb-search", hashlib.sha256(api_key.encode()).hexdigest(), language, query, kind or "multi")
        cached = app_mod._cache_get(app_mod._DRAMA_MISC_CACHE, app_mod._DRAMA_MISC_CACHE_LOCK, cache_key, 3600)
        if cached is not None:
            return jsonify(success=True, results=cached)
        candidates = []
        try:
            path = f"search/{kind or 'multi'}"
            resp = app_mod._requests_get(
                f"https://api.themoviedb.org/3/{path}",
                params={"api_key": api_key, "language": language, "query": query, "include_adult": "false"},
                timeout=10,
                proxy_scope="service",
            )
            if resp.status_code != 200:
                return jsonify(success=False, message="TMDB 暂时不可用"), 502
            for item in (resp.json() or {}).get("results") or []:
                if not isinstance(item, dict):
                    continue
                item_kind = kind or app_mod.drama_subscriptions.media_type(item.get("media_type"))
                if item_kind not in ("movie", "tv"):
                    continue
                title = str(item.get("name") or item.get("title") or "").strip()
                if not title:
                    continue
                candidates.append({
                    "tmdb_id": app_mod.drama_subscriptions.positive_int(item.get("id")),
                    "media_type": item_kind,
                    "title": title,
                    "original_title": str(item.get("original_name") or item.get("original_title") or "").strip(),
                    "year": str(item.get("first_air_date") or item.get("release_date") or "")[:4],
                    "poster": app_mod.drama_subscriptions.tmdb_poster(item.get("poster_path")),
                    "overview": str(item.get("overview") or "").strip()[:120],
                })
                if len(candidates) >= 8:
                    break
        except (ValueError, TypeError, AttributeError, OSError):
            return jsonify(success=False, message="TMDB 暂时不可用"), 502
        app_mod._cache_set(app_mod._DRAMA_MISC_CACHE, app_mod._DRAMA_MISC_CACHE_LOCK, cache_key, candidates, max_items=256, ttl=3600)
        return jsonify(success=True, results=candidates)

    @flask_app.route("/api/drama_calendar/manual_add", methods=["POST"])
    @app_mod.login_required
    def drama_subscription_manual_add():
        """手动添加订阅：选定 TMDB 候选后入名单（source=manual）。黑名单条目会被拦截。"""
        payload = request.get_json(silent=True) or {}
        title = str(payload.get("title") or "").strip()[:200]
        tmdb_id = app_mod.drama_subscriptions.positive_int(payload.get("tmdb_id"))
        media_type = app_mod.drama_subscriptions.media_type(payload.get("media_type"))
        year = str(payload.get("year") or "").strip()
        year = year if re.fullmatch(r"\d{4}", year) else ""
        category = str(payload.get("category") or "").strip()
        if not category and media_type == "movie":
            category = "movie"
        if not title:
            return jsonify(success=False, message="缺少名称"), 400
        data = app_mod.drama_library.load_library(app_mod.DRAMA_LIBRARY_FILE)
        if app_mod.drama_library.is_blacklisted(data, title, tmdb_id):
            return jsonify(success=False, message=f"「{title}」在黑名单里，请先在黑名单面板恢复后再添加"), 409
        item, created = app_mod.drama_library.upsert_item(
            data,
            title,
            tmdbid=tmdb_id or None,
            media_type=media_type or None,
            category=category or None,
            year=year,
            source="manual",
            status=app_mod.drama_library.STATUS_ONGOING if tmdb_id else app_mod.drama_library.STATUS_PENDING,
        )
        if item is None:
            return jsonify(success=False, message=f"「{title}」在黑名单里，请先在黑名单面板恢复后再添加"), 409
        if not app_mod.drama_library.save_library(data, app_mod.DRAMA_LIBRARY_FILE):
            return jsonify(success=False, message="写入 drama_library.json 失败"), 500
        app_mod._append_drama_calendar_log([
            f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [INFO] [DRAMA][MANUAL-ADD] {'新增' if created else '更新'}「{item.get('title')}」tmdbid={item.get('tmdbid')}"
        ])
        if created:
            try:
                threading.Thread(
                    target=app_mod._sync_added_titles_to_moviepilot,
                    args=([str(item.get("title") or "")], (app_mod.load_config().get("drama_calendar") or {})),
                    kwargs={"trigger": "manual-add"},
                    daemon=True,
                    name="drama-manual-add-mp-sync",
                ).start()
            except Exception:
                pass
        return jsonify(
            success=True,
            created=bool(created),
            item={
                "title": item.get("title"),
                "tmdb_id": item.get("tmdbid") or 0,
                "media_type": item.get("media_type") or "",
                "year": item.get("year") or "",
            },
            message=f"「{item.get('title')}」已加入名单" if created else f"「{item.get('title')}」已在名单，已补充信息",
        )

    @flask_app.route("/watch_calendar")
    @app_mod.login_required
    def watch_calendar():
        month = app_mod._watch_calendar_month(request.args.get("month") or "")
        return render_template("watch_calendar.html", initial_month=month["key"])

    @flask_app.route("/api/watch_calendar")
    @app_mod.login_required
    def watch_calendar_data():
        config = app_mod.load_config()
        force_refresh = str(request.args.get("refresh") or "").strip().lower() in ("1", "true", "yes", "on")
        payload = app_mod._build_watch_calendar_view(config, request.args.get("month") or "", force_refresh=force_refresh)
        return jsonify(payload)
