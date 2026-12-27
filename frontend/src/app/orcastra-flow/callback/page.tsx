"use client";

import { LoadingLottiePage } from "@/components/loading-lottie";
import { useRequireRole } from "@/hooks/use-require-role";
import { Role } from "@/types/rbac";
import { OrcastraFlowCallback } from "@/editions/mini/orcastra-flow-view";

// important: Administrators only, here, in auth.ts and on the backend (require_admin).
export default function OrcastraFlowCallbackPage() {
  const { allowed, isResolved } = useRequireRole(Role.ADMIN);
  if (!isResolved) return <LoadingLottiePage />;
  if (!allowed) return null;
  return <OrcastraFlowCallback />;
}
