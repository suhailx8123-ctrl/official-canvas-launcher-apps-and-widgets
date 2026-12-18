#!/usr/bin/env python3
import configparser
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HOME = Path.home()
CONFIG_DIR = HOME / ".config" / "omalauncher"
WIDGETS_DIR = CONFIG_DIR / "widgets"
LAYOUT_TOML = CONFIG_DIR / "home" / "layout.toml"
STYLE_TOML = CONFIG_DIR / "style" / "style.toml"
REMOVED_DIR = WIDGETS_DIR / ".removed"
LOCAL_APPS = HOME / ".local" / "share" / "applications"
DESKTOP_DIRS = [
    LOCAL_APPS,
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
]
XDG_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or (HOME / ".config"))
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME") or (HOME / ".local" / "share"))
XDG_STATE = Path(os.environ.get("XDG_STATE_HOME") or (HOME / ".local" / "state"))
XDG_CACHE = Path(os.environ.get("XDG_CACHE_HOME") or (HOME / ".cache"))

CACHE_SUBDIRS = {
    "cache",
    "Cache",
    "Code Cache",
    "GPUCache",
    "DawnCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "ShaderCache",
    "GrShaderCache",
    "CachedData",
    "CachedExtensionVSIXs",
    "CachedExtensions",
    "CachedProfilesData",
    "logs",
    "Crashpad",
    "CacheStorage",
}

PROTECTED_NAMES = {
    "",
    ".",
    "..",
    ".gemini",
    ".ssh",
    ".claude",
    ".codex",
    ".pi",
    ".qwen",
    ".config",
    ".local",
    ".cache",
    "omalauncher",
    "omarchy",
    "applications",
    "systemd",
    "dconf",
    "pulse",
    "gtk-3.0",
    "gtk-4.0",
    "fontconfig",
    "mime",
    "icons",
    "themes",
}

PROTECTED_PIDS = {1, os.getpid(), os.getppid()}
PROTECTED_COMMS = {
    "init",
    "proot",
    "omalauncher",
    "app-info-ctl",
    "app-info-backend.py",
    "owl-check",
    "owl-send",
    "dbus-daemon",
}


def run_cmd(args, timeout=4):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, r.stdout, r.stderr
    except Exception as e:
        return 1, "", str(e)


def dir_bytes(path: Path) -> int:
    try:
        if not path.exists():
            return 0
        if path.is_file() or path.is_symlink():
            return path.stat().st_size if path.exists() else 0
        rc, out, _ = run_cmd(["du", "-sb", str(path)], timeout=3)
        if rc == 0 and out.strip():
            return int(out.strip().split()[0])
    except Exception:
        pass
    return 0


def parse_key(raw_key: str):
    key = (raw_key or "").strip()
    if key.startswith("linux:"):
        return "linux", key[6:].removesuffix(".desktop")
    if key.startswith("l:"):
        return "linux", key[2:].removesuffix(".desktop")
    if key.startswith("widget:"):
        return "widget", key[7:]
    if key.startswith("owl:"):
        return "owl", key[4:]
    if key.startswith("o:"):
        return "owl", key[2:]
    if key.startswith("shortcut:") or key.startswith("s:"):
        return "shortcut", key.split(":", 1)[1]
    if key.startswith("a:"):
        return "android", key[2:]
    if key == "launcher:store":
        return "launcher", "store"
    if "." in key and "/" in key:
        return "android", key
    if key.endswith(".owl"):
        return "owl", key
    return "unknown", key


def find_desktop_file(desktop_id: str):
    target_name = f"{desktop_id}.desktop"
    for d in DESKTOP_DIRS:
        p = d / target_name
        if p.is_file():
            return p
    low = target_name.lower()
    for d in DESKTOP_DIRS:
        if not d.is_dir():
            continue
        try:
            for item in d.iterdir():
                if item.is_file() and item.name.lower() == low:
                    return item
        except Exception:
            pass
    return None


def parse_desktop_file(path: Path):
    cp = configparser.RawConfigParser(interpolation=None)
    cp.optionxform = str
    try:
        cp.read(path, encoding="utf-8")
    except Exception:
        return {}, []
    entry = dict(cp["Desktop Entry"]) if cp.has_section("Desktop Entry") else {}
    actions = []
    act_ids = [x for x in entry.get("Actions", "").split(";") if x.strip()]
    for aid in act_ids:
        sec = f"Desktop Action {aid}"
        if cp.has_section(sec):
            sec_d = cp[sec]
            actions.append({
                "id": aid,
                "name": sec_d.get("Name", aid),
                "exec": sec_d.get("Exec", ""),
            })
    return entry, actions


def extract_cmd_info(exec_line: str):
    if not exec_line:
        return "", "", ""
    try:
        tokens = shlex.split(exec_line)
    except Exception:
        tokens = exec_line.split()
    i = 0
    if i < len(tokens) and os.path.basename(tokens[i]) == "env":
        i += 1
        while i < len(tokens) and "=" in tokens[i] and not tokens[i].startswith("-"):
            i += 1
    cmd_token = tokens[i] if i < len(tokens) else ""
    cmd_base = os.path.basename(cmd_token) if cmd_token else ""
    cmd_path = shutil.which(cmd_token) or (shutil.which(cmd_base) if cmd_base else None) or ""
    return cmd_token, cmd_base, cmd_path


