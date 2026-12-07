"""Compose three original 48-second stereo tracks and beat-aligned HTTP plans."""
import json
from pathlib import Path
import wave

import numpy as np

ROOT = Path(__file__).resolve().parent
SR = 32000
DURATION = 48
SETTINGS = [
    ('gentle', '微风花园', 80, 16, ['RELAXED_SWING', 'RHYTHMIC_SWING', 'RELAXED_SWING', 'RHYTHMIC_SWING']),
    ('playful', '发条野餐', 100, 20, ['RHYTHM', 'TWIST_BUTT', 'RHYTHM', 'RHYTHMIC_SWING', 'TWIST_BUTT']),
    ('energetic', '霓虹小爪', 120, 24, ['RHYTHMIC_SWING', 'ROCKYOU', 'TWIST_BUTT', 'RHYTHM', 'ROCKYOU', 'RHYTHMIC_SWING']),
]


def note_frequency(midi):
    return 440 * 2 ** ((midi - 69) / 12)


def compose(style, bpm, bars):
    rng = np.random.default_rng({'gentle': 71, 'playful': 82, 'energetic': 93}[style])
    mix = np.zeros((int(SR * DURATION), 2), dtype=np.float64)
    beat = 60 / bpm

    def add(start, sound, level=1, pan=0):
        offset = int(start * SR)
        if offset >= len(mix):
            return
        sound = sound[:len(mix) - offset] * level
        mix[offset:offset + len(sound), 0] += sound * np.sqrt((1 - pan) / 2)
        mix[offset:offset + len(sound), 1] += sound * np.sqrt((1 + pan) / 2)

    def tone(midi, seconds, kind):
        t = np.arange(max(1, int(SR * seconds))) / SR
        f = note_frequency(midi)
        attack = np.minimum(t / .012, 1)
        release = np.minimum((seconds - t) / .08, 1)
        if kind == 'bell':
            signal = (np.sin(2 * np.pi * f * t) + .28 * np.sin(2 * np.pi * f * 2.01 * t) * np.exp(-t * 4)) * np.exp(-t * 2.6)
        elif kind == 'marimba':
            signal = (np.sin(2 * np.pi * f * t) + .35 * np.sin(2 * np.pi * f * 4 * t) * np.exp(-t * 15)) * np.exp(-t * 7)
        elif kind == 'pad':
            signal = (np.sin(2 * np.pi * f * t) + .22 * np.sin(2 * np.pi * f * 1.003 * t) + .1 * np.sin(4 * np.pi * f * t)) * np.minimum(t / .35, 1)
        elif kind == 'bass':
            signal = (np.sin(2 * np.pi * f * t) + .18 * np.sin(4 * np.pi * f * t)) * np.exp(-t * 2)
        else:
            signal = np.tanh(1.6 * (np.sin(2 * np.pi * f * t) + .35 * np.sin(6 * np.pi * f * t))) * np.exp(-t * 2)
        return signal * attack * np.clip(release, 0, 1)

    def drum(kind):
        seconds = {'kick': .28, 'snare': .16, 'hat': .06, 'shaker': .045}[kind]
        t = np.arange(int(SR * seconds)) / SR
        noise = rng.standard_normal(len(t))
        if kind == 'kick':
            phase = 2 * np.pi * (48 * t + 5.5 * (1 - np.exp(-t * 26)))
            return np.sin(phase) * np.exp(-t * 17)
        noise = noise - np.concatenate(([0], noise[:-1])) * .85
        if kind == 'snare':
            return (.55 * noise + .25 * np.sin(2 * np.pi * 175 * t)) * np.exp(-t * 30)
        return noise * np.exp(-t * (90 if kind == 'shaker' else 65)) * .23

    gentle_chords = [[60, 64, 67, 71], [57, 60, 64, 67], [53, 57, 60, 64], [55, 59, 62, 67]]
    playful_chords = [[62, 66, 69], [59, 62, 66], [55, 59, 62], [57, 61, 64]]
    rock_roots = [40, 36, 43, 38]
    gentle_melody = [76, 79, 74, 72, 71, 74, 76, 67, 72, 76, 79, 76, 74, 71, 69, 67]
    playful_melody = [78, 81, 78, 74, 76, 78, 73, 76, 74, 78, 81, 85, 83, 81, 78, 76]
    rock_melody = [76, 79, 83, 81, 79, 76, 74, 71, 76, 78, 79, 83, 86, 83, 79, 76]
    for bar in range(bars):
        base = bar * 4 * beat
        if style == 'gentle':
            chord = gentle_chords[bar % 4]
            for midi in chord:
                add(base, tone(midi, 4 * beat, 'pad'), .07, (midi % 3 - 1) * .35)
            add(base, tone(chord[0] - 12, 2 * beat, 'bass'), .16)
            add(base + 2 * beat, tone(chord[0] - 12, 1.8 * beat, 'bass'), .12)
            for i in range(4):
                midi = gentle_melody[(bar * 3 + i) % len(gentle_melody)]
                add(base + i * beat, tone(midi, 1.4 * beat, 'bell'), .12 if i % 2 == 0 else .075, -.2 if i % 2 else .2)
                add(base + i * beat, drum('shaker'), .09)
            add(base, drum('kick'), .18)
            add(base + 2 * beat, drum('kick'), .12)
        elif style == 'playful':
            chord = playful_chords[bar % 4]
            for i in range(8):
                when = base + i * beat / 2
                add(when, tone(playful_melody[(bar * 5 + i) % 16], beat * .7, 'marimba'), .22 if i % 2 == 0 else .15, (-1) ** i * .3)
                add(when, drum('shaker'), .25)
                if i % 2 == 1:
                    for midi in chord:
                        add(when, tone(midi, beat * .3, 'marimba'), .075)
            for i in range(4):
                add(base + i * beat, tone(chord[0] - 24 + (7 if i % 2 else 0), beat * .7, 'bass'), .2)
            for i in (0, 2):
                add(base + i * beat, drum('kick'), .35)
            for i in (1, 3):
                add(base + i * beat, drum('snare'), .11)
        else:
            root = rock_roots[bar % 4]
            for i in range(8):
                when = base + i * beat / 2
                add(when, tone(root + 12, beat * .45, 'drive'), .14, -.45)
                add(when, tone(root + 19, beat * .45, 'drive'), .09, .45)
                add(when, tone(root, beat * .42, 'bass'), .26)
                add(when, drum('hat'), .38 if i % 2 else .55)
            for i in (0, 1.5, 2, 2.75):
                add(base + i * beat, drum('kick'), .58)
            for i in (1, 3):
                add(base + i * beat, drum('snare'), .27)
            if bar % 4 in (2, 3):
                for i in range(4):
                    add(base + i * beat, tone(rock_melody[(bar * 3 + i) % 16], beat * .75, 'bell'), .17, .2)
            if bar % 4 == 3:
                for i in (3.25, 3.5, 3.75):
                    add(base + i * beat, drum('snare'), .1)
    # Modest stereo echoes and a finite release envelope; no third-party samples.
    dry = mix.copy()
    for seconds, level in ((.19, .09), (.31, .055)):
        delay = int(seconds * SR)
        mix[delay:] += dry[:-delay, ::-1] * level
    mix = np.tanh(mix * 1.2)
    mix /= max(1e-9, np.max(np.abs(mix)))
    mix *= .88
    mix[:int(.04 * SR)] *= np.linspace(0, 1, int(.04 * SR))[:, None]
    mix[-int(1.1 * SR):] *= np.linspace(1, 0, int(1.1 * SR))[:, None]
    return np.rint(mix * 32767).astype('<i2')


