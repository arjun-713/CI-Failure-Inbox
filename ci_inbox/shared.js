"use strict";
const $ = id => document.getElementById(id);
function node(tag, cls, ...children) {
  const element = document.createElement(tag);
  element.className = cls;
  element.append(...children);
  return element;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 256 256");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("glyph");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "/symbols.svg#"+name);
  svg.append(use);
  return svg;
}

function dateText(epoch, full = false) {
  if (epoch == null) return "";
  const date = new Date(epoch * 1000);
  const options = full ? {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}
                       : {hour: "numeric", minute: "2-digit", second: "2-digit"};
  return date.toLocaleString(undefined, options);
}

function age(epoch) {
  if (epoch == null) return "";
  const minutes = Math.max(0, Math.floor((Date.now() / 1000 - epoch) / 60));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return minutes + "m ago";
  if (minutes < 1440) return Math.floor(minutes / 60) + "h ago";
  return Math.floor(minutes / 1440) + "d ago";
}

function loginRedirect() {
  location.replace("/login?next=" + encodeURIComponent(location.pathname + location.search));
}

async function api(path, data, timeout = 55000) {
  const options = {signal: AbortSignal.timeout(timeout)};
  if (data) {
    options.method = "POST";
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(data);
  }
  const response = await sessionFetch(path, options);
  if (response.status === 401) loginRedirect();
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "Request failed.");
  return value;
}

function anchor(href, cls, ...children) {
  const link = node("a", cls, ...children);
  link.href = href;
  return link;
}

function brand() {
  const mark = node("img","brand-mark");
  mark.src = "/icon.svg";
  mark.alt = "";
  const link = anchor("/", "brand-link", mark, "CI Failure Inbox");
  link.setAttribute("aria-label", "CI Failure Inbox home");
  return link;
}

for (const target of document.querySelectorAll("[data-brand]")) target.append(brand());
for (const target of document.querySelectorAll("[data-symbol]")) target.prepend(icon(target.dataset.symbol));
window.addEventListener("pageshow", event => {
  if (event.persisted && !["/", "/login"].includes(location.pathname)) location.reload();
});

async function sessionFetch(path, options = {}) {
  if (window.identityReady) {
    const clerk = await window.identityReady;
    if (!clerk) throw new Error("Clerk is unavailable. Reload to retry.");
    const token = await clerk.session?.getToken();
    if (token) {
      options.headers = {...options.headers, Authorization: "Bearer " + token};
    }
  }
  return fetch(path, options);
}
