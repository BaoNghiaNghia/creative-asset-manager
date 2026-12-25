/* Pinterest Access Gate & Challenge Detector (Login, CAPTCHA, Verifying Browser).
 * Exact port of scout.py access_gate(). Never attempts to bypass any check.
 */
(() => {
  'use strict';

  function isNodeVisible(node, minW = 20, minH = 16) {
    if (!node) return false;
    const style = window.getComputedStyle(node);
    if (
      style.display === 'none' ||
      style.visibility === 'hidden' ||
      Number(style.opacity || '1') === 0
    ) {
      return false;
    }
    const rect = node.getBoundingClientRect();
    return (
      rect.width >= minW &&
      rect.height >= minH &&
      rect.bottom > 0 &&
      rect.right > 0 &&
      rect.top < window.innerHeight &&
      rect.left < window.innerWidth
    );
  }

  function detectAccessGate() {
    const currentUrl = String(location.href || '').toLowerCase();
    if (currentUrl.includes('/login')) return 'login';
    if (currentUrl.includes('/challenge') || currentUrl.includes('captcha')) return 'challenge';

    const captchaSelectors = [
      'iframe[src*="captcha" i]',
      '[data-test-id*="captcha" i]',
      '[id*="captcha" i]'
    ];
    for (const sel of captchaSelectors) {
      const nodes = document.querySelectorAll(sel);
      for (const n of nodes) {
        if (isNodeVisible(n, 20, 20)) return 'challenge';
      }
    }

    const bodyText = String(document.body?.innerText || '').toLowerCase();
    if (
      bodyText.includes('verifying browser') ||
      bodyText.includes('verify your browser') ||
      bodyText.includes('checking your browser')
    ) {
      return 'challenge';
    }

    // Only flag loginVisible when there are zero Pin cards AND a prominent Log in / Sign up gate is shown
    const hasPins = document.querySelectorAll('a[href*="/pin/"]').length > 0;
    if (!hasPins) {
      const authNodes = Array.from(
        document.querySelectorAll('a[href*="/login"], button, [role="button"]')
      ).filter((n) => isNodeVisible(n, 20, 16));
      const authTexts = authNodes.map((n) => String(n.textContent || '').trim().toLowerCase());
      if (
        authTexts.some(
          (v) => v === 'log in' || v === 'login' || v === 'sign up' || v === 'signup'
        )
      ) {
        return 'login';
      }
    }

    return null;
  }

  globalThis.CamPinterestGate = { detectAccessGate, isNodeVisible };
})();
