import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderFactoryFenceCard } from "./factoryFenceCards";

const AGENT = "a".repeat(32);
const SAVE = "b".repeat(32);

function response(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    statusText: "",
    headers: new Headers(),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const PENDING = {
  id: SAVE,
  name: "release-checklist",
  action: "save",
  description: "Steps before tagging a release",
  instructions: "1. Changelog updated.\n",
  files: ["notes.md"],
  removed_files: ["old.md"],
};

// Renders through the chat's fence renderer, so the block the agent writes is what shows the card.
function renderBlock() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const card = renderFactoryFenceCard(
    "omni-skill-save",
    JSON.stringify({ agent: AGENT, save: SAVE }),
    <pre>raw block</pre>,
  );
  return render(<QueryClientProvider client={client}>{card}</QueryClientProvider>);
}

describe("SkillSaveCard", () => {
  it("shows the waiting skill and saves it for everyone on the person's click", async () => {
    fetchMock.mockResolvedValueOnce(response(PENDING));
    renderBlock();
    expect(await screen.findByText("release-checklist")).toBeTruthy();
    expect(screen.getByText("Save this skill for everyone on the agent?")).toBeTruthy();
    expect(screen.getByText("Steps before tagging a release")).toBeTruthy();
    expect(screen.getByText("Files: notes.md, old.md (removed)")).toBeTruthy();
    expect(screen.queryByText("raw block")).toBeNull();
    for (const name of ["Save for everyone", "Discard"]) {
      expect(screen.getByRole("button", { name })).toHaveClass("max-md:h-11");
    }
    expect(String(fetchMock.mock.calls[0][0])).toContain(
      `/v1/omni-agents/${AGENT}/skill-saves/${SAVE}`,
    );
    fetchMock.mockResolvedValueOnce(response({ status: "saved", name: "release-checklist" }));
    fireEvent.click(screen.getByRole("button", { name: "Save for everyone" }));
    expect((await screen.findByRole("status")).textContent).toBe("Skill saved for everyone");
    // Answered, the heading says what happened instead of still asking.
    expect(screen.queryByText("Save this skill for everyone on the agent?")).toBeNull();
    const [url, init] = fetchMock.mock.calls[1];
    expect(String(url)).toContain(`/v1/omni-agents/${AGENT}/skill-saves/${SAVE}`);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ choice: "everyone" });
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
  });

  it("shows the sentence once when the description repeats the body", async () => {
    const sentence = "Check the changelog before tagging a release.";
    fetchMock.mockResolvedValueOnce(
      response({ ...PENDING, description: sentence, instructions: `${sentence}\n` }),
    );
    renderBlock();
    // Only the mono preview: the plain line would say the same thing twice.
    const shown = await screen.findAllByText(sentence);
    expect(shown).toHaveLength(1);
    expect(shown[0].tagName).toBe("PRE");
  });

  it("keeps a description that differs from the body above the preview", async () => {
    fetchMock.mockResolvedValueOnce(response(PENDING));
    renderBlock();
    expect((await screen.findByText("Steps before tagging a release")).tagName).toBe("P");
    expect(screen.getByText("1. Changelog updated.").tagName).toBe("PRE");
  });

  it("discards it", async () => {
    fetchMock.mockResolvedValueOnce(response(PENDING));
    renderBlock();
    await screen.findByText("release-checklist");
    fetchMock.mockResolvedValueOnce(response({ status: "discarded" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect((await screen.findByRole("status")).textContent).toBe("Skill not saved");
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ choice: "discard" });
  });

  it("asks to delete a skill the agent wants removed", async () => {
    fetchMock.mockResolvedValueOnce(
      response({
        ...PENDING,
        action: "delete",
        description: null,
        instructions: null,
        files: [],
        removed_files: [],
      }),
    );
    renderBlock();
    expect(await screen.findByText("Delete this skill for everyone on the agent?")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep it" })).toBeTruthy();
    fetchMock.mockResolvedValueOnce(response({ status: "deleted" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete for everyone" }));
    expect((await screen.findByRole("status")).textContent).toBe("Skill deleted for everyone");
    expect(screen.queryByText("Delete this skill for everyone on the agent?")).toBeNull();
  });

  it("says why the person may not share it", async () => {
    fetchMock.mockResolvedValueOnce(response(PENDING));
    renderBlock();
    await screen.findByText("release-checklist");
    const why = "Only an Editor of this agent can save a skill for everyone";
    fetchMock.mockResolvedValueOnce(response({ error: { code: "forbidden", message: why } }, 403));
    fireEvent.click(screen.getByRole("button", { name: "Save for everyone" }));
    expect((await screen.findByRole("alert")).textContent).toBe(why);
    expect(screen.getByRole("button", { name: "Save for everyone" })).toBeTruthy();
  });

  it("stops offering the choice once it was answered elsewhere", async () => {
    fetchMock.mockResolvedValueOnce(response(PENDING));
    renderBlock();
    await screen.findByText("release-checklist");
    fetchMock.mockResolvedValueOnce(
      response({ error: { code: "not_found", message: "Save not found" } }, 404),
    );
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(await screen.findByText("No longer waiting")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    ["save", "saved", "Skill saved for everyone"],
    ["delete", "deleted", "Skill deleted for everyone"],
    ["save", "discarded", "Skill not saved"],
    ["delete", "discarded", "Skill kept"],
  ])("still shows a %s answered %s after a reload", async (action, status, label) => {
    fetchMock.mockResolvedValueOnce(
      response({
        id: SAVE,
        name: "release-checklist",
        action,
        description: null,
        instructions: null,
        files: [],
        removed_files: [],
        status,
      }),
    );
    renderBlock();
    expect((await screen.findByRole("status")).textContent).toBe(label);
    expect(screen.getByText("release-checklist")).toBeTruthy();
    expect(screen.queryByText("No longer waiting.")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("offers no choice once the save isn't waiting, or isn't the viewer's", async () => {
    fetchMock.mockResolvedValueOnce(
      response({ error: { code: "not_found", message: "Save not found" } }, 404),
    );
    renderBlock();
    expect(await screen.findByText("No longer waiting")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
