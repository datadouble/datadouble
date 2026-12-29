/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { DeleteOutlined } from "@ant-design/icons";
import { Button, Input } from "antd";
import { type ReactElement, type ReactNode, useEffect, useState } from "react";
import { getText } from "../api/client.ts";
import type { CodeBase, Hook, HookProposal } from "../api/types.ts";
import { inlines, markdownBlocks, sourcesOf } from "../model/sources.ts";
import { tableOf } from "../model/tree.ts";
import { describeChoice, listed, plural, shortTime } from "../model/words.ts";
import { Banner, Field, WithReason } from "../parts/common.tsx";
import { Empty, Page, Sheet } from "../parts/layout.tsx";
import { useStore } from "../session/store.ts";

// The Setup group: Sources, Code and Hooks.

function Line({ text }: { text: string }): ReactElement {
  return <>{inlines(text).map((piece, index) => (piece.code ? <code key={index}>{piece.text}</code> : <span key={index}>{piece.text}</span>))}</>;
}

/** The Markdown a session's owner wrote about restarting it, as text only: no HTML and no links. */
function Markdown({ text }: { text: string }): ReactElement {
  return (
    <div className="stack tight">
      {markdownBlocks(text).map((block, index): ReactNode => {
        switch (block.type) {
          case "h":
            return <h3 key={index}><Line text={block.text} /></h3>;
          case "code":
            return <pre key={index}>{block.text}</pre>;
          case "p":
            return <p key={index}><Line text={block.text} /></p>;
          default: {
            const items = block.items.map((item, at) => <li key={at}><Line text={item} /></li>);
            return block.type === "ol" ? <ol key={index}>{items}</ol> : <ul key={index}>{items}</ul>;
          }
        }
      })}
    </div>
  );
}

/** A link to a table or column of the tree, written whole. */
function Subject({ subject }: { subject: string }): ReactElement {
  const store = useStore();
  return (
    <button type="button" className="link code" onClick={() => store.openSubject(subject, true)}>
      {subject}
    </button>
  );
}

