/**
 * On-board status screen for the voice controller (ATK-DNESP32S3B).
 *
 * Dark "instrument" theme, designed in Tool/ui_mock.py (pixel-faithful
 * mock: same 1-bit SimSun glyphs, same geometry). Keep the two in sync.
 *
 * Glyphs come from ui_font.c (Tool/gen_font.py): CJK 16x16 + ASCII 8x16,
 * plus a 32x32 CJK subset for the hero word. Text is fg-only over
 * pre-cleared regions; set pixels are merged into horizontal runs so a
 * glyph costs a handful of fill transactions instead of one per pixel.
 *
 * Rules of engagement:
 *   - ONLY the ui_task touches the panel. Producers push events into a
 *     queue; status is re-derived from the engine/link snapshots and a
 *     region is redrawn only when its text/color changed (or when it blinks).
 *   - Large clears go in <= 8-row bands so every DMA buffer stays in
 *     internal RAM (PSRAM is enabled on this build).
 *
 * Screen layout (240x320 portrait), one row per butterfly:
 *   y   0..35   header card: title left, "在线 N" / 配对中… / 未连接 right
 *   y  36..37   brand line
 *   y  42..112  hero card: accent bar, "→ 一号" target tag, 32px command
 *               word, English caption
 *   y 118..221  numbered butterfly rows 一号/二号/三号 (32 px tall, 36 px pitch):
 *                 line 1: state dot, number, device name, voltage
 *                 line 2: 待命 / 已解锁 / 飞行中 · mode (turn / pitch / light)
 *               The row of the last command's target carries a bright bar.
 *   y 226..257  swarm strip: the unnumbered butterflies, one square each
 *               (battery colour) + N只; highlighted by bare commands.
 *   y 264       status line: 发 N · 错 N  (or 配对中… / N号未连接 /
 *               the K0 numbered-pairing prompts)
 *   y 299       footer hints: K2按住说话 ………………… K0 急停
 */

#include <string.h>
#include <stdio.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "driver/i2c.h"
#include "esp_log.h"

#include "bsp_xl9555.h"
#include "bsp_lcd.h"
#include "ui_font.h"

#include "ui.h"
#include "command_engine.h"
#include "esp_now_link.h"

static const char *TAG = "VCTRL_UI";

/* ---- I2C bus (shared with the ES8311 codec) ---- */
#define I2C_MASTER_SCL_IO   GPIO_NUM_45
#define I2C_MASTER_SDA_IO   GPIO_NUM_48
#define I2C_MASTER_FREQ_HZ  400000
#define I2C_MASTER_PORT     I2C_NUM_0

/* ---- Palette (RGB565) ---- */
#define RGB565(r, g, b)   ((uint16_t)((((r) >> 3) << 11) | (((g) >> 2) << 5) | ((b) >> 3)))
#define C_BG       RGB565(0x0E, 0x10, 0x14)
#define C_CARD     RGB565(0x1A, 0x1E, 0x26)
#define C_BORDER   RGB565(0x27, 0x2C, 0x36)
#define C_TEXT     RGB565(0xF2, 0xF4, 0xF8)
#define C_MUTED    RGB565(0x9A, 0xA3, 0xB2)
#define C_BRAND    RGB565(0x38, 0xBD, 0xF8)
#define C_GREEN    RGB565(0x22, 0xC5, 0x5E)
#define C_RED      RGB565(0xEF, 0x44, 0x44)
#define C_ORANGE   RGB565(0xF5, 0x9E, 0x0B)
#define C_YELLOW   RGB565(0xEA, 0xB3, 0x08)
#define C_IDLE_BAR RGB565(0x3A, 0x41, 0x50)

/* ---- Layout ---- */
#define HDR_H       36
#define HERO_X0     8
#define HERO_Y0     42
#define HERO_X1     231
#define HERO_Y1     112
#define HERO_CX     ((HERO_X0 + 4 + HERO_X1) / 2)
#define HERO_TAG_Y  46
#define HERO_WORD_Y 60
#define HERO_CAP_Y  94
#define ROW_X0      8
#define ROW_X1      231
#define ROW_Y0      118
#define ROW_PITCH   36
#define ROW_H       32
#define ROW_N       3
#define STATS_Y     264
#define HINT_Y      299

