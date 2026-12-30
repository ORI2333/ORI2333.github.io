(function () {
  "use strict";

  // ---------- Theme Toggle (synced across all admin pages) ----------
  const THEME_KEY = "ori_blog_admin_theme";
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_KEY, theme);
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      const sun = btn.querySelector(".icon-sun");
      const moon = btn.querySelector(".icon-moon");
      if (sun && moon) {
        sun.style.display = theme === "dark" ? "block" : "none";
        moon.style.display = theme === "dark" ? "none" : "block";
      }
      btn.setAttribute("title", theme === "dark" ? "切换到浅色玻璃" : "切换到深色玻璃");
    });
  }
  const initialTheme =
    localStorage.getItem(THEME_KEY) ||
    (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  applyTheme(initialTheme);
  document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      applyTheme(next);
      if (typeof window.__oriRerenderPreview === "function") window.__oriRerenderPreview();
    });
  });

  // ---------- macOS Liquid Glass Side Dock (Left / Right switchable) ----------
  const DOCK_SIDE_KEY = "ori_blog_admin_dock_side";
  function applyDockSide(side) {
    const normalized = side === "right" ? "right" : "left";
    document.documentElement.setAttribute("data-dock-side", normalized);
    localStorage.setItem(DOCK_SIDE_KEY, normalized);
    document.querySelectorAll("[data-dock-side-toggle]").forEach((btn) => {
      const tip = btn.querySelector(".dock-tip");
      const label = normalized === "left" ? "移到右侧" : "移到左侧";
      if (tip) tip.textContent = label;
      btn.setAttribute("aria-label", label);
      btn.setAttribute("title", label);
    });
  }
  applyDockSide(localStorage.getItem(DOCK_SIDE_KEY) || "left");
  document.querySelectorAll("[data-dock-side-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-dock-side") === "right" ? "right" : "left";
      applyDockSide(cur === "left" ? "right" : "left");
    });
  });

  const dockItems = Array.from(document.querySelectorAll(".ori-dock .dock-item"));
  dockItems.forEach((item, idx) => {
    item.addEventListener("mouseenter", () => {
      dockItems.forEach((other, i) => {
        other.classList.toggle("neighbor", Math.abs(i - idx) === 1);
      });
    });
    item.addEventListener("mouseleave", () => {
      dockItems.forEach((other) => other.classList.remove("neighbor"));
    });
  });

  const csrfMeta = document.querySelector('meta[name="ori-csrf"]');
  const CSRF = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";

  const toastEl = (() => {
    const el = document.createElement("div");
    el.className = "toast";
    document.body.appendChild(el);
    return el;
  })();
  let toastTimer = null;
  function toast(msg, kind) {
    toastEl.textContent = msg;
    toastEl.className = "toast show" + (kind ? " " + kind : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.className = "toast";
    }, 3200);
  }

  async function apiGet(url) {
    const res = await fetch(url, { credentials: "same-origin", cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ("请求失败：" + res.status));
    return data;
  }

  async function apiPostJson(url, body) {
    const res = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": CSRF,
      },
      body: JSON.stringify(body || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ("请求失败：" + res.status));
    return data;
  }

  async function apiPostForm(url, formData) {
    const res = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRF-Token": CSRF },
      body: formData,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ("请求失败：" + res.status));
    return data;
  }

  function formatLocalNow() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return (
      d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
      " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds())
    );
  }

  // ---------- Status Bar & Background Jobs (shared by Write & Settings) ----------
  const statusBar = document.getElementById("studio-status-bar");
  const jobDrawer = document.getElementById("job-drawer");
  const jobTitle = document.getElementById("job-title");
  const jobLog = document.getElementById("job-log");
  const btnPublish = document.getElementById("btn-publish-main");
  const btnSync = document.getElementById("btn-sync-github");
  const btnPull = document.getElementById("btn-pull-github");
  const btnCloseJob = document.getElementById("btn-close-job");
  const pillDirty = document.getElementById("pill-dirty");
  const pillGit = document.getElementById("pill-git");
  const pillPublish = document.getElementById("pill-publish");
  const pillSync = document.getElementById("pill-sync");
  let jobTimer = null;

  function renderJob(job) {
    if (!jobDrawer || !job) return;
    if (job.running || (job.logs && job.logs.length > 0)) {
      if (job.running) jobDrawer.hidden = false;
      if (jobTitle) {
        const labelMap = {
          publish: "发布主站",
          sync: "同步到 GitHub",
          pull: "从 GitHub 拉取",
        };
        const label = labelMap[job.kind] || job.kind || "任务";
        const stateText = job.running ? "运行中..." : job.ok ? "已完成" : "已失败";
        jobTitle.textContent = label + " · " + stateText + (job.summary ? " — " + job.summary : "");
      }
      if (jobLog) {
        jobLog.textContent = (job.logs || []).join("\n");
        jobLog.scrollTop = jobLog.scrollHeight;
      }
    }
    const busy = Boolean(job.running);
    if (btnPublish) btnPublish.disabled = busy;
    if (btnSync) btnSync.disabled = busy;
    if (btnPull) btnPull.disabled = busy;
  }

  function startJobPolling() {
    clearInterval(jobTimer);
    jobTimer = setInterval(async () => {
      try {
        const data = await apiGet("/admin/api/job");
        renderJob(data);
        if (!data.running) {
          clearInterval(jobTimer);
          jobTimer = null;
          toast(data.summary || "任务完成", data.ok ? "ok" : "err");
          refreshStatus();
        }
      } catch (_err) {
        clearInterval(jobTimer);
        jobTimer = null;
      }
    }, 1000);
  }

  async function refreshStatus() {
    if (!statusBar) return;
    try {
      const s = await apiGet("/admin/api/status");
      if (!s.ready) {
        if (pillDirty) {
          pillDirty.textContent = s.error || "源码仓未就绪";
          pillDirty.className = "status-pill err";
        }
        return;
      }
      if (pillDirty) {
        if (s.dirty_count > 0) {
          pillDirty.textContent = "未同步变更：" + s.dirty_count + " 项";
          pillDirty.className = "status-pill warn";
        } else {
          pillDirty.textContent = "工作区干净";
          pillDirty.className = "status-pill ok";
        }
      }
      if (pillGit) {
        const parts = ["分支 " + s.branch];
        if (s.ahead > 0) parts.push("领先 " + s.ahead);
        if (s.behind > 0) parts.push("落后 " + s.behind);
        if (s.head_hash) parts.push(s.head_hash);
        pillGit.textContent = parts.join(" · ");
        pillGit.className = "status-pill" + (s.ahead > 0 || s.behind > 0 ? " warn" : " ok");
      }
      if (pillPublish) {
        const lp = s.state && s.state.last_publish;
        pillPublish.textContent = lp ? "主站：" + lp.at.slice(5, 16) : "主站：尚未从后台发布";
      }
      if (pillSync) {
        const ls = s.state && s.state.last_sync;
        pillSync.textContent = ls ? "GitHub：" + ls.at.slice(5, 16) : "GitHub：尚未从后台同步";
      }
      renderJob(s.job);
      if (s.job && s.job.running && !jobTimer) startJobPolling();
    } catch (err) {
      if (pillDirty) {
        pillDirty.textContent = "状态读取失败";
        pillDirty.className = "status-pill err";
      }
    }
  }

  if (btnCloseJob && jobDrawer) {
    btnCloseJob.addEventListener("click", () => {
      jobDrawer.hidden = true;
    });
  }

  if (btnPublish) {
    btnPublish.addEventListener("click", async () => {
      if (typeof window.__oriHasUnsaved === "function" && window.__oriHasUnsaved()) {
        if (!confirm("当前编辑器有未保存的改动，是否先继续发布已保存的内容？")) return;
      }
      try {
        if (jobDrawer) jobDrawer.hidden = false;
        await apiPostJson("/admin/api/publish", {});
        toast("开始构建并发布主站...", "");
        startJobPolling();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  const syncModal = document.getElementById("sync-modal");
  const syncMsgInput = document.getElementById("sync-commit-msg");
  const syncCancelBtn = document.getElementById("sync-modal-cancel");
  const syncConfirmBtn = document.getElementById("sync-modal-confirm");

  async function runSyncGithub(message) {
    try {
      if (jobDrawer) jobDrawer.hidden = false;
      await apiPostJson("/admin/api/sync", { message: message || "" });
      toast("开始同步到 GitHub...", "");
      startJobPolling();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  if (btnSync) {
    btnSync.addEventListener("click", () => {
      if (typeof window.__oriHasUnsaved === "function" && window.__oriHasUnsaved()) {
        if (!confirm("当前编辑器有未保存的改动，是否先同步已保存的文件到 GitHub？")) return;
      }
      if (syncModal && syncMsgInput) {
        syncMsgInput.value = "";
        syncModal.hidden = false;
        setTimeout(() => syncMsgInput.focus(), 40);
      } else {
        runSyncGithub("");
      }
    });
  }

  if (syncCancelBtn && syncModal) {
    syncCancelBtn.addEventListener("click", () => { syncModal.hidden = true; });
    syncModal.addEventListener("click", (e) => { if (e.target === syncModal) syncModal.hidden = true; });
  }
  if (syncConfirmBtn && syncModal) {
    syncConfirmBtn.addEventListener("click", () => {
      const msg = syncMsgInput ? syncMsgInput.value.trim() : "";
      syncModal.hidden = true;
      runSyncGithub(msg);
    });
  }
  if (syncMsgInput && syncConfirmBtn) {
    syncMsgInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        syncConfirmBtn.click();
      }
    });
  }

  if (btnPull) {
    btnPull.addEventListener("click", async () => {
      try {
        if (jobDrawer) jobDrawer.hidden = false;
        await apiPostJson("/admin/api/git/pull", {});
        toast("正在从 GitHub 拉取...", "");
        startJobPolling();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  }

  refreshStatus();

  // ---------- Markdown Preview Helpers (KaTeX + Mermaid + Marked) ----------
  let katexPromise = null;
  let mermaidPromise = null;
  let mermaidSeq = 0;

  function ensureKatex() {
    if (window.katex) return Promise.resolve(window.katex);
    if (katexPromise) return katexPromise;
    katexPromise = new Promise((resolve, reject) => {
      if (!document.getElementById("ori-katex-css")) {
        const link = document.createElement("link");
        link.id = "ori-katex-css";
        link.rel = "stylesheet";
        link.href = "/blog/css/vendor/katex.min.css";
        document.head.appendChild(link);
      }
      const s = document.createElement("script");
      s.src = "/blog/js/vendor/katex.min.js";
      s.onload = () => resolve(window.katex);
      s.onerror = () => { katexPromise = null; reject(new Error("katex load failed")); };
      document.head.appendChild(s);
    });
    return katexPromise;
  }

  function ensureMermaid() {
    if (window.mermaid) return Promise.resolve(window.mermaid);
    if (mermaidPromise) return mermaidPromise;
    mermaidPromise = new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = "/blog/js/vendor/mermaid.min.js";
      s.onload = () => resolve(window.mermaid);
      s.onerror = () => { mermaidPromise = null; reject(new Error("mermaid load failed")); };
      document.head.appendChild(s);
    });
    return mermaidPromise;
  }

  function escHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderMarkdownPreview(source, target) {
    if (!target) return;
    let md = String(source || "");
    const saved = [];
    const stash = (html) => {
      const key = "ORI_STASH_" + saved.length + "_TOKEN";
      saved.push(html);
      return key;
    };

    // Extract mermaid blocks before marked parses them
    md = md.replace(/(^|\n)[ \t]*(?:```|~~~)[ \t]*mermaid[ \t]*\n([\s\S]*?)\n[ \t]*(?:```|~~~)[ \t]*(?=\n|$)/g, (_, lead, code) => {
      return lead + "\n" + stash('<div class="mermaid" data-code="' + encodeURIComponent(code) + '">' + escHtml(code) + "</div>") + "\n";
    });

    // Protect fenced code blocks from math extraction
    const codeBlocks = [];
    md = md.replace(/^[ \t]*(`{3,}|~{3,})[^\n]*\n[\s\S]*?^[ \t]*\1[ \t]*(?=\n|$)/gm, (m) => {
      const k = "ORI_FENCE_" + codeBlocks.length + "_TOKEN";
      codeBlocks.push(m);
      return k;
    });

    // Extract math outside code blocks / inline code
    const inlineCodes = [];
    md = md.replace(/(`+)([\s\S]*?)\1/g, (m) => {
      const k = "ORI_INL_" + inlineCodes.length + "_TOKEN";
      inlineCodes.push(m);
      return k;
    });
    md = md.replace(/(^|\n)[ \t]*\$\$[ \t]*(?:\n|$)([\s\S]*?)(?:\n|^)[ \t]*\$\$[ \t]*(?=\n|$)/g, (_, lead, tex) => {
      return lead + stash('<div class="math math-display" data-tex="' + encodeURIComponent(tex.trim()) + '">' + escHtml(tex.trim()) + "</div>");
    });
    md = md.replace(/(^|[^\\])\\\[([\s\S]*?)\\\]/g, (_, lead, tex) => {
      return lead + stash('<div class="math math-display" data-tex="' + encodeURIComponent(tex.trim()) + '">' + escHtml(tex.trim()) + "</div>");
    });
    md = md.replace(/(^|[^\\$])\$([^\s$](?:[^$\n]*?[^\s$])?)\$(?!\$)/g, (_, lead, tex) => {
      return lead + stash('<span class="math math-inline" data-tex="' + encodeURIComponent(tex.trim()) + '">' + escHtml(tex.trim()) + "</span>");
    });
    md = md.replace(/(^|[^\\])\\\(([^\n]*?)\\\)/g, (_, lead, tex) => {
      return lead + stash('<span class="math math-inline" data-tex="' + encodeURIComponent(tex.trim()) + '">' + escHtml(tex.trim()) + "</span>");
    });
    md = md.replace(/ORI_INL_(\d+)_TOKEN/g, (_, i) => inlineCodes[Number(i)] || "");
    md = md.replace(/ORI_FENCE_(\d+)_TOKEN/g, (_, i) => codeBlocks[Number(i)] || "");

    let html = "";
    if (window.marked && typeof window.marked.parse === "function") {
      html = window.marked.parse(md, { gfm: true, breaks: false });
    } else {
      html = "<pre>" + escHtml(md) + "</pre>";
    }
    html = html.replace(/ORI_STASH_(\d+)_TOKEN/g, (_, i) => saved[Number(i)] || "");

    // Strip script tags & inline event handlers inside preview
    const tpl = document.createElement("template");
    tpl.innerHTML = html;
    tpl.content.querySelectorAll("script,iframe,object,embed").forEach((n) => n.remove());
    tpl.content.querySelectorAll("*").forEach((el) => {
      Array.from(el.attributes).forEach((attr) => {
        if (/^on/i.test(attr.name)) el.removeAttribute(attr.name);
      });
      if (el.tagName === "IMG") {
        const src = el.getAttribute("src") || "";
        if (src.startsWith("/images/")) {
          el.setAttribute("src", "/blog" + src);
        }
      }
    });
    target.innerHTML = "";
    target.appendChild(tpl.content);

    const mathNodes = target.querySelectorAll(".math[data-tex]");
    if (mathNodes.length > 0) {
      ensureKatex().then((katex) => {
        mathNodes.forEach((node) => {
          try {
            katex.render(decodeURIComponent(node.getAttribute("data-tex") || ""), node, {
              displayMode: node.classList.contains("math-display"),
              throwOnError: false,
            });
          } catch (_e) {}
        });
      }).catch(() => {});
    }

    const mermaidNodes = target.querySelectorAll(".mermaid[data-code]");
    if (mermaidNodes.length > 0) {
      const mmTheme = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "default";
      ensureMermaid().then((mermaid) => {
        mermaid.initialize({ startOnLoad: false, theme: mmTheme, fontFamily: "inherit" });
        mermaidNodes.forEach((node) => {
          const code = decodeURIComponent(node.getAttribute("data-code") || "");
          mermaidSeq += 1;
          mermaid.render("ori-studio-mm-" + mermaidSeq + "-" + Date.now(), code).then((res) => {
            node.innerHTML = res.svg;
          }).catch((err) => {
            node.innerHTML = "<pre>" + escHtml(err && err.message ? err.message : String(err)) + "</pre>";
          });
        });
      }).catch(() => {});
    }
  }

  // ---------- WRITE PAGE ----------
  const writePage = document.getElementById("write-page");
  if (writePage) {
    const postListEl = document.getElementById("post-list");
    const sidebarEl = document.getElementById("studio-sidebar");
    const searchEl = document.getElementById("post-search");
    const tabButtons = Array.from(document.querySelectorAll(".sidebar-tabs button"));
    const btnNew = document.getElementById("btn-new-post");
    const btnUploadMd = document.getElementById("btn-upload-md");
    const inputUploadMd = document.getElementById("input-upload-md");
    const inputUploadImg = document.getElementById("input-upload-img");

    const fTitle = document.getElementById("f-title");
    const fFilename = document.getElementById("f-filename");
    const fDate = document.getElementById("f-date");
    const fUpdated = document.getElementById("f-updated");
    const fCategories = document.getElementById("f-categories");
    const fTags = document.getElementById("f-tags");
    const fCover = document.getElementById("f-cover");
    const fCoverThumb = document.getElementById("f-cover-thumb");
    const fDraft = document.getElementById("f-draft");
    const fBody = document.getElementById("f-body");
    const previewEl = document.getElementById("preview-pane");
    const panesEl = document.getElementById("editor-panes");
    const saveStateEl = document.getElementById("save-state");
    const wordCountEl = document.getElementById("word-count");
    const btnSave = document.getElementById("btn-save-post");
    const btnDelete = document.getElementById("btn-delete-post");
    const btnInsertUrl = document.getElementById("btn-insert-img-url");
    const btnUploadImg = document.getElementById("btn-upload-img");

    const imgModal = document.getElementById("img-url-modal");
    const modalImgUrl = document.getElementById("modal-img-url");
    const modalImgAlt = document.getElementById("modal-img-alt");
    const modalImgCancel = document.getElementById("modal-img-cancel");
    const modalImgInsert = document.getElementById("modal-img-insert");

    let allPosts = [];
    let filterMode = "all";
    let currentFilename = "";
    let currentIsNew = true;
    let currentExtra = {};
    let dirty = false;
    let previewTimer = null;

    const btnToggleMeta = document.getElementById("btn-toggle-meta");
    const metaGrid = document.getElementById("meta-grid");
    const metaSummary = document.getElementById("meta-summary");
    if (btnToggleMeta && metaGrid) {
      btnToggleMeta.addEventListener("click", () => {
        metaGrid.hidden = !metaGrid.hidden;
        btnToggleMeta.textContent = metaGrid.hidden ? "展开属性" : "收起属性";
      });
    }

    function updateMetaSummary() {
      if (!metaSummary) return;
      const parts = [];
      if (fDraft && fDraft.checked) parts.push("草稿");
      else parts.push("正式发布");
      if (fCategories && fCategories.value.trim()) parts.push(fCategories.value.trim());
      if (fTags && fTags.value.trim()) parts.push(fTags.value.split(",").filter(Boolean).length + " 标签");
      if (fCover && fCover.value.trim()) parts.push("已设封面");
      metaSummary.textContent = parts.join(" · ");
    }

    window.__oriRerenderPreview = () => {
      if (fBody && previewEl) renderMarkdownPreview(fBody.value, previewEl);
    };

    window.__oriHasUnsaved = () => dirty;
    window.addEventListener("beforeunload", (e) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    function setDirty(flag) {
      dirty = flag;
      if (saveStateEl) {
        saveStateEl.innerHTML = flag
          ? '<span class="dirty-dot">● 未保存</span>（按 Ctrl+S 保存）'
          : (currentIsNew ? "新建文章（尚未保存）" : "已保存：" + escHtml(currentFilename));
      }
    }

    function updateWordCount() {
      if (wordCountEl && fBody) {
        wordCountEl.textContent = fBody.value.length + " 字符";
      }
    }

    function updateCoverThumb() {
      if (!fCoverThumb || !fCover) return;
      const val = fCover.value.trim();
      if (!val) {
        fCoverThumb.hidden = true;
        return;
      }
      fCoverThumb.hidden = false;
      fCoverThumb.src = val.startsWith("/images/") ? "/blog" + val : val;
    }

    function schedulePreview() {
      updateWordCount();
      clearTimeout(previewTimer);
      previewTimer = setTimeout(() => {
        renderMarkdownPreview(fBody.value, previewEl);
      }, 180);
    }

    function renderPostList() {
      const q = (searchEl ? searchEl.value : "").trim().toLowerCase();
      const filtered = allPosts.filter((p) => {
        if (filterMode === "draft" && !p.draft) return false;
        if (filterMode === "published" && p.draft) return false;
        if (!q) return true;
        const hay = (p.title + " " + p.filename + " " + (p.tags || []).join(" ") + " " + (p.categories || []).join(" ")).toLowerCase();
        return hay.includes(q);
      });
      if (!filtered.length) {
        postListEl.innerHTML = '<div class="empty">没有匹配的文章</div>';
        return;
      }
      postListEl.innerHTML = filtered
        .map((p) => {
          const active = !currentIsNew && p.filename === currentFilename ? " active" : "";
          const draftBadge = p.draft ? '<span class="badge-draft">草稿</span>' : "";
          const cat = (p.categories || []).join(" / ");
          return (
            '<button type="button" class="post-item' + active + '" data-name="' + escHtml(p.filename) + '">' +
            '<span class="post-item-title">' + escHtml(p.title) + "</span>" +
            '<span class="post-item-meta">' + draftBadge +
            "<span>" + escHtml((p.date || "").slice(0, 10)) + "</span>" +
            (cat ? "<span>· " + escHtml(cat) + "</span>" : "") +
            "</span></button>"
          );
        })
        .join("");
      postListEl.querySelectorAll(".post-item").forEach((btn) => {
        btn.addEventListener("click", () => {
          const name = btn.getAttribute("data-name");
          if (dirty && !confirm("当前改动尚未保存，确定切换文章？")) return;
          loadPost(name);
        });
      });
    }

    async function loadPosts(selectName) {
      const data = await apiGet("/admin/api/posts");
      allPosts = data.posts || [];
      renderPostList();
      if (selectName) {
        await loadPost(selectName);
      } else if (!currentFilename && allPosts.length > 0 && currentIsNew && !dirty) {
        await loadPost(allPosts[0].filename);
      }
    }

    function fillEditor(post) {
      currentFilename = post.filename || "";
      currentIsNew = !post.filename;
      currentExtra = post.extra || {};
      const m = post.meta || {};
      fTitle.value = m.title || "";
      fFilename.value = post.filename || "";
      fDate.value = m.date || formatLocalNow();
      fUpdated.value = m.updated || "";
      fCategories.value = (m.categories || []).join(", ");
      fTags.value = (m.tags || []).join(", ");
      fCover.value = m.cover || "";
      fDraft.checked = Boolean(m.draft);
      fBody.value = post.body || "";
      if (btnDelete) btnDelete.disabled = currentIsNew;
      updateCoverThumb();
      updateMetaSummary();
      updateWordCount();
      renderMarkdownPreview(fBody.value, previewEl);
      setDirty(false);
      renderPostList();
    }

    async function loadPost(name) {
      try {
        const data = await apiGet("/admin/api/post?name=" + encodeURIComponent(name));
        fillEditor(data);
      } catch (err) {
        toast(err.message, "err");
      }
    }

    function newPost() {
      if (dirty && !confirm("当前改动尚未保存，确定新建文章？")) return;
      fillEditor({
        filename: "",
        extra: {},
        meta: {
          title: "",
          date: formatLocalNow(),
          updated: "",
          categories: [],
          tags: [],
          draft: true,
          cover: "",
        },
        body: "## 小节标题\n\n在这里开始写作...\n",
      });
      fTitle.focus();
    }

    async function saveCurrentPost() {
      const title = fTitle.value.trim();
      if (!title) {
        toast("请先填写文章标题", "err");
        fTitle.focus();
        return;
      }
      const payload = {
        filename: fFilename.value.trim(),
        old_filename: currentIsNew ? "" : currentFilename,
        is_new: currentIsNew,
        overwrite: !currentIsNew,
        meta: {
          title,
          date: fDate.value.trim() || formatLocalNow(),
          updated: fUpdated.value.trim(),
          categories: fCategories.value,
          tags: fTags.value,
          cover: fCover.value.trim(),
          draft: fDraft.checked,
        },
        extra: currentExtra,
        body: fBody.value,
      };
      try {
        btnSave.disabled = true;
        const saved = await apiPostJson("/admin/api/post", payload);
        fillEditor(saved);
        toast("文章已保存", "ok");
        await loadPosts(saved.filename);
        refreshStatus();
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btnSave.disabled = false;
      }
    }

    async function deleteCurrentPost() {
      if (currentIsNew || !currentFilename) return;
      if (!confirm("确定删除《" + (fTitle.value || currentFilename) + "》吗？\n（文件将移动到服务器回收站，不会直接永久抹除。）")) {
        return;
      }
      try {
        await apiPostJson("/admin/api/post/delete", { filename: currentFilename });
        toast("文章已移入回收站", "ok");
        currentFilename = "";
        currentIsNew = true;
        dirty = false;
        await loadPosts();
        if (allPosts.length === 0) newPost();
        refreshStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    }

    function insertAtCursor(before, after, placeholder) {
      const start = fBody.selectionStart || 0;
      const end = fBody.selectionEnd || 0;
      const selected = fBody.value.slice(start, end) || placeholder || "";
      const text = before + selected + (after || "");
      fBody.setRangeText(text, start, end, "end");
      fBody.focus();
      setDirty(true);
      schedulePreview();
    }

    async function uploadMdFiles(fileList) {
      const files = Array.from(fileList || []).filter((f) => f.name.toLowerCase().endsWith(".md"));
      if (!files.length) {
        toast("请选择 .md 文件", "err");
        return;
      }
      let overwrite = false;
      if (allPosts.some((p) => files.some((f) => f.name === p.filename))) {
        overwrite = confirm("存在同名 .md 文件，是否覆盖现有文章？\n点“取消”将跳过同名文件。");
      }
      const fd = new FormData();
      fd.append("overwrite", overwrite ? "true" : "false");
      files.forEach((f) => fd.append("files", f, f.name));
      try {
        const res = await apiPostForm("/admin/api/upload/md", fd);
        const saved = res.uploaded || [];
        const failed = res.errors || [];
        if (saved.length > 0) {
          toast("已上传 " + saved.length + " 篇文章", "ok");
          await loadPosts(saved[0].filename);
          refreshStatus();
        }
        if (failed.length > 0) {
          toast("部分失败：" + failed[0].name + " - " + failed[0].error, "err");
        }
      } catch (err) {
        toast(err.message, "err");
      }
    }

    async function uploadImageFile(file) {
      if (!file) return;
      const fd = new FormData();
      fd.append("file", file, file.name);
      try {
        toast("正在上传图片到服务器...", "");
        const res = await apiPostForm("/admin/api/upload/image", fd);
        insertAtCursor(res.markdown + "\n", "", "");
        toast("已上传并插入图片：" + res.filename, "ok");
        refreshStatus();
      } catch (err) {
        toast(err.message, "err");
      }
    }

    // Bind events
    [fTitle, fFilename, fDate, fUpdated, fCategories, fTags, fCover].forEach((el) => {
      if (el) el.addEventListener("input", () => {
        setDirty(true);
        if (el === fCover) updateCoverThumb();
        updateMetaSummary();
      });
    });
    if (fDraft) fDraft.addEventListener("change", () => { setDirty(true); updateMetaSummary(); });
    if (fBody) {
      fBody.addEventListener("input", () => { setDirty(true); schedulePreview(); });
      fBody.addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
          e.preventDefault();
          saveCurrentPost();
        }
        if (e.key === "Tab") {
          e.preventDefault();
          insertAtCursor("  ", "", "");
        }
      });
    }
    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveCurrentPost();
      }
    });

    if (searchEl) searchEl.addEventListener("input", renderPostList);
    tabButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        tabButtons.forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        filterMode = btn.getAttribute("data-filter") || "all";
        renderPostList();
      });
    });
    if (btnNew) btnNew.addEventListener("click", newPost);
    if (btnSave) btnSave.addEventListener("click", saveCurrentPost);
    if (btnDelete) btnDelete.addEventListener("click", deleteCurrentPost);
    if (btnUploadMd && inputUploadMd) {
      btnUploadMd.addEventListener("click", () => inputUploadMd.click());
      inputUploadMd.addEventListener("change", () => {
        uploadMdFiles(inputUploadMd.files);
        inputUploadMd.value = "";
      });
    }
    if (btnUploadImg && inputUploadImg) {
      btnUploadImg.addEventListener("click", () => inputUploadImg.click());
      inputUploadImg.addEventListener("change", () => {
        const file = inputUploadImg.files && inputUploadImg.files[0];
        if (file) uploadImageFile(file);
        inputUploadImg.value = "";
      });
    }

    // Drag & drop .md files on sidebar
    if (sidebarEl) {
      sidebarEl.addEventListener("dragover", (e) => {
        e.preventDefault();
        sidebarEl.classList.add("drag-over");
      });
      sidebarEl.addEventListener("dragleave", () => sidebarEl.classList.remove("drag-over"));
      sidebarEl.addEventListener("drop", (e) => {
        e.preventDefault();
        sidebarEl.classList.remove("drag-over");
        if (e.dataTransfer && e.dataTransfer.files) uploadMdFiles(e.dataTransfer.files);
      });
    }

    // Markdown toolbar buttons
    document.querySelectorAll("[data-md]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const kind = btn.getAttribute("data-md");
        if (kind === "bold") insertAtCursor("**", "**", "粗体");
        else if (kind === "italic") insertAtCursor("*", "*", "斜体");
        else if (kind === "h2") insertAtCursor("\n## ", "\n", "二级标题");
        else if (kind === "quote") insertAtCursor("\n> ", "\n", "引用内容");
        else if (kind === "code") insertAtCursor("`", "`", "code");
        else if (kind === "codeblock") insertAtCursor("\n```\n", "\n```\n", "code");
        else if (kind === "link") insertAtCursor("[", "](https://)", "链接文字");
        else if (kind === "more") insertAtCursor("\n<!-- more -->\n", "", "");
        else if (kind === "math") insertAtCursor("\n$$\n", "\n$$\n", "E = mc^2");
        else if (kind === "mermaid") insertAtCursor("\n```mermaid\n", "\n```\n", "flowchart LR\n  A --> B");
        else if (kind === "table") insertAtCursor("\n| 列1 | 列2 |\n| --- | --- |\n| 内容 | 内容 |\n", "", "");
      });
    });

    // View mode switchers
    document.querySelectorAll("[data-view-mode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.getAttribute("data-view-mode");
        panesEl.className = "editor-panes mode-" + mode;
        document.querySelectorAll("[data-view-mode]").forEach((b) => b.classList.remove("btn-primary"));
        btn.classList.add("btn-primary");
        if (mode !== "edit") renderMarkdownPreview(fBody.value, previewEl);
      });
    });

    // Insert image host URL modal
    if (btnInsertUrl && imgModal) {
      btnInsertUrl.addEventListener("click", () => {
        modalImgUrl.value = "";
        modalImgAlt.value = "";
        imgModal.hidden = false;
        modalImgUrl.focus();
      });
      modalImgCancel.addEventListener("click", () => { imgModal.hidden = true; });
      imgModal.addEventListener("click", (e) => { if (e.target === imgModal) imgModal.hidden = true; });
      modalImgInsert.addEventListener("click", () => {
        const url = modalImgUrl.value.trim();
        if (!url) {
          toast("请粘贴图床图片链接", "err");
          return;
        }
        const alt = modalImgAlt.value.trim() || "image";
        imgModal.hidden = true;
        insertAtCursor("![" + alt + "](" + url + ")\n", "", "");
      });
    }

    loadPosts().catch((err) => toast(err.message, "err"));
  }

  // ---------- SETTINGS PAGE ----------
  const settingsPage = document.getElementById("settings-page");
  if (settingsPage) {
    const tabsEl = document.getElementById("settings-tabs");
    const descEl = document.getElementById("settings-desc");
    const editorEl = document.getElementById("settings-editor");
    const btnSave = document.getElementById("btn-save-setting");
    const saveStateEl = document.getElementById("settings-save-state");
    let items = [];
    let activeKey = "";
    let dirty = false;

    window.__oriHasUnsaved = () => dirty;
    window.addEventListener("beforeunload", (e) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    function renderTabs() {
      tabsEl.innerHTML = items
        .map((it) => {
          const active = it.key === activeKey ? " active" : "";
          return '<button type="button" class="btn btn-sm' + active + '" data-key="' + escHtml(it.key) + '">' + escHtml(it.label) + "</button>";
        })
        .join("");
      tabsEl.querySelectorAll("button").forEach((b) => {
        b.addEventListener("click", () => {
          if (dirty && !confirm("当前配置尚未保存，确定切换？")) return;
          selectSetting(b.getAttribute("data-key"));
        });
      });
    }

    function selectSetting(key) {
      const it = items.find((x) => x.key === key);
      if (!it) return;
      activeKey = it.key;
      descEl.textContent = it.desc + "（保存前会自动校验格式并备份旧文件）";
      editorEl.value = it.content || "";
      dirty = false;
      saveStateEl.textContent = "正在编辑：" + it.key;
      renderTabs();
    }

    async function saveSetting() {
      if (!activeKey) return;
      try {
        btnSave.disabled = true;
        const res = await apiPostJson("/admin/api/settings", { key: activeKey, content: editorEl.value });
        const it = items.find((x) => x.key === activeKey);
        if (it) it.content = editorEl.value;
        dirty = false;
        saveStateEl.textContent = "已保存（" + res.saved_at + "）";
        toast("配置已保存并完成格式校验", "ok");
        refreshStatus();
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btnSave.disabled = false;
      }
    }

    editorEl.addEventListener("input", () => {
      dirty = true;
      saveStateEl.innerHTML = '<span class="dirty-dot">● 未保存</span>';
    });
    btnSave.addEventListener("click", saveSetting);
    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveSetting();
      }
    });

    apiGet("/admin/api/settings")
      .then((data) => {
        items = data.settings || [];
        if (items.length > 0) selectSetting(items[0].key);
      })
      .catch((err) => toast(err.message, "err"));
  }
})();
