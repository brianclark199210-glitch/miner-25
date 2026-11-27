const DIAGRAM_TITLES = {
  "01-roles.svg": "Who does what: customers, operators, providers, validators, Yuma",
  "02-channels.svg": "Three money channels: deposits, emission, settlement",
  "03-deposits.svg": "Deposits → reserve sink; conviction sets rate tier",
  "04-emission.svg": "Emission split and θ between head fleets and pool UIDs",
  "05-scoring.svg": "How validators score providers",
  "06-settlement.svg": "Epoch close → commit → challenge window → claims",
  "07-tiers.svg": "Pool tail vs head fleet tiers",
  "08-custody.svg": "Custody and claim flow",
  "09-participate.svg": "Three ways to take part",
  "10-one-mechanism.svg": "One incentive mechanism (mechanism_count = 1)",
};

function fmtDuration(seconds) {
  if (seconds == null || Number.isNaN(Number(seconds))) return "—";
  let s = Math.max(0, Math.floor(Number(seconds)));
  const d = Math.floor(s / 86400); s %= 86400;
  const h = Math.floor(s / 3600); s %= 3600;
  const m = Math.floor(s / 60); s %= 60;
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m ${s}s`;
  return `${s}s`;
}

function shortId(id) {
  if (!id) return "—";
  if (id.length <= 12) return id;
  return `${id.slice(0, 4)}…${id.slice(-4)}`;
}

function badge(text, kind) {
  return `<span class="badge ${kind || "neutral"}">${escapeHtml(text)}</span>`;
}

function escapeHtml(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function row(k, v) {
  return `<div class="row"><span class="k">${escapeHtml(k)}</span><span>${v}</span></div>`;
}

function stateKind(state) {
  if (state === "running") return "ok";
  if (state === "connecting" || state === "needs_setup") return "warn";
  if (state === "stopped") return "bad";
  return "unknown";
}

async function fetchJson(url) {
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new Error(`${url} → ${res.status}`);
  return res.json();
}

function renderHealth(data) {
  const st = data.status || {};
  const exits = Array.isArray(data.exits) ? data.exits : [];
  const ready = exits.filter((row) => row.ready && row.connected).length;
  const memberTotal = Number(st.members) || exits.length;
  const memberUp = st.members_connected != null ? Number(st.members_connected) : ready;
  let state = st.state || (data.status_error ? "error" : "unknown");
  // One exit that never connects used to mark the whole miner "connecting".
  if (state === "connecting" && memberUp > 0 && st.running !== false) {
    state = "running";
  }
  const kind = stateKind(state);
  document.getElementById("pulse").className = `pulse ${kind}`;
  document.getElementById("state-label").textContent = state.replaceAll("_", " ");
  const operator = st.operator
    ? (st.operators > 1 ? `${st.operators_running}/${st.operators} operators` : st.operator)
    : "";
  const exitNote = memberTotal && memberUp < memberTotal ? `${memberUp}/${memberTotal} exits connected` : "";
  document.getElementById("state-sub").textContent = data.status_error
    ? data.status_error
    : st.network
      ? `${operator ? operator + " · " : ""}network “${st.network}” · ${st.version || "unknown version"}${exitNote ? " · " + exitNote : ""}`
      : st.version || "waiting for status";
  const extender = data.extender || {};
  const extenderLabel = extender.bind && extender.bind !== "off"
    ? `${extender.bind}${extender.activation ? " · " + extender.activation : ""}`
    : "off";
  const stats = [
    ["Connected", memberTotal ? (memberUp === memberTotal ? "yes" : `${memberUp}/${memberTotal}`) : (st.connected ? "yes" : "—")],
    ["Uptime", fmtDuration(st.uptime_s)],
    ["Exits", exits.length ? `${ready}/${exits.length} ready` : (st.members != null ? `${st.members_connected ?? 0}/${st.members}` : "—")],
    ["SOCKS", data.proxy_listeners ? String(data.proxy_listeners) : "—"],
    ["Extender", extenderLabel],
    ["Signed in", st.signed_in ? "yes" : "no"],
  ];
  document.getElementById("stat-grid").innerHTML = stats
    .map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`)
    .join("");
}

