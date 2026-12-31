import type { CSSProperties } from "react";
import { accentFill } from "@/lib/accent-fill";
import { hexToHSL } from "@/lib/color";
import { accentForeground, hslTriplet } from "@/lib/personalization-colors";

/**
 * The deployment's accent for a page rendered before anyone signs in (sign-in, console links).
 *
 * --primary and --ring are bound on :root, so they are set on a wrapper directly rather than
 * through the --personalization-accent-* variables, which a descendant cannot re-resolve.
 */
export function publicAccentStyle(accent: string | null | undefined): CSSProperties | undefined {
  const hsl = accent ? hexToHSL(accent) : null;
  if (!accent || !hsl) return undefined;
  const triplet = `${hsl.h} ${hsl.s}% ${hsl.l}%`;
  const text = accentForeground(accent.startsWith("#") ? accent : `#${accent}`);
  const fill = accentFill(hsl, text);
  return {
    "--primary": triplet,
    "--ring": triplet,
    "--primary-foreground": hslTriplet(text),
    "--primary-solid": fill.solid,
    "--primary-solid-hover": fill.hover,
  } as CSSProperties;
}
