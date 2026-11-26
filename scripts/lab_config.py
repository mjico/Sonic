#!/usr/bin/env python3
"""
跨平台统一配置加载与运行环境自动探测模块（零第三方依赖）
读取顺序（高优先级覆盖低优先级）：
  1. 进程环境变量 (os.environ)
  2. 仓库根目录 lab.env（用户本机覆盖配置，不入 Git）
  3. 仓库根目录 lab.env.example（默认模板配置）
"""

import os
import re
import subprocess

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPTS_DIR, ".."))
DOCS_DIR = os.path.join(REPO_ROOT, "docs")


def _parse_env_file(filepath: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if not os.path.isfile(filepath):
        return result
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("export "):
                    line = line[len("export "):].strip()
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()
                if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                    v = v[1:-1]
                elif " #" in v:
                    v = v.split(" #", 1)[0].strip()
                if k:
                    result[k] = v
    except OSError:
        pass
    return result


def load_config() -> dict[str, str]:
    cfg: dict[str, str] = {}
    cfg.update(_parse_env_file(os.path.join(REPO_ROOT, "lab.env.example")))
    cfg.update(_parse_env_file(os.path.join(REPO_ROOT, "lab.env")))
    for k in list(cfg.keys()):
        if k in os.environ and os.environ[k] != "":
            cfg[k] = os.environ[k]
    return cfg


CFG = load_config()


def get_str(key: str, default: str = "") -> str:
    return os.environ.get(key) or CFG.get(key, default)


def get_int(key: str, default: int = 0) -> int:
    val = get_str(key, str(default))
    try:
        return int(val)
    except ValueError:
        return default


def get_bool(key: str, default: bool = False) -> bool:
    val = get_str(key, "").strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return default


def is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        with open("/proc/sys/kernel/osrelease", "r", encoding="utf-8") as f:
            rel = f.read().lower()
            return "microsoft" in rel or "wsl" in rel
    except OSError:
        return False


def apply_custom_teamd_env() -> str:
    """根据 USE_CUSTOM_TEAMD 配置决定是否把私有编译的 teamd/libteam 注入当前进程及子进程环境"""
    mode = get_str("USE_CUSTOM_TEAMD", "auto").strip().lower()
    prefix = get_str("LIBTEAM_PREFIX", "/opt/libteam-dev").strip()
    bin_dir = os.path.join(prefix, "bin")
    lib_dir = os.path.join(prefix, "lib")
    custom_teamd = os.path.join(bin_dir, "teamd")

    use_custom = False
    if mode in ("true", "1", "yes", "on"):
        use_custom = True
    elif mode == "auto" and os.path.isfile(custom_teamd) and os.access(custom_teamd, os.X_OK):
        use_custom = True

    if use_custom:
        cur_path = os.environ.get("PATH", "")
        path_parts = [p for p in cur_path.split(":") if p]
        if bin_dir not in path_parts:
            os.environ["PATH"] = f"{bin_dir}:{cur_path}" if cur_path else bin_dir

        cur_ld = os.environ.get("LD_LIBRARY_PATH", "")
        ld_parts = [p for p in cur_ld.split(":") if p]
        if lib_dir not in ld_parts:
            os.environ["LD_LIBRARY_PATH"] = f"{lib_dir}:{cur_ld}" if cur_ld else lib_dir
        return custom_teamd

    # 查找当前系统默认 teamd
    try:
        p = subprocess.run(["which", "teamd"], capture_output=True, text=True, timeout=2)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except Exception:
        pass
    return "/usr/bin/teamd"


def resolve_syslog_paths() -> tuple[str, str]:
    """返回 (主日志文件路径, 轮转日志文件路径)；若均不存在返回空字符串以便上层回退 journalctl"""
    cfg_val = get_str("SYSLOG_PATH", "auto").strip()
    if cfg_val and cfg_val.lower() != "auto":
        return cfg_val, f"{cfg_val}.1"

    candidates = [
        ("/var/log/syslog", "/var/log/syslog.1"),
        ("/var/log/messages", "/var/log/messages.1"),
    ]
    for main_p, rot_p in candidates:
        if os.path.exists(main_p):
            return main_p, rot_p
    return "/var/log/syslog", "/var/log/syslog.1"


def resolve_frr_bin_dir() -> str:
    """自动适配 Debian/Ubuntu (/usr/lib/frr) 与 RHEL/Rocky/Fedora (/usr/libexec/frr)"""
    cfg_val = get_str("FRR_BIN_DIR", "auto").strip()
    if cfg_val and cfg_val.lower() != "auto":
        return cfg_val.rstrip("/")

    for d in ("/usr/lib/frr", "/usr/libexec/frr", "/usr/sbin"):
        if os.path.isfile(os.path.join(d, "zebra")):
            return d
    return "/usr/lib/frr"


_CACHED_DEFAULT_IFACES: set[str] | None = None


def _detect_default_route_ifaces() -> set[str]:
    global _CACHED_DEFAULT_IFACES
    if _CACHED_DEFAULT_IFACES is not None:
        return _CACHED_DEFAULT_IFACES
    found: set[str] = set()
    try:
        p = subprocess.run(
            ["ip", "-o", "route", "show", "default"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if p.returncode == 0:
            for m in re.finditer(r"\bdev\s+(\S+)", p.stdout):
                found.add(m.group(1))
    except Exception:
        pass
    _CACHED_DEFAULT_IFACES = found
    return found


def get_protected_host_ifaces() -> set[str]:
    raw = get_str("PROTECTED_HOST_IFACES", "lo,eth0,docker0")
    protected = {x.strip() for x in raw.split(",") if x.strip()}
    protected.add("lo")
    if get_bool("PROTECT_DEFAULT_ROUTE_IFACE", True):
        protected |= _detect_default_route_ifaces()
    return protected


def is_protected_host_iface(ifname: str) -> bool:
    return ifname in get_protected_host_ifaces()
