#pragma once

#include "esp_err.h"

// Screen dimensions (portrait mode)
#define LCD_WIDTH   240
#define LCD_HEIGHT  320

// RGB565 color definitions
#define COLOR_BLACK   0x0000
#define COLOR_WHITE   0xFFFF
#define COLOR_RED     0xF800
#define COLOR_GREEN   0x07E0
#define COLOR_BLUE    0x001F
#define COLOR_CYAN    (COLOR_GREEN | COLOR_BLUE)
#define COLOR_YELLOW  (COLOR_RED | COLOR_GREEN)
#define COLOR_ORANGE  0xFD20

/**
 * Initialize LCD (ST7789, hardware I80 bus, 240x320).
 */
esp_err_t lcd_init(void);

/**
 * Fill a rectangular area with a solid color.
 */
esp_err_t lcd_fill_rect(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2, uint16_t color);

/**
 * Clear the entire screen with a solid color.
 */
esp_err_t lcd_clear(uint16_t color);
