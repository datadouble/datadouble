/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { App, Button, Checkbox, Input, InputNumber, Radio, Select } from "antd";
import { type ReactElement, type ReactNode, useState } from "react";
import type { Detail, HandlingChoice, Method, Question } from "../api/types.ts";
import { choiceFromForm, FAKERS, formFromChoice, type HandlingForm, LOCALES, METHOD_GROUPS, RULED, ruleFromForm, sameChoice, SCRUB_KINDS, suggestHandling, whyNot } from "../model/handling.ts";
import { mayDecide } from "../model/rows.ts";
import { currentLive, newestProposal, subjectsOf, type TreeNode, waitingSubjects } from "../model/tree.ts";
import { actionsFor, describeChoice, describeTrial, exampleOf, fakerWords, keeping, latestVerdict, mayAnswer, plural, shortActor, whySuggested } from "../model/words.ts";
import { Banner, Field, HeldWords } from "../parts/common.tsx";
import { SidePanel } from "../parts/layout.tsx";
import { answer, choose, lock as placeLock, nameOf, settle } from "../session/actions.ts";
import { type Store, useSeen, useStore } from "../session/store.ts";
import { held } from "../model/rows.ts";
import { heldFrom, Moved, Notices, nowSays } from "./Notices.tsx";
import { Changed, Why } from "./Review.tsx";
import { structureOf } from "./Rules.tsx";

export interface PanelFrame {
  over: boolean;
  width: number;
  onWidth: (width: number) => void;
  onClose: () => void;
}

/** How much of each text a copy keeps. */
function Characters({ form, set }: { form: HandlingForm; set: (change: Partial<HandlingForm>) => void }): ReactElement {
  return (
    <Field label="Characters to keep" hint="From the start of each value">
      <InputNumber min={1} precision={0} value={form.characters === "" ? null : Number(form.characters)} onChange={(characters) => set({ characters: characters ?? "" })} />
    </Field>
  );
}

/** The settings of the chosen method, under it. */
function MethodFields({ form, set, path, kind }: { form: HandlingForm; set: (change: Partial<HandlingForm>) => void; path: boolean; kind: string | null }): ReactNode {
  switch (form.method) {
    case "fake":
      return (
        <>
          <Field label="Kind">
            <Select value={form.faker} options={FAKERS.map((faker) => ({ value: faker, label: fakerWords(faker) }))} onChange={(faker) => set({ faker })} />
          </Field>
          <Field label="Language">
            <Select value={form.locale} options={LOCALES.map((locale) => ({ value: locale, label: { "": "The settings file's first", us: "United States", gb: "United Kingdom" }[locale] ?? locale }))} onChange={(locale) => set({ locale })} />
          </Field>
          {path ? null : (
            <Checkbox checked={form.unique} onChange={(event) => set({ unique: event.target.checked })}>
              Every value is different
            </Checkbox>
          )}
        </>
      );
    case "hash":
      return (
        <Field label="Length" hint="From 8 to 64 characters">
          <InputNumber min={8} max={64} value={Number(form.length)} onChange={(length) => set({ length: length ?? "" })} />
        </Field>
      );
    case "format_preserving":
      return (
        <Checkbox checked={form.luhn} onChange={(event) => set({ luhn: event.target.checked })}>
          Keep card numbers valid
        </Checkbox>
      );
    case "scrub":
      return (
        <>
          <fieldset style={{ border: 0, padding: 0, margin: 0 }}>
            <legend className="strong">What to remove</legend>
            <Checkbox.Group value={form.scrub} options={SCRUB_KINDS.map((kind) => ({ value: kind, label: fakerWords(kind) }))} onChange={(scrub) => set({ scrub })} style={{ display: "flex", flexDirection: "column" }} />
          </fieldset>
          {path || kind === "json" ? null : (
            <Checkbox checked={form.cut} onChange={(event) => set({ cut: event.target.checked })}>
              Shorten it too, to save space
            </Checkbox>
          )}
          {form.cut ? <Characters form={form} set={set} /> : null}
        </>
      );
    case "shorten":
      return (
        <>
          <Banner tone="warning">This only saves space. The start of the real text stays, so it doesn&apos;t protect personal data. If the text can hold any, choose Clean text, which can shorten it too.</Banner>
          <Characters form={form} set={set} />
        </>
      );
    case "fixed":
      return (
        <>
          <Field label="Type">
            <Select value={form.fixedType} options={[{ value: "text", label: "Text" }, { value: "number", label: "Number" }, { value: "boolean", label: "True or false" }]} onChange={(fixedType) => set({ fixedType, fixed: fixedType === "boolean" ? "true" : "" })} />
          </Field>
          {form.fixedType === "null" ? null : (
            <Field label="Value">
              {form.fixedType === "boolean" ? <Select value={form.fixed} options={[{ value: "true", label: "True" }, { value: "false", label: "False" }]} onChange={(fixed) => set({ fixed })} /> : <Input value={form.fixed} onChange={(event) => set({ fixed: event.target.value })} />}
            </Field>
          )}
        </>
      );
    case "expression":
      return (
        <>
          <Field label="Expression" hint="In the source's own SQL">
            <Input.TextArea className="code" rows={1} value={form.expression} onChange={(event) => set({ expression: event.target.value })} />
          </Field>
          <Field label="Only rows where" hint="Optional">
            <Input className="code" value={form.where} onChange={(event) => set({ where: event.target.value })} />
          </Field>
        </>
      );
    default:
      return null;
  }
}

