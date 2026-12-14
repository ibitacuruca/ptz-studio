// PTZ Studio — tela do navegador. Sem bibliotecas e sem compilação.
"use strict";

const $ = (id) => document.getElementById(id);
const S = { state: null, presets: [], sel: -1, kf: [], kfSel: -1, kfEditing: null,
            framings: [], easings: [], hotkeys: [], img: null, imgSel: null, pad: null };

// ===================================================================== conexão com o servidor
let ws = null, reqId = 0;
const pending = new Map();

function connectWs() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => { $("offline").classList.add("hidden"); reloadPreview(); };
  ws.onclose = () => {
    $("offline").classList.remove("hidden");
    for (const [, p] of pending) p.reject(new Error("sem conexão"));
    pending.clear();
    releaseAll();
    setTimeout(connectWs, 1500);
  };
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.type === "reply") {
      const p = pending.get(m.id);
      if (!p) return;
      pending.delete(m.id);
      m.ok ? p.resolve(m.data) : p.reject(new Error(m.error));
    } else if (m.type === "state") onState(m);
    else if (m.type === "hello") onHello(m);
  };
}

// manda um comando; erros aparecem num aviso na tela (a menos que quiet)
function call(cmd, args = {}, quiet = false) {
  return new Promise((resolve, reject) => {
    if (!ws || ws.readyState !== 1) { if (!quiet) toast("Sem conexão com o servidor."); return reject(new Error("offline")); }
    const id = ++reqId;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, cmd, ...args }));
  }).catch((e) => { if (!quiet && e.message !== "offline") toast(e.message); throw e; });
}
const fire = (cmd, args) => call(cmd, args).catch(() => {});
const send = (cmd, args) => { if (ws && ws.readyState === 1) ws.send(JSON.stringify({ cmd, ...args })); };

let toastTimer = null;
function toast(msg) {
  const t = $("toast"); t.textContent = msg; t.classList.remove("hidden");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), 4500);
}

// ===================================================================== estado
function onHello(m) {
  $("version").textContent = "versão web " + m.version;
  S.framings = m.framings; S.easings = m.easings; S.hotkeys = m.hotkeys;
  fillSelect($("trFraming"), m.framings);
  fillSelect($("kease"), m.easings);
  fillSelect($("pHotkey"), ["", ...m.hotkeys], (v) => v || "(nenhum)");
  $("log").textContent = "";
  addLogs(m.logs);
  S.firstState = true;
  loadPadConfig();
}

function fillSelect(sel, values, label = (v) => v) {
  sel.innerHTML = "";
  for (const v of values) { const o = document.createElement("option"); o.value = v; o.textContent = label(v); sel.appendChild(o); }
}

function addLogs(logs) {
  if (!logs || !logs.length) return;
  const el = $("log");
  const atEnd = el.scrollTop + el.clientHeight >= el.scrollHeight - 20;
  for (const l of logs) el.textContent += `[${l.t}] ${l.msg}\n`;
  if (el.textContent.length > 60000) el.textContent = el.textContent.slice(-40000);
  if (atEnd) el.scrollTop = el.scrollHeight;
}

const notEditing = (el) => document.activeElement !== el;