def parse_size_to_bytes(size_str: str) -> int:
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]?i?B)\s*$", size_str or "", re.I)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).lower()
    mult = {
        "b": 1,
        "kib": 1024,
        "kb": 1000,
        "mib": 1024 ** 2,
        "mb": 1000 ** 2,
        "gib": 1024 ** 3,
        "gb": 1000 ** 3,
    }.get(unit, 1)
    return int(val * mult)


def query_pacman(cmd_path: str, cmd_base: str, desktop_path: Path):
    candidates = []
    if cmd_path:
        candidates.append(cmd_path)
    if cmd_base:
        usr_bin = f"/usr/bin/{cmd_base}"
        if os.path.exists(usr_bin) and usr_bin not in candidates:
            candidates.append(usr_bin)
    if desktop_path and str(desktop_path).startswith("/usr/"):
        candidates.append(str(desktop_path))

    pkg_name = ""
    for cand in candidates:
        rc, out, _ = run_cmd(["pacman", "-Qo", cand], timeout=3)
        if rc == 0 and " is owned by " in out:
            tail = out.strip().split(" is owned by ", 1)[1].strip()
            pkg_name = tail.split()[0]
            break

    if not pkg_name:
        return None

    rc, out, _ = run_cmd(["pacman", "-Qi", pkg_name], timeout=4)
    if rc != 0:
        return {"name": pkg_name}

    info = {}
    cur_k = None
    for line in out.splitlines():
        if len(line) > 16 and line[16] == ":" and not line.startswith(" "):
            cur_k = line[:16].strip()
            info[cur_k] = line[17:].strip()
        elif cur_k and line.startswith(" "):
            info[cur_k] = (info[cur_k] + " " + line.strip()).strip()

    def split_list(val):
        if not val or val == "None":
            return []
        return [x for x in val.split() if x and x != "None"]

    ver = info.get("Version", "")
    files_db = Path(f"/var/lib/pacman/local/{info.get('Name', pkg_name)}-{ver}/files")
    file_count = 0
    if files_db.is_file():
        try:
            file_count = sum(
                1 for line in files_db.read_text(encoding="utf-8", errors="ignore").splitlines()
                if line and not line.startswith("%") and not line.endswith("/")
            )
        except Exception:
            file_count = 0

    return {
        "name": info.get("Name", pkg_name),
        "version": info.get("Version", ""),
        "description": info.get("Description", ""),
        "url": info.get("URL", ""),
        "arch": info.get("Architecture", ""),
        "licenses": info.get("Licenses", ""),
        "packager": info.get("Packager", ""),
        "buildDate": info.get("Build Date", ""),
        "installDate": info.get("Install Date", ""),
        "reason": info.get("Install Reason", ""),
        "installedSizeText": info.get("Installed Size", ""),
        "installedBytes": parse_size_to_bytes(info.get("Installed Size", "")),
        "depends": split_list(info.get("Depends On", "")),
        "requiredBy": split_list(info.get("Required By", "")),
        "fileCount": file_count,
    }


def candidate_tokens(desktop_id: str, entry: dict, cmd_base: str, pkg: dict):
    raw = []
    for val in [
        desktop_id,
        cmd_base,
        entry.get("StartupWMClass", ""),
        entry.get("Name", ""),
        (pkg or {}).get("name", ""),
    ]:
        if not val:
            continue
        v = val.strip()
        raw.append(v)
        # Strip reverse-DNS prefixes like org.xfce.mousepad -> mousepad
        if "." in v:
            raw.append(v.split(".")[-1])
        # Strip common suffixes
        for suf in ("-browser", "-bin", "-git", "-appimage"):
            if v.lower().endswith(suf):
                raw.append(v[: -len(suf)])

    # Known brand/config folder aliases
    lows = {x.lower() for x in raw if x}
    aliases = {
        "brave": ["BraveSoftware", "brave"],
        "codium": ["VSCodium", "codium"],
        "vscodium": ["VSCodium", "codium"],
        "code": ["Code", "vscode"],
        "firefox": ["mozilla"],
        "librewolf": ["librewolf"],
        "chromium": ["chromium"],
        "foot": ["foot"],
        "kitty": ["kitty"],
        "micro": ["micro"],
        "nvim": ["nvim"],
        "vim": ["vim"],
        "thunar": ["Thunar"],
        "mousepad": ["Mousepad"],
        "ristretto": ["ristretto"],
        "parole": ["parole"],
        "xfburn": ["xfburn"],
        "btop": ["btop"],
        "yazi": ["yazi"],
        "agy": ["antigravity"],
    }
    tokens = set()
    for x in raw:
        xl = x.lower().strip()
        if xl and xl not in PROTECTED_NAMES and len(xl) >= 2:
            tokens.add(xl)
    for k, vals in aliases.items():
        if k in lows or any(k in t for t in lows):
            for v in vals:
                tokens.add(v.lower())
    return tokens


