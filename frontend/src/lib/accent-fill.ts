// The fill of a button or badge that carries text (--primary-solid, --primary-solid-hover).
//
// The accent is any colour an operator picks, and text on it has to read: WCAG 2.2 AA asks 4.5:1. The
// fill keeps the accent's hue and saturation and moves its lightness away from the text only as far as
// that takes, so an accent that already reads is painted as it is. The accent itself (menu, icons,
// focus rings) does not change.
//
// No imports: scripts/checks/check-personalization-defaults.mjs compiles this file on its own and
// holds the pre-paint copy in app/layout.tsx to it.

const TEXT_CONTRAST = 4.5;
const HOVER_STEP = 5;

type Rgb = [number, number, number];

/** What the browser paints for an hsl() of whole numbers. */
function hslToRgb(h: number, s: number, l: number): Rgb {
  const light = l / 100;
  const spread = (s / 100) * Math.min(light, 1 - light);
  const channel = (n: number) => {
    const k = (n + h / 30) % 12;
    return Math.round(255 * (light - spread * Math.max(-1, Math.min(k - 3, 9 - k, 1))));
  };
  return [channel(0), channel(8), channel(4)];
}

function luminance(rgb: Rgb): number {
  const [r, g, b] = rgb.map((value) => {
    const v = value / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: Rgb, b: Rgb): number {
  const [x, y] = [luminance(a), luminance(b)];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

export interface AccentFill {
  /** "h s% l%", as the shadcn tokens take it. */
  solid: string;
  hover: string;
}

/** `text` is the #RRGGBB the accent carries (personalization-colors.accentForeground). */
export function accentFill(accent: { h: number; s: number; l: number }, text: string): AccentFill {
  const on: Rgb = [1, 3, 5].map((at) => parseInt(text.slice(at, at + 2), 16)) as Rgb;
  const away = luminance(on) > 0.5 ? -1 : 1;
  let l = accent.l;
  while (l > 0 && l < 100 && contrast(on, hslToRgb(accent.h, accent.s, l)) < TEXT_CONTRAST) l += away;
  // Hover goes on in the same direction, so the text never reads worse; back when there is no room left.
  const further = l + away * HOVER_STEP;
  const hover = further < 0 || further > 100 ? l - away * HOVER_STEP : further;
  return { solid: `${accent.h} ${accent.s}% ${l}%`, hover: `${accent.h} ${accent.s}% ${hover}%` };
}
