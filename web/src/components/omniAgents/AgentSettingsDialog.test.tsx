import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  AgentSettingsDialog,
  formatAgentSettingsSaveError,
  formatUsdInput,
  MONTHLY_LIMIT_MAX_MICROS,
  parseMonthlyLimitUsd,
} from "./AgentSettingsDialog";
import { ApiError } from "@/lib/apiError";
import { OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";
import type { OmniAgentSpend } from "@/lib/omniAgentExtrasApi";

const apiMocks = vi.hoisted(() => ({
  updateOmniAgent: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...apiMocks,
}));

const extrasMocks = vi.hoisted(() => ({
  getOmniAgentSpend: vi.fn(),
}));
vi.mock("@/lib/omniAgentExtrasApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...extrasMocks,
}));

function makeAgent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "agent-1",
    project_id: "agent-1",
    name: "Release Bot",
    description: "",
    instructions: "",
    builtin: null,
    owner: "user-1",
    icon: "bot",
    monthly_limit_micros: null,
    worker_harness: null,
    created_at: 1000,
    updated_at: 1000,
    ...overrides,
  };
}

function makeSpend(overrides: Partial<OmniAgentSpend> = {}): OmniAgentSpend {
  return {
    object: "omni_agent.spend",
    agent_id: "agent-1",
    unit: "micro_usd",
    month: "2027-01",
    tracked: true,
    spent_micros: 0,
    approximation_reasons: [],
    limit_micros: null,
    remaining_micros: null,
    over_limit: false,
    tasks: { status: "ready", days: 1, by_task: {} },
    ...overrides,
  };
}

function renderDialog(
  agent: OmniAgent | null,
  onOpenChange: (open: boolean) => void = vi.fn(),
  queryClient?: QueryClient,
) {
  const client =
    queryClient ??
    new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
  if (agent) {
    client.setQueryData<OmniAgent[]>(OMNI_AGENTS_QUERY_KEY, [agent]);
  }
  return {
    queryClient: client,
    onOpenChange,
    ...render(
      <QueryClientProvider client={client}>
        <AgentSettingsDialog agent={agent} open={agent !== null} onOpenChange={onOpenChange} />
      </QueryClientProvider>,
    ),
  };
}

describe("formatUsdInput & parseMonthlyLimitUsd", () => {
  it("formats micro-dollars cleanly for input fields", () => {
    expect(formatUsdInput(null)).toBe("");
    expect(formatUsdInput(undefined)).toBe("");
    expect(formatUsdInput(0)).toBe("");
    expect(formatUsdInput(10_000)).toBe("0.01");
    expect(formatUsdInput(12_500_000)).toBe("12.50");
    expect(formatUsdInput(25_000_000)).toBe("25");
  });

  it("parses blank, dollar/cent values, and rejects invalid or over-max amounts", () => {
    expect(parseMonthlyLimitUsd("")).toEqual({ ok: true, micros: null });
    expect(parseMonthlyLimitUsd("   ")).toEqual({ ok: true, micros: null });
    expect(parseMonthlyLimitUsd("0.01")).toEqual({ ok: true, micros: 10_000 });
    expect(parseMonthlyLimitUsd("$0.01")).toEqual({ ok: true, micros: 10_000 });
    expect(parseMonthlyLimitUsd(".01")).toEqual({ ok: true, micros: 10_000 });
    expect(parseMonthlyLimitUsd("1,250.50")).toEqual({ ok: true, micros: 1_250_500_000 });
    expect(parseMonthlyLimitUsd("1000000")).toEqual({
      ok: true,
      micros: MONTHLY_LIMIT_MAX_MICROS,
    });

    expect(parseMonthlyLimitUsd("0").ok).toBe(false);
    expect(parseMonthlyLimitUsd("-5").ok).toBe(false);
    expect(parseMonthlyLimitUsd("1.234").ok).toBe(false);
    expect(parseMonthlyLimitUsd("abc").ok).toBe(false);
    expect(parseMonthlyLimitUsd("1000000.01")).toEqual({
      ok: false,
      error: "Monthly spend limit cannot exceed $1,000,000.",
    });
  });
});

