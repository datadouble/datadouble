/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view of a refine session. It keeps no state of the survey's own:
// it reads the survey from the API, follows the event stream, and builds what
// it shows again from what the session says. What it keeps is what a person
// is doing: the tab and subject in view, forms half filled in, the answers
// the assistant gave, and a preview's rows. Every string from the API goes
// into the page as text, never as HTML: subject names come from a database.

import { ApiError, get, getText, post, subjectPath } from "./api.js";
import * as model from "./model.js";
import { decisionRequest, optional, readAll, readDetails, runSteps } from "./sync.js";

const state = {
  me: null,
  survey: null,
  summaries: new Map(),
  covered: new Map(),
  tree: null,
  view: model.parseHash(location.hash),
  open: new Set(),
  shown: new Map(),
  details: new Map(),
  connection: "connecting",
  closed: false,
  signedOut: false,
  seq: 0,
  source: null,
  attempt: 0,
  features: { hooks: null, code: null, policies: null, assistant: true },
  access: null,
  budgets: null,
  changes: [],
  everyone: false,
  drawer: null,
  editing: new Set(),
  forms: new Map(),
  drafts: new Map(),
  answers: new Map(),
  running: new Map(),
  ended: new Set(),
  preview: null,
  consented: false,
  restartHelp: null,
  sizeForm: null,
  core: null,
  coreSeq: -1,
  coreLoading: false,
  coreDays: new Map(),
  patternForm: { glob: "", disposition: "exclude", reason: "", found: null, refused: null },
  patternMatches: new Map(),
  deadDays: 365,
  dead: null,
  codeForm: { name: "", location: "", ref: "", paths: "", credentials: "" },
  toastTimer: null,
};

const $ = (id) => document.getElementById(id);

/** An element with properties and children; strings become text nodes, never markup. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "class") {
      node.className = value;
    } else if (name === "focus") {
      node.dataset.focus = value;
    } else if (name === "tip") {
      node.dataset.tip = value;
      node.setAttribute("aria-label", value);
    } else if (name === "style") {
      // Through the CSSOM: the page's Content-Security-Policy refuses style attributes.
      for (const rule of value.split(";")) {
        const at = rule.indexOf(":");
        if (at > 0) {
          node.style.setProperty(rule.slice(0, at).trim(), rule.slice(at + 1).trim());
        }
      }
    } else if (name === "value") {
      node.value = value;
    } else if (name === "checked") {
      node.checked = Boolean(value);
    } else if (name.startsWith("on")) {
      node.addEventListener(name.slice(2), value);
    } else if (value === true) {
      node.setAttribute(name, "");
    } else if (value !== false && value !== null && value !== undefined) {
      node.setAttribute(name, String(value));
    }
  }
  for (const child of children.flat(Infinity)) {
    if (child !== null && child !== undefined && child !== false) {
      node.append(typeof child === "object" ? child : String(child));
    }
  }
  return node;
}

/** Replace a node's children; like el(), it flattens arrays and skips nulls. */
function fill(node, ...children) {
  node.replaceChildren(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
}

function button(label, onclick, props = {}) {
  return el("button", { type: "button", class: "btn", onclick, ...props }, label);
}

function iconButton(icon, tip, onclick, extra = "") {
  return el("button", { type: "button", class: `ib ${extra}`, tip, onclick }, icon);
}

function pill(status, words) {
  const info = model.statusInfo(status);
  return el("span", { class: `pill st-${status}`, title: info?.help ?? "" }, words ?? `${info?.icon ?? ""} ${info?.label ?? status}`);
}

function marks() {
  return {
    session: state.survey?.session?.opened ?? Number.POSITIVE_INFINITY,
    pulled: state.survey?.pulled?.seq ?? 0,
  };
}

function versionOf(key) {
  if (key === null || key === undefined) {
    return state.survey?.version ?? 0;
  }
  return state.summaries.get(key)?.version ?? 0;
}

function decides(key) {
  return model.decidesAt(state.me, key);
}

function isOwner() {
  return state.me?.role === "owner";
}

// Messages

/** What to do when work the page doesn't wait for fails: say so in the page's notice. */
function shown(what) {
  return (error) => failed(error, what);
}

function notify(text, tone = "info", more = "") {
  const notice = $("notice");
  notice.className = `notice ${tone}`;
  const said = more ? el("div", {}, el("span", {}, text), el("details", {}, el("summary", {}, "Details"), el("p", {}, more))) : el("span", {}, text);
  fill(notice, said, el("button", { type: "button", class: "ghost dismiss", onclick: () => (notice.hidden = true) }, "Dismiss"));
  notice.hidden = false;
}

function toast(text, undo = null) {
  const box = $("toast");
  fill(box, el("span", {}, text), undo === null ? null : el("button", { type: "button", onclick: () => undoChange(undo) }, "↶ Undo"));
  box.hidden = false;
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => (box.hidden = true), 8000);
}

function failed(error, what) {
  if (error instanceof ApiError && error.status === 401) {
    signedOut("Your sign-in has ended, so the session didn't take that.");
  } else if (error instanceof ApiError && error.code === "stale_version") {
    notify(`${what}: the subject changed while you were reading it. The view now shows the change, and what you typed is kept. Read it again, then try again.`, "warn");
  } else if (error instanceof ApiError && error.code === "over_budget") {
    const reset = error.body.resets_at ? ` It frees up at ${model.shortTime(error.body.resets_at)} UTC.` : "";
    notify(`${what}: your budget of ${error.body.limit?.replaceAll("_", " ") ?? "inquiries"} is used up (${error.body.used} of ${error.body.allowed} this hour).${reset} An owner can raise it under Access.`, "warn");
  } else if (error instanceof ApiError && error.code === "locked") {
    notify(`${what}: ${error.message} Propose the change instead, and the locker gets it as a question.`, "warn");
  } else {
    const key = state.view.subject ?? null;
    const plain = model.plainError(what, error.message, key, state.summaries.get(key)?.kind ?? "subject");
    notify(plain.lead, "error", plain.more);
  }
}

// Loading

function rebuild() {
  const summaries = [...state.summaries.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  state.tree = model.buildTree(summaries, state.survey.table_parts, Object.fromEntries(state.covered));
}

async function loadAll() {
  const { survey, subjects, covered } = await readAll(get);
  state.survey = survey;
  state.seq = Math.max(state.seq, survey.seq);
  state.summaries = new Map(subjects.map((summary) => [summary.key, summary]));
  state.covered = new Map(Object.entries(covered));
  rebuild();
  render();
  await reloadDetails();
}

async function loadFeatures() {
  const [hooks, code, policies] = await Promise.all([optional(get, "hooks"), optional(get, "code"), optional(get, "policies")]);
  state.features.hooks = hooks?.hooks ?? null;
  state.features.code = code;
  state.features.policies = policies?.policies ?? policies ?? null;
}

async function loadAccess() {
  const [me, access, budgets] = await Promise.all([get("me"), get("access"), get("budgets")]);
  state.me = me;
  state.access = access;
  state.budgets = budgets;
}

async function loadChanges() {
  const answer = await get(`changes${state.everyone ? "?everyone=true" : ""}`);
  state.changes = answer.changes;
}

async function reloadDetails() {
  if (state.details.size === 0) {
    return;
  }
  for (const [key, detail] of await readDetails(get, state.details.keys())) {
    state.details.delete(key);
    if (detail === null) {
      continue;
    }
    if (detail.key !== key && state.view.subject === key) {
      // Renamed: the view follows the subject to its new key.
      state.view = { ...state.view, subject: detail.key };
      writeHash();
    }
    state.details.set(detail.key, detail);
    remember(detail);
  }
  rebuild();
  render();
}

/** Keep a subject read on its own, and the table pattern that covers it, if it is a table. */
function remember(detail) {
  const { events, facts, decisions, questions, inquiries, ...summary } = detail;
  const open = questions.filter((question) => question.status === "open");
  summary.questions = open.map((question) => question.id);
  summary.choosing = Math.max(0, ...open.map((question) => (question.choices ?? []).length));
  summary.inquiries = inquiries.filter((inquiry) => inquiry.status === "running").map((inquiry) => inquiry.id);
  state.summaries.set(detail.key, summary);
  if (detail.covered) {
    state.covered.set(detail.key, detail.covered);
  } else {
    state.covered.delete(detail.key);
  }
}

async function refreshSubjects(keys) {
  await Promise.all(
    keys.map(async (key) => {
      try {
        const detail = await get(subjectPath(key));
        if (state.details.has(detail.key) || state.view.subject === detail.key) {
          state.details.set(detail.key, detail);
        }
        remember(detail);
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) {
          throw error;
        }
        state.summaries.delete(key);
        state.details.delete(key);
      }
    }),
  );
  state.survey = await get("survey");
  rebuild();
}

async function detailOf(key) {
  const known = state.details.get(key);
  if (known !== undefined) {
    return known;
  }
  const detail = await get(subjectPath(key));
  state.details.set(detail.key, detail);
  return detail;
}

const reading = new Set();

function loadDetail(key) {
  if (reading.has(key)) {
    return;
  }
  reading.add(key);
  detailOf(key)
    .finally(() => reading.delete(key))
    .then(() => renderMain())
    .catch((error) => {
      if (error instanceof ApiError && error.status === 404) {
        state.details.set(key, null);
        renderMain();
        return;
      }
      failed(error, `Couldn't read ${key}`);
    });
}

// Following the session

let pending = [];
let flushing = Promise.resolve();
let timer = null;

function schedule() {
  if (timer === null) {
    timer = setTimeout(() => {
      timer = null;
      const batch = pending;
      pending = [];
      flushing = flushing.then(() => guarded(() => apply(batch))).catch((error) => notify(error.message, "error"));
    }, 250);
  }
}

async function apply(batch) {
  if (batch.some((event) => event.type === "session.closed")) {
    state.closed = true;
  }
  const { keys, everything } = model.touched(batch);
  if (everything) {
    await loadAll();
  } else {
    await refreshSubjects(keys);
  }
  if (batch.some((event) => model.ACCESS_EVENTS.has(event.type))) {
    await loadAccess();
  }
  if (batch.some((event) => event.type.startsWith("code.") || event.type === "spec.rendered")) {
    await loadFeatures();
  }
  if (batch.some((event) => event.type.startsWith("decision."))) {
    await loadChanges();
  }
  for (const event of batch) {
    if (event.type === "inquiry.ended") {
      await inquiryEnded(event.inquiry);
    }
  }
  render();
}

function follow() {
  if (state.signedOut || state.closed) {
    return;
  }
  // The page reconnects by itself rather than leave it to EventSource: a stream
  // also ends when its sign-in dies, and reconnecting then would loop on 401s.
  const source = new EventSource(`events/stream?since=${state.seq}`);
  state.source = source;
  const received = (message) => {
    const event = JSON.parse(message.data);
    state.seq = Math.max(state.seq, event.seq);
    pending.push(event);
    schedule();
  };
  for (const type of model.EVENT_TYPES) {
    source.addEventListener(type, received);
  }
  source.addEventListener("claims", (message) => {
    if (state.survey !== null) {
      state.survey.claims = JSON.parse(message.data).claims;
      render();
    }
  });
  source.addEventListener("open", () => {
    state.attempt = 0;
    setConnection("live");
  });
  source.addEventListener("error", () => {
    source.close();
    if (state.source === source) {
      state.source = null;
      streamFailed().catch((error) => notify(`The live view stopped: ${error.message}`, "error"));
    }
  });
}

async function streamFailed() {
  if (state.signedOut) {
    return;
  }
  setConnection("reconnecting");
  let probe = "ok";
  try {
    await get("me");
  } catch (error) {
    probe = error instanceof ApiError && error.status === 401 ? "unauthorized" : "unreachable";
  }
  if (pending.some((event) => event.type === "session.closed")) {
    state.closed = true;
  }
  const next = model.afterStreamError(probe, state.closed);
  if (next === "signed-out") {
    signedOut("Your sign-in has ended: it expired, its token was revoked, this browser signed out, or the session restarted, which signs every browser out.");
  } else if (next === "stop") {
    setConnection("lost");
  } else {
    setTimeout(follow, model.retryDelay(state.attempt));
    state.attempt += 1;
  }
}

/** Leave the page signed out: no stream, no survey, and how to sign in again. */
function signedOut(why) {
  state.signedOut = true;
  state.source?.close();
  state.source = null;
  state.preview = null;
  setConnection("lost");
  $("signin-why").textContent = why;
  $("signin").hidden = false;
  $("content").hidden = true;
  $("tabs").hidden = true;
  $("sign-out").hidden = true;
  $("open-changes").hidden = true;
  $("open-access").hidden = true;
  probeProvider().catch(shown("Couldn't check for an organization sign-in"));
}

/** Offer the organization's sign-in when the session has one: its start answers with a redirect. */
async function probeProvider() {
  try {
    const answer = await fetch("oidc/sign-in", { redirect: "manual", credentials: "same-origin" });
    $("signin-oidc").hidden = answer.type !== "opaqueredirect";
  } catch {
    $("signin-oidc").hidden = true;
  }
}

/** Any request the session answers 401 ends the page's sign-in. */
async function guarded(work) {
  try {
    return await work();
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      signedOut("Your sign-in has ended: it expired, its token was revoked, this browser signed out, or the session restarted, which signs every browser out.");
      return undefined;
    }
    throw error;
  }
}

async function signOut() {
  try {
    await post("sign-out", {});
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 401)) {
      notify(`Couldn't sign out: ${error.message}`, "error");
      return;
    }
  }
  signedOut("You signed out. This browser no longer holds a sign-in for the session.");
}

function setConnection(connection) {
  state.connection = connection;
  renderHeader();
}

// Writing

/**
 * Send a write about `key` with the version of it the person saw, and say
 * what it did. A decision a person can undo gets an Undo in the toast.
 */
/**
 * Post a write, refresh what it touched and say it worked. A refusal goes to
 * `refused`, when given, so a form can show it beside its fields.
 */
async function write(path, body, key, done, refused = null) {
  try {
    const answer = await post(path, { ...body, if_version: versionOf(key) });
    await refreshSubjects(key === null ? [] : [key]);
    await loadChanges();
    const change = state.changes.find((each) => each.can_undo && answer?.event && each.events.includes(answer.event.seq));
    if (done) {
      toast(done, change?.id ?? null);
    }
    render();
    return answer;
  } catch (error) {
    if (error instanceof ApiError && error.code === "stale_version" && key !== null) {
      await refreshSubjects([key]);
      render();
    }
    if (refused !== null && error instanceof ApiError && error.code === "refused") {
      refused(error.message);
      return null;
    }
    failed(error, done ?? "The session refused that");
    return null;
  }
}

async function undoChange(id) {
  const change = state.changes.find((each) => each.id === id);
  try {
    await post(`changes/${id}/undo`, { if_version: versionOf(change?.subject ?? null) });
    $("toast").hidden = true;
    if (change?.kind === "batch") {
      // A batch is about many subjects: read them all again.
      await loadAll();
    } else {
      await refreshSubjects(change ? [change.subject] : []);
    }
    await loadChanges();
    toast(change ? `Undid: ${model.describeChange(change).text}` : "Undone.");
    render();
  } catch (error) {
    failed(error, "Couldn't undo");
  }
}

// Header, tabs and routing

