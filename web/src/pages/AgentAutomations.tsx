// An agent's own automations on its Settings page: only those aimed at it, drawn by the
// Automations page's row, and "New automation" with the agent already picked.

import { lazy, Suspense, useMemo, useRef, useState } from "react";
import { SettingsGroup } from "@/components/SettingsGroup";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import {
  AutomationRow,
  useFiledAutomations,
  useUnavailableProjectTools,
} from "@/projectHome/FactoryProjectAutomations";

const CreateScheduledTaskDialog = lazy(() =>
  import("@/components/scheduled/CreateScheduledTaskDialog").then((module) => ({
    default: module.CreateScheduledTaskDialog,
  })),
);

/** The automations aimed at *agent*, or nothing where the server has no automations here. */
export function AgentAutomations({
  agent,
  canCreate,
}: {
  agent: Pick<OmniAgent, "project_id" | "name">;
  /** Whether the viewer may aim automations at the agent: its owner and Managers. */
  canCreate: boolean;
}) {
  if (useUnavailableProjectTools().has("automations")) return null;
  return <AgentAutomationsList agent={agent} canCreate={canCreate} />;
}

function AgentAutomationsList({
  agent,
  canCreate,
}: {
  agent: Pick<OmniAgent, "project_id" | "name">;
  canCreate: boolean;
}) {
  // An agent's automations are filed under its project; other automations filed there
  // (made from the project's own setup) aren't aimed at the agent.
  const filed = useFiledAutomations(agent.project_id);
  const tasks = useMemo(
    () => filed.tasks.filter((task) => task.omniAgentId === agent.project_id),
    [filed.tasks, agent.project_id],
  );
  const [creating, setCreating] = useState(false);
  const newButton = useRef<HTMLButtonElement>(null);
  return (
    <SettingsGroup title="Automations" testId="agent-settings-automations">
      <div className="flex flex-col items-start gap-3">
        {filed.loading ? (
          <Spinner className="size-5 text-muted-foreground" aria-label="Loading automations" />
        ) : (
          <>
            {filed.failed && (
              <div role="alert" className="flex flex-col items-start gap-2 text-sm">
                <span className="text-muted-foreground">
                  Couldn’t load all of this agent’s automations.
                </span>
                <Button variant="outline" size="sm" onClick={filed.retry}>
                  Try again
                </Button>
              </div>
            )}
            {tasks.length > 0 ? (
              <ul aria-label={`${agent.name} automations`} className="flex w-full flex-col gap-2">
                {tasks.map((task) => (
                  <AutomationRow key={task.id} task={task} />
                ))}
              </ul>
            ) : (
              !filed.failed &&
              !filed.hasMore && (
                <p className="text-ui text-muted-foreground" data-testid="agent-automations-empty">
                  No automations give {agent.name} work yet.
                </p>
              )
            )}
            {filed.hasMore && !filed.failed && (
              <Button
                variant="outline"
                size="sm"
                disabled={filed.loadingMore}
                onClick={filed.loadMore}
              >
                Load more automations
              </Button>
            )}
          </>
        )}
        {canCreate && (
          <Button
            ref={newButton}
            variant="outline"
            size="sm"
            data-testid="agent-settings-new-automation"
            onClick={() => setCreating(true)}
          >
            New automation
          </Button>
        )}
      </div>
      {creating && (
        <Suspense fallback={<Spinner aria-label="Loading automation setup" />}>
          <CreateScheduledTaskDialog
            open
            initialAgentId={agent.project_id}
            onOpenChange={(next) => {
              if (!next) setCreating(false);
            }}
            onCloseAutoFocus={(event) => {
              event.preventDefault();
              newButton.current?.focus();
            }}
          />
        </Suspense>
      )}
    </SettingsGroup>
  );
}
