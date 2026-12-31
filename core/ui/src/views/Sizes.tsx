/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { DeleteOutlined } from "@ant-design/icons";
import { Button, Dropdown, Input, InputNumber, Select } from "antd";
import { type ReactElement, useEffect, useState } from "react";
import { get } from "../api/client.ts";
import type { Core, CoreWindow, RankedTable, SizesChoice, TableInSize, Way } from "../api/types.ts";
import { coreTables, describeWay, rewindow, sameSeeds, seedNaming, seedsWithBase, type Size, type SizedTable, sizeChoice, sizesOf, startsFrom, unseeded, windowOf, withWindow } from "../model/sizes.ts";
import { draftChoice } from "../model/largest.ts";
import { dispositionOf, statusOf } from "../model/tree.ts";
import { bytesWords, capital, coreRole, describeChoice, describeFact, listed, plural } from "../model/words.ts";
import { Field, Status, WithReason } from "../parts/common.tsx";
import { Empty, Page, type Room, Sheet, SidePanel, useWidth } from "../parts/layout.tsx";
import { type Store, useSeen, useStore } from "../session/store.ts";
import { type Draft, Largest } from "./Largest.tsx";
import { Moved } from "./Notices.tsx";
import { Asked } from "./Questions.tsx";
import { References } from "./References.tsx";
import { briefKey } from "../model/rows.ts";

interface SizeForm {
  mode: "new" | "edit";
  name: string;
  extends: string;
  seeds: { id: number; table: string; condition: string }[];
  days: number | null;
  follow: string[] | null;
  on_missing: Record<string, string> | null;
}

const NAME = "size/";
let ids = 0;
const rowsOf = (seeds: Record<string, string>): SizeForm["seeds"] =>
  Object.entries(seeds).map(([table, condition]) => {
    ids += 1;
    return { id: ids, table, condition };
  });
/** The id of the field that holds a starting table's condition. */
const seedField = (id: number): string => `seed-condition-${id}`;
const seedsIn = (form: SizeForm): Record<string, string> => Object.fromEntries(form.seeds.filter((seed) => seed.table.trim() !== "").map((seed) => [seed.table.trim(), seed.condition.trim()]));

function formOf(mode: SizeForm["mode"], name: string, choice: Omit<SizesChoice, "channel">): SizeForm {
  return { mode, name, extends: choice.extends ?? "", seeds: rowsOf(choice.seeds ?? {}), days: windowOf(choice.seeds), follow: choice.follow ?? null, on_missing: choice.on_missing ?? null };
}

/** The time window of a size, or that it has none. */
export function windowWords(seeds: Record<string, string>): string {
  if (startsFrom(seeds).length === 0) {
    return "Everything";
  }
  const days = windowOf(seeds);
  return days === null ? "Mixed" : `Last ${days} days`;
}

/** The survey's count for a size, when it counted exactly these seeds. */
function counted(core: Core | null, name: string, seeds: Record<string, string>): CoreWindow | null {
  const same = (window: CoreWindow): boolean => window.name === name && sameSeeds(window.choice.seeds ?? {}, seeds);
  return core?.ways.flatMap((way) => way.windows).find(same) ?? null;
}

/** A counted window, short: "About 1,540 rows, 436 kB". */
function countWords(window: CoreWindow): string {
  const size = window.bytes === null ? "" : `, ${bytesWords(window.bytes)}`;
  return window.rows === null ? "Not counted" : `About ${plural(window.rows, "row")}${size}`;
}

const sizeStatus = (size: Size) => statusOf({ summary: size.summary, parent: null, level: "size", covered: null, kept: null });

function useCore(store: Store): Core | null {
  const [core, setCore] = useState<Core | null>(null);
  const { seq } = store;
  useEffect(() => {
    let current = true;
    get<Core>("core")
      .then((found) => (current ? setCore(found) : undefined))
      .catch((error: unknown) => (current ? store.failed(error, "Couldn't read the core tables") : undefined));
    return () => {
      current = false;
    };
  }, [store, seq]);
  return core;
}

