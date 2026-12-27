const { invoke } = window.__TAURI__.core;
const { listen } = window.__TAURI__.event;

const DEFAULT_TASK_TYPES = ["Prepare", "Compositing", "Rendering"];
const DEFAULT_STATUSES = ["WIP", "ĐợiCheck", "WFA", "Retake", "Approved", "Done"];
const WALLET_BSC = "0x5517244f04a4b769224f1489cd41d3b70171161d";

const state = {
  session: null,
  kitsu: null,
  projects: [],
  taskTypes: [...DEFAULT_TASK_TYPES],
  taskStatuses: [...DEFAULT_STATUSES],
  persons: [],
  qfSelectedStatuses: new Set(),
  qfSelectedAssignees: new Set(),
  shots: [],
  selectedShotIds: new Set(),
  lastClickedIndex: -1,
  filterCategory: "all",
  filterText: "",
  transferRunning: false,
  transferPaused: false,
  failedJobs: [],
  shotPcts: {},
  saveTimer: null,
  previewTimer: null,
  watchTimer: null,
};

const $ = (id) => document.getElementById(id);

const SFX_16BIT_MAP = {
  done: "assets/sfx_16bit/1_currency_s.mp3",
  clear: "assets/sfx_16bit/9_maps.mp3",
  pause: "assets/sfx_16bit/6_item_t2.mp3",
  stop: "assets/sfx_16bit/5_item_t1.mp3",
  scan: "assets/sfx_16bit/2_currency_a.mp3",
  start: "assets/sfx_16bit/10_stack.mp3",
};
const SFX_8BIT_RECIPES = {
  scan: [[440.0, 0.045], [523.25, 0.045], [659.25, 0.045], [587.33, 0.045], [783.99, 0.06], [1046.5, 0.10]],
  start: [[392.0, 0.05], [523.25, 0.05], [659.25, 0.05], [783.99, 0.06], [659.25, 0.045], [1046.5, 0.13]],
  pause: [[659.25, 0.055], [523.25, 0.08]],
  stop: [[783.99, 0.055], [659.25, 0.055], [587.33, 0.055], [523.25, 0.06], [392.0, 0.13]],
  done: [[523.25, 0.06], [659.25, 0.06], [783.99, 0.06], [1046.5, 0.09], [783.99, 0.06], [1046.5, 0.22]],
  clear: [[659.25, 0.045], [523.25, 0.045], [392.0, 0.05], [261.63, 0.11], [146.83, 0.14]],
  click: [[587.33, 0.04]],
};
let _sfxCtx = null;
const _sfx16Cache = {};

function _getAudioCtx() {
  if (!_sfxCtx) {
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (Ctor) _sfxCtx = new Ctor();
  }
  if (_sfxCtx && _sfxCtx.state === "suspended") {
    _sfxCtx.resume().catch(() => {});
  }
  return _sfxCtx;
}

function _play8BitNotes(notes, vol) {
  const ctx = _getAudioCtx();
  if (!ctx) return;
  let t = ctx.currentTime;
  for (const [freq, dur] of notes) {
    if (freq > 0) {
      const osc = ctx.createOscillator();
      const sub = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "square";
      sub.type = "square";
      osc.frequency.setValueAtTime(freq, t);
      sub.frequency.setValueAtTime(freq * 0.5, t);
      gain.gain.setValueAtTime(vol * 0.22, t);
      gain.gain.exponentialRampToValueAtTime(0.001, t + dur);
      osc.connect(gain);
      sub.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t);
      sub.start(t);
      osc.stop(t + dur + 0.005);
      sub.stop(t + dur + 0.005);
    }
    t += dur;
  }
}

function playSfx(kind = "click", overrideMode = null, overrideVol = null) {
  const mode = overrideMode || state.session?.sound_mode || "8bit";
  if (mode === "off") return;
  const volRaw = overrideVol !== null ? overrideVol : (state.session?.sound_volume ?? 70);
  const vol = Math.max(0, Math.min(1, volRaw / 100));
  if (vol <= 0) return;

  if (mode === "16bit" && SFX_16BIT_MAP[kind]) {
    try {
      let audio = _sfx16Cache[kind];
      if (!audio) {
        audio = new Audio(SFX_16BIT_MAP[kind]);
        _sfx16Cache[kind] = audio;
      }
      audio.volume = vol;
      audio.currentTime = 0;
      const pr = audio.play();
      if (pr && typeof pr.catch === "function") {
        pr.catch(() => _play8BitNotes(SFX_8BIT_RECIPES[kind] || SFX_8BIT_RECIPES.click, vol));
      }
      return;
    } catch (_) {}
  }

  try {
    _play8BitNotes(SFX_8BIT_RECIPES[kind] || SFX_8BIT_RECIPES.click, vol);
  } catch (_) {}
}

function logLine(msg) {
  const el = $("consoleLog");
  const ts = new Date().toTimeString().slice(0, 8);
  const div = document.createElement("div");
  div.textContent = `${ts}  ${msg}`;
  el.appendChild(div);
  el.scrollTop = el.scrollHeight;
}

function applyTheme(theme) {
  if (!theme || !theme.tokens) return;
  const r = document.documentElement.style;
  const map = {
    bg_canvas: "--bg-canvas",
    bg_panel: "--bg-panel",
    bg_card: "--bg-card",
    bg_input: "--bg-input",
    bg_input_focus: "--bg-input-focus",
    bg_button: "--bg-button",
    bg_button_hover: "--bg-button-hover",
    border: "--border",
    border_strong: "--border-strong",
    accent_primary: "--accent-primary",
    accent_fg: "--accent-fg",
    accent_selection: "--accent-selection",
    accent_secondary: "--accent-secondary",
    text_primary: "--text-primary",
    text_secondary: "--text-secondary",
    text_muted: "--text-muted",
    success: "--success",
    warning: "--warning",
    danger: "--danger",
  };
  for (const [k, cssVar] of Object.entries(map)) {
    if (theme.tokens[k]) r.setProperty(cssVar, theme.tokens[k]);
  }
}

function updateKitsuBadges() {
  if (state.kitsu?.authenticated) {
    $("kitsuBadge").textContent = `Kitsu: ${state.kitsu.user_name || "Connected"}`;
    $("kitsuBadge").classList.add("online");
  } else {
    $("kitsuBadge").textContent = "Kitsu: Offline";
    $("kitsuBadge").classList.remove("online");
  }
  const pname = state.session?.kitsu_project_name;
  if (pname) {
    $("kitsuProjectBadge").textContent = pname;
    $("kitsuProjectBadge").classList.remove("hidden");
  } else {
    $("kitsuProjectBadge").classList.add("hidden");
  }
}

function populateSelectOptions(sel, items, preferred) {
  const cur = preferred || sel.value;
  sel.innerHTML = "";
  for (const it of items) {
    const opt = document.createElement("option");
    opt.value = it;
    opt.textContent = it;
    if (cur && cur.toLowerCase() === it.toLowerCase()) opt.selected = true;
    sel.appendChild(opt);
  }
  if (cur && !Array.from(sel.options).some((o) => o.value.toLowerCase() === cur.toLowerCase())) {
    const opt = document.createElement("option");
    opt.value = cur;
    opt.textContent = cur;
    opt.selected = true;
    sel.appendChild(opt);
  }
}

function populateKitsuPublishDropdowns(savedTargets) {
  const tts = state.taskTypes.length ? state.taskTypes : DEFAULT_TASK_TYPES;
  const sts = state.taskStatuses.length ? state.taskStatuses : DEFAULT_STATUSES;
  const defaults = [
    { enabled: false, task: "Prepare", status: "Approved" },
    { enabled: true, task: "Compositing", status: "ĐợiCheck" },
    { enabled: true, task: "Rendering", status: "ĐợiCheck" },
  ];
  [0, 1, 2].forEach((i) => {
    const saved = savedTargets?.[`row${i}`] || defaults[i];
    $(`chkDept${i}`).checked = !!saved.enabled;
    populateSelectOptions($(`selTask${i}`), tts, saved.task);
    populateSelectOptions($(`selStat${i}`), sts, saved.status);
  });
}

function renderMultiPopover(popId, btnId, title, items, selectedSet, searchable = false) {
  const pop = $(popId);
  const btn = $(btnId);
  const updateBtnLabel = () => {
    btn.textContent = selectedSet.size ? `${title}: ${selectedSet.size} ▾` : `${title}: All ▾`;
  };
  updateBtnLabel();

  pop.innerHTML = "";
  if (searchable) {
    const inp = document.createElement("input");
    inp.className = "sunken-input";
    inp.placeholder = "Search...";
    inp.oninput = () => {
      const q = inp.value.trim().toLowerCase();
      pop.querySelectorAll("label[data-val]").forEach((lbl) => {
        lbl.style.display = lbl.textContent.toLowerCase().includes(q) ? "flex" : "none";
      });
    };
    pop.appendChild(inp);
  }

  for (const it of items) {
    const lbl = document.createElement("label");
    lbl.dataset.val = it.value;
    const chk = document.createElement("input");
    chk.type = "checkbox";
    chk.checked = selectedSet.has(it.value);
    chk.onchange = () => {
      if (chk.checked) selectedSet.add(it.value);
      else selectedSet.delete(it.value);
      updateBtnLabel();
      scheduleSessionSave();
    };
    const span = document.createElement("span");
    span.textContent = it.label;
    lbl.appendChild(chk);
    lbl.appendChild(span);
    pop.appendChild(lbl);
  }
}

function populateQuickFetchControls() {
  const qfTask = $("cmbQfTask");
  const cur = qfTask.value || state.session?.quick_fetch_task || "";
  qfTask.innerHTML = `<option value="">Any Task</option>`;
  for (const t of state.taskTypes) {
    const opt = document.createElement("option");
    opt.value = t;
    opt.textContent = t;
    if (cur && cur.toLowerCase() === t.toLowerCase()) opt.selected = true;
    qfTask.appendChild(opt);
  }

  const stItems = (state.taskStatuses.length ? state.taskStatuses : DEFAULT_STATUSES).map((s) => ({ label: s, value: s }));
  renderMultiPopover("popQfStatus", "btnQfStatus", "Status", stItems, state.qfSelectedStatuses, false);

  const asItems = [
    { label: "Assigned to Me", value: "__ME__" },
    { label: "Unassigned", value: "__NONE__" },
    ...state.persons.map((p) => ({ label: p.full_name, value: p.full_name })),
  ];
  renderMultiPopover("popQfAssign", "btnQfAssign", "Assign", asItems, state.qfSelectedAssignees, true);
}

function getScanSettings() {
  const scanTypes = Array.from(document.querySelectorAll(".ext-chk:checked")).map((c) => c.value);
  return {
    copy_from: $("inpCopyFrom").value.trim(),
    paste_to: $("inpPasteTo").value.trim(),
    mirror_enabled: $("chkMirror").checked,
    mirror_to: $("inpMirrorTo").value.trim(),
    consistent_path: $("chkConsistent").checked,
    dailies: $("chkDailies").checked,
    deep_qc: $("chkDeepQc").checked,
    scan_types: scanTypes.length ? scanTypes : ["EXR", "MOV"],
    overwrite: $("chkOverwrite").checked,
    verify: $("chkVerify").checked,
    hash_kind: $("selHashKind").value,
    auto_threads: $("chkAutoThreads").checked,
    threads: parseInt($("inpThreads").value || "8", 10),
    bandwidth_mb_s: state.session?.bandwidth_mb_s || 0,
    skip_system: state.session?.skip_system !== false,
    strict_fsync: !!state.session?.strict_fsync,
  };
}

function getKitsuPublishConfig(forceEnable = false) {
  return {
    enabled: forceEnable ? true : $("chkUpdateKitsu").checked,
    project_id: state.session?.kitsu_project_id || "",
    upload_mp4: $("chkUploadMp4").checked,
    burnin_slate: $("chkBurninSlate").checked,
    smart_dept_match: state.session?.smart_dept_match !== false,
    targets: [0, 1, 2].map((i) => ({
      enabled: $(`chkDept${i}`).checked,
      task_type: $(`selTask${i}`).value,
      status: $(`selStat${i}`).value,
    })),
  };
}

function syncUiToSession() {
  if (!state.session) return;
  const s = getScanSettings();
  const kitsu_targets = {};
  [0, 1, 2].forEach((i) => {
    kitsu_targets[`row${i}`] = {
      enabled: $(`chkDept${i}`).checked,
      task: $(`selTask${i}`).value,
      status: $(`selStat${i}`).value,
    };
  });
  Object.assign(state.session, {
    copy_from: s.copy_from,
    paste_to: s.paste_to,
    mirror_enabled: s.mirror_enabled,
    mirror_to: s.mirror_to,
    consistent_path: s.consistent_path,
    dailies: s.dailies,
    deep_qc: s.deep_qc,
    scan_types: s.scan_types,
    overwrite: s.overwrite,
    verify: s.verify,
    hash_kind: s.hash_kind,
    auto_threads: s.auto_threads,
    threads: s.threads,
    kitsu_targets,
    update_kitsu_on_publish: $("chkUpdateKitsu").checked,
    upload_mp4: $("chkUploadMp4").checked,
    burnin_slate: $("chkBurninSlate").checked,
    quick_fetch_task: $("cmbQfTask").value,
    quick_fetch_statuses: Array.from(state.qfSelectedStatuses),
    quick_fetch_assignees: Array.from(state.qfSelectedAssignees),
    shots: state.shots,
  });

  const prof = (state.session.profiles || []).find((p) => p.id === state.session.active_profile_id);
  if (prof) {
    Object.assign(prof, {
      copy_from: s.copy_from,
      paste_to: s.paste_to,
      mirror_enabled: s.mirror_enabled,
      mirror_to: s.mirror_to,
      consistent_path: s.consistent_path,
      dailies: s.dailies,
      deep_qc: s.deep_qc,
      scan_types: s.scan_types,
      kitsu_targets,
      upload_mp4: $("chkUploadMp4").checked,
      burnin_slate: $("chkBurninSlate").checked,
      overwrite: s.overwrite,
      verify: s.verify,
      hash_kind: s.hash_kind,
      auto_threads: s.auto_threads,
      threads: s.threads,
      kitsu_project_id: state.session.kitsu_project_id || "",
      kitsu_project_name: state.session.kitsu_project_name || "",
      quick_fetch_task: $("cmbQfTask").value,
      quick_fetch_statuses: Array.from(state.qfSelectedStatuses),
      quick_fetch_assignees: Array.from(state.qfSelectedAssignees),
    });
  }
}

