const states = {
  waiting: "Waiting", needs_review: "Needs review",
  passed_on_rerun: "Passed on retry", repeated_failure: "Repeated failure",
};
const labels = {
  test_failure: "Test failure", runner_error: "Runner error",
  dependency_error: "Dependency error", unknown: "Unknown cause",
};
const modes = {baseline: "Rules", openai: "OpenAI", "llama.cpp": "llama.cpp", ollama: "Ollama"};

function badge(status) {
  return node("span", "badge " + status, icon(status), states[status]);
}

const mobile = matchMedia("(max-width: 760px)");
const main = document.querySelector("main");
const actions = document.querySelector(".actions");
const statusNames = {"": "All statuses", attention: "Needs attention", ...states};
let items = [];
const initialStatus = new URLSearchParams(location.search).get("status");
let filter = initialStatus && Object.hasOwn(statusNames,initialStatus) ? initialStatus : "";
function matchesStatus(item, value) {
  return value === "attention" ? ["needs_review", "repeated_failure"].includes(item.status)
    : !value || item.status === value;
}
let oldest = false;
const initialRun = new URLSearchParams(location.search).get("run");
if (initialRun && /^\d+$/.test(initialRun)) $("search").value = initialRun;
let selected = new URLSearchParams(location.search).get("incident") || "";
let current = null;
let tab = "timeline";
let requestNumber = 0;
let toastTimer;
let loading = false;
let loaded = false;

function control(symbol, label, handler) {
  const button = node("button", "icon", icon(symbol));
  button.title = label;
  button.setAttribute("aria-label", label);
  button.onclick = handler;
  return button;
}

function notify(text) {
  clearTimeout(toastTimer);
  $("toast").textContent = text;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 2300);
}

async function copy(text, message) {
  try {
    await navigator.clipboard.writeText(text);
    notify(message);
  } catch {
    notify("Clipboard unavailable. Select and copy the text manually.");
  }
}

function sourceName(event) {
  return event.identity?.repository || (event.source === "file" ? "Imported log" : "Local fixtures");
}

function statusMessage(item) {
  const first = item.timeline.find(e => e.step === "waiting_for_rerun");
  const rerun = item.timeline.find(e => e.step === "rerun_recorded");
  if (rerun?.identity?.repair_of && item.status === "passed_on_rerun")
    return "CI passed on repair commit " + rerun.identity.head_sha.slice(0, 10) + " in run #" + rerun.identity.run + ".";
  if (item.status === "waiting") return "Waiting for a rerun until " + dateText(item.deadline_epoch, true) + ".";
  if (item.status === "passed_on_rerun") return "The rerun passed after the initial failure.";
  if (item.status === "repeated_failure") return "Both attempts failed with the same diagnosis.";
  if (!rerun) return "The deadline passed without an eligible rerun.";
  if ([first.diagnosis.label, rerun.analysis?.diagnosis.label].includes("unknown"))
    return "Review the evidence to identify the cause of the failure.";
  return "The diagnosis changed from " + labels[first.diagnosis.label].toLowerCase() +
    " to " + labels[rerun.analysis.diagnosis.label].toLowerCase() + " on rerun.";
}

function highlight(text) {
  const code = node("code", "");
  const tokens = text.split(/(\b\w*(?:Error|Exception)\b|\b(?:fail(?:ed|ure)?|disconnected|No space left on device)\b|\b\d+\b)/gi);
  tokens.forEach((token, index) => {
    if (index % 2 === 0) code.append(token);
    else code.append(node("span", /^\d+$/.test(token) ? "literal" : "problem", token));
  });
  return code;
}

