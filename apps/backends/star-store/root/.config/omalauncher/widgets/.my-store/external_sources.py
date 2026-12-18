#!/usr/bin/env python3
import base64
import hashlib
import html
import json
import os
import re
import shutil
import ssl
import subprocess
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

WIDGETS_DIR = Path.home() / ".config/omalauncher/widgets"
MY_STORE_DIR = WIDGETS_DIR / ".my-store"
SOURCES_FILE = MY_STORE_DIR / "sources.json"
CACHE_FILE = MY_STORE_DIR / "cache.json"
REPOS_DIR = MY_STORE_DIR / "repos"
EXT_PREVIEWS_DIR = MY_STORE_DIR / "ext-previews"
UPLOADS_DIR = MY_STORE_DIR / "uploads"
STYLE_TOML = Path.home() / ".config/omalauncher/style/style.toml"
PREVIEW_DIR = WIDGETS_DIR / ".preview"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}

OFFICIAL_REPO_URL = "https://github.com/SimonSchubert/omarchy-widgets.git"
OFFICIAL_RAW_BASE = "https://raw.githubusercontent.com/SimonSchubert/omarchy-widgets/HEAD"
OFFICIAL_API_PRS = "https://api.github.com/repos/SimonSchubert/omarchy-widgets/pulls?state=open&per_page=20"

DEFAULT_SOURCES = [
    {
        "id": "official-repo",
        "name": "Official Store (omarchy-widgets)",
        "kind": "github_widgets",
        "url": OFFICIAL_REPO_URL,
        "enabled": True,
        "builtin": True,
        "pin": "",
        "lastSync": 0,
        "lastError": "",
        "count": 0,
    },
    {
        "id": "official-prs",
        "name": "omarchy-widgets Open PRs",
        "kind": "github_prs",
        "url": OFFICIAL_API_PRS,
        "enabled": True,
        "builtin": True,
        "pin": "",
        "lastSync": 0,
        "lastError": "",
        "count": 0,
    },
    {
        "id": "paired-devices",
        "name": "Paired Devices (omalauncher-sync)",
        "kind": "paired_devices",
        "url": "",
        "enabled": True,
        "builtin": True,
        "pin": "",
        "lastSync": 0,
        "lastError": "",
        "count": 0,
    },
    {
        "id": "phone-folders",
        "name": "Phone Folders & Downloads",
        "kind": "phone_folders",
        "url": "",
        "enabled": True,
        "builtin": True,
        "pin": "",
        "lastSync": 0,
        "lastError": "",
        "count": 0,
    },
    {
        "id": "linux-apps",
        "name": "Linux Desktop Apps & Packages",
        "kind": "linux_packages",
        "url": "",
        "enabled": True,
        "builtin": True,
        "pin": "",
        "lastSync": 0,
        "lastError": "",
        "count": 0,
    },
]

OWL_DIR_TO_TYPE = {
    "widgets": "widget",
    "apps": "app",
    "faces": "face",
    "panels": "panel",
    "keybars": "keybar",
    "strips": "strip",
    "wallpapers": "wallpaper",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_sources() -> list[dict]:
    MY_STORE_DIR.mkdir(parents=True, exist_ok=True)
    if SOURCES_FILE.is_file():
        try:
            data = json.loads(SOURCES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                changed = False
                for s in data:
                    if s.get("kind") in ("personal_git", "github_repo", "github_gist", "json_feed", "local_dir") and s.get("builtin", True):
                        s["builtin"] = False
                        changed = True
                    if s.get("kind") == "personal_git":
                        if "pushedFiles" not in s or not isinstance(s.get("pushedFiles"), list):
                            s["pushedFiles"] = []
                            changed = True
                        if "pushedCount" not in s:
                            s["pushedCount"] = len(s["pushedFiles"])
                            changed = True
                        if "pulledCount" not in s:
                            s["pulledCount"] = int(s.get("count", 0) or 0)
                            changed = True
                existing_ids = {s.get("id") for s in data}
                for ds in DEFAULT_SOURCES:
                    if ds["id"] not in existing_ids:
                        data.append(dict(ds))
                        changed = True
                if changed:
                    save_sources(data)
                return data
        except Exception:
            pass
    save_sources([dict(s) for s in DEFAULT_SOURCES])
    return [dict(s) for s in DEFAULT_SOURCES]


def save_sources(sources: list[dict]):
    MY_STORE_DIR.mkdir(parents=True, exist_ok=True)
    SOURCES_FILE.write_text(json.dumps(sources, indent=2, ensure_ascii=False), encoding="utf-8")


def load_cache() -> dict:
    if CACHE_FILE.is_file():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"syncedAt": 0, "items": [], "updates": [], "devices": [], "folders": [], "linux": []}


def save_cache(cache: dict):
    MY_STORE_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


def _normalize_pin(pin: str) -> str:
    return re.sub(r"[^0-9a-fA-F]", "", pin or "").lower()


def http_get_text(url: str, timeout: int = 10, pin: str = "", headers: dict | None = None) -> str:
    req_headers = {"User-Agent": "omalauncher-my-store/1.1", "Accept": "application/json, text/plain, */*"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)

    ctx = None
    norm_pin = _normalize_pin(pin)
    if url.startswith("https://") and norm_pin:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname
        port = parsed.port or 443
        with ssl.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as ssock:
                der = ssock.getpeercert(binary_form=True)
                actual = hashlib.sha256(der).hexdigest().lower()
                if actual != norm_pin:
                    raise RuntimeError(f"TLS pin mismatch (got {actual[:16]}…)")

    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read(2 * 1024 * 1024)
    return raw.decode("utf-8", errors="replace")


def parse_owl_quick(text: str, fallback_name: str = "") -> dict:
    owl_type = "widget"
    name = fallback_name
    m = re.search(
        r'^\s*(widget|app|face|panel|keybar|strip|wallpaper)\s+"([^"]+)"\s*\{',
        text,
        re.MULTILINE,
    )
    if m:
        owl_type = m.group(1)
        name = m.group(2)

    meta = {"owl": 1, "description": "", "version": "", "license": "", "category": ""}
    mm = re.search(r"\bmeta\s*\{([^}]*)\}", text, re.DOTALL)
    if mm:
        block = mm.group(1)
        om = re.search(r"\bowl\s*:\s*([0-9]+)", block)
        if om:
            meta["owl"] = int(om.group(1))
        for field in ("description", "version", "license", "category"):
            fm = re.search(rf'\b{field}\s*:\s*"((?:\\.|[^"\\])*)"', block)
            if fm:
                meta[field] = fm.group(1).replace('\\"', '"')

    size_m = re.search(r"^\s*size\s*:\s*([0-9]+x[0-9]+)", text, re.MULTILINE)
    return {
        "owlType": owl_type,
        "name": name or fallback_name,
        "owlLevel": meta["owl"],
        "description": meta["description"],
        "version": meta["version"],
        "license": meta["license"],
        "category": meta["category"],
        "declaredSize": size_m.group(1) if size_m else "",
    }


def analyze_owl_safety(code: str, target_file: str = "") -> dict:
    meta = parse_owl_quick(code, target_file.removesuffix(".owl"))
    commands = []
    for cm in re.finditer(r'\b(cmd|stream|run|terminal)\s*\(\s*("""[\s\S]*?"""|"[^"]*"|\'[^\']*\')', code):
        fn_name = cm.group(1)
        snippet = cm.group(2).strip("\"'").replace("\n", " ")
        commands.append(f"{fn_name}: {snippet[:120]}")

    urls = []
    for um in re.finditer(r'https?://[^\s"\'\)\},]+', code):
        u = um.group(0)
        if u not in urls:
            urls.append(u)

    android_caps = []
    for am in re.finditer(r"\bandroid\.[A-Za-z0-9_]+", code):
        c = am.group(0)
        if c not in android_caps:
            android_caps.append(c)
    for act in ("paste(", "pickImage(", "pickImages(", "appAction(", "ask(", "calls(", "sms(", "location(", "calendar("):
        if act in code:
            cap = act.rstrip("(")
            if cap not in android_caps:
                android_caps.append(cap)

    pacman_reqs = []
    rm = re.search(r"\brequires\s*\{([^}]*)\}", code, re.DOTALL)
    if rm:
        pm = re.search(r"\bpacman\s*:\s*\[([^\]]*)\]", rm.group(1))
        if pm:
            pacman_reqs = re.findall(r'"([^"]+)"', pm.group(1))

    warnings = []
    if re.search(r"rm\s+-rf\b|curl\s+[^|]*\|\s*(?:ba)?sh|sudo\b", code):
        warnings.append("Contains potentially destructive or piped shell command")
    if re.search(r'\b(cmd|stream|run|terminal)\s*\([^)]*\$\{(?!sh\()', code):
        warnings.append("Interpolates value into shell command without sh()")
    if re.search(r"http://", code):
        warnings.append("References plain http:// URL")
    if re.search(r"\bstate\s+\w+.*\bsecret\b", code):
        warnings.append("Uses encrypted secret state (token/password)")

    exists_locally = bool(target_file and (WIDGETS_DIR / target_file).is_file())
    return {
        "meta": meta,
        "commands": commands[:20],
        "urls": urls[:20],
        "androidCaps": android_caps[:20],
        "requires": pacman_reqs,
        "warnings": warnings,
        "existsLocally": exists_locally,
        "lines": len(code.splitlines()),
        "sizeBytes": len(code.encode("utf-8", errors="replace")),
        "codePreview": "\n".join(code.splitlines()[:60]),
    }


def _repo_slug_to_market_file(repo_path: str) -> tuple[str, str, str]:
    """Map widgets/user/name/widget.owl -> (owl_type, slug, target_file)."""
    parts = repo_path.split("/")
    if len(parts) >= 4 and parts[0] in OWL_DIR_TO_TYPE:
        owl_type = OWL_DIR_TO_TYPE[parts[0]]
        user = parts[1]
        pkg = parts[2]
        slug = f"{user}/{pkg}"
        prefix = "market-" if owl_type == "widget" else f"market-{owl_type}-"
        fn = f"{prefix}{user}-{pkg}.owl"
        return owl_type, slug, fn
    base = Path(repo_path).name
    return "widget", repo_path, base


def _git_clone_or_pull_treeless(repo_url: str, dest: Path, full_checkout: bool = False) -> bool:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if (dest / ".git").is_dir():
        cur = subprocess.run(
            ["git", "-C", str(dest), "remote", "get-url", "origin"],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )
        current_url = cur.stdout.strip() if cur.returncode == 0 else ""
        if current_url != repo_url:
            shutil.rmtree(dest, ignore_errors=True)
        else:
            r = subprocess.run(["git", "-C", str(dest), "fetch", "--depth=1", "origin"], env=env, capture_output=True, text=True, timeout=25)
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout or "git fetch failed").strip()[:160])
            if full_checkout:
                subprocess.run(["git", "-C", str(dest), "reset", "--hard", "FETCH_HEAD"], env=env, capture_output=True, timeout=15)
            else:
                subprocess.run(["git", "-C", str(dest), "update-ref", "HEAD", "FETCH_HEAD"], env=env, capture_output=True, timeout=10)
            return True
    elif dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "clone", "--depth=1"]
    if not full_checkout:
        cmd += ["--filter=blob:none", "--no-checkout"]
    cmd += [repo_url, str(dest)]
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "git clone failed").strip()[:160])
    return True


