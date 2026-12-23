import { NotFoundIllustration } from "@/components/illustrations/scenes/states";

/** A console or terminal tab opened from a link that names no usable instance. */
export function InvalidLinkPage({ children }: { children: string }) {
  return (
    <div className="flex h-[100dvh] flex-col items-center justify-center gap-4 bg-background px-6 text-center">
      <NotFoundIllustration size="lg" />
      <p className="text-sm text-muted-foreground">{children}</p>
    </div>
  );
}