async function persistSession() {
  syncUiToSession();
  if (state.session) {
    await invoke("save_session_state", { session: state.session }).catch((e) => logLine(`Save error: ${e}`));
  }
}
function scheduleSessionSave() {
  clearTimeout(state.saveTimer);
  state.saveTimer = setTimeout(persistSession, 350);
}
function schedulePathPreview() {
  clearTimeout(state.previewTimer);
  state.previewTimer = setTimeout(updatePathPreviews, 160);
}

async function updatePathPreviews() {
  const firstSelId = Array.from(state.selectedShotIds)[0];
  const sample =
    state.shots.find((s) => s.id === firstSelId) ||
    state.shots.find((s) => s.scan?.units?.length) ||
    state.shots[0] ||
    null;

  const res = await invoke("compute_path_previews", {
    copyFrom: $("inpCopyFrom").value.trim(),
    pasteTo: $("inpPasteTo").value.trim(),
    consistentPath: $("chkConsistent").checked,
    dailies: $("chkDailies").checked,
    sampleShot: sample,
  }).catch(() => null);

  if (!res) return;
  const cp = $("lblCopyPreview");
  cp.textContent = res.copy_warn ? `⚠ ${res.copy_warn}` : res.copy_preview;
  cp.classList.toggle("warn", !!res.copy_warn);

  const pp = $("lblPastePreview");
  pp.textContent = res.paste_warn ? `⚠ ${res.paste_warn}` : res.paste_preview;
  pp.classList.toggle("warn", !!res.paste_warn);
}

function setupWatchFolderTimer() {
  if (state.watchTimer) {
    clearInterval(state.watchTimer);
    state.watchTimer = null;
  }
  const enabled = !!state.session?.watch_folder;
  const folder = $("inpCopyFrom")?.value?.trim() || "";
  invoke("set_watch_folder", { folder, enabled }).catch(() => {});
}

function populateUiFromSession(sess) {
  state.session = sess;
  if (sess.kitsu_task_types?.length) state.taskTypes = sess.kitsu_task_types;
  if (sess.kitsu_task_statuses?.length) state.taskStatuses = sess.kitsu_task_statuses;
  state.qfSelectedStatuses = new Set(sess.quick_fetch_statuses || []);
  state.qfSelectedAssignees = new Set(sess.quick_fetch_assignees || []);

  const sel = $("profileSelect");
  sel.innerHTML = "";
  for (const p of sess.profiles || []) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.name;
    if (p.id === sess.active_profile_id) opt.selected = true;
    sel.appendChild(opt);
  }
  $("inpCopyFrom").value = sess.copy_from || "";
  $("inpPasteTo").value = sess.paste_to || "";
  $("chkMirror").checked = !!sess.mirror_enabled;
  $("inpMirrorTo").value = sess.mirror_to || "";
  $("chkConsistent").checked = !!sess.consistent_path;
  $("chkDailies").checked = !!sess.dailies;
  $("chkDeepQc").checked = sess.deep_qc !== false;
  const types = new Set((sess.scan_types || ["EXR", "MOV"]).map((t) => t.toUpperCase()));
  document.querySelectorAll(".ext-chk").forEach((c) => (c.checked = types.has(c.value)));
  $("chkUpdateKitsu").checked = !!sess.update_kitsu_on_publish;
  $("chkUploadMp4").checked = !!sess.upload_mp4;
  $("chkBurninSlate").checked = !!sess.burnin_slate;
  $("chkOverwrite").checked = !!sess.overwrite;
  $("chkSkipExisting").checked = !sess.overwrite;
  $("chkVerify").checked = sess.verify !== false;
  $("selHashKind").value = sess.hash_kind || "crc32";
  $("chkAutoThreads").checked = sess.auto_threads !== false;
  $("inpThreads").value = sess.threads || 8;

  populateKitsuPublishDropdowns(sess.kitsu_targets);
  populateQuickFetchControls();
  updateKitsuBadges();
  setupWatchFolderTimer();
  schedulePathPreview();
}

function applyProfileToSession(prof) {
  if (!prof || !state.session) return;
  state.session.active_profile_id = prof.id;
  Object.assign(state.session, {
    copy_from: prof.copy_from || "",
    paste_to: prof.paste_to || "",
    mirror_enabled: !!prof.mirror_enabled,
    mirror_to: prof.mirror_to || "",
    consistent_path: !!prof.consistent_path,
    dailies: !!prof.dailies,
    deep_qc: prof.deep_qc !== false,
    scan_types: prof.scan_types || ["EXR", "MOV"],
    kitsu_targets: prof.kitsu_targets || {},
    upload_mp4: !!prof.upload_mp4,
    burnin_slate: !!prof.burnin_slate,
    overwrite: !!prof.overwrite,
    verify: prof.verify !== false,
    hash_kind: prof.hash_kind || "crc32",
    auto_threads: prof.auto_threads !== false,
    threads: prof.threads || 8,
    bandwidth_mb_s: prof.bandwidth_mb_s ?? state.session.bandwidth_mb_s ?? 0,
    kitsu_project_id: prof.kitsu_project_id || state.session.kitsu_project_id,
    kitsu_project_name: prof.kitsu_project_name || state.session.kitsu_project_name,
    quick_fetch_task: prof.quick_fetch_task || "",
    quick_fetch_statuses: prof.quick_fetch_statuses || [],
    quick_fetch_assignees: prof.quick_fetch_assignees || [],
  });
  populateUiFromSession(state.session);
  refreshFreeSpace();
}

function isVideoOnlyScan(scan) {
  if (!scan?.units?.length) return false;
  return scan.units.every((u) => {
    if (!u.copy_files?.length) return false;
    return u.copy_files.every((f) => /\.(mov|mp4|mxf|avi|mkv)$/i.test(String(f)));
  });
}

function shotCategory(shot) {
  const s = shot.scan;
  if (!s) return "pending";
  if (s.copied && !shot.force_copy) return "done";
  if (s.found === 0) return "missing";
  if (isVideoOnlyScan(s)) return "ready";
  if (shot.frames && shot.frames > 0 && s.found !== shot.frames) return "mismatch";
  if (s.missing && s.missing.length > 0) return "mismatch";
  return "ready";
}

function getFilteredShots() {
  const q = state.filterText.trim().toLowerCase();
  return state.shots.filter((sh) => {
    const cat = shotCategory(sh);
    if (state.filterCategory !== "all" && cat !== state.filterCategory) return false;
    if (q && !sh.name.toLowerCase().includes(q) && !(sh.seq || "").toLowerCase().includes(q)) return false;
    return true;
  });
}

function getSelectedShots() {
  return state.shots.filter((s) => state.selectedShotIds.has(s.id));
}

function syncRowSelection() {
  const tbody = $("shotsBody");
  for (const tr of tbody.children) {
    tr.classList.toggle("selected-row", state.selectedShotIds.has(tr.dataset.shotId));
  }
}

function formatEta(secs) {
  if (!secs || secs <= 0 || !isFinite(secs)) return "";
  const s = Math.round(secs);
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return ` • ~${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")} left`;
}

function renderShots() {
  const tbody = $("shotsBody");
  tbody.innerHTML = "";
  const filtered = getFilteredShots();
  const frag = document.createDocumentFragment();

  $("emptyDropHint").style.display = state.shots.length ? "none" : "flex";

  filtered.forEach((sh, idx) => {
    const tr = document.createElement("tr");
    tr.dataset.shotId = sh.id;
    if (state.selectedShotIds.has(sh.id)) tr.classList.add("selected-row");
    const cat = shotCategory(sh);
    const s = sh.scan;
    const livePct = state.transferRunning ? state.shotPcts[sh.name] : undefined;
    const baseStatus = livePct !== undefined && livePct < 100 && cat !== "done"
      ? `Copying ${Math.round(livePct)}%`
      : s?.duplicate_warning && !sh.force_copy
      ? s.duplicate_warning
      : !s
      ? "Pending"
      : s.copied && !sh.force_copy
      ? "Copied"
      : s.found === 0
      ? "Missing"
      : s.qc_summary
      ? s.qc_summary.slice(0, 22)
      : isVideoOnlyScan(s)
      ? "MOV Ready"
      : `${s.found}/${sh.frames || s.found} Ready`;
    const statusText = sh.force_copy ? `${baseStatus} [FORCE]` : baseStatus;
    const framesText = s ? `${s.found}${sh.frames ? " / " + sh.frames : ""}` : sh.frames ?? "-";
    const kitsuText = sh.kitsu_summary || sh.kitsu_status || "-";
    const verDisplay = s?.version_text || sh.hint_version || "-";

    tr.innerHTML = `
      <td>${idx + 1}</td>
      <td>${sh.seq || "-"}</td>
      <td title="${sh.name}">${sh.name}</td>
      <td>${verDisplay}</td>
      <td>${framesText}</td>
      <td title="${kitsuText}">${kitsuText}</td>
      <td><span class="status-pill st-${cat}">${statusText}</span></td>
    `;

    tr.onclick = (e) => {
      if (e.shiftKey && state.lastClickedIndex >= 0) {
        const lo = Math.min(state.lastClickedIndex, idx);
        const hi = Math.max(state.lastClickedIndex, idx);
        if (!e.ctrlKey && !e.metaKey) state.selectedShotIds.clear();
        for (let i = lo; i <= hi; i++) state.selectedShotIds.add(filtered[i].id);
      } else if (e.ctrlKey || e.metaKey) {
        if (state.selectedShotIds.has(sh.id)) state.selectedShotIds.delete(sh.id);
        else state.selectedShotIds.add(sh.id);
        state.lastClickedIndex = idx;
      } else {
        state.selectedShotIds.clear();
        state.selectedShotIds.add(sh.id);
        state.lastClickedIndex = idx;
      }
      syncRowSelection();
      schedulePathPreview();
    };

    tr.ondblclick = () => handleShotDoubleClick(sh);

    tr.oncontextmenu = (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (!state.selectedShotIds.has(sh.id)) {
        state.selectedShotIds.clear();
        state.selectedShotIds.add(sh.id);
        state.lastClickedIndex = idx;
        syncRowSelection();
      }
      showShotContextMenu(e.clientX, e.clientY);
    };

    frag.appendChild(tr);
  });

  tbody.appendChild(frag);
  const totalFiles = state.shots.reduce((acc, s) => acc + (s.scan?.found || 0), 0);
  $("lblStatusCounts").textContent = `${state.shots.length} shot(s) • ${totalFiles} file(s)`;
}

// ---------- 14-Item Right-Click Context Menu (Matching Screenshot 1) ----------
function hideShotContextMenu() {
  $("shotContextMenu").classList.add("hidden");
}

async function pasteShotsFromClipboard() {
  let txt = "";
  try {
    txt = await navigator.clipboard.readText();
  } catch (_) {}
  if (txt && txt.trim()) {
    const shots = await invoke("import_shots_from_text", { text: txt }).catch(() => []);
    if (shots.length) return mergeShots(shots, false);
  }
  openPasteModal();
}

