import * as React from "react";
import { ellipse, FLOOR, halfDisc, poly, polar, rays, rect, star } from "../flat/geometry";
import { Cabinet, deep, Legs } from "../flat/parts";
import { Fill, Line, Orbit, Print, Shadow, Sputnik, Stars, type Tone } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// The platform's own capabilities, for the Home feature posters and the get-started call to action.

const FLOOR_FIELD = rect(-1500, FLOOR, 3160, 900);

/** Three clusters held in one orbit: many sites, one control plane. */
export function MultiClusterIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame
      {...props}
      field="blush"
      backdrop={
        <>
          <Fill tone="mustard" d={ellipse(80, 44, 66)} />
          <Fill tone="terracotta" d={FLOOR_FIELD} />
          <Stars at={[[-22, 4, 9], [184, 26, 11], [172, -22, 6], [-6, -26, 5]]} tone="terracotta" />
        </>
      }
    >
      <Orbit cx={80} cy={44} rx={76} ry={20} tilt={-24} />
      <Orbit cx={80} cy={44} rx={76} ry={20} tilt={24} />
      <Shadow cx={80} w={132} />
      <Cabinet x={12} w={38} units={3} unit={13} tone="teal" />
      <Cabinet x={110} w={38} units={2} unit={13} tone="terracotta" />
      <Cabinet x={56} w={48} units={5} unit={14} tone="indigo" />
      <Fill tone="cream" d={ellipse(150.6, 14.6, 4.5)} />
      <Fill tone="indigo" d={ellipse(10.6, 13.1, 4.5)} />
      <Fill tone="teal" d={ellipse(80, 8, 5)} />
    </IllustrationFrame>
  );
}

/** A freighter: containers stacked on deck, and the machine that steers them lit on the bridge. */
export function WorkloadsIllustration(props: IllustrationProps) {
  const box = (x: number, y: number, tone: Tone) => (
    <React.Fragment key={`${x}:${y}`}>
      <Fill tone={tone} d={rect(x, y, 21, 15)} />
      <Fill tone={deep(tone)} d={rect(x + 14, y, 7, 15)} />
      <Line kind="mark" d={`M${x + 5} ${y + 3}V${y + 12}M${x + 9.5} ${y + 3}V${y + 12}`} fine />
    </React.Fragment>
  );
  return (
    <IllustrationFrame
      {...props}
      field="aqua"
      patch={1}
      backdrop={
        <>
          <Fill tone="mustard" d={ellipse(28, 20, 30)} />
          <Fill tone="cream" d="M96 -4H176A7 7 0 0 0 169 -18C166 -30 146 -32 140 -20C130 -24 120 -16 120 -10H96A3 3 0 0 0 96 -4Z" />
          <Fill tone="teal" d={rect(-1500, 98, 3160, 900)} />
          <Line kind="cream" d="M-40 124C-28 118 -18 118 -6 124S18 130 30 124S54 118 66 124S90 130 102 124S126 118 138 124S162 130 174 124S196 118 210 124" />
        </>
      }
    >
      {box(56, 60, "terracotta")}
      {box(78, 60, "mustard")}
      {box(100, 60, "teal")}
      {box(56, 44, "mustard")}
      {box(78, 44, "indigo-soft")}
      {box(78, 28, "terracotta")}
      <Print tone="cream" d={rect(16, 30, 34, 46, 2)} />
      <Fill tone="indigo" d={rect(20, 35, 26, 18, 2)} />
      <Line kind="cream" bold d="M25 40L29 44L25 48M33 48H40" />
      <Fill tone="mustard" d={ellipse(25, 65, 3.4) + ellipse(41, 65, 3.4)} />
      <Fill tone="terracotta" d={poly([22, 12], [36, 12], [38, 30], [20, 30])} />
      <Fill tone="cream" d={poly([21.4, 17], [36.6, 17], [37.1, 22], [20.9, 22])} />
      <Print tone="indigo" d="M4 76H156C152 92 144 104 134 110H24C14 104 8 92 4 76Z" />
      <Fill tone="indigo-deep" d="M156 76C152 92 144 104 134 110H70L92 76Z" />
      <Fill tone="terracotta" d="M13 98H147C143.5 103 139 107 134 110H26C21 107 16.5 103 13 98Z" />
      <Fill tone="cream" d={ellipse(26, 87, 3.4) + ellipse(40, 87, 3.4) + ellipse(54, 87, 3.4)} />
    </IllustrationFrame>
  );
}

