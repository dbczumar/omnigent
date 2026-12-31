import type { ComponentProps } from "react";

import { retryingChunk } from "@/components/BrowserPane/designTools/retryingChunk";
import type { TerminalView } from "@/components/blocks/TerminalView";

// xterm loads after the session page's first paint, often into a terminal mounted hidden to
// pre-warm. A chunk that fails then, as when the server restarts, must not reach the app's chunk
// boundary, which would reload the page onto the browser's error page; it is tried again later,
// and the page reloads only once the server answers.
export const terminalViewChunk = retryingChunk<ComponentProps<typeof TerminalView>>(
  () => import("@/components/blocks/TerminalView").then((module) => module.TerminalView),
  { reloadOnStaleBuild: true },
);