function showShotContextMenu(x, y) {
  const menu = $("shotContextMenu");
  const selected = getSelectedShots();
  if (!selected.length) return;
  const n = selected.length;
  const first = selected[0];
  const srcPath = first.scan?.units?.[0]?.path || "";
  const dstPath = first.scan?.dest || ($("inpPasteTo").value.trim() ? `${$("inpPasteTo").value.trim()}\\${first.name}` : "");
  const kitsuReady = !!(state.kitsu?.authenticated && state.session?.kitsu_project_id);
  const rvFps = state.session?.rv_fps || 24.0;
  const rvPath = state.session?.openrv_path || "";

  menu.innerHTML = "";
  const addItem = (label, onClick, { bold = false, disabled = false, checked = null, tip = "" } = {}) => {
    const btn = document.createElement("button");
    btn.className = `ctx-item${bold ? " bold" : ""}`;
    btn.disabled = disabled;
    if (tip) {
      btn.dataset.tip = tip;
      btn.title = tip;
    }
    if (checked !== null) {
      const box = document.createElement("span");
      box.className = "ctx-chk-box";
      box.textContent = checked ? "✓" : "";
      btn.appendChild(box);
    }
    const sp = document.createElement("span");
    sp.textContent = label;
    btn.appendChild(sp);
    btn.onclick = async () => {
      hideShotContextMenu();
      hideStudioTooltip();
      await onClick();
    };
    menu.appendChild(btn);
  };
  const addSep = () => {
    const d = document.createElement("div");
    d.className = "ctx-sep";
    menu.appendChild(d);
  };

  addItem(
    "Refresh Status",
    () => {
      selected.forEach((s) => {
        s.scan = null;
        s.force_copy = false;
      });
      renderShots();
      scheduleSessionSave();
      logLine(`Refreshed status for ${n} shot(s).`);
    },
    { disabled: state.transferRunning, tip: "Reset shot status so it can be scanned and copied again" }
  );
  addSep();

  addItem("Paste", pasteShotsFromClipboard, { bold: true, tip: "Paste shots, CSV table, or Nuke Write nodes from clipboard" });
  addItem(
    n > 1 ? `Open in RV (${n})` : "Open in RV",
    async () => {
      const folders = selected.map((s) => s.scan?.units?.[0]?.path).filter(Boolean);
      if (!folders.length) return logLine("Scan shot(s) before opening in OpenRV.");
      await invoke("open_shots_in_rv", { rvPath, folders, fps: rvFps, wipe: false }).catch((e) => logLine(e));
    },
    { bold: true, disabled: !selected.some((s) => s.scan?.units?.[0]?.path), tip: "Open scanned sequence/clip in OpenRV playlist" }
  );

  if (n === 1) {
    addItem(
      "Compare in RV (Wipe Source vs Dest)",
      async () => {
        if (!srcPath || !dstPath) return logLine("Both source and destination folders are needed for RV wipe compare.");
        await invoke("open_shots_in_rv", { rvPath, folders: [srcPath, dstPath], fps: rvFps, wipe: true }).catch((e) => logLine(e));
      },
      { disabled: !srcPath || !dstPath, tip: "Compare Source vs Destination side-by-side with RV Wipe (-wipe)" }
    );
    addItem(
      "QuickLook Preview (Space)",
      () => openQuickLook(first),
      { disabled: !first.scan?.units?.[0]?.copy_files?.[0], tip: "Preview frame 1 of this shot right inside the app" }
    );
  }

  addItem(
    "Move to Top (Priority)",
    () => {
      const ids = new Set(selected.map((s) => s.id));
      state.shots = [...selected, ...state.shots.filter((s) => !ids.has(s.id))];
      renderShots();
      scheduleSessionSave();
      logLine(`Moved ${n} shot(s) to top.`);
    },
    { disabled: state.transferRunning, tip: "Move selected shot(s) to the top of the transfer queue" }
  );
  addSep();

  addItem(
    "Open Source",
    () => invoke("reveal_in_explorer", { target: srcPath }).catch((e) => logLine(e)),
    { disabled: !srcPath, tip: srcPath ? `Open source folder: ${srcPath}` : "Source folder not found in COPY FROM" }
  );
  addItem(
    "Open Destination",
    () => invoke("reveal_in_explorer", { target: dstPath }).catch((e) => logLine(e)),
    { disabled: !dstPath, tip: dstPath ? `Open destination folder: ${dstPath}` : "PASTE TO folder is not set" }
  );
  addItem(
    "Copy path",
    async () => {
      await navigator.clipboard.writeText(srcPath).catch(() => {});
      logLine(`Copied path: ${srcPath}`);
    },
    { disabled: !srcPath, tip: "Copy source folder path to clipboard" }
  );
  addItem(
    "Kitsu Notes & Quick Status...",
    () => openKitsuNotesModal(first.id),
    {
      disabled: !(kitsuReady && first.kitsu_shot_id) || state.transferRunning,
      tip: kitsuReady && first.kitsu_shot_id ? "View Kitsu comments, change status, and reply" : "Connect to Kitsu and Sync Kitsu ID first",
    }
  );
  addItem(
    n > 1 ? `Update Kitsu Now (${n})` : "Update Kitsu Now",
    async () => {
      const payloadShots = selected.map((s) => ({ ...s, selected: true }));
      await invoke("update_kitsu_now", {
        shots: payloadShots,
        settings: getScanSettings(),
        kitsuPublish: getKitsuPublishConfig(true),
        ffmpegPath: state.session?.ffmpeg_path || "",
      }).catch((e) => logLine(`Update Kitsu Now failed: ${e}`));
    },
    {
      disabled: !kitsuReady || state.transferRunning,
      tip: kitsuReady ? "Update Kitsu task status + destination path + preview without re-copying files" : "Connect to Kitsu and select a project first",
    }
  );
  addItem(
    "Force copy",
    () => {
      const next = !first.force_copy;
      selected.forEach((s) => (s.force_copy = next));
      renderShots();
      scheduleSessionSave();
      logLine(`Force copy ${next ? "ON" : "OFF"} for ${n} shot(s).`);
    },
    {
      checked: !!first.force_copy,
      disabled: !(first.scan && first.scan.found > 0) || state.transferRunning,
      tip: "Copy even if the frame count differs; existing destination files are overwritten",
    }
  );
  if (first.scan?.suggested_folders?.length > 1) {
    addItem("Resolve Duplicate Version Paths...", () => {
      const opts = first.scan.suggested_folders
        .map((p, i) => `<label class="chk-row"><input type="radio" name="dupPick" value="${i}" ${i === 0 ? "checked" : ""} /><span>${p}</span></label>`)
        .join("");
      openModal(`Resolve Duplicate Paths — ${first.name}`, `<div class="chk-stack">${opts}</div>`, [
        {
          label: "Keep Selected Path",
          primary: true,
          onClick: () => {
            const chosenIdx = parseInt(document.querySelector('input[name="dupPick"]:checked')?.value || "0", 10);
            const chosenPath = first.scan.suggested_folders[chosenIdx];
            if (chosenPath && first.scan.units?.length) {
              first.scan.units[0].path = chosenPath;
              first.scan.duplicate_warning = "";
              first.scan.version_text = first.scan.version_text.replace(" (dup)", "");
              first.scan.suggested_folders = [];
              renderShots();
              logLine(`Resolved duplicate path for ${first.name}: ${chosenPath}`);
            }
            closeModal();
          },
        },
        { label: "Cancel", onClick: closeModal },
      ]);
    }, { bold: true, tip: "Pick which duplicate version folder to keep for copying" });
  }
  addItem("Check Dest Files", async () => {
    const lines = await invoke("check_shots_dest_files", {
      shots: selected,
      settings: getScanSettings(),
    }).catch((e) => [String(e)]);
    openModal(
      `Check Dest Files (${n} shot(s))`,
      lines.map((l) => `<div>• ${l}</div>`).join(""),
      [{ label: "Close", primary: true, onClick: closeModal }]
    );
  }, { tip: "Run Deep Header QC on the destination files of selected shot(s)" });
  addSep();

  addItem(
    "Remove",
    () => removeSelectedShots(),
    { disabled: state.transferRunning, tip: "Remove selected shot(s) from SHOTS LIST (Del)" }
  );

  menu.classList.remove("hidden");
  const mw = menu.offsetWidth || 260;
  const mh = menu.offsetHeight || 420;
  const left = Math.min(x, window.innerWidth - mw - 8);
  const top = Math.min(y, window.innerHeight - mh - 8);
  menu.style.left = `${Math.max(4, left)}px`;
  menu.style.top = `${Math.max(4, top)}px`;
}

function removeSelectedShots() {
  if (!state.selectedShotIds.size) return logLine("Select shot row(s) first to remove.");
  const cnt = state.selectedShotIds.size;
  state.shots = state.shots.filter((s) => !state.selectedShotIds.has(s.id));
  state.selectedShotIds.clear();
  renderShots();
  scheduleSessionSave();
  schedulePathPreview();
  logLine(`Removed ${cnt} shot(s).`);
}

async function handleShotDoubleClick(sh) {
  const act = state.session?.double_click_action || "openrv";
  const path = sh?.scan?.units?.[0]?.path;
  if (!path) return logLine(`Scan ${sh.name} first.`);
  if (act === "source") {
    await invoke("reveal_in_explorer", { target: path }).catch((e) => logLine(e));
  } else if (act === "quicklook") {
    await openQuickLook(sh);
  } else {
    await invoke("open_shots_in_rv", {
      rvPath: state.session?.openrv_path || "",
      folders: [path],
      fps: state.session?.rv_fps || 24.0,
      wipe: false,
    }).catch((e) => logLine(e));
  }
}

async function openQuickLook(sh) {
  const firstFile = sh?.scan?.units?.[0]?.copy_files?.[0];
  if (!firstFile) return logLine(`No scanned file for QuickLook (${sh?.name}).`);
  openModal(`QuickLook — ${sh.name}`, `<div>Rendering frame preview...</div>`, [{ label: "Close", primary: true, onClick: closeModal }]);
  const uri = await invoke("quicklook_frame", {
    ffmpegPath: state.session?.ffmpeg_path || "",
    filePath: firstFile,
  }).catch((e) => {
    $("modalBody").textContent = String(e);
    return null;
  });
  if (uri) {
    $("modalBody").innerHTML = `<img src="${uri}" style="max-width:100%;border-radius:6px" /><div class="lbl-muted">${firstFile}</div>`;
  }
}

function mergeShots(incoming, replace = false) {
  if (replace) {
    state.shots = incoming.map((s) => ({ ...s, selected: true }));
    state.selectedShotIds.clear();
    renderShots();
    logLine(`Loaded ${incoming.length} shot(s) (replaced list).`);
  } else {
    const existing = new Set(state.shots.map((s) => s.name.toLowerCase()));
    let added = 0;
    for (const s of incoming) {
      if (!existing.has(s.name.toLowerCase())) {
        state.shots.push({ ...s, selected: true });
        existing.add(s.name.toLowerCase());
        added++;
      }
    }
    renderShots();
    logLine(`Added ${added} shot(s) (${incoming.length - added} duplicate skipped).`);
  }
  scheduleSessionSave();
  schedulePathPreview();
  if (state.session?.auto_scan_on_add && $("inpCopyFrom").value.trim()) {
    $("btnScan").click();
  }
}

function openModal(title, bodyHtml, buttons = [], wide = false) {
  $("modalCard").classList.toggle("wide", wide);
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = bodyHtml;
  const foot = $("modalFoot");
  foot.innerHTML = "";
  buttons.forEach((b) => {
    const btn = document.createElement("button");
    btn.textContent = b.label;
    if (b.primary) btn.className = "btn-accent";
    btn.onclick = () => b.onClick?.();
    foot.appendChild(btn);
  });
  $("modalBackdrop").classList.remove("hidden");
}

function closeModal() {
  $("modalBackdrop").classList.add("hidden");
}

function openPasteModal() {
  openModal(
    "Paste Nuke Write Node / CSV / Shot List",
    `<textarea id="txtPasteArea" class="sunken-textarea" placeholder="Paste Nuke Write node text, CSV, or shot names..."></textarea>`,
    [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Import Shots",
        primary: true,
        onClick: async () => {
          const text = $("txtPasteArea").value;
          const shots = await invoke("import_shots_from_text", { text }).catch((e) => { logLine(e); return []; });
          mergeShots(shots, false);
          closeModal();
        },
      },
    ]
  );
}

async function refreshFreeSpace() {
  const p = $("inpPasteTo").value.trim();
  const txt = await invoke("get_free_space", { path: p }).catch(() => "");
  $("lblFreeSpace").textContent = txt || "";
}

async function refreshKitsuProjectMeta(projectId, applyProfileSwitch = true) {
  if (!state.kitsu?.authenticated || !projectId) return null;
  if (applyProfileSwitch) {
    const matchedProf = (state.session?.profiles || []).find((p) => p.kitsu_project_id === projectId);
    if (matchedProf && matchedProf.id !== state.session.active_profile_id) {
      applyProfileToSession(matchedProf);
      logLine(`Auto-switched profile -> ${matchedProf.name}`);
    }
  }
  const meta = await invoke("kitsu_fetch_project_meta", { projectId }).catch(() => null);
  if (!meta) return null;
  if (meta.task_types?.length) {
    state.taskTypes = meta.task_types.map((t) => t.name);
    state.session.kitsu_task_types = state.taskTypes;
  }
  if (meta.task_statuses?.length) {
    state.taskStatuses = meta.task_statuses.map((s) => s.name);
    state.session.kitsu_task_statuses = state.taskStatuses;
  }
  state.persons = meta.persons || [];
  populateKitsuPublishDropdowns(state.session?.kitsu_targets);
  populateQuickFetchControls();
  return meta;
}

function kitsuRecordToShot(r) {
  return {
    id: r.id.slice(0, 8),
    seq: r.sequence_name,
    name: r.name,
    frames: r.nb_frames,
    source: "Kitsu",
    kitsu_status: r.summary,
    kitsu_summary: r.summary,
    kitsu_shot_id: r.id,
    thumbnail_id: r.thumbnail_id || "",
    assignees: r.assignees || [],
    selected: true,
    force_copy: false,
  };
}

