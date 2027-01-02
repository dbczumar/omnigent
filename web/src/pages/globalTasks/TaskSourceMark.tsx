import {
  ClockIcon,
  CornerUpRightIcon,
  type LucideIcon,
  MailIcon,
  MessageSquareIcon,
  UserIcon,
} from "lucide-react";
import type { ComponentType } from "react";

import {
  TRIGGER_TEMPLATES,
  type TriggerSource,
  triggerServiceName,
} from "@/components/scheduled/triggerTemplates";
import { Button } from "@/components/ui/button";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import type { TicketLabel } from "@/lib/factoryApi";
import type { GlobalTaskSource, TaskSourceKind } from "@/lib/globalTasksApi";
import { longRelativeTime } from "@/lib/relativeTime";
import { cn } from "@/lib/utils";
import { personName } from "@/projectHome/factoryTicketLabels";
import {
  TASK_SOURCE_LABEL,
  TASK_SOURCE_META_LABEL,
  TASK_SOURCE_QUOTE_LABEL,
  TASK_SOURCE_URL_LABEL,
} from "@/pages/globalTasks/taskLabels";

/** How a person's source reads where no name or email is known, such as a copy on another board. */
const SOMEONE = "Someone";
/** The requester id a single-user server records for its one person. */
const SINGLE_USER_ID = "local";
/** The names a person's source stores that say nothing about who they are. */
const PERSON_PLACEHOLDER_NAMES: ReadonlySet<string> = new Set(["You", SOMEONE, "A person"]);

const OWN_KIND_ICONS: Record<Exclude<TaskSourceKind, TriggerSource>, LucideIcon> = {
  chat: MessageSquareIcon,
  agent: CornerUpRightIcon,
  person: UserIcon,
  schedule: ClockIcon,
  gmail: MailIcon,
};

/** A kind's own mark color where its service has one; the rest are muted. */
const OWN_KIND_CLASSES: Partial<Record<Exclude<TaskSourceKind, TriggerSource>, string>> = {
  gmail: "text-red-600",
};

const OWN_KIND_NAMES: Record<Exclude<TaskSourceKind, TriggerSource>, string> = {
  chat: "Chat",
  agent: "Another agent",
  person: "People",
  schedule: "Schedule",
  gmail: "Gmail",
};

function isWatchedKind(kind: string): kind is TriggerSource {
  return Object.hasOwn(TRIGGER_TEMPLATES, kind);
}

function isOwnKind(kind: string): kind is Exclude<TaskSourceKind, TriggerSource> {
  return Object.hasOwn(OWN_KIND_ICONS, kind);
}

/** Whether this app knows how to show *kind*; a kind it doesn't know shows nothing. */
export function isKnownSourceKind(kind: string): kind is TaskSourceKind {
  return isWatchedKind(kind) || isOwnKind(kind);
}

/** The kind's name, as the Filter menu lists it. */
export function sourceKindName(kind: string): string {
  if (isWatchedKind(kind)) return triggerServiceName(kind);
  if (isOwnKind(kind)) return OWN_KIND_NAMES[kind];
  return kind;
}

function kindIcon(kind: string): {
  Icon: ComponentType<{ className?: string }>;
  className: string;
} | null {
  if (isWatchedKind(kind)) {
    const template = TRIGGER_TEMPLATES[kind];
    return { Icon: template.icon, className: template.iconClassName };
  }
  if (isOwnKind(kind))
    return {
      Icon: OWN_KIND_ICONS[kind],
      className: OWN_KIND_CLASSES[kind] ?? "text-muted-foreground",
    };
  return null;
}

/** The kind's mark, drawn as its service is everywhere else; decorative, so callers name it. */
export function TaskSourceKindIcon({ kind, className }: { kind: string; className?: string }) {
  const look = kindIcon(kind);
  if (look == null) return null;
  const { Icon } = look;
  return (
    <span aria-hidden="true" className="contents" data-source-kind={kind}>
      <Icon className={cn("size-[15px] shrink-0", look.className, className)} />
    </span>
  );
}

/**
 * A person's source as the viewer reads it: "You" when the viewer is the requester, else the
 * person's name, from the source when it's a real one or else from their id, else "Someone".
 * Single-user servers file every request as "local", which is always the viewer, even before
 * the viewer's identity loads.
 */
function requesterName(source: GlobalTaskSource, viewerId: string | null): string {
  const who = source.who?.trim() ?? "";
  if (who === SINGLE_USER_ID || (who !== "" && viewerId !== null && who === viewerId)) return "You";
  const name = source.name.trim();
  if (name !== "" && !PERSON_PLACEHOLDER_NAMES.has(name)) return name;
  return who !== "" ? personName(who) : SOMEONE;
}

