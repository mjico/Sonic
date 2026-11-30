#!/usr/bin/env python3
"""
将「通用可视化网络实验工作台」独立打包为便携压缩包 (dist/net-workbench-portable.zip)
特点：
  1. 剔除所有 SONiC 架构研究文档、开发日志 (project-status.*)、PPT 讲稿与庞大的 src/* 源码子模块；
  2. 包含完整实验台后端/前端、三大内置拓扑模板、一键安装/启停脚本及独立版安装与实操教程 (README.md + docs/index.html)；
  3. 强制所有脚本/源码写入 ZIP 时使用 Unix LF 换行符并携带 0755 可执行权限位，Windows 解压或 Linux unzip 均可直接运行。

用法：
  python3 scripts/pack-workbench.py
"""

import os
import re
import time
import zipfile

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
DIST_DIR = os.path.join(REPO_ROOT, "dist")
ARCHIVE_ROOT = "net-workbench"
OUT_ZIP = os.path.join(DIST_DIR, "net-workbench-portable.zip")


INSTALL_SH = """#!/bin/bash
# ==============================================================================
# 通用可视化网络实验工作台 — 一键安装与环境体检入口 (支持原生 Linux 与 Windows WSL2)
#
# 用法：
#   sudo bash install.sh            # 一键安装系统运行时依赖 + 加载内核模块 + 环境体检
#   sudo bash install.sh --check    # 仅执行只读环境体检，不修改系统
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="${1:---install}"

if [[ "$MODE" == "--check" ]]; then
  exec bash "$ROOT_DIR/scripts/setup-env.sh" --check
else
  bash "$ROOT_DIR/scripts/setup-env.sh" --install
  echo ""
  echo "======================================================================"
  echo " 安装完成！可执行以下命令一键启动 Web 实验工作台："
  echo "   sudo bash start-workbench.sh"
  echo " 然后在浏览器访问："
  echo "   工作台主页 : http://127.0.0.1:8765"
  echo "   实操教程页 : http://127.0.0.1:8765/docs/"
  echo "======================================================================"
fi
"""

START_SH = """#!/bin/bash
# ==============================================================================
# 一键启动可视化网络实验工作台
# 用法：
#   sudo bash start-workbench.sh          # 默认后台守护运行 (日志输出至 /tmp/net-workbench.log)
#   sudo bash start-workbench.sh --fg     # 前台运行 (Ctrl+C 停止)
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT_DIR/scripts/load-lab-env.sh"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "错误：网络命名空间、teamd 与抓包功能需要 root 权限，请使用："
  echo "  sudo bash start-workbench.sh"
  exit 1
fi

PORT="${LAB_WEB_PORT:-8765}"
HOST="${LAB_WEB_HOST:-0.0.0.0}"
LOG_FILE="/tmp/net-workbench.log"

if command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" >/dev/null 2>&1 || true
  sleep 0.3
fi

if [[ "${1:-}" == "--fg" ]]; then
  echo ">>> 正在前台启动网络实验工作台 (http://127.0.0.1:${PORT}) ..."
  exec python3 "$ROOT_DIR/scripts/wsl-syslog-web.py" --host "$HOST" --port "$PORT"
else
  setsid python3 "$ROOT_DIR/scripts/wsl-syslog-web.py" --host "$HOST" --port "$PORT" </dev/null >"$LOG_FILE" 2>&1 &
  sleep 0.8
  echo "[OK] 网络实验工作台已在后台启动！"
  echo "  - 实验工作台 : http://127.0.0.1:${PORT}"
  echo "  - 安装与教程 : http://127.0.0.1:${PORT}/docs/"
  echo "  - 运行日志文件: ${LOG_FILE}"
  echo "  - 停止服务命令: sudo bash stop-workbench.sh"
fi
"""

STOP_SH = """#!/bin/bash
# 一键停止可视化网络实验工作台 Web 服务
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT_DIR/scripts/load-lab-env.sh"
PORT="${LAB_WEB_PORT:-8765}"

if command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" >/dev/null 2>&1 || true
fi
pkill -f "wsl-syslog-web.py" >/dev/null 2>&1 || true
echo "[OK] 已停止端口 ${PORT} 上的网络实验工作台服务。"
"""


