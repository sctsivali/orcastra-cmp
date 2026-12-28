// The edition this tree builds, read from src/lib/edition.ts, and the optional pieces an edition
// branch adds under e2e/editions/<edition>/ (they exist only on that branch; Full adds none):
//   config.cjs  { testIgnore, grepInvert, webServerEnv }  CMP specs or tests of features the
//                                                        edition does not ship, server env
//   routes.cjs  { answer(request), shellReads }  the edition's own API endpoints (see fixtures.cjs)
//                                                and the paths its shell reads on every page
const { existsSync, readFileSync } = require("node:fs");
const path = require("node:path");

const EDITION_SOURCE = path.join(__dirname, "..", "..", "src", "lib", "edition.ts");

function readConstant(name, value) {
  const match = readFileSync(EDITION_SOURCE, "utf8").match(
    new RegExp(`^export const ${name}(?::\\s*string)?\\s*=\\s*"(${value})";$`, "m"),
  );
  if (!match) throw new Error(`${EDITION_SOURCE} no longer declares ${name} as a string literal`);
  return match[1];
}

const EDITION = readConstant("EDITION", "[a-z][a-z0-9_]*");
// Where this edition answers access requests, so one spec covers the panel on every edition.
const ACCESS_REQUESTS_HREF = readConstant("ACCESS_REQUESTS_HREF", "/[^\"]+");

function editionModule(name) {
  if (EDITION === "full") return null;
  const file = path.join(__dirname, "..", "editions", EDITION, `${name}.cjs`);
  return existsSync(file) ? require(file) : null;
}

module.exports = { EDITION, ACCESS_REQUESTS_HREF, editionModule };
