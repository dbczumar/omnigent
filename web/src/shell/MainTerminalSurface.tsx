// The session page's terminal surface: the panes view where it shows, else the Terminal view as
// it always was.

import { type ComponentProps, Suspense } from "react";

import { retryingChunk } from "@/components/BrowserPane/designTools/retryingChunk";
import { RenderErrorBoundary } from "@/components/RenderErrorBoundary";

import { MainTerminalView } from "./MainTerminalView";
import { useMarkPanesViewFallback, usePanesView } from "./panesViewGate";
import { PublishedTerminalView } from "./PublishedTerminalView";
import type { SplitPanesMainView } from "./SplitPanesMainView";
import { useWideTabsSidebar } from "./useTabsSidebar";

// The panes view loads only where it shows, so its code stays out of the session page's bundle
// with workspace_sidebar_v2 off. It can load while the surface is mounted hidden, so a failed
// load is tried again later rather than reloading the page.
const splitPanesChunk = retryingChunk<ComponentProps<typeof SplitPanesMainView>>(
  () => import("./SplitPanesMainView").then((module) => module.SplitPanesMainView),
  { reloadOnStaleBuild: true },
);

export interface MainTerminalSurfaceProps extends ComponentProps<typeof MainTerminalView> {
  /** The session shows Chat, so a split beside it shows the web chat as the agent's pane. */
  chatShown?: boolean;
}

export function MainTerminalSurface({ chatShown, splittable, ...props }: MainTerminalSurfaceProps) {
  const panesView = usePanesView();
  const SplitPanes = splitPanesChunk.useComponent();
  const wideTabsSidebar = useWideTabsSidebar();
  if (panesView) {
    // Nothing shows while it loads, so no terminal attaches here before the panes take it. If
    // the panes view fails to render, the session keeps its chat and gets the Terminal view.
    return (
      <RenderErrorBoundary
        name="the terminal panes"
        resetKey={props.conversationId}
        fallback={<PanesViewFallback {...props} splittable={splittable} />}
      >
        <Suspense fallback={null}>
          <SplitPanes {...props} chatShown={chatShown} removesEndedPanes={wideTabsSidebar} />
        </Suspense>
      </RenderErrorBoundary>
    );
  }
  return <MainTerminalView {...props} splittable={splittable} />;
}

/** The classic Terminal view in a failed panes view's place, marked so its header splits show. */
function PanesViewFallback(props: ComponentProps<typeof PublishedTerminalView>) {
  useMarkPanesViewFallback(props.conversationId);
  return <PublishedTerminalView {...props} />;
}
