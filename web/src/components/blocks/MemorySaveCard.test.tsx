import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MemorySaveCard } from "./MemorySaveCard";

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

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemorySaveCard fence={{ kind: "memory-save", agentId: AGENT, saveId: SAVE }} />
    </QueryClientProvider>,
  );
}

describe("MemorySaveCard", () => {
  it("shows the waiting fact and saves it for everyone on the person's click", async () => {
    fetchMock.mockResolvedValueOnce(
      response({ id: SAVE, path: "/project/facts/ci", text: "CI runs on the large pool." }),
    );
    renderCard();
    expect(await screen.findByText("CI runs on the large pool.")).toBeTruthy();
    expect(screen.getByText("/project/facts/ci")).toBeTruthy();
    fetchMock.mockResolvedValueOnce(
      response({ id: SAVE, choice: "everyone", path: "/project/facts/ci" }),
    );
    fireEvent.click(screen.getByRole("button", { name: "Save for everyone" }));
    expect((await screen.findByRole("status")).textContent).toBe("Saved for everyone");
    const [url, init] = fetchMock.mock.calls[1];
    expect(String(url)).toContain(`/v1/projects/${AGENT}/memory/saves/${SAVE}`);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ choice: "everyone" });
    expect(screen.queryByRole("button", { name: "Keep it mine" })).toBeNull();
  });

  it("keeps it in the person's own memory", async () => {
    fetchMock.mockResolvedValueOnce(
      response({ id: SAVE, path: "/project/x", text: "Likes bullets." }),
    );
    renderCard();
    await screen.findByText("Likes bullets.");
    fetchMock.mockResolvedValueOnce(response({ id: SAVE, choice: "mine", path: "/agents/a/x" }));
    fireEvent.click(screen.getByRole("button", { name: "Keep it mine" }));
    expect((await screen.findByRole("status")).textContent).toBe("Kept in your own memory");
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ choice: "mine" });
  });

  it("offers no choice once the save isn't waiting, or isn't the viewer's", async () => {
    fetchMock.mockResolvedValueOnce(
      response({ error: { code: "not_found", message: "Memory save not found" } }, 404),
    );
    renderCard();
    expect(await screen.findByText("No longer waiting.")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
