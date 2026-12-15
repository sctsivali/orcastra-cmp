/**
 * Layout for the console page a customer reaches from an integration's link. Nobody is signed in,
 * so it is branded like the sign-in page: the deployment default an Administrator set.
 */

import type { Metadata } from "next";
import type { ReactNode } from "react";
import { PublicBrandingProvider } from "@/components/branding/public-branding-context";
import { publicAccentStyle } from "@/lib/public-accent";
import { getPublicBranding } from "@/lib/server/public-branding";

// important: never indexed, and no Referer leaves it. The link's token is in the fragment, which
// a Referer never carries, but the page removes it anyway and nothing here should be findable.
export const metadata: Metadata = {
  title: "Console",
  robots: { index: false, follow: false },
  referrer: "no-referrer",
};

export default async function ConsoleLinkLayout({ children }: { children: ReactNode }) {
  const branding = await getPublicBranding();
  return (
    <PublicBrandingProvider value={branding}>
      <div style={publicAccentStyle(branding?.accent_color)}>{children}</div>
    </PublicBrandingProvider>
  );
}