function evidence(analysis) {
  const cited = new Set(analysis.diagnosis.line_ids);
  const lines = Object.entries(analysis.evidence);
  if (!lines.length) return node("p", "hint", "No supporting log lines selected.");
  const plain = lines.map(([id, text]) => id + "  " + text).join("\n");
  const box = node("div", "log", node("div", "logbar", icon("terminal"), analysis.summary ? "Job summary" : "Log evidence",
    node("span", "count", cited.size + " cited"),
    control("copy", "Copy evidence", () => copy(plain, "Evidence copied"))));
  for (const [id, text] of lines) {
    const row = node("div", "line", node("span", "number", id), highlight(text));
    if (cited.has(Number(id))) {
      row.classList.add("cited");
      row.title = "Line " + id + " cited in diagnosis";
    }
    box.append(row);
  }
  return box;
}

function eventDetails(event, analysis) {
  const details = node("details", "", node("summary", "", icon("arrow"), "Event details"));
  details.dataset.event = event.event_id;
  const fields = [
    ["Event ID", event.event_id],
    ["Source", event.source || "fixture"],
    ["Worker attempt", event.processing_attempt],
    ["Job ID", event.identity?.job_id],
    ["Workflow run", event.identity?.run],
    ["Commit", event.identity?.head_sha],
    ["Received", event.received != null ? new Date(event.received * 1000).toISOString() : null],
    ["Model", analysis?.model],
    ["Fallback reason", analysis?.fallback_reason],
  ];
  const list = node("dl", "fields");
  for (const [key, value] of fields) {
    if (value != null) list.append(node("div", "", node("dt", "", key), node("dd", "", String(value))));
  }
  details.append(list);
  return details;
}

function timelineEntry(event) {
  const first = event.step === "waiting_for_rerun";
  const analysis = first ? event : event.analysis;
  let title = "Rerun failed";
  let symbol = "rerun";
  if (first) {
    title = "Initial failure";
    symbol = "repeated_failure";
  } else if (event.step === "rerun_timeout") {
    title = "Rerun deadline reached";
    symbol = "waiting";
  } else if (event.step === "ignored_event") {
    title = "Event ignored";
    symbol = "file";
  } else if (event.status === "passed_on_rerun") {
    title = "Rerun passed";
    symbol = event.status;
  }
  if (event.identity?.repair_of && event.step === "rerun_recorded")
    title = event.status === "passed_on_rerun" ? "Repair passed CI" : "Repair failed CI";
  const heading = node("div", "event-title", node("h3", "", title));
  if (event.run_attempt) heading.append(node("span", "attempt", "Attempt " + event.run_attempt));
  const time = node("time", "", dateText(event.received));
  time.title = dateText(event.received, true);
  heading.append(time);
  const body = node("div", "event-body", heading);
  const id = event.identity;
  if (event.source === "github" && id?.run && id?.job_id && id?.head_sha) {
    const href = "https://github.com/" + id.repository + "/actions/runs/" + id.run + "/job/" + id.job_id;
    body.append(anchor(href, "hint", id.head_sha.slice(0, 10) + " · Run #" + id.run));
  }
  if (analysis) {
    const provider = modes[analysis.mode] || analysis.mode;
    const model = analysis.model === "qwen2.5-0.5b-instruct-q4_0" ? "Qwen2.5 0.5B" : analysis.model;
    const source = event.fallback ? "Rules fallback" : model || provider;
    const stages = analysis.strategy === "single" ? " · Single pass" :
      analysis.strategy === "two_stage" ? " · Evidence → Diagnosis" : "";
    const modelLabel = node("span", "provider", icon("cpu"), source + stages);
    modelLabel.title = [provider, analysis.model, analysis.fallback_reason].filter(Boolean).join(" · ");
    body.append(node("div", "finding", node("span", "diagnosis", labels[analysis.diagnosis.label]), modelLabel),
      evidence(analysis));
    if (analysis.summary) body.append(node("p", "hint", "Only job and step names were available for this analysis."));
    else if (event.identity?.evidence_source === "job_log") body.append(node("p","hint","Evidence from the public GitHub Actions job log."));
  }
  if (event.reason) body.append(node("p", "hint", event.reason.replaceAll("_", " ")));
  if (event.event_id) body.append(eventDetails(event, analysis));
  return node("li", "event", node("span", "marker " + symbol, icon(symbol)), body);
}

