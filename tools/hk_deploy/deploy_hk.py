from __future__ import annotations

import json
import os
import html
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = Path(__file__).with_name("hk_deploy.config.json")
HEXO_HK_CONFIG_PATH = Path(__file__).with_name("_config.hk.yml")


def main() -> int:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    apply_env_overrides(cfg)
    validate_config(cfg)
    public_dir = REPO_ROOT / "public"

    npm = npm_executable()
    run([npm, "run", "clean"])
    run([hexo_executable(), "--config", f"_config.yml,{relative_to_repo(HEXO_HK_CONFIG_PATH)}", "generate"])
    rewrite_hk_asset_paths(public_dir, str(cfg.get("hkBlogPath", "/blog/")))
    write_share_map(public_dir, str(cfg.get("hkBlogPath", "/blog/")))
    write_gateway_page(cfg, public_dir)
    write_root_verification_files(cfg, public_dir)
    write_robots_txt(public_dir)

    remote = remote_target(cfg)
    ssh_base = ssh_command(cfg)
    if os.environ.get("HK_PULL_MODE") == "true":
        publish_pull_bundle()
        run([*ssh_base, remote, remote_pull_script(cfg)])
    else:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "ori2333-blog.tar.gz"
            make_archive(public_dir, archive)
            run([*ssh_base, remote, remote_prepare_script(cfg)])
            upload_archive(ssh_base, remote, archive, cfg)
            run([*ssh_base, remote, remote_extract_script(cfg)])
    deploy_admin_service(ssh_base, remote)

    print(f"Deployed to {public_url(cfg)}")
    return 0


