# Nikon Zf QEMU

An experimental Nikon Zf C3.01 machine model, with a command-line launcher and an interactive browser console. Built on official QEMU 10.2.4, with maintained EXPEED 7 device sources derived from WonderLantern's Z9, Z6III and ZR work.

**Source only.** Nikon firmware, EG/EX/LI payloads, flash/NAND dumps, keys, calibration, personal images, runtime logs and private research records are excluded. You provide compatible inputs locally; fixed firmware components are checked by size and SHA256, while local state images are checked only for existence and readability. The launcher never downloads firmware or accesses a physical camera.

![Zf QEMU WebUI with the synthetic sensor test chart](docs/images/webui.png)

WebUI example with adjustable lens inputs (35 mm, f/1.4), the native segment top display, and camera controls. The synthetic chart enters the sensor model; the guest renders its own controls and overlays. Runtime logs are collapsed in this screenshot.

## Display examples

These user-provided emulator display examples show the guest's own overlays. They are display outputs, not sensor input fixtures or photographs captured by a physical camera. The default color bars and checkerboard are generated automatically; no separate image download is needed.

EVF output with the synthetic color-bar/checkerboard input:

![EVF output with color bars, checkerboard and native overlays](docs/images/demo-evf-chart.png)

LCD output with a custom image supplied to the sensor input:

![LCD output with a custom sensor image and native overlays](docs/images/demo-lcd-custom.png)

LCD overlays over a black background (OSD-only example):

![LCD native overlays over a black background](docs/images/demo-lcd-osd.png)

## Build

Linux is supported; on Windows, run these commands inside WSL. Install Python 3.10+, a C/C++ toolchain, Git, Ninja, pkg-config, GLib, pixman, libjpeg, x264, x265 and the dependencies required by QEMU 10.2.4. The configure step also needs Meson and QEMU's normal Python/build dependencies.

```sh
git clone https://github.com/WonderLantern/zf-qemu.git
cd zf-qemu
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python3 tools/build.py --jobs 4
```

The build tool obtains official QEMU source only, verifies its pinned revision, installs this repository's maintained model files, and builds both `qemu-system-aarch64` and `qemu-img` in `.cache/build`. For an offline build, provide an existing official checkout with `--source /path/to/qemu`; see [build details](docs/build.md).

On Windows, `zf.ps1` runs the same commands inside WSL with the repository as the working directory: `\.\zf.ps1 build -Jobs 4`, `\.\zf.ps1 verify`, `\.\zf.ps1 plan -Config D:\zf-local\config.json`, `\.\zf.ps1 run`, `\.\zf.ps1 web -Port 8766` and `\.\zf.ps1 demo -Port 8766`; `-DryRun` prints the WSL command without running it. The configuration comes from `-Config`, then the `ZF_QEMU_CONFIG` environment variable, then `.local\config.json` or `config.local.json` under the repository.

## Configure your local inputs

Copy `config.example.json` to a local configuration outside the public source tree. Fill in the executable, input and state paths. Relative paths resolve against the configuration file. Fixed firmware sizes/hashes and local-image requirements are described in [input requirements](docs/inputs.md); `zf_qemu/inputs.json` contains fixed firmware fingerprints only.

```sh
python3 -m zf_qemu verify --config /path/to/local-config.json
```

The four fixed firmware components, including LI, and local `snor_user` and `nand` images are required. Neither local image is pinned to an individual file's size or SHA256. Firmware mismatches stop startup with an error; the launcher does not patch, decrypt or repair inputs. Fresh, empty FAT32 cards and a synthetic 6048 × 4032 RGGB test frame are generated locally.

## Run

Both modes share exactly the same input checks and VM profile:

```sh
# Command line; Ctrl+C stops the VM. No default session time limit.
python3 -m zf_qemu run --config /path/to/local-config.json

# Optional bounded CLI session
python3 -m zf_qemu run --config /path/to/local-config.json --seconds 120

# Browser console, bound to localhost only
python3 -m zf_qemu web --config /path/to/local-config.json --port 8766

# Print the validated launch plan (command + manifest) without starting QEMU
python3 -m zf_qemu run --config /path/to/local-config.json --check-only

# Offline WebUI demo: no firmware or QEMU process; synthetic frames and DCIM capture
python3 -m zf_qemu web --dry-run --port 8766
```

