#!/usr/bin/env python3
import base64
import difflib
import glob
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
import tomllib
import zlib
from pathlib import Path

import external_sources

WIDGETS_DIR = Path.home() / ".config/omalauncher/widgets"
REMOVED_DIR = WIDGETS_DIR / ".removed"
PREVIEW_DIR = WIDGETS_DIR / ".preview"
ERRORS_DIR = WIDGETS_DIR / ".errors"
CHECK_DIR = WIDGETS_DIR / ".check"
ICONS_DIR = Path.home() / ".config/omalauncher/widgets/.my-store/icons"
UPLOADS_DIR = Path.home() / ".config/omalauncher/widgets/.my-store/uploads"
UNDO_DIR = Path.home() / ".config/omalauncher/widgets/.my-store/undo-tmp"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
HOME_LAYOUT = Path.home() / ".config/omalauncher/home/layout.toml"
STYLE_TOML = Path.home() / ".config/omalauncher/style/style.toml"

PROTECTED_FILES = {"drawer.owl", "strip.owl", "keybar.owl", "my-store.owl"}

# Known untouched stock file SHA-256 baselines from omalauncher
STOCK_BASELINES = {
    "10-today.owl": "edf2904a85f21244f56cd1795f81cc56ae7f70cf4d59ffff7522aac6adef04c2",
    "20-fetch.owl": "7d7b43dbe96f7a942877c2f9e036064ba8e8eb484c4a382cbbf5fe470e3c4dae",
    "45-terminal.owl": "9f9ee50a3736c31b338df27b618f88a2f7446f9dfc0ea64281b10c521722051b",
    "50-koi.owl": "f4e32cf4e8094adcab64324a287434457d091bf78cb2d104aa3befe3187e02b6",
    "60-owl.owl": "a44866d9706220f82d6b6346259a99d6ef5875cacccd5cc0cdbae8a599da3802",
    "controls.owl": "6974a36f1ac9f120037a6e8ed6107654a2091b2ceb208e7260c137268c365678",
    "keybar.owl": "1b0dfebd40672f67958290a8ad1429a8022186425eb26ef0dbdc7cffb6000623",
    "wallpaper-aurora.owl": "b1e54cda0f8988097cfba294f25861fd4e6bda140dd865fd8cbb2a9cad751782",
    "wallpaper-digital-eye.owl": "85deaac08c2468dc2ce515c89dd472ca2f5d952498c48890711ffa6500c53701",
    "wallpaper-horizon.owl": "806c0f7630fb11b28eb205ee022caeecf84a0175554ccf697972e780f839c3b8",
    "wallpaper-jellyfish.owl": "bfdfff0e5067d8983bfcd204f9c98cafc04fcb14a170ba318c9ccdbde7165b27",
}

