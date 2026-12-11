# L2 Protocol 在 DC Switch 中介绍

**定位**：回答「开发一个数据中心交换机的软件部分，L2 协议部分应该包括哪些」。
**视角**：产品视角（DC 角色 × 协议必要性 × 自研工作量），不是 `iproute2` 命令能力视角。
**证据口径**：文中每一条「SONiC 落点」都是本仓库真实存在、已 grep 确认的文件路径；查不到的一律标注 **待确认**，不写成「已支持」。

基线日期 2026-11-30。对应 `docs/project-status.md` 第 2.5 节 Phase 1 任务「DC-Switch 中主要部署哪些 L2 Protocol 及作用介绍」。

相关：`docs/index.html`（总导航）、`docs/iproute2-protocols.html`（内核命令视角 L2 矩阵，本文档附录 A 与之对照）、`docs/src-overview.md`、`docs/swss.md`、`docs/teamd.md`。

网页版：`docs/l2-dc-protocols.html`。

---

## 1. 先划边界：「L2 协议部分」实际是 4 层

只报协议名会失焦。从代码看，DC 交换机的 L2 软件部分由四层构成，每层的自研难度和可复用程度完全不同：

| 层 | 内容 | 本仓库落点 | 自研难度 |
|---|---|---|---|
| ① L2 转发机制 | 帧格式 / MTU / Jumbo、MAC 学习与老化、泛洪控制、MAC move 抑制 | `fdbsyncd/`、`orchagent/fdborch.cpp`、`orchagent/macmoveguard.h` | 中（依赖 SAI 能力） |
| ② L2 协议状态机 | VLAN、STP、LACP、M-LAG/ICCP、LLDP、MACsec/MKA | `cfgmgr/*mgrd`、`teamsyncd/`、`mclagsyncd/`、`src/libteam/` | **高（核心价值所在）** |
| ③ L2 over L3 Overlay | VXLAN / EVPN / NVGRE / Geneve | `cfgmgr/vxlanmgr.cpp`、`orchagent/vxlanorch.cpp`、`orchagent/evpnmhorch.h`、`orchagent/vnetorch.cpp`、`orchagent/nvgreorch.h` | 高（EVPN 尤甚） |
| ④ L2 防护与可观测 | Storm Control、Port Isolation、CoPP、sFlow/Mirror、BFD | `orchagent/aclorch.cpp`、`copporch.cpp`、`isolationgrouporch.h`、`pbhorch.h`、`sfloworch.cpp`、`bfdorch.cpp` | 低-中（多为 SAI 属性下发） |

**关键判断**：第 ② 层是「协议栈」真正的战场，也是 Option 1（基于 SONiC 二次开发）vs Option 2（从 0 开始）的分水岭。第 ①③④ 层在两种路线下工作量差别不大，因为它们大部分是「配置翻译 + SAI 属性下发」，而不是协议状态机。

---

## 2. ToR / Leaf / Spine × 协议必要性矩阵

同一套软件跑在三种角色上，L2 协议需求差别很大。这张表是「软件应该编译进什么」的决策依据，不是「标准里有什么」。

| 协议 / 机制 | ToR（接入） | Leaf（汇聚） | Spine（核心） | 说明 |
|---|---|---|---|---|
| **VLAN 802.1Q**（Access/Trunk/PVID） | ✅ 必选 | ✅ 必选 | ⬜ 通常不用 | Spine 是纯 L3 转发，无 VLAN 语义 |
| **FDB / MAC 学习老化** | ✅ 必选 | ✅ 必选 | ⬜ 不用 | Spine 不做二层转发 |
| **LACP 802.1AX** | ✅ 必选 | ✅ 必选 | ✅ 必选 | 三角色都需要上行/下行聚合 |
| **M-LAG / ICCP** | ✅ 必选 | 🔶 可选 | ⬜ 不用 | 双 ToR 双活接入的核心 |
| **LLDP 802.1AB** | ✅ 必选 | ✅ 必选 | ✅ 必选 | 布线校验与拓扑自动发现 |
| **STP / RSTP** | 🔶 兜底 | ⬜ 关闭 | ⬜ 关闭 | 现代 Clos 无环，STP 只防误接线 |
| **MSTP / PVST+** | 🔶 兼容存量 | ⬜ 不用 | ⬜ 不用 | 只为对接传统企业网 |
| **IGMP/MLD Snooping** | ✅ 必选 | 🔶 可选 | ⬜ 不用 | 组播业务（视频/AI 训练分发）才要 |
| **Storm Control** | ✅ 必选 | 🔶 建议 | ⬜ 不用 | 服务器侧故障风暴的第一道闸 |
| **PFC 802.1Qbb + ETS 802.1Qaz**（DCB 无损以太） | 🔶 RoCE/AI 训练才要 | 🔶 同左 | 🔶 同左 | 见 §3-I；一旦开启必须同时做 PFC Watchdog |
| **Port Isolation / PVLAN** | ✅ 必选 | ⬜ 不用 | ⬜ 不用 | 同 VLAN 内租户互访禁止 |
| **MACsec 802.1AE** | ⬜ 少见 | 🔶 DCI 边界 | 🔶 DCI 边界 | 跨机房/跨楼光纤线速加密 |
| **VXLAN** | ✅ VTEP | ✅ VTEP | ⬜ 仅 Underlay | Spine 只跑 IP，不碰 VTEP |
| **EVPN（Type-2/3/5）** | 🔶 | ✅ 必选 | 🔶 Reflector | 控制面在 Leaf/RR，ToR 视架构 |
| **EVPN Multi-Homing（Type-1/4）** | 🔶 替代 M-LAG | 🔶 | ⬜ | 标准化双活，趋势 |
| **PBH 策略哈希** | 🔶 | ✅ 必选 | ✅ 必选 | VXLAN 外层熵不足时靠内层哈希 |
| **CoPP 控制面限速** | ✅ 必选 | ✅ 必选 | ✅ 必选 | **所有角色都不能省**，见 §4.3 |
| **BFD** | 🔶 | ✅ 必选 | ✅ 必选 | L3 快速故障检测 |
| **sFlow / Mirror** | ✅ 必选 | ✅ 必选 | 🔶 | 可观测性基线 |

