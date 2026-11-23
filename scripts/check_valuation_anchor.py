#!/usr/bin/env python3
"""只读估值主锚 E1–E11 检查；红灯退出 1。--site-db 可读本地备份快照。"""
import argparse
import datetime
import json
import math
import re
import sqlite3
from collections import Counter
from check_range_consistency import one, STOCK_DB, connect_market

# 2026-10-30：1.2 给相对市场 20% 的正常带，2.0 以上标记放大假设，
# 是审阅阈值而非公允价值结论。寒武纪 PS30/实际50.2921=0.5965，
# 原行业 cap=8 却报红；禁止恢复行业 cap，也不能用粗行业分位替代。
PS_NORMAL_RATIO = 1.2
PS_AMPLIFIED_RATIO = 2.0
# 1.5 在 E2 红线前先审口径：相对市场放大超过50%且存在分部线索，
# 就必须声明分母。飞龙 PS10/实际4.3022=2.3244，缺省全公司漏掉分部风险。
SCOPE_REVIEW_RATIO = 1.5
# PE>100 的盈利收益率低于1%，小分母使PE敏感，仅作提示，不强制改锚；
# 高PE也可能来自未来成长，不能像旧PS cap那样直接报红。
# 例如精测PE约510仅提示；寒武纪的旧PS误报说明倍数阈值不能替代口径审计。
PE_REVIEW_MULTIPLE = 100
BRANCH_BUSINESS = re.compile(r'分部|液冷|AI\s*电源|半导体业务|机器人', re.I)
RANGE = r'(\d+(?:\.\d+)?)\s*[-~～—–至]\s*(\d+(?:\.\d+)?)'
YI = re.compile(RANGE + r'\s*亿')
MULT = re.compile(r'(PS|PE)\s*(?:\([^)]*\))?\s*' + RANGE + r'\s*[x倍]?', re.I)
DENOM = re.compile(r'(营收|净利|归母|盈利)[^\d。；]{0,12}' + RANGE + r'\s*亿')


def payload(block):
    value = block.get('data_json', block)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {'text': value}
    return value if isinstance(value, dict) else {'text': text_of(value)}


def text_of(value):
    if isinstance(value, dict):
        return '\n'.join(text_of(v) for v in value.values())
    if isinstance(value, list):
        return ' | '.join(text_of(v) for v in value)
    return str(value)


def issue(check, evidence, severity='red', **extra):
    return dict(check=check, severity=severity, evidence=evidence, **extra)


