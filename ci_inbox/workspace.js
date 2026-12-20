"use strict";
const pages = {
  overview: ["Build dashboard", ""],
  repositories: ["Repositories", "Manage connections and choose whose activity appears in your feed."],
  activity: ["All activity", "Follow recent pushes, pull requests, and workflow runs.", "all"],
  pulls: ["Pull requests", "Check CI results for the latest commit and open related incidents.", "pull"],
  pushes: ["Pushes", "See who pushed code and which branches changed.", "push"],
  runs: ["Workflow runs", "Track GitHub Actions results and open related incidents.", "run"],
  settings: ["Settings", "GitHub connection, local worker and display preferences."],
};
const scopes = {all: "Maintainer · all contributors", mine: "All my activity", pull: "My pull requests", push: "My pushes"};
const page = location.pathname.slice(1);
const [title, description, kind] = pages[page];
const stateNames = {needs_review: "Needs review", repeated_failure: "Repeated failure", waiting: "Waiting", passed_on_rerun: "Passed on retry"};
const pretty = status => stateNames[status] || status[0].toUpperCase() + status.slice(1).replaceAll("_", " ");
const statusTag = status => node("span", "tag " + status, pretty(status));
const text = (value, cls = "") => node("p", cls, value);
const block = (cls, ...children) => node("div", cls, ...children);
const heading = value => node("h2", "", value);
const timeLabel = epoch => {
  const time = node("time", "", age(epoch));
  time.title = dateText(epoch, true);
  return time;
};
const button = (label, symbol, callback, cls = "btn") => {
  const el = node("button", cls, label);
  if (symbol) el.prepend(icon(symbol));
  el.type = "button";
  el.onclick = callback;
  return el;
};
function select(id, label, values, value) {
  const el = node("select", "");
  el.id = id;
  el.setAttribute("aria-label", label);
  for (const [key, name] of Object.entries(values)) el.add(new Option(name, key));
  if (Object.hasOwn(values, value)) el.value = value;
  return el;
}
const query = new URLSearchParams(location.search);
let data, last, toastTimer, version = 0, limit = 40;
const sampleRepo = name => data.repositories.some(repo => repo.name === name && repo.sample);
const review = item => item.status === "needs_review" || item.status === "repeated_failure";
const incidentURL = item => "/inbox?incident=" + encodeURIComponent(item.case_id);
const githubURL = name => "https://github.com/" + name;
function external(url, cls, ...children) {
  const el = anchor(url, cls, ...children, icon("external"));
  el.target = "_blank";
  el.rel = "noopener noreferrer";
  return el;
}
function notify(message) {
  $("toast").textContent = message;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("toast").hidden = true, 3600);
}
function theme(light) {
  document.documentElement.dataset.theme = light ? "light" : "dark";
  $("theme").replaceChildren(icon(light ? "moon" : "sun"));
  $("theme").title = "Use " + (light ? "dark" : "light") + " theme";
  $("theme").setAttribute("aria-label", $("theme").title);
}
function toggleTheme() {
  theme(document.documentElement.dataset.theme !== "light");
  try { localStorage.setItem("inbox-theme", document.documentElement.dataset.theme); } catch {}
  if (page === "settings" && data) render();
}
try { theme(localStorage.getItem("inbox-theme") === "light"); } catch { theme(false); }
function menu(open) {
  $("rail").classList.toggle("open", open);
  $("menu").setAttribute("aria-expanded", open);
  $("curtain").hidden = !open;
  document.querySelector(".body").inert = open;
  if (open) document.querySelector("nav a").focus();
  else $("menu").focus();
}
$("menu").onclick = () => menu(true);
$("curtain").onclick = () => menu(false);
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !$("curtain").hidden) menu(false);
});
matchMedia("(max-width:800px)").onchange = () => { if (!$("curtain").hidden) menu(false); };
$("theme").onclick = toggleTheme;
$("logout").onclick = async () => {
  try {
    await api("/api/logout", {});
    if (data?.authenticated) await Clerk.signOut({redirectUrl:"/"});
    else location.replace("/");
  }
  catch (error) { notify(error.message); }
};
$("refresh").onclick = () => load(true);
$("close").onclick = $("cancel").onclick = () => $("modal").close();
$("title").textContent = title;
$("crumb").append(title);
$("description").textContent = description;
document.title = title + " · CI Failure Inbox";
document.querySelector('aside a[href="' + location.pathname + '"]').setAttribute("aria-current", "page");

function connectButton() {
  if (data.sample) {
    if (data.demoOnly) return anchor("/settings", "btn", icon("settings"), "Demo settings");
    return anchor("/login?next=/repositories%3Fconnect=1", "btn primary", icon("plus"), "Connect a repository");
  }
  return button("Connect repository", "plus", () => dialog("connect"), "btn primary");
}
async function change(payload, el) {
  if (el) el.disabled = true;
  try {
    const result = await api("/api/repositories", payload);
    await load(false, true);
    const message = {scope:"Preferences saved", pause:"Monitoring paused", resume:"Monitoring resumed",
      sync:"Activity updated", connect:"Connected", disconnect:"Disconnected",
      watch:"Watching new PR failures", unwatch:"Stopped watching new failures"};
    notify(message[payload.action] + " · " + result.name);
  } catch (err) {
    if (!el) throw err;
    notify(err.message);
    await load(false, true);
  } finally { if (el) el.disabled = false; }
}
function scopeOptions() {
  return data.handle ? scopes : {all: scopes.all};
}

