/**
 * Butterfly voice controller — phase-1 skeleton (no voice yet).
 *
 * Input sources wired in this skeleton:
 *   1. Serial console (115200): text commands, same command set the voice
 *      recognizer will emit in phase 2 — type "help" for the list.
 *   2. K0 = BOOT button (GPIO0 on most ESP32-S3 dev boards): EMERGENCY DISARM
 *      on a short press; hold 3 s = numbered pairing mode.
 *      Keep this button working after you add voice — it is the physical
 *      safety net for misrecognition.
 *
 * Phase 2 (voice): start from an esp-skainet example project, copy these
 * files in, and call exec_cmd(VC_CMD_*) from the recognition
 * callback. See kit docs/development_flow.md, phase 3.
 */

#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/gpio.h"
#include "driver/i2c.h"
#include "esp_log.h"

#include "esp_now_link.h"
#include "command_engine.h"
#include "ui.h"
#include "voice.h"
#include "bsp_xl9555.h"

static const char *TAG = "VCTRL_MAIN";

/* Route every command through here so the on-board screen mirrors what
 * the controller accepted. The voice callback uses it too. `slot` is
 * VC_TARGET_ALL (every butterfly) or one butterfly slot. */
static bool exec_cmd(vc_cmd_t cmd, int slot)
{
    bool ok = vc_engine_execute(cmd, slot);
    if (ok) ui_show_cmd(cmd, slot);
    return ok;
}

/* K0 = BOOT button, GPIO0 on most S3 dev boards: emergency stop +
 * change if your board differs. */
#define PIN_ESTOP GPIO_NUM_0

/* Selected target awaiting a fresh K2 press. */
static volatile int s_pair_sel = -1;
static void pair_select_enter(int number);

/* ---------------- Console task ---------------- */

static void print_help(void)
{
    printf("\n=== Butterfly voice controller (serial test mode) ===\n");
    printf("Commands (same set your voice recognizer emits). A bare command\n");
    printf("goes to every butterfly; prefix a number to address one:\n");
    printf("  takeoff | 1 takeoff | 2 left | 3 spirall ...\n");
    printf("  arm        - unlock (butterfly stays still, wings stopped)\n");
    printf("  disarm     - stop / lock ALL (also: short K0 press, or K1 again)\n");
    printf("  takeoff    - one-key takeoff, then settle into cruise\n");
    printf("  left/right - turn pulse (auto return to straight)\n");
    printf("  spirall/spiralr - turn pulse at half depth (wide arc)\n");
    printf("  straight   - neutral sticks + exit stunt\n");
    printf("  climb/dive - latch climb / descent mode\n");
    printf("  land       - descent mode (finalize near ground: disarm)\n");
    printf("  light      - toggle LED\n");
    printf("  pair/pairs - select swarm pairing, then press K2 to confirm\n");
    printf("  pairn <n>  - select butterfly number n, then press K2 to confirm\n");
    printf("  unassign <n> - forget the stored number n\n");
    printf("  assign <n> <slot> - number an ONLINE butterfly now (no power cycle)\n");
    printf("  status     - engine state of every butterfly\n");
    printf("  bfly       - butterflies heard (slot, number, name, MAC, voltage)\n");
    printf("  scan       - 15 s live GPIO/XL9555 scan (find a button's pin)\n");
    printf("  i2cscan    - probe the I2C bus for attached devices\n");
    printf("  say        - speak a test clip through the speaker\n");
    printf("  rxtest     - I2S mic path self-test (tone + RX readout)\n");
    printf("  voice      - hold K2 and talk (push-to-talk, phase 3)\n");
    printf("  set <k> <v> - tune: turn_ms turn_depth ramp_ms climb_ry dive_ry\n");
    printf("  help\n\n");
}

