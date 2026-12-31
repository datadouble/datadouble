/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

// The shapes the session's API answers with, as docs/using/refine-api.md documents them.

export type Role = "contributor" | "decider" | "owner";
export type Disposition = "keep" | "structure_only" | "exclude";
export type Method = "fake" | "hash" | "scrub" | "null" | "fixed" | "format_preserving" | "expression" | "keep_real" | "public_data" | "false_alarm" | "shorten";
export type ChannelName = "disposition" | "handling" | "relations" | "sizes" | "policy" | "time";

export interface Actor {
  id: string;
  kind: string;
  sponsor?: string | null;
  model?: string | null;
}

export interface Rule {
  faker?: string;
  locale?: string | null;
  unique?: boolean;
  hash?: { length?: number };
  scrub?: string[];
  /** By itself, or beside `scrub`, which cleans the text before it is cut. Alone it anonymizes nothing. */
  shorten?: { characters: number } | null;
  null?: Record<string, never>;
  fixed?: string | number | boolean | null;
  format_preserving?: { luhn?: boolean };
  expression?: string;
  where?: string | null;
}

export interface HandlingChoice {
  channel: "handling";
  method: Method;
  rule?: Rule | null;
  where?: string | null;
}
export interface DispositionChoice {
  channel: "disposition";
  disposition: Disposition;
}
export interface RelationsChoice {
  channel: "relations";
  parent?: string | null;
  when?: string | null;
  /** The columns a polymorphic column refers to, given instead of `parent` and `when`. */
  parents?: { parent: string; when: string }[];
}
export interface TimeChoice {
  channel: "time";
  column?: string | null;
}
export interface SizesChoice {
  channel: "sizes";
  extends?: string | null;
  seeds?: Record<string, string>;
  follow?: string[];
  /** What to do where the copy lacks the row a reference names, by the reference: `null`, `stub` or `drop`. */
  on_missing?: Record<string, string>;
}
export interface PolicyChoice {
  channel: "policy";
  statement: string;
  selector: { subjects?: string[]; columns?: string[]; verdicts?: string[] };
  decides: HandlingChoice | DispositionChoice;
}
export type Choice = HandlingChoice | DispositionChoice | RelationsChoice | TimeChoice | SizesChoice | PolicyChoice;

export interface Brief {
  id: number;
  channel: string;
  status: string;
  choice: Choice;
  by: Actor;
  at: string;
  reviewed?: boolean;
  review: string | null;
  stale: boolean;
}

export interface Coverage {
  key?: string;
  glob: string;
  disposition: Disposition;
  decision?: number;
}

export interface HookLabel {
  file: string;
  stage: string;
  number: number;
  name: string | null;
  label: string;
}

export interface Summary {
  key: string;
  kind: string;
  parent: string | null;
  version: number;
  fact_count: number;
  current: Record<string, number>;
  proposed: number[];
  stale: number[];
  unreviewed: number[];
  adopted: number[];
  questions: number[];
  choosing?: number;
  inquiries: number[];
  unresolved: boolean;
  judged: string | null;
  /** Whether every value the session read of it was empty. */
  /** How many values were read, when every one was empty; otherwise 0. */
  empty?: number;
  rewritten_by?: HookLabel[];
  source?: string | null;
  live: Brief[];
  locks?: number[];
}

export type Fact =
  | { fact: "count"; rows: number; condition?: string | null; estimated?: boolean }
  | { fact: "volume"; rows?: number | null; bytes?: number | null; written?: string | null }
  | StructureFact
  | { fact: "shape"; sampled: number; nulls: number; classes?: Record<string, number>; signals?: Record<string, number>; prose?: number; blank?: number }
  | { fact: "distinct"; sampled: number; distinct: number }
  | VerdictFact
  | { fact: "label"; kind: string; checked: number; hits: number; max_score: number; model: string }
  | ExampleFact
  | ReferenceFact
  | TieFact
  | TimeFact
  | CoreFact
  | { fact: "seed"; table: string; column: string; days: number; estimated?: boolean; selected: number; rows: number; bytes: number }
  | CodeUseFact
  | LogFact
  | { fact: "rule_trial"; tried: number; changed: number; errors?: Record<string, number>; left?: Record<string, number> };

