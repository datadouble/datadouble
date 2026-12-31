/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type {
  Actor,
  Budget,
  Change,
  Choice,
  Claim,
  CoreFact,
  Decision,
  Detail,
  Evidence,
  ExampleFact,
  Fact,
  FactRecord,
  HandlingChoice,
  JudgePass,
  LogFact,
  Question,
  Role,
  Rule,
  SurveyEvent,
  TimeFact,
  VerdictFact,
} from "../api/types.ts";
import { RANK } from "./keys.ts";
import { ACTIONS_OF_KIND, sameChoice } from "./handling.ts";

// What the page says about the survey, in the page's own words
// (docs/refine-ui.md#words). Nothing here is sent to the session.

/** Words for something the survey numbered, with the number kept for a tooltip. */
export interface Traced {
  text: string;
  title: string;
}

export interface Context {
  events: Map<number, SurveyEvent>;
  facts: Map<number, FactRecord>;
  decisions: Map<number, Decision>;
}

export type DecisionAction = "accept" | "reject" | "confirm";

const FAKER_WORDS: Record<string, string> = {
  first_name: "First name",
  last_name: "Last name",
  name: "Full name",
  email: "Email address",
  user_name: "User name",
  phone_number: "Phone number",
  street_address: "Street address",
  city: "City",
  postcode: "Postcode",
  company: "Company",
  ipv4: "IP address",
  url: "Web address",
  text: "Text",
  date_of_birth: "Date of birth",
  national_id: "National ID",
  iban: "Bank account (IBAN)",
  credit_card: "Card number",
};

/** A kind of fake, by the spec's `faker` name, in plain words. */
export function fakerWords(faker: string): string {
  return FAKER_WORDS[faker] ?? sentence(faker);
}

/** The same inside a sentence: "email address", but "IP address". */
export function fakeOf(faker: string): string {
  return fakerWords(faker).replace(/^[A-Z](?![A-Z])/, (first) => first.toLowerCase());
}

/** A name such as `phone_number` as words with a capital: "Phone number". */
export function sentence(name: string): string {
  return capital(name.replaceAll("_", " "));
}

/** Text with its first letter a capital. */
export function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** What a method leaves in the copy, in a word or two. */
export function methodWords(method: string): string {
  return ACTIONS_OF_KIND[method] ?? sentence(method);
}

export const DISPOSITION_WORDS = { keep: "Copy with rows", structure_only: "Copy empty", exclude: "Don't copy" } as const;

/** A rule's setting that tells it from another of its method, or null. */
export function ruleDetail(rule: Rule | null | undefined, where: string | null | undefined): string | null {
  if (!rule) {
    return null;
  }
  if (typeof rule.faker === "string") {
    return `${fakeOf(rule.faker)}${rule.unique ? ", every value different" : ""}`;
  }
  if (Object.hasOwn(rule, "fixed")) {
    return JSON.stringify(rule.fixed);
  }
  if (Array.isArray(rule.scrub)) {
    const kinds = rule.scrub.map((kind) => kind.replaceAll("_", " ")).join(", ");
    return rule.shorten ? `${kinds}, then ${firstCharacters(rule.shorten.characters)}` : kinds;
  }
  if (rule.shorten) {
    return firstCharacters(rule.shorten.characters);
  }
  if (typeof rule.expression === "string") {
    const condition = where ?? rule.where;
    return `${rule.expression}${condition ? ` where ${condition}` : ""}`;
  }
  return null;
}

function firstCharacters(count: number): string {
  return `first ${plural(count, "character")}`;
}

