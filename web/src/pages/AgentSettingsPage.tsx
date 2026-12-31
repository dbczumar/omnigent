// An agent's Settings page: a second view of what its chat also edits (name,
// description, access, instructions), so both read and write the same data.
import { useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftIcon, ChevronRightIcon, LaptopIcon, MonitorCloudIcon } from "lucide-react";
import { PageScroll } from "@/components/PageScroll";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { AgentIconPalette } from "@/components/omniAgents/AgentIconPalette";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { HostStatusDot } from "@/components/composer/ComposerControls";
import { resolveHostBadge } from "@/components/HostBadge";
import { useAgentLaunchDefaults } from "@/hooks/useAgentLaunchDefaults";
import { useAgentModelChoices } from "@/hooks/useAgentModelChoices";
import { useSessionHostOnline } from "@/hooks/RunnerHealthProvider";
import { useSession } from "@/hooks/useSession";
import { useAvailableAgents } from "@/hooks/useAvailableAgents";
import { useProjectConfig } from "@/hooks/useConversations";
import { useHosts, type Host } from "@/hooks/useHosts";
import { useViewerId } from "@/hooks/useViewerId";
import { AgentAutomations } from "@/pages/AgentAutomations";
import { AgentSavedApprovals } from "@/pages/AgentSavedApprovals";
import { AgentTransfer, showsAgentTransfer } from "@/pages/AgentTransfer";
import { SettingsGroup } from "@/components/SettingsGroup";
import { FilePathAwareMessageResponse } from "@/components/blocks/ChatMarkdown";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { isImeCompositionKeyEvent } from "@/lib/ime";
import { formatStatusModelLabel, normalizeEffortLabel } from "@/lib/composerModelLabel";
import { factoryKeys, updateMandate } from "@/lib/factoryApi";
import { SANDBOX_HOST_CHOICE } from "@/lib/hostPreferences";
import {
  nativeCodingAgentForAvailableAgent,
  nativeCodingAgentForHarness,
  nativeCodingAgentForWrapper,
  WRAPPER_LABEL_KEY,
} from "@/lib/nativeCodingAgents";
import { Link, useNavigate, useParams, useSearchParams } from "@/lib/routing";
import { MANDATE_PREVIEW_CLASS } from "@/projectHome/mandateText";
import {
  agentDestination,
  OMNI_AGENTS_QUERY_KEY,
  addOmniAgentToSlack,
  canEditOmniAgent,
  deleteOmniAgentSkill,
  getOmniAgent,
  getOmniAgentSkill,
  getOmniAgentSources,
  getOmniAgentSlackApp,
  getOmniAgentSpend,
  getOmniAgentThread,
  getWorkerHarness,
  limitStatus,
  listOmniAgentSkills,
  omniAgentSkillsQueryKey,
  omniAgentSlackAppQueryKey,
  omniAgentSourcesQueryKey,
  omniAgentSpendQueryKey,
  parseUsdInput,
  removeOmniAgentFromSlack,
  resetOmni,
  setWorkerHarness,
  spendSummary,
  updateOmniAgent,
  workerHarnessQueryKey,
  updateOmniAgentSkill,
  type OmniAgent,
  type OmniAgentSkill,
  type OmniAgentSkillDetail,
  type OmniAgentSlackApp,
  type WorkerHarnessOption,
} from "@/lib/omniAgentsApi";
import { ALL_EFFORTS } from "@/projectHome/FactorySessionDefaults";
import { FactoryMandateDialog } from "@/projectHome/FactoryMandateDialog";
import { AgentShareForm } from "@/projectHome/FactoryShareDialog";
import { personName } from "@/projectHome/factoryTicketLabels";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { readFactorySettings } from "@/projectHome/useFactoryProject";
import { AgentIcon } from "@/shell/agentLanding/AgentIcon";
import { DeleteAgentDialog } from "@/shell/DeleteAgentDialog";
import { useArchiveAgent } from "@/shell/useArchiveAgent";
import { retryTransientErrors } from "@/lib/queryRetry";
import { NotFoundState, START_NEW_CHAT } from "./NotFoundPage";
import { clearProjectLaunchDefaults } from "@/lib/projectLaunchPreferences";

function errorStatus(error: unknown): number | null {
  const status = (error as { status?: unknown } | null)?.status;
  return typeof status === "number" ? status : null;
}

/**
 * Local edit state for one server field. A change made elsewhere (the chat, another
 * tab) replaces the field only while nobody has edited it here.
 */
function useServerField(value: string): [string, (next: string) => void] {
  const [local, setLocal] = useState(value);
  const seen = useRef(value);
  if (seen.current !== value) {
    if (local === seen.current) setLocal(value);
    seen.current = value;
  }
  return [local, setLocal];
}

export function omniAgentQueryKey(agentId: string) {
  return [...OMNI_AGENTS_QUERY_KEY, agentId] as const;
}

export function AgentSettingsPage() {
  const { agentId = "" } = useParams<{ agentId: string }>();
  const agent = useQuery({
    queryKey: omniAgentQueryKey(agentId),
    queryFn: ({ signal }) => getOmniAgent(agentId, signal),
    enabled: agentId !== "",
    // A missing or refused agent stays so; only a transient failure is tried again.
    retry: retryTransientErrors,
  });
  if (agent.isError && errorStatus(agent.error) === 404) {
    return (
      <NotFoundState
        title="Agent not found"
        message="There's no agent at this link."
        action={START_NEW_CHAT}
      />
    );
  }
  return (
    <PageScroll maxWidthClassName="max-w-3xl" contentClassName="px-4 md:px-8" extraBottom="2.5rem">
      <div data-testid="agent-settings">
        {agent.data ? (
          <AgentSettings agent={agent.data} />
        ) : agent.isError ? (
          errorStatus(agent.error) === 403 ? (
            <p className="text-ui text-muted-foreground">This agent isn't available to you.</p>
          ) : (
            <div className="flex items-center gap-3">
              <p className="text-ui text-muted-foreground">Couldn't load this agent.</p>
              <Button size="sm" variant="outline" onClick={() => void agent.refetch()}>
                Retry
              </Button>
            </div>
          )
        ) : (
          <p className="text-ui text-muted-foreground">Loading…</p>
        )}
      </div>
    </PageScroll>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1 py-2 md:flex-row md:items-baseline md:gap-6">
      <div className="w-32 shrink-0 text-ui text-muted-foreground">{label}</div>
      <div className="min-w-0 flex-1 text-ui">{children}</div>
    </div>
  );
}

