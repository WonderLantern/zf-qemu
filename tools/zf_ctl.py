#!/usr/bin/env python3
"""small client for the zf-qemu loopback WebUI API.

Reads the per-session token from the page (no unauthenticated socket) and
issues JSON requests; prints the JSON reply or saves binary frames/logs.

  zf_ctl.py [--url http://127.0.0.1:8766] status|start|stop|pause|resume|restart
  zf_ctl.py --url ... key <name> [--repeat N]
  zf_ctl.py --url ... control <kind> key=value ...
  zf_ctl.py --url ... frame <lcd|evf> [outfile]
  zf_ctl.py --url ... log [outfile]
"""
import argparse, json, re, sys, urllib.request
from pathlib import Path

def http(base, path, data=None, token=None, timeout=30):
    headers = {}
    if token:
        headers["x-zf-token"] = token
    if data is not None:
        raw = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(raw))
        req = urllib.request.Request(base + path, data=raw, headers=headers, method="POST")
    else:
        req = urllib.request.Request(base + path, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")

def token(base):
    body, _ = http(base, "/")
    m = re.search(r"const token='([^']+)'", body.decode("utf-8", "replace"))
    if not m:
        raise SystemExit("session token not found on page")
    return m.group(1)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8766")
    ap.add_argument("command")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()
    base = args.url.rstrip("/")
    cmd = args.command
    try:
        if cmd in ("status", "log", "frame"):
            tok = None
        else:
            tok = token(base)
        if cmd == "status":
            body, _ = http(base, "/api/state")
            print(json.dumps(json.loads(body), indent=2, ensure_ascii=False))
        elif cmd == "log":
            body, _ = http(base, "/api/log")
            if args.args:
                Path(args.args[0]).write_bytes(body); print(f"saved {len(body)} bytes -> {args.args[0]}")
            else:
                sys.stdout.write(body.decode("utf-8", "replace"))
        elif cmd == "frame":
            view = args.args[0] if args.args else "lcd"
            body, ctype = http(base, "/api/frame?view=" + view)
            if args.args[1:]:
                Path(args.args[1]).write_bytes(body); print(f"saved {len(body)} bytes -> {args.args[1]}")
            else:
                sys.stdout.buffer.write(body)
        elif cmd in ("start", "stop", "pause", "resume", "restart"):
            path = {"start": "/api/start", "stop": "/api/stop", "pause": "/api/vm/pause",
                    "resume": "/api/vm/resume", "restart": "/api/vm/restart"}[cmd]
            body, _ = http(base, path, data={}, token=tok)
            print(json.dumps(json.loads(body), indent=2, ensure_ascii=False))
        elif cmd == "key":
            if not args.args:
                raise SystemExit("key needs a name")
            body, _ = http(base, "/api/input", data={"key": args.args[0], "repeat": args.repeat}, token=tok)
            print(json.dumps(json.loads(body), indent=2, ensure_ascii=False))
        elif cmd == "control":
            if len(args.args) < 2:
                raise SystemExit("control needs kind and key=value pairs")
            data = {"kind": args.args[0]}
            for item in args.args[1:]:
                k, _, v = item.partition("=")
                try: v = json.loads(v)
                except ValueError: pass
                data[k] = v
            body, _ = http(base, "/api/control", data=data, token=tok)
            print(json.dumps(json.loads(body), indent=2, ensure_ascii=False))
        else:
            raise SystemExit("unknown command: " + cmd)
    except Exception as exc:
        raise SystemExit(f"zf_ctl: {exc}")

if __name__ == "__main__":
    main()
