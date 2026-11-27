#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Local SN25 miner / project dashboard.

  ./run.sh dashboard
  ./run.sh dashboard --port 8787

Serves a live overview of how the miner and this repo fit together.
Never exposes seeds, JWTs, or private key material.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
DIAGRAMS = ROOT / "diagrams" / "readme"
STATE_DIR = Path(os.environ.get("URNETWORK_STATE_DIR") or (Path.home() / ".urnetwork"))
DIRECT_STATE_DIR = Path(os.environ.get("URNETWORK_DIRECT_STATE_DIR") or (Path.home() / ".urnetwork-direct"))
PM2_NAME = os.environ.get("PM2_NAME", "sn25-miner")
PM2_NAME_ALL = os.environ.get("PM2_NAME_ALL", "sn25-miner-all")
PM2_NAME_PROXY = os.environ.get("PM2_NAME_PROXY", "sn25-proxy-socks")
PROVIDER = os.environ.get("PROVIDER", "")


def _run(cmd: list[str], timeout: float = 8.0, env: dict | None = None) -> tuple[int, str, str]:
    try:
        merged = {**os.environ, "TERM": "dumb"}
        if env:
            merged.update(env)
        p = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=merged,
        )
        return p.returncode, p.stdout or "", p.stderr or ""
    except FileNotFoundError:
        return 127, "", f"{cmd[0]} not found"
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def find_provider() -> str | None:
    if PROVIDER and os.access(PROVIDER, os.X_OK):
        return PROVIDER
    candidates = [
        Path.home() / ".local/share/urnetwork-provider/bin/urnetwork",
        Path.home() / ".local/bin/provider",
        Path.home() / ".local/bin/urnetwork",
        ROOT / "miner" / "provider",
        ROOT / "provider",
        ROOT / "cli" / "miner" / "miner",
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    for name in ("provider", "urnetwork"):
        code, out, _ = _run(["bash", "-lc", f"command -v {name}"], timeout=2)
        if code == 0 and out.strip():
            return out.strip()
    return None


def read_json_file(path: Path):
    try:
        with path.open() as f:
            return json.load(f)
    except Exception:
        return None


def provider_status_json(bin_path: str | None, state_dir: Path | None = None):
    if not bin_path:
        return None, "provider binary not found"
    env = {"URNETWORK_STATE_DIR": str(state_dir)} if state_dir else None
    code, out, err = _run([bin_path, "status", "--json"], timeout=10, env=env)
    if not out.strip():
        return None, err.strip() or f"status exit {code}"
    try:
        return json.loads(out), None
    except json.JSONDecodeError:
        return None, "status --json was not valid JSON"


def provider_doctor_text(bin_path: str | None, state_dir: Path | None = None) -> str:
    if not bin_path:
        return "provider binary not found"
    env = {"URNETWORK_STATE_DIR": str(state_dir)} if state_dir else None
    _, out, err = _run([bin_path, "doctor"], timeout=12, env=env)
    text = (out or err or "").strip()
    return text or "(no doctor output)"


def operator_state_dirs() -> list[Path]:
    """Per-operator state used by provide --all-operators."""
    root = STATE_DIR / "operators"
    if not root.is_dir():
        return []
    found = []
    for child in sorted(root.iterdir()):
        if child.is_dir() and ((child / "miner-status.json").is_file() or (child / "jwt").is_file()):
            found.append(child)
    return found


def _all_operators_online(apps: list[dict]) -> bool:
    return any(a.get("name") == PM2_NAME_ALL and a.get("status") == "online" for a in apps)


def _combine_operator_status(rows: list[dict]) -> dict:
    running = [row for row in rows if row.get("running") or row.get("state") == "running"]
    chosen = running or rows
    if len(rows) == 1:
        return rows[0]
    first = chosen[0]
    members = sum(int(row.get("members") or 0) for row in chosen)
    connected_members = sum(int(row.get("members_connected") or 0) for row in chosen)
    uptimes = [int(row["uptime_s"]) for row in chosen if isinstance(row.get("uptime_s"), int)]
    domains = [str(row.get("operator")) for row in chosen if row.get("operator")]
    return {
        "state": "running" if running else first.get("state") or "stopped",
        "version": first.get("version"),
        "network": first.get("network"),
        "operator": ", ".join(domains),
        "operators": len(rows),
        "operators_running": len(running),
        "signed_in": any(row.get("signed_in") for row in chosen),
        "registered": any(row.get("registered") for row in chosen),
        "client_id": first.get("client_id"),
        "running": bool(running),
        "pid": first.get("pid"),
        "pids": [row.get("pid") for row in chosen if isinstance(row.get("pid"), int)],
        "uptime_s": max(uptimes) if uptimes else None,
        "connected": any(row.get("connected") for row in chosen),
        "members": members,
        "members_connected": connected_members,
        "problems": [problem for row in rows for problem in (row.get("problems") or [])],
        "state_dir": str(STATE_DIR / "operators"),
    }


def miner_status(bin_path: str | None, apps: list[dict]) -> tuple[dict | None, str | None, dict | None]:
    """Status of the miner that is actually running.

    provide --all-operators writes each operator under operators/<domain>.
    provider status with no state dir reads the top of ~/.urnetwork, which
    still describes the single miner after that process has stopped.
    """
    if _all_operators_online(apps):
        rows = []
        errors = []
        local = None
        for state_dir in operator_state_dirs():
            status, err = provider_status_json(bin_path, state_dir)
            if isinstance(status, dict):
                status = dict(status)
                status["operator"] = state_dir.name
                rows.append(status)
                if local is None and (status.get("running") or status.get("state") == "running"):
                    local = read_json_file(state_dir / "miner-status.json")
            elif err:
                errors.append(f"{state_dir.name}: {err}")
        if rows:
            if local is None:
                local = read_json_file(STATE_DIR / "operators" / rows[0]["operator"] / "miner-status.json")
            return _combine_operator_status(rows), None, local
        detail = "; ".join(errors)
        message = f"{PM2_NAME_ALL} is online, but no operator miner is up"
        if detail:
            message = f"{message} ({detail})"
        return None, message, None
    status, err = provider_status_json(bin_path)
    return status, err, read_json_file(STATE_DIR / "miner-status.json")


def doctor_payload() -> str:
    bin_path = find_provider()
    if _all_operators_online(pm2_apps()):
        parts = []
        for state_dir in operator_state_dirs():
            text = provider_doctor_text(bin_path, state_dir)
            parts.append(f"operator {state_dir.name}\n{text}")
        return "\n\n".join(parts) if parts else f"{PM2_NAME_ALL} is online, but no operator miner is up"
    return provider_doctor_text(bin_path)


def pm2_apps():
    code, out, _ = _run(["pm2", "jlist"], timeout=6)
    if code != 0 or not out.strip():
        return []
    try:
        apps = json.loads(out)
    except json.JSONDecodeError:
        return []
    wanted = {PM2_NAME, PM2_NAME_ALL, PM2_NAME_PROXY}
    rows = []
    for a in apps:
        name = a.get("name") or ""
        if name not in wanted:
            continue
        env = a.get("pm2_env") or {}
        started = env.get("pm_uptime")
        uptime_s = None
        if isinstance(started, (int, float)) and started > 0:
            uptime_s = max(0, int(time.time() - started / 1000))
        rows.append(
            {
                "name": name,
                "id": a.get("pm_id"),
                "pid": a.get("pid"),
                "status": env.get("status"),
                "restarts": env.get("restart_time"),
                "uptime_s": uptime_s,
                "script": env.get("pm_exec_path"),
                "args": env.get("args") or [],
                "cwd": env.get("pm_cwd"),
                "memory": (a.get("monit") or {}).get("memory"),
                "cpu": (a.get("monit") or {}).get("cpu"),
            }
        )
    return rows


def operators_summary():
    path = STATE_DIR / "operators.yml"
    listed = []
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("- domain:"):
                listed.append(line.split(":", 1)[1].strip())
    auth_dirs = []
    op_root = STATE_DIR / "operators"
    if op_root.is_dir():
        for child in sorted(op_root.iterdir()):
            if child.is_dir():
                auth_dirs.append(
                    {
                        "domain": child.name,
                        "has_jwt": (child / "jwt").is_file()
                        or (child / ".provider.jwt").is_file(),
                    }
                )
    return {"list_file": str(path) if path.is_file() else None, "domains": listed, "local": auth_dirs}


def project_map():
    entries = [
        ("miner/", "Provider / miner binary — carry traffic for network operators"),
        ("validator/", "Validator: /verify trails, scoring, commit-reveal weights"),
        ("cli/", "Operator and chain CLI tooling"),
        ("ledger/", "Settlement v2 Merkle sum-tree verify / challenge / demand"),
        ("mainnet/", "EVM contract suite + deployment / bootstrap tests"),
        ("deploy/", "Signed policy and deploy artifacts"),
        ("diagrams/", "Mechanism diagrams used in README"),
        ("dashboard/", "This local miner / project dashboard"),
        ("run.sh", "PM2 launcher for the miner (+ this dashboard)"),
        ("WHITEPAPER.md", "Full protocol specification"),
        ("VALIDATOR.md", "Routing-verification protocol"),
        ("CAPTURETHEFLAG.md", "CTF coverage auction (epoch 8+)"),
    ]
    resolved = []
    for name, desc in entries:
        path = ROOT / name.rstrip("/")
        resolved.append(
            {
                "path": name,
                "desc": desc,
                "exists": path.exists() or (ROOT / name).exists(),
            }
        )
    return resolved


def how_it_works():
    return {
        "title": "How SN25 mining works",
        "steps": [
            {
                "who": "You (provider)",
                "what": "Run the miner under PM2. It signs in to a network operator, registers a client_id, and carries egress traffic.",
            },
            {
                "who": "Network operator",
                "what": "Sells privacy traffic, assigns routes, publishes usage, and commits a payout root each epoch.",
            },
            {
                "who": "Validators",
                "what": "Walk /verify trails through providers, measure liveness and latency, then set weights every tempo.",
            },
            {
                "who": "Yuma Consensus",
                "what": "Turns validator weights into miner emission (α / $UR). Pool providers claim from the NO vault; head fleets are paid on their own UID.",
            },
            {
                "who": "Settlement challenge",
                "what": "After a v2 payout root commit, a 14,400-block (~48h) window lets anyone challenge bad accounts or demand missing data before finalize.",
            },
        ],
        "tiers": [
            {"name": "Pool (tail)", "detail": "Join an operator pool — no own UID needed; claim α from the NO each epoch."},
            {"name": "Head (fleet)", "detail": "Large fleets can register their own miner UID and get paid directly by Yuma."},
        ],
    }


def _b58encode(data: bytes) -> str:
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    number = int.from_bytes(data, "big")
    chars: list[str] = []
    while number:
        number, remainder = divmod(number, 58)
        chars.append(alphabet[remainder])
    pad = 0
    for byte in data:
        if byte == 0:
            pad += 1
        else:
            break
    return ("1" * pad) + ("".join(reversed(chars)) or "1")


def _ss58(pubkey: bytes, prefix: int = 42) -> str:
    import hashlib

    payload = bytes([prefix]) + pubkey
    checksum = hashlib.blake2b(b"SS58PRE" + payload, digest_size=64).digest()[:2]
    return _b58encode(payload + checksum)


def _statement_from_message(text: str) -> dict | None:
    if "\n" not in text:
        return None
    try:
        value = json.loads(text.split("\n", 1)[1])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _as_bytes(value) -> bytes | None:
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(n, int) and 0 <= n <= 255 for n in value):
        return None
    return bytes(value)


