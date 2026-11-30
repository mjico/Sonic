#!/usr/bin/env python3
"""
Linux (WSL / netns / Docker) 实时拓扑自动发现与可视化网络搭建后端模块
仅依赖 Python3 标准库 + Linux iproute2 / teamd
"""

import ipaddress
import json
import os
import random
import re
import shlex
import subprocess
import sys
import syslog
import time

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
import lab_config
import cmd_logger

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9_.:-]+$")
_UBUNTU_FAN_MAP_BUG_RE = re.compile(r"fan-map\s*(?:[0-9./:]+\s*)*(?=[,}])")


def loads_ip_json(raw: str):
    """兼容 Ubuntu 24.04 iproute2 在 ip -d -j link show (vxlan) 中输出非法裸词 `fan-map ` 导致 JSON 解析失败的问题"""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return json.loads(_UBUNTU_FAN_MAP_BUG_RE.sub("", raw))
SAFE_CIDR_RE = re.compile(r"^[0-9a-fA-F:.]+/[0-9]{1,3}$")
SAFE_IP_RE = re.compile(r"^[0-9a-fA-F:.]+$")


class DependencyError(ValueError):
    """当删除或修改网络对象遇到上下游依赖关系时抛出，向前端返回详细依赖列表"""

    def __init__(self, message: str, deps: list[str] | None = None, can_force: bool = True):
        super().__init__(message)
        self.deps = deps or []
        self.can_force = can_force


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


def _pid_alive(pid_file: str) -> bool:
    if not os.path.exists(pid_file):
        return False
    try:
        pid = int(open(pid_file, "r", encoding="utf-8").read().strip())
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _frr_daemons_state(ns_name: str) -> dict[str, bool]:
    base = f"/var/run/frr/{ns_name}"
    return {
        "zebra": _pid_alive(f"{base}/zebra.pid"),
        "ospfd": _pid_alive(f"{base}/ospfd.pid"),
        "bgpd": _pid_alive(f"{base}/bgpd.pid"),
    }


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


def run_checked(
    cmd: list[str],
    log_list: list[str],
    timeout: float = 5.0,
    ignore_err: bool = False,
    category: str = "TOPO",
) -> str:
    log_list.append(format_cmd(cmd))
    proc = cmd_logger.run_logged(cmd, category=category, timeout=timeout)
    if proc.returncode != 0 and not ignore_err:
        err = (proc.stderr or proc.stdout or "命令执行失败").strip()
        raise RuntimeError(f"{format_cmd(cmd)} -> {err}")
    return proc.stdout