function renderHeader() {
  const survey = state.survey;
  if (survey === null) {
    return;
  }
  $("pipeline").textContent = survey.pipeline;
  const session = survey.session;
  const pulled = survey.pulled;
  $("session").textContent = [
    state.closed || survey.closed ? "session closed" : session ? `opened ${model.shortTime(session.at)} UTC by ${session.owner}` : "no open session",
    pulled ? `pulled ${model.shortTime(pulled.at)} UTC by ${pulled.by}` : "not pulled yet",
  ].join(" · ");
  const pass = survey.judge_pass;
  const progress = model.passProgress(pass);
  const judging = $("judging");
  judging.hidden = progress === null;
  if (progress !== null) {
    const text = model.describePass(pass);
    judging.title = text;
    fill(judging,
      "Judge pass ",
      el("span", { class: "bar", role: "progressbar", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": Math.round(progress.fraction * 100), "aria-label": text }, el("i", { style: `width:${Math.round(progress.fraction * 100)}%` })),
      ` ${progress.word}`,
    );
  }
  watchPass();
  const connection = { connecting: "Connecting…", live: "Live", reconnecting: "Reconnecting…", lost: "Disconnected" }[state.connection];
  $("connection").textContent = connection;
  $("connection").className = `connection ${state.connection}`;
  if (state.me !== null) {
    $("whoami").textContent = `${model.describeActor(state.me.actor)} (${state.me.role})`;
    $("sign-out").hidden = false;
    $("open-changes").hidden = false;
    $("open-access").hidden = false;
  }
  const undoable = state.changes.filter((change) => change.can_undo).length;
  $("changes-count").textContent = String(undoable);
  $("open-changes").setAttribute("aria-label", `Your changes this session, ${undoable} can be undone`);
}

// The judge pass reports how far it has got in GET /survey. Each event it
// writes brings a fresh copy; between them, and when it ends, the page asks.
let passTimer = null;

function watchPass() {
  if (passTimer !== null || state.closed || state.signedOut || !model.passMoving(state.survey?.judge_pass)) {
    return;
  }
  passTimer = setTimeout(async () => {
    passTimer = null;
    try {
      state.survey = await get("survey");
    } catch {
      return;
    }
    renderHeader();
  }, 5000);
}

function tabsShown() {
  return model.TABS.filter((tab) => {
    if (tab.id === "hooks") {
      return state.features.hooks !== null;
    }
    if (tab.id === "code") {
      return state.features.code !== null || Object.keys(state.survey?.code ?? {}).length > 0;
    }
    return true;
  });
}

function renderTabs() {
  const counts = model.tabCounts(state.tree, state.survey, { hooks: state.features.hooks, code: state.features.code });
  const tabs = tabsShown();
  const nav = $("tabs");
  fill(nav,
    ...tabs.map((tab) => {
      const selected = state.view.tab === tab.id;
      const n = counts[tab.id] ?? 0;
      return el(
        "button",
        {
          type: "button",
          role: "tab",
          id: `tab-${tab.id}`,
          "aria-selected": String(selected),
          "aria-controls": "content",
          tabindex: selected ? 0 : -1,
          onclick: () => go({ tab: tab.id }),
          onkeydown: (event) => tabKeys(event, tabs, tab),
        },
        tab.label,
        n === 0 ? null : el("span", { class: "n", title: model.TAB_COUNT_HELP[tab.id] ?? "", "aria-label": `${n} waiting for a person` }, String(n)),
      );
    }),
  );
}

function tabKeys(event, tabs, tab) {
  const index = tabs.indexOf(tab);
  const next = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: tabs.length - 1 }[event.key];
  if (next === undefined) {
    return;
  }
  event.preventDefault();
  const target = tabs[(next + tabs.length) % tabs.length];
  go({ tab: target.id });
  $(`tab-${target.id}`)?.focus();
}

function writeHash() {
  const hash = model.formatHash(state.view);
  history.replaceState(null, "", hash || `${location.pathname}${location.search}`);
}

/** Change the view, write it into the URL, and show it. */
function go(change) {
  const before = state.view;
  state.view = { ...state.view, ...change };
  writeHash();
  if (change.subject !== undefined && change.subject !== null && change.subject !== before.subject) {
    openTo(change.subject);
    loadDetail(change.subject);
  }
  render();
}

/** Open the tree's nodes that lead to a subject, so its row is in view. */
function openTo(key) {
  let node = state.tree?.nodes.get(key)?.parent ?? null;
  while (node !== null && node.level !== "root") {
    state.open.add(node.id);
    node = node.parent;
  }
}

function render() {
  if (state.tree === null || state.signedOut) {
    return;
  }
  renderHeader();
  renderTabs();
  renderMain();
  renderDrawer();
}

/** Keep focus, caret and scroll where they were while a region is built again. */
function keeping(region, build) {
  const active = document.activeElement;
  const focused = active?.dataset?.focus;
  const caret = focused && typeof active.selectionStart === "number" ? [active.selectionStart, active.selectionEnd] : null;
  const scrolls = [...region.querySelectorAll("[data-scroll]")].map((node) => [node.dataset.scroll, node.scrollTop, node.scrollLeft]);
  build();
  for (const [name, top, left] of scrolls) {
    const again = region.querySelector(`[data-scroll="${CSS.escape(name)}"]`);
    if (again) {
      again.scrollTop = top;
      again.scrollLeft = left;
    }
  }
  if (focused) {
    const again = [...region.querySelectorAll("[data-focus]")].find((node) => node.dataset.focus === focused);
    if (again && document.activeElement !== again) {
      again.focus({ preventScroll: true });
      if (caret && typeof again.setSelectionRange === "function") {
        again.setSelectionRange(...caret);
      }
    }
  }
}

function renderMain() {
  const main = $("content");
  main.setAttribute("aria-labelledby", `tab-${state.view.tab}`);
  main.setAttribute("role", "tabpanel");
  const build = {
    schema: schemaTab,
    sources: sourcesTab,
    sizes: sizesTab,
    patterns: patternsTab,
    code: codeTab,
    hooks: hooksTab,
  }[state.view.tab];
  keeping(main, () => fill(main, ...build()));
}

// The Schema tab

function schemaTab() {
  const counts = model.statusCounts(state.tree, state.view, marks());
  const search = el("input", {
    type: "search",
    class: "search",
    focus: "search",
    placeholder: "Filter tables and columns, e.g. orders.* or *email*",
    "aria-label": "Filter tables and columns by name",
    value: state.view.q,
    oninput: (event) => {
      state.view = { ...state.view, q: event.target.value };
      writeHash();
      renderMain();
    },
  });
  const chips = model.STATUSES.map((status) => {
    const on = state.view.show.includes(status.id);
    return el(
      "button",
      {
        type: "button",
        class: `chip st-${status.id}`,
        "aria-pressed": String(on),
        focus: `chip:${status.id}`,
        title: `${status.help}. The count is of the rows the name filter and "Changed since" let through.`,
        onclick: () => go({ show: on ? state.view.show.filter((id) => id !== status.id) : [...state.view.show, status.id] }),
      },
      `${status.icon} ${status.label}`,
      el("span", { class: "k" }, String(counts[status.id])),
    );
  });
  const changed = el(
    "select",
    { "aria-label": "Changed since", focus: "changed", onchange: (event) => go({ changed: event.target.value }) },
    Object.entries(model.CHANGED).map(([value, label]) => el("option", { value, selected: state.view.changed === value }, label)),
  );
  const toolbar = el("div", { class: "toolbar", role: "toolbar", "aria-label": "Filter the schema" }, search, el("span", { class: "label" }, "Show"), chips, changed);
  const wide = state.preview?.wide && state.preview.table === state.view.subject;
  return [toolbar, el("div", { class: `split${wide ? " wide" : ""}` }, schemaList(), el("section", { class: "pane detail", "data-scroll": "detail", "aria-label": "Details" }, schemaDetail()))];
}

function schemaList() {
  const rows = model.visibleRows(state.tree, state.view, marks(), state.open, state.shown);
  const list = el("div", { class: "pane list", role: "tree", "aria-label": "Databases, tables and columns", "data-scroll": "list", onkeydown: treeKeys });
  for (const row of rows) {
    list.append(row.type === "more" ? moreRow(row) : nodeRow(row));
  }
  if (rows.length === 0) {
    const anything = state.summaries.size > 0;
    list.append(
      el(
        "div",
        { class: "empty" },
        anything ? "Nothing in the schema matches this view. " : "The survey has no tables yet. ",
        anything ? button("Show every status", () => go({ show: model.STATUSES.map((status) => status.id) }), { class: "btn small" }) : null,
      ),
    );
  }
  return list;
}

function moreRow(row) {
  const step = Math.min(model.PAGE, row.total - row.shown);
  return el(
    "div",
    { class: "more", style: `padding-left:${12 + row.depth * 16}px` },
    el(
      "button",
      {
        type: "button",
        class: "btn small",
        focus: `more:${row.node.id}`,
        onclick: () => {
          state.shown.set(row.node.id, row.shown + model.PAGE);
          renderMain();
        },
      },
      `Show ${step} more (${row.shown} of ${row.total} shown)`,
    ),
  );
}

function toggleOpen(node) {
  if (state.open.has(node.id)) {
    state.open.delete(node.id);
  } else {
    state.open.add(node.id);
  }
  renderMain();
}

function tallyPills(node, open) {
  if (open) {
    return [];
  }
  return model.ATTENTION.filter((id) => (node.tally[id] ?? 0) > 0).map((id) => pill(id, model.tallyWords(node, id)));
}

function nodeRow(row) {
  const node = row.node;
  const status = node.status ?? node.worst;
  const selected = node.key !== null && node.key === state.view.subject;
  const summary = model.rowSummary(node);
  const info = status === null ? null : model.statusInfo(status);
  const claim = node.key === null ? null : model.claimOn(state.survey.claims, node.key);
  const locked = (node.summary?.locks ?? []).length > 0;
  const label = el(
    "button",
    {
      type: "button",
      class: "name",
      style: `--depth:${row.depth}`,
      focus: `row:${node.id}`,
      "data-row": node.id,
      onclick: () => (node.key === null ? toggleOpen(node) : go({ subject: node.key })),
    },
    row.label,
  );
  const twisty = row.expandable
    ? el("button", { type: "button", class: "tw", tabindex: -1, "aria-label": row.open ? `Close ${row.label}` : `Open ${row.label}`, onclick: () => toggleOpen(node) }, row.open ? "▾" : "▸")
    : el("span", { class: "tw" });
  const words = [
    ...tallyPills(node, row.open),
    claim ? el("span", { class: "pill ai", title: `${model.describeActor(claim.actor)} is working on it${claim.note ? `: ${claim.note}` : ""}` }, "⚑ claimed") : null,
    locked ? el("span", { class: "pill", title: "A lock holds a decision here" }, "🔒 locked") : null,
    (node.summary?.questions ?? []).length > 0 ? pill("question", `? ${node.summary.questions.length}`) : null,
    summary.proposed ? [summary.text ? `${summary.text} → ` : "→ ", el("b", {}, summary.proposed)] : [summary.text, summary.by ? el("span", { class: summary.warn ? "by warn" : "by" }, ` · ${summary.by}`) : null],
  ];
  const actions = node.key === null ? [] : model.rowActions(node, model.roleAt(state.me, node.key));
  const scope = model.batchScope(node);
  const batch = model.offersBatch(node, state.me?.actor.kind === "human" ? model.roleAt(state.me, scope) : null)
    ? iconButton("✓…", `Accept… what waits in ${row.label}`, () => openBatch(scope).catch(shown("Couldn't preview the batch")), "ok")
    : null;
  return el(
    "div",
    {
      class: `row level-${node.level}${status ? ` st-${status}` : ""}${selected ? " sel" : ""}`,
      role: "treeitem",
      "aria-level": row.depth + 1,
      "aria-selected": String(selected),
      "aria-expanded": row.expandable ? String(row.open) : null,
    },
    el("span", { class: "stripe", title: info?.label ?? "" }),
    twisty,
    label,
    el("span", { class: "sum" }, info ? el("span", { class: "visually-hidden" }, `${info.label}. `) : null, words),
    el(
      "span",
      { class: "acts" },
      batch,
      actions.map((action) => iconButton(action.icon, action.label, () => rowAction(node, action.action), { accept: "ok", confirm: "ok", reject: "no", ask: "ai" }[action.action] ?? "")),
    ),
  );
}

/**
 * Accept… over a database, schema or table: preview what it would accept and
 * confirm, with the name filter narrowing it, then let the person tick
 * either side, give a reason and, for a whole database, type its name.
 */
async function openBatch(scope) {
  const filter = state.view.q.trim() === "" ? undefined : state.view.q.trim();
  // The batch takes what the tree shows: its statuses and "changed since" as well as its name filter.
  const view = { show: [...state.view.show], changed: state.view.changed };
  const preview = await post("accept", { scope, filter, ...view, dry_run: true });
  const plan = preview.plan;
  const ticks = { proposals: plan.proposals.count > 0, unreviewed: plan.unreviewed.count > 0 };
  const form = { reason: "", typed: "" };
  const modal = $("modal");
  const before = document.activeElement;
  const close = () => {
    modal.hidden = true;
    fill(modal);
    before?.focus();
  };
  const accept = button("Accept", () => sendBatch(plan, view, ticks, form, close), { class: "btn primary" });
  const cancel = button("Cancel", close);
  const tally = el("p", { role: "status" });
  const update = () => {
    const chosen = model.batchChoice(plan, ticks, form.typed);
    accept.disabled = !chosen.ready;
    fill(tally, `${chosen.count} ${chosen.count === 1 ? "decision" : "decisions"} become yours`, chosen.keepsReal ? `; ${chosen.keepsReal} of them ${chosen.keepsReal === 1 ? "keeps" : "keep"} real values` : "", ".");
  };
  const side = (name, label, part) =>
    el(
      "label",
      { class: "batch-side" },
      el("input", { type: "checkbox", checked: ticks[name], disabled: part.count === 0, onchange: (event) => { ticks[name] = event.target.checked; update(); } }),
      ` ${label}`,
      part.count > 0 ? el("span", { class: "hint" }, ` (${model.describeKinds(part.kinds)})`) : null,
    );
  const skipped = model.describeSkipped(plan.skipped);
  fill(
    modal,
    el(
      "div",
      { class: "modal", role: "dialog", "aria-modal": "true", "aria-labelledby": "batch-title", onkeydown: (event) => event.key === "Escape" && close() },
      el("h3", { id: "batch-title" }, `Accept what waits in ${scope}`),
      el("p", { class: "hint" }, model.describeBatchView(view, plan.filter)),
      side("proposals", `Accept ${plan.proposals.count} ${plan.proposals.count === 1 ? "proposal" : "proposals"}`, plan.proposals),
      side("unreviewed", `Confirm ${plan.unreviewed.count} unreviewed ${plan.unreviewed.count === 1 ? "decision" : "decisions"}`, plan.unreviewed),
      tally,
      skipped
        ? el("details", {}, el("summary", {}, `Skips ${plan.skipped.length}: ${skipped}`), el("ul", { class: "matches" }, plan.skipped.map((skip) => el("li", {}, el("b", {}, skip.subject), `: ${skip.reason}`))))
        : null,
      el("input", { type: "text", placeholder: "Reason (optional, kept on every decision)", "aria-label": "Reason for the batch", oninput: (event) => (form.reason = event.target.value) }),
      plan.confirm === null
        ? null
        : el(
            "label",
            { class: "batch-name" },
            `This accepts across the whole database ${plan.confirm}. Type its name to go on: `,
            el("input", { type: "text", autocomplete: "off", "aria-label": "The database's name", oninput: (event) => { form.typed = event.target.value; update(); } }),
          ),
      el("div", { class: "actions", style: "justify-content:flex-end" }, cancel, accept),
    ),
  );
  update();
  modal.hidden = false;
  cancel.focus();
}

async function sendBatch(plan, view, ticks, form, close) {
  try {
    const answer = await post("accept", {
      scope: plan.scope,
      filter: plan.filter ?? undefined,
      ...view,
      proposals: ticks.proposals,
      unreviewed: ticks.unreviewed,
      reasoning: form.reason.trim() === "" ? undefined : form.reason.trim(),
      confirm: plan.confirm === null ? undefined : form.typed.trim(),
      digest: plan.digest,
    });
    close();
    await loadAll();
    await loadChanges();
    const change = state.changes.find((each) => each.id === answer.change);
    toast(change ? model.describeChange(change).text : `Accepted in ${plan.scope}`, change?.can_undo ? change.id : null);
    render();
  } catch (error) {
    failed(error, "Couldn't accept the batch");
  }
}

function treeKeys(event) {
  const buttons = [...event.currentTarget.querySelectorAll("button.name")];
  const index = buttons.indexOf(document.activeElement);
  if (index < 0) {
    return;
  }
  const id = buttons[index].dataset.row;
  const node = state.tree.nodes.get(id);
  let target = null;
  if (event.key === "ArrowDown") {
    target = buttons[index + 1];
  } else if (event.key === "ArrowUp") {
    target = buttons[index - 1];
  } else if (event.key === "ArrowRight" && node && node.children.length > 0 && !state.open.has(node.id)) {
    toggleOpen(node);
  } else if (event.key === "ArrowLeft" && node) {
    if (state.open.has(node.id)) {
      toggleOpen(node);
    } else if (node.parent && node.parent.level !== "root") {
      target = buttons.find((each) => each.dataset.row === node.parent.id);
    }
  } else {
    return;
  }
  event.preventDefault();
  target?.focus();
}

function rowAction(node, action) {
  const proposal = model.newestProposal(node.summary);
  switch (action) {
    case "accept":
      decide(proposal, "accept", node.key, "").catch(shown("Couldn't accept"));
      break;
    case "reject":
      go({ subject: node.key });
      state.drafts.set(`reject:${proposal.id}`, state.drafts.get(`reject:${proposal.id}`) ?? "");
      focusLater(`reason:${proposal.id}`);
      break;
    case "ask":
      go({ subject: node.key });
      proposeHandling(node);
      break;
    case "confirm":
      confirmKept(node).catch(shown("Couldn't confirm"));
      break;
    case "answer":
      go({ subject: node.key });
      focusLater(`answer:${node.summary.questions[0]}`);
      break;
    case "pattern":
      go({ tab: "patterns" });
      break;
    case "change":
      state.editing.add(node.key);
      go({ subject: node.key });
      renderMain();
      focusLater(`method:${node.key}`);
      break;
    default:
      go({ subject: node.key });
  }
}

/**
 * A person's word that what a build does with an undecided node is right:
 * keep for a table, keep_real for a column or path, as a decision of theirs.
 */
function confirmKept(node) {
  const table = node.level === "table";
  const choice = table ? { channel: "disposition", disposition: "keep" } : { channel: "handling", method: "keep_real" };
  return write("changes", { subject: node.key, choice, reasoning: `Confirmed. ${node.kept}.` }, node.key, `Confirmed ${node.key}: ${table ? "keep" : "keep real"}`);
}

function keptActions(node, key) {
  if (!model.confirmable(node) || state.editing.has(key)) {
    return null;
  }
  return el(
    "div",
    { class: "actions" },
    decides(key) ? button("✓ Confirm", () => confirmKept(node).catch(shown("Couldn't confirm")), { class: "btn primary", title: node.level === "table" ? "Decide to keep it" : "Decide to keep its real values" }) : null,
    button("✎ Change", () => {
      state.editing.add(key);
      renderMain();
      focusLater(`method:${key}`);
    }),
  );
}

function focusLater(name) {
  requestAnimationFrame(() => [...document.querySelectorAll("[data-focus]")].find((node) => node.dataset.focus === name)?.focus());
}

/** Accept, reject or confirm a decision, as of the version of its subject the person saw. */
async function decide(decision, action, key, reason) {
  const detail = state.details.get(key) ?? { version: versionOf(key) };
  const request = decisionRequest(detail, decision, action, reason.trim() === "" ? undefined : reason.trim());
  if (request.body.reasoning === undefined) {
    delete request.body.reasoning;
  }
  const words = model.describeChoice(decision.choice);
  const verb = { accept: "Accepted", reject: "Rejected", confirm: "Confirmed" }[action];
  try {
    const answer = await post(request.path, request.body);
    state.drafts.delete(`reason:${decision.id}`);
    await refreshSubjects([key]);
    await loadChanges();
    const change = state.changes.find((each) => each.can_undo && each.events.includes(answer.event.seq));
    toast(`${verb} ${words} on ${key}`, change?.id ?? null);
    render();
    return true;
  } catch (error) {
    if (error instanceof ApiError && error.code === "stale_version") {
      await refreshSubjects([key]);
      render();
    }
    failed(error, `Couldn't ${action} ${words} on ${key}`);
    return false;
  }
}

function schemaDetail() {
  const key = state.view.subject;
  if (key === null) {
    return el("p", { class: "hint" }, "Pick a table or column on the left to see what the survey knows about it and decide how it is copied.");
  }
  const node = state.tree.nodes.get(key);
  const detail = state.details.get(key);
  if (detail === undefined) {
    loadDetail(key);
    return el("p", { class: "hint", role: "status" }, "Reading…");
  }
  if (detail === null || node === undefined) {
    return el("p", { class: "hint" }, `The survey has nothing about ${key} yet.`);
  }
  return node.level === "table" ? tableDetail(node, detail) : columnDetail(node, detail);
}

function heading(node, detail) {
  const claim = model.claimOn(state.survey.claims, node.key);
  const locks = liveLocks(node.key);
  const status = node.status;
  return [
    el("div", { class: "crumb" }, model.crumbs(node, model.sourcesOf(state.survey).length > 1).map((name) => [name, " › "])),
    el("h2", {}, node.name, " ", status ? pill(status) : null),
    claim
      ? el(
          "div",
          { class: "banner" },
          `⚑ ${model.describeActor(claim.actor)} is working on ${claim.subject}${claim.note ? `: ${claim.note}` : ""}. Proposals may be coming. The claim ends in ${model.minutesLeft(claim.expires_at, new Date())} minutes unless they keep working.`,
        )
      : null,
    locks.map((lock) =>
      el(
        "div",
        { class: "banner lock" },
        `🔒 Locked by ${model.describeActor(lock.by)}${lock.agents ? " (an agent's lock: any person who decides here may lift it)" : ""}: ${lock.reasoning}. Changing it takes the locker or an owner; anyone else's proposal goes to the locker as a question. `,
        canLift(lock) ? button("Lift the lock", () => liftLock(lock, node.key), { class: "btn small" }) : null,
      ),
    ),
    el("div", { class: "facts" }, model.factChips(detail.facts).map((chip) => el("span", { class: "fact" }, chip.text))),
  ];
}

function liveLocks(key) {
  const ids = new Set(state.summaries.get(key)?.locks ?? []);
  return (state.access?.locks ?? []).filter((lock) => ids.has(lock.id) && (lock.lifted === null || lock.lifted === undefined));
}

function canLift(lock) {
  if (state.me === null) {
    return false;
  }
  if (isOwner() || lock.by.id === state.me.actor.id) {
    return true;
  }
  return lock.agents && lock.subject !== null && decides(lock.subject);
}

async function liftLock(lock, key) {
  const reason = window.prompt("Why lift this lock?");
  if (!reason) {
    return;
  }
  await write(`locks/${lock.id}/lift`, { reasoning: reason }, lock.subject ?? key ?? null, "Lifted the lock");
  await loadAccess();
  render();
}

async function placeLock(body, key) {
  const reason = window.prompt("Why is this settled? The lock records your reason.");
  if (!reason) {
    return;
  }
  await write("locks", { ...body, reasoning: reason }, key, "Locked");
  await loadAccess();
  render();
}

function columnDetail(node, detail) {
  return [
    ...heading(node, detail),
    el(
      "div",
      { class: "cols2" },
      el("div", {}, handlingCard(node, detail), questionsCard(node, detail), decisionsCard(node, detail), historyCard(detail)),
      el("div", {}, assistantCard(node, detail, columnButtons(node, detail))),
    ),
  ];
}

function tableDetail(node, detail) {
  const columns = node.children.filter((child) => child.level === "column");
  const tally = {};
  for (const column of columns) {
    const what = model.rowSummary(column).text || "no history";
    tally[what] = (tally[what] ?? 0) + 1;
  }
  const facts = heading(node, detail);
  facts.at(-1).append(el("span", { class: "fact" }, `${columns.length} columns: ${Object.entries(tally).map(([what, n]) => `${n} ${what}`).join(", ") || "none read yet"}`));
  const batch = model.offersBatch(node, state.me?.actor.kind === "human" ? model.roleAt(state.me, node.key) : null)
    ? el("div", { class: "actions" }, button("✓ Accept…", () => openBatch(node.key).catch(shown("Couldn't preview the batch")), { title: "Accept the proposals and confirm the unreviewed decisions in this table and its columns" }))
    : null;
  return [
    ...facts,
    batch,
    previewCard(node),
    el(
      "div",
      { class: "cols2" },
      el("div", {}, dispositionCard(node, detail), timeCard(node, detail), questionsCard(node, detail), decisionsCard(node, detail), historyCard(detail)),
      el("div", {}, assistantCard(node, detail, [button("How does the code use it?", () => codeUse(node, detail), { class: "btn aibtn" })])),
    ),
  ];
}

// Handling and disposition

function proposalBlock(node, proposal, key) {
  if (proposal === null) {
    return null;
  }
  const decidesHere = decides(key);
  const draftKey = `reason:${proposal.id}`;
  const reason = el("input", {
    type: "text",
    focus: draftKey,
    placeholder: "Reason (needed to reject; optional to accept)",
    "aria-label": `Reason for deciding proposal ${proposal.id}`,
    value: state.drafts.get(draftKey) ?? "",
    oninput: (event) => state.drafts.set(draftKey, event.target.value),
  });
  const full = state.details.get(key)?.decisions.find((decision) => decision.id === proposal.id);
  return el(
    "div",
    { class: "reason" },
    el("b", {}, `Proposed: ${model.describeChoice(proposal.choice)}`),
    ` by ${model.describeActor(proposal.by)}, ${model.shortTime(proposal.at)} UTC.`,
    model.describeSupporters(full?.supporters) ? el("div", { class: "hint" }, model.describeSupporters(full.supporters)) : null,
    full?.reasoning ? el("div", { class: "why" }, el("b", {}, "Why: "), full.reasoning) : null,
    decidesHere
      ? el(
          "div",
          { class: "actions" },
          reason,
          button("✓ Accept", () => decide(proposal, "accept", key, state.drafts.get(draftKey) ?? ""), { class: "btn primary", focus: `accept:${proposal.id}` }),
          button("✕ Reject", () => {
            const why = state.drafts.get(draftKey) ?? "";
            if (why.trim() === "") {
              notify("Say why you reject it: the proposer reads your reason.", "warn");
              focusLater(draftKey);
              return;
            }
            decide(proposal, "reject", key, why).catch(shown("Couldn't reject"));
          }),
          state.editing.has(key)
            ? null
            : button("✎ Something else", () => {
                state.editing.add(key);
                renderMain();
                focusLater(`method:${key}`);
              }),
        )
      : el("p", { class: "hint" }, "Only someone who decides here can accept or reject it."),
  );
}

function reviewActions(node, live, key) {
  if (live === null) {
    return null;
  }
  if (!decides(key)) {
    // A contributor proposes; someone who decides here accepts or rejects it.
    return state.editing.has(key) || model.roleAt(state.me, key) === null
      ? null
      : el(
          "div",
          { class: "actions" },
          button("✎ Propose something else", () => {
            state.editing.add(key);
            renderMain();
            focusLater(`method:${key}`);
          }),
        );
  }
  const full = state.details.get(key)?.decisions.find((decision) => decision.id === live.id);
  const actions = full ? model.actionsFor(full, true) : [];
  const editing = state.editing.has(key);
  return el(
    "div",
    { class: "actions" },
    actions.includes("confirm") ? button("✓ Looks right", () => decide(live, "confirm", key, ""), { class: "btn primary" }) : null,
    actions.includes("accept") ? button(live.stale ? "✓ Accept again" : "✓ Confirm", () => decide(live, "accept", key, ""), { class: "btn primary" }) : null,
    editing ? null : button("✎ Change", () => {
      state.editing.add(key);
      renderMain();
      focusLater(`method:${key}`);
    }),
    button("🔒 Lock", () => placeLock({ decision: live.id }, key), { title: "Settle this decision: changing it then takes you or an owner" }),
    actions.includes("confirm") ? el("span", { class: "hint" }, "\"Looks right\" marks it reviewed by you.") : null,
  );
}

function handlingCard(node, detail) {
  const key = node.key;
  const summary = state.summaries.get(key) ?? null;
  const live = model.currentLive(summary, "handling");
  const proposal = (summary?.live ?? []).filter((brief) => brief.status === "proposed" && brief.channel === "handling").at(-1) ?? null;
  const hooks = summary?.rewritten_by ?? [];
  const current = live
    ? el("div", { class: "current" }, pill(live.review === "adopted" ? "adopted" : live.stale ? "stale" : live.reviewed ? "accepted" : "unreviewed"), el("span", { class: "what" }, model.describeChoice(live.choice)), el("span", { class: "hint" }, live.review === "adopted" ? "From the starting spec" : `Accepted by ${model.describeActor(live.by)}`))
    : hooks.length > 0
      ? el("div", { class: "current" }, pill("accepted", "↻ Hook"), el("span", { class: "what" }, hooks.map((hook) => hook.label).join("; ")))
      : node.kept
        ? el("div", { class: "current" }, pill("unreviewed"), el("span", { class: "what" }, node.kept))
        : el("div", { class: "current" }, el("span", { class: "hint" }, "Pick one. A suggestion is outlined."));
  const showForm = state.editing.has(key) || (live === null && hooks.length === 0 && proposal === null && !model.confirmable(node));
  return el(
    "section",
    { class: "card", "aria-label": "Handling" },
    el("h3", {}, "Handling"),
    current,
    proposalBlock(node, proposal, key),
    reviewActions(node, live, key),
    live === null && hooks.length === 0 && proposal === null ? keptActions(node, key) : null,
    showForm ? handlingForm(node, detail, live, proposal) : null,
  );
}

function suggestionFor(node, detail, proposal) {
  if (proposal !== null && proposal.choice.channel === "handling") {
    return proposal.choice.method;
  }
  const verdict = model.latestVerdict(detail.facts);
  return verdict === null ? null : (model.suggestHandling(verdict.fact.kind, node.name)?.method ?? "keep_real");
}

function handlingForm(node, detail, live, proposal) {
  const key = node.key;
  // With nothing decided or proposed, nothing is picked: the suggestion is only outlined.
  const form = state.forms.get(key) ?? model.formFromChoice(live?.choice ?? proposal?.choice ?? null, null);
  state.forms.set(key, form);
  const suggested = suggestionFor(node, detail, proposal);
  const decidesHere = decides(key);
  const changed = () => renderMain();
  const methods = el(
    "div",
    { class: "methods", role: "radiogroup", "aria-label": "Handling method" },
    model.METHODS.map((method, index) =>
      el(
        "button",
        {
          type: "button",
          role: "radio",
          class: `method${suggested === method.method ? " sugg" : ""}`,
          "aria-checked": String(form.method === method.method),
          tabindex: form.method === method.method || (index === 0 && !model.METHODS.some((each) => each.method === form.method)) ? 0 : -1,
          focus: form.method === method.method ? `method:${key}` : `method:${key}:${method.method}`,
          title: suggested === method.method ? "Suggested" : method.blurb,
          onclick: () => {
            form.method = method.method;
            changed();
            focusLater(`method:${key}`);
          },
          onkeydown: (event) => {
            const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
            if (step !== undefined) {
              event.preventDefault();
              const at = model.METHODS.findIndex((each) => each.method === form.method);
              form.method = model.METHODS[(at + step + model.METHODS.length) % model.METHODS.length].method;
              changed();
              focusLater(`method:${key}`);
            }
          },
        },
        el("b", {}, method.label),
        el("span", {}, method.blurb),
      ),
    ),
  );
  const field = (label, control, hint = null) => {
    const id = `f-${key}-${label}`.replace(/[^A-Za-z0-9_-]/g, "_");
    control.id = id;
    return el("div", { class: "field" }, el("label", { for: id }, label), hint ? el("span", {}, control, " ", el("span", { class: "hint" }, hint)) : control);
  };
  const bind = (name, kind = "value") => (event) => {
    form[name] = kind === "checked" ? event.target.checked : event.target.value;
  };
  const fields = [];
  switch (form.method) {
    case "fake":
      fields.push(
        field("Faker", el("select", { focus: `faker:${key}`, onchange: bind("faker") }, model.FAKERS.map((faker) => el("option", { value: faker, selected: form.faker === faker }, faker)))),
        field("Locale", el("select", { focus: `locale:${key}`, onchange: bind("locale") }, model.LOCALES.map((locale) => el("option", { value: locale, selected: form.locale === locale }, locale || "the spec's first")))),
        field("Unique", el("input", { type: "checkbox", focus: `unique:${key}`, checked: form.unique, onchange: bind("unique", "checked") }), "one fake per real value, for unique columns"),
      );
      break;
    case "hash":
      fields.push(field("Length", el("input", { type: "number", min: 8, max: 64, focus: `length:${key}`, value: String(form.length), oninput: bind("length") }), "hex characters, 8 to 64"));
      break;
    case "scrub":
      fields.push(
        el(
          "fieldset",
          { class: "field" },
          el("legend", { class: "label" }, "Find"),
          el(
            "div",
            { class: "checks" },
            model.SCRUB_KINDS.map((kind) =>
              el(
                "label",
                {},
                el("input", {
                  type: "checkbox",
                  checked: form.scrub.includes(kind),
                  focus: `scrub:${key}:${kind}`,
                  onchange: (event) => {
                    form.scrub = event.target.checked ? [...form.scrub, kind] : form.scrub.filter((each) => each !== kind);
                  },
                }),
                ` ${kind.replaceAll("_", " ")}`,
              ),
            ),
          ),
        ),
      );
      break;
    case "format_preserving":
      fields.push(field("Luhn", el("input", { type: "checkbox", focus: `luhn:${key}`, checked: form.luhn, onchange: bind("luhn", "checked") }), "keep the check digit valid, for card numbers"));
      break;
    case "fixed":
      fields.push(
        field(
          "Type",
          el(
            "select",
            { focus: `fixedtype:${key}`, onchange: (event) => { form.fixedType = event.target.value; changed(); } },
            ["text", "number", "boolean", "null"].map((type) => el("option", { value: type, selected: form.fixedType === type }, type)),
          ),
        ),
      );
      if (form.fixedType === "boolean") {
        fields.push(field("Value", el("select", { focus: `fixed:${key}`, onchange: bind("fixed") }, ["true", "false"].map((value) => el("option", { value, selected: form.fixed === value }, value)))));
      } else if (form.fixedType !== "null") {
        fields.push(field("Value", el("input", { type: "text", focus: `fixed:${key}`, value: form.fixed, oninput: bind("fixed") }), "the same in every row"));
      }
      break;
    case "expression":
      fields.push(
        field("Expression", el("input", { type: "text", focus: `expression:${key}`, value: form.expression, oninput: bind("expression") }), "SQL in the source's engine"),
        field("Where", el("input", { type: "text", focus: `where:${key}`, value: form.where, oninput: bind("where") }), "optional: only rows that match"),
      );
      break;
    default:
      break;
  }
  const draftKey = `why:${key}`;
  const reason = el("textarea", {
    rows: 3,
    focus: draftKey,
    value: state.drafts.get(draftKey) ?? "",
    placeholder: form.method === "public_data" ? "Why the values are public: the spec keeps it beside the column" : "Optional",
    oninput: (event) => state.drafts.set(draftKey, event.target.value),
  });
  const save = async () => {
    const made = model.choiceFromForm(form);
    if (made.error) {
      notify(made.error, "warn");
      return;
    }
    const why = (state.drafts.get(draftKey) ?? "").trim();
    if (form.method === "public_data" && why === "") {
      notify("Public data keeps real values, so say why they are public: the spec keeps your reason beside the column.", "warn");
      focusLater(draftKey);
      return;
    }
    // Public data changes with its reasoning alone, which the session compares.
    if (live !== null && form.method !== "public_data" && model.sameChoice(made.choice, live.choice)) {
      // Saving what it has reviews it, or turns down the proposal beside it.
      const detailed = (brief) => state.details.get(key)?.decisions.find((decision) => decision.id === brief.id) ?? brief;
      const kept = decidesHere ? model.keeping(detailed(live), proposal && detailed(proposal)) : null;
      if (kept === null) {
        notify("That is what the column already has.", "info");
        return;
      }
      const reason = why || (kept.action === "reject" ? `Kept ${model.describeChoice(live.choice)}` : "");
      if (!(await decide(kept.decision, kept.action, key, reason))) {
        return;
      }
      state.editing.delete(key);
      state.forms.delete(key);
      state.drafts.delete(draftKey);
      renderMain();
      return;
    }
    const body = { subject: key, choice: made.choice, ...(why === "" ? {} : { reasoning: why }) };
    const words = model.describeChoice(made.choice);
    const answer = decidesHere
      ? await write("changes", body, key, `${live === null ? "Set" : "Changed"} ${key} to ${words}`)
      : await write("decisions", { ...body, reasoning: why || "Proposed in the web view" }, key, `Proposed ${words} for ${key}`);
    if (answer !== null) {
      state.editing.delete(key);
      state.forms.delete(key);
      state.drafts.delete(draftKey);
      renderMain();
    }
  };
  return el(
    "div",
    { class: "change-form" },
    methods,
    fields,
    field(form.method === "public_data" ? "Reason (required)" : "Reason", reason),
    el(
      "div",
      { class: "actions" },
      button(decidesHere ? "Save handling" : "Propose", save, { class: "btn primary" }),
      model.RULED.has(form.method) ? button("✦ Try on sample", () => tryRule(node, form), { class: "btn aibtn" }) : null,
      state.editing.has(key) ? button("Cancel", () => { state.editing.delete(key); state.forms.delete(key); renderMain(); }) : null,
      el("span", { class: "hint" }, decidesHere ? (live === null ? "Saving decides it." : "Replaces the current choice. Undo puts it back.") : "You can propose; someone who decides here accepts."),
    ),
  );
}

function dispositionCard(node, detail) {
  const key = node.key;
  const summary = state.summaries.get(key) ?? null;
  const live = model.currentLive(summary, "disposition");
  const proposal = (summary?.live ?? []).filter((brief) => brief.status === "proposed" && brief.channel === "disposition").at(-1) ?? null;
  const covered = model.describeCoverage(node.covered);
  const form = state.forms.get(key) ?? { disposition: live?.choice.disposition ?? "keep" };
  state.forms.set(key, form);
  const editing = state.editing.has(key) || (live === null && node.covered === null && proposal === null && !node.kept);
  const draftKey = `why:${key}`;
  const decidesHere = decides(key);
  const save = async () => {
    const choice = { channel: "disposition", disposition: form.disposition };
    if (live !== null && live.choice.disposition === form.disposition) {
      notify("That is what the table already has.", "info");
      return;
    }
    const why = (state.drafts.get(draftKey) ?? "").trim();
    const body = { subject: key, choice, ...(why === "" ? {} : { reasoning: why }) };
    const answer = decidesHere
      ? await write("changes", body, key, `Set ${key} to ${form.disposition.replaceAll("_", " ")}`)
      : await write("decisions", { ...body, reasoning: why || "Proposed in the web view" }, key, `Proposed ${form.disposition} for ${key}`);
    if (answer !== null) {
      state.editing.delete(key);
      state.forms.delete(key);
      renderMain();
    }
  };
  return el(
    "section",
    { class: "card", "aria-label": "Disposition" },
    el("h3", {}, "Disposition"),
    live
      ? el("div", { class: "current" }, pill(live.review === "adopted" ? "adopted" : live.reviewed ? "accepted" : "unreviewed"), el("span", { class: "what" }, model.describeChoice(live.choice)))
      : covered
        ? el("div", { class: "current" }, el("span", {}, covered), " ", button("Go to the pattern", () => go({ tab: "patterns" }), { class: "link" }))
        : el("div", { class: "current" }, pill("unreviewed"), el("span", { class: "what" }, node.kept ?? "")),
    proposalBlock(node, proposal, key),
    reviewActions(node, live, key),
    live === null && proposal === null ? keptActions(node, key) : null,
    editing
      ? el(
          "div",
          {},
          el(
            "div",
            { class: "methods", role: "radiogroup", "aria-label": "Disposition" },
            model.DISPOSITIONS.map((each) =>
              el(
                "button",
                {
                  type: "button",
                  role: "radio",
                  class: "method",
                  "aria-checked": String(form.disposition === each.disposition),
                  focus: form.disposition === each.disposition ? `method:${key}` : `method:${key}:${each.disposition}`,
                  onclick: () => {
                    form.disposition = each.disposition;
                    renderMain();
                    focusLater(`method:${key}`);
                  },
                },
                el("b", {}, each.label),
                el("span", {}, each.blurb),
              ),
            ),
          ),
          el("div", { class: "field" }, el("label", { for: `why-${key}` }, "Reason"), el("input", { id: `why-${key}`, type: "text", focus: draftKey, value: state.drafts.get(draftKey) ?? "", placeholder: "Optional", oninput: (event) => state.drafts.set(draftKey, event.target.value) })),
          el("div", { class: "actions" }, button(decidesHere ? "Save disposition" : "Propose", save, { class: "btn primary" }), state.editing.has(key) ? button("Cancel", () => { state.editing.delete(key); renderMain(); }) : null),
        )
      : null,
  );
}

// A table's time column

function timeCard(node, detail) {
  const key = node.key;
  const fact = model.timeFact(detail?.facts ?? []);
  const live = model.currentLive(state.summaries.get(key) ?? null, "time");
  if (fact === null && live === null) {
    return null;
  }
  const draftKey = `time:${key}`;
  const decidesHere = decides(key);
  const save = async () => {
    const column = (state.drafts.get(draftKey) ?? "").trim();
    const choice = { channel: "time", ...(column === "" ? {} : { column }) };
    const body = { subject: key, choice, reasoning: column === "" ? "The table has no time column to seed by" : `Seed ${key} by ${column}` };
    const answer = decidesHere
      ? await write("changes", body, key, column === "" ? `${key} has no time column` : `Set ${key}'s time column to ${column}`)
      : await write("decisions", body, key, `Proposed a time column for ${key}`);
    if (answer !== null) {
      state.drafts.delete(draftKey);
      renderMain();
    }
  };
  return el(
    "section",
    { class: "card", "aria-label": "Time column" },
    el("h3", {}, "Time column"),
    el("p", {}, model.describeTime(fact, live)),
    el("p", { class: "hint" }, "Seeded sizes select this table's rows by this column, and their estimates count by it. Change it if another column says better when a row was made; leave it empty if no column does."),
    el(
      "div",
      { class: "field" },
      el("label", { for: `time-${key}` }, "Column"),
      el("input", { id: `time-${key}`, type: "text", class: "mono", focus: draftKey, value: state.drafts.get(draftKey) ?? live?.choice.column ?? fact?.column ?? "", oninput: (event) => state.drafts.set(draftKey, event.target.value) }),
    ),
    el("div", { class: "actions" }, button(decidesHere ? "Save time column" : "Propose", () => save().catch(shown("Couldn't change the time column")), { class: "btn primary" })),
  );
}

// Questions, decisions and history

/**
 * A button for each decision a question offers. Someone who decides here
 * makes it, which answers the question; anyone else proposes it.
 */
function choicesOf(question, key) {
  const choices = question.choices ?? [];
  if (choices.length === 0) {
    return null;
  }
  const decidesHere = decides(key);
  return el(
    "div",
    { class: "actions" },
    el("span", { class: "hint" }, decidesHere ? "Pick one:" : "Propose one:"),
    choices.map((choice) => {
      const words = model.describeChoice(choice);
      const body = { subject: key, choice, reasoning: `Picked ${words} in answer to the question` };
      return button(words, () =>
        decidesHere
          ? write("changes", body, key, `Set ${key} to ${words}`)
          : write("decisions", body, key, `Proposed ${words} for ${key}`),
      );
    }),
  );
}

function questionsCard(node, detail) {
  const key = node.key;
  const open = detail.questions.filter((question) => question.status === "open");
  const askKey = `ask:${key}`;
  const toKey = `askto:${key}`;
  return el(
    "section",
    { class: "card", "aria-label": "Questions" },
    el("h3", {}, "Questions"),
    open.length === 0 ? el("p", { class: "hint" }, "None open.") : null,
    open.map((question) => {
      const answerKey = `answer:${question.id}`;
      return el(
        "div",
        { class: "decision" },
        el("div", {}, el("b", {}, "? "), question.question),
        el("div", { class: "hint" }, `asked by ${model.describeActor(question.asked_by)}${question.to ? `, to ${question.to}` : ""}`),
        choicesOf(question, key),
        el("textarea", { focus: answerKey, "aria-label": `Answer to question ${question.id}`, value: state.drafts.get(answerKey) ?? "", oninput: (event) => state.drafts.set(answerKey, event.target.value) }),
        el(
          "div",
          { class: "actions" },
          model.mayAnswer(question, model.roleAt(state.me, key))
            ? null
            : el("span", { class: "hint" }, `Only ${question.to === "role/owner" ? "an owner" : "someone who decides here"} can answer it.`),
          button("Answer", async () => {
            const answer = (state.drafts.get(answerKey) ?? "").trim();
            if (answer === "") {
              notify("Write the answer first.", "warn");
              return;
            }
            if ((await write(`questions/${question.id}/answer`, { answer, reasoning: answer }, key, "Answered the question")) !== null) {
              state.drafts.delete(answerKey);
            }
          }, { class: "btn primary", disabled: !model.mayAnswer(question, model.roleAt(state.me, key)) }),
          question.asked_by.id === state.me?.actor.id ? button("Withdraw", () => write(`questions/${question.id}/withdraw`, { reasoning: "Withdrawn by the person who asked" }, key, "Withdrew the question")) : null,
        ),
      );
    }),
    el(
      "details",
      {},
      el("summary", {}, "Ask a question"),
      el("textarea", { focus: askKey, "aria-label": "Your question", value: state.drafts.get(askKey) ?? "", oninput: (event) => state.drafts.set(askKey, event.target.value) }),
      el(
        "div",
        { class: "actions" },
        el(
          "select",
          { "aria-label": "Ask whom", focus: toKey, onchange: (event) => state.drafts.set(toKey, event.target.value) },
          [["", "Anyone"], ["role/decider", "Whoever decides here"], ["role/owner", "An owner"]].map(([value, label]) => el("option", { value, selected: (state.drafts.get(toKey) ?? "") === value }, label)),
        ),
        button("Ask", async () => {
          const question = (state.drafts.get(askKey) ?? "").trim();
          if (question === "") {
            notify("Write the question first.", "warn");
            return;
          }
          const to = state.drafts.get(toKey) ?? "";
          if ((await write("questions", { subject: key, question, ...(to ? { to } : {}), reasoning: question }, key, "Asked the question")) !== null) {
            state.drafts.delete(askKey);
          }
        }),
      ),
    ),
  );
}

/** Plain words for something the survey numbered, with the number kept in a tooltip. */
function traced(described) {
  return el("span", { class: "traced", title: described.title }, described.text);
}

function tracedList(items) {
  return items.map((item, index) => [index > 0 ? "; " : "", traced(item)]);
}

function decisionsCard(node, detail) {
  const key = node.key;
  if (detail.decisions.length === 0) {
    return null;
  }
  const context = model.contextOf(detail);
  return el(
    "details",
    { class: "card" },
    el("summary", {}, `All decisions (${detail.decisions.length})`),
    [...detail.decisions].reverse().map((decision) =>
      el(
        "div",
        { class: "decision" },
        el("div", {}, el("b", { title: `decision ${decision.id}` }, `${decision.channel}: ${model.describeChoice(decision.choice)}`), ` · ${decision.status}${decision.review ? `, ${decision.review}` : ""}`),
        el(
          "div",
          { class: "hint" },
          `proposed by ${model.describeActor(decision.proposed_by)}`,
          decision.supporters?.length > 0 ? `, supported by ${decision.supporters.map(model.describeActor).join(", ")}` : "",
          decision.decided_by ? `; ${decision.status === "rejected" ? "rejected" : "accepted"} by ${model.describeActor(decision.decided_by)}${decision.decided_by.kind === "agent" ? " under an owner's grant, so unreviewed until a person accepts it again" : ""}` : "",
        ),
        decision.reasoning ? el("div", {}, decision.reasoning) : null,
        decision.stale.length > 0 ? el("div", {}, pill("stale", "⟳ rests on something that changed: "), tracedList(decision.stale.map((seq) => model.describeSeq(seq, context)))) : null,
        decision.evidence.length > 0 ? el("div", { class: "hint" }, "Evidence: ", tracedList(decision.evidence.map((item) => model.describeEvidence(item, context)))) : null,
      ),
    ),
  );
}

function historyCard(detail) {
  const context = model.contextOf(detail);
  return el(
    "details",
    { class: "card" },
    el("summary", {}, `History (${detail.events.length} events)`),
    el(
      "ul",
      { class: "trail" },
      detail.events.map((event) =>
        el(
          "li",
          {},
          `${model.shortTime(event.at)} · `,
          traced(model.describeEvent(event, context)),
          event.reasoning ? el("div", { class: "reasoning" }, event.reasoning) : null,
        ),
      ),
    ),
  );
}

// The assistant: buttons that run inquiries, and a chat that plans API calls

function answersOf(key) {
  let found = state.answers.get(key);
  if (found === undefined) {
    found = [];
    state.answers.set(key, found);
  }
  return found;
}

function addAnswer(key, label) {
  const entry = { label, status: "running", lines: [], plan: null };
  answersOf(key).unshift(entry);
  renderMain();
  return entry;
}

function finishAnswer(entry, status, lines) {
  entry.status = status;
  entry.lines = lines;
  renderMain();
}

/**
 * Ask an inquiry for the signed-in person. Its answer arrives later, as an
 * `inquiry.ended` event; `ended(inquiry, facts)` then reads its facts and
 * says what they mean. The answer is kept by subject, so a person who looks
 * at something else and comes back finds it.
 */
async function inquire(key, body, entry, ended, lost = () => {}) {
  const send = () => post("inquiries", { subject: key, reasoning: `${entry.label}, asked from the web view`, if_version: versionOf(key), ...body });
  let answer;
  try {
    answer = await send();
  } catch (error) {
    if (error instanceof ApiError && error.code === "stale_version") {
      await refreshSubjects([key]);
      try {
        answer = await send();
      } catch (again) {
        finishAnswer(entry, "failed", [again.message]);
        failed(again, entry.label);
        lost();
        return;
      }
    } else {
      finishAnswer(entry, "failed", [error.message]);
      failed(error, entry.label);
      lost();
      return;
    }
  }
  const id = answer.event.seq;
  state.running.set(id, { key, entry, ended, lost });
  if (state.ended.has(id)) {
    await inquiryEnded(id);
  }
}

async function inquiryEnded(id) {
  const running = state.running.get(id);
  if (running === undefined) {
    state.ended.add(id);
    return;
  }
  state.running.delete(id);
  const inquiry = await get(`inquiries/${id}`);
  if (inquiry.status !== "answered") {
    finishAnswer(running.entry, "failed", [inquiry.error ?? `The inquiry was ${inquiry.status}.`]);
    running.lost();
    return;
  }
  state.details.delete(inquiry.subject);
  const detail = await detailOf(inquiry.subject);
  const facts = detail.facts.filter((fact) => inquiry.facts.includes(fact.id));
  await running.ended(inquiry, facts, detail);
}

function columnButtons(node, detail) {
  return [
    button("Propose a handling", () => proposeHandling(node), { class: "btn aibtn" }),
    button("Show synthetic values", () => syntheticValues(node), { class: "btn aibtn" }),
    button("How does the code use it?", () => codeUse(node, detail), { class: "btn aibtn" }),
  ];
}

function proposeHandling(node) {
  const key = node.key;
  const entry = addAnswer(key, "Propose a handling");
  inquire(key, { inquiry: "verdict" }, entry, async (inquiry, facts, detail) => {
    const verdict = model.latestVerdict(facts.filter((fact) => fact.subject === key)) ?? model.latestVerdict(detail.facts);
    if (verdict === null) {
      finishAnswer(entry, "done", ["The judge gave no verdict for it."]);
      return;
    }
    const choice = model.suggestHandling(verdict.fact.kind, node.name) ?? { channel: "handling", method: "keep_real" };
    // The proposal carries why, so whoever decides reads it beside the proposal.
    const read = model.whySuggested(verdict);
    const live = model.currentLive(state.summaries.get(key), "handling");
    if (live !== null && model.sameChoice(live.choice, choice)) {
      finishAnswer(entry, "done", [read, "That is the current handling, so nothing new is proposed."]);
      return;
    }
    try {
      await post("decisions", { subject: key, choice, rests_on: [verdict.id], reasoning: read, if_version: versionOf(key) });
      await refreshSubjects([key]);
      finishAnswer(entry, "done", [read, `Proposed ${model.describeChoice(choice)}. Accept or reject it in Handling, where this reasoning shows beside it.`]);
    } catch (error) {
      finishAnswer(entry, "failed", [read, `The proposal was refused: ${error.message}`]);
    }
    render();
  }).catch(shown(entry.label));
}

function syntheticValues(node) {
  const key = node.key;
  const entry = addAnswer(key, "Show synthetic values");
  const examples = async (kind) => {
    const made = [];
    let left = 3;
    const settle = (detail) => {
      left -= 1;
      if (left > 0) {
        return;
      }
      const shape = detail === null ? undefined : model.factChips(detail.facts).find((chip) => chip.kind === "shape");
      finishAnswer(entry, made.length === 0 ? "failed" : "done", [
        made.length === 0 ? "The judge wrote no example that passed the check against the sampled values." : { examples: made },
        shape ? `The sampled values' shape: ${shape.text}.` : null,
      ].filter(Boolean));
    };
    for (let n = 0; n < 3; n += 1) {
      const one = { label: entry.label };
      await inquire(key, { inquiry: "example", judged: kind }, one, async (inquiry, facts, detail) => {
        made.push(...facts.filter((fact) => fact.fact.fact === "example"));
        settle(detail);
      }, () => settle(null));
    }
  };
  const verdict = model.latestVerdict(state.details.get(key)?.facts ?? []);
  if (verdict !== null) {
    examples(verdict.fact.kind).catch(shown(entry.label));
    return;
  }
  const first = { label: entry.label };
  inquire(key, { inquiry: "verdict" }, first, async (inquiry, facts, detail) => {
    const found = model.latestVerdict(detail.facts);
    await examples(found?.fact.kind ?? "none");
  }, () => finishAnswer(entry, "failed", first.lines)).catch(shown(entry.label));
}

function tryRule(node, form) {
  const made = model.ruleFromForm(form);
  if (made.error) {
    notify(made.error, "warn");
    return;
  }
  const key = node.key;
  const entry = addAnswer(key, `Try ${model.describeChoice({ channel: "handling", method: form.method, rule: made.rule })} on the sample`);
  const body = { inquiry: "try_rule", rule: made.rule, ...(form.method === "expression" && form.where.trim() ? { where: form.where.trim() } : {}) };
  inquire(key, body, entry, async (inquiry, facts) => {
    finishAnswer(entry, "done", facts.length === 0 ? ["The trial wrote no facts."] : facts.map((fact) => model.describeFact(fact.fact)));
  }).catch(shown(entry.label));
}

async function codeUse(node, detail) {
  const key = node.key;
  const entry = addAnswer(key, "How does the code use it?");
  const code = state.features.code;
  let lines = [];
  if (code !== null) {
    const unscanned = code.code.filter((base) => base.scanned === null && base.location);
    for (const base of unscanned) {
      try {
        await post(`code/${encodeURIComponent(base.name)}/rescan`, { reasoning: "Scanned to see how the code uses a subject", if_version: versionOf(base.key) });
      } catch (error) {
        lines.push(`Couldn't scan ${base.name}: ${error.message}`);
      }
    }
    if (unscanned.length > 0) {
      await loadFeatures();
    }
    const uses = state.features.code.code.flatMap((base) =>
      base.uses.filter((use) => use.subject === key || use.subject.startsWith(`${key}.`) || use.subject.startsWith(`${key}:`)).map((use) => ({ record: { id: use.fact, contradicted: null, fact: { fact: "code_use", code: base.name, path: use.path, line: use.line, use: use.use } } })),
    );
    lines = [...lines, { uses: model.codeUses(uses.map((each) => each.record)) }];
  } else {
    lines.push({ uses: model.codeUses(detail.facts) });
  }
  finishAnswer(entry, "done", lines);
}

function answerLines(entry) {
  return entry.lines.map((line) => {
    if (typeof line === "string") {
      return el("div", {}, line);
    }
    if (line.examples) {
      return el(
        "div",
        {},
        el("div", {}, el("b", {}, "Synthetic values "), el("span", { class: "pill ai" }, "made up, not real")),
        el(
          "ul",
          { class: "samples" },
          line.examples.map((fact) => el("li", {}, el("div", { class: "mono made-up" }, fact.fact.example), el("div", { class: "hint" }, model.describeCheck(fact.fact)))),
        ),
      );
    }
    if (line.uses) {
      if (line.uses.length === 0) {
        return el("div", {}, "No code base uses it.");
      }
      return el(
        "ul",
        {},
        line.uses.map((base) => el("li", {}, el("b", {}, base.code), el("ul", {}, base.files.map((file) => el("li", { class: "mono" }, `${file.path}: ${file.uses.map((use) => `${use.use}${use.line ? ` line ${use.line}` : ""}`).join(", ")}`))))),
      );
    }
    return null;
  });
}

function assistantCard(node, detail, buttons, extra = null) {
  const key = node?.key ?? `tab:${state.view.tab}`;
  const entries = answersOf(key);
  return el(
    "section",
    { class: "card ai", "aria-label": "Assistant" },
    el("h3", {}, "✦ Assistant"),
    el("div", { class: "actions", style: "margin-top:0" }, buttons),
    extra,
    el(
      "div",
      { "aria-live": "polite" },
      entries.map((entry) =>
        entry.plan
          ? planBlock(key, entry)
          : el("div", { class: `answer ${entry.status}` }, el("b", {}, entry.label), entry.status === "running" ? el("span", { class: "hint" }, " running inside the boundary…") : null, answerLines(entry)),
      ),
    ),
    chatBox(node?.key ?? null, key),
  );
}

function chatBox(subject, key) {
  if (!state.features.assistant) {
    return null;
  }
  const draftKey = `chat:${key}`;
  return el(
    "div",
    { class: "chat" },
    el(
      "form",
      {
        onsubmit: (event) => {
          event.preventDefault();
          ask(subject, key, (state.drafts.get(draftKey) ?? "").trim()).catch(shown("The assistant couldn't answer"));
        },
      },
      el("input", {
        type: "text",
        focus: draftKey,
        "aria-label": "Ask the assistant",
        placeholder: subject ? "Ask about this, e.g. fake these the same way as customers.email" : "Ask the assistant",
        value: state.drafts.get(draftKey) ?? "",
        oninput: (event) => state.drafts.set(draftKey, event.target.value),
      }),
      el("button", { type: "submit", class: "btn aibtn" }, "Ask"),
    ),
    el("p", { class: "hint" }, "The session's judge model reads the survey, never a value, and plans the same calls these buttons make. Nothing happens until you confirm."),
  );
}

async function ask(subject, key, request) {
  if (request === "") {
    return;
  }
  state.drafts.delete(`chat:${key}`);
  const entry = addAnswer(key, request);
  try {
    const plan = await post("assistant", subject === null ? { request } : { request, subject });
    entry.plan = { ...plan, outcomes: [], state: plan.steps.length === 0 ? "answered" : "waiting" };
    entry.status = "done";
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.code === "no_model")) {
      // Hide the box from now on; the answer below says why it went.
      state.features.assistant = false;
    }
    finishAnswer(entry, "failed", [error instanceof ApiError && error.code === "no_model" ? "The session has no judge model to plan with." : error.message]);
    if (error instanceof ApiError && error.code === "over_budget") {
      failed(error, "The assistant");
    }
    return;
  }
  renderMain();
}

