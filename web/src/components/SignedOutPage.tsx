import { Button } from "@/components/ui/button";

/**
 * Shown in place of the app once the server refuses this page's sign-in. Nothing
 * behind it polls, so a forgotten tab stops asking the server; reloading signs in again.
 */
export function SignedOutPage() {
  return (
    <div
      className="flex min-h-screen flex-col items-center justify-center gap-4 bg-background text-muted-foreground"
      role="alert"
    >
      <span>You're signed out.</span>
      <Button onClick={() => window.location.reload()}>Sign in again</Button>
    </div>
  );
}
