/** The guest file formats a credential source can name. Mirrors backend CREDENTIAL_SOURCE_FORMATS. */
export const CREDENTIAL_SOURCE_FORMATS = ["env", "json", "ini"] as const;
export type CredentialSourceFormat = (typeof CREDENTIAL_SOURCE_FORMATS)[number];

/** One allow-listed guest file an integration key may read keys from (Administrator view). */
export interface CredentialSource {
  id: string;
  label: string;
  description: string | null;
  path: string;
  format: CredentialSourceFormat;
  keys: string[];
  enabled: boolean;
  created_by: string | null;
  created_at: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

export interface CredentialSourceList {
  sources: CredentialSource[];
  /** How many sources the deployment may hold. */
  limit: number;
}

/** What an administrator edits. The id is chosen once, at creation. */
export interface CredentialSourceFields {
  label: string;
  description: string | null;
  path: string;
  format: CredentialSourceFormat;
  keys: string[];
  enabled: boolean;
}

export interface CredentialSourceCreate extends CredentialSourceFields {
  id: string;
}

export interface CredentialSourceTestRequest {
  cluster_id: string;
  project: string;
  instance: string;
}

/** A test read's verdict: key names only, never a value. */
export interface CredentialSourceTestResult {
  ready: boolean;
  /** not_ready clears once the app writes its file; unreadable needs the source or the guest fixed. */
  state: "ready" | "not_ready" | "unreadable";
  reason: string | null;
  message: string;
  found_keys: string[];
  missing_keys: string[];
}