function fmtBytes(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = n;
  let unit = 0;
  while (size >= 1000 && unit < units.length - 1) {
    size /= 1000;
    unit += 1;
  }
  const digits = unit === 0 ? 0 : size >= 100 ? 0 : size >= 10 ? 1 : 2;
  return `${size.toFixed(digits)} ${units[unit]}`;
}

function fmtGib(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  if (n === 0) return "0 GiB";
  if (n < 0.01) return `${n.toFixed(4)} GiB`;
  if (n < 10) return `${n.toFixed(2)} GiB`;
  return `${n.toFixed(1)} GiB`;
}

function renderTrafficHistory(rows) {
  const list = Array.isArray(rows) ? rows : [];
  if (!list.length) return `<p class="muted">No daily transfer history yet.</p>`;
  const max = Math.max(...list.map((row) => Number(row.gib) || 0), 0);
  const showPayout = list.some((row) => Number(row.payout_usdc) > 0);
  const body = list.map((row) => {
    const width = max > 0 ? Math.max(2, Math.round(((Number(row.gib) || 0) / max) * 100)) : 0;
    return `<tr>
      <td>${escapeHtml(row.day || "—")}</td>
      <td>
        <span class="gib">${escapeHtml(fmtGib(row.gib))}</span>
        <span class="bar" style="width:${width}%"></span>
      </td>
      <td>${escapeHtml(row.contracts ?? 0)}</td>
      <td>${escapeHtml(row.clients ?? 0)}</td>
      ${showPayout ? `<td>${escapeHtml(Number(row.payout_usdc || 0).toFixed(4))}</td>` : ""}
    </tr>`;
  }).join("");
  return `<table class="status-table">
    <thead><tr><th>Day</th><th>Transfer</th><th>Contracts</th><th>Clients</th>${showPayout ? "<th>Payout USDC</th>" : ""}</tr></thead>
    <tbody>${body}</tbody>
  </table>`;
}

function fmtWhen(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });
}

function renderEpoch(epoch) {
  const heading = document.getElementById("epoch-heading");
  const note = document.getElementById("epoch-note");
  const el = document.getElementById("epoch");
  const points = document.getElementById("epoch-points");
  if (!heading || !note || !el || !points) return;
  const data = epoch || {};
  if (!data.available) {
    heading.textContent = "Current epoch";
    note.textContent = data.error || "The operator epoch is unavailable.";
    el.innerHTML = "";
    points.innerHTML = "";
    return;
  }
  heading.textContent = `Epoch ${data.epoch}`;
  const window = data.window || null;
  const rows = Array.isArray(data.points) ? data.points : [];
  const progress = window ? `${Math.round(Number(window.progress || 0) * 1000) / 10}%` : "—";
  note.textContent = window
    ? `${fmtWhen(window.start)} through ${fmtWhen(window.end)}. Block ${Number(window.elapsed_blocks || 0).toLocaleString()} of ${Number(data.t_epoch_blocks || 0).toLocaleString()}. Client totals add each day’s own count.`
    : (data.error || "The epoch window is unavailable.");
  const gib = Number(data.transfer_gib || 0);
  el.innerHTML = [
    ["Epoch", String(data.epoch), `netuid ${data.netuid ?? "—"}`],
    ["Progress", progress, window ? `head ${Number(window.head_block || 0).toLocaleString()}` : "chain head unavailable"],
    ["Transfer", `${gib.toFixed(4)} GiB`, "sum of daily points"],
    ["Contracts", Number(data.contracts || 0).toLocaleString(), `${rows.length} day${rows.length === 1 ? "" : "s"}`],
    ["Clients", Number(data.clients || 0).toLocaleString(), "sum of daily clients"],
  ].map(([label, value, detail]) => `<div>
      <dt>${escapeHtml(label)}</dt>
      <dd>${escapeHtml(value)}<span class="exact">${escapeHtml(detail)}</span></dd>
    </div>`).join("");
  points.innerHTML = rows.length ? renderTrafficHistory(rows) : `<p class="muted">No daily transfer points inside this epoch yet.</p>`;
}

