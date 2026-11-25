# SONiC SWSS 详解

SWitch State Service。仓库在 `D:\AI_Proj\Sonic\src\sonic-swss`。它不是一份“完整库”，而是一堆守护进程。

浏览器打开：`docs/swss.html`。相关：`docs/project-status.md`、`docs/src-overview.md`、`docs/teamd.md`、`docs/lag-lab.md`。

## 1. 那些容器是全部，还是典型的？

你列的 `database / swss / syncd / bgp / lldp / pmon / telemetry / mgmt` 是**一台交换机上几乎总会看到的核心容器**，不是完整清单。真实镜像里还有不少按功能开关的容器。看 `docker ps` 或 CONFIG_DB 的 `FEATURE` 表。

### 几乎总会起来（核心）

| 容器名 | 镜像 | 干什么 |
|---|---|---|
| database | docker-database | Redis：CONFIG / APPL / STATE / ASIC 等库 |
| swss | docker-orchagent | orchagent 和多数 *syncd / *mgrd |
| teamd | docker-teamd | LAG/LACP：teammgrd、teamd、teamsyncd、tlm_teamd、teamdctl。和 swss 一样几乎总会起来 |
| syncd | docker-syncd-* | 读 ASIC_DB，通知交换机（厂商 SAI） |
| bgp | docker-fpm-frr | FRR / bgpd / zebra，路由 |
| lldp | docker-lldp | LLDP |
| pmon | docker-platform-monitor | 光模块、风扇、电源、温度 |
| telemetry | docker-sonic-telemetry / gnmi | 遥测 |
| mgmt / mgmt-framework | docker-sonic-mgmt-framework | 管理面 REST / gNMI 一类 |

相对你原来列的那几个名字，核心表里多了 **teamd**。它不是 FEATURE 可选项，LAG 要它。进程清单见第 3 节。

### 常见、按 FEATURE 开关

| 容器 | 作用 |
|---|---|
| dhcp_relay | DHCP 中继 |
| radv | IPv6 路由通告（docker-router-advertiser） |
| snmp | SNMP |
| nat | NAT |
| sflow | sFlow |
| macsec | MACsec |
| eventd | 事件 |
| restapi | REST API |
| iccpd | MCLAG / ICCP |
| mux | dual-tor mux |
| stp | 生成树 |

buildimage 的 `dockers/` 里还有 bmp、otel、p4rt、pde、dash-ha 等，平台或版本不同才会编进去。完整集合以该镜像的 FEATURE 和 docker ps 为准。

## 2. sonic-swss 是不是完整的库？

不是库。README 写的是：**SWitch State Service 是一组软件**，给网络应用和交换机硬件提供数据库接口和状态表示。

| 名字 | 是什么 | 这份工作区有没有 |
|---|---|---|
| sonic-swss | 守护进程集合：orchagent、teamsyncd、teammgrd、portsyncd……编出来是一堆可执行文件，打进 swss.deb | 有，`src/sonic-swss` |
| sonic-swss-common | 真正的共享库 `libswsscommon`：Redis 连接、ProducerStateTable、NetLink 封装。swss 里每个进程都链接它 | **没有克隆** |
| sonic-sairedis | SAI Redis 客户端 + syncd。orchagent 链接 libsairedis，syncd 不在 swss 仓库 | 有，`src/sonic-sairedis` |
| libteam | teamd / teamdctl。LACP 不在 swss 里 | 有，`src/libteam` |

另外：**源码在 sonic-swss，不等于进程都跑在 swss 容器。** `teammgrd`、`teamsyncd`、`tlm_teamd` 源码在 sonic-swss，部署在 **teamd 容器**。

## 3. teamd 容器

镜像 `docker-teamd`。host 网络、特权，因为必须建内核 team 设备、收发 LACPDU。没有它就没有 PortChannel 协议进程。进程、JSON、lacp_key、tlm_teamd 见 `docs/teamd.md`。

