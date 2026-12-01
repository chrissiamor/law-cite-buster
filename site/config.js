/* Deployment configuration.
 *
 * Edit this file after deploying; nothing else needs changing.
 */

window.LAWCITEBUSTER_CONFIG = {

  /* Citation-lookup endpoint, the URL of the Cloudflare Worker in proxy/.
   *
   * Leave it null and the page runs entirely offline: the "check whether each
   * case exists" option appears, explains that no endpoint is configured, and
   * stays disabled. That is the default, and it is a safe thing to ship.
   *
   * Set it and the option becomes available, OFF BY DEFAULT. A visitor who
   * turns it on sends the bare citation strings from their document, not the
   * document, not party names, not a sentence. The page shows them the exact
   * list afterwards.
   *
   * IMPORTANT: setting this is not sufficient on its own. The Content
   * Security Policy in index.html restricts connect-src, which is what makes
   * the page's privacy claim enforceable by the browser rather than a
   * promise. You must also add this origin to that connect-src list, or the
   * browser will block the request. That is deliberate friction: widening the
   * policy should be a visible, considered edit.
   *
   *   citationProxy: "https://lawcitebuster-citations.example.workers.dev",
   */
  citationProxy: "https://lawcitebuster-citations.4bgmdy7gjz.workers.dev",

  /* Whether a miss from that endpoint is evidence a citation is fabricated.
   *
   * True for CourtListener, which is comprehensive for published US case law,
   * so "not found" there is a real signal. Set false for any partial source,
   * and misses will be reported as unverified instead, never as invented.
   */
  citationProxyComprehensive: true,

  /* Name shown to visitors in findings, e.g. "Found in courtlistener". */
  citationProxyLabel: "courtlistener"
};