function renderExits(data) {
  const el = document.getElementById("exits");
  const note = document.getElementById("exits-note");
  if (!el || !note) return;
  const rows = Array.isArray(data.proxies) && data.proxies.length ? data.proxies : (data.exits || []);
  const used = rows.filter((row) => row.direct !== true && row.used !== false && row.local).length;
  const ready = rows.filter((row) => row.connected && row.ready).length;
  const unused = rows.filter((row) => row.direct !== true && (row.used === false || !row.local)).length;
  note.textContent = rows.length
    ? `${used} proxies are connected to the miner, ${ready} ready.${unused ? ` ${unused} are not in use.` : ""}`
    : "No proxies are configured.";
  if (!rows.length) {
    el.innerHTML = `<p class="muted">No proxies in the live miner status.</p>`;
    return;
  }
  const body = rows.map((row, index) => {
    const up = row.connected && row.ready;
    const isHost = row.direct === true;
    const miner = !isHost && (row.used === false || !row.local)
      ? badge("not used", "warn")
      : (up ? badge("ready", "ok") : badge(row.lifecycle || "starting", "bad"));
    const probe = row.probe === "ok"
      ? badge("open", "ok")
      : isHost
        ? badge(row.detail || "starting", "warn")
        : row.detail === "missing port"
        ? badge("no port", "warn")
        : row.probe === "down"
          ? badge(row.detail || "down", "bad")
          : "—";
    const exit = row.host ? (row.port ? `${row.host}:${row.port}` : row.host) : (row.client_id || "—");
    return `<tr>
      <td>${index + 1}</td>
      <td><code>${escapeHtml(exit)}</code></td>
      <td>${isHost ? "this host" : (row.local ? `127.0.0.1:${row.local}` : "—")}</td>
      <td>${probe}</td>
      <td>${miner}</td>
      <td><code>${escapeHtml(row.client_id || "—")}</code></td>
    </tr>`;
  }).join("");
  el.innerHTML = `<table class="status-table">
    <thead><tr><th></th><th>Proxy</th><th>Local</th><th>Connect</th><th>Miner</th><th>Client</th></tr></thead>
    <tbody>${body}</tbody>
  </table>`;
}

function renderTraffic(traffic) {
  const el = document.getElementById("traffic");
  const note = document.getElementById("traffic-note");
  const history = document.getElementById("traffic-history");
  if (!el || !note || !history) return;
  const data = traffic || {};
  if (!data.available && !data.stats_available) {
    note.textContent = "The miner process is not running, so there is no traffic to count.";
    el.innerHTML = "";
    history.innerHTML = "";
    return;
  }
  const operator = data.source === "operator" && data.stats_available;
  const historyReady = data.stats_available && Array.isArray(data.history);
  note.textContent = operator
    ? "From the operator. Current paid data is bytes already rewarded. Current data is bytes not monetized. Total data is both. The table is this provider’s daily transfer, newest first."
    : historyReady
      ? "The three totals are this host’s live TCP count. The table is the operator’s daily transfer history, newest first, for days that carried traffic."
      : `Local TCP count only. ${data.stats_error || "Operator transfer history is unavailable."}`;
  const cards = operator
    ? [
        ["Current paid data", data.paid_bytes_provided, "Rewarded bytes"],
        ["Current data", data.unpaid_bytes_provided, "Not monetized"],
        ["Total data", data.total_bytes, "Paid plus unpaid"],
      ]
    : [
        ["Current paid data", data.current_paid_bytes, "Bytes already sent"],
        ["Current data", data.current_bytes, `${data.open_flows ?? 0} open connections`],
        ["Total data", data.total_bytes, "Sent and received"],
      ];
  el.innerHTML = cards
    .map(([label, bytes, detail]) => `<div>
      <dt>${escapeHtml(label)}</dt>
      <dd>${escapeHtml(fmtBytes(bytes))}<span class="exact">${escapeHtml(Number(bytes || 0).toLocaleString())} bytes · ${escapeHtml(detail)}</span></dd>
    </div>`)
    .join("");
  history.innerHTML = historyReady ? renderTrafficHistory(data.history) : "";
  if (historyReady && !(data.history || []).length) {
    history.innerHTML = `<p class="muted">No daily transfer yet.</p>`;
  }
}