def check_e1(blocks, stock=None):
    """Return red E1 issue dicts for one stock's valuation blocks (no I/O).

    blocks is an iterable of {id?, data_json: JSON string/dict}. It must contain
    the full valuation module, so table and prose can be compared across blocks.
    Each result has check, severity, evidence and optional block_id.
    """
    unique, seen_data, seen_text = [], set(), set()
    for block in blocks:
        data = payload(block)
        key = json.dumps(data, ensure_ascii=False, sort_keys=True)
        text_key = re.sub(r'^估值分析\s*\n', '', str(data.get('text', ''))).strip()
        if key in seen_data or (text_key and text_key in seen_text):
            continue
        seen_data.add(key)
        if text_key:
            seen_text.add(text_key)
        unique.append(block)
    blocks = unique
    texts = [(b.get('id'), text_of(payload(b)), bool(payload(b).get('rows'))) for b in blocks]
    assumptions = []
    for bid, text, is_table in texts:
        denoms = list(DENOM.finditer(text))
        for mult in MULT.finditer(text):
            valid = [d for d in denoms if (mult[1].upper() == 'PS') == (d[1] == '营收')]
            if valid:
                d = min(valid, key=lambda d: abs(d.start() - mult.start()))
                a, b, x, y = map(float, (d[2], d[3], mult[2], mult[3]))
                assumptions.append((a, b, x, y, {a*x, a*y, b*x, b*y}))
    fair, fair_prices = [], []
    for block in blocks:
        for row in payload(block).get('rows', []):
            if isinstance(row, list) and row and re.search(r'合理区|合理\s*(?:市值|PS|PE|价格|价)', str(row[0]), re.I):
                for cell in row[1:]:
                    for m in YI.finditer(str(cell)):
                        fair.append((float(m[1]), float(m[2])))
                    fair_prices.extend((float(m[1]), float(m[2])) for m in re.finditer(RANGE + r'\s*元', str(cell)))
    out = []
    for lo, hi in fair:
        if assumptions and not any(all(any(abs(v-p) <= max(abs(p), 1)*.01 for p in ass[4]) for v in (lo, hi)) for ass in assumptions):
            ass = assumptions[0]
            out.append(issue('E1', '档位端点 %g/%g 不属于 {%s}；营收/利润 %g-%g × 倍数 %g-%g' % (lo, hi, ','.join('%g' % p for p in sorted(ass[4])), *ass[:4])))
        for bid, text, is_table in texts:
            # Tables are the reference, prose ranges are the claims to verify.
            if is_table:
                continue
            for m in YI.finditer(text):
                # Financial inputs and forecasts are not valuation claims.
                # An arrow explicitly changes the input's unit semantics to
                # its resulting market value (营收 X-Y 亿→市值范围).
                left = text[max(0, m.start()-12):m.start()]
                right = text[m.end():m.end()+12]
                clause_left = re.split(r'[。；;！!？?\n]', text[:m.start()])[-1]
                context = re.split(r'[。；;！!？?\n→⇒]', left)[-1] + re.split(r'[。；;！!？?\n→⇒]', right)[0]
                converted = bool(re.search(r'[→⇒]\s*$', clause_left)) and bool(MULT.search(clause_left) or re.search(r'市值|估值', clause_left))
                market_label = bool(re.search(r'(?:市值|估值|合理区(?:间)?)\s*[^。；;\d]{0,12}$', clause_left))
                if not converted and re.search(r'营收|收入|净利|归母|利润|毛利|capex|开支|订单', context, re.I):
                    continue
                # Distant subjects can carry through annual forecast lists;
                # without a market-value label there is no safe E1 claim.
                if not (converted or market_label):
                    continue
                if abs(float(m[2])-hi) > max(abs(hi), 1)*.01:
                    arithmetic = '; '.join('%g×%g=%g' % (a,b,a*b) for a,b in [(assumptions[0][0], assumptions[0][3]), (assumptions[0][1], assumptions[0][3])]) if assumptions else '无端点积假设'
                    out.append(issue('E1', '文案 %s亿：%g≠%g（文案上沿≠档位上沿）；%s' % (m.group(0)[:-1], float(m[2]), hi, arithmetic), block_id=bid))
    try:
        band = json.loads((stock or {}).get('ttm_buy_range') or '[]')
        stock_price = tuple(map(float, band)) if len(band) == 2 and (stock or {}).get('buy_range_type') == 'price' else None
    except (ValueError, TypeError):
        stock_price = None
    price_refs = set(fair_prices)
    # Several scenario/grade ranges do not identify one comparable main anchor.
    if len(price_refs) == 1:
        lo, hi = next(iter(price_refs))
        for bid, text, is_table in texts:
            if is_table:
                continue
            linked = bid is not None and str((stock or {}).get('range_case_id') or '') == str(bid)
            for m in re.finditer(RANGE + r'\s*元', text):
                pair = (float(m[1]), float(m[2]))
                # Numeric coincidence with an operation/target price in a
                # table is not a reference from that table to this block.
                if not linked and pair != stock_price:
                    continue
                if abs(pair[1]-hi) > max(abs(hi), 1)*.01:
                    out.append(issue('E1', '文案 %s：%g≠%g（已用价格区间上沿≠档位上沿）' % (m[0], pair[1], hi), block_id=bid))
    # Multiple tables or duplicate blocks must not multiply the same finding.
    return list({(r['check'], r['evidence']): r for r in out}.values())


def percentile(values, p):
    values = sorted(values)
    pos = (len(values)-1)*p
    i = int(pos)
    return values[i] + (values[min(i+1, len(values)-1)]-values[i])*(pos-i)


def industry_ps(conn, industry):
    """Latest market date, 2025 annual consolidated revenue, newest f_ann_date.

    daily_basic.total_mv is 万元; income.revenue is 元. Return code -> PS.
    """
    day = conn.execute('SELECT MAX(trade_date) FROM daily_basic').fetchone()[0]
    rows = conn.execute("SELECT s.ts_code,d.total_mv,i.revenue FROM stock_basic s JOIN daily_basic d ON d.ts_code=s.ts_code AND d.trade_date=? JOIN income i ON i.ts_code=s.ts_code AND i.end_date='20251231' WHERE s.industry=? AND i.report_type='1' ORDER BY i.f_ann_date DESC", (day, industry))
    out, seen = {}, set()
    for code, mv, rev in rows:
        if code in seen:
            continue
        seen.add(code)  # latest NULL must not silently fall back to an old filing
        if mv and rev and rev > 0:
            out[code] = mv*1e4/rev
    return out