STOCK_REF_FILES = {
    "drawer.owl": WIDGETS_DIR / ".stock-drawer.owl",
    "keybar.owl": WIDGETS_DIR / ".stock-keybar.owl",
    "strip.owl": WIDGETS_DIR / ".stock-strip.owl",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_owl_name(name: str) -> str | None:
    if not name or not re.fullmatch(r"[A-Za-z0-9._-]+\.owl", name):
        return None
    if name.startswith("."):
        return None
    return name


def safe_bak_name(name: str) -> str | None:
    if not name or not re.fullmatch(r"[A-Za-z0-9._-]+\.bak", name):
        return None
    if name.startswith("."):
        return None
    return name


def load_market_manifests() -> dict:
    market = {}
    for mpath in sorted(glob.glob(str(WIDGETS_DIR / ".market*.json"))):
        try:
            with open(mpath, "r", encoding="utf-8") as f:
                data = json.load(f).get("data", {})
            for slug, info in data.items():
                fn = info.get("file")
                if fn:
                    market[fn] = {
                        "slug": slug,
                        "version": info.get("version", ""),
                        "sha256": info.get("sha256", ""),
                        "requires": info.get("requires", {}),
                    }
        except Exception:
            pass
    return market


def load_placements() -> dict:
    placements: dict[str, dict] = {}

    if HOME_LAYOUT.is_file():
        try:
            with open(HOME_LAYOUT, "rb") as f:
                layout = tomllib.load(f)
            tile_page = 0
            face_page = 0
            for page in layout.get("page", []):
                if "face" in page:
                    face_page += 1
                    fn = page["face"]
                    placements[fn] = {
                        "where": f"Face · Page {face_page}",
                        "onHome": True,
                        "kind": "face",
                    }
                elif "tiles" in page:
                    tile_page += 1
                    for t in page.get("tiles", []):
                        if "widget" in t:
                            fn = t["widget"]
                            w = t.get("w")
                            h = t.get("h")
                            sz = f" · {w}×{h}" if w and h else ""
                            placements[fn] = {
                                "where": f"Home · Page {tile_page}{sz}",
                                "onHome": True,
                                "kind": "widget",
                                "page": tile_page,
                                "w": w,
                                "h": h,
                            }
                        elif "app" in t and isinstance(t["app"], str) and t["app"].startswith("owl:"):
                            fn = t["app"][4:]
                            placements[fn] = {
                                "where": f"Pinned · Page {tile_page}",
                                "onHome": True,
                                "kind": "app",
                                "page": tile_page,
                            }
        except Exception:
            pass

    if STYLE_TOML.is_file():
        try:
            with open(STYLE_TOML, "rb") as f:
                style = tomllib.load(f)
            wp = style.get("wallpaper")
            if isinstance(wp, str) and wp.endswith(".owl"):
                placements[wp] = {"where": "Home wallpaper", "onHome": True, "kind": "wallpaper"}
            lwp = style.get("lock-wallpaper")
            if isinstance(lwp, str) and lwp.endswith(".owl"):
                prev = placements.get(lwp)
                if prev:
                    prev["where"] = "Home & Lock wallpaper"
                else:
                    placements[lwp] = {"where": "Lock screen wallpaper", "onHome": True, "kind": "wallpaper"}
            gest = style.get("gestures", {})
            for gkey, label in [("swipe-down", "Swipe down"), ("swipe-up", "Swipe up"), ("double-tap", "Double tap")]:
                val = gest.get(gkey)
                if isinstance(val, str) and val.endswith(".owl"):
                    placements[val] = {"where": f"Gesture · {label}", "onHome": True, "kind": "panel"}
        except Exception:
            pass

    for fn, label in [
        ("drawer.owl", "Active App Drawer"),
        ("strip.owl", "Active Recent Strip"),
        ("keybar.owl", "Active Terminal Key Bar"),
    ]:
        if fn not in placements and (WIDGETS_DIR / fn).is_file():
            placements[fn] = {"where": label, "onHome": True, "kind": "system"}

    return placements


def extract_brace_block(text: str, start_idx: int) -> str:
    depth = 0
    in_str = None
    escape = False
    i = start_idx
    n = len(text)
    while i < n:
        ch = text[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_str:
            if ch == "\\" and in_str != "'":
                escape = True
            elif text.startswith(in_str, i):
                in_str = None
                i += 1
                continue
            i += 1
            continue
        if text.startswith('"""', i):
            in_str = '"""'
            i += 3
            continue
        if ch in ('"', "'"):
            in_str = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start_idx : i + 1]
        i += 1
    return text[start_idx:]


def parse_owl_metadata(text: str, filename: str) -> dict:
    owl_type = "widget"
    name = filename.removesuffix(".owl")
    m = re.search(
        r'^\s*(widget|app|face|panel|keybar|strip|wallpaper)\s+"([^"]+)"\s*\{',
        text,
        re.MULTILINE,
    )
    if m:
        owl_type = m.group(1)
        name = m.group(2)

    meta = {"owl": 1, "description": "", "version": "", "license": "", "category": ""}
    mm = re.search(r"\bmeta\s*\{", text)
    if mm:
        block = extract_brace_block(text, mm.end() - 1)
        om = re.search(r"\bowl\s*:\s*([0-9]+)", block)
        if om:
            meta["owl"] = int(om.group(1))
        for field in ("description", "version", "license", "category"):
            fm = re.search(rf'\b{field}\s*:\s*"((?:\\.|[^"\\])*)"', block)
            if fm:
                meta[field] = fm.group(1).replace('\\"', '"')

    size_m = re.search(r"^\s*size\s*:\s*([0-9]+x[0-9]+)", text, re.MULTILINE)
    size_str = size_m.group(1) if size_m else ""

    pacman_reqs = []
    rm = re.search(r"\brequires\s*\{", text)
    if rm:
        rblock = extract_brace_block(text, rm.end() - 1)
        pm = re.search(r"\bpacman\s*:\s*\[([^\]]*)\]", rblock)
        if pm:
            pacman_reqs = re.findall(r'"([^"]+)"', pm.group(1))

    sources = []
    for sm in re.finditer(
        r"^\s*source\s+[A-Za-z0-9_]+\s*=\s*(android\.[A-Za-z0-9_]+|cmd|http|ws|stream|file|clock)\b",
        text,
        re.MULTILINE,
    ):
        kind = sm.group(1)
        if kind not in sources:
            sources.append(kind)

    has_persist = bool(re.search(r"^\s*state\s+.+\bpersist\b", text, re.MULTILINE))
    has_secret = bool(re.search(r"^\s*state\s+.+\bsecret\b", text, re.MULTILINE))
    has_screen = bool(re.search(r"^\s*screen\s*\{", text, re.MULTILINE))

    return {
        "owlType": owl_type,
        "name": name,
        "owlLevel": meta["owl"],
        "description": meta["description"],
        "version": meta["version"],
        "license": meta["license"],
        "category": meta["category"],
        "declaredSize": size_str,
        "requires": pacman_reqs,
        "sources": sources,
        "hasPersist": has_persist,
        "hasSecret": has_secret,
        "hasScreen": has_screen,
    }


def extract_icon_preview(text: str, filename: str, owl_type: str, file_sha: str, in_removed: bool) -> tuple[str, bool]:
    """Return (icon_path, is_square_icon) using app icon or passive existing tile thumbnail."""
    # 1. For owl apps, extract declared SVG or base64 asset icon with a stable filename
    if owl_type == "app":
        ICONS_DIR.mkdir(parents=True, exist_ok=True)
        m_svg = re.search(r'^\s*icon\s*:\s*"""([\s\S]*?)"""', text, re.MULTILINE)
        if not m_svg:
            m_svg = re.search(r'^\s*icon\s*:\s*"((?:\\.|[^"\\])*)"', text, re.MULTILINE)
        if m_svg:
            svg = m_svg.group(1).strip()
            if "<svg" in svg:
                svg_rendered = svg.replace("currentColor", "#7AA2F7")
                out = ICONS_DIR / f"{filename}.svg"
                if not out.is_file() or out.read_text(encoding="utf-8", errors="replace") != svg_rendered:
                    out.write_text(svg_rendered, encoding="utf-8")
                return str(out), True
        m_asset_ref = re.search(r'^\s*icon\s*:\s*([A-Za-z_][A-Za-z0-9_]*)', text, re.MULTILINE)
        if m_asset_ref:
            var = m_asset_ref.group(1)
            m_b64 = re.search(rf'^\s*asset\s+{re.escape(var)}\s*=\s*base64"([A-Za-z0-9+/=\s]+)"', text, re.MULTILINE)
            if m_b64:
                try:
                    raw = base64.b64decode(m_b64.group(1))
                    ext = "webp" if raw[:4] == b"RIFF" else "png"
                    out = ICONS_DIR / f"{filename}.{ext}"
                    if not out.is_file() or out.read_bytes() != raw:
                        out.write_bytes(raw)
                    return str(out), True
                except Exception:
                    pass

    # 2. For widgets/faces/panels/wallpapers, use passive existing thumbnail from .preview/ if present
    if not in_removed:
        tile_png = PREVIEW_DIR / f"{filename}.png"
        if tile_png.is_file():
            return str(tile_png), True
        if owl_type in ("face", "panel", "wallpaper"):
            screen_png = PREVIEW_DIR / f"{filename}.screen.png"
            if screen_png.is_file():
                return str(screen_png), False

    return "", False


def read_store_default_previews(filename: str) -> list[dict]:
    """Return existing static .preview/*.png files for store/default items (no owl-check execution)."""
    previews = []
    tile_png = PREVIEW_DIR / f"{filename}.png"
    screen_png = PREVIEW_DIR / f"{filename}.screen.png"
    later_png = PREVIEW_DIR / f"{filename}.later.png"
    if tile_png.is_file():
        previews.append({"label": "Tile", "src": str(tile_png), "kind": "tile"})
    if screen_png.is_file():
        previews.append({"label": "Screen", "src": str(screen_png), "kind": "screen"})
    if later_png.is_file():
        previews.append({"label": "+3s Frame", "src": str(later_png), "kind": "later"})
    return previews


def read_health_status(filename: str) -> dict:
    check_path = CHECK_DIR / f"{filename}.txt"
    err_path = ERRORS_DIR / f"{filename}.txt"

    result = "unchecked"
    if check_path.is_file():
        try:
            for line in check_path.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "result":
                    result = parts[1]
                    break
        except Exception:
            pass

    errors = []
    warnings = []
    if err_path.is_file():
        try:
            for line in err_path.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if not s:
                    continue
                if s.startswith("runtime: warning:") or s.startswith("runtime: drawing takes"):
                    warnings.append(s)
                else:
                    errors.append(s)
        except Exception:
            pass

    if result == "ok":
        compiles = len(errors) == 0
    elif result == "unchecked":
        compiles = len(errors) == 0
    else:
        compiles = False

    return {
        "checkResult": result,
        "compiles": compiles,
        "errors": errors[:15],
        "warnings": warnings[:10],
    }


def compute_diff_summary(path: Path, filename: str, origin: str) -> dict:
    ref_path = None
    ref_label = ""
    if origin == "edited-stock" and filename in STOCK_REF_FILES and STOCK_REF_FILES[filename].is_file():
        ref_path = STOCK_REF_FILES[filename]
        ref_label = f"vs {ref_path.name}"
    else:
        bak = WIDGETS_DIR / f"{filename}.bak"
        if bak.is_file():
            ref_path = bak
            ref_label = f"vs {bak.name}"

    if not ref_path:
        return {"hasDiff": False, "added": 0, "removed": 0, "refLabel": "", "lines": []}

    try:
        old_lines = ref_path.read_text(encoding="utf-8", errors="replace").splitlines()
        new_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        diff = list(difflib.unified_diff(old_lines, new_lines, fromfile=ref_path.name, tofile=filename, n=1))
        added = sum(1 for l in diff if l.startswith("+") and not l.startswith("+++"))
        removed = sum(1 for l in diff if l.startswith("-") and not l.startswith("---"))
        snippet = []
        for l in diff[2:]:
            if len(snippet) >= 40:
                break
            snippet.append(l[:140])
        return {
            "hasDiff": len(diff) > 0,
            "added": added,
            "removed": removed,
            "refLabel": ref_label,
            "lines": snippet,
        }
    except Exception:
        return {"hasDiff": False, "added": 0, "removed": 0, "refLabel": "", "lines": []}


def classify_file(path: Path, market: dict, readme_mtime: float, in_removed: bool = False) -> tuple[str, dict | None]:
    fn = path.name
    raw = path.read_bytes()
    sha = sha256_bytes(raw)
    mtime = path.stat().st_mtime

    m_info = market.get(fn)
    if m_info:
        if m_info.get("sha256") and sha == m_info["sha256"]:
            return "store", m_info
        return "edited-store", m_info

    if fn in STOCK_REF_FILES and STOCK_REF_FILES[fn].is_file():
        ref_sha = sha256_bytes(STOCK_REF_FILES[fn].read_bytes())
        return ("stock" if sha == ref_sha else "edited-stock"), None

    if fn in STOCK_BASELINES:
        if sha == STOCK_BASELINES[fn]:
            return "stock", None
        if readme_mtime and abs(mtime - readme_mtime) <= 10:
            return "stock", None
        return "edited-stock", None

    # A removed market file whose manifest entry was pruned is still a store item
    if in_removed and fn.startswith("market-"):
        return "store", None

    return "created", None


def build_item(path: Path, market: dict, placements: dict, readme_mtime: float, in_removed: bool = False) -> dict:
    fn = path.name
    raw = path.read_bytes()
    file_sha = sha256_bytes(raw)
    text = raw.decode("utf-8", errors="replace")
    st = path.stat()
    origin, m_info = classify_file(path, market, readme_mtime, in_removed=in_removed)
    meta = parse_owl_metadata(text, fn)
    icon_path, icon_is_tile = extract_icon_preview(text, fn, meta["owlType"], file_sha, in_removed)
    health = read_health_status(fn) if not in_removed else {
        "checkResult": "removed",
        "compiles": True,
        "errors": [],
        "warnings": [],
    }
    place = placements.get(fn, {})
    diff = compute_diff_summary(path, fn, origin) if not in_removed else {
        "hasDiff": False, "added": 0, "removed": 0, "refLabel": "", "lines": []
    }

    is_edited = origin in ("edited-store", "edited-stock")
    is_created = origin == "created"
    is_mine = is_created or is_edited
    previews = read_store_default_previews(fn) if (not in_removed and (origin == "store" or origin == "stock")) else []

    if in_removed:
        origin_label = (
            "Removed · Created by you" if is_created
            else ("Removed · Edited by you" if is_edited
                  else ("Removed · Default" if origin == "stock"
                        else (f"Removed · Store ({m_info.get('slug', '')})" if m_info else "Removed · Store")))
        )
    elif origin == "created":
        origin_label = "Created by you"
    elif origin == "edited-store":
        origin_label = f"Edited · Store ({m_info.get('slug', '')})" if m_info else "Edited · Store"
    elif origin == "edited-stock":
        origin_label = "Edited · Stock UI"
    elif origin == "store":
        origin_label = f"Store ({m_info.get('slug', '')})" if m_info else "Store"
    else:
        origin_label = "Default · Stock"

    if in_removed:
        badge = "created" if is_created else ("edited" if is_edited else ("default" if origin == "stock" else "store"))
    elif origin == "stock":
        badge = "default"
    else:
        badge = "created" if is_created else ("edited" if is_edited else origin)

    where = place.get("where", "")
    if not where:
        if in_removed:
            where = "In .removed/ trash"
        elif meta["owlType"] == "app":
            where = "App drawer"
        elif meta["owlType"] == "widget":
            where = "Not on home"
        elif meta["owlType"] == "wallpaper":
            where = "Not picked in style"
        else:
            where = "Inactive"

    bak_path = WIDGETS_DIR / f"{fn}.bak"
    has_bak = bak_path.is_file()
    bak_up_to_date = False
    bak_mtime = 0
    if has_bak:
        try:
            bak_up_to_date = sha256_bytes(bak_path.read_bytes()) == file_sha
            bak_mtime = int(bak_path.stat().st_mtime)
        except Exception:
            pass

    backend_list = external_sources.collect_backend_files(fn) if (is_mine and not in_removed) else []

    return {
        "file": fn,
        "path": str(path),
        "name": meta["name"],
        "owlType": meta["owlType"],
        "drawerKey": f"owl:{fn}" if meta["owlType"] == "app" else "",
        "origin": origin,
        "badge": badge,
        "originLabel": origin_label,
        "isCreated": is_created,
        "isEdited": is_edited,
        "isMine": is_mine,
        "isStore": origin == "store",
        "isDefault": origin == "stock",
        "inRemoved": in_removed,
        "trashGroup": ("mine" if is_mine else ("default" if origin == "stock" else "store")) if in_removed else "",
        "protected": fn in PROTECTED_FILES,
        "owlLevel": meta["owlLevel"],
        "description": meta["description"],
        "version": meta["version"],
        "license": meta["license"],
        "category": meta["category"],
        "declaredSize": meta["declaredSize"],
        "requires": meta["requires"],
        "sources": meta["sources"],
        "hasPersist": meta["hasPersist"],
        "hasSecret": meta["hasSecret"],
        "hasScreen": meta["hasScreen"],
        "where": where,
        "onHome": bool(place.get("onHome", False)),
        "compiles": health["compiles"],
        "checkResult": health["checkResult"],
        "errors": health["errors"],
        "warnings": health["warnings"],
        "iconPreview": icon_path,
        "iconCover": icon_is_tile,
        "previews": previews,
        "filePreviews": read_uploaded_file_previews(fn) if (is_mine and not in_removed) else [],
        "backendFiles": [b["rel"] for b in backend_list],
        "backendNames": [b["name"] for b in backend_list],
        "backendCount": len(backend_list),
        "isBak": False,
        "bakFile": "",
        "targetFile": fn,
        "bakGroup": "",
        "activeExists": not in_removed,
        "sizeBytes": st.st_size,
        "lines": len(text.splitlines()),
        "mtime": int(st.st_mtime),
        "hasBak": has_bak,
        "bakUpToDate": bak_up_to_date,
        "bakMtime": bak_mtime,
        "marketSlug": m_info.get("slug", "") if m_info else "",
        "marketVersion": m_info.get("version", "") if m_info else "",
        "diff": diff,
    }


def code_shingles(text: str) -> set[int]:
    """Extract normalized 5-gram code structure shingles ignoring comments/whitespace."""
    cleaned = re.sub(r"//.*", "", text)
    toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\"[^\"]*\"|\d+|\{|\}|\[|\]", cleaned)
    if len(toks) < 5:
        return {hash(tuple(toks))} if toks else set()
    return {hash(tuple(toks[i : i + 5])) for i in range(len(toks) - 4)}


