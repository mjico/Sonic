# SONiC teamd 容器详解

镜像 `docker-teamd`。容器名 `teamd`。这是 LAG/LACP 的 Linux 侧：起协议、加成员、把内核状态写进 Redis。配置入口和芯片不在这里。

浏览器打开：`docs/teamd.html`。相关：`docs/swss.md`、`docs/src-overview.md`、`docs/lag-lab.md`、`docs/project-status.md`。

## 1. 三个容易混的名字

| 名字 | 是什么 |
|---|---|
| teamd 容器 | SONiC 的 `docker-teamd`。里面同时跑 teammgrd、若干 teamd、teamsyncd、tlm_teamd，外加 teamdctl 客户端 |
| teamd 进程 | libteam 的守护进程。**一条 PortChannel 一个进程**。路径 `/usr/bin/teamd` |
| libteam | 上游聚合库。LACP 状态机在 `teamd/teamd_runner_lacp.c`，不是 SONiC 自己写的 |

容器几乎总会起来，和 database / swss / syncd 同一档。FEATURE 关掉就没有 PortChannel 协议。用 host 网络并加 `NET_ADMIN` 能力：必须建内核 team 设备、收发 LACPDU。和外面怎么交互见第 4 节。

docker-sonic-vs 把这些进程和 swss、syncd 塞进同一个 vs 容器。实验 A 更进一步，本机直接跑 teamd，没有这个容器。

## 2. 容器里有什么

| 进程 | 个数 | 仓库 | 干什么 |
|---|---|---|---|
| teammgrd | 1 | sonic-swss `cfgmgr/` | 订 CONFIG_DB，exec teamd，teamdctl 加/删成员，`ip link set` |
| teamd | 每个 LAG 一个 | libteam | LACP 状态机、LACPDU、内核 team 设备 |
| teamsyncd | 1 | sonic-swss `teamsyncd/` | 听内核 team 的 netlink，写 APPL_DB `LAG_TABLE` / `LAG_MEMBER_TABLE` 和 STATE_DB |
| teamdctl | 按需调用 | libteam `utils/` | 连 teamd 的 Unix 套接字。不是常驻守护进程 |
| tlm_teamd | 1 | sonic-swss `tlm_teamd/` | 用 teamdctl 抠 JSON，写入 STATE_DB，给 `show` 用 |

teammgrd、teamsyncd、tlm_teamd 的源码在 sonic-swss，**部署却在 teamd 容器**，不在 swss 容器。依据是 sonic-buildimage 的 `dockers/docker-teamd/supervisord.conf.common.j2`：三个都作为 `[program:...]` 写在里面；swss 容器的同名模板里没有 teamsyncd。

supervisord 启动顺序：先 `rsyslogd`，再 `start.sh`（清空 `/var/run/teamd/*`、建 `/var/warmboot/teamd`），然后 teammgrd；teamsyncd 等 teammgrd 跑起来再起；tlm_teamd 等 start.sh 结束。

## 3. 在系统里的位置

```text
CLI / YANG → CONFIG_DB（database 容器）
                 │
          teamd 容器
           teammgrd ──exec──► teamd × N  ←→ 对端 LACPDU
                                 │
                       Linux 内核 team 设备
                                 │ netlink
           teamsyncd ──► APPL_DB LAG_TABLE / LAG_MEMBER_TABLE
           tlm_teamd ──teamdctl dump──► STATE_DB
                 │
          swss 容器：orchagent 读 APPL_DB → SAI create_lag
                 │
          syncd → Switch
```

teamd 容器管 Linux 侧协议，并把内核状态写进 APPL_DB。swss 容器的 orchagent 读 APPL_DB 建 SAI LAG，syncd 下到芯片。

## 4. 和容器外怎么交互

依据 sonic-buildimage 的 `rules/docker-teamd.mk`（容器自己的参数）和 `files/build_templates/docker_image_ctl.j2`（所有容器共用的 `docker run` 模板）。

| 通道 | 怎么做到的 | 用来干什么 |
|---|---|---|
| 网络 / 内核 | `--net=host`（多 ASIC 时是 `--net=container:database<N>`），加 `--cap-add=NET_ADMIN` | 看见 Ethernet 口；netlink 建 team 设备、enslave；收发 LACPDU；`ip link set` |
| Redis | 宿主机 `/var/run/redis<N>` 挂进容器 `/var/run/redis` | 读 CONFIG_DB，写 APPL_DB / STATE_DB。和 swss、CLI 的全部交流都走这里 |
| 热重启目录 | 宿主机 `/host/warmboot` 挂成容器 `/var/warmboot` | teammgrd 的 `-L /var/warmboot/teamd/`，重启后还能读回 LACP 对端信息 |
| 配置文件 | `/etc/sonic` 只读挂入 | 读 SONiC 公共配置 |
| 日志 | 容器内 rsyslogd，各进程 stdout/stderr 也交给 syslog | `show logging` 在宿主机看 `/var/log/syslog` |
| 主机名 | `--uts=host` | 日志里的主机名和宿主机一致 |

