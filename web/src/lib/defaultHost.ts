import type { Host } from "@/hooks/useHosts";

const HOST_NAME_COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/**
 * The online host a picker should default to. The server lists hosts by latest
 * heartbeat, which reshuffles every few seconds, so "the first online host"
 * would flip between loads; this picks by name, then id, instead.
 */
export function defaultOnlineHost<T extends Pick<Host, "host_id" | "name" | "status">>(
  hosts: readonly T[],
): T | undefined {
  let best: T | undefined;
  for (const host of hosts) {
    if (host.status !== "online") continue;
    const byName = best ? HOST_NAME_COLLATOR.compare(host.name, best.name) : -1;
    if (byName < 0 || (byName === 0 && host.host_id < best!.host_id)) best = host;
  }
  return best;
}
