"""JavaScript run in the page after it is ready."""

import json

# Rejects cookie banners where a reject button exists, scrolls until the page stops
# growing, presses "load more" buttons, then records natural image sizes.
_TEMPLATE = r"""
await (async () => {
  const cfg = __CONFIG__;
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const visible = (el) => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);

  for (const selector of [
    '#onetrust-reject-all-handler', '#CybotCookiebotDialogBodyButtonDecline',
    '.cc-deny', '[data-testid="cookie-reject"]',
  ]) {
    const button = document.querySelector(selector);
    if (button && visible(button)) { button.click(); break; }
  }

  // Only buttons that cannot navigate away or submit a form are pressed.
  const loadMore = () => [...document.querySelectorAll('button, [role="button"], a[href="#"]')]
    .filter((el) => /^\s*(load|show|view|see)\s+more\b/i.test(el.innerText || ''))
    .filter((el) => visible(el) && !el.disabled && !(el.form && el.type === 'submit'));

  const size = () =>
    `${document.getElementsByTagName('*').length}:${document.documentElement.scrollHeight}`;

  let stable = 0;
  for (let step = 0; cfg.scroll && step < cfg.maxSteps && stable < 2; step++) {
    const before = size();
    // Move up first so that a scroll event fires even when already at the bottom.
    window.scrollBy(0, -200);
    window.scrollTo(0, document.documentElement.scrollHeight);
    if (cfg.loadMore) loadMore().slice(0, 1).forEach((el) => el.click());
    await sleep(cfg.delayMs);
    stable = size() === before ? stable + 1 : 0;
  }

  for (const img of document.images) {
    if (img.complete && img.naturalWidth) {
      img.setAttribute('data-gtm-w', img.naturalWidth);
      img.setAttribute('data-gtm-h', img.naturalHeight);
    }
  }
})();
"""


def interaction_script(
    *, scroll: bool, load_more: bool, delay_seconds: float, max_steps: int
) -> str:
    config = {
        "scroll": scroll,
        "loadMore": load_more,
        "delayMs": int(delay_seconds * 1000),
        "maxSteps": max_steps,
    }
    return _TEMPLATE.replace("__CONFIG__", json.dumps(config))
