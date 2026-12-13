"use strict";
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const S = {
  state: null, models: [], jobs: new Map(), files: {}, pitch: {}, page: "voices",
  voice: localStorage.getItem("voice") || "", live: null, refs: [], engines: [],
  engine: localStorage.getItem("engine") || "seedvc", liveMode: "browser", lastJobPoll: 0, logsOpen: new Set(),
};

/* ------------------------------------------------------------------ βοηθητικά */
async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers = { "Content-Type": "application/json" }; o.method = o.method || "POST"; delete o.json; }
  const r = await fetch(path, o);
  let data = null;
  try { data = await r.json(); } catch (e) { /* */ }
  if (!r.ok) throw new Error((data && (data.detail || data.message)) || `Σφάλμα ${r.status}`);
  return data;
}
function toast(msg, kind = "") {
  const t = document.createElement("div");
  t.className = `toast ${kind}`; t.textContent = msg;
  $("#toasts").append(t);
  setTimeout(() => t.remove(), kind === "bad" ? 7000 : 3800);
}
async function act(btn, fn) {
  if (btn) btn.disabled = true;
  try { return await fn(); } catch (e) { toast(e.message, "bad"); } finally { if (btn) btn.disabled = false; }
}
const fmtSecs = (s) => !s ? "" : s < 60 ? `${Math.round(s)}″` : `${Math.floor(s / 60)}′${String(Math.round(s % 60)).padStart(2, "0")}″`;
const fmtSize = (b) => b > 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b > 1e6 ? `${(b / 1e6).toFixed(0)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`;
function hue(name) { let h = 0; for (const c of name) h = (h * 31 + c.codePointAt(0)) % 360; return h; }
function avatar(name, cls = "") {
  const words = (name || "?").match(/[\p{L}\p{N}]+/gu) || ["?"];
  const ini = words.map((w) => [...w][0]).slice(0, 2).join("").toUpperCase();
  return `<span class="avatar ${cls}" style="--h:${hue(name || "")}">${esc(ini)}</span>`;
}
function voiceMeta(m) {
  const i = m.info || {};
  if (i.error) return `<span class="warn">${esc(i.error)}</span>`;
  const p = [];
  if (i.version) p.push(i.version);
  if (i.sample_rate) p.push(`${Math.round(i.sample_rate / 1000)}k`);
  if (i.epoch) p.push(`${i.epoch} epochs`);
  if (i.vocoder && i.vocoder !== "HiFi-GAN") p.push(i.vocoder);
  if (i.embedder && i.embedder !== "contentvec") p.push(i.embedder);
  if (!m.index_name) p.push('<span class="warn">χωρίς .index</span>');
  return p.map((x) => x.startsWith("<") ? x : esc(x)).join(" · ");
}

/* ------------------------------------------------------------------ πλοήγηση */
const ICONS = {
  voices: '<circle cx="12" cy="8" r="4"/><path d="M4 21c1.5-4 4.5-6 8-6s6.5 2 8 6"/>',
  convert: '<path d="M3 12h3l2-6 4 12 3-9 2 3h4"/>',
  live: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  tts: '<path d="M4 6h16M4 12h10M4 18h7"/><path d="M17 14v6M20 15.5v3M14 15.5v3"/>',
  separate: '<path d="M4 7h7M4 12h16M13 17h7"/><circle cx="14" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
  train: '<path d="M12 3l8 4-8 4-8-4 8-4z"/><path d="M4 12l8 4 8-4M4 17l8 4 8-4"/>',
  engines: '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"/>',
  tools: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.5-2.5z"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1L7 17M17 7l2.1-2.1"/>',
};
const PAGES = [["voices", "Φωνές"], ["convert", "Μετατροπή"], ["live", "Live"], ["tts", "Κείμενο"],
  ["separate", "Διαχωρισμός"], ["train", "Εκπαίδευση"], ["tools", "Εργαλεία"], ["engines", "Μηχανές"], ["settings", "Ρυθμίσεις"]];

function buildNav() {
  const html = PAGES.map(([id, label]) => `<button class="nav-btn" data-nav="${id}"><svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[id]}</svg><span>${label}</span>${id === "live" ? '<i class="live-dot"></i>' : ""}</button>`).join("");
  $("#nav").innerHTML = html;
  $("#mtabs").innerHTML = html;
  $$("[data-nav]").forEach((b) => b.onclick = () => go(b.dataset.nav));
}
function go(page) {
  if (!PAGES.some(([p]) => p === page)) page = "voices";
  S.page = page;
  $$(".page").forEach((p) => p.classList.toggle("on", p.dataset.page === page));
  $$("[data-nav]").forEach((b) => b.classList.toggle("on", b.dataset.nav === page));
  if (location.hash !== `#${page}`) history.replaceState(null, "", `#${page}`);
  $("#main").scrollTop = 0;
  if (page === "train") loadTraining();
  if (page === "engines") loadEngines();
  if (page === "live") { loadRecordings(); if (!S.liveDevicesLoaded) refreshLiveDevices(); }
}

/* ------------------------------------------------------------------ κατάσταση */
async function loadState() {
  S.state = await api("/api/state");
  const st = S.state;
  document.body.classList.toggle("is-local", st.local);
  $$(".local-only").forEach((e) => { if (!st.local) e.style.display = "none"; });
  const g = st.gpu.gpus[0];
  $("#sys").innerHTML = `<b>${g ? esc(g.name) : "Χωρίς κάρτα NVIDIA (CPU)"}</b>${g ? `<br>${g.vram_gb} GB VRAM` : ""}<br>v${esc(st.version)} · ${st.local ? "τοπικά" : "RunPod"}`;
  $("#sysinfo").innerHTML = [
    ["Έκδοση", `Antilalos ${st.version} (${st.local ? "Windows/τοπικά" : "RunPod"})`],
    ["Μηχανή", `Applio ${st.applio}`],
    ["Κάρτα", g ? `${g.name}, ${g.vram_gb} GB` : "Δεν βρέθηκε κάρτα NVIDIA: όλα τρέχουν στον επεξεργαστή (πολύ αργά)"],
    ["PyTorch", `${st.gpu.torch}${st.gpu.cuda ? ` · CUDA ${st.gpu.cuda}` : ""}`],
    ["Φάκελος δεδομένων", st.data_dir],
  ].map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");
  const c = st.choices;
  const opts = (sel, items, val) => { const e = typeof sel === "string" ? $(sel) : sel; if (!e) return; e.innerHTML = items.map(([v, l]) => `<option value="${esc(v)}">${esc(l)}</option>`).join(""); if (val !== undefined) e.value = val; };
  const f0 = c.f0.map((x) => [x, x === "rmvpe" ? "rmvpe (προτεινόμενο)" : x]);
  opts("#set-f0", f0, st.settings.f0_method);
  opts("#lv-f0", f0, st.settings.f0_method);
  $$("[data-formats]").forEach((e) => opts(e, c.formats.map((f) => [f, f]), st.settings.export_format));
  opts("#set-sep", Object.entries(c.separators), st.settings.separator_model);
  opts("#sep-model", Object.entries(c.separators), st.settings.separator_model);
  opts("#set-kar", Object.entries(c.karaoke), st.settings.karaoke_model);
  opts("#set-drv", Object.entries(c.dereverb), st.settings.dereverb_model);
  opts("#set-dn", Object.entries(c.denoise), st.settings.denoise_model);
  opts("#tr-emb", c.embedders.map((x) => [x, x]), "contentvec");
  $("#set-browser").checked = !!st.settings.open_browser;
  renderSetupBanner();
}
function renderSetupBanner() {
  const b = $("#setup-banner");
  const miss = S.state.missing || [];
  const setupJob = [...S.jobs.values()].find((j) => j.kind === "setup");
  if (!miss.length) { b.classList.add("hide"); return; }
  b.classList.remove("hide");
  if (setupJob && ["queued", "running"].includes(setupJob.status)) {
    b.innerHTML = `<span>Κατεβαίνουν τα βασικά αρχεία της μηχανής (περίπου 400 MB, μόνο την πρώτη φορά). Μέχρι τότε η μετατροπή δεν δουλεύει.</span>`;
  } else {
    b.innerHTML = `<span style="flex:1">Λείπουν βασικά αρχεία της μηχανής (${esc(miss.join(", "))}).${setupJob && setupJob.error ? ` ${esc(setupJob.error)}` : ""}</span><button class="btn sm" id="setup-retry">Κατέβασέ τα</button>`;
    $("#setup-retry").onclick = (e) => act(e.target, async () => { await api("/api/setup", { method: "POST" }); pollJobs(true); });
  }
}