def _run_poll(cmd: list[str], timeout: float = 2.5) -> subprocess.CompletedProcess:
    return cmd_logger.run_logged(cmd, category="POLL", timeout=timeout, is_poll=True)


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
            "frr": _frr_daemons_state(sc["name"]) if sc["type"] == "netns" else {"zebra": False, "ospfd": False, "bgpd": False},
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
                for entry in loads_ip_json(np.stdout):
                    if "nsid" in entry and "name" in entry:
                        n["nsid_map"][entry["nsid"]] = entry["name"]
        except Exception:
            pass

        # IPv4 地址表
        addr_map: dict[str, list[str]] = {}
        try:
            ap = subprocess.run(prefix + ["ip", "-j", "-4", "addr", "show"], capture_output=True, text=True, timeout=2.5)
            if ap.returncode == 0 and ap.stdout.strip():
                for item in loads_ip_json(ap.stdout):
                    ifn = item.get("ifname", "")
                    addr_map[ifn] = [
                        f"{a['local']}/{a['prefixlen']}"
                        for a in item.get("addr_info", [])
                        if a.get("family") == "inet" and "local" in a
                    ]
        except Exception:
            pass

        # Bridge 端口 VLAN 映射表 (bridge -j vlan show)
        br_vlan_map: dict[str, list[dict]] = {}
        try:
            bvp = subprocess.run(prefix + ["bridge", "-j", "vlan", "show"], capture_output=True, text=True, timeout=2)
            if bvp.returncode == 0 and bvp.stdout.strip():
                for bitem in loads_ip_json(bvp.stdout):
                    bif = bitem.get("ifname", "")
                    if bif and "vlans" in bitem:
                        br_vlan_map[bif] = bitem["vlans"]
        except Exception:
            pass

        # 详细链路信息 (-d -s -j 一次拿齐 linkinfo + master + 收发包统计！)
        try:
            lp = subprocess.run(prefix + ["ip", "-d", "-s", "-j", "link", "show"], capture_output=True, text=True, timeout=3)
            if lp.returncode == 0 and lp.stdout.strip():
                raw_links = loads_ip_json(lp.stdout)
                # 记录哪些网桥开启了 vlan_filtering
                vlan_aware_bridges = set()
                for item in raw_links:
                    li = item.get("linkinfo") or {}
                    if li.get("info_kind") == "bridge":
                        idata = li.get("info_data") or {}
                        if idata.get("vlan_filtering") == 1:
                            vlan_aware_bridges.add(item.get("ifname", ""))

                for item in raw_links:
                    ifn = item.get("ifname", "")
                    if not ifn:
                        continue
                    if ifn == "lo":
                        lo_extra_ips = [ip for ip in addr_map.get("lo", []) if not ip.startswith("127.")]
                        if not lo_extra_ips:
                            continue
                    flags = item.get("flags", [])
                    linfo = item.get("linkinfo") or {}
                    ldata = linfo.get("info_data") or {}
                    stats = item.get("stats64") or item.get("stats") or {}
                    tx_pkts = (stats.get("tx") or {}).get("packets", 0)
                    rx_pkts = (stats.get("rx") or {}).get("packets", 0)
                    kind = "loopback" if ifn == "lo" else (linfo.get("info_kind") or item.get("link_type") or "device")
                    slave_kind = linfo.get("info_slave_kind") or ""
                    master_if = item.get("master") or ""
                    parent_link = item.get("link") if kind in ("vlan", "macvlan", "ipvlan") else ""
                    vlan_id = ldata.get("id") if kind in ("vlan", "vxlan") else None
                    vrf_table = ldata.get("table") if kind == "vrf" else None
                    vlan_filtering = (ldata.get("vlan_filtering") == 1) if kind == "bridge" else False

                    # 生成可读的二层/隧道/VRF摘要标签
                    bvlans = br_vlan_map.get(ifn, [])
                    vlan_summary = ""
                    if kind == "loopback":
                        vlan_summary = "Router-ID"
                    elif kind == "vxlan" and vlan_id is not None:
                        vlan_summary = f"VXLAN VNI {vlan_id}"
                    elif kind == "vrf" and vrf_table is not None:
                        vlan_summary = f"VRF T{vrf_table}"
                    elif kind == "vlan" and vlan_id is not None:
                        vlan_summary = f"802.1Q V{vlan_id}"
                    elif kind == "bridge" and vlan_filtering:
                        vlan_summary = "VLAN-SW"
                    elif master_if and master_if in vlan_aware_bridges and bvlans:
                        untagged_pvid = [
                            v["vlan"] for v in bvlans
                            if "PVID" in v.get("flags", []) and "Egress Untagged" in v.get("flags", [])
                        ]
                        tagged = [
                            v["vlan"] for v in bvlans
                            if "Egress Untagged" not in v.get("flags", [])
                        ]
                        if len(bvlans) == 1 and untagged_pvid:
                            vlan_summary = f"Access V{untagged_pvid[0]}"
                        else:
                            all_v = ",".join(str(v["vlan"]) for v in bvlans[:4])
                            if len(bvlans) > 4:
                                all_v += ".."
                            if tagged and not untagged_pvid:
                                vlan_summary = f"Trunk V{all_v}"
                            else:
                                vlan_summary = f"Hyb V{all_v}"

                    iface_ips = [ip for ip in addr_map.get(ifn, []) if not (ifn == "lo" and ip.startswith("127."))]
                    vx_fdb_dsts: list[str] = []
                    if kind == "vxlan" and not ldata.get("remote"):
                        try:
                            fp = subprocess.run(
                                prefix + ["bridge", "-j", "fdb", "show", "dev", ifn],
                                capture_output=True, text=True, timeout=1.5,
                            )
                            if fp.returncode == 0 and fp.stdout.strip():
                                for fe in loads_ip_json(fp.stdout):
                                    if fe.get("mac") == "00:00:00:00:00:00" and fe.get("dst"):
                                        vx_fdb_dsts.append(fe["dst"])
                        except Exception:
                            pass
                    n["ifaces"].append({
                        "ifname": ifn,
                        "ifindex": item.get("ifindex"),
                        "link_index": item.get("link_index"),
                        "link_netnsid": item.get("link_netnsid"),
                        "kind": kind,
                        "slave_kind": slave_kind,
                        "master": master_if,
                        "parent_link": parent_link or "",
                        "vlan_id": vlan_id,
                        "vrf_table": vrf_table,
                        "vxlan_remote": ldata.get("remote", "") if kind == "vxlan" else "",
                        "vxlan_local": ldata.get("local", "") if kind == "vxlan" else "",
                        "vxlan_fdb_dsts": vx_fdb_dsts,
                        "vlan_filtering": vlan_filtering,
                        "bridge_vlans": bvlans,
                        "vlan_summary": vlan_summary,
                        "mtu": item.get("mtu", 1500),
                        "mac": item.get("address", ""),
                        "admin_up": "UP" in flags,
                        "carrier": ("LOWER_UP" in flags) or (ifn == "lo" and "UP" in flags) or (kind in ("dummy", "vrf", "vxlan") and "UP" in flags),
                        "operstate": item.get("operstate", "UNKNOWN"),
                        "ips": iface_ips,
                        "tx": int(tx_pkts),
                        "rx": int(rx_pkts),
                    })
        except Exception:
            pass

        # IPv4 路由表（支持 connected / static / ospf / bgp 以及 ECMP nexthops 多路径解析）
        try:
            rp = subprocess.run(prefix + ["ip", "-j", "-4", "route", "show"], capture_output=True, text=True, timeout=2)
            if rp.returncode == 0 and rp.stdout.strip():
                for r in json.loads(rp.stdout):
                    dst = r.get("dst", "")
                    proto = (r.get("protocol") or "").lower()
                    if proto == "kernel":
                        rtype = "connected"
                    elif proto in ("bgp", "ospf", "isis", "rip", "zebra"):
                        rtype = proto
                    else:
                        rtype = "static"

                    nhs = []
                    for nh in r.get("nexthops") or []:
                        nhs.append({
                            "gateway": nh.get("gateway", ""),
                            "dev": nh.get("dev", ""),
                            "weight": nh.get("weight", 1),
                        })
                    n["routes"].append({
                        "dst": dst,
                        "gateway": r.get("gateway", ""),
                        "dev": r.get("dev", ""),
                        "metric": r.get("metric"),
                        "nexthops": nhs,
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


def rename_netns(old_name: str, new_name: str) -> dict:
    old_name = _check_name(old_name, "原命名空间名")
    new_name = _check_name(new_name, "新命名空间名")
    if old_name == new_name:
        return {"ok": True, "cmds": []}
    if not os.path.exists(f"/var/run/netns/{old_name}"):
        raise ValueError(f"原命名空间不存在: netns:{old_name}")
    if os.path.exists(f"/var/run/netns/{new_name}"):
        raise ValueError(f"目标名称已被占用: netns:{new_name}")

    # 检查是否存在绑定了旧空间名路径的运行态守护进程 (FRR / teamd)
    deps: list[str] = []
    frr_st = _frr_daemons_state(old_name)
    running_frr = [k for k, v in frr_st.items() if v]
    if running_frr:
        deps.append(f"正在运行 FRR 动态路由守护进程 ({', '.join(running_frr)})，其配置文件与控制 socket 绑定在 /var/run/frr/{old_name}")

    topo = discover_topology()
    node = next((n for n in topo["nodes"] if n["id"] == f"netns:{old_name}"), None)
    if node:
        lags = [i["ifname"] for i in node["ifaces"] if i["kind"] == "team"]
        if lags:
            deps.append(f"存在运行中的 LACP 聚合口 ({', '.join(lags)})，teamd 进程驻留于该命名空间")

    if deps:
        raise DependencyError(
            f"无法重命名 netns:{old_name} ➔ netns:{new_name}，存在以下活跃依赖：\n• " + "\n• ".join(deps) + "\n请先停止对应 FRR 引擎或移除 LAG 聚合口后再重命名。",
            deps=deps,
            can_force=False,
        )

    cmds: list[str] = []
    emit_topo_log(f">>> [修改节点] 无损重命名 netns:{old_name} -> netns:{new_name}")
    run_checked(["touch", f"/var/run/netns/{new_name}"], cmds)
    try:
        run_checked(["mount", "--bind", f"/var/run/netns/{old_name}", f"/var/run/netns/{new_name}"], cmds)
        run_checked(["ip", "netns", "del", old_name], cmds)
    except Exception:
        subprocess.run(["rm", "-f", f"/var/run/netns/{new_name}"], capture_output=True)
        raise
    return {"ok": True, "cmds": cmds}


def delete_netns(name: str, force: bool = False) -> dict:
    name = _check_name(name, "命名空间名")
    target_id = f"netns:{name}"

    if not force:
        topo = discover_topology()
        deps: list[str] = []
        for lk in topo["links"]:
            if lk["a"]["node"] == target_id and lk["b"]["node"] != target_id:
                deps.append(f"跨节点连线依赖：{lk['a']['ifname']} ⟷ {lk['b']['node']}/{lk['b']['ifname']}（删除本节点将连带销毁对端接口）")
            elif lk["b"]["node"] == target_id and lk["a"]["node"] != target_id:
                deps.append(f"跨节点连线依赖：{lk['b']['ifname']} ⟷ {lk['a']['node']}/{lk['a']['ifname']}（删除本节点将连带销毁对端接口）")
        node = next((n for n in topo["nodes"] if n["id"] == target_id), None)
        if node:
            lags = [i["ifname"] for i in node["ifaces"] if i["kind"] == "team"]
            if lags:
                deps.append(f"包含运行中的 LACP 聚合口：{', '.join(lags)}")
            brs = [i["ifname"] for i in node["ifaces"] if i["kind"] == "bridge"]
            if brs:
                deps.append(f"包含二层交换网桥：{', '.join(brs)}")
        frr_st = _frr_daemons_state(name)
        running_frr = [k for k, v in frr_st.items() if v]
        if running_frr:
            deps.append(f"正在运行 FRR 动态路由协议进程：{', '.join(running_frr)}")

        if deps:
            raise DependencyError(
                f"节点 {target_id} 存在 {len(deps)} 项关联依赖，已拦截直接删除：\n• " + "\n• ".join(deps),
                deps=deps,
                can_force=True,
            )

    cmds: list[str] = []
    emit_topo_log(f">>> [搭建网络] 删除命名空间 netns:{name} (force={force})")
    p = subprocess.run(["ip", "netns", "pids", name], capture_output=True, text=True, timeout=2)
    if p.returncode == 0 and p.stdout.strip():
        pids = [x.strip() for x in p.stdout.splitlines() if x.strip().isdigit()]
        if pids:
            run_checked(["kill"] + pids, cmds, ignore_err=True)
    run_checked(["ip", "netns", "del", name], cmds)
    subprocess.run(["rm", "-rf", f"/var/run/frr/{name}", f"/etc/frr/{name}"], capture_output=True)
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


def _collect_iface_deps(topo: dict, scope: str, ifname: str) -> list[str]:
    deps: list[str] = []
    node = next((n for n in topo["nodes"] if n["id"] == scope), None)
    if not node:
        return deps
    target = next((i for i in node["ifaces"] if i["ifname"] == ifname), None)
    if not target:
        return deps

    if target.get("master"):
        deps.append(f"{scope}/{ifname} 当前归属于上层主接口 {target['master']} ({target.get('slave_kind') or 'master'})")

    sub_users = [i["ifname"] for i in node["ifaces"] if i.get("parent_link") == ifname]
    if sub_users:
        deps.append(f"{scope}/{ifname} 下挂载着子接口：{', '.join(sub_users)}")

    member_users = [i["ifname"] for i in node["ifaces"] if i.get("master") == ifname]
    if member_users:
        deps.append(f"{scope}/{ifname} 当前绑定了下属成员口：{', '.join(member_users)}")

    rt_users = []
    for r in node.get("routes", []):
        if r.get("type") == "static":
            if r.get("dev") == ifname or any(nh.get("dev") == ifname for nh in (r.get("nexthops") or [])):
                rt_users.append(r["dst"])
    if rt_users:
        deps.append(f"{scope}/{ifname} 被静态路由引用为出接口：{', '.join(rt_users)}")

    return deps


def update_interface(
    scope: str,
    ifname: str,
    new_name: str = "",
    mtu: int = 0,
    admin_state: str = "",
    peer_scope: str = "",
    peer_ifname: str = "",
    peer_new_name: str = "",
) -> dict:
    """支持在线修改单端或 veth 两端接口的名称、MTU 与 UP/DOWN 状态（含上层依赖检测）"""
    scope_prefix(scope)
    ifname = _check_name(ifname, "原接口名")
    target_new = _check_name(new_name, "新接口名") if (new_name or "").strip() else ifname

    topo = discover_topology()
    deps: list[str] = []
    if target_new != ifname:
        if ifname == "lo":
            raise DependencyError("不能重命名系统回环口 lo", deps=["lo 为内核保留回环接口"], can_force=False)
        deps.extend(_collect_iface_deps(topo, scope, ifname))

    p_target_new = ""
    if peer_scope and peer_ifname:
        scope_prefix(peer_scope)
        peer_ifname = _check_name(peer_ifname, "对端原接口名")
        p_target_new = _check_name(peer_new_name, "对端新接口名") if (peer_new_name or "").strip() else peer_ifname
        if p_target_new != peer_ifname:
            deps.extend(_collect_iface_deps(topo, peer_scope, peer_ifname))

    if deps:
        raise DependencyError(
            "无法重命名接口，检测到上下游依赖冲突：\n• " + "\n• ".join(deps) + "\n请先从聚合口/网桥解绑或删除关联子接口后再改名。",
            deps=deps,
            can_force=False,
        )

    cmds: list[str] = []

    def _apply_one(sc: str, old_if: str, new_if: str, m_val: int, st_val: str):
        pfx = scope_prefix(sc)
        node = next((n for n in topo["nodes"] if n["id"] == sc), None)
        cur = next((i for i in (node["ifaces"] if node else []) if i["ifname"] == old_if), None)
        was_up = bool(cur and cur.get("admin_up"))
        final_if = old_if
        if new_if and new_if != old_if:
            if was_up:
                run_checked(pfx + ["ip", "link", "set", "dev", old_if, "down"], cmds)
            run_checked(pfx + ["ip", "link", "set", "dev", old_if, "name", new_if], cmds)
            final_if = new_if
            if was_up and st_val != "down":
                run_checked(pfx + ["ip", "link", "set", "dev", final_if, "up"], cmds)
        if m_val and int(m_val) > 0:
            m_int = int(m_val)
            if not (576 <= m_int <= 9216):
                raise ValueError("MTU 必须在 576~9216 之间")
            run_checked(pfx + ["ip", "link", "set", "dev", final_if, "mtu", str(m_int)], cmds)
        if st_val in ("up", "down"):
            run_checked(pfx + ["ip", "link", "set", "dev", final_if, st_val], cmds)

    emit_topo_log(f">>> [修改接口] {scope}/{ifname} -> {target_new} (mtu={mtu or '-'}, state={admin_state or '-'})")
    _apply_one(scope, ifname, target_new, mtu, admin_state)
    if peer_scope and peer_ifname:
        _apply_one(peer_scope, peer_ifname, p_target_new, mtu, admin_state)

    return {"ok": True, "cmds": cmds or ["# 未发生属性变更"]}


def delete_interface(scope: str, ifname: str, force: bool = False) -> dict:
    prefix = scope_prefix(scope)
    ifname = _check_name(ifname, "接口名")
    if ifname == "lo":
        raise DependencyError("不能删除系统回环口 lo", deps=["lo 为内核必需的回环接口"], can_force=False)
    if scope == "host" and lab_config.is_protected_host_iface(ifname):
        raise DependencyError(f"保护拦截：禁止删除宿主机核心网卡 host/{ifname}", deps=[f"host/{ifname} 位于受保护宿主机接口列表 (PROTECTED_HOST_IFACES / 默认路由口)"], can_force=False)

    topo = discover_topology()
    if not force:
        deps = _collect_iface_deps(topo, scope, ifname)
        # 若是 veth 连线，同时检查对端接口是否被对端节点的 LAG / Bridge / 子接口依赖！
        for lk in topo["links"]:
            if lk["a"]["node"] == scope and lk["a"]["ifname"] == ifname:
                peer_deps = _collect_iface_deps(topo, lk["b"]["node"], lk["b"]["ifname"])
                for pd in peer_deps:
                    deps.append(f"对端连线依赖：{pd}（删除 veth 一端将同时销毁对端 {lk['b']['node']}/{lk['b']['ifname']}）")
            elif lk["b"]["node"] == scope and lk["b"]["ifname"] == ifname:
                peer_deps = _collect_iface_deps(topo, lk["a"]["node"], lk["a"]["ifname"])
                for pd in peer_deps:
                    deps.append(f"对端连线依赖：{pd}（删除 veth 一端将同时销毁对端 {lk['a']['node']}/{lk['a']['ifname']}）")

        if deps:
            raise DependencyError(
                f"删除接口 {scope}/{ifname} 被拦截，检测到 {len(deps)} 项依赖关系：\n• " + "\n• ".join(deps),
                deps=deps,
                can_force=True,
            )

    cmds: list[str] = []
    emit_topo_log(f">>> [搭建网络] 删除接口 {scope}/{ifname} (force={force})")

    # force=True 时优雅解除关联的子接口与 teamd 进程
    node = next((n for n in topo["nodes"] if n["id"] == scope), None)
    if node:
        for sub in [i["ifname"] for i in node["ifaces"] if i.get("parent_link") == ifname]:
            run_checked(prefix + ["ip", "link", "del", "dev", sub], cmds, ignore_err=True)
        cur = next((i for i in node["ifaces"] if i["ifname"] == ifname), None)
        if cur and cur.get("slave_kind") == "team" and cur.get("master"):
            run_checked(prefix + ["teamdctl", cur["master"], "port", "remove", ifname], cmds, ignore_err=True)

    subprocess.run(prefix + ["teamd", "-k", "-t", ifname], capture_output=True, timeout=2)
    run_checked(prefix + ["ip", "link", "del", "dev", ifname], cmds)
    return {"ok": True, "cmds": cmds}


def _check_ip_removal_deps(
    scope: str,
    ifname: str,
    target_cidrs: list[str],
    replacement_cidr: str = "",
) -> list[str]:
    deps: list[str] = []
    if scope == "host" and lab_config.is_protected_host_iface(ifname):
        deps.append(f"host/{ifname} 为受保护宿主机主网卡，清空其 IP 会导致宿主机断网")
        return deps

    topo = discover_topology()
    node = next((n for n in topo["nodes"] if n["id"] == scope), None)
    if not node:
        return deps

    new_net = None
    new_ip_str = ""
    if replacement_cidr:
        try:
            new_iface = ipaddress.ip_interface(replacement_cidr)
            new_net = new_iface.network
            new_ip_str = str(new_iface.ip)
        except Exception:
            pass

    nets = []
    ips_only = set()
    for c in target_cidrs:
        try:
            iface_obj = ipaddress.ip_interface(c)
            nets.append((c, iface_obj.network))
            ips_only.add(str(iface_obj.ip))
        except Exception:
            pass

    # 1. 检查静态路由 / ECMP 路由的下一跳网关是否落在该直连子网内（若新地址仍覆盖同子网则平滑保留）
    for r in node.get("routes", []):
        if r.get("type") != "static":
            continue
        gws = [r["gateway"]] if r.get("gateway") else []
        gws.extend(nh["gateway"] for nh in (r.get("nexthops") or []) if nh.get("gateway"))
        for gw in gws:
            try:
                gw_ip = ipaddress.ip_address(gw)
                if new_net is not None and gw_ip in new_net:
                    continue
                for cidr_str, net_obj in nets:
                    if gw_ip in net_obj:
                        deps.append(f"静态/ECMP路由 {r['dst']} 的下一跳 via {gw} 依赖接口 {ifname} 的直连子网 {cidr_str}")
            except Exception:
                pass

    # 2. 检查 VXLAN 隧道是否使用该地址作为本端 VTEP 源地址 (local_ip)
    for it in node.get("ifaces", []):
        if it.get("kind") == "vxlan" and it.get("vxlan_local") in ips_only and it.get("vxlan_local") != new_ip_str:
            deps.append(f"VXLAN 隧道接口 {it['ifname']} (VNI {it.get('vlan_id')}) 依赖本端源地址 local {it['vxlan_local']}")

    return deps


def config_ip(
    scope: str,
    ifname: str,
    action: str,
    cidr: str = "",
    old_cidr: str = "",
    force: bool = False,
) -> dict:
    prefix = scope_prefix(scope)
    ifname = _check_name(ifname, "接口名")
    cmds: list[str] = []

    if action == "flush":
        if not force:
            topo = discover_topology()
            node = next((n for n in topo["nodes"] if n["id"] == scope), None)
            cur = next((i for i in (node["ifaces"] if node else []) if i["ifname"] == ifname), None)
            cur_ips = cur.get("ips", []) if cur else []
            deps = _check_ip_removal_deps(scope, ifname, cur_ips)
            if deps:
                raise DependencyError(
                    f"清空 {scope}/{ifname} 的 IP 被拦截，存在以下依赖：\n• " + "\n• ".join(deps),
                    deps=deps,
                    can_force=(not (scope == "host" and lab_config.is_protected_host_iface(ifname))),
                )
        emit_topo_log(f">>> [IP配置] 清空地址 {scope}/{ifname}")
        run_checked(prefix + ["ip", "-4", "addr", "flush", "dev", ifname], cmds)
        if ifname == "lo":
            run_checked(prefix + ["ip", "addr", "replace", "127.0.0.1/8", "dev", "lo"], cmds, ignore_err=True)
        return {"ok": True, "cmds": cmds}

    if action == "del":
        cidr = _check_cidr(cidr)
        if not force:
            deps = _check_ip_removal_deps(scope, ifname, [cidr])
            if deps:
                raise DependencyError(
                    f"删除地址 {scope}/{ifname} ({cidr}) 被拦截，存在以下依赖：\n• " + "\n• ".join(deps),
                    deps=deps,
                    can_force=(not (scope == "host" and lab_config.is_protected_host_iface(ifname))),
                )
        emit_topo_log(f">>> [IP配置] 删除地址 {scope}/{ifname} -= {cidr}")
        run_checked(prefix + ["ip", "addr", "del", cidr, "dev", ifname], cmds)
        return {"ok": True, "cmds": cmds}

    cidr = _check_cidr(cidr)
    if action == "update" and (old_cidr or "").strip():
        old_c = _check_cidr(old_cidr)
        if old_c != cidr and not force:
            deps = _check_ip_removal_deps(scope, ifname, [old_c], replacement_cidr=cidr)
            if deps:
                raise DependencyError(
                    f"修改原地址 {old_c} ➔ {cidr} 时检测到路由/隧道依赖：\n• " + "\n• ".join(deps),
                    deps=deps,
                    can_force=True,
                )
        emit_topo_log(f">>> [IP配置] 修改地址 {scope}/{ifname}: {old_c} -> {cidr}")
        # 开启 promote_secondaries 并先添加新地址再删旧地址，避免内核默认删除整个同子网次地址与静态路由
        run_checked(prefix + ["sysctl", "-qw", f"net.ipv4.conf.{ifname}.promote_secondaries=1"], [], ignore_err=True)
        run_checked(prefix + ["ip", "addr", "replace", cidr, "dev", ifname], cmds)
        if old_c != cidr:
            run_checked(prefix + ["ip", "addr", "del", old_c, "dev", ifname], cmds, ignore_err=True)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds, ignore_err=True)
        return {"ok": True, "cmds": cmds}

    if action == "replace":
        emit_topo_log(f">>> [IP配置] 设置地址 {scope}/{ifname} = {cidr}")
        if ifname == "lo":
            run_checked(prefix + ["ip", "-4", "addr", "flush", "dev", "lo"], cmds, ignore_err=True)
            run_checked(prefix + ["ip", "addr", "replace", "127.0.0.1/8", "dev", "lo"], cmds, ignore_err=True)
        else:
            run_checked(prefix + ["ip", "-4", "addr", "flush", "dev", ifname], cmds, ignore_err=True)
        run_checked(prefix + ["ip", "addr", "replace", cidr, "dev", ifname], cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds, ignore_err=True)
    elif action == "add":
        emit_topo_log(f">>> [IP配置] 添加地址 {scope}/{ifname} += {cidr}")
        run_checked(prefix + ["ip", "addr", "add", cidr, "dev", ifname], cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds, ignore_err=True)
    else:
        raise ValueError(f"不支持的 IP 操作: {action}")
    return {"ok": True, "cmds": cmds}


def config_route(
    scope: str,
    action: str,
    dst: str,
    via: str = "",
    dev: str = "",
    table: str = "",
    nexthops: list[dict] | None = None,
    route_type: str = "static",
    old_dst: str = "",
    force: bool = False,
) -> dict:
    prefix = scope_prefix(scope)
    dst = _check_cidr(dst)
    cmds: list[str] = []
    tbl_args: list[str] = []
    if (table or "").strip():
        tval = _check_name(str(table).strip(), "路由表号/名")
        tbl_args = ["table", tval]

    if action == "del":
        if route_type == "connected":
            raise DependencyError(
                f"无法直接删除直连路由 {dst}：该路由由内核根据接口 {dev or ''} 上的 IPv4 地址自动生成 (proto kernel)。如需移除，请删除或修改对应网口的 IP 地址。",
                deps=[f"内核直连路由依赖接口 {dev or '(对应网口)'} 的 IP 地址配置"],
                can_force=False,
            )
        if route_type in ("bgp", "ospf", "isis", "rip") and not force:
            raise DependencyError(
                f"路由 {dst} 由动态路由协议 {route_type.upper()} (FRR) 自动学习维护。直接从内核删除后，路由守护进程仍可能重新下发；建议前往「6. OSPF/BGP 动态路由」调整邻居或宣告。",
                deps=[f"受控于 {scope} 的 FRR {route_type} 协议进程"],
                can_force=True,
            )
        emit_topo_log(f">>> [路由配置] 删除路由 {scope}: {dst}")
        run_checked(prefix + ["ip", "route", "del", dst] + tbl_args, cmds)
        return {"ok": True, "cmds": cmds}

    if action in ("replace", "update"):
        if action == "update" and (old_dst or "").strip():
            od = _check_cidr(old_dst)
            if od != dst:
                run_checked(prefix + ["ip", "route", "del", od] + tbl_args, cmds, ignore_err=True)

        cmd = prefix + ["ip", "route", "replace", dst] + tbl_args
        if nexthops and len(nexthops) >= 1:
            for nh in nexthops:
                nh_via = (nh.get("via") or "").strip()
                nh_dev = (nh.get("dev") or "").strip()
                nh_w = max(1, min(int(nh.get("weight") or 1), 256))
                if not nh_via and not nh_dev:
                    continue
                cmd.append("nexthop")
                if nh_via:
                    cmd += ["via", _check_ip(nh_via)]
                if nh_dev:
                    cmd += ["dev", _check_name(nh_dev, "出接口")]
                cmd += ["weight", str(nh_w)]
            emit_topo_log(f">>> [ECMP路由] {scope}: {dst} ({len(nexthops)} 条等价下一跳)")
            run_checked(prefix + ["sysctl", "-w", "net.ipv4.ip_forward=1"], cmds, ignore_err=True)
            run_checked(prefix + ["sysctl", "-w", "net.ipv4.fib_multipath_hash_policy=1"], cmds, ignore_err=True)
        else:
            if via.strip():
                cmd += ["via", _check_ip(via)]
            if dev.strip():
                cmd += ["dev", _check_name(dev, "出接口")]
            emit_topo_log(f">>> [路由配置] {scope}: {dst} via {via or '-'} dev {dev or '-'}")

        try:
            run_checked(cmd, cmds)
        except RuntimeError as e:
            err_s = str(e)
            if "Nexthop has invalid gateway" in err_s or "Network is unreachable" in err_s:
                raise DependencyError(
                    f"路由下发失败（下一跳网关不可达依赖错误）：\n当前节点 {scope} 没有任何处于 UP 状态的直连网口能到达你填写的下一跳网关 IP！请先检查对应网口是否已配好同网段 IP 并处于 UP 状态。\n\n底层命令报错：{err_s}",
                    deps=["下一跳网关必须位于本节点某个已启用 (UP) 接口的直连子网内"],
                    can_force=False,
                ) from e
            raise
    else:
        raise ValueError(f"不支持的路由操作: {action}")
    return {"ok": True, "cmds": cmds}


def _check_member_master_conflicts(scope: str, target_agg_name: str, members: list[str]) -> None:
    topo = discover_topology()
    node = next((n for n in topo["nodes"] if n["id"] == scope), None)
    if not node:
        return
    conflicts: list[str] = []
    for m in members:
        it = next((i for i in node["ifaces"] if i["ifname"] == m), None)
        if it and it.get("master") and it["master"] != target_agg_name:
            conflicts.append(f"成员口 {scope}/{m} 当前已归属于 {it['master']} ({it.get('slave_kind') or 'master'})")
    if conflicts:
        raise DependencyError(
            "成员口归属冲突（依赖错误）：\n• " + "\n• ".join(conflicts) + "\n一个接口不能同时加入两个聚合口/网桥，请先将它从原主接口中移除。",
            deps=conflicts,
            can_force=False,
        )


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
    _check_member_master_conflicts(scope, lag_name, clean_members)
    cmds: list[str] = []
    emit_topo_log(f">>> [组装LAG] {scope}/{lag_name} 成员={clean_members} key={lacp_key}")

    # 检查是否其它 netns 已占用了同名 /var/run/teamd/<lag_name>.pid
    pid_file = f"/var/run/teamd/{lag_name}.pid"
    if not scope.startswith("docker:") and os.path.exists(pid_file):
        # 检查当前空间自己是否有此接口；若无但 pid_file 活着，说明别的 netns 在用同名 teamd
        chk = subprocess.run(prefix + ["ip", "link", "show", "dev", lag_name], capture_output=True)
        if chk.returncode != 0:
            try:
                old_pid = int(open(pid_file).read().strip())
                os.kill(old_pid, 0)
                raise ValueError(
                    f"名称 {lag_name} 已被其它命名空间的 teamd 占用（共享 /var/run/teamd/）。请加节点前缀以区分，例如 sw1-po1 / sw2-po1"
                )
            except (ProcessLookupError, ValueError) as e:
                if isinstance(e, ValueError) and "已被其它" in str(e):
                    raise
                try:
                    os.remove(pid_file)
                except OSError:
                    pass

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
            "tx_hash": ["eth", "vlan", "ipv4", "udp", "tcp"],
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


def create_linux_bridge(scope: str, br_name: str, members: list[str], cidr: str = "", vlan_filtering: bool = False) -> dict:
    prefix = scope_prefix(scope)
    br_name = _check_name(br_name, "网桥名")
    clean_members = [_check_name(m, "桥接成员口") for m in members if m.strip()]
    _check_member_master_conflicts(scope, br_name, clean_members)
    cmds: list[str] = []
    emit_topo_log(f">>> [创建网桥] {scope}/{br_name} vlan_filtering={vlan_filtering} 成员={clean_members}")

    subprocess.run(["modprobe", "bridge"], capture_output=True)
    add_cmd = prefix + ["ip", "link", "add", "name", br_name, "type", "bridge"]
    if vlan_filtering:
        add_cmd += ["vlan_filtering", "1"]
    run_checked(add_cmd, cmds, ignore_err=True)
    if vlan_filtering:
        run_checked(prefix + ["ip", "link", "set", "dev", br_name, "type", "bridge", "vlan_filtering", "1"], cmds)
    run_checked(prefix + ["ip", "link", "set", "dev", br_name, "up"], cmds)
    for m in clean_members:
        run_checked(prefix + ["ip", "link", "set", "dev", m, "master", br_name], cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", m, "up"], cmds)
    if cidr.strip():
        run_checked(prefix + ["ip", "addr", "replace", _check_cidr(cidr), "dev", br_name], cmds)
    return {"ok": True, "cmds": cmds}


def update_agg_interface(
    scope: str,
    kind: str,
    agg_name: str,
    members: list[str],
    lacp_key: int = 1001,
    cidr: str = "",
) -> dict:
    """无损修改已存在的 LACP LAG 或 Linux Bridge 的成员口集合与 IPv4 地址"""
    prefix = scope_prefix(scope)
    agg_name = _check_name(agg_name, "聚合口/网桥名")
    clean_members = [_check_name(m, "成员口") for m in members if m.strip()]
    _check_member_master_conflicts(scope, agg_name, clean_members)

    topo = discover_topology()
    node = next((n for n in topo["nodes"] if n["id"] == scope), None)
    if not node:
        raise ValueError(f"未找到节点 {scope}")
    target = next((i for i in node["ifaces"] if i["ifname"] == agg_name), None)
    if not target:
        raise ValueError(f"节点 {scope} 中不存在接口 {agg_name}")

    old_members = {i["ifname"] for i in node["ifaces"] if i.get("master") == agg_name}
    new_members = set(clean_members)
    to_remove = sorted(old_members - new_members)
    to_add = [m for m in clean_members if m not in old_members]

    cmds: list[str] = []
    emit_topo_log(f">>> [修改{kind.upper()}] {scope}/{agg_name} 移除={to_remove} 新增={to_add} cidr={cidr or '(清空/不变)'}")

    if kind == "lag" or target["kind"] == "team":
        for m in to_remove:
            run_checked(prefix + ["teamdctl", agg_name, "port", "remove", m], cmds)
        p_cfg = json.dumps({"lacp_key": int(lacp_key), "link_watch": {"name": "ethtool"}})
        for m in to_add:
            run_checked(prefix + ["ip", "link", "set", "dev", m, "down"], cmds)
            run_checked(prefix + ["teamdctl", agg_name, "port", "config", "update", m, p_cfg], cmds)
            run_checked(prefix + ["teamdctl", agg_name, "port", "add", m], cmds)
    elif kind == "bridge" or target["kind"] == "bridge":
        for m in to_remove:
            run_checked(prefix + ["ip", "link", "set", "dev", m, "nomaster"], cmds)
        for m in to_add:
            run_checked(prefix + ["ip", "link", "set", "dev", m, "master", agg_name], cmds)
            run_checked(prefix + ["ip", "link", "set", "dev", m, "up"], cmds)
    else:
        raise ValueError(f"接口 {agg_name} 类型为 {target['kind']}，不支持按 LAG/网桥修改")

    old_ips = target.get("ips") or []
    if cidr.strip():
        new_c = _check_cidr(cidr)
        if old_ips != [new_c]:
            run_checked(prefix + ["ip", "-4", "addr", "flush", "dev", agg_name], cmds, ignore_err=True)
            run_checked(prefix + ["ip", "addr", "replace", new_c, "dev", agg_name], cmds)
    elif old_ips:
        deps = _check_ip_removal_deps(scope, agg_name, old_ips)
        if deps:
            raise DependencyError(
                f"清空 {scope}/{agg_name} 的原 IP 时检测到依赖：\n• " + "\n• ".join(deps),
                deps=deps,
                can_force=False,
            )
        run_checked(prefix + ["ip", "-4", "addr", "flush", "dev", agg_name], cmds)

    return {"ok": True, "cmds": cmds or ["# 成员口与 IP 未发生变化"]}


def _parse_vlan_list(vlans_str: str) -> list[int]:
    vids: list[int] = []
    for part in re.split(r"[,\s]+", (vlans_str or "").strip()):
        if not part:
            continue
        if "-" in part:
            a_s, b_s = part.split("-", 1)
            a, b = int(a_s), int(b_s)
            if not (1 <= a <= b <= 4094) or (b - a > 128):
                raise ValueError(f"VLAN 范围不合法或过大 (1~4094): {part}")
            vids.extend(range(a, b + 1))
        else:
            v = int(part)
            if not (1 <= v <= 4094):
                raise ValueError(f"VLAN ID 必须在 1~4094 之间: {v}")
            vids.append(v)
    return sorted(set(vids))


def config_bridge_vlan_port(
    scope: str,
    br_name: str,
    ifname: str,
    mode: str,
    access_vid: int = 10,
    trunk_vlans: str = "10,20",
    native_vid: int = 0,
) -> dict:
    prefix = scope_prefix(scope)
    br_name = _check_name(br_name, "网桥名")
    ifname = _check_name(ifname, "端口名")
    cmds: list[str] = []

    subprocess.run(["modprobe", "bridge"], capture_output=True)
    # 确保网桥存在且开启 vlan_filtering=1
    run_checked(prefix + ["ip", "link", "add", "name", br_name, "type", "bridge", "vlan_filtering", "1"], cmds, ignore_err=True)
    run_checked(prefix + ["ip", "link", "set", "dev", br_name, "type", "bridge", "vlan_filtering", "1"], cmds)
    run_checked(prefix + ["ip", "link", "set", "dev", br_name, "up"], cmds)

    # 将端口加入网桥并开启
    run_checked(prefix + ["ip", "link", "set", "dev", ifname, "master", br_name], cmds)
    run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds)

    # 清空该口旧 VLAN 配置
    bvp = subprocess.run(prefix + ["bridge", "-j", "vlan", "show", "dev", ifname], capture_output=True, text=True, timeout=2)
    if bvp.returncode == 0 and bvp.stdout.strip():
        for entry in json.loads(bvp.stdout):
            for v in entry.get("vlans", []):
                old_vid = v.get("vlan")
                if old_vid:
                    run_checked(prefix + ["bridge", "vlan", "del", "vid", str(old_vid), "dev", ifname], cmds, ignore_err=True)

    if mode == "access":
        if not (1 <= int(access_vid) <= 4094):
            raise ValueError("Access VLAN ID 必须在 1~4094 之间")
        emit_topo_log(f">>> [二层VLAN] {scope}/{ifname} 设为 {br_name} Access 口 (PVID={access_vid})")
        run_checked(
            prefix + ["bridge", "vlan", "add", "vid", str(int(access_vid)), "dev", ifname, "pvid", "untagged"],
            cmds,
        )
    elif mode == "trunk":
        vids = _parse_vlan_list(trunk_vlans)
        if not vids:
            raise ValueError("请填写 Trunk 允许通过的 VLAN 列表，如 10,20")
        emit_topo_log(f">>> [二层VLAN] {scope}/{ifname} 设为 {br_name} Trunk 口 (VLANs={vids})")
        for v in vids:
            extra = ["pvid", "untagged"] if (native_vid and int(native_vid) == v) else []
            run_checked(prefix + ["bridge", "vlan", "add", "vid", str(v), "dev", ifname] + extra, cmds)
        if native_vid and int(native_vid) not in vids and (1 <= int(native_vid) <= 4094):
            run_checked(
                prefix + ["bridge", "vlan", "add", "vid", str(int(native_vid)), "dev", ifname, "pvid", "untagged"],
                cmds,
            )
    else:
        raise ValueError(f"不支持的二层端口模式: {mode}")

    return {"ok": True, "cmds": cmds}


def create_vlan_subinterface(scope: str, parent_if: str, vlan_id: int, subif_name: str = "", cidr: str = "") -> dict:
    prefix = scope_prefix(scope)
    parent_if = _check_name(parent_if, "父接口名")
    vid = int(vlan_id)
    if not (1 <= vid <= 4094):
        raise ValueError("VLAN ID 必须在 1~4094 之间")
    sub_name = _check_name(subif_name.strip() or f"{parent_if}.{vid}", "VLAN 子接口名")
    cmds: list[str] = []

    subprocess.run(["modprobe", "8021q"], capture_output=True)
    emit_topo_log(f">>> [802.1Q子接口] 创建 {scope}/{sub_name} (parent={parent_if}, vid={vid})")

    # 检查父接口是否是网桥；若是网桥创建 SVI 网关口，需在网桥 self 上放行该 VLAN
    lp = subprocess.run(prefix + ["ip", "-d", "-j", "link", "show", "dev", parent_if], capture_output=True, text=True, timeout=2)
    if lp.returncode == 0 and lp.stdout.strip():
        info = loads_ip_json(lp.stdout)
        if info and (info[0].get("linkinfo") or {}).get("info_kind") == "bridge":
            run_checked(prefix + ["bridge", "vlan", "add", "vid", str(vid), "dev", parent_if, "self"], cmds, ignore_err=True)

    run_checked(prefix + ["ip", "link", "set", "dev", parent_if, "up"], cmds, ignore_err=True)
    run_checked(
        prefix + ["ip", "link", "add", "link", parent_if, "name", sub_name, "type", "vlan", "id", str(vid)],
        cmds,
    )
    run_checked(prefix + ["ip", "link", "set", "dev", sub_name, "up"], cmds)
    if cidr.strip():
        run_checked(prefix + ["ip", "addr", "replace", _check_cidr(cidr), "dev", sub_name], cmds)

    return {"ok": True, "cmds": cmds}


def query_l2_tables(scope: str) -> dict:
    prefix = scope_prefix(scope)
    vlans = []
    fdb = []

    try:
        vp = subprocess.run(prefix + ["bridge", "-j", "vlan", "show"], capture_output=True, text=True, timeout=2.5)
        if vp.returncode == 0 and vp.stdout.strip():
            vlans = json.loads(vp.stdout)
    except Exception:
        pass

    try:
        fp = subprocess.run(prefix + ["bridge", "-j", "fdb", "show"], capture_output=True, text=True, timeout=2.5)
        if fp.returncode == 0 and fp.stdout.strip():
            for entry in json.loads(fp.stdout):
                state = entry.get("state", "")
                mac = entry.get("mac", "")
                # 过滤掉内核自带的本地接口硬件地址(permanent)和 IPv6 多播 33:33:*，突出展示交换机动态学到的二层转发表
                if state == "permanent" or mac.startswith("33:33:") or mac.startswith("01:00:5e:") or mac == "01:80:c2:00:00:00":
                    continue
                fdb.append({
                    "mac": mac,
                    "ifname": entry.get("ifname", ""),
                    "master": entry.get("master", ""),
                    "vlan": entry.get("vlan"),
                    "state": state or "dynamic",
                })
    except Exception:
        pass

    return {"ok": True, "scope": scope, "vlans": vlans, "fdb": fdb}


def run_ping_test(scope: str, target_ip: str, count: int = 3, src_ip: str = "") -> dict:
    prefix = scope_prefix(scope)
    target_ip = _check_ip(target_ip)
    count = max(1, min(int(count), 10))
    cmd = prefix + ["ping", "-c", str(count), "-W", "1", "-i", "0.2"]
    if src_ip.strip():
        cmd += ["-I", _check_ip(src_ip)]
    cmd.append(target_ip)

    proc = cmd_logger.run_logged(cmd, category="PING", timeout=8)
    return {
        "ok": True,
        "reachable": proc.returncode == 0,
        "cmd": format_cmd(cmd),
        "output": (proc.stdout + ("\n" + proc.stderr if proc.stderr else "")).strip(),
    }


def run_console_cmd(scope: str, raw_cmd: str, timeout: float = 15.0) -> dict:
    """在指定节点空间 (host / netns:<n> / docker:<c>) 执行自定义控制台命令并完整记录输出到日志"""
    prefix = scope_prefix(scope)
    cmd_clean = (raw_cmd or "").strip()
    if not cmd_clean:
        raise ValueError("请输入要执行的控制台命令")
    timeout_clamped = max(1.0, min(float(timeout or 15.0), 60.0))

    full_cmd = prefix + ["bash", "-c", cmd_clean] if prefix else ["bash", "-c", cmd_clean]
    display_cmd = f"{format_cmd(prefix)} {cmd_clean}".strip() if prefix else cmd_clean
    emit_topo_log(f">>> [控制台执行] ({scope}) $ {cmd_clean}")

    child_env = os.environ.copy()
    child_env["_WB_CMD_LOGGED"] = "1"
    t0 = time.perf_counter()
    proc = subprocess.run(full_cmd, capture_output=True, text=True, timeout=timeout_clamped, env=child_env)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    cmd_logger.log_command(
        cmd=display_cmd,
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        duration_ms=elapsed_ms,
        category=f"CONSOLE:{scope}",
    )
    combined = (proc.stdout or "") + (("\n[STDERR]\n" + proc.stderr) if proc.stderr else "")
    return {
        "ok": True,
        "scope": scope,
        "rc": proc.returncode,
        "duration_ms": round(elapsed_ms, 1),
        "cmd": display_cmd,
        "output": combined.strip() or "(执行完毕，无控制台输出)",
    }


# ==================== 高阶 ip 命令工具箱 (ARP / 隧道 / VRF / 策略路由 / 转发开关) ====================
SAFE_MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")


def _check_mac(val: str) -> str:
    val = (val or "").strip().lower()
    if not SAFE_MAC_RE.match(val):
        raise ValueError(f"非法的 MAC 地址 (需形如 02:11:22:33:44:55): {val!r}")
    return val


def query_ip_adv(scope: str) -> dict:
    """查询指定节点的内核转发开关、ARP 邻居表 (ip neigh)、策略路由表 (ip rule)"""
    prefix = scope_prefix(scope)
    sysctls = {"ip_forward": 0, "ecmp_l4_hash": 0}
    neighs = []
    rules = []

    try:
        sp = subprocess.run(
            prefix + ["sysctl", "-n", "net.ipv4.ip_forward", "net.ipv4.fib_multipath_hash_policy"],
            capture_output=True, text=True, timeout=2,
        )
        if sp.returncode == 0:
            vals = [x.strip() for x in sp.stdout.splitlines() if x.strip()]
            if len(vals) >= 1 and vals[0].isdigit():
                sysctls["ip_forward"] = int(vals[0])
            if len(vals) >= 2 and vals[1].isdigit():
                sysctls["ecmp_l4_hash"] = int(vals[1])
    except Exception:
        pass

    try:
        np = subprocess.run(prefix + ["ip", "-j", "-4", "neigh", "show"], capture_output=True, text=True, timeout=2)
        if np.returncode == 0 and np.stdout.strip():
            for item in json.loads(np.stdout):
                st = item.get("state") or []
                state_str = st[0] if isinstance(st, list) and st else str(st or "")
                neighs.append({
                    "ip": item.get("dst", ""),
                    "dev": item.get("dev", ""),
                    "mac": item.get("lladdr", ""),
                    "state": state_str,
                })
    except Exception:
        pass

    try:
        rp = subprocess.run(prefix + ["ip", "-j", "-4", "rule", "show"], capture_output=True, text=True, timeout=2)
        if rp.returncode == 0 and rp.stdout.strip():
            for item in json.loads(rp.stdout):
                rules.append({
                    "priority": item.get("priority", 0),
                    "src": item.get("src", "all"),
                    "dst": item.get("dst", "all"),
                    "iif": item.get("iif", ""),
                    "table": str(item.get("table", "")),
                })
    except Exception:
        pass

    return {"ok": True, "scope": scope, "sysctls": sysctls, "neighs": neighs, "rules": rules}


def config_sysctl_router(scope: str, ip_forward: bool = True, ecmp_l4_hash: bool = True) -> dict:
    prefix = scope_prefix(scope)
    cmds: list[str] = []
    emit_topo_log(f">>> [内核参数] {scope}: ip_forward={int(ip_forward)} fib_multipath_hash_policy={int(ecmp_l4_hash)}")
    run_checked(prefix + ["sysctl", "-w", f"net.ipv4.ip_forward={1 if ip_forward else 0}"], cmds)
    run_checked(prefix + ["sysctl", "-w", f"net.ipv4.fib_multipath_hash_policy={1 if ecmp_l4_hash else 0}"], cmds)
    run_checked(prefix + ["sysctl", "-w", "net.ipv4.conf.all.rp_filter=0"], cmds, ignore_err=True)
    return {"ok": True, "cmds": cmds}


def config_neigh(scope: str, action: str, ip_addr: str = "", mac: str = "", dev: str = "") -> dict:
    prefix = scope_prefix(scope)
    cmds: list[str] = []
    if action == "flush":
        emit_topo_log(f">>> [ARP邻居] 清空 {scope} 的 IPv4 ARP 缓存")
        run_checked(prefix + ["ip", "-4", "neigh", "flush", "all"], cmds)
        return {"ok": True, "cmds": cmds}

    ip_addr = _check_ip(ip_addr)
    dev = _check_name(dev, "接口名")
    if action == "replace":
        mac = _check_mac(mac)
        emit_topo_log(f">>> [ARP邻居] 静态绑定 {scope}: {ip_addr} -> {mac} ({dev})")
        run_checked(prefix + ["ip", "neigh", "replace", ip_addr, "lladdr", mac, "nud", "permanent", "dev", dev], cmds)
    elif action == "del":
        emit_topo_log(f">>> [ARP邻居] 删除条目 {scope}: {ip_addr} ({dev})")
        run_checked(prefix + ["ip", "neigh", "del", ip_addr, "dev", dev], cmds)
    else:
        raise ValueError(f"不支持的 ARP 操作: {action}")
    return {"ok": True, "cmds": cmds}


def create_adv_link(scope: str, kind: str, body: dict) -> dict:
    """支持创建 VXLAN 隧道 / VRF 虚拟路由表 / Dummy 环回口 / 修改接口 MTU 与 MAC"""
    prefix = scope_prefix(scope)
    cmds: list[str] = []

    if kind == "vxlan":
        ifname = _check_name(body.get("ifname", "vxlan10"), "VXLAN 接口名")
        vni = int(body.get("vni", 10))
        if not (1 <= vni <= 16777215):
            raise ValueError("VXLAN VNI 必须在 1~16777215 之间")
        local_ip = _check_ip(body.get("local_ip", ""))
        remote_ip = (body.get("remote_ip") or "").strip()
        dstport = int(body.get("dstport") or 4789)
        bridge_master = (body.get("bridge") or "").strip()
        cidr = (body.get("cidr") or "").strip()

        subprocess.run(["modprobe", "vxlan"], capture_output=True)
        remote_list = [_check_ip(x) for x in re.split(r"[,;\s]+", remote_ip) if x.strip()] if remote_ip else []
        emit_topo_log(f">>> [VXLAN隧道] {scope}/{ifname} VNI={vni} local={local_ip} remote={','.join(remote_list) or 'any'}")
        subprocess.run(prefix + ["ip", "link", "del", "dev", ifname], capture_output=True)
        cmd = prefix + ["ip", "link", "add", ifname, "type", "vxlan", "id", str(vni), "local", local_ip, "dstport", str(dstport)]
        if len(remote_list) == 1:
            cmd += ["remote", remote_list[0]]
        run_checked(cmd, cmds)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds)
        if len(remote_list) > 1:
            for rip in remote_list:
                run_checked(prefix + ["bridge", "fdb", "append", "00:00:00:00:00:00", "dev", ifname, "dst", rip], cmds)
        if bridge_master:
            br = _check_name(bridge_master, "网桥名")
            run_checked(prefix + ["ip", "link", "set", "dev", ifname, "master", br], cmds)
        if cidr:
            run_checked(prefix + ["ip", "addr", "replace", _check_cidr(cidr), "dev", ifname], cmds)
        return {"ok": True, "cmds": cmds}

    if kind == "vrf":
        ifname = _check_name(body.get("ifname", "vrf-blue"), "VRF 名称")
        table_id = int(body.get("table_id", 100))
        if not (1 <= table_id <= 65535):
            raise ValueError("VRF 路由表号建议在 1~65535 (避开 253/254/255)")
        bind_if = (body.get("bind_if") or "").strip()
        subprocess.run(["modprobe", "vrf"], capture_output=True)
        emit_topo_log(f">>> [VRF隔离] {scope}/{ifname} table={table_id}")
        run_checked(prefix + ["ip", "link", "add", ifname, "type", "vrf", "table", str(table_id)], cmds, ignore_err=True)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds)
        if bind_if:
            bif = _check_name(bind_if, "绑定网口")
            run_checked(prefix + ["ip", "link", "set", "dev", bif, "master", ifname], cmds)
        return {"ok": True, "cmds": cmds}

    if kind == "dummy":
        ifname = _check_name(body.get("ifname", "lo0"), "Dummy 接口名")
        cidr = (body.get("cidr") or "").strip()
        subprocess.run(["modprobe", "dummy"], capture_output=True)
        emit_topo_log(f">>> [Dummy逻辑口] {scope}/{ifname} cidr={cidr}")
        run_checked(prefix + ["ip", "link", "add", ifname, "type", "dummy"], cmds, ignore_err=True)
        run_checked(prefix + ["ip", "link", "set", "dev", ifname, "up"], cmds)
        if cidr:
            run_checked(prefix + ["ip", "addr", "replace", _check_cidr(cidr), "dev", ifname], cmds)
        return {"ok": True, "cmds": cmds}

    if kind == "mtu_mac":
        ifname = _check_name(body.get("ifname", ""), "目标网口")
        mtu = body.get("mtu")
        mac = (body.get("mac") or "").strip()
        cmd = prefix + ["ip", "link", "set", "dev", ifname]
        if mtu:
            mval = int(mtu)
            if not (576 <= mval <= 9216):
                raise ValueError("MTU 必须在 576~9216 之间")
            cmd += ["mtu", str(mval)]
        if mac:
            cmd += ["address", _check_mac(mac)]
        emit_topo_log(f">>> [链路属性] {scope}/{ifname} mtu={mtu or '-'} mac={mac or '-'}")
        run_checked(cmd, cmds)
        return {"ok": True, "cmds": cmds}

    raise ValueError(f"未知高阶接口操作: {kind}")