def _hex_short(raw: bytes | None) -> str | None:
    if not raw:
        return None
    encoded = raw.hex()
    if len(encoded) <= 16:
        return encoded
    return f"{encoded[:8]}…{encoded[-8:]}"


def _uuid(raw: bytes | None) -> str | None:
    if raw is None or len(raw) != 16:
        return None
    encoded = raw.hex()
    return f"{encoded[0:8]}-{encoded[8:12]}-{encoded[12:16]}-{encoded[16:20]}-{encoded[20:32]}"


def _statement_detail(statement: dict, now: int) -> dict:
    """Public fields of a wallet statement. No nonce, signature, or seed."""
    domain = statement.get("domain") if isinstance(statement.get("domain"), dict) else {}
    prospective = statement.get("prospective") if isinstance(statement.get("prospective"), dict) else {}
    edge = prospective.get("boundary") if isinstance(prospective.get("boundary"), dict) else {}
    coldkey = _as_bytes(statement.get("coldkey"))
    expires = int(statement.get("expires_at") or 0)
    return {
        "schema": statement.get("schema"),
        "chain_id": domain.get("chain_id"),
        "netuid": domain.get("netuid"),
        "coordinator": domain.get("coordinator"),
        "settlement_vault": domain.get("settlement_vault"),
        "client_id": _uuid(_as_bytes(statement.get("client_id"))),
        "network_id": _uuid(_as_bytes(statement.get("network_id"))),
        "user_id": _uuid(_as_bytes(statement.get("user_id"))),
        "coldkey_ss58": _ss58(coldkey) if coldkey and len(coldkey) == 32 else None,
        "generation": statement.get("generation"),
        "from_epoch": statement.get("from_epoch"),
        "through_epoch": statement.get("through_epoch"),
        "issued_at": statement.get("issued_at"),
        "expires_at": expires or None,
        "seconds_left": max(0, expires - now) if expires else None,
        "expired": bool(expires and expires <= now),
        "boundary_epoch": edge.get("epoch"),
        "boundary_block": edge.get("block"),
        "boundary_hash": _hex_short(_as_bytes(edge.get("hash"))),
        "signer": prospective.get("signer"),
    }


