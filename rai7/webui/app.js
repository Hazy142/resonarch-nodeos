"use strict";

// Every request stays on the loopback origin reached through the SSH tunnel.
// Server-supplied strings are rendered as text, never as HTML or commands to run.
const $ = (id) => document.getElementById(id);
const state = {
  token: "", page: "overview", snapshot: null, network: null, jobs: [], recipes: [],
  services: [], selectedJob: null, directory: ".", history: [], polling: false,
  connected: false, lastJobs: "", session: 0, previewRequest: 0, directoryRequest: 0, serviceBusy: false,
};
const pages = {
  overview: ["Deine Workstation.", "System und Ressourcen im Blick."],
  jobs: ["Testwerkstatt.", "Ausführen, beobachten, nachvollziehen."],
  network: ["WLAN & Fernzugriff.", "Deine Workstation im Netz. Deine Konsole auch vom Dell."],
  files: ["Dein Arbeitsverzeichnis.", "Projekte, Ergebnisse und Dateien an einem Ort."],
  services: ["Dienste.", "Die Bausteine deines Testservers."],
  logs: ["Protokolle.", "Was auf deinem System passiert."],
};
const statusNames = {
  queued: "Wartet", running: "Läuft", passed: "Bestanden", failed: "Fehler",
  cancelled: "Abgebrochen", timed_out: "Zeitlimit", output_limit: "Ausgabelimit",
  interrupted: "Unterbrochen",
};
const active = (job) => job && ["queued", "running"].includes(job.status);
const failed = (status) => ["failed", "timed_out", "output_limit", "interrupted"].includes(status);

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}
function cell(text, className) { return node("td", text, className); }
function action(label, callback, className = "") {
  const button = node("button", label, className);
  button.type = "button";
  button.addEventListener("click", () => handle(callback));
  return button;
}
function numeric(value) {
  if (value === null || value === undefined || value === "") return null;
  const result = Number(value);
  return Number.isFinite(result) ? result : null;
}
function percent(value) {
  const number = numeric(value);
  return number === null ? null : Math.max(0, Math.min(100, number));
}
function bytes(value) {
  const amount = numeric(value);
  if (amount === null || amount < 0) return "—";
  let scaled = amount;
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let unit = 0;
  while (scaled >= 1024 && unit < units.length - 1) { scaled /= 1024; unit += 1; }
  return `${scaled.toLocaleString("de-DE", { maximumFractionDigits: unit ? 1 : 0 })} ${units[unit]}`;
}
function date(value) {
  if (!value) return "—";
  const parsed = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isNaN(parsed.valueOf()) ? "—" : parsed.toLocaleString("de-DE", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function uptime(value) {
  const parsed = numeric(value);
  if (parsed === null) return "nicht verfügbar";
  const seconds = Math.max(0, Math.floor(parsed));
  const days = Math.floor(seconds / 86400);
  const hours = String(Math.floor(seconds % 86400 / 3600)).padStart(2, "0");
  const minutes = String(Math.floor(seconds % 3600 / 60)).padStart(2, "0");
  return `${days ? `${days} T · ` : ""}${hours}:${minutes} h`;
}
function notice(message, error = false) {
  $("notice-text").textContent = String(message);
  $("notice").classList.toggle("error", error);
  $("notice").hidden = false;
}
function connection(connected, message) {
  state.connected = connected;
  $("connection-status").textContent = message || (connected ? "Konsole verbunden" : "Verbindung unterbrochen");
  $("connection-status").classList.toggle("offline", !connected);
  $("footer-status").textContent = connected ? "Konsole verbunden · Zugriff lokal oder über SSH-Tunnel" : "Verbindung unterbrochen · Angezeigte Werte können veraltet sein";
}
function remember(token) {
  try {
    if (token) sessionStorage.setItem("rai7-console-token", token);
    else sessionStorage.removeItem("rai7-console-token");
  } catch (_error) { /* Session memory is enough when browser storage is disabled. */ }
}
function logout(message = "") {
  state.token = "";
  state.session += 1;
  remember("");
  $("app").hidden = true;
  $("login").hidden = false;
  $("login-error").textContent = message;
  $("token").value = "";
  if ($("shell-dialog").open) $("shell-dialog").close();
  $("token").focus();
}
async function api(path, options = {}) {
  if (!state.token) throw new Error("Bitte den Konsolentoken eingeben.");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), options.timeout || 15000);
  const token = state.token;
  const session = state.session;
  const headers = { Authorization: `Bearer ${token}`, Accept: "application/json" };
  const method = options.body === undefined ? "GET" : "POST";
  if (method === "POST") headers["Content-Type"] = "application/json";
  try {
    const response = await fetch(path, { method, headers, signal: controller.signal,
      body: method === "POST" ? JSON.stringify(options.body) : undefined,
      credentials: "omit", cache: "no-store", redirect: "error" });
    if (session !== state.session) throw new Error("Die Sitzung wurde geschlossen.");
    let data;
    try { data = await response.json(); }
    catch (_error) { throw new Error("Die Workstation hat keine gültige Antwort gesendet."); }
    if (response.status === 401) {
      logout("Token ungültig oder geändert. Bitte den aktuellen Konsolentoken eingeben.");
      throw new Error("Anmeldung erforderlich.");
    }
    if (!response.ok) throw new Error(data.error || `Anfrage fehlgeschlagen (${response.status}).`);
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("Die Workstation antwortet nicht rechtzeitig. SSH-Tunnel und WLAN prüfen.");
    throw error;
  } finally { clearTimeout(timer); }
}
function url(path, values) {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined && value !== null) query.set(key, String(value));
  }
  return `${path}?${query.toString()}`;
}
async function handle(work) {
  try { await work(); }
  catch (error) { notice(error.message || "Aktion fehlgeschlagen.", true); }
}
async function login(token) {
  if (!/^[A-Za-z0-9_-]{40,128}$/.test(token)) {
    $("login-error").textContent = "Bitte den vollständigen Konsolentoken einfügen.";
    return;
  }
  $("connect-button").disabled = true;
  $("login-error").textContent = "Verbindung wird geprüft …";
  state.token = token;
  state.session += 1;
  try {
    const snapshot = await api("/api/status");
    remember(token);
    $("token").value = "";
    $("login").hidden = true;
    $("app").hidden = false;
    $("notice").hidden = true;
    renderStatus(snapshot);
    state.history = [];
    state.lastJobs = "";
    state.selectedJob = null;
    state.directory = ".";
    $("project").value = ".";
    showPage("overview");
    const initial = await Promise.allSettled([refreshRecipes(), refreshJobs(), refreshNetwork(), refreshServices()]);
    const rejected = initial.find((item) => item.status === "rejected");
    if (rejected) notice(rejected.reason.message, true);
  } catch (error) {
    logout(error.message || "Verbindung fehlgeschlagen.");
  } finally { $("connect-button").disabled = false; }
}
function showPage(name) {
  if (!pages[name]) return;
  state.page = name;
  for (const key of Object.keys(pages)) $("page-" + key).hidden = key !== name;
  for (const button of document.querySelectorAll("[data-page]")) {
    const selected = button.dataset.page === name;
    button.classList.toggle("selected", selected);
    if (selected) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  $("page-title").textContent = pages[name][0];
  $("page-subtitle").textContent = pages[name][1];
  if (!state.token) return;
  if (name === "files") handle(() => loadDirectory(state.directory));
  if (name === "network") handle(refreshNetwork);
  if (name === "services") handle(refreshServices);
  if (name === "logs") handle(refreshLogs);
  if (name === "jobs") handle(refreshJobs);
}
function metric(prefix, value, detail) {
  const amount = percent(value);
  $(prefix + "-value").textContent = amount === null ? "—" : `${Math.round(amount)} %`;
  $(prefix + "-detail").textContent = detail;
  $(prefix + "-progress").value = amount === null ? 0 : amount;
  $(prefix + "-progress").setAttribute("aria-valuetext", amount === null ? "nicht verfügbar" : `${amount} Prozent`);
}
function renderStatus(snapshot) {
  state.snapshot = snapshot;
  const cpu = snapshot.cpu || {}, memory = snapshot.memory || {}, storage = snapshot.storage || {};
  metric("cpu", cpu.percent, `${cpu.count ?? "—"} logische Kerne`);
  metric("memory", memory.percent, `${bytes(memory.used_bytes)} / ${bytes(memory.total_bytes)}`);
  metric("storage", storage.percent, `${bytes(storage.free_bytes)} frei`);
  state.history.push(percent(cpu.percent));
  if (state.history.length > 60) state.history.shift();
  const valid = state.history.filter((value) => value !== null);
  // Missing readings break the curve instead of inventing a zero measurement.
  const lastGap = state.history.lastIndexOf(null);
  const plot = state.history.slice(lastGap + 1);
  const offset = 60 - plot.length;
  $("cpu-line").setAttribute("points", plot.map((value, index) => `${40 + (offset + index) * 585 / 59},${190 - value * 1.7}`).join(" "));
  $("chart-empty").hidden = valid.length > 1 && plot.length > 1;
  const boot = snapshot.boot || {};
  const bootDescription = `${boot.mode || "unbekannt"} · ${boot.live ? `Live · Persistenz ${boot.persistence ? "aktiv" : "nicht aktiv"}` : "laufendes System"}`;
  const details = [["CPU", cpu.model || "nicht verfügbar"], ["System", snapshot.os_name || "Linux"],
    ["Kernel", snapshot.kernel || "—"], ["Boot", bootDescription], ["Laufzeit", uptime(snapshot.uptime_seconds)]];
  $("system-details").replaceChildren(...details.flatMap(([label, value]) => [node("dt", label), node("dd", value)]));
  $("host-label").textContent = snapshot.hostname || "rAi7-Workstation";
  const gpu = snapshot.gpu || {};
  $("gpu-device").textContent = gpu.devices?.length ? gpu.devices.join(" · ") : "Keine GPU erkannt";
  $("gpu-status").textContent = gpu.compute_status || "Compute-Status unbekannt";
  const interfaces = (snapshot.network || []).filter((item) => item.name !== "lo").slice(0, 3);
  const networkRows = interfaces.map((item) => {
    const frame = node("div", null, "interface");
    const wifi = item.wifi || ["wifi", "wlan", "wireless"].includes(item.kind);
    frame.append(node("strong", `${item.name} · ${wifi ? "WLAN" : "LAN"}${item.ssid ? ` · ${item.ssid}` : ""}`),
      node("span", `${item.address || "keine IP-Adresse"} · ${item.state || "unbekannt"}`, "muted"),
      node("span", `↓ ${bytes(item.rx_bytes)}  ↑ ${bytes(item.tx_bytes)}`, "muted"));
    return frame;
  });
  $("overview-network").replaceChildren(...(networkRows.length ? networkRows : [node("p", "Keine Schnittstellen verfügbar.", "muted")]));
  $("last-updated").textContent = `Messung ${date(snapshot.sampled_at)}`;
  connection(true);
}
async function refreshRecipes() {
  state.recipes = await api("/api/recipes");
  const previous = $("recipe").value;
  $("recipe").replaceChildren(...state.recipes.map((recipe) => {
    const option = node("option", recipe.label);
    option.value = recipe.id;
    return option;
  }));
  if (state.recipes.some((item) => item.id === previous)) $("recipe").value = previous;
  recipeDescription();
}
function recipeDescription() {
  const recipe = state.recipes.find((item) => item.id === $("recipe").value);
  $("recipe-description").textContent = recipe?.description || "Keine Rezepte verfügbar.";
}
async function refreshJobs() {
  state.jobs = await api("/api/jobs");
  renderJobs();
  if (state.page === "jobs" && state.selectedJob) await refreshJobLog();
}
function renderJobs() {
  const signature = JSON.stringify([state.jobs, state.selectedJob]);
  if (signature !== state.lastJobs) {
    state.lastJobs = signature;
    $("job-rows").replaceChildren(...state.jobs.map((job) => {
      const row = node("tr");
      if (state.selectedJob === job.id) row.classList.add("selected");
      const status = cell(null);
      status.append(node("span", statusNames[job.status] || job.status, "badge" + (active(job) ? " active" : failed(job.status) ? " error" : "")));
      const controls = cell(null);
      controls.append(action("Ausgabe", () => selectJob(job.id)));
      row.append(cell(job.label || job.recipe), status, cell(date(job.started_at)), cell(job.returncode ?? "—"), controls);
      return row;
    }));
    $("jobs-empty").hidden = state.jobs.length > 0;
  }
  const selected = state.jobs.find((job) => job.id === state.selectedJob);
  $("cancel-job").disabled = !active(selected);
  if (selected) $("job-output-title").textContent = `AUSGABE · ${selected.label || selected.recipe} · ${statusNames[selected.status] || selected.status}`;
}
function setOutput(id, value, follow = false) {
  const element = $(id);
  if (element.textContent === value) return;
  const atEnd = element.scrollTop + element.clientHeight >= element.scrollHeight - 20;
  const top = element.scrollTop;
  element.textContent = value;
  element.scrollTop = follow && atEnd ? element.scrollHeight : top;
}
async function selectJob(id) {
  state.selectedJob = id;
  renderJobs();
  await refreshJobLog();
}
async function refreshJobLog() {
  const selected = state.selectedJob;
  if (!selected) return;
  const result = await api(url("/api/job-log", { id: selected }));
  if (selected === state.selectedJob) setOutput("job-output", result.text || "(Noch keine Ausgabe)", true);
}
async function startJob(event) {
  event.preventDefault();
  $("start-job").disabled = true;
  try {
    const result = await api("/api/jobs", { body: { recipe: $("recipe").value, project: $("project").value.trim() || ".", timeout: Number($("timeout").value) } });
    state.selectedJob = result.id;
    notice("Test gestartet. Ausgabe und Ergebnis werden automatisch gespeichert.");
    await refreshJobs();
  } finally { $("start-job").disabled = false; }
}
async function cancelJob() {
  if (!state.selectedJob || !confirm("Diesen Testlauf und seine gestarteten Prozesse abbrechen?")) return;
  const result = await api("/api/cancel", { body: { id: state.selectedJob } });
  notice(result.requested ? "Abbruch angefordert." : "Der Testlauf ist bereits beendet.");
  await refreshJobs();
}
function targetHost() {
  const interfaces = state.network?.interfaces || state.snapshot?.network || [];
  const candidates = interfaces.filter((item) => ["up", "connected"].includes(item.state) && item.address)
    .sort((a, b) => Number(Boolean(b.wifi)) - Number(Boolean(a.wifi)));
  for (const candidate of candidates) {
    const ip = String(candidate.address).split(",")[0].trim();
    if (/^(?:\d{1,3}\.){3}\d{1,3}$/.test(ip) && ip.split(".").every((part) => Number(part) <= 255)) return ip;
  }
  return "rai7.local";
}
function renderCommands() {
  const target = targetHost();
  $("wifi-command").textContent = `ssh -t rai7@${target} sudo nmtui`;
  $("shell-command").textContent = `ssh -t rai7@${target}`;
  $("tunnel-command").textContent = `ssh -N -L 8787:127.0.0.1:8787 rai7@${target}`;
}
async function refreshNetwork() {
  state.network = await api("/api/network");
  const data = state.network;
  const interfaces = data.interfaces || [];
  $("network-rows").replaceChildren(...interfaces.map((item) => {
    const row = node("tr");
    const wifi = item.wifi || ["wifi", "wlan", "wireless"].includes(item.kind);
    row.append(cell(item.name || "—"), cell(wifi ? "WLAN" : "LAN"), cell(item.ssid || "—"), cell(item.address || "—"), cell(item.state || "unbekannt"));
    return row;
  }));
  $("network-empty").hidden = interfaces.length > 0;
  const enabled = data.wifi_enabled;
  $("wifi-status").textContent = `WLAN: ${enabled === "enabled" || enabled === true ? "eingeschaltet" : enabled === "disabled" || enabled === false ? "ausgeschaltet" : enabled === "unavailable" ? "nicht verfügbar" : !enabled || enabled === "unknown" ? "Status unbekannt" : enabled}`;
  const ssh = data.ssh_enabled === true ? "SSH läuft" : data.ssh_enabled === false ? "SSH geschlossen" : "SSH-Status unbekannt";
  const console = data.console_enabled === true ? "Fernkonsole läuft" : data.console_enabled === false ? "Fernkonsole gestoppt" : "Fernkonsole: Dienststatus unbekannt";
  $("remote-readiness").textContent = `${ssh} · ${console}`;
  $("remote-readiness").classList.toggle("active", data.ssh_enabled === true && data.console_enabled === true);
  renderCommands();
}
async function loadDirectory(path) {
  const request = ++state.directoryRequest;
  const result = await api(url("/api/files", { path }));
  if (request !== state.directoryRequest) return;
  state.directory = result.path;
  state.previewRequest += 1;
  $("directory-path").textContent = `workspace / ${result.path}`;
  $("parent-directory").disabled = result.path === ".";
  const entries = [...result.entries].sort((a, b) => Number(b.is_dir) - Number(a.is_dir) || String(a.name).localeCompare(String(b.name), "de"));
  $("file-rows").replaceChildren(...entries.map((item) => {
    const row = node("tr"), controls = cell(null);
    controls.append(action(item.is_dir ? "Öffnen →" : "Vorschau", () => item.is_dir ? loadDirectory(item.path) : previewFile(item.path)));
    row.append(cell((item.is_dir ? "▸  " : "") + item.name, "path"), cell(item.is_dir ? "Ordner" : bytes(item.size)), cell(date(item.modified)), controls);
    return row;
  }));
  $("files-empty").hidden = entries.length > 0;
  $("preview-title").textContent = "TEXTVORSCHAU · bis 256 KiB";
  setOutput("file-preview", "Eine Datei auswählen. Ordner über „Öffnen“ aufrufen.");
}
async function previewFile(path) {
  const request = ++state.previewRequest;
  try {
    const result = await api(url("/api/file", { path }));
    if (request !== state.previewRequest) return;
    $("preview-title").textContent = `TEXTVORSCHAU · ${result.path}`;
    setOutput("file-preview", result.text || "(Leere Datei)");
  } catch (error) {
    if (request === state.previewRequest) setOutput("file-preview", "Vorschau nicht verfügbar: " + error.message);
    throw error;
  }
}
async function refreshServices() {
  state.services = await api("/api/services");
  $("service-rows").replaceChildren(...state.services.map((service) => {
    const row = node("tr"), controls = cell(null), group = node("div", null, "action-group");
    for (const [label, verb] of [["Start", "start"], ["Neustart", "restart"], ["Stop", "stop"]]) {
      group.append(action(label, () => changeService(service.unit, verb), verb === "stop" ? "danger" : ""));
    }
    group.append(action("Log", () => { $("log-unit").value = service.unit; showPage("logs"); }));
    controls.append(group);
    const stateCell = cell(null);
    stateCell.append(node("span", service.state || "unbekannt", "badge" + (service.state === "active" ? " active" : service.state === "failed" ? " error" : "")));
    row.append(cell(service.label || service.unit), cell(service.unit, "path"), stateCell, cell(service.substate || "—"), controls);
    return row;
  }));
  const selected = $("log-unit").value;
  const all = node("option", "Alle Dienste");
  all.value = "";
  $("log-unit").replaceChildren(all, ...state.services.map((service) => {
    const option = node("option", service.label || service.unit);
    option.value = service.unit;
    return option;
  }));
  if (state.services.some((item) => item.unit === selected)) $("log-unit").value = selected;
}
async function changeService(unit, verb) {
  if (state.serviceBusy) { notice("Eine Dienstaktion läuft bereits. Bitte kurz warten."); return; }
  const operation = { start: "starten", restart: "neu starten", stop: "stoppen" }[verb];
  const sensitive = /ssh|NetworkManager|rai7-web/i.test(unit) && verb !== "start";
  const warning = sensitive ? "\n\nDadurch kann dein SSH-/WLAN-Fernzugriff sofort abbrechen. Zum Wiederverbinden ist eventuell der lokale Bildschirm nötig." : "\n\nBestehende Verbindungen können dabei unterbrochen werden.";
  if (!confirm(`${unit} ${operation}?${warning}`)) return;
  state.serviceBusy = true;
  try {
    const result = await api("/api/service", { body: { unit, action: verb, confirm: true }, timeout: 25000 });
    notice(result.message || (result.ok ? "Dienstaktion abgeschlossen." : "Dienstaktion fehlgeschlagen."), !result.ok);
    await refreshServices();
  } finally { state.serviceBusy = false; }
}
async function refreshLogs() {
  const selected = $("log-unit").value;
  const result = await api(url("/api/logs", { unit: selected }));
  if ($("log-unit").value === selected) setOutput("journal", result.text || "Keine lesbaren Einträge vorhanden.", true);
}
async function exportReport() {
  const result = await api("/api/report");
  const blob = new Blob([JSON.stringify(result, null, 2) + "\n"], { type: "application/json" });
  const objectUrl = URL.createObjectURL(blob);
  const link = node("a");
  link.href = objectUrl;
  link.download = `rai7-system-${new Date().toISOString().replaceAll(":", "-").slice(0, 19)}.json`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
  notice("Systembericht zum Herunterladen bereitgestellt.");
}
async function copyCommand(id) {
  try {
    await navigator.clipboard.writeText($(id).textContent);
    notice("Befehl kopiert. In einem Terminal am Dell ausführen.");
  } catch (_error) {
    const selection = window.getSelection(), range = document.createRange();
    range.selectNodeContents($(id));
    selection.removeAllRanges();
    selection.addRange(range);
    notice("Befehl markiert. Mit Strg+C kopieren.");
  }
}
async function poll() {
  if (!state.token || state.polling || document.hidden) return;
  state.polling = true;
  const session = state.session;
  try {
    const snapshot = await api("/api/status");
    if (session !== state.session || !state.token) return;
    renderStatus(snapshot);
    if (state.page === "jobs") await refreshJobs();
    if (state.page === "network") await refreshNetwork();
    if (state.page === "services") await refreshServices();
    if (state.page === "logs") await refreshLogs();
  } catch (error) {
    connection(false);
    if (state.token) $("footer-status").textContent = error.message + " · Angezeigte Werte können veraltet sein";
  } finally { state.polling = false; }
}

$("login-form").addEventListener("submit", (event) => { event.preventDefault(); login($("token").value.trim()); });
$("logout").addEventListener("click", () => logout());
$("logout-mobile").addEventListener("click", () => logout());
$("dismiss-notice").addEventListener("click", () => { $("notice").hidden = true; });
for (const button of document.querySelectorAll("[data-page]")) button.addEventListener("click", () => showPage(button.dataset.page));
for (const button of document.querySelectorAll("[data-goto]")) button.addEventListener("click", () => showPage(button.dataset.goto));
for (const button of document.querySelectorAll("[data-copy]")) button.addEventListener("click", () => handle(() => copyCommand(button.dataset.copy)));
$("recipe").addEventListener("change", recipeDescription);
$("job-form").addEventListener("submit", (event) => handle(() => startJob(event)));
$("cancel-job").addEventListener("click", () => handle(cancelJob));
$("network-refresh").addEventListener("click", () => handle(refreshNetwork));
$("services-refresh").addEventListener("click", () => handle(refreshServices));
$("files-refresh").addEventListener("click", () => handle(() => loadDirectory(state.directory)));
$("parent-directory").addEventListener("click", () => handle(() => {
  const parts = state.directory.split("/").filter((part) => part && part !== ".");
  parts.pop();
  return loadDirectory(parts.join("/") || ".");
}));
$("use-project").addEventListener("click", () => { $("project").value = state.directory; showPage("jobs"); notice(`Testprojekt: ${state.directory}`); });
$("log-unit").addEventListener("change", () => handle(refreshLogs));
$("logs-refresh").addEventListener("click", () => handle(refreshLogs));
$("export-report").addEventListener("click", () => handle(exportReport));
$("shell-open").addEventListener("click", () => { renderCommands(); $("shell-dialog").showModal(); });
$("shell-close").addEventListener("click", () => $("shell-dialog").close());
document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
document.addEventListener("keydown", (event) => {
  if (state.token && event.altKey && /^[1-6]$/.test(event.key)) {
    event.preventDefault();
    showPage(Object.keys(pages)[Number(event.key) - 1]);
  }
});
setInterval(poll, 3000);
try { const stored = sessionStorage.getItem("rai7-console-token"); if (stored) login(stored); }
catch (_error) { /* Explicit login remains available without browser storage. */ }