function renderFlow(how) {
  document.getElementById("flow").innerHTML = (how.steps || [])
    .map((s) => `<li><div><strong>${escapeHtml(s.who)}</strong><p>${escapeHtml(s.what)}</p></div></li>`)
    .join("");
  document.getElementById("tiers").innerHTML = (how.tiers || [])
    .map((t) => `<div class="tier"><span>${escapeHtml(t.name)}</span><div>${escapeHtml(t.detail)}</div></div>`)
    .join("");
}

function renderPm2(apps) {
  const el = document.getElementById("pm2");
  if (!apps || !apps.length) {
    el.innerHTML = row("PM2", badge("no sn25 miner app", "warn"));
    return;
  }
  el.innerHTML = apps.map((a) => {
    const st = a.status === "online" ? badge(a.status, "ok") : badge(String(a.status || "?"), "bad");
    return [
      row("Name", escapeHtml(a.name)),
      row("Status", st),
      row("PID", escapeHtml(a.pid ?? "—")),
      row("Uptime", escapeHtml(fmtDuration(a.uptime_s))),
      row("Restarts", escapeHtml(a.restarts ?? 0)),
      row("Args", `<code>${escapeHtml((a.args || []).join(" ") || "(none)")}</code>`),
    ].join("");
  }).join('<div style="height:0.5rem"></div>');
}

function renderOperators(ops) {
  const el = document.getElementById("operators");
  const domains = (ops && ops.domains) || [];
  const local = (ops && ops.local) || [];
  const parts = [];
  parts.push(row("Published list", domains.length ? escapeHtml(domains.join(", ")) : "—"));
  if (local.length) {
    for (const o of local) {
      parts.push(row(o.domain, o.has_jwt ? badge("authenticated", "ok") : badge("needs auth", "warn")));
    }
  } else {
    parts.push(row("Local dirs", "none under operators/"));
  }
  el.innerHTML = parts.join("");
}

function fmtUnix(seconds) {
  if (!seconds) return "—";
  const date = new Date(Number(seconds) * 1000);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString();
}

let countdownTimer = null;

function dash(value) {
  if (value == null || value === "") return "—";
  return escapeHtml(value);
}

function detailCard(label, value) {
  return `<div><dt>${escapeHtml(label)}</dt><dd>${value}</dd></div>`;
}

function epochSpan(detail) {
  if (!detail) return "—";
  return `${detail.from_epoch ?? "—"} → ${detail.through_epoch ?? "—"}`;
}

function statementFacts(detail) {
  const d = detail || {};
  return [
    detailCard("Coldkey", `<code>${dash(d.coldkey_ss58)}</code>`),
    detailCard("Generation", dash(d.generation)),
    detailCard("Earning epochs", dash(epochSpan(d))),
    detailCard("Issued", dash(fmtUnix(d.issued_at))),
    detailCard("Expires", dash(fmtUnix(d.expires_at))),
    detailCard("Netuid", dash(d.netuid)),
    detailCard("Chain id", dash(d.chain_id)),
    detailCard("Boundary epoch", dash(d.boundary_epoch)),
    detailCard("Boundary block", dash(d.boundary_block)),
    detailCard("Boundary hash", `<code>${dash(d.boundary_hash)}</code>`),
    detailCard("Client", `<code>${dash(d.client_id)}</code>`),
    detailCard("Network", `<code>${dash(d.network_id)}</code>`),
    detailCard("User", `<code>${dash(d.user_id)}</code>`),
    detailCard("Coordinator", `<code>${dash(d.coordinator)}</code>`),
    detailCard("Settlement vault", `<code>${dash(d.settlement_vault)}</code>`),
    detailCard("Boundary signer", `<code>${dash(d.signer)}</code>`),
  ].join("");
}

