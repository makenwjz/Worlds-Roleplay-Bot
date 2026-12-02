/* ── 令牌管理 ─────────────────────────────── */
const TOKEN_KEY = "rp_admin_token";
let token = localStorage.getItem(TOKEN_KEY) || "";

function setToken(t) {
  token = t;
  localStorage.setItem(TOKEN_KEY, t);
}
function clearToken() {
  token = "";
  localStorage.removeItem(TOKEN_KEY);
}

/* ── 安全取元素（元素缺失时返回 null 而不抛错，避免缓存混载报错）── */
function $id(id) {
  return document.getElementById(id);
}

/* ── API 请求 ─────────────────────────────── */
async function api(method, path, body) {
  const opts = {
    method,
    headers: {
      "Authorization": `Bearer ${token}`,
      "Content-Type": "application/json",
    },
  };
  if (body) opts.body = JSON.stringify(body);
  const resp = await fetch(`/api${path}`, opts);
  if (resp.status === 401) {
    clearToken();
    showLogin();
    const e = new Error("未授权");
    e.status = 401;
    throw e;
  }
  // 429 = 被限流（不是令牌错！）。单独标记，且**不能清 token** ——
  // 之前把 429 当普通错误，登录页一律显示「令牌无效」并清掉正确 token，
  // 用户会以为密码错了，反复重试，永远进不去。
  if (resp.status === 429) {
    const e = new Error("尝试次数过多，请等一分钟再试");
    e.status = 429;
    throw e;
  }
  if (!resp.ok) {
    const e = new Error(await resp.text());
    e.status = resp.status;
    throw e;
  }
  return resp.json();
}

/* ── 登录 ─────────────────────────────────── */
const loginOverlay = document.getElementById("login-overlay");
const appEl = document.getElementById("app");

function showLogin() {
  loginOverlay.classList.remove("hidden");
  appEl.classList.add("hidden");
}
function showApp() {
  loginOverlay.classList.add("hidden");
  appEl.classList.remove("hidden");
  loadLibraries();
  loadPersonas();
  loadSettings();
  loadTrpgConfig();
  loadVoiceChars();
}

document.getElementById("login-btn").addEventListener("click", async () => {
  const t = document.getElementById("login-token").value.trim();
  if (!t) return;
  try {
    setToken(t);
    await api("POST", "/auth");
    document.getElementById("login-error").textContent = "";
    showApp();
  } catch (e) {
    if (e && e.status === 429) {
      // 限流：不清 token，提示等待
      document.getElementById("login-error").textContent = "尝试次数过多，请等一分钟再试";
    } else {
      document.getElementById("login-error").textContent = "令牌无效，请重试";
      clearToken();
    }
  }
});
document.getElementById("login-token").addEventListener("keydown", (e) => {
  if (e.key === "Enter") document.getElementById("login-btn").click();
});
document.getElementById("logout-btn").addEventListener("click", () => {
  clearToken();
  showLogin();
});

/* ── Tab 切换 ─────────────────────────────── */
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById(`tab-${tab.dataset.tab}`).classList.add("active");
    if (tab.dataset.tab === "conversations") loadConversations();
    if (tab.dataset.tab === "franchise") loadFranchiseStatus();
    if (tab.dataset.tab === "trpg") loadTrpgSessions();
  });
});

/* ── 角色管理 ─────────────────────────────── */
let currentLibrary = "";
let libraryList = [];

function setSummary() {
  const el = document.getElementById("library-summary");
  if (currentLibrary) el.textContent = `当前库：${currentLibrary}`;
  else el.textContent = libraryList.length ? `共 ${libraryList.reduce((a, b) => a + b.count, 0)} 个角色，${libraryList.length} 个库` : "";
}

/* ── 二级目录（总库折叠）状态 ───────────────── */
let libCollapsed = {};
function loadCollapse() {
  try { libCollapsed = JSON.parse(localStorage.getItem("lib_collapsed") || "{}") || {}; } catch { libCollapsed = {}; }
}
function toggleCollapse(name) {
  libCollapsed[name] = !libCollapsed[name];
  localStorage.setItem("lib_collapsed", JSON.stringify(libCollapsed));
  loadLibraries();
}

async function loadLibraries() {
  try {
    libraryList = await api("GET", "/libraries");
  } catch { libraryList = []; }
  const total = libraryList.reduce((a, b) => a + b.count, 0);
  // 按二级目录分组：parent 非空的挂到父库（总库）下
  const children = {};
  const tops = [];
  for (const l of libraryList) {
    if (l.parent) (children[l.parent] = children[l.parent] || []).push(l);
    else tops.push(l);
  }
  loadCollapse();
  const actions = (l) => `
    <span class="lib-item-actions" onclick="event.stopPropagation()">
      <button class="lib-act" title="重命名" onclick="renameLibrary('${esc(l.name)}')">✎</button>
      ${l.name !== "未分类" ? `<button class="lib-act danger" title="删除" onclick="deleteLibrary('${esc(l.name)}')">🗑</button>` : ""}
    </span>`;
  const items = [
    `<div class="lib-item ${currentLibrary === "" ? "active" : ""}" onclick="selectLibrary('')">
       <span class="lib-item-name">全部</span>
       <span class="lib-item-count">${total}</span>
     </div>`,
  ];
  for (const t of tops) {
    const subs = children[t.name] || [];
    const agg = t.count + subs.reduce((a, b) => a + b.count, 0);
    const isCollapsed = !!libCollapsed[t.name];
    items.push(`
      <div class="lib-group${isCollapsed ? " collapsed" : ""}">
        <div class="lib-item ${currentLibrary === t.name ? "active" : ""}" onclick="selectLibrary('${esc(t.name)}')">
          ${subs.length ? `<span class="lib-caret" style="cursor:pointer;margin-right:2px;width:14px;display:inline-block" onclick="event.stopPropagation();toggleCollapse('${esc(t.name)}')" title="${isCollapsed ? "展开" : "折叠"}">${isCollapsed ? "▸" : "▾"}</span>` : ""}
          <span class="lib-item-name">${esc(t.name)}</span>
          <span class="lib-item-count">${agg}</span>
          ${actions(t)}
        </div>
        ${isCollapsed ? "" : subs.map((s) => `
          <div class="lib-item lib-sub ${currentLibrary === s.name ? "active" : ""}" style="padding-left:18px" onclick="selectLibrary('${esc(s.name)}')">
            <span class="lib-item-name">${esc(s.name)}</span>
            <span class="lib-item-count">${s.count}</span>
            ${actions(s)}
          </div>`).join("")}
      </div>`);
  }
  const listEl = document.getElementById("lib-list");
  if (!libraryList.length) {
    listEl.innerHTML = '<div class="muted lib-empty">还没有库，点下方「＋ 新建库」创建</div>';
  } else {
    listEl.innerHTML = items.join("");
  }
  setSummary();
  // 同步编辑/导入弹窗的库下拉
  const options = ["未分类", ...libraryList.map((l) => l.name)].filter((v, i, a) => a.indexOf(v) === i)
    .map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
  const editSel = document.getElementById("edit-library");
  const importSel = document.getElementById("import-library");
  if (editSel && !editSel.dataset.set) { editSel.innerHTML = options; editSel.dataset.set = "1"; }
  if (importSel && !importSel.dataset.set) { importSel.innerHTML = options; importSel.dataset.set = "1"; }
}

