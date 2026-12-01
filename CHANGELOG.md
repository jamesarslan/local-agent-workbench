# Changelog

All notable changes to Agent Workbench are listed here. Versions follow semantic versioning.

## [0.6.1] - 2026-12-01

### Added

- `runtime.read_text` helper with bounded Windows sharing-violation retries, plus cross-platform unit tests covering Windows atomic replace and read retries.

### Fixed

- On Windows, `runtime.write_private` retries `os.replace` on `PermissionError` and WinError 5/32 sharing violations with a bounded backoff (~1.5 s total) while keeping temporary-file cleanup, preventing intermittent failures in detached Software Factory runs when the UI or another process reads `run.json` concurrently.
- `runtime.load` and `factory_engine._read_run` retry transient Windows sharing errors on reads via `runtime.read_text`.
- `tests/test_project_terminal.py` patches `time.monotonic` in `test_snapshot_holds_incomplete_sync_frame_and_trailing_escape` so the 50 ms escape-hold check is deterministic on slow Windows runners.

### Known issues

- macOS is a preview. These macOS checks have not passed yet: an install from a published release, a browser download with the Gatekeeper dialog, the first start of the desktop runtime, an agent in a native terminal window, and Doctor.
- No checks were recorded in `docs/verification.json` for 0.6.1. The tested-configurations table lists what was run for 0.5.0; the Software Factory, the 2.5D Floor watcher and the native MCP plugins are covered by the unit tests and hosted CI only.
- The kits are not code-signed or notarised.