function planBlock(key, entry) {
  const plan = entry.plan;
  return el(
    "div",
    { class: "plan" },
    el("div", { class: "hint" }, `You asked: ${entry.label}`),
    el("div", {}, plan.reply),
    plan.steps.length > 0
      ? el(
          "ol",
          { "aria-label": "What it will do" },
          plan.steps.map((step, index) => {
            const outcome = plan.outcomes[index];
            return el("li", { class: outcome === undefined ? "" : outcome.ok ? "done" : "failed" }, step.says, outcome && !outcome.ok ? el("div", { class: "hint" }, outcome.error.message) : null);
          }),
        )
      : null,
    plan.dropped ? el("div", { class: "hint" }, `${plan.dropped} step${plan.dropped === 1 ? "" : "s"} the model planned weren't calls the web view makes, so they were left out.`) : null,
    plan.state === "waiting"
      ? el(
          "div",
          { class: "actions" },
          button(`Do ${plan.steps.length === 1 ? "it" : `these ${plan.steps.length} steps`}`, () => runPlan(entry), { class: "btn primary" }),
          button("Cancel", () => {
            plan.state = "cancelled";
            renderMain();
          }),
        )
      : el("div", { class: "hint" }, { running: "Running…", done: "Done.", failed: "Stopped at the step that failed.", cancelled: "Cancelled: nothing was done.", answered: "" }[plan.state]),
  );
}

