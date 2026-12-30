/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { createContext, useContext, useState, useSyncExternalStore } from "react";
import { ApiError, get, post, refusedAs, subjectPath } from "../api/client.ts";
import { optional, readAll, readDetails, readLog, summaryOf } from "../api/read.ts";
import type { Access, Budgets, Change, Coverage, Detail, FactRecord, Hook, Inquiry, Me, Policy, Role, Summary, Survey, SurveyEvent } from "../api/types.ts";
import { ACCESS_EVENTS, afterStreamError, EVENT_TYPES, movesEstimate, type Probe, renamedTo, retryDelay, touched } from "../model/events.ts";
import { decidesAt, roleAt } from "../model/keys.ts";
import { referencesIn, type ReferenceLog } from "../model/references.ts";
import { standing } from "../model/rows.ts";
import { buildTree, type Marks, pathTo, type Tree, tableOf, waitingIn } from "../model/tree.ts";
import { formatHash, parseHash, type View } from "../model/view.ts";
import { describeChange, passMoving, plainError, shortTime } from "../model/words.ts";

// What the page knows about the session. It keeps no state of the survey's
// own: it reads the survey from the API, follows the event stream, and works
// out what it shows again from what the session says.

export type Connection = "connecting" | "live" | "reconnecting" | "lost";

export interface Notice {
  id: number;
  tone: "done" | "warn" | "error";
  text: string;
  more?: string;
  /** The change an Undo beside the message takes back. */
  undo?: number;
}

interface Written {
  event?: { seq: number; subject?: string } | null;
  version?: number;
}

/** How many subjects the page reads at once. */
const READERS = 6;

/** How long the page waits before it reads the log again after it couldn't. */
const LOG_RETRY = 10_000;

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

const signInOver = (error: unknown): boolean => error instanceof ApiError && error.status === 401;

const SIGN_IN_ENDED = "Your sign-in has ended. It expired, its token was revoked, this browser signed out, or the session restarted, which signs every browser out.";

/** What an inquiry found: the facts it wrote, and the subject as it is after. */
export interface Answer {
  facts: FactRecord[];
  detail: Detail;
}

export class Store {
  me: Me | null = null;
  survey: Survey | null = null;
  tree: Tree | null = null;
  view: View = parseHash(location.hash);
  connection: Connection = "connecting";
  closed = false;
  /** Why the browser is signed out, or null while it is signed in. */
  signedOut: string | null = null;
  access: Access | null = null;
  budgets: Budgets | null = null;
  changes: Change[] = [];
  everyone = false;
  hooks: Hook[] | null = null;
  policies: Policy[] | null = null;
  notice: Notice | null = null;
  /** Whether the last read of a source failed because it didn't answer. */
  sourceDown = false;
  /** Whether a person agreed to see real values, since this page loaded. */
  consented = false;
  /** The ids of the tree's open rows. */
  open: ReadonlySet<string> = new Set();
  seq = 0;
  /** Goes up when something a size's estimate reads has changed. */
  counts = 0;

  private summaries = new Map<string, Summary>();
  private covered = new Map<string, Coverage>();
  private details = new Map<string, Detail | null>();
  private reading = new Set<string>();
  /** Records to read again when something next shows them. */
  private outdated = new Set<string>();
  private queue: string[] = [];
  private readers = 0;
  private soonTimer: ReturnType<typeof setTimeout> | null = null;
  private listeners = new Set<() => void>();
  private revision = 0;
  private stream: EventSource | null = null;
  private attempt = 0;
  private pending: SurveyEvent[] = [];
  private timer: ReturnType<typeof setTimeout> | null = null;
  private passTimer: ReturnType<typeof setTimeout> | null = null;
  private working: Promise<void> = Promise.resolve();
  private asked = new Map<number, () => void>();
  private ended = new Set<number>();
  private log: SurveyEvent[] | null = null;
  private references: ReferenceLog | null = null;
  private notices = 0;

  // What components read

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly snapshot = (): number => this.revision;

  changed(): void {
    this.revision += 1;
    for (const listener of this.listeners) {
      listener();
    }
  }

  marks(): Marks {
    return { session: this.survey?.session?.opened ?? Number.POSITIVE_INFINITY, pulled: this.survey?.pulled?.seq ?? 0 };
  }