// ---------- Kitsu Notes Modal ----------
async function openKitsuNotesModal(localShotId) {
  const sh = state.shots.find((s) => s.id === localShotId);
  if (!sh) return;
  const pid = state.session?.kitsu_project_id;
  if (!state.kitsu?.authenticated || !pid || !sh.kitsu_shot_id) {
    return logLine(`Connect to Kitsu & click 'Sync Kitsu' for ${sh.name} first.`);
  }
  const tts = state.taskTypes.length ? state.taskTypes : DEFAULT_TASK_TYPES;
  const sts = state.taskStatuses.length ? state.taskStatuses : DEFAULT_STATUSES;
  const defTask = $("selTask1").value || tts[0];

  openModal(
    `Kitsu Notes — ${sh.name}`,
    `<div class="kitsu-row-inline">
       <span>Task:</span>
       <select id="knTask" class="sunken-select-sm">${tts.map((t) => `<option value="${t}" ${t === defTask ? "selected" : ""}>${t}</option>`).join("")}</select>
       <span>Status:</span>
       <select id="knStatus" class="sunken-select-sm">${sts.map((s) => `<option value="${s}">${s}</option>`).join("")}</select>
       <button id="knRefresh" class="btn-sm">Refresh</button>
     </div>
     <div id="knComments" class="console-log" style="height:210px">Loading comments...</div>
     <textarea id="knReply" class="sunken-textarea" style="min-height:70px" placeholder="Write a comment / note..."></textarea>`,
    [
      { label: "Close", onClick: closeModal },
      {
        label: "Update Kitsu",
        primary: true,
        onClick: async () => {
          const taskType = $("knTask").value;
          const status = $("knStatus").value;
          const comment = $("knReply").value.trim();
          try {
            await invoke("kitsu_post_shot_note", { projectId: pid, shotId: sh.kitsu_shot_id, taskType, status, comment });
            sh.kitsu_summary = `${taskType.slice(0, 4)}:${status}`;
            sh.kitsu_status = sh.kitsu_summary;
            renderShots();
            scheduleSessionSave();
            $("knReply").value = "";
            await loadComments();
            logLine(`Updated Kitsu (${sh.name}): ${taskType} -> ${status}`);
          } catch (e) {
            logLine(`Kitsu update failed: ${e}`);
          }
        },
      },
    ]
  );

  async function loadComments() {
    const taskType = $("knTask").value;
    try {
      const [curSt, items] = await invoke("kitsu_get_shot_notes", { projectId: pid, shotId: sh.kitsu_shot_id, taskType });
      if (curSt) {
        Array.from($("knStatus").options).forEach((o) => {
          if (o.value.toLowerCase() === curSt.toLowerCase()) o.selected = true;
        });
      }
      if (!items.length) {
        $("knComments").textContent = `Current status: ${curSt || "—"}\n\n(No comments yet)`;
      } else {
        $("knComments").textContent =
          `Current status: ${curSt || "—"}\n` + "-".repeat(48) + "\n" +
          items.map((c) => `[${c.created_at}] ${c.author}${c.status_label ? " -> " + c.status_label : ""}\n  ${c.text}`).join("\n\n");
      }
    } catch (e) {
      $("knComments").textContent = String(e);
    }
  }
  $("knTask").onchange = loadComments;
  $("knRefresh").onclick = loadComments;
  loadComments();
}

// ---------- Batch Kitsu Update Modal ----------
function openBatchKitsuModal(targetShots) {
  const pid = state.session?.kitsu_project_id;
  if (!state.kitsu?.authenticated || !pid) return logLine("Connect to Kitsu & select a project first.");
  const valid = targetShots.filter((s) => s.kitsu_shot_id);
  if (!valid.length) return logLine("No selected shots have a synced Kitsu ID.");
  const tts = state.taskTypes.length ? state.taskTypes : DEFAULT_TASK_TYPES;
  const sts = state.taskStatuses.length ? state.taskStatuses : DEFAULT_STATUSES;
  openModal(
    `Batch Update Kitsu (${valid.length} shot(s))`,
    `<div class="form-grid">
       <span>Task Column:</span><select id="bkTask" class="sunken-select">${tts.map((t) => `<option value="${t}">${t}</option>`).join("")}</select>
       <span>Target Status:</span><select id="bkStat" class="sunken-select">${sts.map((s) => `<option value="${s}">${s}</option>`).join("")}</select>
     </div>
     <textarea id="bkComment" class="sunken-textarea" style="min-height:70px" placeholder="Optional comment posted to every selected shot..."></textarea>`,
    [
      { label: "Cancel", onClick: closeModal },
      {
        label: "Apply Batch Update",
        primary: true,
        onClick: async () => {
          const taskType = $("bkTask").value;
          const status = $("bkStat").value;
          const comment = $("bkComment").value.trim();
          const res = await invoke("kitsu_batch_update", {
            projectId: pid,
            shotIds: valid.map((s) => s.kitsu_shot_id),
            taskType,
            status,
            comment,
          }).catch((e) => { logLine(`Batch update error: ${e}`); return null; });
          if (res) {
            logLine(`Batch updated ${res.ok_count}/${res.total_count} shot(s) (${taskType} -> ${status}).`);
            closeModal();
            $("btnSyncKitsu").click();
          }
        },
      },
    ]
  );
}

