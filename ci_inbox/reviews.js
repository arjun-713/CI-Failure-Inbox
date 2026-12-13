"use strict";

// Defer all DOM work until the workspace and its provider list are ready.
let reviewRequest = 0;
const modelName = model => ({"qwen3.5-9b-q4_k_m":"Qwen3.5 9B", "gpt-6-luna":"GPT-6 Luna"}[model] || model);

function showReview(title, ...children) {
  const modal = $("reviewModal");
  $("closeReview").onclick = () => modal.close();
  modal.onclose = () => { reviewRequest++; };
  $("reviewHeading").textContent = title;
  $("reviewContent").replaceChildren(...children);
  modal.classList.toggle("comparing", !!modal.querySelector(".comparison"));
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}

function reviewHistory() {
  const section = node("section", "panel", block("panelTitle", heading("Saved reviews")));
  const records = data.reviews.filter(r => !$("repo").value || $("repo").value === r.repository);
  if (!records.length) return "";
  const list = block("reviewList");
  for (const r of records) {
    const peer = records.find(other => other.repository === r.repository && other.number === r.number &&
      other.revision === r.revision && other.provider !== r.provider);
    list.append(block("row", block("symbol run",icon("cpu")),
      block("grow",node("b","",r.title),block("sub", r.repository + " #" + r.number + " · " + modelName(r.model) + " · " + r.revision.slice(0,7))),
      timeLabel(r.created),
      peer ? button("Compare", "compare", () => compareReviews(r,peer), "more") : "",
      button("Open", "arrow", () => readReview(r), "more")));
  }
  section.append(list);
  return section;
}

