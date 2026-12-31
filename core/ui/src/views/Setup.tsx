/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Button } from "antd";
import { type ReactElement, type ReactNode, useEffect, useState } from "react";
import { getText } from "../api/client.ts";
import type { Hook, HookProposal } from "../api/types.ts";
import { inlines, markdownBlocks, sourcesOf } from "../model/sources.ts";
import { describeChoice, listed } from "../model/words.ts";
import { Banner } from "../parts/common.tsx";
import { Empty, Page, Sheet } from "../parts/layout.tsx";
import { useStore } from "../session/store.ts";

// The Setup group: Sources and Hooks.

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