/* ------------------------------------------------------------------ φωνές */
async function loadModels() {
  [S.models, S.refs] = await Promise.all([api("/api/models"), api("/api/references")]);
  if (S.voice && !currentVoice()) S.voice = "";
  if (!S.voice && S.models.length) setVoice((S.models.find((m) => m.favorite) || S.models[0]).id, true);
  renderVoices(); renderRefs(); renderVoicePicks(); renderVoiceSelects(); renderEngineChoice();
}
function setVoice(id, quiet) {
  S.voice = id; localStorage.setItem("voice", id);
  renderVoicePicks(); renderVoices(); renderRefs(); renderEngineChoice();
  const m = currentVoice();
  if (m && m.pitch && !quiet) Object.keys(S.pitch).forEach((k) => setPitch(k, m.pitch));
  if (S.live && m && !quiet) liveChange({ model: m.id });
}
const isRef = () => S.voice.startsWith("ref:");
const currentRef = () => isRef() ? S.refs.find((r) => `ref:${r.id}` === S.voice) : null;
const currentVoice = () => isRef() ? currentRef() : S.models.find((m) => m.id === S.voice);
const engineName = (id) => (S.engines.find((e) => e.id === id) || {}).name || { seedvc: "Seed-VC", vevo2: "Vevo2", soulx: "SoulX-Singer" }[id] || id;
function renderVoicePicks() {
  const m = currentVoice();
  $$("[data-voice-pick]").forEach((el) => {
    const live = el.closest('[data-page="live"]');
    if (live && isRef()) {
      el.innerHTML = `<span class="avatar" style="--h:260">!</span><span class="who"><b>Διάλεξε φωνή RVC</b><span>Το live δουλεύει με μοντέλα .pth</span></span><span class="chev">▾</span>`;
    } else el.innerHTML = m && isRef()
      ? `${avatar(m.name, "ring")}<span class="who"><b>${esc(m.name)}</b><span>δείγμα ${fmtSecs(m.seconds)} · ${esc(engineName(S.engine))}</span></span><span class="chev">▾</span>`
      : m
      ? `${avatar(m.name)}<span class="who"><b>${esc(m.name)}</b><span>${voiceMeta(m)}</span></span><span class="chev">▾</span>`
      : `<span class="avatar" style="--h:260">+</span><span class="who"><b>Διάλεξε φωνή</b><span>${S.models.length ? `${S.models.length} στη βιβλιοθήκη` : "Πρόσθεσε πρώτα μια φωνή"}</span></span>`;
    el.onclick = () => (S.models.length || S.refs.length) ? openVoiceDialog(!!live) : go("voices");
    el.tabIndex = 0;
    el.onkeydown = (e) => { if (e.key === "Enter") el.onclick(); };
  });
}
function renderVoiceSelects() {
  $$("[data-voice-select]").forEach((sel) => {
    const v = sel.value;
    sel.innerHTML = S.models.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
    if (v && S.models.some((m) => m.id === v)) sel.value = v;
  });
  if (S.models.length > 1 && $("#bl-b").selectedIndex === 0) $("#bl-b").selectedIndex = 1;
  renderInfo();
}
function openVoiceDialog(rvcOnly) {
  const d = $("#dlg-voice");
  const render = () => {
    const q = $("#dlg-voice-q").value.trim().toLowerCase();
    const list = S.models.filter((m) => !q || m.name.toLowerCase().includes(q)).sort((a, b) => (b.favorite - a.favorite));
    const refs = rvcOnly ? [] : S.refs.filter((r) => !q || r.name.toLowerCase().includes(q));
    const html = (list.length ? `<div class="pick-group">Φωνές RVC (.pth)</div>` : "") + list.map((m) => `<button class="pick-item ${m.id === S.voice ? "on" : ""}" data-id="${esc(m.id)}">${avatar(m.name)}<span class="who"><b>${m.favorite ? "★ " : ""}${esc(m.name)}</b><span>${voiceMeta(m)}</span></span></button>`).join("")
      + (refs.length ? `<div class="pick-group">Δείγματα (Seed-VC, Vevo2, SoulX-Singer)</div>` : "") + refs.map((r) => `<button class="pick-item ${`ref:${r.id}` === S.voice ? "on" : ""}" data-id="ref:${esc(r.id)}">${avatar(r.name, "ring")}<span class="who"><b>${esc(r.name)}</b><span>δείγμα ${fmtSecs(r.seconds)}</span></span></button>`).join("");
    $("#dlg-voice-list").innerHTML = html || '<p class="hint">Δεν βρέθηκε.</p>';
    $$("#dlg-voice-list .pick-item").forEach((b) => b.onclick = () => { setVoice(b.dataset.id); d.close(); });
  };
  $("#dlg-voice-q").value = ""; $("#dlg-voice-q").oninput = render; render();
  d.showModal(); $("#dlg-voice-q").focus();
}
function renderVoices() {
  const q = ($("#voice-filter").value || "").trim().toLowerCase();
  const list = S.models.filter((m) => !q || m.name.toLowerCase().includes(q)).sort((a, b) => (b.favorite - a.favorite) || a.name.localeCompare(b.name, "el"));
  $("#voices-count").textContent = S.models.length ? `${S.models.length}` : "";
  if (!S.models.length) {
    $("#voices").innerHTML = `<div class="empty"><b>Δεν έχεις ακόμα φωνές</b>Ρίξε πάνω τα .pth (και τα .index) που έχεις φτιάξει${S.state && S.state.local ? ", ή δώσε τον φάκελο του παλιού σου RVC" : ""}.</div>`;
    return;
  }
  $("#voices").innerHTML = list.map((m) => `
    <div class="voice ${m.id === S.voice ? "sel" : ""}" data-id="${esc(m.id)}">
      ${avatar(m.name, "lg")}
      <div><div class="nm">${esc(m.name)}</div><div class="meta">${voiceMeta(m)}${m.notes ? ` · ${esc(m.notes)}` : ""}</div></div>
      <div class="acts">
        <button class="star ${m.favorite ? "on" : ""}" data-a="fav" title="Αγαπημένη" aria-label="Αγαπημένη">★</button>
        <button class="btn sm ${m.id === S.voice ? "" : "go"}" data-a="use" style="${m.id === S.voice ? "" : "padding:5px 12px;font-size:13.5px"}">${m.id === S.voice ? "Επιλεγμένη" : "Χρήση"}</button>
        <button class="btn sm ghost" data-a="edit">Επεξεργασία</button>
        <a class="btn sm ghost" href="/api/models/${encodeURIComponent(m.id)}/zip" download>Zip</a>
      </div>
    </div>`).join("");
  $$("#voices .voice").forEach((row) => {
    const id = row.dataset.id;
    $$("[data-a]", row).forEach((b) => b.onclick = () => {
      const a = b.dataset.a;
      if (a === "use") setVoice(id);
      if (a === "fav") act(b, async () => { const m = S.models.find((x) => x.id === id); await api(`/api/models/${encodeURIComponent(id)}`, { method: "PATCH", json: { favorite: !m.favorite } }); await loadModels(); });
      if (a === "edit") editVoice(id);
    });
  });
}
function editVoice(id) {
  const m = S.models.find((x) => x.id === id);
  const d = $("#dlg-edit");
  $("#dlg-edit-body").innerHTML = `
    <div class="row" style="margin-bottom:16px">${avatar(m.name, "lg")}<div><b>${esc(m.pth_name)}</b><div class="hint">${m.index_name ? esc(m.index_name) : "χωρίς .index"}</div></div></div>
    <label class="f"><span>Όνομα</span><input type="text" id="ed-name" value="${esc(m.name)}"></label>
    <label class="f" style="margin-top:12px"><span>Σημειώσεις</span><input type="text" id="ed-notes" value="${esc(m.notes || "")}" placeholder="π.χ. γυναικεία, για τραγούδι"></label>
    <label class="f" style="margin-top:12px"><span>Προεπιλεγμένος τόνος <output id="ed-pitch-o">${m.pitch || 0}</output></span><input type="range" id="ed-pitch" min="-24" max="24" value="${m.pitch || 0}"></label>
    <div class="row" style="margin-top:16px"><button class="btn sm" id="ed-index">${m.index_name ? "Αλλαγή .index" : "Πρόσθεσε .index"}</button><span class="hint">ταιριάζει με αυτό το .pth</span></div>
    <div class="row" style="margin-top:22px"><button class="btn go" id="ed-save" style="padding:9px 20px;font-size:15px">Αποθήκευση</button><span style="flex:1"></span><button class="btn danger" id="ed-del">Διαγραφή φωνής</button></div>`;
  $("#ed-pitch").oninput = (e) => $("#ed-pitch-o").textContent = e.target.value;
  $("#ed-save").onclick = (e) => act(e.target, async () => {
    const r = await api(`/api/models/${encodeURIComponent(id)}`, { method: "PATCH", json: { name: $("#ed-name").value, notes: $("#ed-notes").value, pitch: +$("#ed-pitch").value } });
    if (S.voice === id) S.voice = r.id, localStorage.setItem("voice", r.id);
    await loadModels(); d.close(); toast("Αποθηκεύτηκε", "ok");
  });
  $("#ed-del").onclick = (e) => act(e.target, async () => {
    if (!confirm(`Να σβηστεί η φωνή «${m.name}»; Τα αρχεία .pth και .index θα διαγραφούν.`)) return;
    await api(`/api/models/${encodeURIComponent(id)}`, { method: "DELETE" });
    await loadModels(); d.close(); toast("Η φωνή διαγράφηκε");
  });
  $("#ed-index").onclick = () => pickFiles(".index", false, async (files) => {
    await act(null, async () => { toast("Ανέβασμα .index…"); const st = await stage(files[0]); await api(`/api/models/${encodeURIComponent(id)}/index-staged`, { json: st }); await loadModels(); d.close(); toast("Το .index μπήκε", "ok"); });
  });
  d.showModal();
}
function renderRefs() {
  const box = $("#refs"); if (!box) return;
  if (!S.refs.length) { box.innerHTML = '<p class="hint">Δεν έχεις ακόμα δείγματα. Με ένα δείγμα και τη μηχανή Seed-VC παίρνεις μια φωνή αμέσως.</p>'; return; }
  box.innerHTML = `<div class="refs">${S.refs.map((r) => `<div class="ref ${`ref:${r.id}` === S.voice ? "sel" : ""}" data-id="${esc(r.id)}">${avatar(r.name, "ring")}
    <div><div class="nm" style="font-weight:650">${esc(r.name)}</div><div class="hint">${fmtSecs(r.seconds)}${r.isolated ? " · χωρίς μουσική" : ""}</div></div>
    <audio controls preload="none" src="${encodeURI(r.url)}"></audio>
    <div class="acts row" style="gap:6px"><button class="btn sm ${`ref:${r.id}` === S.voice ? "" : "go"}" data-a="use" style="${`ref:${r.id}` === S.voice ? "" : "padding:5px 12px;font-size:13.5px"}">${`ref:${r.id}` === S.voice ? "Επιλεγμένο" : "Χρήση"}</button><button class="btn sm ghost" data-a="ren">Μετονομασία</button><button class="btn sm ghost danger" data-a="del">Σβήσε</button></div></div>`).join("")}</div>`;
  $$(".ref", box).forEach((row) => {
    const id = row.dataset.id, r = S.refs.find((x) => x.id === id);
    $$("[data-a]", row).forEach((b) => b.onclick = () => act(b, async () => {
      if (b.dataset.a === "use") { setVoice(`ref:${id}`); toast(`Επιλέχθηκε το δείγμα «${r.name}»`, "ok"); }
      if (b.dataset.a === "ren") { const n = prompt("Νέο όνομα:", r.name); if (n) { const x = await api(`/api/references/${encodeURIComponent(id)}`, { method: "PATCH", json: { name: n } }); if (S.voice === `ref:${id}`) setVoice(`ref:${x.id}`, true); await loadModels(); } }
      if (b.dataset.a === "del") { if (!confirm(`Να σβηστεί το δείγμα «${r.name}»;`)) return; await api(`/api/references/${encodeURIComponent(id)}`, { method: "DELETE" }); await loadModels(); }
    }));
  });
}
async function addReference(files) {
  const f = files[0]; if (!f) return;
  await act(null, async () => {
    toast(`Ανέβασμα ${f.name}…`);
    const up = await uploadFile(f, () => {});
    await submitJob(null, "/api/references", { file: up.id, name: f.name.replace(/\.[^.]+$/, ""), isolate: $("#ref-isolate").checked, dereverb: $("#ref-dereverb").checked, start: +$("#ref-start").value || 0, end: +$("#ref-end").value || 0 });
  });
}
async function loadEngines() {
  S.engines = await api("/api/engines").catch(() => S.engines);
  renderEngines(); renderEngineChoice(); renderVoicePicks();
}
function renderEngines() {
  const box = $("#engines"); if (!box) return;
  const jobOf = (id) => [...S.jobs.values()].find((j) => j.kind === "engine-install" && j.params && j.params.engine === id && ["queued", "running"].includes(j.status));
  box.innerHTML = `<div class="engine"><div><h3>RVC <span class="tag ok">πάντα έτοιμο</span></h3><p>Οι φωνές .pth που εκπαιδεύεις. Η πιο γρήγορη μηχανή και η μόνη για live.</p>${guideHtml("rvc")}</div><div class="side"></div></div>` + S.engines.map((e) => {
    const j = jobOf(e.id);
    const state = j ? `<span class="tag run">${esc(j.stage || "εγκατάσταση…")}</span>` : e.installed ? `<span class="tag ok">εγκατεστημένο</span>${e.outdated ? ' <span class="tag">υπάρχει νεότερη έκδοση</span>' : ""}` : "";
    return `<div class="engine"><div><h3>${esc(e.name)} ${state}</h3><p>${esc(e.desc)}</p>
      <div class="facts"><span><b>Για:</b> ${e.good_for.map((g) => g === "song" ? "τραγούδι" : "ομιλία").join(", ")}</span><span><b>Χώρος:</b> ${esc(e.size)}</span><span><b>Κάρτα:</b> ${esc(e.vram)}</span><span><b>Άδεια:</b> ${esc(e.license)}</span></div>${guideHtml(e.id)}</div>
      <div class="side">${j ? "" : e.installed ? `${e.outdated ? `<button class="btn sm" data-inst="${e.id}">Ενημέρωση</button>` : ""}<button class="btn sm ghost danger" data-un="${e.id}">Απεγκατάσταση</button>` : `<button class="btn go" data-inst="${e.id}" style="padding:9px 18px;font-size:14.5px">Εγκατάσταση</button>`}</div></div>`;
  }).join("");
  $$("[data-inst]", box).forEach((b) => b.onclick = () => submitJob(b, `/api/engines/${b.dataset.inst}/install`, {}).then(() => setTimeout(renderEngines, 300)));
  $$("[data-un]", box).forEach((b) => b.onclick = () => act(b, async () => { if (!confirm("Να σβηστεί η μηχανή και τα μοντέλα της; Τα δείγματά σου μένουν.")) return; await api(`/api/engines/${b.dataset.un}`, { method: "DELETE" }); loadEngines(); }));
}
const ENGINE_GUIDE = {
  rvc: {
    steps: ["Πρόσθεσε τη φωνή στις Φωνές: .pth μαζί με το .index του (ή .zip).", "Πάτα «Χρήση» στη φωνή.",
      "Μετατροπή: ρίξε το αρχείο, διάλεξε «Φωνή / ομιλία» ή «Τραγούδι με μουσική».",
      "Τόνος: +12 άντρας → γυναίκα, −12 το ανάποδο, 0 για ίδιο φύλο. Πάτα «Μετάτρεψε».",
      "Για live: σελίδα Live, διάλεξε μικρόφωνο και έξοδο, πάτα ▶."],
    tips: ["Ομοιότητα (index) 0.5–0.75. Αν «τρίζει» ή ακούγεται μεταλλική, κατέβασέ τη.",
      "Προστασία συμφώνων 0.33. Πιο χαμηλά αλλάζει πιο έντονα, πιο ψηλά κρατά καθαρά τα σ, τ, κ.",
      "Αλγόριθμος pitch: rmvpe για σχεδόν όλα· crepe αν χαλάει σε πολύ ψηλές νότες.",
      "Βάλε στη φωνή «προεπιλεγμένο τόνο» από την Επεξεργασία, για να μπαίνει μόνος του."],
  },
  seedvc: {
    steps: ["Φτιάξε δείγμα στις Φωνές: ρίξε 10–30″ καθαρής φωνής (τσέκαρε «Έχει μουσική» αν χρειάζεται).",
      "Στη Μετατροπή διάλεξε το δείγμα από το κουμπί φωνής και μηχανή Seed-VC.",
      "Ομιλία: άφησε «Αυτόματος τόνος» ανοιχτό. Τραγούδι: διάλεξε «Τραγούδι με μουσική» ή τσέκαρε «Είναι τραγούδι».",
      "Πάτα «Μετάτρεψε». Η πρώτη φορά αργεί λίγο γιατί φορτώνει τη μηχανή στην κάρτα."],
    tips: ["Βήματα 25 για ομιλία, 30–50 για τραγούδι (πιο αργά, καλύτερα).",
      "CFG 0.7. Στο 0 γίνεται ~1,5× πιο γρήγορο με ελάχιστη διαφορά.",
      "Σε τραγούδι ο αυτόματος τόνος κλείνει μόνος του για να μη χαλάει η μελωδία· αν το δείγμα είναι άλλου φύλου, βάλε ±12 με το χέρι.",
      "Χρησιμοποιεί έως 25″ από το δείγμα."],
  },
  vevo2: {
    steps: ["Φτιάξε δείγμα στις Φωνές (10–30″, ίδιο ύφος με αυτό που θες να βγει).",
      "Στη Μετατροπή διάλεξε το δείγμα και μηχανή Vevo2.",
      "Ρύθμισε «Πόσο από το δείγμα»: στη 3050 έως 12–15″, σε κάρτα 24 GB έως 30–45″.",
      "Πάτα «Μετάτρεψε». Είναι η πιο αργή μηχανή: μεγάλα αρχεία τα κόβει σε κομμάτια 20″ μόνο του."],
    tips: ["Κρατά πιο πιστά ρυθμό, ύφος και συναίσθημα από τις άλλες.",
      "Βήματα 32· με 16–20 πάει διπλάσια ταχύτητα με λίγη απώλεια.",
      "Αυτόματος τόνος: ανοιχτός για ομιλία. Αν βάλεις τόνο με το χέρι, μετράει εκείνος.",
      "«Δεν φτάνει η μνήμη» = μίκρυνε το «Πόσο από το δείγμα».",
      "Μόνο για μη εμπορική χρήση (άδεια των μοντέλων)."],
  },
  soulx: {
    steps: ["Φτιάξε δείγμα στις Φωνές με τραγούδι του ανθρώπου (10–30″, χωρίς μουσική: τσέκαρε «Έχει μουσική»).",
      "Στη Μετατροπή διάλεξε το δείγμα, μηχανή SoulX-Singer και «Τραγούδι με μουσική».",
      "Ρίξε το τραγούδι και πάτα «Μετάτρεψε»: χωρίζει φωνή/μουσική, αλλάζει τη φωνή και τα ξαναενώνει."],
    tips: ["Μόνο για τραγούδι· για ομιλία πάρε Seed-VC ή Vevo2.",
      "Αυτόματος τόνος: φέρνει τη μελωδία στο ύψος του δείγματος. Κλείσ' τον και βάλε τόνο με το χέρι αν θες ακριβή τονικότητα.",
      "Βήματα 32 και CFG 3 είναι οι προεπιλογές του.",
      "Έχει εκπαιδευτεί κυρίως σε κινέζικα/αγγλικά: στα ελληνικά σύγκρινέ το με το Seed-VC."],
  },
};
function guideHtml(id, open) {
  const g = ENGINE_GUIDE[id]; if (!g) return "";
  return `<details class="adv guide"${open ? " open" : ""}><summary>Πώς παίζει</summary>
    <ol>${g.steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol>
    <div class="hint" style="margin-top:8px">Συμβουλές</div><ul>${g.tips.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></details>`;
}
const ENGINE_HINTS = {
  seedvc: "Γρήγορο και ισορροπημένο. Για ομιλία και τραγούδι. Καλό ξεκίνημα.",
  vevo2: "Κρατά πιο πιστά το ύφος και το συναίσθημα. Πιο αργό, θέλει περισσότερη κάρτα.",
  soulx: "Μόνο για τραγούδι. Εκπαιδευμένο κυρίως σε κινέζικα/αγγλικά: στα ελληνικά δοκίμασέ το και σύγκρινε.",
};
function renderConvGuide() {
  const box = $("#conv-guide"); if (!box) return;
  const id = isRef() ? S.engine : "rvc";
  if (box.dataset.id === id) return;
  box.dataset.id = id;
  box.innerHTML = guideHtml(id).replace("<summary>Πώς παίζει</summary>", `<summary>Πώς παίζει το ${esc(id === "rvc" ? "RVC" : engineName(id))}</summary>`);
}
function renderEngineChoice() {
  renderConvGuide();
  const blk = $("#conv-engine-block"); if (!blk) return;
  blk.style.display = isRef() ? "" : "none";
  $$('[data-opts="conv"], [data-opts="tts"]').forEach((e) => e.style.display = isRef() ? "none" : "");
  if (!isRef()) return;
  const list = S.engines.length ? S.engines : [{ id: "seedvc", name: "Seed-VC" }, { id: "vevo2", name: "Vevo2" }, { id: "soulx", name: "SoulX-Singer" }];
  $("#conv-engine").innerHTML = list.map((e) => `<button data-v="${e.id}" class="${e.id === S.engine ? "on" : ""}">${esc(e.name)}${e.installed === false ? '<span class="tag">δεν υπάρχει</span>' : ""}</button>`).join("");
  $$("#conv-engine button").forEach((b) => b.onclick = () => { S.engine = b.dataset.v; localStorage.setItem("engine", S.engine); renderEngineChoice(); renderVoicePicks(); renderConvGuide(); });
  const e = list.find((x) => x.id === S.engine);
  $("#conv-engine-hint").innerHTML = esc(ENGINE_HINTS[S.engine] || "") + (e && e.installed === false ? ` <a href="#engines">Εγκατάστησέ το από τις Μηχανές.</a>` : "");
  $("#zs-ref-wrap").style.display = S.engine === "vevo2" ? "" : "none";
  $("#zs-singing-wrap").style.display = S.engine === "soulx" ? "none" : "";
  const def = { seedvc: [25, 0.7], vevo2: [32, 0], soulx: [32, 3] }[S.engine] || [30, 0.7];
  if (S.zsEngineShown !== S.engine) { $("#zs-steps").value = def[0]; $("#zs-cfg").value = def[1]; $("#zs-steps").dispatchEvent(new Event("input")); $("#zs-cfg").dispatchEvent(new Event("input")); S.zsEngineShown = S.engine; }
  $("#zs-cfg").closest("label").style.display = S.engine === "vevo2" ? "none" : "";
}
function zsOptions(singing) {
  return { steps: +$("#zs-steps").value, cfg: +$("#zs-cfg").value, ref_seconds: S.engine === "vevo2" ? +$("#zs-ref").value : undefined,
    auto_pitch: $("#zs-auto").checked, singing: singing || $("#zs-singing").checked };
}
function targetBody() {
  const v = currentVoice();
  if (!v) throw new Error("Διάλεξε πρώτα φωνή ή δείγμα.");
  return isRef() ? { reference: v.id, engine: S.engine } : { model: v.id };
}