export interface StructureFact {
  fact: "structure";
  kind: string;
  type: string;
  nullable: boolean;
}
export interface VerdictFact {
  fact: "verdict";
  kind: string;
  confidence: number;
  agreed: number;
  calls: number;
  model: string;
  reason?: string | null;
  /** Whether the judge also weighed a note on how the application uses it. */
  usage?: boolean;
}
export interface ExampleFact {
  fact: "example";
  kind: string;
  example: string;
  model: string;
  checked?: number;
  rejected?: number;
}
export interface ReferenceFact {
  fact: "reference";
  parent: string;
  checked: number;
  matched: number;
  declared?: boolean;
  composite?: boolean;
}
/** What a row is to the row its column refers to. */
export interface TieFact {
  fact: "tie";
  parent: string;
  tie: "part" | "record" | "mention" | "none";
  model?: string | null;
  reason?: string | null;
}
export interface TimeFact {
  fact: "time";
  column: string;
  indexed?: boolean;
  named?: boolean;
  newest?: string | null;
}
export interface CoreFact {
  fact: "core";
  role: string;
  rank?: number | null;
  tables: number;
  rows: number;
  share?: number;
  referenced_by?: number;
}
/** Why a table looks like a log that long text fills, and what shortening the text saves. */
export interface LogFact {
  fact: "log";
  rows: number;
  bytes: number;
  sampled: number;
  /** The long columns' share of the table's bytes, 0 to 1. */
  share: number;
  /** The characters each shortened value would keep. */
  kept: number;
  columns: { column: string; characters: number; saving?: number; documents?: boolean }[];
  named?: boolean;
  time?: string | null;
  referenced_by?: string[];
  judged?: boolean | null;
}
export interface CodeUseFact {
  fact: "code_use";
  code: string;
  path: string;
  line?: number | null;
  use: string;
}

export interface FactRecord<F extends { fact?: string } = Fact> {
  id: number;
  subject?: string;
  contradicted?: unknown;
  fact: F;
}

export interface Evidence {
  event?: number;
  code?: string;
  path?: string;
  line?: number | null;
  scan?: string;
  found?: number | null;
  hook?: string;
}

export interface Decision {
  id: number;
  subject: string;
  channel: string;
  status: string;
  choice: Choice;
  proposed_by: Actor;
  decided_by: Actor | null;
  supporters?: Actor[];
  reasoning: string | null;
  evidence: Evidence[];
  rests_on?: number[];
  stale: number[];
  review: string | null;
}

export interface Question {
  id: number;
  status: string;
  question: string;
  asked_by: Actor;
  to?: string | null;
  choices?: Choice[];
  answer?: string | null;
  answered_by?: Actor | null;
}

/** An event of the survey's log. Its other fields depend on its type. */
export interface SurveyEvent {
  seq: number;
  type: string;
  at: string;
  actor: Actor;
  subject?: string | null;
  reasoning?: string | null;
  /** The fact observed, or the number of the fact an event is about. */
  fact?: Fact | number;
  choice?: Choice;
  decision?: number;
  question?: string | number;
  answer?: string;
  old?: string;
  /** Which command opened the session, in `session.opened`. */
  mode?: string;
  outcome?: string;
  /** The kind of inquiry asked, or the number of the one that ended. */
  inquiry?: number | string;
  facts?: number[];
  batch?: { scope: string; filter?: string | null } | null;
}

export interface Inquiry {
  id: number;
  subject: string;
  status: string;
  error?: string | null;
  facts: number[];
}

export interface Claim {
  subject: string;
  actor: Actor;
  note?: string | null;
  expires_at: string;
}

export interface Detail extends Omit<Summary, "questions" | "inquiries"> {
  events: SurveyEvent[];
  facts: FactRecord[];
  decisions: Decision[];
  questions: Question[];
  inquiries: Inquiry[];
  covered?: Coverage | null;
  claim?: Claim | null;
}

export interface JudgePass {
  state: string;
  model: string | null;
  tables: number;
  judged: number;
  columns: number;
  columns_judged: number;
  failed: number;
  errors: string[];
}

export interface Source {
  name: string;
  variables: { name: string; set: boolean }[];
}

export interface Survey {
  pipeline: string;
  table_parts: number;
  seq: number;
  version: number;
  session: { opened: number; owner: string; mode?: string; at: string } | null;
  closed: boolean;
  claims?: Claim[];
  judge_pass?: JudgePass | null;
  pulled?: { at: string; seq: number; by: string } | null;
  sources?: Source[];
  restart_help?: boolean;
  /** Open questions about the survey as a whole. */
  questions?: Question[];
}

export interface RoleGrant {
  id: number;
  holder: string;
  role: Role;
  within: string[];
  by: Actor;
  revoked?: unknown;
}
export interface AgentGrant {
  id: number;
  agent: string;
  accept: string[];
  lock: boolean;
  /** Until when it may read real rows; null when it never could, or a session has closed since. */
  rows_until?: string | null;
  within: string[];
  revoked?: unknown;
}
export interface Lock {
  id: number;
  subject: string | null;
  decision?: number | null;
  policy?: string | null;
  by: Actor;
  agents: boolean;
  reasoning: string;
  lifted?: unknown;
}
export interface Me {
  actor: Actor;
  role: Role;
  granted?: { roles?: RoleGrant[] } | null;
}
export interface Access {
  roles: RoleGrant[];
  agents: AgentGrant[];
  locks: Lock[];
}
export interface Budget {
  inquiries?: number | null;
  rows?: number | null;
  judge_calls?: number | null;
}
export interface Budgets {
  default: Budget | null;
  actors: { actor: string; budget: Budget | null; from: string; used: Budget; over?: { limit: string } | null }[];
}

