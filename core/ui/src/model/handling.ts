/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import type { HandlingChoice, Method, Rule } from "../api/types.ts";

// Handling a column: the methods, their settings, and the choice they make.

export interface HandlingForm {
  method: Method | null;
  faker: string;
  locale: string;
  unique: boolean;
  length: number | string;
  scrub: string[];
  luhn: boolean;
  fixedType: "text" | "number" | "boolean" | "null";
  fixed: string;
  expression: string;
  where: string;
}

/** What a form makes, or what is missing from it. */
export type Made<T> = (T & { error?: undefined }) | { error: string };

/** The methods as Column settings lists them, in the design's three groups. */
export const METHOD_GROUPS: readonly { title: string; methods: readonly { method: Method; label: string; hint: string }[] }[] = [
  {
    title: "Replace the values",
    methods: [
      { method: "fake", label: "Fake", hint: "New values of the same kind" },
      { method: "hash", label: "Hash", hint: "The same code for the same value" },
      { method: "format_preserving", label: "Keep the format", hint: "New digits and letters, same shape" },
      { method: "scrub", label: "Clean text", hint: "Removes personal data from text" },
      { method: "fixed", label: "Same value", hint: "One value in every row" },
      { method: "expression", label: "SQL expression", hint: "Runs in the source" },
    ],
  },
  { title: "Remove the values", methods: [{ method: "null", label: "Empty", hint: "No value at all" }] },
  {
    title: "Keep the real values",
    methods: [
      { method: "keep_real", label: "Keep real", hint: "Copied as they are" },
      { method: "public_data", label: "Public data", hint: "Anyone can see them already" },
      { method: "false_alarm", label: "False alarm", hint: "Not personal, though it looked so" },
    ],
  },
];

/** What each method leaves in the copy, as Rules and the tree say it. */
export const ACTIONS_OF_KIND: Record<string, string> = {
  ...Object.fromEntries(METHOD_GROUPS.flatMap((group) => group.methods.map((each) => [each.method, each.label]))),
  keep_real: "Real",
};

/** The methods that copy the real values, whatever the reason. */
export const KEEPS_REAL: ReadonlySet<string> = new Set(["keep_real", "public_data", "false_alarm"]);

/** Why a column or JSON path can't take a method, or null when it can. */
export function whyNot(method: Method, subject: { path: boolean; nullable: boolean | null; pathsRuled?: boolean }): string | null {
  if (subject.pathsRuled === true && !KEEPS_REAL.has(method)) {
    return "Paths inside it have rules of their own";
  }
  if (method === "expression" && subject.path) {
    return "A path inside a JSON column can't take a SQL expression";
  }
  if (method === "null" && subject.nullable === false && !subject.path) {
    return "The column is required, so it can't be empty";
  }
  return null;
}

/** The kinds of fake value, as the spec's `faker` names them. */
export const FAKERS: readonly string[] = [
  "first_name",
  "last_name",
  "name",
  "email",
  "user_name",
  "phone_number",
  "street_address",
  "city",
  "postcode",
  "company",
  "ipv4",
  "url",
  "text",
  "date_of_birth",
  "national_id",
  "iban",
  "credit_card",
];

/** What `scrub` can find in text. */
export const SCRUB_KINDS: readonly string[] = ["email", "phone_number", "credit_card", "national_id", "person", "address"];

/** The locale packs a fake can come from; none means the spec's first. */
export const LOCALES: readonly string[] = ["", "us", "gb"];

/** The methods whose choice carries a rule, so a trial can run it on the sample. */
export const RULED: ReadonlySet<string> = new Set(["fake", "hash", "scrub", "null", "fixed", "format_preserving", "expression"]);

/** The form's fields for a handling choice, or a blank form for `method`; a null `method` picks none. */
export function formFromChoice(choice: HandlingChoice | null, method: Method | null = "keep_real"): HandlingForm {
  const form: HandlingForm = {
    method: choice?.method ?? method,
    faker: "name",
    locale: "",
    unique: false,
    length: 16,
    scrub: ["email", "phone_number"],
    luhn: false,
    fixedType: "text",
    fixed: "",
    expression: "",
    where: "",
  };
  const rule = choice?.rule ?? null;
  if (rule !== null) {
    if (typeof rule.faker === "string") {
      form.faker = rule.faker;
      form.locale = rule.locale ?? "";
      form.unique = Boolean(rule.unique);
    } else if (rule.hash !== undefined) {
      form.length = rule.hash.length ?? 16;
    } else if (Array.isArray(rule.scrub)) {
      form.scrub = [...rule.scrub];
    } else if (rule.format_preserving !== undefined) {
      form.luhn = Boolean(rule.format_preserving.luhn);
    } else if (Object.hasOwn(rule, "fixed")) {
      const value = rule.fixed ?? null;
      form.fixedType = value === null ? "null" : typeof value === "number" ? "number" : typeof value === "boolean" ? "boolean" : "text";
      form.fixed = value === null ? "" : String(value);
    } else if (typeof rule.expression === "string") {
      form.expression = rule.expression;
      form.where = choice?.where ?? rule.where ?? "";
    }
  }
  return form;
}