def multiple_hits(text, legacy=False):
    """Yield the original match, metric, and both endpoints."""
    num = r'(\d+(?:\.\d+)?)'
    sep = r'[-~～—–至]'
    metric = r'(PS|PE)(?![A-Za-z])'
    qualifier = r'(?:\([^)]*\))?'
    comparator = r'[<>≤≥≈=：:]*'
    if not legacy:
        qualifier = r'(?:\([^\n)]*\)|（[^\n）]*）)?'
        comparator = r'[<>＜＞≤≥≈~=：:]*'
    space = r'\s*' if legacy else r'[^\S\r\n]*'
    values = num + '(?:' + space + sep + space + num + ')?'
    prefix = re.compile(r'(?<![A-Za-z])' + metric + space + qualifier + space
                        + comparator + space + values + space + r'[x倍]?', re.I)
    postfix = re.compile(values + space + '[x倍]' + space
                         + metric + ('' if legacy else qualifier), re.I)
    prefixes = [(m, m[1], m[2], m[3]) for m in prefix.finditer(text)]
    suffixes = [(m, m[3], m[1], m[2]) for m in postfix.finditer(text)]
    if not legacy:
        brackets = re.compile(r'(?<![A-Za-z])' + metric + space + r'\[' + space + num
                              + space + '[,，]' + space + num + space + r'\]', re.I)
        prefixes.extend((m, m[1], m[2], m[3]) for m in brackets.finditer(text))
        # A postfix parse can reuse the number from the preceding PE/PS claim.
        prefix_ends = {m.end() for m, _, _, _ in prefixes}
        suffixes = [hit for hit in suffixes
                    if not any(hit[0].start() < end <= hit[0].end() for end in prefix_ends)]
    for match, metric_name, first, second in prefixes + suffixes:
        lo, hi = sorted((float(first), float(second or first)))
        yield match, metric_name.upper(), lo, hi


def multiples(text):
    """Extract explicit PS/PE multiples with the original grouping semantics."""
    return [(name, hi) for _, name, _, hi in multiple_hits(text, legacy=True)]


SENTENCE_BREAK = re.compile(r'[。；;！？!?\r\n]|(?<!\d)\.|\.(?!\d)')
FORECAST = re.compile(r'(?<![0-9])(?:20)?\d{2}E(?![A-Za-z0-9])|预测|年化|远期|前瞻|\bforward\b', re.I)
PRICE = re.compile(r'(?<![\d.\-~～—–至])(\d+(?:\.\d+)?)\s*元(?![/／]\s*[吨股])')
TTM_MARK = re.compile(r'(?:PE|PS)\s*[(（]\s*TTM\s*[)）]', re.I)


def multiple_context(text, match):
    start = text.rfind('\n', 0, match.start()) + 1
    end = text.find('\n', match.end())
    line = text[start:] if end < 0 else text[start:end]
    left = text[max(start, match.start()-80):match.start()]
    right = text[match.end():min(start+len(line), match.end()+80)]
    if '|' not in line and '\t' not in line:
        left = SENTENCE_BREAK.split(left)[-1]
        right = SENTENCE_BREAK.split(right)[0]
    # The site's plain-text risk blocks put this heading on its own line.
    previous_start = text.rfind('\n', 0, start - 1) + 1 if start else 0
    heading = text[previous_start:start].strip().rstrip('：:')
    if heading == '风险提示' and match.start() - previous_start <= 80:
        left = heading + ' ' + left
    return left + match[0] + right, len(left)


def forecast_denominator(context, metric):
    label = r'营收|营业收入|收入' if metric == 'PS' else r'归母(?:净利润?)?|净利润?|盈利|利润'
    number = r'(\d+(?:\.\d+)?)'
    bounds = re.compile(r'(?:' + label + r')(?!率)[^\d。；;|→⇒×=，,]{0,12}(?:\|\s*)?'
                        + number + r'(?:\s*(?:亿(?:元)?)?\s*[-~～—–至]\s*'
                        + number + r')?\s*亿(?!美元|港元|欧元)')
    out = []
    for m in bounds.finditer(context):
        left = context[max(0, m.start() - 12):m.start()]
        if re.search(r'TTM\s*$', left, re.I):
            continue
        lo, hi = sorted((float(m[1]), float(m[2] or m[1])))
        if lo > 0:
            out.append((m, lo, hi))
    return out


