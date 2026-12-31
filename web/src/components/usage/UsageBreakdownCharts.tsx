import { BarChart, Bar, XAxis, YAxis, Tooltip, ResponsiveContainer } from "recharts";
import type { Payload } from "recharts/types/component/DefaultTooltipContent";
import { usageModelName } from "@/lib/usageModelName";
import type { SessionUsage } from "@/lib/usageApi";

interface Props {
  sessions: SessionUsage[];
  animate?: boolean;
}

interface BreakdownRow {
  name: string;
  cost: number;
  /** The raw ids shown under `name`, costliest first; several when providers spell one model differently. */
  ids: string[];
}

const LABEL_FONT_SIZE = 11;
// Room between a label's end and the bars.
const LABEL_GAP = 8;
const MIN_LABEL_WIDTH = 48;
// Past this a label ends in an ellipsis, so a phone keeps room for the bars.
const MAX_LABEL_WIDTH = 160;

let measureContext: OffscreenCanvasRenderingContext2D | null | undefined;

/** A label's rendered width in pixels, estimated from its length where canvas isn't available. */
function labelWidth(text: string): number {
  if (measureContext === undefined) {
    measureContext =
      typeof OffscreenCanvas === "undefined" ? null : new OffscreenCanvas(1, 1).getContext("2d");
    if (measureContext) {
      const family = getComputedStyle(document.body).fontFamily || "sans-serif";
      measureContext.font = `${LABEL_FONT_SIZE}px ${family}`;
    }
  }
  return measureContext ? measureContext.measureText(text).width : text.length * 6.6;
}

/** `text`, shortened with an ellipsis to fit `width` pixels. */
function fitLabel(text: string, width: number): string {
  if (labelWidth(text) <= width) return text;
  let end = text.length;
  while (end > 1 && labelWidth(`${text.slice(0, end).trimEnd()}…`) > width) end -= 1;
  return `${text.slice(0, end).trimEnd()}…`;
}

/** One row per shown name, costliest first. A null id is spend with nothing recorded. */
function groupByName(
  entries: Iterable<readonly [id: string | null, cost: number]>,
  nameOf: (id: string) => string,
): BreakdownRow[] {
  const rows = new Map<string, { cost: number; ids: Map<string, number> }>();
  for (const [id, cost] of entries) {
    const name = id === null ? "Unknown" : nameOf(id);
    const row = rows.get(name) ?? { cost: 0, ids: new Map<string, number>() };
    rows.set(name, row);
    row.cost += cost;
    if (id !== null) row.ids.set(id, (row.ids.get(id) ?? 0) + cost);
  }
  return Array.from(rows, ([name, { cost, ids }]) => ({
    name,
    cost,
    ids: Array.from(ids)
      .sort(([, a], [, b]) => b - a)
      .map(([id]) => id),
  })).sort((a, b) => b.cost - a.cost);
}

function BreakdownTooltip({
  active,
  payload,
}: {
  active?: boolean;
  payload?: readonly Payload<number, string>[];
}) {
  if (!active || !payload?.length) return null;
  const { name, cost, ids } = payload[0].payload as BreakdownRow;
  return (
    <div className="max-w-60 rounded-md border border-border bg-popover px-3 py-1.5 text-sm shadow-md">
      <p className="wrap-break-word text-muted-foreground">{name}</p>
      <p className="font-medium tabular-nums">${cost.toFixed(2)}</p>
      {ids
        .filter((id) => id !== name)
        .map((id) => (
          <p key={id} className="break-all text-xs text-muted-foreground">
            {id}
          </p>
        ))}
    </div>
  );
}

/** A row's name on the axis, ending at the bars, with its full name and ids on hover. */
function NameTick({
  rows,
  maxWidth,
  x,
  y,
  payload,
}: {
  rows: BreakdownRow[];
  maxWidth: number;
  x?: number | string;
  y?: number | string;
  payload?: { value: string };
}) {
  const name = payload?.value ?? "";
  const ids = rows.find((row) => row.name === name)?.ids ?? [];
  const hover = [name, ...ids.filter((id) => id !== name)].join("\n");
  return (
    <text
      x={x}
      y={y}
      dy="0.355em"
      textAnchor="end"
      fontSize={LABEL_FONT_SIZE}
      className="fill-muted-foreground"
      data-testid="usage-breakdown-label"
    >
      <title>{hover}</title>
      {fitLabel(name, maxWidth)}
    </text>
  );
}

function HorizontalBarChart({ data, animate }: { data: BreakdownRow[]; animate: boolean }) {
  if (data.length === 0) {
    return (
      <div className="flex h-48 items-center justify-center text-sm text-muted-foreground">
        No data
      </div>
    );
  }
  const labelRoom = Math.min(
    MAX_LABEL_WIDTH,
    Math.max(MIN_LABEL_WIDTH, ...data.map((row) => Math.ceil(labelWidth(row.name)))),
  );
  const height = Math.max(160, data.length * 36 + 40);
  return (
    <div style={{ height }}>
      <ResponsiveContainer width="100%" height="100%">
        <BarChart data={data} layout="vertical" margin={{ top: 4, right: 8, bottom: 0, left: 0 }}>
          <XAxis
            type="number"
            tick={{ fontSize: LABEL_FONT_SIZE }}
            tickLine={false}
            axisLine={false}
            tickFormatter={(v: number) => `$${v}`}
            className="fill-muted-foreground"
          />
          <YAxis
            type="category"
            dataKey="name"
            tick={<NameTick rows={data} maxWidth={labelRoom} />}
            tickLine={false}
            axisLine={false}
            width={labelRoom + LABEL_GAP}
          />
          <Tooltip
            content={<BreakdownTooltip />}
            cursor={{ fill: "var(--accent)", opacity: 0.3 }}
          />
          <Bar
            dataKey="cost"
            fill="var(--primary)"
            radius={[0, 3, 3, 0]}
            isAnimationActive={animate}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

export function UsageBreakdownCharts({ sessions, animate = true }: Props) {
  const byHarness = groupByName(
    sessions.map((s) => [s.harness, s.costUsd] as const),
    (id) => id,
  );
  const byModel = groupByName(
    sessions.flatMap((s) => Object.entries(s.models)),
    usageModelName,
  );

  return (
    <div className="grid gap-6 md:grid-cols-2">
      <div>
        <h3 className="mb-2 text-sm font-medium text-muted-foreground">Cost by harness</h3>
        <HorizontalBarChart data={byHarness} animate={animate} />
      </div>
      <div>
        <h3 className="mb-2 text-sm font-medium text-muted-foreground">Cost by model</h3>
        <HorizontalBarChart data={byModel} animate={animate} />
      </div>
    </div>
  );
}
