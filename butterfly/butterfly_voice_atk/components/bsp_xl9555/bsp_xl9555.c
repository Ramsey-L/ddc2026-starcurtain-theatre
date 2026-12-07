#include "bsp_xl9555.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

static const char *TAG = "XL9555";

static i2c_port_t s_i2c_port;
static SemaphoreHandle_t s_mutex;
static uint8_t s_port0_cache;
static uint8_t s_port1_cache;

static esp_err_t i2c_write_reg(uint8_t reg, uint8_t val)
{
    uint8_t buf[2] = {reg, val};
    return i2c_master_write_to_device(s_i2c_port, XL9555_ADDR, buf, 2, pdMS_TO_TICKS(50));
}

static esp_err_t i2c_read_reg(uint8_t reg, uint8_t *val)
{
    return i2c_master_write_read_device(s_i2c_port, XL9555_ADDR, &reg, 1, val, 1, pdMS_TO_TICKS(50));
}

static esp_err_t write_outputs(void)
{
    uint8_t buf[3] = {XL9555_REG_OUTPUT_P0, s_port0_cache, s_port1_cache};
    return i2c_master_write_to_device(s_i2c_port, XL9555_ADDR, buf, 3, pdMS_TO_TICKS(50));
}

esp_err_t xl9555_pin_write(uint8_t pin, uint8_t val)
{
    esp_err_t ret;
    xSemaphoreTake(s_mutex, portMAX_DELAY);

    uint8_t bit = pin % 8;
    if (pin < 8) {
        if (val) s_port0_cache |= (1 << bit);
        else s_port0_cache &= ~(1 << bit);
    } else {
        if (val) s_port1_cache |= (1 << bit);
        else s_port1_cache &= ~(1 << bit);
    }

    ret = write_outputs();
    xSemaphoreGive(s_mutex);
    return ret;
}

uint8_t xl9555_pin_read(uint8_t pin)
{
    uint8_t port = (pin < 8) ? 0 : 1;
    uint8_t bit = pin % 8;
    uint8_t val = 0;

    xSemaphoreTake(s_mutex, portMAX_DELAY);
    uint8_t reg = port ? XL9555_REG_INPUT_P1 : XL9555_REG_INPUT_P0;
    i2c_read_reg(reg, &val);
    xSemaphoreGive(s_mutex);

    return (val >> bit) & 1;
}

esp_err_t xl9555_init(i2c_port_t i2c_port)
{
    s_i2c_port = i2c_port;
    s_mutex = xSemaphoreCreateMutex();

    // Defaults: BEEP=1(off), SPK_CTRL=1(off), LCD_BL=0(off)
    s_port0_cache = (1 << XL9555_PIN_BEEP) | (1 << XL9555_PIN_SPK_CTRL);
    // LEDR=1(off)
    s_port1_cache = (1 << (XL9555_PIN_LEDR - 8));

    // Configure pin directions
    // Port 0: P00,P01,P03,P04 = input (1); P02,P05,P06,P07 = output (0) = 0x1B
    esp_err_t ret = i2c_write_reg(XL9555_REG_CONFIG_P0, 0x1B);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "Failed to configure port 0: %s", esp_err_to_name(ret));
        return ret;
    }
    // Port 1: P10 = output (0); P11-P17 = input (1) = 0xFE
    ret = i2c_write_reg(XL9555_REG_CONFIG_P1, 0xFE);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "Failed to configure port 1: %s", esp_err_to_name(ret));
        return ret;
    }

    // Set default output values
    ret = write_outputs();
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "Failed to set outputs: %s", esp_err_to_name(ret));
        return ret;
    }

    ESP_LOGI(TAG, "XL9555 initialized OK");
    return ESP_OK;
}

esp_err_t xl9555_set_speaker(bool on)
{
    // Active HIGH on both board revisions (V1.0 NS4168 and V1.1 NS4150B),
    // each confirmed by ear on 2026-11-27. The alarm-clock project's
    // "active LOW" comment was an untested assumption.
    return xl9555_pin_write(XL9555_PIN_SPK_CTRL, on ? 1 : 0);
}

esp_err_t xl9555_set_beep(bool on)
{
    // Active LOW: 0=ON, 1=OFF
    return xl9555_pin_write(XL9555_PIN_BEEP, on ? 0 : 1);
}

esp_err_t xl9555_set_led_red(bool on)
{
    // Active LOW: 0=ON, 1=OFF
    return xl9555_pin_write(XL9555_PIN_LEDR, on ? 0 : 1);
}

esp_err_t xl9555_set_lcd_bl(bool on)
{
    // Active HIGH: 1=ON, 0=OFF
    return xl9555_pin_write(XL9555_PIN_LCD_BL, on ? 1 : 0);
}
