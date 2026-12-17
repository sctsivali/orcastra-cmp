// A browser's own description of itself, as a person reads it: "Firefox 133 on Linux". Only the
// families a sign-in comes from are named; anything else reads as null and the raw string is shown.
// The order matters: Edge, Opera and Samsung Internet all also say "Chrome", Chrome also says
// "Safari", and iPadOS can say "Macintosh".

const BROWSERS: ReadonlyArray<readonly [name: string, pattern: RegExp]> = [
  ["Edge", /\bEdg(?:e|A|iOS)?\/(\d+)/],
  ["Opera", /\b(?:OPR|Opera)\/(\d+)/],
  ["Samsung Internet", /\bSamsungBrowser\/(\d+)/],
  ["Firefox", /\b(?:Firefox|FxiOS)\/(\d+)/],
  ["Chrome", /\b(?:HeadlessChrome|Chrome|CriOS)\/(\d+)/],
  ["Safari", /\bVersion\/(\d+)(?:\.\d+)*(?: Mobile\/\w+)? Safari\//],
];

const SYSTEMS: ReadonlyArray<readonly [name: string, pattern: RegExp]> = [
  ["iOS", /\b(?:iPhone|iPad|iPod)\b/],
  ["Android", /\bAndroid\b/],
  ["Windows", /\bWindows\b/],
  ["ChromeOS", /\bCrOS\b/],
  ["macOS", /\bMac OS X\b|\bMacintosh\b/],
  ["Linux", /\bLinux\b/],
];

/** "Firefox 133 on Linux", "Safari 18 on iOS", "Chrome on Android"; null for an unknown client. */
export function describeUserAgent(userAgent: string | null | undefined): string | null {
  const value = (userAgent ?? "").trim();
  if (!value) return null;
  let browser: string | null = null;
  for (const [name, pattern] of BROWSERS) {
    const match = pattern.exec(value);
    if (match) {
      browser = match[1] ? `${name} ${match[1]}` : name;
      break;
    }
  }
  const system = SYSTEMS.find(([, pattern]) => pattern.test(value))?.[0] ?? null;
  if (browser && system) return `${browser} on ${system}`;
  return browser;
}
