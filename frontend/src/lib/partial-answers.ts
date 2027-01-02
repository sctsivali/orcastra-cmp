/** The part of a tag save's answer this reads (BulkTagAssignResponse). */
interface TagSave {
  success: boolean;
  assigned_tags: string[];
  failed_tags: string[];
}

/**
 * Why a tag save did not fully land, or null when it did. The server answers 200 either way,
 * because one name no tag can have does not undo the others.
 */
export function unsavedTags(result: TagSave): string | null {
  if (result.success) return null;
  const names = result.failed_tags.join(", ");
  return result.assigned_tags.length === 0
    ? `No tag was changed. Could not save: ${names}.`
    : `Could not save: ${names}. The other tags were saved.`;
}

/**
 * The commands that end the trust a cluster may still hold, when its deletion ended unfinished.
 * Null for every other error.
 */
export function unfinishedDeletion(error: unknown): string[] | null {
  const detail = (error as { detail?: unknown } | null)?.detail;
  if (typeof detail !== "object" || detail === null) return null;
  const { code, commands } = detail as { code?: unknown; commands?: unknown };
  if (code !== "cluster_delete_incomplete") return null;
  return Array.isArray(commands) ? commands.filter((line): line is string => typeof line === "string") : [];
}
