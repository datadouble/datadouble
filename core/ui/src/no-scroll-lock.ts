/*
 * Copyright (c) 2026- Tight Line LLC
 * SPDX-License-Identifier: MIT
 */

/**
 * Stands in for @rc-component/portal's useScrollLocker, which writes a
 * `<style>` element that the page's Content-Security-Policy blocks. The
 * page's regions scroll by themselves and its body never does, so a dialog
 * has nothing to lock (docs/refine-ui.md#csp).
 */
export default function useScrollLocker(): void {
  // Nothing to do.
}
