// An agent's hover card: its name and purpose, then its thread's harness, model, mode,
// host and status. Radix mounts the body on open, so the thread and session load only then.

import { useMemo, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CircleDotIcon,
  CpuIcon,
  GaugeIcon,
  LaptopIcon,
  ShieldCheckIcon,
  UserRoundIcon,
  UsersIcon,
} from "lucide-react";
import { ComposerAgentIcon } from "@/components/ComposerAgentIcon";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { agentPeople } from "@/components/omniAgents/AgentEntry";
import {
  SESSION_CARD_LINE_CLASS,
  SESSION_CARD_SURFACE_CLASS,
  SESSION_CARD_TITLE_CLASS,
  SessionCardDetail,
  SessionCardDetailsBlock,
} from "@/components/sessionCard/SessionCard";
import { RunningDot } from "@/components/RunningDot";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { useHosts } from "@/hooks/useHosts";
import { useOmniAgentsWorking } from "@/hooks/useOmniAgentsWorking";
import { useViewerId } from "@/hooks/useViewerId";
import { useBrainHarnessLabels } from "@/lib/agentLabels";
import {
  claudePermissionModeFromSession,
  claudePermissionModeLabel,
} from "@/lib/claudePermissionMode";
import { codexApprovalModeFromSession, codexApprovalModeLabel } from "@/lib/codexApprovalMode";
import { formatStatusEffortLabel, formatStatusModelLabel } from "@/lib/composerModelLabel";
import { OMNI_AGENTS_QUERY_KEY, getOmniAgentThread, type OmniAgent } from "@/lib/omniAgentsApi";
import {
  nativeCodingAgentForHarness,
  nativeCodingAgentForWrapper,
  WRAPPER_LABEL_KEY,
} from "@/lib/nativeCodingAgents";
import { sessionLocationLabel } from "@/lib/sessionLocation";
import { getSessionSlim } from "@/lib/sessionsApi";
import type { Session } from "@/lib/types";

// A Claude model id no catalog names reads as its family and version, "Claude Opus 5.5".
const CLAUDE_MODEL_VERSION_ID =
  /^(?:\S*?[-./])?claude-(fable|opus|sonnet|haiku)-(\d)(?:-(\d{1,2}))?(?:[-@]\d{8})?(?:-v\d+(?::\d+)?)?$/i;

function claudeModelNameFromId(value: string): string | null {
  const match = CLAUDE_MODEL_VERSION_ID.exec(value.trim());
  if (!match) return null;
  const family = match[1].charAt(0).toUpperCase() + match[1].slice(1).toLowerCase();
  const version = match[3] === undefined ? match[2] : `${match[2]}.${match[3]}`;
  return `Claude ${family} ${version}`;
}

interface AgentHoverCardProps {
  agent: OmniAgent;
  testId?: string;
  side?: "right" | "bottom";
  align?: "start" | "center";
  /** Opens on a tap, for a trigger a touch screen shows but no hover reaches. */
  tapToOpen?: boolean;
  children: ReactNode;
}

/** An agent's card on its trigger: the nav row's hover, or a tap where there is no hover. */
export function AgentHoverCard({
  agent,
  testId = "agent-card",
  side = "right",
  align = "start",
  tapToOpen = false,
  children,
}: AgentHoverCardProps) {
  const [open, setOpen] = useState(false);
  // A touch's focus would open the card before its tap lands, so a touch opens only on the tap.
  const touch = useRef(false);
  const openAtPress = useRef(false);
  return (
    <HoverCard
      open={open}
      onOpenChange={(next) => {
        if (tapToOpen && next && touch.current) return;
        setOpen(next);
      }}
      openDelay={400}
      closeDelay={100}
    >
      <HoverCardTrigger
        asChild
        // A mouse after a tap on a hybrid screen must open the card on hover again.
        onPointerEnter={
          tapToOpen
            ? (event) => {
                touch.current = event.pointerType !== "mouse";
              }
            : undefined
        }
        onPointerDown={
          tapToOpen
            ? (event) => {
                touch.current = event.pointerType !== "mouse";
                openAtPress.current = open;
              }
            : undefined
        }
        onClick={
          tapToOpen
            ? () => {
                if (touch.current) setOpen(!openAtPress.current);
              }
            : undefined
        }
      >
        {children}
      </HoverCardTrigger>
      <HoverCardContent
        side={side}
        align={align}
        sideOffset={8}
        data-testid={testId}
        className={SESSION_CARD_SURFACE_CLASS}
      >
        <AgentCardBody agent={agent} />
      </HoverCardContent>
    </HoverCard>
  );
}