def classify_multiple(context, offset, claim, metric):
    """Classify a multiple in the sentence or row returned by multiple_context."""
    if '风险提示' in context and re.search(r'透支|失真|PE\s*[(（]\s*TTM\s*[)）]\s*是谷底', context, re.I):
        return 'risk', '风险提示中的透支或谷底倍数'
    if re.search(r'作废|失真|不具参考性|仅作情绪温度计|TTM\s*口径滞后显贵', context):
        return 'void', '原文提示倍数作废或口径失真'
    if re.search(r'不适用\s*' + re.escape(claim), context, re.I):
        return 'void', '原文明确排除该倍数'
    if re.search(r'可上修至|乐观|悲观|若[^。；;|]*则|情景', context):
        return 'scenario', '情景假设'
    # “处合理区” reports a position; “合理 PE 35-45x” sets a band.
    target_context = context.replace('处合理区', '处')
    if (PRICE.search(context) and TTM_MARK.search(claim) and 'x' in claim.lower()
            and re.search(r'当前|现价|处|分位|位置', context)
            and not re.search(r'合理|目标|上修|给|档|建仓|区间上沿', target_context)):
        return 'snapshot', '含现价和带 x 的 TTM 倍数，描述当时估值位置'
    if FORECAST.search(context) or (
            re.search(r'给\s*$', context[:offset])
            and 'x' in claim.lower() and forecast_denominator(context, metric)):
        return 'forward', '含预测期、前瞻措辞或给倍数及预测分母'
    if TTM_MARK.search(claim) or re.search(r'合理|高估|低估|建仓|周期股|目标|给', context):
        return 'anchor_ttm', '显式 TTM 或区间措辞'
    return 'undefined', '缺口径线索，沿用原倍数规则'


def e2_scoped_texts(data, legacy=True):
    """Resolve scope inside this block; partition explicit segment tables by row."""
    text = text_of(data)
    context_text = text
    if not legacy and data.get('rows'):
        # Preserve the original scope detection and give each claim its own row.
        context_text = text_of(dict(data, rows='\n'.join(text_of(row) for row in data['rows'])))
    scope = data.get('scope')
    if scope in ('全公司', '分部', '期权'):
        return [(context_text, scope, 'scope 显式%s（data_json.scope）' % scope)]
    match = re.search(r'''scope\s*[:=：]\s*['"]?(全公司|分部|期权)''', text)
    if match:
        return [(context_text, match[1], 'scope 显式%s（文本：%s）' % (match[1], match[0]))]
    # A mere mention of a division/option is not a scope declaration.
    match = re.search(r'(?:^|[\n；;])\s*(?:(?:估值)?口径\s*[:：=]\s*(全公司|分部|期权)|((?:全公司|分部|期权))口径\s*[:：])', text)
    if match and ((match[1] or match[2]) == '全公司' or not re.search(r'全公司|公司整体|合计|总计', text)):
        scope = match[1] or match[2]
        return [(context_text, scope, 'scope 显式%s（文本：%s）' % (scope, match[0].strip()))]
    headers, rows = data.get('headers', []), data.get('rows', [])
    segment_header = bool(headers and re.fullmatch(r'板块|分部|业务板块|业务分部', str(headers[0]).strip()))
    # A named business-value column plus a separate 主业 base identifies
    # the priced component, rather than the whole listed company.
    component_value = any(re.fullmatch(r'(?!公司|整体|合计|总).+价值', str(h)) for h in headers) and bool(re.search(r'主业(?:底座|基座)|\+\s*主业', text_of(rows)))
    if rows and (segment_header or component_value):
        result = []
        for row in rows:
            row_text = text_of(row)
            whole = bool(re.search(r'全公司|公司整体|合计|总计|总市值|整体估值', row_text))
            scope = '全公司' if whole else '分部'
            result.append((row_text, scope, 'scope 显式%s（表头=%s；行=%s）' % (scope, '/'.join(map(str, headers)), text_of(row[0]) if isinstance(row, list) and row else row_text)))
        # Preserve non-table claims: never let a segment header exempt prose.
        extra = {k:v for k,v in data.items() if k not in ('headers', 'rows')}
        extra_text = text_of(extra)
        has_multiple = multiples(extra_text) if legacy else next(multiple_hits(extra_text), None)
        if has_multiple:
            result.append((extra_text, '全公司', 'scope 缺省按全公司（表格外文本）'))
        return result
    return [(context_text, '全公司', 'scope 缺省按全公司')]


