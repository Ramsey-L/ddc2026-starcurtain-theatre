/**
 * ESP-NOW link layer for the butterfly voice controller.
 *
 * Mirrors the RF setup of the stock C3 joystick remote:
 *   - Wi-Fi STA mode, channel hard-locked to 1 (the butterfly locks
 *     channel 1 too; a channel mismatch = zero packets received)
 *   - ESP-NOW peer = broadcast address FF:FF:FF:FF:FF:FF, no encryption
 *   - One payload_t frame every VC_SEND_INTERVAL_MS (20 ms / 50 Hz)
 *
 * The butterfly binds to the MAC address of the sender (it stores the
 * controller's address, one per butterfly), so several butterflies can all
 * be bound to this one controller: every bound butterfly hears our
 * broadcasts. Only butterflies on this controller's list are served (see
 * "Pairing whitelist" below); the others are ignored. Commands are
 * addressed per slot — unicast frames go
 * to one butterfly's MAC, a bare command reaches every online butterfly in
 * turn (round-robin). Broadcasts stay reserved for what every receiver must
 * see: pairing, the global disarm burst, and discovery within a confirmed
 * pairing window (a booting butterfly detects ESP-NOW via JOYSTICK_DATA).
 */

#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "esp_wifi.h"
#include "esp_now.h"
#include "esp_netif.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_idf_version.h"
#include "nvs.h"

#include "esp_now_link.h"
#include "esp_now_protocol.h"
#include "command_engine.h"

static const char *TAG = "VCTRL_LINK";

static const uint8_t BROADCAST_MAC[6] = {0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF};

// Both sides (Xtensa S3 / RISC-V C3) lay this struct out identically with
// 4-byte ints, 1-byte bools and a 4-byte enum => 28 bytes total. The
// butterfly drops any frame whose length differs from sizeof(payload_t),
// so this assert catches a layout drift at compile time.
_Static_assert(sizeof(payload_t) == 28, "payload_t layout drifted");

static volatile uint32_t s_tx_ok   = 0;
static volatile uint32_t s_tx_fail = 0;
static volatile bool s_tx_pause = false;    // RF-noise diagnostic

void vc_link_set_tx_pause(bool pause)
{
    s_tx_pause = pause;
    ESP_LOGW(TAG, "TX %s", pause ? "PAUSED" : "resumed");
}

/* ---- Butterfly slots (status beacons, unicast addresses) ---- */

typedef struct {
    vc_bfly_info_t info;
    uint32_t last_ms;        // tick time of the last beacon
    uint32_t confirmation;   // window that admitted this MAC
    bool     used;           // heard at least once
    bool     peer_ok;        // unicast peer registered for info.mac
} bfly_slot_t;
static bfly_slot_t s_slot[VC_BFLY_MAX];
static portMUX_TYPE s_slot_mux = portMUX_INITIALIZER_UNLOCKED;
static bool s_bfly_logged = false;         // one-shot connect log
static uint8_t s_my_mac[6];

/* Number -> MAC map written by the numbered pairing (K0 hold). Kept in RAM
 * for the beacon callback and mirrored to NVS. Guarded by s_slot_mux once
 * the link is up. */
#define NUM_NVS_NS "bflynum"
static bool    s_num_set[VC_BFLY_NUMBERED];
static uint8_t s_num_mac[VC_BFLY_NUMBERED][6];

/* Factory pairing records, indexed by butterfly number minus one. */
static const uint8_t k_default_mac[][6] = {
    {0x44, 0xB1, 0x76, 0x53, 0x1A, 0xC0},
    {0x7C, 0x4F, 0xAD, 0xD3, 0x4F, 0xD8},
};
#define DEFAULT_BFLY_COUNT (sizeof(k_default_mac) / sizeof(k_default_mac[0]))
#define DEFAULT_PROBE_TICKS 25

static int default_number(const uint8_t *mac)
{
    for (size_t i = 0; i < DEFAULT_BFLY_COUNT; i++) {
        if (memcmp(k_default_mac[i], mac, sizeof(k_default_mac[i])) == 0) return (int)i + 1;
    }
    return 0;
}