describe("AgentSettingsDialog", () => {
  beforeEach(() => {
    apiMocks.updateOmniAgent.mockReset();
    extrasMocks.getOmniAgentSpend.mockReset();
    extrasMocks.getOmniAgentSpend.mockResolvedValue(makeSpend());
  });

  afterEach(() => {
    cleanup();
  });

  it("sets a $0.01 monthly spend limit via PATCH and keeps >= 44px phone tap targets", async () => {
    const agent = makeAgent({ monthly_limit_micros: null });
    const updated = { ...agent, monthly_limit_micros: 10_000 };
    apiMocks.updateOmniAgent.mockResolvedValue(updated);
    const onOpenChange = vi.fn();

    const { queryClient } = renderDialog(agent, onOpenChange);

    const input = await screen.findByTestId("agent-monthly-limit-input");
    const saveButton = screen.getByTestId("agent-settings-save");
    expect(input.className).toContain("min-h-[44px]");
    expect(saveButton.className).toContain("min-h-[44px]");

    fireEvent.change(input, { target: { value: "0.01" } });
    const clearButton = screen.getByTestId("agent-monthly-limit-clear");
    expect(clearButton.className).toContain("min-h-[44px]");

    fireEvent.click(saveButton);

    await waitFor(() => {
      expect(apiMocks.updateOmniAgent).toHaveBeenCalledWith("agent-1", {
        monthly_limit_micros: 10_000,
      });
      expect(onOpenChange).toHaveBeenCalledWith(false);
    });
    expect(
      queryClient.getQueryData<OmniAgent[]>(OMNI_AGENTS_QUERY_KEY)?.[0]?.monthly_limit_micros,
    ).toBe(10_000);
  });

  it("shows spend summary with Limit reached badge and raises an existing limit", async () => {
    const agent = makeAgent({ monthly_limit_micros: 10_000 });
    extrasMocks.getOmniAgentSpend.mockResolvedValue(
      makeSpend({ spent_micros: 20_000, limit_micros: 10_000, over_limit: true }),
    );
    apiMocks.updateOmniAgent.mockResolvedValue({ ...agent, monthly_limit_micros: 15_500_000 });
    const onOpenChange = vi.fn();

    renderDialog(agent, onOpenChange);

    const summary = await screen.findByTestId("agent-settings-spend-summary");
    expect(summary.textContent).toContain("$0.02 of $0.01 this month");
    expect(summary.textContent).toContain("Limit reached");

    const input = screen.getByTestId("agent-monthly-limit-input") as HTMLInputElement;
    expect(input.value).toBe("0.01");

    fireEvent.change(input, { target: { value: "15.50" } });
    fireEvent.click(screen.getByTestId("agent-settings-save"));

    await waitFor(() => {
      expect(apiMocks.updateOmniAgent).toHaveBeenCalledWith("agent-1", {
        monthly_limit_micros: 15_500_000,
      });
      expect(onOpenChange).toHaveBeenCalledWith(false);
    });
  });

  it("clears an existing monthly spend limit back to unlimited (null)", async () => {
    const agent = makeAgent({ monthly_limit_micros: 25_000_000 });
    apiMocks.updateOmniAgent.mockResolvedValue({ ...agent, monthly_limit_micros: null });
    const onOpenChange = vi.fn();

    renderDialog(agent, onOpenChange);

    const input = (await screen.findByTestId("agent-monthly-limit-input")) as HTMLInputElement;
    expect(input.value).toBe("25");

    fireEvent.click(screen.getByTestId("agent-monthly-limit-clear"));
    expect(input.value).toBe("");

    fireEvent.click(screen.getByTestId("agent-settings-save"));

    await waitFor(() => {
      expect(apiMocks.updateOmniAgent).toHaveBeenCalledWith("agent-1", {
        monthly_limit_micros: null,
      });
      expect(onOpenChange).toHaveBeenCalledWith(false);
    });
  });

  it("validates invalid dollar input inline without calling updateOmniAgent", async () => {
    const agent = makeAgent({ monthly_limit_micros: null });
    renderDialog(agent);

    const input = await screen.findByTestId("agent-monthly-limit-input");
    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.click(screen.getByTestId("agent-settings-save"));

    expect(await screen.findByTestId("agent-monthly-limit-error")).toBeInTheDocument();
    expect(apiMocks.updateOmniAgent).not.toHaveBeenCalled();
  });

  it("renders read-only spend limit for non-editable shared agents", async () => {
    const agent = makeAgent({ access: "viewer", monthly_limit_micros: 50_000_000 });
    renderDialog(agent);

    const readonly = await screen.findByTestId("agent-monthly-limit-readonly");
    expect(readonly.textContent).toBe("$50");
    expect(screen.queryByTestId("agent-monthly-limit-input")).toBeNull();
    expect(screen.queryByTestId("agent-settings-save")).toBeNull();
  });

  it("shows a plain-language expired-auth alert with Reload to sign in on HTTP 401 save failure", async () => {
    const reload = vi.fn();
    vi.stubGlobal("location", { reload });
    try {
      const agent = makeAgent({ monthly_limit_micros: 10_000 });
      apiMocks.updateOmniAgent.mockRejectedValue(new ApiError("401", 401, null));
      const onOpenChange = vi.fn();

      renderDialog(agent, onOpenChange);

      fireEvent.click(await screen.findByTestId("agent-monthly-limit-clear"));
      fireEvent.click(screen.getByTestId("agent-settings-save"));

      const alert = await screen.findByTestId("agent-monthly-limit-error");
      expect(alert).toHaveAttribute("role", "alert");
      expect(alert.textContent).toContain("Settings were not saved");
      expect(alert.textContent).toContain("sign-in expired");
      expect(alert.textContent).not.toBe("401");
      expect(onOpenChange).not.toHaveBeenCalled();

      const reloadBtn = screen.getByTestId("agent-settings-reload-signin");
      expect(reloadBtn).toHaveTextContent("Reload to sign in");
      fireEvent.click(reloadBtn);
      expect(reload).toHaveBeenCalledOnce();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("falls back to plain-language copy for bare non-401 HTTP status codes and preserves specific messages", async () => {
    expect(formatAgentSettingsSaveError(new ApiError("401", 401, null))).toEqual({
      message:
        "Settings were not saved because your sign-in expired. Reload the page to sign in again, then retry saving.",
      needsReload: true,
    });
    expect(
      formatAgentSettingsSaveError(new ApiError("Sign in again", 400, "sign_in_expired")),
    ).toEqual({
      message:
        "Settings were not saved because your sign-in expired. Reload the page to sign in again, then retry saving.",
      needsReload: true,
    });
    // A plain error's text is not read: "401" in a transport failure says nothing typed.
    expect(formatAgentSettingsSaveError(new Error("401"))).toEqual({
      message: "Settings were not saved. Please try again.",
      needsReload: false,
    });
    expect(formatAgentSettingsSaveError(new ApiError("403", 403, null))).toEqual({
      message: "Settings were not saved because you don't have permission to update this agent.",
      needsReload: false,
    });
    expect(
      formatAgentSettingsSaveError(new ApiError("503 Service Unavailable", 503, null)),
    ).toEqual({
      message: "Settings were not saved. Please try again.",
      needsReload: false,
    });
    expect(
      formatAgentSettingsSaveError(
        new ApiError("Monthly spend limit cannot exceed $1,000,000.", 400, "invalid_input"),
      ),
    ).toEqual({
      message: "Monthly spend limit cannot exceed $1,000,000.",
      needsReload: false,
    });

    const agent = makeAgent({ monthly_limit_micros: 10_000 });
    apiMocks.updateOmniAgent.mockRejectedValue(new ApiError("500", 500, null));
    renderDialog(agent);

    fireEvent.click(await screen.findByTestId("agent-monthly-limit-clear"));
    fireEvent.click(screen.getByTestId("agent-settings-save"));

    const alert = await screen.findByTestId("agent-monthly-limit-error");
    expect(alert.textContent).toBe("Settings were not saved. Please try again.");
    expect(screen.queryByTestId("agent-settings-reload-signin")).toBeNull();
  });
});
