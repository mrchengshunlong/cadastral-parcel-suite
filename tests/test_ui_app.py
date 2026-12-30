"""新界面的窗口流程（需要 Tk 显示，无显示环境时跳过）：读取字段、输入检查、设置文件、后台出图与关闭。

后台引擎用 FakeRunner 代替：测试直接放入引擎会发出的事件，再调用 app.poll() 模拟一次轮询。
"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
import tkinter as tk

import shapefile

from parcel_ui import ParcelApp
from parcel_ui.app import GALLERY_NAME, TITLE
from parcel_ui.state import FIELD_KEYS, PAGES

PRJ = ('PROJCS["CGCS2000_3_Degree_GK_CM_120E",GEOGCS["GCS_China_Geodetic_Coordinate_System_2000",'
       'DATUM["D_China_2000",SPHEROID["CGCS2000",6378137.0,298.257222101]],PRIMEM["Greenwich",0.0],'
       'UNIT["Degree",0.0174532925199433]],PROJECTION["Gauss_Kruger"],PARAMETER["False_Easting",500000.0],'
       'PARAMETER["False_Northing",0.0],PARAMETER["Central_Meridian",120.0],PARAMETER["Scale_Factor",1.0],'
       'PARAMETER["Latitude_Of_Origin",0.0],UNIT["Meter",1.0]]')


def write_layer(folder, name='宗地.shp', prj=True, fields=('ZDDM', 'QLRMC', 'SCMJ')):
    """两宗相邻的正方形宗地（带 .cpg，UTF-8）。"""
    path = Path(folder) / name
    with shapefile.Writer(str(path), shapeType=shapefile.POLYGON, encoding='utf-8') as writer:
        for field in fields:
            writer.field(field, 'C', size=40)
        for index in range(2):
            x = 500000 + index * 20
            writer.poly([[(x, 3000000), (x, 3000020), (x + 20, 3000020), (x + 20, 3000000), (x, 3000000)]])
            writer.record(*['%s-%d' % (field, index) for field in fields])
    if prj:
        path.with_suffix('.prj').write_text(PRJ, encoding='utf-8')
    path.with_suffix('.cpg').write_text('UTF-8', encoding='ascii')
    return path


def result(number, status='ok', **extra):
    """与 batch_engine._run_case 返回值结构相同的单宗结果。"""
    item = {'number': number, 'oid': number - 1, 'parcel_id': 'ZD%03d' % number, 'source': 'x.shp',
            'stem': '%03d_src%04d_ZD%03d' % (number, number - 1, number), 'status': status, 'seconds': 1.25}
    if status in ('ok', 'review'):
        item.update(J_placed=8 if status == 'ok' else 7, J_expected=8, mandatory_J=2, dividers=3, owner_covered=2,
                    owner_expected=2, scale=500, circle_overlaps=0, red_crossings=0, neighbor_count=3, attempts=1,
                    cached=False)
    else:
        item['error'] = '测试失败原因'
    item.update(extra)
    return item


class FakeRunner:
    """替代 BatchRunner：记录配置，事件由测试放入。"""

    def __init__(self):
        self.configs, self.events, self.stopped = [], [], False

    @property
    def running(self):
        return bool(self.configs) and not self.finished

    finished = False

    def start(self, config):
        self.configs.append(config)

    def stop(self):
        self.stopped = True

    def push(self, kind, payload):
        self.events.append((kind, payload))

    def drain(self, limit=200):
        items, self.events = self.events[:limit], self.events[limit:]
        return items


class AppTestCase(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest('没有可用的图形显示：%s' % error)
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.runner = FakeRunner()
        self.app = ParcelApp(self.root, runner=self.runner)
        self.root.update_idletasks()

    def tearDown(self):
        app = getattr(self, 'app', None)
        if app is not None:
            app.destroy()

    @property
    def tmp(self):
        return Path(self.folder.name)

    def update(self):
        try:
            self.root.update()
        except tk.TclError:
            pass

    def fill_valid(self):
        source = write_layer(self.tmp)
        self.app.source.set(str(source))
        self.app.output.set(str(self.tmp / '成果'))
        self.assertTrue(self.app.read_fields(silent=True))
        self.update()
        return source


class WindowTests(AppTestCase):
    def test_compatibility_attributes(self):
        app = self.app
        self.assertEqual(tuple(app.field_vars), FIELD_KEYS)
        self.assertEqual(tuple(app.field_boxes), FIELD_KEYS)
        self.assertEqual(tuple(app.nav), PAGES)
        for name in ('start_button', 'stop_button', 'table', 'source', 'encoding', 'template', 'output', 'oids',
                     'workers', 'tolerance', 'base_scale', 'dpi', 'previews', 'inline'):
            self.assertTrue(hasattr(app, name), name)
        self.assertEqual(self.root.title(), TITLE)
        self.assertEqual(list(self.root.minsize()), list(app.min_size))
        self.assertEqual(app.current, 'data')

    def test_pages_and_previous_next(self):
        app = self.app
        app.next_page()
        self.assertEqual(app.current, 'fields')
        app.next_page()
        app.next_page()
        app.next_page()
        self.assertEqual(app.current, 'run')
        app.previous_page()
        self.assertEqual(app.current, 'options')
        self.assertEqual(app.page_title.cget('text'), '出图选项')
        self.assertTrue(app.nav['options'].selected)
        self.assertEqual(app.visited, {'data', 'fields', 'options'})

    def test_reading_layer_suggests_fields_and_keeps_choices(self):
        app = self.app
        self.fill_valid()
        values = {key: var.get() for key, var in app.field_vars.items()}
        self.assertEqual(values, {'parcel_id': 'ZDDM', 'owner': 'QLRMC', 'area': 'SCMJ', 'village': '', 'group': ''})
        self.assertEqual(app.record_count(), 2)
        self.assertEqual(app.source_state()[0], 'ok')
        self.assertEqual(app.field_boxes['owner'].fields, ['ZDDM', 'QLRMC', 'SCMJ'])
        app.field_vars['area'].set('')            # 用户主动不用面积
        app.field_vars['owner'].set('ZDDM')       # 用户改选了别的字段
        self.assertTrue(app.read_fields(silent=True))
        self.assertEqual((app.field_vars['area'].get(), app.field_vars['owner'].get()), ('', 'ZDDM'))
        other = write_layer(self.tmp, '其他.shp', fields=('BM', 'QLR'))
        app.source.set(str(other))
        self.assertTrue(app.read_fields(silent=True))  # 新图层：不存在的字段清空，没有建议时留空
        self.assertEqual(app.field_vars['parcel_id'].get(), '')
        self.assertEqual(app.field_vars['owner'].get(), '')
        self.update()
        self.assertIn('parcel_id', {issue.key for issue in app.issues})

    def test_missing_prj_is_reported(self):
        app = self.app
        source = write_layer(self.tmp, prj=False)
        app.source.set(str(source))
        self.assertFalse(app.read_fields(silent=True))
        tone, text = app.source_state()
        self.assertEqual(tone, 'bad')
        self.assertIn('缺少配套文件', text)
        issues = app.collect_issues()
        self.assertEqual((issues[0].page, issues[0].key), ('data', 'source'))
        self.assertTrue(issues[0].message.startswith('无法读取图层：'))
        source.with_suffix('.prj').write_text(PRJ, encoding='utf-8')
        self.assertTrue(app.read_fields(silent=True))
        self.assertEqual(app.source_state()[0], 'ok')

    def test_auto_read_after_typing_a_path(self):
        app = self.app
        source = write_layer(self.tmp)
        app.source.set(str(source))
        self.assertIsNotNone(app._read_job)
        app._auto_read()  # 等同于停顿 450 毫秒后的自动读取
        self.assertEqual(app.record_count(), 2)
        self.assertEqual(app.field_vars['parcel_id'].get(), 'ZDDM')

    def test_start_with_missing_input_points_to_first_issue(self):
        app = self.app
        app.show_page('options')
        self.assertFalse(app.start())
        self.update()
        self.assertEqual(app.current, 'data')
        self.assertEqual(self.runner.configs, [])
        self.assertEqual(app.nav['data'].badge, ('dot', 'bad'))
        self.assertEqual(app.nav['fields'].badge, ('dot', 'bad'))
        self.assertEqual(app.nav['options'].badge, ('check',))
        self.assertIn('项设置需要处理', app.toast.cget('text'))
        self.assertEqual(app.pages['data']._banner_args[0], 'bad')

    def test_workers_from_a_larger_computer_are_clamped(self):
        app = self.app
        form = app.form()
        form.workers = str(app.max_workers + 5)
        app.apply_form(form)
        self.assertEqual(app.workers.get(), str(app.max_workers))

    def test_poll_does_not_duplicate_its_schedule(self):
        app = self.app
        first = app._poll_job
        app.poll()
        app.poll()
        pending = self.root.tk.splitlist(self.root.tk.call('after', 'info'))
        self.assertNotIn(first, pending)
        self.assertIn(app._poll_job, pending)


class RunTests(AppTestCase):
    def start(self):
        self.fill_valid()
        self.assertTrue(self.app.start())
        config = self.runner.configs[-1]
        return Path(config['output']), config

    def test_full_run(self):
        app, run = self.app, self.app.run_page
        output, config = self.start()
        self.assertEqual(output.parent, self.tmp / '成果')
        self.assertTrue(output.name.startswith('宗地图成果_'))
        self.assertEqual(config['sources'][0]['fields']['parcel_id'], 'ZDDM')
        self.assertEqual(config['sources'][0]['oids'], '')  # 与旧版相同：保存输入的文字
        self.assertEqual((app.current, run.state_name, app.active), ('run', 'preparing', True))
        self.assertEqual(app.nav['run'].badge, ('text', '准备中'))
        self.assertFalse(app.start())  # 运行中不会重复开始

        first, second = result(1), result(2, 'review')
        self.runner.push('progress', {'done': 1, 'total': 2, 'result': first, 'seconds': 1.0})
        app.poll()
        self.assertEqual(run.state_name, 'running')
        self.assertEqual(self.root.title(), '1/2 · ' + TITLE)
        self.assertEqual(app.nav['run'].badge, ('text', '1/2'))
        self.assertEqual(app.table.get_children(), ('1',))

        output.mkdir(parents=True)
        for item in (first, second):
            output.joinpath(item['stem'] + '.dxf').write_text('0\nEOF\n', encoding='ascii')
        output.joinpath(GALLERY_NAME).write_text('<!doctype html>', encoding='utf-8')
        summary = {'requested': 2, 'generated': 2, 'review': 1, 'failed': 0, 'cancelled': 0, 'workers': 2,
                   'seconds': 3.5}
        self.runner.push('progress', {'done': 2, 'total': 2, 'result': second, 'seconds': 2.0})
        self.runner.push('complete', {'summary': summary, 'results': [first, second], 'output': str(output)})
        app.poll()
        self.update()
        self.assertEqual((run.state_name, app.active, self.root.title()), ('done', False, TITLE))
        self.assertEqual(app.table.get_children(), ('1', '2'))
        self.assertEqual(app.nav['run'].badge, ('dot', 'warn'))
        self.assertTrue(app.nav_gallery.enabled)
        self.assertTrue(app.nav_folder.enabled)
        self.assertEqual(app.result_folder(), output)

        with mock.patch('parcel_ui.app.launch') as launch:
            self.assertTrue(app.open_gallery())
            launch.assert_called_once_with(output / GALLERY_NAME)
            run.view.set('review')
            run.refilter()
            self.assertEqual(app.table.get_children(), ('2',))
            run.show_detail(2)
            self.assertEqual(run.detail_title.cget('text'), 'ZD002')
            self.assertTrue(run.open_selected('dxf'))
            self.assertEqual(launch.call_args[0][0], output / (second['stem'] + '.dxf'))
            self.assertFalse(run.open_selected('csv'))  # 文件不存在：只提示
            self.assertIn('文件不存在', app.toast.cget('text'))
            self.assertEqual(launch.call_count, 2)

    def test_engine_error(self):
        app = self.app
        self.start()
        self.runner.push('error', '选用字段不存在：ZDDM')
        app.poll()
        self.update()
        self.assertEqual((app.run_page.state_name, app.active, app.current), ('error', False, 'run'))
        self.assertEqual(app.nav['run'].badge, ('dot', 'bad'))
        self.assertEqual(self.root.title(), TITLE)
        self.assertFalse(app.open_gallery())

    def test_stop_and_close_after_the_running_parcel(self):
        app = self.app
        output, _config = self.start()
        with mock.patch('parcel_ui.app.messagebox.askyesno', return_value=False):
            app.close()
        self.assertFalse(self.runner.stopped)
        with mock.patch('parcel_ui.app.messagebox.askyesno', return_value=True):
            app.close()
        self.assertTrue(self.runner.stopped)
        self.assertTrue(app.close_when_done)
        self.assertFalse(app._destroyed)
        summary = {'requested': 2, 'generated': 1, 'review': 0, 'failed': 0, 'cancelled': 1, 'seconds': 1.0}
        self.runner.push('progress', {'done': 1, 'total': 2, 'result': result(1)})
        self.runner.push('complete', {'summary': summary, 'results': [result(1), result(2, 'cancelled')],
                                      'output': str(output)})
        app.poll()
        self.assertTrue(app._destroyed)

    def test_closing_while_idle_destroys_the_window(self):
        self.app.close()
        self.assertTrue(self.app._destroyed)
        with self.assertRaises(tk.TclError):
            self.root.winfo_exists()


class SettingsTests(AppTestCase):
    def test_save_and_load_settings_through_dialogs(self):
        app = self.app
        source = self.fill_valid()
        app.field_vars['area'].set('')
        app.oids.set('1, 3-5')
        path = self.tmp / '设置.json'
        with mock.patch('parcel_ui.app.filedialog.asksaveasfilename', return_value=str(path)):
            self.assertTrue(app.save_settings())
        config = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(config['sources'][0]['path'], str(source))
        self.assertEqual(config['sources'][0]['oids'], '1, 3-5')
        self.assertIsNone(config['sources'][0]['fields']['area'])

        root = tk.Tk()
        root.withdraw()
        other = ParcelApp(root, runner=FakeRunner())
        self.addCleanup(other.destroy)
        with mock.patch('parcel_ui.app.filedialog.askopenfilename', return_value=str(path)):
            self.assertTrue(other.load_settings())
        self.assertEqual(other.source.get(), str(source))
        self.assertEqual(other.field_vars['parcel_id'].get(), 'ZDDM')
        self.assertEqual(other.field_vars['area'].get(), '')  # 保存时不用的字段，加载后不会被建议值填上
        other._auto_read()
        self.assertEqual(other.field_vars['area'].get(), '')
        self.assertEqual(other.record_count(), 2)
        self.assertEqual(other.oids.get(), '1, 3-5')
        self.assertEqual(other.collect_issues(), [])

    def test_invalid_options_are_not_saved(self):
        app = self.app
        self.fill_valid()
        app.dpi.set('abc')
        with mock.patch('parcel_ui.app.filedialog.asksaveasfilename') as dialog, \
                mock.patch('parcel_ui.app.messagebox.showerror') as error:
            self.assertFalse(app.save_settings())
        dialog.assert_not_called()
        error.assert_called_once()
        self.assertEqual(app.current, 'options')

    def test_broken_settings_file_is_rejected(self):
        path = self.tmp / '坏.json'
        path.write_text('{"sources": 3}', encoding='utf-8')
        with mock.patch('parcel_ui.app.messagebox.showerror') as error:
            self.assertFalse(self.app.load_settings_file(path))
        error.assert_called_once()


class LayoutTests(AppTestCase):
    def test_result_sorting_and_draggable_inspector(self):
        app=self.app;page=app.run_page
        self.root.deiconify();self.root.geometry('%dx%d'%tuple(app.default_size));app.show_page('run');self.update()
        for number,seconds in ((1,5),(2,40),(3,12)):
            page.add_result({'number':number,'oid':number,'status':'review','parcel_id':str(number),
                'seconds':seconds,'J_expected':10,'J_placed':number,'owner_expected':2,'owner_covered':2})
        page.sort_by('seconds');self.update()
        self.assertEqual(page.shown,[2,3,1])
        page.sort_by('seconds');self.assertEqual(page.shown,[1,3,2])
        self.assertEqual(len(page.split.panes()),2)
        x,y=page.split.sash_coord(0);page.split.sash_place(0,x-app.theme.px(60),y);self.update()
        self.assertLess(page.split.sash_coord(0)[0],x)

    def test_horizontal_scroll_and_heading_resize_at_minimum_window(self):
        app=self.app
        self.root.deiconify();self.root.geometry('%dx%d'%tuple(app.min_size));app.show_page('run');self.update()
        table=app.table
        table.insert('', 'end', iid='scroll-test', text='已生成', values=('long parcel',12,'5/5','4/4','1.0秒'))
        table.column('parcel',width=app.theme.px(1400))
        self.update();table.xview_moveto(1);self.update()
        self.assertGreater(table.xview()[0],0)
        self.assertTrue(app.run_page.horizontal_bar.winfo_viewable())
        table.xview_moveto(0);self.update()
        self.assertAlmostEqual(table.xview()[0],0)
        original=table.column('parcel','width')
        table.column('parcel',width=original+app.theme.px(60));self.update()
        self.assertEqual(table.column('parcel','width'),original+app.theme.px(60))

    def check(self, size):
        self.root.deiconify()
        self.root.geometry('%dx%d' % tuple(size))
        self.update()
        report = self.app.layout_report()
        self.assertTrue(report['fits'], report)
        self.assertEqual(self.app.current, 'data')

    def test_default_size(self):
        self.check(self.app.default_size)

    def test_minimum_size(self):
        self.fill_valid()
        self.check(self.app.min_size)


if __name__ == '__main__':
    unittest.main()