async function runPlan(entry) {
  const plan = entry.plan;
  plan.state = "running";
  renderMain();
  const versions = new Map([...state.summaries].map(([key, summary]) => [key, summary.version]));
  const ok = await runSteps(post, plan.steps, versions, versionOf(null), (index, outcome) => {
    plan.outcomes[index] = outcome;
    renderMain();
  });
  plan.state = ok ? "done" : "failed";
  const keys = plan.steps.map((step) => step.version_of).filter((key) => typeof key === "string");
  await refreshSubjects([...new Set(keys)]);
  await loadChanges();
  render();
}

// The row preview

function previewCard(node) {
  const key = node.key;
  const preview = state.preview?.table === key ? state.preview : null;
  if (preview === null) {
    return el(
      "section",
      { class: "card pv", "aria-label": "Preview rows" },
      el("div", { class: "pv-head" }, el("h3", { style: "margin:0" }, "Preview rows"), button("Sample rows", () => startPreview(key), { class: "btn primary" })),
      el("p", { class: "hint" }, "Samples a few rows from the source and shows them with the rules applied. Values that would be real show as made-up stand-ins unless the session allows real values and you ask for them."),
    );
  }
  const segment = (label, values, pick, current, extra = "") =>
    el(
      "div",
      { class: "seg", role: "radiogroup", "aria-label": label },
      values.map(([value, words]) =>
        el(
          "button",
          { type: "button", role: "radio", class: value === "real" ? `real ${extra}` : extra, "aria-checked": String(current === value), focus: `seg:${label}:${value}`, onclick: () => pick(value) },
          words,
        ),
      ),
    );
  const columns = model.previewColumns(preview.columns, preview.only, preview.rules);
  const real = preview.values === "real";
  return el(
    "section",
    { class: `card pv${real ? " real" : ""}`, "aria-label": "Preview rows" },
    el(
      "div",
      { class: "pv-head" },
      el("h3", { style: "margin:0" }, "Preview rows"),
      preview.realAllowed ? segment("Values", [["synthetic", "Synthetic"], ["real", "Real"]], pickValues, preview.values) : el("span", { class: "pill" }, "Synthetic"),
      segment("Rules", [["none", "With no masking"], ["spec", "As the spec stands"], ["proposals", "With proposals accepted"]], (rules) => reloadPreview({ rules }), preview.rules),
      el("span", { class: "spacer" }),
      preview.rules === "none"
        ? null
        : el("label", { class: "hint" }, el("input", { type: "checkbox", focus: "pv-only", checked: preview.only, onchange: (event) => { preview.only = event.target.checked; renderMain(); } }), " Only columns that change"),
      iconButton("⤢", preview.wide ? "Show the list again" : "Full width", () => { preview.wide = !preview.wide; renderMain(); }),
      preview.next !== null ? button("↻ 5 more", () => morePreview(), { class: "btn", focus: "pv-more" }) : el("span", { class: "hint" }, `${preview.rows.length} of ${preview.sampled} sampled rows`),
    ),
    real ? el("div", { class: "realbar", role: "note" }, "● Real data · keep your screen private") : null,
    el("p", { class: "hint" }, model.previewNote(preview.values, preview.rules), preview.disposition ? ` The table is ${model.dispositionDone(preview.disposition)} under these rules.` : ""),
    preview.loading ? el("p", { class: "hint", role: "status" }, "Reading rows…") : null,
    el(
      "div",
      { class: `pvwrap${preview.inspect === null ? " wide" : ""}` },
      el("div", { class: "gridbox", "data-scroll": "grid" }, previewGrid(preview, columns)),
      preview.inspect === null ? null : inspector(preview, columns),
    ),
    el("div", { class: "hint", style: "margin-top:6px" }, "Keys: arrows move · Enter inspects · Escape closes. Drag a header's edge to resize its column."),
  );
}