static void console_task(void *arg)
{
    char line[64];
    bool prompt_shown = false;
    print_help();
    while (1) {
        /* fgets() returns NULL immediately on this platform when no input
         * line is pending, so only re-print the prompt after a consumed
         * line — otherwise it spams the monitor every 100 ms. */
        if (!prompt_shown) {
            printf("> ");
            fflush(stdout);
            prompt_shown = true;
        }
        if (fgets(line, sizeof(line), stdin) == NULL) {
            vTaskDelay(pdMS_TO_TICKS(100));
            continue;
        }
        prompt_shown = false;
        // Strip trailing newline
        line[strcspn(line, "\r\n")] = '\0';
        // Strip a leading prompt: users naturally retype the printed
        // "> " together with the command (the docs show it that way).
        char *cmd = line;
        while (*cmd == ' ' || *cmd == '\t' || *cmd == '>') cmd++;
        if (*cmd == '\0') continue;
        for (char *p = cmd; *p; p++) {          // case-insensitive
            if (*p >= 'A' && *p <= 'Z') *p += 'a' - 'A';
        }

        /* Optional butterfly number prefix: "2 takeoff" = 二号起飞. */
        int slot = VC_TARGET_ALL;
        if (cmd[0] >= '1' && cmd[0] <= '9' && cmd[1] == ' ') {
            int number = cmd[0] - '0';
            slot = vc_link_slot_for_number(number);
            if (slot < 0) {
                printf("%d号 not connected (see bfly)\n", number);
                continue;
            }
            cmd += 2;
        }

        if (strcmp(cmd, "help") == 0)             print_help();
        else if (strcmp(cmd, "arm") == 0)        exec_cmd(VC_CMD_ARM, slot);
        else if (strcmp(cmd, "disarm") == 0)     exec_cmd(VC_CMD_DISARM, slot);
        else if (strcmp(cmd, "takeoff") == 0)    exec_cmd(VC_CMD_TAKEOFF, slot);
        else if (strcmp(cmd, "left") == 0)       exec_cmd(VC_CMD_LEFT, slot);
        else if (strcmp(cmd, "right") == 0)      exec_cmd(VC_CMD_RIGHT, slot);
        else if (strcmp(cmd, "spirall") == 0)    exec_cmd(VC_CMD_SPIRAL_L, slot);
        else if (strcmp(cmd, "spiralr") == 0)    exec_cmd(VC_CMD_SPIRAL_R, slot);
        else if (strcmp(cmd, "straight") == 0)   exec_cmd(VC_CMD_STRAIGHT, slot);
        else if (strcmp(cmd, "climb") == 0)      exec_cmd(VC_CMD_CLIMB, slot);
        else if (strcmp(cmd, "dive") == 0)       exec_cmd(VC_CMD_DIVE, slot);
        else if (strcmp(cmd, "land") == 0)       exec_cmd(VC_CMD_LAND, slot);
        else if (strcmp(cmd, "light") == 0)      exec_cmd(VC_CMD_LIGHT, slot);
        else if (strcmp(cmd, "pair") == 0 || strcmp(cmd, "pairs") == 0) {
            pair_select_enter(VC_ASSIGN_SWARM);
        }
        else if (strncmp(cmd, "pairn ", 6) == 0) {
            int number;
            char extra;
            if (sscanf(cmd + 6, "%d %c", &number, &extra) == 1 &&
                number >= 1 && number <= VC_BFLY_NUMBERED) {
                pair_select_enter(number);
            } else {
                printf("usage: pairn <number 1..%d>\n", VC_BFLY_NUMBERED);
            }
        }
        else if (strncmp(cmd, "unassign ", 9) == 0) {
            vc_link_unassign_number(atoi(cmd + 9));
        }
        else if (strncmp(cmd, "assign ", 7) == 0) {
            int number = 0, slot = -1;
            if (sscanf(cmd + 7, "%d %d", &number, &slot) == 2 &&
                vc_link_assign_slot(number, slot)) {
                printf("slot %d -> number %d\n", slot, number);
            } else {
                printf("usage: assign <unused non-default number up to %d> <unnumbered online slot>\n",
                       VC_BFLY_NUMBERED);
            }
        }
        else if (strcmp(cmd, "status") == 0) {
            int active = vc_link_assign_active();
            int selected = s_pair_sel;
            printf("Pairing: %s\n", active >= 0 ? "active" :
                   selected >= 0 ? "awaiting K2 confirmation" : "off");
            vc_engine_print_status();
        }
        else if (strcmp(cmd, "bfly") == 0) {
            /* Numbered slots first, then admitted swarm members. */
            for (int i = 0; i < VC_BFLY_MAX; i++) {
                vc_bfly_info_t bf;
                bool on = vc_link_bfly_slot(i, &bf);
                if (i >= VC_BFLY_NUMBERED && !on) continue;
                if (!on) {
                    printf("  slot %d (%d号): not connected\n", i, i + 1);
                    continue;
                }
                printf("  slot %d: %s%d %s %02X:%02X:%02X:%02X:%02X:%02X %u.%02uV %s%s\n",
                       i, bf.number > 0 ? "" : "name=", bf.number > 0 ? bf.number : 0,
                       bf.name[0] ? bf.name : "-",
                       bf.mac[0], bf.mac[1], bf.mac[2], bf.mac[3], bf.mac[4], bf.mac[5],
                       bf.vbat_cV / 100, bf.vbat_cV % 100,
                       (bf.flags & 0x02) ? "flying" : (bf.flags & 0x01) ? "armed" : "idle",
                       on ? "" : " (stale)");
            }
            for (int n = 1; n <= VC_BFLY_NUMBERED; n++) {
                uint8_t mac[6];
                if (vc_link_number_mac(n, mac)) {
                    printf("  map  %d -> %02X:%02X:%02X:%02X:%02X:%02X\n",
                           n, mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
                } else {
                    printf("  map  %d -> (none)\n", n);
                }
            }
        }
        else if (strcmp(cmd, "say") == 0)        voice_play(VOICE_CLIP_QIFEI);
        else if (strcmp(cmd, "rxtest") == 0)     voice_rxtest();
        /* Single-char aliases: the monitor sometimes delivers slow typing
         * one character per line, which breaks multi-letter commands. */
        else if (strcmp(cmd, "s") == 0)          voice_play(VOICE_CLIP_QIFEI);
        else if (strcmp(cmd, "r") == 0)          voice_rxtest();
        else if (strcmp(cmd, "p") == 0)          voice_ptt_once(14000);
        else if (strcmp(cmd, "m") == 0)          voice_micstat();
        else if (strcmp(cmd, "w") == 0)          voice_record_once();
        else if (strcmp(cmd, "q") == 0)          voice_replay();
        else if (strcmp(cmd, "e") == 0)          voice_clip_replay();
        else if (strcmp(cmd, "v") == 0)          voice_codec_dump();
        else if (strcmp(cmd, "x") == 0) {        // toggle ESP-NOW TX (noise test)
            static bool tx_paused = false;
            tx_paused = !tx_paused;
            vc_link_set_tx_pause(tx_paused);
        }
        else if (strcmp(cmd, "scan") == 0) {            /* Live input scan: prints every candidate button pin so a
             * press reveals where an unlabeled key is actually wired. */
            printf("\n--- input scan (15 s): press the button now ---\n");
            printf("    IO0=K0?  IO5/IO6=manual's KEY0/KEY1?  XL9555=K1/K2...\n");
            for (int i = 0; i < 75; i++) {
                uint16_t xl = 0;
                for (int p = 0; p < 16; p++) xl |= (xl9555_pin_read(p) & 1) << p;
                printf("IO0=%d IO5=%d IO6=%d  XL9555=%04X\n",
                       gpio_get_level(GPIO_NUM_0), gpio_get_level(GPIO_NUM_5),
                       gpio_get_level(GPIO_NUM_6), xl);
                fflush(stdout);
                vTaskDelay(pdMS_TO_TICKS(200));
            }
            printf("--- scan done ---\n");
        }
        else if (strcmp(cmd, "i2cscan") == 0) {
            /* Probe the shared I2C bus for ACKing devices — tells us
             * whether the ES8311 codec (0x18) exists on this board. */
            printf("\n--- I2C bus scan ---\n");
            int found = 0;
            for (int a = 1; a < 0x78; a++) {
                uint8_t v;
                if (i2c_master_read_from_device(ui_i2c_port(), a, &v, 1,
                                                pdMS_TO_TICKS(20)) == ESP_OK) {
                    const char *name = "";
                    if (a == 0x18)      name = "  <- ES8311 codec";
                    else if (a == 0x20) name = "  <- XL9555 expander";
                    else if (a == 0x1E) name = "  <- AP3216C";
                    else if (a == 0x50) name = "  <- 24C02 EEPROM";
                    else if (a == 0x6A || a == 0x6B) name = "  <- QMI8658";
                    printf("  0x%02X ACK%s\n", a, name);
                    found++;
                }
            }
            printf("done, %d device(s). (ES8311 missing = V1.0 audio layout)\n", found);
        }
        else if (strncmp(cmd, "set ", 4) == 0) {
            char key[32];
            int32_t val = 0;
            if (sscanf(cmd + 4, "%31s %ld", key, (long *)&val) == 2) {
                vc_tuning_t *t = (vc_tuning_t *)vc_engine_tuning();
                if      (strcmp(key, "turn_ms") == 0)    t->turn_ms = val;
                else if (strcmp(key, "turn_depth") == 0) t->turn_depth = val;
                else if (strcmp(key, "ramp_ms") == 0)    t->ramp_ms = val;
                else if (strcmp(key, "climb_ry") == 0)   t->climb_ry = val;
                else if (strcmp(key, "dive_ry") == 0)    t->dive_ry = val;
                else printf("unknown key: %s\n", key);
                vc_engine_print_status();
            } else {
                printf("usage: set <turn_ms|turn_depth|ramp_ms|climb_ry|dive_ry> <value>\n");
            }
        }
        else printf("unknown command: %s (try help)\n", cmd);
    }
}

/* ---------------- Physical buttons ----------------
 * Button labels (fixed convention):
 *   K0 = BOOT button, IO0      : short press = emergency disarm of every
 *                                butterfly; hold >= 3 s = numbered pairing
 *                                mode (see estop_task).
 *   K1 = XL9555 P04            : ARM / DISARM toggle (arming must be
 *                                physical — safety rule 1); in the pairing
 *                                mode it cycles the target (1/2/3/swarm).
 *   K2 = XL9555 P03            : push-to-talk, any press (a recognized command
 *                                closes the window by itself). In the pairing
 *                                select mode it starts the window instead.
 * K1/K2 sit on the XL9555 expander (active LOW) — NOT on IO5/IO6 as the
 * hardware manual claims. The UI layer already owns the XL9555, so this
 * task polls through it.
 *
 * NOTE: if the panel/XL9555 failed to init, buttons_scan just reads 1s
 * (buttons idle) and the task idles — the controller still runs. */

static void pair_select_enter(int number)
{
    if (vc_link_assign_active() >= 0) {
        ESP_LOGW(TAG, "Pairing window already open");
        return;
    }
    s_pair_sel = number;
    ui_pair_select(number);
    ESP_LOGW(TAG, "Pairing pending (target %d): K2 = confirm, K1 = change, K0 = cancel", number);
}

static void pair_select_exit(void)
{
    s_pair_sel = -1;
    ui_pair_select(-1);
}
static void buttons_task(void *arg)
{
    /* K1: ARM only (arming must be physical — safety rule 1); in the pairing
     * select mode it cycles the target instead.
     * K2: push-to-talk, any press. A press opens the listening window
     * immediately; a recognized command closes it by itself (handle_detected),
     * and releasing closes it too (short taps included — the grace window in
     * ptt_close_task gives MultiNet its trailing silence).
     * Only a fresh K2 press in pairing select mode opens a window.
     * Both keys are debounced (40 ms). */
    bool k1_st = true, k2_st = true;      // debounced levels, idle HIGH
    uint32_t k1_chg = 0, k2_chg = 0;      // debounce timers
    bool k2_talk = false;
    int k2_pair_target = -1;

    while (1) {
        bool k1 = xl9555_pin_read(XL9555_PIN_KEY0);   // K1 = P04, low = pressed
        bool k2 = xl9555_pin_read(XL9555_PIN_KEY1);   // K2 = P03
        uint32_t now = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);

        /* K1: fire on debounced press edge. In the numbered-pairing select
         * mode it cycles the number instead of toggling ARM. */
        if (k1 != k1_st) {
            if (k1_chg == 0) {
                k1_chg = now;
            } else if (now - k1_chg >= 40) {
                if (!k1) {
                    if (s_pair_sel >= 0) {
                        /* Cycle the pairing target: 1, 2, 3, swarm. */
                        s_pair_sel = (s_pair_sel + 1) % (VC_BFLY_NUMBERED + 1);
                        ui_pair_select(s_pair_sel);
                        ESP_LOGW(TAG, "K1: pair target %s", s_pair_sel == VC_ASSIGN_SWARM ? "swarm" : "number");
                    } else {
                        /* K1 ARMS every butterfly. Deliberately one-way:
                         * disarming mid-flight from K1 would stop a flying
                         * butterfly the pilot only wanted to re-arm a landed
                         * one next to — K0 (and "停止") own disarming. */
                        ESP_LOGW(TAG, "K1: ARM all");
                        vc_engine_arm_all();
                    }
                }
                k1_st = k1;
                k1_chg = 0;
            }
        } else {
            k1_chg = 0;
        }

        /* K2: debounced edges drive the two roles.
         * Outside the pairing select mode every press is push-to-talk (a
         * recognized command closes the window by itself, release closes it
         * too). Inside the select mode K2 is purely the CONFIRM key that
         * starts the pairing window — no listening window at all. */
        if (k2 != k2_st) {
            if (k2_chg == 0) {
                k2_chg = now;
                if (!k2) k2_pair_target = s_pair_sel;
            } else if (now - k2_chg >= 40) {
                if (!k2) {
                    k2_talk = k2_pair_target < 0 && s_pair_sel < 0;
                    if (k2_talk) {
                        voice_ptt_start();
                    } else if (k2_pair_target >= 0 && k2_pair_target == s_pair_sel &&
                               vc_link_assign_start(k2_pair_target)) {
                        pair_select_exit();
                        ESP_LOGW(TAG, "K2: pairing confirmed (target %d)", k2_pair_target);
                    }
                } else if (k2_talk) {
                    voice_ptt_stop();
                }
                k2_st = k2;
                k2_chg = 0;
            }
        } else {
            k2_chg = 0;
        }

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

static void estop_task(void *arg)
{
    /* K0 (BOOT button). Short press: EMERGENCY DISARM of every butterfly,
     * fired immediately on the debounced press. Hold >= 3 s: open the
     * numbered-pairing mode — the emergency stop already fired at the
     * press, so everything is disarmed while pairing. A short K0 press
     * while the mode (or its window) is active leaves it; the hold that
     * opened the mode does not count as that press. */
    bool stable = false;
    uint32_t change_ms = 0;
    uint32_t press_ms = 0;
    bool entered = false;

    while (1) {
        bool raw = (gpio_get_level(PIN_ESTOP) == 0);   // active low
        uint32_t now = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);

        if (raw != stable) {
            if (change_ms == 0) {
                change_ms = now;               // start timing the new level
            } else if ((now - change_ms) >= 50) {
                if (raw) {                     // accepted as pressed
                    press_ms = now;
                    entered = false;
                    if (s_pair_sel >= 0 || vc_link_assign_active() >= 0) {
                        vc_link_assign_cancel();
                        pair_select_exit();
                        ESP_LOGW(TAG, "K0: leave numbered pairing");
                    } else {
                        ESP_LOGW(TAG, "!!! EMERGENCY DISARM (K0) !!!");
                        exec_cmd(VC_CMD_DISARM, VC_TARGET_ALL);
                    }
                }
                stable = raw;
                change_ms = 0;
            }
        } else {
            change_ms = 0;
        }

        if (stable && !entered && s_pair_sel < 0 && vc_link_assign_active() < 0 &&
            (now - press_ms) >= 3000) {
            entered = true;
            pair_select_enter(1);
        }

        vTaskDelay(pdMS_TO_TICKS(10));
    }
}

/* ---------------- App main ---------------- */

void app_main(void)
{
    ESP_LOGI(TAG, "=== Butterfly voice controller skeleton ===");

    // Emergency-stop button input (pull-up, active low).
    // IO5/IO6 configured too: the manual claims user keys there — they
    // float safely with pull-ups and feed the "scan" diagnostic.
    gpio_config_t io = {
        .pin_bit_mask = (1ULL << PIN_ESTOP) | (1ULL << 5) | (1ULL << 6),
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    ESP_ERROR_CHECK(gpio_config(&io));

    // Command engine: per-slot state + the macro tuning defaults (turn depth,
    // ramp, climb/dive ry). Must run before any task that can touch the
    // engine — without it the tuning struct stays all-zero and turns never
    // move the stick, while CLIMB and DIVE both send ry=0 (full dive).
    vc_engine_init();

    // On-board status screen. Non-fatal: without the panel the controller
    // still runs headless (link + console + estop all work).
    if (ui_init() != ESP_OK) {
        ESP_LOGW(TAG, "UI unavailable, running headless");
    }

    // Wi-Fi + ESP-NOW + 50 Hz sender task
    ESP_ERROR_CHECK(vc_link_init());
    xTaskCreate(vc_link_send_task, "send_task", 4096, NULL, 5, NULL);

    // Serial console (phase-1 stand-in for the voice recognizer)
    xTaskCreate(console_task, "console_task", 4096, NULL, 4, NULL);

    // Physical safety net (4 KB stack: ESP_LOG formatting from a task
    // eats stack; 2 KB overflowed and reset the chip on button press)
    xTaskCreate(estop_task, "estop_task", 4096, NULL, 6, NULL);

    // K1/K2 on the XL9555 expander (arm toggle / pairing / PTT)
    if (ui_buttons_available()) {
        xTaskCreate(buttons_task, "buttons_task", 4096, NULL, 6, NULL);
    } else {
        ESP_LOGW(TAG, "K1/K2 unavailable (expander init failed)");
    }

    // Voice recognition (needs the I2C bus + XL9555 owned by the UI)
    if (ui_init_ok()) {
        if (voice_init(ui_i2c_port()) != ESP_OK) {
            ESP_LOGW(TAG, "voice unavailable; K2 hold will do nothing");
        }
    }

    ESP_LOGI(TAG, "Ready. Controller must be powered BEFORE the butterfly.");
    ESP_LOGI(TAG, "Default butterflies 1 and 2 pair automatically; other butterflies require K2.");
}
