/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { ReferenceFact, SurveyEvent } from "../api/types.ts";
import { quotePart, splitParts } from "./keys.ts";

// The references between tables, worked out from the survey's log
// (docs/refine-ui.md#connections).

/** The share of checked values that must match before an inferred reference counts: the survey's own rule. */
export const MATCHED_SHARE = 0.95;

export interface Reference {
  /** The column that refers, and its table. */
  child: string;
  childTable: string;
  /** The column referred to, and its table. */
  parent: string;
  parentTable: string;
  /** Declared in the database, or decided by a person, rather than inferred from values. */
  declared: boolean;
}

export interface ReferenceLog {
  /**
   * Whether the survey looked for references the database doesn't declare, as
   * `datadouble survey` does, and as a session's judge pass does table by
   * table. Until every table it asked about is answered, a table with none
   * may still have some.
   */
  looked: boolean;
  /**
   * Whether the log holds any foreign key the database declares. Without one,
   * nobody may have read the source's catalog for them yet.
   */
  declared: boolean;
  references: Reference[];
}

/** The table a column's key is in. */
export function tableOfColumn(column: string): string {
  return splitParts(column.split(":")[0] ?? column).slice(0, -1).map(quotePart).join(".");
}

/**
 * Every reference that holds after `events`, which are the log from its start.
 * A declared fact holds, and an inferred one when enough of its values
 * matched. A contradicted fact doesn't. A column's accepted decision about
 * its references wins over its facts, and one with no parent removes them.
 */
export function referencesIn(events: Iterable<SurveyEvent>): ReferenceLog {
  const facts = new Map<number, { subject: string; fact: ReferenceFact }>();
  const choices = new Map<number, { subject: string; parents: string[] }>();
  const decided = new Map<string, { id: number; parents: string[] }>();
  let looked = false;
  let searched = false;
  const searching = new Map<number, string>();
  let declared = false;
  for (const event of events) {
    const subject = event.subject ?? null;
    if (event.type === "session.opened") {
      looked ||= event.mode === "survey";
    } else if (event.type === "inquiry.asked" && event.inquiry === "connections") {
      searching.set(event.seq, subject ?? "");
    } else if (event.type === "inquiry.ended" && typeof event.inquiry === "number") {
      // A table stays unsearched until one is answered, so a failure doesn't read as "refers to nothing".
      const table = searching.get(event.inquiry);
      if (event.outcome === "answered" && table !== undefined) {
        searched = true;
        for (const [asked] of [...searching].filter(([, each]) => each === table)) {
          searching.delete(asked);
        }
      }
    } else if (event.type === "fact.observed" && typeof event.fact === "object" && event.fact.fact === "reference" && subject !== null) {
      declared ||= event.fact.declared === true;
      facts.set(event.seq, { subject, fact: event.fact });
    } else if (event.type === "fact.contradicted" && typeof event.fact === "number") {
      facts.delete(event.fact);
    } else if (event.type === "subject.renamed" && subject !== null && event.old !== undefined) {
      const { old } = event;
      const moved = (key: string): string => (key === old || key.startsWith(`${old}.`) || key.startsWith(`${old}:`) ? `${subject}${key.slice(old.length)}` : key);
      for (const held of facts.values()) {
        held.subject = moved(held.subject);
        held.fact = { ...held.fact, parent: moved(held.fact.parent) };
      }
      for (const made of choices.values()) {
        made.subject = moved(made.subject);
        made.parents = made.parents.map(moved);
      }
      for (const [key, decision] of [...decided]) {
        decided.delete(key);
        decided.set(moved(key), { ...decision, parents: decision.parents.map(moved) });
      }
    } else if ((event.type === "decision.proposed" || event.type === "decision.amended") && event.choice?.channel === "relations" && subject !== null) {
      choices.set(event.type === "decision.amended" ? event.decision ?? event.seq : event.seq, { subject, parents: event.choice.parents?.length ? event.choice.parents.map((each) => each.parent) : event.choice.parent ? [event.choice.parent] : [] });
    } else if (event.type === "decision.accepted" && event.decision !== undefined) {
      const made = choices.get(event.decision);
      if (made !== undefined) {
        decided.set(made.subject, { id: event.decision, parents: made.parents });
      }
    } else if (event.type === "decision.superseded" || event.type === "decision.reopened") {
      for (const [key, decision] of decided) {
        if (decision.id === event.decision) {
          decided.delete(key);
        }
      }
    }
  }
  const found = new Map<string, Reference>();
  const add = (child: string, parent: string, declared: boolean): void => {
    const id = `${child}>${parent}`;
    found.set(id, { child, childTable: tableOfColumn(child), parent, parentTable: tableOfColumn(parent), declared: declared || (found.get(id)?.declared ?? false) });
  };
  for (const { subject, fact } of facts.values()) {
    if (!decided.has(subject)) {
      if (fact.declared) {
        add(subject, fact.parent, true);
      } else if (fact.checked > 0 && fact.matched / fact.checked >= MATCHED_SHARE) {
        add(subject, fact.parent, false);
      }
    }
  }
  for (const [child, decision] of decided) {
    for (const parent of decision.parents) {
      add(child, parent, true);
    }
  }
  return { looked: looked || (searched && searching.size === 0), declared, references: [...found.values()] };
}

export interface Neighbour {
  table: string;
  /** The columns of each side, a line for each. */
  links: Reference[];
}

/** The tables one reference away: those a table refers to, and those that refer to it, each once and by name. */
export function neighbours(references: Reference[], table: string): { refersTo: Neighbour[]; referredBy: Neighbour[] } {
  const side = (mine: (each: Reference) => string, theirs: (each: Reference) => string): Neighbour[] => {
    const groups = new Map<string, Reference[]>();
    for (const each of references.filter((reference) => mine(reference) === table)) {
      groups.set(theirs(each), [...(groups.get(theirs(each)) ?? []), each]);
    }
    return [...groups].map(([name, links]) => ({ table: name, links })).sort((a, b) => (a.table < b.table ? -1 : 1));
  };
  return { refersTo: side((each) => each.childTable, (each) => each.parentTable), referredBy: side((each) => each.parentTable, (each) => each.childTable) };
}

/** What a copy does with a table's references, as the hint above the diagram. */
export function copyHint(table: string, refersTo: Neighbour[]): string | null {
  const names = refersTo.filter((each) => each.table !== table).map((each) => splitParts(each.table).at(-1) ?? each.table);
  const own = splitParts(table).at(-1) ?? table;
  if (names.length === 0) {
    return null;
  }
  const shown = names.length > 3 ? `${names.slice(0, 3).join(", ")} and ${names.length - 3} more` : names.join(names.length === 2 ? " and " : ", ");
  return `Copying a row of ${own} also copies the rows of ${shown} it refers to.`;
}
