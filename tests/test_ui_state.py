"""新界面的状态层（不依赖 Tk）：表单检查、设置 JSON、FID 预览、结果行与统计、后台运行器。"""
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
from batch_engine import recommended_workers
from parcel_ui.controller import BatchRunner
from parcel_ui.state import (FIELD_KEYS, JobForm, ResultRow, RunStats, clean_path, clock_text, compact_ranges,
                             default_template, fid_summary, format_duration, same_path)


def valid_form(folder):
    source = Path(folder) / '宗地.shp'
    source.write_bytes(b'')
    return JobForm(source=str(source), output=str(Path(folder) / '成果'),
                   fields={'parcel_id': 'ZDDM', 'owner': 'QLRMC', 'area': '', 'village': '', 'group': ''})


class JobFormTests(unittest.TestCase):
    def test_config_keeps_the_saved_settings_format(self):
        with tempfile.TemporaryDirectory() as folder:
            config = valid_form(folder).to_config()
        self.assertEqual(set(config), {'sources', 'template', 'output', 'template_base_scale', 'workers',
                                       'paper_tolerance_mm', 'preview_dpi', 'previews', 'inline_images',
                                       'jzd_table', 'djdcb', 'dxf_title_block', 'adapter', 'require_dwg',
                                       'accoreconsole_path', 'simple_export', 'resume'})
        self.assertEqual(config['jzd_table'], {'preparer': '', 'reviewer': '', 'table_date': '',
                                               'coord_decimals': 2, 'edge_decimals': 2})
        self.assertEqual(config['djdcb'], {'marker_type': '无标志', 'line_type': '两点连线',
                                           'survey_unit': '',
                                           'survey_date': ''})
        self.assertTrue(config['simple_export'])
        source = config['sources'][0]
        self.assertEqual(set(source), {'path', 'encoding', 'fields', 'oids'})
        self.assertEqual(set(source['fields']), set(FIELD_KEYS) | {'owner_id'})
        self.assertIsNone(source['fields']['owner_id'])
        self.assertIsNone(source['fields']['area'])
        self.assertEqual((config['template_base_scale'], config['paper_tolerance_mm'], config['preview_dpi']), (4000, 5.0, 180))
        self.assertEqual(config['workers'], recommended_workers())
        self.assertTrue(config['resume'])

    def test_empty_form_lists_issues_in_page_order(self):
        issues = JobForm().issues()
        self.assertEqual([(issue.page, issue.key) for issue in issues],
                         [('data', 'source'), ('data', 'output'), ('fields', 'parcel_id'), ('fields', 'owner')])
        self.assertTrue(Path(default_template()).is_file())

    def test_valid_form_has_no_issues_and_checks_fields_against_layer(self):
        with tempfile.TemporaryDirectory() as folder:
            form = valid_form(folder)
            self.assertEqual(form.issues(['ZDDM', 'QLRMC']), [])
            form.fields['area'] = 'MJ'
            issues = form.issues(['ZDDM', 'QLRMC'])
        self.assertEqual([(issue.page, issue.key) for issue in issues], [('fields', 'area')])
        self.assertIn('MJ', issues[0].message)

    def test_village_or_group_can_replace_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            form = valid_form(folder)
            form.fields['owner'] = ''
            form.fields['village'] = 'CUN'
            self.assertEqual(form.issues(), [])

    def test_numeric_options_are_validated_with_friendly_messages(self):
        with tempfile.TemporaryDirectory() as folder:
            form = valid_form(folder)
            form.workers, form.tolerance, form.base_scale, form.dpi, form.oids = '0', '31', 'abc', '99', '5-1'
            issues = {issue.key: issue.message for issue in form.issues()}
            self.assertEqual(set(issues), {'workers', 'tolerance', 'base_scale', 'dpi', 'oids'})
            self.assertIn('并行进程数', issues['workers'])
            self.assertIn('0至30', issues['tolerance'])
            with self.assertRaises(ValueError):
                form.to_config()
            form.oids = '1,x'
            self.assertIn('只能包含数字', {i.key: i.message for i in form.issues()}['oids'])

    def test_wrong_paths_are_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            form = valid_form(folder)
            form.source = str(Path(folder) / '宗地.dbf')
            form.template = str(Path(folder) / '没有.dxf')
            Path(folder, '文件').write_text('x')
            form.output = str(Path(folder) / '文件')
            keys = [(issue.key, issue.message) for issue in form.issues()]
        self.assertEqual([key for key, _ in keys], ['source', 'template', 'output'])
        self.assertIn('.shp', keys[0][1])

    def test_settings_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            form = valid_form(folder)
            form.oids, form.workers, form.dpi, form.previews, form.inline = '3,7-9', '1', '300', False, False
            form.tolerance, form.base_scale, form.encoding = '2.5', '2000', 'GB18030'
            form.jzd_preparer, form.jzd_reviewer, form.jzd_date = '张三', '李四', '2026年01月02日'
            form.jzd_coord_decimals, form.jzd_edge_decimals = '3', '2'
            form.djdcb_marker, form.djdcb_line = '瓷标志', '围墙'
            form.djdcb_unit, form.djdcb_date, form.simple_export = '测试单位', '2026年01月03日', False
            loaded = JobForm.from_config(form.to_config())
        self.assertEqual(loaded, form)

    def test_loading_keeps_missing_keys_and_joins_oid_lists(self):
        base = JobForm(output='D:/成果', workers='3', dpi='200')
        loaded = JobForm.from_config({'sources': [{'path': 'a.shp', 'oids': [1, 2, 5],
                                                   'fields': {'parcel_id': 'ZDDM'}}], 'preview_dpi': 150.0}, base)
        self.assertEqual((loaded.source, loaded.oids, loaded.output, loaded.workers, loaded.dpi), ('a.shp', '1,2,5', 'D:/成果', '3', '150'))
        self.assertEqual(loaded.fields, {'parcel_id': 'ZDDM', 'owner': '', 'area': '', 'village': '', 'group': ''})
        self.assertEqual(base.dpi, '200')
        for config in ({}, {'sources': []}, {'sources': [{}]}, []):
            with self.assertRaises(ValueError):
                JobForm.from_config(config)


