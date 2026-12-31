/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Checkbox } from "antd";
import { type ReactElement, useState } from "react";
import type { ReferenceInSize, SizesChoice } from "../api/types.ts";
import { clearedLines, type Edges, followLines, type Line, withCleared, withFollow } from "../model/follows.ts";
import { useStore } from "../session/store.ts";
import { useEstimates } from "./Largest.tsx";

function Row({ line, onChange }: { line: Line; onChange: (on: boolean) => void }): ReactElement {
  const store = useStore();
  const { child } = line;
  return (
    <div className="stack tight">
      <Checkbox checked={line.on} disabled={line.fixed} onChange={(event) => onChange(event.target.checked)}>
        <span className="code" style={{ overflowWrap: "anywhere" }}>{line.label}</span>
      </Checkbox>
      <div className="second" style={{ paddingLeft: 24 }}>
        {line.why.map((each) => (
          <div key={each}>{each}</div>
        ))}
        {line.fixed ? <div>Set by a size this one is built on, or by the settings file.</div> : null}
        {child === null ? null : (
          <button type="button" className="link" onClick={() => store.openSubject(child, true)}>
            Open the column
          </button>
        )}
      </div>
    </div>
  );
}

/**
 * The references a size follows, leaves out and clears, each with why and what
 * it adds. The session answers for the settings as they stand, saved or not.
 */
export function References({ name, saved, choice, edges, before, onEdges }: { name: string; saved: boolean; choice: Omit<SizesChoice, "channel">; edges: Edges; before: string[]; onEdges: (edges: Edges) => void }): ReactElement | null {
  const store = useStore();
  const answer = useEstimates(store, { draft: { ...(saved ? { size: name } : {}), choice, limit: 1, references: true } })["draft"];
  const entries: ReferenceInSize[] = answer !== undefined && "estimate" in answer ? (answer.estimate.references ?? []) : [];
  const followed = edges.follow ?? (answer !== undefined && "estimate" in answer ? (answer.estimate.follow ?? []) : []);
  const [seen, setSeen] = useState<string[]>([]);
  const follows = followLines(edges, entries, followed, seen);
  const cleared = clearedLines(edges, entries, before);
  const follow = (edge: string, on: boolean): void => {
    setSeen((last) => [...new Set([...last, edge])]);
    onEdges(withFollow(edges, entries, followed, edge, on));
  };
  if (follows.length === 0 && cleared.length === 0) {
    return null;
  }
  return (
    <section className="stack" aria-label="Rows that come along">
      <h3>Rows that come along</h3>
      {follows.length === 0 ? null : (
        <>
          <span className="muted small">With each row, copy the rows that refer to it in:</span>
          {follows.map((line) => (
            <Row key={line.edge} line={line} onChange={(on) => follow(line.edge, on)} />
          ))}
        </>
      )}
      {cleared.length === 0 ? null : (
        <>
          <span className="muted small">Don't copy a row only because one of these names it. Clear the column instead:</span>
          {cleared.map((line) => (
            <Row key={line.edge} line={line} onChange={(on) => onEdges(withCleared(edges, line.edge, on))} />
          ))}
        </>
      )}
    </section>
  );
}