function historyTable(rows) {
  if (!rows.length) {
    return `<p class="muted">No challenge status has been saved yet.</p>`;
  }
  const body = rows.map((row) => `<tr>
    <td>${escapeHtml(row.kind || "—")}</td>
    <td>${badge(row.status || "—", row.status === "accepted" || row.status === "open" || row.status === "signed" ? "ok" : row.status === "expired" ? "bad" : "warn")}</td>
    <td>${escapeHtml(row.generation ?? "—")}</td>
    <td>${escapeHtml(`${row.from_epoch ?? "—"} → ${row.through_epoch ?? "—"}`)}</td>
    <td>${escapeHtml(fmtUnix(row.issued_at))}</td>
    <td>${escapeHtml(fmtUnix(row.expires_at))}</td>
    <td>${row.matches_env ? badge("yes", "ok") : badge("no", "warn")}</td>
  </tr>`).join("");
  return `<table class="status-table">
    <thead><tr><th>Kind</th><th>Status</th><th>Gen</th><th>Epochs</th><th>Issued</th><th>Expires</th><th>.env</th></tr></thead>
    <tbody>${body}</tbody>
  </table>`;
}

function startCountdown(expiresAt, expired) {
  if (countdownTimer) {
    clearInterval(countdownTimer);
    countdownTimer = null;
  }
  const el = document.getElementById("wallet-countdown");
  if (!el) return;
  const paint = (left) => {
    if (left <= 0) {
      el.textContent = "Expired";
      el.className = "countdown expired";
      return;
    }
    const m = Math.floor(left / 60);
    const s = left % 60;
    el.textContent = `${m}m ${String(s).padStart(2, "0")}s`;
    el.className = "countdown open";
  };
  if (!expiresAt || expired) {
    paint(0);
    return;
  }
  const tick = () => paint(Math.floor(Number(expiresAt) - Date.now() / 1000));
  tick();
  countdownTimer = setInterval(tick, 1000);
}