def build_bak_item(
    path: Path,
    active_info: dict[str, dict],
    removed_files: set[str],
    in_removed: bool = False,
) -> dict:
    bak_name = path.name
    raw_target = bak_name[:-4]
    target_fn = raw_target if raw_target.endswith(".owl") else f"{raw_target}.owl"
    raw = path.read_bytes()
    bak_sha = sha256_bytes(raw)
    text = raw.decode("utf-8", errors="replace")
    st = path.stat()
    meta = parse_owl_metadata(text, target_fn)
    bak_shingles = code_shingles(text)

    exact_act = active_info.get(target_fn)
    diff = {"hasDiff": False, "added": 0, "removed": 0, "refLabel": "", "lines": []}
    matched_fn = ""
    sim_pct = 0

    if in_removed:
        bak_group = "removed"
        badge = ".bak"
        origin_label = "Removed · .bak Backup"
        where = "In .removed/ trash"
        exact_act = None
    else:
        # 1. Exact SHA-256 match against target or any active file -> installed
        exact_sha_fn = ""
        if exact_act is not None and exact_act["sha"] == bak_sha:
            exact_sha_fn = target_fn
        else:
            for fn, info in active_info.items():
                if info["sha"] == bak_sha:
                    exact_sha_fn = fn
                    break

        if exact_sha_fn:
            bak_group = "installed"
            badge = "installed"
            matched_fn = exact_sha_fn
            sim_pct = 100
            origin_label = f"Installed · matches {matched_fn}"
            where = f"Matches active {matched_fn}"
        else:
            # 2. Structural code similarity across ALL active .owl files (independent of filename)
            best_score = -1.0
            best_fn = ""
            best_sim = 0
            for fn, info in active_info.items():
                ash = info["shingles"]
                if not bak_shingles or not ash:
                    continue
                inter = len(bak_shingles & ash)
                if inter == 0:
                    continue
                union = len(bak_shingles | ash)
                jacc = inter / union
                cont = inter / min(len(bak_shingles), len(ash))
                if jacc >= 0.25 and cont >= 0.55:
                    score = 0.6 * jacc + 0.4 * cont
                    # Slightly prefer same owlType on near-ties
                    if info.get("owlType") == meta["owlType"]:
                        score += 0.02
                    if score > best_score:
                        best_score = score
                        best_fn = fn
                        best_sim = int(round((0.5 * jacc + 0.5 * cont) * 100))

            # Fallback: same filename exists with different content even if heavily rewritten
            if not best_fn and exact_act is not None:
                best_fn = target_fn
                ash = exact_act["shingles"]
                inter = len(bak_shingles & ash)
                if inter and bak_shingles and ash:
                    jacc = inter / len(bak_shingles | ash)
                    cont = inter / min(len(bak_shingles), len(ash))
                    best_sim = int(round((0.5 * jacc + 0.5 * cont) * 100))

            if best_fn:
                bak_group = "fork"
                badge = "fork"
                matched_fn = best_fn
                sim_pct = best_sim
                origin_label = f"Fork / Mod · {sim_pct}% code match to {matched_fn}"
                where = f"Mod of {matched_fn} ({sim_pct}% match)"
                try:
                    old_lines = text.splitlines()
                    new_lines = Path(active_info[matched_fn]["path"]).read_text(encoding="utf-8", errors="replace").splitlines()
                    d_lines = list(difflib.unified_diff(old_lines, new_lines, fromfile=bak_name, tofile=matched_fn, n=1))
                    added = sum(1 for l in d_lines if l.startswith("+") and not l.startswith("+++"))
                    removed = sum(1 for l in d_lines if l.startswith("-") and not l.startswith("---"))
                    diff = {
                        "hasDiff": len(d_lines) > 0,
                        "added": added,
                        "removed": removed,
                        "refLabel": f"{bak_name} → {matched_fn}",
                        "lines": [l[:140] for l in d_lines[2:42]],
                    }
                except Exception:
                    pass
            else:
                bak_group = "not_installed"
                badge = "not installed"
                origin_label = f"Not installed · installs as {target_fn}"
                where = "Not installed · Also in Trash" if target_fn in removed_files else f"Not installed · installs as {target_fn}"

    if meta["owlType"] == "app":
        icon_path, icon_is_tile = extract_icon_preview(text, bak_name, meta["owlType"], bak_sha, in_removed=False)
    elif matched_fn:
        icon_path, icon_is_tile = extract_icon_preview(text, matched_fn, meta["owlType"], bak_sha, in_removed=False)
    else:
        icon_path, icon_is_tile = "", False

    match_info = active_info.get(matched_fn) if matched_fn else None

    return {
        "file": bak_name,
        "path": str(path),
        "name": meta["name"],
        "owlType": meta["owlType"],
        "drawerKey": "",
        "origin": f"bak-{bak_group}",
        "badge": badge,
        "originLabel": origin_label,
        "isCreated": False,
        "isEdited": False,
        "isMine": False,
        "isStore": False,
        "isDefault": False,
        "inRemoved": in_removed,
        "trashGroup": "bak" if in_removed else "",
        "isBak": True,
        "bakFile": bak_name,
        "targetFile": target_fn,
        "matchedFile": matched_fn,
        "similarityPct": sim_pct,
        "exactActiveExists": exact_act is not None,
        "bakGroup": bak_group,
        "activeExists": match_info is not None,
        "protected": (matched_fn or target_fn) in PROTECTED_FILES,
        "owlLevel": meta["owlLevel"],
        "description": meta["description"],
        "version": meta["version"],
        "license": meta["license"],
        "category": meta["category"],
        "declaredSize": meta["declaredSize"],
        "requires": meta["requires"],
        "sources": meta["sources"],
        "hasPersist": meta["hasPersist"],
        "hasSecret": meta["hasSecret"],
        "hasScreen": meta["hasScreen"],
        "where": where,
        "onHome": bool(match_info and match_info.get("onHome", False)),
        "compiles": True,
        "checkResult": "bak",
        "errors": [],
        "warnings": [],
        "iconPreview": icon_path,
        "iconCover": icon_is_tile,
        "previews": [],
        "filePreviews": [],
        "sizeBytes": st.st_size,
        "lines": len(text.splitlines()),
        "mtime": int(st.st_mtime),
        "hasBak": True,
        "marketSlug": "",
        "marketVersion": "",
        "diff": diff,
    }


