/* QQ 角色扮演机器人 · 现代化控制台前端（零外部依赖，无跑团） */
const API = "/api";
let TOKEN = localStorage.getItem("bot_admin_token") || "";

let ALL_PERSONAS = [];
let ALL_LIBS = [];
let ALL_VOICE_CHARS = [];
let ALL_CONVS = [];
let ALL_SESSIONS = [];
let CUR_LIB = "";
let CUR_SEARCH = "";
let BATCH_MODE = false;
let SELECTED_IDS = new Set();
let VIS_ITEMS = [];
let VIS_TIMER = null;
let FRANCHISE_TIMER = null;

/* ── 工具函数 ── */
function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function toast(msg, type = "ok") {
  const box = document.getElementById("toast-box");
  if (!box) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; setTimeout(() => el.remove(), 220); }, 3200);
}

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (TOKEN) headers["Authorization"] = `Bearer ${TOKEN}`;
  if (!(opts.body instanceof FormData) && opts.body && typeof opts.body === "object") {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.body);
  }
  const r = await fetch(API + path, { ...opts, headers });
  if (r.status === 401) {
    logout(true);
    throw new Error("未授权或令牌失效");
  }
  const text = await r.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!r.ok) {
    const detail = (data && (data.detail || data.message)) || text || `HTTP ${r.status}`;
    throw new Error(detail);
  }
  return data;
}

function closeModal(id) {
  document.getElementById(id)?.classList.add("hidden");
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  const next = cur === "light" ? "dark" : "light";
  if (next === "light") document.documentElement.setAttribute("data-theme", "light");
  else document.documentElement.removeAttribute("data-theme");
  localStorage.setItem("bot_admin_theme", next);
  const btn = document.getElementById("theme-btn");
  if (btn) btn.textContent = next === "light" ? "🌙 深色" : "☀️ 浅色";
}

function initTheme() {
  const saved = localStorage.getItem("bot_admin_theme");
  if (saved === "light") {
    document.documentElement.setAttribute("data-theme", "light");
    const btn = document.getElementById("theme-btn");
    if (btn) btn.textContent = "🌙 深色";
  }
}

/* ── 登录与导航 ── */
async function tryLogin(token) {
  const errEl = document.getElementById("login-error");
  errEl.textContent = "";
  try {
    const r = await fetch(API + "/auth", {
      method: "POST",
      headers: { "Authorization": `Bearer ${token}` },
    });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      errEl.textContent = d.detail || "令牌无效";
      return false;
    }
    TOKEN = token;
    localStorage.setItem("bot_admin_token", token);
    document.getElementById("login-overlay").classList.add("hidden");
    document.getElementById("app").classList.remove("hidden");
    await bootApp();
    return true;
  } catch (e) {
    errEl.textContent = "连接失败：" + e.message;
    return false;
  }
}

function logout(silent = false) {
  TOKEN = "";
  localStorage.removeItem("bot_admin_token");
  document.getElementById("app").classList.add("hidden");
  document.getElementById("login-overlay").classList.remove("hidden");
  if (!silent) toast("已退出登录");
}

