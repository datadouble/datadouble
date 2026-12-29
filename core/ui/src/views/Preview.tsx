/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CloseOutlined, ExpandOutlined, ShrinkOutlined } from "@ant-design/icons";
import { Button, Checkbox, Modal, Segmented, Select } from "antd";
import { type KeyboardEvent, type ReactElement, type ReactNode, useEffect, useRef, useState } from "react";
import { ApiError, get } from "../api/client.ts";
import type { Cell, PreviewAnswer, PreviewColumn, PreviewRow } from "../api/types.ts";
import { type CellAt, cellView, moveCell, previewColumns, previewNote, ruleWords, type RulesMode, type ShownColumn, sizeLabel, type ValuesMode } from "../model/preview.ts";
import type { TreeNode } from "../model/tree.ts";
import { DISPOSITION_WORDS, plural } from "../model/words.ts";
import { Banner } from "../parts/common.tsx";
import { useStore } from "../session/store.ts";

interface Sample {
  id: string;
  sampled: number;
  columns: PreviewColumn[];
  rows: PreviewRow[];
  next: number | null;
  disposition: PreviewAnswer["disposition"];
}

const RULES: { value: RulesMode; label: string }[] = [
  { value: "none", label: "No masking" },
  { value: "spec", label: "As decided so far" },
  { value: "proposals", label: "With suggestions accepted" },
];

function JsonTree({ value, name }: { value: unknown; name?: string }): ReactElement {
  const label: ReactNode = name === undefined ? null : <span className="muted">{name}: </span>;
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    return (
      <details open>
        <summary>
          {label}
          {Array.isArray(value) ? `[ ${entries.length} ]` : `{ ${entries.length} }`}
        </summary>
        {entries.map(([key, each]) => (
          <JsonTree key={key} name={key} value={each} />
        ))}
      </details>
    );
  }
  return (
    <div>
      {label}
      {JSON.stringify(value)}
    </div>
  );
}

function Whole({ cell }: { cell: Cell | undefined }): ReactElement {
  const view = cellView(cell);
  if (view.json !== undefined) {
    return (
      <div className={`json code${view.standIn ? " synthetic" : ""}`}>
        <JsonTree value={view.json} />
      </div>
    );
  }
  if (view.kind !== "text") {
    return <p className="muted">{view.text}</p>;
  }
  return (
    <>
      <pre className={view.standIn ? "synthetic" : ""}>{cell?.value}</pre>
      <span className="muted small">{sizeLabel(cell?.value?.length ?? 0)}</span>
    </>
  );
}

function Inspector({ shown, row, onClose }: { shown: ShownColumn; row: PreviewRow; onClose: () => void }): ReactElement {
  const cell = row.omitted ? undefined : row.cells[shown.index];
  return (
    <aside className="inspector stack" aria-label="The whole value">
      <div className="row">
        <span className="strong grow cut">{shown.column.name}</span>
        <Button type="text" size="small" icon={<CloseOutlined />} aria-label="Close the value" onClick={onClose} />
      </div>
      <span className="muted small">
        Row {row.row}, {ruleWords(shown.column)}
      </span>
      {cell?.before === undefined ? null : (
        <>
          <span className="strong">Before</span>
          <Whole cell={cell.before} />
          <span className="strong">After</span>
        </>
      )}
      <Whole cell={cell} />
      {cell?.stand_in || cell?.before?.stand_in ? <span className="muted small">Italic is synthetic: it stands in for the real value and has its shape.</span> : null}
    </aside>
  );
}

function Consent({ table, onAgree, onClose }: { table: string; onAgree: () => void; onClose: () => void }): ReactElement {
  const [ticked, setTicked] = useState([false, false]);
  return (
    <Modal open title="Show real values?" okText="Show real values" okButtonProps={{ danger: true, disabled: !ticked.every(Boolean) }} cancelText="Keep synthetic" onOk={onAgree} onCancel={onClose}>
      <div className="stack">
        <p>
          Real values from <span className="strong">{table}</span> will appear in this browser. Tick both to go on.
        </p>
        <Checkbox checked={ticked[0]} onChange={(event) => setTicked([event.target.checked, ticked[1]!])}>
          This browser, and the computer it runs on, may show personal data from this source.
        </Checkbox>
        <Checkbox checked={ticked[1]} onChange={(event) => setTicked([ticked[0]!, event.target.checked])}>
          I will keep it from leaking, through a shared screen, a screenshot, an extension or an unlocked computer.
        </Checkbox>
        <p className="muted small">The session records that you looked: the table and the number of rows, never a value. The page keeps the rows only while they are on screen. You are asked once each time the page loads.</p>
      </div>
    </Modal>
  );
}