async function repositoryPicker(slot, input) {
  slot.append(text("Loading public repositories…", "hint"));
  try {
    const {names} = await api("/api/github/repositories");
    const available = names.filter(name => !data.repositories.some(repo => repo.name === name));
    if (!available.length) {
      slot.replaceChildren(text("No other public repositories found for @" + data.handle + ".", "hint"));
      return;
    }
    const options = Object.fromEntries(available.map(name => [name, name]));
    const picker = select("githubPicker", "Your public repositories", {"":"Choose a repository…", ...options}, "");
    picker.onchange = () => { input.value = picker.value; };
    input.oninput = () => { picker.value = ""; };
    slot.replaceChildren(node("label", "", "From @" + data.handle, picker));
  } catch (error) { slot.replaceChildren(text(error.message,"hint")); }
}

function profileButton(label) {
  if (data.local) {
    if (!data.githubConfigured) return anchor("/settings","more","Set up GitHub",icon("right"));
    return button("Connect GitHub","link",()=>{
      try { sessionStorage.setItem("github-connect","start"); } catch {}
      location.assign("/login");
    });
  }
  return button(label, "user", () => {
    if ($("modal").open) $("modal").close();
    Clerk.openUserProfile();
  });
}

function dialog(action, name = "") {
  const add = action === "connect";
  $("dialogTitle").textContent = add ? "Connect repository" : "Disconnect repository?";
  $("formError").textContent = "";
  $("confirm").className = "btn " + (add ? "primary" : "danger");
  $("confirm").textContent = add ? "Connect repository" : "Disconnect";
  $("fields").replaceChildren();
  if (add) {
    const input = node("input", "");
    input.placeholder = "owner/repo or GitHub URL";
    input.required = true;
    input.id = "repoInput";
    input.maxLength = 180;
    input.autocomplete = "off";
    input.spellcheck = false;
    const scope = select("scope", "Monitoring scope", scopeOptions(), "all");
    const picker = block("picker");
    if (canManage() && data.handle) repositoryPicker(picker,input);
    if (canManage() && !data.handle) picker.append(profileButton("Link GitHub in connected accounts"));
    $("fields").append(text("Enter a public GitHub repository. This connection only reads public activity."), picker,
      node("label", "", "Repository", input), node("label", "", "Monitoring scope", scope),
      text(data.handle ? "Personal views match @" + data.handle + "." : "Link GitHub to enable personal views. You can monitor public repositories now.", "hint"));
  } else {
    $("fields").append(text("Remove " + name + " and its saved activity and PR reviews from this workspace? Existing incidents will stay in your inbox."));
  }
  $("form").onsubmit = async event => {
    event.preventDefault();
    $("formError").textContent = "";
    const controls = [...$("modal").querySelectorAll("button, input, select")];
    controls.forEach(el => el.disabled = true);
    $("modal").oncancel = e => e.preventDefault();
    const label = $("confirm").textContent;
    $("confirm").textContent = add ? "Reading GitHub…" : "Disconnecting…";
    try {
      await change(add ? {action, name:$("repoInput").value, scope:$("scope").value} : {action, name});
      $("modal").close();
    } catch (error) { $("formError").textContent = error.message; }
    finally {
      controls.forEach(el => el.disabled = false);
      $("modal").oncancel = null;
      $("confirm").textContent = label;
    }
  };
  $("modal").showModal();
  $(add ? "repoInput" : "cancel").focus();
}
function empty(symbol, label, detail, ...actions) {
  return block("empty", icon(symbol), heading(label), text(detail), ...actions);
}
function onboarding() {
  if (data.sample) return empty("repo", "No sample repositories left", "Restart the server to restore example data.");
  if (data.local) {
    const input = node("input","");
    input.placeholder = "owner/repository or GitHub URL";
    input.setAttribute("aria-label","Public GitHub repository");
    input.required = true;
    input.maxLength = 180;
    input.spellcheck = false;
    const submit = node("button","btn primary",icon("plus"),"Add repository");
    const error = text("","problem");
    error.setAttribute("role","alert");
    const form = node("form","firstRepo",input,submit);
    form.onsubmit = async event=>{
      event.preventDefault();
      submit.disabled = input.disabled = true;
      error.textContent = "Reading GitHub…";
      try { await change({action:"connect",name:input.value.trim(),scope:"all"}); }
      catch (err) { error.textContent = err.message; }
      finally { submit.disabled = input.disabled = false; }
    };
    return node("section","firstSetup",icon("repo"),heading("Add your first repository"),
      text("Follow GitHub Actions runs, pull requests and pushes from a public repository."),form,error,
      block("buttons",data.handle ? button("Choose from @"+data.handle,"link",()=>dialog("connect"),"more") :
        profileButton(),text("Optional for public repositories.","hint")));
  }
  return empty("repo", "Monitor your first repository",
    "Connect a public GitHub repository to follow pull requests, code pushes, and workflow runs.",
    block("buttons", connectButton(), anchor("/login?sample=1", "btn", "Explore sample data")));
}
function panel(label, href, children) {
  const symbol = {"/runs":"run","/activity":"timeline","/inbox":"inbox"}[href] || "stack";
  return node("section", "panel", block("panelTitle", icon(symbol),heading(label),
    anchor(href, "more", "View all", icon("arrow"))), ...children);
}
function incidentRow(item) {
  return anchor(incidentURL(item), "row",
    block("symbol " + item.status, icon(item.status)),
    block("grow", node("b", "", item.identity.job || item.case_id),
      block("sub", item.identity.repository || item.source, " · ", pretty(item.diagnosis))),
    statusTag(item.status), timeLabel(item.received));
}
function activityRow(item, compact = false) {
  const {repository, kind, title, ref, status, branch, actor, occurred} = item;
  const shortRef = kind === "push" ? ref.slice(0, 7) : "#" + ref;
  const parts = {"pull":"/pull/", "push":"/commit/", "run":"/actions/runs/"};
  const url = githubURL(repository) + parts[kind] + encodeURIComponent(ref.split(":")[0]);
  const linked = kind === "run" ? data.incidents.filter(inc =>
    inc.identity.repository === repository && String(inc.identity.run) === ref) : [];
  const refLabel = node("span", "ref", shortRef);
  const name = node("b", "", title, refLabel);
  const activityMeta = [repository, "@"+actor];
  if (branch && title!=="Push to "+branch) activityMeta.push(branch);
  const children = [block("symbol " + kind, icon(kind)),
    block("grow", name, block("sub", activityMeta.join("  ·  "))),
    statusTag(status), timeLabel(occurred)];
  if (!compact && kind === "pull" && canManage()) {
    const saved = data.reviews.find(record => record.repository === repository && String(record.number) === ref &&
      (!item.head || record.revision.split(".")[0] === item.head) && (!item.base || record.revision.split(".")[1] === item.base));
    if (item.head) {
      const runs = item.runs || [];
      const details = node("details", "pullRuns",
        node("summary","",runs.length ? "CI · " + runs.length + (runs.length === 1 ? " run · " : " runs · ") + item.head.slice(0,7) :
          "No runs observed for " + item.head.slice(0,7)));
      for (const run of runs) {
        const incident = data.incidents.find(i => i.identity.repository === repository && String(i.identity.run) === run.ref);
        const target = incident ? anchor("/inbox?run="+encodeURIComponent(run.ref),"more","Open incidents",icon("arrow")) :
          external(githubURL(repository)+"/actions/runs/"+run.ref,"more","GitHub");
        details.append(block("runLine",statusTag(run.status),node("span","grow",run.title+" · Attempt "+run.attempt),target));
      }
      children[1].append(runs.length ? details : block("sub","No runs observed for "+item.head.slice(0,7)));
    }
    children.push(button(saved ? "View review" : "Analyze PR", "cpu",
      () => saved ? readReview(saved) : openReview(item), "more reviewAction"));
  }
  if (!compact && linked.length) {
    const multiple = linked.length > 1;
    children.push(anchor(multiple ? "/inbox?run=" + encodeURIComponent(ref) : incidentURL(linked[0]),
      "more", multiple ? linked.length + " incidents" : "Incident", icon("arrow")));
  }
  else if (!compact && kind === "run" && ["failure","timed_out"].includes(status) && !data.sample) {
    const pending = data.queued.some(job => job.repository === repository && String(job.run) === ref);
    const repo = data.repositories.find(r => r.name === repository);
    if (pending) children.push(statusTag("queued"));
    else if (!repo.paused) {
      const send = button("Track failure", "inbox", async () => {
        send.disabled = true;
        try {
          const result = await api("/api/repositories", {action:"import", name:repository, run:ref});
          notify(result.count ? "Queued for diagnosis and rerun tracking." : "Already imported");
          await load(false, true);
        } catch (err) { notify(err.message); }
        finally { send.disabled = false; }
      }, "more");
      send.title = "Analyze failed jobs and automatically check for their first rerun";
      children.push(send);
    }
  }
  if (!sampleRepo(repository)) {
    const link = external(url, "out");
    link.title = "Open " + repository + " " + shortRef + " on GitHub";
    link.setAttribute("aria-label", link.title);
    children.push(link);
  }
  if (compact && !sampleRepo(repository)) {
    children.pop();
    return external(url,"row activity-"+kind,...children);
  }
  return block("row activity-"+kind, ...children);
}
function canManage() {
  return data.local || data.authenticated;
}