def find_app_paths(desktop_id: str, entry: dict, cmd_base: str, pkg: dict):
    tokens = candidate_tokens(desktop_id, entry, cmd_base, pkg)
    data_paths = []
    cache_paths = []
    seen = set()

    def matches_name(name: str) -> bool:
        nl = name.lower()
        if nl in PROTECTED_NAMES or nl.endswith("-flags.conf"):
            return False
        if nl in tokens:
            return True
        for t in tokens:
            if len(t) >= 4 and (nl == t or nl == f"{t}-data"):
                return True
        return False

    # Check XDG cache first
    if XDG_CACHE.is_dir():
        try:
            for item in sorted(XDG_CACHE.iterdir(), key=lambda p: p.name.lower()):
                if matches_name(item.name):
                    b = dir_bytes(item)
                    cache_paths.append({"path": str(item), "bytes": b, "label": f"~/.cache/{item.name}"})
                    seen.add(str(item))
        except Exception:
            pass

    # Check XDG config / data / state
    roots = [
        ("~/.config", XDG_CONFIG),
        ("~/.local/share", XDG_DATA),
        ("~/.local/state", XDG_STATE),
    ]
    for prefix, root in roots:
        if not root.is_dir():
            continue
        try:
            for item in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if str(item) in seen or not matches_name(item.name):
                    continue
                total_b = dir_bytes(item)
                sub_cache_b = 0
                if item.is_dir():
                    # Look 1-2 levels deep for Electron/Chromium Cache dirs
                    for sub_root in [item] + [p for p in item.iterdir() if p.is_dir()]:
                        if sub_root.name in CACHE_SUBDIRS and sub_root != item:
                            cb = dir_bytes(sub_root)
                            sub_cache_b += cb
                            cache_paths.append({
                                "path": str(sub_root),
                                "bytes": cb,
                                "label": f"{prefix}/{item.name}/.../{sub_root.name}",
                            })
                            continue
                        if sub_root != item:
                            try:
                                for sub2 in sub_root.iterdir():
                                    if sub2.is_dir() and sub2.name in CACHE_SUBDIRS:
                                        cb = dir_bytes(sub2)
                                        sub_cache_b += cb
                                        cache_paths.append({
                                            "path": str(sub2),
                                            "bytes": cb,
                                            "label": f"{prefix}/{item.name}/{sub_root.name}/{sub2.name}",
                                        })
                            except Exception:
                                pass
                user_b = max(0, total_b - sub_cache_b)
                data_paths.append({
                    "path": str(item),
                    "bytes": user_b,
                    "label": f"{prefix}/{item.name}",
                })
                seen.add(str(item))
        except Exception:
            pass

    return data_paths, cache_paths


def find_flags_and_sandbox(desktop_id: str, cmd_base: str, cmd_path: str, exec_line: str):
    flags_file = ""
    no_sandbox = "--no-sandbox" in (exec_line or "")
    supports_sandbox = False

    candidates = []
    if cmd_path and os.path.isfile(cmd_path):
        try:
            with open(cmd_path, "rb") as f:
                head = f.read(4096).decode("utf-8", errors="ignore")
            m = re.search(r"([a-zA-Z0-9._-]+-flags\.conf)", head)
            if m:
                candidates.append(XDG_CONFIG / m.group(1))
            if "--no-sandbox" in head:
                no_sandbox = True
                supports_sandbox = True
        except Exception:
            pass

    if cmd_base:
        candidates.append(XDG_CONFIG / f"{cmd_base}-flags.conf")
        if cmd_base == "brave":
            candidates.append(XDG_CONFIG / "brave-flags.conf")
    candidates.append(XDG_CONFIG / f"{desktop_id}-flags.conf")

    for c in candidates:
        if c.is_file():
            flags_file = str(c)
            try:
                txt = c.read_text(encoding="utf-8", errors="ignore")
                for line in txt.splitlines():
                    s = line.strip()
                    if s and not s.startswith("#") and "--no-sandbox" in s:
                        no_sandbox = True
                supports_sandbox = True
            except Exception:
                pass
            break

    if not flags_file and candidates:
        flags_file = str(candidates[0])

    if cmd_base in ("chromium", "brave", "google-chrome", "codium", "code", "electron"):
        supports_sandbox = True

    is_wrapper = bool(cmd_path and cmd_path.startswith("/usr/local/bin/"))
    return flags_file, no_sandbox, supports_sandbox, is_wrapper


