import {
  LayoutGrid,
  Activity,
  Box,
  MonitorPlay,
  Terminal,
  Monitor,
  SlidersHorizontal,
  Image as ImageIcon,
  Network,
  Shield,
  Globe,
  Database,
  HardDrive,
  Disc,
  Server,
  Boxes,
  Cpu,
  Cog,
  AlertTriangle,
  UserCircle,
  Users,
  MapPin,
  Blocks,
  History,
  ArrowLeftRight,
  HeartPulse,
} from "lucide-react";
import type { NavGroup, NavItem, PermissionFlags, RoleGate } from "./types";
import { EDITION_NAV_GROUPS } from "./edition-nav";

// Single source of truth for the sidebar information architecture. Pinned top-level
// destinations plus titled groups (Compute / Networking / Storage / Cluster / Access /
// Platform). Gates are data: the renderer never sees role logic, it receives an
// already-filtered tree.
//
// There is no runtime deploymentMode gate. An edition built from its own branch adds its groups
// through edition-nav.ts (withEditionGroups below); nothing is read from the environment.
export const NAV_GROUPS: NavGroup[] = [
  {
    id: "top",
    items: [
      { id: "overview", label: "Overview", href: "/inventory", icon: LayoutGrid },
      { id: "monitoring", label: "Monitoring", href: "/inventory/monitoring", icon: Activity },
    ],
  },
  {
    id: "compute",
    label: "Compute",
    icon: Box,
    items: [
      { id: "instances", label: "Instances", href: "/inventory/instances", icon: Box },
      { id: "sessions", label: "Sessions", href: "/inventory/sessions", icon: MonitorPlay, role: "tenant" },
      { id: "terminals", label: "Terminals", icon: Terminal, role: "tenant", render: "terminal-menu", indent: true },
      { id: "consoles", label: "Consoles", icon: Monitor, role: "tenant", render: "console-menu", indent: true },
      { id: "profiles", label: "Profiles", href: "/inventory/profiles", icon: SlidersHorizontal },
      { id: "images", label: "Images", href: "/inventory/images", icon: ImageIcon },
      // Operator restore points. Partner-gated because this console manages maintenance
      // snapshots, not the metered snapshot product a tenant buys upstream.
      { id: "snapshots", label: "Snapshots", href: "/inventory/snapshots", icon: History, role: "partner" },
    ],
  },
  {
    id: "networking",
    label: "Networking",
    icon: Network,
    items: [
      { id: "networks", label: "Networks", href: "/inventory/networks", icon: Network },
      { id: "acls", label: "ACLs", href: "/inventory/network-acls", icon: Shield },
      { id: "ipam", label: "IPAM", href: "/inventory/ipam", icon: Globe },
    ],
  },
  {
    id: "storage",
    label: "Storage",
    icon: Database,
    items: [
      { id: "pools", label: "Pools", href: "/inventory/storage-pools", icon: Database },
      { id: "volumes", label: "Volumes", href: "/inventory/storage-volumes", icon: HardDrive },
      // ISO Images reads from the storage-volumes query with no arguments, so it warms the
      // same cache key rather than needing a prefetch entry of its own.
      {
        id: "iso-images",
        label: "ISO Images",
        href: "/inventory/iso-images",
        icon: Disc,
        prefetchKey: "/inventory/storage-volumes",
      },
    ],
  },
  {
    id: "cluster",
    label: "Cluster",
    icon: Server,
    role: "partner",
    items: [
      { id: "clusters", label: "Clusters", href: "/inventory/clusters", icon: Server },
      { id: "members", label: "Members", href: "/inventory/clustering/members", icon: Boxes },
      { id: "server", label: "Server", href: "/inventory/server", icon: Cpu },
      { id: "operations", label: "Operations", href: "/inventory/operations", icon: Cog },
      { id: "migrations", label: "Migrations", href: "/inventory/migrations", icon: ArrowLeftRight },
      { id: "warnings", label: "Warnings", href: "/inventory/warnings", icon: AlertTriangle },
      // The dashboard's own dependencies (Vault, logging, IdP, Postgres, Redis, disk), kept apart
      // from the clusters' warnings above. Admin only: it names internal addresses and unseals Vault.
      { id: "host-health", label: "Host Health", href: "/inventory/warnings/host-health", icon: HeartPulse, role: "admin", indent: true, badge: "host-health" },
    ],
  },
  {
    id: "access",
    label: "Access",
    icon: Users,
    role: "partner",
    items: [
      { id: "identities", label: "Identities", href: "/inventory/identities", icon: UserCircle },
      { id: "groups", label: "Groups", href: "/inventory/groups", icon: Users },
    ],
  },
  {
    id: "platform",
    label: "Platform",
    icon: Blocks,
    items: [
      { id: "regions", label: "Regions", href: "/regions", icon: MapPin },
      { id: "technologies", label: "Technologies", href: "/technologies", icon: Blocks },
    ],
  },
];

function roleAllowed(role: RoleGate | undefined, perms: PermissionFlags): boolean {
  if (!role) return true;
  if (role === "admin") return perms.isAdmin;
  if (role === "partner") return perms.isPartner;
  return perms.isTenant;
}

export function itemVisible(item: NavItem, perms: PermissionFlags): boolean {
  return roleAllowed(item.role, perms);
}

// NAV_GROUPS with the edition's groups placed after the group each names (last otherwise).
export function withEditionGroups(base: NavGroup[], extra: NavGroup[] = EDITION_NAV_GROUPS): NavGroup[] {
  if (extra.length === 0) return base;
  const out = [...base];
  for (const group of extra) {
    const at = group.insertAfter ? out.findIndex((g) => g.id === group.insertAfter) : -1;
    if (at < 0) out.push(group);
    else out.splice(at + 1, 0, group);
  }
  return out;
}

// Returns the IA filtered by role; groups with no visible items are dropped.
export function filterGroups(groups: NavGroup[], perms: PermissionFlags): NavGroup[] {
  return groups
    .filter((g) => roleAllowed(g.role, perms))
    .map((g) => ({ ...g, items: g.items.filter((i) => itemVisible(i, perms)) }))
    .filter((g) => g.items.length > 0);
}
