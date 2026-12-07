# Three-track VBot music-show handoff

See [Chinese integration instructions](README.zh-CN.md).

The kit includes three original synthesized 48-second stereo WAV files, exact beat grids, three cue profiles, wire-compatible HTTP JSON requests and a Python3.10+ standard-library sender.

Default invocation is an offline preview. `--check` performs read-only HTTP preflight; `--audio-only` plays the local WAV without robot contact. Actual motion requires `--execute --confirm-motion` and the private dog API token file.

Catalog references are verified; physical preset durations, transitions and alignment require on-site calibration. Cue timing triggers existing complete presets at phrase boundaries; it does not retime the underlying motion trajectories. Busy cues are skipped to avoid queue buildup.

```bash
python3 show_client.py --profile gentle
python3 show_client.py --profile playful --audio-only
python3 show_client.py --profile gentle --base-url http://192.168.126.2:9000 --token-file ./api.token --check
```

No SDK wheels are required on the sender. Linux audio playback uses an existing `aplay` or `ffplay`; Windows uses built-in winsound. Keep the API token separate from this archive.

Build-time music generation uses NumPy. Developer tests use the existing command receiver as a localhost simulator and never contact a robot.
