// A linked pull request's changed files, read from GitHub only once someone opens them.

import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import {
  factoryKeys,
  getTicketPullRequestFiles,
  type TicketPullRequestFile,
} from "@/lib/factoryApi";
import { retryTransientErrors } from "@/lib/queryRetry";
import { cn } from "@/lib/utils";

// Opened again within a minute, the list is the last read, as the server's cache would be.
const PULL_REQUEST_FILES_STALE_MS = 60_000;

const STATUS_MARK: Record<TicketPullRequestFile["status"], { mark: string; label: string }> = {
  added: { mark: "A", label: "Added" },
  removed: { mark: "D", label: "Deleted" },
  renamed: { mark: "R", label: "Renamed" },
  modified: { mark: "M", label: "Modified" },
};

const UNAVAILABLE: Record<string, string> = {
  inaccessible: "GitHub didn’t show this pull request’s files to your account.",
  rate_limited: "GitHub is limiting reads right now.",
  timeout: "GitHub took too long to answer.",
  unsupported_host: "Changed files show for GitHub pull requests only.",
};

/** Whether the files of the pull request at *parsed* can be listed. */
export function listsChangedFiles(parsed: URL): boolean {
  return (
    parsed.protocol === "https:" &&
    parsed.hostname === "github.com" &&
    !parsed.search &&
    !parsed.hash &&
    /^\/[^/]+\/[^/]+\/pull\/[1-9]\d*$/.test(parsed.pathname)
  );
}

/** The changed files of the pull request at *url*, linked on the listing page at *after*. */
export function FactoryTicketPullRequestFiles({
  id,
  projectId,
  ticketId,
  url,
  after,
}: {
  id: string;
  projectId: string;
  ticketId: string;
  url: string;
  after: string | null;
}) {
  const files = useQuery({
    queryKey: factoryKeys.ticketPullRequestFiles(projectId, ticketId, url),
    queryFn: () => getTicketPullRequestFiles(projectId, ticketId, url, after),
    staleTime: PULL_REQUEST_FILES_STALE_MS,
    retry: retryTransientErrors,
  });
  const message = (text: string, retry: boolean) => (
    <div id={id} role="status" className="px-3 pb-2.5 text-sm text-muted-foreground">
      {text}
      {retry && (
        <Button
          variant="ghost"
          size="xs"
          disabled={files.isFetching}
          onClick={() => void files.refetch()}
        >
          Try again
        </Button>
      )}
    </div>
  );
  if (files.isPending) return message("Loading changed files…", false);
  if (files.isError) return message("Couldn’t load the changed files.", true);
  const read = files.data;
  if (read.availability === "unavailable") {
    const text = UNAVAILABLE[read.reason] ?? "GitHub couldn’t list the changed files.";
    return message(text, read.reason !== "inaccessible" && read.reason !== "unsupported_host");
  }
  if (read.files.length === 0) return message("No changed files.", false);
  return (
    <div id={id} className="px-3 pb-2.5">
      <ul aria-label="Changed files" className="flex flex-col gap-1">
        {read.files.map((file) => {
          const status = STATUS_MARK[file.status];
          return (
            <li key={file.path} className="flex min-w-0 items-baseline gap-2 text-xs">
              <span
                title={status.label}
                className={cn(
                  "w-3 shrink-0 text-center font-mono font-semibold",
                  file.status === "added" && "text-emerald-600",
                  file.status === "removed" && "text-red-600",
                  file.status !== "added" && file.status !== "removed" && "text-amber-600",
                )}
              >
                <span aria-hidden>{status.mark}</span>
                <span className="sr-only">{status.label}</span>
              </span>
              <span className="min-w-0 flex-1 font-mono wrap-anywhere">
                {file.previous_path ? `${file.previous_path} → ${file.path}` : file.path}
              </span>
              {(file.additions !== null || file.deletions !== null) && (
                <span className="shrink-0 tabular-nums text-muted-foreground">
                  {file.additions !== null && (
                    <span className="text-emerald-600">+{file.additions}</span>
                  )}{" "}
                  {file.deletions !== null && (
                    <span className="text-red-600">−{file.deletions}</span>
                  )}
                </span>
              )}
            </li>
          );
        })}
      </ul>
      {read.truncated && (
        <p className="mt-1.5 text-xs text-muted-foreground">
          GitHub lists more files. Open the pull request to see them all.
        </p>
      )}
    </div>
  );
}