def _load_installed_market_map() -> dict:
    market = {}
    for mp in WIDGETS_DIR.glob(".market*.json"):
        try:
            data = json.loads(mp.read_text(encoding="utf-8")).get("data", {})
            for slug, info in data.items():
                market[slug] = info
        except Exception:
            pass
    return market


def _git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def _current_theme() -> str:
    if STYLE_TOML.is_file():
        try:
            with open(STYLE_TOML, "rb") as f:
                return str(tomllib.load(f).get("theme") or "tokyo-night")
        except Exception:
            pass
    return "tokyo-night"


def _pick_best_preview(avail_paths: list[str], theme: str) -> str:
    if not avail_paths:
        return ""
    by_suffix = {}
    for p in avail_paths:
        low = p.lower()
        by_suffix[low] = p
    # Check exact theme match first, then preview.png/webp, then any previews/ image
    for p in avail_paths:
        low = p.lower()
        if low.endswith(f"/previews/{theme.lower()}.webp") or low.endswith(f"/previews/{theme.lower()}.png"):
            return p
    for name in ("/preview.png", "/preview.webp", "/preview.jpg", "/screen.png"):
        for p in avail_paths:
            if p.lower().endswith(name):
                return p
    for p in avail_paths:
        if "/previews/" in p.lower():
            return p
    return avail_paths[0]


def _extract_raw_github_rel(url: str) -> str:
    prefix = "https://raw.githubusercontent.com/"
    if url.startswith(prefix):
        return url[len(prefix):]
    m = re.match(r"^https://github\.com/([^/]+/[^/]+)/raw/(.+)$", url)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return ""


def _cache_remote_image(url: str, pin: str = "") -> str:
    if not url or not url.startswith(("https://", "http://")):
        return ""
    EXT_PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if ext not in (".png", ".webp", ".jpg", ".jpeg", ".svg"):
        ext = ".png"
    out = EXT_PREVIEWS_DIR / f"{hashlib.sha1(url.encode()).hexdigest()[:16]}{ext}"
    if out.is_file() and out.stat().st_size > 0:
        return str(out)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "omalauncher-my-store/1.1"})
        ctx = None
        norm_pin = _normalize_pin(pin)
        if url.startswith("https://") and norm_pin:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, timeout=6, context=ctx) as resp:
            raw = resp.read(1024 * 1024)
        if raw:
            out.write_bytes(raw)
            return str(out)
    except Exception:
        pass
    return ""