/** A decision's choice in a few words, such as "Fake (email address)", or "Fake" unless `whole`. */
export function describeChoice(choice: Choice, whole = true): string {
  switch (choice.channel) {
    case "disposition":
      return DISPOSITION_WORDS[choice.disposition];
    case "handling": {
      const detail = whole ? ruleDetail(choice.rule, choice.where) : null;
      return detail === null ? methodWords(choice.method) : `${methodWords(choice.method)} (${detail})`;
    }
    case "relations":
      return choice.parents?.length
        ? `refers to ${choice.parents.map((each) => `${each.parent} when ${each.when}`).join(", or ")}`
        : choice.parent
          ? `refers to ${choice.parent}${choice.when ? ` when ${choice.when}` : ""}`
          : "refers to nothing";
    case "time":
      return choice.column ? `time column ${choice.column}` : "no time column";
    case "sizes": {
      const seeds = Object.keys(choice.seeds ?? {}).length;
      const edges = (choice.follow ?? []).length;
      const cleared = Object.keys(choice.on_missing ?? {}).length;
      return [
        `starts from ${plural(seeds, "table")}`,
        choice.extends ? `built on ${choice.extends}` : null,
        edges > 0 ? `follows ${plural(edges, "reference")}` : null,
        cleared > 0 ? `has a fallback for ${plural(cleared, "reference")}` : null,
      ].filter(Boolean).join(", ");
    }
    case "policy":
      return choice.statement;
  }
}

const FAKE_EXAMPLES: Record<string, string> = {
  first_name: "Nora",
  last_name: "Field",
  name: "Nora Field",
  email: "nora.field@example.com",
  user_name: "nfield42",
  phone_number: "202-555-0143",
  street_address: "18 Alder Street",
  city: "Fairview",
  postcode: "04970",
  company: "Alder and Field",
  ipv4: "203.0.113.24",
  url: "https://example.com/nora",
  text: "Lake morning paper.",
  date_of_birth: "1984-03-12",
  national_id: "900-12-3456",
  iban: "GB33 BUKB 2020 1555 5555 55",
  credit_card: "4111 1111 1111 1111",
};

/** A value of the kind a rule makes, invented here: it comes from no source. Null when the rule keeps or computes values. */
export function exampleOf(choice: HandlingChoice): string | null {
  switch (choice.method) {
    case "fake":
      return FAKE_EXAMPLES[choice.rule?.faker ?? ""] ?? null;
    case "hash":
      return "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08".slice(0, choice.rule?.hash?.length ?? 16);
    case "null":
      return "empty";
    case "fixed":
      return choice.rule?.fixed === null || choice.rule?.fixed === undefined ? "empty" : String(choice.rule.fixed);
    case "scrub":
      return "Call 202-555-0143 after 5";
    default:
      return null;
  }
}

