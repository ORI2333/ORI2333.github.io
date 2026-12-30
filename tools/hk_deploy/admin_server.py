from __future__ import annotations

import base64
import datetime as dt
import gzip
import hashlib
import hmac
import html
import http.cookies
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import admin_studio as studio


HOST = "127.0.0.1"
PORT = 8765
DB_PATH = Path("/var/lib/ori-blog-admin/admin.sqlite3")
INITIAL_PASSWORD_PATH = Path("/var/lib/ori-blog-admin/initial-password.txt")
ACCESS_LOG_PATH = Path("/var/log/nginx/ori-blog-access.log")
CN_CIDR_PATH = Path("/etc/nginx/geoip/cn.conf")
ADMIN_ASSETS_DIR = Path(__file__).with_name("admin_assets")
SESSION_COOKIE = "ori_blog_admin_session"
SESSION_TTL_SECONDS = 60 * 60 * 8
VISIT_RETENTION_SECONDS = 60 * 60 * 24 * 7
PBKDF2_ROUNDS = 260_000
MAX_BODY_BYTES = 20 * 1024 * 1024
_IP_QUEUE: list[str] = []
_IP_INFLIGHT: set[str] = set()
_IP_LOCK = threading.Lock()
_IP_WORKER_STARTED = False
_LOG_CACHE: dict[str, object] = {"ts": 0.0, "rows": []}
_LOG_CACHE_TTL = 15.0
STATIC_EXTENSIONS = {
    ".css",
    ".js",
    ".jpg",
    ".jpeg",
    ".gif",
    ".png",
    ".webp",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".json",
    ".xml",
    ".txt",
}
IGNORED_UA_KEYWORDS = {
    "bot",
    "spider",
    "crawler",
    "slurp",
    "curl/",
    "wget/",
    "python-requests",
    "go-http-client",
    "httpclient",
    "headlesschrome",
    "itdog",
    "uptime",
    "monitor",
}


LOG_RE = re.compile(
    r'^(?P<ip>\S+) \S+ \S+ \[(?P<time>[^\]]+)\] '
    r'"(?P<method>\S+) (?P<target>\S+) (?P<proto>[^"]+)" '
    r'(?P<status>\d+) (?P<size>\S+) "(?P<referer>[^"]*)" "(?P<ua>[^"]*)"$'
)


def main() -> int:
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"ORI blog admin listening on http://{HOST}:{PORT}")
    server.serve_forever()
    return 0


