# SONiC LAG / LACP 实验手册

需求、计划与进展见 `docs/project-status.md`（浏览器打开 `docs/project-status.html`）。teamd 容器见 `docs/teamd.html`。

这台机器上已经做过的事，以及以后重做时要敲的命令。命令分两套，不要同时跑：

| 实验 | 有什么 | 没有什么 |
|---|---|---|
| A. 本机 teamd | `teamd`、`teamdctl`、LACP 协商、流量计数 | CLI、CONFIG_DB、teammgrd、teamsyncd、orchagent |
| B. docker-sonic-vs | 上面全部，外加 Redis 和虚拟 SAI | 真实芯片 |

两套都占用名字 `sw`。做 B 之前先停掉 A。

## 怎么读这份手册

这台电脑上有两个互不相同的系统。路径长得像，其实不是同一个文件。

| | Windows | WSL（Ubuntu-24.04，用户 root） |
|---|---|---|
| 提示符 | `PS D:\AI_Proj\Sonic>` | `root@Henry:~#` |
| 盘符 / 根 | `D:\`、`C:\` | `/`、`/root`、`/opt` |
| 这份仓库 | `D:\AI_Proj\Sonic` | `/mnt/d/AI_Proj/Sonic`（同一个目录，WSL 挂过来的） |
| 改 teamd 源码（编译用） | 不要在这里编 | `/root/src/libteam`（Linux 盘副本） |
| 阅读源码（Cursor） | `D:\AI_Proj\Sonic\src\...` | 对应 `/mnt/d/AI_Proj/Sonic/src/...` |
| 自编译 teamd | 没有 | `/opt/libteam-dev/bin/teamd` |
| Ubuntu 自带 teamd | 没有 | `/usr/bin/teamd` |

约定：

- 代码块第一行写 **Windows · PowerShell** 或 **WSL · Ubuntu root**。只在标明的那个系统里敲。
- 不要把 `D:\...` 贴进 WSL，也不要把 `/root/...` 贴进 PowerShell。
- 从 Windows 进 WSL 只要敲一次下面这条，之后一直停在 Ubuntu，直到你输入 `exit`。

```powershell
# Windows · PowerShell
wsl.exe -d Ubuntu-24.04 -u root
```

当前环境（2026-11-20）：

| 项目 | 系统 | 路径 |
|---|---|---|
| Ubuntu 安装位置 | Windows | `C:\WSL\Ubuntu-24.04` |
| 自定义内核 | Windows | `C:\Users\mjico\wsl-kernel\bzImage-team` |
| WSL 内核配置 | Windows | `C:\Users\mjico\.wslconfig` |
| 这份仓库 | Windows / WSL 同一份 | `D:\AI_Proj\Sonic` = `/mnt/d/AI_Proj/Sonic` |
| VS 镜像压缩包 | WSL | `/var/tmp/sonic/docker-sonic-vs.gz` |
| 已载入的镜像 | WSL Docker | `docker-sonic-vs:latest` |
| Ubuntu 包 teamd | WSL | `/usr/bin/teamd`（1.31） |
| 自编译 teamd | WSL | `/opt/libteam-dev`（1.32） |

---

## 1. 装 WSL Ubuntu（只需一次）

```powershell
# Windows · PowerShell
New-Item -ItemType Directory -Force -Path C:\WSL\Ubuntu-24.04
wsl.exe --install --from-file "C:\Users\mjico\Downloads\ubuntu-24.04.5-wsl-amd64.wsl" --name Ubuntu-24.04 --location C:\WSL\Ubuntu-24.04 --no-launch
wsl.exe -d Ubuntu-24.04
```

`wsl --install` 在线下载 Ubuntu 会失败（`WININET_E_INVALID_SERVER_RESPONSE`），用本地 `.wsl` 文件安装。

第一次进入后已经在 WSL 里。打开 systemd：

```bash
# WSL · Ubuntu root
tee /etc/wsl.conf >/dev/null <<'EOF'
[boot]
systemd=true
EOF
exit
```

`exit` 之后回到 PowerShell：

```powershell
# Windows · PowerShell
wsl.exe --terminate Ubuntu-24.04
wsl.exe -d Ubuntu-24.04 -u root
```

确认：

```bash
# WSL · Ubuntu root
ps -p 1 -o comm=
```

输出应是 `systemd`。

---

## 2. 换带 team 驱动的内核（只需一次）

默认 WSL 内核没有 `CONFIG_NET_TEAM`，`teamd` 建不了 LAG。LACP 状态机在用户态 `teamd` 里，内核侧用的是 loadbalance 模式，没有单独的 `CONFIG_NET_TEAM_MODE_LACP`。

已经编好的内核在 Windows：`C:\Users\mjico\wsl-kernel\bzImage-team`。

Windows 文件 `C:\Users\mjico\.wslconfig`：

```ini
[wsl2]
kernel=C:\\Users\\mjico\\wsl-kernel\\bzImage-team
```

改完这个文件后：

```powershell
# Windows · PowerShell
wsl.exe --shutdown
wsl.exe -d Ubuntu-24.04 -u root
```

确认：

```bash
# WSL · Ubuntu root
uname -r
gzip -dc /proc/config.gz | grep NET_TEAM
ip link add name tprobe type team && ip link del tprobe && echo TEAM_OK
```

应看到 `CONFIG_NET_TEAM=y`、各 mode 为 `y`，以及 `TEAM_OK`。`uname -r` 末尾有 `+` 是本地编译的标记。

如果内核文件丢了，在 WSL 里重编（约 40 分钟，内存约 7 GB 时用 `-j4`）。编完的 bzImage 要装回 Windows 目录，所以最后一步写到 `/mnt/c/Users/mjico/wsl-kernel/`（WSL 眼里的 `C:\Users\mjico\wsl-kernel`）：

```bash
# WSL · Ubuntu root
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  build-essential flex bison dwarves libssl-dev libelf-dev bc rsync
git clone --depth 1 --branch linux-msft-wsl-6.18.58.1 \
  https://github.com/microsoft/WSL2-Linux-Kernel.git /root/WSL2-Linux-Kernel