function comparison(first, rerun) {
  const table = node("table", "comparison");
  table.setAttribute("aria-label", "Attempt comparison");
  const header = node("tr", "");
  for (const label of ["", "Initial failure", rerun.identity?.repair_of ? "Repair" : "Rerun"]) {
    const th = node("th", "", label);
    th.scope = "col";
    header.append(th);
  }
  table.append(node("thead", "", header));
  const body = node("tbody", "");
  const after = rerun.analysis;
  const rows = [
    ["Result", "Failed", after ? "Failed" : "Passed"],
    ["Diagnosis", labels[first.diagnosis.label], after ? labels[after.diagnosis.label] : "No failure"],
    ["Cited lines", first.diagnosis.line_ids.length, after ? after.diagnosis.line_ids.length : "—"],
    ["Received", dateText(first.received) || "—", dateText(rerun.received) || "—"],
  ];
  for (const [label, before, next] of rows) {
    const key = node("th", "", label);
    key.scope = "row";
    const changed = before !== next && label !== "Received";
    body.append(node("tr", "", key, node("td", "", before), node("td", changed ? "changed" : "", next)));
  }
  table.append(body);
  return table;
}

function repairPanel(item) {
  const {prompt,targets,request} = item.repair;
  const copyPrompt = control("copy","Copy failure brief",()=>copy(prompt,"Copied"));
  copyPrompt.append("Copy brief");
  const details = node("details","repair",
    node("summary","",icon("cpu"),"Failure brief", node("span","count",request ? request.status :
      targets.length ? "Session matched" : "Copy available")));
  details.dataset.event = "repair";
  const actions = node("div","repairActions");
  const info = node("p","hint","");
  if (request) {
    info.textContent = request.agent + " · " + (request.message || "Request " + request.status) +
      (request.case_id !== item.case_id ? " Another job on this commit already requested a repair." : "");
  } else if (targets.length) {
    info.textContent = "Sending starts an agent turn that may edit files and use paid credits.";
    const names = {codex:"Codex",claude:"Claude Code",opencode:"OpenCode",cursor:"Cursor"};
    for (const target of targets) {
      const name = names[target.agent] + " · …" + target.suffix;
      const send = node("button","sendRepair","Send to " + name);
      send.onclick = async () => {
        if (!window.confirm("Start a repair in " + name + "? This can edit the checkout and use paid credits.")) return;
        for (const btn of actions.children) btn.disabled = true;
        try {
          await api("/api/repair",{action:"send",case_id:item.case_id,link:target.id,confirm:true});
          info.textContent = "Repair queued";
          if (selected === item.case_id) await select(item.case_id);
        } catch (error) { info.textContent = error.message; }
      };
      actions.append(send);
    }
  } else if (item.status === "waiting") {
    info.append("No active session matched this build. ",anchor("/repositories","","Manage agent connections"));
  } else {
    info.textContent = "This incident has finished tracking. The initial diagnosis is available for reference.";
  }
  const briefTitle = item.status === "passed_on_rerun" ? "Initial diagnosis" : "Repair prompt";
  details.append(node("div","raw",node("div","logbar",briefTitle,copyPrompt),
    node("pre","",prompt)),info,actions);
  return details;
}

