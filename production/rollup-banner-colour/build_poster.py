"""Colour-led art/technology festival banner with editable vector typography."""
from pathlib import Path
import base64
import html
import json
import math
import array
import wave
import fitz
from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

ROOT = Path(__file__).resolve().parent
BLUE, CORAL, YELLOW, CREAM = '#1646f2', '#fc6844', '#f6ee79', '#fff6e5'
BG, SURFACE, INK, MUTED = BLUE, CREAM, '#17274d', '#34446a'
ACCENT, DARK, INVERSE, INVERSE_MUTED = CORAL, BLUE, CREAM, YELLOW
WIDTH, HEIGHT, EDGE = 800, 2000, 56
MM = 72 / 25.4
ops = []


def box(x, y, w, h, fill, stroke=None, radius=0, stroke_width=1):
    ops.append(dict(kind='box', x=x, y=y, w=w, h=h, fill=fill,
                    stroke=stroke, radius=radius, stroke_width=stroke_width))


def words(x, y, value, size, colour=INK, weight=400, anchor='start', tracking=0):
    family = 'latin' if value.isascii() else 'cjk'
    ops.append(dict(kind='words', x=x, y=y, value=value, size=size,
                    colour=colour, weight=weight, anchor=anchor,
                    tracking=tracking, family=family))


def rule(x1, y1, x2, y2, colour=INK, width=.7):
    ops.append(dict(kind='rule', x1=x1, y1=y1, x2=x2, y2=y2,
                    colour=colour, width=width))


def bidirectional(x1, y1, x2, y2):
    rule(x1, y1, x2, y2, INVERSE_MUTED, 1.15)
    a = math.atan2(y2-y1, x2-x1)
    for x, y, angle in [(x2, y2, a), (x1, y1, a+math.pi)]:
        for offset in (-.48, .48):
            rule(x, y, x-6*math.cos(angle+offset),
                 y-6*math.sin(angle+offset), INVERSE_MUTED, 1.15)


def image(path, x, y, w, h):
    ops.append(dict(kind='image', path=path, x=x, y=y, w=w, h=h))


# Real audio amplitude summaries, not invented decorative signal data.
def waveform(x, y, name, width=200, height=32):
    summary_path = ROOT/'waveforms.json'
    if not summary_path.exists():
        sources = ROOT.parents[1]/'vbot-lab/artifacts/vbot-command-server/handoff/music-show-kit/music'
        summary = {}
        for key in ('gentle', 'playful', 'energetic'):
            values = []
            with wave.open(str(sources/f'{key}.wav'), 'rb') as audio:
                assert audio.getsampwidth() == 2
                frames = audio.getnframes()//48
                for _ in range(48):
                    samples = array.array('h', audio.readframes(frames))
                    values.append(math.sqrt(sum(v*v for v in samples)/len(samples)))
            peak = max(values) or 1
            summary[key] = [round(v/peak, 4) for v in values]
        summary_path.write_text(json.dumps(summary,indent=2),encoding='utf-8')
    data = json.loads(summary_path.read_text(encoding='utf-8'))[name]
    gap = width/len(data)
    for i, amplitude in enumerate(data):
        h = max(3, amplitude*height)
        box(x+i*gap, y-h/2, gap*.55, h, INK, radius=min(1.5,h/2))


# Type and the whole stage share one vivid blue field. All text remains editable.
box(0, 0, WIDTH, HEIGHT, BG)
hero = ROOT/'festival-stage.png'
hero_pix = fitz.Pixmap(str(hero))
image(hero, 0, -72, WIDTH, WIDTH*hero_pix.height/hero_pix.width)
words(EDGE, 66, '星幕剧团', 22, CREAM, 500)
words(WIDTH-EDGE, 65, '机器人互动剧场', 15, CREAM, anchor='end')
words(EDGE-2, 170, '机器人', 88, CREAM, 500, tracking=-2)
words(EDGE-2, 268, '剧团', 88, YELLOW, 500, tracking=-2)
words(416, 177, '今晚，', 35, YELLOW)
words(416, 224, '你来当导演', 35, YELLOW)