class Handler(BaseHTTPRequestHandler):
    server_version = "OriBlogAdmin/1.0"

    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/healthz":
            self.send_text("ok\n")
            return
        if path == "/api/recommend":
            self.send_json(recommend_for_ip(client_ip(self)))
            return
        if path == "/api/likes":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            post_path = normalize_interaction_path(query.get("path", [""])[0])
            opts = get_site_options()
            self.send_json({"path": post_path, "likes": get_like_count(post_path), "default_accent": opts["default_accent"]})
            return
        if path == "/api/views":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            opts = get_site_options()
            if not opts["views_enabled"]:
                self.send_json({"enabled": False, "views": 0, "default_accent": opts["default_accent"]})
                return
            post_path = normalize_interaction_path(query.get("path", [""])[0])
            self.send_json({"enabled": True, "path": post_path, "views": get_view_count(post_path), "likes": get_like_count(post_path), "default_accent": opts["default_accent"], "default_season": opts["default_season"]})
            return
        if path == "/api/views/batch":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            opts = get_site_options()
            if not opts["views_enabled"]:
                self.send_json({"enabled": False, "counts": {}, "default_accent": opts["default_accent"]})
                return
            raw_paths = query.get("paths", [""])[0]
            paths = [p.strip() for p in raw_paths.split(",") if p.strip()][:80]
            self.send_json({"enabled": True, "counts": get_views_batch(paths), "default_accent": opts["default_accent"], "default_season": opts["default_season"]})
            return
        if path == "/api/comments":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            opts = get_site_options()
            post_path = normalize_interaction_path(query.get("path", [""])[0])
            items = list_public_comments(post_path) if opts["comments_enabled"] else []
            self.send_json({
                "enabled": opts["comments_enabled"],
                "moderation": opts["comments_moderation"],
                "path": post_path,
                "comments": items,
            })
            return
        if path in {"/admin", "/admin/"}:
            if not self.current_user():
                self.send_html(login_page())
                return
            self.send_html(dashboard_page())
            return
        if path == "/admin/password":
            if not self.require_login():
                return
            self.send_html(password_page(csrf_token=self.csrf_token()))
            return
        if path == "/admin/article":
            if not self.require_login():
                return
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            article = query.get("path", [""])[0]
            self.send_html(article_page(article))
            return
        if path == "/admin/write":
            if not self.require_login():
                return
            self.send_html(write_page(self.csrf_token()))
            return
        if path == "/admin/settings":
            if not self.require_login():
                return
            self.send_html(settings_page(self.csrf_token()))
            return
        if path == "/admin/comments":
            if not self.require_login():
                return
            self.send_html(comments_page(self.csrf_token()))
            return
        if path == "/admin/server":
            if not self.require_login():
                return
            self.send_html(server_page(self.csrf_token()))
            return
        if path.startswith("/admin/api/"):
            if not self.current_user():
                self.send_json({"error": "未登录或登录已过期"}, status=HTTPStatus.UNAUTHORIZED)
                return
            self.handle_api_get(path)
            return
        if path == "/admin/assets/studio.css":
            asset_path = ADMIN_ASSETS_DIR / "studio.css"
            self.send_file(asset_path, "text/css; charset=utf-8")
            return
        if path in {
            "/admin/assets/jsvectormap.min.js",
            "/admin/assets/jsvectormap.css",
            "/admin/assets/world.js",
            "/admin/assets/studio.js",
            "/admin/assets/marked.min.js",
        }:
            if not self.require_login():
                return
            asset_name = path.rsplit("/", 1)[-1]
            asset_path = ADMIN_ASSETS_DIR / asset_name
            content_type = "text/css; charset=utf-8" if asset_path.suffix == ".css" else "application/javascript; charset=utf-8"
            self.send_file(asset_path, content_type)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def handle_api_get(self, path: str) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        try:
            if path == "/admin/api/posts":
                self.send_json({"posts": studio.list_posts()})
                return
            if path == "/admin/api/post":
                name = query.get("name", [""])[0]
                self.send_json(studio.read_post(name))
                return
            if path == "/admin/api/settings":
                self.send_json({"settings": studio.list_settings()})
                return
            if path == "/admin/api/settings/visual":
                data = studio.get_visual_settings()
                data["interaction"] = get_site_options()
                self.send_json(data)
                return
            if path == "/admin/api/comments":
                status_filter = query.get("status", ["all"])[0]
                self.send_json({"comments": list_admin_comments(status_filter), "options": get_site_options()})
                return
            if path == "/admin/api/interaction":
                self.send_json(get_site_options())
                return
            if path == "/admin/api/trash":
                self.send_json({"items": studio.list_trash()})
                return
            if path == "/admin/api/post/history":
                name = query.get("name", [""])[0]
                self.send_json({"history": studio.post_git_history(name)})
                return
            if path == "/admin/api/backup":
                data = studio.create_backup_archive_bytes(DB_PATH)
                stamp = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y%m%d-%H%M%S")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/gzip")
                self.send_header("Content-Disposition", f'attachment; filename="ori-blog-backup-{stamp}.tar.gz"')
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/admin/api/server":
                data = studio.get_server_status()
                with connect() as conn:
                    cm_cnt = int(conn.execute("select count(*) from comments").fetchone()[0])
                    vw_sum = int(conn.execute("select coalesce(sum(views), 0) from post_views").fetchone()[0])
                db_kb = round(DB_PATH.stat().st_size / 1024, 1) if DB_PATH.exists() else 0.0
                data["blog"] = {
                    "posts": len(list(studio.posts_dir().glob("*.md"))) if studio.posts_dir().exists() else 0,
                    "drafts": len(list(studio.drafts_dir().glob("*.md"))) if studio.drafts_dir().exists() else 0,
                    "hidden": len(list(studio.HIDDEN_DIR.glob("*.md"))) if studio.HIDDEN_DIR.exists() else 0,
                    "comments": cm_cnt,
                    "total_views": vw_sum,
                    "db_kb": db_kb,
                }
                data["auto_backup"] = studio.get_auto_backup_summary()
                self.send_json(data)
                return
            if path == "/admin/api/status":
                self.send_json(studio.git_status_info())
                return
            if path == "/admin/api/job":
                self.send_json(studio.get_job_snapshot())
                return
            self.send_json({"error": "接口不存在"}, status=HTTPStatus.NOT_FOUND)
        except FileNotFoundError as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/likes":
            try:
                raw = self.read_body()
                payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                post_path = normalize_interaction_path(str(payload.get("path") or ""))
                if not post_path:
                    self.send_json({"error": "无效路径"}, status=HTTPStatus.BAD_REQUEST)
                    return
                self.send_json({"path": post_path, "likes": increment_like(post_path)})
            except Exception as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/views":
            try:
                opts = get_site_options()
                if not opts["views_enabled"]:
                    self.send_json({"enabled": False, "views": 0, "default_accent": opts["default_accent"]})
                    return
                raw = self.read_body()
                payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                post_path = normalize_interaction_path(str(payload.get("path") or ""))
                if not post_path:
                    self.send_json({"error": "无效路径"}, status=HTTPStatus.BAD_REQUEST)
                    return
                count = increment_view(post_path)
                self.send_json({"enabled": True, "path": post_path, "views": count, "likes": get_like_count(post_path), "default_accent": opts["default_accent"], "default_season": opts["default_season"]})
            except Exception as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/comments":
            try:
                opts = get_site_options()
                if not opts["comments_enabled"]:
                    self.send_json({"error": "评论区已关闭"}, status=HTTPStatus.FORBIDDEN)
                    return
                raw = self.read_body()
                payload = json.loads(raw.decode("utf-8"))
                result = add_comment(payload, client_ip(self), moderation=opts["comments_moderation"])
                self.send_json(result, status=HTTPStatus.CREATED)
            except ValueError as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            except Exception as exc:
                self.send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
            return
        if path.startswith("/admin/api/"):
            if not self.current_user():
                self.send_json({"error": "未登录或登录已过期"}, status=HTTPStatus.UNAUTHORIZED)
                return
            expected = self.csrf_token()
            provided = self.headers.get("X-CSRF-Token", "")
            if not expected or not hmac.compare_digest(expected, provided):
                self.send_json({"error": "CSRF 校验失败，请刷新页面重试"}, status=HTTPStatus.FORBIDDEN)
                return
            self.handle_api_post(path)
            return
        form = self.read_form()
        if path == "/admin/login":
            user = form.get("username", "")
            password = form.get("password", "")
            if verify_user(user, password):
                token = create_session(user)
                self.send_response(HTTPStatus.SEE_OTHER)
                self.send_header("Location", "/admin/write")
                self.send_header(
                    "Set-Cookie",
                    f"{SESSION_COOKIE}={token}; Path=/admin/; HttpOnly; Secure; SameSite=Lax; Max-Age={SESSION_TTL_SECONDS}",
                )
                self.end_headers()
            else:
                self.send_html(login_page("账号或密码不正确。"), status=HTTPStatus.UNAUTHORIZED)
            return
        if path == "/admin/logout":
            token = session_token(self)
            expected = self.csrf_token()
            provided = form.get("csrf_token", "")
            if token and expected and not hmac.compare_digest(expected, provided):
                self.send_text("CSRF 校验失败", status=HTTPStatus.FORBIDDEN)
                return
            if token:
                delete_session(token)
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", "/admin/")
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; Path=/admin/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
            self.end_headers()
            return
        if path == "/admin/password":
            if not self.require_login():
                return
            expected = self.csrf_token()
            provided = form.get("csrf_token", "")
            if not expected or not hmac.compare_digest(expected, provided):
                self.send_html(password_page("CSRF 校验失败，请刷新页面重试。", csrf_token=expected), status=HTTPStatus.FORBIDDEN)
                return
            old = form.get("old_password", "")
            new = form.get("new_password", "")
            confirm = form.get("confirm_password", "")
            if new != confirm:
                self.send_html(password_page("两次输入的新密码不一致。", csrf_token=expected), status=HTTPStatus.BAD_REQUEST)
                return
            if len(new) < 10:
                self.send_html(password_page("新密码至少 10 位。", csrf_token=expected), status=HTTPStatus.BAD_REQUEST)
                return
            if not verify_user("admin", old):
                self.send_html(password_page("旧密码不正确。", csrf_token=expected), status=HTTPStatus.UNAUTHORIZED)
                return
            set_password("admin", new)
            self.send_html(password_page("密码已修改，请重新登录。"))
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def handle_api_post(self, path: str) -> None:
        try:
            raw = self.read_body()
            if path == "/admin/api/post":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(studio.save_post(payload))
                return
            if path == "/admin/api/post/delete":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(studio.delete_post(str(payload.get("filename") or "")))
                return
            if path == "/admin/api/post/draft":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(studio.set_post_draft(str(payload.get("filename") or ""), bool(payload.get("draft", False))))
                return
            if path == "/admin/api/post/hide":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(studio.set_post_hidden(str(payload.get("filename") or ""), bool(payload.get("hidden", False))))
                return
            if path == "/admin/api/upload/md":
                fields, files = studio.parse_multipart(self.headers.get("Content-Type", ""), raw)
                overwrite = fields.get("overwrite", "false").lower() == "true"
                uploaded = []
                errors = []
                for item in files:
                    try:
                        uploaded.append(studio.save_uploaded_md(item["filename"], item["data"], overwrite=overwrite))
                    except Exception as exc:
                        errors.append({"name": item["filename"], "error": str(exc)})
                self.send_json({"uploaded": uploaded, "errors": errors})
                return
            if path == "/admin/api/upload/image":
                _fields, files = studio.parse_multipart(self.headers.get("Content-Type", ""), raw)
                if not files:
                    self.send_json({"error": "未收到图片文件"}, status=HTTPStatus.BAD_REQUEST)
                    return
                item = files[0]
                self.send_json(studio.save_uploaded_image(item["filename"], item["data"]))
                return
            if path == "/admin/api/settings":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(studio.save_setting(str(payload.get("key") or ""), str(payload.get("content") or "")))
                return
            if path == "/admin/api/settings/visual":
                payload = json.loads(raw.decode("utf-8"))
                if isinstance(payload.get("interaction"), dict):
                    i_in = payload["interaction"]
                    for k in ("views_enabled", "comments_enabled", "comments_moderation"):
                        if k in i_in:
                            set_site_option(k, "1" if i_in[k] else "0")
                    if "default_accent" in i_in and str(i_in["default_accent"]) in {"aurora", "sakura", "sunset", "glacier"}:
                        set_site_option("default_accent", str(i_in["default_accent"]))
                    if "default_season" in i_in and str(i_in["default_season"]) in {"auto", "winter", "spring", "summer", "autumn", "off"}:
                        set_site_option("default_season", str(i_in["default_season"]))
                res = studio.save_visual_settings(payload)
                res["interaction"] = get_site_options()
                self.send_json(res)
                return
            if path == "/admin/api/interaction":
                payload = json.loads(raw.decode("utf-8"))
                for k in ("views_enabled", "comments_enabled", "comments_moderation"):
                    if k in payload:
                        set_site_option(k, "1" if payload[k] else "0")
                if "default_accent" in payload and str(payload["default_accent"]) in {"aurora", "sakura", "sunset", "glacier"}:
                    set_site_option("default_accent", str(payload["default_accent"]))
                self.send_json(get_site_options())
                return
            if path == "/admin/api/trash/restore":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(studio.restore_trash(str(payload.get("trash_name") or ""), overwrite=bool(payload.get("overwrite", False))))
                return
            if path == "/admin/api/trash/delete":
                payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                self.send_json(studio.delete_trash(str(payload.get("trash_name") or ""), clear_all=bool(payload.get("clear_all", False))))
                return
            if path == "/admin/api/comments/action":
                payload = json.loads(raw.decode("utf-8"))
                self.send_json(admin_comment_action(payload))
                return
            if path == "/admin/api/publish":
                ok, msg = studio.start_background_job("publish", studio.execute_publish_main)
                if not ok:
                    self.send_json({"error": msg}, status=HTTPStatus.CONFLICT)
                    return
                self.send_json({"started": True, "message": msg})
                return
            if path == "/admin/api/sync":
                payload = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                commit_msg = str(payload.get("message") or "")
                ok, msg = studio.start_background_job("sync", lambda: studio.execute_sync_github(commit_msg))
                if not ok:
                    self.send_json({"error": msg}, status=HTTPStatus.CONFLICT)
                    return
                self.send_json({"started": True, "message": msg})
                return
            if path == "/admin/api/git/pull":
                ok, msg = studio.start_background_job("pull", studio.execute_pull_github)
                if not ok:
                    self.send_json({"error": msg}, status=HTTPStatus.CONFLICT)
                    return
                self.send_json({"started": True, "message": msg})
                return
            self.send_json({"error": "接口不存在"}, status=HTTPStatus.NOT_FOUND)
        except FileExistsError as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        except FileNotFoundError as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            if exc.__class__.__module__.startswith("yaml"):
                self.send_json({"error": f"YAML 格式错误：{exc}"}, status=HTTPStatus.BAD_REQUEST)
                return
            self.send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def csrf_token(self) -> str:
        token = session_token(self)
        return studio.csrf_token_for_session(token) if token else ""

    def current_user(self) -> str | None:
        token = session_token(self)
        if not token:
            return None
        return user_for_session(token)

    def require_login(self) -> bool:
        if self.current_user():
            return True
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/admin/")
        self.end_headers()
        return False

    def read_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(raw_len)
        except ValueError:
            raise ValueError("无效的 Content-Length 请求头。")
        if length < 0 or length > MAX_BODY_BYTES:
            raise ValueError("请求体过大（上限 20 MB）。")
        return self.rfile.read(length)

    def read_form(self) -> dict[str, str]:
        body = self.read_body().decode("utf-8", errors="replace")
        parsed = urllib.parse.parse_qs(body)
        return {key: values[0] if values else "" for key, values in parsed.items()}

    def send_html(self, body: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        self.wfile.write(data)

    def send_text(self, body: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, path: Path, content_type: str) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400, immutable" if path_has_version(self.path) else "no-cache")
        self.end_headers()
        self.wfile.write(data)


def path_has_version(raw_path: str) -> bool:
    return "v=" in raw_path


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.execute("pragma journal_mode=WAL")
        conn.execute("pragma synchronous=NORMAL")
        conn.execute(
            "create table if not exists users (username text primary key, password_hash text not null, updated_at integer not null)"
        )
        conn.execute(
            "create table if not exists sessions (token_hash text primary key, username text not null, expires_at integer not null)"
        )
        conn.execute(
            "create table if not exists ip_cache (ip text primary key, address text not null, updated_at integer not null, country text not null default '', latitude real, longitude real)"
        )
        conn.execute(
            "create table if not exists post_views (path text primary key, views integer not null default 0, updated_at integer not null)"
        )
        conn.execute(
            "create table if not exists post_likes (path text primary key, likes integer not null default 0, updated_at integer not null)"
        )
        conn.execute(
            "create table if not exists comments ("
            "id integer primary key autoincrement, "
            "path text not null, "
            "nickname text not null, "
            "email text not null default '', "
            "website text not null default '', "
            "content text not null, "
            "status text not null default 'approved', "
            "is_admin integer not null default 0, "
            "ip text not null default '', "
            "created_at integer not null)"
        )
        conn.execute("create index if not exists idx_comments_path on comments(path, status, created_at)")
        conn.execute(
            "create table if not exists site_options (key text primary key, value text not null)"
        )
        for key, default_val in (("views_enabled", "1"), ("comments_enabled", "1"), ("comments_moderation", "0"), ("default_accent", "aurora"), ("default_season", "auto")):
            conn.execute("insert or ignore into site_options (key, value) values (?, ?)", (key, default_val))
        columns = {row[1] for row in conn.execute("pragma table_info(ip_cache)")}
        for name, definition in (("country", "text not null default ''"), ("latitude", "real"), ("longitude", "real")):
            if name not in columns:
                conn.execute(f"alter table ip_cache add column {name} {definition}")
        exists = conn.execute("select 1 from users where username = 'admin'").fetchone()
        if not exists:
            password = read_initial_password()
            conn.execute(
                "insert into users (username, password_hash, updated_at) values (?, ?, ?)",
                ("admin", hash_password(password), int(time.time())),
            )


def read_initial_password() -> str:
    if INITIAL_PASSWORD_PATH.exists():
        return INITIAL_PASSWORD_PATH.read_text(encoding="utf-8").strip()
    password = secrets.token_urlsafe(18)
    INITIAL_PASSWORD_PATH.parent.mkdir(parents=True, exist_ok=True)
    INITIAL_PASSWORD_PATH.write_text(password + "\n", encoding="utf-8")
    INITIAL_PASSWORD_PATH.chmod(0o600)
    return password


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${b64(salt)}${b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, rounds_raw, salt_raw, digest_raw = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        rounds = int(rounds_raw)
        salt = b64decode(salt_raw)
        expected = b64decode(digest_raw)
    except Exception:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return hmac.compare_digest(actual, expected)


def set_password(username: str, password: str) -> None:
    with connect() as conn:
        conn.execute(
            "update users set password_hash = ?, updated_at = ? where username = ?",
            (hash_password(password), int(time.time()), username),
        )
        conn.execute("delete from sessions where username = ?", (username,))


def verify_user(username: str, password: str) -> bool:
    with connect() as conn:
        row = conn.execute("select password_hash from users where username = ?", (username,)).fetchone()
    return bool(row and verify_password(password, row["password_hash"]))


def create_session(username: str) -> str:
    token = secrets.token_urlsafe(32)
    with connect() as conn:
        conn.execute("delete from sessions where expires_at < ?", (int(time.time()),))
        conn.execute(
            "insert into sessions (token_hash, username, expires_at) values (?, ?, ?)",
            (hash_token(token), username, int(time.time()) + SESSION_TTL_SECONDS),
        )
    return token


def user_for_session(token: str) -> str | None:
    with connect() as conn:
        row = conn.execute(
            "select username from sessions where token_hash = ? and expires_at >= ?",
            (hash_token(token), int(time.time())),
        ).fetchone()
    return row["username"] if row else None


def delete_session(token: str) -> None:
    with connect() as conn:
        conn.execute("delete from sessions where token_hash = ?", (hash_token(token),))


def get_site_options() -> dict[str, object]:
    defaults: dict[str, object] = {
        "views_enabled": True,
        "comments_enabled": True,
        "comments_moderation": False,
        "default_accent": "aurora",
        "default_season": "auto",
    }
    with connect() as conn:
        rows = conn.execute("select key, value from site_options").fetchall()
    for row in rows:
        k = row["key"]
        if k == "default_accent":
            if str(row["value"]) in {"aurora", "sakura", "sunset", "glacier"}:
                defaults[k] = str(row["value"])
        elif k == "default_season":
            if str(row["value"]) in {"auto", "winter", "spring", "summer", "autumn", "off"}:
                defaults[k] = str(row["value"])
        elif k in defaults:
            defaults[k] = str(row["value"]) in {"1", "true", "True", "yes"}
    return defaults


def set_site_option(key: str, value: str) -> None:
    if key not in {"views_enabled", "comments_enabled", "comments_moderation", "default_accent", "default_season"}:
        return
    with connect() as conn:
        conn.execute("insert or replace into site_options (key, value) values (?, ?)", (key, value))


def get_like_count(post_path: str) -> int:
    if not post_path:
        return 0
    with connect() as conn:
        row = conn.execute("select likes from post_likes where path = ?", (post_path,)).fetchone()
    return int(row["likes"]) if row else 0


def increment_like(post_path: str) -> int:
    now = int(time.time())
    with connect() as conn:
        conn.execute(
            "insert into post_likes (path, likes, updated_at) values (?, 1, ?) "
            "on conflict(path) do update set likes = likes + 1, updated_at = excluded.updated_at",
            (post_path, now),
        )
        row = conn.execute("select likes from post_likes where path = ?", (post_path,)).fetchone()
    return int(row["likes"]) if row else 1


def get_leaderboard_rows() -> list[dict[str, object]]:
    with connect() as conn:
        views_rows = conn.execute("select path, views from post_views order by views desc").fetchall()
        likes_map = {r["path"]: int(r["likes"]) for r in conn.execute("select path, likes from post_likes").fetchall()}
        cm_map = {r["path"]: int(r["c"]) for r in conn.execute("select path, count(*) as c from comments where status = 'approved' group by path").fetchall()}
    # Load titles from share-map.json if available
    titles: dict[str, str] = {}
    sm_path = studio.WEB_ROOT / "share-map.json"
    if sm_path.exists():
        try:
            sm = json.loads(sm_path.read_text(encoding="utf-8"))
            for item in (sm.get("posts") or {}).values():
                if isinstance(item, dict) and item.get("path"):
                    titles[normalize_interaction_path(str(item["path"]))] = str(item.get("title") or "")
        except Exception:
            pass
    out = []
    for r in views_rows:
        p = str(r["path"])
        out.append({
            "path": p,
            "title": titles.get(p) or p,
            "views": int(r["views"]),
            "likes": likes_map.get(p, 0),
            "comments": cm_map.get(p, 0),
        })
    return out


def normalize_interaction_path(raw: str) -> str:
    value = str(raw or "").strip()
    if not value:
        return ""
    parsed = urllib.parse.urlparse(value).path
    path = urllib.parse.unquote(parsed or "/")
    path = re.sub(r"/{2,}", "/", path)
    if path.lower().startswith("/blog/"):
        path = path[5:]
    elif path.lower() == "/blog":
        path = "/"
    path = re.sub(r"/index\.html$", "/", path, flags=re.IGNORECASE)
    if not path.startswith("/"):
        path = "/" + path
    if path != "/" and not path.endswith("/"):
        path += "/"
    if len(path) > 200:
        path = path[:200]
    return path


def get_view_count(post_path: str) -> int:
    if not post_path:
        return 0
    with connect() as conn:
        row = conn.execute("select views from post_views where path = ?", (post_path,)).fetchone()
    return int(row["views"]) if row else 0


def increment_view(post_path: str) -> int:
    now = int(time.time())
    with connect() as conn:
        conn.execute(
            "insert into post_views (path, views, updated_at) values (?, 1, ?) "
            "on conflict(path) do update set views = views + 1, updated_at = excluded.updated_at",
            (post_path, now),
        )
        row = conn.execute("select views from post_views where path = ?", (post_path,)).fetchone()
    return int(row["views"]) if row else 1


def get_views_batch(paths: list[str]) -> dict[str, int]:
    normed = [normalize_interaction_path(p) for p in paths]
    normed = [p for p in normed if p]
    if not normed:
        return {}
    placeholders = ",".join("?" for _ in normed)
    with connect() as conn:
        rows = conn.execute(
            f"select path, views from post_views where path in ({placeholders})",
            normed,
        ).fetchall()
    found = {row["path"]: int(row["views"]) for row in rows}
    return {p: found.get(p, 0) for p in normed}


def list_public_comments(post_path: str) -> list[dict[str, object]]:
    with connect() as conn:
        rows = conn.execute(
            "select id, path, nickname, website, content, is_admin, created_at "
            "from comments where path = ? and status = 'approved' order by created_at asc, id asc",
            (post_path,),
        ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "nickname": str(r["nickname"]),
            "website": _safe_website(str(r["website"] or "")),
            "content": str(r["content"]),
            "is_admin": bool(r["is_admin"]),
            "created_at": dt.datetime.fromtimestamp(int(r["created_at"]), tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
        }
        for r in rows
    ]


def _safe_website(url: str) -> str:
    value = url.strip()
    if not value:
        return ""
    if re.match(r"^https?://", value, re.IGNORECASE):
        return value[:200]
    return ""


def add_comment(payload: dict[str, object], ip: str, moderation: bool = False) -> dict[str, object]:
    # Honeypot anti-spam trap
    if str(payload.get("hp") or "").strip():
        return {"ok": True, "status": "approved", "message": "已收到。"}
    post_path = normalize_interaction_path(str(payload.get("path") or ""))
    if not post_path:
        raise ValueError("文章路径无效。")
    nickname = str(payload.get("nickname") or "").strip()[:32]
    email = str(payload.get("email") or "").strip()[:120]
    website = _safe_website(str(payload.get("website") or ""))
    content = str(payload.get("content") or "").strip()
    if not nickname:
        raise ValueError("请填写昵称。")
    if len(content) < 2:
        raise ValueError("评论内容太短啦（至少 2 个字）。")
    if len(content) > 2000:
        raise ValueError("评论内容不能超过 2000 字。")
    status = "pending" if moderation else "approved"
    now = int(time.time())
    with connect() as conn:
        cur = conn.execute(
            "insert into comments (path, nickname, email, website, content, status, is_admin, ip, created_at) "
            "values (?, ?, ?, ?, ?, ?, 0, ?, ?)",
            (post_path, nickname, email, website, content, status, ip, now),
        )
        cid = int(cur.lastrowid)
    return {
        "ok": True,
        "id": cid,
        "status": status,
        "message": "评论已提交，审核通过后展示。" if moderation else "评论发布成功！",
    }


def list_admin_comments(status_filter: str = "all") -> list[dict[str, object]]:
    with connect() as conn:
        if status_filter in {"approved", "pending", "hidden"}:
            rows = conn.execute(
                "select * from comments where status = ? order by created_at desc, id desc limit 300",
                (status_filter,),
            ).fetchall()
        else:
            rows = conn.execute(
                "select * from comments order by created_at desc, id desc limit 300"
            ).fetchall()
    return [
        {
            "id": int(r["id"]),
            "path": str(r["path"]),
            "nickname": str(r["nickname"]),
            "email": str(r["email"]),
            "website": str(r["website"]),
            "content": str(r["content"]),
            "status": str(r["status"]),
            "is_admin": bool(r["is_admin"]),
            "ip": str(r["ip"]),
            "created_at": dt.datetime.fromtimestamp(int(r["created_at"]), tz=dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
        }
        for r in rows
    ]


def admin_comment_action(payload: dict[str, object]) -> dict[str, object]:
    action = str(payload.get("action") or "").strip()
    if action == "reply":
        post_path = normalize_interaction_path(str(payload.get("path") or ""))
        content = str(payload.get("content") or "").strip()
        if not post_path or not content:
            raise ValueError("路径与回复内容不能为空。")
        now = int(time.time())
        with connect() as conn:
            conn.execute(
                "insert into comments (path, nickname, email, website, content, status, is_admin, ip, created_at) "
                "values (?, 'ORI2333', '', 'https://blog.orixx.xyz/', ?, 'approved', 1, 'admin', ?)",
                (post_path, content[:2000], now),
            )
        return {"ok": True}
    cid = int(payload.get("id") or 0)
    if cid <= 0:
        raise ValueError("无效评论 ID。")
    with connect() as conn:
        if action == "approve":
            conn.execute("update comments set status = 'approved' where id = ?", (cid,))
        elif action == "hide":
            conn.execute("update comments set status = 'hidden' where id = ?", (cid,))
        elif action == "delete":
            conn.execute("delete from comments where id = ?", (cid,))
        else:
            raise ValueError(f"不支持的操作：{action}")
    return {"ok": True, "id": cid, "action": action}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_token(handler: BaseHTTPRequestHandler) -> str | None:
    raw = handler.headers.get("Cookie", "")
    cookie = http.cookies.SimpleCookie(raw)
    item = cookie.get(SESSION_COOKIE)
    return item.value if item else None


def b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def client_ip(handler: BaseHTTPRequestHandler) -> str:
    # Prefer X-Real-IP (overwritten by Nginx using verified Cloudflare real_ip),
    # never blindly trust the attacker-controlled leftmost X-Forwarded-For entry.
    real = handler.headers.get("X-Real-IP", "").strip()
    if real:
        return real
    forwarded = handler.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        return forwarded.rsplit(",", 1)[-1].strip()
    return handler.client_address[0]


def recommend_for_ip(ip: str) -> dict[str, str]:
    if is_cn_ip(ip):
        return {
            "target": "edge",
            "reason_zh": "检测到当前 IP 更接近中国大陆网络，优先推荐腾讯云 CDN 加速线路。",
            "reason_en": "Your IP appears closer to mainland China, so the Tencent Cloud CDN route is recommended.",
            "ip": ip,
        }
    return {
        "target": "hk",
        "reason_zh": "当前网络更适合优先使用香港服务器线路。",
        "reason_en": "The Hong Kong server route is recommended for your current network.",
        "ip": ip,
    }


def is_cn_ip(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if address.is_private or address.is_loopback:
        return False
    for network in cn_networks():
        if address in network:
            return True
    return False


def cn_networks() -> list[ipaddress._BaseNetwork]:
    if not CN_CIDR_PATH.exists():
        return []
    networks = []
    for line in CN_CIDR_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cidr = line.split()[0]
        try:
            networks.append(ipaddress.ip_network(cidr, strict=False))
        except ValueError:
            continue
    return networks


def _read_recent_access_lines() -> list[str]:
    """Read current access log plus recent rotated logs so the 7-day window isn't lost at logrotate."""
    lines: list[str] = []
    if ACCESS_LOG_PATH.exists():
        lines.extend(tail_lines(ACCESS_LOG_PATH, 20000))
    log_dir = ACCESS_LOG_PATH.parent
    base = ACCESS_LOG_PATH.name
    for idx in range(1, 9):
        plain = log_dir / f"{base}.{idx}"
        gz = log_dir / f"{base}.{idx}.gz"
        try:
            if plain.exists():
                lines.extend(tail_lines(plain, 8000))
            elif gz.exists():
                with gzip.open(gz, "rt", encoding="utf-8", errors="replace") as fh:
                    lines.extend(fh.read().splitlines()[-8000:])
        except OSError:
            continue
    return lines


def parse_access_log(include_address: bool = True) -> list[dict[str, str]]:
    if not ACCESS_LOG_PATH.exists():
        return []
    now_mono = time.monotonic()
    cached_ts = float(_LOG_CACHE.get("ts") or 0.0)
    if not include_address and (now_mono - cached_ts) < _LOG_CACHE_TTL:
        return list(_LOG_CACHE.get("rows") or [])  # type: ignore[arg-type]
    cutoff = int(time.time()) - VISIT_RETENTION_SECONDS
    rows: list[dict[str, str]] = []
    for line in _read_recent_access_lines():
        match = LOG_RE.match(line)
        if not match:
            continue
        row = match.groupdict()
        timestamp = parse_log_timestamp(row["time"])
        if timestamp < cutoff:
            continue
        try:
            parsed = urllib.parse.urlparse(row["target"])
        except ValueError:
            continue
        row["path"] = urllib.parse.unquote(parsed.path or "/")
        if should_ignore_visit(row):
            continue
        row["_timestamp"] = str(timestamp)
        row["address"] = address_for_ip(row["ip"]) if include_address else ""
        rows.append(row)
    if not include_address:
        _LOG_CACHE["ts"] = now_mono
        _LOG_CACHE["rows"] = rows
    return rows


def parse_log_timestamp(value: str) -> int:
    try:
        return int(dt.datetime.strptime(value, "%d/%b/%Y:%H:%M:%S %z").timestamp())
    except ValueError:
        return 0


def tail_lines(path: Path, max_lines: int) -> list[str]:
    data = path.read_bytes()[-2_500_000:]
    return data.decode("utf-8", errors="replace").splitlines()[-max_lines:]


def should_ignore_visit(row: dict[str, str]) -> bool:
    if row.get("method") != "GET":
        return True
    try:
        if int(row.get("status", "0")) >= 400:
            return True
    except ValueError:
        return True
    if should_ignore_path(row["path"]):
        return True
    ua = row.get("ua", "").lower()
    return any(keyword in ua for keyword in IGNORED_UA_KEYWORDS)


def should_ignore_path(path: str) -> bool:
    if path.startswith("/admin") or path.startswith("/api/"):
        return True
    if path.startswith(("/wp/", "/wp-", "/livewire/", "/index.php", "/xmlrpc.php")):
        return True
    suffix = Path(path).suffix.lower()
    return suffix in STATIC_EXTENSIONS


def is_article_path(path: str) -> bool:
    return (
        re.match(r"^/(?:blog/)?s/[A-Za-z0-9_-]+/?$", path) is not None
        or re.match(r"^/blog/\d{4}/\d{2}/\d{2}/[^/?#]+/?$", path) is not None
    )


def is_gateway_path(path: str) -> bool:
    return path in {"/", "/index.html"}


def _ensure_ip_worker() -> None:
    global _IP_WORKER_STARTED
    with _IP_LOCK:
        if _IP_WORKER_STARTED:
            return
        _IP_WORKER_STARTED = True

    def worker() -> None:
        while True:
            ip = ""
            with _IP_LOCK:
                if _IP_QUEUE:
                    ip = _IP_QUEUE.pop(0)
            if not ip:
                time.sleep(0.5)
                continue
            try:
                loc = lookup_ip_location(ip)
                now = int(time.time())
                # Only persist valid locations with country/coords so temporary errors retry later
                if loc.get("country") or loc.get("latitude") is not None:
                    with connect() as conn:
                        conn.execute(
                            "insert or replace into ip_cache (ip, address, country, latitude, longitude, updated_at) values (?, ?, ?, ?, ?, ?)",
                            (ip, loc["address"], loc["country"], loc["latitude"], loc["longitude"], now),
                        )
            except Exception:
                pass
            finally:
                with _IP_LOCK:
                    _IP_INFLIGHT.discard(ip)

    threading.Thread(target=worker, name="ori-ip-geo", daemon=True).start()


def _enqueue_ip_lookup(ip: str) -> None:
    _ensure_ip_worker()
    with _IP_LOCK:
        if ip in _IP_INFLIGHT or len(_IP_QUEUE) > 200:
            return
        _IP_INFLIGHT.add(ip)
        _IP_QUEUE.append(ip)


def location_for_ip(ip: str) -> dict[str, object]:
    try:
        parsed = ipaddress.ip_address(ip)
        if parsed.is_private or parsed.is_loopback:
            return {"address": "本地/内网", "country": "", "latitude": None, "longitude": None}
    except ValueError:
        return {"address": "未知", "country": "", "latitude": None, "longitude": None}
    now = int(time.time())
    with connect() as conn:
        row = conn.execute(
            "select address, country, latitude, longitude, updated_at from ip_cache where ip = ?", (ip,)
        ).fetchone()
    if row:
        cache_is_complete = bool(row["country"] and row["latitude"] is not None and row["longitude"] is not None)
        if not cache_is_complete or now - int(row["updated_at"]) >= 60 * 60 * 24 * 14:
            _enqueue_ip_lookup(ip)
        return {
            "address": row["address"],
            "country": row["country"],
            "latitude": row["latitude"],
            "longitude": row["longitude"],
        }
    # Never block page render waiting on ip-api.com; queue lookup in background
    _enqueue_ip_lookup(ip)
    return {"address": "定位中…", "country": "", "latitude": None, "longitude": None}


def address_for_ip(ip: str) -> str:
    return str(location_for_ip(ip)["address"])


def lookup_ip_location(ip: str) -> dict[str, object]:
    quoted = urllib.parse.quote(ip)
    # Primary: ipwho.is (HTTPS, Chinese region/city names, coords, no key)
    try:
        req = urllib.request.Request(
            f"https://ipwho.is/{quoted}?lang=zh-CN",
            headers={"User-Agent": "OriBlogAdmin/1.0"},
        )
        with urllib.request.urlopen(req, timeout=4) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
        if data.get("success") is True:
            parts = [data.get("country"), data.get("region"), data.get("city")]
            return {
                "address": " / ".join(str(part) for part in parts if part) or "未知",
                "country": str(data.get("country_code") or "").upper(),
                "latitude": data.get("latitude"),
                "longitude": data.get("longitude"),
            }
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        pass
    # Fallback: ipinfo.io (HTTPS, reliable global coverage)
    try:
        req = urllib.request.Request(
            f"https://ipinfo.io/{quoted}/json",
            headers={"User-Agent": "OriBlogAdmin/1.0"},
        )
        with urllib.request.urlopen(req, timeout=4) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
        loc_raw = str(data.get("loc") or "")
        lat, lon = None, None
        if "," in loc_raw:
            try:
                lat_s, lon_s = loc_raw.split(",", 1)
                lat, lon = float(lat_s), float(lon_s)
            except ValueError:
                lat, lon = None, None
        if data.get("country") or (lat is not None and lon is not None):
            parts = [data.get("country"), data.get("region"), data.get("city")]
            return {
                "address": " / ".join(str(part) for part in parts if part) or "未知",
                "country": str(data.get("country") or "").upper(),
                "latitude": lat,
                "longitude": lon,
            }
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        pass
    return {"address": "未知", "country": "", "latitude": None, "longitude": None}


def dashboard_page() -> str:
    rows = parse_access_log(include_address=False)
    visitors = summarize_visitors(rows)
    total = len(rows)
    gateway = [row for row in rows if is_gateway_path(row["path"])]
    articles = [row for row in rows if is_article_path(row["path"])]
    article_stats = summarize_articles(articles)
    daily = summarize_daily(rows)
    trend_max = max((int(item["count"]) for item in daily), default=1)
    country_counts: dict[str, int] = {}
    markers: list[dict[str, object]] = []
    for visitor in visitors:
        country = str(visitor.get("country") or "").upper()
        if country:
            country_counts[country] = country_counts.get(country, 0) + int(visitor["count"])
        latitude = visitor.get("latitude")
        longitude = visitor.get("longitude")
        if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
            markers.append(
                {
                    "name": f'{visitor["address"]} · {visitor["count"]} 次',
                    "coords": [float(latitude), float(longitude)],
                }
            )
    map_data = {"countries": country_counts, "markers": markers}
    leaderboard = get_leaderboard_rows()
    leaderboard_html = "".join(
        f"<tr><td class=\"path\"><a href=\"/blog{escape(r['path'])}\" target=\"_blank\" rel=\"noreferrer\">{escape(r['title'])}</a></td>"
        f"<td><strong>{r['views']}</strong></td>"
        f"<td>{r['likes']}</td>"
        f"<td>{r['comments']}</td></tr>"
        for r in leaderboard
    ) or '<tr><td colspan="4" class="empty">暂无阅读数据</td></tr>'
    body = f"""
        <section class="dashboard-intro">
          <div>
            <p class="eyebrow">PRIVATE ANALYTICS</p>
            <h1>最近 7 天访问概览</h1>
            <p class="muted">统计窗口：最近 7×24 小时；同一 IP 的访问已合并为一个访客。</p>
          </div>
          <span class="retention-badge">仅保留最近 7 天</span>
        </section>
        <section class="summary">
          <div><strong>{total}</strong><span>页面访问</span></div>
          <div><strong>{len(visitors)}</strong><span>独立 IP</span></div>
          <div><strong>{len(gateway)}</strong><span>入口页访问</span></div>
          <div><strong>{len(articles)}</strong><span>文章访问</span></div>
        </section>
        <section class="dashboard-grid">
          <section class="panel map-panel">
            <div class="section-heading">
              <div><h2>全球访问分布</h2><p class="muted">定位为 IP 数据库的城市级近似位置，不代表精确住址。</p></div>
              <span class="panel-kpi">{len(markers)} 个定位点</span>
            </div>
            <div id="visitor-map" aria-label="全球访问分布地图"></div>
            <p id="map-empty" class="empty" hidden>最近 7 天暂时没有可定位的访客。</p>
            <p class="map-credit">地图组件：<a href="https://github.com/themustafaomar/jsvectormap" target="_blank" rel="noreferrer">jsVectorMap</a>（MIT）。</p>
          </section>
          <section class="panel trend-panel">
            <div class="section-heading"><div><h2>访问趋势</h2><p class="muted">按服务器本地日期统计</p></div></div>
            <div class="trend-list">{''.join(daily_row(item, trend_max) for item in daily)}</div>
          </section>
        </section>
        <section class="panel">
          <div class="section-heading"><div><h2>文章阅读量总榜</h2><p class="muted">累计阅读量、点赞数与已通过评论数（来自 SQLite 持久统计）</p></div><span class="panel-kpi">{len(leaderboard)} 篇文章</span></div>
          <table>
            <thead><tr><th>文章标题</th><th>累计阅读</th><th>点赞</th><th>评论</th></tr></thead>
            <tbody>{leaderboard_html}</tbody>
          </table>
        </section>
        <section class="panel">
          <div class="section-heading"><div><h2>近 7 天文章访问量</h2><p class="muted">点击路径查看最近 7 天的合并访客</p></div></div>
          <table>
            <thead><tr><th>文章路径</th><th>访问</th><th>独立 IP</th><th>最近访问</th></tr></thead>
            <tbody>{''.join(article_row(row) for row in article_stats) or '<tr><td colspan="4" class="empty">暂无文章访问</td></tr>'}</tbody>
          </table>
        </section>
        <section class="panel">
          <div class="section-heading"><div><h2>最近访客</h2><p class="muted">同一 IP 仅显示一行，访问次数已汇总</p></div><span class="panel-kpi">{len(visitors)} 个 IP</span></div>
          <table>
            <thead><tr><th>最后访问</th><th>IP</th><th>位置</th><th>访问次数</th><th>最近页面</th></tr></thead>
            <tbody>{''.join(visitor_row(visitor) for visitor in visitors) or '<tr><td colspan="5" class="empty">暂无访客</td></tr>'}</tbody>
          </table>
        </section>
        <script src="/admin/assets/jsvectormap.min.js"></script>
        <script src="/admin/assets/world.js"></script>
        <script>
        (function () {{
          const data = {json_for_script(map_data)};
          const mapNode = document.getElementById('visitor-map');
          const emptyNode = document.getElementById('map-empty');
          if (!mapNode || (data.markers.length === 0 && Object.keys(data.countries).length === 0)) {{
            if (mapNode) mapNode.hidden = true;
            if (emptyNode) emptyNode.hidden = false;
            return;
          }}
          if (typeof window.jsVectorMap !== 'function') {{
            mapNode.hidden = true;
            if (emptyNode) {{ emptyNode.hidden = false; emptyNode.textContent = '地图组件加载失败，仍可查看下方访客列表。'; }}
            return;
          }}
          function renderMap() {{
            mapNode.innerHTML = '';
            var dark = document.documentElement.getAttribute('data-theme') === 'dark';
            new window.jsVectorMap({{
              selector: '#visitor-map',
              map: 'world',
              zoomButtons: true,
              zoomOnScroll: false,
              backgroundColor: 'transparent',
              markers: data.markers,
              markerStyle: {{
                initial: {{ fill: '#f9736b', stroke: dark ? '#182030' : '#ffffff', strokeWidth: 1.5, r: 5 }},
                hover: {{ fill: '#51aded', stroke: '#ffffff', strokeWidth: 2, r: 6.5 }}
              }},
              markerLabelStyle: {{ initial: {{ display: 'none' }} }},
              visualizeData: {{ scale: dark ? ['#27405d', '#51aded'] : ['#d9f0ff', '#2b86d6'], values: data.countries }},
              regionStyle: {{
                initial: {{ fill: dark ? 'rgba(92,118,150,0.34)' : 'rgba(180,204,228,0.48)', stroke: dark ? 'rgba(255,255,255,0.12)' : 'rgba(255,255,255,0.82)', strokeWidth: 0.45 }},
                hover: {{ fill: dark ? '#64c2b8' : '#51aded', fillOpacity: 0.85 }}
              }}
            }});
          }}
          renderMap();
          new MutationObserver(function(ms){{
            if (ms.some(function(m){{ return m.attributeName === 'data-theme'; }})) renderMap();
          }}).observe(document.documentElement, {{ attributes: true, attributeFilter: ['data-theme'] }});
        }})();
        </script>
        """
    head = (
        '<link rel="stylesheet" href="/admin/assets/jsvectormap.css">'
    )
    return layout("访问统计", body, head=head)


def summarize_articles(rows: list[dict[str, str]]) -> list[dict[str, object]]:
    stats: dict[str, dict[str, object]] = {}
    for row in rows:
        path = normalize_article_path(row["path"])
        item = stats.setdefault(path, {"path": path, "count": 0, "ips": set(), "last": "", "last_timestamp": -1})
        item["count"] = int(item["count"]) + 1
        item["ips"].add(row["ip"])  # type: ignore[union-attr]
        timestamp = int(row.get("_timestamp", "0"))
        if timestamp >= int(item["last_timestamp"]):
            item["last_timestamp"] = timestamp
            item["last"] = row["time"]
    result = []
    for item in stats.values():
        result.append(
            {
                "path": item["path"],
                "count": item["count"],
                "ip_count": len(item["ips"]),  # type: ignore[arg-type]
                "last": item["last"],
            }
        )
    return sorted(result, key=lambda item: int(item["count"]), reverse=True)


def summarize_visitors(rows: list[dict[str, str]]) -> list[dict[str, object]]:
    stats: dict[str, dict[str, object]] = {}
    for row in rows:
        ip = row["ip"]
        item = stats.setdefault(
            ip,
            {"ip": ip, "count": 0, "last": "", "last_path": "", "last_ua": "", "last_timestamp": -1},
        )
        item["count"] = int(item["count"]) + 1
        timestamp = int(row.get("_timestamp", "0"))
        if timestamp >= int(item["last_timestamp"]):
            item["last_timestamp"] = timestamp
            item["last"] = row["time"]
            item["last_path"] = row["path"]
            item["last_ua"] = row.get("ua", "")
    result: list[dict[str, object]] = []
    for item in stats.values():
        location = location_for_ip(str(item["ip"]))
        result.append({**item, **location})
    return sorted(result, key=lambda item: int(item["last_timestamp"]), reverse=True)


def summarize_daily(rows: list[dict[str, str]]) -> list[dict[str, object]]:
    today = dt.datetime.now().date()
    counts: dict[dt.date, int] = {}
    for row in rows:
        try:
            day = dt.datetime.fromtimestamp(int(row.get("_timestamp", "0"))).date()
        except (TypeError, ValueError, OSError):
            continue
        counts[day] = counts.get(day, 0) + 1
    return [
        {"label": (today - dt.timedelta(days=offset)).strftime("%m-%d"), "count": counts.get(today - dt.timedelta(days=offset), 0)}
        for offset in range(6, -1, -1)
    ]


def normalize_article_path(path: str) -> str:
    return path if path.endswith("/") else path + "/"


def article_page(article: str) -> str:
    rows = [
        row
        for row in parse_access_log(include_address=False)
        if normalize_article_path(row["path"]) == normalize_article_path(article)
    ]
    visitors = summarize_visitors(rows)
    return layout(
        "文章访问详情",
        f"""
        <section class="panel article-detail">
          <div class="section-heading"><div><h1>{escape(article)}</h1><p class="muted">最近 7 天访问 {len(rows)} 次，合并后独立 IP {len(visitors)} 个。</p></div><span class="retention-badge">同一 IP 已合并</span></div>
          <table>
            <thead><tr><th>最后访问</th><th>IP</th><th>位置</th><th>访问次数</th><th>User-Agent（最后一次）</th></tr></thead>
            <tbody>{''.join(article_visit_row(row) for row in visitors) or '<tr><td colspan="5" class="empty">暂无访问</td></tr>'}</tbody>
          </table>
        </section>
        """,
    )


def svg_icon(name: str) -> str:
    icons = {
        "pen": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>',
        "sliders": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/><line x1="18" y1="16" x2="22" y2="16"/></svg>',
        "chart": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="m7 14 4-4 4 4 5-6"/></svg>',
        "key": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><circle cx="7.5" cy="15.5" r="4.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3"/></svg>',
        "globe": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a14 14 0 0 1 0 18"/><path d="M12 3a14 14 0 0 0 0 18"/></svg>',
        "logout": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>',
        "sun": '<svg class="icon-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32 1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32 1.41-1.41"/></svg>',
        "moon": '<svg class="icon-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>',
        "swap": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="m16 3 4 4-4 4"/><path d="M20 7H4"/><path d="m8 21-4-4 4-4"/><path d="M4 17h16"/></svg>',
        "image": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
        "upload": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>',
        "rocket": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09Z"/><path d="m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2Z"/></svg>',
        "cloud": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9Z"/></svg>',
        "download": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>',
        "chat": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
        "server": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="7" rx="2"/><rect x="2" y="14" width="20" height="7" rx="2"/><line x1="6" y1="6.5" x2="6.01" y2="6.5"/><line x1="6" y1="17.5" x2="6.01" y2="17.5"/></svg>',
    }
    return icons.get(name, "")


def studio_status_bar() -> str:
    return f"""
        <section id="studio-status-bar" class="studio-status-bar">
          <div class="studio-status-info">
            <span id="pill-dirty" class="status-pill">检查状态...</span>
            <span id="pill-git" class="status-pill">分支 -</span>
            <span id="pill-publish" class="status-pill">主站：-</span>
            <span id="pill-sync" class="status-pill">GitHub：-</span>
          </div>
          <div class="studio-actions">
            <button id="btn-pull-github" type="button" class="btn btn-sm" title="拉取 GitHub source 分支最新改动">{svg_icon("download")}<span>拉取</span></button>
            <button id="btn-publish-main" type="button" class="btn btn-primary">{svg_icon("rocket")}<span>1. 发布主站</span></button>
            <button id="btn-sync-github" type="button" class="btn btn-sync">{svg_icon("cloud")}<span>2. 同步到 GitHub</span></button>
          </div>
        </section>
        <section id="job-drawer" class="job-drawer" hidden>
          <div class="job-drawer-head">
            <strong id="job-title">任务日志</strong>
            <button id="btn-close-job" type="button" class="btn btn-sm">收起</button>
          </div>
          <pre id="job-log" class="job-log"></pre>
        </section>
        <div id="sync-modal" class="modal-backdrop" hidden>
          <div class="modal-card" role="dialog" aria-modal="true" aria-label="同步到 GitHub">
            <h3>同步到 GitHub</h3>
            <p class="settings-desc">提交将自动附带 <code>[skip-hk]</code>，只更新 GitHub 备份与 Pages / EdgeOne，不会重复覆盖主站。</p>
            <div class="field">
              <label for="sync-commit-msg">提交说明（可选，留空自动生成）</label>
              <input id="sync-commit-msg" type="text" placeholder="例如：feat: 新增文章或调整主题配色">
            </div>
            <div class="modal-actions">
              <button id="sync-modal-cancel" type="button" class="btn">取消</button>
              <button id="sync-modal-confirm" type="button" class="btn btn-sync">{svg_icon("cloud")}<span>确认同步</span></button>
            </div>
          </div>
        </div>
    """


def write_page(csrf_token: str) -> str:
    head = f'<meta name="ori-csrf" content="{escape(csrf_token)}">'
    body = f"""
        <div id="write-page">
          {studio_status_bar()}
          <div class="studio-shell">
            <aside id="studio-sidebar" class="studio-sidebar">
              <div class="sidebar-top-actions">
                <button id="btn-new-post" type="button" class="btn btn-primary btn-sm">+ 新建</button>
                <button id="btn-upload-md" type="button" class="btn btn-sm">{svg_icon("upload")}<span>上传 .md</span></button>
                <input id="input-upload-md" type="file" accept=".md,.markdown,text/markdown" multiple hidden>
              </div>
              <input id="post-search" class="sidebar-search" type="search" placeholder="搜索标题 / 文件名 / 标签...">
              <div class="sidebar-tabs" role="tablist">
                <button type="button" class="active" data-filter="all">全部</button>
                <button type="button" data-filter="published">已发布</button>
                <button type="button" data-filter="hidden">已下架</button>
                <button type="button" data-filter="draft">草稿</button>
              </div>
              <div id="post-list" class="post-list"><div class="empty">加载文章列表...</div></div>
              <div class="drop-hint">支持拖拽多个 .md 文件到此区域</div>
              <button id="btn-open-trash" type="button" class="btn btn-sm">回收站</button>
            </aside>
            <section class="studio-main">
              <div class="title-hero">
                <input id="f-title" class="title-input" type="text" placeholder="输入文章标题...">
                <div class="meta-toggle-row">
                  <div class="studio-status-info">
                    <span id="meta-summary" class="status-pill">正式发布</span>
                    <label class="draft-toggle"><input id="f-draft" type="checkbox"> 存为草稿</label>
                  </div>
                  <button id="btn-toggle-meta" type="button" class="btn btn-sm">展开属性</button>
                </div>
              </div>

              <div id="meta-grid" class="meta-grid" hidden>
                <div class="field col-4">
                  <label for="f-filename">文件名（.md）</label>
                  <input id="f-filename" type="text" placeholder="留空自动生成 YYYY-MM-DD-标题.md">
                </div>
                <div class="field col-4">
                  <label for="f-date">发布日期</label>
                  <input id="f-date" type="text" placeholder="YYYY-MM-DD HH:MM:SS">
                </div>
                <div class="field col-4">
                  <label for="f-updated">更新日期（可选）</label>
                  <input id="f-updated" type="text" placeholder="留空则按发布日期">
                </div>
                <div class="field col-4">
                  <label for="f-categories">分类（逗号分隔）</label>
                  <input id="f-categories" type="text" placeholder="例如：项目, 嵌入式">
                </div>
                <div class="field col-4">
                  <label for="f-tags">标签（逗号分隔）</label>
                  <input id="f-tags" type="text" placeholder="例如：Linux, Hexo, Nginx">
                </div>
                <div class="field col-4">
                  <label for="f-cover">封面图床 URL（推荐 COS）</label>
                  <div class="cover-row">
                    <input id="f-cover" type="url" placeholder="https://... 留空用默认封面">
                    <img id="f-cover-thumb" class="cover-thumb" alt="封面预览" hidden>
                  </div>
                </div>
              </div>

              <div class="editor-toolbar">
                <div class="toolbar-group">
                  <button type="button" class="btn btn-sm" data-md="h2" title="二级标题">H2</button>
                  <button type="button" class="btn btn-sm" data-md="bold" title="粗体"><b>B</b></button>
                  <button type="button" class="btn btn-sm" data-md="italic" title="斜体"><i>I</i></button>
                  <button type="button" class="btn btn-sm" data-md="quote" title="引用">引用</button>
                  <button type="button" class="btn btn-sm" data-md="code" title="行内代码">`c`</button>
                  <button type="button" class="btn btn-sm" data-md="codeblock" title="代码块">代码块</button>
                  <button type="button" class="btn btn-sm" data-md="table" title="表格">表格</button>
                  <button type="button" class="btn btn-sm" data-md="link" title="链接">链接</button>
                  <button type="button" class="btn btn-sm" data-md="more" title="摘要分隔">摘要</button>
                  <button type="button" class="btn btn-sm" data-md="math" title="KaTeX 公式">公式</button>
                  <button type="button" class="btn btn-sm" data-md="mermaid" title="Mermaid 图表">图表</button>
                  <button id="btn-insert-img-url" type="button" class="btn btn-sm btn-primary">{svg_icon("image")}<span>插入图床链接</span></button>
                  <button id="btn-upload-img" type="button" class="btn btn-sm" title="可选：直接上传图片到服务器 source/images/posts/">{svg_icon("upload")}<span>传图</span></button>
                  <input id="input-upload-img" type="file" accept="image/*" hidden>
                </div>
                <div class="toolbar-group">
                  <button type="button" class="btn btn-sm btn-primary" data-view-mode="split">分栏</button>
                  <button type="button" class="btn btn-sm" data-view-mode="edit">编辑</button>
                  <button type="button" class="btn btn-sm" data-view-mode="preview">预览</button>
                </div>
              </div>

              <div id="editor-panes" class="editor-panes mode-split">
                <div class="editor-pane">
                  <textarea id="f-body" class="md-textarea" placeholder="在此输入 Markdown 正文...（支持 KaTeX 公式、Mermaid 图表、图床链接）"></textarea>
                </div>
                <div id="preview-pane" class="preview-pane" aria-label="Markdown 实时预览"></div>
              </div>

              <div class="save-bar">
                <div><span id="save-state">准备就绪</span> · <span id="word-count">0 字符</span></div>
                <div class="studio-actions">
                  <button id="btn-post-history" type="button" class="btn btn-sm" disabled>历史</button>
                  <button id="btn-hide-post" type="button" class="btn btn-sm" disabled>下架隐藏</button>
                  <button id="btn-delete-post" type="button" class="btn btn-danger btn-sm" disabled>删除文章</button>
                  <button id="btn-save-post" type="button" class="btn btn-primary">保存文章 (Ctrl+S)</button>
                </div>
              </div>
            </section>
          </div>
        </div>

        <div id="trash-modal" class="modal-backdrop" hidden>
          <div class="modal-card modal-wide" role="dialog" aria-modal="true" aria-label="文章回收站">
            <div class="section-heading">
              <h3>文章回收站</h3>
              <div class="studio-actions">
                <button id="btn-clear-trash" type="button" class="btn btn-danger btn-sm">清空回收站</button>
                <button id="trash-modal-close" type="button" class="btn btn-sm">关闭</button>
              </div>
            </div>
            <div id="trash-list" class="cm-list"><div class="empty">加载中...</div></div>
          </div>
        </div>

        <div id="history-modal" class="modal-backdrop" hidden>
          <div class="modal-card modal-wide" role="dialog" aria-modal="true" aria-label="文章 Git 历史">
            <div class="section-heading">
              <h3>文章历史记录</h3>
              <button id="history-modal-close" type="button" class="btn btn-sm">关闭</button>
            </div>
            <div id="history-list" class="cm-list"><div class="empty">加载中...</div></div>
          </div>
        </div>

        <div id="img-url-modal" class="modal-backdrop" hidden>
          <div class="modal-card" role="dialog" aria-modal="true" aria-label="插入图床图片">
            <h3>插入图床图片链接</h3>
            <div class="field">
              <label for="modal-img-url">图片 URL（腾讯云 COS 等）</label>
              <input id="modal-img-url" type="url" placeholder="https://obsidian-picturebed-...myqcloud.com/...">
            </div>
            <div class="field">
              <label for="modal-img-alt">图片描述（alt，可选）</label>
              <input id="modal-img-alt" type="text" placeholder="例如：系统架构图">
            </div>
            <div class="modal-actions">
              <button id="modal-img-cancel" type="button" class="btn">取消</button>
              <button id="modal-img-insert" type="button" class="btn btn-primary">插入</button>
            </div>
          </div>
        </div>

        <script src="{asset_url('marked.min.js')}"></script>
    """
    return layout("写作与上传", body, head=head, active="write")


def settings_page(csrf_token: str) -> str:
    head = f'<meta name="ori-csrf" content="{escape(csrf_token)}">'
    body = f"""
        <div id="settings-page">
          {studio_status_bar()}
          <section class="settings-panel">
            <div class="section-heading">
              <div>
                <h1>云端博客设置</h1>
                <p id="settings-desc" class="settings-desc">可视化编辑 Hexo、主题、菜单与网关配置；保存前自动校验并备份。</p>
              </div>
              <div class="studio-actions">
                <div class="segmented" role="tablist">
                  <button type="button" class="active" data-settings-mode="visual">可视化表单</button>
                  <button type="button" data-settings-mode="raw">高级源码</button>
                </div>
                <button id="btn-save-visual" type="button" class="btn btn-primary">保存设置 (Ctrl+S)</button>
                <button id="btn-save-setting" type="button" class="btn btn-primary" hidden>保存源码 (Ctrl+S)</button>
              </div>
            </div>

            <div id="settings-visual-pane" class="visual-settings-grid">
              <div class="vs-card">
                <h2>互动功能（主站实时生效）</h2>
                <p class="vs-hint">无需重新构建即可立即生效。镜像站（EdgeOne / GitHub Pages）保持纯静态展示。</p>
                <div class="vs-switches">
                  <label class="vs-switch"><input id="vs-views-enabled" type="checkbox"><span>启用文章阅读量统计</span></label>
                  <label class="vs-switch"><input id="vs-comments-enabled" type="checkbox"><span>启用文章评论区</span></label>
                  <label class="vs-switch"><input id="vs-comments-mod" type="checkbox"><span>评论先审后发（需在「评论」页通过）</span></label>
                </div>
                <div class="meta-grid vs-grid">
                  <div class="field col-4">
                    <label for="vs-default-accent">全站默认渐变配色</label>
                    <select id="vs-default-accent">
                      <option value="aurora">蓝绿极光（默认）</option>
                      <option value="sakura">樱粉紫霞</option>
                      <option value="sunset">日落琥珀</option>
                      <option value="glacier">冰川青柠</option>
                    </select>
                  </div>
                  <div class="field col-4">
                    <label for="vs-default-season">默认季节动态效果（仅主站）</label>
                    <select id="vs-default-season">
                      <option value="auto">自动按月份（当前冬季飘雪）</option>
                      <option value="winter">冬 · 飘雪</option>
                      <option value="spring">春 · 樱花</option>
                      <option value="summer">夏 · 萤火</option>
                      <option value="autumn">秋 · 枫叶</option>
                      <option value="off">关闭</option>
                    </select>
                  </div>
                </div>
              </div>

              <div class="vs-card">
                <h2>Hexo 站点设置（_config.yml）</h2>
                <div class="meta-grid vs-grid">
                  <div class="field col-6"><label for="vs-h-title">站点标题</label><input id="vs-h-title" type="text"></div>
                  <div class="field col-6"><label for="vs-h-subtitle">副标题</label><input id="vs-h-subtitle" type="text"></div>
                  <div class="field col-4"><label for="vs-h-author">作者名</label><input id="vs-h-author" type="text"></div>
                  <div class="field col-4"><label for="vs-h-lang">站点语言</label><input id="vs-h-lang" type="text" placeholder="zh-CN"></div>
                  <div class="field col-4"><label for="vs-h-perpage">每页文章数</label><input id="vs-h-perpage" type="number" min="1" max="50"></div>
                  <div class="field col-4">
                    <label for="vs-h-order">主页排序</label>
                    <select id="vs-h-order"><option value="-date">按日期倒序</option><option value="date">按日期正序</option><option value="-updated">按更新时间倒序</option></select>
                  </div>
                  <div class="field col-4">
                    <label for="vs-h-updated">更新日期来源</label>
                    <select id="vs-h-updated"><option value="date">Front Matter 日期 (推荐)</option><option value="mtime">文件修改时间</option><option value="empty">不显示</option></select>
                  </div>
                  <div class="field col-4"><label for="vs-h-defcat">默认分类</label><input id="vs-h-defcat" type="text"></div>
                  <div class="field col-12"><label for="vs-h-desc">站点简介（支持 HTML 社交图标）</label><textarea id="vs-h-desc" class="vs-small-ta" rows="2"></textarea></div>
                  <div class="field col-12"><label class="vs-switch"><input id="vs-h-drafts" type="checkbox"><span>构建时同时渲染草稿文章（render_drafts）</span></label></div>
                </div>
              </div>

              <div class="vs-card">
                <h2>主题视觉（_config.kratos-rebirth.yml）</h2>
                <div class="meta-grid vs-grid">
                  <div class="field col-6"><label for="vs-t-avatar">头像路径 / 图床 URL</label><input id="vs-t-avatar" type="text"></div>
                  <div class="field col-6"><label for="vs-t-favicon">网站图标 Favicon</label><input id="vs-t-favicon" type="text"></div>
                  <div class="field col-6"><label for="vs-t-banner-l">浅色 Banner</label><input id="vs-t-banner-l" type="text"></div>
                  <div class="field col-6"><label for="vs-t-banner-d">深色 Banner</label><input id="vs-t-banner-d" type="text"></div>
                  <div class="field col-6"><label for="vs-t-bg-l">浅色背景壁纸</label><input id="vs-t-bg-l" type="text"></div>
                  <div class="field col-6"><label for="vs-t-bg-d">深色背景壁纸</label><input id="vs-t-bg-d" type="text"></div>
                  <div class="field col-6"><label for="vs-t-defcover">默认文章封面</label><input id="vs-t-defcover" type="text"></div>
                  <div class="field col-3"><label for="vs-t-uptime">建站起始时间</label><input id="vs-t-uptime" type="text" placeholder="2025/04/14 00:00:00"></div>
                  <div class="field col-3"><label for="vs-t-uptext">运行文案</label><input id="vs-t-uptext" type="text"></div>
                  <div class="field col-12"><label class="vs-switch"><input id="vs-t-autohide" type="checkbox"><span>向下滚动时自动隐藏顶部 Dock</span></label></div>
                  <div class="field col-12">
                    <label>侧边栏组件显示（勾选启用）</label>
                    <div id="vs-widgets" class="vs-chip-row"></div>
                  </div>
                </div>
              </div>

              <div class="vs-card">
                <div class="section-heading">
                  <h2>顶部导航菜单</h2>
                  <button id="btn-add-nav" type="button" class="btn btn-sm">+ 添加菜单项</button>
                </div>
                <div id="vs-nav-list" class="vs-nav-list"></div>
              </div>

              <div class="vs-card">
                <h2>网关与多线路（hk_deploy.config.json）</h2>
                <div class="meta-grid vs-grid">
                  <div class="field col-6"><label for="vs-g-public">主站地址</label><input id="vs-g-public" type="url"></div>
                  <div class="field col-6"><label for="vs-g-path">主站挂载路径</label><input id="vs-g-path" type="text" placeholder="/blog/"></div>
                  <div class="field col-6"><label for="vs-g-edge">CDN 备用线路（EdgeOne）</label><input id="vs-g-edge" type="url"></div>
                  <div class="field col-6"><label for="vs-g-gh">备用镜像（GitHub Pages）</label><input id="vs-g-gh" type="url"></div>
                  <div class="field col-6"><label for="vs-g-domain">主站域名</label><input id="vs-g-domain" type="text"></div>
                </div>
              </div>
            </div>

            <div id="settings-raw-pane" hidden>
              <div id="settings-tabs" class="settings-tabs"></div>
              <textarea id="settings-editor" class="settings-textarea" spellcheck="false" style="margin-top:12px;"></textarea>
            </div>

            <div class="save-bar">
              <span id="settings-save-state">加载配置中...</span>
              <span>互动开关立即生效；站点/主题/网关设置保存后点「1. 发布主站」生效，再点「2. 同步到 GitHub」备份。</span>
            </div>
          </section>
        </div>
    """
    return layout("云端设置", body, head=head, active="settings")


def server_page(csrf_token: str) -> str:
    head = f'<meta name="ori-csrf" content="{escape(csrf_token)}">'
    body = """
        <div id="server-page">
          <section class="studio-status-bar">
            <div class="studio-status-info">
              <span id="srv-host" class="status-pill ok">加载主机信息...</span>
              <span id="srv-uptime" class="status-pill">运行时间：-</span>
              <span id="srv-load" class="status-pill">负载：-</span>
            </div>
            <div class="studio-actions">
              <a href="/admin/api/backup" class="btn btn-sm">下载数据备份</a>
              <label class="vs-switch"><input id="srv-auto" type="checkbox" checked><span>每 5 秒自动刷新</span></label>
              <button id="srv-refresh" type="button" class="btn btn-primary btn-sm">立即刷新</button>
            </div>
          </section>

          <section class="srv-grid">
            <div class="vs-card srv-gauge-card">
              <div class="srv-card-head"><h2>CPU 使用率</h2><strong id="srv-cpu-pct">--%</strong></div>
              <div class="srv-bar"><i id="srv-cpu-bar"></i></div>
              <p id="srv-cpu-sub" class="vs-hint">- 核 CPU</p>
            </div>
            <div class="vs-card srv-gauge-card">
              <div class="srv-card-head"><h2>内存 (RAM)</h2><strong id="srv-mem-pct">--%</strong></div>
              <div class="srv-bar"><i id="srv-mem-bar"></i></div>
              <p id="srv-mem-sub" class="vs-hint">- / - MB</p>
            </div>
            <div class="vs-card srv-gauge-card">
              <div class="srv-card-head"><h2>Swap 交换空间</h2><strong id="srv-swap-pct">--%</strong></div>
              <div class="srv-bar"><i id="srv-swap-bar"></i></div>
              <p id="srv-swap-sub" class="vs-hint">- / - MB</p>
            </div>
            <div class="vs-card srv-gauge-card">
              <div class="srv-card-head"><h2>根分区磁盘</h2><strong id="srv-disk-pct">--%</strong></div>
              <div class="srv-bar"><i id="srv-disk-bar"></i></div>
              <p id="srv-disk-sub" class="vs-hint">- / - GB</p>
            </div>
          </section>

          <section class="srv-detail-grid">
            <div class="vs-card">
              <h2>核心服务状态</h2>
              <div id="srv-services" class="srv-list"><div class="empty">读取中...</div></div>
            </div>
            <div class="vs-card">
              <h2>证书、网络与博客数据</h2>
              <div id="srv-info" class="srv-list"><div class="empty">读取中...</div></div>
            </div>
          </section>
          <p id="srv-time" class="muted" style="margin:12px 4px 0;font-size:12px;"></p>
        </div>
    """
    return layout("服务器状态", body, head=head, active="server")


def comments_page(csrf_token: str) -> str:
    head = f'<meta name="ori-csrf" content="{escape(csrf_token)}">'
    body = f"""
        <div id="comments-page">
          <section class="studio-status-bar">
            <div class="studio-status-info">
              <label class="vs-switch"><input id="cm-views-enabled" type="checkbox"><span>阅读量统计</span></label>
              <label class="vs-switch"><input id="cm-comments-enabled" type="checkbox"><span>评论区开关</span></label>
              <label class="vs-switch"><input id="cm-comments-mod" type="checkbox"><span>先审后发</span></label>
            </div>
            <div class="studio-actions">
              <div class="segmented" id="cm-filters">
                <button type="button" class="active" data-status="all">全部</button>
                <button type="button" data-status="pending">待审核</button>
                <button type="button" data-status="approved">已通过</button>
                <button type="button" data-status="hidden">已隐藏</button>
              </div>
            </div>
          </section>
          <section class="settings-panel">
            <div class="section-heading">
              <div>
                <h1>评论管理</h1>
                <p class="settings-desc">仅在主站（blog.orixx.xyz）接收与展示评论；镜像站保持纯静态展示。</p>
              </div>
              <span id="cm-count" class="status-pill">0 条</span>
            </div>
            <div id="cm-list" class="cm-list"><div class="empty">加载评论中...</div></div>
          </section>
        </div>
    """
    return layout("评论管理", body, head=head, active="comments")


def login_page(message: str = "") -> str:
    alert = f'<p class="alert">{escape(message)}</p>' if message else ""
    return base_page(
        "后台登录",
        f"""
        <main class="login">
          <button type="button" class="login-theme-btn" data-theme-toggle aria-label="切换主题" title="切换深浅玻璃">
            {svg_icon("sun")}{svg_icon("moon")}
          </button>
          <div class="login-card">
            <div class="login-avatar"><img src="/blog/images/theme/头像.jpg" alt="ORI2333"></div>
            <h1>ORI Studio</h1>
            <p class="login-sub">云端写作 · 设置中心 · 访问统计</p>
            <form method="post" action="/admin/login">
              {alert}
              <label>账号<input name="username" value="admin" autocomplete="username"></label>
              <label>密码<input name="password" type="password" placeholder="请输入后台密码" autocomplete="current-password"></label>
              <button type="submit">进入控制台</button>
            </form>
            <a class="login-back" href="/blog/">← 返回博客主站</a>
          </div>
        </main>
        <script>
        (function(){{
          var KEY='ori_blog_admin_theme';
          function apply(t){{
            document.documentElement.setAttribute('data-theme', t);
            localStorage.setItem(KEY, t);
            document.querySelectorAll('[data-theme-toggle]').forEach(function(b){{
              var s=b.querySelector('.icon-sun'), m=b.querySelector('.icon-moon');
              if(s&&m){{ s.style.display=t==='dark'?'block':'none'; m.style.display=t==='dark'?'none':'block'; }}
            }});
          }}
          var init=localStorage.getItem(KEY)||(matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light');
          apply(init);
          document.querySelectorAll('[data-theme-toggle]').forEach(function(b){{
            b.addEventListener('click',function(){{ apply(document.documentElement.getAttribute('data-theme')==='dark'?'light':'dark'); }});
          }});
        }})();
        </script>
        """,
    )


def password_page(message: str = "", csrf_token: str = "") -> str:
    alert = f'<p class="alert ok">{escape(message)}</p>' if message else ""
    return layout(
        "修改密码",
        f"""
        <section class="panel narrow">
          <p class="eyebrow">SECURITY</p>
          <h1>修改后台密码</h1>
          <p class="muted" style="margin:0 0 16px;">密码至少 10 位，修改后当前会话会失效，请重新登录。</p>
          {alert}
          <form method="post" action="/admin/password">
            <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
            <label>旧密码<input name="old_password" type="password" autocomplete="current-password"></label>
            <label>新密码<input name="new_password" type="password" autocomplete="new-password"></label>
            <label>确认新密码<input name="confirm_password" type="password" autocomplete="new-password"></label>
            <button type="submit">保存新密码</button>
          </form>
        </section>
        """,
        active="password",
        csrf_token=csrf_token,
    )


_ASSET_VER_CACHE: dict[str, str] = {}


def asset_url(name: str) -> str:
    ver = _ASSET_VER_CACHE.get(name)
    if not ver:
        try:
            ver = hashlib.sha256((ADMIN_ASSETS_DIR / name).read_bytes()).hexdigest()[:10]
        except OSError:
            ver = "1"
        _ASSET_VER_CACHE[name] = ver
    return f"/admin/assets/{name}?v={ver}"


def layout(title: str, body: str, head: str = "", active: str = "stats", csrf_token: str = "") -> str:
    def cls(name: str) -> str:
        return "dock-item active" if active == name else "dock-item"
    if not csrf_token:
        m = re.search(r'name="ori-csrf"\s+content="([^"]*)"', head or "")
        if m:
            csrf_token = m.group(1)

    return base_page(
        title,
        f"""
        <header class="ori-topbar">
          <div class="ori-topbar-inner">
            <a class="ori-brand" href="/admin/write">
              <div class="ori-avatar-ring"><img src="/blog/images/theme/头像.jpg" alt="ORI2333"></div>
              <div class="ori-brand-text">
                <strong>ORI Studio</strong>
                <span>{escape(title)}</span>
              </div>
            </a>
            <div class="ori-topbar-right">
              <span id="ori-top-sync-badge" class="ori-top-pill" hidden></span>
              <span class="ori-top-pill ori-top-page-tag">{escape(title)}</span>
              <button type="button" class="ori-top-pill" data-theme-toggle aria-label="切换主题" title="切换深浅玻璃">
                {svg_icon("sun")}{svg_icon("moon")}
              </button>
            </div>
          </div>
        </header>
        <main class="ori-main">{body}</main>
        <nav class="ori-dock-wrap" aria-label="后台导航 Dock">
          <div class="ori-dock">
            <a class="{cls('write')}" href="/admin/write" aria-label="写作与上传">{svg_icon("pen")}<span class="dock-tip">写作</span></a>
            <a class="{cls('comments')}" href="/admin/comments" aria-label="评论管理">{svg_icon("chat")}<span class="dock-tip">评论</span></a>
            <a class="{cls('settings')}" href="/admin/settings" aria-label="云端设置">{svg_icon("sliders")}<span class="dock-tip">设置</span></a>
            <a class="{cls('stats')}" href="/admin/" aria-label="访问统计">{svg_icon("chart")}<span class="dock-tip">统计</span></a>
            <a class="{cls('server')}" href="/admin/server" aria-label="服务器状态">{svg_icon("server")}<span class="dock-tip">服务器</span></a>
            <a class="{cls('password')}" href="/admin/password" aria-label="修改密码">{svg_icon("key")}<span class="dock-tip">密码</span></a>
            <span class="dock-sep" aria-hidden="true"></span>
            <button type="button" class="dock-item dock-side-btn" data-dock-side-toggle aria-label="切换 Dock 左右位置">{svg_icon("swap")}<span class="dock-tip">移到右侧</span></button>
            <a class="dock-item" href="/blog/" target="_blank" rel="noreferrer" aria-label="查看主站">{svg_icon("globe")}<span class="dock-tip">主站</span></a>
            <button type="button" class="dock-item" data-theme-toggle aria-label="切换深浅模式">{svg_icon("sun")}{svg_icon("moon")}<span class="dock-tip">主题</span></button>
            <form class="dock-form" method="post" action="/admin/logout">
              <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
              <button type="submit" class="dock-item danger" aria-label="退出登录">{svg_icon("logout")}<span class="dock-tip">退出</span></button>
            </form>
          </div>
        </nav>
        <script src="{asset_url('studio.js')}"></script>
        """,
        head=head,
    )


def base_page(title: str, body: str, head: str = "") -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex,nofollow">
  <title>{escape(title)} - ORI Studio</title>
  <link rel="icon" href="/blog/images/theme/头像.jpg">
  <script>(function(){{try{{var t=localStorage.getItem('ori_blog_admin_theme');if(!t)t=matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light';document.documentElement.setAttribute('data-theme',t);var s=localStorage.getItem('ori_blog_admin_dock_side')||'left';document.documentElement.setAttribute('data-dock-side',s==='right'?'right':'left');}}catch(e){{}}}})();</script>
  <link rel="stylesheet" href="{asset_url('studio.css')}">
  {head}
</head>
<body>{body}</body>
</html>"""
def json_for_script(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def daily_row(item: dict[str, object], maximum: int) -> str:
    count = int(item["count"])
    width = min(100, max(2, count * 100 // max(1, maximum)))
    return f'<div class="trend-row"><span>{escape(item["label"])}</span><span class="trend-bar"><i style="width:{width}%"></i></span><b class="trend-count">{count}</b></div>'


def visitor_row(row: dict[str, object]) -> str:
    return (
        "<tr>"
        f"<td>{escape(row['last'])}</td>"
        f"<td>{escape(row['ip'])}</td>"
        f"<td>{escape(row['address'])}</td>"
        f"<td><strong>{row['count']}</strong></td>"
        f'<td class="path">{escape(row["last_path"])}</td>'
        "</tr>"
    )


def article_visit_row(row: dict[str, object]) -> str:
    return (
        "<tr>"
        f"<td>{escape(row['last'])}</td>"
        f"<td>{escape(row['ip'])}</td>"
        f"<td>{escape(row['address'])}</td>"
        f"<td><strong>{row['count']}</strong></td>"
        f'<td class="ua">{escape(row["last_ua"])}</td>'
        "</tr>"
    )


def escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def article_row(row: dict[str, object]) -> str:
    path = str(row["path"])
    link = "/admin/article?path=" + urllib.parse.quote(path, safe="")
    return (
        "<tr>"
        f'<td class="path"><a href="{escape(link)}">{escape(path)}</a></td>'
        f"<td>{row['count']}</td>"
        f"<td>{row['ip_count']}</td>"
        f"<td>{escape(str(row['last']))}</td>"
        "</tr>"
    )


if __name__ == "__main__":
    raise SystemExit(main())