def cmd_scan():
    market = load_market_manifests()
    placements = load_placements()
    readme_p = WIDGETS_DIR / "README.md"
    readme_mtime = readme_p.stat().st_mtime if readme_p.is_file() else 0.0

    all_items = []
    active_files = set()
    active_slugs = set()
    active_info: dict[str, dict] = {}

    for p in sorted(WIDGETS_DIR.iterdir()):
        if not p.is_file() or p.name.startswith(".") or not p.name.endswith(".owl"):
            continue
        active_files.add(p.name)
        if p.name in market and market[p.name].get("slug"):
            active_slugs.add(market[p.name]["slug"])
        raw_b = p.read_bytes()
        item = build_item(p, market, placements, readme_mtime, in_removed=False)
        all_items.append(item)
        active_info[p.name] = {
            "sha": sha256_bytes(raw_b),
            "path": str(p),
            "owlType": item["owlType"],
            "onHome": item["onHome"],
            "shingles": code_shingles(raw_b.decode("utf-8", errors="replace")),
        }

    removed_items = []
    removed_files = set()
    if REMOVED_DIR.is_dir():
        for p in sorted(REMOVED_DIR.iterdir()):
            if not p.is_file() or p.name.startswith(".") or not p.name.endswith(".owl"):
                continue
            removed_files.add(p.name)
            # Never show an item in Trash if it is currently installed/reinstalled in widgets/
            if p.name in active_files:
                continue
            m_info = market.get(p.name)
            if m_info and m_info.get("slug") in active_slugs:
                continue
            item = build_item(p, market, placements, readme_mtime, in_removed=True)
            removed_items.append(item)

    bak_items = []
    active_bak_files = set()
    for p in sorted(WIDGETS_DIR.iterdir()):
        if not p.is_file() or p.name.startswith(".") or not p.name.endswith(".bak"):
            continue
        active_bak_files.add(p.name)
        bak_items.append(build_bak_item(p, active_info, removed_files, in_removed=False))

    if REMOVED_DIR.is_dir():
        for p in sorted(REMOVED_DIR.iterdir()):
            if not p.is_file() or p.name.startswith(".") or not p.name.endswith(".bak"):
                continue
            if p.name in active_bak_files:
                continue
            removed_items.append(build_bak_item(p, active_info, removed_files, in_removed=True))

    all_items.sort(key=lambda x: x["mtime"], reverse=True)
    removed_items.sort(key=lambda x: x["mtime"], reverse=True)
    bak_items.sort(key=lambda x: x["mtime"], reverse=True)

    ext = external_sources.get_external_snapshot()
    update_map = {u["targetFile"]: u for u in ext.get("updates", [])}
    for it in all_items:
        u = update_map.get(it["file"])
        it["hasUpdate"] = u is not None
        it["remoteVersion"] = u.get("remoteVersion", "") if u else ""

    return {
        "ok": True,
        "items": all_items,
        "removed": removed_items,
        "bakItems": bak_items,
        "external": ext,
        "stats": {
            "totalAll": len(all_items),
            "totalMine": sum(1 for x in all_items if x["isMine"]),
            "created": sum(1 for x in all_items if x["isCreated"]),
            "edited": sum(1 for x in all_items if x["isEdited"]),
            "store": sum(1 for x in all_items if x["isStore"]),
            "default": sum(1 for x in all_items if x["isDefault"]),
            "backedUp": sum(1 for x in all_items if x["hasBak"]),
            "notBackedUp": sum(1 for x in all_items if not x["hasBak"]),
            "apps": sum(1 for x in all_items if x["owlType"] == "app"),
            "widgets": sum(1 for x in all_items if x["owlType"] == "widget"),
            "other": sum(1 for x in all_items if x["owlType"] not in ("app", "widget")),
            "errors": sum(1 for x in all_items if not x["compiles"]),
            "removed": len(removed_items),
            "removedMine": sum(1 for x in removed_items if x["trashGroup"] == "mine"),
            "removedStore": sum(1 for x in removed_items if x["trashGroup"] == "store"),
            "removedDefault": sum(1 for x in removed_items if x["trashGroup"] == "default"),
            "removedBak": sum(1 for x in removed_items if x["trashGroup"] == "bak"),
            "bakTotal": len(bak_items),
            "bakInstalled": sum(1 for x in bak_items if x["bakGroup"] == "installed"),
            "bakNotInstalled": sum(1 for x in bak_items if x["bakGroup"] == "not_installed"),
            "bakFork": sum(1 for x in bak_items if x["bakGroup"] == "fork"),
            "updates": len(ext.get("updates", [])),
            "extTotal": ext.get("catalogTotal", 0) + ext.get("linuxTotal", 0),
        },
    }