图例：✅ 必选 · 🔶 可选/视场景 · ⬜ 通常不用

**由此得出的架构结论**：不存在「一个 L2 协议全集」。合理做法是**按角色裁剪 profile**（ToR / Leaf / Spine 三套 feature set），而不是一次性把所有协议都做进一个二进制。这一点对自研栈的模块划分影响很大。

---

## 3. 协议清单与 SONiC 落点

### A. VLAN 域划分 — P0

| 协议 | 标准 | DC 作用 | 本仓库落点 |
|---|---|---|---|
| VLAN Access / Trunk / PVID | 802.1Q | ToR 多租户隔离 | `src/sonic-swss/cfgmgr/vlanmgr.cpp` → `orchagent/portsorch.cpp` |
| QinQ 双层标签 | 802.1ad | DCI / 专线透传（S-Tag `0x88a8`） | 实验台已支持（`proto 802.1ad`），**SWSS 侧未见** |
| VLAN 子接口 | — | Routed subinterface | `src/sonic-swss/lib/subintf.cpp` |
| Port Isolation / PVLAN | 802.1Q 扩展 | 同 VLAN 内服务器互访禁止 | `src/sonic-swss/orchagent/isolationgrouporch.h` |
| MVRP 动态 VLAN 注册 | 802.1ak | DC 基本不用 | 无 |

**读码结论 A-1**：SONiC **没有独立的 `VlanOrch` 类**。

- `vlanmgrd` 只做两件事：CONFIG_DB→APPL_DB 翻译，以及建内核 `Bridge`。
  - `cfgmgr/vlanmgr.cpp:19` `#define DEFAULT_MTU_STR "9100"`
  - `cfgmgr/vlanmgr.cpp:96` `IP_CMD + " link set " + DOT1Q_BRIDGE_NAME + " mtu " + DEFAULT_MTU_STR`
  - `cfgmgr/vlanmgr.cpp:113`（注释形态保留）`ip link set Bridge type bridge no_linklocal_learn 1`
- 真正的 SAI VLAN / VLAN_MEMBER 编程全在 `orchagent/portsorch.cpp`：
  - `portsorch.h:270-272` `addVlanMember()` / `removeVlanMember()` / `isVlanMember()`
  - `portsorch.h:432` `doVlanMemberTask(Consumer &consumer)`
  - `portsorch.h:443` `removeDefaultVlanMembers()`
  - `portsorch.h:107` `struct VlanMemberUpdate`

`PortsOrch` 已经是巨型类，VLAN、LAG、Port、Bridge、Gearbox 逻辑全塞在一起。**自研时这是明确的重构点**：把 VlanOrch 独立出来，否则 VLAN 与 LAG 的成员关系变更时序会很难推理。

### B. 链路聚合与双活 — P0（LACP 已在本项目打通）

| 协议 | 标准 | DC 作用 | 本仓库落点 |
|---|---|---|---|
| 静态 LAG | — | 哑对端（部分服务器/存储） | `teamd` 的 `roundrobin` / `broadcast` runner |
| **LACP** | 802.1AX（原 802.3ad） | 服务器双上联、ToR↔Leaf 上行 | `src/libteam/teamd/teamd_runner_lacp.c`（已二次开发，补丁 `patches/libteam-my-lacp.patch`） |
| LAG 哈希 / PBH | — | L2/L3/L4 分流、隧道内层哈希 | `src/sonic-swss/orchagent/pbhorch.h` |
| **M-LAG / vPC** | ICCP RFC 7275 | 双 ToR 双活、消除 STP 阻塞口 | `src/sonic-swss/mclagsyncd/mclaglink.cpp` + `orchagent/mlagorch.h`（`class MlagOrch`） |
| **EVPN Multi-Homing** | RFC 7432 Type-1/Type-4 | M-LAG 的标准化替代（ESI + DF 选举） | `src/sonic-swss/orchagent/evpnmhorch.h`（`class EvpnMhOrch`） |
| DualToR / Mux | — | 云厂商双 ToR 冗余 | `src/sonic-swss/orchagent/muxorch.h` |

**M-LAG 必须讲透的 6 个机制**（对应状态板 Phase 1 待补缺口）：

1. **Peer-Link** — 跨设备同步通道，承载 ICCP 报文与 BUM 流量兜底转发
2. **Keepalive 双主检测** — Peer-Link 断裂时防止两台设备都认为对端死了而双活抢流量
3. **ICCP 状态同步**（RFC 7275）— MAC/ARP/STP 状态跨机复制
4. **虚拟 System-MAC 欺骗** — 让服务器看到的是一台交换机，LACP 才能协商成功
5. **MAC/ARP 同步** — 单边故障倒换时避免重新学习导致流量黑洞
6. **单边故障防环隔离** — 故障侧必须停止 Distributing，否则形成环路