Open `http://127.0.0.1:8766/` for the WebUI. It includes LCD/EVF output (read from the model's scanout-live files at 10 Hz when both panels are present, falling back to 3 Hz QMP snapshots otherwise, with the model's panel note exposed as `live_notes` in `/api/state`), a segment top display, native button/dial inputs, rear-LCD two-pointer touch input (up to two pointers, combined x:y+x:y), persistent selectors, Fn hold/lock, LED readouts, local SD/microSD uploads, DCIM capture listing with kind/pairing metadata, inline JPEG/video preview and ZIP export, pause/resume/restart, LCD/EVF PNG downloads, and custom sensor test images. It also shows a runtime details panel fed by `/api/run` (run directory, PID/state, manifest command/profile and run files, refreshed every 2 s), an incremental log viewer backed by `/api/log?format=json` (sources `qemu`/`inputs`/`serial`, offset paging, text or `/regex/` filtering, tag counts, pause/download while the legacy text `/api/log` endpoint remains), a `1:1` rear-screen zoom overlay (1024×682 CSS pixels with touch mapping through the existing touch API; close via the button or backdrop), and footer frame-update statistics (`画面更新` from host cache `frame_version` changes; `合成` from guest panel frame counts, computed over ≥1 s windows; dimensions use one complete LCD or EVF pair). While the session is running, camera buttons and keyboard keys use hold semantics (`POST /api/input` with `phase: down|up`, or `seconds` for a timed 0–10 s hold; legacy `{key}` pulse calls remain supported): button pointerdown/up holds and releases, keyboard keydown/keyup holds with auto-repeat suppressed, Shift+clicking the shutter holds half-shutter, and the keymap covers arrows, Enter, Escape, Backspace/Delete, M menu, P play, I info, H half-shutter, Space shutter, D DISP, A AE-L/AF-L, R movie, +/=/- zoom and F1 Fn. Shortcuts are ignored inside form fields, with Ctrl/Alt/Meta or when the session is not running. Rear-screen touch accepts up to two simultaneous pointers and sends combined `x:y+x:y` values. Held keys are reference-counted per key; a single-value model property takes the last pressed key. Holds only drive QMP properties; firmware response to held keys or auto-repeat is not verified. In `--dry-run`, the DCIM list, inline preview and ZIP export use one clearly synthetic JPEG capture (`synthetic: true`) and read no card image; demo lens, exposure mode, eye sensor, mode lever and Fn controls keep their synthetic local state so the page reflects selections without QEMU. Disabled controls identify unfinished model features. Stop the VM before copying files to or reading/exporting files from a card. Changing sensor images restarts the running VM because the source is loaded at startup. Immediately after a successful start, `/api/state` reports the session as running instead of the pre-start stopped cache while the first frame is still being captured. The WebUI rejects non-loopback Host/Origin headers, requires a per-session token (`X-Zf-Token`) on every POST, marks a session whose frame cache is older than 5 s as stale, shows the model's read-only capture counters (`/machine/z9lab`) when present, and holds the single-VM state lock while reading a card.

With a WebUI session running, `python3 tools/verify_ui.py --url http://127.0.0.1:8766 --output .local/ui-verification-YYYYMMDD` exercises the token-protected loopback API, saves real LCD/EVF PNGs and `result.json` (the default display mode may leave the EVF output black; the report records `evf_blank`), checks that frames advance, that a wrong token is rejected, that pause keeps the frame and `frame_version` unchanged, and that resume continues processing. Add `--menu` to also check a MENU round trip (timing depends on guest startup, so allow tens of seconds). The script refuses non-loopback URLs and existing output directories, never starts or stops QEMU, and restores the running state if a check fails while paused.

