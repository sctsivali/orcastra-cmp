"use client";

import { useRef, type RefObject } from "react";

type AutoFocusHandler = (event: Event) => void;

/**
 * Returns focus to the control that opened a dialog, or a keyboard user lands on <body> and has to
 * tab through the whole page back to their row.
 *
 * important: Radix's modal Content defaults onCloseAutoFocus to
 * `event.preventDefault(); context.triggerRef.current?.focus();`, which cancels FocusScope's own
 * restore and focuses the trigger. Most dialogs here use no trigger: they are controlled through
 * `open`/`onOpenChange` with their opener elsewhere, usually a link in a table cell, so triggerRef is
 * null and nothing would get focus.
 *
 * So the opener is captured here. onOpenAutoFocus fires before FocusScope moves focus into the
 * content, the last moment document.activeElement is still the control the user pressed. Radix runs a
 * caller's handler before the built-in one and honours defaultPrevented, so preventing here
 * suppresses the null-trigger focus, and a caller that wants different behaviour can still prevent it
 * first.
 */
export function useReturnFocus({ onOpenAutoFocus, onCloseAutoFocus, fallbackFocus }: {
  onOpenAutoFocus?: AutoFocusHandler;
  onCloseAutoFocus?: AutoFocusHandler;
  /** Takes focus when the opener is gone by then. It needs a tabIndex. */
  fallbackFocus?: RefObject<HTMLElement | null>;
}): { onOpenAutoFocus: AutoFocusHandler; onCloseAutoFocus: AutoFocusHandler } {
  const openerRef = useRef<HTMLElement | null>(null);

  return {
    onOpenAutoFocus: (event) => {
      const active = document.activeElement;
      openerRef.current = active instanceof HTMLElement ? active : null;
      onOpenAutoFocus?.(event);
    },
    onCloseAutoFocus: (event) => {
      onCloseAutoFocus?.(event);
      if (event.defaultPrevented) return;
      const opener = openerRef.current;
      // A background refetch can replace the row while the dialog is open and detach the opener.
      // Focusing a detached node does nothing, so the built-in behaviour runs then.
      const target = opener?.isConnected ? opener : fallbackFocus?.current;
      if (!target) return;
      event.preventDefault();
      // important: preventScroll, as Radix's own FocusScope restore does. A created row is scrolled
      // into view while its dialog is still closing (useRowFocus), and a plain focus() would scroll
      // back up to the Create button and leave the row off screen.
      target.focus({ preventScroll: true });
    },
  };
}
