#!/usr/bin/env python3
"""
通用多流 UDP 发流与静默吸收工具（支持 host / netns:<name> / docker:<name>）

命令行示例（WSL Ubuntu root）：
  # 在 netns:sw 向 10.0.0.2:10000 发送 32 条 UDP 流，总速率 200 pps，同时在 netns:peer 启动接收吸收器
  python3 /mnt/d/AI_Proj/Sonic/scripts/traffic-gen.py \
      --tx-scope netns:sw --sink-scope netns:peer \
      --src-ip 10.0.0.1 --dst-ip 10.0.0.2 --dst-port 10000 \
      --flows 32 --pps 200 --size 128

  # 本机直接向某 IP 发单流 500 pps（不启动本地吸收器）
  python3 /mnt/d/AI_Proj/Sonic/scripts/traffic-gen.py \
      --tx-scope host --dst-ip 192.168.1.10 --dst-port 9999 --flows 1 --pps 500
"""

import argparse
import re
import signal
import socket
import subprocess
import sys
import time

SAFE_NAME_RE = re.compile(r"^[a-zA-Z0-9_.:-]+$")


def wrap_scope_cmd(scope: str, py_args: list[str]) -> list[str]:
    if not scope or scope == "host":
        return [sys.executable] + py_args
    if ":" not in scope:
        raise ValueError(f"非法 scope 格式: {scope}")
    kind, name = scope.split(":", 1)
    if not SAFE_NAME_RE.match(name):
        raise ValueError(f"非法命名空间或容器名: {name}")
    if kind == "netns":
        return ["ip", "netns", "exec", name, "python3"] + py_args
    if kind == "docker":
        return ["docker", "exec", "-i", name, "python3"] + py_args
    raise ValueError(f"不支持的 scope 类型: {kind}")


def run_sink_worker(port: int):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", port))
    while True:
        sock.recvfrom(65535)


def run_tx_worker(src_ip: str, dst_ip: str, dst_port: int, base_sport: int, flows: int, pps: int, size: int):
    flows = max(1, min(flows, 1024))
    pps = max(1, min(pps, 100000))
    size = max(16, min(size, 9000))

    socks: list[socket.socket] = []
    bind_ip = src_ip.strip() if src_ip else "0.0.0.0"
    for i in range(flows):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind((bind_ip, base_sport + i))
        except OSError:
            # 端口占用时回退让内核分配临时源端口
            s.bind((bind_ip, 0))
        s.setblocking(False)
        socks.append(s)

    header = b"TRAFFIC-GEN|"
    payload = (header + b"X" * size)[:size]
    dst = (dst_ip, dst_port)

    # 按 50ms 一个时间片平滑发包（20 ticks/s）
    ticks_per_sec = 20
    tick_interval = 1.0 / ticks_per_sec
    seq = 0
    acc = 0.0

    while True:
        t0 = time.monotonic()
        acc += pps / ticks_per_sec
        batch = int(acc)
        acc -= batch
        for _ in range(batch):
            s = socks[seq % flows]
            seq += 1
            try:
                s.sendto(payload, dst)
            except OSError:
                pass
        elapsed = time.monotonic() - t0
        if elapsed < tick_interval:
            time.sleep(tick_interval - elapsed)


def main():
    parser = argparse.ArgumentParser(description="通用多流 UDP 发流工具")
    parser.add_argument("--worker", choices=["sink", "tx"], help=argparse.SUPPRESS)
    parser.add_argument("--tx-scope", default="host", help="发送端空间: host | netns:<name> | docker:<name>")
    parser.add_argument("--sink-scope", default="", help="可选接收吸收端空间: 空 | host | netns:<name> | docker:<name>")
    parser.add_argument("--src-ip", default="", help="可选绑定源 IPv4 地址")
    parser.add_argument("--dst-ip", default="10.0.0.2", help="目的 IPv4 地址")
    parser.add_argument("--dst-port", type=int, default=10000, help="UDP 目的端口 (默认 10000)")
    parser.add_argument("--base-sport", type=int, default=20000, help="起始 UDP 源端口 (默认 20000)")
    parser.add_argument("--flows", type=int, default=32, help="并发流数量，即不同源端口个数 (默认 32)")
    parser.add_argument("--pps", type=int, default=200, help="总发送速率 pkt/s (默认 200)")
    parser.add_argument("--size", type=int, default=128, help="UDP 载荷字节数 (默认 128)")
    args = parser.parse_args()

    if args.worker == "sink":
        run_sink_worker(args.dst_port)
        return
    if args.worker == "tx":
        run_tx_worker(args.src_ip, args.dst_ip, args.dst_port, args.base_sport, args.flows, args.pps, args.size)
        return

    # 主控进程：按需拉起 sink 和 tx 子进程（若跨容器无同路径脚本则用 -c 内联代码执行，连挂载都不挑！）
    procs: list[subprocess.Popen] = []

    def cleanup(*_):
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        sys.exit(0)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    if args.sink_scope and args.sink_scope != "none":
        sink_code = (
            "import socket\n"
            "s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)\n"
            "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)\n"
            f"s.bind(('0.0.0.0',{int(args.dst_port)}))\n"
            "while True: s.recvfrom(65535)\n"
        )
        sink_cmd = wrap_scope_cmd(args.sink_scope, ["-c", sink_code])
        procs.append(subprocess.Popen(sink_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))

    tx_code = f"""
import socket, time
flows, pps, size = {int(args.flows)}, {int(args.pps)}, {int(args.size)}
bind_ip = {repr(args.src_ip.strip() or '0.0.0.0')}
dst = ({repr(args.dst_ip.strip())}, {int(args.dst_port)})
base_sport = {int(args.base_sport)}
socks = []
for i in range(max(1, flows)):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try: s.bind((bind_ip, base_sport + i))
    except OSError: s.bind((bind_ip, 0))
    s.setblocking(False)
    socks.append(s)
payload = (b'TRAFFIC-GEN|' + b'X' * size)[:max(16, size)]
seq, acc = 0, 0.0
while True:
    t0 = time.monotonic()
    acc += pps / 20.0
    batch = int(acc)
    acc -= batch
    for _ in range(batch):
        try: socks[seq % len(socks)].sendto(payload, dst)
        except OSError: pass
        seq += 1
    dt = 0.05 - (time.monotonic() - t0)
    if dt > 0: time.sleep(dt)
"""
    tx_cmd = wrap_scope_cmd(args.tx_scope, ["-c", tx_code])
    tx_proc = subprocess.Popen(tx_cmd)
    procs.append(tx_proc)

    print(
        f"[TRAFFIC RUNNING] {args.tx_scope} ({args.src_ip or 'auto'}) -> "
        f"{args.dst_ip}:{args.dst_port} | flows={args.flows} | pps={args.pps} | size={args.size}B"
        + (f" | sink={args.sink_scope}" if args.sink_scope else ""),
        flush=True,
    )
    tx_proc.wait()
    cleanup()


if __name__ == "__main__":
    main()