async function selectLibrary(name) {
  currentLibrary = name;
  document.getElementById("persona-search").value = "";
  await loadLibraries();
  await loadPersonas();
}

function searchPersonas(text) {
  clearTimeout(searchPersonas._t);
  searchPersonas._t = setTimeout(loadPersonas, 250);
}

async function loadPersonas() {
  const grid = document.getElementById("persona-grid");
  const q = (document.getElementById("persona-search").value || "").trim();
  try {
    const url = "/personas" + (currentLibrary ? `?library=${encodeURIComponent(currentLibrary)}` : "");
    let list = await api("GET", url);
    if (q) {
      const lower = q.toLowerCase();
      list = list.filter((p) =>
        (p.name || "").toLowerCase().includes(lower) ||
        (p.nickname || "").toLowerCase().includes(lower) ||
        (p.description || "").toLowerCase().includes(lower)
      );
    }
    if (!list.length) {
      grid.innerHTML = '<div class="empty-state">该库下还没有角色</div>';
      return;
    }
    grid.innerHTML = list.map((p) => `
      <div class="persona-card${batchMode ? " batch-on" : ""}">
        ${batchMode ? `<label class="card-check" onclick="event.stopPropagation()">
          <input type="checkbox" ${batchSel.has(p.id) ? "checked" : ""} onchange="toggleBatchSel(${p.id}, this.checked)">
        </label>` : ""}
        <div class="card-avatar">${p.avatar || "🎭"}</div>
        <div class="card-name">${esc(p.name)} ${p.is_active ? "" : '<span class="badge-off">已禁用</span>'}</div>
        <div class="card-desc">${esc(p.description || "无简介")}</div>
        <div class="card-meta">
          ${p.nickname ? `<span>昵称: ${esc(p.nickname)}</span>` : ""}
          ${p.model ? `<span>模型: ${esc(p.model)}</span>` : ""}
          <span>温度: ${p.temperature}</span>
        </div>
        <div class="card-actions">
          <button class="btn-ghost" onclick="openEditModal(${p.id})">编辑</button>
          <button class="btn-ghost" onclick="openWorldModal(${p.id}, '${esc(p.name)}')">世界观</button>
          <button class="btn-danger" onclick="deletePersona(${p.id}, '${esc(p.name)}')">删除</button>
        </div>
      </div>`).join("");
  } catch (e) {
    grid.innerHTML = '<div class="empty-state">加载失败，请检查网络</div>';
  }
}

/* ── 批量移动 ─────────────────────────────── */
let batchMode = false;
const batchSel = new Set();

function toggleBatch() {
  batchMode = !batchMode;
  batchSel.clear();
  const bar = document.getElementById("batch-bar");
  if (bar) bar.classList.toggle("hidden", !batchMode);
  const btn = document.getElementById("batch-btn");
  if (btn) btn.textContent = batchMode ? "取消批量" : "批量移动";
  if (batchMode) renderBatchBar();
  loadPersonas();
}

function toggleBatchSel(id, checked) {
  if (checked) batchSel.add(id); else batchSel.delete(id);
  renderBatchBar();
}

function renderBatchBar() {
  const bar = document.getElementById("batch-bar");
  if (!bar || bar.classList.contains("hidden")) return;
  const opts = ["未分类", ...libraryList.map((l) => l.name)]
    .filter((v, i, a) => a.indexOf(v) === i)
    .map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
  document.getElementById("batch-target").innerHTML = opts;
  document.getElementById("batch-count").textContent = `已选 ${batchSel.size} 个角色`;
  document.getElementById("batch-move").disabled = batchSel.size === 0;
}

async function moveSelected() {
  const target = document.getElementById("batch-target").value;
  if (!target) return;
  try {
    for (const id of batchSel) {
      await api("POST", `/personas/${id}/library`, { library: target });
    }
    alert(`已将 ${batchSel.size} 个角色移动到「${target}」`);
  } catch (e) {
    alert("移动失败：" + (e.message || e));
  }
  batchSel.clear();
  if (batchMode) toggleBatch();
  await loadLibraries();
  await loadPersonas();
}

/* ── 角色库管理 ────────────────────────────── */
const libraryModal = document.getElementById("library-modal");

function openLibraryModal(name) {
  document.getElementById("new-library-name").value = "";
  const listEl = document.getElementById("library-manage-list");
  // 分组展示：总库 → 子库
  const children = {};
  const tops = [];
  for (const l of libraryList) {
    if (l.parent) (children[l.parent] = children[l.parent] || []).push(l);
    else tops.push(l);
  }
  const rows = [];
  for (const t of tops) {
    const subs = children[t.name] || [];
    const agg = t.count + subs.reduce((a, b) => a + b.count, 0);
    rows.push(`<div class="lib-row">
      <span>📁 ${esc(t.name)} (${agg})</span>
      <span class="lib-row-actions">
        <button class="btn-ghost" onclick="renameLibrary('${esc(t.name)}')">重命名</button>
        ${t.name !== "未分类" ? `<button class="btn-danger" onclick="deleteLibrary('${esc(t.name)}')">删除</button>` : ""}
      </span>
    </div>`);
    for (const s of subs) {
      rows.push(`<div class="lib-row" style="padding-left:24px">
        <span>↳ ${esc(s.name)} (${s.count})</span>
        <span class="lib-row-actions">
          <button class="btn-ghost" onclick="renameLibrary('${esc(s.name)}')">重命名</button>
          ${s.name !== "未分类" ? `<button class="btn-danger" onclick="deleteLibrary('${esc(s.name)}')">删除</button>` : ""}
        </span>
      </div>`);
    }
  }
  listEl.innerHTML = rows.join("");
  libraryModal.classList.remove("hidden");
  document.getElementById("new-library-name").focus();
}
function closeLibraryModal() { libraryModal.classList.add("hidden"); }

