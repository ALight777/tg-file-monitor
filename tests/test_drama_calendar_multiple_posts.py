import datetime
import json
import sys
from unittest.mock import patch

import pytest

from scripts import update_drama_calendar_env as drama


HOME = "https://blog.example/"
OLD = HOME + "2026-09-01-calendar.html"
NEW = HOME + "2026-10-10-calendar.html"
HOME_HTML = f'''
<a href="{NEW}"><span>今日追剧日历</span></a>
<a href="{NEW}#details">追剧日历重复链接</a>
<a href="/2026-09-01-calendar.html">往期追剧日历</a>
<a href="/2026-10-09-news.html">其他文章</a>
<a href="/category/calendar">追剧日历分类</a>
<a href="javascript:alert(1)">追剧日历</a>
'''
PAGES = {
    HOME: HOME_HTML,
    OLD: "<p>《共同剧》上线</p><p>《旧页独有剧》开播</p>",
    NEW: "<p>《共同剧》更新至大结局</p><p>《新页独有剧》上线</p>",
}


def test_discovers_all_articles_and_deduplicates_relative_and_fragment_links():
    assert drama.find_calendar_post_urls(HOME_HTML, HOME) == [NEW, OLD]
    assert drama.find_latest_calendar_post_url(HOME_HTML, HOME) == NEW
    with pytest.raises(RuntimeError, match="未在首页找到"):
        drama.find_calendar_post_urls("<p>无文章</p>", HOME)


def test_explicit_urls_accept_multiline_and_preserve_url_query_commas():
    assert drama.parse_calendar_post_urls(f" {NEW}\r\n\n{OLD}\n{NEW}#part ") == [NEW, OLD]
    assert drama.parse_calendar_post_urls(NEW) == [NEW]
    assert drama.parse_calendar_post_urls(" \n ") == []
    query_url = NEW + "?tags=one,two&x=1"
    assert drama.parse_calendar_post_urls(query_url) == [query_url]
    with pytest.raises(ValueError, match="每行填写一个"):
        drama.parse_calendar_post_urls(f"{NEW} {OLD}")
    with pytest.raises(ValueError, match="指定文章 URL 无效"):
        drama.parse_calendar_post_urls("file:///tmp/article")


@pytest.mark.parametrize("urls", [[OLD, NEW], [NEW, OLD]])
def test_merge_uses_newer_article_state_regardless_of_input_order(urls):
    with patch.object(drama, "fetch_text", side_effect=PAGES.__getitem__):
        titles, _, states, _ = drama.fetch_calendar_posts(
            urls, ["上线", "开播"], ["完结", "大结局"], ["未完结"],
        )
    assert len(titles) == 3
    assert set(titles) == {"共同剧", "旧页独有剧", "新页独有剧"}
    assert states["共同剧"]["finished"] is True
    assert states["共同剧"]["finished_date"] == datetime.date(2026, 10, 10)


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_main_merges_multiple_pages_for_preview_and_write(tmp_path, explicit, dry_run):
    target = tmp_path / "drama_library.json"
    target.write_text('{"version":1,"items":[]}', encoding="utf-8")
    dump = tmp_path / "sources.json"
    argv = [
        "calendar", "--source", "calendar", "--home-url", HOME,
        "--drama-library-file", str(target), "--state-file", str(tmp_path / "state.json"),
        "--tmdb-cache-file", str(tmp_path / "cache.json"),
        "--dump-source-titles", str(dump), "--finish-detect-mode", "keyword",
        "--remove-finished-after-days", "-1", "--no-short-drama-online-verify",
    ]
    if explicit:
        argv.extend(["--post-url", f"{OLD}\n{NEW}\n{OLD}"])
    if dry_run:
        argv.append("--dry-run")
    original = target.read_bytes()
    with patch.object(sys, "argv", argv), patch.object(drama, "fetch_text", side_effect=PAGES.__getitem__) as fetch:
        assert drama.main() == 0
    assert [call.args[0] for call in fetch.call_args_list] == ([OLD, NEW] if explicit else [HOME, NEW, OLD])
    assert set(json.loads(dump.read_text())["calendar"]) == {"共同剧", "旧页独有剧", "新页独有剧"}
    if dry_run:
        assert target.read_bytes() == original
    else:
        items = json.loads(target.read_text())["items"]
        titles = [item["title"] for item in items]
        assert all(titles.count(title) == 1 for title in ("共同剧", "旧页独有剧", "新页独有剧"))


def test_failed_page_aborts_without_writing_partial_whitelist(tmp_path):
    target = tmp_path / "drama_library.json"
    original = '{"version":1,"items":[{"title":"原有剧","tmdbid":null,"media_type":"tv","category":"tv","year":"","sources":["calendar"],"aliases":[],"added_at":"","status":"ongoing","finished_at":null}]}'
    target.write_text(original, encoding="utf-8")
    state = tmp_path / "state.json"
    argv = [
        "calendar", "--source", "calendar", "--post-url", f"{OLD}\n{NEW}",
        "--drama-library-file", str(target), "--state-file", str(state),
        "--finish-detect-mode", "keyword", "--no-short-drama-online-verify",
    ]
    with patch.object(sys, "argv", argv), patch.object(drama, "fetch_text", side_effect=[PAGES[OLD], RuntimeError("timeout")]):
        assert drama.main() == 1
    # 抓取护栏生效后脚本可能重新落盘（格式化），但必须不写任何部分结果：
    # 原有条目及其来源标签原样保留，失败页的新剧名绝不入库。
    items = json.loads(target.read_text())["items"]
    assert [item["title"] for item in items] == ["原有剧"]
    assert items[0]["sources"] == ["calendar"]
    assert not state.exists()


