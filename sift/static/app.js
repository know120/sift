/* Sift — Client-side SPA logic */

const state = {
  query: "",
  bucket: "all",
  sources: "",
  folderId: "",
  timeframe: "any",
  sort: "relevance",
  results: [],
  selectedIndex: -1,
  activeFileId: null,
  activeRemoteItem: null,
  status: null,
  folders: [],
  settings: null,
  fsPath: null,
  fsParent: null,
  searchTimer: null,
  authPollTimer: null,
  wasIndexing: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function formatBytes(bytes) {
  const n = Math.max(0, Number(bytes) || 0);
  const units = ["B", "KB", "MB", "GB", "TB"];
  let val = n;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i += 1;
  }
  return i === 0 ? `${Math.round(val)} B` : `${val.toFixed(1)} ${units[i]}`;
}

function formatDate(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

function highlightTerms(text, query) {
  const safe = escapeHtml(text || "");
  const terms = (query || "")
    .toLowerCase()
    .split(/[^a-z0-9_]+/)
    .filter((t) => t.length >= 2);
  if (!terms.length) return safe;
  const unique = [...new Set(terms)].sort((a, b) => b.length - a.length).slice(0, 8);
  const pattern = new RegExp(`(${unique.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
  return safe.replace(pattern, "<mark>$1</mark>");
}

function showToast(message, isError = false) {
  const container = $("toast-container");
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 3400);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    throw new Error((data && (data.detail || data.message)) || `Request failed (${res.status})`);
  }
  return data;
}

// ── Theme ──────────────────────────────────────────────────────────────────

function initTheme() {
  const saved = localStorage.getItem("sift-theme");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = saved || (prefersDark ? "dark" : "light");
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("sift-theme", next);
}

// ── Status & Home State ────────────────────────────────────────────────────

async function refreshStatusAndFolders() {
  try {
    const [st, fo] = await Promise.all([api("/api/status"), api("/api/folders")]);
    state.status = st;
    state.folders = fo.folders || [];
    renderStatus();
    renderFolderSelect();
    if (!state.query.trim()) {
      await renderHomeState();
    }
  } catch (err) {
    showToast(`Could not load status: ${err.message}`, true);
  }
}

function renderStatus() {
  const st = state.status;
  if (!st) return;

  const stats = st.stats;
  $("folders-count-badge").textContent = String(stats.folder_count);

  const engineLabel = $("engine-label");
  const dot = $("engine-dot");
  if (st.cloud && st.cloud.enabled) {
    engineLabel.textContent = `Local + ${st.cloud.provider === "gemini" ? "Gemini" : "OpenAI"}`;
    dot.classList.add("cloud");
  } else if (st.embeddings && st.embeddings.has_sentence_transformers) {
    engineLabel.textContent = st.embeddings.has_clip ? "Local AI + CLIP" : "Local AI";
    dot.classList.remove("cloud");
  } else if (st.embeddings && st.embeddings.has_fastembed) {
    engineLabel.textContent = "Local FastEmbed";
    dot.classList.remove("cloud");
  } else {
    engineLabel.textContent = "Local Hybrid";
    dot.classList.remove("cloud");
  }

  const osName = st.os ? st.os.system : "";
  const statsLine = $("index-stats-line");
  if (stats.total_files === 0) {
    statsLine.textContent = `Running locally on ${osName} · No files indexed yet`;
  } else {
    const parts = [
      `${stats.total_files.toLocaleString()} file${stats.total_files === 1 ? "" : "s"} indexed`,
      `${stats.folder_count} folder${stats.folder_count === 1 ? "" : "s"}`,
      formatBytes(stats.total_bytes),
    ];
    if (st.index && st.index.watcher_active) parts.push("Live watch on");
    statsLine.textContent = parts.join(" · ");
  }

  updateIndexingBanner(st.index);
}

function updateIndexingBanner(idx) {
  const banner = $("indexing-banner");
  if (!idx) {
    banner.hidden = true;
    return;
  }
  if (idx.running) {
    state.wasIndexing = true;
    banner.hidden = false;
    const total = Math.max(0, idx.total || 0);
    const proc = Math.max(0, idx.processed || 0);
    const pct = total > 0 ? Math.min(100, Math.round((proc / total) * 100)) : 12;
    $("banner-status-text").textContent = idx.folder_label ? `Indexing ${idx.folder_label}…` : "Indexing folders…";
    $("banner-current-file").textContent = idx.current_file || "";
    $("banner-progress-bar").style.width = `${pct}%`;
    $("banner-progress-count").textContent = total > 0 ? `${proc}/${total}` : `${proc}`;
  } else {
    banner.hidden = true;
    if (state.wasIndexing) {
      state.wasIndexing = false;
      const msg = idx.last_error
        ? `Indexing stopped: ${idx.last_error}`
        : `Indexing complete — ${idx.indexed} updated, ${idx.skipped} unchanged`;
      showToast(msg, Boolean(idx.last_error));
      refreshStatusAndFolders();
      if ($("folders-modal-backdrop").hidden === false) {
        renderFoldersModalList();
      }
      if (state.query.trim()) {
        executeSearch();
      }
    }
  }
}

function connectIndexEvents() {
  const es = new EventSource("/api/index/events");
  es.onmessage = (ev) => {
    try {
      const idx = JSON.parse(ev.data);
      updateIndexingBanner(idx);
    } catch {
      // ignore malformed event
    }
  };
  es.onerror = () => {
    // EventSource reconnects automatically
  };
}

function renderFolderSelect() {
  const sel = $("filter-folder");
  const prev = sel.value;
  sel.innerHTML = `<option value="">All folders</option>`;
  for (const fo of state.folders) {
    const opt = document.createElement("option");
    opt.value = String(fo.id);
    opt.textContent = `${fo.label} (${fo.actual_file_count || 0})`;
    sel.appendChild(opt);
  }
  sel.value = prev;
}

async function renderHomeState() {
  const hasFiles = state.status && state.status.stats.total_files > 0;
  const hasFolders = state.folders.length > 0;
  $("results-section").hidden = true;
  $("filters-bar").hidden = true;
  $("app-shell-root")?.classList.remove("results-active");
  document.querySelector(".app-shell").classList.remove("results-active");

  if (!hasFolders && !hasFiles) {
    $("onboarding-card").hidden = false;
    $("recent-section").hidden = true;
    return;
  }

  $("onboarding-card").hidden = true;
  if (!hasFiles) {
    $("recent-section").hidden = true;
    return;
  }

  try {
    const data = await api("/api/recent?limit=8");
    const grid = $("recent-grid");
    grid.innerHTML = "";
    for (const file of data.files || []) {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "recent-card";
      const visual = file.has_thumbnail
        ? `<img class="recent-thumb" src="/api/files/${file.id}/thumbnail?size=360" alt="${escapeHtml(file.name)}" loading="lazy" />`
        : `<div class="recent-icon-box">${escapeHtml((file.ext || file.category || "file").replace(".", "").slice(0, 5).toUpperCase())}</div>`;
      card.innerHTML = `
        ${visual}
        <div class="recent-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</div>
        <div class="recent-meta">${escapeHtml(file.folder_label)} · ${formatDate(file.modified_at)}</div>
      `;
      card.addEventListener("click", () => openPreview(file.id));
      grid.appendChild(card);
    }
    $("recent-section").hidden = !(data.files && data.files.length);
  } catch {
    $("recent-section").hidden = true;
  }
}

// ── Search ─────────────────────────────────────────────────────────────────

async function executeSearch() {
  const q = $("search-input").value.trim();
  state.query = q;
  $("search-clear-btn").hidden = !q;

  if (!q) {
    state.results = [];
    state.selectedIndex = -1;
    await renderHomeState();
    return;
  }

  document.querySelector(".app-shell").classList.add("results-active");
  $("onboarding-card").hidden = true;
  $("recent-section").hidden = true;
  $("filters-bar").hidden = false;
  $("results-section").hidden = false;

  const params = new URLSearchParams({
    q,
    bucket: state.bucket,
    timeframe: state.timeframe,
    sort: state.sort,
    limit: "50",
  });
  if (state.folderId) params.set("folder_id", state.folderId);
  if (state.sources) params.set("sources", state.sources);

  $("results-summary-text").textContent = "Searching…";
  try {
    const data = await api(`/api/search?${params.toString()}`);
    state.results = data.results || [];
    state.selectedIndex = -1;
    renderResults(data);
  } catch (err) {
    $("results-summary-text").textContent = "Search failed";
    showToast(err.message, true);
  }
}

function renderResults(data) {
  const count = data.total || 0;
  $("results-summary-text").textContent = `${count} result${count === 1 ? "" : "s"} in ${data.took_ms} ms`;
  $("results-engine-note").textContent = data.cloud_used ? `${data.engine} (reranked)` : data.engine;

  const notesEl = $("results-notes");
  if (data.notes && data.notes.length) {
    notesEl.textContent = data.notes.join(" · ");
    notesEl.hidden = false;
  } else {
    notesEl.hidden = true;
  }

  const list = $("results-list");
  list.innerHTML = "";
  $("empty-results").hidden = state.results.length > 0;

  state.results.forEach((item, idx) => {
    const card = document.createElement("article");
    card.className = "result-card";
    card.tabIndex = 0;
    card.dataset.index = String(idx);

    const extLabel = item.is_remote
      ? (item.category === "mail" ? "MAIL" : item.category === "chat" ? "CHAT" : "CLOUD")
      : (item.ext || item.category || "file").replace(".", "").slice(0, 5) || "file";
    const visual = item.has_thumbnail
      ? `<img class="result-thumb" src="/api/files/${item.id}/thumbnail?size=240" alt="" loading="lazy" />`
      : `<div class="result-icon cat-${escapeHtml(item.category)}">${escapeHtml(extLabel)}</div>`;

    const sourcePill = item.is_remote
      ? `<span class="source-pill">${escapeHtml(item.source_label || item.source)}</span>`
      : "";

    const reasonsHtml = (item.reasons || [])
      .map((r) => `<span class="reason-tag${r === "Cloud AI" ? " cloud" : ""}">${escapeHtml(r)}</span>`)
      .join("");

    const noteHtml = item.match_note
      ? `<div class="result-note">AI match: ${escapeHtml(item.match_note)}</div>`
      : "";

    const snippetHtml = item.snippet
      ? `<p class="result-snippet">${highlightTerms(item.snippet, data.query)}</p>`
      : "";

    const subLine = item.is_remote
      ? `${escapeHtml(item.source_label || "")}${item.sender ? " · " + escapeHtml(item.sender) : ""}`
      : `${escapeHtml(item.folder_label)} · ${escapeHtml(item.metadata?.relative_path || item.path)}`;

    const pct = Math.round(item.score || 0);

    card.innerHTML = `
      ${visual}
      <div class="result-body">
        <div class="result-title-line">
          ${sourcePill}
          <span class="result-name">${highlightTerms(item.name, data.query)}</span>
        </div>
        <div class="result-path" title="${escapeHtml(item.path)}">${subLine}</div>
        ${snippetHtml}
        ${noteHtml}
        <div class="result-footer">
          ${reasonsHtml}
          ${item.size ? `<span>${formatBytes(item.size)}</span><span>·</span>` : ""}
          <span>${formatDate(item.modified_at)}</span>
        </div>
      </div>
      <div class="result-score-col">
        <div class="score-pct">${pct}%</div>
        <div class="score-meter"><div class="score-meter-fill" style="width:${pct}%"></div></div>
      </div>
    `;

    card.addEventListener("click", () => (item.is_remote ? openRemotePreview(item) : openPreview(item.id)));
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter") item.is_remote ? openRemotePreview(item) : openPreview(item.id);
    });
    list.appendChild(card);
  });
}

function updateSelectedResult() {
  document.querySelectorAll(".result-card").forEach((el, idx) => {
    el.classList.toggle("selected", idx === state.selectedIndex);
    if (idx === state.selectedIndex) {
      el.scrollIntoView({ block: "nearest" });
    }
  });
}

// ── File Preview Drawer ────────────────────────────────────────────────────

function openRemotePreview(item) {
  state.activeFileId = null;
  state.activeRemoteItem = item;
  $("preview-backdrop").hidden = false;
  $("preview-drawer").hidden = false;
  $("preview-cat-badge").textContent = `${item.source_label || item.source} · ${item.category}`;
  $("preview-filename").textContent = item.name;
  $("preview-path").textContent = item.web_url || item.path;
  $("preview-image-box").hidden = true;
  $("preview-content-block").hidden = true;
  $("preview-open-btn").textContent = "Open in browser";
  $("preview-reveal-btn").hidden = true;
  $("preview-reindex-btn").hidden = true;
  $("preview-describe-ai-btn").hidden = true;
  $("preview-description-text").textContent = item.snippet || item.summary || "No preview text available.";

  const metaEntries = [
    ["Source", item.source_label || item.source],
    ["Type", item.category],
    ["Modified", formatDate(item.modified_at)],
  ];
  if (item.sender) metaEntries.push(["From / Owner", item.sender]);
  if (item.size) metaEntries.push(["Size", formatBytes(item.size)]);
  if (item.metadata?.relative_path) metaEntries.push(["Location", item.metadata.relative_path]);
  $("preview-meta-grid").innerHTML = metaEntries
    .map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd>`)
    .join("");
}

async function openPreview(fileId) {
  state.activeFileId = fileId;
  state.activeRemoteItem = null;
  $("preview-open-btn").textContent = "Open file";
  $("preview-reveal-btn").hidden = false;
  $("preview-reindex-btn").hidden = false;
  $("preview-describe-ai-btn").hidden = false;
  $("preview-backdrop").hidden = false;
  $("preview-drawer").hidden = false;
  $("preview-filename").textContent = "Loading…";
  $("preview-code-content").textContent = "";

  try {
    const file = await api(`/api/files/${fileId}`);
    $("preview-cat-badge").textContent = `${file.category} ${file.ext || ""}`.trim();
    $("preview-filename").textContent = file.name;
    $("preview-path").textContent = file.path;

    const imgBox = $("preview-image-box");
    const swatches = $("preview-color-swatches");
    if (file.has_thumbnail) {
      $("preview-image").src = `/api/files/${file.id}/thumbnail?size=900`;
      imgBox.hidden = false;
      const colors = file.metadata?.dominant_colors || [];
      if (colors.length) {
        swatches.innerHTML =
          `<span class="muted">Palette:</span>` +
          colors.map((c) => `<span class="color-pill"><span class="color-dot" style="background:${escapeHtml(c)}"></span>${escapeHtml(c)}</span>`).join("");
        swatches.hidden = false;
      } else {
        swatches.hidden = true;
      }
    } else {
      imgBox.hidden = true;
    }

    $("preview-description-text").textContent =
      file.ai_description || file.summary || "No description generated yet.";

    const contentBlock = $("preview-content-block");
    if (file.full_text_preview && file.full_text_preview.trim()) {
      $("preview-code-content").textContent = file.full_text_preview;
      $("preview-content-hint").textContent =
        file.full_text_preview.length >= 15000 ? "Showing first 15,000 chars" : `${file.full_text_preview.length.toLocaleString()} chars`;
      contentBlock.hidden = false;
    } else {
      contentBlock.hidden = true;
    }

    const metaGrid = $("preview-meta-grid");
    const metaEntries = [
      ["Folder", file.folder_label],
      ["Size", formatBytes(file.size)],
      ["Modified", file.metadata?.modified_date || formatDate(file.modified_at)],
      ["MIME type", file.mime_type],
    ];
    if (file.metadata?.pages) metaEntries.push(["Pages", String(file.metadata.pages)]);
    if (file.metadata?.slides) metaEntries.push(["Slides", String(file.metadata.slides)]);
    if (file.metadata?.sheets?.length) metaEntries.push(["Sheets", file.metadata.sheets.join(", ")]);
    if (file.metadata?.width && file.metadata?.height) {
      metaEntries.push(["Dimensions", `${file.metadata.width} × ${file.metadata.height} (${file.metadata.orientation || ""})`]);
    }
    if (file.metadata?.camera_model) metaEntries.push(["Camera", file.metadata.camera_model]);
    if (file.metadata?.author) metaEntries.push(["Author", file.metadata.author]);
    if (file.metadata?.title) metaEntries.push(["Title", file.metadata.title]);
    if (file.embedding_model) metaEntries.push(["Index mode", file.embedding_model]);
    if (!file.exists_on_disk) metaEntries.push(["Disk status", "File missing on disk"]);

    metaGrid.innerHTML = metaEntries
      .map(([k, v]) => `<dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd>`)
      .join("");
  } catch (err) {
    showToast(err.message, true);
    closePreview();
  }
}

function closePreview() {
  $("preview-backdrop").hidden = true;
  $("preview-drawer").hidden = true;
  state.activeFileId = null;
}

// ── Folders Modal & Cross-Platform Directory Browser ───────────────────────

async function openFoldersModal() {
  $("folders-modal-backdrop").hidden = false;
  await refreshStatusAndFolders();
  renderFoldersModalList();
}

function closeFoldersModal() {
  $("folders-modal-backdrop").hidden = true;
  $("fs-browser").hidden = true;
}

function renderFoldersModalList() {
  const list = $("folder-list");
  $("folders-summary").textContent = `${state.folders.length} folder${state.folders.length === 1 ? "" : "s"} watched`;
  list.innerHTML = "";

  if (!state.folders.length) {
    list.innerHTML = `<div class="status-panel">No folders added yet. Paste a path, click <strong>Browse…</strong>, or load sample files to test Sift.</div>`;
    return;
  }

  for (const fo of state.folders) {
    const item = document.createElement("div");
    item.className = "folder-item";
    const lastIdx = fo.last_indexed_at ? `Indexed ${formatDate(fo.last_indexed_at)}` : "Not yet indexed";
    item.innerHTML = `
      <div class="folder-item-info">
        <div class="folder-item-label">${escapeHtml(fo.label)}</div>
        <div class="folder-item-path" title="${escapeHtml(fo.path)}">${escapeHtml(fo.path)}</div>
        <div class="folder-item-stats">${fo.actual_file_count || 0} files · ${formatBytes(fo.total_bytes || 0)} · ${lastIdx}</div>
      </div>
      <div class="folder-item-actions">
        <button type="button" class="secondary-btn sm" data-action="reindex">Re-index</button>
        <button type="button" class="text-btn danger" data-action="remove">Remove</button>
      </div>
    `;
    item.querySelector('[data-action="reindex"]').addEventListener("click", async () => {
      try {
        await api("/api/index/start", { method: "POST", body: JSON.stringify({ folder_id: fo.id, force: false }) });
        showToast(`Re-indexing ${fo.label}…`);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    item.querySelector('[data-action="remove"]').addEventListener("click", async () => {
      if (!confirm(`Remove "${fo.label}" from Sift's search index? (Your files on disk will NOT be deleted.)`)) return;
      try {
        await api(`/api/folders/${fo.id}`, { method: "DELETE" });
        showToast(`Removed ${fo.label} from index`);
        await refreshStatusAndFolders();
        renderFoldersModalList();
      } catch (err) {
        showToast(err.message, true);
      }
    });
    list.appendChild(item);
  }
}

async function browseFs(pathStr = null) {
  try {
    const qs = pathStr ? `?path=${encodeURIComponent(pathStr)}` : "";
    const data = await api(`/api/fs/browse${qs}`);
    state.fsPath = data.current;
    state.fsParent = data.parent;
    $("fs-current-path").textContent = data.current;
    $("fs-up-btn").disabled = !data.parent;

    const rootsEl = $("fs-roots");
    rootsEl.innerHTML = "";
    for (const r of data.roots || []) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "fs-root-chip";
      btn.textContent = r.label;
      btn.addEventListener("click", () => browseFs(r.path));
      rootsEl.appendChild(btn);
    }

    const dirsEl = $("fs-dirs");
    dirsEl.innerHTML = "";
    if (data.error) {
      dirsEl.innerHTML = `<div class="muted small">${escapeHtml(data.error)}</div>`;
    } else if (!data.directories.length) {
      dirsEl.innerHTML = `<div class="muted small">No subfolders here. Click "Use this folder" to index it.</div>`;
    } else {
      for (const d of data.directories) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "fs-dir-item";
        btn.textContent = `📁 ${d.name}`;
        btn.title = d.path;
        btn.addEventListener("click", () => browseFs(d.path));
        dirsEl.appendChild(btn);
      }
    }
    $("fs-browser").hidden = false;
  } catch (err) {
    showToast(err.message, true);
  }
}

async function addFolderByPath(rawPath) {
  const path = rawPath.trim();
  if (!path) {
    showToast("Please enter or browse to a folder path.", true);
    return;
  }
  try {
    const res = await api("/api/folders", {
      method: "POST",
      body: JSON.stringify({ path, index_now: true }),
    });
    $("folder-path-input").value = "";
    $("fs-browser").hidden = true;
    showToast(`Added "${res.folder.label}" and started indexing`);
    await refreshStatusAndFolders();
    renderFoldersModalList();
  } catch (err) {
    showToast(err.message, true);
  }
}

async function loadSampleFiles() {
  try {
    showToast("Creating and indexing sample workspace…");
    const res = await api("/api/folders/sample", { method: "POST" });
    showToast(`Loaded ${res.counts.indexed} sample files! Try searching them.`);
    await refreshStatusAndFolders();
    renderFoldersModalList();
  } catch (err) {
    showToast(err.message, true);
  }
}

// ── Settings Modal ─────────────────────────────────────────────────────────

async function openSettingsModal() {
  $("settings-modal-backdrop").hidden = false;
  try {
    const data = await api("/api/settings");
    state.settings = data.settings;
    const s = data.settings;
    const emb = data.embeddings;
    const cloud = data.cloud;

    $("mode-local").checked = s.search_mode !== "hybrid_cloud";
    $("mode-cloud").checked = s.search_mode === "hybrid_cloud";
    $("set-local-embeddings").checked = Boolean(s.enable_local_embeddings);
    $("set-embedding-model").value = s.embedding_model || "all-MiniLM-L6-v2";
    $("set-clip-model").value = s.clip_model || "clip-ViT-B-32";

    $("set-cloud-provider").value = s.cloud_provider || "none";
    syncCloudModelField();
    $("set-cloud-expand").checked = Boolean(s.cloud_query_expand);
    $("set-cloud-rerank").checked = Boolean(s.cloud_rerank);
    $("set-cloud-caption").checked = Boolean(s.cloud_caption_images);

    $("set-max-mb").value = s.max_file_size_mb || 25;
    $("set-auto-watch").checked = Boolean(s.auto_watch);
    $("set-index-hidden").checked = Boolean(s.index_hidden);
    $("set-ignore-patterns").value = (s.ignore_patterns || []).join(", ");

    // Connected work accounts
    $("set-federated-enabled").checked = s.federated_search_enabled !== false;
    $("set-google-client-id").value = s.google_client_id || "";
    $("set-google-client-secret").value = s.google_client_secret || "";
    $("set-google-gmail").checked = s.google_enable_gmail !== false;
    $("set-google-drive").checked = s.google_enable_drive !== false;
    $("set-google-chat").checked = s.google_enable_chat !== false;

    $("set-ms-client-id").value = s.microsoft_client_id || "";
    $("set-ms-tenant-id").value = s.microsoft_tenant_id || "organizations";
    $("set-ms-client-secret").value = s.microsoft_client_secret || "";
    $("set-ms-mail").checked = s.microsoft_enable_mail !== false;
    $("set-ms-files").checked = s.microsoft_enable_files !== false;
    $("set-ms-teams").checked = s.microsoft_enable_teams !== false;
    renderConnectorsState(data.connectors);

    // Local AI panel
    let embMsg = "";
    if (emb.has_sentence_transformers) {
      embMsg = `<strong>SentenceTransformers detected</strong> — dense text embeddings and CLIP visual image search are ready.`;
    } else if (emb.has_fastembed) {
      embMsg = `<strong>FastEmbed detected</strong> — lightweight ONNX semantic embeddings are ready.`;
    } else {
      embMsg = `Running zero-dependency <strong>Hybrid FTS5 + Synonym + Fuzzy</strong> search. To enable local neural embeddings &amp; offline CLIP visual search, run <code>pip install -r requirements-ai.txt</code>.`;
    }
    embMsg += `<br/>OCR (Tesseract): <strong>${data.ocr_available ? "Available" : "Not installed (optional)"}</strong>`;
    $("local-ai-status-panel").innerHTML = embMsg;

    renderCloudKeyHint(cloud);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderConnectorsState(connectors) {
  if (!connectors) return;
  for (const prov of ["google", "microsoft"]) {
    const info = connectors[prov];
    if (!info) continue;
    const statusEl = $(`${prov}-conn-status`);
    const connBtn = $(`${prov}-connect-btn`);
    const discBtn = $(`${prov}-disconnect-btn`);
    const detailsEl = $(`${prov}-app-details`);
    const summaryEl = $(`${prov}-details-summary`);
    const defaultBtnLabel = prov === "google" ? "Sign in with Google" : "Sign in with Microsoft";

    if (detailsEl && summaryEl) {
      if (info.managed) {
        detailsEl.open = false;
        summaryEl.textContent = `Pre-configured via ${info.config_source} (click to inspect/override)`;
      } else {
        detailsEl.open = !info.connected;
        summaryEl.textContent = prov === "google" ? "App registration (OAuth Client ID)" : "App registration (Entra Client ID)";
      }
    }

    if (info.connected) {
      const who = info.account || info.display_name || "Connected";
      statusEl.textContent = `Connected as ${who}`;
      connBtn.textContent = "Reconnect";
      discBtn.hidden = false;
    } else if (info.auth && info.auth.state === "pending") {
      statusEl.textContent = "Waiting for browser sign-in…";
      connBtn.textContent = "Pending…";
      discBtn.hidden = true;
    } else if (info.auth && info.auth.state === "error") {
      statusEl.textContent = `Error: ${info.auth.error}`;
      connBtn.textContent = defaultBtnLabel;
      discBtn.hidden = true;
    } else if (info.managed) {
      statusEl.textContent = `SSO ready (${info.config_source}) — click to sign in`;
      connBtn.textContent = defaultBtnLabel;
      discBtn.hidden = true;
    } else {
      statusEl.textContent = info.configured ? "Ready to sign in" : "Add Client ID (or set env var) to connect";
      connBtn.textContent = defaultBtnLabel;
      discBtn.hidden = true;
    }
  }
}

function collectConnectorPayload() {
  const payload = {
    federated_search_enabled: $("set-federated-enabled").checked,
    google_client_id: $("set-google-client-id").value.trim(),
    google_enable_gmail: $("set-google-gmail").checked,
    google_enable_drive: $("set-google-drive").checked,
    google_enable_chat: $("set-google-chat").checked,
    microsoft_client_id: $("set-ms-client-id").value.trim(),
    microsoft_tenant_id: $("set-ms-tenant-id").value.trim() || "organizations",
    microsoft_enable_mail: $("set-ms-mail").checked,
    microsoft_enable_files: $("set-ms-files").checked,
    microsoft_enable_teams: $("set-ms-teams").checked,
  };
  const gSec = $("set-google-client-secret").value.trim();
  if (gSec && !gSec.startsWith("••••")) payload.google_client_secret = gSec;
  const mSec = $("set-ms-client-secret").value.trim();
  if (mSec && !mSec.startsWith("••••")) payload.microsoft_client_secret = mSec;
  return payload;
}

async function startConnectorAuth(provider) {
  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(collectConnectorPayload()) });
    const res = await api(`/api/connectors/${provider}/connect`, { method: "POST" });
    showToast(`Opened ${provider === "google" ? "Google" : "Microsoft"} sign-in in your browser`);
    clearInterval(state.authPollTimer);
    state.authPollTimer = setInterval(async () => {
      try {
        const st = await api(`/api/connectors/${provider}/auth-state`);
        renderConnectorsState(st.connectors);
        if (st.auth.state === "connected") {
          clearInterval(state.authPollTimer);
          showToast(`Connected ${st.auth.account || provider}`);
          await refreshStatusAndFolders();
        } else if (st.auth.state === "error" || st.auth.state === "idle") {
          clearInterval(state.authPollTimer);
          if (st.auth.error) showToast(st.auth.error, true);
        }
      } catch {
        clearInterval(state.authPollTimer);
      }
    }, 1500);
    if (res.auth && res.auth.state === "pending") {
      $(`${provider}-conn-status`).textContent = "Waiting for browser sign-in…";
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

function syncCloudModelField() {
  if (!state.settings) return;
  const prov = $("set-cloud-provider").value;
  if (prov === "openai") {
    $("set-cloud-model").value = state.settings.openai_model || "gpt-4o-mini";
    $("set-cloud-key").value = state.settings.openai_api_key || "";
  } else if (prov === "gemini") {
    $("set-cloud-model").value = state.settings.gemini_model || "gemini-2.5-flash";
    $("set-cloud-key").value = state.settings.gemini_api_key || "";
  } else {
    $("set-cloud-model").value = "";
    $("set-cloud-key").value = "";
  }
}

function renderCloudKeyHint(cloud) {
  const hint = $("cloud-key-hint");
  if (!cloud) {
    hint.textContent = "";
    return;
  }
  const bits = [];
  if (cloud.gemini_ready) bits.push(`Gemini key ready (${cloud.gemini_source})`);
  if (cloud.openai_ready) bits.push(`OpenAI key ready (${cloud.openai_source})`);
  hint.textContent = bits.length ? bits.join(" · ") : "No cloud API key detected. Local search still works fully offline.";
}

function closeSettingsModal() {
  clearInterval(state.authPollTimer);
  $("settings-modal-backdrop").hidden = true;
}

async function saveSettings() {
  const prov = $("set-cloud-provider").value;
  const payload = {
    search_mode: $("mode-cloud").checked ? "hybrid_cloud" : "hybrid_local",
    cloud_provider: prov,
    enable_local_embeddings: $("set-local-embeddings").checked,
    embedding_model: $("set-embedding-model").value.trim() || "all-MiniLM-L6-v2",
    clip_model: $("set-clip-model").value.trim() || "clip-ViT-B-32",
    cloud_query_expand: $("set-cloud-expand").checked,
    cloud_rerank: $("set-cloud-rerank").checked,
    cloud_caption_images: $("set-cloud-caption").checked,
    max_file_size_mb: Math.max(1, parseInt($("set-max-mb").value, 10) || 25),
    auto_watch: $("set-auto-watch").checked,
    index_hidden: $("set-index-hidden").checked,
    ignore_patterns: $("set-ignore-patterns").value
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean),
    ...collectConnectorPayload(),
  };

  if (prov === "gemini") {
    payload.gemini_model = $("set-cloud-model").value.trim() || "gemini-2.5-flash";
    const keyVal = $("set-cloud-key").value.trim();
    if (keyVal && !keyVal.startsWith("••••")) payload.gemini_api_key = keyVal;
  } else if (prov === "openai") {
    payload.openai_model = $("set-cloud-model").value.trim() || "gpt-4o-mini";
    const keyVal = $("set-cloud-key").value.trim();
    if (keyVal && !keyVal.startsWith("••••")) payload.openai_api_key = keyVal;
  }

  try {
    await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
    showToast("Settings saved");
    closeSettingsModal();
    await refreshStatusAndFolders();
  } catch (err) {
    showToast(err.message, true);
  }
}

// ── Event Binding ──────────────────────────────────────────────────────────

function bindEvents() {
  window.addEventListener("scroll", () => {
    $("topbar").classList.toggle("scrolled", window.scrollY > 8);
  });

  $("theme-toggle-btn").addEventListener("click", toggleTheme);

  $("brand-home-btn").addEventListener("click", () => {
    $("search-input").value = "";
    state.query = "";
    $("search-clear-btn").hidden = true;
    renderHomeState();
  });

  $("search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    clearTimeout(state.searchTimer);
    executeSearch();
  });

  $("search-input").addEventListener("input", () => {
    const q = $("search-input").value;
    $("search-clear-btn").hidden = !q.trim();
    clearTimeout(state.searchTimer);
    state.searchTimer = setTimeout(() => executeSearch(), 180);
  });

  $("search-clear-btn").addEventListener("click", () => {
    $("search-input").value = "";
    $("search-input").focus();
    executeSearch();
  });

  document.querySelectorAll(".chip[data-query]").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("search-input").value = chip.dataset.query;
      executeSearch();
    });
  });

  document.querySelectorAll(".bucket-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".bucket-tab").forEach((t) => {
        t.classList.remove("active");
        t.setAttribute("aria-selected", "false");
      });
      tab.classList.add("active");
      tab.setAttribute("aria-selected", "true");
      state.bucket = tab.dataset.bucket;
      executeSearch();
    });
  });

  $("filter-source").addEventListener("change", (e) => {
    state.sources = e.target.value;
    executeSearch();
  });
  $("filter-folder").addEventListener("change", (e) => {
    state.folderId = e.target.value;
    executeSearch();
  });
  $("filter-timeframe").addEventListener("change", (e) => {
    state.timeframe = e.target.value;
    executeSearch();
  });
  $("filter-sort").addEventListener("change", (e) => {
    state.sort = e.target.value;
    executeSearch();
  });
  $("clear-filters-btn").addEventListener("click", () => {
    state.bucket = "all";
    state.sources = "";
    state.folderId = "";
    state.timeframe = "any";
    state.sort = "relevance";
    $("filter-source").value = "";
    $("filter-folder").value = "";
    $("filter-timeframe").value = "any";
    $("filter-sort").value = "relevance";
    document.querySelectorAll(".bucket-tab").forEach((t) => {
      t.classList.toggle("active", t.dataset.bucket === "all");
    });
    executeSearch();
  });

  // Modals & Drawers
  $("open-folders-btn").addEventListener("click", openFoldersModal);
  $("manage-folders-link").addEventListener("click", openFoldersModal);
  $("onboard-add-folder-btn").addEventListener("click", openFoldersModal);
  $("onboard-sample-btn").addEventListener("click", loadSampleFiles);
  $("modal-load-sample-btn").addEventListener("click", loadSampleFiles);
  $("folders-close-btn").addEventListener("click", closeFoldersModal);
  $("folders-modal-backdrop").addEventListener("click", (e) => {
    if (e.target === $("folders-modal-backdrop")) closeFoldersModal();
  });

  $("add-folder-submit-btn").addEventListener("click", () => addFolderByPath($("folder-path-input").value));
  $("folder-path-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") addFolderByPath($("folder-path-input").value);
  });
  $("browse-toggle-btn").addEventListener("click", () => {
    if ($("fs-browser").hidden) browseFs(state.fsPath);
    else $("fs-browser").hidden = true;
  });
  $("fs-up-btn").addEventListener("click", () => {
    if (state.fsParent) browseFs(state.fsParent);
  });
  $("fs-select-btn").addEventListener("click", () => {
    if (state.fsPath) {
      $("folder-path-input").value = state.fsPath;
      $("fs-browser").hidden = true;
    }
  });
  $("reindex-all-btn").addEventListener("click", async () => {
    try {
      await api("/api/index/start", { method: "POST", body: JSON.stringify({ force: true }) });
      showToast("Full re-index started");
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("banner-cancel-btn").addEventListener("click", async () => {
    await api("/api/index/cancel", { method: "POST" });
    showToast("Stopping indexing…");
  });

  // Settings
  $("open-settings-btn").addEventListener("click", openSettingsModal);
  $("engine-status-btn").addEventListener("click", openSettingsModal);
  $("settings-close-btn").addEventListener("click", closeSettingsModal);
  $("settings-cancel-btn").addEventListener("click", closeSettingsModal);
  $("settings-modal-backdrop").addEventListener("click", (e) => {
    if (e.target === $("settings-modal-backdrop")) closeSettingsModal();
  });
  $("set-cloud-provider").addEventListener("change", syncCloudModelField);
  $("settings-save-btn").addEventListener("click", saveSettings);
  $("test-cloud-btn").addEventListener("click", async () => {
    // Save key/provider transiently before testing
    try {
      await saveSettingsSilently();
      const res = await api("/api/cloud/test", { method: "POST" });
      showToast(res.message, !res.ok);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  for (const prov of ["google", "microsoft"]) {
    $(`${prov}-connect-btn`).addEventListener("click", () => startConnectorAuth(prov));
    $(`${prov}-test-btn`).addEventListener("click", async () => {
      try {
        await api("/api/settings", { method: "PUT", body: JSON.stringify(collectConnectorPayload()) });
        const res = await api(`/api/connectors/${prov}/test`, { method: "POST" });
        showToast(res.message, !res.ok);
      } catch (err) {
        showToast(err.message, true);
      }
    });
    $(`${prov}-disconnect-btn`).addEventListener("click", async () => {
      try {
        const res = await api(`/api/connectors/${prov}/disconnect`, { method: "POST" });
        renderConnectorsState(res.connectors);
        showToast(`Disconnected ${prov === "google" ? "Google Workspace" : "Microsoft 365"}`);
        await refreshStatusAndFolders();
      } catch (err) {
        showToast(err.message, true);
      }
    });
  }
  $("clear-index-btn").addEventListener("click", async () => {
    if (!confirm("Clear the entire local search index? Your folders will stay listed and your files will NOT be touched.")) return;
    try {
      await api("/api/index/clear", { method: "POST" });
      showToast("Search index cleared");
      await refreshStatusAndFolders();
      renderFoldersModalList();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  // Preview actions
  $("preview-close-btn").addEventListener("click", closePreview);
  $("preview-backdrop").addEventListener("click", closePreview);
  $("preview-open-btn").addEventListener("click", async () => {
    if (state.activeRemoteItem && state.activeRemoteItem.web_url) {
      window.open(state.activeRemoteItem.web_url, "_blank", "noopener,noreferrer");
      return;
    }
    if (!state.activeFileId) return;
    const res = await api(`/api/files/${state.activeFileId}/open`, { method: "POST" });
    showToast(res.message, !res.ok);
  });
  $("preview-reveal-btn").addEventListener("click", async () => {
    if (!state.activeFileId) return;
    const res = await api(`/api/files/${state.activeFileId}/reveal`, { method: "POST" });
    showToast(res.message, !res.ok);
  });
  $("preview-copy-btn").addEventListener("click", async () => {
    const path = $("preview-path").textContent;
    try {
      await navigator.clipboard.writeText(path);
      showToast("Path copied to clipboard");
    } catch {
      showToast("Could not access clipboard", true);
    }
  });
  $("preview-reindex-btn").addEventListener("click", async () => {
    if (!state.activeFileId) return;
    try {
      await api(`/api/files/${state.activeFileId}/reindex`, { method: "POST" });
      showToast("File re-indexed");
      openPreview(state.activeFileId);
    } catch (err) {
      showToast(err.message, true);
    }
  });
  $("preview-describe-ai-btn").addEventListener("click", async () => {
    if (!state.activeFileId) return;
    const btn = $("preview-describe-ai-btn");
    btn.disabled = true;
    btn.textContent = "Generating…";
    try {
      const res = await api(`/api/files/${state.activeFileId}/describe`, { method: "POST" });
      $("preview-description-text").textContent = res.ai_description;
      showToast("Cloud AI description saved");
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Enhance with Cloud AI";
    }
  });

  // Global keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      $("search-input").focus();
      $("search-input").select();
      return;
    }
    if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "SELECT") {
      e.preventDefault();
      $("search-input").focus();
      return;
    }
    if (e.key === "Escape") {
      if (!$("preview-drawer").hidden) closePreview();
      else if (!$("folders-modal-backdrop").hidden) closeFoldersModal();
      else if (!$("settings-modal-backdrop").hidden) closeSettingsModal();
      return;
    }
    if ($("preview-drawer").hidden && $("folders-modal-backdrop").hidden && $("settings-modal-backdrop").hidden && state.results.length) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        state.selectedIndex = Math.min(state.results.length - 1, state.selectedIndex + 1);
        updateSelectedResult();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        state.selectedIndex = Math.max(0, state.selectedIndex - 1);
        updateSelectedResult();
      } else if (e.key === "Enter" && state.selectedIndex >= 0 && document.activeElement !== $("search-input")) {
        e.preventDefault();
        openPreview(state.results[state.selectedIndex].id);
      }
    }
  });
}

async function saveSettingsSilently() {
  const prov = $("set-cloud-provider").value;
  const payload = { cloud_provider: prov };
  if (prov === "gemini") {
    payload.gemini_model = $("set-cloud-model").value.trim() || "gemini-2.5-flash";
    const keyVal = $("set-cloud-key").value.trim();
    if (keyVal && !keyVal.startsWith("••••")) payload.gemini_api_key = keyVal;
  } else if (prov === "openai") {
    payload.openai_model = $("set-cloud-model").value.trim() || "gpt-4o-mini";
    const keyVal = $("set-cloud-key").value.trim();
    if (keyVal && !keyVal.startsWith("••••")) payload.openai_api_key = keyVal;
  }
  await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
}

// ── Boot ───────────────────────────────────────────────────────────────────

initTheme();
bindEvents();
connectIndexEvents();
refreshStatusAndFolders();
