"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Building2, FileKey2, KeyRound, Monitor } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  SectionPanel, SectionSwitcher, useSectionChangeEffects, useVisitedSections,
  type SectionSwitcherItem,
} from "@/components/ui/section-switcher";
import { IntegrationsSettings } from "@/components/integrations-settings";
import { SyncedOrganizationsPanel } from "@/components/integrations/synced-organizations-panel";
import { DesktopControlSettings } from "@/components/desktop-control-settings";
import { CredentialSourcesPanel } from "@/components/integrations/credential-sources/credential-sources-panel";
import { usePermissions } from "@/hooks/use-permissions";
import { useSettingsSection } from "@/hooks/use-settings-section";
import { api } from "@/lib/api";
import { organizationIsFrozen, openSyncedOrganizations } from "@/lib/key-ownership-display";
import { retryUnlessUnavailable } from "@/lib/read-error";
import { plural } from "@/lib/utils";
import { editionShows } from "@/lib/edition";
import {
  INTEGRATIONS_SECTIONS, RevealIntegrationsSectionContext, type IntegrationsSection,
} from "./integrations-section-context";

/**
 * Settings > Integrations: API keys, the organizations they sync, and the desktop consent.
 *
 * Three sections behind a switcher: stacked, the key grid would push Synced Organizations and
 * Desktop Control far below the fold. The frozen owner key warning shows on the other sections.
 */
// Synced Organizations exists only where organizations arrive from a marketplace federation; an
// edition without one leaves the section, its read and its warning out.
const SHOWS_SYNCED = editionShows("integrations.synced-organizations");
const EDITION_SECTIONS: readonly IntegrationsSection[] = SHOWS_SYNCED
  ? INTEGRATIONS_SECTIONS
  : INTEGRATIONS_SECTIONS.filter((id) => id !== "organizations");
// App Credentials is an administrator's allow-list; the server refuses it to anyone else, so the
// section, its read and its deep link are left out for them rather than shown as a 403.
const ADMIN_ONLY_SECTIONS: readonly IntegrationsSection[] = ["app-credentials"];

function IntegrationsSectionsContent() {
  const { isAdmin } = usePermissions();
  const SECTIONS = isAdmin
    ? EDITION_SECTIONS
    : EDITION_SECTIONS.filter((id) => !ADMIN_ONLY_SECTIONS.includes(id));
  const { section, select, hrefFor } = useSettingsSection(SECTIONS, "keys");
  const visited = useVisitedSections(section);
  const navRef = useRef<HTMLElement>(null);
  useSectionChangeEffects(section, navRef);

  // The same query keys and options the sections use, so these reads are shared.
  const keysQuery = useQuery({
    queryKey: ["integrations", "api-keys"],
    queryFn: () => api.integrations.listAPIKeys(),
    staleTime: 30000,
    retry: retryUnlessUnavailable,
  });
  const orgsQuery = useQuery({
    queryKey: ["integrations", "organizations"],
    queryFn: () => api.integrations.listOrganizations(),
    staleTime: 30000,
    retry: retryUnlessUnavailable,
    enabled: SHOWS_SYNCED,
  });
  // Only an administrator is told an owner key's state; a partner reads null and counts nothing.
  const frozen = isAdmin ? (orgsQuery.data ?? []).filter(organizationIsFrozen).length : 0;

  const [focusPending, setFocusPending] = useState<IntegrationsSection | null>(null);
  const reveal = useCallback(
    (next: IntegrationsSection) => {
      select(next);
      setFocusPending(next);
    },
    [select],
  );
  useEffect(() => {
    if (focusPending !== section) return;
    setFocusPending(null);
    // After the commit that mounted the section, so the element exists to scroll to and focus.
    if (section === "organizations") requestAnimationFrame(() => openSyncedOrganizations());
  }, [focusPending, section]);

  const allItems: SectionSwitcherItem<IntegrationsSection>[] = [
    { id: "keys", label: "API Keys", icon: KeyRound, count: keysQuery.data?.total },
    {
      id: "organizations",
      label: "Synced Organizations",
      icon: Building2,
      count: orgsQuery.data?.length,
      attention: frozen > 0
        ? { count: frozen, label: frozen === 1 ? "needs a new owner key" : "need a new owner key" }
        : undefined,
    },
    { id: "desktop-control", label: "Desktop Control", icon: Monitor },
    { id: "app-credentials", label: "App Credentials", icon: FileKey2 },
  ];
  const items = allItems.filter((item) => SECTIONS.includes(item.id));

  return (
    <RevealIntegrationsSectionContext.Provider value={reveal}>
      <div className="space-y-6">
        <div>
          <h2 className="text-2xl font-bold">Integrations</h2>
          <p className="text-sm text-muted-foreground mt-1">
            API keys for external applications, the organizations they sync, and what an agent may
            do on their desktops.
          </p>
        </div>

        <SectionSwitcher
          label="Integrations sections"
          items={items}
          active={section}
          hrefFor={hrefFor}
          onSelect={select}
          navRef={navRef}
        />

        {/* The frozen owner key warning, on every section but its own. */}
        {frozen > 0 && section !== "organizations" && (
          <Alert>
            <AlertTriangle className="h-4 w-4" aria-hidden />
            <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
              <span>
                {plural(frozen, "organization has", "organizations have")} an owner key that no longer
                works. Their sync and provisioning are paused until you transfer them.
              </span>
              <Button size="sm" variant="outline" onClick={() => reveal("organizations")}>
                Review
              </Button>
            </AlertDescription>
          </Alert>
        )}

        <SectionPanel id="keys" label="API Keys" active={section === "keys"} visited={visited.has("keys")}>
          <IntegrationsSettings />
        </SectionPanel>
        {SHOWS_SYNCED && (
        <SectionPanel
          id="organizations"
          label="Synced Organizations"
          active={section === "organizations"}
          visited={visited.has("organizations")}
        >
          {/* Which key owns each synced organization. Only the owner syncs it, so an owner that
              stopped working freezes it, and this is where an administrator moves it. */}
          <SyncedOrganizationsPanel />
        </SectionPanel>
        )}
        <SectionPanel
          id="desktop-control"
          label="Desktop Control"
          active={section === "desktop-control"}
          visited={visited.has("desktop-control")}
        >
          {/* The consent that decides whether the desktop and guest-access capabilities on those
              keys take effect: one standing decision per organization, read on every call and
              shared with every organization on the cluster. It is not a property of a key. */}
          <DesktopControlSettings />
        </SectionPanel>
        {isAdmin && (
          <SectionPanel
            id="app-credentials"
            label="App Credentials"
            active={section === "app-credentials"}
            visited={visited.has("app-credentials")}
          >
            {/* The guest files a key with instance.credentials may read, and which keys from
                each. Integrations name a source; they never send a path. */}
            <CredentialSourcesPanel />
          </SectionPanel>
        )}
      </div>
    </RevealIntegrationsSectionContext.Provider>
  );
}

/** The boundary `useSearchParams` requires, so the tab can mount this anywhere. */
export function IntegrationsSections() {
  return (
    <Suspense fallback={<Skeleton className="h-48 rounded-lg" />}>
      <IntegrationsSectionsContent />
    </Suspense>
  );
}