class TextHelperTests(unittest.TestCase):
    def test_fid_summary(self):
        self.assertEqual(fid_summary('')[0], 'muted')
        self.assertIn('共 12 条', fid_summary('', 12)[1])
        self.assertEqual(fid_summary('1-3,8'), ('ok', '将出图 4 宗：1–3, 8'))
        tone, text = fid_summary('4-6', 5)
        self.assertEqual(tone, 'warn')
        self.assertIn('2 个超出图层范围（0–4）', text)
        self.assertEqual(fid_summary('a')[0], 'bad')

    def test_compact_ranges(self):
        self.assertEqual(compact_ranges([20, 10, 11, 12]), '10–12, 20')
        self.assertEqual(compact_ranges([1, 2]), '1, 2')
        self.assertTrue(compact_ranges(range(0, 40, 2), limit=3).endswith('…'))

    def test_paths(self):
        self.assertEqual(clean_path('  "C:\\数据\\宗地.shp" '), 'C:\\数据\\宗地.shp')
        self.assertEqual(clean_path("'a b'"), 'a b')
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(same_path(folder, folder + '/.'))
            self.assertFalse(same_path(folder, ''))

    def test_durations(self):
        self.assertEqual(format_duration(None), '—')
        self.assertEqual(format_duration(3.25), '3.2 秒')
        self.assertEqual(format_duration(42), '42 秒')
        self.assertEqual(format_duration(125), '2 分 05 秒')
        self.assertEqual(format_duration(7260), '2 小时 01 分')
        self.assertEqual(clock_text(5), '0:05')
        self.assertEqual(clock_text(750), '12:30')
        self.assertEqual(clock_text(3723), '1:02:03')


