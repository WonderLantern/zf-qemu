#!/usr/bin/env python3
"""aggregate QEMU memory_region_ops read/write trace lines.

Port of z63-tools/trace_report.py with a --json output option.  Intended to
sit behind QEMU's own tracepoints:
  qemu-system-aarch64 ... --trace enable=memory_region_ops_read \
      --trace enable=memory_region_ops_write -D <trace.log>
and then: trace_report.py <trace.log> [--top N] [--json]
"""
import argparse, collections, json, re, sys

LINE = re.compile(
    r"memory_region_ops_(read|write) cpu (\d+) mr \S+ "
    r"addr (0x[0-9a-f]+) value (0x[0-9a-f]+) size (\d+) name '([^']*)'")


def analyze(path, top=20):
    reads = collections.Counter()
    writes = collections.Counter()
    values = collections.defaultdict(collections.Counter)
    region = collections.Counter()
    total = 0
    with open(path, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            m = LINE.match(line)
            if not m:
                continue
            kind, _cpu, addr, value, _size, name = m.groups()
            total += 1
            key = (name, int(addr, 16))
            region[name] += 1
            if kind == "read":
                reads[key] += 1
                values[key][value] += 1
            else:
                writes[key] += 1
    if not total:
        raise ValueError("no memory_region_ops_* lines in %s" % path)
    stuck = []
    for key, n in reads.items():
        if n >= 8 and len(values[key]) == 1:
            stuck.append({"region": key[0], "addr": hex(key[1]), "reads": n,
                          "value": next(iter(values[key]))})
    stuck.sort(key=lambda x: -x["reads"])
    most_read = []
    for key, n in reads.most_common(top):
        v = values[key]
        most_read.append({"region": key[0], "addr": hex(key[1]), "reads": n,
                          "distinct_values": len(v),
                          "answers": [{"value": k, "count": c} for k, c in v.most_common(3)]})
    return {
        "accesses": total,
        "regions": [{"region": k, "accesses": n} for k, n in region.most_common()],
        "most_read": most_read,
        "stuck_candidates": stuck[:top],
        "most_written": [{"region": k[0], "addr": hex(k[1]), "writes": n}
                         for k, n in writes.most_common(10)],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        report = analyze(args.log, args.top)
    except ValueError as exc:
        sys.exit(str(exc))
    if args.json:
        print(json.dumps(report, indent=2))
        return
    print("accesses: %d\n" % report["accesses"])
    print("%-26s %8s" % ("region", "accesses"))
    for row in report["regions"]:
        print("%-26s %8d" % (row["region"], row["accesses"]))
    print("\nmost-read registers")
    print("%-26s %-13s %7s %7s  %s" % ("region", "addr", "reads", "values", "answers"))
    for row in report["most_read"]:
        sample = ", ".join("%s x%d" % (a["value"], a["count"]) for a in row["answers"])
        print("%-26s %-13s %7d %7d  %s" % (row["region"], row["addr"], row["reads"],
                                           row["distinct_values"], sample[:58]))
    if report["stuck_candidates"]:
        print("\nread repeatedly, one answer only -- candidates for behaviour")
        for row in report["stuck_candidates"]:
            print("  %-26s %-13s %6d reads, always %s" % (row["region"], row["addr"], row["reads"], row["value"]))
    print("\nmost-written registers")
    for row in report["most_written"]:
        print("  %-26s %-13s %7d" % (row["region"], row["addr"], row["writes"]))


if __name__ == "__main__":
    main()
