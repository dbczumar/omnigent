import { cn } from "@/lib/utils";

export interface FilterTabOption<T extends string> {
  value: T;
  label: string;
}

/**
 * A row of gray toggle tabs where one is pressed, e.g. Automations' All / Active / Paused.
 * Shared so every page's filter looks the same.
 */
export function FilterTabs<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  testIdPrefix,
  className,
}: {
  options: readonly FilterTabOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  testIdPrefix?: string;
  className?: string;
}) {
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      className={cn("flex max-w-full flex-wrap items-center gap-1", className)}
    >
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          data-testid={testIdPrefix ? `${testIdPrefix}-${option.value}` : undefined}
          onClick={() => onChange(option.value)}
          className={cn(
            "mobile-touch-target rounded-md px-3 py-1 text-ui font-medium whitespace-nowrap transition-colors",
            value === option.value
              ? "bg-muted text-foreground"
              : "text-muted-foreground hover:bg-muted/50 hover:text-foreground",
          )}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}
