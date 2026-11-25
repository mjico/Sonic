# LAG/LACP 需求、计划与进展

11 月 18 日讨论落地。基线日期 2026-11-20。这是状态板，不是实验手册。

浏览器打开：`docs/project-status.html`。

相关：`docs/lag-lab.md`、`docs/lag-lab.xml`、`docs/src-overview.md`、`docs/swss.md`、`docs/teamd.md`、`docs/lag-lacp.pptx`。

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

更新日：**2026-11-20**。证据链指向本仓库已有文档。

### 学习与实验

| 项 | 状态 | 说明 / 证据 | 下一步 |
|---|---|---|---|
| 学习 LAG/LACP 协议本身 | 进行中 | 标准文档已收集。从头读太难，用到哪里看哪里，结合 Lab A 实践。 | 非典型场景（切换、增删成员）时回头对照标准。 |
| 搭建开发测试环境 | 已完成 | WSL Ubuntu-24.04 root ready。自定义内核 `CONFIG_NET_TEAM`。Docker iptables 已关。主要用 ip 模拟网元、发流、统计。 | 维护即可。 |
| WSL 模拟 LAG/LACP（Lab A） | 已完成 | teamd 2 ports ↔ 2 ports；teamdctl 看协商；发流看计数。手册 `docs/lag-lab.md`。 | — |
| 非典型业务：切换、增加删除 | 未开始 | Lab A 只覆盖稳态协商和计数。 | 在现有 netns 拓扑上做 member down/up、port add/remove。 |
| 部署 SONiC 的 LAG/LACP（Lab B） | 未开始 | `docker-sonic-vs:latest` 已加载，容器还没起。对应「Sonic docker 运行镜像部署 Todo」。 | 按手册第 6 节起 vs，走 CLI → Redis 整条链。 |

### 架构、代码、License

| 项 | 状态 | 说明 / 证据 | 下一步 |
|---|---|---|---|
| 分析 SONiC 总体业务架构、各 APP 软件架构 | 部分完成 | 容器不是完整清单；swss 是守护进程不是库。见 `docs/src-overview.md`、`docs/swss.md`。 | 补 syncd / SAI 侧和各容器进程表。 |
| Sonic 业务流分析 | 已完成 | CLI → CONFIG_DB → teammgrd → teamd → teamsyncd → PortsOrch → SAI API → ASIC_DB → syncd → Switch。自研 L2 也会采用类似总线；一个还是多个 APP 再分析。 | Lab B 用真实进程把这条链跑通。 |
| 业务链相关 APP 代码 clone / 编译 / 部署运行 | 部分完成 | 已 clone：sonic-utilities、sonic-swss、sonic-sairedis、libteam、yang。teamd 1.32 已在 WSL `/opt/libteam-dev` 编过。整链部署运行还在研究。 | Lab B 里验证 teammgrd / teamsyncd / orchagent；不编整棵 sonic-buildimage。 |
| 业务链各组件软件架构、消息交互 | 部分完成 | `src-overview.html` 已有「谁连谁」和时序图（含 SAI / syncd / Switch）。 | 按进程补 Redis 表和 netlink 字段。 |
| License 分析 | 暂缓 | 各子模块类型不同。用到的时候再拿出来分析。 | 第一次要二次开发或再分发某个仓库时再拆。 |
| Sonic 开发环境部署（整树） | 已完成 | 已了解整树太大。转向分 APP 开发和部署。 | 维持分 APP，不回头编全量 buildimage。 |

### 路线选择与自研目标

| 项 | 状态 | 说明 / 证据 | 下一步 |
|---|---|---|---|
| Option 1 vs Option 2 优劣势 | 阻塞 | 没有理解现有软件架构的情况下，很难得出结论。 | Lab B + 消息交互补完后再写对比。 |
| 问题及我们的价值 | 进行中 | 讲稿 `docs/lag-lacp.pptx` 有场景和实现方式。尚未收成独立结论。 | 和 Option 对比一起写。 |
| 自研：协议栈 | 未开始 | 目标已记。倾向类似 CLI → DB → 协议进程 → orch → SAI。 | 先吃透 SONiC 这条链。 |
| 自研：Telemetry / log / Troubleshooting / Alarm | 未开始 | 目标已记，未量化。 | 看 SONiC tlm_teamd、STATE_DB、pmon/telemetry 怎么做再定。 |
| 自研：性能 / 收敛时间 / Dimension | 未开始 | 目标已记，无数字门槛。 | Lab 做出切换后再测收敛，再写 Dimension。 |
| 扩展：LLDP、M-LAG、BGP EVPN Multi-Homing | 未开始 | L2 后续需求，当前只做 LAG/LACP。 | Option 选定后再排。 |

## 3. 当前结论（到 2026-11-20）

- 协议学习走实践，不先通读标准。
- 最小验证用 WSL + teamd，不编整棵 SONiC。
- SONiC PortChannel 控制面走 Redis 总线；teamd 只覆盖 Linux 侧 LACP，配置和芯片不在 teamd 容器。
- Option 1 / Option 2 先不拍板。
- License 用到再拆。

## 4. 变更记录

| 日期 | 改了什么 |
|---|---|
| 2026-11-20 | 建页。把 11 月 18 日需求与仓库真实进度对齐：Lab A 已完成；Lab B / 非典型业务未开始；架构与 clone 部分完成；Option 对比阻塞；License 暂缓。 |
| 2026-11-23 | 更正：teamsyncd 部署在 teamd 容器，不在 swss 容器（依据 sonic-buildimage supervisord 模板）。已改 swss、teamd、src-overview 页和 PPT 脚本；teamd 页新增“和容器外怎么交互”一节。 |

下次更新：只改第 2 节对应行的状态、说明、下一步，并在本表加一行日期。不要另开一份进度文档。