def config_ip_rule(scope: str, action: str, src: str = "", dst: str = "", iif: str = "", table: str = "100", priority: int = 0) -> dict:
    prefix = scope_prefix(scope)
    cmds: list[str] = []
    tbl = _check_name(str(table).strip(), "路由表号")

    if action == "add":
        cmd = prefix + ["ip", "rule", "add"]
        if src.strip() and src.strip() != "all":
            cmd += ["from", _check_cidr(src) if "/" in src else _check_ip(src)]
        if dst.strip() and dst.strip() != "all":
            cmd += ["to", _check_cidr(dst) if "/" in dst else _check_ip(dst)]
        if iif.strip():
            cmd += ["iif", _check_name(iif, "入接口")]
        cmd += ["table", tbl]
        if int(priority or 0) > 0:
            cmd += ["priority", str(int(priority))]
        emit_topo_log(f">>> [策略路由] {scope}: 添加 ip rule -> table {tbl}")
        run_checked(cmd, cmds)
    elif action == "del":
        prio = int(priority or 0)
        if prio in (0, 32766, 32767):
            raise ValueError("不能删除系统默认核心规则 (priority 0 / 32766 / 32767)")
        cmd = prefix + ["ip", "rule", "del", "priority", str(prio)]
        emit_topo_log(f">>> [策略路由] {scope}: 删除 ip rule priority {prio}")
        run_checked(cmd, cmds)
    else:
        raise ValueError(f"不支持的策略路由操作: {action}")
    return {"ok": True, "cmds": cmds}


