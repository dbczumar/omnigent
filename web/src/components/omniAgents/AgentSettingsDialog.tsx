// Clean, minimal per-agent settings dialog: currently configures the agent's
// monthly spend limit (`monthly_limit_micros` via PATCH /v1/omni-agents/{id})
// and surfaces this month's spend summary.

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useId, useState } from "react";

import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ApiError } from "@/lib/apiError";
import { globalTaskKeys } from "@/lib/globalTasksApi";
import { SIGN_IN_EXPIRED_CODE } from "@/lib/sessionsApi";
import {
  formatUsd,
  getOmniAgentSpend,
  limitStatus,
  omniAgentSpendQueryKey,
  parseUsdInput,
  spendSummary,
} from "@/lib/omniAgentExtrasApi";
import {
  canEditOmniAgent,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
  updateOmniAgent,
} from "@/lib/omniAgentsApi";
import { cn } from "@/lib/utils";

/** Server maximum (`MONTHLY_LIMIT_MAX_MICROS` in agent_service.py): $1,000,000. */
export const MONTHLY_LIMIT_MAX_MICROS = 1_000_000 * 1_000_000;

/** Format micro-dollars for the editable USD field (e.g., 10_000 -> "0.01", 25_000_000 -> "25"). */
export function formatUsdInput(micros: number | null | undefined): string {
  if (micros == null || !Number.isFinite(micros) || micros <= 0) return "";
  const cents = Math.round(micros / 10_000);
  if (cents <= 0) return "";
  if (cents % 100 === 0) return String(cents / 100);
  return (cents / 100).toFixed(2);
}

export type ParsedMonthlyLimit = { ok: true; micros: number | null } | { ok: false; error: string };

export interface AgentSettingsSaveError {
  message: string;
  needsReload: boolean;
}

// Codes the server sends when the caller's sign-in no longer holds.
const SIGN_IN_REQUIRED_CODES = new Set(["unauthorized", SIGN_IN_EXPIRED_CODE]);

/** Format a save error into a plain-language alert so bare status codes like `"401"` never appear. */
export function formatAgentSettingsSaveError(err: unknown): AgentSettingsSaveError {
  if (
    err instanceof ApiError &&
    (err.status === 401 || (err.code !== null && SIGN_IN_REQUIRED_CODES.has(err.code)))
  ) {
    return {
      message:
        "Settings were not saved because your sign-in expired. Reload the page to sign in again, then retry saving.",
      needsReload: true,
    };
  }
  if (err instanceof ApiError && err.status === 403) {
    return {
      message: "Settings were not saved because you don't have permission to update this agent.",
      needsReload: false,
    };
  }
  // Only a coded error body carries a sentence the server wrote for the user;
  // otherwise the message is the bare status line or a transport failure.
  if (err instanceof ApiError && err.code !== null && err.message.trim()) {
    return { message: err.message.trim(), needsReload: false };
  }
  return {
    message: "Settings were not saved. Please try again.",
    needsReload: false,
  };
}

/** Parse the USD input field into `monthly_limit_micros` (or `null` when blank/unlimited). */
export function parseMonthlyLimitUsd(raw: string): ParsedMonthlyLimit {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, micros: null };
  // Allow leading decimal like ".01" or "$.01" by normalizing to "0.01".
  const normalized = trimmed.replace(/^(\$?)\./, "$10.");
  const micros = parseUsdInput(normalized);
  if (micros === null) {
    return {
      ok: false,
      error:
        "Enter a positive dollar amount (for example, 0.01 or 25), or leave blank for no limit.",
    };
  }
  if (micros > MONTHLY_LIMIT_MAX_MICROS) {
    return { ok: false, error: "Monthly spend limit cannot exceed $1,000,000." };
  }
  return { ok: true, micros };
}

