#!/usr/bin/env python3
"""Keep the miner aligned with proxies.txt.

Reads proxies.txt, checks each line with HTTP CONNECT, and gives every working
proxy its own local SOCKS listener. A line that does not connect is left out of
the miner. With --watch, a later edit of proxies.txt is applied the same way.
Credentials are written to ~/.urnetwork/proxy.http and are not printed.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIST = ROOT / "proxies.txt"
STATE = Path(os.environ.get("URNETWORK_STATE_DIR") or (Path.home() / ".urnetwork"))
UPSTREAM = STATE / "proxy.http"
MINER_PROXY = STATE / "proxy"
PORT_MAP = STATE / "proxy.map"
PROBE = STATE / "proxy.probe.json"
BASE_PORT = 18001


def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def glued_ports(blob: str) -> list[tuple[str, int]]:
    """A port typed onto the end of a password, longest suffix first."""
    found = []
    for length in (5, 4):
        if len(blob) <= length + 8:
            continue
        tail = blob[-length:]
        if tail.isdigit() and 1 <= int(tail) <= 65535:
            found.append((blob[:-length], int(tail)))
    return found


def parse_file(text: str) -> tuple[list[tuple[str, int, str, str]], list[dict]]:
    rows = []
    pending = []
    for line in text.splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = raw.split(":")
        ips = [index for index, part in enumerate(parts) if is_ip(part)]
        if len(ips) != 1:
            pending.append({"host": parts[0][:80], "port": None, "ok": False, "detail": "unreadable line"})
            continue
        index = ips[0]
        if index == 0 and len(parts) >= 4 and parts[1].isdigit():
            rows.append((parts[0], int(parts[1]), parts[2], ":".join(parts[3:])))
        elif index == len(parts) - 2 and parts[-1].isdigit() and index >= 1:
            rows.append((parts[index], int(parts[-1]), parts[0], ":".join(parts[1:index])))
        elif index == 0 and len(parts) == 3:
            pending.append({"host": parts[0], "user": parts[1], "blob": parts[2]})
        else:
            pending.append({"host": parts[index], "port": None, "ok": False, "detail": "unreadable line"})
    return rows, pending


def connect_status(host: str, port: int, user: str, password: str, dest: str) -> str:
    try:
        sock = socket.create_connection((host, port), 8)
        sock.settimeout(8)
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        request = (
            f"CONNECT {dest} HTTP/1.1\r\n"
            f"Host: {dest}\r\n"
            f"Proxy-Authorization: Basic {token}\r\n\r\n"
        )
        sock.sendall(request.encode())
        data = b""
        while b"\r\n" not in data and len(data) < 180:
            chunk = sock.recv(180)
            if not chunk:
                break
            data += chunk
        sock.close()
        status = data.split(b"\r\n", 1)[0].decode("latin1", "replace")
        return "ok" if " 200 " in status else (status[:60] or "empty")
    except Exception as exc:
        return type(exc).__name__


def usable(host: str, port: int, user: str, password: str) -> bool:
    for attempt in (1, 2):
        api = connect_status(host, port, user, password, "api.bringyour.com:443")
        if api == "ok":
            connect = connect_status(host, port, user, password, "connect.bringyour.com:443")
            if connect == "ok":
                print(f"use {host}:{port}", flush=True)
                return True
            print(f"skip {host}:{port} connect={connect}", flush=True)
        else:
            print(f"skip {host}:{port} api={api}", flush=True)
        if attempt == 1:
            time.sleep(1)
    return False


def resolve(text: str) -> tuple[list[tuple[str, int, str, str]], set[tuple[str, int]], list[dict]]:
    rows, pending = parse_file(text)
    seen = set()
    report = []
    unique = []
    for host, port, user, password in rows:
        key = (host, port)
        if key in seen:
            continue
        seen.add(key)
        unique.append((host, port, user, password))
    results = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {pool.submit(usable, *row): row for row in unique}
        for future in as_completed(futures):
            row = futures[future]
            results[(row[0], row[1])] = future.result()
    ok_keys = set()
    corrected = []
    for host, port, user, password in unique:
        if results[(host, port)]:
            ok_keys.add((host, port))
            corrected.append((host, port, user, password))
            continue
        suffix = str(port)
        alt = password[: -len(suffix)] if password.endswith(suffix) and len(password) > len(suffix) + 8 else ""
        if alt and usable(host, port, user, alt):
            ok_keys.add((host, port))
            corrected.append((host, port, user, alt))
            rewrite_password(host, port, user, password, alt)
            continue
        corrected.append((host, port, user, password))
        report.append({"host": host, "port": port, "ok": False, "detail": "rejected"})
    for host, port, _user, _password in corrected:
        if (host, port) in ok_keys and not any(row["host"] == host and row["port"] == port for row in report):
            report.append({"host": host, "port": port, "ok": True, "detail": "connect"})
    unique = corrected
    for item in pending:
        if "blob" not in item:
            report.append({"host": item["host"], "port": item.get("port"), "ok": False, "detail": item["detail"]})
            print(f"skip {item['host']} {item['detail']}", flush=True)
            continue
        matched = None
        for password, port in glued_ports(item["blob"]):
            if usable(item["host"], port, item["user"], password):
                matched = (item["host"], port, item["user"], password)
                break
        if matched and (matched[0], matched[1]) not in seen:
            seen.add((matched[0], matched[1]))
            unique.append(matched)
            ok_keys.add((matched[0], matched[1]))
            report.append({"host": matched[0], "port": matched[1], "ok": True, "detail": "connect"})
        else:
            report.append({"host": item["host"], "port": None, "ok": False, "detail": "missing port"})
            print(f"skip {item['host']} missing port", flush=True)
    return unique, ok_keys, report


def write_json(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def rewrite_password(host: str, port: int, user: str, password: str, alt: str) -> None:
    """Drop a port that was pasted onto the end of a password."""
    if not LIST.is_file():
        return
    text = LIST.read_text(encoding="utf-8")
    old = f"{host}:{port}:{user}:{password}"
    new = f"{host}:{port}:{user}:{alt}"
    if old not in text:
        return
    temporary = LIST.with_suffix(".txt.tmp")
    temporary.write_text(text.replace(old, new, 1))
    os.chmod(temporary, 0o600)
    os.replace(temporary, LIST)
    print(f"fixed {host}:{port} password had the port pasted on the end", flush=True)


def apply(parsed: list[tuple[str, int, str, str]], ok_keys: set[tuple[str, int]], report: list[dict]) -> bool:
    """Return True when the miner was restarted onto a new proxy set.

    Only proxies that connect stay on the miner. A rejected line is removed
    from the provider on the next check.
    """
    existing = []
    if PORT_MAP.is_file():
        try:
            existing = json.loads(PORT_MAP.read_text()).get("listeners") or []
        except (OSError, json.JSONDecodeError):
            existing = []
    by_key = {(host, port): (user, password) for host, port, user, password in parsed}
    wanted = set(ok_keys)
    if not wanted:
        print("no working proxies; the miner was left unchanged", flush=True)
        write_json(PROBE, {"checked_at": datetime.now(timezone.utc).isoformat(), "proxies": report})
        return False
    kept = [row for row in existing if (row.get("host"), int(row.get("port") or 0)) in wanted]
    known = {(row["host"], int(row["port"])) for row in kept}
    next_port = max((int(row["local"]) for row in kept), default=BASE_PORT - 1) + 1
    for host, port in sorted(wanted - known):
        kept.append({"local": next_port, "host": host, "port": port})
        next_port += 1
    kept.sort(key=lambda row: int(row["local"]))
    current = {(row.get("host"), int(row.get("port") or 0)) for row in existing}
    changed = current != wanted
    servers = {
        f"{row['host']}:{int(row['port'])}:{by_key[(row['host'], int(row['port']))][0]}:{by_key[(row['host'], int(row['port']))][1]}": ""
        for row in kept
    }
    previous = UPSTREAM.read_text(encoding="utf-8") if UPSTREAM.is_file() else ""
    encoded = json.dumps({"auths": {}, "servers": servers}, indent=2) + "\n"
    credentials_changed = previous != encoded
    write_json(UPSTREAM, {"auths": {}, "servers": servers})
    write_json(PORT_MAP, {"listeners": kept})
    write_json(PROBE, {"checked_at": datetime.now(timezone.utc).isoformat(), "proxies": report})
    if not changed and not credentials_changed:
        print(f"unchanged {len(kept)} proxies", flush=True)
        return False
    removed = sorted(f"{host}:{port}" for host, port in current - wanted)
    if removed:
        print("disconnected " + ", ".join(removed), flush=True)
    print(f"applying {len(kept)} proxies", flush=True)
    subprocess.run(["pm2", "restart", "sn25-proxy-socks", "--update-env"], check=False)
    if not changed:
        return False
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            live = json.loads(MINER_PROXY.read_text())
            if len(live.get("servers") or {}) == len(kept):
                break
        except (OSError, json.JSONDecodeError):
            pass
        time.sleep(0.4)
    subprocess.run(["pm2", "restart", "sn25-miner-all", "--update-env"], check=False)
    return True


def sync() -> None:
    text = LIST.read_text(encoding="utf-8") if LIST.is_file() else ""
    parsed, ok_keys, report = resolve(text)
    apply(parsed, ok_keys, report)


def watch() -> None:
    print(f"watching {LIST}", flush=True)
    last = None
    last_check = 0.0
    while True:
        text = LIST.read_text(encoding="utf-8") if LIST.is_file() else ""
        digest = hashlib.sha256(text.encode()).hexdigest()
        due = time.time() - last_check >= 90
        if digest == last and not due:
            time.sleep(2)
            continue
        if digest != last:
            time.sleep(3)
            stable = LIST.read_text(encoding="utf-8") if LIST.is_file() else ""
            if hashlib.sha256(stable.encode()).hexdigest() != digest:
                continue
        try:
            sync()
        except Exception as exc:
            print(f"sync failed: {type(exc).__name__}", flush=True)
        current = LIST.read_text(encoding="utf-8") if LIST.is_file() else ""
        last = hashlib.sha256(current.encode()).hexdigest()
        last_check = time.time()


if __name__ == "__main__":
    if "--watch" in sys.argv:
        watch()
    else:
        sync()
