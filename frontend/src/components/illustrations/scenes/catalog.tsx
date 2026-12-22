import * as React from "react";
import { ellipse, FLOOR, halfDisc, poly, rect, star } from "../flat/geometry";
import { deep, Drums, Key, Monitor } from "../flat/parts";
import { Fill, Line, Print, Shadow, Stars, type Tone } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// Catalog and pointer cards: solutions, providers, add-ons, keys and the shared caches.

const BELOW = rect(-1500, FLOOR, 3160, 900);

/** A framed glass facade, each bay a different product and one bay still open. */
export function PortfolioIllustration(props: IllustrationProps) {
  const pane = (x: number, y: number, w: number, h: number, tone: Tone) => (
    <>
      <Fill tone={tone} d={rect(x, y, w, h)} />
      <Fill tone={deep(tone)} d={poly([x + w, y], [x + w, y + h], [x, y + h])} />
    </>
  );
  return (
    <IllustrationFrame
      {...props}
      field="mustard"
      backdrop={
        <>
          <Fill tone="cream" d={ellipse(150, 6, 26)} />
          <Fill tone="teal" d={BELOW} />
          <Fill tone="teal-deep" d="M-14 110C-28 84 -22 58 -12 44C-2 58 4 84 -8 110ZM182 110C170 88 172 66 182 52C192 66 196 88 188 110Z" />
          <Stars at={[[-20, 14, 8], [176, 34, 6]]} tone="terracotta" />
        </>
      }
    >
      <Shadow cx={80} w={148} />
      <Print tone="mark" d={rect(10, 12, 140, 98)} />
      <Fill tone="cream" d={rect(14, 16, 42, 28) + rect(104, 48, 42, 28)} />
      {pane(60, 16, 40, 28, "terracotta")}
      {pane(104, 16, 42, 28, "teal")}
      {pane(14, 48, 42, 58, "indigo")}
      {pane(60, 48, 40, 28, "aqua")}
      {pane(104, 80, 42, 26, "mustard")}
      <Fill tone="cream-deep" d={rect(60, 80, 40, 26)} />
      <Line kind="dash" d={rect(65, 84, 30, 18)} />
      <Fill tone="terracotta" d={star(80, 93, 6)} />
      <Fill tone="terracotta" d={ellipse(35, 30, 9)} />
      <Fill tone="terracotta-deep" d={halfDisc(35, 30, 9)} />
      <Fill tone="cream" d={star(80, 30, 10, 8, 0.5) + ellipse(125, 93, 7)} />
      <Fill tone="cream" d={poly([125, 22], [135, 38], [115, 38])} />
      <Fill tone="mustard" d={rect(22, 58, 26, 7, 3.5) + rect(22, 71, 26, 7, 3.5) + rect(22, 84, 26, 7, 3.5)} />
      <Fill tone="indigo" d={rect(114, 55, 7, 14) + rect(124, 59, 7, 10) + rect(134, 52, 5, 17)} />
      <Fill tone="teal-deep" d={ellipse(74, 62, 7) + ellipse(86, 62, 7)} />
    </IllustrationFrame>
  );
}

/** A hanging mobile: independent providers held in balance. */
export function EcosystemIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame
      {...props}
      field="aqua"
      patch={1}
      backdrop={
        <>
          <Fill tone="cream" d="M-60 132C-30 96 10 122 50 112C100 100 130 124 220 92V1020H-60Z" />
          <Line d="M80 4V-900" />
          <Stars at={[[-18, 6, 8], [178, 14, 9], [176, 78, 6]]} tone="terracotta" />
        </>
      }
    >
      <Line bold d="M80 4V16M22 34C50 10 112 8 142 26" />
      <Line bold d="M-2 66C10 50 34 48 48 60M22 34V52M112 58C124 44 146 44 160 54M142 26V46" />
      <Line d="M80 14V52M-2 66V80M48 60V74M112 58V84M160 54V66" />
      <Print tone="indigo" d="M54 66C54 50 106 46 108 64C110 88 84 98 68 90C58 86 54 76 54 66Z" />
      <Fill tone="indigo-deep" d="M84 53C98 52 107.5 56 108 64C110 88 84 98 68 90C84 84 90 70 84 53Z" />
      <Fill tone="cream" d={rect(66, 64, 26, 5, 2.5) + rect(66, 73, 26, 5, 2.5)} />
      <Fill tone="mustard" d={ellipse(87, 66.5, 2) + ellipse(87, 75.5, 2)} />
      <Fill tone="terracotta" d={ellipse(-2, 92, 13)} />
      <Fill tone="terracotta-deep" d={halfDisc(-2, 92, 13)} />
      <Fill tone="mustard" d={poly([48, 74], [60, 98], [36, 98])} />
      <Fill tone="mustard-deep" d={poly([48, 74], [60, 98], [48, 98])} />
      <Fill tone="teal" d="M112 84C126 86 130 100 120 110C108 112 98 100 112 84Z" />
      <Fill tone="terracotta" d={ellipse(160, 76, 11)} />
      <Fill tone="cream" d={ellipse(160, 76, 5)} />
      <Fill tone="mark" d={ellipse(80, 15, 2.6) + ellipse(22, 34, 2.6) + ellipse(142, 26, 2.6)} />
    </IllustrationFrame>
  );
}