**注意**：`/var/run/teamd` 没有挂出去，是容器私有目录，`start.sh` 启动时还会清空。teamd 的控制套接字 `/var/run/teamd/<LAG>.sock` 和 PID 文件都在这里，所以只有同一个容器里的 teammgrd、teamsyncd、tlm_teamd 能用 teamdctl 连它。这也是 teamsyncd 必须和 teamd 放在一起的原因。

宿主机上要直接操作 teamd，只能进容器：`docker exec -it teamd teamdctl PortChannel0001 state view`。

## 5. teammgrd

入口 `cfgmgr/teammgrd.cpp`。热重启登记名是应用 `teammgrd`、容器 `teamd`。订阅三张表：

| 表 | 库 | 触发 |
|---|---|---|
| PORTCHANNEL | CONFIG_DB | addLag / removeLag，admin、mtu、learn_mode、tpid、system_mac |
| PORTCHANNEL_MEMBER | CONFIG_DB | addLagMember / removeLagMember |
| PORT | STATE_DB | 口还没 ready 时重试加成员 |

MAC 从 CONFIG_DB `DEVICE_METADATA|localhost` 的 `mac` 读出来，写进 teamd JSON 的 `hwaddr`。

### 起一条 PortChannel

`addLag()` 拼 JSON，runner **写死** `"name":"lacp"`。YANG 虽有 `lag_type`（LACP / STATIC），这份 teammgrd 没有按它改 runner。

```text
{"device":"PortChannel0001",
 "hwaddr":"<switch mac>",
 "runner":{"active":true,"name":"lacp","min_ports":<min_links>,"fallback":true,"fast_rate":true}}
```

冷启动命令（`shellcmd.h` 里 `TEAMD_CMD` 是 `/usr/bin/teamd`）：

```text
/usr/bin/teamd -r -t PortChannel0001 -c '<上面那段 JSON>' -L /var/warmboot/teamd/ -g -d
```

热启动把 `-r` 换成 `-w -o`。PID 文件 `/var/run/teamd/PortChannel0001.pid`。删 LAG 时读 pid 发 SIGTERM。

起来之后：`ip link set` admin/mtu；learn_mode、tpid、system_mac 再写 APPL_DB（system_mac 先改内核再写 APP/STATE）。

### 加成员

内核 team 拒绝 enslaving 一个已经 UP 的口。顺序是：

```text
ip link set dev Ethernet0 down
teamdctl PortChannel0001 port config update Ethernet0 '{"lacp_key":10001,"link_watch":{"name":"ethtool"}}'
teamdctl PortChannel0001 port add Ethernet0
ip link set dev Ethernet0 <CONFIG 里的 admin_status>
```

成员 MTU 跟 master。默认 admin 是 down、MTU 9100（`portmgr.h`）。

### lacp_key

| CONFIG 值 | 结果 |
|---|---|
| `auto` | 名字里第一位数字起到末尾，前面再加 `1`。PortChannel0001 → 10001（不是 1001） |
| 数字 | 用这个数 |
| 空 / 没有字段 | 0，兼容旧配置 |

## 6. teamd 进程（libteam）

上游 jpirko/libteam。一个 LAG 一个进程。默认 runner 在 libteam 里是 roundrobin；SONiC 启动时用 JSON 改成 lacp。

| 能力 | SONiC PortChannel 用不用 |
|---|---|
| runner：lacp | 用。状态机 `teamd_runner_lacp.c`，LACPDU 按 IEEE 802.3ad |
| runner：broadcast / roundrobin / random / activebackup / loadbalance | 二进制里有，teammgrd 不选 |
| link watch：ethtool | 用。成员 JSON 写死 ethtool |
| link watch：arp_ping / nsna_ping / tipc | 有，不用 |
| Unix 套接字（teamdctl） | 用 |
| DBus / ZMQ | 可选编译，SONiC 路径不靠它 |

实验里踩过的坑：uid 0 会打 “not intended to be run as root”，进程照样跑。成员口必须先 down。team 设备 admin down 时 `lacpdu_send()` 直接 return，要先 up team 设备再加口。初始 LACP 定时器 30s，对端宣告 fast 才会变快。

CPU 发出的流量由内核 team 哈希；线卡转发哈希是 SAI LAG，在 syncd，不是这个进程。

## 7. teamdctl

客户端，不是守护进程。teammgrd 加口、teamsyncd 探活、tlm_teamd 抠 dump、实验里 `state view` 都走它。

```text
teamdctl PortChannel0001 state view
teamdctl PortChannel0001 port add Ethernet0
teamdctl PortChannel0001 port remove Ethernet0
```

