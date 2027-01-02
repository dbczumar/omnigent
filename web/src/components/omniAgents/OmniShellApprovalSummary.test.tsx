import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { OmniChatViewContext } from "@/components/omniAgents/omniChatViewContext";
import { TooltipProvider } from "@/components/ui/tooltip";
import { useChatStore } from "@/store/chatStore";
import { ApprovalCard } from "@/components/blocks/ApprovalCard";
import { describeOmniShellAction, sanitizeOmniShellText } from "./OmniShellApprovalSummary";

const RAW_DELETE_LOOP =
  'for f in /home/dev/.cache/omni/a1b2c3d4e5f60718.json /home/dev/.cache/omni/9f8e7d6c5b4a3210.json /home/dev/.cache/omni/deadbeefcafebabe.json /home/dev/.cache/omni/1122334455667788.json /home/dev/.cache/omni/9988776655443322.json; do rm -f "$f"; done';

const BASH_PREVIEW = `Bash(${JSON.stringify({
  command: RAW_DELETE_LOOP,
  description:
    "Remove cached files a1b2c3d4e5f60718.json from /home/dev/.cache/omni/a1b2c3d4e5f60718.json",
})})`;

const OMNI_STRICT_VIEW = {
  isOmniAgentChat: true,
  showInternals: false,
  setShowInternals: () => {},
};

const OMNI_INTERNALS_VIEW = {
  isOmniAgentChat: true,
  showInternals: true,
  setShowInternals: () => {},
};

function renderInOmniChat(ui: React.ReactNode, showInternals = false) {
  return render(
    <TooltipProvider>
      <OmniChatViewContext.Provider value={showInternals ? OMNI_INTERNALS_VIEW : OMNI_STRICT_VIEW}>
        {ui}
      </OmniChatViewContext.Provider>
    </TooltipProvider>,
  );
}

