/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { ATTENTION, type Changed, type Filters, ORDER, type StatusId } from "./tree.ts";

// The address: its fragment names the area, the subject, the tab, the panel
// and the filters, so a link opens the same view. It never holds a token, and
// never turns on real values.

export const AREAS = ["schemas", "patterns", "sizes", "sources", "code", "hooks", "access", "changes"] as const;
export type Area = (typeof AREAS)[number];
export const TABS = ["rules", "preview", "connections"] as const;
export type Tab = (typeof TABS)[number];
export const PANELS = ["review", "questions", "history", "settings"] as const;
export type Panel = (typeof PANELS)[number];

export interface View extends Filters {
  area: Area;
  /** The table, column or path in view on Schemas. */
  subject: string | null;
  tab: Tab;
  /** The open panel, or null. */
  panel: Panel | null;
}

/** The three quick choices of statuses, each a set of the eight. */
export const CHIPS: readonly { id: "all" | "review" | "done"; label: string; show: readonly StatusId[] }[] = [
  { id: "all", label: "All", show: ORDER },
  { id: "review", label: "To review", show: ATTENTION },
  { id: "done", label: "Done", show: ORDER.filter((id) => !ATTENTION.includes(id)) },
];

export const DEFAULT_VIEW: View = { area: "schemas", subject: null, tab: "rules", panel: null, q: "", show: ORDER, changed: "all" };

export const CHANGED: Record<Changed, string> = { all: "Any time", session: "Since this session opened", pull: "Since the last pull" };

/** The chip that stands for exactly these statuses, or null. */
export function chipOf(show: readonly StatusId[]): "all" | "review" | "done" | null {
  return CHIPS.find((chip) => chip.show.length === show.length && chip.show.every((id) => show.includes(id)))?.id ?? null;
}

function oneOf<T extends string>(values: readonly T[], value: string | null): T | null {
  return values.find((each) => each === value) ?? null;
}

/** The view a fragment names, such as `#s=crm.contacts&panel=review&show=review`. */
export function parseHash(hash: string): View {
  const params = new URLSearchParams(hash.replace(/^#/, ""));
  const show = params.get("show");
  const subject = params.get("s"); // Never `.` or `..`, which a path would take as a step.
  const chip = CHIPS.find((each) => each.id === show);
  return {
    area: oneOf(AREAS, params.get("area")) ?? "schemas",
    subject: subject === null || /^\.{0,2}$/.test(subject) ? null : subject,
    tab: oneOf(TABS, params.get("tab")) ?? "rules",
    panel: oneOf(PANELS, params.get("panel")),
    q: params.get("q") ?? "",
    show: show === null ? ORDER : chip?.show ?? ORDER.filter((id) => show.split(",").includes(id)),
    changed: oneOf(["all", "session", "pull"] as const, params.get("changed")) ?? "all",
  };
}

/** The fragment that names a view; the default view's is empty. */
export function formatHash(view: View): string {
  const params = new URLSearchParams();
  const put = (name: string, value: string | null, usual: string | null): void => {
    if (value !== null && value !== usual) {
      params.set(name, value);
    }
  };
  put("area", view.area, "schemas");
  put("s", view.subject, null);
  put("tab", view.tab, "rules");
  put("panel", view.panel, null);
  put("q", view.q, "");
  put("show", chipOf(view.show) ?? ORDER.filter((id) => view.show.includes(id)).join(","), "all");
  put("changed", view.changed, "all");
  const text = params.toString().replaceAll("%2C", ",").replaceAll("%2A", "*");
  return text === "" ? "" : `#${text}`;
}
