/** Mini's own API: operators, the caller's certificate, the audit log, and the sign-in status. */

import { API_URL, authHeaders, fetchAPI } from "@/lib/api";
import type { EndedAccessEntry } from "@/types/api";

export type OperatorRole = "admin" | "partner" | "tenant";

export interface CertificateView {
  fingerprint: string;
  common_name: string;
  status: "active" | "revoked" | "superseded";
  not_after: string | null;
  created_at: string;
  last_used_at: string | null;
  renewed_from_fingerprint: string | null;
}

export interface Operator {
  uuid: string;
  email: string;
  display_name: string | null;
  role: OperatorRole;
  status: "active" | "revoked" | "deleted";
  owner_org_id: number | null;
  owner_org_name: string | null;
  issued_by: string | null;
  last_login_at: string | null;
  created_at: string;
  expires_at: string | null;
  expiring: boolean;
  certificates: CertificateView[];
  manageable: boolean;
}

/** Somebody in an organization. partner runs it; tenant is in it. */
export interface OrganizationPerson {
  user_email: string;
  display_name: string | null;
  role: "partner" | "tenant";
  /** They created it, so they run it whatever their role in it says. */
  creator: boolean;
  /** Null when no operator signs in with this address. */
  operator_uuid: string | null;
  operator_role: OperatorRole | null;
  operator_status: Operator["status"] | null;
  /** The caller may not read about this operator, so the three above are null either way. */
  operator_hidden?: boolean;
  removable: boolean;
}

export interface OperatorOrganization {
  id: number;
  name: string;
  slug: string;
  description: string | null;
  /** The caller decides who is in it and which clusters it has. */
  manageable: boolean;
  members: OrganizationPerson[];
  clusters: { cluster_id: string; kind: "registered" | "granted" | "bound" }[];
}

/** A sign-in certificate somebody issued for another operator, so they hold its key. */
export interface IssuedCertificate {
  operator_email: string;
  display_name: string | null;
  fingerprint: string;
  not_after: string | null;
  /** The caller signed in with it. It is never ended with the others. */
  current: boolean;
  /** Another organization manages this operator, so only an Administrator can end it. */
  manageable: boolean;
}

export interface IssueRequest {
  email: string;
  display_name?: string;
  role: OperatorRole;
  organization_id?: number | null;
  ttl_days?: number;
}

/** A one-time .p12 bundle and the password that opens it. */
export interface IssuedBundle {
  blob: Blob;
  filename: string;
  password: string;
  operatorUuid: string;
}

export interface MyCertificate {
  email: string;
  display_name: string | null;
  role: OperatorRole;
  fingerprint: string | null;
  common_name: string | null;
  not_after: string | null;
  days_left: number | null;
  expiring: boolean;
  renew_available: boolean;
  renew_opens_at: string | null;
  other_active_certificates: number;
}

export interface CertStatus {
  certificate_presented: boolean;
  enrolled: boolean;
  active: boolean;
  fingerprint: string | null;
  common_name: string | null;
  expires_at: string | null;
  bootstrap_available: boolean;
}

export interface AuditRow {
  id: number;
  event_id: string;
  occurred_at: string;
  actor_email: string | null;
  actor_role: string | null;
  action: string;
  category: string | null;
  severity: string | null;
  result: string | null;
  target_type: string | null;
  target_id: string | null;
  target_host: string | null;
  target_project: string | null;
  source_ip: string | null;
  request_id: string | null;
  details: Record<string, unknown> | null;
}

export interface AuditPage {
  items: AuditRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface AuditVerifyReport {
  valid: boolean;
  checked: number;
  broken_at_id: number | null;
  count: number;
  max_id: number;
  head_hash: string | null;
  pruned_through_id: number;
  note: string | null;
}

export interface AuditStatus {
  retention_days: number;
  rows: number;
  oldest: string | null;
  pruned_through_id: number;
  last_verified_max_id: number;
  writer: { running: boolean; dropped: number; failed: number; last_error: string | null };
}

export interface AuditQuery {
  page?: number;
  page_size?: number;
  action?: string;
  actor?: string;
  result?: string;
  start?: string;
  end?: string;
}

/** The message a refused request carries, with the next step the backend put in it. */
export async function errorText(response: Response, fallback: string): Promise<string> {
  try {
    const body = await response.json();
    const detail = body?.detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail.message === "string") return detail.message;
  } catch {
    // not JSON
  }
  return fallback;
}

