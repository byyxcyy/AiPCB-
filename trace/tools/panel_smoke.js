#!/usr/bin/env node
/* 面板渲染冒烟：用最小 DOM 垫片在 Node 里跑 panel/panel.js，喂真实服务返回的 state。
 *
 * 为什么不是浏览器测试：本机 Firefox 是 snap，headless 起 Firefox 需要 systemd scope
 * （cannot create transient scope），所以没有可用的无头浏览器。这个脚本只回答一个问题：
 * **render() 在真实 state 上会不会抛异常、关键区域有没有内容**。
 * 它不是截图，也不验证像素；像素级验证仍要真浏览器。
 *
 * 用法（先起服务）：
 *   ./bin/trace serve --port 8765
 *   node tools/panel_smoke.js http://127.0.0.1:8765 sallen_key
 *   node tools/panel_smoke.js http://127.0.0.1:8765 rc_lpf
 *   node tools/panel_smoke.js http://127.0.0.1:8765 divider
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const BASE = (process.argv[2] || 'http://127.0.0.1:8765').replace(/\/+$/, '');
const TOPO = process.argv[3] || 'sallen_key';
const PANEL_JS = path.join(__dirname, '..', 'panel', 'panel.js');

// ---------------------------------------------------------------- DOM 垫片

const ctx = new Proxy({}, {
  get: (t, k) => (k in t ? t[k] : () => {}),
  set: (t, k, v) => { t[k] = v; return true; },
});

function mkEl(tag) {
  return {
    tagName: tag, _text: '', hidden: false, className: '', title: '',
    style: {}, dataset: {}, options: [], children: [], type: '', value: '',
    width: 0, height: 0, offsetWidth: 100, disabled: false,
    classList: { toggle() {}, add() {}, remove() {} },
    set textContent(v) { this._text = String(v); },
    get textContent() { return this._text; },
    append(...kids) {
      for (const k of kids) {
        this.children.push(k);
        if (this.tagName === 'select' && k && k.tagName === 'option') this.options.push(k);
      }
    },
    replaceChildren(...kids) { this.children = kids; this.options = []; },
    addEventListener() {}, removeEventListener() {}, setAttribute() {},
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 500 }; },
    getContext() { return ctx; },
    parentElement: {
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 500 }),
    },
  };
}

const SELECT_IDS = new Set(['r-part', 'c-part', 'r1-part', 'r2-part',
  'sk-r1-part', 'sk-r2-part', 'sk-c1-part', 'sk-c2-part', 'sk-opamp-part',
  'ldo-part', 'ldo-cout', 'ldo-cin', 'ldo-cbyp',
  'dist', 'sk-dist']);
const els = new Map();
function byId(id) {
  if (!els.has(id)) els.set(id, mkEl(SELECT_IDS.has(id) ? 'select' : 'div'));
  return els.get(id);
}

const tabs = ['rc_lpf', 'divider', 'sallen_key', 'ldo_stability'].map((t) => {
  const e = mkEl('button'); e.dataset.topo = t; return e;
});

global.document = {
  getElementById: byId,
  querySelectorAll: () => tabs,
  createElement: mkEl,
  createTextNode: (t) => ({ tagName: '#text', textContent: String(t) }),
};
global.location = { search: `?topo=${TOPO}`, origin: BASE };
global.window = { addEventListener() {}, devicePixelRatio: 1, __TRACE_BASE__: BASE };
global.performance = { now: () => Date.now(), markResourceTiming() {} };
global.ResizeObserver = class { observe() {} };
global.Path2D = class { moveTo() {} lineTo() {} closePath() {} };

// ---------------------------------------------------------------- 数据 + WS

async function fetchJson(url, init) {
  const resp = await fetch(url, init);
  if (!resp.ok) throw new Error(`${url} → HTTP ${resp.status}`);
  return resp.json();
}

(async () => {
  const catalog = await fetchJson(`${BASE}/api/catalog`);
  const state = await fetchJson(`${BASE}/api/analyze`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ topo: TOPO }),
  });

  global.fetch = async (url) => {
    if (String(url).includes('/api/catalog')) return { ok: true, json: async () => catalog };
    return { ok: true, json: async () => ({ ok: true }) };
  };
  global.WebSocket = class {
    static OPEN = 1;
    constructor() {
      this.readyState = 1;
      setTimeout(() => {
        this.onopen && this.onopen();
        this.onmessage && this.onmessage({
          data: JSON.stringify({ type: 'hello', version: state.version }),
        });
      }, 0);
    }
    send(raw) {
      const msg = JSON.parse(raw);
      if (msg.type === 'update') {
        setTimeout(() => this.onmessage && this.onmessage({
          data: JSON.stringify({ type: 'state', id: msg.id, state }),
        }), 0);
      }
    }
    close() {}
  };

  vm.runInThisContext(fs.readFileSync(PANEL_JS, 'utf8'), { filename: 'panel.js' });

  setTimeout(() => {
    const banner = byId('banner');
    const got = {
      topology: TOPO,
      banner_hidden: banner.hidden,
      banner: banner.textContent,
      solution: byId('solution').textContent,
      solution_sub: byId('solution-sub').textContent,
      margins: byId('margin-count').textContent,
      headline: byId('margin-headline').textContent,
      stats: byId('chart-stats').children.length,
      candidates: byId('cands').children.length,
      provenance: byId('prov').children.length,
      sk_opamp_options: byId('sk-opamp-part').options.length,
      ldo_options: byId('ldo-part').options.length,
    };
    const common = got.banner_hidden && got.solution.length > 0 &&
      got.margins.includes('/') && got.stats >= 4 && got.provenance >= 3;
    const skOk = TOPO !== 'sallen_key' ||
      (got.solution.includes('Q') && got.sk_opamp_options === 2);
    // LDO：解里要有 Tj（工作点），下拉框要有 2 颗 LDO（+1 个"不绑定"）
    const ldoOk = TOPO !== 'ldo_stability' ||
      (got.solution.includes('Tj') && got.ldo_options === 3 && got.stats >= 5);
    console.log(JSON.stringify(got, null, 2));
    console.log(common && skOk && ldoOk ? 'SMOKE_OK' : 'SMOKE_FAIL');
    process.exit(common && skOk && ldoOk ? 0 : 1);
  }, 300);
})().catch((err) => {
  console.error(`SMOKE_FAIL: ${err.message}`);
  process.exit(1);
});
