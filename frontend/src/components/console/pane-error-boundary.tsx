"use client";

import * as React from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";

interface PaneErrorBoundaryProps {
  /** What the pane is, in the operator's words, ex; "Files". */
  name: string;
  children: React.ReactNode;
}

interface PaneErrorBoundaryState {
  error: Error | null;
}

/**
 * Keeps a failure inside one console pane. Files and Credentials sit beside a live shell or
 * display; without this, a render error in either reaches the route's error page and ends the
 * session in the next tab too. "Reload" mounts the pane afresh.
 */
export class PaneErrorBoundary extends React.Component<PaneErrorBoundaryProps, PaneErrorBoundaryState> {
  state: PaneErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): PaneErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error): void {
    console.error(`[console] the ${this.props.name} pane stopped:`, error);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <EmptyState
        icon={AlertTriangle}
        title={`${this.props.name} stopped working`}
        description={`${error.message || "An unexpected error"}. The other tabs are not affected.`}
        action={
          <Button variant="outline" size="sm" onClick={() => this.setState({ error: null })}>
            Reload {this.props.name}
          </Button>
        }
      />
    );
  }
}
