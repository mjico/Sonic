# LAG/LACP 需求、计划与进展

11 月 18 日讨论落地。基线日期 2026-11-20。这是状态板，不是实验手册。

浏览器打开：`docs/index.html`（全站总导航主页）或 `docs/project-status.html`。

相关：`docs/index.html`、`README.md`、`docs/iproute2-protocols.html`、`docs/teamd-dev-guide.html`、`docs/lag-lab.md`、`docs/lag-lab.xml`、`docs/src-overview.md`、`docs/swss.md`、`docs/teamd.md`、`docs/lag-lacp.pptx`。

状态只用六个：**未开始 / 进行中 / 部分完成 / 已完成 / 暂缓 / 阻塞**。

## 1. 11 月 18 日讨论要点（需求）

讨论原话收录。状态见第 2 节，这里不改口径。

- LAG/LACP 协议 basic
- L2 协议 DC switch use case
- 软件架构
- Option 1：SONiC（Broadcom）架构，二次开发
- Option 2：从 0 开始
- 当前现状：license 类型
- 问题及我们的价值
- 自研栈的目标
  - 协议栈
  - Telemetry / log / Troubleshooting / Alarm
  - 性能 / 收敛时间 / Dimension
  - 测试环境搭建

## 2. 计划及进展

更新日：**2026-11-27**。证据链指向本仓库已有文档与实验脚本。

### 学习与实验

| 项 | 状态 | 说明 / 证据 | 下一步 |
|---|---|---|---|
| 学习 LAG/LACP 协议本身 | 进行中 | 标准文档已收集。结合 Lab A、LACP 故障倒换（`scripts/lacp-failover-lab.sh`）、二层双交换机 LACP Trunk + VLAN 10/20（`scripts/l2-dc-vlan-lab.sh`）及在线 LACPDU 抓包逐位拆解（Actor/Partner 状态位）边做边看。 | 对照 IEEE 802.3ad 标准进一步验证超时边界与冷热切换细节。 |
| 搭建开发测试环境 | 已完成 | 支持 Windows WSL2 与原生 Linux 双平台开箱部署（统一配置 `lab.env.example`、加载器 `scripts/lab_config.py` & `scripts/load-lab-env.sh`、一键体检与依赖安装 `scripts/setup-env.sh`、跨平台 `README.md`），并提供实验台独立便携版打包脚本 `scripts/pack-workbench.py`（一键输出不含开发日志与 `src/*` 源码树的 `dist/net-workbench-portable.zip`，内含 `install.sh` / `start-workbench.sh` / `stop-workbench.sh` 与独立实操教程）。已建成通用可视化网络实验工作台（`scripts/wsl-syslog-web.py`、`scripts/net_topo_builder.py`、`scripts/packet_capture.py`、`scripts/traffic-gen.py`）：含无界缩放/回退与 Clos 纵向分层 SVG 拓扑画布、三大内置实验模板（双机 LACP、`sw1↔sw2` VLAN Trunk、`2-Spine × 3-Leaf × 3-Host` ECMP + VXLAN VNI 100）、统一防冲突模板加载弹窗与命令回显、全站三态列排序与四类资源 CRUD 依赖拦截、VLAN/VXLAN/VRF/OSPF/BGP 配置、多流发流器、实时 pps 监控及在线抓包协议分析。 | 按需维护与随实验演进。 |
| WSL 模拟 LAG/LACP（Lab A） | 已完成 | teamd 2 ports ↔ 2 ports；teamdctl 看协商；支持 Web 工作台一键初始化与多流哈希发流统计。手册 `docs/lag-lab.md`、脚本 `scripts/lacp-failover-lab.sh`。 | — |
| 非典型业务：切换、增加删除 | 部分完成 | 已在 WSL `netns` 环境完成成员口一键 Down/Up 断线倒换、发流秒级收敛观测，以及在 Web 聚合表中动态增删 LAG / Linux 网桥成员口与依赖关系校验。 | 在 Lab B（`docker-sonic-vs`）中继续验证 `teammgrd` / `orchagent` 侧成员增删与切换时序。 |
| 部署 SONiC 的 LAG/LACP（Lab B） | 未开始 | `docker-sonic-vs:latest` 已加载，容器还没起。对应「Sonic docker 运行镜像部署 Todo」。 | 按手册第 6 节起 vs，走 CLI → Redis 整条链。 |

