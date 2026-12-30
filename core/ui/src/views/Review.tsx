/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CheckOutlined } from "@ant-design/icons";
import { Button, Input } from "antd";
import { type ReactElement, useState } from "react";
import type { Brief, Decision, Detail, Disposition } from "../api/types.ts";
import { agreeWith, briefKey, held, mainChannel, mayDecide, suggestionFor } from "../model/rows.ts";
import { currentLive, nextWaitingTable, subjectsOf, type TreeNode, waitingSubjects } from "../model/tree.ts";
import { atStart, contextOf, describeActor, describeChoice, describeEvidence, describeSeq, describeSupporters, exampleOf, latestVerdict, plural, shortTime, whySuggested } from "../model/words.ts";
import { HeldWords, Status, Trace } from "../parts/common.tsx";
import { NodeIcon } from "../parts/icons.tsx";
import { agree, nameOf, reject } from "../session/actions.ts";
import { useStore } from "../session/store.ts";
import { heldFrom, Notices } from "./Notices.tsx";
import { structureOf } from "./Rules.tsx";

/** Why a decision was suggested or made, in plain words, with the numbers on hover. */
export function Why({ decision, detail }: { decision: Decision | undefined; detail: Detail }): ReactElement | null {
  const verdict = latestVerdict(detail.facts);
  const context = contextOf(detail);
  // The survey's own reasoning is the judge's verdict with its numbers, which the line below says in words.
  // What shortening saves is in neither, so a suggestion to shorten keeps its reasoning.
  const shortens = decision?.choice.channel === "handling" && Boolean(decision.choice.rule?.shorten);
  const numbered = decision?.proposed_by.kind === "session" && verdict !== null && !shortens ? decision.reasoning : null;
  const reasoning = numbered === null ? decision?.reasoning ?? null : null;
  const evidence = (decision?.evidence ?? []).map((item) => describeEvidence(item, context));
  const supporters = describeSupporters(decision?.supporters);
  if (reasoning === null && verdict === null && evidence.length === 0) {
    return null;
  }
  return (
    <div className="why stack tight">
      <span className="strong">Why</span>
      {reasoning === null ? null : <span>{atStart(reasoning)}</span>}
      {verdict === null || reasoning?.includes(verdict.fact.reason ?? "\0") ? null : <Trace said={whySuggested(verdict)} />}
      {evidence.map((said) => (
        <span key={`${said.title}${said.text}`} className="small">
          <Trace said={said} />
        </span>
      ))}
      {supporters === null ? null : <span className="small">{supporters}</span>}
    </div>
  );
}

/** What changed under an outdated decision. */
export function Changed({ decision, detail }: { decision: Decision; detail: Detail }): ReactElement {
  const context = contextOf(detail);
  return (
    <div className="banner warning stack tight">
      <span className="strong">What changed since it was decided</span>
      {decision.stale.map((seq) => (
        <Trace key={seq} said={describeSeq(seq, context)} />
      ))}
    </div>
  );
}

/** The decision or suggestion a card is about: the one its button acts on, else the newest. */
function aboutOf(node: TreeNode): Brief | null {
  const way = agreeWith(node);
  return way?.act === "accept" ? way.decision : (node.status === "proposed" ? suggestionFor(node) : null) ?? currentLive(node.summary, mainChannel(node));
}

const COPY: Record<Disposition, string> = { keep: "Copy it with rows?", structure_only: "Copy it empty?", exclude: "Leave it out of the copy?" };

function title(node: TreeNode, about: Brief | null): string {
  const what = held(node);
  if (about !== null && about.choice.channel !== mainChannel(node)) {
    return `${atStart(describeChoice(about.choice))}: is that ${about.stale ? "still " : ""}right?`;
  }
  switch (node.status) {
    case "question":
      return (node.summary?.questions.length ?? 0) === 1 ? "It has a question" : "It has questions";
    case "stale":
      return `Is ${what.text} still right?`;
    case "proposed":
      if (node.level === "table") {
        return COPY[about?.choice.channel === "disposition" ? about.choice.disposition : "keep"];
      }
      return what.suggested === null ? `Keep ${what.text}?` : `Change to ${what.suggested}?`;
    case "unresolved":
      return "It isn't settled";
    default:
      if (node.level === "table") {
        return `${what.text}: is that right?`;
      }
      return what.warning === null ? `Is ${what.text} right?` : "What should the copy hold?";
  }
}

