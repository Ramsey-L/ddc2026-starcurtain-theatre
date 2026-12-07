#ifndef VC_UI_H
#define VC_UI_H

#include <stdbool.h>
#include "esp_err.h"
#include "command_engine.h"

/**
 * On-board status screen (ATK-DNESP32S3B 2.4" LCD).
 *
 * Brings up I2C + XL9555 + LCD and starts a dedicated UI task that owns
 * ALL panel drawing. Other tasks only push events, so the screen never
 * contends with the 50 Hz ESP-NOW sender.
 *
 * Returns ESP_FAIL (logged, non-fatal) when the panel is absent — the
 * controller keeps working headless.
 */
esp_err_t ui_init(void);

/**
 * Show a command in the big display area, tagged with the butterfly it
 * was for (VC_TARGET_ALL = every butterfly). Async and thread-safe:
 * safe from the console task, the estop task and the voice callback.
 */
void ui_show_cmd(vc_cmd_t cmd, int slot);

/**
 * A numbered command was heard but that butterfly is not connected:
 * show "N号未连接" on the status line for a few seconds.
 */
void ui_show_reject(int number);

/**
 * Show an arbitrary notice on the status line for a few seconds
 * (thread-safe; used for voice refusals like "未解锁 请先按K1").
 */
void ui_show_notice(const char *text);

/**
 * Pairing (K0 held 3 s): target 1..3 or VC_ASSIGN_SWARM (0) shows the
 * select screen ("配对 → N号" / "→ 集群", with the K1/K2/K0 hints), -1
 * leaves it. While the pairing window is open the screen follows it by
 * polling the link layer.
 */
void ui_pair_select(int target);

/**
 * I2C port shared with other users of the same bus (ES8311 codec).
 * Only valid after ui_init() succeeds.
 */
int ui_i2c_port(void);

/**
 * True when the XL9555 expander came up (K1/K2 buttons readable).
 * Create the buttons task only when this is true — reading the
 * expander before init would dereference an uninitialized mutex.
 */
bool ui_buttons_available(void);

/**
 * True when the whole UI stack (I2C bus + XL9555 + LCD) initialized.
 * Voice init needs the shared I2C bus and the XL9555 speaker enable,
 * so gate it on this.
 */
bool ui_init_ok(void);

/**
 * Show ("聆听中…") / hide the push-to-talk listening indicator.
 * Thread-safe: callable from the voice tasks.
 */
void ui_voice_listening(bool on);

#endif // VC_UI_H