#define LINE_W      48          /* region text cache in BYTES (UTF-8) */
#define NOTICE_MS   3000        /* "N号未连接" stays this long */

/* Set when the XL9555 came up: gates the K1/K2 buttons task. */
static bool s_buttons_ok = false;
static bool s_ui_ok = false;              // whole stack (I2C+XL9555+LCD)
static volatile bool s_listening = false; // push-to-talk indicator

static const char *const k_cn_num[VC_BFLY_NUMBERED] = { "一", "二", "三" };

static uint32_t ui_now_ms(void)
{
    return (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
}

/* ---- Glyph / text rendering ---- */

/* Draw a 1-bit glyph: `rows` holds `h` rows of `row_bytes` bytes, MSB =
 * leftmost pixel. Set pixels are merged into horizontal runs (one fill
 * per run). Only fg pixels are drawn; callers clear the region first. */
static void draw_glyph(uint16_t x, uint16_t y, const uint8_t *rows,
                       int row_bytes, int h, uint16_t fg, int scale)
{
    for (int r = 0; r < h; r++) {
        const uint8_t *row = rows + r * row_bytes;
        int total_bits = row_bytes * 8;
        int run = -1;
        for (int b = 0; b <= total_bits; b++) {
            bool on = b < total_bits && (row[b >> 3] & (0x80 >> (b & 7)));
            if (on && run < 0) {
                run = b;
            } else if (!on && run >= 0) {
                lcd_fill_rect(x + run * scale, y + r * scale,
                              x + b * scale - 1, y + (r + 1) * scale - 1, fg);
                run = -1;
            }
        }
    }
}

/* Decode the next UTF-8 code point; returns its byte length (1 for
 * anything malformed, which the caller then skips). */
static int utf8_next(const char *s, uint16_t *code)
{
    unsigned char c = (unsigned char)s[0];
    if (c < 0x80) {
        *code = c;
        return 1;
    }
    if ((c & 0xF0) == 0xE0 && s[1] && s[2]) {
        *code = (uint16_t)(((c & 0x0F) << 12) | ((s[1] & 0x3F) << 6) | (s[2] & 0x3F));
        return 3;
    }
    if ((c & 0xE0) == 0xC0 && s[1]) {
        *code = (uint16_t)(((c & 0x1F) << 6) | (s[1] & 0x3F));
        return 2;
    }
    *code = 0;
    return 1;
}

/* Width in px: CJK chars are `cjk_w` wide, ASCII half of that. */
static int text_width(const char *s, int cjk_w)
{
    int w = 0;
    while (*s) {
        uint16_t code;
        s += utf8_next(s, &code);
        w += (code >= 0x80) ? cjk_w : cjk_w / 2;
    }
    return w;
}

/* big = false: CJK 16px + ASCII 8x16. big = true: CJK 32px + ASCII 8x16
 * at 2x, so a mixed string shares one baseline grid. */
static void draw_text_ex(uint16_t x, uint16_t y, const char *s, uint16_t fg, bool big)
{
    while (*s) {
        uint16_t code;
        int n = utf8_next(s, &code);
        if (code < 0x80) {
            const uint8_t *g = (code >= 0x20 && code < 0x80) ? UI_FONT_ASCII[code - 0x20]
                                                             : UI_FONT_ASCII[0];
            draw_glyph(x, y, g, 1, 16, fg, big ? 2 : 1);
            x += (big ? 16 : 8);
        } else if (big) {
            const ui_glyph_cn32_t *g = ui_font_cn32_lookup(code);
            if (g) draw_glyph(x, y, g->rows, 4, 32, fg, 1);
            x += 32;
        } else {
            const ui_glyph_cn_t *g = ui_font_cn_lookup(code);
            if (g) draw_glyph(x, y, g->rows, 2, 16, fg, 1);
            x += 16;
        }
        s += n;
    }
}

static void draw_text(uint16_t x, uint16_t y, const char *s, uint16_t fg)
{
    draw_text_ex(x, y, s, fg, false);
}

static void draw_text_cx(uint16_t cx, uint16_t y, const char *s, uint16_t fg, bool big)
{
    draw_text_ex((uint16_t)(cx - text_width(s, big ? 32 : 16) / 2), y, s, fg, big);
}

/* Draw s truncated to max_w px (whole characters only). */
static void draw_text_clip(uint16_t x, uint16_t y, const char *s, int max_w, uint16_t fg)
{
    int w = 0;
    while (*s) {
        uint16_t code;
        int n = utf8_next(s, &code);
        int cw = (code >= 0x80) ? 16 : 8;
        if (w + cw > max_w) break;
        char one[4] = {0};
        memcpy(one, s, (size_t)n);       // this character alone
        draw_text(x, y, one, fg);
        x = (uint16_t)(x + cw);
        w += cw;
        s += n;
    }
}

/* ---- Shape helpers (the panel API only has fill_rect) ---- */

/* Fill a region in <= 8-row bands (keeps DMA buffers in internal RAM). */
static void clear_banded(uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1, uint16_t color)
{
    for (uint16_t by = y0; by <= y1; by += 8) {
        uint16_t ye = by + 7;
        if (ye > y1) ye = y1;
        lcd_fill_rect(x0, by, x1, ye, color);
    }
}

/* Card = 1px border + slightly lighter fill. */
static void draw_card(uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1)
{
    lcd_fill_rect(x0, y0, x1, y1, C_BORDER);
    lcd_fill_rect(x0 + 1, y0 + 1, x1 - 1, y1 - 1, C_CARD);
}

/* 7x7 status dot with the corners knocked out to read as round. */
static void draw_dot(uint16_t x, uint16_t y, uint16_t col)
{
    lcd_fill_rect(x, y, x + 6, y + 6, col);
    lcd_fill_rect(x, y, x, y, C_CARD);
    lcd_fill_rect(x + 6, y, x + 6, y, C_CARD);
    lcd_fill_rect(x, y + 6, x, y + 6, C_CARD);
    lcd_fill_rect(x + 6, y + 6, x + 6, y + 6, C_CARD);
}

/* ---- Region caches: redraw only when text or color changed ---- */

typedef struct {
    char     text[LINE_W];
    uint16_t color;
} region_t;

static bool region_update(region_t *r, const char *text, uint16_t color)
{
    if (strcmp(r->text, text) == 0 && r->color == color) return false;
    strlcpy(r->text, text, sizeof(r->text));
    r->color = color;
    return true;
}

/* ---- Hero card: last command + its target / listening ---- */

static vc_cmd_t s_last_cmd = VC_CMD_NONE;
static volatile int s_last_slot = VC_TARGET_ALL;
static volatile bool s_cmd_redraw = true;
static QueueHandle_t s_cmd_queue;    /* wake-ups only; value ignored */
static bool s_hero_listening;        // what the hero currently shows
static bool s_hero_blink;            // accent phase currently drawn
static int  s_hero_pair_mode = -1;   // pairing state the hero was last drawn for
static int  s_hero_pair_num = 0;

static const char *cmd_word(vc_cmd_t cmd)
{
    switch (cmd) {
    case VC_CMD_ARM:      return "解锁";
    case VC_CMD_DISARM:   return "停止";
    case VC_CMD_TAKEOFF:  return "起飞";
    case VC_CMD_LEFT:     return "左转";
    case VC_CMD_RIGHT:    return "右转";
    case VC_CMD_SPIRAL_L: return "左盘旋";
    case VC_CMD_SPIRAL_R: return "右盘旋";
    case VC_CMD_STRAIGHT: return "直飞";
    case VC_CMD_CLIMB:    return "拉高";
    case VC_CMD_DIVE:     return "降低";
    case VC_CMD_LAND:     return "降落";
    case VC_CMD_LIGHT:    return vc_engine_state(s_last_slot == VC_TARGET_ALL ? 0 : s_last_slot)->button6
                                 ? "开灯" : "关灯";
    default:              return "待命";
    }
}

static const char *cmd_caption(const char *word)
{
    struct { const char *cn; const char *en; } cap[] = {
        {"待命", "READY"},     {"起飞", "TAKEOFF"},   {"停止", "STOP"},
        {"解锁", "ARM"},       {"左转", "TURN LEFT"}, {"右转", "TURN RIGHT"},
        {"左盘旋", "SPIRAL LEFT"}, {"右盘旋", "SPIRAL RIGHT"},
        {"直飞", "GO STRAIGHT"},{"拉高", "CLIMB"},   {"降低", "DESCEND"},
        {"降落", "LAND"},      {"开灯", "LIGHT ON"},  {"关灯", "LIGHT OFF"},
        {"配对", "PAIRING"},
    };
    for (size_t i = 0; i < sizeof(cap) / sizeof(cap[0]); i++) {
        if (strcmp(cap[i].cn, word) == 0) return cap[i].en;
    }
    return "";
}

static uint16_t cmd_color(const char *word)
{
    if (strcmp(word, "起飞") == 0) return C_GREEN;
    if (strcmp(word, "停止") == 0) return C_RED;
    if (strcmp(word, "解锁") == 0) return C_ORANGE;
    if (strcmp(word, "配对") == 0) return C_BRAND;
    if (strcmp(word, "开灯") == 0 || strcmp(word, "关灯") == 0) return C_YELLOW;
    if (strcmp(word, "待命") == 0) return C_TEXT;
    return C_BRAND;
}

/* "→ 一号" / "→ 全体" / "→ <name>": who the last command was for. */
static void target_tag(int slot, char *out, size_t n)
{
    if (slot == VC_TARGET_ALL) {
        strlcpy(out, "→ 全体", n);
        return;
    }
    vc_bfly_info_t bf;
    if (vc_link_bfly_slot(slot, &bf)) {
        if (bf.number > 0)            snprintf(out, n, "→ %s号", k_cn_num[bf.number - 1]);
        else if (bf.name[0])          snprintf(out, n, "→ %s", bf.name);
        else                          snprintf(out, n, "→ %02X:%02X", bf.mac[4], bf.mac[5]);
    } else if (slot >= 0 && slot < VC_BFLY_NUMBERED) {
        snprintf(out, n, "→ %s号", k_cn_num[slot]);      // went offline since
    } else {
        strlcpy(out, "→ ?", n);
    }
}

/* pair_mode: 0 = normal, 1 = numbered-pairing select screen, 2 = window open */
static void draw_hero(bool blink, int pair_mode, int pair_num)
{
    const char *word;
    uint16_t accent;
    bool tagged = !s_listening && s_last_cmd != VC_CMD_NONE;
    char pair_tag[LINE_W];

    if (s_listening) {
        word = "聆听中…";
        accent = blink ? C_BRAND : C_IDLE_BAR;
    } else if (pair_mode != 0) {
        word = (pair_mode == 2) ? "配对中…" : "配对";
        accent = C_BRAND;
        if (pair_num == VC_ASSIGN_SWARM) {
            strlcpy(pair_tag, "→ 集群", sizeof(pair_tag));
        } else {
            snprintf(pair_tag, sizeof(pair_tag), "→ %s号",
                     (pair_num >= 1 && pair_num <= VC_BFLY_NUMBERED) ? k_cn_num[pair_num - 1] : "?");
        }
        tagged = true;
    } else {
        word = cmd_word(s_last_cmd);
        accent = (s_last_cmd == VC_CMD_NONE) ? C_IDLE_BAR : cmd_color(word);
    }

    /* Tag + word + caption area (banded: over the 16 KB DMA mark). */
    clear_banded(HERO_X0 + 4, HERO_TAG_Y - 3, HERO_X1 - 1, HERO_CAP_Y + 17, C_CARD);
    lcd_fill_rect(HERO_X0, HERO_Y0, HERO_X0 + 3, HERO_Y1, accent);

    if (tagged) {
        char tag[LINE_W];
        if (pair_mode != 0) {
            strlcpy(tag, pair_tag, sizeof(tag));
        } else {
            target_tag(s_last_slot, tag, sizeof(tag));
        }
        draw_text_clip(HERO_X0 + 12, HERO_TAG_Y, tag, HERO_X1 - (HERO_X0 + 12) - 4, C_MUTED);
    }

    draw_text_cx(HERO_CX, HERO_WORD_Y, word, s_listening ? C_BRAND : cmd_color(word), true);
    draw_text_cx(HERO_CX, HERO_CAP_Y, s_listening ? "LISTENING" : cmd_caption(word), C_MUTED, false);
    s_hero_listening = s_listening;
    s_hero_blink = blink;
    s_hero_pair_mode = pair_mode;
    s_hero_pair_num = pair_num;
}

static void wake_ui(void)
{
    /* Wake the UI task right away instead of waiting for its 250 ms poll. */
    if (s_cmd_queue) {
        vc_cmd_t v = VC_CMD_NONE;
        xQueueSend(s_cmd_queue, &v, 0);
    }
}

void ui_show_cmd(vc_cmd_t cmd, int slot)
{
    s_last_cmd = cmd;
    s_last_slot = slot;
    s_cmd_redraw = true;
    wake_ui();
}

/* ---- Status line notices ---- */

static char s_notice[LINE_W];
static volatile uint32_t s_notice_until_ms = 0;
static uint16_t s_notice_color = C_RED;

static void set_notice(const char *text, uint16_t color)
{
    strlcpy(s_notice, text, sizeof(s_notice));
    s_notice_color = color;
    s_notice_until_ms = ui_now_ms() + NOTICE_MS;
    wake_ui();
}

void ui_show_notice(const char *text)
{
    set_notice(text, C_RED);
}

void ui_show_reject(int number)
{
    char text[LINE_W];
    if (number >= 1 && number <= VC_BFLY_NUMBERED) {
        snprintf(text, sizeof(text), "%s号未连接", k_cn_num[number - 1]);
    } else {
        strlcpy(text, "未连接", sizeof(text));
    }
    set_notice(text, C_RED);
}

/* ---- Numbered pairing (K0 hold) ---- */

static volatile int s_pair_sel = -1;     // select mode: -1 off; 0 = swarm, 1..3 = number

void ui_pair_select(int number)
{
    s_pair_sel = number;
    wake_ui();
}

/* ---- Butterfly rows ---- */

/* Row cache: an FNV-1a hash of everything that affects the row's look, so
 * a row is redrawn only when its content actually changed. */
typedef struct {
    uint32_t sig;
    bool drawn;             // a card is currently on screen for this row
} row_cache_t;
static row_cache_t s_row_cache[ROW_N];

static uint32_t sig_str(uint32_t h, const char *s)
{
    while (*s) { h ^= (uint8_t)*s++; h *= 16777619u; }
    return h;
}

static uint32_t sig_val(uint32_t h, uint32_t v)
{
    for (int i = 0; i < 4; i++) { h ^= (v >> (8 * i)) & 0xFFu; h *= 16777619u; }
    return h;
}

/* What the engine is commanding for this slot: "左转 · 爬升 · 开灯". */
static void mode_text(int slot, bool armed, char *out, size_t n)
{
    out[0] = '\0';
    if (!armed) return;
    const vc_stick_state_t *st = vc_engine_state(slot);
    const char *parts[3];
    int k = 0;
    if (st->rx < 1848)      parts[k++] = "左转";
    else if (st->rx > 2248) parts[k++] = "右转";
    if (st->ry > 2248)      parts[k++] = "爬升";
    else if (st->ry < 1848) parts[k++] = "俯冲";
    if (st->button6)        parts[k++] = "开灯";
    if (k == 0) {
        strlcpy(out, "平飞", n);
        return;
    }
    for (int i = 0; i < k; i++) {
        if (i) strlcat(out, " · ", n);
        strlcat(out, parts[i], n);
    }
}

static void draw_row(int i, int last_target)
{
    const uint16_t y0 = (uint16_t)(ROW_Y0 + i * ROW_PITCH);
    vc_bfly_info_t bf;
    const bool on = vc_link_bfly_slot(i, &bf);

    char label[LINE_W], volt[LINE_W], mode[LINE_W], line2[LINE_W + 16];
    uint16_t label_col, volt_col, dot_col;

    if (!on) {
        snprintf(label, sizeof(label), "%s号", k_cn_num[i]);
        strlcpy(volt, "未连接", sizeof(volt));
        line2[0] = '\0';
        label_col = C_MUTED;
        volt_col  = C_MUTED;
        dot_col   = C_BORDER;
    } else {
        snprintf(label, sizeof(label), "%s号",
                 k_cn_num[(bf.number > 0 ? bf.number : i + 1) - 1]);
        snprintf(volt, sizeof(volt), "%u.%02uV", bf.vbat_cV / 100, bf.vbat_cV % 100);
        const bool flying = (bf.flags & 0x02) != 0;
        const bool armed  = (bf.flags & 0x01) != 0;
        const char *state = flying ? "飞行中" : armed ? "已解锁" : "待命";
        dot_col   = flying ? C_RED : armed ? C_ORANGE : C_GREEN;
        volt_col  = (bf.vbat_cV < 680) ? C_RED : (bf.vbat_cV < 720) ? C_YELLOW : C_GREEN;
        label_col = (i == last_target) ? C_BRAND : C_TEXT;
        mode_text(i, armed, mode, sizeof(mode));
        if (mode[0]) snprintf(line2, sizeof(line2), "%s · %s", state, mode);
        else         strlcpy(line2, state, sizeof(line2));
    }

    uint32_t sig = 2166136261u;             // FNV offset basis
    sig = sig_str(sig, label);
    sig = sig_str(sig, volt);
    sig = sig_str(sig, line2);
    sig = sig_val(sig, label_col);
    sig = sig_val(sig, volt_col);
    sig = sig_val(sig, dot_col);
    sig = sig_val(sig, (uint32_t)(i == last_target));
    if (s_row_cache[i].drawn && s_row_cache[i].sig == sig) return;
    s_row_cache[i].sig = sig;
    s_row_cache[i].drawn = true;

    draw_card(ROW_X0, y0, ROW_X1, y0 + ROW_H - 1);
    lcd_fill_rect(ROW_X0, y0, ROW_X0 + 2, y0 + ROW_H - 1,
                  (i == last_target) ? C_BRAND : C_BORDER);
    draw_dot(ROW_X0 + 9, y0 + 7, dot_col);

    /* Line 1: label, then the device name if it fits, voltage right-aligned */
    uint16_t x = ROW_X0 + 22;
    draw_text(x, y0 + 3, label, label_col);
    x = (uint16_t)(x + text_width(label, 16));
    const uint16_t v_right = ROW_X1 - 10;
    const int vw = text_width(volt, 16);
    if (on && bf.number > 0 && bf.name[0]) {
        int room = (int)(v_right - vw) - (int)(x + 8) - 8;
        if (room >= 16) draw_text_clip((uint16_t)(x + 8), y0 + 3, bf.name, room, C_MUTED);
    }
    draw_text((uint16_t)(v_right - vw), y0 + 3, volt, volt_col);
    if (line2[0]) draw_text(ROW_X0 + 22, y0 + 16, line2, C_MUTED);
}

/* ---- Swarm strip: the unnumbered butterflies, one square each ---- */

static uint32_t s_swarm_sig = 0;
static bool s_swarm_drawn = false;

static void draw_swarm(bool highlighted)
{
    uint16_t cols[VC_BFLY_MAX];
    int n = 0;
    for (int i = VC_BFLY_NUMBERED; i < VC_BFLY_MAX; i++) {
        vc_bfly_info_t bf;
        if (!vc_link_bfly_slot(i, &bf)) continue;
        cols[n++] = (bf.vbat_cV < 680) ? C_RED : (bf.vbat_cV < 720) ? C_YELLOW : C_GREEN;
    }

    uint32_t sig = 2166136261u;
    sig = sig_val(sig, (uint32_t)n);
    for (int k = 0; k < n; k++) sig = sig_val(sig, cols[k]);
    sig = sig_val(sig, highlighted ? 1u : 0u);
    if (s_swarm_drawn && sig == s_swarm_sig) return;
    s_swarm_sig = sig;
    s_swarm_drawn = true;

    const uint16_t y0 = (uint16_t)(ROW_Y0 + ROW_N * ROW_PITCH);
    draw_card(ROW_X0, y0, ROW_X1, y0 + ROW_H - 1);
    lcd_fill_rect(ROW_X0, y0, ROW_X0 + 2, y0 + ROW_H - 1, highlighted ? C_BRAND : C_BORDER);
    draw_text(ROW_X0 + 10, y0 + 8, "集群", highlighted ? C_BRAND : (n > 0 ? C_TEXT : C_MUTED));

    char count[16];
    snprintf(count, sizeof(count), "%d只", n);
    const int cw = text_width(count, 16);
    draw_text((uint16_t)(ROW_X1 - 10 - cw), y0 + 8, count, C_MUTED);

    /* Squares: one per swarm butterfly (dim placeholders when empty). */
    const uint16_t x_limit = (uint16_t)(ROW_X1 - 10 - cw - 8);
    uint16_t x = ROW_X0 + 52;
    int shown = (n > 0) ? n : 3;
    for (int k = 0; k < shown && (uint16_t)(x + 11) < x_limit; k++) {
        lcd_fill_rect(x, y0 + 10, x + 11, y0 + 21, (n > 0) ? cols[k] : C_BORDER);
        x = (uint16_t)(x + 18);
    }
}

/* ---- Header / status line ---- */

static region_t s_hdr, s_stats;

static void draw_header(int n_online, int n_armed, bool pairing, bool blink)
{
    char text[LINE_W];
    uint16_t col;
    if (pairing) {
        col = C_ORANGE;
        strlcpy(text, blink ? "配对中…" : "", sizeof(text));
    } else if (n_armed > 0) {
        /* FLEET ARMED — the safety-relevant state, impossible to miss:
         * blinking orange/red count instead of the quiet "在线 N". */
        col = blink ? C_RED : C_ORANGE;
        snprintf(text, sizeof(text), "已解锁 %d/%d", n_armed, n_online);
    } else if (n_online > 0) {
        col = C_GREEN;
        snprintf(text, sizeof(text), "待命 %d", n_online);
    } else {
        col = C_MUTED;
        strlcpy(text, "未连接", sizeof(text));
    }
    if (!region_update(&s_hdr, text, col)) return;

    clear_banded(140, 9, HERO_X1, 25, C_CARD);
    if (text[0]) draw_text((uint16_t)(HERO_X1 - text_width(text, 16)), 10, text, col);
}

/* pair_mode as in draw_hero(): the select screen shows the key hints, an
 * open window asks for the butterfly to be powered on. */
static void draw_status_line(int pair_mode, int pair_num, bool pairing, bool blink,
                             uint32_t tx_ok, uint32_t tx_fail)
{
    char text[LINE_W];
    uint16_t col;
    const uint32_t now = ui_now_ms();
    if (s_notice[0] && (int32_t)(s_notice_until_ms - now) > 0) {
        col = s_notice_color;
        strlcpy(text, s_notice, sizeof(text));
    } else if (pair_mode == 1) {
        col = C_BRAND;
        strlcpy(text, "K1换号 K2配对 K0退出", sizeof(text));
    } else if (pair_mode == 2 && pair_num == VC_ASSIGN_SWARM) {
        col = C_ORANGE;
        strlcpy(text, "集群配对 请开机蝴蝶", sizeof(text));
    } else if (pair_mode == 2) {
        col = C_ORANGE;
        snprintf(text, sizeof(text), "开机或重启 %s号蝴蝶",
                 (pair_num >= 1 && pair_num <= VC_BFLY_NUMBERED) ? k_cn_num[pair_num - 1] : "?");
    } else if (pairing) {
        col = C_ORANGE;
        strlcpy(text, blink ? "配对中…" : "", sizeof(text));
    } else {
        col = tx_fail ? C_RED : C_MUTED;
        snprintf(text, sizeof(text), "发 %lu  ·  错 %lu", (unsigned long)tx_ok, (unsigned long)tx_fail);
    }
    if (!region_update(&s_stats, text, col)) return;

    lcd_fill_rect(8, STATS_Y, HERO_X1, STATS_Y + 15, C_BG);
    if (text[0]) draw_text(8, STATS_Y, text, col);
}

/* ---- Static furniture (drawn once) ---- */

static void draw_furniture(void)
{
    clear_banded(0, 0, LCD_WIDTH - 1, LCD_HEIGHT - 1, C_BG);

    /* Header card + brand line */
    lcd_fill_rect(0, 0, LCD_WIDTH - 1, HDR_H - 1, C_CARD);
    lcd_fill_rect(0, HDR_H, LCD_WIDTH - 1, HDR_H + 1, C_BRAND);
    draw_text(8, 10, "蝴蝶语音遥控", C_TEXT);

    /* Hero card frame (tag/word/caption are dynamic) */
    draw_card(HERO_X0, HERO_Y0, HERO_X1, HERO_Y1);

    /* Footer hints: two columns so they never crowd */
    draw_text(8, HINT_Y, "K2按住说话", C_MUTED);
    draw_text(231 - text_width("K0 急停", 16), HINT_Y, "K0 急停", C_MUTED);
}

/* ---- UI task ---- */

static void ui_task(void *arg)
{
    (void)arg;
    int tick = 0;

    for (int i = 0; i < ROW_N; i++) s_row_cache[i].drawn = false;

    while (1) {
        /* Block up to 250 ms; the queue only wakes us up (the producer
         * already stored the command in s_last_cmd). */
        vc_cmd_t cmd;
        if (xQueueReceive(s_cmd_queue, &cmd, pdMS_TO_TICKS(250)) == pdTRUE) {
            /* Let the engine tick once (20 ms) so mirrored state — e.g.
             * the light level right after LIGHT — is fresh when we draw. */
            vTaskDelay(pdMS_TO_TICKS(25));
            s_cmd_redraw = true;
        }
        bool blink = (tick & 1) != 0;

        /* Numbered pairing: 1 = select screen (K1/K2/K0), 2 = window open */
        const int pair_sel = s_pair_sel;
        const int assign_n = vc_link_assign_active();
        const int pair_mode = (pair_sel >= 0) ? 1 : (assign_n >= 0) ? 2 : 0;
        const int pair_num = (pair_mode == 1) ? pair_sel : assign_n;
        int r = vc_link_assign_take_result();
        if (r > 0) {
            char text[LINE_W];
            snprintf(text, sizeof(text), "%s号已配对", k_cn_num[r - 1]);
            set_notice(text, C_GREEN);
        }

        const int n_online = vc_link_bfly_count();
        int n_armed = 0;
        for (int i = 0; i < VC_BFLY_MAX; i++) {
            vc_bfly_info_t bf;
            if (vc_link_bfly_slot(i, &bf) && (bf.flags & 0x01)) n_armed++;
        }
        const bool pairing = assign_n >= 0;
        draw_header(n_online, n_armed, pairing, blink);

        /* Hero: command changes, listening state, listening accent pulse,
         * pairing mode changes */
        if (s_cmd_redraw || s_hero_listening != s_listening ||
            (s_listening && blink != s_hero_blink) ||
            pair_mode != s_hero_pair_mode || pair_num != s_hero_pair_num) {
            s_cmd_redraw = false;
            draw_hero(blink, pair_mode, pair_num);
        }

        /* One row per butterfly; the last command's target is marked */
        const int last_target = vc_engine_last_target();
        for (int i = 0; i < ROW_N; i++) draw_row(i, last_target);
        draw_swarm(last_target == VC_TARGET_ALL);

        draw_status_line(pair_mode, pair_num, pairing, blink, vc_link_tx_ok(), vc_link_tx_fail());

        tick++;
    }
}

/* ---- Init ---- */

static esp_err_t i2c_bus_init(void)
{
    i2c_config_t conf = {
        .mode = I2C_MODE_MASTER,
        .sda_io_num = I2C_MASTER_SDA_IO,
        .scl_io_num = I2C_MASTER_SCL_IO,
        .sda_pullup_en = GPIO_PULLUP_ENABLE,
        .scl_pullup_en = GPIO_PULLUP_ENABLE,
        .master.clk_speed = I2C_MASTER_FREQ_HZ,
    };
    esp_err_t ret = i2c_param_config(I2C_MASTER_PORT, &conf);
    if (ret != ESP_OK) return ret;
    return i2c_driver_install(I2C_MASTER_PORT, I2C_MODE_MASTER, 0, 0, 0);
}

esp_err_t ui_init(void)
{
    esp_err_t ret = i2c_bus_init();
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "I2C bus init failed: %s", esp_err_to_name(ret));
        return ret;
    }

    ret = xl9555_init(I2C_MASTER_PORT);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "XL9555 init failed (no expander?): %s", esp_err_to_name(ret));
        return ret;
    }
    s_buttons_ok = true;

    ret = lcd_init();
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "LCD init failed: %s", esp_err_to_name(ret));
        return ret;
    }

    s_cmd_queue = xQueueCreate(8, sizeof(vc_cmd_t));
    if (!s_cmd_queue) return ESP_ERR_NO_MEM;

    draw_furniture();
    draw_hero(false, 0, 0);

    if (xTaskCreate(ui_task, "ui_task", 4096, NULL, 3, NULL) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }

    ESP_LOGI(TAG, "UI ready (ST7789 240x320, dark theme, multi-butterfly)");
    s_ui_ok = true;
    return ESP_OK;
}

int ui_i2c_port(void)
{
    return I2C_MASTER_PORT;
}

bool ui_buttons_available(void)
{
    return s_buttons_ok;
}

bool ui_init_ok(void)
{
    return s_ui_ok;
}

void ui_voice_listening(bool on)
{
    s_listening = on;
}
