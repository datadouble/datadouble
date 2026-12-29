/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

import { CloseOutlined } from "@ant-design/icons";
import { Button } from "antd";
import { type PointerEvent, type ReactElement, type ReactNode, useCallback, useState, useSyncExternalStore } from "react";

// How the page's regions fit the window (docs/refine-ui.md#narrow).

const subscribe = (listener: () => void): (() => void) => {
  addEventListener("resize", listener);
  return () => removeEventListener("resize", listener);
};

export interface Room {
  /** The sidebar shows its names, not only its icons. */
  sidebar: boolean;
  /** The side panel fits beside the table. */
  panel: boolean;
  /** The tree fits beside the table. */
  tree: boolean;
}

export function useRoom(): Room {
  const width = useSyncExternalStore(subscribe, () => innerWidth);
  return { sidebar: width >= 1440, panel: width >= 1304, tree: width >= 944 };
}

/** A region's width, which a person drags and the browser remembers. */
export function useWidth(name: "tree" | "panel", usual: number, least: number, most: number): [number, (width: number) => void] {
  const [width, setWidth] = useState(() => {
    const kept = Number(localStorage.getItem(`datadouble.width.${name}`));
    return kept >= least && kept <= most ? kept : usual;
  });
  const set = useCallback(
    (wanted: number) => {
      const next = Math.round(Math.max(least, Math.min(most, wanted)));
      setWidth(next);
      localStorage.setItem(`datadouble.width.${name}`, String(next));
    },
    [name, least, most],
  );
  return [width, set];
}

/** The edge of a region, to drag, or to move with the arrow keys. `side` is where the region is. */
export function Grip({ label, side, width, onWidth }: { label: string; side: "left" | "right"; width: number; onWidth: (width: number) => void }): ReactElement {
  const way = side === "left" ? 1 : -1;
  const down = (event: PointerEvent<HTMLDivElement>): void => {
    const from = event.clientX;
    const grip = event.currentTarget;
    grip.setPointerCapture(event.pointerId);
    const move = (moved: globalThis.PointerEvent): void => onWidth(width + way * (moved.clientX - from));
    grip.addEventListener("pointermove", move);
    grip.addEventListener("pointerup", () => grip.removeEventListener("pointermove", move), { once: true });
  };
  return (
    <div
      className="grip"
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      aria-valuenow={width}
      tabIndex={0}
      onPointerDown={down}
      onKeyDown={(event) => {
        const step = { ArrowRight: 16, ArrowLeft: -16 }[event.key];
        if (step !== undefined) {
          event.preventDefault();
          onWidth(width + way * step);
        }
      }}
    />
  );
}

/** A side panel: a header with its title and subject, a body, and a footer when there is something to save. */
export function SidePanel({ title, subject, onClose, over, foot, children, width, onWidth, alone = false }: {
  title: string;
  subject?: string | undefined;
  onClose: () => void;
  over: boolean;
  foot?: ReactNode;
  children: ReactNode;
  width: number;
  onWidth: (width: number) => void;
  /** No tool rail beside it. */
  alone?: boolean;
}): ReactElement {
  return (
    <aside className={`panel${over ? " over" : ""}${alone ? " alone" : ""}`} style={{ width }} aria-label={title}>
      <Grip label={`Resize ${title}`} side="right" width={width} onWidth={onWidth} />
      <header className="panel-head">
        <h2>{title}</h2>
        <span className="grow cut muted" title={subject}>
          {subject}
        </span>
        <Button type="text" icon={<CloseOutlined />} aria-label={`Close ${title}`} onClick={onClose} />
      </header>
      <div className="panel-body stack">{children}</div>
      {foot ? <footer className="panel-foot">{foot}</footer> : null}
    </aside>
  );
}

/** An area without a tree: its title, and what it holds. */
export function Page({ title, about, extra, children }: { title: string; about?: ReactNode; extra?: ReactNode; children: ReactNode }): ReactElement {
  return (
    <main className="main">
      <div className="toolbar" style={{ minHeight: 48 }}>
        <h1>{title}</h1>
        <span className="grow muted small">{about}</span>
        {extra}
      </div>
      <div className="scroll">{children}</div>
    </main>
  );
}

export function Sheet({ title, about, extra, children }: { title: string; about?: ReactNode; extra?: ReactNode; children: ReactNode }): ReactElement {
  return (
    <section className="sheet" aria-label={title}>
      <div className="sheet-head">
        <h3>{title}</h3>
        <span className="muted small grow">{about}</span>
        {extra}
      </div>
      {children}
    </section>
  );
}

export function Empty({ children }: { children: ReactNode }): ReactElement {
  return <div className="empty">{children}</div>;
}
