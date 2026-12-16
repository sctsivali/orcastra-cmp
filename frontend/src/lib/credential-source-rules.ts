import type { CredentialSourceFormat } from "@/types/credential-sources";

/**
 * The App Credentials rules, mirrored from backend/app/services/instance_credentials/sources.py so
 * the form can say what is wrong before a round trip. The server stays the authority: anything
 * this lets through that the server refuses is shown from its answer.
 */
export const SOURCE_LIMITS = {
  idMax: 63,
  labelMax: 100,
  descriptionMax: 500,
  pathBytes: 1024,
  keysMax: 20,
  jsonDepth: 6,
  /** The largest file a read accepts (reader.MAX_FILE_BYTES). */
  fileBytes: 64 * 1024,
} as const;

const ID_RE = /^[a-z0-9][a-z0-9._-]{0,62}$/;
const ENV_KEY_RE = /^[A-Za-z_][A-Za-z0-9_]{0,127}$/;
const SEGMENT_RE = /^[A-Za-z0-9_-]{1,64}$/;
// Controls, format characters (bidi, zero-width), line and paragraph separators, surrogates and
// private use: the same categories the server refuses.
const UNPRINTABLE_RE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}\p{Co}]/u;
const REFUSED_ROOTS = ["/proc", "/sys", "/dev"];

export const KEY_SHAPE: Record<CredentialSourceFormat, string> = {
  env: "a variable name: letters, digits and underscore, not starting with a digit",
  json: `a property name, or a dotted path of up to ${SOURCE_LIMITS.jsonDepth} names`,
  ini: "a key name, or section.key",
};

/** A first suggestion for the id, from the label, while the operator has not typed one. */
export function suggestId(label: string): string {
  return label
    .normalize("NFKD")
    .replace(/\p{M}+/gu, "")
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, "-")
    .replace(/^[^a-z0-9]+/, "")
    .slice(0, SOURCE_LIMITS.idMax)
    .replace(/[._-]+$/, "");
}

export function idError(id: string): string | null {
  if (!id) return "Enter an id.";
  if (!ID_RE.test(id)) {
    return "Use 1 to 63 lowercase letters, digits, dots, hyphens or underscores, starting with a letter or digit.";
  }
  return null;
}

export function labelError(label: string): string | null {
  const text = label.trim();
  if (!text) return "Enter a label.";
  if (text.length > SOURCE_LIMITS.labelMax) return `Use at most ${SOURCE_LIMITS.labelMax} characters.`;
  if (UNPRINTABLE_RE.test(text)) return "Remove control or invisible characters.";
  return null;
}

export function descriptionError(description: string): string | null {
  const text = description.trim();
  if (text.length > SOURCE_LIMITS.descriptionMax) return `Use at most ${SOURCE_LIMITS.descriptionMax} characters.`;
  if (UNPRINTABLE_RE.test(text)) return "Remove control or invisible characters.";
  return null;
}

export function pathError(path: string): string | null {
  if (!path) return "Enter the file's path inside the instance.";
  if (!path.startsWith("/") || path.startsWith("//")) return "Use an absolute path that starts with a single /.";
  if (new TextEncoder().encode(path).length > SOURCE_LIMITS.pathBytes) {
    return `Use at most ${SOURCE_LIMITS.pathBytes} bytes.`;
  }
  if (UNPRINTABLE_RE.test(path) || path !== path.trim()) {
    return "Remove control characters and leading or trailing spaces.";
  }
  // The plain form only, as posixpath.normpath would leave it: the path the operator reads in
  // the audit trail is the one the guest opens.
  const segments = path.slice(1).split("/");
  if (path.endsWith("/") || segments.some((part) => part === "" || part === "." || part === "..")) {
    return "Name a file in its plain form: no trailing slash, and no ., .. or doubled slashes.";
  }
  const root = REFUSED_ROOTS.find((prefix) => path === prefix || path.startsWith(`${prefix}/`));
  if (root) return `Choose a path outside ${root}, which holds no application files.`;
  return null;
}

/** The keys as typed: one per line, commas also accepted, blanks ignored. */
export function parseKeys(text: string): string[] {
  return text
    .split(/[\n,]/)
    .map((key) => key.trim())
    .filter(Boolean);
}

function validKey(format: CredentialSourceFormat, key: string): boolean {
  if (format === "env") return ENV_KEY_RE.test(key);
  const segments = key.split(".");
  if (format === "json") {
    return segments.length <= SOURCE_LIMITS.jsonDepth && segments.every((part) => SEGMENT_RE.test(part));
  }
  return (segments.length === 1 || segments.length === 2) && segments.every((part) => SEGMENT_RE.test(part));
}

export function keysError(format: CredentialSourceFormat, keys: string[]): string | null {
  if (keys.length === 0) return "Name at least one key to return.";
  if (keys.length > SOURCE_LIMITS.keysMax) return `Name at most ${SOURCE_LIMITS.keysMax} keys.`;
  const seen = new Set<string>();
  for (const key of keys) {
    if (!validKey(format, key)) return `“${key}” is not a valid ${format} key. Use ${KEY_SHAPE[format]}.`;
    if (seen.has(key)) return `“${key}” is listed twice.`;
    seen.add(key);
  }
  return null;
}

/** What each format looks like, for the hint under the fields. Placeholder values only. */
export const FORMAT_EXAMPLE: Record<CredentialSourceFormat, { label: string; path: string; file: string; keys: string[] }> = {
  env: {
    label: "Env File",
    path: "/opt/app/credentials.env",
    file: "ADMIN_USER=admin\nADMIN_PASSWORD=<generated>",
    keys: ["ADMIN_USER", "ADMIN_PASSWORD"],
  },
  json: {
    label: "JSON",
    path: "/var/lib/app/initial-credentials.json",
    file: '{ "admin": { "username": "admin", "password": "<generated>" } }',
    keys: ["admin.username", "admin.password"],
  },
  ini: {
    label: "INI",
    path: "/etc/app/credentials.ini",
    file: "[admin]\nuser = admin\npassword = <generated>",
    keys: ["admin.user", "admin.password"],
  },
};
