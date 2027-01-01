// One-click in-app connector sign-in card and calm missing-connector setup notice.
// Never shows terminal, CLI, or SSH instructions.

import { useState } from "react";
import { CheckCircle2, ExternalLink, Info, Plug } from "lucide-react";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

function isSafeUrl(url: string): boolean {
  if (url.startsWith("/") && !url.startsWith("//")) return true;
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:";
  } catch {
    return false;
  }
}

export type ConnectorSignInState = "sign_in" | "missing" | "connected";

export interface ConnectorSignInCardProps {
  /** Human-readable name of the connector, e.g. "GitHub" or "Calendar". */
  connectorName: string;
  /** Current state: needs one-click sign-in, not configured yet, or already connected. */
  state?: ConnectorSignInState;
  /** Plain-language summary of what this connector unlocks. */
  description?: string;
  /** Optional in-app OAuth or sign-in URL for one-click redirect. */
  signInUrl?: string;
  /** Optional callback for in-app sign-in when no direct URL is provided. */
  onSignIn?: () => void | Promise<void>;
  /** Overrides the default "Sign in to <connector>" button/link label. */
  actionLabel?: string;
  /** Calm explanation shown when the connector is not configured yet. */
  missingNotice?: string;
  /** Optional in-app link to configure a missing connector. */
  setupUrl?: string;
  /** Label for the optional setup link when state is "missing". */
  setupLabel?: string;
  /** Optional signed-in account label when state is "connected". */
  accountLabel?: string;
  className?: string;
}

export function ConnectorSignInCard({
  connectorName,
  state = "sign_in",
  description,
  signInUrl,
  onSignIn,
  actionLabel,
  missingNotice,
  setupUrl,
  setupLabel = "Open connector settings",
  accountLabel,
  className,
}: ConnectorSignInCardProps) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (state === "missing") {
    const notice =
      missingNotice ??
      `${connectorName} is not set up for this workspace yet. Ask a workspace manager to enable it in Settings.`;
    return (
      <section
        aria-label={`${connectorName} setup notice`}
        data-testid="connector-missing-notice"
        className={cn(
          "rounded-lg border border-border bg-muted/40 px-3.5 py-3 text-sm text-foreground",
          className,
        )}
      >
        <div className="flex flex-wrap items-start gap-x-3 gap-y-2">
          <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
          <div className="min-w-0 flex-1">
            <h3 className="font-medium text-foreground">{connectorName} not set up</h3>
            <p className="mt-0.5 text-muted-foreground">{notice}</p>
          </div>
          {setupUrl && isSafeUrl(setupUrl) ? (
            <a
              href={setupUrl}
              className="mobile-touch-target inline-flex min-h-[44px] items-center gap-1.5 rounded-md border border-border bg-background px-3 py-1.5 text-sm font-medium text-foreground transition-colors hover:bg-muted md:min-h-0"
            >
              {setupLabel}
            </a>
          ) : null}
        </div>
      </section>
    );
  }

  if (state === "connected") {
    return (
      <section
        aria-label={`${connectorName} connected`}
        data-testid="connector-connected-card"
        className={cn(
          "rounded-lg border border-border bg-card px-3.5 py-3 text-sm text-foreground",
          className,
        )}
      >
        <div className="flex items-center gap-3">
          <CheckCircle2 aria-hidden className="size-4 shrink-0 text-success" />
          <div className="min-w-0 flex-1">
            <p className="font-medium text-foreground">{connectorName} connected</p>
            {accountLabel ? <p className="text-muted-foreground">{accountLabel}</p> : null}
          </div>
        </div>
      </section>
    );
  }

  const label = actionLabel ?? `Sign in to ${connectorName}`;

  async function handleSignIn() {
    if (!onSignIn) return;
    setPending(true);
    setError(null);
    try {
      await onSignIn();
    } catch {
      setError(`Could not start ${connectorName} sign-in. Please try again.`);
    } finally {
      setPending(false);
    }
  }

  return (
    <section
      aria-label={`Sign in to ${connectorName}`}
      data-testid="connector-signin-card"
      className={cn(
        "rounded-lg border border-border bg-card px-3.5 py-3 text-sm text-foreground",
        className,
      )}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <Plug aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0 flex-1">
          <h3 className="font-medium text-foreground">Connect {connectorName}</h3>
          {description ? <p className="mt-0.5 text-muted-foreground">{description}</p> : null}
          {error ? (
            <p role="alert" className="mt-1 text-destructive">
              {error}
            </p>
          ) : null}
        </div>
        <div className="flex w-full shrink-0 items-center sm:w-auto">
          {signInUrl && isSafeUrl(signInUrl) ? (
            <a
              href={signInUrl}
              className="mobile-touch-target inline-flex min-h-[44px] w-full items-center justify-center gap-1.5 rounded-lg bg-primary-cta px-3 py-1.5 text-ui font-medium text-primary-cta-foreground transition-colors hover:bg-primary-cta/90 sm:w-auto md:min-h-0"
            >
              {label}
              <ExternalLink aria-hidden className="size-3.5" />
            </a>
          ) : (
            <Button
              type="button"
              className="mobile-touch-target min-h-[44px] w-full sm:w-auto md:min-h-0"
              disabled={pending || !onSignIn}
              onClick={handleSignIn}
            >
              {pending ? "Signing in…" : label}
            </Button>
          )}
        </div>
      </div>
    </section>
  );
}
