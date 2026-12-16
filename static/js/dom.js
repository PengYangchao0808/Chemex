export function $(selector, root = document) {
  if (typeof selector !== 'string') return null;
  if (/^[#.\[]/.test(selector) || /[\s>+~]/.test(selector)) return root.querySelector(selector);
  return root.querySelector(`#${CSS.escape(selector)}`);
}

export function clear(node) {
  if (!node) return node;
  while (node.firstChild) node.removeChild(node.firstChild);
  return node;
}

export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class' || key === 'className') el.className = value;
    else if (key === 'text') el.textContent = value;
    else if (key === 'dataset') Object.assign(el.dataset, value);
    else if (key === 'style' && typeof value === 'object') Object.assign(el.style, value);
    else if (key.startsWith('on') && typeof value === 'function') el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === 'value' || key === 'checked' || key === 'selected' || key === 'disabled' || key === 'readOnly') el[key] = value;
    else if (value === true) el.setAttribute(key, '');
    else el.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    if (child instanceof Node) el.appendChild(child);
    else el.appendChild(document.createTextNode(String(child)));
  }
  return el;
}

export function button(label, className = 'cx-btn', onClick = null) {
  const b = h('button', { type: 'button', class: className, text: label });
  if (onClick) b.addEventListener('click', onClick);
  return b;
}

export function iconButton(label, ariaLabel, onClick = null) {
  const b = h('button', { type: 'button', class: 'cx-icon-btn', 'aria-label': ariaLabel, text: label });
  if (onClick) b.addEventListener('click', onClick);
  return b;
}

export function setText(node, text) {
  if (node) node.textContent = text === null || text === undefined ? '' : String(text);
}

export function setHidden(node, hidden) {
  if (node) node.hidden = Boolean(hidden);
}

export function prefersReducedMotion() {
  return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}
