/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { Brief, Choice, Question } from "../api/types.ts";
import { post } from "../api/client.ts";
import { agreeWith, keepChoice } from "../model/rows.ts";
import { currentLive, type TreeNode } from "../model/tree.ts";
import { describeChoice, shortActor } from "../model/words.ts";
import type { Store } from "./store.ts";

// What the page's buttons do, each as the person who pressed it.

/** A node's name as a message says it: `lawyer.name`, or a table's own name. */
export function nameOf(node: TreeNode): string {
  if (node.level === "table") {
    return node.name;
  }
  return node.level === "path" ? `${node.parent?.name ?? ""} ${node.name}` : node.name;
}

/**
 * What a request that agrees with a decision has to say: nothing, or for
 * public data the reason it already gives, which the session asks for each
 * time. Null when it gives none, so a person has to.
 */
async function groundsFor(store: Store, key: string, decision: Brief): Promise<{ reasoning?: string } | null> {
  if (decision.choice.channel !== "handling" || decision.choice.method !== "public_data") {
    return {};
  }
  const known = store.known(key)?.decisions.find((each) => each.id === decision.id);
  const found = known ?? (await store.readDetail(key).catch(() => null))?.decisions.find((each) => each.id === decision.id);
  const reasoning = found?.reasoning;
  return reasoning ? { reasoning } : null;
}

/** Accept or confirm a decision as it stands; opens Settings when it needs a reason it doesn't have. */
export async function settle(store: Store, node: TreeNode, decision: Brief, action: string, done: string, undo: boolean): Promise<boolean> {
  const key = node.key ?? "";
  const grounds = await groundsFor(store, key, decision);
  if (grounds === null) {
    store.go({ subject: key, panel: "settings" });
    store.notify("warn", "Say why the values are public first. The reason stays beside the column.");
    return false;
  }
  return store.write(`decisions/${decision.id}/${action}`, grounds, key, done, { undo });
}

/** Agree with what a waiting node holds or is offered; opens a panel when a person has to look first. */
export async function agree(store: Store, node: TreeNode): Promise<boolean> {
  const way = agreeWith(node);
  if (way === null || node.key === null) {
    return false;
  }
  if (way.act === "open") {
    store.go({ subject: node.key, panel: way.panel });
    return false;
  }
  if (way.act === "keep") {
    return store.write("changes", { subject: node.key, choice: keepChoice(node) }, node.key, `${nameOf(node)}: confirmed ${describeChoice(keepChoice(node))}`);
  }
  const what = describeChoice(way.decision.choice);
  const said = { Accept: `accepted ${what}`, "Accept again": `accepted ${what} again`, Confirm: `confirmed ${what}` }[way.verb];
  return settle(store, node, way.decision, "accept", `${nameOf(node)}: ${said}`, way.verb !== "Accept again");
}

export async function reject(store: Store, node: TreeNode, proposal: Brief, reason: string): Promise<boolean> {
  return store.write(`decisions/${proposal.id}/reject`, { reasoning: reason }, node.key, `${nameOf(node)}: rejected ${describeChoice(proposal.choice)}`);
}

/** Save a choice, or suggest it when the person's role only lets them suggest. */
export async function choose(store: Store, key: string, name: string, choice: Choice, reason: string): Promise<boolean> {
  const what = describeChoice(choice);
  if (store.decides(key)) {
    return store.write("changes", { subject: key, choice, ...(reason === "" ? {} : { reasoning: reason }) }, key, `${name}: ${what}`);
  }
  return store.write("decisions", { subject: key, choice, reasoning: reason || "Suggested on the page" }, key, `Suggested ${what} for ${name}`);
}

export async function answer(store: Store, key: string | null, question: Question, words: string): Promise<boolean> {
  return store.write(`questions/${question.id}/answer`, { answer: words, reasoning: words }, key, `Answered ${shortActor(question.asked_by)}`);
}

/** Read the locks again; the event stream brings them too, so a failure here can wait for it. */
async function readLocks(store: Store): Promise<void> {
  await store.loadAccess().catch(() => undefined);
  store.changed();
}

/** Lock the decision a column has now, and nothing else about it. */
export async function lock(store: Store, key: string, reason: string): Promise<boolean> {
  const decision = currentLive(store.tree?.nodes.get(key)?.summary, "handling");
  if (decision === null) {
    return false;
  }
  const done = await store.write("locks", { decision: decision.id, reasoning: reason }, key, "Locked");
  await readLocks(store);
  return done;
}

export async function lift(store: Store, id: number, key: string | null): Promise<boolean> {
  const done = await store.write(`locks/${id}/lift`, { reasoning: "Lifted on the page" }, key, "Lifted the lock");
  await readLocks(store);
  return done;
}

export async function release(store: Store, key: string): Promise<void> {
  try {
    await post("claims/release", { subject: key });
  } catch (error) {
    store.failed(error, "Couldn't release it");
  }
}
