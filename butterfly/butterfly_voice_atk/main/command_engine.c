/**
 * Voice command engine — maps commands to per-butterfly virtual-stick macros.
 *
 * SAFETY: arming is physical only — see command_engine.h.
 *
 * One engine per butterfly slot (see command_engine.h). A bare command
 * targets every attached slot, a numbered command one slot only.
 *
 * All timing constants match the butterfly receiver state machines:
 *   - takeoff: button1 pulse while armed -> instant one-key takeoff with the
 *     strong climb priming; the butterfly then blends pitch into cruise
 *     over 3 s once airborne (amplitude 1 s later) and turns stunt OFF by
 *     itself. We only mirror that window so "直飞" can cut it short.
 *     (The stock C3 remote still uses the 3 s button3 hold, which we no
 *     longer emulate.)
 *   - short button3 press after takeoff toggles stunt (we pulse 150 ms).
 *   - turn/climb axes: center 2048, deadzone +/-200, range 0..4095.
 */

#include <string.h>
#include <stdio.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"

#include "command_engine.h"
#include "esp_now_link.h"

static const char *TAG = "VCTRL_CMD";

/* ---- Receiver-side constants (do not change without re-reading the
 * butterfly receiver code — see docs/protocol_spec.md) ---- */
#define RX_CENTER        2048
#define RY_CENTER        2048
#define TK_CMD_PULSE_MS  300    // button1 pulse; the butterfly acts on the rising edge (3+ frames even at 16 Hz per butterfly)
#define TK_BLEND_MS      3400   // butterfly blends climb -> cruise for 3 s once airborne (stunt ON meanwhile)
#define BTN3_PULSE_MS    150    // short press duration (stunt toggle)
#define DISARM_BURST_MS  400    // broadcast disarm frames after a bare DISARM
#define ARM_RELOCK_MS    60000U  // armed but nothing launched -> relock (safety)

/* ---- Macro tuning defaults ---- */
#define DEF_TURN_MS      2000
// 1800 = 87% of the receiver's post-deadzone travel (2048+200..4095). The old
// 900 was only 38% -> 2.2 deg wing-center offset, i.e. 16% of RC full stick,
// and SPIRAL (half of this) fell under the receiver's 15 deg/s deadband.
#define DEF_TURN_DEPTH   1800
#define DEF_RAMP_MS      400
#define DEF_CLIMB_RY     3700
#define DEF_DIVE_RY      400