/** A person on the agent as people read them: "You" for the viewer, else their name. */
/** The agent's avatar in its settings: the same palette as the nav's "Change icon". */
function AgentSettingsIcon({
  icon,
  disabled,
  onPick,
}: {
  icon: string;
  disabled: boolean;
  onPick: (icon: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <div className="flex flex-col gap-1 text-ui">
      <span className="text-muted-foreground" id="agent-settings-icon-label">
        Icon
      </span>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            aria-labelledby="agent-settings-icon-label"
            data-testid="agent-settings-icon"
            disabled={disabled}
            className="flex size-[38px] cursor-pointer items-center justify-center rounded-lg border border-input bg-muted outline-none transition-colors focus-visible:ring-1 focus-visible:ring-ring disabled:cursor-default disabled:opacity-50"
          >
            <AgentAvatar icon={icon} size={24} className="size-6" />
          </button>
        </PopoverTrigger>
        <PopoverContent align="start" collisionPadding={8} className="w-auto p-1">
          <AgentIconPalette
            value={icon}
            testId="agent-settings-icon-palette"
            onPick={(next) => {
              setOpen(false);
              onPick(next);
            }}
          />
        </PopoverContent>
      </Popover>
    </div>
  );
}

function AgentPerson({ userId, isViewer }: { userId: string | null; isViewer: boolean }) {
  if (userId === null || isViewer) return <>You</>;
  return <span title={userId}>{personName(userId)}</span>;
}

function AgentSettings({ agent }: { agent: OmniAgent }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const canEdit = canEditOmniAgent(agent);
  const isOwner = agent.access === undefined || agent.access === "owner";
  const isOmni = agent.builtin === "omni";
  const viewerId = useViewerId();
  // The owner's own page knows who they are before the viewer's id resolves.
  const isViewer = (userId: string | null) =>
    userId !== null && (userId === viewerId || (isOwner && userId === agent.owner));
  const runsAs = agent.identity ?? agent.owner;
  const transferShown = !isOmni && showsAgentTransfer(agent, isOwner, viewerId);
  const isTransferRecipient = viewerId !== null && agent.transfer?.to === viewerId;
  // Acting on a transfer belongs in Manage; for anyone else it's only history, kept in People.
  const transferInManage = transferShown && (canEdit || isOwner || isTransferRecipient);
  const [name, setName] = useServerField(agent.name);
  const [description, setDescription] = useServerField(agent.description);
  const [instructions, setInstructions] = useServerField(agent.instructions);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<"mandate" | "share" | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const { archive } = useArchiveAgent();

  // Once the agent's board is on, its instructions are the board's mandate, which the
  // agent's own sessions also write; edit it through the mandate editor and its history.
  const factory = useQuery({
    queryKey: factoryKeys.settings(agent.project_id),
    queryFn: () => readFactorySettings(agent.project_id),
    retry: retryTransientErrors,
    staleTime: 0,
  });
  const boardOn = factory.data?.enabled === true;
  // Until the board is known to be off, a plain instructions save could miss the mandate.
  const instructionsMode: "loading" | "unavailable" | "mandate" | "instructions" = factory.isPending
    ? "loading"
    : factory.isError && errorStatus(factory.error) !== 404
      ? "unavailable"
      : boardOn
        ? "mandate"
        : "instructions";
  const mandate = factory.data?.mandate ?? "";

  const refresh = async (updated: OmniAgent) => {
    queryClient.setQueryData(omniAgentQueryKey(agent.id), updated);
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
      // The chat header and composer read the agent's name from the projects list.
      queryClient.invalidateQueries({ queryKey: ["projects"] }),
    ]);
  };

  const save = async (patch: Parameters<typeof updateOmniAgent>[1]) => {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateOmniAgent(agent.id, patch);
      const launchChanged = "model" in patch || "effort" in patch;
      // Dropped before the page shows the new pair, so "Default · …" never names the old one.
      const launchDefaultsRefetched = launchChanged
        ? queryClient.resetQueries({ queryKey: ["agent-launch-defaults"] })
        : null;
      await refresh(updated);
      if ("monthly_limit_micros" in patch) {
        await queryClient.invalidateQueries({ queryKey: omniAgentSpendQueryKey(agent.id) });
      }
      if (launchChanged) {
        // The saved pair replaces the last start, as a project settings save does, and
        // the composer's cached defaults re-read it.
        clearProjectLaunchDefaults(agent.project_id);
        await Promise.all([
          launchDefaultsRefetched,
          queryClient.invalidateQueries({ queryKey: ["project-config", agent.project_id] }),
        ]);
      }
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const reset = async () => {
    setSaving(true);
    setError(null);
    try {
      const restored = await resetOmni();
      // Omni follows its board's mandate once the board is on, so restore that too,
      // through the mandate's own write path and history.
      if (boardOn) await updateMandate(agent.project_id, restored.instructions);
      await Promise.all([
        refresh(restored),
        queryClient.invalidateQueries({ queryKey: factoryKeys.settings(agent.project_id) }),
        // Reset archives the thread, so the sidebar's session list changes.
        queryClient.invalidateQueries({ queryKey: ["conversations"] }),
      ]);
      setConfirmReset(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const backToChat = async () => {
    let conversationId: string | null = null;
    try {
      conversationId = (await getOmniAgentThread(agent.id)).conversation_id;
    } catch {
      // No thread yet; a new chat in the agent's project starts one.
    }
    navigate(agentDestination(agent, conversationId));
  };

  const nameChanged = !isOmni && name.trim() !== agent.name;
  const descriptionChanged = description.trim() !== agent.description.trim();
  const detailsChanged = nameChanged || descriptionChanged;
  const instructionsChanged = instructions.trim() !== agent.instructions.trim();

  return (
    <div className="agent-settings-touch flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        {/* On a phone the back link shares the title's row, so the title starts near the top. */}
        <div className="flex flex-col gap-2 max-md:flex-row max-md:items-center max-md:gap-1">
          <Button
            variant="ghost"
            size="sm"
            className="-ml-2 w-fit gap-1 text-muted-foreground"
            onClick={() => void backToChat()}
          >
            <ArrowLeftIcon className="size-4" />
            <span className="max-md:sr-only">Back to chat</span>
          </Button>
          <div className="flex min-w-0 items-center gap-2">
            <AgentIcon agent={agent} />
            <h1
              className="min-w-0 break-words text-2xl font-medium"
              data-testid="agent-settings-title"
            >
              {agent.name}
            </h1>
          </div>
        </div>
        {!canEdit && (
          <p className="text-sm text-muted-foreground" data-testid="agent-settings-read-only">
            Only the agent's owner and Managers can change its settings.
          </p>
        )}
      </div>

      <SettingsGroup title="General" testId="agent-settings-general">
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            // Send only what changed: Omni can't be renamed, even to its own name.
            void save({
              ...(nameChanged ? { name: name.trim() } : {}),
              ...(descriptionChanged ? { description: description.trim() } : {}),
            });
          }}
        >
          {!isOmni && (
            <AgentSettingsIcon
              icon={agent.icon}
              disabled={!canEdit || saving}
              onPick={(icon) => {
                if (icon !== agent.icon) void save({ icon });
              }}
            />
          )}
          <label className="flex flex-col gap-1 text-ui">
            <span className="text-muted-foreground">Name</span>
            <Input
              aria-label="Name"
              value={name}
              maxLength={120}
              disabled={!canEdit || isOmni}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-ui">
            <span className="text-muted-foreground">Description</span>
            <Textarea
              aria-label="Description"
              value={description}
              maxLength={500}
              disabled={!canEdit}
              // One line, as the agent's own describe tool requires: it wraps to read in full,
              // and Enter saves as it did in a single-line field.
              onChange={(event) => setDescription(event.target.value.replace(/\s*\n\s*/g, " "))}
              onKeyDown={(event) => {
                if (event.key !== "Enter" || isImeCompositionKeyEvent(event)) return;
                event.preventDefault();
                if (!event.repeat) event.currentTarget.form?.requestSubmit();
              }}
            />
          </label>
          {canEdit && (
            <Button
              type="submit"
              size="sm"
              className="w-fit"
              disabled={saving || !detailsChanged || name.trim() === ""}
            >
              Save
            </Button>
          )}
        </form>
      </SettingsGroup>

      <SettingsGroup title="People" testId="agent-settings-people">
        <Row label="Owner">
          <AgentPerson userId={agent.owner} isViewer={isViewer(agent.owner)} />
        </Row>
        {transferShown && !transferInManage && (
          <Row label="Transfer">
            <AgentTransfer
              agent={agent}
              isOwner={isOwner}
              viewerId={viewerId}
              onChanged={refresh}
            />
          </Row>
        )}
        {runsAs !== agent.owner && (
          <Row label="Runs as">
            <AgentPerson userId={runsAs} isViewer={isViewer(runsAs)} />
            <span className="block text-sm text-muted-foreground">
              Whose credentials its work uses. Only the owner sets this.
            </span>
          </Row>
        )}
        <Row label="Access">
          {isOmni ? (
            <span className="text-muted-foreground">Omni is yours alone and can't be shared.</span>
          ) : (
            <div className="flex flex-col items-start gap-2">
              <span className="text-muted-foreground">
                Managers change its settings; Editors chat with it.
              </span>
              {boardOn && canEdit && (
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="agent-settings-share"
                  onClick={() => setDialog("share")}
                >
                  Share…
                </Button>
              )}
            </div>
          )}
        </Row>
      </SettingsGroup>

      <SettingsGroup title="Instructions" testId="agent-settings-instructions">
        {instructionsMode === "loading" ? (
          <p className="text-ui text-muted-foreground">Loading…</p>
        ) : instructionsMode === "unavailable" ? (
          <p className="text-ui text-muted-foreground" data-testid="agent-settings-mandate-error">
            Couldn't load the agent's instructions. Try again later.
          </p>
        ) : instructionsMode === "mandate" ? (
          <div className="flex flex-col items-start gap-3">
            <div
              className="max-h-64 w-full overflow-auto break-words text-ui"
              data-testid="agent-settings-mandate"
            >
              {mandate.trim() ? (
                <FilePathAwareMessageResponse
                  mode="static"
                  breaks
                  literalHtml
                  className={MANDATE_PREVIEW_CLASS}
                >
                  {mandate}
                </FilePathAwareMessageResponse>
              ) : (
                <span className="text-muted-foreground">No instructions yet.</span>
              )}
            </div>
            {canEdit && (
              <Button size="sm" variant="outline" onClick={() => setDialog("mandate")}>
                Edit instructions
              </Button>
            )}
          </div>
        ) : (
          <form
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault();
              void save({ instructions: instructions.trim() });
            }}
          >
            <Textarea
              aria-label="Instructions"
              value={instructions}
              rows={6}
              disabled={!canEdit}
              onChange={(event) => setInstructions(event.target.value)}
            />
            {canEdit && (
              <Button
                type="submit"
                size="sm"
                className="w-fit"
                disabled={saving || !instructionsChanged}
              >
                Save instructions
              </Button>
            )}
          </form>
        )}
        <p className="mt-3 text-sm text-muted-foreground">
          You can also change these in the chat; both edit the same instructions.
        </p>
      </SettingsGroup>

      <ModelSettings agent={agent} canEdit={canEdit} saving={saving} onSave={save} />

      <AgentAutomations agent={agent} canCreate={canEdit} />

      <SkillsSettings agent={agent} canEdit={canEdit} />

      <AgentSavedApprovals agent={agent} />

      {isOmni && isOwner && <SourcesSettings agentId={agent.id} />}

      <BudgetSettings
        agent={agent}
        canEdit={canEdit}
        saving={saving}
        onSave={(limit) => save({ monthly_limit_micros: limit })}
      />

      <SlackSettings agentId={agent.id} />

      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}

      {(canEdit || transferInManage) && (
        <SettingsGroup title="Manage" testId="agent-settings-manage">
          <div className="flex flex-col items-start gap-3">
            {transferInManage && (
              <AgentTransfer
                agent={agent}
                isOwner={isOwner}
                viewerId={viewerId}
                onChanged={refresh}
              />
            )}
            {canEdit && (
              <Link
                to={projectHomePath(agent.name, agent.project_id)}
                className="inline-flex w-fit items-center gap-0.5 text-ui font-medium text-primary underline underline-offset-2 hover:text-primary/80"
                data-testid="agent-settings-internals"
              >
                Open internals
                <ChevronRightIcon aria-hidden className="size-4" />
              </Link>
            )}
            {canEdit &&
              isOmni &&
              (confirmReset ? (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-ui">
                    Archive your thread with Omni and restore its default instructions?
                  </span>
                  <Button
                    size="sm"
                    variant="destructive"
                    disabled={saving}
                    onClick={() => void reset()}
                  >
                    Reset Omni
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => setConfirmReset(false)}>
                    Cancel
                  </Button>
                </div>
              ) : (
                <Button
                  size="sm"
                  variant="outline"
                  data-testid="agent-settings-reset"
                  onClick={() => setConfirmReset(true)}
                >
                  Reset…
                </Button>
              ))}
            {canEdit && !isOmni && (
              <Button
                size="sm"
                className="max-md:h-11"
                variant="outline"
                data-testid="agent-settings-archive"
                onClick={() => void archive(agent).then((done) => done && navigate("/"))}
              >
                Archive
              </Button>
            )}
            {isOwner && !isOmni && (
              <Button
                size="sm"
                className="max-md:h-11"
                variant="destructive"
                data-testid="agent-settings-delete"
                onClick={() => setDeleting(true)}
              >
                Delete agent…
              </Button>
            )}
          </div>
        </SettingsGroup>
      )}
      {deleting && (
        <DeleteAgentDialog
          agent={agent}
          open
          onOpenChange={setDeleting}
          onDeleted={() => navigate("/")}
        />
      )}

      {dialog === "mandate" && (
        <FactoryMandateDialog
          projectId={agent.project_id}
          projectName={agent.name}
          owner={isOwner}
          onClose={() => {
            setDialog(null);
            void factory.refetch();
          }}
        />
      )}
      {dialog === "share" && <AgentShareForm agent={agent} onClose={() => setDialog(null)} />}
    </div>
  );
}