export function Preview({ table, wide, onWide }: { table: TreeNode; wide: boolean; onWide: (wide: boolean) => void }): ReactElement {
  const store = useStore();
  const key = table.key ?? "";
  const [rules, setRules] = useState<RulesMode>("spec");
  const [values, setValues] = useState<ValuesMode>("synthetic");
  const [sample, setSample] = useState<Sample | null>(null);
  const [realAllowed, setRealAllowed] = useState(false);
  const [only, setOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [at, setAt] = useState<CellAt>({ row: 0, column: 0 });
  const [inspecting, setInspecting] = useState(false);
  const [widths, setWidths] = useState<Record<string, number>>({});
  const grid = useRef<HTMLTableElement>(null);
  const latest = useRef(0);
  useEffect(() => () => {
    latest.current += 1;
  }, []);

  const read = async (wanted: { rules: RulesMode; values: ValuesMode }, from: Sample | null, more: boolean): Promise<void> => {
    latest.current += 1;
    const turn = latest.current;
    const fetchPart = (id: string | null, offset: number): Promise<PreviewAnswer> => {
      const params = new URLSearchParams({ ...wanted, offset: String(offset), ...(id === null ? {} : { sample: id }) });
      return get<PreviewAnswer>(`preview/${encodeURIComponent(key)}?${params.toString()}`);
    };
    const part = async (id: string | null, offset: number): Promise<PreviewAnswer> => {
      try {
        return await fetchPart(id, offset);
      } catch (error) {
        if (id !== null && error instanceof ApiError && error.status === 404) {
          // The session keeps only the samples used most recently: take a new one.
          return fetchPart(null, 0);
        }
        throw error;
      }
    };
    setBusy(true);
    setProblem(null);
    try {
      let answer = await part(from?.id ?? null, more ? from?.next ?? 0 : 0);
      let rows = more && from !== null && answer.sample === from.id ? [...from.rows, ...answer.rows] : answer.rows;
      while (!more && from !== null && rows.length < from.rows.length && answer.next !== null) {
        answer = await part(answer.sample, answer.next);
        rows = [...rows, ...answer.rows];
      }
      if (turn !== latest.current) {
        return;
      }
      store.sourceAnswered();
      setRealAllowed(answer.real_preview);
      setSample({ id: answer.sample, sampled: answer.sampled, columns: answer.columns, rows, next: answer.next, disposition: answer.disposition });
      setRules(wanted.rules);
      setValues(wanted.values);
      setAt((before) => ({ row: Math.min(before.row, Math.max(0, rows.length - 1)), column: before.column }));
    } catch (error) {
      if (turn !== latest.current) {
        return;
      }
      if (error instanceof ApiError && error.status === 401) {
        store.failed(error, "Couldn't read the rows");
      } else {
        store.sourceAnswered(error);
        setProblem(error instanceof Error ? error.message : String(error));
      }
      if (wanted.values === "real") {
        setValues("synthetic");
        setSample(null);
      }
    }
    setBusy(false);
  };
  const pickValues = (wanted: ValuesMode): void => {
    if (wanted === values) {
      return;
    }
    if (wanted === "real" && !store.consented) {
      setAsking(true);
      return;
    }
    // Real rows go as soon as the person leaves them.
    const from = sample;
    if (wanted === "synthetic") {
      setSample(null);
      setValues("synthetic");
    }
    void read({ rules, values: wanted }, from, false);
  };

  const failure = problem === null ? null : (
    <div className="pad">
      <Banner tone="danger">
        <div className="row">
          <span className="grow">Couldn't read the rows. {problem}</span>
          <Button onClick={() => void read({ rules, values }, sample, false)}>Try again</Button>
        </div>
      </Banner>
    </div>
  );
  if (sample === null) {
    return (
      <div className="scroll">
        {failure}
        <div className="empty">
          <p>Sampling reads a few rows from the source and shows them as the copy would hold them.</p>
          <p>Values that would be real show as synthetic ones, in italic.</p>
          <Button type="primary" loading={busy} onClick={() => void read({ rules, values: "synthetic" }, null, false)}>
            Sample rows
          </Button>
        </div>
      </div>
    );
  }
  const columns = previewColumns(sample.columns, only, rules);
  const inspected = inspecting ? columns[at.column] : undefined;
  const inspectedRow = sample.rows[at.row];
  const focusCell = (to: CellAt): void => {
    setAt(to);
    grid.current?.querySelector<HTMLElement>(`[data-cell="${to.row}:${to.column}"]`)?.focus();
  };
  const keys = (event: KeyboardEvent): void => {
    if (event.key === "Enter") {
      setInspecting(true);
    } else if (event.key === "Escape") {
      setInspecting(false);
    } else {
      const next = moveCell(at, event.key, sample.rows.length, columns.length);
      if (next === at) {
        return;
      }
      focusCell(next);
    }
    event.preventDefault();
  };
  return (
    <>
      {values === "real" ? (
        <div className="realbar" role="alert">
          <span className="grow">Real values from the source are on screen. History records that you looked.</span>
          <Button onClick={() => pickValues("synthetic")}>Show synthetic values</Button>
        </div>
      ) : null}
      <div className="toolbar">
        <label className="row">
          Rules
          <Select<RulesMode> value={rules} options={RULES} onChange={(wanted) => void read({ rules: wanted, values }, sample, false)} style={{ width: 210 }} />
        </label>
        {realAllowed ? (
          <span className="row">
            Values
            <Segmented<ValuesMode> aria-label="Values" value={values} options={[{ value: "synthetic", label: "Synthetic" }, { value: "real", label: "Real" }]} onChange={pickValues} />
          </span>
        ) : null}
        {rules === "none" ? null : (
          <Checkbox checked={only} onChange={(event) => setOnly(event.target.checked)}>
            Only columns that change
          </Checkbox>
        )}
        <span className="grow" />
        <Button type="text" icon={wide ? <ShrinkOutlined /> : <ExpandOutlined />} onClick={() => onWide(!wide)}>
          {wide ? "Show the tree" : "Full width"}
        </Button>
      </div>
      {failure}
      <div className="area">
        <div className="scroll">
          <p className="muted small" style={{ padding: "8px 16px 0" }}>
            {previewNote(values, rules)}
            {sample.disposition !== null && sample.disposition !== "keep" ? ` The table's own setting is ${DISPOSITION_WORDS[sample.disposition]}, so the copy holds none of these rows.` : ""}
          </p>
          <div className="sheet" style={{ marginTop: 8, overflow: "auto", minWidth: 0 }}>
            <table className="grid preview" role="grid" aria-label={`Sampled rows of ${table.name}`} aria-busy={busy} ref={grid} onKeyDown={keys}>
              <thead>
                <tr>
                  <th scope="col" className="muted">
                    #
                  </th>
                  {columns.map(({ column }) => (
                    <th key={column.name} scope="col" title={`${column.type}${column.generated ? ", generated by the engine" : ""}`} style={{ minWidth: widths[column.name], maxWidth: widths[column.name] }}>
                      {column.name}
                      <div className="second cut">{rules === "none" ? "Real" : `${ruleWords(column)}${column.proposed && rules === "proposals" ? " (suggested)" : ""}`}</div>
                      <span
                        className="size"
                        aria-hidden="true"
                        onPointerDown={(event) => {
                          const cell = event.currentTarget.parentElement;
                          const handle = event.currentTarget;
                          const from = event.clientX;
                          const width = cell?.offsetWidth ?? 120;
                          handle.setPointerCapture(event.pointerId);
                          const move = (moved: globalThis.PointerEvent): void => setWidths((before) => ({ ...before, [column.name]: Math.max(60, width + moved.clientX - from) }));
                          handle.addEventListener("pointermove", move);
                          handle.addEventListener("pointerup", () => handle.removeEventListener("pointermove", move), { once: true });
                        }}
                      />
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {sample.rows.map((row, r) => (
                  <tr key={row.row}>
                    <td className="muted">{row.row}</td>
                    {columns.map(({ column, index }, c) => {
                      const cell = row.omitted ? undefined : row.cells[index];
                      const view = cellView(cell);
                      return (
                        <td
                          key={column.name}
                          role="gridcell"
                          data-cell={`${r}:${c}`}
                          tabIndex={at.row === r && at.column === c ? 0 : -1}
                          className={view.kind === "error" ? "failed" : cell?.before === undefined ? "" : "changed"}
                          style={widths[column.name] === undefined ? {} : { maxWidth: widths[column.name] }}
                          onClick={() => {
                            focusCell({ row: r, column: c });
                            setInspecting(true);
                          }}
                        >
                          <div className={`cell${view.standIn ? " synthetic" : ""}${view.kind === "null" || view.kind === "withheld" || view.kind === "omitted" ? " muted" : ""}`}>
                            {view.badge ? <span className="tag">{view.badge}</span> : null} {view.text} {view.size ? <span className="muted small">{view.size}</span> : null}
                          </div>
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
            {sample.rows.length === 0 ? <div className="empty">The table has no rows.</div> : null}
            {columns.length === 0 ? <div className="empty">No rule changes a column of this table.</div> : null}
            <div className="row" style={{ padding: "8px 12px" }}>
              <span className="muted">{plural(sample.rows.length, "sampled row")}</span>
              {sample.next === null ? null : (
                <Button type="link" loading={busy} onClick={() => void read({ rules, values }, sample, true)}>
                  Show 5 more
                </Button>
              )}
            </div>
          </div>
        </div>
        {inspected !== undefined && inspectedRow !== undefined ? <Inspector shown={inspected} row={inspectedRow} onClose={() => setInspecting(false)} /> : null}
      </div>
      {asking ? (
        <Consent
          table={table.name}
          onClose={() => setAsking(false)}
          onAgree={() => {
            store.consent();
            setAsking(false);
            void read({ rules, values: "real" }, sample, false);
          }}
        />
      ) : null}
    </>
  );
}