async function addLibrary() {
  const name = document.getElementById("new-library-name").value.trim();
  if (!name) { alert("请输入库名"); return; }
  await api("POST", "/libraries", { name });
  closeLibraryModal();
  await loadLibraries();
  await selectLibrary(name);
}

async function renameLibrary(name) {
  const newName = prompt(`将库「${name}」重命名为：`, name);
  if (!newName || newName.trim() === name) return;
  await api("PUT", "/libraries", { old_name: name, new_name: newName.trim() });
  closeLibraryModal();
  await loadLibraries();
  await loadPersonas();
}

async function deleteLibrary(name) {
  if (!confirm(`删除库「${name}」？库内角色会移到「未分类」，角色不会删除。`)) return;
  await api("DELETE", `/libraries/${encodeURIComponent(name)}`);
  if (currentLibrary === name) currentLibrary = "";
  closeLibraryModal();
  await loadLibraries();
  await loadPersonas();
}

/* ── 编辑弹窗 ─────────────────────────────── */
const editModal = document.getElementById("edit-modal");

function openEditModal(id) {
  document.getElementById("edit-id").value = id || "";
  document.getElementById("modal-title").textContent = id ? "编辑角色" : "新建角色";
  if (id) {
    api("GET", `/personas/${id}`).then((p) => {
      document.getElementById("edit-name").value = p.name || "";
      document.getElementById("edit-nickname").value = p.nickname || "";
      document.getElementById("edit-avatar").value = p.avatar || "";
      document.getElementById("edit-description").value = p.description || "";
      document.getElementById("edit-system-prompt").value = p.system_prompt || "";
      document.getElementById("edit-world-setting").value = p.world_setting || "";
      document.getElementById("edit-greeting").value = p.greeting || "";
      document.getElementById("edit-model").value = p.model || "";
      document.getElementById("edit-temperature").value = p.temperature;
      document.getElementById("edit-temp-val").textContent = p.temperature;
      document.getElementById("edit-is-active").value = p.is_active ? "1" : "0";
      setLibrarySelect("edit-library", p.library || "未分类");
      setVoiceCharSelect(p.voice_character || "");
    });
  } else {
    ["edit-name","edit-nickname","edit-avatar","edit-description",
     "edit-system-prompt","edit-world-setting","edit-greeting","edit-model"].forEach((id) => {
      document.getElementById(id).value = "";
    });
    document.getElementById("edit-temperature").value = 0.8;
    document.getElementById("edit-temp-val").textContent = "0.8";
    document.getElementById("edit-is-active").value = "1";
    setLibrarySelect("edit-library", currentLibrary || "未分类");
    setVoiceCharSelect("");
  }
  editModal.classList.remove("hidden");
}

function setLibrarySelect(id, value) {
  const sel = document.getElementById(id);
  if (!sel) return;
  if (![...sel.options].some((o) => o.value === value)) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = value;
    sel.appendChild(opt);
  }
  sel.value = value;
}

/* 语音音色下拉：410 个原神/崩铁角色，可多选（用 datalist 搜索） */
let VOICE_CHARS = [];
async function loadVoiceChars() {
  try {
    const r = await api("GET", "/voice-chars");
    VOICE_CHARS = (r && r.chars) || [];
    const sel = document.getElementById("edit-voice-character");
    if (!sel) return;
    sel.innerHTML = "";
    const auto = document.createElement("option");
    auto.value = "";
    auto.textContent = "自动（按角色名匹配）";
    sel.appendChild(auto);
    VOICE_CHARS.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c;
      opt.textContent = c;
      sel.appendChild(opt);
    });
  } catch (e) { console.warn("加载音色列表失败", e); }
}
function setVoiceCharSelect(value) {
  const sel = document.getElementById("edit-voice-character");
  if (!sel) return;
  if (value && ![...sel.options].some((o) => o.value === value)) {
    const opt = document.createElement("option");
    opt.value = value;
    opt.textContent = value;
    sel.appendChild(opt);
  }
  sel.value = value || "";
}
function closeEditModal() { editModal.classList.add("hidden"); }

/* ── 世界观查看弹窗 ─────────────────────────── */
const worldModal = document.getElementById("world-modal");

function openWorldModal(id, name) {
  document.getElementById("world-modal-title").textContent = `世界观 - ${name}`;
  const el = document.getElementById("world-modal-content");
  el.textContent = "加载中…";
  worldModal.classList.remove("hidden");
  api("GET", `/personas/${id}`).then((p) => {
    el.textContent = p.world_setting || "（该角色暂无世界观设定）";
  }).catch(() => {
    el.textContent = "加载失败";
  });
}
function closeWorldModal() { worldModal.classList.add("hidden"); }

document.getElementById("edit-temperature").addEventListener("input", (e) => {
  document.getElementById("edit-temp-val").textContent = e.target.value;
});

async function savePersona() {
  const id = document.getElementById("edit-id").value;
  const name = document.getElementById("edit-name").value.trim();
  if (!name) { alert("请填写角色名称"); return; }
  const body = {
    name,
    nickname: document.getElementById("edit-nickname").value.trim(),
    avatar: document.getElementById("edit-avatar").value.trim(),
    description: document.getElementById("edit-description").value.trim(),
    system_prompt: document.getElementById("edit-system-prompt").value,
    world_setting: document.getElementById("edit-world-setting").value,
    greeting: document.getElementById("edit-greeting").value,
    model: document.getElementById("edit-model").value.trim(),
    temperature: parseFloat(document.getElementById("edit-temperature").value),
    is_active: document.getElementById("edit-is-active").value === "1",
    library: document.getElementById("edit-library").value || "未分类",
    voice_character: document.getElementById("edit-voice-character").value || "",
  };
  try {
    if (id) await api("PUT", `/personas/${id}`, body);
    else    await api("POST", "/personas", body);
    closeEditModal();
    loadPersonas();
  } catch (e) { alert("保存失败: " + e.message); }
}

async function deletePersona(id, name) {
  if (!confirm(`确定删除角色「${name}」？此操作不可撤销。`)) return;
  try {
    await api("DELETE", `/personas/${id}`);
    loadPersonas();
  } catch (e) { alert("删除失败: " + e.message); }
}

/* ── 接口设置 ─────────────────────────────── */