function BudgetSettings({
  agent,
  canEdit,
  saving,
  onSave,
}: {
  agent: OmniAgent;
  canEdit: boolean;
  saving: boolean;
  onSave: (limitMicros: number | null) => Promise<boolean>;
}) {
  const limit = agent.monthly_limit_micros ?? null;
  const spend = useQuery({
    queryKey: omniAgentSpendQueryKey(agent.id),
    queryFn: ({ signal }) => getOmniAgentSpend(agent.id, signal),
    enabled: canEdit,
  });
  const [draft, setDraft] = useServerField(limit == null ? "" : String(limit / 1_000_000));
  const parsed = parseUsdInput(draft);
  const invalid = draft.trim() !== "" && parsed === null;
  const status = spend.data?.tracked ? limitStatus(spend.data) : null;

  return (
    <SettingsGroup title="Budget" testId="agent-settings-budget">
      <Row label="Spend">
        {!canEdit ? (
          <span className="text-muted-foreground">Only the owner and Managers see spend.</span>
        ) : spend.data ? (
          <span data-testid="agent-settings-spend">
            {spend.data.tracked ? spendSummary(spend.data) : "Nothing yet"}
            <span className="block text-sm text-muted-foreground">
              {spend.data.tracked
                ? "Approximate: every chat and task session on the agent, at known model prices."
                : "Spend shows after the agent's first chat or task."}
            </span>
          </span>
        ) : spend.isError ? (
          <span className="text-muted-foreground">Couldn't load spend.</span>
        ) : (
          <span className="text-muted-foreground">Loading…</span>
        )}
      </Row>
      <Row label="Monthly limit">
        {!canEdit ? (
          <span className="text-muted-foreground" data-testid="agent-settings-limit">
            Only the owner and Managers see the limit.
          </span>
        ) : (
          <form
            className="flex flex-col items-start gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (parsed !== null) void onSave(parsed);
            }}
          >
            <div className="flex items-center gap-2">
              <Input
                aria-label="Monthly limit in dollars"
                inputMode="decimal"
                placeholder="No limit"
                className="w-36"
                value={draft}
                aria-invalid={invalid}
                onChange={(event) => setDraft(event.target.value)}
              />
              <Button
                type="submit"
                size="sm"
                disabled={saving || parsed === null || parsed === limit}
              >
                Save limit
              </Button>
              {limit != null && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={saving}
                  data-testid="agent-settings-limit-remove"
                  onClick={() => {
                    void onSave(null).then((ok) => ok && setDraft(""));
                  }}
                >
                  Remove limit
                </Button>
              )}
            </div>
            {status === "at" && (
              <p className="text-sm text-destructive" data-testid="agent-settings-at-limit">
                The limit is reached, so new work is paused: no new sessions start and running ones
                stop after their current turn. Chat still answers. Raising or removing the limit
                resumes the paused tasks, most urgent first; otherwise they resume next month.
              </p>
            )}
            {status === "near" && (
              <p className="text-sm text-muted-foreground" data-testid="agent-settings-near-limit">
                Over 80% of the limit is used. Once it's reached, new work pauses until next month
                or until the limit is raised.
              </p>
            )}
            <span className="text-sm text-muted-foreground">
              {invalid
                ? "Enter a dollar amount, like 500."
                : "Optional. In dollars per calendar month (UTC). You can also set it in the chat."}
            </span>
          </form>
        )}
      </Row>
    </SettingsGroup>
  );
}