function renderWallet(wallet) {
  const el = document.getElementById("wallet");
  const note = document.getElementById("wallet-note");
  if (!el || !note) return;
  const accepted = (wallet && wallet.accepted) || null;
  const challenge = (wallet && wallet.challenge) || {};
  const detail = challenge.detail || (accepted && accepted.detail) || {};
  const coldkey = (wallet && wallet.coldkey_ss58) || detail.coldkey_ss58 || "";
  const open = Boolean(challenge.present && !challenge.expired);
  const settled = Boolean(accepted && accepted.acknowledged && accepted.matches_env && !open);
  const bannerClass = open ? "open" : settled ? "accepted" : challenge.present ? "expired" : "missing";
  let title = "No challenge on disk";
  let summary = "Issue a statement, sign it with the payout coldkey, and submit it before it expires.";
  if (open) {
    title = "Open challenge";
    summary = "Sign this exact statement with the coldkey and submit it before the timer ends.";
  } else if (settled) {
    title = "Payout wallet accepted";
    summary = `This coldkey is confirmed for epochs ${epochSpan(accepted)}. The five-minute signing window closed after the signature was accepted.`;
  } else if (challenge.present) {
    title = "Saved challenge expired";
    summary = "Issue a new statement. This one can no longer be submitted.";
  } else if (accepted && accepted.acknowledged) {
    title = "Payout wallet accepted";
    summary = "No open challenge. A new one is only needed to change the payout coldkey or the epoch window.";
  }

  const steps = open
    ? [
        "Copy the statement below. Keep every character, including the line break.",
        "Sign it with the payout coldkey in the substrate signing context.",
        "Submit the signature before the timer hits zero.",
      ]
    : settled
      ? [
          `Accepted for epochs ${epochSpan(accepted)}, generation ${accepted.generation ?? "—"}.`,
          "That consent stays in force through the last epoch. It does not need another signature.",
          "Issue a new challenge only to change the payout coldkey or the epoch window.",
        ]
      : [
          `Issue a new statement: provider wallet challenge ${coldkey || "<coldkey_ss58>"}`,
          "Sign that new statement with the payout coldkey. Do not reuse an expired one.",
          "Submit with provider wallet set within five minutes of issue.",
        ];

  const consent = accepted
    ? `${accepted.acknowledged ? "Accepted" : "Pending"} · epochs ${epochSpan(accepted.detail || accepted)} · generation ${accepted.generation ?? "—"}`
    : "No consent on file";
  const match = accepted
    ? accepted.matches_env
      ? badge("matches .env", "ok")
      : badge("differs from .env", "warn")
    : badge("unset", "neutral");

  el.innerHTML = `
    <div class="wallet-banner ${bannerClass}">
      <div>
        <p class="eyebrow">${open ? "Sign now" : "Payout wallet"}</p>
        <h2>${escapeHtml(title)}</h2>
        <p class="muted">${escapeHtml(summary)}</p>
      </div>
      <div class="countdown-wrap">
        <p class="eyebrow">${open ? "Time left" : "Signing window"}</p>
        <p id="wallet-countdown" class="countdown ${open ? "open" : settled ? "accepted" : "expired"}">${open ? "—" : settled ? "Accepted" : challenge.present ? "Expired" : "—"}</p>
      </div>
    </div>
    <div class="wallet-columns">
      <div>
        <h3 class="later first">Statement</h3>
        <dl class="detail-grid">${challenge.present ? statementFacts(detail) : statementFacts(accepted && accepted.detail)}</dl>
      </div>
      <div>
        <h3 class="later first">How to use it</h3>
        <ol class="sign-steps">${steps.map((step) => `<li><span>${escapeHtml(step)}</span></li>`).join("")}</ol>
        <div class="stack consent-stack">
          ${row("Consent", accepted && accepted.acknowledged ? badge("accepted", "ok") : accepted ? badge("pending", "warn") : badge("none", "neutral"))}
          ${row("On file", escapeHtml(consent))}
          ${row("Coldkey check", match)}
          ${row(".env coldkey", `<code>${dash(coldkey)}</code>`)}
        </div>
      </div>
    </div>
    <div class="message-block">
      <div class="message-bar">
        <span class="k">Exact statement</span>
        <button type="button" class="btn" data-copy ${challenge.present ? "" : "disabled"}>Copy statement</button>
      </div>
      <pre id="wallet-message" class="doctor wallet-message">${challenge.present ? escapeHtml(challenge.message || "") : "No statement is saved. Issue a new wallet challenge to print one."}</pre>
    </div>
    <div>
      <h3 class="later">Saved status</h3>
      <div class="status-wrap">${historyTable((wallet && wallet.history) || [])}</div>
    </div>`;

  if (open) note.textContent = "Sign this exact message with the coldkey and submit it within five minutes of issue.";
  else if (settled) note.textContent = "The payout wallet is already confirmed. The saved file is the statement that was signed; its five-minute window is closed, which is required before an epoch can pay it.";
  else if (!challenge.present) note.textContent = "No wallet challenge file is on disk. Run provider wallet challenge to print a new one.";
  else note.textContent = "This statement can no longer be submitted. Issue a new wallet challenge if this coldkey still needs to be confirmed.";

  if (open) startCountdown(challenge.expires_at, false);
}

document.getElementById("wallet").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button || button.disabled) return;
  const text = document.getElementById("wallet-message")?.textContent || "";
  const original = button.textContent;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
    } else {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.left = "-9999px";
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand("copy");
      area.remove();
      if (!ok) throw new Error("copy failed");
    }
    button.textContent = "Copied";
  } catch {
    button.textContent = "Select the statement";
  }
  setTimeout(() => {
    button.textContent = original;
  }, 1600);
});

