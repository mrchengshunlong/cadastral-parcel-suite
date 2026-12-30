"""离线成果图库（查看全部.html）：浅色、单列、适配手机，纯 HTML/CSS，无脚本、无外部资源。

由 batch_engine.run_batch 在出图结束后调用 write_gallery()；界面中的“成果图库”打开同一文件。
"""
from base64 import b64encode
from html import escape
from pathlib import Path

STATUS = {
    'ok': ('已生成', 'ok'),
    'review': ('需复核', 'warn'),
    'failed': ('失败', 'bad'),
    'cancelled': ('已停止', 'muted'),
}

STYLE = '''
:root{--bg:#f5f5f7;--card:#fff;--text:#1d1d1f;--text2:#6e6e73;--text3:#8e8e93;--line:#e5e5ea;
--accent:#0071e3;--ok:#1e8b3a;--ok-bg:#e6f6ea;--warn:#b35400;--warn-bg:#fff1df;--bad:#d70015;--bad-bg:#fdebee;
--muted:#6e6e73;--muted-bg:#eeeef2;--radius:16px;
--font:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei UI","Microsoft YaHei",
"Noto Sans CJK SC","Noto Sans SC","Segoe UI",Roboto,sans-serif}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.55 var(--font);-webkit-font-smoothing:antialiased}
.page{max-width:860px;margin:0 auto;padding:clamp(14px,4vw,32px) clamp(12px,4vw,24px) 48px}
h1{font-size:clamp(1.5rem,5.4vw,2.1rem);line-height:1.2;letter-spacing:-.01em;margin:4px 0 6px}
h2{font-size:1.06rem;line-height:1.35;margin:0;overflow-wrap:anywhere}
p{margin:0}
.eyebrow{color:var(--text2);font-size:.8rem;font-weight:600;letter-spacing:.04em}
.lead{color:var(--text2);font-size:.92rem}
.stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin:20px 0 12px}
@media (min-width:620px){.stats{grid-template-columns:repeat(4,minmax(0,1fr))}}
.stat{background:var(--card);border-radius:14px;padding:12px 14px;box-shadow:0 1px 2px rgba(0,0,0,.05)}
.stat b{display:block;font-size:1.5rem;line-height:1.2;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
.stat span{color:var(--text2);font-size:.8rem}
.stat small{font-size:.6em;color:var(--text2);font-weight:600}
.stat.ok b{color:var(--ok)}.stat.warn b{color:var(--warn)}.stat.bad b{color:var(--bad)}
.notice{border-radius:12px;padding:10px 14px;margin:0 0 12px;font-size:.88rem}
.notice.warn{background:var(--warn-bg);color:var(--warn)}.notice.info{background:#e8f1fd;color:var(--accent)}
.links{display:flex;flex-wrap:wrap;gap:8px;margin:4px 0 0}
a{color:var(--accent);text-decoration:none}
.pill{display:inline-flex;align-items:center;gap:6px;min-height:44px;padding:0 16px;border-radius:999px;
background:var(--card);box-shadow:inset 0 0 0 1px var(--line);font-size:.9rem;font-weight:500}
.pill:active{background:#eef4fd}
.rule{color:var(--text3);font-size:.8rem;margin-top:14px}
.sr{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
.filter{position:sticky;top:0;z-index:2;display:flex;gap:2px;padding:3px;margin:22px 0 14px;border-radius:12px;
background:rgba(232,232,237,.92);-webkit-backdrop-filter:saturate(180%) blur(12px);backdrop-filter:saturate(180%) blur(12px)}
.filter label{flex:1;display:flex;align-items:center;justify-content:center;gap:6px;min-height:40px;border-radius:9px;
font-size:.9rem;font-weight:500;color:var(--text);cursor:pointer;-webkit-tap-highlight-color:transparent}
.filter label small{color:var(--text2);font-size:.8rem;font-variant-numeric:tabular-nums}
#f-all:checked~.filter label[for=f-all],#f-review:checked~.filter label[for=f-review],
#f-failed:checked~.filter label[for=f-failed]{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.12)}
#f-all:focus-visible~.filter label[for=f-all],#f-review:focus-visible~.filter label[for=f-review],
#f-failed:focus-visible~.filter label[for=f-failed]{outline:2px solid var(--accent);outline-offset:1px}
#f-review:checked~main article:not(.review),#f-failed:checked~main article:not(.failed):not(.cancelled){display:none}
.empty{display:none;text-align:center;color:var(--text2);padding:48px 12px}
#f-review:checked~main .empty.review-empty,#f-failed:checked~main .empty.failed-empty,main .empty.all-empty{display:block}
main{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
article{min-width:0;background:var(--card);border-radius:var(--radius);padding:16px clamp(14px,3vw,20px) 18px;
box-shadow:0 1px 2px rgba(0,0,0,.04),0 4px 14px rgba(0,0,0,.05)}
.head{display:flex;align-items:flex-start;justify-content:space-between;gap:10px}
.num{color:var(--text3);font-weight:600;font-variant-numeric:tabular-nums;margin-right:6px}
.chip{flex:none;display:inline-flex;align-items:center;gap:5px;padding:2px 10px;border-radius:999px;font-size:.78rem;font-weight:600;white-space:nowrap}
.chip::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.chip.ok{color:var(--ok);background:var(--ok-bg)}.chip.warn{color:var(--warn);background:var(--warn-bg)}
.chip.bad{color:var(--bad);background:var(--bad-bg)}.chip.muted{color:var(--muted);background:var(--muted-bg)}
.meta{color:var(--text2);font-size:.84rem;margin-top:2px}
.facts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1px;margin:14px 0 12px;border-radius:12px;overflow:hidden;background:var(--line)}
@media (min-width:620px){.facts{grid-template-columns:repeat(3,minmax(0,1fr))}}
.facts div{background:#fafafc;padding:8px 12px}
.facts dt{color:var(--text2);font-size:.76rem}.facts dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
.facts dd.warn{color:var(--warn)}
.note{border-radius:10px;padding:8px 12px;font-size:.86rem;margin:0 0 12px}
.note.warn{background:var(--warn-bg);color:var(--warn)}.note.bad{background:var(--bad-bg);color:var(--bad);margin:12px 0 0}
.note.muted{background:var(--muted-bg);color:var(--muted);margin:12px 0 0}
a.preview{display:block;margin-top:14px;border-radius:12px;overflow:hidden;box-shadow:0 0 0 1px var(--line);background:#fff}
a.preview img{display:block;width:100%;height:auto}
footer{color:var(--text3);font-size:.78rem;text-align:center;margin-top:28px}
@media print{body{background:#fff}.filter,.sr{display:none}article{box-shadow:none;border:1px solid var(--line);break-inside:avoid}}
'''


