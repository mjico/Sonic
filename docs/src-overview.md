# src 代码结构和功能

`D:\AI_Proj\Sonic\src` 里是 5 份彼此独立的仓库，不是一套能一起编译的工程。它们对应 LAG/LACP 从 CLI 到芯片的不同层。

Cursor 打开用 Windows 路径 `D:\AI_Proj\Sonic\src\...`。WSL 里同一份是 `/mnt/d/AI_Proj/Sonic/src/...`。编译 `teamd` 用 WSL 的 `/root/src/libteam`，不要用 Windows 这份。

需求与进展：`docs/project-status.md`、`docs/project-status.html`。实验手册：`docs/lag-lab.md`（Markdown）、`docs/lag-lab.xml`（浏览器打开）。SWSS 详解：`docs/swss.md`、`docs/swss.html`。teamd 容器：`docs/teamd.md`、`docs/teamd.html`。

## 总览

```text
sonic-utilities          yang
   CLI 写配置              表结构
        \                /
         CONFIG_DB
              |
         sonic-swss
         teammgrd ──启动──► libteam/teamd  ←→ 对端 LACPDU
              |                    │
         teamsyncd ◄── netlink ───┘
              |
         orchagent (PortsOrch)
              |
         sonic-sairedis
         ASIC_DB / syncd / 软件 SAI
```

| 目录 | 是什么 | 在 LAG 链路上干什么 |
|---|---|---|
| `yang/` | 从 sonic-buildimage 抽出的一份 YANG | CONFIG_DB 里 PortChannel 有哪些字段 |
| `sonic-utilities/` | SONiC 命令行（Python） | `config portchannel`、`show interfaces portchannel` |
| `sonic-swss/` | 交换机状态服务（C++ 守护进程集合，不是库）。详解见 `docs/swss.md` | teammgrd、teamsyncd、orchagent |
| `libteam/` | 上游 Linux 聚合库，不是 SONiC 仓库 | teamd、teamdctl、LACP 状态机 |
| `sonic-sairedis/` | SAI ↔ Redis | orchagent 的 `create_lag` 写进 ASIC_DB，VS 用软件 SAI 落地 |

每个仓库里还有大量和 LAG 无关的目录（BGP、VLAN、风扇、安装器等）。下面只讲这条链路上要看的。

## yang/ — 配置长什么样

只有一个文件：`src/yang/sonic-portchannel.yang`。

它规定 CONFIG_DB 的 `PORTCHANNEL` / `PORTCHANNEL_MEMBER`：名字必须是 `PortChannel` + 1～4 位数字，以及 `admin_status`、`mtu`、`min_links`、`lacp_key`、`fast_rate`、`fallback`、`system_mac`。CLI 写入的字段以这份为准。

Windows：`D:\AI_Proj\Sonic\src\yang\sonic-portchannel.yang`  
WSL：`/mnt/d/AI_Proj/Sonic/src/yang/sonic-portchannel.yang`

## sonic-utilities/ — 人敲的命令

Python 包，按子命令拆目录。

| 目录 / 文件 | 功能 |
|---|---|
| `config/main.py` | `add_portchannel()`、`add_portchannel_member()`，往 CONFIG_DB 写表 |
| `show/interfaces/portchannel.py` | `show interfaces portchannel`（S selected、D deselected） |
| `utilities_common/lacp.py` | 解析 LACPDU 的辅助代码（含 SONiC retry-count TLV），不是协议状态机 |
| `dump/` | 从各 DB 抠 PortChannel 相关键 |
| `tests/portchannel_test.py` | CLI 单测 |

其余 `acl_loader`、`sfputil`、`sonic_installer` 等和 LAG 无关。

## sonic-swss/ — 控制面真正干活的进程

这是 LAG 链路的核心。不是完整库；容器清单、进程表、orchagent 内部 Orch 见 `docs/swss.md`。