Additional local tools (run from the repository root; firmware-dependent ones are not part of `tools/check.py`):
- `python3 tools/smoke.py --config /path/to/local-config.json --output .local/smoke-YYYYMMDD [--menu]` starts the WebUI on an ephemeral loopback port, runs `tools/verify_ui.py`, stops the session, and checks that the run's QMP socket disappears (`smoke-receipt.json`); it never touches an existing port or WebUI session.
- `python3 tools/gdb_probe.py --run <run-dir> --bp 0xADDR [--max N] [--stack BYTES] [--dump ADDR:LEN]` attaches to a running session's `gdb.sock`, reads A53 registers at breakpoints (JSON Lines), and detaches without writing guest state.
- `python3 tools/guest_shell.py --run <run-dir> 'uname -a' ...` attaches to a running session's opt-in serial Unix socket (`--option serial-socket=on` or `ZF_SERIAL_SOCKET=1`; default stays `-serial file:<run>/serial.log`), waits for the BusyBox prompt, runs commands and times out cleanly. The socket lives inside the run directory with no TCP listener; `guest_shell` never starts QEMU or uses QMP.
- `python3 tools/where_blocked.py <exec.log> [--regions regions.json] [--functions functions.json] [--json]` streams an existing QEMU `-d exec` log offline (never starts QEMU). Regions/functions come only from explicit JSON tables, missing entries are reported as `unclassified`, and the non-kernel frontier is available only when a region is tagged `"kernel": true`.
- `python3 tools/mcu_probe.py --run <run-dir> --bp 0xADDR [--light] [--mem ADDR:LEN] [--code-lo 0xLO --code-hi 0xHI]` attaches to the mcu-image Cortex-M4 gdbstub process 2 (reuses `tools/gdb_probe.py`). It has fake-RSP protocol tests plus one bounded local-QEMU Zf M4 sample (vAttach;2 -> p02.05, Thumb Z1 breakpoint at 0x08044b28 accepted and hit twice, --light register output); the specific D;2->D;1 reply behavior and whether M4 resumed after detach were not independently confirmed. Local model behavior, not physical-camera validation. Evidence (project-workspace: tmp/zf_probe/t9_m4_probe_20270101/receipt.json; not zf-qemu repo-relative; 2027-01-01, sha256 957f5d7b51577d3f71efa7caef78396a13bd4d5172e72f3e84fa1beb23344fae).
- `python3 tools/source_map.py --repo . --upstream-git .cache/source [--donor NAME=PATH ...] --output docs/source-map.json` regenerates the per-file `qemu/` provenance relation map; `docs/source-map.json` records hashes/relations only and leaves `origin` as `undetermined`.
- `python3 tools/provision_nand.py --inputs <run-dir>/manifest.json --qemu <qemu-system-aarch64> --output <new-dir>` provisions a fresh emulated NAND image through the guest firmware's own ANAND write/read calls and verifies a complete readback.
- `python3 tools/trace_report.py <trace.log> [--top N] [--json]` aggregates QEMU `memory_region_ops_read`/`memory_region_ops_write` trace lines (most-read registers and single-answer polling candidates).
- `python3 tools/zf_ctl.py --url http://127.0.0.1:8766 status|start|stop|pause|resume|restart|key|control|frame|log` is a small token-aware client for the existing loopback HTTP API.

Optional read-only execution tracing lives in a separate opt-in QEMU plugin ([plugins/README.md](plugins/README.md)): build it against the same QEMU source with `python3 plugins/build.py`, then pass `--plugin SPEC` to `python3 -m zf_qemu run` (for example `--plugin .cache/zftrace.so,out=/tmp/zf-trace.jsonl,calls=0x40160040`). Default sessions never load a plugin; the launch manifest records each plugin's path, options and SHA256. Trigger-gated function observation is available through `funcs=FILE,after=PC[,afterx0=VALUE,cap=N]`; see [plugins/README.md](plugins/README.md) for the new `trigger`/`func`/`func_summary` records and validation rules.

A CLI session can replay a JSON input plan after QMP is ready: `python3 -m zf_qemu run --config /path/to/local-config.json --replay plan.json`. The plan is a non-empty JSON array (at most 1000 actions) of objects with exactly `after` (non-decreasing host monotonic seconds relative to replay start, 0–3000), `kind` (`key` or `control`) and `value`; keys match the WebUI keys, and control objects support `mode`, `eye`, `dial`, `retro` and `touch`. Invalid plans fail before QEMU starts, `--check-only` adds a replay summary, and each executed action is appended to `replay.jsonl` in the run directory. This is host-time scheduling, not guest virtual time; see [docs/usage.zh-CN.md](docs/usage.zh-CN.md) for an example.

QEMU is started in its own process group; stop and restart signal only the group of the process this session launched, never other QEMU processes. Stopping the WebUI (`Ctrl+C`, `SIGTERM`/`SIGBREAK`) or pressing Stop while a session is starting cancels the startup loop and reaps that QEMU process instead of waiting for the 90 s readiness timeout.