function previewGrid(preview, columns) {
  const table = el("table", { class: "pvgrid", role: "grid", "aria-label": `Rows of ${preview.table}`, "aria-rowcount": preview.rows.length + 1, onkeydown: (event) => gridKeys(event, preview, columns) });
  table.append(
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        el("th", { class: "rn", scope: "col" }, "#"),
        columns.map(({ column }) =>
          el("th", { scope: "col", title: `${column.type}${column.generated ? ", generated by the engine" : ""}` }, column.name, el("div", { class: `hm${column.proposed && preview.rules === "proposals" ? " prop" : ""}` }, preview.rules === "none" ? "no rule" : `${column.rule}${column.proposed && preview.rules === "proposals" ? " (proposal)" : ""}`)),
        ),
      ),
    ),
  );
  const body = el("tbody");
  preview.rows.forEach((row, r) => {
    const tr = el("tr", {}, el("td", { class: "rn" }, String(row.row)));
    columns.forEach(({ index }, c) => {
      const cell = row.omitted ? undefined : row.cells[index];
      const view = model.cellView(cell);
      const at = preview.at.row === r && preview.at.column === c;
      const td = el("td", {
        role: "gridcell",
        tabindex: at ? 0 : -1,
        focus: `cell:${r}:${c}`,
        class: [cell?.before !== undefined ? "chg" : "", view.kind === "error" ? "err" : ""].join(" "),
        onclick: () => {
          preview.at = { row: r, column: c };
          preview.inspect = { row: r, column: c };
          renderMain();
          focusLater(`cell:${r}:${c}`);
        },
      });
      if (view.kind === "json") {
        td.append(el("span", { class: "jchip" }, view.badge), el("span", { class: view.standIn ? "stand" : "" }, view.text));
      } else {
        td.append(el("span", { class: view.kind === "null" ? "nullv" : view.standIn ? "stand" : "" }, view.text), ...(view.size ? [el("span", { class: "badge" }, view.size)] : []));
      }
      td.title = view.standIn ? "A made-up stand-in in the real value's shape" : "";
      tr.append(td);
    });
    body.append(tr);
  });
  table.append(body);
  return table;
}

function gridKeys(event, preview, columns) {
  if (event.key === "Enter") {
    event.preventDefault();
    preview.inspect = { ...preview.at };
    renderMain();
    focusLater(`cell:${preview.at.row}:${preview.at.column}`);
    return;
  }
  if (event.key === "Escape") {
    preview.inspect = null;
    renderMain();
    focusLater(`cell:${preview.at.row}:${preview.at.column}`);
    return;
  }
  const next = model.moveCell(preview.at, event.key, preview.rows.length, columns.length);
  if (next === preview.at) {
    return;
  }
  event.preventDefault();
  preview.at = next;
  renderMain();
  focusLater(`cell:${next.row}:${next.column}`);
}

function jsonTree(value, name) {
  const label = name === undefined ? [] : [el("span", { class: "k" }, String(name)), ": "];
  if (value !== null && typeof value === "object") {
    const entries = Array.isArray(value) ? value.map((each, index) => [index, each]) : Object.entries(value);
    return el("details", { open: true }, el("summary", {}, label, Array.isArray(value) ? `[ ${entries.length} ]` : `{ ${entries.length} }`), entries.map(([key, each]) => jsonTree(each, key)));
  }
  return el("div", { class: "kv" }, label, JSON.stringify(value));
}

function whole(cell, standIn) {
  const view = model.cellView(cell);
  if (view.kind === "null") {
    return el("p", { class: "nullv" }, "∅ null");
  }
  if (view.kind !== "text" && view.kind !== "json") {
    return el("p", {}, view.text);
  }
  if (view.kind === "json") {
    return jsonTree(view.json);
  }
  return [el("pre", { class: standIn ? "stand" : "" }, cell.value), el("div", { class: "hint" }, `${cell.value.length} characters`)];
}

function inspector(preview, columns) {
  const { row, column } = preview.inspect;
  const shown = columns[column];
  const record = preview.rows[row];
  if (shown === undefined || record === undefined) {
    return el("aside", { class: "inspector" }, el("p", { class: "hint" }, "Click a cell to see its whole value."));
  }
  const cell = record.omitted ? undefined : record.cells[shown.index];
  return el(
    "aside",
    { class: "inspector", "aria-label": "Whole value" },
    el("h5", {}, shown.column.name, el("span", { class: "hint" }, ` · row ${record.row}`)),
    el("div", { class: "hint" }, preview.rules === "none" ? "no rules applied" : shown.column.rule),
    cell?.before === undefined
      ? null
      : model.cellView(cell.before).kind === "json"
        ? [el("div", { class: "hint" }, "Before"), el("div", { class: cell.before.stand_in ? "stand" : "" }, jsonTree(model.cellView(cell.before).json)), el("div", { class: "hint" }, "After")]
        : el("div", { class: "ba" }, el("span", {}, "before"), el("span", { class: cell.before.stand_in ? "stand" : "" }, model.cellView(cell.before).text), el("span", {}, "after"), el("span", {}, model.cellView(cell).text)),
    cell === undefined ? el("p", {}, "This row was too large to send.") : whole(cell, cell.stand_in),
    cell?.stand_in ? el("p", { class: "hint" }, el("i", {}, "Italic"), ": a made-up stand-in in the real value's shape.") : null,
    button("Close", () => { preview.inspect = null; renderMain(); }, { class: "btn small" }),
  );
}

function previewPath(preview, offset) {
  const params = new URLSearchParams({ values: preview.values, rules: preview.rules, offset: String(offset) });
  if (preview.sample !== null) {
    params.set("sample", preview.sample);
  }
  return `preview/${encodeURIComponent(preview.table)}?${params}`;
}

async function fetchPreview(preview, offset) {
  try {
    return await get(previewPath(preview, offset));
  } catch (error) {
    if (error instanceof ApiError && error.status === 404 && preview.sample !== null) {
      // The session keeps only the samples used most recently: take a new one.
      preview.sample = null;
      return get(previewPath(preview, 0));
    }
    throw error;
  }
}

function took(preview, answer, append) {
  preview.sample = answer.sample;
  preview.sampled = answer.sampled;
  preview.columns = answer.columns;
  preview.disposition = answer.disposition;
  preview.realAllowed = answer.real_preview;
  preview.next = answer.next;
  preview.rows = append ? [...preview.rows, ...answer.rows] : answer.rows;
}

async function startPreview(table) {
  state.preview = { table, values: "synthetic", rules: "spec", sample: null, sampled: 0, columns: [], rows: [], next: null, only: false, at: { row: 0, column: 0 }, inspect: null, loading: true, realAllowed: false, disposition: null, wide: false };
  renderMain();
  await reloadPreview({});
}

async function reloadPreview(change) {
  const preview = state.preview;
  const want = Math.max(5, preview.rows.length);
  Object.assign(preview, change, { loading: true });
  renderMain();
  try {
    let answer = await fetchPreview(preview, 0);
    took(preview, answer, false);
    while (preview.rows.length < want && preview.next !== null) {
      answer = await fetchPreview(preview, preview.next);
      took(preview, answer, true);
    }
    preview.at = { row: Math.min(preview.at.row, Math.max(0, preview.rows.length - 1)), column: 0 };
  } catch (error) {
    failed(error, "Couldn't preview the rows");
    if (preview.values === "real") {
      preview.values = "synthetic";
      preview.rows = [];
    }
  }
  preview.loading = false;
  renderMain();
}