/** A rocket at full burn. */
export function PerformanceIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame
      {...props}
      field="indigo"
      patch={1}
      backdrop={
        <>
          <Fill tone="mustard" d={ellipse(-6, 128, 62)} />
          <Fill tone="terracotta" d={ellipse(-6, 128, 40)} />
          <Fill tone="cream" d={ellipse(158, 100, 15)} />
          <Orbit cx={158} cy={100} rx={30} ry={7} tilt={-20} />
          <Stars at={[[20, 12, 9], [50, -8, 5], [172, 48, 8], [118, 122, 6], [184, -4, 5]]} />
        </>
      }
    >
      <g transform="rotate(45 80 60)">
        <Fill tone="mustard" d="M66 100C62 116 72 124 80 144C88 124 98 116 94 100Z" />
        <Fill tone="cream" d="M73 100C71 110 77 116 80 126C83 116 89 110 87 100Z" />
        <Print tone="terracotta" d="M60 66C42 76 38 94 40 112L64 96ZM100 66C118 76 122 94 120 112L96 96Z" />
        <Fill tone="terracotta-deep" d="M100 66C118 76 122 94 120 112L96 96Z" />
        <Print tone="cream" d="M80 -22C104 4 108 60 96 102H64C52 60 56 4 80 -22Z" />
        <Fill tone="cream-deep" d="M80 -22C104 4 108 60 96 102H80Z" />
        <Fill tone="indigo" d="M80 -22C91 -10 97.5 4 100.5 20H59.5C62.5 4 69 -10 80 -22Z" />
        <Fill tone="indigo-deep" d="M80 -22C91 -10 97.5 4 100.5 20H80Z" />
        <Fill tone="teal" d={ellipse(80, 43, 12)} />
        <Fill tone="aqua" d={ellipse(80, 43, 7.5)} />
        <Fill tone="indigo" d="M59.5 74H100.5L98.800 84H61.200Z" />
        <Fill tone="terracotta-deep" d={poly([77, 74], [83, 74], [82, 114], [78, 114])} />
      </g>
    </IllustrationFrame>
  );
}

/** A skyline that steps up: capacity added as the estate grows. */
export function ScaleIllustration(props: IllustrationProps) {
  const tower = (x: number, w: number, h: number, tone: Tone, light: Tone) => {
    const columns = Math.floor((w - 6) / 9);
    const rows = Math.floor((h - 10) / 12);
    return (
      <>
        <Print tone={tone} d={rect(x, FLOOR - h, w, h)} />
        <Fill tone={deep(tone)} d={poly([x + w * 0.62, FLOOR - h], [x + w, FLOOR - h], [x + w, FLOOR], [x + w * 0.62, FLOOR])} />
        <Fill tone={light} d={Array.from({ length: rows }, (_, r) => Array.from({ length: columns }, (__, c) => rect(x + (w - columns * 9 + 3) / 2 + c * 9, FLOOR - h + 7 + r * 12, 6, 7)).join("")).join("")} />
      </>
    );
  };
  return (
    <IllustrationFrame
      {...props}
      field="terracotta"
      backdrop={
        <>
          <Fill tone="mustard" d={ellipse(44, 34, 38)} />
          <Fill tone="cream" d={ellipse(44, 34, 25)} />
          <Fill tone="terracotta-deep" d={rect(-1500, FLOOR, 3160, 900)} />
          <Stars at={[[-20, 10, 8], [90, -14, 6], [178, 14, 9]]} />
        </>
      }
    >
      <Shadow cx={80} w={144} />
      {tower(12, 30, 38, "teal", "aqua")}
      {tower(46, 32, 62, "mustard", "cream")}
      {tower(82, 38, 100, "indigo", "cream")}
      {tower(124, 26, 50, "blush", "cream")}
      <Line d="M101 10V-8" />
      <Fill tone="terracotta" d={poly([101, -8], [118, -3], [101, 2])} />
      <Fill tone="teal-deep" d={`M4 ${FLOOR}C-4 96 -1 82 4 74C9 82 12 96 4 ${FLOOR}Z`} />
    </IllustrationFrame>
  );
}

