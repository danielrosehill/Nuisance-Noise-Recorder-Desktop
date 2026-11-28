# Nuisance Noise Recorder (Desktop)

An Ubuntu desktop app for documenting noise nuisance (a bar's music, building works,
mechanical hum) with an external microphone. It records a fixed-length sample, by
default 60 s, and shows the spectrum and sound level live while it records. It then
analyses the sample at the frequency level and can ask an audio-capable AI model on
OpenRouter what it hears. Every run is sealed with SHA-256 hashes, an RFC 3161 trusted
timestamp and, optionally, a GPG signature, so you can later show that the recording
was not altered.

| Tab | What it does |
|---|---|
| **Record** | Three steps. **1. Microphone and headphones:** record-from device (named sound-server sources first), input channel (*Input 1 only* for one mic on a 2-input interface), listen-through output and a *Listen* toggle with volume, for headphone monitoring through the computer. **2. Set the gain:** *Check levels* shows a colour-coded peak bar without saving. **3. Describe and record:** title, room (editable, remembered), windows/doors, location, noise-type tick boxes (bar/music, construction, traffic, mechanical hum, neighbours, animals, aircraft, other), free notes, duration. *Record* captures 24-bit WAV. Live log-frequency spectrum with peak hold, a scrolling spectrogram (0-500 Hz / 2 k / 8 k / full), and fast A- and Z-weighted level, running Leq, Max A, peak and a clipping warning. |
| **Analysis** | Long-term spectrum (~0.5 Hz bins) with labelled tonal peaks, 1/3-octave bands unweighted and A-weighted, low-frequency and full spectrograms, level over time with L10/L50/L90, and a tonal peak table. Also: re-analyse against a background take, verify integrity, export a ZIP, open the folder. |
| **AI evaluation** | Sends a compressed MP3 copy, the measured metrics and your prompt to an audio-input model. Presets cover general identification, construction, bar/music, mechanical hum and traffic, and you can save your own. Structured JSON output gives sources, confidence, time ranges, evidence, tags and next steps. The result is saved and sealed in the run folder. |
| **Settings** | Runs folder, sample rate, calibration offset and mic response file, OpenRouter key and model, TSA URL, GPG key. |
| **About & mic guide** | How to choose and set up a microphone for ambient and nuisance noise (also at [`src/noise_recorder/data/microphone-guide.md`](src/noise_recorder/data/microphone-guide.md)). Buying advice by tier: [docs/hardware-guide.md](docs/hardware-guide.md). |

![Record tab](docs/screenshots/record-tab.png)

## Install (Ubuntu)

```bash
sudo apt install libportaudio2 ffmpeg openssl     # ffmpeg: MP3 for the AI upload; openssl: timestamps
uv tool install git+https://github.com/danielrosehill/Nuisance-Noise-Recorder-Desktop
nnrec install-desktop                              # adds "Nuisance Noise Recorder" to the app menu
```

If your OpenRouter key comes from a secrets wrapper instead of the environment, wrap the
launcher with it: `nnrec install-desktop --exec-prefix "with-secrets"`.

## Run folder

```
~/Noise-Recordings/2026-11-18T20-04-21Z_bar-music/
  audio.wav                 24-bit PCM original, RIFF INFO tags embedded
  recording.json            start/end UTC+local, frames, rate, device (USB IDs, PipeWire source, input volume, noise-suppression modules), xruns, clipping, calibration
  analysis/analysis.json    all measurements (+ spectrum/thirds/spectrogram/level PNGs)
  manifest.json             SHA-256 + size of every file above, metadata, tool version
  SHA256SUMS                same, `sha256sum -c` format
  timestamp/                RFC 3161 query/reply over manifest.json + TSA certs for offline verification
  manifest.json.asc         optional GPG detached signature
  addenda/ai-<UTC>/         AI evaluation: prompt, request (no key/audio), response, evaluation.json/.md, upload.mp3, own seal
  addenda/analysis-vs-background-<UTC>/
```

The seal is never rewritten; later work is added as addenda that pin the manifest hash.
See [docs/integrity.md](docs/integrity.md) for the model, how to verify with only
`sha256sum` and `openssl`, and what it does and does not prove.

### Folder contract (for scripts and agent skills)

The base folder is set in **Settings → Runs folder** (`runs_dir` in
`~/.config/nuisance-noise-recorder/config.json`; default `~/Noise-Recordings`). Every
recording is one folder, `<runs_dir>/<UTC start, YYYY-MM-DDTHH-MM-SSZ>_<title slug>/`, holding
the files above. Tooling should find recordings by listing that folder and reading each
`recording.json`. These keys are stable: `title`, `room`, `windows`, `location`, `notes`,
`nuisance_types` (list of strings), `start_utc`, `start_local`, `end_utc`, `duration_s`,
`sample_rate_hz`, `channels`, `input_channel` (1-based, or null for a mix), `device`.
Check integrity with `nnrec verify <run-dir>` before uploading anywhere.