def cmd_edit(raw_name: str, from_removed: bool = False):
    name = safe_owl_name(raw_name) or (safe_bak_name(raw_name) if from_removed else None)
    if not name:
        return {"ok": False, "action": "edit", "error": "Invalid filename", "ts": time.time()}
    p = (REMOVED_DIR if from_removed else WIDGETS_DIR) / name
    if not p.is_file():
        p = WIDGETS_DIR / name
    if not p.is_file():
        return {"ok": False, "action": "edit", "error": f"{name} not found", "ts": time.time()}
    subprocess.Popen(
        ["omarchy-edit", str(p)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True, "action": "edit", "file": name, "ts": time.time()}


def cmd_pin_widget(raw_name: str):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "pin-widget", "error": "Invalid filename", "ts": time.time()}
    p = WIDGETS_DIR / name
    if not p.is_file():
        return {"ok": False, "action": "pin-widget", "error": f"{name} not found", "ts": time.time()}
    if not HOME_LAYOUT.is_file():
        return {"ok": False, "action": "pin-widget", "error": "layout.toml not found", "ts": time.time()}

    txt = HOME_LAYOUT.read_text(encoding="utf-8")
    if re.search(rf'widget\s*=\s*"{re.escape(name)}"', txt):
        return {"ok": True, "action": "pin-widget", "file": name, "already": True, "ts": time.time()}

    entry = f'  {{ widget = "{name}" }},'
    m = re.search(r"(tiles\s*=\s*\[)", txt)
    if m:
        new_txt = txt[: m.end()] + "\n" + entry + txt[m.end() :]
    else:
        new_txt = txt.rstrip() + f'\n\n[[page]]\ntiles = [\n{entry}\n]\n'

    HOME_LAYOUT.write_text(new_txt, encoding="utf-8")
    return {"ok": True, "action": "pin-widget", "file": name, "already": False, "ts": time.time()}


def cmd_unpin_widget(raw_name: str):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "unpin-widget", "error": "Invalid filename", "ts": time.time()}
    if not HOME_LAYOUT.is_file():
        return {"ok": False, "action": "unpin-widget", "error": "layout.toml not found", "ts": time.time()}
    txt = HOME_LAYOUT.read_text(encoding="utf-8")
    new_txt = re.sub(rf'^\s*\{{[^\n]*\bwidget\s*=\s*"{re.escape(name)}"[^\n]*\}},?\n?', "", txt, flags=re.MULTILINE)
    HOME_LAYOUT.write_text(new_txt, encoding="utf-8")
    return {"ok": True, "action": "unpin-widget", "file": name, "ts": time.time()}


def cmd_remove(raw_name: str):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "remove", "error": "Invalid filename", "ts": time.time()}
    if name in PROTECTED_FILES:
        return {"ok": False, "action": "remove", "error": f"{name} is protected", "ts": time.time()}
    src = WIDGETS_DIR / name
    if not src.is_file():
        return {"ok": False, "action": "remove", "error": f"{name} not found", "ts": time.time()}
    REMOVED_DIR.mkdir(parents=True, exist_ok=True)
    dst = REMOVED_DIR / name
    shutil.move(str(src), str(dst))
    return {"ok": True, "action": "remove", "file": name, "ts": time.time()}


