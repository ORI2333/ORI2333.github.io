# 香港服务器静态托管

目标：把 Hexo 生成的 `public/` 同步到香港服务器的独立目录，不碰已有服务。

默认配置：

- 服务器：`45.192.104.25`（2026-10-18 起；旧机 `45.192.104.98` 仍跑其他业务）
- SSH 端口：`22`
- 远程目录：`/var/www/ori2333-blog`
- 域名：`blog.orixx.xyz`（不再使用 `www.blog.orixx.xyz`，证书也不含它）
- 访问方式：真实域名，不使用临时端口

首次使用：

1. 把域名解析到 `45.192.104.25`。
2. 修改 `tools/hk_deploy/hk_deploy.config.json`：
   - `nginxServerName`：你的真实域名，例如 `blog.orixx.xyz`
   - `publicUrl`：公开访问地址，例如 `https://blog.orixx.xyz/`
3. 把部署公钥加入服务器的 `/root/.ssh/authorized_keys`：

```text
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMuVx1IefI3+10NadG5NcO0UWtLsgq7qJ/UMLLlId3uE ori2333-blog-hk
```

4. 初始化服务器 Nginx：

```bash
npm run deploy:hk:setup
```

日常部署：

```bash
npm run deploy:hk
```

GitHub Actions 使用 `hk-deploy` 分支作为临时静态包：服务器通过 HTTPS 主动从 GitHub 拉取后，在博客目录内原子替换。这样不会把十几 MB 的压缩包从 GitHub Runner 通过 SSH 推送到服务器；本地 `npm run deploy:hk` 仍可使用 SSH 直接上传。

当前状态：

- `https://blog.orixx.xyz/` 是站点选择页，支持黑白主题切换、中英文切换和自动推荐访问线路。
- `https://blog.orixx.xyz/s/<短ID>` 是文章分享短链入口，会读取 `share-map.json` 并让读者选择香港、EdgeOne 或 GitHub Pages 线路打开同一篇文章。
- 文章页面 canonical 使用短路径；香港正文因站点挂载在 `/blog/` 下，实际为 `/blog/s/<短ID>/`。不生成旧日期/中文路径，也不保留旧路径跳转。
- `https://blog.orixx.xyz/admin/` 是私有后台，需要账号密码登录；点击网关页或博客侧边栏的头像即可进入。
  - `/admin/`：最近 7 天访问统计
  - `/admin/write`：云端写作与上传（在线 Markdown + KaTeX/Mermaid 实时预览、图床链接插入、上传 `.md` / 可选传图、独立按钮「1. 发布主站」与「2. 同步到 GitHub」）
  - `/admin/settings`：云端配置编辑（保存前自动校验 YAML/JSON 并备份）
  - 服务端源码仓位于 `/srv/ori-blog-source`（`source` 分支），「同步到 GitHub」提交会自动带 `[skip-hk]`，让 Actions 只更新 GitHub Pages / EdgeOne 而不重复覆盖香港主站。
- 旧的 `/hk/` 路径会重定向到 `/blog/`。
- 选择页的三个入口在 `tools/hk_deploy/hk_deploy.config.json` 中维护：`edgeOneUrl`、`hkBlogPath`、`githubPagesUrl`。
- HTTPS 使用 Let's Encrypt。证书有效期 90 天，服务器上需要保持 `certbot.timer` 或等效 cron 续签任务启用。
- 香港部署会使用 `tools/hk_deploy/_config.hk.yml` 覆盖 Hexo 的 `url`，避免页面 canonical 仍指向 GitHub Pages。
- 香港部署会自动根据 `/blog/s/<短ID>/index.html` 生成根目录的 `share-map.json`；短 ID 由构建脚本生成，不要手动维护短链映射。
- 2026-10-18：香港静态托管整体迁移到新机 `45.192.104.25`（Debian 13，2 核 / 2G / 30G）。站点目录、`admin_server.py`、统计数据库 `admin.sqlite3`、访问日志格式、GeoIP 段表和 Let's Encrypt 证书（`blog.orixx.xyz`，到期 2027-01-15）按原样搬过去；`certbot.timer` 已在新机启用，域名解析切到新机后即可自动续签。
- 新机与旧机唯一有意的差异：`blog.orixx.xyz.conf` 用 `listen 443 ssl;` + `http2 on;` 代替旧的 `listen 443 ssl http2;`（nginx 1.25.1 起后者已废弃），这样 443 上只有一个 listen 组，`00-default-deny-host.conf` 才能真正接管未知域名的 443 请求。
- 2026-10-18 之后：域名不再使用 `www.blog.orixx.xyz`（解析里已去掉），证书重新签发为只含 `blog.orixx.xyz`，到期 2027-01-16；`certbot renew --dry-run` 实测通过，`certbot.timer` 已启用。
- 同一批补的服务器侧改动：软 404 变成真 404（`error_page 404 /blog/404.html`，用上主题已生成的 404 页）、明文 http 301 到 https、四个安全响应头、`/admin/login` 限速（zone 在 `00-ori-blog-http.conf`）、origin 对 CSS/JS/SVG/JSON 开 gzip。站点侧：修好站内搜索索引、补 `robots.txt` 与 `sitemap.xml`、浅色背景图换 548 KB WebP + 324 KB AVIF（`image-set` 渐进增强）、去掉 CSS preload 上的 `crossorigin`（否则同源 CSS 会被下载两遍）。

访问统计后台：

- 后台服务脚本：`tools/hk_deploy/admin_server.py`
- 服务器部署目录：`/opt/ori-blog-admin`
- 本地监听：`127.0.0.1:8765`
- systemd 服务：`ori-blog-admin.service`
- 数据库：`/var/lib/ori-blog-admin/admin.sqlite3`
- 初始密码文件：`/var/lib/ori-blog-admin/initial-password.txt`
- Nginx 访问日志：`/var/log/nginx/ori-blog-access.log`

- 后台从 Nginx 访问日志统计入口页、文章页、访问 IP 和 IP 地理位置。日志统计只读取最近 7×24 小时；后台列表和文章详情按 IP 合并显示，不保留更早访问记录。
- 全球地图使用本地托管的 [jsVectorMap](https://github.com/themustafaomar/jsvectormap)（MIT），国家颜色表示访问量，圆点表示 IP 数据库返回的城市级近似位置。

迁移或重建服务器时，需要：

1. 上传 `admin_server.py` 与 `admin_studio.py` 到 `/opt/ori-blog-admin/`。
2. 同时上传 `admin_assets/`（包含 jsVectorMap、marked 与 studio 前端资源）到 `/opt/ori-blog-admin/admin_assets/`。
3. 创建 `/var/lib/ori-blog-admin` 和 `/var/log/ori-blog-admin`。
4. 创建 `ori-blog-admin.service`，执行 `/usr/bin/python3 /opt/ori-blog-admin/admin_server.py`。
5. 在 Nginx http 配置中提前定义日志格式 `ori_blog_main`。
6. 在博客 server block 中保留 `/admin/` 和 `/api/recommend` 代理。

脚本只同步到 `/var/www/ori2333-blog`，不会清理其他目录。Nginx 配置使用明确的 `server_name`，避免接管服务器已有默认站点。

不要把 SSH 密码写进配置或脚本。建议使用 SSH key。
