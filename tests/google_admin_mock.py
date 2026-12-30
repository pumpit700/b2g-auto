"""Test-only Google administrator Worker stand-in, never bundled in the live dashboard.

Real browser authentication remains Google-only. This helper tests the public UI's
write behavior by simulating the separate Worker HMAC signing service in Playwright.
"""
import json


def install_mock_google_admin(page, endpoint, secret):
    script = r"""(() => {
      const endpoint = __ENDPOINT__;
      const secret = __SECRET__;
      async function signed(route, operation) {
        const paths = {
          stars: '',
          webNotes: '?action=webNotes',
          quoteLink: '?action=quoteLink',
          keywords: '?action=keywords',
          g2bRefresh: '?action=g2bRefresh'
        };
        if (!Object.prototype.hasOwnProperty.call(paths, route)) {
          throw Error('unsupported_admin_operation');
        }
        const message = JSON.stringify({
          ...operation,
          origin: 'google-admin-worker-v1',
          time: Math.floor(Date.now() / 1000)
        });
        const encoder = new TextEncoder();
        const key = await crypto.subtle.importKey(
          'raw', encoder.encode(secret), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']
        );
        const bytes = new Uint8Array(await crypto.subtle.sign('HMAC', key, encoder.encode(message)));
        const signature = btoa(String.fromCharCode(...bytes));
        const response = await fetch(endpoint + paths[route], {
          method: 'POST',
          headers: {'Content-Type': 'text/plain'},
          body: JSON.stringify({message, signature})
        });
        return response.json();
      }
      window.g2bGoogleAdmin = Object.freeze({
        enabled: true,
        isAdmin: () => true,
        snapshot: () => ({phase: 'administrator', authorized: true,
          email: 'playwright-admin@example.test', expiresAt: Math.floor(Date.now()/1000)+3600}),
        postRaw: signed,
        post: signed,
        logout: () => {}
      });
    })();"""
    page.add_init_script(script=script.replace(
        "__ENDPOINT__", json.dumps(endpoint)).replace("__SECRET__", json.dumps(secret)))