def _coldkey_from_env() -> str:
    env = ROOT / ".env"
    if not env.is_file():
        return ""
    for line in env.read_text().splitlines():
        if line.startswith("COLDKEY_SS58="):
            return line.split("=", 1)[1].strip()
    return ""


def wallet_challenge_view() -> dict:
    """Public payout-wallet challenge and the accepted consent. No seeds."""
    now = int(time.time())
    coldkey = _coldkey_from_env()
    challenge: dict = {"present": False}
    challenge_path = ROOT / ".secrets" / "wallet-challenge.txt"
    if challenge_path.is_file():
        text = challenge_path.read_text()
        statement = _statement_from_message(text) or {}
        detail = _statement_detail(statement, now)
        challenge = {
            "present": True,
            "expired": detail["expired"],
            "from_epoch": detail["from_epoch"],
            "through_epoch": detail["through_epoch"],
            "generation": detail["generation"],
            "issued_at": detail["issued_at"],
            "expires_at": detail["expires_at"],
            "seconds_left": detail["seconds_left"],
            "boundary_epoch": detail["boundary_epoch"],
            "message": text.strip("\n"),
            "detail": detail,
        }
    accepted = None
    history = STATE_DIR / ".provider.jwt.wallet-consent" / "history.json"
    data = read_json_file(history) if history.is_file() else None
    records = (data or {}).get("records") or []
    if records:
        record = records[-1]
        message = ((record.get("original") or {}).get("message")) or ""
        statement = _statement_from_message(message) or {}
        raw_key = statement.get("coldkey")
        ss58 = ""
        if isinstance(raw_key, list) and len(raw_key) == 32 and all(isinstance(n, int) for n in raw_key):
            ss58 = _ss58(bytes(raw_key))
        detail = _statement_detail(statement, now)
        accepted = {
            "acknowledged": bool(record.get("acknowledged")),
            "generation": detail["generation"],
            "from_epoch": detail["from_epoch"],
            "through_epoch": detail["through_epoch"],
            "coldkey_ss58": ss58 or detail["coldkey_ss58"] or "",
            "matches_env": bool((ss58 or detail["coldkey_ss58"]) and coldkey and (ss58 or detail["coldkey_ss58"]) == coldkey),
            "detail": detail,
        }
    return {"coldkey_ss58": coldkey, "accepted": accepted, "challenge": challenge, "history": _record_wallet_status(coldkey, challenge, accepted)}