function SizeRow({ size, sizes, core, on, brief, onEdit }: { brief: boolean; size: Size; sizes: Size[]; core: Core | null; on: boolean; onEdit: (form: SizeForm) => void }): ReactElement {
  const store = useStore();
  const choice = sizeChoice(size);
  const seeds = seedsWithBase(choice.seeds ?? {}, choice.extends, sizes);
  const status = sizeStatus(size);
  const decides = store.decides(size.key);
  const { proposal } = size;
  const names = startsFrom(seeds);
  const estimate = counted(core, size.name, choice.seeds ?? {});
  const edit = (): void => onEdit(formOf("edit", size.name, choice));
  return (
    <tr className={on ? "on" : ""}>
      <td className="strong">{size.name}</td>
      <td>{choice.extends ?? <span className="muted">Nothing</span>}</td>
      <td>{windowWords(seeds)}</td>
      <td title={names.join("\n")}>{names.length === 0 ? "Every table" : listed(names.slice(0, 2).map((name) => name.split(".").at(-1) ?? name)) + (names.length > 2 ? ` and ${names.length - 2} more` : "")}</td>
      <td style={{ whiteSpace: "nowrap" }}>{estimate === null ? <span className="muted">Not counted</span> : <span title={estimate.described}>{countWords(estimate)}</span>}</td>
      <td>{status === null ? null : <Status status={status} />}</td>
      <td>
        <div className="row" style={{ justifyContent: "flex-end" }}>
          {proposal !== null && decides && !brief ? (
            <>
              <Button size="small" type="primary" onClick={() => void store.write(`decisions/${proposal.id}/accept`, {}, size.key, `Accepted the size ${size.name}`)}>
                Accept
              </Button>
              <WithReason key={briefKey(proposal)} title={`Reject the size ${size.name}?`} action="Reject" required onReason={(reasoning) => void store.write(`decisions/${proposal.id}/reject`, { reasoning }, size.key, `Rejected the size ${size.name}`)}>
                <Button size="small">Reject</Button>
              </WithReason>
            </>
          ) : null}
          <Button size="small" onClick={edit}>
            Change
          </Button>
          {decides && !brief ? (
            <Button size="small" onClick={() => onEdit(formOf("new", `${size.name}-copy`, choice))}>
              Duplicate
            </Button>
          ) : null}
          {decides && !brief && size.decision !== null ? (
              <WithReason title={`Remove the size ${size.name}?`} action="Remove" required={false} onReason={(reasoning) => void store.write("sizes/remove", { name: size.name, ...(reasoning === "" ? {} : { reasoning }) }, size.key, `Removed the size ${size.name}`)}>
                <Button size="small" type="text" icon={<DeleteOutlined />} disabled={size.extendedBy.length > 0} aria-label={`Remove ${size.name}`} title={size.extendedBy.length > 0 ? `${listed(size.extendedBy)} ${size.extendedBy.length === 1 ? "is" : "are"} built on it` : "Remove it"} />
              </WithReason>
          ) : null}
        </div>
      </td>
    </tr>
  );
}

function CoreRow({ entry, onEdit, taken }: { entry: RankedTable & { ways: Way[] }; onEdit: (form: SizeForm) => void; taken: Set<string> }): ReactElement {
  const items = entry.ways.flatMap((way) =>
    way.windows.map((window) => ({
      key: window.name,
      label: `${describeWay(way)}: last ${window.days} days. ${countWords(window)}`,
      onClick: () => onEdit(formOf(taken.has(window.name) ? "edit" : "new", window.name, window.choice)),
    })),
  );
  const lookup = entry.role === "lookup";
  return (
    <tr>
      <td className="strong">{entry.table}</td>
      <td>{entry.rank ?? <span className="muted">None</span>}</td>
      <td>
        {coreRole(entry)}
        {lookup ? <div className="second">copied whole</div> : null}
      </td>
      <td className="num">{entry.rows.toLocaleString("en-US")}</td>
      <td className="num">{entry.tables.toLocaleString("en-US")}</td>
      <td className="num">{entry.share === undefined ? "" : `${Math.round(entry.share * 100)}%`}</td>
      <td style={{ textAlign: "right" }}>
        {items.length === 0 ? null : (
          <Dropdown trigger={["click"]} menu={{ items }}>
            <Button size="small">Start a size here</Button>
          </Dropdown>
        )}
      </td>
    </tr>
  );
}

