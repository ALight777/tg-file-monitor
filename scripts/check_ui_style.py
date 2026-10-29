#!/usr/bin/env python3
"""UI 样式守护脚本（三期重构引入）。

规则：
1. app/templates/*.html 禁止出现 <style> 块（页面样式放 app/static/pages/<模板名>.css）。
2. 模板行内 style="..." 属性禁止新增硬编码颜色（#hex / rgb()/rgba()），
   新样式必须使用 ui-tokens.css 的 --ui-* 令牌。
   现有违规列入 BASELINE 允许清单，只允许减少、不允许新增。

用法：python3 scripts/check_ui_style.py  （CI 或发版前自检，退出码非 0 即失败）
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "app" / "templates"

# 2026-10-29 基线：行内样式中已存在的硬编码颜色（文件 -> 允许的颜色值集合）。
# 只允许随清理减少；新增任何颜色都会失败。
BASELINE: dict[str, set[str]] = {
    "config.html": {"#8b5cf6", "#16b1ff", "#ffb400"},
    "file_config.html": {"#8b5cf6", "#16b1ff", "#ffb400", "#ff4c51"},
    "file_global.html": {"#8b5cf6", "#16b1ff", "#ffb400", "#ff4c51"},
    "playback_proxy.html": {"#198754", "#dc3545"},
    "self_service_public.html": {
        "rgba(248, 250, 252, 0.95)", "#1f2937", "rgba(148, 163, 184, 0.35)",
    },
    "self_service_request.html": {
        "rgba(248, 250, 252, 0.95)", "#1f2937", "rgba(148, 163, 184, 0.35)", "#374151",
    },
    "telegram_rules.html": {"#496b86", "#0d9488", "#ea580c"},
}

COLOR_RE = re.compile(r"#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)")
STYLE_ATTR_RE = re.compile(r'style="([^"]*)"')


def main() -> int:
    errors: list[str] = []
    for tpl in sorted(TEMPLATES.glob("*.html")):
        src = tpl.read_text(encoding="utf-8")
        if "<style" in src:
            errors.append(
                f"{tpl.name}: 禁止 <style> 块，请放入 app/static/pages/{tpl.stem}.css"
            )
        found: set[str] = set()
        for m in STYLE_ATTR_RE.finditer(src):
            found.update(COLOR_RE.findall(m.group(1)))
        extra = found - BASELINE.get(tpl.name, set())
        if extra:
            errors.append(
                f"{tpl.name}: 行内样式新增硬编码颜色 {sorted(extra)}，请改用 --ui-* 令牌"
            )
    if errors:
        print("UI 样式守护检查失败：")
        for e in errors:
            print(" -", e)
        return 1
    print("UI 样式守护检查通过：无 <style> 块、无新增硬编码颜色。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
