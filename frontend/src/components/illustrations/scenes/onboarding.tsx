import * as React from "react";
import { ellipse, FLOOR, halfDisc, poly, rect, star } from "../flat/geometry";
import { Drums, Legs, Person } from "../flat/parts";
import { Fill, Line, Print, Shadow, type Tone } from "../flat/shapes";
import { IllustrationFrame, type IllustrationProps } from "../illustration-frame";

// First-run empty states: what will be here once the first one exists. Something is always left
// open (a bare shelf, a dashed place), so the scene reads as an invitation rather than an error.

/** A modular wall unit with the first machine in place and its other bays still open. */
export function EmptyInstancesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard">
      <Shadow cx={80} w={130} />
      <Legs x={16} w={128} y={FLOOR - 12} h={12} />
      <Print tone="cream" d={rect(16, 18, 128, 80, 2)} />
      <Fill tone="cream-deep" d={rect(20, 22, 58, 34) + rect(82, 22, 58, 34) + rect(20, 60, 36, 34) + rect(60, 60, 80, 34)} />
      <Fill tone="indigo" d={rect(60, 60, 80, 34)} />
      <Fill tone="indigo-deep" d={rect(114, 60, 26, 34)} />
      <Fill tone="cream" d={rect(66, 65, 42, 24, 5)} />
      <Line kind="mark" bold d="M73 72L79 77L73 82M84 83H93" />
      <Fill tone="mustard" d={ellipse(127, 71, 4) + ellipse(127, 83, 4)} />
      <g className="illo-line-dash">
        <Line kind="mark" d={rect(28, 30, 42, 26) + rect(90, 30, 42, 26) + rect(27, 68, 22, 26)} />
      </g>
      <Fill tone="terracotta" d={star(111, 43, 8)} />
      <Fill tone="teal" d={poly([98, 18], [116, 18], [112, 4], [102, 4])} />
      <Fill tone="teal-deep" d="M107 4C98 -2 96 -12 98 -18C106 -14 108 -6 107 4ZM107 4C108 -8 114 -14 122 -14C122 -6 116 0 107 4Z" />
    </IllustrationFrame>
  );
}

/** An open rack with its first drawer in and a plant keeping it company. */
export function EmptyClustersIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="aqua">
      <Shadow cx={80} w={128} />
      <Legs x={28} w={72} y={FLOOR - 11} h={11} />
      <Print tone="indigo" d={rect(28, 4, 72, 95, 3)} />
      <Fill tone="indigo-deep" d={rect(34, 10, 60, 83)} />
      <g className="illo-line-dash">
        <Line kind="cream" d={rect(38, 15, 52, 15) + rect(38, 35, 52, 15) + rect(38, 55, 52, 15)} />
      </g>
      <Fill tone="cream" d={rect(38, 75, 52, 15, 1.5)} />
      <Line kind="mark" d="M43 80H72M43 85H66" fine />
      <Fill tone="mustard" d={ellipse(82, 82.5, 3)} />
      <Print tone="terracotta" d={poly([110, 82], [136, 82], [131, FLOOR], [115, FLOOR])} />
      <Fill tone="terracotta-deep" d={poly([123, 82], [136, 82], [131, FLOOR], [123, FLOOR])} />
      <Fill tone="teal" d="M123 82C108 74 102 58 104 44C116 52 124 66 123 82ZM123 82C124 66 132 54 146 50C146 66 138 78 123 82Z" />
      <Fill tone="teal-deep" d="M123 82C116 64 118 44 127 30C134 46 134 66 123 82Z" />
    </IllustrationFrame>
  );
}

/** A camera and the print it just made. */
export function SnapshotsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="terracotta" patch={1}>
      <g transform="rotate(8 112 82)">
        <Print tone="cream" d={rect(88, 52, 50, 58)} />
        <Fill tone="aqua" d={rect(94, 58, 38, 36)} />
        <Fill tone="mustard" d={ellipse(121, 69, 6)} />
        <Fill tone="teal" d={poly([94, 94], [94, 84], [108, 72], [122, 86], [132, 80], [132, 94])} />
      </g>
      <Fill tone="terracotta-deep" d={rect(34, 14, 20, 10, 2)} />
      <Print tone="mustard" d={rect(58, 8, 30, 16, 2)} />
      <Fill tone="cream" d={rect(64, 12, 18, 8, 1)} />
      <Print tone="indigo" d={rect(16, 22, 104, 66, 7)} />
      <Fill tone="cream" d={rect(16, 34, 104, 40)} />
      <Fill tone="cream-deep" d={rect(82, 34, 38, 40)} />
      <Fill tone="mark" d={ellipse(66, 54, 27)} />
      <Fill tone="teal" d={ellipse(66, 54, 21)} />
      <Fill tone="teal-deep" d={halfDisc(66, 54, 21)} />
      <Fill tone="indigo-deep" d={ellipse(66, 54, 11)} />
      <Fill tone="aqua" d={ellipse(61, 49, 4)} />
      <Fill tone="terracotta" d={ellipse(107, 44, 5)} />
    </IllustrationFrame>
  );
}

