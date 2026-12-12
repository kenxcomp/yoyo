const paths = {
  coord:'M5 8h14v12H5z M9 8V4h6v4 M2 12h20 M10 12v3h4v-3',
  visual:'M3 4h18v16H3z M3 9h18 M10 9v11',
  plan:'M4 3h12v5H4z M8 16h12v5H8z M6 8v5q0 5 2 5 M17 5h3',
  tdd:'M8 6l-6 6 6 6 M16 6l6 6-6 6 M14 3l-4 18',
  review:'M16 16l5 5 M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0 M7 11l2 2 4-5',
  restore:'M4 5v6h6 M4 11a8 8 0 1 1 1 6',
  trash:'M3 6h18 M6 6l1 15h10l1-15 M9 6V3h6v3 M10 10v7 M14 10v7',
  reload:'M20 4v6h-6 M4 20v-6h6 M20 10a8.2 8.2 0 0 0-15-3 M4 14a8.2 8.2 0 0 0 15 3',
  plus:'M12 5v14 M5 12h14',
  minus:'M5 12h14',
  alert:'M12 3l10 18H2z M12 10v5 M12 18v.5'
};
export function element(tag, cls = '', content = '') {
  const e = document.createElement(tag);
  e.className = cls;
  e.textContent = content;
  return e;
}
export function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'ico');
  const path = document.createElementNS(svg.namespaceURI, 'path');
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}

export function hue(provider) {
  let h = 0;
  for (const c of provider || '') h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
}

export function field(label, control, cls) {
  const box = element('label', 'field ' + cls);
  const tag = element('span', 'field-label', label);
  box.append(tag, control);
  return {box, tag};
}
