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

`SPEC` is `path[,key=value...]`. Supported keys: `out` (required, new file
created exclusively with mode 0600), `cpu` (0-15, omitted means all vCPUs),
`calls` (colon-separated even nonzero instruction addresses), `lo`/`hi`
(memory interval, end-exclusive), `pclo`/`pchi` (code interval, end-exclusive),
`limit` (total records, 1..1000000, default 10000), `per_site` (records per
distinct CPU/kind/PC/address, 1..1000000, default 4), `app_log` (AArch64
application-ring entry address, 4-byte aligned), and `access` (watch direction:
`write` default, `read`, or `both`). A watch needs all four of `lo`, `hi`,
`pclo`, `pchi`; `app_log` reads x0 as an opaque object address, w1 as selector
and w2-w4 as low 32-bit payload values without dereferencing the object.

Observations are JSON Lines: a `start` record, `call`/`read`/`store`/`app_log`
records and an exit `summary` with `emitted`/`suppressed` counts. `host_us` is
elapsed host monotonic time, not virtual camera time or hardware latency.
Call records carry vCPU, PC, four argument registers and the link register
(unavailable registers are `null`). Unknown or duplicate options, odd or
duplicate call addresses, incomplete ranges, odd `app_log` addresses and
existing output paths are rejected before execution. Trace values stay local
and may contain guest memory contents; review before sharing.

Run the synthetic, firmware-free checks (they skip when the local QEMU build,
plugin header or AArch64 cross toolchain is absent):

```sh
python3 -m unittest tests.test_trace_plugin -v
```

The test builds a tiny AArch64 `-M virt` guest, runs it under the Zf QEMU
build with the newly compiled plugin, and verifies call/read/store/app_log
records, filtering, bounds and rejected configurations. Real Zf addresses must
come from the caller (for example the Zf EG decompilation resources); none are
hardcoded here.
