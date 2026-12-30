import type { ReactNode } from "react";
import { AgentHoverCard } from "@/components/omniAgents/AgentHoverCard";
import { isFeatureEnabled } from "@/lib/capabilities";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { FactoryLeadGreeting, projectNeedsSetup } from "./FactorySetupProject";
import { PixelOmni } from "@/components/pixelAvatars";
import { otto } from "@/components/pixelAvatars/avatars/otto";
import { ComposerAgentIcon } from "@/components/ComposerAgentIcon";
import { useSession } from "@/hooks/useSession";
import { cn } from "@/lib/utils";
import { FactoryAvatar } from "./FactoryAvatar";
import { useFactoryFeature } from "./useFactoryProject";
import { useFactorySessionTeam } from "./useFactorySessionRole";

export function FactorySessionIdentity({
  sessionId,
  children,
  canGreetOwner,
}: {
  sessionId: string;
  canGreetOwner?: boolean;
  children?: ReactNode;
}) {
  const featureOn = useFactoryFeature();
  const info = useServerInfo();
  const { session } = useSession(featureOn ? sessionId : null);
  const team = useFactorySessionTeam({
    sessionId: session?.id,
    projectId: session?.projectId,
    labels: session?.labels,
  });
  if (!team || !session) return children;
  const { role, settings, identities } = team;
  return (
    <>
      <div className={cn("flex justify-center py-4", role.is_lead && "md:hidden")}>
        <span role="img" aria-label={`${role.name} agent`} className="relative inline-flex">
          <FactoryAvatar
            name={role.name}
            colorKey={role.id}
            className="size-20 shadow-sm ring-8 ring-muted/20 [&_[data-slot=avatar-fallback]]:text-2xl"
          />
          <span className="absolute -right-0.5 -bottom-0.5 grid size-7 place-items-center rounded-full border border-border/70 bg-background shadow-xs">
            <ComposerAgentIcon
              agent={{ name: session.agentName ?? "", harness: session.harness ?? null }}
              className="size-4"
            />
          </span>
        </span>
      </div>
      {children &&
      role.is_lead &&
      role.active_session_id === sessionId &&
      session.projectId &&
      session.agentId &&
      canGreetOwner &&
      isFeatureEnabled(info, "factory") &&
      projectNeedsSetup(settings.mandate, identities) ? (
        <FactoryLeadGreeting
          key={`${sessionId}:${settings.beta_available === true}`}
          sessionId={sessionId}
          projectId={session.projectId}
          agentId={session.agentId}
          betaAvailable={settings.beta_available === true}
        >
          {children}
        </FactoryLeadGreeting>
      ) : (
        children
      )}
    </>
  );
}

/**
 * Who the current session talks to, centered on the header edge: its confirmed Lead
 * (Otto), or the agent whose thread it is.
 *
 * An agent's thread uses the round variant: a larger orb fading into the page that
 * sits wholly below the header, so it never lines up with the title or header buttons.
 */
export function FactoryLeadPortrait({
  name,
  agentName,
  harness,
  avatar,
  round = false,
  agent,
}: {
  name: string;
  agentName?: string | null;
  harness?: string | null;
  /** Drawn in place of Otto: 32px, or 48px when round. */
  avatar?: ReactNode;
  round?: boolean;
  /** The agent whose thread this is: its orb opens the agent's card. */
  agent?: OmniAgent;
}) {
  const orb = (
    <span
      role="img"
      aria-label={`${name} agent`}
      className={cn(
        "relative grid place-items-center",
        agent && "pointer-events-auto",
        round
          ? "size-[72px] rounded-full bg-[radial-gradient(circle_closest-side,var(--muted)_62%,transparent)]"
          : "size-12 rounded-xl border border-border/70 bg-background",
      )}
    >
      {avatar ?? (
        <PixelOmni avatar={otto} size={32} scene="default" background={false} decorative />
      )}
      <span
        className={cn(
          "absolute grid place-items-center rounded-full border border-border/70 bg-background shadow-xs",
          round ? "right-0.5 bottom-0.5 size-6" : "-right-1 -bottom-1 size-5",
        )}
      >
        <ComposerAgentIcon
          agent={{ name: agentName ?? "", harness: harness ?? null }}
          className={round ? "size-3.5" : "size-3"}
        />
      </span>
    </span>
  );
  return (
    <div
      data-factory-lead-avatar={round ? "round" : ""}
      className={cn(
        "pointer-events-none absolute inset-x-0 top-full z-10 flex justify-center max-md:hidden",
        round ? "mt-3" : "-translate-y-1/2",
      )}
    >
      {agent ? (
        <AgentHoverCard
          agent={agent}
          testId="agent-orb-card"
          side="bottom"
          align="center"
          tapToOpen
        >
          {orb}
        </AgentHoverCard>
      ) : (
        orb
      )}
    </div>
  );
}
