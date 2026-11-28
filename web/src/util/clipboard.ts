// Copy text, also over plain HTTP: the Clipboard API only works on HTTPS or localhost, so fall back to a hidden
// textarea and the older copy command. Resolves to the message to show on the button.
export async function copyText(text: string, within?: Element | null): Promise<string> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return 'Copied';
    } catch { /* fall through */ }
  }
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;';
  (within?.closest('dialog') || document.body).appendChild(ta);
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, text.length);
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { /* ignore */ }
  ta.remove();
  if (ok) return 'Copied';
  return /Mac|iPhone|iPad/.test(navigator.platform) ? 'Press ⌘C' : 'Press Ctrl+C';
}
