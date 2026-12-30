from __future__ import annotations

import datetime as dt
import email.parser
import email.policy
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None


SOURCE_REPO = Path(os.environ.get("ORI_BLOG_SOURCE_DIR", "/srv/ori-blog-source"))
WEB_ROOT = Path(os.environ.get("ORI_BLOG_WEB_ROOT", "/var/www/ori2333-blog"))
TRASH_DIR = Path(os.environ.get("ORI_BLOG_TRASH_DIR", "/var/lib/ori-blog-admin/trash"))
HIDDEN_DIR = Path(os.environ.get("ORI_BLOG_HIDDEN_DIR", "/var/lib/ori-blog-admin/hidden"))
BACKUP_DIR = Path(os.environ.get("ORI_BLOG_BACKUP_DIR", "/var/lib/ori-blog-admin/config-backups"))
AUTO_BACKUP_DIR = Path(os.environ.get("ORI_BLOG_AUTO_BACKUP_DIR", "/var/lib/ori-blog-admin/backups"))
STATE_PATH = Path(os.environ.get("ORI_BLOG_STATE_PATH", "/var/lib/ori-blog-admin/studio-state.json"))

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))
MAX_MD_BYTES = 5 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
# SVG intentionally excluded to avoid stored XSS on same-origin image hosting
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif"}

SETTINGS_ALLOWLIST: dict[str, dict[str, str]] = {
    "_config.yml": {
        "label": "Hexo 主配置 (_config.yml)",
        "kind": "yaml",
        "desc": "站点标题、作者、语言、URL、日期与分页等核心配置。",
    },
    "_config.kratos-rebirth.yml": {
        "label": "主题配置 (_config.kratos-rebirth.yml)",
        "kind": "yaml",
        "desc": "头像、横幅、导航栏、侧边栏、页脚链接、评论开关等主题配置。",
    },
    "tools/hk_deploy/hk_deploy.config.json": {
        "label": "香港网关配置 (hk_deploy.config.json)",
        "kind": "json",
        "desc": "入口页三条线路（香港 / EdgeOne / GitHub Pages）与域名配置。",
    },
    "tools/hk_deploy/_config.hk.yml": {
        "label": "香港路径覆盖 (_config.hk.yml)",
        "kind": "yaml",
        "desc": "香港主站挂载路径 /blog/ 与 canonical 地址。",
    },
    "source/robots.txt": {
        "label": "爬虫规则 (source/robots.txt)",
        "kind": "text",
        "desc": "根目录与 /blog/ 下的 robots.txt 内容。",
    },
}

_JOB_LOCK = threading.Lock()
_JOB_STATE: dict[str, Any] = {
    "running": False,
    "kind": "",
    "started_at": "",
    "finished_at": "",
    "ok": None,
    "summary": "",
    "logs": [],
}


def posts_dir() -> Path:
    return SOURCE_REPO / "source" / "_posts"


def drafts_dir() -> Path:
    return SOURCE_REPO / "source" / "_drafts"


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _locate_post_path(raw_name: str) -> tuple[str, Path, str]:
    """Locate a post across posts, drafts, and private hidden storage. Returns (safe_name, path, state)."""
    name = safe_post_filename(raw_name)
    pub_path = posts_dir() / name
    if pub_path.exists() and pub_path.is_file():
        return name, pub_path, "published"
    draft_path = drafts_dir() / name
    if draft_path.exists() and draft_path.is_file():
        return name, draft_path, "draft"
    hidden_path = (HIDDEN_DIR / name).resolve()
    if hidden_path.parent == HIDDEN_DIR.resolve() and hidden_path.exists() and hidden_path.is_file():
        return name, hidden_path, "hidden"
    raise FileNotFoundError(f"文章不存在：{name}")


def images_dir() -> Path:
    return SOURCE_REPO / "source" / "images" / "posts"


def repo_ready() -> bool:
    return (SOURCE_REPO / ".git").exists() and posts_dir().exists()


def now_shanghai_str() -> str:
    return dt.datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")


def now_iso_str() -> str:
    return dt.datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S +08:00")


def load_studio_state() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {}
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_studio_state(**updates: Any) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(STATE_PATH.parent, 0o700)
    except OSError:
        pass
    state = load_studio_state()
    state.update(updates)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, STATE_PATH)


def append_job_log(line: str) -> None:
    text = line.rstrip("\r\n")
    if not text:
        return
    with _JOB_LOCK:
        logs = _JOB_STATE["logs"]
        logs.append(text)
        if len(logs) > 400:
            del logs[: len(logs) - 400]


def get_job_snapshot() -> dict[str, Any]:
    with _JOB_LOCK:
        return {
            "running": _JOB_STATE["running"],
            "kind": _JOB_STATE["kind"],
            "started_at": _JOB_STATE["started_at"],
            "finished_at": _JOB_STATE["finished_at"],
            "ok": _JOB_STATE["ok"],
            "summary": _JOB_STATE["summary"],
            "logs": list(_JOB_STATE["logs"]),
        }


def start_background_job(kind: str, fn) -> tuple[bool, str]:
    with _JOB_LOCK:
        if _JOB_STATE["running"]:
            return False, f"已有任务正在执行：{_JOB_STATE['kind']}，请等待完成。"
        _JOB_STATE["running"] = True
        _JOB_STATE["kind"] = kind
        _JOB_STATE["started_at"] = now_shanghai_str()
        _JOB_STATE["finished_at"] = ""
        _JOB_STATE["ok"] = None
        _JOB_STATE["summary"] = "正在执行..."
        _JOB_STATE["logs"] = [f"[{now_shanghai_str()}] 开始任务：{kind}"]

    def runner() -> None:
        ok = False
        summary = ""
        try:
            summary = fn()
            ok = True
        except Exception as exc:
            summary = f"失败：{exc}"
            append_job_log(summary)
        finally:
            with _JOB_LOCK:
                _JOB_STATE["running"] = False
                _JOB_STATE["finished_at"] = now_shanghai_str()
                _JOB_STATE["ok"] = ok
                _JOB_STATE["summary"] = summary
                _JOB_STATE["logs"].append(f"[{now_shanghai_str()}] {'完成' if ok else '中止'}：{summary}")

    thread = threading.Thread(target=runner, name=f"ori-job-{kind}", daemon=True)
    thread.start()
    return True, "任务已启动"


def safe_post_filename(raw_name: str) -> str:
    name = Path(str(raw_name or "").replace("\\", "/")).name.strip()
    if not name:
        raise ValueError("文件名不能为空。")
    if not name.lower().endswith(".md"):
        name += ".md"
    if any(ch in name for ch in ("\x00", "/", "\\")) or name in {".", "..", ".md"}:
        raise ValueError("非法文件名。")
    # Remove Windows/Unix unsafe characters while preserving Chinese, +, -, _, spaces, parentheses
    name = re.sub(r'[:*?"<>|]+', "-", name)
    name = name.strip(" .")
    if not name.lower().endswith(".md"):
        name += ".md"
    target = (posts_dir() / name).resolve()
    root = posts_dir().resolve()
    if target.parent != root:
        raise ValueError("非法路径。")
    return name


