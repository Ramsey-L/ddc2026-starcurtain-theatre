"""Original 80-bar theatre suite: deterministic synthesis, no recorded samples."""
import json
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
SR = 32000
BPM = 96
BEAT = 60 / BPM
DURATION = 204
SCENES = [(0, 8, '幕布升起'), (8, 24, '小狗试探'), (24, 32, '观众回应'),
          (32, 48, '找到节奏'), (48, 56, '蝴蝶来信'), (56, 72, '星光舞会'),
          (72, 80, '第一次谢幕')]
LINES = [(2.5, '大家好，我是小幕。第一次登台，请给我一点勇气。'),
         (62.5, '听见你们的掌声了！原来勇敢，就是再向前一步。'),
         (122.5, '蝴蝶带来一封信：跟着自己的心跳，也能找到节奏。'),
         (182.5, '谢谢你们，陪我完成第一次演出。星幕剧团，下次见！')]


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def write_wav(path, sound, sample_rate):
    with wave.open(str(path), 'wb') as output:
        output.setnchannels(1 if sound.ndim == 1 else sound.shape[1])
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(np.rint(np.clip(sound, -1, 1) * 32767).astype('<i2').tobytes())


def compose():
    rng = np.random.default_rng(20261206)
    mix = np.zeros((SR * DURATION, 2), dtype=np.float32)

    def add(at, signal, gain=.1, pan=0):
        start = round(at * SR)
        size = min(len(signal), len(mix) - start)
        if size > 0:
            mix[start:start + size, 0] += signal[:size] * gain * np.sqrt((1-pan)/2)
            mix[start:start + size, 1] += signal[:size] * gain * np.sqrt((1+pan)/2)

    def tone(note, length, voice):
        t = np.arange(round(length * SR), dtype=np.float32) / SR
        freq = 440 * 2 ** ((note - 69) / 12)
        phase = 2 * np.pi * freq * t
        attack, release = .008, .09
        if voice == 'piano':
            sig = sum(a*np.sin(phase*h)*np.exp(-t*(1.3+h*.5))
                      for h, a in [(1, 1), (2, .38), (3, .17), (4, .07)])
        elif voice == 'bell':
            sig = (np.sin(phase)*np.exp(-t*2) + .3*np.sin(phase*2.002)*np.exp(-t*5))
        elif voice == 'pluck':
            sig = (np.sin(phase + 1.9*np.sin(phase*2)*np.exp(-t*13))) * np.exp(-t*6)
        elif voice == 'bass':
            sig = (np.sin(phase)+.3*np.sin(phase*2)+.1*np.sin(phase*3))*np.exp(-t*1.8)
        elif voice == 'strings':
            attack, release = .28, .4
            sig = sum(np.sin(phase*h + .008*h*np.sin(2*np.pi*4.7*t))/h**1.7 for h in range(1, 7))
            sig += .18*np.sin(phase*1.002)
        elif voice == 'brass':
            attack, release = .025, .12
            sig = sum(np.sin(phase*h)/h**1.4 for h in range(1, 6))*np.exp(-t*.7)
        else:
            sig = np.sin(phase + .045*np.sin(2*np.pi*5*t)) + .12*np.sin(phase*2)
        env = np.minimum(t/attack, 1) * np.clip((length-t)/release, 0, 1)
        return sig * env

    def drum(kind):
        length = {'kick': .4, 'snare': .22, 'hat': .09, 'open': .27, 'crash': 1.4, 'tom': .3}[kind]
        t = np.arange(round(SR*length), dtype=np.float32)/SR
        noise = rng.standard_normal(len(t)).astype(np.float32)
        noise -= .9*np.concatenate(([0], noise[:-1]))
        if kind == 'kick':
            return np.sin(2*np.pi*(46*t+4*(1-np.exp(-t*32))))*np.exp(-t*13)
        if kind == 'tom':
            return np.sin(2*np.pi*(100*t+2*(1-np.exp(-t*20))))*np.exp(-t*13)
        if kind == 'snare':
            return (.3*noise + .3*np.sin(2*np.pi*185*t))*np.exp(-t*23)
        return noise * .16 * np.exp(-t*{'hat': 65, 'open': 17, 'crash': 4}[kind])

    # C major / relative A minor. Each section changes orchestration and voicing.
    chords = [(48,[60,64,67,71]), (43,[59,62,67,69]), (45,[60,64,67,69]),
              (41,[57,60,64,67]), (50,[62,65,69,72]), (43,[59,62,65,69]),
              (48,[60,64,67,74]), (43,[59,62,65,67])]
    motif = [[(0,76,1), (1.5,79,.5), (2,81,1), (3.25,79,.5)],
             [(0,74,1.5),(2,71,.5),(3,74,.75)],
             [(0,76,.75),(1,79,.75),(2,84,1.5)],
             [(0,81,1),(1.5,79,.5),(2,76,1.5)],
             [(0,77,1),(1.5,81,.5),(2,84,1),(3.5,81,.4)],
             [(0,79,.75),(1,77,.75),(2,74,1.5)],
             [(0,76,1),(1.5,74,.5),(2,72,1.5)],
             [(0,71,.75),(1,74,.75),(2,79,1.5)]]
    for bar in range(80):
        base = bar * BEAT * 4
        section = next(i for i,(a,b,_) in enumerate(SCENES) if a <= bar < b)
        root, chord = chords[bar % 8]
        if section == 4:
            root, chord = [(45,[60,64,69,71]),(41,[60,64,67,69]),
                           (50,[60,65,69,72]),(43,[59,62,67,74])][bar%4]
        energy = [.32, .65, .30, .88, .38, 1.0, .35][section]
        for k,n in enumerate(chord):
            add(base, tone(n, 4*BEAT+.25, 'strings'), .025*energy, -.6+.4*k)
        # Piano voicings, broken-chord answers and anticipations.
        for pos in ([0,2.5] if section in (1,3,5) else [0]):
            for k,n in enumerate(chord):
                add(base+pos*BEAT+k*.012, tone(n, 1.2, 'piano'), .065*energy, -.25)
        if section in (0,2,4,6):
            for k in range(4):
                add(base+k*BEAT, tone(chord[k]+12, .9, 'bell' if section==0 else 'piano'), .07, .4)
        if section in (1,3,5):
            # Syncopated bass, differing patterns between whimsical/funk/finale.
            pattern = [(0,root-12), (1.5,root-12), (2.5,root-5), (3.5,root)]
            if section == 1:
                pattern = [(0,root-12),(2,root-5)]
            for pos,n in pattern:
                add(base+pos*BEAT, tone(n, .42, 'bass'), .27*energy)
            for pos in ([0,2] if section==1 else [0,1.75,2.5]):
                add(base+pos*BEAT, drum('kick'), .45*energy)
            for pos in [1,3]:
                add(base+pos*BEAT, drum('snare'), .25*energy, -.08)
            for k in range(8):
                swing = .06*BEAT if k%2 else 0
                add(base+k*BEAT/2+swing, drum('open' if k==7 and bar%4==3 else 'hat'),
                    (.22 if k%2 else .12)*energy, .45)
            if section in (3,5):
                for k in [1,3,5,7]:
                    for n in chord[1:]:
                        add(base+k*BEAT/2, tone(n, .19, 'pluck'), .052, -.55)
        else:
            add(base, tone(root-12, 1.7, 'bass'), .12)
            if section==4:
                add(base, drum('kick'), .12)
        # Theme has an eight-bar arc; alternate phrases leave musical breathing room.
        if section in (1,3,5) or (section==0 and bar>=6) or (section==6 and bar>=77):
            voice = 'pluck' if section==1 else 'brass' if section==5 else 'flute'
            for pos,n,length in motif[bar%8]:
                add(base+pos*BEAT, tone(n, length*BEAT, voice), .13*energy, .15)
                if section==5 and bar%8>=4:
                    add(base+pos*BEAT+.018, tone(n-12,length*BEAT,'brass'), .065,-.25)
        if section==5 and bar%4 in (1,3):
            for k,n in enumerate([chord[0]+12,chord[2]+12,chord[1]+12,chord[3]+12]):
                add(base+(2+k*.5)*BEAT, tone(n,.35,'bell'), .065,.65)
        if bar in (8,32,56,64,72):
            add(base, drum('crash'), .3)
        if bar in (7,23,31,47,55,63,71):
            for k in range(4):
                add(base+(3+k*.25)*BEAT, drum('tom' if k<2 else 'snare'), .12+k*.035, k*.2-.3)
    # Final tonic cadence and natural tail.
    for n in [48,60,64,67,72]:
        add(200, tone(n,3.8,'piano'),.10,0)
    # Small stereo room taps; deterministic and phase-stable for mono downmix.
    dry = mix.copy()
    for delay,gain in [(.073,.09),(.137,.07),(.231,.05),(.379,.035)]:
        frames = round(delay*SR)
        mix[frames:] += dry[:-frames,::-1]*gain
    del dry
    mix = np.tanh(mix * 1.25)
    mix *= .82 / max(float(np.max(np.abs(mix))), 1e-6)
    mix[:1600] *= np.linspace(0,1,1600)[:,None]
    mix[-SR*2:] *= np.linspace(1,0,SR*2)[:,None]
    return mix


