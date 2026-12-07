#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pixel-faithful mock renderer for main/ui.c (ST7789 240x320, RGB565).

Mirrors the firmware's drawing primitives so a layout can be reviewed as
an image before it is flashed: same 1-bit SimSun glyph threshold as
Tool/gen_font.py (THRESH=100), same inclusive fill_rect coordinates, same
layout constants as ui.c (keep the two in sync).

Run:  python Tool/ui_mock.py            -> Tool/mock_<state>.png
      python Tool/ui_mock.py --all
"""
import os
import sys
from PIL import Image, ImageFont, ImageDraw

W, H = 240, 320
FONT_PATH = r"C:\Windows\Fonts\simsun.ttc"      # 16 px body text
FONT_BIG_PATH = r"C:\Windows\Fonts\msyhbd.ttc"  # 32 px hero word
THRESH = 100
OUT_DIR = os.path.dirname(os.path.abspath(__file__))

# ---- palette (keep in sync with ui.c RGB565 macros) ----
BG      = (0x0E, 0x10, 0x14)
CARD    = (0x1A, 0x1E, 0x26)
BORDER  = (0x27, 0x2C, 0x36)
TEXT    = (0xF2, 0xF4, 0xF8)
MUTED   = (0x9A, 0xA3, 0xB2)
BRAND   = (0x38, 0xBD, 0xF8)
ACCENT_IDLE = (0x3A, 0x41, 0x50)
GREEN   = (0x22, 0xC5, 0x5E)
RED     = (0xEF, 0x44, 0x44)
ORANGE  = (0xF5, 0x9E, 0x0B)
YELLOW  = (0xEA, 0xB3, 0x08)

# ---- layout constants (mirror ui.c) ----
HDR_H = 36
HERO_X0, HERO_Y0, HERO_X1, HERO_Y1 = 8, 42, 231, 112
HERO_CX = (HERO_X0 + 4 + HERO_X1) // 2   # center of the inner area
HERO_TAG_Y = 46          # 16 px: "→ 一号" (last command's target)
HERO_WORD_Y = 60         # 32 px tall
HERO_CAP_Y = 94          # 16 px tall
ROW_X0, ROW_X1 = 8, 231
ROW_Y0 = 118
ROW_PITCH = 36
ROW_H = 32
ROW_N = 3
SWARM_Y0 = ROW_Y0 + ROW_N * ROW_PITCH   # swarm strip right below the numbered rows
SWARM_H = 32
STATS_Y = 264            # tx stats / notice line
HINT_Y = 299

_fonts = {}


def font(size):
    if size not in _fonts:
        path = FONT_BIG_PATH if size >= 32 else FONT_PATH
        _fonts[size] = ImageFont.truetype(path, size, index=0)
    return _fonts[size]


def tw(s, size=16):
    """Advance width like ui.c's text_width: CJK `size`, ASCII size/2."""
    return sum((size if ord(c) >= 0x80 else size // 2) for c in s)


class Lcd:
    def __init__(self):
        self.img = Image.new("RGB", (W, H), BG)
        self.d = ImageDraw.Draw(self.img)

    def fill_rect(self, x0, y0, x1, y1, color):
        """Inclusive coordinates, like lcd_fill_rect()."""
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(W - 1, x1), min(H - 1, y1)
        if x1 < x0 or y1 < y0:
            return
        self.d.rectangle([x0, y0, x1, y1], fill=color)

    def glyph(self, x, y, ch, size, color, scale=1):
        """Render one char with the firmware's 1-bit threshold and blit it
        centered in a size x size cell (CJK) or size/2 x size (ASCII)."""
        f = font(size)
        x0b, y0b, x1b, y1b = f.getbbox(ch)
        w, h = x1b - x0b, y1b - y0b
        cell_w = size if ord(ch) >= 0x80 else size // 2
        img = Image.new("L", (cell_w, size), 0)
        dx = (cell_w - w + 1) // 2 - x0b
        dy = (size - h + 1) // 2 - y0b
        ImageDraw.Draw(img).text((dx, dy), ch, font=f, fill=255)
        px = img.load()
        for yy in range(size):
            # run-length merge per row, exactly like ui.c's draw_glyph_rows
            run_x = -1
            for xx in range(cell_w + 1):
                on = xx < cell_w and px[xx, yy] > THRESH
                if on and run_x < 0:
                    run_x = xx
                elif not on and run_x >= 0:
                    self.fill_rect(x + run_x * scale, y + yy * scale,
                                   x + xx * scale - 1, y + (yy + 1) * scale - 1, color)
                    run_x = -1

    def text(self, x, y, s, color, size=16, scale=1):
        """UTF-8 aware like ui.c's draw_text: CJK `size` wide, ASCII size/2."""
        for ch in s:
            self.glyph(x, y, ch, size, color, scale)
            x += (size if ord(ch) >= 0x80 else size // 2) * scale
        return x

    def text_c(self, cx, y, s, color, size=16, scale=1):
        w = tw(s, size) * scale
        return self.text(cx - w // 2, y, s, color, size, scale)

    def text_r(self, xr, y, s, color, size=16):
        """Right-aligned: `xr` is the right edge of the last pixel column."""
        return self.text(xr - tw(s, size) + 1, y, s, color, size)

    def clip(self, s, max_w, size=16):
        """Truncate to max_w px (like ui.c's name truncation)."""
        out = ""
        for ch in s:
            if tw(out + ch, size) > max_w:
                break
            out += ch
        return out

    def card(self, x0, y0, x1, y1, fill=CARD, border=BORDER):
        self.fill_rect(x0, y0, x1, y1, border)
        self.fill_rect(x0 + 1, y0 + 1, x1 - 1, y1 - 1, fill)

    def dot(self, x, y, color):
        """7x7 rounded status dot."""
        self.fill_rect(x, y, x + 6, y + 6, color)
        for cx, cy in ((x, y), (x + 6, y), (x, y + 6), (x + 6, y + 6)):
            self.fill_rect(cx, cy, cx, cy, CARD)


# ---- screens (mirror ui.c) ----

CAPTION = {
    "待命": "READY", "起飞": "TAKEOFF", "停止": "STOP", "解锁": "ARM",
    "左转": "TURN LEFT", "右转": "TURN RIGHT", "直飞": "GO STRAIGHT",
    "拉高": "CLIMB", "降低": "DESCEND", "降落": "LAND",
    "开灯": "LIGHT ON", "关灯": "LIGHT OFF", "配对": "PAIRING",
    "左盘旋": "SPIRAL LEFT", "右盘旋": "SPIRAL RIGHT",
}
WORD_COLOR = {
    "起飞": GREEN, "停止": RED, "解锁": ORANGE, "配对": BRAND,
    "开灯": YELLOW, "关灯": YELLOW, "待命": TEXT,
}
STATE_TEXT = {"flying": "飞行中", "armed": "已解锁", "idle": "待命"}
STATE_COLOR = {"flying": RED, "armed": ORANGE, "idle": GREEN}


def vbat_color(v):
    if v < 6.8:
        return RED
    if v < 7.2:
        return YELLOW
    return GREEN


def draw_header(lcd, n_online, n_armed=0, pairing=False, blink=False):
    lcd.fill_rect(0, 0, W - 1, HDR_H - 1, CARD)
    lcd.text(8, 10, "蝴蝶语音遥控", TEXT)
    if pairing:
        if blink:
            lcd.text_r(231, 10, "配对中…", ORANGE)
    elif n_armed:
        # FLEET ARMED — the safety-relevant state, impossible to miss.
        lcd.text_r(231, 10, "已解锁 %d/%d" % (n_armed, n_online), RED if blink else ORANGE)
    elif n_online:
        lcd.text_r(231, 10, "待命 %d" % n_online, GREEN)
    else:
        lcd.text_r(231, 10, "未连接", MUTED)
    lcd.fill_rect(0, HDR_H, W - 1, HDR_H + 1, BRAND)


def draw_hero(lcd, word, target="", listening=False, blink=False):
    lcd.card(HERO_X0, HERO_Y0, HERO_X1, HERO_Y1)
    accent = WORD_COLOR.get(word, BRAND)
    if word == "待命":
        accent = ACCENT_IDLE                 # idle: quiet but structural
    if listening:
        accent = BRAND if blink else BORDER
    lcd.fill_rect(HERO_X0, HERO_Y0, HERO_X0 + 3, HERO_Y1, accent)
    if listening:
        word = "聆听中…"
        accent_text = BRAND
    else:
        accent_text = WORD_COLOR.get(word, TEXT)
    if target:
        lcd.text(HERO_X0 + 12, HERO_TAG_Y, "→ " + target, MUTED)
    lcd.text_c(HERO_CX, HERO_WORD_Y, word, accent_text, size=32)
    lcd.text_c(HERO_CX, HERO_CAP_Y, "LISTENING" if listening else CAPTION.get(word, ""), MUTED)


def draw_swarm(lcd, swarm, sel):
    """The unnumbered butterflies ("集群"): one square each, controlled as a
    whole by bare commands. Dim placeholders when the swarm is empty."""
    y0 = SWARM_Y0
    lcd.card(ROW_X0, y0, ROW_X1, y0 + SWARM_H - 1)
    lcd.fill_rect(ROW_X0, y0, ROW_X0 + 2, y0 + SWARM_H - 1, BRAND if sel else BORDER)
    lcd.text(ROW_X0 + 10, y0 + 8, "集群", BRAND if sel else (TEXT if swarm else MUTED))
    x = ROW_X0 + 52
    if swarm:
        for b in swarm:
            lcd.fill_rect(x, y0 + 10, x + 11, y0 + 21, vbat_color(b["vbat"]))
            x += 18
        lcd.text_r(ROW_X1 - 10, y0 + 8, "%d只" % len(swarm), MUTED)
    else:
        for k in range(3):
            lcd.fill_rect(x, y0 + 10, x + 11, y0 + 21, BORDER)
            x += 18
        lcd.text_r(ROW_X1 - 10, y0 + 8, "0只", MUTED)


def draw_row(lcd, i, b):
    """One numbered butterfly slot. b = None -> placeholder (offline)."""
    y0 = ROW_Y0 + i * ROW_PITCH
    lcd.card(ROW_X0, y0, ROW_X1, y0 + ROW_H - 1)
    sel = bool(b) and b.get("sel")
    lcd.fill_rect(ROW_X0, y0, ROW_X0 + 2, y0 + ROW_H - 1, BRAND if sel else BORDER)

    label = b["num"] if b else ("一二三"[i] + "号")
    offline = (not b) or b["state"] == "offline"
    if offline:
        lcd.dot(ROW_X0 + 9, y0 + 7, BORDER)
        lcd.text(ROW_X0 + 22, y0 + 3, label, MUTED)
        lcd.text_r(ROW_X1 - 10, y0 + 3, "未连接", MUTED)
        return

    lcd.dot(ROW_X0 + 9, y0 + 7, STATE_COLOR[b["state"]])
    x = lcd.text(ROW_X0 + 22, y0 + 3, label, BRAND if sel else TEXT)
    volt = "%.2fV" % b["vbat"]
    if b.get("name"):
        room = (ROW_X1 - 10 - tw(volt) - 8) - (x + 8)
        if room >= 16:
            lcd.text(x + 8, y0 + 3, lcd.clip(b["name"], room), MUTED)
    lcd.text_r(ROW_X1 - 10, y0 + 3, volt, vbat_color(b["vbat"]))
    parts = [STATE_TEXT[b["state"]]] + ([b["mode"]] if b.get("mode") else [])
    lcd.text(ROW_X0 + 22, y0 + 16, " · ".join(parts), MUTED)


def draw_footer(lcd, n_online, notice="", pairing=False, blink=False, tx_ok=0, tx_fail=0):
    if notice:
        lcd.text(8, STATS_Y, notice, RED)
    elif pairing and blink:
        lcd.text(8, STATS_Y, "配对中…", ORANGE)
    else:
        lcd.text(8, STATS_Y, "发 %d  ·  错 %d" % (tx_ok, tx_fail), RED if tx_fail else MUTED)
    lcd.text(8, HINT_Y, "K2按住说话", MUTED)
    lcd.text(W - 8 - 5 * 8, HINT_Y, "K0 急停", MUTED)   # 3 ASCII + 2 CJK = 56 px


def render(state, out):
    lcd = Lcd()
    s = dict(state)
    rows = s.get("rows", [None] * ROW_N)
    swarm = s.get("swarm", [])
    n_online = sum(1 for b in rows if b and b["state"] != "offline") + len(swarm)
    draw_header(lcd, n_online, s.get("n_armed", 0), s.get("pairing", False), s.get("blink", False))
    draw_hero(lcd, s.get("word", "待命"), s.get("target", ""),
              s.get("listening", False), s.get("blink", False))
    for i in range(ROW_N):
        draw_row(lcd, i, rows[i] if i < len(rows) else None)
    draw_swarm(lcd, swarm, s.get("target", "") == "全体")
    draw_footer(lcd, n_online, s.get("notice", ""), s.get("pairing", False),
                s.get("blink", False), s.get("tx_ok", 1234), s.get("tx_fail", 0))
    lcd.img.save(os.path.join(OUT_DIR, out))
    print("wrote", out)


B1 = dict(num="一号", name="馨翼仿生·AERO", vbat=8.32, state="flying", mode="左转 · 爬升", sel=True)
B1a = dict(B1, state="armed", mode="", sel=False)
B1i = dict(B1, state="idle", mode="", sel=False)
B2 = dict(num="二号", name="馨翼仿生·B", vbat=7.26, state="armed", mode="平飞")
B2f = dict(B2, state="flying", mode="开灯", sel=True)
B3 = dict(num="三号", name="", vbat=6.72, state="idle", mode="")
S2 = [dict(vbat=7.9), dict(vbat=6.72)]

STATES = [
    ("mock_idle.png", dict()),
    ("mock_single.png", dict(word="起飞", target="全体", swarm=[dict(vbat=8.32)])),
    ("mock_multi_fly.png", dict(word="左盘旋", target="一号", rows=[B1, B2, B3], swarm=S2)),
    ("mock_fleet_armed.png", dict(n_armed=2, rows=[B1, B2f, B3], swarm=S2)),
    ("mock_multi_all.png", dict(word="停止", target="全体", rows=[B1, B2f, None], swarm=S2)),
    ("mock_listening.png", dict(listening=True, blink=True, target="二号", rows=[B1, B2f, B3])),
    ("mock_reject.png", dict(word="降落", target="二号", notice="二号未连接", rows=[B1, None, None])),
    ("mock_pairing.png", dict(pairing=True, blink=True, word="配对", target="全体", rows=[B1, B2, B3])),
]

if __name__ == "__main__":
    sel = sys.argv[2:] if len(sys.argv) > 2 and sys.argv[1] == "--all" else [s[0] for s in STATES]
    for name, st in STATES:
        if name in sel:
            render(st, name)