function runLink(run) {
  const incident = data.incidents.find(i=>i.identity.repository===run.repository &&
    String(i.identity.run)===run.ref);
  return incident ? incidentURL(incident) :
    "/runs?repo="+encodeURIComponent(run.repository)+"&q="+encodeURIComponent("#"+run.ref);
}

function repoMark(name) {
  let hash = 0;
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return node("span","repoMark tone"+hash%5,icon("box"));
}

function pipeline() {
  const art = block("pipeline");
  art.setAttribute("aria-hidden","true");
  const line = document.createElementNS("http://www.w3.org/2000/svg","svg");
  line.setAttribute("viewBox","0 0 320 88");
  for (const d of ["M0 44H320","M0 16H78C110 16 106 44 140 44H180C214 44 210 16 242 16H320",
      "M0 72H78C110 72 106 44 140 44H180C214 44 210 72 242 72H320"]) {
    const path = document.createElementNS(line.namespaceURI,"path");
    path.setAttribute("d",d);
    line.append(path);
  }
  art.append(line, ...["branch","terminal","run","check","box"].map(key=>node("span","stage "+key,icon(key))));
  return art;
}

function runMark(status) {
  const symbol = {success:"passed_on_rerun",failure:"repeated_failure",timed_out:"repeated_failure",error:"repeated_failure",pending:"waiting",
    queued:"waiting",in_progress:"waiting",cancelled:"close",paused:"pause",sync_error:"needs_review"};
  return icon(symbol[status] || "run");
}

