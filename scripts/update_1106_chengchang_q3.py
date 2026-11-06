#!/usr/bin/env python3
"""铖昌科技 001270.SZ 三季报数据刷新（2026-11-06）

修订范围（只做"数据刷新"，不做口径改判）：
  stocks.desc 换 9M26 版（PE 166x→148x、应收 5.65亿1.4倍→7.04亿TTM1.7倍、补 Q3 现金流）
  stocks.pe_current 145.63→147.94（pe_date 20261105）
  module_blocks 17 finance 表加 2026Q3 列
  module_blocks 5245 ③ 应收口径 / ④ 当前估值快照
  module_blocks 5247 现价倍数
  module_blocks 5272 市值/PE/PB/隐含倍数
  module_blocks 5273 应收 + 现金流措辞
不动：ttm_buy_range=[60,80] 与 desc「55-65 元」两把尺子的口径冲突（属改判，另行拍板）
保险：备份快照 SQL + 修订 SQL 留档 + 每条 rep() 命中次数断言 + 写后回读断言
"""
import json
import os
import subprocess

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CODE = '001270.SZ'
STAMP = '2026-11-06'
BK = os.path.join(REPO, 'data', 'sql', f'backup_1106_chengchang_q3.sql')
UP = os.path.join(REPO, 'data', 'sql', f'update_1106_chengchang_q3.sql')

BLOCK_IDS = [17, 5245, 5247, 5272, 5273]


def query_rows(sql):
    r = subprocess.run(['python3', 'scripts/cf_d1.py', 'query', '--one', sql], cwd=REPO,
                       capture_output=True, text=True)
    out = r.stdout
    if out.lstrip().startswith('[FAIL]'):
        raise RuntimeError('cf_d1 FAIL: ' + out[:300])
    return json.loads(out[out.find('['):])


def sq(v):
    if v is None:
        return 'NULL'
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def insert_for(table, row):
    cols = ', '.join(row.keys())
    vals = ', '.join(sq(row[c]) for c in row.keys())
    return f"INSERT OR REPLACE INTO {table} ({cols}) VALUES ({vals});"


def rep(text, old, new, must=1):
    n = text.count(old)
    assert n == must, f'替换目标命中 {n} 次（期望 {must}）: {old[:60]!r}'
    return text.replace(old, new)


def encode(payload):
    return json.dumps(json.dumps(payload, ensure_ascii=False), ensure_ascii=False)


# ---------- 1. 快照 ----------
tables = [
    ('stocks', f"SELECT * FROM stocks WHERE code='{CODE}'"),
    ('stock_modules', f"SELECT * FROM stock_modules WHERE stock_code='{CODE}'"),
    ('module_blocks', f"SELECT * FROM module_blocks WHERE module_id IN "
                      f"(SELECT id FROM stock_modules WHERE stock_code='{CODE}')"),
    ('risk_checks', f"SELECT * FROM risk_checks WHERE stock_code='{CODE}'"),
]
os.makedirs(os.path.dirname(BK), exist_ok=True)
with open(BK, 'w') as f:
    f.write(f"-- 铖昌 001270.SZ 修订前快照（{STAMP}），恢复用 INSERT OR REPLACE\n")
    for t, sql in tables:
        rows = query_rows(sql)
        f.write(f"\n-- {t} x{len(rows)}\n")
        for row in rows:
            f.write(insert_for(t, row) + '\n')
print('backup ->', BK)

# ---------- 2. 取现值 ----------
stock = query_rows(f"SELECT desc, pe_current, ttm_buy_range FROM stocks WHERE code='{CODE}'")[0]
blocks = {b['id']: b for b in query_rows(
    "SELECT id, data_json FROM module_blocks WHERE id IN (" +
    ','.join(str(i) for i in BLOCK_IDS) + ")")}


def payload_of(bid):
    raw = blocks[bid]['data_json']
    if isinstance(raw, str):
        inner = json.loads(raw)
        return json.loads(inner) if isinstance(inner, str) else inner
    return raw


updates = []