**缺口 B-1**：`sonic-iccpd` 未 clone。`iccpd ↔ mclagsyncd ↔ mlagorch/fdborch ↔ SAI` 这条链断在第一环，Phase 2 的四视图分析无法闭环。按 `docs/swss.html` 第 1 节 FEATURE 表，`iccpd` 是独立容器（`docker-iccpd`），不在 swss 容器内。

### C. 环路防护与生成树 — P1（DC 只做兜底）

| 协议 | 标准 | 本仓库落点 |
|---|---|---|
| STP / RSTP | 802.1D / 802.1w | `cfgmgr/stpmgr.cpp` + `orchagent/stporch.h`（`class StpOrch`） |
| **PVST+**（Cisco 兼容） | 私有 | `cfgmgr/stpmgr.h:54` 枚举 `L2_PVSTP`；`stpmgr.h:180-181` `portfast` / `uplink_fast` 注释标注 `// PVST only` |
| **MSTP** | 802.1s | `stpmgr.h` 枚举 `L2_MSTP`；消息体 `STP_MST_GLOBAL_CONFIG_MSG`(`:203`) / `STP_MST_INST_CONFIG_MSG`(`:213`) / `STP_MST_INST_PORT_CONFIG_MSG`(`:221`) |
| BPDU Guard / Root Guard | — | `stpmgr.h:176` `root_guard`、`:178` `bpdu_guard`、`:179` `bpdu_guard_do_disable` |
| 桥/端口定时器 | — | `stpmgr.h:143-145` `forward_delay` / `hello_time` / `max_age` |
| ERPS G.8032 | — | 仓库内**无** |
| UDLD / DLDP（单通光纤） | — | 仓库内**无**（DC 有一定价值，见 §6 缺口） |
| Loopback Detection | — | 仓库内**无** |

**读码结论 C-1（本文档最重要的一条）**：SONiC 的 **STP 协议状态机不在 `sonic-swss` 里**。

```
cfgmgr/stpmgr.cpp:69    stpd_fd = -1;
cfgmgr/stpmgr.cpp:219   sendMsgStpd(STP_BRIDGE_CONFIG, sizeof(msg), (void *)&msg);
cfgmgr/stpmgr.cpp:398   sendMsgStpd(STP_VLAN_CONFIG, len, (void *)msg);
cfgmgr/stpmgr.cpp:491   sendMsgStpd(STP_MST_GLOBAL_CONFIG, sizeof(msg), (void *)&msg);
cfgmgr/stpmgr.cpp:544   sendMsgStpd(STP_VLAN_PORT_CONFIG, sizeof(msg), (void *)msg);
cfgmgr/stpmgr.cpp:753   sendMsgStpd(STP_PORT_CONFIG, len, reinterpret_cast<void *>(msg));
```

`stpmgrd` 只是**配置翻译器**：订 CONFIG_DB，把配置打包成 `STP_IPC_MSG`（`stpmgr.h:100`）经 socket 发给一个**外部 `stpd` 守护进程**，真正的 BPDU 收发、端口状态机、根桥选举都在 `stpd` 里。这个 `stpd` 在本仓库四个子模块（`libteam` / `sonic-swss` / `sonic-sairedis` / `sonic-utilities`）中**都找不到**；按 `docs/swss.html` 第 1 节 FEATURE 表，`stp` 是独立容器。

**对比 LACP**：LACP 状态机在 `libteam`（LGPL 开源、本项目已改通并做过故障倒换验证），STP 状态机在外部 `stpd`（源码不在手上）。**两者自研难度完全不同量级**——这是 Option 1 vs Option 2 评估中容易被忽略的一条。

同时注意 SONiC 支持 `L2_PVSTP`（Per-VLAN STP，Cisco 兼容）与 `L2_MSTP` 两种模式，而 Linux 内核原生 bridge 只有单实例 STP，社区 `mstpd` 才提供 MSTP。自研若要 PVST+，等于要从零写 per-VLAN 实例状态机。

### D. 二层发现 — P1

| 协议 | 标准 | DC 作用 | 落点 |
|---|---|---|---|
| **LLDP** | 802.1AB | 布线校验、拓扑自动发现、DCBX 能力协商载体 | `docker-lldp` 容器（`lldpd`） |
| CDP | Cisco 私有 | 对接存量 Cisco 设备 | 待确认 |

**缺口 D-1**：`sonic-lldp` 未纳入本仓库子模块。`docs/iproute2-protocols.html:446` 已规划 `lldpcli show neighbors -f json` 探针，但目前只是规划，无实现对照。

LLDP 在 DC 的实际价值常被低估：它是**唯一能在装机阶段自动验证「这根线是不是插对了口」的协议**，也是 M-LAG / EVPN MH 判断物理邻居的基础。自研栈应把它当 P1 而非可选。

### E. 二层组播 — P2（**待确认**）

| 协议 | 标准 | DC 作用 |
|---|---|---|
| IGMPv2/v3 Snooping | RFC 3376 | 组播流量按端口裁剪，避免泛洪 |
| MLD Snooping | RFC 4541 | IPv6 组播 |
| IGMP Querier | — | 无路由器时维持组成员关系 |
| Fast-Leave | — | 快速离开，减少无效流量 |

**读码结论 E-1（重要，避免误写）**：`igmp_snooping` / `IGMP_SNOOPING` / `mld_snooping` 在 `src/sonic-swss` 与 `src/sonic-utilities` 中**均为零命中**（grep 全仓验证）。