async function morePreview() {
  const preview = state.preview;
  preview.loading = true;
  renderMain();
  try {
    took(preview, await fetchPreview(preview, preview.next), true);
  } catch (error) {
    failed(error, "Couldn't read more rows");
  }
  preview.loading = false;
  renderMain();
  focusLater("pv-more");
}

function pickValues(values) {
  const preview = state.preview;
  if (values === preview.values) {
    return;
  }
  if (values === "synthetic") {
    // Real rows are dropped as soon as the person leaves them.
    preview.rows = [];
    reloadPreview({ values }).catch(shown("Couldn't preview the rows"));
    return;
  }
  if (state.consented) {
    reloadPreview({ values }).catch(shown("Couldn't preview the rows"));
    return;
  }
  consent(preview.table, () => {
    state.consented = true;
    reloadPreview({ values: "real" }).catch(shown("Couldn't preview the rows"));
  });
}

/** The dialog a person answers before the first real values of a page's life. */
function consent(table, agreed) {
  const modal = $("modal");
  const before = document.activeElement;
  const close = () => {
    modal.hidden = true;
    fill(modal);
    before?.focus();
  };
  const keep = button("Keep synthetic", close);
  const show = button("I understand, show real data", () => {
    close();
    agreed();
  }, { class: "btn danger" });
  fill(modal,
    el(
      "div",
      {
        class: "modal",
        role: "dialog",
        "aria-modal": "true",
        "aria-labelledby": "consent-title",
        onkeydown: (event) => {
          if (event.key === "Escape") {
            close();
          } else if (event.key === "Tab") {
            // Keep focus inside the dialog while it is open.
            event.preventDefault();
            (document.activeElement === keep ? show : keep).focus();
          }
        },
      },
      el("h3", { id: "consent-title" }, "Show real data?"),
      el("p", {}, "Real values from ", el("b", {}, table), " will appear in this browser. By continuing you affirm that:"),
      el(
        "ul",
        {},
        el("li", {}, "this browser and the machine it runs on count as inside the privacy boundary for this data;"),
        el("li", {}, "you are responsible for keeping it from leaking: screen sharing, screenshots, browser caches and extensions, an unlocked or shared machine."),
      ),
      el("p", { class: "hint" }, "The session tells the browser not to store these rows, this page keeps them only in memory and drops them when you switch back to Synthetic, and the survey's log records that you viewed them: the table, the rules and the row count, never the values. You are asked once each time this page loads."),
      el("div", { class: "actions", style: "justify-content:flex-end" }, keep, show),
    ),
  );
  modal.hidden = false;
  keep.focus();
}

// The Sources tab

function sourcesTab() {
  const sources = model.sourcesOf(state.survey);
  const unset = sources.filter((source) => source.unset.length > 0);
  if (state.survey.restart_help && state.restartHelp === null) {
    state.restartHelp = "";
    getText("restart-help")
      .then((text) => {
        state.restartHelp = text;
        renderMain();
      })
      .catch(() => (state.restartHelp = ""));
  }
  return [
    el(
      "div",
      { class: "single" },
      el(
        "div",
        { class: "twocol" },
        el(
          "div",
          {},
          sources.length === 0
            ? el("p", { class: "hint" }, "This session was started without a spec, so it has no sources to read. Start it with --spec to run inquiries and previews.")
            : el(
                "table",
                { class: "grid" },
                el("tr", {}, el("th", { scope: "col" }, "Source"), el("th", { scope: "col" }, "Connection variables")),
                sources.map((source) =>
                  el(
                    "tr",
                    { class: source.unset.length > 0 ? "st-unresolved" : "st-adopted" },
                    el("td", {}, el("b", {}, source.name)),
                    el(
                      "td",
                      {},
                      source.variables.map((variable) =>
                        el("div", {}, el("code", {}, variable.name), " ", variable.set ? el("span", { class: "pill accepted" }, "✓ set") : el("span", { class: "pill danger" }, "⨯ not set on the server")),
                      ),
                    ),
                  ),
                ),
              ),
          unset.length > 0 ? restartCard(unset) : null,
          el("p", { class: "hint" }, "The page shows each variable's name, never its value. The session reads them when it opens a connection, from the environment it was started in."),
        ),
        el("div", {}, sourcesNote()),
      ),
    ),
  ];
}

function sourcesNote() {
  return el(
    "section",
    { class: "card" },
    el("h3", {}, "Sources"),
    el("p", { class: "hint" }, "A source's engine, catalog and connection come from the spec the session was started with. Change them in the spec and restart the session; the survey and every decision survive a restart."),
  );
}

function restartCard(unset) {
  const help = state.restartHelp;
  return el(
    "section",
    { class: "card alert", style: "margin-top:14px" },
    el("h3", {}, `${unset.map((source) => source.name).join(", ")} ${unset.length === 1 ? "needs" : "need"} a restart`),
    help
      ? el("div", { class: "markdown" }, markdown(help))
      : [
          el("p", {}, "Set the variable and restart the server:"),
          el(
            "ol",
            { class: "steps" },
            el("li", {}, "Put the connection URL in the server's environment as ", unset.flatMap((source) => source.unset).map((name, index) => [index > 0 ? ", " : "", el("code", {}, name)]), "."),
            el("li", {}, "Restart the session. The survey, its decisions and its tokens survive it; this page reconnects by itself, though browsers sign in again."),
          ),
        ],
  );
}

function markdown(text) {
  const line = (words) => model.inlines(words).map((piece) => (piece.code ? el("code", {}, piece.text) : piece.text));
  return model.markdownBlocks(text).map((block) => {
    switch (block.type) {
      case "h":
        return el(`h${Math.min(6, block.level + 3)}`, {}, line(block.text));
      case "ul":
      case "ol":
        return el(block.type, { class: "steps" }, block.items.map((item) => el("li", {}, line(item))));
      case "code":
        return el("pre", {}, block.text);
      default:
        return el("p", {}, line(block.text));
    }
  });
}

// The Sizes tab

function sizesTab() {
  const sizes = model.sizesOf(state.tree.others.size ?? []);
  const form = state.sizeForm;
  return [
    el(
      "div",
      { class: "single" },
      el(
        "div",
        { class: "twocol" },
        el(
          "div",
          {},
          coreCard(sizes),
          sizes.length === 0
            ? el("p", { class: "hint" }, "The survey has no sizes yet.")
            : el(
                "table",
                { class: "grid" },
                el("tr", {}, ["Size", "Extends", "Window", "Seeds", "Status", ""].map((title) => el("th", { scope: "col" }, title))),
                sizes.map((size) => sizeRow(size)),
              ),
          decides("size/") ? el("div", { class: "addbar" }, el("span"), button("+ Add size", () => { state.sizeForm = { mode: "new", name: "", extends: "", seeds: [["", ""]], window: "" }; renderMain(); })) : null,
          form === null ? null : sizeEditor(form, sizes),
        ),
        assistantCard(null, null, [
          button("Estimate this size", () => estimateSize(form, sizes).catch(shown("Couldn't estimate the size")), { class: "btn aibtn", disabled: form === null }),
          button("Find large tables with no seed", () => largeUnseeded(form, sizes).catch(shown("Couldn't look for unseeded tables")), { class: "btn aibtn" }),
        ], form === null ? el("p", { class: "hint" }, "Pick a size to estimate it.") : null),
      ),
    ),
  ];
}

async function loadCore() {
  if (state.coreLoading) {
    return;
  }
  state.coreLoading = true;
  const seq = state.seq;
  try {
    state.core = await get("core");
    state.coreSeq = seq;
    renderMain();
  } finally {
    state.coreLoading = false;
  }
}

function coreCard(sizes) {
  if (state.coreSeq !== state.seq) {
    loadCore().catch(shown("Couldn't read the core tables"));
  }
  const tables = model.coreTables(state.core);
  return el(
    "section",
    { class: "card", "aria-label": "Core tables" },
    el("h3", {}, "Core tables"),
    tables.length === 0
      ? el("p", { class: "hint" }, state.core === null ? "Reading the core tables..." : "The survey found no core table: no table has rows that descend from it. Add a size by hand below.")
      : [
          el("p", { class: "hint" }, "A core table is one most other tables descend from. A smaller size seeds it, or its busiest child, by a time window and follows its edges down; lookups many tables refer to are copied whole. The survey wrote only the size all and proposes the rest: accept one, change its window, or pick another core table."),
          tables.map((entry) => coreEntry(entry, sizes)),
        ],
  );
}

function coreEntry(entry, sizes) {
  return el(
    "div",
    { class: "core" },
    el("p", {}, el("b", {}, entry.table), " ", model.describeCore(entry)),
    entry.ways.map((way) =>
      el(
        "div",
        { class: "way" },
        el("h4", {}, model.describeWay(way)),
        way.follow.length > 0 ? el("p", { class: "hint mono" }, `follow down: ${way.follow.join(", ")}`) : null,
        way.windows.length === 0
          ? el("p", { class: "hint" }, "Profiling counted no window for this way.")
          : el("table", { class: "grid" }, el("tr", {}, ["Size", "Estimate", ""].map((title) => el("th", { scope: "col" }, title))), way.windows.map((window) => coreWindow(window, sizes))),
      ),
    ),
  );
}

function coreWindow(window, sizes) {
  const size = sizes.find((each) => each.name === window.name) ?? null;
  const daysKey = window.name;
  const add = async (name, choice) => {
    await write("sizes", { name, seeds: choice.seeds, ...(choice.extends ? { extends: choice.extends } : {}), ...(choice.follow ? { follow: choice.follow } : {}) }, `size/${name}`, `Added the size ${name}`);
  };
  const otherWindow = async () => {
    const days = Number(state.coreDays.get(daysKey) ?? "");
    if (!Number.isInteger(days) || days < 1) {
      notify("The window is a whole number of days.", "warn");
      return;
    }
    const moved = model.rewindow(window, days);
    await add(moved.name, moved.choice);
  };
  const actions = [];
  if (size?.proposal && decides(size.key)) {
    actions.push(button("Accept", () => decide(size.proposal, "accept", size.key, "").catch(shown("Couldn't accept")), { class: "btn small primary" }));
  } else if (size === null && decides("size/")) {
    actions.push(button("Add", () => add(window.name, window.choice).catch(shown("Couldn't add the size")), { class: "btn small" }));
  }
  const other = decides("size/")
    ? el(
        "div",
        { style: "display:flex;gap:4px;align-items:center;margin-top:4px;white-space:nowrap" },
        el("input", { type: "number", min: 1, style: "width:56px", "aria-label": "Another window, in days", value: state.coreDays.get(daysKey) ?? "", oninput: (event) => state.coreDays.set(daysKey, event.target.value) }),
        button("days instead", () => otherWindow().catch(shown("Couldn't add the size")), { class: "btn small" }),
      )
    : null;
  const status = size === null ? null : model.statusOf({ reasons: [], summary: size.summary, parent: null, level: "size", covered: null });
  return el("tr", {}, el("td", {}, el("b", {}, window.name), " ", status ? pill(status) : null), el("td", {}, window.described), el("td", {}, actions, other));
}

function sizeRow(size) {
  const choice = size.choice ?? size.proposal?.choice ?? { seeds: {} };
  const status = model.statusOf({ reasons: [], summary: size.summary, parent: null, level: "size", covered: null });
  const window = model.windowOf(choice.seeds);
  const selected = state.sizeForm?.name === size.name && state.sizeForm.mode === "edit";
  return el(
    "tr",
    { class: `${status ? `st-${status}` : ""}${selected ? " sel" : ""}` },
    el("td", {}, el("b", {}, size.name), " ", status ? pill(status) : null),
    el("td", {}, choice.extends ?? "none"),
    el("td", {}, window === null ? "mixed" : `${window} days`),
    el("td", {}, `${Object.keys(choice.seeds ?? {}).length} tables`),
    el("td", {}, size.proposal ? `proposed: ${model.describeChoice(size.proposal.choice)}` : ""),
    el(
      "td",
      {},
      size.proposal && decides(size.key)
        ? [iconButton("✓", "Accept", () => decide(size.proposal, "accept", size.key, ""), "ok"), iconButton("✕", "Reject", () => rejectWithPrompt(size.proposal, size.key), "no")]
        : null,
      iconButton("✎", "Edit", () => editSize(size, "edit")),
      decides(size.key) ? iconButton("⧉", "Duplicate as a new size", () => editSize(size, "new")) : null,
      decides(size.key)
        ? el("button", { type: "button", class: "ib no", tip: size.extendedBy.length > 0 ? `Can't remove: ${size.extendedBy.join(", ")} extends it` : "Remove size", disabled: size.extendedBy.length > 0, onclick: () => removeSize(size) }, "✕")
        : null,
    ),
  );
}

function rejectWithPrompt(decision, key) {
  const reason = window.prompt("Why reject it? The proposer reads your reason.");
  if (reason) {
    decide(decision, "reject", key, reason).catch(shown("Couldn't reject"));
  }
}

function editSize(size, mode) {
  const choice = size.choice ?? size.proposal?.choice ?? { seeds: {} };
  state.sizeForm = {
    mode,
    name: mode === "new" ? `${size.name}-copy` : size.name,
    extends: choice.extends ?? "",
    seeds: Object.entries(choice.seeds ?? {}).map(([table, condition]) => [table, condition]),
    window: String(model.windowOf(choice.seeds) ?? ""),
    follow: [...(choice.follow ?? [])],
  };
  renderMain();
}

async function removeSize(size) {
  const reason = window.prompt(`Remove the size ${size.name}? Say why (optional).`);
  if (reason === null) {
    return;
  }
  await write("sizes/remove", { name: size.name, ...(reason.trim() ? { reasoning: reason.trim() } : {}) }, size.key, `Removed the size ${size.name}`);
}

function sizeEditor(form, sizes) {
  const seeds = () => Object.fromEntries(form.seeds.filter(([table]) => table.trim() !== "").map(([table, condition]) => [table.trim(), condition.trim()]));
  const save = async () => {
    const name = form.name.trim();
    if (name === "") {
      notify("Name the size first.", "warn");
      return;
    }
    const follow = (form.follow ?? []).length > 0 ? { follow: form.follow } : {};
    const choice = { channel: "sizes", seeds: seeds(), ...(form.extends ? { extends: form.extends } : {}), ...follow };
    const answer =
      form.mode === "new"
        ? await write("sizes", { name, seeds: choice.seeds, ...(form.extends ? { extends: form.extends } : {}), ...follow }, `size/${name}`, `Added the size ${name}`)
        : await write("changes", { subject: `size/${name}`, choice }, `size/${name}`, `Changed the size ${name}`);
    if (answer !== null) {
      state.sizeForm = null;
      renderMain();
    }
  };
  return el(
    "section",
    { class: "card", "aria-label": "Size" },
    el("h4", { style: "margin-top:0" }, form.mode === "new" ? "New size" : `${form.name} · seeds`),
    form.mode === "new" ? el("div", { class: "field" }, el("label", { for: "size-name" }, "Name"), el("input", { id: "size-name", type: "text", focus: "size-name", value: form.name, oninput: (event) => (form.name = event.target.value) })) : null,
    el(
      "div",
      { class: "field" },
      el("label", { for: "size-extends" }, "Extends"),
      el("select", { id: "size-extends", onchange: (event) => (form.extends = event.target.value) }, el("option", { value: "" }, "nothing"), sizes.filter((size) => size.name !== form.name).map((size) => el("option", { value: size.name, selected: form.extends === size.name }, size.name))),
    ),
    el(
      "div",
      { class: "field" },
      el("label", { for: "size-window" }, "Window"),
      el(
        "span",
        {},
        el("input", { id: "size-window", type: "number", min: 1, style: "width:80px", focus: "size-window", value: form.window, oninput: (event) => (form.window = event.target.value) }),
        " days back from :as_of, for every seed below ",
        button("Apply", () => {
          const days = Number(form.window);
          if (!Number.isInteger(days) || days < 1) {
            notify("The window is a whole number of days.", "warn");
            return;
          }
          form.seeds = Object.entries(model.withWindow(Object.fromEntries(form.seeds), days));
          renderMain();
        }, { class: "btn small" }),
      ),
    ),
    el(
      "table",
      { class: "samples" },
      el("tr", {}, el("th", {}, "Seed table"), el("th", {}, "Condition"), el("th", {}, "")),
      form.seeds.map((seed, index) =>
        el(
          "tr",
          {},
          el("td", {}, el("input", { type: "text", "aria-label": "Seed table", focus: `seed-t:${index}`, value: seed[0], oninput: (event) => (seed[0] = event.target.value) })),
          el("td", {}, el("input", { type: "text", class: "mono", style: "width:100%", "aria-label": "Condition", focus: `seed-c:${index}`, value: seed[1], oninput: (event) => (seed[1] = event.target.value) })),
          el("td", {}, iconButton("✕", "Remove this seed", () => { form.seeds.splice(index, 1); renderMain(); }, "no")),
        ),
      ),
    ),
    (form.follow ?? []).length > 0
      ? el("p", { class: "hint mono" }, `follow down: ${form.follow.join(", ")}`)
      : null,
    el(
      "div",
      { class: "actions" },
      button("+ Add a seed", () => { form.seeds.push(["", ""]); renderMain(); focusLater(`seed-t:${form.seeds.length - 1}`); }),
      button(form.mode === "new" ? "Add size" : "Save size", save, { class: "btn primary" }),
      button("Cancel", () => { state.sizeForm = null; renderMain(); }),
    ),
  );
}

/** The seeds a size being edited copies: its own, over those of the sizes it extends. */
function formSeeds(form, sizes) {
  const own = Object.fromEntries((form?.seeds ?? []).filter(([table]) => table.trim() !== "").map(([table, condition]) => [table.trim(), condition]));
  return model.seedsWithBase(own, form?.extends, sizes);
}

