// The skill-save card: loads the change by id, answers with the person's choice, and says what
// happened.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import { type SkillSaveApi, type SkillSaveDetail, SkillSaveCard } from "./SkillSaveCard";

afterEach(cleanup);

const FENCE = { agentId: "agent_1", saveId: "save_1" };

const SAVE: SkillSaveDetail = {
  name: "release-notes",
  description: "Writes release notes",
  instructions: "Summarize merged PRs into bullets.",
  action: "save",
  files: ["SKILL.md"],
  removed_files: [],
};

function renderCard(api: SkillSaveApi) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SkillSaveCard fence={FENCE} api={api} />
    </QueryClientProvider>,
  );
}

describe("SkillSaveCard", () => {
  it("asks the person to save, with a 44px phone target on each choice", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => SAVE),
      answer: vi.fn(),
    };
    renderCard(api);
    expect(await screen.findByText("Save this skill for everyone on the agent?")).toBeTruthy();
    const save = await screen.findByRole("button", { name: "Save for everyone" });
    expect(save.className).toContain("min-h-[44px]");
    expect(screen.getByRole("button", { name: "Discard" }).className).toContain("min-h-[44px]");
  });

  it("answers with the choice and shows the outcome", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => SAVE),
      answer: vi.fn(async () => ({ status: "saved" as const })),
    };
    renderCard(api);
    fireEvent.click(await screen.findByRole("button", { name: "Save for everyone" }));
    await waitFor(() => expect(screen.getByText("Skill saved for everyone")).toBeTruthy());
    expect(api.answer).toHaveBeenCalledWith("agent_1", "save_1", "everyone");
  });

  it("says why when the change is refused", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => SAVE),
      answer: vi.fn(async () => {
        throw new ApiError("Not yours to share.", 403, null);
      }),
    };
    renderCard(api);
    fireEvent.click(await screen.findByRole("button", { name: "Save for everyone" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Not yours to share.");
  });

  it("says it is no longer waiting when the change can't be loaded", async () => {
    const api: SkillSaveApi = {
      load: vi.fn(async () => {
        throw new ApiError("gone", 404, null);
      }),
      answer: vi.fn(),
    };
    renderCard(api);
    expect(await screen.findByText("No longer waiting")).toBeTruthy();
  });
});
