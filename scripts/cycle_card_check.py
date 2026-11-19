#!/usr/bin/env python3
"""长波四层状态卡 · 周更取数（只读，不写 D1）

跑完输出一份紧凑报告 + JSON，供 cron 里的 agent 判断是否需要改判。
改判与写库由 agent 调 cf_d1 完成，本脚本不写任何东西。

数据源（按可达性排序）：
- 商品实际价格：research/taodong-commodity-real.csv（FRED PPIACO/CPIAUCSL 月度，2026-11 起 FRED 不可达，靠缓存）
- 油价/汇率：D1 macro_daily（与 /macro 页面同源）
- 中国宏观：stock-analytics stock.db（cn_ppi / cn_m / cn_pmi / cn_realestate / cn_gdp）
- 美元指数：Yahoo DX-Y.NYB

用法：python3 scripts/cycle_card_check.py [--json]
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WS = os.path.dirname(os.path.dirname(ROOT))
STOCK_DB = '/home/application/stock-analytics/data/stock.db'
REAL_CSV = os.path.join(WS, 'research', 'taodong-commodity-real.csv')
UA = {'User-Agent': 'Mozilla/5.0'}

# 触发器阈值（与 D1 macro_cycle_trigger 的 text 对应，改判据时两处一起改）
T = {
    'real_low': 72.5,      # 2020-04 实际价格低点
    'real_high': 95.0,     # 2022-06 实际价格高点
    'pmi_expansion': 51.0,
    'pmi_months': 6,
    'm1_expansion': 8.0,
    'm1_months': 3,
    'wti_low': 70.0,
    'dxy_2016_peak': 103.29,
}


def d1_query(sql, params=None):
    sys.path.insert(0, HERE)
    import cf_d1
    db = cf_d1.find_db()
    ok, rows, _meta, err = cf_d1.execute_sql(db, sql, params)
    if not ok:
        raise RuntimeError(err)
    return rows


def real_commodity():
    """商品实际价格最新值与近月序列（月度）。"""
    if not os.path.exists(REAL_CSV):
        return None
    rows = list(csv.DictReader(open(REAL_CSV)))
    rows = [r for r in rows if r.get('ppi_commodity_real_cpiadj')]
    if not rows:
        return None
    last = rows[-1]
    recent = [{'month': r['month'], 'real': round(float(r['ppi_commodity_real_cpiadj']), 2)} for r in rows[-4:]]
    peak = max(float(r['ppi_commodity_real_cpiadj']) for r in rows if r['month'] >= '2021-01')
    return {
        'month': last['month'],
        'real': round(float(last['ppi_commodity_real_cpiadj']), 2),
        'recent': recent,
        'peak_since_2021': round(peak, 2),
        'from_peak_pct': round((float(last['ppi_commodity_real_cpiadj']) / peak - 1) * 100, 1),
    }


def oils():
    out = {}
    for ind in ('布伦特原油', 'WTI原油'):
        rows = d1_query(
            'SELECT trade_date, value FROM macro_daily WHERE indicator = ? ORDER BY trade_date DESC LIMIT 1',
            [ind])
        avg = d1_query(
            "SELECT round(avg(value),2) a FROM macro_daily WHERE indicator = ? AND trade_date LIKE ?",
            [ind, rows[0]['trade_date'][:6] + '%']) if rows else []
        out[ind] = {'date': rows[0]['trade_date'], 'value': rows[0]['value'],
                    'month_avg': (avg[0]['a'] if avg else None)}
    return out


def dxy():
    url = ('https://query1.finance.yahoo.com/v8/finance/chart/DX-Y.NYB'
           '?range=1mo&interval=1d')
    try:
        j = json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=25).read())
        r = j['chart']['result'][0]
        pairs = [(t, c) for t, c in zip(r['timestamp'], r['indicators']['quote'][0]['close']) if c]
        import datetime
        d, v = pairs[-1]
        return {'date': datetime.datetime.fromtimestamp(d, datetime.timezone.utc).strftime('%Y-%m-%d'),
                'value': round(v, 2)}
    except Exception as e:
        return {'error': f'{type(e).__name__}: {e}'}


def china():
    c = sqlite3.connect(STOCK_DB)
    q = lambda s: c.execute(s).fetchall()
    ppi = q("SELECT month, ppi_yoy, ppi_mp_yoy, ppi_cg_yoy FROM cn_ppi ORDER BY month DESC LIMIT 2")
    m = q("SELECT month, m1_yoy, m2_yoy FROM cn_m ORDER BY month DESC LIMIT 4")
    pmi = q("SELECT month, pmi010000, pmi010400 FROM cn_pmi ORDER BY month DESC LIMIT 7")
    re_ = q("SELECT month, investment_ytd_yoy, starts_area_ytd_yoy FROM cn_realestate ORDER BY month DESC LIMIT 1")
    gdp = q("SELECT quarter, gdp_yoy FROM cn_gdp ORDER BY quarter DESC LIMIT 1")
    c.close()
    return {
        'ppi': {'month': ppi[0][0], 'yoy': ppi[0][1], 'prod_yoy': ppi[0][2], 'cons_yoy': ppi[0][3],
                'prev': ppi[1][1] if len(ppi) > 1 else None},
        'm': [{'month': r[0], 'm1_yoy': r[1], 'm2_yoy': r[2]} for r in m],
        'pmi': [{'month': r[0], 'pmi': r[1], 'new_order': r[2]} for r in pmi],
        'realestate': {'month': re_[0][0], 'investment_ytd_yoy': re_[0][1], 'starts_ytd_yoy': re_[0][2]},
        'gdp': {'quarter': gdp[0][0], 'yoy': gdp[0][1]},
    }


def evaluate(real, oil, dx, cn):
    """按触发器的机械判据给出 armed 建议；judge=True 表示需人判断。"""
    res = []
    add = lambda k, armed, note, judge=False: res.append(
        {'trigger_key': k, 'suggest_armed': armed, 'reading': note, 'judge': judge})

    pmi_vals = [p['pmi'] for p in cn['pmi']]
    ok6 = len(pmi_vals) >= T['pmi_months'] and all(v is not None and v >= T['pmi_expansion']
                                                   for v in pmi_vals[:T['pmi_months']])
    add('k_pmi', ok6, f"PMI 近6月 {pmi_vals}（需连续≥51）")
    add('k_re', (cn['realestate']['investment_ytd_yoy'] or -99) > 0,
        f"地产投资累计同比 {cn['realestate']['investment_ytd_yoy']}%")
    m1s = [m['m1_yoy'] for m in cn['m']]
    ok3 = len(m1s) >= T['m1_months'] and all(v is not None and v >= T['m1_expansion']
                                            for v in m1s[:T['m1_months']])
    add('c_m1', ok3, f"M1 近4月 {m1s}（需连续3月≥8%）")
    if real:
        add('k_deep', real['real'] < T['real_low'] and (m1s[0] or 99) < 2,
            f"实际 {real['real']}（阈值 {T['real_low']}）、M1 {m1s[0]}%")
        add('c_px', real['real'] < T['real_low'], f"实际 {real['real']}（阈值 {T['real_low']}）")
        add('s_break', real['real'] > T['real_high'], f"实际 {real['real']}（阈值 {T['real_high']}）")
        add('s_low', real['real'] < T['real_low'], f"实际 {real['real']}（阈值 {T['real_low']}）")
        add('o_top', real['from_peak_pct'] < -10,
            f"实际 {real['real']}，距 2021 以来高点 {real['from_peak_pct']}%")
    add('c_core', None, f"PPI 全口径 {cn['ppi']['yoy']}% / 生产资料 {cn['ppi']['prod_yoy']}% / "
                        f"生活资料 {cn['ppi']['cons_yoy']}%", judge=True)
    wti = oil.get('WTI原油', {}).get('value')
    add('o_oil', (wti is not None and wti < T['wti_low']), f"WTI {wti}")
    dxv = dx.get('value')
    add('o_dxy', (dxv is not None and dxv > T['dxy_2016_peak']), f"DXY {dxv}（阈值 {T['dxy_2016_peak']}）")
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()

    real = real_commodity()
    oil = oils()
    dx = dxy()
    cn = china()
    ev = evaluate(real, oil, dx, cn)

    stored = {r['trigger_key']: r for r in d1_query(
        'SELECT trigger_key, armed, reading FROM macro_cycle_trigger')}
    state = d1_query('SELECT layer, layer_name, phase, confidence, updated_at FROM macro_cycle_state ORDER BY sort_order')

    payload = {'real_commodity': real, 'oil': oil, 'dxy': dx, 'china': cn,
               'evaluate': ev, 'stored_triggers': stored, 'stored_state': state}

    if a.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return

    print('=' * 68)
    print(f"长波状态卡周更取数  {__import__('datetime').datetime.now():%Y-%m-%d %H:%M}")
    print('=' * 68)
    if real:
        print(f"[商品实际价格] {real['month']} = {real['real']}  距2021以来高点 {real['from_peak_pct']}%")
        print(f"   近4月: " + ' / '.join(f"{r['month']}={r['real']}" for r in real['recent']))
    else:
        print('[商品实际价格] 取数失败（缓存文件缺失）')
    for k, v in oil.items():
        print(f"[{k}] {v['date']} 收 {v['value']}  当月均值 {v['month_avg']}")
    print(f"[DXY] {dx}")
    print(f"[中国] PPI {cn['ppi']['month']} {cn['ppi']['yoy']}%（生产 {cn['ppi']['prod_yoy']}% / 消费 {cn['ppi']['cons_yoy']}%）")
    print(f"       M1/M2 " + ' / '.join(f"{m['month']}:{m['m1_yoy']}/{m['m2_yoy']}" for m in cn['m']))
    print(f"       PMI " + ' / '.join(f"{p['month']}:{p['pmi']}" for p in cn['pmi']))
    print(f"       地产 {cn['realestate']['month']} 投资 {cn['realestate']['investment_ytd_yoy']}% / "
          f"新开工 {cn['realestate']['starts_ytd_yoy']}%")
    print(f"       GDP {cn['gdp']['quarter']} {cn['gdp']['yoy']}%")
    print('-' * 68)
    print("触发器对照（建议 vs 库内）：")
    for e in ev:
        cur = stored.get(e['trigger_key'], {})
        cur_armed = cur.get('armed')
        flag = '⚠️需改判' if (e['suggest_armed'] is not None and int(cur_armed or 0) != int(bool(e['suggest_armed']))) else '  '
        sug = 'judge' if e['judge'] else ('armed' if e['suggest_armed'] else 'off')
        print(f" {flag} {e['trigger_key']:<9} 库内={cur_armed} 建议={sug:<5} | {e['reading']}")
    print('-' * 68)
    print("当前四层：")
    for s in state:
        print(f"   {s['layer_name']}: {s['phase']} 置信度 {s['confidence']}%（更新 {s['updated_at'][:10]}）")


if __name__ == '__main__':
    main()