// ---------- Full Kitsu Browser Modal ----------
async function openKitsuBrowserModal() {
  let browserShots = [];
  let episodes = [];
  let sequences = [];
  const flt = { prep: new Set(), comp: new Set(), assign: new Set(), other: new Set(), otherCol: "" };

  openModal(
    "Fetch Shots from Kitsu",
    `<fieldset class="panel-card">
       <legend class="panel-title">Kitsu Connection</legend>
       <div class="kitsu-row-inline">
         <span style="width:65px">Server URL</span>
         <input id="kbHost" class="sunken-input" style="flex:1" placeholder="https://kitsu.studio.com" value="${state.kitsu?.api_url || state.session?.kitsu_url || ""}" />
         <label class="chk-row"><input id="kbSsl" type="checkbox" ${state.session?.kitsu_verify_ssl !== false ? "checked" : ""} /><span>Verify SSL</span></label>
       </div>
       <div class="kitsu-row-inline" style="margin-top:6px">
         <label class="chk-row"><input type="radio" name="kbAuthMode" value="pass" checked /><span>Email &amp; Password</span></label>
         <label class="chk-row"><input type="radio" name="kbAuthMode" value="tok" /><span>API Token</span></label>
       </div>
       <div id="kbPassRow" class="kitsu-row-inline" style="margin-top:6px">
         <input id="kbEmail" class="sunken-input" style="flex:1" placeholder="Email" />
         <input id="kbPass" class="sunken-input" style="flex:1" type="password" placeholder="Password" />
         <input id="kbTotp" class="sunken-input" style="width:95px" placeholder="2FA Code" />
       </div>
       <div id="kbTokRow" class="kitsu-row-inline hidden" style="margin-top:6px">
         <input id="kbToken" class="sunken-input" style="flex:1" type="password" placeholder="Paste Kitsu API access token" />
       </div>
       <div class="kitsu-row-inline" style="margin-top:6px">
         <button id="kbConnect" class="btn-sm btn-accent">Connect / Sign In</button>
         <button id="kbLogout" class="btn-sm">Sign Out</button>
         <span id="kbStatus" class="lbl-muted">${state.kitsu?.authenticated ? `Connected as ${state.kitsu.user_name}` : "Not connected"}</span>
       </div>
     </fieldset>
     <fieldset class="panel-card">
       <legend class="panel-title">Project &amp; Shots</legend>
       <div class="kitsu-row-inline">
         <span style="width:55px">Project</span>
         <select id="kbProj" class="sunken-select" style="flex:1"></select>
         <label class="chk-row"><input id="kbClosed" type="checkbox" /><span>Include closed</span></label>
         <button id="kbRefreshProj" class="btn-sm">Refresh</button>
       </div>
       <div class="kitsu-row-inline" style="margin-top:6px">
         <span style="width:55px">Episode</span>
         <select id="kbEp" class="sunken-select-sm" style="flex:1"><option value="">All Episodes</option></select>
         <span>Sequence</span>
         <select id="kbSeq" class="sunken-select-sm" style="flex:1"><option value="">All Sequences</option></select>
         <button id="kbLoadShots" class="btn-sm btn-accent">Fetch Shots</button>
       </div>
       <div class="kitsu-row-inline" style="margin-top:6px">
         <span style="width:55px">Search</span>
         <input id="kbSearch" class="sunken-input" style="flex:1" placeholder="Filter shots by name, sequence, episode or artist..." />
       </div>
       <div class="facet-matrix" style="margin-top:8px">
         <div class="facet-col">
           <div class="facet-head"><span>PREPARE</span><button class="facet-all" data-col="prep">All</button></div>
           <div id="facetPrep" class="facet-list"></div>
         </div>
         <div class="facet-col">
           <div class="facet-head"><span>COMPOSITING</span><button class="facet-all" data-col="comp">All</button></div>
           <div id="facetComp" class="facet-list"></div>
         </div>
         <div class="facet-col">
           <div class="facet-head"><span>ASSIGNATIONS</span><button class="facet-all" data-col="assign">All</button></div>
           <div id="facetAssign" class="facet-list"></div>
         </div>
         <div class="facet-col">
           <div class="facet-head"><span>OTHER COLUMNS</span><button class="facet-all" data-col="other">All</button></div>
           <select id="kbOtherCol" class="sunken-select-sm"><option value="">Any Column</option></select>
           <div id="facetOther" class="facet-list"></div>
         </div>
       </div>
       <div class="kitsu-row-inline" style="margin-top:8px;justify-content:space-between">
         <div class="kitsu-row-inline">
           <span id="kbSummaryLbl" class="lbl-muted">Showing 0 / 0 shots</span>
           <button id="kbClearFlt" class="btn-sm">Clear Filters</button>
           <span>Preset:</span>
           <select id="kbPresetSel" class="sunken-select-sm"><option value="">(Select preset)</option></select>
           <button id="kbPresetSave" class="btn-sm">Save</button>
           <button id="kbPresetDel" class="btn-sm">Del</button>
         </div>
         <label class="chk-row"><input id="kbThumbs" type="checkbox" /><span>Thumbnails</span></label>
       </div>
     </fieldset>
     <div class="kitsu-table-wrap">
       <table class="shots-table">
         <thead>
           <tr>
             <th style="width:28px"><input id="kbSelAll" type="checkbox" checked /></th>
             <th style="width:48px">THUMB</th>
             <th>SHOT</th>
             <th style="width:76px">EPISODE</th>
             <th style="width:76px">SEQUENCE</th>
             <th style="width:58px">FRAMES</th>
             <th style="width:120px">ASSIGNATIONS</th>
             <th style="width:92px">PREPARE</th>
             <th style="width:98px">COMPOSITING</th>
             <th style="width:95px">INFO</th>
           </tr>
         </thead>
         <tbody id="kbBody"></tbody>
       </table>
     </div>
     <div class="kitsu-row-inline" style="justify-content:space-between">
       <div class="kitsu-row-inline">
         <button id="kbBtnAll" class="btn-sm">Select All</button>
         <button id="kbBtnNone" class="btn-sm">Select None</button>
         <button id="kbBtnVis" class="btn-sm">Select Visible</button>
         <span id="kbCountLbl" class="lbl-muted">0 / 0 selected</span>
       </div>
     </div>`,
    [
      { label: "Batch Kitsu...", onClick: () => { const p = getPickedBrowserRecords().map(kitsuRecordToShot); if (p.length) openBatchKitsuModal(p); } },
      { label: "Append to Shot List", onClick: () => { mergeShots(getPickedBrowserRecords().map(kitsuRecordToShot), false); closeModal(); } },
      { label: "Replace Shot List", primary: true, onClick: () => { mergeShots(getPickedBrowserRecords().map(kitsuRecordToShot), true); closeModal(); } },
      { label: "Close", onClick: closeModal },
    ],
    true
  );

  function statusColorClass(st) {
    const low = (st || "").toLowerCase();
    if (low.includes("approv") || low.includes("done")) return "st-green";
    if (low.includes("reject") || low.includes("retake")) return "st-red";
    if (low.includes("wip")) return "st-blue";
    return "st-orange";
  }

  function taskVal(rec, keyPart) {
    for (const [k, v] of Object.entries(rec.tasks || {})) {
      if (k.toLowerCase().includes(keyPart)) return v.status || v.status_short || "";
    }
    return "";
  }

  function refreshPresetsDropdown() {
    const sel = $("kbPresetSel");
    const presets = state.session?.kitsu_filter_presets || {};
    sel.innerHTML = `<option value="">(Select preset)</option>`;
    Object.keys(presets).sort().forEach((k) => {
      const opt = document.createElement("option");
      opt.value = k;
      opt.textContent = k;
      sel.appendChild(opt);
    });
  }

  function rebuildFacetMatrix() {
    const prepMap = new Map();
    const compMap = new Map();
    const asMap = new Map();
    const otherMap = new Map();
    const otherCols = new Set();
    let assignedMe = 0;
    let unassigned = 0;
    const uid = state.kitsu?.user_id || "";

    for (const r of browserShots) {
      const p = taskVal(r, "prep");
      if (p) prepMap.set(p, (prepMap.get(p) || 0) + 1);
      const c = taskVal(r, "comp");
      if (c) compMap.set(c, (compMap.get(c) || 0) + 1);
      if (!(r.assignees || []).length) unassigned++;
      else for (const a of r.assignees) asMap.set(a, (asMap.get(a) || 0) + 1);
      if (uid && (r.assignee_ids || []).includes(uid)) assignedMe++;
      for (const [k, v] of Object.entries(r.tasks || {})) {
        const kl = k.toLowerCase();
        if (kl.includes("prep") || kl.includes("comp")) continue;
        otherCols.add(k);
        if (!flt.otherCol || k === flt.otherCol) {
          const st = v.status || v.status_short || "";
          if (st) otherMap.set(st, (otherMap.get(st) || 0) + 1);
        }
      }
    }

    const colSel = $("kbOtherCol");
    const curCol = flt.otherCol;
    colSel.innerHTML = `<option value="">Any Column</option>` + Array.from(otherCols).sort().map((c) => `<option value="${c}" ${c === curCol ? "selected" : ""}>${c}</option>`).join("");

    const fillList = (elId, map, setRef, extra = []) => {
      const el = $(elId);
      el.innerHTML = "";
      for (const ex of extra) {
        const btn = document.createElement("button");
        btn.className = `facet-chip ${setRef.has(ex.val) ? "active" : ""}`;
        btn.textContent = `${ex.label} (${ex.count})`;
        btn.onclick = () => {
          if (setRef.has(ex.val)) setRef.delete(ex.val);
          else setRef.add(ex.val);
          btn.classList.toggle("active");
          renderBrowserRows();
        };
        el.appendChild(btn);
      }
      for (const [name, cnt] of Array.from(map.entries()).sort((a, b) => a[0].localeCompare(b[0]))) {
        const btn = document.createElement("button");
        btn.className = `facet-chip ${statusColorClass(name)} ${setRef.has(name) ? "active" : ""}`;
        btn.textContent = `${name} (${cnt})`;
        btn.onclick = () => {
          if (setRef.has(name)) setRef.delete(name);
          else setRef.add(name);
          btn.classList.toggle("active");
          renderBrowserRows();
        };
        el.appendChild(btn);
      }
    };

    fillList("facetPrep", prepMap, flt.prep);
    fillList("facetComp", compMap, flt.comp);
    fillList("facetAssign", asMap, flt.assign, [
      { label: "Assigned to Me", val: "__ME__", count: assignedMe },
      { label: "Unassigned", val: "__NONE__", count: unassigned },
    ]);
    fillList("facetOther", otherMap, flt.other);
  }

  function getFilteredBrowserShots() {
    const q = $("kbSearch").value.trim().toLowerCase();
    const uid = state.kitsu?.user_id || "";
    return browserShots.filter((r) => {
      if (q) {
        const hay = `${r.name} ${r.sequence_name} ${r.episode_name} ${(r.assignees || []).join(" ")}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (flt.prep.size && !flt.prep.has(taskVal(r, "prep"))) return false;
      if (flt.comp.size && !flt.comp.has(taskVal(r, "comp"))) return false;
      if (flt.assign.size) {
        let ok = false;
        if (flt.assign.has("__ME__") && uid && (r.assignee_ids || []).includes(uid)) ok = true;
        if (flt.assign.has("__NONE__") && !(r.assignees || []).length) ok = true;
        for (const a of r.assignees || []) if (flt.assign.has(a)) ok = true;
        if (!ok) return false;
      }
      if (flt.other.size) {
        const hasOther = Object.entries(r.tasks || {}).some(([k, v]) => {
          if (k.toLowerCase().includes("prep") || k.toLowerCase().includes("comp")) return false;
          if (flt.otherCol && k !== flt.otherCol) return false;
          return flt.other.has(v.status || v.status_short || "");
        });
        if (!hasOther) return false;
      }
      return true;
    });
  }

  function updateBrowserCount() {
    const total = browserShots.length;
    const checked = document.querySelectorAll(".kb-chk:checked").length;
    $("kbCountLbl").textContent = `${checked} / ${total} selected`;
  }

  function getPickedBrowserRecords() {
    const ids = new Set(Array.from(document.querySelectorAll(".kb-chk:checked")).map((c) => c.dataset.id));
    return browserShots.filter((r) => ids.has(r.id));
  }

  function renderBrowserRows() {
    const filtered = getFilteredBrowserShots();
    $("kbSummaryLbl").textContent = `Showing ${filtered.length} / ${browserShots.length} shots`;
    const showThumbs = $("kbThumbs").checked;
    const tbody = $("kbBody");
    tbody.innerHTML = "";
    for (const r of filtered) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><input type="checkbox" class="kb-chk" data-id="${r.id}" checked /></td>
        <td><img class="thumb-cell" data-tid="${r.thumbnail_id || ""}" alt="" /></td>
        <td>${r.name}</td>
        <td>${r.episode_name || ""}</td>
        <td>${r.sequence_name || ""}</td>
        <td>${r.nb_frames ?? ""}</td>
        <td>${(r.assignees || []).join(", ")}</td>
        <td>${taskVal(r, "prep")}</td>
        <td>${taskVal(r, "comp")}</td>
        <td>${r.summary || ""}</td>
      `;
      tbody.appendChild(tr);
    }
    tbody.querySelectorAll(".kb-chk").forEach((c) => (c.onchange = updateBrowserCount));
    updateBrowserCount();

    if (showThumbs) {
      for (const img of tbody.querySelectorAll("img[data-tid]")) {
        const tid = img.dataset.tid;
        if (!tid) continue;
        invoke("kitsu_get_thumbnail", { previewFileId: tid }).then((uri) => {
          if (uri) img.src = uri;
        }).catch(() => {});
      }
    }
  }

  async function populateProjects() {
    if (!state.kitsu?.authenticated) return;
    state.projects = await invoke("kitsu_list_projects", { openOnly: !$("kbClosed").checked }).catch(() => []);
    const sel = $("kbProj");
    sel.innerHTML = state.projects
      .map((p) => `<option value="${p.id}" ${p.id === state.session?.kitsu_project_id ? "selected" : ""}>${p.name}</option>`)
      .join("");
    if (sel.value) await onProjectChanged();
  }

  async function onProjectChanged() {
    const pid = $("kbProj").value;
    if (!pid) return;
    state.session.kitsu_project_id = pid;
    state.session.kitsu_project_name = $("kbProj").selectedOptions[0]?.textContent || "";
    updateKitsuBadges();
    const meta = await refreshKitsuProjectMeta(pid, true);
    if (meta) {
      episodes = meta.episodes || [];
      sequences = meta.sequences || [];
      $("kbEp").innerHTML = `<option value="">All Episodes</option>` + episodes.map((e) => `<option value="${e.id}">${e.name}</option>`).join("");
      $("kbSeq").innerHTML = `<option value="">All Sequences</option>` + sequences.map((s) => `<option value="${s.id}">${s.name}</option>`).join("");
    }
    scheduleSessionSave();
  }

  async function fetchBrowserShots() {
    const pid = $("kbProj").value;
    if (!pid) return;
    $("kbBody").innerHTML = `<tr><td colspan="10">Fetching shots from Kitsu...</td></tr>`;
    browserShots = await invoke("kitsu_browse_shots", {
      projectId: pid,
      episodeId: $("kbEp").value || null,
      sequenceId: $("kbSeq").value || null,
      includeCanceled: false,
    }).catch((e) => { logLine(`Browse shots error: ${e}`); return []; });
    rebuildFacetMatrix();
    renderBrowserRows();
  }

  document.querySelectorAll("input[name='kbAuthMode']").forEach((rb) => {
    rb.onchange = () => {
      const isTok = rb.value === "tok" && rb.checked;
      $("kbPassRow").classList.toggle("hidden", isTok);
      $("kbTokRow").classList.toggle("hidden", !isTok);
    };
  });

  $("kbConnect").onclick = async () => {
    const host = $("kbHost").value.trim();
    const verifySsl = $("kbSsl").checked;
    const isTok = document.querySelector("input[name='kbAuthMode']:checked")?.value === "tok";
    try {
      state.kitsu = isTok
        ? await invoke("kitsu_connect_token", { host, token: $("kbToken").value, verifySsl })
        : await invoke("kitsu_login_full", {
            host,
            email: $("kbEmail").value.trim(),
            password: $("kbPass").value,
            totp: $("kbTotp").value.trim(),
            verifySsl,
          });
      state.session.kitsu_url = state.kitsu?.api_url || host;
      state.session.kitsu_verify_ssl = verifySsl;
      state.session.kitsu_token = state.kitsu?.token || "";
      state.session.kitsu_refresh_token = state.kitsu?.refresh_token || "";
      state.session.kitsu_user_id = state.kitsu?.user_id || "";
      state.session.kitsu_user_name = state.kitsu?.user_name || "";
      if (!isTok) state.session.kitsu_email = $("kbEmail").value.trim();
      $("kbStatus").textContent = `Connected as ${state.kitsu.user_name}`;
      updateKitsuBadges();
      await persistSession();
      await populateProjects();
    } catch (e) {
      $("kbStatus").textContent = String(e);
    }
  };
  $("kbLogout").onclick = async () => {
    await invoke("kitsu_logout");
    state.kitsu = null;
    if (state.session) {
      state.session.kitsu_token = "";
      state.session.kitsu_refresh_token = "";
      state.session.kitsu_user_id = "";
      state.session.kitsu_user_name = "";
      await persistSession();
    }
    $("kbStatus").textContent = "Not connected";
    updateKitsuBadges();
  };
  $("kbClosed").onchange = populateProjects;
  $("kbRefreshProj").onclick = populateProjects;
  $("kbProj").onchange = onProjectChanged;
  $("kbLoadShots").onclick = fetchBrowserShots;
  $("kbSearch").oninput = renderBrowserRows;
  $("kbThumbs").onchange = renderBrowserRows;
  $("kbOtherCol").onchange = (e) => { flt.otherCol = e.target.value; rebuildFacetMatrix(); renderBrowserRows(); };
  document.querySelectorAll(".facet-all").forEach((b) => { b.onclick = () => { flt[b.dataset.col].clear(); rebuildFacetMatrix(); renderBrowserRows(); }; });
  $("kbClearFlt").onclick = () => { flt.prep.clear(); flt.comp.clear(); flt.assign.clear(); flt.other.clear(); flt.otherCol = ""; $("kbSearch").value = ""; rebuildFacetMatrix(); renderBrowserRows(); };
  $("kbPresetSave").onclick = () => {
    const name = prompt("Preset name:");
    if (!name) return;
    state.session.kitsu_filter_presets = state.session.kitsu_filter_presets || {};
    state.session.kitsu_filter_presets[name] = { prep: Array.from(flt.prep), comp: Array.from(flt.comp), assign: Array.from(flt.assign), other: Array.from(flt.other), otherCol: flt.otherCol };
    refreshPresetsDropdown();
    scheduleSessionSave();
  };
  $("kbPresetDel").onclick = () => { const n = $("kbPresetSel").value; if (!n) return; delete state.session.kitsu_filter_presets[n]; refreshPresetsDropdown(); scheduleSessionSave(); };
  $("kbPresetSel").onchange = () => {
    const p = state.session?.kitsu_filter_presets?.[$("kbPresetSel").value];
    if (!p) return;
    flt.prep = new Set(p.prep || []); flt.comp = new Set(p.comp || []); flt.assign = new Set(p.assign || []); flt.other = new Set(p.other || []); flt.otherCol = p.otherCol || "";
    rebuildFacetMatrix(); renderBrowserRows();
  };
  $("kbSelAll").onchange = (e) => { document.querySelectorAll(".kb-chk").forEach((c) => (c.checked = e.target.checked)); updateBrowserCount(); };
  $("kbBtnAll").onclick = () => { document.querySelectorAll(".kb-chk").forEach((c) => (c.checked = true)); updateBrowserCount(); };
  $("kbBtnNone").onclick = () => { document.querySelectorAll(".kb-chk").forEach((c) => (c.checked = false)); updateBrowserCount(); };
  $("kbBtnVis").onclick = () => { document.querySelectorAll(".kb-chk").forEach((c) => (c.checked = true)); updateBrowserCount(); };

  refreshPresetsDropdown();
  if (state.kitsu?.authenticated) await populateProjects();
}

// ---------- 4-Tab Settings Modal ----------
function openSettingsModal() {
  const s = state.session || {};
  const hgDefaults = window.HyperGlass?.DEFAULTS || {
    frost: 52, tint: 50, refraction: 67, saturation: 62, surface: 50, flatMaximized: false, freezeBehind: false,
  };
  openModal(
    "Settings",
    `<div class="tab-bar">
       <button class="tab-btn active" data-tab="rv">OpenRV &amp; Playback</button>
       <button class="tab-btn" data-tab="copy">Copy Engine &amp; Storage</button>
       <button class="tab-btn" data-tab="auto">Audio, Automation &amp; OCR</button>
       <button class="tab-btn" data-tab="theme">Appearance (#hg)</button>
     </div>
     <div id="tabRv" class="tab-pane">
       <div class="form-grid">
         <span>OpenRV Executable:</span>
         <div class="kitsu-row-inline">
           <input id="setRvExe" class="sunken-input" style="flex:1" value="${s.openrv_path || ""}" placeholder="Path to rv.exe" />
           <button id="setRvDetect" class="btn-sm">Auto-Detect</button>
           <button id="setRvTest" class="btn-sm">Test</button>
         </div>
         <span>Default Playback FPS:</span>
         <input id="setRvFps" class="sunken-input" type="number" step="0.01" value="${s.rv_fps || 24}" />
         <span>Double-Click Shot:</span>
         <select id="setDblClick" class="sunken-select">
           <option value="openrv" ${(s.double_click_action || "openrv") === "openrv" ? "selected" : ""}>Open in OpenRV</option>
           <option value="quicklook" ${s.double_click_action === "quicklook" ? "selected" : ""}>QuickLook Preview (Space)</option>
           <option value="source" ${s.double_click_action === "source" ? "selected" : ""}>Open Source Folder</option>
         </select>
         <span>FFmpeg Executable:</span>
         <input id="setFfmpeg" class="sunken-input" value="${s.ffmpeg_path || ""}" placeholder="ffmpeg (on PATH)" />
       </div>
     </div>
     <div id="tabCopy" class="tab-pane hidden">
       <label class="chk-row"><input id="setMirrorEn" type="checkbox" ${$("chkMirror").checked ? "checked" : ""} /><span>Enable Multi-Destination Mirror (read once, write twice)</span></label>
       <div class="form-grid">
         <span>Mirror Folder:</span>
         <input id="setMirrorTo" class="sunken-input" value="${$("inpMirrorTo").value}" placeholder="Second destination folder..." />
         <span>Bandwidth Limit:</span>
         <select id="setBw" class="sunken-select">
           <option value="0" ${(s.bandwidth_mb_s || 0) == 0 ? "selected" : ""}>Unlimited</option>
           <option value="50" ${s.bandwidth_mb_s == 50 ? "selected" : ""}>50 MB/s (Background)</option>
           <option value="100" ${s.bandwidth_mb_s == 100 ? "selected" : ""}>100 MB/s (1GbE Safe)</option>
           <option value="250" ${s.bandwidth_mb_s == 250 ? "selected" : ""}>250 MB/s</option>
           <option value="500" ${s.bandwidth_mb_s == 500 ? "selected" : ""}>500 MB/s</option>
         </select>
       </div>
       <label class="chk-row"><input id="setSkipSys" type="checkbox" ${s.skip_system !== false ? "checked" : ""} /><span>Skip OS metadata files (.DS_Store, Thumbs.db, ._*)</span></label>
       <label class="chk-row"><input id="setStrictFsync" type="checkbox" ${s.strict_fsync ? "checked" : ""} /><span>Strict fsync per file (slower, maximum power-loss safety)</span></label>
     </div>
     <div id="tabAuto" class="tab-pane hidden">
       <div class="form-grid">
         <span>Sound Mode:</span>
         <select id="setSoundMode" class="sunken-select">
           <option value="8bit" ${(s.sound_mode || "8bit") === "8bit" ? "selected" : ""}>8-Bit Retro SFX</option>
           <option value="16bit" ${s.sound_mode === "16bit" ? "selected" : ""}>16-Bit Retro SFX</option>
           <option value="off" ${s.sound_mode === "off" ? "selected" : ""}>Muted (Off)</option>
         </select>
         <span>Volume:</span>
         <div class="kitsu-row-inline">
           <input id="setVol" type="range" min="0" max="100" value="${s.sound_volume ?? 70}" style="flex:1" />
           <span id="setVolLbl" style="width:36px">${s.sound_volume ?? 70}%</span>
           <button id="setTestSfx" class="btn-sm">Test</button>
         </div>
       </div>
       <label class="chk-row"><input id="setWatch" type="checkbox" ${s.watch_folder ? "checked" : ""} /><span>Watch COPY FROM every 5s and auto-rescan</span></label>
       <label class="chk-row"><input id="setAutoIpc" type="checkbox" ${s.auto_publish_ipc ? "checked" : ""} /><span>Auto-Scan &amp; Copy when shots arrive from RENDER+ IPC</span></label>
       <label class="chk-row"><input id="setAutoScanAdd" type="checkbox" ${s.auto_scan_on_add ? "checked" : ""} /><span>Auto-Scan when adding, pasting, or dropping shots</span></label>
       <label class="chk-row"><input id="setQuickStart" type="checkbox" ${s.quick_start ? "checked" : ""} /><span>Quick Start (skip confirmation popup when START is clicked)</span></label>
       <label class="chk-row"><input id="setSmartDept" type="checkbox" ${s.smart_dept_match !== false ? "checked" : ""} /><span>Smart Dept Match (prep → Prepare, comp → Compositing)</span></label>
       <div class="form-grid">
         <span>Gemini OCR Key:</span>
         <input id="setGeminiKey" class="sunken-input" type="password" value="${s.gemini_api_key || ""}" placeholder="Optional Gemini API key for screenshot OCR" />
       </div>
     </div>
     <div id="tabTheme" class="tab-pane hidden">
       <div class="form-grid">
         <span>UI Theme:</span>
         <select id="setUiTheme" class="sunken-select">
           <option value="default" ${(s.ui_theme || "default") === "default" ? "selected" : ""}>Studio Dark (Default)</option>
           <option value="hyperglass" ${s.ui_theme === "hyperglass" ? "selected" : ""}>HyperGlass (#hg)</option>
         </select>
         <span>Frost (Blur):</span>
         <div class="kitsu-row-inline">
           <input id="setHgFrost" type="range" min="0" max="100" value="${s.hg_frost ?? hgDefaults.frost}" style="flex:1" />
           <span id="lblHgFrost" style="width:32px">${s.hg_frost ?? hgDefaults.frost}</span>
         </div>
         <span>Tint (Dim/Veil):</span>
         <div class="kitsu-row-inline">
           <input id="setHgTint" type="range" min="0" max="100" value="${s.hg_tint ?? hgDefaults.tint}" style="flex:1" />
           <span id="lblHgTint" style="width:32px">${s.hg_tint ?? hgDefaults.tint}</span>
         </div>
         <span>Refraction:</span>
         <div class="kitsu-row-inline">
           <input id="setHgRefract" type="range" min="0" max="100" value="${s.hg_refraction ?? hgDefaults.refraction}" style="flex:1" />
           <span id="lblHgRefract" style="width:32px">${s.hg_refraction ?? hgDefaults.refraction}</span>
         </div>
         <span>Saturation:</span>
         <div class="kitsu-row-inline">
           <input id="setHgSat" type="range" min="0" max="100" value="${s.hg_saturation ?? hgDefaults.saturation}" style="flex:1" />
           <span id="lblHgSat" style="width:32px">${s.hg_saturation ?? hgDefaults.saturation}</span>
         </div>
         <span>Surface Wash:</span>
         <div class="kitsu-row-inline">
           <input id="setHgSurface" type="range" min="0" max="100" value="${s.hg_surface ?? hgDefaults.surface}" style="flex:1" />
           <span id="lblHgSurface" style="width:32px">${s.hg_surface ?? hgDefaults.surface}</span>
         </div>
       </div>
       <label class="chk-row"><input id="setHgFlat" type="checkbox" ${s.hg_flat_maximized ? "checked" : ""} /><span>Flat when Maximized (disable bezel edge refraction)</span></label>
       <label class="chk-row"><input id="setHgFreeze" type="checkbox" ${s.hg_freeze_behind ? "checked" : ""} /><span>Freeze Behind (pause WebGL2 redraw when unfocused)</span></label>
       <div style="margin-top:8px"><button id="btnHgReset" class="btn-sm">Reset #hg Defaults [52, 50, 67, 62, 50]</button></div>
     </div>`,
    [
      {
        label: "OK",
        primary: true,
        onClick: async () => {
          state.session.openrv_path = $("setRvExe").value.trim();
          state.session.rv_fps = parseFloat($("setRvFps").value || "24") || 24;
          state.session.double_click_action = $("setDblClick").value;
          state.session.ffmpeg_path = $("setFfmpeg").value.trim();
          $("chkMirror").checked = $("setMirrorEn").checked;
          $("inpMirrorTo").value = $("setMirrorTo").value.trim();
          state.session.bandwidth_mb_s = parseFloat($("setBw").value || "0") || 0;
          state.session.skip_system = $("setSkipSys").checked;
          state.session.strict_fsync = $("setStrictFsync").checked;
          state.session.sound_mode = $("setSoundMode").value;
          state.session.sound_volume = parseInt($("setVol").value || "70", 10);
          state.session.watch_folder = $("setWatch").checked;
          state.session.auto_publish_ipc = $("setAutoIpc").checked;
          state.session.auto_scan_on_add = $("setAutoScanAdd").checked;
          state.session.quick_start = $("setQuickStart").checked;
          state.session.smart_dept_match = $("setSmartDept").checked;
          state.session.gemini_api_key = $("setGeminiKey").value.trim();
          state.session.ui_theme = $("setUiTheme").value;
          state.session.hg_frost = parseInt($("setHgFrost").value, 10);
          state.session.hg_tint = parseInt($("setHgTint").value, 10);
          state.session.hg_refraction = parseInt($("setHgRefract").value, 10);
          state.session.hg_saturation = parseInt($("setHgSat").value, 10);
          state.session.hg_surface = parseInt($("setHgSurface").value, 10);
          state.session.hg_flat_maximized = $("setHgFlat").checked;
          state.session.hg_freeze_behind = $("setHgFreeze").checked;
          window.HyperGlass?.apply(state.session.ui_theme, window.HyperGlass.readParamsFromSession(state.session));
          setupWatchFolderTimer();
          await persistSession();
          closeModal();
        },
      },
      {
        label: "Cancel",
        onClick: () => {
          window.HyperGlass?.apply(state.session?.ui_theme || "default", window.HyperGlass.readParamsFromSession(state.session));
          closeModal();
        },
      },
    ]
  );

  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      $("tabRv").classList.toggle("hidden", b.dataset.tab !== "rv");
      $("tabCopy").classList.toggle("hidden", b.dataset.tab !== "copy");
      $("tabAuto").classList.toggle("hidden", b.dataset.tab !== "auto");
      $("tabTheme").classList.toggle("hidden", b.dataset.tab !== "theme");
    };
  });
  const previewHg = () => {
    const p = {
      frost: parseInt($("setHgFrost").value, 10),
      tint: parseInt($("setHgTint").value, 10),
      refraction: parseInt($("setHgRefract").value, 10),
      saturation: parseInt($("setHgSat").value, 10),
      surface: parseInt($("setHgSurface").value, 10),
      flatMaximized: $("setHgFlat").checked,
      freezeBehind: $("setHgFreeze").checked,
    };
    $("lblHgFrost").textContent = p.frost;
    $("lblHgTint").textContent = p.tint;
    $("lblHgRefract").textContent = p.refraction;
    $("lblHgSat").textContent = p.saturation;
    $("lblHgSurface").textContent = p.surface;
    window.HyperGlass?.apply($("setUiTheme").value, p);
  };
  ["setUiTheme", "setHgFrost", "setHgTint", "setHgRefract", "setHgSat", "setHgSurface", "setHgFlat", "setHgFreeze"].forEach((id) => {
    $(id).oninput = previewHg;
    $(id).onchange = previewHg;
  });
  $("btnHgReset").onclick = () => {
    $("setHgFrost").value = hgDefaults.frost;
    $("setHgTint").value = hgDefaults.tint;
    $("setHgRefract").value = hgDefaults.refraction;
    $("setHgSat").value = hgDefaults.saturation;
    $("setHgSurface").value = hgDefaults.surface;
    $("setHgFlat").checked = false;
    $("setHgFreeze").checked = false;
    previewHg();
  };
  $("setVol").oninput = () => ($("setVolLbl").textContent = `${$("setVol").value}%`);
  $("setTestSfx").onclick = () => playSfx("done", $("setSoundMode").value, parseInt($("setVol").value || "70", 10));
  $("setRvDetect").onclick = async () => {
    const found = await invoke("detect_openrv_paths").catch(() => []);
    if (found.length) $("setRvExe").value = found[0];
    else logLine("No OpenRV executable auto-detected.");
  };
  $("setRvTest").onclick = () => logLine($("setRvExe").value.trim() ? `OpenRV path: ${$("setRvExe").value.trim()}` : "Set OpenRV path first.");
}

