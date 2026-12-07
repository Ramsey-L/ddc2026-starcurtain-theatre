/**
 * voice.c — push-to-talk voice recognition + spoken feedback.
 *
 * Hardware (ATK-DNESP32S3B, two board revisions handled at runtime by
 * probing I2C 0x18 — see board_detect_init()):
 *   V1.0: MSM261S4030H0R digital I2S MEMS mic (slot 1) + NS4168
 *         digital-input amp (CTRL active HIGH). No codec.
 *   V1.1: ES8311 codec — analog electret mic via its ADC (slot 0),
 *         NS4150B analog amp on its DAC (enable active LOW).
 * Both share one bus: BCLK=IO21, LRCK=IO13, DOUT=IO14, DIN=IO47,
 * full-duplex 32-bit Philips slots @ 16 kHz (BCLK 1.024 MHz).
 *
 * Pipeline: I2S RX -> slot_to_mono() -> MultiNet5 Chinese (runtime pinyin
 * command list, AFE bypassed) -> command engine -> screen feedback.
 * A bare command ("起飞") addresses every butterfly; "一号起飞" style
 * phrases (number prefix) address one butterfly (see s_num_pinyin).
 * Feedback clips are 16 kHz 16-bit mono PCM embedded from main/clips/,
 * but automatic spoken feedback is disabled (VOICE_SPEAK_FEEDBACK = 0):
 * the speaker stays quiet, the screen shows the recognized command.
 * voice_play() is still callable from the console for speaker tests.
 *
 * Push-to-talk: recognition runs only while the button is held (plus a
 * short grace after release), so there is no wake word and no false
 * triggers. Announcements play after the window closes, so no acoustic
 * echo handling is needed.
 */

#include <string.h>
#include <stddef.h>
#include <stdlib.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/i2s_std.h"
#include "driver/i2c.h"
#include "esp_log.h"
#include "esp_heap_caps.h"

#include "bsp_xl9555.h"
#include "es8311.h"                   // V1.1 board codec (runtime-detected)

#include "esp_afe_sr_iface.h"
#include "esp_afe_sr_models.h"       // esp_afe_handle_from_config
#include "model_path.h"              // esp_srmodel_init / esp_srmodel_filter
#include "esp_process_sdkconfig.h"   // ESP_MN_PREFIX / ESP_MN_CHINESE
#include "esp_mn_iface.h"
#include "esp_mn_models.h"           // esp_mn_handle_from_name
#include "esp_mn_speech_commands.h"

#include "voice.h"
#include "command_engine.h"
#include "esp_now_link.h"
#include "ui.h"

static const char *TAG = "VCTRL_VOICE";

/* I2S slot format — the mic is a 64x-fs I2S MEMS device (MSM261-like):
 * it needs BCLK = 64 x 16 kHz = 1.024 MHz, i.e. 32-bit stereo slots,
 * Philips timing. 16-bit slots starve its clock and it emits each
 * sample twice (8 kHz effective). Data sits in slot1, top 16 of 24 bits
 * (>>16). */
#define VOICE_SLOT_32BIT 1
#define VOICE_SLOT_PHILIPS 1

#if VOICE_SLOT_32BIT
typedef int32_t slot_t;
#if VOICE_SLOT_PHILIPS
#define SLOT_CFG I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)
#else
#define SLOT_CFG I2S_STD_MSB_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO)
#endif
#elif VOICE_SLOT_PHILIPS
typedef int16_t slot_t;
#define SLOT_CFG I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO)
#else
typedef int16_t slot_t;
#define SLOT_CFG I2S_STD_MSB_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO)
#endif

/* ---- I2S / codec pins (see file header) ---- */
#define I2S_BCK_IO      GPIO_NUM_21
#define I2S_WS_IO       GPIO_NUM_13
#define I2S_DO_IO       GPIO_NUM_14
#define I2S_DI_IO       GPIO_NUM_47
#define VOICE_SAMPLE_RATE 16000

/* Board revision, detected at init by probing I2C 0x18 (ES8311):
 *   V1.0 — no codec: MSM261S4030H0R digital MEMS mic on I2S DIN, data in
 *          stereo slot 1 (L/R pin high), 24-bit in bits [31:8]; NS4168
 *          digital-input amp, CTRL active HIGH.
 *   V1.1 — ES8311 codec: analog mic through the codec ADC (data in slot
 *          0, 32-bit MSB-aligned); NS4150B analog amp, enable active LOW.
 * Both revisions share the same bus: 32-bit Philips slots at 16 kHz
 * (BCLK 1.024 MHz) — the MEMS mic needs exactly 64 x fs, and the codec
 * derives its MCLK from BCLK (es8311 coeff table has {1024000, 16000}). */
#define MIC_SLOT 1          // V1.0: MEMS mic data slot
#define MIC_SLOT_V11 0      // V1.1: codec ADC data slot (verify with rxtest)

/* Set to 1 to bind DIN to the DOUT pin (internal loopback, per the IDF
 * i2s_std example) — the rxtest command then proves the whole RX path
 * without any wiring. 0 = normal (mic pin). */
#define VOICE_I2S_LOOPBACK 0

