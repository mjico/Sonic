#!/usr/bin/env python3
"""
Linux (WSL / netns / Docker) 实时拓扑自动发现与可视化网络搭建后端模块
仅依赖 Python3 标准库 + Linux iproute2 / teamd
"""

import json
import os
import random
import re
import shlex
import subprocess
import syslog

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9_.:-]+$")
SAFE_CIDR_RE = re.compile(r"^[0-9a-fA-F:.]+/[0-9]{1,3}$")
SAFE_IP_RE = re.compile(r"^[0-9a-fA-F:.]+$")


def _check_name(val: str, label: str = "名称") -> str:
    val = (val or "").strip()
    if not val or len(val) > 64 or not SAFE_NAME_RE.match(val):
        raise ValueError(f"非法的{label}: {val!r}")
    return val


def _check_cidr(val: str) -> str:
    val = (val or "").strip()
    if val == "default":
        return val
    if not val or not SAFE_CIDR_RE.match(val):
        raise ValueError(f"非法的地址/网段格式 (需形如 10.0.0.1/24): {val!r}")
    return val


def _check_ip(val: str) -> str:
    val = (val or "").strip()
    if not val or not SAFE_IP_RE.match(val):
        raise ValueError(f"非法的 IP 地址: {val!r}")
    return val


def emit_topo_log(msg: str):
    try:
        syslog.openlog(ident="TOPO_BUILD", facility=syslog.LOG_USER)
        syslog.syslog(syslog.LOG_NOTICE, msg)
        syslog.closelog()
    except Exception:
        pass


def scope_prefix(scope: str) -> list[str]:
    if scope == "host":
        return []
    if ":" not in scope:
        raise ValueError(f"非法空间标识: {scope}")
    kind, name = scope.split(":", 1)
    _check_name(name, "空间名")
    if kind == "netns":
        return ["ip", "netns", "exec", name]
    if kind == "docker":
        return ["docker", "exec", name]
    raise ValueError(f"不支持的空间类型: {kind}")


def format_cmd(cmd: list[str]) -> str:
    return " ".join(shlex.quote(c) for c in cmd)


def run_checked(cmd: list[str], log_list: list[str], timeout: float = 5.0, ignore_err: bool = False) -> str:
    log_list.append(format_cmd(cmd))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0 and not ignore_err:
        err = (proc.stderr or proc.stdout or "命令执行失败").strip()
        raise RuntimeError(f"{format_cmd(cmd)} -> {err}")
    return proc.stdout


def get_scope_net_inode(scope: str) -> str:
    try:
        if scope == "host":
            return os.readlink("/proc/1/ns/net")
        prefix = scope_prefix(scope)
        p = subprocess.run(prefix + ["readlink", "/proc/self/ns/net"], capture_output=True, text=True, timeout=2)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except Exception:
        pass
    return f"unknown:{scope}"


def get_docker_pid(cname: str) -> int:
    _check_name(cname, "容器名")
    p = subprocess.run(["docker", "inspect", "-f", "{{.State.Pid}}", cname], capture_output=True, text=True, timeout=3)
    if p.returncode != 0 or not p.stdout.strip().isdigit():
        raise RuntimeError(f"无法获取容器 {cname} 的 PID")
    pid = int(p.stdout.strip())
    if pid <= 0:
        raise RuntimeError(f"容器 {cname} 未处于运行态")
    return pid


