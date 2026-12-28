function reviewShortcut(event, reviewDialog = null) {
  if (event.defaultPrevented || event.repeat || event.isComposing ||
      event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const target = event.target;
  if (target instanceof HTMLElement && (
    target.isContentEditable ||
    target.closest('textarea, select, [role="textbox"], ' +
                   'input:not([type="checkbox"], [type="radio"], [type="button"])')
  )) return;
  const key = event.key.toLowerCase();
  if (!['f', 'c', 'r', 'v', 'x'].includes(key)) return;
  for (const dialog of document.querySelectorAll('dialog[open], [role="dialog"][aria-modal="true"]')) {
    if (dialog !== reviewDialog && !dialog.closest('[hidden]')) return;
  }
  return key;
}

function shortcutHint(button, key, label = button.textContent) {
  button.title = label + ' (' + key + ')';
  button.setAttribute('aria-keyshortcuts', key);
  return button;
}
