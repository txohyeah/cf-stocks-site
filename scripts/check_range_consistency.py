#!/usr/bin/env python3
"""站点 ttm_buy_range ↔ 估值模块档位表 一致性检查（只读）。

背景：站点每只票的「便宜线/贵线」应等于其估值模块档位表的「合理区」两端。
历史上有三类错：①口径标错（数值是 A 口径、单位记成 B）②区间过期 ③对齐的是旧口径行。

本脚本把模块档位表的合理区换算到站点口径后比对；低估线↔高估线拼接仅作存疑诊断，不可派生：
    一致           0.85 ≤ 两项比率 ≤ 1.18
    站点偏高(假便宜) 任一比率 > 1.18  → 会把贵区当便宜区，危险
    站点偏保守      比率 < 0.85       → 只会少报便宜，不危险
    无法换算        缺 BPS/PE/流通股等换算要素
    无档位表        模块里没有可解析的合理区

单位识别（模块档位表第二列）：
    含「元」→ price；含 PE/倍 → pe；含「亿」且含「市值」→ mv（须换算成价格再比）
换算桥：price = pe × (现价/PE_ttm)；price = 市值 / 总股本；pb = price / BPS，BPS = 现价/PB。

用法：
    /home/application/stock-analytics/venv/bin/python scripts/check_range_consistency.py
    ... --json out.json   # 另存结果
"""
import argparse
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cf_d1  # noqa: E402

STOCK_DB = '/home/application/stock-analytics/data/stock.db'
FAIR_KEY = re.compile(r'合理市值|合理\s*(?:PS|PE)|合理价格|合理价', re.I)
WAIVER_DIR = os.path.join(os.path.dirname(HERE), 'data', 'waivers')
NUM = re.compile(r'(\d+(?:\.\d+)?)')


def connect_market(path=STOCK_DB):
    """Read-only SQLite; immutable fallback only when no WAL exists.

    Some read-only sandboxes prohibit SQLite's rollback-mode sidecar creation.
    Never ignore an existing WAL; callers should use a stable source snapshot.
    """
    from pathlib import Path
    uri = Path(path).resolve().as_uri()
    try:
        conn = sqlite3.connect(uri + '?mode=ro', uri=True)
        conn.execute('PRAGMA schema_version').fetchone()
        return conn
    except sqlite3.OperationalError:
        if 'conn' in locals():
            conn.close()
        if not Path(path).is_file() or Path(str(path) + '-wal').exists():
            raise
        conn = sqlite3.connect(uri + '?mode=ro&immutable=1', uri=True)
        conn.execute('PRAGMA schema_version').fetchone()
        if Path(str(path) + '-wal').exists():
            conn.close()
            raise sqlite3.OperationalError('WAL appeared; immutable fallback refused')
        return conn


def one(sql):
    d = cf_d1.call('POST', '/accounts/%s/d1/database/%s/query' % (
        cf_d1.ACCOUNT_ID, cf_d1.find_db()['uuid']), {'sql': sql})
    if not d.get('success'):
        raise SystemExit('SQL 失败: ' + json.dumps(d.get('errors'), ensure_ascii=False))
    return d['result'][0]['results']


def unit_of(cell, key):
    if re.search(r'\bPB\b|市净率', cell, re.I):
        return 'pb'
    if re.search(r'\bPS\b|市销率', cell, re.I):
        return 'ps'
    if re.search(r'PE|倍', cell, re.I) or re.search(r'[\d.]\s*x\b', cell, re.I):
        return 'pe'
    if '元' in cell:
        return 'price'
    if '亿' in cell and ('市值' in cell or '市值' in key or re.search(r'低估|合理|高估', key)):
        # 档位表里的「亿」列 = 市值带（PS/PB 口径模块常只给市值 + 倍数两列）
        return 'mv'
    return None