async function loadSettings() {
  try {
    const s = await api("GET", "/settings");
    document.getElementById("set-api-base").value = "";
    document.getElementById("set-api-base").placeholder = "已配置（出于安全考虑不显示，留空保存则保持原值）";
    document.getElementById("set-api-key").value = s.llm_api_key || "";
    document.getElementById("set-model").value = "";
    document.getElementById("set-model").placeholder = "已配置（出于安全考虑不显示，留空保存则保持原值）";
    document.getElementById("set-temperature").value = s.llm_temperature || 0.8;
    document.getElementById("temp-val").textContent = s.llm_temperature || 0.8;
    document.getElementById("set-max-history").value = s.llm_max_history || 20;
    document.getElementById("set-jailbreak-prompt").value = s.jailbreak_prompt || "";
    // 主 API（地址/模型不回显明文，仅显示是否已配置）
    document.getElementById("set-primary-api-base").value = "";
    document.getElementById("set-primary-api-base").placeholder = s.llm_primary_base ? "已配置（出于安全考虑不显示，留空保存则保持原值）" : "";
    document.getElementById("set-primary-model").value = "";
    document.getElementById("set-primary-model").placeholder = s.llm_primary_model ? "已配置（出于安全考虑不显示，留空保存则保持原值）" : "";
    document.getElementById("set-primary-api-key").value = "";
    const elPrivate = $id("set-private-action-mode"); if (elPrivate) elPrivate.checked = s.private_action_mode !== "false";
    const elVision = $id("set-vision-enabled"); if (elVision) elVision.checked = s.vision_enabled === "true" || s.vision_enabled === true;
    document.getElementById("set-vision-api-base").value = s.vision_api_base || "";
    document.getElementById("set-vision-custom-key").value = s.vision_custom_key || "";
    document.getElementById("set-vision-model").value = s.vision_model || "Qwen/Qwen3-VL-8B-Instruct";
    // 生图设置
    try {
      const dl = document.getElementById("set-draw-daily-limit");
      if (dl) dl.value = s.draw_daily_limit || 50;
      const de = document.getElementById("set-draw-engine");
      if (de) de.value = s.draw_engine || "latent";
      const lk = document.getElementById("set-latent-draw-key");
      if (lk) lk.value = s.latent_draw_key || "";
      const lb = document.getElementById("set-latent-draw-base");
      if (lb) lb.value = s.latent_draw_base || "";
    } catch (e) { console.warn("生图设置回填失败", e); }
    document.getElementById("set-napcat-container").value = s.napcat_container || "napcat";
    document.getElementById("set-obey-keyword").value = s.obey_keyword || "";
    document.getElementById("set-submit-audit-group").value = s.submit_audit_group || "";
    document.getElementById("set-video-blacklist").value = s.video_blacklist_groups || "";
    document.getElementById("set-video-whitelist").value = s.video_whitelist_groups || "";
    document.getElementById("set-video-dl-mode").value = s.video_dl_mode || "all";
    const elAc = $id("set-active-chat-enabled"); if (elAc) elAc.checked = !(s.active_chat_enabled === "false" || s.active_chat_enabled === false);
    document.getElementById("set-ac-min-cooldown").value = s.active_chat_min_cooldown_min || 30;
    document.getElementById("set-ac-max-cooldown").value = s.active_chat_max_cooldown_min || 90;
    const prob = (s.active_chat_prob === undefined ? 0.5 : parseFloat(s.active_chat_prob)) * 100;
    document.getElementById("set-ac-prob").value = prob;
    document.getElementById("ac-prob-val").textContent = Math.round(prob);
    document.getElementById("set-ac-threshold").value = s.active_chat_join_threshold || 20;
    const checkMin = s.active_chat_check_min || 5;
    const checkMax = s.active_chat_check_max || 10;
    document.getElementById("set-ac-check").value = checkMin + "-" + checkMax;
    document.getElementById("set-ac-groups").value = s.active_chat_groups || "";
    document.getElementById("set-ac-mode").value = s.active_chat_group_mode || "off";
    document.getElementById("set-analyze-groups").value = s.analyze_groups || "";
    document.getElementById("set-known-user-facts").value = s.known_user_facts || "";
    const elVoice = $id("set-voice-enabled"); if (elVoice) elVoice.checked = s.voice_enabled === "true" || s.voice_enabled === true;
    document.getElementById("set-voice-base").value = s.voice_base || "http://127.0.0.1:17872";
    document.getElementById("set-voice-mode").value = s.voice_mode || "reply";
    const vp = (s.voice_prob === undefined ? 0.5 : parseFloat(s.voice_prob)) * 100;
    document.getElementById("set-voice-prob").value = vp;
    document.getElementById("voice-prob-val").textContent = Math.round(vp);
    document.getElementById("set-voice-cooldown").value = s.voice_cooldown_min || 5;
    document.getElementById("set-voice-min-len").value = s.voice_min_len || 8;
    document.getElementById("set-voice-guarantee").value = s.voice_guarantee || 6;
    document.getElementById("set-voice-warp").value = s.voice_warp_prob !== undefined ? Math.round(s.voice_warp_prob * 100) : 50;
    // 跑团 API（地址/模型不回显明文，仅显示是否已配置；Key 回显脱敏值，留空保存保持原值）
    const elTrBase = $id("set-trpg-api-base"); if (elTrBase) {
      elTrBase.value = "";
      elTrBase.placeholder = s.trpg_api_base ? "已配置（出于安全考虑不显示，留空保存则保持原值）" : "兼容 OpenAI 接口格式，如 https://api.deepseek.com/v1";
    }
    const elTrModel = $id("set-trpg-model"); if (elTrModel) {
      elTrModel.value = "";
      elTrModel.placeholder = s.trpg_model ? "已配置（出于安全考虑不显示，留空保存则保持原值）" : "";
    }
    const elTrKey = $id("set-trpg-api-key"); if (elTrKey) elTrKey.value = "";
    const elTrTemp = $id("set-trpg-temperature"); if (elTrTemp) {
      const tv = s.trpg_temperature != null && s.trpg_temperature !== "" ? parseFloat(s.trpg_temperature) : 0.8;
      elTrTemp.value = tv;
      const tvEl = $id("trpg-temp-val"); if (tvEl) tvEl.textContent = tv;
    }
  } catch {}
}
document.getElementById("set-temperature").addEventListener("input", (e) => {
  document.getElementById("temp-val").textContent = e.target.value;
});
document.getElementById("set-ac-prob").addEventListener("input", (e) => {
  document.getElementById("ac-prob-val").textContent = e.target.value;
});
document.getElementById("set-voice-prob").addEventListener("input", (e) => {
  document.getElementById("voice-prob-val").textContent = e.target.value;
});
const elTrpgTemp = $id("set-trpg-temperature"); if (elTrpgTemp) {
  elTrpgTemp.addEventListener("input", (e) => {
    const tvEl = $id("trpg-temp-val"); if (tvEl) tvEl.textContent = e.target.value;
  });
}
async function saveSettings() {
  try {
    await api("PUT", "/settings", {
      llm_api_base: document.getElementById("set-api-base").value.trim(),
      llm_api_key: document.getElementById("set-api-key").value.trim(),
      llm_model: document.getElementById("set-model").value.trim(),
      llm_primary_base: document.getElementById("set-primary-api-base").value.trim(),
      llm_primary_key: document.getElementById("set-primary-api-key").value.trim(),
      llm_primary_model: document.getElementById("set-primary-model").value.trim(),
      llm_temperature: parseFloat(document.getElementById("set-temperature").value),
      llm_max_history: parseInt(document.getElementById("set-max-history").value),
      jailbreak_prompt: document.getElementById("set-jailbreak-prompt").value,
      private_action_mode: ($id("set-private-action-mode")?.checked) ?? false,
      vision_enabled: ($id("set-vision-enabled")?.checked) ?? false,
      vision_api_base: document.getElementById("set-vision-api-base").value.trim(),
      vision_custom_key: document.getElementById("set-vision-custom-key").value.trim(),
      vision_model: document.getElementById("set-vision-model").value.trim(),
      // 生图设置
      draw_daily_limit: (document.getElementById("set-draw-daily-limit") || {}).value || "50",
      draw_engine: (document.getElementById("set-draw-engine") || {}).value || "latent",
      latent_draw_key: (document.getElementById("set-latent-draw-key") || {}).value.trim
        ? document.getElementById("set-latent-draw-key").value.trim() : "",
      latent_draw_base: (document.getElementById("set-latent-draw-base") || {}).value.trim
        ? document.getElementById("set-latent-draw-base").value.trim() : "",
      napcat_container: document.getElementById("set-napcat-container").value.trim(),
      obey_keyword: document.getElementById("set-obey-keyword").value.trim(),
      submit_audit_group: document.getElementById("set-submit-audit-group").value.trim(),
      video_blacklist_groups: document.getElementById("set-video-blacklist").value.trim(),
      video_whitelist_groups: document.getElementById("set-video-whitelist").value.trim(),
      video_dl_mode: document.getElementById("set-video-dl-mode").value,
      active_chat_enabled: ($id("set-active-chat-enabled")?.checked) ?? false,
      active_chat_min_cooldown_min: parseInt(document.getElementById("set-ac-min-cooldown").value),
      active_chat_max_cooldown_min: parseInt(document.getElementById("set-ac-max-cooldown").value),
      active_chat_prob: parseFloat(document.getElementById("set-ac-prob").value) / 100,
      active_chat_join_threshold: parseInt(document.getElementById("set-ac-threshold").value),
      active_chat_check_min: parseInt(document.getElementById("set-ac-check").value.split("-")[0]),
      active_chat_check_max: parseInt(document.getElementById("set-ac-check").value.split("-")[1]),
      active_chat_groups: document.getElementById("set-ac-groups").value.trim(),
      active_chat_group_mode: document.getElementById("set-ac-mode").value,
      analyze_groups: document.getElementById("set-analyze-groups").value.trim(),
      known_user_facts: document.getElementById("set-known-user-facts").value.trim(),
      voice_enabled: ($id("set-voice-enabled")?.checked) ?? false,
      voice_base: document.getElementById("set-voice-base").value.trim(),
      voice_mode: document.getElementById("set-voice-mode").value,
      voice_prob: parseFloat(document.getElementById("set-voice-prob").value) / 100,
      voice_cooldown_min: parseInt(document.getElementById("set-voice-cooldown").value),
      voice_min_len: parseInt(document.getElementById("set-voice-min-len").value),
      voice_guarantee: parseInt(document.getElementById("set-voice-guarantee").value),
      voice_warp_prob: parseFloat(document.getElementById("set-voice-warp").value) / 100,
      trpg_api_base: ($id("set-trpg-api-base")?.value || "").trim(),
      trpg_model: ($id("set-trpg-model")?.value || "").trim(),
      trpg_api_key: ($id("set-trpg-api-key")?.value || "").trim(),
      trpg_temperature: parseFloat($id("set-trpg-temperature")?.value ?? "0.8"),
    });
    const el = document.getElementById("settings-saved");
    el.classList.remove("hidden");
    setTimeout(() => el.classList.add("hidden"), 2000);
  } catch (e) { alert("保存失败: " + e.message); }
}