# ==================== 实时拓扑图扫描与配对 ====================
def discover_topology() -> dict:
    raw_scopes: list[dict] = [{"id": "host", "name": "host", "type": "host"}]

    # 1. ip netns
    try:
        p = subprocess.run(["ip", "netns", "list"], capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                ns = line.split()[0].strip() if line.strip() else ""
                if ns and SAFE_NAME_RE.match(ns):
                    raw_scopes.append({"id": f"netns:{ns}", "name": ns, "type": "netns"})
    except Exception:
        pass

    # 2. 运行中的 docker 容器
    try:
        p = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                cn = line.strip()
                if cn and SAFE_NAME_RE.match(cn):
                    raw_scopes.append({"id": f"docker:{cn}", "name": cn, "type": "docker"})
    except Exception:
        pass

    # 3. 按 netns inode 合并共享同一网络栈的节点（如 host 网络容器 或 vs 共享 sw 网络栈）
    inode_to_node: dict[str, dict] = {}
    for sc in raw_scopes:
        inode = get_scope_net_inode(sc["id"])
        if inode in inode_to_node:
            inode_to_node[inode]["aliases"].append(sc["id"])
            continue
        inode_to_node[inode] = {
            "id": sc["id"],
            "name": sc["name"],
            "type": sc["type"],
            "inode": inode,
            "aliases": [],
            "ifaces": [],
            "routes": [],
            "nsid_map": {},
        }

    nodes = list(inode_to_node.values())
    name_to_node_id: dict[str, str] = {}
    for n in nodes:
        if n["type"] == "netns":
            name_to_node_id[n["name"]] = n["id"]

    # 4. 扫描每个唯一网络节点的 link、addr、route 与 netns list-id
    for n in nodes:
        prefix = scope_prefix(n["id"])
        # nsid 映射
        try:
            np = subprocess.run(prefix + ["ip", "-j", "netns", "list-id"], capture_output=True, text=True, timeout=2)
            if np.returncode == 0 and np.stdout.strip():
                for entry in json.loads(np.stdout):
                    if "nsid" in entry and "name" in entry:
                        n["nsid_map"][entry["nsid"]] = entry["name"]
        except Exception:
            pass

        # IPv4 地址表
        addr_map: dict[str, list[str]] = {}
        try:
            ap = subprocess.run(prefix + ["ip", "-j", "-4", "addr", "show"], capture_output=True, text=True, timeout=2.5)
            if ap.returncode == 0 and ap.stdout.strip():
                for item in json.loads(ap.stdout):
                    ifn = item.get("ifname", "")
                    addr_map[ifn] = [
                        f"{a['local']}/{a['prefixlen']}"
                        for a in item.get("addr_info", [])
                        if a.get("family") == "inet" and "local" in a
                    ]
        except Exception:
            pass

        # 详细链路信息 (-d -s -j 一次拿齐 linkinfo + master + 收发包统计！)
        try:
            lp = subprocess.run(prefix + ["ip", "-d", "-s", "-j", "link", "show"], capture_output=True, text=True, timeout=3)
            if lp.returncode == 0 and lp.stdout.strip():
                for item in json.loads(lp.stdout):
                    ifn = item.get("ifname", "")
                    if not ifn or ifn == "lo":
                        continue
                    flags = item.get("flags", [])
                    linfo = item.get("linkinfo") or {}
                    stats = item.get("stats64") or item.get("stats") or {}
                    tx_pkts = (stats.get("tx") or {}).get("packets", 0)
                    rx_pkts = (stats.get("rx") or {}).get("packets", 0)
                    kind = linfo.get("info_kind") or item.get("link_type") or "device"
                    slave_kind = linfo.get("info_slave_kind") or ""
                    n["ifaces"].append({
                        "ifname": ifn,
                        "ifindex": item.get("ifindex"),
                        "link_index": item.get("link_index"),
                        "link_netnsid": item.get("link_netnsid"),
                        "kind": kind,
                        "slave_kind": slave_kind,
                        "master": item.get("master") or "",
                        "mtu": item.get("mtu", 1500),
                        "mac": item.get("address", ""),
                        "admin_up": "UP" in flags,
                        "carrier": "LOWER_UP" in flags,
                        "operstate": item.get("operstate", "UNKNOWN"),
                        "ips": addr_map.get(ifn, []),
                        "tx": int(tx_pkts),
                        "rx": int(rx_pkts),
                    })
        except Exception:
            pass

        # IPv4 路由表（剔除 link-local / 广播）
        try:
            rp = subprocess.run(prefix + ["ip", "-j", "-4", "route", "show"], capture_output=True, text=True, timeout=2)
            if rp.returncode == 0 and rp.stdout.strip():
                for r in json.loads(rp.stdout):
                    dst = r.get("dst", "")
                    if r.get("protocol") == "kernel":
                        # 保留但标记为直连路由
                        rtype = "connected"
                    else:
                        rtype = "static"
                    n["routes"].append({
                        "dst": dst,
                        "gateway": r.get("gateway", ""),
                        "dev": r.get("dev", ""),
                        "type": rtype,
                    })
        except Exception:
            pass

    # 5. 自动配对 veth 连线
    node_by_id = {n["id"]: n for n in nodes}
    veth_pool: list[tuple[str, dict]] = []
    for n in nodes:
        for iface in n["ifaces"]:
            if iface["kind"] == "veth" and iface.get("link_index") is not None:
                veth_pool.append((n["id"], iface))

    paired_keys: set[tuple[str, str]] = set()
    links: list[dict] = []

    for node_a_id, if_a in veth_pool:
        key_a = (node_a_id, if_a["ifname"])
        if key_a in paired_keys:
            continue

        node_a = node_by_id[node_a_id]
        nsid = if_a.get("link_netnsid")
        matched_b: tuple[str, dict] | None = None

        if nsid is None:
            # 两端在同一个节点内
            for cand_if in node_a["ifaces"]:
                if cand_if["ifname"] != if_a["ifname"] and cand_if.get("ifindex") == if_a["link_index"]:
                    matched_b = (node_a_id, cand_if)
                    break
        else:
            # 优先通过 nsid_map 命名的目标 netns 精确查找
            target_ns_name = node_a["nsid_map"].get(nsid)
            target_node_id = name_to_node_id.get(target_ns_name) if target_ns_name else None
            if target_node_id and target_node_id in node_by_id:
                for cand_if in node_by_id[target_node_id]["ifaces"]:
                    if cand_if.get("ifindex") == if_a["link_index"] and cand_if.get("link_index") == if_a["ifindex"]:
                        matched_b = (target_node_id, cand_if)
                        break

            # 回退：跨未命名空间（如 host 或独立 docker 容器）双向 ifindex<->link_index 互指匹配
            if matched_b is None:
                for node_b_id, if_b in veth_pool:
                    if node_b_id == node_a_id or (node_b_id, if_b["ifname"]) in paired_keys:
                        continue
                    if if_b.get("ifindex") == if_a["link_index"] and if_b.get("link_index") == if_a["ifindex"]:
                        matched_b = (node_b_id, if_b)
                        break

        if matched_b:
            node_b_id, if_b = matched_b
            paired_keys.add(key_a)
            paired_keys.add((node_b_id, if_b["ifname"]))
            links.append({
                "id": f"{node_a_id}/{if_a['ifname']}--{node_b_id}/{if_b['ifname']}",
                "up": bool(if_a["carrier"] and if_b["carrier"]),
                "a": {
                    "node": node_a_id,
                    "ifname": if_a["ifname"],
                    "master": if_a["master"],
                    "admin_up": if_a["admin_up"],
                    "carrier": if_a["carrier"],
                    "ips": if_a["ips"],
                    "tx": if_a["tx"],
                    "rx": if_a["rx"],
                },
                "b": {
                    "node": node_b_id,
                    "ifname": if_b["ifname"],
                    "master": if_b["master"],
                    "admin_up": if_b["admin_up"],
                    "carrier": if_b["carrier"],
                    "ips": if_b["ips"],
                    "tx": if_b["tx"],
                    "rx": if_b["rx"],
                },
            })

    # 去掉内部辅助字段 nsid_map
    for n in nodes:
        n.pop("nsid_map", None)

    return {"ok": True, "nodes": nodes, "links": links}


# ==================== 在线网络搭建原子操作 ====================
def create_netns(name: str) -> dict:
    name = _check_name(name, "命名空间名")
    cmds: list[str] = []
    emit_topo_log(f">>> [搭建网络] 创建命名空间 netns:{name}")
    run_checked(["ip", "netns", "add", name], cmds)
    run_checked(["ip", "netns", "exec", name, "ip", "link", "set", "lo", "up"], cmds)
    return {"ok": True, "cmds": cmds}


def delete_netns(name: str) -> dict:
    name = _check_name(name, "命名空间名")
    cmds: list[str] = []
    emit_topo_log(f">>> [搭建网络] 删除命名空间 netns:{name}")
    # 先安全清理该 netns 内的残留进程（如 teamd）
    p = subprocess.run(["ip", "netns", "pids", name], capture_output=True, text=True, timeout=2)
    if p.returncode == 0 and p.stdout.strip():
        pids = [x.strip() for x in p.stdout.splitlines() if x.strip().isdigit()]
        if pids:
            run_checked(["kill"] + pids, cmds, ignore_err=True)
    run_checked(["ip", "netns", "del", name], cmds)
    return {"ok": True, "cmds": cmds}


def _move_iface_to_scope(tmp_if: str, target_scope: str, final_if: str, auto_up: bool, cmds: list[str]):
    if target_scope == "host":
        if tmp_if != final_if:
            run_checked(["ip", "link", "set", "dev", tmp_if, "name", final_if], cmds)
        run_checked(["ip", "link", "set", "dev", final_if, "up" if auto_up else "down"], cmds)
        return

    kind, name = target_scope.split(":", 1)
    if kind == "netns":
        run_checked(["ip", "link", "set", "dev", tmp_if, "netns", name], cmds)
        prefix = ["ip", "netns", "exec", name]
    elif kind == "docker":
        pid = get_docker_pid(name)
        run_checked(["ip", "link", "set", "dev", tmp_if, "netns", str(pid)], cmds)
        prefix = ["docker", "exec", name]
    else:
        raise ValueError(f"不支持的目标空间: {target_scope}")

    if tmp_if != final_if:
        run_checked(prefix + ["ip", "link", "set", "dev", tmp_if, "name", final_if], cmds)
    run_checked(prefix + ["ip", "link", "set", "dev", final_if, "up" if auto_up else "down"], cmds)


def create_veth_link(scope_a: str, if_a: str, scope_b: str, if_b: str, auto_up: bool = True) -> dict:
    scope_prefix(scope_a)
    scope_prefix(scope_b)
    if_a = _check_name(if_a, "接口 A 名称")
    if_b = _check_name(if_b, "接口 B 名称")
    if scope_a == scope_b and if_a == if_b:
        raise ValueError("同一空间内两端接口名不能相同")

    rnd = random.randint(1000, 9999)
    tmp_a = f"vta{rnd}"
    tmp_b = f"vtb{rnd}"
    cmds: list[str] = []
    emit_topo_log(f">>> [搭建网络] 创建 veth 连线 {scope_a}/{if_a} <-> {scope_b}/{if_b}")

    run_checked(["ip", "link", "add", tmp_a, "type", "veth", "peer", "name", tmp_b], cmds)
    try:
        _move_iface_to_scope(tmp_a, scope_a, if_a, auto_up, cmds)
        _move_iface_to_scope(tmp_b, scope_b, if_b, auto_up, cmds)
    except Exception:
        # 失败回滚清理临时网口
        subprocess.run(["ip", "link", "del", tmp_a], capture_output=True)
        subprocess.run(["ip", "link", "del", tmp_b], capture_output=True)
        raise

    return {"ok": True, "cmds": cmds}


def delete_interface(scope: str, ifname: str) -> dict:
    prefix = scope_prefix(scope)
    ifname = _check_name(ifname, "接口名")
    if ifname == "lo":
        raise ValueError("不能删除回环口 lo")
    cmds: list[str] = []
    emit_topo_log(f">>> [搭建网络] 删除接口 {scope}/{ifname}")
    # 若是 teamd 管理的聚合口，先优雅终止对应 teamd 进程
    subprocess.run(prefix + ["teamd", "-k", "-t", ifname], capture_output=True, timeout=2)
    run_checked(prefix + ["ip", "link", "del", "dev", ifname], cmds)
    return {"ok": True, "cmds": cmds}


def config_ip(scope: str, ifname: str, action: str, cidr: str = "") -> dict:
    prefix = scope_prefix(scope)
    ifname = _check_name(ifname, "接口名")
    cmds: list[str] = []

    if action == "flush":
        emit_topo_log(f">>> [IP配置] 清空地址 {scope}/{ifname}")
        run_checked(prefix + ["ip", "-4", "addr", "flush", "dev", ifname], cmds)
        return {"ok": True, "cmds": cmds}

    cidr = _check_cidr(cidr)
    if action == "replace":
        emit_topo_log(f">>> [IP配置] 设置地址 {scope}/{ifname} = {cidr}")
        run_checked(prefix + ["ip", "addr", "replace", cidr, "dev", ifname], cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds, ignore_err=True)
    elif action == "add":
        emit_topo_log(f">>> [IP配置] 添加地址 {scope}/{ifname} += {cidr}")
        run_checked(prefix + ["ip", "addr", "add", cidr, "dev", ifname], cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds, ignore_err=True)
    elif action == "del":
        emit_topo_log(f">>> [IP配置] 删除地址 {scope}/{ifname} -= {cidr}")
        run_checked(prefix + ["ip", "addr", "del", cidr, "dev", ifname], cmds)
    else:
        raise ValueError(f"不支持的 IP 操作: {action}")
    return {"ok": True, "cmds": cmds}


def config_route(scope: str, action: str, dst: str, via: str = "", dev: str = "") -> dict:
    prefix = scope_prefix(scope)
    dst = _check_cidr(dst)
    cmds: list[str] = []
    if action == "replace":
        cmd = prefix + ["ip", "route", "replace", dst]
        if via.strip():
            cmd += ["via", _check_ip(via)]
        if dev.strip():
            cmd += ["dev", _check_name(dev, "出接口")]
        emit_topo_log(f">>> [路由配置] {scope}: {dst} via {via or '-'} dev {dev or '-'}")
        run_checked(cmd, cmds)
    elif action == "del":
        emit_topo_log(f">>> [路由配置] 删除路由 {scope}: {dst}")
        run_checked(prefix + ["ip", "route", "del", dst], cmds)
    else:
        raise ValueError(f"不支持的路由操作: {action}")
    return {"ok": True, "cmds": cmds}


def create_lag_bond(
    scope: str,
    lag_name: str,
    members: list[str],
    lacp_key: int = 1001,
    fast_rate: bool = True,
    active: bool = True,
    min_ports: int = 1,
    cidr: str = "",
) -> dict:
    if scope.startswith("docker:vs"):
        raise ValueError("docker:vs 内运行着 SONiC teammgrd，请在容器内用 config portchannel 命令配置，避免冲突")

    prefix = scope_prefix(scope)
    lag_name = _check_name(lag_name, "LAG 接口名")
    clean_members = [_check_name(m, "成员接口") for m in members if m.strip()]
    cmds: list[str] = []
    emit_topo_log(f">>> [组装LAG] {scope}/{lag_name} 成员={clean_members} key={lacp_key}")

    # 清理同名旧实例
    subprocess.run(prefix + ["teamd", "-k", "-t", lag_name], capture_output=True, timeout=2)
    subprocess.run(prefix + ["ip", "link", "del", "dev", lag_name], capture_output=True, timeout=2)

    # 1. 成员口必须先 down 才能加入内核 team
    for m in clean_members:
        run_checked(prefix + ["ip", "link", "set", "dev", m, "down"], cmds)

    # 2. 启动 teamd (-g 开启调试日志，配齐 L2+L3+L4 哈希)
    team_cfg = json.dumps({
        "device": lag_name,
        "runner": {
            "name": "lacp",
            "active": bool(active),
            "fast_rate": bool(fast_rate),
            "min_ports": max(1, int(min_ports)),
            "tx_hash": ["eth", "ipv4", "udp", "tcp"],
        },
    })
    run_checked(prefix + ["teamd", "-g", "-d", "-t", lag_name, "-c", team_cfg], cmds)

    # 3. 聚合主口必须先 UP 才会发 LACPDU
    run_checked(prefix + ["ip", "link", "set", "dev", lag_name, "up"], cmds)

    # 4. 逐个写入 lacp_key + ethtool watch 并添加成员
    p_cfg = json.dumps({"lacp_key": int(lacp_key), "link_watch": {"name": "ethtool"}})
    for m in clean_members:
        run_checked(prefix + ["teamdctl", lag_name, "port", "config", "update", m, p_cfg], cmds)
        run_checked(prefix + ["teamdctl", lag_name, "port", "add", m], cmds)

    # 5. 可选配置 IPv4 CIDR
    if cidr.strip():
        run_checked(prefix + ["ip", "addr", "replace", _check_cidr(cidr), "dev", lag_name], cmds)

    return {"ok": True, "cmds": cmds}


def create_linux_bridge(scope: str, br_name: str, members: list[str], cidr: str = "") -> dict:
    prefix = scope_prefix(scope)
    br_name = _check_name(br_name, "网桥名")
    clean_members = [_check_name(m, "桥接成员口") for m in members if m.strip()]
    cmds: list[str] = []
    emit_topo_log(f">>> [创建网桥] {scope}/{br_name} 成员={clean_members}")

    run_checked(prefix + ["ip", "link", "add", "name", br_name, "type", "bridge"], cmds, ignore_err=True)
    run_checked(prefix + ["ip", "link", "set", "dev", br_name, "up"], cmds)
    for m in clean_members:
        run_checked(prefix + ["ip", "link", "set", "dev", m, "master", br_name], cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", m, "up"], cmds)
    if cidr.strip():
        run_checked(prefix + ["ip", "addr", "replace", _check_cidr(cidr), "dev", br_name], cmds)
    return {"ok": True, "cmds": cmds}


def run_ping_test(scope: str, target_ip: str, count: int = 3, src_ip: str = "") -> dict:
    prefix = scope_prefix(scope)
    target_ip = _check_ip(target_ip)
    count = max(1, min(int(count), 10))
    cmd = prefix + ["ping", "-c", str(count), "-W", "1", "-i", "0.2"]
    if src_ip.strip():
        cmd += ["-I", _check_ip(src_ip)]
    cmd.append(target_ip)

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
    return {
        "ok": True,
        "reachable": proc.returncode == 0,
        "cmd": format_cmd(cmd),
        "output": (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip(),
    }


def export_topology_script() -> str:
    """将当前实时扫描到的 netns / bridge / team LAG / veth / IP / 静态路由导出为可重放的 .sh 脚本"""
    topo = discover_topology()
    lines = [
        "#!/bin/bash",
        "# 由 WSL 网络实验工作台自动导出的拓扑重建脚本",
        "set -euo pipefail",
        "",
        "killall teamd 2>/dev/null || true",
        "echo '>>> 1. 创建网络命名空间...'",
    ]
    for n in topo["nodes"]:
        if n["type"] == "netns":
            ns = shlex.quote(n["name"])
            lines.append(f"ip netns del {ns} 2>/dev/null || true")
            lines.append(f"ip netns add {ns}")
            lines.append(f"ip netns exec {ns} ip link set lo up")

    lines.append("\necho '>>> 2. 创建 veth 虚拟网线连线...'")
    for lk in topo["links"]:
        a, b = lk["a"], lk["b"]
        if a["node"].startswith("docker:") or b["node"].startswith("docker:"):
            lines.append(f"# 跳过容器动态连线: {a['node']}/{a['ifname']} <-> {b['node']}/{b['ifname']}")
            continue
        ia, ib = shlex.quote(a["ifname"]), shlex.quote(b["ifname"])
        lines.append(f"ip link add {ia} type veth peer name {ib}")
        if a["node"].startswith("netns:"):
            nsa = shlex.quote(a["node"].split(":", 1)[1])
            lines.append(f"ip link set {ia} netns {nsa}")
        if b["node"].startswith("netns:"):
            nsb = shlex.quote(b["node"].split(":", 1)[1])
            lines.append(f"ip link set {ib} netns {nsb}")

    host_veth_ifaces = set()
    for lk in topo["links"]:
        if lk["a"]["node"] == "host":
            host_veth_ifaces.add(lk["a"]["ifname"])
        if lk["b"]["node"] == "host":
            host_veth_ifaces.add(lk["b"]["ifname"])

    lines.append("\necho '>>> 3. 配置网桥 / LACP 聚合口 / 接口状态与 IP 地址...'")
    for n in topo["nodes"]:
        if n["type"] == "docker":
            continue
        if n["type"] == "host":
            # 保护 WSL 本机 eth0/docker0，仅导出与实验 veth 相关的本机接口
            target_ifaces = [i for i in n["ifaces"] if i["ifname"] in host_veth_ifaces]
        else:
            target_ifaces = n["ifaces"]
        pfx = f"ip netns exec {shlex.quote(n['name'])} " if n["type"] == "netns" else ""

        # 先建 bridge 和 team
        for iface in target_ifaces:
            ifn = shlex.quote(iface["ifname"])
            if iface["kind"] == "bridge":
                lines.append(f"{pfx}ip link add name {ifn} type bridge")
                lines.append(f"{pfx}ip link set dev {ifn} up")
            elif iface["kind"] == "team":
                members = [m["ifname"] for m in target_ifaces if m.get("master") == iface["ifname"]]
                for m in members:
                    lines.append(f"{pfx}ip link set dev {shlex.quote(m)} down")
                cfg = json.dumps({
                    "device": iface["ifname"],
                    "runner": {"name": "lacp", "active": True, "fast_rate": True, "min_ports": 1, "tx_hash": ["eth", "ipv4", "udp", "tcp"]},
                })
                lines.append(f"{pfx}teamd -g -d -t {ifn} -c {shlex.quote(cfg)}")
                lines.append(f"{pfx}ip link set dev {ifn} up")
                pcfg = '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
                for m in members:
                    mq = shlex.quote(m)
                    lines.append(f"{pfx}teamdctl {ifn} port config update {mq} {shlex.quote(pcfg)}")
                    lines.append(f"{pfx}teamdctl {ifn} port add {mq}")

        # 桥接成员挂载 + 普通接口 UP + IP 地址
        for iface in target_ifaces:
            ifn = shlex.quote(iface["ifname"])
            if iface.get("master") and iface.get("slave_kind") == "bridge":
                lines.append(f"{pfx}ip link set dev {ifn} master {shlex.quote(iface['master'])}")
            if iface["admin_up"] and iface.get("slave_kind") != "team":
                lines.append(f"{pfx}ip link set dev {ifn} up")
            for cidr in iface.get("ips", []):
                lines.append(f"{pfx}ip addr replace {shlex.quote(cidr)} dev {ifn}")

        # 静态路由
        for r in n.get("routes", []):
            if r["type"] == "static":
                rcmd = f"{pfx}ip route replace {shlex.quote(r['dst'])}"
                if r.get("gateway"):
                    rcmd += f" via {shlex.quote(r['gateway'])}"
                if r.get("dev"):
                    rcmd += f" dev {shlex.quote(r['dev'])}"
                lines.append(rcmd)

    lines.append("\necho '[OK] 拓扑恢复完成！'")
    return "\n".join(lines) + "\n"