def main():
    (ROOT / 'music').mkdir(exist_ok=True)
    (ROOT / 'profiles').mkdir(exist_ok=True)
    (ROOT / 'requests').mkdir(exist_ok=True)
    for style, title, bpm, bars, presets in SETTINGS:
        sound = compose(style, bpm, bars)
        filename = ROOT / 'music' / (style + '.wav')
        with wave.open(str(filename), 'wb') as output:
            output.setnchannels(2)
            output.setsampwidth(2)
            output.setframerate(SR)
            output.writeframes(sound.tobytes())
        beats = [round(i * 60 / bpm, 6) for i in range(bars * 4)]
        (ROOT / 'music' / (style + '.beats.json')).write_text(json.dumps(dict(bpm=bpm, beats_per_bar=4, duration_s=DURATION, beat_times_s=beats), ensure_ascii=False, indent=2), encoding='utf-8')
        cues = []
        for i, preset in enumerate(presets):
            request = dict(version=1, request_id=f'replace-{style}-{i + 1}', timeout_ms=30000, dry_run=True,
                           nodes=[dict(id='dance', action='perform', params={'preset': preset}, after=[])])
            cues.append(dict(at_s=round(i * 16 * 60 / bpm, 6), request=request))
            (ROOT / 'requests' / f'{style}-{i + 1:02d}.json').write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding='utf-8')
        profile = dict(format='vbot.music-show.v1', id=style, title=title,
                       music=dict(file=f'music/{style}.wav', duration_s=DURATION, bpm=bpm, beats_per_bar=4, bars=bars),
                       choreography_status='catalog_checked_live_calibration_pending',
                       busy_policy='skip_cue_keep_single_active_task', cues=cues)
        (ROOT / 'profiles' / (style + '.json')).write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(dict(profile=style, title=title, bpm=bpm, duration_s=DURATION, cues=len(cues), peak=int(np.max(np.abs(sound))))))


if __name__ == '__main__':
    main()
