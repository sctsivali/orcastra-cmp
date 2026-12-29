import { signOut } from "next-auth/react";
import { IDP_LOGOUT_URL } from "@/lib/identity-provider";
import { idpEndSessionUrl } from "@/lib/idp-urls";
import { clearPersonalizationHint } from "@/lib/personalization-cookie";

/**
 * Sign out of the dashboard, then hand the browser to the IdP's end-session endpoint.
 *
 * Whether the IdP's own session ends too is the provider's setting there. Authentik keeps it with
 * the default provider invalidation flow, so the next sign-in may not ask for a password.
 */
export async function federatedSignOut(): Promise<void> {
  await signOut({ redirect: false });
  clearPersonalizationHint();
  const signInPage = `${window.location.origin}/auth/signin`;
  const endSession = idpEndSessionUrl(IDP_LOGOUT_URL, signInPage);
  if (!endSession) {
    // important: without a usable end-session URL only the console session ends. The IdP session
    // stays, so the next sign-in on this browser may not ask for a password. The sign-in page is
    // the fallback because the unreplaced build placeholder is a dead host.
    console.warn(
      "[sign-out] NEXT_PUBLIC_AUTHENTIK_LOGOUT_URL is not a usable URL; only the console session was ended"
    );
  }
  window.location.href = endSession ?? signInPage;
}