### 架构、代码、License

| 项 | 状态 | 说明 / 证据 | 下一步 |
|---|---|---|---|
| 分析 SONiC 总体业务架构、各 APP 软件架构 | 部分完成 | 容器不是完整清单；swss 是守护进程不是库。见 `docs/src-overview.md`、`docs/swss.md`。 | 补 syncd / SAI 侧和各容器进程表。 |
| Sonic 业务流分析 | 已完成 | CLI → CONFIG_DB → teammgrd → teamd → teamsyncd → PortsOrch → SAI API → ASIC_DB → syncd → Switch。自研 L2 也会采用类似总线；一个还是多个 APP 再分析。 | Lab B 用真实进程把这条链跑通。 |
| 业务链相关 APP 代码 clone / 编译 / 部署运行 | 部分完成 | 已 clone：sonic-utilities、sonic-swss、sonic-sairedis、libteam、yang。已跑通 `src/libteam/teamd/teamd_runner_lacp.c` 协议栈源码修改（补丁持久化于 `patches/libteam-my-lacp.patch`，新机器首次编译自动套用）→ `scripts/build-teamd.sh --fast` 秒级增量编译部署至 `/opt/libteam-dev` → Web 双版本 `teamd` 在线切换与双机 LACP 断线倒换自定义日志验证闭环（实战教程 `docs/teamd-dev-guide.html`）。SONiC 整链容器部署还在研究。 | Lab B 里验证 teammgrd / teamsyncd / orchagent；不编整棵 sonic-buildimage。 |
| 业务链各组件软件架构、消息交互 | 部分完成 | `src-overview.html` 已有「谁连谁」和时序图（含 SAI / syncd / Switch）。 | 按进程补 Redis 表和 netlink 字段。 |
| License 分析 | 暂缓 | 各子模块类型不同。用到的时候再拿出来分析。 | 第一次要二次开发或再分发某个仓库时再拆。 |
| Sonic 开发环境部署（整树） | 已完成 | 已了解整树太大。转向分 APP 开发和部署。 | 维持分 APP，不回头编全量 buildimage。 |

### 路线选择与自研目标

| 项 | 状态 | 说明 / 证据 | 下一步 |
|---|---|---|---|
| Option 1 vs Option 2 优劣势 | 阻塞 | 没有理解现有软件架构的情况下，很难得出结论。 | Lab B + 消息交互补完后再写对比。 |
| 问题及我们的价值 | 进行中 | 讲稿 `docs/lag-lacp.pptx` 有场景和实现方式。尚未收成独立结论。 | 和 Option 对比一起写。 |
| 自研：协议栈 | 未开始 | 目标已记。倾向类似 CLI → DB → 协议进程 → orch → SAI；已输出《`iproute2` 协议全景与守护进程调试平台扩展蓝图》（`docs/iproute2-protocols.html`）明确数据面与控制面演进路线。 | 先吃透 SONiC 这条链。 |
| 自研：Telemetry / log / Troubleshooting / Alarm | 进行中 | 实验工作台已先行落地 Syslog 正则关联追踪（含 `syslog.1` 跨天轮转智能提示）、网口实时 TX/RX pps 监控、在线抓包与多协议分层拆解（LACP/VLAN/OSPF/BGP/VXLAN + 导出 `.pcap`）原型，并在 `docs/iproute2-protocols.html` 规划守护进程调试四大子系统（A/B 对打、`gdbserver` 源码断点、报文×状态×Netlink 三面透视镜、畸形 PDU 注入）；产品侧指标待量化。 | 看 SONiC `tlm_teamd`、`STATE_DB`、pmon/telemetry 怎么做再收敛正式方案。 |
| 自研：性能 / 收敛时间 / Dimension | 未开始 | 目标已记，无数字门槛。 | 利用现有发流器 + 实时抓包时间戳测切换收敛，再写 Dimension。 |
| 扩展：LLDP、M-LAG、BGP EVPN Multi-Homing | 进行中 | **M-LAG 与 DC L2 协议全景已于 11 月 27 日正式纳入专项任务**（见下方第 2.5 节）。仓库已有 `src/sonic-swss/mclagsyncd/*`、`orchagent/mlagorch.cpp` 及 L2 协议全景矩阵底稿（`docs/iproute2-protocols.html`）。 | 补拉 `sonic-iccpd` 与 `sonic-mclag.yang`，推进 M-LAG 原理、Use Case List 与四视图架构分析。 |