def _status_db():
    path = ROOT / ".secrets" / "wallet-status.sqlite"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS wallet_challenge_status (
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            coldkey_ss58 TEXT,
            generation INTEGER,
            from_epoch INTEGER,
            through_epoch INTEGER,
            issued_at INTEGER,
            expires_at INTEGER,
            boundary_epoch INTEGER,
            client_id TEXT,
            netuid INTEGER,
            matches_env INTEGER,
            acknowledged INTEGER,
            updated_at TEXT NOT NULL,
            UNIQUE (kind, issued_at, generation, from_epoch, through_epoch)
        )
        """
    )
    return conn


def _save_status(conn, row: dict) -> None:
    if row.get("issued_at") is None:
        return
    conn.execute(
        """
        INSERT INTO wallet_challenge_status (
            kind, status, coldkey_ss58, generation, from_epoch, through_epoch,
            issued_at, expires_at, boundary_epoch, client_id, netuid,
            matches_env, acknowledged, updated_at
        ) VALUES (
            :kind, :status, :coldkey_ss58, :generation, :from_epoch, :through_epoch,
            :issued_at, :expires_at, :boundary_epoch, :client_id, :netuid,
            :matches_env, :acknowledged, :updated_at
        )
        ON CONFLICT(kind, issued_at, generation, from_epoch, through_epoch) DO UPDATE SET
            status = excluded.status,
            expires_at = excluded.expires_at,
            matches_env = excluded.matches_env,
            acknowledged = excluded.acknowledged,
            coldkey_ss58 = excluded.coldkey_ss58,
            updated_at = excluded.updated_at
        """,
        row,
    )


def _record_wallet_status(coldkey: str, challenge: dict, accepted: dict | None) -> list[dict]:
    """Persist public challenge and consent status. No statement, seed, or signature."""
    now = datetime.now(timezone.utc).isoformat()
    try:
        conn = _status_db()
    except sqlite3.Error:
        return []
    try:
        detail = (challenge or {}).get("detail") or {}
        if challenge.get("present"):
            same = bool(detail.get("coldkey_ss58") and coldkey and detail.get("coldkey_ss58") == coldkey)
            accepted_detail = (accepted or {}).get("detail") or {}
            signed = bool(
                accepted
                and accepted.get("acknowledged")
                and detail.get("issued_at") == accepted_detail.get("issued_at")
                and detail.get("generation") == accepted.get("generation")
                and detail.get("from_epoch") == accepted.get("from_epoch")
                and detail.get("through_epoch") == accepted.get("through_epoch")
            )
            if signed:
                challenge_status = "signed"
            elif challenge.get("expired"):
                challenge_status = "expired"
            else:
                challenge_status = "open"
            _save_status(
                conn,
                {
                    "kind": "challenge",
                    "status": challenge_status,
                    "coldkey_ss58": detail.get("coldkey_ss58") or coldkey or None,
                    "generation": detail.get("generation"),
                    "from_epoch": detail.get("from_epoch"),
                    "through_epoch": detail.get("through_epoch"),
                    "issued_at": detail.get("issued_at"),
                    "expires_at": detail.get("expires_at"),
                    "boundary_epoch": detail.get("boundary_epoch"),
                    "client_id": detail.get("client_id"),
                    "netuid": detail.get("netuid"),
                    "matches_env": 1 if same else 0,
                    "acknowledged": 1 if signed else 0,
                    "updated_at": now,
                },
            )
        if accepted:
            detail = accepted.get("detail") or {}
            _save_status(
                conn,
                {
                    "kind": "consent",
                    "status": "accepted" if accepted.get("acknowledged") else "pending",
                    "coldkey_ss58": accepted.get("coldkey_ss58") or detail.get("coldkey_ss58") or None,
                    "generation": accepted.get("generation"),
                    "from_epoch": accepted.get("from_epoch"),
                    "through_epoch": accepted.get("through_epoch"),
                    "issued_at": detail.get("issued_at"),
                    "expires_at": detail.get("expires_at"),
                    "boundary_epoch": detail.get("boundary_epoch"),
                    "client_id": detail.get("client_id"),
                    "netuid": detail.get("netuid"),
                    "matches_env": 1 if accepted.get("matches_env") else 0,
                    "acknowledged": 1 if accepted.get("acknowledged") else 0,
                    "updated_at": now,
                },
            )
        conn.commit()
        rows = conn.execute(
            """
            SELECT kind, status, coldkey_ss58, generation, from_epoch, through_epoch,
                   issued_at, expires_at, boundary_epoch, client_id, netuid,
                   matches_env, acknowledged, updated_at
            FROM wallet_challenge_status
            ORDER BY issued_at DESC, id DESC
            LIMIT 20
            """
        ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


_traffic_lock = threading.Lock()
_stats_lock = threading.Lock()
_stats_cache: dict = {"at": 0.0, "key": "", "value": None}
_FLOW_RE_SENT = re.compile(r"bytes_sent:(\d+)")
_FLOW_RE_ACKED = re.compile(r"bytes_acked:(\d+)")
_FLOW_RE_RECV = re.compile(r"bytes_received:(\d+)")


def _traffic_db():
    path = ROOT / ".secrets" / "wallet-status.sqlite"
    path.parent.mkdir(mode=0o700, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS miner_traffic_flow (
            flow TEXT PRIMARY KEY,
            sent INTEGER NOT NULL,
            recv INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS miner_traffic_total (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            sent_bytes INTEGER NOT NULL,
            recv_bytes INTEGER NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT OR IGNORE INTO miner_traffic_total (id, sent_bytes, recv_bytes) VALUES (1, 0, 0)"
    )
    return conn


def _tcp_flows(pid: int) -> dict[str, tuple[int, int]]:
    """Bytes still reported on this miner's open TCP sockets. UDP has no byte counter here."""
    code, out, _ = _run(["ss", "-tinp"], timeout=8)
    if code != 0 or not out.strip():
        return {}
    token = f"pid={pid}"
    flows: dict[str, tuple[int, int]] = {}
    lines = out.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        if token not in line:
            index += 1
            continue
        detail = ""
        if index + 1 < len(lines) and lines[index + 1][:1] in (" ", "\t"):
            detail = lines[index + 1]
            index += 2
        else:
            index += 1
        parts = line.split()
        if len(parts) < 5:
            continue
        sent_match = _FLOW_RE_SENT.search(detail)
        acked_match = _FLOW_RE_ACKED.search(detail)
        recv_match = _FLOW_RE_RECV.search(detail)
        if sent_match:
            sent = int(sent_match.group(1))
        elif acked_match:
            sent = int(acked_match.group(1))
        else:
            sent = 0
        received = int(recv_match.group(1)) if recv_match else 0
        flows[f"{parts[3]} {parts[4]}"] = (sent, received)
    return flows


