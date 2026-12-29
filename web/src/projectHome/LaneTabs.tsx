// A board on a phone: one lane at a time, picked from highlighted tabs with counts.

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

// Room left between a lane tab scrolled into view and the strip's edge, matching its padding.
const LANE_TAB_EDGE_PX = 16;

export interface LaneTab {
  id: string;
  label: ReactNode;
  /** The lane's count; left out, the tab shows none. */
  count?: ReactNode;
}

export function LaneTabs({
  lanes,
  value,
  onValueChange,
  renderLane,
  componentId,
  testIdPrefix,
}: {
  lanes: readonly LaneTab[];
  value: string;
  onValueChange: (lane: string) => void;
  renderLane: (lane: string) => ReactNode;
  componentId: string;
  /** Each tab's test id is this prefix and the lane's id. */
  testIdPrefix: string;
}) {
  const stripRef = useRef<HTMLDivElement>(null);
  // Which ends of the strip hide tabs, so a fade there shows the strip scrolls.
  const [hidden, setHidden] = useState({ start: false, end: false });
  useLayoutEffect(() => {
    const strip = stripRef.current;
    if (!strip) return;
    const measure = () => {
      const start = strip.scrollLeft > 1;
      const end = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1;
      setHidden((current) =>
        current.start === start && current.end === end ? current : { start, end },
      );
    };
    measure();
    strip.addEventListener("scroll", measure, { passive: true });
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(strip);
    // Counts and fonts arrive later and widen the tabs without resizing the strip.
    if (strip.firstElementChild) observer?.observe(strip.firstElementChild);
    return () => {
      strip.removeEventListener("scroll", measure);
      observer?.disconnect();
    };
  }, [lanes.length]);
  // Scroll the selected tab into view, on load included, clear of the strip's edge.
  useLayoutEffect(() => {
    const strip = stripRef.current;
    const tab = strip?.querySelector<HTMLElement>('[role="tab"][data-state="active"]');
    if (!strip || !tab) return;
    const stripBox = strip.getBoundingClientRect();
    const tabBox = tab.getBoundingClientRect();
    if (tabBox.left < stripBox.left) {
      strip.scrollLeft -= stripBox.left - tabBox.left + LANE_TAB_EDGE_PX;
    } else if (tabBox.right > stripBox.right) {
      strip.scrollLeft += tabBox.right - stripBox.right + LANE_TAB_EDGE_PX;
    }
  }, [value]);
  return (
    <Tabs
      value={value}
      onValueChange={onValueChange}
      componentId={componentId}
      className="min-h-0 flex-1 flex-col gap-0"
    >
      <div className="relative shrink-0 border-b border-border">
        <div ref={stripRef} className="no-scrollbar overflow-x-auto overflow-y-hidden">
          <TabsList
            variant="line"
            aria-label="Lanes"
            className="h-10 w-max min-w-full justify-start gap-5 rounded-none px-4 py-0"
          >
            {lanes.map((lane) => (
              // The scrolling strip would clip a focus ring, so a focused tab draws its own bottom
              // border. Focus follows selection, so the selected tab's muted fill marks focus instead;
              // its negative margin keeps tabs in place.
              <TabsTrigger
                key={lane.id}
                value={lane.id}
                data-testid={`${testIdPrefix}${lane.id}`}
                className={cn(
                  "h-full flex-none rounded-none border-0 border-b-2 border-transparent px-0 after:hidden focus-visible:border-foreground focus-visible:ring-0 focus-visible:outline-none data-[state=active]:text-foreground dark:data-[state=active]:text-foreground",
                  value === lane.id &&
                    "-mx-3 h-7 rounded-md border-b-0 px-3 group-data-[variant=line]/tabs-list:data-active:bg-muted dark:group-data-[variant=line]/tabs-list:data-active:bg-muted",
                )}
              >
                {lane.label}
                {lane.count !== undefined && (
                  <Badge
                    className={cn(
                      "border-transparent bg-muted text-muted-foreground tabular-nums",
                      value === lane.id && "bg-background",
                    )}
                  >
                    {lane.count}
                  </Badge>
                )}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        {hidden.start && (
          <span
            aria-hidden
            data-testid="lane-tabs-more-start"
            className="pointer-events-none absolute inset-y-0 left-0 flex w-10 items-center bg-gradient-to-r from-background via-background/80 to-transparent pl-1 text-muted-foreground"
          >
            <ChevronLeftIcon className="size-4" />
          </span>
        )}
        {hidden.end && (
          <span
            aria-hidden
            data-testid="lane-tabs-more-end"
            className="pointer-events-none absolute inset-y-0 right-0 flex w-10 items-center justify-end bg-gradient-to-l from-background via-background/80 to-transparent pr-1 text-muted-foreground"
          >
            <ChevronRightIcon className="size-4" />
          </span>
        )}
      </div>
      {lanes.map((lane) => (
        <TabsContent key={lane.id} value={lane.id} className="flex min-h-0 flex-col">
          {renderLane(lane.id)}
        </TabsContent>
      ))}
    </Tabs>
  );
}
