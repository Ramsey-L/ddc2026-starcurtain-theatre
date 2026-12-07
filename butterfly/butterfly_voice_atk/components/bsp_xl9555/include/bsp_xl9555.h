#pragma once

#include "driver/i2c.h"
#include "esp_err.h"
#include <stdbool.h>

// XL9555 I2C address (A0=A1=GND)
#define XL9555_ADDR         0x20

// Port 0 pin assignments (based on ATK-DNESP32S3B V1.1 schematic)
#define XL9555_PIN_AP_INT   0   // P00: AP interrupt (input)
#define XL9555_PIN_QMA_INT  1   // P01: QMA interrupt (input)
#define XL9555_PIN_BEEP     2   // P02: Buzzer, active LOW (0=ON, 1=OFF)
#define XL9555_PIN_KEY1     3   // P03: K2 button, schematic KEY1 (input, active LOW)
#define XL9555_PIN_KEY0     4   // P04: K1 button, schematic KEY0 (input, active LOW)
#define XL9555_PIN_SPK_CTRL 5   // P05: Speaker enable, active LOW (0=ON, 1=OFF)
#define XL9555_PIN_CTP_RST  6   // P06: Touch panel reset (output)
#define XL9555_PIN_LCD_BL   7   // P07: LCD backlight, active HIGH (1=ON, 0=OFF)

// Port 1 pin assignments
#define XL9555_PIN_LEDR     8   // P10: Red LED, active LOW (0=ON, 1=OFF)

// XL9555 register map
#define XL9555_REG_INPUT_P0     0x00
#define XL9555_REG_INPUT_P1     0x01
#define XL9555_REG_OUTPUT_P0    0x02
#define XL9555_REG_OUTPUT_P1    0x03
#define XL9555_REG_CONFIG_P0    0x06
#define XL9555_REG_CONFIG_P1    0x07

/**
 * Initialize XL9555 IO expander.
 * Configures pins and sets safe defaults (BEEP off, SPK off, BL off, LED off).
 */
esp_err_t xl9555_init(i2c_port_t i2c_port);

/**
 * Write a single pin (0 or 1).
 */
esp_err_t xl9555_pin_write(uint8_t pin, uint8_t val);

/**
 * Read a single pin value (0 or 1).
 */
uint8_t xl9555_pin_read(uint8_t pin);

/**
 * Control the speaker amplifier enable. Active HIGH (both V1.0 NS4168 and
 * V1.1 NS4150B, verified by ear).
 */
esp_err_t xl9555_set_speaker(bool on);

/**
 * Control the buzzer. Active LOW.
 */
esp_err_t xl9555_set_beep(bool on);

/**
 * Control the red LED. Active LOW.
 */
esp_err_t xl9555_set_led_red(bool on);

/**
 * Control the LCD backlight. Active HIGH.
 */
esp_err_t xl9555_set_lcd_bl(bool on);