def positive_number(value):
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def check_snapshot(context, metric, multiple, actual, **details):
    close = positive_number(actual.get('close'))
    market_value = positive_number(actual.get('total_mv'))
    actual_multiple = positive_number(actual.get(metric.lower() + '_ttm'))
    price_match = PRICE.search(context)
    price = positive_number(price_match[1]) if price_match else None
    if not actual_multiple or not multiple or not price:
        return None
    if metric == 'PE':
        # 股价 / PE is EPS, on the same per-share basis for both dates.
        if not close:
            return None
        implied, current = price / multiple, close / actual_multiple
    else:
        # A dated snapshot often uses the compact “价格 / 市值 / PS” notation.
        cap = re.search(r'(?:(?:总)?市值\s*[:：]?\s*|元\s*/\s*)(\d+(?:\.\d+)?)\s*亿'
                        r'|(\d+(?:\.\d+)?)\s*亿\s*(?:总)?市值', context)
        shares = positive_number(actual.get('total_share'))
        if not market_value or (not cap and not shares):
            return None
        snapshot_value = float(cap[1] or cap[2]) if cap else price * shares / 1e4
        implied, current = snapshot_value / multiple, market_value / 1e4 / actual_multiple
    deviation = abs(implied - current) / current
    if deviation <= .30 or math.isclose(deviation, .30, rel_tol=0, abs_tol=1e-12):
        return None

    price_deviation = abs(price - close) / close if close else None
    same_price = (price_deviation is not None and price_deviation < .10
                  and not math.isclose(price_deviation, .10, rel_tol=0, abs_tol=1e-12))
    if same_price:
        evidence = '同一价位但分母差 %.1f%%，疑似快照抄错 | block %s' % (deviation * 100, details['block_id'])
    else:
        evidence = '快照已过期 | block %s | %s 隐含分母=%g | 今日=%g | 偏差=%.1f%%' % (
            details['block_id'], metric, implied, current, deviation * 100)
    return issue('E9', evidence, 'yellow' if same_price else 'info',
                 implied_ttm_denominator=implied, actual_ttm_denominator=current,
                 deviation=deviation, price_deviation=price_deviation, **details)


def forecast_report_evidence(context, denominator, upper, metric, report, block_id):
    """Compare an annual estimate to the latest consolidated YTD for that year."""
    if not report:
        return None
    end_date, revenue, attributable_profit = report
    end_date = str(end_date)
    actual = positive_number(revenue if metric == 'PS' else attributable_profit)
    if actual is None or actual / 1e8 <= upper or not re.fullmatch(r'20\d{6}', end_date):
        return None

    # Attach the nearest preceding forecast year to the named input. An
    # unlabelled year or a different fiscal year cannot disprove the forecast.
    left = re.split(r'[，,；;。→⇒]', context[:denominator.start()])[-1]
    years = re.findall(r'(?<![0-9])(20\d{2}|\d{2})\s*(?:E(?![A-Za-z0-9])|年)', left, re.I)
    if not years or years[-1][-2:] != end_date[2:4]:
        return None
    qualifier = left + denominator[0]
    if re.search(r'扣非|经调整|调整后|分部|期权|年化|半年|季度|前三季|[HQ][1-4]|[1-4][HQ]|\d\s*月|累计',
                 qualifier, re.I):
        return None
    return '预测分母已被报表证伪 | block %s | 预测全年 %g 亿 | 已披露累计 %g 亿（end_date=%s）' % (
        block_id, upper, actual / 1e8, end_date)


def check_forward(context, offset, claim, metric, lo, hi, actual, scope, **details):
    candidates = forecast_denominator(context, metric)
    if not candidates:
        return issue('E10', 'forward 锚缺预测分母，待核 | block %s | %s'
                     % (details['block_id'], claim), 'info', **details)
    if scope != '全公司':
        return issue('E10', 'forward 锚 | block %s | scope 显式%s，按该口径复核'
                     % (details['block_id'], scope), 'info', **details)
    # Use the nearest named input of the right unit (profit for PE, sales for PS).
    denominator, denom_lo, denom_hi = min(candidates, key=lambda entry: min(
        abs(entry[0].start() - offset - len(claim)), abs(entry[0].end() - offset)))
    interval = (lo * denom_lo, hi * denom_hi)
    details.update(forecast_denominator_yi=(denom_lo, denom_hi), implied_market_value_yi=interval)
    contradicted = forecast_report_evidence(
        context, denominator, denom_hi, metric, actual.get('income_report'), details['block_id'])
    market_value = positive_number(actual.get('total_mv'))
    if market_value and interval[0]:
        current = market_value / 1e4
        # A quote inside the interval has zero deviation.
        nearest = max(interval[0], min(current, interval[1]))
        deviation = abs(current - nearest) / nearest
        details.update(actual_market_value_yi=current, deviation=deviation)
        evidence = ('forward 锚 | block %s | %s | 预测分母 %g-%g 亿 | 隐含市值 %g-%g 亿'
                    ' | 今日市值 %g 亿 | 偏差 %.1f%%') % (
                        details['block_id'], claim, denom_lo, denom_hi, *interval, current,
                        deviation * 100)
    else:
        evidence = 'forward 锚缺可比市值或有效倍数，待核 | block %s | %s' % (details['block_id'], claim)
    return issue('E10', contradicted or evidence, 'yellow' if contradicted else 'info', **details)


