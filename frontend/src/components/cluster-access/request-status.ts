import type { AccessRequestToAnswer } from "@/lib/cluster-access";
import type { BadgeTone } from "@/components/ui/badge";
import { formatDate, formatDateTime } from "@/lib/utils";

// Why OrcaHub, or the wait for it, did not finish an approval, and what the person reading this can
// do. Keys are backend services/cluster_access reasons.
const REASONS: Record<string, string> = {
  approver_not_allowed:
    "OrcaHub says the person who approved is not a partner of this organization there. A partner can press Retry.",
  approver_email_unverified: "The person who approved has to verify their email in OrcaHub, then press Retry.",
  requester_no_account:
    "OrcaHub has no account for this email address. Ask them to create one, then press Retry.",
  requester_not_eligible: "OrcaHub did not accept this person and does not say why. Ask an OrcaHub administrator.",
  organization_mismatch:
    "This organization's OrcaHub connection belongs to another organization there. Check its key under Settings, Integrations.",
  organization_unavailable: "The organization is suspended or closed in OrcaHub.",
  not_connected: "This organization is no longer connected to OrcaHub.",
  signature_refused: "OrcaHub refused the signature on this approval. Check the connection under Settings, Integrations.",
  not_supported: "OrcaHub could not read this approval. It may run an older version.",
  invalid_role: "OrcaHub could not read this approval. It may run an older version.",
  no_usable_key:
    "None of this organization's OrcaHub connections could be used for 24 hours. Check them under Settings, Integrations, then press Retry.",
  not_delivered: "OrcaHub did not answer for 24 hours. Press Retry once it is back.",
  member_not_arrived:
    "OrcaHub confirmed this, but the member did not arrive here within 24 hours. Check the connection, then press Retry.",
  invitation_expired: "They did not accept the OrcaHub invitation in time. Retry sends a new one.",
  lower_invitation:
    "An older OrcaHub invitation with a lower role is in the way. Cancel it in OrcaHub, then press Retry.",
  lower_role:
    "They are already in this organization in OrcaHub with a lower role. Change the role there, then press Retry.",
  email_case:
    "OrcaHub spells their email address with different capital letters, so the two accounts do not match. Ask an OrcaHub administrator.",
  identity_changed: "This email address now belongs to another account than the one that asked. Close the request.",
  removed:
    "They were removed from this organization after the approval. Press Retry only if they should be in it again.",
  cluster_changed:
    "The cluster was registered again, or left the organization, after this request. Close it; they can ask again.",
};

export interface RequestStatus {
  label: string;
  tone: BadgeTone;
  note?: string;
}

/** Where a request stands, for the people who run the cluster. */
export function requestStatus(request: AccessRequestToAnswer): RequestStatus {
  switch (request.state) {
    case "pending":
      return {
        label: "Needs Your Answer",
        tone: "caution",
        note: `${request.has_view_only ? "Has View Only now. " : ""}Expires on ${formatDate(request.expires_at)}.`,
      };
    case "delivering":
      if (request.reason === "no_usable_key") {
        return {
          label: "Sending to OrcaHub",
          tone: "caution",
          note: "None of this organization's OrcaHub connections can be used right now. Check them under Settings, Integrations. It is sent again on its own.",
        };
      }
      return { label: "Sending to OrcaHub", tone: "neutral", note: "Approved. OrcaHub has not answered yet." };
    case "waiting":
      if (request.outcome === "invited") {
        return {
          label: "Invitation Sent",
          tone: "neutral",
          note: request.invitation_expires_at
            ? `They have to accept OrcaHub's invitation before ${formatDateTime(request.invitation_expires_at)}.`
            : "They have to accept OrcaHub's invitation.",
        };
      }
      if (request.roster_push === "off") {
        return {
          label: "Waiting for OrcaHub",
          tone: "caution",
          note: "OrcaHub added them, but does not send member changes here on its own. Sync the organization under Settings, Integrations.",
        };
      }
      return request.slow
        ? {
            label: "Waiting for OrcaHub",
            tone: "caution",
            note: "OrcaHub added them over an hour ago, but the member has not arrived here. Retry asks it to send the list again.",
          }
        : {
            label: "Waiting for OrcaHub",
            tone: "neutral",
            note: "OrcaHub added them. The member usually arrives here in a few minutes.",
          };
    default:
      return {
        label: "Not Finished",
        tone: "negative",
        note: (request.reason && REASONS[request.reason]) || "OrcaHub did not finish this approval.",
      };
  }
}