def publish_pull_bundle() -> None:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    branch = os.environ.get("HK_PULL_BRANCH", "hk-deploy").strip()
    if not token or not repository or not branch:
        raise RuntimeError("HK_PULL_MODE requires GITHUB_TOKEN, GITHUB_REPOSITORY and HK_PULL_BRANCH.")

    public_dir = REPO_ROOT / "public"
    with tempfile.TemporaryDirectory() as tmp:
        bundle_dir = Path(tmp) / "bundle"
        remote_url = f"https://x-access-token:{token}@github.com/{repository}.git"
        git_env = os.environ.copy()
        git_env["GIT_TERMINAL_PROMPT"] = "0"
        subprocess.run(
            ["git", "init", "--initial-branch", branch, str(bundle_dir)],
            cwd=REPO_ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        shutil.copytree(public_dir, bundle_dir, dirs_exist_ok=True)
        subprocess.run(["git", "-C", str(bundle_dir), "add", "-A"], check=True)
        subprocess.run(
            ["git", "-C", str(bundle_dir), "-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com", "commit", "-m", "deploy: update Hong Kong bundle"],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(["git", "-C", str(bundle_dir), "remote", "add", "origin", remote_url], check=True)
        subprocess.run(
            ["git", "-C", str(bundle_dir), "push", "--force", "origin", branch],
            env=git_env,
            check=True,
            stdout=subprocess.DEVNULL,
        )


def validate_config(cfg: dict) -> None:
    server_name = str(cfg.get("nginxServerName", "")).strip()
    public_url_value = str(cfg.get("publicUrl", "")).strip()
    if not server_name or "REPLACE_WITH_YOUR_DOMAIN" in server_name or server_name == "_":
        raise RuntimeError("请先把 tools/hk_deploy/hk_deploy.config.json 里的 nginxServerName 改成真实域名。")
    if "REPLACE_WITH_YOUR_DOMAIN" in public_url_value:
        raise RuntimeError("请先把 tools/hk_deploy/hk_deploy.config.json 里的 publicUrl 改成真实访问地址。")


def apply_env_overrides(cfg: dict) -> None:
    env_map = {
        "HK_HOST": "host",
        "HK_PORT": "port",
        "HK_USER": "user",
        "HK_REMOTE_ROOT": "remoteRoot",
        "HK_REMOTE_TMP": "remoteTmp",
        "HK_PUBLIC_URL": "publicUrl",
        "HK_BLOG_PATH": "hkBlogPath",
    }
    for env_name, key in env_map.items():
        value = os.environ.get(env_name)
        if value:
            cfg[key] = int(value) if key == "port" else value

    key_path = os.environ.get("HK_SSH_KEY_PATH")
    if key_path:
        key_path = str(Path(key_path).expanduser())
        cfg["sshOptions"] = [
            "-i",
            key_path,
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=20",
            "-o",
            "ConnectionAttempts=1",
            "-o",
            "IPQoS=throughput",
            "-o",
            "Compression=no",
            "-o",
            "ServerAliveInterval=10",
            "-o",
            "ServerAliveCountMax=3",
            "-o",
            "StrictHostKeyChecking=accept-new",
        ]

def upload_archive(ssh_base: list[str], remote: str, archive: Path, cfg: dict) -> None:
    remote_tmp = str(cfg["remoteTmp"])
    upload_attempts = int(cfg.get("uploadAttempts", 3))
    archive_size = archive.stat().st_size
    rsync = shutil.which("rsync")
    if rsync:
        upload_command = [
            rsync,
            "--partial",
            "--append-verify",
            "--timeout=30",
            "-e",
            " ".join(ssh_base),
            str(archive),
            f"{remote}:{remote_tmp}",
        ]
    else:
        upload_command = [
            *ssh_base,
            remote,
            f"cat > {shell_quote(remote_tmp)}",
        ]
    verify_command = [
        *ssh_base,
        remote,
        f'test "$(wc -c < {shell_quote(remote_tmp)})" -eq {archive_size} && tar -tzf {shell_quote(remote_tmp)} >/dev/null',
    ]
    last_error: subprocess.CalledProcessError | None = None

    for attempt in range(1, upload_attempts + 1):
        if rsync:
            print(
                "$ "
                + " ".join(upload_command)
                + f" ({archive_size} bytes, attempt {attempt}/{upload_attempts})"
            )
            upload_result = subprocess.run(upload_command, cwd=REPO_ROOT)
        else:
            print(
                "$ "
                + " ".join(upload_command)
                + f" < {archive} ({archive_size} bytes, attempt {attempt}/{upload_attempts})"
            )
            with archive.open("rb") as handle:
                upload_result = subprocess.run(
                    upload_command,
                    cwd=REPO_ROOT,
                    stdin=handle,
                )
        if upload_result.returncode != 0:
            last_error = subprocess.CalledProcessError(upload_result.returncode, upload_command)
        else:
            print("$ " + " ".join(verify_command))
            verify_result = subprocess.run(verify_command, cwd=REPO_ROOT)
            if verify_result.returncode == 0:
                return
            last_error = subprocess.CalledProcessError(verify_result.returncode, verify_command)

        if attempt < upload_attempts:
            print("Upload failed or archive verification failed; retrying...")

    if last_error:
        raise last_error
    raise RuntimeError("Archive upload failed before starting.")



def public_url(cfg: dict) -> str:
    value = str(cfg.get("publicUrl", "")).strip()
    if value:
        return value
    scheme = "http"
    port = int(cfg.get("nginxListen", 80))
    suffix = "" if port in (80, 443) else f":{port}"
    return f"{scheme}://{cfg['nginxServerName']}{suffix}/"


def run(command: list[str], stdin_path: Path | None = None) -> None:
    print("$ " + " ".join(command))
    if stdin_path is None:
        subprocess.run(command, cwd=REPO_ROOT, check=True)
        return
    with stdin_path.open("rb") as handle:
        subprocess.run(command, cwd=REPO_ROOT, check=True, stdin=handle)




def npm_executable() -> str:
    found = shutil.which("npm.cmd") or shutil.which("npm")
    if found:
        return found

    candidates = [
        Path(os.environ.get("ProgramFiles", "")) / "nodejs" / "npm.cmd",
        Path(os.environ.get("ProgramFiles(x86)", "")) / "nodejs" / "npm.cmd",
        Path("E:/Program Files/nodejs/npm.cmd"),
        Path("D:/Program Files/nodejs/npm.cmd"),
        Path("C:/Program Files/nodejs/npm.cmd"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)

    raise RuntimeError("找不到 npm。请确认 Node.js 已安装，或把 npm.cmd 加入 PATH。")

def deploy_admin_service(ssh_base: list[str], remote: str) -> None:
    admin_source = REPO_ROOT / "tools" / "hk_deploy"
    remote_dir = "/opt/ori-blog-admin"
    py_files = ["admin_server.py", "admin_studio.py", "backup_blog.py"]
    with tempfile.TemporaryDirectory() as tmp:
        bundle = Path(tmp) / "admin_bundle"
        bundle.mkdir()
        for name in py_files:
            shutil.copy2(admin_source / name, bundle / name)
        shutil.copytree(admin_source / "admin_assets", bundle / "admin_assets")
        archive = Path(tmp) / "ori-blog-admin.tar.gz"
        with tarfile.open(archive, "w:gz") as handle:
            for name in py_files:
                handle.add(bundle / name, arcname=name)
            handle.add(bundle / "admin_assets", arcname="admin_assets")
        remote_archive = "/tmp/ori-blog-admin.tar.gz"
        run([*ssh_base, remote, f"mkdir -p {shell_quote(remote_dir)}; cat > {shell_quote(remote_archive)}"], stdin_path=archive)
        copy_py = " && ".join(
            f"cp {shell_quote(remote_dir + '.next/' + name)} {shell_quote(remote_dir + '/' + name)}"
            for name in py_files
        )
        compile_py = " ".join(shell_quote(remote_dir + "/" + name) for name in py_files)
        run([*ssh_base, remote, f"set -e; rm -rf {shell_quote(remote_dir + '.next')}; mkdir -p {shell_quote(remote_dir + '.next')}; tar -xzf {shell_quote(remote_archive)} -C {shell_quote(remote_dir + '.next')}; {copy_py}; rm -rf {shell_quote(remote_dir + '/admin_assets')}; mv {shell_quote(remote_dir + '.next/admin_assets')} {shell_quote(remote_dir + '/admin_assets')}; rm -rf {shell_quote(remote_dir + '.next')}; chmod 644 {compile_py} {shell_quote(remote_dir + '/admin_assets')}/*; python3 -m py_compile {compile_py}; systemctl restart ori-blog-admin.service; rm -f {shell_quote(remote_archive)}"])


def hexo_executable() -> str:
    suffix = ".cmd" if sys.platform.startswith("win") else ""
    candidate = REPO_ROOT / "node_modules" / ".bin" / f"hexo{suffix}"
    if candidate.exists():
        return str(candidate)
    found = shutil.which(f"hexo{suffix}") or shutil.which("hexo")
    if found:
        return found
    raise RuntimeError("找不到 Hexo。请先运行 npm install。")


def relative_to_repo(path: Path) -> str:
    return path.resolve().relative_to(REPO_ROOT).as_posix()


def _latest_post_summary(public_dir: Path, hk_blog_path: str) -> tuple[int, dict[str, str] | None]:
    blog_dir = public_dir / hk_blog_path.strip("/")
    share_map_path = public_dir / "share-map.json"
    count = 0
    if share_map_path.exists():
        try:
            sm = json.loads(share_map_path.read_text(encoding="utf-8"))
            count = len((sm.get("posts") or {}))
        except Exception:
            count = 0
    latest: tuple[str, dict[str, str]] | None = None
    if blog_dir.exists():
        for idx in blog_dir.glob("s/*/index.html"):
            try:
                content = idx.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            pub_m = re.search(r'<meta\s+[^>]*property=["\']article:published_time["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
            pub_date = pub_m.group(1).strip() if pub_m else ""
            title = extract_html_meta(content, "og:title") or ""
            rel = "/" + idx.parent.relative_to(blog_dir).as_posix().strip("/") + "/"
            if not title:
                continue
            if latest is None or pub_date > latest[0]:
                latest = (pub_date, {"title": title, "href": hk_blog_path.rstrip("/") + rel, "date": pub_date[:10]})
    return count, (latest[1] if latest else None)


def write_gateway_page(cfg: dict, public_dir: Path) -> None:
    public_dir.mkdir(parents=True, exist_ok=True)
    index_path = public_dir / "index.html"
    public_url_value = str(cfg.get("publicUrl", "https://blog.orixx.xyz/")).rstrip("/") + "/"
    hk_blog_path = normalized_path(str(cfg.get("hkBlogPath", "/blog/")))
    hk_blog_url = public_url_value.rstrip("/") + hk_blog_path
    edge_url = str(cfg["edgeOneUrl"])
    github_url = str(cfg["githubPagesUrl"])
    post_count, latest_post = _latest_post_summary(public_dir, hk_blog_path)
    index_path.write_text(
        gateway_html(
            edge_url=edge_url,
            hk_url=hk_blog_url,
            github_url=github_url,
            hk_blog_path=hk_blog_path,
            canonical_url=public_url_value,
            post_count=post_count,
            latest_post=latest_post,
        ),
        encoding="utf-8",
    )


def write_root_verification_files(cfg: dict, public_dir: Path) -> None:
    public_dir.mkdir(parents=True, exist_ok=True)
    for item in cfg.get("rootVerificationFiles", []):
        name = str(item.get("name", "")).strip()
        content = str(item.get("content", ""))
        if not name or "/" in name or "\\" in name:
            raise RuntimeError(f"Invalid root verification file name: {name!r}")
        (public_dir / name).write_text(content, encoding="utf-8")


def write_robots_txt(public_dir: Path) -> None:
    """把 source/robots.txt 放到打包根目录。

    香港构建的输出目录是 public/blog，所以 source/robots.txt 只会落在
    /blog/robots.txt；爬虫只读域名根上的 /robots.txt，这里再写一份到根。
    """
    source = REPO_ROOT / "source" / "robots.txt"
    if not source.exists():
        raise RuntimeError(f"Missing {source}")
    (public_dir / "robots.txt").write_text(source.read_text(encoding="utf-8"), encoding="utf-8")


def normalized_path(value: str) -> str:
    value = "/" + value.strip("/")
    return value + "/"


def rewrite_hk_asset_paths(public_dir: Path, blog_path: str) -> None:
    blog_path = normalized_path(blog_path).rstrip("/")
    blog_public_dir = public_dir / blog_path.strip("/")
    if not blog_public_dir.exists():
        raise RuntimeError(f"Missing HK blog output: {blog_public_dir}")

    replacements = {
        'href="/images/': f'href="{blog_path}/images/',
        'src="/images/': f'src="{blog_path}/images/',
        'url(/images/': f'url({blog_path}/images/',
        "url('/images/": f"url('{blog_path}/images/",
        'url("/images/': f'url("{blog_path}/images/',
        'href="/icons/': f'href="{blog_path}/icons/',
        'src="/icons/': f'src="{blog_path}/icons/',
        'url(/icons/': f'url({blog_path}/icons/',
        "url('/icons/": f"url('{blog_path}/icons/",
        'url("/icons/': f'url("{blog_path}/icons/',
        'href="/js/': f'href="{blog_path}/js/',
        'src="/js/': f'src="{blog_path}/js/',
    }
    for path in blog_public_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".html", ".css", ".js", ".json"}:
            continue
        content = path.read_text(encoding="utf-8", errors="ignore")
        updated = content
        for old, new in replacements.items():
            updated = updated.replace(old, new)
        if updated != content:
            path.write_text(updated, encoding="utf-8")


def write_share_map(public_dir: Path, blog_path: str) -> None:
    blog_path = normalized_path(blog_path).rstrip("/")
    blog_public_dir = public_dir / blog_path.strip("/")
    if not blog_public_dir.exists():
        raise RuntimeError(f"Missing HK blog output: {blog_public_dir}")

    posts: dict[str, dict[str, str]] = {}
    for index_path in sorted(blog_public_dir.glob("s/*/index.html")):
        rel_dir = index_path.parent.relative_to(blog_public_dir).as_posix()
        path = "/" + rel_dir.strip("/") + "/"
        match = re.fullmatch(r"/s/([0-9a-z]+)/", path, re.IGNORECASE)
        if not match:
            continue
        content = index_path.read_text(encoding="utf-8", errors="ignore")
        title = extract_html_meta(content, "og:title") or title_from_path(path)
        posts[match.group(1).lower()] = {
            "path": path,
            "title": title,
        }

    (public_dir / "share-map.json").write_text(
        json.dumps({"version": 1, "posts": posts}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def extract_html_meta(content: str, property_name: str) -> str:
    pattern = re.compile(
        r'<meta\s+[^>]*property=["\']'
        + re.escape(property_name)
        + r'["\'][^>]*content=["\']([^"\']+)["\'][^>]*>',
        re.IGNORECASE,
    )
    match = pattern.search(content)
    return html.unescape(match.group(1)).strip() if match else ""


def title_from_path(path: str) -> str:
    name = path.strip("/").split("/")[-1] if path.strip("/") else ""
    name = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name)
    return name or "ORI2333's Blog"




def gateway_html(edge_url: str, hk_url: str, github_url: str, hk_blog_path: str, canonical_url: str, post_count: int = 0, latest_post: dict[str, str] | None = None) -> str:
    avatar_path = f"{hk_blog_path}images/theme/头像.jpg"
    dark_bg_path = f"{hk_blog_path}images/theme/bg-dark.webp"
    light_bg_avif = f"{hk_blog_path}images/theme/bg-light.avif?v=20261018"
    light_bg_webp = f"{hk_blog_path}images/theme/bg-light.webp?v=20261018"
    font_path = f"{hk_blog_path}images/theme/noto-sans-sc-900.woff2"
    primary = {
        "key": "hk",
        "title_zh": "稳定访问",
        "title_en": "Stable Access",
        "label_zh": "主路由",
        "label_en": "Primary Route",
        "cta_zh": "进入博客",
        "cta_en": "Enter Blog",
        "href": hk_url,
        "meta": "blog.orixx.xyz/blog/",
        "open_zh": "稳定访问",
        "open_en": "Stable Access",
    }
    backups = [
        {
            "key": "edge",
            "title_zh": "CDN优化线路",
            "title_en": "CDN Route",
            "label_zh": "备用路线",
            "label_en": "Backup Route",
            "href": edge_url,
            "meta": "orizhen.xyz",
            "open_zh": "CDN优化线路",
            "open_en": "CDN Route",
        },
        {
            "key": "github",
            "title_zh": "备用镜像",
            "title_en": "Backup Mirror",
            "label_zh": "备用路线",
            "label_en": "Backup Route",
            "href": github_url,
            "meta": "ori2333.github.io",
            "open_zh": "备用镜像",
            "open_en": "Backup Mirror",
        },
    ]
    if latest_post:
        latest_html = (
            f'<a class="latest-strip" href="{html.escape(latest_post["href"], quote=True)}">'
            '<span class="latest-dot" aria-hidden="true"></span>'
            '<span class="latest-tag">NEW</span>'
            f'<span class="latest-title">{html.escape(latest_post["title"])}</span>'
            f'<span class="latest-date">{html.escape(latest_post.get("date", ""))}</span>'
            '<span aria-hidden="true">→</span></a>'
        )
    else:
        latest_html = ""
    backup_html = "\n".join(gateway_backup_card(card) for card in backups)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="description" content="ORI2333's Blog">
  <title>ORI2333's Blog</title>
  <link rel="canonical" href="{html.escape(canonical_url, quote=True)}">
  <meta name="robots" content="index,follow">
  <link rel="icon" href="{html.escape(avatar_path, quote=True)}">
  <script>(function(){{try{{var t=localStorage.getItem("ori_blog_gateway_theme");if(!t)t=matchMedia("(prefers-color-scheme:light)").matches?"light":"dark";document.documentElement.dataset.theme=t;}}catch(e){{}}}})();</script>
  <style>
    @font-face {{
      font-family: "Noto Sans SC Black";
      src: url("{html.escape(font_path, quote=True)}") format("woff2");
      font-weight: 900;
      font-style: normal;
      font-display: swap;
    }}
    :root {{
      color-scheme: dark;
      --accent-blue: #51aded;
      --accent-mint: #78ce79;
      --accent-grad: linear-gradient(135deg, #51aded 0%, #52c3b5 52%, #78ce79 100%);
      --text: #eef3f9;
      --muted: #b6c4d6;
      --page-bg: #101624;
      --wallpaper: url("{html.escape(dark_bg_path, quote=True)}");
      --veil: linear-gradient(145deg, rgba(10, 16, 28, .66), rgba(14, 24, 38, .54) 50%, rgba(10, 18, 32, .72));
      --glass: rgba(24, 32, 48, .54);
      --glass-strong: rgba(28, 38, 56, .70);
      --glass-border: rgba(255, 255, 255, .18);
      --glass-outer: rgba(0, 0, 0, .30);
      --specular: inset 0 1px 0 rgba(255, 255, 255, .32), inset 0 -1px 0 rgba(255, 255, 255, .06), inset 1px 0 0 rgba(255, 255, 255, .12);
      --shadow: 0 24px 60px rgba(0, 0, 0, .46), 0 6px 18px rgba(0, 0, 0, .28);
      --blur: blur(26px) saturate(1.9);
    }}
    :root[data-theme="light"] {{
      color-scheme: light;
      --text: #162232;
      --muted: #4f6278;
      --page-bg: #eef4fa;
      --wallpaper: image-set(url("{html.escape(light_bg_avif, quote=True)}") type("image/avif"), url("{html.escape(light_bg_webp, quote=True)}") type("image/webp"));
      --veil: linear-gradient(145deg, rgba(240, 247, 255, .52), rgba(244, 252, 248, .42) 50%, rgba(232, 244, 255, .58));
      --glass: rgba(255, 255, 255, .54);
      --glass-strong: rgba(255, 255, 255, .74);
      --glass-border: rgba(255, 255, 255, .74);
      --glass-outer: rgba(24, 42, 68, .08);
      --specular: inset 0 1.5px 0 rgba(255, 255, 255, .92), inset 0 -1px 0 rgba(255, 255, 255, .30), inset 1px 0 0 rgba(255, 255, 255, .52);
      --shadow: 0 22px 54px rgba(24, 48, 82, .13), 0 4px 12px rgba(24, 48, 82, .06);
    }}
    * {{ box-sizing: border-box; }}
    html, body {{ min-height: 100%; }}
    body {{
      margin: 0;
      font-family: "SF Pro Display", "SF Pro Text", "PingFang SC", "Microsoft YaHei UI", "Segoe UI", system-ui, sans-serif;
      color: var(--text);
      background: var(--page-bg) var(--wallpaper) center / cover fixed no-repeat;
      -webkit-font-smoothing: antialiased;
      overflow-x: hidden;
    }}
    body::before {{
      content: "";
      position: fixed;
      inset: 0;
      z-index: -2;
      background: var(--veil);
      pointer-events: none;
    }}
    body::after {{
      content: "";
      position: fixed;
      inset: 0;
      z-index: -1;
      background:
        radial-gradient(640px circle at 16% 16%, rgba(81, 173, 237, .24), transparent 62%),
        radial-gradient(580px circle at 84% 22%, rgba(120, 206, 121, .20), transparent 60%),
        radial-gradient(520px circle at 52% 88%, rgba(81, 173, 237, .14), transparent 64%);
      pointer-events: none;
    }}
    main {{
      min-height: 100vh;
      display: grid;
      place-items: center;
      padding: 42px 22px;
    }}
    .shell {{
      width: min(1020px, 100%);
      margin: 0 auto;
    }}
    .topbar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 18px;
      margin-bottom: 28px;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 18px;
      min-width: 0;
    }}
    .avatar-link {{
      flex: 0 0 auto;
      width: 74px;
      height: 74px;
      padding: 3px;
      border-radius: 50%;
      background: conic-gradient(from 210deg, #51aded, #78ce79, #b8eaff, #51aded);
      box-shadow: 0 12px 30px rgba(81, 173, 237, .32);
      transition: transform .35s cubic-bezier(.34, 1.56, .64, 1), box-shadow .25s ease;
      display: block;
    }}
    .avatar-link:hover {{
      transform: rotate(8deg) scale(1.07);
      box-shadow: 0 16px 38px rgba(81, 173, 237, .45);
    }}
    .avatar-link img {{
      width: 100%;
      height: 100%;
      border-radius: 50%;
      object-fit: cover;
      display: block;
      border: 2.5px solid rgba(255, 255, 255, .88);
    }}
    .brand-copy {{
      min-width: 0;
    }}
    .article-kicker {{
      display: none;
      margin-bottom: 6px;
      font-size: 12px;
      font-weight: 800;
      letter-spacing: .12em;
      background: var(--accent-grad);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }}
    .brand.shared-article .article-kicker {{
      display: inline-block;
    }}
    h1 {{
      margin: 0;
      font-family: "Noto Sans SC Black", "PingFang SC", sans-serif;
      font-size: clamp(28px, 4.2vw, 42px);
      line-height: 1.15;
      letter-spacing: .01em;
      overflow-wrap: anywhere;
    }}
    .welcome-line {{
      margin: 8px 0 0;
      min-height: 1.6em;
      font-size: clamp(16px, 2.2vw, 21px);
      font-weight: 600;
      color: var(--muted);
      display: flex;
      align-items: center;
      gap: 2px;
    }}
    .type-cursor {{
      display: inline-block;
      width: 2.5px;
      height: 1.1em;
      border-radius: 99px;
      background: var(--accent-grad);
      margin-left: 2px;
      animation: ori-blink 1s steps(1, end) infinite;
    }}
    @keyframes ori-blink {{
      0%, 49% {{ opacity: 1; }}
      50%, 100% {{ opacity: 0; }}
    }}
    .controls {{
      display: inline-flex;
      align-items: center;
      gap: 9px;
      flex: none;
      padding: 6px;
      border-radius: 999px;
      background: var(--glass);
      -webkit-backdrop-filter: var(--blur);
      backdrop-filter: var(--blur);
      border: 1px solid var(--glass-border);
      box-shadow: 0 0 0 1px var(--glass-outer), var(--specular), var(--shadow);
    }}
    .ctrl-btn {{
      height: 36px;
      min-width: 36px;
      padding: 0 12px;
      border-radius: 999px;
      border: 1px solid transparent;
      background: transparent;
      color: var(--text);
      font: inherit;
      font-size: 13px;
      font-weight: 700;
      display: inline-grid;
      place-items: center;
      cursor: pointer;
      transition: background .2s, transform .2s, border-color .2s;
    }}
    .ctrl-btn:hover {{
      background: var(--glass-strong);
      border-color: var(--glass-border);
      transform: translateY(-1px);
    }}
    .route-status {{
      min-height: 20px;
      margin: 0 0 12px;
      font-size: 13px;
      color: var(--muted);
    }}
    .route-layout {{
      display: grid;
      grid-template-columns: minmax(0, 1.55fr) minmax(260px, 1fr);
      gap: 18px;
      align-items: stretch;
    }}
    .card {{
      position: relative;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      text-decoration: none;
      color: var(--text);
      background: var(--glass);
      -webkit-backdrop-filter: var(--blur);
      backdrop-filter: var(--blur);
      border: 1px solid var(--glass-border);
      box-shadow: 0 0 0 1px var(--glass-outer), var(--specular), var(--shadow);
      overflow: hidden;
      transition: transform .28s cubic-bezier(.34, 1.56, .64, 1), box-shadow .24s ease, border-color .22s ease, background .22s ease;
    }}
    .card:hover {{
      transform: translateY(-4px);
      background: var(--glass-strong);
    }}
    .card.recommended {{
      border-color: rgba(81, 173, 237, .65);
    }}
    /* Primary Hero Route Card */
    .card-primary {{
      min-height: 310px;
      padding: 36px 34px;
      border-radius: 30px;
    }}
    .card-primary::before {{
      content: "";
      position: absolute;
      inset: -40% -20% auto auto;
      width: 340px;
      height: 340px;
      border-radius: 50%;
      background: radial-gradient(circle, rgba(81, 173, 237, .28), rgba(120, 206, 121, .16) 52%, transparent 74%);
      pointer-events: none;
    }}
    .card-primary::after {{
      content: "";
      position: absolute;
      inset: 0 0 auto;
      height: 4px;
      background: var(--accent-grad);
    }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 7px;
      width: fit-content;
      padding: 6px 13px;
      border-radius: 999px;
      font-size: 12.5px;
      font-weight: 800;
      letter-spacing: .04em;
    }}
    .badge-primary {{
      background: linear-gradient(135deg, rgba(81, 173, 237, .22), rgba(120, 206, 121, .22));
      border: 1px solid rgba(81, 173, 237, .45);
      color: var(--text);
    }}
    .badge-primary::before {{
      content: "";
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: #4cd964;
      box-shadow: 0 0 10px #4cd964;
    }}
    .card-primary h2 {{
      margin: 22px 0 10px;
      font-family: "Noto Sans SC Black", "PingFang SC", sans-serif;
      font-size: clamp(32px, 4.4vw, 48px);
      line-height: 1.12;
      background: var(--accent-grad);
      -webkit-background-clip: text;
      background-clip: text;
      color: transparent;
    }}
    .primary-meta {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-size: 14px;
      color: var(--muted);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    .primary-footer {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 14px;
      margin-top: 32px;
      flex-wrap: wrap;
    }}
    .cta-btn {{
      display: inline-flex;
      align-items: center;
      gap: 10px;
      padding: 13px 26px;
      border-radius: 999px;
      background: var(--accent-grad);
      border: 1px solid rgba(255, 255, 255, .52);
      color: #fff;
      font-size: 15.5px;
      font-weight: 800;
      text-decoration: none;
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, .55), 0 12px 28px rgba(81, 173, 237, .38);
      transition: transform .2s, filter .2s, box-shadow .2s;
    }}
    .card-primary:hover .cta-btn {{
      transform: translateX(3px);
      filter: brightness(1.04);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, .65), 0 14px 34px rgba(81, 173, 237, .48);
    }}
    /* Backup Stack */
    .backup-stack {{
      display: grid;
      grid-template-rows: 1fr 1fr;
      gap: 18px;
    }}
    .card-backup {{
      padding: 22px 24px;
      border-radius: 24px;
    }}
    .badge-backup {{
      background: rgba(140, 160, 185, .16);
      border: 1px solid var(--glass-border);
      color: var(--muted);
    }}
    .card-backup h2 {{
      margin: 14px 0 6px;
      font-size: 21px;
      font-weight: 800;
    }}
    .backup-footer {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-top: 14px;
    }}
    .backup-meta {{
      font-size: 13px;
      color: var(--muted);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      overflow-wrap: anywhere;
    }}
    .arrow-pill {{
      flex: none;
      width: 36px;
      height: 36px;
      border-radius: 50%;
      display: grid;
      place-items: center;
      background: rgba(81, 173, 237, .16);
      border: 1px solid var(--glass-border);
      color: var(--text);
      font-weight: 800;
      transition: transform .22s, background .2s, color .2s;
    }}
    .card-backup:hover .arrow-pill {{
      transform: translateX(3px);
      background: var(--accent-grad);
      color: #fff;
      border-color: rgba(255, 255, 255, .45);
    }}
    .aurora-orb {{
      position: fixed;
      border-radius: 50%;
      filter: blur(72px);
      opacity: .34;
      pointer-events: none;
      z-index: -1;
      will-change: transform;
    }}
    .orb-a {{ width: 380px; height: 380px; top: -80px; left: -60px; background: #51aded; animation: ori-drift-a 18s ease-in-out infinite alternate; }}
    .orb-b {{ width: 340px; height: 340px; bottom: -90px; right: -40px; background: #78ce79; animation: ori-drift-b 22s ease-in-out infinite alternate; }}
    @keyframes ori-drift-a {{ from {{ transform: translate3d(0,0,0) scale(1); }} to {{ transform: translate3d(60px,40px,0) scale(1.12); }} }}
    @keyframes ori-drift-b {{ from {{ transform: translate3d(0,0,0) scale(1); }} to {{ transform: translate3d(-55px,-35px,0) scale(1.08); }} }}
    @media (prefers-reduced-motion: reduce) {{ .aurora-orb {{ animation: none; }} }}
    .card-spotlight {{
      position: relative;
      --mx: 50%;
      --my: 50%;
    }}
    .card-spotlight > * {{ position: relative; z-index: 1; }}
    .card-spotlight .spot-glow {{
      position: absolute;
      inset: 0;
      z-index: 0;
      pointer-events: none;
      opacity: 0;
      background: radial-gradient(320px circle at var(--mx) var(--my), rgba(81, 173, 237, .22), transparent 65%);
      transition: opacity .28s ease;
    }}
    .card-spotlight:hover .spot-glow {{ opacity: 1; }}
    .route-icon {{
      width: 18px;
      height: 18px;
      flex: none;
      opacity: .9;
    }}
    .hero-chips {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 16px;
    }}
    .hero-chip {{
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 11px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      color: var(--muted);
      background: rgba(255, 255, 255, .10);
      border: 1px solid var(--glass-border);
    }}
    :root[data-theme="light"] .hero-chip {{
      background: rgba(255, 255, 255, .58);
    }}
    .latest-strip {{
      margin-top: 16px;
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 11px 16px;
      border-radius: 999px;
      text-decoration: none;
      color: var(--text);
      background: var(--glass);
      -webkit-backdrop-filter: var(--blur);
      backdrop-filter: var(--blur);
      border: 1px solid var(--glass-border);
      box-shadow: 0 0 0 1px var(--glass-outer), var(--specular), var(--shadow);
      font-size: 13px;
      transition: transform .22s ease, background .2s ease;
    }}
    .latest-strip:hover {{
      transform: translateY(-2px);
      background: var(--glass-strong);
    }}
    .latest-dot {{
      flex: none;
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: #4cd964;
      box-shadow: 0 0 0 0 rgba(76, 217, 100, .7);
      animation: ori-latest-pulse 2.2s ease-out infinite;
    }}
    @keyframes ori-latest-pulse {{
      0% {{ box-shadow: 0 0 0 0 rgba(76, 217, 100, .65); }}
      70% {{ box-shadow: 0 0 0 8px rgba(76, 217, 100, 0); }}
      100% {{ box-shadow: 0 0 0 0 rgba(76, 217, 100, 0); }}
    }}
    .latest-tag {{
      flex: none;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11px;
      font-weight: 800;
      color: #fff;
      background: var(--accent-grad);
    }}
    .latest-title {{
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      font-weight: 600;
      flex: 1;
      min-width: 0;
    }}
    .latest-date {{
      flex: none;
      font-size: 12px;
      color: var(--muted);
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    }}
    @media (max-width: 820px) {{
      main {{ padding: 24px 16px; }}
      .topbar {{ flex-wrap: nowrap; align-items: flex-start; gap: 10px; margin-bottom: 20px; }}
      .brand {{ gap: 12px; }}
      .avatar-link {{ width: 52px; height: 52px; }}
      h1 {{ font-size: clamp(20px, 5.8vw, 28px); }}
      .welcome-line {{ font-size: 14px; margin-top: 4px; }}
      .controls {{ gap: 4px; padding: 4px; margin-top: 2px; }}
      .ctrl-btn {{ height: 32px; min-width: 32px; padding: 0 9px; font-size: 12px; }}
      .route-layout {{ grid-template-columns: 1fr; }}
      .card-primary {{ min-height: 240px; padding: 26px 24px; border-radius: 26px; }}
      .backup-stack {{ grid-template-rows: auto auto; gap: 14px; }}
    }}
  </style>
</head>
<body>
  <div class="aurora-orb orb-a" aria-hidden="true"></div>
  <div class="aurora-orb orb-b" aria-hidden="true"></div>
  <main>
    <section class="shell" aria-labelledby="page-title">
      <div class="topbar">
        <div class="brand">
          <a class="avatar-link" href="/admin/" title="进入博客后台" aria-label="进入博客后台"><img src="{html.escape(avatar_path, quote=True)}" alt="ORI2333"></a>
          <div class="brand-copy">
            <span class="article-kicker" data-i18n="articleKicker">分享文章</span>
            <h1 id="page-title">ORI2333's Blog</h1>
            <p class="welcome-line" aria-live="polite"><span id="typewriter-text"></span><span class="type-cursor" aria-hidden="true"></span></p>
          </div>
        </div>
        <div class="controls" aria-label="页面设置">
          <button class="ctrl-btn lang-toggle" type="button" aria-label="Switch language" title="Switch language">EN</button>
          <button class="ctrl-btn theme-toggle" type="button" aria-label="切换主题" title="切换深浅玻璃">☾</button>
        </div>
      </div>

      <p id="route-status" class="route-status" hidden></p>

      <div class="route-layout">
        <a class="card card-primary card-spotlight open"
           href="{html.escape(primary['href'], quote=True)}"
           data-route="{html.escape(primary['key'], quote=True)}"
           data-title-zh="{html.escape(primary['title_zh'], quote=True)}"
           data-title-en="{html.escape(primary['title_en'], quote=True)}"
           data-label-zh="{html.escape(primary['label_zh'], quote=True)}"
           data-label-en="{html.escape(primary['label_en'], quote=True)}"
           data-open-zh="{html.escape(primary['cta_zh'], quote=True)}"
           data-open-en="{html.escape(primary['cta_en'], quote=True)}">
          <div>
            <span class="badge badge-primary" data-label>{html.escape(primary['label_zh'])}</span>
            <span class="spot-glow" aria-hidden="true"></span>
            <h2 data-title>{html.escape(primary['title_zh'])}</h2>
            <span class="primary-meta">{html.escape(primary['meta'])}</span>
            <div class="hero-chips">
              <span class="hero-chip" id="gw-post-count">{post_count if post_count > 0 else ""}</span>
              <span class="hero-chip" id="gw-uptime">✨ 运行中</span>
            </div>
          </div>
          <div class="primary-footer">
            <span class="cta-btn"><strong data-cta>{html.escape(primary['cta_zh'])}</strong><span aria-hidden="true">→</span></span>
          </div>
        </a>

        <div class="backup-stack">
          {backup_html}
        </div>
      </div>
      {latest_html}
    </section>
  </main>
  <script>
    (function () {{
      var root = document.documentElement;
      var themeKey = "ori_blog_gateway_theme";
      var themeBtn = document.querySelector(".theme-toggle");
      function applyTheme(t) {{
        root.dataset.theme = t;
        if (themeBtn) themeBtn.textContent = t === "light" ? "☀" : "☾";
      }}
      applyTheme(root.dataset.theme || localStorage.getItem(themeKey) || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));
      if (themeBtn) {{
        themeBtn.addEventListener("click", function () {{
          var next = root.dataset.theme === "light" ? "dark" : "light";
          localStorage.setItem(themeKey, next);
          applyTheme(next);
        }});
      }}

      var langKey = "ori_blog_gateway_lang";
      var langBtn = document.querySelector(".lang-toggle");
      var statusEl = document.getElementById("route-status");
      var typeEl = document.getElementById("typewriter-text");
      var cards = Array.prototype.slice.call(document.querySelectorAll(".card"));
      var routeBases = {{
        hk: {json.dumps(hk_url, ensure_ascii=False)},
        edge: {json.dumps(edge_url, ensure_ascii=False)},
        github: {json.dumps(github_url, ensure_ascii=False)}
      }};
      var hkBlogPath = {json.dumps(hk_blog_path, ensure_ascii=False)};
      var targetId = readShortId();
      var targetPath = readTargetPath();
      var targetTitle = "";
      var typeTimer = null;

      var text = {{
        zh: {{
          welcome: "欢迎进入博客",
          articleKicker: "分享文章",
          resolvingShort: "正在解析分享文章...",
          shortMissing: "这个短链接暂未找到对应文章。"
        }},
        en: {{
          welcome: "Welcome to the Blog",
          articleKicker: "Shared Post",
          resolvingShort: "Resolving shared post...",
          shortMissing: "This short link was not found."
        }}
      }};

      function currentLang() {{ return root.dataset.lang === "en" ? "en" : "zh"; }}
      function startTypewriter(phrase) {{
        if (!typeEl) return;
        clearInterval(typeTimer);
        typeEl.textContent = "";
        var i = 0;
        typeTimer = setInterval(function () {{
          i += 1;
          typeEl.textContent = phrase.slice(0, i);
          if (i >= phrase.length) {{
            clearInterval(typeTimer);
            typeTimer = null;
          }}
        }}, 120);
      }}
      function normalizePath(path) {{
        path = "/" + String(path || "").replace(/^\\/+/, "");
        return path.replace(/\\/{{2,}}/g, "/");
      }}
      function stripBlogPrefix(path) {{
        var normalized = normalizePath(path).replace(/\\/index\\.html$/i, "/");
        var prefix = hkBlogPath.replace(/\\/+$/, "");
        if (prefix && normalized.toLowerCase().indexOf(prefix.toLowerCase() + "/") === 0) {{
          return normalizePath(normalized.slice(prefix.length));
        }}
        if (prefix && normalized.toLowerCase() === prefix.toLowerCase()) return "/";
        return normalized;
      }}
      function readablePath(path) {{
        try {{ return decodeURIComponent(String(path || "").replace(/\\+/g, "%20")); }} catch (e) {{ return path; }}
      }}
      function readShortId() {{
        var m = location.pathname.match(/^\\/s\\/([a-z0-9]+)\\/?$/i);
        if (m) return m[1].toLowerCase();
        var id = new URLSearchParams(location.search).get("s") || new URLSearchParams(location.search).get("id") || "";
        return /^[a-z0-9]+$/i.test(id) ? id.toLowerCase() : "";
      }}
      function readTargetPath() {{
        var h = location.hash || "";
        if (h.indexOf("#/") === 0) return stripBlogPrefix(readablePath(h.slice(1).split(/[?#]/)[0] || "/"));
        var t = new URLSearchParams(location.search).get("target") || new URLSearchParams(location.search).get("to") || "";
        if (!t) return "";
        try {{ return stripBlogPrefix(readablePath(new URL(t, location.href).pathname || "/")); }}
        catch (e) {{ return stripBlogPrefix(readablePath(String(t).split(/[?#]/)[0] || "/")); }}
      }}
      function routeUrl(base, path) {{
        var url = new URL(base, location.href);
        if (!path || path === "/") return url.toString();
        var basePath = url.pathname.replace(/\\/+$/, "");
        var cleanPath = String(path).replace(/^\\/+/, "");
        url.pathname = ((basePath ? basePath + "/" : "/") + cleanPath).replace(/\\/{{2,}}/g, "/");
        return url.toString();
      }}
      function applySharedArticleMode() {{
        if (!targetPath) return;
        var title = targetTitle || "ORI2333's Blog";
        var brand = document.querySelector(".brand");
        var pageTitle = document.getElementById("page-title");
        document.title = title;
        if (brand) brand.classList.add("shared-article");
        if (pageTitle) pageTitle.textContent = title;
        if (statusEl) statusEl.hidden = true;
      }}
      function applyTargetRoutes() {{
        if (!targetPath) return;
        cards.forEach(function (card) {{
          var base = routeBases[card.dataset.route];
          if (base) card.href = routeUrl(base, targetPath);
        }});
        applySharedArticleMode();
      }}
      function resolveShortTarget() {{
        if (!targetId || targetPath) return;
        if (statusEl) {{
          statusEl.hidden = false;
          statusEl.textContent = text[currentLang()].resolvingShort;
        }}
        fetch("/share-map.json", {{ cache: "no-store" }})
          .then(function (r) {{ if (!r.ok) throw new Error("missing"); return r.json(); }})
          .then(function (data) {{
            var item = data && data.posts ? data.posts[targetId] : null;
            if (!item || !item.path) throw new Error("missing");
            targetPath = stripBlogPrefix(item.path);
            targetTitle = item.title || "";
            applyTargetRoutes();
          }})
          .catch(function () {{
            if (statusEl) {{
              statusEl.hidden = false;
              statusEl.textContent = text[currentLang()].shortMissing;
            }}
          }});
      }}
      function applyLang(lang) {{
        root.dataset.lang = lang;
        document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
        if (langBtn) langBtn.textContent = lang === "zh" ? "EN" : "中";
        document.querySelectorAll("[data-i18n]").forEach(function (n) {{
          var k = n.getAttribute("data-i18n");
          if (text[lang][k]) n.textContent = text[lang][k];
        }});
        cards.forEach(function (card) {{
          var t = card.querySelector("[data-title]");
          var l = card.querySelector("[data-label]");
          var c = card.querySelector("[data-cta]");
          if (t) t.textContent = card.getAttribute("data-title-" + lang);
          if (l) l.textContent = card.getAttribute("data-label-" + lang);
          if (c) c.textContent = card.getAttribute("data-open-" + lang);
        }});
        if (!targetPath) startTypewriter(text[lang].welcome);
        else applyTargetRoutes();
      }}

      var savedLang = localStorage.getItem(langKey) || ((navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en");
      applyLang(savedLang);
      resolveShortTarget();

      // Quietly highlight recommended route border without adding noisy text
      fetch("/api/recommend", {{ cache: "no-store" }})
        .then(function (r) {{ if (!r.ok) return null; return r.json(); }})
        .then(function (d) {{
          if (!d || !d.target) return;
          cards.forEach(function (card) {{
            card.classList.toggle("recommended", card.dataset.route === d.target);
          }});
        }})
        .catch(function () {{}});

      // Live uptime days + post count visibility
      var pcEl = document.getElementById("gw-post-count");
      if (pcEl && !pcEl.textContent.trim()) pcEl.style.display = "none";
      else if (pcEl) pcEl.textContent = "📚 " + pcEl.textContent.trim() + " 篇文章";
      var upEl = document.getElementById("gw-uptime");
      if (upEl) {{
        var days = Math.max(1, Math.floor((Date.now() - new Date("2025-04-14T00:00:00+08:00").getTime()) / 86400000));
        upEl.textContent = "✨ 已运行 " + days + " 天";
      }}
      // Liquid Glass cursor spotlight
      document.querySelectorAll(".card-spotlight").forEach(function (c) {{
        c.addEventListener("pointermove", function (e) {{
          var r = c.getBoundingClientRect();
          c.style.setProperty("--mx", (e.clientX - r.left) + "px");
          c.style.setProperty("--my", (e.clientY - r.top) + "px");
        }});
      }});
      if (langBtn) {{
        langBtn.addEventListener("click", function () {{
          var next = currentLang() === "zh" ? "en" : "zh";
          localStorage.setItem(langKey, next);
          applyLang(next);
        }});
      }}
    }})();
  </script>
</body>
</html>
"""


def gateway_backup_card(card: dict[str, str]) -> str:
    return f"""<a class="card card-backup card-spotlight open"
           href="{html.escape(card['href'], quote=True)}"
           data-route="{html.escape(card['key'], quote=True)}"
           data-title-zh="{html.escape(card['title_zh'], quote=True)}"
           data-title-en="{html.escape(card['title_en'], quote=True)}"
           data-label-zh="{html.escape(card['label_zh'], quote=True)}"
           data-label-en="{html.escape(card['label_en'], quote=True)}"
           data-open-zh="{html.escape(card['open_zh'], quote=True)}"
           data-open-en="{html.escape(card['open_en'], quote=True)}">
            <span class="spot-glow" aria-hidden="true"></span>
            <div>
              <span class="badge badge-backup" data-label>{html.escape(card['label_zh'])}</span>
              <h2 data-title>{html.escape(card['title_zh'])}</h2>
            </div>
            <div class="backup-footer">
              <span class="backup-meta">{html.escape(card['meta'])}</span>
              <span class="arrow-pill" aria-hidden="true">→</span>
            </div>
          </a>"""


def make_archive(public_dir: Path, archive: Path) -> None:
    if not public_dir.exists():
        raise RuntimeError(f"Missing build output: {public_dir}")
    with tarfile.open(archive, "w:gz") as tar:
        for path in public_dir.rglob("*"):
            tar.add(path, arcname=path.relative_to(public_dir))


def ssh_command(cfg: dict) -> list[str]:
    return ["ssh", "-p", str(cfg["port"]), *cfg.get("sshOptions", [])]



def remote_target(cfg: dict) -> str:
    return f"{cfg['user']}@{cfg['host']}"


def remote_prepare_script(cfg: dict) -> str:
    remote_root = shell_quote(cfg["remoteRoot"])
    remote_tmp = shell_quote(cfg["remoteTmp"])
    return (
        "set -e; "
        f"mkdir -p {remote_root}; "
        f"rm -f {remote_tmp}; "
        "command -v tar >/dev/null"
    )


def remote_pull_script(cfg: dict) -> str:
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    branch = os.environ.get("HK_PULL_BRANCH", "hk-deploy").strip()
    if not repository or not branch:
        raise RuntimeError("HK_PULL_MODE requires GITHUB_REPOSITORY and HK_PULL_BRANCH.")
    remote_root_value = str(cfg["remoteRoot"])
    remote_root = shell_quote(remote_root_value)
    remote_next = shell_quote(remote_root_value.rstrip("/") + ".next")
    remote_bak = shell_quote(remote_root_value.rstrip("/") + ".bak")
    bundle_url = shell_quote(f"https://codeload.github.com/{repository}/tar.gz/refs/heads/{branch}")
    return (
        "set -e; "
        f"rm -rf {remote_next}; "
        f"mkdir -p {remote_next}; "
        f"curl --fail --location --retry 3 --connect-timeout 10 --max-time 180 {bundle_url} "
        f"| tar -xzf - --strip-components=1 -C {remote_next}; "
        f"rm -rf {remote_bak}; "
        f"if [ -d {remote_root} ]; then mv {remote_root} {remote_bak}; fi; "
        f"mv {remote_next} {remote_root}; "
        f"rm -rf {remote_bak}"
    )


def remote_extract_script(cfg: dict) -> str:
    remote_root = shell_quote(cfg["remoteRoot"])
    remote_tmp = shell_quote(cfg["remoteTmp"])
    remote_next = shell_quote(str(cfg["remoteRoot"]).rstrip("/") + ".next")
    remote_bak = shell_quote(str(cfg["remoteRoot"]).rstrip("/") + ".bak")
    return (
        "set -e; "
        f"rm -rf {remote_next}; "
        f"mkdir -p {remote_next}; "
        f"tar -xzf {remote_tmp} -C {remote_next}; "
        f"rm -rf {remote_bak}; "
        f"if [ -d {remote_root} ]; then mv {remote_root} {remote_bak}; fi; "
        f"mv {remote_next} {remote_root}; "
        f"rm -rf {remote_bak}; "
        f"rm -f {remote_tmp}"
    )


def shell_quote(value: str) -> str:
    return "'" + value.replace("'", "'\"'\"'") + "'"


if __name__ == "__main__":
    raise SystemExit(main())
