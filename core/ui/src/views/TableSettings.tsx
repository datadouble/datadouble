/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { App, Button, Input, Radio, Select } from "antd";
import { type ReactElement, useState } from "react";
import type { Disposition, LogFact, Policy } from "../api/types.ts";
import { get } from "../api/client.ts";
import { policyKey, policyOf, type TableWide, tablePolicy } from "../model/policy.ts";
import { mayDecide } from "../model/rows.ts";
import { neighbours } from "../model/references.ts";
import { currentLive, dispositionOf, newestProposal, type TreeNode } from "../model/tree.ts";
import { actionsFor, describeActor, describeChoice, DISPOSITION_WORDS, listed, logFact, logReasons, logSaving, bytesWords, plural, shortActor, timeFact, timeReasons } from "../model/words.ts";
import { Banner, Field } from "../parts/common.tsx";
import { SidePanel } from "../parts/layout.tsx";
import { choose, reject } from "../session/actions.ts";
import { type Store, useSeen, useStore } from "../session/store.ts";
import { type PanelFrame } from "./ColumnSettings.tsx";
import { heldFrom, Moved, Notices, nowSays } from "./Notices.tsx";
import { Why } from "./Review.tsx";

type Personal = "columns" | TableWide;

/**
 * Decide a whole table with a policy: suggest it, say what it will do, and
 * accept it once the person confirms, or take it back when they don't.
 */
async function wholeTable(store: Store, table: string, name: string, method: TableWide, reason: string, confirmed: (policy: Policy) => Promise<boolean>): Promise<boolean> {
  const key = policyKey(table);
  const choice = tablePolicy(table, method, reason);
  const decides = store.decides(key);
  const words = method === "public_data" ? "Public data" : "False alarm";
  if (!(await store.write("decisions", { subject: key, choice, reasoning: reason }, key, decides ? null : `Suggested ${words} for all of ${name}`))) {
    return false;
  }
  if (!decides) {
    return true;
  }
  const { policies } = await get<{ policies: Policy[] }>("policies");
  const made = policies.findLast((policy) => policy.subject === key && policy.status === "proposed");
  if (made === undefined) {
    store.notify("error", "The session has no such policy to accept.");
    return false;
  }
  if (!(await confirmed(made))) {
    await store.write(`decisions/${made.id}/reject`, { reasoning: "Cancelled before it was accepted" }, key, null);
    return false;
  }
  if (!(await store.write(`decisions/${made.id}/accept`, {}, key, `${name}: ${words} for the whole table`))) {
    return false;
  }
  // A policy leaves the suggestions on its columns open, which would keep them waiting.
  const notice = store.notice;
  await store.reload();
  for (const subject of made.matches ?? []) {
    const open = (store.summaryOf(subject)?.live ?? []).filter((brief) => brief.status === "proposed" && brief.choice.channel === "handling" && brief.by.kind !== "human");
    for (const proposal of open) {
      await store.write(`decisions/${proposal.id}/reject`, { reasoning: reason }, subject, null);
    }
  }
  if (notice !== null) {
    store.notify("done", notice.text, notice.undo === undefined ? {} : { undo: notice.undo });
  }
  return true;
}

/** A table that looks like a log its long text fills: why, what shortening the text saves, and what else would save more. */
function LongText({ table, fact, onOpen }: { table: TreeNode; fact: LogFact; onOpen: (key: string) => void }): ReactElement {
  const referring = fact.referenced_by ?? [];
  const saving = logSaving(fact);
  return (
    <section className="stack tight" aria-label="Long text">
      <h3>Long text</h3>
      <span>
        This looks like a log: {logReasons(fact)}. Long text is {Math.round(fact.share * 100)}% of its {bytesWords(fact.bytes)}.
      </span>
      {referring.length > 0 ? <span className="warn">{listed(referring.slice(0, 5))}{referring.length > 5 ? ` and ${referring.length - 5} more` : ""} {referring.length === 1 ? "refers" : "refer"} to it.</span> : null}
      {saving > 0 ? <span>Keeping the first {fact.kept} characters of each value saves about {bytesWords(saving)}. That only saves space: the text it keeps is real.</span> : null}
      {fact.columns.map((each) => {
        const child = table.children.find((node) => node.name === each.column);
        return (
          <div key={each.column} className="row">
            <button type="button" className="link code" disabled={!child?.key} onClick={() => (child?.key ? onOpen(child.key) : undefined)}>
              {each.column}
            </button>
            <span className="muted small grow">
              {each.documents ? "JSON, which can't be cut short" : `about ${plural(each.characters, "character")} each, saves ${bytesWords(each.saving ?? 0)}`}
            </span>
          </div>
        );
      })}
      <span className="muted">
        To save more, choose {DISPOSITION_WORDS.structure_only} above, or give a size only its recent rows{fact.time ? `, by ${fact.time}` : ""}, in Sizes.
      </span>
    </section>
  );
}

