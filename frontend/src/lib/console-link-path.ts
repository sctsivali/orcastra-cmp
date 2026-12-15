/**
 * The one page anyone may open without a dashboard session besides sign-in: a customer's console
 * from an integration's link (app/console-launch). Its own module, so the middleware's auth
 * callback reads it without the page's client code.
 */
export const CONSOLE_LINK_PATH = "/console-launch";

export function isConsoleLinkPath(pathname: string): boolean {
  return pathname === CONSOLE_LINK_PATH;
}