STANDALONE_README = """# 通用可视化网络实验工作台（Linux & Windows WSL2 便携版）

本压缩包为独立便携版**可视化二/三层与数据中心 Overlay 网络实验工作台**（零第三方 Python `pip` 依赖，解压即用）。支持在单台电脑上通过可视化拓扑画布与内置发流/抓包工具，快速搭建并观测 **LACP 链路聚合、802.1Q VLAN 交换、静态路由 / ECMP 等价多路径、FRR OSPF / BGP 动态路由、2-Spine × 3-Leaf VXLAN 大二层** 等完整实验场景。

---

## 1. 支持环境与前置说明

| 运行平台 | 支持说明 |
|---|---|
| **原生 Linux**（Ubuntu 22.04/24.04、Debian 12、Rocky/RHEL 9） | **开箱即用**。标准发行版内核自带 `team` / `8021q` / `bridge` / `vxlan` / `vrf` 驱动模块，直接运行 `sudo bash install.sh` 即可。 |
| **Windows 10/11 + WSL2**（推荐 Ubuntu 24.04） | **全功能支持**。VLAN、网桥、路由、ECMP、OSPF/BGP、VXLAN 默认直接可用；仅 **LACP (`teamd`)** 因微软官方默认 WSL2 内核未开启 `CONFIG_NET_TEAM`，首次使用 LACP 前需运行一次 `sudo bash scripts/build-wsl-kernel.sh` 编译替换 WSL2 内核（详见第 2.3 节）。 |

---

## 2. 三步快速安装与启动

### 2.1 解压目录

- **原生 Linux**：
  ```bash
  unzip net-workbench-portable.zip
  cd net-workbench
  ```
- **Windows WSL2**：可直接解压到 Windows 任意目录（例如 `D:\\net-workbench`，在 WSL 中对应 `/mnt/d/net-workbench`），或解压到 WSL 内部目录（如 `~/net-workbench`），然后进入 WSL root 终端：
  ```powershell
  wsl -d Ubuntu-24.04 -u root
  ```
  ```bash
  cd /mnt/d/net-workbench   # 按实际解压路径进入
  ```

### 2.2 一键安装系统依赖与环境体检

```bash
# 自动安装 iproute2 / teamd / tcpdump / frr / rsyslog、加载内核模块并输出体检报告
sudo bash install.sh

# 仅执行只读体检（不安装修改任何包）：
sudo bash install.sh --check
```

### 2.3 【仅 Windows WSL2 首次跑 LACP 必看】开启 `CONFIG_NET_TEAM`

若 `install.sh` 提示 **`当前 WSL2 内核未开启 CONFIG_NET_TEAM`**（原生 Linux 用户请跳过）：

```bash
# 在 WSL root 下执行：自动拉取匹配当前内核版本的微软 WSL2 内核源码，开启 team/lacp 模块并输出到 Windows 用户目录
sudo bash scripts/build-wsl-kernel.sh
```

按脚本末尾打印的提示更新 `%USERPROFILE%\\.wslconfig` 后，在 Windows PowerShell 执行 `wsl --shutdown` 重启一次 WSL 即可永久生效。

### 2.4 一键启动与停止工作台

```bash
# 后台启动服务（默认监听 0.0.0.0:8765）
sudo bash start-workbench.sh

# 如需停止服务：
sudo bash stop-workbench.sh
```

打开浏览器访问：
- **可视化实验工作台**：`http://127.0.0.1:8765`
- **图文实操教程页**：`http://127.0.0.1:8765/docs/`

---

## 3. 核心功能与实验教程速览

### 3.1 三套一键预设实验模板（顶栏「快速配置模板」）

1. **🚇 数据中心 VXLAN（`2-Spine × 3-Leaf × 3-Host` · ECMP + VNI 100）**
   - 一键构建 8 节点标准三层 Clos 架构：双 Spine 三层核心、三台 Leaf VTEP（`1.1.1.1` / `2.2.2.2` / `3.3.3.3`）开启双上联 ECMP 四层哈希分流与多 VTEP 头端复制，底部三台同网段主机（`10.100.0.1~3/24`）跨三层大二层直通。
2. **⚡ 二层数据中心（双交换机 LACP Trunk + VLAN 10/20）**
   - 两台交换机通过双线 LACP 聚合 Trunk 互联，下挂 4 台服务器演示同 VLAN 跨机互通与异 VLAN 二层隔离。
3. **🔗 实验 A（`sw ↔ peer` 双线 LACP 聚合 · 32 流负载均衡与断线倒换）**
   - 最小化双机 LACP 对打环境，支持一键拔纤（置 Down）观测秒级收敛与单流/32流哈希对比。

> **防冲突保护**：当环境中已有其他节点时，点击 **`🚀 加载配置并搭拓扑`** 会自动弹出确认框，支持「自动备份旧拓扑并全新搭建」或「保留现有节点并存搭建」。

### 3.2 在线自定义搭建 8 大工具栏（画布下方）

- **Tab 1 节点 (`ip netns`)**：增删改命名空间节点，查看网口、IP 与路由统计。
- **Tab 2 连线 (`veth`)**：任意两节点或宿主机之间拉虚拟网线、改网口名、安全依赖拦截删除。
- **Tab 3 IP / 静态路由 / ECMP**：独立卡片配置接口 IPv4、默认网关 `default`、静态路由及多下一跳权重 ECMP（支持同步开启 `ip_forward=1`）。
- **Tab 4 LACP 聚合 / 网桥**：可视化组装 `teamd` LACP PortChannel 或 Linux Bridge（支持动态增删成员口）。
- **Tab 5 二层 VLAN 与 MAC 表**：配置 Access PVID / Trunk 放行列表、创建 802.1Q 子接口（SVI 单臂路由）、实时查看 FDB MAC 转发表。
- **Tab 6 OSPF / BGP 动态路由**：按命名空间隔离启停 FRR（`zebra`/`ospfd`/`bgpd`），表单化配 OSPF/BGP 邻居或直接执行交互式 `vtysh` 命令。
- **Tab 7 高阶 `ip` 工具箱**：静态 ARP 绑定、创建 VXLAN 隧道（支持多对端 VTEP 逗号分隔）、创建 VRF 路由隔离表、Dummy 环回口、修改 MTU/MAC、`ip rule` 策略路由。
- **Tab 8 Ping 测试**：在任意命名空间发起连通性探测并回显 RTT 明细。

### 3.3 多流发包器、实时速率监控与在线 Wireshark 级抓包

- **多流 UDP 发包器**：可指定源/目的空间、并发流数（如 32 条五元组流）、总发包速率 `pkt/s` 与载荷大小，实时观测 ECMP / LAG 分流比例。
- **在线协议抓包拆解（点击任意监控卡片上的 `🦈 抓包`）**：
  - 支持单网口或节点全网口（`any` 含收发方向与网卡名）实时抓包与 BPF 过滤；
  - 纯内置解码器逐层解析 **LACPDU（8 个状态位明细）、802.1Q/QinQ VLAN、LLDP、STP、ARP/GARP、IPv4/IPv6、ICMP、OSPFv2、BGP-4、TCP/UDP 以及 VXLAN 外层+内层递归拆解**；
  - 支持一键导出标准 `.pcap` 文件供本地 Wireshark 深度留档。

---

## 4. 自定义端口与环境配置（`lab.env`）

如需更改监听端口（默认 `8765`）或自定义保护网卡列表：

```bash
cp lab.env.example lab.env
# 编辑 lab.env 中的 LAB_WEB_PORT=8765 等参数后重启服务：
sudo bash start-workbench.sh
```
"""


