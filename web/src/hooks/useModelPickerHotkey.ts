// Ctrl+Shift+M (every platform, including macOS) opens the composer's model
// picker: the keyboard equivalent of typing bare "/model", reachable without
// leaving the keyboard.
//
// Ctrl, not the Mac Cmd command-modifier: every Cmd form of M collides on
// macOS (⌘M minimizes the window, ⌥⌘M minimizes all, ⌘⇧M is Chrome's profile
// switcher). Ctrl+Shift+M is free on macOS and was already the Win/Linux chord,
// so one binding works everywhere. Like its sibling hotkeys it bails when focus
// sits in a surface that owns its own keys (xterm terminals, the Monaco editor).

import { useEffect, useRef, useSyncExternalStore } from "react";

import { matchesShortcut, shortcutKeys } from "@/lib/shortcuts/registry";

/** Glyphs for the chord `isModelPickerHotkey` matches; shown in control tooltips. */
export const MODEL_PICKER_KEYS = shortcutKeys("model.picker");

/** Selector for surfaces that own their keystrokes (terminals, code editor). */
const HOTKEY_OWNING_SURFACES = ".xterm, .monaco-editor";

/** True when the event is the model-picker chord: Ctrl + Shift + M, no Cmd/Alt.
 *  Ctrl on every platform (see file header). */
export function isModelPickerHotkey(e: globalThis.KeyboardEvent): boolean {
  return matchesShortcut(e, "model.picker");
}

/** Does focus sit inside a surface that owns its keystrokes (xterm / Monaco)? */
function focusOwnsHotkey(): boolean {
  const el = document.activeElement;
  return el instanceof Element && el.closest(HOTKEY_OWNING_SURFACES) !== null;
}

/**
 * Bind Ctrl+Shift+M to open the composer's model picker.
 *
 * @param onOpen  Open the picker (pass the same nonce bump the "/model" submit
 *   path uses).
 * @param enabled Mirror the gear's open path (a model picker exists and the
 *   gear is not disabled: not read-only, unreachable, or busy); pass `false` to
 *   leave the chord untouched when there's nothing to open. Defaults on.
 */
export function useModelPickerHotkey(onOpen: () => void, enabled = true): void {
  // Held in a ref so the bound handler always calls the latest closure without
  // re-registering on every render.
  const latest = useRef(onOpen);
  latest.current = onOpen;

  useEffect(() => {
    if (!enabled) return;
    const handler = (e: globalThis.KeyboardEvent): void => {
      // Ignore auto-repeat: holding the chord would reopen the picker.
      if (e.repeat) return;
      if (!isModelPickerHotkey(e)) return;
      if (focusOwnsHotkey()) return;
      e.preventDefault();
      e.stopPropagation();
      latest.current();
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [enabled]);
}

// Sessions whose composer can open its model picker now, so a card shows the
// action only where a click opens the right picker.
const pickerOpeners = new Map<string, () => void>();
const pickerSubscribers = new Set<() => void>();

function notifyPickerSubscribers(): void {
  for (const notify of pickerSubscribers) notify();
}

function subscribePickers(notify: () => void): () => void {
  pickerSubscribers.add(notify);
  return () => pickerSubscribers.delete(notify);
}

/** Open a session's model picker; `false` when its composer can't open one now. */
export function requestModelPicker(sessionId: string | null): boolean {
  const open = sessionId ? pickerOpeners.get(sessionId) : undefined;
  open?.();
  return open !== undefined;
}

/** True while `sessionId`'s composer can open its model picker. */
export function useModelPickerAvailable(sessionId: string | null): boolean {
  return useSyncExternalStore(subscribePickers, () =>
    sessionId ? pickerOpeners.has(sessionId) : false,
  );
}

/**
 * Let cards in a session's chat open its composer's model picker.
 *
 * @param sessionId The composer's session, or `null` before it has one.
 * @param onOpen    Open the picker (the same nonce bump the hotkey uses).
 * @param enabled   Gated like the hotkey; `false` withdraws the offer.
 */
export function useModelPickerRequests(
  sessionId: string | null,
  onOpen: () => void,
  enabled = true,
): void {
  const latest = useRef(onOpen);
  latest.current = onOpen;

  useEffect(() => {
    if (!enabled || !sessionId) return;
    const open = (): void => latest.current();
    pickerOpeners.set(sessionId, open);
    notifyPickerSubscribers();
    return () => {
      if (pickerOpeners.get(sessionId) === open) pickerOpeners.delete(sessionId);
      notifyPickerSubscribers();
    };
  }, [enabled, sessionId]);
}