/* ---- Embedded clips (16 kHz 16-bit mono PCM, Tool/gen_clips.py) ---- */
extern const uint8_t cli_qifei[]     asm("_binary_qifei_pcm_start");
extern const uint8_t cli_qifei_end[] asm("_binary_qifei_pcm_end");
extern const uint8_t cli_tingzhi[]     asm("_binary_tingzhi_pcm_start");
extern const uint8_t cli_tingzhi_end[] asm("_binary_tingzhi_pcm_end");
extern const uint8_t cli_zuozhuan[]     asm("_binary_zuozhuan_pcm_start");
extern const uint8_t cli_zuozhuan_end[] asm("_binary_zuozhuan_pcm_end");
extern const uint8_t cli_youzhuan[]     asm("_binary_youzhuan_pcm_start");
extern const uint8_t cli_youzhuan_end[] asm("_binary_youzhuan_pcm_end");
extern const uint8_t cli_zhifei[]     asm("_binary_zhifei_pcm_start");
extern const uint8_t cli_zhifei_end[] asm("_binary_zhifei_pcm_end");
extern const uint8_t cli_lagao[]     asm("_binary_lagao_pcm_start");
extern const uint8_t cli_lagao_end[] asm("_binary_lagao_pcm_end");
extern const uint8_t cli_jiangdi[]     asm("_binary_jiangdi_pcm_start");
extern const uint8_t cli_jiangdi_end[] asm("_binary_jiangdi_pcm_end");
extern const uint8_t cli_jiangluo[]     asm("_binary_jiangluo_pcm_start");
extern const uint8_t cli_jiangluo_end[] asm("_binary_jiangluo_pcm_end");
extern const uint8_t cli_kaideng[]     asm("_binary_kaideng_pcm_start");
extern const uint8_t cli_kaideng_end[] asm("_binary_kaideng_pcm_end");
extern const uint8_t cli_guandeng[]     asm("_binary_guandeng_pcm_start");
extern const uint8_t cli_guandeng_end[] asm("_binary_guandeng_pcm_end");
extern const uint8_t cli_weishibie[]     asm("_binary_weishibie_pcm_start");
extern const uint8_t cli_weishibie_end[] asm("_binary_weishibie_pcm_end");
extern const uint8_t cli_zuopanxuan[]     asm("_binary_zuopanxuan_pcm_start");
extern const uint8_t cli_zuopanxuan_end[] asm("_binary_zuopanxuan_pcm_end");
extern const uint8_t cli_youpanxuan[]     asm("_binary_youpanxuan_pcm_start");
extern const uint8_t cli_youpanxuan_end[] asm("_binary_youpanxuan_pcm_end");

/* Automatic spoken feedback (command confirmation / "not recognized").
 * 0 = silent: the screen still shows the recognized command, but the
 * speaker stays quiet.  The console self-tests ('say', 's') call
 * voice_play() directly and are unaffected by this switch. */
#define VOICE_SPEAK_FEEDBACK 0

static void speak(int clip)
{
#if VOICE_SPEAK_FEEDBACK
    voice_play(clip);
#else
    (void)clip;
#endif
}

typedef struct {
    const uint8_t *data;
    size_t len;
} voice_clip_t;

static voice_clip_t s_clips[VOICE_CLIP_NUM];   /* filled by clips_init() —
                                                * the linker-symbol span is
                                                * not a compile-time const */

static void clips_init(void)
{
    s_clips[VOICE_CLIP_QIFEI]     = (voice_clip_t){ cli_qifei,     (size_t)(cli_qifei_end     - cli_qifei) };
    s_clips[VOICE_CLIP_TINGZHI]   = (voice_clip_t){ cli_tingzhi,   (size_t)(cli_tingzhi_end   - cli_tingzhi) };
    s_clips[VOICE_CLIP_ZUOZHUAN]  = (voice_clip_t){ cli_zuozhuan,  (size_t)(cli_zuozhuan_end  - cli_zuozhuan) };
    s_clips[VOICE_CLIP_YOUZHUAN]  = (voice_clip_t){ cli_youzhuan,  (size_t)(cli_youzhuan_end  - cli_youzhuan) };
    s_clips[VOICE_CLIP_ZHIFEI]    = (voice_clip_t){ cli_zhifei,    (size_t)(cli_zhifei_end    - cli_zhifei) };
    s_clips[VOICE_CLIP_LAGAO]     = (voice_clip_t){ cli_lagao,     (size_t)(cli_lagao_end     - cli_lagao) };
    s_clips[VOICE_CLIP_JIANGDI]   = (voice_clip_t){ cli_jiangdi,   (size_t)(cli_jiangdi_end   - cli_jiangdi) };
    s_clips[VOICE_CLIP_JIANGLUO]  = (voice_clip_t){ cli_jiangluo,  (size_t)(cli_jiangluo_end  - cli_jiangluo) };
    s_clips[VOICE_CLIP_KAIDENG]   = (voice_clip_t){ cli_kaideng,   (size_t)(cli_kaideng_end   - cli_kaideng) };
    s_clips[VOICE_CLIP_GUANDENG]  = (voice_clip_t){ cli_guandeng,  (size_t)(cli_guandeng_end  - cli_guandeng) };
    s_clips[VOICE_CLIP_WEISHIBIE] = (voice_clip_t){ cli_weishibie, (size_t)(cli_weishibie_end - cli_weishibie) };
    s_clips[VOICE_CLIP_ZUOPANXUAN] = (voice_clip_t){ cli_zuopanxuan, (size_t)(cli_zuopanxuan_end - cli_zuopanxuan) };
    s_clips[VOICE_CLIP_YOUPANXUAN] = (voice_clip_t){ cli_youpanxuan, (size_t)(cli_youpanxuan_end - cli_youpanxuan) };
}

/* ---- Command words (pinyin, MultiNet5 runtime registration) ----
 * ARM/DISARM-by-voice rules: "停止" (disarm) is allowed — it is the safe
 * direction; arming stays on K1 only (safety rule 1). */
enum {
    VCID_TAKEOFF = 1, VCID_STOP, VCID_LEFT, VCID_RIGHT, VCID_STRAIGHT,
    VCID_CLIMB, VCID_DIVE, VCID_LAND, VCID_LIGHT_ON, VCID_LIGHT_OFF,
    VCID_SPIRAL_L, VCID_SPIRAL_R,
};

typedef struct {
    int id;
    vc_cmd_t cmd;
    const char *pinyin;
    int clip;
} voice_cmd_t;

/* NOTE: mn5q8_cn command strings are lowercase pinyin WITHOUT tone
 * digits ("qi fei", not "qi3 fei1") — tone digits make the g2p lexicon
 * lookup return NULL and crash esp_mn_commands_add. */