# ==================== OSPF / BGP 动态路由控制引擎 (基于 SONiC 同款 FRR) ====================
def _require_netns_for_frr(scope: str) -> str:
    if not scope.startswith("netns:"):
        raise ValueError("为保护 WSL 宿主机默认网络，OSPF/BGP 动态路由守护进程仅允许在 netns:<节点> 命名空间中启动和配置")
    ns = scope.split(":", 1)[1]
    return _check_name(ns, "命名空间名")


def ensure_frr_running(scope: str, cmds: list[str] | None = None) -> dict:
    ns = _require_netns_for_frr(scope)
    log_cmds = cmds if cmds is not None else []
    prefix = ["ip", "netns", "exec", ns]

    frr_bin_dir = lab_config.resolve_frr_bin_dir()
    frr_user = lab_config.get_str("FRR_USER", "frr")
    frr_vty_group = lab_config.get_str("FRR_VTY_GROUP", "frrvty")
    zebra_bin = os.path.join(frr_bin_dir, "zebra")

    if not os.path.exists(zebra_bin) or not (os.path.exists("/usr/bin/vtysh") or os.path.exists("/bin/vtysh")):
        raise RuntimeError(f"系统中未检测到 FRR ({zebra_bin})，请先安装 frr (如 apt install -y frr 或 dnf install -y frr)")

    # 1. 自动打开三层路由转发、ECMP 四层哈希与宽松 rp_filter
    run_checked(prefix + ["ip", "link", "set", "lo", "up"], log_cmds, ignore_err=True)
    run_checked(prefix + ["sysctl", "-w", "net.ipv4.ip_forward=1"], log_cmds, ignore_err=True)
    run_checked(prefix + ["sysctl", "-w", "net.ipv4.fib_multipath_hash_policy=1"], log_cmds, ignore_err=True)
    run_checked(prefix + ["sysctl", "-w", "net.ipv4.conf.all.rp_filter=0"], log_cmds, ignore_err=True)

    # 2. 初始化该 netns 专属隔离目录 (/var/run/frr/<ns> 与 /etc/frr/<ns>)
    run_dir = f"/var/run/frr/{ns}"
    etc_dir = f"/etc/frr/{ns}"
    subprocess.run(["install", "-d", "-m", "775", "-o", frr_user, "-g", frr_user, run_dir], check=True)
    subprocess.run(["install", "-d", "-m", "775", "-o", frr_user, "-g", frr_vty_group, etc_dir], check=True)

    frr_conf = f"{etc_dir}/frr.conf"
    vty_conf = f"{etc_dir}/vtysh.conf"
    if not os.path.exists(frr_conf):
        with open(frr_conf, "w", encoding="utf-8") as f:
            f.write("log syslog informational\n")
        subprocess.run(["chown", f"{frr_user}:{frr_user}", frr_conf], check=True)
    if not os.path.exists(vty_conf):
        with open(vty_conf, "w", encoding="utf-8") as f:
            f.write("service integrated-vtysh-config\n")
        subprocess.run(["chown", f"{frr_user}:{frr_vty_group}", vty_conf], check=True)

    # 3. 幂等拉起 zebra / ospfd / bgpd
    state = _frr_daemons_state(ns)
    started_any = False
    for daemon in ("zebra", "ospfd", "bgpd"):
        if not state.get(daemon):
            run_checked(prefix + [os.path.join(frr_bin_dir, daemon), "-d", "-N", ns, "-A", "127.0.0.1"], log_cmds)
            started_any = True

    if started_any:
        emit_topo_log(f">>> [FRR路由引擎] 已在 {scope} 启动 zebra + ospfd + bgpd")
        import time as _t
        _t.sleep(0.45)

    return {"ok": True, "cmds": log_cmds, "daemons": _frr_daemons_state(ns)}