What was run for this release: see [Tested configurations](README.md#tested-configurations).

## [0.6.0] - 2026-12-01

### Added

- Software Factory: full-width node-graph **Canvas editor**, 15 built-in templates in **Setup wizard**, dedicated animated **2.5D Floor** watcher with live, demo-patrol and replay modes, **Live runs** monitor, untrusted-input quarantine, deterministic security gates, multi-agent councils, SHA-256 diff-bound human approval gates, and a background watcher supporting manual, folder, schedule, loopback webhook, Slack, IMAP email and GitHub triggers.
- **Settings → Plugins** and built-in native stdio MCP plugins (`workbench-browser` for local CDP DOM snapshots and screenshots, `workbench-voice` for allowlisted voice calls, `workbench-workboard` for SQLite work leases, and `workbench-notify` for desktop/sound notifications), plus passphrase-encrypted connection export and import (`scrypt` + `AES-256-GCM`).
- GitHub OAuth sign-in via `gh` (`Connect with GitHub OAuth`) and per-folder multi-account switching directly in **Project setup → MCP tools** and **Settings → Plugins**.
- Inline context-window quick-tuning presets (`8K` to `256K`) on **Launch** and **Settings → Model library**.
- Custom multi-resolution Windows app icon (`desktop/assets/workbench.ico`) wired into Electron and `install.ps1`, plus the [Examples](docs/examples.md) guide.

### Changed

- The desktop window runs Electron 45.5.0 instead of 45.4.1. `desktop_app.py` pins the SHA-256 of each archive from the electron npm package's `checksums.json`, which matches `SHASUMS256.txt` of the Electron release.
- `requirements.lock` is rebuilt by `uv pip compile --upgrade` (uv 0.13.9): filelock 4.3.1, huggingface-hub 2.5.0, regex 2026.11.25, httpx 0.29.0, httpcore2 and httpx2 2.17.0, lxml 6.2.1, uvicorn 0.55.0, packaging 26.4 and charset-normalizer 3.5.3.

### Fixed

- `install.ps1` no longer replaces or removes a Start menu shortcut that belongs to another Agent Workbench install of the same user, for example when a second copy is installed with `WORKBENCH_INSTALL_DIR` and uninstalled again.
- Embedded terminal dock no longer jitters during tab switches or dock resizing.
- **Settings → Setup** runs `omp update` natively when OMP is installed and refreshes externally updated CLI versions immediately.
- Launching via `pythonw.exe` on Windows now resolves sibling `python.exe` for the desktop bridge stdio pipes.

### Known issues

- macOS is a preview. These macOS checks have not passed yet: an install from a published release, a browser download with the Gatekeeper dialog, the first start of the desktop runtime, an agent in a native terminal window, and Doctor.
- No checks were recorded in `docs/verification.json` for 0.6.0. The tested-configurations table lists what was run for 0.5.0; the Software Factory, the 2.5D Floor watcher and the native MCP plugins are covered by the unit tests and hosted CI only.
- The kits are not code-signed or notarised.

What was run for this release: see [Tested configurations](README.md#tested-configurations).

## [0.5.0] - 2026-11-23

### Added

- Run summaries. Each agent the app starts in a folder on this computer (terminal dock, resumed session or own window) is kept as a run record in `runs/` in the data folder: one plain JSON file per folder with its newest 100 runs. **Run summary** in the terminal dock, or **Summary…** on **Project setup** → **Recent runs**, shows what ran: the agent and its version, the model source, connection name and API address (scheme, host and port only), the model, context, reasoning effort, engine and weights file, the profile and kit, the MCP servers, the instruction files and skills with their SHA-256, and the folder prompt when the agent received it (Codex and agents on their own account say "No prompt."). **Copy summary** copies it as Markdown and **Copy as JSON** as the full record. The summary ends with "Changed since this run", the instruction files and skills that changed, are gone or are new. **Save as profile** writes the run's choices to `.agent-workbench/profiles.json` for the usual review and apply. No keys, tokens or environment values are recorded ([Run summaries](docs/sessions.md#run-summaries)).
- Settings that travel with the folder. **Save as folder default** on **Launch** writes the current choices to `.agent-workbench/profiles.json` as the folder default, plain JSON with no keys that is safe to commit. On **Project profiles**, **Make default** marks the folder default, which then carries the **Folder default** label, and **Clear default** removes the mark; **Make it the folder default** does the same as you save a profile. On a computer that has no setup for the folder yet, **Launch** shows "This folder has saved settings" with **Review and apply…** and never applies the profile on its own. Connections are matched by name and model files by file name, and the review says what to add when one is missing. **Where this folder's settings live** lists what travels with the folder and what stays on this computer, with **Show in folder** ([Settings that travel with the folder](docs/project-setup.md#settings-that-travel-with-the-folder)).
- Unsloth's llama.cpp build as a third **Engine release** (**Unsloth**, beside **Tested** and **Updated**), pinned to `b12649-mix-c7059d6` by SHA-256 for each platform and installed beside the default build. With Inkling 2 Mini it adds Unsloth's DSpark drafter (`dspark-Inkling-2-Mini-Q8_0.gguf`, checked by SHA-256) when drafting is on; otherwise the model starts without it and says why. Opt-in; **Tested** stays the default ([Inkling 2 Mini with Unsloth's build](docs/model-sources.md)).
- Roblox Studio in the Game development kit. When Roblox Studio is installed, the kit turns on Studio's built-in MCP server with the command Roblox documents for macOS and Windows, detects Roblox and Rojo projects, and adds the `workbench-game-project-for-roblox` skill. A kit server can now give a command per system and name the file that shows the app is installed; Windows user names with spaces work.
- Windows machines over SSH. **Check connection** learns whether a machine answers SSH with Windows or a POSIX shell, and the machine list says which. On Windows, the search for model servers runs in Windows PowerShell, so the machine needs no Python for it; remote sessions open PowerShell in the chosen folder and start the agent there, without tmux; and the Workbench-managed model runs the CUDA build of llama.cpp b12633 with an Inkling 2 Mini file picked from the catalog by GPU memory, reusing a file already on the machine when its SHA-256 matches. **Other ports** adds ports to the search on any machine ([Windows machines](docs/model-sources.md#windows-machines)).
- A model that Agent Workbench serves on an SSH machine can be used from this computer. The search on a paired machine also looks at port 10532, where a Workbench there serves its local model, and recognises Strata servers by their health answer (Strata's own port 8095 is in the scan too). When the process on that port is the one a Workbench data folder there recorded, the list shows `local-agent` and its context, and **Attach…** reads that server's key through SSH into the key vault, so nothing is pasted. The APIs such a server leaves unconfirmed to the probe are taken from its engine, because Strata answers an empty Anthropic Messages request by generating a reply ([Use a server that runs there](docs/model-sources.md#use-a-server-that-runs-there)).

### Changed

- The Workbench-managed model on a Linux machine serves Inkling 2 Mini UD-IQ3_XXS with a 16K-token window instead of 8K, the catalog's choice for a 16 GB Vulkan card, and OMP is told the same window. OMP's first request is about 13,400 tokens, so it no longer fails against the 8K window. On a Radeon RX 9070 XT (16 GB) OMP wrote a file through it from a Mac, with 13.3 GiB of the card in use.
- The scan also looks at port 8081, where a second llama.cpp server is often run.
- Attached servers whose chat template refuses a system message after the first turn. When you attach a server or choose **Check**, Workbench asks the model once with a one-token chat in that shape (and a Responses request with a late developer message when the server offers that API). When the server refuses it, Claude Code and Codex are blocked for that connection with the reason, and OMP, Pi and opencode stay available ([Chat templates for Claude Code and Codex](docs/model-sources.md#chat-templates-for-claude-code-and-codex)).
- Windows: the suite passes on Windows 11. The SSH public key sent during pairing ends in LF, the `profiles.json` lock lives in the data folder instead of the project's `.agent-workbench/` folder, npm shims run only when they point into their own `node_modules`, and `workbench doctor` prints ASCII punctuation when the console is not UTF-8.
- Redesigned project site. The first screen has the install command for each system; the page shows one setup per folder, the three setup steps with screenshots, charts of the test runs, of the agent and model-source pairs that wrote a file and of the measured memory of each model, and a status table built from `docs/verification.json`.

### Fixed

- On macOS, a vault call no longer opens the dialog that offers to reset a missing login keychain. When the login keychain is missing, the vault reports itself unavailable and keys stay in memory with a plain message.
- OMP refused a managed model on an SSH machine because its model entry had an empty name; the entry now names the model the node serves.
- Run summaries: the run file of a folder is capped at 4 MiB by dropping the oldest runs, focus returns to **Summary…** when the dialog closes, and a slow summary no longer replaces the one you opened since. **Save as folder default** asks before it replaces a profile of the same name.

### Known issues

- macOS is a preview. These macOS checks have not passed yet: an install from a published release, a browser download with the Gatekeeper dialog, the first start of the desktop runtime, an agent in a native terminal window, and Doctor.
- Hosted CI ran after the 0.5.0 commit, at 96fe980, which changes only tests and line endings since then: all 13 jobs of [the run](https://github.com/jamesarslan/local-agent-workbench/actions/runs/45246056684) passed on the Ubuntu, Windows and macOS runners, among them the suite with Python 3.12, 3.13 and 3.14, the desktop smoke test and a kit built and installed on each system. The kit jobs install from a folder with `--from` (`-From` on Windows); installing from a published release has not been run. The macOS kit was built and installed only there. The Python and Node suites were also run by hand on macOS, Windows 11 and Fedora 44 at the release commit, and the kits installed on Windows 11 and Fedora 44.
- The kits are not code-signed or notarised. The release workflow is set up to record build attestations but has not run, so 0.5.0 may ship without them.
- Pairing a machine through SSH and revoking its key were not run against the Windows and Fedora machines, which already accepted this computer's key; the PowerShell scripts for them are covered by unit tests only.
- Workbench corrects the chat template only for models it serves. Against an attached server whose template refuses a late system message, Claude Code and Codex are blocked with the reason; OMP, Pi and opencode stay available.
- opencode was not run against an SSH machine, and Pi and Hermes were not run.
- The setup guide has not been run end to end to a working agent, and attaching Ollama or LM Studio has not been run from the desktop window.
- The desktop window was not opened from the 0.5.0 kits on a desktop computer; the kits were installed and their suites run from the command line. Only the Linux CI job opened it from an installed kit, for the desktop smoke test on a virtual display.

What was run for this release: see [Tested configurations](README.md#tested-configurations).

## [0.4.0] - 2026-11-23

### Added

- Setup guide. Five steps lead from a fresh install to a running agent: This computer, Model, Agent, Project and Ready. You can skip it and reopen it from **Setup guide** in the sidebar; your choices are kept.
- Attach a model server that is already running. Workbench looks for Ollama, LM Studio, llama.cpp, vLLM, Jan, KoboldCpp, LocalAI, llama-swap, SGLang and other OpenAI-compatible servers on this computer's own ports, reads the loaded context size where the server reports it, checks which APIs it serves (Chat Completions, Responses, Anthropic Messages) and saves it as a named connection. It does not scan your network. When LM Studio runs with its server off, Workbench says so.
- On a paired SSH machine, Workbench looks for model servers on that machine's own loopback and forwards only the port you choose.
- Hosted presets for Anthropic, Google Gemini, Together, Fireworks, Mistral, xAI, Cerebras and Hugging Face, beside OpenAI, OpenRouter, Groq and DeepSeek.
- opencode as a sixth agent, beside OMP, Pi, Claude Code, Codex and Hermes.
- Per-folder memory. The model source, connection, model, agent, tool switches and kit you last used are restored when you pick the folder again. This record stays on your computer; portable profiles in `.agent-workbench/profiles.json` still travel with the project.
- Project setup. For each agent, Workbench shows which instruction files, skills and MCP servers it will read in the folder, and which files shadow others. A project's own MCP list lives in `.agent-workbench/project.json` without secrets. Every write is shown first as a plan (create, update or skip, with a diff) and only what you confirm is written.
- Eight starter kits: General software, Web front end, Python and data, 3D scenes and assets, Research and writing, DevOps and infrastructure, Game development, and Blank. A kit holds an `AGENTS.md` template, up to five skills and optional MCP servers. Workbench suggests one from the files in the folder. Kit text is original and MIT-licensed.
- Sessions. One list shows terminals in the dock, agent windows, remote tmux sessions, the local model and SSH tunnels. Recent sessions are read from each agent's own history and can be resumed. `workbench sessions` prints the same from a terminal.
- Doctor, under **Advanced → Setup** and as `workbench doctor`. It checks Python and its packages, the data folder, the credential vault, the engine, the GPU driver, agent CLIs, ports, Docker, the terminal, the Linux desktop sandbox, macOS quarantine and Automation consent, SSH and proxies, and gives one sentence that says what to fix for each problem. `--json` prints machine-readable results.
- One-line installers, `install.sh` for macOS and Linux and `install.ps1` for Windows. They download the kit for your system, check it against `SHA256SUMS`, install for your user without sudo or administrator rights, add a `workbench` command and can uninstall again while keeping your data.
- A recommended model for your hardware. The catalog in `model_catalog.json` lists each model file with its size, SHA-256 and licence, and each pick with the memory it needs and whether it was measured or is only suggested. Downloads are checked against the SHA-256.
- Progress and Cancel for engine installs, model downloads and model starts.
- `workbench trust`, to give consent for a folder's own tools from a terminal.
- Saved connections can be removed, and a saved key forgotten, from **Connections**.
- Release kits are built from a reviewed file list and come with `SHA256SUMS`. Two builds in a row of the same commit gave byte-identical archives.

### Changed

- The desktop window is rebuilt around Launch, Overview, Project setup, Connections, Machines and Advanced, with a terminal dock and light and dark themes.
- The Launch view switches off an agent the selected model source cannot serve and says why in one sentence. OMP, Pi and opencode need Chat Completions, Codex needs Responses and Claude Code needs Anthropic Messages. Hermes starts only with its own account.
- Built-in tools such as web search, and MCP servers you registered, now reach every agent that accepts MCP servers at launch: OMP, Pi, Claude Code and Codex. Hermes, opencode, and OMP and Pi signed in with their own accounts keep their own MCP settings.
- The managed llama.cpp build is chosen from your GPU: CUDA for NVIDIA, Vulkan for AMD and Intel, Metal on Apple Silicon and CPU otherwise. When no local engine can run on your system, Workbench says so and points you to an attached server or a hosted API.
- When Workbench serves a Qwen model whose chat template rejects a system message after the first turn, it serves a corrected copy of the template, so Claude Code and Codex work with it.
- Python packages are installed from the hash-pinned `requirements.lock`. The launchers accept Python 3.12, 3.13 and 3.14, say what to do otherwise, and rebuild an incomplete Python environment.
- The Electron runtime is checked against SHA-256 values pinned in this repository.
- A copy installed by script keeps its data in your user data folder, so an upgrade does not touch it: `~/Library/Application Support/Agent Workbench` on macOS, `${XDG_DATA_HOME:-~/.local/share}/agent-workbench` on Linux, `%LOCALAPPDATA%\Agent Workbench\data` on Windows.
- `setup-linux.sh` lists the system packages it needs and asks before it uses sudo. It also sets up the desktop sandbox on systems that limit user namespaces, again after asking.
- Every request from the desktop window goes through one allow-listed action table. Long jobs report progress, a request that gets no answer times out with a sentence, and the window restarts the Python backend when it stops.

### Fixed

- Closing a terminal in the dock no longer hangs on macOS.
- The embedded terminal holds incomplete synchronized TUI redraws and trailing escape sequences instead of splitting them mid-frame, avoids redundant full-screen repaints, and uses native Wayland on Linux when `WAYLAND_DISPLAY` is set.
- Enabling the Blender tool now automatically installs and enables the pinned `blender_mcp` add-on inside Blender's own add-ons folder (including Flatpak Blender on Linux), and re-enables it if it was later turned off in Blender.
- On Windows, starting Firecrawl and checking Docker readiness now fall back to the managed `AgentWorkbench-Web` WSL distribution when Docker Desktop is installed on `PATH` but stopped.
- An agent now starts in the project folder in every case. Before, opencode could write files into Workbench's own folder.
- Claude Code and Codex no longer fail with "System message must be at the beginning" on Qwen models that Workbench serves.
- On macOS, a kit downloaded with a browser could not start its bundled Python. `Launch Workbench.command` now removes the download mark from its own folder, and the install script does the same.
- The benchmark stops with a clear sentence when a prompt does not fit the server's context window, and the adapter for the Harbor evaluation framework counts each finished assistant message's tokens once.

### Security

- Values read from a project profile are validated before use. Applying a profile shows every field it will change, including the prompt, and needs your confirmation. A profile's prompt applies to that folder only.
- Before the first launch in a folder whose own files define MCP servers, hooks or other tools that run programs, Workbench asks for consent, remembers it for that folder and asks again when those files change.
- On Windows, an agent installed as a `.cmd` or `.bat` file is started through the program the file wraps when Workbench can find it. Otherwise a model ID, prompt or folder path that contains shell metacharacters is not passed to it; Workbench refuses with a sentence instead. Commands sent to WSL use `--exec`.
- Engine archives for the Tested channel (llama.cpp b12633 and Strata) are pinned by SHA-256.
- Without a system credential vault, a hosted key is kept in memory until Workbench closes, or read from its environment variable. Keys are never put on a command line or in project files.
- Codex receives MCP servers on its command line, so a server registered on this computer that has arguments or a working folder is not passed to Codex. Project setup and the Launch view say so.
- The desktop bridge refuses requests whose data is not an object.

### Removed

- The 0.3 desktop interface. The classic interface (`workbench.py`) stays as a fallback.

### Known issues

- On Windows 11 x64, packaged desktop launch, installer/reinstall/uninstall, local llama.cpp and Strata inference, OMP file editing, PowerShell terminal dock and starter kits passed, while the clean-checkout Python unit-test run still had 15 failures and 1 error (platform-specific test expectations and process/listener checks) under investigation.
- macOS is a preview. These macOS checks have not passed yet: the desktop smoke test with the 0.4 interface, a CI job, an install from a published release, a browser download with the Gatekeeper dialog, the first start of the desktop runtime, an agent in a native terminal window, the terminal dock, and Doctor.
- Hosted CI has not run for this release.
- The kits are not code-signed or notarised. The release workflow is set up to record build attestations but has not run, so 0.4.0 may ship without them.
- The setup guide has not been run end to end to a working agent, and attaching Ollama or LM Studio has not been run from the desktop window.
- Pi and Hermes were not run.
- OpenRouter was run in an OMP session on Fedora 44; the other new hosted presets (Anthropic, Google Gemini, Together, Fireworks, Mistral, xAI, Cerebras and Hugging Face) are configured from each provider's documentation and were not run end to end.
- The kit MCP servers are listed from their package registries. None was started for this release.
- SSH machines, the Docker sandbox and the web tools were not run for this release.
- When Ollama does not report the loaded context size, as with Ollama 0.40.8, Workbench assumes 32,768 tokens and says so when you attach it.
- The chat template correction applies only to models Workbench serves. Claude Code against an attached LM Studio server was not tried.
- With Blender switched on and `uvx` missing, or with an unreadable extra MCP file, launching Hermes or opencode stops with that error, although those agents receive no MCP servers from Workbench.

What was run for this release: see [Tested configurations](README.md#tested-configurations).

## [0.3.0-rc.1]

Private release candidate. It was not published.