def gallery_html(title, content):
    """完整的 HTML 文档：响应式视口、系统字体、触控尺寸的链接。"""
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
            '<meta name="color-scheme" content="light">'
            '<title>' + escape(title) + '</title><style>' + ' '.join(STYLE.split()) + '</style></head>'
            '<body><div class="page">' + content + '</div></body></html>')


def image_html(path, inline=True, alt='宗地图预览'):
    """预览图：inline 时内嵌为 base64，便于手机离线查看；点击打开同目录的原图。"""
    path = Path(path)
    url = escape(path.name, quote=True)
    source = 'data:image/png;base64,' + b64encode(path.read_bytes()).decode('ascii') if inline else url
    return '<a class="preview" href="%s"><img loading="lazy" decoding="async" alt="%s" src="%s"></a>' % (
        url, escape(alt, quote=True), source)


def _duration(seconds):
    seconds = max(0.0, float(seconds or 0))
    if seconds < 60:
        return '%.1f 秒' % seconds
    minutes, rest = divmod(int(round(seconds)), 60)
    if minutes < 60:
        return '%d 分 %02d 秒' % (minutes, rest)
    hours, minutes = divmod(minutes, 60)
    return '%d 小时 %02d 分' % (hours, minutes)


def _number(value):
    return '—' if value is None else str(value)


def _card(output, result, inline):
    status = result.get('status', 'failed')
    text, tone = STATUS.get(status, (status, 'muted'))
    number = int(result.get('number', 0))
    code = str(result.get('parcel_id', '') or '')
    title = '<span class="num">%03d</span>%s' % (number, escape(code or '（无宗地代码）'))
    meta = ['源 FID %s' % escape(_number(result.get('oid')))]
    if result.get('scale'):
        meta.append('比例尺 1:%d' % int(result['scale']))
    meta.append('耗时 %.1f 秒' % float(result.get('seconds') or 0))
    head = ('<div class="head"><h2>%s</h2><span class="chip %s">%s</span></div><p class="meta">%s</p>' %
            (title, tone, text, ' · '.join(meta)))
    if status not in ('ok', 'review') and not result.get('draft_saved'):
        note = escape(result.get('error') or ('已停止' if status == 'cancelled' else '生成失败'))
        return '<article class="%s">%s<p class="note %s">%s</p></article>' % (
            status, head, 'muted' if status == 'cancelled' else 'bad', note)
    if result.get('draft_saved'):
        head+='<p class="note bad">已保留待人工修改图：%s</p>' % escape(result.get('error_summary') or result.get('error') or '')
    j_missing = int(result.get('J_expected', 0)) - int(result.get('J_placed', 0))
    owner_missing = int(result.get('owner_expected', 0)) - int(result.get('owner_covered', 0))
    overlaps = int(result.get('circle_overlaps') or 0)
    facts = [('J 已放 / 候选', '%s / %s' % (_number(result.get('J_placed')), _number(result.get('J_expected'))), j_missing > 0),
             ('三交必设 J', _number(result.get('mandatory_J')), False),
             ('分界线', _number(result.get('dividers')), False),
             ('临边已放 / 应放', '%s / %s' % (_number(result.get('owner_covered')), _number(result.get('owner_expected'))),
              owner_missing > 0),
             ('点圈相交（信息）', '%d 对' % overlaps, False),
             ('引线交红线', '%s 次' % _number(result.get('red_crossings')), False)]
    facts_html = ''.join('<div><dt>%s</dt><dd%s>%s</dd></div>' % (name, ' class="warn"' if flag else '', escape(value))
                         for name, value, flag in facts)
    notes = []
    if j_missing > 0:
        notes.append('普通 J 未放 %d 个' % j_missing)
    if owner_missing > 0:
        notes.append('临边名称未放 %d 个' % owner_missing)
    note = '<p class="note warn">%s。</p>' % '；'.join(notes) if notes else ''
    stem = str(result.get('stem', '') or '')
    link = escape(stem, quote=True)
    cad_ext, cad_label = ('.dwg', '下载 DWG') if (stem and (Path(output) / (stem + '.dwg')).is_file()) else ('.dxf', '下载 DXF')
    links = ('<div class="links"><a class="pill" href="%s%s">%s</a>'
             '<a class="pill" href="%s.界址点成果表.xlsx">界址点成果表</a>'
             '<a class="pill" href="%s.地籍调查表.docx">地籍调查表</a>'
             '<a class="pill" href="%s.界址点.csv">界址点记录</a></div>' % (link, cad_ext, cad_label, link, link, link)) if stem else ''
    png = Path(output) / (stem + '.png')
    picture = image_html(png, inline, '宗地图预览：%s' % code) if stem and png.exists() else ''
    return '<article class="%s">%s<dl class="facts">%s</dl>%s%s%s</article>' % (
        status, head, facts_html, note, links, picture)