/** Run the rule on the sampled values, and say what it did. */
function TryIt({ node, form }: { node: TreeNode; form: HandlingForm }): ReactElement {
  const store = useStore();
  const [said, setSaid] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const run = async (): Promise<void> => {
    const made = ruleFromForm(form);
    if (made.error !== undefined) {
      setSaid(made.error);
      return;
    }
    setBusy(true);
    try {
      const where = form.method === "expression" && form.where.trim() !== "" ? { where: form.where.trim() } : {};
      const { facts } = await store.inquire(node.key ?? "", { inquiry: "try_rule", rule: made.rule, ...where }, "Tried a rule on the sample");
      const trial = facts.map((record) => record.fact).find((fact) => fact.fact === "rule_trial");
      setSaid(trial?.fact === "rule_trial" ? describeTrial(trial) : "The trial found nothing to report.");
    } catch (error) {
      setSaid(`The trial failed: ${error instanceof Error ? error.message : String(error)}`);
    }
    setBusy(false);
  };
  return (
    <div className="stack tight" aria-live="polite">
      <div>
        <Button size="small" loading={busy} onClick={() => void run()}>
          Try on sample
        </Button>
      </div>
      {said === null ? null : <span className="small">{said}</span>}
    </div>
  );
}

/** Ask the judge about a column it hasn't read, and suggest what it leads to. */
function AskJudge({ node, onSuggested }: { node: TreeNode; onSuggested: () => void }): ReactElement {
  const store = useStore();
  const [busy, setBusy] = useState(false);
  const run = async (): Promise<void> => {
    const key = node.key ?? "";
    setBusy(true);
    try {
      const { detail } = await store.inquire(key, { inquiry: "verdict" }, "Asked the judge to read the column");
      const verdict = latestVerdict(detail.facts);
      const choice = verdict === null ? null : suggestHandling(verdict.fact.kind, node.name);
      if (verdict === null) {
        store.notify("warn", "The judge gave no answer for it.");
      } else if (choice === null) {
        store.notify("done", whySuggested(verdict).text);
      } else {
        if (await store.write("decisions", { subject: key, choice, rests_on: [verdict.id], reasoning: whySuggested(verdict).text }, key, `The judge read it, and ${describeChoice(choice)} is now suggested`)) {
          onSuggested();
        }
      }
    } catch (error) {
      store.failed(error, "The judge couldn't read it");
    }
    setBusy(false);
  };
  return (
    <div className="row">
      <span className="grow muted">{node.summary?.empty ? `All ${plural(node.summary.empty, "value")} sampled were empty, so there was nothing to judge.` : "The judge has not read this column."}</span>
      <Button size="small" loading={busy} onClick={() => void run()}>
        Ask the judge
      </Button>
    </div>
  );
}

/** What the form starts from: the suggestion, the decision, or, for a method picked in Rules, what the judge's reading suggests for it. */
function startForm(node: TreeNode, picked: Method | null): HandlingForm {
  const choice = newestProposal(node.summary, "handling")?.choice ?? currentLive(node.summary, "handling")?.choice ?? null;
  const base = choice?.channel === "handling" ? choice : null;
  if (picked === null || picked === base?.method) {
    return formFromChoice(base, null);
  }
  const suited = suggestHandling(node.summary?.judged ?? "none", node.name);
  return formFromChoice(suited?.method === picked ? suited : null, picked);
}

/** The method a node's current rule uses, or an empty text. */
function methodOf(node: TreeNode): string {
  const choice = currentLive(node.summary, "handling")?.choice;
  return choice?.channel === "handling" ? choice.method : "";
}