def _sync_official_repo(src_cfg: dict) -> tuple[list[dict], list[dict]]:
    repo_dir = REPOS_DIR / "official"
    _git_clone_or_pull_treeless(src_cfg["url"], repo_dir, full_checkout=False)
    out = subprocess.run(
        ["git", "-C", str(repo_dir), "ls-tree", "-r", "HEAD"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if out.returncode != 0:
        raise RuntimeError("Failed to list official repo tree")

    market = _load_installed_market_map()
    installed_files = {p.name for p in WIDGETS_DIR.glob("*.owl") if not p.name.startswith(".")}
    theme = _current_theme()

    entries = []
    changed_candidates = []
    pkg_images: dict[str, list[str]] = {}

    for line in out.stdout.splitlines():
        if "\t" not in line:
            continue
        meta_part, rpath = line.split("\t", 1)
        parts = rpath.split("/")
        if len(parts) < 4 or parts[0] not in OWL_DIR_TO_TYPE:
            continue
        pkg_key = "/".join(parts[:3])
        low = rpath.lower()
        if low.endswith((".png", ".webp", ".jpg", ".jpeg")):
            pkg_images.setdefault(pkg_key, []).append(rpath)
            continue
        if not rpath.endswith(".owl"):
            continue
        if parts[-1] not in ("widget.owl", "app.owl", "face.owl", "panel.owl", "keybar.owl", "strip.owl", "wallpaper.owl"):
            continue
        oid = meta_part.split()[2]
        owl_type, slug, target_file = _repo_slug_to_market_file(rpath)
        entries.append((rpath, oid, owl_type, slug, target_file, pkg_key))

        local_p = WIDGETS_DIR / target_file
        if slug in market and local_p.is_file():
            local_raw = local_p.read_bytes()
            if _git_blob_sha1(local_raw) != oid:
                changed_candidates.append((rpath, oid, owl_type, slug, target_file, local_raw, pkg_key))

    updates = []
    remote_versions = {}
    for rpath, oid, owl_type, slug, target_file, local_raw, pkg_key in changed_candidates[:20]:
        try:
            code = http_get_text(f"{OFFICIAL_RAW_BASE}/{rpath}", timeout=6)
            remote_raw = code.encode("utf-8", errors="replace")
            remote_sha = sha256_bytes(remote_raw)
            m_info = market.get(slug, {})
            if m_info.get("sha256") and remote_sha != m_info["sha256"]:
                parsed = parse_owl_quick(code)
                edited_locally = sha256_bytes(local_raw) != m_info["sha256"]
                remote_versions[slug] = (parsed.get("version", ""), parsed.get("description", ""), remote_sha)
                prev_rel = _pick_best_preview(pkg_images.get(pkg_key, []), theme)
                updates.append({
                    "id": f"upd:{target_file}",
                    "sourceId": src_cfg["id"],
                    "sourceName": src_cfg["name"],
                    "sourceKind": "update",
                    "name": parsed.get("name") or target_file.removesuffix(".owl"),
                    "owlType": owl_type,
                    "slug": slug,
                    "targetFile": target_file,
                    "localVersion": m_info.get("version", ""),
                    "remoteVersion": parsed.get("version", ""),
                    "description": parsed.get("description", ""),
                    "editedLocally": edited_locally,
                    "previewRel": prev_rel,
                    "previewLocal": "",
                    "previewPrRel": "",
                    "inspectKind": "repo_file",
                    "inspectRef": f"official|{rpath}",
                })
        except Exception:
            pass

    items = []
    for rpath, oid, owl_type, slug, target_file, pkg_key in entries:
        author, pkg = slug.split("/", 1) if "/" in slug else ("", slug)
        installed = target_file in installed_files or slug in market
        rv = remote_versions.get(slug)
        prev_rel = _pick_best_preview(pkg_images.get(pkg_key, []), theme)
        local_prev = ""
        if installed:
            tp = PREVIEW_DIR / f"{target_file}.png"
            sp = PREVIEW_DIR / f"{target_file}.screen.png"
            if tp.is_file():
                local_prev = str(tp)
            elif sp.is_file():
                local_prev = str(sp)
        items.append({
            "id": f"off:{slug}",
            "sourceId": src_cfg["id"],
            "sourceName": "Official Store",
            "sourceKind": "official",
            "name": pkg.replace("-", " "),
            "author": author,
            "slug": slug,
            "owlType": owl_type,
            "targetFile": target_file,
            "version": rv[0] if rv else "",
            "description": rv[1] if rv else f"{slug} · {owl_type} from omarchy-widgets",
            "installed": installed,
            "hasUpdate": any(u["slug"] == slug for u in updates),
            "previewRel": prev_rel,
            "previewLocal": local_prev,
            "previewPrRel": "",
            "inspectKind": "repo_file",
            "inspectRef": f"official|{rpath}",
        })
    return items, updates


def _sync_official_prs(src_cfg: dict) -> list[dict]:
    txt = http_get_text(src_cfg["url"], timeout=10)
    prs = json.loads(txt)
    items = []
    if not isinstance(prs, list):
        return items
    theme = _current_theme()
    for pr in prs[:15]:
        num = pr.get("number")
        title = pr.get("title", f"PR #{num}")
        user = (pr.get("user") or {}).get("login", "")
        head = pr.get("head") or {}
        head_repo = (head.get("repo") or {}).get("full_name", "SimonSchubert/omarchy-widgets")
        head_sha = head.get("sha", "")
        try:
            ftxt = http_get_text(f"https://api.github.com/repos/SimonSchubert/omarchy-widgets/pulls/{num}/files", timeout=8)
            files = json.loads(ftxt)
        except Exception:
            files = []
        owl_files = [f for f in files if isinstance(f, dict) and str(f.get("filename", "")).endswith(".owl")]
        img_files = [f for f in files if isinstance(f, dict) and str(f.get("filename", "")).lower().endswith((".png", ".webp", ".jpg", ".jpeg"))]
        for f in owl_files[:4]:
            rpath = f["filename"]
            owl_type, slug, target_file = _repo_slug_to_market_file(rpath)
            raw_url = f.get("raw_url") or f"https://raw.githubusercontent.com/{head_repo}/{head_sha}/{rpath}"
            pkg_dir = str(Path(rpath).parent)
            matching_imgs = [im["filename"] for im in img_files if im["filename"].startswith(pkg_dir + "/")]
            best_img = _pick_best_preview(matching_imgs, theme)
            pr_rel = ""
            if best_img:
                # Look up its raw_url or construct raw.githubusercontent path
                im_obj = next((im for im in img_files if im["filename"] == best_img), None)
                im_raw = (im_obj or {}).get("raw_url") or f"https://raw.githubusercontent.com/{head_repo}/{head_sha}/{best_img}"
                pr_rel = _extract_raw_github_rel(im_raw)
            items.append({
                "id": f"pr:{num}:{rpath}",
                "sourceId": src_cfg["id"],
                "sourceName": f"PR #{num}",
                "sourceKind": "pr",
                "name": f"{title} ({Path(rpath).parent.name})",
                "author": f"@{user}",
                "slug": slug,
                "owlType": owl_type,
                "targetFile": target_file,
                "version": f"PR #{num}",
                "description": f"Open PR by @{user} · {rpath}",
                "installed": (WIDGETS_DIR / target_file).is_file(),
                "hasUpdate": False,
                "previewRel": "",
                "previewLocal": "",
                "previewPrRel": pr_rel,
                "inspectKind": "raw_url",
                "inspectRef": raw_url,
            })
    return items


def _find_local_previews(owl_path: Path, theme: str) -> list[str]:
    parent = owl_path.parent
    out: list[str] = []
    seen: set[str] = set()

    def _add(c: Path):
        try:
            rp = str(c.resolve())
        except Exception:
            rp = str(c)
        if rp not in seen and c.is_file() and c.suffix.lower() in IMAGE_EXTS:
            seen.add(rp)
            out.append(str(c))

    stem_prev_dir = parent / "previews" / owl_path.stem
    if stem_prev_dir.is_dir():
        for c in sorted(stem_prev_dir.iterdir()):
            _add(c)

    for c in [
        parent / "previews" / f"{theme}.webp",
        parent / "previews" / f"{theme}.png",
        parent / "preview.png",
        parent / "preview.webp",
        parent / "preview.jpg",
        parent / f"{owl_path.stem}.png",
        parent / f"{owl_path.stem}.webp",
        parent / f"{owl_path.stem}.jpg",
    ]:
        _add(c)

    if parent.name not in ("widgets", "apps", "faces", "panels") and (parent / "previews").is_dir():
        for c in sorted((parent / "previews").iterdir()):
            _add(c)

    return out


def _find_local_preview(owl_path: Path, theme: str) -> str:
    found = _find_local_previews(owl_path, theme)
    return found[0] if found else ""


def _sync_personal_or_custom_git(src_cfg: dict) -> list[dict]:
    url = (src_cfg.get("url") or "").strip()
    if not url:
        return []
    if src_cfg["kind"] == "github_repo" and "://" not in url and "/" in url:
        url = f"https://github.com/{url.strip('/')}.git"
    slug_id = re.sub(r"[^A-Za-z0-9_-]", "_", src_cfg["id"])
    repo_dir = REPOS_DIR / slug_id
    _git_clone_or_pull_treeless(url, repo_dir, full_checkout=True)
    theme = _current_theme()
    items = []
    for p in sorted(repo_dir.rglob("*.owl")):
        if ".git" in p.parts:
            continue
        rel = str(p.relative_to(repo_dir))
        raw = p.read_text(encoding="utf-8", errors="replace")
        parsed = parse_owl_quick(raw, p.stem)
        _, _, market_fn = _repo_slug_to_market_file(rel)
        target_fn = market_fn if rel.startswith(("widgets/", "apps/", "faces/", "panels/")) else p.name
        previews = _find_local_previews(p, theme)
        items.append({
            "id": f"git:{src_cfg['id']}:{rel}",
            "sourceId": src_cfg["id"],
            "sourceName": src_cfg["name"],
            "sourceKind": "personal" if src_cfg["kind"] == "personal_git" else "custom",
            "name": parsed["name"],
            "author": src_cfg["name"],
            "slug": rel,
            "owlType": parsed["owlType"],
            "targetFile": target_fn,
            "version": parsed["version"],
            "description": parsed["description"] or rel,
            "installed": (WIDGETS_DIR / target_fn).is_file(),
            "hasUpdate": False,
            "previewRel": "",
            "previewLocal": previews[0] if previews else "",
            "previewLocals": previews,
            "previewPrRel": "",
            "inspectKind": "local_path",
            "inspectRef": str(p),
        })
    if src_cfg["kind"] == "personal_git":
        repo_owls = {Path(x["targetFile"]).name for x in items}
        pushed = [fn for fn in (src_cfg.get("pushedFiles") or []) if fn in repo_owls]
        try:
            lr = subprocess.run(
                ["git", "-C", str(repo_dir), "log", "--grep=^Publish ", "--pretty=format:%s"],
                env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
                capture_output=True,
                text=True,
                timeout=8,
            )
            if lr.returncode == 0:
                for line in lr.stdout.splitlines():
                    m = re.match(r"^Publish\s+([^\s]+\.owl)\b", line.strip())
                    if m and m.group(1) in repo_owls and m.group(1) not in pushed:
                        pushed.append(m.group(1))
        except Exception:
            pass
        src_cfg["pushedFiles"] = sorted(pushed)
        src_cfg["pushedCount"] = len(src_cfg["pushedFiles"])
        src_cfg["pulledCount"] = len(items)
    return items


def _sync_gist(src_cfg: dict) -> list[dict]:
    ref = (src_cfg.get("url") or "").strip()
    m = re.search(r"([0-9a-fA-F]{16,40})", ref)
    gist_id = m.group(1) if m else ref.rstrip("/").split("/")[-1]
    if not gist_id:
        raise RuntimeError("Invalid Gist ID/URL")
    data = json.loads(http_get_text(f"https://api.github.com/gists/{gist_id}", timeout=10))
    owner = (data.get("owner") or {}).get("login", "gist")
    files_map = data.get("files") or {}
    img_raw = ""
    for fn, finfo in files_map.items():
        if fn.lower().endswith((".png", ".webp", ".jpg", ".jpeg")):
            img_raw = finfo.get("raw_url", "")
            break
    items = []
    for fname, finfo in files_map.items():
        if not fname.endswith(".owl"):
            continue
        content = finfo.get("content", "")
        parsed = parse_owl_quick(content, fname.removesuffix(".owl"))
        items.append({
            "id": f"gist:{gist_id}:{fname}",
            "sourceId": src_cfg["id"],
            "sourceName": src_cfg["name"],
            "sourceKind": "custom",
            "name": parsed["name"],
            "author": f"@{owner}",
            "slug": fname,
            "owlType": parsed["owlType"],
            "targetFile": fname,
            "version": parsed["version"],
            "description": parsed["description"] or data.get("description") or fname,
            "installed": (WIDGETS_DIR / fname).is_file(),
            "hasUpdate": False,
            "previewRel": "",
            "previewLocal": "",
            "previewPrRel": _extract_raw_github_rel(img_raw) if img_raw else "",
            "inspectKind": "raw_url",
            "inspectRef": finfo.get("raw_url", ""),
        })
    return items


def _sync_json_feed(src_cfg: dict) -> list[dict]:
    url = (src_cfg.get("url") or "").strip()
    pin = (src_cfg.get("pin") or "").strip()
    if not url:
        raise RuntimeError("Missing feed URL")
    if url.startswith(("ws://", "wss://")):
        parsed_u = urllib.parse.urlparse(url)
        host = parsed_u.hostname
        port = parsed_u.port or (443 if url.startswith("wss://") else 80)
        import socket
        with socket.create_connection((host, port), timeout=5):
            pass
        return []
    txt = http_get_text(url, timeout=10, pin=pin)
    data = json.loads(txt)
    rows = data if isinstance(data, list) else (data.get("items") or data.get("widgets") or [])
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_url = row.get("url") or row.get("raw_url") or ""
        fname = row.get("file") or (Path(urllib.parse.urlparse(raw_url).path).name if raw_url else "feed-item.owl")
        if not fname.endswith(".owl"):
            fname += ".owl"
        prev_u = row.get("preview") or row.get("previewUrl") or row.get("image") or row.get("icon") or ""
        if prev_u and not prev_u.startswith(("https://", "http://")):
            prev_u = urllib.parse.urljoin(url, prev_u)
        prev_local = _cache_remote_image(prev_u, pin=pin) if prev_u else ""
        items.append({
            "id": f"feed:{src_cfg['id']}:{fname}",
            "sourceId": src_cfg["id"],
            "sourceName": src_cfg["name"],
            "sourceKind": "custom",
            "name": row.get("name") or fname.removesuffix(".owl"),
            "author": row.get("author") or src_cfg["name"],
            "slug": fname,
            "owlType": row.get("owlType") or row.get("type") or "widget",
            "targetFile": fname,
            "version": str(row.get("version") or ""),
            "description": row.get("description") or raw_url,
            "installed": (WIDGETS_DIR / fname).is_file(),
            "hasUpdate": False,
            "previewRel": "",
            "previewLocal": prev_local,
            "previewPrRel": "",
            "inspectKind": "raw_url",
            "inspectRef": f"{raw_url}||pin={pin}" if pin else raw_url,
        })
    return items


def _sync_paired_devices(src_cfg: dict) -> tuple[list[dict], list[dict]]:
    r = subprocess.run(["omalauncher", "devices"], capture_output=True, text=True, timeout=8)
    if r.returncode != 0:
        return [], []
    devs = json.loads(r.stdout or "[]")
    items = []
    device_list = []
    for dev in devs:
        did = dev.get("id", "")
        dname = dev.get("name", did)
        device_list.append({"id": did, "name": dname, "follows": dev.get("follows", "")})
        wr = subprocess.run(
            ["omalauncher-sync", "call", f"--device={did}", "widgets"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        if wr.returncode != 0:
            continue
        wlist = json.loads(wr.stdout or "[]")
        for w in wlist:
            wname = w.get("name", "")
            if not wname.endswith(".owl"):
                continue
            items.append({
                "id": f"dev:{did}:{wname}",
                "sourceId": src_cfg["id"],
                "sourceName": f"Device: {dname}",
                "sourceKind": "device",
                "name": wname.removesuffix(".owl"),
                "author": dname,
                "slug": wname,
                "owlType": "widget",
                "targetFile": wname,
                "version": "",
                "description": f"On paired device {dname} ({w.get('size', 0)} B)",
                "installed": (WIDGETS_DIR / wname).is_file(),
                "hasUpdate": False,
                "inspectKind": "device",
                "inspectRef": f"{did}|{wname}",
            })
    return items, device_list


def _sync_folders_and_downloads(src_cfg: dict, local_dirs: list[dict]) -> tuple[list[dict], list[str]]:
    items = []
    folders = []

    # 1. ~/Downloads *.owl and shared-*.txt links
    dl_dir = Path.home() / "Downloads"
    if dl_dir.is_dir():
        for p in sorted(dl_dir.glob("*.owl")):
            parsed = parse_owl_quick(p.read_text(encoding="utf-8", errors="replace"), p.stem)
            items.append({
                "id": f"dl:{p.name}",
                "sourceId": src_cfg["id"],
                "sourceName": "~/Downloads",
                "sourceKind": "folder",
                "name": parsed["name"],
                "author": "Downloads",
                "slug": p.name,
                "owlType": parsed["owlType"],
                "targetFile": p.name,
                "version": parsed["version"],
                "description": parsed["description"] or str(p),
                "installed": (WIDGETS_DIR / p.name).is_file(),
                "hasUpdate": False,
                "inspectKind": "local_path",
                "inspectRef": str(p),
            })
        for sp in sorted(dl_dir.glob("shared-*.txt"))[:20]:
            txt = sp.read_text(encoding="utf-8", errors="replace").strip()
            for lm in re.finditer(r"(https?://\S+|owl1\.[A-Za-z0-9_-]+)", txt):
                link = lm.group(1)
                if "owl1." in link or "dpaste." in link or link.endswith(".owl"):
                    items.append({
                        "id": f"shared:{sp.name}:{len(items)}",
                        "sourceId": src_cfg["id"],
                        "sourceName": "Shared Links",
                        "sourceKind": "folder",
                        "name": sp.name,
                        "author": "Share Sheet",
                        "slug": sp.name,
                        "owlType": "widget",
                        "targetFile": f"shared-{sp.stem}.owl",
                        "version": "",
                        "description": link[:100],
                        "installed": False,
                        "hasUpdate": False,
                        "inspectKind": "share_link",
                        "inspectRef": link,
                    })

    # 2. Android shared folders via omalauncher folders / ls
    fr = subprocess.run(["omalauncher", "folders"], capture_output=True, text=True, timeout=6)
    if fr.returncode == 0:
        for fobj in json.loads(fr.stdout or "[]"):
            fname = fobj.get("name", "")
            if not fname:
                continue
            folders.append(fname)
            lr = subprocess.run(["omalauncher", "ls", fname], capture_output=True, text=True, timeout=8)
            if lr.returncode == 0:
                for entry in json.loads(lr.stdout or "[]"):
                    ename = entry.get("name", "")
                    if not entry.get("dir") and ename.endswith(".owl"):
                        items.append({
                            "id": f"af:{fname}:{ename}",
                            "sourceId": src_cfg["id"],
                            "sourceName": f"Phone: {fname}",
                            "sourceKind": "folder",
                            "name": ename.removesuffix(".owl"),
                            "author": fname,
                            "slug": ename,
                            "owlType": "widget",
                            "targetFile": ename,
                            "version": "",
                            "description": f"In phone folder {fname}/{ename}",
                            "installed": (WIDGETS_DIR / ename).is_file(),
                            "hasUpdate": False,
                            "inspectKind": "phone_folder",
                            "inspectRef": f"{fname}/{ename}",
                        })

    # 3. User-added local/Syncthing folders
    for ld in local_dirs:
        if not ld.get("enabled"):
            continue
        dpath = Path(os.path.expanduser(ld.get("url", "")))
        if not dpath.is_dir():
            continue
        for p in sorted(dpath.glob("*.owl"))[:100]:
            parsed = parse_owl_quick(p.read_text(encoding="utf-8", errors="replace"), p.stem)
            items.append({
                "id": f"ld:{ld['id']}:{p.name}",
                "sourceId": ld["id"],
                "sourceName": ld["name"],
                "sourceKind": "folder",
                "name": parsed["name"],
                "author": ld["name"],
                "slug": p.name,
                "owlType": parsed["owlType"],
                "targetFile": p.name,
                "version": parsed["version"],
                "description": parsed["description"] or str(p),
                "installed": (WIDGETS_DIR / p.name).is_file(),
                "hasUpdate": False,
                "inspectKind": "local_path",
                "inspectRef": str(p),
            })

    return items, folders


def _sync_linux_apps_and_packages() -> list[dict]:
    linux_items = []

    # 1. Local .desktop entries (~/.local/share/applications)
    local_desk = Path.home() / ".local/share/applications"
    if local_desk.is_dir():
        for dp in sorted(local_desk.glob("*.desktop"))[:60]:
            txt = dp.read_text(encoding="utf-8", errors="replace")
            if re.search(r"^\s*(NoDisplay|Hidden)\s*=\s*true", txt, re.MULTILINE | re.IGNORECASE):
                continue
            nm = re.search(r"^\s*Name\s*=\s*(.+)$", txt, re.MULTILINE)
            cm = re.search(r"^\s*Comment\s*=\s*(.+)$", txt, re.MULTILINE)
            ex = re.search(r"^\s*Exec\s*=\s*(.+)$", txt, re.MULTILINE)
            linux_items.append({
                "id": f"desk:{dp.stem}",
                "sourceId": "linux-apps",
                "sourceName": "Desktop (.desktop)",
                "sourceKind": "linux",
                "pkgKind": "desktop",
                "name": nm.group(1).strip() if nm else dp.stem,
                "version": "desktop",
                "description": (cm.group(1).strip() if cm else (ex.group(1).strip() if ex else str(dp))),
                "desktopId": dp.stem,
            })

    # 2. Foreign / AUR packages (pacman -Qm / yay)
    aur_set = set()
    qm = subprocess.run(["pacman", "-Qm"], capture_output=True, text=True, timeout=6)
    if qm.returncode == 0:
        for line in qm.stdout.splitlines()[:80]:
            parts = line.split()
            if len(parts) >= 2:
                aur_set.add(parts[0])
                linux_items.append({
                    "id": f"aur:{parts[0]}",
                    "sourceId": "linux-apps",
                    "sourceName": "AUR / yay",
                    "sourceKind": "linux",
                    "pkgKind": "aur",
                    "name": parts[0],
                    "version": parts[1],
                    "description": "Foreign / AUR package",
                    "desktopId": "",
                })

    # 3. Explicitly installed pacman packages (pacman -Qe)
    qe = subprocess.run(["pacman", "-Qe"], capture_output=True, text=True, timeout=6)
    if qe.returncode == 0:
        for line in qe.stdout.splitlines()[:120]:
            parts = line.split()
            if len(parts) >= 2 and parts[0] not in aur_set:
                linux_items.append({
                    "id": f"pac:{parts[0]}",
                    "sourceId": "linux-apps",
                    "sourceName": "pacman",
                    "sourceKind": "linux",
                    "pkgKind": "pacman",
                    "name": parts[0],
                    "version": parts[1],
                    "description": "Explicitly installed Arch package",
                    "desktopId": "",
                })

    # 4. mise tools
    mise_bin = shutil.which("mise") or str(Path.home() / ".local/bin/mise")
    if os.path.isfile(mise_bin):
        mr = subprocess.run([mise_bin, "ls", "--current"], capture_output=True, text=True, timeout=6)
        if mr.returncode == 0:
            for line in mr.stdout.splitlines()[:40]:
                parts = line.split()
                if len(parts) >= 2 and not parts[0].startswith("-"):
                    linux_items.append({
                        "id": f"mise:{parts[0]}",
                        "sourceId": "linux-apps",
                        "sourceName": "mise",
                        "sourceKind": "linux",
                        "pkgKind": "mise",
                        "name": parts[0],
                        "version": parts[1],
                        "description": "mise CLI tool",
                        "desktopId": "",
                    })

    # 5. flatpak (if installed)
    if shutil.which("flatpak"):
        fl = subprocess.run(["flatpak", "list", "--app", "--columns=application,name,version"], capture_output=True, text=True, timeout=6)
        if fl.returncode == 0:
            for line in fl.stdout.splitlines()[:40]:
                cols = line.split("\t")
                if len(cols) >= 2:
                    linux_items.append({
                        "id": f"flatpak:{cols[0]}",
                        "sourceId": "linux-apps",
                        "sourceName": "Flatpak",
                        "sourceKind": "linux",
                        "pkgKind": "flatpak",
                        "name": cols[1],
                        "version": cols[2] if len(cols) > 2 else "",
                        "description": cols[0],
                        "desktopId": "",
                    })

    return linux_items


def cmd_ext_sync(source_id: str = ""):
    sources = load_sources()
    cache = load_cache()
    now = int(time.time())

    prev_items = cache.get("items", [])
    prev_updates = cache.get("updates", [])
    prev_devices = cache.get("devices", [])
    prev_folders = cache.get("folders", [])
    prev_linux = cache.get("linux", [])

    # When syncing a single source, preserve items from other sources
    keep_items = [x for x in prev_items if source_id and x.get("sourceId") != source_id] if source_id else []
    new_items = list(keep_items)
    new_updates = [] if not source_id or source_id == "official-repo" else prev_updates
    devices = prev_devices
    folders = prev_folders
    linux_items = prev_linux

    local_dirs = [s for s in sources if s.get("kind") == "local_dir"]

    for src in sources:
        sid = src["id"]
        if source_id and sid != source_id:
            continue
        if not src.get("enabled", True):
            src["count"] = 0
            if src.get("kind") == "personal_git":
                src["pulledCount"] = 0
            continue
        src["lastError"] = ""
        try:
            kind = src.get("kind")
            if kind == "github_widgets":
                its, upds = _sync_official_repo(src)
                new_items.extend(its)
                new_updates = upds
                src["count"] = len(its)
            elif kind == "github_prs":
                its = _sync_official_prs(src)
                new_items.extend(its)
                src["count"] = len(its)
            elif kind in ("personal_git", "github_repo"):
                its = _sync_personal_or_custom_git(src)
                new_items.extend(its)
                src["count"] = len(its)
                if kind == "personal_git":
                    src["pulledCount"] = len(its)
                    src["pushedCount"] = len(src.get("pushedFiles", []))
            elif kind == "github_gist":
                its = _sync_gist(src)
                new_items.extend(its)
                src["count"] = len(its)
            elif kind == "json_feed":
                its = _sync_json_feed(src)
                new_items.extend(its)
                src["count"] = len(its)
            elif kind == "paired_devices":
                its, devs = _sync_paired_devices(src)
                new_items.extend(its)
                devices = devs
                src["count"] = len(its)
            elif kind == "phone_folders":
                its, fld = _sync_folders_and_downloads(src, local_dirs)
                new_items.extend(its)
                folders = fld
                src["count"] = len(its)
            elif kind == "local_dir":
                # Count already included via phone_folders pass or standalone
                dpath = Path(os.path.expanduser(src.get("url", "")))
                src["count"] = len(list(dpath.glob("*.owl"))) if dpath.is_dir() else 0
                if source_id == sid:
                    its, _ = _sync_folders_and_downloads(src, [src])
                    new_items.extend([x for x in its if x.get("sourceId") == sid])
            elif kind == "linux_packages":
                linux_items = _sync_linux_apps_and_packages()
                src["count"] = len(linux_items)
            src["lastSync"] = now
        except Exception as exc:
            src["lastError"] = str(exc)[:140]

    save_sources(sources)
    cache = {
        "syncedAt": now,
        "items": new_items,
        "updates": new_updates,
        "devices": devices,
        "folders": folders,
        "linux": linux_items,
    }
    save_cache(cache)
    return {
        "ok": True,
        "action": "ext-sync",
        "syncedAt": now,
        "totalCatalog": len(new_items),
        "updates": len(new_updates),
        "linux": len(linux_items),
        "ts": time.time(),
    }


def _decode_share_link(link: str) -> tuple[str, str]:
    s = link.strip()
    if "dpaste." in s or re.fullmatch(r"dpaste\.[A-Za-z0-9]+", s):
        m = re.search(r"dpaste\.([A-Za-z0-9]+)", s)
        did = m.group(1) if m else s
        txt = http_get_text(f"https://dpaste.com/{did}.txt", timeout=10)
        parsed = parse_owl_quick(txt, f"shared-{did}")
        fn = f"shared-{re.sub(r'[^a-z0-9-]+', '-', parsed['name'].lower()).strip('-') or did}.owl"
        return txt, fn

    m = re.search(r"owl1\.([A-Za-z0-9_-]+)", s)
    if m:
        b64 = m.group(1)
        pad = "=" * ((4 - len(b64) % 4) % 4)
        raw_deflate = base64.urlsafe_b64decode(b64 + pad)
        code = zlib.decompress(raw_deflate, -15).decode("utf-8", errors="replace")
        parsed = parse_owl_quick(code, "shared")
        fn = f"shared-{re.sub(r'[^a-z0-9-]+', '-', parsed['name'].lower()).strip('-') or 'widget'}.owl"
        return code, fn

    if s.startswith(("https://", "http://")):
        txt = http_get_text(s, timeout=10)
        parsed = parse_owl_quick(txt, Path(urllib.parse.urlparse(s).path).stem or "imported")
        fn = Path(urllib.parse.urlparse(s).path).name
        if not fn.endswith(".owl"):
            fn = f"shared-{re.sub(r'[^a-z0-9-]+', '-', parsed['name'].lower()).strip('-') or 'widget'}.owl"
        return txt, fn

    raise RuntimeError("Paste an owl1./dpaste. share link or http(s) .owl URL")


def fetch_external_code(inspect_kind: str, inspect_ref: str, target_file: str = "") -> tuple[str, str]:
    if inspect_kind == "repo_file":
        repo_key, rpath = inspect_ref.split("|", 1)
        repo_dir = REPOS_DIR / repo_key
        local_p = repo_dir / rpath
        if not local_p.is_file() and (repo_dir / ".git").is_dir():
            subprocess.run(["git", "-C", str(repo_dir), "checkout", "HEAD", "--", rpath], capture_output=True, timeout=15)
        if local_p.is_file():
            code = local_p.read_text(encoding="utf-8", errors="replace")
        else:
            code = http_get_text(f"{OFFICIAL_RAW_BASE}/{rpath}", timeout=10)
        _, _, mfn = _repo_slug_to_market_file(rpath)
        return code, target_file or mfn

    if inspect_kind == "raw_url":
        url = inspect_ref
        pin = ""
        if "||pin=" in url:
            url, pin = url.split("||pin=", 1)
        code = http_get_text(url, timeout=10, pin=pin)
        return code, target_file or Path(urllib.parse.urlparse(url).path).name or "imported.owl"

    if inspect_kind == "local_path":
        p = Path(inspect_ref)
        if not p.is_file():
            raise RuntimeError("Local file not found")
        return p.read_text(encoding="utf-8", errors="replace"), target_file or p.name

    if inspect_kind == "device":
        did, wname = inspect_ref.split("|", 1)
        r = subprocess.run(["omalauncher-sync", "call", f"--device={did}", "get", wname], capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            raise RuntimeError("Failed to fetch from paired device")
        data = json.loads(r.stdout or "{}")
        return data.get("text", ""), target_file or wname

    if inspect_kind == "phone_folder":
        tmp_dir = MY_STORE_DIR / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["omalauncher", "get", inspect_ref, str(tmp_dir)], capture_output=True, text=True, timeout=12)
        if r.returncode != 0:
            raise RuntimeError("Failed to copy from phone folder")
        fname = Path(inspect_ref).name
        p = tmp_dir / fname
        txt = p.read_text(encoding="utf-8", errors="replace")
        p.unlink(missing_ok=True)
        return txt, target_file or fname

    if inspect_kind == "share_link":
        code, fn = _decode_share_link(inspect_ref)
        return code, target_file or fn

    raise RuntimeError(f"Unsupported inspect kind: {inspect_kind}")


def _extract_app_svg_preview(code: str, target_file: str) -> str:
    m_svg = re.search(r'^\s*icon\s*:\s*"""([\s\S]*?)"""', code, re.MULTILINE)
    if not m_svg:
        m_svg = re.search(r'^\s*icon\s*:\s*"((?:\\.|[^"\\])*)"', code, re.MULTILINE)
    if m_svg and "<svg" in m_svg.group(1):
        EXT_PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)
        out = EXT_PREVIEWS_DIR / f"{target_file}.svg"
        out.write_text(m_svg.group(1).strip().replace("currentColor", "#7AA2F7"), encoding="utf-8")
        return str(out)
    return ""


def _resolve_allowed_backend_target(rel_raw: str) -> Path | None:
    norm = (rel_raw or "").replace("\\", "/").strip()
    if not norm or norm.startswith("/") or "\x00" in norm:
        return None
    parts = norm.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    if any(p in _BACKEND_SKIP_DIRS for p in parts):
        return None
    fname = parts[-1]
    if Path(fname).suffix.lower() in _BACKEND_SKIP_EXTS:
        return None
    # Allowed target 1: root/.config/omalauncher/widgets/.<hidden_dir>/...
    if len(parts) >= 6 and parts[:4] == ["root", ".config", "omalauncher", "widgets"]:
        hidden_dir = parts[4]
        if not hidden_dir.startswith(".") or hidden_dir in _BACKEND_EXCLUDED_HIDDEN:
            return None
        target = WIDGETS_DIR.joinpath(*parts[4:])
        return target
    # Allowed target 2: usr/local/bin/<single_script>
    if len(parts) == 4 and parts[:3] == ["usr", "local", "bin"]:
        if fname in _SYS_BIN_SKIP:
            return None
        return Path("/usr/local/bin") / fname
    return None


def _find_local_backends(owl_path: Path) -> list[dict]:
    try:
        if not owl_path.is_file():
            return []
        backends_dir = owl_path.parent / "backends" / owl_path.stem
        if not backends_dir.is_dir() or backends_dir.is_symlink():
            return []
    except Exception:
        return []
    found: list[dict] = []
    for root_d, dirs_d, files_d in os.walk(backends_dir, followlinks=False):
        dirs_d[:] = [d for d in sorted(dirs_d) if d not in _BACKEND_SKIP_DIRS]
        for fn_d in sorted(files_d):
            full = Path(root_d) / fn_d
            if full.is_symlink() or not full.is_file():
                continue
            try:
                rel = full.relative_to(backends_dir).as_posix()
            except Exception:
                continue
            target = _resolve_allowed_backend_target(rel)
            if target is None:
                continue
            try:
                st = full.stat()
                size = st.st_size
                is_exec = bool(st.st_mode & 0o111)
            except Exception:
                size = 0
                is_exec = False
            found.append({
                "src": str(full),
                "rel": rel,
                "target": str(target),
                "name": full.name,
                "size": size,
                "exec": is_exec,
            })
    found.sort(key=lambda b: b["target"])
    return found


def _atomic_copy2(src: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.parent / f".{dst.name}.tmp.{os.getpid()}"
    try:
        shutil.copy2(src, str(tmp))
        os.replace(str(tmp), str(dst))
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def cmd_ext_inspect(inspect_kind: str, inspect_ref: str, target_file: str = ""):
    try:
        code, resolved_file = fetch_external_code(inspect_kind, inspect_ref, target_file)
        report = analyze_owl_safety(code, resolved_file)
        # Find preview image from cached external catalog or extract app icon SVG
        cache = load_cache()
        match = next(
            (x for x in cache.get("items", []) + cache.get("updates", [])
             if x.get("inspectKind") == inspect_kind and x.get("inspectRef") == inspect_ref),
            None,
        )
        preview_rel = (match or {}).get("previewRel", "")
        preview_pr_rel = (match or {}).get("previewPrRel", "")
        preview_local = (match or {}).get("previewLocal", "")
        preview_locals = list((match or {}).get("previewLocals") or [])
        if inspect_kind == "local_path":
            live_locals = _find_local_previews(Path(inspect_ref), _current_theme())
            if live_locals:
                preview_locals = live_locals
                preview_local = live_locals[0]
        elif preview_local and not preview_locals:
            preview_locals = [preview_local]
        if not preview_local and report.get("meta", {}).get("owlType") == "app":
            preview_local = _extract_app_svg_preview(code, resolved_file)
        backends = _find_local_backends(Path(inspect_ref)) if inspect_kind == "local_path" else []
        return {
            "ok": True,
            "action": "ext-inspect",
            "inspectKind": inspect_kind,
            "inspectRef": inspect_ref,
            "targetFile": resolved_file,
            "previewRel": preview_rel,
            "previewPrRel": preview_pr_rel,
            "previewLocal": preview_local,
            "previewLocals": preview_locals,
            "backendFiles": [b["target"] for b in backends],
            "backendNames": [b["name"] for b in backends],
            "backendExecCount": sum(1 for b in backends if b.get("exec")),
            "backendCount": len(backends),
            "report": report,
            "ts": time.time(),
        }
    except Exception as exc:
        return {"ok": False, "action": "ext-inspect", "error": str(exc)[:180], "ts": time.time()}


def cmd_ext_install(inspect_kind: str, inspect_ref: str, target_file: str = "", install_backends: bool = True):
    try:
        code, resolved_file = fetch_external_code(inspect_kind, inspect_ref, target_file)
        clean_name = Path(resolved_file).name
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.owl", clean_name) or clean_name.startswith("."):
            raise RuntimeError(f"Invalid target filename: {clean_name}")
        dest = WIDGETS_DIR / clean_name
        backed_up = False
        if dest.is_file():
            undo_dir = MY_STORE_DIR / "undo-tmp"
            undo_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(dest), str(undo_dir / clean_name))
            shutil.copy2(str(dest), str(WIDGETS_DIR / f"{clean_name}.bak"))
            backed_up = True
        dest.write_text(code, encoding="utf-8")
        # Also restore any sibling preview images from local/Git repo into uploads
        if inspect_kind == "local_path":
            local_prevs = _find_local_previews(Path(inspect_ref), _current_theme())
            if local_prevs:
                up_dir = UPLOADS_DIR / clean_name
                up_dir.mkdir(parents=True, exist_ok=True)
                existing_hashes = {
                    hashlib.sha1(f.read_bytes()).hexdigest()
                    for f in up_dir.iterdir()
                    if f.is_file() and f.suffix.lower() in IMAGE_EXTS
                }
                for lp in local_prevs:
                    sp = Path(lp)
                    if not sp.is_file() or sp.suffix.lower() not in IMAGE_EXTS:
                        continue
                    digest = hashlib.sha1(sp.read_bytes()).hexdigest()
                    if digest in existing_hashes:
                        continue
                    existing_hashes.add(digest)
                    dst_img = up_dir / sp.name
                    if dst_img.exists():
                        dst_img = up_dir / f"{digest[:6]}_{sp.name}"
                    shutil.copy2(str(sp), str(dst_img))
        installed_backends: list[str] = []
        if inspect_kind == "local_path" and install_backends:
            backends = _find_local_backends(Path(inspect_ref))
            if backends:
                undo_dir = MY_STORE_DIR / "undo-tmp"
                bak_root = undo_dir / f"{clean_name}.backends"
                manifest_path = undo_dir / f"{clean_name}.backends.json"
                if bak_root.exists():
                    shutil.rmtree(bak_root, ignore_errors=True)
                manifest = {"replaced": [], "created": []}
                for b in backends:
                    dst_p = Path(b["target"])
                    if dst_p.is_file() or dst_p.is_symlink():
                        bak_p = bak_root / b["rel"]
                        bak_p.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(str(dst_p), str(bak_p))
                        manifest["replaced"].append({"rel": b["rel"], "target": str(dst_p), "backup": str(bak_p)})
                    else:
                        manifest["created"].append({"rel": b["rel"], "target": str(dst_p)})
                    _atomic_copy2(b["src"], dst_p)
                    installed_backends.append(str(dst_p))
                undo_dir.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "action": "ext-install",
            "file": clean_name,
            "backedUp": backed_up,
            "backends": len(installed_backends),
            "backendFiles": installed_backends,
            "ts": time.time(),
        }
    except Exception as exc:
        return {"ok": False, "action": "ext-install", "error": str(exc)[:180], "ts": time.time()}


def cmd_ext_undo_install(filename: str, had_file: bool = False):
    clean_name = Path(filename).name
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.owl", clean_name) or clean_name.startswith("."):
        return {"ok": False, "action": "ext-undo-install", "error": "Invalid filename", "ts": time.time()}
    dest = WIDGETS_DIR / clean_name
    undo_dir = MY_STORE_DIR / "undo-tmp"
    undo_copy = undo_dir / clean_name
    if had_file and undo_copy.is_file():
        shutil.move(str(undo_copy), str(dest))
    elif not had_file:
        dest.unlink(missing_ok=True)
    reverted_backends = 0
    manifest_path = undo_dir / f"{clean_name}.backends.json"
    bak_root = undo_dir / f"{clean_name}.backends"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for item in manifest.get("replaced", []):
                target_p = _resolve_allowed_backend_target(item.get("rel", ""))
                bak_p = Path(item.get("backup", ""))
                if target_p is not None and bak_p.is_file():
                    _atomic_copy2(str(bak_p), target_p)
                    reverted_backends += 1
            for item in manifest.get("created", []):
                target_p = _resolve_allowed_backend_target(item.get("rel", ""))
                if target_p is not None:
                    target_p.unlink(missing_ok=True)
                    reverted_backends += 1
        except Exception:
            pass
        manifest_path.unlink(missing_ok=True)
    if bak_root.exists():
        shutil.rmtree(bak_root, ignore_errors=True)
    return {"ok": True, "action": "ext-undo-install", "file": clean_name, "backendsReverted": reverted_backends, "ts": time.time()}


def _repo_dir_name(sid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", sid)


def cmd_ext_add_source(kind: str, name: str, url: str, pin: str = "", author_name: str = "", author_email: str = ""):
    sources = load_sources()
    kind = kind.strip()
    url = url.strip()
    name = name.strip() or url
    prefix = "personal" if kind == "personal_git" else "custom"
    sid = f"{prefix}-{hashlib.sha1(f'{kind}:{url}'.encode()).hexdigest()[:8]}"
    # If updating an existing entry with identical kind+url, preserve its id
    existing = next((s for s in sources if s.get("kind") == kind and (s.get("url") or "").strip() == url), None)
    if existing:
        existing["name"] = name[:40]
        existing["pin"] = pin.strip()
        existing["authorName"] = author_name.strip()
        existing["authorEmail"] = author_email.strip()
        existing["enabled"] = True
        existing["builtin"] = False
        save_sources(sources)
        return {"ok": True, "action": "ext-add-source", "id": existing["id"], "name": existing["name"], "ts": time.time()}

    sources = [s for s in sources if s["id"] != sid]
    sources.append({
        "id": sid,
        "name": name[:40],
        "kind": kind,
        "url": url,
        "pin": pin.strip(),
        "authorName": author_name.strip(),
        "authorEmail": author_email.strip(),
        "enabled": True,
        "builtin": False,
        "lastSync": 0,
        "lastError": "",
        "count": 0,
        "pushedFiles": [],
        "pushedCount": 0,
        "pulledCount": 0,
    })
    save_sources(sources)
    return {"ok": True, "action": "ext-add-source", "id": sid, "name": name[:40], "ts": time.time()}


def cmd_ext_update_source(sid: str, name: str, url: str, pin: str = "", author_name: str = "", author_email: str = ""):
    sources = load_sources()
    sid = sid.strip()
    url = url.strip()
    for s in sources:
        if s["id"] == sid and not s.get("builtin"):
            old_url = (s.get("url") or "").strip()
            s["name"] = (name.strip() or url)[:40]
            s["url"] = url
            s["pin"] = pin.strip()
            s["authorName"] = author_name.strip()
            s["authorEmail"] = author_email.strip()
            s["enabled"] = True
            if old_url != url:
                s["lastError"] = ""
                s["lastSync"] = 0
                s["count"] = 0
                s["pushedFiles"] = []
                s["pushedCount"] = 0
                s["pulledCount"] = 0
                shutil.rmtree(REPOS_DIR / _repo_dir_name(sid), ignore_errors=True)
                cache = load_cache()
                cache["items"] = [x for x in cache.get("items", []) if x.get("sourceId") != sid]
                save_cache(cache)
            save_sources(sources)
            return {"ok": True, "action": "ext-update-source", "id": sid, "name": s["name"], "ts": time.time()}
    return {"ok": False, "action": "ext-update-source", "error": "Source not found or not editable", "ts": time.time()}


def cmd_ext_toggle_source(sid: str):
    sources = load_sources()
    for s in sources:
        if s["id"] == sid:
            s["enabled"] = not s.get("enabled", True)
            save_sources(sources)
            return {"ok": True, "action": "ext-toggle-source", "id": sid, "enabled": s["enabled"], "ts": time.time()}
    return {"ok": False, "action": "ext-toggle-source", "error": "Source not found", "ts": time.time()}


def cmd_ext_remove_source(sid: str):
    sources = load_sources()
    removed = next((s for s in sources if s["id"] == sid and not s.get("builtin")), None)
    if removed is None:
        return {"ok": False, "action": "ext-remove-source", "error": "Cannot remove built-in source", "ts": time.time()}
    filtered = [s for s in sources if s["id"] != sid]
    MY_STORE_DIR.mkdir(parents=True, exist_ok=True)
    (MY_STORE_DIR / "last-removed-source.json").write_text(
        json.dumps(removed, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    save_sources(filtered)
    shutil.rmtree(REPOS_DIR / _repo_dir_name(sid), ignore_errors=True)
    cache = load_cache()
    cache["items"] = [x for x in cache.get("items", []) if x.get("sourceId") != sid]
    save_cache(cache)
    return {"ok": True, "action": "ext-remove-source", "id": sid, "name": removed.get("name", sid), "ts": time.time()}


def cmd_ext_restore_source():
    stash = MY_STORE_DIR / "last-removed-source.json"
    if not stash.is_file():
        return {"ok": False, "action": "ext-restore-source", "error": "Nothing to restore", "ts": time.time()}
    try:
        src = json.loads(stash.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "action": "ext-restore-source", "error": "Invalid saved source", "ts": time.time()}
    sources = load_sources()
    if not any(s.get("id") == src.get("id") for s in sources):
        sources.append(src)
        save_sources(sources)
    stash.unlink(missing_ok=True)
    return {"ok": True, "action": "ext-restore-source", "id": src.get("id", ""), "name": src.get("name", ""), "ts": time.time()}


def _collect_item_preview_paths(clean: str, extra_previews: str = "") -> list[Path]:
    found: list[Path] = []
    seen_hashes: set[str] = set()

    def _add(p: Path):
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTS:
            return
        try:
            digest = hashlib.sha1(p.read_bytes()).hexdigest()
        except Exception:
            return
        if digest in seen_hashes:
            return
        seen_hashes.add(digest)
        found.append(p)

    up_dir = UPLOADS_DIR / clean
    if up_dir.is_dir():
        for p in sorted(up_dir.iterdir()):
            _add(p)

    for line in (extra_previews or "").splitlines():
        raw = line.strip()
        if raw:
            _add(Path(os.path.expanduser(raw)))

    return found


_BACKEND_SKIP_DIRS = {"__pycache__", "repos", "uploads", "undo-tmp", "icons", "ext-previews", ".git"}
_BACKEND_EXCLUDED_HIDDEN = {".removed", ".check", ".preview", ".errors", ".inbox", ".stock-drawer.owl", ".stock-keybar.owl", ".stock-strip.owl"}
_BACKEND_SKIP_EXTS = {".json", ".toml", ".bak", ".pyc", ".pyo", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".txt", ".log", ".tmp"}
_SYS_BIN_SKIP = {
    "omalauncher", "omalauncher-link", "omalauncher-sync",
    "omarchy-edit", "omarchy-files", "omarchy-voice",
    "owl-check", "owl-send", "omaterminal", "xdg-open",
    "x-www-browser", "foot", "btop", "bwrap", "phone", "yay", "codium", "vscodium",
}


def _is_allowed_backend_file(p: Path) -> bool:
    try:
        rp = p.resolve()
    except Exception:
        return False
    if not rp.is_file():
        return False
    if rp.suffix.lower() in _BACKEND_SKIP_EXTS:
        return False
    if any(part in _BACKEND_SKIP_DIRS for part in rp.parts):
        return False
    w_res = WIDGETS_DIR.resolve()
    if str(rp).startswith(str(w_res) + os.sep):
        rel_w = rp.relative_to(w_res)
        if not rel_w.parts or not rel_w.parts[0].startswith("."):
            return False
        if rel_w.parts[0] in _BACKEND_EXCLUDED_HIDDEN:
            return False
        return len(rel_w.parts) >= 2
    usr_bin = Path("/usr/local/bin").resolve()
    if str(rp).startswith(str(usr_bin) + os.sep) and rp.parent == usr_bin:
        return rp.name not in _SYS_BIN_SKIP
    return False


def _discover_refs_in_text(text: str, current_file: Path | None = None, from_owl: bool = False) -> list[Path]:
    found: list[Path] = []
    if from_owl:
        # Explicit references inside ~/.config/omalauncher/widgets/.<dir>/<file>
        for m in re.finditer(r'(?:~|\$HOME|/root)?/?\.config/omalauncher/widgets/(\.[a-z][a-z0-9_-]*)/([A-Za-z0-9_.-]+)', text):
            cand = WIDGETS_DIR / m.group(1) / m.group(2)
            if cand.is_file():
                found.append(cand)
        # Explicit /usr/local/bin/<name> references
        for m in re.finditer(r'/usr/local/bin/([A-Za-z0-9_.-]+)', text):
            cand = Path("/usr/local/bin") / m.group(1)
            if cand.is_file():
                found.append(cand)
        # Custom omalauncher-app-* helper scripts invoked in Owl cmd/run/terminal strings
        for m in re.finditer(r'\b(omalauncher-app-[a-z0-9-]+)\b', text):
            cand = Path("/usr/local/bin") / m.group(1)
            if cand.is_file():
                found.append(cand)
    elif current_file is not None:
        # Inside wrapper shell scripts or Python modules, follow ONLY same-directory references
        cur_dir = current_file.parent
        # Shell script sibling like "$BASE_DIR/app-info-backend.py" or "$HOME/.config/omalauncher/widgets/.my-store/store_backend.py"
        for m in re.finditer(r'\$\{?[A-Z_]*DIR\}?/([A-Za-z0-9_.-]+)', text):
            cand = cur_dir / m.group(1)
            if cand.is_file():
                found.append(cand)
        for m in re.finditer(r'(?:~|\$HOME|/root)?/?\.config/omalauncher/widgets/(\.[a-z][a-z0-9_-]*)/([A-Za-z0-9_.-]+)', text):
            cand = WIDGETS_DIR / m.group(1) / m.group(2)
            if cand.is_file() and cand.parent.resolve() == cur_dir.resolve():
                found.append(cand)
        # Python sibling module imports
        if current_file.suffix == ".py":
            for m in re.finditer(r'^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)', text, re.M):
                cand = cur_dir / f"{m.group(1)}.py"
                if cand.is_file():
                    found.append(cand)
    return found


def collect_backend_files(filename: str) -> list[dict]:
    clean = Path(filename).name
    owl_path = WIDGETS_DIR / clean
    if not owl_path.is_file():
        return []
    try:
        owl_text = owl_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []

    seen: dict[str, Path] = {}
    queue: list[tuple[Path, bool]] = [(owl_path, True)]
    visited: set[str] = set()

    while queue:
        cur, is_owl = queue.pop(0)
        try:
            cur_key = str(cur.resolve())
        except Exception:
            continue
        if cur_key in visited:
            continue
        visited.add(cur_key)
        try:
            txt = owl_text if is_owl else cur.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for cand in _discover_refs_in_text(txt, cur, from_owl=is_owl):
            if not _is_allowed_backend_file(cand):
                continue
            rkey = str(cand.resolve())
            if rkey not in seen:
                seen[rkey] = cand.resolve()
                # Only recurse into small text scripts/modules (<= 512 KB)
                try:
                    if cand.stat().st_size <= 512 * 1024:
                        queue.append((cand.resolve(), False))
                except Exception:
                    pass

    results: list[dict] = []
    for rp in sorted(seen.values(), key=lambda p: str(p)):
        rel = str(rp).lstrip("/")
        try:
            st = rp.stat()
            size = st.st_size
            is_exec = bool(st.st_mode & 0o111)
        except Exception:
            size = 0
            is_exec = False
        results.append({
            "path": str(rp),
            "rel": rel,
            "name": rp.name,
            "size": size,
            "exec": is_exec,
        })
    return results


def _update_repo_readme(
    repo_dir: Path,
    repo_name: str,
    rel_owl_path: str,
    parsed: dict,
    preview_rel_paths: list[str],
    backend_entries: list[dict] | None = None,
):
    readme_p = repo_dir / "README.md"
    existing = readme_p.read_text(encoding="utf-8", errors="replace") if readme_p.is_file() else ""
    if not existing.strip():
        title = (repo_name or "My Omalauncher Widgets").strip()
        existing = (
            f"# {title}\n\n"
            "Apps, widgets, faces, and panels published from My Store.\n\n"
            "<!-- OWL-STORE:CATALOG:START -->\n"
            "<!-- OWL-STORE:CATALOG:END -->\n"
        )

    app_name = (parsed.get("name") or Path(rel_owl_path).stem).strip()
    owl_type = (parsed.get("owlType") or "widget").strip()
    ver = (parsed.get("version") or "").strip()
    desc = (parsed.get("description") or "").strip()

    start_tag = f"<!-- OWL-STORE:START:{rel_owl_path} -->"
    end_tag = f"<!-- OWL-STORE:END:{rel_owl_path} -->"

    lines = [
        start_tag,
        f"### {app_name}",
        "",
    ]
    meta_parts = [f"**Type:** `{owl_type}`"]
    if ver:
        meta_parts.append(f"**Version:** `v{ver}`")
    meta_parts.append(f"**File:** [`{rel_owl_path}`]({urllib.parse.quote(rel_owl_path)})")
    lines.append(" · ".join(meta_parts))
    if desc:
        lines.extend(["", desc])

    if preview_rel_paths:
        lines.extend(["", "<p>"])
        for idx, p_rel in enumerate(preview_rel_paths, 1):
            alt_txt = html.escape(f"{app_name} preview {idx}", quote=True)
            img_href = urllib.parse.quote(p_rel)
            lines.append(f'  <img src="{img_href}" width="240" alt="{alt_txt}" />')
        lines.append("</p>")

    if backend_entries:
        lines.extend(["", "**Backend files:**"])
        for be in backend_entries:
            repo_rel = be["repoRel"]
            target_abs = f"/{be['rel']}"
            href = urllib.parse.quote(repo_rel)
            lines.append(f"- [`{target_abs}`]({href})")

    lines.append(end_tag)
    block = "\n".join(lines)

    pattern = re.compile(re.escape(start_tag) + r"[\s\S]*?" + re.escape(end_tag), re.MULTILINE)
    if pattern.search(existing):
        updated = pattern.sub(lambda _m: block, existing, count=1)
    elif "<!-- OWL-STORE:CATALOG:END -->" in existing:
        updated = existing.replace("<!-- OWL-STORE:CATALOG:END -->", f"{block}\n\n<!-- OWL-STORE:CATALOG:END -->", 1)
    else:
        updated = existing.rstrip() + "\n\n" + block + "\n"

    readme_p.write_text(updated, encoding="utf-8")


def cmd_ext_publish(
    filename: str,
    dest: str,
    include_previews: bool = False,
    extra_previews: str = "",
    update_readme: bool = False,
    include_backends: bool = False,
):
    clean = Path(filename).name
    src_file = WIDGETS_DIR / clean
    if not src_file.is_file():
        return {"ok": False, "action": "ext-publish", "error": f"{clean} not found", "ts": time.time()}

    if dest == "downloads":
        dl = Path.home() / "Downloads"
        dl.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src_file), str(dl / clean))
        return {"ok": True, "action": "ext-publish", "dest": "Downloads", "file": clean, "ts": time.time()}

    if dest.startswith("folder:"):
        folder = dest.split(":", 1)[1]
        r = subprocess.run(["omalauncher", "put", str(src_file), folder], capture_output=True, text=True, timeout=12)
        if r.returncode != 0:
            return {"ok": False, "action": "ext-publish", "error": (r.stderr or "omalauncher put failed").strip(), "ts": time.time()}
        return {"ok": True, "action": "ext-publish", "dest": folder, "file": clean, "ts": time.time()}

    if dest.startswith("device:"):
        did = dest.split(":", 1)[1]
        raw = src_file.read_text(encoding="utf-8", errors="replace")
        r = subprocess.run(
            ["omalauncher-sync", "call", f"--device={did}", "put", clean],
            input=raw,
            capture_output=True,
            text=True,
            timeout=12,
        )
        if r.returncode != 0:
            return {"ok": False, "action": "ext-publish", "error": (r.stderr or "sync put failed").strip(), "ts": time.time()}
        return {"ok": True, "action": "ext-publish", "dest": did, "file": clean, "ts": time.time()}

    if dest == "git" or dest.startswith("git:"):
        sources = load_sources()
        target_sid = dest.split(":", 1)[1] if dest.startswith("git:") else ""
        if target_sid:
            psrc = next((s for s in sources if s["id"] == target_sid and s.get("kind") == "personal_git"), None)
        else:
            psrc = next((s for s in sources if s.get("kind") == "personal_git" and s.get("enabled", True) and (s.get("url") or "").strip()), None)
        url = (psrc or {}).get("url", "").strip()
        if not psrc or not url:
            return {"ok": False, "action": "ext-publish", "error": "Add a Personal Git Repo in Sources first", "ts": time.time()}
        repo_dir = REPOS_DIR / _repo_dir_name(psrc["id"])
        try:
            _git_clone_or_pull_treeless(url, repo_dir, full_checkout=True)
            env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
            aname = (psrc.get("authorName") or "").strip()
            aemail = (psrc.get("authorEmail") or "").strip()
            if aname:
                subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", aname], env=env, check=True, capture_output=True, timeout=5)
            if aemail:
                subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", aemail], env=env, check=True, capture_output=True, timeout=5)
            parsed = parse_owl_quick(src_file.read_text(encoding="utf-8", errors="replace"), clean.removesuffix(".owl"))
            folder = f"{parsed['owlType']}s"
            out_dir = repo_dir / folder
            out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src_file), str(out_dir / clean))

            pushed_previews = 0
            stem = clean.removesuffix(".owl")
            prev_rel_dir = f"{folder}/previews/{stem}"
            prev_out_dir = repo_dir / prev_rel_dir
            prev_rel_paths: list[str] = []
            if include_previews or update_readme:
                prev_paths = _collect_item_preview_paths(clean, extra_previews) if include_previews else []
                if prev_paths:
                    if prev_out_dir.exists():
                        shutil.rmtree(prev_out_dir)
                    prev_out_dir.mkdir(parents=True, exist_ok=True)
                    used_names: set[str] = set()
                    for idx, src_img in enumerate(prev_paths, 1):
                        safe_img = re.sub(r"[^A-Za-z0-9._-]", "_", src_img.name) or f"preview_{idx}{src_img.suffix.lower()}"
                        clean_base = re.sub(r"^\d{2}_", "", safe_img)
                        dst_name = f"{idx:02d}_{clean_base}"
                        if dst_name in used_names:
                            dst_name = f"{idx:02d}_{src_img.stem}_{idx}{src_img.suffix.lower()}"
                        used_names.add(dst_name)
                        shutil.copy2(str(src_img), str(prev_out_dir / dst_name))
                        prev_rel_paths.append(f"{prev_rel_dir}/{dst_name}")
                        pushed_previews += 1
                    subprocess.run(["git", "-C", str(repo_dir), "add", "-A", "--", prev_rel_dir], env=env, check=True, capture_output=True, timeout=10)
                elif prev_out_dir.is_dir():
                    for ep in sorted(prev_out_dir.iterdir()):
                        if ep.is_file() and ep.suffix.lower() in IMAGE_EXTS:
                            prev_rel_paths.append(f"{prev_rel_dir}/{ep.name}")

            pushed_backends = 0
            backend_rel_dir = f"{folder}/backends/{stem}"
            backend_out_dir = repo_dir / backend_rel_dir
            backend_entries: list[dict] = []
            if include_backends or update_readme:
                bfiles = collect_backend_files(clean) if include_backends else []
                if bfiles:
                    if backend_out_dir.exists():
                        shutil.rmtree(backend_out_dir)
                    for bf in bfiles:
                        dst_bf = backend_out_dir / bf["rel"]
                        dst_bf.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(bf["path"], str(dst_bf))
                        backend_entries.append({
                            "rel": bf["rel"],
                            "repoRel": f"{backend_rel_dir}/{bf['rel']}",
                        })
                        pushed_backends += 1
                    subprocess.run(["git", "-C", str(repo_dir), "add", "-A", "--", backend_rel_dir], env=env, check=True, capture_output=True, timeout=10)
                elif backend_out_dir.is_dir():
                    for root_d, _dirs, files_d in os.walk(backend_out_dir):
                        for fn_d in sorted(files_d):
                            full_d = Path(root_d) / fn_d
                            rel_inside = str(full_d.relative_to(backend_out_dir))
                            backend_entries.append({
                                "rel": rel_inside,
                                "repoRel": f"{backend_rel_dir}/{rel_inside}",
                            })

            if update_readme:
                _update_repo_readme(repo_dir, psrc.get("name", ""), f"{folder}/{clean}", parsed, prev_rel_paths, backend_entries)
                subprocess.run(["git", "-C", str(repo_dir), "add", "--", "README.md"], env=env, check=True, capture_output=True, timeout=10)

            subprocess.run(["git", "-C", str(repo_dir), "add", "--", f"{folder}/{clean}"], env=env, check=True, capture_output=True, timeout=10)
            st = subprocess.run(["git", "-C", str(repo_dir), "status", "--porcelain"], env=env, capture_output=True, text=True, timeout=10)
            if not st.stdout.strip():
                pushed = list(psrc.get("pushedFiles") or [])
                if clean not in pushed:
                    pushed.append(clean)
                    psrc["pushedFiles"] = sorted(pushed)
                    psrc["pushedCount"] = len(psrc["pushedFiles"])
                    save_sources(sources)
                return {
                    "ok": True,
                    "action": "ext-publish",
                    "dest": f"{psrc['name']} (up to date)",
                    "file": clean,
                    "previews": pushed_previews,
                    "backends": pushed_backends,
                    "backendFiles": [e["rel"] for e in backend_entries],
                    "readmeUpdated": update_readme,
                    "pushedCount": len(psrc.get("pushedFiles") or []),
                    "pulledCount": psrc.get("pulledCount", psrc.get("count", 0)),
                    "ts": time.time(),
                }
            extras_msg = []
            if pushed_previews:
                extras_msg.append(f"{pushed_previews} preview(s)")
            if pushed_backends:
                extras_msg.append(f"{pushed_backends} backend file(s)")
            msg = (
                f"Publish {clean}"
                + (f" with {' + '.join(extras_msg)}" if extras_msg else "")
                + (" + README" if update_readme else "")
            )
            subprocess.run(["git", "-C", str(repo_dir), "commit", "-m", msg], env=env, check=True, capture_output=True, timeout=10)
            pr = subprocess.run(["git", "-C", str(repo_dir), "push"], env=env, capture_output=True, text=True, timeout=25)
            if pr.returncode != 0:
                return {"ok": False, "action": "ext-publish", "error": (pr.stderr or "git push failed").strip()[:160], "ts": time.time()}
            pushed = list(psrc.get("pushedFiles") or [])
            if clean not in pushed:
                pushed.append(clean)
            psrc["pushedFiles"] = sorted(pushed)
            psrc["pushedCount"] = len(psrc["pushedFiles"])
            save_sources(sources)
            return {
                "ok": True,
                "action": "ext-publish",
                "dest": psrc["name"],
                "file": clean,
                "previews": pushed_previews,
                "backends": pushed_backends,
                "backendFiles": [e["rel"] for e in backend_entries],
                "readmeUpdated": update_readme,
                "pushedCount": psrc["pushedCount"],
                "pulledCount": psrc.get("pulledCount", psrc.get("count", 0)),
                "ts": time.time(),
            }
        except Exception as exc:
            return {"ok": False, "action": "ext-publish", "error": str(exc)[:160], "ts": time.time()}

    return {"ok": False, "action": "ext-publish", "error": f"Unknown publish target: {dest}", "ts": time.time()}


def cmd_ext_launch_desktop(desktop_id: str):
    p = Path.home() / ".local/share/applications" / f"{Path(desktop_id).name}.desktop"
    if not p.is_file():
        return {"ok": False, "action": "ext-launch", "error": "Desktop file not found", "ts": time.time()}
    txt = p.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^\s*Exec\s*=\s*(.+)$", txt, re.MULTILINE)
    if not m:
        return {"ok": False, "action": "ext-launch", "error": "No Exec line", "ts": time.time()}
    cmd_line = re.sub(r"\s+%[fFuUick]", "", m.group(1)).strip()
    subprocess.Popen(cmd_line, shell=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return {"ok": True, "action": "ext-launch", "name": desktop_id, "ts": time.time()}


def get_external_snapshot() -> dict:
    sources = load_sources()
    cache = load_cache()
    all_cat = cache.get("items", [])
    updates = cache.get("updates", [])
    linux_items = cache.get("linux", [])
    devices = cache.get("devices", [])
    folders = cache.get("folders", [])

    # Sort catalog cleanly: PRs, personal, custom, devices, folders, then official uninstalled/installed (capped for fast OWL binding)
    prs = [x for x in all_cat if x.get("sourceKind") == "pr"]
    non_off = [x for x in all_cat if x.get("sourceKind") not in ("official", "pr")]
    off = [x for x in all_cat if x.get("sourceKind") == "official"]
    ordered_cat = updates + prs + non_off + off

    return {
        "sources": sources,
        "syncedAt": cache.get("syncedAt", 0),
        "updates": updates[:60],
        "catalog": ordered_cat[:180],
        "catalogTotal": len(all_cat),
        "linux": linux_items[:150],
        "linuxTotal": len(linux_items),
        "devices": devices,
        "folders": folders,
    }


def cmd_ext_search(query: str = "", kind_filter: str = "all"):
    cache = load_cache()
    q = (query or "").strip().lower()
    if kind_filter == "linux":
        pool = cache.get("linux", [])
    elif kind_filter == "updates":
        pool = cache.get("updates", [])
    else:
        pool = cache.get("items", [])
        if kind_filter != "all":
            pool = [x for x in pool if x.get("sourceKind") == kind_filter]

    if q:
        pool = [
            x for x in pool
            if q in (x.get("name") or "").lower()
            or q in (x.get("author") or "").lower()
            or q in (x.get("slug") or "").lower()
            or q in (x.get("description") or "").lower()
            or q in (x.get("owlType") or "").lower()
            or q in (x.get("sourceName") or "").lower()
        ]
    return {"ok": True, "items": pool[:180], "total": len(pool)}