def traffic_view(pid: int | None) -> dict:
    """Three byte totals for this miner.

    Current paid data is the TCP bytes the miner has sent: traffic it has
    already carried. The epoch pays that later; this host has no settled
    payout total. Current data is the bytes on TCP connections open right
    now. Total data is every sent and received TCP byte counted here,
    including connections that have since closed.
    """
    if not pid:
        return {
            "available": False,
            "current_paid_bytes": None,
            "current_bytes": None,
            "total_bytes": None,
            "open_flows": 0,
        }
    flows = _tcp_flows(pid)
    current_sent = sum(sent for sent, _ in flows.values())
    current_recv = sum(recv for _, recv in flows.values())
    total_sent, total_recv = current_sent, current_recv
    if flows:
        try:
            with _traffic_lock:
                conn = _traffic_db()
                try:
                    stored = {
                        row[0]: (row[1], row[2])
                        for row in conn.execute("SELECT flow, sent, recv FROM miner_traffic_flow")
                    }
                    sent_add = 0
                    recv_add = 0
                    for key, (sent, recv) in flows.items():
                        prev_sent, prev_recv = stored.get(key, (0, 0))
                        sent_add += sent if sent < prev_sent else sent - prev_sent
                        recv_add += recv if recv < prev_recv else recv - prev_recv
                    conn.execute(
                        "UPDATE miner_traffic_total SET sent_bytes = sent_bytes + ?, recv_bytes = recv_bytes + ? WHERE id = 1",
                        (sent_add, recv_add),
                    )
                    conn.execute("DELETE FROM miner_traffic_flow")
                    conn.executemany(
                        "INSERT INTO miner_traffic_flow (flow, sent, recv) VALUES (?, ?, ?)",
                        ((key, sent, recv) for key, (sent, recv) in flows.items()),
                    )
                    total_sent, total_recv = conn.execute(
                        "SELECT sent_bytes, recv_bytes FROM miner_traffic_total WHERE id = 1"
                    ).fetchone()
                    conn.commit()
                finally:
                    conn.close()
        except sqlite3.Error:
            total_sent, total_recv = current_sent, current_recv
    return {
        "available": True,
        "current_paid_bytes": total_sent,
        "current_bytes": current_sent + current_recv,
        "total_bytes": total_sent + total_recv,
        "open_flows": len(flows),
    }


def _api_base() -> str:
    path = STATE_DIR / "operators.yml"
    if path.is_file():
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if "api_url:" in line:
                    value = line.split("api_url:", 1)[1].strip().strip("'\"")
                    if value.startswith("https://"):
                        return value.rstrip("/")
        except OSError:
            pass
    return "https://api.bringyour.com"