function AgentCardBody({ agent }: { agent: OmniAgent }) {
  const viewerId = useViewerId();
  const { data: thread } = useQuery({
    // A peek: hovering must not turn the agent on or mark it opened, as opening its chat does.
    queryKey: [...OMNI_AGENTS_QUERY_KEY, "thread-peek", agent.id],
    queryFn: () => getOmniAgentThread(agent.id, { peek: true }),
    staleTime: 30_000,
  });
  const session = useThreadSnapshot(thread?.conversation_id ?? null);
  const { agentWorking } = useOmniAgentsWorking();
  const working = agentWorking(agent.id);
  // Omni is everyone's own, so its owner says nothing.
  const people = agent.builtin === "omni" ? null : agentPeople(agent, viewerId);
  const purpose = agent.description.trim();
  // A session's "waiting" is background work after a turn, not the user; an open
  // question is what waits on them.
  const waitingOnYou = (session?.pendingElicitations?.length ?? 0) > 0;
  const status = waitingOnYou ? "Waiting on you" : working ? "Working" : "Idle";
  return (
    <>
      <p className={SESSION_CARD_TITLE_CLASS} data-testid="agent-card-title">
        <span className="flex min-w-0 items-center gap-1.5">
          <AgentAvatar
            icon={agent.icon}
            builtin={agent.builtin}
            size={16}
            className="size-4 shrink-0"
          />
          <span className="truncate">{agent.name}</span>
        </span>
      </p>
      {purpose && (
        <p className={SESSION_CARD_LINE_CLASS} data-testid="agent-card-purpose">
          <span className="truncate">{purpose}</span>
        </p>
      )}
      <SessionCardDetailsBlock>
        {session && <ThreadDetailRows session={session} />}
        <SessionCardDetail label="Status" icon={CircleDotIcon} testId="agent-card-status">
          <span className="flex items-center gap-1.5">
            {working && <RunningDot />}
            {status}
          </span>
        </SessionCardDetail>
        {people?.owner && agent.owner !== viewerId && (
          <SessionCardDetail label="Owner" icon={UserRoundIcon} testId="agent-card-owner">
            {people.owner}
          </SessionCardDetail>
        )}
        {people?.managers && (
          <SessionCardDetail label="Managers" icon={UsersIcon} testId="agent-card-managers">
            {people.managers}
          </SessionCardDetail>
        )}
      </SessionCardDetailsBlock>
    </>
  );
}

/**
 * The thread's snapshot without the shared session query's state refresh: a hover must not
 * make the server drop the session's cached model options. Starts from the cached snapshot.
 */
function useThreadSnapshot(conversationId: string | null): Session | null {
  const queryClient = useQueryClient();
  const { data } = useQuery({
    queryKey: ["agent-card-session", conversationId],
    queryFn: () => getSessionSlim(conversationId as string),
    enabled: conversationId !== null,
    placeholderData: () =>
      queryClient.getQueryData<Session>(["session", conversationId]) ?? undefined,
    staleTime: 30_000,
  });
  return data ?? null;
}

/** The rows only a thread's snapshot can fill: its harness, model, effort, mode and host. */
function ThreadDetailRows({ session }: { session: Session }) {
  const harnessLabels = useBrainHarnessLabels();
  const { data: hosts = [] } = useHosts();
  const hostsById = useMemo(
    () => new Map(hosts.map((host) => [host.host_id, host] as const)),
    [hosts],
  );
  const wrapper = session.labels?.[WRAPPER_LABEL_KEY] ?? null;
  const nativeAgent =
    nativeCodingAgentForWrapper(wrapper) ?? nativeCodingAgentForHarness(session.harness);
  // The harness label as the composer names it: the native agent, else the harness's picker label.
  const harness =
    nativeAgent?.displayName ??
    (session.harness ? (harnessLabels[session.harness] ?? session.harness) : null);
  // The icon the composer's model picker draws for this harness, from the same identity.
  const harnessIcon = (
    <ComposerAgentIcon
      agent={{
        name: nativeAgent?.agentName ?? session.agentName ?? session.subAgentName ?? "",
        harness: nativeAgent?.harness ?? session.harness ?? null,
      }}
    />
  );
  const modelId = session.modelOverride ?? session.llmModel ?? null;
  const model = formatStatusModelLabel(modelId, session.codexModelOptions ?? []);
  // With no catalog loaded the label is the raw id; a Claude id still reads as its name.
  const modelName = model === modelId && model ? (claudeModelNameFromId(model) ?? model) : model;
  // A harness with no effort, or a session with no effort value, has no Effort row.
  const effort = formatStatusEffortLabel(session.reasoningEffort ?? null);
  const mode =
    claudePermissionModeLabel(claudePermissionModeFromSession(session)) ||
    codexApprovalModeLabel(codexApprovalModeFromSession(session));
  return (
    <>
      {harness && (
        <SessionCardDetail label="Harness" icon={harnessIcon} testId="agent-card-harness">
          {harness}
        </SessionCardDetail>
      )}
      {modelName && (
        <SessionCardDetail label="Model" icon={CpuIcon} testId="agent-card-model">
          {modelName}
        </SessionCardDetail>
      )}
      {effort && (
        <SessionCardDetail label="Effort" icon={GaugeIcon} testId="agent-card-effort">
          {effort}
        </SessionCardDetail>
      )}
      {mode && (
        <SessionCardDetail label="Mode" icon={ShieldCheckIcon} testId="agent-card-mode">
          {mode}
        </SessionCardDetail>
      )}
      <SessionCardDetail label="Host" icon={LaptopIcon} testId="agent-card-host">
        {sessionLocationLabel({ host_id: session.hostId ?? null }, hostsById)}
      </SessionCardDetail>
    </>
  );
}
