/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Button, Input, Select } from "antd";
import { type ReactElement, useState } from "react";
import type { Choice, Question } from "../api/types.ts";
import { subjectsOf, type TreeNode } from "../model/tree.ts";
import { atStart, describeActor, describeChoice, exampleOf, mayAnswer } from "../model/words.ts";
import { answer, choose, nameOf } from "../session/actions.ts";
import { useStore } from "../session/store.ts";
import { Notices } from "./Notices.tsx";

/** One question, about a subject or, with no `subject`, about the whole survey. */
export function Asked({ subject, name, question }: { subject: string | null; name: string; question: Question }): ReactElement {
  const store = useStore();
  const [words, setWords] = useState("");
  const [busy, setBusy] = useState(false);
  const key = subject ?? "";
  const open = question.status === "open";
  const may = mayAnswer(question, store.roleAt(subject));
  const act = (work: Promise<boolean>): void => {
    setBusy(true);
    void work.finally(() => setBusy(false));
  };
  const pick = (choice: Choice): void => {
    if (choice.channel === "handling" && choice.method === "public_data" && words.trim() === "") {
      store.go({ subject: key, panel: "settings" });
      store.notify("warn", "Public data needs a reason, which stays beside the column. Choose it here and say why.");
      return;
    }
    act(choose(store, key, name, choice, words.trim() || `Picked ${describeChoice(choice)} in answer to the question`));
  };
  return (
    <section className={`card${open ? " focus" : ""}`} aria-label={`A question about ${name}`}>
      {subject === null ? null : (
        <button type="button" className="link small" onClick={() => store.go({ subject })}>
          {name}
        </button>
      )}
      <p>{question.question}</p>
      <span className="muted small">
        {atStart(describeActor(question.asked_by))} asked{question.to === "role/owner" ? " an owner" : question.to === "role/decider" ? " whoever decides here" : question.to ? ` ${question.to}` : ""}
      </span>
      {open ? (
        <>
          {(question.choices ?? []).map((choice) => {
            const example = choice.channel === "handling" ? exampleOf(choice) : null;
            return (
              <Button key={describeChoice(choice)} disabled={busy} style={{ height: "auto", padding: "6px 12px", justifyContent: "space-between", whiteSpace: "normal" }} onClick={() => pick(choice)}>
                <span>{store.decides(key) ? describeChoice(choice) : `Suggest ${describeChoice(choice)}`}</span>
                {example === null ? null : <span className="synthetic muted small">{example}</span>}
              </Button>
            );
          })}
          {may ? (
            <>
              <Input.TextArea aria-label="Your answer" placeholder="Your answer" rows={2} value={words} onChange={(event) => setWords(event.target.value)} />
              <div className="row wrap">
                <Button type={(question.choices ?? []).length > 0 ? "default" : "primary"} disabled={words.trim() === "" || busy} onClick={() => act(answer(store, subject, question, words.trim()))}>
                  Answer
                </Button>
                {(question.choices ?? []).length === 0 && subject !== null ? <Button onClick={() => store.go({ subject: key, panel: "settings" })}>Change…</Button> : null}
              </div>
            </>
          ) : (
            <span className="muted small">Only {question.to === "role/owner" ? "an owner" : "someone who decides here"} can answer it.</span>
          )}
          {question.asked_by.id === store.me?.actor.id ? (
            <button type="button" className="link small" onClick={() => act(store.write(`questions/${question.id}/withdraw`, { reasoning: "Withdrawn by the person who asked" }, subject, "Withdrew the question"))}>
              Withdraw it
            </button>
          ) : null}
        </>
      ) : (
        <p className="why">{question.answer ? `${question.answered_by ? atStart(describeActor(question.answered_by)) : "Someone"} answered: ${question.answer}` : question.status === "withdrawn" ? "Withdrawn" : "Settled by a decision"}</p>
      )}
    </section>
  );
}

const TO = [
  { value: "", label: "Anyone" },
  { value: "role/decider", label: "Whoever decides here" },
  { value: "role/owner", label: "An owner" },
];

export function Questions({ table, node }: { table: TreeNode; node: TreeNode }): ReactElement {
  const store = useStore();
  const [question, setQuestion] = useState("");
  const [to, setTo] = useState("");
  // Any subject with an open question, and the one in view, whose answered ones show too.
  const asked = subjectsOf(table).filter((each) => each.key !== null && ((each.summary?.questions.length ?? 0) > 0 || each === node));
  const all = asked.flatMap((each) => (store.detail(each.key ?? "")?.questions ?? []).map((found) => ({ node: each, question: found })));
  const open = all.filter((each) => each.question.status === "open");
  const settled = all.filter((each) => each.question.status !== "open").reverse();
  const key = node.key ?? "";
  const ask = async (): Promise<void> => {
    const words = question.trim();
    if (await store.write("questions", { subject: key, question: words, reasoning: words, ...(to === "" ? {} : { to }) }, key, "Asked the question")) {
      setQuestion("");
    }
  };
  return (
    <>
      <Notices subject={key} />
      {open.length === 0 ? <p className="muted">No open questions.</p> : null}
      {open.map((each) => (
        <Asked key={each.question.id} subject={each.node.key} name={nameOf(each.node)} question={each.question} />
      ))}
      <section className="card" aria-label="Ask a question">
        <h3>Ask about {nameOf(node)}</h3>
        <Input.TextArea aria-label="Your question" placeholder="Your question" rows={2} value={question} onChange={(event) => setQuestion(event.target.value)} />
        <div className="row">
          <Select aria-label="Who to ask" className="grow" value={to} options={TO} onChange={setTo} />
          <Button disabled={question.trim() === ""} onClick={() => void ask()}>
            Ask
          </Button>
        </div>
        <span className="muted small">They see it here when they next open the page. No message is sent.</span>
      </section>
      {settled.length > 0 ? <h3>Answered</h3> : null}
      {settled.map((each) => (
        <Asked key={each.question.id} subject={each.node.key} name={nameOf(each.node)} question={each.question} />
      ))}
    </>
  );
}