/** What workers start on until a Manager picks (server: `DEFAULT_WORKER_HARNESS`). */
const DEFAULT_WORKER_HARNESS = "claude-native";

/** A harness's product name, as the rest of the app shows it ("Claude Code"). */
function harnessName(option: WorkerHarnessOption): string {
  return nativeCodingAgentForHarness(option.harness)?.displayName ?? option.name;
}

/**
 * The agent's own Slack app, which gives it an @-handle there. Hidden until it exists, unless the
 * viewer can add it on a server that has a Slack app.
 */
function SlackSettings({ agentId }: { agentId: string }) {
  const queryClient = useQueryClient();
  const queryKey = omniAgentSlackAppQueryKey(agentId);
  const slack = useQuery({
    queryKey,
    queryFn: ({ signal }) => getOmniAgentSlackApp(agentId, signal),
    retry: retryTransientErrors,
  });
  const [searchParams] = useSearchParams();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const app = slack.data;
  // With nothing installed or pending, there's nothing to show unless this person can add one here.
  if (!app || (app.state === "none" && (!app.can_add || !app.available))) return null;

  async function change(request: (agentId: string) => Promise<OmniAgentSlackApp>) {
    setBusy(true);
    setError(null);
    try {
      queryClient.setQueryData(queryKey, await request(agentId));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't change its Slack app.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <SettingsGroup title="Slack" testId="agent-settings-slack">
      <Row label="App">
        <div className="flex flex-col items-start gap-2" data-testid="agent-settings-slack-status">
          {app.state === "installed" ? (
            <span>
              In Slack as @{app.handle}
              {app.team && <span className="text-muted-foreground"> · {app.team}</span>}
            </span>
          ) : app.state === "waiting" ? (
            <>
              <span>Waiting for a Slack admin to approve</span>
              {app.install_url && (
                <span className="text-sm text-muted-foreground">
                  Send a Slack admin the{" "}
                  <a
                    href={app.install_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="underline underline-offset-2 hover:text-foreground"
                  >
                    install link
                  </a>
                  .
                </span>
              )}
              {app.can_add && (
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy}
                  onClick={() => void change(removeOmniAgentFromSlack)}
                >
                  Start over
                </Button>
              )}
            </>
          ) : app.available ? (
            <>
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => void change(addOmniAgentToSlack)}
              >
                {busy ? "Adding…" : "Add to Slack"}
              </Button>
              <span className="text-sm text-muted-foreground">
                Gives it its own app and @-handle. A Slack admin approves it.
              </span>
            </>
          ) : (
            <span className="text-muted-foreground" title={app.unavailable_reason ?? undefined}>
              Not set up on this server.
            </span>
          )}
          {app.state !== "installed" && searchParams.get("slack") === "failed" && (
            <span className="text-sm text-destructive" role="alert">
              The Slack install didn&apos;t finish. Try the install link again.
            </span>
          )}
          {error && (
            <span className="text-sm text-destructive" role="alert">
              {error}
            </span>
          )}
        </div>
      </Row>
    </SettingsGroup>
  );
}