cd /root/WSL2-Linux-Kernel
CFG=Microsoft/config-wsl
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_BROADCAST
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_ROUNDROBIN
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_RANDOM
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_ACTIVEBACKUP
./scripts/config --file "$CFG" --enable CONFIG_NET_TEAM_MODE_LOADBALANCE
make olddefconfig KCONFIG_CONFIG="$CFG"
make -j4 KCONFIG_CONFIG="$CFG"
install -D -m 644 arch/x86/boot/bzImage /mnt/c/Users/mjico/wsl-kernel/bzImage-team
make KCONFIG_CONFIG="$CFG" modules_install
```

然后按上面改 `C:\Users\mjico\.wslconfig`，再在 PowerShell 里 `wsl.exe --shutdown`。

---

## 3. 装 teamd 和 Docker（只需一次）

```bash
# WSL · Ubuntu root
DEBIAN_FRONTEND=noninteractive apt-get install -y libteam-utils iproute2 docker.io python3 tcpdump
```

Docker 使用的 iptables 扩展和这颗自编译内核不一致，关掉 iptables 才能启动。这样容器能跑，端口映射不能用。SONiC VS 用的是共享网络命名空间，不依赖端口映射。

```bash
# WSL · Ubuntu root
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'EOF'
{
  "iptables": false,
  "ip6tables": false
}
EOF
systemctl reset-failed docker
systemctl enable --now docker
systemctl is-active docker
```

应输出 `active`。

`teamd` 在 root 下启动时会打印：

```text
This program is not intended to be run as root.
```

这是 `libteam` 的警告，进程会继续跑。建网口必须用 root，这行不用管。

---

## 4. 实验 A：两个 teamd 对打 LACP

只验证协议和计数。没有 CONFIG_DB、teammgrd、teamsyncd、orchagent。全部在 **WSL** 里做。

做之前先停掉实验 B：

```bash
# WSL · Ubuntu root
docker rm -f vs sw 2>/dev/null || true
```

### 4.1 清空

```bash
# WSL · Ubuntu root
killall teamd 2>/dev/null || true
sleep 0.2
ip netns del sw 2>/dev/null || true
ip netns del peer 2>/dev/null || true
ip link del sw-eth0 2>/dev/null || true
ip link del sw-eth1 2>/dev/null || true
ip link del peer-eth0 2>/dev/null || true
ip link del peer-eth1 2>/dev/null || true
ip netns list
ps -ef | grep teamd | grep -v grep
```

后两条应没有输出。

### 4.2 写配置文件

用文件，避免 `-c` 后面的 JSON 引号被吃掉。文件写在 WSL 的 `/root`，不是 `D:\`。

```bash
# WSL · Ubuntu root
cat > /root/pc-sw.json <<'EOF'
{
  "device": "PortChannel0001",
  "runner": {
    "name": "lacp",
    "active": true,
    "fast_rate": true,
    "min_ports": 1
  }
}
EOF

