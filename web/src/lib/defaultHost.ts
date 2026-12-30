import type { Host, HostLoadSample } from "@/hooks/useHosts";

const HOST_NAME_COLLATOR = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });

// Mirrors the server's placement (omnigent/server/host_placement.py), so a new chat and a
// ticket worker agree on which host is busiest.
const MEMORY_PRESSURE_FRACTION = 0.1;
const MEMORY_PRESSURE_PENALTY = 1;
const OVERLOADED_LOAD_SCORE = 2;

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
 * Load per CPU, plus a penalty when memory is short, as the server ranks it; `null` when the
 * host hasn't reported a usable sample.
 */
export function hostLoadScore(load: HostLoadSample | null | undefined): number | null {
  if (!load || load.load1 == null || !Number.isFinite(load.load1)) return null;
  if (!load.cpu_count || load.cpu_count <= 0) return null;
  let score = load.load1 / load.cpu_count;
  if (
    load.mem_total_bytes &&
    load.mem_available_bytes != null &&
    load.mem_available_bytes < MEMORY_PRESSURE_FRACTION * load.mem_total_bytes
  ) {
    score += MEMORY_PRESSURE_PENALTY;
  }
  return score;
}

/**
 * The online host a picker should default to. A host on the server's commit comes first,
 * since an older host may lack what this server's UI offers. Then the least loaded: an
 * overloaded host ranks last, a host with no fresh load sample after the measured ones, and
 * a host with a fresh sample ranks by load per CPU. Ties go by name, then id, because the
 * server lists hosts by latest heartbeat, which reshuffles every few seconds.
 *
 * With a `harness`, a host that reports it unavailable is never picked, as the server's launch
 * check decides it; a host that hasn't reported it stays eligible.
 */
export function defaultOnlineHost<
  T extends Pick<Host, "host_id" | "name" | "status"> &
    Partial<Pick<Host, "on_server_build" | "load" | "configured_harnesses">>,
>(hosts: readonly T[], harness: string | null = null): T | undefined {
  let best: T | undefined;
  for (const host of hosts) {
    if (host.status !== "online") continue;
    if (harness !== null && reportsHarnessUnavailable(host, harness)) continue;
    if (best === undefined || precedes(host, best)) best = host;
  }
  return best;
}

// Mirrors harness_launch_availability: a sign-in or unresponsive-CLI report is advisory, so
// the launch can still work, except that Claude cannot run signed out.
const SIGN_IN_REQUIRED_HARNESSES = new Set(["claude-native", "native-claude"]);

function reportsHarnessUnavailable(
  host: Partial<Pick<Host, "configured_harnesses">>,
  harness: string,
): boolean {
  const value = host.configured_harnesses?.[harness];
  if (value === undefined || value === null || value === true) return false;
  if (value === false) return true;
  if (value === "cli-unresponsive") return false;
  if (value === "needs-auth") return SIGN_IN_REQUIRED_HARNESSES.has(harness);
  return true;
}

function precedes(
  host: Pick<Host, "host_id" | "name"> & Partial<Pick<Host, "on_server_build" | "load">>,
  other: Pick<Host, "host_id" | "name"> & Partial<Pick<Host, "on_server_build" | "load">>,
): boolean {
  const onBuild = host.on_server_build === true;
  if (onBuild !== (other.on_server_build === true)) return onBuild;
  const score = hostLoadScore(host.load);
  const otherScore = hostLoadScore(other.load);
  const overloaded = score !== null && score >= OVERLOADED_LOAD_SCORE;
  const otherOverloaded = otherScore !== null && otherScore >= OVERLOADED_LOAD_SCORE;
  if (overloaded !== otherOverloaded) return !overloaded;
  const rank = score ?? Infinity;
  const otherRank = otherScore ?? Infinity;
  if (rank !== otherRank) return rank < otherRank;
  const byName = HOST_NAME_COLLATOR.compare(host.name, other.name);
  return byName < 0 || (byName === 0 && host.host_id < other.host_id);
}