/** Select value for "Default": the server's pick, which is the strongest model at Medium. */
const DEFAULT_CHOICE = "__default__";

/** The agent's chat as its header shows it: the thread's session, peeked so nothing turns on. */
function useAgentChat(agent: OmniAgent): {
  sessionId: string | null;
  hostId: string | null;
  wrapper: string | null;
} {
  const { data: thread } = useQuery({
    // The hover card's key and loader, so both share one request.
    queryKey: [...OMNI_AGENTS_QUERY_KEY, "thread-peek", agent.id],
    queryFn: () => getOmniAgentThread(agent.id, { peek: true }),
    staleTime: 30_000,
  });
  const sessionId = thread?.conversation_id ?? null;
  const { session } = useSession(sessionId);
  return {
    sessionId,
    hostId: session?.hostId ?? null,
    wrapper: session?.labels?.[WRAPPER_LABEL_KEY] ?? null,
  };
}

/**
 * The harness the agent's new chat starts on, which the saved model and effort apply
 * to: the project's saved chat agent, as the composer and the server's thread pick it,
 * else the harness its chat already runs, else Claude Code. The workers' harness is
 * set apart and can differ.
 */
function useAgentChatHarness(agent: OmniAgent, chatWrapper: string | null): string {
  const { data: config } = useProjectConfig(agent.project_id);
  const savedAgentId = config?.agent_id || null;
  const { data: agents } = useAvailableAgents({
    enabled: savedAgentId !== null,
    pinnedAgentIds: savedAgentId ? [savedAgentId] : undefined,
  });
  const saved = savedAgentId ? agents?.find((entry) => entry.id === savedAgentId) : undefined;
  return (
    nativeCodingAgentForAvailableAgent(saved)?.harness ??
    nativeCodingAgentForWrapper(chatWrapper)?.harness ??
    DEFAULT_WORKER_HARNESS
  );
}

/**
 * The host the agent's chat runs on, as the chat header's host badge shows it: the
 * same dot and icon, so online and offline read alike. Without a chat, the board's
 * saved host; "Not set" only for an agent that has never had one.
 */
