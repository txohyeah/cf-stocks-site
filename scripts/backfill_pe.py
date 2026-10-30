#!/usr/bin/env python3
"""增量回填 pe_history：从 stock-analytics daily_basic 拉 PE 历史灌入 D1。

用法：
  python3 scripts/backfill_pe.py --code 301165.SZ,300835.SZ   # 指定股票
  python3 scripts/backfill_pe.py --missing                     # 自动找 pe_history 为空的股票
  python3 scripts/backfill_pe.py --all                         # 全部 tracked 股票
  python3 scripts/backfill_pe.py --code 600519.SH --dry-run     # 只看要写多少行，不写

======================================================================
🛑 2026-09-16 安全改造（别改回去）
原实现对每只股票 `DELETE FROM pe_history WHERE stock_code=?` 后整只重插（每只 ~730 行）。
  1) 写额度：D1 免费版每日行写上限 100,000，**DELETE 也按删除行数计写**。
     `--all` 跑一遍 = 删 10 万 + 插 10 万 = 20 万行写 = 日额度 2 倍 → code 7500 整条失败。
  2) 顺带白干：绝大多数股票其实只差今天这一行（实测 145 只里 96 只只需写 1 行）。
现在：先读该股票在 D1 的现有行，只 UPSERT「缺的 + 值不同的」，一行不删（孤行无害）。
     需要旧的"先删后插"语义时用 --purge（会重新吃掉整只股票的写额度，慎用）。
======================================================================
"""
import argparse
import math
import os
import sqlite3
import sys
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.error import HTTPError, URLError
from ssl import SSLError

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cf_d1 import find_db, execute_sql   # noqa: E402
from check_range_consistency import connect_market  # noqa: E402

STOCK_DB = '/home/application/stock-analytics/data/stock.db'
PE_DAYS = 730
BATCH = 400
TOL = 1e-6          # PE 值比较容差（吃掉浮点末位噪声）


def execute_sql_retry(db, sql, params=None):
    """初次请求后仅对网络异常重试3次；SQL失败结果原样返回。"""
    for attempt in range(4):
        try:
            return execute_sql(db, sql, params)
        except HTTPError:
            raise  # HTTP业务错误不当作网络中断重试
        except (URLError, TimeoutError, SSLError, ConnectionError):
            if attempt == 3:
                raise
            delay = 2 ** attempt
            print('网络异常，第 %d 次重试（%s秒）' % (attempt + 1, delay))
            time.sleep(delay)


def load_codes_from_d1(db, mode, explicit):
    if explicit:
        return [c.strip() for c in explicit.split(',') if c.strip()]
    if mode == 'all':
        ok, rows, _m, err = execute_sql_retry(db, "SELECT code FROM stocks WHERE tracked=1")
        if not ok:
            raise SystemExit('读取股票列表失败: %s' % err)
        return [r['code'] for r in rows]
    # --missing：pe_history 为空的股票
    ok, rows, _m, err = execute_sql_retry(db, (
        "SELECT s.code FROM stocks s WHERE s.tracked=1 "
        "AND NOT EXISTS (SELECT 1 FROM pe_history p WHERE p.stock_code=s.code)"))
    if not ok:
        raise SystemExit('读取缺失股票列表失败: %s' % err)
    return [r['code'] for r in rows]


def fetch_pe(cur, code):
    cur.execute(
        'SELECT trade_date, pe_ttm FROM daily_basic WHERE ts_code=? AND pe_ttm IS NOT NULL '
        'ORDER BY trade_date DESC LIMIT ?', (code, PE_DAYS))
    rows = cur.fetchall()
    rows.reverse()
    return rows


def fetch_d1_rows(db):
    """一次读取全表并按股票、交易日分组；调用者在本次运行中复用。"""
    ok, rows, _m, err = execute_sql_retry(
        db, 'SELECT stock_code, trade_date, pe_ttm FROM pe_history')
    if not ok:
        raise RuntimeError(f'读 D1 现有 PE 行失败 {err}')
    grouped = {}
    for row in rows:
        grouped.setdefault(row['stock_code'], {})[row['trade_date']] = row['pe_ttm']
    return grouped


def fetch_stocks(db):
    ok, rows, _m, err = execute_sql_retry(db, 'SELECT code, pe_current, pe_date, ttm_buy_range FROM stocks')
    if not ok:
        raise RuntimeError(f'读 D1 股票 PE 字段失败 {err}')
    return {row['code']: row for row in rows}


