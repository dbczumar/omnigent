import { ApiError } from "@/lib/apiError";
import { DocumentTitle } from "@/lib/documentTitle";
import { Link } from "@/lib/routing";
import { Button } from "@/components/ui/button";

/** Where a not-found state's one way back goes. */
export const START_NEW_CHAT = { label: "Start a new chat", to: "/" } as const;
export const BACK_TO_TASKS = { label: "Back to Tasks", to: "/inbox" } as const;

export const CHAT_NOT_FOUND = "Chat not found";

/** Whether a chat's load failed because the chat doesn't exist (or isn't the viewer's). */
export function isMissingConversation(error: Error | null): boolean {
  return error instanceof ApiError && error.status === 404;
}

/**
 * The page shown when something a link names doesn't exist: a heading, one plain
 * line and one way back. *titleTab* off leaves the tab title to a page that owns it.
 */
export function NotFoundState({
  title,
  message,
  action,
  titleTab = true,
}: {
  title: string;
  message: string;
  action: { label: string; to: string };
  titleTab?: boolean;
}) {
  return (
    <div className="flex flex-1 items-center justify-center px-6" data-testid="not-found-state">
      {titleTab && <DocumentTitle title={title} />}
      <div className="flex max-w-sm flex-col items-center gap-3 text-center">
        <h1 className="font-medium text-foreground text-lg">{title}</h1>
        <p className="text-muted-foreground text-ui">{message}</p>
        <Button asChild variant="outline">
          <Link to={action.to}>{action.label}</Link>
        </Button>
      </div>
    </div>
  );
}

/**
 * Generic 404 page for unmatched client routes. Reached via React
 * Router's wildcard route inside the AppShell layout, so the sidebar
 * remains visible. The server's SPA fallback (`_SPAStaticFiles`) hands
 * any extensionless URL to the SPA, so a typed-in `/foo` lands here
 * after the bundle boots — not on a server-rendered 404.
 */
export function NotFoundPage() {
  return (
    <NotFoundState
      title="Page not found"
      message="The URL you followed doesn't match any route in this app."
      action={{ label: "Back to home", to: "/" }}
    />
  );
}

/** A task link whose task doesn't exist, or that this person can't see. */
export function TaskNotFound({ titleTab = true }: { titleTab?: boolean }) {
  return (
    <NotFoundState
      title="Task not found"
      message="There's no task at this link."
      action={BACK_TO_TASKS}
      titleTab={titleTab}
    />
  );
}
