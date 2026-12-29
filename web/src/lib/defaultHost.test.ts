import { describe, expect, it } from "vitest";

import { defaultOnlineHost } from "./defaultHost";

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

  it("has no default when nothing is online", () => {
    expect(defaultOnlineHost([host("h_1", "host1", "offline")])).toBeUndefined();
  });
});