export function Sources(): ReactElement {
  const store = useStore();
  const [help, setHelp] = useState("");
  const wanted = store.survey?.restart_help === true;
  useEffect(() => {
    if (wanted) {
      getText("restart-help").then(setHelp).catch(() => undefined); // Without it the page gives the usual steps.
    }
  }, [wanted]);
  const sources = sourcesOf(store.survey);
  const unset = sources.filter((source) => source.unset.length > 0);
  return (
    <Page title="Sources">
      <Sheet title="Sources" about="Where the survey reads. The settings file names them.">
        {sources.length === 0 ? (
          <Empty>This session was started without a settings file, so it has no source to read. Start it with --spec to sample rows and count.</Empty>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th scope="col">Source</th>
                <th scope="col">Connection variables</th>
              </tr>
            </thead>
            <tbody>
              {sources.map((source) => (
                <tr key={source.name}>
                  <td className="strong">{source.name}</td>
                  <td>
                    {source.variables.map((variable) => (
                      <div key={variable.name} className="row">
                        <code>{variable.name}</code>
                        <span className={variable.set ? "ok" : "risk"}>{variable.set ? "Set" : "Not set on the server"}</span>
                      </div>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Sheet>
      {unset.length === 0 ? null : (
        <div className="pad">
          <Banner tone="danger">
            <div className="stack tight">
              <span className="strong">
                {listed(unset.map((source) => source.name))} {unset.length === 1 ? "needs" : "need"} a restart
              </span>
              {help !== "" ? (
                <Markdown text={help} />
              ) : (
                <ol>
                  <li>
                    Put the connection URL in the server's environment as <code>{unset.flatMap((source) => source.unset).join(", ")}</code>.
                  </li>
                  <li>Restart the session. The survey, its decisions and its tokens survive it. Browsers sign in again.</li>
                </ol>
              )}
            </div>
          </Banner>
        </div>
      )}
      <p className="muted small" style={{ padding: "0 16px 16px" }}>
        The page shows each variable's name, never its value. To change a source, edit the settings file and restart the session. Every decision survives a restart.
      </p>
    </Page>
  );
}

function AddCode(): ReactElement {
  const store = useStore();
  const blank = { name: "", location: "", ref: "", paths: "", credentials: "" };
  const [form, setForm] = useState(blank);
  const [busy, setBusy] = useState(false);
  const field = (name: keyof typeof blank, label: string, hint: string, placeholder: string): ReactElement => (
    <Field label={label} hint={hint}>
      <Input value={form[name]} placeholder={placeholder} onChange={(event) => setForm({ ...form, [name]: event.target.value })} />
    </Field>
  );
  const add = async (): Promise<void> => {
    const name = form.name.trim();
    const paths = form.paths.split(",").map((path) => path.trim()).filter(Boolean);
    const body = {
      name,
      location: form.location.trim(),
      ...(form.ref.trim() === "" ? {} : { ref: form.ref.trim() }),
      ...(paths.length === 0 ? {} : { paths }),
      ...(form.credentials.trim() === "" ? {} : { credentials: form.credentials.trim() }),
      reasoning: `Added ${name} from the web view`,
    };
    setBusy(true);
    if (await store.write("code", body, `code/${name}`, `Added ${name}`)) {
      setForm(blank);
      await store.reload();
    }
    setBusy(false);
  };
  return (
    <Sheet title="Add a code base" about="The survey records it. The settings file doesn't change.">
      <div className="pad stack" style={{ maxWidth: 560 }}>
        {field("name", "Name", "What the page calls it.", "web-app")}
        {field("location", "Location", "A git URL, or a directory on the session's server, not on your computer.", "https://git.example.com/shop/web-app.git")}
        {field("ref", "Branch, tag or commit", "A scan records the commit it read.", "main")}
        {field("paths", "Paths", "Separated by commas. ! skips one.", "app/, lib/, !spec/")}
        {field("credentials", "Credentials", "The name of a variable on the server that holds a token. Never the token.", "WEB_APP_GIT_TOKEN")}
        <div>
          <Button type="primary" loading={busy} disabled={form.name.trim() === "" || form.location.trim() === ""} onClick={() => void add()}>
            Add and scan
          </Button>
        </div>
      </div>
    </Sheet>
  );
}

export function Code(): ReactElement {
  const store = useStore();
  const { code } = store;
  if (code === null) {
    return (
      <Page title="Code">
        <Sheet title="Code bases" about="Agents recorded these, at the revision they read.">
          <table className="grid">
            <thead>
              <tr>
                <th scope="col">Code base</th>
                <th scope="col">Revision</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(store.survey?.code ?? {}).map(([name, revision]) => (
                <tr key={name}>
                  <td className="strong">{name}</td>
                  <td className="code">{revision}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Sheet>
      </Page>
    );
  }
  const tablesOf = (base: CodeBase): number =>
    new Set(
      base.uses.map((use) => {
        const node = store.tree?.nodes.get(use.subject);
        return (node === undefined ? null : tableOf(node)?.key) ?? use.subject;
      }),
    ).size;
  const after = (done: boolean): void => {
    if (done) {
      void store.reload();
    }
  };
  return (
    <Page title="Code">
      <Sheet title="Code bases" about="The survey reads them to see which tables and columns the software uses.">
        {code.code.length === 0 ? (
          <Empty>No code bases yet.</Empty>
        ) : (
          <div style={{ overflowX: "auto" }}>
            <table className="grid">
              <thead>
                <tr>
                  {["Code base", "Revision", "Paths", "Uses", "Scanned"].map((title) => (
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
                {code.code.map((base) => (
                  <tr key={base.key}>
                    <td>
                      <span className="strong">{base.name}</span>
                      <div className="second">{base.location ?? "recorded by an agent"}</div>
                    </td>
                    <td>
                      <span className="code" title={base.revision ?? undefined}>{base.revision?.slice(0, 12) ?? "None"}</span>
                      {base.pinned === "hash" ? <div className="second">a hash of its files: not a git checkout</div> : null}
                    </td>
                    <td className="code">{(base.paths ?? []).join(", ")}</td>
                    <td>{base.scanned === null ? <span className="warn">Not scanned</span> : `${plural(base.uses.length, "use")} of ${plural(tablesOf(base), "table")}`}</td>
                    <td>{base.scanned === null ? "Never" : shortTime(base.scanned)}</td>
                    <td>
                      <div className="row" style={{ justifyContent: "flex-end" }}>
                        {base.location === null ? null : (
                          <Button size="small" title="Read the newest commit" onClick={() => void store.write(`code/${encodeURIComponent(base.name)}/rescan`, { reasoning: "Rescanned from the web view" }, base.key, `Rescanned ${base.name}`).then(after)}>
                            Rescan
                          </Button>
                        )}
                        {store.isOwner() ? (
                          <WithReason title={`Remove ${base.name}? Its uses stop counting.`} action="Remove" required onReason={(reasoning) => void store.write(`code/${encodeURIComponent(base.name)}/remove`, { reasoning }, base.key, `Removed ${base.name}`).then(after)}>
                            <Button size="small" type="text" icon={<DeleteOutlined />} aria-label={`Remove ${base.name}`} />
                          </WithReason>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Sheet>
      {code.coverage.excluded_used.length === 0 ? null : (
        <Sheet title="Not copied, but used" about="Code uses these tables, and the copy leaves them out.">
          <div className="pad stack tight">
            {code.coverage.excluded_used.map((each) => (
              <span key={each.table}>
                <Subject subject={each.table} /> is used by {listed(each.code)}
              </span>
            ))}
          </div>
        </Sheet>
      )}
      <Sheet title="Copied, but not used" about="No code base uses these tables.">
        <div className="pad row wrap">{code.coverage.unread.length === 0 ? <span className="muted">None.</span> : code.coverage.unread.map((table) => <Subject key={table} subject={table} />)}</div>
      </Sheet>
      {store.isOwner() ? <AddCode /> : null}
    </Page>
  );
}

const STATES: Record<string, { tone: string; label: string; help: string }> = {
  replaced: { tone: "ok", label: "A rule", help: "A rule of the settings file does what this statement did" },
  kept: { tone: "muted", label: "Still a hook", help: "The statement still runs as a hook" },
  open: { tone: "warn", label: "Suggested as a rule", help: "A rule could do what this statement does. Decide it on the column" },
};

function Statement({ proposal }: { proposal: HookProposal }): ReactElement {
  const store = useStore();
  const state = STATES[proposal.state] ?? { tone: "muted", label: proposal.state, help: "" };
  const replace = async (): Promise<void> => {
    const body = { subject: proposal.subject, choice: proposal.choice, evidence: [{ hook: proposal.statement }], reasoning: "The rule replaces a hook statement that does the same" };
    if (await store.write("changes", body, proposal.subject, `A rule on ${proposal.subject} replaces the hook statement`)) {
      await store.reload();
    }
  };
  return (
    <div className="why stack tight">
      <span className={state.tone} title={state.help}>
        {state.label}
      </span>
      <code>{proposal.statement}</code>
      <span>
        {describeChoice(proposal.choice)} on <Subject subject={proposal.subject} />
      </span>
      {proposal.state === "kept" && store.decides(proposal.subject) ? (
        proposal.refused ? (
          <span className="muted small">It can't be replaced yet: {proposal.refused}.</span>
        ) : (
          <div>
            <Button size="small" onClick={() => void replace()}>
              Replace with a rule
            </Button>
          </div>
        )
      ) : null}
    </div>
  );
}

function HookCard({ hook }: { hook: Hook }): ReactElement {
  const lines = hook.sql.split("\n").length;
  const rewrites = hook.rewritten ?? hook.rewrites ?? [];
  const undeclared = hook.undeclared ?? [];
  return (
    <div className="card" style={{ margin: 12 }}>
      <div className="row wrap">
        <span className="muted" title="The order it runs in">
          {hook.number}.
        </span>
        <span className="strong grow">{hook.name ?? "Hook with no name"}</span>
        {hook.check === "matches" ? <span className="ok" title="The SQL writes exactly the columns it declares">Writes what it declares</span> : null}
        {hook.check === "unanalyzed" ? <span className="warn">The session couldn't read its SQL</span> : null}
      </div>
      {hook.check === "writes_undeclared" ? <Banner tone="danger">It writes columns it doesn't declare: {undeclared.join(", ")}</Banner> : null}
      <div className="row wrap">
        <span className="muted">{rewrites.length === 0 ? "Declares no column" : "Rewrites"}</span>
        {rewrites.map((key) => (
          <Subject key={key} subject={key} />
        ))}
      </div>
      {hook.judge ? (
        <span className="muted small">
          {hook.judge.state === "read" ? `The judge (${hook.judge.model}) thinks it rewrites ${hook.judge.columns?.join(", ") || "nothing"}.` : hook.judge.state === "reading" ? "The judge is reading it." : "The judge couldn't read it."}
        </span>
      ) : null}
      {(hook.proposals ?? []).map((proposal) => (
        <Statement key={`${proposal.subject}${proposal.statement}`} proposal={proposal} />
      ))}
      {lines > 3 ? (
        <details>
          <summary>SQL, {lines} lines</summary>
          <pre>{hook.sql}</pre>
        </details>
      ) : (
        <pre>{hook.sql}</pre>
      )}
    </div>
  );
}

export function Hooks(): ReactElement {
  const store = useStore();
  const groups = new Map<string, Hook[]>();
  for (const hook of store.hooks ?? []) {
    const name = `${hook.file}, ${hook.stage}`;
    groups.set(name, [...(groups.get(name) ?? []), hook]);
  }
  return (
    <Page title="Hooks" about="SQL that a build runs as written, in this order. Edit it in the settings file.">
      {groups.size === 0 ? <Empty>The settings file has no hooks.</Empty> : null}
      {[...groups].map(([name, hooks]) => (
        <Sheet key={name} title={name}>
          {hooks.map((hook) => (
            <HookCard key={hook.number} hook={hook} />
          ))}
        </Sheet>
      ))}
    </Page>
  );
}
