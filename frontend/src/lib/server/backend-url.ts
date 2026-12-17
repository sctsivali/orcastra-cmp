// The Docker-internal backend address for server-side code. The browser has no route to it.
export const INTERNAL_BACKEND_URL =
  process.env.INTERNAL_BACKEND_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  "http://localhost:4050";
