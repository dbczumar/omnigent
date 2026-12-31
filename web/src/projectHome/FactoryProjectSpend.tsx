import { useQuery } from "@tanstack/react-query";
import { SelectionBarSizers, SizerText } from "@/components/selectionBar/SelectionBarSizers";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { factoryKeys, formatMicroUsd, formatUtcDay, getFactorySpend } from "@/lib/factoryApi";
import { formatUsd } from "@/lib/omniAgentsApi";
import { ApiError } from "@/lib/sessionsApi";
import { useBoardAgent } from "@/shell/agentTasks/useBoardAgent";
import { FIT_SPEND, FIT_SPEND_FULL, FIT_SPEND_LABEL, FIT_SPEND_SHORT } from "./useHeaderFit";

const SPEND_DAYS = 7;
const REFRESH_MS = 60_000;

/** Days from the first of the current UTC month through today, the window an agent's budget counts. */
export function utcMonthToDateDays(now: Date = new Date()): number {
  return now.getUTCDate();
}

/**
 * Mounted only after the project's Factory and beta gates have passed. An agent's board counts
 * this month, as its budget does, so both show the same figure; a project's board counts a week.
 */
export function FactoryProjectSpend({
  projectId,
  short = false,
}: {
  projectId: string;
  /** Show only the total, as `useHeaderFit` chooses for a header without room for the label. */
  short?: boolean;
}) {
  const agent = useBoardAgent(projectId);
  const monthly = Boolean(agent);
  const days = monthly ? utcMonthToDateDays() : SPEND_DAYS;
  const spend = useQuery({
    queryKey: factoryKeys.spend(projectId, days),
    queryFn: () => getFactorySpend(projectId, days),
    // Wait for the agents list so an agent's board never shows the week first.
    enabled: agent !== undefined,
    retry: false,
    staleTime: REFRESH_MS,
    refetchInterval: (query) => (query.state.error ? false : REFRESH_MS),
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  if (spend.isPending || agent === undefined)
    return (
      <span className="min-w-0 truncate text-xs text-muted-foreground @max-lg/project-title:hidden">
        Loading spend…
      </span>
    );
  if (spend.isError) {
    // A denied refresh must also hide any previously cached cost data.
    if (spend.error instanceof ApiError && [401, 403, 404].includes(spend.error.status))
      return null;
    return (
      <div className="flex min-w-0 items-center gap-1 text-xs text-muted-foreground @max-lg/project-title:hidden">
        <span className="min-w-0 truncate" role="status">
          Spend unavailable
        </span>
        <Button variant="ghost" size="xs" onClick={() => void spend.refetch()}>
          Retry spend
        </Button>
      </div>
    );
  }
  const data = spend.data;
  const unreadable = data.approximation_reasons.includes("unreadable_totals");
  const total = monthly ? formatUsd(data.total_micros) : formatMicroUsd(data.total_micros);
  const label = `Total spend: ${total} · ${monthly ? "this month" : `${SPEND_DAYS} days`}`;
  const shortLabel = `${data.approximate ? "≈" : ""}${total}`;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button
          variant="ghost"
          size="xs"
          aria-label={label}
          title={label}
          className="shrink-0 tabular-nums text-muted-foreground max-md:h-11 @max-lg/project-title:hidden"
          {...{ [FIT_SPEND]: "" }}
        >
          <span className="min-w-0 truncate" {...{ [FIT_SPEND_LABEL]: "" }}>
            {short ? shortLabel : label}
          </span>
          <SelectionBarSizers>
            <span {...{ [FIT_SPEND_FULL]: "" }}>
              <SizerText text={label} />
            </span>
            <span {...{ [FIT_SPEND_SHORT]: "" }}>
              <SizerText text={shortLabel} />
            </span>
          </SelectionBarSizers>
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" aria-label="Project spend">
        <h2 className="font-medium">
          Project spend · {monthly ? "this month" : `last ${SPEND_DAYS} days`}
        </h2>
        <table className="w-full text-xs tabular-nums">
          <thead>
            <tr>
              <th scope="col" className="text-left font-medium">
                Day (UTC)
              </th>
              <th scope="col" className="text-right font-medium">
                USD
              </th>
            </tr>
          </thead>
          <tbody>
            {data.by_day.map(({ day, micros }) => (
              <tr key={day}>
                <td>{formatUtcDay(day)}</td>
                <td className="text-right">{formatMicroUsd(micros)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {data.total_micros === 0 && !unreadable && (
          <p className="text-xs">No spend recorded in this window.</p>
        )}
        {data.approximate && (
          <p className="text-xs text-muted-foreground">
            Approximate totals; some usage may not have been collected. Today is still in progress.
          </p>
        )}
        {unreadable && (
          <p className="text-xs text-muted-foreground">
            Some recorded totals could not be read and are excluded.
          </p>
        )}
      </PopoverContent>
    </Popover>
  );
}