function onState(s) {
  const prev = S.state;
  S.state = s;
  addLogs(s.logs);
  if (s.presets) { S.presets = s.presets; renderPresets(); }
  // conexão
  const dot = $("dot");
  dot.className = "dot " + (s.connected ? (s.cam_ok ? "on" : "warn") : "off");
  $("connText").textContent = s.connecting ? "conectando…" : s.connected
      ? (s.cam_ok ? (s.sim ? "simulador" : "conectado") : "sem resposta da câmera") : "desconectado";
  $("btnConnect").textContent = s.connected ? "Desconectar" : "Conectar";
  $("btnConnect").disabled = s.connecting;
  if (S.firstState || (!s.connected && notEditing($("host")) && notEditing($("port")) && !$("host").value)) {
    $("host").value = s.host || ""; $("port").value = s.port || "";
  }
  $("pos").textContent = s.pos ? `Pan ${s.pos.pan}  Tilt ${s.pos.tilt}  Zoom ${s.pos.zoom}` : "Pan — Tilt — Zoom —";
  $("clients").textContent = s.clients > 1 ? `${s.clients} telas abertas` : "";
  // vídeo
  const v = s.video;
  let vt = "sem vídeo";
  if (v) {
    vt = v.status;
    if (v.status === "ao vivo") {
      vt = `${(v.kind || "").toUpperCase()} ao vivo · ${v.size[0]}x${v.size[1]} · ${Math.round(v.fps)} fps · atraso ~${s.track_cfg.latency.toFixed(2)} s`;
      if (v.buffer_ms) vt += ` (preview +${v.buffer_ms} ms de buffer)`;
    }
  }
  $("vstatus").textContent = vt;
  $("previewMsg").textContent = !s.connected ? "Conecte a câmera para ver o vídeo" : (v && v.status === "ao vivo" ? "" : (v ? v.status : "sem vídeo"));
  if (notEditing($("vsource"))) $("vsource").value = s.video_cfg.source;
  if (notEditing($("vbuf"))) $("vbuf").value = s.video_cfg.buffer_ms;
  $("vbufauto").checked = s.video_cfg.buffer_auto;
  // progresso
  $("progBar").style.width = (s.progress.value * 100).toFixed(1) + "%";
  $("progLabel").textContent = s.playing ? `▶ ${s.playing_name}` : (s.busy ? s.progress.label : "");
  // velocidades
  if (notEditing($("jogSpeed")) && !dragging.jog) $("jogSpeed").value = s.speeds.jog;
  if (notEditing($("zoomSpeed")) && !dragging.zoom) $("zoomSpeed").value = s.speeds.zoom;
  $("jogVal").textContent = $("jogSpeed").value; $("zVal").textContent = $("zoomSpeed").value;
  $("calibInfo").textContent = s.busy === "calib" ? s.progress.label : (s.calibrated ? "Velocidades calibradas ✓" : "Velocidades não calibradas");
  $("btnCalib").textContent = s.busy === "calib" ? "Cancelar calibração" : "Calibrar velocidades…";
  // gravação
  const rb = $("btnRec");
  rb.classList.toggle("on", s.recording);
  rb.textContent = s.recording ? `■ Parar gravação (${s.recording_s.toFixed(0)} s)` : "● Gravar movimento";
  // rastreio
  const t = s.track;
  $("btnFollow").textContent = t.following ? "■ Parar de seguir" : (t.starting ? "Carregando o detector…" : "▶ Seguir pessoa");
  $("btnFollow").classList.toggle("danger", t.following);
  $("trDetect").checked = t.loaded || t.starting;
  $("trInfo").textContent = s.busy === "fov" ? s.progress.label : (t.info || (s.fov_calibrated ? "Campo de visão calibrado ✓" : ""));
  $("btnFov").textContent = s.busy === "fov" ? "Cancelar calibração" : "Calibrar campo de visão…";
  const faltam = [];
  if (!s.fov_calibrated) faltam.push("o campo de visão");
  if (!s.calibrated) faltam.push("as velocidades");
  $("trWarn").classList.toggle("hidden", !faltam.length);
  $("trWarn").textContent = faltam.length ? `Falta calibrar ${faltam.join(" e ")}. Sem isso o rastreio perde e troca de pessoa. ` +
    `Use "Importar dados do PC…" (aba Controle) ou rode as calibrações (fora do culto).` : "";
  const tc = s.track_cfg;
  if (notEditing($("trFraming"))) $("trFraming").value = tc.framing;
  $("trAutoZoom").checked = tc.auto_zoom;
  if (!dragging.dead) $("trDead").value = tc.deadzone;
  if (!dragging.gain) $("trGain").value = tc.gain;
  $("dzVal").textContent = (+$("trDead").value).toFixed(2); $("gainVal").textContent = (+$("trGain").value).toFixed(1);
  if (notEditing($("trLat"))) $("trLat").value = tc.latency.toFixed(2);
  if (notEditing($("trDetector"))) $("trDetector").value = tc.detector;
  $("trDetector").options[0].textContent = `Automático (${tc.detector_auto})`;
  // preset tocando
  if (!prev || prev.playing_name !== s.playing_name) renderPresets();
  if (s.connected && !(prev && prev.connected)) reloadPreview();
  S.firstState = false;
}

// ===================================================================== preview
function reloadPreview() { $("preview").src = "/video.mjpg?t=" + Date.now(); }
$("preview").addEventListener("error", () => setTimeout(reloadPreview, 2000));
$("preview").addEventListener("click", (ev) => {
  const img = $("preview");
  const r = img.getBoundingClientRect();
  const nw = img.naturalWidth, nh = img.naturalHeight;
  if (!nw || !nh) return;
  const s = Math.min(r.width / nw, r.height / nh);
  const w = nw * s, h = nh * s, ox = (r.width - w) / 2, oy = (r.height - h) / 2;
  const x = (ev.clientX - r.left - ox) / w, y = (ev.clientY - r.top - oy) / h;
  if (x < 0 || x > 1 || y < 0 || y > 1) return;
  fire("click", { x, y });
});

// ===================================================================== cabeçalho
$("btnConnect").onclick = () => {
  if (S.state && S.state.connected) fire("disconnect");
  else fire("connect", { host: $("host").value.trim(), port: parseInt($("port").value) || 52381 });
};
$("btnSim").onclick = () => fire("simulator");
$("btnStopAll").onclick = () => stopAll();
function stopAll() { releaseAll(); fire("stop"); }