cat > /root/pc-peer.json <<'EOF'
{
  "device": "pc0",
  "runner": {
    "name": "lacp",
    "active": true,
    "fast_rate": true,
    "min_ports": 1
  }
}
EOF
```

### 4.3 建拓扑并启动

成员口必须先 admin down，再 `port add`。team 设备必须先 `up`，`teamd` 才会发 LACPDU。

```bash
# WSL · Ubuntu root
ip netns add sw
ip netns add peer

ip link add sw-eth0 type veth peer name peer-eth0
ip link add sw-eth1 type veth peer name peer-eth1
ip link set sw-eth0 netns sw
ip link set sw-eth1 netns sw
ip link set peer-eth0 netns peer
ip link set peer-eth1 netns peer

ip netns exec sw ip link set sw-eth0 down
ip netns exec sw ip link set sw-eth1 down
ip netns exec peer ip link set peer-eth0 down
ip netns exec peer ip link set peer-eth1 down

ip netns exec sw teamd -d -t PortChannel0001 -f /root/pc-sw.json
ip netns exec peer teamd -d -t pc0 -f /root/pc-peer.json

ip netns exec sw ip link set PortChannel0001 up
ip netns exec peer ip link set pc0 up

ip netns exec sw teamd -e -t PortChannel0001 && echo sw_ok
ip netns exec peer teamd -e -t pc0 && echo peer_ok
```

两条都打出 `ok` 再加成员。下面每条 JSON 外面是单引号，里面的双引号要保留。

```bash
# WSL · Ubuntu root
ip netns exec sw teamdctl PortChannel0001 port config update sw-eth0 '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
ip netns exec sw teamdctl PortChannel0001 port add sw-eth0
ip netns exec sw teamdctl PortChannel0001 port config update sw-eth1 '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
ip netns exec sw teamdctl PortChannel0001 port add sw-eth1

ip netns exec peer teamdctl pc0 port config update peer-eth0 '{"lacp_key":1,"link_watch":{"name":"ethtool"}}'
ip netns exec peer teamdctl pc0 port add peer-eth0
ip netns exec peer teamdctl pc0 port config update peer-eth1 '{"lacp_key":1,"link_watch":{"name":"ethtool"}}'
ip netns exec peer teamdctl pc0 port add peer-eth1
```

`1001` 是这次实验手工指定的 key，同一侧两个成员保持一致即可。SONiC 的 `lacp_key=auto` 会把名字里从第一位数字起的子串前面加 `1`：`PortChannel0001` 得到 `10001`，`PortChannel10` 得到 `110`，`PortChannel010` 得到 `1010`。

也可以直接跑已经放好的脚本（会清空再重建）。脚本有两份，内容应相同：

- Windows 仓库：`D:\AI_Proj\Sonic\scripts\lacp-lab.sh`
- WSL 执行用：`/root/lacp-lab.sh`

```bash
# WSL · Ubuntu root
bash /root/lacp-lab.sh
```

如果 `/root/lacp-lab.sh` 没有，从 Windows 盘拷进来并去掉 CRLF：

```bash
# WSL · Ubuntu root
tr -d '\r' < /mnt/d/AI_Proj/Sonic/scripts/lacp-lab.sh > /root/lacp-lab.sh
bash /root/lacp-lab.sh
```

### 4.4 看协商

```bash
# WSL · Ubuntu root
ip netns exec sw teamdctl PortChannel0001 state view
ip netns exec peer teamdctl pc0 state view
```

两边两个口都应是 `selected: yes`、`state: current`，`fast rate: yes`。

拓扑：

```text
netns sw                              netns peer
PortChannel0001                       pc0
  sw-eth0  ======== veth ========  peer-eth0
  sw-eth1  ======== veth ========  peer-eth1
  LACP key 1001                     LACP key 1