interface TableProps {
  table: TreeNode;
  frame: PanelFrame;
  onOpen: (key: string) => void;
}

/** A table's settings, which start again when the person asks for what stands now. */
export function TableSettings(props: TableProps): ReactElement {
  const [turn, setTurn] = useState(0);
  return <TableForm key={turn} {...props} onRestart={() => setTurn(turn + 1)} />;
}

function TableForm({ table, frame, onOpen, onRestart }: TableProps & { onRestart: () => void }): ReactElement {
  const store = useStore();
  const seen = useSeen(table.key ?? "", ["disposition", "time"]);
  const { modal } = App.useApp();
  const key = table.key ?? "";
  const detail = store.detail(key);
  const live = currentLive(table.summary, "disposition");
  const proposal = newestProposal(table.summary, "disposition");
  const nowDisposition = dispositionOf(table) ?? "keep";
  const offered = proposal?.choice.channel === "disposition" ? proposal.choice.disposition : null;
  const [disposition, setDisposition] = useState<Disposition | null>(null);
  const whole = policyOf(store.policies, key);
  const [personal, setPersonal] = useState<Personal | null>(null);
  const [reason, setReason] = useState("");
  /** The person may not stop the policy that decides the table. */
  const fixed = whole !== null && !store.decides(whole.policy.subject);
  const time = timeFact(detail?.facts ?? []);
  const long = logFact(detail?.facts ?? []);
  const timeLive = currentLive(table.summary, "time");
  const nowTime = timeLive?.choice.channel === "time" ? timeLive.choice.column ?? "" : time?.column ?? "";
  const [column, setColumn] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const decides = mayDecide(store.roleAt(key));
  const locked = heldFrom(store, key);
  const covered = table.covered !== null;
  // Only what the person picks is theirs: a suggestion is named beside its choice, never picked for them.
  const chosen = disposition ?? nowDisposition;
  const undecided = live === null && !covered;
  const untouched = disposition === null && column === null && personal === null && reason.trim() === "";
  const wants = personal ?? whole?.method ?? "columns";
  const log = chosen === "exclude" ? store.referenceLog() : null;
  const referring = log === null ? [] : neighbours(log.references, key).referredBy.filter((each) => each.table !== key);
  const current = live === null ? undefined : detail?.decisions.find((each) => each.id === live.id);
  const confirm = current === undefined ? undefined : actionsFor(current, decides)[0];
  const wholeReason = whole?.policy.choice.statement ?? "";

  const ask = (title: string, body: ReactElement, okText: string): Promise<boolean> =>
    new Promise((resolve) => {
      modal.confirm({ title, content: body, okText, onOk: () => resolve(true), onCancel: () => resolve(false) });
    });
  const confirmPolicy = (policy: Policy): Promise<boolean> => {
    const held = policy.held ?? [];
    return ask(
      `${wants === "public_data" ? "Public data" : "False alarm"} for all of ${table.name}?`,
      <div className="stack tight">
        <span>This decides {plural(policy.matches?.length ?? 0, "column")}, and any column added later.</span>
        {held.length > 0 ? (
          <span>
            It leaves {plural(held.length, "column")} alone, because a person or the settings file already decided them: {held.slice(0, 8).map((each) => store.tree?.nodes.get(each)?.name ?? each).join(", ")}
            {held.length > 8 ? " and more" : ""}.
          </span>
        ) : null}
      </div>,
      "Decide them all",
    );
  };
  const savePersonal = async (): Promise<boolean> => {
    if (wants === (whole?.method ?? "columns") && (whole === null || reason.trim() === "" || reason.trim() === wholeReason)) {
      return true;
    }
    if (whole !== null) {
      const count = whole.policy.decided?.length ?? whole.policy.matches?.length ?? 0;
      const agreed = await ask(`Stop deciding ${table.name} as a whole?`, <span>{plural(count, "column keeps", "columns keep")} what the policy chose and {count === 1 ? "becomes" : "become"} Outdated. Each one then needs a decision.</span>, "Stop");
      if (!agreed || !(await store.write(`decisions/${whole.policy.id}/supersede`, { reasoning: reason.trim() || "Decide column by column" }, whole.policy.subject, `${table.name}: decided column by column again`))) {
        return false;
      }
      await store.reload();
      if (wants === "columns") {
        return true;
      }
    }
    return wants === "columns" ? true : wholeTable(store, key, table.name, wants, reason.trim(), confirmPolicy);
  };
  const submit = async (): Promise<void> => {
    if (seen.moved) {
      setProblem("Say what to do with the change above first.");
      return;
    }
    // Only a table that is copied with rows shows these two, so only then does Save write them.
    const withRows = chosen === "keep";
    const newWhole = withRows && wants !== "columns" && wants !== whole?.method;
    if (newWhole && reason.trim() === "") {
      setProblem(wants === "public_data" ? "Say why the data is public. The reason stays beside each column." : "Say why it isn't personal data. The reason stays beside each column.");
      return;
    }
    setProblem(null);
    setBusy(true);
    try {
      await saveAll(withRows, newWhole);
    } catch (error) {
      store.failed(error, "That wasn't saved");
    }
    store.changed();
    setBusy(false);
  };
  /** The person's own write is nothing new to them. A refused one may be somebody else's change. */
  const seenAfter = (done: boolean): void => {
    if (done) {
      seen.keep();
    }
  };
  const saveAll = async (withRows: boolean, newWhole: boolean): Promise<void> => {
    let done = true;
    if (disposition !== null && disposition === nowDisposition && live !== null) {
      // It says this already, so keeping it means turning down what was suggested instead.
      if (proposal !== null && decides) {
        done = await reject(store, table, proposal, reason.trim() || `Kept ${describeChoice(live.choice)}`);
        seenAfter(done);
      }
    } else if (disposition !== null) {
      done = await choose(store, key, table.name, { channel: "disposition", disposition: chosen }, newWhole ? "" : reason.trim());
      seenAfter(done);
    }
    if (done && withRows && column !== null && column !== nowTime) {
      done = await choose(store, key, table.name, { channel: "time", ...(column === "" ? {} : { column }) }, column === "" ? "No column says when a row was written" : `${column} says when a row was written`);
      seenAfter(done);
    }
    if (done && (!withRows || (await savePersonal()))) {
      await store.reload();
      setDisposition(null);
      setPersonal(null);
      setColumn(null);
      setReason("");
    }
  };

  const foot =
    locked || covered ? null : (
      <>
        <Button type="link" onClick={frame.onClose} style={{ marginRight: "auto", paddingLeft: 0 }}>
          Cancel
        </Button>
        <Button type="primary" loading={busy} disabled={untouched} onClick={() => void submit()}>
          {decides ? "Save" : "Suggest"}
        </Button>
      </>
    );
  const about = proposal ?? live;
  return (
    <SidePanel title="Table settings" subject={table.name} foot={foot} {...frame}>
      <Notices subject={key} />
      {seen.moved && !busy && !locked && !covered ? <Moved now={nowSays(table)} onKeep={() => { seen.keep(); setProblem(null); }} onRestart={onRestart} /> : null}
      {covered ? (
        <Banner tone="warning">
          The table pattern <code>{table.covered?.glob}</code> decides this table: {DISPOSITION_WORDS[table.covered?.disposition ?? "keep"]}.{" "}
          <button type="button" className="link" onClick={() => store.go({ area: "patterns" })}>
            Open the pattern
          </button>
        </Banner>
      ) : null}
      {confirm !== undefined && confirm !== "reject" && live !== null && !locked && !covered && offered === null ? (
        <div className="row">
          <span className="grow">
            {live.review === "adopted" ? "From the settings file: " : "Now: "}
            {describeChoice(live.choice)}
          </span>
          <Button onClick={() => void store.write(`decisions/${live.id}/${confirm}`, {}, key, `${table.name}: confirmed ${describeChoice(live.choice)}`, { undo: !live.stale }).then((done) => (done ? onRestart() : undefined))}>{live.stale ? "Accept again" : "Confirm"}</Button>
        </div>
      ) : null}
      <section className="stack tight" aria-label="What should end up in the copy?">
        <h3>What should end up in the copy?</h3>
        <Radio.Group className="options" disabled={locked || covered} value={covered ? table.covered?.disposition : undecided ? disposition : chosen} onChange={(event) => setDisposition(event.target.value as Disposition)}>
          {(["keep", "structure_only", "exclude"] as const).map((each) => (
            <div key={each} className="option">
              <Radio value={each}>
                <span>{DISPOSITION_WORDS[each]}</span>
                <span className="hint">{offered === each ? `suggested by ${shortActor(proposal!.by)}` : undecided && each === nowDisposition ? "what a copy does now" : { keep: "its rows, as decided", structure_only: "the table, no rows", exclude: "leave it out" }[each]}</span>
              </Radio>
            </div>
          ))}
        </Radio.Group>
      </section>
      {chosen === "exclude" && !covered ? (
        log === null ? (
          <p className="muted small">Reading which tables refer to it…</p>
        ) : referring.length > 0 ? (
          <Banner tone="warning">
            <div className="stack tight">
              <span>Other tables refer to {table.name}. The copy will fail unless the settings file gives each of these references a fallback:</span>
              {referring.flatMap((each) => each.links).map((link) => (
                <button key={link.child} type="button" className="link code" onClick={() => onOpen(link.child)}>
                  {link.child}
                </button>
              ))}
            </div>
          </Banner>
        ) : log.looked ? null : !log.declared ? (
          <Banner tone="warning">This survey holds no foreign keys yet, so the page can't tell whether other tables refer to this one. If one does, the copy fails unless the settings file gives that reference a fallback.</Banner>
        ) : (
          <p className="muted small">The database declares no foreign key to {table.name}. Datadouble hasn't searched every table for references the database doesn't declare.</p>
        )
      ) : null}
      {chosen === "keep" && !covered && long !== null ? <LongText table={table} fact={long} onOpen={onOpen} /> : null}
      {chosen === "keep" && !covered ? (
        <section className="stack tight" aria-label="Personal data in this table">
          <h3>Personal data in this table</h3>
          {fixed ? <span className="muted small">A policy decides this table. Only someone who decides across the survey can stop it.</span> : null}
          <Radio.Group className="options" disabled={locked || fixed} value={wants} onChange={(event) => { setPersonal(event.target.value as Personal); setProblem(null); }}>
            <div className="option">
              <Radio value="columns">Decide column by column</Radio>
            </div>
            {([["public_data", "Public data", "anyone can see it already"], ["false_alarm", "False alarm", "it isn't personal"]] as const).map(([value, label, hint]) => (
              <div key={value} className="option">
                <Radio value={value}>
                  <span>{label}</span>
                  <span className="hint">{hint}</span>
                </Radio>
                {wants === value ? (
                  <div className="option-body">
                    {whole?.method === value ? <span>{wholeReason}</span> : null}
                    {whole?.method === value ? null : (
                      <Field label={value === "public_data" ? "Why is it public?" : "Why isn't it personal?"} hint="It goes beside every column in the settings file. New columns get it too.">
                        <Input value={reason} onChange={(event) => { setReason(event.target.value); setProblem(null); }} />
                      </Field>
                    )}
                  </div>
                ) : null}
              </div>
            ))}
          </Radio.Group>
        </section>
      ) : null}
      {problem === null ? null : <Banner tone="danger">{problem}</Banner>}
      {chosen === "keep" ? (
        <Field label="Time column" hint={timeLive !== null ? `Decided by ${describeActor(timeLive.by)}` : time !== null ? `The survey picked it: ${timeReasons(time)}` : "The column that says when a row was written, for smaller copies"}>
          <Select disabled={locked} showSearch value={column ?? nowTime} onChange={setColumn} options={[{ value: "", label: "None" }, ...table.children.map((child) => ({ value: child.name, label: child.name }))]} />
        </Field>
      ) : null}
      {wants === "columns" && !locked && !covered ? (
        <Field label="Reason" hint="Optional. It stays in History.">
          <Input.TextArea rows={1} value={reason} onChange={(event) => setReason(event.target.value)} />
        </Field>
      ) : null}
      {detail ? <Why decision={detail.decisions.find((each) => each.id === about?.id)} detail={detail} /> : null}
      <section className="stack tight" aria-label="About this table">
        <h3>About this table</h3>
        <span className="muted code">{key}</span>
        {table.summary?.source ? <span className="muted">Source: {table.summary.source}</span> : null}
      </section>
    </SidePanel>
  );
}