async function bundle(path: string, init: RequestInit, fallback: string): Promise<IssuedBundle> {
  const response = await fetch(`${API_URL}${path}`, {
    ...init,
    headers: { ...authHeaders(), ...(init.body ? { "content-type": "application/json" } : {}) },
    cache: "no-store",
  });
  if (!response.ok) throw new Error(await errorText(response, fallback));
  const password = response.headers.get("x-p12-password") ?? "";
  const disposition = response.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "certificate.p12";
  if (!password) throw new Error("The certificate arrived without its password. Issue it again.");
  return { blob: await response.blob(), filename, password, operatorUuid: response.headers.get("x-operator-uuid") ?? "" };
}

function query(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const miniApi = {
  listOperators: (status?: string) => fetchAPI<Operator[]>(`/operators${query({ status })}`),
  issueOperator: (request: IssueRequest) =>
    bundle("/operators", { method: "POST", body: JSON.stringify(request) }, "The certificate could not be issued."),
  updateOperator: (uuid: string, change: {
    role?: OperatorRole; status?: "active" | "revoked"; display_name?: string; end_issued_certificates?: boolean;
  }) =>
    fetchAPI<Operator>(`/operators/${encodeURIComponent(uuid)}`, { method: "PATCH", body: JSON.stringify(change) }),
  reissueCertificate: (uuid: string) =>
    bundle(`/operators/${encodeURIComponent(uuid)}/certificates`, { method: "POST" }, "The certificate could not be issued."),
  revokeCertificate: (uuid: string, fingerprint: string) =>
    fetchAPI<Operator>(`/operators/${encodeURIComponent(uuid)}/certificates/${encodeURIComponent(fingerprint)}`, { method: "DELETE" }),
  deleteOperator: (uuid: string, endIssued?: boolean) =>
    fetchAPI<Operator>(`/operators/${encodeURIComponent(uuid)}${query({ end_issued_certificates: endIssued ? "true" : undefined })}`, { method: "DELETE" }),
  restoreOperator: (uuid: string) => fetchAPI<Operator>(`/operators/${encodeURIComponent(uuid)}/restore`, { method: "POST" }),

  listOrganizations: () => fetchAPI<OperatorOrganization[]>("/operators/organizations"),
  /** Add an operator to an organization, or change what they are there. */
  placeOperator: (uuid: string, organizationId: number, role: "partner" | "tenant", endIssued?: boolean) =>
    fetchAPI<{ user_email: string; organization_id: number; role: string; certificates_ended?: number }>(
      `/operators/${encodeURIComponent(uuid)}/organizations/${organizationId}`,
      { method: "PUT", body: JSON.stringify({ role, ...(endIssued ? { end_issued_certificates: true } : {}) }) },
    ),
  /** What somebody issued for others and could not issue any more after this change. */
  listIssuedCertificates: ({ email, role, organizationId }: { email: string; role?: OperatorRole; organizationId?: number }) =>
    fetchAPI<IssuedCertificate[]>(`/operators/issued-certificates${query({ email, role, organization_id: organizationId })}`),
  /** Removes somebody who could issue certificates there, and ends those or puts on record that they stay. */
  removeIssuer: (organizationId: number, email: string, endIssued: boolean) =>
    fetchAPI<void>(`/operators/organizations/${organizationId}/members/${encodeURIComponent(email)}${query({ end_issued_certificates: String(endIssued) })}`, { method: "DELETE" }),
  listEndedAccess: () => fetchAPI<EndedAccessEntry[]>("/operators/ended-access"),

  myCertificate: () => fetchAPI<MyCertificate>("/me/certificate"),
  renewMyCertificate: () => bundle("/me/certificate/renew", { method: "POST" }, "The certificate could not be renewed."),

  auditLog: (q: AuditQuery) => fetchAPI<AuditPage>(`/audit-log${query({ ...q })}`),
  auditStatus: () => fetchAPI<AuditStatus>("/audit-log/status"),
  verifyAudit: () => fetchAPI<AuditVerifyReport>("/audit-log/verify", {}, 300_000),
  auditExportUrl: (format: "csv" | "json", q: AuditQuery) => `${API_URL}/audit-log/export${query({ format, ...q })}`,
};

/** Save a downloaded bundle under its own name. */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 30_000);
}