/** A clipboard of rules with the shield that enforces them. */
export function PoliciesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Print tone="wood" d={rect(28, 10, 76, 100, 4)} />
      <Fill tone="cream" d={rect(35, 20, 62, 83)} />
      <Fill tone="mustard" d={rect(50, 4, 32, 13, 3)} />
      {[34, 52, 70].map((y, i) => (
        <React.Fragment key={y}>
          <Fill tone={(["terracotta", "teal", "mustard"] as const)[i]} d={rect(41, y - 5, 10, 10, 2)} />
          <Line kind="mark" bold d={`M57 ${y}H${i === 1 ? 82 : 88}`} />
        </React.Fragment>
      ))}
      <Print tone="indigo" d="M106 48C116 54 126 56 138 55V78C138 94 124 105 106 112C88 105 74 94 74 78V55C86 56 96 54 106 48Z" />
      <Fill tone="indigo-deep" d="M106 48C116 54 126 56 138 55V78C138 94 124 105 106 112Z" />
      <Line kind="cream" bold d="M92 79L102 89L121 68" />
    </IllustrationFrame>
  );
}

export function UsersIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard">
      <Shadow cx={80} w={140} />
      <Person x={42} foot={FLOOR} s={1.08} tone="teal" hair="mark" skin="wood" />
      <Person x={118} foot={FLOOR} s={1.08} tone="terracotta" hair="mustard-deep" skin="blush" />
      <Person x={80} foot={FLOOR} s={1.36} tone="indigo" hair="mark" skin="blush" />
    </IllustrationFrame>
  );
}

/** Two buildings joined by a bridge: separate organizations kept in step. */
export function OrganizationsIllustration(props: IllustrationProps) {
  const windows = (x: number, y: number, columns: number, rows: number) =>
    Array.from({ length: rows }, (_, r) => Array.from({ length: columns }, (__, c) => rect(x + c * 12, y + r * 14, 7, 9)).join("")).join("");
  return (
    <IllustrationFrame {...props} field="aqua" patch={1}>
      <Shadow cx={80} w={146} />
      <Print tone="cream" d={rect(50, 54, 60, 15)} />
      <Fill tone="indigo-soft" d={[0, 1, 2, 3].map((i) => rect(56 + i * 13, 58, 8, 7)).join("")} />
      <Print tone="terracotta" d={rect(14, 30, 44, 80)} />
      <Fill tone="terracotta-deep" d={rect(42, 30, 16, 80)} />
      <Fill tone="cream" d={windows(21, 38, 3, 4)} />
      <Print tone="indigo" d={rect(100, 10, 46, 100)} />
      <Fill tone="indigo-deep" d={rect(130, 10, 16, 100)} />
      <Fill tone="mustard" d={windows(107, 18, 3, 5)} />
      <Fill tone="mark" d={rect(29, 96, 14, 14) + rect(116, 92, 14, 18)} />
      <Fill tone="teal" d={poly([10, 30], [62, 24], [62, 30])} />
      <Fill tone="teal-deep" d="M80 110C70 100 72 86 80 78C88 86 90 100 80 110Z" />
    </IllustrationFrame>
  );
}

/** A desk globe with a pin in it. */
export function RegionsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Shadow cx={80} w={84} />
      <Fill tone="wood" d={poly([76, 94], [84, 94], [87, 104], [73, 104]) + rect(52, 103, 56, 7, 3.5)} />
      <Line bold d="M46 16A52 52 0 1 0 122 84" />
      <Print tone="teal" d={ellipse(80, 50, 42)} />
      <Fill tone="teal-deep" d={halfDisc(80, 50, 42, -60)} />
      <Fill tone="cream" d="M46 34C54 22 66 14 78 16C84 22 74 28 78 36C70 44 62 38 58 48C52 48 46 42 46 34ZM62 60C72 54 86 60 84 70C82 80 74 88 68 86C62 80 66 70 62 60ZM96 30C106 26 116 34 119 46C116 56 106 58 100 52C94 46 90 38 96 30Z" />
      <Print tone="terracotta" d="M100 46C88 32 84 24 84 16A16 16 0 0 1 116 16C116 24 112 32 100 46Z" />
      <Fill tone="cream" d={ellipse(100, 16, 6.5)} />
    </IllustrationFrame>
  );
}

