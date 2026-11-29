# Examples built with Agent Workbench

This guide documents real projects built locally with Agent Workbench, local models, coding-agent CLIs, and Software Factory workflows. Each example lists the model, LoRA or speculative setup, agent CLI, and verification loop so you can reproduce the same workflow on your own hardware.

## WeatherStar 4000 (1990s cable weather broadcast)

A zero-dependency HTML, CSS, and JavaScript recreation of a 1990s Weather Channel "Local on the 8s" / WeatherStar 4000 CRT broadcast, built with a local model and zero cloud API calls.

### Setup used

- Model: Qwen 3.8 27B (`UD-Q4_K_XL` GGUF) served through managed `llama.cpp`.
- LoRA adapter: Qwen 3.8 27B Pi / OMP coding LoRA (`F16` GGUF).
- Speculative decoding: Multi-Token Prediction (`--spec-type draft-mtp`).
- Context window: `128K` tokens with FP8 KV cache quantization, configured from **Launch** or **Settings** → **Model library**.
- Agent CLI: OMP launched on the project folder with the Web front end kit.
- Browser verification: the built-in `workbench-browser` plugin driving local headless Chromium over CDP (`snapshot_dom`, `click`, `type_text`, `screenshot`).

### What the agent built

- `index.html`: 4:3 CRT broadcast frame, header with live clock, five broadcast slides, bottom LDL marquee ticker, playback controls, and settings drawer.
- `css/style.css`: scanlines, curvature vignette, subtle flicker, SVG color-bleed filter, and pixel typography.
- `js/icons.js`: inline SVG 16-bit pixel-art weather icons mapped from WMO weather codes.
- `js/audio.js`: Web Audio smooth-jazz synthesizer with no external audio files, plus an optional Web Speech announcer.
- `js/weather.js`: live Open-Meteo geocoding and forecast client with Fahrenheit and Celsius formatting and an offline fallback dataset.
- `js/app.js`: 9-second auto-rotating slide state machine, clock, regional radar canvas animation, keyboard navigation, and settings persistence.

### Extending the project with Software Factory

The same folder can run an automated Software Factory loop under **Factory** using the same local model server:

1. A mail trigger receives a feature request asking for an `r` / `R` keyboard shortcut to jump directly to the Regional Radar slide while ignoring keystrokes inside form inputs.
2. A quarantine node extracts structured JSON (`feature_title`, `files`, `summary`) from the untrusted message text before any code-writing agent runs.
3. An agent node drafts the minimal patch in an isolated copy of the repository.
4. A command node checks syntax (`node --check js/app.js`).
5. A security gate scans the unified diff for forbidden patterns and untrusted-input taint.
6. A human approval gate displays the diff preview and binds approval to the diff SHA-256 before anything writes to the working tree.
7. An apply node writes the approved change and an output note records the run summary under `.agent-workbench/factory-reports/`.

### Reproducing the workflow

1. Start a local model (such as Qwen 3.8 27B with its Pi LoRA and `--spec-type draft-mtp`, or Inkling 2 Mini) in **Launch** and tune the context window (`8K` to `256K`) to fit your memory budget.
2. Open a project folder in **Project setup**, apply the Web front end starter kit, and enable the built-in `workbench-browser` plugin under **Plugins** or **MCP tools**.
3. Start OMP from **Launch** and provide a single structured specification covering visual style, slide rotation, data source, audio, and browser checks.
4. Open **Factory** to inspect or create a pipeline with **Setup wizard** (15 built-in templates) or **Canvas editor** (node graph, auto-layout, and schema inspector).
5. Open **2.5D Floor** to preview the pipeline on the isometric factory floor or watch a live run step across each workstation, then approve any proposed diff bound to its SHA-256 digest in **Live runs**.

Speed measurements for local models and speculative decoding are recorded in [MEASUREMENTS.md](../MEASUREMENTS.md).