function AgentHostValue({
  agent,
  chatSessionId,
  chatHostId,
  hosts,
  hostsPending,
}: {
  agent: OmniAgent;
  chatSessionId: string | null;
  chatHostId: string | null;
  hosts: Host[] | undefined;
  hostsPending: boolean;
}) {
  const hostId = chatHostId ?? (agent.host_id === SANDBOX_HOST_CHOICE ? null : agent.host_id);
  const host = hostId ? hosts?.find((h) => h.host_id === hostId) : undefined;
  const liveOnline = useSessionHostOnline(chatHostId ? (chatSessionId ?? undefined) : undefined);
  // As the badge does: the live signal when observed, else the host record's status.
  const online =
    liveOnline === undefined ? (host ? host.status === "online" : undefined) : liveOnline;
  const badge = resolveHostBadge({ hostId, host, online });
  const sandbox =
    agent.host_id === SANDBOX_HOST_CHOICE || (!agent.host_id && agent.host_type === "managed");
  if (!badge) {
    return <span data-testid="agent-settings-host">{sandbox ? "Sandbox" : "Not set"}</span>;
  }
  // Named once the host list is in, so a name never stands in for a moment.
  if (!host && hostsPending) {
    return (
      <span data-testid="agent-settings-host" className="text-muted-foreground">
        Loading…
      </span>
    );
  }
  const Icon = host?.sandbox_provider || (!host && sandbox) ? MonitorCloudIcon : LaptopIcon;
  // A host missing from the viewer's own list: a sandbox's, the owner's for someone
  // the agent is shared with, else its id, as the chat header's badge shows it.
  const label = host
    ? badge.label
    : sandbox
      ? "Sandbox"
      : agent.access && agent.access !== "owner"
        ? "The owner's host"
        : badge.label;
  return (
    <span data-testid="agent-settings-host" className="flex min-w-0 items-center gap-1.5">
      <span className="flex items-center text-muted-foreground">
        <span className="flex size-4 shrink-0 items-center justify-center">
          <HostStatusDot status={badge.status} testId="agent-settings-host-status" />
        </span>
        <Icon className="size-4 shrink-0" data-testid="agent-settings-host-icon" />
      </span>
      <span className="truncate">{label}</span>
      <span className="sr-only">
        , {badge.status === "unknown" ? "status unknown" : badge.status}
      </span>
    </span>
  );
}

/** The model, effort and worker harness the agent's new work starts on, and the host it runs on. */
function ModelSettings({
  agent,
  canEdit,
  saving,
  onSave,
}: {
  agent: OmniAgent;
  canEdit: boolean;
  saving: boolean;
  onSave: (patch: { model?: string | null; effort?: string | null }) => Promise<boolean>;
}) {
  const chat = useAgentChat(agent);
  const hosts = useHosts({ includeSandbox: true, enabled: canEdit || chat.hostId !== null });
  const onlineHost = (hostId: string | null | undefined) =>
    hostId
      ? ((hosts.data ?? []).find((host) => host.host_id === hostId && host.status === "online")
          ?.host_id ?? null)
      : null;
  // Live model lists and the resolved defaults come from where a new chat starts:
  // the board's saved host, else the chat's, when this viewer can reach it.
  const catalogHostId = onlineHost(agent.host_id) ?? onlineHost(chat.hostId);
  const harness = useAgentChatHarness(agent, chat.wrapper);
  const choices = useAgentModelChoices({ name: agent.name, harness }, catalogHostId, {
    poll: false,
  });
  // What "Default" resolves to, as the composer chip shows it for a new chat.
  const { data: resolved } = useAgentLaunchDefaults(catalogHostId, harness, agent.project_id);
  const model = agent.model ?? null;
  const effort = agent.effort ?? null;
  // A saved model or level the lists don't offer still shows, so nothing is lost silently.
  const modelMissing = model !== null && !choices.modelOptions.some((m) => m.id === model);
  const effortOptions = choices.knownEffortLevels(model) ?? ALL_EFFORTS;
  const effortMissing = effort !== null && !effortOptions.some((e) => e.value === effort);
  const resolvedModel = resolved?.model
    ? (choices.modelOptions.find((m) => m.id === resolved.model)?.label ??
      formatStatusModelLabel(resolved.model, choices.hostModelOptions))
    : null;
  const resolvedEffort = resolved?.effort ? normalizeEffortLabel(resolved.effort) : null;
  const defaultModelLabel = resolvedModel ? `Default · ${resolvedModel}` : "Default";
  const defaultEffortLabel = resolvedEffort ? `Default · ${resolvedEffort}` : "Default";
  const modelLabel =
    model === null
      ? defaultModelLabel
      : (choices.modelOptions.find((m) => m.id === model)?.label ?? model);
  const managed =
    agent.host_id === SANDBOX_HOST_CHOICE || (!agent.host_id && agent.host_type === "managed");
  // With no saved host, workers start on any online host rather than the chat's.
  const workersElsewhere = chat.hostId !== null && !managed && !agent.host_id;

  return (
    <SettingsGroup title="Model" testId="agent-settings-model">
      <Row label="Default model">
        {!canEdit ? (
          <span data-testid="agent-settings-model-value">{modelLabel}</span>
        ) : (
          <Select
            value={model ?? DEFAULT_CHOICE}
            disabled={saving}
            onValueChange={(next) => {
              const picked = next === DEFAULT_CHOICE ? null : next;
              if (picked === model) return;
              // A level the new model lacks goes too, so the pair never disagrees.
              const clearEffort = effort !== null && choices.effortClearsOnModel(effort, picked);
              void onSave({ model: picked, ...(clearEffort ? { effort: null } : {}) });
            }}
            componentId="agents.settings.model"
            valueHasNoPii
          >
            <SelectTrigger
              aria-label="Default model"
              data-testid="agent-settings-model-trigger"
              className="w-64"
            >
              <SelectValue placeholder="Default">{modelLabel}</SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={DEFAULT_CHOICE}>Default</SelectItem>
              {choices.modelOptions.map((option) => (
                <SelectItem key={option.id} value={option.id}>
                  {option.label}
                </SelectItem>
              ))}
              {modelMissing && <SelectItem value={model}>{model}</SelectItem>}
            </SelectContent>
          </Select>
        )}
      </Row>
      <Row label="Default effort">
        {!canEdit ? (
          <span data-testid="agent-settings-effort-value">
            {effort === null ? defaultEffortLabel : normalizeEffortLabel(effort)}
          </span>
        ) : (
          <Select
            value={effort ?? DEFAULT_CHOICE}
            disabled={saving}
            onValueChange={(next) => {
              const picked = next === DEFAULT_CHOICE ? null : next;
              if (picked !== effort) void onSave({ effort: picked });
            }}
            componentId="agents.settings.effort"
            valueHasNoPii
          >
            <SelectTrigger
              aria-label="Default effort"
              data-testid="agent-settings-effort-trigger"
              className="w-64"
            >
              <SelectValue placeholder="Default">
                {effort === null ? defaultEffortLabel : normalizeEffortLabel(effort)}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={DEFAULT_CHOICE}>Default</SelectItem>
              {effortOptions.map((option) => (
                <SelectItem key={option.value} value={option.value}>
                  {option.label}
                </SelectItem>
              ))}
              {effortMissing && (
                <SelectItem value={effort}>{normalizeEffortLabel(effort)}</SelectItem>
              )}
            </SelectContent>
          </Select>
        )}
      </Row>
      <WorkerHarnessRow agent={agent} canManage={canEdit} />
      <Row label="Chat host">
        <AgentHostValue
          agent={agent}
          chatSessionId={chat.sessionId}
          chatHostId={chat.hostId}
          hosts={hosts.data}
          hostsPending={hosts.isLoading}
        />
      </Row>
      <p className="mt-2 text-sm text-muted-foreground" data-testid="agent-settings-model-helper">
        Running chats keep their model.
        {workersElsewhere && " New workers start on any online host."}
      </p>
    </SettingsGroup>
  );
}