即：这两个 submodule 快照里没有组播侦听的配置处理逻辑。落点在别的仓库（可能是 `sonic-buildimage` 的其他组件），或依赖 SAI/芯片默认行为。**在任何对外材料中不得写成「SONiC 已支持 IGMP Snooping」**，需先查 `sonic-buildimage` 全树确认。

### F. 二层安全与准入

| 协议 / 机制 | 标准 | 本仓库落点 | 状态 |
|---|---|---|---|
| **MACsec + MKA** | 802.1AE / 802.1X-2020 | `cfgmgr/macsecmgr.cpp` + `orchagent/macsecorch.h`（`class MACsecOrch` / `MACsecOrchContext`，依赖 `wpa_supplicant`） | ✅ 已确认 |
| **Storm Control** | — | 完整链路已验证，见下 | ✅ 已确认 |
| **CoPP 控制面限速** | — | `orchagent/copporch.cpp` + `cfgmgr/coppmgr.cpp` | ✅ 已确认 |
| Port Security（MAC 数量限制） | — | 仓库内未见 | ⬜ 待确认 |
| DHCP Snooping + Option 82 | — | 不在 swss；DHCP 走独立 `dhcp_relay` 容器（`tests/mock_tests/copp_cfg.json:94` 有 `dhcp_relay` trap 组） | ⬜ 待确认 |
| Dynamic ARP Inspection | — | 仓库内未见 | ⬜ 待确认 |
| IP Source Guard | — | 仓库内未见 | ⬜ 待确认 |
| 802.1X NAC | — | 接入层多用，DC 内少见 | ⬜ 不做 |

**Storm Control 完整链路（已逐段验证）**：

```
CLI    src/sonic-utilities/config/main.py:961  storm_control_set_entry(port_name, kbps, storm_type, namespace)
       src/sonic-utilities/config/main.py:974  config_db.get_entry('PORT_STORM_CONTROL', key)
                ↓
CONFIG_DB      PORT_STORM_CONTROL | <port> | <storm_type>  { "kbps": ... }
                ↓
orchagent      → SAI policer
       src/sonic-swss/tests/test_storm_control.py:135-139
         SAI_PORT_ATTR_BROADCAST_STORM_CONTROL_POLICER_ID
         SAI_PORT_ATTR_FLOOD_STORM_CONTROL_POLICER_ID       (unknown-unicast)
         SAI_PORT_ATTR_MULTICAST_STORM_CONTROL_POLICER_ID
```

支持三类：`broadcast` / `unknown-unicast` / `unknown-multicast`（`tests/test_storm_control.py:194-199`）。前置校验 `storm_control_interface_validate()` 与 `is_storm_control_supported()`（`config/main.py:933` / `:950`），说明**并非所有平台都支持**，自研时需按 ASIC 能力做降级。

### G. L2 over L3 Overlay — P0（现代 DC 大二层主力）

| 协议 | 标准 | 本仓库落点 | 实验台覆盖 |
|---|---|---|---|
| **VXLAN** | RFC 7348 | `cfgmgr/vxlanmgr.cpp` + `orchagent/vxlanorch.cpp` | ✅ `scripts/vxlan-dc-lab.sh`，2-Spine×3-Leaf×3-Host，VNI 100，多 VTEP 头端复制 |
| **EVPN** | RFC 7432 / 8365 | `orchagent/evpnmhorch.h`（Type-1/4 MH）；Type-2/3/5 靠 FRR `bgpd` | 🔶 未落 |
| VxLAN VNet | 微软 | `orchagent/vnetorch.cpp`（VNET / VNET_BRIDGE） | ⬜ |
| NVGRE | 微软 | `orchagent/nvgreorch.h` | ⬜ |
| Geneve | — | `cfgmgr/tunnelmgr.cpp`；`iproute2-protocols.html:282` 标为「待扩展（纯内核）」 | ⬜ |
| EoGRE (GRETAP) / L2TPv3 | — | 同上 | ⬜ |
| Tunnel Decap | — | `orchagent/tunneldecaporch.h` | ⬜ |

**EVPN 路由类型速查**（自研必背）：

| Type | 名称 | 用途 |
|---|---|---|
| 1 | Ethernet A-D | Multi-Homing 快速收敛 / mass withdrawal |
| 2 | MAC/IP Advertisement | 主机 MAC + IP 学习（替代泛洪） |
| 3 | Inclusive Multicast Ethernet Tag | VTEP 自动发现、BUM 复制列表 |
| 4 | Ethernet Segment | MH 的 DF（Designated Forwarder）选举 |
| 5 | IP Prefix | L3VPN / 分布式对称 IRB 网关路由 |

### H. 二层 OAM 与可观测 — P1

| 协议 | 标准 | 落点 |
|---|---|---|
| BFD | RFC 5880 | `orchagent/bfdorch.cpp` |
| sFlow | — | `orchagent/sfloworch.cpp` + `cfgmgr/sflowmgr.cpp` |
| 端口镜像 | — | `orchagent/mirrororch.cpp` |
| TWAMP | RFC 5357 | `orchagent/twamporch.cpp` |
| Debug Counter / 丢包定位 | — | `orchagent/debugcounterorch.cpp`、`orchagent/drop_monitor.lua` |
| DTel（数据面遥测） | — | `orchagent/dtelorch.cpp` |
| CFM 802.1ag / Y.1731 | — | 仓库内**无**（DCI 场景才需要） |
| EFM 802.3ah | — | 仓库内**无** |

### I. 无损以太网 / DCB — P1（RoCE 与 AI 训练场景为 P0）

严格说 PFC/ETS 属于 802.1Q 的 DCB（Data Center Bridging）扩展，是**二层流控**而非独立协议，但它决定了 DC 交换机能否承载 RDMA，必须单列。

