#!/usr/bin/env python3
"""
WSL & SONiC Syslog Web Viewer (零依赖单文件版)
用法（在 WSL Ubuntu root 下运行）：
    python3 /mnt/d/AI_Proj/Sonic/scripts/wsl-syslog-web.py
然后在 Windows 浏览器打开：
    http://127.0.0.1:8765
"""

import argparse
import html
import json
import os
import re
import subprocess
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SYSLOG_PATH = "/var/log/syslog"
SYSLOG_ROTATED = "/var/log/syslog.1"

# 清理 rsyslog 转义出来的 #033[33m 或真实 ANSI 颜色码
ANSI_ESCAPE_RE = re.compile(r"(?:\x1b|#033)\[[0-9;]*[a-zA-Z]")

# 解析 ISO8601 (Ubuntu 24.04: 2026-11-25T08:54:01.394572+08:00 host app[123]: msg)
# 以及传统格式 (Nov 25 08:54:01 host app[123]: msg)
LINE_ISO_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\s+"
    r"(?P<host>\S+)\s+(?P<tag>[^:\[\s]+)(?:\[(?P<pid>\d+)\])?:\s?(?P<msg>.*)$"
)
LINE_TRAD_RE = re.compile(
    r"^(?P<ts>[A-Z][a-z]{2}\s+\d+\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<host>\S+)\s+(?P<tag>[^:\[\s]+)(?:\[(?P<pid>\d+)\])?:\s?(?P<msg>.*)$"
)

NOISE_RE = re.compile(r"wsl-pro-service|packagekit|systemd-resolved|cron\[", re.IGNORECASE)


def parse_syslog_line(raw_line: str, idx: int) -> dict:
    clean = ANSI_ESCAPE_RE.sub("", raw_line.rstrip("\r\n"))
    m = LINE_ISO_RE.match(clean) or LINE_TRAD_RE.match(clean)
    if m:
        ts = m.group("ts")
        # 把 2026-11-19T16:36:46.827845+08:00 缩短成易读的 2026-11-19 16:36:46.827
        short_ts = ts
        if "T" in ts:
            date_part, time_part = ts.split("T", 1)
            time_part = re.sub(r"(Z|[+-]\d{2}:\d{2})$", "", time_part)
            if "." in time_part:
                sec, frac = time_part.split(".", 1)
                time_part = f"{sec}.{frac[:3]}"
            short_ts = f"{date_part} {time_part}"
        tag = m.group("tag")
        pid = m.group("pid") or ""
        msg = m.group("msg")
    else:
        short_ts = ""
        tag = "raw"
        pid = ""
        msg = clean

    lower = f"{tag} {msg}".lower()
    level = "info"
    if tag.upper() == "LAB_ACTION":
        level = "action"
    elif any(k in lower for k in ["error", "err:", "failed", "fatal", "crit", "panic"]):
        level = "err"
    elif any(k in lower for k in ['-> "current"', "went up", "carrier changed to up", "successfully started", "selected into aggregator", "enabling port"]):
        level = "ok"
    elif any(k in lower for k in ["warn", '-> "expired"', '-> "defaulted"', '-> "disabled"', "went down", "carrier changed to down", "unselected from aggregator", "disabling port", "removed"]):
        level = "warn"

    return {
        "id": idx,
        "ts": short_ts,
        "tag": tag,
        "pid": pid,
        "msg": msg,
        "level": level,
        "raw": clean,
    }


def read_local_lines(include_rotated: bool, max_scan: int = 25000) -> list[str]:
    lines: list[str] = []
    paths = [SYSLOG_ROTATED, SYSLOG_PATH] if include_rotated else [SYSLOG_PATH]
    for p in paths:
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    lines.extend(f.readlines())
            except PermissionError:
                pass
    if len(lines) > max_scan:
        lines = lines[-max_scan:]
    return lines


