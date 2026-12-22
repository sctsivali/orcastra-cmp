import * as React from "react";
import { cn } from "@/lib/utils";
import { rect } from "./flat/geometry";

/**
 * How much of the scene a surface has room for.
 *   sm      the object alone, in the corner of a data tile or beside a title
 *   md, lg  a medallion: the object on an organic patch, above an empty state or a gate message
 *   poster  the whole print, filling an IllustrationPanel to its edges
 */
export type IllustrationSize = "sm" | "md" | "lg" | "poster";

/** The colour a scene is printed on. Neighbouring posters use different ones. */
export type IllustrationField = "mustard" | "terracotta" | "teal" | "aqua" | "blush" | "indigo";

// Fixed boxes at 4:3, so a card reserves the same room before and after hydration. A card kind may
// step a size down by its own width (illustrations.css), also before first paint.
const SIZE: Record<IllustrationSize, string> = {
  sm: "h-[66px] w-[88px]",
  md: "h-[144px] w-48",
  lg: "h-[174px] w-[232px]",
  poster: "absolute inset-0 h-full w-full",
};

// The canvas is 160 by 120. A medallion and a poster stand back from it to leave air around the
// object; what a poster draws beyond its view box still shows, out to the panel's edge.
const VIEW: Record<IllustrationSize, string> = {
  sm: "0 0 160 120",
  md: "-28 -20 216 162",
  lg: "-28 -20 216 162",
  poster: "-14 -14 188 141",
};

// Cut-paper patches for the medallion, one per lean, so a page of empty states is not one stamp.
const PATCH = [
  "M14 84C-14 52 10 2 58 -6C96 -13 118 8 148 14C184 22 190 74 164 102C142 126 108 116 78 122C48 127 32 106 14 84Z",
  "M-6 40C2 4 44 -14 84 -8C112 -4 132 -16 154 4C186 34 178 92 142 112C108 130 84 112 52 120C14 128 -16 88 -6 40Z",
] as const;

export interface IllustrationProps {
  size?: IllustrationSize;
  className?: string;
}

/**
 * The only <svg> root an illustration renders through. A scene is decoration: it repeats what the
 * card's text already says, so it is hidden from assistive technology, takes no pointer events and
 * no focus, and `html[data-illustrations="hide"]` removes it without leaving a gap
 * (illustrations.css).
 */
export function IllustrationFrame({
  size = "md",
  field,
  patch = 0,
  backdrop,
  className,
  children,
}: IllustrationProps & {
  field: IllustrationField;
  patch?: 0 | 1;
  /** Drawn behind the object on a poster only, as far past the canvas as it likes. */
  backdrop?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <svg
      viewBox={VIEW[size]}
      aria-hidden="true"
      focusable="false"
      data-slot="card-illustration"
      data-size={size}
      className={cn("pointer-events-none shrink-0 select-none overflow-visible", SIZE[size], className)}
    >
      {size === "poster" && (
        <g className="illo-backdrop">
          <path className={`illo-fill illo-field-${field}`} d={rect(-1500, -900, 3160, 1920)} />
          {backdrop}
        </g>
      )}
      {(size === "md" || size === "lg") && <path className={`illo-backdrop illo-fill illo-field-${field}`} d={PATCH[patch]} />}
      <g className="illo-scene">{children}</g>
    </svg>
  );
}

/**
 * The region of a card a poster fills, flush with the card's edge. The card clips it, so the card
 * needs `overflow-hidden`; its width follows the card (illustrations.css, illo-launch).
 */
export function IllustrationPanel({ className, children }: { className?: string; children: React.ReactNode }) {
  return (
    <div data-slot="illustration-panel" className={cn("relative shrink-0 self-stretch overflow-hidden", className)}>
      {children}
    </div>
  );
}

/**
 * Wraps what a surface shows in place of its scene; illustrations.css shows it only when scenes
 * are hidden. A span, so it is valid inside a button or a heading as well as a block.
 */
export function IllustrationFallback({ children }: { children: React.ReactNode }) {
  return <span data-slot="illustration-fallback">{children}</span>;
}