### 2.5 11 月 27 日新增专项任务分配与排期（Owner: Hu Hao）

按「协议领域知识 / SONiC 协议实现 / 协议开发工具实践」三大模块承接，结合现有沉淀评估完成度并按 **Phase 1 → Phase 2 → Phase 3** 推进：

| 排期 | 模块 / 子项 | 任务内容 | 目标交付物 | 状态 | 当前基础与待补缺口（下一步动作） |
|---|---|---|---|---|---|
| **Phase 1（优先）** | 协议开发工具实践 · 测试环境基础 | LAG/M-LAG 测试环境设计及搭建：<br>1. 如何在 x86 环境上模拟多设备 Instance 的路由 LACP 协议交互场景 | x86 多设备 Instance 路由 LACP（及 M-LAG）测试环境方案与实测模板 | 部分完成 | **已有 75% 底座**：已在单机多 `netns` + `teamd` + `FRR(OSPF/BGP)` 跑通三层 Routed LAG 交互（`lag-route` 模板与 Web 实验台），且已备好 `docker-sonic-vs` 镜像。<br>**下一步**：① 固化多路由器节点 Routed PortChannel + BGP/OSPF 标准实验模板与设计说明；② 在 x86 拉起 **2 台及以上 `docker-sonic-vs` 容器实例**通过 `veth` 互联，实测容器级多设备 Routed LACP 与双 ToR M-LAG 交互。 |
| **Phase 1（并行）** | 协议领域知识 · LAG/M-LAG | DC-Switch 中主要部署哪些 L2 Protocol 及作用介绍 | 《L2 Protocol 在 DC Switch 中介绍》 | 部分完成 | **已有 50% 底稿**：`docs/iproute2-protocols.html` 已有 L2 协议矩阵及 VLAN Trunk / Spine-Leaf VXLAN 场景。<br>**下一步**：按 DC Switch（ToR / Leaf / Spine）分层视角收口专题文档，讲清 LLDP、VLAN/QinQ、STP/RSTP 防环兜底、LAG/M-LAG 双活接入、PFC/无损以太及向 EVPN Multi-Homing 演进的定位与协作关系。 |
| **Phase 1（并行）** | 协议领域知识 · LAG/M-LAG | LAG/M-LAG 协议基础及 DC-Switch 中作用 | ① 《LAG/M-LAG 协议基础介绍》<br>② 《LAG/M-LAG Use case List》 | 部分完成 | **已有 60% 基础**：LAG/LACP 状态机、哈希与倒换已完成（`docs/lag-lacp.pptx` + 抓包实测）。<br>**下一步**：① 补齐 **M-LAG 协议核心机制**（Peer-Link、Keepalive 双主检测、ICCP 状态同步、虚拟 System-ID 欺骗、MAC/ARP 同步、单边故障防环隔离）；② 输出完整 **Use Case List**（服务器双上联 Active-Active、跨机二层聚合、三层 Routed PortChannel、Anycast VTEP + M-LAG 协同、各类断纤/整机宕机倒换场景）。 |
| **Phase 2（核心）** | Sonic 协议实现 · L2 Protocol | Sonic LACP/M-LAG 协议栈组件架构详解 | 《LACP/M-LAG 组件代码深度分析》，包含：<br>`#1 Structure Model`<br>`#2 Runtime Model`<br>`#3 Dependency Model`<br>`#4 Deployment Model` | 部分完成 | **已有 55% 基础**：LACP 侧代码职责、消息时序与 `docker-teamd` 容器结构已拆解（`src-overview.html` / `swss.html` / `teamd.html`），`sonic-swss` 内已含 `mclagsyncd` 与 `mlagorch.cpp`。<br>**下一步**：① 补拉 `sonic-iccpd` 源码，打通 `iccpd ↔ mclagsyncd ↔ mlagorch / fdborch ↔ SAI` 链路；② 严格按 **4 大标准架构模型**（静态结构、运行态事件流/时序、编译与运行期依赖、多容器部署拓扑）统一重构输出深度报告。 |
| **Phase 3（收口）** | Sonic 协议实现 · L2 Protocol | LACP/M-LAG 管理模型（Yang/gNMI/SNMP） | 《LACP/M-LAG 的管理模型介绍》 | 未开始 | **已有线索**：仓库已备 `src/yang/sonic-portchannel.yang` 及 CLI `lacp.py`。<br>**下一步**：在 Phase 2 摸清底层 Redis 表项（`CONFIG_DB` / `STATE_DB` / `COUNTERS_DB`）后自下而上梳理北向三通道：① Native YANG（`sonic-portchannel` / `sonic-mclag`）与 OpenConfig YANG（`openconfig-lacp` / `openconfig-interfaces` / `openconfig-mclag`）映射；② `sonic-mgmt-framework`（translib）+ `gNMI` 读写与 Telemetry 订阅流；③ `sonic-snmpagent` 中 IEEE 802.3ad MIB（`dot3adAgg*`）与 IF-MIB 实现。 |