/** Save a column's choice. Saving what it already has settles whatever waits on it. */
async function save(store: Store, node: TreeNode, detail: Detail | null | undefined, choice: HandlingChoice, reason: string): Promise<boolean> {
  const key = node.key ?? "";
  const live = currentLive(node.summary, "handling");
  const full = (id: number | undefined) => detail?.decisions.find((decision) => decision.id === id) ?? null;
  const current = full(live?.id);
  // Public data with a new reason is a new decision, since the reason is why it may stay real.
  const same = live !== null && sameChoice(choice, live.choice) && (choice.method !== "public_data" || reason === (current?.reasoning ?? ""));
  if (same && store.decides(key)) {
    const proposal = newestProposal(node.summary, "handling");
    const kept = current === null ? null : keeping(current, full(proposal?.id));
    if (kept === null) {
      return true;
    }
    const why = reason || (kept.action === "reject" ? `Kept ${describeChoice(live.choice)}` : "");
    const undo = !(kept.action === "accept" && live.stale);
    return store.write(`decisions/${kept.decision.id}/${kept.action}`, why === "" ? {} : { reasoning: why }, key, `${nameOf(node)}: ${kept.action === "reject" ? "kept" : "confirmed"} ${describeChoice(live.choice)}`, { undo });
  }
  return choose(store, key, nameOf(node), choice, reason);
}

interface ColumnProps {
  node: TreeNode;
  table: TreeNode;
  /** A method chosen in Rules, which the form starts with. */
  picked: Method | null;
  frame: PanelFrame;
}

/** A column's or path's settings, which start again when the person asks for what stands now. */
export function ColumnSettings({ picked, ...props }: ColumnProps): ReactElement {
  const [turn, setTurn] = useState(0);
  return <ColumnForm key={turn} {...props} picked={turn === 0 ? picked : null} onRestart={() => setTurn(turn + 1)} />;
}