function buildTable(repos,runs) {
  const body = node("tbody","");
  const table = node("table","builds",
    node("thead","",node("tr","",...["Repository","Latest result","Run history","Last run",""].map(t=>node("th","",t)))),body);
  table.setAttribute("aria-label","Builds by repository, newest result on the right");
  for (const repo of repos) {
    const history = runs.filter(r=>r.repository===repo.name);
    const latest = history[0];
    const path = "?repo="+encodeURIComponent(repo.name);
    const result = repo.paused ? "paused" : repo.error ? "sync_error" : latest?.status;
    const marks = block("marks");
    for (const run of history.slice(0,12).reverse()) {
      const mark = anchor(runLink(run),run.status,runMark(run.status));
      mark.title = run.title+" #"+run.ref+" · "+pretty(run.status)+" · "+dateText(run.occurred,true);
      mark.setAttribute("aria-label",mark.title);
      marks.append(mark);
    }
    const [owner,name] = repo.name.split("/");
    const main = anchor("/runs"+path,"projectLink",repoMark(repo.name),
      block("grow",node("b","",node("span","owner",owner+" / "),name),
        block("sub",icon("branch"),repo.branch,repo.watching && !repo.paused ? " · Watching PRs" : "")));
    const open = anchor("/repositories#"+encodeURIComponent(repo.name),"manage",icon("settings"));
    open.setAttribute("aria-label","Manage "+repo.name);
    open.title = "Manage "+repo.name;
    const row = node("tr","",node("td","",main),
      node("td","",result ? anchor(repo.paused || repo.error ? open.href : runLink(latest),
          "result "+result,runMark(result),pretty(result)) : block("result quiet",icon("waiting"),"No runs")),
      node("td","",latest ? marks : block("vacant",...Array.from({length:12},()=>node("i","")))),
      node("td","",latest ? timeLabel(latest.occurred) : text("—","quiet")),node("td","",open));
    body.append(row);
  }
  return node("section","panel buildPanel",block("panelTitle",
    icon("repo"),heading("Repositories"), node("span","quantity",String(repos.length)),
    anchor("/repositories","more","Manage",icon("arrow"))),table);
}

let feedKind = "all";
function changeFeed(activity) {
  const options = {all:"All",pull:"PRs",push:"Pushes"};
  const controls = block("feedSwitch");
  controls.setAttribute("role","group");
  controls.setAttribute("aria-label","Filter repository activity");
  const rows = block("feedRows");
  const more = anchor("/activity","more","View all",icon("arrow"));
  const update = ()=>{
    for (const option of controls.children)
      option.setAttribute("aria-pressed",String(option.dataset.kind === feedKind));
    const feed = activity.filter(a=>a.kind!=="run" && (feedKind==="all" || a.kind===feedKind));
    more.href = {all:"/activity",pull:"/pulls",push:"/pushes"}[feedKind];
    rows.replaceChildren(...feed.slice(0,6).map(a=>activityRow(a,true)));
    if (!feed.length) rows.append(text({all:"No recent pull requests or pushes.",pull:"No matching pull requests.",push:"No matching pushes."}[feedKind],"noActivity"));
  };
  for (const [key,label] of Object.entries(options)) {
    const option = button(label,null,()=>{feedKind=key;update();},"feedOption");
    option.dataset.kind = key;
    controls.append(option);
  }
  update();
  return node("section","panel changes",block("panelTitle",icon("timeline"),heading("Activity"),controls),
    rows,block("feedFooter",more));
}

