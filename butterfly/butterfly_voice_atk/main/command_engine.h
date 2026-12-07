#ifndef VC_COMMAND_ENGINE_H
#define VC_COMMAND_ENGINE_H

#include <stdbool.h>
#include <stdint.h>

/**
 * Voice command engine.
 *
 * Voice input (ESP-SR) or serial console input maps to one vc_cmd_t plus a
 * target: VC_TARGET_ALL (a bare command such as "起飞": every butterfly) or
 * a butterfly slot index (a numbered command such as "一号起飞"). Every slot
 * carries its own engine state, so one butterfly can climb while another
 * turns; the link sender task feeds each online butterfly its own slot's
 * sticks (unicast, round-robin) and a bare command is applied to all slots.
 *
 * Design principle: every command is a self-terminating macro (timed pulse
 * or latched mode) so the butterfly never depends on continuous speech.
 *
 * SAFETY: arming is physical only. TAKEOFF refuses on a disarmed slot
 * (press K1 first); the pilot-visible exception list — DISARM, LIGHT and
 * STRAIGHT — is harmless on the ground. K1 arms everything, and if
 * nothing takes off within ARM_RELOCK_MS everything relocks itself.
 *
 * SAFETY: arming is physical only. TAKEOFF refuses on a disarmed slot
 * (press K1 first); the pilot-visible exception list — DISARM, LIGHT and
 * STRAIGHT — is harmless on the ground. K1 arms everything, and if
 * nothing takes off within ARM_RELOCK_MS everything relocks itself.
 * If command input dies, sticks simply stay at their last macro state and
 * the butterfly's own failsafe covers a full link loss.
 */

/* One engine per butterfly slot; the link layer uses the same indices.
 * 0..2 are the numbered butterflies (individually addressable), the rest
 * are the swarm (only reachable by bare commands). */
#define VC_ENGINE_MAX   9
/* Target of a bare command: apply it to every attached slot. */
#define VC_TARGET_ALL  (-1)

typedef enum {
    VC_CMD_NONE = 0,
    VC_CMD_ARM,       // 解锁      -> button5 = true (latched)
    VC_CMD_DISARM,    // 停止/上锁 -> button5 = false, everything reset
    VC_CMD_TAKEOFF,   // 起飞      -> button1 pulse (instant strong climb); the butterfly
                      //             blends into cruise over 3 s by itself
    VC_CMD_LEFT,      // 左转      -> rx below center for turn_ms, auto return
    VC_CMD_RIGHT,     // 右转      -> rx above center for turn_ms, auto return
    VC_CMD_SPIRAL_L,  // 左盘旋    -> like LEFT but at 50% of the turn depth
    VC_CMD_SPIRAL_R,  // 右盘旋    -> like RIGHT but at 50% of the turn depth
    VC_CMD_STRAIGHT,  // 直飞      -> sticks neutral + exit stunt if active
    VC_CMD_CLIMB,     // 拉高      -> ry latched high (climb) until changed
    VC_CMD_DIVE,      // 降低      -> ry latched low (dive) until changed
    VC_CMD_LAND,      // 降落      -> enter descent mode (dive-glide); finalize
                      //             near the ground with DISARM
    VC_CMD_LIGHT,     // 开灯/关灯 -> toggle button6 level
} vc_cmd_t;

/**
 * Virtual stick state consumed by the link sender task.
 * Axis semantics on the butterfly side (deadzone +/-200 around center):
 *   rx: 0..4095, 2048 center. LOW  = turn left,  HIGH = turn right.
 *   ry: 0..4095, 2048 center. HIGH = climb,      LOW = dive.
 *   button1: pulse while armed = instant takeoff + stunt ON (the butterfly
 *            acts on the rising edge). Never sent by the stock C3 remote.
 *   button3: short press after takeoff = toggle stunt.
 *   button5: arm level (true = armed).
 *   button6: LED level (true = on).
 *   discovery: presence-only frame (sent as switch1 = 1): receivers that
 *            advertise the cap ignore its sticks and arm bit.
 */
typedef struct {
    int  rx;
    int  ry;
    bool button1;
    bool button3;
    bool button5;
    bool button6;
    bool discovery;
} vc_stick_state_t;

void vc_engine_init(void);

/**
 * Queue a command for `slot` (VC_TARGET_ALL or 0..VC_ENGINE_MAX-1).
 * Returns false when the slot's butterfly is not online. Safe to call
 * from any task (console / voice recognition callback).
 */
bool vc_engine_execute(vc_cmd_t cmd, int slot);

/**
 * Butterfly of `slot` is online: create its engine (mirroring the armed
 * flag the butterfly reports, so a beacon dropout never disarms a flyer).
 * No-op while it stays online.
 */
void vc_engine_attach(int slot, bool armed);

/** Butterfly of `slot` went offline: further commands for it are refused. */
void vc_engine_detach(int slot);

/**
 * Advance macro timings. Must be called once per control cycle
 * (the link sender task calls it every 20 ms).
 */
void vc_engine_tick(void);

/** Snapshot of `slot`'s virtual stick state. */
const vc_stick_state_t *vc_engine_state(int slot);

/** True while at least one attached slot is armed (K1 toggles on this). */
bool vc_engine_any_armed(void);

// Arm every attached slot (K1). Nothing else may arm.
void vc_engine_arm_all(void);

// True when the last executed TAKEOFF on `slot` is still running (or in
// its blend window) — keeps the arm-relock timer at bay.
bool vc_engine_taking_off(int slot);

// Arm every attached slot (K1). Nothing else may arm.
void vc_engine_arm_all(void);

// True when the last executed TAKEOFF on `slot` is still running (or in
// its blend window) — keeps the arm-relock timer at bay.
bool vc_engine_taking_off(int slot);

/**
 * True for a short while after a bare DISARM: the link layer then
 * broadcasts disarm frames so every receiver stops, even one whose
 * beacon is lost (a unicast would not reach it).
 */
bool vc_engine_disarm_burst(void);

/** Slot of the last accepted command (VC_TARGET_ALL for a bare command). */
int vc_engine_last_target(void);

/** Human-readable name for logging. */
const char *vc_cmd_name(vc_cmd_t cmd);

/**
 * Runtime-tunable macro parameters (tweak from the console with "set",
 * e.g. "set turn_ms 1200"). Values survive until reboot.
 */
typedef struct {
    int32_t turn_ms;    // duration of a turn pulse,        default 2000
    int32_t turn_depth; // rx offset from center while turning, default 1800
    int32_t ramp_ms;    // full-scale turn ramp time,        default 400
    int32_t climb_ry;   // ry value latched by CLIMB,       default 3700
    int32_t dive_ry;    // ry value latched by DIVE/LAND,   default 400
} vc_tuning_t;

const vc_tuning_t *vc_engine_tuning(void);

/** One status line per attached slot, for the console "status" command. */
void vc_engine_print_status(void);

#endif // VC_COMMAND_ENGINE_H
