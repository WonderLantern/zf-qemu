#!/usr/bin/env python3
"""one-command WebUI smoke for zf-qemu (offline, local firmware).

Starts the WebUI on an ephemeral loopback port, starts a session, runs
tools/verify_ui.py against it, stops the session, then verifies that the
session's QEMU socket is gone (falling back to a QMP quit if necessary).
Outputs a JSON receipt.  Runs the checked-out repository (--repo, default cwd).
"""
import argparse, json, os, re, signal, socket, subprocess, sys, time, urllib.request
from pathlib import Path


def req(base, path, data=None, headers=None, timeout=20):
    h = dict(headers or {})
    if data is not None:
        data = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
        h.setdefault("Content-Length", str(len(data)))
        request = urllib.request.Request(base + path, data=data, headers=h, method="POST")
    else:
        request = urllib.request.Request(base + path, headers=h)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status, response.read()


def qmp_quit(run_path):
    """Ask the session's QEMU to quit through its own QMP socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5)
        connection.connect(str(Path(run_path) / "qmp.sock"))
        stream = connection.makefile("rwb", buffering=0)
        if not stream.readline():
            raise ConnectionError("QMP greeting missing")
        for request in ({"execute": "qmp_capabilities"}, {"execute": "quit"}):
            stream.write((json.dumps(request) + "\n").encode())
            while True:
                line = stream.readline()
                if not line:
                    break
                reply = json.loads(line)
                if "event" not in reply:
                    break


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--port", type=int, default=0, help="0 picks a free loopback port")
    ap.add_argument("--menu", action="store_true")
    ap.add_argument("--timeout", type=float, default=150.0)
    ap.add_argument("--python", default=sys.executable)
    args = ap.parse_args()
    repo = args.repo.resolve()
    out = args.output.resolve()
    if out.exists():
        raise SystemExit(f"refusing existing output directory: {out}")
    out.mkdir(parents=True)
    config = json.loads(args.config.read_text(encoding="utf-8"))
    state_dir = Path(config["state_dir"]).resolve()
    if args.port:
        port = args.port
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
    log_path = out / "web-server.log"
    base = f"http://127.0.0.1:{port}"
    server = None
    error = None
    stop_error = None
    qemu_reaped = None
    t0 = time.monotonic()
    server_log = open(log_path, "w")
    try:
        server = subprocess.Popen(
            [args.python, "-B", "-m", "zf_qemu", "web", "--config", str(args.config), "--port", str(port)],
            cwd=str(repo), stdout=server_log, stderr=subprocess.STDOUT, start_new_session=True)
        html = None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError("web server exited " + str(server.returncode))
            try:
                status, body = req(base, "/", timeout=5)
                if server.poll() is not None:
                    raise RuntimeError("web server exited while probing HTTP")
                html = body.decode("utf-8", "replace")
                break
            except Exception:
                time.sleep(0.1)
        if html is None:
            raise TimeoutError("web server did not answer within 30 s")
        if f"http://127.0.0.1:{port}" not in open(log_path, encoding="utf-8", errors="replace").read():
            raise RuntimeError("port answered by an unexpected server (log lacks our URL)")
        match = re.search(r"const token='([^']+)'", html)
        if not match:
            raise RuntimeError("session token missing from page")
        token = match.group(1)
        status, body = req(base, "/api/start", data={}, headers={"x-zf-token": token}, timeout=30)
        start = json.loads(body)
        run = Path(start["run"]).resolve() if isinstance(start, dict) and start.get("run") else None
        if run is None or run.parent != state_dir / "runs":
            raise RuntimeError(f"started run is not under the configured state_dir/runs: {run}")
        cmd = [args.python, "-B", str(repo / "tools" / "verify_ui.py"), "--url", base,
               "--output", str(out / "verify-ui"), "--timeout", str(args.timeout)]
        if args.menu:
            cmd.append("--menu")
        checked = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout + 60)
        (out / "verify-ui.stdout").write_text(checked.stdout, encoding="utf-8")
        (out / "verify-ui.stderr").write_text(checked.stderr, encoding="utf-8")
        result_json = out / "verify-ui" / "result.json"
        result = json.loads(result_json.read_text(encoding="utf-8")) if result_json.exists() else None
        try:
            req(base, "/api/stop", data={}, headers={"x-zf-token": token}, timeout=20)
        except Exception as exc:
            stop_error = repr(exc)
        # QEMU runs in its own session, so killing the web server is not enough:
        # confirm this run's QMP socket disappears, and ask QMP to quit if not.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and (run / "qmp.sock").exists():
            time.sleep(0.2)
        if (run / "qmp.sock").exists():
            try:
                qmp_quit(run)
            except Exception as exc:
                stop_error = (stop_error + "; " if stop_error else "") + f"qmp quit: {exc!r}"
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and (run / "qmp.sock").exists():
                time.sleep(0.2)
        qemu_reaped = not (run / "qmp.sock").exists()
        receipt = {"start": start, "verify_rc": checked.returncode,
                   "verify_passed": bool(result and result.get("passed")),
                   "verify_checks": len(result.get("checks", [])) if result else 0,
                   "verify_failed": result.get("failed", []) if result else None,
                   "verify_error": result.get("error") if result else None,
                   "port": port, "qemu_reaped": qemu_reaped, "stop_error": stop_error,
                   "seconds": round(time.monotonic() - t0, 2), "menu": args.menu,
                   "output": str(out), "error": None}
    except Exception as exc:
        error = repr(exc)
        receipt = {"error": error, "port": port, "seconds": round(time.monotonic() - t0, 2)}
    finally:
        if server is not None and server.poll() is None:
            try:
                os.killpg(server.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(server.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        server_log.close()
    (out / "smoke-receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2, ensure_ascii=False))
    ok = bool(receipt.get("verify_passed")) and receipt.get("qemu_reaped") is True and receipt.get("error") is None
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