async function importModels(files, name) {
  if (!files.length) return;
  const drop = $("#drop-models"), label = drop.innerHTML;
  await act(null, async () => {
    const staged = [];
    try {
      for (const [i, f] of files.entries()) {
        staged.push(await stage(f, (p) => { drop.innerHTML = `<b>Ανέβασμα ${i + 1}/${files.length}: ${esc(f.name)}</b><br>${Math.round(p * 100)}%`; }));
      }
    } finally { drop.innerHTML = label; }
    const r = await api("/api/models/import-staged", { json: { files: staged, name: name || "" } });
    r.warnings.forEach((w) => toast(w, "bad"));
    if (r.added.length) { toast(`Μπήκαν: ${r.added.map((m) => m.name).join(", ")}`, "ok"); await loadModels(); if (r.added.length === 1) setVoice(r.added[0].id); }
    return r;
  });
}
const UP = { pth: null, index: null };
function renderUpForm() {
  $("#up-pth").classList.toggle("picked", !!UP.pth);
  $("#up-index").classList.toggle("picked", !!UP.index);
  $("#up-pth span").textContent = UP.pth ? `✓ ${UP.pth.name}` : "Μοντέλο .pth";
  $("#up-index span").textContent = UP.index ? `✓ ${UP.index.name}` : ".index (προαιρετικό)";
  $("#up-go").disabled = !UP.pth;
  $("#up-sel").textContent = !UP.pth ? "Διάλεξε το .pth της φωνής και, αν το έχεις, το .index της."
    : `${fmtSize(UP.pth.size)}${UP.index ? ` + .index ${fmtSize(UP.index.size)}` : " · χωρίς .index (δουλεύει, απλώς μοιάζει λίγο λιγότερο)"}`;
}
function initUpForm() {
  $("#up-pth").onclick = () => pickFiles(".pth,.zip", false, (f) => {
    UP.pth = f[0] || null;
    if (UP.pth && !$("#up-name").value) $("#up-name").value = UP.pth.name.replace(/\.(pth|zip)$/i, "").replace(/_\d+e_\d+s$/, "");
    renderUpForm();
  });
  $("#up-index").onclick = () => pickFiles(".index", false, (f) => { UP.index = f[0] || null; renderUpForm(); });
  $("#up-go").onclick = (e) => act(e.currentTarget, async () => {
    const files = [UP.pth, UP.index].filter(Boolean);
    const r = await importModels(files, $("#up-name").value.trim());
    if (r && r.added.length) { UP.pth = UP.index = null; $("#up-name").value = ""; renderUpForm(); }
  });
  renderUpForm();
}

