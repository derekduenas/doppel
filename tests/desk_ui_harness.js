// Runs the desk page script against a minimal DOM stub with one real state snapshot.
// Usage: node desk_ui_harness.js page.js state.json  -> prints one JSON line.
'use strict';
const fs = require('fs');
const [, , pagePath, statePath] = process.argv;

class Node_ { constructor(tag) { this.tagName = tag; this.children = []; this.attrs = {}; this.style = {}; this._text = '';
  this.className = ''; this.listeners = {}; } get firstChild() { return this.children[0] || null; }
  append(...ks) { for (const k of ks) this.children.push(typeof k === 'string' ? Object.assign(new Node_('#text'), {_text: k}) : k); }
  removeChild(c) { this.children = this.children.filter(x => x !== c); }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : (k === 'height' ? '150' : null); }
  set textContent(v) { this.children = []; this._text = String(v); } get textContent() { return this._text + this.children.map(c => c.textContent).join(''); }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); }
  closest() { return null; } showModal() {} close() {}
  get clientWidth() { return 600; }
  getContext() { return new Proxy({}, {get: (t, k) => k in t ? t[k] : (k === 'measureText' ? () => ({width: 10}) : () => undefined), set: (t, k, v) => (t[k] = v, true)}); } }
const ids = {};
global.Node = Node_;
global.document = { getElementById: id => (ids[id] = ids[id] || new Node_('div')), createElement: t => new Node_(t),
  createTextNode: t => Object.assign(new Node_('#text'), {_text: t}), addEventListener() {}, documentElement: {} };
global.getComputedStyle = () => ({getPropertyValue: () => '#888'});
global.window = {devicePixelRatio: 1};
const timers = [];
global.setInterval = (f) => timers.push(f); global.setTimeout = () => 0;
let sse = null;
global.EventSource = function () { sse = this; this.close = () => {}; };
const state = fs.readFileSync(statePath, 'utf8');
global.fetch = () => Promise.resolve({ text: () => Promise.resolve(state), json: () => Promise.resolve({}), ok: true });
let thrown = null;
try { eval(fs.readFileSync(pagePath, 'utf8')); } catch (e) { thrown = 'load: ' + e.message; }
setImmediate(() => {
  try { if (sse && sse.onmessage) sse.onmessage({data: state}); for (const f of timers) f(); } catch (e) { thrown = thrown || e.message; }
  const body = ids['rtBody'];
  console.log(JSON.stringify({ thrown, page_error: ids['pageErr'] ? ids['pageErr'].textContent : 'missing',
    runtime_rows: body ? body.children.length : 0, feed_chip: ids['feedChip'] ? ids['feedChip'].textContent.trim() : '' }));
});