async function estimateSize(form, sizes) {
  if (form === null) {
    return;
  }
  const key = `tab:${state.view.tab}`;
  const entry = addAnswer(key, `Estimate ${form.name || "this size"}`);
  const seeds = Object.entries(formSeeds(form, sizes));
  const lines = [];
  let total = 0;
  let counted = 0;
  let left = seeds.length;
  if (left === 0) {
    finishAnswer(entry, "done", ["The size has no seeds: every kept table is copied whole."]);
    return;
  }
  const settle = () => {
    left -= 1;
    if (left === 0) {
      finishAnswer(entry, "done", [...lines, counted > 0 ? `Seed rows in all: ${total}. Rows the seeds reach through relations come on top.` : null].filter(Boolean));
    }
  };
  const one = async (table, condition) => {
    if (/[*?]/.test(table) || !state.tree.nodes.has(table)) {
      lines.push(/[*?]/.test(table) ? `${table}: a pattern over many tables, not one, so its rows aren't counted here.` : `${table}: not a table the survey knows by name, so it isn't counted.`);
      settle();
      return;
    }
    const asked = { label: entry.label };
    await inquire(table, { inquiry: "count", ...(condition ? { condition } : {}) }, asked, async (inquiry, facts) => {
      const count = facts.find((fact) => fact.fact.fact === "count");
      if (count) {
        total += count.fact.rows;
        counted += 1;
        lines.push(`${table}: ${model.describeFact(count.fact)}`);
      }
      settle();
    }, () => {
      lines.push(`${table}: ${asked.lines[0] ?? "the count failed"}`);
      settle();
    });
  };
  await Promise.all(seeds.map(([table, condition]) => one(table.trim(), (condition ?? "").trim())));
}

async function largeUnseeded(form, sizes) {
  const key = `tab:${state.view.tab}`;
  const entry = addAnswer(key, "Find large tables with no seed");
  const kept = [...state.tree.nodes.values()].filter((node) => node.level === "table" && model.dispositionOf(node) === "keep");
  const tables = [];
  const queue = kept.slice(0, 300);
  const workers = Array.from({ length: 6 }, async () => {
    while (queue.length > 0) {
      const node = queue.shift();
      try {
        const detail = await detailOf(node.key);
        const volume = detail.facts.filter((fact) => fact.fact.fact === "volume" && !fact.contradicted).at(-1);
        tables.push({ key: node.key, rows: volume?.fact.rows ?? null, bytes: volume?.fact.bytes ?? null });
      } catch {
        // A table that can't be read is left out of the answer.
      }
    }
  });
  await Promise.all(workers);
  const found = model.unseeded(tables, formSeeds(form, sizes)).slice(0, 15);
  finishAnswer(entry, "done", [
    found.length === 0 ? "Every kept table with a known volume has a seed." : `${found.length} kept table${found.length === 1 ? "" : "s"} with no seed, copied whole, largest first:`,
    ...found.map((table) => `${table.key}: ${table.rows} rows${table.bytes ? `, ${table.bytes} bytes` : ""}`),
    kept.length > 300 ? `Only the first 300 of ${kept.length} kept tables were read.` : null,
  ].filter(Boolean));
}

// The Table patterns tab

function patternsTab() {
  const patterns = model.patternsOf(state.tree.others.pattern ?? []);
  for (const pattern of patterns) {
    matchesOf(pattern.glob);
  }
  const form = state.patternForm;
  const filter = state.drafts.get("pattern-filter") ?? "";
  const shown = patterns.filter((pattern) => model.nameMatches(filter, pattern.glob));
  return [
    el(
      "div",
      { class: "single" },
      el(
        "div",
        { class: "twocol" },
        el(
          "div",
          {},
          el("div", { class: "addbar" }, el("input", { type: "search", class: "search", focus: "pattern-filter", "aria-label": "Filter patterns", placeholder: "Filter patterns, e.g. *copy*", value: filter, oninput: (event) => { state.drafts.set("pattern-filter", event.target.value); renderMain(); } })),
          shown.length === 0
            ? el("p", { class: "hint" }, "No table patterns.")
            : el(
                "table",
                { class: "grid" },
                el("tr", {}, ["Pattern", "Disposition", "Matches", "Newest write", ""].map((title) => el("th", { scope: "col" }, title))),
                shown.map((pattern) => patternRow(pattern)),
              ),
          decides("pattern/") ? patternEditor(form) : null,
        ),
        assistantCard(null, null, [button("Suggest patterns for dead tables", () => suggestDead(), { class: "btn aibtn" })], deadPanel()),
      ),
    ),
  ];
}

function matchesOf(glob) {
  if (state.patternMatches.has(glob)) {
    return state.patternMatches.get(glob);
  }
  state.patternMatches.set(glob, null);
  get(`patterns/preview?glob=${encodeURIComponent(glob)}`)
    .then((found) => {
      state.patternMatches.set(glob, found);
      renderMain();
    })
    .catch(() => state.patternMatches.set(glob, { tables: [], kept_by_name: [] }));
  return null;
}

function newest(tables) {
  return tables.map((table) => table.written).filter(Boolean).sort().at(-1) ?? null;
}

function patternRow(pattern) {
  const status = model.statusOf({ reasons: [], summary: pattern.summary, parent: null, level: "pattern", covered: null });
  const found = state.patternMatches.get(pattern.glob);
  const disposition = pattern.decision?.choice.disposition ?? pattern.proposal?.choice.disposition ?? "";
  return el(
    "tr",
    { class: status ? `st-${status}` : "" },
    el("td", {}, el("code", {}, pattern.glob)),
    el("td", {}, disposition.replaceAll("_", " "), " ", pattern.proposal ? pill("proposed") : status ? pill(status) : null),
    el("td", {}, found === null || found === undefined ? "…" : `${found.tables.length} table${found.tables.length === 1 ? "" : "s"}`),
    el("td", {}, found ? (newest(found.tables)?.slice(0, 10) ?? "unknown") : "…"),
    el(
      "td",
      {},
      pattern.proposal && decides(pattern.key)
        ? [iconButton("✓", "Accept", () => decide(pattern.proposal, "accept", pattern.key, ""), "ok"), iconButton("✕", "Reject", () => rejectWithPrompt(pattern.proposal, pattern.key), "no")]
        : null,
      pattern.decision && decides(pattern.key)
        ? iconButton("✕", "Remove", async () => {
            const reason = window.prompt(`Remove ${pattern.glob}? The tables it matches then need a disposition of their own. Say why (optional).`);
            if (reason !== null) {
              await write("patterns/remove", { glob: pattern.glob, ...(reason.trim() ? { reasoning: reason.trim() } : {}) }, pattern.key, `Removed the pattern ${pattern.glob}`);
              state.patternMatches.clear();
            }
          }, "no")
        : null,
    ),
  );
}

let previewTimer = null;

function patternEditor(form) {
  const found = form.found;
  const update = (event) => {
    form.glob = event.target.value;
    form.refused = null;
    clearTimeout(previewTimer);
    previewTimer = setTimeout(async () => {
      if (form.glob.trim() === "") {
        form.found = null;
      } else {
        try {
          form.found = await get(`patterns/preview?glob=${encodeURIComponent(form.glob.trim())}`);
        } catch (error) {
          form.found = { error: error.message };
        }
      }
      renderMain();
    }, 250);
  };
  return [
    el("h4", {}, "New pattern"),
    el(
      "section",
      { class: "card" },
      el("div", { class: "field" }, el("label", { for: "glob" }, "Glob"), el("input", { id: "glob", type: "text", focus: "glob", value: form.glob, placeholder: "e.g. *_old", oninput: update })),
      el(
        "div",
        { class: "field" },
        el("label", { for: "glob-disposition" }, "Disposition"),
        el("select", { id: "glob-disposition", onchange: (event) => (form.disposition = event.target.value) }, [["exclude", "exclude"], ["structure_only", "structure only"]].map(([value, label]) => el("option", { value, selected: form.disposition === value }, label))),
      ),
      el(
        "div",
        { class: "field", "aria-live": "polite" },
        el("span", { class: "label" }, "Would match"),
        found === null
          ? el("span", { class: "hint" }, "Type a glob to see the tables it matches.")
          : found.error
            ? el("span", { class: "pill danger" }, found.error)
            : el(
                "div",
                {},
                `${found.tables.length} table${found.tables.length === 1 ? "" : "s"}`,
                found.kept_by_name.length > 0 ? [" ", el("span", { class: "pill danger", title: found.kept_by_name.join(", ") }, `⨯ ${found.kept_by_name.length} kept by name`)] : null,
                el(
                  "ul",
                  { class: "matches" },
                  found.tables.slice(0, 12).map((table) =>
                    el("li", {}, el("code", {}, table.table), el("span", { class: "hint" }, table.written ? ` newest write ${table.written.slice(0, 10)}` : " no time column")),
                  ),
                ),
                found.tables.length > 12 ? el("span", { class: "hint" }, `and ${found.tables.length - 12} more`) : null,
              ),
      ),
      el("div", { class: "field" }, el("label", { for: "glob-why" }, "Reason"), el("input", { id: "glob-why", type: "text", value: form.reason, placeholder: "Optional", oninput: (event) => (form.reason = event.target.value) })),
      el(
        "div",
        { class: "actions" },
        button("Add pattern", async () => {
          const glob = form.glob.trim();
          if (glob === "") {
            notify("Type the glob first.", "warn");
            return;
          }
          const answer = await write("patterns", { glob, disposition: form.disposition, ...(form.reason.trim() ? { reasoning: form.reason.trim() } : {}) }, `pattern/${glob}`, `Added the pattern ${glob}`, (message) => {
            form.refused = message;
            renderMain();
          });
          if (answer !== null) {
            state.patternForm = { glob: "", disposition: "exclude", reason: "", found: null, refused: null };
            state.patternMatches.clear();
            renderMain();
          }
        }, { class: "btn primary" }),
        el("span", { class: "hint" }, "The session matches as a build does: part by part from the right, with the spec's case setting. It refuses a pattern over a table a person decided to keep with rows, naming it."),
      ),
      form.refused ? el("p", { class: "pill danger", role: "alert" }, form.refused) : null,
    ),
  ];
}

function deadPanel() {
  return el(
    "div",
    { class: "field" },
    el("label", { for: "dead-days" }, "No write in"),
    el("span", {}, el("input", { id: "dead-days", type: "number", min: 1, style: "width:80px", value: String(state.deadDays), oninput: (event) => (state.deadDays = Number(event.target.value) || 365) }), " days"),
  );
}

async function suggestDead() {
  const key = `tab:${state.view.tab}`;
  const entry = addAnswer(key, "Suggest patterns for dead tables");
  try {
    const all = await get("patterns/preview?glob=*");
    const used = new Set();
    for (const base of state.features.code?.code ?? []) {
      for (const use of base.uses) {
        const node = state.tree.nodes.get(use.subject);
        let table = node ?? null;
        while (table !== null && table.level !== "table") {
          table = table.parent;
        }
        if (table !== null) {
          used.add(table.key);
        }
      }
    }
    const cutoff = new Date(Date.now() - state.deadDays * 86400000);
    const groups = model.deadPatterns(all.tables, used, cutoff);
    const lines = [
      state.features.code === null ? "The session has no code bases, so code uses weren't checked." : null,
      groups.length === 0 ? `No group of two or more tables has gone ${state.deadDays} days without a write.` : `${groups.length} pattern${groups.length === 1 ? "" : "s"} would exclude tables with no write in ${state.deadDays} days and no code use:`,
      ...groups.map((group) => `${group.glob}: ${group.tables.length} tables, newest write ${group.newest?.slice(0, 10) ?? "unknown"}`),
    ].filter(Boolean);
    finishAnswer(entry, "done", lines);
    if (groups.length > 0) {
      entry.lines.push(
        el(
          "div",
          { class: "actions" },
          button(`Propose ${groups.length === 1 ? "it" : `these ${groups.length}`}`, async () => {
            for (const group of groups) {
              await write(
                "decisions",
                { subject: `pattern/${group.glob}`, choice: { channel: "disposition", disposition: "exclude" }, reasoning: `${group.tables.length} tables matching ${group.glob} have had no write since ${cutoff.toISOString().slice(0, 10)}${state.features.code === null ? "" : ", and no code base uses them"}.` },
                `pattern/${group.glob}`,
                `Proposed ${group.glob}`,
              );
            }
          }, { class: "btn aibtn" }),
        ),
      );
    }
  } catch (error) {
    finishAnswer(entry, "failed", [error.message]);
  }
  renderMain();
}

// The Code tab

function codeTab() {
  const code = state.features.code;
  const owner = isOwner();
  if (code === null) {
    return [
      el(
        "div",
        { class: "single" },
        el("p", { class: "hint" }, "Code bases agents recorded, at the revision they read:"),
        el(
          "table",
          { class: "grid" },
          el("tr", {}, el("th", {}, "Code base"), el("th", {}, "Revision")),
          Object.entries(state.survey.code ?? {}).map(([name, revision]) => el("tr", {}, el("td", {}, el("b", {}, name)), el("td", {}, el("code", {}, revision)))),
        ),
      ),
    ];
  }
  const tableLink = (table) => button(table, () => go({ tab: "schema", subject: table, show: model.STATUSES.map((status) => status.id) }), { class: "link mono" });
  return [
    el(
      "div",
      { class: "single" },
      el(
        "table",
        { class: "grid" },
        el("tr", {}, ["Code base", "Revision", "Paths", "Uses found", "Scanned", ""].map((title) => el("th", { scope: "col" }, title))),
        code.code.map((base) => {
          const status = base.scanned === null ? "unresolved" : "accepted";
          const tables = new Set(base.uses.map((use) => use.subject.split(/[.:]/).slice(0, state.survey.table_parts).join(".")));
          return el(
            "tr",
            { class: `st-${status}` },
            el("td", {}, el("b", {}, base.name), el("div", { class: "hint" }, base.location ?? "recorded by an agent")),
            el("td", {}, el("code", {}, base.revision ?? "none"), base.pinned === "hash" ? el("div", { class: "hint" }, "not a git checkout: pinned by a hash of its files") : null),
            el("td", {}, (base.paths ?? []).map((path, index) => [index > 0 ? ", " : "", el("code", {}, path)])),
            el("td", {}, base.scanned === null ? "not scanned" : `${tables.size} tables · ${base.uses.length} uses`),
            el("td", {}, base.scanned ? model.shortTime(base.scanned) : "never"),
            el(
              "td",
              {},
              base.location ? iconButton("⟳", "Rescan at the ref's newest commit", () => write(`code/${encodeURIComponent(base.name)}/rescan`, { reasoning: "Rescanned from the web view" }, base.key, `Rescanned ${base.name}`).then(loadFeatures).then(render)) : null,
              owner ? iconButton("✕", "Remove code base", () => {
                const reason = window.prompt(`Remove ${base.name}? Its uses stop counting as facts. Say why.`);
                if (reason) {
                  write(`code/${encodeURIComponent(base.name)}/remove`, { reasoning: reason }, base.key, `Removed ${base.name}`).then(loadFeatures).then(render).catch(shown("Couldn't remove the code base"));
                }
              }, "no") : null,
            ),
          );
        }),
      ),
      el("h4", {}, "Coverage ", el("span", { class: "hint" }, "· a table opens it in Schema")),
      el(
        "section",
        { class: "card" },
        el("div", { class: "field" }, el("span", { class: "label" }, "Kept, unused"), el("span", {}, code.coverage.unread.length === 0 ? "none" : code.coverage.unread.map((table, index) => [index > 0 ? ", " : "", tableLink(table)]))),
        el(
          "div",
          { class: "field" },
          el("span", { class: "label" }, "Excluded, used"),
          el("span", {}, code.coverage.excluded_used.length === 0 ? "none" : code.coverage.excluded_used.map((each) => el("div", {}, pill("unresolved", `⨯`), " ", tableLink(each.table), ` is used by ${each.code.join(", ")}`))),
        ),
      ),
      owner ? codeForm() : null,
    ),
  ];
}

function codeForm() {
  const form = state.codeForm;
  const input = (name, label, hint, placeholder = "") =>
    el("div", { class: "field" }, el("label", { for: `code-${name}` }, label), el("span", {}, el("input", { id: `code-${name}`, type: "text", focus: `code-${name}`, value: form[name], placeholder, style: "width:100%", oninput: (event) => (form[name] = event.target.value) }), hint ? el("span", { class: "hint" }, hint) : null));
  return [
    el("h4", {}, "Add a code base"),
    el(
      "section",
      { class: "card" },
      input("name", "Name", null, "web-app"),
      input("location", "Location", "A git URL, or a directory on the session's server, not your laptop.", "https://git.example.com/shop/web-app.git"),
      input("ref", "Ref", "Branch, tag or commit; a scan pins its commit.", "main"),
      input("paths", "Paths", "Comma-separated; ! skips one.", "app/, lib/, !spec/"),
      input("credentials", "Credentials", "The name of a variable on the server holding a token, never the token.", "WEB_APP_GIT_TOKEN"),
      el(
        "div",
        { class: "actions" },
        button("Add and scan", async () => {
          const body = {
            name: form.name.trim(),
            location: form.location.trim(),
            ...(form.ref.trim() ? { ref: form.ref.trim() } : {}),
            ...(form.paths.trim() ? { paths: form.paths.split(",").map((path) => path.trim()).filter(Boolean) } : {}),
            ...(form.credentials.trim() ? { credentials: form.credentials.trim() } : {}),
            reasoning: `Added ${form.name.trim()} from the web view`,
          };
          const answer = await write("code", body, `code/${body.name}`, `Added ${body.name}`);
          if (answer !== null) {
            state.codeForm = { name: "", location: "", ref: "", paths: "", credentials: "" };
            await loadFeatures();
            render();
          }
        }, { class: "btn primary" }),
        el("span", { class: "hint" }, "Recorded in the survey, not the spec. A scan takes as long as a clone."),
      ),
    ),
  ];
}