$("vsource").onchange = () => fire("video_options", { source: $("vsource").value });
$("vbuf").onchange = () => fire("video_options", { buffer_ms: parseInt($("vbuf").value) || 0 });
$("vbufauto").onchange = () => fire("video_options", { buffer_auto: $("vbufauto").checked });

// abas
document.querySelectorAll(".tabs button").forEach((b) => b.onclick = () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("hidden", t.id !== "tab-" + b.dataset.tab));
  if (b.dataset.tab === "image" && !S.img) loadImage(false);
});

// ===================================================================== movimento manual
// Enquanto um botão está apertado, o comando é repetido a cada 150 ms. Se a repetição
// parar (aba fechada, rede caiu), o servidor para a câmera sozinho.
const holds = { pt: null, zoom: null };
function hold(kind, cmd, args) {
  release(kind, false);
  send(cmd, args);
  holds[kind] = setInterval(() => send(cmd, args), 150);
}
function release(kind, sendStop = true) {
  if (holds[kind]) {
    clearInterval(holds[kind]); holds[kind] = null;
    if (sendStop) send(kind === "pt" ? "jog" : "zoom", kind === "pt" ? { pan: 0, tilt: 0 } : { dir: 0 });
  }
}
function releaseAll() { release("pt"); release("zoom"); keysDown.clear(); }

function bindHold(btn, kind, cmdFn) {
  btn.addEventListener("pointerdown", (e) => { e.preventDefault(); btn.setPointerCapture(e.pointerId); btn.classList.add("pressed"); cmdFn(); });
  const up = () => { btn.classList.remove("pressed"); release(kind); };
  btn.addEventListener("pointerup", up); btn.addEventListener("pointercancel", up); btn.addEventListener("lostpointercapture", up);
}
document.querySelectorAll(".jog button[data-p]").forEach((b) =>
  bindHold(b, "pt", () => hold("pt", "jog", { pan: +b.dataset.p, tilt: +b.dataset.t, speed: +$("jogSpeed").value })));
document.querySelectorAll("button.zoom").forEach((b) =>
  bindHold(b, "zoom", () => hold("zoom", "zoom", { dir: +b.dataset.z, speed: +$("zoomSpeed").value })));
$("jogStop").onclick = stopAll;
window.addEventListener("blur", () => { if (holds.pt || holds.zoom) releaseAll(); });

const dragging = {};
function sliderSync(id, key, onchange) {
  const el = $(id);
  el.addEventListener("pointerdown", () => dragging[key] = true);
  el.addEventListener("pointerup", () => dragging[key] = false);
  el.addEventListener("input", () => { const lbl = el.closest("label").querySelector("b"); if (lbl) lbl.textContent = el.value; });
  el.addEventListener("change", () => { dragging[key] = false; onchange(el.value); });
}
sliderSync("jogSpeed", "jog", (v) => fire("speeds", { jog: +v }));
sliderSync("zoomSpeed", "zoom", (v) => fire("speeds", { zoom: +v }));
$("btnHome").onclick = () => fire("home");
$("btnFocus").onclick = () => fire("focus");
$("btnCalib").onclick = () => {
  if (S.state && S.state.busy === "calib") return fire("stop");
  if (confirm("A câmera vai girar para os lados, para cima e dar zoom por cerca de 1 a 2 minutos, para medir as velocidades reais.\n\nEvite fazer isso com a câmera no ar.\n\nContinuar?"))
    fire("calibrate_speeds");
};

// importar a pasta "dados" do PC
$("btnImport").onclick = () => $("importFiles").click();
$("importFiles").onchange = async () => {
  const fl = $("importFiles").files;
  if (!fl.length) return;
  const fd = new FormData();
  for (const f of fl) fd.append("arquivos", f, f.name);
  try {
    const r = await fetch("/api/importar", { method: "POST", body: fd }).then((x) => x.json());
    if (!r.ok) return toast(r.error);
    const d = r.data;
    toast(d.importados.length ? `Importado: ${d.importados.join(", ")}` : "Nenhum arquivo do PTZ Studio entre os selecionados.");
  } catch (e) { toast("Falha ao enviar os arquivos."); }
  $("importFiles").value = "";
};