def stop_frr(scope: str) -> dict:
    ns = _require_netns_for_frr(scope)
    cmds: list[str] = []
    emit_topo_log(f">>> [FRR路由引擎] 停止 {scope} 的 FRR 动态路由进程")
    for daemon in ("bgpd", "ospfd", "zebra"):
        pf = f"/var/run/frr/{ns}/{daemon}.pid"
        if _pid_alive(pf):
            try:
                pid = int(open(pf).read().strip())
                run_checked(["kill", str(pid)], cmds, ignore_err=True)
            except Exception:
                pass
    return {"ok": True, "cmds": cmds, "daemons": _frr_daemons_state(ns)}


def _vtysh_exec(ns: str, cli_args: list[str], log_cmds: list[str]) -> str:
    cmd = ["ip", "netns", "exec", ns, "vtysh", "-N", ns]
    for c in cli_args:
        cmd += ["-c", c]
    return run_checked(cmd, log_cmds, timeout=6.0, category="FRR_VTYSH")


def config_frr_ospf(
    scope: str,
    action: str = "add",
    router_id: str = "",
    network_cidr: str = "",
    area: str = "0",
    p2p_if: str = "",
) -> dict:
    ns = _require_netns_for_frr(scope)
    cmds: list[str] = []
    ensure_frr_running(scope, cmds)

    if action == "clear":
        emit_topo_log(f">>> [OSPF配置] {scope}: 关闭并清除 router ospf")
        _vtysh_exec(ns, ["conf t", "no router ospf"], cmds)
        return {"ok": True, "cmds": cmds}

    area_clean = _check_name(str(area or "0").strip(), "OSPF Area")
    vty_cmds = ["conf t"]
    if p2p_if.strip():
        ifn = _check_name(p2p_if.strip(), "点对点接口")
        vty_cmds += [f"interface {ifn}", "ip ospf network point-to-point", "exit"]

    vty_cmds.append("router ospf")
    if router_id.strip():
        vty_cmds.append(f"ospf router-id {_check_ip(router_id)}")

    # 支持逗号/空格一次输入多个宣告网段 (如 10.0.0.0/24, 1.1.1.1/32)
    nets = [x.strip() for x in re.split(r"[,\s]+", (network_cidr or "").strip()) if x.strip()]
    for net in nets:
        c = _check_cidr(net)
        if action == "del_net":
            vty_cmds.append(f"no network {c} area {area_clean}")
        else:
            vty_cmds.append(f"network {c} area {area_clean}")

    emit_topo_log(f">>> [OSPF配置] {scope}: area={area_clean} networks={nets} router-id={router_id or 'auto'}")
    _vtysh_exec(ns, vty_cmds, cmds)
    return {"ok": True, "cmds": cmds}