# A contrasting audience participation strip is the bridge into the architecture.
box(0, 960, WIDTH, 150, YELLOW)
words(EDGE, 1008, '说一句话，选择演出风格', 24, INK, 500)
words(EDGE, 1066, '“温柔一点”', 33, BLUE)
words(416, 1066, '“热闹一点”', 33, BLUE)

# Taste's hub model adapted to a still printed diagram; S100P is the physical centre.
architecture_start = len(ops)
box(0, 1110, WIDTH, 525, CREAM)
words(EDGE, 1177, 'S100P · 全场演出总协调', 32, BLUE, 500)
words(EDGE, 1216, '语音理解 / 音乐时间线 / 状态反馈', 18, MUTED)

box(295, 1250, 210, 86, YELLOW, radius=12)
words(400, 1285, 'Elvaface', 26, INK, 500, 'middle')
words(400, 1316, '台词播报 · 口型', 16, INK, anchor='middle')
INVERSE_MUTED = BLUE
bidirectional(400, 1342, 400, 1378)

box(56, 1410, 180, 102, CORAL, radius=12)
words(146, 1450, '机器狗', 25, INK, 500, 'middle')
words(146, 1483, '动作组合 · 表演', 16, INK, anchor='middle')
box(564, 1410, 180, 102, CREAM, BLUE, radius=12, stroke_width=1.4)
words(654, 1450, '机械蝴蝶', 25, BLUE, 500, 'middle')
words(654, 1483, '扇翅节奏 · 收尾', 16, INK, anchor='middle')
bidirectional(242, 1457, 278, 1445)
bidirectional(522, 1445, 558, 1457)

box(284, 1385, 232, 118, BLUE, radius=18)
words(400, 1437, 'S100P', 36, CREAM, 500, 'middle', -1)
words(400, 1473, '演出总控', 21, YELLOW, 400, 'middle')
words(400, 1562, '指令统一下发，三个模块反馈执行状态', 17, MUTED, anchor='middle')
words(400, 1600, '观众选择 → 协同表演 → 评价谢幕', 18, BLUE, anchor='middle')
architecture_end = len(ops)

box(0, 1635, WIDTH, 365, CORAL)
words(EDGE, 1692, '三首配乐，三种情绪', 30, INK, 500)
words(WIDTH-EDGE, 1725, '原创合成器音乐 · 每段 48 秒', 15, INK, anchor='end')
for x, title, mood, bpm, key in [(56,'微风花园','温柔',80,'gentle'),
                                (300,'发条野餐','俏皮',100,'playful'),
                                (544,'霓虹小爪','动感',120,'energetic')]:
    words(x, 1771, title, 23, INK, 500)
    waveform(x, 1810, key, width=200, height=30)
    words(x, 1860, str(bpm), 30, INK, 500)
    words(x+66, 1860, 'BPM', 13, INK)
    words(x+200, 1860, mood, 16, INK, anchor='end')
words(EDGE, 1912, '今晚，把舞台交给你的选择。', 25, INK)
# The lower 80 mm intentionally contains no text or identity marks.


def rgb(value):
    return tuple(int(value[i:i+2], 16)/255 for i in (1, 3, 5))


def make_fonts():
    font_chars = {'cjk': set(), 'latin': set()}
    for op in ops:
        if op['kind'] == 'words':
            font_chars[op['family']].update(op['value'])
    font_paths = {}
    for family, source in [('cjk', ROOT/'fonts'/'NotoSansSC-VF.ttf'),
                            ('latin', ROOT/'fonts'/'Geist-VF.ttf')]:
        for weight in (400, 500):
            dest = ROOT/'fonts'/f'{family}-{weight}.ttf'
            font = TTFont(source)
            options = subset.Options()
            sub = subset.Subsetter(options=options)
            sub.populate(text=''.join(sorted(font_chars[family]))+' ')
            sub.subset(font)
            if 'fvar' in font:
                font = instantiateVariableFont(font, {'wght': weight}, inplace=True)
            font.save(dest)
            font_paths[f'{family}{weight}'] = dest
    return font_paths