/** A disc sliding out of its sleeve, the way a record does. */
export function IsoImagesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="mustard" patch={1}>
      <Print tone="indigo" d={ellipse(98, 60, 44)} />
      <Fill tone="indigo-deep" d={halfDisc(98, 60, 44, -45)} />
      <Line kind="cream" d={ellipse(98, 60, 36) + ellipse(98, 60, 29)} fine />
      <Fill tone="aqua" d={ellipse(98, 60, 18)} />
      <Fill tone="cream" d={ellipse(98, 60, 5)} />
      <Print tone="cream" d={rect(14, 12, 80, 96)} />
      <Fill tone="terracotta" d={rect(14, 12, 80, 48)} />
      <Fill tone="teal" d="M14 60H54A40 40 0 0 0 14 20Z" />
      <Fill tone="mustard" d="M94 60H54A40 40 0 0 1 94 20Z" />
      <Fill tone="cream" d={star(54, 60, 17, 8, 0.45)} />
      <Line kind="mark" bold d="M24 80H62M24 92H48" />
    </IllustrationFrame>
  );
}

/** A switch with its cables out, one end connected and the others still free. */
export function NetworksIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Line bold d="M46 58C46 34 30 40 30 26M80 58V28M114 58C114 34 130 40 130 26" />
      <Print tone="teal" d={rect(12, 4, 36, 24, 3)} />
      <Fill tone="teal-deep" d={rect(34, 4, 14, 24, 3)} />
      <Fill tone="cream" d={rect(17, 10, 14, 4, 2) + rect(17, 18, 14, 4, 2)} />
      <g className="illo-line-dash">
        <Line d={rect(63, 4, 34, 24, 3) + rect(112, 4, 36, 24, 3)} />
      </g>
      <Shadow cx={80} w={132} />
      <Legs x={16} w={128} y={FLOOR - 12} h={12} />
      <Print tone="indigo" d={rect(14, 58, 132, 40, 5)} />
      <Fill tone="indigo-deep" d={poly([146, 63], [146, 93], [141, 98], [84, 98])} />
      {[0, 1, 2, 3, 4].map((i) => (
        <React.Fragment key={i}>
          <Fill tone="cream" d={rect(22 + i * 19, 72, 14, 14, 1.5)} />
          <Fill tone="mark" d={rect(25 + i * 19, 76, 8, 10)} />
          <Fill tone={i === 0 ? "mustard" : "indigo-soft"} d={ellipse(29 + i * 19, 66, 2.4)} />
        </React.Fragment>
      ))}
      <Fill tone="terracotta" d={ellipse(130, 79, 8)} />
      <Fill tone="cream" d={ellipse(130, 79, 3)} />
    </IllustrationFrame>
  );
}

/** One volume on the shelf and room beside it. */
export function EmptyVolumesIllustration(props: IllustrationProps) {
  const ghost = "M96 40V86A21 5 0 0 0 138 86V40A21 5 0 0 0 96 40A21 5 0 0 0 138 40";
  return (
    <IllustrationFrame {...props} field="aqua" patch={1}>
      <Shadow cx={80} w={140} />
      <Fill tone="wood" d={rect(8, 94, 144, 7, 2) + poly([22, 101], [30, 101], [25, FLOOR], [22, FLOOR]) + poly([130, 101], [138, 101], [138, FLOOR], [135, FLOOR])} />
      <Drums cx={52} foot={94} w={62} h={24} gap={6} tones={["indigo", "terracotta"]} />
      <Line kind="dash" d={ghost} />
      <Fill tone="mustard" d={star(117, 64, 10)} />
    </IllustrationFrame>
  );
}