```

### 4.5 发流量并看计数

地址配在 team 设备上，不要配在成员口上。

```bash
# WSL · Ubuntu root
ip netns exec sw ip addr replace 10.0.0.1/24 dev PortChannel0001
ip netns exec peer ip addr replace 10.0.0.2/24 dev pc0
ip netns exec sw ping -c 3 -W 1 10.0.0.2
```

计数函数：

```bash
# WSL · Ubuntu root
showcnt() {
  for item in sw:PortChannel0001 sw:sw-eth0 sw:sw-eth1 peer:pc0 peer:peer-eth0 peer:peer-eth1; do
    ns=${item%%:*}
    ifn=${item#*:}
    tx=$(ip netns exec "$ns" cat /sys/class/net/"$ifn"/statistics/tx_packets)
    rx=$(ip netns exec "$ns" cat /sys/class/net/"$ifn"/statistics/rx_packets)
    tb=$(ip netns exec "$ns" cat /sys/class/net/"$ifn"/statistics/tx_bytes)
    rb=$(ip netns exec "$ns" cat /sys/class/net/"$ifn"/statistics/rx_bytes)
    printf '%-6s %-18s tx_pkts=%-8s rx_pkts=%-8s tx_bytes=%-10s rx_bytes=%s\n' \
      "$ns" "$ifn" "$tx" "$rx" "$tb" "$rb"
  done
}
```

一条 ping 通常只走一个成员口。用不同 UDP 端口打 400 个包，两个成员口的计数都会涨：

```bash
# WSL · Ubuntu root
showcnt
ip netns exec sw python3 -c 'import socket
for i in range(400):
    s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(b"x"*200, ("10.0.0.2", 10000+(i%32)))
    s.close()'
showcnt
```

`sw` 的 `PortChannel0001` tx 增加约 400。`sw-eth0` 与 `sw-eth1` 的 tx 之和接近这个数。对端 `peer-eth0`、`peer-eth1` 的 rx 一起增加。

### 4.6 teamdctl 还能改什么

这些改动只存在于正在跑的 teamd 里，进程一停就没了。

```bash
# WSL · Ubuntu root
ip netns exec sw teamdctl PortChannel0001 state dump
ip netns exec sw ip link set sw-eth0 down
ip netns exec sw teamdctl PortChannel0001 port remove sw-eth0
ip netns exec sw ip link set sw-eth0 down
ip netns exec sw teamdctl PortChannel0001 port config update sw-eth0 '{"lacp_key":1001,"link_watch":{"name":"ethtool"}}'
ip netns exec sw teamdctl PortChannel0001 port add sw-eth0
```

### 4.7 拆掉实验 A

```bash
# WSL · Ubuntu root
killall teamd 2>/dev/null || true
ip netns del sw 2>/dev/null || true
ip netns del peer 2>/dev/null || true
```

改 `teamd` 版本号并换成自己编的二进制，见第 8 节。

---

## 5. 下载并载入 docker-sonic-vs（只需一次）

镜像已经载入。以后重做时，在 **WSL** 里下载。不要在 PowerShell 里直接写这条 URL，`&` 会被拆开。

压缩包约 224 MB，在 WSL：`/var/tmp/sonic/docker-sonic-vs.gz`。载入后镜像约 1.93 GB。这是 Docker 镜像，不是大约 6 GB 的 `sonic-vs.img` 虚拟机磁盘。

```bash
# WSL · Ubuntu root
mkdir -p /var/tmp/sonic
cat > /root/download-sonic-vs.sh <<'EOF'
#!/bin/bash
set -euo pipefail
URL='https://sonic-build.azurewebsites.net/api/sonic/artifacts?branchName=master&platform=vs&target=target/docker-sonic-vs.gz'
curl --http1.1 -L --fail --retry 5 --retry-all-errors --retry-delay 5 \
  -o /var/tmp/sonic/docker-sonic-vs.gz "$URL"
ls -lh /var/tmp/sonic/docker-sonic-vs.gz
EOF
bash /root/download-sonic-vs.sh
docker load -i /var/tmp/sonic/docker-sonic-vs.gz
docker images | grep docker-sonic-vs
```

应看到 `docker-sonic-vs:latest`。用 HTTP/1.1。HTTP/2 下到一半会断，断点续传对这个地址会返回 400。

---

## 6. 实验 B：启动 SONiC VS

全部在 **WSL** 里做。做之前先停掉实验 A（第 4.7 节）。

### 6.1 确认

```bash
# WSL · Ubuntu root
systemctl is-active docker
docker images | grep docker-sonic-vs
```

### 6.2 清掉旧容器

```bash
# WSL · Ubuntu root
docker rm -f vs sw 2>/dev/null || true
```

### 6.3 起网络壳容器

```bash
# WSL · Ubuntu root
docker run --privileged -id --name sw debian bash
docker ps
```

### 6.4 接 4 根虚拟线

`eth1`…`eth4` 对应 SONiC 的 `Ethernet0`、`Ethernet4`、`Ethernet8`、`Ethernet12`。同时出现 `sw-srv0` … `sw-srv3` 四个服务器命名空间，各有一根线。

```bash
# WSL · Ubuntu root
curl -fsSL -o /root/create_vnet.sh \
  https://raw.githubusercontent.com/sonic-net/sonic-buildimage/master/platform/vs/create_vnet.sh
chmod +x /root/create_vnet.sh
/root/create_vnet.sh -n 4 sw
ip netns list
docker exec sw ip -br link
```

### 6.5 启动虚拟交换机

```bash
# WSL · Ubuntu root
docker run --privileged \
  -v /var/run/redis-vs/sw:/var/run/redis \
  --network container:sw \
  -d --name vs \
  docker-sonic-vs:latest
```

等 30–60 秒：

```bash
# WSL · Ubuntu root
sleep 40
docker ps
docker exec vs supervisorctl status
```

`redis`、`teamd`、`swss`、`syncd` 应为 `RUNNING`。

### 6.6 进 VS，看 LAG 相关进程

```bash
# WSL · Ubuntu root（进入容器后提示符会变成容器里的）
docker exec -it vs bash
```

进容器之后还是 Linux，但文件系统是镜像里的，不是宿主机 `/root`：

```bash
# WSL · docker 容器 vs
ps -ef | egrep 'teammgrd|teamd|teamsyncd|orchagent' | grep -v grep
```

### 6.7 建 PortChannel

还在 `vs` 容器里：

```bash
# WSL · docker 容器 vs
config portchannel add PortChannel0001
config portchannel member add PortChannel0001 Ethernet0
config portchannel member add PortChannel0001 Ethernet4
show interfaces portchannel
```

没有跑 LACP 的对端时，成员显示 `(D)` 是正常的。

### 6.8 看三层状态

```bash
# WSL · docker 容器 vs
teamdctl PortChannel0001 state view

redis-cli -n 0 HGETALL LAG_TABLE:PortChannel0001
redis-cli -n 0 KEYS 'LAG_MEMBER_TABLE*'
redis-cli -n 6 HGETALL 'LAG_TABLE|PortChannel0001'
redis-cli -n 1 KEYS 'ASIC_STATE:SAI_OBJECT_TYPE_LAG*'
```

`redis-cli` 连不上时改用套接字：

```bash
# WSL · docker 容器 vs
redis-cli -s /var/run/redis/redis.sock -n 0 HGETALL LAG_TABLE:PortChannel0001
```

库号：`0` 是 APPL_DB，`1` 是 ASIC_DB，`4` 是 CONFIG_DB，`6` 是 STATE_DB。

数据路径：

```text
config portchannel
  -> CONFIG_DB PORTCHANNEL / PORTCHANNEL_MEMBER
  -> teammgrd 拉起 teamd
  -> teamd 跑 LACP
  -> teamsyncd 写 APPL_DB / STATE_DB
  -> orchagent 写 ASIC_DB（虚拟 SAI）
```

退出容器，回到 WSL 宿主机：

```bash
# WSL · docker 容器 vs
exit
```

### 6.9 停掉实验 B

```bash
# WSL · Ubuntu root（宿主机，不是容器里）
docker stop vs
docker rm vs sw
```

下次从第 6.3 节重来。镜像不用重新下载。

---

## 7. 这次实验里各命令对应的代码

五个仓库的目录说明见 `docs/src-overview.md` 和浏览器打开的 `docs/src-overview.html`。SWSS 容器、进程、orchagent 内部结构见 `docs/swss.md` / `docs/swss.html`。

源码在 Windows 仓库里，Cursor 直接打开这些路径。WSL 里同一份文件是 `/mnt/d/AI_Proj/Sonic/src/...`。

| 你做的事 | Windows（Cursor 打开） | WSL 同一文件 |
|---|---|---|
| `config portchannel add` | `D:\AI_Proj\Sonic\src\sonic-utilities\config\main.py` | `/mnt/d/AI_Proj/Sonic/src/sonic-utilities/config/main.py` |
| CONFIG_DB 字段 | `D:\AI_Proj\Sonic\src\yang\sonic-portchannel.yang` | `/mnt/d/AI_Proj/Sonic/src/yang/sonic-portchannel.yang` |
| 起 teamd、生成 LACP key | `D:\AI_Proj\Sonic\src\sonic-swss\cfgmgr\teammgr.cpp` | `/mnt/d/AI_Proj/Sonic/src/sonic-swss/cfgmgr/teammgr.cpp` |
| LACP 状态机 | `D:\AI_Proj\Sonic\src\libteam\teamd\teamd_runner_lacp.c` | `/mnt/d/AI_Proj/Sonic/src/libteam/teamd/teamd_runner_lacp.c` |
| `teamdctl` | `D:\AI_Proj\Sonic\src\libteam\utils\teamdctl.c` | `/mnt/d/AI_Proj/Sonic/src/libteam/utils/teamdctl.c` |
| 成员状态推进 Redis | `D:\AI_Proj\Sonic\src\sonic-swss\teamsyncd\teamsync.cpp` | `/mnt/d/AI_Proj/Sonic/src/sonic-swss/teamsyncd/teamsync.cpp` |
| 写成 SAI LAG | `D:\AI_Proj\Sonic\src\sonic-swss\orchagent\portsorch.cpp` | `/mnt/d/AI_Proj/Sonic/src/sonic-swss/orchagent/portsorch.cpp` |
| `show interfaces portchannel` | `D:\AI_Proj\Sonic\src\sonic-utilities\show\interfaces\portchannel.py` | `/mnt/d/AI_Proj/Sonic/src/sonic-utilities/show/interfaces/portchannel.py` |
| 自动化用例 | `D:\AI_Proj\Sonic\src\sonic-swss\tests\test_portchannel.py` | `/mnt/d/AI_Proj/Sonic/src/sonic-swss/tests/test_portchannel.py` |
| VS / ASIC_DB | `D:\AI_Proj\Sonic\src\sonic-sairedis` | `/mnt/d/AI_Proj/Sonic/src/sonic-sairedis` |

GitHub 直连经常失败。在 **Windows PowerShell** 里克隆时加上本机代理 `http://127.0.0.1:9910`。WSL 里看不到这个 localhost 代理。

编译 `teamd` 不要用 `/mnt/d/...` 这份，用第 8 节的 `/root/src/libteam`。

---

## 8. 改 teamd 版本号、编译、换二进制

两套二进制都在 **WSL**，Windows 上没有 `teamd`。

| 谁 | WSL 路径 | `teamd --version` |
|---|---|---|
| Ubuntu 包 | `/usr/bin/teamd` | `teamd 1.31` |
| 自己编的 | `/opt/libteam-dev/bin/teamd` | 现在是 `teamd 1.32`，改完变成你写的号 |

源码也有两份，不要混：

| 用途 | 系统 | 路径 |
|---|---|---|
| Cursor 阅读 / 对照 | Windows | `D:\AI_Proj\Sonic\src\libteam` |
| **改完就编译** | WSL | `/root/src/libteam` |

`teamd --version` 打印的是 `configure.ac` 里 `AC_INIT` 的第二个参数，经过 `./configure` 写进 `config.h` 的 `PACKAGE_VERSION`。只改 `.c` 再 `make`，版本号不会变。

### 8.0 最短流程（改版本号 → 编译 → 换过去）

第一次如果还没有 `/root/src/libteam` 和 `/opt/libteam-dev`，先做 8.1，再回到这里。

**1. 停掉正在跑的 teamd**

```bash
# WSL · Ubuntu root
killall teamd 2>/dev/null || true
```

**2. 改版本号**

打开 WSL 文件 `/root/src/libteam/configure.ac` 第 4 行，把 `1.32` 改成 `1.32.1-lab`：

```text
AC_INIT([libteam], [1.32.1-lab], [jiri@resnulli.us])
```

用 WSL 里的编辑器也可以：

```bash
# WSL · Ubuntu root
sed -i 's/AC_INIT(\[libteam\], \[1.32\]/AC_INIT([libteam], [1.32.1-lab]/' /root/src/libteam/configure.ac
grep AC_INIT /root/src/libteam/configure.ac | head -n 1
```

应看到 `1.32.1-lab`。

**3. 重新 configure + 编译 + 安装到 /opt（不覆盖 /usr）**

```bash
# WSL · Ubuntu root
cd /root/src/libteam
./configure --prefix=/opt/libteam-dev --disable-silent-rules
make -j$(nproc)
make install
```

**4. 当前 shell 换成自己编的 teamd**

```bash
# WSL · Ubuntu root
export PATH=/opt/libteam-dev/bin:$PATH
export LD_LIBRARY_PATH=/opt/libteam-dev/lib:$LD_LIBRARY_PATH
hash -r
which teamd
teamd --version
```

应看到：

```text
/opt/libteam-dev/bin/teamd
teamd 1.32.1-lab
```

`LD_LIBRARY_PATH` 必须带上，否则会链到系统的 `libteam.so.5`。

**5. 用新二进制跑实验 A**

```bash
# WSL · Ubuntu root
bash /root/lacp-lab.sh
```

成功打印 `LACP_SELECTED`。新进程用的就是刚编的版本。

**6. 换回 Ubuntu 1.31**

```bash
# WSL · Ubuntu root
killall teamd 2>/dev/null || true
unset LD_LIBRARY_PATH
export PATH=/usr/bin:/bin
hash -r
which teamd
teamd --version
```

应看到 `/usr/bin/teamd` 和 `teamd 1.31`。

以后再改协议逻辑（例如 `teamd/teamd_runner_lacp.c`），版本号不用动就：

```bash
# WSL · Ubuntu root
cd /root/src/libteam
make -j$(nproc)
make install
```

然后重复第 4、5 步。只有改了 `configure.ac` 里的版本，才需要再跑 `./configure`。

### 8.1 第一次完整编译

依赖和 `/root/src/libteam` 还没有时，在 WSL 跑一次。脚本在 Windows 仓库里，拷到 WSL 再执行：

- Windows：`D:\AI_Proj\Sonic\scripts\build-teamd.sh`
- WSL 看到的同一文件：`/mnt/d/AI_Proj/Sonic/scripts/build-teamd.sh`

```bash
# WSL · Ubuntu root
tr -d '\r' < /mnt/d/AI_Proj/Sonic/scripts/build-teamd.sh > /tmp/build-teamd.sh
bash /tmp/build-teamd.sh
```

脚本会：安装编译依赖；把 Windows 盘上的 `D:\AI_Proj\Sonic\src\libteam` 拷到 `/root/src/libteam` 并去掉 CRLF；`./autogen.sh && ./configure --prefix=/opt/libteam-dev && make && make install`。

结束时应看到 `BUILD_OK`，系统包 `teamd 1.31`，私有 `teamd 1.32`。然后去做 8.0。

### 8.2 在 Cursor 里改、在 WSL 里编

Cursor 打开的是 Windows 路径 `D:\AI_Proj\Sonic\src\libteam\...`。那份和 `/root/src/libteam` **不是自动同步的**。

改完 Windows 那份之后，在 WSL 重新拷一次再编：

```bash
# WSL · Ubuntu root
killall teamd 2>/dev/null || true
rm -rf /root/src/libteam
mkdir -p /root/src/libteam
tar -C /mnt/d/AI_Proj/Sonic/src/libteam --exclude .git -cf - . | tar -C /root/src/libteam -xf -
find /root/src/libteam -type f \( -name '*.c' -o -name '*.h' -o -name '*.am' -o -name '*.ac' \) -exec sed -i 's/\r$//' {} +
cd /root/src/libteam
./configure --prefix=/opt/libteam-dev --disable-silent-rules
make -j$(nproc)
make install
```

日常改版本、改 `.c`，直接改 `/root/src/libteam` 更省事。

### 8.3 自己写一个调 libteam 的小程序

例子在 Windows：`D:\AI_Proj\Sonic\src\libteam\examples\team_monitor.c`  
编译用 WSL 副本：`/root/src/libteam/examples/team_monitor.c`

```bash
# WSL · Ubuntu root
gcc -o /tmp/team_monitor /root/src/libteam/examples/team_monitor.c \
  -I/opt/libteam-dev/include \
  -L/opt/libteam-dev/lib -lteam
LD_LIBRARY_PATH=/opt/libteam-dev/lib /tmp/team_monitor PortChannel0001
```

先把实验 A 的 `PortChannel0001` 拉起来再跑。

### 8.4 实验 B 里换 teamd

`docker-sonic-vs` 容器里的 `teamd` 是镜像自带的，和宿主机 `/opt/libteam-dev` 不是同一份。改 `teamd` 协议逻辑，先在实验 A（第 4 节 + 第 8.0 节）上做。