describe("OmniShellApprovalSummary", () => {
  it("strips host paths and opaque generated filenames from descriptions", () => {
    expect(
      sanitizeOmniShellText(
        "Clean up a1b2c3d4e5f60718.json in /home/dev/.cache/omni/a1b2c3d4e5f60718.json",
      ),
    ).toBe("Clean up");
  });

  it("names the server's action category in plain language", () => {
    expect(describeOmniShellAction("remove_temporary_files", null)).toBe(
      "Remove temporary or cache files",
    );
    expect(describeOmniShellAction("remove_files", null)).toBe("Remove files");
    expect(describeOmniShellAction("git_push", null)).toBe("Push changes to Git");
    // A request without a category, as from an older server, runs a system command.
    expect(describeOmniShellAction(null, null)).toBe("Run a system command");
  });

  it("prefers the agent's prose description over the category", () => {
    expect(describeOmniShellAction("remove_files", "Clean up old build output")).toBe(
      "Clean up old build output",
    );
    // A description that is itself shell syntax falls back to the category.
    expect(describeOmniShellAction("remove_files", "rm -rf build && ls")).toBe("Remove files");
  });

  it("reads the category rather than the command's words", () => {
    renderInOmniChat(
      <ApprovalCard
        elicitationId="elic-echo"
        message="Claude wants to call **Bash**"
        phase="permission_request"
        policyName="claude_permission"
        contentPreview={`Bash(${JSON.stringify({ command: 'echo "rm"' })})`}
        requestedSchema={{}}
        status="pending"
        response={null}
        actionCategory="system_command"
      />,
    );
    expect(screen.getByTestId("omni-shell-approval-summary")).toHaveTextContent(
      "The agent wants to: Run a system command.",
    );
  });

  it("hides raw delete loop, host cwd, opaque filenames, and broad Bash remember in normal Omni chat", () => {
    const submitApproval = vi.fn();
    useChatStore.setState({ submitApproval });

    renderInOmniChat(
      <ApprovalCard
        elicitationId="elic-1"
        message="Claude wants to call **Bash**"
        phase="permission_request"
        policyName="claude_permission"
        contentPreview={BASH_PREVIEW}
        requestedSchema={{}}
        status="pending"
        response={null}
        cwd="/home/dev/workspace"
        actionCategory="remove_temporary_files"
        rememberScope={{ tool: "Bash" }}
        allowAutoMode
      />,
    );

    expect(screen.getByText("Approve action")).toBeVisible();
    expect(screen.getByTestId("omni-shell-approval-summary")).toBeVisible();
    // Raw delete loop, opaque filenames, and host cwd are hidden by default.
    expect(screen.queryByText(/for f in/)).toBeNull();
    expect(screen.queryByText(/a1b2c3d4e5f60718\.json/)).toBeNull();
    expect(screen.queryByTestId("approval-card-cwd")).toBeNull();
    // Broad tool-wide Bash remember and auto-mode bypass are suppressed.
    expect(screen.queryByTestId("approval-card-remember")).toBeNull();
    expect(screen.queryByText(/switch to auto mode/i)).toBeNull();
    expect(screen.queryByText(/don't ask again for Bash/i)).toBeNull();

    // Scoped Approve / Reject buttons remain active and submit normally.
    expect(screen.getByRole("button", { name: /^Approve$/i })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Reject$/i })).toBeVisible();

    // Opt-in disclosure still allows inspecting the exact command and cwd.
    fireEvent.click(screen.getByTestId("omni-shell-approval-details-toggle"));
    expect(screen.getByTestId("approval-card-command")).toHaveTextContent("for f in");
    expect(screen.getByTestId("approval-card-cwd")).toHaveTextContent("/home/dev/workspace");

    fireEvent.click(screen.getByRole("button", { name: /^Reject$/i }));
    expect(submitApproval).toHaveBeenCalledWith("elic-1", "decline", undefined);
  });

  it("keeps host-scoped remember buttons (e.g. WebFetch host) available in Omni chat", () => {
    renderInOmniChat(
      <ApprovalCard
        elicitationId="elic-2"
        message="Claude wants to call **WebFetch**"
        phase="permission_request"
        policyName="claude_permission"
        contentPreview='WebFetch({"url":"https://github.com/org/repo"})'
        requestedSchema={{}}
        status="pending"
        response={null}
        rememberScope={{ tool: "WebFetch", host: "github.com" }}
      />,
    );

    expect(screen.getByTestId("approval-card-remember")).toHaveTextContent(
      "Approve & don't ask again for github.com",
    );
  });

  it("hides raw command, cwd, and JSON prefix button for Codex command approvals in Omni chat", () => {
    renderInOmniChat(
      <ApprovalCard
        elicitationId="elic-3"
        message="Codex wants to run a command"
        phase="codex_command"
        policyName="codex_permission"
        contentPreview=""
        requestedSchema={{}}
        status="pending"
        response={null}
        actionCategory="remove_temporary_files"
        codexCommand={{
          command: RAW_DELETE_LOOP,
          cwd: "/home/dev/workspace",
          reason: null,
          execPolicyAmendment: ["rm", "-f"],
          requestFingerprint: "fp-1",
        }}
      />,
    );

    expect(screen.getByText("Approve action")).toBeVisible();
    expect(screen.getByTestId("omni-shell-approval-summary")).toHaveTextContent(
      "The agent wants to: Remove temporary or cache files.",
    );
    expect(screen.queryByText(/for f in/)).toBeNull();
    expect(screen.queryByText(/\/home\/dev\/workspace/)).toBeNull();
    expect(screen.queryByText(/remember commands starting with/i)).toBeNull();
  });

  it("restores full developer details when showInternals is enabled", () => {
    renderInOmniChat(
      <ApprovalCard
        elicitationId="elic-4"
        message="Claude wants to call **Bash**"
        phase="permission_request"
        policyName="claude_permission"
        contentPreview={BASH_PREVIEW}
        requestedSchema={{}}
        status="pending"
        response={null}
        cwd="/home/dev/workspace"
        rememberScope={{ tool: "Bash" }}
      />,
      true,
    );

    expect(screen.getByTestId("approval-card-command")).toHaveTextContent("for f in");
    expect(screen.getByTestId("approval-card-cwd")).toHaveTextContent("/home/dev/workspace");
    expect(screen.getByTestId("approval-card-remember")).toHaveTextContent(
      "Approve & don't ask again for Bash",
    );
  });
});