function overview() {
  const {repositories, activity, incidents, queued} = data;
  const runs = activity.filter(a=>a.kind==="run");
  const content = [];
  const attention = incidents.filter(review);
  const waiting = incidents.filter(i=>i.status==="waiting");
  const issues = repositories.filter(r=>!r.paused && (r.error || r.watch_error));
  const lastSync = Math.max(0,...repositories.map(r=>r.synced));
  $("description").textContent = !repositories.length ? "Monitor CI from this machine." :
    data.sample ? "Sample activity" : (lastSync ? "Last synced "+age(lastSync).toLowerCase()+" · " : "")+
    "Checks GitHub every 15 minutes";
  if (issues.length) content.push(anchor("/repositories","notice",icon("needs_review"),"Check sync for "+issues.map(r=>r.name).join(", "),icon("right")));
  if (queued.length) content.push(anchor("/runs","notice",icon("waiting"),queued.length+" queued for diagnosis",icon("right")));
  if (repositories.length) {
    content.push(buildTable(repositories,runs));
    const recent = runs.slice(0,7).map(r=>activityRow(r));
    const checks = repositories.flatMap(repo=>(repo.checks || []).map(check=>
      external(githubURL(repo.name)+"/commit/"+repo.checkedCommit, "row checkRow",
        block("symbol "+check.status,runMark(check.status)),
        block("grow",node("b","",check.name,node("span","ref",repo.checkedCommit.slice(0,7))),
          block("sub",repo.name+" · "+repo.branch)),statusTag(check.status),timeLabel(check.occurred))));
    if (!recent.length) {
      const noRuns = block("noRuns",pipeline(),heading("No workflow runs yet"),
        text("New GitHub Actions runs will appear here."));
      if (repositories.length===1 && !data.sample)
        noRuns.append(external(githubURL(repositories[0].name)+"/actions","btn compact",icon("github"),"Open GitHub Actions"));
      recent.push(noRuns);
    }
    const right = block("sideFeed");
    if (attention.length || waiting.length) right.append(panel("Open incidents","/inbox",
      [...attention,...waiting].slice(0,3).map(incidentRow)));
    right.append(changeFeed(activity));
    const left = block("sideFeed runFeed",panel("Recent runs","/runs",recent));
    if (checks.length) left.append(node("section","panel",block("panelTitle",icon("checks"),heading("Commit checks"),
      anchor("/pushes","more","Pushes",icon("arrow"))),...checks));
    content.push(block("buildColumns",left,right));
  } else {
    content.push(onboarding());
    if (incidents.length) content.push(panel("Recent incidents","/inbox",incidents.slice(0,6).map(incidentRow)));
  }
  return content;
}
const agentNames = {codex:"Codex", claude:"Claude Code", opencode:"OpenCode", cursor:"Cursor CLI"};
function preferredTool() {
  try { return localStorage.getItem("inbox-tool") || "all"; } catch { return "all"; }
}
async function pairAgent(name) {
  const waiting = block("reviewWait",icon("search"),heading("Looking for local sessions"),text(name,"hint"));
  showReview("Connect agent",waiting);
  const current = () => waiting.isConnected && $("reviewModal").open;
  const rescan = button("Scan again","refresh",()=>pairAgent(name),"more");
  const manual = button("Enter manually",null,()=>manualPairing(name),"more");
  const actions = block("scanActions",rescan,manual);
  let result;
  try {
    result = await api("/api/repair",{action:"discover",name});
  } catch (error) {
    if (current()) showReview("Connect agent",text(error.message,"problem"),actions);
    return;
  }
  if (!current()) return;
  const {checkouts,tools,sessions} = result;
  const panel = block("scanPanel",heading(name));
  if (!sessions.length) {
    panel.append(text(checkouts.length ?
      "Found the checkout on " + checkouts[0].branch + ". No matching sessions appeared in the local indexes. Open the project in your coding tool and scan again." :
      "No checkout with this GitHub origin was found. Check the project folder or use manual pairing."));
  } else {
    const signals = {commit:"Commit matches",coauthor:"Co-author and session dates match",
      parent:"Parent commit and activity match",recent:"Active near commit",folder:"Same checkout"};
    panel.append(text("Choose the session to receive failure briefs for this commit.", "hint"));
    const options = block("sessionList");
    const mode = select("handoffMode","Handoff",{"manual":"Ask before sending","auto":"Send automatically"},"manual");
    const notice = text("","hint");
    const error = text("","problem");
    error.setAttribute("role","alert");
    let selected;
    const connect = button("Connect session","link",async()=>{
      if (!selected) return;
      const automatic = mode.value === "auto";
      if (automatic && !window.confirm("Allow automatic agent turns for this commit? The tool may edit local files and use paid credits.")) return;
      const controls = panel.querySelectorAll("button,input,select");
      controls.forEach(el=>el.disabled=true);
      try {
        await api("/api/repair",{action:"pair",name,token:selected.token,automatic,confirm:true});
        if (panel.isConnected) $("reviewModal").close();
        notify(agentNames[selected.agent] + " connected · " + selected.commit);
        await load(false,true);
      } catch (err) {
        error.textContent = err.message;
        controls.forEach(el=>el.disabled=false);
        for (const input of options.querySelectorAll("input")) input.disabled = !tools[input.dataset.agent];
      }
    },"btn primary");
    connect.disabled = true;
    const available = sessions.filter(s=>tools[s.agent]);
    const preferred = available.find(s=>s.recommended);
    const agents = [...new Set(available.map(s=>s.agent))];
    let filter;
    if (agents.length > 1) {
      filter = select("sessionAgent","Coding tool",Object.fromEntries([
        ["all","All tools"],...agents.map(key=>[key,agentNames[key]])
      ]),preferredTool());
      filter.onchange = ()=>{
        const all = filter.value === "all";
        selected = undefined;
        connect.disabled = true;
        error.textContent = "";
        options.querySelectorAll("input").forEach((input,i)=>{
          const session = sessions[i];
          const visible = all || session.agent === filter.value;
          input.closest("label").hidden = !visible;
          input.checked = visible && !input.disabled && (all ? session.recommended : session.recommendedForAgent);
          if (input.checked) input.onchange();
        });
      };
      panel.append(block("reviewForm",node("label","","Coding tool",filter)));
    }
    for (const session of sessions) {
      const input = node("input","");
      input.type = "radio";
      input.name = "codingSession";
      input.dataset.agent = session.agent;
      input.disabled = !tools[session.agent];
      input.onchange = () => { selected = session; connect.disabled = false; error.textContent = ""; };
      if (session === preferred) { input.checked = true; input.onchange(); }
      const time = session.updated ? " · " + dateText(session.updated,true) : "";
      options.append(node("label","sessionChoice",input,
        block("grow",node("b","",agentNames[session.agent]+" · …"+session.suffix),
          block("sub",session.folder+" · "+session.branch+" · "+session.commit+time)),
        node("span","matchNote",input.disabled ? "CLI missing" : signals[session.match])));
    }
    panel.append(options);
    if (filter) filter.onchange();
    if (available.length) {
      mode.onchange = ()=>{
        notice.textContent = mode.value==="manual" ? "Connecting sends nothing. You approve each handoff in the incident." :
          "A cited failure can start one agent turn for this commit. It may edit files and use paid credits.";
      };
      mode.onchange();
      panel.append(block("reviewForm",node("label","","Handoff",mode),notice),error,
        block("buttons",button("Cancel",null,()=>$("reviewModal").close()),connect));
    }
  }
  const missing = Object.keys(tools).filter(k=>!tools[k]).map(k=>agentNames[k]);
  if (missing.length) panel.append(text("Unavailable · " + missing.join(", "),"hint"));
  panel.append(actions);
  showReview("Connect agent",panel);
}