/** The harness new workers on the agent's board start on; Managers change it. */
function WorkerHarnessRow({ agent, canManage }: { agent: OmniAgent; canManage: boolean }) {
  const queryClient = useQueryClient();
  const queryKey = workerHarnessQueryKey(agent.project_id);
  const setting = useQuery({
    queryKey,
    queryFn: ({ signal }) => getWorkerHarness(agent.project_id, signal),
    retry: retryTransientErrors,
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const data = setting.data;
  const current = data?.options.find((option) => option.harness === data.worker_harness);
  const currentName = current ? harnessName(current) : data?.worker_harness;
  // Only harnesses the agent's host can start; readiness unknown still may launch.
  const choices = (data?.options ?? []).filter(
    (option) => option.ready !== false || option.harness === data?.worker_harness,
  );

  async function choose(harness: string) {
    if (harness === data?.worker_harness) return;
    setSaving(true);
    setError(null);
    try {
      queryClient.setQueryData(queryKey, await setWorkerHarness(agent.project_id, harness));
      void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't save the harness.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Row label="Worker harness">
      {!data && setting.isError ? (
        // Where the setting's route is off (no Factory), the agent's saved value still reads.
        <span data-testid="agent-settings-harness">
          {nativeCodingAgentForHarness(agent.worker_harness ?? DEFAULT_WORKER_HARNESS)
            ?.displayName ?? agent.worker_harness}
        </span>
      ) : !data ? (
        <span className="text-muted-foreground">Loading…</span>
      ) : !canManage ? (
        <span data-testid="agent-settings-harness">{currentName}</span>
      ) : (
        <Select
          value={data.worker_harness}
          disabled={saving}
          onValueChange={(harness) => void choose(harness)}
          componentId="agents.settings.worker_harness"
          valueHasNoPii
        >
          <SelectTrigger
            aria-label="Worker harness"
            data-testid="agent-settings-harness-trigger"
            className="w-64"
          >
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {choices.map((option) => (
              <SelectItem key={option.harness} value={option.harness}>
                {harnessName(option)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      {data && (
        <p
          className="mt-1 text-sm text-muted-foreground"
          data-testid="agent-settings-harness-helper"
        >
          New workers on this agent&apos;s board start with it.
        </p>
      )}
      {error && (
        <p className="mt-1 text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
    </Row>
  );
}

/** What Omni checks when asked what's on its owner's plate, and how to connect the rest. */
function SourcesSettings({ agentId }: { agentId: string }) {
  const sources = useQuery({
    queryKey: omniAgentSourcesQueryKey(agentId),
    queryFn: ({ signal }) => getOmniAgentSources(agentId, signal),
    retry: retryTransientErrors,
  });
  return (
    <SettingsGroup title="Sources" testId="agent-settings-sources">
      {sources.isError ? (
        <p className="text-ui text-muted-foreground">Couldn't load the sources. Try again later.</p>
      ) : !sources.data ? (
        <p className="text-ui text-muted-foreground">Loading…</p>
      ) : (
        <div className="flex flex-col gap-3">
          <p className="text-sm text-muted-foreground">
            Checked when you ask what's on your plate, and in the daily check-in.
          </p>
          {sources.data.map((source) => (
            <Row key={source.id} label={source.name}>
              <div className="flex flex-col gap-0.5" data-testid={`agent-source-${source.id}`}>
                <span>{source.connected ? "Connected" : "Not connected"}</span>
                <span className="text-sm text-muted-foreground">
                  {source.connected
                    ? `Looks for ${source.looks_for}, through ${source.via}.`
                    : (source.error ?? source.how_to_connect)}
                </span>
              </div>
            </Row>
          ))}
        </div>
      )}
    </SettingsGroup>
  );
}

/**
 * The procedures the agent saved as it learned them. Anyone who can read the agent sees
 * them; its owner and Managers can edit or delete one, as the agent's own tools can.
 */
function SkillsSettings({ agent, canEdit }: { agent: OmniAgent; canEdit: boolean }) {
  const skills = useQuery({
    queryKey: omniAgentSkillsQueryKey(agent.id),
    queryFn: ({ signal }) => listOmniAgentSkills(agent.id, signal),
    retry: retryTransientErrors,
  });
  return (
    <SettingsGroup title="Skills" testId="agent-settings-skills">
      {skills.isError ? (
        <p className="text-ui text-muted-foreground">Couldn't load the skills. Try again later.</p>
      ) : !skills.data ? (
        <p className="text-ui text-muted-foreground">Loading…</p>
      ) : skills.data.length === 0 ? (
        <p className="text-ui text-muted-foreground" data-testid="agent-settings-skills-empty">
          No skills yet. The agent saves skills as it learns procedures.
        </p>
      ) : (
        <ul
          className="flex flex-col divide-y divide-border"
          data-testid="agent-settings-skills-list"
        >
          {skills.data.map((skill) => (
            <SkillItem key={skill.name} agentId={agent.id} skill={skill} canEdit={canEdit} />
          ))}
        </ul>
      )}
    </SettingsGroup>
  );
}

type SkillMode = "view" | "edit" | "confirm-delete";

function SkillItem({
  agentId,
  skill,
  canEdit,
}: {
  agentId: string;
  skill: OmniAgentSkill;
  canEdit: boolean;
}) {
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<SkillMode>("view");
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const remove = async () => {
    setDeleting(true);
    setError(null);
    try {
      await deleteOmniAgentSkill(agentId, skill.name);
      await queryClient.invalidateQueries({ queryKey: omniAgentSkillsQueryKey(agentId) });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setMode("view");
      // The agent may have deleted it already; a fresh list drops the stale row.
      void queryClient.invalidateQueries({ queryKey: omniAgentSkillsQueryKey(agentId) });
    } finally {
      setDeleting(false);
    }
  };

  return (
    <li
      className="flex flex-col gap-2 py-3 first:pt-0 last:pb-0"
      data-testid={`agent-settings-skill-${skill.name}`}
    >
      <div className="flex flex-col gap-2 md:flex-row md:items-start md:justify-between md:gap-6">
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-medium break-words">{skill.name}</span>
          <span className="text-sm text-muted-foreground break-words">{skill.description}</span>
        </div>
        {canEdit && mode === "view" && (
          <div className="flex shrink-0 gap-2">
            <Button size="sm" variant="outline" onClick={() => setMode("edit")}>
              Edit
            </Button>
            <Button size="sm" variant="destructive" onClick={() => setMode("confirm-delete")}>
              Delete
            </Button>
          </div>
        )}
      </div>
      {mode === "edit" && (
        <SkillEditForm
          agentId={agentId}
          name={skill.name}
          onDone={(notice) => {
            setMode("view");
            setError(notice ?? null);
          }}
        />
      )}
      {mode === "confirm-delete" && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-ui">Delete the skill {skill.name}? The agent will forget it.</span>
          <Button size="sm" variant="destructive" disabled={deleting} onClick={() => void remove()}>
            Delete skill
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setMode("view")}>
            Cancel
          </Button>
        </div>
      )}
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}

/** Loads the skill's instructions before the form, so the form starts from what's saved. */
function SkillEditForm({
  agentId,
  name,
  onDone,
}: {
  agentId: string;
  name: string;
  onDone: (notice?: string) => void;
}) {
  const detail = useQuery({
    queryKey: [...omniAgentSkillsQueryKey(agentId), name],
    queryFn: ({ signal }) => getOmniAgentSkill(agentId, name, signal),
    retry: retryTransientErrors,
  });
  if (detail.isError) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-sm text-destructive">Couldn't load this skill.</p>
        <Button size="sm" variant="ghost" onClick={() => onDone()}>
          Cancel
        </Button>
      </div>
    );
  }
  if (!detail.data) return <p className="text-sm text-muted-foreground">Loading…</p>;
  return <SkillFields agentId={agentId} saved={detail.data} onDone={onDone} />;
}

/**
 * Only the fields that changed are sent, so the skill's files, and anything the agent
 * saved while the form was open, stay as they are.
 */
function SkillFields({
  agentId,
  saved,
  onDone,
}: {
  agentId: string;
  saved: OmniAgentSkillDetail;
  onDone: (notice?: string) => void;
}) {
  const queryClient = useQueryClient();
  const [description, setDescription] = useState(saved.description);
  const [instructions, setInstructions] = useState(saved.instructions);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const unchanged =
    description.trim() === saved.description.trim() &&
    instructions.trim() === saved.instructions.trim();

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const change: { description?: string; instructions?: string } = {};
      if (description.trim() !== saved.description.trim()) change.description = description.trim();
      if (instructions.trim() !== saved.instructions.trim()) {
        change.instructions = instructions.trim();
      }
      const result = await updateOmniAgentSkill(agentId, saved.name, change);
      await queryClient.invalidateQueries({ queryKey: omniAgentSkillsQueryKey(agentId) });
      // A save is an upsert, so a skill deleted while the form was open comes back.
      onDone(
        result.status === "created"
          ? `${saved.name} had been deleted while you edited it, so it was saved again.`
          : undefined,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      className="flex flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
    >
      <label className="flex flex-col gap-1 text-ui">
        <span className="text-muted-foreground">Description</span>
        <Input
          aria-label={`Description of ${saved.name}`}
          value={description}
          maxLength={1024}
          onChange={(event) => setDescription(event.target.value)}
        />
      </label>
      <label className="flex flex-col gap-1 text-ui">
        <span className="text-muted-foreground">Instructions</span>
        <Textarea
          aria-label={`Instructions of ${saved.name}`}
          value={instructions}
          rows={8}
          onChange={(event) => setInstructions(event.target.value)}
        />
      </label>
      <div className="flex flex-wrap gap-2">
        <Button
          type="submit"
          size="sm"
          disabled={saving || unchanged || description.trim() === "" || instructions.trim() === ""}
        >
          Save skill
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={saving} onClick={() => onDone()}>
          Cancel
        </Button>
      </div>
      {error && (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