/* ── 对话记录 ─────────────────────────────── */
async function loadConversations() {
  const el = document.getElementById("conv-list");
  try {
    const list = await api("GET", "/conversations?limit=100");
    if (!list.length) {
      el.innerHTML = '<div class="empty-state">暂无对话记录</div>';
      return;
    }
    el.innerHTML = list.map((c) => `
      <div class="conv-item">
        <div class="conv-avatar">${c.role === "user" ? "👤" : "🤖"}</div>
        <div class="conv-info">
          <div class="conv-top">
            <span>用户: ${esc(c.user_id)}</span>
            <span>角色: ${esc(c.persona_name || "已删除")}</span>
            <span>${esc(c.created_at)}</span>
          </div>
          <div class="conv-content conv-role-${c.role}">${esc(c.content)}</div>
        </div>
      </div>`).join("");
  } catch { el.innerHTML = '<div class="empty-state">加载失败</div>'; }
}

/* ── 角色卡导入 ────────────────────────────── */
const importModal = document.getElementById("import-modal");

function openImportModal() {
  document.getElementById("import-card-json").value = "";
  document.getElementById("import-card-file").value = "";
  document.getElementById("import-error").classList.add("hidden");
  setLibrarySelect("import-library", currentLibrary || "未分类");
  importModal.classList.remove("hidden");
}
function closeImportModal() { importModal.classList.add("hidden"); }

function handleCardFile(input) {
  const file = input.files[0];
  if (!file) return;
  const isPng = file.type === "image/png" || /\.png$/i.test(file.name);
  if (isPng) {
    importPngFile(file);
    return;
  }
  const reader = new FileReader();
  reader.onload = function(e) {
    document.getElementById("import-card-json").value = e.target.result;
    document.getElementById("import-error").classList.add("hidden");
  };
  reader.readAsText(file);
}