def sanitize_image_filename(raw_name: str) -> str:
    base = Path(str(raw_name or "").replace("\\", "/")).name.strip()
    suffix = Path(base).suffix.lower()
    if suffix not in ALLOWED_IMAGE_EXTS:
        raise ValueError(f"不支持的图片格式：{suffix or '(无后缀)'}")
    stem = Path(base).stem
    stem = re.sub(r"[^\w\-\u4e00-\u9fff]+", "-", stem).strip("-_") or "image"
    stamp = dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{stem[:48]}{suffix}"


def split_front_matter(text: str) -> tuple[dict[str, Any], str, bool]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.startswith("\ufeff"):
        normalized = normalized[1:]
    match = re.match(r"^---\n([\s\S]*?)\n---(?:\n([\s\S]*))?$", normalized)
    if not match:
        return {}, normalized, False
    fm_raw = match.group(1)
    body = match.group(2) if match.group(2) is not None else ""
    meta: dict[str, Any] = {}
    if yaml is not None:
        loaded = yaml.safe_load(fm_raw)
        if isinstance(loaded, dict):
            meta = loaded
    else:
        for line in fm_raw.splitlines():
            if ":" in line and not line.startswith(" "):
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"').strip("'")
    return meta, body, True


def normalize_list_field(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in re.split(r"[,，\n]+", value) if item.strip()]
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def format_date_field(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(SHANGHAI_TZ)
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dt.date):
        return value.strftime("%Y-%m-%d 00:00:00")
    return str(value).strip()


def serialize_post(meta: dict[str, Any], body: str, extra: dict[str, Any] | None = None) -> str:
    fm: dict[str, Any] = {}
    if extra:
        fm.update(extra)
    fm["title"] = str(meta.get("title") or "").strip() or "未命名文章"
    fm["date"] = format_date_field(meta.get("date")) or now_shanghai_str()
    updated = format_date_field(meta.get("updated"))
    if updated:
        fm["updated"] = updated
    else:
        fm.pop("updated", None)
    tags = normalize_list_field(meta.get("tags"))
    categories = normalize_list_field(meta.get("categories"))
    fm["tags"] = tags
    fm["categories"] = categories
    fm["draft"] = bool(meta.get("draft", False))
    cover = str(meta.get("cover") or "").strip()
    if cover:
        fm["cover"] = cover
    else:
        fm.pop("cover", None)

    ordered: dict[str, Any] = {}
    for key in ("title", "date", "updated", "tags", "categories", "draft", "cover"):
        if key in fm:
            ordered[key] = fm[key]
    for key, val in fm.items():
        if key not in ordered:
            ordered[key] = val

    if yaml is not None:
        fm_text = yaml.safe_dump(
            ordered,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
            width=4096,
        ).strip()
    else:
        lines = []
        for k, v in ordered.items():
            if isinstance(v, list):
                lines.append(f"{k}:")
                for item in v:
                    lines.append(f"  - {item}")
            elif isinstance(v, bool):
                lines.append(f"{k}: {'true' if v else 'false'}")
            else:
                lines.append(f"{k}: {json.dumps(str(v), ensure_ascii=False)}")
        fm_text = "\n".join(lines)

    body_clean = str(body or "").replace("\r\n", "\n").replace("\r", "\n")
    if body_clean and not body_clean.endswith("\n"):
        body_clean += "\n"
    return f"---\n{fm_text}\n---\n{body_clean}"


def extract_known_meta(raw_meta: dict[str, Any], filename: str) -> tuple[dict[str, Any], dict[str, Any]]:
    known_keys = {"title", "date", "updated", "tags", "categories", "draft", "cover"}
    extra = {k: v for k, v in raw_meta.items() if k not in known_keys}
    # Convert non-JSON-serializable date/datetime values inside extra
    for k, v in list(extra.items()):
        if isinstance(v, (dt.datetime, dt.date)):
            extra[k] = format_date_field(v)
    stem = Path(filename).stem
    fallback_title = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", stem).strip() or stem
    meta = {
        "title": str(raw_meta.get("title") or fallback_title).strip(),
        "date": format_date_field(raw_meta.get("date")),
        "updated": format_date_field(raw_meta.get("updated")),
        "tags": normalize_list_field(raw_meta.get("tags")),
        "categories": normalize_list_field(raw_meta.get("categories")),
        "draft": bool(raw_meta.get("draft", False)),
        "cover": str(raw_meta.get("cover") or "").strip(),
    }
    return meta, extra


def _date_sort_timestamp(date_str: str, fallback_mtime: int) -> float:
    raw = str(date_str or "").strip()
    if raw:
        norm = raw.replace("T", " ").replace("Z", "")
        norm = re.sub(r"[./]", "-", norm)
        norm = re.sub(r"\s*[+-]\d{2}:?\d{2}$", "", norm).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                parsed = dt.datetime.strptime(norm, fmt).replace(tzinfo=SHANGHAI_TZ)
                return parsed.timestamp()
            except ValueError:
                continue
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:\s+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?", norm)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            hh, mm, ss = int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0)
            try:
                return dt.datetime(y, mo, d, hh, mm, ss, tzinfo=SHANGHAI_TZ).timestamp()
            except ValueError:
                pass
    return float(fallback_mtime)


def list_posts() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for folder, location in ((posts_dir(), "published"), (drafts_dir(), "draft"), (HIDDEN_DIR, "hidden")):
        if not folder.exists():
            continue
        for path in folder.glob("*.md"):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            raw_meta, body, has_fm = split_front_matter(text)
            meta, _ = extract_known_meta(raw_meta, path.name)
            is_draft = location == "draft"
            is_hidden = location == "hidden"
            stat = path.stat()
            sort_ts = _date_sort_timestamp(meta["date"], int(stat.st_mtime))
            items.append(
                {
                    "filename": path.name,
                    "title": meta["title"],
                    "date": meta["date"],
                    "updated": meta["updated"],
                    "tags": meta["tags"],
                    "categories": meta["categories"],
                    "draft": is_draft,
                    "hidden": is_hidden,
                    "location": location,
                    "in_drafts": is_draft,
                    "cover": meta["cover"],
                    "has_front_matter": has_fm,
                    "size": stat.st_size,
                    "words": len(body.strip()),
                    "mtime": int(stat.st_mtime),
                    "sort_ts": sort_ts,
                }
            )
    items.sort(key=lambda item: (float(item["sort_ts"]), int(item["mtime"])), reverse=True)
    return items


