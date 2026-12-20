// "Build this for my area": show the prompt that ?demo=<id> names, if it is on this page.
// The allowlist is the set of prompt articles in the page. The parameter is only compared
// with it and is never written into the page. Without JavaScript every prompt stays visible.
(() => {
  'use strict';
  const prompts = Array.from(document.querySelectorAll('.build-prompt[data-demo]'));
  const ids = prompts.map((prompt) => prompt.dataset.demo);
  let requested = null;
  try { requested = new URLSearchParams(location.search).get('demo'); } catch { /* show the list */ }
  const selected = ids.find((id) => id === requested) || null;

  if (selected) {
    prompts.forEach((prompt) => { prompt.hidden = prompt.dataset.demo !== selected; });
    document.querySelector('.build-all').hidden = false;
    window.omsAnalytics?.track('build_prompt_opened', { demo: selected });
  } else if (requested !== null) {
    // Fixed text only: the requested value is not shown.
    document.querySelector('.build-notice').hidden = false;
  }

  const status = document.querySelector('.copy-status');
  document.querySelectorAll('[data-copy-prompt]').forEach((button) => {
    const field = document.getElementById(button.dataset.copyPrompt);
    const demo = button.closest('.build-prompt').dataset.demo;
    button.hidden = false;
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(field.value);
        status.textContent = 'Prompt copied. Paste it into your agent.';
        window.omsAnalytics?.track('build_prompt_copied', { demo });
      } catch {
        field.focus();
        field.select();
        status.textContent = 'Clipboard unavailable. The prompt is selected; copy it with Ctrl+C or ⌘C.';
      }
    });
  });
})();
