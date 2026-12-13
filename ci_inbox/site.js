"use strict";
const params = new URLSearchParams(location.search);
if ($("login")) {
  const sample = params.has("sample") || document.body.hasAttribute("data-demo");
  if (sample) {
    $("handle").value = "alex-dev";
    document.querySelector("h1").textContent = "Explore the demo";
    document.querySelector(".card > p").textContent = "Try five example repositories with sample activity from @alex-dev and other contributors.";
    $("note").textContent = "This shared sample workspace resets on server restart. No GitHub account or password required.";
    $("enter").lastChild.textContent = "Enter demo workspace";
    $("example").hidden = true;
    document.querySelector(".divider").hidden = true;
  }
  async function login(handle, sample) {
    $("error").textContent = "";
    $("example").disabled = $("enter").disabled = true;
    try {
      await api("/api/login", {handle, sample});
      const next = params.get("next") || "";
      location.replace(sample && next.includes("connect=1") ? "/overview" : /^\/(overview|activity|inbox|repositories|pulls|pushes|runs|settings)(\?|$)/.test(next) ? next : "/overview");
    } catch (error) {
      $("error").textContent = error.message;
      $("example").disabled = $("enter").disabled = false;
    }
  }
  $("login").onsubmit = event => {
    event.preventDefault();
    login($("handle").value.trim().replace(/^@/, ""), sample);
  };
  $("example").onclick = () => login("alex-dev", true);
} else {
  const examples = [
    ["Integration tests", "Needs review", "feat/cart-totals", "First attempt", "Test failure", "Running tests/test_cart.py::test_checkout", "AssertionError: expected HTTP 200, got 500", "1 test failed", "Rerun failed · Runner error"],
    ["Fix cart totals for discounted items", "Open", "feat/cart-totals", "Pull request #438", "alex-dev", "Base      main", "Head      feat/cart-totals", "Checks    Integration tests failed", "CI · Run #2847"],
    ["Fix cart totals for discounted items", "Pushed", "feat/cart-totals", "Branch update", "alex-dev", "Branch     feat/cart-totals", "Author     @alex-dev", "Trigger    push", "CI · Run #2847"],
    ["CI · Run #2847", "Failed", "feat/cart-totals", "Integration tests", "Attempt 2", "Extracting runner cache", "tar: cannot write /tmp/cache: No space left on device", "Process exited with code 2", "Runner error"],
  ];
  const tabs = document.querySelectorAll(".tabs button");
  function preview(i) {
    tabs.forEach((tab, index) => tab.setAttribute("aria-pressed", i === index));
    const [title, status, branch, step, result, a, b, c, next] = examples[i];
    $("sample").replaceChildren(
      node("div", "sample-title", node("h3", "", title), node("span", "state s" + i, status)),
      node("div", "meta", icon("branch"), branch, " · ", "@alex-dev", " · 6m ago"),
      node("div", "step", icon(["repeated_failure","pull","push","repeated_failure"][i]), step, node("small", "", result)),
      node("div", "code", ...[a,b,c].map((line,n) => node("div", n === 1 && (i === 0 || i === 3) ? "line" : "", node("span", "", String(n+1)), line))),
      node("div", "step", icon(i === 0 ? "rerun" : "run"), next)
    );
  }
  tabs.forEach((tab, i) => tab.onclick = () => preview(i));
  preview(0);
  if (window.identityReady) $("open").href = "/signup";
  sessionFetch("/api/session").then(response => response.json()).then(session => {
    if (session.authenticated || session.handle) {
      if (!session.sample) document.querySelector(".buttons .primary").href = "/repositories?connect=1";
      $("open").href = "/overview";
      $("open").textContent = "Workspace";
      document.querySelector(".signin").hidden = true;
    }
  }).catch(() => {});
}
