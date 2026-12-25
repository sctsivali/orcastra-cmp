"use client";

import * as React from "react";
import { X, type LucideIcon } from "lucide-react";
import { IntentLink } from "@/components/navigation/route-intent";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { inventoryLinks } from "@/lib/inventory-links";
import { cn } from "@/lib/utils";

const TONES = {
  neutral: "text-muted-foreground",
  waiting: "text-status-pending",
  good: "text-status-online",
  bad: "text-status-offline",
} as const;

export interface AccessMessageProps {
  icon: LucideIcon;
  tone: keyof typeof TONES;
  title: string;
  children: React.ReactNode;
  /** Buttons that belong to the message. */
  actions?: React.ReactNode;
  onDismiss?: () => void;
  /**
   * Set on a message that answers a button press. The heading takes focus when it appears and each
   * time this changes, so a screen reader reads the answer and the page scrolls to it.
   */
  announce?: string;
  testId?: string;
}

/** One message about access to a cluster: what happened, and what to do next. */
export function AccessMessage({
  icon: Icon, tone, title, children, actions, onDismiss, announce, testId,
}: AccessMessageProps) {
  const headingRef = React.useRef<HTMLHeadingElement>(null);
  React.useEffect(() => {
    if (!announce) return;
    headingRef.current?.focus({ preventScroll: true });
    headingRef.current?.scrollIntoView({ block: "start" });
  }, [announce]);
  return (
    <Card className="flex items-start gap-3 p-4 sm:p-5" data-testid={testId}>
      <Icon className={cn("mt-0.5 h-5 w-5 shrink-0", TONES[tone])} aria-hidden="true" />
      <div className="min-w-0 flex-1 space-y-2">
        <h2
          ref={headingRef}
          tabIndex={announce ? -1 : undefined}
          className="scroll-mt-24 text-base font-semibold leading-snug focus:outline-none"
        >
          {title}
        </h2>
        <div className="max-w-prose space-y-2 text-sm">{children}</div>
        {actions && <div className="flex flex-wrap gap-2 pt-1">{actions}</div>}
      </div>
      {onDismiss && (
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="-mr-1 -mt-1 h-8 w-8 shrink-0"
          onClick={onDismiss}
          aria-label={`Dismiss: ${title}`}
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </Button>
      )}
    </Card>
  );
}

/** The cluster a message is about, as its id: what the person typed and what both sides compare. */
export function ClusterId({ children }: { children: string }) {
  return <span className="break-all font-mono">{children}</span>;
}

/** Supporting line under the main sentence. */
export function Aside({ children }: { children: React.ReactNode }) {
  return <p className="text-muted-foreground">{children}</p>;
}

/** The code both people compare. Spaced for reading aloud, and never broken over two lines. */
export function MatchCode({ children }: { children: string }) {
  return <strong className="whitespace-nowrap font-mono font-semibold">{children}</strong>;
}

export function OpenCluster({ clusterId }: { clusterId: string }) {
  return (
    <Button asChild size="sm">
      <IntentLink href={inventoryLinks.instances({ host: clusterId })}>
        Open Cluster<span className="sr-only"> {clusterId}</span>
      </IntentLink>
    </Button>
  );
}