  versionOf(key: string | null): number {
    return key === null ? this.survey?.version ?? 0 : this.summaries.get(key)?.version ?? 0;
  }

  /** A subject's summary as the page has it now. */
  summaryOf(key: string): Summary | null {
    return this.summaries.get(key) ?? null;
  }

  roleAt(key: string | null): Role | null {
    return roleAt(this.me, key);
  }

  decides(key: string): boolean {
    return decidesAt(this.me, key);
  }

  isOwner(): boolean {
    return this.me?.role === "owner";
  }

  /** A subject's whole record: undefined while it is being read, null when there is none. */
  detail(key: string): Detail | null | undefined {
    if ((!this.details.has(key) || this.outdated.has(key)) && !this.reading.has(key)) {
      this.reading.add(key);
      this.queue.push(key);
      this.readNext();
    }
    return this.details.get(key);
  }

  /** A subject's record if the page has it, without asking for it. */
  known(key: string): Detail | null {
    return this.details.get(key) ?? null;
  }

  /** Read queued subjects a few at a time: Rules asks for every row it shows. */
  private readNext(): void {
    if (this.readers >= READERS || this.signedOut !== null) {
      return;
    }
    const key = this.queue.shift();
    if (key === undefined) {
      return;
    }
    this.readers += 1;
    this.guarded(async () => {
      await this.readDetail(key);
    })
      .catch((error: unknown) => {
        this.details.set(key, null);
        this.failed(error, `Couldn't read ${key}`);
      })
      .finally(() => {
        this.readers -= 1;
        this.reading.delete(key);
        this.outdated.delete(key);
        this.readNext();
        this.soon();
      });
    this.readNext();
  }

  /** Render once for a run of answers that arrive together. */
  private soon(): void {
    this.soonTimer ??= setTimeout(() => {
      this.soonTimer = null;
      this.changed();
    }, 30);
  }

  async readDetail(key: string): Promise<Detail | null> {
    const detail = await optional<Detail>(get, subjectPath(key));
    this.details.set(detail?.key ?? key, detail);
    return detail;
  }

  /** The references between tables, or null while the log is being read. The first call reads it. */
  referenceLog(): ReferenceLog | null {
    if (this.log === null) {
      this.log = [];
      readLog(get)
        .then((events) => {
          const known = new Set(events.map((event) => event.seq));
          this.log = [...events, ...(this.log ?? []).filter((event) => !known.has(event.seq))];
          this.references = referencesIn(this.log);
          this.changed();
        })
        .catch((error: unknown) => {
          // Rendering asks for the log, so it stays "being read" for a while rather than ask again at once.
          setTimeout(() => {
            this.log = null;
            this.changed();
          }, LOG_RETRY);
          this.failed(error, "Couldn't read the references");
        });
    }
    return this.references;
  }

  // Where the person is

  go(change: Partial<View>): void {
    this.view = { ...this.view, ...change };
    this.writeHash();
    if (change.subject !== undefined) {
      this.reveal(change.subject);
    }
    this.changed();
  }

  /**
   * Open a table, column or path. A table with something waiting opens Review
   * by itself, unless the panel would cover the table (`beside` is false).
   */
  openSubject(key: string, beside: boolean, more: Partial<View> = {}): void {
    const node = this.tree?.nodes.get(key);
    const table = node === undefined ? null : tableOf(node);
    const before = this.view.subject === null ? undefined : this.tree?.nodes.get(this.view.subject);
    const moved = table !== null && (before === undefined || tableOf(before) !== table);
    const panel = moved ? (beside && table !== null && waitingIn(table) > 0 ? "review" : null) : this.view.panel;
    this.go({ area: "schemas", subject: key, panel, ...(moved ? { tab: "rules" } : {}), ...more });
  }

  toggle(id: string): void {
    const open = new Set(this.open);
    if (!open.delete(id)) {
      open.add(id);
    }
    this.open = open;
    this.changed();
  }

  private reveal(key: string | null): void {
    const path = key === null ? [] : pathTo(this.tree?.nodes.get(key));
    if (path.some((id) => !this.open.has(id))) {
      this.open = new Set([...this.open, ...path]);
    }
  }