// ---------- Info Modal ----------
async function openInfoModal() {
  openModal(
    "Info",
    `<div class="tab-bar">
       <button class="tab-btn active" data-itab="about">About me</button>
       <button class="tab-btn" data-itab="changelog">Change log</button>
     </div>
     <div id="itabAbout" class="tab-pane">
       <div class="about-hero">
         <div class="about-name">Thomas Thinh Vu</div>
         <div class="about-role">VFX Compositor</div>
       </div>
       <div class="brand-links">
         <div class="brand-row"><span class="brand-badge" style="background:#13aff0">A</span><a class="brand-link" data-url="https://thomasvfx.artstation.com/">https://thomasvfx.artstation.com/</a></div>
         <div class="brand-row"><span class="brand-badge" style="background:#0a66c2">in</span><a class="brand-link" data-url="https://www.linkedin.com/in/thinh-vu-376534106/">https://www.linkedin.com/in/thinh-vu-376534106/</a></div>
         <div class="brand-row"><span class="brand-badge" style="background:#1877f2">f</span><a class="brand-link" data-url="https://www.facebook.com/thinhvuvfx/">https://www.facebook.com/thinhvuvfx/</a></div>
         <div class="brand-row"><span class="brand-badge" style="background:#ea4335">✉</span><a class="brand-link" data-url="mailto:thomasvuvfx@gmail.com">thomasvuvfx@gmail.com</a></div>
       </div>
       <div class="qr-wrap">
         <div style="font-weight:700;margin-bottom:6px">Donate: scan with the Binance app</div>
         <img src="assets/donate_qr.png" alt="Binance QR" />
       </div>
       <div style="font-weight:700;text-align:center">Wallet code (BSC network):</div>
       <div class="kitsu-row-inline">
         <input id="inpWallet" class="sunken-input" style="flex:1" readonly value="${WALLET_BSC}" />
         <button id="btnCopyWallet" class="btn-sm">Copy</button>
       </div>
       <div class="kitsu-row-inline" style="justify-content:space-between;margin-top:4px">
         <span id="lblUpdateStatus">Current version: 2.17</span>
         <button id="btnCheckUpdate" class="btn-sm">Check for update</button>
       </div>
     </div>
     <div id="itabChangelog" class="tab-pane hidden">
       <pre id="preChangelog" class="console-log" style="height:380px;white-space:pre-wrap">Loading changelog...</pre>
     </div>`,
    [
      { label: "Open log folder", onClick: () => invoke("open_log_folder").catch((e) => logLine(e)) },
      { label: "Close", primary: true, onClick: closeModal },
    ]
  );

  document.querySelectorAll("[data-itab]").forEach((b) => {
    b.onclick = async () => {
      document.querySelectorAll("[data-itab]").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      $("itabAbout").classList.toggle("hidden", b.dataset.itab !== "about");
      $("itabChangelog").classList.toggle("hidden", b.dataset.itab !== "changelog");
      if (b.dataset.itab === "changelog") {
        const md = await invoke("read_changelog_md").catch(() => "Changelog unavailable.");
        $("preChangelog").textContent = md;
      }
    };
  });
  document.querySelectorAll(".brand-link").forEach((a) => {
    a.onclick = () => invoke("open_external_url", { url: a.dataset.url });
  });
  $("btnCopyWallet").onclick = async () => {
    await navigator.clipboard.writeText(WALLET_BSC).catch(() => {});
    $("btnCopyWallet").textContent = "Copied";
  };
  $("btnCheckUpdate").onclick = async () => {
    $("lblUpdateStatus").textContent = "Checking GitHub...";
    try {
      const latest = await invoke("check_github_update");
      $("lblUpdateStatus").textContent = `Latest release: ${latest} (Current: 2.13)`;
    } catch (e) {
      $("lblUpdateStatus").textContent = String(e);
    }
  };
}

