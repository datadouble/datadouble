/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { DeleteOutlined } from "@ant-design/icons";
import { Button, Input, InputNumber, Select } from "antd";
import { type ReactElement, useCallback, useEffect, useState } from "react";
import { get } from "../api/client.ts";
import type { Disposition, PatternMatch } from "../api/types.ts";
import { nameMatches } from "../model/keys.ts";
import { type DeadGroup, deadPatterns, type Pattern, patternsOf } from "../model/patterns.ts";
import { statusOf, tableOf } from "../model/tree.ts";
import { describeChoice, DISPOSITION_WORDS, plural } from "../model/words.ts";
import { Banner, Field, Status, WithReason } from "../parts/common.tsx";
import { Empty, Page, Sheet } from "../parts/layout.tsx";
import { useStore } from "../session/store.ts";
import { briefKey } from "../model/rows.ts";

type Found = PatternMatch | { error: string };

/** The tables a glob matches, asked of the session, which matches as a build does. Undefined while asking. */
function useMatches(glob: string, turn: number, wait = 0): Found | null | undefined {
  const [found, setFound] = useState<{ glob: string; turn: number; found: Found } | null>(null);
  useEffect(() => {
    if (glob === "") {
      return;
    }
    let current = true;
    const timer = setTimeout(() => {
      get<PatternMatch>(`patterns/preview?glob=${encodeURIComponent(glob)}`)
        .then((answer) => (current ? setFound({ glob, turn, found: answer }) : undefined))
        .catch((error: unknown) => (current ? setFound({ glob, turn, found: { error: error instanceof Error ? error.message : String(error) } }) : undefined));
    }, wait);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [glob, turn, wait]);
  return glob === "" ? null : found?.glob === glob ? found.found : undefined;
}

function newest(match: PatternMatch): string {
  return match.tables.map((table) => table.written).filter((written) => written !== null).sort().at(-1)?.slice(0, 10) ?? "Not known";
}

function PatternRow({ pattern, turn }: { pattern: Pattern; turn: number }): ReactElement {
  const store = useStore();
  const found = useMatches(pattern.glob, turn);
  const status = statusOf({ summary: pattern.summary, parent: null, level: "pattern", covered: null, kept: null });
  const brief = pattern.proposal ?? pattern.decision;
  const decides = store.decides(pattern.key);
  const { proposal } = pattern;
  const match = found && "tables" in found ? found : null;
  return (
    <tr>
      <td className="code">{pattern.glob}</td>
      <td>{brief === null ? "" : describeChoice(brief.choice)}</td>
      <td title={match?.tables.map((table) => table.table).slice(0, 30).join("\n")}>{match === null ? (found === undefined ? "…" : "Not known") : plural(match.tables.length, "table")}</td>
      <td>{match === null ? "" : newest(match)}</td>
      <td>{status === null ? null : <Status status={status} />}</td>
      <td>
        {decides ? (
          <div className="row" style={{ justifyContent: "flex-end" }}>
            {proposal === null ? null : (
              <>
                <Button size="small" type="primary" onClick={() => void store.write(`decisions/${proposal.id}/accept`, {}, pattern.key, `Accepted the pattern ${pattern.glob}`)}>
                  Accept
                </Button>
                <WithReason key={briefKey(proposal)} title={`Reject ${pattern.glob}?`} action="Reject" required onReason={(reasoning) => void store.write(`decisions/${proposal.id}/reject`, { reasoning }, pattern.key, `Rejected the pattern ${pattern.glob}`)}>
                  <Button size="small">Reject</Button>
                </WithReason>
              </>
            )}
            {pattern.decision === null ? null : (
              <WithReason title={`Remove ${pattern.glob}? The tables it matches then need a decision of their own.`} action="Remove" required={false} onReason={(reasoning) => void store.write("patterns/remove", { glob: pattern.glob, ...(reasoning === "" ? {} : { reasoning }) }, pattern.key, `Removed the pattern ${pattern.glob}`).then(() => store.reload())}>
                <Button size="small" type="text" icon={<DeleteOutlined />} aria-label={`Remove ${pattern.glob}`} />
              </WithReason>
            )}
          </div>
        ) : null}
      </td>
    </tr>
  );
}

function NewPattern({ onAdded }: { onAdded: () => void }): ReactElement {
  const store = useStore();
  const [glob, setGlob] = useState("");
  const [disposition, setDisposition] = useState<Disposition>("exclude");
  const [reason, setReason] = useState("");
  const [refused, setRefused] = useState<string | null>(null);
  const [turn, setTurn] = useState(0);
  const typed = glob.trim();
  const found = useMatches(typed, turn, 250);
  const add = async (): Promise<void> => {
    const done = await store.write("patterns", { glob: typed, disposition, ...(reason.trim() === "" ? {} : { reasoning: reason.trim() }) }, `pattern/${typed}`, `Added the pattern ${typed}`, { refused: setRefused });
    if (done) {
      setGlob("");
      setReason("");
      setRefused(null);
      setTurn(turn + 1);
      await store.reload();
      onAdded();
    }
  };
  return (
    <Sheet title="New pattern" about="One choice for every table whose name matches, now and later.">
      <div className="pad stack" style={{ maxWidth: 560 }}>
        <Field label="Pattern" hint="* stands for any characters. The session matches as a build does: part by part from the right, with the settings file's case setting.">
          <Input className="code" placeholder="*_old" value={glob} onChange={(event) => { setGlob(event.target.value); setRefused(null); }} />
        </Field>
        <Field label="In the copy">
          <Select<Disposition> value={disposition} onChange={setDisposition} options={(["exclude", "structure_only"] as const).map((value) => ({ value, label: DISPOSITION_WORDS[value] }))} />
        </Field>
        <div aria-live="polite" className="stack tight">
          <span className="strong">Would match</span>
          {found === null ? <span className="muted">Type a pattern to see the tables it matches.</span> : null}
          {found === undefined ? <span className="muted">Matching…</span> : null}
          {found && "error" in found ? <Banner tone="danger">{found.error}</Banner> : null}
          {found && "tables" in found ? (
            <>
              <span>{plural(found.tables.length, "table")}</span>
              {found.kept_by_name.length > 0 ? <Banner tone="warning">The settings file or a person keeps {found.kept_by_name.join(", ")} by name. The pattern covers {found.kept_by_name.length === 1 ? "it" : "them"} all the same, unless a person decided to keep {found.kept_by_name.length === 1 ? "it" : "them"}. Then the session refuses the pattern.</Banner> : null}
              {found.tables.slice(0, 12).map((table) => (
                <span key={table.table}>
                  <span className="code">{table.table}</span> <span className="muted small">{table.written ? `newest write ${table.written.slice(0, 10)}` : "no time column"}</span>
                </span>
              ))}
              {found.tables.length > 12 ? <span className="muted">and {found.tables.length - 12} more</span> : null}
            </>
          ) : null}
        </div>
        <Field label="Reason" hint="Optional. It stays in History.">
          <Input value={reason} onChange={(event) => setReason(event.target.value)} />
        </Field>
        {refused === null ? null : <Banner tone="danger">{refused}</Banner>}
        <div>
          <Button type="primary" disabled={typed === ""} onClick={() => void add()}>
            Add pattern
          </Button>
        </div>
      </div>
    </Sheet>
  );
}

/** Patterns for tables nobody writes to and no code uses. */
function DeadTables(): ReactElement {
  const store = useStore();
  const [days, setDays] = useState<number | null>(365);
  const [busy, setBusy] = useState(false);
  const [found, setFound] = useState<{ groups: DeadGroup[]; days: number; since: string } | null>(null);
  const look = async (): Promise<void> => {
    setBusy(true);
    try {
      const all = await get<PatternMatch>("patterns/preview?glob=*");
      const used = new Set<string>();
      for (const use of (store.code?.code ?? []).flatMap((base) => base.uses)) {
        const node = store.tree?.nodes.get(use.subject);
        const key = node === undefined ? null : tableOf(node)?.key ?? null;
        if (key !== null) {
          used.add(key);
        }
      }
      const wanted = days ?? 365;
      const cutoff = new Date(Date.now() - wanted * 86_400_000);
      setFound({ groups: deadPatterns(all.tables, used, cutoff), days: wanted, since: cutoff.toISOString().slice(0, 10) });
    } catch (error) {
      store.failed(error, "Couldn't look for unused tables");
    }
    setBusy(false);
  };
  const suggest = async (groups: DeadGroup[], since: string): Promise<void> => {
    let count = 0;
    for (const group of groups) {
      const reasoning = `${group.tables.length} tables matching ${group.glob} have had no write since ${since}${store.code === null ? "" : ", and no code base uses them"}.`;
      if (await store.write("decisions", { subject: `pattern/${group.glob}`, choice: { channel: "disposition", disposition: "exclude" }, reasoning }, `pattern/${group.glob}`, null)) {
        count += 1;
      }
    }
    if (count === groups.length) {
      store.notify("done", `Suggested ${plural(count, "pattern")}`);
      setFound(null);
    }
  };
  return (
    <Sheet title="Unused tables" about="Groups of tables with no recent write and no use in code.">
      <div className="pad stack">
        <div className="row">
          No write in
          <InputNumber aria-label="Days without a write" min={1} precision={0} value={days} onChange={setDays} suffix="days" style={{ width: 130 }} />
          <Button loading={busy} onClick={() => void look()}>
            Look for them
          </Button>
        </div>
        {found === null ? null : (
          <div className="stack tight" role="status">
            {store.code === null ? <span className="muted">The session has no code bases, so the page didn't check whether code uses the tables.</span> : null}
            {found.groups.length === 0 ? <span>No group of two or more tables has gone {found.days} days without a write.</span> : null}
            {found.groups.map((group) => (
              <span key={group.glob}>
                <span className="code">{group.glob}</span> matches {group.tables.length} tables, newest write {group.newest?.slice(0, 10) ?? "not known"}
              </span>
            ))}
            {found.groups.length > 0 ? (
              <div>
                <Button onClick={() => void suggest(found.groups, found.since)}>Suggest {found.groups.length === 1 ? "it" : `these ${found.groups.length}`}</Button>
              </div>
            ) : null}
          </div>
        )}
      </div>
    </Sheet>
  );
}

export function Patterns(): ReactElement {
  const store = useStore();
  const [filter, setFilter] = useState("");
  const [turn, setTurn] = useState(0);
  const again = useCallback(() => setTurn((before) => before + 1), []);
  const all = patternsOf(store.tree?.others["pattern"] ?? []);
  const shown = all.filter((pattern) => nameMatches(filter, pattern.glob));
  return (
    <Page title="Table patterns">
      <Sheet title="Patterns" extra={all.length > 5 ? <Input.Search allowClear aria-label="Find a pattern" placeholder="Find a pattern" style={{ width: 220 }} value={filter} onChange={(event) => setFilter(event.target.value)} /> : null}>
        {shown.length === 0 ? (
          <Empty>{all.length === 0 ? "No table patterns yet." : "No pattern matches."}</Empty>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table className="grid">
              <thead>
                <tr>
                  {["Pattern", "In the copy", "Matches", "Newest write", "Status"].map((title) => (
                    <th key={title} scope="col">
                      {title}
                    </th>
                  ))}
                  <th scope="col">
                    <span className="hidden">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {shown.map((pattern) => (
                  <PatternRow key={pattern.key} pattern={pattern} turn={turn} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Sheet>
      {store.decides("pattern/") ? <NewPattern onAdded={again} /> : null}
      <DeadTables />
    </Page>
  );
}