| 进程 | 来自哪个仓库 | 干什么 |
|---|---|---|
| teammgrd | sonic-swss `cfgmgr/` | 订 CONFIG_DB `PORTCHANNEL` / `PORTCHANNEL_MEMBER`。每个 LAG `exec` 一个 teamd；`teamdctl port add/remove`；`ip link set` admin/mtu |
| teamd × N | libteam | 一条 PortChannel 一个进程。当前 teammgrd 生成的 JSON runner 写死为 `lacp` |
| teamsyncd | sonic-swss `teamsyncd/` | 听内核 team 的 netlink，写 APPL_DB `LAG_TABLE` / `LAG_MEMBER_TABLE` 和 STATE_DB，orchagent 据此建 SAI LAG |
| teamdctl | libteam | 连 teamd 的 Unix 套接字。teammgrd 加成员、teamsyncd 探活、tlm_teamd 抠统计、实验里 `state view` |
| tlm_teamd | sonic-swss `tlm_teamd/` | 用 teamdctl 把 LACP 统计灌进 STATE_DB，给 `show` 用 |

不在这个容器里：CLI、CONFIG_DB 服务、orchagent、syncd。成员 enabled/disabled 由 **teamd 容器的 teamsyncd** 写 Redis；芯片 LAG 由 swss 容器的 orchagent + syncd 容器的 syncd 做。

## 4. SWSS 在系统里的位置

```text
CLI / YANG
     │
  CONFIG_DB 库 4          database 容器
     │
     ├──────────────┬──────────────┐
     ▼              ▼              ▼
 teamd 容器      swss 容器      （其余 *mgrd 也在 swss）
  teammgrd        orchagent
  teamd × N       portsyncd 等 *syncd
  teamsyncd
  tlm_teamd
     │              │
 Linux team     ASIC_DB → syncd 容器 → Switch
```

LAG 同时经过两个容器：teamd 容器跑协议并把内核状态写进 APPL_DB，swss 容器的 orchagent 把它编成 SAI。中间靠 Redis，不是进程直连。

## 5. 仓库目录和编出的进程

顶层 `Makefile.am` 的 SUBDIRS：fpmsyncd、neighsyncd、portsyncd、mclagsyncd、natsyncd、fdbsyncd、orchagent、swssconfig、cfgmgr、tests、gearsyncd；有 libteam 时再加 teamsyncd、tlm_teamd。

### cfgmgr — 读 CONFIG_DB，改本机网络

| 进程 | 典型容器 | 管什么 |
|---|---|---|
| teammgrd | teamd | 起/停 teamd，teamdctl 加成员，算 lacp_key |
| portmgrd | swss | 端口 admin / mtu / 速度 |
| intfmgrd | swss | 三层接口、IP |
| vlanmgrd | swss | VLAN、Linux bridge |
| vrfmgrd | swss | VRF |
| nbrmgrd | swss | 邻居 |
| buffermgrd | swss | buffer 配置 |
| vxlanmgrd / tunnelmgrd / natmgrd / sflowmgrd / coppmgrd / macsecmgrd / fabricmgrd / stpmgrd | swss | 对应功能的 CONFIG → 内核或 APPL_DB |

### *syncd — 看内核或邻居协议，写 APPL_DB / STATE_DB

| 进程 | 典型容器 | 管什么 |
|---|---|---|
| portsyncd | swss | 网卡 netlink → 端口状态 |
| teamsyncd | teamd | team 设备 netlink → LAG_TABLE / LAG_MEMBER_TABLE |
| neighsyncd | swss | 邻居表 |
| fdbsyncd | swss | FDB |
| fpmsyncd | swss | 从 FRR FPM 收路由，写 APPL_DB ROUTE_TABLE |
| natsyncd | swss | NAT 连接跟踪一类 |
| mclagsyncd | swss | MCLAG，不是单机箱 PortChannel |
| gearsyncd | swss | gearbox |
| tlm_teamd | teamd | 用 teamdctl 把 LACP 统计灌进 STATE_DB |

这些 *syncd 和 syncd 容器不是一回事。syncd 容器里的进程叫 syncd，源码在 sonic-sairedis，负责芯片。

### orchagent — 一个进程，里面很多 Orch

二进制只有 `orchagent`（另有 routeresync、orchagent_restart_check）。LAG 没有单独进程，由 `PortsOrch` 处理 `create_lag`。