| 目录 | 进程 | 作用 |
|---|---|---|
| `cfgmgr/` | teammgrd | 读 CONFIG_DB。`teammgr.cpp`：`addLag()` 拉起一个 teamd；`addLagMember()` 先 down 成员再 `teamdctl port add`；`generateLacpKey()` 算 lacp_key |
| `teamsyncd/` | teamsyncd | 看内核 team 设备的 netlink。`teamsync.cpp` 写 APPL_DB `LAG_TABLE` / `LAG_MEMBER_TABLE`（enabled/disabled）和 STATE_DB |
| `orchagent/` | orchagent | 没有单独的 lagorch。`portsorch.cpp` 的 `addLag()` / `addLagMember()` 调 SAI `create_lag` |
| `tlm_teamd/` | teamd 遥测 | 用 teamdctl 把 LACP 统计再灌进 STATE_DB，方便 show |
| `tests/` | | `test_portchannel.py` 是整条链的集成测试 |

同仓库里还有 `fpmsyncd`（路由）、`neighsyncd`（邻居）、`fdbsyncd`（FDB）、`mclagsyncd`（跨机箱 MCLAG）。MCLAG 是另一条路，和单机箱 PortChannel 分开看。

关键文件：

- `src/sonic-swss/cfgmgr/teammgrd.cpp` — 进程入口
- `src/sonic-swss/cfgmgr/teammgr.cpp`
- `src/sonic-swss/teamsyncd/teamsync.cpp`
- `src/sonic-swss/orchagent/portsorch.cpp`
- `src/sonic-swss/orchagent/saihelper.cpp` — 查询 `SAI_API_LAG`

## libteam/ — LACP 协议本身

上游 jpirko/libteam。SONiC 不实现 LACP，只是启动这个进程。

| 目录 | 产物 | 作用 |
|---|---|---|
| `teamd/` | 可执行文件 teamd | 一个 PortChannel 一个进程。`teamd_runner_lacp.c` 是状态机和 `lacpdu_send()`；`teamd_lw_ethtool.c` 看链路是否 up；`teamd_usock.c` 给 teamdctl 用 |
| `utils/` | teamdctl、teamnl | teammgrd 加成员、实验里 `state view`，都走这里 |
| `libteam/` | `libteam.so` | 用户态控制内核 team 设备（netlink） |
| `libteamdctl/` | `libteamdctl.so` | 连 teamd 的 Unix 套接字 |
| `include/` | `team.h`、`teamdctl.h` | teamsyncd 也 include 这些头 |
| `examples/` | `team_monitor.c` | 写自己小程序的模板 |
| `teamd/example_configs/` | JSON 样例 | 含 `lacp_1.conf` |

内核 team 设备（loadbalance）不在这个仓库，在 Linux 内核。WSL 已换成带 `CONFIG_NET_TEAM` 的内核。

改版本、编译用 WSL：`/root/src/libteam`。步骤见实验手册第 8 节。

## sonic-sairedis/ — 转发对象落到哪里

orchagent 不直接打芯片，它调 SAI，由这份库落到 Redis，再由 syncd 或软件交换机执行。

| 目录 | 作用 |
|---|---|
| `lib/` | SAI Redis 客户端（libsairedis）。orchagent 链接它，`sai_lag_api->create_lag` 写进 ASIC_DB。orchagent 到此为止，不碰交换机。 |
| `syncd/` | **通知交换机的进程**。读 ASIC_DB，再调厂商 SAI 把 LAG 下到芯片。VS 里同一进程调 saivs。 |
| `vslib/` | 软件 SAI（saivs）。`docker-sonic-vs` 走这里，没有芯片也能在 ASIC_DB 看到 LAG |
| `vslib/vpp/` | 另一条 VS 实现，把 LAG 建成 VPP bond。当前镜像主要是 saivs，不必先看 VPP |
| `SAI/` | SAI 头文件子模块，这份浅克隆里多半是空的 |

## 建议阅读顺序

1. `yang/sonic-portchannel.yang` — 表里有什么字段
2. `sonic-utilities/config/main.py` — CLI 怎么写入
3. `sonic-swss/cfgmgr/teammgr.cpp` — 怎么变成一条 teamd 命令
4. `libteam/teamd/teamd_runner_lacp.c` — LACPDU 怎么发、selected 怎么判
5. `sonic-swss/teamsyncd/teamsync.cpp` — 内核状态怎么写回 Redis
6. `sonic-swss/orchagent/portsorch.cpp` 里 `addLag` — 怎么变成 SAI `create_lag`
7. `sonic-sairedis/lib` 写入 ASIC_DB，`sonic-sairedis/syncd` 读出来通知交换机

实验 A 只覆盖第 4 步。实验 B 才能把 2、3、5、6 跑起来。
