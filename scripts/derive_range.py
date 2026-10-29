#!/usr/bin/env python3
"""从显式主锚派生区间；默认只读，--codes + --write 才允许写入（最多20只）。"""
import argparse
from datetime import datetime, timezone
import json
import math
import re
import sqlite3

import cf_d1
from check_range_consistency import STOCK_DB, parse_b_band, to_price, connect_market
from check_valuation_anchor import check_e1


def query(db, sql, params=None):
    ok, rows, _, errors = cf_d1.execute_sql(db, sql, params)
    if not ok:
        raise SystemExit('SQL 失败，立即停止: ' + json.dumps(errors, ensure_ascii=False))
    return rows


def candidate(db, stock):
    code = stock['code']
    if stock.get('range_case_id') is None:
        raise ValueError('range_case_id IS NULL')
    blocks = query(db, """SELECT b.*,m.module_key,m.stock_code FROM module_blocks b
        JOIN stock_modules m ON b.module_id=m.id
        WHERE m.stock_code=? AND m.module_key='valuation' ORDER BY b.id""", [code])
    selected = next((b for b in blocks if b['id'] == stock['range_case_id']), None)
    if selected is None:
        raise ValueError('主锚不属于本票 valuation 模块')
    # 不因只选择某一表而漏掉同模块的文案冲突。
    errors = check_e1(blocks)
    if errors:
        raise ValueError('E1 未通过: ' + json.dumps(errors, ensure_ascii=False))
    data = json.loads(selected['data_json'])
    if not isinstance(data, dict):
        raise ValueError('unknown：主锚 JSON 根必须为对象，待人工登记')
    rows = data.get('rows', [])
    if selected['block_type'] != 'table' or not rows:
        raise ValueError('非 B 类明确合理锚：待人工登记')
    text = json.dumps(data, ensure_ascii=False)
    if re.search(r'参考带|非正式买点|SOTP|保守|中性|乐观', text, re.I):
        raise ValueError('A/C/D 或混合形态：禁止自动派生，待人工登记')
    bands = parse_b_band([(str(r[0]), [str(x) for x in r]) for r in rows
                          if isinstance(r, list) and r])
    if not bands:
        raise ValueError('非 B 类/unknown：禁止拼接及猜数，待人工登记')
    with connect_market(STOCK_DB) as conn:
        market = conn.execute('''SELECT close,pe_ttm,total_mv,trade_date FROM daily_basic
            WHERE ts_code=? ORDER BY trade_date DESC LIMIT 1''', (code,)).fetchone()
    if market is None:
        raise ValueError('缺行情/股本来源，不能换算')
    price, pe, mv, date = market
    shares = mv * 1e4 / price if mv and price and price > 0 else None
    converted = []
    for unit, (lo, hi, _) in bands.items():
        result = to_price(unit, lo, hi, price, pe, shares)
        if result:
            converted.append((unit, lo, hi, result))
    if not converted:
        raise ValueError('B 类有锚但缺可验证换算桥（PB/PS 不猜数）')
    # 同block多口径需互证，不任意挑其中较有利的一组。
    primary = next((v for v in converted if v[0] == 'mv'), converted[0])
    for item in converted:
        if any(abs(a-b) / max(abs(a), abs(b)) > .02
               for a, b in zip(primary[3], item[3])):
            raise ValueError('B 类多口径换算差异超过2%，待人工登记')
    unit, lo, hi, result = primary
    if not all(math.isfinite(x) and x > 0 for x in result) or result[0] >= result[1]:
        raise ValueError('换算区间无效')
    method = data.get('method') or stock.get('range_method')
    if not method:
        found = re.findall(r'\b(PS|PE|PB)\b', text, re.I)
        method = found[0].lower() if len(set(x.lower() for x in found)) == 1 else None
    if method not in ('pe', 'pb', 'ps', 'sotp', 'dcf'):
        raise ValueError('range_method unknown，待人工登记')
    basis = dict(anchor_id=selected['id'], input_unit=unit, input_band=[lo, hi],
                 denominator=data.get('denominator'), multiple=data.get('multiple'),
                 period=data.get('period'), scope=data.get('scope'),
                 shares_source={'table': 'daily_basic', 'date': date,
                                'formula': 'total_mv(万元)*1e4/close', 'shares': shares},
                 required_profit=data.get('required_profit'), actual_profit=data.get('actual_profit'),
                 source_data=data, market_pe=pe)
    return [round(x, 6) for x in result], method, basis


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codes', required=True, nargs='+', help='显式代码列表，可逗号分隔')
    parser.add_argument('--write', action='store_true', help='显式写入；默认 dry-run')
    args = parser.parse_args()
    codes = list(dict.fromkeys(c.strip() for part in args.codes for c in part.split(',') if c.strip()))
    if not codes or any(not re.fullmatch(r'\d{6}\.(?:SZ|SH|BJ)', c) for c in codes):
        parser.error('--codes 必须为完整股票代码')
    if args.write and len(codes) > 20:
        parser.error('--write 单次最多20只')
    db = cf_d1.find_db()
    if not db:
        raise SystemExit('D1 数据库不可用')
    pending = []
    refused = False
    print('mode=' + ('WRITE' if args.write else 'DRY-RUN (no writes)'))
    for code in codes:
        rows = query(db, 'SELECT * FROM stocks WHERE code=?', [code])
        try:
            if not rows:
                raise ValueError('股票不存在')
            if rows[0].get('category') == 'swing':
                raise ValueError('swing 禁止生成估值买点')
            band, method, basis = candidate(db, rows[0])
        except (ValueError, TypeError, KeyError) as exc:
            print(f'{code} 拒绝: {exc}')
            refused = True
            continue
        pending.append((code, band, method, basis))
        print(json.dumps(dict(code=code, price_band=band, method=method, basis=basis), ensure_ascii=False))
    if refused:
        raise SystemExit(1)  # 先全量验证，任何拒绝则整批不写
    if args.write:
        now = datetime.now(timezone.utc).isoformat()
        for code, band, method, basis in pending:
            query(db, """UPDATE stocks SET ttm_buy_range=?,buy_range_type='price',
                range_method=?,range_source='derived',range_verified_at=?,range_basis=? WHERE code=?""",
                [json.dumps(band), method, now, json.dumps(basis, ensure_ascii=False), code])
            print(code + ' written')


if __name__ == '__main__':
    main()
