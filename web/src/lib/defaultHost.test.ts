import { describe, expect, it } from "vitest";

import { defaultOnlineHost, hostsThatCanRun } from "./defaultHost";

const host = (host_id: string, name: string, status: "online" | "offline" = "online") => ({
  host_id,
  name,
  status,
});

describe("defaultOnlineHost", () => {
  it("picks the same host whatever order the server lists them in", () => {
    const hosts = [host("h_b", "host4"), host("h_a", "host3"), host("h_c", "vm")];
    const picks = [hosts, [...hosts].reverse(), [hosts[2], hosts[0], hosts[1]]].map(
      (order) => defaultOnlineHost(order)?.host_id,
    );
    expect(picks).toEqual(["h_a", "h_a", "h_a"]);
  });

  it("skips offline hosts and compares numbers in names by value", () => {
    expect(
      defaultOnlineHost([
        host("h_1", "host1", "offline"),
        host("h_10", "host10"),
        host("h_9", "host9"),
      ])?.host_id,
    ).toBe("h_9");
  });

  it("breaks a name tie by host id", () => {
    expect(defaultOnlineHost([host("h_z", "Laptop"), host("h_a", "laptop")])?.host_id).toBe("h_a");
  });

  it("prefers an online host on the server's commit over the name order", () => {
    const hosts = [
      { ...host("h_a", "alpha"), on_server_build: false },
      { ...host("h_m", "mid"), on_server_build: null },
      { ...host("h_z", "zulu"), on_server_build: true },
      { ...host("h_y", "yankee", "offline"), on_server_build: true },
    ];
    expect(defaultOnlineHost(hosts)?.host_id).toBe("h_z");
    expect(defaultOnlineHost([...hosts].reverse())?.host_id).toBe("h_z");
  });

  it("orders hosts on the server's commit by name, and falls back to it when none is", () => {
    expect(
      defaultOnlineHost([
        { ...host("h_b", "host2"), on_server_build: true },
        { ...host("h_a", "host1"), on_server_build: true },
      ])?.host_id,
    ).toBe("h_a");
    expect(
      defaultOnlineHost([
        { ...host("h_b", "host2"), on_server_build: false },
        { ...host("h_a", "host1") },
      ])?.host_id,
    ).toBe("h_a");
  });

  it("has no default when nothing is online", () => {
    expect(defaultOnlineHost([host("h_1", "host1", "offline")])).toBeUndefined();
  });

  it("picks a fallback-only host only when no other host is online", () => {
    const marked = { ...host("h_a", "alpha"), fallback_only: true };
    const team = { ...host("h_z", "zulu"), fallback_only: false };
    const hosts = [marked, team];
    expect(defaultOnlineHost(hosts)?.host_id).toBe("h_z");
    expect(defaultOnlineHost([...hosts].reverse())?.host_id).toBe("h_z");
    expect(defaultOnlineHost([marked])?.host_id).toBe("h_a");
  });

  it("ranks an unmarked host ahead of a marked one even when the marked one is on the server's commit", () => {
    const marked = { ...host("h_a", "alpha"), fallback_only: true, on_server_build: true };
    const team = { ...host("h_z", "zulu"), on_server_build: false };
    expect(defaultOnlineHost([marked, team])?.host_id).toBe("h_z");
  });

  it("never picks a marked offline host, and keeps the server-commit order within unmarked hosts", () => {
    const hosts = [
      { ...host("h_off", "alpha", "offline"), fallback_only: false },
      { ...host("h_marked_off", "echo", "offline"), fallback_only: true },
      { ...host("h_b", "bravo"), fallback_only: true },
      { ...host("h_c", "charlie"), fallback_only: false, on_server_build: false },
      { ...host("h_d", "delta"), fallback_only: false, on_server_build: true },
    ];
    expect(defaultOnlineHost(hosts)?.host_id).toBe("h_d");
  });
});

describe("hostsThatCanRun", () => {
  const withHarnesses = (
    host_id: string,
    configured_harnesses: Record<string, boolean | string> | null,
    status: "online" | "offline" = "online",
  ) => ({ ...host(host_id, host_id, status), configured_harnesses });

  it("keeps only online hosts that report the harness ready", () => {
    const hosts = [
      withHarnesses("needs-auth", { "codex-native": "needs-auth" }),
      withHarnesses("ready", { "codex-native": true }),
      withHarnesses("unreported", null),
      withHarnesses("off", { "codex-native": true }, "offline"),
    ];
    expect(hostsThatCanRun(hosts, "codex-native").map((h) => h.host_id)).toEqual(["ready"]);
  });

  it("keeps every online host when the harness is unknown or no online host can run it", () => {
    const hosts = [withHarnesses("a", { "codex-native": false }), withHarnesses("b", null)];
    expect(hostsThatCanRun(hosts, null).map((h) => h.host_id)).toEqual(["a", "b"]);
    expect(hostsThatCanRun(hosts, "codex-native").map((h) => h.host_id)).toEqual(["a", "b"]);
  });
});

describe("hostsThatCanRun", () => {
  const withHarnesses = (
    host_id: string,
    configured_harnesses: Record<string, boolean | string> | null,
    status: "online" | "offline" = "online",
  ) => ({ ...host(host_id, host_id, status), configured_harnesses });

  it("keeps only online hosts that report the harness ready", () => {
    const hosts = [
      withHarnesses("needs-auth", { "codex-native": "needs-auth" }),
      withHarnesses("ready", { "codex-native": true }),
      withHarnesses("unreported", null),
      withHarnesses("off", { "codex-native": true }, "offline"),
    ];
    expect(hostsThatCanRun(hosts, "codex-native").map((h) => h.host_id)).toEqual(["ready"]);
  });

  it("keeps every online host when the harness is unknown or no online host can run it", () => {
    const hosts = [withHarnesses("a", { "codex-native": false }), withHarnesses("b", null)];
    expect(hostsThatCanRun(hosts, null).map((h) => h.host_id)).toEqual(["a", "b"]);
    expect(hostsThatCanRun(hosts, "codex-native").map((h) => h.host_id)).toEqual(["a", "b"]);
  });
});