/** Count what the seeds select, in the source. */
async function estimate(store: Store, form: SizeForm, sizes: Size[]): Promise<string[]> {
  const seeds = Object.entries(seedsWithBase(seedsIn(form), form.extends, sizes));
  if (seeds.length === 0) {
    return ["This size starts from no table, so it copies every table whole."];
  }
  let total = 0;
  let known = 0;
  const lines = await Promise.all(
    seeds.map(async ([table, condition]) => {
      if (/[*?]/.test(table)) {
        return `${table}: a pattern over many tables, so its rows aren't counted here.`;
      }
      if (!store.tree?.nodes.has(table)) {
        return `${table}: the survey knows no table by this name.`;
      }
      try {
        const { facts } = await store.inquire(table, { inquiry: "count", ...(condition === "" ? {} : { condition }) }, `Estimated ${form.name || "a size"}`);
        const count = facts.map((record) => record.fact).find((fact) => fact.fact === "count");
        if (count?.fact !== "count") {
          return `${table}: the source gave no count.`;
        }
        total += count.rows;
        known += 1;
        return `${table}: ${describeFact(count)}`;
      } catch (error) {
        return `${table}: ${error instanceof Error ? error.message : String(error)}`;
      }
    }),
  );
  return known === 0 ? lines : [...lines, `${total.toLocaleString("en-US")} rows to start from. The rows they refer to come on top.`];
}

const MOST = 300;

/** The largest kept tables that no seed names, from what the survey counted. */
async function largest(store: Store, form: SizeForm, sizes: Size[]): Promise<string[]> {
  const kept = [...(store.tree?.nodes.values() ?? [])].filter((node) => node.level === "table" && dispositionOf(node) === "keep");
  const tables: SizedTable[] = [];
  const queue = kept.slice(0, MOST);
  await Promise.all(
    Array.from({ length: 6 }, async () => {
      for (let node = queue.shift(); node !== undefined; node = queue.shift()) {
        const key = node.key ?? "";
        const detail = store.known(key) ?? (await store.readDetail(key).catch(() => null));
        const volume = detail?.facts.findLast((record) => record.fact.fact === "volume" && !record.contradicted)?.fact;
        if (volume?.fact === "volume") {
          tables.push({ key, rows: volume.rows ?? null, bytes: volume.bytes ?? null });
        }
      }
    }),
  );
  const found = unseeded(tables, seedsWithBase(seedsIn(form), form.extends, sizes)).slice(0, 15);
  return [
    found.length === 0 ? "This size starts from every kept table whose rows the survey counted." : "These kept tables have no starting condition, largest first:",
    ...found.map((table) => `${table.key}: ${plural(table.rows ?? 0, "row")}${table.bytes === null ? "" : `, ${bytesWords(table.bytes)}`}`),
    ...(kept.length > MOST ? [`The page read only the first ${MOST} of ${kept.length} kept tables.`] : []),
  ];
}