async function importPngFile(file) {
  const el = document.getElementById("import-error");
  el.classList.add("hidden");
  const fd = new FormData();
  fd.append("file", file);
  fd.append("library", document.getElementById("import-library").value || "未分类");
  try {
    const res = await fetch("/api/personas/import_png", {
      method: "POST",
      headers: { "Authorization": `Bearer ${token}` },
      body: fd,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
    closeImportModal();
    loadPersonas();
  } catch (e) {
    el.textContent = "导入失败: " + (e.message || "未知错误");
    el.classList.remove("hidden");
    document.getElementById("import-card-file").value = "";
  }
}

async function importCard() {
  const el = document.getElementById("import-error");
  el.classList.add("hidden");
  const raw = document.getElementById("import-card-json").value.trim();
  if (!raw) { el.textContent = "请粘贴角色卡 JSON 或上传文件"; el.classList.remove("hidden"); return; }

  let card;
  try { card = JSON.parse(raw); } catch (e) {
    el.textContent = "JSON 格式错误，请检查"; el.classList.remove("hidden"); return;
  }

  try {
    await api("POST", "/personas/import", {
      card,
      library: document.getElementById("import-library").value || "未分类",
    });
    closeImportModal();
    loadPersonas();
  } catch (e) {
    el.textContent = "导入失败: " + (e.message || "未知错误");
    el.classList.remove("hidden");
  }
}

/* ── 工具 ─────────────────────────────────── */
function esc(s) {
  if (!s) return "";
  return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}

/* ── 重启机器人 ───────────────────────────── */
async function restartBot() {
  const btn = document.getElementById("restart-btn");
  if (btn.disabled) return;
  if (!confirm("确定要重启机器人吗？\n重启期间（约10秒）机器人无法收发消息。")) return;
  btn.disabled = true;
  btn.textContent = "🔄 重启中...";
  try {
    await api("POST", "/restart");
    // 重启会断开服务，等一会后重新加载页面
    setTimeout(() => {
      location.reload();
    }, 12000);
  } catch (e) {
    alert("重启请求失败: " + (e.message || "未知错误"));
    btn.disabled = false;
    btn.textContent = "🔄 重启机器人";
  }
}

/* ── 启动 ─────────────────────────────────── */
if (token) {
  api("POST", "/auth").then(showApp).catch(showLogin);
} else {
  showLogin();
}

/* ── 数据源中心 ───────────────────────────── */
let franchiseSources = [];

async function loadFranchiseStatus() {
  try {
    const r = await api("GET", "/franchise/status");
    franchiseSources = r.sources || [];
    const box = document.getElementById("franchise-status");
    if (!box) return;
    const sel = document.getElementById("franchise-select");
    sel.innerHTML = "";
    if (!franchiseSources.length) {
      box.innerHTML = '<p class="muted">暂无数据源</p>';
    } else {
      box.innerHTML = franchiseSources.map((s) => `
        <div class="franchise-card glass">
          <span class="dot ${(s.canon_version || "").trim() ? "ok" : ""}"></span>
          <div class="franchise-card-title">${esc(s.display)} <span class="badge">${esc(s.name)}</span></div>
          <div class="franchise-card-row">当前版本：<b>${esc(s.canon_version || "—")}</b></div>
          <div class="franchise-card-row">最近检查：${esc(s.last_check || "—")}</div>
        </div>`).join("");
    }
    franchiseSources.forEach((s) => {
      const o = document.createElement("option");
      o.value = s.name; o.textContent = s.display;
      sel.appendChild(o);
    });
    const counts = r.counts || {};
    const cEl = document.getElementById("franchise-counts");
    if (cEl) {
      const countHtml = Object.entries(counts).map(([src, st]) => {
        const ok = st["ok"] || 0, imp = st["imported"] || 0, other = st[""] || 0;
        const parts = [];
        if (ok) parts.push(`<span class="ok">${ok} 蒸馏</span>`);
        if (imp) parts.push(`${imp} 导入`);
        if (other) parts.push(`${other} 旧卡`);
        return `<span class="vc"><b>${esc(src)}</b>${parts.join(" · ") || "—"}</span>`;
      }).join("");
      cEl.innerHTML = countHtml || '<span class="muted">暂无统计数据</span>';
    }
    renderFranchiseLogs(r.logs || []);
  } catch (e) {
    const box = document.getElementById("franchise-status");
    if (box) box.innerHTML = `<p class="error-text">加载失败: ${esc(e.message || e)}</p>`;
  }
}

function renderFranchiseLogs(logs) {
  const el = document.getElementById("franchise-log-list");
  if (!el) return;
  if (!logs.length) { el.innerHTML = '<p class="muted">暂无同步记录</p>'; return; }
  el.innerHTML = logs.map((l) => `
    <div class="log-row">
      <span class="badge">${esc(l.franchise)}</span>
      <span>${esc(l.subject || l.kind || "")}</span>
      <span class="muted">${esc(l.message || "")}</span>
      <span class="muted">${esc(l.created_at || "")}</span>
    </div>`).join("");
}

async function searchFranchiseChars(q) {
  const listEl = document.getElementById("franchise-char-list");
  if (!listEl) return;
  if (!q || q.trim().length < 1) { listEl.innerHTML = ""; return; }
  try {
    const fr = document.getElementById("franchise-select").value || "genshin";
    const r = await api("GET", `/franchise/characters?franchise=${encodeURIComponent(fr)}&q=${encodeURIComponent(q.trim())}`);
    const chars = r.characters || [];
    listEl.innerHTML = chars.slice(0, 12).map((c) => `
      <div class="char-suggest" onclick="pickFranchiseChar('${esc(c.name)}')">
        ${esc(c.name)} <span class="muted">· ${esc(c.region || "")} · ${esc(c.element || "")}</span>
      </div>`).join("") || `<p class="muted">无匹配角色</p>`;
  } catch (e) {
    listEl.innerHTML = `<p class="error-text">${esc(e.message || e)}</p>`;
  }
}

function pickFranchiseChar(name) {
  document.getElementById("franchise-name").value = name;
  document.getElementById("franchise-char-list").innerHTML = "";
}

async function triggerFranchiseSync(dry) {
  const name = document.getElementById("franchise-name").value.trim();
  const fr = document.getElementById("franchise-select").value || "genshin";
  const msg = document.getElementById("franchise-msg");
  if (!name) { msg.textContent = "请先输入角色名"; return; }
  msg.textContent = dry ? `正在为「${name}」生成草稿（约30~60秒），请稍候…` : `正在同步「${name}」（约30~60秒），请稍候…`;
  try {
    const r = await api("POST", "/franchise/sync", { franchise: fr, name, dry });
    msg.textContent = r.message;
    setTimeout(() => loadFranchiseStatus(), 4000);
    setTimeout(() => loadFranchiseStatus(), 60000);
  } catch (e) {
    msg.textContent = "失败: " + (e.message || e);
  }
}

async function runImportLibrary() {
  const msg = document.getElementById("import-msg");
  msg.textContent = "正在处理…";
  try {
    const r = await api("POST", "/franchise/import_library");
    const g = (r.stat.groups || []).map(x => `${x[0]} ${x[2]}人`).join("，");
    msg.textContent = `完成：共 ${r.stat.tagged} 人（${g}）`;
    loadFranchiseStatus();
  } catch (e) {
    msg.textContent = "失败: " + (e.message || e);
  }
}

async function runFranchiseVerify() {
  const el = document.getElementById("franchise-verify-result");
  const fr = document.getElementById("franchise-select").value || "genshin";
  el.className = "muted";
  el.textContent = "正在用米哈游官网数据核验…";
  try {
    const r = await api("GET", `/franchise/verify?franchise=${encodeURIComponent(fr)}`);
    const rep = r.report;
    const notOn = (rep.not_on_official || []).length;
    const html = `
      <div class="verify-stat ok"><span>官网角色总数</span><b>${rep.official_total}</b></div>
      <div class="verify-stat ok"><span>已蒸馏</span><b>${rep.distilled_total}</b></div>
      <div class="verify-stat ${notOn ? "bad" : "ok"}"><span>官网核验通过</span><b>${rep.verified_on_official}${notOn ? `（${notOn} 个异常）` : ""}</b></div>
      <div class="verify-notes">核验时间：${esc(rep.generated_at)}${notOn ? "｜未通过名单：" + rep.not_on_official.join("、") : "｜零二创污染 ✅"}</div>
      <div class="verify-notes">官方有但未蒸馏（缺口）：${(rep.official_gaps || []).length} 个</div>`;
    el.innerHTML = html;
    el.className = "";
  } catch (e) {
    el.className = "error-text";
    el.textContent = "核验失败: " + (e.message || e);
  }
}

/* ── 跑团（匕首心）管理 ─────────────────────── */

function trpgStatusText(status) {
  if (status === "active") return '<span class="badge">进行中</span>';
  if (status === "ended") return '<span class="badge">已结束</span>';
  return `<span class="badge">${esc(status || "")}</span>`;
}

async function loadTrpgConfig() {
  const el = $id("trpg-config-status");
  if (!el) return;
  el.className = "muted";
  el.textContent = "加载配置状态…";
  try {
    const r = await api("GET", "/trpg/config");
    if (!r.ok) { el.className = "error-text"; el.textContent = "获取失败: " + (r.error || "未知错误"); return; }
    const parts = [`模式：${esc(r.mode_text || "")}`];
    if (r.base) parts.push(`接口：${esc(r.base)}`);
    if (r.model) parts.push(`模型：${esc(r.model)}`);
    if (r.temperature !== null && r.temperature !== undefined) parts.push(`温度：${r.temperature}`);
    if (r.fallback_base) parts.push(`降级主接口：${esc(r.fallback_base)} / ${esc(r.fallback_model || "")}`);
    el.className = "";
    el.innerHTML = parts.join(" ｜ ");
  } catch (e) {
    el.className = "error-text";
    el.textContent = "配置状态加载失败: " + (e.message || e);
  }
}

async function testTrpg() {
  const res = $id("trpg-test-result");
  if (!res) return;
  const msg = ($id("trpg-test-msg") && $id("trpg-test-msg").value.trim()) || "我检查了一下四周，想搞清楚这个房间发生过什么。";
  res.className = "trpg-test-result muted";
  res.textContent = "正在调用跑团 API…";
  try {
    const r = await api("POST", "/trpg/test", { message: msg });
    if (!r.ok) {
      res.className = "trpg-test-result error-text";
      res.textContent = `调用失败（${r.latency_ms || "-"}ms）：${r.error || "未知错误"}`;
      return;
    }
    const modeTxt = r.mode === "dedicated" ? "跑团独立接口" : "跟随主 LLM 配置";
    res.className = "trpg-test-result";
    res.innerHTML = `
      <div class="trpg-test-ok">✅ 调用成功（${r.latency_ms || "-"}ms）｜ ${esc(modeTxt)} ｜ 模型：${esc(r.model || "-")} ｜ 接口：${esc(r.base || "-")}</div>
      <div class="trpg-test-reply">${esc(r.reply || "（无回复）")}</div>`;
  } catch (e) {
    res.className = "trpg-test-result error-text";
    res.textContent = "请求失败: " + (e.message || e);
  }
}

async function loadTrpgSessions() {
  const list = $id("trpg-session-list");
  if (!list) return;
  list.innerHTML = '<span class="muted">加载中…</span>';
  try {
    list.className = "trpg-session-list";
    const r = await api("GET", "/trpg/sessions?limit=50");
    const ss = r.sessions || [];
    if (!ss.length) {
      list.innerHTML = '<p class="muted">还没有跑团记录。开一局 /跑团 开房，达成结局后会自动归档到这里。</p>';
      return;
    }
    list.innerHTML = ss.map((s) => {
      const iv = s.session_id || "";
      const area = s.area ? esc(s.area) : "未知区域";
      const time = s.ended_at ? esc((s.ended_at || "").slice(0, 16)) : esc((s.started_at || "").slice(0, 16));
      const summ = s.summary_preview || s.ending || "";
      return `
        <div class="trpg-session-item" onclick="viewTrpgSession('${esc(iv)}')">
          <div class="trpg-session-item-head">
            <b>⚔️ ${area}</b>
            ${trpgStatusText(s.status)}
          </div>
          <div class="trpg-session-item-meta muted">${esc(iv)} ｜ ${s.player_count || 0} 位玩家 ｜ ${time}</div>
          ${summ ? `<div class="trpg-session-item-summ">${esc(summ)}</div>` : ""}
        </div>`;
    }).join("");
  } catch (e) {
    list.innerHTML = `<p class="error-text">加载失败: ${esc(e.message || e)}</p>`;
  }
}

function trpgRoleBadge(role) {
  if (role === "user") return '<span class="trpg-role user">👤 玩家</span>';
  if (role === "assistant") return '<span class="trpg-role kp">🎭 克洛琳德</span>';
  return `<span class="trpg-role">${esc(role || "?")}</span>`;
}

async function viewTrpgSession(session_id) {
  const detail = $id("trpg-session-detail");
  if (!detail) return;
  detail.classList.remove("hidden");
  detail.innerHTML = '<p class="muted">加载详情…</p>';
  try {
    const r = await api("GET", "/trpg/sessions/detail?session_id=" + encodeURIComponent(session_id));
    const s = r.session || {};
    const players = Array.isArray(s.players) ? s.players : [];
    const titles = Array.isArray(s.titles) ? s.titles : [];
    const logs = Array.isArray(s.logs) ? s.logs : [];
    const playersHtml = players.length
      ? players.map((p) => {
          const name = [p.name, p.char_name].filter(Boolean).join("（");
          return `<span class="badge">${esc(name)}${p.cls ? " · " + esc(p.cls) : ""}${p.level ? " Lv" + esc(p.level) : ""}</span>`;
        }).join(" ")
      : '<span class="muted">无</span>';
    const titlesHtml = titles.length
      ? titles.map((t) => `<span class="badge">${esc(t.icon || "🏅")} ${esc(t.name || "")} — ${esc(t.title || "")}</span>`).join(" ")
      : '<span class="muted">未发放</span>';
    const logsHtml = logs.length
      ? logs.map((l) => `
          <div class="trpg-log-row">
            ${trpgRoleBadge(l.role)}
            <div class="trpg-log-content">${esc(l.content || "")}</div>
          </div>`).join("")
      : '<p class="muted">无对话日志</p>';
    const metaBits = [
      `ID：${esc(s.session_id || "")}`,
      `状态：${s.status === "ended" ? "已结束" : "进行中"}`,
      s.started_at ? `开始：${esc(s.started_at)}` : "",
      s.ended_at ? `结束：${esc(s.ended_at)}` : "",
      s.area ? `区域：${esc(s.area)}` : "",
    ].filter(Boolean).join(" ｜ ");
    detail.innerHTML = `
      <div class="trpg-session-detail-head">
        <h3>⚔️ 跑团详情${s.area ? " · " + esc(s.area) : ""}</h3>
        <button class="btn-ghost" onclick="closeTrpgDetail()">✕ 关闭</button>
      </div>
      <p class="muted">${esc(metaBits)}</p>

      <div class="trpg-detail-block">
        <h4>👥 玩家（${players.length}）</h4>
        <div class="trpg-detail-line">${playersHtml}</div>
      </div>

      <div class="trpg-detail-block">
        <h4>🏅 称号（${titles.length}）</h4>
        <div class="trpg-detail-line">${titlesHtml}</div>
      </div>

      <div class="trpg-detail-block">
        <h4>🏁 结局</h4>
        <div class="trpg-detail-text">${s.ending ? esc(s.ending) : '<span class="muted">（未填写）</span>'}</div>
      </div>

      <div class="trpg-detail-block">
        <h4>📝 总结</h4>
        <div class="trpg-detail-text">${s.summary ? esc(s.summary) : '<span class="muted">（未填写）</span>'}</div>
      </div>

      <div class="trpg-detail-block">
        <h4>📋 填表（补录 / 修正结局、总结、称号、玩家）</h4>
        <div class="trpg-edit-form">
          <label>结局</label>
          <textarea id="trpg-edit-ending" rows="3" placeholder="这局冒险怎么结束的…">${esc(s.ending || "")}</textarea>
          <label>总结</label>
          <textarea id="trpg-edit-summary" rows="4" placeholder="整局的总结…">${esc(s.summary || "")}</textarea>
          <label>称号（JSON 数组）</label>
          <textarea id="trpg-edit-titles" rows="5" placeholder='[{"name":"玩家名","title":"称号","icon":"🏅"}]'>${esc(JSON.stringify(titles, null, 2))}</textarea>
          <label>玩家（JSON 数组）</label>
          <textarea id="trpg-edit-players" rows="5" placeholder='[{"name":"玩家名","char_name":"角色名","cls":"职业","level":1}]'>${esc(JSON.stringify(players, null, 2))}</textarea>
          <div class="trpg-edit-actions">
            <button class="btn-primary" onclick="saveTrpgSession('${esc(s.session_id || "")}')">💾 保存填表</button>
            <span id="trpg-edit-msg" class="muted"></span>
          </div>
        </div>
      </div>

      <div class="trpg-detail-block">
        <h4>💬 完整对话日志（${logs.length} 条）</h4>
        <div class="trpg-log-list">${logsHtml}</div>
      </div>`;
  } catch (e) {
    let msg = e.message || String(e);
    try { const j = JSON.parse(msg); if (j.detail) msg = j.detail; } catch (_) {}
    detail.innerHTML = `<p class="error-text">加载失败: ${esc(msg)}</p>
      <button class="btn-ghost" onclick="closeTrpgDetail()">✕ 关闭</button>`;
  }
}

function closeTrpgDetail() {
  const detail = $id("trpg-session-detail");
  if (detail) detail.classList.add("hidden");
}

async function saveTrpgSession(session_id) {
  const msg = $id("trpg-edit-msg");
  if (msg) { msg.className = "muted"; msg.textContent = "保存中…"; }
  try {
    const ending = ($id("trpg-edit-ending") && $id("trpg-edit-ending").value) || "";
    const summary = ($id("trpg-edit-summary") && $id("trpg-edit-summary").value) || "";
    const titles = ($id("trpg-edit-titles") && $id("trpg-edit-titles").value) || "";
    const players = ($id("trpg-edit-players") && $id("trpg-edit-players").value) || "";
    for (const [label, raw] of [["称号", titles], ["玩家", players]]) {
      if (!raw.trim()) continue;
      try { JSON.parse(raw); }
      catch { if (msg) { msg.className = "error-text"; msg.textContent = `${label} JSON 格式错误`; } return; }
    }
    const r = await api("PUT", "/trpg/sessions", {
      session_id, ending, summary, titles, players,
    });
    if (msg) { msg.className = "success-text"; msg.textContent = "✅ 已保存"; }
    loadTrpgSessions();
    viewTrpgSession(session_id);
  } catch (e) {
    if (msg) { msg.className = "error-text"; msg.textContent = "保存失败: " + (e.message || e); }
  }
}