def check_e2_e7_e8(blocks, actual=None, legacy=False, kind_counts=None):
    """No I/O: use daily_basic actual multiples, never the E3 peer estimate.

    PS compares to ps_ttm; PE compares to pe_ttm for E7. Dividing a PE by
    a PS would itself mix denominators. E8 also uses pe_ttm, not pe_current.
    """
    actual = actual or {}
    reference = {'PS': positive_number(actual.get('ps_ttm')),
                 'PE': positive_number(actual.get('pe_ttm'))}
    prepared, independent = [], set()
    for block in blocks:
        data = payload(block)
        text = text_of(data)
        found = multiples(text)
        if found:
            # Copied blocks do not constitute two independent business anchors.
            independent.add(json.dumps(data, ensure_ascii=False, sort_keys=True))
        prepared.append((block, data, text, found))
    branch = len(independent) >= 2 or any(BRANCH_BUSINESS.search(text) for _, _, text, _ in prepared)
    out = []
    for block, data, _, _ in prepared:
        for text, scope, scope_source in e2_scoped_texts(data, legacy=legacy):
            if legacy:
                found = multiples(text)
            else:
                found = []
                for match, metric, lo, hi in multiple_hits(text):
                    context, offset = multiple_context(text, match)
                    claim = match[0].strip()
                    kind, reason = classify_multiple(context, offset, claim, metric)
                    if kind_counts is not None:
                        kind_counts[kind] += 1
                    if kind in ('anchor_ttm', 'undefined'):
                        found.append((metric, hi))
                        continue
                    details = dict(block_id=block.get('id'), kind=kind, reason=reason,
                                   multiple_kind=metric)
                    if kind == 'snapshot':
                        if scope == '全公司':
                            row = check_snapshot(context, metric, hi, actual, **details)
                            if row:
                                out.append(row)
                    elif kind == 'forward':
                        out.append(check_forward(context, offset, claim, metric, lo, hi, actual, scope, **details))
                    else:
                        out.append(issue('E11', '%s | block %s | %s'
                                         % (reason, block.get('id'), claim), 'info', **details))
            ps = [value for kind, value in found if kind == 'PS']
            # Keep the existing whole-company boundary: a declared segment PS
            # cannot be judged against the listed company's aggregate ps_ttm.
            if ps and scope == '全公司':
                if reference['PS'] is None:
                    out.append(issue('E2', '缺实际 ps_ttm，无法对拍', 'info'))
                else:
                    value = max(ps)
                    q = value / reference['PS']
                    severity = 'info' if q <= PS_NORMAL_RATIO else ('yellow' if q <= PS_AMPLIFIED_RATIO else 'red')
                    label = {'info': '正常', 'yellow': '成长溢价；需附分母口径、预测期及成长理由说明',
                             'red': '放大假设；须核验分母口径及假设依据'}[severity]
                    out.append(issue('E2', 'block %s | PS=%g | 实际ps_ttm=%g | q=%g | %s | %s' %
                                     (block.get('id'), value, reference['PS'], q, scope_source, label),
                                     severity, ps=value, actual_ps_ttm=reference['PS'], ratio=q,
                                     scope=scope, scope_source=scope_source, block_id=block.get('id')))
            if branch and '缺省按全公司' in scope_source:
                for kind in ('PS', 'PE'):
                    values = [value for name, value in found if name == kind]
                    if not values or reference[kind] is None:
                        continue
                    value = max(values)
                    q = value / reference[kind]
                    if q > SCOPE_REVIEW_RATIO:
                        # 分级（2026-10-30 韩立修正）：q>2 才够得上"疑似套错分母"，1.5-2 只是
                        # 成长溢价档缺声明；一律报红会把 69 条溢价噪音压过 15 条 E2 真红（红灯疲劳）。
                        amplified = q > PS_AMPLIFIED_RATIO
                        msg = ('倍数未声明分母口径，疑似用分部倍数乘全公司营收' if amplified
                               else '倍数高于市场且未声明分母口径（成长溢价档），建议补 scope 声明')
                        out.append(issue('E7', '%s | block %s | %s=%g | 实际%s_ttm=%g | q=%g | %s' %
                                         (msg, block.get('id'), kind, value, kind.lower(), reference[kind], q, scope_source),
                                         'red' if amplified else 'yellow',
                                         multiple_kind=kind, multiple=value, actual_multiple=reference[kind],
                                         ratio=q, scope=scope, scope_source=scope_source, block_id=block.get('id')))
    uses_pe = any(kind == 'PE' for _, _, _, found in prepared for kind, _ in found)
    if reference['PE'] is not None and reference['PE'] > PE_REVIEW_MULTIPLE and uses_pe:
        out.append(issue('E8', 'PE=%g>100，PE 锚可能失效，建议主锚改 PS（见 stocks.range_method）' % reference['PE'], 'info', pe_ttm=reference['PE']))
    # Dict insertion order preserves the input order; no unordered set output.
    return list({(r['check'], r['evidence']): r for r in out}.values())