| 机制 | 标准 | 作用 | 本仓库落点 |
|---|---|---|---|
| **PFC** 基于优先级的流控 | 802.1Qbb | 按 CoS 队列发 PAUSE 帧，实现无损转发（RoCEv2 前提） | `orchagent/portsorch.cpp:2552` `SAI_PORT_ATTR_PRIORITY_FLOW_CONTROL`；`:2556` `..._TX`；`:1415`/`:2637` `..._MODE`；`:1421`/`:2662` `..._RX` |
| PFC 能力探测 | — | 不同 ASIC 支持的队列数/方向不同 | `orchagent/port/port_capabilities.cpp:33-36`（`queryPortAttrCapabilities` 逐项查 pfc/pfcTx/pfcRx/pfcMode） |
| **ETS** 带宽分配 | 802.1Qaz | 队列间按权重分配带宽、严格优先级 | `orchagent/qosorch.h:187` `class QosOrch`；`:16` `const string pfc_enable_name = "pfc_enable"` |
| Buffer / 水线管理 | — | 无损队列的 headroom、共享池划分 | `cfgmgr/buffermgr.cpp` + `buffermgrdyn.cpp`（动态水线）→ `orchagent/bufferorch.h:99` `class BufferOrch` |
| **PFC Watchdog** | — | 检测 PFC 风暴/死锁并强制恢复 | `orchagent/pfcwdorch.h:66` `class PfcWdBaseOrch`；`pfcwdhworch.h:28` `PfcWdHwOrch`（硬件看门狗）；`pfcwdsworch.h:16` `PfcWdSwOrch`（软件看门狗） |
| Watermark 遥测 | — | 队列/PG 水线观测 | `orchagent/watermarkorch.cpp` |

**读码结论 I-1：PFC Watchdog 的死锁恢复动作是模板化可插拔的**

```
orchagent/pfcwdsworch.cpp:862-865
  template class PfcWdSwOrch<PfcWdZeroBufferHandler, PfcWdLossyHandler>;
  template class PfcWdSwOrch<PfcWdAclHandler,        PfcWdLossyHandler>;
  template class PfcWdSwOrch<PfcWdDlrHandler,        PfcWdDlrHandler>;
  template class PfcWdSwOrch<PfcWdDlrHandler,        PfcWdActionHandler>;
```

两个模板参数分别是**检测动作**与**恢复动作**，SONiC 提供了四类 handler：

- `PfcWdZeroBufferHandler` — 把死锁队列的 buffer 清零，强制丢弃
- `PfcWdAclHandler` — 下 ACL 丢弃该队列流量
- `PfcWdLossyHandler` — 把无损队列降级为有损（停止发 PFC PAUSE）
- `PfcWdDlrHandler` / `PfcWdActionHandler` — Deadlock Detection & Recovery

**这是自研栈最值得抄的设计**：死锁恢复策略与检测逻辑解耦，可按 ASIC 能力选择。若把恢复动作写死在检测循环里，换芯片就得重写。

**CLI 与 DB 链路（已验证）**：

```
src/sonic-utilities/pfcwd/main.py:142   class PfcwdCli
                                  :63   CONFIG_DB_PFC_WD_TABLE_NAME = 'PFC_WD'
                                  :64   STATE_DB_PFC_WD_STATE_TABLE = 'PFC_WD_STATE_TABLE'
                                  :65   STATE_DB_PFC_WD_HW_STATE_TABLE = 'PFC_WD_HW_STATE'
                                  :360  config_db.get_entry(PORT_QOS_MAP, port).get('pfc_enable')
```

- `PFC_WD|GLOBAL` 为 per-ASIC 全局配置（`pfcwd/main.py:243`，注释见 `:248`）；**硬件看门狗忽略 `PFC_WD|GLOBAL`**（`:300`），必须逐口配。
- 死锁事件通过计数器暴露：`PFC_WD_QUEUE_STATS_DEADLOCK_DETECTED` / `_RESTORED`（`:46`，映射到 CLI 的 `STORM DETECTED/RESTORED` 列）。
- 硬件定时器有 range 约束，由 `sonic-pfcwd.yang` 定义（`:68` 注释）。

**告警语义对照**（`:46-50`，可直接复用于自研 Telemetry）：

| CLI 列名 | COUNTERS_DB 计数器 |
|---|---|
| STORM DETECTED/RESTORED | `PFC_WD_QUEUE_STATS_DEADLOCK_DETECTED` / `_DEADLOCK_RESTORED` |
| TX OK/DROP | `PFC_WD_QUEUE_STATS_TX_PACKETS` / `_TX_DROPPED_PACKETS` |
| RX OK/DROP | `PFC_WD_QUEUE_STATS_RX_PACKETS` / `_RX_DROPPED_PACKETS` |
| TX LAST OK/DROP | `..._TX_PACKETS_LAST` / `..._TX_DROPPED_PACKETS_LAST` |
| RX LAST OK/DROP | `..._RX_PACKETS_LAST` / `..._RX_DROPPED_PACKETS_LAST` |

**关键风险（务必写进设计约束）**：PFC 一旦开启而**没有**配 Watchdog，一个故障网卡的持续 PAUSE 帧会沿路径逐跳反压，最终**把整个 Pod 的无损队列全部堵死**——这是 DC 运维中最著名的「PFC 风暴」级联故障。SONiC 把 `pfcwd*orch` 做成三套实现（base/hw/sw）正是为此。**自研栈若做 PFC，Watchdog 必须与 PFC 同期交付，不能作为后续迭代项。**

