import { h, clear, button, iconButton, $, prefersReducedMotion } from './dom.js';

let dialogSequence = 0;
const openDialogs = [];

export function openDialog(options = {}) {
  const {
    title = '', body = null, footer = null, className = '', small = false, wide = false,
    drawer = false, initialFocus = null, onClose = null, closeOnBackdrop = true, dismissible = true,
  } = options;
  const previousFocus = document.activeElement;
  const id = `cx-dialog-title-${++dialogSequence}`;
  const dialog = h('dialog', {
    class: `cx-dialog ${small ? 'cx-dialog-small' : ''} ${wide ? 'cx-dialog-wide' : ''} ${drawer ? 'cx-drawer-dialog' : ''} ${className}`,
    'aria-labelledby': id,
  });
  const closeBtn = iconButton('×', '关闭', () => close());
  closeBtn.className += ' cx-dialog-close';
  const head = h('div', { class: 'cx-dialog-head' },
    h('h2', { class: 'cx-dialog-title', id, text: title }), closeBtn);
  const bodyEl = h('div', { class: 'cx-dialog-body' });
  if (body instanceof Node) bodyEl.appendChild(body);
  else if (body !== null && body !== undefined) bodyEl.appendChild(document.createTextNode(String(body)));
  const footEl = h('div', { class: 'cx-dialog-foot' });
  if (footer instanceof Node) footEl.appendChild(footer);
  else if (Array.isArray(footer)) footer.forEach((x) => footEl.appendChild(x));
  const inner = h('div', { class: 'cx-dialog-inner' }, head, bodyEl);
  if (footEl.childNodes.length) inner.appendChild(footEl);
  dialog.appendChild(inner);
  $('#cxDialogRoot').appendChild(dialog);

  let finished = false;
  function close(result) {
    if (finished) return;
    finished = true;
    if (dialog.open) dialog.close(result);
    dialog.remove();
    const idx = openDialogs.indexOf(entry);
    if (idx >= 0) openDialogs.splice(idx, 1);
    try {
      if (previousFocus && document.contains(previousFocus) && typeof previousFocus.focus === 'function') previousFocus.focus({ preventScroll: true });
    } catch { /* focus target may have been removed by the action */ }
    if (onClose) onClose(result);
  }
  dialog.addEventListener('cancel', (event) => {
    event.preventDefault();
    if (dismissible) close(null);
  });
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog && closeOnBackdrop && dismissible) close(null);
  });
  dialog.addEventListener('close', () => {
    if (!finished) {
      finished = true;
      dialog.remove();
      const idx = openDialogs.indexOf(entry);
      if (idx >= 0) openDialogs.splice(idx, 1);
      try { if (previousFocus && document.contains(previousFocus)) previousFocus.focus({ preventScroll: true }); } catch { /* ignore */ }
      if (onClose) onClose(null);
    }
  });
  const entry = {
    dialog, bodyEl, footEl, inner, close,
    setTitle(text) { head.querySelector('.cx-dialog-title').textContent = text; },
    setFooter(node) { clear(footEl); if (node instanceof Node) footEl.appendChild(node); },
    get finished() { return finished; },
  };
  openDialogs.push(entry);
  dialog.showModal();
  queueMicrotask(() => {
    const target = initialFocus instanceof Node ? initialFocus : (typeof initialFocus === 'string' ? dialog.querySelector(initialFocus) : null);
    if (target && !target.disabled) target.focus();
    else {
      const first = dialog.querySelector('input:not([type=hidden]), select, textarea, button:not(.cx-dialog-close)');
      if (first) first.focus();
    }
  });
  return entry;
}

export function openConfirm({ title, message, confirmLabel = '确认', cancelLabel = '取消', danger = false }) {
  return new Promise((resolve) => {
    let decided = false;
    const confirm = button(confirmLabel, `cx-btn ${danger ? 'cx-btn-quiet' : 'cx-primary'}`, () => {
      decided = true; dlg.close(true);
    });
    if (danger) confirm.style.color = 'var(--danger-ink)';
    const cancel = button(cancelLabel, 'cx-btn', () => { decided = false; dlg.close(false); });
    const body = h('div', {}, h('p', { class: 'cx-dialog-text', text: message }));
    const dlg = openDialog({
      title, body, footer: [cancel, confirm], small: true,
      onClose: () => resolve(decided),
    });
  });
}

export function openChoice({ title, message, choices, cancelLabel = '取消' }) {
  return new Promise((resolve) => {
    let selected = null;
    const body = h('div');
    if (message) body.appendChild(h('p', { class: 'cx-dialog-text', text: message }));
    const list = h('div', { class: 'cx-choice-list' });
    for (const choice of choices) {
      const b = h('button', { type: 'button', class: 'cx-choice-btn' },
        h('strong', { text: choice.label }),
        choice.description ? h('span', { class: 'cx-subtle', text: choice.description }) : null);
      b.addEventListener('click', () => { selected = choice.value; dlg.close(choice.value); });
      list.appendChild(b);
    }
    body.appendChild(list);
    const cancel = button(cancelLabel, 'cx-btn', () => { selected = null; dlg.close(null); });
    const dlg = openDialog({ title, body, footer: [cancel], small: true, onClose: () => resolve(selected) });
  });
}

export function showToast(message, options = {}) {
  const { kind = 'ok', duration = 3000, actions = [] } = options;
  // Native modal dialogs live in the top layer, above normal z-index. Put a
  // toast region inside the topmost open dialog when one exists so actionable
  // toasts (retry/snapshot/reconnect) are never hidden behind the dialog.
  let region = $('#cxToastRegion');
  const open = [...document.querySelectorAll('dialog[open]')];
  if (open.length) {
    const top = open[open.length - 1];
    region = top.querySelector(':scope > .cx-toast-region');
    if (!region) {
      region = h('div', { class: 'cx-toast-region' });
      top.appendChild(region);
    }
  }
  const el = h('div', { class: `cx-toast ${kind === 'error' ? 'is-error' : kind === 'warn' ? 'is-warn' : ''}`, role: kind === 'error' ? 'alert' : 'status' });
  const text = h('span', { class: 'cx-toast-text', text: message });
  el.appendChild(text);
  const actionsEl = h('span', { class: 'cx-toast-actions' });
  let timer = null;
  const dismiss = () => { if (timer) clearTimeout(timer); el.remove(); };
  for (const action of actions) {
    const b = button(action.label, '', () => { dismiss(); if (action.onClick) action.onClick(); });
    actionsEl.appendChild(b);
  }
  const closeBtn = button('×', '', dismiss);
  closeBtn.setAttribute('aria-label', '关闭通知');
  actionsEl.appendChild(closeBtn);
  el.appendChild(actionsEl);
  region.appendChild(el);
  const shouldAuto = duration > 0 && !actions.some((a) => a.persist);
  if (shouldAuto) timer = setTimeout(dismiss, duration);
  return { el, dismiss };
}