export interface Change {
  id: number;
  kind: string;
  subject: string;
  choice: Choice;
  before: string | null;
  replaced: { choice: Choice } | null;
  at: string;
  actor: Actor;
  events: number[];
  can_undo: boolean;
  why_not?: string | null;
  undone_by?: number | null;
  batch?: { accepted: number; confirmed: number; kept: number; filter?: string | null };
}

export interface HookProposal {
  state: string;
  subject: string;
  statement: string;
  choice: Choice;
  refused?: string | null;
}
export interface Hook {
  file: string;
  stage: string;
  number: number;
  name: string | null;
  sql: string;
  rewrites?: string[];
  rewritten?: string[] | null;
  check?: string;
  undeclared?: string[];
  judge?: { state: string; model: string; columns?: string[] } | null;
  proposals?: HookProposal[];
}

export interface Policy {
  id: number;
  subject: string;
  status: string;
  choice: PolicyChoice;
  matches?: string[];
  held?: string[];
  decided?: string[];
}

export interface CoreWindow {
  days: number;
  condition: string;
  selected: number | null;
  rows: number | null;
  bytes: number | null;
  name: string;
  choice: Omit<SizesChoice, "channel">;
  described: string;
}
export interface Way {
  root: string;
  seeding: string;
  table: string;
  column: string;
  follow: string[];
  windows: CoreWindow[];
}
export interface RankedTable extends Omit<CoreFact, "fact"> {
  table: string;
}
export interface Core {
  ranking: RankedTable[];
  ways: Way[];
}

/** One thing that gives a table rows in a size (`POST /sizes/estimate`). */
export interface SizeReason {
  why: "whole" | "condition" | "parent" | "child" | "unselected" | "empty" | "left_out";
  rows: number | null;
  parent: string | null;
  child: string | null;
}
/** One table of a size's estimate. */
export interface TableInSize {
  table: string;
  rows: number | null;
  bytes: number | null;
  share: number | null;
  full_rows: number | null;
  full_bytes: number | null;
  certainty: "counted" | "estimated" | "guess" | "unknown";
  why: SizeReason["why"];
  reasons: SizeReason[];
  condition: string | null;
  basis: string | null;
  needs_fallback: string[];
  /** The columns whose missing parents leave some of its rows out. */
  dropped: string[];
  /** Its columns whose shortening `bytes` counts, and those it counts at full length. */
  shortened: string[];
  unmeasured: string[];
}
/** One reference a size decides about, and what its setting adds or would add. */
export interface ReferenceInSize {
  /** As a size's `follow` and its `on_missing` write it. */
  follow: string;
  on_missing: string;
  parent: string;
  child: string;
  setting: "follow" | "fallback" | "left_out";
  tie: TieFact["tie"] | null;
  reason: string | null;
  fact: number | null;
  rows: number | null;
  bytes: number | null;
}
export interface SizeEstimate {
  size: string | null;
  seq: number;
  rows: number;
  bytes: number;
  full_rows: number;
  full_bytes: number;
  unknown: string[];
  unselected: string;
  problems: string[];
  tables: TableInSize[];
  more: number;
  /** Only when asked for: every reference the size follows down, then what the first 60 settings do. */
  follow?: string[];
  references?: ReferenceInSize[];
}

export interface MatchedTable {
  table: string;
  written: string | null;
  disposition: string | null;
  covered: unknown;
}
export interface PatternMatch {
  tables: MatchedTable[];
  kept_by_name: string[];
}

export interface Cell {
  value?: string | null;
  stand_in?: boolean;
  withheld?: unknown;
  error?: string;
  before?: Cell;
}
export interface PreviewColumn {
  name: string;
  type: string;
  method?: Method | null;
  rule: string;
  proposed?: boolean;
  generated?: boolean;
}
export interface PreviewRow {
  row: number;
  omitted?: boolean;
  cells: Cell[];
}
export interface PreviewAnswer {
  sample: string;
  sampled: number;
  columns: PreviewColumn[];
  rows: PreviewRow[];
  next: number | null;
  disposition: Disposition | null;
  real_preview: boolean;
}

export interface BatchSide {
  count: number;
  kinds: Record<string, number>;
  keeps_real: number;
}
export interface BatchPlan {
  scope: string;
  filter: string | null;
  confirm: string | null;
  digest: string;
  skipped: { subject: string; why: string; reason: string }[];
  proposals: BatchSide;
  unreviewed: BatchSide;
}
