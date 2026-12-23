import type { Metadata } from "next";
import Link from "next/link";
import { FileQuestion, Home } from "lucide-react";
import { IllustrationFallback } from "@/components/illustrations/illustration-frame";
import { NotFoundIllustration } from "@/components/illustrations/scenes/states";
import { Button } from "@/components/ui/button";

export const metadata: Metadata = { title: "Page Not Found" };

/** Any address no route answers. The root layout puts it inside the shell for a signed-in user. */
export default function NotFound() {
  return (
    <div className="flex min-h-[60vh] flex-col items-center justify-center gap-4 p-8 text-center">
      <NotFoundIllustration size="lg" />
      <IllustrationFallback>
        <FileQuestion className="h-12 w-12 text-muted-foreground" aria-hidden="true" />
      </IllustrationFallback>
      <h1 className="text-xl font-semibold text-balance">Page Not Found</h1>
      <p className="max-w-md text-pretty text-muted-foreground">
        No page has this address. It may have moved, or the link may be incomplete.
      </p>
      <Button asChild className="mt-2">
        <Link href="/">
          <Home className="mr-2 h-4 w-4" aria-hidden="true" />
          Back to Home
        </Link>
      </Button>
    </div>
  );
}
