import { describe, expect, it } from "vitest";
import { bashCommandOf } from "@/lib/approvalSubject";
import { omniApprovalFor, type OmniApprovalRequest } from "./OmniApprovalCard";

const BASH = bashCommandOf(`Bash(${JSON.stringify({ command: "ls", description: "List" })})`);
const CODEX = { command: "git push", cwd: "/w", reason: "Publish the branch" };

function request(overrides: Partial<OmniApprovalRequest> = {}): OmniApprovalRequest {
  return { hasOwnReview: false, shellCommand: null, ...overrides };
}

describe("omniApprovalFor", () => {
  it("leaves a developer view as it is", () => {
    const approval = omniApprovalFor(false, request({ shellCommand: BASH }), { tool: "Bash" });
    expect(approval.view).toBeNull();
    expect(approval.offersStandingGrants).toBe(true);
    expect(approval.rememberScope).toEqual({ tool: "Bash" });
  });

  it("summarizes a Bash call with the server's category in a normal Omni chat", () => {
    const approval = omniApprovalFor(
      true,
      request({ shellCommand: BASH, cwd: "/w", actionCategory: "system_command" }),
      { tool: "Bash" },
    );
    expect(approval.view).toEqual({
      kind: "shell",
      command: "ls",
      actionCategory: "system_command",
      description: "List",
      cwd: "/w",
      sandboxDisabled: false,
      commandTruncated: false,
    });
    expect(approval.offersStandingGrants).toBe(false);
    // A tool-wide grant is dropped; a host-scoped one stays.
    expect(approval.rememberScope).toBeNull();
    expect(
      omniApprovalFor(true, request(), { tool: "WebFetch", host: "example.com" }).rememberScope,
    ).toEqual({ tool: "WebFetch", host: "example.com" });
  });

  it("prefers a Codex command over the preview's Bash call", () => {
    const approval = omniApprovalFor(
      true,
      request({ shellCommand: BASH, codexCommand: CODEX, actionCategory: "git_push" }),
      null,
    );
    expect(approval.view).toMatchObject({
      command: "git push",
      description: "Publish the branch",
      cwd: "/w",
      actionCategory: "git_push",
    });
  });

  it("keeps a request's own review, and has no body for a request that isn't a command", () => {
    expect(
      omniApprovalFor(true, request({ hasOwnReview: true, shellCommand: BASH }), null).view,
    ).toBeNull();
    expect(omniApprovalFor(true, request(), null).view).toBeNull();
  });
});