启动时在 `orchagent/orchdaemon.cpp` 里 new 出来的对象包括：SwitchOrch、PortsOrch、FdbOrch、IntfsOrch、NeighOrch、RouteOrch、NhgOrch、AclOrch、QosOrch、BufferOrch、CoppOrch、VRFOrch、Vxlan*、MirrorOrch、SflowOrch、MacsecOrch、NatOrch、StpOrch、MuxOrch、Srv6Orch 等。每个 Orch 订阅 APPL_DB / CONFIG_DB 的几张表，再调对应 SAI API。

| 分组 | Orch | 管什么 |
|---|---|---|
| 交换芯片与端口 | SwitchOrch、PortsOrch、FabricPortsOrch | 交换机对象、口、LAG、VLAN 口 |
| L2 | FdbOrch、StpOrch、MlagOrch | FDB、生成树、跨机箱 MCLAG |
| L3 | IntfsOrch、NeighOrch、RouteOrch、NhgOrch、VRFOrch、Srv6Orch | 接口、邻居、路由、下一跳组 |
| 策略 | AclOrch、CoppOrch、QosOrch、BufferOrch、MirrorOrch | ACL、控制面限速、QoS、buffer |
| 隧道与叠加 | Vxlan*、TunnelDecapOrch、NatOrch、MacsecOrch | VXLAN、decap、NAT、MACsec |
| 平台与其它 | MuxOrch、SflowOrch、FlexCounterOrch、P4Orch | dual-tor、采样、计数器、P4 |

LAG 只看 PortsOrch。其它 Orch 和 PortChannel 无直接关系。

另有 `swssconfig/`：`swssconfig`、`swssplayer`，把 JSON 灌进 APPL_DB 或回放，给测试和启动用。

## 6. Redis 库号（SWSS 天天在用）

| 库 | 名字 | SWSS 怎么用 |
|---|---|---|
| 0 | APPL_DB | *syncd 写入，orchagent 读取。键用冒号，如 LAG_TABLE:PortChannel0001 |
| 1 | ASIC_DB | orchagent 经 libsairedis 写入；swss 自己不跑 syncd |
| 2 | COUNTERS_DB | 计数器 |
| 4 | CONFIG_DB | *mgrd 订阅。键用竖线 |
| 6 | STATE_DB | 运行状态，teamsyncd 写 LAG_TABLE\|名字 |

## 7. LAG 在 SWSS 里走哪几个进程

```text
config portchannel
  → CONFIG_DB PORTCHANNEL / PORTCHANNEL_MEMBER
  → teammgrd（teamd 容器）起 teamd、teamdctl port add
  → teamd（libteam，不是 swss）跑 LACP
  → teamsyncd（teamd 容器）写 APPL_DB / STATE_DB
  → orchagent PortsOrch 调 sai_lag_api
  → ASIC_DB
  → syncd（syncd 容器，不是 swss）通知交换机
```

本地文件：

| 进程 | Windows 路径 |
|---|---|
| teammgrd | `D:\AI_Proj\Sonic\src\sonic-swss\cfgmgr\teammgrd.cpp`、`teammgr.cpp` |
| teamsyncd | `D:\AI_Proj\Sonic\src\sonic-swss\teamsyncd\teamsync.cpp` |
| PortsOrch | `D:\AI_Proj\Sonic\src\sonic-swss\orchagent\portsorch.cpp` |
| orch 启动 | `D:\AI_Proj\Sonic\src\sonic-swss\orchagent\orchdaemon.cpp` |
| 测试 | `D:\AI_Proj\Sonic\src\sonic-swss\tests\test_portchannel.py` |

WSL 同一份：把盘符换成 `/mnt/d/AI_Proj/Sonic/src/sonic-swss/...`。

## 8. 这个仓库没有什么

- CLI：在 sonic-utilities
- YANG：在 sonic-buildimage / 本仓库抽出的 `src/yang`
- Redis 服务：database 容器
- libswsscommon：sonic-swss-common，未克隆
- LACP 状态机：libteam / teamd
- 把 SAI 下到芯片：sonic-sairedis 的 syncd

单独编 sonic-swss 还要 SAI 头文件、libsairedis、libswsscommon、libteam。本机实验 A 不编 swss；实验 B 用 docker-sonic-vs 里已经编好的进程。