---

## 4. 协议协作关系：为什么现代 DC 的 L2 协议集这么「小」

这是状态板要求讲清的「定位与协作关系」，也是本文档最该被引用的一节。

### 4.1 LAG/M-LAG 吃掉 STP 的阻塞口

传统二层：STP 通过**阻塞端口**破环 → 一半上行带宽浪费。
Clos + LAG：拓扑本身无环（每条链路都在一个聚合组里）→ **STP 无事可做**。

所以 DC 里 STP 的定位从「转发路径计算协议」降级为「**误接线保险丝**」：正常运行时全网 STP 端口都是 Forwarding，只有运维插错线形成环路时才触发阻塞。这也解释了为什么 SONiC 把 STP 放进独立 FEATURE 容器（`stp`），默认可以不起。

### 4.2 VXLAN 让 STP 彻底退场

VXLAN 把二层帧塞进 UDP 走三层 Underlay：

- 大二层广播域被切成一个个 VNI，**物理层不再有跨机架的二层环路**
- BUM 流量靠头端复制或 P2MP 复制，不靠泛洪学习
- MAC 地址由 EVPN Type-2 **控制面学习**，不靠数据面泛洪 → FDB 表规模从「全网 MAC」降到「本机 VTEP 挂载 MAC」

结论：Spine 层可以完全不实现 VLAN/FDB/STP，只实现 L3 + ECMP + PBH。**这是 §2 矩阵里 Spine 列大片 ⬜ 的根本原因。**

### 4.3 为什么 CoPP 是所有角色的 P0

L2 协议报文（LACPDU、BPDU、LLDP、ICCP、IGMP）**全部要送 CPU 处理**。没有 CoPP 限速：

- 一台服务器故障发出广播风暴 → CPU 被打满 → LACPDU 处理超时 → **健康的 LAG 被误判超时踢出** → 故障从一个 VLAN 扩散到整个 Pod

这是 L2 协议栈的**级联失效**典型路径。`cfgmgr/coppmgr.cpp` + `orchagent/copporch.cpp` 存在的意义就在这里。自研栈若先做协议状态机、后做 CoPP，会在压测阶段被这个问题反复打回。

### 4.4 PFC 与 CoPP：两条独立的级联失效路径

§4.3 讲的是「控制面被打爆 → 协议误判」，PFC 讲的是「数据面反压 → 全网拥塞」：

| | CoPP 缺失 | PFC Watchdog 缺失 |
|---|---|---|
| 触发源 | 广播风暴 / 控制报文洪泛 | 单网卡故障持续发 PAUSE 帧 |
| 传播方式 | CPU 过载，本机协议超时 | 逐跳反压，沿路径扩散 |
| 失效范围 | 本机 LAG/STP 误收敛 | 整个 Pod 的无损队列堵死 |
| 防护手段 | `copporch` 限速 | `pfcwd*orch` 检测 + 强制恢复 |

两者都属于「**协议本身正确，但缺少自我保护就会级联放大**」的类型。自研栈排期时，**CoPP 与 PFC Watchdog 必须与对应协议同期交付**，不能列为后续优化项。

### 4.5 M-LAG → EVPN Multi-Homing 的演进动因

| 维度 | M-LAG（ICCP） | EVPN MH（Type-1/4） |
|---|---|---|
| 标准化 | 半私有（各厂商 ICCP 实现有差异） | RFC 7432 标准 |
| 双活范围 | 一对设备（Peer-Link 限制） | 任意 N 台（ESI 组） |
| 状态同步 | 专用 Peer-Link | 走 BGP，无需专线 |
| 故障收敛 | 依赖 ICCP 同步时延 | Type-1 mass withdrawal，亚秒 |
| 与 Overlay 协同 | 需额外配置 Anycast VTEP | 原生一体 |

**趋势判断**：新建 DC 优先 EVPN MH，M-LAG 主要用于「服务器侧仍跑传统 LACP、暂时不上 Overlay」的过渡场景。但两者在 SONiC 里都有实现（`mlagorch.h` 与 `evpnmhorch.h`），自研栈建议**先 M-LAG（可对照 sonic-iccpd）再 EVPN MH**，因为 M-LAG 的调试可见性更好。

---

## 5. 自研工作量估算（按「状态机可复用性」分类）

这张表直接服务于 Option 1 vs Option 2 决策。

| 类别 | 协议 | 开源可复用性 | 自研判断 |
|---|---|---|---|
| **A. 已有成熟开源，可复用/可改** | LACP 802.1AX | `libteam`/`teamd` LGPL，**本项目已改通** `teamd_runner_lacp.c` 并验证故障倒换 | 复用 + 定制日志/超时边界 |
| | LLDP 802.1AB | `lldpd`（ISC/BSD），成熟 | 直接复用 |
| | VXLAN 数据面 | Linux 内核原生 | 复用 |
| | EVPN 控制面 | FRR `bgpd`（GPLv2），成熟 | 复用，注意 License 传染 |
| **B. SONiC 有实现但源码不在手上** | STP/RSTP/MSTP/PVST+ | 外部 `stpd`，**本仓库无源码** | **需自研或找替代**（`mstpd` 仅覆盖内核 bridge，不支持 ASIC offload） |
| | M-LAG / ICCP | `sonic-iccpd`，**未 clone** | 需先拉取评估 |
| **C. 主要是 SAI 属性下发，非协议状态机** | VLAN、FDB、Storm Control、Port Isolation、MACsec、PBH、sFlow、Mirror | SONiC 实现清晰可读（本文档已定位到文件行号） | 工作量在 SAI 适配层，不在协议层 |
| **C′. SAI 属性下发 + 独立守护逻辑** | PFC 802.1Qbb、ETS 802.1Qaz、Buffer 水线 | PFC/ETS 本身是属性下发；但 **PFC Watchdog 有真实的检测与恢复逻辑**（`pfcwdsworch.cpp:862-865` 四类 handler 模板） | 属性部分易，Watchdog 需专门排期，且**必须与 PFC 同期交付** |
| **D. 完全自研，无参考** | IGMP/MLD Snooping | **本仓库零命中** | 需先确认 SONiC 全树是否真有 |
| | UDLD / Loopback Detection | 仓库内无 | 若产品要，纯自研 |
| | Port Security / DHCP Snooping / DAI / IPSG | 仓库内无 | 视产品定位决定做不做 |