static const voice_cmd_t s_cmds[] = {
    { VCID_TAKEOFF,   VC_CMD_TAKEOFF,  "qi fei",      VOICE_CLIP_QIFEI },
    { VCID_STOP,      VC_CMD_DISARM,   "ting zhi",    VOICE_CLIP_TINGZHI },
    { VCID_LEFT,      VC_CMD_LEFT,     "zuo zhuan",   VOICE_CLIP_ZUOZHUAN },
    { VCID_RIGHT,     VC_CMD_RIGHT,    "you zhuan",   VOICE_CLIP_YOUZHUAN },
    { VCID_STRAIGHT,  VC_CMD_STRAIGHT, "zhi fei",     VOICE_CLIP_ZHIFEI },
    { VCID_CLIMB,     VC_CMD_CLIMB,    "la gao",      VOICE_CLIP_LAGAO },
    { VCID_DIVE,      VC_CMD_DIVE,     "jiang di",    VOICE_CLIP_JIANGDI },
    { VCID_LAND,      VC_CMD_LAND,     "jiang luo",   VOICE_CLIP_JIANGLUO },
    { VCID_LIGHT_ON,  VC_CMD_LIGHT,    "kai deng",    VOICE_CLIP_KAIDENG },
    { VCID_LIGHT_OFF, VC_CMD_LIGHT,    "guan deng",   VOICE_CLIP_GUANDENG },
    { VCID_SPIRAL_L, VC_CMD_SPIRAL_L, "zuo pan xuan", VOICE_CLIP_ZUOPANXUAN },
    { VCID_SPIRAL_R, VC_CMD_SPIRAL_R, "you pan xuan", VOICE_CLIP_YOUPANXUAN },
};
#define CMD_NUM (sizeof(s_cmds) / sizeof(s_cmds[0]))

/* Numbered commands: "<number> <command>" in pinyin addresses one
 * butterfly ("yi hao qi fei" = 一号起飞). Registered for butterfly numbers
 * 1..VC_BFLY_NUMBERED with command id 100 * number + base id, so a bare
 * command (id 1..CMD_NUM) is told apart from a numbered one by / 100. */
static const char *const s_num_pinyin[VC_BFLY_NUMBERED] = { "yi hao", "er hao", "san hao" };

/* ---- Runtime state ---- */
static i2s_chan_handle_t s_i2s_rx = NULL;
static i2s_chan_handle_t s_i2s_tx = NULL;   // amp playback (NS4168 / ES8311 DAC)
static es8311_handle_t s_es8311 = NULL;     // non-NULL on the V1.1 board

/* Raw 32-bit slot -> int16 for MultiNet, per board revision. Shared by the
 * feed path and micstat so the diagnostic reports exactly what MN gets. */
static inline int16_t slot_to_mono(int32_t raw)
{
    if (s_es8311) {
        /* V1.1: codec ADC, 32-bit MSB-aligned; the codec PGA sets level */
        return (int16_t)(raw >> 16);
    }
    /* V1.0: MEMS mic, 24-bit in bits [31:8]; >>12 keeps 20 bits, then a
     * soft-knee limiter (unity below 12000, 4:1 above) so loud speech
     * never hard-clips at 32767. */
    int32_t v = raw >> 12;
    if (v > 12000)  v = 12000 + (v - 12000) / 4;
    if (v < -12000) v = -12000 + (v + 12000) / 4;
    if (v > 32767)  v = 32767;
    if (v < -32768) v = -32768;
    return (int16_t)v;
}

#define MIC_SLOT_NOW (s_es8311 ? MIC_SLOT_V11 : MIC_SLOT)

static const esp_afe_sr_iface_t *s_afe = NULL;
static esp_afe_sr_data_t *s_afe_data = NULL;
static const esp_mn_iface_t *s_mn = NULL;
static model_iface_data_t *s_mn_data = NULL;

static volatile bool s_ready = false;
static volatile bool s_ptt = false;        // listening window open
static volatile uint32_t s_ptt_opened_ms = 0;   // when the window opened (min-open timer)
static volatile bool s_speech_seen = false;
static volatile bool s_got_cmd = false;
static volatile bool s_feed_pause = false; // micstat borrows the RX channel

/* ---- Audio recorder for offline diagnosis (console: w) ----
 * Captures exactly what the AFE gets, dumps as hex after the window. */
static int16_t *s_rec = NULL;         // PSRAM capture of what AFE gets
static volatile int s_rec_len = 0;
static int s_rec_cap = 0;
static int16_t *s_rec_fecap = NULL;  // capture of AFE output (post-NS)
static volatile int s_rec_felen = 0;

/* ---- Offline MN replay: feed the last recording straight to
 * MultiNet (bypasses mic/AFE/PTT timing). Console: q ---- */
static volatile bool s_replay = false;

static void replay_task(void *arg)
{
    (void)arg;
    /* Give the console a moment to return, then run the recognition. */
    vTaskDelay(pdMS_TO_TICKS(300));

    if (!s_rec || s_rec_len == 0) {
        printf("replay: nothing recorded (use w first)\n");
        vTaskDelete(NULL);
        return;
    }
    printf("replay: %d samples into MultiNet...\n", s_rec_len);

    int chunk = s_mn->get_samp_chunksize(s_mn_data);
    int chunk_num = s_mn->get_samp_chunknum(s_mn_data);
    if (chunk_num <= 0) chunk_num = 1;   // MN5 doesn't support this API
    printf("replay: chunk=%d chunk_num=%d samp_rate=%d\n",
           chunk, chunk_num, s_mn->get_samp_rate(s_mn_data));
    esp_mn_commands_print();          // linked list: what we registered
    s_mn->print_active_speech_commands(s_mn_data);  // what the model sees
    s_mn->clean(s_mn_data);

    /* The MN iface takes `chunk_num` consecutive chunks per detect call
     * (e.g. 2 x 512 samples = 64 ms). */
    int16_t *frame = malloc(chunk * chunk_num * sizeof(int16_t));
    for (int off = 0; off + chunk * chunk_num <= s_rec_len; off += chunk * chunk_num) {
        memcpy(frame, s_rec + off, chunk * chunk_num * sizeof(int16_t));
        esp_mn_state_t st = s_mn->detect(s_mn_data, frame);
        if (st == ESP_MN_STATE_DETECTED) {
            esp_mn_results_t *r = s_mn->get_results(s_mn_data);
            printf("replay: DETECTED id=%d prob=%d\n", r->command_id[0], (int)r->prob[0]);
            vTaskDelete(NULL);
            return;
        }
    }
    printf("replay: no match\n");
    vTaskDelete(NULL);
}