  private writeHash(): void {
    history.replaceState(null, "", formatHash(this.view) || `${location.pathname}${location.search}`);
  }

  // Messages

  notify(tone: Notice["tone"], text: string, extra: { more?: string; undo?: number } = {}): void {
    this.notices += 1;
    this.notice = { id: this.notices, tone, text, ...extra };
    this.changed();
  }

  dismiss(): void {
    this.notice = null;
    this.changed();
  }

  /** Say why something the page did failed, in the page's words. */
  failed(error: unknown, what: string): void {
    if (error instanceof ApiError && error.status === 401) {
      this.signOutHere(SIGN_IN_ENDED);
      return;
    }
    if (refusedAs(error, "stale_version")) {
      this.notify("warn", `${what}. It changed while you were reading it. The page now shows the change, and what you typed is still here.`);
      return;
    }
    if (refusedAs(error, "over_budget")) {
      const { limit, used, allowed, resets_at: resets } = error.body;
      this.notify("warn", `${what}. Your budget of ${limit?.replaceAll("_", " ") ?? "inquiries"} is used up (${used} of ${allowed} this hour).${resets ? ` It frees up at ${shortTime(resets)} UTC.` : ""} An owner can raise it on Access.`);
      return;
    }
    const message = error instanceof Error ? error.message : String(error);
    const key = this.view.subject;
    const plain = plainError(what, message, key, key === null ? "subject" : this.summaries.get(key)?.kind ?? "subject");
    this.notify("error", plain.lead, plain.more ? { more: plain.more } : {});
  }

  // Loading

  async start(): Promise<void> {
    addEventListener("hashchange", () => {
      this.view = parseHash(location.hash);
      this.reveal(this.view.subject);
      this.changed();
    });
    if (!(await this.catchUp("This browser isn't signed in to the session."))) {
      return;
    }
    const levels = [...(this.tree?.nodes.values() ?? [])].filter((node) => node.level === "database" || node.level === "schema");
    if (levels.length <= 12) {
      this.open = new Set([...this.open, ...levels.map((node) => node.id)]);
    }
    this.reveal(this.view.subject);
    this.changed();
    this.follow();
  }

  /** Read everything, trying again until the session answers. False when the sign-in is over. */
  private async catchUp(signedOut: string): Promise<boolean> {
    for (let attempt = 0; this.signedOut === null && !this.closed; attempt += 1) {
      try {
        await this.loadAccess();
        await this.loadFeatures();
        await this.loadChanges();
        await this.loadAll();
        this.counts += 1; // What the page missed may have been about anything.
        return true;
      } catch (error) {
        if (signInOver(error)) {
          this.signOutHere(signedOut);
          return false;
        }
        if (this.stream === null && !this.closed) {
          this.connection = "reconnecting";
        }
        this.changed();
        await sleep(retryDelay(attempt));
      }
    }
    return false;
  }

  private rebuild(): void {
    const summaries = [...this.summaries.values()].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
    this.tree = buildTree(summaries, this.survey?.table_parts ?? 2, Object.fromEntries(this.covered));
  }

  async loadAll(): Promise<void> {
    const { survey, subjects, covered } = await readAll(get);
    this.survey = survey;
    this.seq = Math.max(this.seq, survey.seq);
    this.summaries = new Map(subjects.map((summary) => [summary.key, summary]));
    this.covered = new Map(Object.entries(covered));
    for (const key of this.details.keys()) {
      this.outdated.add(key);
    }
    this.rebuild();
    await this.followRename();
    this.watchPass();
    this.changed();
  }

  /**
   * A subject renamed since somebody wrote the address: the view follows it to
   * its new key. The survey's log says where it went, so nothing is asked of
   * the session by a name that only the address gave.
   */
  private async followRename(): Promise<void> {
    const viewed = this.view.subject;
    if (viewed === null || this.tree === null || this.tree.nodes.has(viewed)) {
      return;
    }
    const events = await readLog(get).catch(() => []);
    const now = renamedTo(events, viewed);
    if (this.view.subject === viewed && this.tree.nodes.has(now)) {
      this.view = { ...this.view, subject: now };
      this.writeHash();
    }
  }