/** The rule a form's method and fields make, or `{error}` saying what is missing. */
export function ruleFromForm(form: HandlingForm): Made<{ rule: Rule | null }> {
  switch (form.method) {
    case "fake": {
      const rule: Rule = { faker: form.faker };
      if (form.locale) {
        rule.locale = form.locale;
      }
      if (form.unique) {
        rule.unique = true;
      }
      return { rule };
    }
    case "hash": {
      const length = Number(form.length);
      if (!Number.isInteger(length) || length < 8 || length > 64) {
        return { error: "A hash's length is a whole number from 8 to 64." };
      }
      return { rule: { hash: length === 16 ? {} : { length } } };
    }
    case "scrub":
      return form.scrub.length === 0 ? { error: "Choose at least one kind of data to remove." } : { rule: { scrub: [...form.scrub] } };
    case "null":
      return { rule: { null: {} } };
    case "format_preserving":
      return { rule: { format_preserving: form.luhn ? { luhn: true } : {} } };
    case "fixed":
      return fixedRule(form);
    case "expression":
      return form.expression.trim() === "" ? { error: "Write the expression, in the engine's own SQL." } : { rule: { expression: form.expression.trim() } };
    default:
      return { rule: null };
  }
}

function fixedRule(form: HandlingForm): Made<{ rule: Rule | null }> {
  switch (form.fixedType) {
    case "null":
      return { rule: { fixed: null } };
    case "boolean":
      return { rule: { fixed: form.fixed === "true" } };
    case "number": {
      const value = Number(form.fixed);
      if (form.fixed.trim() === "" || !Number.isFinite(value)) {
        return { error: "The value isn't a number." };
      }
      return { rule: { fixed: value } };
    }
    default:
      return { rule: { fixed: form.fixed } };
  }
}

/** The handling choice a form makes, or `{error}`. */
export function choiceFromForm(form: HandlingForm): Made<{ choice: HandlingChoice }> {
  if (form.method === null) {
    return { error: "Choose what the copy holds first." };
  }
  const made = ruleFromForm(form);
  if (made.error !== undefined) {
    return made;
  }
  const choice: HandlingChoice = { channel: "handling", method: form.method };
  if (made.rule !== null) {
    choice.rule = made.rule;
  }
  if (form.method === "expression" && form.where.trim() !== "") {
    choice.where = form.where.trim();
  }
  return { choice };
}

/** Whether two choices say the same thing, whatever order their fields came in. */
export function sameChoice(a: unknown, b: unknown): boolean {
  return canonical(a) === canonical(b);
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) {
    return `[${value.map(canonical).join(",")}]`;
  }
  if (value !== null && typeof value === "object") {
    const fields = value as Record<string, unknown>;
    return `{${Object.keys(fields)
      // A setting left at its default reads the same as one left out; a fixed value never does.
      .filter((key) => fields[key] !== undefined && (key === "fixed" || (fields[key] !== null && fields[key] !== false && !(key === "length" && fields[key] === 16))))
      .sort((a, b) => a.localeCompare(b))
      .map((key) => `${key}:${canonical(fields[key])}`)
      .join(",")}}`;
  }
  return JSON.stringify(value);
}

type Hints = readonly (readonly [RegExp, string])[];

const NAME_HINTS: Hints = [
  [/first/i, "first_name"],
  [/last|sur/i, "last_name"],
  [/user/i, "user_name"],
  [/company|firm|employer/i, "company"],
];

const ADDRESS_HINTS: Hints = [
  [/city|town/i, "city"],
  [/zip|post/i, "postcode"],
];

/**
 * The handling the judge's verdict suggests for a column, as a survey would
 * choose it, or null when the kind needs nothing (`none`, `location`). The
 * column's name narrows a fake where it says more, such as `first_name`.
 */
export function suggestHandling(kind: string, name = ""): HandlingChoice | null {
  const fake = (faker: string): HandlingChoice => ({ channel: "handling", method: "fake", rule: { faker } });
  const hinted = (hints: Hints, fallback: string) => fake(hints.find(([pattern]) => pattern.test(name))?.[1] ?? fallback);
  switch (kind) {
    case "person":
      return hinted(NAME_HINTS, "name");
    case "email":
      return fake("email");
    case "phone_number":
      return fake("phone_number");
    case "address":
      return hinted(ADDRESS_HINTS, "street_address");
    case "national_id":
      return fake("national_id");
    case "payment_card":
      return fake("credit_card");
    case "date_of_birth":
      return fake("date_of_birth");
    case "ip_address":
      return fake("ipv4");
    case "credential":
      return { channel: "handling", method: "hash", rule: { hash: {} } };
    case "free_text":
      return { channel: "handling", method: "scrub", rule: { scrub: ["email", "phone_number", "person", "address"] } };
    default:
      return null;
  }
}