void voice_replay(void)
{
    xTaskCreate(replay_task, "replay", 8192, NULL, 5, NULL);
}

/* Feed the embedded TTS "qi fei" clip directly to MultiNet — bypasses
 * the entire mic chain. If this fails, the problem is model/phoneme
 * level; if it succeeds, it's mic audio quality. Console: e */
static void clip_replay_task(void *arg)
{
    (void)arg;
    vTaskDelay(pdMS_TO_TICKS(300));

    const voice_clip_t *c = &s_clips[VOICE_CLIP_QIFEI];
    int total = c->len / 2;             // int16 samples
    printf("clipreplay: %d samples of TTS 'qi fei' into MN\n", total);

    int chunk = s_mn->get_samp_chunksize(s_mn_data);
    s_mn->clean(s_mn_data);
    const int16_t *src = (const int16_t *)c->data;
    for (int off = 0; off + chunk <= total; off += chunk) {
        esp_mn_state_t st = s_mn->detect(s_mn_data, (int16_t *)(src + off));
        if (st == ESP_MN_STATE_DETECTED) {
            esp_mn_results_t *r = s_mn->get_results(s_mn_data);
            printf("clipreplay: DETECTED id=%d prob=%d\n",
                   r->command_id[0], (int)r->prob[0]);
            vTaskDelete(NULL);
            return;
        }
        vTaskDelay(pdMS_TO_TICKS(10));   // ~ real-time pace
    }
    printf("clipreplay: no match\n");
    vTaskDelete(NULL);
}

void voice_clip_replay(void)
{
    xTaskCreate(clip_replay_task, "clip_rep", 8192, NULL, 5, NULL);
}

/* ---- Speaker playback ----
 * REVIVED on V1.0: the NS4168 is a digital-input class-D amp that takes
 * raw I2S (no codec needed — the earlier "V1.0 cannot play" verdict was
 * drawn from the broken dual-simplex pin-routing conflict, not from the
 * hardware). Full-duplex I2S keeps BCK running always; the amp enable
 * (XL9555 P05) is toggled around the data so the speaker is silent
 * between clips. Clips are 16-bit mono; each sample is shifted into the
 * top 16 bits of both 32-bit stereo slots. */
void voice_play(int clip)
{
    if (clip < 0 || clip >= VOICE_CLIP_NUM || !s_clips[clip].data) return;
    if (!s_i2s_tx) return;
    /* No s_ptt guard: announcing always happens after the window is
     * closed by its callers, and the 's' loopback self-test deliberately
     * plays into an open window. */

    const voice_clip_t *c = &s_clips[clip];
    const int16_t *pcm = (const int16_t *)c->data;
    int n_samples = c->len / 2;
    int frame = 256;                   // 256 frames per write (16 ms audio)
    int32_t *buf = malloc(frame * 2 * sizeof(int32_t));
    if (!buf) return;

    xl9555_set_speaker(true);          // amp on (V1.0 NS4168: active high)

    for (int off = 0; off < n_samples; off += frame) {
        int n = n_samples - off < frame ? n_samples - off : frame;
        for (int i = 0; i < n; i++) {
            int32_t s = (int32_t)pcm[off + i] << 16;
            buf[i * 2]     = s;   // L slot
            buf[i * 2 + 1] = s;   // R slot
        }
        size_t wrote = 0;
        esp_err_t r = i2s_channel_write(s_i2s_tx, buf, n * 2 * sizeof(int32_t),
                                        &wrote, pdMS_TO_TICKS(500));
        if (r != ESP_OK || wrote < n * 2 * sizeof(int32_t)) {
            ESP_LOGW(TAG, "clip write stopped: %s (%u/%u B)",
                     esp_err_to_name(r), (unsigned)wrote,
                     (unsigned)(n * 2 * sizeof(int32_t)));
            break;
        }
    }

    /* Let the DMA drain the queued tail before muting the amp — up to
     * desc_num * buf_size of audio may still be in flight (~90 ms). */
    vTaskDelay(pdMS_TO_TICKS(150));
    xl9555_set_speaker(false);
    free(buf);
}

/* ---- Recognition tasks ---- */

static void handle_detected(int id);   // fwd decl (defined below)