// teclado
const keysDown = new Set();
const KEY_PT = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] };
function typing() { const a = document.activeElement; return a && (a.tagName === "INPUT" && a.type !== "range" && a.type !== "checkbox" || a.tagName === "SELECT" || a.tagName === "TEXTAREA"); }
function keyPT() {
  let p = 0, t = 0;
  for (const k of keysDown) if (KEY_PT[k]) { p += KEY_PT[k][0]; t += KEY_PT[k][1]; }
  if (p || t) hold("pt", "jog", { pan: Math.sign(p), tilt: Math.sign(t), speed: +$("jogSpeed").value });
  else release("pt");
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { e.preventDefault(); stopAll(); return; }
  if (/^F([1-9]|1[0-2])$/.test(e.key)) {
    e.preventDefault();
    if (!e.repeat) fire("preset_hotkey_play", { key: e.key, speed: +$("pspeed").value || 1 });
    return;
  }
  if (typing() || e.ctrlKey || e.altKey || e.metaKey) return;
  if (KEY_PT[e.key]) { e.preventDefault(); if (!keysDown.has(e.key)) { keysDown.add(e.key); keyPT(); } }
  else if ((e.key === "+" || e.key === "=" || e.key === "-") && !e.repeat) {
    e.preventDefault(); hold("zoom", "zoom", { dir: e.key === "-" ? -1 : 1, speed: +$("zoomSpeed").value });
  }
});
document.addEventListener("keyup", (e) => {
  if (KEY_PT[e.key]) { keysDown.delete(e.key); keyPT(); }
  else if (e.key === "+" || e.key === "=" || e.key === "-") release("zoom");
});

// ===================================================================== presets
function fmtDur(d) { return d >= 60 ? `${Math.floor(d / 60)}min ${Math.round(d % 60)}s` : `${d.toFixed(1)}s`; }
function renderPresets() {
  const ul = $("presetList");
  ul.innerHTML = "";
  if (S.sel >= S.presets.length) S.sel = S.presets.length - 1;
  S.presets.forEach((p, i) => {
    const li = document.createElement("li");
    if (i === S.sel) li.classList.add("sel");
    if (S.state && S.state.playing && S.state.playing_name === p.name) li.classList.add("playing");
    const kind = p.kind === "gravado" ? "gravado" : `${(p.keyframes || []).length} keyframes`;
    li.innerHTML = `<span class="hk"></span><span class="nm"></span><span class="meta"></span>`;
    li.querySelector(".hk").textContent = p.hotkey || "";
    li.querySelector(".nm").textContent = p.name;
    li.querySelector(".meta").textContent = `${fmtDur(p.duration)} · ${kind}`;
    li.onclick = () => { S.sel = i; renderPresets(); };
    li.ondblclick = () => { S.sel = i; playSel(); };
    ul.appendChild(li);
  });
  if (!S.presets.length) ul.innerHTML = `<li class="muted">Nenhum preset ainda.</li>`;
  const p = S.presets[S.sel];
  if (p && notEditing($("pHotkey"))) $("pHotkey").value = p.hotkey || "";
}
function selPreset() {
  const p = S.presets[S.sel];
  if (!p) { toast("Selecione um preset na lista."); return null; }
  return { index: S.sel, name: p.name, p };
}
function playSel() { const s = selPreset(); if (s) fire("preset_play", { index: s.index, name: s.name, speed: +$("pspeed").value || 1 }); }
$("btnPlay").onclick = playSel;
$("btnPStop").onclick = () => fire("preset_stop");
$("btnPStart").onclick = () => { const s = selPreset(); if (s) fire("preset_goto_start", { index: s.index, name: s.name }); };
$("btnPRename").onclick = () => {
  const s = selPreset(); if (!s) return;
  const n = prompt("Novo nome:", s.name); if (n) fire("preset_rename", { index: s.index, name: s.name, new_name: n });
};
$("pHotkey").onchange = () => { const s = selPreset(); if (s) fire("preset_hotkey", { index: s.index, name: s.name, key: $("pHotkey").value }); };
$("btnPUp").onclick = () => { const s = selPreset(); if (s && s.index > 0) { fire("preset_move", { index: s.index, name: s.name, delta: -1 }); S.sel--; } };
$("btnPDown").onclick = () => { const s = selPreset(); if (s && s.index < S.presets.length - 1) { fire("preset_move", { index: s.index, name: s.name, delta: 1 }); S.sel++; } };
$("btnPDel").onclick = () => { const s = selPreset(); if (s && confirm(`Excluir o preset '${s.name}'?`)) fire("preset_delete", { index: s.index, name: s.name }); };
$("btnPEdit").onclick = () => {
  const s = selPreset(); if (!s) return;
  if (s.p.kind !== "keyframes") return toast("Só presets montados por keyframes podem ser editados.");
  S.kf = s.p.keyframes.map((k) => ({ ...k })); S.kfSel = -1; S.kfEditing = { index: s.index, name: s.name };
  renderKf(); document.querySelector('.tabs button[data-tab="kf"]').click();
};
$("btnRec").onclick = async () => {
  if (!S.state) return;
  if (!S.state.recording) return fire("record_start");
  const name = prompt("Nome do novo preset (deixe vazio para descartar):", "");
  if (name === null || !name.trim()) return fire("record_stop", { discard: true });
  fire("record_stop", { name: name.trim(), smoothing: +$("smooth").value });
};