**结论倾向**：真正必须从零写的 L2 协议状态机只有 **STP（若产品要 MSTP/PVST+）** 和 **M-LAG/ICCP（若不采用 EVPN MH）** 两项。其余要么是复用开源（LACP/LLDP/EVPN），要么是 SAI 属性下发（VLAN/FDB/Storm Control）。

**这对 Option 1 vs Option 2 的含义**：Option 2（从 0 开始）的主要增量成本集中在 B、D 两类，而不是全部 L2 协议。反过来说，Option 1 的价值也主要体现在 B 类（能直接拿到 `stpd` / `iccpd` 的成熟实现），A、C 类两种路线差别不大。

---

## 6. 缺口清单（阻塞后续 Phase 的硬依赖）

| # | 缺口 | 影响 | 动作 |
|---|---|---|---|
| 1 | `sonic-iccpd` 未 clone | M-LAG 链路断在第一环，Phase 2 四视图分析无法闭环 | clone 后打通 `iccpd ↔ mclagsyncd ↔ mlagorch/fdborch ↔ SAI` |
| 2 | 外部 `stpd` 源码不在仓库 | 无法判断 STP 状态机是自研还是复用 | 查 `sonic-buildimage` 的 `dockers/docker-stp` 与 `platform/` 下的 STP 包来源 |
| 3 | `sonic-lldp` 未纳入 | LLDP 只能按标准写，无 SONiC 实现对照 | 需要时再拉 |
| 4 | IGMP/MLD Snooping 落点未确认 | 不能写成已支持 | 查 `sonic-buildimage` 全树 + CONFIG_DB `VLAN` 表 schema |
| 5 | QinQ / Port Security / DHCP Snooping / DAI / IPSG 在 SONiC 中是否支持未确认 | 影响 §3-F 的完整性 | 本仓库只有 4 个子模块，需查全树 |
| 6 | `sonic-swss-common` 未 clone | `libswsscommon`（Redis 连接、ProducerStateTable、NetLink 封装）看不到，影响 Runtime Model 分析 | 见 `docs/swss.html` 第 2 节已记录 |

---

## 7. 优先级分层（自研栈 MVP 视角）

- **P0 必须有**：VLAN 802.1Q · FDB/MAC 学习 · LACP/LAG · VXLAN · CoPP · Storm Control
- **P1 双活与运维**：M-LAG（ICCP） · LLDP · STP 兜底（RSTP 即可） · MACsec · BFD/sFlow · Port Isolation · **PFC/ETS + PFC Watchdog（承载 RoCE 或 AI 训练流量时升级为 P0，且 Watchdog 不可拆分交付）**
- **P2 演进/按需**：EVPN Multi-Homing（替代 M-LAG） · QinQ · MSTP/PVST+ · IGMP Snooping · PBH · NVGRE/Geneve · EVPN Type-5 分布式网关
- **可不做**：MVRP · ERPS/G.8032 · CFM/Y.1731 · DHCP Snooping/DAI/IPSG（DC 内多由控制器或主机侧承担）· 802.1X NAC

**建议的最小可交付顺序**：
`VLAN + FDB` → `LACP（复用 teamd）` → `CoPP + Storm Control` → `VXLAN` → `LLDP` → `M-LAG` → `STP 兜底` → `EVPN`

> 若产品定位含 RDMA/AI 训练，`PFC + ETS + Buffer 水线 + PFC Watchdog` 应作为独立分支与 `VXLAN` 并行推进，不要排在 `EVPN` 之后——无损网络的调试周期长，压后会把风险堆到项目末期。

理由：前四项就能撑起一个可用的 ToR；LLDP 让装机可验证；M-LAG 与 STP 是双活与兜底，可以晚一步；EVPN 是架构升级，最后做。

---

## 附录 A：与 `iproute2-protocols.html` 的分工

`docs/iproute2-protocols.html` 第 2 节（`#sec-l2`）的 L2 矩阵是**按「`ip` 命令能做什么」组织的**（内核/实验台视角），覆盖：802.1Q VLAN 子接口、802.1ad QinQ、VLAN-aware bridge & FDB、Team/Bond、MACVLAN/IPVLAN、MACsec、LLDP/STP/M-LAG 概述。

**两者关系**：那份文档回答「**本地实验台能仿真出哪些 L2 行为**」，本文档回答「**一台 DC 交换机软件应该实现哪些 L2 协议、按什么优先级**」。前者是工具能力清单，后者是产品需求清单。做协议验证时先查本文档定优先级，再查 `iproute2-protocols.html` 找对应的内核仿真手段。

已确认可仿真的关键手段（用于自研协议测试）：