static void feed_task(void *arg)
{
    (void)arg;
    int chunk_mn = s_mn->get_samp_chunksize(s_mn_data);    // MN samples/frame
    slot_t *stereo = malloc(chunk_mn * 2 * sizeof(slot_t));
    int16_t *mono = malloc(chunk_mn * sizeof(int16_t));
    if (!stereo || !mono) {
        ESP_LOGE(TAG, "feed buffers alloc failed");
        vTaskDelete(NULL);
        return;
    }
    size_t need = chunk_mn * 2 * sizeof(slot_t);
    ESP_LOGI(TAG, "feed->MN direct: chunk=%d samples, %u bytes/frame",
             chunk_mn, (unsigned)need);

    /* Mic → software gain → MN.detect() directly (AFE bypassed).
     * The K2 button is the speech boundary — no VAD needed. */
    uint32_t last_stall_log = 0;
    static size_t have = 0;
    uint32_t rate_bytes = 0;
    uint32_t rate_last = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
    while (1) {
        if (s_feed_pause) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        size_t n = 0;
        esp_err_t r = i2s_channel_read(s_i2s_rx, (uint8_t *)stereo + have,
                                       need - have, &n, pdMS_TO_TICKS(100));
        if (n > 0) {
            have += n;   // partial reads (TIMEOUT with n>0) still carry data
            rate_bytes += n;
        } else {
            uint32_t now = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
            if (now - last_stall_log >= 10000) {
                last_stall_log = now;
                ESP_LOGW(TAG, "i2s read stall: %s, have %u/%u B",
                         esp_err_to_name(r), (unsigned)have, (unsigned)need);
            }
            vTaskDelay(pdMS_TO_TICKS(10));
        }
        /* Throughput diagnostics: bytes/sec consumed, per PTT state.
         * Prints 1 line/s so the serial log shows the real data rate. */
        if (r == ESP_OK || n > 0) {
            uint32_t now2 = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
            if (now2 - rate_last >= 1000) {
                ESP_LOGI(TAG, "i2s rate: %u B/s (%s)", (unsigned)rate_bytes,
                         s_ptt ? "PTT" : "idle");
                rate_bytes = 0;
                rate_last = now2;
            }
        }

        if (have < need) continue;
        have = 0;

        /* Convert + software gain (same as before) */
        static int meter_cnt = 0;
        int32_t pk1 = 0;
        for (int i = 0; i < chunk_mn; i++) {
            mono[i] = slot_to_mono(stereo[i * 2 + MIC_SLOT_NOW]);
            int32_t a = abs((int)mono[i]);
            if (a > pk1) pk1 = a;
        }

        /* Recording (if armed) */
        if (s_rec && s_ptt && s_rec_len < s_rec_cap) {
            int n2 = chunk_mn;
            if (s_rec_len + n2 > s_rec_cap) n2 = s_rec_cap - s_rec_len;
            memcpy(s_rec + s_rec_len, mono, n2 * sizeof(int16_t));
            s_rec_len += n2;
        }

        /* Meter + speech detection (simple energy threshold) */
        if (s_ptt) {
            if (pk1 > 800) s_speech_seen = true;
            if (++meter_cnt >= 32) {
                meter_cnt = 0;
                ESP_LOGI(TAG, "mic peak: %ld", (long)pk1);
            }

            /* Direct MN detect */
            esp_mn_state_t st = s_mn->detect(s_mn_data, mono);
            if (st == ESP_MN_STATE_DETECTED) {
                esp_mn_results_t *r = s_mn->get_results(s_mn_data);
                if (r->command_id[0] > 0) {
                    handle_detected(r->command_id[0]);
                }
            }
        } else {
            meter_cnt = 0;
        }
    }
}

/* ---- Audio recorder dump (definitions above feed_task) ---- */
static void rec_dump_task(void *arg)
{
    (void)arg;
    /* Wait for the PTT window to close */
    while (s_ptt) vTaskDelay(pdMS_TO_TICKS(100));
    vTaskDelay(pdMS_TO_TICKS(200));

    /* Hex dumps disabled: the CH343 auto-resets the board when the
     * serial port closes, so cross-session dumps are unusable, and
     * the 90 s of printf floods shred concurrent output. Offline
     * spectral analysis is complete — keep only the summary + the
     * buffer for the 'q' replay. */
    printf("REC done: input %d samples, afe-out %d samples (use q)\n",
           s_rec_len, s_rec_felen);
    vTaskDelete(NULL);
}

void voice_record_once(void)
{
    if (!s_ready) {
        printf("record: voice not ready\n");
        return;
    }
    if (s_rec) {
        printf("record: already running\n");
        return;
    }
    if (s_rec) {
        free(s_rec);
        s_rec = NULL;
        s_rec_len = 0;
    }
    s_rec_felen = 0;
    if (!s_rec_fecap) {
        s_rec_fecap = heap_caps_malloc(120000 * sizeof(int16_t), MALLOC_CAP_SPIRAM);
    }
    if (!s_rec_fecap) {
        printf("record: fecap alloc failed (continuing without)\n");
    }
    s_rec_cap = 120000;                // 7.5 s @ 16 kHz (fills the 8 s window)
    s_rec = malloc(s_rec_cap * sizeof(int16_t));
    if (!s_rec) {
        s_rec = heap_caps_malloc(s_rec_cap * sizeof(int16_t), MALLOC_CAP_SPIRAM);
    }
    if (!s_rec) {
        printf("record: alloc failed\n");
        s_rec_cap = 0;
        return;
    }
    s_rec_len = 0;
    /* NOTE: no audible beep — this board's V1.0 audio layout cannot
     * produce a proper tone through the amp (the earlier 'r' click was
     * electrical crosstalk, not sound; the user hears nothing).
     * Sync cue = the screen: "聆听中..." appears when the window opens. */
    voice_ptt_once(8000);
    xTaskCreate(rec_dump_task, "rec_dump", 8192, NULL, 5, NULL);
    printf("record: WATCH THE SCREEN for 聆听中, then speak\n");
}

static void handle_detected(int id)
{
    /* 100 * butterfly number + base command id; a bare command has number 0. */
    int number = id / 100;
    int base_id = id % 100;
    const voice_cmd_t *m = NULL;
    for (size_t i = 0; i < CMD_NUM; i++) {
        if (s_cmds[i].id == base_id) { m = &s_cmds[i]; break; }
    }
    if (!m) {
        ESP_LOGW(TAG, "unknown command id %d", id);
        speak(VOICE_CLIP_WEISHIBIE);
        return;
    }

    /* Close the listening window first: the announce clip plays on the
     * same I2S port right after. */
    s_got_cmd = true;
    s_ptt = false;
    ui_voice_listening(false);
    s_mn->clean(s_mn_data);

    /* A numbered command needs that butterfly online; a bare one goes to all. */
    int slot = VC_TARGET_ALL;
    if (number > 0) {
        if (vc_link_slot_for_number(number) < 0) {
            ESP_LOGW(TAG, "HEARD id=%d -> %d号 %s: butterfly not connected", id, number,
                     vc_cmd_name(m->cmd));
            ui_show_reject(number);
            return;
        }
        slot = number - 1;               // numbered slots are fixed by index
    }

    if (number > 0) {
        ESP_LOGI(TAG, "HEARD id=%d -> %d号 %s", id, number, vc_cmd_name(m->cmd));
    } else {
        ESP_LOGI(TAG, "HEARD id=%d -> [全体] %s", id, vc_cmd_name(m->cmd));
    }

    /* Let the engine tick once so mirrored stick state (light level)
     * is fresh — same trick as the console path. */
    vTaskDelay(pdMS_TO_TICKS(25));
    if (vc_engine_execute(m->cmd, slot)) {
        ui_show_cmd(m->cmd, slot);
        speak(m->clip);              // spoken confirmation through NS4168
    } else {
        /* Refusal reasons: offline (already shown) or not armed — tell the
         * pilot which key to press, on the screen's status line. */
        if (m->cmd == VC_CMD_TAKEOFF || m->cmd == VC_CMD_ARM ||
            m->cmd == VC_CMD_CLIMB || m->cmd == VC_CMD_DIVE ||
            m->cmd == VC_CMD_LAND || m->cmd == VC_CMD_LEFT ||
            m->cmd == VC_CMD_RIGHT || m->cmd == VC_CMD_SPIRAL_L ||
            m->cmd == VC_CMD_SPIRAL_R) {
            ui_show_notice("未解锁 请先按K1");
        }
    }
}

