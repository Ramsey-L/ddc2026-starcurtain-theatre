#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Generate voice feedback clips for the controller speaker.

Uses the Windows SAPI voice "Microsoft Huihui" (zh-CN) to synthesize each
phrase as 16 kHz / 16-bit / mono WAV, then strips the header into raw PCM
files under main/clips/ for EMBED_FILES.

Run:  python Tool/gen_clips.py
"""
import os
import subprocess
import sys
import wave

OUT_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "main", "clips"))

# (file stem, spoken text) — the command confirmations + failure notice.
CLIPS = [
    ("qifei",    "起飞"),
    ("tingzhi",  "停止"),
    ("zuozhuan", "左转"),
    ("youzhuan", "右转"),
    ("zuopanxuan", "左盘旋"),
    ("youpanxuan", "右盘旋"),
    ("zhifei",   "直飞"),
    ("lagao",    "拉高"),
    ("jiangdi",  "降低"),
    ("jiangluo", "降落"),
    ("kaideng",  "开灯"),
    ("guandeng", "关灯"),
    ("weishibie", "未识别"),
]

VOICE = "Microsoft Huihui Desktop"

PS_TEMPLATE = (
    "Add-Type -AssemblyName System.Speech;"
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
    "$s.SelectVoice('{voice}');"
    "$s.Rate = 1;"
    "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo"
    "(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,"
    " [System.Speech.AudioFormat.AudioChannel]::Mono);"
    "$s.SetOutputToWaveFile('{wav}', $fmt);"
    "$s.Speak('{text}'); $s.Dispose()"
)


def synth_wav(wav_path, text):
    cmd = ["powershell", "-NoProfile", "-Command",
           PS_TEMPLATE.format(voice=VOICE, wav=wav_path, text=text)]
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    if r.returncode != 0 or not os.path.exists(wav_path):
        raise SystemExit("TTS failed for %r: %s" % (text, r.stderr.decode("gbk", "ignore")))


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    total = 0
    for stem, text in CLIPS:
        wav_path = os.path.join(OUT_DIR, stem + ".wav")
        pcm_path = os.path.join(OUT_DIR, stem + ".pcm")
        synth_wav(wav_path, text)
        with wave.open(wav_path, "rb") as w:
            assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2, \
                "%s: unexpected format %s/%s/%s" % (stem, w.getframerate(), w.getnchannels(), w.getsampwidth())
            frames = w.readframes(w.getnframes())
        with open(pcm_path, "wb") as f:
            f.write(frames)
        os.remove(wav_path)
        total += len(frames)
        print("%-10s %-8s %5.2f s  %6d B" % (stem, text, len(frames) / 32000.0, len(frames)))
    print("total %d B (%.0f KB) -> %s" % (total, total / 1024.0, OUT_DIR))
    print("\nCMake EMBED_FILES entries:")
    for stem, _ in CLIPS:
        print('    "clips/%s.pcm"' % stem)


if __name__ == "__main__":
    main()