// The Hooks tab

function hooksTab() {
  const hooks = state.features.hooks ?? [];
  const groups = new Map();
  for (const hook of hooks) {
    const name = `${hook.file} · ${hook.stage}`;
    groups.set(name, [...(groups.get(name) ?? []), hook]);
  }
  const subjectLink = (key) => button(key, () => go({ tab: "schema", subject: key, show: model.STATUSES.map((status) => status.id) }), { class: "link mono" });
  return [
    el(
      "div",
      { class: "single" },
      el(
        "div",
        { class: "twocol" },
        el(
          "div",
          {},
          el("p", { class: "hint", style: "margin-top:0" }, "Hooks are SQL a build runs as written; edit them in the spec. They are listed in the order they run. A statement that only sets a column to one value can be a rule instead."),
          hooks.length === 0 ? el("p", { class: "hint" }, "The spec has no hooks.") : null,
          [...groups].map(([name, members]) => [
            el("div", { class: "stage" }, name),
            members.map((hook) => {
              const check = {
                matches: el("span", { class: "pill accepted", title: "The SQL writes exactly the declared columns" }, "✓ matches"),
                writes_undeclared: el("span", { class: "pill danger", title: (hook.undeclared ?? []).join(", ") }, `⨯ writes undeclared columns: ${(hook.undeclared ?? []).join(", ")}`),
                unanalyzed: el("span", { class: "pill st-question" }, "? couldn't analyze"),
              }[hook.check];
              const lines = hook.sql.split("\n").length;
              const status = hook.check === "writes_undeclared" ? "unresolved" : hook.check === "unanalyzed" ? "question" : "adopted";
              return el(
                "div",
                { class: `hook st-${status}` },
                el(
                  "div",
                  { class: "hh" },
                  el("span", { class: "num", title: "The order it runs in" }, `${hook.number}.`),
                  el("span", {}, hook.name ?? "unnamed hook"),
                  el("span", { class: "spacer" }),
                  (hook.rewrites ?? []).length === 0 ? el("span", { class: "pill" }, "rewrites nothing") : [el("span", { class: "hint" }, "rewrites "), (hook.rewritten ?? hook.rewrites).map((key, index) => [index > 0 ? ", " : "", subjectLink(key)])],
                  check ?? null,
                  iconButton("✦", "Explain this hook", () => explainHook(hook), "ai"),
                ),
                hook.judge
                  ? el("div", { class: "hint" }, hook.judge.state === "read" ? `The judge model (${hook.judge.model}) suggests it rewrites: ${(hook.judge.columns ?? []).join(", ") || "nothing"}. A suggestion, not a fact.` : `The judge model is ${hook.judge.state === "reading" ? "reading it" : "unable to read it"}.`)
                  : null,
                (hook.proposals ?? []).map((proposal) => hookProposal(proposal, subjectLink)),
                lines > 3 ? el("details", {}, el("summary", {}, `SQL (${lines} lines)`), el("pre", {}, hook.sql)) : el("pre", {}, hook.sql),
              );
            }),
          ]),
        ),
        assistantCard(null, null, [], el("p", { class: "hint" }, "Each hook is checked when the session starts: a SQL parser lists the columns each one writes and compares them with its rewrites. ✦ explains a hook from its SQL, never from values.")),
      ),
    ),
  ];
}

/** A hook statement the session proposed as a rule, and what became of the proposal. */
function hookProposal(proposal, subjectLink) {
  const said = model.hookProposalState(proposal.state);
  const replace = async () => {
    const body = { subject: proposal.subject, choice: proposal.choice, evidence: [{ hook: proposal.statement }], reasoning: "The rule replaces a hook statement that does the same" };
    if ((await write("changes", body, proposal.subject, `Replaced the hook statement with a rule on ${proposal.subject}`)) !== null) {
      await loadFeatures();
      render();
    }
  };
  return el(
    "div",
    { class: "reason" },
    el("span", { class: `pill ${said.pill}`, title: said.title }, said.label),
    " ",
    el("code", {}, proposal.statement),
    " → ",
    subjectLink(proposal.subject),
    proposal.state === "kept" && decides(proposal.subject)
      ? [" ", proposal.refused ? el("span", { class: "hint" }, `Can't be replaced yet: ${proposal.refused}.`) : button("Replace with a rule", replace, { class: "btn small" })]
      : null,
  );
}

function explainHook(hook) {
  const key = `tab:${state.view.tab}`;
  const sql = hook.sql.length > 1500 ? `${hook.sql.slice(0, 1500)}…` : hook.sql;
  ask(null, key, `Explain the hook ${hook.name ? `"${hook.name}"` : `that runs ${hook.number} in its stage`}, which declares it rewrites ${(hook.rewrites ?? []).join(", ") || "nothing"}. Its SQL:\n${sql}`).catch(shown("The assistant couldn't answer"));
}

// The Changes drawer

function renderDrawer() {
  const changes = $("changes");
  const access = $("access");
  changes.hidden = state.drawer !== "changes";
  access.hidden = state.drawer !== "access";
  if (state.drawer === "changes") {
    keeping(changes, () => fill(changes, ...changesDrawer()));
  } else if (state.drawer === "access") {
    keeping(access, () => fill(access, ...accessDrawer()));
  }
}

function openDrawer(name) {
  state.drawer = state.drawer === name ? null : name;
  renderDrawer();
  if (state.drawer !== null) {
    focusLater(`close:${name}`);
  }
}

function drawerKeys(event) {
  if (event.key === "Escape" && state.drawer !== null) {
    const name = state.drawer;
    state.drawer = null;
    renderDrawer();
    $(`open-${name}`).focus();
  }
}

function changesDrawer() {
  return [
    el("div", { class: "addbar" }, el("h3", { id: "changes-title" }, state.everyone ? "Everyone's changes this session" : "Your changes this session"), el("button", { type: "button", class: "ib", tip: "Close", focus: "close:changes", onclick: () => openDrawer("changes") }, "✕")),
    el("p", { class: "hint", style: "margin-top:0" }, "Undo writes new events that put back what was there. Nothing is erased: the history keeps both. Undo goes from the newest back."),
    isOwner()
      ? el("label", { class: "hint" }, el("input", { type: "checkbox", checked: state.everyone, onchange: async (event) => { state.everyone = event.target.checked; await loadChanges(); renderDrawer(); } }), " Everyone's")
      : null,
    state.changes.length === 0 ? el("p", { class: "hint" }, "No changes yet.") : null,
    state.changes.map((change) => {
      const words = model.describeChange(change);
      return el(
        "div",
        { class: `change${change.undone_by ? " undone" : ""}` },
        el("span", { class: "what" }, words.text),
        change.can_undo
          ? button("↶ Undo", () => undoChange(change.id), { class: "btn small" })
          : change.undone_by
            ? el("span", { class: "hint" }, "undone")
            : el("button", { type: "button", class: "btn small", disabled: true, title: change.why_not ?? "" }, "↶ Undo"),
        el("span", { class: "when" }, `${model.shortTime(change.at)}${state.everyone ? ` · ${model.describeActor(change.actor)}` : ""}${words.note ? ` · ${words.note}` : ""}`),
        !change.can_undo && !change.undone_by && change.why_not ? el("span", { class: "why-not" }, change.why_not) : null,
      );
    }),
  ];
}

// The Access drawer: claims, budgets, roles, agents' grants, locks and policies

function accessDrawer() {
  const owner = isOwner();
  const access = state.access ?? { roles: [], agents: [], locks: [] };
  const budgets = state.budgets;
  const live = (each) => each.revoked === null || each.revoked === undefined;
  const reasonFor = (name) => state.drafts.get(`access:${name}`) ?? "";
  const reasonInput = (name) => el("input", { type: "text", "aria-label": "Reason", placeholder: "Reason (required)", focus: `access:${name}`, value: reasonFor(name), oninput: (event) => state.drafts.set(`access:${name}`, event.target.value) });
  const draft = (name, fallback = "") => state.drafts.get(`access:${name}`) ?? fallback;
  const draftInput = (name, label, placeholder = "") => el("input", { type: "text", "aria-label": label, placeholder, focus: `access:${name}`, value: draft(name), oninput: (event) => state.drafts.set(`access:${name}`, event.target.value) });
  const revoke = (grant) => {
    const reason = window.prompt("Why revoke this grant?");
    if (reason) {
      write(`grants/${grant.id}/revoke`, { reasoning: reason }, null, "Revoked the grant").then(loadAccess).then(render).catch(shown("Couldn't revoke the grant"));
    }
  };
  const list = (items, words) => (items.length === 0 ? el("p", { class: "hint" }, "None.") : el("ul", {}, items.map(words)));
  return [
    el("div", { class: "addbar" }, el("h3", { id: "access-title" }, "Access, claims and budgets"), el("button", { type: "button", class: "ib", tip: "Close", focus: "close:access", onclick: () => openDrawer("access") }, "✕")),
    el("p", {}, `You are ${model.describeActor(state.me.actor)}, ${state.me.role} in the whole survey.`, (state.me.granted?.roles ?? []).filter(live).map((grant) => ` Also ${grant.role}${grant.within.length ? ` within ${grant.within.join(", ")}` : ""}.`)),
    el("h4", {}, "Claims"),
    el("p", { class: "hint" }, "A claim says someone is working on a subject, so proposals may be coming. Claims are advisory and end 30 minutes after the claimant's last activity."),
    list(state.survey.claims ?? [], (claim) =>
      el(
        "li",
        {},
        el("code", {}, claim.subject),
        ` · ${model.describeActor(claim.actor)}${claim.note ? `: ${claim.note}` : ""} · ends in ${model.minutesLeft(claim.expires_at, new Date())} min `,
        owner || claim.actor.id === state.me.actor.id ? button("Release", () => post("claims/release", { subject: claim.subject }).then(() => get("claims")).then((found) => { state.survey.claims = found.claims; render(); }).catch((error) => failed(error, "Couldn't release")), { class: "btn small" }) : null,
      ),
    ),
    el("h4", {}, "Inquiry budgets"),
    budgets === null
      ? null
      : [
          el("p", { class: "hint" }, `Each person and agent spends a budget an hour. The default is ${model.describeBudget(budgets.default)}. An inquiry over budget is refused, not queued.`),
          el(
            "table",
            { class: "samples" },
            el("tr", {}, el("th", {}, "Actor"), el("th", {}, "Budget"), el("th", {}, "Used this hour")),
            budgets.actors.map((actor) =>
              el(
                "tr",
                {},
                el("td", {}, actor.actor),
                el("td", {}, `${model.describeBudget(actor.budget)}${actor.from === "default" ? " (default)" : ""}`),
                el("td", {}, `${actor.used.inquiries ?? 0} inquiries, ${actor.used.rows ?? 0} rows, ${actor.used.judge_calls ?? 0} judge calls`, actor.over ? [" ", el("span", { class: "pill danger" }, `⨯ ${actor.over.limit.replaceAll("_", " ")} used up`)] : null),
              ),
            ),
          ),
          owner
            ? el(
                "div",
                { class: "actions" },
                draftInput("budget-holder", "Whose budget", "holder, or empty for the default"),
                ["inquiries", "rows", "judge_calls"].map((name) => el("input", { type: "number", min: 0, style: "width:100px", "aria-label": name.replace("_", " "), placeholder: name.replace("_", " "), value: draft(`budget-${name}`), oninput: (event) => state.drafts.set(`access:budget-${name}`, event.target.value) })),
                reasonInput("budget"),
                button("Set budget", () => {
                  const budget = Object.fromEntries(["inquiries", "rows", "judge_calls"].filter((name) => draft(`budget-${name}`) !== "").map((name) => [name, Number(draft(`budget-${name}`))]));
                  const holder = draft("budget-holder").trim();
                  write("budgets", { ...(holder ? { holder } : {}), budget, reasoning: reasonFor("budget") }, null, "Set the budget").then(loadAccess).then(render).catch(shown("Couldn't set the budget"));
                }, { class: "btn primary" }),
              )
            : null,
        ],
    el("h4", {}, "Roles"),
    list(access.roles, (grant) =>
      el("li", { class: live(grant) ? "" : "hint" }, `${grant.holder}: ${grant.role}${grant.within.length ? ` within ${grant.within.join(", ")}` : " in the whole survey"} · by ${model.describeActor(grant.by)}`, live(grant) ? (owner ? [" ", button("Revoke", () => revoke(grant), { class: "btn small" })] : null) : " · revoked"),
    ),
    owner
      ? el(
          "div",
          { class: "actions" },
          draftInput("role-holder", "Person", "person, e.g. ben@example.com"),
          el("select", { "aria-label": "Role", onchange: (event) => state.drafts.set("access:role", event.target.value) }, ["contributor", "decider", "owner"].map((role) => el("option", { value: role, selected: draft("role", "decider") === role }, role))),
          draftInput("role-within", "Within", "within, e.g. crm.leads.* (empty: everywhere)"),
          reasonInput("role"),
          button("Grant", () => {
            const within = draft("role-within").split(",").map((each) => each.trim()).filter(Boolean);
            write("grants/roles", { holder: draft("role-holder").trim(), role: draft("role", "decider"), ...(within.length ? { within } : {}), reasoning: reasonFor("role") }, null, "Granted the role").then(loadAccess).then(render).catch(shown("Couldn't grant the role"));
          }, { class: "btn primary" }),
        )
      : null,
    el("h4", {}, "Agents' grants"),
    el("p", { class: "hint" }, "By default agents propose and people accept. A grant lets an agent accept named kinds of decision; what it accepts stays unreviewed until a person accepts it again."),
    list(access.agents, (grant) =>
      el("li", { class: live(grant) ? "" : "hint" }, `${grant.agent} may accept ${grant.accept.join(", ") || "nothing"}${grant.lock ? " and lock" : ""}${grant.within.length ? ` within ${grant.within.join(", ")}` : ""}`, live(grant) ? (owner ? [" ", button("Revoke", () => revoke(grant), { class: "btn small" })] : null) : " · revoked"),
    ),
    owner
      ? el(
          "div",
          { class: "actions" },
          draftInput("agent", "Agent", "agent name"),
          draftInput("agent-accept", "Accepts", "kinds, e.g. handling/false_alarm"),
          el("label", { class: "hint" }, el("input", { type: "checkbox", checked: draft("agent-lock") === "true", onchange: (event) => state.drafts.set("access:agent-lock", String(event.target.checked)) }), " may lock"),
          draftInput("agent-within", "Within", "within (empty: everywhere)"),
          reasonInput("agent"),
          button("Grant", () => {
            const split = (text) => text.split(",").map((each) => each.trim()).filter(Boolean);
            write("grants/agents", { agent: draft("agent").trim(), accept: split(draft("agent-accept")), lock: draft("agent-lock") === "true", ...(split(draft("agent-within")).length ? { within: split(draft("agent-within")) } : {}), reasoning: reasonFor("agent") }, null, "Granted the agent").then(loadAccess).then(render).catch(shown("Couldn't grant the agent"));
          }, { class: "btn primary" }),
        )
      : null,
    el("h4", {}, "Locks"),
    list(access.locks.filter((lock) => lock.lifted === null || lock.lifted === undefined), (lock) =>
      el(
        "li",
        {},
        `🔒 ${lock.subject ?? (lock.decision ? "a decision" : `policy ${lock.policy}`)} · ${model.describeActor(lock.by)}${lock.agents ? " (an agent's)" : ""}: ${lock.reasoning} `,
        canLift(lock) ? button("Lift", () => liftLock(lock, lock.subject), { class: "btn small" }) : null,
      ),
    ),
    policiesSection(),
  ];
}

function policiesSection() {
  const policies = state.features.policies;
  if (policies === null) {
    return null;
  }
  return [
    el("h4", {}, "Policies"),
    el("p", { class: "hint" }, "A policy states a rule once and decides every subject it selects. Only a person accepts one, and a person's own decision always wins over it."),
    policies.length === 0
      ? el("p", { class: "hint" }, "None.")
      : el(
          "ul",
          {},
          policies.map((policy) =>
            el(
              "li",
              {},
              el("b", {}, policy.choice?.statement ?? policy.subject),
              ` · ${policy.status} · decides ${(policy.matches ?? []).length}, leaves ${(policy.held ?? []).length} alone`,
              policy.status === "proposed" && decides(policy.subject)
                ? [" ", button("Accept", () => decide(policy, "accept", policy.subject, ""), { class: "btn small primary" }), " ", button("Reject", () => rejectWithPrompt(policy, policy.subject), { class: "btn small" })]
                : null,
            ),
          ),
        ),
  ];
}

// Starting

async function start() {
  $("sign-out").addEventListener("click", signOut);
  $("open-changes").addEventListener("click", () => openDrawer("changes"));
  $("open-access").addEventListener("click", () => openDrawer("access"));
  document.addEventListener("keydown", (event) => {
    if ($("modal").hidden) {
      drawerKeys(event);
    }
  });
  window.addEventListener("hashchange", () => {
    const view = model.parseHash(location.hash);
    if (view.subject !== null && view.subject !== state.view.subject) {
      openTo(view.subject);
    }
    state.view = view;
    render();
  });
  try {
    await loadAccess();
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      signedOut("This browser isn't signed in to the session.");
      return;
    }
    throw error;
  }
  await guarded(loadFeatures);
  await guarded(loadChanges);
  await guarded(loadAll);
  if (state.view.subject !== null) {
    openTo(state.view.subject);
    render();
  }
  follow();
}

start().catch((error) => notify(`The page couldn't start: ${error.message}`, "error"));
