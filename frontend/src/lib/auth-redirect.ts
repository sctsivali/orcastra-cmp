/**
 * Where an auth redirect points when the `authorized` callback refuses a page.
 *
 * important: next-auth's `handleAuth` parses the `Location` of any Response the callback
 * returns with `new URL(location)` (node_modules/next-auth/lib/index.js, isSameAuthAction),
 * so the value must stay absolute; a relative path throws and 500s every signed-out page load.
 *
 * With NEXTAUTH_URL set, `reqWithEnvURL` rewrites the origin next-auth hands the callback to the
 * public one, so a loopback liveness probe would be redirected to the edge in front of the
 * container. The `Host` header survives the rewrite, so a request that arrived over loopback is
 * answered with a loopback redirect. Only loopback hosts are reflected, so this is not an open
 * redirect. The scheme is the one the request arrived with: the probe asks over plain HTTP, while
 * a browser on an SSH tunnel (https://localhost:6969) comes through the TLS edge, which sends
 * `X-Forwarded-Proto: https`.
 */

// important: match the whole header, port included. A prefix match admits "[::1]@evil.com"
// (cut at the first "]") and reflects the raw header, which makes this an open redirect.
const LOOPBACK_HOST = /^(?:localhost|127\.\d{1,3}\.\d{1,3}\.\d{1,3}|\[::1\])(?::\d{1,5})?$/;

export function isLoopbackHost(hostHeader: string | null | undefined): boolean {
  if (!hostHeader) return false;
  return LOOPBACK_HOST.test(hostHeader.trim().toLowerCase());
}

/** "https" when the first hop says the request arrived over TLS, else "http". */
function arrivedScheme(forwardedProto: string | null): "http" | "https" {
  return forwardedProto?.split(",")[0].trim().toLowerCase() === "https" ? "https" : "http";
}

/** The origin a redirect should carry: the request's own loopback host, else the app origin. */
export function redirectOrigin(nextUrl: URL, headers: Headers | null | undefined): string {
  const host = headers?.get("host") ?? null;
  if (!isLoopbackHost(host)) return nextUrl.origin;
  // The pattern admits a port above 65535 or an octet above 255, which no URL can hold; such a
  // Host keeps the app origin rather than throwing a 500 from the redirect.
  try {
    return new URL(`${arrivedScheme(headers!.get("x-forwarded-proto"))}://${host!.trim()}`).origin;
  } catch {
    return nextUrl.origin;
  }
}

/** An absolute redirect URL for `pathname` on the origin the request should stay on. */
export function redirectTo(
  nextUrl: URL,
  headers: Headers | null | undefined,
  pathname: string,
  params?: Record<string, string>
): URL {
  const origin = redirectOrigin(nextUrl, headers);
  let target = new URL(pathname, origin);
  // A path that resolves to another origin ("//host") is never followed, whoever produced it.
  if (target.origin !== new URL(origin).origin) target = new URL("/", origin);
  for (const [key, value] of Object.entries(params ?? {})) {
    target.searchParams.set(key, value);
  }
  return target;
}

/** The page to return to after sign-in, relative so it resolves on whichever origin signs in. */
export function callbackPath(nextUrl: URL): string {
  return `${nextUrl.pathname}${nextUrl.search}`;
}

// A throwaway origin to resolve a relative candidate against. Anything that resolves elsewhere
// ("//host", "/\host", a scheme, tab or newline tricks the URL parser strips) was never a path here.
const PATH_PROBE_ORIGIN = "http://callback.invalid";

/**
 * `raw` as a same-origin page to return to after sign-in, normalized, or null.
 *
 * important: the value redirected to is the one this parsed, never `raw` itself, so what was
 * checked is what is followed. `origin` admits an absolute URL on that origin, which next-auth's
 * own `/api/auth/signin` hands over; without it only a path is accepted. The auth pages and the
 * API are never a destination: one loops back here, the other is not a page.
 */
export function safeCallbackPath(raw: string | null | undefined, origin?: string): string | null {
  if (!raw) return null;
  const base = origin ?? PATH_PROBE_ORIGIN;
  const isOwnUrl = !!origin && (raw === origin || raw.startsWith(`${origin}/`) || raw.startsWith(`${origin}?`));
  if (!raw.startsWith("/") && !isOwnUrl) return null;
  let url: URL;
  try {
    url = new URL(raw, base);
  } catch {
    return null;
  }
  if (url.origin !== base) return null;
  // important: dot segments are folded after the origin is fixed, so "/.//evil.com",
  // "/a/..//evil.com" and "/%2e//evil.com" all parse as this origin with the path "//evil.com",
  // and that path, followed as a Location, is a scheme-relative URL to another host.
  if (url.pathname.startsWith("//")) return null;
  if (/^\/(?:auth|api)(?:\/|$)/i.test(url.pathname)) return null;
  return `${url.pathname}${url.search}${url.hash}`;
}
