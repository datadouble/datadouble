/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Checkbox, Input, Modal } from "antd";
import { type ReactElement, useEffect, useRef, useState } from "react";
import { post } from "../api/client.ts";
import type { BatchPlan, BatchSide } from "../api/types.ts";
import { batchChoice, describeTotal, leftFor, narrowedBy, type Ticks } from "../model/batch.ts";
import { describeChange, methodWords, plural, DISPOSITION_WORDS, listed } from "../model/words.ts";
import { Field } from "../parts/common.tsx";
import { useStore } from "../session/store.ts";

/** A side's decisions by kind: "25 Real, 2 Hash". */
function kinds(side: BatchSide): string {
  return listed(
    Object.entries(side.kinds).map(([kind, count]) => {
      const [channel, variant = channel ?? ""] = kind.split("/");
      return `${count} ${channel === "disposition" ? DISPOSITION_WORDS[variant as keyof typeof DISPOSITION_WORDS] : methodWords(variant)}`;
    }),
  );
}

/** Accept the suggestions and confirm what nobody reviewed, in a table, schema or database at once. */
export function AcceptAll({ scope, onClose }: { scope: string; onClose: () => void }): ReactElement | null {
  const store = useStore();
  const [plan, setPlan] = useState<BatchPlan | null>(null);
  /** The boxes the person ticked or cleared. The others follow the plan. */
  const [own, setOwn] = useState<Partial<Ticks>>({});
  const [reason, setReason] = useState("");
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  /** The reason the plan was made with: some suggestions can't be accepted without one, so it changes the plan. */
  const [planned, setPlanned] = useState<string | null>(null);
  const loaded = useRef(false);
  const said = reason.trim();
  // The batch takes what the tree showed when the dialog opened, whatever changes behind it.
  const [view] = useState(store.view);
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    let current = true;
    const filter = view.q.trim();
    const plans = async (): Promise<{ plan: BatchPlan }> => {
      if (said !== "") {
        await new Promise((resolve) => setTimeout(resolve, 400)); // until the person stops typing
      }
      return current ? post<{ plan: BatchPlan }>("accept", { scope, ...(filter === "" ? {} : { filter }), show: view.show, changed: view.changed, ...(said === "" ? {} : { reasoning: said }), dry_run: true }) : Promise.reject(new Error("the reason changed"));
    };
    plans()
      .then((answer) => {
        if (current) {
          setPlan(answer.plan);
          setPlanned(said);
          loaded.current = true;
        }
      })
      .catch((error: unknown) => {
        if (current) {
          store.failed(error, "Couldn't work out what to accept");
          if (!loaded.current) {
            onClose();
          }
        }
      });
    return () => {
      current = false;
    };
  }, [scope, view, store, onClose, asked, said]);
  if (plan === null) {
    return null;
  }
  const ticks: Ticks = { proposals: plan.proposals.count > 0 && (own.proposals ?? true), unreviewed: plan.unreviewed.count > 0 && (own.unreviewed ?? true) };
  const chosen = batchChoice(plan, ticks, typed);
  const send = async (): Promise<void> => {
    setBusy(true);
    let answer: { change?: number };
    try {
      answer = await post<{ change?: number }>("accept", {
        scope: plan.scope,
        ...(plan.filter ? { filter: plan.filter } : {}),
        show: view.show,
        changed: view.changed,
        ...ticks,
        ...(said === "" ? {} : { reasoning: said }),
        ...(plan.confirm === null ? {} : { confirm: typed.trim() }),
        digest: plan.digest,
      });
    } catch (error) {
      store.failed(error, "Nothing was accepted");
      setBusy(false);
      setAsked(asked + 1);
      return;
    }
    store.notify("done", `Accepted everything in ${plan.scope}`);
    onClose();
    await store.reload();
    const change = store.changes.find((each) => each.id === answer.change);
    if (change !== undefined) {
      store.notify("done", describeChange(change).text, change.can_undo ? { undo: change.id } : {});
    }
  };
  const side = (name: keyof Ticks, label: string): ReactElement => (
    <Checkbox checked={ticks[name]} disabled={plan[name].count === 0} onChange={(event) => setOwn({ ...own, [name]: event.target.checked })}>
      {label}
      {plan[name].count > 0 ? <span className="muted small"> {kinds(plan[name])}</span> : null}
    </Checkbox>
  );
  const narrowed = narrowedBy(view, plan.filter);
  const left = leftFor(plan.skipped);
  return (
    <Modal open title={`Accept all in ${plan.scope}`} okText="Accept all" okButtonProps={{ disabled: !chosen.ready || planned !== said, loading: busy }} onOk={() => void send()} onCancel={onClose}>
      <div className="stack">
        {narrowed === null ? null : <p className="banner warning">{narrowed}</p>}
        {side("proposals", `Accept ${plural(plan.proposals.count, "suggestion")}`)}
        {side("unreviewed", `Confirm ${plural(plan.unreviewed.count, "decision")} nobody reviewed`)}
        <p role="status" className="strong">
          {describeTotal(chosen)}
        </p>
        {left.length > 0 ? (
          <div className="why stack tight">
            <span className="strong">Left for you</span>
            {left.map((group) => (
              <span key={group.why} title={plan.skipped.map((skip) => `${skip.subject}: ${skip.reason}`).slice(0, 20).join("\n")}>
                {group.count} {group.why}: <span className="muted">{group.subjects.map((subject) => store.tree?.nodes.get(subject)?.name ?? subject).join(", ")}{group.count > group.subjects.length ? " and more" : ""}</span>
              </span>
            ))}
          </div>
        ) : null}
        <Field label="Reason" hint="Optional. It stays on every decision.">
          <Input value={reason} onChange={(event) => setReason(event.target.value)} />
        </Field>
        {plan.confirm === null ? null : (
          <Field label={`This covers the whole database. Type ${plan.confirm} to go on.`}>
            <Input autoComplete="off" value={typed} onChange={(event) => setTyped(event.target.value)} />
          </Field>
        )}
      </div>
    </Modal>
  );
}
