/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The web view of a refine session. It keeps no state of its own: it reads
// the survey from the API, follows the event stream, and builds its tree
// again from what the session says. Every string from the API goes into the
// page as text, never as HTML: subject names come from a database.

import { ApiError, get, post, subjectPath } from "./api.js";
import * as model from "./model.js";
import { decisionRequest, readAll, readDetails } from "./sync.js";

const state = {
  me: null,
  survey: null,
  summaries: new Map(),
  covered: new Map(),
  tree: null,
  view: model.parseHash(location.hash),
  open: new Set(),
  details: new Set(),
  detailData: new Map(),
  shown: new Map(),
  drafts: new Map(),
  connection: "connecting",
  closed: false,
  signedOut: false,
  seq: 0,
  source: null,
  attempt: 0,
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
    } else if (name.startsWith("on")) {
      node.addEventListener(name.slice(2), value);
    } else if (value === true) {
      node.setAttribute(name, "");
    } else if (value !== false && value !== null && value !== undefined) {
      node.setAttribute(name, String(value));
    }
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) {
      node.append(typeof child === "object" ? child : String(child));
    }
  }
  return node;
}

function isOwner() {
  return state.me?.role === "owner";
}

function marks() {
  return {
    session: state.survey?.session?.opened ?? Number.POSITIVE_INFINITY,
    pulled: state.survey?.pulled?.seq ?? 0,
  };
}

// Messages

function notify(text, tone = "info") {
  const notice = $("notice");
  notice.className = `notice ${tone}`;
  notice.replaceChildren(text, " ", el("button", { type: "button", class: "dismiss", onclick: () => (notice.hidden = true) }, "Dismiss"));
  notice.hidden = false;
}

// Loading

function rebuild() {
  const summaries = [...state.summaries.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  state.tree = model.buildTree(summaries, state.survey.table_parts, Object.fromEntries(state.covered));
  renderHeader();
  render();
}

async function loadAll() {
  const { survey, subjects, covered } = await readAll(get);
  state.survey = survey;
  state.seq = Math.max(state.seq, survey.seq);
  state.summaries = new Map(subjects.map((summary) => [summary.key, summary]));
  state.covered = new Map(Object.entries(covered));
  rebuild();
  // Open panels keep showing what they had until their subjects are read again.
  await reloadDetails();
}

async function reloadDetails() {
  if (state.details.size === 0) {
    return;
  }
  for (const [key, detail] of await readDetails(get, state.details)) {
    if (detail === null) {
      state.details.delete(key);
      state.detailData.delete(key);
      continue;
    }
    if (detail.key !== key) {
      // Renamed: the panel follows the subject to its new key.
      state.details.delete(key);
      state.detailData.delete(key);
      state.details.add(detail.key);
    }
    state.detailData.set(detail.key, detail);
    remember(detail);
  }
  render();
}

/** Keep a subject read on its own, and the table pattern that covers it, if it is a table. */
function remember(detail) {
  state.summaries.set(detail.key, detail);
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
        remember(detail);
        if (state.details.has(detail.key)) {
          state.detailData.set(detail.key, detail);
        }
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 404)) {
          throw error;
        }
        state.summaries.delete(key);
      }
    }),
  );
  state.survey = await get("survey");
  rebuild();
}

