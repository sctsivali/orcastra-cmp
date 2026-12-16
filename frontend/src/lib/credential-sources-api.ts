import { fetchAPI } from "@/lib/api";
import type {
  CredentialSource,
  CredentialSourceCreate,
  CredentialSourceFields,
  CredentialSourceList,
  CredentialSourceTestRequest,
  CredentialSourceTestResult,
} from "@/types/credential-sources";

const BASE = "/credential-sources";

/** The editable fields of a saved source, as an update sends them back. */
export function fieldsOf(source: CredentialSource): CredentialSourceFields {
  const { label, description, path, format, keys, enabled } = source;
  return { label, description, path, format, keys, enabled };
}
const sourcePath = (id: string) => `${BASE}/${encodeURIComponent(id)}`;

/** The App Credentials allow-list (Administrator). Integration keys read it through their own route. */
export const credentialSourcesAPI = {
  list: () => fetchAPI<CredentialSourceList>(BASE),
  create: (source: CredentialSourceCreate) =>
    fetchAPI<CredentialSource>(BASE, { method: "POST", body: JSON.stringify(source) }),
  update: (id: string, fields: CredentialSourceFields) =>
    fetchAPI<CredentialSource>(sourcePath(id), { method: "PUT", body: JSON.stringify(fields) }),
  delete: (id: string) => fetchAPI<void>(sourcePath(id), { method: "DELETE" }),
  // A guest read can wait on a slow agent; the server bounds it at about 30 seconds.
  test: (id: string, target: CredentialSourceTestRequest) =>
    fetchAPI<CredentialSourceTestResult>(
      `${sourcePath(id)}/test`,
      { method: "POST", body: JSON.stringify(target) },
      40000,
    ),
};
