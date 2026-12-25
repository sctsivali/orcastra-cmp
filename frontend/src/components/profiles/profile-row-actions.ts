import { Pencil, Trash2 } from "lucide-react";

import type { RowAction } from "@/components/ui/row-actions";
import type { ProfileInfo } from "@/types/api";
import { plural } from "@/lib/utils";

interface ProfileActionsInput {
  profile: ProfileInfo;
  isReadOnly: boolean;
  /** hooks/use-cluster-access.ts viewOnlyReason for the profile's cluster. */
  viewOnlyReason?: string;
  onEdit: () => void;
  onDelete: () => void;
}

/** The row menu of a profile: edit always, delete with the reason it is unavailable. */
export function profileActions({ profile, isReadOnly, viewOnlyReason, onEdit, onDelete }: ProfileActionsInput): RowAction[] {
  const used = profile.used_by?.length ?? 0;
  const locked = viewOnlyReason ?? (isReadOnly ? "Disabled in read-only mode" : undefined);
  return [
    {
      id: "edit",
      label: "Edit Profile",
      icon: Pencil,
      onSelect: onEdit,
      unavailableReason: locked,
    },
    {
      id: "delete",
      label: "Delete Profile",
      icon: Trash2,
      destructive: true,
      separatorBefore: true,
      onSelect: onDelete,
      unavailableReason:
        locked ??
        (profile.name === "default"
          ? "LXD keeps the default profile in every project"
          : used > 0
            ? `In use by ${plural(used, "instance")}`
            : undefined),
    },
  ];
}