/** The other kind of pool: kidney-shaped, with one volume afloat and plenty of water left. */
export function EmptyPoolsIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="blush">
      <Print tone="cream" d="M8 72C6 46 44 34 72 44C88 50 98 36 122 38C152 42 164 74 146 94C128 114 92 104 74 108C44 116 10 104 8 72Z" />
      <Fill tone="teal" d="M17 72C16 53 46 43 69 52C88 59 100 45 121 47C144 50 153 72 139 88C124 104 92 95 72 99C46 106 19 96 17 72Z" />
      <Fill tone="aqua" d="M17 72C16 53 46 43 69 52C88 59 100 45 121 47C144 50 153 72 146 78C120 62 98 80 70 70C48 62 30 66 17 72Z" />
      <Line kind="cream" bold d="M30 86C36 82 42 82 48 86S60 90 66 86M104 88C110 84 116 84 122 88" />
      <Drums cx={96} foot={78} w={44} h={18} gap={5} tones={["indigo", "terracotta"]} />
      <Line bold d="M34 66V34C34 26 44 26 44 34M50 66V34C50 26 60 26 60 34M34 46H50M34 56H50" />
      <Fill tone="mustard" d={star(134, 18, 13, 8, 0.45)} />
    </IllustrationFrame>
  );
}

/** A taped parcel with its label on, ready to unpack into a machine. */
export function ImagesIllustration(props: IllustrationProps) {
  return (
    <IllustrationFrame {...props} field="aqua">
      <Shadow cx={80} w={124} />
      <Print tone="terracotta" d={rect(22, 34, 116, 76, 2)} />
      <Fill tone="terracotta-deep" d={rect(98, 34, 40, 76)} />
      <Print tone="mustard" d={poly([32, 12], [128, 12], [138, 34], [22, 34])} />
      <Fill tone="mustard-deep" d={poly([90, 12], [128, 12], [138, 34], [98, 34])} />
      <Fill tone="cream" d={poly([68, 12], [84, 12], [88, 34], [88, 54], [82, 50], [76, 54], [70, 50], [66, 54], [66, 34])} />
      <Fill tone="cream" d={rect(32, 66, 46, 34, 2)} />
      <Line kind="mark" bold d="M40 76H66M40 88H56" />
      <Fill tone="indigo" d={ellipse(112, 82, 17)} />
      <Fill tone="mustard" d={star(112, 82, 13, 8, 0.42)} />
    </IllustrationFrame>
  );
}

/** A wall of post boxes: every address has its door, and the first one is taken. */
export function IpamIllustration(props: IllustrationProps) {
  const doors: Tone[] = ["indigo", "cream", "cream", "cream", "cream", "cream", "cream", "cream", "cream", "cream", "cream", "cream"];
  return (
    <IllustrationFrame {...props} field="mustard">
      <Shadow cx={80} w={136} />
      <Legs x={16} w={128} y={FLOOR - 10} h={10} />
      <Print tone="teal" d={rect(14, 10, 132, 90, 4)} />
      {doors.map((tone, i) => {
        const [x, y] = [20 + (i % 4) * 31, 16 + Math.floor(i / 4) * 27];
        return (
          <React.Fragment key={i}>
            <Fill tone={tone} d={rect(x, y, 27, 23, 1.5)} />
            {i > 0 && <Fill tone="cream-deep" d={poly([x + 27, y], [x + 27, y + 23], [x, y + 23])} />}
            <Fill tone={i === 0 ? "cream" : "terracotta"} d={rect(x + 6, y + 5, 15, 4, 2)} />
            <Fill tone="mustard" d={ellipse(x + 13.5, y + 15.5, 2.8)} />
          </React.Fragment>
        );
      })}
    </IllustrationFrame>
  );
}

/** A hi-fi control panel: the settings an instance starts from. */
export function ProfilesIllustration(props: IllustrationProps) {
  const sliders = [
    { x: 40, y: 42, tone: "terracotta" },
    { x: 62, y: 66, tone: "mustard" },
    { x: 84, y: 34, tone: "teal" },
  ] as const;
  return (
    <IllustrationFrame {...props} field="terracotta">
      <Shadow cx={80} w={130} />
      <Legs x={18} w={124} y={FLOOR - 12} h={12} />
      <Print tone="wood" d={rect(16, 10, 128, 88, 5)} />
      <Fill tone="cream" d={rect(23, 17, 114, 74, 2)} />
      {sliders.map(({ x, y, tone }) => (
        <React.Fragment key={x}>
          <Fill tone="cream-deep" d={rect(x - 3, 26, 6, 56, 3)} />
          <Fill tone={tone} d={rect(x - 8, y, 16, 11, 2.5)} />
        </React.Fragment>
      ))}
      <Fill tone="indigo" d={ellipse(116, 40, 14)} />
      <Fill tone="indigo-deep" d={halfDisc(116, 40, 14)} />
      <Line kind="cream" bold d="M116 40L122 30" />
      <Fill tone="mustard" d={ellipse(110, 74, 5)} />
      <Fill tone="teal" d={ellipse(124, 74, 5)} />
    </IllustrationFrame>
  );
}
