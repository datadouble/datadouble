/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CalendarOutlined,
  CheckOutlined,
  ExclamationCircleOutlined,
  FontSizeOutlined,
  InfoCircleOutlined,
  KeyOutlined,
  LinkOutlined,
  MessageOutlined,
  NumberOutlined,
  StopOutlined,
  SyncOutlined,
  TableOutlined,
  FolderOutlined,
  DatabaseOutlined,
} from "@ant-design/icons";
import type { ReactElement } from "react";
import type { StatusId, TreeNode } from "../model/tree.ts";

/** Drawn for this project: a size is a copy inside a bigger one. See src/icons/NOTICE.md. */
export function SizesIcon(): ReactElement {
  return (
    <span className="anticon" aria-hidden="true">
      <svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor">
        <path fillRule="evenodd" clipRule="evenodd" d="M1 1H13V13H1V1ZM2.1 2.1H11.9V11.9H2.1V2.1ZM2.1 5H9V11.9H7.9V6.1H2.1V5ZM2.1 9H5V11.9H3.9V10.1H2.1V9Z" />
      </svg>
    </span>
  );
}

/** The mark: a green cube in front of its double. */
export function Mark(): ReactElement {
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" strokeWidth="1.8" strokeLinejoin="round" strokeLinecap="round" aria-hidden="true">
      <path d="M6 17.5 1.6 15V6L9 1.8l4.2 2.4" stroke="#8c9a92" />
      <path d="M14.5 5.5 22 9.800v8.400L14.5 22.5 7 18.200V9.800ZM7 9.800l7.500 4.200L22 9.800M14.5 14v8.500" stroke="#15803d" />
    </svg>
  );
}

const STATUS_ICONS: Partial<Record<StatusId, ReactElement>> = {
  question: <MessageOutlined />,
  stale: <SyncOutlined />,
  proposed: <InfoCircleOutlined />,
  unresolved: <ExclamationCircleOutlined />,
  accepted: <CheckOutlined />,
  excluded: <StopOutlined />,
};

export function StatusIcon({ status }: { status: StatusId }): ReactElement | null {
  return STATUS_ICONS[status] ?? null;
}

/** The icon of a tree's row: its level, or a column's kind of type. */
export function NodeIcon({ node, kind = null, refers = false }: { node: TreeNode; kind?: string | null; refers?: boolean }): ReactElement {
  switch (node.level) {
    case "database":
      return <DatabaseOutlined />;
    case "schema":
      return <FolderOutlined />;
    case "table":
      return <TableOutlined />;
    default:
      if (refers) {
        return <LinkOutlined style={{ color: "#0b7285" }} />;
      }
      if (node.name === "id") {
        return <KeyOutlined style={{ color: "var(--warn)" }} />;
      }
      if (kind !== null && /date|time|interval/i.test(kind)) {
        return <CalendarOutlined />;
      }
      return kind !== null && /int|num|dec|float|double|real|money/i.test(kind) ? <NumberOutlined /> : <FontSizeOutlined />;
  }
}
