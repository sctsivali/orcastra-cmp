import { ServerResponse } from "node:http";

// Next compresses its own pages but never a route handler's answer: its adapter stores each header
// as a one-element array, and the bundled compression middleware only reads a string content type.
// So on a deployment with no compressing edge in front, the instance list crossed the network at
// five times its size. Handing over the string for the answers below is all that middleware needs.
//
// important: opt-in per answer. Only a GET of JSON under /api/v1 qualifies: an event stream or a
// download would sit in the compressor's buffer, and an answer that carries a secret must not have
// a length that depends on its content (BREACH). A path is left alone when any word below is in it:
// endpoints about secrets, and those whose free-form LXD config can hold one. The session cookie is
// SameSite=Lax, so another site cannot make the repeated reads that attack needs either way.
const SECRET_PATH = /auth|credential|key|secret|token|ticket|cert|vault|share|break-glass|console|profile|network/i;
const JSON_TYPE = /^application\/json\b/i;
const INSTALLED = Symbol.for("orcastra.compress-api-json");

export function mayCompressApiAnswer(method: string | undefined, url: string | undefined): boolean {
  if (method !== "GET" || !url?.startsWith("/api/v1/")) return false;
  const path = url.split("?", 1)[0];
  let decoded: string;
  try {
    decoded = decodeURIComponent(path);
  } catch {
    return false;
  }
  return !SECRET_PATH.test(decoded);
}

export function installApiJsonCompression(): void {
  const prototype = ServerResponse.prototype as ServerResponse & { [INSTALLED]?: true };
  if (prototype[INSTALLED]) return;
  prototype[INSTALLED] = true;
  const setHeader = prototype.setHeader;
  prototype.setHeader = function setHeaderForCompression(name, value) {
    if (
      Array.isArray(value) &&
      value.length === 1 &&
      name.toLowerCase() === "content-type" &&
      JSON_TYPE.test(value[0]) &&
      mayCompressApiAnswer(this.req?.method, this.req?.url)
    ) {
      return setHeader.call(this, name, value[0]);
    }
    return setHeader.call(this, name, value);
  };
}