def latest_pe(cur, code):
    """最新交易日优先：即使该日 PE 为 NULL 也不能回退到旧值。"""
    row = cur.execute('SELECT trade_date, pe_ttm FROM daily_basic WHERE ts_code=? '
                      'ORDER BY trade_date DESC LIMIT 1', (code,)).fetchone()
    if row is None:
        return None
    date = str(row[0]).replace('-', '')
    try:
        if len(date) != 8 or datetime.strptime(date, '%Y%m%d').strftime('%Y%m%d') != date:
            raise ValueError('交易日格式无效')
    except ValueError:
        raise ValueError('%s: 本地交易日无效' % code)
    if row[1] is not None and not math.isfinite(float(row[1])):
        raise ValueError('%s: 最新 PE 非有限数' % code)
    return date, None if row[1] is None else float(row[1])


def classify_pe(current, latest, history, pe_date):
    """本票历史 PE 绝对差不超过 0.01，且日期相差不超过 7 天。"""
    if latest is None or not history:
        return 'NO-PE'
    if current is None or current == '':
        return 'MANUAL'
    try:
        date_text = str(pe_date).replace('-', '')
        if len(date_text) != 8:
            return 'MANUAL'
        recorded_date = datetime.strptime(date_text, '%Y%m%d').date()
        old = Decimal(str(current))
        if not old.is_finite():
            return 'MANUAL'
        for trade_date, value in history.items():
            if value is None:
                continue
            try:
                previous = Decimal(str(value))
                trade_text = str(trade_date).replace('-', '')
                if len(trade_text) != 8:
                    continue
                traded = datetime.strptime(trade_text, '%Y%m%d').date()
                # 容差取「相对 1% 或绝对 0.01」的较大者。pe_current 精度不一致（2 位/1 位/整数混存，
                # 如 336.4 vs 336.4497），纯绝对 0.01 会把同源值误判成手工票（防 2026-10-30 假保护事故：
                # 22 只相对差 ≤0.2% 的票被判 MANUAL，导致 pe_date 停在 45 天前）
                tolerance = max(old * Decimal('0.01'), Decimal('0.01'))
                if (previous.is_finite() and abs(previous - old) <= tolerance
                        and abs((traded - recorded_date).days) <= 7):
                    return 'SYNC'
            except (InvalidOperation, ValueError, TypeError):
                continue
    except (InvalidOperation, ValueError, TypeError):
        pass
    return 'MANUAL'


def sync_stock_pe(db, code, value, date, original_range):
    ok, _rows, _meta, err = execute_sql_retry(
        db, 'UPDATE stocks SET pe_current=?, pe_date=? WHERE code=?', (value, date, code))
    if not ok:
        raise SystemExit('%s: stocks PE 更新失败 %s' % (code, err))
    # 防 2026-10-30 逐票请求断连 + pe_date 长期停更无自动写入
    ok, rows, _meta, err = execute_sql_retry(
        db, 'SELECT pe_current, pe_date, ttm_buy_range FROM stocks WHERE code=?', (code,))
    if not ok:
        raise SystemExit('%s: stocks PE 回读失败 %s' % (code, err))
    if (len(rows) != 1 or not all(field in rows[0] for field in ('pe_current', 'pe_date', 'ttm_buy_range'))
            or rows[0].get('pe_current') != value or rows[0].get('pe_date') != date
            or rows[0].get('ttm_buy_range') != original_range):
        print('%s: stocks 回读不符：实际=%r，预期 pe_current=%r pe_date=%r ttm_buy_range=%r'
              % (code, rows, value, date, original_range))
        raise SystemExit(1)


