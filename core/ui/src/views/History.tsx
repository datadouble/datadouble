/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Checkbox } from "antd";
import { type ReactElement, useState } from "react";
import type { SurveyEvent } from "../api/types.ts";
import { contextOf, describeEvent, isScan } from "../model/words.ts";
import { Trace } from "../parts/common.tsx";
import { useStore } from "../session/store.ts";
import { Notices } from "./Notices.tsx";

export function History({ subject }: { subject: string }): ReactElement {
  const store = useStore();
  const [scans, setScans] = useState(false);
  const detail = store.detail(subject);
  const events = (detail?.events ?? []).filter((event) => scans || !isScan(event)).reverse();
  const days = new Map<string, SurveyEvent[]>();
  for (const event of events) {
    const day = event.at.slice(0, 10);
    days.set(day, [...(days.get(day) ?? []), event]);
  }
  const context = contextOf(detail ?? null);
  return (
    <>
      <Notices subject={subject} />
      <Checkbox checked={scans} onChange={(event) => setScans(event.target.checked)}>
        Show scans and suggestions
      </Checkbox>
      {detail === undefined ? <p className="muted">Reading…</p> : null}
      {detail === null ? <p className="muted">The page couldn't read it, or the survey has nothing about it.</p> : null}
      {detail && events.length === 0 ? <p className="muted">Nobody has decided anything here yet.</p> : null}
      {[...days].map(([day, found]) => (
        <section key={day} className="stack" aria-label={day}>
          <h3 className="day">{new Date(`${day}T00:00:00Z`).toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric", timeZone: "UTC" })}</h3>
          <ul className="trail">
            {found.map((event) => (
              <li key={event.seq} className="stack tight">
                <span className="row" style={{ alignItems: "flex-start" }}>
                  <span className="grow">
                    <Trace said={describeEvent(event, context)} />
                  </span>
                  <span className="muted small">{event.at.slice(11, 16)}</span>
                </span>
                {event.reasoning && event.reasoning !== event.question && event.reasoning !== event.answer ? <span className="muted small">{event.reasoning}</span> : null}
              </li>
            ))}
          </ul>
        </section>
      ))}
    </>
  );
}