/** The source's name as people read it; a person's is who asked, as the viewer knows them. */
export function sourceName(source: GlobalTaskSource, viewerId: string | null): string {
  return source.kind === "person" ? requesterName(source, viewerId) : source.name;
}

/** "Slack · #channel": the name and, when recorded, where in it. */
export function sourceTitle(source: GlobalTaskSource, viewerId: string | null): string {
  return [sourceName(source, viewerId), source.where].filter(Boolean).join(" · ");
}

/** The source as a screen reader names its mark, e.g. "From Slack". */
export function sourceLabel(source: GlobalTaskSource, viewerId: string | null): string {
  return source.kind === "person" ? sourceName(source, viewerId) : `From ${source.name}`;
}

/** Who it came from, as the viewer reads it; nothing for a person, whose name is the title. */
function sourceWho(source: GlobalTaskSource, viewerId: string | null): string | null {
  if (source.kind === "person") return null;
  const who = source.who?.trim();
  if (!who) return null;
  return viewerId !== null && who === viewerId ? "you" : who;
}

function sourceWhen(source: GlobalTaskSource): string | null {
  return source.when ? longRelativeTime(source.when * 1000) || null : null;
}

/** A GitHub pull request's page, or one of its tabs, rather than an issue's. */
const GITHUB_PULL_REQUEST_URL = /^https:\/\/github\.com\/[^/]+\/[^/]+\/pull\/\d+(?:[/?#]|$)/i;

/** Safe in-app chat link (e.g. `/c/<session_id>`). */
const IN_APP_CHAT_PATH = /^\/c\/[a-zA-Z0-9_-]+$/;

/** "Open in Slack", "Open issue", "Open PR": what the source's button opens at *url*. */
export function sourceOpenLabel(kind: string, url?: string | null): string {
  if (kind === "github" && url && GITHUB_PULL_REQUEST_URL.test(url)) return "Open PR";
  if (kind === "chat" && url && IN_APP_CHAT_PATH.test(url.trim())) return "Open chat";
  switch (kind) {
    case "slack":
      return "Open in Slack";
    case "gmail":
      return "Open in Gmail";
    case "pagerduty":
      return "Open incident";
    case "github":
    case "jira":
    case "linear":
      return "Open issue";
    case "google_calendar":
      return "Open event";
    default:
      return "Open message";
  }
}

function inAppChatPath(source: GlobalTaskSource): string | null {
  if (!source.url) return null;
  const trimmed = source.url.trim();
  return IN_APP_CHAT_PATH.test(trimmed) ? trimmed : null;
}

/** Only web links open; any other scheme, or a link that doesn't parse, isn't a link at all. */
function webUrl(source: GlobalTaskSource): URL | null {
  if (!source.url || !/^https?:\/\//i.test(source.url)) return null;
  try {
    return new URL(source.url);
  } catch {
    return null;
  }
}

/**
 * The source a ticket's labels record, read as the server reads them for the Tasks list;
 * null when they record none, as for a task filed before sources were kept.
 */
export function sourceFromLabels(labels: readonly TicketLabel[]): GlobalTaskSource | null {
  const value = (key: string) =>
    labels.find((label) => label.key === key && !label.removed)?.value || null;
  const kind = value(TASK_SOURCE_LABEL);
  if (!kind) return null;
  let meta: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(value(TASK_SOURCE_META_LABEL) ?? "{}");
    if (parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)) {
      meta = parsed as Record<string, unknown>;
    }
  } catch {
    // An unreadable meta label leaves only the kind.
  }
  const text = (key: string) => {
    const field = meta[key];
    return typeof field === "string" && field ? field : null;
  };
  const when = meta.when;
  const automationId = text("automation_id");
  return {
    kind,
    name: text("name") ?? sourceKindName(kind),
    where: text("where"),
    who: text("who"),
    when: typeof when === "number" && Number.isInteger(when) ? when : null,
    url: value(TASK_SOURCE_URL_LABEL),
    quote: value(TASK_SOURCE_QUOTE_LABEL),
    automation: automationId ? { id: automationId, name: text("automation_name") } : null,
  };
}

function SourceQuote({ quote, testId }: { quote: string; testId: string }) {
  return (
    <p
      className="m-0 line-clamp-4 border-l-2 border-border pl-2 text-sm wrap-anywhere whitespace-normal text-muted-foreground"
      data-testid={testId}
    >
      {quote}
    </p>
  );
}

function SourceOpen({ source, testId }: { source: GlobalTaskSource; testId: string }) {
  const chatPath = inAppChatPath(source);
  if (chatPath != null) {
    return (
      <div className="flex min-w-0 items-center gap-2">
        <Button asChild variant="outline" size="sm" className="shrink-0">
          <a href={chatPath} data-testid={testId}>
            {sourceOpenLabel(source.kind, chatPath)}
          </a>
        </Button>
      </div>
    );
  }
  const url = webUrl(source);
  if (url == null) return null;
  return (
    <div className="flex min-w-0 items-center gap-2">
      <Button asChild variant="outline" size="sm" className="shrink-0">
        <a href={url.href} target="_blank" rel="noopener noreferrer" data-testid={testId}>
          {sourceOpenLabel(source.kind, url.href)}
        </a>
      </Button>
      {/* Any agent can set this link, so say where it goes. */}
      <span
        className="min-w-0 truncate text-xs text-muted-foreground"
        data-testid={`${testId}-host`}
      >
        {url.host}
      </span>
    </div>
  );
}

/** What the row's source mark shows on hover: where, who and when, the quote, and a link. */
export function TaskSourceCardBody({
  source,
  viewerId,
  testId,
}: {
  source: GlobalTaskSource;
  viewerId: string | null;
  testId: string;
}) {
  const line = [
    sourceWho(source, viewerId),
    sourceWhen(source),
    source.automation?.name && `filed by ${source.automation.name}`,
  ]
    .filter((part): part is string => Boolean(part))
    .join(" · ");
  return (
    <div className="flex flex-col gap-2" data-testid={testId}>
      <div className="flex min-w-0 items-center gap-1.5 font-medium">
        <TaskSourceKindIcon kind={source.kind} />
        <span className="min-w-0 wrap-anywhere" data-testid={`${testId}-title`}>
          {sourceTitle(source, viewerId)}
        </span>
      </div>
      {line && (
        <p className="m-0 text-sm text-muted-foreground" data-testid={`${testId}-meta`}>
          {line}
        </p>
      )}
      {source.quote && <SourceQuote quote={source.quote} testId={`${testId}-quote`} />}
      <SourceOpen source={source} testId={`${testId}-open`} />
    </div>
  );
}

/**
 * A task row's source cell: the source's mark, with the card on hover. There's no hover on a
 * phone, so a tap goes through to the row and opens the task; the task's Source line says the
 * rest there.
 */
export function TaskSourceMark({
  taskId,
  source,
  viewerId,
}: {
  taskId: string;
  source: GlobalTaskSource;
  viewerId: string | null;
}) {
  if (!isKnownSourceKind(source.kind)) return null;
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  return (
    <HoverCard openDelay={250} closeDelay={100}>
      <HoverCardTrigger asChild>
        <span
          role="img"
          aria-label={sourceLabel(source, viewerId)}
          // Focus opens the card, so a keyboard reaches its link from the list too.
          tabIndex={0}
          // An empty title keeps the row's own hover from showing over the card.
          title=""
          className="flex size-[18px] items-center justify-center rounded-sm focus-visible:outline-2 focus-visible:outline-ring"
          data-testid={`task-row-source-icon-${taskId}`}
        >
          <TaskSourceKindIcon kind={source.kind} />
        </span>
      </HoverCardTrigger>
      <HoverCardContent
        align="end"
        className="w-72 max-w-[calc(100vw-2rem)] cursor-default"
        // The card renders outside the row, but its clicks still reach the row's opener.
        onClick={stop}
        onKeyDown={stop}
      >
        <TaskSourceCardBody
          source={source}
          viewerId={viewerId}
          testId={`task-row-source-card-${taskId}`}
        />
      </HoverCardContent>
    </HoverCard>
  );
}

/** A task detail's Source row: the mark, where, who and when, the quote, and a link. */
export function TaskSourceDetail({
  source,
  viewerId,
}: {
  source: GlobalTaskSource;
  viewerId: string | null;
}) {
  if (!isKnownSourceKind(source.kind)) return null;
  const who = sourceWho(source, viewerId);
  const when = sourceWhen(source);
  return (
    <div
      className="flex w-full min-w-0 items-start gap-2 group-data-[columns=2]/ticket:contents"
      data-testid="task-detail-source"
    >
      <dt className="text-muted-foreground">Source</dt>
      <dd className="flex min-w-0 flex-col gap-1.5">
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <TaskSourceKindIcon kind={source.kind} />
          <span className="min-w-0 wrap-anywhere" data-testid="task-detail-source-where">
            {sourceTitle(source, viewerId)}
          </span>
        </span>
        {who && (
          <span
            className="min-w-0 wrap-anywhere text-sm text-muted-foreground"
            data-testid="task-detail-source-who"
          >
            {who}
          </span>
        )}
        {when && (
          <span className="text-sm text-muted-foreground" data-testid="task-detail-source-when">
            {when}
          </span>
        )}
        {source.quote && <SourceQuote quote={source.quote} testId="task-detail-source-quote" />}
        <SourceOpen source={source} testId="task-detail-source-open" />
      </dd>
    </div>
  );
}