def render():
    paths = make_fonts()
    doc = fitz.open()
    page = doc.new_page(width=WIDTH, height=HEIGHT)
    font_objs = {}
    for key, path in paths.items():
        page.insert_font(fontname=key, fontfile=str(path))
        font_objs[key] = fitz.Font(fontfile=str(path))
    styles = []
    for key, path in paths.items():
        face = 'TasteCJK' if key.startswith('cjk') else 'TasteGeist'
        weight = key[-3:]
        encoded = base64.b64encode(path.read_bytes()).decode()
        styles.append(f'@font-face{{font-family:{face};font-weight:{weight};src:url(data:font/ttf;base64,{encoded}) format("truetype");}}')
    style = '<defs><style>'+''.join(styles)+'</style></defs>'
    fragments, bounds = [], []
    for op in ops:
        kind = op['kind']
        if kind == 'box':
            x, y, w, h, r = (op[k] for k in ('x', 'y', 'w', 'h', 'radius'))
            r = min(r, min(w, h)/2)
            page.draw_rect(fitz.Rect(x, y, x+w, y+h),
                           color=rgb(op['stroke']) if op['stroke'] else None,
                           fill=rgb(op['fill']), width=op['stroke_width'],
                           radius=r/min(w, h) if r else None)
            fragments.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{op["fill"]}" stroke="{op["stroke"] or "none"}" stroke-width="{op["stroke_width"]}"/>')
        elif kind == 'rule':
            x1, y1, x2, y2 = (op[k] for k in ('x1','y1','x2','y2'))
            page.draw_line((x1,y1),(x2,y2),color=rgb(op['colour']),width=op['width'])
            fragments.append(f'<path d="M{x1} {y1} L{x2} {y2}" stroke="{op["colour"]}" stroke-width="{op["width"]}" fill="none"/>')
        elif kind == 'image':
            path = op['path']
            data = path.read_bytes()
            x,y,w,h = (op[k] for k in ('x','y','w','h'))
            page.insert_image(fitz.Rect(x,y,x+w,y+h),stream=data,keep_proportion=False)
            encoded = base64.b64encode(data).decode()
            fragments.append(f'<image x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="none" href="data:image/png;base64,{encoded}"/>')
        elif kind == 'words':
            key = op['family']+str(op['weight'])
            font = font_objs[key]
            value, size, tracking = op['value'], op['size'], op['tracking']
            width = font.text_length(value, fontsize=size)+tracking*(len(value)-1)
            left = op['x']-width/2 if op['anchor']=='middle' else op['x']-width if op['anchor']=='end' else op['x']
            if tracking:
                cursor = left
                for char in value:
                    page.insert_text((cursor,op['y']),char,fontname=key,fontsize=size,color=rgb(op['colour']))
                    cursor += font.text_length(char,fontsize=size)+tracking
            else:
                page.insert_text((left,op['y']),value,fontname=key,fontsize=size,color=rgb(op['colour']))
            face = 'TasteCJK, Noto Sans SC, sans-serif' if op['family']=='cjk' else 'TasteGeist, Geist, sans-serif'
            fragments.append(f'<text x="{op["x"]}" y="{op["y"]}" font-family="{face}" font-size="{size}" font-weight="{op["weight"]}" letter-spacing="{tracking}" fill="{op["colour"]}" text-anchor="{op["anchor"]}">{html.escape(value)}</text>')
            bounds.append(dict(text=value,left=round(left,2),right=round(left+width,2),baseline=op['y']))
    bad = [b for b in bounds if b['left']<EDGE-4 or b['right']>WIDTH-EDGE+4 or b['baseline']>1920]
    assert not bad, bad
    prefix = '<svg xmlns="http://www.w3.org/2000/svg"'
    (ROOT/'星幕剧团_撞色剧场版_可编辑.svg').write_text(prefix+' width="800mm" height="2000mm" viewBox="0 0 800 2000"><title>星幕剧团｜机器人互动演出</title>'+style+''.join(fragments)+'</svg>',encoding='utf-8')
    (ROOT/'S100P_撞色剧场版_架构图.svg').write_text(prefix+' width="1600" height="1050" viewBox="0 1110 800 525"><title>S100P 总协调架构</title>'+style+''.join(fragments[architecture_start:architecture_end])+'</svg>',encoding='utf-8')
    doc.subset_fonts()
    final = fitz.open()
    full = final.new_page(width=WIDTH*MM,height=HEIGHT*MM)
    full.show_pdf_page(full.rect,doc,0)
    final.set_metadata({'title':'星幕剧团｜撞色剧场版','author':'星幕剧团','subject':'800×2000 mm 易拉宝'})
    final.save(ROOT/'星幕剧团_撞色剧场版_80x200cm.pdf',garbage=4,deflate=True)
    # Reopen the saved PDF for the preview, so inspection uses the delivered bytes.
    saved = fitz.open(ROOT/'星幕剧团_撞色剧场版_80x200cm.pdf')
    saved[0].get_pixmap(matrix=fitz.Matrix(.5,.5),alpha=False).save(ROOT/'星幕剧团_撞色剧场版_预览.png')
    bleed = fitz.open()
    bp = bleed.new_page(width=806*MM,height=2006*MM)
    bp.draw_rect(bp.rect,color=None,fill=rgb(BG))
    # Extend the artwork behind the exact-size trim form, including the orange arch
    # at the left edge. The artwork is enlarged only in the expendable bleed region.
    bleed_image_top = 3-72
    bleed_image_height = 806*hero_pix.height/hero_pix.width
    bp.insert_image(fitz.Rect(0,bleed_image_top*MM,806*MM,
                              (bleed_image_top+bleed_image_height)*MM),
                    filename=str(hero),keep_proportion=False)
    for start, end, colour in [(963,1113,YELLOW),(1113,1638,CREAM),(1638,2006,CORAL)]:
        bp.draw_rect(fitz.Rect(0,start*MM,806*MM,end*MM),color=None,fill=rgb(colour))
    trim = fitz.Rect(3*MM,3*MM,803*MM,2003*MM)
    bp.show_pdf_page(trim,saved,0)
    bp.set_trimbox(trim)
    bp.set_bleedbox(bp.rect)
    bleed.save(ROOT/'星幕剧团_撞色剧场版_含3mm出血.pdf',garbage=4,deflate=True)
    architecture = fitz.open()
    ap = architecture.new_page(width=800,height=525)
    ap.show_pdf_page(ap.rect,doc,0,clip=fitz.Rect(0,1110,800,1635))
    architecture.save(ROOT/'S100P_撞色剧场版_架构图.pdf',garbage=4,deflate=True)
    ap.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False).save(ROOT/'S100P_撞色剧场版_架构图.png')
    extracted = saved[0].get_text()
    checks = dict(size_mm=[round(saved[0].rect.width/MM,2),round(saved[0].rect.height/MM,2)],
                  font_count=len(saved[0].get_fonts()), text_bounds_ok=not bad,
                  Elvaface_present='Elvaface' in extracted, S100P_present='S100P' in extracted,
                  footer_note_removed='项目设计展示' not in extracted,
                  bottom_safe_mm=HEIGHT-max(b['baseline'] for b in bounds),
                  diagram_modules=['S100P','机器狗','机械蝴蝶','Elvaface'])
    (ROOT/'print-check.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf-8')
    assert checks['S100P_present'] and checks['Elvaface_present'] and checks['footer_note_removed']
    print(json.dumps(checks,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    render()