  async loadFeatures(): Promise<void> {
    const [hooks, policies] = await Promise.all([
      optional<{ hooks: Hook[] }>(get, "hooks"),
      optional<{ policies: Policy[] }>(get, "policies"),
    ]);
    this.hooks = hooks?.hooks ?? null;
    this.policies = policies?.policies ?? null;
  }

  async loadAccess(): Promise<void> {
    [this.me, this.access, this.budgets] = await Promise.all([get<Me>("me"), get<Access>("access"), get<Budgets>("budgets")]);
  }

  async loadChanges(): Promise<void> {
    this.changes = (await get<{ changes: Change[] }>(`changes${this.everyone ? "?everyone=true" : ""}`)).changes;
  }

  /** List everyone's changes, as an owner may, or the person's own. */
  async showEveryone(everyone: boolean): Promise<void> {
    this.everyone = everyone;
    try {
      await this.loadChanges();
    } catch (error) {
      this.failed(error, "Couldn't read the changes");
    }
    this.changed();
  }

  /** The person agreed to see real values until the page loads again. */
  consent(): void {
    this.consented = true;
  }

  private remember(detail: Detail): void {
    this.summaries.set(detail.key, summaryOf(detail));
    if (detail.covered) {
      this.covered.set(detail.key, detail.covered);
    } else {
      this.covered.delete(detail.key);
    }
  }

  async refresh(keys: string[]): Promise<void> {
    for (const [key, detail] of await readDetails(get, keys)) {
      if (detail === null) {
        this.summaries.delete(key);
        this.details.delete(key);
      } else {
        if (this.details.has(detail.key)) {
          this.details.set(detail.key, detail);
          this.outdated.delete(detail.key);
        }
        this.remember(detail);
      }
    }
    this.survey = await get<Survey>("survey");
    this.rebuild();
    this.watchPass();
  }

  /** Between the events a judge pass writes, and when it ends, ask how far it has got. */
  private watchPass(): void {
    if (this.passTimer !== null || this.closed || this.signedOut !== null || !passMoving(this.survey?.judge_pass)) {
      return;
    }
    this.passTimer = setTimeout(() => {
      this.passTimer = null;
      get<Survey>("survey")
        .then((survey) => {
          this.survey = survey;
          this.changed();
          this.watchPass();
        })
        .catch(() => undefined); // The event stream notices when the session has gone.
    }, 5000);
  }

  // Following the session

  private follow(): void {
    if (this.signedOut !== null || this.closed) {
      return;
    }
    // The page reconnects by itself rather than leave it to EventSource: a stream
    // also ends when its sign-in dies, and reconnecting then would loop on 401s.
    const source = new EventSource(`events/stream?since=${this.seq}`);
    this.stream = source;
    for (const type of EVENT_TYPES) {
      source.addEventListener(type, (message: MessageEvent<string>) => {
        const event = JSON.parse(message.data) as SurveyEvent;
        this.seq = Math.max(this.seq, event.seq);
        this.pending.push(event);
        this.schedule();
      });
    }
    source.addEventListener("claims", (message: MessageEvent<string>) => {
      if (this.survey !== null) {
        this.survey = { ...this.survey, claims: (JSON.parse(message.data) as Pick<Survey, "claims">).claims };
        this.changed();
      }
    });
    // A pull isn't an event of the survey either.
    source.addEventListener("pulled", (message: MessageEvent<string>) => {
      if (this.survey !== null) {
        this.survey = { ...this.survey, pulled: (JSON.parse(message.data) as Pick<Survey, "pulled">).pulled };
        this.changed();
      }
    });
    source.addEventListener("open", () => {
      const again = this.connection === "reconnecting";
      this.attempt = 0;
      this.connection = "live";
      this.changed();
      if (again) {
        // Claims and pulls carry no number to carry on from, so read what they are now.
        get<Survey>("survey")
          .then((survey) => {
            this.survey = survey;
            this.changed();
          })
          .catch(() => undefined); // The stream notices when the session has gone.
      }
    });
    source.addEventListener("error", () => {
      source.close();
      if (this.stream === source) {
        this.stream = null;
        void this.streamFailed();
      }
    });
  }

