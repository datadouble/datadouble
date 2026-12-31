/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { TableWide } from "./policy.ts";
import type { Brief, Role, Summary } from "../api/types.ts";
import { KEEPS_REAL, RULED } from "./handling.ts";
import { RANK } from "./keys.ts";
import { confirmable, currentLive, newestProposal, tableOf, waitingIn, type TreeNode } from "./tree.ts";
import { atStart, cleared, methodWords, describeChoice, DISPOSITION_WORDS, judgedNoun, shortActor } from "./words.ts";

// What a table, column or JSON path says about itself in the tree and in
// Rules: what the copy will hold, who decided it, and what a person can do
// about it.

export interface Held {
  /** What the copy holds as things stand, such as "Real". */
  text: string;
  /** What the open suggestion would make it hold, when that differs. */
  suggested: string | null;
  /** Whether the copy keeps the real values. */
  real: boolean;
  /** The judge read something personal, and nobody has decided: it says what. */
  warning: string | null;
}

/** The channel that says what the copy holds of a node. */
export function mainChannel(node: TreeNode): "disposition" | "handling" {
  return node.level === "table" ? "disposition" : "handling";
}

/** The suggestion a person looks at first: the newest about what the copy holds, else the newest about anything. */
export function suggestionFor(node: TreeNode): Brief | null {
  return newestProposal(node.summary, mainChannel(node)) ?? newestProposal(node.summary, null);
}

/** Tells one suggestion from another, and from itself with another choice, which its maker may give it. */
export function briefKey(brief: Brief | null): string {
  return brief === null ? "" : `${brief.id}:${JSON.stringify(brief.choice)}`;
}

/**
 * What stands on a subject's channels, as text to compare: which decisions and
 * suggestions, and where each has got. A form keeps the one it opened with, so
 * it can tell when somebody decided something since. New facts leave it as is.
 */
export function standing(summary: Summary | null | undefined, channels: readonly string[]): string {
  const live = (summary?.live ?? []).filter((brief) => channels.includes(brief.choice.channel));
  return JSON.stringify(live.sort((a, b) => a.id - b.id).map((brief) => [brief.id, brief.status, brief.stale, brief.choice]));
}

/** What the copy holds for a node, and what is suggested instead. `whole` adds each rule's detail. */
export function held(node: TreeNode, whole = true): Held {
  const live = currentLive(node.summary, mainChannel(node));
  const proposal = newestProposal(node.summary, mainChannel(node));
  const hook = node.summary?.rewritten_by?.[0];
  let text = "";
  let real = false;
  let warning: string | null = null;
  if (live !== null) {
    text = describeChoice(live.choice, whole);
    real = live.choice.channel === "handling" && KEEPS_REAL.has(live.choice.method);
  } else if (node.level === "table") {
    text = DISPOSITION_WORDS[node.covered?.disposition ?? "keep"];
  } else if (hook !== undefined) {
    text = `Hook: ${hook.label}`;
  } else if ((node.summary?.choosing ?? 0) > 0) {
    text = `${node.summary?.choosing} rules to choose from`;
  } else if (node.kept !== null) {
    text = "Real";
    real = true;
    warning = node.kept.judged !== null && !cleared(node.kept.judged) ? `judge read ${judgedNoun(node.kept.judged)}` : null;
  }
  const offered = proposal === null ? null : describeChoice(proposal.choice, whole);
  return { text, suggested: offered === text ? null : offered, real, warning: offered === null ? warning : null };
}