function openReview(item = {}) {
  const selected = item.repository || $("repo")?.value || data.repositories[0].name;
  const repository = select("reviewRepo","Repository",Object.fromEntries(data.repositories.map(r=>[r.name,r.name])),selected);
  const recent = select("recentPR","Recent pull request",{}, "");
  const ref = node("input","");
  ref.id = "reviewNumber";
  ref.type = "text";
  ref.inputMode = "numeric";
  ref.maxLength = 11;
  ref.placeholder = "Enter a PR number";
  ref.required = true;
  ref.autocomplete = "off";
  function populate(number) {
    const rows = data.activity.filter(row => row.kind === "pull" && row.repository === repository.value);
    const options = rows.map(row => new Option("#" + row.ref + " · " + row.title + " (" + pretty(row.status) + ")", row.ref));
    recent.replaceChildren(new Option("Other PR number…",""),...options);
    ref.value = number || rows.find(r=>["merged","closed"].includes(r.status))?.ref || rows[0]?.ref || "";
    recent.value = rows.some(r=>r.ref === ref.value) ? ref.value : "";
  }
  populate(item.ref || item.number);
  repository.onchange = () => populate();
  recent.onchange = () => { ref.value = recent.value; if (!ref.value) ref.focus(); };
  ref.oninput = () => {
    const number = ref.value.trim().replace(/^#/,"");
    recent.value = [...recent.options].some(o=>o.value === number) ? number : "";
  };
  const models = Object.fromEntries(Object.entries(data.providers).map(([k,v])=>[k,(k === "openai" ? "OpenAI" : "Local") + " · " + modelName(v)]));
  const engine = select("reviewProvider", "Analysis model", models, "openai");
  const privacy = text("", "hint");
  const consent = node("input","");
  consent.type = "checkbox";
  const paid = node("label","paid",consent,"Allow one paid OpenAI request for this PR.");
  engine.onchange = () => {
    paid.hidden = consent.disabled = engine.value !== "openai";
    consent.required = !paid.hidden;
    consent.checked = false;
    privacy.textContent = engine.value === "openai" ?
      "OpenAI receives the public PR title and selected changes. Saved results for this revision and model are reused for free." :
      "The model runs on this Mac. No code is sent to an AI service.";
  };
  engine.onchange();
  const error = text("", "problem");
  error.setAttribute("role","alert");
  const run = node("button","btn primary",icon("cpu"),"Analyze PR");
  run.type = "submit";
  if (!engine.value) {
    run.disabled = true;
    privacy.textContent = "Start the local model with ./run-local.sh start or configure an OpenAI key.";
  }
  const form = node("form", "reviewForm",
    text("Review an open, merged, or closed pull request. Enter its number to go beyond recent activity."),
    node("label","","Repository",repository),
    node("label","","Recent pull requests",recent),
    block("reviewOptions",node("label","","PR number",ref),node("label","","Analysis model",engine)),
    privacy, paid, error, block("buttons",button("Cancel",null,()=>$("reviewModal").close()),run));
  form.addEventListener("input", e => { if (e.target !== consent) consent.checked = false; });
  form.onsubmit = async event => {
    event.preventDefault();
    const number = ref.value.trim().replace(/^#/,"");
    if (!/^[1-9][0-9]{0,9}$/.test(number)) {
      error.textContent = "Enter a positive PR number.";
      ref.focus();
      return;
    }
    await readReview({repository:repository.value, number, provider:engine.value,
      confirmPaidModel:consent.checked ? data.providers.openai : undefined}, true);
  };
  showReview("Analyze past PRs",form);
  recent.focus();
}

async function readReview(record, analyze = false) {
  const {repository,number,provider,model,revision} = record;
  const id = ++reviewRequest;
  const label = repository + " #" + number;
  const waiting = block("reviewWait",icon("cpu"),heading(label),
    text(analyze ? "Retrieving the diff and reviewing the changes with " + data.providers[provider] + "…" : "Opening saved review…"),
    text(analyze ? "You can close this window. The review will be saved here." : "", "hint"));
  waiting.setAttribute("role","status");
  showReview(analyze ? "Analyzing pull request" : "Opening review", waiting);
  let result;
  try {
    result = await api("/api/pr-review", {action:analyze ? "analyze":"read", name:repository, number, provider, model, revision,
      confirmPaidModel:record.confirmPaidModel}, 180000);
  } catch (error) {
    const message = error.name === "TimeoutError" ? "Review timed out. Check saved reviews before retrying." : error.message;
    if (id !== reviewRequest) return notify(message);
    showReview("Review unavailable",heading(label),text(message,"problem"),
      block("buttons",button("Back to selection","back",()=>openReview(record))));
    return;
  } finally {
    if (analyze) load(false,true);
  }
  if (id !== reviewRequest) return notify("Review saved · " + label);
  const details = reviewDetails(result);
  details.append(text("AI review of the diff. No tests were executed or comments posted.","hint"),
    block("buttons",button("Analyze latest","refresh",()=>openReview(record)),
      button("Done","check",()=>$("reviewModal").close(),"btn primary")));
  showReview("PR analysis",details);
}

function reviewDetails(result, comparing = false) {
  const {summary,observations,coverage,checks} = result.analysis;
  const label = result.repository + " #" + result.number;
  const stats = [result.files + " of " + result.total + " files"];
  if (result.elapsed != null) stats.push(result.elapsed.toFixed(1) + " s");
  if (comparing) {
    const prose = [summary,...observations.map(o => o.detail),coverage,...checks];
    stats.push(prose.join(" ").trim().split(/\s+/).length + " words");
  }
  if (result.usage?.input_tokens != null && result.usage?.output_tokens != null) {
    stats.push(result.usage.input_tokens + " tokens in · " + result.usage.output_tokens + " out");
  }
  const details = block("report",
    comparing ? text(result.provider === "local" ? "Local" : "OpenAI", "hint") :
      external(githubURL(result.repository)+"/pull/"+result.number,"more",label),
    heading(comparing ? modelName(result.model) : result.title),
    block("reviewStats",node("span","",stats.join(" · ")),node("span","success","+"+result.additions),
      node("span","failure","−"+result.deletions),node("code","",result.revision.slice(0,7))),
    text(result.model + " · " + dateText(result.created,true) + (result.cached ? " · Saved result" : ""),"hint"));
  if (result.partial) details.append(text("Partial review. Some files or lines were omitted because of size, format or sensitive content.","notice"));
  details.append(heading("What changed"),text(summary));
  if (observations.length) details.append(heading("File notes"));
  for (const note of observations) {
    details.append(block("fileNote",node("code","",note.file),
      text((note.kind === "check" ? "Check · " : "") + note.detail)));
  }
  details.append(heading("Test coverage"),text(coverage),heading("Suggested checks"),
    node("ol","",...checks.map(check=>node("li","",check))));
  for (const line of details.querySelectorAll("p:not(.hint),li")) {
    const parts = line.textContent.split(/`([^`\n]+)`/);
    line.replaceChildren(...parts.map((part,i) => i % 2 ? node("code","",part) : part));
  }
  return details;
}

async function compareReviews(a,b) {
  const id = ++reviewRequest;
  showReview("Compare saved reviews",text("Opening reviews…"));
  const pair = a.provider === "local" ? [a,b] : [b,a];
  try {
    const results = await Promise.all(pair.map(({repository,number,revision,provider,model}) =>
      api("/api/pr-review", {action:"read",name:repository,number,revision,provider,model})));
    if (id !== reviewRequest) return;
    showReview("Compare saved reviews",
      external(githubURL(a.repository)+"/pull/"+a.number+"/files","more",a.repository+" #"+a.number+" · "+a.title),
      text("Same revision · Saved results only · No new API charges", "hint"),
      block("comparison",...results.map(r => reviewDetails(r,true))));
  } catch (error) {
    if (id === reviewRequest) showReview("Comparison unavailable", text(error.message,"problem"));
  }
}