function SizeSettings({ start, form, onForm, focus, sizes, core, over, onClose }: { start: SizeForm; form: SizeForm; onForm: (form: SizeForm) => void; focus: { seed: number } | null; sizes: Size[]; core: Core | null; over: boolean; onClose: () => void }): ReactElement {
  const store = useStore();
  const [width, setWidth] = useWidth("panel", 360, 320, 560);
  // Each request to change a condition is a new object, so asking twice for one field works.
  useEffect(() => {
    if (focus !== null) {
      document.getElementById(seedField(focus.seed))?.focus();
    }
  }, [focus]);
  const [busy, setBusy] = useState<string | null>(null);
  const [said, setSaid] = useState<{ title: string; lines: string[] } | null>(null);
  const set = (change: Partial<SizeForm>): void => {
    onForm({ ...form, ...change });
    setSaid(null);
  };
  const decides = store.decides(`${NAME}${form.name}`);
  const seen = useSeen(`${NAME}${start.name}`, ["sizes"]);
  const moved = seen.moved && form.mode === "edit" && busy !== "save";
  const standsNow = sizes.find((size) => size.name === start.name);
  const known = counted(core, form.name, seedsIn(form));
  const tables = [...(store.tree?.nodes.values() ?? [])].filter((node) => node.level === "table").map((node) => ({ value: node.key ?? "" }));
  const mixed = startsFrom(seedsIn(form)).length > 0 && windowOf(seedsIn(form)) === null;
  const run = async (name: string, title: string, work: () => Promise<string[]>): Promise<void> => {
    setBusy(name);
    setSaid({ title, lines: await work().catch((error: unknown) => [String(error)]) });
    setBusy(null);
  };
  const setDays = (days: number | null): void => {
    if (days === null || !Number.isInteger(days) || days < 1) {
      set({ days });
      return;
    }
    // A size the survey named for its window takes the new window's name.
    const own = form.mode === "new" ? rewindow({ name: form.name, choice: { seeds: seedsIn(form) } }, days).name : form.name;
    set({ days, name: own, seeds: form.seeds.map((seed) => ({ ...seed, condition: withWindow({ seed: seed.condition }, days)["seed"] ?? seed.condition })) });
  };
  const save = async (): Promise<void> => {
    if (moved) {
      store.notify("warn", "Say what to do with the change at the top of the panel first.");
      return;
    }
    const name = form.name.trim();
    if (name === "") {
      store.notify("warn", "Name the size first.");
      return;
    }
    const more = { ...draftChoice({ extends: form.extends, seeds: {}, follow: form.follow, on_missing: form.on_missing }), seeds: seedsIn(form) };
    const key = `${NAME}${name}`;
    const choice = { channel: "sizes", ...more };
    setBusy("save");
    const done = !decides
      ? await store.write("decisions", { subject: key, choice, reasoning: `Suggested the size ${name}` }, key, `Suggested the size ${name}`)
      : form.mode === "new"
        ? await store.write("sizes", { name, ...more }, key, `Added the size ${name}`)
        : await store.write("changes", { subject: key, choice }, key, `Changed the size ${name}`);
    setBusy(null);
    if (done) {
      onClose();
    }
  };
  const foot = (
    <>
      <Button type="link" onClick={onClose} style={{ marginRight: "auto", paddingLeft: 0 }}>
        Cancel
      </Button>
      <Button type="primary" loading={busy === "save"} onClick={() => void save()}>
        {!decides ? "Suggest" : form.mode === "new" ? "Add" : "Save"}
      </Button>
    </>
  );
  return (
    <SidePanel title={form.mode === "new" ? "New size" : "Size settings"} subject={form.mode === "new" ? undefined : form.name} over={over} alone width={width} onWidth={setWidth} onClose={onClose} foot={foot}>
      {moved ? (
        <Moved
          now={standsNow === undefined ? "Someone removed this size." : `The size now has ${describeChoice(sizeChoice(standsNow))}.`}
          onKeep={seen.keep}
          onRestart={() => {
            seen.keep();
            if (standsNow === undefined) {
              onClose();
            } else {
              set(formOf("edit", start.name, sizeChoice(standsNow)));
            }
          }}
        />
      ) : null}
      {form.mode === "new" ? (
        <Field label="Name">
          <Input value={form.name} onChange={(event) => set({ name: event.target.value })} />
        </Field>
      ) : null}
      <Field label="Built on" hint={form.extends === "" ? "It copies every table you keep, then cuts rows." : `Starts with everything ${form.extends} starts from. A condition here replaces its condition for the same table.`}>
        <Select value={form.extends} options={[{ value: "", label: "Nothing" }, ...sizes.filter((size) => size.name !== form.name).map((size) => ({ value: size.name }))]} onChange={(value) => set({ extends: value })} />
      </Field>
      <Field label="Time window" hint={mixed ? "The conditions below don't share one window. A number here sets each one that has a window." : "It rewrites the window in every condition below."}>
        <InputNumber min={1} precision={0} value={form.days} disabled={startsFrom(seedsIn(form)).length === 0} suffix="days" style={{ width: 160 }} onChange={setDays} />
      </Field>
      <section className="stack" aria-label="Starts from">
        <h3>Starts from</h3>
        {form.seeds.length === 0 ? <p className="muted">Every table, whole.</p> : null}
        {form.seeds.map((seed) => {
          const put = (change: Partial<typeof seed>): void => set({ seeds: form.seeds.map((each) => (each === seed ? { ...seed, ...change } : each)) });
          return (
            <div key={seed.id} className="card">
              <div className="row">
                <Select<string> className="grow" showSearch aria-label="Table" placeholder="Table" value={seed.table === "" ? null : seed.table} options={tables.some((table) => table.value === seed.table) || seed.table === "" ? tables : [{ value: seed.table }, ...tables]} onChange={(table) => put({ table })} />
                <Button type="text" icon={<DeleteOutlined />} aria-label={`Stop starting from ${seed.table || "this table"}`} onClick={() => set({ seeds: form.seeds.filter((each) => each !== seed) })} />
              </div>
              <Input.TextArea className="code" rows={1} id={seedField(seed.id)} aria-label="Condition" placeholder="Condition, in the source's own SQL" value={seed.condition} onChange={(event) => put({ condition: event.target.value })} />
              {/^\s*(true|false)\s*$/i.test(seed.condition) ? <span className="muted small">{/true/i.test(seed.condition) ? "Every row." : "No row of its own. It gets only the rows that go with the others."}</span> : null}
            </div>
          );
        })}
        <div>
          <Button size="small" onClick={() => set({ seeds: [...form.seeds, ...rowsOf({ "": "" })] })}>
            Add a table
          </Button>
        </div>
      </section>
      <References
        name={form.name}
        saved={form.mode === "edit"}
        choice={draftChoice({ extends: form.extends, seeds: seedsIn(form), follow: form.follow, on_missing: form.on_missing })}
        edges={{ follow: form.follow, on_missing: form.on_missing }}
        before={Object.keys(start.on_missing ?? {})}
        onEdges={set}
      />
      <section className="stack" aria-label="Estimate" aria-live="polite">
        <h3>Estimate</h3>
        <p className="muted">{known === null ? "Not counted for these settings." : `${capital(known.described)}, from the survey.`}</p>
        <div className="row wrap">
          <Button size="small" loading={busy === "count"} onClick={() => void run("count", "Counted in the source just now", () => estimate(store, form, sizes))}>
            Estimate this size
          </Button>
          <Button size="small" loading={busy === "large"} onClick={() => void run("large", "Large tables", () => largest(store, form, sizes))}>
            Find large tables with no seed
          </Button>
        </div>
        {said === null ? null : (
          <div className="why stack tight">
            <span className="strong">{said.title}</span>
            {said.lines.map((line) => (
              <span key={line} style={{ overflowWrap: "anywhere" }}>
                {line}
              </span>
            ))}
          </div>
        )}
      </section>
    </SidePanel>
  );
}

