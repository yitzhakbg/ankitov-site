// ankitov.org worker: www -> bare-domain 301 (SEO canonical, 2026-11-12 batch),
// then serve static assets. www.ankitov.org stays attached (API-managed custom
// domain) so this script receives its requests and redirects them.
export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.hostname === "www.ankitov.org") {
      url.hostname = "ankitov.org";
      return Response.redirect(url.toString(), 301);
    }
    return env.ASSETS.fetch(request);
  },
};
