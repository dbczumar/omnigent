// Context tracking whether the active chat belongs to an Omni Agent and
// whether a Manager has explicitly opened "Open internals". When
// `isOmniAgentChat && !showInternals`, the strict Omni-chat render allowlist
// hides all internal plumbing from the transcript and composer.

import { createContext, useContext } from "react";

export interface OmniChatViewState {
  /** True while rendering inside an Omni Agent workspace chat. */
  isOmniAgentChat: boolean;
  /** True only after a Manager explicitly toggles "Open internals". */
  showInternals: boolean;
  setShowInternals: (next: boolean) => void;
  /** True when the workspace is already showing the calm amber monthly spend limit banner. */
  budgetPaused?: boolean;
}

const DEFAULT_OMNI_CHAT_VIEW: OmniChatViewState = {
  isOmniAgentChat: false,
  showInternals: false,
  setShowInternals: () => {},
  budgetPaused: false,
};

export const OmniChatViewContext = createContext<OmniChatViewState>(DEFAULT_OMNI_CHAT_VIEW);

export function useOmniChatView(): OmniChatViewState {
  return useContext(OmniChatViewContext);
}

/** True when the strict Omni-chat render allowlist should hide internal plumbing. */
export function useOmniChatStrictAllowlist(): boolean {
  const { isOmniAgentChat, showInternals } = useContext(OmniChatViewContext);
  return isOmniAgentChat && !showInternals;
}

/** True when the Omni Agent workspace already renders the amber monthly spend limit banner. */
export function useOmniChatBudgetPaused(): boolean {
  const { isOmniAgentChat, budgetPaused } = useContext(OmniChatViewContext);
  return isOmniAgentChat && Boolean(budgetPaused);
}