class ResultTests(unittest.TestCase):
    REVIEW = {'number': 2, 'oid': 7, 'parcel_id': 'JC002', 'stem': '002_src0007_JC002', 'status': 'review',
              'seconds': 3.21, 'J_placed': 10, 'J_expected': 12, 'mandatory_J': 3, 'dividers': 4,
              'owner_covered': 3, 'owner_expected': 4, 'scale': 500, 'circle_overlaps': 1, 'red_crossings': 0}

    def test_review_row(self):
        row = ResultRow.from_result(self.REVIEW)
        self.assertEqual((row.status_text, row.tone, row.j_text, row.owners_text, row.seconds_text),
                         ('需复核', 'warn', '10/12', '3/4', '3.2 秒'))
        self.assertEqual(row.notes(), ['J 未放 2 个', '临边名称未放 1 个'])
        self.assertTrue(row.matches('review') and not row.matches('failed') and row.matches('all'))
        self.assertEqual(row.files('/out')['csv'], Path('/out/002_src0007_JC002.界址点.csv'))

    def test_failed_row_without_layout_numbers(self):
        row = ResultRow.from_result({'number': 3, 'oid': 9, 'parcel_id': 'X', 'stem': 's', 'status': 'failed',
                                     'error': '缺少字段', 'seconds': 0})
        self.assertEqual((row.j_text, row.notes(), row.generated), ('—', ['缺少字段'], False))
        self.assertTrue(row.matches('failed'))
        cancelled = ResultRow.from_result({'number': 4, 'status': 'cancelled'})
        self.assertEqual(cancelled.notes(), ['已停止'])
        self.assertTrue(cancelled.matches('failed'))

    def test_run_stats(self):
        stats = RunStats()
        self.assertIsNone(stats.remaining())
        stats.add({'done': 1, 'total': 4, 'seconds': 2.0, 'result': {'status': 'ok'}})
        stats.add({'done': 2, 'total': 4, 'seconds': 4.0, 'result': {'status': 'review'}})
        self.assertEqual((stats.fraction, stats.remaining(), stats.counts['review']), (0.5, 4.0, 1))
        stats.finish({'requested': 4, 'generated': 3, 'review': 1, 'failed': 1, 'cancelled': 0, 'seconds': 9})
        self.assertEqual(stats.counts, {'ok': 2, 'review': 1, 'failed': 1, 'cancelled': 0})
        self.assertEqual((stats.total, stats.elapsed), (4, 9.0))


class RunnerTests(unittest.TestCase):
    def wait_events(self, runner, kinds, timeout=5):
        events, end = [], time.time() + timeout
        while time.time() < end and not any(kind in kinds for kind, _ in events):
            events += runner.drain()
            time.sleep(.01)
        return events

    def test_progress_and_completion_are_queued(self):
        def fake(config, progress, cancel):
            progress({'done': 1, 'total': 1, 'seconds': .1, 'result': {'status': 'ok'}})
            return {'summary': {}, 'results': [], 'output': config['output']}
        runner = BatchRunner(fake)
        runner.start({'output': 'x'})
        events = self.wait_events(runner, {'complete'})
        self.assertEqual([kind for kind, _ in events], ['progress', 'complete'])
        self.assertEqual(events[-1][1]['output'], 'x')

    def test_errors_and_cancel(self):
        started = threading.Event()

        def fake(config, progress, cancel):
            started.set()
            if not cancel.wait(5):
                raise AssertionError('未收到停止信号')
            raise ValueError('没有可生成的宗地。')
        runner = BatchRunner(fake)
        runner.start({})
        self.assertTrue(started.wait(5))
        with self.assertRaises(RuntimeError):
            runner.start({})
        runner.stop()
        events = self.wait_events(runner, {'error'})
        self.assertEqual(events, [('error', '没有可生成的宗地。')])


if __name__ == '__main__':
    unittest.main()
