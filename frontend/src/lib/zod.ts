import { config } from "zod";

// zod asks `new Function` whether it may compile a schema. The page's Content Security Policy
// refuses that and reports every try as a violation, so real ones drown in it. Import zod from
// here, never from "zod": the setting has to be made before the first schema is built.
config({ jitless: true });

export * from "zod";