function switchTab(name) {
  document.querySelectorAll(".nav-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === `tab-${name}`));
  if (name === "overview") { loadOverview(); loadSessions(); loadWatchdog(); }
  else if (name === "personas") { loadLibraries(); loadPersonas(); }
  else if (name === "tracker") { loadTrackerUsers(); }
  else if (name === "visuals") { loadVisuals(); }
  else if (name === "models" || name === "features") { loadSettings(); }
  else if (name === "conversations") { loadConversations(); }
  else if (name === "franchise") { loadFranchiseStatus(); }
  else if (name === "logs") { loadLogs(); }
}

async function bootApp() {
  await Promise.allSettled([
    loadOverview(),
    loadWatchdog(),
    loadLibraries(),
    loadPersonas(),
    loadSettings(),
    loadSessions(),
    loadVoiceChars(),
  ]);
}

async function restartBot() {
  if (!confirm("确定要重启 QQ 机器人进程吗？（约 5~10 秒恢复）")) return;
  try {
    const r = await api("/restart", { method: "POST" });
    toast(r.message || "正在重启机器人…");
  } catch (e) {
    toast("重启失败：" + e.message, "err");
  }
}

/* ── 1. 运行总览 ── */
async function loadOverview() {
  try {
    const d = await api("/overview");
    const bot = d.bot || {};
    const sys = d.system || {};
    const st = d.stats || {};
    const cp = d.corpus || {};
    const md = d.active_models || {};

    const dot = document.getElementById("sb-dot");
    const sbTxt = document.getElementById("sb-status");
    if (bot.online) {
      dot.className = "status-dot ok";
      sbTxt.textContent = `${bot.nickname || "在线"} · ${bot.user_id}`;
    } else {
      dot.className = "status-dot bad";
      sbTxt.textContent = "协议端未连上";
    }

    const memCls = (sys.mem_pct || 0) > 85 ? "bad" : (sys.mem_pct || 0) > 70 ? "warn" : "ok";
    const diskCls = (sys.disk_pct || 0) > 85 ? "bad" : (sys.disk_pct || 0) > 70 ? "warn" : "ok";

    document.getElementById("ov-stats").innerHTML = `
      <div class="stat-card">
        <div class="stat-label"><span>QQ 机器人状态</span><span class="badge ${bot.online ? "ok" : "bad"}">${bot.online ? "在线" : "离线"}</span></div>
        <div class="stat-val">${esc(bot.nickname || "—")}</div>
        <div class="stat-sub">QQ: ${esc(bot.user_id || "未知")} · 运行 ${sys.uptime_days ?? 0}天${sys.uptime_hours ?? 0}时</div>
      </div>
      <div class="stat-card">
        <div class="stat-label"><span>服务器内存</span><span class="mono">${sys.mem_pct ?? 0}%</span></div>
        <div class="stat-val">${sys.mem_used_mb ?? 0} / ${sys.mem_total_mb ?? 0} MB</div>
        <div class="meter ${memCls}"><div style="width:${Math.min(100, sys.mem_pct || 0)}%"></div></div>
        <div class="stat-sub">可用 ${sys.mem_avail_mb ?? 0} MB</div>
      </div>
      <div class="stat-card">
        <div class="stat-label"><span>系统磁盘</span><span class="mono">${sys.disk_pct ?? 0}%</span></div>
        <div class="stat-val">${sys.disk_used_gb ?? 0} / ${sys.disk_total_gb ?? 0} GB</div>
        <div class="meter ${diskCls}"><div style="width:${Math.min(100, sys.disk_pct || 0)}%"></div></div>
        <div class="stat-sub">剩余 ${sys.disk_free_gb ?? 0} GB</div>
      </div>
      <div class="stat-card">
        <div class="stat-label"><span>角色与消息库</span><span class="badge accent">${st.libraries ?? 0} 库</span></div>
        <div class="stat-val">${st.personas ?? 0} 人设</div>
        <div class="stat-sub">活跃会话 ${st.sessions ?? 0} · 群消息 ${(st.group_messages ?? 0).toLocaleString()}</div>
      </div>
    `;

    document.getElementById("ov-corpus").innerHTML = `
      <div class="grid-2" style="gap:10px">
        <div class="stat-card" style="padding:12px 14px">
          <div class="stat-label"><span>🌑 灰眸 · 原神语料</span></div>
          <div class="stat-val" style="font-size:19px">${(cp.lore_v2_gi ?? 0).toLocaleString()} 篇</div>
          <div class="stat-sub">gi_corpus: ${(cp.gi_corpus ?? 0).toLocaleString()}</div>
        </div>
        <div class="stat-card" style="padding:12px 14px">
          <div class="stat-label"><span>🚂 德缪歌 · 崩铁语料</span></div>
          <div class="stat-val" style="font-size:19px">${(cp.lore_v2_hsr ?? 0).toLocaleString()} 篇</div>
          <div class="stat-sub">hsr_corpus: ${(cp.hsr_corpus ?? 0).toLocaleString()}</div>
        </div>
        <div class="stat-card" style="padding:12px 14px">
          <div class="stat-label"><span>💠 Fairy · 绝区零语料</span></div>
          <div class="stat-val" style="font-size:19px">${(cp.zzz_corpus ?? 0).toLocaleString()} 篇</div>
          <div class="stat-sub">lore_v2 总切片: ${(cp.lore_v2_chunks ?? 0).toLocaleString()}</div>
        </div>
        <div class="stat-card" style="padding:12px 14px">
          <div class="stat-label"><span>🖼️ 画图视觉立绘库</span></div>
          <div class="stat-val" style="font-size:19px">${st.visuals_ref ?? 0} / ${st.visuals_total ?? 0}</div>
          <div class="stat-sub">权威 Tag 覆盖: ${st.visuals_tag ?? 0} 角色</div>
        </div>
      </div>
    `;

    document.getElementById("ov-models").innerHTML = `
      <div style="display:flex;flex-direction:column;gap:7px;font-size:13px">
        <div><span class="muted">主聊天模型：</span><span class="badge accent mono">${esc(md.llm_model || "未设")}</span> <span class="muted">降级：</span><span class="badge mono">${esc(md.llm_fallback_model || "无")}</span></div>
        <div><span class="muted">考据 Agent：</span><span class="badge accent mono">${esc(md.agent_model || "未设")}</span> <span class="muted">引擎：</span><span class="badge ok">${esc(md.huimou_engine)} / ${esc(md.demiu_engine)} / ${esc(md.fairy_engine)}</span></div>
        <div><span class="muted">双引擎画图：</span><span class="badge ok">${esc(md.draw_engine)}</span> <span class="badge mono">${esc(md.gemini_draw_model)}</span></div>
        <div><span class="muted">视觉识图：</span><span class="badge mono">${esc(md.vision_model || "未设")}</span></div>
      </div>
    `;
  } catch (e) {
    toast("加载总览失败：" + e.message, "err");
  }
}

/* ── 在线模型探测 & 连通性测试 ── */
async function probeModels(target, boxId) {
  const box = document.getElementById(boxId);
  if (!box) return;
  box.classList.remove("hidden");
  box.innerHTML = `<span class="muted">正在查询 ${target === "agent" ? "Agent 站" : "主站"} /models 列表…</span>`;
  try {
    const r = await api(`/models/probe?target=${encodeURIComponent(target)}`);
    const imgChips = (r.image_models || []).length
      ? r.image_models.map(m => `<button class="model-chip img" onclick="copyModelId('${esc(m)}', true)" title="点击复制或快捷填入画图模型">${esc(m)}</button>`).join("")
      : `<span class="muted">暂无图片模型</span>`;
    const txtChips = (r.text_models || []).map(m =>
      `<button class="model-chip" onclick="copyModelId('${esc(m)}', false)" title="点击复制模型 ID">${esc(m)}</button>`
    ).join("");
    box.innerHTML = `
      <div style="margin-bottom:8px"><b>${esc(r.base)}</b> · 共 <b>${r.total}</b> 个模型（图片模型 <b>${(r.image_models || []).length}</b> 个）<span class="muted"> — 点击标签自动复制模型名</span></div>
      <div style="font-size:12.5px;color:var(--success);font-weight:700;margin-top:6px">🎨 图片生成模型：</div>
      <div class="chip-list">${imgChips}</div>
      <div style="font-size:12.5px;color:var(--accent-2);font-weight:700;margin-top:10px">💬 文本 / 对话模型（已折叠流式变体）：</div>
      <div class="chip-list">${txtChips}</div>
    `;
  } catch (e) {
    box.innerHTML = `<span class="error-text">查询失败：${esc(e.message)}</span>`;
  }
}

function copyModelId(id, isImg) {
  if (navigator.clipboard) navigator.clipboard.writeText(id).catch(() => {});
  toast(`已复制模型名：${id}${isImg ? "（可在「画图与功能」填入 Gemini 图片模型）" : ""}`);
}

async function runProbeTest(target, boxId) {
  const box = document.getElementById(boxId);
  if (!box) return;
  box.classList.remove("hidden");
  box.innerHTML = `<span class="muted">正在实测 ${esc(target)} 连通性…</span>`;
  try {
    const r = await api("/probe/test", { method: "POST", body: { target } });
    const cls = r.ok ? "ok" : "bad";
    box.innerHTML = `
      <div><span class="badge ${cls}">${r.ok ? "✅ 通过" : "❌ 失败"}</span>
      <span class="badge mono">${esc(r.model)}</span>
      <span class="badge">HTTP ${r.status}</span>
      <span class="badge">${r.latency_ms} ms</span></div>
      <div style="margin-top:8px;color:var(--muted)">${esc(r.preview || "")}</div>
    `;
  } catch (e) {
    box.innerHTML = `<span class="error-text">测试异常：${esc(e.message)}</span>`;
  }
}

/* ── 活跃会话管理 ── */
async function loadSessions() {
  try {
    const r = await api("/sessions");
    ALL_SESSIONS = r.sessions || [];
    const tbody = document.getElementById("ov-sessions-body");
    const convSel = document.getElementById("conv-session-filter");
    if (convSel) {
      const prev = convSel.value;
      convSel.innerHTML = `<option value="">全部会话（最近 100 条）</option>` +
        ALL_SESSIONS.map(s => `<option value="${esc(s.session_id)}">${esc(s.session_id)} · ${esc(s.persona_name || "未绑定")} (${s.conv_count})</option>`).join("");
      convSel.value = prev;
    }
    if (!tbody) return;
    if (!ALL_SESSIONS.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="muted">暂无活跃会话</td></tr>`;
      return;
    }
    tbody.innerHTML = ALL_SESSIONS.map(s => {
      const isGrp = s.session_id.startsWith("group_");
      return `
        <tr>
          <td class="mono"><span class="badge ${isGrp ? "accent" : "ok"}">${isGrp ? "群" : "私聊"}</span> ${esc(s.session_id.replace(/^(group|private)_/, ""))}</td>
          <td><b>${esc(s.persona_name || "未绑定")}</b> <span class="muted" style="font-size:12px">${esc(s.persona_library || "")}</span></td>
          <td>${s.conv_count ?? 0}</td>
          <td class="muted mono">${esc(s.last_active || "—")}</td>
          <td>
            <div class="inline-row">
              <button class="btn-ghost btn-sm" onclick="quickSwitchSession('${esc(s.session_id)}')">切换角色</button>
              <button class="btn-danger btn-sm" onclick="clearSessionHist('${esc(s.session_id)}')">清历史</button>
            </div>
          </td>
        </tr>
      `;
    }).join("");
  } catch (e) {
    console.warn("loadSessions failed:", e);
  }
}

async function quickSwitchSession(sid) {
  const name = prompt(`为会话 ${sid} 切换角色，请输入角色名（如：芙宁娜、茜特菈莉）：`);
  if (!name || !name.trim()) return;
  const q = name.trim().toLowerCase();
  const hit = ALL_PERSONAS.find(p => p.name.toLowerCase() === q) ||
              ALL_PERSONAS.find(p => p.name.toLowerCase().includes(q));
  if (!hit) {
    toast(`未找到匹配角色「${name}」`, "err");
    return;
  }
  try {
    await api(`/sessions/${encodeURIComponent(sid)}`, {
      method: "PUT",
      body: { persona_id: hit.id, clear_history: true },
    });
    toast(`已将 ${sid} 切换为「${hit.name}」并清空旧上下文`);
    loadSessions();
  } catch (e) {
    toast("切换失败：" + e.message, "err");
  }
}

async function clearSessionHist(sid) {
  if (!confirm(`确定清空会话 ${sid} 的全部对话历史？`)) return;
  try {
    await api(`/conversations/${encodeURIComponent(sid)}`, { method: "DELETE" });
    toast(`已清空 ${sid} 对话历史`);
    loadSessions();
  } catch (e) {
    toast("清空失败：" + e.message, "err");
  }
}

/* ── 2. 角色与角色库管理 ── */
async function loadLibraries() {
  try {
    ALL_LIBS = await api("/libraries");
    renderLibrarySidebar();
    fillLibrarySelects();
  } catch (e) {
    toast("加载角色库失败：" + e.message, "err");
  }
}

function renderLibrarySidebar() {
  const el = document.getElementById("lib-list");
  if (!el) return;
  const total = ALL_LIBS.reduce((acc, l) => acc + (l.count || 0), 0);
  let html = `<div class="lib-item ${CUR_LIB === "" ? "active" : ""}" onclick="selectLib('')"><span>全部角色</span><span class="lib-count">${total}</span></div>`;

  // 按父子库分组
  const parents = new Map();
  const roots = [];
  for (const l of ALL_LIBS) {
    const p = l.parent || "";
    if (p) {
      if (!parents.has(p)) parents.set(p, []);
      parents.get(p).push(l);
    } else {
      roots.push(l);
    }
  }
  const renderedParents = new Set();
  for (const r of roots) {
    const children = parents.get(r.name) || [];
    const sum = (r.count || 0) + children.reduce((a, c) => a + (c.count || 0), 0);
    html += `<div class="lib-item ${CUR_LIB === r.name ? "active" : ""}" onclick="selectLib('${esc(r.name)}')"><span>${esc(r.name)}</span><span class="lib-count">${sum}</span></div>`;
    renderedParents.add(r.name);
    for (const c of children) {
      const short = c.name.startsWith(r.name + "·") ? c.name.slice(r.name.length + 1) : c.name;
      html += `<div class="lib-item child ${CUR_LIB === c.name ? "active" : ""}" onclick="selectLib('${esc(c.name)}')"><span>${esc(short)}</span><span class="lib-count">${c.count || 0}</span></div>`;
    }
  }
  for (const [p, children] of parents.entries()) {
    if (renderedParents.has(p)) continue;
    for (const c of children) {
      html += `<div class="lib-item ${CUR_LIB === c.name ? "active" : ""}" onclick="selectLib('${esc(c.name)}')"><span>${esc(c.name)}</span><span class="lib-count">${c.count || 0}</span></div>`;
    }
  }
  el.innerHTML = html;
}

function fillLibrarySelects() {
  const opts = ALL_LIBS.map(l => `<option value="${esc(l.name)}">${esc(l.name)}</option>`).join("");
  for (const id of ["edit-library", "import-library", "batch-target"]) {
    const sel = document.getElementById(id);
    if (sel) sel.innerHTML = opts || `<option value="未分类">未分类</option>`;
  }
}

function selectLib(name) {
  CUR_LIB = name;
  renderLibrarySidebar();
  renderPersonas();
}

function searchPersonas(q) {
  CUR_SEARCH = (q || "").trim().toLowerCase();
  renderPersonas();
}

async function loadPersonas() {
  try {
    ALL_PERSONAS = await api("/personas");
    renderPersonas();
  } catch (e) {
    toast("加载角色失败：" + e.message, "err");
  }
}

function renderPersonas() {
  const grid = document.getElementById("persona-grid");
  const summary = document.getElementById("library-summary");
  if (!grid) return;

  let list = ALL_PERSONAS;
  if (CUR_LIB) {
    list = list.filter(p => p.library === CUR_LIB || (p.library || "").startsWith(CUR_LIB + "·"));
  }
  if (CUR_SEARCH) {
    list = list.filter(p =>
      (p.name || "").toLowerCase().includes(CUR_SEARCH) ||
      (p.nickname || "").toLowerCase().includes(CUR_SEARCH) ||
      (p.description || "").toLowerCase().includes(CUR_SEARCH)
    );
  }
  summary.textContent = `${CUR_LIB || "全部角色库"} · 共 ${list.length} 个角色`;

  if (!list.length) {
    grid.innerHTML = `<div class="panel muted">没有找到匹配的角色</div>`;
    return;
  }

  grid.innerHTML = list.map(p => {
    const sel = SELECTED_IDS.has(p.id);
    const hasWorld = !!(p.world_setting && p.world_setting.trim());
    return `
      <div class="p-card ${sel ? "selected" : ""}" ${BATCH_MODE ? `onclick="toggleSelectPersona(${p.id})"` : ""}>
        <div class="p-head">
          <div class="p-name">
            ${BATCH_MODE ? `<input type="checkbox" ${sel ? "checked" : ""} onclick="event.stopPropagation();toggleSelectPersona(${p.id})">` : ""}
            <span>${esc(p.name)}</span>
          </div>
          <span class="badge ${p.is_active ? "ok" : "bad"}">${p.is_active ? "启用" : "禁用"}</span>
        </div>
        <div class="p-meta">
          <span class="badge accent">${esc(p.library || "未分类")}</span>
          ${p.nickname ? `<span class="badge">${esc(p.nickname.slice(0, 26))}</span>` : ""}
          <span class="badge">T=${p.temperature ?? 0.8}</span>
        </div>
        <div class="p-desc">${esc(p.description || p.system_prompt || "暂无简介")}</div>
        ${BATCH_MODE ? "" : `
        <div class="p-foot">
          <button class="btn-ghost btn-sm" onclick="openEditModal(${p.id})">✏️ 编辑</button>
          ${hasWorld ? `<button class="btn-ghost btn-sm" onclick="viewWorld(${p.id})">🌍 世界观</button>` : ""}
          <button class="btn-danger btn-sm" style="margin-left:auto" onclick="deletePersona(${p.id},'${esc(p.name)}')">删除</button>
        </div>`}
      </div>
    `;
  }).join("");
}

function toggleBatch() {
  BATCH_MODE = !BATCH_MODE;
  SELECTED_IDS.clear();
  document.getElementById("batch-bar").classList.toggle("hidden", !BATCH_MODE);
  document.getElementById("batch-btn").textContent = BATCH_MODE ? "退出批量" : "批量移库";
  updateBatchUI();
  renderPersonas();
}

function toggleSelectPersona(pid) {
  if (SELECTED_IDS.has(pid)) SELECTED_IDS.delete(pid);
  else SELECTED_IDS.add(pid);
  updateBatchUI();
  renderPersonas();
}

function updateBatchUI() {
  document.getElementById("batch-count").textContent = `已选择 ${SELECTED_IDS.size} 个角色`;
  document.getElementById("batch-move").disabled = SELECTED_IDS.size === 0;
}

async function moveSelected() {
  const lib = document.getElementById("batch-target").value;
  if (!lib || !SELECTED_IDS.size) return;
  let ok = 0;
  for (const pid of SELECTED_IDS) {
    try {
      await api(`/personas/${pid}/library`, { method: "POST", body: { library: lib } });
      ok++;
    } catch {}
  }
  toast(`已将 ${ok} 个角色移至「${lib}」`);
  toggleBatch();
  await Promise.all([loadLibraries(), loadPersonas()]);
}

async function loadVoiceChars() {
  try {
    const r = await api("/voice-chars");
    ALL_VOICE_CHARS = r.chars || [];
    const sel = document.getElementById("edit-voice-character");
    if (sel) {
      sel.innerHTML = `<option value="">自动（按角色名匹配）</option>` +
        ALL_VOICE_CHARS.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    }
  } catch {}
}

async function openEditModal(pid = null) {
  document.getElementById("modal-title").textContent = pid ? "编辑角色" : "新建角色";
  document.getElementById("edit-id").value = pid || "";
  if (pid) {
    try {
      const p = await api(`/personas/${pid}`);
      document.getElementById("edit-name").value = p.name || "";
      document.getElementById("edit-nickname").value = p.nickname || "";
      document.getElementById("edit-avatar").value = p.avatar || "";
      document.getElementById("edit-model").value = p.model || "";
      document.getElementById("edit-description").value = p.description || "";
      document.getElementById("edit-system-prompt").value = p.system_prompt || "";
      document.getElementById("edit-prompt-len").textContent = `${(p.system_prompt || "").length} 字`;
      document.getElementById("edit-world-setting").value = p.world_setting || "";
      document.getElementById("edit-greeting").value = p.greeting || "";
      document.getElementById("edit-library").value = p.library || "未分类";
      document.getElementById("edit-voice-character").value = p.voice_character || "";
      document.getElementById("edit-temperature").value = p.temperature ?? 0.8;
      document.getElementById("edit-temp-val").textContent = p.temperature ?? 0.8;
      document.getElementById("edit-is-active").value = p.is_active ? "1" : "0";
    } catch (e) {
      toast("读取角色详情失败：" + e.message, "err");
      return;
    }
  } else {
    for (const id of ["edit-name", "edit-nickname", "edit-avatar", "edit-model", "edit-description", "edit-system-prompt", "edit-world-setting", "edit-greeting"]) {
      document.getElementById(id).value = "";
    }
    document.getElementById("edit-prompt-len").textContent = "0 字";
    document.getElementById("edit-library").value = CUR_LIB || "未分类";
    document.getElementById("edit-voice-character").value = "";
    document.getElementById("edit-temperature").value = 0.8;
    document.getElementById("edit-temp-val").textContent = "0.8";
    document.getElementById("edit-is-active").value = "1";
  }
  document.getElementById("edit-modal").classList.remove("hidden");
}

async function savePersona() {
  const pid = document.getElementById("edit-id").value;
  const name = document.getElementById("edit-name").value.trim();
  if (!name) { toast("角色名不能为空", "err"); return; }
  const body = {
    name,
    nickname: document.getElementById("edit-nickname").value.trim(),
    avatar: document.getElementById("edit-avatar").value.trim(),
    model: document.getElementById("edit-model").value.trim(),
    description: document.getElementById("edit-description").value.trim(),
    system_prompt: document.getElementById("edit-system-prompt").value,
    world_setting: document.getElementById("edit-world-setting").value,
    greeting: document.getElementById("edit-greeting").value,
    library: document.getElementById("edit-library").value || "未分类",
    voice_character: document.getElementById("edit-voice-character").value || "",
    temperature: parseFloat(document.getElementById("edit-temperature").value) || 0.8,
    is_active: document.getElementById("edit-is-active").value === "1",
  };
  try {
    if (pid) await api(`/personas/${pid}`, { method: "PUT", body });
    else await api("/personas", { method: "POST", body });
    toast(pid ? `已保存「${name}」` : `已创建「${name}」`);
    closeModal("edit-modal");
    await Promise.all([loadLibraries(), loadPersonas()]);
  } catch (e) {
    toast("保存失败：" + e.message, "err");
  }
}

async function deletePersona(pid, name) {
  if (!confirm(`确定删除角色「${name}」？此操作不可恢复。`)) return;
  try {
    await api(`/personas/${pid}`, { method: "DELETE" });
    toast(`已删除「${name}」`);
    await Promise.all([loadLibraries(), loadPersonas()]);
  } catch (e) {
    toast("删除失败：" + e.message, "err");
  }
}

async function viewWorld(pid) {
  try {
    const p = await api(`/personas/${pid}`);
    document.getElementById("world-modal-title").textContent = `${p.name} · 世界观`;
    document.getElementById("world-modal-content").textContent = p.world_setting || "暂无世界观设定";
    document.getElementById("world-modal").classList.remove("hidden");
  } catch (e) {
    toast("读取失败：" + e.message, "err");
  }
}

function openLibraryModal() {
  const list = document.getElementById("library-manage-list");
  list.innerHTML = ALL_LIBS.map(l => `
    <div class="log-row" style="justify-content:space-between">
      <span><b>${esc(l.name)}</b> <span class="badge">${l.count || 0} 人</span></span>
      <span class="inline-row">
        <button class="btn-ghost btn-sm" onclick="renameLibrary('${esc(l.name)}')">改名</button>
        ${l.name !== "未分类" ? `<button class="btn-danger btn-sm" onclick="deleteLibrary('${esc(l.name)}')">删除</button>` : ""}
      </span>
    </div>
  `).join("");
  document.getElementById("library-modal").classList.remove("hidden");
}

async function addLibrary() {
  const inp = document.getElementById("new-library-name");
  const name = inp.value.trim();
  if (!name) return;
  try {
    await api("/libraries", { method: "POST", body: { name } });
    inp.value = "";
    toast(`已创建库「${name}」`);
    await loadLibraries();
    openLibraryModal();
  } catch (e) {
    toast("创建失败：" + e.message, "err");
  }
}

async function renameLibrary(oldName) {
  const newName = prompt(`将库「${oldName}」重命名为：`, oldName);
  if (!newName || !newName.trim() || newName.trim() === oldName) return;
  try {
    await api("/libraries", { method: "PUT", body: { old_name: oldName, new_name: newName.trim() } });
    toast("库已重命名");
    await Promise.all([loadLibraries(), loadPersonas()]);
    openLibraryModal();
  } catch (e) {
    toast("改名失败：" + e.message, "err");
  }
}

async function deleteLibrary(name) {
  if (!confirm(`确定删除库「${name}」？其中角色会自动移入「未分类」。`)) return;
  try {
    await api(`/libraries/${encodeURIComponent(name)}`, { method: "DELETE" });
    toast(`已删除库「${name}」`);
    if (CUR_LIB === name) CUR_LIB = "";
    await Promise.all([loadLibraries(), loadPersonas()]);
    openLibraryModal();
  } catch (e) {
    toast("删除失败：" + e.message, "err");
  }
}

function openImportModal() {
  document.getElementById("import-card-json").value = "";
  document.getElementById("import-card-file").value = "";
  document.getElementById("import-error").classList.add("hidden");
  document.getElementById("import-modal").classList.remove("hidden");
}

async function handleCardFile(input) {
  const f = input.files && input.files[0];
  if (!f) return;
  const errEl = document.getElementById("import-error");
  errEl.classList.add("hidden");
  if (f.name.toLowerCase().endsWith(".png")) {
    const fd = new FormData();
    fd.append("file", f);
    fd.append("library", document.getElementById("import-library").value || "未分类");
    try {
      const p = await api("/personas/import_png", { method: "POST", body: fd });
      toast(`已从 PNG 导入角色「${p.name}」`);
      closeModal("import-modal");
      await Promise.all([loadLibraries(), loadPersonas()]);
    } catch (e) {
      errEl.textContent = e.message;
      errEl.classList.remove("hidden");
    }
  } else {
    const txt = await f.text();
    document.getElementById("import-card-json").value = txt;
  }
}

async function importCard() {
  const raw = document.getElementById("import-card-json").value.trim();
  const errEl = document.getElementById("import-error");
  errEl.classList.add("hidden");
  if (!raw) { errEl.textContent = "请粘贴 JSON 或选择文件"; errEl.classList.remove("hidden"); return; }
  let card;
  try { card = JSON.parse(raw); } catch (e) { errEl.textContent = "JSON 格式错误：" + e.message; errEl.classList.remove("hidden"); return; }
  try {
    const p = await api("/personas/import", {
      method: "POST",
      body: { card, library: document.getElementById("import-library").value || "未分类" },
    });
    toast(`已导入角色「${p.name}」`);
    closeModal("import-modal");
    await Promise.all([loadLibraries(), loadPersonas()]);
  } catch (e) {
    errEl.textContent = e.message;
    errEl.classList.remove("hidden");
  }
}

/* ── 3. 视觉立绘库 ── */
function debouncedLoadVisuals() {
  clearTimeout(VIS_TIMER);
  VIS_TIMER = setTimeout(loadVisuals, 220);
}

async function loadVisuals() {
  const q = document.getElementById("vis-search")?.value.trim() || "";
  const work = document.getElementById("vis-work")?.value || "";
  const miss = document.getElementById("vis-missing-only")?.checked ? 1 : 0;
  try {
    const r = await api(`/visuals?q=${encodeURIComponent(q)}&work=${encodeURIComponent(work)}&only_missing_ref=${miss}&limit=120`);
    VIS_ITEMS = r.items || [];
    const wSel = document.getElementById("vis-work");
    if (wSel && wSel.options.length <= 1 && (r.works || []).length) {
      wSel.innerHTML = `<option value="">全部作品</option>` +
        r.works.map(w => `<option value="${esc(w)}">${esc(w)}</option>`).join("");
      wSel.value = work;
    }
    document.getElementById("vis-summary").textContent = `匹配 ${r.total} 条（显示前 ${VIS_ITEMS.length} 条）`;
    const grid = document.getElementById("vis-grid");
    if (!VIS_ITEMS.length) {
      grid.innerHTML = `<div class="panel muted">无匹配视觉档案</div>`;
      return;
    }
    grid.innerHTML = VIS_ITEMS.map((v, idx) => `
      <div class="vis-card">
        <div class="vis-thumb">
          ${v.ref_url
            ? `<img src="${esc(v.ref_url)}" loading="lazy" referrerpolicy="no-referrer" alt="${esc(v.name)}" onerror="this.outerHTML='<span class=no-img>预览加载受限（出图时由服务端直拉）</span>'">`
            : `<span class="no-img">暂无官方立绘（走 Safebooru 兜底）</span>`}
        </div>
        <div class="vis-body">
          <div class="p-head">
            <b>${esc(v.name)}</b>
            <span class="badge ${v.gender === "female" ? "accent" : v.gender === "male" ? "warn" : ""}">${esc(v.work_cn || "未分类")} · ${esc(v.gender || "?")}</span>
          </div>
          <div class="vis-tag">${esc(v.danbooru_tag || "（无 danbooru tag）")}</div>
          <div class="vis-desc">${esc(v.visual_desc || "暂无文字外貌描述")}</div>
          <div class="p-foot">
            <button class="btn-ghost btn-sm" onclick="openVisualModal(${idx})">✏️ 编辑立绘与 Tag</button>
          </div>
        </div>
      </div>
    `).join("");
  } catch (e) {
    toast("加载视觉库失败：" + e.message, "err");
  }
}

function openVisualModal(idx) {
  const v = VIS_ITEMS[idx];
  if (!v) return;
  document.getElementById("vis-modal-title").textContent = `编辑视觉档案 · ${v.name}`;
  document.getElementById("vis-edit-name").value = v.name;
  document.getElementById("vis-edit-tag").value = v.danbooru_tag || "";
  document.getElementById("vis-edit-gender").value = v.gender || "unknown";
  document.getElementById("vis-edit-url").value = v.ref_url || "";
  document.getElementById("vis-edit-desc").value = v.visual_desc || "";
  document.getElementById("vis-modal").classList.remove("hidden");
}

async function saveVisual() {
  const name = document.getElementById("vis-edit-name").value;
  const body = {
    danbooru_tag: document.getElementById("vis-edit-tag").value.trim(),
    gender: document.getElementById("vis-edit-gender").value,
    ref_url: document.getElementById("vis-edit-url").value.trim(),
    visual_desc: document.getElementById("vis-edit-desc").value.trim(),
  };
  try {
    await api(`/visuals/${encodeURIComponent(name)}`, { method: "PUT", body });
    toast(`已更新「${name}」视觉档案（缓存已刷新）`);
    closeModal("vis-modal");
    loadVisuals();
  } catch (e) {
    toast("保存失败：" + e.message, "err");
  }
}

async function syncVisuals() {
  const btn = document.getElementById("btn-sync-visuals");
  btn.disabled = true;
  btn.textContent = "同步中…";
  try {
    const r = await api("/visuals/sync", { method: "POST" });
    toast("官方视觉立绘库同步完成！");
    console.log(r.output);
    loadVisuals();
    loadOverview();
  } catch (e) {
    toast("同步失败：" + e.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "🔄 同步官方立绘库";
  }
}

/* ── 4 & 5. 统一设置加载与保存（覆盖全部 data-setting 控件） ── */
async function loadSettings() {
  try {
    const s = await api("/settings");
    document.querySelectorAll("[data-setting]").forEach(el => {
      const k = el.dataset.setting;
      const val = s[k];
      if (el.type === "checkbox") {
        el.checked = String(val || "").toLowerCase() === "true";
      } else if (el.type === "password") {
        el.value = "";
        el.placeholder = val === "********" ? "已配置（留空保持原值）" : (el.placeholder || "未配置");
      } else {
        el.value = val !== undefined && val !== null ? String(val) : "";
      }
    });
  } catch (e) {
    toast("读取设置失败：" + e.message, "err");
  }
}

async function saveSettings() {
  const payload = {};
  document.querySelectorAll("[data-setting]").forEach(el => {
    const k = el.dataset.setting;
    if (el.type === "checkbox") {
      payload[k] = el.checked;
    } else if (el.type === "password") {
      const v = el.value.trim();
      if (v) payload[k] = v;
    } else {
      payload[k] = el.value.trim();
    }
  });
  try {
    const r = await api("/settings", { method: "PUT", body: payload });
    toast(`设置已保存（更新 ${r.updated ?? 0} 项，实时生效）`);
    loadSettings();
    loadOverview();
  } catch (e) {
    toast("保存设置失败：" + e.message, "err");
  }
}

/* ── 6. 对话记录 ── */
async function loadConversations() {
  const sid = document.getElementById("conv-session-filter")?.value || "";
  const clearBtn = document.getElementById("btn-clear-conv");
  if (clearBtn) clearBtn.disabled = !sid;
  try {
    const qs = sid ? `?session_id=${encodeURIComponent(sid)}&limit=120` : "?limit=100";
    ALL_CONVS = await api("/conversations" + qs);
    renderConversations();
  } catch (e) {
    toast("加载对话失败：" + e.message, "err");
  }
}

function renderConversations() {
  const q = (document.getElementById("conv-search")?.value || "").trim().toLowerCase();
  const listEl = document.getElementById("conv-list");
  if (!listEl) return;
  let rows = ALL_CONVS || [];
  if (q) {
    rows = rows.filter(r =>
      (r.content || "").toLowerCase().includes(q) ||
      (r.sender_name || "").toLowerCase().includes(q) ||
      (r.session_id || "").toLowerCase().includes(q)
    );
  }
  if (!rows.length) {
    listEl.innerHTML = `<div class="panel muted">暂无对话记录</div>`;
    return;
  }
  listEl.innerHTML = rows.map(r => `
    <div class="conv-item">
      <div class="conv-head">
        <div>
          <span class="badge ${r.role === "assistant" ? "accent" : "ok"}">${r.role === "assistant" ? "🤖 角色" : "👤 用户"}</span>
          <b>${esc(r.sender_name || r.user_id || "")}</b>
          <span class="muted mono">${esc(r.session_id || "")}</span>
        </div>
        <span class="muted mono">${esc(r.created_at || "")}</span>
      </div>
      <div class="conv-body">${esc(r.content || "")}</div>
    </div>
  `).join("");
}

async function clearFilteredConv() {
  const sid = document.getElementById("conv-session-filter")?.value;
  if (!sid) return;
  await clearSessionHist(sid);
  loadConversations();
}

/* ── 7. 数据源中心 ── */
async function loadFranchiseStatus() {
  try {
    const r = await api("/franchise/status");
    const sources = r.sources || [];
    const statusEl = document.getElementById("franchise-status");
    statusEl.innerHTML = sources.map(s => `
      <div class="stat-card">
        <div class="stat-label"><span>${esc(s.display || s.name)}</span><span class="badge ok">${esc(s.canon_version || "就绪")}</span></div>
        <div class="stat-val" style="font-size:17px;margin-top:8px">${esc(s.name)}</div>
        <div class="stat-sub">最近检查：${esc(s.last_check || "从未")}</div>
      </div>
    `).join("");

    const sel = document.getElementById("franchise-select");
    const prev = sel.value;
    sel.innerHTML = sources.map(s => `<option value="${esc(s.name)}">${esc(s.display || s.name)}</option>`).join("");
    if (prev) sel.value = prev;

    const counts = r.counts || [];
    document.getElementById("franchise-counts").innerHTML = counts.length
      ? counts.map(c => `<span class="badge accent">${esc(c.source || "手工")} · ${esc(c.sync_status || "ok")}：<b>${c.n}</b></span>`).join("")
      : `<span class="muted">暂无统计</span>`;

    const logs = r.logs || [];
    document.getElementById("franchise-log-list").innerHTML = logs.length
      ? logs.map(l => `
        <div class="log-row">
          <span class="badge ${l.status === "ok" ? "ok" : l.status === "error" ? "bad" : "warn"}">${esc(l.status)}</span>
          <span class="badge">${esc(l.franchise)}</span>
          <b>${esc(l.target || l.action)}</b>
          <span class="muted">${esc(l.detail || "")}</span>
          <span class="muted mono" style="margin-left:auto">${esc(l.created_at || "")}</span>
        </div>`).join("")
      : `<span class="muted">暂无同步记录</span>`;
  } catch (e) {
    toast("加载数据源失败：" + e.message, "err");
  }
}

function searchFranchiseChars(q) {
  clearTimeout(FRANCHISE_TIMER);
  const box = document.getElementById("franchise-char-list");
  if (!q || !q.trim()) { box.innerHTML = ""; return; }
  FRANCHISE_TIMER = setTimeout(async () => {
    const f = document.getElementById("franchise-select").value || "genshin";
    try {
      const r = await api(`/franchise/characters?franchise=${encodeURIComponent(f)}&q=${encodeURIComponent(q.trim())}`);
      box.innerHTML = (r.characters || []).slice(0, 12).map(c =>
        `<div class="char-suggest" onclick="document.getElementById('franchise-name').value='${esc(c.name)}';document.getElementById('franchise-char-list').innerHTML=''">${esc(c.name)} <span class="muted mono">${esc(c.id || "")}</span></div>`
      ).join("");
    } catch {}
  }, 260);
}

async function triggerFranchiseSync(dry) {
  const f = document.getElementById("franchise-select").value;
  const name = document.getElementById("franchise-name").value.trim();
  if (!name) { toast("请输入角色名", "err"); return; }
  try {
    const r = await api("/franchise/sync", { method: "POST", body: { franchise: f, name, dry } });
    document.getElementById("franchise-msg").textContent = r.message || "已提交同步任务";
    toast(r.message || "同步任务已启动");
    setTimeout(loadFranchiseStatus, 3000);
  } catch (e) {
    toast("同步失败：" + e.message, "err");
  }
}

async function runImportLibrary() {
  try {
    const r = await api("/franchise/import_library", { method: "POST" });
    document.getElementById("import-msg").textContent = JSON.stringify(r.stat || r);
    toast("官方导入卡纳管完成");
    loadFranchiseStatus();
  } catch (e) {
    toast("纳管失败：" + e.message, "err");
  }
}

async function runFranchiseVerify() {
  const f = document.getElementById("franchise-select").value || "genshin";
  const box = document.getElementById("franchise-verify-result");
  box.textContent = "正在调用米哈游官方接口核验中…";
  try {
    const r = await api(`/franchise/verify?franchise=${encodeURIComponent(f)}&refresh=true`);
    const rep = r.report || {};
    box.innerHTML = `<div class="inline-row"><span class="badge ok">已核验：${rep.verified ?? rep.matched ?? 0}</span><span class="badge warn">待补：${rep.missing ?? 0}</span></div>`;
    toast("官网核验完成");
  } catch (e) {
    box.textContent = "核验失败：" + e.message;
  }
}

/* ── 启动绑定 ── */
document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  document.getElementById("login-btn").addEventListener("click", () => {
    const t = document.getElementById("login-token").value.trim();
    if (t) tryLogin(t);
  });
  document.getElementById("login-token").addEventListener("keydown", e => {
    if (e.key === "Enter") document.getElementById("login-btn").click();
  });
  document.getElementById("logout-btn").addEventListener("click", () => logout(false));
  document.querySelectorAll(".nav-btn").forEach(btn => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  if (TOKEN) tryLogin(TOKEN);
});


/* ── 多群人物追踪与好感度管理 ── */
let TR_USERS = [];
let TR_CUR_UID = "";
let TR_TIMER = null;

function debouncedLoadTracker() {
  clearTimeout(TR_TIMER);
  TR_TIMER = setTimeout(loadTrackerUsers, 220);
}

function statusBadgeCls(st) {
  if (st === "活跃中") return "ok";
  if (st === "刚冒过泡" || st === "近期在线") return "accent";
  if (st === "今日潜水") return "warn";
  return "";
}

async function loadTrackerUsers() {
  const q = document.getElementById("tr-search")?.value.trim() || "";
  const minG = document.getElementById("tr-multi-only")?.checked ? 2 : 1;
  try {
    const r = await api(`/tracker/users?q=${encodeURIComponent(q)}&min_groups=${minG}&limit=100`);
    const sm = r.summary || {};
    TR_USERS = r.users || [];
    document.getElementById("tr-stats").innerHTML = `
      <div class="stat-card"><div class="stat-label"><span>已追踪 QQ 总数</span></div><div class="stat-val">${sm.total_users ?? 0}</div></div>
      <div class="stat-card"><div class="stat-label"><span>跨群活跃用户（≥2群）</span></div><div class="stat-val">${sm.multi_group_users ?? 0}</div></div>
      <div class="stat-card"><div class="stat-label"><span>30分钟内在线</span></div><div class="stat-val" style="color:var(--success)">${sm.active_recent ?? 0}</div></div>
      <div class="stat-card"><div class="stat-label"><span>已建立角色好感档案</span></div><div class="stat-val">${sm.favor_records ?? 0}</div></div>
    `;
    const listEl = document.getElementById("tr-user-list");
    if (!TR_USERS.length) {
      listEl.innerHTML = `<div class="muted" style="padding:14px">未找到匹配 QQ 用户</div>`;
      return;
    }
    listEl.innerHTML = TR_USERS.map(u => `
      <div class="tr-user ${TR_CUR_UID === u.user_id ? "active" : ""}" onclick="selectTrackerUser('${esc(u.user_id)}')">
        <div class="tr-user-head">
          <b>${esc(u.nickname || u.user_id)}</b>
          <span class="badge ${statusBadgeCls(u.status)}">${esc(u.status)}</span>
        </div>
        <div class="tr-user-sub">
          <span class="mono">QQ ${esc(u.user_id)}</span>
          <span class="badge accent">${u.group_count} 群</span>
          <span>${u.total_msgs} 条</span>
          ${u.favor_count ? `<span class="badge ok">❤️ ${u.favor_count}</span>` : ""}
        </div>
        <div class="tr-user-msg">${esc(u.last_group_name || "")}: ${esc(u.last_msg || "")}</div>
      </div>
    `).join("");

    if (!TR_CUR_UID && TR_USERS.length) {
      selectTrackerUser(TR_USERS[0].user_id);
    }
  } catch (e) {
    toast("加载多群追踪失败：" + e.message, "err");
  }
}

async function selectTrackerUser(uid) {
  TR_CUR_UID = uid;
  document.querySelectorAll(".tr-user").forEach(el => {
    el.classList.toggle("active", el.getAttribute("onclick")?.includes(`'${uid}'`));
  });
  const box = document.getElementById("tr-detail");
  box.innerHTML = `<div class="muted">正在加载 QQ ${esc(uid)} 的全群足迹与好感档案…</div>`;
  try {
    const d = await api(`/tracker/user/${encodeURIComponent(uid)}`);
    const groups = d.groups || [];
    const favs = d.favorability || [];
    const msgs = d.recent_messages || [];
    const logs = d.favor_logs || [];
    const dispNick = (groups[0] && groups[0].nickname) || uid;
    const totalMsgs = groups.reduce((a, g) => a + (g.msg_count || 0), 0);

    box.innerHTML = `
      <div class="panel-head">
        <h3>🕵️ ${esc(dispNick)} <span class="badge mono">QQ ${esc(uid)}</span> <span class="badge accent">${groups.length} 个会话</span> <span class="badge">${totalMsgs} 条发言</span></h3>
        <button class="btn-primary btn-sm" onclick="openFavModal('${esc(uid)}')">＋ 设定角色好感</button>
      </div>

      <h4 style="margin:6px 0 8px;color:var(--accent-2)">❤️ 角色好感度与关系（跨群共享 QQ 身份，按角色隔离）</h4>
      <div class="grid-2" style="margin-bottom:14px">
        ${favs.length ? favs.map(f => `
          <div class="fav-card">
            <div class="tr-user-head">
              <b>${esc(f.persona_name)}</b>
              <span class="badge ${f.favorability >= 75 ? "ok" : f.favorability <= 20 ? "bad" : "accent"}">${esc(f.relationship_stage)} · ${f.favorability}/100</span>
            </div>
            <div class="meter ${f.favorability >= 75 ? "ok" : f.favorability <= 20 ? "bad" : ""}"><div style="width:${f.favorability}%"></div></div>
            <div style="font-size:12px" class="muted">互动 ${f.interaction_count || 0} 次 · 连续 ${f.streak_days || 0} 天 · 更新 ${esc(f.updated_at || "")}</div>
            ${f.attitude ? `<div style="font-size:12.5px">心里话：${esc(f.attitude)}</div>` : ""}
            ${f.mood_note ? `<div style="font-size:12px" class="muted">近期印象：${esc(f.mood_note)}</div>` : ""}
            <div><button class="btn-ghost btn-sm" onclick="openFavModal('${esc(uid)}', ${f.persona_id}, ${f.favorability}, '${esc(f.attitude || "")}', '${esc(f.mood_note || "")}')">✏️ 调整</button></div>
          </div>
        `).join("") : `<div class="muted">该用户尚未建立角色好感记录（在任意群与角色对话一次即自动生成，也可点右上角手动设定）</div>`}
      </div>

      ${logs.length ? `
        <h4 style="margin:8px 0 6px;color:var(--accent-2)">📈 近期好感变动日志</h4>
        <div style="margin-bottom:14px">
          ${logs.slice(0, 6).map(l => `
            <div class="log-row">
              <span class="badge ${l.delta > 0 ? "ok" : "bad"}">${l.delta > 0 ? "+" : ""}${l.delta}</span>
              <b>${esc(l.persona_name)}</b>
              <span class="mono">${l.before_val} → ${l.after_val}</span>
              <span class="muted">${esc(l.reason)}</span>
              <span class="muted mono" style="margin-left:auto">${esc(l.created_at)}</span>
            </div>
          `).join("")}
        </div>
      ` : ""}

      <h4 style="margin:8px 0 8px;color:var(--accent-2)">🌐 多群足迹明细</h4>
      <div class="table-wrap" style="margin-bottom:14px">
        <table class="tbl">
          <thead><tr><th>群名 / 群号</th><th>群名片</th><th>状态</th><th>发言数</th><th>最后发言</th></tr></thead>
          <tbody>
            ${groups.map(g => `
              <tr>
                <td><b>${esc(g.group_name)}</b><div class="muted mono" style="font-size:11px">${esc(g.group_id)}</div></td>
                <td>${esc(g.nickname || "—")}</td>
                <td><span class="badge ${statusBadgeCls(g.status)}">${esc(g.status)}</span></td>
                <td>${g.msg_count}</td>
                <td><div style="font-size:12.5px">${esc((g.last_msg || "").slice(0, 48))}</div><div class="muted mono" style="font-size:11px">${esc(g.last_active_at || "")}</div></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>

      <h4 style="margin:8px 0 8px;color:var(--accent-2)">🕒 跨群实时发言时间线（最近 25 条）</h4>
      <div style="max-height:320px;overflow-y:auto;display:flex;flex-direction:column;gap:6px">
        ${msgs.map(m => `
          <div style="padding:8px 10px;background:var(--surface-2);border-radius:8px;font-size:13px">
            <div class="tr-user-head" style="margin-bottom:3px">
              <span><span class="badge accent">${esc(m.group_name)}</span> <b>${esc(m.sender_name || "")}</b></span>
              <span class="muted mono" style="font-size:11.5px">${esc(m.created_at)}</span>
            </div>
            <div>${esc(m.content)}</div>
          </div>
        `).join("")}
      </div>
    `;
  } catch (e) {
    box.innerHTML = `<div class="error-text">加载详情失败：${esc(e.message)}</div>`;
  }
}

function openFavModal(uid, pid = null, val = 50, att = "", mood = "") {
  document.getElementById("fav-modal-title").textContent = `调整 QQ ${uid} 的好感度`;
  document.getElementById("fav-edit-uid").value = uid;
  const sel = document.getElementById("fav-edit-pid");
  sel.innerHTML = (ALL_PERSONAS || []).map(p => `<option value="${p.id}">${esc(p.name)}（${esc(p.library || "")}）</option>`).join("");
  if (pid) sel.value = String(pid);
  document.getElementById("fav-edit-val").value = val;
  document.getElementById("fav-edit-val-lbl").textContent = val;
  document.getElementById("fav-edit-att").value = att;
  document.getElementById("fav-edit-mood").value = mood;
  document.getElementById("fav-modal").classList.remove("hidden");
}

async function saveFavorability() {
  const uid = document.getElementById("fav-edit-uid").value;
  const pid = parseInt(document.getElementById("fav-edit-pid").value, 10);
  const val = parseInt(document.getElementById("fav-edit-val").value, 10);
  const att = document.getElementById("fav-edit-att").value.trim();
  const mood = document.getElementById("fav-edit-mood").value.trim();
  if (!uid || !pid) return;
  try {
    await api("/favorability", {
      method: "PUT",
      body: { persona_id: pid, user_id: uid, favorability: val, attitude: att || null, mood_note: mood || null },
    });
    toast(`已更新好感度为 ${val}/100`);
    closeModal("fav-modal");
    selectTrackerUser(uid);
  } catch (e) {
    toast("更新失败：" + e.message, "err");
  }
}


/* ── 实时日志 & 自动健康巡检 ── */
let RAW_LOG_LINES = [];

async function loadLogs() {
  const mod = document.getElementById("log-module")?.value || "all";
  const lines = document.getElementById("log-lines")?.value || "200";
  const el = document.getElementById("log-viewer");
  if (el) el.textContent = "加载日志中…";
  try {
    const r = await api(`/logs?module=${encodeURIComponent(mod)}&lines=${encodeURIComponent(lines)}`);
    RAW_LOG_LINES = r.lines || [];
    renderLogs();
  } catch (e) {
    if (el) el.textContent = "加载失败：" + e.message;
  }
}

function renderLogs() {
  const q = (document.getElementById("log-filter")?.value || "").trim().toLowerCase();
  const el = document.getElementById("log-viewer");
  if (!el) return;
  const shown = q ? RAW_LOG_LINES.filter(l => l.toLowerCase().includes(q)) : RAW_LOG_LINES;
  document.getElementById("log-count").textContent = `显示 ${shown.length} 行`;
  el.textContent = shown.length ? shown.join("\n") : "（该筛选条件下暂无日志）";
  el.scrollTop = el.scrollHeight;
}

async function loadWatchdog() {
  try {
    const r = await api("/watchdog");
    renderWatchdog(r.report);
  } catch {}
}

function renderWatchdog(rep) {
  const box = document.getElementById("ov-watchdog");
  if (!box || !rep) return;
  box.classList.remove("hidden");
  const chips = (rep.checks || []).map(c =>
    `<span class="badge ${c.ok ? "ok" : "bad"}" title="${esc(c.detail)}">${c.ok ? "✅" : "❌"} ${esc(c.name)}：${esc(c.detail)}</span>`
  ).join(" ");
  box.innerHTML = `
    <div class="inline-row" style="justify-content:space-between;margin-bottom:8px">
      <b>${rep.ok ? "🩺 健康巡检正常" : "🚨 健康巡检发现异常"}</b>
      <span class="muted mono">巡检时间：${esc(rep.checked_at || "")}</span>
    </div>
    <div class="inline-row">${chips}</div>
  `;
}

async function runWatchdog() {
  const btn = document.getElementById("btn-watchdog");
  if (btn) { btn.disabled = true; btn.textContent = "巡检中…"; }
  try {
    const r = await api("/watchdog/run", { method: "POST" });
    if (r.report) {
      renderWatchdog(r.report);
      toast(r.report.ok ? "全部健康巡检项通过！" : `发现 ${(r.report.alerts || []).length} 项异常`, r.report.ok ? "ok" : "err");
    }
  } catch (e) {
    toast("巡检失败：" + e.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "🩺 立即健康巡检"; }
  }
}