function manualPairing(name) {
  const agent = select("codingAgent","Coding tool",agentNames,"codex");
  const mode = select("handoffMode","Handoff",{"manual":"Ask before sending","auto":"Send automatically"},"manual");
  const command = node("pre","pairCommand");
  const warning = text("","hint");
  const session = node("input","");
  session.placeholder = "Session ID";
  session.autocomplete = "off";
  session.spellcheck = false;
  const checkout = node("input","");
  checkout.placeholder = "/path/to/checkout";
  checkout.autocomplete = "off";
  const copy = button("Copy pairing command","copy",async () => {
    try {
      await navigator.clipboard.writeText(command.textContent);
      copy.textContent = "Copied";
    } catch { warning.textContent = "Select the command above to copy it manually."; }
  },"btn primary");
  function update() {
    const quote = value => "'" + value.replaceAll("'","'\\''") + "'";
    const auto = mode.value === "auto";
    command.textContent = (data.local ? "ci-failure-inbox" : ".venv/bin/python inbox.py") + " pair --workspace " + data.pairing.workspace +
      " --repo " + quote(name) + " --agent " + agent.value + " --checkout " +
      quote(checkout.value.trim() || checkout.placeholder) + " --session " +
      quote(session.value.trim() || "SESSION_ID") + (auto ? " --auto" : "");
    copy.textContent = "Copy pairing command";
    copy.disabled = !checkout.value.trim() || !session.value.trim();
    warning.textContent = auto ? "One eligible failure per commit can start a paid agent turn and edit your checkout without another confirmation. Use a trusted checkout." :
      "Preview the failure brief and choose when to send it. Your coding tool may use paid credits.";
  }
  for (const field of [agent,mode,checkout,session]) field.oninput = update;
  update();
  showReview("Connect a coding session",block("reviewForm",
    text("Pair the current branch and commit of " + name + " with the session that made the change."),
    node("label","","Coding tool",agent),node("label","","Checkout on this computer",checkout),
    node("label","","Session ID",session),node("label","","Handoff",mode),warning,
    text("Run this command from the CI Failure Inbox project directory, then refresh Repositories. The browser cannot start a local process to pair itself.","hint"),
    command,block("buttons",button("Close",null,()=>$("reviewModal").close()),copy)));
}

function agentPanel(name) {
  const links = data.pairing.links.filter(l=>l.repository===name);
  const group = block("agentLinks",block("watchCI",block("grow",node("b","","Agent handoff"),
    text("Send a diagnosis to the coding session for this exact commit.", "hint")),
    button("Connect agent","link",()=>pairAgent(name))));
  for (const link of links) {
    const unlink = button("Unlink",null,async()=>{
      unlink.disabled = true;
      try {
        await api("/api/repair",{action:"unlink",link:link.id});
        await load(false,true);
      } catch (error) { notify(error.message); unlink.disabled = false; }
    },"more");
    group.append(block("runLine",icon("cpu"),block("grow",node("b","",agentNames[link.agent]+" · …"+link.suffix),
      block("sub",link.branch+" · "+link.sha.slice(0,8)+" · "+(link.automatic ? "Automatic" : "Ask first"))),unlink));
  }
  return group;
}

function repositories() {
  if (!data.repositories.length) return [onboarding()];
  const cards = data.repositories.map((repo, i) => {
    const {name, paused, sample, synced, scope, branch, error} = repo;
    const selector = select("scope-" + i, "Monitor " + name, data.handle || scope !== "all" ? scopes : scopeOptions(), scope);
    selector.onchange = () => change({action:"scope", name, scope:selector.value}, selector);
    const toggle = paused ? "resume" : "pause";
    const controls = block("buttons", selector);
    if (!sample) controls.append(button("Sync", "refresh", e => change({action:"sync",name},e.currentTarget)));
    if (!sample && paused) controls.lastChild.disabled = true;
    controls.append(button(pretty(toggle), paused ? "run" : "pause", e => change({action:toggle,name},e.currentTarget)),
      button("Disconnect", null, () => dialog("disconnect", name), "plain"));
    const tabs = block("links");
    for (const route of ["pulls","pushes","runs"]) {
      const [label,,symbol] = pages[route];
      tabs.append(anchor("/" + route + "?repo=" + encodeURIComponent(name), "more", icon(symbol), label));
    }
    const card = node("section", "panel repo", block("repoTitle", repoMark(name), sample ? heading(name) :
      external(githubURL(name), "repoName", heading(name)), statusTag(paused ? "paused" : error ? "sync_error" : sample ? "sample" : "active")),
      block("sub", icon("branch"), branch, sample ? " · Example data" : " · Synced " + age(synced)), tabs);
    card.id = name;
    if (error && !paused) card.append(text(error,"problem"));
    if (!sample && canManage()) {
      const enabled = !!repo.watching;
      const watch = button(enabled ? "Stop watching" : "Watch PR failures", enabled ? "pause" : "inbox",
        e => change({action:enabled ? "unwatch" : "watch",name},e.currentTarget),enabled ? "btn" : "btn primary");
      watch.disabled = !!paused && !enabled;
      card.append(block("watchCI",block("grow",
        node("b","",enabled ? (paused ? "CI agent paused" : "Watching PR builds") : "CI failure agent"),
        text(enabled ? "New failed PR jobs open incidents. Tracked jobs stay in the inbox when you stop watching." :
          "Follow new failed PR builds for all contributors through the first rerun. The worker reads public logs when available.", "hint")),watch));
      if (repo.watch_error && !paused) card.append(text(repo.watch_error,"problem"));
      if (data.pairing) card.append(agentPanel(name));
    }
    card.append(controls);
    return card;
  });
  cards.push(text(data.sample ? "Example activity is static. Changes to sample connections reset with the server." :
    "Public activity syncs about every 15 minutes. Pausing keeps saved activity. Signed workflow jobs reach the incident inbox separately.", "hint"));
  return cards;
}

