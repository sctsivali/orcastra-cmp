/**
 * Layout for the sign-in and error pages; the global app shell hides its chrome on /auth/*.
 *
 * Branded on the server with the deployment default an Administrator set, so the first byte
 * already carries the name, logo and accent. No one is signed in yet to have other branding.
 */

import type { ReactNode } from "react";
import { PublicBrandingProvider } from "@/components/branding/public-branding-context";
import { publicAccentStyle } from "@/lib/public-accent";
import { getPublicBranding } from "@/lib/server/public-branding";

export default async function AuthLayout({ children }: { children: ReactNode }) {
  const branding = await getPublicBranding();
  return (
    <PublicBrandingProvider value={branding}>
      <div style={publicAccentStyle(branding?.accent_color)}>{children}</div>
    </PublicBrandingProvider>
  );
}