function ReviewCard({ node, onDone }: { node: TreeNode; onDone: () => void }): ReactElement {
  const store = useStore();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const key = node.key ?? "";
  const detail = store.detail(key);
  const way = agreeWith(node);
  const what = held(node);
  const about = aboutOf(node);
  const proposal = node.status === "proposed" && about?.status === "proposed" ? about : null;
  const decision = detail?.decisions.find((each) => each.id === about?.id);
  const decides = mayDecide(store.roleAt(key));
  const locked = heldFrom(store, key);
  const choice = about?.choice.channel === "handling" ? about.choice : null;
  const written = detail?.facts.findLast((record) => record.fact.fact === "example" && !record.contradicted)?.fact;
  const example = choice === null ? null : choice.method === "fake" && written?.fact === "example" ? written.example : exampleOf(choice);
  const act = (work: Promise<boolean>): void => {
    const from = store.view.subject;
    setBusy(true);
    // Someone who moved on while the session answered stays where they went.
    void work.then((done) => (done && store.view.subject === from ? onDone() : undefined)).finally(() => setBusy(false));
  };
  return (
    <section className="card focus" aria-label={`${nameOf(node)} to review`}>
      <div className="row">
        <NodeIcon node={node} kind={structureOf(detail)?.type ?? null} />
        <span className="strong cut">{nameOf(node)}</span>
        <span className="muted small grow cut">{structureOf(detail)?.type}</span>
        {node.status === null ? null : <Status status={node.status} />}
      </div>
      <h2>{title(node, about)}</h2>
      <dl className="pairs">
        <dt>Now</dt>
        <dd>
          <HeldWords held={{ ...what, suggested: null }} />
        </dd>
        {proposal === null ? null : (
          <>
            <dt>Suggested</dt>
            <dd>{atStart(describeChoice(proposal.choice))}</dd>
            <dt>By</dt>
            <dd title={`${shortTime(proposal.at)} UTC`}>{atStart(describeActor(proposal.by))}</dd>
          </>
        )}
        {example === null ? null : (
          <>
            <dt>Example</dt>
            <dd className="synthetic">{example}</dd>
          </>
        )}
      </dl>
      {detail && node.status === "stale" && decision ? <Changed decision={decision} detail={detail} /> : null}
      {detail ? <Why decision={decision} detail={detail} /> : <span className="muted small">Reading why…</span>}
      {proposal !== null && decides && !locked ? (
        <label className="field">
          <span className="small muted">Reason, needed to reject</span>
          <Input value={reason} placeholder="Why?" onChange={(event) => setReason(event.target.value)} />
        </label>
      ) : null}
      <div className="row wrap">
        {proposal !== null && decides && !locked ? (
          <Button disabled={reason.trim() === "" || busy} onClick={() => act(reject(store, node, proposal, reason.trim()))}>
            Reject
          </Button>
        ) : null}
        {node.status === "question" ? (
          <Button type="primary" onClick={() => store.go({ subject: key, panel: "questions" })}>
            Open the question
          </Button>
        ) : (
          <Button onClick={() => store.go({ subject: key, panel: "settings" })}>{decides ? "Change…" : "Suggest a change…"}</Button>
        )}
        {way !== null && way.act !== "open" && decides && !locked ? (
          <Button type="primary" loading={busy} onClick={() => act(agree(store, node))}>
            {way.verb}
          </Button>
        ) : null}
      </div>
    </section>
  );
}

/** Put text on the clipboard, which a browser offers only over HTTPS or on localhost. */
async function copyText(text: string): Promise<void> {
  await navigator.clipboard.writeText(text);
}

/** Nothing waits in any table: how to take the decisions out of the session. */
function PullCard(): ReactElement {
  const store = useStore();
  const pulled = store.survey?.pulled;
  const command = `datadouble refine pull --url ${location.origin} --to specs`;
  return (
    <section className="card done" aria-label="Everything is decided">
      <h2>Everything is decided</h2>
      <p>Pull writes the decisions into the settings files in your repository. Run it there:</p>
      <pre>{command}</pre>
      <div className="row">
        <Button onClick={() => void copyText(command).then(() => store.notify("done", "Copied the command")).catch(() => store.notify("warn", "This browser doesn't let the page copy. Select the command instead."))}>Copy the command</Button>
        {pulled ? <span className="muted small">{`Last pulled ${shortTime(pulled.at)} UTC by ${pulled.by}`}</span> : null}
      </div>
    </section>
  );
}

export function Review({ table, onOpen }: { table: TreeNode; onOpen: (key: string) => void }): ReactElement {
  const store = useStore();
  const waiting = waitingSubjects(table);
  const all = subjectsOf(table).filter((node) => node.status !== null);
  const decided = all.filter((node) => !waiting.includes(node));
  const at = Math.max(0, waiting.findIndex((node) => node.key === store.view.subject));
  const node = waiting[at];
  const next = store.tree === null ? null : nextWaitingTable(store.tree, table.key);
  const move = (to: TreeNode | undefined): void => {
    if (to?.key) {
      store.go({ subject: to.key });
    }
  };
  return (
    <>
      <Notices subject={node?.key ?? table.key ?? ""} />
      <div className="stack tight">
        <div className="row">
          <span className="grow small muted">
            {decided.length} of {all.length} decided
          </span>
          {waiting.length > 1 ? (
            <button type="button" className="link small" onClick={() => move(waiting[(at + 1) % waiting.length])}>
              Skip to the next
            </button>
          ) : null}
        </div>
        <span className="meter" style={{ width: "100%", margin: 0 }}>
          <i style={{ width: `${all.length === 0 ? 100 : (100 * decided.length) / all.length}%` }} />
        </span>
      </div>
      {node === undefined ? (
        next === null ? (
          <PullCard />
        ) : (
          <section className="card done" aria-label="Done">
            <h2 className="row">
              <CheckOutlined className="ok" /> Nothing waits in {table.name}
            </h2>
            <div>
              <Button type="primary" onClick={() => onOpen(next.key ?? "")}>
                Next: {next.name}
              </Button>
            </div>
          </section>
        )
      ) : (
        <ReviewCard key={`${node.key}:${briefKey(aboutOf(node))}`} node={node} onDone={() => move(waiting[at + 1] ?? waiting[at - 1])} />
      )}
      {decided.length > 0 ? (
        <div className="stack tight">
          <h3>Decided</h3>
          {decided.slice(0, 50).map((each) => (
            <button key={each.id} type="button" className="bare row" onClick={() => move(each)}>
              <NodeIcon node={each} />
              <span className="grow cut">{nameOf(each)}</span>
              <span className="muted small cut" style={{ maxWidth: "50%" }}>
                {held(each).text}
              </span>
            </button>
          ))}
          {decided.length > 50 ? <span className="muted small">and {plural(decided.length - 50, "more", "more")}</span> : null}
        </div>
      ) : null}
    </>
  );
}