async function runQuickFetch(replace) {
  const pid = state.session?.kitsu_project_id;
  if (!state.kitsu?.authenticated || !pid) return openKitsuBrowserModal();
  await persistSession();
  logLine("Quick Fetch querying Kitsu...");
  const recs = await invoke("kitsu_quick_fetch", {
    projectId: pid,
    taskType: $("cmbQfTask").value,
    statuses: Array.from(state.qfSelectedStatuses),
    assignees: Array.from(state.qfSelectedAssignees),
  }).catch((e) => { logLine(`Quick Fetch failed: ${e}`); return null; });
  if (!recs) return;
  if (!recs.length) return logLine("Quick Fetch: 0 shots matched the selected filters.");
  mergeShots(recs.map(kitsuRecordToShot), replace);
}

async function init() {
  const initData = await invoke("get_initial_state");
  state.kitsu = initData.kitsu_session || null;
  if (state.kitsu?.authenticated && initData.session) {
    Object.assign(initData.session, {
      kitsu_url: state.kitsu.api_url || initData.session.kitsu_url || "",
      kitsu_verify_ssl: !!state.kitsu.verify_ssl,
      kitsu_token: state.kitsu.token || initData.session.kitsu_token || "",
      kitsu_refresh_token: state.kitsu.refresh_token || initData.session.kitsu_refresh_token || "",
      kitsu_user_id: state.kitsu.user_id || initData.session.kitsu_user_id || "",
      kitsu_user_name: state.kitsu.user_name || initData.session.kitsu_user_name || "",
      kitsu_project_id: state.kitsu.active_project_id || initData.session.kitsu_project_id || "",
      kitsu_project_name: state.kitsu.active_project_name || initData.session.kitsu_project_name || "",
    });
  }
  populateUiFromSession(initData.session);
  window.HyperGlass?.apply(
    initData.session?.ui_theme || "default",
    window.HyperGlass.readParamsFromSession(initData.session)
  );
  $("lblFreeSpace").textContent = initData.free_space_text || "";

  if (initData.session?.shots?.length) {
    state.shots = initData.session.shots.map((s) => ({ ...s, selected: true }));
    renderShots();
    logLine(`Previous session restored: ${state.shots.length} shot(s).`);
  } else {
    logLine("Data Kitsu Tools 2.19 (Rust + Tauri v2) ready.");
  }

  window.addEventListener("beforeunload", () => {
    syncUiToSession();
    if (state.session) {
      invoke("save_session_state", { session: state.session }).catch(() => {});
    }
  });

  if (state.kitsu?.authenticated && state.session?.kitsu_project_id) {
    refreshKitsuProjectMeta(state.session.kitsu_project_id, false);
  }

  await listen("theme-updated", (ev) => { applyTheme(ev.payload); logLine(`Theme synced: ${ev.payload.theme_id}`); });
  await listen("transfer-log", (ev) => logLine(ev.payload));
  await listen("shot-copy-done", (ev) => {
    const { shot_name, ok } = ev.payload || {};
    if (!shot_name) return;
    const sh = state.shots.find((s) => s.name === shot_name);
    if (sh && sh.scan && ok) {
      sh.scan.copied = true;
      sh.force_copy = false;
      renderShots();
      scheduleSessionSave();
    }
  });
  await listen("kitsu-shot-updated", (ev) => {
    const sh = state.shots.find((s) => s.id === ev.payload.shot_id || s.name === ev.payload.shot_name);
    if (sh) {
      sh.kitsu_summary = ev.payload.summary;
      sh.kitsu_status = ev.payload.summary;
      renderShots();
      scheduleSessionSave();
    }
  });
  const TELE_HIST_LEN = 48;
  const teleState = {
    activeHist: new Array(TELE_HIST_LEN).fill(0),
    rateHist: new Array(TELE_HIST_LEN).fill(0),
    peakActive: 0,
    peakRate: 0,
  };
  function updateTeleChart(lineId, areaId, history, maxVal) {
    const lineEl = $(lineId);
    const areaEl = $(areaId);
    if (!lineEl || !areaEl || !history.length) return;
    const W = 180;
    const H = 26;
    const topPad = 2;
    const base = H - 1;
    const spanY = base - topPad;
    const denom = Math.max(1, maxVal);
    const step = W / Math.max(1, history.length - 1);
    const pts = history.map((v, i) => {
      const clamped = Math.max(0, Math.min(denom, v));
      const x = (i * step).toFixed(2);
      const y = (base - (clamped / denom) * spanY).toFixed(2);
      return [x, y];
    });
    const dLine = pts.map(([x, y], i) => `${i === 0 ? "M" : "L"}${x},${y}`).join(" ");
    const dArea = `${dLine} L${W},${H} L0,${H} Z`;
    lineEl.setAttribute("d", dLine);
    areaEl.setAttribute("d", dArea);
  }
  await listen("transfer-progress", (ev) => {
    const p = ev.payload;
    state.transferRunning = p.running;
    state.transferPaused = p.paused;
    state.shotPcts = p.shot_pcts || {};
    $("btnStart").disabled = p.running;
    $("btnPause").disabled = !p.running;
    $("btnPause").textContent = p.paused ? "RESUME" : "PAUSE";
    $("btnStop").disabled = !p.running;
    const activePct = Math.max(0, Math.min(100, p.active_pct || 0));
    const rateMbs = Math.max(0, p.rate_mb_s || 0);
    if (activePct > teleState.peakActive) teleState.peakActive = activePct;
    if (rateMbs > teleState.peakRate) teleState.peakRate = rateMbs;
    teleState.activeHist.push(activePct);
    if (teleState.activeHist.length > TELE_HIST_LEN) teleState.activeHist.shift();
    teleState.rateHist.push(rateMbs);
    if (teleState.rateHist.length > TELE_HIST_LEN) teleState.rateHist.shift();
    const rateScale = Math.max(50, Math.ceil(Math.max(teleState.peakRate, rateMbs) / 50) * 50);
    $("lblActivePct").textContent = `${Math.round(activePct)}`;
    if ($("lblActiveSub")) $("lblActiveSub").textContent = `Peak: ${Math.round(teleState.peakActive)} %`;
    $("lblRateMbs").textContent = `${rateMbs.toFixed(1)}`;
    if ($("lblRateScale")) $("lblRateScale").textContent = `${rateScale} MB/s`;
    if ($("lblRateSub")) $("lblRateSub").textContent = `Peak: ${teleState.peakRate.toFixed(1)} MB/s`;
    updateTeleChart("lineActiveChart", "areaActiveChart", teleState.activeHist, 100);
    updateTeleChart("lineRateChart", "areaRateChart", teleState.rateHist, rateScale);
    const pctDone = p.total_files > 0 ? Math.min(100, (p.done_files / p.total_files) * 100) : 0;
    if ($("bottomProgressFill")) $("bottomProgressFill").style.width = `${pctDone}%`;
    $("lblStatusCounts").textContent = `${p.done_files} / ${p.total_files} files (${p.skipped_files} skipped, ${p.failed_files} err)${formatEta(p.eta_secs)}`;
    if (p.running) {
      for (const tr of $("shotsBody").children) {
        const sh = state.shots.find((s) => s.id === tr.dataset.shotId);
        if (sh && state.shotPcts[sh.name] !== undefined && sh.scan && !sh.scan.copied) {
          const pill = tr.querySelector(".status-pill");
          if (pill) pill.textContent = `Copying ${Math.round(state.shotPcts[sh.name])}%`;
        }
      }
    }
    if (p.finished) {
      state.failedJobs = p.failed_jobs || [];
      const btnRetry = $("btnRetryFailed");
      if (btnRetry) {
        btnRetry.classList.toggle("hidden", state.failedJobs.length === 0);
        btnRetry.textContent = `RETRY FAILED (${state.failedJobs.length})`;
      }
      renderShots();
      playSfx("done");
    }
  });
  await listen("watch-folder-changed", () => {
    if (!state.transferRunning && !state.scanRunning && state.shots.length && $("inpCopyFrom").value.trim() && state.session?.watch_folder) {
      logLine("Watch folder changed — auto-rescanning...");
      $("btnScan").click();
    }
  });
  await listen("agent-session-updated", async () => {
    if (state.transferRunning || state.scanRunning) return;
    try {
      const fresh = await invoke("get_initial_state");
      if (fresh?.session) {
        state.session = fresh.session;
        state.shots = (fresh.session.shots || []).map((s) => ({ ...s, selected: s.selected !== false }));
        renderShots();
        logLine("Synced session update from PersonalAgent.");
      }
    } catch (_) {}
  });
  await listen("agent-request-kitsu-update", async () => {
    if (state.transferRunning || state.scanRunning) return;
    if (!state.kitsu?.authenticated || !state.shots.length) return;
    try {
      const payloadShots = state.shots.map((s) => ({ ...s, selected: true }));
      await invoke("update_kitsu_now", {
        shots: payloadShots,
        settings: getScanSettings(),
        kitsuPublish: getKitsuPublishConfig(true),
        ffmpegPath: state.session?.ffmpeg_path || "",
      });
      logLine("PersonalAgent dispatched Kitsu batch update.");
    } catch (e) {
      logLine(`Agent Kitsu update failed: ${e}`);
    }
  });
  await listen("ipc-shots-received", (ev) => {
    const incoming = ev.payload || [];
    if (incoming.length) {
      logLine(`Received ${incoming.length} shot(s) via Local IPC.`);
      mergeShots(incoming, false);
      if (state.session?.auto_publish_ipc && $("inpCopyFrom").value.trim()) {
        setTimeout(() => $("btnScan").click(), 120);
      }
    }
  });
  await listen("tauri://drag-drop", async (ev) => {
    const paths = ev.payload?.paths || [];
    if (!paths.length) return;
    if (!$("inpCopyFrom").value.trim()) {
      const firstMedia = paths.find((p) => /\.(mov|mp4|mxf|avi|mkv|exr|dpx|tif|tiff)$/i.test(String(p)));
      if (firstMedia) {
        const parent = firstMedia.replace(/[/\\][^/\\]+$/, "");
        if (parent) {
          $("inpCopyFrom").value = parent;
          scheduleSessionSave();
          logLine(`Auto-set COPY FROM: ${parent}`);
        }
      }
    }
    logLine(`Importing ${paths.length} dropped item(s)...`);
    const shots = await invoke("import_shots_from_paths", {
      paths,
      geminiApiKey: state.session?.gemini_api_key || null,
    }).catch((e) => { logLine(`Import error: ${e}`); return []; });
    mergeShots(shots, false);
  });
}

// Multi-select popover toggles & ADD dropdown
$("btnQfStatus").onclick = (e) => { e.stopPropagation(); $("popQfAssign").classList.add("hidden"); $("popQfStatus").classList.toggle("hidden"); };
$("btnQfAssign").onclick = (e) => { e.stopPropagation(); $("popQfStatus").classList.add("hidden"); $("popQfAssign").classList.toggle("hidden"); };
$("btnAddDropdown").onclick = (e) => { e.stopPropagation(); $("menuAddDropdown").classList.toggle("hidden"); };

$("menuAddDropdown").addEventListener("click", async (e) => {
  const item = e.target.closest("[data-add]");
  if (!item) return;
  $("menuAddDropdown").classList.add("hidden");
  const action = item.dataset.add;
  if (action === "kitsu") openKitsuBrowserModal();
  else if (action === "import") {
    const paths = await invoke("browse_files", { title: "Import CSV, Excel, Image (OCR), or Nuke Write (.nk)" });
    if (paths?.length) {
      const shots = await invoke("import_shots_from_paths", { paths, geminiApiKey: state.session?.gemini_api_key || null }).catch((err) => { logLine(err); return []; });
      mergeShots(shots, false);
    }
  } else if (action === "paste") {
    await pasteShotsFromClipboard();
  } else if (action === "settings") {
    openSettingsModal();
  } else if (action === "folder") {
    const p = await invoke("browse_folder", { title: "Select Shot Folder" });
    if (p) {
      const parts = p.replace(/[/\\]+$/, "").split(/[/\\]/);
      const name = parts[parts.length - 1];
      if (name) mergeShots([{ id: Math.random().toString(16).slice(2, 10), seq: "", name, frames: null, source: "Folder", selected: true }], false);
    }
  } else if (action === "named") {
    openModal(
      "Add Shot by Name",
      `<div class="form-grid">
         <span>Shot Name:</span><input id="addShotName" class="sunken-input" placeholder="e.g. HHCC_SC01_010" />
         <span>Sequence:</span><input id="addShotSeq" class="sunken-input" placeholder="Optional" />
         <span>Frames:</span><input id="addShotFrames" class="sunken-input" type="number" placeholder="Optional" />
       </div>`,
      [
        { label: "Cancel", onClick: closeModal },
        {
          label: "Add",
          primary: true,
          onClick: () => {
            const name = $("addShotName").value.trim();
            if (!name) return;
            const seq = $("addShotSeq").value.trim();
            const f = parseInt($("addShotFrames").value || "", 10);
            mergeShots([{ id: Math.random().toString(16).slice(2, 10), seq, name, frames: isNaN(f) ? null : f, source: "Manual", selected: true }], false);
            closeModal();
          },
        },
      ]
    );
  } else if (action === "radar") {
    $("btnRadar").click();
  }
});