/* ------------------------------------------------------------------ αρχεία */
function pickFiles(accept, multiple, cb) {
  const inp = $("#in-generic");
  inp.accept = accept; inp.multiple = multiple; inp.value = "";
  inp.onchange = () => cb([...inp.files]);
  inp.click();
}
function bindDrop(el, onFiles, accept) {
  el.onclick = () => pickFiles(accept || "audio/*,video/*,.wav,.mp3,.flac,.m4a,.ogg,.opus,.aac,.mp4,.mkv,.webm,.mov,.zip", true, onFiles);
  el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el.onclick(); } };
  el.ondragover = (e) => { e.preventDefault(); el.classList.add("over"); };
  el.ondragleave = () => el.classList.remove("over");
  el.ondrop = (e) => { e.preventDefault(); el.classList.remove("over"); onFiles([...e.dataTransfer.files]); };
}
const CHUNK = 32 * 1024 * 1024;
function rid() { return [...crypto.getRandomValues(new Uint8Array(8))].map((b) => b.toString(16).padStart(2, "0")).join(""); }
function putChunk(uid, offset, blob, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("POST", `/api/chunk/${uid}?offset=${offset}`);
    x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded);
    x.onload = () => x.status < 300 ? resolve() : reject(new Error(`Ανέβασμα: σφάλμα ${x.status}`));
    x.onerror = () => reject(new Error("Το ανέβασμα διακόπηκε."));
    x.send(blob);
  });
}
async function stage(file, onProgress = () => {}) {
  const uid = rid();
  for (let off = 0; off < file.size || off === 0; off += CHUNK) {
    let tries = 0;
    for (;;) {
      try { await putChunk(uid, off, file.slice(off, off + CHUNK), (n) => onProgress((off + n) / Math.max(1, file.size))); break; }
      catch (e) { if (++tries >= 3) throw e; await new Promise((r) => setTimeout(r, 1500)); }
    }
    if (file.size === 0) break;
  }
  return { uid, name: file.name };
}
function uploadFile(file, onProgress) {
  return stage(file, onProgress).then((st) => api("/api/upload/finish", { json: st }));
}
function _oldUploadFile(file, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    const fd = new FormData(); fd.append("files", file);
    x.open("POST", "/api/upload");
    x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => { try { const d = JSON.parse(x.responseText); x.status < 300 ? resolve(d[0]) : reject(new Error(d.detail)); } catch (e) { reject(e); } };
    x.onerror = () => reject(new Error("Το ανέβασμα απέτυχε."));
    x.send(fd);
  });
}
function tooBig(files) { return files; }
function addFiles(key, files) {
  S.files[key] = S.files[key] || [];
  for (const f of tooBig(files)) {
    const item = { name: f.name, size: f.size, progress: 0, id: null };
    S.files[key].push(item);
    uploadFile(f, (p) => { item.progress = p; renderFiles(key); })
      .then((r) => { Object.assign(item, r); renderFiles(key); })
      .catch((e) => { toast(`${f.name}: ${e.message}`, "bad"); S.files[key] = S.files[key].filter((x) => x !== item); renderFiles(key); });
  }
  renderFiles(key);
}
function renderFiles(key) {
  const box = $(`[data-files="${key}"]`); if (!box) return;
  box.innerHTML = (S.files[key] || []).map((f, i) => `<div class="file ${f.id ? "" : "up"}"><span class="n">${esc(f.name)}</span><span class="m">${f.id ? (fmtSecs(f.duration) || fmtSize(f.size)) : `${Math.round(f.progress * 100)}%`}</span><button class="x" data-i="${i}" aria-label="Αφαίρεση">×</button></div>`).join("");
  $$(".x", box).forEach((b) => b.onclick = () => { S.files[key].splice(+b.dataset.i, 1); renderFiles(key); });
}
const readyFiles = (key) => {
  const list = S.files[key] || [];
  if (list.some((f) => !f.id)) throw new Error("Περίμενε να τελειώσει το ανέβασμα.");
  if (!list.length) throw new Error("Ανέβασε πρώτα αρχείο.");
  return list.map((f) => f.id);
};