export interface AgentSettingsDialogProps {
  agent: OmniAgent | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function AgentSettingsDialog({ agent, open, onOpenChange }: AgentSettingsDialogProps) {
  const queryClient = useQueryClient();
  const inputId = useId();
  const helpId = useId();
  const errorId = useId();

  const [limitDraft, setLimitDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<AgentSettingsSaveError | null>(null);

  const canEdit = agent ? canEditOmniAgent(agent) : false;
  const agentId = agent?.id ?? null;
  const currentMonthlyLimitMicros = agent?.monthly_limit_micros ?? null;

  useEffect(() => {
    if (!open || !agentId) return;
    setLimitDraft(formatUsdInput(currentMonthlyLimitMicros));
    setError(null);
  }, [open, agentId, currentMonthlyLimitMicros]);

  const spendQuery = useQuery({
    queryKey: agent ? omniAgentSpendQueryKey(agent.id) : ["omni-agents", "spend", "none"],
    queryFn: ({ signal }) => getOmniAgentSpend(agent!.id, signal),
    enabled: open && agent !== null,
    staleTime: 10_000,
  });

  const spend = spendQuery.data;
  const status = spend ? limitStatus(spend) : null;

  const handleSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (!agent || !canEdit || saving) return;

    const parsed = parseMonthlyLimitUsd(limitDraft);
    if (!parsed.ok) {
      setError({ message: parsed.error, needsReload: false });
      return;
    }

    const currentLimit = agent.monthly_limit_micros ?? null;
    if (parsed.micros === currentLimit) {
      onOpenChange(false);
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const updated = await updateOmniAgent(agent.id, {
        monthly_limit_micros: parsed.micros,
      });
      queryClient.setQueryData<OmniAgent[]>(OMNI_AGENTS_QUERY_KEY, (agents) =>
        agents?.map((item) => (item.id === updated.id ? { ...item, ...updated } : item)),
      );
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
        queryClient.invalidateQueries({ queryKey: omniAgentSpendQueryKey(agent.id) }),
        queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
      ]);
      onOpenChange(false);
    } catch (err) {
      setError(formatAgentSettingsSaveError(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog
      open={open && agent !== null}
      onOpenChange={(nextOpen) => {
        if (!nextOpen && !saving) onOpenChange(false);
      }}
    >
      <DialogContent data-testid="agent-settings-dialog" className="sm:max-w-md">
        {agent ? (
          <form onSubmit={(event) => void handleSubmit(event)} noValidate>
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <AgentAvatar
                  icon={agent.icon}
                  builtin={agent.builtin}
                  size={20}
                  className="size-5 shrink-0"
                />
                <span className="truncate">Agent settings</span>
              </DialogTitle>
              <DialogDescription className="truncate">{agent.name}</DialogDescription>
            </DialogHeader>

            <div className="my-5 flex flex-col gap-3">
              {spend ? (
                <div
                  data-testid="agent-settings-spend-summary"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border/70 bg-muted/30 px-3 py-2 text-xs text-muted-foreground"
                >
                  <span>{spendSummary(spend)}</span>
                  {status === "at" ? (
                    <span className="rounded-full bg-amber-500/15 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-300">
                      Limit reached
                    </span>
                  ) : status === "near" ? (
                    <span className="rounded-full bg-amber-500/10 px-2 py-0.5 font-medium text-amber-700 dark:text-amber-300">
                      Near limit
                    </span>
                  ) : null}
                </div>
              ) : null}

              <div className="flex flex-col gap-1.5">
                <label htmlFor={inputId} className="text-sm font-medium text-foreground">
                  Monthly spend limit (USD)
                </label>

                {canEdit ? (
                  <div className="flex items-center gap-2">
                    <div className="relative min-w-0 flex-1">
                      <span
                        aria-hidden="true"
                        className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-sm text-muted-foreground"
                      >
                        $
                      </span>
                      <Input
                        id={inputId}
                        type="text"
                        inputMode="decimal"
                        value={limitDraft}
                        onChange={(event) => {
                          setLimitDraft(event.target.value);
                          if (error) setError(null);
                        }}
                        placeholder="No limit"
                        aria-label="Monthly spend limit (USD)"
                        aria-describedby={error ? `${helpId} ${errorId}` : helpId}
                        aria-invalid={error ? true : undefined}
                        data-testid="agent-monthly-limit-input"
                        disabled={saving}
                        className="min-h-[44px] pl-7 md:min-h-9"
                      />
                    </div>
                    {limitDraft.trim().length > 0 ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={saving}
                        aria-label="Clear monthly spend limit"
                        data-testid="agent-monthly-limit-clear"
                        onClick={() => {
                          setLimitDraft("");
                          if (error) setError(null);
                        }}
                        className="mobile-touch-target min-h-[44px] shrink-0 px-3 md:min-h-9"
                      >
                        Clear
                      </Button>
                    ) : null}
                  </div>
                ) : (
                  <p
                    data-testid="agent-monthly-limit-readonly"
                    className="rounded-md border border-border/60 bg-muted/20 px-3 py-2 text-sm text-foreground"
                  >
                    {agent.monthly_limit_micros != null
                      ? formatUsd(agent.monthly_limit_micros)
                      : "No limit"}
                  </p>
                )}

                <p id={helpId} className="text-xs text-muted-foreground">
                  {canEdit
                    ? "Leave blank for no monthly limit. Supports dollars and cents (for example, 0.01 or 25)."
                    : "Only the agent's owner or a manager can change the monthly spend limit."}
                </p>

                {error ? (
                  <div
                    id={errorId}
                    role="alert"
                    data-testid="agent-monthly-limit-error"
                    className="flex flex-col items-start gap-2 text-sm text-destructive"
                  >
                    <p className="m-0">{error.message}</p>
                    {error.needsReload ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        data-testid="agent-settings-reload-signin"
                        onClick={() => window.location.reload()}
                        className="mobile-touch-target min-h-[44px] text-foreground md:min-h-8"
                      >
                        Reload to sign in
                      </Button>
                    ) : null}
                  </div>
                ) : null}
              </div>
            </div>

            <DialogFooter className="gap-2 sm:gap-2">
              <Button
                type="button"
                variant="outline"
                disabled={saving}
                onClick={() => onOpenChange(false)}
                className={cn("mobile-touch-target min-h-[44px] md:min-h-9")}
              >
                {canEdit ? "Cancel" : "Close"}
              </Button>
              {canEdit ? (
                <Button
                  type="submit"
                  disabled={saving}
                  data-testid="agent-settings-save"
                  className="mobile-touch-target min-h-[44px] md:min-h-9"
                >
                  {saving ? "Saving…" : "Save"}
                </Button>
              ) : null}
            </DialogFooter>
          </form>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
