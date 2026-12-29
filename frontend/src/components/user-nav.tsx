"use client";

/**
 * The signed-in user's menu: avatar, name, Orcastra role, the previous sign-in (Settings >
 * Account), a link to the identity provider's account settings, and sign-out.
 */

import Link from "next/link";
import { useSession } from "next-auth/react";
import { useState } from "react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { ExternalLink, History, LogOut, User, Loader2 } from "lucide-react";
import { IDP_ACCOUNT_SETTINGS_URL } from "@/lib/identity-provider";
import { federatedSignOut } from "@/lib/sign-out";
import { EditionProfileItem } from "@/components/edition-slots";
import { usePermissions } from "@/hooks/use-permissions";
import { ROLE_LABELS } from "@/types/rbac";
import { previousSignIn } from "@/lib/account-api";
import { formatRelativeTime, toMillis } from "@/lib/utils";
import { useAccountSignIns } from "@/hooks/use-account-activity";

// Two rows is all the line needs: this session's and the one before it.
const MENU_SIGN_INS = 2;

/** The account menu's line under "Account activity", read only once the menu is opened. */
function usePreviousSignInLine(open: boolean, currentId: string | undefined): string {
  const query = useAccountSignIns(MENU_SIGN_INS, open);
  if (query.isPending) return "Reading sign-ins…";
  if (query.isError) return "Sign-in history unavailable";
  const previous = previousSignIn(query.data.items, currentId);
  return previous
    ? `Previous sign-in ${formatRelativeTime(toMillis(previous.signed_in_at))}`
    : "No earlier sign-in recorded";
}

export function UserNav() {
  const { data: session, status } = useSession();
  const { highestRole } = usePermissions();
  const [isSigningOut, setIsSigningOut] = useState(false);
  const [open, setOpen] = useState(false);
  const previousLine = usePreviousSignInLine(open, session?.signInId);

  // A spinner while the session loads; nothing once it is known there is no user.
  if (status === "loading") {
    return (
      <Button variant="ghost" size="sm" disabled aria-label="Loading account">
        <Loader2 className="h-4 w-4 animate-spin" />
      </Button>
    );
  }

  if (!session?.user) {
    return null;
  }

  const user = session.user;
  const initials = user.name
    ? user.name
        .split(" ")
        .map((n) => n[0])
        .join("")
        .toUpperCase()
        .slice(0, 2)
    : user.email?.slice(0, 2).toUpperCase() || "U";

  const handleSignOut = async () => {
    setIsSigningOut(true);
    try {
      await federatedSignOut();
    } catch (error) {
      console.error("Sign out error:", error);
      setIsSigningOut(false);
    }
  };

  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          className="relative h-9 w-9 rounded-full"
          disabled={isSigningOut}
          aria-label="Account menu"
        >
          {isSigningOut ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <Avatar className="h-9 w-9">
              <AvatarImage src={user.image || undefined} alt={user.name || ""} />
              <AvatarFallback className="bg-primary/10 text-primary font-medium">
                {initials}
              </AvatarFallback>
            </Avatar>
          )}
        </Button>
      </DropdownMenuTrigger>

      <DropdownMenuContent className="w-64" align="end" forceMount>
        <DropdownMenuLabel className="font-normal">
          <div className="flex items-center gap-2">
            <Avatar className="h-10 w-10">
              <AvatarImage src={user.image || undefined} alt={user.name || ""} />
              <AvatarFallback className="bg-primary/10 text-primary font-medium">
                {initials}
              </AvatarFallback>
            </Avatar>
            <div className="flex min-w-0 flex-col">
              <p className="text-sm font-medium leading-none">{user.name}</p>
              <p className="break-all text-xs text-muted-foreground">
                {user.email}
              </p>
              {/* The role this account holds here, never its identity provider groups: a
                  shared provider also lists other applications' memberships. The access gate
                  stops an account with no role before this header renders. */}
              <Badge variant="secondary" className="mt-1.5 w-fit px-2">
                <span className="sr-only">Role: </span>
                {ROLE_LABELS[highestRole]}
              </Badge>
            </div>
          </div>
        </DropdownMenuLabel>

        <DropdownMenuSeparator />

        <DropdownMenuItem className="cursor-pointer" asChild>
          <Link href="/settings/account">
            <History className="mr-2 h-4 w-4 shrink-0" />
            <span className="flex min-w-0 flex-col">
              <span>Account activity</span>
              <span className="text-xs text-muted-foreground" aria-live="polite">{previousLine}</span>
            </span>
          </Link>
        </DropdownMenuItem>

        {/* The account lives on the identity provider, so Profile opens it in a new tab and the
            console stays where the user was. noreferrer keeps the console URL out of the IdP's
            logs and noopener stops the new tab reaching back into this one. */}
        {EditionProfileItem ? (
          <EditionProfileItem />
        ) : IDP_ACCOUNT_SETTINGS_URL ? (
          <DropdownMenuItem className="cursor-pointer" asChild>
            <a
              href={IDP_ACCOUNT_SETTINGS_URL}
              target="_blank"
              rel="noopener noreferrer"
              aria-label="Profile, opens in a new tab"
            >
              <User className="mr-2 h-4 w-4" />
              <span>Profile</span>
              <ExternalLink className="ml-auto h-3.5 w-3.5 shrink-0 opacity-60" aria-hidden="true" />
            </a>
          </DropdownMenuItem>
        ) : (
          <DropdownMenuItem disabled>
            <User className="mr-2 h-4 w-4" />
            <span>Profile</span>
            <span className="ml-auto text-xs text-muted-foreground">Unavailable</span>
          </DropdownMenuItem>
        )}

        <DropdownMenuSeparator />

        <DropdownMenuItem
          className="cursor-pointer text-destructive focus:text-destructive"
          onClick={handleSignOut}
          disabled={isSigningOut}
        >
          {isSigningOut ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          ) : (
            <LogOut className="mr-2 h-4 w-4" />
          )}
          <span>Sign out</span>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
