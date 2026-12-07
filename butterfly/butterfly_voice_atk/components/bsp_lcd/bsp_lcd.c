#include "bsp_lcd.h"
#include "bsp_xl9555.h"
#include "esp_lcd_panel_io.h"
#include "esp_lcd_types.h"
#include "driver/gpio.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include <stdlib.h>
#include <string.h>

static const char *TAG = "LCD";

// LCD GPIO pins (direct ESP32-S3 connections, NOT through XL9555)
#define LCD_GPIO_CS     1
#define LCD_GPIO_DC     2
#define LCD_GPIO_WR     42
#define LCD_GPIO_RD     41
#define LCD_GPIO_D0     40
#define LCD_GPIO_D1     39
#define LCD_GPIO_D2     38
#define LCD_GPIO_D3     12
#define LCD_GPIO_D4     11
#define LCD_GPIO_D5     10
#define LCD_GPIO_D6     9
#define LCD_GPIO_D7     46

// ST7789 commands
#define ST7789_SLPOUT   0x11
#define ST7789_COLMOD   0x3A
#define ST7789_MADCTL   0x36
#define ST7789_NORON    0x13
#define ST7789_DISPON   0x29
#define ST7789_CASET    0x2A
#define ST7789_RASET    0x2B
#define ST7789_RAMWR    0x2C

static esp_lcd_panel_io_handle_t s_io_handle = NULL;
static esp_lcd_i80_bus_handle_t s_i80_bus = NULL;

static esp_err_t lcd_set_window(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2)
{
    uint8_t x_buf[4] = {x1 >> 8, x1 & 0xFF, x2 >> 8, x2 & 0xFF};
    uint8_t y_buf[4] = {y1 >> 8, y1 & 0xFF, y2 >> 8, y2 & 0xFF};
    esp_err_t ret = esp_lcd_panel_io_tx_param(s_io_handle, ST7789_CASET, x_buf, 4);
    if (ret != ESP_OK) return ret;
    return esp_lcd_panel_io_tx_param(s_io_handle, ST7789_RASET, y_buf, 4);
}

esp_err_t lcd_init(void)
{
    // Configure RD pin as GPIO output, keep HIGH (we only write)
    gpio_config_t rd_conf = {
        .pin_bit_mask = 1ULL << LCD_GPIO_RD,
        .mode = GPIO_MODE_INPUT_OUTPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    gpio_config(&rd_conf);
    gpio_set_level(LCD_GPIO_RD, 1);

    // Create Intel 8080 bus
    esp_lcd_i80_bus_config_t bus_config = {
        .dc_gpio_num = LCD_GPIO_DC,
        .wr_gpio_num = LCD_GPIO_WR,
        .clk_src = LCD_CLK_SRC_DEFAULT,
        .data_gpio_nums = {
            LCD_GPIO_D0, LCD_GPIO_D1, LCD_GPIO_D2, LCD_GPIO_D3,
            LCD_GPIO_D4, LCD_GPIO_D5, LCD_GPIO_D6, LCD_GPIO_D7,
        },
        .bus_width = 8,
        .max_transfer_bytes = LCD_WIDTH * LCD_HEIGHT * sizeof(uint16_t),
        .psram_trans_align = 64,
        .sram_trans_align = 4,
    };
    esp_err_t ret = esp_lcd_new_i80_bus(&bus_config, &s_i80_bus);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "Failed to create I80 bus: %s", esp_err_to_name(ret));
        return ret;
    }

    // Create panel IO on the I80 bus
    esp_lcd_panel_io_i80_config_t io_config = {
        .cs_gpio_num = LCD_GPIO_CS,
        .pclk_hz = 10 * 1000 * 1000,  // 10 MHz pixel clock
        .trans_queue_depth = 10,
        .dc_levels = {
            .dc_idle_level = 0,
            .dc_cmd_level = 0,
            .dc_dummy_level = 0,
            .dc_data_level = 1,
        },
        .flags.swap_color_bytes = 1,
        .lcd_cmd_bits = 8,
        .lcd_param_bits = 8,
    };
    ret = esp_lcd_new_panel_io_i80(s_i80_bus, &io_config, &s_io_handle);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "Failed to create panel IO: %s", esp_err_to_name(ret));
        return ret;
    }

    // ST7789 initialization sequence
    esp_lcd_panel_io_tx_param(s_io_handle, ST7789_SLPOUT, NULL, 0);
    vTaskDelay(pdMS_TO_TICKS(120));

    // Pixel format: 16-bit RGB565
    uint8_t colmod = 0x55;
    esp_lcd_panel_io_tx_param(s_io_handle, ST7789_COLMOD, &colmod, 1);

    // Portrait mode, no rotation/mirror
    uint8_t madctl = 0x00;
    esp_lcd_panel_io_tx_param(s_io_handle, ST7789_MADCTL, &madctl, 1);

    // Normal display mode
    esp_lcd_panel_io_tx_param(s_io_handle, ST7789_NORON, NULL, 0);
    vTaskDelay(pdMS_TO_TICKS(10));

    // Display on
    esp_lcd_panel_io_tx_param(s_io_handle, ST7789_DISPON, NULL, 0);
    vTaskDelay(pdMS_TO_TICKS(100));

    // Clear screen to black (line by line to avoid large allocation)
    lcd_clear(COLOR_BLACK);

    // Turn on backlight via XL9555
    xl9555_set_lcd_bl(true);

    ESP_LOGI(TAG, "LCD initialized OK (ST7789, 240x320, I80@10MHz)");
    return ESP_OK;
}

esp_err_t lcd_fill_rect(uint16_t x1, uint16_t y1, uint16_t x2, uint16_t y2, uint16_t color)
{
    if (x1 > x2 || y1 > y2) return ESP_ERR_INVALID_ARG;

    esp_err_t ret = lcd_set_window(x1, y1, x2, y2);
    if (ret != ESP_OK) return ret;

    uint32_t total = (uint32_t)(x2 - x1 + 1) * (y2 - y1 + 1);

    // IMPORTANT: Must send ALL pixel data in ONE tx_color call.
    // Multiple RAMWR commands restart the write pointer in ST7789.
    // Digit segments are small (<3000 pixels), so single allocation is fine.
    uint16_t *buf = (uint16_t *)malloc(total * sizeof(uint16_t));
    if (!buf) {
        ESP_LOGE(TAG, "Failed to alloc fill buffer (%lu pixels)", (unsigned long)total);
        return ESP_ERR_NO_MEM;
    }

    for (uint32_t i = 0; i < total; i++) {
        buf[i] = color;
    }

    esp_lcd_panel_io_tx_color(s_io_handle, ST7789_RAMWR, (const void *)buf, total * sizeof(uint16_t));
    free(buf);
    return ESP_OK;
}

esp_err_t lcd_clear(uint16_t color)
{
    // Clear line by line to avoid large memory allocation
    uint16_t *line_buf = (uint16_t *)malloc(LCD_WIDTH * sizeof(uint16_t));
    if (!line_buf) return ESP_ERR_NO_MEM;

    for (int i = 0; i < LCD_WIDTH; i++) {
        line_buf[i] = color;
    }

    for (int y = 0; y < LCD_HEIGHT; y++) {
        lcd_set_window(0, y, LCD_WIDTH - 1, y);
        esp_lcd_panel_io_tx_color(s_io_handle, ST7789_RAMWR, (const void *)line_buf, LCD_WIDTH * sizeof(uint16_t));
    }

    free(line_buf);
    return ESP_OK;
}
