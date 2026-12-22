import * as React from "react";
import { cn } from "@/lib/utils";
import { ellipse } from "./flat/geometry";
import { Backdrop, Fill, type BackdropKind, type Ground } from "./flat/shapes";

/**
 * How much of the scene a surface has room for.
 *   sm      the object alone, in the corner of a data tile or beside a title
 *   md, lg  a medallion: the object on a round ground, above an empty state or a gate message
 *   poster  the whole print, filling an IllustrationPanel to its edges
 */
export type IllustrationSize = "sm" | "md" | "lg" | "poster";

/** The neutral a scene is printed on. Neighbouring posters alternate them. */
export type IllustrationField = Ground;

// Fixed boxes at 4:3, so a card reserves the same room before and after hydration. A card kind may
// step a size down by its own width (illustrations.css), also before first paint.
const SIZE: Record<IllustrationSize, string> = {
  sm: "h-[66px] w-[88px]",
  md: "h-[144px] w-48",
  lg: "h-[174px] w-[232px]",
  poster: "absolute inset-0 h-full w-full",
};

// Objects are drawn 160 wide and stand on y = 100. A medallion and a poster stand back to leave air
// around them; what a poster draws beyond its view box still shows, out to the panel's edge.
const VIEW: Record<IllustrationSize, string> = {
  sm: "0 -6 160 120",
  md: "-24 -20 208 156",
  lg: "-24 -20 208 156",
  poster: "-12 -13 184 142",
};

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
  backdrop,
  className,
  children,
}: IllustrationProps & {
  field: IllustrationField;
  /** The form behind the object, on a poster only. */
  backdrop: BackdropKind;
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
          <Backdrop kind={backdrop} ground={field} />
        </g>
      )}
      {(size === "md" || size === "lg") && (
        <g className="illo-backdrop">
          <Fill tone={field} d={ellipse(80, 58, 74)} />
        </g>
      )}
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
