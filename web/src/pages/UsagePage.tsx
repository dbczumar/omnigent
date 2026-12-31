import { useDocumentTitle } from "@/lib/documentTitle";
import { useMemo, useState } from "react";
import { CalendarIcon, ChartNoAxesColumnIcon, Loader2Icon, TriangleAlertIcon } from "lucide-react";
import { useOmnigentAnalytics } from "@/lib/analytics";
import { PAGE_COLUMN_MAX_WIDTH, PAGE_COLUMN_PADDING, PageHeader } from "@/components/PageHeader";
import { type FilterTabOption, FilterTabs } from "@/components/FilterTabs";
import { PageScroll } from "@/components/PageScroll";
import { CostTimelineChart } from "@/components/usage/CostTimelineChart";
import { UsageBreakdownCharts } from "@/components/usage/UsageBreakdownCharts";
import { UsageSessionTable } from "@/components/usage/UsageSessionTable";
import { useUsageReport } from "@/hooks/useUsageReport";
import { formatSessionCostUsd } from "@/lib/formatCost";
import type { DailyCost, SessionUsage } from "@/lib/usageApi";

const USAGE_EMPTY_TEXT = "No usage in this date range";

type RangeKey = "7d" | "30d" | "90d" | "all" | "custom";

// One short label set so all five fit one row at 390px, on a phone and on desktop alike.
const RANGE_PRESETS: FilterTabOption<RangeKey>[] = [
  { value: "7d", label: "7d" },
  { value: "30d", label: "30d" },
  { value: "90d", label: "90d" },
  { value: "all", label: "All" },
  { value: "custom", label: "Custom" },
];

// A phone gets a 44px touch target at 16px, the size at which iOS doesn't zoom into the field.
const DATE_INPUT_CLASS =
  "rounded-md border border-border bg-background px-2 py-1 text-sm max-md:min-h-11 max-md:text-base";

function daysAgoIso(days: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() - days + 1);
  return d.toISOString().slice(0, 10);
}

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

function rangeToWindow(
  key: RangeKey,
  customStart: string,
  customEnd: string,
): { since: string | null; until: string | null } {
  switch (key) {
    case "7d":
      return { since: daysAgoIso(7), until: null };
    case "30d":
      return { since: daysAgoIso(30), until: null };
    case "90d":
      return { since: daysAgoIso(90), until: null };
    case "all":
      return { since: null, until: null };
    case "custom":
      return { since: customStart || null, until: customEnd || null };
  }
}

function filterDailyCosts(
  costs: DailyCost[],
  since: string | null,
  until: string | null,
): DailyCost[] {
  return costs.filter((d) => {
    if (since && d.day < since) return false;
    if (until && d.day > until) return false;
    return true;
  });
}

function filterSessions(
  sessions: SessionUsage[],
  since: string | null,
  until: string | null,
): SessionUsage[] {
  if (!since && !until) return sessions;
  const sinceEpoch = since ? new Date(since + "T00:00:00Z").getTime() / 1000 : 0;
  const untilEpoch = until ? new Date(until + "T23:59:59Z").getTime() / 1000 : Infinity;
  return sessions.filter((s) => s.updatedAt >= sinceEpoch && s.updatedAt <= untilEpoch);
}