def config_frr_bgp(
    scope: str,
    action: str = "add",
    asn: int = 65001,
    router_id: str = "",
    neighbor_ip: str = "",
    remote_as: int = 65000,
    network_cidr: str = "",
    update_source: str = "",
    ecmp_relax: bool = True,
    redistribute_connected: bool = False,
) -> dict:
    ns = _require_netns_for_frr(scope)
    local_as = int(asn)
    if not (1 <= local_as <= 4294967295):
        raise ValueError("BGP AS 号必须在 1~4294967295 之间")

    cmds: list[str] = []
    ensure_frr_running(scope, cmds)

    if action == "clear":
        emit_topo_log(f">>> [BGP配置] {scope}: 删除 router bgp {local_as}")
        _vtysh_exec(ns, ["conf t", f"no router bgp {local_as}"], cmds)
        return {"ok": True, "cmds": cmds}

    if action == "del_peer":
        peer = _check_ip(neighbor_ip)
        emit_topo_log(f">>> [BGP配置] {scope} (AS {local_as}): 删除邻居 {peer}")
        _vtysh_exec(ns, ["conf t", f"router bgp {local_as}", f"no neighbor {peer}"], cmds)
        return {"ok": True, "cmds": cmds}

    vty_cmds = [
        "conf t",
        f"router bgp {local_as}",
        "no bgp ebgp-requires-policy",
        "timers bgp 3 9",
    ]
    if router_id.strip():
        vty_cmds.append(f"bgp router-id {_check_ip(router_id)}")
    if ecmp_relax:
        vty_cmds.append("bgp bestpath as-path multipath-relax")

    peer_clean = ""
    if neighbor_ip.strip():
        peer_clean = _check_ip(neighbor_ip)
        rem_as = int(remote_as)
        if not (1 <= rem_as <= 4294967295):
            raise ValueError("对端 AS 号不合法")
        vty_cmds.append(f"neighbor {peer_clean} remote-as {rem_as}")
        if update_source.strip():
            vty_cmds.append(f"neighbor {peer_clean} update-source {_check_name(update_source.strip(), '更新源')}")

    vty_cmds.append("address-family ipv4 unicast")
    if ecmp_relax:
        vty_cmds.append("maximum-paths 8")
        vty_cmds.append("maximum-paths ibgp 8")
    if peer_clean:
        vty_cmds.append(f"neighbor {peer_clean} activate")
    if redistribute_connected:
        vty_cmds.append("redistribute connected")

    nets = [x.strip() for x in re.split(r"[,\s]+", (network_cidr or "").strip()) if x.strip()]
    for net in nets:
        vty_cmds.append(f"network {_check_cidr(net)}")

    emit_topo_log(f">>> [BGP配置] {scope}: AS {local_as} peer={peer_clean or '-'}({remote_as}) networks={nets}")
    _vtysh_exec(ns, vty_cmds, cmds)
    return {"ok": True, "cmds": cmds}


def run_frr_vtysh(scope: str, raw_cli: str) -> dict:
    ns = _require_netns_for_frr(scope)
    lines = [ln.strip() for ln in (raw_cli or "").splitlines() if ln.strip() and not ln.strip().startswith("!")]
    if not lines:
        raise ValueError("请输入至少一条 vtysh 命令，例如 show ip route 或 show ip ospf neighbor")
    cmds: list[str] = []
    ensure_frr_running(scope, cmds)
    out = _vtysh_exec(ns, lines, cmds)
    return {"ok": True, "cmds": cmds, "output": out.strip() or "(执行成功，无额外回显)"}


def query_frr_status(scope: str) -> dict:
    if not scope.startswith("netns:"):
        return {
            "ok": True,
            "supported": False,
            "running": False,
            "daemons": {"zebra": False, "ospfd": False, "bgpd": False},
            "ospf_neighbors": [],
            "bgp_asn": None,
            "bgp_router_id": "",
            "bgp_peers": [],
            "running_config": "提示：请选择一个 netns:<节点>（如 Spine1 / leaf1）来启动和查看 OSPF / BGP 动态路由。",
        }

    ns = _require_netns_for_frr(scope)
    daemons = _frr_daemons_state(ns)
    running = any(daemons.values())
    if not running:
        return {
            "ok": True,
            "supported": True,
            "running": False,
            "daemons": daemons,
            "ospf_neighbors": [],
            "bgp_asn": None,
            "bgp_router_id": "",
            "bgp_peers": [],
            "running_config": "(该节点尚未启动 FRR 路由守护进程；在上方下发任意 OSPF / BGP 配置或点击「启动路由引擎」即可自动拉起)",
        }

    prefix = ["ip", "netns", "exec", ns, "vtysh", "-N", ns]
    ospf_list = []
    bgp_peers = []
    bgp_asn = None
    bgp_rid = ""
    run_cfg = ""

    # 1. OSPF 邻居表 JSON
    try:
        op = subprocess.run(prefix + ["-c", "show ip ospf neighbor json"], capture_output=True, text=True, timeout=3)
        if op.returncode == 0 and op.stdout.strip().startswith("{"):
            odata = json.loads(op.stdout)
            for nbr_id, entries in (odata.get("neighbors") or {}).items():
                for e in entries:
                    ospf_list.append({
                        "router_id": nbr_id,
                        "state": e.get("nbrState") or e.get("state") or "",
                        "iface": e.get("ifaceName", ""),
                        "address": e.get("ifaceAddress") or e.get("address") or "",
                        "uptime": e.get("upTime", ""),
                        "dead_time": e.get("deadTime", ""),
                    })
    except Exception:
        pass

    # 2. BGP Summary JSON
    try:
        bp = subprocess.run(prefix + ["-c", "show bgp ipv4 unicast summary json"], capture_output=True, text=True, timeout=3)
        if bp.returncode == 0 and bp.stdout.strip().startswith("{"):
            bdata = json.loads(bp.stdout)
            bgp_asn = bdata.get("as")
            bgp_rid = bdata.get("routerId", "")
            for peer_ip, pinfo in (bdata.get("peers") or {}).items():
                bgp_peers.append({
                    "peer": peer_ip,
                    "remote_as": pinfo.get("remoteAs"),
                    "state": pinfo.get("state", ""),
                    "pfx_rcd": pinfo.get("pfxRcd", 0),
                    "pfx_snt": pinfo.get("pfxSnt", 0),
                    "uptime": pinfo.get("peerUptime", ""),
                    "msg_rcvd": pinfo.get("msgRcvd", 0),
                    "msg_sent": pinfo.get("msgSent", 0),
                })
    except Exception:
        pass

    # 3. 当前 FRR Running Config (截取有效配置行)
    try:
        cp = subprocess.run(prefix + ["-c", "show running-config"], capture_output=True, text=True, timeout=3)
        if cp.returncode == 0 and cp.stdout:
            clean_lines = []
            for ln in cp.stdout.splitlines():
                if ln.startswith("Building configuration") or ln.startswith("Current configuration"):
                    continue
                clean_lines.append(ln)
            run_cfg = "\n".join(clean_lines).strip()
    except Exception:
        pass

    return {
        "ok": True,
        "supported": True,
        "running": True,
        "daemons": daemons,
        "ospf_neighbors": ospf_list,
        "bgp_asn": bgp_asn,
        "bgp_router_id": bgp_rid,
        "bgp_peers": bgp_peers,
        "running_config": run_cfg,
    }