STANDALONE_TUTORIAL_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>通用可视化网络实验工作台 — 安装部署与实操教程</title>
  <style>
    :root {
      --navy: #0b2545;
      --blue: #1f6feb;
      --teal: #0e7c66;
      --indigo: #4f46e5;
      --bg: #f4f7fb;
      --card: #ffffff;
      --border: #e2e8f0;
      --ink: #1e293b;
      --muted: #64748b;
    }
    * { box-sizing: border-box; }
    body { margin: 0; background: var(--bg); color: var(--ink); font-family: "Microsoft YaHei", "Segoe UI", sans-serif; line-height: 1.65; }
    main { max-width: 1100px; margin: 0 auto; padding: 24px 18px 64px; }
    .hero {
      background: linear-gradient(135deg, #0b2545 0%, #1d4ed8 55%, #0e7c66 100%);
      color: #fff; padding: 28px 32px; border-radius: 14px;
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 16px;
      box-shadow: 0 8px 22px rgba(11, 37, 69, 0.14);
    }
    .hero h1 { margin: 0 0 8px; font-size: 25px; }
    .hero p { margin: 0; color: #dbeafe; font-size: 14px; max-width: 680px; }
    .btn-go {
      display: inline-block; background: #10b981; color: #fff; text-decoration: none;
      padding: 11px 20px; border-radius: 9px; font-weight: 700; font-size: 14px;
    }
    .btn-go:hover { background: #059669; }
    .toc {
      display: flex; flex-wrap: wrap; gap: 8px; margin: 16px 0 20px;
      background: #fff; padding: 12px 16px; border-radius: 10px; border: 1px solid var(--border);
    }
    .toc a {
      text-decoration: none; color: var(--navy); background: #f1f5f9;
      padding: 5px 12px; border-radius: 6px; font-size: 13px; font-weight: 600;
    }
    .toc a:hover { background: #dbeafe; color: var(--blue); }
    section {
      background: var(--card); border: 1px solid var(--border); border-radius: 12px;
      padding: 20px 24px; margin-bottom: 18px; box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
    }
    h2 { margin: 0 0 12px; font-size: 19px; color: var(--navy); border-left: 4px solid var(--blue); padding-left: 10px; }
    h3 { margin: 16px 0 8px; font-size: 15.5px; color: #0f172a; }
    pre {
      background: #0f172a; color: #e2e8f0; padding: 12px 14px; border-radius: 8px;
      overflow-x: auto; font-family: Consolas, monospace; font-size: 13px; margin: 8px 0 12px;
    }
    code { font-family: Consolas, monospace; background: #eff6ff; color: #1d4ed8; padding: 1px 5px; border-radius: 4px; font-size: 12.5px; }
    pre code { background: none; color: inherit; padding: 0; }
    table { width: 100%; border-collapse: collapse; font-size: 13.5px; margin: 10px 0; }
    th, td { border: 1px solid var(--border); padding: 9px 12px; text-align: left; vertical-align: top; }
    th { background: #f8fafc; color: var(--navy); }
    .tip { background: #ecfdf5; border: 1px solid #a7f3d0; color: #065f46; padding: 10px 14px; border-radius: 8px; font-size: 13.5px; margin: 10px 0; }
    .warn { background: #fffbeb; border: 1px solid #fde68a; color: #92400e; padding: 10px 14px; border-radius: 8px; font-size: 13.5px; margin: 10px 0; }
    .grid-3 { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 14px; margin-top: 10px; }
    .preset-card { border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; background: #f8fafc; }
    .preset-card h4 { margin: 0 0 6px; color: var(--navy); font-size: 15px; }
    .preset-card p { margin: 0; font-size: 13px; color: #475569; }
  </style>
</head>
<body>
<main>
  <div class="hero">
    <div>
      <h1>🛠️ 通用可视化网络实验工作台 — 安装与实操教程</h1>
      <p>零外部 Python 依赖 · 支持原生 Linux 与 Windows WSL2 · 覆盖 LACP 聚合、VLAN 交换、ECMP 路由、OSPF/BGP、VXLAN 大二层与在线报文解码</p>
    </div>
    <a id="openWbBtn" href="/" class="btn-go">🚀 返回实验工作台</a>
  </div>

  <div class="toc">
    <a href="#sec-install">1. 一键安装与启动</a>
    <a href="#sec-presets">2. 三大内置拓扑一键体验</a>
    <a href="#sec-builder">3. 自定义搭建 8 大工具栏</a>
    <a href="#sec-traffic-pcap">4. 发流压测与在线抓包拆解</a>
    <a href="#sec-templates">5. 模板保存导出与回退保护</a>
    <a href="#sec-faq">6. 常见问题排坑 (FAQ)</a>
  </div>

  <section id="sec-install">
    <h2>1. 环境安装与启停（Linux / Windows WSL2 通用）</h2>
    <h3>步骤 1：一键安装依赖并体检</h3>
    <pre><code># 进入解压后的 net-workbench 目录（需 root 或 sudo 权限）：
sudo bash install.sh

# 如需仅做只读环境检查：
sudo bash install.sh --check</code></pre>

    <div class="warn">
      <strong>Windows WSL2 用户提示：</strong>微软默认 WSL2 内核直接支持 VLAN、Bridge、ECMP、OSPF/BGP 与 VXLAN，但默认未编译 <code>CONFIG_NET_TEAM</code>（LACP 聚合驱动）。若体检提示缺少该模块，执行一次 <code>sudo bash scripts/build-wsl-kernel.sh</code>，按脚本末尾提示写入 <code>%USERPROFILE%\\.wslconfig</code> 并在 PowerShell 执行 <code>wsl --shutdown</code> 即可永久开启。原生 Linux 发行版自带该驱动，无需此步骤。
    </div>

    <h3>步骤 2：启动与停止实验台</h3>
    <pre><code># 后台守护启动（默认监听 http://127.0.0.1:8765）
sudo bash start-workbench.sh

# 停止服务
sudo bash stop-workbench.sh</code></pre>
    <p>若默认端口 <code>8765</code> 被占用，复制 <code>cp lab.env.example lab.env</code> 修改其中的 <code>LAB_WEB_PORT</code> 后重新执行 <code>sudo bash start-workbench.sh</code> 即可。</p>
  </section>

  <section id="sec-presets">
    <h2>2. 三大内置实验拓扑一键体验</h2>
    <p>在工作台右上角下拉框选择对应模板并点击 <strong><code>🚀 加载配置并搭拓扑</code></strong>（或直接点击右侧快捷按钮），系统会自动完成底层命名空间创建、连线配 IP、画布自动排布以及监控卡片和发流表单填充：</p>
    <div class="grid-3">
      <div class="preset-card">
        <h4>🚇 数据中心 VXLAN (2-Spine × 3-Leaf × 3-Host)</h4>
        <p>标准三层 Clos 架构：双 Spine 三层 ECMP 转发（MTU 1550），3 台 Leaf 组建 VNI 100（头端复制 + 动态 MAC 学习），3 台主机同处 <code>10.100.0.1~3/24</code> 跨三层二层直通。启动 32 流发包可直观观测双 Spine 50%:50% 负载均摊与旁路主机零泛洪。</p>
      </div>
      <div class="preset-card">
        <h4>⚡ 二层数据中心 (双交换机 LACP Trunk + VLAN)</h4>
        <p><code>sw1 ↔ sw2</code> 通过双线 LACP PortChannel 组建 Trunk 干道透传 VLAN 10/20，两侧 4 台服务器接入不同 Access 口，直观验证同 VLAN 跨交换机互通与异 VLAN 二层隔离。</p>
      </div>
      <div class="preset-card">
        <h4>🔗 实验 A (双机双线 LACP 负载分担与倒换)</h4>
        <p>最精简的 <code>sw ↔ peer</code> 双成员口 LACP 对打模型。对比「32 流五元组哈希均分」与「单流固定走单线」，并在发流时点击成员口 <strong>置 Down</strong> 观测秒级无损切换。</p>
      </div>
    </div>
  </section>

  <section id="sec-builder">
    <h2>3. 在线自定义网络搭建（8 大功能页签）</h2>
    <table>
      <tr><th style="width:210px;">工具栏页签</th><th>核心用途与操作要点</th></tr>
      <tr><td><strong>1. 节点 (Namespace)</strong></td><td>创建、重命名或删除独立的虚拟路由器/交换机/主机节点（<code>ip netns</code>）；顶部总览表可一键跳转配路由或删空节点。</td></tr>
      <tr><td><strong>2. 连线 (veth) 与删口</strong></td><td>在任意两个节点之间拉虚拟网线（自动防同名冲突），支持行内重命名网口与上下游依赖关系安全校验。</td></tr>
      <tr><td><strong>3. IP / 静态路由 / ECMP</strong></td><td>分为两张独立卡片：① 给网口绑 IPv4/掩码；② 添加默认网关 <code>default</code>、普通静态路由或双下一跳 ECMP 路由（勾选「同时开转发」自动启用 <code>ip_forward=1</code>）。</td></tr>
      <tr><td><strong>4. LACP LAG / 网桥</strong></td><td>一键拉起 <code>teamd</code> LACP 聚合口或 Linux 二层交换网桥（<code>bridge</code>），支持在总览表行内动态增删成员口。</td></tr>
      <tr><td><strong>5. 二层 VLAN 与 MAC 表</strong></td><td>为网桥端口配置 <code>Access PVID</code> 或 <code>Trunk VIDs</code>，创建 802.1Q SVI 三层网关口，实时查看交换机动态学习的 MAC 地址转发表（FDB）。</td></tr>
      <tr><td><strong>6. OSPF / BGP 动态路由</strong></td><td>按节点独立拉起 FRR 路由引擎，图形化宣告 OSPF 网段、建立 eBGP/iBGP 邻居，或直接在网页端运行原生 <code>vtysh</code> 交换机命令（如 <code>show ip route</code>）。</td></tr>
      <tr><td><strong>7. 高阶 ip 工具箱</strong></td><td>绑定静态 ARP、创建 <strong>VXLAN 隧道</strong>（对端 VTEP 支持填单个或多个逗号分隔 IP）、创建 VRF 虚拟路由表、Dummy Loopback 口、修改 MTU/MAC、添加 <code>ip rule</code> 策略路由。</td></tr>
      <tr><td><strong>8. Ping 测试</strong></td><td>任选源节点向目标 IP 发起 ICMP 探测，快速验证二/三层连通性、TTL 跳数变化与往返时延。</td></tr>
    </table>
  </section>

  <section id="sec-traffic-pcap">
    <h2>4. 持续发流压测与在线 Wireshark 级抓包解码</h2>
    <ul>
      <li><strong>画布交互技巧</strong>：拖拽节点标题栏任意摆放位置、拖拽空白处平移画布、<code>Ctrl + 滚轮</code> 无级缩放、<code>Ctrl + Z</code> 撤销移动；右下角可拖拽拉高画布高度。</li>
      <li><strong>三态列排序</strong>：所有资源表、抓包表和 Syslog 日志表点击表头均可切换 <strong>原始顺序 (▬) → 升序 (▲) → 降序 (▼)</strong>，支持 IPv4 地址数值大小比较。</li>
      <li><strong>在线抓包拆解</strong>：点击任意接口监控卡片上的 <strong><code>🦈 抓包</code></strong> 按钮即可展开三栏抓包分析器（支持预设过滤按钮如 <code>LACP (0x8809)</code>、<code>VXLAN 隧道(4789)</code>、<code>ARP + ICMP</code>、<code>OSPF + BGP</code>），点击单条报文即可查看逐层协议树与 Hex 十六进制字节对照，或点击 <strong><code>💾 下载 .pcap</code></strong> 保存到本地。</li>
    </ul>
  </section>

  <section id="sec-templates">
    <h2>5. 拓扑快照保存、恢复与防误删保护</h2>
    <ul>
      <li><strong>保存模板</strong>：输入模板名称点击 <code>💾 保存模板</code>，系统会将当前所有节点、连线、网桥/LAG、VXLAN FDB、IP、静态/ECMP 路由、FRR 配置以及画布排版坐标一并保存为 <code>templates/topologies/&lt;名称&gt;.json</code> 与可独立运行的 <code>.sh</code> 脚本。</li>
      <li><strong>自动后悔药快照</strong>：每次点击 <code>🗑️ 一键清空拓扑</code> 或选择「清空原有节点并搭建」前，系统都会自动将旧环境备份为 <code>_auto_backup_before_clear</code>，误清后随时可在「📂 已存模板」一键恢复。</li>
    </ul>
  </section>

  <section id="sec-faq">
    <h2>6. 常见问题排坑 (FAQ)</h2>
    <ul>
      <li><strong>Q1：两台跨路由器的主机配了 IP 还是 Ping 不通？</strong><br>
        请检查：① 中间路由器节点是否已开启 <code>ip_forward=1</code>（在 Tab 3 配路由勾选「同时开转发」或在 Tab 7 点击「一键开启三层路由转发」）；② 两端主机是否配置了指向中间路由器接口 IP（注意不是指向自己接口 IP！）的 <code>default</code> 默认网关或回程路由。</li>
      <li><strong>Q2：为什么 Syslog 里搜不到昨天测试时的历史日志？</strong><br>
        Linux <code>rsyslog</code> 每天凌晨会自动将昨日日志轮转为 <code>/var/log/syslog.1</code>。当搜索无结果时，日志面板会自动弹出提示条，点击其中的「一键同时检索历史轮转日志」即可。</li>
      <li><strong>Q3：VXLAN 大包 Ping（如 <code>ping -s 1472</code>）不通怎么办？</strong><br>
        VXLAN 外层封装会增加 50 字节开销（14B Eth + 20B IP + 8B UDP + 8B VXLAN）。在 Tab 7 将底层 Underlay 物理连线接口的 MTU 调大至 <code>1550</code>（或将内层主机口 MTU 调为 <code>1450</code>）即可满载透传。</li>
    </ul>
  </section>
</main>
<script>
  if (!location.protocol.startsWith('http')) {
    document.getElementById('openWbBtn').href = 'http://127.0.0.1:8765/';
  }
</script>
</body>
</html>
"""


def adapt_web_py(src_text: str) -> str:
    """将 wsl-syslog-web.py 顶栏和提示中的内部研发文档链接替换为独立教程入口，确保零死链"""
    old_nav = (
        '| <a href="/docs/" target="_blank" style="color:#fde68a;text-decoration:none;font-weight:700;">🏠 总导航主页</a> '
        '· <a href="/docs/iproute2-protocols.html" target="_blank" style="color:#7ee0c6;text-decoration:none;font-weight:600;">协议与调试蓝图</a> '
        '· <a href="/docs/teamd-dev-guide.html" target="_blank" style="color:#93c5fd;text-decoration:none;">teamd 二次开发教程</a> '
        '· <a href="/docs/project-status.html" target="_blank" style="color:#93c5fd;text-decoration:none;">进展看板</a>'
    )
    new_nav = (
        '| <a href="/docs/" target="_blank" style="color:#fde68a;text-decoration:none;font-weight:700;">📖 安装与实操教程</a>'
    )
    out = src_text.replace(old_nav, new_nav)
    out = out.replace(
        '<a href="/docs/teamd-dev-guide.html#sec-step5" target="_blank" style="color:#1f6feb;font-weight:600;text-decoration:none;font-size:11.5px;">📖 系统原版找回与日志排坑说明</a>',
        '<a href="/docs/#sec-faq" target="_blank" style="color:#1f6feb;font-weight:600;text-decoration:none;font-size:11.5px;">📖 常见问题与排坑说明</a>',
    )
    out = re.sub(
        r'"# 查看手册 docs/lag-lab\.md[\s\S]*?resume-sonic-vs\.sh"',
        '"# 请先启动目标 Docker 容器 (例如 docker start vs)，再点击刷新接口列表"',
        out,
    )
    return out


def adapt_setup_env_sh(src_text: str) -> str:
    """独立便携包无需检查 src/libteam 子模块，也无需安装 C 编译工具链，安装更快更干净"""
    out = src_text.replace(
        "SONiC LAG/LACP 协议实验与二次开发平台 — 环境诊断报告",
        "通用可视化网络实验工作台 — 环境诊断报告",
    )
    # 精简 apt / dnf 安装列表，去掉重型 C 编译依赖，仅装实验台运行时包
    out = re.sub(
        r"apt-get install -y \\\s+iproute2[^\n]*\n\s+gcc[^\n]*\n\s+libjansson[^\n]*\n\s+libnl-3-dev[^\n]*",
        "apt-get install -y iproute2 libteam-utils tcpdump frr rsyslog python3 curl psmisc ca-certificates",
        out,
    )
    out = re.sub(
        r"dnf install -y \\\s+iproute[^\n]*\n\s+gcc[^\n]*\n\s+jansson-devel[^\n]*",
        "dnf install -y iproute teamd tcpdump frr rsyslog python3 curl psmisc ca-certificates",
        out,
    )
    # 去掉 Git 子模块检查段
    out = re.sub(
        r'info "1/4 检查并初始化 Git 子模块[\s\S]*?info "2/4 安装系统运行时与二次开发编译依赖..."',
        'info "1/3 安装系统运行时依赖包 (iproute2 / teamd / tcpdump / frr / rsyslog)..."',
        out,
    )
    out = out.replace('info "3/4 按需加载', 'info "2/3 按需加载').replace('info "4/4 确保系统', 'info "3/3 确保系统')
    out = re.sub(
        r'# 3\. Git 子模块检查[\s\S]*?# 4\. 核心网络工具\ninfo "4\.',
        '# 3. 核心网络工具\ninfo "3.',
        out,
    )
    out = re.sub(
        r'if \[\[ -x "\$LIBTEAM_PREFIX/bin/teamd" \]\]; then[\s\S]*?fi\n\n# 5\. FRR 动态路由与日志\ninfo "5\.',
        '# 4. FRR 动态路由与日志\ninfo "4.',
        out,
    )
    out = re.sub(
        r'# 6\. 二次开发编译链检查与可选 Docker[\s\S]*?fi\n\necho "----------------------------------------------------------------------"',
        '''# 5. 二/三层与 Overlay 扩展模块 (802.1Q VLAN / Bridge / VXLAN / VRF)
info "5. 二/三层与 Overlay 协议模块 (VLAN / Bridge / VXLAN / VRF)"
for kmod in bridge 8021q vxlan vrf; do
  if [[ -d "/sys/module/$kmod" ]] || modprobe -n "$kmod" >/dev/null 2>&1; then
    ok "内核支持 $kmod 模块"
  else
    warn "未能确认 $kmod 模块状态 (首次创建对应接口时内核将尝试按需加载)"
  fi
done

echo "----------------------------------------------------------------------"''',
        out,
    )
    out = out.replace("sudo bash scripts/setup-env.sh --install", "sudo bash install.sh")
    return out


def write_zip_entry(zf: zipfile.ZipFile, arc_rel_path: str, content_bytes: bytes, executable: bool = False):
    zi = zipfile.ZipInfo(f"{ARCHIVE_ROOT}/{arc_rel_path}")
    zi.date_time = time.localtime()[:6]
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.create_system = 3  # Unix 权限标记，保证 Linux/WSL unzip 后直接保留 +x
    mode = 0o100755 if executable else 0o100644
    zi.external_attr = mode << 16
    zf.writestr(zi, content_bytes)


def to_lf_bytes(text: str) -> bytes:
    return text.replace("\r\n", "\n").encode("utf-8")


def read_repo_text(rel_path: str) -> str:
    full = os.path.join(REPO_ROOT, rel_path)
    with open(full, "r", encoding="utf-8") as f:
        return f.read()


def build_package() -> str:
    os.makedirs(DIST_DIR, exist_ok=True)

    copy_scripts = [
        ("scripts/cmd_logger.py", False),
        ("scripts/net_topo_builder.py", True),
        ("scripts/packet_capture.py", True),
        ("scripts/traffic-gen.py", True),
        ("scripts/lab_config.py", False),
        ("scripts/load-lab-env.sh", True),
        ("scripts/build-wsl-kernel.sh", True),
        ("scripts/lacp-failover-lab.sh", True),
        ("scripts/l2-dc-vlan-lab.sh", True),
        ("scripts/vxlan-dc-lab.sh", True),
    ]

    with zipfile.ZipFile(OUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        # 1. 根目录一键安装、启动、停止脚本 + 配置模板 + 教程 README
        write_zip_entry(zf, "install.sh", to_lf_bytes(INSTALL_SH), executable=True)
        write_zip_entry(zf, "start-workbench.sh", to_lf_bytes(START_SH), executable=True)
        write_zip_entry(zf, "stop-workbench.sh", to_lf_bytes(STOP_SH), executable=True)
        write_zip_entry(zf, "lab.env.example", to_lf_bytes(read_repo_text("lab.env.example")), executable=False)
        write_zip_entry(zf, "README.md", to_lf_bytes(STANDALONE_README), executable=False)

        # 2. 独立网页版安装与使用教程 (不含任何开发日志或内部架构笔记)
        write_zip_entry(zf, "docs/index.html", to_lf_bytes(STANDALONE_TUTORIAL_HTML), executable=False)

        # 3. 实验台核心服务与环境脚本 (净化内部开发死链)
        web_py = adapt_web_py(read_repo_text("scripts/wsl-syslog-web.py"))
        setup_sh = adapt_setup_env_sh(read_repo_text("scripts/setup-env.sh"))
        write_zip_entry(zf, "scripts/wsl-syslog-web.py", to_lf_bytes(web_py), executable=True)
        write_zip_entry(zf, "scripts/setup-env.sh", to_lf_bytes(setup_sh), executable=True)

        for rel_p, is_exec in copy_scripts:
            write_zip_entry(zf, rel_p, to_lf_bytes(read_repo_text(rel_p)), executable=is_exec)

        # 4. 内置预设拓扑模板 (排除 _auto_backup_before_clear 临时备份)
        tpl_dir = os.path.join(REPO_ROOT, "templates", "topologies")
        if os.path.isdir(tpl_dir):
            for fn in sorted(os.listdir(tpl_dir)):
                if fn.startswith("_auto_backup"):
                    continue
                if fn.endswith((".json", ".sh")):
                    rel_p = f"templates/topologies/{fn}"
                    write_zip_entry(
                        zf,
                        rel_p,
                        to_lf_bytes(read_repo_text(rel_p)),
                        executable=fn.endswith(".sh"),
                    )

    return OUT_ZIP


if __name__ == "__main__":
    out = build_package()
    sz_kb = os.path.getsize(out) / 1024.0
    print(f"[OK] 便携版压缩包已生成: {out} ({sz_kb:.1f} KB)")
