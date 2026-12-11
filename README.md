# SONiC 协议栈研究、可视化实验工作台与二次开发工程

本工程用于研究 **SONiC 与 Linux 上的各类网络协议**，不局限于 LAG / LACP：二层的 VLAN、LAG / LACP、M-LAG、STP、LLDP，三层的静态路由 / ECMP、OSPF、BGP，以及 VXLAN / EVPN 等 Overlay 协议都可以在这里研究。工程可以在本地轻量级环境模拟数据中心二/三层网络拓扑，拆解 SONiC 从 CLI、Redis 到 SAI 的协议实现链路，并对开源协议实现做 **源码修改、增量编译、故障倒换测试与在线抓包拆解**。目前完整走通二次开发闭环的是基于 `libteam` / `teamd` 的 LACP（见第 4 节），研究其他协议时可以沿用同样的流程。

工程已完成跨平台去硬编码改造，支持在任意电脑 `git clone` 后运行于 **原生 Linux** 或 **Windows WSL2**，所有环境差异参数统一收敛于根目录配置文件（`lab.env.example` / `lab.env`）。

---

## 1. 跨平台支持与依赖说明（Windows WSL2 vs 原生 Linux）

本项目直接操控 Linux 内核网络虚拟化原语（`ip netns`、`veth`、`bridge vlan_filtering`、`CONFIG_NET_TEAM`、`AF_PACKET`、`Generic Netlink`），仅需考虑 **Linux** 与 **Windows WSL2** 两大平台：

| 维度 | 原生 Linux（Ubuntu 22.04/24.04、Debian 12、Rocky/RHEL 9） | Windows 10/11 + WSL2（推荐 Ubuntu 24.04） |
|---|---|---|
| **支持程度** | **原生全功能（最省心）** | **全功能支持** |
| **内核 `team` 驱动** | 发行版标准内核**自带 `team.ko`**，`modprobe team` 即用，**无需编译内核** *(注：极简云镜像若缺模块，装 `linux-modules-extra-$(uname -r)` 即可)* | **唯一前置差异**：微软官方默认 WSL2 内核未开启 `CONFIG_NET_TEAM`，首次在新电脑部署需执行一次 `scripts/build-wsl-kernel.sh` 替换内核（见第 2.3 节） |
| **Python 依赖** | **零第三方 pip 依赖**（仅用 Python 3.10+ 标准库） | **零第三方 pip 依赖**（仅用 Python 3.10+ 标准库） |
| **系统运行时包** | `iproute2`, `libteam-utils`(`teamd`), `tcpdump`, `frr`, `rsyslog` | 同左（由 `scripts/setup-env.sh --install` 一键安装） |
| **宿主机网卡保护** | 自动探测默认路由出口网卡（如 `ens33` / `enp0s3` / `eno1`）+ `lab.env` 白名单拦截，防止误删管理口 | 自动保护 `lo`、`eth0`、`docker0` 及默认路由口 |
| **发行版路径差异** | 自动探测 `/var/log/syslog`、`/var/log/messages` 或回退 `journalctl`；自动探测 FRR `/usr/lib/frr` 或 `/usr/libexec/frr` | 默认命中 `/var/log/syslog` 与 `/usr/lib/frr` |

---

## 2. 新电脑快速开始（Clone 到完整运行）

### 2.1 克隆仓库（务必包含 Git 子模块）

仓库内的 `src/libteam`、`src/sonic-swss`、`src/sonic-sairedis`、`src/sonic-utilities` 为 Git Submodule：

```bash
git clone --recurse-submodules <你的仓库地址> Sonic
cd Sonic

# 若克隆时忘记加 --recurse-submodules，可随时补拉：
git submodule update --init --recursive
```

> **Windows 用户提示**：既可以把仓库克隆在 WSL 内部路径（如 `~/Sonic`），也可以克隆在 Windows 盘（如 `D:\AI_Proj\Sonic`，在 WSL 内对应 `/mnt/d/AI_Proj/Sonic`）。仓库 `.gitattributes` 已强制所有 `.sh` / `.py` / `.c` / `.h` / `.ac` / `.am` 使用 LF 换行符。

### 2.2 一键安装依赖与环境体检

