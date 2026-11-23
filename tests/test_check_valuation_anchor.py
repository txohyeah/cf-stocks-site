"""Offline rule tests; no D1 calls or market-data mutations."""
from collections import Counter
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

    def test_real_price_snapshots_bypass_e7(self):
        samples = (
            (5756, '当前估值位置：850.9 元 / 9953 亿 / PE(TTM) 48.7x，近 250 日分位 1%（区间 46-103x，中位 71.7x）', 850.9, 48.7),
            (5755, '🎯 结论：当前 850.9 元 / PE(TTM) 48.7x 处合理区——分位仅 1%', 850.9, 48.7),
            (5793, '当前 108.69 元 / PE(TTM) 75x 处高估区（分位 77%）', 108.69, 75),
            (5299, '当前估值位置：34.9 元 / 998 亿 / PE(TTM) 47x（近 250 日分位 22%）', 34.9, 47),
            (5917, '当前 249.44 元 / PE(TTM) 52.4x 处高估区边缘', 249.44, 52.4),
        )
        for bid, text, price, multiple in samples:
            with self.subTest(block_id=bid):
                blocks = [block(text, bid), block('PS 10', 2)]
                actual = {'close': price * 10 / multiple, 'pe_ttm': 10}
                classified = Counter()
                rows = gate.check_e2_e7_e8(blocks, actual, kind_counts=classified)
                self.assertEqual(classified, {'snapshot': 1, 'undefined': 1})
                self.assertFalse(any(r['check'] in ('E7', 'E9') for r in rows))
                legacy = gate.check_e2_e7_e8(blocks, actual, legacy=True)
                self.assertTrue(any(r['check'] == 'E7' and r['severity'] == 'red' for r in legacy))

    def test_true_pe_anchors_remain_red(self):
        for text, high in (
            ('PE(TTM) 35-45x 为合理区', 45),
            ('高估区 | PE>52x | 透支', 52),
            ('合理区 | PE 25-35x | 分批建仓 | 高估区 | PE>42x', 42),
            ('PE(TTM) 22-32x | 高估区 | PE(TTM)>32x', 32),
            ('合理价 | PE 12-15（周期股） | 31-39 元', 15),
        ):
            with self.subTest(text=text):
                row, = self.rows([block(text), block('PS 10', 2)], {'pe_ttm': 5}, 'E7')
                self.assertEqual((row['severity'], row['multiple']), ('red', high))

    def test_snapshot_inconsistent_denominator_defaults_to_info(self):
        examples = (
            ('现价 100 元 / PE(TTM) 50x，处高估区', {'close': 60, 'pe_ttm': 10}, 2, 6),
            ('当前 10 元 / 150 亿 / PS(TTM) 5x', {'total_mv': 600000, 'ps_ttm': 4}, 30, 15),
            ('当前 10 元/PS(TTM) 5x', {'total_share': 150000, 'total_mv': 600000, 'ps_ttm': 4}, 30, 15),
        )
        for text, actual, implied, current in examples:
            with self.subTest(text=text):
                row, = gate.check_e2_e7_e8([block(text)], actual)
                self.assertEqual((row['check'], row['severity']), ('E9', 'info'))
                self.assertTrue(row['evidence'].startswith('快照已过期 | block 1'))
                self.assertNotIn('抄错', row['evidence'])
                self.assertEqual(row['implied_ttm_denominator'], implied)
                self.assertEqual(row['actual_ttm_denominator'], current)
        self.assertEqual(gate.check_e2_e7_e8([block('当前 13 元 / PE(TTM) 10x')],
                                            {'close': 10, 'pe_ttm': 10}), [])

    def test_snapshot_e9_requires_nearly_unchanged_price_for_yellow(self):
        for price, severity in ((90, 'info'), (95, 'yellow'), (100, 'yellow'),
                                (110, 'info'), (150, 'info')):
            with self.subTest(price=price):
                rows = gate.check_e2_e7_e8([block('当前 %s 元 / PE(TTM) 50x' % price)],
                                         {'close': 100, 'pe_ttm': 10})
                row, = rows
                self.assertEqual((row['check'], row['severity']), ('E9', severity))
                self.assertEqual('疑似快照抄错' in row['evidence'], severity == 'yellow')

    def test_feilong_forward_uses_market_value(self):
        text = '2027 年液冷规模化给 PS 6-10x（年化营收 46-50 亿→276-500 亿），当前 283 亿处区间下沿'
        row, = gate.check_e2_e7_e8([block(text, 5587)], {'total_mv': 2830000, 'ps_ttm': 1})
        self.assertEqual((row['check'], row['severity'], row['kind']), ('E10', 'info', 'forward'))
        self.assertEqual(row['implied_market_value_yi'], (276, 500))
        self.assertEqual(row['actual_market_value_yi'], 283)

    def test_forward_deviation_and_missing_data_are_info(self):
        text = '2026E净利 10 亿 × PE 10x（营收 80 亿）'
        for cap in (0, 60, 100, 119, 120, 150, 151):
            with self.subTest(market_value=cap):
                row, = gate.check_e2_e7_e8([block(text)], {'total_mv': cap * 10000})
                self.assertEqual(row['severity'], 'info')
        row, = gate.check_e2_e7_e8([block('前瞻 PS 30x，预测净利 12 亿')], {'ps_ttm': 1})
        self.assertEqual(row['severity'], 'info')
        self.assertIn('forward 锚缺预测分母，待核', row['evidence'])
        row, = gate.check_e2_e7_e8([block(text, scope='分部')], {'total_mv': 99999999})
        self.assertEqual(row['severity'], 'info')
        self.assertNotIn('actual_market_value_yi', row)
        row, = gate.check_e2_e7_e8([block('2027E 营收 | 46 亿至 50 亿 | PS 6-10x')],
                                  {'total_mv': 2830000})
        self.assertEqual(row['implied_market_value_yi'], (276, 500))
        row, = gate.check_e2_e7_e8([block('前瞻 PS 30x（TTM 营收 12 亿）')])
        self.assertIn('forward 锚缺预测分母，待核', row['evidence'])

    def test_forward_yellow_only_when_same_year_cumulative_exceeds_forecast(self):
        examples = (
            ('2026E 营收 8-10 亿 × PS 5x', ('20260930', 11e8, 1e8), 'yellow'),
            ('2026E 净利 8-10 亿 × PE 5x', ('20260930', 100e8, 11e8), 'yellow'),
            ('26E 营收 10 亿 × PS 5x', ('20260930', 10e8, 100e8), 'info'),
            ('2026E 净利 8-10 亿 × PE 5x', ('20260930', 100e8, 9e8), 'info'),
            ('2027E 营收 10 亿 × PS 5x', ('20260930', 11e8, 1e8), 'info'),
            ('2026E 扣非净利 10 亿 × PE 5x', ('20260930', 30e8, 11e8), 'info'),
            ('2026E Q4 净利 10 亿 × PE 5x', ('20260930', 30e8, 11e8), 'info'),
            ('前瞻 PS 5x（营收 10 亿）', ('20260930', 11e8, 1e8), 'info'),
            ('2026E 营收 10 亿 × PS 5x', ('20260930', None, 11e8), 'info'),
        )
        for text, report, severity in examples:
            with self.subTest(text=text, report=report):
                row, = gate.check_e2_e7_e8([block(text)], {'income_report': report})
                self.assertEqual((row['check'], row['severity']), ('E10', severity))
                if severity == 'yellow':
                    self.assertEqual(row['evidence'],
                                     '预测分母已被报表证伪 | block 1 | 预测全年 10 亿 | 已披露累计 11 亿（end_date=20260930）')
        for scope in ('分部', '期权'):
            row, = gate.check_e2_e7_e8([block('2026E 营收 10 亿 × PS 5x', scope=scope)],
                                      {'income_report': ('20260930', 11e8, 1e8)})
            self.assertEqual(row['severity'], 'info')

    def test_excluded_claims_emit_info(self):
        for bid, text, kind in (
            (5376, '旧地基已作废：原用「2026E 净利 8 亿 × PE[25,35] = 200-280 亿 → 77-108 元」，两处均失真', 'void'),
            (6074, '液冷收入超预期可上修至 PS 10x', 'scenario'),
            (6724, 'PE(TTM)\t975.5x\t利润谷底（2025H1 归母仅 0.74 亿）导致失真，不具参考性', 'void'),
            (7140, 'PE(TTM) 162.9x（TTM 归母 0.68 亿，涨价期 TTM 口径滞后显贵）；前瞻口径：26E 归母 14-16 亿', 'void'),
            (5265, '风险提示\n估值透支：年内 +117%、PE(TTM) 66x，已定价大量 2027 预期', 'risk'),
        ):
            with self.subTest(block_id=bid):
                row, = gate.check_e2_e7_e8([block(text, bid)], {'pe_ttm': 1, 'ps_ttm': 1})
                self.assertEqual((row['check'], row['severity'], row['kind']), ('E11', 'info', kind))

    def test_context_is_limited_to_sentence_row_and_window(self):
        for text in (
            '旧地基已作废。PS 30',
            '| 作废 | 无倍数 |\n| 合理区 | PS 30 |',
            '作废' + '甲' * 80 + 'PS 30',
        ):
            with self.subTest(text=text):
                row, = self.rows([block(text)], {'ps_ttm': 10})
                self.assertEqual(row['severity'], 'red')
        table = {'rows': [['旧地基作废', 'PS 99'], ['合理区', 'PS 30']]}
        rows = gate.check_e2_e7_e8([table], {'ps_ttm': 10})
        self.assertEqual([(r['check'], r['severity']) for r in rows], [('E11', 'info'), ('E2', 'red')])
        self.assertEqual(rows[1]['ps'], 30)

    def test_bare_ps_retains_legacy_behavior(self):
        for actual in ({'ps_ttm': 50.2921}, {'ps_ttm': 10}):
            blocks = [block('PS 30')]
            self.assertEqual(gate.check_e2_e7_e8(blocks, actual),
                             gate.check_e2_e7_e8(blocks, actual, legacy=True))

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
            conn.execute('INSERT INTO module_blocks VALUES(2,1,?)',
                         ('{"text":"2026E 净利 10 亿 × PE 5x"}',))
            conn.commit()
            conn.close()
            conn = sqlite3.connect(market)
            conn.executescript('CREATE TABLE stock_basic(ts_code TEXT,industry TEXT);'
                               'CREATE TABLE daily_basic(ts_code TEXT,trade_date TEXT,ps_ttm REAL,pe_ttm REAL);'
                               "INSERT INTO daily_basic VALUES('TEST','20261029',10,20);"
                               'CREATE TABLE income(ts_code TEXT,end_date TEXT,report_type TEXT,'
                               'revenue REAL,n_income_attr_p REAL);'
                               "INSERT INTO income VALUES('TEST','20260630','1',0,500000000);"
                               "INSERT INTO income VALUES('TEST','20260930','1',0,1100000000);"
                               "INSERT INTO income VALUES('TEST','20261231','2',0,500000000);")
            conn.commit()
            conn.close()
            args = ['gate', '--strict', '--site-db', site, '--stock-db', market, '--json', '-']
            with patch.object(sys, 'argv', args), patch.object(gate, 'one', side_effect=AssertionError('D1 forbidden')):
                with contextlib.redirect_stdout(io.StringIO()) as stream:
                    self.assertEqual(gate.main(), 1)
                forward, = [r for r in json.loads(stream.getvalue())['rows'] if r['check'] == 'E10']
                self.assertEqual(forward['severity'], 'yellow')
                self.assertIn('end_date=20260930', forward['evidence'])
            conn = sqlite3.connect(market)
            conn.execute('UPDATE daily_basic SET ps_ttm=30')  # isolated test fixture only
            conn.commit()
            conn.close()
            for strict in ([], ['--strict'], ['--legacy']):
                args = ['gate', '--site-db', site, '--stock-db', market, '--json', '-'] + strict
                with patch.object(sys, 'argv', args), patch.object(gate, 'one', side_effect=AssertionError('D1 forbidden')):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(gate.main(), 0)


if __name__ == '__main__':
    unittest.main()