def export_topology_script(only_nodes: list[str] | None = None) -> str:
    """将当前实时扫描到的 netns / bridge / team LAG / veth / IP / 路由 / FRR 导出为可重放的 .sh 脚本"""
    topo = discover_topology()
    allowed = set(only_nodes) if only_nodes else None

    sel_nodes = [
        n for n in topo["nodes"]
        if (allowed is None or n["id"] in allowed or n["id"] == "host")
    ]
    sel_node_ids = {n["id"] for n in sel_nodes}
    sel_links = [
        lk for lk in topo["links"]
        if lk["a"]["node"] in sel_node_ids and lk["b"]["node"] in sel_node_ids
        and (allowed is None or lk["a"]["node"] in allowed or lk["b"]["node"] in allowed)
    ]

    lines = [
        "#!/bin/bash",
        "# 由 WSL 网络实验工作台自动导出的拓扑重建脚本",
        "set -euo pipefail",
        "",
        "echo '>>> 1. 清理同名旧节点并创建网络命名空间...'",
    ]
    for n in sel_nodes:
        if n["type"] == "netns":
            ns = shlex.quote(n["name"])
            lines.append(f"pids=$(ip netns pids {ns} 2>/dev/null || true); [ -n \"$pids\" ] && kill $pids 2>/dev/null || true")
            lines.append(f"rm -rf /var/run/frr/{ns} /etc/frr/{ns}")
            lines.append(f"ip netns del {ns} 2>/dev/null || true")
            lines.append(f"ip netns add {ns}")
            lines.append(f"ip netns exec {ns} ip link set lo up")

    lines.append("\necho '>>> 2. 创建 veth 虚拟网线连线 (使用临时名防 eth0 撞名)...'")
    for idx, lk in enumerate(sel_links, start=1):
        a, b = lk["a"], lk["b"]
        if a["node"].startswith("docker:") or b["node"].startswith("docker:"):
            lines.append(f"# 跳过容器动态连线: {a['node']}/{a['ifname']} <-> {b['node']}/{b['ifname']}")
            continue
        ta, tb = f"_tva{idx}", f"_tvb{idx}"
        ia, ib = shlex.quote(a["ifname"]), shlex.quote(b["ifname"])
        if a["node"] == "host":
            lines.append(f"ip link del dev {ia} 2>/dev/null || true")
        if b["node"] == "host":
            lines.append(f"ip link del dev {ib} 2>/dev/null || true")
        lines.append(f"ip link add {ta} type veth peer name {tb}")

        if a["node"].startswith("netns:"):
            nsa = shlex.quote(a["node"].split(":", 1)[1])
            lines.append(f"ip link set dev {ta} netns {nsa}")
            lines.append(f"ip netns exec {nsa} ip link set dev {ta} name {ia}")
        else:
            lines.append(f"ip link set dev {ta} name {ia}")

        if b["node"].startswith("netns:"):
            nsb = shlex.quote(b["node"].split(":", 1)[1])
            lines.append(f"ip link set dev {tb} netns {nsb}")
            lines.append(f"ip netns exec {nsb} ip link set dev {tb} name {ib}")
        else:
            lines.append(f"ip link set dev {tb} name {ib}")

    host_veth_ifaces = set()
    for lk in sel_links:
        if lk["a"]["node"] == "host":
            host_veth_ifaces.add(lk["a"]["ifname"])
        if lk["b"]["node"] == "host":
            host_veth_ifaces.add(lk["b"]["ifname"])

    lines.append("\necho '>>> 3. 配置网桥 / LACP 聚合口 / 接口状态与 IP 地址...'")
    for n in sel_nodes:
        if n["type"] == "docker":
            continue
        if n["type"] == "host":
            # 保护 WSL 本机 eth0/docker0，仅导出与实验 veth 相关的本机接口
            target_ifaces = [i for i in n["ifaces"] if i["ifname"] in host_veth_ifaces]
            if not target_ifaces:
                continue
        else:
            target_ifaces = n["ifaces"]
        pfx = f"ip netns exec {shlex.quote(n['name'])} " if n["type"] == "netns" else ""

        if n["type"] == "netns":
            adv = query_ip_adv(n["id"])
            if (adv.get("sysctls") or {}).get("ip_forward") == 1:
                lines.append(f"{pfx}sysctl -w net.ipv4.ip_forward=1 >/dev/null")
            if (adv.get("sysctls") or {}).get("ecmp_l4_hash") == 1:
                lines.append(f"{pfx}sysctl -w net.ipv4.fib_multipath_hash_policy=1 >/dev/null")

        # 先建 bridge 和 team
        for iface in target_ifaces:
            ifn = shlex.quote(iface["ifname"])
            if iface["kind"] == "bridge":
                vf = " vlan_filtering 1" if iface.get("vlan_filtering") else ""
                lines.append(f"{pfx}ip link add name {ifn} type bridge{vf}")
                lines.append(f"{pfx}ip link set dev {ifn} up")
            elif iface["kind"] == "team":
                lines.append(f"rm -f /var/run/teamd/{ifn}.pid /var/run/teamd/{ifn}.sock")
                members = [m["ifname"] for m in target_ifaces if m.get("master") == iface["ifname"]]
                for m in members:
                    lines.append(f"{pfx}ip link set dev {shlex.quote(m)} down")
                cfg = json.dumps({
                    "device": iface["ifname"],
                    "runner": {"name": "lacp", "active": True, "fast_rate": True, "min_ports": 1, "tx_hash": ["eth", "vlan", "ipv4", "udp", "tcp"]},
                })
                lines.append(f"{pfx}teamd -g -d -t {ifn} -c {shlex.quote(cfg)}")
                lines.append(f"{pfx}ip link set dev {ifn} up")
                pcfg = '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
                for m in members:
                    mq = shlex.quote(m)
                    lines.append(f"{pfx}teamdctl {ifn} port config update {mq} {shlex.quote(pcfg)}")
                    lines.append(f"{pfx}teamdctl {ifn} port add {mq}")

        # 802.1Q 子接口 / Dummy / VRF / VXLAN、桥接成员挂载、Bridge VLAN 表 + IP 地址
        for iface in target_ifaces:
            ifn = shlex.quote(iface["ifname"])
            if iface["kind"] == "dummy":
                lines.append(f"{pfx}ip link add {ifn} type dummy 2>/dev/null || true")
            elif iface["kind"] == "vrf" and iface.get("vrf_table"):
                lines.append(f"{pfx}ip link add {ifn} type vrf table {int(iface['vrf_table'])} 2>/dev/null || true")
            elif iface["kind"] == "vxlan" and iface.get("vlan_id") and iface.get("vxlan_local"):
                rem = f" remote {shlex.quote(iface['vxlan_remote'])}" if iface.get("vxlan_remote") else ""
                lines.append(
                    f"{pfx}ip link add {ifn} type vxlan id {int(iface['vlan_id'])} local {shlex.quote(iface['vxlan_local'])}{rem} dstport 4789"
                )
            elif iface["kind"] == "vlan" and iface.get("parent_link") and iface.get("vlan_id"):
                pl = shlex.quote(iface["parent_link"])
                vid = int(iface["vlan_id"])
                lines.append(f"{pfx}bridge vlan add vid {vid} dev {pl} self 2>/dev/null || true")
                lines.append(f"{pfx}ip link add link {pl} name {ifn} type vlan id {vid}")
            if iface.get("master") and iface["kind"] != "veth" and iface["kind"] == "team":
                lines.append(f"{pfx}ip link set dev {ifn} master {shlex.quote(iface['master'])}")
            elif iface.get("master") and iface.get("slave_kind") in ("bridge", "vrf"):
                lines.append(f"{pfx}ip link set dev {ifn} master {shlex.quote(iface['master'])}")
            if iface.get("mtu") and int(iface["mtu"]) != 1500 and iface["kind"] not in ("loopback", "vxlan", "bridge", "vrf", "dummy"):
                lines.append(f"{pfx}ip link set dev {ifn} mtu {int(iface['mtu'])}")
            if iface["admin_up"] and iface.get("slave_kind") != "team":
                lines.append(f"{pfx}ip link set dev {ifn} up")
            for fdst in iface.get("vxlan_fdb_dsts") or []:
                lines.append(f"{pfx}bridge fdb append 00:00:00:00:00:00 dev {ifn} dst {shlex.quote(fdst)}")
            if iface.get("bridge_vlans") and iface.get("master"):
                lines.append(f"{pfx}bridge vlan del vid 1 dev {ifn} 2>/dev/null || true")
                for bv in iface["bridge_vlans"]:
                    vid = bv.get("vlan")
                    fls = bv.get("flags", [])
                    extra = ""
                    if "PVID" in fls:
                        extra += " pvid"
                    if "Egress Untagged" in fls:
                        extra += " untagged"
                    lines.append(f"{pfx}bridge vlan add vid {vid} dev {ifn}{extra}")
            for cidr in iface.get("ips", []):
                lines.append(f"{pfx}ip addr add {shlex.quote(cidr)} dev {ifn} 2>/dev/null || {pfx}ip addr replace {shlex.quote(cidr)} dev {ifn}")

        # 静态路由 (含 ECMP 多下一跳)
        for r in n.get("routes", []):
            if r["type"] == "static":
                rcmd = f"{pfx}ip route replace {shlex.quote(r['dst'])}"
                nhs = r.get("nexthops") or []
                if nhs:
                    for nh in nhs:
                        rcmd += " nexthop"
                        if nh.get("gateway"):
                            rcmd += f" via {shlex.quote(nh['gateway'])}"
                        if nh.get("dev"):
                            rcmd += f" dev {shlex.quote(nh['dev'])}"
                        rcmd += f" weight {int(nh.get('weight') or 1)}"
                else:
                    if r.get("gateway"):
                        rcmd += f" via {shlex.quote(r['gateway'])}"
                    if r.get("dev"):
                        rcmd += f" dev {shlex.quote(r['dev'])}"
                lines.append(rcmd)

        # 若该 netns 启用了 FRR 动态路由，一并导出 FRR 配置重建片段
        if n["type"] == "netns" and any((n.get("frr") or {}).values()):
            st = query_frr_status(n["id"])
            if st.get("running") and st.get("running_config"):
                nsq = shlex.quote(n["name"])
                frr_bin = lab_config.resolve_frr_bin_dir()
                frr_usr = shlex.quote(lab_config.get_str("FRR_USER", "frr"))
                frr_grp = shlex.quote(lab_config.get_str("FRR_VTY_GROUP", "frrvty"))
                lines.append(f"\n# --- FRR 动态路由 ({n['id']}) ---")
                lines.append(f"{pfx}sysctl -w net.ipv4.ip_forward=1 >/dev/null")
                lines.append(f"{pfx}sysctl -w net.ipv4.fib_multipath_hash_policy=1 >/dev/null")
                lines.append(f"install -d -m 775 -o {frr_usr} -g {frr_usr} /var/run/frr/{nsq}")
                lines.append(f"install -d -m 775 -o {frr_usr} -g {frr_grp} /etc/frr/{nsq}")
                lines.append(f"cat << 'FRR_EOF' > /etc/frr/{nsq}/frr.conf\n{st['running_config']}\nFRR_EOF")
                lines.append(f"echo 'service integrated-vtysh-config' > /etc/frr/{nsq}/vtysh.conf")
                lines.append(f"chown {frr_usr}:{frr_usr} /etc/frr/{nsq}/frr.conf && chown {frr_usr}:{frr_grp} /etc/frr/{nsq}/vtysh.conf")
                for dm in ("zebra", "ospfd", "bgpd"):
                    lines.append(f"{pfx}{frr_bin}/{dm} -d -N {nsq} -A 127.0.0.1")
                lines.append(f"sleep 0.5 && {pfx}vtysh -N {nsq} -f /etc/frr/{nsq}/frr.conf")

    lines.append("\necho '[OK] 拓扑恢复完成！'")
    return "\n".join(lines) + "\n"


# ==================== 自定义拓扑模板保存/加载 与 一键清空拓扑 ====================
TEMPLATES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "templates", "topologies"))
AUTO_BACKUP_ID = "_auto_backup_before_clear"


def extract_script_commands(script_text: str) -> list[str]:
    """从拓扑重放脚本中提取可读的核心创建命令行"""
    cmds: list[str] = []
    in_heredoc = False
    for raw in (script_text or "").splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if in_heredoc:
            if ln == "FRR_EOF":
                in_heredoc = False
            continue
        if "FRR_EOF" in ln and "cat <<" in ln:
            cmds.append(ln + " ... (写入 FRR 路由配置)")
            in_heredoc = True
            continue
        if ln.startswith("#!") or ln.startswith("set -"):
            continue
        if ln.startswith("echo "):
            # 把步骤提示转为可读注释行
            cmds.append("# " + ln[5:].strip("'\""))
            continue
        if ln.startswith("#"):
            cmds.append(ln)
            continue
        cmds.append(ln)
    return cmds


def run_script_with_trace(script_path: str, arg: str = "setup", timeout: float = 30.0) -> dict:
    """运行内置模板脚本 (如实验 A / 二层 VLAN 模板) 并通过 BASH_XTRACEFD + PS4 精准捕获真实执行的创建命令（兼容 root 权限与 2>/dev/null）"""
    import tempfile

    child_env = os.environ.copy()
    child_env["_WB_CMD_LOGGED"] = "1"
    t0 = time.perf_counter()
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as tf:
        w_fd = tf.fileno()
        wrapper = (
            f'BASH_XTRACEFD={w_fd}; '
            'PS4="__CMD_TRACE__ "; '
            'BASH_SOURCE_OVERRIDE="$1"; shift; '
            'set -x; . "$BASH_SOURCE_OVERRIDE"'
        )
        proc = subprocess.run(
            ["bash", "-c", wrapper, script_path, script_path, arg],
            capture_output=True,
            text=True,
            timeout=timeout,
            pass_fds=(w_fd,),
            env=child_env,
        )
        tf.seek(0)
        trace_raw = tf.read()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    traced_cmds: list[str] = []
    net_prefixes = ("ip ", "bridge ", "teamd ", "teamdctl ", "sysctl ", "vtysh ", "modprobe ")
    for line in trace_raw.splitlines():
        idx = line.find("__CMD_TRACE__ ")
        if idx < 0:
            continue
        c = line[idx + len("__CMD_TRACE__ "):].strip()
        if not c.startswith(net_prefixes):
            continue
        # 跳过纯轮询状态等待与预清理探测命令，保留核心创建配置命令
        if (
            c.startswith("ip netns list")
            or c.startswith("ip netns pids")
            or "state dump" in c
            or c.startswith("ip -br ")
            or c.startswith("ip link show")
        ):
            continue
        traced_cmds.append(c)

    trace_summary = ""
    if traced_cmds:
        trace_summary = "[展开执行的底层网络命令]\n" + "\n".join(f"  + {c}" for c in traced_cmds)
    full_stdout = "\n\n".join(x for x in [(proc.stdout or "").strip(), trace_summary] if x)
    cmd_logger.log_command(
        cmd=f"bash {shlex.quote(script_path)} {shlex.quote(arg)}",
        returncode=proc.returncode,
        stdout=full_stdout,
        stderr=proc.stderr or "",
        duration_ms=elapsed_ms,
        category="LAB_SCRIPT",
    )

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "模板初始化失败").strip()
        raise RuntimeError(err[-1500:])

    return {
        "ok": True,
        "cmds": traced_cmds,
        "output": (proc.stdout or "").strip()[-1500:],
    }


