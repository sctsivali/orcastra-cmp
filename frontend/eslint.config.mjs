// Scope and reasons: .eslintrc.README.md. Flat config, because ESLint 8 (the last release that
// read .eslintrc) is out of support and its cache dependencies carry open advisories.
import { FlatCompat } from "@eslint/eslintrc";

const compat = new FlatCompat({ baseDirectory: import.meta.dirname });

const eslintConfig = [
  {
    ignores: [".next/**", "node_modules/**", "public/**", "next-env.d.ts", "**/*.bak-*"],
  },
  ...compat.config({
    extends: ["next/core-web-vitals"],
    rules: {
      "react-hooks/exhaustive-deps": "off",
      "react/no-unescaped-entities": "off",
    },
  }),
  {
    files: ["**/*.{js,jsx,mjs,cjs,ts,tsx}"],
    // ESLint 9 warns on unused disable directives by default. The exhaustive-deps directives
    // stay in place for the day that rule is switched back on (see the README).
    linterOptions: { reportUnusedDisableDirectives: "off" },
  },
];

export default eslintConfig;