进入 Linux 终端（或 Windows 下执行 `wsl -d Ubuntu-24.04 -u root`），运行一键初始化脚本：

```bash
# 自动检查子模块、安装 apt/dnf 依赖包、加载内核模块、拉起 rsyslog 并输出完整诊断报告
sudo bash scripts/setup-env.sh --install

# 日常只读体检（不改系统）：
sudo bash scripts/setup-env.sh --check
```

### 2.3 【仅 Windows WSL2 新电脑首次必做】开启 WSL2 内核 `CONFIG_NET_TEAM`

如果 `setup-env.sh` 提示 **`当前 WSL2 内核未开启 CONFIG_NET_TEAM`**（原生 Linux 用户请直接跳过本步）：

```bash
# 1. 在 WSL root 下执行：自动拉取匹配当前版本的微软 WSL2 内核源码，开启 CONFIG_NET_TEAM_MODE_LACP 并编译输出到当前 Windows 用户目录
sudo bash scripts/build-wsl-kernel.sh
```

脚本结束时会自动打印出属于你当前 Windows 账号的 `.wslconfig` 配置段落，按提示写入 `%USERPROFILE%\.wslconfig`，然后在 Windows PowerShell 执行：

```powershell
wsl --shutdown
```

重新打开 WSL 后，再次运行 `sudo bash scripts/setup-env.sh --check` 即可看到全部绿灯 `[OK]`。

### 2.4 启动可视化网络实验工作台

- **Windows 用户**：直接双击根目录 **`start-workbench.bat`**（或在 PowerShell 执行 `.\start-workbench.bat`），会自动唤醒 WSL、后台拉起服务、挂载防空闲休眠保活并打开浏览器；停止可执行 `.\stop-workbench.bat`。
- **原生 Linux / WSL 终端用户**：
  ```bash
  sudo bash start-workbench.sh          # 后台守护启动（支持 --status 查看状态 / --fg 前台启动）
  sudo bash stop-workbench.sh           # 一键停止服务
  ```

然后在浏览器打开：
- **可视化实验工作台**：`http://127.0.0.1:8765`
- **全站文档总导航**：`http://127.0.0.1:8765/docs/index.html`
- **teamd 二次开发实战教程**：`http://127.0.0.1:8765/docs/teamd-dev-guide.html`
- **L2 Protocol 在 DC Switch 中介绍**：`http://127.0.0.1:8765/docs/l2-dc-protocols.html`

工作台内置能力：
- **拓扑画布与配置管理**：可视化创建/修改/删除 `netns` 节点、`veth` 连线、LACP 聚合口、VLAN-aware 网桥（Access/Trunk/PVID）、IP/ECMP 多下一跳路由、VXLAN（含 `2-Spine × 3-Leaf × 3-Host` Clos 预设与多 VTEP 头端复制）、VRF、FRR OSPF/BGP，支持防冲突模板保存/恢复与依赖拦截。
- **流量与故障演练**：内置多流 UDP 发流器（验证 L2/L3/L4 哈希分流）、端口毫秒级 pps 监控、一键链路 Down/Up 断线收敛测试。
- **在线抓包拆解**：无需安装 Wireshark，直接在网页端抓取并逐层解析 **LACPDU（Actor/Partner 状态位）**、802.1Q VLAN、ARP、ICMP、OSPF、BGP、VXLAN（含外层+内层报文递归拆解），支持导出标准 `.pcap`。

### 2.5 独立便携版打包分发（剥离研发文档与源码子模块）

如果只需要将「可视化网络实验工作台」发给其他同事或独立部署到实验服务器（不包含本仓库的 SONiC 研究文档、开发日志与 `src/*` 子模块源码树）：

```bash
python3 scripts/pack-workbench.py
```

生成的 `dist/net-workbench-portable.zip`（约 150 KB）解压后自带 `install.sh`、`start-workbench.sh`、`stop-workbench.sh` 及独立图文实操教程（`README.md` + `docs/index.html`），开箱即用。

---

## 3. 统一配置文件说明（`lab.env`）

所有可能因机器、端口或 Linux 发行版不同而需要调整的参数，均集中在仓库根目录：