The shared profile deliberately uses functional sensor/ISP models and synthetic battery/lens behavior. It does not establish physical-camera fidelity, optical quality, complete Linux userspace/services or working video recording. The default launch lets the firmware release CPU3 and boot the LI Linux image instead of injecting `cpu3-entry`; the model patches the firmware-staged DTB console property's 9-byte value `disabled\0` to `enabled1\0` so ttyS0 registers as console (logging `ZF_LI_BOOT`, or a separate `ZF_LI_BOOT: timed out` message after 10 s of virtual time, distinguishing whether the DTB magic was present or absent). The `li-cpu3` option is still accepted but ignored (it never adds `cpu3-entry`), and the `ZF_LI_CPU3` environment variable is no longer read. In local QEMU smoke regressions with the validated Zf inputs, default and `--menu` boots reached the kernel console and BusyBox shell; this does not qualify arbitrary inputs, every Linux service or physical-camera behavior. In the recorded FINE still replay, the synthetic JPEG path completes with the lens model disabled; with the modeled lens enabled the current model stops before JPEG, so lens-enabled still capture remains unqualified. The RAW pipeline supplier admission gate follows the firmware's packed supplier-word format (settled 0x2 or feature-mask bit 1 / word bit 9 set, covering the 0x200/0x202 setup words and 0xA02 at recording start) rather than a fixed whitelist, which unblocks the recorded-video DMA replay through its picture event and record-event88 callback to producer state 06; recording remains unqualified. Read [verification limits](docs/verification-status.md) before interpreting results.

On the WiFi side, the WLSD SDIO card model lets the guest `brcmfmac` driver attach as `wlan0` after `sdhci-nikon.ko` is loaded, using a synthetic MAC (`02:00:00:00:00:01`), synthetic firmware/CLM control-plane replies and a synthetic 2.4/5 GHz channel set. `ip link set wlan0 up`, `iw dev`, `iw list` (43 channel entries across both bands) and `iw dev wlan0 scan` work: the model accepts the `escan` iovar and, 500 ms of virtual time later, queues one synthetic `BRCMF_E_ESCAN_RESULT` partial result (one BSS, `zf-qemu-ap`, `02:1a:2b:3c:4d:5e`, channel 1, -45 dBm) plus a success completion event so the guest scan finishes. The delay stands in for real scan time and lets the guest `iw` join the cfg80211 scan multicast group after its trigger command returns. This is model-side dongle emulation, not executed firmware: scan results are fixed and unfiltered, and association and the 802.11 data path are not modelled. See [verification limits](docs/verification-status.md).

## Develop and test

Edit the actual sources in `qemu/hw`, `qemu/include`, `qemu/target` and `qemu/configs`. Rebuild with `tools/build.py`; there is no research patch-generator chain. Python launch/UI code lives in `zf_qemu/`.

```sh
git worktree add -b codex/my-change ../zf-qemu-my-change main
python3 tools/check.py   # unit tests + 10 C contracts + release scan
python3 tools/audit_privacy.py            # tracked-source privacy pattern audit
python3 tools/audit_privacy.py --history  # also scan every reachable Git object
python3 tests/run_contracts.py
python3 -m unittest discover -s tests -p 'test_*.py'
python3 tests/check_release_tree.py .
```

The source-side suite currently comprises 10 firmware-free C contracts (including the display pure-function contract in `tests/display-contract.c`) and Python unit tests; `tests/test_sd_qtest.py` runs a firmware-free Zf SDHCI/PIO qtest against `.cache/build/qemu-system-aarch64` and is skipped when that binary is absent.

Each worktree has its own ignored build cache. Keep configuration, firmware, state and test outputs outside commits. Publish with `git archive`, which excludes untracked inputs and build caches.

## License and acknowledgements

Zf-authored model sources use GPL-2.0-or-later. Upstream and imported components retain their licenses and copyright notices. See [COPYING](COPYING), [QEMU licensing](LICENSES/QEMU-LICENSE.txt) and [NOTICE.md](NOTICE.md).

Thanks to [WonderLantern/z9-qemu](https://github.com/WonderLantern/z9-qemu), [WonderLantern/z63-qemu](https://github.com/WonderLantern/z63-qemu) and [WonderLantern/zr-qemu](https://github.com/WonderLantern/zr-qemu) for their shared EXPEED 7 model work, to [WonderLantern/Z50II-QEMU](https://github.com/WonderLantern/Z50II-QEMU) for the read-only FAT32/DCIM export approach adapted in `zf_qemu/sd_export.py` (GPL-2.0-or-later), and to [WonderLantern/z8-qemu](https://github.com/WonderLantern/z8-qemu) for the WebUI request-boundary, session-token and stale-state design and the read-only trace plugin design adapted in `plugins/zftrace.c` (GPL-2.0-or-later), and to [WonderLantern/z7-qemu](https://github.com/WonderLantern/z7-qemu) for the local WebUI verification pattern adapted in `tools/verify_ui.py` (GPL-2.0-or-later). This project is independent and is not affiliated with or endorsed by Nikon Corporation.

中文运行说明见 [docs/usage.zh-CN.md](docs/usage.zh-CN.md)。