/* ------------------------------------------------------------------ τόνος & επιλογές */
function buildPitch(key, onChange) {
  const el = $(`[data-pitch="${key}"]`);
  el.innerHTML = `<div class="pitch">
    <div class="row"><span class="big" data-pv>0</span><span class="hint" data-pd>ίδιος τόνος</span><span style="flex:1"></span>
      <div class="presets"><button class="btn sm" data-p="-12">Γυναίκα → άντρας</button><button class="btn sm" data-p="0">0</button><button class="btn sm" data-p="12">Άντρας → γυναίκα</button></div></div>
    <input type="range" min="-24" max="24" step="1" value="0" data-pr aria-label="Τόνος σε ημιτόνια">
    <div class="scale"><span>−24</span><span>−12</span><span>0</span><span>+12</span><span>+24</span></div></div>`;
  const r = $("[data-pr]", el);
  r.oninput = () => { setPitch(key, +r.value); onChange && onChange(+r.value); };
  $$("[data-p]", el).forEach((b) => b.onclick = () => { setPitch(key, +b.dataset.p); onChange && onChange(+b.dataset.p); });
  setPitch(key, 0);
}
function setPitch(key, v) {
  S.pitch[key] = v;
  const el = $(`[data-pitch="${key}"]`); if (!el) return;
  $("[data-pr]", el).value = v;
  $("[data-pv]", el).textContent = v > 0 ? `+${v}` : `${v}`;
  $("[data-pd]", el).textContent = v === 0 ? "ίδιος τόνος" : `${Math.abs(v)} ημιτόνια ${v > 0 ? "πιο ψηλά" : "πιο χαμηλά"}${Math.abs(v) === 12 ? " (μία οκτάβα)" : ""}`;
}
function buildOpts(key) {
  const el = $(`[data-opts="${key}"]`); if (!el) return;
  const s = S.state.settings;
  const f0 = S.state.choices.f0.map((x) => `<option ${x === s.f0_method ? "selected" : ""}>${x}</option>`).join("");
  const emb = ['<option value="">Αυτόματο (από τη φωνή)</option>', ...S.state.choices.embedders.map((x) => `<option>${x}</option>`)].join("");
  const fmts = S.state.choices.formats.map((x) => `<option ${x === s.export_format ? "selected" : ""}>${x}</option>`).join("");
  el.innerHTML = `<details class="adv"><summary>Ρυθμίσεις ποιότητας</summary>
    <div class="grid3">
      <label class="f"><span>Ομοιότητα (index) <output data-for="${key}-index"></output></span><input type="range" id="${key}-index" min="0" max="1" step="0.05" value="${s.index_rate}"></label>
      <label class="f"><span>Προστασία συμφώνων <output data-for="${key}-protect"></output></span><input type="range" id="${key}-protect" min="0" max="0.5" step="0.01" value="${s.protect}"></label>
      <label class="f"><span>Ένταση από αρχικό (envelope) <output data-for="${key}-env"></output></span><input type="range" id="${key}-env" min="0" max="1" step="0.05" value="${s.volume_envelope}"></label>
      <label class="f"><span>Αλγόριθμος pitch</span><select id="${key}-f0">${f0}</select></label>
      <label class="f"><span>Embedder</span><select id="${key}-emb">${emb}</select></label>
      <label class="f"><span>Μορφή αρχείου</span><select id="${key}-fmt">${fmts}</select></label>
      <label class="f"><span>Καθαρισμός εξόδου</span><select id="${key}-clean"><option value="off">Κανένας</option><option value="light">Ελαφρύς (ffmpeg)</option><option value="speech">Ομιλία (DeepFilterNet)</option></select></label>
      <label class="f"><span>Speaker ID</span><input type="number" id="${key}-sid" value="0" min="0"></label>
    </div>
    <div class="grid2" style="margin-top:14px">
      <label class="check"><input type="checkbox" id="${key}-autotune"><span>Autotune<small>Κολλάει τις νότες στον πιο κοντινό τόνο. Για τραγούδι.</small></span></label>
      <label class="check"><input type="checkbox" id="${key}-proposed"><span>Αυτόματος τόνος<small>Υπολογίζει μόνο του πόσο να ανέβει/κατέβει η φωνή.</small></span></label>
      <label class="check"><input type="checkbox" id="${key}-formant"><span>Formant shifting<small>Αλλάζει τη «χροιά» (πιο λεπτή ή πιο βαριά).</small></span></label>
      <label class="f"><span>Χροιά (formant) <output data-for="${key}-timbre"></output></span><input type="range" id="${key}-timbre" min="0.5" max="2" step="0.05" value="1"></label>
    </div></details>`;
  bindOutputs(el);
}
function readOpts(key) {
  const v = (id) => $(`#${key}-${id}`);
  return {
    pitch: S.pitch[key] || 0, index_rate: +v("index").value, protect: +v("protect").value, volume_envelope: +v("env").value,
    f0_method: v("f0").value, embedder_model: v("emb").value || undefined, export_format: v("fmt").value,
    cleanup_mode: v("clean").value, sid: +v("sid").value || 0, autotune: v("autotune").checked,
    proposed_pitch: v("proposed").checked, formant_shifting: v("formant").checked,
    formant_qfrency: +v("timbre").value, formant_timbre: +v("timbre").value,
  };
}
function bindOutputs(root = document) {
  $$("output[data-for]", root).forEach((o) => {
    const inp = document.getElementById(o.dataset.for); if (!inp) return;
    const upd = () => { o.textContent = inp.value; };
    inp.addEventListener("input", upd); upd();
  });
}
function needVoice() {
  const m = currentVoice();
  if (!m) throw new Error("Διάλεξε πρώτα φωνή.");
  return m;
}

/* ------------------------------------------------------------------ εργασίες */
async function pollJobs(force) {
  try {
    const list = await api(`/api/jobs?since=${force ? 0 : S.lastJobPoll}`);
    S.lastJobPoll = Date.now() / 1000 - 5;
    let changed = false, finishedModel = false;
    for (const j of list) {
      const old = S.jobs.get(j.id);
      if (!old || old.updated !== j.updated) changed = true;
      if (old && old.status !== j.status && j.status === "done") {
        if (["download", "blend", "train", "reference"].includes(j.kind)) finishedModel = true;
        if (j.kind === "reference" && j.result && j.result.reference) setTimeout(() => setVoice(`ref:${j.result.reference}`), 400);
        if (j.kind === "engine-install") { loadEngines(); toast(`${j.title}: έτοιμο`, "ok"); }
        if (j.kind === "setup") loadState();
        if (document.hidden && j.outputs.length) document.title = "✓ Αντίλαλος";
      }
      if (old && old.status !== j.status && j.status === "error" && j.kind !== "setup") toast(`${j.title}: ${j.error}`, "bad");
      S.jobs.set(j.id, j);
    }
    if (changed) { renderJobs(); renderSetupBanner(); if (S.page === "engines") renderEngines(); }
    if (finishedModel) { loadModels(); if (S.page === "train") loadTraining(); }
    if (S.page === "train" && list.some((j) => j.kind === "train")) loadTraining(true);
  } catch (e) { /* server εκτός: ξαναδοκιμάζει */ }
}
function renderJobs() {
  const list = [...S.jobs.values()].sort((a, b) => b.created - a.created).slice(0, 60);
  const box = $("#jobs-list");
  const active = list.filter((j) => ["queued", "running"].includes(j.status)).length;
  $("#jobs-badge").textContent = active ? `(${active})` : "";
  if (!list.length) { box.innerHTML = '<p class="jobs-empty">Ό,τι φτιάχνεις εμφανίζεται εδώ, με player για να το ακούσεις.</p>'; return; }
  const existing = new Map($$(".job", box).map((e) => [e.dataset.id, e]));
  box.innerHTML = "";
  for (const j of list) {
    let el = existing.get(j.id);
    if (!el || el.dataset.updated !== String(j.updated) || el.dataset.logs !== String(S.logsOpen.has(j.id))) el = jobEl(j);
    box.append(el);
  }
}
function jobEl(j) {
  const el = document.createElement("div");
  el.className = `job ${j.status}`; el.dataset.id = j.id; el.dataset.updated = j.updated; el.dataset.logs = S.logsOpen.has(j.id);
  const running = ["queued", "running"].includes(j.status);
  const st = j.status === "error" ? j.error : j.status === "cancelled" ? "Ακυρώθηκε" : j.status === "done" ? doneText(j) : j.stage;
  const pct = j.progress != null ? Math.round(j.progress * 100) : null;
  el.innerHTML = `<div class="t"><b>${esc(j.title)}</b>
      ${running ? '<button class="icon" data-a="cancel" title="Ακύρωση" aria-label="Ακύρωση">■</button>' : '<button class="icon" data-a="del" title="Αφαίρεση" aria-label="Αφαίρεση">×</button>'}</div>
    <div class="st">${esc(st)}</div>
    ${running ? `<div class="bar ${pct == null || j.status === "queued" ? "ind" : ""}"><i style="width:${pct || 0}%"></i></div>` : ""}
    <div class="outs">${(j.outputs || []).map((o) => `<div class="out"><div class="l"><span>${esc(o.label)}</span><a href="/files/${encodeURI(o.path)}?download=true" download>Λήψη</a></div><audio controls preload="none" src="/files/${encodeURI(o.path)}"></audio></div>`).join("")}</div>
    ${(j.log || []).length ? `<button class="icon" data-a="log" style="font-size:12.5px;margin-top:8px">${S.logsOpen.has(j.id) ? "Κρύψε λεπτομέρειες" : "Λεπτομέρειες"}</button>` : ""}
    ${S.logsOpen.has(j.id) ? `<pre>${esc((j.log || []).join("\n"))}</pre>` : ""}`;
  $$("[data-a]", el).forEach((b) => b.onclick = () => {
    if (b.dataset.a === "cancel") api(`/api/jobs/${j.id}/cancel`, { method: "POST" }).then(() => pollJobs(true));
    if (b.dataset.a === "del") { api(`/api/jobs/${j.id}`, { method: "DELETE" }); S.jobs.delete(j.id); renderJobs(); }
    if (b.dataset.a === "log") { S.logsOpen.has(j.id) ? S.logsOpen.delete(j.id) : S.logsOpen.add(j.id); el.replaceWith(jobEl(j)); }
  });
  const pre = $("pre", el); if (pre) setTimeout(() => pre.scrollTop = pre.scrollHeight);
  return el;
}
function doneText(j) {
  const secs = j.finished && j.started ? j.finished - j.started : 0;
  return `Έτοιμο${secs ? ` σε ${fmtSecs(secs)}` : ""}`;
}
async function submitJob(btn, path, body) {
  return act(btn, async () => {
    const j = await api(path, { json: body });
    S.jobs.set(j.id, j); renderJobs();
    if (window.innerWidth <= 1250) $("#jobs").classList.add("open");
    toast("Ξεκίνησε", "ok");
    return j;
  });
}

