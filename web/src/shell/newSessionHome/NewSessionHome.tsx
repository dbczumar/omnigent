import { Suspense } from "react";
import { RenderErrorBoundary } from "@/components/RenderErrorBoundary";
import { retryingChunk } from "@/components/BrowserPane/designTools/retryingChunk";
import { BrandLogo } from "@/components/BrandLogo";
import type { FactoryHomeIdeasProps } from "./FactoryHomeIdeas";
import "./newSessionHome.css";

const factoryHomeIdeas = retryingChunk<FactoryHomeIdeasProps>(() =>
  import("./FactoryHomeIdeas").then((module) => module.default),
);

/** The new-session heading, shared by every viewport so "/" reads the same at any size. */
export function newSessionHeadingText(heading: string, showGreeting: boolean): string {
  if (!heading || !showGreeting) return heading;
  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  return greeting + ". " + heading;
}

export function NewSessionGreeting({
  heading,
  showGreeting,
}: {
  heading: string;
  showGreeting: boolean;
}) {
  return (
    <header className="new-session-home-heading">
      <BrandLogo variant="eyes" className="h-[52px] w-auto shrink-0" />
      {/* An explicitly empty deployment heading hides only the text, never the logo. */}
      {heading ? (
        <h1 className="text-3xl font-normal">
          {newSessionHeadingText(heading, showGreeting)}
        </h1>
      ) : null}
    </header>
  );
}

export function NewSessionFactory(props: FactoryHomeIdeasProps) {
  const FactoryHomeIdeas = factoryHomeIdeas.useComponent();
  return (
    <RenderErrorBoundary name="Factory ideas" fallback={null}>
      <Suspense fallback={<div className="home-factory-loading" aria-hidden="true" />}>
        <FactoryHomeIdeas {...props} />
      </Suspense>
    </RenderErrorBoundary>
  );
}
