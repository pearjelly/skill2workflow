"""Measure durable trigger admission, control-plane latency under slow I/O and fan-out over loopback TCP."""

import argparse
import asyncio
import json
import math
import secrets
import signal
import statistics
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def workflow(name, origin):
    branch = name == "parallel"
    keys = [f"call_{i}" for i in range(4 if branch else 1)]
    nodes = [{"id": "start", "type": "start", "on_success": "fan" if branch else keys[0]}]
    if branch:
        nodes.append({"id": "fan", "type": "parallel", "branches": keys, "on_success": "end"})
    for key in keys:
        nodes.append({"id": key, "type": "tool_call", "connector": {"id": "http", "kind": "http",
                      "request": {"url": origin + "/" + name, "method": "GET", "timeout_ms": 60000}},
                      "on_success": "end", "on_failure": "fail"})
    nodes.extend([{"id": "end", "type": "end"}, {"id": "fail", "type": "failure"}])
    edges = [(n["id"], n[f]) for n in nodes for f in ("on_success", "on_failure") if f in n]
    if branch:
        edges.extend(("fan", k) for k in keys)
    return {"schema_version": "0.3.0", "entry": "start",
            "workflow": {"id": name, "version": "1", "name": name, "status": "draft"},
            "nodes": [{**n, "title": n["id"]} for n in nodes],
            "edges": [{"id": a + "_" + b, "from": a, "to": b} for a, b in edges]}


def serve(root, origin):
    from skill2workflow.service import RuntimeService, ServiceConfig
    state = root / "state"
    vault = root / "credential"
    for directory in (state, vault):
        directory.mkdir(mode=0o700)
    config = ServiceConfig("127.0.0.1", 0, state, "sqlite", root / "token", vault, http_allowed_origins=(origin,))
    runtime = RuntimeService(config)
    for name in ("parallel", "slow"):
        runtime.control_plane.publish_workflow(workflow(name, origin))
    signal.signal(signal.SIGTERM, runtime.request_shutdown_from_signal)
    runtime.serve(lambda srv: print(srv.server_address[1], flush=True))


class Connection:
    def __init__(self, reader, writer, token):
        self.reader, self.writer, self.token = reader, writer, token

    async def request(self, method, path, payload=None):
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
        message = (f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {self.token}\r\n"
                   f"Content-Length: {len(body)}\r\nContent-Type: application/json\r\n\r\n").encode()
        self.writer.write(message + body)
        await self.writer.drain()
        header = await self.reader.readuntil(b"\r\n\r\n")
        lines = header.split(b"\r\n")
        status = int(lines[0].split()[1])
        size = next(int(row.partition(b":")[2]) for row in lines if row.lower().startswith(b"content-length:"))
        data = json.loads(await self.reader.readexactly(size))
        if status not in (200, 202):
            raise RuntimeError(f"{method} {path} gave {status}: {data}")
        return data


async def measure(root, admissions):
    release, hundred = asyncio.Event(), asyncio.Event()
    active = peak = 0
    async def upstream(reader, writer):
        nonlocal active, peak
        try:
            while header := await reader.readuntil(b"\r\n\r\n"):
                if b" /slow " in header.split(b"\r\n", 1)[0]:
                    active += 1
                    peak = max(active, peak)
                    if active >= 100:
                        hundred.set()
                    try:
                        stop = asyncio.create_task(release.wait())
                        closed = asyncio.create_task(reader.read(1))
                        done, pending = await asyncio.wait((stop, closed), return_when=asyncio.FIRST_COMPLETED)
                        for task in pending:
                            task.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        if closed in done:
                            return
                    finally:
                        active -= 1
                else:
                    await asyncio.sleep(.1)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Type: application/json\r\n\r\n{}")
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    upstream_server = await asyncio.start_server(upstream, "127.0.0.1", 0, backlog=256)
    origin = f"http://127.0.0.1:{upstream_server.sockets[0].getsockname()[1]}"
    token = secrets.token_hex(24)
    token_file = root / "token"
    token_file.write_text(token)
    token_file.chmod(0o600)
    child = await asyncio.create_subprocess_exec(sys.executable, __file__, "--serve", str(root), origin,
                                                  stdout=subprocess.PIPE)
    sockets = []
    try:
        port = int(await asyncio.wait_for(child.stdout.readline(), 15))
        async def connect():
            return Connection(*await asyncio.open_connection("127.0.0.1", port), token)
        sockets = list(await asyncio.gather(*(connect() for _ in range(32))))
        async def trigger(c, name, wait=False):
            return await c.request("POST", f"/api/v1/triggers/{name}/1" + ("?wait_ms=3000" if wait else ""), {})
        warm = await trigger(sockets[0], "parallel", True)
        if warm["run_status"] != "completed":
            raise RuntimeError("parallel warmup failed")
        parallel = []
        for _ in range(5):
            started = time.perf_counter()
            if (await trigger(sockets[0], "parallel", True))["run_status"] != "completed":
                raise RuntimeError("parallel workflow did not complete")
            parallel.append((time.perf_counter() - started) * 1000)

        async def flood(count):
            jobs = []
            pending = iter(range(count))
            async def send(c):
                for _ in pending:
                    reply = await trigger(c, "slow")
                    jobs.append(reply["run_id"])
            await asyncio.gather(*(send(c) for c in sockets))
            return jobs

        running = await flood(100)
        await asyncio.wait_for(hundred.wait(), 30)
        # The client uses 32 persistent HTTP connections. All measured jobs are
        # distinct and the already-active slow workflows keep producing pressure.
        started = time.perf_counter()
        admitted = await flood(admissions)
        rate = admissions / (time.perf_counter() - started)
        if len(set(running + admitted)) != admissions + 100:
            raise RuntimeError("durable receipt lost or duplicated a run")
        read, cancel = [], []
        for run in running:
            for method, target, body, samples in (("GET", "/runs/" + run, None, read),
                                                   ("POST", "/runs/" + run + "/cancel", {}, cancel)):
                started = time.perf_counter()
                await sockets[0].request(method, target, body)
                samples.append((time.perf_counter() - started) * 1000)
        def p99(values):
            return sorted(values)[math.ceil(.99 * len(values)) - 1]
        return {"admissions": admissions, "trigger_requests_per_second": rate, "read_p99_ms": p99(read),
                "cancel_p99_ms": p99(cancel), "parallel_4x100ms_median_ms": statistics.median(parallel),
                "peak_upstream_in_flight": peak, "http_429": 0}
    finally:
        for socket in sockets:
            socket.writer.close()
        release.set()
        child.terminate()
        try:
            await asyncio.wait_for(child.wait(), 30)
        except TimeoutError:
            child.kill()
            await child.wait()
        upstream_server.close()
        await upstream_server.wait_closed()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", nargs=2, help=argparse.SUPPRESS)
    parser.add_argument("--admissions", type=int, default=500)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.serve:
        serve(Path(args.serve[0]), args.serve[1])
        return 0
    with TemporaryDirectory(prefix="skill2workflow-http-") as root:
        report = asyncio.run(measure(Path(root), args.admissions))
    checks = {"throughput": report["trigger_requests_per_second"] >= 1000, "reads": report["read_p99_ms"] < 30,
              "cancel": report["cancel_p99_ms"] < 30, "parallel": report["parallel_4x100ms_median_ms"] <= 150,
              "zero_429": report["http_429"] == 0, "slow_flows": report["peak_upstream_in_flight"] >= 100}
    print(json.dumps({"results": report, "checks": checks}, indent=2))
    return int(args.check and not all(checks.values()))


if __name__ == "__main__":
    sys.exit(main())
