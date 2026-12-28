import { Rocket, Trash2 } from "lucide-react";
import type { RowAction } from "@/components/ui/row-actions";
import { buildCreateInstanceHref, seedTypeForImage } from "@/components/instance-create/prefill";
import type { ImageRow } from "./image-delete-dialog";

/**
 * The row menu for one image. Both actions are withheld with a reason rather than hidden
 * when the node cannot be reached, the console is read-only or the caller may only view the
 * cluster, so the operator learns why.
 */
export function imageRowActions(input: {
  image: ImageRow;
  unreachable: boolean;
  readOnly: boolean;
  /** hooks/use-cluster-access.ts viewOnlyReason for the image's cluster. */
  viewOnlyReason?: string;
  onCreate: (href: string) => void;
  onDelete: (image: ImageRow) => void;
}): RowAction[] {
  const { image } = input;
  const reason =
    input.viewOnlyReason ??
    (input.readOnly
      ? "Disabled in read-only mode"
      : input.unreachable
        ? `${image.node} is not reachable right now`
        : undefined);
  return [
    {
      id: "create-instance",
      label: "Create Instance",
      icon: Rocket,
      unavailableReason: reason,
      onSelect: () =>
        input.onCreate(
          buildCreateInstanceHref({
            node: image.node,
            type: seedTypeForImage(image.type),
            source: "image",
            image: image.fingerprint,
            // The fingerprint resolves only inside the store that holds it.
            project: image.project,
          }),
        ),
    },
    {
      id: "delete-image",
      label: "Delete Image",
      icon: Trash2,
      destructive: true,
      separatorBefore: true,
      unavailableReason: reason,
      onSelect: () => input.onDelete(image),
    },
  ];
}