function filters() {
  const search = node("input", "");
  search.type = "search";
  search.id = "search";
  search.placeholder = "Search " + title.toLowerCase();
  search.setAttribute("aria-label", search.placeholder);
  search.value = query.get("q") || "";
  const repo = select("repo", "Repository", {"":"All repositories", ...Object.fromEntries(data.repositories.map(r => [r.name,r.name]))}, query.get("repo"));
  const actor = select("actor", "Contributor", {"":"All contributors", mine:"Only me"}, query.get("actor"));
  if (!data.handle) { actor.hidden = true; actor.value = ""; }
  const statuses = [...new Set(data.activity.filter(a => kind === "all" || a.kind === kind).map(a => a.status))];
  const status = select("status", "Status", {"":"All statuses", ...Object.fromEntries(statuses.sort().map(s => [s,pretty(s)]))}, query.get("status"));
  status.hidden = kind === "push";
  $("filters").replaceChildren(block("search", icon("search"), search), repo, actor, status);
  $("filters").hidden = !data.repositories.length;
  $("filters").oninput = () => {
    for (const [name, el] of Object.entries({q:search, repo, actor, status})) {
      if (el.value) query.set(name, el.value);
      else query.delete(name);
    }
    history.replaceState(null, "", location.pathname + (query.size ? "?" + query : ""));
    limit = 40;
    render();
  };
}
function activity() {
  if (!data.repositories.length) return [onboarding()];
  const term = $("search").value.toLowerCase().trim();
  const items = data.activity.filter(row => (kind === "all" || row.kind === kind) &&
    (!$("repo").value || row.repository === $("repo").value) &&
    (!$("actor").value || row.actor.toLowerCase() === data.handle.toLowerCase()) &&
    (!$("status").value || row.status === $("status").value) &&
    (!term || [row.title, row.repository, row.branch, "@" + row.actor, "#" + row.ref].join(" ").toLowerCase().includes(term)));
  if (!items.length) return [empty(kind === "all" ? "timeline" : kind, "No matching " + title.toLowerCase(),
    "Check your filters or change the repository monitoring scope.", block("buttons",
    anchor(location.pathname, "btn", "Clear filters"), anchor("/repositories", "btn", "Repositories")))];
  const list = block("panel", ...items.slice(0,limit).map(item => activityRow(item)));
  const children = [text(items.length + (items.length === 1 ? " result" : " results") + " · Most recent first", "hint"), list];
  if (limit < items.length) children.push(button("Show more", "down", () => { limit += 40; render(); }));
  if (kind === "run") children.unshift(text(data.sample ? "Open an incident to inspect its job evidence." :
    "Track a failed run here, or enable Watch PR failures in Repositories. The worker follows the first rerun.", "hint"));
  return children;
}
function settings() {
  function setting(label, help, action) {
    const symbol = label.startsWith("GitHub") || label==="Connect GitHub" ? "github" :
      label==="Appearance" ? "palette" : label==="Preferred coding tool" ? "terminal" : "cpu";
    return block("setting", icon(symbol), block("grow", heading(label), text(help)), action);
  }
  if (data.local) {
    const preference = select("preferredTool","Preferred coding tool",{all:"All tools",...agentNames},preferredTool());
    preference.onchange = ()=>{
      try { localStorage.setItem("inbox-tool",preference.value); notify("Coding tool preference saved"); }
      catch { notify("Browser storage is unavailable."); }
    };
    const github = data.handle ? setting("GitHub · @"+data.handle,
      "Disconnecting removes the local account filter. Public repositories stay connected.",
      button("Disconnect", "logout", async()=>{
        if (!confirm("Remove the local GitHub connection and reset personal filters to all contributors?")) return;
        try { await api("/api/github/unlink",{}); location.reload(); }
        catch (err) { notify(err.message); }
      },"btn")) : data.githubConfigured ? setting("GitHub",
      "Connect through Clerk to browse your repositories and filter by your own activity.",profileButton()) :
      setting("GitHub setup","Add CLERK_PUBLISHABLE_KEY and CLERK_SECRET_KEY to .env.local in the data directory and restart. Public URLs work without keys.",
        anchor("/repositories","btn","Repositories"));
    return [block("panel",github,
      setting("Diagnosis worker",data.worker ? "Running locally · "+data.model : "Stopped. Restart the local service.",anchor("/inbox","btn","Incidents")),
      setting("Preferred coding tool","Filter discovered sessions on this browser. Pair an agent in Repositories or copy the repair prompt from an incident.",preference),
      setting("Appearance","Saved in this browser.",button($("theme").title,null,toggleTheme))),
      text("This server listens on "+location.host+". Anyone with access to this local service can manage its workspace.","hint")];
  }
  return [block("panel",
    data.authenticated ? setting(data.handle ? "GitHub · @" + data.handle : "Connect GitHub",
      data.handle ? "Your GitHub account supplies your repository list and personal filters." :
      "Open Connected accounts and choose GitHub to list your repositories and follow your contributions.",
      profileButton(data.handle ? "Manage account" : "Link GitHub")) :
    setting("@" + data.handle, "Demo sign-in uses your handle to filter contributions. Anyone on this server can choose a handle.",
      anchor("/login" + (data.sample ? "?sample=1" : ""), "btn", "Change handle")),
    setting(data.sample ? "Sample workspace" : "Local workspace", data.demoOnly ?
      "This server runs in demo mode. Start inbox.py serve to save real GitHub connections." : data.sample ?
      "Example repositories and incidents reset on server restart." : data.authenticated ? "Your connections and incidents are saved locally for your Clerk account." : "All handles share this machine’s repository connections, activity, and incidents.",
      data.demoOnly ? anchor("/repositories", "btn", "Repositories") : anchor(data.sample ? "/login" : "/login?sample=1", "btn", data.sample ? "Switch to local" : "Explore demo")),
    setting("Appearance", "Applies to this workspace and the incident inbox on this browser.", button($("theme").title, null, toggleTheme)),
    setting("Session", data.sample ? "Leaving the sample workspace keeps your main account signed in." :
      "Sign out of this browser. Your saved connections stay on this machine.", button(data.sample ? "Leave demo" : "Sign out","logout", $("logout").onclick))),
    block("panel", setting("GitHub activity", "Connect public repositories by URL for read-only monitoring. Personal filters use the GitHub author or actor.", anchor("/repositories", "btn", "Manage repositories")),
      setting("Incident analysis", "Watch PR failures in Repositories or track an individual failed run. The worker uses public logs when available and falls back to job and step names.", anchor("/inbox", "btn", "Open incidents")))];
}
function render() {
  const content = kind ? activity() : {overview, repositories, settings}[page]();
  if (page === "pulls" && canManage() && data.reviews.length) {
    content.push(reviewHistory());
  }
  $("results").replaceChildren(...content);
}
async function load(manual = false, force = false) {
  const id = ++version;
  if (manual) $("refresh").disabled = true;
  try {
    const fresh = await api("/api/workspace");
    if (version !== id) return;
    $("error").hidden = true;
    if (manual) notify("Workspace refreshed");
    const snapshot = JSON.stringify(fresh);
    if (last === snapshot && !force) return;
    const first = !data;
    const changedSession = data && (data.sample !== fresh.sample || data.handle !== fresh.handle);
    if (changedSession) return location.reload();
    data = fresh;
    $("user").textContent = data.handle ? "@" + data.handle : (window.Clerk?.user?.fullName || "My account");
    $("avatar").hidden = data.authenticated;
    $("signInType").textContent = data.authenticated ? "Clerk account" : "Demo sign-in";
    $("logout").title = data.sample ? "Leave demo" : "Sign out";
    $("logout").setAttribute("aria-label", $("logout").title);
    $("avatar").textContent = data.handle.slice(0,2).toUpperCase();
    $("mode").replaceChildren(icon("monitor"),data.sample ? "Sample workspace" : "Local workspace");
    if (data.local) {
      $("logout").hidden = true;
      $("avatar").replaceChildren(icon(data.handle ? "user" : "terminal"));
      $("user").textContent = data.handle ? "@"+data.handle : "Local instance";
      $("signInType").textContent = location.host;
      $("runtime").hidden = false;
      $("runtime").classList.toggle("offline",!data.worker);
      $("runtime").textContent = data.worker ? data.model : "Worker stopped";
      $("runtime").title = data.worker ? "Diagnosis worker running" : "Restart the service";
    }
    $("count").textContent = data.incidents.filter(review).length || "";
    if (page !== "settings" && data.repositories.length) $("action").replaceChildren(connectButton());
    else $("action").replaceChildren();
    if (page === "pulls" && canManage() && data.repositories.length) {
      $("action").replaceChildren(button("Analyze past PRs", "cpu", () => openReview(), "btn primary"));
    }
    if (kind) {
      const focused = $("filters").contains(document.activeElement) ? document.activeElement.id : null;
      const pos = $("search")?.selectionStart;
      filters();
      if (focused) $(focused).focus();
      if (focused === "search") $("search").setSelectionRange(pos,pos);
    }
    render();
    last = snapshot;
    if (first && page==="repositories" && location.hash) {
      const match = data.repositories.find(r=>"#"+encodeURIComponent(r.name)===location.hash);
      if (match) $(match.name)?.scrollIntoView({block:"nearest"});
    }
    if (first && !data.sample && query.has("connect")) {
      history.replaceState(null, "", location.pathname);
      dialog("connect");
    }
  } catch (error) {
    if (version !== id) return;
    $("error").textContent = error.message + " Retrying automatically.";
    $("error").hidden = false;
    if (!last) $("results").replaceChildren();
  } finally { if (manual) $("refresh").disabled = false; }
}
load();
setInterval(() => { if (!document.hidden && !$("modal").open && !$("reviewModal").open && !$("refresh").disabled) load(); }, 15000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && !$("modal").open) load(); });
