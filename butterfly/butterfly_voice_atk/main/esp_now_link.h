#ifndef VC_ESP_NOW_LINK_H
#define VC_ESP_NOW_LINK_H

#include <stdint.h>
#include <stdbool.h>
#include "esp_err.h"
#include "command_engine.h"      // vc_stick_state_t, VC_ENGINE_MAX, VC_TARGET_ALL

// Frame rate. Must keep sending continuously: the butterfly treats every
// received frame as an input heartbeat; silence longer than its failsafe
// timeout (default 2000 ms) triggers failsafe while flying.
#define VC_SEND_INTERVAL_MS 20

// Butterfly slots. 0..VC_BFLY_NUMBERED-1 are the numbered slots ("一号"..
// "三号", from the butterfly's device_name); the rest take unnumbered
// butterflies in order of arrival. Same indices as the engine slots.
#define VC_BFLY_MAX      VC_ENGINE_MAX
#define VC_BFLY_NUMBERED 3

// Initialize NVS, Wi-Fi (STA mode, locked to channel 1) and ESP-NOW
// (broadcast peer, no encryption). Call once from app_main.
esp_err_t vc_link_init(void);

// FreeRTOS task body: ticks the command engine and sends one control frame
// every VC_SEND_INTERVAL_MS — broadcast while nothing is online or during
// pairing, otherwise unicast to one online butterfly per tick (round-robin).
// Create it with xTaskCreate().
void vc_link_send_task(void *arg);

// Send statistics, updated from the ESP-NOW send callback.
uint32_t vc_link_tx_ok(void);
uint32_t vc_link_tx_fail(void);

/* ---- Butterflies (downlink beacons + unicast addressing) ----
 * The butterfly broadcasts a 40-byte butterfly_status_t once per second.
 * Only beacons of a butterfly bound to this controller are accepted.
 * A slot is "online" while its beacon was heard within the last 5 s. */
typedef struct {
    char     name[21];   // device_name of the butterfly, "" when unset
    uint8_t  mac[6];     // butterfly MAC (unicast address)
    uint16_t vbat_cV;    // battery in centivolts, 0 = unknown
    uint8_t  flags;      // bit0: armed, bit1: flying
    int8_t   number;     // 1..3 when the name is 一号/二号/三号, else 0
    uint8_t  caps;      // bit0: ignores presence-only (switch1) frames
} vc_bfly_info_t;

// Number of butterflies bound to this controller heard within the last 5 s.
int vc_link_bfly_count(void);

// True while slot `slot` is online. *out is filled whenever the slot was
// ever heard (online or not), out may be NULL.
bool vc_link_bfly_slot(int slot, vc_bfly_info_t *out);

// Slot of butterfly number `number` (1..3), -1 when none was heard yet.
int vc_link_slot_for_number(int number);

/* ---- Pairing (K0 hold, K1 selects a target, K2 confirms) ----
 * The two firmware defaults reconnect automatically. Other devices need an
 * open confirmation window.
 * Saved MAC mappings reserve numbered slots. A numbered window admits the
 * saved butterfly or assigns an unused number. A swarm window can admit
 * both saved butterflies and unnumbered butterflies. */
#define VC_ASSIGN_WINDOW_MS 30000U     // numbered: one butterfly to boot
#define VC_ASSIGN_SWARM_MS  120000U    // swarm: several butterflies to boot
#define VC_ASSIGN_SWARM     0          // target value for the swarm window

// Open a pairing window for `number` (1..VC_BFLY_NUMBERED) or for the swarm
// (VC_ASSIGN_SWARM) with its default length. Returns false if a window is
// already open.
bool vc_link_assign_start(int number);

// Target of the open window (1..3, or VC_ASSIGN_SWARM), -1 when none.
int vc_link_assign_active(void);

// Cancel the open window (if any).
void vc_link_assign_cancel(void);

// Result of the last finished NUMBERED window: the number that was
// assigned, or -1 when it was cancelled or timed out. Reading clears it.
int vc_link_assign_take_result(void);

// Forget a saved non-default mapping.
void vc_link_unassign_number(int number);

// Number an unnumbered, already admitted butterfly: the butterfly
// of `slot` becomes `number`. Returns false if the slot is offline.
bool vc_link_assign_slot(int number, int slot);

// True when `number` has a stored mapping; *mac receives the butterfly.
bool vc_link_number_mac(int number, uint8_t *mac);


// Pause/resume the frame transmission (RF-noise diagnostic).
void vc_link_set_tx_pause(bool pause);

#endif // VC_ESP_NOW_LINK_H