/** A count with its noun: "1 column", "3 columns". */
export function plural(n: number, noun: string, many = `${noun}s`): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? noun : many}`;
}

/** What the judge read in a column, as Rules says it. */
export function describeJudged(kind: string | null, empty = false): string {
  if (kind === null) {
    return empty ? "Empty" : "Not read yet";
  }
  return CLEARED_WORDS[kind] ?? OPEN_WORDS[kind] ?? `Likely ${JUDGED_WORDS[kind] ?? kind.replaceAll("_", " ")}`;
}

/** The kinds that say real values can stay, as Rules says them. */
const CLEARED_WORDS: Record<string, string> = {
  none: "No signs",
  public_text: "Published text",
  generated: "Made by software",
};

/** The kinds that leave a column to a person, as Rules says them. */
const OPEN_WORDS: Record<string, string> = {
  user_text: "Text users published",
  unclear: "Can't tell",
};

/** Whether the judge's reading says real values can stay. */
export function cleared(kind: string | null): boolean {
  return kind !== null && kind in CLEARED_WORDS;
}

const JUDGED_WORDS: Record<string, string> = {
  person: "name",
  payment_card: "card number",
  national_id: "national ID",
  ip_address: "IP address",
  public_text: "published text",
  user_text: "text users published",
};

/** The same, inside a sentence: "judge read a name". */
export function judgedNoun(kind: string): string {
  if (kind === "unclear") {
    return "something it can't tell";
  }
  if (kind === "generated") {
    return "values software makes";
  }
  const word = JUDGED_WORDS[kind] ?? kind.replaceAll("_", " ");
  return / text$|^text /.test(word) ? word : `${/^[aeiouAEI]/.test(word) ? "an" : "a"} ${word}`;
}

/** A number of bytes as a person reads it. */
export function bytesWords(bytes: number): string {
  const units = ["bytes", "kB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${unit === 0 ? value : value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

/** What the survey found out, as counts and shapes, which is the only form the session keeps. */
export function describeFact(fact: Fact): string {
  switch (fact.fact) {
    case "count":
      return `${fact.estimated ? "about " : ""}${plural(fact.rows, "row")}${fact.condition ? ` where ${fact.condition}` : ""}`;
    case "volume":
      return [typeof fact.rows === "number" ? plural(fact.rows, "row") : null, typeof fact.bytes === "number" ? bytesWords(fact.bytes) : null].filter(Boolean).join(", ") || "size not known";
    case "structure":
      return `${fact.type}, ${fact.nullable ? "can be empty" : "required"}`;
    case "shape": {
      const signals = Object.keys(fact.signals ?? {}).length > 0 ? `; the scan found ${counted(fact.signals)}` : "";
      return `${plural(fact.sampled, "value")} sampled, ${fact.nulls + (fact.blank ?? 0)} empty${signals}`;
    }
    case "distinct":
      return `${fact.distinct} different of ${fact.sampled} sampled`;
    case "verdict":
      return `the judge read ${fact.kind === "none" ? "nothing personal" : judgedNoun(fact.kind)}${fact.reason ? `: ${fact.reason}` : ""}`;
    case "label":
      return `a detector found ${fact.kind.replaceAll("_", " ")} in ${fact.hits} of ${fact.checked}`;
    case "example":
      return `synthetic example: ${fact.example} ${describeCheck(fact)}`;
    case "reference":
      return fact.declared && fact.checked === 0 ? `declared reference to ${fact.parent}` : `${fact.matched} of ${fact.checked} values match ${fact.parent}${fact.declared ? " (declared)" : ""}`;
    case "tie":
      return `${{ part: "each row is part of", record: "each row is a record about", mention: "each row only names", none: "it isn't a reference to" }[fact.tie]} ${fact.parent}${fact.reason ? `: ${fact.reason}` : ""}`;
    case "time":
      return `time column ${fact.column}: ${timeReasons(fact)}`;
    case "core":
      return `${coreRole(fact)}, ${plural(fact.tables, "table")} below`;
    case "seed":
      return `${fact.days} days of ${fact.table} by ${fact.column}: ${fact.estimated ? "about " : ""}${plural(fact.selected, "row")}, ${plural(fact.rows, "row")} in all`;
    case "code_use":
      return `${fact.use} in ${fact.code} ${fact.path}${fact.line ? `:${fact.line}` : ""}`;
    case "log":
      return `${logReasons(fact)}, long text is ${Math.round(fact.share * 100)}% of ${bytesWords(fact.bytes)}, and keeping the first ${fact.kept} characters saves about ${bytesWords(logSaving(fact))}`;
    case "rule_trial":
      return describeTrial(fact);
  }
}

/** The signs that a table is a log, such as "named like a log, happened leads an index". */
export function logReasons(fact: LogFact): string {
  const referring = fact.referenced_by ?? [];
  return [
    fact.named ? "named like a log" : null,
    fact.time ? `${fact.time} leads an index` : null,
    referring.length === 0 ? "no table is known to refer to it" : null,
    fact.judged === true ? "the judge read it as a log" : null,
    fact.judged === false ? "the judge read it as something else" : null,
  ].filter((reason) => reason !== null).join(", ");
}

/** The bytes a copy saves when every column that can be cut keeps only its start. */
export function logSaving(fact: LogFact): number {
  return fact.columns.reduce((total, each) => total + (each.documents ? 0 : each.saving ?? 0), 0);
}

/** A table's newest live log fact, or null when it has none or the judge read the table as something else. */
export function logFact(facts: FactRecord[]): LogFact | null {
  let found: FactRecord<LogFact> | null = null;
  for (const record of facts) {
    if (!record.contradicted && record.fact.fact === "log" && (found === null || record.id > found.id)) {
      found = record as FactRecord<LogFact>;
    }
  }
  return found === null || found.fact.judged === false ? null : found.fact;
}

/** What Try on sample reports: what changed, what failed and why, and what the scan still finds. */
export function describeTrial(fact: Extract<Fact, { fact: "rule_trial" }>): string {
  const failed = Object.keys(fact.errors ?? {}).length > 0 ? `failed: ${counted(fact.errors)}` : "none failed";
  const left = Object.keys(fact.left ?? {}).length > 0 ? `the scan still finds ${counted(fact.left)}` : "the scan finds no personal data left";
  return `Changed ${fact.changed} of ${fact.tried} sampled values, ${failed}, and ${left}.`;
}

/** A table's place in the ranking of what sets a copy's size. */
export function coreRole(fact: Pick<CoreFact, "role">): string {
  return { root: "Core table", candidate: "Candidate", lookup: "Lookup" }[fact.role] ?? "Other";
}

/** A session's judge pass as the status bar says it, or null when it runs none. */
export function describePass(pass: JudgePass | null | undefined): string | null {
  if (pass === null || pass === undefined) {
    return null;
  }
  const done = `${pass.judged} of ${plural(pass.tables, "table")}, ${pass.columns_judged} of ${plural(pass.columns, "column")}`;
  const failed = pass.failed > 0 ? `, ${pass.failed} failed` : "";
  const latest = pass.errors.length > 0 ? `. Latest error: ${pass.errors.at(-1)}` : "";
  const judge = pass.model === null ? "with the detectors only, since the session has no judge model" : `with ${pass.model}`;
  const state = {
    starting: "The judge pass is starting",
    running: `The judge is reading ${judge}: ${done}`,
    "waiting for the judge": `Waiting for the judge model to come back: ${done}`,
    done: `The judge pass is done ${judge}: ${done}`,
    stopped: `The judge pass stopped: ${done}`,
    failed: `The judge pass failed, and tries again when the session restarts: ${done}`,
  }[pass.state] ?? `Judge pass: ${pass.state}`;
  return `${state}${failed}${latest}`;
}

/** Who else suggested a choice while it was open, as a sentence; null for nobody. */
export function describeSupporters(supporters: Actor[] | null | undefined): string | null {
  if (!supporters || supporters.length === 0) {
    return null;
  }
  return `Also suggested by ${listed(supporters.map(describeActor))}.`;
}

/** Names as a sentence lists them: "a, b and c". */
export function listed(names: string[]): string {
  return names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/** An event that only the survey, the judge or an agent makes while it looks for things, which History hides at first. */
export function isScan(event: SurveyEvent): boolean {
  return event.type.startsWith("fact.") || event.type.startsWith("inquiry.") || event.type === "decision.flagged_stale" || (event.type === "decision.proposed" && event.actor.kind !== "human");
}

/** Someone's name to start a line with: "The survey", but a person's name as it is. */
export function atStart(name: string): string {
  return /^(the|a|someone)\b/.test(name) ? capital(name) : name;
}

/** An event in plain words: who did what, with its number kept in `title`. */
export function describeEvent(event: SurveyEvent, context: Context | null = null): Traced {
  const who = atStart(shortActor(event.actor));
  const about = choiceOf(event.decision, context);
  const batch = event.batch ? ` with everything in ${event.batch.scope}` : "";
  const made = event.choice ? describeChoice(event.choice) : "something";
  const phrase: Record<string, string> = {
    "fact.observed": typeof event.fact === "object" ? `${who} found: ${describeFact(event.fact)}` : `${who} recorded something`,
    "fact.contradicted": `${who} marked an older finding as no longer true`,
    "fact.remapped": `${who} moved a finding to this name`,
    "subject.renamed": `${who} renamed it from ${event.old ?? "another name"}`,
    "decision.proposed": event.batch ? `${who} chose ${made}${batch}` : `${who} suggested ${made}`,
    "decision.supported": `${who} agreed with ${about}`,
    "decision.amended": `${who} changed a suggestion to ${made}`,
    "decision.accepted": `${who} accepted ${about}${batch}`,
    "decision.rejected": `${who} rejected ${about}`,
    "decision.superseded": `${who} took back ${about}`,
    "decision.flagged_stale": `${who} marked ${about} outdated`,
    "decision.confirmed": `${who} confirmed ${about}${batch}`,
    "decision.unconfirmed": `${who} took back confirming ${about}`,
    "decision.reopened": `${who} reopened ${about}`,
    "question.asked": `${who} asked: ${event.question ?? ""}`,
    "question.answered": `${who} answered: ${event.answer ?? ""}`,
    "question.withdrawn": `${who} withdrew a question`,
    "code.added": `${who} added the code base`,
    "code.updated": `${who} read the code base again`,
    "code.removed": `${who} removed the code base`,
    "inquiry.asked": `${who} asked the session to look into it`,
    "inquiry.ended": `The session finished looking: ${event.outcome ?? "ended"}`,
    "lock.placed": `${who} locked it`,
    "lock.lifted": `${who} lifted a lock`,
    "preview.viewed": `${who} looked at real rows`,
    "rows.read": `${who} read real rows`,
  };
  return { text: phrase[event.type] ?? `${who}: ${event.type.replace(".", " ")}`, title: `event ${event.seq}` };
}

/** A change in GET /changes, as My changes says it. */
export function describeChange(change: Change): { text: string; note: string } {
  const subject = change.subject;
  if (change.kind === "batch" && change.batch !== undefined) {
    const batch = change.batch;
    const parts = [
      batch.accepted ? `accepted ${plural(batch.accepted, "suggestion")}` : null,
      batch.confirmed ? `confirmed ${batch.confirmed}` : null,
      batch.kept ? `kept ${batch.kept} as they were` : null,
    ].filter((part) => part !== null);
    return { text: `${sentence(listed(parts))} in ${subject}${batch.filter ? ` (matching ${batch.filter})` : ""}`, note: "Undo takes back all of it" };
  }
  if (change.choice.channel === "policy") {
    const what = `the policy "${change.choice.statement}", which decides ${describeChoice(change.choice.decides)} on ${listed(change.choice.selector.subjects ?? change.choice.selector.columns ?? ["what the judge read"])}`;
    const verb = { change: "Made", accept: "Accepted", reject: "Rejected", supersede: "Stopped" }[change.kind] ?? sentence(change.kind);
    return { text: `${verb} ${what}`, note: "Undo leaves what it decided Outdated" };
  }
  const what = describeChoice(change.choice);
  const text = {
    change: `Set ${subject} to ${what}`,
    accept: `Accepted ${what} for ${subject}`,
    reject: `Rejected ${what} for ${subject}`,
    supersede: `Took back ${what} from ${subject}`,
    confirm: `Confirmed ${what} for ${subject}`,
  }[change.kind] ?? `${sentence(change.kind)} ${subject}: ${what}`;
  return { text, note: change.replaced ? `It was ${describeChoice(change.replaced.choice)}` : "" };
}

const BECAUSE: Record<string, string> = {
  person: "A person's name identifies them, so a synthetic name takes its place.",
  email: "An email address reaches a person, so a synthetic one takes its place.",
  phone_number: "A phone number reaches a person, so a synthetic one takes its place.",
  address: "An address locates a person, so a synthetic one takes its place.",
  national_id: "A national ID identifies a person, so a synthetic one of the same shape takes its place.",
  payment_card: "A card number is a payment secret, so a synthetic one takes its place.",
  date_of_birth: "A birth date helps identify a person, so a synthetic one takes its place.",
  ip_address: "An IP address can locate a person, so a synthetic one takes its place.",
  credential: "A credential must never be copied, so a hash replaces it. It keeps values distinct and can't be reversed.",
  free_text: "Free text can mention anyone, so the emails, phone numbers, names and addresses found in it are replaced.",
  public_text: "Anyone can already read it, so its real values can stay.",
  user_text: "Copies may show who said what, so a person decides whether it stays.",
  unclear: "A person decides, once they know how the application uses it.",
};

/** Why a handling is suggested: the judge's reading, and why that kind gets that handling. The numbers are in `title`. */
export function whySuggested(verdict: FactRecord<VerdictFact>): Traced {
  const fact = verdict.fact;
  const read = fact.kind === "unclear" ? "The judge couldn't tell what this holds" : fact.kind === "none" ? "The judge found nothing personal" : `The judge read this as ${judgedNoun(fact.kind)}`;
  const reason = fact.reason ? `: ${fact.reason.replace(/[.!?]?$/, ".")}` : ".";
  return {
    text: `${read}${reason}${fact.usage ? " It also weighed a note on how the application uses this." : ""} ${BECAUSE[fact.kind] ?? "It holds nothing personal, so its real values can stay."}`,
    title: `${fact.model}, ${Math.round(fact.confidence * 100)}% sure, ${fact.agreed} of ${fact.calls} calls agreed`,
  };
}

/** Who an actor is, in a word or two, for a row: a person or agent by id, the survey, the session, its judge. */
export function shortActor(actor: Actor): string {
  if (actor.kind === "session") {
    if (actor.model) {
      return "the judge";
    }
    return actor.id === "session/survey" ? "the survey" : "the session";
  }
  if (actor.kind === "unknown") {
    return "a hand edit";
  }
  return actor.id;
}

/**
 * An actor in plain words: a person by their name, an agent with the person
 * it acts for, the survey and the refine session by what they are, and
 * someone the survey can't name, such as a hand edit to a spec, as such.
 */
export function describeActor(actor: Actor): string {
  switch (actor.kind) {
    case "human":
      return actor.id;
    case "agent":
      return `the agent ${actor.id} acting for ${actor.sponsor}`;
    case "session": {
      const name = actor.id.replace(/^session\//, "");
      const what = ({ survey: "the survey", refine: "the refine session" } as Record<string, string>)[name] ?? `the ${name} session`;
      return actor.model ? `${what}'s judge` : what;
    }
    default:
      return "someone the survey can't name, such as a hand edit to the settings file";
  }
}