/** Folders standing in a desk rack, the working one in front. */
export function ProjectsIllustration(props: IllustrationProps) {
  const folder = (x: number, y: number, w: number) => `M${x} ${y + 9}V${y + 2}A2 2 0 0 1 ${x + 2} ${y}H${x + 26}L${x + 34} ${y + 9}H${x + w}V${FLOOR - 16}H${x}Z`;
  return (
    <IllustrationFrame {...props} field="blush">
      <Shadow cx={80} w={134} />
      <Print tone="teal" d={folder(40, 10, 96)} />
      <Print tone="mustard" d={folder(32, 26, 96)} />
      <Fill tone="cream" d={rect(38, 38, 78, 40)} />
      <Print tone="indigo" d={folder(24, 44, 96)} />
      <Fill tone="indigo-deep" d={poly([120, 53], [120, 94], [62, 94])} />
      <Fill tone="cream" d={rect(34, 61, 34, 11, 1.5)} />
      <Fill tone="wood" d={poly([14, 84], [146, 84], [138, 100], [22, 100])} />
      <Legs x={24} w={112} y={100} h={10} />
      <Fill tone="mustard" d={ellipse(80, 92, 3.4)} />
    </IllustrationFrame>
  );
}

const PULSE = "M56 62H67L72 52L80 73L87 58L91 62H104";

/** A sunburst wall clock whose rays are readings: the fleet over time. */
export function MonitoringIllustration(props: IllustrationProps) {
  const lengths = [57, 46, 52, 43, 57, 48, 44, 54, 57, 45, 51, 43, 57, 49, 45, 53];
  return (
    <IllustrationFrame
      {...props}
      field="teal"
      backdrop={
        <>
          <Fill tone="teal-deep" d="M-60 150C-20 84 24 128 70 118C128 105 132 40 230 60V1020H-60Z" />
          <Fill tone="aqua" d={ellipse(168, -4, 20)} />
          <Stars at={[[-20, 20, 10], [-4, 104, 6], [178, 96, 8]]} tone="mustard" />
        </>
      }
    >
      {lengths.map((length, i) => {
        const angle = (360 / lengths.length) * i - 90;
        const [ax, ay] = polar(80, 62, 24, angle - 9);
        const [bx, by] = polar(80, 62, 24, angle + 9);
        const tip = polar(80, 62, length, angle);
        const tone = (["terracotta", "mustard", "cream", "mustard"] as const)[i % 4];
        return (
          <React.Fragment key={i}>
            <Fill tone={tone} d={poly([ax, ay], tip, [bx, by])} />
            {i % 2 === 0 && <Fill tone={tone} d={ellipse(tip[0], tip[1], 3)} />}
          </React.Fragment>
        );
      })}
      <Print tone="indigo" d={ellipse(80, 62, 33)} />
      <Fill tone="indigo-deep" d={halfDisc(80, 62, 33)} />
      <Fill tone="cream" d={ellipse(80, 62, 26)} />
      <Line kind="mark" bold d={PULSE} />
      <Fill tone="terracotta" d={ellipse(104, 62, 3.2)} />
    </IllustrationFrame>
  );
}

/** A quartered shield, the heraldry of a 1950s motor badge, with the keyhole at its centre. */
export function SecurityIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame
      {...props}
      field="mustard"
      backdrop={
        <>
          <g className="illo-tint">
            <Fill tone="cream" d={rays(80, 62, 1800, 14, 0.5, 6)} />
          </g>
          <Stars at={[[-14, 22, 9], [176, 88, 10], [168, 12, 6]]} tone="terracotta" />
        </>
      }
    >
      <Print tone="cream" d="M80 6C94 15 112 19 128 18V56C128 84 106 104 80 114C54 104 32 84 32 56V18C48 19 66 15 80 6Z" />
      <Fill tone="indigo" d="M80 13V58H38V24C54 24 68 20 80 13Z" />
      <Fill tone="terracotta" d="M80 13V58H122V24C106 24 92 20 80 13Z" />
      <Fill tone="teal" d="M38 58H80V107C58 98 38.5 81 38 58Z" />
      <Fill tone="indigo-deep" d="M122 58H80V107C102 98 121.5 81 122 58Z" />
      <Fill tone="indigo-soft" d={poly([38, 58], [59, 37], [80, 58])} />
      <Fill tone="mustard" d={poly([122, 58], [101, 37], [80, 58])} />
      <Fill tone="aqua" d={poly([59, 58], [80, 58], [80, 79])} />
      <Fill tone="indigo" d={poly([80, 58], [101, 58], [80, 79])} />
      <Fill tone="cream" d={ellipse(80, 58, 17)} />
      <Fill tone="mark" d={ellipse(80, 54, 5.5) + poly([77.5, 56], [82.5, 56], [86, 68], [74, 68])} />
    </IllustrationFrame>
  );
}