源码 `libteam/utils/teamdctl.c`。Lab A 可以手工调；真机上配置仍应走 CONFIG_DB → teammgrd，不要长期绕过。

## 8. teamsyncd

入口 `teamsyncd/teamsyncd.cpp`，主体 `teamsync.cpp`。热重启登记名是应用 `teamsyncd`、容器 `teamd`。

- 订 netlink `RTNLGRP_LINK`，只处理类型为 `team` 的设备
- 设备出现：写 APPL_DB `LAG_TABLE:<名字>`（admin/oper/mtu/state=ok），再用 teamdctl 连一次 teamd 确认它活着，然后写 STATE_DB `LAG_TABLE|<名字>`
- 用 libteam 的事件跟踪成员，写 `LAG_MEMBER_TABLE:<名字>:<成员>` 的 enabled / disabled
- 设备删除：两库一起删

orchagent 的 PortsOrch 只认这些 APPL_DB 表，据此调 SAI `create_lag` / `create_lag_member`。

## 9. tlm_teamd

订 STATE_DB 的 `LAG_TABLE`（teamsyncd 建好 LAG 之后）。对每个 LAG 连 teamdctl，把 dump 拆进 STATE_DB，键 `LAG_TABLE|<名字>` 以及成员口。

从 dump 抽出的字段（`values_store.h`）：

| 对象 | 字段例子 |
|---|---|
| LAG | kernel_team_mode_name、pid、runner.active / fallback / fast_rate、ifindex、MAC |
| 成员 | link.up、ethtool watch、actor/partner LACPDU（port、state、system）、aggregator.selected、runner.selected、runner.state |

这是给 `show interfaces portchannel` 看的统计和协商细节。成员 enabled/disabled 推进 APPL_DB 是同一个容器里的 **teamsyncd**，tlm_teamd 不替代它。

## 10. 这个容器没有什么

- CLI、YANG：sonic-utilities / sonic-buildimage
- Redis 服务：database 容器
- orchagent 和其它 *mgrd / *syncd：swss 容器
- syncd、厂商 SAI：syncd 容器
- 静态 LAG runner：当前 teammgrd 只生成 lacp

## 11. 本地文件

| 内容 | Windows 路径 |
|---|---|
| teammgrd 入口 | `D:\AI_Proj\Sonic\src\sonic-swss\cfgmgr\teammgrd.cpp` |
| addLag / 成员 / lacp_key | `D:\AI_Proj\Sonic\src\sonic-swss\cfgmgr\teammgr.cpp` |
| teamd / teamdctl 路径常量 | `D:\AI_Proj\Sonic\src\sonic-swss\cfgmgr\shellcmd.h` |
| teamsyncd | `D:\AI_Proj\Sonic\src\sonic-swss\teamsyncd\teamsync.cpp` |
| tlm_teamd | `D:\AI_Proj\Sonic\src\sonic-swss\tlm_teamd\` |
| LACP 状态机 | `D:\AI_Proj\Sonic\src\libteam\teamd\teamd_runner_lacp.c` |
| teamdctl | `D:\AI_Proj\Sonic\src\libteam\utils\teamdctl.c` |
| 实验 A 编译出的 teamd | WSL `/opt/libteam-dev/bin/teamd`（1.32）；WSL 系统原装与容器里均为 `/usr/bin/teamd` |

WSL 同一份：把盘符换成 `/mnt/d/AI_Proj/Sonic/...`。改协议并验证见 `docs/teamd-dev-guide.html`，不要直接在 Windows 挂载盘上跑 autotools 编译。

## 12. WSL 本机双版本共存、切换与日志排坑

- **双版本隔离共存**：`scripts/build-teamd.sh` 将自编译版安装至 `/opt/libteam-dev/bin/teamd`，不会覆盖 Ubuntu 原装的 `/usr/bin/teamd`（万一误覆盖可通过 `apt-get install --reinstall -y libteam-utils libteam5` 一键找回原件）。
- **查看与切换版本**：可在 `8765` Web 实验工作台的 **Tab 4（组装 LACP LAG）** 顶部直接点击「⇄ 切换版本」，并在表格中查看每个运行中 LAG 实际加载的是 `🔧自编译` 还是 `📦系统版`；也可通过 `lab.env` 中的 `USE_CUSTOM_TEAMD=auto|false` 控制。
- **自定义埋点日志（如 `[MY-LACP]`）排查**：状态机选路/状态迁移日志仅在端口发生 `Down/Up` 跳变时打印（稳态每秒仅打 `0x3F`）；若查找前一日建立 LAG 时的入组日志，需在日志栏勾选 **「含 syslog.1」**。

完整切换命令、`/proc/<pid>/exe` 核查方法与踩坑速查表见：`docs/teamd-dev-guide.html#sec-step5`（第 8 节：版本切换、找回系统原装 `teamd` 与常见踩坑清单）。