/** An ISO time as `YYYY-MM-DD HH:MM` in UTC, short enough for a row. */
export function shortTime(iso: string): string {
  const when = new Date(iso);
  if (Number.isNaN(when.getTime())) {
    return iso;
  }
  return when.toISOString().slice(0, 16).replace("T", " ");
}

function counted(map: Record<string, number> | null | undefined): string {
  return Object.entries(map ?? {})
    .map(([name, value]) => `${name} ${value}`)
    .join(", ");
}

/** How an example was checked against the values sampled from its subject, in words. */
export function describeCheck(fact: ExampleFact): string {
  const checked = fact.checked ?? 0;
  const rejected = fact.rejected ?? 0;
  const dropped = rejected === 0 ? "none dropped" : `${rejected} earlier example${rejected === 1 ? "" : "s"} dropped as too close`;
  return `(checked against ${checked} sampled value${checked === 1 ? "" : "s"}, ${dropped})`;
}

/** The newest live verdict fact among a subject's facts, or null. */
export function latestVerdict(facts: FactRecord[]): FactRecord<VerdictFact> | null {
  let found: FactRecord<VerdictFact> | null = null;
  for (const record of facts) {
    if (!record.contradicted && record.fact.fact === "verdict" && (found === null || record.id > found.id)) {
      found = record as FactRecord<VerdictFact>;
    }
  }
  return found;
}