# ---------- 3. desc 换 9M26 版 ----------
NEW_DESC = (
 "产业主脉（估值透支期）：国内稀缺的星载相控阵 T/R 芯片供应商，微波毫米波设计+三代半导体工艺+军品航天资质三重壁垒，"
 "与国博电子、臻镭科技构成寡头格局。2024 年因军品订单延期亏损戴帽 *ST，2025 年营收 4.05 亿（+91%）、净利 1.17 亿扭亏，"
 "2026-05 摘帽；2026 前三季营收 3.15 亿（+2.9%）、归母 0.95 亿（+5.2%），毛利率 82.3% 守住高位，"
 "但增速逐季回落（Q1 营收 +12.9%/H1 +7.3%/9M +2.9%）。"
 "低轨星座（千帆 1.5 万颗 + 星网 1.3 万颗）2026-2030 批量组网是核心需求，太空算力添第二曲线。"
 "四层筛子 ①②④ 强通过、③供需偏过（应收 7.04 亿 = TTM 营收 1.7 倍是硬伤；9M26 经营现金流 +0.50 亿虽转正，"
 "但 H1 +0.61 亿→Q3 单季 -0.11 亿，回款仍不稳）。"
 "当前 PE_ttm 148x 已透支 2027 年预期，等回调至 55-65 元（2027E 50x 内）再按产业主脉逻辑介入。"
)
updates.append((f"UPDATE stocks SET desc={sq(NEW_DESC)}, pe_current=147.94, pe_date='20261105' "
                f"WHERE code='{CODE}';", 'desc+pe'))

# ---------- 4. block 17 finance 表加 Q3 列 ----------
p = payload_of(17)
assert p['headers'] == ['指标', '2024', '2025', '2026Q1', '2026H1'], p['headers']
p['headers'] = ['指标', '2024', '2025', '2026Q1', '2026H1', '2026Q3']
q3 = {
    '归母净利润': '0.95亿',
    'EPS': '0.46',
    'ROE(%)': '5.9',
    '营收': '3.15亿',
    '经营现金流': '0.50亿',
}
for row in p['rows']:
    assert row[0] in q3, row[0]
    row.append(q3[row[0]])
updates.append((f"UPDATE module_blocks SET data_json={sq(encode(p))} WHERE id=17;", 'block17_q3col'))

# ---------- 5. block 5245 ③ 应收口径 ----------
p = payload_of(5245)
t = p['rows'][2][1]
t = rep(t, '2025 年营收 4.05 亿、应收账款高达 5.65 亿（营收的 1.4 倍），2026Q1 应收 5.90 亿仍在累积',
        '2025 年营收 4.05 亿、应收账款 5.65 亿（营收的 1.4 倍），2026Q1 5.90 亿 → 中报 6.23 亿 → 三季报 7.04 亿'
        '（= TTM 营收 1.70 倍、前三季营收 2.24 倍）持续累积，三季报经营现金流 +0.50 亿虽转正但 Q3 单季 -0.11 亿')
p['rows'][2][1] = t
# ④ 当前估值快照
t = p['rows'][3][1]
t = rep(t, '当前 PE_ttm 166x 对应的是估值层面的大幅透支', '当前 PE_ttm 148x 对应的是估值层面的大幅透支')
t = rep(t, '当前（2026-08-04）\tPE_ttm 166x / PB 14x\t106.17\t透支 2027 年预期（现价隐含 2027E 91x、2028E 66x）',
        '当前（2026-11-05）\tPE_ttm 148x / PB 11.3x\t87.42\t透支 2027 年预期（现价隐含 2027E 75x、2028E 54x）')
p['rows'][3][1] = t
updates.append((f"UPDATE module_blocks SET data_json={sq(encode(p))} WHERE id=5245;", 'block5245'))

# ---------- 6. block 5247 ----------
p = payload_of(5247)
p['text'] = rep(p['text'], '（PE_ttm 口径，现价 166x 远超区间）',
                '（PE_ttm 口径，现价 148x／2026-11-05 远超区间）')
updates.append((f"UPDATE module_blocks SET data_json={sq(encode(p))} WHERE id=5247;", 'block5247'))