export function Sizes({ room }: { room: Room }): ReactElement {
  const store = useStore();
  const core = useCore(store);
  /** The open settings: how they started, and what the form says now, which the estimate follows. */
  const [form, setForm] = useState<{ turn: number; start: SizeForm; form: SizeForm; focus: { seed: number } | null } | null>(null);
  const sizes = sizesOf(store.tree?.others["size"] ?? []);
  const tables = coreTables(core);
  const asked = store.survey?.questions ?? [];
  const edit = (next: SizeForm): void => setForm((last) => ({ turn: (last?.turn ?? 0) + 1, start: next, form: next, focus: null }));
  const draft: Draft | null = form === null ? null : { turn: form.turn, name: form.form.name.trim(), saved: form.form.mode === "edit", choice: draftChoice({ extends: form.form.extends, seeds: seedsIn(form.form), follow: form.form.follow, on_missing: form.form.on_missing }) };
  /** Put a table's condition in the size's settings, to type or to change, opening them if they aren't. */
  const addCondition = (name: string, table: TableInSize): void => {
    const size = sizes.find((each) => each.name === name);
    const open = form?.form ?? formOf("edit", name, size === undefined ? { seeds: {} } : sizeChoice(size));
    const own = seedNaming(seedsIn(open), table.table);
    let seed = open.seeds.find((each) => each.table.trim() === own);
    let next = open;
    if (seed === undefined) {
      // A condition that a base size or a pattern gives is where a new one starts.
      const now = table.condition === null || /^\s*true\s*$/i.test(table.condition) ? "" : table.condition;
      const [added] = rowsOf({ [seedNaming(seedsWithBase({}, open.extends, sizes), table.table) ?? table.table]: now });
      seed = added;
      next = { ...open, seeds: [...open.seeds, ...(added === undefined ? [] : [added])] };
    }
    const focus = seed === undefined ? null : { seed: seed.id };
    setForm(form === null ? { turn: 1, start: open, form: next, focus } : { ...form, form: next, focus });
  };
  return (
    <div className="area">
      <Page title="Sizes">
        {asked.length > 0 ? (
          <Sheet title="Questions about the whole survey">
            <div className="stack pad">
              {asked.map((question) => (
                <Asked key={question.id} subject={null} name="the whole survey" question={question} />
              ))}
            </div>
          </Sheet>
        ) : null}
        <Sheet title="Sizes" about="Each size is one copy you can build." extra={<Button onClick={() => edit(formOf("new", "", { seeds: {} }))}>New size</Button>}>
          {sizes.length === 0 ? (
            <Empty>The survey has no sizes yet.</Empty>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="grid">
                <thead>
                  <tr>
                    {["Size", "Built on", "Time window", "Starts from", "Estimate", "Status"].map((title) => (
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
                  {sizes.map((size) => (
                    <SizeRow key={size.key} size={size} sizes={sizes} core={core} brief={form !== null} on={form?.start.name === size.name && form.form.mode === "edit"} onEdit={edit} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Sheet>
        <Largest sizes={sizes.map((size) => size.name)} draft={draft} onCondition={addCondition} />
        <Sheet title="Tables that set the size" about="The survey ranks the tables that others hang from. A smaller size starts from one of them.">
          {tables.length === 0 ? (
            <Empty>{core === null ? "Reading the core tables…" : "The survey found no core table: no table has rows that hang from it."}</Empty>
          ) : (
            <div style={{ overflowX: "auto" }}>
              <table className="grid">
                <thead>
                  <tr>
                    <th scope="col">Table</th>
                    <th scope="col">Rank</th>
                    <th scope="col">Role</th>
                    <th scope="col" className="num">
                      Rows below
                    </th>
                    <th scope="col" className="num">
                      Tables below
                    </th>
                    <th scope="col" className="num">
                      Share of all rows
                    </th>
                    <th scope="col">
                      <span className="hidden">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {tables.map((entry) => (
                    <CoreRow key={entry.table} entry={entry} onEdit={edit} taken={new Set(sizes.map((size) => size.name))} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Sheet>
      </Page>
      {form === null ? null : <SizeSettings key={form.turn} start={form.start} form={form.form} onForm={(next) => setForm({ ...form, form: next })} focus={form.focus} sizes={sizes} core={core} over={!room.panel} onClose={() => setForm(null)} />}
    </div>
  );
}
