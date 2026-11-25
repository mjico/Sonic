#!/usr/bin/env python3
"""
WSL & 容器 通用网络实验台：接口监控 + 自定义发流器 + Syslog 查看器 (零依赖单文件版)
用法（在 WSL Ubuntu root 下运行）：
    python3 /mnt/d/AI_Proj/Sonic/scripts/wsl-syslog-web.py
然后在 Windows 浏览器打开：
    http://127.0.0.1:8765
"""

import argparse
import json
import os
import re
import subprocess
import sys
import syslog
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TRAFFIC_GEN_SCRIPT = os.path.join(SCRIPT_DIR, "traffic-gen.py")
LAB_A_SCRIPT = os.path.join(SCRIPT_DIR, "lacp-failover-lab.sh")

SYSLOG_PATH = "/var/log/syslog"
SYSLOG_ROTATED = "/var/log/syslog.1"

SAFE_TOKEN_RE = re.compile(r"^[a-zA-Z0-9_.:@-]+$")
ANSI_ESCAPE_RE = re.compile(r"(?:\x1b|#033)\[[0-9;]*[a-zA-Z]")

LINE_ISO_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?)\s+"
    r"(?P<host>\S+)\s+(?P<tag>[^:\[\s]+)(?:\[(?P<pid>\d+)\])?:\s?(?P<msg>.*)$"
)
LINE_TRAD_RE = re.compile(
    r"^(?P<ts>[A-Z][a-z]{2}\s+\d+\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<host>\S+)\s+(?P<tag>[^:\[\s]+)(?:\[(?P<pid>\d+)\])?:\s?(?P<msg>.*)$"
)

NOISE_RE = re.compile(r"wsl-pro-service|packagekit|systemd-resolved|cron\[", re.IGNORECASE)

PRESETS = {
    "lag": r"teamd|teammgrd|teamsyncd|tlm_teamd|portchannel|lacp|sw-eth|peer-eth|pc\d|LAB_ACTION|LINK_CTRL|TRAFFIC_CTRL",
    "sonic": r"teamd|teammgrd|teamsyncd|tlm_teamd|orchagent|syncd|portsyncd|swss|redis|bgpd",
    "kernel": r"kernel|veth|link|eth\d|PortChannel",
    "all": "",
}


# ==================== 后台发流进程管理 ====================
class TrafficManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.config: dict | None = None
        self.started_at: float | None = None

    def status(self) -> dict:
        with self.lock:
            running = self.proc is not None and self.proc.poll() is None
            if not running:
                self.proc = None
            return {
                "running": running,
                "config": self.config if running else None,
                "uptime_sec": round(time.time() - self.started_at, 1) if (running and self.started_at) else 0,
            }

    def stop(self) -> dict:
        with self.lock:
            if self.proc and self.proc.poll() is None:
                try:
                    # 结束整个进程组（含 sink 与 tx 子进程）
                    os.killpg(os.getpgid(self.proc.pid), 15)
                except Exception:
                    try:
                        self.proc.terminate()
                    except Exception:
                        pass
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    pass
                emit_lab_log("TRAFFIC_CTRL", ">>> [发流停止] 已停止背景流量发生器")
            self.proc = None
            self.config = None
            self.started_at = None
            return {"ok": True, "running": False}

    def start(self, cfg: dict) -> dict:
        tx_scope = str(cfg.get("tx_scope", "host")).strip()
        sink_scope = str(cfg.get("sink_scope", "")).strip()
        src_ip = str(cfg.get("src_ip", "")).strip()
        dst_ip = str(cfg.get("dst_ip", "10.0.0.2")).strip()
        dst_port = int(cfg.get("dst_port", 10000))
        base_sport = int(cfg.get("base_sport", 20000))
        flows = max(1, min(int(cfg.get("flows", 32)), 1024))
        pps = max(1, min(int(cfg.get("pps", 200)), 100000))
        size = max(16, min(int(cfg.get("size", 128)), 9000))

        validate_scope(tx_scope)
        if sink_scope and sink_scope != "none":
            validate_scope(sink_scope)
        if not dst_ip or not SAFE_TOKEN_RE.match(dst_ip):
            raise ValueError("目的 IP 格式不合法")
        if src_ip and not SAFE_TOKEN_RE.match(src_ip):
            raise ValueError("源 IP 格式不合法")

        self.stop()

        cmd = [
            sys.executable,
            TRAFFIC_GEN_SCRIPT,
            "--tx-scope", tx_scope,
            "--sink-scope", sink_scope if sink_scope != "none" else "",
            "--src-ip", src_ip,
            "--dst-ip", dst_ip,
            "--dst-port", str(dst_port),
            "--base-sport", str(base_sport),
            "--flows", str(flows),
            "--pps", str(pps),
            "--size", str(size),
        ]
        with self.lock:
            self.proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.config = {
                "tx_scope": tx_scope,
                "sink_scope": sink_scope,
                "src_ip": src_ip,
                "dst_ip": dst_ip,
                "dst_port": dst_port,
                "base_sport": base_sport,
                "flows": flows,
                "pps": pps,
                "size": size,
            }
            self.started_at = time.time()

        emit_lab_log(
            "TRAFFIC_CTRL",
            f">>> [发流启动] {tx_scope}({src_ip or 'auto'}) -> {dst_ip}:{dst_port} | {flows}条流 | {pps} pkt/s | {size}B",
        )
        return {"ok": True, **self.status()}


TRAFFIC_MGR = TrafficManager()


def emit_lab_log(ident: str, message: str):
    try:
        syslog.openlog(ident=ident, facility=syslog.LOG_USER)
        syslog.syslog(syslog.LOG_NOTICE, message)
        syslog.closelog()
    except Exception:
        pass


# ==================== 空间与接口发现 / 读取 / 控制 ====================
def validate_scope(scope: str) -> tuple[str, str]:
    if scope == "host":
        return ("host", "")
    if ":" not in scope:
        raise ValueError(f"非法 scope: {scope}")
    kind, name = scope.split(":", 1)
    if kind not in ("netns", "docker") or not SAFE_TOKEN_RE.match(name):
        raise ValueError(f"非法 scope: {scope}")
    return (kind, name)


def scope_exec_prefix(scope: str) -> list[str]:
    kind, name = validate_scope(scope)
    if kind == "host":
        return []
    if kind == "netns":
        return ["ip", "netns", "exec", name]
    return ["docker", "exec", name]