function displayTab() {
  const panel = $("panel");
  for (const button of document.querySelectorAll(".tab")) {
    button.setAttribute("aria-pressed", String(button.dataset.tab === tab));
  }
  if (tab === "json") {
    const text = JSON.stringify(current, null, 2);
    const button = control("copy", "Copy incident JSON", () => copy(text, "Incident JSON copied"));
    button.append("Copy JSON");
    panel.replaceChildren(node("div", "raw", node("div", "logbar", icon("json"), "Incident JSON", button),
      node("pre", "", text)));
    return;
  }
  const entries = current.timeline.filter(e => tab === "timeline" ||
    ["waiting_for_rerun", "rerun_recorded"].includes(e.step));
  panel.replaceChildren(node("ol", tab, ...entries.map(timelineEntry)));
  if (tab === "compare") panel.prepend(comparison(...entries));
}

function renderDetail(item) {
  const expanded = new Set([...document.querySelectorAll("details[open]")].map(el => el.dataset.event));
  current = item;
  const first = item.timeline.find(e => e.step === "waiting_for_rerun");
  const id = first.identity || {};
  $("trail").replaceChildren(icon("repo"), node("span", "", sourceName(first)), icon("arrow"),
    node("span", "", id.workflow || "CI"));
  if (id.run) $("trail").append(icon("arrow"), node("span", "run", "Run #" + id.run));
  const title = node("div", "title", node("h2", "", id.job || item.case_id), badge(item.status));
  const meta = node("div", "meta");
  if (id.branch) meta.append(node("span", "", icon("branch"), id.branch));
  meta.append(node("span", "", icon("calendar"), dateText(first.received, true) || "Time unavailable"));
  const tabs = node("div", "tabs");
  tabs.setAttribute("role", "group");
  tabs.setAttribute("aria-label", "Incident views");
  const canCompare = item.timeline.some(event => event.step === "rerun_recorded");
  if (!canCompare && tab === "compare") tab = "timeline";
  for (const [key, label] of [["timeline", "Timeline"], ["compare", "Compare"], ["json", "JSON"]]) {
    if (key === "compare" && !canCompare) continue;
    const button = node("button", "tab", icon(key), label);
    button.dataset.tab = key;
    button.onclick = () => { tab = key; displayTab(); };
    tabs.append(button);
  }
  const panel = node("div", "");
  panel.id = "panel";
  $("detail").replaceChildren(title, meta, node("p", "outcome", statusMessage(item)), tabs, panel);
  if (item.repair) {
    const repair = repairPanel(item);
    repair.open = expanded.has("repair");
    tabs.before(repair);
  }
  displayTab();
  for (const el of panel.querySelectorAll("details")) el.open = expanded.has(el.dataset.event);
}

function searched() {
  const query = $("search").value.trim().toLowerCase();
  return items.filter(item => [item.case_id, item.diagnosis, labels[item.diagnosis],
    sourceName(item), ...Object.values(item.identity)].join(" ").toLowerCase().includes(query));
}

function filtered() {
  const matches = searched().filter(item => matchesStatus(item, filter));
  return oldest ? matches.reverse() : matches;
}

function closeFilters() {
  $("menu").hidden = true;
  $("filter").setAttribute("aria-expanded", "false");
}

function showFilters() {
  const matches = searched();
  const buttons = Object.entries(statusNames).map(([key, label]) => {
    const count = matches.filter(item => matchesStatus(item, key)).length;
    const button = node("button", key, icon(key === "attention" ? "needs_review" : key || "inbox"), label, node("span", "count", count));
    button.setAttribute("aria-pressed", String(filter === key));
    button.onclick = () => {
      filter = key;
      closeFilters();
      $("filter").focus();
      update();
    };
    return button;
  });
  $("menu").replaceChildren(...buttons);
  $("menu").hidden = false;
  $("filter").setAttribute("aria-expanded", "true");
  $("menu").querySelector('[aria-pressed="true"]').focus();
}