def check_stock(stock, blocks, market=None, actual=None, legacy=False, kind_counts=None):
    val = [b for b in blocks if b['module_key'] == 'valuation']
    out = check_e1(val, stock)
    out.extend(check_e2_e7_e8(val, actual, legacy=legacy, kind_counts=kind_counts))
    if market is None:
        out.append(issue('E3', 'unknown：同行行情/行业数据不可用', 'yellow'))
    else:
        peers, ps = market
        if not peers or ps is None:
            out.append(issue('E3', 'unknown：行业截面或个股 PS 缺失', 'yellow'))
        if peers and ps is not None and ps > percentile(list(peers.values()), .75):
            out.append(issue('E3', '行业=%s | P75=%.2f | P90=%.2f | 个股PS=%.2f；E3 是位置参考，硬闸在 E2' % (stock.get('industry'), percentile(list(peers.values()), .75), percentile(list(peers.values()), .9), ps), 'yellow'))
    try:
        band = json.loads(stock.get('ttm_buy_range') or '[]')
    except ValueError:
        band = []
    for b in blocks:
        for hit in re.finditer(r'(?:目标价|摸高|看至|上看)[^\d。；]{0,8}(\d+(?:\.\d+)?)', text_of(payload(b))):
            if any(float(v) and abs(float(hit[1])/float(v)-1) < .02 for v in band):
                out.append(issue('E4', '疑似同源：%s 接近站点端点 %s' % (hit[0], band), 'yellow'))
    if band and any(b['module_key'] in ('risk', 'upgrade_downgrade') and re.search(r'✅\s*已触发', re.sub(r'[*_`]', '', text_of(payload(b)))) for b in blocks) and any(b.get('block_type') == 'callout' and payload(b).get('tone') == 'good' for b in val):
        out.append(issue('E5', '降级/风险 ✅ 已触发 + valuation tone=good + 非空区间'))
    try:
        valid_pe = float(stock.get('pe_current') or 0) > 0
    except (TypeError, ValueError):
        valid_pe = False
    if not valid_pe:
        out.append(issue('E6', '无有效PE(亏损或缺失)', 'info'))
    else:
        date = stock.get('pe_date') or ''
        try:
            age = (datetime.date.today()-datetime.datetime.strptime(date.replace('-', ''), '%Y%m%d').date()).days
            if age > 30:
                out.append(issue('E6', 'pe_date=%s 已过期 %d 天' % (date, age), 'yellow'))
        except ValueError:
            pass
    if stock.get('range_verified_at') and stock.get('range_stale_after') and stock['range_verified_at'] > stock['range_stale_after']:
        out.append(issue('E6', 'range_verified_at > range_stale_after', 'yellow'))
    return [dict(r, code=stock['code'], name=stock.get('name', '')) for r in out]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--json', nargs='?', const='-', default='')
    ap.add_argument('--codes', default='')
    ap.add_argument('--site-db', help='只读 SQLite 快照，缺省查询 D1')
    ap.add_argument('--stock-db', default=STOCK_DB)
    ap.add_argument('--legacy', action='store_true', help='使用原 E2/E7 倍数对拍规则')
    ap.add_argument('--strict', action='store_true', help='兼容显式严格检查；与默认相同，有红灯退出1')
    ap.add_argument('--industry-self-test', action='store_true')
    a = ap.parse_args()
    market = None
    try:
        market = connect_market(a.stock_db)
        market.execute('SELECT 1 FROM stock_basic LIMIT 1').fetchone()
    except sqlite3.Error as ex:
        market = None
        if a.industry_self_test:
            raise SystemExit('E3 自测不可用：%s' % ex)
        import sys
        print('E3 unavailable: 本地行情库不可读', file=sys.stderr)
    if a.industry_self_test:
        industries = [r[0] for r in market.execute("SELECT DISTINCT industry FROM stock_basic WHERE industry LIKE '%汽车配件%'")]
        peers = {}
        for ind in industries:
            peers.update(industry_ps(market, ind))
        if not peers:
            raise SystemExit('E3 自测失败：没有有效同行')
        med, p90 = percentile(list(peers.values()), .5), percentile(list(peers.values()), .9)
        print('汽车配件 | 有效 %d | 中位 %.2f | 90分位 %.2f' % (len(peers), med, p90))
        return int(len(peers) != 269 or abs(med/2.21-1) > .01 or abs(p90/6.50-1) > .01)
    if a.site_db:
        conn = sqlite3.connect('file:%s?mode=ro' % a.site_db, uri=True)
        conn.row_factory = sqlite3.Row
        query = lambda sql: [dict(r) for r in conn.execute(sql)]
    else:
        query = one
    stocks = query('SELECT * FROM stocks ORDER BY code')
    blocks = query('SELECT b.*,m.stock_code,m.module_key FROM module_blocks b JOIN stock_modules m ON m.id=b.module_id')
    wanted = set(a.codes.split(',')) if a.codes else None
    actuals = {}
    if market:
        columns = ['ts_code', 'trade_date', 'ps_ttm', 'pe_ttm']
        if not a.legacy:
            daily_columns = {row[1] for row in market.execute('PRAGMA table_info(daily_basic)')}
            columns.extend(name for name in ('close', 'total_mv', 'total_share') if name in daily_columns)
        sql = 'SELECT %s FROM daily_basic WHERE trade_date=(SELECT MAX(trade_date) FROM daily_basic)'
        for row in market.execute(sql % ','.join(columns)):
            actuals[row[0]] = dict(zip(columns[1:], row[1:]))
    income_sql = None
    income_columns = set()
    if market and not a.legacy:
        income_columns = {row[1] for row in market.execute('PRAGMA table_info(income)')}
        if {'ts_code', 'report_type', 'end_date'} <= income_columns:
            metrics = [name if name in income_columns else 'NULL' for name in ('revenue', 'n_income_attr_p')]
            order = ['end_date DESC'] + [name + ' DESC' for name in ('f_ann_date', 'ann_date')
                                         if name in income_columns]
            income_sql = ("SELECT end_date,%s FROM income WHERE ts_code=? AND report_type='1' "
                          "ORDER BY %s LIMIT 1") % (','.join(metrics), ','.join(order))
    results, peers_cache = [], {}
    kind_counts = None if a.legacy else Counter(dict.fromkeys(
        ('snapshot', 'anchor_ttm', 'forward', 'scenario', 'void', 'risk', 'undefined'), 0))
    for s in stocks:
        if wanted and s['code'] not in wanted:
            continue
        peer = None
        if market:
            row = market.execute('SELECT industry FROM stock_basic WHERE ts_code=?', (s['code'],)).fetchone()
            if row and row[0]:
                s['industry'] = row[0]
                if row[0] not in peers_cache:
                    peer_columns = {'ts_code', 'report_type', 'end_date', 'revenue', 'f_ann_date'}
                    peers_cache[row[0]] = (industry_ps(market, row[0])
                                           if a.legacy or peer_columns <= income_columns else {})
                peers = peers_cache[row[0]]
                peer = (peers, peers.get(s['code']))
        if income_sql:
            try:
                report = market.execute(income_sql, (s['code'],)).fetchone()
            except sqlite3.Error:
                report = None
            if report:
                actuals.setdefault(s['code'], {})['income_report'] = report
        results.extend(check_stock(s, [b for b in blocks if b['stock_code'] == s['code']], peer, actuals.get(s['code']),
                                   legacy=a.legacy, kind_counts=kind_counts))
    results.sort(key=lambda r: ({'red': 0, 'yellow': 1, 'info': 2}.get(r['severity'], 3), r['code'], r['check']))
    document = dict(rows=results, counts=dict(Counter(r['severity'] for r in results)), unavailable=[] if market else ['E3'])
    if kind_counts is not None:
        document['multiple_kind_counts'] = dict(kind_counts)
    if a.json != '-':
        print('严重度 | code | 检查 | 证据')
        for r in results:
            print('%s | %s | %s | %s' % ({'red': '🔴', 'yellow': '🟡', 'info': 'ℹ️'}.get(r['severity'], '?'), r['code'], r['check'], r['evidence']))
        print('汇总：' + json.dumps(document['counts'], ensure_ascii=False))
    if a.json:
        rendered = json.dumps(document, ensure_ascii=False, indent=2)
        if a.json == '-':
            print(rendered)
        else:
            with open(a.json, 'w') as f:
                f.write(rendered+'\n')
    return int(any(r['severity']=='red' for r in results))


if __name__ == '__main__':
    raise SystemExit(main())
