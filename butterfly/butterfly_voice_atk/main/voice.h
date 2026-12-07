#ifndef VC_VOICE_H
#define VC_VOICE_H

#include <stdbool.h>
#include "esp_err.h"

/**
 * Push-to-talk voice recognition (phase 3).
 *
 * Pipeline: ES8311 mic (I2S RX) -> AFE (WebRTC NS + VAD, no WakeNet —
 * we do push-to-talk) -> MultiNet5 Chinese command words -> exec.
 * The recognized command is shown on the screen; spoken confirmation is
 * disabled (see VOICE_SPEAK_FEEDBACK in voice.c).
 *
 * Interaction: hold K2 to talk, release to end. Recognition fires when
 * MultiNet detects the end of the utterance (short silence while still
 * holding); the matched command is executed and announced.
 */
esp_err_t voice_init(int i2c_port);

/** Start listening (K2 held >= 600 ms). Safe to call repeatedly. */
void voice_ptt_start(void);

/** Stop listening (K2 released). Speech heard but no command matched is
 *  reported on the screen (no audio). */
void voice_ptt_stop(void);

/** Open the listening window for `ms` milliseconds, then auto-close
 *  (console 'p' — remote recognition self-test). */
void voice_ptt_once(uint32_t ms);

/** True after a successful voice_init. */
bool voice_ready(void);

/* ---- Spoken feedback clips (16 kHz PCM embedded at build time) ---- */
enum {
    VOICE_CLIP_QIFEI, VOICE_CLIP_TINGZHI, VOICE_CLIP_ZUOZHUAN,
    VOICE_CLIP_YOUZHUAN, VOICE_CLIP_ZHIFEI, VOICE_CLIP_LAGAO,
    VOICE_CLIP_JIANGDI, VOICE_CLIP_JIANGLUO, VOICE_CLIP_KAIDENG,
    VOICE_CLIP_GUANDENG, VOICE_CLIP_WEISHIBIE,
    VOICE_CLIP_ZUOPANXUAN, VOICE_CLIP_YOUPANXUAN, VOICE_CLIP_NUM,
};

/**
 * Speak one clip through the on-board speaker (blocking, ~1 s).
 * Test from the console with:  say
 */
void voice_play(int clip);

/**
 * I2S RX path self-test: plays a tone and prints what the RX side
 * receives (bytes + per-slot peaks). Console:  rxtest
 */
void voice_rxtest(void);

/**
 * Quiet mic statistics (mean/min/max + first samples) — DC offset
 * diagnostic. Console: m
 */
void voice_micstat(void);

/**
 * Record ~3 s of exactly-what-the-AFE-gets audio during an 8 s PTT
 * window and dump it as hex (offline analysis). Console: w
 */
void voice_record_once(void);

/**
 * Feed the last recording straight into MultiNet, bypassing the
 * mic/AFE/PTT chain — separates audio quality from timing logic.
 * Console: q
 */
void voice_replay(void);

/**
 * Feed the embedded TTS "qi fei" clip directly into MultiNet — the
 * cleanest possible input. Console: e
 */
void voice_clip_replay(void);

/**
 * Dump codec registers (V1.1) and the amp-enable pin. Console: v
 */
void voice_codec_dump(void);


#endif // VC_VOICE_H