export function UsagePage() {
  useDocumentTitle("Usage");
  const { data, isLoading, isError, refetch } = useUsageReport();
  const { trackClick } = useOmnigentAnalytics();

  const [rangeKey, setRangeKey] = useState<RangeKey>("30d");
  const [customStart, setCustomStart] = useState(() => daysAgoIso(30));
  const [customEnd, setCustomEnd] = useState(todayIso);

  const today = todayIso();
  const { since, until } = rangeToWindow(rangeKey, customStart, customEnd);

  const filteredCosts = useMemo(
    () => (data ? filterDailyCosts(data.dailyCosts, since, until) : []),
    [data, since, until],
  );

  const filteredSessions = useMemo(
    () => (data ? filterSessions(data.sessions, since, until) : []),
    [data, since, until],
  );

  const totalCost = useMemo(() => {
    const fromDaily = filteredCosts.reduce((sum, d) => sum + d.costUsd, 0);
    if (fromDaily > 0) return fromDaily;
    return filteredSessions.reduce((sum, s) => sum + s.costUsd, 0);
  }, [filteredCosts, filteredSessions]);

  // Nothing to chart: one short line in place of the cards, charts and table.
  const hasUsage = filteredSessions.length > 0 || filteredCosts.some((d) => d.costUsd > 0);

  return (
    <PageScroll
      maxWidthClassName={PAGE_COLUMN_MAX_WIDTH}
      className="[scrollbar-gutter:stable]"
      contentClassName={PAGE_COLUMN_PADDING}
    >
      <PageHeader title="Usage" subtitle="What your sessions have cost, by day and by session." />
      {/* Below the header, like the other pages' filters. */}
      <FilterTabs
        options={RANGE_PRESETS}
        value={rangeKey}
        onChange={(key) => {
          trackClick(`usage.range_${key}`, "button");
          setRangeKey(key);
        }}
        ariaLabel="Date range"
        testIdPrefix="usage-range"
        className="mb-6"
      />

      {rangeKey === "custom" && (
        <div className="mb-6 flex items-center gap-2 text-sm">
          <CalendarIcon className="h-4 w-4 text-muted-foreground" />
          <input
            type="date"
            value={customStart}
            max={customEnd < today ? customEnd : today}
            onChange={(e) => {
              const v = e.target.value;
              setCustomStart(v);
              if (v > customEnd) setCustomEnd(v);
            }}
            className={DATE_INPUT_CLASS}
          />
          <span className="text-muted-foreground">to</span>
          <input
            type="date"
            value={customEnd}
            min={customStart}
            max={today}
            onChange={(e) => {
              const v = e.target.value;
              setCustomEnd(v);
              if (v < customStart) setCustomStart(v);
            }}
            className={DATE_INPUT_CLASS}
          />
        </div>
      )}

      {isLoading && (
        <div className="flex h-64 items-center justify-center">
          <Loader2Icon className="h-5 w-5 animate-spin text-muted-foreground" />
        </div>
      )}

      {isError && (
        <div className="flex h-64 flex-col items-center justify-center gap-2 text-sm text-muted-foreground">
          <TriangleAlertIcon className="h-5 w-5" />
          <p>Failed to load usage data</p>
          <button
            type="button"
            className="text-primary underline"
            onClick={() => {
              trackClick("usage.retry", "button");
              void refetch();
            }}
          >
            Retry
          </button>
        </div>
      )}

      {data && !hasUsage && (
        <div
          data-testid="usage-empty"
          className="flex items-center justify-center gap-2 rounded-lg border border-border bg-card px-4 py-6 text-sm text-muted-foreground"
        >
          <ChartNoAxesColumnIcon className="h-4 w-4 shrink-0" aria-hidden />
          <p>{USAGE_EMPTY_TEXT}</p>
        </div>
      )}

      {data && hasUsage && (
        <div className="flex flex-col gap-8">
          <div className="rounded-lg border border-border bg-card p-4">
            <p className="text-xs text-muted-foreground">Total cost</p>
            <p className="mt-1 text-2xl font-semibold tabular-nums">
              {formatSessionCostUsd(totalCost)}
            </p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {filteredSessions.length} session{filteredSessions.length !== 1 && "s"}
            </p>
          </div>

          <section>
            <h2 className="mb-3 text-sm font-medium text-muted-foreground">Daily cost</h2>
            <CostTimelineChart dailyCosts={filteredCosts} />
          </section>

          <UsageBreakdownCharts sessions={filteredSessions} />

          <section>
            <h2 className="mb-3 text-sm font-medium text-muted-foreground">Sessions</h2>
            <UsageSessionTable sessions={filteredSessions} />
          </section>
        </div>
      )}
    </PageScroll>
  );
}