/**
 * What the page knows about a subject's events, facts and decisions, by
 * number, from GET /subjects/{key}, so it can say what a number refers to.
 */
export function contextOf(detail: Detail | null): Context {
  return {
    events: new Map((detail?.events ?? []).map((event) => [event.seq, event])),
    facts: new Map((detail?.facts ?? []).map((fact) => [fact.id, fact])),
    decisions: new Map((detail?.decisions ?? []).map((decision) => [decision.id, decision])),
  };
}

function choiceOf(id: number | undefined, context: Context | null): string {
  const decision = id === undefined ? undefined : context?.decisions.get(id);
  return decision ? describeChoice(decision.choice) : "a decision";
}

/**
 * One piece of evidence in plain words: the fact or event it points to, as
 * far as the page knows it, a place in code, or a scan finding's count. The
 * number stays in `title`, for anyone tracing it.
 */
export function describeEvidence(item: Evidence, context: Context | null = null): Traced {
  if (item.event !== undefined) {
    return describeSeq(item.event, context);
  }
  if (item.code !== undefined) {
    const [name, revision] = item.code.replace(/^code\//, "").split("@");
    return { text: `${item.path}${item.line ? `:${item.line}` : ""} in ${name}${revision ? ` at ${revision}` : ""}`, title: item.code };
  }
  if (item.hook !== undefined) {
    return { text: `the hook statement ${item.hook}`, title: "" };
  }
  return { text: `scan ${item.scan}${item.found === undefined ? "" : `, ${item.found} found`}`, title: "" };
}

/** What an event number refers to: a fact or an event of the subject, or something elsewhere. */
export function describeSeq(seq: number, context: Context | null = null): Traced {
  const fact = context?.facts.get(seq);
  if (fact) {
    return { text: describeFact(fact.fact), title: `fact ${seq}` };
  }
  const event = context?.events.get(seq);
  if (event) {
    return describeEvent(event, context);
  }
  return { text: "something recorded elsewhere in the survey", title: `event ${seq}` };
}

/** Why the survey took a column as its table's time column, in words. */
export function timeReasons(fact: TimeFact): string {
  const reasons = [];
  if (fact.indexed) {
    reasons.push("indexed");
  }
  if (fact.named) {
    reasons.push("named like a time");
  }
  if (fact.newest) {
    reasons.push(`newest ${fact.newest.slice(0, 10)}`);
  }
  return reasons.length === 0 ? "the only time column read" : reasons.join(", ");
}

/** A table's newest live time fact, or null. */
export function timeFact(facts: FactRecord[]): TimeFact | null {
  let found: FactRecord<TimeFact> | null = null;
  for (const record of facts) {
    if (!record.contradicted && record.fact.fact === "time" && (found === null || record.id > found.id)) {
      found = record as FactRecord<TimeFact>;
    }
  }
  return found?.fact ?? null;
}

/** The judge pass's progress, 0 to 1, and its state in one word, for the header's bar. */
export function passProgress(pass: JudgePass | null | undefined): { fraction: number; word: string } | null {
  if (pass === null || pass === undefined) {
    return null;
  }
  const fraction = pass.tables === 0 ? 1 : pass.judged / pass.tables;
  const words: Record<string, string> = { starting: "starting", running: "running", "waiting for the judge": "waiting", done: "done", stopped: "stopped", failed: "failed" };
  return { fraction: Math.max(0, Math.min(1, fraction)), word: words[pass.state] ?? pass.state };
}

/** Whether the page should ask the session again how far its judge pass has got. */
export function passMoving(pass: JudgePass | null | undefined): boolean {
  return pass !== null && pass !== undefined && ["starting", "running", "waiting for the judge"].includes(pass.state);
}

/** A budget's limits in words, such as `60 inquiries, 500 judge calls an hour`. */
export function describeBudget(budget: Budget | null | undefined): string {
  if (budget === null || budget === undefined) {
    return "no limit";
  }
  const parts = [
    budget.inquiries === null || budget.inquiries === undefined ? null : `${budget.inquiries} inquiries`,
    budget.rows === null || budget.rows === undefined ? null : `${budget.rows} rows`,
    budget.judge_calls === null || budget.judge_calls === undefined ? null : `${budget.judge_calls} judge calls`,
  ].filter(Boolean);
  return parts.length === 0 ? "no limit" : `${parts.join(", ")} an hour`;
}

/** How long until a claim expires, in whole minutes from `now`. */
export function minutesLeft(expires: string, now: Date): number {
  return Math.max(0, Math.round((new Date(expires).getTime() - now.getTime()) / 60000));
}

/** The live claim that holds a key, on the key itself, inside it or around it, or null. */
export function claimOn(claims: Claim[] | null | undefined, key: string): Claim | null {
  const inside = (outer: string, inner: string) => inner === outer || inner.startsWith(`${outer}.`) || inner.startsWith(`${outer}:`);
  return (claims ?? []).find((claim) => inside(claim.subject, key) || inside(key, claim.subject)) ?? null;
}

/** Whether a caller with `role` at a question's subject may answer it: one addressed to deciders or owners needs that role. */
export function mayAnswer(question: Pick<Question, "to">, role: Role | null): boolean {
  const needs = question.to === "role/owner" ? RANK.owner : question.to === "role/decider" ? RANK.decider : RANK.contributor;
  return role !== null && RANK[role] >= needs;
}

/**
 * What a person may do to a decision, if they decide at its subject. A
 * proposal can be accepted or rejected. An accepted decision that is stale,
 * or that only a session or an agent accepted, can be accepted again, which
 * reviews it. One adopted from a starting spec is confirmed instead.
 */
export function actionsFor(decision: Pick<Decision, "status" | "review"> & { stale: number[] | boolean }, decides: boolean): DecisionAction[] {
  if (!decides) {
    return [];
  }
  if (decision.status === "proposed") {
    return ["accept", "reject"];
  }
  if (decision.status !== "accepted") {
    return [];
  }
  if ((Array.isArray(decision.stale) ? decision.stale.length > 0 : decision.stale) || decision.review === "unreviewed") {
    return ["accept"];
  }
  return decision.review === "adopted" ? ["confirm"] : [];
}

/**
 * What saving the rule a subject already has does, for a person who decides
 * there. If the proposal beside it gives the same rule in place of a hook
 * statement, saving accepts it, so the rule replaces the statement. If the
 * rule waits for review, saving reviews it, as Confirm does, and that
 * settles the proposals open beside it. If it is reviewed already, saving
 * rejects the open proposal, keeping the rule. Null when nothing waits, so
 * saving changes nothing.
 */
export function keeping(live: Decision, proposal: Decision | null): { decision: Decision; action: DecisionAction } | null {
  if (proposal && citesHook(proposal) && sameChoice(proposal.choice, live.choice)) {
    return { decision: proposal, action: "accept" };
  }
  const [review] = actionsFor(live, true);
  if (review !== undefined) {
    return { decision: live, action: review };
  }
  return proposal ? { decision: proposal, action: "reject" } : null;
}

/** Whether a decision cites a hook statement, which its rule replaces once accepted. */
export function citesHook(decision: { evidence?: Evidence[] }): boolean {
  return (decision.evidence ?? []).some((item) => item.hook !== undefined);
}

/**
 * A refusal the session sent, put plainly for the notice: the subject the
 * person has open called "this column" (or path, or table) rather than
 * spelled out each time, a lead that says what went wrong, and the rest,
 * if any, to show on request.
 */
export function plainError(what: string, message: string, key: string | null = null, noun = "subject"): { lead: string; more: string } {
  // Only the key itself: not a longer key it starts, such as a column of the open table.
  const escaped = key ? key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") : "";
  const exact = key ? new RegExp(escaped + String.raw`(?![\w:$\[\]]|\.[\w$*\[])`, "g") : null;
  const here = (text: string) => (exact ? text.replace(exact, `this ${noun}`) : text);
  const said = here(message).trim();
  const cut = said.search(/[.;] /);
  const lead = cut < 0 ? said : said.slice(0, cut);
  const more = cut < 0 ? "" : said.slice(cut + 2).trim();
  const ended = (text: string) => {
    const upper = text.charAt(0).toUpperCase() + text.slice(1);
    return /[.!?]$/.test(upper) ? upper : `${upper}.`;
  };
  return { lead: `${here(what)}. ${ended(lead)}`, more: more ? ended(more) : "" };
}