function renderList() {
  const matches = filtered();
  $("total").textContent = matches.length;
  $("active-filter").hidden = !filter;
  $("active-filter").replaceChildren(statusNames[filter], icon("close"));
  $("filter").classList.toggle("active", !!filter);
  const index = matches.findIndex(item => item.case_id === selected);
  actions.hidden = index < 0;
  $("prev").disabled = index <= 0;
  $("next").disabled = index < 0 || index === matches.length - 1;
  $("link").disabled = !current;
  const focused = document.activeElement.dataset.case;
  const buttons = matches.map(item => {
    const id = item.identity;
    const time = node("time", "", age(item.received));
    time.title = dateText(item.received, true);
    const row = node("button", "incident " + item.status,
      node("div", "spread", node("strong", "", id.job || item.case_id), time),
      node("div", "repo", sourceName(item), id.run ? node("span", "", "#" + id.run) : ""),
      node("span", "state", icon(item.status), states[item.status]));
    row.dataset.case = item.case_id;
    row.setAttribute("aria-current", String(selected === item.case_id));
    row.onclick = () => openCase(item.case_id);
    return row;
  });
  $("list").replaceChildren(...buttons);
  if (focused) buttons.find(b => b.dataset.case === focused)?.focus({preventScroll: true});
  if (!matches.length) {
    const empty = node("div", "empty", icon("inbox"), items.length ? "No matching incidents" : "No incidents yet");
    if (items.length) {
      const clear = node("button", "clear", "Clear filters");
      clear.onclick = () => { $("search").value = filter = ""; update(); };
      empty.append(clear);
    }
    $("list").append(empty);
  }
}

async function get(url) {
  const response = await sessionFetch(url, {signal: AbortSignal.timeout(8000)});
  if (response.status === 401) loginRedirect();
  if (!response.ok) throw new Error("Unavailable");
  return response.json();
}

function connection(ok) {
  $("connection").textContent = ok ? "Connected" : "Reconnecting";
  $("connection").classList.toggle("online", ok);
  $("error").hidden = ok;
}

function openCase(id) {
  document.body.classList.add("open");
  main.scrollTop = 0;
  select(id, true);
}

function navigate(offset) {
  const matches = filtered();
  const index = matches.findIndex(item => item.case_id === selected);
  const next = matches[index + offset];
  if (!next) return;
  openCase(next.case_id);
  document.querySelector('[aria-current="true"]')?.scrollIntoView({block: "nearest"});
}

async function select(id, focus = false, redrawList = true) {
  const token = ++requestNumber;
  const changed = selected !== id;
  selected = id;
  if (!id || changed) {
    current = null;
    $("trail").replaceChildren();
    $("detail").replaceChildren(node("div", "empty", icon("inbox"),
      id ? "Loading timeline…" : items.length ? "No matching incidents" :
        anchor("/runs", "return-home", "Track a failed workflow run", icon("right"))));
    if (!id) document.body.classList.remove("open");
    main.scrollTop = 0;
  }
  if (redrawList || changed) renderList();
  if (!id) return true;
  try {
    const item = await get("/api/incident?id=" + encodeURIComponent(id));
    if (token !== requestNumber) return false;
    if (JSON.stringify(item) !== JSON.stringify(current)) renderDetail(item);
    $("link").disabled = false;
    if (focus && mobile.matches) $("detail").focus({preventScroll: true});
    if (location.search && location.href !== incidentURL()) history.replaceState(null, "", incidentURL());
    connection(true);
    return true;
  } catch {
    if (token === requestNumber) {
      connection(false);
      if (!current) $("detail").replaceChildren(node("div", "empty", "Waiting for incident data…"));
    }
    return false;
  }
}

function incidentURL() {
  const url = new URL("/inbox", location.origin);
  url.searchParams.set("incident", selected);
  if (filter) url.searchParams.set("status", filter);
  if (initialRun && initialRun === $("search").value) url.searchParams.set("run", initialRun);
  return url.href;
}

function update() {
  const matches = filtered();
  return select(matches.some(item => item.case_id === selected) ? selected : matches[0]?.case_id || "");
}

