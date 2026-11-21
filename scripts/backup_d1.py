#!/usr/bin/env python3
"""D1 全量备份：导出全部表为 INSERT SQL → 本地验证 → 滚动保留最近 N 份。

用法：
  python3 scripts/backup_d1.py            # 默认保留 3 份
  python3 scripts/backup_d1.py --keep 5   # 指定保留份数

验证逻辑：
  1) 导出源表结构及数据，支持改造前数据库备份
  2) 内存恢复后逐表规范化内容 SHA256 必须一致；失败终止、不轮换
"""
import hashlib
import json
import os
import sys
import glob
import argparse
import datetime
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cf_d1 import execute_sql, find_db

# 业务表清单（含登录限流表）
# ⚠️ 2026-09-16 补：原来漏了 6 张 macro_* 表。其中 macro_notes 是模型/人工写的
#    解读笔记 + 「当前宏观定性」历史，**丢了不可再生**（macro_calendar / macro_series /
#    macro_daily 还能从 stock-analytics sqlite 重灌，但笔记和人工定性不能）。
#    新增表时必须同步加到这里，否则备份静默漏表（本脚本不会报错）。
TABLES = [
    'login_rate_limits', 'users', 'sessions', 'articles', 'stocks', 'industries',
    'industry_lines', 'stock_modules', 'module_blocks',
    'tracking_rules', 'tracking_data', 'catalysts', 'pe_history',
    'risk_checks',
    'macro_calendar', 'macro_series', 'macro_daily',
    'macro_conditions', 'macro_industry_state', 'macro_notes',
    # 2026-11-21 补：长波四层状态卡（b4572bd 建表时清单未同步，导致 11-20、11-21 两次
    #    cron 被 check_coverage 拦下，备份断 2 天）。macro_cycle_log 是人工写的宏观定性
    #    纠偏记录，丢了不可再生；state/trigger 由外部周更脚本写，一起备省得再漏。
    'macro_cycle_state', 'macro_cycle_trigger', 'macro_cycle_log',
]

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # projects/stocks-site
BACKUP_DIR = os.path.join(ROOT, 'data', 'backup')