/* ------------------------------------------------------------------ μετατροπή */
let convMode = "voice";
function setConvMode(m) {
  convMode = m;
  $$("#conv-mode button").forEach((b) => b.classList.toggle("on", b.dataset.v === m));
  $("#song-opts").style.display = m === "song" ? "" : "none";
  if (!$("#zs-auto").dataset.touched) $("#zs-auto").checked = m !== "song";   // στο τραγούδι κρατάμε τη μελωδία όπως είναι
  $("#voice-opts").style.display = m === "song" ? "none" : "";
  $("#conv-mode-hint").textContent = m === "song"
    ? "Χωρίζει πρώτα φωνή και μουσική, αλλάζει μόνο τη φωνή και τα ξαναενώνει. Βγάζει το τελικό τραγούδι και τα κομμάτια χωριστά."
    : "Για καθαρή φωνή χωρίς μουσική: ηχογραφήσεις, ομιλία, a cappella.";
}
function initConvert() {
  $$("#conv-mode button").forEach((b) => b.onclick = () => setConvMode(b.dataset.v));
  setConvMode("voice");
  bindDrop($('[data-drop="conv"]'), (f) => addFiles("conv", f));
  buildPitch("conv"); buildOpts("conv");
  $("#zs-auto").addEventListener("change", () => { $("#zs-auto").dataset.touched = "1"; });
  $("#conv-go").onclick = (e) => act(null, async () => {
    const tgt = targetBody();
    const files = readyFiles("conv");
    const o = isRef() ? { ...readOpts("conv"), ...zsOptions(convMode === "song") } : readOpts("conv");
    if (isRef() && S.engine === "soulx" && convMode !== "song" && !confirm("Το SoulX-Singer είναι φτιαγμένο για τραγούδι. Να συνεχίσω με ομιλία;")) return;
    if (convMode === "song") Object.assign(o, { shift_instrumental: $("#song-shift").checked, karaoke: $("#song-karaoke").checked, dereverb: $("#song-dereverb").checked, keep_original_vocals: $("#song-keep").checked, vocals_gain: +$("#g-voc").value, inst_gain: +$("#g-inst").value, backing_gain: +$("#g-back").value });
    else Object.assign(o, { dereverb: $("#conv-dereverb").checked, denoise: $("#conv-denoise").checked });
    await submitJob(e.target, "/api/convert", { files, ...tgt, mode: convMode, options: o });
    S.files.conv = []; renderFiles("conv");
  });
}

