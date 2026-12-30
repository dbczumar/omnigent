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

  describe("by load", () => {
    const cpu = (load1: number, cpus = 4) => ({ load1, cpu_count: cpus });

    it("prefers the less loaded host over name order", () => {
      const hosts = [
        { ...host("h_a", "alpha"), load: cpu(3.6) },
        { ...host("h_z", "zulu"), load: cpu(0.4) },
      ];
      expect(defaultOnlineHost(hosts)?.host_id).toBe("h_z");
      expect(defaultOnlineHost([...hosts].reverse())?.host_id).toBe("h_z");
    });

    it("compares load per CPU, not raw load", () => {
      expect(
        defaultOnlineHost([
          { ...host("h_a", "alpha"), load: cpu(2, 2) },
          { ...host("h_b", "bravo"), load: cpu(4, 16) },
        ])?.host_id,
      ).toBe("h_b");
    });

    it("ranks an overloaded host last even when it sorts first by name", () => {
      const hosts = [
        { ...host("h_a", "alpha"), load: cpu(9, 4) },
        { ...host("h_z", "zulu"), load: cpu(1.5, 4) },
      ];
      expect(defaultOnlineHost(hosts)?.host_id).toBe("h_z");
      // Still usable when it is the only host.
      expect(defaultOnlineHost([hosts[0]])?.host_id).toBe("h_a");
    });

    it("adds a memory-pressure penalty that can make a host overloaded", () => {
      const lowMemory = {
        load1: 0.5,
        cpu_count: 4,
        mem_total_bytes: 100,
        mem_available_bytes: 5,
      };
      const hosts = [
        { ...host("h_a", "alpha"), load: lowMemory },
        { ...host("h_z", "zulu"), load: cpu(1.5) },
      ];
      expect(defaultOnlineHost(hosts)?.host_id).toBe("h_z");
    });

    it("ranks a host with no fresh load sample after the measured ones", () => {
      const hosts = [
        { ...host("h_a", "alpha"), load: null },
        { ...host("h_z", "zulu"), load: cpu(3.9) },
      ];
      expect(defaultOnlineHost(hosts)?.host_id).toBe("h_z");
    });

    it("keeps the server's build ahead of load", () => {
      expect(
        defaultOnlineHost([
          { ...host("h_a", "alpha"), on_server_build: false, load: cpu(0.1) },
          { ...host("h_z", "zulu"), on_server_build: true, load: cpu(3.5) },
        ])?.host_id,
      ).toBe("h_z");
    });

    it("falls back to name and id when loads tie", () => {
      expect(
        defaultOnlineHost([
          { ...host("h_z", "beta"), load: cpu(1) },
          { ...host("h_a", "alpha"), load: cpu(1) },
        ])?.host_id,
      ).toBe("h_a");
    });

    it("never picks a host that explicitly reports the harness unavailable", () => {
      const hosts = [
        {
          ...host("h_a", "alpha"),
          configured_harnesses: { "claude-native": "needs-auth" },
          load: cpu(0.1),
        },
        {
          ...host("h_b", "bravo"),
          configured_harnesses: { "claude-native": false },
          load: cpu(0.1),
        },
        { ...host("h_z", "zulu"), configured_harnesses: { "claude-native": true }, load: cpu(3) },
      ];
      expect(defaultOnlineHost(hosts, "claude-native")?.host_id).toBe("h_z");
      expect(defaultOnlineHost(hosts)?.host_id).toBe("h_a");
    });

    it("keeps a host whose sign-in is advisory for this harness eligible", () => {
      const hosts = [
        { ...host("h_a", "alpha"), configured_harnesses: { "codex-native": "needs-auth" } },
        { ...host("h_b", "bravo"), configured_harnesses: { "codex-native": "cli-unresponsive" } },
      ];
      expect(defaultOnlineHost(hosts, "codex-native")?.host_id).toBe("h_a");
    });

    it("keeps a host that has not reported the harness eligible", () => {
      const hosts = [
        { ...host("h_a", "alpha"), configured_harnesses: null },
        { ...host("h_b", "bravo"), configured_harnesses: { "codex-native": true } },
      ];
      expect(defaultOnlineHost(hosts, "claude-native")?.host_id).toBe("h_a");
    });

    it("has no default when every online host explicitly reports the harness unavailable", () => {
      expect(
        defaultOnlineHost(
          [{ ...host("h_a", "alpha"), configured_harnesses: { "claude-native": "needs-auth" } }],
          "claude-native",
        ),
      ).toBeUndefined();
    });
  });

  it("has no default when nothing is online", () => {
    expect(defaultOnlineHost([host("h_1", "host1", "offline")])).toBeUndefined();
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
