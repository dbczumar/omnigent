import type { Host } from "@/hooks/useHosts";

const HOST_NAME_COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

/**
 * The online hosts a new session's default may land on: those that report the chosen
 * harness ready, so a host whose harness needs sign-in never takes the session. Only a
 * plain `true` counts. With no harness known, or when no online host can run it, every
 * online host stays eligible, as before.
 */
export function hostsThatCanRun<T extends Pick<Host, "status" | "configured_harnesses">>(
  hosts: readonly T[],
  harness: string | null,
): T[] {
  const online = hosts.filter((h) => h.status === "online");
  if (harness === null) return online;
  const capable = online.filter((h) => h.configured_harnesses?.[harness] === true);
  return capable.length > 0 ? capable : online;
}

/**
 * The online host a picker should default to. A host the deployment marks
 * `fallback_only` comes after every other online host, so it is picked only when
 * nothing else is online; the user can still choose it explicitly. Among hosts of
 * the same kind, one running the server's commit comes first, since an older host
 * may lack what this server's UI offers. The server lists hosts by latest heartbeat,
 * which reshuffles every few seconds, so "the first online host" would flip between
 * loads; remaining ties go by name, then id, instead.
 */
export function defaultOnlineHost<
  T extends Pick<Host, "host_id" | "name" | "status"> &
    Partial<Pick<Host, "on_server_build" | "fallback_only">>,
>(hosts: readonly T[]): T | undefined {
  let best: T | undefined;
  for (const host of hosts) {
    if (host.status !== "online") continue;
    if (best === undefined || precedes(host, best)) best = host;
  }
  return best;
}

function precedes(
  host: Pick<Host, "host_id" | "name" | "on_server_build" | "fallback_only">,
  other: Pick<Host, "host_id" | "name" | "on_server_build" | "fallback_only">,
): boolean {
  const fallback = host.fallback_only === true;
  if (fallback !== (other.fallback_only === true)) return !fallback;
  const onBuild = host.on_server_build === true;
  if (onBuild !== (other.on_server_build === true)) return onBuild;
  const byName = HOST_NAME_COLLATOR.compare(host.name, other.name);
  return byName < 0 || (byName === 0 && host.host_id < other.host_id);
}