function ColumnForm({ node, table, picked, frame, onRestart }: ColumnProps & { onRestart: () => void }): ReactElement {
  const store = useStore();
  const seen = useSeen(node.key ?? "", ["handling"]);
  const { modal } = App.useApp();
  const key = node.key ?? "";
  const detail = store.detail(key);
  const [form, setForm] = useState(() => startForm(node, picked));
  const live = currentLive(node.summary, "handling");
  const [reason, setReason] = useState(() => (picked === null && live?.choice.channel === "handling" && live.choice.method === "public_data" ? (store.known(key)?.decisions.find((each) => each.id === live.id)?.reasoning ?? "") : ""));
  const [locking, setLocking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (change: Partial<HandlingForm>): void => {
    setForm({ ...form, ...change });
    setProblem(null);
  };
  const decides = mayDecide(store.roleAt(key));
  const path = node.level === "path";
  const structure = structureOf(detail);
  const about = newestProposal(node.summary, "handling") ?? live;
  const decision = detail?.decisions.find((each) => each.id === about?.id);
  const hook = node.summary?.rewritten_by?.[0];
  const readOnly = heldFrom(store, key) || hook !== undefined || node.status === "excluded";
  const pathsRuled = node.children.some((child) => RULED.has(methodOf(child)));
  const next = waitingSubjects(table).filter((each) => each !== node && each !== table);
  const order = subjectsOf(table);
  const onward = next.find((each) => order.indexOf(each) > order.indexOf(node)) ?? next[0];
  const current = live === null ? undefined : detail?.decisions.find((each) => each.id === live.id);
  const confirm = current === undefined ? undefined : actionsFor(current, decides)[0];

  /** Offer to answer a person's own open question with the decision just made. */
  const offerAnswer = (question: Question, words: string): void => {
    modal.confirm({
      title: `Answer ${shortActor(question.asked_by)}'s question too?`,
      content: (
        <div className="stack tight">
          <span>{question.question}</span>
          <span className="muted">Your answer: {words}</span>
        </div>
      ),
      okText: "Answer",
      cancelText: "Leave it open",
      onOk: () => answer(store, key, question, words),
    });
  };
  const submit = async (onwards: boolean): Promise<void> => {
    if (seen.moved) {
      setProblem("Say what to do with the change above first.");
      return;
    }
    const made = choiceFromForm(form);
    if (made.error !== undefined) {
      setProblem(made.error);
      return;
    }
    if (form.method === "public_data" && reason.trim() === "") {
      setProblem("Say why the values are public. The reason stays beside the column.");
      return;
    }
    setBusy(true);
    const waiting = (detail?.questions ?? []).filter((question) => question.status === "open" && (question.choices ?? []).length === 0 && question.asked_by.kind === "human" && mayAnswer(question, store.roleAt(key)));
    const done = await save(store, node, detail, made.choice, reason.trim());
    if (done) {
      seen.keep();
    }
    if (done && locking) {
      await placeLock(store, key, reason.trim() || `Settled: ${describeChoice(made.choice)}`);
      setLocking(false);
    }
    setBusy(false);
    if (!done) {
      return;
    }
    const [question] = waiting;
    if (question !== undefined && decides) {
      offerAnswer(question, `${describeChoice(made.choice)}${reason.trim() === "" ? "" : `. ${reason.trim()}`}`);
    }
    if (onwards && onward?.key && store.view.subject === key) {
      store.go({ subject: onward.key });
    }
  };

  const foot = readOnly ? null : (
    <>
      <Button type="link" onClick={frame.onClose} style={{ marginRight: "auto", paddingLeft: 0 }}>
        Cancel
      </Button>
      <Button loading={busy} type={onward === undefined ? "primary" : "default"} onClick={() => void submit(false)}>
        {decides ? "Save" : "Suggest"}
      </Button>
      {onward === undefined ? null : (
        <Button type="primary" disabled={busy} onClick={() => void submit(true)}>
          {decides ? "Save and next" : "Suggest and next"}
        </Button>
      )}
    </>
  );
  return (
    <SidePanel title="Column settings" subject={nameOf(node)} foot={foot} {...frame}>
      <Notices subject={key} />
      {seen.moved && !busy && !readOnly ? <Moved now={nowSays(node)} onKeep={() => { seen.keep(); setProblem(null); }} onRestart={onRestart} /> : null}
      {detail && node.status === "stale" && decision ? <Changed decision={decision} detail={detail} /> : null}
      {confirm !== undefined && live !== null && confirm !== "reject" && !readOnly && node.status !== "proposed" ? (
        <div className="row">
          <span className="grow">
            {live.review === "adopted" ? "From the settings file: " : "Now: "}
            {describeChoice(live.choice)}
          </span>
          <Button onClick={() => void settle(store, node, live, confirm, `${nameOf(node)}: confirmed ${describeChoice(live.choice)}`, !live.stale).then((done) => (done ? onRestart() : undefined))}>{live.stale ? "Accept again" : "Confirm"}</Button>
        </div>
      ) : null}
      {readOnly ? (
        <>
          <dl className="pairs">
            <dt>In the copy</dt>
            <dd>
              <HeldWords held={held(node)} />
            </dd>
          </dl>
          {node.status === "excluded" ? <p className="muted">The table isn't copied, so neither is this column.</p> : null}
          {hook === undefined ? null : <p className="muted">A hook in the settings file rewrites this column. Change it there.</p>}
        </>
      ) : (
        <>
          {node.level === "column" && node.children.length > 0 ? <p className="muted">This column holds JSON, and each path inside it can have a rule of its own.</p> : null}
        <Radio.Group className="options" value={form.method} onChange={(event) => set({ method: event.target.value as Method })} aria-label="What the copy holds">
          {METHOD_GROUPS.map((group) => (
            <div key={group.title} style={{ marginBottom: 8 }}>
              <div className="muted small">{group.title}</div>
              {group.methods.map((each) => {
                const no = whyNot(each.method, { path, nullable: structure?.nullable ?? null, pathsRuled, kind: structure?.kind ?? null });
                const on = form.method === each.method;
                const example = each.method === "fake" ? exampleOf({ channel: "handling", method: "fake", rule: { faker: on ? form.faker : "name" } }) : null;
                return (
                  <div key={each.method} className="option">
                    <Radio value={each.method} disabled={no !== null}>
                      <span className={on ? "strong" : ""}>{each.label}</span>
                      <span className={`hint cut${example === null ? "" : " synthetic"}`} title={no ?? each.hint}>
                        {no ?? example ?? each.hint}
                      </span>
                    </Radio>
                    {on && (RULED.has(each.method) || each.method === "public_data") ? (
                      <div className="option-body">
                        <MethodFields form={form} set={set} path={path} kind={structure?.kind ?? null} />
                        {each.method === "public_data" ? (
                          <Field label="Why are they public?" hint="The reason goes into History and the settings file.">
                            <Input value={reason} onChange={(event) => { setReason(event.target.value); setProblem(null); }} />
                          </Field>
                        ) : (
                          <TryIt key={JSON.stringify(form)} node={node} form={form} />
                        )}
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
          ))}
        </Radio.Group>
        </>
      )}
      {problem === null ? null : <Banner tone="danger">{problem}</Banner>}
      {detail ? <Why decision={decision} detail={detail} /> : null}
      {node.summary?.judged == null && !readOnly ? <AskJudge node={node} onSuggested={onRestart} /> : null}
      {readOnly ? null : (
        <>
          {form.method === "public_data" ? null : (
            <Field label="Reason" hint="Optional. It stays in History.">
              <Input.TextArea rows={1} value={reason} onChange={(event) => setReason(event.target.value)} />
            </Field>
          )}
          {decides ? (
            <Checkbox checked={locking} onChange={(event) => setLocking(event.target.checked)}>
              Lock this decision
            </Checkbox>
          ) : null}
        </>
      )}
    </SidePanel>
  );
}