/** A butterfly-roofed house with the racks lit behind its glass, and a plot still open beside it. */
export function GetStartedIllustration(props: IllustrationProps) {
  const cypress = (x: number, h: number) => `M${x} ${FLOOR}C${x - 12} ${FLOOR - h * 0.3} ${x - 6} ${FLOOR - h * 0.8} ${x} ${FLOOR - h}C${x + 6} ${FLOOR - h * 0.8} ${x + 12} ${FLOOR - h * 0.3} ${x} ${FLOOR}Z`;
  return (
    <IllustrationFrame
      {...props}
      field="blush"
      backdrop={
        <>
          <Fill tone="mustard" d={ellipse(214, 30, 40)} />
          <Sputnik cx={214} cy={30} inner={46} outer={62} count={16} tone="terracotta" />
          <Fill tone="aqua" d="M-1500 60H-900C-700 10 -560 40 -420 62C-300 80 -210 20 -110 40C-20 58 20 90 120 74C230 56 300 26 420 52C560 84 700 20 1060 50H1660V130H-1500Z" />
          <Fill tone="teal" d="M-1500 96H-900C-640 60 -420 104 -260 84C-150 70 -60 78 30 96C160 118 280 72 440 88C620 104 780 70 1060 92H1660V130H-1500Z" />
          <Fill tone="terracotta" d={FLOOR_FIELD} />
          <Fill tone="terracotta-deep" d="M52 110H96L150 220H-40Z" />
          {[[-210, 62], [-188, 84], [-164, 56], [-74, 70], [256, 66], [278, 92], [304, 60], [388, 76]].map(([x, h]) => (
            <Fill key={x} tone="teal-deep" d={cypress(x, h)} />
          ))}
          <Stars at={[[-150, 6, 10], [-108, -8, 6], [-240, 10, 7], [130, -4, 7], [334, 4, 10], [376, 20, 6]]} tone="cream" />
        </>
      }
    >
      <Shadow cx={66} w={180} />
      <Fill tone="cream" d={rect(-16, 48, 164, 62)} />
      <Fill tone="indigo-deep" d={rect(24, 52, 78, 58)} />
      {[28, 54, 80].map((x, i) => (
        <Cabinet key={x} x={x} w={20} units={i === 1 ? 3 : 2} unit={12} tone={(["teal", "terracotta", "indigo-soft"] as const)[i]} />
      ))}
      <Fill tone="cream-deep" d={rect(24, 52, 2, 58) + rect(50, 52, 2, 58) + rect(76, 52, 2, 58) + rect(101, 52, 2, 58)} />
      <Fill tone="mustard" d={rect(112, 62, 22, 48)} />
      <Fill tone="cream" d={rect(118, 68, 10, 6) + rect(118, 78, 10, 6) + rect(118, 88, 10, 6)} />
      {[0, 1, 2].flatMap((i) => [0, 1, 2, 3].map((j) => (
        <Fill key={`${i}:${j}`} tone="terracotta" d={star(-6 + i * 11, 57 + j * 13, 5, 4, 0.5, -90)} />
      )))}
      <Print tone="indigo" d={poly([-34, 26], [64, 44], [170, 20], [170, 30], [64, 54], [-34, 36])} />
      <Fill tone="indigo-deep" d={poly([64, 44], [170, 20], [170, 30], [64, 54])} />
    </IllustrationFrame>
  );
}
