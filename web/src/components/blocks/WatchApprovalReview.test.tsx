import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { parseWatchApproval } from "@/lib/watchApprovalReview";
import { ApprovalCard } from "./ApprovalCard";

vi.mock("@/store/chatStore", () => ({
  useChatStore: (
    selector: (s: { submitApproval: ReturnType<typeof vi.fn>; blocks: unknown[] }) => unknown,
  ) => selector({ submitApproval: vi.fn(), blocks: [] }),
}));

const WATCH_MESSAGE = [
  "__ask_on_scheduled_task_change: Agent wants to attach a background watcher to this session (mode=on_change, interval=30s, ttl=600s, repeat=True).",
  "Note: Watch API status page",
  "The runner will execute this command on the unsandboxed host (including an immediate baseline run when mode='on_change' and no baseline is given) with no model calls and wake this session only when it triggers (each line quoted with '> '):",
  "> curl -sf https://status.example.com/api/v2/status.json | jq -r '.status.indicator'",
  "Approve?",
].join("\n");

const WATCH_PREVIEW_JSON = JSON.stringify({
  tool_name: "sys_watch_set",
  arguments: {
    command: "curl -sf https://status.example.com/api/v2/status.json | jq -r '.status.indicator'",
    interval_seconds: 30,
    ttl_seconds: 600,
    mode: "on_change",
    repeat: true,
    note: "Watch API status page",
  },
});

function renderApproval(overrides: Partial<Parameters<typeof ApprovalCard>[0]> = {}) {
  return render(
    <TooltipProvider>
      <ApprovalCard
        elicitationId="elic-watch-1"
        message={WATCH_MESSAGE}
        phase="pre_tool_use"
        policyName="__ask_on_scheduled_task_change"
        contentPreview={WATCH_PREVIEW_JSON}
        requestedSchema={{}}
        status="pending"
        response={null}
        {...overrides}
      />
    </TooltipProvider>,
  );
}

describe("parseWatchApproval", () => {
  it("extracts plain-language source, interval, duration, and scope from watch approval", () => {
    const parsed = parseWatchApproval(
      WATCH_MESSAGE.replace("__ask_on_scheduled_task_change: ", ""),
      WATCH_PREVIEW_JSON,
    );
    expect(parsed).not.toBeNull();
    expect(parsed?.source).toBe("Watch API status page");
    expect(parsed?.interval).toBe("Every 30 seconds");
    expect(parsed?.duration).toBe("Up to 10 minutes");
    expect(parsed?.scope).toContain("Notifies this chat when the status changes");
    expect(parsed?.scope).toContain("repeats until stopped");
  });

  it("derives hostname source when no note is provided", () => {
    const parsed = parseWatchApproval(
      "",
      JSON.stringify({
        command: "curl -sf https://api.service.example/health",
        interval_seconds: 60,
        ttl_seconds: 3600,
        mode: "on_exit_zero",
        repeat: false,
      }),
    );
    expect(parsed?.source).toBe("Status check for api.service.example");
    expect(parsed?.interval).toBe("Every minute");
    expect(parsed?.duration).toBe("Up to 1 hour");
    expect(parsed?.scope).toContain("Notifies this chat when the check succeeds");
    expect(parsed?.scope).toContain("stops after first alert");
  });

  it("returns null for non-watch prompts", () => {
    expect(
      parseWatchApproval("Run git status?", JSON.stringify({ command: "git status" })),
    ).toBeNull();
  });
});

describe("ApprovalCard watch approval rendering", () => {
  it("shows plain-language summary by default and hides raw command, JSON, and flags from visible text and accessibility tree", () => {
    renderApproval();

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Approve recurring check");
    expect(alert).toHaveTextContent("Source");
    expect(alert).toHaveTextContent("Watch API status page");
    expect(alert).toHaveTextContent("Interval");
    expect(alert).toHaveTextContent("Every 30 seconds");
    expect(alert).toHaveTextContent("Duration");
    expect(alert).toHaveTextContent("Up to 10 minutes");
    expect(alert).toHaveTextContent("Scope");
    expect(alert).toHaveTextContent("Notifies this chat when the status changes");

    const fullText = alert.textContent ?? "";
    expect(fullText).not.toContain("curl -sf");
    expect(fullText).not.toContain("jq -r");
    expect(fullText).not.toContain("interval_seconds");
    expect(fullText).not.toContain("ttl_seconds");
    expect(fullText).not.toContain("mode=on_change");
    expect(fullText).not.toContain("ttl=600s");
    expect(fullText).not.toContain("repeat=True");
    expect(fullText).not.toContain("unsandboxed host");
    expect(screen.queryByTestId("watch-approval-command")).toBeNull();
    expect(screen.queryByTestId("watch-approval-raw-preview")).toBeNull();

    const toggle = screen.getByTestId("watch-approval-details-toggle");
    expect(toggle.className).toContain("min-h-[44px]");

    fireEvent.click(toggle);
    expect(screen.getByTestId("watch-approval-command")).toHaveTextContent("curl -sf");
    expect(screen.getByTestId("watch-approval-technical-flags")).toHaveTextContent(
      "mode=on_change",
    );
    expect(screen.getByTestId("watch-approval-raw-preview")).toHaveTextContent("interval_seconds");

    fireEvent.click(toggle);
    expect(screen.queryByTestId("watch-approval-command")).toBeNull();
    expect(screen.queryByTestId("watch-approval-raw-preview")).toBeNull();
  });

  it("keeps responded watch approvals concise and free of raw commands or JSON", () => {
    renderApproval({
      status: "responded",
      response: { action: "accept" },
    });

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Approved");
    expect(alert).toHaveTextContent("Watch API status page");
    expect(alert.textContent ?? "").not.toContain("curl -sf");
    expect(alert.textContent ?? "").not.toContain("interval_seconds");
    expect(alert.textContent ?? "").not.toContain("mode=on_change");
  });
});
