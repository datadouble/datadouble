/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Button, Checkbox, Input, InputNumber, Select } from "antd";
import { type ReactElement, type ReactNode, useState } from "react";
import type { AgentGrant, Budget, Policy, Role, RoleGrant } from "../api/types.ts";
import { ROW_HOURS, agentGrant, describeAgentGrant, mayGrant, split, withinHint } from "../model/grants.ts";
import { atStart, describeActor, describeBudget, describeChoice, listed, minutesLeft, plural, sentence } from "../model/words.ts";
import { Field, WithReason } from "../parts/common.tsx";
import { Empty, Page, Sheet } from "../parts/layout.tsx";
import { lift, release } from "../session/actions.ts";
import { type Store, useStore } from "../session/store.ts";
import { mayLift } from "./Notices.tsx";

const live = (grant: { revoked?: unknown }): boolean => grant.revoked === null || grant.revoked === undefined;
const where = (within: string[]): string => (within.length === 0 ? "everywhere" : `within ${within.join(", ")}`);
const count = (n: number | null | undefined): string => (n ?? 0).toLocaleString("en-US");

function Grid({ heads, children }: { heads: string[]; children: ReactNode }): ReactElement {
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="grid">
        <thead>
          <tr>
            {heads.map((head) => (
              <th key={head} scope="col">
                {head === "Actions" ? <span className="hidden">{head}</span> : head}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}

/** Write a grant or budget, and read who may do what again. */
async function setAccess(store: Store, path: string, body: object, done: string): Promise<boolean> {
  const wrote = await store.write(path, body, null, done, { undo: false });
  if (wrote) {
    await store.loadAccess();
    store.changed();
  }
  return wrote;
}

function Form({ title, action, ready, onSend, children }: { title: string; action: string; ready: boolean; onSend: (reason: string) => Promise<boolean>; children: ReactNode }): ReactElement {
  const [reason, setReason] = useState("");
  return (
    <details className="pad">
      <summary className="strong">{title}</summary>
      <div className="stack" style={{ maxWidth: 480, paddingTop: 12 }}>
        {children}
        <Field label="Reason">
          <Input value={reason} onChange={(event) => setReason(event.target.value)} />
        </Field>
        <div>
          <Button type="primary" disabled={!ready || reason.trim() === ""} onClick={() => void onSend(reason.trim()).then((sent) => (sent ? setReason("") : undefined))}>
            {action}
          </Button>
        </div>
      </div>
    </details>
  );
}

function Revoke({ grant }: { grant: RoleGrant | AgentGrant }): ReactElement | null {
  const store = useStore();
  if (!live(grant)) {
    return <span className="muted">Revoked</span>;
  }
  return store.isOwner() ? (
    <WithReason title="Revoke this grant?" action="Revoke" required onReason={(reasoning) => void setAccess(store, `grants/${grant.id}/revoke`, { reasoning }, "Revoked the grant")}>
      <Button size="small">Revoke</Button>
    </WithReason>
  ) : null;
}

function BudgetForm(): ReactElement {
  const store = useStore();
  const [holder, setHolder] = useState("");
  const [budget, setBudget] = useState<Budget>({});
  const field = (name: keyof Budget, label: string): ReactElement => (
    <Field label={label}>
      <InputNumber min={0} precision={0} value={budget[name] ?? null} onChange={(value) => setBudget({ ...budget, [name]: value })} style={{ width: "100%" }} />
    </Field>
  );
  const send = (reasoning: string): Promise<boolean> => {
    const set = Object.fromEntries(Object.entries(budget).filter(([, value]) => value !== null && value !== undefined));
    return setAccess(store, "budgets", { ...(holder.trim() === "" ? {} : { holder: holder.trim() }), budget: set, reasoning }, "Set the budget");
  };
  return (
    <Form title="Set a budget" action="Set budget" ready onSend={send}>
      <Field label="Whose" hint="Leave it empty for everyone's default.">
        <Input value={holder} onChange={(event) => setHolder(event.target.value)} />
      </Field>
      {field("inquiries", "Inquiries an hour")}
      {field("rows", "Rows an hour")}
      {field("judge_calls", "Judge calls an hour")}
    </Form>
  );
}

function RoleForm(): ReactElement {
  const store = useStore();
  const [holder, setHolder] = useState("");
  const [role, setRole] = useState<Role>("decider");
  const [within, setWithin] = useState("");
  const parts = split(within);
  return (
    <Form title="Give a person a role" action="Give the role" ready={holder.trim() !== ""} onSend={(reasoning) => setAccess(store, "grants/roles", { holder: holder.trim(), role, ...(parts.length === 0 ? {} : { within: parts }), reasoning }, `${holder.trim()} is now ${role === "owner" ? "an owner" : `a ${role}`}`)}>
      <Field label="Person">
        <Input placeholder="ben@example.com" value={holder} onChange={(event) => setHolder(event.target.value)} />
      </Field>
      <Field label="Role">
        <Select<Role> value={role} onChange={setRole} options={(["contributor", "decider", "owner"] as const).map((value) => ({ value, label: sentence(value) }))} />
      </Field>
      <Field label="Within" hint="Tables or schemas, separated by commas. Leave it empty for everywhere.">
        <Input placeholder="crm.leads.*" value={within} onChange={(event) => setWithin(event.target.value)} />
      </Field>
    </Form>
  );
}

function AgentForm(): ReactElement {
  const store = useStore();
  const [agent, setAgent] = useState("");
  const [accept, setAccept] = useState("");
  const [lock, setLock] = useState(false);
  const [within, setWithin] = useState("");
  const [hours, setHours] = useState(0);
  const [allowed, setAllowed] = useState(false);
  const form = { agent, accept, lock, within, hours, allowed };
  return (
    <Form title="Let an agent do more" action="Allow it" ready={mayGrant(form)} onSend={(reasoning) => setAccess(store, "grants/agents", { ...agentGrant(form, new Date()), reasoning }, `${agent.trim()} may now do that`)}>
      <Field label="Agent">
        <Input value={agent} onChange={(event) => setAgent(event.target.value)} />
      </Field>
      <Field label="Kinds of decision" hint="Separated by commas.">
        <Input placeholder="handling/false_alarm" value={accept} onChange={(event) => setAccept(event.target.value)} />
      </Field>
      <Checkbox checked={lock} onChange={(event) => setLock(event.target.checked)}>
        It may lock
      </Checkbox>
      <Field label="Real rows" hint="Only in a session started with --allow-agent-rows. The agent's client should also ask the person using it, but the session can't check that.">
        <Select<number> value={hours} onChange={setHours} options={ROW_HOURS} />
      </Field>
      {hours === 0 ? null : (
        <Checkbox checked={allowed} onChange={(event) => setAllowed(event.target.checked)}>
          My organization allows the model this agent uses to see this data
        </Checkbox>
      )}
      <Field label="Within" hint={withinHint(hours)}>
        <Input value={within} onChange={(event) => setWithin(event.target.value)} />
      </Field>
    </Form>
  );
}

function PolicyRow({ policy }: { policy: Policy }): ReactElement {
  const store = useStore();
  const act = (path: string, body: object, done: string): void => {
    void store.write(`decisions/${policy.id}/${path}`, body, policy.subject, done).then((wrote) => (wrote ? store.reload() : undefined));
  };
  const decides = store.decides(policy.subject);
  return (
    <tr>
      <td>
        <span className="strong">{policy.choice.statement}</span>
        <div className="second">{(policy.choice.selector.subjects ?? policy.choice.selector.columns ?? []).join(", ")}</div>
      </td>
      <td>{describeChoice(policy.choice.decides)}</td>
      <td title={policy.matches?.slice(0, 30).join("\n")}>
        {plural(policy.matches?.length ?? 0, "subject")}
        {(policy.held?.length ?? 0) > 0 ? <div className="second">leaves {policy.held?.length} alone</div> : null}
      </td>
      <td>{policy.status === "proposed" ? "Suggested" : sentence(policy.status)}</td>
      <td>
        <div className="row" style={{ justifyContent: "flex-end" }}>
          {policy.status === "proposed" && decides ? (
            <>
              <Button size="small" type="primary" onClick={() => act("accept", {}, "Accepted the policy")}>
                Accept
              </Button>
              <WithReason title="Reject the policy?" action="Reject" required onReason={(reasoning) => act("reject", { reasoning }, "Rejected the policy")}>
                <Button size="small">Reject</Button>
              </WithReason>
            </>
          ) : null}
          {policy.status === "accepted" && decides ? (
            <WithReason title="Stop this policy? What it decided stays, as Outdated, until someone decides it again." action="Stop" required onReason={(reasoning) => act("supersede", { reasoning }, "Stopped the policy")}>
              <Button size="small">Stop</Button>
            </WithReason>
          ) : null}
        </div>
      </td>
    </tr>
  );
}

export function Access(): ReactElement {
  const store = useStore();
  const { me, access, budgets, policies } = store;
  if (me === null || access === null) {
    return <Page title="Access"><Empty>Reading who may do what…</Empty></Page>;
  }
  const owner = store.isOwner();
  const claims = store.survey?.claims ?? [];
  const locks = access.locks.filter((lock) => lock.lifted === null || lock.lifted === undefined);
  const more = (me.granted?.roles ?? []).filter(live).map((grant) => `${grant.role} ${where(grant.within)}`);
  return (
    <Page title="Access" about={`You are ${me.actor.id}, ${me.role} in the whole survey${more.length > 0 ? `, and ${listed(more)}` : ""}.`}>
      <Sheet title="Claims" about="Who is working on what. A claim stops nobody, and ends 30 minutes after its holder's last activity.">
        {claims.length === 0 ? (
          <Empty>Nobody has claimed anything.</Empty>
        ) : (
          <Grid heads={["Claimed", "By", "Note", "Ends in", "Actions"]}>
            {claims.map((claim) => (
              <tr key={claim.subject}>
                <td className="code">{claim.subject}</td>
                <td>{atStart(describeActor(claim.actor))}</td>
                <td>{claim.note}</td>
                <td>{plural(minutesLeft(claim.expires_at, new Date()), "minute")}</td>
                <td style={{ textAlign: "right" }}>
                  {owner || claim.actor.id === me.actor.id ? (
                    <Button size="small" onClick={() => void release(store, claim.subject)}>
                      Release
                    </Button>
                  ) : null}
                </td>
              </tr>
            ))}
          </Grid>
        )}
      </Sheet>
      {budgets === null ? null : (
        <Sheet title="Budgets" about={`Each person and agent may ask the source and the judge so much an hour. The default is ${describeBudget(budgets.default)}.`}>
          {budgets.actors.length === 0 ? null : (
            <Grid heads={["Who", "Budget", "Used this hour"]}>
              {budgets.actors.map((actor) => (
                <tr key={actor.actor}>
                  <td>{actor.actor.startsWith("session/") ? atStart(describeActor({ id: actor.actor, kind: "session" })) : actor.actor}</td>
                  <td>
                    {sentence(describeBudget(actor.budget))}
                    {actor.from === "default" ? <span className="muted"> (the default)</span> : null}
                  </td>
                  <td>
                    {count(actor.used.inquiries)} inquiries, {count(actor.used.rows)} rows, {count(actor.used.judge_calls)} judge calls
                    {actor.over ? <div className="risk small">{sentence(actor.over.limit)} used up</div> : null}
                  </td>
                </tr>
              ))}
            </Grid>
          )}
          {owner ? <BudgetForm /> : null}
        </Sheet>
      )}
      <Sheet title="Roles" about="A contributor suggests. A decider decides. An owner also sets who may do what.">
        {access.roles.length === 0 ? null : (
          <Grid heads={["Person", "Role", "Where", "Given by", "Actions"]}>
            {access.roles.map((grant) => (
              <tr key={grant.id} className={live(grant) ? "" : "muted"}>
                <td>{grant.holder}</td>
                <td>{sentence(grant.role)}</td>
                <td>{sentence(where(grant.within))}</td>
                <td>{atStart(describeActor(grant.by))}</td>
                <td style={{ textAlign: "right" }}>
                  <Revoke grant={grant} />
                </td>
              </tr>
            ))}
          </Grid>
        )}
        {owner ? <RoleForm /> : null}
      </Sheet>
      <Sheet title="Agents" about="Agents suggest and people accept, unless you allow more here. What an agent accepts stays Not reviewed until a person confirms it.">
        {access.agents.length === 0 ? null : (
          <Grid heads={["Agent", "May", "Where", "Actions"]}>
            {access.agents.map((grant) => (
              <tr key={grant.id} className={live(grant) ? "" : "muted"}>
                <td>{grant.agent}</td>
                <td>
                  {describeAgentGrant(grant, new Date())}
                </td>
                <td>{sentence(where(grant.within))}</td>
                <td style={{ textAlign: "right" }}>
                  <Revoke grant={grant} />
                </td>
              </tr>
            ))}
          </Grid>
        )}
        {owner ? <AgentForm /> : null}
      </Sheet>
      <Sheet title="Locks" about="A locked decision changes only by its locker or an owner.">
        {locks.length === 0 ? (
          <Empty>Nothing is locked.</Empty>
        ) : (
          <Grid heads={["Locked", "By", "Reason", "Actions"]}>
            {locks.map((lock) => (
              <tr key={lock.id}>
                <td className="code">{lock.subject ?? (lock.policy ? `policy ${lock.policy}` : "A decision")}</td>
                <td>{atStart(describeActor(lock.by))}</td>
                <td>{lock.reasoning}</td>
                <td style={{ textAlign: "right" }}>
                  {mayLift(store, lock) ? (
                    <Button size="small" onClick={() => void lift(store, lock.id, lock.subject)}>
                      Unlock
                    </Button>
                  ) : null}
                </td>
              </tr>
            ))}
          </Grid>
        )}
      </Sheet>
      {policies === null ? null : (
        <Sheet title="Policies" about="A policy decides every table or column it selects. A person's own decision wins over it.">
          {policies.length === 0 ? (
            <Empty>No policies. Table settings writes one when you mark a whole table.</Empty>
          ) : (
            <Grid heads={["Reason", "Decides", "On", "Status", "Actions"]}>
              {policies.map((policy) => (
                <PolicyRow key={policy.id} policy={policy} />
              ))}
            </Grid>
          )}
        </Sheet>
      )}
    </Page>
  );
}