function renderSecrets(sec) {
  const el = document.getElementById("secrets");
  const bit = (ok) => (ok ? badge("present", "ok") : badge("missing", "neutral"));
  el.innerHTML = [
    row("Hotkey seed", bit(sec.hotkey_seed)),
    row("Coldkey seed", bit(sec.coldkey_seed)),
    row("Wallet challenge", bit(sec.wallet_challenge)),
    row("Wallet signature", bit(sec.wallet_signature)),
  ].join("");
}

function renderRepo(project) {
  document.getElementById("repo-map").innerHTML = (project || [])
    .map((p) => `<li><code>${escapeHtml(p.path)}</code><span>${escapeHtml(p.desc)}</span></li>`)
    .join("");
}

function renderCmds(cmds) {
  document.getElementById("cmds").innerHTML = (cmds || [])
    .map((c) => `<li><code>${escapeHtml(c.cmd)}</code><span class="why">${escapeHtml(c.why)}</span></li>`)
    .join("");
}

function renderDiagrams(names) {
  const tabs = document.getElementById("diagram-tabs");
  if (!names || !names.length) {
    tabs.innerHTML = "";
    document.getElementById("diagram-img").removeAttribute("src");
    document.getElementById("diagram-cap").textContent = "No diagrams found";
    return;
  }
  tabs.innerHTML = names
    .map((n, i) => `<button type="button" data-name="${escapeHtml(n)}" class="${i === 0 ? "active" : ""}">${escapeHtml(n.replace(".svg", ""))}</button>`)
    .join("");
  const show = (name) => {
    document.getElementById("diagram-img").src = `/diagrams/${encodeURIComponent(name)}`;
    document.getElementById("diagram-cap").textContent = DIAGRAM_TITLES[name] || name;
    for (const b of tabs.querySelectorAll("button")) {
      b.classList.toggle("active", b.dataset.name === name);
    }
  };
  tabs.onclick = (e) => {
    const btn = e.target.closest("button[data-name]");
    if (btn) show(btn.dataset.name);
  };
  show(names[0]);
}

async function loadDoctor() {
  try {
    const data = await fetchJson("/api/doctor");
    document.getElementById("doctor").textContent = data.text || "(empty)";
  } catch (err) {
    document.getElementById("doctor").textContent = String(err);
  }
}

function renderStep(name, fn) {
  try {
    fn();
  } catch (err) {
    const wallet = name === "wallet" ? document.getElementById("wallet") : null;
    if (wallet) {
      wallet.textContent = `${name} failed: ${err}`;
    }
  }
}

async function refresh() {
  const clock = document.getElementById("clock");
  let data;
  try {
    data = await fetchJson("/api/overview");
  } catch (err) {
    if (clock) clock.textContent = "error";
    const label = document.getElementById("state-label");
    const sub = document.getElementById("state-sub");
    if (label) label.textContent = "dashboard error";
    if (sub) sub.textContent = String(err);
    const pulse = document.getElementById("pulse");
    if (pulse) pulse.className = "pulse bad";
    return;
  }
  if (clock) clock.textContent = new Date(data.generated_at).toLocaleString();
  renderStep("health", () => renderHealth(data));
  renderStep("epoch", () => renderEpoch(data.epoch || {}));
  renderStep("exits", () => renderExits(data));
  renderStep("traffic", () => renderTraffic(data.traffic || {}));
  renderStep("flow", () => renderFlow(data.how || {}));
  renderStep("pm2", () => renderPm2(data.pm2 || []));
  renderStep("operators", () => renderOperators(data.operators || {}));
  renderStep("secrets", () => renderSecrets(data.secrets || {}));
  renderStep("wallet", () => renderWallet(data.wallet || {}));
  renderStep("repo", () => renderRepo(data.project || []));
  renderStep("commands", () => renderCmds(data.commands || []));
  renderStep("diagrams", () => renderDiagrams(data.diagrams || []));
}

document.getElementById("refresh").addEventListener("click", () => {
  refresh();
  loadDoctor();
});

refresh();
loadDoctor();
setInterval(refresh, 15000);