def test_settings_form_preserves_multiline_urls():
    import app.app as app_module

    client = app_module.app.test_client()
    with client.session_transaction() as session:
        session["logged_in"] = True
    urls = f"{NEW}\r\n{OLD}"
    with (
        patch.object(app_module, "load_config", return_value={"drama_calendar": {}}),
        patch.object(app_module, "save_config") as save,
        patch.object(app_module, "_ensure_drama_scheduler_started"),
        patch.object(app_module, "_ensure_emby_gap_fill_scheduler_started"),
    ):
        response = client.post("/drama_calendar", data={
            "action": "update_drama_calendar_settings",
            "drama_source": "calendar", "drama_post_url": urls,
        })
    assert response.status_code == 302
    assert save.call_args.args[0]["drama_calendar"]["post_url"] == urls
    # 检查新增多行输入框所在模板可以编译。
    app_module.app.jinja_env.get_template("drama_calendar.html")


def test_dated_premiere_lists_extract_bold_titles_without_book_brackets():
    page = '''
    <p>【定档追剧简述】以下按开播日期整理；《谁在撒谎》仅标注10月。</p>
    <h2>10月9日</h2><ul>
      <li><strong>Doctor X：白色黑手党时代</strong>：韩国，SBS</li>
      <li><strong>闹鬼酒店 第二季</strong>：美国，Netflix</li>
    </ul>
    <h2>10月，具体日期未定</h2>
    <ul><li><strong>谁在撒谎</strong>：韩国，MBC</li></ul>
    <h2>相关链接</h2><ul><li><strong>非剧名</strong>：关于本站</li></ul>
    '''
    with patch.object(drama, "fetch_text", return_value=page):
        titles, _, states, _ = drama.fetch_calendar_posts(
            [NEW], ["上线", "开播"], ["完结", "大结局"], ["未完结"],
        )
    assert titles == ["谁在撒谎", "Doctor X：白色黑手党时代", "闹鬼酒店"]
    assert states["Doctor X：白色黑手党时代"]["reference_date"] == datetime.date(2026, 10, 9)
    assert not states["闹鬼酒店"]["finished"]


def test_ordinary_bold_lists_are_not_treated_as_premieres():
    page = '<h2>推荐阅读</h2><ul><li><strong>友情链接</strong>：某网站</li></ul>'
    assert drama.calendar_html_to_text(page) == drama.strip_html(page)


def test_list_normalization_preserves_short_drama_filtering_and_custom_keywords():
    page = '''
    <h2>10月9日</h2><ul><li><strong>《长剧甲》</strong>：日本</li></ul>
    <h2>网络短剧追更日历</h2><h3>10月10日</h3>
    <ul><li><strong>短剧乙</strong>：中国大陆</li></ul>
    '''
    text = drama.calendar_html_to_text(page)
    titles, _, _, short = drama._extract_calendar_title_states_with_short_drama_skips(
        text, ["开播"], datetime.date(2026, 10, 10), ["完结"], ["未完结"],
    )
    assert titles == ["长剧甲"]
    assert short == ["短剧乙"]
    titles, _, _, _ = drama._extract_calendar_title_states_with_short_drama_skips(
        text, ["仅限自定义关键词"], None, ["完结"], ["未完结"],
    )
    assert titles == []


def test_default_migration_fills_post_url_and_clears_air_statuses():
    from app.app import _apply_drama_calendar_default_migration

    cfg = {
        "home_url": "https://blog.922928.de/",
        "post_url": "",
        "mp_ranking_air_statuses": "airing,upcoming",
    }
    _apply_drama_calendar_default_migration(cfg)
    assert cfg["post_url"] == (
        "https://blog.922928.de/upcoming-tmdb/\n"
        "https://blog.922928.de/zhuiju-rili/"
    )
    assert cfg["mp_ranking_air_statuses"] == ""


def test_default_migration_respects_user_edits():
    from app.app import _apply_drama_calendar_default_migration

    # 用户已填 post_url：不覆盖
    cfg = {"home_url": "https://blog.922928.de/", "post_url": "https://blog.922928.de/custom/",
           "mp_ranking_air_statuses": "airing,upcoming"}
    _apply_drama_calendar_default_migration(cfg)
    assert cfg["post_url"] == "https://blog.922928.de/custom/"
    assert cfg["mp_ranking_air_statuses"] == ""  # 状态仍是旧默认，照常迁移

    # 用户改过 home_url：post_url 不迁移；状态非旧默认也不碰
    cfg = {"home_url": "https://blog.922928.de/other/", "post_url": "",
           "mp_ranking_air_statuses": "airing"}
    _apply_drama_calendar_default_migration(cfg)
    assert cfg["post_url"] == ""
    assert cfg["mp_ranking_air_statuses"] == "airing"