def find_running_processes(cmd_base: str, pkg_name: str):
    if not cmd_base or cmd_base in ("sh", "bash", "env", "python", "python3"):
        return {"isRunning": False, "processCount": 0, "cpuPct": 0.0, "memBytes": 0, "processes": []}

    rc, out, _ = run_cmd(["ps", "-eo", "pid,ppid,pcpu,rss,etime,comm,args", "--no-headers"], timeout=3)
    if rc != 0:
        return {"isRunning": False, "processCount": 0, "cpuPct": 0.0, "memBytes": 0, "processes": []}

    needles = {cmd_base.lower()}
    if pkg_name:
        needles.add(pkg_name.removesuffix("-bin").lower())
    if cmd_base == "codium":
        needles.add("electron")

    procs = []
    total_cpu = 0.0
    total_mem = 0
    for line in out.splitlines():
        parts = line.strip().split(None, 6)
        if len(parts) < 7:
            continue
        try:
            pid = int(parts[0])
            cpu = float(parts[2])
            rss_kb = int(parts[3])
        except ValueError:
            continue
        if pid in PROTECTED_PIDS:
            continue
        comm = parts[5]
        args = parts[6]
        if comm in PROTECTED_COMMS or "app-info-ctl" in args or "app-info-backend" in args:
            continue

        comm_l = comm.lower()
        args_first = os.path.basename(args.split()[0]).lower() if args else ""
        matched = (
            comm_l == cmd_base.lower()
            or args_first == cmd_base.lower()
            or any(f"/{n}" in args.lower() or f"/{n} " in args.lower() for n in needles if len(n) >= 4)
        )
        if matched:
            mem_b = rss_kb * 1024
            total_cpu += cpu
            total_mem += mem_b
            procs.append({
                "pid": pid,
                "comm": comm,
                "cpu": round(cpu, 1),
                "memBytes": mem_b,
                "etime": parts[4],
                "args": args[:120],
            })

    return {
        "isRunning": len(procs) > 0,
        "processCount": len(procs),
        "cpuPct": round(total_cpu, 1),
        "memBytes": total_mem,
        "processes": procs[:20],
    }


def read_mime_defaults(desktop_id: str, entry: dict):
    raw_mimes = [m.strip() for m in entry.get("MimeType", "").split(";") if m.strip()]
    if not raw_mimes:
        return []

    defaults = {}
    for p in [XDG_CONFIG / "mimeapps.list", LOCAL_APPS / "mimeapps.list"]:
        if p.is_file():
            try:
                cp = configparser.RawConfigParser(interpolation=None)
                cp.optionxform = str
                cp.read(p, encoding="utf-8")
                if cp.has_section("Default Applications"):
                    for k, v in cp["Default Applications"].items():
                        defaults.setdefault(k, v.split(";")[0].strip())
            except Exception:
                pass

    cache = {}
    cache_path = Path("/usr/share/applications/mimeinfo.cache")
    if cache_path.is_file():
        try:
            for line in cache_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if "=" in line and not line.startswith("["):
                    k, v = line.split("=", 1)
                    cache[k.strip()] = v.split(";")[0].strip()
        except Exception:
            pass

    target = f"{desktop_id}.desktop"
    result = []
    for m in raw_mimes[:20]:
        cur = defaults.get(m) or cache.get(m) or ""
        result.append({
            "mime": m,
            "currentDefault": cur.removesuffix(".desktop") if cur else "None",
            "isDefault": cur == target,
        })
    return result


def get_omalauncher_folders():
    rc, out, _ = run_cmd(["omalauncher", "folders"], timeout=2)
    if rc == 0 and out.strip():
        try:
            data = json.loads(out)
            if isinstance(data, list):
                return [x.get("name", "") for x in data if isinstance(x, dict) and x.get("name")]
        except Exception:
            pass
    return []