def parse_b_band(blocks):
    """仅解析 B 类明确的合理锚；A/C/D 及含多组歧义数字的单元格不造数。"""
    out = {}
    span = r'(\d+(?:\.\d+)?)\s*[-–—~～至]\s*(\d+(?:\.\d+)?)'
    for key, cells in blocks:
        if not FAIR_KEY.search(key):
            continue
        for cell in cells:
            text = str(cell)
            # 同一单元格可同时给市值、价格；逐个带单位区间抽取，禁止混搭端点。
            patterns = [
                ('mv', span + r'\s*亿'),
                ('price', span + r'\s*元'),
                ('ps', r'(?:PS|市销率)\s*' + span + r'\s*(?:x|倍)?'),
                ('pe', r'(?:PE|市盈率)\s*' + span + r'\s*(?:x|倍)?'),
            ]
            matches = []
            for unit, pattern in patterns:
                matches.extend((unit, float(m[0]), float(m[1]))
                               for m in re.findall(pattern, text, re.I))
            if not matches and cell != key:
                unit = unit_of(text, key)
                if re.search(r'合理\s*PS', key, re.I):
                    unit = 'ps'
                elif re.search(r'合理\s*PE', key, re.I):
                    unit = 'pe'
                elif '合理市值' in key:
                    unit = 'mv'
                elif re.search(r'合理价格|合理价', key):
                    unit = 'price'
                nums = NUM.findall(text)
                if unit and len(nums) == 2 and re.search(span, text):
                    matches = [(unit, float(nums[0]), float(nums[1]))]
            for unit, lo, hi in matches:
                if 0 < lo < hi:
                    value = (lo, hi, 'B类明确合理锚')
                    if unit in out and out[unit][:2] != value[:2]:
                        return None  # 多个合理锚相冲突，交人工登记
                    out[unit] = value
    return out or None


def apply_waiver(rec, directory=WAIVER_DIR):
    """仅接受匹配当前完整 verdict 的显式审批，失效/格式错误不豁免。"""
    path = os.path.join(directory, rec['code'] + '.json')
    if not os.path.exists(path):
        return
    try:
        with open(path) as handle:
            waiver = json.load(handle)
        if not all(isinstance(waiver.get(k), str) and waiver[k].strip()
                   for k in ('verdict', 'reason', 'approved_by', 'date')):
            raise ValueError('四项审批字段必须是非空字符串')
        if waiver['verdict'] != rec['verdict']:
            raise ValueError('verdict 与当前判定不匹配')
        from datetime import datetime
        datetime.strptime(waiver['date'], '%Y-%m-%d')
    except (ValueError, TypeError, OSError) as exc:
        rec['waiver_error'] = str(exc)
        return
    rec['original_verdict'] = rec['verdict']
    rec['waiver'] = waiver
    rec['verdict'] = '✅一致(waiver)'


def parse_band(blocks):
    """blocks: [(key, [cell,...]), ...] → {单位: (lo, hi, 依据)}。

    同一行可能同时给价格列与 PE 列（如「合理区 146.8-199.2 元｜PE(TTM) 70-95x」），
    两者都收下来，交给 main() 按站点口径选同族那一列——模块的价格列会随 EPS 漂移，
    PE 列才是耐用的锚，站点若是 pe 口径就直接抄 PE 列，不必用价格列反算。
    """
    per = {}
    for key, cells in blocks:
        for cell in cells[1:]:  # 第一列是档位名，其余列可能同时给价格/PE/市值口径
            u = unit_of(cell, key)
            if not u:
                continue
            nums = [abs(float(x)) for x in NUM.findall(cell)]
            if not nums:
                continue
            if '合理区' in key and len(nums) >= 2 and nums[1] > nums[0]:
                per.setdefault(u, {})['fair'] = (nums[0], nums[1])
            elif '低估区' in key:
                per.setdefault(u, {})['lo'] = max(nums)
            elif '高估区' in key:
                per.setdefault(u, {})['hi'] = min(nums)
    out = {}
    for u, v in per.items():
        if 'fair' in v:
            out[u] = (v['fair'][0], v['fair'][1], '合理区')
        elif 'lo' in v and 'hi' in v and v['hi'] > v['lo']:
            out[u] = (v['lo'], v['hi'], '低估↔高估拼接')
    out.update(parse_b_band(blocks) or {})
    return out or None


