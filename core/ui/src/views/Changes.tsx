/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { Button, Checkbox } from "antd";
import type { ReactElement } from "react";
import { atStart, describeActor, describeChange, shortTime } from "../model/words.ts";
import { Empty, Page, Sheet } from "../parts/layout.tsx";
import { useStore } from "../session/store.ts";

export function Changes(): ReactElement {
  const store = useStore();
  return (
    <Page title={store.everyone ? "Everyone's changes" : "My changes"} about="This session's changes, newest first. Undo puts back what was there, and History keeps both.">
      <Sheet
        title="Changes"
        extra={
          store.isOwner() ? (
            <Checkbox checked={store.everyone} onChange={(event) => void store.showEveryone(event.target.checked)}>
              Show everyone's
            </Checkbox>
          ) : null
        }
      >
        {store.changes.length === 0 ? (
          <Empty>No changes yet.</Empty>
        ) : (
          <table className="grid">
            <thead>
              <tr>
                <th scope="col">Change</th>
                {store.everyone ? <th scope="col">By</th> : null}
                <th scope="col">When (UTC)</th>
                <th scope="col">
                  <span className="hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {store.changes.map((change) => {
                const words = describeChange(change);
                return (
                  <tr key={change.id} className={change.undone_by ? "muted" : ""}>
                    <td>
                      {words.text}
                      {words.note ? <div className="second">{words.note}</div> : null}
                      {!change.can_undo && !change.undone_by && change.why_not ? <div className="second">{change.why_not}</div> : null}
                    </td>
                    {store.everyone ? <td>{atStart(describeActor(change.actor))}</td> : null}
                    <td style={{ whiteSpace: "nowrap" }}>{shortTime(change.at)}</td>
                    <td style={{ textAlign: "right" }}>
                      {change.undone_by ? (
                        "Undone"
                      ) : (
                        <Button size="small" disabled={!change.can_undo} onClick={() => void store.undo(change.id)}>
                          Undo
                        </Button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </Sheet>
    </Page>
  );
}
