#ifndef ESP_NOW_PROTOCOL_H
#define ESP_NOW_PROTOCOL_H

#include <stdint.h>
#include <stdbool.h>

// This structure must match the sender's structure and the Python receiver's unpacking format.
// We use __attribute__((packed)) to ensure there is no unexpected padding
// which could cause data corruption between different systems.

typedef struct {
    int lx;
    int ly;
    int rx;
    int ry;
    bool button1;   // instant one-key takeoff command (voice remote): rising edge while armed. Never sent by the stock C3 remote
    bool button2;
    bool button3;
    bool button4;
    bool button5;
    bool button6;
    bool switch1;
    // Extended buttons (2号/3号/6号/7号) — short/long press encoding.
    // 2 bits per button: bit0 = pressed (held now), bit1 = long_held (≥ threshold)
    //   bits 0-1: 2号 (GPIO1)
    //   bits 2-3: 3号 (GPIO10)
    //   bits 4-5: 6号 (GPIO5)
    //   bits 6-7: 7号 (GPIO7)
    // Receiver detects edges: pressed rising → press start; long_held rising →
    // long-press event; pressed falling with long_held=false → short-press event
    uint8_t buttons_ext;
} joystick_values_t;

typedef enum {
    BROADCAST,
    JOYSTICK_DATA
} message_type_t;

typedef struct {
    message_type_t type;
    joystick_values_t joystick_data;
} payload_t;

// ---- Butterfly status beacon (downlink, mirrors bionic_butterfly's
// components/protocol/include/esp_now_protocol.h). 40 bytes on purpose:
// a receiver can never confuse it with the 28-byte control frame.
#define BUTTERFLY_STATUS_MAGIC 0x54465342u   // "BSFT" little-endian

typedef struct __attribute__((packed)) {
    uint32_t magic;        // BUTTERFLY_STATUS_MAGIC
    uint8_t  mac[6];       // butterfly's own STA MAC (identity)
    char     name[20];     // device_name param, zero padded, may be empty
    uint16_t vbat_cV;      // battery in centivolts, 0 = unknown
    uint8_t  flags;        // bit0: armed, bit1: flying, bit2: bound
    uint8_t  caps;         // bit0: ignores JOYSTICK_DATA frames with switch1 = 1
                           //        (presence-only discovery from the voice remote)
    uint8_t  bound_mac[6]; // controller MAC this butterfly is bound to
} butterfly_status_t;

#endif // ESP_NOW_PROTOCOL_H