def list_ifaces_in_scope(scope: str) -> list[dict]:
    """列出指定 scope 中的所有接口及其 IPv4 地址和链路状态"""
    prefix = scope_exec_prefix(scope)
    try:
        proc = subprocess.run(
            prefix + ["ip", "-j", "-4", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        addr_map: dict[str, list[str]] = {}
        if proc.returncode == 0 and proc.stdout.strip():
            for item in json.loads(proc.stdout):
                ifn = item.get("ifname", "")
                ips = [
                    f"{a['local']}/{a['prefixlen']}"
                    for a in item.get("addr_info", [])
                    if a.get("family") == "inet" and "local" in a
                ]
                addr_map[ifn] = ips

        # 用 ip -j link show 拿到即便没有配 IPv4 的二层成员口（如 sw-eth0）
        lproc = subprocess.run(
            prefix + ["ip", "-j", "link", "show"],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        result = []
        if lproc.returncode == 0 and lproc.stdout.strip():
            for item in json.loads(lproc.stdout):
                ifn = item.get("ifname", "")
                if not ifn:
                    continue
                # 去掉 veth if12@if13 尾巴（ip -j 里 ifname 本身已是干净名字）
                flags = item.get("flags", [])
                result.append({
                    "ifname": ifn,
                    "operstate": item.get("operstate", "UNKNOWN"),
                    "admin_up": "UP" in flags,
                    "carrier": "LOWER_UP" in flags,
                    "ips": addr_map.get(ifn, []),
                })
        return result
    except Exception:
        return []


def discover_environment() -> dict:
    scopes = [{"id": "host", "label": "WSL 本机 (host)", "type": "host"}]

    # 发现 ip netns
    try:
        p = subprocess.run(["ip", "netns", "list"], capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                ns = line.split()[0].strip() if line.strip() else ""
                if ns and SAFE_TOKEN_RE.match(ns):
                    scopes.append({"id": f"netns:{ns}", "label": f"命名空间 netns:{ns}", "type": "netns"})
    except Exception:
        pass

    # 发现运行中的 docker 容器
    try:
        p = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                cname = line.strip()
                if cname and SAFE_TOKEN_RE.match(cname):
                    scopes.append({"id": f"docker:{cname}", "label": f"容器 docker:{cname}", "type": "docker"})
    except Exception:
        pass

    scope_ifaces = {}
    for s in scopes:
        scope_ifaces[s["id"]] = list_ifaces_in_scope(s["id"])

    return {"ok": True, "scopes": scopes, "interfaces": scope_ifaces}


def read_scope_counters(scope: str, ifnames: list[str]) -> list[dict]:
    valid_ifs = [i for i in ifnames if SAFE_TOKEN_RE.match(i)]
    if not valid_ifs:
        return []

    kind, _ = validate_scope(scope)
    items = []

    if kind == "host":
        for ifn in valid_ifs:
            base = f"/sys/class/net/{ifn}"
            if not os.path.isdir(base):
                items.append({"scope": scope, "ifname": ifn, "exists": False})
                continue
            items.append(_read_sysfs_iface(scope, ifn, base))
        return items

    prefix = scope_exec_prefix(scope)
    # 在目标空间内用单次 sh 批量读多个接口，极低开销
    quoted = " ".join(valid_ifs)
    sh_code = (
        f"for i in {quoted}; do "
        "if [ -d /sys/class/net/$i ]; then "
        "fl=$(cat /sys/class/net/$i/flags 2>/dev/null || echo 0x0); "
        "ca=$(cat /sys/class/net/$i/carrier 2>/dev/null || echo 0); "
        "tx=$(cat /sys/class/net/$i/statistics/tx_packets 2>/dev/null || echo 0); "
        "rx=$(cat /sys/class/net/$i/statistics/rx_packets 2>/dev/null || echo 0); "
        "dr=$(cat /sys/class/net/$i/statistics/tx_dropped 2>/dev/null || echo 0); "
        'echo "$i|1|$fl|$ca|$tx|$rx|$dr"; '
        "else "
        'echo "$i|0|0x0|0|0|0|0"; '
        "fi; done"
    )
    try:
        proc = subprocess.run(prefix + ["sh", "-c", sh_code], capture_output=True, text=True, timeout=2.5)
        if proc.returncode != 0:
            return [{"scope": scope, "ifname": i, "exists": False} for i in valid_ifs]
        for line in proc.stdout.strip().splitlines():
            parts = line.split("|")
            if len(parts) == 7:
                ifn, ex, fl, ca, tx, rx, dr = parts
                flags_int = int(fl, 16) if fl.startswith("0x") else 0
                items.append({
                    "scope": scope,
                    "ifname": ifn,
                    "exists": ex == "1",
                    "admin_up": bool(flags_int & 0x1),
                    "carrier": ca.strip() == "1",
                    "tx": int(tx),
                    "rx": int(rx),
                    "drop": int(dr),
                })
    except Exception:
        return [{"scope": scope, "ifname": i, "exists": False} for i in valid_ifs]
    return items


def _read_sysfs_iface(scope: str, ifn: str, base: str) -> dict:
    def rd(rel: str, default: str = "0") -> str:
        try:
            with open(os.path.join(base, rel), "r") as f:
                return f.read().strip()
        except Exception:
            return default

    fl = rd("flags", "0x0")
    flags_int = int(fl, 16) if fl.startswith("0x") else 0
    return {
        "scope": scope,
        "ifname": ifn,
        "exists": True,
        "admin_up": bool(flags_int & 0x1),
        "carrier": rd("carrier", "0") == "1",
        "tx": int(rd("statistics/tx_packets", "0")),
        "rx": int(rd("statistics/rx_packets", "0")),
        "drop": int(rd("statistics/tx_dropped", "0")),
    }


def query_custom_counters(params: dict) -> dict:
    raw_targets = params.get("targets", [""])[0].strip()
    if not raw_targets:
        return {"ok": True, "ts": time.time(), "items": [], "traffic": TRAFFIC_MGR.status()}

    grouped: dict[str, list[str]] = {}
    order: list[tuple[str, str]] = []
    for token in raw_targets.split(","):
        if "/" not in token:
            continue
        scope, ifname = token.split("/", 1)
        scope, ifname = scope.strip(), ifname.strip()
        try:
            validate_scope(scope)
            if not SAFE_TOKEN_RE.match(ifname):
                continue
        except ValueError:
            continue
        order.append((scope, ifname))
        if ifname not in grouped.setdefault(scope, []):
            grouped[scope].append(ifname)

    fetched: dict[tuple[str, str], dict] = {}
    for scope, iflist in grouped.items():
        for item in read_scope_counters(scope, iflist):
            fetched[(item["scope"], item["ifname"])] = item

    ordered_items = [
        fetched.get((s, i), {"scope": s, "ifname": i, "exists": False})
        for s, i in order
    ]
    return {"ok": True, "ts": time.time(), "items": ordered_items, "traffic": TRAFFIC_MGR.status()}


def set_link_state(scope: str, ifname: str, state: str) -> dict:
    validate_scope(scope)
    if not SAFE_TOKEN_RE.match(ifname):
        raise ValueError(f"非法接口名: {ifname}")
    if state not in ("up", "down"):
        raise ValueError("state 只能是 up 或 down")

    prefix = scope_exec_prefix(scope)
    emit_lab_log("LINK_CTRL", f">>> [链路控制] {scope} 接口 {ifname} -> {state.upper()}")
    proc = subprocess.run(
        prefix + ["ip", "link", "set", "dev", ifname, state],
        capture_output=True,
        text=True,
        timeout=3,
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "ip link set 失败").strip())
    return {"ok": True, "scope": scope, "ifname": ifname, "state": state}


def run_template_init(template_id: str) -> dict:
    if template_id == "lab_a":
        if not os.path.exists(LAB_A_SCRIPT):
            raise RuntimeError(f"未找到脚本: {LAB_A_SCRIPT}")
        emit_lab_log("LAB_ACTION", ">>> [模板初始化] 正在构建实验 A (netns:sw <-> netns:peer) 双线 LACP 拓扑...")
        proc = subprocess.run(
            ["bash", LAB_A_SCRIPT, "setup"],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout or "初始化失败").strip())
        return {"ok": True, "output": proc.stdout[-1500:]}
    raise ValueError(f"未知初始化模板: {template_id}")


# ==================== Syslog 解析与查询 ====================
def parse_syslog_line(raw_line: str, idx: int) -> dict:
    clean = ANSI_ESCAPE_RE.sub("", raw_line.rstrip("\r\n"))
    m = LINE_ISO_RE.match(clean) or LINE_TRAD_RE.match(clean)
    if m:
        ts = m.group("ts")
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
    if tag.upper() in ("LAB_ACTION", "LINK_CTRL", "TRAFFIC_CTRL"):
        level = "action"
    elif any(k in lower for k in ["error", "err:", "failed", "fatal", "crit", "panic"]):
        level = "err"
    elif any(k in lower for k in ['-> "current"', "went up", "carrier changed to up", "successfully started", "selected into aggregator", "enabling port"]):
        level = "ok"
    elif any(k in lower for k in ["warn", '-> "expired"', '-> "defaulted"', '-> "disabled"', "went down", "carrier changed to down", "unselected from aggregator", "disabling port", "removed"]):
        level = "warn"

    return {"id": idx, "ts": short_ts, "tag": tag, "pid": pid, "msg": msg, "level": level, "raw": clean}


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
    return lines[-max_scan:] if len(lines) > max_scan else lines


def read_docker_lines(container: str, max_lines: int = 5000) -> tuple[list[str], str]:
    if not SAFE_TOKEN_RE.match(container):
        return [], "非法容器名"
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
    except Exception as e:
        return [], str(e)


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
    return {
        "ok": True,
        "warning": warning,
        "regex_hint": regex_hint,
        "server_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scanned": len(raw_lines),
        "matched": total_matched,
        "returned": len(sliced),
        "items": sliced,
    }


# ==================== 前端单页应用 ====================
INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>WSL & SONiC 通用网络实验工作台</title>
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
    header { background: var(--navy); color: #fff; padding: 14px 24px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; }
    header h1 { margin: 0; font-size: 19px; }
    header .sub { font-size: 12px; color: #cbd5e1; margin-top: 2px; }
    .header-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .tpl-bar { background: rgba(255,255,255,0.1); padding: 5px 10px; border-radius: 8px; display: flex; align-items: center; gap: 8px; font-size: 13px; }
    .tpl-bar select { padding: 4px 8px; border-radius: 5px; border: none; font-size: 13px; }
    .status-pill { font-size: 12px; padding: 5px 12px; border-radius: 999px; background: rgba(255,255,255,0.14); color: #7ee0c6; font-family: Consolas, monospace; }

    main { max-width: 1480px; margin: 0 auto; padding: 14px 18px 40px; display: flex; flex-direction: column; gap: 12px; }
    .panel { background: var(--card); border-radius: 10px; padding: 12px 16px; box-shadow: 0 1px 3px rgba(11,37,69,.07); }
    .panel-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
    .panel-head h2 { margin: 0; font-size: 15px; color: var(--navy); display: flex; align-items: center; gap: 8px; }
    .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    label { font-size: 12px; color: var(--muted); font-weight: 600; }
    select, input[type="text"], input[type="number"] { padding: 6px 9px; border: 1px solid #cbd5e1; border-radius: 6px; font-size: 13px; font-family: inherit; }
    input[type="number"] { width: 88px; font-family: Consolas, monospace; }
    button { cursor: pointer; border: 1px solid #cbd5e1; background: #fff; color: #1c2834; padding: 5px 11px; border-radius: 6px; font-size: 12px; transition: all .15s; }
    button:hover { border-color: var(--blue); color: var(--blue); }
    button.primary { background: var(--blue); color: #fff; border-color: var(--blue); font-weight: 600; }
    button.primary:hover { opacity: 0.92; color: #fff; }
    button.teal { background: var(--teal); color: #fff; border-color: var(--teal); font-weight: 600; }
    button.danger { background: #fff5f5; color: var(--red); border-color: #ffa8a8; font-weight: 600; }
    button.active { background: var(--blue); color: #fff; border-color: var(--blue); font-weight: 600; }
    button.btn-mark { background: #fff6e6; border-color: #f59f00; color: var(--amber); font-weight: 600; }
    button.btn-live.on { background: #e7f6f2; border-color: var(--teal); color: var(--teal); font-weight: 600; }

    /* 接口监控网格 */
    .cnt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(225px, 1fr)); gap: 8px; margin-top: 10px; }
    .cnt-card { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; background: #f8fafc; font-size: 12px; position: relative; }
    .cnt-card.down { background: #fff5f5; border-color: #ffc9c9; }
    .cnt-card.missing { opacity: 0.6; border-style: dashed; }
    .cnt-top { display: flex; justify-content: space-between; align-items: center; gap: 4px; margin-bottom: 4px; }
    .cnt-title { font-weight: 700; color: var(--navy); font-family: Consolas, monospace; font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .cnt-scope { font-size: 11px; color: var(--muted); font-family: Consolas, monospace; }
    .badge-up { background: #d3f9d8; color: #2b8a3e; padding: 1px 6px; border-radius: 99px; font-size: 11px; font-weight: 700; }
    .badge-down { background: #ffe3e3; color: #c92a2a; padding: 1px 6px; border-radius: 99px; font-size: 11px; font-weight: 700; }
    .cnt-pps { font-family: Consolas, monospace; font-size: 14px; font-weight: 700; color: var(--blue); margin: 4px 0 2px; }
    .cnt-bar-bg { height: 5px; background: #e2e8f0; border-radius: 3px; overflow: hidden; margin: 4px 0; }
    .cnt-bar-fill { height: 100%; background: var(--teal); transition: width .25s; }
    .cnt-foot { display: flex; justify-content: space-between; align-items: center; margin-top: 5px; gap: 4px; }
    .cnt-sub { font-family: Consolas, monospace; color: var(--muted); font-size: 11px; }
    .mini-btn { padding: 2px 6px; font-size: 11px; border-radius: 4px; }
    .mini-btn.down-act { color: var(--amber); border-color: #ffd8a8; background: #fff9db; }
    .mini-btn.up-act { color: var(--teal); border-color: #96f2d7; background: #e6fcf5; }
    .mini-del { border: none; background: transparent; color: #94a3b8; font-size: 14px; padding: 0 4px; line-height: 1; }
    .mini-del:hover { color: var(--red); }

    /* 发流面板 */
    .tf-status { font-size: 12px; font-family: Consolas, monospace; padding: 3px 10px; border-radius: 99px; background: #f1f5f9; color: var(--muted); }
    .tf-status.running { background: #d3f9d8; color: #2b8a3e; font-weight: 700; }
    .field { display: flex; align-items: center; gap: 5px; }

    /* 日志区 */
    #searchInput { min-width: 300px; flex: 1; font-family: Consolas, "Courier New", monospace; color: #0b2545; background: #f8fafc; }
    #searchInput:focus { outline: none; border-color: var(--blue); background: #fff; }
    .regex-tip { font-size: 12px; color: var(--muted); background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 6px 10px; margin-top: 8px; display: flex; flex-wrap: wrap; gap: 12px; align-items: center; }
    .regex-tip code { font-family: Consolas, monospace; color: var(--blue); background: #e8f1fe; padding: 1px 5px; border-radius: 4px; cursor: pointer; }
    .regex-err { color: var(--amber); font-weight: 600; margin-left: auto; }
    .warn-banner { display: none; background: #fff6e6; color: var(--amber); border: 1px solid #ffd8a8; padding: 8px 12px; border-radius: 8px; font-size: 13px; }

    .log-box { background: #0d1b2a; color: #e2e8f0; border-radius: 10px; overflow: hidden; box-shadow: 0 2px 6px rgba(11,37,69,.12); }
    .log-table-wrap { max-height: 56vh; overflow-y: auto; font-family: Consolas, "Courier New", monospace; font-size: 13px; line-height: 1.48; }
    table { width: 100%; border-collapse: collapse; }
    thead th { position: sticky; top: 0; background: #162a42; color: #94a3b8; text-align: left; padding: 7px 10px; font-size: 12px; border-bottom: 1px solid #233b57; z-index: 1; }
    tbody tr { border-bottom: 1px solid rgba(255,255,255,0.04); }
    tbody tr:hover { background: rgba(255,255,255,0.06); }
    td { padding: 4px 10px; vertical-align: top; }
    td.ts { width: 190px; white-space: nowrap; color: #94a3b8; }
    td.tag { width: 205px; white-space: nowrap; color: #7dd3fc; font-weight: 600; }
    td.tag .pid { color: #64748b; font-weight: 400; }
    td.msg { word-break: break-all; white-space: pre-wrap; }
    tr.lv-ok td.msg { color: #6ee7b7; }
    tr.lv-warn { background: rgba(245, 159, 0, 0.08); }
    tr.lv-warn td.msg { color: #fcd34d; }
    tr.lv-err { background: rgba(224, 49, 49, 0.14); }
    tr.lv-err td.msg { color: #fca5a5; font-weight: 600; }
    tr.lv-action { background: rgba(59, 130, 246, 0.24); border-top: 1px solid #3b82f6; border-bottom: 1px solid #3b82f6; }
    tr.lv-action td.tag { color: #c084fc; }
    tr.lv-action td.msg { color: #ffffff; font-weight: 700; }
    mark { background: #f59f00; color: #0b2545; padding: 0 2px; border-radius: 2px; }
    .empty { padding: 28px; text-align: center; color: #94a3b8; font-size: 13px; }
  </style>
</head>
<body>
  <header>
    <div>
      <h1>WSL & 容器 通用网络实验工作台</h1>
      <div class="sub">通用接口速率监控 · 自定义多流发包器 · 实时正则 Syslog（支持 host / ip netns / docker 容器）</div>
    </div>
    <div class="header-right">
      <div class="tpl-bar">
        <span>快速配置模板：</span>
        <select id="tplSelect">
          <option value="">-- 自定义（当前自由配置） --</option>
          <option value="lab_a_multi">模板：实验 A（sw ↔ peer 双线 LAG · 32流负载均衡）</option>
          <option value="lab_a_single">模板：实验 A（单流对照 · 1条流固定走单线）</option>
          <option value="lab_b_vs">模板：实验 B（docker:vs PortChannel 与 Ethernet 口）</option>
          <option value="host_only">模板：WSL 本机网卡 (host)</option>
        </select>
        <button id="applyTplBtn" class="primary">加载模板</button>
        <button id="initLabABtn" title="若尚未创建实验 A 的 sw/peer 命名空间，可一键构建拓扑">初始化实验A拓扑</button>
      </div>
      <div class="status-pill" id="statusPill">连接中...</div>
    </div>
  </header>

  <main>
    <!-- 1. 通用接口监控面板 -->
    <section class="panel">
      <div class="panel-head">
        <h2>📊 接口实时速率与状态监控 <span style="font-weight:400;font-size:12px;color:#5c6b7a" id="scaleHint"></span></h2>
        <div class="row">
          <label>空间：</label>
          <select id="monScopeSel"></select>
          <label>接口：</label>
          <select id="monIfaceSel"></select>
          <button id="addIfaceBtn" class="primary">+ 添加接口</button>
          <button id="addAllScopeBtn">+ 添加该空间全部网口</button>
          <button id="refreshEnvBtn" title="重新扫描 WSL 里的 netns 和 docker 容器">🔄 刷新空间列表</button>
          <button id="clearCardsBtn">清空面板</button>
        </div>
      </div>
      <div id="cntGrid" class="cnt-grid"></div>
    </section>

    <!-- 2. 通用自定义发流器 -->
    <section class="panel">
      <div class="panel-head">
        <h2>
          🚀 通用 UDP 发流器
          <span class="tf-status" id="tfStatusBadge">未运行</span>
        </h2>
        <div class="row">
          <button id="startTrafficBtn" class="teal">▶ 启动 / 应用发流参数</button>
          <button id="stopTrafficBtn" class="danger">⏹ 停止发流</button>
        </div>
      </div>
      <div class="row">
        <div class="field">
          <label>发送端空间：</label>
          <select id="tfTxScope"></select>
        </div>
        <div class="field">
          <label>源 IP(可选)：</label>
          <input type="text" id="tfSrcIp" placeholder="留空自动选路由" style="width:125px;font-family:Consolas,monospace;">
        </div>
        <div class="field">
          <label>目的 IP：</label>
          <input type="text" id="tfDstIp" value="10.0.0.2" style="width:125px;font-family:Consolas,monospace;">
        </div>
        <div class="field">
          <label>目的端口：</label>
          <input type="number" id="tfDstPort" value="10000" min="1" max="65535">
        </div>
        <div class="field" title="变化不同 UDP 源端口的数量：设为 1 可观察单流不分散，设为 32 可观察多流哈希均衡">
          <label>并发流数(源端口数)：</label>
          <input type="number" id="tfFlows" value="32" min="1" max="1024">
        </div>
        <div class="field">
          <label>总速率(pkt/s)：</label>
          <input type="number" id="tfPps" value="200" min="1" max="100000">
        </div>
        <div class="field">
          <label>包大小(B)：</label>
          <input type="number" id="tfSize" value="128" min="16" max="9000">
        </div>
        <div class="field" title="在对端空间自动监听该 UDP 端口静默吃掉流量，防止内核回发 ICMP Port Unreachable 污染反向计数">
          <label>对端吸收器(可选)：</label>
          <select id="tfSinkScope"></select>
        </div>
      </div>
    </section>

    <!-- 3. Syslog 工具栏与实时日志 -->
    <section class="panel" style="padding-bottom:10px;">
      <div class="row" style="margin-bottom:8px;">
        <label>日志源：</label>
        <select id="logSourceSel">
          <option value="wsl">WSL 本机 /var/log/syslog</option>
        </select>

        <label style="margin-left:6px;">正则模板（点击填入下方输入框）：</label>
        <div class="row" id="presetGroup">
          <button data-preset="lag" class="active">LAG / teamd</button>
          <button data-preset="sonic">SONiC 全组件</button>
          <button data-preset="kernel">内核 / 网口</button>
          <button data-preset="all">全部日志（清空）</button>
        </div>

        <div style="margin-left:auto;" class="row">
          <button class="btn-mark" id="markBtn">⏱ 只看此刻起</button>
          <button id="resetMarkBtn" style="display:none;">取消起点</button>
          <button class="btn-live on" id="liveBtn">● 自动刷新</button>
          <button id="exportBtn">导出 .log</button>
        </div>
      </div>

      <div class="row">
        <label>搜索 / 正则：</label>
        <input type="text" id="searchInput" spellcheck="false" placeholder="支持完整正则，为空表示不过滤...">
        <button id="clearInputBtn">清空</button>
        <label><input type="checkbox" id="hideNoiseChk" checked> 屏蔽 WSL 噪音</label>
        <label><input type="checkbox" id="rotatedChk"> 含 syslog.1</label>
        <select id="limitSel">
          <option value="300">最近 300 条</option>
          <option value="500" selected>最近 500 条</option>
          <option value="1500">最近 1500 条</option>
        </select>
        <label><input type="checkbox" id="autoScrollChk" checked> 自动滚到底部</label>
      </div>

      <div class="regex-tip" id="regexTipBar">
        <span id="summaryText" style="color:#0b2545;font-weight:600;">加载中...</span>
        <span>| 语法示例：</span>
        <span>或 <code data-sample="teamd_PortChannel0001|teamd_pc0">teamd_PortChannel0001|teamd_pc0</code></span>
        <span>状态跳变 <code data-sample="Changed port state.*->">Changed port state.*-&gt;</code></span>
        <span>只看控制与故障 <code data-sample="LINK_CTRL|TRAFFIC_CTRL|went down|unselected|disabling|DOWN">控制动作+断线应对</code></span>
        <span class="regex-err" id="regexHint"></span>
      </div>
    </section>

    <div class="warn-banner" id="warnBanner"></div>

    <div class="log-box">
      <div class="log-table-wrap" id="tableWrap">
        <table>
          <thead>
            <tr>
              <th>时间</th>
              <th>进程 [PID]</th>
              <th>日志内容（紫底=你的链路/发流操作 · 绿=协商UP/入组 · 黄=断线/摘除 · 红=错误）</th>
            </tr>
          </thead>
          <tbody id="logBody"></tbody>
        </table>
      </div>
    </div>
  </main>

<script>
  const PRESET_PATTERNS = {
    lag: "teamd|teammgrd|teamsyncd|tlm_teamd|portchannel|lacp|sw-eth|peer-eth|pc\\d|LAB_ACTION|LINK_CTRL|TRAFFIC_CTRL",
    sonic: "teamd|teammgrd|teamsyncd|tlm_teamd|orchagent|syncd|portsyncd|swss|redis|bgpd",
    kernel: "kernel|veth|link|eth\\d|PortChannel",
    all: ""
  };

  const STORAGE_KEY = "sonic_workbench_monitored_v1";
  let envData = { scopes: [], interfaces: {} };
  let monitored = []; // [{scope, ifname}]
  let prevCounters = {}; // {"scope/ifname": {tx, rx, ts}}

  let sinceTs = "";
  let liveOn = true;
  let lastItems = [];
  let lastLogSig = "";

  // DOM 引用
  const monScopeSel = document.getElementById("monScopeSel");
  const monIfaceSel = document.getElementById("monIfaceSel");
  const cntGrid = document.getElementById("cntGrid");
  const scaleHint = document.getElementById("scaleHint");
  const tfTxScope = document.getElementById("tfTxScope");
  const tfSinkScope = document.getElementById("tfSinkScope");
  const tfSrcIp = document.getElementById("tfSrcIp");
  const tfDstIp = document.getElementById("tfDstIp");
  const tfDstPort = document.getElementById("tfDstPort");
  const tfFlows = document.getElementById("tfFlows");
  const tfPps = document.getElementById("tfPps");
  const tfSize = document.getElementById("tfSize");
  const tfStatusBadge = document.getElementById("tfStatusBadge");
  const logSourceSel = document.getElementById("logSourceSel");
  const searchInput = document.getElementById("searchInput");
  const regexHint = document.getElementById("regexHint");
  const summaryText = document.getElementById("summaryText");
  const statusPill = document.getElementById("statusPill");
  const warnBanner = document.getElementById("warnBanner");
  const logBody = document.getElementById("logBody");
  const tableWrap = document.getElementById("tableWrap");

  searchInput.value = PRESET_PATTERNS.lag;

  function saveMonitored() {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(monitored));
  }

  function loadMonitored() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr)) monitored = arr;
      }
    } catch (_) {}
  }

  function addMonitorTarget(scope, ifname) {
    if (!scope || !ifname) return;
    if (!monitored.some(x => x.scope === scope && x.ifname === ifname)) {
      monitored.push({ scope, ifname });
      saveMonitored();
    }
  }

  function removeMonitorTarget(scope, ifname) {
    monitored = monitored.filter(x => !(x.scope === scope && x.ifname === ifname));
    saveMonitored();
    fetchCounters();
  }

  // ==================== 环境自动发现 ====================
  async function refreshEnvironment() {
    try {
      const resp = await fetch("/api/discover");
      const data = await resp.json();
      if (!data.ok) return;
      envData = data;

      const prevMonScope = monScopeSel.value;
      const prevTxScope = tfTxScope.value;
      const prevSinkScope = tfSinkScope.value;
      const prevLogSrc = logSourceSel.value;

      const scopeOpts = data.scopes.map(s => `<option value="${escHtml(s.id)}">${escHtml(s.label)}</option>`).join("");
      monScopeSel.innerHTML = scopeOpts;
      tfTxScope.innerHTML = scopeOpts;
      tfSinkScope.innerHTML = `<option value="none">不启用吸收器</option>` + scopeOpts;

      if (data.scopes.some(s => s.id === prevMonScope)) monScopeSel.value = prevMonScope;
      if (data.scopes.some(s => s.id === prevTxScope)) tfTxScope.value = prevTxScope;
      if (prevSinkScope && (prevSinkScope === "none" || data.scopes.some(s => s.id === prevSinkScope))) {
        tfSinkScope.value = prevSinkScope;
      }

      // 同步更新日志源下拉框中的容器列表
      let logOpts = `<option value="wsl">WSL 本机 /var/log/syslog</option>`;
      data.scopes.filter(s => s.type === "docker").forEach(s => {
        logOpts += `<option value="${escHtml(s.id)}">容器 ${escHtml(s.id)} (/var/log/syslog)</option>`;
      });
      if (!data.scopes.some(s => s.id === "docker:vs")) {
        logOpts += `<option value="docker:vs">容器 docker:vs (未运行)</option>`;
      }
      logSourceSel.innerHTML = logOpts;
      if ([...logSourceSel.options].some(o => o.value === prevLogSrc)) logSourceSel.value = prevLogSrc;

      populateIfaceDropdown();

      // 首次打开且本地无缓存时，若检测到 netns:sw 自动加载合理的初始监控项，否则监控本机非 lo 口
      if (monitored.length === 0) {
        if (data.interfaces["netns:sw"]) {
          applyTemplate("lab_a_multi", false);
        } else {
          (data.interfaces["host"] || []).filter(i => i.ifname !== "lo").forEach(i => addMonitorTarget("host", i.ifname));
        }
      }
      fetchCounters();
    } catch (_) {}
  }

  function populateIfaceDropdown() {
    const sc = monScopeSel.value;
    const list = envData.interfaces[sc] || [];
    if (!list.length) {
      monIfaceSel.innerHTML = `<option value="">(无可用接口)</option>`;
      return;
    }
    monIfaceSel.innerHTML = list.map(it => {
      const ipStr = it.ips && it.ips.length ? ` [${it.ips.join(", ")}]` : "";
      const st = it.carrier ? "UP" : "DOWN";
      return `<option value="${escHtml(it.ifname)}">${escHtml(it.ifname)} (${st})${escHtml(ipStr)}</option>`;
    }).join("");
  }

  monScopeSel.addEventListener("change", populateIfaceDropdown);
  document.getElementById("refreshEnvBtn").addEventListener("click", refreshEnvironment);

  document.getElementById("addIfaceBtn").addEventListener("click", () => {
    addMonitorTarget(monScopeSel.value, monIfaceSel.value);
    document.getElementById("tplSelect").value = "";
    fetchCounters();
  });

  document.getElementById("addAllScopeBtn").addEventListener("click", () => {
    const sc = monScopeSel.value;
    (envData.interfaces[sc] || []).filter(i => i.ifname !== "lo").forEach(i => addMonitorTarget(sc, i.ifname));
    document.getElementById("tplSelect").value = "";
    fetchCounters();
  });

  document.getElementById("clearCardsBtn").addEventListener("click", () => {
    monitored = [];
    saveMonitored();
    document.getElementById("tplSelect").value = "";
    fetchCounters();
  });

  // ==================== 场景模板（仅填充配置，完全可改） ====================
  function applyTemplate(tplId, notify = true) {
    if (!tplId) return;
    if (tplId === "lab_a_multi" || tplId === "lab_a_single") {
      monitored = [
        { scope: "netns:sw", ifname: "PortChannel0001" },
        { scope: "netns:sw", ifname: "sw-eth0" },
        { scope: "netns:sw", ifname: "sw-eth1" },
        { scope: "netns:peer", ifname: "pc0" },
        { scope: "netns:peer", ifname: "peer-eth0" },
        { scope: "netns:peer", ifname: "peer-eth1" }
      ];
      saveMonitored();
      if ([...tfTxScope.options].some(o => o.value === "netns:sw")) tfTxScope.value = "netns:sw";
      if ([...tfSinkScope.options].some(o => o.value === "netns:peer")) tfSinkScope.value = "netns:peer";
      tfSrcIp.value = "10.0.0.1";
      tfDstIp.value = "10.0.0.2";
      tfDstPort.value = "10000";
      tfFlows.value = tplId === "lab_a_single" ? "1" : "32";
      tfPps.value = "200";
      tfSize.value = "128";
      logSourceSel.value = "wsl";
      searchInput.value = PRESET_PATTERNS.lag;
      syncPresetActiveState();
    } else if (tplId === "lab_b_vs") {
      const vsIfs = envData.interfaces["docker:vs"] || [];
      monitored = [];
      vsIfs.filter(i => /^(PortChannel|Ethernet0$|Ethernet4$|Ethernet8$)/.test(i.ifname))
           .forEach(i => monitored.push({ scope: "docker:vs", ifname: i.ifname }));
      if (!monitored.length) {
        monitored = [
          { scope: "docker:vs", ifname: "PortChannel0001" },
          { scope: "docker:vs", ifname: "Ethernet0" },
          { scope: "docker:vs", ifname: "Ethernet4" }
        ];
      }
      saveMonitored();
      logSourceSel.value = "docker:vs";
      searchInput.value = PRESET_PATTERNS.sonic;
      syncPresetActiveState();
    } else if (tplId === "host_only") {
      monitored = [];
      (envData.interfaces["host"] || []).filter(i => i.ifname !== "lo")
        .forEach(i => monitored.push({ scope: "host", ifname: i.ifname }));
      saveMonitored();
      tfTxScope.value = "host";
      tfSinkScope.value = "none";
      tfSrcIp.value = "";
    }
    fetchCounters();
    lastLogSig = "";
    fetchLogs(true);
  }

  document.getElementById("applyTplBtn").addEventListener("click", () => {
    applyTemplate(document.getElementById("tplSelect").value, true);
  });

  document.getElementById("initLabABtn").addEventListener("click", async (e) => {
    const btn = e.target;
    btn.disabled = true;
    btn.textContent = "构建中...";
    try {
      const resp = await fetch("/api/template/init", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ template: "lab_a" })
      });
      const data = await resp.json();
      if (!data.ok) alert("构建失败: " + (data.error || ""));
      await refreshEnvironment();
      document.getElementById("tplSelect").value = "lab_a_multi";
      applyTemplate("lab_a_multi");
    } catch (err) {
      alert("请求失败: " + err);
    } finally {
      btn.disabled = false;
      btn.textContent = "初始化实验A拓扑";
    }
  });

  // ==================== 实时读取计数与一键 Up/Down ====================
  async function fetchCounters() {
    if (!monitored.length) {
      cntGrid.innerHTML = `<div class="empty" style="grid-column:1/-1;background:#f8fafc;border-radius:8px;padding:18px;">尚未添加监控接口。请从上方「空间 / 接口」下拉菜单添加，或在右上角选择一个快速模板。</div>`;
      scaleHint.textContent = "";
      return;
    }
    const q = monitored.map(x => `${x.scope}/${x.ifname}`).join(",");
    try {
      const resp = await fetch("/api/counters?targets=" + encodeURIComponent(q));
      const data = await resp.json();
      if (!data.ok) return;

      updateTrafficBadge(data.traffic);

      const nowTs = data.ts;
      const computed = data.items.map(it => {
        const key = `${it.scope}/${it.ifname}`;
        const prev = prevCounters[key];
        let txPps = 0, rxPps = 0;
        if (it.exists && prev && prev.exists) {
          const dt = Math.max(nowTs - prev.ts, 0.2);
          txPps = Math.max(0, (it.tx - prev.tx) / dt);
          rxPps = Math.max(0, (it.rx - prev.rx) / dt);
        }
        if (it.exists) {
          prevCounters[key] = { tx: it.tx, rx: it.rx, ts: nowTs, exists: true };
        }
        return { ...it, txPps, rxPps, peak: Math.max(txPps, rxPps) };
      });

      // 动态自适应进度条满刻度
      const configuredPps = (data.traffic && data.traffic.running && data.traffic.config) ? data.traffic.config.pps : 0;
      const maxObserved = Math.max(10, configuredPps, ...computed.map(c => c.peak));
      scaleHint.textContent = `（1秒刷新 · 进度条满刻度自适应: ${Math.round(maxObserved)} pkt/s）`;

      cntGrid.innerHTML = computed.map(it => {
        if (!it.exists) {
          return `<div class="cnt-card missing">
            <div class="cnt-top">
              <span class="cnt-title">${escHtml(it.ifname)}</span>
              <button class="mini-del" onclick="window.__delCard('${escHtml(it.scope)}','${escHtml(it.ifname)}')" title="移除">×</button>
            </div>
            <div class="cnt-scope">${escHtml(it.scope)}</div>
            <div style="color:#c92a2a;margin-top:8px;">接口不存在或空间未启动</div>
          </div>`;
        }
        const pct = Math.min(100, Math.round((it.peak / maxObserved) * 100));
        const badge = it.carrier
          ? `<span class="badge-up">UP</span>`
          : `<span class="badge-down">${it.admin_up ? "NO-CARRIER" : "ADMIN-DOWN"}</span>`;
        const cardCls = it.carrier ? "cnt-card" : "cnt-card down";
        const toggleBtn = it.admin_up
          ? `<button class="mini-btn down-act" onclick="window.__setLink('${escHtml(it.scope)}','${escHtml(it.ifname)}','down')" title="执行 ip link set down">设为 Down</button>`
          : `<button class="mini-btn up-act" onclick="window.__setLink('${escHtml(it.scope)}','${escHtml(it.ifname)}','up')" title="执行 ip link set up">设为 Up</button>`;

        return `<div class="${cardCls}">
          <div class="cnt-top">
            <span class="cnt-title" title="${escHtml(it.scope)} / ${escHtml(it.ifname)}">${escHtml(it.ifname)}</span>
            <div style="display:flex;align-items:center;gap:4px;">
              ${badge}
              <button class="mini-del" onclick="window.__delCard('${escHtml(it.scope)}','${escHtml(it.ifname)}')" title="移除监控">×</button>
            </div>
          </div>
          <div class="cnt-scope">${escHtml(it.scope)}</div>
          <div class="cnt-pps">TX ${it.txPps.toFixed(0)}/s · RX ${it.rxPps.toFixed(0)}/s</div>
          <div class="cnt-bar-bg"><div class="cnt-bar-fill" style="width:${pct}%"></div></div>
          <div class="cnt-foot">
            <span class="cnt-sub">T:${it.tx} R:${it.rx} D:${it.drop}</span>
            ${toggleBtn}
          </div>
        </div>`;
      }).join("");
    } catch (_) {}
  }

  window.__delCard = (scope, ifname) => removeMonitorTarget(scope, ifname);
  window.__setLink = async (scope, ifname, state) => {
    try {
      const resp = await fetch("/api/link", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scope, ifname, state })
      });
      const data = await resp.json();
      if (!data.ok) alert("操作失败: " + (data.error || ""));
      setTimeout(() => { fetchCounters(); lastLogSig = ""; fetchLogs(true); }, 250);
    } catch (e) {
      alert("请求异常: " + e);
    }
  };

  // ==================== 发流器控制 ====================
  function updateTrafficBadge(tf) {
    if (tf && tf.running && tf.config) {
      const c = tf.config;
      tfStatusBadge.className = "tf-status running";
      tfStatusBadge.textContent = `运行中 (${tf.uptime_sec}s): ${c.tx_scope} -> ${c.dst_ip}:${c.dst_port} · ${c.flows}流 · ${c.pps} pkt/s`;
    } else {
      tfStatusBadge.className = "tf-status";
      tfStatusBadge.textContent = "未运行";
    }
  }

  document.getElementById("startTrafficBtn").addEventListener("click", async () => {
    const payload = {
      tx_scope: tfTxScope.value,
      sink_scope: tfSinkScope.value,
      src_ip: tfSrcIp.value.trim(),
      dst_ip: tfDstIp.value.trim(),
      dst_port: parseInt(tfDstPort.value || "10000", 10),
      flows: parseInt(tfFlows.value || "32", 10),
      pps: parseInt(tfPps.value || "200", 10),
      size: parseInt(tfSize.value || "128", 10)
    };
    try {
      const resp = await fetch("/api/traffic/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const data = await resp.json();
      if (!data.ok) alert("启动发流失败: " + (data.error || ""));
      else updateTrafficBadge(data);
      lastLogSig = "";
      fetchLogs(true);
    } catch (e) {
      alert("请求失败: " + e);
    }
  });

  document.getElementById("stopTrafficBtn").addEventListener("click", async () => {
    await fetch("/api/traffic/stop", { method: "POST" });
    fetchCounters();
    lastLogSig = "";
    fetchLogs(true);
  });

  // ==================== Syslog 渲染与高亮 ====================
  function escHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function highlight(text, pattern) {
    if (!pattern) return escHtml(text);
    const trimmed = pattern.replace(/^\|+|\|+$/g, "");
    if (!trimmed) return escHtml(text);
    let re;
    try { re = new RegExp(trimmed, "gi"); }
    catch (_) {
      try { re = new RegExp(trimmed.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi"); }
      catch (__) { return escHtml(text); }
    }
    let out = "", lastIdx = 0, m, guard = 0;
    while ((m = re.exec(text)) !== null && guard < 200) {
      guard++;
      if (m[0].length === 0) { re.lastIndex++; continue; }
      out += escHtml(text.slice(lastIdx, m.index));
      out += "<mark>" + escHtml(m[0]) + "</mark>";
      lastIdx = m.index + m[0].length;
    }
    out += escHtml(text.slice(lastIdx));
    return out;
  }

  function syncPresetActiveState() {
    const val = searchInput.value.trim();
    document.querySelectorAll("#presetGroup button").forEach(b => {
      b.classList.toggle("active", PRESET_PATTERNS[b.dataset.preset] === val);
    });
  }

  async function fetchLogs(forceScroll = false) {
    const q = searchInput.value.trim();
    const params = new URLSearchParams({
      source: logSourceSel.value,
      preset: "custom",
      q: q,
      hide_noise: document.getElementById("hideNoiseChk").checked ? "1" : "0",
      rotated: document.getElementById("rotatedChk").checked ? "1" : "0",
      limit: document.getElementById("limitSel").value,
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

      const markInfo = sinceTs ? ` (起点 ≥ ${sinceTs})` : "";
      summaryText.textContent = `匹配 ${data.matched} / ${data.scanned} 行${markInfo}`;

      const sig = data.returned + ":" + (data.items.length ? data.items[data.items.length - 1].raw : "") + ":" + q;
      if (sig === lastLogSig && !forceScroll) return;
      lastLogSig = sig;
      lastItems = data.items;

      if (!data.items.length) {
        logBody.innerHTML = `<tr><td colspan="3" class="empty">当前筛选无匹配日志</td></tr>`;
        return;
      }

      logBody.innerHTML = data.items.map(it => {
        const pidPart = it.pid ? `<span class="pid">[${escHtml(it.pid)}]</span>` : "";
        return `<tr class="lv-${it.level}">
          <td class="ts">${escHtml(it.ts)}</td>
          <td class="tag">${highlight(it.tag, q)}${pidPart}</td>
          <td class="msg">${highlight(it.msg, q)}</td>
        </tr>`;
      }).join("");

      if (document.getElementById("autoScrollChk").checked || forceScroll) {
        tableWrap.scrollTop = tableWrap.scrollHeight;
      }
    } catch (_) {
      statusPill.textContent = "服务未连接";
    }
  }

  document.getElementById("presetGroup").addEventListener("click", e => {
    const btn = e.target.closest("button[data-preset]");
    if (!btn) return;
    searchInput.value = PRESET_PATTERNS[btn.dataset.preset] ?? "";
    syncPresetActiveState();
    lastLogSig = "";
    fetchLogs(true);
  });

  document.getElementById("regexTipBar").addEventListener("click", e => {
    const codeEl = e.target.closest("code[data-sample]");
    if (!codeEl) return;
    searchInput.value = codeEl.dataset.sample;
    syncPresetActiveState();
    lastLogSig = "";
    fetchLogs(true);
  });

  document.getElementById("clearInputBtn").addEventListener("click", () => {
    searchInput.value = "";
    syncPresetActiveState();
    lastLogSig = "";
    fetchLogs(true);
  });

  [logSourceSel, document.getElementById("hideNoiseChk"), document.getElementById("rotatedChk"), document.getElementById("limitSel")].forEach(el => {
    el.addEventListener("change", () => { lastLogSig = ""; fetchLogs(true); });
  });

  let debounceTimer = null;
  searchInput.addEventListener("input", () => {
    syncPresetActiveState();
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => { lastLogSig = ""; fetchLogs(false); }, 220);
  });

  document.getElementById("markBtn").addEventListener("click", () => {
    const now = new Date();
    const pad = n => String(n).padStart(2, "0");
    sinceTs = `${now.getFullYear()}-${pad(now.getMonth()+1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    document.getElementById("resetMarkBtn").style.display = "inline-block";
    lastLogSig = "";
    fetchLogs(true);
  });

  document.getElementById("resetMarkBtn").addEventListener("click", () => {
    sinceTs = "";
    document.getElementById("resetMarkBtn").style.display = "none";
    lastLogSig = "";
    fetchLogs(true);
  });

  document.getElementById("liveBtn").addEventListener("click", (e) => {
    liveOn = !liveOn;
    e.target.classList.toggle("on", liveOn);
    e.target.textContent = liveOn ? "● 自动刷新" : "⏸ 已暂停";
  });

  document.getElementById("exportBtn").addEventListener("click", () => {
    const content = lastItems.map(i => i.raw).join("\n") + "\n";
    const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `workbench-syslog-${Date.now()}.log`;
    a.click();
  });

  // 启动加载
  loadMonitored();
  refreshEnvironment();
  fetchLogs(true);
  setInterval(() => { if (liveOn) fetchCounters(); }, 1000);
  setInterval(() => { if (liveOn) fetchLogs(false); }, 1500);
</script>
</body>
</html>
"""


class WorkbenchHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, data: dict, status: int = HTTPStatus.OK):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        if parsed.path in ("/", "/index.html"):
            body = INDEX_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif parsed.path == "/api/discover":
            self._send_json(discover_environment())
        elif parsed.path == "/api/counters":
            self._send_json(query_custom_counters(params))
        elif parsed.path == "/api/logs":
            self._send_json(query_logs(params))
        elif parsed.path == "/api/traffic/status":
            self._send_json({"ok": True, **TRAFFIC_MGR.status()})
        else:
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = self._read_json_body()
            if parsed.path == "/api/traffic/start":
                self._send_json(TRAFFIC_MGR.start(body))
            elif parsed.path == "/api/traffic/stop":
                self._send_json(TRAFFIC_MGR.stop())
            elif parsed.path == "/api/link":
                self._send_json(set_link_state(
                    str(body.get("scope", "")),
                    str(body.get("ifname", "")),
                    str(body.get("state", "")),
                ))
            elif parsed.path == "/api/template/init":
                self._send_json(run_template_init(str(body.get("template", ""))))
            else:
                self._send_json({"ok": False, "error": "未知接口"}, HTTPStatus.NOT_FOUND)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, HTTPStatus.BAD_REQUEST)


def main():
    parser = argparse.ArgumentParser(description="WSL & 容器 通用网络实验工作台")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址 (默认 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8765, help="监听端口 (默认 8765)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), WorkbenchHandler)
    print("============================================================")
    print(" WSL 通用网络实验工作台已启动！")
    print(f" 请在 Windows 浏览器打开: http://127.0.0.1:{args.port}")
    print("============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        TRAFFIC_MGR.stop()
        print("\n已停止。")


if __name__ == "__main__":
    main()
