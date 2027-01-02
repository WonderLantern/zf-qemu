# Read-only execution tracing

`zftrace` adapts the Z63 call-observation and memory-watch mechanisms from
WonderLantern/z8-qemu `plugins/z8trace.c` (GPL-2.0-or-later; original credit
RdWing/z63-qemu) to the QEMU 10.2.4 plugin API (version 5) used by this
repository. It observes explicit caller-supplied instruction addresses and
memory/code intervals. No firmware logging hooks, register writes, stack scan,
automatic address relocation or camera-command interface is included.

Build against the same QEMU source used for the emulator (default
`.cache/source`, output `.cache/zftrace.so`):

```sh
python3 plugins/build.py
# or explicitly
python3 plugins/build.py --qemu-source /path/to/qemu-10.2.4 --output .cache/zftrace.so
```

The compiler and GLib development headers are required; QEMU must be built with
plugin support. Compiled plugins are external local inputs and never committed.
A filename alone does not verify an external binary: keep the built plugin next
to the reviewed source and record its SHA256 (the launch manifest does this).

Use it from the CLI with one or more `--plugin SPEC` options (default sessions
never load a plugin):

```sh
python3 -m zf_qemu run --config /path/to/local-config.json \
  --plugin .cache/zftrace.so,out=/tmp/zf-trace.jsonl,calls=0x40160040,cpu=0

python3 -m zf_qemu run --config /path/to/local-config.json --check-only \
  --plugin .cache/zftrace.so,out=/tmp/zf-trace.jsonl,calls=0x40160040
```

Add `funcs=/path/to/functions.txt` with `after=0xADDR` (and optionally
`afterx0=VALUE,cap=N`) to observe function calls only after a trigger, for
example `--plugin .cache/zftrace.so,out=/tmp/zf-trace.jsonl,funcs=/tmp/functions.txt,after=0x40160040,afterx0=7,cap=2`.

`SPEC` is `path[,key=value...]`. Supported keys: `out` (required, new file
created exclusively with mode 0600), `cpu` (0-15, omitted means all vCPUs),
`calls` (colon-separated even nonzero instruction addresses), `mcalls` (colon-separated nonzero addresses for the M4/ARMv7-M vCPU: bit 0 is masked off so Thumb addresses are accepted after normalization; entries share the 32-address `MAX_CALLS` limit with `calls` and any duplicate after masking is rejected), `lo`/`hi`
(memory interval, end-exclusive), `pclo`/`pchi` (code interval, end-exclusive),
`limit` (total records, 1..1000000, default 10000), `per_site` (records per
distinct CPU/kind/PC/address, 1..1000000, default 4), `app_log` (AArch64
application-ring entry address, 4-byte aligned), `access` (watch direction:
`write` default, `read`, or `both`), `funcs` (path to a non-empty function-address
list: one even nonzero instruction address per line, blank lines and `#` comments
allowed, at most 4096 unique addresses; bad or duplicate lines are rejected
before the output file is created), `after` (even nonzero trigger address,
requires `funcs`), `afterx0` (requires `after`; trigger only when x0 equals this
value) and `cap` (1..1000000, default 1, requires `funcs`; limits per-function
records emitted after the trigger). The trigger address must not also appear in
the `funcs` file. A watch needs all four of `lo`, `hi`, `pclo`, `pchi`;
`app_log` reads x0 as an opaque object address, w1 as selector and w2-w4 as low
32-bit payload values without dereferencing the object.

Observations are JSON Lines: a `start` record (including `calls`/`mcalls` counts,
`funcs` count, `after`, `afterx0` and `cap`), `call`/`read`/`store`/`app_log` records, optional
trigger-gated records (`trigger`, `func`, `func_summary`) and an exit `summary`
with `emitted`/`suppressed` counts and `triggered`. `host_us` is elapsed host
monotonic time, not virtual camera time or hardware latency. Call records carry
vCPU, PC, `arch` (`m4` for `mcalls` matches, `aarch64` when the vCPU exposes x-registers,
otherwise `arm`), four argument registers and the link register (unavailable
registers are `null`). `mcalls` entries match the aligned Thumb PC (bit 0 ignored) and
never fire on an AArch64 vCPU. With `funcs`, calls before the trigger only increment each
function's `before` count; a matching trigger emits one `trigger` record
(`host_us`/`cpu`/`pc`/`x0`/`link`) and sets `triggered`; after the trigger, each
call increments `after` and the first `cap` calls try to emit a `func` record
(still subject to `limit`/`per_site`) with `args`, `link`, `before`, `after`
and `new` (`before == 0`). Without `after`, functions are treated as triggered
from the start (`before` is 0 and `new` is true). At exit, each function with
`after > 0` emits a `func_summary` (`pc`/`before`/`after`/`new`) before the
final `summary`; `emitted`/`suppressed`/`sites` count only admitted observation
records, not `start`, `func_summary` or `summary`. Unknown or duplicate options,
odd or duplicate `calls` addresses, zero/duplicate `mcalls` addresses or `calls`/`mcalls`
collisions after masking, odd or duplicate function/trigger addresses, bad or duplicate `funcs`
lines, trigger address present in `funcs`, incomplete ranges, odd `app_log`
addresses, `after` without `funcs`, `afterx0` without `after`, `cap` without
`funcs`, zero/out-of-range `cap` and existing output paths are rejected before
execution. Trace values stay local and may contain guest memory contents;
review before sharing.

Run the synthetic, firmware-free checks (they skip when the local QEMU build,
plugin header or AArch64 cross toolchain is absent):

```sh
python3 -m unittest tests.test_trace_plugin -v
```

The test builds a tiny AArch64 `-M virt` guest and a minimal `mps2-an386`
Cortex-M4 bare-metal ELF (generated in Python; no cross toolchain needed), runs
them under the Zf QEMU build with the newly compiled plugin, and verifies
call/read/store/app_log records, filtering, bounds, `mcalls`/Thumb matching and
`arch` fields, runtime option validation (`funcs`/`after`/`afterx0`/`cap`/`mcalls`
accepted) and rejected configurations. Real Zf addresses must come from the
caller (for example the Zf EG decompilation resources); none are hardcoded
here.