def main():
    for folder in ['music','profiles','requests']:
        (ROOT/folder).mkdir(exist_ok=True)
    full = compose()
    write_wav(ROOT/'music/theatre_instrumental.wav',full,SR)
    # Bake four speech windows into a separate mix; speech is generated live by the dog.
    ducked = full.copy()
    for at,_ in LINES:
        start,end = round((at-.5)*SR), round((at+12)*SR)
        ramp = round(.5*SR)
        envelope = np.full(end-start,.28,dtype=np.float32)
        envelope[:ramp] = np.linspace(1,.28,ramp)
        envelope[-ramp:] = np.linspace(.28,1,ramp)
        ducked[start:end] *= envelope[:,None]
    write_wav(ROOT/'music/theatre_show.wav',ducked,SR)
    # Low-pass FIR before 2:1 decimation to the documented 16 kHz mono contract.
    taps = np.sinc(.44*(np.arange(63)-31))*np.hamming(63)
    taps /= taps.sum()
    mono = np.convolve(full.mean(axis=1),taps,mode='same')[::2]
    write_wav(ROOT/'music/theatre_dog_16k.wav',mono,16000)
    preview = np.concatenate([full[20*SR:40*SR],full[140*SR:160*SR]])
    join = 1600
    preview[20*SR-join:20*SR] *= np.linspace(1,0,join)[:,None]
    preview[20*SR:20*SR+join] *= np.linspace(0,1,join)[:,None]
    write_wav(ROOT/'music/preview_40s.wav',preview,SR)
    events = [(20,'perform','RELAXED_SWING'),(40,'perform','RHYTHMIC_SWING'),
              (80,'perform','RHYTHM'),(100,'perform','TWIST_BUTT'),
              (140,'perform','ROCKYOU'),(160,'perform','RHYTHMIC_SWING')]
    events += [(at,'speak',text) for at,text in LINES]
    cues=[]
    for i,(at,action,param) in enumerate(sorted(events)):
        request=dict(version=1,request_id=f'replace-theatre-{i}',timeout_ms=18000,dry_run=True,
                     nodes=[dict(id='cue',action=action,params={('preset' if action=='perform' else 'text'):param},after=[])])
        cues.append(dict(at_s=at,request=request))
        write_json(ROOT/f'requests/{i:02d}_{action}.json',request)
    profile=dict(format='vbot.music-show.v1',id='theatre',title='小幕的第一次登台',
                 music=dict(file='music/theatre_show.wav',duration_s=DURATION,bpm=BPM,bars=80,beats_per_bar=4),
                 choreography_status='catalog_checked_live_calibration_pending',
                 busy_policy='skip_cue_keep_single_active_task',cues=cues)
    write_json(ROOT/'profiles/theatre.json',profile)
    write_json(ROOT/'music/theatre.beats.json',dict(bpm=BPM,beat_times_s=[i*BEAT for i in range(320)],
                scenes=[dict(start_s=a*2.5,end_s=b*2.5,title=n) for a,b,n in SCENES],tail_end_s=DURATION))
    write_json(ROOT/'audio-analysis.json',dict(duration_s=DURATION,sample_rate=SR,
                peak=float(np.max(np.abs(full))),rms=float(np.sqrt(np.mean(full**2))),
                finite=bool(np.isfinite(full).all()),source='deterministic_original_synthesis',live_tested=False))
    print('Created 204-second suite, four speech cues and six dance cues.')


if __name__ == '__main__':
    main()