def cmd_restore(raw_name: str):
    name = safe_owl_name(raw_name) or safe_bak_name(raw_name)
    if not name:
        return {"ok": False, "action": "restore", "error": "Invalid filename", "ts": time.time()}
    src = REMOVED_DIR / name
    if not src.is_file():
        return {"ok": False, "action": "restore", "error": f"{name} not in .removed", "ts": time.time()}
    dst = WIDGETS_DIR / name
    if dst.exists():
        return {"ok": False, "action": "restore", "error": f"{name} already exists in widgets/", "ts": time.time()}
    shutil.move(str(src), str(dst))
    return {"ok": True, "action": "restore", "file": name, "isBak": name.endswith(".bak"), "ts": time.time()}


def cmd_backup(raw_name: str):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "backup", "error": "Invalid filename", "ts": time.time()}
    src = WIDGETS_DIR / name
    if not src.is_file():
        return {"ok": False, "action": "backup", "error": f"{name} not found", "ts": time.time()}
    dst = WIDGETS_DIR / f"{name}.bak"
    had_bak = dst.is_file()
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    undo_copy = UNDO_DIR / dst.name
    if had_bak:
        undo_copy.write_bytes(dst.read_bytes())
    else:
        undo_copy.unlink(missing_ok=True)
    dst.write_bytes(src.read_bytes())
    return {"ok": True, "action": "backup", "file": name, "bak": dst.name, "hadBak": had_bak, "ts": time.time()}


def cmd_undo_backup(raw_name: str, had_bak: str = "0"):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "undo-backup", "error": "Invalid filename", "ts": time.time()}
    dst = WIDGETS_DIR / f"{name}.bak"
    undo_copy = UNDO_DIR / dst.name
    if had_bak == "1" and undo_copy.is_file():
        shutil.move(str(undo_copy), str(dst))
    elif had_bak != "1":
        dst.unlink(missing_ok=True)
    return {"ok": True, "action": "undo-backup", "file": name, "bak": dst.name, "ts": time.time()}


def _rewrite_owl_header_name(text: str, new_title: str, fallback_title: str) -> tuple[str, str, str]:
    hdr_re = re.compile(
        r'^(\s*(?:widget|app|face|panel|keybar|strip|wallpaper)\s+)"([^"]+)"(\s*\{)',
        re.MULTILINE,
    )
    m = hdr_re.search(text)
    current_title = m.group(2) if m else fallback_title
    clean_title = re.sub(r"[\r\n\"]+", " ", (new_title or "")).strip()
    final_title = clean_title or current_title
    if m and final_title != current_title:
        text = text[: m.start()] + f'{m.group(1)}"{final_title}"{m.group(3)}' + text[m.end() :]
    return text, final_title, current_title


def cmd_rename(raw_old_file: str, new_title: str = "", raw_new_file: str = ""):
    old_fn = safe_owl_name(raw_old_file)
    if not old_fn:
        return {"ok": False, "action": "rename", "error": "Invalid current filename", "ts": time.time()}
    src = WIDGETS_DIR / old_fn
    if not src.is_file():
        return {"ok": False, "action": "rename", "error": f"{old_fn} not found", "ts": time.time()}

    cand_file = (raw_new_file or "").strip() or old_fn
    if not cand_file.endswith(".owl"):
        cand_file = f"{cand_file}.owl"
    target_fn = safe_owl_name(cand_file)
    if not target_fn:
        return {"ok": False, "action": "rename", "error": "Filename may only contain letters, numbers, ., _, - and end with .owl", "ts": time.time()}

    if old_fn in PROTECTED_FILES and target_fn != old_fn:
        return {"ok": False, "action": "rename", "error": f"{old_fn} filename is protected (only display name can change)", "ts": time.time()}

    if target_fn != old_fn and (WIDGETS_DIR / target_fn).exists():
        return {"ok": False, "action": "rename", "error": f"{target_fn} already exists", "ts": time.time()}

    text, final_title, prev_title = _rewrite_owl_header_name(
        src.read_text(encoding="utf-8", errors="replace"),
        new_title,
        old_fn.removesuffix(".owl"),
    )

    dst = WIDGETS_DIR / target_fn
    if target_fn != old_fn:
        dst.write_text(text, encoding="utf-8")
        src.unlink(missing_ok=True)

        old_bak = WIDGETS_DIR / f"{old_fn}.bak"
        new_bak = WIDGETS_DIR / f"{target_fn}.bak"
        if old_bak.is_file() and not new_bak.exists():
            shutil.move(str(old_bak), str(new_bak))

        old_up = UPLOADS_DIR / old_fn
        new_up = UPLOADS_DIR / target_fn
        if old_up.is_dir() and not new_up.exists():
            shutil.move(str(old_up), str(new_up))

        for cfg in (HOME_LAYOUT, STYLE_TOML):
            if cfg.is_file():
                try:
                    c_txt = cfg.read_text(encoding="utf-8")
                    u_txt = c_txt.replace(f'"{old_fn}"', f'"{target_fn}"').replace(f'"owl:{old_fn}"', f'"owl:{target_fn}"')
                    if u_txt != c_txt:
                        cfg.write_text(u_txt, encoding="utf-8")
                except Exception:
                    pass

        for stale in (CHECK_DIR / f"{old_fn}.txt", ERRORS_DIR / f"{old_fn}.txt"):
            stale.unlink(missing_ok=True)
        for ic in ICONS_DIR.glob(f"{old_fn}.*"):
            ic.unlink(missing_ok=True)
    else:
        dst.write_text(text, encoding="utf-8")

    return {
        "ok": True,
        "action": "rename",
        "oldFile": old_fn,
        "file": target_fn,
        "oldName": prev_title,
        "name": final_title,
        "ts": time.time(),
    }


def cmd_rename_bak(raw_old_bak: str, new_title: str = "", raw_new_bak: str = ""):
    old_bak = safe_bak_name(raw_old_bak)
    if not old_bak:
        return {"ok": False, "action": "rename-bak", "error": "Invalid current .bak filename", "ts": time.time()}
    src = WIDGETS_DIR / old_bak
    if not src.is_file():
        return {"ok": False, "action": "rename-bak", "error": f"{old_bak} not found", "ts": time.time()}

    cand = (raw_new_bak or "").strip() or old_bak
    if cand.endswith(".bak"):
        pass
    elif cand.endswith(".owl"):
        cand = f"{cand}.bak"
    else:
        cand = f"{cand}.owl.bak"

    target_bak = safe_bak_name(cand)
    if not target_bak:
        return {"ok": False, "action": "rename-bak", "error": "Filename may only contain letters, numbers, ., _, - and end with .bak", "ts": time.time()}

    if target_bak != old_bak and (WIDGETS_DIR / target_bak).exists():
        return {"ok": False, "action": "rename-bak", "error": f"{target_bak} already exists", "ts": time.time()}

    text, final_title, prev_title = _rewrite_owl_header_name(
        src.read_text(encoding="utf-8", errors="replace"),
        new_title,
        old_bak[:-4].removesuffix(".owl"),
    )

    dst = WIDGETS_DIR / target_bak
    dst.write_text(text, encoding="utf-8")
    if target_bak != old_bak:
        src.unlink(missing_ok=True)
        for ic in ICONS_DIR.glob(f"{old_bak}.*"):
            ic.unlink(missing_ok=True)

    return {
        "ok": True,
        "action": "rename-bak",
        "oldFile": old_bak,
        "file": target_bak,
        "oldName": prev_title,
        "name": final_title,
        "ts": time.time(),
    }


