#!/usr/bin/env python3
"""Attach to a running Zf QEMU run's gdb.sock and probe A53 breakpoints.

The helper RSP client and A53 register decoder are self-contained here so the
tool has no sibling-module dependency.  Only explicit addresses passed on the
command line are probed; it never writes registers or memory.
"""
import argparse, json, re, socket, sys, time
from pathlib import Path


class Rsp:
    def __init__(self, path, timeout=30.0):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        self.s.connect(path)
        self.buf = bytearray()

    def _read_byte(self, timeout):
        if timeout is not None:
            self.s.settimeout(timeout)
        while not self.buf:
            chunk = self.s.recv(4096)
            if not chunk:
                raise EOFError
            self.buf.extend(chunk)
        b = self.buf[0]
        del self.buf[0]
        return b

    def send_raw(self, body, timeout=30.0):
        if isinstance(body, str):
            body = body.encode('latin1')
        ck = sum(body) & 0xff
        pkt = b'$' + body + b'#' + ('%02x' % ck).encode()
        self.s.sendall(pkt)
        while True:
            b = self._read_byte(timeout)
            if b == ord('+'):
                return
            if b == ord('-'):
                self.s.sendall(pkt)
                continue
            raise RuntimeError('unexpected byte %r while waiting for ack' % b)

    def recv_packet(self, timeout=None):
        while True:
            b = self._read_byte(timeout)
            if b in (ord('+'), ord('-')):
                continue
            if b == 0x03:
                return '^C'
            if b == ord('$'):
                break
            raise RuntimeError('bad framing byte 0x%02x' % b)
        raw = bytearray()
        while True:
            b = self._read_byte(timeout)
            if b == ord('#'):
                break
            raw.append(b)
        c1 = self._read_byte(timeout)
        c2 = self._read_byte(timeout)
        got = (int(chr(c1), 16) << 4) | int(chr(c2), 16)
        if got != (sum(raw) & 0xff):
            self.s.sendall(b'-')
            raise RuntimeError('bad checksum')
        try:
            self.s.sendall(b'+')
        except OSError:
            pass
        out = bytearray()
        esc = False
        for b in raw:
            if esc:
                out.append(b ^ 0x20)
                esc = False
            elif b == 0x7d:
                esc = True
            else:
                out.append(b)
        return out.decode('latin1')

    def request(self, body, timeout=30.0):
        self.send_raw(body, timeout=timeout)
        return self.recv_packet(timeout)

def list_threads(r):
    ids = []
    rep = r.request('qfThreadInfo')
    if rep.startswith('m'):
        ids += [x for x in rep[1:].split(',') if x]
    for _ in range(64):
        rep = r.request('qsThreadInfo')
        if not rep or rep == 'l':
            break
        if rep.startswith('m'):
            ids += [x for x in rep[1:].split(',') if x]
        else:
            break
    return ids

def parse_a53_regs(hexstr):
    raw = bytes.fromhex(hexstr)
    out = {}
    names = ['x%d' % i for i in range(31)] + ['sp', 'pc']
    for i, n in enumerate(names):
        if (i + 1) * 8 <= len(raw):
            out[n] = '0x%016x' % int.from_bytes(raw[i*8:(i+1)*8], 'little')
    if len(raw) >= 268:
        out['cpsr'] = '0x%08x' % int.from_bytes(raw[264:268], 'little')
    out['_bytes'] = len(raw)
    return out

