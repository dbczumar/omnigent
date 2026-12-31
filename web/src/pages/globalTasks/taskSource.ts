import { TRIGGER_SOURCES, triggerServiceName } from "@/components/scheduled/triggerTemplates";
import type { GlobalTask, GlobalTaskSource, TaskSourceKind } from "@/lib/globalTasksApi";
import { sourceKindName } from "@/pages/globalTasks/TaskSourceMark";

const VIA_LABEL_KEY = "source";
const VIA_LINK_LABEL_KEY = "source_link";
const VIA_PREFIX = /^via\s+/i;
const SCHEDULE_SERVICE = "Schedule";

/** The kind an older task's "via <service>" label names, or null when no kind matches it. */
function kindOfService(service: string): TaskSourceKind | null {
  if (service === SCHEDULE_SERVICE) return "schedule";
  const watched = TRIGGER_SOURCES.find((source) => triggerServiceName(source) === service);
  return watched ?? null;
}

/**
 * The source an older task records only as a "via <service> · <automation>" label, read as
 * the same kind of source a new task records. Null when the label names no kind this app
 * knows; a source is never guessed.
 */
export function viaLabelSource(task: GlobalTask): GlobalTaskSource | null {
  const labels = task.labels ?? [];
  const value = (key: string) => labels.find((label) => label.key === key)?.value?.trim() || null;
  const via = value(VIA_LABEL_KEY);
  if (via === null || !VIA_PREFIX.test(via)) return null;
  const service = via.replace(VIA_PREFIX, "").split(" · ", 1)[0].trim();
  const kind = kindOfService(service);
  if (kind === null) return null;
  const link = value(VIA_LINK_LABEL_KEY);
  // Only web links open from a row; any other scheme stays unlinked.
  const url = link !== null && /^https?:\/\//i.test(link) ? link : null;
  return {
    kind,
    name: sourceKindName(kind),
    where: null,
    who: null,
    when: null,
    url,
    quote: null,
    automation: null,
  };
}

/**
 * The source a task row and the Source filter show: the task's `source` when it has one, else
 * the source its older "via" label records, else null.
 */
export function rowSourceOf(task: GlobalTask): GlobalTaskSource | null {
  return task.source ?? viaLabelSource(task);
}