## 3. 当前结论（到 2026-11-27）

- 协议学习走实践，不先通读标准。
- 最小验证用 WSL + teamd，不编整棵 SONiC；已建成统一门户（`docs/index.html`）与通用可视化网络实验工作台（覆盖拓扑编排、模板持久化、双版本 `teamd` 在线切换、L2 VLAN/LAG、L3 静态路由/ECMP/OSPF/BGP、`2-Spine × 3-Leaf` VXLAN 大二层、发流与在线抓包拆解），并支持通过 `scripts/pack-workbench.py` 一键打成纯净便携压缩包对外独立部署。
- SONiC PortChannel 控制面走 Redis 总线；teamd 只覆盖 Linux 侧 LACP，配置和芯片不在 teamd 容器。
- Option 1 / Option 2 先不拍板。
- License 用到再拆。

## 4. 变更记录

| 日期 | 改了什么 |
|---|---|
| 2026-11-20 | 建页。把 11 月 18 日需求与仓库真实进度对齐：Lab A 已完成；Lab B / 非典型业务未开始；架构与 clone 部分完成；Option 对比阻塞；License 暂缓。 |
| 2026-11-23 | 更正：teamsyncd 部署在 teamd 容器，不在 swss 容器（依据 sonic-buildimage supervisord 模板）。已改 swss、teamd、src-overview 页和 PPT 脚本；teamd 页新增“和容器外怎么交互”一节。 |
| 2026-11-25 | 建成 WSL 通用网络实验工作台（`scripts/wsl-syslog-web.py` + `scripts/net_topo_builder.py`）：新增无界平移缩放 SVG 实时拓扑画布（含 `Ctrl+Z` 布局回退与连通拓扑分组过滤）、多空间多流 UDP 发流器（`scripts/traffic-gen.py`）、LACP 故障倒换脚本（`scripts/lacp-failover-lab.sh`）、二层 VLAN-aware 网桥 Access/Trunk/802.1Q/FDB 及双交换机模板（`scripts/l2-dc-vlan-lab.sh`）、按 `netns` 隔离的 FRR OSPF/BGP 动态路由面板，以及高阶 `ip` 工具箱（ECMP 多下一跳、ARP、VXLAN、VRF、`ip rule` 策略路由）。 |
| 2026-11-26 | 完善实验工作台运维与排障闭环：① 支持自定义拓扑模板保存/加载恢复（含画布排版状态与底层重建命令完整回显）及带自动备份的一键清空；② 在节点、连线、IP/ECMP 路由、LAG/网桥四个 Tab 页顶部新增元素总览表，支持行内修改/重命名/成员动态增删/删除及上下游依赖关系拦截提示；③ 在接口状态监控中新增实时抓包与多协议深度拆解模块（`scripts/packet_capture.py`，支持单口与 `any` 汇总抓包、BPF 协议快筛、LACP/VLAN/ARP/ICMP/OSPF/BGP/VXLAN 逐层解析、Hex 对照及标准 `.pcap` 导出）。 |
| 2026-11-26 | 打通 `teamd` 协议栈二次开发与跨平台可移植性改造：① 完成 `teamd_runner_lacp.c` 自定义状态机日志改造（补丁归档 `patches/libteam-my-lacp.patch`）、增量编译（`scripts/build-teamd.sh --fast`）与故障倒换验证闭环，沉淀在线实战教程 `docs/teamd-dev-guide.html`；② 建立跨平台统一配置体系（`lab.env.example`、`scripts/lab_config.py`、`scripts/load-lab-env.sh`），自动适配原生 Linux 与 Windows WSL2（Syslog/journalctl、FRR 路径、默认路由网卡保护、`.gitattributes` LF 约束），新增一键环境体检脚本 `scripts/setup-env.sh` 及 `README.md`。 |
| 2026-11-27 | 全站导航收口、协议调试蓝图、Clos VXLAN 模板与独立便携包构建：① 新建全站总导航门户 `docs/index.html`（支持学习路径指引、分类筛选、实验台在线探活）并打通全部文档顶栏与 Web 服务 `/docs/`、`/README.md`、`.pptx` 直读路由；② 输出《Linux `iproute2` 协议全景与守护进程调试平台扩展蓝图》（`docs/iproute2-protocols.html`，规划 L2/L3/Overlay 矩阵与守护进程 A/B 对打、`gdbserver` 断点、三面透视镜、畸形帧注入四大调试子系统）；③ 持久化归档 `libteam` 状态机二次开发补丁 `patches/libteam-my-lacp.patch`（`scripts/build-teamd.sh` 支持首次自动打补丁），新增 `teamd` 自编译版/系统原装版进程级实时标识与 Web 一键切换开关、`syslog.1` 跨天轮转一键重查，同步完善 `teamd-dev-guide.html` 与 `teamd.html`/`teamd.md` 双版本找回及排坑章节；④ 重构静态路由/ECMP 独立配置卡片（独立节点与出接口选择器、联动开启转发）并入库 `lag-route` 实验模板，同时为全站 6 张数据表格统一增加三态列点击排序（原始矩形 `▬` / 递增 `▲` / 递减 `▼`，支持 IPv4 数值与自然序号排序）；⑤ 内置数据中心「`2-Spine × 3-Leaf × 3-Host` 跨三层 ECMP + VXLAN 大二层互通（VNI 100）」预设模板（`scripts/vxlan-dc-lab.sh` 与 `templates/topologies/preset-vxlan-vni100.*`，支持多 VTEP 头端复制 FDB 导入导出与双 Spine 四层哈希分担）、修复 Ubuntu `iproute2` 在 VXLAN 下输出裸词 `fan-map` 导致拓扑连线解析失败的兼容性缺陷，并打通顶栏「加载配置并搭拓扑」统一清空备份/冲突检测弹窗与 SVG 上下分层 Clos 纵向 S 曲线及多 VTEP VXLAN 总线可视化；⑥ 新增实验台独立便携版构建脚本 `scripts/pack-workbench.py`（一键输出 `dist/net-workbench-portable.zip`，剔除全部开发文档、开发日志与 `src/*` 源码子模块，强制 LF 换行与 Unix `+x` 权限位，内置 `install.sh` / `start-workbench.sh` / `stop-workbench.sh` 及独立安装实操教程 `README.md` + `docs/index.html`）；⑦ 录入 11 月 27 日新增专项任务表（Owner: Hu Hao，涵盖 DC-Switch L2 协议全景、LAG/M-LAG 基础与 Use Case List、YANG/gNMI/SNMP 管理模型、LACP/M-LAG 四视图架构深度分析及 x86 多 Instance 路由 LACP 环境设计），完成现有沉淀对齐与三阶段排期。 |

下次更新：只改第 2 节对应行的状态、说明、下一步，并在本表加一行日期。不要另开一份进度文档。