def _ensure_tpl_dir():
    os.makedirs(TEMPLATES_DIR, exist_ok=True)


def list_saved_templates() -> dict:
    _ensure_tpl_dir()
    items = []
    for fn in os.listdir(TEMPLATES_DIR):
        if not fn.endswith(".json"):
            continue
        fpath = os.path.join(TEMPLATES_DIR, fn)
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                meta = json.load(f)
            tid = meta.get("id") or fn[:-5]
            items.append({
                "id": tid,
                "name": meta.get("name", tid),
                "node_count": meta.get("node_count", 0),
                "link_count": meta.get("link_count", 0),
                "nodes_preview": meta.get("nodes_preview", ""),
                "updated_at": meta.get("updated_at", ""),
                "is_auto_backup": bool(meta.get("is_auto_backup", tid == AUTO_BACKUP_ID)),
            })
        except Exception:
            continue

    # 普通模板按时间倒序排前面，自动备份排在最后
    items.sort(key=lambda x: (1 if x["is_auto_backup"] else 0, ""), reverse=False)
    user_items = sorted([x for x in items if not x["is_auto_backup"]], key=lambda x: x["updated_at"], reverse=True)
    backup_items = [x for x in items if x["is_auto_backup"]]
    return {"ok": True, "templates": user_items + backup_items}


def save_topology_template(
    name: str,
    only_nodes: list[str] | None = None,
    ui_state: dict | None = None,
    tpl_id_override: str = "",
    is_auto_backup: bool = False,
) -> dict:
    import time as _time

    _ensure_tpl_dir()
    disp_name = (name or "").strip()
    if not disp_name:
        raise ValueError("请输入要保存的模板名称")
    if len(disp_name) > 80:
        raise ValueError("模板名称过长 (最多 80 字符)")

    topo = discover_topology()
    allowed = set(only_nodes) if only_nodes else None
    ns_nodes = [
        n for n in topo["nodes"]
        if n["type"] == "netns" and (allowed is None or n["id"] in allowed)
    ]
    sel_ids = {n["id"] for n in ns_nodes} | {"host"}
    sel_links = [
        lk for lk in topo["links"]
        if lk["a"]["node"] in sel_ids and lk["b"]["node"] in sel_ids
        and (allowed is None or lk["a"]["node"] in allowed or lk["b"]["node"] in allowed)
    ]

    if not ns_nodes and not sel_links:
        raise ValueError("当前没有可保存的自定义实验节点或连线")

    # 若未指定 override，检查是否已有同名模板（同名则原地更新，避免重复堆积）
    tpl_id = ""
    if tpl_id_override:
        tpl_id = _check_name(tpl_id_override, "模板 ID")
    else:
        for fn in os.listdir(TEMPLATES_DIR):
            if fn.endswith(".json") and fn != f"{AUTO_BACKUP_ID}.json":
                try:
                    old = json.load(open(os.path.join(TEMPLATES_DIR, fn), "r", encoding="utf-8"))
                    if old.get("name") == disp_name:
                        tpl_id = old.get("id") or fn[:-5]
                        break
                except Exception:
                    pass
        if not tpl_id:
            ascii_part = re.sub(r"[^a-zA-Z0-9_-]+", "-", disp_name).strip("-").lower()[:28]
            stamp = _time.strftime("%m%d_%H%M%S")
            tpl_id = f"{ascii_part}_{stamp}" if ascii_part else f"topo_{stamp}"

    script_text = export_topology_script(only_nodes=only_nodes)

    # 若仅保存分组，过滤只保留相关的 nodePositions
    clean_ui = dict(ui_state or {})
    if allowed and isinstance(clean_ui.get("nodePositions"), dict):
        clean_ui["nodePositions"] = {
            k: v for k, v in clean_ui["nodePositions"].items()
            if k in allowed or k == "host"
        }

    preview = ", ".join(n["name"] for n in ns_nodes[:5]) + ("..." if len(ns_nodes) > 5 else "")
    now_str = _time.strftime("%Y-%m-%d %H:%M:%S")
    record = {
        "id": tpl_id,
        "name": disp_name,
        "updated_at": now_str,
        "node_count": len(ns_nodes),
        "link_count": len(sel_links),
        "nodes_preview": preview,
        "is_auto_backup": bool(is_auto_backup),
        "ui_state": clean_ui,
        "script": script_text,
    }

    json_path = os.path.join(TEMPLATES_DIR, f"{tpl_id}.json")
    sh_path = os.path.join(TEMPLATES_DIR, f"{tpl_id}.sh")
    with open(json_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    with open(sh_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(script_text)
    try:
        os.chmod(sh_path, 0o755)
    except OSError:
        pass

    if not is_auto_backup:
        emit_topo_log(f">>> [保存模板] 已保存拓扑模板《{disp_name}》({len(ns_nodes)}节点, {len(sel_links)}连线) -> templates/topologies/{tpl_id}.sh")

    return {
        "ok": True,
        "id": tpl_id,
        "name": disp_name,
        "node_count": len(ns_nodes),
        "link_count": len(sel_links),
        "sh_path": sh_path,
        "cmds": extract_script_commands(script_text),
    }


def clear_topology(
    only_nodes: list[str] | None = None,
    auto_backup: bool = True,
    ui_state: dict | None = None,
) -> dict:
    """一键清空实验拓扑（支持清空全部 netns 或仅清空指定分组；自动保护 WSL host eth0/docker0 与运行中的容器）"""
    topo = discover_topology()
    allowed = set(only_nodes) if only_nodes else None
    target_ns_nodes = [
        n for n in topo["nodes"]
        if n["type"] == "netns" and (allowed is None or n["id"] in allowed)
    ]

    # 清空前自动生成后悔药快照！
    backed_up = False
    if auto_backup and target_ns_nodes:
        try:
            save_topology_template(
                name="🕒 [自动备份] 上次清空前快照",
                only_nodes=None,
                ui_state=ui_state,
                tpl_id_override=AUTO_BACKUP_ID,
                is_auto_backup=True,
            )
            backed_up = True
        except Exception:
            pass

    cmds: list[str] = []
    removed_ns: list[str] = []

    # 找出与待删节点相连的 host 侧实验 veth 口
    target_ids = {n["id"] for n in target_ns_nodes}
    host_exp_veths = set()
    for lk in topo["links"]:
        if lk["a"]["node"] == "host" and (allowed is None or lk["b"]["node"] in target_ids):
            host_exp_veths.add(lk["a"]["ifname"])
        if lk["b"]["node"] == "host" and (allowed is None or lk["a"]["node"] in target_ids):
            host_exp_veths.add(lk["b"]["ifname"])

    for n in target_ns_nodes:
        ns = n["name"]
        p = subprocess.run(["ip", "netns", "pids", ns], capture_output=True, text=True, timeout=2)
        if p.returncode == 0 and p.stdout.strip():
            pids = [x.strip() for x in p.stdout.splitlines() if x.strip().isdigit()]
            if pids:
                run_checked(["kill"] + pids, cmds, ignore_err=True)
        run_checked(["ip", "netns", "del", ns], cmds, ignore_err=True)
        subprocess.run(["rm", "-rf", f"/var/run/frr/{ns}", f"/etc/frr/{ns}"], capture_output=True)
        removed_ns.append(ns)

    # 若是全量清空，顺带清掉 ip netns list 中任何无网卡的空命名空间与孤儿 teamd pid/sock
    if allowed is None:
        p = subprocess.run(["ip", "netns", "list"], capture_output=True, text=True, timeout=2)
        if p.returncode == 0:
            for line in p.stdout.splitlines():
                ns = line.split()[0].strip() if line.strip() else ""
                if ns and SAFE_NAME_RE.match(ns) and ns not in removed_ns:
                    pids = subprocess.run(["ip", "netns", "pids", ns], capture_output=True, text=True).stdout.split()
                    if pids:
                        subprocess.run(["kill"] + [x for x in pids if x.isdigit()], capture_output=True)
                    run_checked(["ip", "netns", "del", ns], cmds, ignore_err=True)
                    subprocess.run(["rm", "-rf", f"/var/run/frr/{ns}", f"/etc/frr/{ns}"], capture_output=True)
                    removed_ns.append(ns)
        # 清理已死进程的 /var/run/teamd 残留文件
        if os.path.isdir("/var/run/teamd"):
            for fn in os.listdir("/var/run/teamd"):
                if fn.endswith(".pid"):
                    pf = os.path.join("/var/run/teamd", fn)
                    if not _pid_alive(pf):
                        stem = fn[:-4]
                        for ext in (".pid", ".sock"):
                            try:
                                os.remove(os.path.join("/var/run/teamd", stem + ext))
                            except OSError:
                                pass

    for hv in sorted(host_exp_veths):
        if not lab_config.is_protected_host_iface(hv) and not hv.startswith("br-"):
            run_checked(["ip", "link", "del", "dev", hv], cmds, ignore_err=True)

    emit_topo_log(f">>> [清空拓扑] 已清理 {len(removed_ns)} 个 netns 节点: {removed_ns}" + (" (已自动保存清空前备份)" if backed_up else ""))
    return {
        "ok": True,
        "removed_count": len(removed_ns),
        "removed_netns": removed_ns,
        "backed_up": backed_up,
        "cmds": cmds or ["# 当前已无自定义实验节点"],
    }


def load_topology_template(tpl_id: str, clear_first: bool = True, current_ui_state: dict | None = None) -> dict:
    _ensure_tpl_dir()
    tid = _check_name(tpl_id, "模板 ID")
    json_path = os.path.join(TEMPLATES_DIR, f"{tid}.json")
    if not os.path.exists(json_path):
        raise ValueError(f"未找到模板文件: {tid}")

    with open(json_path, "r", encoding="utf-8") as f:
        meta = json.load(f)

    script_text = meta.get("script", "")
    if not script_text.strip():
        raise ValueError("该模板脚本内容为空")

    if clear_first:
        # 如果加载的不是自动备份本身，清空前依然自动留存备份
        clear_topology(only_nodes=None, auto_backup=(tid != AUTO_BACKUP_ID), ui_state=current_ui_state)

    emit_topo_log(f">>> [加载模板] 正在恢复自定义拓扑模板《{meta.get('name', tid)}》...")
    child_env = os.environ.copy()
    child_env["_WB_CMD_LOGGED"] = "1"
    t0 = time.perf_counter()
    proc = subprocess.run(["bash", "-c", script_text], capture_output=True, text=True, timeout=45, env=child_env)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    extracted = extract_script_commands(script_text)
    cmd_preview = f"# 恢复拓扑模板 {tid}.sh ({meta.get('name', tid)})\n" + "\n".join(extracted[:80])
    if len(extracted) > 80:
        cmd_preview += f"\n# ... (共 {len(extracted)} 行)"
    cmd_logger.log_command(
        cmd=cmd_preview,
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        duration_ms=elapsed_ms,
        category="TPL_LOAD",
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "脚本执行失败").strip()
        raise RuntimeError(f"模板恢复执行出错:\n{err[-1200:]}")

    return {
        "ok": True,
        "id": tid,
        "name": meta.get("name", tid),
        "ui_state": meta.get("ui_state") or {},
        "cmds": extracted,
        "output": (proc.stdout or "").strip()[-1500:],
    }


def delete_topology_template(tpl_id: str) -> dict:
    _ensure_tpl_dir()
    tid = _check_name(tpl_id, "模板 ID")
    removed = False
    for ext in (".json", ".sh"):
        p = os.path.join(TEMPLATES_DIR, tid + ext)
        if os.path.exists(p):
            os.remove(p)
            removed = True
    if not removed:
        raise ValueError(f"模板不存在: {tid}")
    emit_topo_log(f">>> [删除模板] 已删除保存的模板 {tid}")
    return {"ok": True, "id": tid}
