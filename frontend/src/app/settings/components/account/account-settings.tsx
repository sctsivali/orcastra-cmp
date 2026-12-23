"use client";

import { useSession } from "next-auth/react";
import { ExternalLink, MonitorPlay } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useNavigationProgress } from "@/components/navigation/navigation-progress";
import { EditionProfileItem } from "@/components/edition-slots";
import { usePermissions } from "@/hooks/use-permissions";
import { IDP_ACCOUNT_SETTINGS_URL } from "@/lib/identity-provider";
import { EMPTY_VALUE } from "@/lib/utils";
import { ROLE_LABELS } from "@/types/rbac";
import { MyActivity } from "./my-activity";
import { SignInActivity } from "./sign-in-activity";
import { ProfileIllustration } from "@/components/illustrations/scenes/account";
import { SessionsActiveIllustration } from "@/components/illustrations/scenes/kpi";

function Profile() {
  const { data: session } = useSession();
  const { highestRole } = usePermissions();
  const user = session?.user;
  // An edition with its own sign-in keeps the account elsewhere (its profile menu item). Read as
  // a value: in an edition that always supplies the slot, a bare function test does not compile.
  const editionProfile: unknown = EditionProfileItem;
  const idpUrl = editionProfile ? null : IDP_ACCOUNT_SETTINGS_URL;

  return (
    <Card>
      <CardHeader className="illo-card">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1.5">
            <CardTitle>Profile</CardTitle>
            <CardDescription>
              Who you are signed in as. Your name, email, password and two-factor sign-in are managed
              at your identity provider.
            </CardDescription>
          </div>
          <ProfileIllustration size="sm" className="-mt-1" />
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid gap-3 sm:grid-cols-3">
          <div className="min-w-0">
            <dt className="text-xs font-medium text-muted-foreground">Name</dt>
            <dd className="mt-1 break-words text-sm">{user?.name || EMPTY_VALUE}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs font-medium text-muted-foreground">Email</dt>
            <dd className="mt-1 break-all text-sm">{user?.email || EMPTY_VALUE}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-xs font-medium text-muted-foreground">Role</dt>
            <dd className="mt-1">
              <Badge variant="secondary">{ROLE_LABELS[highestRole]}</Badge>
            </dd>
          </div>
        </dl>
        {idpUrl && (
          <Button variant="outline" size="sm" asChild>
            <a href={idpUrl} target="_blank" rel="noopener noreferrer">
              Manage at identity provider
              <ExternalLink className="ml-2 h-3.5 w-3.5" aria-hidden="true" />
              <span className="sr-only">, opens in a new tab</span>
            </a>
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function Sessions() {
  const { navigate } = useNavigationProgress();
  return (
    <Card>
      <CardHeader className="illo-card">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1.5">
            <CardTitle>Console and Terminal Sessions</CardTitle>
            <CardDescription>
              The consoles and terminals you opened, how long each lasted and what it transferred, are
              listed under Sessions.
            </CardDescription>
          </div>
          <SessionsActiveIllustration size="sm" className="-mt-1" />
        </div>
      </CardHeader>
      <CardContent>
        <Button variant="outline" size="sm" className="gap-2" onClick={() => navigate("/inventory/sessions")}>
          <MonitorPlay className="h-4 w-4" aria-hidden="true" />
          Open Sessions
        </Button>
      </CardContent>
    </Card>
  );
}

/** Settings > Account, for every role: who you are, when you signed in, and what you did. */
export function AccountSettings() {
  return (
    <div className="grid gap-6">
      <Profile />
      <SignInActivity />
      <MyActivity />
      <Sessions />
    </div>
  );
}
