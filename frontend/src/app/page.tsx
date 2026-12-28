"use client";

import Link from "next/link";
import { Server, Database, Cloud, Zap, Shield, TrendingUp, ArrowRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { useCounterAnimation } from "@/hooks/use-counter-animation";
import { usePersonalization } from "@/components/personalization-provider";
import { DEFAULT_PERSONALIZATION } from "@/types/personalization";
import { usePermissions } from "@/hooks/use-permissions";
import { cssImageUrl } from "@/lib/branding-images";
import { useAllProjects, useInstances, useNodeAvailability } from "@/hooks/use-lxd";
import { EMPTY_VALUE } from "@/components/ui/table-text";
import { IllustrationFallback, IllustrationPanel } from "@/components/illustrations/illustration-frame";
import { ClustersIllustration, InstancesIllustration, RunningIllustration } from "@/components/illustrations/scenes/kpi";
import {
  GetStartedIllustration,
  MonitoringIllustration,
  MultiClusterIllustration,
  PerformanceIllustration,
  ProjectsIllustration,
  ScaleIllustration,
  SecurityIllustration,
  WorkloadsIllustration,
} from "@/components/illustrations/scenes/platform";

const UNREADABLE = "Could not be read";

export default function HomePage() {
  const { settings } = usePersonalization();
  const { isPartner } = usePermissions();
  const appName = settings.branding.appName || DEFAULT_PERSONALIZATION.branding.appName;
  // A seller's own name takes its accent; the built-in Orcastra name is the brand and keeps
  // the brand purple, as the orca loader does.
  const appNameColor =
    appName === DEFAULT_PERSONALIZATION.branding.appName
      ? DEFAULT_PERSONALIZATION.colors.accentColor
      : settings.colors.accentColor || DEFAULT_PERSONALIZATION.colors.accentColor;

  // important: read through the owning hooks. A bare useQuery on the same key with other options
  // makes whether these counters refresh depend on which other component is mounted.
  const { data: nodesData, isLoading: isLoadingNodes, isError: nodesError } = useNodeAvailability();
  const { data: vmsData, isLoading: isLoadingVMs, isError: vmsError } = useInstances();
  const { data: projectsData, isLoading: isLoadingProjects, isError: projectsError } = useAllProjects();
  // A read that failed with nothing cached is not a zero, ex; while Vault is sealed. Each card
  // says it could not be read instead.
  const nodesFailed = nodesError && !nodesData;
  const vmsFailed = vmsError && !vmsData;
  const projectsFailed = projectsError && !projectsData;

  const totalNodes = nodesData?.total_count || 0;
  const connectedNodes = nodesData?.online_count || 0;
  const totalVMs = vmsData?.total || 0;
  const runningVMs = vmsData?.vms?.filter(vm => vm.status === "Running").length || 0;
  const totalProjects = projectsData?.reduce((sum, node) => sum + (node.projects?.length || 0), 0) || 0;

  const animatedTotalNodes = useCounterAnimation(totalNodes, 800);
  const animatedTotalVMs = useCounterAnimation(totalVMs, 800);
  const animatedRunningVMs = useCounterAnimation(runningVMs, 800);
  const animatedTotalProjects = useCounterAnimation(totalProjects, 800);

  // Skeletons per section rather than a full-page loader.
  const isStatsLoading = isLoadingNodes || isLoadingVMs || isLoadingProjects;

  const features = [
    {
      icon: Server,
      illustration: MultiClusterIllustration,
      title: "Multi-Cluster Management",
      description: "Operate clusters across regions from one dashboard",
    },
    {
      icon: Cloud,
      illustration: WorkloadsIllustration,
      title: "Virtual Machines & Containers",
      description: "Provision, inspect, and operate system containers and virtual machines with project-scoped access.",
    },
    {
      icon: Database,
      illustration: MonitoringIllustration,
      title: "Resource Monitoring",
      description: "Track CPU, memory, storage, GPU, and network health from live cluster telemetry.",
    },
    {
      icon: Zap,
      illustration: PerformanceIllustration,
      title: "High Performance",
      description: "Use host-native virtualization, snapshots, and storage backends designed for production workloads.",
    },
    {
      icon: Shield,
      illustration: SecurityIllustration,
      title: "Secure by Design",
      description: "Protect operations with TLS-backed cluster access, scoped API keys, and tenant access policies.",
    },
    {
      icon: TrendingUp,
      illustration: ScaleIllustration,
      title: "Scalable Architecture",
      description: "Organize capacity by clusters, regions, organizations, and projects as your environment grows.",
    },
  ];

  const backgroundImage = settings.background.backgroundImage || '/bg_orcastra-scaled-1.jpg';
  const overlayOpacity = settings.background.backgroundOverlayOpacity / 100;
  const backgroundBlur = settings.background.backgroundBlur;

  return (
    <div className="relative">
      <div className="fixed inset-0 z-0">
        <div 
          className="absolute inset-0 bg-cover bg-center bg-no-repeat"
          style={{ 
            backgroundImage: cssImageUrl(backgroundImage) ?? undefined,
            backgroundAttachment: 'fixed',
            filter: `brightness(1.2) contrast(0.9) blur(${backgroundBlur}px)`,
            transform: backgroundBlur > 0 ? 'scale(1.05)' : 'none', // Prevent blur edge artifacts
          }}
        />
        {/* Overlay at the personalized opacity, for readability. */}
        <div 
          className="absolute inset-0 bg-gradient-to-b from-background via-background to-background"
          style={{ 
            opacity: overlayOpacity,
          }}
        />
      </div>
      
      <div className="relative z-10 container py-8 space-y-12">
        <section className="text-center space-y-6 py-12">
        <div className="space-y-4">
          <h1 className="text-5xl md:text-6xl font-bold tracking-tight">
            Welcome to{" "}
            <span style={{ color: appNameColor }}>{appName}</span>
          </h1>
          <p className="text-xl text-muted-foreground max-w-3xl mx-auto">
            {settings.branding.tagline}
          </p>
          <div className="flex flex-wrap items-center justify-center gap-2 pt-2">
            <Badge variant="outline" className="text-xs">
              Cloud Federation Platform
            </Badge>
            <Badge variant="outline" className="text-xs">
              Built on Open Source
            </Badge>
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-center gap-4 pt-4">
          <Button asChild size="lg" className="gap-2">
            <Link href="/inventory">
              View Inventory
              <ArrowRight className="h-5 w-5" />
            </Link>
          </Button>
          {isPartner && (
          <Button asChild variant="outline" size="lg" className="gap-2">
            <Link href="/register-node">
              Register Cluster
            </Link>
          </Button>
          )}
        </div>
      </section>

      {/* Two a row until xl: at md the sidebar leaves four tiles about 82px wide, which clips
          "Instances" and "connected". */}
      <section className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-6">
        <Card className="illo-kpi">
          <CardHeader className="flex-row items-start justify-between gap-4 space-y-0">
            <div className="min-w-0 space-y-1.5">
              <CardDescription>Total Clusters</CardDescription>
              <CardTitle className="text-4xl">
                {isStatsLoading ? <Skeleton className="h-10 w-12 inline-block" /> : nodesFailed ? EMPTY_VALUE : animatedTotalNodes}
              </CardTitle>
              <p className="pt-1.5 text-sm text-muted-foreground">
                {isStatsLoading ? <Skeleton className="h-4 w-24 inline-block" /> : nodesFailed ? UNREADABLE : `${connectedNodes} connected`}
              </p>
            </div>
            <ClustersIllustration size="sm" />
          </CardHeader>
        </Card>

        <Card className="illo-kpi">
          <CardHeader className="flex-row items-start justify-between gap-4 space-y-0">
            <div className="min-w-0 space-y-1.5">
              <CardDescription>Total Instances</CardDescription>
              <CardTitle className="text-4xl">
                {isStatsLoading ? <Skeleton className="h-10 w-12 inline-block" /> : vmsFailed ? EMPTY_VALUE : animatedTotalVMs}
              </CardTitle>
              <p className="pt-1.5 text-sm text-muted-foreground">
                {vmsFailed ? UNREADABLE : "Across all clusters"}
              </p>
            </div>
            <InstancesIllustration size="sm" />
          </CardHeader>
        </Card>

        <Card className="illo-kpi">
          <CardHeader className="flex-row items-start justify-between gap-4 space-y-0">
            <div className="min-w-0 space-y-1.5">
              <CardDescription>Running</CardDescription>
              <CardTitle className="text-4xl">
                {isStatsLoading ? <Skeleton className="h-10 w-12 inline-block" /> : vmsFailed ? EMPTY_VALUE : animatedRunningVMs}
              </CardTitle>
              <p className="pt-1.5 text-sm text-muted-foreground">
                {vmsFailed ? UNREADABLE : "Active instances"}
              </p>
            </div>
            <RunningIllustration size="sm" />
          </CardHeader>
        </Card>

        <Card className="illo-kpi">
          <CardHeader className="flex-row items-start justify-between gap-4 space-y-0">
            <div className="min-w-0 space-y-1.5">
              <CardDescription>Total Projects</CardDescription>
              <CardTitle className="text-4xl">
                {isStatsLoading ? <Skeleton className="h-10 w-12 inline-block" /> : projectsFailed ? EMPTY_VALUE : animatedTotalProjects}
              </CardTitle>
              <p className="pt-1.5 text-sm text-muted-foreground">
                {projectsFailed ? UNREADABLE : "Configured projects"}
              </p>
            </div>
            <ProjectsIllustration size="sm" />
          </CardHeader>
        </Card>
      </section>

      <section className="space-y-6">
        <div className="text-center space-y-2">
          <h2 className="text-3xl font-bold">Platform Features</h2>
          <p className="text-muted-foreground">
            Production controls for operating hypervisor infrastructure with visibility and scoped access
          </p>
        </div>

        {/* Launcher cards, text beside a poster panel, two a row from xl. The panel's width follows
            the card's own width (illustrations.css, illo-launch). */}
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
          {features.map((feature) => {
            const Icon = feature.icon;
            const Scene = feature.illustration;
            // The card is a flex row so the panel runs its full height. The padding stays on the text:
            // the card's own width is what the panel's container query reads.
            return (
              <Card key={feature.title} className="illo-launch flex overflow-hidden">
                <div className="min-w-0 flex-1 self-center space-y-1.5 p-6">
                  <IllustrationFallback>
                    <Icon className="mb-3 h-9 w-9 text-foreground" aria-hidden="true" />
                  </IllustrationFallback>
                  <CardTitle className="text-lg">{feature.title}</CardTitle>
                  <CardDescription>{feature.description}</CardDescription>
                </div>
                <IllustrationPanel>
                  <Scene size="poster" />
                </IllustrationPanel>
              </Card>
            );
          })}
        </div>
      </section>

      <section className="overflow-hidden rounded-lg border bg-card text-center">
        <IllustrationPanel className="h-48 sm:h-60">
          <GetStartedIllustration size="poster" />
        </IllustrationPanel>
        <div className="space-y-6 py-12">
          <div className="space-y-2">
            <h2 className="text-3xl font-bold">Ready to Get Started?</h2>
            <p className="text-muted-foreground mx-auto text-lg max-w-none px-8">
              Watch the health of your fleet, or dive into the technologies powering {settings.branding.appName || "Orcastra"}
            </p>
          </div>
          {/* The hero above already opens the inventory, so these two lead elsewhere. */}
          <div className="flex flex-wrap items-center justify-center gap-4">
            <Button asChild size="lg" variant="default">
              <Link href="/inventory/monitoring">Open Monitoring</Link>
            </Button>
            <Button asChild size="lg" variant="outline">
              <Link href="/technologies">Explore Technologies</Link>
            </Button>
          </div>
        </div>
      </section>
      </div>
    </div>
  );
}