def inspect_linux(raw_key: str, desktop_id: str):
    desktop_path = find_desktop_file(desktop_id)
    if not desktop_path:
        return {"key": raw_key, "kind": "linux", "id": desktop_id, "found": False}

    entry, actions = parse_desktop_file(desktop_path)
    exec_line = entry.get("Exec", "")
    cmd_token, cmd_base, cmd_path = extract_cmd_info(exec_line)
    pkg = query_pacman(cmd_path, cmd_base, desktop_path)
    data_paths, cache_paths = find_app_paths(desktop_id, entry, cmd_base, pkg)

    app_bytes = (pkg or {}).get("installedBytes", 0)
    if app_bytes == 0 and cmd_path and os.path.exists(cmd_path):
        try:
            app_bytes = os.path.getsize(cmd_path)
        except Exception:
            app_bytes = 0
    data_bytes = sum(x["bytes"] for x in data_paths)
    cache_bytes = sum(x["bytes"] for x in cache_paths)

    flags_file, no_sandbox, supports_sandbox, is_wrapper = find_flags_and_sandbox(
        desktop_id, cmd_base, cmd_path, exec_line
    )
    running = find_running_processes(cmd_base, (pkg or {}).get("name", ""))
    defaults = read_mime_defaults(desktop_id, entry)
    categories = [c.strip() for c in entry.get("Categories", "").split(";") if c.strip()]
    keywords = [k.strip() for k in entry.get("Keywords", "").split(";") if k.strip()]
    notif_muted = entry.get("X-GNOME-UsesNotifications", "").strip().lower() == "false"

    return {
        "key": raw_key,
        "kind": "linux",
        "id": desktop_id,
        "found": True,
        "name": entry.get("Name", desktop_id),
        "genericName": entry.get("GenericName", ""),
        "comment": entry.get("Comment", ""),
        "iconName": entry.get("Icon", ""),
        "desktopPath": str(desktop_path),
        "isUserDesktop": str(desktop_path).startswith(str(LOCAL_APPS)),
        "execLine": exec_line,
        "cmdToken": cmd_token,
        "cmdBase": cmd_base,
        "cmdPath": cmd_path,
        "isWrapper": is_wrapper,
        "terminal": entry.get("Terminal", "").strip().lower() == "true",
        "startupWMClass": entry.get("StartupWMClass", ""),
        "categories": categories,
        "keywords": keywords,
        "pkg": pkg,
        "storage": {
            "appBytes": app_bytes,
            "dataBytes": data_bytes,
            "cacheBytes": cache_bytes,
            "totalBytes": app_bytes + data_bytes + cache_bytes,
            "dataPaths": data_paths,
            "cachePaths": cache_paths,
            "flagsFile": flags_file,
        },
        "running": running,
        "defaults": defaults,
        "actions": actions,
        "notifications": {
            "muted": notif_muted,
        },
        "permissions": {
            "noSandbox": no_sandbox,
            "supportsSandbox": supports_sandbox,
            "flagsFile": flags_file,
            "folders": get_omalauncher_folders(),
            "sdcardWritable": os.access("/sdcard", os.W_OK),
            "displayMode": "Terminal" if entry.get("Terminal", "").strip().lower() == "true" else "Wayland / GUI",
        },
    }


def read_toml_safe(path: Path):
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return {}


def get_widget_placement(owl_file: str, owl_type: str):
    layout = read_toml_safe(LAYOUT_TOML)
    style = read_toml_safe(STYLE_TOML)
    placements = []

    pages = layout.get("page") or []
    for idx, pg in enumerate(pages, start=1):
        if pg.get("face") == owl_file:
            placements.append(f"Home page {idx} (face)")
        for t in pg.get("tiles") or []:
            if t.get("widget") == owl_file:
                x = t.get("x")
                y = t.get("y")
                w = t.get("w")
                h = t.get("h")
                pos = f"x={x}, y={y}" if x is not None and y is not None else "auto"
                sz = f"{w}×{h}" if w is not None and h is not None else "default"
                placements.append(f"Home page {idx} · {pos} · {sz}")

    gestures = style.get("gestures") or {}
    for g_name in ("swipe-up", "swipe-down", "double-tap"):
        if gestures.get(g_name) == owl_file:
            placements.append(f"Gesture: {g_name}")
    if owl_file == "drawer.owl" and not gestures.get("swipe-up"):
        placements.append("Default app drawer (swipe-up)")
    if owl_file == "strip.owl":
        placements.append("Recent apps strip above bar")
    if owl_file == "keybar.owl":
        placements.append("Terminal keybar")
    if style.get("wallpaper") == owl_file:
        placements.append("Home wallpaper")
    if style.get("lock-wallpaper") == owl_file:
        placements.append("Lock screen wallpaper")

    if not placements and owl_type in ("widget", "face"):
        return {"onHome": False, "summary": "Placed automatically or off home"}
    if not placements:
        return {"onHome": False, "summary": "Inactive / not picked"}
    return {"onHome": True, "summary": " · ".join(placements)}