def cmd_edit_bak(raw_bak: str):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "edit", "error": "Invalid .bak filename", "ts": time.time()}
    p = WIDGETS_DIR / bak_name
    if not p.is_file():
        return {"ok": False, "action": "edit", "error": f"{bak_name} not found", "ts": time.time()}
    subprocess.Popen(
        ["omarchy-edit", str(p)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True, "action": "edit", "file": bak_name, "ts": time.time()}


def cmd_install_bak(raw_bak: str, mode: str = "replace"):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "install-bak", "error": "Invalid .bak filename", "ts": time.time()}
    src = WIDGETS_DIR / bak_name
    if not src.is_file():
        return {"ok": False, "action": "install-bak", "error": f"{bak_name} not found", "ts": time.time()}

    raw_target = bak_name[:-4]
    base_target = raw_target if raw_target.endswith(".owl") else f"{raw_target}.owl"
    if not safe_owl_name(base_target):
        return {"ok": False, "action": "install-bak", "error": f"Invalid target filename: {base_target}", "ts": time.time()}

    raw_bytes = src.read_bytes()
    replaced_prev = ""

    if mode == "fork":
        stem = base_target.removesuffix(".owl")
        cand = WIDGETS_DIR / f"{stem}-bak.owl"
        idx = 2
        while cand.exists():
            cand = WIDGETS_DIR / f"{stem}-bak-{idx}.owl"
            idx += 1
        dst = cand
    else:
        dst = WIDGETS_DIR / base_target
        if dst.is_file() and sha256_bytes(dst.read_bytes()) != sha256_bytes(raw_bytes):
            pre_dir = WIDGETS_DIR / ".my-store" / "pre-restore"
            pre_dir.mkdir(parents=True, exist_ok=True)
            saved_p = pre_dir / f"{base_target}.{int(time.time())}"
            shutil.copy2(str(dst), str(saved_p))
            replaced_prev = saved_p.name

    dst.write_bytes(raw_bytes)
    return {
        "ok": True,
        "action": "install-bak",
        "bak": bak_name,
        "file": dst.name,
        "mode": mode,
        "savedPrevious": replaced_prev,
        "ts": time.time(),
    }


def cmd_undo_install_bak(raw_file: str, saved_prev: str = ""):
    fn = safe_owl_name(raw_file)
    if not fn:
        return {"ok": False, "action": "undo-install-bak", "error": "Invalid filename", "ts": time.time()}
    dst = WIDGETS_DIR / fn
    if saved_prev:
        pre_p = WIDGETS_DIR / ".my-store" / "pre-restore" / Path(saved_prev).name
        if pre_p.is_file():
            dst.write_bytes(pre_p.read_bytes())
            pre_p.unlink(missing_ok=True)
            return {"ok": True, "action": "undo-install-bak", "file": fn, "ts": time.time()}
    dst.unlink(missing_ok=True)
    return {"ok": True, "action": "undo-install-bak", "file": fn, "ts": time.time()}


def cmd_remove_bak(raw_bak: str):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "remove-bak", "error": "Invalid .bak filename", "ts": time.time()}
    p = WIDGETS_DIR / bak_name
    if not p.is_file():
        return {"ok": False, "action": "remove-bak", "error": f"{bak_name} not found", "ts": time.time()}
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(p), str(UNDO_DIR / bak_name))
    p.unlink()
    for ic in ICONS_DIR.glob(f"{bak_name}.*"):
        ic.unlink(missing_ok=True)
    return {"ok": True, "action": "remove-bak", "bak": bak_name, "ts": time.time()}


def cmd_trash_bak(raw_bak: str):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "trash-bak", "error": "Invalid .bak filename", "ts": time.time()}
    src = WIDGETS_DIR / bak_name
    if not src.is_file():
        return {"ok": False, "action": "trash-bak", "error": f"{bak_name} not found", "ts": time.time()}
    REMOVED_DIR.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(REMOVED_DIR / bak_name))
    return {"ok": True, "action": "trash-bak", "bak": bak_name, "ts": time.time()}


def cmd_delete_removed_bak(raw_bak: str):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "delete-removed-bak", "error": "Invalid .bak filename", "ts": time.time()}
    p = REMOVED_DIR / bak_name
    if not p.is_file():
        return {"ok": False, "action": "delete-removed-bak", "error": f"{bak_name} not found in Trash", "ts": time.time()}
    UNDO_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(p), str(UNDO_DIR / bak_name))
    p.unlink()
    for ic in ICONS_DIR.glob(f"{bak_name}.*"):
        ic.unlink(missing_ok=True)
    return {"ok": True, "action": "delete-removed-bak", "bak": bak_name, "ts": time.time()}


def cmd_undo_delete_bak(raw_bak: str, where: str = "widgets"):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "undo-delete-bak", "error": "Invalid .bak filename", "ts": time.time()}
    undo_p = UNDO_DIR / bak_name
    if not undo_p.is_file():
        return {"ok": False, "action": "undo-delete-bak", "error": "Backup undo copy not found", "ts": time.time()}
    dst_dir = REMOVED_DIR if where == "removed" else WIDGETS_DIR
    dst_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(undo_p), str(dst_dir / bak_name))
    return {"ok": True, "action": "undo-delete-bak", "bak": bak_name, "ts": time.time()}


def cmd_uninstall_bak(raw_bak: str):
    bak_name = safe_bak_name(raw_bak)
    if not bak_name:
        return {"ok": False, "action": "uninstall-bak", "error": "Invalid .bak filename", "ts": time.time()}
    src = WIDGETS_DIR / bak_name
    if not src.is_file():
        return {"ok": False, "action": "uninstall-bak", "error": f"{bak_name} not found", "ts": time.time()}

    bak_sha = sha256_bytes(src.read_bytes())
    raw_target = bak_name[:-4]
    base_target = raw_target if raw_target.endswith(".owl") else f"{raw_target}.owl"

    active_match = ""
    cand = WIDGETS_DIR / base_target
    if cand.is_file() and sha256_bytes(cand.read_bytes()) == bak_sha:
        active_match = base_target
    else:
        for p in sorted(WIDGETS_DIR.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p.name.endswith(".owl"):
                try:
                    if sha256_bytes(p.read_bytes()) == bak_sha:
                        active_match = p.name
                        break
                except Exception:
                    pass
        if not active_match and cand.is_file():
            active_match = base_target

    if not active_match:
        return {"ok": False, "action": "uninstall-bak", "error": "No installed .owl app/widget found for this .bak", "ts": time.time()}
    if active_match in PROTECTED_FILES:
        return {"ok": False, "action": "uninstall-bak", "error": f"{active_match} is protected and cannot be uninstalled", "ts": time.time()}

    REMOVED_DIR.mkdir(parents=True, exist_ok=True)
    shutil.move(str(WIDGETS_DIR / active_match), str(REMOVED_DIR / active_match))
    return {"ok": True, "action": "uninstall-bak", "bak": bak_name, "file": active_match, "ts": time.time()}


def cmd_share_link(raw_name: str):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "share-link", "error": "Invalid filename", "ts": time.time()}
    src = WIDGETS_DIR / name
    if not src.is_file():
        return {"ok": False, "action": "share-link", "error": f"{name} not found", "ts": time.time()}
    text = src.read_text(encoding="utf-8", errors="replace")
    cleaned = re.sub(r"^\s*(?:page|order)\s*:[^\n]*\n?", "", text, flags=re.MULTILINE)
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    raw = comp.compress(cleaned.encode("utf-8")) + comp.flush()
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    url = f"https://simonschubert.github.io/omarchy-widgets/w#owl1.{b64}"
    return {
        "ok": True,
        "action": "share-link",
        "file": name,
        "url": url,
        "encodedBytes": len(b64),
        "tooBig": len(b64) > 2900,
        "ts": time.time(),
    }


