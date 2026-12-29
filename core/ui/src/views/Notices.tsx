/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Button } from "antd";
import type { ReactElement } from "react";
import type { Lock } from "../api/types.ts";
import { atStart, claimOn, describeActor, minutesLeft } from "../model/words.ts";
import { Banner } from "../parts/common.tsx";
import { lift, release } from "../session/actions.ts";
import { type Store, useStore } from "../session/store.ts";
import { decidedBy, held } from "../model/rows.ts";
import type { TreeNode } from "../model/tree.ts";

/** The locks that hold a subject, on itself or on what it is in. */
export function locksOn(store: Store, key: string): Lock[] {
  const ids = new Set(store.tree?.nodes.get(key)?.summary?.locks ?? []);
  return (store.access?.locks ?? []).filter((lock) => ids.has(lock.id) && (lock.lifted === null || lock.lifted === undefined));
}

/** Whether the person may lift a lock: the locker, an owner, or, for an agent's, anyone who decides there. */
export function mayLift(store: Store, lock: Lock): boolean {
  return store.isOwner() || lock.by.id === store.me?.actor.id || (lock.agents && lock.subject !== null && store.decides(lock.subject));
}

/**
 * Whether a lock keeps this person from changing a subject. A lock binds
 * everyone but its locker and the owners there, so someone who may lift an
 * agent's lock lifts it first.
 */
export function heldFrom(store: Store, key: string): boolean {
  return store.roleAt(key) !== "owner" && locksOn(store, key).some((lock) => lock.by.id !== store.me?.actor.id);
}

/** What a table, column or path says now, for a form that opened on something older. */
export function nowSays(node: TreeNode): string {
  const what = held(node);
  const by = decidedBy(node);
  return `In the copy now: ${what.text}${by === null ? "" : `, decided by ${by}`}.${what.suggested === null ? "" : ` Suggested: ${what.suggested}.`}`;
}

/** Says that the subject changed while a form was open, and lets the person choose what the form does. */
export function Moved({ now, onKeep, onRestart }: { now: string; onKeep: () => void; onRestart: () => void }): ReactElement {
  return (
    <Banner tone="danger">
      <div className="stack tight">
        <span className="strong">This changed while you were editing it</span>
        <span>{now} Nothing you chose here is saved yet.</span>
        <div className="row wrap">
          <Button size="small" onClick={onKeep}>
            Keep my choices
          </Button>
          <Button size="small" onClick={onRestart}>
            Start from the change
          </Button>
        </div>
      </div>
    </Banner>
  );
}

/** Who has claimed or locked the subject, at the top of any panel. */
export function Notices({ subject }: { subject: string }): ReactElement {
  const store = useStore();
  const claim = claimOn(store.survey?.claims, subject);
  const mine = claim?.actor.id === store.me?.actor.id;
  return (
    <>
      {claim === null ? null : (
        <Banner tone="warning">
          {mine ? "You claimed" : `${atStart(describeActor(claim.actor))} is working on`} {claim.subject}
          {claim.note ? `: ${claim.note}` : ""}. The claim ends in {minutesLeft(claim.expires_at, new Date())} minutes unless {mine ? "you keep" : "they keep"} working.{" "}
          {mine || store.isOwner() ? (
            <button type="button" className="link" onClick={() => void release(store, claim.subject)}>
              Release it
            </button>
          ) : null}
        </Banner>
      )}
      {locksOn(store, subject).map((lock) => (
        <Banner key={lock.id} tone="warning">
          <div className="row">
            <span className="grow">
              Locked by {describeActor(lock.by)}: {lock.reasoning}
            </span>
            {mayLift(store, lock) ? (
              <Button size="small" onClick={() => void lift(store, lock.id, lock.subject ?? subject)}>
                Unlock
              </Button>
            ) : null}
          </div>
        </Banner>
      ))}
    </>
  );
}