window.addEventListener("click", (e) => {
  if (!e.target.closest(".multi-drop-wrap")) {
    $("popQfStatus").classList.add("hidden");
    $("popQfAssign").classList.add("hidden");
  }
  if (!e.target.closest(".add-drop-wrap")) $("menuAddDropdown").classList.add("hidden");
  if (!e.target.closest("#shotContextMenu")) hideShotContextMenu();
});

$("btnQfFetch").onclick = () => runQuickFetch(true);
$("btnQfAdd").onclick = () => runQuickFetch(false);
$("btnQfRefresh").onclick = () => refreshKitsuProjectMeta(state.session?.kitsu_project_id, false);

// Wire controls & auto-save
$("modalClose").onclick = closeModal;
$("btnBrowseFrom").onclick = async () => { const p = await invoke("browse_folder", { title: "Select COPY FROM folder" }); if (p) { $("inpCopyFrom").value = p; schedulePathPreview(); scheduleSessionSave(); } };
$("btnBrowseTo").onclick = async () => { const p = await invoke("browse_folder", { title: "Select PASTE TO folder" }); if (p) { $("inpPasteTo").value = p; refreshFreeSpace(); schedulePathPreview(); scheduleSessionSave(); } };
$("btnBrowseMirror").onclick = async () => { const p = await invoke("browse_folder", { title: "Select MIRROR TO folder" }); if (p) { $("inpMirrorTo").value = p; scheduleSessionSave(); } };
$("btnSwapPaths").onclick = () => {
  const a = $("inpCopyFrom").value;
  $("inpCopyFrom").value = $("inpPasteTo").value;
  $("inpPasteTo").value = a;
  refreshFreeSpace(); schedulePathPreview(); scheduleSessionSave();
};

$("inpCopyFrom").addEventListener("input", () => { schedulePathPreview(); scheduleSessionSave(); });
$("inpPasteTo").addEventListener("input", () => { refreshFreeSpace(); schedulePathPreview(); scheduleSessionSave(); });
$("chkConsistent").addEventListener("change", () => { schedulePathPreview(); scheduleSessionSave(); });
$("chkDailies").addEventListener("change", () => { schedulePathPreview(); scheduleSessionSave(); });

document.querySelectorAll("aside input, aside select").forEach((el) => {
  if (["inpCopyFrom", "inpPasteTo"].includes(el.id)) return;
  el.addEventListener("change", scheduleSessionSave);
});
$("cmbQfTask").addEventListener("change", scheduleSessionSave);
$("chkSkipExisting").onchange = () => { $("chkOverwrite").checked = !$("chkSkipExisting").checked; scheduleSessionSave(); };
$("chkOverwrite").onchange = () => { $("chkSkipExisting").checked = !$("chkOverwrite").checked; scheduleSessionSave(); };

$("btnRemoveSelected").onclick = removeSelectedShots;
$("btnClearShots").onclick = () => {
  state.shots = [];
  state.selectedShotIds.clear();
  state.failedJobs = [];
  if ($("btnRetryFailed")) $("btnRetryFailed").classList.add("hidden");
  renderShots();
  scheduleSessionSave();
  schedulePathPreview();
  playSfx("clear");
};
$("btnExportCsv").onclick = async () => {
  if (!state.shots.length) return logLine("No shots to export.");
  const saved = await invoke("export_delivery_manifest", { shots: state.shots }).catch((e) => {
    logLine(`Export CSV failed: ${e}`);
    return null;
  });
  if (saved) logLine(`Exported delivery manifest: ${saved}`);
};
$("btnRetryFailed").onclick = async () => {
  if (!state.failedJobs.length || state.transferRunning) return;
  await invoke("retry_failed_jobs", {
    jobs: state.failedJobs,
    settings: getScanSettings(),
  }).catch((e) => logLine(`Retry failed: ${e}`));
};

$("filterPills").addEventListener("click", (e) => {
  const btn = e.target.closest(".pill");
  if (!btn) return;
  document.querySelectorAll(".pill").forEach((p) => p.classList.remove("active"));
  btn.classList.add("active");
  state.filterCategory = btn.dataset.filter;
  renderShots();
});
$("inpFilterShots").addEventListener("input", (e) => { state.filterText = e.target.value; renderShots(); });

$("btnScan").onclick = async () => {
  if (state.scanRunning || state.transferRunning) {
    return logLine("Scan skipped: app is busy.");
  }
  if (!state.shots.length) return logLine("No shots in list to scan.");
  state.scanRunning = true;
  if ($("btnScan")) $("btnScan").disabled = true;
  await persistSession();
  logLine("Scanning source folders...");
  try {
    const payload = state.shots.map((s) => ({ ...s, selected: true }));
    state.shots = await invoke("scan_all_shots", { shots: payload, settings: getScanSettings() });
    renderShots();
    schedulePathPreview();
    scheduleSessionSave();
    playSfx("scan");
    logLine("Scan complete.");
  } catch (e) {
    logLine(`Scan failed: ${e}`);
  } finally {
    state.scanRunning = false;
    if ($("btnScan")) $("btnScan").disabled = false;
  }
};

$("btnDryRun").onclick = async () => {
  const payload = state.shots.map((s) => ({ ...s, selected: true }));
  const res = await invoke("dry_run_transfer", { shots: payload, settings: getScanSettings() }).catch((e) => { logLine(e); return null; });
  if (!res) return;
  openModal(
    "Dry Run Preflight",
    `<div>Shots ready: <b>${res.total_shots}</b></div>
     <div>Files to copy: <b>${res.to_copy_files}</b> (skip existing: ${res.skip_files})</div>
     <div>Total size: <b>${(res.total_bytes / (1024 * 1024)).toFixed(1)} MB</b> • Enough space: <b>${res.enough_space ? "YES" : "NO"}</b></div>
     <pre class="console-log" style="max-height:220px">${(res.jobs_preview || []).join("\n")}</pre>`,
    [{ label: "Close", primary: true, onClick: closeModal }]
  );
};

$("btnStart").onclick = async () => {
  await persistSession();
  playSfx("start");
  const payload = state.shots.map((s) => ({ ...s, selected: true }));
  await invoke("start_transfer", {
    shots: payload,
    settings: getScanSettings(),
    kitsuPublish: getKitsuPublishConfig(false),
    ffmpegPath: state.session?.ffmpeg_path || "",
  }).catch((e) => logLine(`Start error: ${e}`));
};
$("btnPause").onclick = async () => {
  playSfx("pause");
  await invoke("pause_transfer", { paused: !state.transferPaused });
};
$("btnStop").onclick = async () => {
  playSfx("stop");
  await invoke("stop_transfer");
};

$("btnRadar").onclick = async () => {
  const items = await invoke("run_radar_check", { settings: getScanSettings() }).catch((e) => { logLine(e); return []; });
  const rows = items.map((i) => `<div>• <b>${i.shot_name}</b> — ${i.reason} (${i.folder})</div>`).join("") || "<div>All scanned folders are synced.</div>";
  openModal("RADAR — Newer / Missing Source Folders", rows, [{ label: "Close", primary: true, onClick: closeModal }]);
};
$("btnDestCheck").onclick = async () => {
  const issues = await invoke("run_dest_qc", { pasteTo: $("inpPasteTo").value.trim(), scanTypes: getScanSettings().scan_types }).catch((e) => [String(e)]);
  const html = issues.length ? issues.map((x) => `<div>• ${x}</div>`).join("") : "<div>Destination headers OK (0 issues).</div>";
  openModal("DestCheck — Destination Header QC", html, [{ label: "Close", primary: true, onClick: closeModal }]);
};

$("btnKitsuModal").onclick = openKitsuBrowserModal;
$("btnSyncKitsu").onclick = async () => {
  const pid = state.session?.kitsu_project_id;
  if (!state.kitsu?.authenticated || !pid) return openKitsuBrowserModal();
  if (!state.shots.length) return logLine("Add shots to SHOTS LIST before syncing Kitsu.");
  logLine("Syncing shots with Kitsu...");
  try {
    const res = await invoke("kitsu_sync_shots", { projectId: pid, shots: state.shots });
    state.shots = res.shots;
    if (res.task_types?.length) state.taskTypes = res.task_types.map((t) => t.name);
    if (res.task_statuses?.length) state.taskStatuses = res.task_statuses.map((s) => s.name);
    state.persons = res.persons || [];
    populateKitsuPublishDropdowns(state.session?.kitsu_targets);
    populateQuickFetchControls();
    renderShots();
    await persistSession();
    logLine(`Kitsu sync complete: matched ${res.matched_count}/${state.shots.length} shot(s).`);
  } catch (e) {
    logLine(`Kitsu sync failed: ${e}`);
  }
};

$("btnSettings").onclick = openSettingsModal;
$("btnInfo").onclick = openInfoModal;

$("profileSelect").onchange = async (e) => {
  const prof = (state.session?.profiles || []).find((p) => p.id === e.target.value);
  if (prof) {
    applyProfileToSession(prof);
    if (prof.kitsu_project_id) await refreshKitsuProjectMeta(prof.kitsu_project_id, false);
    await persistSession();
  }
};
$("btnProfileSave").onclick = async () => { await persistSession(); logLine("Profile saved."); };
$("btnProfileNew").onclick = async () => {
  const name = prompt("New profile name:");
  if (!name) return;
  const id = Math.random().toString(16).slice(2, 10);
  state.session.profiles.push({ ...state.session.profiles[0], id, name });
  state.session.active_profile_id = id;
  populateUiFromSession(state.session);
  await persistSession();
};
$("btnProfileDel").onclick = async () => {
  if ((state.session?.profiles?.length || 0) <= 1) return logLine("Cannot delete last profile.");
  state.session.profiles = state.session.profiles.filter((p) => p.id !== state.session.active_profile_id);
  state.session.active_profile_id = state.session.profiles[0].id;
  populateUiFromSession(state.session);
  await persistSession();
};

// Keyboard shortcuts + Save on exit
window.addEventListener("keydown", async (e) => {
  if (e.key === "Escape") {
    hideShotContextMenu();
  } else if (e.key === "Delete" && !["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) {
    removeSelectedShots();
  } else if (e.ctrlKey && e.key.toLowerCase() === "f") {
    e.preventDefault();
    $("inpFilterShots").focus();
  } else if (e.key === " " && !["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(document.activeElement?.tagName)) {
    const first = getSelectedShots()[0];
    if (first) {
      e.preventDefault();
      openQuickLook(first);
    }
  } else if (e.ctrlKey && e.key.toLowerCase() === "k") {
    e.preventDefault();
    openModal(
      "Command Palette (Ctrl+K)",
      `<div style="display:flex;flex-direction:column;gap:6px">
        <button onclick="document.getElementById('btnScan').click();document.getElementById('modalClose').click()">Scan Shots</button>
        <button onclick="document.getElementById('btnStart').click();document.getElementById('modalClose').click()">Start Transfer</button>
        <button onclick="document.getElementById('btnSyncKitsu').click();document.getElementById('modalClose').click()">Sync Kitsu</button>
        <button onclick="document.getElementById('btnDryRun').click()">Dry Run Preflight</button>
        <button onclick="document.getElementById('btnRadar').click()">Run RADAR</button>
        <button onclick="document.getElementById('btnDestCheck').click()">Run DestCheck</button>
      </div>`,
      [{ label: "Close", onClick: closeModal }]
    );
  }
});

window.addEventListener("paste", async (e) => {
  if (["INPUT", "TEXTAREA"].includes(document.activeElement?.tagName)) return;
  const text = e.clipboardData?.getData("text");
  if (!text) return;
  const shots = await invoke("import_shots_from_text", { text }).catch(() => []);
  if (shots.length) mergeShots(shots, false);
});

window.addEventListener("beforeunload", () => {
  syncUiToSession();
  if (state.session) invoke("save_session_state", { session: state.session });
});

// ---------- Fast Floating Tooltip Handler ----------
let tipTimer = null;
function hideStudioTooltip() {
  clearTimeout(tipTimer);
  const el = $("studioTooltip");
  if (el) el.classList.add("hidden");
}
document.addEventListener("mousemove", (e) => {
  const target = e.target.closest("[data-tip]");
  if (!target) {
    hideStudioTooltip();
    return;
  }
  const text = target.dataset.tip;
  if (!text) {
    hideStudioTooltip();
    return;
  }
  clearTimeout(tipTimer);
  const tipEl = $("studioTooltip");
  if (!tipEl) return;
  tipTimer = setTimeout(() => {
    tipEl.textContent = text;
    tipEl.classList.remove("hidden");
    const left = Math.min(e.clientX + 14, window.innerWidth - tipEl.offsetWidth - 10);
    const top = Math.min(e.clientY + 18, window.innerHeight - tipEl.offsetHeight - 10);
    tipEl.style.left = `${Math.max(6, left)}px`;
    tipEl.style.top = `${Math.max(6, top)}px`;
  }, 180);
});
document.addEventListener("mousedown", hideStudioTooltip);

init();