static void detect_task(void *arg)
{
    (void)arg;
    while (1) {
        /* Keep the AFE output consumed even when idle (its internal
         * task must never run dry — see feed_task). MultiNet detect
         * runs only inside the push-to-talk window. */
        afe_fetch_result_t *res = s_afe->fetch(s_afe_data);
        if (!res || res->ret_value != ESP_OK || !res->data) continue;
        if (!s_ptt) continue;
        if (res->vad_state == VAD_SPEECH) s_speech_seen = true;

        /* Diagnostic: capture what the AFE hands to MN (post-NS/AGC). */
        if (s_rec_fecap && s_rec_felen + 512 <= 120000) {
            int n = res->data_size / (int)sizeof(int16_t);
            if (n > 512) n = 512;
            if (n > 0) {
                memcpy(s_rec_fecap + s_rec_felen, res->data, n * sizeof(int16_t));
                s_rec_felen += n;
            }
        }

        esp_mn_state_t st = s_mn->detect(s_mn_data, res->data);
        if (st == ESP_MN_STATE_DETECTED) {
            esp_mn_results_t *r = s_mn->get_results(s_mn_data);
            if (r->command_id[0] > 0) {
                handle_detected(r->command_id[0]);
            } else {
                ESP_LOGW(TAG, "detected but no command");
                s_got_cmd = true;
                s_ptt = false;
                ui_voice_listening(false);
                s_mn->clean(s_mn_data);
                speak(VOICE_CLIP_WEISHIBIE);
            }
        }
    }
}
/* ---- PTT control ---- */

static volatile bool s_ptt_close_pending = false;

/* Close the window 700 ms after release: MultiNet's end-point detector
 * needs trailing silence to fire, so the user can let go the moment they
 * finish speaking instead of holding through the silence. The window also
 * never closes before PTT_MIN_OPEN_MS since it opened: a quick tap is a
 * whole utterance these days (K2 is talk on any press), and closing early
 * cut the word's tail so short presses never recognized. */
#define PTT_MIN_OPEN_MS 1500

static void ptt_close_task(void *arg)
{
    uint32_t opened_at = (uint32_t)(uintptr_t)arg;
    /* 1. Keep the window open for the minimum utterance time. */
    while ((uint32_t)((uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS) - opened_at)
           < PTT_MIN_OPEN_MS) {
        if (!s_ptt) break;                 // detected: already closed
        vTaskDelay(pdMS_TO_TICKS(10));
    }
    /* 2. Grace window after release (re-press inside it keeps listening). */
    for (int i = 0; i < 70; i++) {
        if (!s_ptt_close_pending) break;   // re-pressed: keep listening
        if (!s_ptt) break;                 // detected: already closed
        vTaskDelay(pdMS_TO_TICKS(10));
    }
    s_ptt_close_pending = false;
    if (!s_ptt) {
        vTaskDelete(NULL);                 // handle_detected won the race
        return;
    }
    s_ptt = false;
    ui_voice_listening(false);
    if (s_speech_seen && !s_got_cmd) {
        ESP_LOGW(TAG, "speech but no command matched");
        speak(VOICE_CLIP_WEISHIBIE);
    }
    vTaskDelete(NULL);
}

void voice_ptt_start(void)
{
    if (!s_ready) {
        ESP_LOGW(TAG, "PTT ignored: voice not ready (init failed?)");
        return;
    }
    if (s_ptt) {
        s_ptt_close_pending = false;       // pressed again inside grace
        return;
    }
    s_mn->clean(s_mn_data);
    s_speech_seen = false;
    s_got_cmd = false;
    s_ptt = true;
    s_ptt_opened_ms = (uint32_t)(xTaskGetTickCount() * portTICK_PERIOD_MS);
    ui_voice_listening(true);
    ESP_LOGI(TAG, "listening...");
}

void voice_ptt_stop(void)
{
    if (!s_ptt) return;
    if (s_ptt_close_pending) return;       // already closing
    s_ptt_close_pending = true;
    xTaskCreate(ptt_close_task, "ptt_close", 3072,
                (void *)(uintptr_t)s_ptt_opened_ms, 5, NULL);
}

/* Remote/self test: open the listening window for `ms`, then close it.
 * Lets the serial console drive a recognition test (play a clip with
 * 's' while this window is open — the mic hears the speaker). */
static void ptt_once_task(void *arg)
{
    vTaskDelay(pdMS_TO_TICKS((uint32_t)arg));
    voice_ptt_stop();
    vTaskDelete(NULL);
}

void voice_ptt_once(uint32_t ms)
{
    voice_ptt_start();
    xTaskCreate(ptt_once_task, "ptt_once", 2048, (void *)ms, 5, NULL);
}

bool voice_ready(void)
{
    return s_ready;
}

/* Quiet diagnostics: stats over ~120 ms of mic data (no tone). Tells
 * DC offset (mean) vs real swing (min/max). Console: m */