// ===================================================================== keyframes
function loadKfLocal() { try { const d = JSON.parse(localStorage.getItem("ptz_kf") || "null"); if (d) { S.kf = d.kf || []; S.kfEditing = d.editing || null; } } catch (e) {} }
function saveKfLocal() { localStorage.setItem("ptz_kf", JSON.stringify({ kf: S.kf, editing: S.kfEditing })); }
function easeOut(t) { return 1 - Math.pow(1 - t, 3); }
function kfDuration() { let d = S.kf.length ? (S.kf[0].hold || 0) : 0; S.kf.slice(1).forEach((k) => d += k.duration + (k.hold || 0)); return d; }
function renderKf() {
  const ul = $("kfList"); ul.innerHTML = "";
  S.kf.forEach((k, i) => {
    const li = document.createElement("li");
    if (i === S.kfSel) li.classList.add("sel");
    let info = i === 0 ? "início" : `${k.duration.toFixed(1)}s ${k.easing}`;
    if (k.hold) info += ` +pausa ${k.hold.toFixed(1)}s`;
    li.textContent = `${String(i + 1).padStart(2)}. P${Math.round(k.pan)} T${Math.round(k.tilt)} Z${Math.round(k.zoom)}  ${info}`;
    li.onclick = () => { S.kfSel = i; $("kdur").value = k.duration; $("kease").value = k.easing; $("khold").value = k.hold || 0; renderKf(); };
    li.ondblclick = () => fire("goto", { pan: k.pan, tilt: k.tilt, zoom: k.zoom });
    ul.appendChild(li);
  });
  if (!S.kf.length) ul.innerHTML = `<li class="muted">Nenhum ponto ainda.</li>`;
  $("kfTotal").textContent = S.kf.length >= 2 ? `Duração total: ${kfDuration().toFixed(1)}s` : "Adicione pelo menos 2 pontos.";
  $("kfEditing").textContent = S.kfEditing ? `Editando '${S.kfEditing.name}'. Salve com o mesmo nome para substituir.` : "";
  saveKfLocal();
}
const kfOpts = () => ({ duration: Math.max(0.2, +$("kdur").value || 3), easing: $("kease").value, hold: Math.max(0, +$("khold").value || 0) });
$("btnKAdd").onclick = async () => {
  try {
    const pos = await call("position");
    const k = { ...pos, ...kfOpts() };
    if (S.kfSel >= 0) { S.kf.splice(S.kfSel + 1, 0, k); S.kfSel++; } else S.kf.push(k);
    renderKf();
  } catch (e) {}
};
$("btnKApply").onclick = () => { if (S.kfSel < 0) return; Object.assign(S.kf[S.kfSel], kfOpts()); renderKf(); };
$("btnKGo").onclick = () => { const k = S.kf[S.kfSel]; if (k) fire("goto", { pan: k.pan, tilt: k.tilt, zoom: k.zoom }); };
function kfMove(d) { const i = S.kfSel, j = i + d; if (i < 0 || j < 0 || j >= S.kf.length) return; [S.kf[i], S.kf[j]] = [S.kf[j], S.kf[i]]; S.kfSel = j; renderKf(); }
$("btnKUp").onclick = () => kfMove(-1);
$("btnKDown").onclick = () => kfMove(1);
$("btnKDel").onclick = () => { if (S.kfSel >= 0) { S.kf.splice(S.kfSel, 1); S.kfSel = -1; renderKf(); } };
$("btnKClear").onclick = () => { if (!S.kf.length || confirm("Apagar todos os pontos?")) { S.kf = []; S.kfSel = -1; S.kfEditing = null; renderKf(); } };
$("btnKTest").onclick = () => fire("kf_test", { keyframes: S.kf });
$("btnKSave").onclick = () => {
  if (S.kf.length < 2) return toast("Adicione pelo menos 2 pontos.");
  const ed = S.kfEditing;
  const name = prompt("Nome do preset:", ed ? ed.name : ""); if (!name) return;
  const args = { name, keyframes: S.kf };
  if (ed && ed.name === name) { args.replace_index = ed.index; args.replace_name = ed.name; }
  call("kf_save", args).then(() => { S.kfEditing = null; renderKf(); }).catch(() => {});
};

