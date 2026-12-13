"use strict";
const $ = id => document.getElementById(id);
const paths = {
  overview: "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
  pull: "M5 9v6M8 6a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM8 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm14 0a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM19 15V9a3 3 0 0 0-3-3h-4m3-3-3 3 3 3",
  push: "M2 12h6m8 0h6M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
  run: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM10 8l6 4-6 4z",
  plus: "M5 12h14M12 5v14",
  settings: "M9 3h6l.5 2.5 2 1.2 2.5-.5 2 4-2 1.8v2l1.6 1.8-2.5 4-2.6-.7-1.8 1-.5 2H10l-.7-2-2-1-2 .7-2.6-4L4 14v-3L2 9.5l2.5-4 2.5.7 1.8-1ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z",
  logout: "M9 4H4v16h5m1-8h11m-4-4 4 4-4 4",
  external: "M14 4h6v6m-9 3 9-9M9 5H4v15h15v-5",
  right: "M4 12h16m-6-6 6 6-6 6",
  menu: "M3 6h18M3 12h18M3 18h18",
  pause: "M8 5v14M16 5v14",
  user: "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM4 21v-2a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v2",
  sun: "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5",
  moon: "M21 14a9 9 0 0 1-11-11A9 9 0 1 0 21 14Z",
  filter: "M3 7h4m4 0h10M3 17h10m4 0h4M7 5h4v4H7zM13 15h4v4h-4z",
  sort: "M4 6h11M4 11h7M4 16h4M17 10v10m-3-3 3 3 3-3",
  oldest: "M4 6h4M4 11h7M4 16h9M17 14V4m-3 3 3-3 3 3",
  link: "M10 13a5 5 0 0 0 7 .1l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.1l-3 3a5 5 0 0 0 7 7l2-2",
  keyboard: "M2 5h20v14H2zM5.5 9h.1m3.1 0h.1m3.1 0h.1m3.1 0h.1m3.1 0h.1M6 12h.1m3.9 0h.1m3.9 0h.1m3.9 0h.1M8 15h8",
  close: "M6 6l12 12M6 18 18 6",
  up: "m6 15 6-6 6 6", down: "m6 9 6 6 6-6",
  terminal: "m4 6 6 6-6 6m9 0h7",
  timeline: "M5 6h.1M5 12h.1M5 18h.1M9 6h11M9 12h11M9 18h11",
  compare: "M3 4h18v16H3zM12 4v16M6 9h3m6 6h3",
  json: "M9 3H7a2 2 0 0 0-2 2v4l-2 3 2 3v4a2 2 0 0 0 2 2h2M15 3h2a2 2 0 0 1 2 2v4l2 3-2 3v4a2 2 0 0 1-2 2h-2",
  cpu: "M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3",
  calendar: "M4 5h16v16H4zM4 10h16M8 3v4m8-4v4",
  inbox: "M3 14l4-10h10l4 10v6H3zM3 14h6l1 2h4l1-2h6",
  refresh: "M20 5v5h-5 M20 10A8 8 0 1 0 19 16",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6",
  back: "M19 12H5m6-6-6 6 6 6",
  file: "M6 3h8l5 5v13H6z M14 3v6h5 M9 13h7m-7 4h4",
  copy: "M8 8h12v13H8z M4 16V3h12",
  branch: "M6 3v12m0 0a6 6 0 0 1 6-6h2m4 0a3 3 0 1 1 0-6 3 3 0 0 1 0 6ZM6 21a3 3 0 1 1 0-6 3 3 0 0 1 0 6Z",
  repo: "M5 19V5a2 2 0 0 1 2-2h12v18H7a2 2 0 0 1 0-4h12 M9 7h5",
  waiting: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M12 7v5l3 2",
  needs_review: "M10.3 4a2 2 0 0 1 3.4 0l8 14a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3z M12 9v4m0 4h.01",
  repeated_failure: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M9 9l6 6m0-6-6 6",
  passed_on_rerun: "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z M8 12l3 3 5-6",
  rerun: "M4 9h5V4M4 9a8 8 0 1 1 1 8",
  check: "M4 12l5 5L20 6",
  arrow: "M9 6l6 6-6 6",
};
function node(tag, cls, ...children) {
  const element = document.createElement(tag);
  element.className = cls;
  element.append(...children);
  return element;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", paths[name]);
  svg.append(path);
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
  const link = anchor("/", "brand-link", icon("inbox"), "CI Failure Inbox");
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