void voice_micstat(void)
{
    if (!s_i2s_rx) {
        printf("micstat: i2s not initialized\n");
        return;
    }
    slot_t *buf = malloc(4096);
    if (!buf) return;

    s_feed_pause = true;               // keep feed_task off the channel
    vTaskDelay(pdMS_TO_TICKS(200));
    int32_t sum = 0, mn_ = INT32_MAX, mx = INT32_MIN;
    int n_samples = 0;
    int32_t first[16] = {0};
    for (int rd = 0; rd < 4; rd++) {
        size_t n = 0;
        if (i2s_channel_read(s_i2s_rx, buf, 4096, &n, pdMS_TO_TICKS(200)) != ESP_OK) continue;
        int frames = (int)(n / (2 * sizeof(slot_t)));
        for (int i = 0; i < frames; i++) {
            int32_t v = slot_to_mono(buf[i * 2 + MIC_SLOT_NOW]);
            sum += v;
            if (v < mn_) mn_ = v;
            if (v > mx) mx = v;
            if (n_samples < 16) first[n_samples] = v;
            n_samples++;
        }
    }
    if (n_samples == 0) {
        printf("micstat: no data\n");
    } else {
        printf("micstat: n=%d mean=%ld min=%ld max=%ld\n",
               n_samples, (long)(sum / n_samples), (long)mn_, (long)mx);
        printf("micstat first16:");
        for (int i = 0; i < 16 && i < n_samples; i++) printf(" %ld", (long)first[i]);
        printf("\n");
    }
    s_feed_pause = false;              // hand the channel back
    free(buf);
}
void voice_rxtest(void)
{
    /* RX-only diagnostic (no TX in the simplex setup): reads 20 frames
     * of mic data and reports per-slot peaks. */
    if (!s_i2s_rx) {
        printf("rxtest: i2s not initialized\n");
        return;
    }
    slot_t *buf = malloc(2048);
    if (!buf) {
        printf("rxtest: alloc failed\n");
        return;
    }
    s_feed_pause = true;
    vTaskDelay(pdMS_TO_TICKS(100));

    printf("rxtest: DIN=IO47 slot=%dbit, reading mic ~2 s\n",
           (int)(sizeof(slot_t) * 8));
    for (int k = 0; k < 20; k++) {
        size_t n = 0;
        esp_err_t r = i2s_channel_read(s_i2s_rx, buf, 2048, &n, pdMS_TO_TICKS(150));
        int32_t pk0 = 0, pk1 = 0;
        int frames = (int)(n / (2 * sizeof(slot_t)));
        for (int i = 0; i < frames; i++) {
#if VOICE_SLOT_32BIT
            int32_t a = abs((int)(buf[i * 2] >> 16));
            int32_t b = abs((int)(buf[i * 2 + 1] >> 16));
#else
            int32_t a = abs((int)buf[i * 2]);
            int32_t b = abs((int)buf[i * 2 + 1]);
#endif
            if (a > pk0) pk0 = a;
            if (b > pk1) pk1 = b;
        }
        printf("rxtest: r=%s n=%u pk0=%ld pk1=%ld\n",
               esp_err_to_name(r), (unsigned)n, (long)pk0, (long)pk1);
    }
    s_feed_pause = false;
    free(buf);
    printf("rxtest done\n");
}

/* ---- Init ---- */

static esp_err_t i2s_audio_init(int i2c_port)
{
    /* V1.0 audio layout: no codec, I2S bus only. i2c_port unused — the
     * XL9555 speaker enable goes through the bsp, which owns the bus. */
    (void)i2c_port;

    /* RX-simplex proved the mic path; but the amp shares the same BCK/WS
     * nets, and the GPIO matrix routes ONE signal per pin: a second
     * simplex TX channel would re-route IO21 away from the RX clock and
     * kill the mic (this is what yesterday's "TX idling stalls RX" really
     * was). The supported topology is full-duplex: one call takes both
     * channels, TX is the clock master and stays enabled with
     * auto_clear=true (silence between clips, BCK never stops — the
     * 64x-fs MEMS mic needs a continuous clock). Both slots 32-bit
     * Philips: the mic needs 64x-fs, the NS4168 reads the first 16 bits
     * of each slot, MSB-first — both devices happy on one bus. */
    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.auto_clear = true;
    esp_err_t ret = i2s_new_channel(&chan_cfg, &s_i2s_tx, &s_i2s_rx);
    if (ret != ESP_OK) return ret;

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(VOICE_SAMPLE_RATE),
        .slot_cfg = SLOT_CFG,
        .gpio_cfg = {
            .mclk = I2S_GPIO_UNUSED,
            .bclk = I2S_BCK_IO,
            .ws   = I2S_WS_IO,
            .dout = I2S_DO_IO,
            .din  = I2S_DI_IO,
            .invert_flags = { .mclk_inv = false, .bclk_inv = false, .ws_inv = false },
        },
    };

    /* TX and RX must share the clock chain, so init the TX side with the
     * same config first (full-duplex bind), then RX. */
    ret = i2s_channel_init_std_mode(s_i2s_tx, &std_cfg);
    if (ret != ESP_OK) return ret;
    ret = i2s_channel_init_std_mode(s_i2s_rx, &std_cfg);
    if (ret != ESP_OK) return ret;

    ret = i2s_channel_enable(s_i2s_tx);
    if (ret != ESP_OK) return ret;
    ret = i2s_channel_enable(s_i2s_rx);
    if (ret != ESP_OK) return ret;

    xl9555_set_speaker(false);
    return ESP_OK;
}

/* ---- Board-revision detection ----
 * Probe I2C 0x18: ACK = ES8311 codec = V1.1 board (analog mic + NS4150B,
 * speaker enable active LOW). No ACK = V1.0 board (digital MEMS mic +
 * NS4168, enable active HIGH). The I2S bus is identical for both. */