// ===================================================================== rastreio
$("btnFollow").onclick = () => fire("track_follow", { on: !(S.state && S.state.track.following) });
$("trDetect").onchange = () => fire("track_detect", { on: $("trDetect").checked });
$("btnRelease").onclick = () => fire("track_release");
$("trFraming").onchange = () => fire("track_settings", { framing: $("trFraming").value });
$("trAutoZoom").onchange = () => fire("track_settings", { auto_zoom: $("trAutoZoom").checked });
sliderSync("trDead", "dead", (v) => fire("track_settings", { deadzone: +v }));
sliderSync("trGain", "gain", (v) => fire("track_settings", { gain: +v }));
$("trDetector").onchange = () => fire("track_settings", { detector: $("trDetector").value });
$("trLat").onchange = () => fire("track_settings", { latency: +$("trLat").value });
$("btnFov").onclick = () => {
  if (S.state && S.state.busy === "fov") return fire("stop");
  if (confirm("A câmera vai dar zoom em vários níveis e mexer um pouquinho em cada um, medindo quanto a imagem se desloca. Também mede o atraso do vídeo. Leva cerca de 2 a 3 minutos.\n\nAponte para uma cena PARADA com detalhes (o palco vazio é ideal), sem ninguém passando, e com a câmera fora do ar.\n\nContinuar?"))
    fire("calibrate_fov");
};

// ===================================================================== imagem
async function loadImage(reread) {
  $("imgParams").textContent = "Lendo os ajustes da câmera…";
  try { renderImage(await call("image_state", { reread })); }
  catch (e) { $("imgParams").textContent = "Não consegui ler os ajustes (a câmera está conectada?)."; }
}
const imgTimers = {};
function renderImage(st) {
  S.img = st;
  const box = $("imgParams"); box.innerHTML = ""; box.classList.remove("muted");
  let grp = null;
  for (const p of st.params) {
    if (!p.supported) continue;
    if (p.group !== grp) { grp = p.group; const g = document.createElement("div"); g.className = "grp"; g.textContent = grp; box.appendChild(g); }
    const row = document.createElement("div"); row.className = "p" + (p.enabled ? "" : " off");
    const lab = document.createElement("span"); lab.textContent = p.label; row.appendChild(lab);
    const val = document.createElement("span"); val.className = "v";
    let input;
    const fmt = (v) => p.neutral != null ? ((v - p.neutral > 0 ? "+" : "") + (v - p.neutral)) : String(v);
    if (p.kind === "mode") {
      input = document.createElement("select");
      for (const [v, l] of p.options) { const o = document.createElement("option"); o.value = v; o.textContent = l; input.appendChild(o); }
      input.value = p.value;
      input.onchange = () => call("image_set", { key: p.key, value: +input.value }).then(renderImage).catch(() => {});
    } else if (p.kind === "onoff") {
      input = document.createElement("input"); input.type = "checkbox"; input.checked = !!p.value;
      input.onchange = () => call("image_set", { key: p.key, value: input.checked ? 1 : 0 }).then(renderImage).catch(() => {});
    } else {
      input = document.createElement("input"); input.type = "range"; input.min = p.lo; input.max = p.hi; input.step = 1; input.value = p.value;
      val.textContent = fmt(p.value);
      input.oninput = () => {
        val.textContent = fmt(+input.value);
        clearTimeout(imgTimers[p.key]);
        imgTimers[p.key] = setTimeout(() => call("image_set", { key: p.key, value: +input.value }).catch(() => {}), 120);
      };
    }
    input.disabled = !p.enabled;
    row.appendChild(input); row.appendChild(val); box.appendChild(row);
  }
  if (!box.children.length) box.textContent = "A câmera não respondeu a nenhum ajuste de imagem.";
  renderImgPresets(st.presets);
}
function renderImgPresets(list) {
  const ul = $("imgPresetList"); ul.innerHTML = "";
  (list || []).forEach((p) => {
    const li = document.createElement("li"); li.textContent = p.name;
    if (p.name === S.imgSel) li.classList.add("sel");
    li.onclick = () => { S.imgSel = p.name; renderImgPresets(list); };
    li.ondblclick = () => { S.imgSel = p.name; $("btnImgApply").click(); };
    ul.appendChild(li);
  });
  if (!(list || []).length) ul.innerHTML = `<li class="muted">Nenhum preset de imagem.</li>`;
}
$("btnImgRead").onclick = () => loadImage(true);
$("btnWbPush").onclick = () => fire("image_wb_one_push");
$("btnImgApply").onclick = () => { if (!S.imgSel) return toast("Selecione um preset de imagem."); call("image_preset_apply", { name: S.imgSel }).then(renderImage).catch(() => {}); };
$("btnImgSave").onclick = () => { const n = prompt("Nome do preset de imagem:", S.imgSel || ""); if (n) call("image_preset_save", { name: n }).then((st) => { S.imgSel = n; renderImage(st); }).catch(() => {}); };
$("btnImgDel").onclick = () => { if (S.imgSel && confirm(`Excluir o preset de imagem '${S.imgSel}'?`)) call("image_preset_delete", { name: S.imgSel }).then((l) => { S.imgSel = null; renderImgPresets(l); }).catch(() => {}); };

