import type { Host } from "@/hooks/useHosts";

const HOST_NAME_COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/**
 * The online host a picker should default to: one running the server's commit
 * when there is one, since an older host may lack what this server's UI offers.
 * The server lists hosts by latest heartbeat, which reshuffles every few
 * seconds, so "the first online host" would flip between loads; ties go by
 * name, then id, instead.
 */
export function defaultOnlineHost<
  T extends Pick<Host, "host_id" | "name" | "status"> & Partial<Pick<Host, "on_server_build">>,
>(hosts: readonly T[]): T | undefined {
  let best: T | undefined;
  for (const host of hosts) {
    if (host.status !== "online") continue;
    if (best === undefined || precedes(host, best)) best = host;
  }
  return best;
}

function precedes(
  host: Pick<Host, "host_id" | "name" | "on_server_build">,
  other: Pick<Host, "host_id" | "name" | "on_server_build">,
): boolean {
  const onBuild = host.on_server_build === true;
  if (onBuild !== (other.on_server_build === true)) return onBuild;
  const byName = HOST_NAME_COLLATOR.compare(host.name, other.name);
  return byName < 0 || (byName === 0 && host.host_id < other.host_id);
}