# ---------- 7. block 5272 ----------
p = payload_of(5272)
p['text'] = rep(p['text'],
    '当前 219 亿市值对应 2025 年 1.17 亿净利，PE_ttm 166x、PB 14x，现价已隐含 2027 年 91 倍、2028 年 66 倍的乐观预期',
    '当前 180 亿市值对应 TTM 1.22 亿净利（2025 年 1.17 亿），PE_ttm 148x、PB 11.3x，'
    '现价已隐含 2027 年 75 倍、2028 年 54 倍的乐观预期')
updates.append((f"UPDATE module_blocks SET data_json={sq(encode(p))} WHERE id=5272;", 'block5272'))

# ---------- 8. block 5273 ----------
p = payload_of(5273)
p['text'] = rep(p['text'],
    '2025 年应收 5.65 亿为营收 1.4 倍，2026Q1 升至 5.90 亿；',
    '2025 年应收 5.65 亿为营收 1.4 倍，2026Q3 升至 7.04 亿（TTM 营收 1.70 倍）；')
p['text'] = rep(p['text'],
    '若应收持续膨胀且经营现金流为负，报表利润的真实性需打折扣。',
    '9M26 经营现金流 +0.50 亿虽已转正（Q3 单季 -0.11 亿），但若应收继续膨胀、现金流再度转负，'
    '报表利润的真实性需打折扣。')
updates.append((f"UPDATE module_blocks SET data_json={sq(encode(p))} WHERE id=5273;", 'block5273'))

# ---------- 9. 留档 + 执行 ----------
os.makedirs(os.path.dirname(UP), exist_ok=True)
with open(UP, 'w') as f:
    f.write(f"-- 铖昌 001270.SZ 三季报数据刷新（{STAMP}）：desc+pe+5 blocks\n")
    f.write("-- 不动：ttm_buy_range=[60,80]（与 desc 55-65 元口径冲突属改判，另行拍板）\n")
    for sql, label in updates:
        f.write(f"\n-- [{label}]\n{sql}\n")
print('update sql ->', UP)

r = subprocess.run(['python3', 'scripts/cf_d1.py', 'exec', UP], cwd=REPO,
                   capture_output=True, text=True)
out = r.stdout
if '[FAIL]' in out or r.returncode != 0:
    print(out[:2000], r.stderr[:500])
    raise SystemExit('EXEC FAIL')
print('exec done:', out.strip()[:200])

# ---------- 10. 回读断言 ----------
# 防 10-26 事故复发：断言的必须是**线上库**的现值，不能用脚本内存里的旧 payload
blocks.clear()
blocks.update({b['id']: b for b in query_rows(
    "SELECT id, data_json FROM module_blocks WHERE id IN (" +
    ','.join(str(i) for i in BLOCK_IDS) + ")")})

chk = query_rows(f"SELECT desc, pe_current, pe_date, ttm_buy_range FROM stocks WHERE code='{CODE}'")[0]
assert 'PE_ttm 148x' in chk['desc'] and '7.04 亿' in chk['desc'], 'desc 回读断言失败'
assert '166x' not in chk['desc'] and '5.65 亿为营收 1.4 倍' not in chk['desc'], 'desc 仍有旧值残留'
assert abs(chk['pe_current'] - 147.94) < 0.01 and chk['pe_date'] == '20261105', 'pe 回读断言失败'
assert chk['ttm_buy_range'] == '[60, 80]', '估值带被意外改动'

b17 = payload_of(17)
assert b17['headers'][-1] == '2026Q3' and len(b17['rows'][0]) == 6, 'b17 列未加'
assert b17['rows'][4][-1] == '0.50亿', 'b17 现金流 Q3 值错'

b5245 = payload_of(5245)
assert '7.04 亿' in b5245['rows'][2][1] and 'Q3 单季 -0.11 亿' in b5245['rows'][2][1], '5245 ③ 断言失败'
assert '2026-11-05' in b5245['rows'][3][1] and '2027E 75x' in b5245['rows'][3][1], '5245 ④ 断言失败'

assert '148x' in payload_of(5247)['text'], '5247 断言失败'
assert '180 亿' in payload_of(5272)['text'] and '11.3x' in payload_of(5272)['text'], '5272 断言失败'
assert '7.04 亿' in payload_of(5273)['text'] and '转正' in payload_of(5273)['text'], '5273 断言失败'

print('ALL ASSERTIONS PASSED')