### Folder contract (for scripts and agent skills)

The base folder is set in **Settings → Runs folder** (`runs_dir` in the app's config file;
default `~/Noise-Recordings`). Every recording is one folder,
`<runs_dir>/<UTC start YYYY-MM-DDTHH-MM-SSZ>_<title slug>/`, with the files above. Tools
should find recordings by listing that folder and reading each `recording.json`. Stable keys:
`title`, `room`, `windows`, `location`, `notes`, `nuisance_types` (list), `start_utc`,
`start_local`, `end_utc`, `duration_s`, `sample_rate_hz`, `channels`, `input_channel`
(1-based, or null for a mix), `device`. Run `nnrec verify <run-dir>` before uploading anywhere.

## CLI (JSON output, for scripts and agents)

```bash
nnrec                                   # GUI
nnrec devices                           # input devices with PortAudio indexes
nnrec record --seconds 60 --device 15 --input-channel 1 --title "bar music" --room Bedroom \
  --windows closed --nuisance "Bar / amplified music" --notes "..."
nnrec analyse <run-dir|file.wav> [--background <run-dir|wav>]
nnrec ai <run-dir> [--preset "Bar / amplified music / crowd"] [--prompt "..."] [--model google/gemini-3.8-flash]
nnrec verify <run-dir>                  # exit 0 = intact
nnrec export <run-dir> [--dest x.zip]
```

## Notes

- **Monitoring.** If your interface has a direct-monitor switch, that is zero-latency; leave
  *Listen* off or you hear the mic twice. *Listen* plays the selected channel to any output
  (laptop jack, interface phones) with about 150 ms of buffering and never changes what is
  recorded. *Check levels* only drives the meters; it makes no sound.

- **Monitoring.** If your interface has a direct-monitor switch, use it: zero latency, and
  leave *Listen* off or you will hear the mic twice. *Listen* is for interfaces without one.
  It plays the selected input to the chosen output with about 150 ms of buffering and never
  changes what is recorded.

- **Levels are dBFS** unless you set a calibration offset. A full-scale sine reads -3 dBFS
  RMS. Use an acoustic calibrator (94 dB @ 1 kHz) to set the offset: `94 - Level Z`.
- **Mic response files** in UMIK/REW format (`freq dB` lines) are divided out of the
  analysed spectra. The file is copied into the run and sealed.
- **Capture path.** On PipeWire desktops PortAudio usually lists only sound-server sources.
  The app records the source's volume and any loaded noise-suppression or echo-cancel
  modules, so the processing chain is on file. Direct ALSA `hw:` devices are used, and
  labelled, when they are available.
- **Analysis layer** comes from [Noise-Pollution-Analysis](https://github.com/danielrosehill/Noise-Pollution-Analysis)
  (numpy/scipy: Welch spectrum, IEC 61672 A-weighting curve, tonal prominence, harmonic
  families, envelope periodicity). Plots use matplotlib (exported PNGs) and pyqtgraph (live).
- **AI default model:** `google/gemini-3.8-flash`, chosen 2026-11-18 from OpenRouter models
  whose `input_modalities` include `audio`. *List audio models* refreshes the list. The
  request uses an `input_audio` content part (base64 MP3) with a strict `json_schema`
  response format. If a model rejects the schema, the app retries once with the schema in
  the prompt. A 5 s pilot cost well under $0.01.
- **Network use:** the RFC 3161 request sends only a SHA-512 hash, to FreeTSA by default
  (you can change the URL or turn it off). The AI evaluation uploads the compressed audio
  and metadata to OpenRouter, and only when you press *Send*.

## Verified (2026-11-18, Ubuntu 26.04, PipeWire, Python 3.14)

A 5 s capture from a USB mic produced a frame-exact file (240000 frames at 48 kHz). The
TSA token verified with `openssl ts -verify`, and `sha256sum -c` passed. Flipping one bit
in `audio.wav` made `nnrec verify` report `hash mismatch: audio.wav`. The AI evaluation
returned structured JSON, saved as a sealed addendum. All GUI tabs were rendered offscreen
(`QT_QPA_PLATFORM=offscreen`) and checked. Not yet tested: a long (60 s+) take through the
GUI on a live desktop, GPG signing, a calibration file.

MIT licence.