| 待测协议 | 内核仿真手段 |
|---|---|
| LACP 超时状态机 | `tc qdisc ... netem loss 100%` 模拟「单纤黑洞静默丢包」——物理口 carrier 仍 UP 但收不到 LACPDU，专测 Fast Timeout(3s) / Slow Timeout(90s) |
| VLAN / FDB | `ip link add br0 type bridge vlan_filtering 1` + `bridge vlan` / `bridge fdb` |
| QinQ | `ip link add ... type vlan proto 802.1ad id 100` |
| VXLAN | `ip link add vxlan100 type vxlan id 100 local ... remote ... dstport 4789` |
| MACsec | `ip link add ... type macsec encrypt on` + `ip macsec add` |
| LLDP | 装 `lldpd`，抓包模块已支持识别 |

## 附录 B：实验台已覆盖情况对照

| L2 协议 | 实验台现状 | 证据 |
|---|---|---|
| LACP / LAG | ✅ 双机双线 + 断线倒换 + 在线 LACPDU 逐位拆解 | `scripts/lacp-failover-lab.sh`、`scripts/packet_capture.py` |
| VLAN Access/Trunk/PVID | ✅ VLAN-aware 网桥 + 双交换机模板 | `scripts/l2-dc-vlan-lab.sh` |
| FDB / MAC 学习 | ✅ `bridge fdb` 可视化 | 同上 |
| VXLAN | ✅ 2-Spine×3-Leaf×3-Host Clos，VNI 100，多 VTEP 头端复制 | `scripts/vxlan-dc-lab.sh`、`templates/topologies/preset-vxlan-vni100.*` |
| QinQ 802.1ad | 🔶 内核可仿真，UI 未做 | `iproute2-protocols.html:165-168` |
| STP/RSTP/MSTP | 🔶 未集成（内核 bridge 自带单实例 STP） | `iproute2-protocols.html:201-204` |
| LLDP | 🔶 抓包已支持识别，未装 `lldpd` 做邻居发现 | `iproute2-protocols.html:204` |
| M-LAG / ICCP | ⬜ 未覆盖（列为高价值扩展方向） | `iproute2-protocols.html:204`、`:516` |
| MACsec | ⬜ 未覆盖（需内核 `macsec` 模块） | `iproute2-protocols.html:195-198` |
| IGMP Snooping | ⬜ 未覆盖 | — |
| Storm Control | ⬜ 未覆盖（可用 `tc netem` + 发流器间接压测） | `scripts/traffic-gen.py` |
| PFC / ETS / PFC Watchdog | ⬜ 未覆盖（`netns` + `veth` 无真实队列，需 `docker-sonic-vs` 或真机） | — |
| EVPN | ⬜ 未覆盖（规划中：`nolearning` + FRR BGP EVPN） | `iproute2-protocols.html:274` |

## 附录 C：北向管理模型（Phase 3 预留）

自研 L2 协议栈最终要接三条北向通道，本节仅列清单，详细分析见状态板 Phase 3 任务：

| 通道 | L2 相关模型 |
|---|---|
| Native YANG | `sonic-vlan` · `sonic-portchannel`（仓库已备 `src/yang/sonic-portchannel.yang`）· `sonic-lldp` · `sonic-stp` · `sonic-mclag`（待拉） |
| OpenConfig YANG | `openconfig-lacp` · `openconfig-interfaces` · `openconfig-vlan` · `openconfig-network-instance` · `openconfig-evpn` · `openconfig-mclag` |
| SNMP MIB | BRIDGE-MIB (RFC 4188) · Q-BRIDGE-MIB (RFC 4363) · IEEE8023-LAG-MIB（`dot3adAgg*`）· LLDP-MIB · MSTP-MIB |
| gNMI / Telemetry | 经 `sonic-mgmt-framework`（translib）读写与订阅 |

---

## 变更记录

| 日期 | 改了什么 |
|---|---|
| 2026-11-30 | 建页。承接状态板 Phase 1「DC-Switch 中主要部署哪些 L2 Protocol 及作用介绍」任务：确立 4 层边界划分、ToR/Leaf/Spine 三角色 × 协议必要性矩阵、A–I 九类协议清单（每项对应本仓库真实文件路径与行号）、协议协作关系（LAG/M-LAG 吃掉 STP、VXLAN 让 STP 退场、CoPP 与 PFC 两条级联失效路径、M-LAG→EVPN MH 演进）、按状态机可复用性分类的自研工作量估算、6 项缺口清单与 P0/P1/P2 优先级分层。三条读码结论：① SONiC 无独立 `VlanOrch`，VLAN 逻辑在 `portsorch.cpp`；② STP 状态机在外部 `stpd`（`stpmgr.cpp:69` `stpd_fd` + `sendMsgStpd()`），不在 sonic-swss；③ `igmp_snooping` 在 swss 与 utilities 中零命中，组播侦听落点待确认。另补 §3-I 无损以太网/DCB 专节：PFC 802.1Qbb 与 ETS 802.1Qaz 的 SAI 属性链路（`portsorch.cpp:2552/2556`）、能力探测（`port_capabilities.cpp:33-36`）、Buffer 水线（`buffermgrdyn.cpp` → `BufferOrch`），以及 PFC Watchdog 四类死锁恢复 handler 的模板化设计（`pfcwdsworch.cpp:862-865`：`PfcWdZeroBufferHandler` / `PfcWdAclHandler` / `PfcWdLossyHandler` / `PfcWdDlrHandler`）与 `PFC_WD` / `PFC_WD_STATE_TABLE` DB 链路。 |