def write_gallery(output, results, summary, inline=True):
    """写出 查看全部.html：概览数字、文件链接、按状态筛选（纯 CSS）和每宗一张卡片。"""
    output = Path(output)
    results = sorted(results, key=lambda r: r['number'])
    requested = int(summary.get('requested', len(results)))
    generated, review = int(summary.get('generated', 0)), int(summary.get('review', 0))
    failed, cancelled = int(summary.get('failed', 0)), int(summary.get('cancelled', 0))
    problem = failed + cancelled
    has_dwg = any((output / (str(r.get('stem') or '') + '.dwg')).is_file() for r in results if r.get('stem'))
    cad_hint = 'DWG' if has_dwg else 'DXF'
    parts = ['<p class="eyebrow">%s</p>' % escape(output.name), '<h1>宗地图批量出图</h1>',
             '<p class="lead">一行一宗，适配手机宽度。图片%s；%s 与 CSV 链接使用同目录文件。</p>' %
             ('已内嵌，可离线浏览、双指缩放' if inline else '位于同目录', cad_hint)]
    stats = [('ok' if generated else '', '%d<small>/%d</small>' % (generated, requested), '已生成'),
             ('warn' if review else '', str(review), '需复核'),
             ('bad' if failed else '', str(failed), '失败'),
             ('', _duration(summary.get('seconds')), '总耗时')]
    if cancelled:
        stats[2] = ('bad' if failed else '', '%d<small> + %d</small>' % (failed, cancelled), '失败 + 已停止')
    parts.append('<section class="stats">%s</section>' % ''.join(
        '<div class="stat %s"><b>%s</b><span>%s</span></div>' % (tone, value, label) for tone, value, label in stats))
    changed = summary.get('changed_source_files') or []
    invalid = summary.get('invalid_source_rows') or []
    if changed:
        parts.append('<p class="notice warn">源数据在出图期间被修改：%s。本次成果可能不一致，建议重新出图。</p>' %
                     escape('、'.join(Path(str(path)).name for path in changed)))
    if invalid:
        parts.append('<p class="notice info">图层中有 %d 条无效几何未出图，已记录在“批次摘要.json”，不会自动修复。</p>' %
                     len(invalid))
    parts.append('<nav class="links" aria-label="成果清单"><a class="pill" href="出图清单.csv">出图清单</a>'
                 '<a class="pill" href="问题清单.csv">问题清单</a><a class="pill" href="分界与J对照.csv">分界与J对照</a></nav>')
    parts.append('<p class="rule">分界线0.25毫米，名称引线0.13毫米，J不使用引线。</p>')
    parts.append('<input class="sr" type="radio" name="view" id="f-all" checked>'
                 '<input class="sr" type="radio" name="view" id="f-review">'
                 '<input class="sr" type="radio" name="view" id="f-failed">'
                 '<div class="filter" role="group" aria-label="按状态筛选">'
                 '<label for="f-all">全部<small>%d</small></label><label for="f-review">需复核<small>%d</small></label>'
                 '<label for="f-failed">失败<small>%d</small></label></div>' % (len(results), review, problem))
    cards = [_card(output, result, inline) for result in results]
    if not results:
        cards.append('<p class="empty all-empty">本轮没有出图结果。</p>')
    if not review:
        cards.append('<p class="empty review-empty">没有需复核的宗地。</p>')
    if not problem:
        cards.append('<p class="empty failed-empty">没有失败或停止的宗地。</p>')
    parts.append('<main>%s</main>' % ''.join(cards))
    parts.append('<footer>宗地图工具 · 共 %d 宗 · %d 个进程</footer>' % (requested, int(summary.get('workers') or 0)))
    (output / '查看全部.html').write_text(gallery_html('宗地图批量出图', ''.join(parts)), encoding='utf-8')