/** Who decided a node, such as "ana@example.com", "The survey" or "The settings file", or null for nobody. */
export function decidedBy(node: TreeNode): string | null {
  const live = currentLive(node.summary, mainChannel(node));
  if (live !== null) {
    if (live.review === "adopted") {
      return "The settings file";
    }
    if (live.by.kind === "policy") {
      const name = live.by.id.replace(/^policy\//, "");
      return name.startsWith("table-") ? "The table's policy" : `The policy ${name}`;
    }
    const by = shortActor(live.by);
    return live.by.kind === "human" ? by : atStart(by);
  }
  if (node.level === "table" && node.covered !== null) {
    return `The pattern ${node.covered.glob}`;
  }
  return node.summary?.rewritten_by?.length ? "A hook" : null;
}

/** The words at the right of a table's row in the tree. `whole` is what a policy decided for all of it. */
export function tableWords(node: TreeNode, whole: TableWide | null = null): string {
  if (node.status === "excluded") {
    return "Not copied";
  }
  const waiting = waitingIn(node);
  if (waiting > 0) {
    return `${waiting} to review`;
  }
  return whole === null ? "Done" : methodWords(whole);
}

/**
 * What the tick on a waiting row does: accept a suggestion, accept an
 * outdated decision again, confirm one nobody reviewed, or confirm what a
 * build does with a subject nobody decided. `open` is anything a person has
 * to look at first: a question, an unresolved subject, or a column the judge
 * read as personal or never read. Shortened text is still real, so a
 * suggestion to shorten such a column opens its settings too, and so does one
 * for a column with a path inside that has a rule or may need one: a column
 * takes a cut or rules for its paths, never both.
 */
export type Agree =
  | { act: "accept"; verb: "Accept"; decision: Brief }
  | { act: "accept"; verb: "Accept again"; decision: Brief }
  | { act: "accept"; verb: "Confirm"; decision: Brief }
  | { act: "keep"; verb: "Confirm" }
  | { act: "open"; panel: "questions" | "settings" };

/** How a person agrees with what a waiting node holds, or null when it waits for nobody. */
export function agreeWith(node: TreeNode): Agree | null {
  const summary = node.summary;
  switch (node.status) {
    case "question":
      return { act: "open", panel: "questions" };
    case "stale": {
      const stale = (summary?.live ?? []).find((brief) => brief.status === "accepted" && brief.stale);
      return stale === undefined || exposes(node, stale) ? { act: "open", panel: "settings" } : { act: "accept", verb: "Accept again", decision: stale };
    }
    case "proposed": {
      const proposal = suggestionFor(node);
      return proposal === null || exposes(node, proposal) ? { act: "open", panel: "settings" } : { act: "accept", verb: "Accept", decision: proposal };
    }
    case "unreviewed": {
      const live = (summary?.live ?? []).find((brief) => brief.status === "accepted" && brief.review === "unreviewed");
      if (live !== undefined) {
        return exposes(node, live) ? { act: "open", panel: "settings" } : { act: "accept", verb: "Confirm", decision: live };
      }
      return confirmable(node) ? { act: "keep", verb: "Confirm" } : { act: "open", panel: "settings" };
    }
    case "unresolved":
      return { act: "open", panel: "settings" };
    default:
      return null;
  }
}

/** Whether a choice only shortens a column that may hold personal data, in itself or at a path inside it. */
function exposes(node: TreeNode, brief: Brief): boolean {
  if (brief.choice.channel !== "handling" || brief.choice.method !== "shorten") {
    return false;
  }
  return !cleared(node.summary?.judged ?? null) || node.children.some(needsRule);
}

/** Whether a path has a rule or a suggestion of one, or the judge read it as something a person has not settled. */
function needsRule(path: TreeNode): boolean {
  const live = (path.summary?.live ?? []).filter((brief) => brief.choice.channel === "handling");
  if (live.some((brief) => brief.choice.channel === "handling" && RULED.has(brief.choice.method))) {
    return true;
  }
  const settled = live.some((brief) => brief.status === "accepted" && brief.review === "reviewed");
  const judged = path.summary?.judged ?? null;
  return judged !== null && !cleared(judged) && !settled;
}

/** The choice that keeps an undecided node as a build would leave it. */
export function keepChoice(node: TreeNode): { channel: "disposition"; disposition: "keep" } | { channel: "handling"; method: "keep_real" } {
  return node.level === "table" ? { channel: "disposition", disposition: "keep" } : { channel: "handling", method: "keep_real" };
}

/** Whether a role may accept, reject and save, rather than only suggest. */
export function mayDecide(role: Role | null): boolean {
  return role !== null && RANK[role] >= RANK.decider;
}

/** The key of the table a node is in, for the page that shows it. */
export function tableKey(node: TreeNode | undefined): string | null {
  return node === undefined ? null : tableOf(node)?.key ?? null;
}
