// Lightweight Mermaid syntax check — parse only, no browser/puppeteer.
// Reads {"blocks": [{"file", "line", "text"}]} from stdin and writes
// {"results": [{"file", "line", "ok", "error"?}]} to stdout.
//
// Mermaid's parse() needs a DOM for some diagram types (flowchart/class), so
// a minimal JSDOM shim is installed before the module is imported. Both
// `mermaid` and `jsdom` are already client dependencies; no new package is
// required. Run from the client directory: node scripts/check-mermaid.mjs

import { JSDOM } from 'jsdom';

async function loadMermaid() {
  const dom = new JSDOM('<!doctype html><html><body></body></html>');
  for (const key of [
    'window',
    'document',
    'Node',
    'Element',
    'DOMParser',
    'HTMLElement',
    'SVGElement',
    'XMLSerializer',
    'navigator'
  ]) {
    Object.defineProperty(globalThis, key, {
      value: key === 'window' ? dom.window : dom.window[key],
      configurable: true,
      writable: true
    });
  }
  const { default: mermaid } = await import('mermaid');
  return mermaid;
}

function firstLine(message) {
  return String(message || 'unknown parse error')
    .split('\n')[0]
    .slice(0, 200);
}

async function main() {
  let input = '';
  for await (const chunk of process.stdin) input += chunk;
  let payload;
  try {
    payload = JSON.parse(input || '{}');
  } catch (error) {
    process.stdout.write(JSON.stringify({ error: `invalid stdin JSON: ${firstLine(error.message)}` }));
    return;
  }
  const blocks = Array.isArray(payload.blocks) ? payload.blocks : [];
  if (blocks.length === 0) {
    process.stdout.write(JSON.stringify({ results: [] }));
    return;
  }

  let mermaid;
  try {
    mermaid = await loadMermaid();
  } catch (error) {
    process.stdout.write(JSON.stringify({ error: `mermaid unavailable: ${firstLine(error.message)}` }));
    return;
  }

  const results = [];
  for (const block of blocks) {
    const result = { file: block.file, line: block.line, ok: true };
    try {
      const parsed = await mermaid.parse(block.text);
      result.diagramType = parsed?.diagramType ?? null;
    } catch (error) {
      result.ok = false;
      result.error = firstLine(error?.message ?? error);
    }
    results.push(result);
  }
  process.stdout.write(JSON.stringify({ results }));
}

await main();