- **`lab.env.example`**（已入 Git）：开箱即用的跨平台默认模板（大量采用 `auto` 自动探测）。
- **`lab.env`**（已在 `.gitignore` 忽略）：当某台电脑有特殊端口或路径需求时，复制一份按需修改即可，不会污染 Git 提交：

```bash
cp lab.env.example lab.env
```

### 配置项速查表

| 参数名 | 默认值 | 作用说明 |
|---|---|---|
| `LAB_WEB_HOST` | `0.0.0.0` | Web 实验台监听地址 |
| `LAB_WEB_PORT` | `8765` | Web 实验台监听端口（若本机端口冲突改这里即可） |
| `LIBTEAM_SRC_SUBDIR` | `src/libteam` | 相对于仓库根目录的 `libteam` 源码路径 |
| `LIBTEAM_BUILD_DIR` | `/root/src/libteam` | Linux 原生文件系统的编译缓存目录（避免在 `/mnt/*` 盘跑 autotools） |
| `LIBTEAM_PREFIX` | `/opt/libteam-dev` | 二次开发 `teamd` / `libteam` 的隔离安装目录（不覆盖系统 `/usr/bin/teamd`） |
| `USE_CUSTOM_TEAMD` | `auto` | `auto`：若 `/opt/libteam-dev/bin/teamd` 存在则实验台与脚本自动优先使用；`true`：强制启用；`false`：强制使用系统原版 |
| `SYSLOG_PATH` | `auto` | `auto` 自动探测 `/var/log/syslog` → `/var/log/messages`，均不存在时自动回退 `journalctl` |
| `FRR_BIN_DIR` | `auto` | `auto` 自动适配 Ubuntu/Debian (`/usr/lib/frr`) 与 RHEL/Rocky (`/usr/libexec/frr`) |
| `FRR_USER` / `FRR_VTY_GROUP` | `frr` / `frrvty` | FRR 守护进程运行属主与 vty 用户组 |
| `PROTECTED_HOST_IFACES` | `lo,eth0,docker0` | 宿主机保护网卡列表（逗号分隔），禁止在界面误删或清空 IP |
| `PROTECT_DEFAULT_ROUTE_IFACE` | `true` | 自动将宿主机默认网关出口网卡（如 `ens33`、`enp0s3`、`wlan0`）加入保护 |
| `WSL_KERNEL_SRC_DIR` | `/root/WSL2-Linux-Kernel` | WSL2 内核源码克隆目录（仅 WSL2 用） |
| `WSL_KERNEL_TAG` | `auto` | `auto` 按当前 `uname -r` 自动匹配微软 WSL2 内核 Tag |
| `WSL_KERNEL_OUT` | `auto` | `auto` 自动探测当前 Windows 登录用户的 `%USERPROFILE%\wsl-kernel\bzImage-team` |
| `SONIC_VS_CACHE_DIR` | `/var/tmp/sonic` | 实验 B 下载 `docker-sonic-vs.gz` 的本地缓存目录 |

> **优先级规则**：命令行显式环境变量 > 本机 `lab.env` > 默认模板 `lab.env.example`。Python 侧由 `scripts/lab_config.py` 加载，Shell 侧由 `scripts/load-lab-env.sh` 加载。

---

## 4. 协议栈二次开发工作流（以 `teamd` / `libteam` 为例）

研究其他协议时流程相同：修改对应开源实现的源码，编译后在实验脚本或工作台里验证。

修改 `src/libteam/` 下的 C 源码（例如核心状态机 `src/libteam/teamd/teamd_runner_lacp.c`）后：

```bash
# 1. 首次全量编译并安装到 /opt/libteam-dev：
sudo bash scripts/build-teamd.sh

# 2. 日常修改 .c / .h 后的秒级增量重编（约 2 秒完成）：
sudo bash scripts/build-teamd.sh --fast

# 3. 运行双机双线 LACP 故障倒换实验验证修改：
sudo bash scripts/lacp-failover-lab.sh setup
sudo bash scripts/lacp-failover-lab.sh down1
sudo bash scripts/lacp-failover-lab.sh up1
sudo bash scripts/lacp-failover-lab.sh clean
```

