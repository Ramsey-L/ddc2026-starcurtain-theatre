idf_component_register(
    SRCS "bsp_lcd.c"
    INCLUDE_DIRS "include"
    REQUIRES driver esp_lcd
    PRIV_REQUIRES bsp_xl9555
)