async function refresh(manual = false) {
  if (loading) return;
  loading = true;
  if (manual) $("refresh").classList.add("busy");
  try {
    const response = await get("/api/incidents");
    const changed = !loaded || JSON.stringify(items) !== JSON.stringify(response.items);
    items = response.items;
    $("workspace").textContent = response.demo ? "Demo workspace" : "Local workspace";
    $("workspace").classList.toggle("demo", response.demo);
    if (!loaded && selected) {
      if (items.some(item => item.case_id === selected)) document.body.classList.add("open");
      else notify("That incident is no longer in the inbox.");
    }
    loaded = true;
    if (!filtered().length) connection(true);
    if (!changed && current) {
      if (!await select(selected, false, false)) return;
      const matches = filtered();
      document.querySelectorAll(".incident time").forEach((t, i) => { t.textContent = age(matches[i].received); });
    } else if (!await update()) return;
    if (manual) notify("Inbox refreshed");
  } catch {
    connection(false);
    if (!loaded) $("list").replaceChildren(node("div", "empty", "Waiting for the inbox server…"));
  } finally {
    loading = false;
    $("refresh").classList.remove("busy");
  }
}

function back() {
  document.body.classList.remove("open");
  document.querySelector('[aria-current="true"]')?.focus();
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const dark = theme === "dark";
  $("theme").replaceChildren(icon(dark ? "sun" : "moon"));
  $("theme").title = dark ? "Use light theme" : "Use dark theme";
  $("theme").setAttribute("aria-label", $("theme").title);
}

for (const element of document.querySelectorAll("[data-icon]")) {
  element.prepend(icon(element.dataset.icon));
  if (element.title) element.setAttribute("aria-label", element.title);
}
setTheme("dark");
try { if (localStorage.getItem("inbox-theme") === "light") setTheme("light"); } catch {}
$("theme").onclick = () => {
  setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  try { localStorage.setItem("inbox-theme", document.documentElement.dataset.theme); } catch {}
};
$("sort").onclick = () => {
  oldest = !oldest;
  $("sort").replaceChildren(icon(oldest ? "oldest" : "sort"), oldest ? "Oldest first" : "Newest first");
  $("list").scrollTop = 0;
  update();
};
$("keys").onclick = () => $("shortcuts").showModal();
$("close").onclick = () => $("shortcuts").close();
$("back").onclick = back;
$("prev").onclick = () => navigate(-1);
$("next").onclick = () => navigate(1);
$("link").onclick = () => copy(incidentURL(), "Incident link copied");
$("refresh").onclick = () => refresh(true);
$("filter").onclick = () => $("menu").hidden ? showFilters() : closeFilters();
$("active-filter").onclick = () => { filter = ""; update(); $("filter").focus(); };
$("active-filter").setAttribute("aria-label", "Remove status filter");
$("search").oninput = update;
document.addEventListener("click", event => {
  if (!event.target.closest("#menu, #filter")) closeFilters();
});
document.addEventListener("focusin", event => {
  if (!event.target.closest("#menu, #filter")) closeFilters();
});
document.addEventListener("keydown", event => {
  if ($("shortcuts").open || event.altKey || event.ctrlKey || event.metaKey) return;
  if (event.key === "Escape" && !$("menu").hidden) {
    closeFilters();
    $("filter").focus();
    return;
  }
  if (document.activeElement === $("search")) {
    if (event.key === "Enter" && selected) {
      $("search").blur();
      openCase(selected);
    }
    return;
  }
  switch (event.key.toLowerCase()) {
    case "escape": if (mobile.matches) back(); break;
    case "/":
      event.preventDefault();
      document.body.classList.remove("open");
      $("search").focus();
      break;
    case "j": navigate(1); break;
    case "k": navigate(-1); break;
    case "r": refresh(true); break;
    case "?": $("shortcuts").showModal(); break;
  }
});
refresh();
setInterval(() => { if (!document.hidden && $("menu").hidden) refresh(); }, 5000);