def esc(v):
    if v is None:
        return 'NULL'
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def check_coverage(db):
    """防漏表守卫：D1 里的业务表必须都在 TABLES 里（2026-09-16 因漏 6 张 macro_* 而加）。

    D1/CF 自建的系统表（sqlite_sequence、_cf_KV）不算业务表，跳过。
    """
    ok, rows, _m, err = execute_sql(
        db, "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    if not ok:
        return None, f'读表清单失败: {err}'
    have = {r['name'] for r in rows}
    skip = {'sqlite_sequence', '_cf_KV'}
    missing = sorted(have - set(TABLES) - skip)
    extra = sorted(set(TABLES) - have)
    return (missing, extra), None


def fetch_table(db, t):
    """从 D1 拉全表，返回 (cols, rows)。"""
    ok, rows, meta, err = execute_sql(db, f"SELECT * FROM {t}")
    if not ok:
        raise RuntimeError(f"{t}: {err}")
    cols = list(meta.get('columns', [])) if meta else []
    if not cols and rows:
        cols = list(rows[0].keys())
    return cols, rows


def content_hash(rows):
    def norm(v):
        # D1 动态类型可能返回 int（如 REAL 列存了 45），本地 SQLite REAL 亲和性恢复为 45.0；
        # 数值统一转 float 消除 int/float 表示差异（bool 是 int 子类需排除）。2026-10-25 首次全量备份实测发现。
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)):
            return float(v)
        return v
    def norm_row(r):
        if isinstance(r, dict):
            return {k: norm(val) for k, val in r.items()}
        return [norm(x) for x in r]
    encoded = sorted(json.dumps(norm_row(r), ensure_ascii=False, sort_keys=True, separators=(',', ':')) for r in rows)
    return hashlib.sha256(json.dumps(encoded, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def write_sql(path, db, tables=None):
    """保存源库 DDL（兼容迁移前旧列名），返回每张表的行数及内容哈希。"""
    snapshots = {}
    lines = [f"-- D1 full backup {datetime.datetime.now().isoformat()}"]
    ok, definitions, _meta, err = execute_sql(db,
        "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type DESC, name")
    if not ok:
        raise RuntimeError(f'读取源库表结构失败: {err}')
    tables = TABLES if tables is None else tables
    for t in tables:
        ddl = next((r['sql'] for r in definitions if r['type'] == 'table' and r['name'] == t), None)
        if not ddl:
            raise RuntimeError(f'缺少源表结构: {t}')
        lines.append(ddl.rstrip(';') + ';')
        cols, rows = fetch_table(db, t)
        snapshots[t] = {'count': len(rows), 'sha256': content_hash(rows)}
        lines.append(f"-- table {t} ({len(rows)} rows)")
        for r in rows:
            vals = ', '.join(esc(r.get(c)) for c in cols)
            quoted_cols = ', '.join('"' + c.replace('"', '""') + '"' for c in cols)
            lines.append(f'INSERT INTO "{t}" ({quoted_cols}) VALUES ({vals});')
    for r in definitions:
        if r['type'] == 'index' and r['tbl_name'] in tables:
            lines.append(r['sql'].rstrip(';') + ';')
    # 独占创建，即使时钟/名称碰撞也不覆盖已有备份。
    with open(path, 'x', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    return snapshots


def restore_check(path, expected):
    """从备份自带源 DDL 恢复，再比较全部字段及全部行（含重复行）。"""
    try:
        with sqlite3.connect(':memory:') as conn:
            conn.row_factory = sqlite3.Row
            with open(path, encoding='utf-8') as f:
                conn.executescript(f.read())
            for t, snapshot in expected.items():
                rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{t}"')]
                if len(rows) != snapshot['count'] or content_hash(rows) != snapshot['sha256']:
                    return False, f'恢复内容校验失败: {t}'
        return True, '恢复演练通过：源表结构及逐表内容 SHA256 一致'
    except Exception as e:
        return False, f'恢复演练失败: {e}'


def rotate(keep):
    """滚动保留最近 keep 份，删除更旧的。返回删除列表。"""
    files = sorted(glob.glob(os.path.join(BACKUP_DIR, 'd1_full_*.sql')))
    removed = []
    while len(files) > keep:
        f = files.pop(0)
        os.remove(f)
        removed.append(f)
    return removed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--keep', type=int, default=3, help='滚动保留份数（默认 3）')
    args = ap.parse_args()

    if args.keep < 1:
        ap.error('--keep 必须 >= 1')
    os.makedirs(BACKUP_DIR, exist_ok=True)
    db = find_db()

    # 0. 防漏表守卫：业务表必须全部在 TABLES 里，漏了就拒绝备份（宁可报警不可静默漏）
    cov, cerr = check_coverage(db)
    if cerr:
        raise SystemExit(f"[FAIL] 防漏表检查失败，保留全部旧备份：{cerr}")
    else:
        missing, extra = cov
        if missing:
            print(f"[FAIL] 以下 D1 业务表不在备份清单里（漏备份）: {missing}")
            print(f"[FIX] 把它们加进 scripts/backup_d1.py 的 TABLES 后重跑")
            sys.exit(1)
        if extra:
            print(f"[WARN] 清单里的这些表在 D1 上不存在（可能已改名/删除）: {extra}")
        print(f"[OK] 表覆盖检查通过：{len(TABLES) - len(extra)} 张现有业务表全部纳入备份")

    # 1. 导出
    today = datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    path = os.path.join(BACKUP_DIR, f'd1_full_{today}.sql')
    snapshots = write_sql(path, db, [t for t in TABLES if t not in extra])
    counts = {t: v['count'] for t, v in snapshots.items()}
    total = sum(counts.values())
    print(f"[OK] 导出完成: {path}（{total} 行）")
    for t, n in counts.items():
        print(f"  {t}: {n} 行")

    # 2. 必须通过真实内容恢复校验才允许轮换。
    ok, msg = restore_check(path, snapshots)
    print(f"[{'OK' if ok else 'FAIL'}] {msg}")
    if not ok:
        raise SystemExit('保留本次备份及全部旧备份，未执行轮换')

    # 4. 滚动保留
    removed = rotate(args.keep)
    for f in removed:
        print(f"[DEL] 删除旧备份: {f}")
    print(f"[DONE] 保留最近 {args.keep} 份")


if __name__ == '__main__':
    main()