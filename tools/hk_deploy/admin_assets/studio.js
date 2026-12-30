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
        const unsynced = Number(s.unsynced_total != null ? s.unsynced_total : (s.dirty_count + s.ahead));
        if (s.dirty_count > 0 || s.ahead > 0) {
          const parts = [];
          if (s.dirty_count > 0) parts.push("改动 " + s.dirty_count);
          if (s.ahead > 0) parts.push("待推 " + s.ahead);
          pillDirty.textContent = "未同步：" + parts.join(" · ");
          pillDirty.className = "status-pill warn";
        } else {
          pillDirty.textContent = "工作区干净";
          pillDirty.className = "status-pill ok";
        }
        const topBadge = document.getElementById("ori-top-sync-badge");
        if (topBadge) {
          if (unsynced > 0) {
            topBadge.hidden = false;
            topBadge.textContent = "待同步 " + unsynced;
            topBadge.style.color = "#d97706";
          } else {
            topBadge.hidden = true;
          }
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
    const btnHide = document.getElementById("btn-hide-post");
    const btnDelete = document.getElementById("btn-delete-post");
    const btnHistory = document.getElementById("btn-post-history");
    const btnOpenTrash = document.getElementById("btn-open-trash");
    const trashModal = document.getElementById("trash-modal");
    const trashListEl = document.getElementById("trash-list");
    const trashClose = document.getElementById("trash-modal-close");
    const btnClearTrash = document.getElementById("btn-clear-trash");
    const historyModal = document.getElementById("history-modal");
    const historyListEl = document.getElementById("history-list");
    const historyClose = document.getElementById("history-modal-close");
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
    let currentHidden = false;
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
      if (currentHidden) parts.push("已下架（仅服务器私密保存）");
      else if (fDraft && fDraft.checked) parts.push("草稿");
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

    const DRAFT_PREFIX = "ori_studio_draft:";
    function draftKey(fname) {
      return DRAFT_PREFIX + (fname || "__new__");
    }
    function persistDraftLocal() {
      try {
        localStorage.setItem(draftKey(currentFilename), JSON.stringify({
          title: fTitle.value,
          body: fBody.value,
          savedAt: Date.now(),
        }));
      } catch (_e) {}
    }
    function clearDraftLocal(fname) {
      try { localStorage.removeItem(draftKey(fname)); } catch (_e) {}
    }
    function setDirty(flag) {
      dirty = flag;
      if (flag) persistDraftLocal();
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

    async function togglePostHidden(fname, toHidden) {
      try {
        const res = await apiPostJson("/admin/api/post/hide", { filename: fname, hidden: toHidden });
        if (!currentIsNew && currentFilename === fname) {
          currentHidden = Boolean(res.hidden);
          if (btnHide) btnHide.textContent = currentHidden ? "恢复上架" : "下架隐藏";
          if (fDraft && !toHidden) fDraft.checked = false;
          updateMetaSummary();
        }
        await loadPosts();
        refreshStatus();
        const msg = toHidden
          ? "已下架（仅保存在服务器私密目录，不会推送到公开 GitHub）。\n是否立即发布主站使文章从线上消失（约 3 秒）？"
          : "已恢复为正式文章。\n是否立即发布主站使其重新上线（约 3 秒）？";
        if (confirm(msg)) {
          if (jobDrawer) jobDrawer.hidden = false;
          await apiPostJson("/admin/api/publish", {});
          toast(toHidden ? "正在发布主站以移除下架文章..." : "正在发布主站以上线文章...", "");
          startJobPolling();
        } else {
          toast(toHidden ? "已下架，稍后点「1. 发布主站」生效" : "已恢复，稍后点「1. 发布主站」生效", "ok");
        }
      } catch (err) {
        toast(err.message, "err");
      }
    }

    function parsePostSortTs(p) {
      if (typeof p.sort_ts === "number" && !Number.isNaN(p.sort_ts)) return p.sort_ts;
      const raw = String(p.date || "").trim().replace(/[./]/g, "-").replace("T", " ");
      const parsed = Date.parse(raw);
      return Number.isNaN(parsed) ? Number(p.mtime || 0) : parsed / 1000;
    }

    function renderPostList() {
      const q = (searchEl ? searchEl.value : "").trim().toLowerCase();
      const filtered = allPosts.filter((p) => {
        if (filterMode === "hidden" && !p.hidden) return false;
        if (filterMode === "draft" && (p.hidden || !p.draft)) return false;
        if (filterMode === "published" && (p.hidden || p.draft)) return false;
        if (!q) return true;
        const hay = (p.title + " " + p.filename + " " + (p.tags || []).join(" ") + " " + (p.categories || []).join(" ")).toLowerCase();
        return hay.includes(q);
      }).sort((a, b) => (parsePostSortTs(b) - parsePostSortTs(a)) || (Number(b.mtime || 0) - Number(a.mtime || 0)));
      if (!filtered.length) {
        postListEl.innerHTML = '<div class="empty">没有匹配的文章</div>';
        return;
      }
      postListEl.innerHTML = filtered
        .map((p) => {
          const active = !currentIsNew && p.filename === currentFilename ? " active" : "";
          const badge = p.hidden
            ? '<span class="badge-hidden">已下架</span>'
            : (p.draft ? '<span class="badge-draft">草稿</span>' : "");
          const cat = (p.categories || []).join(" / ");
          const actionBtn = p.hidden
            ? '<button type="button" class="post-draft-btn pub" data-hide-act="0" data-hide-file="' + escHtml(p.filename) + '">上架</button>'
            : (p.draft
              ? '<button type="button" class="post-draft-btn pub" data-toggle-draft="0" data-draft-file="' + escHtml(p.filename) + '">上线</button>'
              : '<button type="button" class="post-draft-btn hide" data-hide-act="1" data-hide-file="' + escHtml(p.filename) + '">下架</button>');
          return (
            '<div class="post-item' + active + '" role="button" tabindex="0" data-name="' + escHtml(p.filename) + '">' +
            '<span class="post-item-title">' + escHtml(p.title) + "</span>" +
            '<span class="post-item-meta">' + badge +
            "<span>" + escHtml((p.date || "").slice(0, 10)) + "</span>" +
            (cat ? "<span>· " + escHtml(cat) + "</span>" : "") +
            actionBtn +
            "</span></div>"
          );
        })
        .join("");
      postListEl.querySelectorAll(".post-item").forEach((btn) => {
        btn.addEventListener("click", (e) => {
          if (e.target.closest("[data-toggle-draft],[data-hide-act]")) return;
          const name = btn.getAttribute("data-name");
          if (dirty && !confirm("当前改动尚未保存，确定切换文章？")) return;
          loadPost(name);
        });
        btn.addEventListener("keydown", (e) => {
          if (e.key === "Enter" || e.key === " ") {
            if (e.target.closest("[data-toggle-draft],[data-hide-act]")) return;
            e.preventDefault();
            btn.click();
          }
        });
      });
      postListEl.querySelectorAll("[data-hide-act]").forEach((hbtn) => {
        hbtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          const fname = hbtn.getAttribute("data-hide-file");
          const toHidden = hbtn.getAttribute("data-hide-act") === "1";
          hbtn.disabled = true;
          try { await togglePostHidden(fname, toHidden); } finally { hbtn.disabled = false; }
        });
      });
      postListEl.querySelectorAll("[data-toggle-draft]").forEach((tbtn) => {
        tbtn.addEventListener("click", async (e) => {
          e.stopPropagation();
          const fname = tbtn.getAttribute("data-draft-file");
          const toDraft = tbtn.getAttribute("data-toggle-draft") === "1";
          try {
            tbtn.disabled = true;
            const res = await apiPostJson("/admin/api/post/draft", { filename: fname, draft: toDraft });
            toast(toDraft ? "已移入草稿箱（发布主站后隐藏）" : "已恢复为正式文章（发布主站后上线）", "ok");
            if (!currentIsNew && currentFilename === fname) {
              fDraft.checked = Boolean(res.meta && res.meta.draft);
              updateMetaSummary();
            }
            await loadPosts();
            refreshStatus();
          } catch (err) {
            toast(err.message, "err");
          } finally {
            tbtn.disabled = false;
          }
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
      currentHidden = Boolean(post.hidden);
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
      if (btnHistory) btnHistory.disabled = currentIsNew;
      if (btnHide) {
        btnHide.disabled = currentIsNew;
        btnHide.textContent = currentHidden ? "恢复上架" : "下架隐藏";
      }
      updateCoverThumb();
      updateMetaSummary();
      updateWordCount();
      renderMarkdownPreview(fBody.value, previewEl);
      setDirty(false);
      renderPostList();
      // Offer restoring newer local autosave draft if present
      if (post.filename) {
        try {
          const raw = localStorage.getItem(draftKey(post.filename));
          if (raw) {
            const d = JSON.parse(raw);
            if (d && typeof d.body === "string" && d.body !== (post.body || "")) {
              if (confirm("检测到这篇《" + (post.meta.title || post.filename) + "》有未保存的本地暂存草稿，是否恢复？")) {
                if (d.title) fTitle.value = d.title;
                fBody.value = d.body;
                renderMarkdownPreview(fBody.value, previewEl);
                setDirty(true);
              } else {
                clearDraftLocal(post.filename);
              }
            }
          }
        } catch (_e) {}
      }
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
        hidden: currentHidden,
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
        clearDraftLocal(currentFilename);
        clearDraftLocal(saved.filename);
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
    if (btnHide) btnHide.addEventListener("click", () => {
      if (currentIsNew || !currentFilename) return;
      togglePostHidden(currentFilename, !currentHidden);
    });
    if (btnDelete) btnDelete.addEventListener("click", deleteCurrentPost);

    // Trash modal
    async function loadTrashList() {
      if (!trashListEl) return;
      try {
        const res = await apiGet("/admin/api/trash");
        const items = res.items || [];
        if (!items.length) {
          trashListEl.innerHTML = '<div class="empty">回收站是空的</div>';
          return;
        }
        trashListEl.innerHTML = items.map((it) => (
          '<div class="srv-row" data-trash="' + escHtml(it.trash_name) + '">' +
          '<div><strong>' + escHtml(it.original_name) + '</strong><div class="muted" style="font-size:11.5px;">删除于 ' + escHtml(it.deleted_at) + ' · ' + Math.round(it.size / 1024 * 10) / 10 + ' KB</div></div>' +
          '<div class="studio-actions"><button type="button" class="btn btn-primary btn-sm" data-trash-act="restore">恢复</button><button type="button" class="btn btn-danger btn-sm" data-trash-act="delete">彻底删除</button></div></div>'
        )).join("");
        trashListEl.querySelectorAll("[data-trash-act]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const name = btn.closest("[data-trash]").getAttribute("data-trash");
            const act = btn.getAttribute("data-trash-act");
            if (act === "delete") {
              if (!confirm("彻底删除后无法恢复，确定继续？")) return;
              await apiPostJson("/admin/api/trash/delete", { trash_name: name });
              toast("已彻底删除", "ok");
            } else {
              await apiPostJson("/admin/api/trash/restore", { trash_name: name, overwrite: false });
              toast("已恢复文章", "ok");
              loadPosts();
            }
            loadTrashList();
          });
        });
      } catch (err) {
        toast(err.message, "err");
      }
    }
    if (btnOpenTrash && trashModal) {
      btnOpenTrash.addEventListener("click", () => { trashModal.hidden = false; loadTrashList(); });
      if (trashClose) trashClose.addEventListener("click", () => { trashModal.hidden = true; });
      trashModal.addEventListener("click", (e) => { if (e.target === trashModal) trashModal.hidden = true; });
    }
    if (btnClearTrash) {
      btnClearTrash.addEventListener("click", async () => {
        if (!confirm("确定清空整个回收站？所有文件将永久删除。")) return;
        const r = await apiPostJson("/admin/api/trash/delete", { clear_all: true });
        toast("已清空 " + (r.deleted_count || 0) + " 篇", "ok");
        loadTrashList();
      });
    }

    // History modal
    if (btnHistory && historyModal) {
      btnHistory.addEventListener("click", async () => {
        if (currentIsNew || !currentFilename) return;
        historyModal.hidden = false;
        historyListEl.innerHTML = '<div class="empty">读取 Git 历史...</div>';
        try {
          const r = await apiGet("/admin/api/post/history?name=" + encodeURIComponent(currentFilename));
          const list = r.history || [];
          if (!list.length) {
            historyListEl.innerHTML = '<div class="empty">这篇文章暂无 Git 提交记录</div>';
            return;
          }
          historyListEl.innerHTML = list.map((it) => (
            '<div class="srv-row"><div><strong>' + escHtml(it.subject) + '</strong><div class="muted" style="font-size:11.5px;">' + escHtml(it.date) + ' · ' + escHtml(it.author) + '</div></div><span class="status-pill">' + escHtml(it.hash) + '</span></div>'
          )).join("");
        } catch (err) {
          toast(err.message, "err");
        }
      });
      if (historyClose) historyClose.addEventListener("click", () => { historyModal.hidden = true; });
      historyModal.addEventListener("click", (e) => { if (e.target === historyModal) historyModal.hidden = true; });
    }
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

  // ---------- SETTINGS PAGE (Visual Form + Raw YAML/JSON) ----------
  const settingsPage = document.getElementById("settings-page");
  if (settingsPage) {
    const modeBtns = Array.from(document.querySelectorAll("[data-settings-mode]"));
    const visualPane = document.getElementById("settings-visual-pane");
    const rawPane = document.getElementById("settings-raw-pane");
    const btnSaveVisual = document.getElementById("btn-save-visual");
    const btnSaveRaw = document.getElementById("btn-save-setting");
    const tabsEl = document.getElementById("settings-tabs");
    const descEl = document.getElementById("settings-desc");
    const editorEl = document.getElementById("settings-editor");
    const saveStateEl = document.getElementById("settings-save-state");
    const navListEl = document.getElementById("vs-nav-list");
    const btnAddNav = document.getElementById("btn-add-nav");
    const widgetsEl = document.getElementById("vs-widgets");

    const WIDGET_LABELS = {
      about: "关于卡片",
      splitter: "分割线",
      toc: "文章目录",
      category: "分类列表",
      tagcloud: "标签聚合",
      posts: "最新文章",
    };

    let mode = "visual";
    let items = [];
    let activeKey = "";
    let navItems = [];
    let selectedWidgets = [];
    let dirty = false;

    const gv = (id) => document.getElementById(id);

    window.__oriHasUnsaved = () => dirty;
    window.addEventListener("beforeunload", (e) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    });

    function markDirty() {
      dirty = true;
      if (saveStateEl) saveStateEl.innerHTML = '<span class="dirty-dot">● 未保存</span>';
    }

    function setMode(next) {
      mode = next;
      modeBtns.forEach((b) => b.classList.toggle("active", b.getAttribute("data-settings-mode") === next));
      if (visualPane) visualPane.hidden = next !== "visual";
      if (rawPane) rawPane.hidden = next !== "raw";
      if (btnSaveVisual) btnSaveVisual.hidden = next !== "visual";
      if (btnSaveRaw) btnSaveRaw.hidden = next !== "raw";
      if (next === "raw" && items.length === 0) {
        apiGet("/admin/api/settings").then((data) => {
          items = data.settings || [];
          if (items.length > 0) selectSetting(items[0].key);
        }).catch((err) => toast(err.message, "err"));
      }
    }

    modeBtns.forEach((b) => {
      b.addEventListener("click", () => {
        if (dirty && !confirm("当前改动尚未保存，确定切换视图？")) return;
        setMode(b.getAttribute("data-settings-mode"));
      });
    });

    function renderWidgets() {
      if (!widgetsEl) return;
      widgetsEl.innerHTML = Object.keys(WIDGET_LABELS)
        .map((key) => {
          const checked = selectedWidgets.includes(key) ? " checked" : "";
          return (
            '<label class="vs-chip"><input type="checkbox" data-widget="' + key + '"' + checked + ">" +
            "<span>" + escHtml(WIDGET_LABELS[key]) + "</span></label>"
          );
        })
        .join("");
      widgetsEl.querySelectorAll("input[data-widget]").forEach((cb) => {
        cb.addEventListener("change", () => {
          const k = cb.getAttribute("data-widget");
          if (cb.checked && !selectedWidgets.includes(k)) selectedWidgets.push(k);
          else if (!cb.checked) selectedWidgets = selectedWidgets.filter((x) => x !== k);
          markDirty();
        });
      });
    }

    function renderNavList() {
      if (!navListEl) return;
      navListEl.innerHTML = navItems
        .map((it, idx) => (
          '<div class="vs-nav-row" data-idx="' + idx + '">' +
          '<input type="text" data-nav="label" placeholder="名称" value="' + escHtml(it.label) + '">' +
          '<input type="text" data-nav="icon" placeholder="图标 (home/tags)" value="' + escHtml(it.icon) + '">' +
          '<input type="text" data-nav="url" placeholder="/archives/" value="' + escHtml(it.url) + '">' +
          '<button type="button" class="btn btn-danger btn-sm" data-nav-del="' + idx + '">删</button>' +
          "</div>"
        ))
        .join("");
      navListEl.querySelectorAll("input[data-nav]").forEach((inp) => {
        inp.addEventListener("input", () => {
          const row = inp.closest(".vs-nav-row");
          const i = Number(row.getAttribute("data-idx"));
          navItems[i][inp.getAttribute("data-nav")] = inp.value;
          markDirty();
        });
      });
      navListEl.querySelectorAll("[data-nav-del]").forEach((btn) => {
        btn.addEventListener("click", () => {
          navItems.splice(Number(btn.getAttribute("data-nav-del")), 1);
          renderNavList();
          markDirty();
        });
      });
    }

    if (btnAddNav) {
      btnAddNav.addEventListener("click", () => {
        navItems.push({ label: "新菜单", icon: "link", url: "/" });
        renderNavList();
        markDirty();
      });
    }

    function fillVisual(data) {
      const h = data.hexo || {};
      const t = data.theme || {};
      const g = data.gateway || {};
      const it = data.interaction || {};
      gv("vs-views-enabled").checked = Boolean(it.views_enabled);
      gv("vs-comments-enabled").checked = Boolean(it.comments_enabled);
      gv("vs-comments-mod").checked = Boolean(it.comments_moderation);
      if (gv("vs-default-accent")) gv("vs-default-accent").value = it.default_accent || "aurora";
      if (gv("vs-default-season")) gv("vs-default-season").value = it.default_season || "auto";

      gv("vs-h-title").value = h.title || "";
      gv("vs-h-subtitle").value = h.subtitle || "";
      gv("vs-h-author").value = h.author || "";
      gv("vs-h-lang").value = h.language || "zh-CN";
      gv("vs-h-perpage").value = h.per_page || 10;
      gv("vs-h-order").value = h.order_by || "-date";
      gv("vs-h-updated").value = h.updated_option || "date";
      gv("vs-h-defcat").value = h.default_category || "uncategorized";
      gv("vs-h-desc").value = h.description || "";
      gv("vs-h-drafts").checked = Boolean(h.render_drafts);

      gv("vs-t-avatar").value = t.avatar || "";
      gv("vs-t-favicon").value = t.favicon || "";
      gv("vs-t-banner-l").value = t.banner_light || "";
      gv("vs-t-banner-d").value = t.banner_dark || "";
      gv("vs-t-bg-l").value = t.bg_light || "";
      gv("vs-t-bg-d").value = t.bg_dark || "";
      gv("vs-t-defcover").value = t.default_cover || "";
      gv("vs-t-uptime").value = t.uptime_since || "";
      gv("vs-t-uptext").value = t.uptime_text || "";
      gv("vs-t-autohide").checked = Boolean(t.nav_auto_hide);

      navItems = Array.isArray(t.nav_items) ? t.nav_items.map((x) => ({ ...x })) : [];
      selectedWidgets = Array.isArray(t.sidebar_widgets) ? [...t.sidebar_widgets] : [];
      renderNavList();
      renderWidgets();

      gv("vs-g-public").value = g.publicUrl || "";
      gv("vs-g-path").value = g.hkBlogPath || "/blog/";
      gv("vs-g-edge").value = g.edgeOneUrl || "";
      gv("vs-g-gh").value = g.githubPagesUrl || "";
      gv("vs-g-domain").value = g.nginxServerName || "";

      dirty = false;
      saveStateEl.textContent = "可视化配置已加载";
    }

    async function saveVisual() {
      const payload = {
        interaction: {
          views_enabled: gv("vs-views-enabled").checked,
          comments_enabled: gv("vs-comments-enabled").checked,
          comments_moderation: gv("vs-comments-mod").checked,
          default_accent: gv("vs-default-accent") ? gv("vs-default-accent").value : "aurora",
          default_season: gv("vs-default-season") ? gv("vs-default-season").value : "auto",
        },
        hexo: {
          title: gv("vs-h-title").value,
          subtitle: gv("vs-h-subtitle").value,
          author: gv("vs-h-author").value,
          language: gv("vs-h-lang").value,
          per_page: Number(gv("vs-h-perpage").value || 10),
          order_by: gv("vs-h-order").value,
          updated_option: gv("vs-h-updated").value,
          default_category: gv("vs-h-defcat").value,
          description: gv("vs-h-desc").value,
          render_drafts: gv("vs-h-drafts").checked,
        },
        theme: {
          avatar: gv("vs-t-avatar").value,
          favicon: gv("vs-t-favicon").value,
          banner_light: gv("vs-t-banner-l").value,
          banner_dark: gv("vs-t-banner-d").value,
          bg_light: gv("vs-t-bg-l").value,
          bg_dark: gv("vs-t-bg-d").value,
          default_cover: gv("vs-t-defcover").value,
          uptime_since: gv("vs-t-uptime").value,
          uptime_text: gv("vs-t-uptext").value,
          nav_auto_hide: gv("vs-t-autohide").checked,
          nav_items: navItems,
          sidebar_widgets: selectedWidgets,
        },
        gateway: {
          publicUrl: gv("vs-g-public").value,
          hkBlogPath: gv("vs-g-path").value,
          edgeOneUrl: gv("vs-g-edge").value,
          githubPagesUrl: gv("vs-g-gh").value,
          nginxServerName: gv("vs-g-domain").value,
        },
      };
      try {
        btnSaveVisual.disabled = true;
        const res = await apiPostJson("/admin/api/settings/visual", payload);
        dirty = false;
        saveStateEl.textContent = "已保存（" + res.saved_at + "）";
        toast("设置已保存！互动开关已立即生效，站点配置点「1. 发布主站」生效。", "ok");
        refreshStatus();
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btnSaveVisual.disabled = false;
      }
    }

    if (visualPane) {
      visualPane.querySelectorAll("input,select,textarea").forEach((el) => {
        el.addEventListener("input", markDirty);
        el.addEventListener("change", markDirty);
      });
    }
    if (btnSaveVisual) btnSaveVisual.addEventListener("click", saveVisual);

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
        btnSaveRaw.disabled = true;
        const res = await apiPostJson("/admin/api/settings", { key: activeKey, content: editorEl.value });
        const it = items.find((x) => x.key === activeKey);
        if (it) it.content = editorEl.value;
        dirty = false;
        saveStateEl.textContent = "已保存（" + res.saved_at + "）";
        toast("源码已保存并校验通过", "ok");
        refreshStatus();
      } catch (err) {
        toast(err.message, "err");
      } finally {
        btnSaveRaw.disabled = false;
      }
    }

    editorEl.addEventListener("input", markDirty);
    if (btnSaveRaw) btnSaveRaw.addEventListener("click", saveSetting);
    window.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (mode === "visual") saveVisual();
        else saveSetting();
      }
    });

    apiGet("/admin/api/settings/visual")
      .then(fillVisual)
      .catch((err) => toast(err.message, "err"));
  }

  // ---------- COMMENTS MANAGEMENT PAGE ----------
  const commentsPage = document.getElementById("comments-page");
  if (commentsPage) {
    const listEl = document.getElementById("cm-list");
    const countEl = document.getElementById("cm-count");
    const filterBtns = Array.from(document.querySelectorAll("#cm-filters button"));
    const cbViews = document.getElementById("cm-views-enabled");
    const cbComments = document.getElementById("cm-comments-enabled");
    const cbMod = document.getElementById("cm-comments-mod");
    let curStatus = "all";

    async function saveOpts() {
      try {
        await apiPostJson("/admin/api/interaction", {
          views_enabled: cbViews.checked,
          comments_enabled: cbComments.checked,
          comments_moderation: cbMod.checked,
        });
        toast("互动开关已立即生效", "ok");
      } catch (err) {
        toast(err.message, "err");
      }
    }
    [cbViews, cbComments, cbMod].forEach((cb) => { if (cb) cb.addEventListener("change", saveOpts); });

    async function loadComments() {
      try {
        const data = await apiGet("/admin/api/comments?status=" + encodeURIComponent(curStatus));
        const opts = data.options || {};
        if (cbViews) cbViews.checked = Boolean(opts.views_enabled);
        if (cbComments) cbComments.checked = Boolean(opts.comments_enabled);
        if (cbMod) cbMod.checked = Boolean(opts.comments_moderation);
        const list = data.comments || [];
        if (countEl) countEl.textContent = list.length + " 条";
        if (!list.length) {
          listEl.innerHTML = '<div class="empty">当前筛选下暂无评论</div>';
          return;
        }
        const statusMap = { approved: "已通过", pending: "待审核", hidden: "已隐藏" };
        listEl.innerHTML = list
          .map((c) => {
            const stCls = c.status === "approved" ? "ok" : c.status === "pending" ? "warn" : "err";
            const badge = c.is_admin ? '<span class="cm-badge-admin">博主</span>' : "";
            return (
              '<div class="cm-card" data-id="' + c.id + '" data-path="' + escHtml(c.path) + '">' +
              '<div class="cm-head">' +
              '<div><span class="cm-author">' + escHtml(c.nickname) + "</span> " + badge +
              ' <span class="muted">· ' + escHtml(c.created_at) + " · " + escHtml(c.ip) + "</span></div>" +
              '<div class="studio-actions"><span class="status-pill ' + stCls + '">' + (statusMap[c.status] || c.status) + "</span>" +
              '<a class="status-pill" href="/blog' + escHtml(c.path) + '" target="_blank" rel="noreferrer">' + escHtml(c.path) + "</a></div>" +
              "</div>" +
              '<p class="cm-body">' + escHtml(c.content) + "</p>" +
              '<div class="cm-actions">' +
              (c.status !== "approved" ? '<button type="button" class="btn btn-primary btn-sm" data-cm-act="approve">通过</button>' : "") +
              (c.status !== "hidden" ? '<button type="button" class="btn btn-sm" data-cm-act="hide">隐藏</button>' : "") +
              '<button type="button" class="btn btn-sm" data-cm-act="reply">回复</button>' +
              '<button type="button" class="btn btn-danger btn-sm" data-cm-act="delete">删除</button>' +
              "</div></div>"
            );
          })
          .join("");
        listEl.querySelectorAll("[data-cm-act]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const card = btn.closest(".cm-card");
            const act = btn.getAttribute("data-cm-act");
            const id = Number(card.getAttribute("data-id"));
            const path = card.getAttribute("data-path");
            if (act === "delete" && !confirm("确定永久删除这条评论？")) return;
            if (act === "reply") {
              const text = prompt("以博主身份回复该文章：", "");
              if (!text || !text.trim()) return;
              await apiPostJson("/admin/api/comments/action", { action: "reply", path, content: text.trim() });
              toast("已发布博主回复", "ok");
              loadComments();
              return;
            }
            await apiPostJson("/admin/api/comments/action", { action: act, id });
            toast("操作完成", "ok");
            loadComments();
          });
        });
      } catch (err) {
        toast(err.message, "err");
      }
    }

    filterBtns.forEach((b) => {
      b.addEventListener("click", () => {
        filterBtns.forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        curStatus = b.getAttribute("data-status");
        loadComments();
      });
    });

    loadComments();
  }

  // ---------- SERVER STATUS PAGE ----------
  const serverPage = document.getElementById("server-page");
  if (serverPage) {
    const autoCb = document.getElementById("srv-auto");
    const refreshBtn = document.getElementById("srv-refresh");
    let srvTimer = null;

    function setGauge(prefix, pct, subText) {
      const pctEl = document.getElementById(prefix + "-pct");
      const barEl = document.getElementById(prefix + "-bar");
      const subEl = document.getElementById(prefix + "-sub");
      const val = Math.max(0, Math.min(100, Number(pct || 0)));
      if (pctEl) pctEl.textContent = val.toFixed(1) + "%";
      if (barEl) {
        barEl.style.width = Math.max(2, val) + "%";
        barEl.classList.toggle("warn", val >= 85);
      }
      if (subEl && subText !== undefined) subEl.textContent = subText;
    }

    async function loadServer() {
      try {
        const d = await apiGet("/admin/api/server");
        document.getElementById("srv-host").textContent = "主机：" + d.hostname + " (" + d.kernel + ")";
        document.getElementById("srv-uptime").textContent = "连续运行：" + d.uptime;
        document.getElementById("srv-load").textContent = "负载：" + (d.load || []).join(" / ");
        setGauge("srv-cpu", d.cpu_percent, d.cpu_cores + " 核 CPU · 负载 " + (d.load ? d.load[0] : 0));
        setGauge("srv-mem", d.mem.percent, d.mem.used_mb + " / " + d.mem.total_mb + " MB（可用 " + d.mem.avail_mb + " MB）");
        setGauge("srv-swap", d.swap.percent, d.swap.used_mb + " / " + d.swap.total_mb + " MB");
        setGauge("srv-disk", d.disk.percent, d.disk.used_gb + " / " + d.disk.total_gb + " GB（剩余 " + d.disk.free_gb + " GB）");

        const svcEl = document.getElementById("srv-services");
        svcEl.innerHTML = (d.services || [])
          .map((sv) => {
            const ok = sv.status === "active";
            return (
              '<div class="srv-row"><span><strong>' + escHtml(sv.label) + "</strong> <span class=\"muted\">(" + escHtml(sv.name) + ")</span></span>" +
              '<span class="status-pill ' + (ok ? "ok" : "err") + '">' + escHtml(sv.status) + "</span></div>"
            );
          })
          .join("");

        const sslDays = d.ssl && d.ssl.days_left !== null ? "剩余 " + d.ssl.days_left + " 天" : d.ssl ? d.ssl.expires_at : "-";
        const sslCls = d.ssl && d.ssl.days_left !== null && d.ssl.days_left < 20 ? "warn" : "ok";
        const b = d.blog || {};
        const rt = d.runtime || {};
        const ab = d.auto_backup || {};
        document.getElementById("srv-info").innerHTML = [
          ["HTTPS 证书 (" + ((d.ssl && d.ssl.domain) || "-") + ")", '<span class="status-pill ' + sslCls + '">' + escHtml(sslDays) + "</span>"],
          ["累计流量 (入 / 出)", escHtml(d.net.rx_gb + " GB / " + d.net.tx_gb + " GB")],
          ["运行环境", escHtml("Node " + rt.node + " · Python " + rt.python)],
          ["博客文章 / 已下架 / 草稿 / 评论 / 总阅读", escHtml((b.posts || 0) + " 篇 · " + (b.hidden || 0) + " 下架 · " + (b.drafts || 0) + " 草稿 · " + (b.comments || 0) + " 条 · " + (b.total_views || 0) + " 次")],
          ["SQLite 数据库体积", escHtml((b.db_kb || 0) + " KB")],
          ["每周自动备份", escHtml(ab.count ? (ab.count + " 份（最新 " + ab.latest_at + " · " + ab.latest_kb + " KB）") : "暂无快照")],
        ]
          .map((pair) => '<div class="srv-row"><span class="muted">' + escHtml(pair[0]) + "</span><strong>" + pair[1] + "</strong></div>")
          .join("");

        document.getElementById("srv-time").textContent = "上次采样时间：" + d.checked_at;
      } catch (err) {
        toast(err.message, "err");
      }
    }

    function syncTimer() {
      clearInterval(srvTimer);
      srvTimer = null;
      if (autoCb && autoCb.checked) srvTimer = setInterval(loadServer, 5000);
    }

    if (autoCb) autoCb.addEventListener("change", syncTimer);
    if (refreshBtn) refreshBtn.addEventListener("click", loadServer);
    loadServer();
    syncTimer();
  }
})();