  private schedule(): void {
    this.timer ??= setTimeout(() => {
      this.timer = null;
      const batch = this.pending;
      this.pending = [];
      this.working = this.working.then(() => this.guarded(() => this.apply(batch))).catch(async () => {
        // The stream won't send these events again, so read everything instead.
        await this.catchUp(SIGN_IN_ENDED);
      });
    }, 250);
  }

  private async apply(batch: SurveyEvent[]): Promise<void> {
    this.closed ||= batch.some((event) => event.type === "session.closed");
    if (this.log !== null) {
      const known = new Set(this.log.slice(-2000).map((event) => event.seq));
      this.log.push(...batch.filter((event) => !known.has(event.seq)));
      if (this.references !== null) {
        this.references = referencesIn(this.log);
      }
    }
    for (const event of batch) {
      if (event.type === "inquiry.ended" && typeof event.inquiry === "number") {
        this.ended.add(event.inquiry);
        this.asked.get(event.inquiry)?.();
      }
    }
    const { keys, everything } = touched(batch);
    const before = batch.map((event) => this.channelsOf(event.subject));
    await (everything ? this.loadAll() : this.refresh(keys));
    if (batch.some((event, at) => movesEstimate(event, new Set([...(before[at] ?? []), ...this.channelsOf(event.subject)])))) {
      this.counts += 1;
    }
    if (batch.some((event) => ACCESS_EVENTS.has(event.type))) {
      await this.loadAccess();
    }
    if (batch.some((event) => event.type.startsWith("code.") || event.type === "spec.rendered" || event.subject?.startsWith("policy/"))) {
      await this.loadFeatures();
    }
    if (batch.some((event) => event.type.startsWith("decision."))) {
      await this.loadChanges();
    }
    this.changed();
  }

  /** The channels a subject has decisions or proposals on. */
  private channelsOf(key: string | null | undefined): string[] {
    return (typeof key === "string" ? this.summaries.get(key)?.live ?? [] : []).map((brief) => brief.channel);
  }

  private async streamFailed(): Promise<void> {
    if (this.signedOut !== null) {
      return;
    }
    this.connection = "reconnecting";
    this.changed();
    let probe: Probe = "ok";
    try {
      await get<Me>("me");
    } catch (error) {
      probe = error instanceof ApiError && error.status === 401 ? "unauthorized" : "unreachable";
    }
    this.closed ||= this.pending.some((event) => event.type === "session.closed");
    const next = afterStreamError(probe, this.closed);
    if (next === "signed-out") {
      this.signOutHere(SIGN_IN_ENDED);
    } else if (next === "stop") {
      this.connection = "lost";
      this.changed();
    } else {
      setTimeout(() => this.follow(), retryDelay(this.attempt));
      this.attempt += 1;
    }
  }

  /** Any request the session answers 401 ends the page's sign-in. */
  private async guarded(work: () => Promise<void>): Promise<void> {
    try {
      await work();
    } catch (error) {
      if (!signInOver(error)) {
        throw error;
      }
      this.signOutHere(SIGN_IN_ENDED);
    }
  }

  /** Read again what a write or a refusal is about. The write stands whether or not this works. */
  private async after(work: () => Promise<void>): Promise<void> {
    try {
      await this.guarded(work);
    } catch {
      this.notify("warn", "The session took it, but the page couldn't read what changed. It tries again.");
      void this.catchUp(SIGN_IN_ENDED);
    }
  }

  private signOutHere(why: string): void {
    this.signedOut = why;
    this.consented = false;
    this.stream?.close();
    this.stream = null;
    this.connection = "lost";
    this.changed();
  }

