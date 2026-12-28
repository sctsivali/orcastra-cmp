"use client";

import dynamic from "next/dynamic";

// Large dialogs that most visits never open, kept out of the first load of the pages that offer
// them. Mount one with useOpenedOnce and fetch it ahead with usePreloadWhenIdle.

export const InstanceDetailDialog = dynamic(
  () => import("@/components/instance-detail/instance-detail-dialog").then((mod) => mod.InstanceDetailDialog),
  { ssr: false },
);
export const preloadInstanceDetailDialog = () => import("@/components/instance-detail/instance-detail-dialog");

export const InstanceSpecificationDialog = dynamic(
  () =>
    import("@/components/instance-specification/instance-specification-dialog").then(
      (mod) => mod.InstanceSpecificationDialog,
    ),
  { ssr: false },
);

export const RebuildDialog = dynamic(
  () => import("@/components/rebuild-dialog").then((mod) => mod.RebuildDialog),
  { ssr: false },
);

export const preloadInstanceDialogs = () =>
  Promise.all([
    preloadInstanceDetailDialog(),
    import("@/components/instance-specification/instance-specification-dialog"),
    import("@/components/rebuild-dialog"),
  ]);

export const UnsealVaultDialog = dynamic(
  () => import("@/components/host-health/unseal-vault-dialog").then((mod) => mod.UnsealVaultDialog),
  { ssr: false },
);
export const preloadUnsealVaultDialog = () => import("@/components/host-health/unseal-vault-dialog");

export const TaskDetailDialog = dynamic(
  () => import("@/components/task-panel/task-detail-dialog").then((mod) => mod.TaskDetailDialog),
  { ssr: false },
);
export const TaskCancelDialog = dynamic(
  () => import("@/components/task-panel/task-cancel-dialog").then((mod) => mod.TaskCancelDialog),
  { ssr: false },
);
export const preloadTaskDialogs = () =>
  Promise.all([
    import("@/components/task-panel/task-detail-dialog"),
    import("@/components/task-panel/task-cancel-dialog"),
  ]);
