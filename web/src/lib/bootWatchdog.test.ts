import { readFileSync } from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The watchdog is an inline classic script in index.html that runs before the app
// bundle. The test runs that exact text, with window, location and fetch injected.
const indexHtml = readFileSync(path.resolve(__dirname, "../../index.html"), "utf8");
const STATE_KEY = "omnigent:boot-watchdog";
const UPDATING_TEXT = "Omnigent is updating. This page will reload when it's ready.";
const BOOT_TEXT = "Loading Omnigent…";

function watchdogSource(): string {
  const match = /<script data-boot-watchdog>([\s\S]*?)<\/script>/.exec(indexHtml);
  if (!match) throw new Error("index.html has no data-boot-watchdog script");
  return match[1];
}

function bootEl(): HTMLElement {
  const el = document.getElementById("boot-loading");
  if (!el) throw new Error("boot-loading is not in the DOM");
  return el;
}

function appRequestError(src: string) {
  const script = document.createElement("script");
  script.src = src;
  document.body.appendChild(script);
  script.dispatchEvent(new Event("error"));
  script.remove();
}

function runWatchdog(options: { basePath?: string } = {}) {
  const reload = vi.fn();
  const fetchMock = vi.fn(async () => ({ status: 200 }));
  // Forward listeners to the real window so element error events and
  // dispatched vite:preloadError events reach the watchdog.
  const fakeWindow = {
    __OMNIGENT_BASE_PATH__: options.basePath,
    location: { href: window.location.href, origin: window.location.origin, reload },
    addEventListener: window.addEventListener.bind(window),
    removeEventListener: window.removeEventListener.bind(window),
  };
  new Function(
    "window",
    "document",
    "sessionStorage",
    "fetch",
    "MutationObserver",
    watchdogSource(),
  )(fakeWindow, document, sessionStorage, fetchMock, MutationObserver);
  return { reload, fetchMock };
}