/* ------------------------------------------------------------------ live */
function liveParams() {
  return {
    f0_up_key: S.pitch.live || 0, index_rate: +$("#lv-index").value, protect: +$("#lv-protect").value,
    input_audio_gain: +$("#lv-gain").value, output_audio_gain: +$("#lv-outgain").value, silent_threshold: +$("#lv-silence").value,
    volume_envelope: +$("#lv-env").value, vad_enabled: $("#lv-vad").checked, autotune: $("#lv-autotune").checked,
    chunk_ms: +$("#lv-chunk").value, cross_fade_overlap_size: +$("#lv-xfade").value, extra_convert_size: +$("#lv-extra").value,
    f0_method: $("#lv-f0").value, automatic_block_size: $("#lv-auto").checked,
  };
}
function saveLivePrefs() {
  const p = liveParams();
  p.mic = $("#lv-mic").value; p.sink = $("#lv-sink").value; p.mode = S.liveMode;
  p.dv_in = $("#dv-in").value; p.dv_out = $("#dv-out").value; p.dv_mon = $("#dv-mon").value;
  localStorage.setItem("live", JSON.stringify(p));
}
function loadLivePrefs() {
  let p = {};
  try { p = JSON.parse(localStorage.getItem("live") || "{}"); } catch (e) { /* */ }
  const set = (id, v) => { if (v !== undefined && $(id)) { if ($(id).type === "checkbox") $(id).checked = v; else $(id).value = v; } };
  set("#lv-index", p.index_rate); set("#lv-protect", p.protect); set("#lv-gain", p.input_audio_gain); set("#lv-outgain", p.output_audio_gain);
  set("#lv-silence", p.silent_threshold); set("#lv-env", p.volume_envelope); set("#lv-vad", p.vad_enabled); set("#lv-autotune", p.autotune);
  set("#lv-chunk", p.chunk_ms); set("#lv-xfade", p.cross_fade_overlap_size); set("#lv-extra", p.extra_convert_size); set("#lv-f0", p.f0_method); set("#lv-auto", p.automatic_block_size);
  if (p.f0_up_key) setPitch("live", p.f0_up_key);
  S.livePrefs = p;
  if (p.mode === "devices" && S.state.local) setLiveMode("devices");
}
function setLiveMode(m) {
  if (S.live) return toast("Σταμάτησε πρώτα το live.", "bad");
  S.liveMode = m;
  $$("#live-mode button").forEach((b) => b.classList.toggle("on", b.dataset.v === m));
  $("#live-io-browser").style.display = m === "browser" ? "" : "none";
  $("#live-io-devices").style.display = m === "devices" ? "" : "none";
  $("#live-sub").textContent = m === "browser"
    ? (S.state.local ? "Μιλάς στο μικρόφωνο και ακούγεσαι με την άλλη φωνή." : "Το μικρόφωνό σου πάει στο pod, μετατρέπεται στην κάρτα και γυρνάει πίσω.")
    : "Ο ήχος παίζει απευθείας από τις συσκευές των Windows, χωρίς browser. Η εφαρμογή μπορεί να μείνει κλειστή στο παρασκήνιο.";
  if (m === "devices") refreshDevDevices();
  saveLivePrefs();
}
async function refreshLiveDevices() {
  S.liveDevicesLoaded = true;
  if (!navigator.mediaDevices) { $("#lv-mic").innerHTML = "<option>Ο browser δεν δίνει μικρόφωνο (θέλει https)</option>"; return; }
  const d = await LiveClient.devices();
  const p = S.livePrefs || {};
  $("#lv-mic").innerHTML = d.inputs.map((x, i) => `<option value="${esc(x.deviceId)}">${esc(x.label || `Μικρόφωνο ${i + 1}`)}</option>`).join("") || '<option value="">Προεπιλογή</option>';
  $("#lv-sink").innerHTML = `<option value="default">Προεπιλεγμένα ηχεία / ακουστικά</option>` + (d.canSink ? d.outputs.filter((x) => x.deviceId !== "default" && x.deviceId).map((x) => `<option value="${esc(x.deviceId)}">${esc(x.label || "Έξοδος")}</option>`).join("") : "");
  if (p.mic && [...$("#lv-mic").options].some((o) => o.value === p.mic)) $("#lv-mic").value = p.mic;
  if (p.sink && [...$("#lv-sink").options].some((o) => o.value === p.sink)) $("#lv-sink").value = p.sink;
  if (!d.canSink) $("#lv-sink").title = "Ο browser σου δεν επιτρέπει επιλογή εξόδου (δουλεύει σε Chrome/Edge).";
}
async function refreshDevDevices() {
  const d = await api("/api/live/devices");
  const p = S.livePrefs || {};
  const o = (l) => l.map((x) => `<option value="${x.id}">${esc(x.name)} (${esc(x.api)})</option>`).join("");
  $("#dv-in").innerHTML = o(d.inputs); $("#dv-out").innerHTML = o(d.outputs);
  $("#dv-mon").innerHTML = '<option value="">Καμία</option>' + o(d.outputs);
  for (const [id, v] of [["#dv-in", p.dv_in], ["#dv-out", p.dv_out], ["#dv-mon", p.dv_mon]]) if (v !== undefined && [...$(id).options].some((x) => x.value === v)) $(id).value = v;
  const cable = d.outputs.find((x) => /cable input/i.test(x.name));
  if (cable && p.dv_out === undefined) $("#dv-out").value = cable.id;
}
function setLiveUI(state, detail = "") {
  const on = state !== "off";
  $("#live-go").classList.toggle("on", on);
  $("#live-go").innerHTML = on ? '<svg viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>' : '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>';
  $("#live-go").setAttribute("aria-label", on ? "Σταμάτημα live" : "Έναρξη live");
  $("#live-state").textContent = { off: "Σταματημένο", loading: "Φορτώνει…", on: "Ζωντανά" }[state];
  $("#live-detail").textContent = detail;
  $("#live-rec").disabled = state !== "on";
  $$(".live-dot").forEach((d) => d.classList.toggle("on", on));
  $("#live-msg").textContent = state === "off" ? "Πάτα το κουμπί για να ξεκινήσεις" : state === "loading" ? (detail || "Φόρτωση…") : "";
  if (state === "off") { $("#lat-ms").innerHTML = "—<small>ms</small>"; $("#lat-parts").textContent = "συνολική καθυστέρηση"; }
}
async function liveStart() {
  if (isRef()) throw new Error("Το live δουλεύει με φωνές RVC (.pth). Διάλεξε μία από το κουμπί της φωνής.");
  const m = needVoice();
  saveLivePrefs();
  setLiveUI("loading", `Φόρτωση «${m.name}»…`);
  if (S.liveMode === "devices") {
    await api("/api/live/devices/start", { json: { model: m.id, ...liveParams(), input_device: $("#dv-in").value, output_device: $("#dv-out").value, monitor_device: $("#dv-mon").value || null, exclusive: $("#dv-excl").checked } });
    S.live = { mode: "devices" };
    devPoll();
    return;
  }
  const client = new LiveClient({
    status: (msg) => setLiveUI("loading", msg),
    ready: (r) => { S.liveDetail = `${m.name} · κομμάτι ${Math.round(r.block_frame / 48)} ms · ${r.device.startsWith("cuda") ? "κάρτα" : "επεξεργαστής"}`; setLiveUI("on", S.liveDetail); },
    stats: (lat) => showLatency(lat),
    error: (msg) => { toast(msg, "bad"); liveStop(); },
    closed: () => { S.live = null; setLiveUI("off"); },
    recording: (r) => { $("#live-rec").classList.toggle("on", r.on); $("#live-rec span:last-child").textContent = r.on ? "Σταμάτημα ηχογράφησης" : "Ηχογράφηση"; if (!r.on) { loadRecordings(); toast("Η ηχογράφηση αποθηκεύτηκε", "ok"); } },
  });
  S.live = { mode: "browser", client };
  try {
    await client.start({ model: m.id, params: liveParams(), micId: $("#lv-mic").value, sinkId: $("#lv-sink").value });
    if (!S.liveDevicesLoaded || !$("#lv-mic").options[0]?.textContent) refreshLiveDevices();
    drawScope();
  } catch (e) { client.stop(); S.live = null; setLiveUI("off"); throw e; }
}
async function liveStop() {
  const l = S.live; S.live = null;
  if (!l) return setLiveUI("off");
  if (l.mode === "browser") l.client.stop();
  else await api("/api/live/devices/stop", { method: "POST" }).catch(() => {});
  $("#live-rec").classList.remove("on"); $("#live-rec span:last-child").textContent = "Ηχογράφηση";
  setLiveUI("off");
}
function liveChange(changes) {
  saveLivePrefs();
  if (!S.live) return;
  if (S.live.mode === "browser") S.live.client.update(changes);
  else if (!changes.model) api("/api/live/devices/config", { json: changes }).catch((e) => toast(e.message, "bad"));
  else toast("Για αλλαγή φωνής στις συσκευές, σταμάτα και ξεκίνα ξανά.");
}
function showLatency(l) {
  $("#lat-ms").innerHTML = `${Math.round(l.total)}<small>ms</small>`;
  $("#lat-parts").textContent = `κομμάτι ${Math.round(l.block)} · δίκτυο+κάρτα ${Math.round(l.rtt)} (κάρτα ${Math.round(l.server)}) · buffer ${Math.round(l.buffer)}`;
  const slow = l.server > l.block * 0.9;
  if (slow) $("#live-detail").textContent = "Η κάρτα δεν προλαβαίνει: μεγάλωσε το μέγεθος κομματιού.";
  else if (S.liveDetail) $("#live-detail").textContent = S.liveDetail;
}
async function devPoll() {
  while (S.live && S.live.mode === "devices") {
    try {
      const s = await api("/api/live/status");
      if (s.error) { toast(s.error, "bad"); await liveStop(); break; }
      if (s.mode !== "devices") { await liveStop(); break; }
      if (s.loading) setLiveUI("loading", `Φόρτωση «${s.model || ""}»…`);
      else {
        setLiveUI("on", `${s.model} · συσκευές Windows`);
        $("#lat-ms").innerHTML = `${Math.round(s.latency + +$("#lv-chunk").value)}<small>ms</small>`;
        $("#lat-parts").textContent = `κομμάτι ${$("#lv-chunk").value} · κάρτα ${Math.round(s.latency)}`;
        $("#mic-meter").style.width = `${Math.min(100, s.volume * 400)}%`;
        $("#live-rec").classList.toggle("on", !!s.recording);
      }
    } catch (e) { /* */ }
    await new Promise((r) => setTimeout(r, 400));
  }
}
function drawScope() {
  const cv = $("#scope"), g = cv.getContext("2d");
  const bufIn = new Float32Array(2048), bufOut = new Float32Array(2048);
  const W = cv.width, H = cv.height;
  const line = (buf, color, yOff, amp) => {
    g.beginPath();
    for (let i = 0; i < buf.length; i += 2) { const x = (i / buf.length) * W, y = yOff + buf[i] * amp; i ? g.lineTo(x, y) : g.moveTo(x, y); }
    g.strokeStyle = color; g.lineWidth = 3; g.shadowColor = color; g.shadowBlur = 14; g.stroke(); g.shadowBlur = 0;
  };
  const css = getComputedStyle(document.documentElement);
  const cin = css.getPropertyValue("--in").trim(), cout = css.getPropertyValue("--out").trim();
  const frame = () => {
    const c = S.live && S.live.mode === "browser" ? S.live.client : null;
    if (!c || !c.ctx) { g.clearRect(0, 0, W, H); return; }
    g.clearRect(0, 0, W, H);
    g.strokeStyle = "rgba(255,255,255,.06)"; g.lineWidth = 1;
    g.beginPath(); g.moveTo(0, H * 0.36); g.lineTo(W, H * 0.36); g.moveTo(0, H * 0.7); g.lineTo(W, H * 0.7); g.stroke();
    c.anIn.getFloatTimeDomainData(bufIn); c.anOut.getFloatTimeDomainData(bufOut);
    line(bufIn, cin, H * 0.36, H * 0.5);
    line(bufOut, cout, H * 0.7, H * 0.5);
    let rms = 0; for (const v of bufIn) rms += v * v; rms = Math.sqrt(rms / bufIn.length);
    $("#mic-meter").style.width = `${Math.min(100, rms * 400)}%`;
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}
function initLive() {
  buildPitch("live", (v) => liveChange({ f0_up_key: v }));
  $$("#live-mode button").forEach((b) => b.onclick = () => setLiveMode(b.dataset.v));
  const fast = { "#lv-index": "index_rate", "#lv-protect": "protect", "#lv-gain": "input_audio_gain", "#lv-outgain": "output_audio_gain", "#lv-env": "volume_envelope" };
  for (const [id, k] of Object.entries(fast)) $(id).addEventListener("change", () => liveChange({ [k]: +$(id).value }));
  $("#lv-silence").addEventListener("change", () => liveChange({ silent_threshold: +$("#lv-silence").value }));
  $("#lv-vad").onchange = () => liveChange({ vad_enabled: $("#lv-vad").checked });
  $("#lv-autotune").onchange = () => liveChange({ autotune: $("#lv-autotune").checked });
  ["#lv-chunk", "#lv-xfade", "#lv-extra", "#lv-f0", "#lv-auto", "#lv-mic", "#dv-in", "#dv-out", "#dv-mon"].forEach((id) => $(id).addEventListener("change", saveLivePrefs));
  $("#lv-f0").addEventListener("change", () => S.live && S.live.mode === "browser" && liveChange({ f0_method: $("#lv-f0").value }));
  $("#lv-sink").addEventListener("change", () => { saveLivePrefs(); if (S.live && S.live.mode === "browser") S.live.client.setSink($("#lv-sink").value).catch((e) => toast(e.message, "bad")); });
  $("#dv-refresh").onclick = () => refreshDevDevices();
  $("#live-go").onclick = (e) => act(e.currentTarget, () => S.live ? liveStop() : liveStart());
  $("#live-rec").onclick = () => {
    if (!S.live) return;
    const on = !$("#live-rec").classList.contains("on");
    if (S.live.mode === "browser") S.live.client.send({ type: on ? "record_start" : "record_stop" });
    else api("/api/live/devices/record", { json: { on } }).then(() => { $("#live-rec").classList.toggle("on", on); if (!on) setTimeout(loadRecordings, 500); });
  };
  loadLivePrefs();
  bindOutputs($('[data-page="live"]'));
  window.addEventListener("beforeunload", () => { if (S.live && S.live.mode === "browser") S.live.client.stop(); });
}
async function loadRecordings() {
  const r = await api("/api/recordings").catch(() => []);
  $("#recordings").innerHTML = r.length ? `<table class="table"><tbody>${r.map((x) => `<tr><td>${esc(x.name.replace(/^live_/, "").replace(".wav", ""))}</td><td class="hint">${fmtSecs(x.duration)}</td><td style="width:45%"><audio controls preload="none" src="/files/${encodeURI(x.path)}" style="width:100%;height:32px"></audio></td><td><a class="btn sm ghost" href="/files/${encodeURI(x.path)}?download=true">Λήψη</a> <button class="btn sm ghost danger" data-del="${esc(x.name)}">Σβήσε</button></td></tr>`).join("")}</tbody></table>`
    : '<p class="hint">Πάτα «Ηχογράφηση» ενώ τρέχει το live για να κρατήσεις τη νέα φωνή σε WAV.</p>';
  $$("[data-del]", $("#recordings")).forEach((b) => b.onclick = async () => { await api(`/api/recordings/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" }); loadRecordings(); });
}

/* ------------------------------------------------------------------ κείμενο, διαχωρισμός, εργαλεία */
async function initTts() {
  buildPitch("tts"); buildOpts("tts");
  const voices = await api("/api/tts-voices");
  $("#tts-voice").innerHTML = voices.map((v) => `<option value="${esc(v.id)}">${esc(v.id)} ${v.gender === "Female" ? "♀" : v.gender === "Male" ? "♂" : ""}</option>`).join("");
  $("#tts-voice").value = S.state.settings.tts_voice;
  $("#tts-go").onclick = (e) => act(null, async () => {
    const useRvc = $("#tts-rvc").checked;
    let tgt = useRvc ? targetBody() : {};
    if (tgt.engine === "soulx") tgt = { ...tgt, engine: "seedvc" };
    const o = isRef() ? { pitch: S.pitch.tts || 0, ...zsOptions(false), singing: false, export_format: S.state.settings.export_format } : readOpts("tts");
    await submitJob(e.target, "/api/tts", { text: $("#tts-text").value, voice: $("#tts-voice").value, rate: +$("#tts-rate").value, ...tgt, options: o });
  });
}
function initSeparate() {
  bindDrop($('[data-drop="sep"]'), (f) => addFiles("sep", f));
  $("#sep-go").onclick = (e) => act(null, async () => {
    await submitJob(e.target, "/api/separate", { files: readyFiles("sep"), model: $("#sep-model").value, export_format: $("#sep-format").value, karaoke: $("#sep-karaoke").checked, dereverb: $("#sep-dereverb").checked });
    S.files.sep = []; renderFiles("sep");
  });
}
function renderInfo() {
  const m = S.models.find((x) => x.id === $("#info-model").value);
  if (!m) { $("#info-out").innerHTML = ""; return; }
  const i = m.info || {};
  const rows = [["Αρχείο", m.pth_name], ["Index", m.index_name || "—"], ["Έκδοση", i.version], ["Sample rate", i.sample_rate && `${i.sample_rate} Hz`],
    ["Pitch (f0)", i.f0 ? "ναι" : "όχι"], ["Epochs", i.epoch], ["Steps", i.step], ["Embedder", i.embedder], ["Vocoder", i.vocoder],
    ["Ομιλητές", i.speakers], ["Δημιουργός", i.author], ["Ημερομηνία", i.created && new Date(i.created).toLocaleString("el-GR")], ["Μέγεθος", i.size && fmtSize(i.size)]];
  $("#info-out").innerHTML = rows.filter(([, v]) => v !== undefined && v !== null && v !== "").map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("") + (i.error ? `<dt>Πρόβλημα</dt><dd>${esc(i.error)}</dd>` : "");
}
function initTools() {
  const ro = () => { const r = +$("#bl-ratio").value; $("#bl-ratio-out").textContent = `${Math.round((1 - r) * 100)}% Α · ${Math.round(r * 100)}% Β`; };
  $("#bl-ratio").oninput = ro; ro();
  $("#bl-go").onclick = (e) => act(null, async () => {
    if ($("#bl-a").value === $("#bl-b").value) throw new Error("Διάλεξε δύο διαφορετικές φωνές.");
    await submitJob(e.target, "/api/blend", { a: $("#bl-a").value, b: $("#bl-b").value, ratio: +$("#bl-ratio").value, name: $("#bl-name").value });
  });
  $("#onnx-go").onclick = (e) => submitJob(e.target, "/api/onnx", { model: $("#onnx-model").value });
  $("#info-model").onchange = renderInfo;
}

/* ------------------------------------------------------------------ εκπαίδευση */
let trainLoadedAt = 0;
async function loadTraining(soft) {
  if (soft && Date.now() - trainLoadedAt < 5000) return;
  trainLoadedAt = Date.now();
  const [ds, pr] = await Promise.all([api("/api/datasets"), api("/api/train/projects")]);
  const sel = $("#tr-dataset"), cur = sel.value;
  sel.innerHTML = '<option value="">Νέο (με το όνομα της φωνής)</option>' + ds.map((d) => `<option value="${esc(d.name)}">${esc(d.name)} · ${d.files} αρχεία${d.seconds ? `, ${fmtSecs(d.seconds)}` : ""}</option>`).join("");
  if (cur && ds.some((d) => d.name === cur)) sel.value = cur;
  S.datasets = ds;
  dsInfo();
  const running = [...S.jobs.values()].find((j) => j.kind === "train" && ["queued", "running"].includes(j.status));
  $("#tr-note").textContent = running ? `Τρέχει: ${running.stage}` : "";
  $("#projects").innerHTML = pr.length ? `<table class="table"><thead><tr><th>Φωνή</th><th>Πρόοδος</th><th></th></tr></thead><tbody>${pr.map((p) => `
    <tr><td><b>${esc(p.name)}</b><div class="hint">${p.sample_rate ? `${p.sample_rate / 1000}k · ` : ""}${p.index ? "με index" : "χωρίς index"}${p.in_library ? " · στη βιβλιοθήκη" : ""}</div></td>
    <td>${p.epochs ? `${p.epochs} epochs` : p.extracted ? "έτοιμο για εκπαίδευση" : p.preprocessed ? "μισοτελειωμένο" : "—"}</td>
    <td style="text-align:right;white-space:nowrap">
      ${p.epochs ? `<button class="btn sm" data-pub="${esc(p.name)}">${p.in_library ? "Ενημέρωσε στη βιβλιοθήκη" : "Βάλε στη βιβλιοθήκη"}</button>` : ""}
      ${p.extracted ? `<button class="btn sm ghost" data-cont="${esc(p.name)}">Συνέχισε</button>` : ""}
      <button class="btn sm ghost danger" data-delp="${esc(p.name)}">Σβήσε</button></td></tr>`).join("")}</tbody></table>`
    : '<p class="hint">Δεν έχεις ξεκινήσει ακόμα εκπαίδευση.</p>';
  $$("[data-pub]").forEach((b) => b.onclick = () => act(b, async () => { const m = await api(`/api/train/${encodeURIComponent(b.dataset.pub)}/publish`, { json: {} }); await loadModels(); toast(`Η «${m.name}» είναι στη βιβλιοθήκη`, "ok"); loadTraining(); }));
  $$("[data-delp]").forEach((b) => b.onclick = () => act(b, async () => { if (!confirm(`Να σβηστούν τα αρχεία εκπαίδευσης της «${b.dataset.delp}»; (η φωνή στη βιβλιοθήκη μένει)`)) return; await api(`/api/train/${encodeURIComponent(b.dataset.delp)}`, { method: "DELETE" }); loadTraining(); }));
  $$("[data-cont]").forEach((b) => b.onclick = () => { $("#tr-name").value = b.dataset.cont; $("#tr-go").dataset.cont = b.dataset.cont; $("#tr-go").textContent = `Συνέχισε «${b.dataset.cont}»`; $("#main").scrollTop = 0; toast("Βάλε συνολικά epochs (π.χ. περισσότερα από πριν) και πάτα «Συνέχισε»."); });
}
function dsName() { return $("#tr-dataset").value || ($("#tr-name").value || "").trim(); }
function dsInfo() {
  const n = dsName();
  const d = (S.datasets || []).find((x) => x.name === n);
  $("#ds-info").textContent = !n ? "Δώσε πρώτα όνομα στη φωνή." : d ? `Dataset «${d.name}»: ${d.files} αρχεία${d.seconds ? `, ${fmtSecs(d.seconds)} ήχου` : ""}. ${d.seconds && d.seconds < 300 ? "Λίγο: ιδανικά 10–30 λεπτά." : ""}` : `Το dataset «${n}» είναι άδειο.`;
}
function initTrain() {
  $("#tr-name").addEventListener("input", () => { dsInfo(); delete $("#tr-go").dataset.cont; $("#tr-go").textContent = "Ξεκίνα εκπαίδευση"; });
  $("#tr-dataset").onchange = dsInfo;
  bindDrop($('[data-drop="ds"]'), async (files) => {
    const n = dsName();
    if (!n) return toast("Δώσε πρώτα όνομα στη φωνή.", "bad");
    files = tooBig(files);
    if (!files.length) return;
    await act(null, async () => {
      let added = 0, r = null;
      for (const [i, f] of files.entries()) {
        $("#ds-info").textContent = `Ανέβασμα ${i + 1}/${files.length}: ${f.name}…`;
        const st = await stage(f, (p) => { $("#ds-info").textContent = `Ανέβασμα ${i + 1}/${files.length}: ${f.name} · ${Math.round(p * 100)}%`; });
        r = await api(`/api/datasets/${encodeURIComponent(n)}/add-staged`, { json: { files: [st] } });
        added += r.added;
      }
      toast(`Μπήκαν ${added} αρχεία στο dataset`, "ok");
      await loadTraining(); $("#tr-dataset").value = r.name; dsInfo();
    });
  });
  $("#tr-go").onclick = (e) => act(null, async () => {
    const name = ($("#tr-name").value || "").trim();
    if (!name) throw new Error("Δώσε όνομα στη φωνή.");
    const cont = $("#tr-go").dataset.cont;
    const body = {
      name, dataset: dsName(), epochs: +$("#tr-epochs").value, batch_size: +$("#tr-batch").value, save_every: +$("#tr-save").value,
      sample_rate: +$("#tr-sr").value, vocoder: $("#tr-vocoder").value, f0_method: $("#tr-f0").value, embedder_model: $("#tr-emb").value,
      cut: $("#tr-cut").value, normalization: $("#tr-norm").value, include_mutes: +$("#tr-mutes").value, gpu: $("#tr-gpu").value,
      pretrained: $("#tr-pre").checked, noise_filter: $("#tr-noise").checked, cache_gpu: $("#tr-cache").checked, checkpointing: $("#tr-ckpt").checked, fresh: $("#tr-fresh").checked,
    };
    if (cont) body.steps = ["train", "index", "publish"];
    await submitJob(e.target, "/api/train", body);
    loadTraining();
  });
}

/* ------------------------------------------------------------------ ρυθμίσεις */
function initSettings() {
  $("#set-save").onclick = (e) => act(e.target, async () => {
    S.state.settings = await api("/api/settings", { method: "PUT", json: {
      f0_method: $("#set-f0").value, export_format: $("#set-format").value, separator_model: $("#set-sep").value,
      karaoke_model: $("#set-kar").value, dereverb_model: $("#set-drv").value, denoise_model: $("#set-dn").value, open_browser: $("#set-browser").checked } });
    toast("Αποθηκεύτηκε", "ok");
  });
  $$("[data-open]").forEach((b) => b.onclick = () => api("/api/open-folder", { json: { path: b.dataset.open } }).catch((e) => toast(e.message, "bad")));
}

/* ------------------------------------------------------------------ έναρξη */
async function init() {
  buildNav();
  $$("dialog [data-close]").forEach((b) => b.onclick = () => b.closest("dialog").close());
  try { await loadState(); } catch (e) { document.body.innerHTML = `<p style="padding:40px">Ο server δεν απαντάει. Άνοιξε ξανά το Antilalos. (${esc(e.message)})</p>`; return; }
  bindOutputs();
  bindDrop($("#drop-models"), importModels, ".pth,.index,.zip");
  bindDrop($("#drop-refs"), addReference);
  initUpForm();
  $("#voice-filter").oninput = renderVoices;
  $("#dl-go").onclick = (e) => act(null, async () => { const url = $("#dl-url").value.trim(); if (!url) throw new Error("Βάλε ένα link."); await submitJob(e.target, "/api/models/download", { url }); $("#dl-url").value = ""; });
  $("#scan-go").onclick = (e) => act(e.target, async () => {
    const r = await api("/api/models/scan", { json: { folder: $("#scan-path").value } });
    r.warnings.slice(0, 4).forEach((w) => toast(w, "bad"));
    toast(r.added.length ? `Βρέθηκαν και μπήκαν ${r.added.length} φωνές` : "Δεν βρέθηκαν νέες φωνές", r.added.length ? "ok" : "");
    await loadModels();
  });
  $("#jobs-clear").onclick = async () => {
    for (const j of [...S.jobs.values()]) if (!["queued", "running"].includes(j.status)) { await api(`/api/jobs/${j.id}`, { method: "DELETE" }); S.jobs.delete(j.id); }
    renderJobs();
  };
  $("#jobs-open").onclick = () => $("#jobs").classList.add("open");
  $("#jobs-close").onclick = () => $("#jobs").classList.remove("open");
  initConvert(); initLive(); initTts(); initSeparate(); initTrain(); initTools(); initSettings();
  await loadEngines();
  await loadModels();
  await pollJobs(true);
  renderJobs();
  go(location.hash.slice(1) || (S.models.length ? "convert" : "voices"));
  setInterval(() => pollJobs(), 1500);
  window.addEventListener("hashchange", () => go(location.hash.slice(1)));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) document.title = "Αντίλαλος"; });
  const ls = await api("/api/live/status").catch(() => null);
  if (ls && ls.mode === "devices") { setLiveMode("devices"); S.live = { mode: "devices" }; devPoll(); }
}
init();
