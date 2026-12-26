const state = {
  projects: [],
  activeProjectId: null,
  activeProject: null,
  engines: null,
  selectedEngine: "google",
  page: 1,
  statusFilter: "",
  pollTimer: null,
  currentBrowseDir: "",
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function safeCssColor(color, fallback = "#818cf8") {
  const c = String(color ?? "").trim();
  return /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(c) ? c : fallback;
}

function showToast(msg, type = "ok") {
  const container = $("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 220);
  }, 3600);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

function highlightRenpyText(text) {
  const escaped = escapeHtml(text);
  return escaped
    .replace(/(\[[^\[\]]+\])/g, '<span class="tok-var">$1</span>')
    .replace(/(\{[^{}]+\})/g, '<span class="tok-tag">$1</span>');
}

/* ---------- ENGINES ---------- */
async function loadEngines() {
  try {
    state.engines = await api("/api/engines/status");
    const ol = state.engines.ollama;
    const nmt = state.engines.local_nmt;
    const dock = $("engineDock");
    const pills = [];
    if (nmt?.available) {
      pills.push(`<span class="pill ${nmt.cuda_devices > 0 ? "pill-emerald" : "pill-amber"}">GPU NMT: ${nmt.cuda_devices > 0 ? "CUDA GPU" : "CPU"}</span>`);
    }
    pills.push(`<span class="pill pill-indigo">Google Ücretsiz</span>`);
    pills.push(
      ol?.running
        ? `<span class="pill pill-emerald">Ollama (${ol.models.length})</span>`
        : `<span class="pill pill-slate">Ollama Kapalı</span>`
    );
    dock.innerHTML = pills.join("");
    renderEngineExtra();
  } catch (err) {
    $("engineDock").innerHTML = `<span class="pill pill-danger">Motor bilgisi alınamadı</span>`;
  }
}

function selectEngine(engineKey) {
  state.selectedEngine = engineKey;
  document.querySelectorAll(".engine-card").forEach((card) => {
    card.classList.toggle("active", card.dataset.engine === engineKey);
  });
  renderEngineExtra();
}

function renderEngineExtra() {
  const sel = state.selectedEngine;
  const box = $("engineExtraConfig");
  const ol = state.engines?.ollama;
  const nmt = state.engines?.local_nmt;
  const presets = state.engines?.api_presets || {};

  if (sel === "local_nmt") {
    $("workersInput").value = "1";
    $("batchSizeInput").value = "64";
    if (!nmt || !nmt.available) {
      box.innerHTML = `<span class="pill pill-danger">CTranslate2 kurulu değil</span>`;
      return;
    }
    const devBadge = nmt.cuda_devices > 0
      ? `<span class="pill pill-emerald">CUDA GPU Aktif (${nmt.cuda_devices} GPU)</span>`
      : `<span class="pill pill-amber">CPU Modu</span>`;
    const curModel = $("cfgModel")?.value || "opus-en-tr";
    const modelOpts = (nmt.models || [])
      .map((m) => `<option value="${escapeHtml(m.key)}" ${m.key === curModel ? "selected" : ""}>${escapeHtml(m.label)} ${m.downloaded ? "✓ Hazır" : "(İndirilecek)"}</option>`)
      .join("");
    const srcOpts = Object.entries(nmt.source_langs || {})
      .map(([k, v]) => `<option value="${escapeHtml(k)}">${escapeHtml(v)}</option>`)
      .join("");
    const showSrc = curModel !== "opus-en-tr";
    box.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
        <strong>Lokal GPU NMT Ayarları</strong>
        ${devBadge}
      </div>
      <div class="form-row" style="margin-bottom:8px;">
        <div class="form-group" style="margin:0;">
          <label>NMT Modeli</label>
          <select id="cfgModel">${modelOpts}</select>
        </div>
        ${showSrc ? `<div class="form-group" style="margin:0;"><label>Kaynak Dil</label><select id="cfgSourceLang">${srcOpts}</select></div>` : ""}
      </div>
      <div class="btn-row">
        <button id="btnDownloadNmt" type="button" class="btn btn-ghost">Seçili Modeli İndir / Doğrula</button>
        <span id="nmtDlStatus" class="muted"></span>
      </div>
    `;
    $("cfgModel").addEventListener("change", renderEngineExtra);
    $("btnDownloadNmt").addEventListener("click", downloadNmtModel);
    return;
  }

  if (sel === "google") {
    $("workersInput").value = "4";
    $("batchSizeInput").value = "25";
    box.innerHTML = `<strong>Google Translate (Ücretsiz):</strong> Ek kurulum gerektirmez. <code>clients5</code> ve <code>gtx</code> yedekli uç noktalarıyla hız sınırına karşı dayanıklıdır.`;
    return;
  }

  if (sel === "ollama") {
    $("workersInput").value = "1";
    $("batchSizeInput").value = "10";
    if (ol && ol.running) {
      const opts = (ol.models.length ? ol.models : ol.recommended_models.map((m) => m.name))
        .map((m) => `<option value="${escapeHtml(m)}">${escapeHtml(m)}</option>`)
        .join("");
      box.innerHTML = `
        <div class="form-group" style="margin:0;">
          <label>Yerel Ollama Modeli (GPU / CPU)</label>
          <select id="cfgModel">${opts}</select>
        </div>
        <div class="muted" style="margin-top:6px;">Bağlantı: <code>${escapeHtml(ol.base_url)}</code></div>
      `;
    } else {
      box.innerHTML = `
        <div><strong>Ollama çalışıyor değil.</strong> Çevrimdışı edebi LLM çevirisi için terminalden kurabilirsiniz:</div>
        <div style="margin-top:6px;">1) <code>curl -fsSL https://ollama.com/install.sh | sh</code></div>
        <div style="margin-top:4px;">2) <code>ollama pull qwen2.5:7b</code> veya <code>ollama pull gemma3:4b</code></div>
      `;
    }
    return;
  }

  // API presets
  $("workersInput").value = "3";
  $("batchSizeInput").value = "12";
  const curPreset = $("cfgPreset")?.value || "gemini";
  const preset = presets[curPreset] || presets.custom || {};
  box.innerHTML = `
    <div class="form-row">
      <div class="form-group" style="margin:0;">
        <label>Sağlayıcı</label>
        <select id="cfgPreset">
          <option value="gemini" ${curPreset === "gemini" ? "selected" : ""}>Google Gemini (Ücretsiz)</option>
          <option value="groq" ${curPreset === "groq" ? "selected" : ""}>Groq (Ücretsiz)</option>
          <option value="openrouter" ${curPreset === "openrouter" ? "selected" : ""}>OpenRouter (:free)</option>
          <option value="custom" ${curPreset === "custom" ? "selected" : ""}>Özel OpenAI Uyumlu</option>
        </select>
      </div>
      <div class="form-group" style="margin:0;">
        <label>API Anahtarı</label>
        <input id="cfgApiKey" type="password" placeholder="API anahtarınızı yapıştırın..." />
      </div>
    </div>
    <div class="form-row" style="margin-bottom:0;">
      <div class="form-group" style="margin:0;">
        <label>Model</label>
        <input id="cfgModel" type="text" value="${escapeHtml(preset.default_model || "")}" />
      </div>
      <div class="form-group" style="margin:0;">
        <label>Uç Nokta URL</label>
        <input id="cfgBaseUrl" type="text" value="${escapeHtml(preset.base_url || "")}" />
      </div>
    </div>
  `;
  $("cfgPreset").addEventListener("change", renderEngineExtra);
}

function getEffectiveEngineName() {
  if (state.selectedEngine === "api") {
    return $("cfgPreset")?.value || "gemini";
  }
  return state.selectedEngine;
}

function collectEngineConfig() {
  const cfg = {};
  if ($("cfgModel")) cfg.model = $("cfgModel").value;
  if ($("cfgSourceLang")) cfg.source_lang = $("cfgSourceLang").value;
  if ($("cfgApiKey")) cfg.api_key = $("cfgApiKey").value;
  if ($("cfgBaseUrl")) cfg.base_url = $("cfgBaseUrl").value;
  if (state.selectedEngine === "api") {
    cfg.preset = $("cfgPreset")?.value || "gemini";
  }
  return cfg;
}

async function downloadNmtModel() {
  const model = $("cfgModel")?.value || "opus-en-tr";
  const st = $("nmtDlStatus");
  const btn = $("btnDownloadNmt");
  if (btn) btn.disabled = true;
  if (st) st.textContent = `${model} indiriliyor...`;
  try {
    const res = await api("/api/engines/local-nmt/download", {
      method: "POST",
      body: JSON.stringify({ model }),
    });
    state.engines.local_nmt = res.local_nmt;
    showToast(`${model} hazır!`);
    renderEngineExtra();
  } catch (err) {
    if (st) st.textContent = `Hata: ${err.message}`;
    showToast(`Model indirilemedi: ${err.message}`, "err");
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ---------- PROJECTS ---------- */
async function loadProjects() {
  const data = await api("/api/projects");
  state.projects = data.projects || [];
  $("projectCountBadge").textContent = String(state.projects.length);
  renderProjectList();
  if (state.activeProjectId) {
    const updated = state.projects.find((p) => p.id === state.activeProjectId);
    if (updated) {
      state.activeProject = updated;
      renderProjectDashboard();
    } else {
      state.activeProjectId = null;
      state.activeProject = null;
    }
  }
  if (!state.activeProjectId && state.projects.length > 0) {
    await selectProject(state.projects[0].id);
  } else if (state.projects.length === 0) {
    $("emptyState").style.display = "grid";
    $("workspace").style.display = "none";
    $("mainTabs").style.display = "none";
  }
}

function renderProjectList() {
  const list = $("projectList");
  list.innerHTML = "";
  if (!state.projects.length) {
    list.innerHTML = `<div class="muted" style="padding:8px;">Henüz oyun eklenmedi.</div>`;
    return;
  }

  for (const p of state.projects) {
    const pct = p.stats.total ? Math.round((p.stats.done / p.stats.total) * 100) : 0;
    const item = document.createElement("div");
    item.className = `project-item ${p.id === state.activeProjectId ? "active" : ""}`;
    item.innerHTML = `
      <div class="pi-top">
        <span class="pi-name">${escapeHtml(p.name)}</span>
        <button type="button" class="pi-del" title="Projeyi listeden sil">✕</button>
      </div>
      <div class="pi-meta">
        <span>Ren'Py ${escapeHtml(p.renpy_version || "?")}</span>
        <span>%${pct} (${p.stats.done}/${p.stats.total})</span>
      </div>
      <div class="pi-bar"><div class="pi-bar-fill" style="width:${pct}%"></div></div>
    `;
    item.addEventListener("click", (e) => {
      if (e.target.closest(".pi-del")) return;
      selectProject(p.id);
    });
    item.querySelector(".pi-del").addEventListener("click", async (e) => {
      e.stopPropagation();
      await api(`/api/projects/${p.id}`, { method: "DELETE" });
      showToast(`${p.name} listeden kaldırıldı`);
      await loadProjects();
    });
    list.appendChild(item);
  }
}

async function selectProject(pid) {
  state.activeProjectId = pid;
  state.page = 1;
  state.activeProject = state.projects.find((p) => p.id === pid) || null;
  if (!state.activeProject) return;

  $("emptyState").style.display = "none";
  $("workspace").style.display = "block";
  $("mainTabs").style.display = "flex";
  renderProjectList();
  renderProjectDashboard();
  await Promise.all([loadEntries(), loadGlossary(), pollJobOnce()]);
}

function renderProjectDashboard() {
  const p = state.activeProject;
  if (!p) return;
  const s = p.stats;
  const pctNum = s.total ? (s.done / s.total) * 100 : 0;
  const pct = pctNum.toFixed(1);
  const circ = 263.89;
  const offset = circ - (pctNum / 100) * circ;

  $("activeProjectTitle").textContent = `${p.name} ${p.version ? "v" + p.version : ""}`;
  $("activeProjectMeta").textContent = p.game_dir;

  $("heroRingArc").style.strokeDashoffset = String(offset);
  $("heroPct").textContent = `%${Math.round(pctNum)}`;
  $("heroGameName").textContent = `${p.name} ${p.version ? "v" + p.version : ""}`;
  $("heroPathText").textContent = p.game_dir;

  const rep = p.report || {};
  const fonts = rep.fonts || {};
  const badges = [
    `<span class="pill pill-indigo">Ren'Py ${escapeHtml(p.renpy_version || "?")}</span>`,
    rep.patch_installed ? `<span class="pill pill-emerald">Türkçe Yama Kurulu</span>` : `<span class="pill pill-amber">Henüz Uygulanmadı</span>`,
    fonts.turkish_supported ? `<span class="pill pill-emerald">Türkçe Font Uyumlu</span>` : `<span class="pill pill-amber">Otomatik Font Yaması</span>`,
  ];
  if (s.qa_errors > 0) {
    badges.push(`<span class="pill pill-danger">${s.qa_errors} QA Uyarısı</span>`);
  }
  $("heroBadges").innerHTML = badges.join("");

  $("heroMiniStats").innerHTML = `
    <span>İlerleme: <strong>%${pct}</strong> (${s.done}/${s.total})</span>
    <span>Bekleyen: <strong>${s.pending}</strong></span>
    <span>Diyalog: <strong>${s.dialogues}</strong></span>
    <span>Arayüz: <strong>${s.strings}</strong></span>
  `;

  $("diagnosticsBox").innerHTML = `
    <div class="diag-row"><span>Çıkarma Yöntemi</span><strong>${escapeHtml(p.extraction_method)}</strong></div>
    <div class="diag-row"><span>Arşivler (.rpa)</span><strong>${(rep.rpa_archives || []).map((a) => `${escapeHtml(a.archive)} (${escapeHtml(a.total_files)} dosya)`).join(", ") || "Yok"}</strong></div>
    <div class="diag-row"><span>Açık .rpy / .rpyc</span><strong>${escapeHtml(rep.loose_rpy_count || 0)} / ${escapeHtml(rep.loose_rpyc_count || 0)}</strong></div>
    <div class="diag-row"><span>Mevcut Diller</span><strong>${(rep.existing_languages || []).map((l) => escapeHtml(l)).join(", ") || "Yok"}</strong></div>
  `;

  const chars = rep.characters || [];
  $("characterChips").innerHTML = chars.length
    ? chars
        .slice(0, 40)
        .map((c) => {
          const dotColor = safeCssColor(c.color);
          return `<span class="char-chip"><span class="char-dot" style="background:${dotColor}"></span>${escapeHtml(c.name)}</span>`;
        })
        .join("")
    : `<span class="muted">Karakter tanımı bulunamadı.</span>`;
}