static esp_err_t board_detect_init(int i2c_port)
{
    uint8_t v;
    esp_err_t r = i2c_master_read_from_device(i2c_port, 0x18, &v, 1, pdMS_TO_TICKS(50));
    if (r != ESP_OK) {
        ESP_LOGI(TAG, "board: V1.0 (no codec) — MEMS mic slot%d, NS4168 amp", MIC_SLOT);
        return ESP_OK;
    }

    /* V1.1: bring up the codec. MCLK is derived from BCLK (no MCLK pin on
     * the board), so the resolution must be 32 to land on the codec's
     * {1024000 Hz, 16 kHz} coefficient row — which is exactly our bus. */
    s_es8311 = es8311_create(i2c_port, ES8311_ADDRRES_0);
    if (!s_es8311) {
        ESP_LOGE(TAG, "es8311_create failed");
        return ESP_FAIL;
    }
    const es8311_clock_config_t es_clk = {
        .mclk_inverted = false,
        .sclk_inverted = false,
        .mclk_from_mclk_pin = false,
        .mclk_frequency = VOICE_SAMPLE_RATE * 64,   // informational (BCLK)
        .sample_frequency = VOICE_SAMPLE_RATE,
    };
    esp_err_t ret = es8311_init(s_es8311, &es_clk, ES8311_RESOLUTION_32, ES8311_RESOLUTION_32);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "es8311_init failed: %s", esp_err_to_name(ret));
        return ret;
    }
    ret = es8311_microphone_config(s_es8311, false);          // analog electret mic
    if (ret != ESP_OK) ESP_LOGW(TAG, "mic config: %s", esp_err_to_name(ret));
    ret = es8311_microphone_gain_set(s_es8311, ES8311_MIC_GAIN_24DB);
    if (ret != ESP_OK) ESP_LOGW(TAG, "mic gain: %s", esp_err_to_name(ret));
    ret = es8311_voice_volume_set(s_es8311, 80, NULL);
    if (ret != ESP_OK) ESP_LOGW(TAG, "volume: %s", esp_err_to_name(ret));
    ret = es8311_voice_mute(s_es8311, false);                  // DAC unmute
    if (ret != ESP_OK) ESP_LOGW(TAG, "unmute: %s", esp_err_to_name(ret));

    ESP_LOGI(TAG, "board: V1.1 (ES8311 codec) — mic slot%d via codec, NS4150B amp", MIC_SLOT_V11);
    return ESP_OK;
}

/* Console: v — dump codec registers (V1.1) and the amp-enable pin, for
 * playback bring-up: mute bits (0x31), volume (0x32), DAC power (0x12/13),
 * SDP format (0x09/0x0A), clock dividers. */
void voice_codec_dump(void)
{
    printf("amp enable pin P05 = %d (V1.1: 0=on; V1.0: 1=on)\n",
           xl9555_pin_read(XL9555_PIN_SPK_CTRL));
    if (!s_es8311) {
        printf("codec: none (V1.0 board)\n");
        return;
    }
    es8311_register_dump(s_es8311);
}

esp_err_t voice_init(int i2c_port)
{
    clips_init();

    esp_err_t ret = i2s_audio_init(i2c_port);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "audio init failed: %s", esp_err_to_name(ret));
        return ret;
    }

    ret = board_detect_init(i2c_port);
    if (ret != ESP_OK) {
        ESP_LOGE(TAG, "board audio init failed: %s", esp_err_to_name(ret));
        return ret;
    }

    srmodel_list_t *models = esp_srmodel_init("model");
    if (!models || models->num == 0) {
        ESP_LOGE(TAG, "no models in 'model' partition (idf.py flash must flash srmodels.bin)");
        return ESP_FAIL;
    }

    /* AFE bypassed entirely: MN gets mic data directly from feed_task.
     * No AFE = no internal task = no watchdog starvation = no I2S
     * delivery instability. The K2 button is the speech boundary. */

    char *mn_name = esp_srmodel_filter(models, ESP_MN_PREFIX, ESP_MN_CHINESE);
    if (!mn_name) {
        ESP_LOGE(TAG, "no chinese multinet model");
        return ESP_FAIL;
    }
    ESP_LOGI(TAG, "MultiNet model: %s", mn_name);
    s_mn = esp_mn_handle_from_name(mn_name);
    if (!s_mn) {
        ESP_LOGE(TAG, "multinet handle failed");
        return ESP_FAIL;
    }
    s_mn_data = s_mn->create(mn_name, 6000);   // 6 s max utterance
    if (!s_mn_data) {
        ESP_LOGE(TAG, "multinet create failed");
        return ESP_FAIL;
    }
    /* Default trigger threshold is strict; our mic signal is modest —
     * accept moderate-confidence matches (0..0.9999). */
    /* 0.45: fires earlier on the confidence curve — the user judges the
     * recognizer by response latency, and a rare false accept on 10
     * distinct command words is an acceptable trade. */
    s_mn->set_det_threshold(s_mn_data, 0.45f);

    esp_mn_commands_alloc(s_mn, s_mn_data);
    for (size_t i = 0; i < CMD_NUM; i++) {
        esp_mn_commands_add(s_cmds[i].id, s_cmds[i].pinyin);
    }
    for (int n = 1; n <= VC_BFLY_NUMBERED; n++) {
        for (size_t i = 0; i < CMD_NUM; i++) {
            char phrase[48];
            snprintf(phrase, sizeof(phrase), "%s %s", s_num_pinyin[n - 1], s_cmds[i].pinyin);
            esp_mn_commands_add(n * 100 + s_cmds[i].id, phrase);
        }
    }
    esp_mn_error_t *err = esp_mn_commands_update();
    if (err != NULL) {
        ESP_LOGE(TAG, "esp_mn_commands_update failed");
        return ESP_FAIL;
    }

    if (xTaskCreate(feed_task, "voice_feed", 6144, NULL, 5, NULL) != pdPASS) {
        return ESP_ERR_NO_MEM;
    }

    s_ready = true;
    ESP_LOGI(TAG, "voice ready: PTT on K2 hold, %d command words (%d per butterfly)",
             (int)CMD_NUM * (1 + VC_BFLY_NUMBERED), (int)CMD_NUM);
    return ESP_OK;
}