def read_mem(r, addr, n):
    try:
        rep = r.request('m%x,%x' % (addr, n))
    except Exception as e:
        return {'err': repr(e)}
    if not rep or rep.startswith('E'):
        return {'err': rep}
    if not re.fullmatch(r'[0-9a-fA-F]+', rep):
        return {'err': 'badhex:' + rep[:60]}
    return {'hex': rep.lower()}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--bp", action="append", required=True)
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--max", type=int, default=1)
    ap.add_argument("--attach-timeout", type=float, default=30.0)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--stack", type=int, default=0)
    ap.add_argument("--dump", action="append", default=[])
    args = ap.parse_args()
    bps = [int(x, 0) for x in args.bp]
    sock = args.run / "gdb.sock"
    deadline_wait = time.monotonic() + args.attach_timeout
    while not sock.exists() and time.monotonic() < deadline_wait:
        time.sleep(0.05)
    if not sock.exists():
        print(json.dumps({"kind": "error", "msg": "gdb.sock missing", "path": str(sock)}))
        return 2
    emits = []
    def emit(row):
        emits.append(row)
        if args.out is None:
            print(json.dumps(row, ensure_ascii=False), flush=True)
    r = Rsp(str(sock), timeout=30.0)
    rc = 1
    try:
        r.request("qSupported:multiprocess+;swbreak+;hwbreak+;qXfer:features:read+")
        r.request("?")
        ids = list_threads(r)
        tid = next((t for t in ids if t.startswith("p01.")), None)
        if tid is None:
            emit({"kind": "error", "msg": "no p01 thread", "threads": ids})
            return 2
        r.request("Hg" + tid)
        r.request("Hc" + tid)
        added = []
        for bp in bps:
            reply = r.request("Z0,%x,4" % bp)
            emit({"kind": "bp_add", "addr": hex(bp), "reply": reply})
            if reply == "OK":
                added.append(bp)
        if not added:
            emit({"kind": "error", "msg": "no breakpoint accepted"})
            return 2
        r.send_raw("c")
        deadline = time.monotonic() + args.seconds
        hits = 0
        while hits < args.max:
            remain = deadline - time.monotonic()
            if remain <= 0:
                emit({"kind": "timeout"})
                break
            try:
                pkt = r.recv_packet(timeout=remain)
            except (socket.timeout, TimeoutError):
                emit({"kind": "timeout"})
                break
            if pkt.startswith(("W", "X")):
                emit({"kind": "exit", "pkt": pkt})
                break
            if not pkt.startswith(("S", "T")):
                emit({"kind": "other", "pkt": pkt})
                r.send_raw("c")
                continue
            mt = re.search(r"thread:([^;]+);", pkt)
            stid = mt.group(1) if mt else tid
            try:
                r.request("Hg" + stid)
                r.request("Hc" + stid)
            except Exception:
                pass
            gg = r.request("g")
            regs = parse_a53_regs(gg)
            pc = int(regs.get("pc", "0"), 16)
            if pc not in added:
                emit({"kind": "stop_other", "pc": regs.get("pc"), "pkt": pkt})
                r.send_raw("c")
                continue
            hits += 1
            row = {"kind": "hit", "n": hits, "pc": regs.get("pc"), "tid": stid, "regs": regs}
            if args.stack > 0:
                sp = int(regs.get("sp", "0"), 16)
                row["stack"] = read_mem(r, sp & ~7, args.stack)
            if args.dump:
                row["mem"] = []
                for d in args.dump:
                    a, n = d.split(":")
                    row["mem"].append({"addr": hex(int(a, 0)), "len": int(n, 0),
                                       **read_mem(r, int(a, 0), int(n, 0))})
            emit(row)
            if hits >= args.max:
                break
            r.request("z0,%x,4" % pc)
            r.send_raw("s")
            try:
                r.recv_packet(timeout=10)
            except Exception:
                pass
            r.request("Z0,%x,4" % pc)
            r.send_raw("c")
        rc = 0 if any(x.get("kind") == "hit" for x in emits) else 1
    except Exception as exc:
        emit({"kind": "error", "err": repr(exc)})
        rc = 1
    finally:
        try:
            r.send_raw("D")
        except Exception:
            pass
        if args.out:
            args.out.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in emits) + "\n", encoding="utf-8")
    return rc

if __name__ == "__main__":
    raise SystemExit(main())