def read_docker_lines(container: str, max_lines: int = 5000) -> tuple[list[str], str]:
    try:
        proc = subprocess.run(
            ["docker", "exec", container, "tail", "-n", str(max_lines), "/var/log/syslog"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "无法读取容器日志").strip()
            return [], f"容器 {container} 未运行或无 /var/log/syslog：{err}"
        return proc.stdout.splitlines(), ""
    except FileNotFoundError:
        return [], "未找到 docker 命令"
    except Exception as e:
        return [], str(e)


PRESETS = {
    "lag": r"teamd|teammgrd|teamsyncd|tlm_teamd|portchannel|lacp|sw-eth|peer-eth|pc\d|LAB_ACTION",
    "sonic": r"teamd|teammgrd|teamsyncd|tlm_teamd|orchagent|syncd|portsyncd|swss|redis|bgpd",
    "kernel": r"kernel|veth|link|eth\d|PortChannel",
    "all": "",
}


LAB_IFACES = [
    ("sw", "PortChannel0001", "SW 聚合口"),
    ("sw", "sw-eth0", "SW 成员线 1"),
    ("sw", "sw-eth1", "SW 成员线 2"),
    ("peer", "pc0", "PEER 聚合口"),
    ("peer", "peer-eth0", "PEER 成员线 1"),
    ("peer", "peer-eth1", "PEER 成员线 2"),
]


def query_counters() -> dict:
    if not os.path.exists("/var/run/netns/sw"):
        return {"active": False, "ts": time.time(), "ifaces": []}

    script = r"""
for ns in sw peer; do
  for d in /var/empty; do :; done
done
ip netns exec sw sh -c 'for i in PortChannel0001 sw-eth0 sw-eth1; do [ -d /sys/class/net/$i ] && echo "sw|$i|$(cat /sys/class/net/$i/carrier 2>/dev/null || echo 0)|$(cat /sys/class/net/$i/statistics/tx_packets)|$(cat /sys/class/net/$i/statistics/rx_packets)|$(cat /sys/class/net/$i/statistics/tx_dropped)"; done' 2>/dev/null
ip netns exec peer sh -c 'for i in pc0 peer-eth0 peer-eth1; do [ -d /sys/class/net/$i ] && echo "peer|$i|$(cat /sys/class/net/$i/carrier 2>/dev/null || echo 0)|$(cat /sys/class/net/$i/statistics/tx_packets)|$(cat /sys/class/net/$i/statistics/rx_packets)|$(cat /sys/class/net/$i/statistics/tx_dropped)"; done' 2>/dev/null
"""
    proc = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=2)
    desc_map = {(ns, ifn): d for ns, ifn, d in LAB_IFACES}
    items = []
    for line in proc.stdout.strip().splitlines():
        parts = line.split("|")
        if len(parts) == 6:
            ns, ifn, carrier, tx, rx, drop = parts
            items.append({
                "ns": ns,
                "ifname": ifn,
                "desc": desc_map.get((ns, ifn), ""),
                "carrier": carrier == "1",
                "tx": int(tx),
                "rx": int(rx),
                "drop": int(drop),
            })
    return {"active": len(items) > 0, "ts": time.time(), "ifaces": items}


def query_logs(params: dict) -> dict:
    source = params.get("source", ["wsl"])[0]
    preset = params.get("preset", ["custom"])[0]
    keyword = params.get("q", [""])[0].strip()
    if not keyword and preset in PRESETS:
        keyword = PRESETS[preset]

    hide_noise = params.get("hide_noise", ["1"])[0] == "1"
    include_rot = params.get("rotated", ["0"])[0] == "1"
    since_ts = params.get("since_ts", [""])[0].strip()
    limit = min(max(int(params.get("limit", ["500"])[0]), 50), 3000)

    warning = ""
    if source.startswith("docker:"):
        cname = source.split(":", 1)[1] or "vs"
        raw_lines, warning = read_docker_lines(cname, max_lines=10000)
    else:
        raw_lines = read_local_lines(include_rotated=include_rot)

    regex_hint = ""
    kw_re = None
    if keyword:
        try:
            kw_re = re.compile(keyword, re.IGNORECASE)
        except re.error as e:
            regex_hint = f"正则语法未闭合 ({e})，已临时按纯文本匹配"
            kw_re = re.compile(re.escape(keyword), re.IGNORECASE)

    matched = []
    for i, line in enumerate(raw_lines, start=1):
        if hide_noise and NOISE_RE.search(line):
            continue
        if kw_re and not kw_re.search(line):
            continue
        item = parse_syslog_line(line, i)
        if since_ts and item["ts"] and item["ts"] < since_ts:
            continue
        matched.append(item)

    total_matched = len(matched)
    sliced = matched[-limit:]
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    return {
        "ok": True,
        "warning": warning,
        "regex_hint": regex_hint,
        "server_time": now_str,
        "scanned": len(raw_lines),
        "matched": total_matched,
        "returned": len(sliced),
        "items": sliced,
    }


INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>WSL & SONiC 实验日志查看器</title>
  <style>
    :root {
      --bg: #f4f7fb;
      --card: #ffffff;
      --navy: #0b2545;
      --blue: #1f6feb;
      --teal: #0e7c66;
      --amber: #a15c07;
      --red: #c92a2a;
      --border: #e2e8f0;
      --muted: #5c6b7a;
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: #1c2834; font-family: "Microsoft YaHei", "Segoe UI", sans-serif; }
    header { background: var(--navy); color: #fff; padding: 16px 24px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
    header h1 { margin: 0; font-size: 20px; }
    header .sub { font-size: 13px; color: #cbd5e1; margin-top: 3px; }
    .status-pill { font-size: 12px; padding: 5px 12px; border-radius: 999px; background: rgba(255,255,255,0.12); color: #7ee0c6; font-family: Consolas, monospace; }
    main { max-width: 1440px; margin: 0 auto; padding: 16px 20px 40px; }

    .toolbar { background: var(--card); border-radius: 10px; padding: 14px 16px; box-shadow: 0 1px 3px rgba(11,37,69,.07); display: flex; flex-direction: column; gap: 12px; }
    .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    label { font-size: 13px; color: var(--muted); font-weight: 600; }
    select, input[type="text"] { padding: 7px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; font-family: inherit; }
    input[type="text"] { min-width: 320px; flex: 1; font-family: Consolas, "Courier New", monospace; color: #0b2545; background: #f8fafc; }
    input[type="text"]:focus { outline: none; border-color: var(--blue); background: #fff; box-shadow: 0 0 0 2px rgba(31,111,235,.15); }
    .regex-tip { font-size: 12px; color: var(--muted); background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 6px 10px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
    .regex-tip code { font-family: Consolas, monospace; color: var(--blue); background: #e8f1fe; padding: 1px 5px; border-radius: 4px; cursor: pointer; }
    .regex-tip code:hover { background: #d0e2ff; }
    .regex-err { color: var(--amber); font-weight: 600; margin-left: auto; }
    .preset-group { display: flex; flex-wrap: wrap; gap: 6px; }
    button { cursor: pointer; border: 1px solid #cbd5e1; background: #fff; color: #1c2834; padding: 6px 12px; border-radius: 6px; font-size: 13px; transition: all .15s; }
    button:hover { border-color: var(--blue); color: var(--blue); }
    button.active { background: var(--blue); color: #fff; border-color: var(--blue); font-weight: 600; }
    button.btn-mark { background: #fff6e6; border-color: #f59f00; color: var(--amber); font-weight: 600; }
    button.btn-clear { background: #f8fafc; color: var(--muted); }
    button.btn-live.on { background: #e7f6f2; border-color: var(--teal); color: var(--teal); font-weight: 600; }

    .meta-bar { display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--muted); margin: 10px 2px 8px; flex-wrap: wrap; gap: 8px; }
    .warn-banner { display: none; background: #fff6e6; color: var(--amber); border: 1px solid #ffd8a8; padding: 10px 14px; border-radius: 8px; margin-bottom: 10px; font-size: 13px; }

    .log-box { background: #0d1b2a; color: #e2e8f0; border-radius: 10px; overflow: hidden; box-shadow: 0 2px 6px rgba(11,37,69,.12); }
    .log-table-wrap { max-height: 70vh; overflow-y: auto; font-family: Consolas, "Courier New", monospace; font-size: 13px; line-height: 1.5; }
    table { width: 100%; border-collapse: collapse; }
    thead th { position: sticky; top: 0; background: #162a42; color: #94a3b8; text-align: left; padding: 8px 10px; font-size: 12px; border-bottom: 1px solid #233b57; z-index: 1; }
    tbody tr { border-bottom: 1px solid rgba(255,255,255,0.04); }
    tbody tr:hover { background: rgba(255,255,255,0.06); }
    td { padding: 5px 10px; vertical-align: top; }
    td.ts { width: 195px; white-space: nowrap; color: #94a3b8; }
    td.tag { width: 210px; white-space: nowrap; color: #7dd3fc; font-weight: 600; }
    td.tag .pid { color: #64748b; font-weight: 400; }
    td.msg { word-break: break-all; white-space: pre-wrap; }

    tr.lv-ok td.msg { color: #6ee7b7; }
    tr.lv-warn { background: rgba(245, 159, 0, 0.08); }
    tr.lv-warn td.msg { color: #fcd34d; }
    tr.lv-err { background: rgba(224, 49, 49, 0.14); }
    tr.lv-err td.msg { color: #fca5a5; font-weight: 600; }
    tr.lv-action { background: rgba(59, 130, 246, 0.22); border-top: 1px solid #3b82f6; border-bottom: 1px solid #3b82f6; }
    tr.lv-action td.tag { color: #c084fc; }
    tr.lv-action td.msg { color: #ffffff; font-weight: 700; }

    .cnt-panel { background: var(--card); border-radius: 10px; padding: 12px 16px; margin-top: 12px; box-shadow: 0 1px 3px rgba(11,37,69,.07); }
    .cnt-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
    .cnt-head h2 { margin: 0; font-size: 15px; color: var(--navy); }
    .cnt-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 8px; }
    .cnt-card { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; background: #f8fafc; font-size: 12px; }
    .cnt-card.down { background: #fff5f5; border-color: #ffc9c9; }
    .cnt-top { display: flex; justify-content: space-between; align-items: center; font-weight: 700; color: var(--navy); margin-bottom: 4px; }
    .badge-up { background: #d3f9d8; color: #2b8a3e; padding: 1px 6px; border-radius: 99px; font-size: 11px; }
    .badge-down { background: #ffe3e3; color: #c92a2a; padding: 1px 6px; border-radius: 99px; font-size: 11px; }
    .cnt-pps { font-family: Consolas, monospace; font-size: 14px; font-weight: 700; color: var(--blue); margin: 3px 0; }
    .cnt-bar-bg { height: 5px; background: #e2e8f0; border-radius: 3px; overflow: hidden; margin: 4px 0; }
    .cnt-bar-fill { height: 100%; background: var(--teal); transition: width .3s; }
    .cnt-sub { font-family: Consolas, monospace; color: var(--muted); font-size: 11px; }

    mark { background: #f59f00; color: #0b2545; padding: 0 2px; border-radius: 2px; }
    .empty { padding: 36px; text-align: center; color: #94a3b8; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>WSL & SONiC 实验 Syslog 查看器</h1>
      <div class="sub">专为 LAG / LACP 实验（实验 A 本机 teamd · 实验 B docker-sonic-vs）定制</div>
    </div>
    <div class="status-pill" id="statusPill">连接中...</div>
  </header>

  <main>
    <div class="toolbar">
      <div class="row">
        <label>日志源：</label>
        <select id="sourceSel">
          <option value="wsl">WSL 本机 /var/log/syslog（实验 A）</option>
          <option value="docker:vs">Docker 容器 vs（实验 B docker-sonic-vs）</option>
          <option value="docker:teamd">Docker 容器 teamd（独立 teamd 容器）</option>
        </select>

        <label style="margin-left:8px;">预设模板（点击自动填入下方正则框）：</label>
        <div class="preset-group" id="presetGroup">
          <button data-preset="lag" class="active">LAG / teamd 专属</button>
          <button data-preset="sonic">SONiC 全组件</button>
          <button data-preset="kernel">内核 / 网口</button>
          <button data-preset="all">全部日志（清空）</button>
        </div>
      </div>

      <div class="row">
        <label>搜索 / 正则：</label>
        <input type="text" id="searchInput" spellcheck="false" placeholder="支持完整正则，为空表示不过滤...">
        <button class="btn-clear" id="clearInputBtn" title="清空正则框">清空</button>

        <label><input type="checkbox" id="hideNoiseChk" checked> 屏蔽 WSL 背景噪音</label>
        <label><input type="checkbox" id="rotatedChk"> 含 syslog.1 历史</label>

        <select id="limitSel" title="最大显示行数">
          <option value="300">最近 300 条</option>
          <option value="500" selected>最近 500 条</option>
          <option value="1500">最近 1500 条</option>
        </select>

        <button class="btn-mark" id="markBtn" title="只看点击此刻之后新产生的实验日志">⏱ 只看此刻起</button>
        <button class="btn-clear" id="resetMarkBtn" style="display:none;">取消时间起点</button>
        <button class="btn-live on" id="liveBtn">● 自动刷新 (2s)</button>
        <button id="exportBtn">导出 .log</button>
      </div>

      <div class="regex-tip" id="regexTipBar">
        <span>正则语法参考（点击可填入试试）：</span>
        <span>或关系 <code data-sample="teamd_PortChannel0001|teamd_pc0">teamd_PortChannel0001|teamd_pc0</code></span>
        <span>顺序匹配 <code data-sample="sw-eth\d.*current">sw-eth\d.*current</code></span>
        <span>状态变化 <code data-sample="Changed port state.*->">Changed port state.*-&gt;</code></span>
        <span>只看报错/断连 <code data-sample="failed|error|went down|expired">failed|error|went down|expired</code></span>
        <span class="regex-err" id="regexHint"></span>
      </div>
    </div>

    <div class="cnt-panel" id="cntPanel">
      <div class="cnt-head">
        <h2>📊 实验 A 实时端口速率与计数（1秒刷新 · sw ➔ peer）</h2>
        <span style="font-size:12px;color:#5c6b7a" id="cntHint">检测 sw/peer 命名空间中...</span>
      </div>
      <div class="cnt-grid" id="cntGrid"></div>
    </div>

    <div class="meta-bar">
      <div id="summaryText">正在加载...</div>
      <div><label><input type="checkbox" id="autoScrollChk" checked> 新日志自动滚到底部</label></div>
    </div>

    <div class="warn-banner" id="warnBanner"></div>

    <div class="log-box">
      <div class="log-table-wrap" id="tableWrap">
        <table>
          <thead>
            <tr>
              <th>时间</th>
              <th>进程 [PID]</th>
              <th>日志内容（绿=协商UP/选中 · 黄=超时/Down · 红=错误）</th>
            </tr>
          </thead>
          <tbody id="logBody"></tbody>
        </table>
      </div>
    </div>
  </main>

<script>
  const PRESET_PATTERNS = {
    lag: "teamd|teammgrd|teamsyncd|tlm_teamd|portchannel|lacp|sw-eth|peer-eth|pc\\d|LAB_ACTION",
    sonic: "teamd|teammgrd|teamsyncd|tlm_teamd|orchagent|syncd|portsyncd|swss|redis|bgpd",
    kernel: "kernel|veth|link|eth\\d|PortChannel",
    all: ""
  };

  let currentPreset = "lag";
  let sinceTs = "";
  let liveOn = true;
  let lastItems = [];
  let lastSignature = "";

  const sourceSel = document.getElementById("sourceSel");
  const searchInput = document.getElementById("searchInput");
  const clearInputBtn = document.getElementById("clearInputBtn");
  const regexHint = document.getElementById("regexHint");
  const hideNoiseChk = document.getElementById("hideNoiseChk");
  const rotatedChk = document.getElementById("rotatedChk");
  const limitSel = document.getElementById("limitSel");
  const markBtn = document.getElementById("markBtn");
  const resetMarkBtn = document.getElementById("resetMarkBtn");
  const liveBtn = document.getElementById("liveBtn");
  const exportBtn = document.getElementById("exportBtn");
  const autoScrollChk = document.getElementById("autoScrollChk");
  const logBody = document.getElementById("logBody");
  const tableWrap = document.getElementById("tableWrap");
  const summaryText = document.getElementById("summaryText");
  const statusPill = document.getElementById("statusPill");
  const warnBanner = document.getElementById("warnBanner");

  // 初始化把默认预设填入正则框
  searchInput.value = PRESET_PATTERNS[currentPreset];

  function escHtml(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }

  // 支持真实正则高亮（含 | 分支、\d 等），并防止空分支死循环
  function highlight(text, pattern) {
    if (!pattern) return escHtml(text);
    const trimmed = pattern.replace(/^\|+|\|+$/g, "");
    if (!trimmed) return escHtml(text);
    let re;
    try {
      re = new RegExp(trimmed, "gi");
    } catch (_) {
      try {
        re = new RegExp(trimmed.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
      } catch (__) {
        return escHtml(text);
      }
    }
    let out = "";
    let lastIdx = 0;
    let m;
    let guard = 0;
    while ((m = re.exec(text)) !== null && guard < 200) {
      guard++;
      if (m[0].length === 0) {
        re.lastIndex++;
        continue;
      }
      out += escHtml(text.slice(lastIdx, m.index));
      out += "<mark>" + escHtml(m[0]) + "</mark>";
      lastIdx = m.index + m[0].length;
    }
    out += escHtml(text.slice(lastIdx));
    return out;
  }

  function syncPresetActiveState() {
    const val = searchInput.value.trim();
    currentPreset = "custom";
    document.querySelectorAll("#presetGroup button").forEach(b => {
      const p = b.dataset.preset;
      if (PRESET_PATTERNS[p] === val) {
        b.classList.add("active");
        currentPreset = p;
      } else {
        b.classList.remove("active");
      }
    });
  }

  async function fetchLogs(forceScroll = false) {
    const q = searchInput.value.trim();
    const params = new URLSearchParams({
      source: sourceSel.value,
      preset: "custom",
      q: q,
      hide_noise: hideNoiseChk.checked ? "1" : "0",
      rotated: rotatedChk.checked ? "1" : "0",
      limit: limitSel.value,
      since_ts: sinceTs
    });

    try {
      const resp = await fetch("/api/logs?" + params.toString());
      const data = await resp.json();
      statusPill.textContent = (liveOn ? "LIVE · " : "PAUSED · ") + data.server_time;
      regexHint.textContent = data.regex_hint || "";

      if (data.warning) {
        warnBanner.style.display = "block";
        warnBanner.textContent = data.warning;
      } else {
        warnBanner.style.display = "none";
      }

      let markInfo = sinceTs ? ` · 起点 ≥ ${sinceTs}` : "";
      summaryText.textContent = `扫描 ${data.scanned} 行，匹配 ${data.matched} 条，当前展示最后 ${data.returned} 条${markInfo}`;

      const sig = data.returned + ":" + (data.items.length ? data.items[data.items.length - 1].raw : "") + ":" + q;
      if (sig === lastSignature && !forceScroll) {
        return;
      }
      lastSignature = sig;
      lastItems = data.items;

      if (!data.items.length) {
        logBody.innerHTML = `<tr><td colspan="3" class="empty">当前正则未匹配到日志（可修改上方正则框、勾选“含 syslog.1 历史”或点“全部日志”）</td></tr>`;
        return;
      }

      const rowsHtml = data.items.map(it => {
        const pidPart = it.pid ? `<span class="pid">[${escHtml(it.pid)}]</span>` : "";
        return `<tr class="lv-${it.level}">
          <td class="ts">${escHtml(it.ts)}</td>
          <td class="tag">${highlight(it.tag, q)}${pidPart}</td>
          <td class="msg">${highlight(it.msg, q)}</td>
        </tr>`;
      }).join("");
      logBody.innerHTML = rowsHtml;

      if (autoScrollChk.checked || forceScroll) {
        tableWrap.scrollTop = tableWrap.scrollHeight;
      }
    } catch (e) {
      statusPill.textContent = "连接断开（请确认 WSL 脚本仍在运行）";
    }
  }

  document.getElementById("presetGroup").addEventListener("click", e => {
    const btn = e.target.closest("button[data-preset]");
    if (!btn) return;
    const p = btn.dataset.preset;
    searchInput.value = PRESET_PATTERNS[p] ?? "";
    syncPresetActiveState();
    lastSignature = "";
    fetchLogs(true);
    searchInput.focus();
  });

  document.getElementById("regexTipBar").addEventListener("click", e => {
    const codeEl = e.target.closest("code[data-sample]");
    if (!codeEl) return;
    searchInput.value = codeEl.dataset.sample;
    syncPresetActiveState();
    lastSignature = "";
    fetchLogs(true);
    searchInput.focus();
  });

  clearInputBtn.addEventListener("click", () => {
    searchInput.value = "";
    syncPresetActiveState();
    lastSignature = "";
    fetchLogs(true);
    searchInput.focus();
  });

  [sourceSel, hideNoiseChk, rotatedChk, limitSel].forEach(el => {
    el.addEventListener("change", () => { lastSignature = ""; fetchLogs(true); });
  });

  let debounceTimer = null;
  searchInput.addEventListener("input", () => {
    syncPresetActiveState();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => { lastSignature = ""; fetchLogs(false); }, 220);
  });

  markBtn.addEventListener("click", () => {
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    sinceTs = `${now.getFullYear()}-${pad(now.getMonth()+1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    resetMarkBtn.style.display = "inline-block";
    lastSignature = "";
    fetchLogs(true);
  });

  resetMarkBtn.addEventListener("click", () => {
    sinceTs = "";
    resetMarkBtn.style.display = "none";
    lastSignature = "";
    fetchLogs(true);
  });

  liveBtn.addEventListener("click", () => {
    liveOn = !liveOn;
    liveBtn.classList.toggle("on", liveOn);
    liveBtn.textContent = liveOn ? "● 自动刷新 (2s)" : "⏸ 已暂停刷新";
    fetchLogs(false);
  });

  exportBtn.addEventListener("click", () => {
    const content = lastItems.map(i => i.raw).join("\n") + "\n";
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `sonic-syslog-${currentPreset}-${Date.now()}.log`;
    a.click();
  });

  let prevCnt = null;
  async function fetchCounters() {
    const cntGrid = document.getElementById("cntGrid");
    const cntHint = document.getElementById("cntHint");
    try {
      const resp = await fetch("/api/counters");
      const data = await resp.json();
      if (!data.active) {
        cntHint.textContent = "当前未运行实验 A（运行 lacp-failover-lab.sh setup 后自动显示 6 个端口实时速率）";
        cntGrid.innerHTML = "";
        prevCnt = null;
        return;
      }
      const dt = prevCnt ? Math.max(data.ts - prevCnt.ts, 0.2) : 1;
      const prevMap = {};
      if (prevCnt) {
        prevCnt.ifaces.forEach(x => { prevMap[x.ns + ":" + x.ifname] = x; });
      }
      cntHint.textContent = "绿条=实时收发占比（以 220 pkt/s 为满刻度）";
      cntGrid.innerHTML = data.ifaces.map(it => {
        const key = it.ns + ":" + it.ifname;
        const p = prevMap[key];
        const txPps = p ? Math.max(0, (it.tx - p.tx) / dt) : 0;
        const rxPps = p ? Math.max(0, (it.rx - p.rx) / dt) : 0;
        const mainPps = it.ns === "sw" ? txPps : rxPps;
        const pct = Math.min(100, Math.round((mainPps / 220) * 100));
        const badge = it.carrier ? `<span class="badge-up">CARRIER UP</span>` : `<span class="badge-down">DOWN</span>`;
        const cls = it.carrier ? "cnt-card" : "cnt-card down";
        return `<div class="${cls}">
          <div class="cnt-top"><span>${it.ns}:${it.ifname}</span>${badge}</div>
          <div style="color:#5c6b7a;margin-bottom:2px;">${it.desc}</div>
          <div class="cnt-pps">TX ${txPps.toFixed(0)}/s · RX ${rxPps.toFixed(0)}/s</div>
          <div class="cnt-bar-bg"><div class="cnt-bar-fill" style="width:${pct}%"></div></div>
          <div class="cnt-sub">总TX:${it.tx} 总RX:${it.rx} Drop:${it.drop}</div>
        </div>`;
      }).join("");
      prevCnt = data;
    } catch (_) {}
  }

  fetchLogs(true);
  fetchCounters();
  setInterval(() => { if (liveOn) fetchLogs(false); }, 1500);
  setInterval(() => { if (liveOn) fetchCounters(); }, 1000);
</script>
</body>
</html>
"""


class LogRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # 安静模式，避免每次轮询都在终端刷屏或反写日志
        pass

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            body = INDEX_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/logs":
            params = parse_qs(parsed.query)
            payload = json.dumps(query_logs(params), ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        elif parsed.path == "/api/counters":
            payload = json.dumps(query_counters(), ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        else:
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")


def main():
    parser = argparse.ArgumentParser(description="WSL & SONiC Syslog Web Viewer")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址 (默认 0.0.0.0，方便 Windows 浏览器访问)")
    parser.add_argument("--port", type=int, default=8765, help="监听端口 (默认 8765)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), LogRequestHandler)
    print(f"============================================================")
    print(f" WSL Syslog Web 查看器已启动！")
    print(f" 请在 Windows 浏览器打开: http://127.0.0.1:{args.port}")
    print(f" 按 Ctrl+C 停止服务")
    print(f"============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")


if __name__ == "__main__":
    main()