由于 `USE_CUSTOM_TEAMD=auto`，编译完成后**无论是命令行实验脚本还是 Web 实验台（重启一次服务后）都会自动调用你新编译的 `/opt/libteam-dev/bin/teamd` 与 `libteam.so`**；想切回系统原版只需在 `lab.env` 中设 `USE_CUSTOM_TEAMD=false` 即可。

---

## 5. 目录结构与核心文档导航

```text
Sonic/
├── start-workbench.bat / .sh    # 根目录一键启动实验台入口（Windows 双击 .bat / Linux 执行 .sh）
├── stop-workbench.bat / .sh     # 根目录一键停止实验台入口
├── lab.env.example              # 跨平台统一参数配置模板（复制为 lab.env 本地覆盖）
├── README.md                    # 跨平台部署、依赖与配置总说明（本文档）
├── docs/                        # 架构解析与实操手册（均可通过实验台 /docs/<文件名> 在线浏览）
│   ├── index.html               # 全站总导航主页（含推荐路径、分类检索与服务探活）
│   ├── iproute2-protocols.html  # Linux iproute2 协议全景与守护进程调试平台扩展蓝图（工具能力视角）
│   ├── l2-dc-protocols.html/.md # 《L2 Protocol 在 DC Switch 中介绍》产品需求视角：ToR/Leaf/Spine 协议矩阵、A–I 九类清单、自研工作量与优先级
│   ├── teamd-dev-guide.html     # teamd / libteam 二次开发手把手实战教程
│   ├── teamd.html / .md         # SONiC docker-teamd 容器与内部四进程详解
│   ├── swss.html / .md          # SONiC SWSS 架构与消息流详解
│   ├── src-overview.html / .md  # SONiC LAG 业务链源码全景图
│   ├── lag-lab.md               # Lab A (netns) 与 Lab B (docker-sonic-vs) 命令行手册
│   └── project-status.html/.md  # 项目需求、计划与进展看板
├── patches/
│   └── libteam-my-lacp.patch    # libteam 状态机自定义日志二次开发补丁（build-teamd.sh 自动套用）
├── scripts/
│   ├── setup-env.sh             # 跨平台一键环境体检 (--check) 与依赖安装 (--install)
│   ├── pack-workbench.py        # 实验台独立便携版打包脚本（输出 dist/net-workbench-portable.zip）
│   ├── cmd_logger.py            # 控制台命令与输出持久化审计日志模块（写入 logs/console-commands.log）
│   ├── lab_config.py            # Python 端统一配置加载与平台自动探测模块
│   ├── load-lab-env.sh          # Bash 端统一配置加载器
│   ├── wsl-syslog-web.py        # 可视化网络实验工作台主服务（零第三方依赖）
│   ├── net_topo_builder.py      # 拓扑发现、L2/L3/LAG/VXLAN/FRR 编排与模板持久化后端
│   ├── packet_capture.py        # 实时 tcpdump 抓包与 LACP/VLAN/OSPF/BGP/VXLAN 解码器
│   ├── traffic-gen.py           # 多命名空间多流 UDP 发流与吸收器
│   ├── build-teamd.sh           # teamd/libteam 隔离编译脚本（支持 --fast 秒级增量编译）
│   ├── build-wsl-kernel.sh      # WSL2 自定义内核编译脚本（自动识别当前 Windows 用户）
│   ├── lacp-failover-lab.sh     # 双机双线 LACP 持续流量与断线倒换脚本
│   ├── l2-dc-vlan-lab.sh        # 双交换机 LACP Trunk + 多 VLAN 二层数据中心实验脚本
│   └── vxlan-dc-lab.sh          # 2-Spine × 3-Leaf × 3-Host ECMP + VXLAN (VNI 100) 实验脚本
├── templates/topologies/        # Web 工作台保存的自定义拓扑模板
└── src/                         # Git 子模块源码树
    ├── libteam/                 # 上游 libteam + teamd 协议栈源码（LACP 二次开发示例）
    ├── sonic-swss/              # teammgrd / teamsyncd / tlm_teamd / orchagent
    ├── sonic-sairedis/          # SAI Redis 序列化与 syncd
    └── sonic-utilities/         # SONiC CLI 工具集
```