/* ---------- JOB POLLING ---------- */
async function pollJobOnce() {
  if (!state.activeProjectId) return;
  const data = await api(`/api/projects/${state.activeProjectId}/translate/status`);
  const job = data.job;
  const stats = data.stats;

  if (state.activeProject && stats) {
    state.activeProject.stats = stats;
    renderProjectDashboard();
    renderProjectList();
  }

  const startBtn = $("btnStartTranslate");
  const pauseBtn = $("btnPauseTranslate");
  const bar = $("jobProgressBar");
  const statusLbl = $("jobStatusLabel");
  const speedLbl = $("jobSpeedLabel");
  const samplesBox = $("jobSamples");

  if (job.status === "running" || job.status === "pausing") {
    startBtn.disabled = true;
    pauseBtn.disabled = false;
    const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
    bar.style.width = `${pct}%`;
    statusLbl.textContent = `Çevriliyor (${job.engine}): ${job.done} / ${job.total} (Hata: ${job.errors})`;
    speedLbl.textContent = `${job.lines_per_sec || 0} satır/sn` + (job.eta_sec ? ` • ~${job.eta_sec} sn kaldı` : "");
    samplesBox.innerHTML = (job.recent_samples || [])
      .map((s) => `<div class="sample-row"><div class="src">${escapeHtml(s.source)}</div><div class="tr">${escapeHtml(s.translated)}</div></div>`)
      .join("");
    if (!state.pollTimer) {
      state.pollTimer = setInterval(pollJobOnce, 1000);
    }
  } else {
    startBtn.disabled = false;
    pauseBtn.disabled = true;
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    const pct = stats?.total ? Math.round((stats.done / stats.total) * 100) : 0;
    bar.style.width = `${pct}%`;
    if (job.status === "completed") {
      statusLbl.textContent = job.auto_applied ? "Çevrildi, QA doğrulandı ve oyuna uygulandı ✓" : "Tamamlandı ✓";
    } else if (job.status === "paused") {
      statusLbl.textContent = "Duraklatıldı";
    } else {
      statusLbl.textContent = "Hazır";
    }
    speedLbl.textContent = job.last_error ? `Son hata: ${job.last_error}` : "";
  }
}