def to_price(unit, lo, hi, price, pe, shares):
    if unit == 'price':
        return lo, hi
    if unit == 'mv':
        if not (shares and shares > 0):
            return None
        return lo * 1e8 / shares, hi * 1e8 / shares
    if unit == 'pe':
        if not (price and pe):
            return None
        return lo * price / pe, hi * price / pe
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', default='')
    ap.add_argument('--strict', action='store_true', help='任一非一致且无有效 waiver 的记录退出 1')
    a = ap.parse_args()

    stocks = one("SELECT code,name,category,ttm_buy_range,buy_range_type,pe_current FROM stocks "
                 "WHERE tracked=1 ORDER BY code")
    mods = one("""SELECT m.stock_code, b.data_json FROM stock_modules m JOIN module_blocks b
                  ON b.module_id = m.id WHERE m.module_key='valuation' AND b.block_type='table'""")
    stated = {}
    for r in one("""SELECT s.code, b.data_json FROM stocks s JOIN stock_modules m ON m.stock_code=s.code
                    JOIN module_blocks b ON b.module_id=m.id WHERE b.data_json LIKE '%uyRange%'"""):
        t = re.findall(r'[Tt]tmBuyRange[^0-9\[\]]*(\[[^\]]*\])', r['data_json'])
        if t:
            stated.setdefault(r['code'], t[0])

    band_by = {}
    for r in mods:
        try:
            rows = json.loads(r['data_json']).get('rows', [])
        except Exception:
            continue
        blk = [(str(x[0]), [str(c) for c in x]) for x in rows
               if isinstance(x, list) and x and (re.search(r'合理区|低估区|高估区', str(x[0]))
                                               or FAIR_KEY.search(str(x[0])))]
        if blk:
            band_by.setdefault(r['stock_code'], []).extend(blk)

    c = connect_market(STOCK_DB)
    last = c.execute('SELECT MAX(trade_date) FROM daily_basic').fetchone()[0]
    mkt = {r[0]: (r[1], r[2], r[3]) for r in c.execute(
        'SELECT ts_code,close,pb,total_mv FROM daily_basic WHERE trade_date=?', (last,))}

    res = []
    for s in stocks:
        code = s['code']
        price = pb = mv = None
        if code in mkt:
            price, pb, mv = mkt[code][0], mkt[code][1], mkt[code][2]
        try:
            lo, hi = [float(x) for x in json.loads(s['ttm_buy_range'])]
        except Exception:
            lo = hi = None
        st = s['buy_range_type']
        pe = s['pe_current']
        shares = (mv * 1e4 / price) if (mv and price) else None  # total_mv 本地库单位=万元 → 股本(股)
        mb = parse_band(band_by.get(code, [])) if code in band_by else None
        rec = dict(code=code, name=s['name'], cat=s['category'], site=[lo, hi], site_type=st,
                   stated=stated.get(code), module=mb)
        if s['category'] == 'swing' and lo is None:
            rec['verdict'] = '合规:swing不做估值'
            res.append(rec)
            continue
        if not mb:
            rec['verdict'] = '无档位表/无合理区'
            res.append(rec)
            continue
        # 同族优先：站点 pe 口径 → 抄模块 PE 列；站点价格口径 → 抄模块价格列；否则第一列转换
        fam = 'pe' if st in ('pe', 'pe-fwd', 'pe-core') else ('price' if st == 'price' else st)
        if fam == 'pe' and 'pe' not in mb and st in ('pe-fwd', 'pe-core') and 'mv' in mb:
            # 站点是前瞻 PE 口径、模块只有市值/PS 口径：拿 TTM PE 反算会把口径搞混，只给参考价不判偏离
            mlo0, mhi0, _ = mb['mv']
            ref = to_price('mv', mlo0, mhi0, price, pe, shares)
            rec['pick'] = 'mv'
            rec['expect'] = [round(x, 2) for x in ref] if ref else None
            rec['verdict'] = '口径不同(模块 mv/ps 口径，仅参考价)'
            res.append(rec)
            continue
        pick = fam if fam in mb else sorted(mb)[0]
        rec['pick'] = pick
        mlo, mhi, basis = mb[pick]
        unit = pick
        if unit == st:
            # 同口径直接比（站点 pb × 模块 PB 列 / 站点 ps × 模块 PS 列），不需要行情源换算
            slo, shi = mlo, mhi
        else:
            p = to_price(unit, mlo, mhi, price, pe, shares)
            if not p:
                rec['verdict'] = '无法换算'
                res.append(rec)
                continue
            plo, phi = p
            if st == 'price':
                slo, shi = plo, phi
            elif st in ('pe', 'pe-fwd', 'pe-core'):
                if not (price and pe):
                    rec['verdict'] = '无法换算(缺PE)'
                    res.append(rec)
                    continue
                slo, shi = plo * pe / price, phi * pe / price
            elif st == 'pb':
                if not (price and pb):
                    rec['verdict'] = '无法换算(缺PB)'
                    res.append(rec)
                    continue
                bps = price / pb
                slo, shi = plo / bps, phi / bps
            else:  # ps 等
                rec['verdict'] = '无法换算(%s口径无源)' % st
                res.append(rec)
                continue
        rec['expect'] = [round(slo, 3), round(shi, 3)]
        if lo and hi:
            r1, r2 = lo / slo, hi / shi
            rec['ratio'] = [round(r1, 2), round(r2, 2)]
            # 危险方向只在「下沿抬高」：便宜线高于模块合理区下沿 → 现价还在合理/高估区，站点却报低估
            if r1 > 1.18:
                rec['verdict'] = '⚠️便宜线偏高(假便宜)'
            elif r1 < 0.85:
                rec['verdict'] = '🔵便宜线偏严(保守)'
            elif r2 > 1.18:
                rec['verdict'] = '🔵贵线偏松(漏报高估)'
            elif r2 < 0.85:
                rec['verdict'] = '🔵贵线偏严'
            else:
                rec['verdict'] = '✅一致'
        else:
            rec['verdict'] = '⚠️站点无有效区间'
        res.append(rec)

    c.close()
    for rec in res:
        picked = rec.get('pick')
        if picked and rec['module'][picked][2] == '低估↔高估拼接':
            rec['verdict'] += '(拼接,语义存疑)'
        apply_waiver(rec)

    print('行情日期 %s ｜ 有档位表 %d 只 ｜ 模块自述 ttmBuyRange %d 只' % (
        last, len(band_by), len(stated)))
    print('%-11s %-8s %-6s %-16s %-18s %-16s %s' % (
        'code', 'name', 'cat', '站点区间', '模块带(原单位)', '应为(站点口径)', '判定'))
    print('-' * 140)
    order = ['⚠️便宜线偏高(假便宜)', '⚠️站点无有效区间', '🔵便宜线偏严(保守)', '🔵贵线偏松(漏报高估)', '🔵贵线偏严', '✅一致', '无法换算', '无档位表/无合理区', '合规:swing不做估值']
    def rank(r):
        for i, v in enumerate(order):
            if r['verdict'].startswith(v):
                return i
        return len(order)

    for rec in sorted(res, key=lambda r: (rank(r), r['code'])):
        mb = rec['module']
        print('%-11s %-8s %-6s %-16s %-18s %-16s %s %s' % (
            rec['code'], rec['name'][:8], rec['cat'][:6],
            '%s~%s/%s' % (rec['site'][0], rec['site'][1], rec['site_type']),
            '%s %s~%s%s' % (rec.get('pick', ''), mb[rec['pick']][0], mb[rec['pick']][1],
                              '[拼]' if mb[rec['pick']][2] == '低估↔高估拼接' else ('[B]' if mb[rec['pick']][2] == 'B类明确合理锚' else '')) if mb and rec.get('pick') else '—',
            '%.2f~%.2f' % tuple(rec['expect']) if 'expect' in rec else '—',
            rec['verdict'], rec.get('ratio', '')))
        if rec.get('waiver_error'):
            print('  waiver 无效: ' + rec['waiver_error'])
    cnt = {}
    for rec in res:
        cnt[rec['verdict']] = cnt.get(rec['verdict'], 0) + 1
    print('\n汇总：' + '，'.join('%s %d' % (k, v) for k, v in cnt.items()))

    if a.json:
        json.dump(dict(asof=last, rows=res), open(a.json, 'w'), ensure_ascii=False, indent=1)
        print('已写 %s' % a.json)

    if a.strict and any(r['verdict'] not in ('✅一致', '✅一致(waiver)', '合规:swing不做估值') for r in res):
        raise SystemExit(1)


if __name__ == '__main__':
    main()