def cmd_list_widgets():
    items = []
    if not WIDGETS_DIR.is_dir():
        return items
    for p in sorted(WIDGETS_DIR.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or not p.name.endswith(".owl") or p.name.startswith("."):
            continue
        try:
            src = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        m = re.search(r'^\s*(app|widget|face|panel|strip|keybar|wallpaper)\s+"([^"]+)"', src, re.M)
        if not m:
            continue
        owl_type = m.group(1)
        if owl_type == "app":
            continue
        name = m.group(2)
        placement = get_widget_placement(p.name, owl_type)
        err_path = WIDGETS_DIR / ".errors" / f"{p.name}.txt"
        has_error = err_path.is_file() and err_path.stat().st_size > 0
        items.append({
            "key": f"widget:{p.name}",
            "kind": "widget",
            "owlType": owl_type,
            "file": p.name,
            "name": name,
            "placement": placement["summary"],
            "onHome": placement["onHome"],
            "hasError": has_error,
        })
    return items


def inspect_owl(raw_key: str, owl_file: str, forced_kind: str = "owl"):
    path = WIDGETS_DIR / owl_file
    if not path.is_file():
        return {"key": raw_key, "kind": forced_kind, "id": owl_file, "found": False}

    try:
        src = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        src = ""

    header_m = re.search(r'^\s*(app|widget|face|panel|strip|keybar|wallpaper)\s+"([^"]+)"', src, re.M)
    owl_type = header_m.group(1) if header_m else "app"
    owl_name = header_m.group(2) if header_m else owl_file.removesuffix(".owl")
    kind = "widget" if (forced_kind == "widget" or owl_type != "app") else "owl"

    meta = {}
    meta_m = re.search(r"meta\s*\{([^}]*)\}", src, re.S)
    if meta_m:
        body = meta_m.group(1)
        for k in ("description", "version", "license", "category"):
            km = re.search(rf'\b{k}\s*:\s*"([^"]*)"', body)
            if km:
                meta[k] = km.group(1)
        om = re.search(r"\bowl\s*:\s*([0-9]+)", body)
        if om:
            meta["owl"] = int(om.group(1))

    widget_props = {}
    for prop in ("page", "order", "size", "minSize", "fps", "lock"):
        pm = re.search(rf'^\s*{prop}\s*:\s*([^\n/]+)', src, re.M)
        if pm:
            widget_props[prop] = pm.group(1).strip()
    widget_props["hasScreen"] = bool(re.search(r'^\s*screen\s*\{', src, re.M))

    caps = []
    cap_checks = [
        ("android.location", "Location (approximate)"),
        ("android.calendar", "Calendar events"),
        ("android.calls", "Calls & contacts"),
        ("android.sms", "SMS text messages"),
        ("android.notifications", "Phone notifications"),
        ("android.media", "Media playback controls"),
        ("android.airpods", "Bluetooth / AirPods"),
        ("android.speech", "Microphone / speech dictation"),
        ("android.motion", "Motion sensors (gyro / accel)"),
        ("android.drawer", "Installed apps list"),
        ("android.battery", "Battery status"),
        ("android.power", "Power & charging"),
        ("android.network", "Network usage"),
        ("paste(", "Clipboard read"),
        ("pickImage", "Photo picker"),
        ("cmd(", "Linux shell commands"),
        ("terminal(", "Terminal launch"),
        ("run(", "Background shell execution"),
        ("file(", "Local file access"),
    ]
    for needle, label in cap_checks:
        if needle in src:
            caps.append(label)

    ignored_hosts = {"www.w3.org", "schemas.android.com"}
    hosts = sorted(
        h for h in set(re.findall(r'https?://([a-zA-Z0-9.-]+)', src) + re.findall(r'wss?://([a-zA-Z0-9.-]+)', src))
        if h not in ignored_hosts
    )
    req_m = re.search(r"requires\s*\{([^}]*)\}", src, re.S)
    requires_text = req_m.group(1).strip() if req_m else ""

    app_bytes = path.stat().st_size
    cache_paths = []
    for p in [
        WIDGETS_DIR / ".preview" / f"{owl_file}.png",
        WIDGETS_DIR / ".preview" / f"{owl_file}.screen.png",
        WIDGETS_DIR / ".preview" / f"{owl_file}.later.png",
        WIDGETS_DIR / ".errors" / f"{owl_file}.txt",
    ]:
        if p.is_file():
            cache_paths.append({"path": str(p), "bytes": p.stat().st_size, "label": f"widgets/{p.parent.name}/{p.name}"})

    cache_bytes = sum(x["bytes"] for x in cache_paths)
    err_path = WIDGETS_DIR / ".errors" / f"{owl_file}.txt"
    errors_text = err_path.read_text(encoding="utf-8", errors="ignore").strip() if err_path.is_file() else ""

    chk_path = WIDGETS_DIR / ".check" / f"{owl_file}.txt"
    check_text = chk_path.read_text(encoding="utf-8", errors="ignore").strip() if chk_path.is_file() else ""

    placement = get_widget_placement(owl_file, owl_type)

    return {
        "key": raw_key,
        "kind": kind,
        "id": owl_file,
        "found": True,
        "name": owl_name,
        "owlType": owl_type,
        "path": str(path),
        "meta": meta,
        "widgetProps": widget_props,
        "placement": placement,
        "hasPersist": bool(re.search(r"\bstate\s+[a-zA-Z0-9_]+\s*=.*\bpersist\b", src)),
        "hasSecret": bool(re.search(r"\bstate\s+[a-zA-Z0-9_]+\s*=.*\bsecret\b", src)),
        "capabilities": caps,
        "hosts": hosts[:20],
        "requires": requires_text,
        "errors": errors_text,
        "checkInfo": check_text,
        "storage": {
            "appBytes": app_bytes,
            "dataBytes": 0,
            "cacheBytes": cache_bytes,
            "totalBytes": app_bytes + cache_bytes,
            "dataPaths": [],
            "cachePaths": cache_paths,
        },
        "running": {"isRunning": False, "processCount": 0, "cpuPct": 0.0, "memBytes": 0, "processes": []},
        "defaults": [],
        "actions": [],
    }


def inspect_android(raw_key: str, android_id: str):
    profile = "personal"
    clean = android_id
    if "@" in clean:
        clean, prof = clean.rsplit("@", 1)
        if prof == "work" or prof.isdigit():
            profile = "work" if prof == "work" else f"profile {prof}"
    pkg = clean.split("/", 1)[0]
    return {
        "key": raw_key,
        "kind": "android",
        "id": pkg,
        "component": clean,
        "profile": profile,
        "found": True,
        "storage": {"appBytes": 0, "dataBytes": 0, "cacheBytes": 0, "totalBytes": 0, "dataPaths": [], "cachePaths": []},
        "running": {"isRunning": False, "processCount": 0, "cpuPct": 0.0, "memBytes": 0, "processes": []},
        "defaults": [],
        "actions": [],
    }


def cmd_inspect(raw_key: str):
    kind, ident = parse_key(raw_key)
    if kind == "linux":
        return inspect_linux(raw_key, ident)
    if kind in ("owl", "widget"):
        return inspect_owl(raw_key, ident, forced_kind=kind)
    if kind == "android":
        return inspect_android(raw_key, ident)
    return {"key": raw_key, "kind": kind, "id": ident, "found": True}


def safe_delete_path(p: Path):
    sp = str(p.resolve())
    home_str = str(HOME.resolve())
    if not sp.startswith(home_str + "/"):
        return False
    if p.name in PROTECTED_NAMES:
        return False
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
        return True
    if p.exists() or p.is_symlink():
        p.unlink(missing_ok=True)
        return True
    return False


def cmd_clear_cache(raw_key: str):
    info = cmd_inspect(raw_key)
    paths = info.get("storage", {}).get("cachePaths", [])
    removed = 0
    freed = 0
    for item in paths:
        p = Path(item["path"])
        if safe_delete_path(p):
            removed += 1
            freed += int(item.get("bytes", 0))
    return {"ok": True, "action": "clear-cache", "removed": removed, "freedBytes": freed}


def cmd_clear_data(raw_key: str):
    info = cmd_inspect(raw_key)
    if info.get("kind") == "linux":
        cmd_force_stop(raw_key)
    removed = 0
    freed = 0
    for item in info.get("storage", {}).get("cachePaths", []) + info.get("storage", {}).get("dataPaths", []):
        p = Path(item["path"])
        if safe_delete_path(p):
            removed += 1
            freed += int(item.get("bytes", 0))
    return {"ok": True, "action": "clear-data", "removed": removed, "freedBytes": freed}


def cmd_force_stop(raw_key: str):
    info = cmd_inspect(raw_key)
    procs = info.get("running", {}).get("processes", [])
    stopped = 0
    for pr in procs:
        pid = int(pr["pid"])
        if pid in PROTECTED_PIDS:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            stopped += 1
        except ProcessLookupError:
            pass
        except Exception:
            pass
    if stopped:
        time.sleep(0.25)
        for pr in procs:
            pid = int(pr["pid"])
            try:
                os.kill(pid, 0)
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except Exception:
                pass
    return {"ok": True, "action": "force-stop", "stopped": stopped}


def cmd_kill_pid(pid_str: str):
    try:
        pid = int(pid_str)
    except ValueError:
        return {"ok": False, "error": "Invalid PID"}
    if pid in PROTECTED_PIDS:
        return {"ok": False, "error": "Protected PID"}
    try:
        os.kill(pid, signal.SIGTERM)
        return {"ok": True, "action": "kill-pid", "pid": pid}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def cmd_toggle_sandbox(raw_key: str):
    info = cmd_inspect(raw_key)
    if info.get("kind") != "linux":
        return {"ok": False, "error": "Linux apps only"}
    perm = info.get("permissions", {})
    flags_file = perm.get("flagsFile", "")
    if not flags_file:
        return {"ok": False, "error": "No flags file target"}
    p = Path(flags_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = p.read_text(encoding="utf-8", errors="ignore").splitlines() if p.is_file() else []
    has_flag = any(l.strip() == "--no-sandbox" for l in lines)
    if has_flag:
        new_lines = [l for l in lines if l.strip() != "--no-sandbox"]
    else:
        new_lines = lines + ["--no-sandbox"]
    p.write_text("\n".join(new_lines) + ("\n" if new_lines else ""), encoding="utf-8")
    return {"ok": True, "action": "toggle-sandbox", "noSandbox": not has_flag}


def cmd_set_default(raw_key: str, mime: str):
    kind, ident = parse_key(raw_key)
    if kind != "linux":
        return {"ok": False, "error": "Linux apps only"}
    rc, _, err = run_cmd(["xdg-mime", "default", f"{ident}.desktop", mime], timeout=3)
    return {"ok": rc == 0, "action": "set-default", "mime": mime, "error": err.strip()}


def cmd_set_all_defaults(raw_key: str):
    info = cmd_inspect(raw_key)
    ident = info.get("id", "")
    count = 0
    for d in info.get("defaults", []):
        rc, _, _ = run_cmd(["xdg-mime", "default", f"{ident}.desktop", d["mime"]], timeout=3)
        if rc == 0:
            count += 1
    return {"ok": True, "action": "set-all-defaults", "count": count}


def ensure_local_desktop(desktop_id: str) -> Path:
    LOCAL_APPS.mkdir(parents=True, exist_ok=True)
    local_p = LOCAL_APPS / f"{desktop_id}.desktop"
    if not local_p.is_file():
        src = find_desktop_file(desktop_id)
        if src:
            shutil.copy2(src, local_p)
    return local_p


def cmd_toggle_notifications(raw_key: str):
    kind, ident = parse_key(raw_key)
    if kind != "linux":
        return {"ok": False, "error": "Linux apps only"}
    local_p = ensure_local_desktop(ident)
    if not local_p.is_file():
        return {"ok": False, "error": "Desktop file not found"}
    lines = local_p.read_text(encoding="utf-8", errors="ignore").splitlines()
    muted = any(l.strip() == "X-GNOME-UsesNotifications=false" for l in lines)
    filtered = [l for l in lines if not l.strip().startswith("X-GNOME-UsesNotifications=")]
    if not muted:
        # insert inside [Desktop Entry]
        out = []
        inserted = False
        for l in filtered:
            out.append(l)
            if not inserted and l.strip() == "[Desktop Entry]":
                out.append("X-GNOME-UsesNotifications=false")
                inserted = True
        if not inserted:
            out.append("X-GNOME-UsesNotifications=false")
        filtered = out
    local_p.write_text("\n".join(filtered) + "\n", encoding="utf-8")
    return {"ok": True, "action": "toggle-notifications", "muted": not muted}


def cmd_test_notify(raw_key: str):
    info = cmd_inspect(raw_key)
    name = info.get("name") or raw_key
    run_cmd(["omalauncher", "notify", name, f"Test notification for {name}"], timeout=3)
    return {"ok": True, "action": "test-notify"}


def cmd_launch_action(raw_key: str, action_id: str):
    info = cmd_inspect(raw_key)
    for act in info.get("actions", []):
        if act["id"] == action_id and act.get("exec"):
            clean = re.sub(r"\s+%[fFuUick]", "", act["exec"]).strip()
            subprocess.Popen(
                clean,
                shell=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "action": "launch-action", "id": action_id}
    return {"ok": False, "error": "Action not found"}


def cmd_open_source(raw_key: str):
    kind, ident = parse_key(raw_key)
    if kind in ("owl", "widget"):
        p = WIDGETS_DIR / ident
        if p.is_file():
            subprocess.Popen(
                ["omarchy-edit", str(p)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return {"ok": True, "action": "open-source"}
    return {"ok": False, "error": "Not an owl file"}


def cmd_open_layout():
    if LAYOUT_TOML.is_file():
        subprocess.Popen(
            ["omarchy-edit", str(LAYOUT_TOML)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return {"ok": True, "action": "open-layout"}
    return {"ok": False, "error": "layout.toml not found"}


def cmd_remove_widget(raw_key: str):
    kind, ident = parse_key(raw_key)
    if kind != "widget":
        return {"ok": False, "error": "Not a widget"}
    p = WIDGETS_DIR / ident
    if not p.is_file():
        return {"ok": False, "error": "Widget file not found"}
    if ident in ("drawer.owl", "strip.owl", "keybar.owl"):
        return {"ok": False, "error": f"Cannot remove core system file {ident}"}
    REMOVED_DIR.mkdir(parents=True, exist_ok=True)
    dest = REMOVED_DIR / ident
    shutil.move(str(p), str(dest))
    return {"ok": True, "action": "remove-widget", "file": ident}


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "Missing command"}))
        return 2
    cmd = sys.argv[1]
    arg1 = sys.argv[2] if len(sys.argv) > 2 else ""
    arg2 = sys.argv[3] if len(sys.argv) > 3 else ""

    if cmd == "list-widgets":
        res = cmd_list_widgets()
    elif cmd == "inspect":
        res = cmd_inspect(arg1)
    elif cmd == "clear-cache":
        res = cmd_clear_cache(arg1)
    elif cmd == "clear-data":
        res = cmd_clear_data(arg1)
    elif cmd == "force-stop":
        res = cmd_force_stop(arg1)
    elif cmd == "kill-pid":
        res = cmd_kill_pid(arg1)
    elif cmd == "toggle-sandbox":
        res = cmd_toggle_sandbox(arg1)
    elif cmd == "set-default":
        res = cmd_set_default(arg1, arg2)
    elif cmd == "set-all-defaults":
        res = cmd_set_all_defaults(arg1)
    elif cmd == "toggle-notifications":
        res = cmd_toggle_notifications(arg1)
    elif cmd == "test-notify":
        res = cmd_test_notify(arg1)
    elif cmd == "launch-action":
        res = cmd_launch_action(arg1, arg2)
    elif cmd == "open-source":
        res = cmd_open_source(arg1)
    elif cmd == "open-layout":
        res = cmd_open_layout()
    elif cmd == "remove-widget":
        res = cmd_remove_widget(arg1)
    else:
        res = {"ok": False, "error": f"Unknown command: {cmd}"}

    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