def read_post(raw_name: str) -> dict[str, Any]:
    name, path, location = _locate_post_path(raw_name)
    raw_text = path.read_text(encoding="utf-8-sig", errors="replace")
    raw_meta, body, has_fm = split_front_matter(raw_text)
    meta, extra = extract_known_meta(raw_meta, name)
    if location == "draft":
        meta["draft"] = True
    return {
        "filename": name,
        "meta": meta,
        "extra": extra,
        "body": body,
        "raw": raw_text,
        "has_front_matter": has_fm,
        "in_drafts": location == "draft",
        "hidden": location == "hidden",
        "location": location,
    }


def save_post(payload: dict[str, Any]) -> dict[str, Any]:
    raw_filename = str(payload.get("filename") or "").strip()
    old_filename = str(payload.get("old_filename") or "").strip()
    meta_in = payload.get("meta") or {}
    if not isinstance(meta_in, dict):
        raise ValueError("meta 格式不正确。")
    extra_in = payload.get("extra") if isinstance(payload.get("extra"), dict) else {}
    title = str(meta_in.get("title") or "").strip()
    if not title:
        raise ValueError("文章标题不能为空。")
    date_str = format_date_field(meta_in.get("date")) or now_shanghai_str()
    meta_in = dict(meta_in)
    meta_in["date"] = date_str
    is_draft = bool(meta_in.get("draft", False))
    is_new = bool(payload.get("is_new", False))

    if not raw_filename:
        date_prefix = date_str[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", date_str) else dt.datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")
        slug = re.sub(r'[\\/:*?"<>|\s]+', "-", title).strip("-.")
        raw_filename = f"{date_prefix}-{slug or 'post'}.md"
    filename = safe_post_filename(raw_filename)

    # Preserve hidden state if saving an existing hidden post without explicitly restoring it
    keep_hidden = bool(payload.get("hidden", False))
    if not is_new and "hidden" not in payload:
        for probe in (old_filename, filename):
            if not probe:
                continue
            try:
                _n, _p, loc = _locate_post_path(probe)
                if loc == "hidden":
                    keep_hidden = True
                    break
            except FileNotFoundError:
                pass

    if keep_hidden:
        _ensure_private_dir(HIDDEN_DIR)
        dest_dir = HIDDEN_DIR
    elif is_draft:
        dest_dir = drafts_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)
    else:
        dest_dir = posts_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / filename

    all_folders = (posts_dir(), drafts_dir(), HIDDEN_DIR)
    if is_new and not payload.get("overwrite", False):
        if any((f / filename).exists() for f in all_folders):
            raise FileExistsError(f"已存在同名文件：{filename}")

    body = str(payload.get("body") or "")
    content = serialize_post(meta_in, body, extra=extra_in)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(content, encoding="utf-8")
    if keep_hidden:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, target)

    # Remove stale counterparts if state changed on the same filename
    if not is_new:
        for folder in all_folders:
            other = folder / filename
            if other.exists() and other.resolve() != target.resolve():
                other.unlink(missing_ok=True)

    if old_filename:
        old_safe = safe_post_filename(old_filename)
        if old_safe != filename:
            for folder in all_folders:
                old_path = folder / old_safe
                if old_path.exists():
                    _ensure_private_dir(TRASH_DIR)
                    shutil.move(str(old_path), str(TRASH_DIR / f"{dt.datetime.now(SHANGHAI_TZ).strftime('%Y%m%d-%H%M%S')}-rename-{old_safe}"))

    return read_post(filename)


def set_post_draft(raw_name: str, draft: bool) -> dict[str, Any]:
    name, src_path, _location = _locate_post_path(raw_name)
    raw_text = src_path.read_text(encoding="utf-8-sig", errors="replace")
    raw_meta, body, _has_fm = split_front_matter(raw_text)
    meta, extra = extract_known_meta(raw_meta, name)
    meta["draft"] = bool(draft)
    dest_dir = drafts_dir() if draft else posts_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / name
    content = serialize_post(meta, body, extra=extra)
    tmp = dest_path.with_suffix(".md.tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, dest_path)
    if src_path.resolve() != dest_path.resolve() and src_path.exists():
        src_path.unlink(missing_ok=True)
    return read_post(name)


def set_post_hidden(raw_name: str, hidden: bool) -> dict[str, Any]:
    name, src_path, _location = _locate_post_path(raw_name)
    if hidden:
        _ensure_private_dir(HIDDEN_DIR)
        dest_path = (HIDDEN_DIR / name).resolve()
        if dest_path.parent != HIDDEN_DIR.resolve():
            raise ValueError("非法路径。")
        data = src_path.read_bytes()
        tmp = dest_path.with_suffix(".md.tmp")
        tmp.write_bytes(data)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, dest_path)
        if src_path.resolve() != dest_path.resolve() and src_path.exists():
            src_path.unlink(missing_ok=True)
    else:
        raw_text = src_path.read_text(encoding="utf-8-sig", errors="replace")
        raw_meta, body, _has_fm = split_front_matter(raw_text)
        meta, extra = extract_known_meta(raw_meta, name)
        meta["draft"] = False
        posts_dir().mkdir(parents=True, exist_ok=True)
        dest_path = posts_dir() / name
        tmp = dest_path.with_suffix(".md.tmp")
        tmp.write_text(serialize_post(meta, body, extra=extra), encoding="utf-8")
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, dest_path)
        if src_path.resolve() != dest_path.resolve() and src_path.exists():
            src_path.unlink(missing_ok=True)
    return read_post(name)


def delete_post(raw_name: str) -> dict[str, Any]:
    name, path, _location = _locate_post_path(raw_name)
    _ensure_private_dir(TRASH_DIR)
    stamp = dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d-%H%M%S")
    dest = TRASH_DIR / f"{stamp}-{name}"
    shutil.move(str(path), str(dest))
    return {"deleted": name, "trash": str(dest)}


def _safe_trash_file(raw_name: str) -> Path:
    name = Path(str(raw_name or "").replace("\\", "/")).name.strip()
    if not name or any(ch in name for ch in ("\x00", "/", "\\")) or name in {".", ".."}:
        raise ValueError("非法回收站文件名。")
    target = (TRASH_DIR / name).resolve()
    root = TRASH_DIR.resolve()
    if target.parent != root or not target.exists() or not target.is_file():
        raise FileNotFoundError(f"回收站文件不存在：{name}")
    return target