  async signOut(): Promise<void> {
    try {
      await post("sign-out", {});
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 401)) {
        this.failed(error, "Couldn't sign out");
        return;
      }
    }
    this.signOutHere("You signed out. This browser no longer holds a sign-in for the session.");
  }

  // Writing

  /**
   * Send a write about `key` with the version of it the person saw, read what
   * it touched again and say what it did, with an Undo when the session can
   * take it back. False when the session refused, which the page then says.
   */
  async write(path: string, body: object, key: string | null, done: string | null, options: { undo?: boolean; refused?: (message: string) => void } = {}): Promise<boolean> {
    let answer: Written;
    try {
      answer = await post<Written>(path, { ...body, if_version: this.versionOf(key) });
    } catch (error) {
      if (refusedAs(error, "stale_version") && key !== null) {
        await this.refresh([key]).catch(() => undefined); // The event stream brings the change too.
      }
      if (options.refused !== undefined && refusedAs(error, "refused")) {
        options.refused(error.message);
      } else {
        this.failed(error, done === null ? "The session refused that" : "That wasn't saved");
      }
      return false;
    }
    if (done !== null) {
      this.notify("done", done);
    }
    await this.after(async () => {
      await this.refresh(key === null ? [] : [answer.event?.subject ?? key]);
      await this.loadChanges();
      const seq = answer.event?.seq;
      const change = options.undo === false || seq === undefined ? undefined : this.changes.find((each) => each.can_undo && each.events.includes(seq));
      if (done !== null && change !== undefined) {
        this.notify("done", done, { undo: change.id });
      }
    });
    this.changed();
    return true;
  }

  async undo(id: number): Promise<void> {
    const change = this.changes.find((each) => each.id === id);
    try {
      await post(`changes/${id}/undo`, { if_version: this.versionOf(change?.kind === "batch" ? null : change?.subject ?? null) });
    } catch (error) {
      this.failed(error, "Couldn't undo it");
      return;
    }
    this.notify("done", change === undefined ? "Undone." : `Undone: ${describeChange(change).text}`);
    await this.after(async () => {
      if (change === undefined || change.kind === "batch" || change.subject.startsWith("policy/") || change.subject.startsWith("pattern/")) {
        await this.loadAll();
      } else {
        await this.refresh([change.subject]);
      }
      await this.loadChanges();
    });
    this.changed();
  }

  /**
   * Ask the session an inquiry and wait for its answer, which arrives as an
   * event. An inquiry reads the source or asks the judge, inside the
   * session. Throws what went wrong, in words.
   */
  async inquire(key: string, body: object, why: string): Promise<Answer> {
    const send = (): Promise<{ event: { seq: number } }> => post("inquiries", { subject: key, reasoning: why, ...body, if_version: this.versionOf(key) });
    let asked: { event: { seq: number } };
    try {
      asked = await send();
    } catch (error) {
      if (!refusedAs(error, "stale_version")) {
        throw error;
      }
      await this.refresh([key]);
      asked = await send();
    }
    const id = asked.event.seq;
    if (!this.ended.has(id)) {
      await new Promise<void>((resolve) => this.asked.set(id, resolve));
      this.asked.delete(id);
    }
    const inquiry = await get<Inquiry>(`inquiries/${id}`);
    if (inquiry.status !== "answered") {
      throw new Error(inquiry.error ?? `the inquiry was ${inquiry.status}`);
    }
    const detail = await this.readDetail(inquiry.subject);
    if (detail === null) {
      throw new Error(`${inquiry.subject} is no longer in the survey`);
    }
    this.remember(detail); // the next write needs the version the answer left
    return { detail, facts: detail.facts.filter((fact) => inquiry.facts.includes(fact.id)) };
  }

  /** Read everything again after a write that touched many subjects. */
  async reload(): Promise<void> {
    await this.after(async () => {
      await this.loadAll();
      await this.loadFeatures();
      await this.loadChanges();
    });
    this.changed();
  }

  /** Note whether a source answered a preview, for the status bar. */
  sourceAnswered(error: unknown = null): void {
    this.sourceDown = refusedAs(error, "source_unreachable");
    this.changed();
  }
}

export const StoreContext = createContext<Store | null>(null);

/** The session, as it is now: the component renders again whenever it changes. */
export function useStore(): Store {
  const store = useContext(StoreContext);
  if (store === null) {
    throw new Error("no store above this component");
  }
  useSyncExternalStore(store.subscribe, store.snapshot);
  return store;
}

/**
 * Whether somebody decided or suggested something on a subject since a form
 * on it opened. The session would take a save all the same, since the page
 * follows every change and sends the newest version, so the form has to stop.
 */
export function useSeen(key: string, channels: readonly string[]): { moved: boolean; keep: () => void } {
  const store = useStore();
  const now = standing(store.summaryOf(key), channels);
  const [seen, setSeen] = useState(now);
  return { moved: seen !== now, keep: () => setSeen(standing(store.summaryOf(key), channels)) };
}
