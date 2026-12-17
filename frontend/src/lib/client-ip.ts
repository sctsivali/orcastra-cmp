/**
 * The browser's address as the edge in front of this server reports it, when the deployment says
 * that edge can be trusted. Shared by the /api/v1 proxy and the sign-in report, so both name the
 * same address by the same rule.
 */

// important: off unless a deployment opts in. The headers below are read off the inbound request
// and re-emitted as `x-orcastra-client-ip`, which the backend trusts first because this container
// sits inside the default trusted-proxy CIDRs. This port is also reachable from the internet,
// where the value is whatever the caller typed: an unauthenticated caller could choose the address
// the backend rate-limits on and writes to the audit trail, and rotate it to escape the per-IP
// bucket. A browser sends no X-Forwarded-For, so dashboard traffic loses nothing. Set
// FORWARD_CLIENT_IP_HEADERS=true only behind a trusted reverse proxy that sets these headers.
export const FORWARD_CLIENT_IP_HEADERS = process.env.FORWARD_CLIENT_IP_HEADERS === "true";
const TRUSTED_CLIENT_IP_HEADERS = (
  process.env.TRUSTED_CLIENT_IP_HEADERS || "cf-connecting-ip,true-client-ip,cf-connecting-ipv6,x-forwarded-for,x-real-ip"
)
  .split(",")
  .map((headerName) => headerName.trim().toLowerCase())
  .filter(Boolean);

function isPrivateIpv4(candidate: string): boolean {
  const parts = candidate.split(".").map((part) => Number(part));
  if (parts.length !== 4 || parts.some((part) => !Number.isInteger(part) || part < 0 || part > 255)) {
    return true;
  }

  const [first, second] = parts;
  return (
    first === 0 ||
    first === 10 ||
    first === 127 ||
    first >= 224 ||
    (first === 100 && second >= 64 && second <= 127) ||
    (first === 169 && second === 254) ||
    (first === 172 && second >= 16 && second <= 31) ||
    (first === 192 && second === 168)
  );
}

function isPrivateIpv6(candidate: string): boolean {
  const normalized = candidate.toLowerCase();
  return (
    normalized === "::1" ||
    normalized === "::" ||
    normalized.startsWith("fc") ||
    normalized.startsWith("fd") ||
    normalized.startsWith("fe80:")
  );
}

function firstIpHeaderValue(value: string | null): string | null {
  if (!value) return null;
  return value.split(",")[0]?.trim() || null;
}

/**
 * The address a header names for the client. X-Forwarded-For is appended to by each proxy, so its
 * leftmost entry is whatever the client wrote; the rightmost is what the proxy in front of this
 * server saw. The other headers carry one address, set by the edge.
 */
function clientIpHeaderValue(headerName: string, value: string | null): string | null {
  if (!value) return null;
  if (headerName !== "x-forwarded-for") return firstIpHeaderValue(value);
  const entries = value.split(",").map((part) => part.trim()).filter(Boolean);
  return entries[entries.length - 1] ?? null;
}

function isValidPublicIpHeader(value: string | null): value is string {
  const candidate = firstIpHeaderValue(value);
  if (!candidate || candidate.length > 45) return false;
  return /^[0-9a-f:.]+$/i.test(candidate);
}

export function trustedForwardedClientIp(headers: Headers): { ip: string; source: string } | null {
  for (const headerName of TRUSTED_CLIENT_IP_HEADERS) {
    const candidate = clientIpHeaderValue(headerName, headers.get(headerName));
    if (!isValidPublicIpHeader(candidate)) continue;
    if (candidate.includes(".") && candidate.includes(":")) continue;
    if (candidate.includes(":")) {
      if (isPrivateIpv6(candidate)) continue;
    } else if (isPrivateIpv4(candidate)) {
      continue;
    }
    return { ip: candidate, source: headerName };
  }

  return null;
}