// ===================================================================== controle de videogame (Gamepad API)
const pad = { idx: null, prevButtons: [], moving: false, zooming: false, lastSend: 0, learning: null, rest: null };

async function loadPadConfig() {
  try { S.pad = await call("pad_config", {}, true); renderPadConfig(); } catch (e) {}
}
function renderPadConfig() {
  const c = S.pad; if (!c) return;
  const st = c.settings;
  const setS = (id, v, f) => { $(id).value = v; $(id + "Val").textContent = f(v); };
  setS("psDz", st.deadzone, (v) => (+v).toFixed(2)); setS("psEx", st.expo, (v) => (+v).toFixed(1));
  setS("psPt", st.max_pt, (v) => Math.round(v * 100) + "%"); setS("psZ", st.max_zoom, (v) => Math.round(v * 100) + "%");
  $("psInv").checked = !!st.invert_tilt;
  const t = $("padMap"); t.innerHTML = "";
  const m = c.mapping;
  const axisRow = (key, label) => {
    const a = m[key] || {};
    const tr = document.createElement("tr");
    tr.innerHTML = `<td>${label}</td><td class="mono">${a.axis != null ? "eixo " + a.axis + (a.invert ? " (invertido)" : "") : "—"}</td><td></td>`;
    const b = document.createElement("button"); b.textContent = "Aprender";
    b.onclick = () => startLearn({ type: "axis", key }, b);
    tr.lastChild.appendChild(b); t.appendChild(tr);
  };
  const btnRow = (label, getter, setter) => {
    const tr = document.createElement("tr");
    const cur = getter();
    tr.innerHTML = `<td>${label}</td><td class="mono">${cur != null && cur !== "" ? "botão " + cur : "—"}</td><td></td>`;
    const b = document.createElement("button"); b.textContent = "Aprender";
    b.onclick = () => startLearn({ type: "button", setter }, b);
    const x = document.createElement("button"); x.textContent = "×"; x.className = "ghost"; x.title = "Limpar";
    x.onclick = () => { setter(null); renderPadConfig(); };
    tr.lastChild.appendChild(b); tr.lastChild.appendChild(x); t.appendChild(tr);
  };
  axisRow("pan", "Pan (esquerda/direita)");
  axisRow("tilt", "Tilt (cima/baixo)");
  axisRow("zoom", "Zoom (analógico)");
  btnRow("Zoom + (botão/gatilho)", () => m.zoom_in, (v) => m.zoom_in = v);
  btnRow("Zoom − (botão/gatilho)", () => m.zoom_out, (v) => m.zoom_out = v);
  const btns = m.buttons || (m.buttons = {});
  for (const [act, label] of Object.entries(c.actions)) {
    if (!act) continue;
    const find = () => { for (const [k, v] of Object.entries(btns)) if (v === act) return k; return null; };
    btnRow(label, find, (v) => {
      for (const [k, a] of Object.entries(btns)) if (a === act) delete btns[k];
      if (v != null) btns[String(v)] = act;
    });
  }
}
["psDz", "psEx", "psPt", "psZ"].forEach((id) => $(id).addEventListener("input", () => {
  const v = +$(id).value;
  $(id + "Val").textContent = id === "psDz" ? v.toFixed(2) : id === "psEx" ? v.toFixed(1) : Math.round(v * 100) + "%";
  if (S.pad) S.pad.settings[{ psDz: "deadzone", psEx: "expo", psPt: "max_pt", psZ: "max_zoom" }[id]] = v;
}));
$("psInv").onchange = () => { if (S.pad) S.pad.settings.invert_tilt = $("psInv").checked; };
$("btnPadSave").onclick = () => { if (S.pad) call("pad_config_save", { settings: S.pad.settings, mapping: S.pad.mapping }).then((c) => { S.pad = c; renderPadConfig(); toast("Controle salvo."); }).catch(() => {}); };
$("btnPadDefault").onclick = () => { if (confirm("Voltar o mapeamento do controle ao padrão?")) call("pad_config_save", { mapping: {} }).then((c) => { S.pad = c; renderPadConfig(); }).catch(() => {}); };

function startLearn(what, btn) {
  const gp = currentPad();
  if (!gp) return toast("Nenhum controle detectado. Conecte e aperte um botão do controle.");
  document.querySelectorAll("table.map button.learning").forEach((b) => b.classList.remove("learning"));
  btn.classList.add("learning"); btn.textContent = what.type === "axis" ? (what.key === "pan" ? "Empurre p/ direita" : "Empurre p/ cima") : "Aperte…";
  pad.learning = { ...what, btn, axes0: gp.axes.slice(), t0: performance.now() };
}

