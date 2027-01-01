import type { ReactNode } from "react";
import { ArrowUpIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import type { AgentStarter } from "./agentStarters";
import "../newSessionHome/newSessionHome.css";
import "./agentLanding.css";

/**
 * The top of an agent's empty thread: its greeting and, for agents that have them, starter
 * cards that send their message as the person's first message. There is no form to fill in.
 */
export function AgentGreeting({
  icon,
  agentName,
  heading,
  intro,
  starters,
  disabled,
  onSend,
  iconIsControl = false,
}: {
  icon: ReactNode;
  agentName: string;
  heading: ReactNode;
  intro: string;
  starters: readonly AgentStarter[];
  disabled: boolean;
  onSend: (starter: AgentStarter) => void;
  /** The icon is a control (the new-agent chat's picker), so it stays in the a11y tree. */
  iconIsControl?: boolean;
}) {
  const featured = starters.filter((starter) => starter.featured);
  const rest = starters.filter((starter) => !starter.featured);
  return (
    <section
      className="agent-landing new-session-home"
      aria-labelledby="agent-landing-heading"
      data-testid="agent-landing"
    >
      <div className="agent-landing-icon" aria-hidden={iconIsControl ? undefined : true}>
        {icon}
      </div>
      <h1 id="agent-landing-heading" className="agent-landing-heading">
        {heading}
      </h1>
      <p className="agent-landing-intro text-ui">{intro}</p>
      {starters.length > 0 ? (
        <div className="agent-landing-starters" aria-label={`Ask ${agentName} to…`} role="group">
          {featured.map((starter) => (
            <StarterCard
              key={starter.title}
              starter={starter}
              disabled={disabled}
              onSend={onSend}
              className="agent-starter-featured"
            />
          ))}
          {rest.length > 0 ? (
            <div className="agent-landing-starter-row">
              {rest.map((starter) => (
                <StarterCard
                  key={starter.title}
                  starter={starter}
                  disabled={disabled}
                  onSend={onSend}
                />
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function StarterCard({
  starter,
  disabled,
  onSend,
  className,
}: {
  starter: AgentStarter;
  disabled: boolean;
  onSend: (starter: AgentStarter) => void;
  className?: string;
}) {
  const Icon = starter.icon;
  return (
    <button
      type="button"
      // Phone cards meet the 44px touch floor; the desktop card keeps its own size.
      className={cn(
        "home-idea-card agent-starter mobile-touch-target min-h-[44px] md:min-h-0",
        className,
      )}
      disabled={disabled}
      onClick={() => onSend(starter)}
      data-testid="agent-starter"
    >
      <span className="home-idea-card-copy">
        <Icon className="agent-starter-icon size-5" aria-hidden="true" />
        <span className="home-idea-card-title text-ui font-medium">{starter.title}</span>
        <span className="home-idea-card-description text-sm">{starter.description}</span>
        <span className="agent-starter-cta text-sm" aria-hidden="true">
          <ArrowUpIcon className="size-3.5" />
          Send
        </span>
      </span>
    </button>
  );
}

/**
 * An agent's empty thread when there's no host to run it on: the connect-a-host steps, waiting
 * until one comes online. It names what is missing and what happens next, and nothing else.
 */
export function AgentNeedsHost({
  icon,
  agentName,
  instructions,
}: {
  icon: ReactNode;
  agentName: string;
  instructions: ReactNode;
}) {
  return (
    <section
      className="agent-landing new-session-home"
      aria-labelledby="agent-landing-heading"
      data-testid="agent-landing-no-host"
    >
      <div className="agent-landing-icon" aria-hidden="true">
        {icon}
      </div>
      <h1 id="agent-landing-heading" className="agent-landing-heading">
        {agentName} needs a computer to work on
      </h1>
      <p className="agent-landing-intro text-ui">
        Run this on the machine you want {agentName} to use. {agentName} picks it up as soon as it's
        online.
      </p>
      <div className="agent-landing-connect">{instructions}</div>
      <p className="agent-landing-waiting text-sm" role="status">
        <span className="agent-landing-waiting-dot" aria-hidden="true" />
        Waiting for a host…
      </p>
    </section>
  );
}
