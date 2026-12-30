"""离线成果图库（查看全部.html）：卡片、筛选、链接、转义与内嵌预览。"""
from pathlib import Path
import re
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'code'))
from gallery_view import gallery_html, image_html, write_gallery

PNG = bytes.fromhex('89504e470d0a1a0a0000000d4948445200000001000000010806000000'
                    '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082')


def result(number, status, **extra):
    item = {'number': number, 'oid': number - 1, 'parcel_id': 'ZD%03d' % number,
            'stem': '%03d_src%04d' % (number, number - 1), 'status': status, 'seconds': 2.0}
    if status in ('ok', 'review'):
        item.update(J_placed=8, J_expected=8, mandatory_J=2, dividers=3, owner_covered=2, owner_expected=2,
                    scale=500, circle_overlaps=0, red_crossings=0)
    item.update(extra)
    return item


class GalleryTests(unittest.TestCase):
    def write(self, results, inline=True, **summary):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        output = Path(folder.name) / '宗地图成果_20261023_100000'
        output.mkdir()
        for item in results:
            if item['status'] in ('ok', 'review'):
                (output / (item['stem'] + '.png')).write_bytes(PNG)
        base = {'requested': len(results), 'generated': sum(r['status'] in ('ok', 'review') for r in results),
                'review': sum(r['status'] == 'review' for r in results),
                'failed': sum(r['status'] == 'failed' for r in results),
                'cancelled': sum(r['status'] == 'cancelled' for r in results), 'workers': 2, 'seconds': 75}
        base.update(summary)
        write_gallery(output, results, base, inline)
        return output, (output / '查看全部.html').read_text(encoding='utf-8')

    def test_cards_counts_and_filters(self):
        results = [result(2, 'review', J_placed=6, circle_overlaps=1), result(1, 'ok'),
                   {'number': 3, 'oid': 2, 'parcel_id': 'ZD003', 'stem': '', 'status': 'failed', 'seconds': 0,
                    'error': '自相交'}, result(4, 'cancelled')]
        _output, html = self.write(results)
        self.assertTrue(html.startswith('<!doctype html>'))
        self.assertIn('name="viewport"', html)
        self.assertEqual(html.count('<article'), 4)
        numbers = re.findall(r'<span class="num">(\d+)</span>', html)
        self.assertEqual(numbers, ['001', '002', '003', '004'])  # 按序号排列
        self.assertIn('普通 J 未放 2 个', html)
        self.assertIn('点圈相交（信息）', html)
        self.assertNotIn('点圈相交 1 对', html)
        self.assertIn('自相交', html)
        self.assertIn('2<small>/4</small>', html)
        self.assertIn('1 分 15 秒', html)
        for view in ('f-all', 'f-review', 'f-failed'):
            self.assertIn('id="%s"' % view, html)
        self.assertIn('需复核<small>1</small>', html)
        self.assertIn('失败<small>2</small>', html)
        self.assertIn('分界线0.25毫米，名称引线0.13毫米，J不使用引线。', html)
        self.assertNotIn('<script', html)
        self.assertNotIn('SimSun', html)

    def test_links_and_inline_preview(self):
        _output, html = self.write([result(1, 'ok')])
        self.assertIn('href="001_src0000.dxf"', html)
        self.assertIn('href="001_src0000.界址点.csv"', html)
        for name in ('出图清单.csv', '问题清单.csv', '分界与J对照.csv'):
            self.assertIn('href="%s"' % name, html)
        self.assertIn('src="data:image/png;base64,', html)
        self.assertIn('<p class="empty review-empty">', html)
        _output, html = self.write([result(1, 'ok')], inline=False)
        self.assertIn('src="001_src0000.png"', html)

    def test_text_is_escaped_and_notices_are_shown(self):
        bad = result(1, 'ok', parcel_id='<script>alert(1)</script>', stem="a'b")
        _output, html = self.write([bad], changed_source_files=['/x/宗地.dbf'], invalid_source_rows=[{'oid': 9}])
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertIn('href="a&#x27;b.dxf"', html)
        self.assertIn('宗地.dbf', html)
        self.assertIn('1 条无效几何未出图', html)

    def test_empty_batch(self):
        _output, html = self.write([])
        self.assertIn('本轮没有出图结果', html)

    def test_helpers(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a&b.png'
            path.write_bytes(PNG)
            self.assertIn('href="a&amp;b.png"', image_html(path, inline=False))
            self.assertIn('alt="x&lt;y"', image_html(path, alt='x<y'))
        page = gallery_html('标题<1>', '<p>内容</p>')
        self.assertIn('<title>标题&lt;1&gt;</title>', page)
        self.assertIn('<p>内容</p>', page)


if __name__ == '__main__':
    unittest.main()