def _read_token(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
        if isinstance(data, dict):
            for key in ("jwt", "token", "access_token"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        return None
    return text or None


def _jwt_client_id(token: str) -> str | None:
    parts = token.split(".")
    if len(parts) < 2:
        return None
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
    except (ValueError, json.JSONDecodeError):
        return None
    client_id = data.get("client_id") if isinstance(data, dict) else None
    return client_id if isinstance(client_id, str) and client_id else None


def _bearer_tokens() -> list[str]:
    """Provider credential first, then the network session. Contents stay on this host."""
    found = []
    for name in (".provider.jwt", "jwt"):
        text = _read_token(STATE_DIR / name)
        if text and text not in found:
            found.append(text)
    return found


def _provider_credentials(state_dir: Path | None) -> tuple[dict[str, str], str | None]:
    """Map each provider client id to its own jwt. The network jwt is the fallback."""
    by_client: dict[str, str] = {}
    network = None
    if state_dir is None or not state_dir.is_dir():
        return by_client, network
    network = _read_token(state_dir / "jwt")
    for path in sorted(state_dir.glob(".provider*.jwt")):
        if ".registration" in path.name:
            continue
        token = _read_token(path)
        client_id = _jwt_client_id(token) if token else None
        if token and client_id:
            by_client[client_id] = token
    return by_client, network


# Subtensor block time used to place a daily point inside the epoch window.
# CAPTURETHEFLAG.md times an epoch end at 12 seconds a block.
_BLOCK_SECONDS = 12
_CHAIN_RPC = "https://lite.chain.opentensor.ai"
_epoch_cache: dict = {"at": 0.0, "value": None}
_head_cache: dict = {"at": 0.0, "block": None, "ts": None}


def _public_json(path: str):
    request = urllib.request.Request(
        _api_base() + path,
        method="GET",
        headers={"Accept": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=12) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("epoch answer is not an object")
    return data


def _chain_head() -> tuple[int, int]:
    now = time.time()
    if _head_cache["block"] is not None and now - _head_cache["at"] < 60:
        return _head_cache["block"], _head_cache["ts"]

    def rpc(method: str, params: list):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(
            _CHAIN_RPC,
            data=body,
            headers={"Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if payload.get("error") or "result" not in payload:
            raise RuntimeError("chain head unavailable")
        return payload["result"]

    number = rpc("eth_blockNumber", [])
    block = rpc("eth_getBlockByNumber", [number, False])
    head = int(number, 16)
    timestamp = int(block["timestamp"], 16)
    _head_cache["at"] = now
    _head_cache["block"] = head
    _head_cache["ts"] = timestamp
    return head, timestamp


def _day_bounds(day: str) -> tuple[float, float] | None:
    try:
        start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return start.timestamp(), start.timestamp() + 86400


def current_epoch(history: list) -> dict:
    """The operator's current epoch and the daily points that fall inside it."""
    now = time.time()
    if _epoch_cache["value"] is not None and now - _epoch_cache["at"] < 60:
        cached = dict(_epoch_cache["value"])
        cached["points"] = _epoch_points(history, cached.get("window"))
        _epoch_totals(cached)
        return cached
    try:
        spec = _public_json("/sn/epoch")
    except (OSError, ValueError, json.JSONDecodeError, KeyError):
        return {"available": False, "error": "The operator epoch is unavailable."}
    epoch = spec.get("epoch")
    start = spec.get("start_block")
    length = spec.get("t_epoch_blocks")
    if not isinstance(epoch, int) or not isinstance(start, int) or not isinstance(length, int) or length <= 0:
        return {"available": False, "error": "The operator epoch is unavailable."}
    window = None
    try:
        head, head_ts = _chain_head()
        start_ts = head_ts - (head - start) * _BLOCK_SECONDS
        end_ts = start_ts + length * _BLOCK_SECONDS
        elapsed = max(0, min(length, head - start))
        window = {
            "start": datetime.fromtimestamp(start_ts, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(end_ts, timezone.utc).isoformat(),
            "start_ts": start_ts,
            "end_ts": end_ts,
            "head_block": head,
            "elapsed_blocks": elapsed,
            "progress": round(elapsed / length, 4),
        }
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        window = None
    value = {
        "available": True,
        "epoch": epoch,
        "start_block": start,
        "t_epoch_blocks": length,
        "commit_deadline_block": spec.get("commit_deadline_block"),
        "finalize_block": spec.get("finalize_block"),
        "netuid": spec.get("netuid"),
        "window": window,
        "error": None if window else "The chain head is unavailable, so the epoch days cannot be placed.",
    }
    _epoch_cache["at"] = now
    _epoch_cache["value"] = value
    out = dict(value)
    out["points"] = _epoch_points(history, window)
    _epoch_totals(out)
    return out


def _epoch_points(history: list, window: dict | None) -> list:
    if not window:
        return []
    start_ts = window.get("start_ts")
    end_ts = window.get("end_ts")
    if not isinstance(start_ts, (int, float)) or not isinstance(end_ts, (int, float)):
        return []
    points = []
    for row in history or []:
        if not isinstance(row, dict):
            continue
        bounds = _day_bounds(str(row.get("day") or ""))
        if bounds and bounds[1] > start_ts and bounds[0] < end_ts:
            points.append(row)
    return points


def _epoch_totals(payload: dict) -> None:
    points = payload.get("points") or []
    payload["transfer_gib"] = round(sum(float(row.get("gib") or 0) for row in points), 6)
    payload["contracts"] = sum(int(row.get("contracts") or 0) for row in points)
    payload["clients"] = sum(int(row.get("clients") or 0) for row in points)
    window = payload.get("window")
    if isinstance(window, dict):
        public = {key: value for key, value in window.items() if key not in ("start_ts", "end_ts")}
        payload["window"] = public


def _api_json(method: str, path: str, token: str, body: dict | None = None):
    payload = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        _api_base() + path,
        data=payload,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=12) as response:
            return response.status, json.loads(response.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")[:160]
        except OSError:
            raw = ""
        if raw and "eyJ" not in raw:
            detail = " ".join(raw.split())
        return exc.code, None, detail or None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        reason = getattr(exc, "reason", None)
        detail = type(reason).__name__ if reason is not None else type(exc).__name__
        return 0, None, detail


def _numeric_map(value) -> dict[str, float]:
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, item in value.items():
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            continue
        out[str(key)] = float(item)
    return out


def _history_rows(body: dict | None) -> list[dict]:
    transfer = _numeric_map((body or {}).get("transfer_data"))
    contracts = _numeric_map((body or {}).get("contracts"))
    clients = _numeric_map((body or {}).get("clients"))
    payout = _numeric_map((body or {}).get("payout"))
    days = sorted(set(transfer) | set(contracts) | set(clients) | set(payout), reverse=True)
    return [
        {
            "day": day,
            "gib": transfer.get(day, 0.0),
            "contracts": int(contracts.get(day, 0)),
            "clients": int(clients.get(day, 0)),
            "payout_usdc": payout.get(day, 0.0),
        }
        for day in days
        if transfer.get(day, 0) or contracts.get(day, 0) or clients.get(day, 0) or payout.get(day, 0)
    ]


def _client_history(client_id: str, token: str) -> tuple[dict | None, str | None]:
    status, payload, detail = _api_json(
        "POST",
        "/stats/provider-last-90",
        token,
        {"client_id": client_id, "lookback": 90},
    )
    if status == 200 and isinstance(payload, dict) and "transfer_data" in payload:
        return payload, None
    status, payload, detail = _api_json(
        "POST",
        "/stats/provider-last-n",
        token,
        {"client_id": client_id, "last_n": 2160},
    )
    if status == 200 and isinstance(payload, dict) and "transfer_data" in payload:
        return payload, None
    return None, f"provider-last-90 {status}" + (f" {detail}" if detail else "")


def _account_totals(tokens: list[str]) -> tuple[int | None, int | None]:
    """One reading when every token reports the same account, else the sum of distinct clients."""
    pairs: list[tuple[int, int]] = []
    for token in tokens:
        status, payload, _detail = _api_json("GET", "/transfer/stats", token)
        if status != 200 or not isinstance(payload, dict):
            continue
        paid = payload.get("paid_bytes_provided")
        unpaid = payload.get("unpaid_bytes_provided")
        paid_n = int(paid) if isinstance(paid, (int, float)) and not isinstance(paid, bool) else 0
        unpaid_n = int(unpaid) if isinstance(unpaid, (int, float)) and not isinstance(unpaid, bool) else 0
        pairs.append((paid_n, unpaid_n))
    if not pairs:
        return None, None
    if len(set(pairs)) == 1:
        return pairs[0]
    return sum(item[0] for item in pairs), sum(item[1] for item in pairs)


def transfer_history(client_ids: list[str], state_dir: Path | None = None) -> dict:
    """Daily transfer history for every live provider client. No credential is returned."""
    empty = {
        "stats_available": False,
        "paid_bytes_provided": None,
        "unpaid_bytes_provided": None,
        "history": [],
        "stats_error": None,
    }
    ids = []
    for client_id in client_ids:
        if isinstance(client_id, str) and client_id and client_id not in ids:
            ids.append(client_id)
    if not ids:
        empty["stats_error"] = "no client id"
        return empty
    cache_key = ",".join(sorted(ids))
    now = time.time()
    with _stats_lock:
        cached = _stats_cache.get("value")
        if cached and _stats_cache.get("key") == cache_key and now - float(_stats_cache.get("at") or 0) < 60:
            return cached
    by_client, network = _provider_credentials(state_dir)
    if not by_client and not network:
        for token in _bearer_tokens():
            client_id = _jwt_client_id(token)
            if client_id:
                by_client[client_id] = token
            elif network is None:
                network = token
    if not by_client and not network:
        empty["stats_error"] = "no provider session on this host"
        return empty

    def one(client_id: str) -> tuple[str, dict | None, str | None]:
        # provider-last-90 is a network admin read. A provider client jwt is refused.
        token = network or by_client.get(client_id)
        if not token:
            return client_id, None, "no jwt for client"
        body, err = _client_history(client_id, token)
        return client_id, body, err

    failures = []
    merged: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
        for client_id, body, err in pool.map(one, ids):
            if err:
                failures.append(f"{client_id[:8]} {err}")
            for row in _history_rows(body):
                slot = merged.setdefault(
                    row["day"],
                    {"day": row["day"], "gib": 0.0, "contracts": 0, "clients": 0, "payout_usdc": 0.0},
                )
                slot["gib"] += row["gib"]
                slot["contracts"] += row["contracts"]
                slot["clients"] += row["clients"]
                slot["payout_usdc"] += row["payout_usdc"]
    tokens = []
    for client_id in ids:
        token = by_client.get(client_id)
        if token and token not in tokens:
            tokens.append(token)
    if network and network not in tokens:
        tokens.append(network)
    paid, unpaid = _account_totals(tokens)
    history = [merged[day] for day in sorted(merged, reverse=True)]
    if paid is None and unpaid is None and not history:
        empty["stats_error"] = "; ".join(failures[:4]) or "operator stats refused"
        return empty
    result = {
        "stats_available": True,
        "paid_bytes_provided": paid,
        "unpaid_bytes_provided": unpaid,
        "history": history[:90],
        "stats_error": None if history else ("; ".join(failures[:4]) or None),
        "clients": len(ids),
    }
    with _stats_lock:
        _stats_cache["at"] = now
        _stats_cache["key"] = cache_key
        _stats_cache["value"] = result
    return result


def exit_rows(local: dict | None) -> list[dict]:
    members = (local or {}).get("members") if isinstance(local, dict) else None
    if not isinstance(members, list):
        return []
    rows = []
    for member in members:
        if not isinstance(member, dict):
            continue
        client_id = member.get("client_id")
        if not isinstance(client_id, str):
            continue
        rows.append(
            {
                "client_id": client_id,
                "connected": bool(member.get("connected")),
                "ready": bool(member.get("ready")),
                "lifecycle": member.get("lifecycle") if isinstance(member.get("lifecycle"), str) else "",
            }
        )
    return rows


def _proxy_slot(local_port: int) -> str:
    digest = hashlib.sha256(b"tcp\x00" + f"127.0.0.1:{local_port}".encode()).hexdigest()
    return "proxy-sha256:" + digest


def proxy_status(local: dict | None) -> list[dict]:
    """One row per proxy. Host and port only; credentials stay in proxy.http."""
    members = {}
    raw_members = (local or {}).get("members") if isinstance(local, dict) else None
    if isinstance(raw_members, list):
        for member in raw_members:
            if isinstance(member, dict) and isinstance(member.get("slot"), str):
                members[member["slot"]] = member
    probes = {}
    probe_path = STATE_DIR / "proxy.probe.json"
    try:
        probe_data = json.loads(probe_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        probe_data = {}
    for row in probe_data.get("proxies") or []:
        if isinstance(row, dict) and isinstance(row.get("host"), str):
            probes[(row["host"], int(row.get("port") or 0))] = row
    listeners = []
    map_path = STATE_DIR / "proxy.map"
    try:
        map_data = json.loads(map_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        map_data = {}
    seen = set()
    for row in map_data.get("listeners") or []:
        if not isinstance(row, dict) or not isinstance(row.get("host"), str):
            continue
        host = row["host"]
        port = int(row.get("port") or 0)
        local_port = int(row.get("local") or 0)
        seen.add((host, port))
        listeners.append((host, port, local_port, probes.get((host, port))))
    for key, row in sorted(probes.items()):
        if key not in seen:
            listeners.append((key[0], key[1], None, row))
    result = []
    for host, port, local_port, probe in listeners:
        member = members.get(_proxy_slot(local_port)) if local_port else None
        if not isinstance(member, dict):
            member = {}
        probe_ok = bool(probe.get("ok")) if isinstance(probe, dict) else None
        detail = probe.get("detail") if isinstance(probe, dict) and isinstance(probe.get("detail"), str) else ""
        result.append(
            {
                "host": host,
                "port": port,
                "local": local_port,
                "probe": "ok" if probe_ok else ("down" if probe_ok is False else ""),
                "detail": detail,
                "client_id": member.get("client_id") if isinstance(member.get("client_id"), str) else "",
                "connected": bool(member.get("connected")),
                "ready": bool(member.get("ready")),
                "lifecycle": member.get("lifecycle") if isinstance(member.get("lifecycle"), str) else "",
                "used": local_port is not None,
            }
        )
    return result


def direct_miner_status() -> dict | None:
    path = DIRECT_STATE_DIR / "miner-status.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _direct_process_alive(data: dict | None) -> bool:
    pid = data.get("pid") if isinstance(data, dict) else None
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _direct_extender_observation() -> dict | None:
    """Latest extender diagnostic of the direct process.

    The status file omits the standing until the provider records one. The
    process still logs listening and activation on its own output.
    """
    data = direct_miner_status()
    if not _direct_process_alive(data):
        return None
    log = Path.home() / ".pm2" / "logs" / "sn25-miner-direct-out.log"
    try:
        size = log.stat().st_size
        with log.open("rb") as handle:
            handle.seek(max(0, size - 65536))
            raw = handle.read().decode("utf-8", "replace")
    except OSError:
        return None
    observed = None
    for line in raw.splitlines():
        if '"domain":"extender"' not in line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        extender = event.get("extender") if isinstance(event, dict) else None
        if isinstance(extender, dict):
            observed = extender
    if not isinstance(observed, dict) or not observed.get("listening"):
        return None
    activation = "activated" if observed.get("activated_v4") or observed.get("activated_v6") else "pending"
    return {"bind": "listening", "activation": activation}


def direct_extender(pool):
    """The host process is the extender. The proxy pool's own role stays off."""
    data = direct_miner_status()
    extender = data.get("extender") if isinstance(data, dict) else None
    if isinstance(extender, dict) and extender.get("bind") not in (None, "", "off"):
        return extender
    observed = _direct_extender_observation()
    if observed:
        return observed
    return pool


def direct_host_row() -> dict | None:
    data = direct_miner_status()
    if not isinstance(data, dict):
        return None
    member = {}
    for row in data.get("members") or []:
        if isinstance(row, dict) and row.get("slot") == "direct":
            member = row
            break
    extender = data.get("extender") if isinstance(data.get("extender"), dict) else {}
    if extender.get("bind") in (None, "", "off"):
        observed = _direct_extender_observation()
        if observed:
            extender = observed
    bind = extender.get("bind") if isinstance(extender.get("bind"), str) else ""
    activation = extender.get("activation") if isinstance(extender.get("activation"), str) else ""
    if not member and bind in ("", "off"):
        return None
    return {
        "host": "this host",
        "port": 443,
        "local": None,
        "direct": True,
        "probe": "ok" if bind == "listening" else "",
        "detail": " ".join(part for part in (bind, activation) if part),
        "client_id": member.get("client_id") if isinstance(member.get("client_id"), str) else "",
        "connected": bool(member.get("connected")),
        "ready": bool(member.get("ready")),
        "lifecycle": member.get("lifecycle") if isinstance(member.get("lifecycle"), str) else "",
        "used": True,
    }


def proxy_listeners() -> int:
    path = STATE_DIR / "proxy"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return 0
    servers = data.get("servers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return 0
    return sum(1 for address in servers if str(address).startswith("127.0.0.1:"))


def secrets_presence():
    secrets = ROOT / ".secrets"
    return {
        "dir": str(secrets),
        "hotkey_seed": (secrets / "hotkey.seed").is_file(),
        "coldkey_seed": (secrets / "coldkey.seed").is_file(),
        "wallet_challenge": (secrets / "wallet-challenge.txt").is_file(),
        "wallet_signature": (secrets / "wallet-signature.hex").is_file(),
        # never return contents
    }


def overview_payload():
    bin_path = find_provider()
    apps = pm2_apps()
    status, status_err, local = miner_status(bin_path, apps)
    pid = None
    if isinstance(status, dict) and isinstance(status.get("pid"), int):
        pid = status["pid"]
    elif isinstance(local, dict) and isinstance(local.get("pid"), int):
        pid = local["pid"]
    exits = exit_rows(local if isinstance(local, dict) else None)
    host = direct_host_row()
    if host and host.get("client_id"):
        exits = [host] + exits
    client_ids = [row["client_id"] for row in exits]
    if isinstance(status, dict) and isinstance(status.get("client_id"), str):
        client_ids.append(status["client_id"])
    state_dir = None
    if isinstance(status, dict) and isinstance(status.get("state_dir"), str):
        state_dir = Path(status["state_dir"])
    traffic = traffic_view(pid)
    remote = transfer_history(client_ids, state_dir)
    traffic.update(remote)
    paid = remote.get("paid_bytes_provided")
    unpaid = remote.get("unpaid_bytes_provided")
    if remote.get("stats_available") and ((paid or 0) or (unpaid or 0)):
        if isinstance(paid, int):
            traffic["current_paid_bytes"] = paid
        if isinstance(unpaid, int):
            traffic["current_bytes"] = unpaid
        if isinstance(paid, int) and isinstance(unpaid, int):
            traffic["total_bytes"] = paid + unpaid
        traffic["source"] = "operator"
    else:
        traffic["source"] = "host"
    # strip nothing sensitive from local status — it has no secrets by design
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "root": str(ROOT),
        "state_dir": str(STATE_DIR),
        "provider_bin": bin_path,
        "status": status,
        "status_error": status_err,
        "local_status": local,
        "pm2": apps,
        "operators": operators_summary(),
        "secrets": secrets_presence(),
        "traffic": traffic,
        "epoch": current_epoch(traffic.get("history") or []),
        "exits": exits,
        "proxies": ([host] if host else []) + proxy_status(local if isinstance(local, dict) else None),
        "extender": direct_extender((status or {}).get("extender") if isinstance(status, dict) else None),
        "proxy_listeners": proxy_listeners(),
        "wallet": wallet_challenge_view(),
        "how": how_it_works(),
        "project": project_map(),
        "commands": [
            {"cmd": "./run.sh start", "why": "PM2 start single-operator provide"},
            {"cmd": "./run.sh all", "why": "PM2 start --all-operators --auto-register"},
            {"cmd": "./run.sh status", "why": "Is the miner working?"},
            {"cmd": "./run.sh doctor", "why": "Deeper health checks"},
            {"cmd": "./run.sh logs", "why": "Follow PM2 miner logs"},
            {"cmd": "./run.sh restart", "why": "Restart the PM2 miner app"},
            {"cmd": "./run.sh stop", "why": "Stop / delete PM2 miner apps"},
            {"cmd": "./run.sh dashboard", "why": "Open this dashboard"},
        ],
        "diagrams": sorted(p.name for p in DIAGRAMS.glob("*.svg")) if DIAGRAMS.is_dir() else [],
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def do_GET(self):  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            return self._file(STATIC / "index.html", "text/html; charset=utf-8")
        if path == "/api/overview":
            return self._json(overview_payload())
        if path == "/api/doctor":
            return self._json({"text": doctor_payload()})
        if path in ("/app.js", "/styles.css"):
            target = STATIC / path.lstrip("/")
            kind = "text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8"
            return self._file(target, kind)
        if path.startswith("/diagrams/"):
            name = path[len("/diagrams/") :]
            if "/" in name or name.startswith(".") or not name.endswith(".svg"):
                self.send_error(404)
                return
            target = DIAGRAMS / name
            if not target.is_file():
                self.send_error(404)
                return
            return self._file(target, "image/svg+xml")
        return super().do_GET()

    def _json(self, obj):
        body = json.dumps(obj, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, content_type: str):
        try:
            data = path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SN25 miner / project dashboard")
    parser.add_argument("--host", default=os.environ.get("DASHBOARD_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("DASHBOARD_PORT", "8787")))
    args = parser.parse_args(argv)

    if not STATIC.is_dir():
        print(f"dashboard static dir missing: {STATIC}", file=sys.stderr)
        return 1

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}/"
    print(f"SN25 dashboard → {url}", flush=True)
    print("API: /api/overview  /api/doctor  /diagrams/<svg>", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