def list_trash() -> list[dict[str, Any]]:
    if not TRASH_DIR.exists():
        return []
    items = []
    for path in sorted(TRASH_DIR.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        stat = path.stat()
        orig = re.sub(r"^\d{8}-\d{6}-(?:rename-)?", "", path.name)
        items.append({
            "trash_name": path.name,
            "original_name": orig,
            "size": stat.st_size,
            "deleted_at": dt.datetime.fromtimestamp(stat.st_mtime, tz=SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
        })
    return items


def restore_trash(raw_name: str, overwrite: bool = False) -> dict[str, Any]:
    src = _safe_trash_file(raw_name)
    orig = safe_post_filename(re.sub(r"^\d{8}-\d{6}-(?:rename-)?", "", src.name))
    posts_dir().mkdir(parents=True, exist_ok=True)
    dest = posts_dir() / orig
    if dest.exists() and not overwrite:
        raise FileExistsError(f"文章目录已存在同名文件：{orig}")
    shutil.move(str(src), str(dest))
    return {"restored": orig}


def delete_trash(raw_name: str = "", clear_all: bool = False) -> dict[str, Any]:
    if clear_all:
        count = 0
        if TRASH_DIR.exists():
            for p in TRASH_DIR.glob("*.md"):
                if p.is_file():
                    p.unlink(missing_ok=True)
                    count += 1
        return {"deleted_count": count}
    target = _safe_trash_file(raw_name)
    target.unlink()
    return {"deleted": target.name}


def post_git_history(raw_name: str) -> list[dict[str, str]]:
    if not repo_ready():
        return []
    name = safe_post_filename(raw_name)
    rel = f"source/_posts/{name}"
    proc = run_cmd(
        ["git", "log", "-n", "15", "--pretty=format:%h\t%ci\t%an\t%s", "--", rel],
        check=False,
    )
    items = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 3)
        if len(parts) < 4:
            continue
        items.append({
            "hash": parts[0],
            "date": parts[1][:19],
            "author": parts[2],
            "subject": parts[3],
        })
    return items


def create_backup_archive_bytes(db_path: Path) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        tar_path = tmp_dir / "ori-blog-backup.tar.gz"
        with tarfile.open(tar_path, "w:gz") as tf:
            if db_path.exists():
                db_snap = tmp_dir / "admin.sqlite3"
                src = sqlite3.connect(str(db_path))
                dst = sqlite3.connect(str(db_snap))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                tf.add(db_snap, arcname="admin.sqlite3")
            if STATE_PATH.exists():
                tf.add(STATE_PATH, arcname="studio-state.json")
            if HIDDEN_DIR.exists():
                for hp in HIDDEN_DIR.glob("*.md"):
                    if hp.is_file():
                        tf.add(hp, arcname=f"hidden/{hp.name}")
            for rel in ("_config.yml", "_config.kratos-rebirth.yml", "tools/hk_deploy/hk_deploy.config.json", "tools/hk_deploy/_config.hk.yml", "source/robots.txt"):
                fp = SOURCE_REPO / rel
                if fp.exists():
                    tf.add(fp, arcname=f"config/{rel}")
        return tar_path.read_bytes()


def save_uploaded_md(filename: str, content_bytes: bytes, overwrite: bool = False) -> dict[str, Any]:
    if len(content_bytes) > MAX_MD_BYTES:
        raise ValueError("Markdown 文件超过 5 MB 限制。")
    name = safe_post_filename(filename)
    posts_dir().mkdir(parents=True, exist_ok=True)
    target = posts_dir() / name
    if target.exists() and not overwrite:
        raise FileExistsError(f"已存在同名文件：{name}")
    text = content_bytes.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    raw_meta, body, has_fm = split_front_matter(text)
    if has_fm and raw_meta.get("title") and raw_meta.get("date"):
        # Preserve original front matter while normalizing line endings
        if not text.endswith("\n"):
            text += "\n"
        out = text
    else:
        meta, extra = extract_known_meta(raw_meta, name)
        if not meta["date"]:
            # Infer date from filename prefix if present
            m = re.match(r"^(\d{4}-\d{2}-\d{2})", name)
            meta["date"] = f"{m.group(1)} 00:00:00" if m else now_shanghai_str()
        out = serialize_post(meta, body, extra=extra)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(out, encoding="utf-8")
    os.replace(tmp, target)
    return read_post(name)


def _validate_image_magic(ext: str, data: bytes) -> None:
    if len(data) < 12:
        raise ValueError("图片文件内容异常或过小。")
    if ext == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("PNG 文件头校验失败。")
    if ext in {".jpg", ".jpeg"} and not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("JPEG 文件头校验失败。")
    if ext == ".gif" and not (data.startswith(b"GIF87a") or data.startswith(b"GIF89a")):
        raise ValueError("GIF 文件头校验失败。")
    if ext == ".webp" and not (data.startswith(b"RIFF") and data[8:12] == b"WEBP"):
        raise ValueError("WEBP 文件头校验失败。")
    if ext == ".avif" and data[4:8] != b"ftyp":
        raise ValueError("AVIF 文件头校验失败。")


def save_uploaded_image(filename: str, content_bytes: bytes) -> dict[str, Any]:
    if len(content_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("图片超过 10 MB 限制。")
    safe_name = sanitize_image_filename(filename)
    _validate_image_magic(Path(safe_name).suffix.lower(), content_bytes)
    images_dir().mkdir(parents=True, exist_ok=True)
    target = (images_dir() / safe_name).resolve()
    if target.parent != images_dir().resolve():
        raise ValueError("非法图片路径。")
    target.write_bytes(content_bytes)
    url = f"/images/posts/{safe_name}"
    return {
        "filename": safe_name,
        "url": url,
        "markdown": f"![{Path(filename).stem}]({url})",
        "size": len(content_bytes),
    }


def get_auto_backup_summary() -> dict[str, Any]:
    if not AUTO_BACKUP_DIR.exists():
        return {"count": 0, "latest_at": "-", "latest_kb": 0.0}
    files = sorted(AUTO_BACKUP_DIR.glob("ori-blog-backup-*.tar.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return {"count": 0, "latest_at": "-", "latest_kb": 0.0}
    st = files[0].stat()
    return {
        "count": len(files),
        "latest_at": dt.datetime.fromtimestamp(st.st_mtime, tz=SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
        "latest_kb": round(st.st_size / 1024, 1),
    }


def list_settings() -> list[dict[str, Any]]:
    result = []
    for rel, info in SETTINGS_ALLOWLIST.items():
        path = SOURCE_REPO / rel
        content = path.read_text(encoding="utf-8-sig", errors="replace") if path.exists() else ""
        result.append(
            {
                "key": rel,
                "label": info["label"],
                "kind": info["kind"],
                "desc": info["desc"],
                "exists": path.exists(),
                "content": content,
            }
        )
    return result


def save_setting(key: str, content: str) -> dict[str, Any]:
    if key not in SETTINGS_ALLOWLIST:
        raise ValueError(f"不允许修改的文件：{key}")
    kind = SETTINGS_ALLOWLIST[key]["kind"]
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if normalized and not normalized.endswith("\n"):
        normalized += "\n"
    if kind == "json":
        parsed = json.loads(normalized)
        if not isinstance(parsed, dict):
            raise ValueError("JSON 顶层必须是对象。")
    elif kind == "yaml":
        if yaml is None:
            raise RuntimeError("服务器缺少 PyYAML，无法校验 YAML。")
        parsed = yaml.safe_load(normalized)
        if parsed is not None and not isinstance(parsed, dict):
            raise ValueError("YAML 顶层必须是映射对象。")
    target = SOURCE_REPO / key
    if target.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d-%H%M%S")
        backup_name = f"{stamp}-{key.replace('/', '__')}"
        shutil.copy2(target, BACKUP_DIR / backup_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(normalized, encoding="utf-8")
    os.replace(tmp, target)
    return {"key": key, "saved_at": now_shanghai_str(), "bytes": len(normalized.encode("utf-8"))}


def parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], list[dict[str, Any]]]:
    if "multipart/form-data" not in content_type.lower():
        raise ValueError("需要 multipart/form-data 请求。")
    raw = b"Content-Type: " + content_type.encode("latin-1", errors="ignore") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw)
    fields: dict[str, str] = {}
    files: list[dict[str, Any]] = []
    for part in msg.iter_parts():
        disp = part.get_content_disposition()
        if disp != "form-data":
            continue
        name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            files.append({"field": name, "filename": filename, "data": payload, "content_type": part.get_content_type()})
        else:
            fields[name] = payload.decode("utf-8", errors="replace")
    return fields, files


def run_cmd(cmd: list[str], cwd: Path = SOURCE_REPO, env: dict[str, str] | None = None, check: bool = True, log_fn=None) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    merged_env["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        merged_env.update(env)
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=merged_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output_lines: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        output_lines.append(line)
        if log_fn:
            log_fn(line)
    returncode = proc.wait()
    full = "".join(output_lines)
    if check and returncode != 0:
        raise RuntimeError(f"命令执行失败 ({returncode}): {' '.join(cmd)}\n{full[-1200:]}")
    return subprocess.CompletedProcess(cmd, returncode, full, "")


def git_status_info() -> dict[str, Any]:
    if not repo_ready():
        return {
            "ready": False,
            "error": f"源码仓库未初始化：{SOURCE_REPO}",
            "job": get_job_snapshot(),
            "state": load_studio_state(),
        }
    branch = run_cmd(["git", "branch", "--show-current"], check=False).stdout.strip()
    short_status = run_cmd(["git", "status", "--short"], check=False).stdout.strip()
    changed_files = [line for line in short_status.splitlines() if line.strip()]
    head = run_cmd(["git", "log", "-1", "--pretty=format:%h|%s|%ci"], check=False).stdout.strip()
    head_parts = head.split("|", 2) if head else ["", "", ""]
    ab = run_cmd(["git", "rev-list", "--left-right", "--count", "origin/source...HEAD"], check=False)
    behind, ahead = 0, 0
    if ab.returncode == 0 and len(ab.stdout.strip().split()) == 2:
        behind_s, ahead_s = ab.stdout.strip().split()
        behind, ahead = int(behind_s), int(ahead_s)
    return {
        "ready": True,
        "repo": str(SOURCE_REPO),
        "web_root": str(WEB_ROOT),
        "branch": branch,
        "dirty_count": len(changed_files),
        "changed_files": changed_files[:80],
        "ahead": ahead,
        "behind": behind,
        "unsynced_total": len(changed_files) + ahead,
        "head_hash": head_parts[0],
        "head_subject": head_parts[1] if len(head_parts) > 1 else "",
        "head_date": head_parts[2] if len(head_parts) > 2 else "",
        "post_count": len(list(posts_dir().glob("*.md"))) if posts_dir().exists() else 0,
        "draft_count": len(list(drafts_dir().glob("*.md"))) if drafts_dir().exists() else 0,
        "hidden_count": len(list(HIDDEN_DIR.glob("*.md"))) if HIDDEN_DIR.exists() else 0,
        "state": load_studio_state(),
        "job": get_job_snapshot(),
    }


def _load_deploy_hk_module():
    path = SOURCE_REPO / "tools" / "hk_deploy" / "deploy_hk.py"
    spec = importlib.util.spec_from_file_location("ori_deploy_hk_runtime", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载部署脚本：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def execute_publish_main() -> str:
    if not repo_ready():
        raise RuntimeError(f"源码仓库不存在：{SOURCE_REPO}")
    t0 = time.time()
    hexo_bin = SOURCE_REPO / "node_modules" / ".bin" / "hexo"
    if not hexo_bin.exists():
        raise RuntimeError("未找到 node_modules/.bin/hexo，请先在服务器源码仓运行 npm ci。")

    env = {"TZ": "Asia/Shanghai", "NODE_ENV": "production"}
    append_job_log("1/4 清理旧构建产物...")
    run_cmd([str(hexo_bin), "clean"], env=env, log_fn=append_job_log)

    append_job_log("2/4 生成香港主站静态文件（TZ=Asia/Shanghai）...")
    run_cmd(
        [str(hexo_bin), "--config", "_config.yml,tools/hk_deploy/_config.hk.yml", "generate"],
        env=env,
        log_fn=append_job_log,
    )

    append_job_log("3/4 生成网关页、短链映射 share-map.json 与 robots.txt...")
    deploy_hk = _load_deploy_hk_module()
    cfg = json.loads((SOURCE_REPO / "tools" / "hk_deploy" / "hk_deploy.config.json").read_text(encoding="utf-8-sig"))
    public_dir = SOURCE_REPO / "public"
    blog_path = str(cfg.get("hkBlogPath", "/blog/"))
    deploy_hk.rewrite_hk_asset_paths(public_dir, blog_path)
    deploy_hk.write_share_map(public_dir, blog_path)
    deploy_hk.write_gateway_page(cfg, public_dir)
    deploy_hk.write_root_verification_files(cfg, public_dir)
    deploy_hk.write_robots_txt(public_dir)

    append_job_log("4/4 原子替换主站目录 /var/www/ori2333-blog ...")
    next_dir = WEB_ROOT.parent / (WEB_ROOT.name + ".studio-next")
    bak_dir = WEB_ROOT.parent / (WEB_ROOT.name + ".studio-bak")
    if next_dir.exists():
        shutil.rmtree(next_dir)
    if bak_dir.exists():
        shutil.rmtree(bak_dir)
    shutil.copytree(public_dir, next_dir)
    # Ensure nginx can read every file/directory
    for root, dirs, files in os.walk(next_dir):
        os.chmod(root, 0o755)
        for fname in files:
            os.chmod(Path(root) / fname, 0o644)
    if WEB_ROOT.exists():
        os.rename(WEB_ROOT, bak_dir)
    try:
        os.rename(next_dir, WEB_ROOT)
    except Exception:
        if bak_dir.exists() and not WEB_ROOT.exists():
            os.rename(bak_dir, WEB_ROOT)
        raise
    if bak_dir.exists():
        shutil.rmtree(bak_dir)

    post_count = len(list((WEB_ROOT / "blog" / "s").glob("*/index.html"))) if (WEB_ROOT / "blog" / "s").exists() else 0
    elapsed = round(time.time() - t0, 1)
    summary = f"主站发布成功（耗时 {elapsed}s，线上文章 {post_count} 篇）"
    save_studio_state(
        last_publish={
            "at": now_shanghai_str(),
            "ok": True,
            "elapsed": elapsed,
            "post_count": post_count,
            "summary": summary,
        }
    )
    return summary


def execute_sync_github(commit_message: str = "") -> str:
    if not repo_ready():
        raise RuntimeError(f"源码仓库不存在：{SOURCE_REPO}")
    t0 = time.time()
    message = (commit_message or "").strip() or f"chore: sync from studio ({now_shanghai_str()})"
    if "[skip-hk]" not in message:
        message = f"{message} [skip-hk]"

    append_job_log("1/4 检查工作区变更...")
    run_cmd(["git", "add", "-A"], log_fn=append_job_log)
    # Never commit generated build artifacts or sensitive runtime files
    run_cmd(
        ["git", "reset", "--", "public", "db.json", ".deploy_git", ".env", "*.sqlite3", "*.sqlite3-wal", "*.sqlite3-shm", "*.pem", "*.key", "*.tar.gz", "*.bak"],
        check=False,
        log_fn=append_job_log,
    )
    diff_check = run_cmd(["git", "diff", "--cached", "--quiet"], check=False)
    committed = False
    if diff_check.returncode != 0:
        append_job_log(f"2/4 提交变更：{message}")
        run_cmd(["git", "commit", "-m", message], log_fn=append_job_log)
        committed = True
    else:
        append_job_log("2/4 工作区无新变更，检查是否有未推送提交...")

    append_job_log("3/4 拉取 GitHub 远端状态 (origin/source)...")
    run_cmd(["git", "fetch", "origin", "source"], log_fn=append_job_log)
    ab = run_cmd(["git", "rev-list", "--left-right", "--count", "origin/source...HEAD"], check=True).stdout.strip()
    behind, ahead = (int(x) for x in ab.split())
    if behind > 0:
        append_job_log(f"远端有 {behind} 个新提交，尝试 rebase...")
        rebase = run_cmd(["git", "rebase", "origin/source"], check=False, log_fn=append_job_log)
        if rebase.returncode != 0:
            run_cmd(["git", "rebase", "--abort"], check=False, log_fn=append_job_log)
            raise RuntimeError("与 GitHub 远端存在冲突，已自动中止 rebase。请先检查冲突后再同步。")
        ab = run_cmd(["git", "rev-list", "--left-right", "--count", "origin/source...HEAD"], check=True).stdout.strip()
        behind, ahead = (int(x) for x in ab.split())

    if ahead == 0:
        summary = "GitHub 已是最新，无需推送。"
        save_studio_state(
            last_sync={
                "at": now_shanghai_str(),
                "ok": True,
                "elapsed": round(time.time() - t0, 1),
                "summary": summary,
            }
        )
        return summary

    append_job_log(f"4/4 推送 {ahead} 个提交到 GitHub (origin/source)...")
    run_cmd(["git", "push", "origin", "source"], log_fn=append_job_log)
    head_hash = run_cmd(["git", "rev-parse", "--short", "HEAD"], check=False).stdout.strip()
    elapsed = round(time.time() - t0, 1)
    summary = f"已同步到 GitHub（{head_hash}，耗时 {elapsed}s）。GitHub Pages 与 EdgeOne 将由 Actions 自动更新。"
    if not committed:
        summary = f"已补推本地提交到 GitHub（{head_hash}，耗时 {elapsed}s）。"
    save_studio_state(
        last_sync={
            "at": now_shanghai_str(),
            "ok": True,
            "elapsed": elapsed,
            "commit": head_hash,
            "summary": summary,
        }
    )
    return summary


def execute_pull_github() -> str:
    if not repo_ready():
        raise RuntimeError(f"源码仓库不存在：{SOURCE_REPO}")
    status = run_cmd(["git", "status", "--short"], check=False).stdout.strip()
    if status:
        raise RuntimeError("服务器工作区有未提交变更，请先点「同步到 GitHub」后再拉取，避免覆盖。")
    append_job_log("从 GitHub 拉取 origin/source 最新内容...")
    run_cmd(["git", "pull", "--ff-only", "origin", "source"], log_fn=append_job_log)
    head_hash = run_cmd(["git", "rev-parse", "--short", "HEAD"], check=False).stdout.strip()
    return f"已拉取最新源码（{head_hash}）。如需在线上生效请点击「发布主站」。"


def csrf_token_for_session(session_token: str) -> str:
    return hashlib.sha256(f"ori-csrf:{session_token}".encode("utf-8")).hexdigest()[:32]


_CPU_SAMPLE_LOCK = threading.Lock()
_CPU_LAST: dict[str, Any] = {"total": 0, "idle": 0, "percent": 0.0, "ts": 0.0}
_SSL_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def _read_cpu_percent() -> float:
    stat_path = Path("/proc/stat")
    if not stat_path.exists():
        return 0.0
    try:
        line = stat_path.read_text(encoding="utf-8").splitlines()[0]
        parts = [int(x) for x in line.split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
    except Exception:
        return 0.0
    now = time.monotonic()
    with _CPU_SAMPLE_LOCK:
        prev_total = int(_CPU_LAST["total"])
        prev_idle = int(_CPU_LAST["idle"])
        if prev_total == 0:
            _CPU_LAST["total"] = total
            _CPU_LAST["idle"] = idle
            _CPU_LAST["ts"] = now
            return 0.0
        dt_total = total - prev_total
        dt_idle = idle - prev_idle
        if dt_total > 0 and (now - float(_CPU_LAST["ts"])) >= 1.0:
            pct = max(0.0, min(100.0, (dt_total - dt_idle) * 100.0 / dt_total))
            _CPU_LAST["total"] = total
            _CPU_LAST["idle"] = idle
            _CPU_LAST["percent"] = round(pct, 1)
            _CPU_LAST["ts"] = now
        return float(_CPU_LAST["percent"])


def _read_meminfo() -> dict[str, Any]:
    path = Path("/proc/meminfo")
    info: dict[str, int] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            parts = line.split(":")
            if len(parts) != 2:
                continue
            val = parts[1].strip().split()[0]
            if val.isdigit():
                info[parts[0].strip()] = int(val)
    mem_total = info.get("MemTotal", 0)
    mem_avail = info.get("MemAvailable", info.get("MemFree", 0))
    mem_used = max(0, mem_total - mem_avail)
    swap_total = info.get("SwapTotal", 0)
    swap_free = info.get("SwapFree", 0)
    swap_used = max(0, swap_total - swap_free)
    return {
        "mem": {
            "total_mb": round(mem_total / 1024, 1),
            "used_mb": round(mem_used / 1024, 1),
            "avail_mb": round(mem_avail / 1024, 1),
            "percent": round(mem_used * 100.0 / mem_total, 1) if mem_total else 0.0,
        },
        "swap": {
            "total_mb": round(swap_total / 1024, 1),
            "used_mb": round(swap_used / 1024, 1),
            "percent": round(swap_used * 100.0 / swap_total, 1) if swap_total else 0.0,
        },
    }


def _read_uptime_human() -> str:
    path = Path("/proc/uptime")
    if not path.exists():
        return "-"
    try:
        secs = int(float(path.read_text(encoding="utf-8").split()[0]))
    except Exception:
        return "-"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    parts = []
    if days:
        parts.append(f"{days} 天")
    if hours or days:
        parts.append(f"{hours} 小时")
    parts.append(f"{mins} 分钟")
    return " ".join(parts)


def _read_net_dev() -> dict[str, float]:
    path = Path("/proc/net/dev")
    rx_bytes = 0
    tx_bytes = 0
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines()[2:]:
            if ":" not in line:
                continue
            iface, rest = line.split(":", 1)
            iface = iface.strip()
            if iface in {"lo"} or iface.startswith(("docker", "br-", "veth")):
                continue
            cols = rest.split()
            if len(cols) >= 9:
                rx_bytes += int(cols[0])
                tx_bytes += int(cols[8])
    return {
        "rx_gb": round(rx_bytes / (1024 ** 3), 2),
        "tx_gb": round(tx_bytes / (1024 ** 3), 2),
    }


def _read_ssl_expiry() -> dict[str, Any]:
    now_mono = time.monotonic()
    if _SSL_CACHE["data"] is not None and (now_mono - float(_SSL_CACHE["ts"])) < 600:
        return _SSL_CACHE["data"]
    cert_path = Path("/etc/letsencrypt/live/blog.orixx.xyz/fullchain.pem")
    data: dict[str, Any] = {"domain": "blog.orixx.xyz", "expires_at": "-", "days_left": None}
    if cert_path.exists():
        proc = run_cmd(["openssl", "x509", "-enddate", "-noout", "-in", str(cert_path)], cwd=Path("/"), check=False)
        out = proc.stdout.strip()
        if out.startswith("notAfter="):
            date_str = out.split("=", 1)[1].strip()
            data["expires_at"] = date_str
            try:
                exp = dt.datetime.strptime(date_str, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)
                days = (exp - dt.datetime.now(dt.timezone.utc)).days
                data["days_left"] = days
            except ValueError:
                pass
    _SSL_CACHE["ts"] = now_mono
    _SSL_CACHE["data"] = data
    return data


def _read_services() -> list[dict[str, str]]:
    items = []
    for svc, label in (
        ("nginx", "Nginx 网关"),
        ("ori-blog-admin", "后台与写作服务"),
        ("certbot.timer", "HTTPS 自动续期"),
    ):
        proc = run_cmd(["systemctl", "is-active", svc], cwd=Path("/"), check=False)
        status = proc.stdout.strip() or "unknown"
        items.append({"name": svc, "label": label, "status": status})
    return items


def get_server_status() -> dict[str, Any]:
    import os as _os
    import socket

    hostname = socket.gethostname()
    kernel = ""
    try:
        kernel = _os.uname().release
    except Exception:
        kernel = "-"
    load_1, load_5, load_15 = 0.0, 0.0, 0.0
    try:
        load_1, load_5, load_15 = _os.getloadavg()
    except Exception:
        pass
    cpu_cores = _os.cpu_count() or 1
    mem_data = _read_meminfo()
    disk = shutil.disk_usage("/")
    disk_total_gb = disk.total / (1024 ** 3)
    disk_used_gb = disk.used / (1024 ** 3)
    disk_free_gb = disk.free / (1024 ** 3)
    disk_pct = round(disk.used * 100.0 / disk.total, 1) if disk.total else 0.0
    node_ver = ""
    try:
        node_ver = run_cmd(["node", "-v"], cwd=Path("/"), check=False).stdout.strip()
    except Exception:
        pass

    return {
        "checked_at": now_shanghai_str(),
        "hostname": hostname,
        "kernel": kernel,
        "uptime": _read_uptime_human(),
        "cpu_cores": cpu_cores,
        "cpu_percent": _read_cpu_percent(),
        "load": [round(load_1, 2), round(load_5, 2), round(load_15, 2)],
        "mem": mem_data["mem"],
        "swap": mem_data["swap"],
        "disk": {
            "total_gb": round(disk_total_gb, 1),
            "used_gb": round(disk_used_gb, 1),
            "free_gb": round(disk_free_gb, 1),
            "percent": disk_pct,
        },
        "net": _read_net_dev(),
        "services": _read_services(),
        "ssl": _read_ssl_expiry(),
        "runtime": {
            "node": node_ver or "-",
            "python": f"{__import__('sys').version_info.major}.{__import__('sys').version_info.minor}.{__import__('sys').version_info.micro}",
        },
    }


def _load_yaml_dict(rel: str) -> dict[str, Any]:
    path = SOURCE_REPO / rel
    if not path.exists():
        return {}
    if yaml is None:
        raise RuntimeError("服务器缺少 PyYAML。")
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    return data if isinstance(data, dict) else {}


def _load_json_dict(rel: str) -> dict[str, Any]:
    path = SOURCE_REPO / rel
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return data if isinstance(data, dict) else {}


def _backup_and_write(rel: str, content: str) -> None:
    target = SOURCE_REPO / rel
    if target.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d-%H%M%S")
        shutil.copy2(target, BACKUP_DIR / f"{stamp}-{rel.replace('/', '__')}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, target)


def _dump_yaml(data: dict[str, Any]) -> str:
    if yaml is None:
        raise RuntimeError("服务器缺少 PyYAML。")
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False, width=4096)


def get_visual_settings() -> dict[str, Any]:
    hexo = _load_yaml_dict("_config.yml")
    theme = _load_yaml_dict("_config.kratos-rebirth.yml")
    gw = _load_json_dict("tools/hk_deploy/hk_deploy.config.json")
    img = theme.get("image") if isinstance(theme.get("image"), dict) else {}
    banner = img.get("banner") if isinstance(img.get("banner"), dict) else {}
    bg = img.get("background") if isinstance(img.get("background"), dict) else {}
    nav = theme.get("nav") if isinstance(theme.get("nav"), dict) else {}
    sidebar = theme.get("sidebar") if isinstance(theme.get("sidebar"), dict) else {}
    posts_cfg = theme.get("posts") if isinstance(theme.get("posts"), dict) else {}
    footer = theme.get("footer") if isinstance(theme.get("footer"), dict) else {}
    comps = footer.get("components") if isinstance(footer.get("components"), dict) else {}
    uptime = comps.get("uptime") if isinstance(comps.get("uptime"), dict) else {}
    idx_gen = hexo.get("index_generator") if isinstance(hexo.get("index_generator"), dict) else {}
    search_cfg = theme.get("search") if isinstance(theme.get("search"), dict) else {}

    nav_items = []
    for item in (nav.get("items") or []):
        if isinstance(item, dict):
            nav_items.append({
                "label": str(item.get("label") or ""),
                "icon": str(item.get("icon") or "circle"),
                "url": str(item.get("url") or "/"),
            })

    return {
        "hexo": {
            "title": str(hexo.get("title") or ""),
            "subtitle": str(hexo.get("subtitle") or ""),
            "description": str(hexo.get("description") or ""),
            "author": str(hexo.get("author") or ""),
            "language": str(hexo.get("language") or "zh-CN"),
            "url": str(hexo.get("url") or ""),
            "per_page": int(hexo.get("per_page") or 10),
            "order_by": str(idx_gen.get("order_by") or "-date"),
            "updated_option": str(hexo.get("updated_option") or "date"),
            "render_drafts": bool(hexo.get("render_drafts", False)),
            "default_category": str(hexo.get("default_category") or "uncategorized"),
        },
        "theme": {
            "avatar": str(img.get("avatar") or ""),
            "banner_light": str(banner.get("light") or ""),
            "banner_dark": str(banner.get("dark") or ""),
            "bg_light": str(bg.get("light") or ""),
            "bg_dark": str(bg.get("dark") or ""),
            "favicon": str(img.get("favicon") or ""),
            "default_cover": str(posts_cfg.get("default_cover") or ""),
            "uptime_since": str(uptime.get("since") or ""),
            "uptime_text": str(uptime.get("text") or "本站已运行"),
            "nav_auto_hide": bool(nav.get("auto_hide", True)),
            "nav_items": nav_items,
            "sidebar_widgets": [str(w) for w in (sidebar.get("widgets") or [])],
            "search_enabled": bool(search_cfg.get("includes")),
        },
        "gateway": {
            "publicUrl": str(gw.get("publicUrl") or ""),
            "hkBlogPath": str(gw.get("hkBlogPath") or "/blog/"),
            "edgeOneUrl": str(gw.get("edgeOneUrl") or ""),
            "githubPagesUrl": str(gw.get("githubPagesUrl") or ""),
            "nginxServerName": str(gw.get("nginxServerName") or ""),
        },
    }


def save_visual_settings(payload: dict[str, Any]) -> dict[str, Any]:
    changed: list[str] = []

    if isinstance(payload.get("hexo"), dict):
        h_in = payload["hexo"]
        hexo = _load_yaml_dict("_config.yml")
        title = str(h_in.get("title") or "").strip()
        if not title:
            raise ValueError("站点标题不能为空。")
        per_page = int(h_in.get("per_page") or 10)
        if not (1 <= per_page <= 50):
            raise ValueError("每页文章数需在 1~50 之间。")
        updated_opt = str(h_in.get("updated_option") or "date").strip()
        if updated_opt not in {"date", "mtime", "empty"}:
            raise ValueError("updated_option 仅支持 date / mtime / empty。")
        hexo["title"] = title
        hexo["subtitle"] = str(h_in.get("subtitle") or "")
        hexo["description"] = str(h_in.get("description") or "")
        hexo["author"] = str(h_in.get("author") or "").strip()
        hexo["language"] = str(h_in.get("language") or "zh-CN").strip()
        hexo["per_page"] = per_page
        hexo["updated_option"] = updated_opt
        hexo["render_drafts"] = bool(h_in.get("render_drafts", False))
        hexo["default_category"] = str(h_in.get("default_category") or "uncategorized").strip() or "uncategorized"
        if isinstance(hexo.get("index_generator"), dict):
            hexo["index_generator"]["per_page"] = per_page
            hexo["index_generator"]["order_by"] = str(h_in.get("order_by") or "-date").strip()
        _backup_and_write("_config.yml", _dump_yaml(hexo))
        changed.append("_config.yml")

    if isinstance(payload.get("theme"), dict):
        t_in = payload["theme"]
        theme = _load_yaml_dict("_config.kratos-rebirth.yml")
        img = theme.setdefault("image", {})
        if not isinstance(img, dict):
            img = {}
            theme["image"] = img
        for field in ("avatar", "favicon"):
            if field in t_in:
                img[field] = str(t_in.get(field) or "").strip()
        banner = img.setdefault("banner", {})
        if isinstance(banner, dict):
            if "banner_light" in t_in:
                banner["light"] = str(t_in.get("banner_light") or "").strip()
            if "banner_dark" in t_in:
                banner["dark"] = str(t_in.get("banner_dark") or "").strip()
        bg = img.setdefault("background", {})
        if isinstance(bg, dict):
            if "bg_light" in t_in:
                bg["light"] = str(t_in.get("bg_light") or "").strip()
            if "bg_dark" in t_in:
                bg["dark"] = str(t_in.get("bg_dark") or "").strip()
        posts_cfg = theme.setdefault("posts", {})
        if isinstance(posts_cfg, dict) and "default_cover" in t_in:
            posts_cfg["default_cover"] = str(t_in.get("default_cover") or "").strip()
        footer = theme.setdefault("footer", {})
        if isinstance(footer, dict):
            comps = footer.setdefault("components", {})
            if isinstance(comps, dict):
                uptime = comps.setdefault("uptime", {})
                if isinstance(uptime, dict):
                    if "uptime_since" in t_in:
                        uptime["since"] = str(t_in.get("uptime_since") or "").strip()
                    if "uptime_text" in t_in:
                        uptime["text"] = str(t_in.get("uptime_text") or "").strip()
        nav = theme.setdefault("nav", {})
        if isinstance(nav, dict):
            if "nav_auto_hide" in t_in:
                nav["auto_hide"] = bool(t_in.get("nav_auto_hide", True))
            if isinstance(t_in.get("nav_items"), list):
                cleaned_nav = []
                for item in t_in["nav_items"]:
                    if not isinstance(item, dict):
                        continue
                    label = str(item.get("label") or "").strip()
                    url = str(item.get("url") or "").strip()
                    icon = str(item.get("icon") or "circle").strip() or "circle"
                    if label and url:
                        cleaned_nav.append({"label": label, "icon": icon, "url": url})
                if cleaned_nav:
                    nav["items"] = cleaned_nav
        if isinstance(t_in.get("sidebar_widgets"), list):
            allowed_widgets = {"about", "splitter", "toc", "category", "tagcloud", "posts"}
            theme.setdefault("sidebar", {})
            if isinstance(theme["sidebar"], dict):
                theme["sidebar"]["widgets"] = [str(w) for w in t_in["sidebar_widgets"] if str(w) in allowed_widgets]
        _backup_and_write("_config.kratos-rebirth.yml", _dump_yaml(theme))
        changed.append("_config.kratos-rebirth.yml")

    if isinstance(payload.get("gateway"), dict):
        g_in = payload["gateway"]
        gw = _load_json_dict("tools/hk_deploy/hk_deploy.config.json")
        for key in ("publicUrl", "hkBlogPath", "edgeOneUrl", "githubPagesUrl", "nginxServerName"):
            if key in g_in:
                val = str(g_in.get(key) or "").strip()
                if val:
                    gw[key] = val
        _backup_and_write(
            "tools/hk_deploy/hk_deploy.config.json",
            json.dumps(gw, ensure_ascii=False, indent=2) + "\n",
        )
        changed.append("tools/hk_deploy/hk_deploy.config.json")

    return {"saved_at": now_shanghai_str(), "files": changed}