/** Four interlocking tiles, the last one about to drop into place. */
export function ExtensionsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame
      {...props}
      field="teal"
      backdrop={
        <>
          <Fill tone="teal-deep" d="M-60 40C-20 0 20 44 60 20C110 -10 150 -60 240 -40V-900H-60Z" />
          <Fill tone="aqua" d={ellipse(2, 122, 26)} />
          <Stars at={[[-14, 20, 8], [172, 96, 9], [150, 128, 5]]} tone="mustard" />
        </>
      }
    >
      <Print tone="mustard" d="M22 24H68V36C80 28 90 44 78 50C74 52 70 50 68 48V64H54C62 76 44 84 38 74C36 70 38 66 40 64H22Z" />
      <Print tone="indigo" d="M22 64H40C38 66 36 70 38 74C44 84 62 76 54 64H68V82C80 74 92 88 80 96C75 98 70 96 68 94V110H22Z" />
      <Fill tone="indigo-deep" d="M68 94V110H40L68 74V82C80 74 92 88 80 96C75 98 70 96 68 94Z" />
      <Print tone="cream" d="M68 64H86C82 54 98 48 104 56C107 60 104 64 102 64H114V110H68V94C70 96 75 98 80 96C92 88 80 74 68 82Z" />
      <Fill tone="cream-deep" d={poly([114, 72], [114, 110], [78, 110])} />
      <g transform="translate(18 -22) rotate(12 96 42)">
        <Print tone="terracotta" d="M68 18H114V64H102C104 64 107 60 104 56C98 48 82 54 86 64H68V48C70 50 74 52 78 50C90 44 80 28 68 36Z" />
        <Fill tone="terracotta-deep" d="M114 22V64H102C104 64 107 60 104 56C101 52 96 51 91.5 52Z" />
        <Fill tone="cream" d={star(97, 36, 9)} />
      </g>
      <Line kind="dash" d="M126 58C124 66 120 70 116 74" />
    </IllustrationFrame>
  );
}

/** Keys hung on a walnut rack. */
export function KeyVaultIllustration(props: IllustrationProps) {
  const pegs = [
    { x: 38, tone: "terracotta", length: 36 },
    { x: 80, tone: "indigo", length: 52 },
    { x: 122, tone: "teal", length: 32 },
  ] as const;
  return (
    <IllustrationFrame
      {...props}
      field="blush"
      backdrop={
        <>
          <Fill tone="terracotta" d="M-60 90C-10 60 30 104 80 88C130 72 160 96 240 70V1020H-60Z" />
          <Fill tone="mustard" d={ellipse(160, 112, 24)} />
          <Stars at={[[-20, 42, 7], [180, 40, 9], [4, 118, 6]]} />
        </>
      }
    >
      <Print tone="wood" d={rect(10, 6, 140, 20, 4)} />
      <Fill tone="mustard" d={ellipse(20, 16, 2.4) + ellipse(140, 16, 2.4)} />
      {pegs.map(({ x, tone, length }) => (
        <React.Fragment key={x}>
          <Key cx={x} cy={42} radius={16} tone={tone} length={length} />
          <Line bold d={`M${x} 16V38`} kind="mark" />
          <Fill tone="cream" d={ellipse(x, 16, 4.4)} />
        </React.Fragment>
      ))}
    </IllustrationFrame>
  );
}

/** A disk pack with a bolt across it: a copy kept close, answered fast. */
export function CacheIllustration(props: IllustrationProps) {
  const bolt = poly([106, 8], [66, 66], [90, 66], [76, 106], [128, 48], [100, 48], [124, 8]);
  return (
    <IllustrationFrame
      {...props}
      field="terracotta"
      backdrop={
        <>
          <Fill tone="terracotta-deep" d={BELOW} />
          <Fill tone="blush" d={ellipse(76, 48, 62)} />
          <Stars at={[[-12, 10, 8], [170, 18, 10], [166, 88, 6]]} />
        </>
      }
    >
      <Shadow cx={68} w={116} />
      <Drums cx={68} foot={FLOOR - 1} w={98} h={18} gap={8} tones={["indigo", "teal", "indigo"]} />
      <Line d="M134 66H156M130 80H148M138 52H162" bold />
      <Print tone="mustard" d={bolt} />
      <Fill tone="mustard-deep" d={poly([124, 8], [100, 48], [128, 48], [76, 106], [100, 56], [90, 56])} />
    </IllustrationFrame>
  );
}

/** A desktop on its screen, with the pointer someone else may move. */
export function DesktopIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Shadow cx={80} w={90} />
      <Monitor tone="teal">
        <Fill tone="blush" d={rect(40, 32, 38, 26, 2)} />
        <Fill tone="terracotta" d={rect(40, 32, 38, 7, 2)} />
        <Fill tone="indigo" d={poly([84, 38], [84, 74], [93, 66], [99, 78], [106, 74.5], [100, 63], [112, 62])} />
      </Monitor>
    </IllustrationFrame>
  );
}