/* ---------- EDITOR ---------- */
async function loadEntries() {
  if (!state.activeProjectId) return;
  const qaOnly = state.statusFilter === "qa";
  const statusVal = qaOnly ? "" : state.statusFilter;
  const params = new URLSearchParams({
    file_rel: $("filterFile").value,
    status: statusVal,
    qa_only: qaOnly ? "true" : "false",
    q: $("filterSearch").value,
    page: String(state.page),
    page_size: "35",
  });
  const data = await api(`/api/projects/${state.activeProjectId}/entries?${params}`);

  const fileSel = $("filterFile");
  const curFile = fileSel.value;
  fileSel.innerHTML = `<option value="">Tüm Dosyalar</option>` + (data.files || []).map((f) => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`).join("");
  fileSel.value = curFile;

  const totalPages = Math.max(1, Math.ceil((data.total || 0) / data.page_size));
  $("entriesMeta").textContent = `${data.total} satır`;
  $("pageInfo").textContent = `Sayfa ${data.page} / ${totalPages}`;
  $("btnPrevPage").disabled = data.page <= 1;
  $("btnNextPage").disabled = data.page >= totalPages;

  const tbody = $("entriesBody");
  tbody.innerHTML = "";
  for (const it of data.items || []) {
    const tr = document.createElement("tr");
    const qaHtml = (it.qa_issues || []).map((q) => `<div class="qa-pill">${escapeHtml(q.message)}</div>`).join("");
    tr.innerHTML = `
      <td>
        <div class="loc-tag">${escapeHtml(it.file_rel)}</div>
        ${it.speaker ? `<span class="speaker-pill">${escapeHtml(it.speaker)}</span>` : ""}
      </td>
      <td><div>${highlightRenpyText(it.source_text)}</div></td>
      <td>
        <textarea class="tr-edit">${escapeHtml(it.translated_text)}</textarea>
        ${qaHtml}
      </td>
      <td>
        <div class="btn-row" style="flex-direction:column; align-items:stretch;">
          <button type="button" class="btn btn-ghost btn-save-row" style="padding:6px 10px; font-size:12px;">Kaydet</button>
          <button type="button" class="btn btn-ghost btn-retrans-row" style="padding:6px 10px; font-size:12px;">Yeniden</button>
        </div>
      </td>
    `;
    const ta = tr.querySelector(".tr-edit");
    const saveFn = async () => {
      await api(`/api/entries/${it.id}`, {
        method: "PATCH",
        body: JSON.stringify({ translated_text: ta.value, status: "reviewed" }),
      });
      showToast("Satır kaydedildi");
      await loadProjects();
      await loadEntries();
    };
    tr.querySelector(".btn-save-row").addEventListener("click", saveFn);
    ta.addEventListener("keydown", (ev) => {
      if (ev.ctrlKey && ev.key === "Enter") {
        ev.preventDefault();
        saveFn();
      }
    });
    tr.querySelector(".btn-retrans-row").addEventListener("click", async () => {
      await api(`/api/entries/${it.id}/retranslate`, {
        method: "POST",
        body: JSON.stringify({ engine: getEffectiveEngineName(), engine_config: collectEngineConfig() }),
      });
      showToast("Satır yeniden çevrildi");
      await loadProjects();
      await loadEntries();
    });
    tbody.appendChild(tr);
  }
}

/* ---------- GLOSSARY ---------- */
async function loadGlossary() {
  if (!state.activeProjectId) return;
  const data = await api(`/api/projects/${state.activeProjectId}/glossary`);
  const box = $("glossaryList");
  box.innerHTML = "";
  const terms = data.terms || [];
  if (!terms.length) {
    box.innerHTML = `<div class="muted">Henüz terim yok.</div>`;
    return;
  }
  for (const t of terms) {
    const row = document.createElement("div");
    row.className = "glossary-row";
    row.innerHTML = `
      <div>
        <strong>${escapeHtml(t.source_term)}</strong> → <span>${escapeHtml(t.target_term)}</span>
        <span class="pill ${t.mode === "preserve" ? "pill-indigo" : "pill-emerald"}" style="margin-left:6px;">${t.mode === "preserve" ? "Koru" : "Değiştir"}</span>
      </div>
      <button type="button" class="btn-chip">Sil</button>
    `;
    row.querySelector("button").addEventListener("click", async () => {
      await api(`/api/projects/${state.activeProjectId}/glossary/${t.id}`, { method: "DELETE" });
      showToast("Terim silindi");
      await loadGlossary();
    });
    box.appendChild(row);
  }
}

/* ---------- ADD GAME MODAL + DIRECTORY BROWSER ---------- */
async function scanGames() {
  const box = $("scannedGames");
  box.innerHTML = `<div class="muted">Klasörler taranıyor...</div>`;
  try {
    const data = await api("/api/scan-games");
    const games = data.games || [];
    box.innerHTML = "";
    if (!games.length) {
      box.innerHTML = `<div class="muted">Otomatik taramada oyun bulunamadı; yukarıdan Klasör Seç veya Gözat'ı kullanabilirsiniz.</div>`;
      return;
    }
    for (const g of games) {
      const card = document.createElement("div");
      card.className = "scan-item";
      card.innerHTML = `
        <div>
          <strong>${escapeHtml(g.name)}</strong>
          <div class="muted" style="font-size:11.5px;">${escapeHtml(g.path)}</div>
        </div>
        <span class="pill pill-emerald">Ren'Py Oyunu ✓</span>
      `;
      card.addEventListener("click", () => {
        $("newGamePath").value = g.path;
        box.querySelectorAll(".scan-item").forEach((el) => el.classList.remove("selected"));
        card.classList.add("selected");
        $("modalStatus").textContent = "";
        $("modalStatus").classList.remove("err");
      });
      card.addEventListener("dblclick", () => {
        $("newGamePath").value = g.path;
        confirmAddGame();
      });
      box.appendChild(card);
    }
  } catch (err) {
    box.innerHTML = `<div class="muted">Tarama hatası: ${escapeHtml(err.message)}</div>`;
  }
}

