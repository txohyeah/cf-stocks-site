"""Offline rule tests; no D1 calls or market-data mutations."""
import contextlib
import datetime
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import check_valuation_anchor as gate


def block(text, bid=1, **fields):
    return dict(id=bid, module_key='valuation', block_type='text',
                data_json=json.dumps(dict(text=text, **fields), ensure_ascii=False))


class ValuationRules(unittest.TestCase):
    def rows(self, blocks, actual=None, check='E2'):
        return [r for r in gate.check_e2_e7_e8(blocks, actual) if r['check'] == check]

    def test_e2_boundaries(self):
        for multiple, expected in ((12, 'info'), (12.0001, 'yellow'),
                                   (20, 'yellow'), (20.0001, 'red')):
            with self.subTest(multiple=multiple):
                row, = self.rows([block('PS %s' % multiple)], {'ps_ttm': 10})
                self.assertEqual(row['severity'], expected)
                self.assertEqual(row['ratio'], multiple / 10)

    def test_cambrian_counterexample(self):
        row, = self.rows([block('PS 30')], {'ps_ttm': 50.2921})
        self.assertEqual(row['severity'], 'info')

    def test_actual_ps_missing_or_invalid_is_one_info(self):
        for value in (None, '', 0, -1, 'bad', float('nan'), float('inf')):
            with self.subTest(value=value):
                rows = self.rows([block('PS 20'), block('PS 30', 2)], {'ps_ttm': value})
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['severity'], 'info')
                self.assertEqual(rows[0]['evidence'], '缺实际 ps_ttm，无法对拍')

    def test_no_ps_no_e2(self):
        self.assertEqual(self.rows([block('PE 20')]), [])

    def test_declared_segment_ps_is_not_compared_to_whole_company(self):
        self.assertEqual(self.rows([block('液冷 PS 30', scope='分部')],
                                   {'ps_ttm': 1}), [])

    def test_growth_requires_scope_and_reason(self):
        row, = self.rows([block('PS 15', scope='全公司')], {'ps_ttm': 10})
        self.assertIn('scope 显式全公司', row['evidence'])
        self.assertIn('口径', row['evidence'])
        self.assertIn('理由说明', row['evidence'])

    def test_e7_branch_and_ratio_are_both_required(self):
        for text, expected in (('液冷 PS 15', 0), ('液冷 PS 15.0001', 1),
                               ('PS 20', 0)):
            with self.subTest(text=text):
                self.assertEqual(len(self.rows([block(text)], {'ps_ttm': 10}, 'E7')), expected)

    def test_independent_blocks_are_branch_clues(self):
        rows = self.rows([block('成熟业务 PS 20'), block('新增业务 PE 10', 2)],
                         {'ps_ttm': 10, 'pe_ttm': 10}, 'E7')
        self.assertEqual(len(rows), 1)

    def test_duplicate_block_is_not_independent_branch(self):
        self.assertEqual(self.rows([block('PS 20'), block('PS 20', 2)],
                                   {'ps_ttm': 10}, 'E7'), [])

    def test_explicit_scope_does_not_trigger_e7(self):
        for fields in ({'scope': '全公司'}, {'scope': '分部'}, {'scope': '期权'}):
            with self.subTest(fields=fields):
                self.assertEqual(self.rows([block('液冷 PS 30', **fields)],
                                           {'ps_ttm': 10}, 'E7'), [])
        for prefix in ('scope:全公司', 'scope=分部', '口径：全公司',
                       '全公司口径：', '分部口径：', '口径：分部'):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.rows([block(prefix + '\n液冷 PS 30')],
                                           {'ps_ttm': 10}, 'E7'), [])

    def test_segment_table_does_not_exempt_outside_prose(self):
        b = dict(id=1, data_json={'headers': ['分部', '倍数'],
                                  'rows': [['液冷', 'PS 30']], 'text': '机器人 PS 40'})
        rows = self.rows([b], {'ps_ttm': 10}, 'E7')
        self.assertEqual(len(rows), 1)
        self.assertIn('表格外文本', rows[0]['scope_source'])
        self.assertEqual(rows[0]['multiple'], 40)

    def test_pe_ratio_uses_actual_pe_not_ps(self):
        self.assertEqual(self.rows([block('机器人 PE 15')],
                                   {'ps_ttm': 1, 'pe_ttm': 10}, 'E7'), [])
        row, = self.rows([block('机器人 PE 16')],
                         {'ps_ttm': 100, 'pe_ttm': 10}, 'E7')
        self.assertEqual(row['ratio'], 1.6)
        self.assertEqual(row['multiple_kind'], 'PE')

    def test_missing_actual_cannot_trigger_e7(self):
        self.assertEqual(self.rows([block('液冷 PS 30 PE 200')], {}, 'E7'), [])

    def test_e8_strict_threshold_and_pe_usage(self):
        for pe, text, count in ((100, 'PE 30', 0), (100.0001, 'PE 30', 1),
                                (200, 'PS 30', 0), (None, 'PE 30', 0)):
            with self.subTest(pe=pe, text=text):
                rows = self.rows([block(text)], {'pe_ttm': pe}, 'E8')
                self.assertEqual(len(rows), count)
                if rows:
                    self.assertEqual(rows[0]['severity'], 'info')

    def test_e8_once_per_stock_and_never_uses_pe_current(self):
        blocks = [block('PE 30'), block('PE 40', 2)]
        self.assertEqual(len(self.rows(blocks, {'pe_ttm': 200}, 'E8')), 1)
        stock = dict(code='TEST', pe_current=200, pe_date=datetime.date.today().strftime('%Y%m%d'))
        rows = gate.check_stock(stock, blocks, actual={'pe_ttm': 50})
        self.assertFalse(any(r['check'] == 'E8' for r in rows))

    def test_new_results_are_deduplicated_and_deterministic(self):
        blocks = [block('液冷 PS 30 PE 200')] * 2
        actual = {'ps_ttm': 10, 'pe_ttm': 120}
        first = gate.check_e2_e7_e8(blocks, actual)
        self.assertEqual(first, gate.check_e2_e7_e8(blocks, actual))
        self.assertEqual(len(first), len({(r['check'], r['evidence']) for r in first}))

    def test_cli_strict_preserves_red_exit_semantics_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            site = str(Path(tmp) / 'site.sqlite')
            market = str(Path(tmp) / 'market.sqlite')
            conn = sqlite3.connect(site)
            conn.executescript('CREATE TABLE stocks(code TEXT,pe_current REAL,pe_date TEXT);'
                               'CREATE TABLE stock_modules(id INTEGER,stock_code TEXT,module_key TEXT);'
                               'CREATE TABLE module_blocks(id INTEGER,module_id INTEGER,data_json TEXT);')
            conn.execute('INSERT INTO stocks VALUES(?,?,?)', ('TEST', 20, datetime.date.today().strftime('%Y%m%d')))
            conn.execute('INSERT INTO stock_modules VALUES(1,?,?)', ('TEST', 'valuation'))
            conn.execute('INSERT INTO module_blocks VALUES(1,1,?)', ('{"text":"PS 30"}',))
            conn.commit()
            conn.close()
            conn = sqlite3.connect(market)
            conn.executescript('CREATE TABLE stock_basic(ts_code TEXT,industry TEXT);'
                               'CREATE TABLE daily_basic(ts_code TEXT,trade_date TEXT,ps_ttm REAL,pe_ttm REAL);'
                               "INSERT INTO daily_basic VALUES('TEST','20261029',10,20);")
            conn.commit()
            conn.close()
            args = ['gate', '--strict', '--site-db', site, '--stock-db', market, '--json', '-']
            with patch.object(sys, 'argv', args), patch.object(gate, 'one', side_effect=AssertionError('D1 forbidden')):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(gate.main(), 1)
            conn = sqlite3.connect(market)
            conn.execute('UPDATE daily_basic SET ps_ttm=30')  # isolated test fixture only
            conn.commit()
            conn.close()
            for strict in ([], ['--strict']):
                args = ['gate', '--site-db', site, '--stock-db', market, '--json', '-'] + strict
                with patch.object(sys, 'argv', args), patch.object(gate, 'one', side_effect=AssertionError('D1 forbidden')):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(gate.main(), 0)


if __name__ == '__main__':
    unittest.main()
