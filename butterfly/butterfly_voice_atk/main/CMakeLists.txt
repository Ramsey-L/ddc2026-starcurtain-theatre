idf_component_register(
    SRCS
        "main.c"
        "ui.c"
        "ui_font.c"
        "voice.c"
        "esp_now_link.c"
        "command_engine.c"
    INCLUDE_DIRS "."
    # Spoken feedback clips: 16 kHz 16-bit mono PCM, Tool/gen_clips.py
    EMBED_FILES
        "clips/qifei.pcm"
        "clips/tingzhi.pcm"
        "clips/zuozhuan.pcm"
        "clips/youzhuan.pcm"
        "clips/zuopanxuan.pcm"
        "clips/youpanxuan.pcm"
        "clips/zhifei.pcm"
        "clips/lagao.pcm"
        "clips/jiangdi.pcm"
        "clips/jiangluo.pcm"
        "clips/kaideng.pcm"
        "clips/guandeng.pcm"
        "clips/weishibie.pcm"
    REQUIRES driver esp_lcd bsp_lcd bsp_xl9555 esp_wifi nvs_flash esp_netif esp_event
             espressif__esp-sr espressif__es8311)