def upsert(db, code, dates):
    """把 [(date, pe), ...] 按批 UPSERT 进 D1。"""
    vals = [f"('{code}', '{d}', {v})" for d, v in dates]
    written = 0
    for i in range(0, len(vals), BATCH):
        chunk = vals[i:i + BATCH]
        sql = ("INSERT INTO pe_history (stock_code, trade_date, pe_ttm) VALUES\n" + ",\n".join(chunk) +
               " ON CONFLICT(stock_code, trade_date) DO UPDATE SET pe_ttm = excluded.pe_ttm;")
        ok, _r, _m, err = execute_sql_retry(db, sql)
        if not ok:
            print(f'{code}: UPSERT 失败（第 {i} 行起）{err}')
            return written, False
        written += len(chunk)
    return written, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', help='逗号分隔的股票代码')
    ap.add_argument('--missing', action='store_true', help='自动找 pe_history 为空的股票')
    ap.add_argument('--all', action='store_true', help='全部 tracked 股票')
    ap.add_argument('--purge', action='store_true',
                    help='旧语义：先 DELETE 该股票全部 PE 行再整只重插（吃掉整只股票的写额度，慎用）')
    ap.add_argument('--dry-run', action='store_true', help='只统计要写多少行，不写 D1')
    args = ap.parse_args()

    db = find_db()
    if not db:
        raise SystemExit('D1 不存在')
    codes = load_codes_from_d1(db, 'all' if args.all else ('missing' if args.missing else ''), args.code)
    if not codes:
        print('没有需要回填的股票')
        return

    if args.purge:
        print(f'[WARN] --purge 会先 DELETE 每只股票的全部 PE 行再整只重插；'
              f'{len(codes)} 只 × ~{PE_DAYS} 行 ≈ {len(codes) * PE_DAYS * 2:,} 行写（含删除计写）。')

    have_by_code = fetch_d1_rows(db)
    stock_by_code = fetch_stocks(db)
    conn = connect_market(STOCK_DB)
    cur = conn.cursor()
    total_new = total_upd = total_purged = 0
    skipped = 0
    classes = {'SYNC': [], 'MANUAL': [], 'NO-PE': []}
    no_data = []
    for code in codes:
        stock = stock_by_code.get(code)
        if stock is None:
            print(f'{code}: D1 股票不存在，待人工核查')
            no_data.append(code)
            continue
        try:
            latest = latest_pe(cur, code)
        except (TypeError, ValueError) as exc:
            print(f'{code}: 本地最新行情无效，待人工核查: {exc}')
            no_data.append(code)
            continue
        if latest is None:
            print(f'{code}: 本地无最新行情，待人工核查')
            no_data.append(code)
            continue
        date, pe_new = latest
        have = have_by_code.get(code, {})
        category = classify_pe(stock.get('pe_current'), pe_new, have, stock.get('pe_date'))
        value = None if category == 'NO-PE' else round(pe_new, 2)
        classes[category].append((code, stock.get('pe_current'), pe_new, date, stock.get('pe_date')))
        rows = fetch_pe(cur, code)
        if args.purge:
            if rows:
                if args.dry_run:
                    print(f'{code}: [DRY] purge 需 {len(rows)} 插 + 删除 {len(have)} 行')
                else:
                    ok, _r, _m, err = execute_sql_retry(db, 'DELETE FROM pe_history WHERE stock_code=?', (code,))
                    if not ok:
                        raise SystemExit(f'{code}: DELETE 失败 {err}')
                    n, ok2 = upsert(db, code, rows)
                    if not ok2:
                        raise SystemExit(f'{code}: UPSERT 未完成，停止且不更新股票 PE')
                    total_purged += 1
                    print(f'{code}: purge 重灌 {n} 条')
                total_new += len(rows)
            else:
                print(f'{code}: 无非空 PE 历史；不清理历史')
        else:
            todo = [(d, v) for d, v in rows
                    if d not in have or have[d] is None or abs(float(have[d]) - float(v)) > TOL]
            n_new = sum(1 for d, _v in todo if d not in have)
            n_upd = len(todo) - n_new
            if not todo:
                skipped += 1
                print(f'{code}: 无需变更（D1 {len(have)} 行 / 本地 {len(rows)} 行）')
            elif args.dry_run:
                print(f'{code}: [DRY] 需写 {len(todo)} 行（新增 {n_new} / 更新 {n_upd}；D1 现有 {len(have)}，本地 {len(rows)}）')
            else:
                n, ok2 = upsert(db, code, todo)
                if not ok2:
                    raise SystemExit(f'{code}: UPSERT 未完成，停止且不更新股票 PE')
                print(f'{code}: 写入 {n} 行（新增 {n_new} / 更新 {n_upd}；D1 原有 {len(have)}）')
            total_new += n_new
            total_upd += n_upd
        if not args.dry_run and category != 'MANUAL':
            sync_stock_pe(db, code, value, date, stock.get('ttm_buy_range'))
    conn.close()
    tag = '[DRY] ' if args.dry_run else ''
    print(f'{tag}完成：涉及 {len(codes)} 只，跳过 {skipped} 只（无需变更），'
          f'新增 {total_new} 行 / 更新 {total_upd} 行'
          + (f'，purge 重灌 {total_purged} 只' if total_purged else ''))
    for category, items in classes.items():
        print('%s %s: %d 只' % (tag, category, len(items)))
        for code, old, latest, date, old_date in items:
            print('  %s %s 原PE=%s 最新PE=%s 最新日=%s 原pe_date=%s' % (category, code, old, latest, date, old_date))
    if no_data:
        print('%s待人工（股票或最新行情缺失）: %d 只 %s' % (tag, len(no_data), ', '.join(no_data)))
    print('%s预计 stocks 更新 %d 行（SYNC + NO-PE），MANUAL 不覆盖' % (
        tag, len(classes['SYNC']) + len(classes['NO-PE'])))


if __name__ == '__main__':
    main()
