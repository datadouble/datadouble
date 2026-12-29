/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Input, Popconfirm, Tooltip } from "antd";
import { type ReactElement, type ReactNode, useState } from "react";
import { statusInfo, type StatusId } from "../model/tree.ts";
import type { Traced } from "../model/words.ts";
import type { Held } from "../model/rows.ts";
import { StatusIcon } from "./icons.tsx";

const TONES: Partial<Record<StatusId, string>> = { question: "warn", stale: "warn", unresolved: "warn", proposed: "accent", accepted: "ok", adopted: "muted", excluded: "muted", unreviewed: "muted" };

/** A status's icon and word: color is never its only sign. */
export function Status({ status, words }: { status: StatusId; words?: string }): ReactElement {
  const info = statusInfo(status);
  return (
    <span className={`row ${TONES[status] ?? ""}`} style={{ gap: 6, whiteSpace: "nowrap", ...(status === "proposed" ? { color: "var(--accent)" } : {}) }} title={info.help}>
      <StatusIcon status={status} />
      <span>{words ?? info.label}</span>
    </span>
  );
}

/** What the copy holds, as "Real", "Fake", or "Real → Fake" for a suggestion. */
export function HeldWords({ held, warning = true }: { held: Held; warning?: boolean }): ReactElement {
  if (held.suggested !== null) {
    return (
      <span className="ok">
        {held.text ? `${held.text} → ` : "→ "}
        {held.suggested}
      </span>
    );
  }
  if (held.warning !== null) {
    return (
      <span className="warn">
        {held.text}
        {warning ? `, ${held.warning}` : ""}
      </span>
    );
  }
  return <span className={held.real || held.text === "" ? "" : "ok"}>{held.text}</span>;
}

/** Words for something numbered, with the number on hover. */
export function Trace({ said }: { said: Traced }): ReactElement {
  return said.title ? (
    <Tooltip title={said.title}>
      <span>{said.text}</span>
    </Tooltip>
  ) : (
    <span>{said.text}</span>
  );
}

/** A button that asks for a reason in a small pop-up before it acts. */
export function WithReason({ title, action, required, onReason, children }: { title: string; action: string; required: boolean; onReason: (reason: string) => void; children: ReactElement }): ReactElement {
  const [reason, setReason] = useState("");
  return (
    <Popconfirm
      icon={null}
      title={title}
      description={<Input.TextArea aria-label="Reason" autoFocus rows={2} style={{ width: 260 }} placeholder={required ? "Reason" : "Reason (optional)"} value={reason} onChange={(event) => setReason(event.target.value)} />}
      okText={action}
      okButtonProps={{ disabled: required && reason.trim() === "" }}
      onConfirm={() => {
        onReason(reason.trim());
        setReason("");
      }}
    >
      {children}
    </Popconfirm>
  );
}

export function Field({ label, hint, children }: { label: ReactNode; hint?: ReactNode; children: ReactNode }): ReactElement {
  return (
    <label className="field">
      <span className="strong">{label}</span>
      {children}
      {hint ? <span className="small muted">{hint}</span> : null}
    </label>
  );
}

export function Banner({ tone, children }: { tone: "warning" | "good" | "danger"; children: ReactNode }): ReactElement {
  return (
    <div className={`banner ${tone}`} role={tone === "danger" ? "alert" : "note"}>
      {children}
    </div>
  );
}

/** Whether a key press belongs to a field, a menu or a dialog rather than the page. */
export function typing(event: KeyboardEvent): boolean {
  const target = event.target instanceof Element ? event.target : null;
  return event.ctrlKey || event.metaKey || event.altKey || target?.closest("input, textarea, select, [contenteditable], [role=dialog], [role=menu], [role=listbox]") != null || document.querySelector(".ant-modal-wrap:not([style*='display: none'])") !== null;
}