function currentPad() {
  const pads = navigator.getGamepads ? navigator.getGamepads() : [];
  if (pad.idx != null && pads[pad.idx]) return pads[pad.idx];
  for (const p of pads) if (p && p.connected) { pad.idx = p.index; return p; }
  pad.idx = null; return null;
}
window.addEventListener("gamepadconnected", (e) => { pad.idx = e.gamepad.index; pad.prevButtons = []; });
window.addEventListener("gamepaddisconnected", () => { pad.idx = null; padZero(); });

function shape(v, dz, ex) { const a = Math.abs(v); if (a < dz) return 0; return Math.pow((a - dz) / (1 - dz), ex) * Math.sign(v); }
function axisVal(gp, spec) { if (!spec || spec.axis == null || spec.axis >= gp.axes.length) return 0; const v = gp.axes[spec.axis] || 0; return spec.invert ? -v : v; }
function btnVal(gp, i) { if (i == null || i === "" || !gp.buttons[+i]) return 0; const b = gp.buttons[+i]; return b.pressed ? Math.max(b.value || 1, 0.5) : (b.value > 0.1 ? b.value : 0); }
function padZero() {
  if (pad.moving || pad.zooming) send("pad", { pan: 0, tilt: 0, zoom: 0 });
  pad.moving = pad.zooming = false;
}

function padLoop() {
  const gp = currentPad();
  const st = $("padStatus");
  if (!gp) {
    st.textContent = navigator.getGamepads ? "Controle: conecte no PC e aperte um botão" : "Este navegador não tem suporte a controle (use Chrome ou Edge).";
    padZero(); return;
  }
  st.textContent = `Controle: ${gp.id} ✓`;
  const pressedNow = gp.buttons.map((b) => b.pressed);
  // modo "aprender"
  if (pad.learning) {
    const L = pad.learning;
    if (L.type === "button") {
      const i = pressedNow.findIndex((p, k) => p && !pad.prevButtons[k]);
      if (i >= 0) { L.setter(i); pad.learning = null; renderPadConfig(); }
    } else {
      let best = -1, bv = 0;
      gp.axes.forEach((v, k) => { const d = v - (L.axes0[k] || 0); if (Math.abs(d) > Math.abs(bv)) { bv = d; best = k; } });
      if (best >= 0 && Math.abs(bv) > 0.6) {
        // o operador empurrou para a DIREITA (pan) ou para CIMA (tilt, zoom +): isso é o positivo
        const inv = bv < 0;
        S.pad.mapping[L.key] = { axis: best, invert: inv }; pad.learning = null; renderPadConfig();
      }
    }
    pad.prevButtons = pressedNow; padZero(); return;
  }
  const c = S.pad; if (!c) { pad.prevButtons = pressedNow; return; }
  const m = c.mapping, ps = c.settings;
  let pan = shape(axisVal(gp, m.pan), ps.deadzone, ps.expo) * ps.max_pt;
  let tilt = shape(axisVal(gp, m.tilt), ps.deadzone, ps.expo) * ps.max_pt;
  if (ps.invert_tilt) tilt = -tilt;
  let zoom = shape(axisVal(gp, m.zoom), Math.max(ps.deadzone, 0.15), Math.max(1, ps.expo - 0.3));
  const zt = btnVal(gp, m.zoom_in) - btnVal(gp, m.zoom_out);
  if (Math.abs(zt) > 0.1 && Math.abs(zt) > Math.abs(zoom)) zoom = shape(zt, 0.1, 1.5);
  zoom *= ps.max_zoom;
  $("padLive").textContent = `pan ${pan.toFixed(2)}  tilt ${tilt.toFixed(2)}  zoom ${zoom.toFixed(2)}`;
  // botões (na hora em que são apertados)
  if (document.hasFocus()) {
    pressedNow.forEach((p, i) => {
      if (p && !pad.prevButtons[i]) {
        const act = (m.buttons || {})[String(i)];
        if (act === "stop") { releaseAll(); fire("stop"); }
        else if (act) fire("pad_action", { action: act });
      }
    });
  }
  pad.prevButtons = pressedNow;
  // eixos: manda a 20 Hz enquanto houver movimento; um zero quando soltar
  const active = (pan || tilt || zoom) && document.hasFocus();
  const now = performance.now();
  if (active) {
    if (now - pad.lastSend > 50) { send("pad", { pan, tilt, zoom }); pad.lastSend = now; }
    pad.moving = !!(pan || tilt); pad.zooming = !!zoom;
  } else padZero();
}
setInterval(padLoop, 25);

// ===================================================================== início
loadKfLocal();
renderKf();
connectWs();
