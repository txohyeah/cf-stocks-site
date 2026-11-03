#!/usr/bin/env python3
"""季度聪明钱报告合并：把 CLI 生成的报告内容并入 web/ 外壳（保护站点导航/主题外壳）。

背景：smart-money CLI 模板的外壳停留在生成时的站点样式，而 web/*.html 是站点真源
（导航随站点演进：/macro、/qoq、/q3 等）。10-28/11-03 两次白部署的根因就是
报告写进 dist/ 后被 build.py 用 web/ 旧源覆盖。本脚本是季度管线的固定一步：
CLI --html 输出到临时文件 → 本脚本并入 web/smart-money.html → build.py → deploy。

用法：python3 scripts/merge_smart_money.py <CLI生成的html路径> <报告期YYYYMMDD>

断言（防呆）：
- 新报告内容必须包含「报告期 <季度末>」，否则疑似旧数据，拒绝合并
- 合并后外壳导航标记（/q3、/qoq、/macro、aria-label）必须齐全，防外壳倒退
- <title> 的报告期同步更新
"""
import re
import sys

H2_NEUTRAL = '<h2>🧠 聪明钱市场大方向报告</h2>'  # CLI 模板带 emoji，站点 h2 已中性化（10-26 契约）
NAV_MARKERS = ('href="/q3"', 'href="/qoq"', 'href="/macro"', 'aria-label')


def die(msg: str) -> None:
    print(f'❌ {msg}')
    sys.exit(1)


def main() -> None:
    if len(sys.argv) != 3:
        die(f'用法: {sys.argv[0]} <CLI生成的html路径> <报告期YYYYMMDD>')
    new_path, quarter = sys.argv[1], sys.argv[2]
    if not re.fullmatch(r'\d{8}', quarter):
        die(f'报告期格式错误: {quarter}')
    new = open(new_path, encoding='utf-8').read()
    web = open('web/smart-money.html', encoding='utf-8').read()

    m = re.search(r'<main class="container">.*?</main>', new, re.S)
    w = re.search(r'<main class="container">.*?</main>', web, re.S)
    if not m or not w:
        die('未找到 <main class="container">…</main> 内容段')
    content = m.group(0)
    if f'报告期 {quarter}' not in content:
        die(f'新报告内容不含「报告期 {quarter}」，疑似旧数据，拒绝合并')
    content = content.replace(H2_NEUTRAL, '<h2>聪明钱市场大方向报告</h2>')

    out = web[:w.start()] + content + web[w.end():]
    out = re.sub(r'(<title>聪明钱分析报告 · )\d{8}', rf'\g<1>{quarter}', out)
    for marker in NAV_MARKERS:
        if marker not in out:
            die(f'合并后外壳导航标记丢失: {marker}（外壳被倒退覆盖？）')
    if f'· {quarter} ·' not in out:
        die('<title> 报告期更新失败')
    open('web/smart-money.html', 'w', encoding='utf-8').write(out)
    print(f'✅ 已合并：web/smart-money.html 报告期={quarter}，外壳导航保留（{len(out)} 字节）')


if __name__ == '__main__':
    main()