static uint32_t vc_now_ms(void)
{
    return (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
}

/* ---- Per-slot engine state (written by the tick task) ---- */
typedef struct {
    volatile bool attached;         // butterfly online (set from the link layer)
    // Latched flight mode
    bool     armed;
    bool     light_on;
    bool     stunt_on;        // mirror of the butterfly's stunt state
    int8_t   ry_mode;         // 0 = neutral, +1 = climb, -1 = dive
    // Turn pulse
    int8_t   turn_dir;        // -1 left, +1 right, 0 none
    uint32_t turn_until_ms;   // 0 = no active turn
    // Turn axis, ramped: rx_offset is where the stick actually is,
    // rx_target is where the command wants it. The offset slews towards
    // the target at a limited rate, so a turn eases in and eases out
    // instead of stepping (an abrupt stick jump upsets the butterfly).
    float    rx_offset;
    int      rx_target;
    uint32_t last_tick_ms;
    // Takeoff sequence: 1 = takeoff command pulse (button1),
    // 2 = receiver's climb -> cruise blend window (stunt ON), 0 = idle
    int8_t   tk_phase;
    uint32_t tk_until_ms;
    // When K1 armed this slot (0 = unknown); the arm-relock timer starts here
    uint32_t armed_at_ms;
    // Standalone short button3 pulse (stunt toggle from STRAIGHT)
    uint32_t btn3_pulse_until_ms;
} engine_state_t;

static engine_state_t   s_eng[VC_ENGINE_MAX];
static vc_stick_state_t s_sticks[VC_ENGINE_MAX];
static vc_tuning_t      s_tun;

/* Controller-wide (not per slot) */
static volatile uint32_t s_disarm_burst_until_ms = 0;
static volatile int s_last_target = VC_TARGET_ALL;

/* ---- Tiny command ring buffer (execute from any task, consume in tick) ---- */
#define CMD_QUEUE_LEN 8
typedef struct {
    vc_cmd_t cmd;
    int8_t   slot;          // VC_TARGET_ALL or 0..VC_ENGINE_MAX-1
} queued_cmd_t;
static queued_cmd_t s_cmd_queue[CMD_QUEUE_LEN];
static volatile int s_cmd_head = 0;   // write index
static volatile int s_cmd_tail = 0;   // read index
static portMUX_TYPE s_cmd_mux = portMUX_INITIALIZER_UNLOCKED;

static void reset_engine(engine_state_t *e, uint32_t now)
{
    memset(e, 0, sizeof(*e));
    e->rx_offset = 0.0f;
    e->last_tick_ms = now;
}

void vc_engine_init(void)
{
    uint32_t now = vc_now_ms();
    memset(s_eng, 0, sizeof(s_eng));
    memset(s_sticks, 0, sizeof(s_sticks));
    for (int i = 0; i < VC_ENGINE_MAX; i++) {
        reset_engine(&s_eng[i], now);
        s_sticks[i].rx = RX_CENTER;
        s_sticks[i].ry = RY_CENTER;
    }
    s_tun.turn_ms    = DEF_TURN_MS;
    s_tun.turn_depth = DEF_TURN_DEPTH;
    s_tun.ramp_ms    = DEF_RAMP_MS;
    s_tun.climb_ry   = DEF_CLIMB_RY;
    s_tun.dive_ry    = DEF_DIVE_RY;

    ESP_LOGI(TAG, "Command engine ready (%d slots). turn=%ldms depth=%ld ramp=%ldms climb=%ld dive=%ld",
             VC_ENGINE_MAX,
             (long)s_tun.turn_ms, (long)s_tun.turn_depth, (long)s_tun.ramp_ms,
             (long)s_tun.climb_ry, (long)s_tun.dive_ry);
}

static bool slot_ok(int slot)
{
    return slot >= 0 && slot < VC_ENGINE_MAX;
}

/* Commands that are allowed while the target is disarmed: STOP is the
 * safe direction, LIGHT finds a butterfly on the ground, STRAIGHT only
 * neutralises sticks. Everything else — above all TAKEOFF — needs K1. */
static bool needs_armed(vc_cmd_t cmd)
{
    switch (cmd) {
    case VC_CMD_DISARM:
    case VC_CMD_LIGHT:
    case VC_CMD_STRAIGHT:
        return false;
    default:
        return true;
    }
}

bool vc_engine_execute(vc_cmd_t cmd, int slot)
{
    if (cmd == VC_CMD_NONE) return false;
    if (slot != VC_TARGET_ALL &&
        (!slot_ok(slot) || !s_eng[slot].attached)) {
        ESP_LOGW(TAG, "Refused %s for slot %d: butterfly offline", vc_cmd_name(cmd), slot);
        return false;
    }
    /* Voice-arming gate: on a disarmed target only the harmless commands
     * pass. A bare command checks every attached slot; if any is armed it
     * goes through and apply_command() skips the disarmed ones below. */
    if (needs_armed(cmd)) {
        if (slot == VC_TARGET_ALL) {
            if (!vc_engine_any_armed()) {
                ESP_LOGW(TAG, "Refused %s: nothing armed (press K1)", vc_cmd_name(cmd));
                return false;
            }
        } else if (!s_eng[slot].armed) {
            ESP_LOGW(TAG, "Refused %s for slot %d: not armed (press K1)",
                     vc_cmd_name(cmd), slot);
            return false;
        }
    }

    queued_cmd_t q = { cmd, (int8_t)slot };
    portENTER_CRITICAL(&s_cmd_mux);
    int next = (s_cmd_head + 1) % CMD_QUEUE_LEN;
    if (next == s_cmd_tail) {
        portEXIT_CRITICAL(&s_cmd_mux);
        ESP_LOGW(TAG, "Command queue full, dropped %s", vc_cmd_name(cmd));
        return false;
    }
    s_cmd_queue[s_cmd_head] = q;
    s_cmd_head = next;
    portEXIT_CRITICAL(&s_cmd_mux);

    s_last_target = slot;
    if (slot == VC_TARGET_ALL) {
        ESP_LOGI(TAG, ">>> [全体] %s", vc_cmd_name(cmd));
    } else {
        ESP_LOGI(TAG, ">>> [%d] %s", slot, vc_cmd_name(cmd));
    }
    return true;
}

void vc_engine_attach(int slot, bool armed)
{
    if (!slot_ok(slot) || s_eng[slot].attached) return;
    engine_state_t *e = &s_eng[slot];
    reset_engine(e, vc_now_ms());
    e->armed = armed;      // the butterfly is the source of truth on (re)connect
    e->attached = true;
    s_sticks[slot].rx = RX_CENTER;
    s_sticks[slot].ry = RY_CENTER;
    ESP_LOGI(TAG, "Slot %d online (%s)", slot, armed ? "armed" : "disarmed");
}

void vc_engine_detach(int slot)
{
    if (!slot_ok(slot) || !s_eng[slot].attached) return;
    s_eng[slot].attached = false;
    ESP_LOGI(TAG, "Slot %d offline", slot);
}

/* Apply one command to one engine. */
static void apply_to(engine_state_t *e, vc_cmd_t cmd, uint32_t now)
{
    switch (cmd) {
    case VC_CMD_ARM:
        e->armed = true;
        break;

    case VC_CMD_DISARM:
        e->armed = false;
        e->ry_mode = 0;
        e->turn_dir = 0;
        e->turn_until_ms = 0;
        e->rx_target = 0;          // ramp back to center
        e->tk_phase = 0;
        e->btn3_pulse_until_ms = 0;
        e->stunt_on = false;
        break;

    case VC_CMD_TAKEOFF:
        // Arming is physical: the gate in vc_engine_execute() already refused
        // this on a disarmed slot, so no auto-arm here anymore.
        e->tk_phase = 1;                 // start the takeoff command pulse
        e->tk_until_ms = now + TK_CMD_PULSE_MS;
        e->ry_mode = 0;                  // level pitch during launch
        e->turn_dir = 0;
        e->turn_until_ms = 0;
        e->rx_target = 0;                // level the wings for launch
        break;

    case VC_CMD_LEFT:
        e->turn_dir = -1;
        e->turn_until_ms = now + s_tun.turn_ms;
        e->rx_target = -s_tun.turn_depth;
        break;

    case VC_CMD_RIGHT:
        e->turn_dir = 1;
        e->turn_until_ms = now + s_tun.turn_ms;
        e->rx_target = s_tun.turn_depth;
        break;

    case VC_CMD_SPIRAL_L:
        // Same pulse as a turn but at half the stick depth: a wide arc.
        e->turn_dir = -1;
        e->turn_until_ms = now + s_tun.turn_ms;
        e->rx_target = -(s_tun.turn_depth / 2);
        break;

    case VC_CMD_SPIRAL_R:
        e->turn_dir = 1;
        e->turn_until_ms = now + s_tun.turn_ms;
        e->rx_target = (s_tun.turn_depth / 2);
        break;

    case VC_CMD_STRAIGHT:
        e->ry_mode = 0;
        e->turn_dir = 0;
        e->turn_until_ms = 0;
        e->rx_target = 0;               // ramp back to center
        if (e->stunt_on) {
            // Short button3 pulse toggles stunt OFF on the receiver, which
            // also ends its takeoff blend early.
            e->btn3_pulse_until_ms = now + BTN3_PULSE_MS;
            if (e->tk_phase == 2) e->tk_phase = 0;
        }
        break;

    case VC_CMD_CLIMB:
        e->ry_mode = +1;
        break;

    case VC_CMD_DIVE:
        e->ry_mode = -1;
        break;

    case VC_CMD_LAND:
        // Descent mode: dive-glide until the pilot confirms ground contact
        // with DISARM (or a low-battery auto-land rule you add later).
        e->ry_mode = -1;
        e->turn_dir = 0;
        e->turn_until_ms = 0;
        e->rx_target = 0;
        break;

    case VC_CMD_LIGHT:
        e->light_on = !e->light_on;
        break;

    default:
        break;
    }
}

static void apply_command(vc_cmd_t cmd, int slot)
{
    uint32_t now = vc_now_ms();

    if (slot == VC_TARGET_ALL) {
        for (int i = 0; i < VC_ENGINE_MAX; i++) {
            if (!s_eng[i].attached) continue;
            /* A bare command only reaches ARMED slots: a mixed formation
             * (one landed and disarmed) must not re-arm the landed one. */
            if (needs_armed(cmd) && !s_eng[i].armed) continue;
            apply_to(&s_eng[i], cmd, now);
        }
        /* A global STOP must also reach a receiver whose beacon is lost:
         * ask the link layer for a broadcast disarm burst. */
        if (cmd == VC_CMD_DISARM) s_disarm_burst_until_ms = now + DISARM_BURST_MS;
    } else if (slot_ok(slot) && s_eng[slot].attached) {
        apply_to(&s_eng[slot], cmd, now);
    }
}

static void tick_engine(engine_state_t *e, vc_stick_state_t *st, uint32_t now)
{
    // 1. Advance the takeoff sequence
    if (e->tk_phase == 1 && (int32_t)(now - e->tk_until_ms) >= 0) {
        // Pulse complete: the receiver launched (strong climb) and blends
        // into cruise by itself over 3 s with stunt ON. Mirror that window
        // so "直飞" can cut it short with a button3 press.
        e->tk_phase = 2;
        e->tk_until_ms = now + TK_BLEND_MS;
        e->stunt_on = true;
    } else if (e->tk_phase == 2 && (int32_t)(now - e->tk_until_ms) >= 0) {
        // Blend over: the receiver is in normal flight, stunt OFF by itself.
        e->tk_phase = 0;
        e->stunt_on = false;
    }

    // 2. Expiry of the standalone stunt-toggle pulse
    if (e->btn3_pulse_until_ms != 0 && (int32_t)(now - e->btn3_pulse_until_ms) >= 0) {
        e->btn3_pulse_until_ms = 0;
        e->stunt_on = false;   // mirror the receiver toggle result
    }

    // 3. Expiry of a turn pulse -> ease the stick back to center
    if (e->turn_until_ms != 0 && (int32_t)(now - e->turn_until_ms) >= 0) {
        e->turn_dir = 0;
        e->turn_until_ms = 0;
        e->rx_target = 0;
    }

    // 4. Ramp the turn axis towards its target (递进递出): the stick
    // moves at a limited rate, so a turn eases in, holds, and eases out.
    // A direction change passes through center instead of snapping.
    {
        uint32_t dt = now - e->last_tick_ms;
        e->last_tick_ms = now;
        if (dt > 100) dt = 100;           // ignore long stalls (e.g. after a flash write)
        if (s_tun.ramp_ms > 0) {
            float step = (float)s_tun.turn_depth / (float)s_tun.ramp_ms * (float)dt;
            float diff = (float)e->rx_target - e->rx_offset;
            if (diff > step) diff = step;
            else if (diff < -step) diff = -step;
            e->rx_offset += diff;
        } else {
            e->rx_offset = (float)e->rx_target;
        }
    }

    // 5. Render virtual sticks
    st->button5 = e->armed;
    st->button6 = e->light_on;
    st->button1 = (e->tk_phase == 1);             // instant takeoff command
    st->button3 = (e->btn3_pulse_until_ms != 0);  // stunt toggle press

    // The turn axis always follows the ramped offset (it may still be
    // easing out after the pulse expired).
    st->rx = RX_CENTER + (int)lroundf(e->rx_offset);
    if (st->rx < 100)   st->rx = 100;
    if (st->rx > 3999)  st->rx = 3999;

    switch (e->ry_mode) {
    case +1: st->ry = s_tun.climb_ry; break;
    case -1: st->ry = s_tun.dive_ry;  break;
    default: st->ry = RY_CENTER;      break;
    }
}

void vc_engine_tick(void)
{
    // Consume queued commands
    while (s_cmd_tail != s_cmd_head) {
        portENTER_CRITICAL(&s_cmd_mux);
        queued_cmd_t q = s_cmd_queue[s_cmd_tail];
        s_cmd_tail = (s_cmd_tail + 1) % CMD_QUEUE_LEN;
        portEXIT_CRITICAL(&s_cmd_mux);
        apply_command(q.cmd, q.slot);
    }

    uint32_t now = vc_now_ms();

    /* Arm-relock safety: K1 armed a slot but nothing took off within
     * ARM_RELOCK_MS -> relock it. A takeoff (or its blend window) keeps the
     * slot armed; so does flight reported by the butterfly, whatever armed
     * it. The 250 ms poll granularity is fine for a 60 s timer. */
    for (int i = 0; i < VC_ENGINE_MAX; i++) {
        engine_state_t *e = &s_eng[i];
        if (!e->attached || !e->armed) continue;
        if (e->tk_phase != 0) { e->armed_at_ms = now; continue; }
        if (s_sticks[i].button5 != e->armed) continue;   // engine mirror lags
        vc_bfly_info_t bf;
        bool flying = vc_link_bfly_slot(i, &bf) && (bf.flags & 0x02);
        if (flying) { e->armed_at_ms = now; continue; }
        if (e->armed_at_ms != 0 && (uint32_t)(now - e->armed_at_ms) > ARM_RELOCK_MS) {
            apply_to(e, VC_CMD_DISARM, now);
            ESP_LOGW(TAG, "Slot %d armed for %u s without takeoff: relocked",
                     i, (unsigned)(ARM_RELOCK_MS / 1000));
        }
    }

    for (int i = 0; i < VC_ENGINE_MAX; i++) {
        if (s_eng[i].attached) tick_engine(&s_eng[i], &s_sticks[i], now);
    }
}

const vc_stick_state_t *vc_engine_state(int slot)
{
    return &s_sticks[slot_ok(slot) ? slot : 0];
}

bool vc_engine_any_armed(void)
{
    for (int i = 0; i < VC_ENGINE_MAX; i++) {
        if (s_eng[i].attached && s_eng[i].armed) return true;
    }
    return false;
}

void vc_engine_arm_all(void)
{
    uint32_t now = vc_now_ms();
    for (int i = 0; i < VC_ENGINE_MAX; i++) {
        if (s_eng[i].attached) {
            s_eng[i].armed = true;
            s_eng[i].armed_at_ms = now;
        }
    }
}

bool vc_engine_taking_off(int slot)
{
    if (!slot_ok(slot) || !s_eng[slot].attached) return false;
    return s_eng[slot].tk_phase != 0;
}

bool vc_engine_disarm_burst(void)
{
    return (int32_t)(s_disarm_burst_until_ms - vc_now_ms()) > 0;
}

int vc_engine_last_target(void)
{
    return s_last_target;
}

const vc_tuning_t *vc_engine_tuning(void)
{
    return &s_tun;
}

const char *vc_cmd_name(vc_cmd_t cmd)
{
    switch (cmd) {
    case VC_CMD_ARM:     return "arm";
    case VC_CMD_DISARM:  return "disarm";
    case VC_CMD_TAKEOFF: return "takeoff";
    case VC_CMD_LEFT:    return "left";
    case VC_CMD_RIGHT:   return "right";
    case VC_CMD_SPIRAL_L:return "spirall";
    case VC_CMD_SPIRAL_R:return "spiralr";
    case VC_CMD_STRAIGHT:return "straight";
    case VC_CMD_CLIMB:   return "climb";
    case VC_CMD_DIVE:    return "dive";
    case VC_CMD_LAND:    return "land";
    case VC_CMD_LIGHT:   return "light";
    default:             return "?";
    }
}

void vc_engine_print_status(void)
{
    int n = 0;
    for (int i = 0; i < VC_ENGINE_MAX; i++) {
        const engine_state_t *e = &s_eng[i];
        if (!e->attached) continue;
        n++;
        const char *ry = (e->ry_mode > 0) ? "CLIMB" :
                         (e->ry_mode < 0) ? "DIVE"  : "neutral";
        ESP_LOGI(TAG,
            "slot %d: %s | stunt=%d | ry=%s | turn=%s | rx_off=%.0f | tk_phase=%d | light=%d",
            i,
            e->armed ? "ARMED" : "DISARMED",
            e->stunt_on,
            ry,
            (e->turn_dir < 0) ? "LEFT" : (e->turn_dir > 0) ? "RIGHT" : "none",
            e->rx_offset,
            e->tk_phase,
            e->light_on);
    }
    ESP_LOGI(TAG, "status: %d slot(s) online", n);
}
