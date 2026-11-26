#!/usr/bin/env python3
"""SOCKS5 listeners for the provider's HTTP proxies.

provider proxy slots dial SOCKS5. The exits in ~/.urnetwork/proxy.http speak
HTTP CONNECT. One listener on 127.0.0.1 per upstream lets the miner use them.
Listeners have no auth and accept only local connections. Upstream credentials
stay in proxy.http.
"""

from __future__ import annotations

import base64
import json
import os
import select
import socket
import sys
import threading
from pathlib import Path

STATE = Path(os.environ.get("URNETWORK_STATE_DIR") or (Path.home() / ".urnetwork"))
UPSTREAM = STATE / "proxy.http"
MINER_PROXY = STATE / "proxy"
PORT_MAP = STATE / "proxy.map"
BASE_PORT = 18001


def load_credentials() -> dict[tuple[str, int], tuple[str, str]]:
    raw = json.loads(UPSTREAM.read_text())
    creds = {}
    for address in raw.get("servers") or {}:
        hostport, user, password = address.rsplit(":", 2)
        host, port = hostport.rsplit(":", 1)
        creds[(host, int(port))] = (user, password)
    if not creds:
        raise SystemExit(f"no upstreams in {UPSTREAM}")
    return creds


def load_plan(creds: dict[tuple[str, int], tuple[str, str]]) -> list[tuple[int, str, int, str, str]]:
    """Keep each upstream on its saved local port so its provider client stays the same."""
    plan = []
    used = set()
    if PORT_MAP.is_file():
        data = json.loads(PORT_MAP.read_text())
        for row in data.get("listeners") or []:
            key = (row["host"], int(row["port"]))
            if key not in creds:
                continue
            user, password = creds[key]
            plan.append((int(row["local"]), key[0], key[1], user, password))
            used.add(key)
    next_port = max((item[0] for item in plan), default=BASE_PORT - 1) + 1
    for host, port in sorted(key for key in creds if key not in used):
        user, password = creds[(host, port)]
        plan.append((next_port, host, port, user, password))
        next_port += 1
    plan.sort(key=lambda item: item[0])
    return plan


def write_port_map(plan: list[tuple[int, str, int, str, str]]) -> None:
    listeners = [{"local": local, "host": host, "port": port} for local, host, port, _user, _password in plan]
    temporary = PORT_MAP.with_suffix(".tmp")
    temporary.write_text(json.dumps({"listeners": listeners}, indent=2) + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, PORT_MAP)


def write_miner_proxy(plan: list[tuple[int, str, int, str, str]]) -> None:
    servers = {f"127.0.0.1:{local}": "" for local, _host, _port, _user, _password in plan}
    temporary = MINER_PROXY.with_suffix(".tmp")
    temporary.write_text(json.dumps({"auths": {}, "servers": servers}, indent=2) + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, MINER_PROXY)


def recvn(sock: socket.socket, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise ConnectionError("short read")
        data += chunk
    return data


def http_connect(upstream: tuple[str, int, str, str], host: str, port: int) -> socket.socket:
    address, upstream_port, user, password = upstream
    remote = socket.create_connection((address, upstream_port), 20)
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    target = f"[{host}]" if ":" in host else host
    request = (
        f"CONNECT {target}:{port} HTTP/1.1\r\n"
        f"Host: {target}:{port}\r\n"
        f"Proxy-Authorization: Basic {token}\r\n"
        "\r\n"
    )
    remote.sendall(request.encode())
    header = b""
    while b"\r\n\r\n" not in header:
        chunk = remote.recv(4096)
        if not chunk:
            remote.close()
            raise ConnectionError("proxy closed before a response")
        header += chunk
        if len(header) > 65536:
            remote.close()
            raise ConnectionError("proxy response is too large")
    status = header.split(b"\r\n", 1)[0]
    if b" 200 " not in status:
        remote.close()
        raise ConnectionError(status.decode("latin1", "replace")[:80])
    return remote


def reject(sock: socket.socket, code: int) -> None:
    try:
        sock.sendall(bytes([5, code, 0, 1, 0, 0, 0, 0, 0, 0]))
    except OSError:
        pass


def relay(left: socket.socket, right: socket.socket) -> None:
    sockets = [left, right]
    try:
        while True:
            readable, _, _ = select.select(sockets, [], [], 300)
            if not readable:
                break
            for source in readable:
                target = right if source is left else left
                data = source.recv(65536)
                if not data:
                    return
                target.sendall(data)
    except OSError:
        return
    finally:
        for item in (left, right):
            try:
                item.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            item.close()


def serve(conn: socket.socket, upstream: tuple[str, int, str, str]) -> None:
    remote = None
    try:
        conn.settimeout(30)
        version, nmethods = recvn(conn, 2)
        methods = recvn(conn, nmethods)
        if version != 5 or 0 not in methods:
            conn.sendall(b"\x05\xff")
            return
        conn.sendall(b"\x05\x00")
        version, command, _, kind = recvn(conn, 4)
        if version != 5 or command != 1:
            reject(conn, 7)
            return
        if kind == 1:
            host = socket.inet_ntoa(recvn(conn, 4))
        elif kind == 3:
            length = recvn(conn, 1)[0]
            host = recvn(conn, length).decode()
        elif kind == 4:
            host = socket.inet_ntop(socket.AF_INET6, recvn(conn, 16))
        else:
            reject(conn, 8)
            return
        port = int.from_bytes(recvn(conn, 2), "big")
        remote = http_connect(upstream, host, port)
        conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
        conn.settimeout(None)
        relay(conn, remote)
        remote = None
        conn = None
    except Exception as exc:
        print(f"slot {upstream[0]}: {exc}", file=sys.stderr, flush=True)
        if conn is not None:
            reject(conn, 1)
    finally:
        for item in (conn, remote):
            if item is not None:
                try:
                    item.close()
                except OSError:
                    pass


def listen(port: int, upstream: tuple[str, int, str, str]) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(128)
    print(f"127.0.0.1:{port} -> {upstream[0]}:{upstream[1]}", flush=True)
    while True:
        conn, _ = server.accept()
        threading.Thread(target=serve, args=(conn, upstream), daemon=True).start()


def main() -> None:
    plan = load_plan(load_credentials())
    write_port_map(plan)
    write_miner_proxy(plan)
    print(f"{len(plan)} local SOCKS5 listeners", flush=True)
    threads = []
    for local, host, port, user, password in plan:
        thread = threading.Thread(
            target=listen,
            args=(local, (host, port, user, password)),
            daemon=True,
        )
        thread.start()
        threads.append(thread)
    for thread in threads:
        thread.join()


if __name__ == "__main__":
    main()