async function browseDirectory(path = "") {
  const data = await api(`/api/browse-dir?path=${encodeURIComponent(path)}`);
  state.currentBrowseDir = data.current;
  $("dirCurrentPath").textContent = data.current;
  $("btnUseCurrentDir").style.display = data.is_renpy_game ? "inline-flex" : "none";

  const bmBox = $("dirBookmarks");
  bmBox.innerHTML = "";
  for (const bm of data.bookmarks || []) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn-chip";
    btn.textContent = bm.label;
    btn.addEventListener("click", () => browseDirectory(bm.path));
    bmBox.appendChild(btn);
  }

  $("btnDirUp").disabled = !data.parent;
  $("btnDirUp").onclick = () => data.parent && browseDirectory(data.parent);
  $("btnUseCurrentDir").onclick = () => {
    $("newGamePath").value = data.current;
    $("dirBrowserPanel").style.display = "none";
  };

  const list = $("dirEntries");
  list.innerHTML = "";
  if (!(data.dirs || []).length) {
    list.innerHTML = `<div class="muted" style="padding:6px;">Alt klasör yok.</div>`;
    return;
  }
  for (const d of data.dirs) {
    const row = document.createElement("div");
    row.className = "dir-row";
    row.innerHTML = `
      <span>📁 ${escapeHtml(d.name)}</span>
      ${d.is_renpy_game ? `<span class="pill pill-emerald">Ren'Py Oyunu ✓</span>` : `<span class="muted">Aç →</span>`}
    `;
    row.addEventListener("click", () => {
      if (d.is_renpy_game) {
        $("newGamePath").value = d.path;
        $("modalStatus").textContent = `Seçildi: ${d.name}`;
        $("modalStatus").classList.remove("err");
      } else {
        browseDirectory(d.path);
      }
    });
    list.appendChild(row);
  }
}

function openAddModal() {
  $("addModal").style.display = "grid";
  $("modalStatus").textContent = "";
  $("modalStatus").classList.remove("err");
  $("dirBrowserPanel").style.display = "none";
  scanGames();
  setTimeout(() => $("newGamePath").focus(), 40);
}

function closeAddModal() {
  $("addModal").style.display = "none";
}

async function confirmAddGame() {
  const path = $("newGamePath").value.trim();
  const st = $("modalStatus");
  const btn = $("btnConfirmAdd");
  if (!path) {
    st.textContent = "Lütfen bir oyun klasörü yolu girin veya listeden bir oyun seçin.";
    st.classList.add("err");
    $("newGamePath").focus();
    return;
  }
  st.classList.remove("err");
  st.textContent = "Oyun analiz ediliyor ve metinler çıkarılıyor (birkaç saniye sürebilir)...";
  btn.disabled = true;
  try {
    const res = await api("/api/projects", { method: "POST", body: JSON.stringify({ game_dir: path }) });
    closeAddModal();
    showToast(`${res.project.name} eklendi (${res.project.stats.total} satır)`);
    await loadProjects();
    await selectProject(res.project.id);
  } catch (err) {
    st.classList.add("err");
    st.textContent = `Hata: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

/* ---------- PATCH / QA ---------- */
function renderQaSummary(qa) {
  $("qaSummaryCards").innerHTML = `
    <div class="mini-kpi"><span>Denetlenen</span><strong>${qa.checked ?? 0}</strong></div>
    <div class="mini-kpi"><span>Hata</span><strong style="color:${qa.errors ? "#fca5a5" : "#86efac"}">${qa.errors ?? 0}</strong></div>
    <div class="mini-kpi"><span>Uyarı</span><strong>${qa.warnings ?? 0}</strong></div>
    <div class="mini-kpi"><span>Onarılan</span><strong style="color:#86efac">${qa.fixed ?? 0}</strong></div>
  `;
}

async function applyPatchAction() {
  if (!state.activeProjectId) return;
  const box = $("patchSummaryBox");
  box.textContent = "Yama uygulanıyor...";
  try {
    const res = await api(`/api/projects/${state.activeProjectId}/apply`, {
      method: "POST",
      body: JSON.stringify({
        default_turkish: $("optDefaultTr").checked,
        add_hotkey: $("optHotkey").checked,
        font_fix: $("optFontFix").value,
        runtime_ui_hook: $("optRuntimeHook").checked,
        live_capture: $("optLiveCapture").checked,
      }),
    });
    const ap = res.applied;
    box.innerHTML = `<span class="pill pill-emerald">Yama Kurulu</span> ${ap.files_written} dosya yazıldı (Font yaması: ${ap.font_override ? "Evet" : "Gerekmedi"} | Runtime UI: ${ap.runtime_ui_hook ? `${ap.ui_map_exact_count} tam / ${ap.ui_map_template_count} şablon` : "Kapalı"})`;
    showToast("Türkçe yama oyuna uygulandı!");
    await loadProjects();
  } catch (err) {
    box.textContent = `Hata: ${err.message}`;
    showToast(err.message, "err");
  }
}

async function exportZipAction() {
  if (!state.activeProjectId) return;
  const res = await fetch(`/api/projects/${state.activeProjectId}/export-zip`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      default_turkish: $("optDefaultTr").checked,
      add_hotkey: $("optHotkey").checked,
      font_fix: $("optFontFix").value,
      runtime_ui_hook: $("optRuntimeHook").checked,
      live_capture: false,
    }),
  });
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${state.activeProject.name}_TR_Yama.zip`;
  a.click();
  URL.revokeObjectURL(url);
  showToast("ZIP yama paketi indiriliyor");
}

/* ---------- EVENT BINDINGS ---------- */
document.querySelectorAll(".tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    $(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

document.querySelectorAll(".engine-card").forEach((card) => {
  card.addEventListener("click", () => selectEngine(card.dataset.engine));
});

$("btnOpenAddModal").addEventListener("click", openAddModal);
$("btnEmptyAdd").addEventListener("click", openAddModal);
$("btnCloseModal").addEventListener("click", closeAddModal);
$("btnCancelModal").addEventListener("click", closeAddModal);
$("btnConfirmAdd").addEventListener("click", confirmAddGame);
$("btnRescanGames").addEventListener("click", scanGames);

$("addModal").addEventListener("click", (e) => {
  if (e.target === $("addModal")) closeAddModal();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("addModal").style.display !== "none") closeAddModal();
});
$("newGamePath").addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    confirmAddGame();
  }
});

$("btnPickFolder").addEventListener("click", async () => {
  const st = $("modalStatus");
  st.classList.remove("err");
  st.textContent = "Klasör seçme penceresi açılıyor...";
  try {
    const res = await api("/api/pick-folder", {
      method: "POST",
      body: JSON.stringify({ start_dir: $("newGamePath").value.trim() }),
    });
    if (res.path) {
      $("newGamePath").value = res.path;
      st.textContent = `Seçildi: ${res.path}`;
    } else if (!res.supported) {
      st.textContent = "Sistem penceresi açılamadı; yerleşik tarayıcı açılıyor.";
      $("dirBrowserPanel").style.display = "block";
      browseDirectory(state.currentBrowseDir);
    } else {
      st.textContent = "";
    }
  } catch (err) {
    st.textContent = "";
    $("dirBrowserPanel").style.display = "block";
    browseDirectory(state.currentBrowseDir);
  }
});

$("btnToggleBrowser").addEventListener("click", () => {
  const panel = $("dirBrowserPanel");
  const open = panel.style.display === "none";
  panel.style.display = open ? "block" : "none";
  if (open) browseDirectory(state.currentBrowseDir);
});

$("btnCopyPath").addEventListener("click", async () => {
  if (!state.activeProject) return;
  try {
    await navigator.clipboard.writeText(state.activeProject.game_dir);
    showToast("Oyun yolu kopyalandı");
  } catch {}
});

$("btnStartTranslate").addEventListener("click", async () => {
  if (!state.activeProjectId) return;
  await api(`/api/projects/${state.activeProjectId}/translate/start`, {
    method: "POST",
    body: JSON.stringify({
      engine: getEffectiveEngineName(),
      workers: Number($("workersInput").value || 4),
      batch_size: Number($("batchSizeInput").value || 25),
      auto_apply: $("optAutoApply").checked,
      engine_config: collectEngineConfig(),
    }),
  });
  showToast("Çeviri başlatıldı");
  await pollJobOnce();
});

$("btnPauseTranslate").addEventListener("click", async () => {
  if (!state.activeProjectId) return;
  await api(`/api/projects/${state.activeProjectId}/translate/pause`, { method: "POST" });
  showToast("Duraklatma istendi");
  await pollJobOnce();
});

$("btnReextract").addEventListener("click", async () => {
  if (!state.activeProjectId) return;
  const res = await api(`/api/projects/${state.activeProjectId}/reextract`, { method: "POST" });
  showToast(`Güncellendi: ${res.sync.preserved} korundu, ${res.sync.added} yeni satır`);
  await loadProjects();
});

$("btnQuickApply").addEventListener("click", applyPatchAction);
$("btnQuickZip").addEventListener("click", exportZipAction);
$("btnApplyPatch").addEventListener("click", applyPatchAction);
$("btnExportZip").addEventListener("click", exportZipAction);
$("btnImportCaptured").addEventListener("click", async () => {
  if (!state.activeProjectId) return;
  const res = await api(`/api/projects/${state.activeProjectId}/import-captured`, {
    method: "POST",
    body: JSON.stringify({ clear: true }),
  });
  const imp = res.imported;
  showToast(`Yakalananlar aktarıldı: ${imp.added} yeni + ${imp.from_tm} TM`);
  await loadProjects();
});

$("btnUninstallPatch").addEventListener("click", async () => {
  if (!state.activeProjectId) return;
  const res = await api(`/api/projects/${state.activeProjectId}/uninstall`, { method: "POST" });
  $("patchSummaryBox").textContent = `Yama kaldırıldı (${res.uninstalled.removed_files} dosya silindi).`;
  showToast("Yama oyundan kaldırıldı");
  await loadProjects();
});

let searchTimer = null;
$("filterSearch").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.page = 1;
    loadEntries();
  }, 280);
});
$("filterFile").addEventListener("change", () => {
  state.page = 1;
  loadEntries();
});
document.querySelectorAll("#statusPills .spill").forEach((pill) => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#statusPills .spill").forEach((p) => p.classList.remove("active"));
    pill.classList.add("active");
    state.statusFilter = pill.dataset.status || "";
    state.page = 1;
    loadEntries();
  });
});
$("btnPrevPage").addEventListener("click", () => { if (state.page > 1) { state.page--; loadEntries(); } });
$("btnNextPage").addEventListener("click", () => { state.page++; loadEntries(); });

$("btnAddGlossary").addEventListener("click", async () => {
  const s = $("glossSource").value.trim();
  const t = $("glossTarget").value.trim() || s;
  const m = $("glossMode").value;
  if (!s) return;
  await api(`/api/projects/${state.activeProjectId}/glossary`, {
    method: "POST",
    body: JSON.stringify({ source_term: s, target_term: t, mode: m }),
  });
  $("glossSource").value = "";
  $("glossTarget").value = "";
  showToast("Terim eklendi");
  await loadGlossary();
});

$("btnRunQa").addEventListener("click", async () => {
  $("qaOutput").textContent = "QA denetimi çalıştırılıyor...";
  const res = await api(`/api/projects/${state.activeProjectId}/qa`, { method: "POST", body: JSON.stringify({ auto_fix: false }) });
  renderQaSummary(res.qa);
  $("qaOutput").textContent = JSON.stringify(res.qa, null, 2);
  showToast("QA denetimi tamamlandı");
  await loadProjects();
});

$("btnFixQa").addEventListener("click", async () => {
  $("qaOutput").textContent = "Otomatik QA onarımı çalıştırılıyor...";
  const res = await api(`/api/projects/${state.activeProjectId}/qa`, { method: "POST", body: JSON.stringify({ auto_fix: true }) });
  renderQaSummary(res.qa);
  $("qaOutput").textContent = JSON.stringify(res.qa, null, 2);
  showToast("QA onarımı tamamlandı");
  await loadProjects();
});

$("btnRunLint").addEventListener("click", async () => {
  $("qaOutput").textContent = "Ren'Py Lint çalıştırılıyor...";
  const res = await api(`/api/projects/${state.activeProjectId}/lint`, { method: "POST" });
  $("qaOutput").textContent = JSON.stringify(res, null, 2);
  showToast(res.patch_errors?.length ? "Lint uyarısı bulundu" : "Ren'Py Lint temiz ✓", res.patch_errors?.length ? "err" : "ok");
});

/* ---------- INIT ---------- */
loadEngines();
loadProjects();