/* The callback admits matching saved devices during the confirmed window.
 * For an unused number it queues the first eligible beacon for the send task
 * to commit as both the saved number and the admitted connection. */
static int s_assign_number = -1;
static bool s_assign_radio = false;
static uint32_t s_assign_until_ms = 0;
static uint32_t s_confirmation = 0;
static bool s_assign_found = false;
static bfly_slot_t s_assign_candidate;
static int s_assign_result = -1;        // number assigned, or -1

// The butterfly beacons every second, so a 3 s window was only 2 missed
// beacons away from dropping the link — with ordinary RF noise the screen
// flickered to "未连接" while the link was perfectly fine. 5 s tolerates
// four consecutive losses.
#define BFLY_FRESH_MS 5000   // no beacon for 5 s -> "not connected"

static uint32_t vc_now_ms(void)
{
    return (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
}

/* Caller holds s_slot_mux. */
static int number_for_mac(const uint8_t *mac)
{
    for (int n = 0; n < VC_BFLY_NUMBERED; n++) {
        if (s_num_set[n] && memcmp(s_num_mac[n], mac, 6) == 0) return n + 1;
    }
    return 0;
}

static void number_map_load(void)
{
    for (size_t n = 0; n < DEFAULT_BFLY_COUNT; n++) {
        memcpy(s_num_mac[n], k_default_mac[n], sizeof(s_num_mac[n]));
        s_num_set[n] = true;
        ESP_LOGI(TAG, "Default pairing: %u -> %02X:%02X:%02X:%02X:%02X:%02X",
                 (unsigned)n + 1, MAC2STR(k_default_mac[n]));
    }
    nvs_handle_t h;
    if (nvs_open(NUM_NVS_NS, NVS_READONLY, &h) != ESP_OK) return;
    for (int n = DEFAULT_BFLY_COUNT; n < VC_BFLY_NUMBERED; n++) {
        char key[8];
        snprintf(key, sizeof(key), "num%d", n + 1);
        uint8_t mac[6];
        size_t len = sizeof(mac);
        if (nvs_get_blob(h, key, mac, &len) == ESP_OK && len == sizeof(mac) &&
            default_number(mac) == 0) {
            memcpy(s_num_mac[n], mac, 6);
            s_num_set[n] = true;
            ESP_LOGI(TAG, "Number map: %d号 -> %02X:%02X:%02X:%02X:%02X:%02X",
                     n + 1, MAC2STR(mac));
        }
    }
    nvs_close(h);
}

/* Send-task context only. */
static void number_map_store(int number, bfly_slot_t candidate)
{
    int n = number - 1;
    const uint8_t *mac = candidate.info.mac;
    vc_engine_detach(n);
    portENTER_CRITICAL(&s_slot_mux);
    memcpy(s_num_mac[n], mac, 6);
    s_num_set[n] = true;
    for (int i = 0; i < VC_BFLY_MAX; i++) {
        if (i == n || (s_slot[i].used && memcmp(s_slot[i].info.mac, mac, 6) == 0)) {
            s_slot[i].used = false;
        }
    }
    candidate.info.number = (int8_t)number;
    candidate.peer_ok = false;
    s_slot[n] = candidate;
    portEXIT_CRITICAL(&s_slot_mux);

    nvs_handle_t h;
    if (nvs_open(NUM_NVS_NS, NVS_READWRITE, &h) != ESP_OK) {
        ESP_LOGW(TAG, "NVS open '%s' failed; %d号 kept in RAM only", NUM_NVS_NS, number);
        return;
    }
    char key[8];
    snprintf(key, sizeof(key), "num%d", number);
    esp_err_t ret = nvs_set_blob(h, key, mac, 6);
    if (ret == ESP_OK) ret = nvs_commit(h);
    if (ret != ESP_OK) ESP_LOGW(TAG, "NVS store %d号 failed: %s", number, esp_err_to_name(ret));
    nvs_close(h);
}

// ESP-NOW receive callback (runs in the espnow task context). The butterfly
// broadcasts its status every second; ignore anything that is not a status
// frame of a butterfly bound to us.
static void on_espnow_recv(const esp_now_recv_info_t *recv_info, const uint8_t *data, int data_len)
{
    (void)recv_info;
    if (data_len != (int)sizeof(butterfly_status_t)) return;

    butterfly_status_t st;
    memcpy(&st, data, sizeof(st));
    if (st.magic != BUTTERFLY_STATUS_MAGIC) return;
    if (memcmp(st.bound_mac, s_my_mac, 6) != 0) return;   // bound to someone else

    uint32_t now = vc_now_ms();
    int slot = -1;
    char name[21];
    bool joined_swarm = false;
    bool ignored = false;

    portENTER_CRITICAL(&s_slot_mux);
    int num = number_for_mac(st.mac);
    bool pairing = s_assign_radio && (int32_t)(s_assign_until_ms - now) > 0;
    int previous = -1;
    for (int i = 0; i < VC_BFLY_MAX; i++) {
        if (s_slot[i].used && memcmp(s_slot[i].info.mac, st.mac, 6) == 0) {
            previous = i;
            if (now - s_slot[i].last_ms <= BFLY_FRESH_MS) slot = i;
            break;
        }
    }

    bool can_admit = pairing &&
                     (previous < 0 || s_slot[previous].confirmation != s_confirmation);
    bool swarm = can_admit && s_assign_number == VC_ASSIGN_SWARM;
    bool matching_number = can_admit && num > 0 && s_assign_number == num;
    bool is_default = num > 0 && (size_t)num <= DEFAULT_BFLY_COUNT;
    if (slot < 0 && num > 0 && (is_default || swarm || matching_number)) {
        slot = num - 1;
    } else if (slot < 0 && num == 0 && swarm) {
        slot = previous;
        for (int i = VC_BFLY_NUMBERED; slot < 0 && i < VC_BFLY_MAX; i++) {
            if (!s_slot[i].used) slot = i;
        }
        joined_swarm = slot >= 0;
    }

    if (slot >= 0 || (pairing && s_assign_number > 0)) {
        bfly_slot_t candidate = { .used = true, .last_ms = now };
        candidate.confirmation = previous >= 0 && slot == previous &&
                                 now - s_slot[slot].last_ms <= BFLY_FRESH_MS
                                 ? s_slot[slot].confirmation : s_confirmation;
        memcpy(candidate.info.mac, st.mac, 6);
        memcpy(candidate.info.name, st.name, 20);
        candidate.info.vbat_cV = st.vbat_cV;
        candidate.info.flags = st.flags;
        candidate.info.caps = st.caps;
        candidate.info.number = (int8_t)num;
        if (slot >= 0) {
            candidate.peer_ok = slot == previous && s_slot[slot].peer_ok;
            s_slot[slot] = candidate;
            memcpy(name, candidate.info.name, sizeof(name));
        }
        if (pairing && s_assign_number > 0 && !s_assign_found) {
            if (matching_number) {
                s_assign_candidate = candidate;
                s_assign_found = true;
            } else if (can_admit && num == 0 && !s_num_set[s_assign_number - 1] && slot < 0) {
                s_assign_candidate = candidate;
                s_assign_found = true;
            }
        }
    }
    ignored = slot < 0 && !pairing;
    portEXIT_CRITICAL(&s_slot_mux);

    if (!s_bfly_logged && slot >= 0) {
        s_bfly_logged = true;
        ESP_LOGI(TAG, "Butterfly heard: %s %.2f V (slot %d)",
                 name[0] ? name : "unnamed", st.vbat_cV / 100.0f, slot);
    }
    if (joined_swarm) {
        ESP_LOGW(TAG, "Butterfly joined the swarm: %s %02X:%02X:%02X:%02X:%02X:%02X (slot %d)",
                 name[0] ? name : "unnamed", MAC2STR(st.mac), slot);
    }
    if (ignored) {
        /* Rate-limited: an unpaired butterfly beacons once a second. */
        static uint32_t last_ignore_log = 0;
        if ((uint32_t)(now - last_ignore_log) > 10000u) {
            last_ignore_log = now;
            ESP_LOGW(TAG, "Ignoring butterfly without K2 confirmation %02X:%02X:%02X:%02X:%02X:%02X "
                          "(hold K0, select target, then press K2)",
                     MAC2STR(st.mac));
        }
    }
}

int vc_link_bfly_count(void)
{
    uint32_t now = vc_now_ms();
    int n = 0;
    portENTER_CRITICAL(&s_slot_mux);
    for (int i = 0; i < VC_BFLY_MAX; i++) {
        if (s_slot[i].used && (now - s_slot[i].last_ms) <= BFLY_FRESH_MS) n++;
    }
    portEXIT_CRITICAL(&s_slot_mux);
    return n;
}

bool vc_link_bfly_slot(int slot, vc_bfly_info_t *out)
{
    if (slot < 0 || slot >= VC_BFLY_MAX) return false;
    uint32_t now = vc_now_ms();
    bool on = false;
    portENTER_CRITICAL(&s_slot_mux);
    if (s_slot[slot].used) {
        if (out) *out = s_slot[slot].info;
        on = (now - s_slot[slot].last_ms) <= BFLY_FRESH_MS;
    }
    portEXIT_CRITICAL(&s_slot_mux);
    return on;
}

int vc_link_slot_for_number(int number)
{
    if (number < 1 || number > VC_BFLY_NUMBERED) return -1;
    int slot = number - 1;
    return vc_link_bfly_slot(slot, NULL) ? slot : -1;
}

/* ---- Pairing windows ---- */

bool vc_link_assign_start(int number)
{
    if (number < 0 || number > VC_BFLY_NUMBERED) return false;

    uint32_t ms = (number == VC_ASSIGN_SWARM) ? VC_ASSIGN_SWARM_MS : VC_ASSIGN_WINDOW_MS;
    uint32_t now = vc_now_ms();
    portENTER_CRITICAL(&s_slot_mux);
    if (s_assign_number >= 0) {
        portEXIT_CRITICAL(&s_slot_mux);
        return false;
    }
    s_assign_found = false;
    ++s_confirmation;
    s_assign_until_ms = now + ms;
    s_assign_result = -1;
    s_assign_number = number;
    s_assign_radio = true;
    portEXIT_CRITICAL(&s_slot_mux);

    if (number == VC_ASSIGN_SWARM) {
        ESP_LOGW(TAG, "Swarm pairing: power the butterflies on within %u s", (unsigned)(ms / 1000));
    } else {
        ESP_LOGW(TAG, "Numbered pairing for %d: power that butterfly on (or reboot it) within %u s",
                 number, (unsigned)(ms / 1000));
    }
    return true;
}

int vc_link_assign_active(void)
{
    uint32_t now = vc_now_ms();
    portENTER_CRITICAL(&s_slot_mux);
    int number = s_assign_radio && (int32_t)(s_assign_until_ms - now) > 0
                 ? s_assign_number : -1;
    portEXIT_CRITICAL(&s_slot_mux);
    return number;
}

void vc_link_assign_cancel(void)
{
    portENTER_CRITICAL(&s_slot_mux);
    bool was_open = s_assign_radio;
    if (was_open) {
        s_assign_radio = false;
        s_assign_number = -1;
        s_assign_found = false;
        s_assign_result = -1;
    }
    portEXIT_CRITICAL(&s_slot_mux);
    if (was_open) ESP_LOGW(TAG, "Pairing window cancelled");
}

int vc_link_assign_take_result(void)
{
    portENTER_CRITICAL(&s_slot_mux);
    int r = s_assign_result;
    s_assign_result = -1;
    portEXIT_CRITICAL(&s_slot_mux);
    return r;
}

bool vc_link_assign_slot(int number, int slot)
{
    if (number <= (int)DEFAULT_BFLY_COUNT || number > VC_BFLY_NUMBERED) return false;
    if (!vc_link_bfly_slot(slot, NULL)) return false;

    portENTER_CRITICAL(&s_slot_mux);
    if (s_assign_number >= 0 || !s_slot[slot].used ||
        number_for_mac(s_slot[slot].info.mac) != 0) {
        portEXIT_CRITICAL(&s_slot_mux);
        return false;
    }
    /* This MAC is already admitted. Queue its number without opening a
     * radio pairing window. */
    s_assign_candidate = s_slot[slot];
    s_assign_result = -1;
    s_assign_number = number;
    s_assign_found = true;
    portEXIT_CRITICAL(&s_slot_mux);
    ESP_LOGW(TAG, "Assigning slot %d to %d", slot, number);
    return true;
}

void vc_link_unassign_number(int number)
{
    if (number < 1 || number > VC_BFLY_NUMBERED) return;
    if ((size_t)number <= DEFAULT_BFLY_COUNT) {
        ESP_LOGW(TAG, "Number %d is reserved by the firmware pairing table", number);
        return;
    }
    int n = number - 1;
    portENTER_CRITICAL(&s_slot_mux);
    s_num_set[n] = false;
    s_slot[n].used = false;
    portEXIT_CRITICAL(&s_slot_mux);

    nvs_handle_t h;
    if (nvs_open(NUM_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        char key[8];
        snprintf(key, sizeof(key), "num%d", number);
        nvs_erase_key(h, key);
        nvs_commit(h);
        nvs_close(h);
    }
    ESP_LOGI(TAG, "Number map: %d cleared", number);
}

bool vc_link_number_mac(int number, uint8_t *mac)
{
    if (number < 1 || number > VC_BFLY_NUMBERED) return false;
    int n = number - 1;
    bool ok;
    portENTER_CRITICAL(&s_slot_mux);
    ok = s_num_set[n];
    if (ok && mac) memcpy(mac, s_num_mac[n], 6);
    portEXIT_CRITICAL(&s_slot_mux);
    return ok;
}

/* Send-task context: finish or time out an open window. */
static void assign_poll(void)
{
    uint32_t now = vc_now_ms();
    bfly_slot_t candidate;
    portENTER_CRITICAL(&s_slot_mux);
    int number = s_assign_number;
    bool found = s_assign_found;
    bool expired = s_assign_radio && (int32_t)(s_assign_until_ms - now) <= 0;
    if (number < 0 || (!found && !expired)) {
        portEXIT_CRITICAL(&s_slot_mux);
        return;
    }
    if (found) candidate = s_assign_candidate;
    s_assign_radio = false;
    s_assign_found = false;
    s_assign_number = -1;
    portEXIT_CRITICAL(&s_slot_mux);

    if (found) {
        if (candidate.info.number != number) number_map_store(number, candidate);
        portENTER_CRITICAL(&s_slot_mux);
        s_assign_result = number;
        portEXIT_CRITICAL(&s_slot_mux);
        ESP_LOGW(TAG, "Butterfly %02X:%02X:%02X:%02X:%02X:%02X confirmed for number %d",
                 MAC2STR(candidate.info.mac), number);
    } else if (number > 0) {
        ESP_LOGW(TAG, "Numbered pairing for %d timed out", number);
    } else {
        ESP_LOGW(TAG, "Swarm pairing window closed");
    }
}

// ESP-NOW send callback signature changed in IDF v5.4 (esp_now_send_info_t).
#if ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 4, 0)
static void on_espnow_sent(const esp_now_send_info_t *info, esp_now_send_status_t status)
{
    (void)info;
#else
static void on_espnow_sent(const uint8_t *mac_addr, esp_now_send_status_t status)
{
    (void)mac_addr;
#endif
    if (status == ESP_NOW_SEND_SUCCESS) {
        s_tx_ok++;
        s_tx_fail = 0;
    } else {
        s_tx_fail++;
    }
}

uint32_t vc_link_tx_ok(void)   { return s_tx_ok; }
uint32_t vc_link_tx_fail(void) { return s_tx_fail; }

esp_err_t vc_link_init(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    number_map_load();          // pairing mappings (K0 hold)

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_wifi_set_storage(WIFI_STORAGE_RAM));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_start());

    // Hard-lock channel 1. Do NOT skip this: the butterfly listens on
    // channel 1 and ESP-NOW packets do not roam.
    ESP_ERROR_CHECK(esp_wifi_set_channel(1, WIFI_SECOND_CHAN_NONE));

    uint8_t primary = 0;
    wifi_second_chan_t second = WIFI_SECOND_CHAN_NONE;
    esp_wifi_get_channel(&primary, &second);
    ESP_LOGI(TAG, "Wi-Fi STA on channel %d", primary);

    ESP_ERROR_CHECK(esp_now_init());
    ESP_ERROR_CHECK(esp_now_register_send_cb(on_espnow_sent));
    ESP_ERROR_CHECK(esp_now_register_recv_cb(on_espnow_recv));

    esp_now_peer_info_t peer = {0};
    memcpy(peer.peer_addr, BROADCAST_MAC, 6);
    peer.channel = 0;            // 0 = use current Wi-Fi channel (1)
    peer.ifidx   = WIFI_IF_STA;
    peer.encrypt = false;
    ESP_ERROR_CHECK(esp_now_add_peer(&peer));

    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    memcpy(s_my_mac, mac, 6);
    ESP_LOGI(TAG, "Controller MAC (the butterfly binds this): %02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);

    return ESP_OK;
}

/* Unicast needs the destination in the peer table. Send-task context only. */
static esp_err_t add_unicast_peer(const uint8_t *mac)
{
    if (esp_now_is_peer_exist(mac)) return ESP_OK;
    esp_now_peer_info_t peer = {0};
    memcpy(peer.peer_addr, mac, 6);
    peer.ifidx = WIFI_IF_STA;
    return esp_now_add_peer(&peer);
}

static esp_err_t ensure_peer(int slot)
{
    if (s_slot[slot].peer_ok) return ESP_OK;
    const uint8_t *mac = s_slot[slot].info.mac;
    esp_err_t ret = add_unicast_peer(mac);
    if (ret == ESP_OK) {
        s_slot[slot].peer_ok = true;
        ESP_LOGI(TAG, "Slot %d unicast peer %02X:%02X:%02X:%02X:%02X:%02X", slot,
                 MAC2STR(mac));
    } else {
        ESP_LOGW(TAG, "Slot %d add peer failed: %s", slot, esp_err_to_name(ret));
    }
    return ret;
}

static esp_err_t send_frame(int slot, const vc_stick_state_t *st, int type,
                            const uint8_t *pair_mac)
{
    bool is_default_target = pair_mac && default_number(pair_mac) > 0;
    if (type == BROADCAST && !is_default_target &&
        vc_link_assign_active() < 0) {
        return ESP_ERR_INVALID_STATE;
    }

    payload_t payload;
    memset(&payload, 0, sizeof(payload));
    payload.type              = (message_type_t)type;
    payload.joystick_data.lx  = 2048;   // unused by the butterfly
    payload.joystick_data.ly  = 2048;   // unused by the butterfly
    payload.joystick_data.rx  = st->rx;
    payload.joystick_data.ry  = st->ry;
    payload.joystick_data.button1 = st->button1;   // instant takeoff command
    payload.joystick_data.button2 = false;
    payload.joystick_data.button3 = st->button3;   // takeoff / stunt
    payload.joystick_data.button4 = false;
    payload.joystick_data.button5 = st->button5;   // arm level
    payload.joystick_data.button6 = st->button6;   // LED level
    payload.joystick_data.switch1 = st->discovery;  // presence-only frame
    payload.joystick_data.buttons_ext = 0;         // not used by voice control

    if (slot == VC_TARGET_ALL) {
        if (pair_mac && add_unicast_peer(pair_mac) != ESP_OK) return ESP_FAIL;
        return esp_now_send(pair_mac ? pair_mac : BROADCAST_MAC,
                            (uint8_t *)&payload, sizeof(payload_t));
    }
    if (slot < 0 || slot >= VC_BFLY_MAX || !s_slot[slot].used) return ESP_ERR_INVALID_ARG;
    if (ensure_peer(slot) != ESP_OK) return ESP_FAIL;
    return esp_now_send(s_slot[slot].info.mac, (uint8_t *)&payload, sizeof(payload_t));
}

#define VC_CAPS_PRESENCE_IGNORE 0x01

/* Older receivers may apply a presence frame as a neutral disarm. */
static bool discovery_allowed(const int *online, int n_online)
{
    for (int k = 0; k < n_online; k++) {
        vc_bfly_info_t bf;
        int slot = online[k];
        if (vc_link_bfly_slot(slot, &bf) && !(bf.caps & VC_CAPS_PRESENCE_IGNORE) &&
            vc_engine_state(slot)->button5) return false;
    }
    return true;
}

void vc_link_send_task(void *arg)
{
    (void)arg;
    ESP_LOGI(TAG, "Send task started (%d ms per frame, faster with many butterflies)",
             VC_SEND_INTERVAL_MS);

    /* Sticks at rest: centred, nothing pressed. */
    static const vc_stick_state_t k_neutral = { 2048, 2048, false, false, false, false, false };

    bool had_online = false;
    int online[VC_BFLY_MAX];
    int rr = 0;                    // round-robin cursor
    uint32_t tick = 0;
    uint32_t log_tick = 0;

    while (1) {
        if (s_tx_pause) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        // Advance macro timings (turn pulses, takeoff sequence, pairing...).
        vc_engine_tick();
        assign_poll();

        // Engines follow what is online; attach mirrors the armed flag the
        // butterfly reports, so a beacon dropout never disarms a flyer.
        int n_online = 0;
        for (int i = 0; i < VC_BFLY_MAX; i++) {
            vc_bfly_info_t bf;
            if (vc_link_bfly_slot(i, &bf)) {
                vc_engine_attach(i, (bf.flags & 0x01) != 0);
                online[n_online++] = i;
            } else {
                vc_engine_detach(i);
            }
        }

        had_online |= n_online > 0;
        int pairing = vc_link_assign_active();
        uint8_t target_mac[6];
        bool saved_target = pairing > 0 && vc_link_number_mac(pairing, target_mac);
        vc_stick_state_t discovery = k_neutral;
        discovery.discovery = true;
        size_t probe_tick = tick % DEFAULT_PROBE_TICKS;
        size_t probe_number = probe_tick / 2;

        if (had_online && vc_engine_disarm_burst()) {
            // Keep emergency stop available even if the beacons have dropped.
            send_frame(VC_TARGET_ALL, &k_neutral, JOYSTICK_DATA, NULL);
        } else if (pairing >= 0 && (tick & 3) == 0) {
            send_frame(VC_TARGET_ALL, &k_neutral, BROADCAST, saved_target ? target_mac : NULL);
        } else if (pairing >= 0 && (tick & 3) == 2 &&
                   discovery_allowed(online, n_online)) {
            send_frame(VC_TARGET_ALL, &discovery, JOYSTICK_DATA, NULL);
        } else if (pairing < 0 && probe_tick == 0 &&
                   (!vc_link_bfly_slot(0, NULL) || !vc_link_bfly_slot(1, NULL)) &&
                   discovery_allowed(online, n_online)) {
            // Some receivers detect ESP-NOW at boot from broadcast joystick
            // traffic. This presence frame cannot bind a receiver.
            send_frame(VC_TARGET_ALL, &discovery, JOYSTICK_DATA, NULL);
        } else if (pairing < 0 && probe_number < DEFAULT_BFLY_COUNT &&
                   !vc_link_bfly_slot((int)probe_number, NULL)) {
            // Probe only the fixed MAC. First let it detect ESP-NOW, then bind.
            bool bind = (probe_tick & 1) != 0;
            send_frame(VC_TARGET_ALL, bind ? &k_neutral : &discovery,
                       bind ? BROADCAST : JOYSTICK_DATA, k_default_mac[probe_number]);
        } else if (n_online > 0) {
            int slot = online[rr % n_online];
            rr++;
            send_frame(slot, vc_engine_state(slot), JOYSTICK_DATA, NULL);
        }
        tick++;

        if (++log_tick >= 250) {   // heartbeat
            log_tick = 0;
            ESP_LOGI(TAG, "tx=%lu fail=%lu online=%d", (unsigned long)s_tx_ok,
                     (unsigned long)s_tx_fail, n_online);
        }

        /* 50 Hz with up to three butterflies; beyond that keep at least
         * ~16 Hz per butterfly so short button pulses are never missed. */
        int interval = (n_online <= 3) ? VC_SEND_INTERVAL_MS : 60 / n_online;
        if (interval < 6) interval = 6;
        vTaskDelay(pdMS_TO_TICKS(interval));
    }
}
