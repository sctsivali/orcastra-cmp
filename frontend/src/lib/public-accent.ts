import type { CSSProperties } from "react";
import { hexToHSL } from "@/lib/color";

/**
 * The deployment's accent for a page rendered before anyone signs in (sign-in, console links).
 *
 * --primary and --ring are bound on :root, so they are set on a wrapper directly rather than
 * through the --personalization-accent-* variables, which a descendant cannot re-resolve.
 */
export function publicAccentStyle(accent: string | null | undefined): CSSProperties | undefined {
  const hsl = accent ? hexToHSL(accent) : null;
  if (!hsl) return undefined;
  const triplet = `${hsl.h} ${hsl.s}% ${hsl.l}%`;
  return { "--primary": triplet, "--ring": triplet } as CSSProperties;
}