describe("boot watchdog (index.html)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    document.documentElement.classList.remove("quiet-boot");
    sessionStorage.clear();
    document.body.innerHTML = `<div id="root"><div id="boot-loading" role="status" aria-busy="true"><span aria-hidden="true"></span>${BOOT_TEXT}</div></div>`;
  });

  afterEach(async () => {
    // Mount, so any watchdog left from this test removes its listeners and observer.
    document.body.innerHTML = '<div id="root"></div>';
    await Promise.resolve();
    vi.clearAllTimers();
    vi.useRealTimers();
    sessionStorage.clear();
    document.documentElement.classList.remove("quiet-boot");
  });

  it("reloads once /health answers after an app-origin module request fails", async () => {
    const { reload, fetchMock } = runWatchdog();

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(10);

    expect(bootEl().textContent).toBe(UPDATING_TEXT);
    expect(fetchMock).toHaveBeenCalledWith(
      "/health",
      expect.objectContaining({ cache: "no-store" }),
    );
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("polls the base-path health route when the app is served under a prefix", async () => {
    const { reload, fetchMock } = runWatchdog({ basePath: "/proxy/6767/" });

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(10);

    expect(fetchMock).toHaveBeenCalledWith(
      "/proxy/6767/health",
      expect.objectContaining({ cache: "no-store" }),
    );
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not reload or poll when the app mounts without any failure", async () => {
    const { reload, fetchMock } = runWatchdog();

    document.getElementById("root")!.innerHTML = "<main>app</main>";
    await vi.advanceTimersByTimeAsync(30_000);

    expect(reload).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(STATE_KEY)).toBeNull();
  });

  it("ignores later request failures once the app has mounted", async () => {
    const { reload, fetchMock } = runWatchdog();

    document.getElementById("root")!.innerHTML = "<main>app</main>";
    await vi.advanceTimersByTimeAsync(0);
    appRequestError("/assets/lazy-route-chunk.js");
    await vi.advanceTimersByTimeAsync(30_000);

    expect(reload).not.toHaveBeenCalled();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("treats a boot that is still pending after 15 seconds as a failure", async () => {
    const { reload, fetchMock } = runWatchdog();

    await vi.advanceTimersByTimeAsync(14_999);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(bootEl().textContent).toBe(BOOT_TEXT);

    await vi.advanceTimersByTimeAsync(10);
    expect(bootEl().textContent).toBe(UPDATING_TEXT);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("starts the same recovery for Vite's vite:preloadError event", async () => {
    const { reload } = runWatchdog();

    window.dispatchEvent(new Event("vite:preloadError"));
    await vi.advanceTimersByTimeAsync(10);

    expect(bootEl().textContent).toBe(UPDATING_TEXT);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("ignores failed requests to other origins", async () => {
    const { reload, fetchMock } = runWatchdog();

    appRequestError("https://cdn.example.test/library.js");
    await vi.advanceTimersByTimeAsync(10);

    expect(bootEl().textContent).toBe(BOOT_TEXT);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it("still retries in quiet-boot mode but shows no text", async () => {
    document.documentElement.classList.add("quiet-boot");
    const { reload } = runWatchdog();

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(10);

    expect(bootEl().textContent).toBe(BOOT_TEXT);
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("backs off between automatic reloads", async () => {
    sessionStorage.setItem(STATE_KEY, JSON.stringify({ n: 2, at: Date.now() }));
    const { reload } = runWatchdog();

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(7_999);
    expect(reload).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(JSON.parse(sessionStorage.getItem(STATE_KEY)!).n).toBe(3);
  });

  it("stops reloading after 10 attempts and offers a Reload button instead", async () => {
    sessionStorage.setItem(STATE_KEY, JSON.stringify({ n: 10, at: 0 }));
    const { reload, fetchMock } = runWatchdog();

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(60_000);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
    const button = bootEl().querySelector("button");
    expect(button?.textContent).toBe("Reload");

    button!.click();
    expect(sessionStorage.getItem(STATE_KEY)).toBeNull();
    expect(reload).toHaveBeenCalledTimes(1);
  });
  it("offers a Reload button when /health never answers", async () => {
    const { reload, fetchMock } = runWatchdog();
    fetchMock.mockImplementation(async () => ({ status: 503 }));

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(89_000);
    expect(bootEl().textContent).toBe(UPDATING_TEXT);

    await vi.advanceTimersByTimeAsync(4_000);
    expect(reload).not.toHaveBeenCalled();
    expect(bootEl().querySelector("button")?.textContent).toBe("Reload");
    const polls = fetchMock.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(fetchMock.mock.calls.length).toBe(polls);
  });

  it("marks the boot screen as no longer busy once it gives up", async () => {
    const { fetchMock } = runWatchdog();
    fetchMock.mockImplementation(async () => ({ status: 503 }));

    appRequestError("/assets/index-abc123.js");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(bootEl().getAttribute("aria-busy")).toBe("true");

    await vi.advanceTimersByTimeAsync(80_000);
    expect(bootEl().querySelector("button")?.textContent).toBe("Reload");
    expect(bootEl().getAttribute("aria-busy")).toBe("false");
  });

  it("ignores a failed icon link", async () => {
    const { reload, fetchMock } = runWatchdog();
    const link = document.createElement("link");
    link.rel = "icon";
    link.href = "/favicon.svg";
    document.head.appendChild(link);
    link.dispatchEvent(new Event("error"));
    link.remove();
    await vi.advanceTimersByTimeAsync(5_000);

    expect(fetchMock).not.toHaveBeenCalled();
    expect(reload).not.toHaveBeenCalled();
  });

  it("starts the stall timer only once the document has finished parsing", async () => {
    const readyState = vi.spyOn(document, "readyState", "get").mockReturnValue("loading");
    const { fetchMock } = runWatchdog();

    await vi.advanceTimersByTimeAsync(60_000);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(bootEl().textContent).toBe(BOOT_TEXT);

    readyState.mockReturnValue("interactive");
    document.dispatchEvent(new Event("DOMContentLoaded"));
    await vi.advanceTimersByTimeAsync(14_999);
    expect(fetchMock).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(10);
    expect(bootEl().textContent).toBe(UPDATING_TEXT);
    readyState.mockRestore();
  });
});