async function loadDetail(key) {
  try {
    const detail = await get(subjectPath(key));
    state.detailData.set(key, detail);
    remember(detail);
  } catch (error) {
    state.details.delete(key);
    if (error instanceof ApiError && error.status === 401) {
      signedOut("Your sign-in has ended: it expired, its token was revoked, this browser signed out, or the session restarted, which signs every browser out.");
      return;
    }
    notify(`Couldn't read ${key}: ${error.message}`, "error");
  }
  render();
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

function stopFollowing() {
  state.source?.close();
  state.source = null;
}

/** Leave the page signed out: no stream, no tree, and how to sign in again. */
function signedOut(why) {
  state.signedOut = true;
  stopFollowing();
  setConnection("lost");
  $("signin-why").textContent = why;
  $("signin").hidden = false;
  $("main").hidden = true;
  $("sign-out").hidden = true;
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

// Header and toolbar

function renderHeader() {
  const survey = state.survey;
  if (survey === null) {
    return;
  }
  $("pipeline").textContent = survey.pipeline;
  const unresolved = survey.unresolved;
  const parts = [
    `${survey.subjects} subjects`,
    `${unresolved.proposed} proposed`,
    `${unresolved.stale} stale`,
    `${unresolved.questions} open questions`,
    `${unresolved.unreviewed} not reviewed by a person`,
  ];
  $("counts").textContent = parts.join(" · ");
  const session = survey.session;
  const pulled = survey.pulled;
  $("session").textContent = [
    state.closed || survey.closed ? "Session closed" : session ? `Session of ${session.owner}, opened ${model.shortTime(session.at)} UTC (event ${session.opened})` : "No open session",
    pulled ? `last pulled ${model.shortTime(pulled.at)} UTC by ${pulled.by} (event ${pulled.seq})` : "not pulled since the session started",
  ].join(" · ");
  const judging = model.describePass(survey.judge_pass);
  $("judging").hidden = judging === null;
  $("judging").textContent = judging ?? "";
  watchPass();
  const connection = {
    connecting: "Connecting…",
    live: "Live",
    reconnecting: "Reconnecting…",
    lost: "Disconnected",
  }[state.connection];
  $("connection").textContent = connection;
  $("connection").className = `connection ${state.connection}`;
  if (state.me !== null) {
    $("whoami").textContent = `You are ${model.describeActor(state.me.actor)}, ${state.me.role}`;
  }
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

function bindToolbar() {
  for (const name of ["databases", "schemas", "tables", "columns", "unresolved"]) {
    const box = $(`show-${name}`);
    box.checked = state.view[name];
    box.addEventListener("change", () => {
      state.view = { ...state.view, [name]: box.checked };
      viewChanged();
    });
  }
  const filter = $("filter");
  for (const [value, label] of Object.entries(model.FILTERS)) {
    filter.append(el("option", { value }, label));
  }
  filter.value = state.view.filter;
  filter.addEventListener("change", () => {
    state.view = { ...state.view, filter: filter.value };
    viewChanged();
  });
  window.addEventListener("hashchange", () => {
    state.view = model.parseHash(location.hash);
    syncToolbar();
    render();
  });
}

function syncToolbar() {
  for (const name of ["databases", "schemas", "tables", "columns", "unresolved"]) {
    $(`show-${name}`).checked = state.view[name];
  }
  $("filter").value = state.view.filter;
}

function viewChanged() {
  const hash = model.formatHash(state.view);
  history.replaceState(null, "", hash || `${location.pathname}${location.search}`);
  render();
}

// The tree

function render() {
  if (state.tree === null) {
    return;
  }
  const focused = document.activeElement?.dataset?.focus;
  const selection = focused?.startsWith("reason:") ? [document.activeElement.selectionStart, document.activeElement.selectionEnd] : null;
  const rows = model.visibleRows(state.tree, state.view, marks(), state.open, state.shown);
  const fragment = document.createDocumentFragment();
  for (const row of rows) {
    fragment.append(row.type === "more" ? moreRow(row) : nodeRow(row));
  }
  if (rows.length === 0) {
    fragment.append(el("p", { class: "empty" }, "Nothing in the survey matches this view."));
  }
  $("tree").replaceChildren(fragment);
  if (focused) {
    const again = [...document.querySelectorAll("[data-focus]")].find((node) => node.dataset.focus === focused);
    if (again) {
      again.focus();
      if (selection) {
        again.setSelectionRange(...selection);
      }
    }
  }
}

function indent(node, depth) {
  node.style.setProperty("--depth", String(depth));
  return node;
}

function moreRow(row) {
  const step = Math.min(model.PAGE, row.total - row.shown);
  return indent(
    el(
      "div",
      { class: "row more" },
      el(
        "button",
        {
          type: "button",
          focus: `more:${row.node.id}`,
          onclick: () => {
            state.shown.set(row.node.id, row.shown + model.PAGE);
            render();
          },
        },
        `Show ${step} more (${row.shown} of ${row.total} shown)`,
      ),
    ),
    row.depth,
  );
}

function toggleOpen(node) {
  if (state.open.has(node.id)) {
    state.open.delete(node.id);
  } else {
    state.open.add(node.id);
  }
  render();
}

function toggleDetails(node) {
  if (state.details.has(node.key)) {
    state.details.delete(node.key);
    render();
    return;
  }
  state.details.add(node.key);
  render();
  loadDetail(node.key).catch((error) => notify(`Couldn't show ${node.key}: ${error.message}`, "error"));
}

function chip(decision) {
  const words = `${decision.channel}: ${model.describeChoice(decision.choice)}`;
  const who = `${decision.status} by ${model.describeActor(decision.by)}, ${model.shortTime(decision.at)}`;
  return el(
    "span",
    { class: `chip ${decision.status}${decision.stale ? " stale" : ""}${decision.reviewed ? " reviewed" : ""}` },
    el("span", { class: "choice" }, words),
    " ",
    el("span", { class: "who" }, who),
    decision.stale ? el("span", { class: "flag" }, " stale") : null,
  );
}

function nodeRow(row) {
  const node = row.node;
  const wrapper = el("div", { class: "node", role: "treeitem", "aria-level": row.depth + 1 });
  if (row.expandable) {
    wrapper.setAttribute("aria-expanded", String(row.open));
  }
  const toggle = row.expandable
    ? el(
        "button",
        { type: "button", class: "twisty", focus: `open:${node.id}`, "aria-label": row.open ? "Close" : "Open", onclick: () => toggleOpen(node) },
        row.open ? "▾" : "▸",
      )
    : el("span", { class: "twisty leaf" });
  const label = node.key
    ? el("button", { type: "button", class: "label", focus: `details:${node.id}`, "aria-expanded": String(state.details.has(node.key)), onclick: () => toggleDetails(node) }, row.label)
    : el("button", { type: "button", class: "label group", focus: `group:${node.id}`, onclick: () => toggleOpen(node) }, row.label);
  const line = indent(
    el(
      "div",
      { class: `row level-${node.level}${node.unresolved ? " unresolved" : ""}` },
      toggle,
      el("span", { class: "level" }, node.level),
      label,
      node.unresolved ? el("span", { class: "badge unresolved", title: "What has no answer yet" }, `unresolved: ${node.reasons.join(", ")}`) : null,
      !row.open && node.below > 0 ? el("span", { class: "badge below" }, `${node.below} unresolved below`) : null,
      node.covered ? el("span", { class: "badge covered", title: model.describeCoverage(node.covered) }, `${node.covered.disposition} by ${node.covered.glob}`) : null,
      ...(node.summary?.live ?? []).map(chip),
    ),
    row.depth,
  );
  wrapper.append(line);
  if (node.key && state.details.has(node.key)) {
    wrapper.append(indent(detailPanel(node.key), row.depth));
  }
  return wrapper;
}

// A subject's details: decisions with their reasoning and evidence, facts, questions and its audit trail

function section(title, items) {
  return el("section", {}, el("h3", {}, title), items.length > 0 ? el("ul", {}, items) : el("p", { class: "none" }, "None."));
}

function detailPanel(key) {
  const data = state.detailData.get(key);
  if (data === undefined) {
    return el("div", { class: "details" }, "Reading…");
  }
  const covered = model.describeCoverage(data.covered);
  return el(
    "div",
    { class: "details" },
    covered === null ? null : el("p", { class: "covered" }, covered),
    section("Decisions", [...data.decisions].reverse().map((decision) => decisionItem(decision, data))),
    section(
      "Evidence: facts",
      data.facts.map((fact) =>
        el(
          "li",
          { class: fact.contradicted ? "contradicted" : "" },
          `#${fact.id} `,
          model.describeFact(fact.fact),
          ` · ${model.describeActor(fact.actor)}, ${model.shortTime(fact.at)}`,
          fact.contradicted ? ` · contradicted by event ${fact.contradicted}` : "",
        ),
      ),
    ),
    section(
      "Questions",
      data.questions.map((question) =>
        el(
          "li",
          {},
          `#${question.id} [${question.status}] `,
          question.question,
          ` · asked by ${model.describeActor(question.asked_by)}${question.to ? `, to ${question.to}` : ""}`,
          question.answer ? el("div", { class: "answer" }, `Answer: ${question.answer}`) : null,
        ),
      ),
    ),
    section(
      "Inquiries",
      data.inquiries.map((inquiry) => el("li", {}, `#${inquiry.id} ${inquiry.inquiry}: ${inquiry.status}${inquiry.error ? ` (${inquiry.error})` : ""}`)),
    ),
    section(
      "Audit trail",
      data.events.map((event) =>
        el(
          "li",
          {},
          `#${event.seq} ${model.shortTime(event.at)} `,
          el("span", { class: "event-type" }, event.type),
          ` by ${model.describeActor(event.actor)}`,
          event.reasoning ? el("div", { class: "reasoning" }, event.reasoning) : null,
        ),
      ),
    ),
  );
}

function decisionItem(decision, subject) {
  const actions = model.actionsFor(decision, isOwner());
  return el(
    "li",
    { class: `decision ${decision.status}` },
    el(
      "div",
      { class: "decision-head" },
      `#${decision.id} ${decision.channel}: ${model.describeChoice(decision.choice)} · ${decision.status}`,
      decision.stale.length > 0 ? el("span", { class: "flag" }, ` · stale: rests on ${decision.stale.join(", ")}, which changed`) : null,
      decision.review === "unreviewed" ? el("span", { class: "flag" }, " · not reviewed by a person") : null,
      decision.review === "adopted" ? el("span", { class: "flag" }, " · adopted from a starting spec, not yet confirmed") : null,
    ),
    el(
      "div",
      { class: "who" },
      `proposed by ${model.describeActor(decision.proposed_by)}`,
      decision.decided_by ? `; ${decision.status === "rejected" ? "rejected" : "accepted"} by ${model.describeActor(decision.decided_by)}` : "",
    ),
    el("div", { class: "reasoning" }, decision.reasoning),
    el("code", { class: "choice-json" }, JSON.stringify(decision.choice)),
    decision.rests_on.length > 0 ? el("div", {}, `Rests on: ${decision.rests_on.map((seq) => `event ${seq}`).join(", ")}`) : null,
    decision.evidence.length > 0 ? el("div", {}, `Evidence: ${decision.evidence.map(model.describeEvidence).join("; ")}`) : null,
    actions.length > 0 ? decideForm(decision, subject, actions) : null,
  );
}

const ACTION_LABELS = { reject: "Reject", confirm: "Confirm" };
const ACTION_DONE = { accept: "Accepted", reject: "Rejected", confirm: "Confirmed" };

function decideForm(decision, subject, actions) {
  const input = el("input", {
    type: "text",
    class: "reason",
    focus: `reason:${decision.id}`,
    placeholder: "Your reason (required)",
    "aria-label": `Reason for deciding #${decision.id}`,
    required: true,
  });
  input.value = state.drafts.get(decision.id) ?? "";
  const buttons = actions.map((action) =>
    el(
      "button",
      { type: "button", class: `act ${action}`, focus: `${action}:${decision.id}`, onclick: () => act(decision, action, input, subject) },
      ACTION_LABELS[action] ?? (decision.status === "proposed" ? "Accept" : "Accept again"),
    ),
  );
  const enable = () => {
    state.drafts.set(decision.id, input.value);
    for (const button of buttons) {
      button.disabled = input.value.trim() === "";
    }
  };
  input.addEventListener("input", enable);
  enable();
  return el("div", { class: "decide" }, input, buttons);
}

async function act(decision, action, input, subject) {
  const key = subject.key;
  const reasoning = input.value.trim();
  if (reasoning === "") {
    notify("Give a reason first: every decision records why.", "warn");
    return;
  }
  // The version of the details the person read, not of whatever arrived since.
  const request = decisionRequest(subject, decision, action, reasoning);
  try {
    await post(request.path, request.body);
    state.drafts.delete(decision.id);
    notify(`${ACTION_DONE[action]} decision #${decision.id} on ${key}.`, "ok");
    await refreshSubjects([key]);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      signedOut("Your sign-in has ended, so the session didn't take that decision.");
    } else if (error instanceof ApiError && error.code === "stale_version") {
      const missed = error.body.events?.length ?? 0;
      await refreshSubjects([key]);
      notify(
        `${key} changed while you were reading it (${missed} event${missed === 1 ? "" : "s"} you hadn't seen). The view now shows the change, and your reason is kept: read it again, then decide.`,
        "warn",
      );
    } else {
      notify(`The session refused that: ${error.message}`, "error");
    }
  }
}

// Starting

async function start() {
  bindToolbar();
  $("sign-out").addEventListener("click", signOut);
  try {
    state.me = await get("me");
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      signedOut("This browser isn't signed in to the session.");
      return;
    }
    throw error;
  }
  $("sign-out").hidden = false;
  await guarded(loadAll);
  follow();
}

start().catch((error) => notify(`The page couldn't start: ${error.message}`, "error"));