def read_uploaded_file_previews(filename: str) -> list[dict]:
    d = UPLOADS_DIR / filename
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.iterdir()):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            out.append({"name": p.name, "src": str(p)})
    return out


def cmd_pick_previews(raw_name: str):
    name = safe_owl_name(raw_name)
    if not name:
        return {"ok": False, "action": "pick-previews", "error": "Invalid filename", "ts": time.time()}
    stage = UPLOADS_DIR / ".tmp" / f"{int(time.time() * 1000)}"
    stage.mkdir(parents=True, exist_ok=True)
    target_dir = UPLOADS_DIR / name
    target_dir.mkdir(parents=True, exist_ok=True)
    added = 0
    skipped = 0
    try:
        proc = subprocess.run(["omalauncher", "pick", str(stage)], capture_output=True, text=True, timeout=28)
        for p in sorted(stage.iterdir()):
            if not p.is_file():
                continue
            if p.suffix.lower() not in IMAGE_EXTS:
                skipped += 1
                p.unlink(missing_ok=True)
                continue
            dst = target_dir / p.name
            if dst.exists():
                dst = target_dir / f"{int(time.time())}_{p.name}"
            shutil.move(str(p), str(dst))
            added += 1
        if proc.returncode not in (0, 1) and added == 0:
            err = (proc.stderr or "File picker failed").strip()
            return {"ok": False, "action": "pick-previews", "error": err[:160], "ts": time.time()}
        return {"ok": True, "action": "pick-previews", "file": name, "added": added, "skipped": skipped, "ts": time.time()}
    except subprocess.TimeoutExpired:
        return {"ok": False, "action": "pick-previews", "error": "File picker timed out (28s limit)", "ts": time.time()}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def cmd_remove_file_preview(raw_name: str, img_name: str):
    name = safe_owl_name(raw_name)
    clean_img = Path(img_name).name
    if not name or not clean_img or clean_img.startswith("."):
        return {"ok": False, "action": "remove-file-preview", "error": "Invalid image name", "ts": time.time()}
    p = UPLOADS_DIR / name / clean_img
    if p.is_file():
        p.unlink()
    return {"ok": True, "action": "remove-file-preview", "file": name, "img": clean_img, "ts": time.time()}


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "Missing command"}))
        return 2
    cmd = sys.argv[1]
    arg1 = sys.argv[2] if len(sys.argv) > 2 else ""
    arg2 = sys.argv[3] if len(sys.argv) > 3 else ""
    arg3 = sys.argv[4] if len(sys.argv) > 4 else ""
    arg4 = sys.argv[5] if len(sys.argv) > 5 else ""
    arg5 = sys.argv[6] if len(sys.argv) > 6 else ""
    arg6 = sys.argv[7] if len(sys.argv) > 7 else ""

    if cmd == "scan":
        res = cmd_scan()
    elif cmd == "edit":
        res = cmd_edit(arg1, from_removed=False)
    elif cmd == "edit-removed":
        res = cmd_edit(arg1, from_removed=True)
    elif cmd == "pin-widget":
        res = cmd_pin_widget(arg1)
    elif cmd == "unpin-widget":
        res = cmd_unpin_widget(arg1)
    elif cmd == "remove":
        res = cmd_remove(arg1)
    elif cmd == "restore":
        res = cmd_restore(arg1)
    elif cmd == "backup":
        res = cmd_backup(arg1)
    elif cmd == "undo-backup":
        res = cmd_undo_backup(arg1, arg2 or "0")
    elif cmd == "rename":
        res = cmd_rename(arg1, arg2, arg3)
    elif cmd == "rename-bak":
        res = cmd_rename_bak(arg1, arg2, arg3)
    elif cmd == "edit-bak":
        res = cmd_edit_bak(arg1)
    elif cmd == "install-bak":
        res = cmd_install_bak(arg1, arg2 or "replace")
    elif cmd == "undo-install-bak":
        res = cmd_undo_install_bak(arg1, arg2)
    elif cmd == "remove-bak":
        res = cmd_remove_bak(arg1)
    elif cmd == "trash-bak":
        res = cmd_trash_bak(arg1)
    elif cmd == "delete-removed-bak":
        res = cmd_delete_removed_bak(arg1)
    elif cmd == "undo-delete-bak":
        res = cmd_undo_delete_bak(arg1, arg2 or "widgets")
    elif cmd == "uninstall-bak":
        res = cmd_uninstall_bak(arg1)
    elif cmd == "share-link":
        res = cmd_share_link(arg1)
    elif cmd == "ext-sync":
        res = external_sources.cmd_ext_sync(arg1)
    elif cmd == "ext-search":
        res = external_sources.cmd_ext_search(arg1, arg2 or "all")
    elif cmd == "ext-inspect":
        res = external_sources.cmd_ext_inspect(arg1, arg2, arg3)
    elif cmd == "ext-install":
        inst_backends = (arg4 not in ("0", "false", "no")) if arg4 != "" else True
        res = external_sources.cmd_ext_install(arg1, arg2, arg3, inst_backends)
    elif cmd == "ext-undo-install":
        res = external_sources.cmd_ext_undo_install(arg1, arg2 == "1")
    elif cmd == "ext-add-source":
        res = external_sources.cmd_ext_add_source(arg1, arg2, arg3, arg4, arg5, arg6)
    elif cmd == "ext-update-source":
        res = external_sources.cmd_ext_update_source(arg1, arg2, arg3, arg4, arg5, arg6)
    elif cmd == "ext-toggle-source":
        res = external_sources.cmd_ext_toggle_source(arg1)
    elif cmd == "ext-remove-source":
        res = external_sources.cmd_ext_remove_source(arg1)
    elif cmd == "ext-restore-source":
        res = external_sources.cmd_ext_restore_source()
    elif cmd == "ext-publish":
        inc_prev = arg3 in ("1", "true", "yes")
        upd_readme = arg5 in ("1", "true", "yes")
        inc_backends = arg6 in ("1", "true", "yes")
        res = external_sources.cmd_ext_publish(arg1, arg2, inc_prev, arg4, upd_readme, inc_backends)
    elif cmd == "ext-launch":
        res = external_sources.cmd_ext_launch_desktop(arg1)
    elif cmd == "pick-previews":
        res = cmd_pick_previews(arg1)
    elif cmd == "remove-file-preview":
        res = cmd_remove_file_preview(arg1, arg2)
    else:
        res = {"ok": False, "error": f"Unknown command: {cmd}", "ts": time.time()}

    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
